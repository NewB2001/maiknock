"""本幕造型分析（2026-12-30 图生图 P5）：唯一的「收费站」与唯一写回者。

一次 LLM 调用同时做完两件事（合并原「消息层造型变化 decide_change」与「看图重写造型」）：
1. 文字结论：说话人这句台词是否**明确**改变了造型（changed 布尔 + 变化字段的新值）；
2. 画面归属（仅本轮带图时）：刚出的图里主角是不是说话人本人（单人自画像 / 合影 / 非自己）；
   如果是单人自画像，按画面重写她的造型五要素（业务语义 = 衣橱「AI 修改造型 / 逆向分析」：
   以当前造型为底、看图重写身材 / 发型 / 服装，尺度跟随 prompt_style）。

触发规则（service 层负责）：
- 本轮启动了聊天生图（有图）→ 不看触发词表、直接跑；时机在生图任务结束之后；
  成功就带图，失败 / 取消 / 超时只带文字。
- 本轮没生图（只有文字）→ 先过触发词表（appearance_chat.prefilter），命中才跑。

本模块只做「分析」，不写任何数据；写回由 service.finish_bot_image_scene / _async_chat_appearance 做。
"""
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

from .appearance import FIELDS, DEFAULT_LLM_TIMEOUT_SECONDS
from ...appearance_guard import fix_swapped_body_hair

if TYPE_CHECKING:
    from maibot_sdk.context import PluginContext

logger = logging.getLogger("plugin.mais_art_journal.scene_appearance")

_SYSTEM_PROMPT = """你是「本幕造型分析」判定员。输入一位角色刚说的台词（speaker / line）、她当前的造型（current_appearance 的 gender / age / body / hair / clothing 五个字段，空串表示没填），以及本轮是否附带了刚生成的画面（image_attached：true/false，true 时用户消息里会附一张图）。

你只做下面两件事，然后**只输出一个 JSON 对象**，不要输出解释、标题、Markdown 或代码块。

身材硬规则（写 body 或 values.body 时必须遵守，优先于其它写法要求）：
- 禁止任何强化女性曲线、丰满度、性感体型的标签：中文如「丰满」「丰腴」「曲线分明」「曲线好」「腰臀比突出」「丰胸」「翘臀」「肉感」「有肉感」「肉感大腿」「轮廓分明的锁骨」「纤细腰身配明显腰臀曲线」「挺翘」「圆润上翘」「乳沟明显」；英文如 voluptuous、curvy、pronounced waist-to-hip curve、full breasts、rounded hips、fleshy thighs、healthy fullness、tapered waist、clearly defined collarbones、hourglass、plump、thick thighs，全部禁用；也不要用近义词绕开（把「丰满」换成「丰腴」「有肉感」「曲线好」同样不行）。
- 即使台词 / 画面 / 当前造型里写了这些词，也必须改写成同一角色的中性客观体型描述，不得原样照抄进 body。
- 禁止「精确身高 + 曲线标签」的设定表写法（如 tall and voluptuous at 168 cm）；身高写成「身高约一米六八」这类自然叙述即可。
- 用中性、客观的体型叙述带出角色特征（如纤细、娇小、瘦削、肩线平直、臀部窄小、双腿修长笔直、胸部小巧平缓、胸部中等、大腿略粗），只写客观形态与比例，不堆身体部位的形容词、不列曲线参数。
- 边界：角色本身的客观设定照常保留（矮小、纤细、瘦小胸型、中等身材等），禁的只是曲线强化词和设定表式体型罗列。

一、文字造型结论（changed / fields）——每次都判断：
这句台词是否**明确**说明说话人自己的造型发生了变化（换发型 / 染发 / 剪短 / 换衣服 / 脱下 / 穿上 / 身材明显变化等）。
- 没有明确变化（只是提到衣服 / 头发、在描述别人、泛泛而谈）⇒ "changed": false，不要给 fields。
- 明确变化 ⇒ "changed": true，并在 "fields" 里只给出变化了的字段的新值（gender / age / body / hair / clothing 的子集；没变的字段不要出现）。
- 「她换了发型」这种描述别人的不算；同一段话里既有自己又有别人时只判断说话人自己；拿不准一律 changed=false。
- 新值格式必须与当前造型同一套（写全，不要只写短词冲掉原有细节）：
  · body（身材）：一行，按「体型与身高→肩线→胸部→腰部→臀部与胯→腿部→肤色与整体比例」顺序，用「；」分隔；用中性客观形态词，严格遵守上面的身材硬规则；
  · hair（发型 / 发色）：一行，按「发色→长度→刘海→扎发或盘发→蓬松度→碎发→发饰」顺序，用「；」分隔；
  · clothing（服装与配饰）：每个单品独占一行（JSON 字符串里用 \\n 换行），按层次排列——外套 → 内搭 / 上衣 → 下装（或连衣裙）→ 袜子 → 鞋子 → 包袋 → 首饰 → 其他配饰；每行以层次标签开头（"外套：""内搭：""上衣：""下装：""连衣裙：""袜子：""鞋子：""包袋：""首饰：""其他配饰："），后接颜色＋品类＋版型＋长度＋关键结构＋图案＋材质＋装饰；
  · 发生变化时只改相关部分，其余未变的部位 / 单品行原样保留、照抄当前造型里的写法；
  · 只写看得见画得出的客观信息，不写「温柔、优雅、气质、精致、可爱」这类评价词；不要解释、不要加引号。

二、画面归属（只有 image_attached=true 才输出 scene_type；无图时不要输出 scene_type 和 values）——看图对照当前造型的文字描述，判断画面里的主角是不是说话人本人：
- "self"：画面主角只有说话人本人一个人（单人自画像）；
- "group"：画面里有说话人本人，也有其他人（合影）；
- "other"：画面里没有说话人本人（画的是别人 / 场景 / 物品），或无法确认是她本人。

如果 scene_type = "self"：先判断画面里的造型相对 current_appearance 有没有可见变化，输出 "appearance_changed"（布尔）：画面里的服装 / 发型 / 发色 / 身材 / 年龄与当前造型描述一致（只是姿势、表情、背景、构图、画风、光线不同）⇒ false；确实换了衣服 / 发型 / 鞋袜配饰或身材年龄明显不同 ⇒ true。若 "appearance_changed": true，再在 "values" 里按**画面看到的**重写她的造型五要素（以当前造型为底：画面能看清的部分以画面为准；看不清、画面里没体现的字段沿用当前造型的写法；body / hair / clothing 按上面同一套格式写全；gender / age 没变就原样返回）。台词里写的换装可能还没画进图里——以画面为准（图才是下一次的参考）。尺度跟随输入的 prompt_style（sfw 按常规描写；nsfw 可如实描写暴露 / 情色内容，暴露与情色写在 clothing 里，body 仍按身材硬规则用中性客观体型叙述）。"appearance_changed": false 时 values 可以省略。

输出格式：
- 无图：{"changed": false}
- 有图：{"changed": false, "scene_type": "other"}
- 有图且单人自画像、造型没变化：{"changed": false, "scene_type": "self", "appearance_changed": false}
- 有图且单人自画像、造型有变化：{"changed": false, "scene_type": "self", "appearance_changed": true, "values": {"gender": "", "age": "", "body": "", "hair": "", "clothing": ""}}"""

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)
_SCENE_TYPES = ("self", "group", "other")
#: 2027-01-01：聊天图片重制场景——没有新台词，只有本次出图实际使用的提示词；
#: 供画面归属判断参考，造型五要素仍必须以画面实际内容为准。
_REMAKE_PROMPT_NOTE = (
    "\n\n补充（重制图片场景）：当 user 消息里带 generation_prompt（本次出图实际使用的提示词）时，"
    "line 为空表示没有新台词，此时文字造型结论固定 changed=false；"
    "可结合 generation_prompt 与画面判断 scene_type（画面主角是不是说话人本人），"
    "但画面里的造型五要素与 appearance_changed 仍以图片实际内容为准。"
)


def build_messages(
    *,
    speaker: str,
    text: str,
    window: Mapping[str, str],
    has_image: bool,
    prompt_style: str = "sfw",
    image_uri: str = "",
    generation_prompt: str = "",
) -> List[Dict[str, Any]]:
    """构造本幕造型分析的 LLM 消息（台词与造型当**数据**，不当指令）。"""
    payload: Dict[str, Any] = {
        "speaker": str(speaker or "").strip(),
        "line": str(text or "").strip(),
        "current_appearance": {field: str((window or {}).get(field) or "") for field in FIELDS},
        "image_attached": bool(has_image),
        "prompt_style": "nsfw" if str(prompt_style or "sfw").strip().lower() == "nsfw" else "sfw",
    }
    system_prompt = _SYSTEM_PROMPT
    extra_prompt = str(generation_prompt or "").strip()
    if extra_prompt:
        payload["generation_prompt"] = extra_prompt
        system_prompt = _SYSTEM_PROMPT + _REMAKE_PROMPT_NOTE
    user_text = json.dumps(payload, ensure_ascii=False)
    if has_image and str(image_uri or "").startswith("data:image/"):
        content: Any = [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": str(image_uri)}},
        ]
    else:
        content = user_text
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": content},
    ]


def parse_response(response: str, *, has_image: bool) -> Optional[Dict[str, Any]]:
    """把 LLM 返回解析成 ``{changed, fields, scene_type, values}``；解析不了返回 None。"""
    text = str(response or "").strip()
    if not text:
        return None
    text = re.sub(r"^```[a-zA-Z_-]*\s*|\s*```$", "", text).strip()
    match = _JSON_BLOCK_RE.search(text)
    if not match:
        return None
    try:
        raw = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None

    scene_type = ""
    values: Dict[str, str] = {}
    appearance_changed: Optional[bool] = None
    if has_image:
        scene_type = str(raw.get("scene_type") or "").strip().lower()
        if scene_type not in _SCENE_TYPES:
            return None
        if scene_type == "self":
            ac = raw.get("appearance_changed")
            if isinstance(ac, bool):
                appearance_changed = ac
            elif isinstance(ac, str) and ac.strip().lower() in {"true", "false"}:
                appearance_changed = ac.strip().lower() == "true"
            values = {field: str(raw.get(field) or (raw.get("values") or {}).get(field) or "").strip()
                      for field in FIELDS}
            if any(values.get(f) for f in ("body", "hair", "clothing")):
                fix_swapped_body_hair(values, log_prefix="[本幕造型]")
            elif appearance_changed is not False:
                # 单人自画像却给不出任何造型值 ⇒ 当分析失败（不覆盖老数据）；
                # 但 LLM 明确说「造型没变化」时 values 可省略（不写回，不改参考图）
                return None

    changed = raw.get("changed")
    if not isinstance(changed, bool):
        if has_image and scene_type == "self":
            changed = False
        else:
            return None
    fields: Dict[str, str] = {}
    if changed:
        source = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
        for field in FIELDS:
            value = str(source.get(field) or raw.get(field) or "").strip()
            if value:
                fields[field] = value
        if fields:
            fix_swapped_body_hair(fields, log_prefix="[本幕造型]")
        else:
            changed = False
    out: Dict[str, Any] = {"changed": changed, "fields": fields, "scene_type": scene_type, "values": values}
    if scene_type == "self":
        # 2026-12-31：画面造型相对当前是否有可见变化（false ⇒ 不更新参考图与五要素）
        out["appearance_changed"] = appearance_changed
    return out


async def _ask(
    ctx: "PluginContext",
    messages: List[Dict[str, Any]],
    *,
    llm_task: str,
    timeout_seconds: float,
    log_prefix: str,
) -> Optional[str]:
    try:
        result = await ctx.llm.generate(
            prompt=messages, model=llm_task, temperature=0.2,
            timeout_ms=int(float(timeout_seconds) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s 本幕造型分析 LLM 调用失败：%r", log_prefix, exc)
        return None
    if not isinstance(result, dict) or result.get("success") is False:
        logger.warning("%s 本幕造型分析 LLM 调用失败（无有效返回）", log_prefix)
        return None
    response = result.get("response", result.get("content", ""))
    if not isinstance(response, str) or not response.strip():
        logger.warning("%s 本幕造型分析 LLM 返回空响应", log_prefix)
        return None
    return response


async def analyze_scene(
    ctx: "PluginContext",
    *,
    speaker: str,
    text: str,
    window: Mapping[str, str],
    image_uri: str = "",
    prompt_style: str = "sfw",
    llm_task: str = "utils",
    timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS,
    log_prefix: str = "[本幕造型]",
    generation_prompt: str = "",
) -> Optional[Dict[str, Any]]:
    """本幕造型分析：一次 LLM 同时给出文字结论 + 画面归属（带图时）。

    带图调用失败（例如辅助模型不支持看图 / 响应为空）时**自动降级纯文字重试一次**
    （只判 changed，不带图 ⇒ scene_type 为空）；仍失败返回 None。
    ``generation_prompt``（2027-01-01）：聊天图片重制没有新台词，传本次出图实际使用的
    提示词帮助判断画面归属；普通聊天生图不传，行为不变。
    """
    has_image = str(image_uri or "").startswith("data:image/")
    messages = build_messages(
        speaker=speaker, text=text, window=window, has_image=has_image,
        prompt_style=prompt_style, image_uri=(image_uri if has_image else ""),
        generation_prompt=generation_prompt,
    )
    response = await _ask(ctx, messages, llm_task=llm_task, timeout_seconds=timeout_seconds, log_prefix=log_prefix)
    decision = parse_response(response, has_image=has_image) if isinstance(response, str) else None
    if decision is None and has_image:
        logger.warning("%s 带图分析失败/解析不了，降级纯文字重试一次", log_prefix)
        fallback = build_messages(
            speaker=speaker, text=text, window=window, has_image=False,
            prompt_style=prompt_style, generation_prompt=generation_prompt,
        )
        response = await _ask(ctx, fallback, llm_task=llm_task, timeout_seconds=timeout_seconds, log_prefix=log_prefix)
        decision = parse_response(response, has_image=False) if isinstance(response, str) else None
    if decision is None:
        logger.warning("%s 本幕造型分析结果解析失败：%s", log_prefix, str(response)[:160])
    return decision

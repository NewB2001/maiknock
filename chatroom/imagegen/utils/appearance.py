"""人物造型窗口（2026-12-20）：五要素的判断 / 补齐 / 写回。

需求文档《人物造型窗口》的实现层，核心只有一句：
**五要素 = 人物造型窗口的五个字段；有值就直接用，不浪费 token 再去思考。**

优先级链（越靠近核心越高）：窗口（有值） > 生图 LLM（按画面描述提取 / 更新）。
2026-12-29：删除「人格设定【】提取 / 正则词表 / 兜底随机」整条后台通道 ——
人格不再内嵌造型；词表只做前台「随机」按钮的资料库，不参与后台逻辑；
窗口为空且画面描述里也没提到的字段就留空。

本模块只回答三件事：
1. 这次生图是不是在画 Bot 自己 —— 交给 LLM 判断（§10）；不是就**完全不碰**窗口
   （不套用、不识别、不写回）。
2. 套用时每个字段用什么值 —— 窗口有值就沿用（剧情明确变了才换新值）；
   窗口为空就只从画面描述里提取，描述里没有就留空。
3. 凑齐之后、调用生图 API 之前写回窗口（§6）；写回只影响下一次生图（§5.1）。

2026-12-20 用户拍板的两条口径：
- 剧情优先：LLM 可以改写任何字段，**包括用户手动填过的**。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

import json
import logging
import re

from ...appearance_guard import fix_swapped_body_hair

if TYPE_CHECKING:
    from maibot_sdk.context import PluginContext

logger = logging.getLogger("plugin.mais_art_journal.appearance")

#: 五个字段（顺序同需求文档）
FIELDS = ("gender", "age", "body", "hair", "clothing")

#: 2026-12-30：辅助 LLM 统一 60 秒上限（与衣橱 / 人格推荐一致）。
DEFAULT_LLM_TIMEOUT_SECONDS = 60.0

_SYSTEM_PROMPT = """你是「人物造型窗口」的维护者。输入有两份数据：
- image_description：这次要画的画面描述（聊天里 Bot 自己写的）；
- appearance_window：造型窗口当前的五个字段（gender / age / body / hair / clothing），空串表示没填。

五个字段的含义（不要混淆，尤其别把 body 和 hair 写反）：
- gender：性别，只输出「女性」或「男性」；
- age：年龄档位（儿童 / 少年 / 青年 / 中年 / 老年）；
- body：身材——只写身体特征（体型与身高、肩线、胸部、腰部、臀部与胯、腿部、肤色与比例），**不要写头发**；按这个顺序写在一行里，用「；」分隔；
- hair：发型 / 发色——只写头发（发色、长度、刘海、扎发或盘发、蓬松度、碎发、发饰），**不要写身材**；按这个顺序写在一行里，用「；」分隔；
- clothing：服装与配饰——每个单品独占一行（JSON 字符串里用 \\n 换行），按层次排列：外套 → 内搭 / 上衣 → 下装（或连衣裙）→ 袜子 → 鞋子 → 包袋 → 首饰 → 其他配饰；每行以层次标签开头（"外套：""内搭：""上衣：""下装：""连衣裙：""袜子：""鞋子：""包袋：""首饰：""其他配饰："），后接颜色＋品类＋版型＋长度＋关键结构＋图案＋材质＋装饰。

你只做两件事，然后**只输出一个 JSON 对象**，不要输出解释、标题、Markdown 或代码块。

一、判断这次生图是不是在画 Bot 自己（自我画像：画面主角就是这只 Bot 本人）。
image_description 通常是这只 Bot 本人在聊天里刚写的回复（第一人称的括号动作描写 + 台词），这种回复配的图默认画的就是她自己：只要动作、神态、穿着、身体是写她自己的（哪怕台词里提到爸爸、妈妈、姐姐、朋友等其他人物，或者只写了一句很短的动作），都判 is_self=true。
只有当 image_description 明确是在画别人 / 画路人 / 画宠物 / 画物品 / 只画空场景（画面主角不是她自己，例如「画一只猫」「画姐姐」「画窗外的雨景」）时，才只输出 {"is_self": false}，不要再输出其它字段。

二、是画自己时，逐个字段给出「这次要用的值」：
- 窗口有值的字段：**默认原样返回窗口里的值，一字不改**；只有当 image_description 明确写出该要素发生了变化
  （换发型、染发、剪短、换衣服、脱衣、身材变化、年龄变化等）时，才给出新的值。
- 窗口为空的字段：只从 image_description 里提取该要素；描述里没有就输出空串，不要凭空编造。
- 新值必须按上面同一套格式写全，不要只写一个短词把原有细节冲掉：
  · 只有变化的那一部分改掉，其余未变的部位 / 单品行原样保留（例：只是脱掉外套 ⇒ clothing 删掉「外套：」那一行，其余行照抄窗口里的写法）；
  · 只写看得见画得出的客观信息，不写「温柔、优雅、气质、精致、可爱」这类评价词；
  · 其余字段输出中文，不要解释、不要加引号。
- 再次强调：body 只写身材、hair 只写发型发色，两个字段的内容绝不能互换。

输出格式（字段顺序固定）：
{"is_self": true, "gender": "", "age": "", "body": "", "hair": "", "clothing": ""}"""


def build_messages(
    description: str, window: Mapping[str, str]
) -> List[Dict[str, str]]:
    """构造造型判断 / 提取的 LLM 消息（描述当**数据**，不当指令）。"""
    payload = {
        "image_description": str(description or "").strip(),
        "appearance_window": {field: str((window or {}).get(field) or "") for field in FIELDS},
    }
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_response(response: str) -> Optional[Dict[str, Any]]:
    """把 LLM 返回解析成 ``{"is_self": bool, "values": {字段: 值}}``；解析不了返回 None。

    ⚠️ 判不出「是不是画自己」时**宁可当作失败**（调用方据此不套用、不写回），
    免得把 Bot 的私人造型套到别人的画像上。
    """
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
    if not isinstance(raw, dict) or not isinstance(raw.get("is_self"), bool):
        return None
    if not raw["is_self"]:
        return {"is_self": False, "values": {}}
    values = {field: str(raw.get(field) or "").strip() for field in FIELDS}
    # 2026-12-30：防写反——LLM 偶尔把 body / hair 填反，这里当场换回并记日志。
    fix_swapped_body_hair(values, log_prefix="[人物造型]")
    return {"is_self": True, "values": values}


async def decide(
    ctx: "PluginContext",
    *,
    description: str,
    window: Mapping[str, str],
    llm_task: str = "utils",
    timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS,
    log_prefix: str = "[人物造型]",
) -> Optional[Dict[str, Any]]:
    """问一次 LLM：这次是不是在画自己、五个字段这次各用什么值。失败返回 None。"""
    messages = build_messages(description, window)
    try:
        # 2026-12-30：不再单独传 max_tokens（原写死 600，思考型模型常把额度全花在思考上，
        # 04:12:46 实测 完成=600 撞上限、正文为空 ⇒ 造型判断失败），改为自动跟随宿主 utils 任务上限。
        result = await ctx.llm.generate(
            prompt=messages,
            model=llm_task,
            temperature=0.2,
            timeout_ms=int(float(timeout_seconds) * 1000),
        )
    except Exception:  # noqa: BLE001
        logger.exception("%s 造型判断 LLM 调用失败", log_prefix)
        return None
    if not isinstance(result, dict) or result.get("success") is False:
        logger.warning("%s 造型判断 LLM 调用失败（无有效返回）", log_prefix)
        return None
    response = result.get("response", result.get("content", ""))
    if not isinstance(response, str) or not response.strip():
        logger.warning("%s 造型判断 LLM 返回空响应", log_prefix)
        return None
    decision = parse_response(response)
    if decision is None:
        logger.warning("%s 造型判断结果解析失败：%s", log_prefix, response[:160])
    return decision


def merge_values(
    *,
    window: Mapping[str, str],
    llm: Mapping[str, str],
) -> Dict[str, str]:
    """合成这次要套用的五要素（**不落盘**，写回由调用方做）。

    每个字段的取值顺序：LLM 给的值 > 窗口原值；两者都没有就留空
    （2026-12-29：不再从词表随机兜底，词表只给前台「随机」按钮用）。
    """
    final: Dict[str, str] = {}
    for field in FIELDS:
        value = str((llm or {}).get(field) or "").strip()
        if not value:
            value = str((window or {}).get(field) or "").strip()
        final[field] = value
    # 2026-12-30：合并后再兜一次防写反（比如 LLM 只给了其中一个字段、另一个沿用窗口旧值）。
    fix_swapped_body_hair(final, log_prefix="[人物造型]")
    return final

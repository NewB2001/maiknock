"""消息层造型更新（2026-12-21）：与生图彻底解耦。

聊天台词/回复里提到造型变化时，自动更新对应角色的「人物造型」（character_appearance）。
不依赖生图概率、不依赖 apply_appearance、不依赖是否真的出图——生图设为 0 也照常更新。

两段式（方案二）：
  1. 正则预筛：台词命中 appearance_change_keywords.toml 任一触发词才继续，零 token 成本；
  2. LLM 判断：明确改变才写回，含糊不更新（沿用「窗口有值就固定，剧情明确变化才更新」）。

写回只动 LLM 明确给出的字段；source='chat' 标记来源，供冲突仲裁参考。
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

from .appearance import FIELDS
from ...appearance_guard import fix_swapped_body_hair

if TYPE_CHECKING:
    from maibot_sdk.context import PluginContext

logger = logging.getLogger("plugin.mais_art_journal.appearance_chat")

# ── 预筛词表（按 mtime 热读，改完即生效）──────────────────────────────
_KEYWORDS_PATH = (
    Path(__file__).resolve().parents[1]
    / "prompts" / "templates" / "appearance_change_keywords.toml"
)
_kw_cache: tuple[float, List[str]] = (0.0, [])
_kw_lock = threading.Lock()


def _load_triggers() -> List[str]:
    """读触发词表，拉平成一个词列表（长词在前，避免短词抢匹配）。"""
    try:
        import tomllib
        mtime = _KEYWORDS_PATH.stat().st_mtime
    except Exception as exc:  # noqa: BLE001
        logger.warning("造型触发词表读不到：%r", exc)
        return []
    global _kw_cache
    with _kw_lock:
        if _kw_cache[0] == mtime:
            return _kw_cache[1]
        try:
            with _KEYWORDS_PATH.open("rb") as fh:
                data = tomllib.load(fh)
        except Exception as exc:  # noqa: BLE001
            logger.warning("造型触发词表解析失败：%r", exc)
            return _kw_cache[1]
        words: List[str] = []
        for group in data.values():
            if isinstance(group, list):
                words.extend(str(w).strip() for w in group if str(w).strip())
        words = sorted(set(words), key=len, reverse=True)
        _kw_cache = (mtime, words)
        return words


def prefilter(text: str) -> bool:
    """台词是否命中造型变化触发词（命中不代表一定变，只是值得问一次 LLM）。"""
    if not text or not str(text).strip():
        return False
    for word in _load_triggers():
        if word in text:
            return True
    return False


# ── LLM 判断 ─────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """你是「角色造型变化」的判定员。输入一位角色刚说的话（台词）和她当前的造型。
判断：这段话是否**明确**说明这位角色的造型发生了变化（换发型/染发/剪短/换衣服/脱下/穿上/身材明显变化等）。

只输出一个 JSON 对象，不要解释、标题、Markdown 或代码块。
- 没有明确变化（只是提到衣服/头发、或描述别人、或泛泛而谈）⇒ {"changed": false}
- 明确变化 ⇒ {"changed": true, ...只给出变化了的字段的新值...}
  字段只允许：gender / age / body / hair / clothing；没变的字段**不要出现**在输出里。

新值必须按当前造型的同一套格式写全（不要只写一个短词，把原有细节冲掉）：
身材硬规则（写 body 或 values.body 时必须遵守，优先于其它写法要求）：
- 禁止任何强化女性曲线、丰满度、性感体型的标签：中文如「丰满」「丰腴」「曲线分明」「曲线好」「腰臀比突出」「丰胸」「翘臀」「肉感」「有肉感」「肉感大腿」「轮廓分明的锁骨」「纤细腰身配明显腰臀曲线」「挺翘」「圆润上翘」「乳沟明显」；英文如 voluptuous、curvy、pronounced waist-to-hip curve、full breasts、rounded hips、fleshy thighs、healthy fullness、tapered waist、clearly defined collarbones、hourglass、plump、thick thighs，全部禁用；也不要用近义词绕开（把「丰满」换成「丰腴」「有肉感」「曲线好」同样不行）。
- 即使台词 / 画面 / 当前造型里写了这些词，也必须改写成同一角色的中性客观体型描述，不得原样照抄进 body。
- 禁止「精确身高 + 曲线标签」的设定表写法（如 tall and voluptuous at 168 cm）；身高写成「身高约一米六八」这类自然叙述即可。
- 用中性、客观的体型叙述带出角色特征（如纤细、娇小、瘦削、肩线平直、臀部窄小、双腿修长笔直、胸部小巧平缓、胸部中等、大腿略粗），只写客观形态与比例，不堆身体部位的形容词、不列曲线参数。
- 边界：角色本身的客观设定照常保留（矮小、纤细、瘦小胸型、中等身材等），禁的只是曲线强化词和设定表式体型罗列。
- body（身材）：一行，按「体型与身高→肩线→胸部→腰部→臀部与胯→腿部→肤色与整体比例」顺序，用「；」分隔；用中性客观形态词，严格遵守上面的身材硬规则；
- hair（发型 / 发色）：一行，按「发色→长度→刘海→扎发或盘发→蓬松度→碎发→发饰」顺序，用「；」分隔；
- clothing（服装与配饰）：每个单品独占一行（JSON 字符串里用 \\n 换行），按层次排列——外套 → 内搭 / 上衣 → 下装（或连衣裙）→ 袜子 → 鞋子 → 包袋 → 首饰 → 其他配饰；每行以层次标签开头（"外套：""内搭：""上衣：""下装：""连衣裙：""袜子：""鞋子：""包袋：""首饰：""其他配饰："），后接「颜色＋品类＋版型＋长度＋关键结构＋图案＋材质＋装饰」；
- 只写看得见画得出的客观信息：写颜色、形状、长度、位置、数量、材质、图案、装饰，不写"温柔、优雅、气质、精致、可爱"这类评价词；
- 发生变化时只改相关部分，其余未变的部位 / 单品行原样保留、照抄当前造型里的写法：
  · 例：台词"我把外套脱了"，当前 clothing 有一行「外套：米白色毛呢大衣…」⇒ 删掉「外套：」那一行，其余各行照抄；
  · 例：台词"我把头发剪短了"⇒ hair 按固定顺序给出新的完整发型（发色沿用原发色），其余部位照旧；
  · 例：台词"我换上了黑色连衣裙"⇒ clothing 给出新的完整搭配（原上衣 + 下装两行换成「连衣裙：…」一行），其它层次按原造型保留；
  · 例：台词"我戴上了一条项链"⇒ clothing 在现有各行后面加一行「首饰：…」，原有单品行照抄；
- 值里不要写解释、不要加引号。

严格口径：
1. 「她换了发型」这种描述**别人**的不算自己变化 ⇒ changed=false。
2. 只有说话人自己明确说「我剪短了/我把外套脱了/我染成金色」这类才算。
3. 同一段话里既有自己又有别人时，只判断说话人自己。
4. 拿不准一律 changed=false。"""

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _parse_decision(response: str) -> Optional[Dict[str, Any]]:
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
    if not isinstance(raw, dict) or not isinstance(raw.get("changed"), bool):
        return None
    if not raw["changed"]:
        return {"changed": False, "fields": {}}
    fields = {
        field: str(raw.get(field) or "").strip()
        for field in FIELDS
        if str(raw.get(field) or "").strip()
    }
    # 2026-12-30：同一次台词里 body / hair 都给了且写反时换回来（只给了单个字段不判）。
    fix_swapped_body_hair(fields, log_prefix="[造型更新]")
    return {"changed": True, "fields": fields}


async def decide_change(
    ctx: "PluginContext",
    *,
    text: str,
    speaker_name: str,
    window: Mapping[str, str],
    llm_task: str = "utils",
    timeout_seconds: float = 60.0,
) -> Optional[Dict[str, Any]]:
    """问一次 LLM：这段台词是否明确改变了说话人的造型。失败返回 None。"""
    payload = {
        "speaker": str(speaker_name or "").strip(),
        "line": str(text or "").strip(),
        "current_appearance": {
            field: str((window or {}).get(field) or "") for field in FIELDS
        },
    }
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    try:
        # 2026-12-30：不再单独传 max_tokens（原 400，思考型模型易撞额度），跟随宿主 utils 上限；
        # 超时默认 20 秒 → 60 秒（实测 20 秒常被 RPC 掐断：12-26 04:54、12-27 16:33）。
        result = await ctx.llm.generate(
            prompt=messages, model=llm_task, temperature=0.2,
            timeout_ms=int(float(timeout_seconds) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("造型变化判断 LLM 调用失败：%r", exc)
        return None
    if not isinstance(result, dict) or result.get("success") is False:
        return None
    response = result.get("response", result.get("content", ""))
    return _parse_decision(response)

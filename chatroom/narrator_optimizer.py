"""注入旁白「优化旁白」：用宿主辅助 LLM 按模板润色用户写的剧情旁白。

- 不经过 Bot 对话轮次、不写账本、不动剧情时间 —— 纯文本改写，结果回填前端输入框。
- 模板按风格分两套：SFW → templates/narrator_optimize_zh.txt；
  NSFW → templates/NSFW/narrator_optimize_zh.txt（内容由用户自行填写）。
- 模板按文件 mtime 热读：改模板保存即生效，无需重载插件。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from maibot_sdk.context import PluginContext  # noqa: F401

logger = logging.getLogger("plugin.maiknock.webui_companion")

# 旁白至少需要「超过 5 个字」（按去空白后的字符数算）才能触发优化
MIN_NARRATION_CHARS = 5

# 2026-12-21：输入框空 / 太短、但聊天里已有正常幕时不再拦（跟前端「无米之炊」门禁同一口径：
# 有正常幕 **或** 输入框有 >5 字参考内容就能用）。模板写的是「改写草稿」，
# 没草稿时补这一句，让模型直接据最近几幕写一段新旁白（不改用户自己的模板文件）。
_DRAFT_FROM_BEATS_HINT = (
    "\n\n⚠️ 本次 narration 为空或过短，没有可改写的草稿：不要输出空内容，也不要拒绝或反问。"
    "请直接根据 recent_beats 的场景、人物与气氛（以及 time_skip）写出一段**新的**剧情旁白，"
    "其余规则照旧（称呼用 characters 里的名字、第三人称、不替角色写台词、不加前缀）。"
)

LLM_TASK = "utils"
LLM_TEMPERATURE = 0.7
# 2026-12-28：与精简替我想 / 语气导演统一对齐到 1536（日志实测旁白最高 338，
# 余量超过 4 倍；不降到 1024 是给思考型模型留双倍安全垫）。
LLM_MAX_TOKENS = 1536
# 2026-12-30：辅助 LLM 超时统一 60 秒上限（原 40 秒）。
LLM_TIMEOUT_SECONDS = 60.0
_TOKEN_LIMIT_MESSAGE = "模型把输出额度全花在思考上了，旁白没写完整，再点一次试试"
MAX_NARRATION_OUTPUT_CHARS = 4000

_TEMPLATES_DIR = Path(__file__).resolve().parent / "prompts" / "narrator" / "templates"
_TEMPLATE_FILES = {
    "sfw": "narrator_optimize_zh.txt",
    "nsfw": "NSFW/narrator_optimize_zh.txt",
}
_STYLE_LABELS = {"sfw": "SFW", "nsfw": "NSFW"}
_TEMPLATE_CACHE: Dict[str, Dict[str, Any]] = {}


def narrator_template_path(style: str = "sfw") -> Path:
    """对应风格的模板文件路径（不校验是否存在）。"""
    key = "nsfw" if str(style or "").strip().lower() == "nsfw" else "sfw"
    return _TEMPLATES_DIR / _TEMPLATE_FILES[key]


def load_narrator_template(style: str = "sfw") -> Tuple[str, str]:
    """按 mtime 热读旁白模板，返回 (内容, 错误信息)。"""
    key = str(style or "sfw").strip().lower()
    if key not in _TEMPLATE_FILES:
        return "", f"不支持的旁白模板风格：{style}"
    path = narrator_template_path(key)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return "", f"{_STYLE_LABELS[key]} 旁白模板文件不存在：{path}"
    cached = _TEMPLATE_CACHE.get(key)
    if cached and cached["path"] == str(path) and cached["mtime"] == mtime:
        return cached["content"], ""
    try:
        content = path.read_text(encoding="utf-8").strip()
    except Exception as exc:  # noqa: BLE001
        return "", f"读取 {_STYLE_LABELS[key]} 旁白模板失败：{exc}"
    if not content:
        return "", f"{_STYLE_LABELS[key]} 旁白模板内容为空，请先填写：{path}"
    _TEMPLATE_CACHE[key] = {"path": str(path), "mtime": mtime, "content": content}
    return content, ""


def _time_skip_payload(number: Any, unit: Any, direction: Any) -> Optional[Dict[str, Any]]:
    """把时间设定整理成 {"direction": "forward|back", "amount": N, "unit": "日/时/分"}；没设返回 None。"""
    try:
        amount = int(number or 0)
    except (TypeError, ValueError):
        amount = 0
    unit_text = str(unit or "").strip()
    if amount <= 0 or unit_text not in {"日", "时", "分"}:
        return None
    dir_text = "back" if str(direction or "").strip().lower() == "back" else "forward"
    return {"direction": dir_text, "amount": amount, "unit": unit_text}


def _normalize_recent_beats(recent: Any) -> List[str]:
    """最近正常幕对话：最多 3 幕，按时间从早到晚，每幕一条字符串。"""
    if not isinstance(recent, (list, tuple)):
        return []
    beats: List[str] = []
    for item in list(recent)[-3:]:
        text = str(item or "").strip()
        if text:
            beats.append(text[:2000])
    return beats


def _normalize_characters(characters: Any) -> List[str]:
    """当前聊天流的角色名单（「名字（身份）」，Bot / 傀儡Bot / 我的角色），最多 20 个。"""
    if not isinstance(characters, (list, tuple)):
        return []
    names: List[str] = []
    for item in list(characters)[:20]:
        text = str(item or "").strip()
        if text and text not in names:
            names.append(text[:64])
    return names


_PREFIXES = (
    "旁白：", "旁白:", "台词：", "台词:", "优化后：", "优化后:", "改写后：", "改写后:",
    "Output:", "output:", "Narration:", "narration:", "Prompt:", "prompt:",
)


def _clean_narration(response: str) -> str:
    """清理 LLM 输出：去代码块、常见前缀、外层引号，保留多行结构。"""
    text = str(response or "").strip()
    changed = True
    while changed:
        changed = False
        fence_open = re.match(r"^```[a-zA-Z_-]*\s*\n?", text)
        if fence_open:
            text = text[fence_open.end():].lstrip()
            changed = True
            continue
        if text.endswith("```"):
            text = text[:-3].rstrip()
            changed = True
            continue
        for prefix in _PREFIXES:
            if text.startswith(prefix):
                text = text[len(prefix):].lstrip()
                changed = True
                break
    if len(text) >= 2:
        if text[0] == "“" and text[-1] == "”":
            text = text[1:-1].strip()
        elif text[0] == text[-1] and text[0] in {'"', "'"}:
            text = text[1:-1].strip()
    lines = [line.strip() for line in text.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    cleaned: List[str] = []
    for line in lines:
        if not line and cleaned and not cleaned[-1]:
            continue
        cleaned.append(line)
    return "\n".join(cleaned)


async def optimize_narrator(
    plugin: Any,
    text: str,
    *,
    style: str = "sfw",
    number: Any = 0,
    unit: Any = "",
    direction: Any = "forward",
    recent: Any = None,
    characters: Any = None,
    log_prefix: str = "[旁白优化]",
    timeout_seconds: float = LLM_TIMEOUT_SECONDS,
) -> Tuple[bool, str]:
    """按模板优化旁白，返回 (成功, 优化后的旁白或错误信息)。"""
    raw = str(text or "").strip()
    compact_len = len(re.sub(r"\s+", "", raw))
    beats = _normalize_recent_beats(recent)
    # 2026-12-21：门禁 = 有正常幕（recent_beats 非空）**或** 草稿 >5 字；两者皆无才拦
    if compact_len <= MIN_NARRATION_CHARS and not beats:
        if compact_len == 0:
            return False, "请先写入剧情旁白，再点优化。"
        return False, f"字数不够：旁白至少需要超过 {MIN_NARRATION_CHARS} 个字（当前 {compact_len} 字）。"

    style_key = "nsfw" if str(style or "").strip().lower() == "nsfw" else "sfw"
    template, template_error = load_narrator_template(style_key)
    if template_error:
        return False, template_error

    system_prompt = template
    if compact_len <= MIN_NARRATION_CHARS:
        system_prompt = template + _DRAFT_FROM_BEATS_HINT

    payload = {
        "narration": raw,
        "time_skip": _time_skip_payload(number, unit, direction),
        "characters": _normalize_characters(characters),
        "recent_beats": beats,
    }
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]

    ctx = getattr(plugin, "ctx", None)
    llm = getattr(ctx, "llm", None)
    if llm is None or not hasattr(llm, "generate"):
        return False, "当前宿主不支持 llm.generate 能力，无法优化旁白"

    logger.info(
        "%s 开始优化旁白（风格=%s，字数=%d，时间=%s，参考幕数=%d）",
        log_prefix, style_key.upper(), compact_len, payload["time_skip"], len(payload["recent_beats"]),
    )
    try:
        result = await llm.generate(
            prompt=messages,
            model=LLM_TASK,
            temperature=LLM_TEMPERATURE,
            max_tokens=LLM_MAX_TOKENS,
            timeout_ms=int(timeout_seconds * 1000),
        )
        if not isinstance(result, dict) or result.get("success") is False:
            error_text = str((result or {}).get("error") or "LLM 调用失败")
            raise RuntimeError(error_text)
        response = result.get("response", result.get("content", ""))
        try:
            used = int(result.get("completion_tokens") or 0)
        except (TypeError, ValueError):
            used = 0
        hit_limit = used >= LLM_MAX_TOKENS
        reasoning_only = str(result.get("reasoning") or "").strip()
        if not isinstance(response, str) or not response.strip():
            if hit_limit or reasoning_only:
                raise ValueError(_TOKEN_LIMIT_MESSAGE)
            raise ValueError("LLM 返回空响应")
        cleaned = _clean_narration(response)
        if not cleaned or cleaned.startswith(("{", "[")) or len(cleaned) > MAX_NARRATION_OUTPUT_CHARS:
            raise ValueError(_TOKEN_LIMIT_MESSAGE if hit_limit else "LLM 返回无效旁白")
        logger.info("%s 旁白优化完成（%d 字 → %d 字）", log_prefix, compact_len, len(cleaned))
        return True, cleaned
    except Exception as exc:  # noqa: BLE001
        logger.exception("%s 旁白优化失败", log_prefix)
        return False, f"旁白优化失败：{exc}"

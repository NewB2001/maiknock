"""纯我的角色「精简版替我想」：用宿主辅助 LLM 按模板起草/润色我这一句台词。

- 不经过 Bot 对话轮次（没有 bot_id 也能用），不写账本、不改时间；
- 模板按风格分两套：SFW → templates/role_line_zh.txt；NSFW → templates/NSFW/role_line_zh.txt（内容由用户自行填写）；
- 模板按 mtime 热读；上下文复用「优化旁白」的最近正常幕/角色名单整理规则。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, List, Optional, Tuple

from .narrator_optimizer import (
    _clean_narration as _clean_text,
    _normalize_characters,
    _normalize_recent_beats,
)

logger = logging.getLogger("plugin.maiknock.webui_companion")

LLM_TASK = "utils"
LLM_TEMPERATURE = 0.8
#: 2026-12-22：512 太小——NSFW 模板要求 200 字，abliterated 模型常撞上限被截断，
#: 输出变成空响应或半个【】，表现为「【】空空如也」或「点了没反应」。
#: 从 512→1024→2048；2026-12-28 与旁白/语气导演统一对齐到 1536（日志实测最高 700，
#: 留出 2 倍余量；不降到 1024 是因历史上思考型模型在 1024 下仍偶发撞满）。
LLM_MAX_TOKENS = 1536
# 2026-12-30：辅助 LLM 超时统一 60 秒上限（原 40 秒）。
LLM_TIMEOUT_SECONDS = 60.0
MAX_INPUT_CHARS = 2000
MAX_OUTPUT_CHARS = 600
#: 撞输出额度/正文为空时的用户可见说法（2026-12-28）
_TOKEN_LIMIT_MESSAGE = "模型把输出额度全花在思考上了，台词没写完整，再点一次试试"
#: 空响应/截断/空【】时最多重试几次（第二次降温度）。
_LLM_ATTEMPTS = 2


def _valid_novel_format(text: str) -> bool:
    """小说体：必须有非空【内心】（2026-12-22 修「【】空空如也」）。

    LLM 撞 token 上限时会输出截断的「【...」或空「【】」，都不能回填给用户。
    """
    match = re.search(r"【([^】]*)】", text)
    if not match:
        return False
    return bool(match.group(1).strip())

_TEMPLATES_DIR = Path(__file__).resolve().parent / "prompts" / "role_line" / "templates"
_TEMPLATE_FILES = {
    "sfw": "role_line_zh.txt",
    "nsfw": "NSFW/role_line_zh.txt",
}
_STYLE_LABELS = {"sfw": "SFW", "nsfw": "NSFW"}
_TEMPLATE_CACHE: dict[str, dict[str, Any]] = {}


def role_line_template_path(style: str = "sfw") -> Path:
    key = "nsfw" if str(style or "").strip().lower() == "nsfw" else "sfw"
    return _TEMPLATES_DIR / _TEMPLATE_FILES[key]


def load_role_line_template(style: str = "sfw") -> Tuple[str, str]:
    """按 mtime 热读台词模板，返回 (内容, 错误信息)。"""
    key = str(style or "sfw").strip().lower()
    if key not in _TEMPLATE_FILES:
        return "", f"不支持的台词模板风格：{style}"
    path = role_line_template_path(key)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return "", f"{_STYLE_LABELS[key]} 台词模板文件不存在：{path}"
    cached = _TEMPLATE_CACHE.get(key)
    if cached and cached["path"] == str(path) and cached["mtime"] == mtime:
        return cached["content"], ""
    try:
        content = path.read_text(encoding="utf-8").strip()
    except Exception as exc:  # noqa: BLE001
        return "", f"读取 {_STYLE_LABELS[key]} 台词模板失败：{exc}"
    if not content:
        return "", f"{_STYLE_LABELS[key]} 台词模板内容为空，请先填写：{path}"
    _TEMPLATE_CACHE[key] = {"path": str(path), "mtime": mtime, "content": content}
    return content, ""


async def optimize_role_line(
    plugin: Any,
    text: str,
    *,
    role_name: str = "",
    persona_label: str = "",
    style: str = "sfw",
    scope: str = "",
    novel_style: bool = True,
    recent: Any = None,
    characters: Any = None,
    other_lines: Any = None,
    log_prefix: str = "[精简替我想]",
    timeout_seconds: float = LLM_TIMEOUT_SECONDS,
) -> Tuple[bool, str]:
    """起草/润色「我」的台词，返回 (成功, 台词或错误信息)。"""
    raw = str(text or "").strip()
    if len(raw) > MAX_INPUT_CHARS:
        return False, f"输入的台词太长了（{len(raw)} 字，上限 {MAX_INPUT_CHARS} 字）"
    style_key = "nsfw" if str(style or "").strip().lower() == "nsfw" else "sfw"
    template, template_error = load_role_line_template(style_key)
    if template_error:
        return False, template_error

    recent_beats = _normalize_recent_beats(recent)
    # 2026-12-28：标签式窗口里其他消息标签已写好的台词（「角色名：内容」）。
    #   它们是其他角色说的话，不是「我」的草稿；模板会按 other_lines 单独标注。
    others: List[str] = []
    if isinstance(other_lines, (list, tuple)):
        for item in other_lines:
            text_item = str(item or "").strip()
            if text_item:
                others.append(text_item[:1000])
    others = others[:20]
    compact = "".join(raw.split())
    if not recent_beats and len(compact) <= 5 and not others:
        return False, "既没有正常幕，输入框也没有超过 5 个字的参考内容，替我想无从下手；先写一句或先聊几句再试。"
    payload = {
        "input": raw,
        "role": str(role_name or "").strip(),
        "persona_label": str(persona_label or "").strip(),
        "scope": str(scope or "").strip(),
        "novel_style": bool(novel_style),
        "characters": _normalize_characters(characters),
        "recent_beats": recent_beats,
        "other_lines": others,
    }
    messages = [
        {"role": "system", "content": template},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]

    ctx = getattr(plugin, "ctx", None)
    llm = getattr(ctx, "llm", None)
    if llm is None or not hasattr(llm, "generate"):
        return False, "当前宿主不支持 llm.generate 能力，无法帮你想台词"

    logger.info(
        "%s 开始（风格=%s，小说体=%s，输入%d字，参考幕数=%d）",
        log_prefix, style_key.upper(), bool(novel_style), len(raw), len(recent_beats),
    )
    last_error = ""
    for attempt in range(_LLM_ATTEMPTS):
        # 2026-12-22：第二次降温度，减少整流空响应/格式漂移。
        temperature = LLM_TEMPERATURE if attempt == 0 else LLM_TEMPERATURE * 0.6
        try:
            result = await llm.generate(
                prompt=messages,
                model=LLM_TASK,
                temperature=temperature,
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
            cleaned = _clean_text(response)
            if not cleaned or cleaned.startswith(("{", "[")) or len(cleaned) > MAX_OUTPUT_CHARS:
                raise ValueError(_TOKEN_LIMIT_MESSAGE if hit_limit else "LLM 返回无效台词")
            # 2026-12-22：小说体要求【】内心非空。空【】/截断的半个【】都判无效，
            # 触发重试；别把「【】空空如也」的草稿回填给用户。
            if novel_style and not _valid_novel_format(cleaned):
                raise ValueError(
                    _TOKEN_LIMIT_MESSAGE if hit_limit else "台词缺少有效的【内心】部分"
                )
            if attempt:
                logger.info("%s 第 %d 次重试成功", log_prefix, attempt + 1)
            logger.info("%s 完成（%d 字）", log_prefix, len(cleaned))
            return True, cleaned
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            logger.warning("%s 第 %d/%d 次失败：%s", log_prefix, attempt + 1, _LLM_ATTEMPTS, last_error)
    logger.error("%s 最终失败：%s", log_prefix, last_error)
    return False, f"帮你想台词失败：{last_error}"

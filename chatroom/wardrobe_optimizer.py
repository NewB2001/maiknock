"""衣橱「AI 自动推荐」（2026-12-29）：按用户一句「想要的描述」填出人物造型五项。

需求文档《人物造型-2026-12-22》§15.2「AI 自动推荐」：
- 独立提示词模板：chatroom/prompts/wardrobe/templates/wardrobe_recommend.txt（按 mtime 热读）；
- 不做 SFW / NSFW 分支：尺度中性，严格遵从描述框里用户的「许愿」；
- 名字撞车本地兜底：不把现有名字塞进提示词、不让模型加随机后缀；模型只起简短基础名，
  重名时本地自动加数字后缀 2、3…；
- 修改模式（outfit_id 非空）：以现有五要素为底，结合描述补充 / 改写，名字保持不变；
- 新增模式：填出五要素 + 新名字（本地去重）。

只返回建议值，不直接落库：前端回填操作区后走「有造型名字才自动保存」那条老路。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

logger = logging.getLogger("plugin.maiknock.webui_companion")

LLM_TASK = "utils"
LLM_TEMPERATURE = 0.8
#: 输出只是一个小 JSON（名字 + 五项，百来字）；与精简替我想 / 旁白 / 语气导演同档 1536，
#: 给思考型模型留足余量（历史上 1024 下偶发撞满）。
LLM_MAX_TOKENS = 1536
LLM_TIMEOUT_SECONDS = 40.0
MAX_INPUT_CHARS = 2000
MAX_FIELD_CHARS = 300
MAX_NAME_CHARS = 24
#: 撞输出额度时的用户可见说法（与替我想 / 旁白同款口径）
_TOKEN_LIMIT_MESSAGE = "模型把输出额度全花在思考上了，造型没写完整，再点一次试试"
#: 空响应 / 截断 / 格式不对时最多重试几次（第二次降温度）
_LLM_ATTEMPTS = 2

_TEMPLATES_DIR = Path(__file__).resolve().parent / "prompts" / "wardrobe" / "templates"
_TEMPLATE_FILE = "wardrobe_recommend.txt"
_TEMPLATE_CACHE: Dict[str, Dict[str, Any]] = {}

GENDER_VALUES = ("female", "male")
AGE_VALUES = ("", "child", "teen", "young", "middle", "elder")
TEXT_FIELDS = ("body", "hair", "clothing")

_GENDER_ALIASES = {
    "female": "female", "女": "female", "女性": "female", "girl": "female", "woman": "female",
    "male": "male", "男": "male", "男性": "male", "boy": "male", "man": "male",
}
_AGE_ALIASES = {
    "": "", "auto": "", "自动": "", "自动跟随剧情": "",
    "child": "child", "儿童": "child", "小孩": "child", "幼女": "child", "幼童": "child",
    "teen": "teen", "teenager": "teen", "少年": "teen", "少女": "teen", "青少年": "teen",
    "young": "young", "young adult": "young", "青年": "young", "成年": "young",
    "middle": "middle", "middle-aged": "middle", "中年": "middle",
    "elder": "elder", "elderly": "elder", "老年": "elder", "老人": "elder",
}


def template_path() -> Path:
    return _TEMPLATES_DIR / _TEMPLATE_FILE


def load_wardrobe_template() -> Tuple[str, str]:
    """按 mtime 热读衣橱推荐模板，返回 (内容, 错误信息)。"""
    path = template_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return "", f"衣橱推荐模板文件不存在：{path}"
    cached = _TEMPLATE_CACHE.get("tpl")
    if cached and cached["path"] == str(path) and cached["mtime"] == mtime:
        return cached["content"], ""
    try:
        content = path.read_text(encoding="utf-8").strip()
    except Exception as exc:  # noqa: BLE001
        return "", f"读取衣橱推荐模板失败：{exc}"
    if not content:
        return "", f"衣橱推荐模板内容为空，请先填写：{path}"
    _TEMPLATE_CACHE["tpl"] = {"path": str(path), "mtime": mtime, "content": content}
    return content, ""


def dedupe_outfit_name(base: str, existing_names: Iterable[str]) -> str:
    """基础名与衣橱现有名字重名时，本地加数字后缀 2、3、4…直到不重复。

    基础名自带数字尾巴（如「银发少女2」）时从去掉尾巴的词根开始递增，
    避免叠成「银发少女22」。
    """
    taken = {str(n or "").strip() for n in (existing_names or []) if str(n or "").strip()}
    name = str(base or "").strip()[:MAX_NAME_CHARS] or "新造型"
    if name not in taken:
        return name
    root = re.sub(r"\d+$", "", name).strip() or name
    suffix = 2
    while True:
        candidate = f"{root}{suffix}"
        if candidate not in taken:
            return candidate
        suffix += 1


def _clean_name(raw: Any) -> str:
    name = str(raw or "").strip().strip("\"'“”‘’「」『』【】")
    name = re.sub(r"\s+", "", name)
    return name[:MAX_NAME_CHARS]


def _normalize_gender(raw: Any) -> str:
    return _GENDER_ALIASES.get(str(raw or "").strip().lower(), "")


def _normalize_age(raw: Any) -> str:
    return _AGE_ALIASES.get(str(raw or "").strip().lower(), "")


def parse_response(response: str) -> Optional[Dict[str, str]]:
    """解析 LLM 返回的 JSON；格式不对 / 关键字段不合法 / 文本字段为空 ⇒ None。"""
    text = str(response or "").strip()
    if not text:
        return None
    text = re.sub(r"^```[a-zA-Z_-]*\s*|\s*```$", "", text).strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        raw = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None
    gender = _normalize_gender(raw.get("gender"))
    if gender not in GENDER_VALUES:
        return None
    age_raw = str(raw.get("age") or "").strip().lower()
    if age_raw not in _AGE_ALIASES:
        return None
    age = _normalize_age(age_raw)
    if age not in AGE_VALUES:
        return None
    out: Dict[str, str] = {"name": _clean_name(raw.get("name")), "gender": gender, "age": age}
    for field in TEXT_FIELDS:
        value = str(raw.get(field) or "").strip()
        if not value:
            return None
        out[field] = value[:MAX_FIELD_CHARS]
    return out


async def recommend_outfit(
    plugin: Any,
    description: str,
    *,
    mode: str = "create",
    existing: Optional[Mapping[str, Any]] = None,
    existing_names: Optional[Iterable[str]] = None,
    log_prefix: str = "[衣橱AI推荐]",
    timeout_seconds: float = LLM_TIMEOUT_SECONDS,
) -> Tuple[bool, Any]:
    """按描述推荐一套造型，返回 (成功, 字段字典 或 错误文案)。

    字段字典：{"mode", "outfit_id", "name", "gender", "age", "body", "hair", "clothing"}。
    修改模式名字沿用 existing.name；新增模式名字已按 existing_names 本地去重。
    """
    raw = str(description or "").strip()
    if not raw:
        return False, "先写一句你想要的造型描述，再点 AI 推荐"
    if len(raw) > MAX_INPUT_CHARS:
        return False, f"描述太长了（{len(raw)} 字，上限 {MAX_INPUT_CHARS} 字），精简一下再试"
    template, template_error = load_wardrobe_template()
    if template_error:
        return False, template_error

    is_update = str(mode or "").strip().lower() == "update" and isinstance(existing, Mapping)
    current = {
        field: str((existing or {}).get(field) or "").strip()
        for field in ("gender", "age", "body", "hair", "clothing")
    }
    payload = {
        "mode": "update" if is_update else "create",
        "description": raw,
        "existing": current,
    }
    messages = [
        {"role": "system", "content": template},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]

    ctx = getattr(plugin, "ctx", None)
    llm = getattr(ctx, "llm", None)
    if llm is None or not hasattr(llm, "generate"):
        return False, "当前宿主不支持 llm.generate 能力，没法帮你推荐造型"

    logger.info("%s 开始（模式=%s，描述%d字）", log_prefix, payload["mode"], len(raw))
    last_error = ""
    for attempt in range(_LLM_ATTEMPTS):
        # 第二次降温度，减少空响应 / 格式漂移。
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
                raise RuntimeError(str((result or {}).get("error") or "LLM 调用失败"))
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
                raise ValueError("模型没有返回内容，再点一次试试")
            parsed = parse_response(response)
            if parsed is None:
                raise ValueError(
                    _TOKEN_LIMIT_MESSAGE if hit_limit else "模型没按格式给出造型，换个描述再试一次"
                )
            if is_update:
                # 修改老内容：名字保持不变（用户想改名自己去名字框改）
                parsed["name"] = str(existing.get("name") or "").strip() or parsed["name"]
            else:
                parsed["name"] = dedupe_outfit_name(parsed["name"], existing_names or [])
            if attempt:
                logger.info("%s 第 %d 次重试成功", log_prefix, attempt + 1)
            logger.info("%s 完成（%s，名字=%s）", log_prefix, payload["mode"], parsed["name"])
            return True, {
                "mode": "update" if is_update else "create",
                "outfit_id": str(existing.get("outfit_id") or "") if is_update else "",
                "name": parsed["name"],
                "gender": parsed["gender"],
                "age": parsed["age"],
                "body": parsed["body"],
                "hair": parsed["hair"],
                "clothing": parsed["clothing"],
            }
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            logger.warning(
                "%s 第 %d/%d 次失败：%s", log_prefix, attempt + 1, _LLM_ATTEMPTS, last_error
            )
    logger.error("%s 最终失败：%s", log_prefix, last_error)
    return False, f"这次没推荐出来：{last_error}"

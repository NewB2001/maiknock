"""人格「许愿池 / AI 推荐」（2026-12-29）：按用户一句想法写出一套七要素人格。

需求文档《人格功能说明》§4.3：
- 独立提示词模板（按 mtime 热读，与旁白 / 台词同一套约定，SFW / NSFW 各一份、互相独立可单独改）：
  chatroom/prompts/personality/templates/personality_recommend.txt（SFW）
  chatroom/prompts/personality/templates/NSFW/personality_recommend.txt（NSFW）
- 七要素：name（当前人设）/ nickname（机器人昵称）/ persona（人格设定）/ behavior_style（行为风格）/
  reply_style（表达风格）/ group_chat_prompt（群聊提示词）/ private_chat_prompt（私聊提示词）；
- 另输出一段「简单造型描述」appearance_hint（性别、年龄、气质，约 15~40 字）：只用来交给衣橱 AI
  生成造型，不属于七要素、不保存进人格库、不写进 persona（2026-12-29：人格不再内嵌【】造型）；
- 尺度分支（2026-12-29）：随机区风格下拉选 nsfw → 读 NSFW 那份模板；选 sfw（默认）→ 读 SFW 那份模板；
  两份都是完整模板，不拼接、不加标记，SFW 永远不会带上 NSFW 的内容；
- 名字撞车本地兜底：不把现有名字塞进提示词；模型只起简短基础名，重名时本地加数字后缀 2、3…；
- 修改模式（preset_id 非空）：以现有七要素为底，结合描述改写，名字保持不变；
- 新增模式：填出七要素 + 新名字（本地去重）；
- 失败不往操作区填半成品，也不改动已有的人格。

只返回建议值，不直接落库：前端回填操作区后走「当前人设有值才自动保存」那条老路。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

logger = logging.getLogger("plugin.maiknock.webui_companion")

LLM_TASK = "utils"
LLM_TEMPERATURE = 0.8
#: 2026-12-29：不再单独设 max_tokens（不传，自动跟随宿主 utils 任务上限，当前 8192）。
#: 之前写死 6144，思考型模型（tokenhub-hy4-flash）会把额度全花在思考上、正文为空；
#: 宿主 utils 上限调大时这里自动跟着变。
LLM_TIMEOUT_SECONDS = 60.0
MAX_INPUT_CHARS = 2000
MAX_NAME_CHARS = 24
MAX_NICKNAME_CHARS = 24
MAX_FIELD_CHARS = 2000
#: 撞输出额度时的用户可见说法（与衣橱 / 替我想 / 旁白同款口径）
_TOKEN_LIMIT_MESSAGE = "模型把输出额度全花在思考上了，人格没写完整，再点一次试试"
#: 空响应 / 截断 / 格式不对时最多重试几次（第二次降温度）
_LLM_ATTEMPTS = 2

_TEMPLATES_DIR = Path(__file__).resolve().parent / "prompts" / "personality" / "templates"
#: 2026-12-29：与旁白 / 台词同一套约定，SFW / NSFW 各一份完整模板，互不拼接。
_TEMPLATE_FILES = {
    "sfw": "personality_recommend.txt",
    "nsfw": "NSFW/personality_recommend.txt",
}
_STYLE_LABELS = {"sfw": "SFW", "nsfw": "NSFW"}
_TEMPLATE_CACHE: Dict[str, Dict[str, Any]] = {}

#: 七要素（界面字段名，顺序即界面顺序）
PERSONALITY_FIELDS = (
    "name",
    "nickname",
    "persona",
    "behavior_style",
    "reply_style",
    "group_chat_prompt",
    "private_chat_prompt",
)

#: 生成结果必须非空的正文五项
_CONTENT_FIELDS = ("persona", "behavior_style", "reply_style", "group_chat_prompt", "private_chat_prompt")
#: 2026-12-29：人格 LLM 另给的「简单造型描述」（给衣橱 LLM 用，不进七要素）；宽松提取，缺了不算人格失败
MAX_HINT_CHARS = 500


def template_path(style: str = "sfw") -> Path:
    """对应风格的人格模板文件路径（不校验是否存在）。"""
    key = "nsfw" if str(style or "").strip().lower() == "nsfw" else "sfw"
    return _TEMPLATES_DIR / _TEMPLATE_FILES[key]


def load_personality_template(style: str = "sfw") -> Tuple[str, str]:
    """按 mtime 热读人格模板，返回 (内容, 错误信息)；sfw 读 SFW 那份、nsfw 读 NSFW 那份。"""
    key = "nsfw" if str(style or "").strip().lower() == "nsfw" else "sfw"
    path = template_path(key)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return "", f"{_STYLE_LABELS[key]} 人格模板文件不存在：{path}"
    cached = _TEMPLATE_CACHE.get(key)
    if cached and cached["path"] == str(path) and cached["mtime"] == mtime:
        return cached["content"], ""
    try:
        content = path.read_text(encoding="utf-8").strip()
    except Exception as exc:  # noqa: BLE001
        return "", f"读取 {_STYLE_LABELS[key]} 人格模板失败：{exc}"
    if not content:
        return "", f"{_STYLE_LABELS[key]} 人格模板内容为空，请先填写：{path}"
    _TEMPLATE_CACHE[key] = {"path": str(path), "mtime": mtime, "content": content}
    return content, ""


def dedupe_preset_name(base: str, existing_names: Iterable[str]) -> str:
    """基础名与人格库现有名字重名时，本地加数字后缀 2、3、4…直到不重复。

    基础名自带数字尾巴（如「傲娇妹妹2」）时从去掉尾巴的词根开始递增，
    避免叠成「傲娇妹妹22」。
    """
    taken = {str(n or "").strip() for n in (existing_names or []) if str(n or "").strip()}
    name = str(base or "").strip()[:MAX_NAME_CHARS] or "新人格"
    if name not in taken:
        return name
    root = re.sub(r"\d+$", "", name).strip() or name
    suffix = 2
    while True:
        candidate = f"{root}{suffix}"
        if candidate not in taken:
            return candidate
        suffix += 1


def _clean_name(raw: Any, max_chars: int) -> str:
    name = str(raw or "").strip().strip("\"'“”‘’「」『』【】")
    name = re.sub(r"\s+", "", name)
    return name[:max_chars]


def parse_response(response: str, *, require_name: bool = True) -> Optional[Dict[str, str]]:
    """解析 LLM 返回的 JSON；格式不对 / 必填字段为空 ⇒ None。"""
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
    out: Dict[str, str] = {
        "name": _clean_name(raw.get("name"), MAX_NAME_CHARS),
        "nickname": _clean_name(raw.get("nickname"), MAX_NICKNAME_CHARS),
    }
    if require_name and not out["name"]:
        return None
    if not out["nickname"]:
        return None
    for field in _CONTENT_FIELDS:
        value = str(raw.get(field) or "").strip()
        if not value:
            return None
        out[field] = value[:MAX_FIELD_CHARS]
    # 2026-12-29：简单造型描述（给衣橱 LLM 当描述用，不进七要素）；缺失不拦人格，交给前端按造型失败提示
    out["appearance_hint"] = str(raw.get("appearance_hint") or "").strip()[:MAX_HINT_CHARS]
    return out


async def recommend_personality(
    plugin: Any,
    description: str,
    *,
    mode: str = "create",
    existing: Optional[Mapping[str, Any]] = None,
    existing_names: Optional[Iterable[str]] = None,
    log_prefix: str = "[人格AI推荐]",
    timeout_seconds: float = LLM_TIMEOUT_SECONDS,
    prompt_style: str = "sfw",
    identity_prefix: str = "",
) -> Tuple[bool, Any]:
    """按描述生成一套人格，返回 (成功, 字段字典 或 错误文案)。

    字段字典：{"mode", "preset_id", "name", "nickname", "persona", "behavior_style",
    "reply_style", "group_chat_prompt", "private_chat_prompt", "appearance_hint"}。
    修改模式名字沿用 existing.name；新增模式名字已按 existing_names 本地去重。
    appearance_hint 是给衣橱 LLM 的简单造型描述，不属于七要素（不落人格库）。
    prompt_style：随机区风格下拉 sfw / nsfw；sfw 读 SFW 模板、nsfw 读 NSFW 模板（两份完整模板，互不拼接）。
    """
    raw = str(description or "").strip()
    if not raw:
        return False, "先写一句你想要的人格描述，再点 AI 推荐"
    if len(raw) > MAX_INPUT_CHARS:
        return False, f"描述太长了（{len(raw)} 字，上限 {MAX_INPUT_CHARS} 字），精简一下再试"
    style = "nsfw" if str(prompt_style or "sfw").strip().lower() == "nsfw" else "sfw"
    template, template_error = load_personality_template(style)
    if template_error:
        return False, template_error
    # 2027-01-02 P-04：随机区性别 / 年龄前缀不计入用户原文 2000 字上限
    prefix = str(identity_prefix or "").strip()[:32]
    llm_description = (prefix + raw) if prefix else raw

    is_update = str(mode or "").strip().lower() == "update" and isinstance(existing, Mapping)
    current = {field: str((existing or {}).get(field) or "").strip() for field in PERSONALITY_FIELDS}
    payload = {
        "mode": "update" if is_update else "create",
        "description": llm_description,
        "existing": current,
    }
    messages = [
        {"role": "system", "content": template},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]

    ctx = getattr(plugin, "ctx", None)
    llm = getattr(ctx, "llm", None)
    if llm is None or not hasattr(llm, "generate"):
        return False, "当前宿主不支持 llm.generate 能力，没法帮你写人格"

    logger.info("%s 开始（模式=%s，尺度=%s，描述%d字）", log_prefix, payload["mode"], style, len(raw))  # P-04: 前缀不计入原文长度
    last_error = ""
    for attempt in range(_LLM_ATTEMPTS):
        # 第二次降温度，减少空响应 / 格式漂移。
        temperature = LLM_TEMPERATURE if attempt == 0 else LLM_TEMPERATURE * 0.6
        try:
            result = await llm.generate(
                prompt=messages,
                model=LLM_TASK,
                temperature=temperature,
                timeout_ms=int(timeout_seconds * 1000),
            )
            if not isinstance(result, dict) or result.get("success") is False:
                raise RuntimeError(str((result or {}).get("error") or "LLM 调用失败"))
            response = result.get("response", result.get("content", ""))
            # 2026-12-29：未单独传 max_tokens，无法用 completion_tokens 判断撞额度；
            # 正文为空但有思考内容 ⇒ 仍按「额度被思考吃光」给人话提示
            reasoning_only = str(result.get("reasoning") or "").strip()
            if not isinstance(response, str) or not response.strip():
                if reasoning_only:
                    raise ValueError(_TOKEN_LIMIT_MESSAGE)
                raise ValueError("模型没有返回内容，再点一次试试")
            parsed = parse_response(response, require_name=not is_update)
            if parsed is None:
                raise ValueError("模型输出不完整或没按格式给出人格，换个描述再试一次")
            if is_update:
                # 修改老内容：名字保持不变（用户想改名自己去名字框改）
                parsed["name"] = str(existing.get("name") or "").strip() or parsed["name"]
            else:
                parsed["name"] = dedupe_preset_name(parsed["name"], existing_names or [])
            if attempt:
                logger.info("%s 第 %d 次重试成功", log_prefix, attempt + 1)
            logger.info("%s 完成（%s，名字=%s）", log_prefix, payload["mode"], parsed["name"])
            return True, {
                "mode": "update" if is_update else "create",
                "preset_id": str(existing.get("preset_id") or "") if is_update else "",
                **parsed,
            }
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            logger.warning(
                "%s 第 %d/%d 次失败：%s", log_prefix, attempt + 1, _LLM_ATTEMPTS, last_error
            )
    logger.error("%s 最终失败：%s", log_prefix, last_error)
    return False, f"这次没写出来：{last_error}"

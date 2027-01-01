"""衣橱「AI 自动推荐」（2026-12-29）：按用户一句「想要的描述」填出人物造型五项。

需求文档《人物造型-2026-12-22》§12.2「AI 自动推荐」：
- 独立提示词模板（按 mtime 热读，与人格 / 旁白同一套约定，SFW / NSFW 各一份完整模板、互相独立可单独改）：
  chatroom/prompts/wardrobe/templates/wardrobe_recommend.txt（SFW 全年龄向）
  chatroom/prompts/wardrobe/templates/NSFW/wardrobe_recommend.txt（NSFW 成人向）
- 尺度分支（2026-12-29）：控制台衣橱页的尺度单选（sfw / nsfw）决定读哪份模板；sfw（默认）读 SFW 那份、
  nsfw 读 NSFW 那份；两份都是完整模板，不拼接、不加标记，SFW 永远不会带上 NSFW 的内容；
  NSFW 模板缺失直接报错、不调模型、不悄悄退回 SFW；与聊天室页面的 18禁总阀严格分流（互不影响）；
- 性别 / 年龄偏好（2026-12-29）：控制台衣橱 AI 行的性别 / 年龄下拉（与表单里的性别 / 年龄同一份值）作为
  payload.prefs 传给模型（gender 决定 body / hair / clothing 的男女取向；age 档位只表示几岁、男女通用）；
  解析后本地再兜底对齐一次（模型不听话也按用户选的性别 / 年龄）；与「随机」按钮无关（衣橱没有随机按钮）；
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

from .appearance_guard import fix_swapped_body_hair, normalize_copy

logger = logging.getLogger("plugin.maiknock.webui_companion")

LLM_TASK = "utils"
LLM_TEMPERATURE = 0.8
#: 2026-12-29：不再单独设 max_tokens（不传，自动跟随宿主 utils 任务上限，当前 8192）。
#: 之前写死 1536→6144 都出现过思考型模型把额度全花在思考上、正文为空；
#: 宿主 utils 上限调大时这里自动跟着变。
#: 单次超时 60s（思考时间较长；插件后台任务总轮询上限 150s，60s×2 次重试在范围内）。
LLM_TIMEOUT_SECONDS = 60.0
MAX_INPUT_CHARS = 2000
#: 2026-12-30 造型模板客观化：clothing 改为「每个单品独占一行、按层次排列」，件数多时容易超过 300 字，
#: 截断会把后面的鞋袜 / 配饰整行切掉（静默丢内容）⇒ 上限由 300 放宽到 600。
MAX_FIELD_CHARS = 600
MAX_NAME_CHARS = 24
#: 2027-01-01：人物名字上限（与保存校验同口径；可空、允许重复）
MAX_PERSON_NAME_CHARS = 60
#: 撞输出额度时的用户可见说法（与替我想 / 旁白同款口径）
_TOKEN_LIMIT_MESSAGE = "模型把输出额度全花在思考上了，造型没写完整，再点一次试试"
#: 空响应 / 截断 / 格式不对时最多重试几次（第二次降温度）
_LLM_ATTEMPTS = 2

_TEMPLATES_DIR = Path(__file__).resolve().parent / "prompts" / "wardrobe" / "templates"
#: 2026-12-29：与人格 / 旁白同一套约定，SFW / NSFW 各一份完整模板，互不拼接。
_TEMPLATE_FILES = {
    "sfw": "wardrobe_recommend.txt",
    "nsfw": "NSFW/wardrobe_recommend.txt",
}
#: 2026-12-30 逆向区（图片反推造型，只分析三要素）：同样 SFW / NSFW 各一份完整模板、互不拼接。
_REVERSE_TEMPLATE_FILES = {
    "sfw": "wardrobe_reverse.txt",
    "nsfw": "NSFW/wardrobe_reverse.txt",
}
_STYLE_LABELS = {"sfw": "SFW", "nsfw": "NSFW"}
_TEMPLATE_CACHE: Dict[str, Dict[str, Any]] = {}

GENDER_VALUES = ("female", "male")
AGE_VALUES = ("", "child", "teen", "young", "middle", "elder")
TEXT_FIELDS = ("body", "hair", "clothing")
#: 逆向区图片格式（与宿主 OpenAI 兼容客户端支持的图片格式一致）与单张字节上限（需求：5MB）
IMAGE_FORMATS = ("jpeg", "png", "webp")
MAX_IMAGE_BYTES = 5 * 1024 * 1024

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


def template_path(style: str = "sfw", kind: str = "text") -> Path:
    """对应风格 / 用途的衣橱模板文件路径（不校验是否存在）。kind: text=文字推荐，reverse=图片逆向。"""
    key = "nsfw" if str(style or "").strip().lower() == "nsfw" else "sfw"
    table = _REVERSE_TEMPLATE_FILES if str(kind or "text").strip().lower() == "reverse" else _TEMPLATE_FILES
    return _TEMPLATES_DIR / table[key]


def load_wardrobe_template(style: str = "sfw", kind: str = "text") -> Tuple[str, str]:
    """按 mtime 热读衣橱推荐模板，返回 (内容, 错误信息)；sfw 读 SFW 那份、nsfw 读 NSFW 那份。

    kind="text" 读文字推荐模板（wardrobe_recommend.txt），kind="reverse" 读图片逆向模板（wardrobe_reverse.txt）；
    两种用途、两种尺度各读各的文件，互不拼接，缺哪份就报哪份的错、不悄悄换用另一份。
    """
    key = "nsfw" if str(style or "").strip().lower() == "nsfw" else "sfw"
    is_reverse = str(kind or "text").strip().lower() == "reverse"
    path = template_path(key, kind)
    label = ("逆向" if is_reverse else "") + _STYLE_LABELS[key]
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return "", f"{label} 衣橱推荐模板文件不存在：{path}"
    cache_key = ("reverse:" if is_reverse else "text:") + key
    cached = _TEMPLATE_CACHE.get(cache_key)
    if cached and cached["path"] == str(path) and cached["mtime"] == mtime:
        return cached["content"], ""
    try:
        content = path.read_text(encoding="utf-8").strip()
    except Exception as exc:  # noqa: BLE001
        return "", f"读取 {label} 衣橱推荐模板失败：{exc}"
    if not content:
        return "", f"{label} 衣橱推荐模板内容为空，请先填写：{path}"
    _TEMPLATE_CACHE[cache_key] = {"path": str(path), "mtime": mtime, "content": content}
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


def _clean_person_name(raw: Any) -> str:
    """2027-01-01：清洗 LLM 给的人物名字（去引号、压空白；可空，允许重复不校验）。"""
    name = str(raw or "").strip().strip("\"'“”‘’「」『』【】")
    name = re.sub(r"\s+", " ", name).strip()
    return name[:MAX_PERSON_NAME_CHARS]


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
    # 2027-01-01：人物名字可选（模型没给就空着，调用方按「保留现值 / 预设」兜底）
    out["person_name"] = _clean_person_name(raw.get("person_name"))
    for field in TEXT_FIELDS:
        value = str(raw.get(field) or "").strip()
        if not value:
            return None
        out[field] = value[:MAX_FIELD_CHARS]
    # 2026-12-30：防写反——模型偶尔把 body（身材）和 hair（发型发色）填反
    # （12-30 02:40 的「尔尔1」、04:28 的「尔尔2」就是这么存进衣橱的），当场换回并记日志。
    fix_swapped_body_hair(out, log_prefix="[衣橱AI推荐]")
    return out


def parse_image_response(response: str) -> Tuple[Optional[Dict[str, str]], str]:
    """解析「逆向区」图片反推的返回：返回 (字段字典 或 None, 失败时给用户的人话提示)。

    图片模式只要求 body / hair / clothing 三项文本非空（name 可空，系统会按预设名字 / 原名 / 本地去重兜底）；
    性别、年龄不从图片分析，由调用方直接取界面下拉框当前值。
    图里没人像 / 看不清时，模板会让模型输出 {"error": ...} ⇒ 按失败处理、不编造造型。
    """
    text = str(response or "").strip()
    if not text:
        return None, "模型没有返回内容，再点一次试试"
    text = re.sub(r"^```[a-zA-Z_-]*\s*|\s*```$", "", text).strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None, "这张图没认出造型，换一张清楚点的试试"
    try:
        raw = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None, "这张图没认出造型，换一张清楚点的试试"
    if not isinstance(raw, dict):
        return None, "这张图没认出造型，换一张清楚点的试试"
    if str(raw.get("error") or "").strip():
        return None, "这张图没认出造型，换一张清楚点、人物更完整的图试试"
    out: Dict[str, str] = {"name": _clean_name(raw.get("name"))}
    for field in TEXT_FIELDS:
        value = str(raw.get(field) or "").strip()
        if not value:
            return None, "模型没把造型写完整，再点一次试试"
        out[field] = value[:MAX_FIELD_CHARS]
    fix_swapped_body_hair(out, log_prefix="[衣橱逆向]")
    return out, ""


async def recommend_outfit(
    plugin: Any,
    description: str,
    *,
    mode: str = "create",
    existing: Optional[Mapping[str, Any]] = None,
    existing_names: Optional[Iterable[str]] = None,
    log_prefix: str = "[衣橱AI推荐]",
    timeout_seconds: float = LLM_TIMEOUT_SECONDS,
    prompt_style: str = "sfw",
    gender: str = "",
    age: str = "",
    preset_name: str = "",
    preset_person_name: str = "",
    image_base64: str = "",
    image_format: str = "",
) -> Tuple[bool, Any]:
    """按描述（和 / 或图片）推荐一套造型，返回 (成功, 字段字典 或 错误文案)。

    字段字典：{"mode", "outfit_id", "name", "gender", "age", "body", "hair", "clothing", "person_name"}。
    名字规则（2026-12-30 逆向区）：preset_name 有值 → 严格照搬（修改模式等于把当前造型改成这个名字）；
    没值 → 修改模式沿用 existing.name，新增模式按 existing_names 本地去重。
    人物名字规则（2027-01-01）：preset_person_name 有值（人格「生成对应造型」由机器人昵称传入）→ 严格照搬；
    没值 → 修改模式默认沿用 existing.person_name（模型只在描述点名时才换人名），新增模式用模型起的（可空）。
    prompt_style：控制台衣橱尺度单选 sfw / nsfw；sfw 读 SFW 模板、nsfw 读 NSFW 模板（两份完整模板，互不拼接）。
    gender / age：控制台衣橱 AI 行下拉选的性别 / 年龄偏好（"" = 用户没指定）：文字模式写进 payload.prefs 让模型按它写
    （性别决定 body / hair / clothing 的男女取向，年龄档只表示几岁、男女通用），解析后再本地兜底对齐一次。
    image_base64 / image_format：逆向区选的图片（非空 = 图片模式）：读 wardrobe_reverse 模板，只让模型分析
    身材 / 发型 / 服装三要素；性别、年龄不交给模型猜，直接取 gender / age 下拉值（空白即空白）。
    """
    raw = str(description or "").strip()
    has_image = bool(str(image_base64 or "").strip())
    if not raw and not has_image:
        return False, "先写一句你想要的造型描述，或者选一张图片，再点 AI 推荐"
    if len(raw) > MAX_INPUT_CHARS:
        return False, f"描述太长了（{len(raw)} 字，上限 {MAX_INPUT_CHARS} 字），精简一下再试"
    style = "nsfw" if str(prompt_style or "sfw").strip().lower() == "nsfw" else "sfw"
    template, template_error = load_wardrobe_template(style, "reverse" if has_image else "text")
    if template_error:
        return False, template_error
    # 2026-12-29：性别 / 年龄偏好规范化（非法值当未指定；中文别名也认，如 女 / 少年）
    pref_gender = _normalize_gender(gender)
    pref_age = _normalize_age(age)
    # 2026-12-30：预设造型名字（逆向区输入框；空 = 没填，交给模型 / 原名）
    preset = _clean_name(preset_name)
    if has_image:
        log_prefix = "[衣橱逆向]"

    is_update = str(mode or "").strip().lower() == "update" and isinstance(existing, Mapping)
    current = {
        field: str((existing or {}).get(field) or "").strip()
        for field in ("gender", "age", "body", "hair", "clothing")
    }
    # 2027-01-01：修改模式把现有人物名字也发给模型（模板要求默认照抄，描述点名才换）
    current_person_name = str((existing or {}).get("person_name") or "").strip()
    # 2026-12-30：选中的老造型如果 body / hair 本身就是反的（历史脏数据），发给模型前先纠正，
    # 免得「以现有为底」把错误再抄一遍。
    current = normalize_copy(current, log_prefix=log_prefix)
    payload = {
        "mode": "update" if is_update else "create",
        "description": raw,
        "prefs": {"gender": pref_gender, "age": pref_age},
        "existing": current,
        "existing_person_name": current_person_name if is_update else "",
    }
    user_text = json.dumps(payload, ensure_ascii=False)
    if has_image:
        fmt = str(image_format or "png").strip().lower()
        if fmt == "jpg":
            fmt = "jpeg"
        if fmt not in IMAGE_FORMATS:
            return False, "只支持 JPG / PNG / WebP 图片"
        b64 = str(image_base64 or "").strip()
        # 2026-12-30：图片以 OpenAI 兼容的多模态片段随用户消息发给宿主 utils 模型（Data URL 形式）
        user_content: Any = [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": f"data:image/{fmt};base64,{b64}"}},
        ]
    else:
        user_content = user_text
    messages = [
        {"role": "system", "content": template},
        {"role": "user", "content": user_content},
    ]

    ctx = getattr(plugin, "ctx", None)
    llm = getattr(ctx, "llm", None)
    if llm is None or not hasattr(llm, "generate"):
        return False, "当前宿主不支持 llm.generate 能力，没法帮你推荐造型"

    logger.info(
        "%s 开始（模式=%s，尺度=%s，%s，偏好=%s/%s，描述%d字%s）",
        log_prefix, payload["mode"], style, "图片逆向" if has_image else "文字推荐",
        pref_gender or "-", pref_age or "-", len(raw),
        f"，预设名字={preset}" if preset else "",
    )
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
            if has_image:
                parsed, parse_err = parse_image_response(response)
                if parsed is None:
                    raise ValueError(parse_err or "这张图没认出造型，换一张清楚点的试试")
                # 2026-12-30 图片模式：性别 / 年龄不交给模型分析，直接取界面下拉框当前值（空白即空白）
                parsed["gender"] = pref_gender
                parsed["age"] = pref_age
            else:
                parsed = parse_response(response)
                if parsed is None:
                    raise ValueError("模型输出不完整或没按格式给出造型，换个描述再试一次")
                # 2026-12-29：prefs 本地兜底——模型没照下拉选的性别 / 年龄写时，按用户选的值强制对齐（造型文本仍靠模板）
                if pref_gender and parsed["gender"] != pref_gender:
                    logger.info(
                        "%s 模型给的性别与 prefs 不一致，按 prefs 对齐（%s → %s）",
                        log_prefix, parsed["gender"], pref_gender,
                    )
                    parsed["gender"] = pref_gender
                if pref_age and parsed["age"] != pref_age:
                    logger.info(
                        "%s 模型给的年龄与 prefs 不一致，按 prefs 对齐（%s → %s）",
                        log_prefix, parsed["age"], pref_age,
                    )
                    parsed["age"] = pref_age
            # 2026-12-30：名字——有预设严格照搬；没预设时修改沿用原名、新增由模型起名并本地去重
            if preset:
                parsed["name"] = preset
            elif is_update:
                # 修改老内容且没填预设名字：名字保持不变（用户想改名自己去名字框改）
                parsed["name"] = str(existing.get("name") or "").strip() or parsed["name"]
            else:
                parsed["name"] = dedupe_outfit_name(parsed["name"], existing_names or [])
            # 2027-01-01：人物名字——预设（人格「生成对应造型」由机器人昵称传入）严格照搬；
            # 修改模式默认沿用原值（模型只在描述点名时才换，模板已约束，这里再兜底一层）；
            # 新增模式用模型起的（可空，空着时快速绘图回退用造型名字）。
            preset_person = _clean_person_name(preset_person_name)
            if preset_person:
                parsed["person_name"] = preset_person
            elif is_update:
                parsed["person_name"] = current_person_name or _clean_person_name(parsed.get("person_name"))
            else:
                parsed["person_name"] = _clean_person_name(parsed.get("person_name"))
            if attempt:
                logger.info("%s 第 %d 次重试成功", log_prefix, attempt + 1)
            logger.info(
                "%s 完成（%s，名字=%s，人物名字=%s）",
                log_prefix, payload["mode"], parsed["name"], parsed["person_name"] or "-",
            )
            return True, {
                "mode": "update" if is_update else "create",
                "outfit_id": str(existing.get("outfit_id") or "") if is_update else "",
                "name": parsed["name"],
                "gender": parsed["gender"],
                "age": parsed["age"],
                "body": parsed["body"],
                "hair": parsed["hair"],
                "clothing": parsed["clothing"],
                "person_name": parsed.get("person_name", ""),
            }
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            logger.warning(
                "%s 第 %d/%d 次失败：%s", log_prefix, attempt + 1, _LLM_ATTEMPTS, last_error
            )
    logger.error("%s 最终失败：%s", log_prefix, last_error)
    return False, f"这次没推荐出来：{last_error}"

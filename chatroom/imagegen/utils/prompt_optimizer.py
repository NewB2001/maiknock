"""通过 SDK 辅助 LLM 整理专业提示词，按实际后端选择语法。

用户描述以独立数据消息传入；优化失败明确返回错误，不能伪装成成功。
旧调用参数与常量导出保留，普通图、图生图和旧场景入口共用多语言模板。
"""

from typing import TYPE_CHECKING, Any, Dict, List, Tuple

import asyncio
import hashlib
import json
import logging
import random
import re
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None  # type: ignore[assignment]

from .prompt_policy import strip_prompt_weights, uses_weighted_tags

if TYPE_CHECKING:
    from maibot_sdk.context import PluginContext

logger = logging.getLogger("plugin.mais_art_journal.optimizer")

# 保留旧模块导出；完整编辑规则来自三语言模板，不再固定为 SD 权重。
OPTIMIZER_SYSTEM_PROMPT = "You are a professional visual prompt editor. Preserve the requested content, composition and medium, and use the specified backend syntax."


def _clean_response(response: str) -> str:
    """移除常见输出前缀、外层引号和多余空白，保留画面文字。"""
    result = response.strip()
    result = re.sub(r"^```[a-zA-Z_-]*\s*|\s*```$", "", result).strip()
    for prefix in ("Output:", "output:", "Prompt:", "prompt:"):
        if result.startswith(prefix):
            result = result[len(prefix):].strip()
            break
    if len(result) >= 2 and result[0] == result[-1] and result[0] in {"\"", "'"}:
        result = result[1:-1]
    return " ".join(result.split())


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _parse_cn_age(token: str) -> int | None:
    """解析人设文本里的常见中文年龄（十八 / 二十 / 四十），不识别的返回 None。"""
    if not token:
        return None
    if "十" in token:
        left, _, right = token.partition("十")
        tens = 1 if left == "" else _CN_DIGITS.get(left)
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if tens is None or (right and right not in _CN_DIGITS):
            return None
        return tens * 10 + ones
    if len(token) == 1:
        return _CN_DIGITS.get(token)
    return None


_CN_NUM_CHARS = "零〇一二两三四五六七八九十"

# 兜底词表文件（2026-12-20 归位：从作废的画图插件迁到聊天室插件自己的 templates 目录，
# 方便直接编辑；缺失或格式错时用内置默认词表）
_PERSONA_KEYWORDS_PATH = (
    Path(__file__).resolve().parents[1]
    / "prompts" / "templates" / "persona_keywords.toml"
)

_DEFAULT_PERSONA_KEYWORDS: Dict[str, Dict[str, Any]] = {
    "age": {
        "prefix": ["年龄", "年纪"],
        "suffix": ["岁左右", "岁上下", "岁出头", "岁数", "周岁", "多岁", "来岁", "几岁", "出头", "岁"],
        "fuzzy": ["左右", "上下", "出头", "多岁", "来岁", "几岁", "岁数"],
        "cn_digits": _CN_NUM_CHARS,
        "random_pool": ["18岁", "19岁", "20岁", "21岁", "22岁", "23岁", "24岁", "25岁", "26岁", "27岁", "28岁",
                        "二十出头", "二十多岁", "二十二三岁", "二十五六岁", "三十出头", "三十多岁", "三十岁左右"],
    },
    "gender": {
        "female": ["女孩", "少女", "女性", "女生", "女子", "姑娘", "女郎", "女王", "女仆", "女人", "妇人", "少妇", "女青年", "女学生"],
        "male": ["男孩", "少年", "男性", "男生", "男子", "小伙", "少男", "男人", "男青年", "男学生"],
        "single_char": True,
    },
    "body": {
        "keywords": ["身高", "体重", "三围", "罩杯", "胸围", "腰围", "臀围", "体型", "体态", "身材", "苗条", "纤细", "丰满", "娇小", "高挑", "微胖", "偏瘦", "偏胖", "匀称", "曲线"],
    },
    "hair": {
        "keywords": ["乌黑", "漆黑", "浅棕", "深棕", "栗棕", "香槟金", "铂金色", "樱花粉", "香芋紫", "雾蓝",
                     "酒红", "银白", "雾灰", "长发", "短发", "齐肩发", "及腰发", "大波浪", "羊毛卷",
                     "齐刘海", "空气刘海", "高马尾", "双马尾", "丸子头", "盘发", "麻花辫", "公主切", "波波头"],
    },
    "clothing": {
        "keywords": ["连衣裙", "短裙", "长裙", "衬衫", "卫衣", "毛衣", "外套", "风衣", "大衣", "夹克",
                     "牛仔裤", "休闲裤", "短裤", "运动服", "校服", "制服", "西装", "女仆装", "护士服",
                     "和服", "旗袍", "汉服", "古装", "洛丽塔", "水手服", "JK制服", "丝袜", "黑丝", "蕾丝"],
    },
}
_KEYWORDS_CACHE: Dict[str, Any] = {"path": "", "mtime": None, "data": None}


def persona_keywords_path() -> Path:
    return _PERSONA_KEYWORDS_PATH


def persona_keywords_mtime() -> float:
    """词表文件修改时间；文件不存在返回 0.0。"""
    try:
        return _PERSONA_KEYWORDS_PATH.stat().st_mtime
    except OSError:
        return 0.0


def _merge_keywords(base: Dict[str, Dict[str, Any]], raw: Dict[str, Any]) -> None:
    for section, defaults in base.items():
        loaded = raw.get(section)
        if not isinstance(loaded, dict):
            continue
        for key, default in defaults.items():
            if key not in loaded:
                continue
            value = loaded[key]
            if isinstance(default, bool):
                base[section][key] = bool(value)
            elif isinstance(default, list) and isinstance(value, list):
                base[section][key] = [str(item).strip() for item in value if str(item).strip()]
            elif isinstance(default, str) and isinstance(value, str):
                base[section][key] = value.strip()


def _load_persona_keywords() -> Dict[str, Dict[str, Any]]:
    """读取 persona_keywords.toml（按文件修改时间缓存）；缺失或格式错用内置默认词表。"""
    path = _PERSONA_KEYWORDS_PATH
    mtime = persona_keywords_mtime()
    cached = _KEYWORDS_CACHE
    if cached["data"] is not None and cached["path"] == str(path) and cached["mtime"] == mtime:
        return cached["data"]
    base = {
        section: {key: (list(value) if isinstance(value, list) else value) for key, value in values.items()}
        for section, values in _DEFAULT_PERSONA_KEYWORDS.items()
    }
    if mtime and tomllib is not None:
        try:
            with open(path, "rb") as handle:
                _merge_keywords(base, tomllib.load(handle))
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取人设兜底词表失败，改用内置默认词表: %s", exc)
            base = _DEFAULT_PERSONA_KEYWORDS
    cached.update({"path": str(path), "mtime": mtime, "data": base})
    return base


def load_persona_keywords() -> Dict[str, Dict[str, Any]]:
    """对外的词表读取入口（按文件修改时间缓存；缺失或格式错用内置默认词表）。"""
    return _load_persona_keywords()


def extract_persona_age(text: str, keywords: Dict[str, Any] | None = None) -> str:
    """从「人格设定」文本里提取年龄，返回规范化短语（如 18岁 / 40岁左右）；没提到返回空串。
    支持 18岁 / 十八岁 / 年龄18 / 年纪十八 / 二十岁数 / 四十出头 等写法；
    文本里多处提到年龄时，只取最先出现的那个。词表来自 persona_keywords.toml。
    """
    if not isinstance(text, str) or not text.strip():
        return ""
    cfg = (keywords or _load_persona_keywords()).get("age", {})
    prefix = [str(word) for word in cfg.get("prefix", []) if str(word)]
    suffix = sorted([str(word) for word in cfg.get("suffix", []) if str(word)], key=len, reverse=True)
    fuzzy_words = [str(word) for word in cfg.get("fuzzy", []) if str(word)]
    cn_chars = str(cfg.get("cn_digits") or "").strip()
    if not suffix or not cn_chars:
        return ""
    suffix_re = "|".join(re.escape(word) for word in suffix)
    cn_re = f"[{re.escape(cn_chars)}]"
    patterns: List[Tuple[str, Any]] = [
        (rf"(?<!\d)(\d{{1,3}})\s*(?:{suffix_re})", lambda m: int(m.group(1))),
        (rf"({cn_re}{{1,3}})\s*(?:{suffix_re})", lambda m: _parse_cn_age(m.group(1))),
    ]
    if prefix:
        prefix_re = "|".join(re.escape(word) for word in prefix)
        patterns.append((rf"(?:{prefix_re})\s*[：:是为]?\s*(\d{{1,3}})(?!\d)\s*(?:(?:{suffix_re}))?", lambda m: int(m.group(1))))
        patterns.append((rf"(?:{prefix_re})\s*[：:是为]?\s*({cn_re}{{1,3}})\s*(?:(?:{suffix_re}))?", lambda m: _parse_cn_age(m.group(1))))
    found: List[Tuple[int, int, int, bool]] = []  # (起始位置, 结束位置, 年龄, 是否约数)
    for pattern, parse in patterns:
        for match in re.finditer(pattern, text):
            age = parse(match)
            if age is None or not (1 <= age <= 120):
                continue
            approx = any(word in match.group(0) for word in fuzzy_words)
            found.append((match.start(), match.end(), age, approx))
    if not found:
        return ""
    _, _, age, approx = min(found, key=lambda item: (item[0], -item[1]))
    return f"{age}岁左右" if approx else f"{age}岁"


def extract_persona_gender(text: str, keywords: Dict[str, Any] | None = None) -> str:
    """从「人格设定」文本里提取性别，返回「女性」/「男性」；没提到返回空串。
    支持 性别：女 / 12岁女孩 / 少年 / ，女， / ，男， / 12岁女 等写法；
    先看「性别：」标注与明确的性别称谓，再看单独一个字的写法，同类取最先出现的。
    词表来自 persona_keywords.toml。
    """
    if not isinstance(text, str) or not text.strip():
        return ""
    cfg = (keywords or _load_persona_keywords()).get("gender", {})
    female_words = [str(word) for word in cfg.get("female", []) if str(word)]
    male_words = [str(word) for word in cfg.get("male", []) if str(word)]
    single_char = bool(cfg.get("single_char", True))
    # 1) 显式标注：性别：女 / 性别是男
    match = re.search(r"性别\s*[：:是为]?\s*([男女])", text)
    if match:
        return "女性" if match.group(1) == "女" else "男性"
    # 2) 明确的性别称谓
    words = [(word, "女性") for word in female_words] + [(word, "男性") for word in male_words]
    word_hits = []
    for word, gender in words:
        for hit in re.finditer(re.escape(word), text):
            word_hits.append((hit.start(), gender))
    if word_hits:
        return min(word_hits)[1]
    # 3) 单独一个字的写法：，女， / （男） / 12岁女 / 女。
    if single_char:
        single_hits = []
        for hit in re.finditer(r"(?<![A-Za-z\u4e00-\u9fff])([男女])(?![A-Za-z\u4e00-\u9fff])", text):
            single_hits.append((hit.start(), "女性" if hit.group(1) == "女" else "男性"))
        for hit in re.finditer(r"岁\s*([男女])(?![A-Za-z\u4e00-\u9fff])", text):
            single_hits.append((hit.start(1), "女性" if hit.group(1) == "女" else "男性"))
        if single_hits:
            return min(single_hits)[1]
    return ""


_PERSONA_BRACKET_RE = re.compile(r"【([^【】]+)】")
_BODY_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！!？?\n\r]+")
_BODY_MAX_CLAUSES = 4
_BODY_MAX_LENGTH = 200


def extract_persona_bracket(text: str) -> str:
    """取「人格设定」文本里第一对【】的内容；没有返回空串。"""
    if not isinstance(text, str) or not text.strip():
        return ""
    match = _PERSONA_BRACKET_RE.search(text)
    return match.group(1).strip() if match else ""


def extract_persona_body(text: str, keywords: Dict[str, Any] | None = None) -> str:
    """兜底提取身材：把人格设定切成短句，含身材关键词的短句用「，」拼起来；没命中返回空串。"""
    if not isinstance(text, str) or not text.strip():
        return ""
    cfg = (keywords or _load_persona_keywords()).get("body", {})
    words = [str(word) for word in cfg.get("keywords", []) if str(word)]
    if not words:
        return ""
    clauses: List[str] = []
    for clause in _BODY_CLAUSE_SPLIT_RE.split(text):
        clause = clause.strip()
        if not clause or clause in clauses:
            continue
        if any(word in clause for word in words):
            clauses.append(clause)
            if len(clauses) >= _BODY_MAX_CLAUSES:
                break
    return "，".join(clauses)[:_BODY_MAX_LENGTH]


def extract_persona_hair(text: str, keywords: Dict[str, Any] | None = None) -> str:
    """兜底提取发型/发色：把文本切成短句，含发型/发色词的短句用「，」拼起来；没命中返回空串。

    与身材走同一套短句切分逻辑，词表来自 persona_keywords.toml 的 [hair]。
    """
    if not isinstance(text, str) or not text.strip():
        return ""
    cfg = (keywords or _load_persona_keywords()).get("hair", {})
    words = [str(word) for word in cfg.get("keywords", []) if str(word)]
    if not words:
        return ""
    clauses: List[str] = []
    for clause in _BODY_CLAUSE_SPLIT_RE.split(text):
        clause = clause.strip()
        if not clause or clause in clauses:
            continue
        if any(word in clause for word in words):
            clauses.append(clause)
            if len(clauses) >= _BODY_MAX_CLAUSES:
                break
    return "，".join(clauses)[:_BODY_MAX_LENGTH]


def extract_persona_clothing(text: str, keywords: Dict[str, Any] | None = None) -> str:
    """兜底提取服装：把文本切成短句，含服装词的短句用「，」拼起来；没命中返回空串。

    与身材/发型走同一套短句切分逻辑，词表来自 persona_keywords.toml 的 [clothing]。
    """
    if not isinstance(text, str) or not text.strip():
        return ""
    cfg = (keywords or _load_persona_keywords()).get("clothing", {})
    words = [str(word) for word in cfg.get("keywords", []) if str(word)]
    if not words:
        return ""
    clauses: List[str] = []
    for clause in _BODY_CLAUSE_SPLIT_RE.split(text):
        clause = clause.strip()
        if not clause or clause in clauses:
            continue
        if any(word in clause for word in words):
            clauses.append(clause)
            if len(clauses) >= _BODY_MAX_CLAUSES:
                break
    return "，".join(clauses)[:_BODY_MAX_LENGTH]


def _fill_missing_profile(profile: Dict[str, str], text: str, cfg: Dict[str, Any]) -> Dict[str, str]:
    """人设里没识别到的要素按规则兜底（2026-12-20 用户拍板）：

    - 年龄：从 age.random_pool 随机取一个现成短语；
    - 发型/发色：从 hair.keywords 随机取一个现成短语；
    - 服装：从 clothing.keywords 随机取一个现成短语；
    - 性别：默认「女性」；
    - 身材：留空，交给 LLM 自由发挥（绝不随机取词表，避免拼出不协调的鬼图）。

    「随机」= 用户懒得自己写、系统帮忙填一个，**不是**每次都要换一个：填出来的值
    由调用方写回人物造型窗口，之后一直套用（见 utils/appearance.py）。
    随机以「人设文本哈希」为种子 —— 万一写回窗口失败，同一份人设也不会每次重抽。
    """
    seed = int.from_bytes(hashlib.sha256((text or "").encode("utf-8")).digest()[:8], "big")
    rng = random.Random(seed)

    if not profile.get("age"):
        pool = [str(w) for w in cfg.get("age", {}).get("random_pool", []) if str(w).strip()]
        if pool:
            profile["age"] = rng.choice(pool)
    if not profile.get("hair"):
        pool = [str(w) for w in cfg.get("hair", {}).get("keywords", []) if str(w).strip()]
        if pool:
            profile["hair"] = rng.choice(pool)
    if not profile.get("clothing"):
        pool = [str(w) for w in cfg.get("clothing", {}).get("keywords", []) if str(w).strip()]
        if pool:
            profile["clothing"] = rng.choice(pool)
    if not profile.get("gender"):
        profile["gender"] = "女性"
    # body 故意不填：留空 ⇒ 交给 LLM 自由发挥（由 appearance 层写回窗口）
    return profile


def extract_persona_profile(
    text: str, keywords: Dict[str, Any] | None = None, *, fill_missing: bool = False,
) -> Dict[str, str]:
    """从「人格设定」（personality 字段）提取角色要素：年龄、性别、身材、发型发色、服装。

    ⚠️ 2026-12-20《人物造型窗口》§6.1：**检索范围严格限定在第一对【】里，
    绝不回退人格配置全文**。没有【】就等于什么都没写 ⇒ 五项全空，交给兜底。
    【】里没写某一项，同样不回退全文（【】外的内容不是造型依据）。

    身材（body）与发型发色（hair）、服装（clothing）同一套口径：把【】切成短句，
    含对应词表的短句用「，」拼起来 —— 不再把整段【】原样当身材。

    ``fill_missing=True`` 时，识别不到的要素按 ``_fill_missing_profile`` 兜底
    （年龄/发型/服装随机、性别默认女、身材留空交给 LLM）。
    """
    cfg = keywords or _load_persona_keywords()
    profile = {"age": "", "gender": "", "body": "", "hair": "", "clothing": ""}
    bracket = extract_persona_bracket(text) if isinstance(text, str) else ""
    if bracket:
        profile = {
            "age": extract_persona_age(bracket, cfg),
            "gender": extract_persona_gender(bracket, cfg),
            "body": extract_persona_body(bracket, cfg),
            "hair": extract_persona_hair(bracket, cfg),
            "clothing": extract_persona_clothing(bracket, cfg),
        }
    return _fill_missing_profile(profile, text, cfg) if fill_missing else profile


def _age_present(prompt: str, age: str) -> bool:
    """判断最终提示词里是否已写出该年龄（中英文常见写法都算）。"""
    match = re.search(r"\d{1,3}", age)
    if not match:
        return True
    number = match.group(0)
    patterns = (
        rf"(?<!\d){number}\s*岁",
        rf"(?<!\d){number}\s*[- ]?(?:years?[\s-]*old|yo\b|y/o\b)",
        rf"\bage\s*[：:]?\s*{number}\b",
    )
    return any(re.search(pattern, prompt, flags=re.IGNORECASE) for pattern in patterns)


def _ensure_age_in_prompt(prompt: str, age: str, language: str) -> str:
    """保证「人格设定」里的年龄出现在最终提示词里；模型漏写时补在末尾。"""
    if not age or _age_present(prompt, age):
        return prompt
    number_match = re.search(r"\d{1,3}", age)
    if not number_match:
        return prompt
    if language == "zh":
        suffix = age
        separator = "，"
    else:
        number = number_match.group(0)
        suffix = f"around {number} years old" if "左右" in age else f"{number} years old"
        separator = ", "
    return f"{prompt.rstrip('，,。.;； ')}{separator}{suffix}"


def _ensure_body_in_prompt(prompt: str, body: str, language: str, age: str = "") -> str:
    """保证身材描述出现在最终提示词里：身材里带数字（身高/体重/三围）时，
    最终提示词一个都没出现才补在末尾；纯文字描述交给模板约束，不强行补。"""
    if not body:
        return prompt
    age_numbers = set(re.findall(r"\d{1,3}", age or ""))
    numbers = [num for num in re.findall(r"\d+(?:\.\d+)?", body) if num not in age_numbers]
    if not numbers:
        return prompt
    if any(re.search(rf"(?<!\d){re.escape(num)}(?!\d)", prompt) for num in numbers):
        return prompt
    separator = "，" if language == "zh" else ", "
    return f"{prompt.rstrip('，,。.;； ')}{separator}{body}"


def _build_optimizer_messages(
    description: str, *, api_format: str, prompt_syntax: str,
    scene_only: bool, is_img2img: bool, output_size: str,
    template_name: str = "prompt_optimizer",
    prompt_language: str = "en",
    prompt_style: str = "sfw",
    workflow_guidance: Dict[str, List[str]] | None = None,
    character_age: str = "",
    character_gender: str = "",
    character_body: str = "",
    character_hair: str = "",
    character_clothing: str = "",
) -> List[Dict[str, str]]:
    # utils 和 prompts 仍保留旧 re-export，在调用时加载模板以避免循环导入。
    from ..prompts.prompt_templates import load_prompt_template

    guidance = workflow_guidance if isinstance(workflow_guidance, dict) else {}
    positive = [str(item)[:500] for item in guidance.get("positive", []) if str(item).strip()][:4]
    negative = [str(item)[:500] for item in guidance.get("negative", []) if str(item).strip()][:4]
    payload = {
        "image_description": description, "api_format": api_format,
        "output_syntax": "tags" if uses_weighted_tags(api_format, prompt_syntax) else "natural",
        "scene_only": scene_only, "is_img2img": is_img2img, "output_size": output_size,
        "workflow_style_guidance": positive,
        "workflow_negative_constraints": negative,
    }
    if character_age:
        payload["character_age"] = character_age
    if character_gender:
        if prompt_language == "en":
            payload["character_gender"] = {"女性": "female", "男性": "male"}.get(character_gender, character_gender)
        else:
            payload["character_gender"] = character_gender
    if character_body:
        payload["character_body"] = character_body
    if character_hair:
        payload["character_hair"] = character_hair
    if character_clothing:
        payload["character_clothing"] = character_clothing
    return [
        {"role": "system", "content": load_prompt_template(template_name, prompt_language, prompt_style)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


async def optimize_prompt(
    ctx: "PluginContext",
    user_description: str,
    log_prefix: str = "[PromptOptimizer]",
    scene_only: bool = False,
    llm_task: str = "utils",
    timeout_seconds: float = 45,
    *,
    api_format: str = "openai",
    prompt_syntax: str = "auto",
    is_img2img: bool = False,
    output_size: str = "",
    template_name: str = "prompt_optimizer",
    prompt_language: str = "en",
    prompt_style: str = "sfw",
    workflow_guidance: Dict[str, List[str]] | None = None,
    character_age: str = "",
    character_gender: str = "",
    character_body: str = "",
    character_hair: str = "",
    character_clothing: str = "",
) -> Tuple[bool, str]:
    """返回 (成功, 提示词或错误)，新增后端/编辑参数不改变旧位置参数。"""
    if not user_description or not user_description.strip():
        return False, "描述不能为空"

    logger.info(
        "%s 开始优化提示词，backend=%s，img2img=%s，风格=%s",
        log_prefix, api_format, is_img2img, prompt_style,
    )
    try:
        messages = await asyncio.to_thread(
            _build_optimizer_messages,
            user_description.strip(), api_format=api_format, prompt_syntax=prompt_syntax,
            scene_only=scene_only, is_img2img=is_img2img, output_size=output_size,
            template_name=template_name, prompt_language=prompt_language,
            prompt_style=prompt_style,
            workflow_guidance=workflow_guidance, character_age=character_age,
            character_gender=character_gender, character_body=character_body,
            character_hair=character_hair, character_clothing=character_clothing,
        )
        result = await ctx.llm.generate(
            prompt=messages, model=llm_task, temperature=0.3, max_tokens=2048,
            timeout_ms=int(timeout_seconds * 1000),
        )
        if not isinstance(result, dict) or result.get("success") is False:
            raise RuntimeError("提示词优化 LLM 调用失败")
        response = result.get("response", result.get("content", ""))
        if not isinstance(response, str) or not response.strip():
            raise ValueError("提示词优化 LLM 返回空响应")
        optimized = _clean_response(response)
        if not optimized or optimized.startswith(("{", "[")) or len(optimized) > 6000:
            raise ValueError("提示词优化 LLM 返回无效提示词")
        if not uses_weighted_tags(api_format, prompt_syntax):
            optimized = strip_prompt_weights(optimized)
        if not optimized.strip():
            raise ValueError("提示词优化 LLM 返回无效提示词")
        if character_age:
            optimized = _ensure_age_in_prompt(optimized, character_age, prompt_language)
        if character_body:
            optimized = _ensure_body_in_prompt(optimized, character_body, prompt_language, character_age)
        logger.info("%s 提示词优化完成，语法=%s", log_prefix, "tags" if uses_weighted_tags(api_format, prompt_syntax) else "natural")
        return True, optimized
    except Exception as exc:
        logger.exception("%s 提示词优化失败", log_prefix)
        return False, f"提示词优化失败: {exc}"

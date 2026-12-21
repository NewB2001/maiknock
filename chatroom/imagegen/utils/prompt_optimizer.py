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

# ── 控制台绘图性别/年龄映射（2026-12-21）──────────────────────────────
# 下拉框内部值：性别 "" / female / male；年龄 "" / child / teen / young / middle / elder。
# 中文按原值直传（"女"/"男"、"儿童"...），英文没有通用的单性别词，必须按年龄合成自然词组。
_ZH_GENDER = {"female": "女", "male": "男"}
_ZH_AGE = {"child": "儿童", "teen": "少年", "young": "青年", "middle": "中年", "elder": "老年"}
# 英文映射表：(性别, 年龄) → 稳定英文词组；缺一边时取单边词组。
_EN_IDENTITY = {
    ("female", "child"): "young girl", ("male", "child"): "young boy",
    ("female", "teen"): "teenage girl", ("male", "teen"): "teenage boy",
    ("female", "young"): "young woman", ("male", "young"): "young man",
    ("female", "middle"): "middle-aged woman", ("male", "middle"): "middle-aged man",
    ("female", "elder"): "elderly woman", ("male", "elder"): "elderly man",
    ("female", ""): "woman", ("male", ""): "man",
    ("", "child"): "child", ("", "teen"): "teenager",
    ("", "young"): "young adult", ("", "middle"): "middle-aged person", ("", "elder"): "elderly person",
}


def _resolve_identity(gender: str, age: str, language: str) -> Dict[str, str]:
    """把控制台下拉值转成注入 payload 的字段。有值=锁定给 LLM；空=不注入。"""
    gender = str(gender or "").strip().lower()
    age = str(age or "").strip().lower()
    if not gender and not age:
        return {}
    if language == "en":
        word = _EN_IDENTITY.get((gender, age)) or _EN_IDENTITY.get((gender, "")) or _EN_IDENTITY.get(("", age))
        return {"character_identity": word} if word else {}
    # 中文：不做「女性少年」式自然语言合成，直接字符串拼接成「女，少年」。
    parts = []
    if gender in _ZH_GENDER:
        parts.append(_ZH_GENDER[gender])
    if age in _ZH_AGE:
        parts.append(_ZH_AGE[age])
    return {"character_identity": "，".join(parts)} if parts else {}


def random_console_prompt(
    *,
    gender: str = "", age: str = "",
    prompt_style: str = "sfw", prompt_language: str = "zh",
    keywords: Dict[str, Any] | None = None,
) -> str:
    """控制台「随机生成提示词」：拼一段人物五要素描述（性别→年龄→身材→发型→服装）。

    规则（2026-12-21 用户拍板）：
    - 人数：写死「单人」（画面构图级约束，放最前，CLIP 对开头权重最高）；
    - 性别 / 年龄：下拉有值就照取，没值从词表随机（性别 female/male，年龄档位五选一）；
    - 身材 / 发型 / 服装：都从词表随机区取；
    - 身材 / 发型 / 服装受提示词风格控制：nsfw 可含 sfw（两区合并），sfw 不含 nsfw（只 sfw 区）；
    - 语言：性别年龄走映射表（英文合成词组、中文直连），其余词条来自词表（中文原值）。
    """
    cfg = keywords or _load_persona_keywords()
    g = str(gender or "").strip().lower()
    a = str(age or "").strip().lower()
    if g not in {"female", "male"}:
        g = random.choice(["female", "male"])
    if a not in {"child", "teen", "young", "middle", "elder"}:
        a = random.choice(["child", "teen", "young", "middle", "elder"])

    sep = "，" if str(prompt_language).lower() != "en" else ", "
    parts: List[str] = []
    # 人数写死单人（用户 2026-12-21 拍板），放最前做构图锚定
    parts.append("单人" if str(prompt_language).lower() != "en" else "one person")
    ident = _resolve_identity(g, a, prompt_language).get("character_identity", "")
    if ident:
        parts.append(ident)
    for section in ("body", "hair", "clothing"):
        pool = _random_pool_all(section, cfg, prompt_style)
        if pool:
            parts.append(random.choice(pool))
    return sep.join(parts)


def _collect_locked_fields(
    *,
    identity_gender: str = "", identity_age: str = "",
    character_age: str = "", character_gender: str = "",
    character_body: str = "", character_hair: str = "",
    character_clothing: str = "",
) -> List[str]:
    """每个字段独立判断：有值即锁定、不由 LLM 生成。返回被锁定的维度名列表。"""
    out: List[str] = []
    if identity_gender or character_gender:
        out.append("gender")
    if identity_age or character_age:
        out.append("age")
    if character_body:
        out.append("body")
    if character_hair:
        out.append("hair")
    if character_clothing:
        out.append("clothing")
    return out


def _identity_prefix(
    *,
    identity_gender: str = "", identity_age: str = "",
    character_age: str = "", character_gender: str = "",
    character_body: str = "", character_hair: str = "",
    character_clothing: str = "", prompt_language: str = "en",
) -> str:
    """按页面阅读顺序拼接被锁定要素：性别 → 年龄 → 身材 → 发型发色 → 服装。"""
    sep = "，" if prompt_language != "en" else ", "
    parts: List[str] = []
    if identity_gender or identity_age:
        # 控制台：性别/年龄走映射表（英文合成词，中文直连）
        word = _resolve_identity(identity_gender, identity_age, prompt_language).get("character_identity", "")
        if word:
            parts.append(word)
    else:
        # 聊天室：人物造型窗口五项，各自独立。
        # 性别/年龄 2026-12-21 起存映射表 key（female/teen…），界面恒中文；
        # 兼容早期的中文值（女性/男性、18岁/少年）与 LLM 从【】提取的中文值。
        cg = str(character_gender or "").strip()
        ca = str(character_age or "").strip()
        g_key = {"female": "female", "male": "male", "女性": "female", "男": "male", "男性": "male"}.get(cg.lower(), "")
        a_key = {
            "child": "child", "teen": "teen", "young": "young", "middle": "middle", "elder": "elder",
            "儿童": "child", "少年": "teen", "青年": "young", "中年": "middle", "老年": "elder",
        }.get(ca.lower(), "")
        if prompt_language == "en":
            # 两个 key 都认得 ⇒ 用映射表合成一个自然词组；否则各自退回原值（如中文「18岁」不强行翻译）
            if g_key and a_key:
                parts.append(_EN_IDENTITY.get((g_key, a_key)) or "")
            elif g_key:
                parts.append(_EN_IDENTITY.get((g_key, "")) or "")
                if ca and not a_key:  # 年龄是映射表认不出的原值（如「18岁」），原样保留
                    parts.append(ca)
            elif a_key:
                parts.append(_EN_IDENTITY.get(("", a_key)) or "")
                if cg and not g_key:
                    parts.append(cg)
            else:
                if cg:
                    parts.append(cg)
                if ca:
                    parts.append(ca)
        else:
            # 中文：内部 key 翻译成中文显示值；非 key 的原值（如「18岁」「女性」）原样保留
            if cg:
                parts.append(_ZH_GENDER.get(g_key, cg))
            if ca:
                parts.append(_ZH_AGE.get(a_key, ca))
        if character_body:
            parts.append(character_body)
        if character_hair:
            parts.append(character_hair)
        if character_clothing:
            parts.append(character_clothing)
    return sep.join(parts)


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
        # 匹配区（散词）：兜底正则从这里抓词
        "match_keywords": ["身高", "体重", "三围", "罩杯", "胸围", "腰围", "臀围", "体型", "体态", "身材", "苗条", "纤细", "丰满", "娇小", "高挑", "微胖", "偏瘦", "偏胖", "匀称", "曲线"],
        # 随机区（短语）：风格由 prompt_style 决定，nsfw 区空则回退本区
        # 2026-12-21：每条自带主语（身形/身段/体态），串进整句能一眼认出是身材；与 persona_keywords.toml 一致。
        "keywords": ["纤细高挑的身形", "苗条匀称的身形", "修长匀称的体态", "娇小玲珑的身段", "高挑纤瘦的身形"],
        "nsfw_keywords": [],
    },
    "hair": {
        "match_keywords": ["乌黑", "漆黑", "浅棕", "深棕", "栗棕", "香槟金", "铂金色", "樱花粉", "香芋紫", "雾蓝",
                           "酒红", "银白", "雾灰", "长发", "短发", "齐肩发", "及腰发", "大波浪", "羊毛卷",
                           "齐刘海", "空气刘海", "高马尾", "双马尾", "丸子头", "盘发", "麻花辫", "公主切", "波波头"],
        "keywords": ["乌黑长直发", "浅棕大波浪", "栗色侧麻花辫", "亚麻金羊毛卷", "樱花粉双马尾"],
        # 2026-12-21：与 persona_keywords.toml 的 hair.nsfw_keywords 同步（TOML 加载失败时的兜底）
        "nsfw_keywords": [
            "被汗水打湿贴在脸颊的长发", "被弄得凌乱散落的黑发", "被扯散的双马尾",
            "湿透后完全贴在后背的长发", "被汗水浸透的银白长发", "被弄乱的公主头",
            "被从后面拽住的高马尾", "被汗水打湿后贴在锁骨上的发尾", "被弄湿后半透明的发梢",
        ],
    },
    "clothing": {
        "match_keywords": ["连衣裙", "短裙", "长裙", "衬衫", "卫衣", "毛衣", "外套", "风衣", "大衣", "夹克",
                           "牛仔裤", "休闲裤", "短裤", "运动服", "校服", "制服", "西装", "女仆装", "护士服",
                           "和服", "旗袍", "汉服", "古装", "洛丽塔", "水手服", "JK制服", "丝袜", "黑丝", "蕾丝"],
        "keywords": ["白色碎花连衣裙", "浅蓝色衬衫配牛仔裤", "米色针织开衫配短裙", "黑色高领毛衣", "深蓝水手服"],
        "nsfw_keywords": [],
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
    words = [str(word) for word in cfg.get("match_keywords", []) if str(word)]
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
    words = [str(word) for word in cfg.get("match_keywords", []) if str(word)]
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
    words = [str(word) for word in cfg.get("match_keywords", []) if str(word)]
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


def _random_pool(section: str, cfg: Dict[str, Any], prompt_style: str) -> list[str]:
    """按提示词风格挑随机区：nsfw 优先 nsfw_keywords，空则回退 sfw 的 keywords。

    仅用于**前台「随机」按钮**（用户手动点、要跟随提示词风格）。
    """
    sec = cfg.get(section, {}) or {}
    if str(prompt_style or "").strip().lower() == "nsfw":
        nsfw = [str(w) for w in (sec.get("nsfw_keywords") or []) if str(w).strip()]
        if nsfw:
            return nsfw
    return [str(w) for w in (sec.get("keywords") or []) if str(w).strip()]


def _random_pool_all(section: str, cfg: Dict[str, Any], prompt_style: str) -> list[str]:
    """身材 / 服装的**后台兜底随机**：

    - NSFW 模式：SFW + NSFW 两区合并、去重、保序（底模在 nsfw 下喂 sfw 词也画得很色，
      分流反而限制丰富度，所以两区一起随机）；
    - SFW 模式：只走 SFW 区（keywords）。

    风格分流只合并不限缩在 nsfw 一侧——sfw 侧保持干净，不被 nsfw 词污染。
    """
    sec = cfg.get(section, {}) or {}
    pool = [str(w) for w in (sec.get("keywords") or []) if str(w).strip()]
    if str(prompt_style or "").strip().lower() == "nsfw":
        pool += [str(w) for w in (sec.get("nsfw_keywords") or []) if str(w).strip()]
    return list(dict.fromkeys(pool))


def _fill_missing_profile(
    profile: Dict[str, str], text: str, cfg: Dict[str, Any], *, prompt_style: str = ""
) -> Dict[str, str]:
    """人设里没识别到的要素按规则兜底（2026-12-20 用户拍板）：

    - 年龄：从 age.random_pool 随机取一个现成短语；
    - 身材：NSFW 模式从 body 的 SFW+NSFW 两区合并随机（保丰富度），SFW 模式只走 SFW 区；
    - 发型/发色：从 hair 的随机区取一个现成短语（按 prompt_style 选区，NSFW 区空则回退 SFW）；
    - 服装：NSFW 模式从 clothing 的 SFW+NSFW 两区合并随机，SFW 模式只走 SFW 区；
    - 性别：默认「女性」。

    身材 / 服装只在 NSFW 模式放开两区；SFW 模式保持干净。前台「随机」按钮始终按风格分流。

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
    if not profile.get("body"):
        pool = _random_pool_all("body", cfg, prompt_style)
        if pool:
            profile["body"] = rng.choice(pool)
    if not profile.get("hair"):
        # 2026-12-21：发型与身材/服装一致——NSFW 两区合并、SFW 只走 SFW 区
        pool = _random_pool_all("hair", cfg, prompt_style)
        if pool:
            profile["hair"] = rng.choice(pool)
    if not profile.get("clothing"):
        pool = _random_pool_all("clothing", cfg, prompt_style)
        if pool:
            profile["clothing"] = rng.choice(pool)
    if not profile.get("gender"):
        profile["gender"] = "女性"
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
    （年龄/身材/发型/服装从词表随机、性别默认女）。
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
    identity_gender: str = "",
    identity_age: str = "",
    scene_characters: List[Dict[str, str]] | None = None,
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
    # 2026-12-21：有值的要素不再送值给 LLM（不让它读、也不让它写），
    # 只传「这些维度已锁定、别思考」的信号，最终由代码在提示词开头拼接。
    locked = _collect_locked_fields(
        identity_gender=identity_gender, identity_age=identity_age,
        character_age=character_age, character_gender=character_gender,
        character_body=character_body, character_hair=character_hair,
        character_clothing=character_clothing,
    )
    if locked:
        payload["locked_fields"] = locked
    # 2026-12-21 方案三：多人场景——把已配置造型的角色清单交给 LLM（含性别），
    # 让它在画面里出现多个人时按角色性别/造型写，避免「男女对话画成两个女人」。
    if scene_characters:
        payload["scene_characters"] = [
            {field: str(item.get(field) or "").strip() for field in ("name", "gender", "age", "body", "hair", "clothing")}
            for item in scene_characters
            if isinstance(item, dict) and str(item.get("name") or "").strip()
        ]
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
    identity_gender: str = "",
    identity_age: str = "",
    scene_characters: List[Dict[str, str]] | None = None,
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
            character_hair=character_hair,             character_clothing=character_clothing,
            identity_gender=identity_gender, identity_age=identity_age,
            scene_characters=scene_characters,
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
        # 2026-12-21：锁定要素由代码按页面顺序拼在开头，LLM 不再经手这些维度。
        prefix = _identity_prefix(
            identity_gender=identity_gender, identity_age=identity_age,
            character_age=character_age, character_gender=character_gender,
            character_body=character_body, character_hair=character_hair,
            character_clothing=character_clothing, prompt_language=prompt_language,
        )
        if prefix:
            separator = "，" if prompt_language != "en" else ", "
            optimized = f"{prefix}{separator}{optimized}"
        logger.info("%s 提示词优化完成，语法=%s", log_prefix, "tags" if uses_weighted_tags(api_format, prompt_syntax) else "natural")
        return True, optimized
    except Exception as exc:
        logger.exception("%s 提示词优化失败", log_prefix)
        return False, f"提示词优化失败: {exc}"

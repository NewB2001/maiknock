"""通过 SDK 辅助 LLM 整理专业提示词，按实际后端选择语法。

用户描述以独立数据消息传入；优化失败明确返回错误，不能伪装成成功。
旧调用参数与常量导出保留，普通图、图生图和旧场景入口共用多语言模板。
"""

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import asyncio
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

# 2026-12-30（用户拍板）：取消生图提示词优化 LLM 的单独额度限制——调用时**不传 max_tokens**，
# 自动跟随宿主侧 utils（工具岗）任务配置的上限（当前 model_config.toml 里 utils max_tokens = 8192）。
# 历史：曾写死 2048 → 4096 → 3072（2026-12-28 折中值）；3072 仍出现思考型模型把输出额度全花在
# 思考上、正文为空（日志 completion_tokens=2048，两次重问都空）。宿主 utils 上限调大时这里自动跟着变。
# 仍只出思考没有正文时，再补一次「直接给最终提示词」的重问。
OPTIMIZER_EMPTY_RETRY_HINT = (
    "上一次只输出了思考内容，没有给出最终提示词。请停止进一步分析，直接输出最终提示词正文。"
)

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
        # 2026-12-22：性别分流——男性抽男池，女性抽原女池
        pool = _random_pool_all(section, cfg, prompt_style, gender=g)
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


def _inline_lines(text: Any, sep: str = "；") -> str:
    """把多行造型文本压成一行（2026-12-30 新版服装每个单品一行）。

    名单行 / 中文前缀都是单行文本，直接拼多行 clothing 会把换行带进第一行名单，
    把「画面人物：…」截成好几行、破坏分段格式 ⇒ 行间统一用「；」连接。
    """
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    return sep.join(lines)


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
            parts.append(_inline_lines(character_body))
        if character_hair:
            parts.append(_inline_lines(character_hair))
        if character_clothing:
            parts.append(_inline_lines(character_clothing))
    return sep.join(parts)


# ── 英文模式：造型分流（2026-12-27）──────────────────────────────────
# 病根：以前英文模式也走「代码锁定 + 拼前缀」，性别/年龄映射成英文，但身材/发型/服装
# 是造型窗口里的中文原值，被原样拼在英文提示词前面 ⇒「teenage girl, 就乳细腻，乌黑高马尾…,
# one person, lying on bed…」中英混排，翻译不全。
# 用户口径（2026-12-27 三次确认，以此为准）：
#   1. 触发条件只看**模型配置的「最终提示词语言」是不是英文**（prompt_language == "en"），
#      不按「字段里有没有中文」来猜；
#   2. **性别/年龄永远不交给 LLM**（当初就是专门从 LLM 手里拆出来的，LLM 约束不好它俩）：
#      走映射表合成英文词组，代码拼在提示词开头，并写 locked_fields 告诉 LLM 别写别重复；
#   3. 身材/发型/服装：模型配了英文提示词 ⇒ 整份交给 LLM（翻译 + 整合进英文提示词），
#      不管原文是中文还是英文；模型配了中文提示词 ⇒ 保持原样（代码拼中文前缀）。
#   中文模式保持原样（locked_fields + 代码拼中文前缀）。

#: 中文片段（连续 2 个及以上汉字），用于检测英文输出是否残留未翻译的造型原词
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
#: 任意汉字（单个也算），用于判断年龄原值是否含中文（如「18岁」）
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
#: 数字年龄原值（如「18岁」「18岁左右」）⇒ 可确定转成英文 18-year-old，不必找 LLM
_CN_AGE_NUM_RE = re.compile(r"^\s*(\d{1,3})\s*岁(?:左右|上下)?\s*$")


def _en_age_fallback(value: str) -> str:
    """英文模式下认不出的年龄原值：数字「18岁」转成 18-year-old；其余含中文的宁可不写，不拼中文。"""
    text = str(value or "").strip()
    if not text:
        return ""
    match = _CN_AGE_NUM_RE.match(text)
    if match:
        return f"{match.group(1)}-year-old"
    if _CJK_CHAR_RE.search(text):
        return ""
    return text


def _split_appearance_en(
    *,
    identity_gender: str = "", identity_age: str = "",
    character_age: str = "", character_gender: str = "",
    character_body: str = "", character_hair: str = "",
    character_clothing: str = "", self_name: str = "",
) -> Tuple[str, List[str], Dict[str, str]]:
    """英文模式（模型配置了英文提示词）造型分流：返回 ``(代码前缀英文身份, 锁定维度, 交 LLM 的字段)``。

    - 性别/年龄：映射表合成英文词组（如 female+teen → teenage girl）⇒ 代码拼开头 + 锁定，**不给 LLM**；
    - 身材/发型/服装：英文模式下一律进 character_appearance 交 LLM（翻译 + 整合），不看有没有中文；
    - 中文模式不进这里（沿用 locked_fields + 代码拼中文前缀）。
    """
    prefix_parts: List[str] = []
    locked: List[str] = []
    llm_fields: Dict[str, str] = {}

    def _add_age(value: str) -> None:
        word = _en_age_fallback(value)
        if word:
            prefix_parts.append(word)
            locked.append("age")

    if identity_gender or identity_age:
        # 控制台：性别/年龄走映射表（英文合成词）
        word = _resolve_identity(identity_gender, identity_age, "en").get("character_identity", "")
        if word:
            prefix_parts.append(word)
            if str(identity_gender or "").strip():
                locked.append("gender")
            if str(identity_age or "").strip():
                locked.append("age")
        else:
            if str(identity_gender or "").strip():
                prefix_parts.append(str(identity_gender).strip())
                locked.append("gender")
            if str(identity_age or "").strip():
                _add_age(str(identity_age))
    else:
        # 聊天室：人物造型窗口五项
        cg = str(character_gender or "").strip()
        ca = str(character_age or "").strip()
        g_key = _GENDER_KEYS.get(cg.lower(), "")
        a_key = _AGE_KEYS.get(ca.lower(), "")
        if g_key and a_key:
            prefix_parts.append(_EN_IDENTITY.get((g_key, a_key), ""))
            locked.extend(["gender", "age"])
        elif g_key:
            prefix_parts.append(_EN_IDENTITY.get((g_key, ""), ""))
            locked.append("gender")
            if ca and not a_key:
                _add_age(ca)
        elif a_key:
            prefix_parts.append(_EN_IDENTITY.get(("", a_key), ""))
            locked.append("age")
            if cg and not g_key:
                prefix_parts.append(cg)
                locked.append("gender")
        else:
            if cg:
                prefix_parts.append(cg)
                locked.append("gender")
            if ca:
                _add_age(ca)
    for field, value in (
        ("body", character_body), ("hair", character_hair), ("clothing", character_clothing),
    ):
        text = str(value or "").strip()
        if text:
            llm_fields[field] = text
    if llm_fields:
        name = str(self_name or "").strip()
        if name:
            llm_fields = {"name": name, **llm_fields}
    return ", ".join(part for part in prefix_parts if part), locked, llm_fields


def _untranslated_cjk_tokens(appearance: Dict[str, str], optimized: str) -> List[str]:
    """英文模式下检测输出里是否原样残留造型数据中的中文片段（说明 LLM 没翻译）。

    ⚠️ 跳过 ``name``：角色名是专有名词，英文提示词里保留中文名（如「伊伊」）是正常的。
    """
    hits: List[str] = []
    text = str(optimized or "")
    for field, value in (appearance or {}).items():
        if field == "name":
            continue
        raw = str(value or "")
        tokens = _CJK_RUN_RE.findall(raw)
        if not tokens and _CJK_CHAR_RE.search(raw):
            # 只有一个汉字（如「18岁」）⇒ 整段当原词比对
            tokens = [raw]
        for token in tokens:
            if token in text and token not in hits:
                hits.append(token)
    return hits


# ── 多人场景：出场角色硬锚定（2026-12-21）─────────────────────────────
# 病根：LLM 拿到「两人，一人…另一人…」这种无性别指代，底模就把两个人都画成女的，
# 甚至肢体串位。模板规则是「软的」，这里补一道「硬的」：
#   1. 模板要求 LLM 在输出**第一行**写人物名单（People in the scene: 爸爸 (he), …; 雏田 (she), …; two people. / none）；
#   2. 代码解析声明 → 把这些角色的造型要素（含性别）硬拼到提示词开头，
#      CLIP 直接拿到明确性别，不依赖 LLM 自觉。
# 判定口径（用户 2026-12-21 拍板）：**按 LLM 声明出场**——单人场景声明一个就只锚一个，
# 不会因为「账本里配了三个角色」就往单人画面里硬塞第二个人。
# 声明解析不到时退回「提示词里出现了角色名」，仍然锚不上就完全不拼（宁缺勿滥）。

#: 声明行前缀（容忍 LLM 先写 Output:/Prompt:/输出： 再写声明）
_CAST_LABEL_RE = re.compile(r"^\s*(?:output|prompt|输出|提示词)\s*[:：]\s*", re.IGNORECASE)
#: 名单行标题：新分段格式「People in the scene: / 画面人物：」（纯文本，不再加粗），兼容旧【出场】/【cast】
_CAST_HEAD_LABELS = (
    r"people\s+in\s+the\s+scene|cast|画面中的人物|画面人物|出场角色|登场角色|出场人物|出场|登场"
)
#: 名单行本体（容忍 ** 加粗标记、方括号、冒号在加粗内或外）
_CAST_LINE_RE = re.compile(
    r"^\s*\*{0,2}\s*[【\[]?\s*(?:" + _CAST_HEAD_LABELS + r")\s*[】\]]?\s*\*{0,2}\s*[:：]?\s*\*{0,2}\s*(?P<body>.*)$",
    re.IGNORECASE,
)
#: 只抹标记本身（名单与正文挤在同一行时用，正文要留着）
_CAST_MARKER_RE = re.compile(
    r"^\s*\*{0,2}\s*[【\[]?\s*(?:" + _CAST_HEAD_LABELS + r")\s*[】\]]?\s*\*{0,2}\s*[:：]?\s*\*{0,2}\s*",
    re.IGNORECASE,
)
_CAST_SPLIT_RE = re.compile(r"[、,，;；/]+")
_CAST_EMPTY = {"无", "没有", "无角色", "没有人", "none", "null", "n/a", "nil", "-", "—"}
#: 人数词（名单行结尾的 one person / two people / 单人 / 两人…），不当角色名
_CAST_COUNT_RE = re.compile(
    r"^(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|several|multiple|a\s+group|"
    r"单人|两人|三人|四人|五人|多人|一群人?)\s*(?:people|persons?|人|个人)?$",
    re.IGNORECASE,
)
#: 名单正文超过这个长度就认定「整行都是正文」，不当名单（防止把整条提示词吃掉）
_CAST_MAX_BODY = 240

#: 性别 → 代词。性别用自然叙述带出（「他/她」），不写「男性爸爸」这种标签式废话。
_ZH_PRONOUN = {"female": "她", "male": "他"}
_EN_PRONOUN = {"female": "she", "male": "he"}
_GENDER_KEYS = {
    "female": "female", "male": "male",
    "女性": "female", "女": "female", "男性": "male", "男": "male",
}
#: 年龄内部 key（child/teen/young/middle/elder）→ 统一 key。
#: ⚠️ 内部 key **一个都不许漏进提示词**（实测漏出过一个 `middle`），
#:    一律走 `_ZH_AGE` / `_EN_IDENTITY` 映射成自然说法。
_AGE_KEYS = {
    "child": "child", "teen": "teen", "young": "young", "middle": "middle", "elder": "elder",
    "儿童": "child", "少年": "teen", "青年": "young", "中年": "middle", "老年": "elder",
}
#: 正文里出现这些代词 ⇒ 该性别的角色出场（认代词指代，不只认名字）
_PRONOUN_RE = {
    "female": (re.compile(r"她"), re.compile(r"\b(?:she|her|hers)\b", re.IGNORECASE)),
    "male": (re.compile(r"他"), re.compile(r"\b(?:he|him|his)\b", re.IGNORECASE)),
}

#: 绝不能写进提示词的开发术语（写进去底模会画机器人）。
#: 命中后**不写名字**，只用自然身份（他/她 + 造型要素）代替。
_DEV_TERM_RE = re.compile(
    r"(?<![a-z])(?:bot|user_role|member_id|narrator)(?![a-z])|傀儡|我的角色|纯我的角色|旁白",
    re.IGNORECASE,
)


def _cast_names_from_body(body: str) -> List[str]:
    """从名单行正文里取出角色名（新分段格式 + 旧【出场】格式都认）。

    新格式：``尔尔 (she), teenage girl; 达不刘 (he), middle-aged man; two people.``
    —— 人物之间用分号隔开，取分号前、括号/逗号前的名字；人数词（two people / 两人）忽略。
    旧格式：``伊伊, 达不刈`` —— 没有分号时按顿号/逗号拆，每个词就是一个名字。
    """
    text = str(body or "").strip().strip("。.！!？?；;：: 　")
    if not text:
        return []
    if re.search(r"[;；]", text):
        tokens = re.split(r"[;；]+", text)
    else:
        tokens = _CAST_SPLIT_RE.split(text)
        # 「one person, teenage girl」这类以人数开头的单人名单（没有分号）⇒ 没有角色名
        first = re.split(r"[（(,，、/]", tokens[0], maxsplit=1)[0].strip("。.！!？?；;：: 　 ") if tokens else ""
        if first and _CAST_COUNT_RE.match(first):
            return []
    names: List[str] = []
    for token in tokens:
        name = re.split(r"[（(,，、/]", token, maxsplit=1)[0].strip("。.！!？?；;：: 　 ")
        if not name or name.lower() in _CAST_EMPTY or _CAST_COUNT_RE.match(name):
            continue
        names.append(name)
    return names


def _split_cast_declaration(text: str) -> Tuple[str, Optional[List[str]], str]:
    """从 LLM 原始输出里剥掉人物名单行（第一行）。

    返回 ``(剩余正文, 声明的角色名列表, 清洗后的名单行)``；**没有名单行 ⇒ 第二个值是 None**
    （调用方据此决定要不要退回「按名字出现」判定）。声明了「无 / none」⇒ 返回空列表
    （认它，别硬塞人）。第三个值是名单行原文：代码侧没有可锚定的角色时原样保留它。
    """
    raw = str(text or "")
    lines = raw.split("\n")
    for idx in range(min(3, len(lines))):
        candidate = _CAST_LABEL_RE.sub("", lines[idx], count=1).strip()
        match = _CAST_LINE_RE.match(candidate)
        if not match:
            continue
        body = match.group("body").strip()
        if len(body) > _CAST_MAX_BODY:
            continue
        rest = "\n".join(lines[:idx] + lines[idx + 1:])
        if len(rest.strip()) < 4:
            # ⚠️ 剥掉这一行正文就没了 ⇒ LLM 把「名单 + 正文」挤在同一行（没换行）。
            #   这时**不能整行吃掉**（提示词会被清空 ⇒ 本次生图直接失败），
            #   只抹掉标记本身、正文原样保留，并按「没有声明」处理（退回按名字出现判定）。
            cleaned = _CAST_MARKER_RE.sub("", candidate, count=1)
            return "\n".join([cleaned] + lines[idx + 1:]), None, ""
        return rest, _cast_names_from_body(body), candidate
    return raw, None, ""


def _cast_key(item: Dict[str, str]) -> str:
    return str(item.get("member_id") or item.get("name") or "")


def _match_declared_cast(
    declared: List[str], scene_characters: List[Dict[str, str]]
) -> List[Dict[str, str]]:
    """把 LLM 声明的名字对回 scene_characters（顺序按声明，认不出名字的忽略）。"""
    out: List[Dict[str, str]] = []
    used: set = set()
    for name in declared:
        for item in scene_characters:
            key = _cast_key(item)
            if not key or key in used:
                continue
            known = str(item.get("name") or "").strip()
            if not known:
                continue
            if name == known or name in known or known in name:
                out.append(item)
                used.add(key)
                break
    return out


def _cast_by_mention(
    scene_characters: List[Dict[str, str]], text: str
) -> List[Dict[str, str]]:
    """退回判定：提示词正文里出现了这个角色的名字/称呼才算出场。"""
    body = str(text or "")
    return [
        item for item in scene_characters
        if str(item.get("name") or "").strip()
        and str(item.get("name") or "").strip() in body
    ]


def _gender_key(item: Dict[str, str]) -> str:
    return _GENDER_KEYS.get(str((item or {}).get("gender") or "").strip().lower(), "")


def _cast_age(item: Dict[str, str], prompt_language: str) -> str:
    """年龄走映射表：内部 key（child/teen/young/middle/elder）绝不原样输出。

    认不出的原值（如「18岁」）原样保留 —— 与 `_identity_prefix` 同一口径。
    """
    raw = str((item or {}).get("age") or "").strip()
    if not raw:
        return ""
    a_key = _AGE_KEYS.get(raw.lower(), "")
    if not a_key:
        return raw
    if str(prompt_language).lower() == "en":
        return _EN_IDENTITY.get((_gender_key(item), a_key)) or _EN_IDENTITY.get(("", a_key)) or raw
    return _ZH_AGE.get(a_key, raw)


def _pronoun_in_text(gender: str, text: str) -> bool:
    """正文里有没有用这个性别的代词指代人（她/他、she/he…）。"""
    patterns = _PRONOUN_RE.get(gender)
    if not patterns:
        return False
    body = str(text or "")
    return any(pattern.search(body) for pattern in patterns)


def _cast_by_pronoun(
    scene_characters: List[Dict[str, str]],
    text: str,
    exclude_keys: set,
    pool: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    """代词指代补认：正文写了「她/他」但没写名字的角色。

    ⚠️ 只在**该性别在全部已知角色里唯一**时才认 —— 两个女性角色配在一起时，
    「她」指谁说不清，宁可不锚也不能瞎猜（否则单人场景会被硬塞出第二个人）。
    """
    universe = list(pool or []) + list(scene_characters)
    out: List[Dict[str, str]] = []
    for item in scene_characters:
        key = _cast_key(item)
        if not key or key in exclude_keys:
            continue
        gender = _gender_key(item)
        if not gender:
            continue
        same_gender = [x for x in universe if _gender_key(x) == gender]
        if len(same_gender) != 1:
            continue
        if _pronoun_in_text(gender, text):
            out.append(item)
    return out


def _resolve_cast(
    scene_characters: List[Dict[str, str]] | None,
    text: str,
    declared: Optional[List[str]],
    self_item: Optional[Dict[str, str]] = None,
    fixed_cast: bool = False,
) -> Tuple[List[Dict[str, str]], str]:
    """定出本图出场的**其他**角色（不含「画自己」那只，那只由调用方单独并进来）。

    顺序：LLM 声明 → 名字出现 → 代词唯一指代。返回 (角色列表, 判定方式说明)。
    2026-12-30：``fixed_cast=True``（控制台角色栏）时 scene_characters 是必须全部出场的
    固定清单，不再看 LLM 声明/名字出现。
    """
    known = [
        item for item in (scene_characters or [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    if self_item is not None:
        self_key = _cast_key(self_item)
        known = [item for item in known if _cast_key(item) != self_key]
    if not known:
        return [], "无候选角色"
    if fixed_cast:
        return list(known), "角色栏固定"
    if declared is None:
        matched = _cast_by_mention(known, text)
        how = "按名字出现"
    else:
        matched = _match_declared_cast(declared, known)
        how = "按 LLM 声明"
    extra = _cast_by_pronoun(
        known, text, {_cast_key(item) for item in matched},
        pool=[self_item] if self_item is not None else None,
    )
    if extra:
        how += " + 代词指代"
    return matched + extra, how


def _self_cast_item(
    name: str, member_id: str, *,
    gender: str = "", age: str = "", body: str = "", hair: str = "", clothing: str = "",
) -> Dict[str, str]:
    """把「画自己」那套已解析的五要素包成一条出场角色（统一格式，不裸拼在外面）。"""
    return {
        "name": str(name or "").strip(),
        "member_id": str(member_id or "").strip(),
        "gender": str(gender or "").strip(),
        "age": str(age or "").strip(),
        "body": str(body or "").strip(),
        "hair": str(hair or "").strip(),
        "clothing": str(clothing or "").strip(),
    }


def _cast_clause(item: Dict[str, str], prompt_language: str, include_appearance: bool = True) -> str:
    """一个出场角色的锚定短语：名字（或自然身份）+ 代词 + 造型要素。

    性别用「他/她」自然带出，不写「男性XX」；名字里带开发术语（Bot/傀儡/我的角色）时
    **不写名字**，只留代词与造型，避免底模画出机器人。年龄走 `_cast_age` 映射表。
    2026-12-30：``include_appearance=False`` 时名单行只写「名字（代词），年龄」，
    造型留在该角色自己的段落里（控制台角色栏固定出场用）。
    """
    en = str(prompt_language).lower() == "en"
    name = str(item.get("name") or "").strip()
    if name and _DEV_TERM_RE.search(name):
        name = ""
    pronoun = (_EN_PRONOUN if en else _ZH_PRONOUN).get(_gender_key(item), "")
    if en:
        # 2026-12-27：英文模式（模型配置了英文提示词）前缀只做「硬锚定」—— 名字 + 代词 +
        # 映射表英文年龄词（性别/年龄不让 LLM 碰）；身材/发型/服装一律交给 LLM
        #（来自 scene_characters / character_appearance），不在这里拼，避免中文造型原样漏进英文提示词。
        raw_age = str(item.get("age") or "").strip()
        a_key = _AGE_KEYS.get(raw_age.lower(), "")
        age_word = ""
        if a_key:
            age_word = _EN_IDENTITY.get((_gender_key(item), a_key)) or _EN_IDENTITY.get(("", a_key)) or ""
        elif raw_age:
            age_word = _en_age_fallback(raw_age)
        attrs = [age_word] if age_word else []
    else:
        attrs = [_cast_age(item, prompt_language)]
        if include_appearance:
            attrs += [_inline_lines(item.get(field)) for field in ("body", "hair", "clothing")]
        attrs = [value for value in attrs if value]
    if name and pronoun:
        head = f"{name} ({pronoun})" if en else f"{name}（{pronoun}）"
    else:
        head = name or pronoun
    parts = ([head] if head else []) + attrs
    return (", " if en else "，").join(parts)


#: 名单行行尾的人数词（2026-12-30 分段格式：two people / 两人…）
_EN_COUNT_WORD = {1: "one person", 2: "two people", 3: "three people", 4: "four people"}
_ZH_COUNT_WORD = {1: "单人", 2: "两人", 3: "三人", 4: "四人"}


def _cast_count_word(count: int, prompt_language: str) -> str:
    if str(prompt_language).lower() == "en":
        return _EN_COUNT_WORD.get(count, f"{count} people")
    return _ZH_COUNT_WORD.get(count, f"{count}人")


def _scene_cast_prefix(
    cast: List[Dict[str, str]] | None, prompt_language: str = "en",
    include_appearance: bool = True,
) -> str:
    """人物名单行（2026-12-30 分段格式第一行；2026-12-31 起改为纯文本标题，不再加粗 + 每人锚定短语 + 行尾人数）。"""
    clauses = [
        clause for clause in (
            _cast_clause(item, prompt_language, include_appearance=include_appearance)
            for item in (cast or [])
        ) if clause
    ]
    if not clauses:
        return ""
    count_word = _cast_count_word(len(clauses), prompt_language)
    if str(prompt_language).lower() == "en":
        return f"People in the scene: {'; '.join(clauses)}; {count_word}."
    return f"画面人物：{'；'.join(clauses)}；{count_word}。"


def _identity_scene_header(prefix: str, prompt_language: str = "en") -> str:
    """控制台主角色（没有角色清单）：把锁定的身份词放进名单行。

    ⚠️ 不写人数：控制台性别/年龄下拉只锁定主角色的身份，不决定画面人数（描述里可能是两人）。
    """
    text = str(prefix or "").strip()
    if not text:
        return ""
    if str(prompt_language).lower() == "en":
        return f"People in the scene: {text}."
    return f"画面人物：{text}。"


# ── 多人场景：人数一致性兜底（2026-12-22 反馈）─────────────────────────
# 病根：LLM 看到台词里没直接写「两人」就按模板兜底成「单人」，但正文又实打实写了
# 两个人的动作 ⇒ 同一条提示词既列了两人清单又说「单人」，底模直接懵。
# 这里只做最廉价的一致性校验（不改人数判定、不调 LLM）：出场角色清单 len >= 2
# 时，正文里若还出现「单人」/「one person」，替换成对应人数词（两人 / two people…）。
# 单人场景（清单 < 2）不进来，「单人」照样保留。
# 只换独立出现的「单人」（被标点/空白/开头结尾隔开），避免误伤「单人床」这类词。
_SOLO_ZH_RE = re.compile(r"(?<![\u4e00-\u9fffA-Za-z0-9])单人(?![\u4e00-\u9fffA-Za-z0-9])")
_SOLO_EN_RE = re.compile(r"\bone\s+person\b", re.IGNORECASE)
_ZH_MULTI_WORD = {2: "两人", 3: "三人"}
_EN_MULTI_WORD = {2: "two people", 3: "three people"}


def _fix_solo_mismatch(prompt: str, cast: List[Dict[str, str]] | None) -> str:
    """多人场景（出场锚定清单 len >= 2）却写了单人的兜底修正。"""
    count = len(cast or [])
    if count < 2:
        return prompt
    text = str(prompt or "")
    text = _SOLO_ZH_RE.sub(_ZH_MULTI_WORD.get(count, "多人"), text)
    text = _SOLO_EN_RE.sub(_EN_MULTI_WORD.get(count, "multiple people"), text)
    return text


#: 2027-01-01：单一瞬间兜底检测（防「一张图画出两个一模一样的人」）。
#: 04:37 实测：提示词写 "head turned away ... then faces back"，模型把前后两个姿势画成两个尔尔；
#: 12-31 18:14 实测："shifting from a bright winking pose to a demure pose" / "then breaking into
#: laughter after two seconds ... quickly composing herself" 同样画出两个人。
#: 时间连接词 / 时间流逝词本身就意味着「前后两个瞬间」⇒ 直接命中，不再要求附近出现动作词。
_POSE_CHAIN_WORD_RE = re.compile(
    r"\bthen\b|\bafter that\b|\bafterwards\b|\bnext,|\bfirst,|\bfinally\b|\beventually\b|"
    r"\bafter\s+(?:\d+|a|one|two|a few|a couple of)\s+(?:seconds?|moments?|beats?)\b|"
    r"\b(?:a|one|two|a few|a couple of)\s+(?:seconds?|moments?|beats?)\s+later\b|"
    r"然后|接着|随后|之后|后来|紧接着|片刻后|两秒后|过了?(?:一会|片刻|两秒|几秒)|"
    r"又转|转回来|又转身|又抬头|又低头|刚还|先.{0,16}再|先.{0,16}又",
    re.IGNORECASE,
)
#: 「从 A 变成 B / from A to B」的转场句式（不靠连接词也说明有两个状态）。
_POSE_TRANSITION_RE = re.compile(
    r"\b(?:shift(?:s|ed|ing)?|chang(?:e|es|ed|ing)|switch(?:es|ed|ing)?|transition(?:s|ed|ing)?|"
    r"mov(?:e|es|ed|ing)|went|go(?:es|ing)?|turn(?:s|ed|ing)?)\s+from\b[^.;]{0,90}\bto\b|"
    r"\bfrom\s+(?:a|an|the|her|his|one)?\s*[^.;]{0,50}\b(?:pose|position|stance|posture|expression|state)\b[^.;]{0,50}\bto\b|"
    r"\bnow\s+(?:stands?|sits?|leans?|faces?|turns?|looks?|smiles?|folds?|crosses?|hugs?|holds?|raises?|tilts?|bends?|"
    r"kneels?|kneeling|standing|sitting|facing|leaning|clasps?|compos\w*)\b|"
    r"从.{0,24}(?:变成|转为|换成|改为|切换到|过渡到|换到|变回)|"
    r"(?:变成|转为|换成|改成|改为|切换成|过渡成).{0,20}(?:姿势|姿态|动作|表情|朝向|站姿|坐姿|神情)",
    re.IGNORECASE,
)
_POSE_BACK_RE = re.compile(
    r"\bturns? back\b|\bturning back\b|\bfaces? back\b(?!\s+(?:toward|to|at))|\bfacing back\b(?!\s+(?:toward|to|at))|"
    r"\blooks? back\b|\blooking back\b|转回来|又转|又转身|又抬头|又低头|扭过头又|刚还",
    re.IGNORECASE,
)


def _multi_pose_hits(prompt: str) -> List[str]:
    """找出「先后两个姿势/动作」的痕迹（会被生图画成两个人或分镜）。返回命中片段（去重保序）。"""
    text = str(prompt or "")
    hits: List[str] = []
    for rx in (_POSE_BACK_RE, _POSE_CHAIN_WORD_RE, _POSE_TRANSITION_RE):
        for m in rx.finditer(text):
            hits.append(m.group(0).strip())
    out: List[str] = []
    seen: set = set()
    for h in hits:
        key = h.lower()
        if h and key not in seen:
            seen.add(key)
            out.append(h)
    return out


# 保留旧模块导出；完整编辑规则来自三语言模板，不再固定为 SD 权重。
OPTIMIZER_SYSTEM_PROMPT = "You are a professional visual prompt editor. Preserve the requested content, composition and medium, and use the specified backend syntax."


#: 2026-12-31：模板已禁用 Markdown（加粗标题 / 分节标题 / 列表 / 代码块），这里再做一道兜底清洗，
#: 防止 LLM 偶尔仍输出 **画面人物：** 这类标记把纯文本提示词带脏。只去标记，不合并分段、不改语义。
_MD_BOLD_RE = re.compile(r"\*\*|__")
_MD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+")
_MD_LIST_MARK_RE = re.compile(r"^\s{0,3}(?:[-*+•]|\d{1,2}[.)、])\s+")
_MD_HR_RE = re.compile(r"^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$")


def _strip_markdown_markers(text: str) -> str:
    """去掉 LLM 误输出的 Markdown 标记，只留纯文本内容（不合并分段、不改语义）。"""
    lines: List[str] = []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if _MD_HR_RE.match(line) or stripped.startswith("```"):
            continue
        cleaned = _MD_HEADING_RE.sub("", line, count=1)
        cleaned = _MD_LIST_MARK_RE.sub("", cleaned, count=1)
        cleaned = _MD_BOLD_RE.sub("", cleaned)
        cleaned = _MD_ITALIC_STAR_RE.sub(r"\1", cleaned)
        lines.append(cleaned)
    return "\n".join(lines)


def _clean_response(response: str) -> str:
    """移除常见输出前缀、外层引号、Markdown 标记和多余空白，保留画面文字与分段换行。"""
    result = response.strip()
    result = re.sub(r"^```[a-zA-Z_-]*\s*|\s*```$", "", result).strip()
    for prefix in ("Output:", "output:", "Prompt:", "prompt:"):
        if result.startswith(prefix):
            result = result[len(prefix):].strip()
            break
    if len(result) >= 2 and result[0] == result[-1] and result[0] in {"\"", "'"}:
        result = result[1:-1]
    # 2026-12-31：模板禁用 Markdown ⇒ 去掉 LLM 误输出的加粗 / 标题 / 列表标记
    result = _strip_markdown_markers(result)
    # 2026-12-30：分段格式要保留换行（名单行 / 每人一段 / 环境与动作），
    # 只压平每行内部多余空白，并去掉零宽字符（BOM 等）；空行丢弃。
    lines: List[str] = []
    for line in result.splitlines():
        cleaned = line.replace("\ufeff", "").replace("\u200b", "")
        cleaned = " ".join(cleaned.split())
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)

# 兜底词表文件（2026-12-20 归位：从作废的画图插件迁到聊天室插件自己的 templates 目录，
# 方便直接编辑；缺失或格式错时用内置默认词表）
_PERSONA_KEYWORDS_PATH = (
    Path(__file__).resolve().parents[1]
    / "prompts" / "templates" / "persona_keywords.toml"
)

_DEFAULT_PERSONA_KEYWORDS: Dict[str, Dict[str, Any]] = {
    "body": {
        # 随机区（短语）：身材不设 NSFW 区，sfw / nsfw 都从这里取
        # 2026-12-21：每条自带主语（身形/身段/体态），串进整句能一眼认出是身材；与 persona_keywords.toml 一致。
        "keywords": ["纤细高挑的身形", "苗条匀称的身形", "修长匀称的体态", "娇小玲珑的身段", "高挑纤瘦的身形"],
        # 2026-12-22：男性随机区（性别分流；占位，与 persona_keywords.toml 的 [body.male] 一致）
        "male": {
            "keywords": ["清瘦修长的身形", "肩宽腰窄的挺拔身形", "匀称结实的体魄", "高挑精瘦的身形", "偏瘦的挺拔体态"],
        },
    },
    "hair": {
        # 2026-12-29：发型不设 NSFW 区（nsfw 短语带「被…」额外主语易出鬼图，整区删除）；sfw / nsfw 都从这里取
        "keywords": ["乌黑长直发", "浅棕大波浪", "栗色侧麻花辫", "亚麻金羊毛卷", "樱花粉双马尾"],
        # 2026-12-22：男性随机区（性别分流；占位，与 persona_keywords.toml 的 [hair.male] 一致）
        "male": {
            "keywords": ["黑色短发", "利落的寸头", "深棕微卷短发", "银白短发", "黑色背头"],
        },
    },
    "clothing": {
        "keywords": ["白色碎花连衣裙", "浅蓝色衬衫配牛仔裤", "米色针织开衫配短裙", "黑色高领毛衣", "深蓝水手服"],
        "nsfw_keywords": [],
        # 2026-12-22：男性随机区（性别分流；占位，与 persona_keywords.toml 的 [clothing.male] 一致）
        "male": {
            "keywords": ["白色衬衫配黑色长裤", "黑色T恤配牛仔裤", "灰色卫衣配运动裤", "深色西装套装", "米色针织衫配休闲裤"],
            "nsfw_keywords": [],
        },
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


def _merge_subtable(default: Dict[str, Any], loaded: Dict[str, Any]) -> Dict[str, Any]:
    """合并性别子表（如 [body.male]）：缺的键沿用内置默认值，不原地改默认词表。"""
    out: Dict[str, Any] = {}
    for key, dval in default.items():
        value = loaded.get(key)
        if isinstance(dval, list):
            out[key] = (
                [str(item).strip() for item in value if str(item).strip()]
                if isinstance(value, list)
                else list(dval)
            )
        elif isinstance(dval, str):
            out[key] = value.strip() if isinstance(value, str) else dval
        elif isinstance(dval, bool):
            out[key] = bool(value) if key in loaded else dval
        else:
            out[key] = dval
    for key, value in loaded.items():
        if key in default:
            continue
        if isinstance(value, list):
            out[key] = [str(item).strip() for item in value if str(item).strip()]
        elif isinstance(value, str):
            out[key] = value.strip()
    return out


def _merge_keywords(base: Dict[str, Dict[str, Any]], raw: Dict[str, Any]) -> None:
    for section, defaults in base.items():
        loaded = raw.get(section)
        if not isinstance(loaded, dict):
            continue
        for key, default in defaults.items():
            if key not in loaded:
                continue
            value = loaded[key]
            if isinstance(default, dict):
                # 2026-12-22：性别子表（male）单独合并
                if isinstance(value, dict):
                    base[section][key] = _merge_subtable(default, value)
            elif isinstance(default, bool):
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
        section: {
            key: (
                list(value)
                if isinstance(value, list)
                else (
                    {k: (list(v) if isinstance(v, list) else v) for k, v in value.items()}
                    if isinstance(value, dict)
                    else value
                )
            )
            for key, value in values.items()
        }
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


def _is_male_gender(gender: str) -> bool:
    """性别值归一：男性（male / 男性 / 男 / 他）→ True；其余（含空串、女性）→ False。"""
    return str(gender or "").strip().lower() in {"male", "男性", "男", "m", "他"}


def _gender_section(sec: Dict[str, Any], gender: str) -> Dict[str, Any]:
    """2026-12-22 性别分流：男性走 sec["male"] 子表（不回落女池，避免男扮女装）。

    女池（keywords / nsfw_keywords）保持原样，空性别按女性处理。
    男池为空/未配置时返回空表 ⇒ 该字段不随机（不塞女性向短语）。
    """
    if not _is_male_gender(gender):
        return sec
    male = sec.get("male")
    return male if isinstance(male, dict) else {}


def _random_pool(section: str, cfg: Dict[str, Any], prompt_style: str, gender: str = "") -> list[str]:
    """按提示词风格挑随机区：nsfw 优先 nsfw_keywords，空则回退 sfw 的 keywords。

    仅用于**前台「随机」按钮**（用户手动点、要跟随提示词风格）。
    """
    sec = _gender_section(cfg.get(section, {}) or {}, gender)
    if str(prompt_style or "").strip().lower() == "nsfw":
        nsfw = [str(w) for w in (sec.get("nsfw_keywords") or []) if str(w).strip()]
        if nsfw:
            return nsfw
    return [str(w) for w in (sec.get("keywords") or []) if str(w).strip()]


def _random_pool_all(
    section: str, cfg: Dict[str, Any], prompt_style: str, gender: str = ""
) -> list[str]:
    """控制台「随机生成提示词」用的词表随机区（2026-12-29 起只做随机资料库，不再后台兜底）：

    - NSFW 模式：SFW + NSFW 两区合并、去重、保序（底模在 nsfw 下喂 sfw 词也画得很色，
      分流反而限制丰富度，所以两区一起随机）；
    - SFW 模式：只走 SFW 区（keywords）；
    - 性别分流（2026-12-22）：男性走 sec["male"] 子表，女性/空走原女池。

    风格分流只合并不限缩在 nsfw 一侧——sfw 侧保持干净，不被 nsfw 词污染。
    """
    sec = _gender_section(cfg.get(section, {}) or {}, gender)
    pool = [str(w) for w in (sec.get("keywords") or []) if str(w).strip()]
    if str(prompt_style or "").strip().lower() == "nsfw":
        pool += [str(w) for w in (sec.get("nsfw_keywords") or []) if str(w).strip()]
    return list(dict.fromkeys(pool))


def _build_optimizer_messages(
    description: str, *, api_format: str, prompt_syntax: str,
    scene_only: bool, is_img2img: bool, output_size: str,
    solo_mode: bool = False,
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
    self_member_id: str = "",
    self_name: str = "",
    fixed_cast: bool = False,
    reference_image_count: int = 0,
) -> List[Dict[str, Any]]:
    # utils 和 prompts 仍保留旧 re-export，在调用时加载模板以避免循环导入。
    from ..prompts.prompt_templates import load_prompt_template

    guidance = workflow_guidance if isinstance(workflow_guidance, dict) else {}
    positive = [str(item)[:500] for item in guidance.get("positive", []) if str(item).strip()][:4]
    negative = [str(item)[:500] for item in guidance.get("negative", []) if str(item).strip()][:4]
    payload = {
        "image_description": description, "api_format": api_format,
        "output_syntax": "tags" if uses_weighted_tags(api_format, prompt_syntax) else "natural",
        "scene_only": scene_only, "is_img2img": is_img2img, "output_size": output_size,
        # 2026-12-22：多人场景优化关掉时 ⇒ 强制 LLM 只画当前 Bot 自己（忽略描述里的其他角色）。
        "solo_mode": bool(solo_mode),
        "workflow_style_guidance": positive,
        "workflow_negative_constraints": negative,
    }
    if int(reference_image_count or 0) > 0:
        # 2026-12-30 图生图：本次用户消息里附带了参考图（多模态），告诉 LLM 有几张可看图。
        payload["reference_images_attached"] = int(reference_image_count)
    if str(prompt_language).lower() == "en":
        # 2026-12-27：英文模式造型分流（只看模型配置的提示词语言是不是英文）——
        # 性别/年龄由代码映射成英文词组、拼开头 + locked_fields 锁定（永远不交给 LLM）；
        # 身材/发型/服装整份进 character_appearance 交 LLM（翻译 + 整合），不看原文有没有中文。
        _, locked, appearance = _split_appearance_en(
            identity_gender=identity_gender, identity_age=identity_age,
            character_age=character_age, character_gender=character_gender,
            character_body=character_body, character_hair=character_hair,
            character_clothing=character_clothing, self_name=self_name,
        )
        if locked:
            payload["locked_fields"] = locked
        if appearance:
            payload["character_appearance"] = appearance
    else:
        # 2026-12-21：中文模式有值的要素不送值给 LLM（不让它读、也不让它写），
        # 只传「这些维度已锁定、别思考」的信号，最终由代码写进第一行人物名单。
        locked = _collect_locked_fields(
            identity_gender=identity_gender, identity_age=identity_age,
            character_age=character_age, character_gender=character_gender,
            character_body=character_body, character_hair=character_hair,
            character_clothing=character_clothing,
        )
        if locked:
            payload["locked_fields"] = locked
        # 2026-12-30：分段格式要按角色名做段落标题；中文模式造型值锁定不发，
        # 但名字要告诉 LLM，才能写「**尔尔：**」而不是「**主体：**」。
        name = str(self_name or "").strip()
        if name:
            payload["character_name"] = name
    # 2026-12-21 方案三：多人场景——把已配置造型的角色清单交给 LLM（含性别），
    # 让它在画面里出现多个人时按角色性别/造型写，避免「男女对话画成两个女人」。
    # ⚠️ 「画自己」那只不进这份清单：它的造型走 character_appearance（英文）或
    #    locked_fields + 代码锚定（中文），再放进 scene_characters 会让 LLM 收到重复/矛盾指令。
    #    代码侧的锚定照样会把它算进出场角色。
    if fixed_cast and scene_characters:
        # 2026-12-30：控制台角色栏 —— scene_characters 是必须全部出场的固定清单，
        # 模板据此不再按描述字数/「没有要求人物时不加人物」判断。
        payload["fixed_cast"] = True
    if scene_characters:
        exclude = str(self_member_id or "").strip()
        payload["scene_characters"] = [
            {field: str(item.get(field) or "").strip() for field in ("name", "gender", "age", "body", "hair", "clothing")}
            for item in scene_characters
            if isinstance(item, dict) and str(item.get("name") or "").strip()
            and not (exclude and str(item.get("member_id") or "").strip() == exclude)
        ]
    return [
        {"role": "system", "content": load_prompt_template(template_name, prompt_language, prompt_style)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _text_only_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把带多模态 content 片段的消息降级成纯文字消息（辅助模型不支持看图时用）。"""
    out: List[Dict[str, Any]] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            text = "\n".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and str(part.get("type") or "") == "text"
            )
            out.append({"role": message.get("role", "user"), "content": text})
        else:
            out.append(message)
    return out


async def optimize_prompt(
    ctx: "PluginContext",
    user_description: str,
    log_prefix: str = "[PromptOptimizer]",
    scene_only: bool = False,
    solo_mode: bool = False,
    llm_task: str = "utils",
    timeout_seconds: float = 60,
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
    self_member_id: str = "",
    self_name: str = "",
    fixed_cast: bool = False,
    reference_images: List[str] | None = None,
) -> Tuple[bool, str]:
    """返回 (成功, 提示词或错误)，新增后端/编辑参数不改变旧位置参数。

    2026-12-30 图生图：``reference_images``（data URI 列表）非空时把参考图作为多模态
    ``image_url`` 片段附在最后一条用户消息里一起喂给 LLM（图生图方向优化）。
    """
    if not user_description or not user_description.strip():
        return False, "描述不能为空"
    fixed_cast = bool(fixed_cast and scene_characters)
    reference_images = [
        str(item).strip() for item in (reference_images or [])
        if isinstance(item, str) and str(item).strip().startswith("data:image/")
    ][:5]

    logger.info(
        "%s 开始优化提示词，backend=%s，img2img=%s，风格=%s",
        log_prefix, api_format, is_img2img, prompt_style,
    )
    try:
        messages = await asyncio.to_thread(
            _build_optimizer_messages,
            user_description.strip(), api_format=api_format, prompt_syntax=prompt_syntax,
            scene_only=scene_only, is_img2img=is_img2img, output_size=output_size,
            solo_mode=solo_mode,
            template_name=template_name, prompt_language=prompt_language,
            prompt_style=prompt_style,
            workflow_guidance=workflow_guidance, character_age=character_age,
            character_gender=character_gender, character_body=character_body,
            character_hair=character_hair, character_clothing=character_clothing,
            identity_gender=identity_gender, identity_age=identity_age,
            scene_characters=scene_characters, self_member_id=self_member_id,
            self_name=self_name, fixed_cast=fixed_cast,
            reference_image_count=len(reference_images),
        )
        if reference_images:
            # 2026-12-30 图生图：参考图作为 OpenAI 风格 image_url 片段附在用户消息里
            # （宿主 llm_service 原生支持 content 列表里的 image_url data URL）。
            base_content = messages[-1].get("content") or ""
            messages[-1] = {
                "role": messages[-1].get("role", "user"),
                "content": [{"type": "text", "text": base_content}] + [
                    {"type": "image_url", "image_url": {"url": uri}}
                    for uri in reference_images
                ],
            }
            logger.info("%s 提示词优化附带 %d 张参考图（多模态看图）", log_prefix, len(reference_images))
        is_english = str(prompt_language).lower() == "en"
        # 英文模式（模型配置了英文提示词）造型分流：prefix_en = 代码直接拼开头的英文身份；
        # locked_en = 锁定维度（性别/年龄）；appearance_llm = 身材/发型/服装，整份交 LLM 翻译整合。
        if is_english:
            prefix_en, locked_en, appearance_llm = _split_appearance_en(
                identity_gender=identity_gender, identity_age=identity_age,
                character_age=character_age, character_gender=character_gender,
                character_body=character_body, character_hair=character_hair,
                character_clothing=character_clothing, self_name=self_name,
            )
        else:
            prefix_en, locked_en, appearance_llm = "", [], {}

        async def _ask_llm(reminder: str = "", previous: str = "") -> str:
            ask_messages = list(messages)
            if reminder and previous:
                ask_messages = ask_messages + [
                    {"role": "assistant", "content": previous},
                    {"role": "user", "content": reminder},
                ]
            elif reminder:
                # 2026-12-28：没有上一轮正文可回放时，把提醒并进最后一条用户消息，
                # 避免连续两条 user 消息（部分兼容接口不接受）。
                # 2026-12-30：最后一条可能是多模态 content 列表（带参考图），提醒追加成文本片段。
                last = ask_messages[-1]
                last_content = last.get("content")
                if isinstance(last_content, list):
                    ask_messages[-1] = {
                        "role": last.get("role", "user"),
                        "content": list(last_content) + [{"type": "text", "text": reminder}],
                    }
                else:
                    ask_messages[-1] = {
                        "role": "user",
                        "content": f"{last_content or ''}\n\n{reminder}",
                    }
            # 2026-12-30：不传 max_tokens —— 自动跟随宿主 utils 任务上限（当前 8192）。
            has_image_parts = any(isinstance(m.get("content"), list) for m in ask_messages)
            try:
                result = await ctx.llm.generate(
                    prompt=ask_messages, model=llm_task, temperature=0.3,
                    timeout_ms=int(timeout_seconds * 1000),
                )
            except Exception:  # noqa: BLE001
                if not has_image_parts:
                    raise
                logger.warning("%s 多模态提示词优化调用异常，降级为纯文字优化", log_prefix)
                result = await ctx.llm.generate(
                    prompt=_text_only_messages(ask_messages), model=llm_task, temperature=0.3,
                    timeout_ms=int(timeout_seconds * 1000),
                )
            if (not isinstance(result, dict) or result.get("success") is False) and has_image_parts:
                # 辅助模型不支持看图（或接口拒收多模态消息）→ 降级纯文字再试一次，不让优化整个失败
                logger.warning("%s 多模态提示词优化失败（辅助模型可能不支持看图），降级为纯文字优化", log_prefix)
                result = await ctx.llm.generate(
                    prompt=_text_only_messages(ask_messages), model=llm_task, temperature=0.3,
                    timeout_ms=int(timeout_seconds * 1000),
                )
            if not isinstance(result, dict) or result.get("success") is False:
                raise RuntimeError("提示词优化 LLM 调用失败")
            response = result.get("response", result.get("content", ""))
            if not isinstance(response, str) or not response.strip():
                used = result.get("completion_tokens")
                suffix = f"（completion_tokens={used}）" if used else ""
                if str(result.get("reasoning") or "").strip():
                    raise ValueError("提示词优化 LLM 只返回了思考内容，正文为空" + suffix)
                raise ValueError("提示词优化 LLM 返回空响应" + suffix)
            return response

        def _parse_optimized(raw_response: str) -> Tuple[str, Optional[List[str]], str]:
            # 2026-12-21：名单行必须在 _clean_response 之前剥 —— 它会把每行压平，
            #   压平后就分不清「名单行」和「正文」了。
            body, declared_cast, header_line = _split_cast_declaration(raw_response)
            text = _clean_response(body)
            if not text or text.startswith(("{", "[")) or len(text) > 6000:
                raise ValueError("提示词优化 LLM 返回无效提示词")
            if not uses_weighted_tags(api_format, prompt_syntax):
                text = strip_prompt_weights(text)
            if not text.strip():
                raise ValueError("提示词优化 LLM 返回无效提示词")
            return text, declared_cast, header_line

        try:
            response = await _ask_llm()
        except ValueError as exc:
            # 2026-12-28：思考型模型偶发把输出预算耗在思考上、正文为空 ⇒ 重问一次再放弃。
            message = str(exc)
            if "正文为空" not in message and "返回空响应" not in message:
                raise
            logger.warning(
                "%s 提示词优化 LLM 未给出正文（%s），要求直接输出最终提示词后再试一次",
                log_prefix, message,
            )
            response = await _ask_llm(reminder=OPTIMIZER_EMPTY_RETRY_HINT)
        optimized, declared_cast, header_line = _parse_optimized(response)
        # 2026-12-30：英文模式残留中文检查覆盖 character_appearance 与角色栏里的全部造型。
        leak_fields = dict(appearance_llm or {})
        if is_english and fixed_cast and scene_characters:
            for index, item in enumerate(scene_characters):
                if not isinstance(item, dict):
                    continue
                for field in ("body", "hair", "clothing"):
                    value = str(item.get(field) or "").strip()
                    if value:
                        leak_fields[f"cast{index}_{field}"] = value
        if is_english and leak_fields:
            # 2026-12-27：英文模式兜底 —— 若输出原样残留造型数据里的中文片段，让 LLM 重译一次。
            leaks = _untranslated_cjk_tokens(leak_fields, optimized)
            if leaks:
                logger.warning(
                    "%s 英文提示词仍残留未翻译的造型中文（%s），要求 LLM 重译一次",
                    log_prefix, "、".join(leaks[:4]),
                )
                reminder = (
                    "Your previous output still contains untranslated Chinese: "
                    + ", ".join(leaks[:4])
                    + ". Rewrite the entire final prompt in English, and translate every appearance element "
                    "from character_appearance and scene_characters faithfully into natural English. Output only the final prompt."
                )
                response = await _ask_llm(reminder, response)
                optimized, declared_cast, header_line = _parse_optimized(response)
                leaks = _untranslated_cjk_tokens(leak_fields, optimized)
                if leaks:
                    logger.warning(
                        "%s 重试后英文提示词仍残留中文：%s", log_prefix, "、".join(leaks[:4]),
                    )
        # 2027-01-01：单一瞬间兜底 —— 提示词里若仍残留「先后两个姿势/动作」（如 turned away ... then faces back），
        # 生图模型会把两个姿势画成两个一模一样的人（04:37 实测两人图）。让 LLM 按单一瞬间重写（最多 2 次）。
        pose_hits = _multi_pose_hits(optimized)
        for attempt in range(2):
            if not pose_hits:
                break
            logger.warning(
                "%s 提示词仍含先后动作/姿势（%s），要求 LLM 只保留一个定格姿势重写（第 %d 次）",
                log_prefix, "、".join(pose_hits[:4]), attempt + 1,
            )
            if is_english:
                reminder = (
                    "Your previous output still describes two successive poses or actions ("
                    + ", ".join(pose_hits[:4])
                    + "). One image must show a single frozen moment: do NOT write both the earlier pose (turned away / head down / "
                    "just jumped) and the later pose (turning back / facing forward / now stands). Pick ONE pose — normally the final "
                    "resting pose and facing direction — and delete the other pose and any then / after that / again linking. "
                    "Keep all appearance and setting details unchanged. Output only the final prompt."
                )
            else:
                reminder = (
                    "上一版仍写了先后两个姿势或动作（" + "、".join(pose_hits[:4]) + "）。"
                    "一张图只能有一个定格瞬间：不要同时写前面那个姿势（扭过头/低头/刚跳起来）和后面那个姿势（转回来/抬起头/现在站着），"
                    "只挑其中一个姿势（通常取最后停住的那一个）并写清朝向，删掉另一个姿势以及 then / 随后 / 又 之类的衔接，"
                    "其余造型与环境描写保持不变。只输出最终提示词。"
                )
            response = await _ask_llm(reminder, response)
            optimized, declared_cast, header_line = _parse_optimized(response)
            pose_hits = _multi_pose_hits(optimized)
        if pose_hits:
            logger.warning(
                "%s 重写后提示词仍含先后动作/姿势：%s", log_prefix, "、".join(pose_hits[:4]),
            )
        # 「画自己」的那只（Bot 本体）：已解析好的五要素，包成一条出场角色。
        # 2026-12-22 用户反馈：多人场景里不能「一套锚定清单 + 一套裸拼的五要素」两套叠加，
        # 所有出场角色必须进同一个清单、同一套格式，只拼一次。
        self_item = None
        if any((character_gender, character_age, character_body, character_hair, character_clothing)):
            self_item = _self_cast_item(
                self_name, self_member_id,
                gender=character_gender, age=character_age, body=character_body,
                hair=character_hair, clothing=character_clothing,
            )
        cast, how = _resolve_cast(
            scene_characters, optimized, declared_cast, self_item, fixed_cast=fixed_cast
        )
        # 画自己时自己一定出场 ⇒ 排在最前（正文里的主语通常就是她）
        full_cast = ([self_item] if self_item is not None else []) + cast
        # 2026-12-30：分段格式 —— 第一行人物名单由代码按已锚定清单重写（性别/年龄硬锚定不变），
        # LLM 自己写的名单行已在 _split_cast_declaration 里剥掉，不会出现两套名单。
        header = ""
        if full_cast and fixed_cast:
            # 角色栏固定清单：名单行只写「名字（代词），年龄 + 人数」，造型留给各自的段。
            header = _scene_cast_prefix(full_cast, prompt_language, include_appearance=False)
            if header:
                logger.info(
                    "%s [角色栏锚定] %s：固定 %d 个角色（%s）",
                    log_prefix, how, len(full_cast),
                    "、".join(str(item.get("name") or "") or "（无名字）" for item in full_cast),
                )
        elif full_cast:
            header = _scene_cast_prefix(full_cast, prompt_language)
            if header and (len(full_cast) >= 2 or self_item is None):
                logger.info(
                    "%s [多人锚定] %s：锚定 %d 个角色（%s）",
                    log_prefix, how, len(full_cast),
                    "、".join(str(item.get("name") or "") or "（无名字）" for item in full_cast),
                )
        else:
            # 单人场景（只有自己）/ 没有可锚定角色：锁定要素按页面顺序放进名单行。
            # 英文模式只放性别/年龄（映射后的英文词组，硬锚定）；身材/发型/服装已交 LLM
            # 翻译并写在该角色自己的段落里，这里不再拼（否则中英混排）。
            if is_english:
                prefix = prefix_en
            else:
                prefix = _identity_prefix(
                    identity_gender=identity_gender, identity_age=identity_age,
                    character_age=character_age, character_gender=character_gender,
                    character_body=character_body, character_hair=character_hair,
                    character_clothing=character_clothing, prompt_language=prompt_language,
                )
            if prefix:
                header = _identity_scene_header(prefix, prompt_language)
        if not header and header_line and not uses_weighted_tags(api_format, prompt_syntax):
            # 代码没有可锚定的角色/身份（如控制台未选性别年龄）：保留 LLM 自己写的名单行（去 Markdown 标记）。
            header = _strip_markdown_markers(header_line).strip()
        if header:
            optimized = f"{header}\n{optimized}"
        # 2026-12-22：多人场景的人数一致性兜底 —— 清单 >= 2 人时正文不许再写「单人」。
        optimized = _fix_solo_mismatch(optimized, full_cast)
        logger.info("%s 提示词优化完成，语法=%s", log_prefix, "tags" if uses_weighted_tags(api_format, prompt_syntax) else "natural")
        return True, optimized
    except Exception as exc:
        logger.exception("%s 提示词优化失败", log_prefix)
        return False, f"提示词优化失败: {exc}"

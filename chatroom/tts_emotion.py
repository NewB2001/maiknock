# -*- coding: utf-8 -*-
"""聊天室语音情绪自动判定（被动技能）：正则先行 + LLM 兜底。

设计口径（2026-12-22 用户拍板）：
- 用户不需要手动选语气；每次真正合成语音时由程序自动判定 emotion。
- 判定输入是**整条回复全文**（含【内心独白】和（动作描写）），它们只当情绪锚点，
  真正念出来的仍然只是台词（由 plugin._voice_text_from_reply 剥离）。
- 正则先跑：命中词表（chatroom/prompts/tts_emotion/templates/tts_emotion_keywords.toml，
  可随时编辑热加载）直接采用；没命中才问一次小 LLM；LLM 也拿不准或失败 ⇒ 不传 emotion。
- LLM 提示词模板与词表同目录（tts_emotion.md），只有一份，改完即生效，不写死在代码里
  （付费功能，用户随时看得见、改得动）。目录位置与旁白/替我想/生图三处 LLM 模板一致，
  都在各自的 chatroom/prompts/<功能>/templates/ 下。
- 词表与能力检查都在调用方完成；本模块只负责「文本 → 情绪值」，不关心服务商。
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger("plugin.maiknock.tts_emotion")

# 配置层：词表与 LLM 提示词模板都在 chatroom/prompts/tts_emotion/templates/
# （与旁白/替我想/生图三处 LLM 模板同属 chatroom/prompts/ 约定）。
# 两者都按 mtime 热加载，改完即生效；提示词只有一份，不分单次/批量。
_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts" / "tts_emotion" / "templates"
_KEYWORDS_PATH = _PROMPTS_DIR / "tts_emotion_keywords.toml"
_PROMPT_PATH = _PROMPTS_DIR / "tts_emotion.md"

# 情绪优先级（同分时靠前者胜出）
_EMOTION_ORDER: Tuple[str, ...] = (
    "happy", "sad", "angry", "fearful", "disgusted",
    "surprised", "calm", "fluent", "whisper",
)

# 否定前缀：命中词前面带这些前缀时不算命中（例如「不开心」不算 happy）
_NEG_PREFIXES: Tuple[str, ...] = (
    "不", "没", "未", "不要", "不是", "不太", "并不", "从不", "毫不", "没有",
)

# LLM 可能输出的别名/中文标签 → 标准情绪名
_ALIASES: Dict[str, str] = {
    "neutral": "calm", "平静": "calm", "中性": "calm",
    "lively": "fluent", "生动": "fluent", "活泼": "fluent",
    "高兴": "happy", "开心": "happy", "快乐": "happy",
    "悲伤": "sad", "难过": "sad",
    "愤怒": "angry", "生气": "angry",
    "害怕": "fearful", "恐惧": "fearful",
    "厌恶": "disgusted", "讨厌": "disgusted",
    "惊讶": "surprised", "吃惊": "surprised",
    "低语": "whisper", "耳语": "whisper",
}

_cache: Tuple[int, Dict[str, Dict[str, List[str]]]] = (-1, {})
_cache_lock = threading.Lock()


def _normalize_table(raw: Any) -> Dict[str, Dict[str, List[str]]]:
    """把 TOML 内容收敛成 {emotion: {"keywords": [...], "actions": [...]}}。"""
    table: Dict[str, Dict[str, List[str]]] = {}
    if not isinstance(raw, Mapping):
        return table
    for emotion_raw, value in raw.items():
        emotion = str(emotion_raw or "").strip().lower()
        if emotion not in _EMOTION_ORDER:
            continue
        if isinstance(value, Mapping):
            keywords = value.get("keywords")
            actions = value.get("actions")
        elif isinstance(value, list):
            keywords, actions = value, []
        else:
            continue
        clean: Dict[str, List[str]] = {"keywords": [], "actions": []}
        for bucket, name in ((keywords, "keywords"), (actions, "actions")):
            if not isinstance(bucket, list):
                continue
            for item in bucket:
                word = str(item or "").strip()
                if word and word not in clean[name]:
                    clean[name].append(word)
        if clean["keywords"] or clean["actions"]:
            table[emotion] = clean
    return table


_prompt_cache: Dict[str, Tuple[int, str]] = {}
_prompt_lock = threading.Lock()


def _load_prompt(path: Path) -> str:
    """读 LLM 提示词模板（按 mtime 热加载）；解析/读取失败沿用上一次内容。"""
    try:
        mtime = path.stat().st_mtime_ns
    except OSError as exc:  # noqa: BLE001
        logger.warning("语音情绪提示词模板读不到：%r", exc)
        return ""
    key = str(path)
    with _prompt_lock:
        cached = _prompt_cache.get(key)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError as exc:  # noqa: BLE001
            logger.warning("语音情绪提示词模板读取失败，沿用上一次内容：%r", exc)
            return cached[1] if cached else ""
        _prompt_cache[key] = (mtime, text)
        return text


def _render_prompt(path: Path, **values: Any) -> str:
    template = _load_prompt(path)
    if not template:
        return ""
    for key, value in values.items():
        template = template.replace("{" + key + "}", str(value))
    return template.strip()


def _load_keywords() -> Dict[str, Dict[str, List[str]]]:
    """读关键词表；按 mtime 热加载（改完词表立即生效，无需重启）。"""
    try:
        mtime = _KEYWORDS_PATH.stat().st_mtime_ns
    except OSError as exc:  # noqa: BLE001
        logger.warning("语音情绪词表读不到：%r", exc)
        return {}
    global _cache
    with _cache_lock:
        if _cache[0] == mtime:
            return _cache[1]
        try:
            import tomllib

            with _KEYWORDS_PATH.open("rb") as fh:
                raw = tomllib.load(fh)
        except Exception as exc:  # noqa: BLE001
            logger.warning("语音情绪词表解析失败，沿用上一次结果：%r", exc)
            return _cache[1]
        table = _normalize_table(raw)
        _cache = (mtime, table)
        return table


def _is_negated(text: str, start: int) -> bool:
    prefix = text[max(0, start - 2):start]
    return any(prefix.endswith(item) for item in _NEG_PREFIXES)


def _count_matches(text: str, word: str) -> int:
    if not word:
        return 0
    count = 0
    start = 0
    while True:
        index = text.find(word, start)
        if index < 0:
            break
        if not _is_negated(text, index):
            count += 1
        start = index + len(word)
    return count


def detect_rule(text: str, allowed: Sequence[str]) -> str:
    """纯词表匹配；返回 allowed 里得分最高的情绪，未命中返回空串。

    采用「长词优先」匹配：命中的长词会占用对应文本片段，短词不能再从里面
    重复得分（例如「压低声音」整体归 whisper，不会因为包含「低声」又给 calm 计分）。
    """
    source = str(text or "")
    allowed_set = {str(item).strip().lower() for item in (allowed or ()) if str(item).strip()}
    if not source.strip() or not allowed_set:
        return ""
    table = _load_keywords()
    entries: List[Tuple[str, str, int]] = []
    for emotion, groups in table.items():
        for word in groups.get("keywords", ()):
            if word:
                entries.append((emotion, word, 2))
        for word in groups.get("actions", ()):
            if word:
                entries.append((emotion, word, 1))
    if not entries:
        return ""
    entries.sort(key=lambda item: (-len(item[1]), -item[2]))
    consumed = [False] * len(source)
    scores: Dict[str, int] = {}
    for emotion, word, weight in entries:
        start = 0
        while True:
            index = source.find(word, start)
            if index < 0:
                break
            end = index + len(word)
            if not any(consumed[index:end]) and not _is_negated(source, index):
                # 不管该情绪是否被当前模型支持，都占用片段：避免「压低声音」在
                # whisper 被过滤后又从里面拆出「低声」算成 calm。
                for pos in range(index, end):
                    consumed[pos] = True
                if emotion in allowed_set:
                    scores[emotion] = scores.get(emotion, 0) + weight
            start = end
    if not scores:
        return ""
    best_emotion = ""
    best_key: Optional[Tuple[int, int]] = None
    for emotion, score in scores.items():
        order = _EMOTION_ORDER.index(emotion) if emotion in _EMOTION_ORDER else len(_EMOTION_ORDER)
        key = (score, -order)
        if best_key is None or key > best_key:
            best_key = key
            best_emotion = emotion
    return best_emotion


def _parse_llm_choice(response: Any, allowed: Sequence[str]) -> str:
    """解析 LLM 输出；返回允许列表里的情绪名，auto/无法识别返回空串。"""
    allowed_set = {str(item).strip().lower() for item in (allowed or ()) if str(item).strip()}
    text = str(response or "").strip().lower()
    if not text or not allowed_set:
        return ""
    for token in re.findall(r"[a-z]+", text):
        if token in ("auto", "none", "nothing", "default"):
            return ""
        mapped = _ALIASES.get(token, token)
        if mapped in allowed_set:
            return mapped
    for label, mapped in _ALIASES.items():
        if label in text and mapped in allowed_set:
            return mapped
    for emotion in allowed_set:
        if emotion in text:
            return emotion
    return ""


def _build_messages(reply: str, spoken: str, allowed: Sequence[str]) -> List[Dict[str, str]]:
    # 与逐句版共用同一份模板：整段判定 = 待判定句只有 1 项。
    items = [{"index": 0, "context": reply or spoken, "text": spoken}]
    system_prompt = _render_prompt(
        _PROMPT_PATH, allowed=", ".join(allowed), reply=reply or spoken,
        items=json.dumps(items, ensure_ascii=False),
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(items, ensure_ascii=False)},
    ]


async def analyze_emotion(
    ctx: Any,
    *,
    reply: str,
    spoken: str,
    allowed: Sequence[str],
    llm_task: str = "utils",
    timeout_seconds: float = 15.0,
) -> Tuple[str, str]:
    """判定本次朗读的情绪，返回 (emotion, source)。

    emotion 为空串表示不指定（交给 TTS 模型自动匹配）；source 为 rule / llm / ""。
    永不抛异常：任何失败都退回空串，不影响语音合成。
    """
    allowed_list = [str(item).strip().lower() for item in (allowed or ()) if str(item).strip()]
    if not allowed_list:
        return "", ""
    reply_text = str(reply or "").strip()
    spoken_text = str(spoken or "").strip()
    if not reply_text and not spoken_text:
        return "", ""
    # 1) 正则先行
    rule_emotion = detect_rule(reply_text or spoken_text, allowed_list)
    if rule_emotion:
        return rule_emotion, "rule"
    # 2) LLM 兜底
    llm = getattr(ctx, "llm", None)
    if llm is None or not hasattr(llm, "generate"):
        return "", ""
    try:
        result = await llm.generate(
            prompt=_build_messages(reply_text, spoken_text, allowed_list),
            model=str(llm_task or "utils"),
            temperature=0.1,
            max_tokens=16,
            timeout_ms=int(max(1.0, float(timeout_seconds)) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("语音情绪 LLM 判定失败：%r", exc)
        return "", ""
    if not isinstance(result, dict) or result.get("success") is False:
        return "", ""
    response = result.get("response", result.get("content", ""))
    chosen = _parse_llm_choice(response, allowed_list)
    if chosen:
        return chosen, "llm"
    return "", "llm"


# ── 2026-12-22：逐句情绪（按中文句末标点切分） ──────────────────────
_SENTENCE_ENDS: frozenset = frozenset("。？！?!~～…")
#: 一次回复最多拆几句：再多就合并到末句，避免几十次 TTS 请求把预算吃光。
_MAX_SEGMENTS = 8


def split_sentences(text: str, max_segments: int = _MAX_SEGMENTS) -> List[str]:
    """按中文句末标点切句（标点留在句尾）；省略号/波浪号连写不拆开。"""
    source = str(text or "").strip()
    if not source:
        return []
    parts: List[str] = []
    buf: List[str] = []
    for index, char in enumerate(source):
        buf.append(char)
        if char not in _SENTENCE_ENDS:
            continue
        nxt = source[index + 1] if index + 1 < len(source) else ""
        if nxt in "…~～":
            continue
        piece = "".join(buf).strip()
        if piece:
            parts.append(piece)
        buf = []
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    if max_segments > 0 and len(parts) > max_segments:
        head = parts[:max_segments - 1]
        head.append(" ".join(parts[max_segments - 1:]))
        parts = head
    return parts


def segment_contexts(reply: str, spoken: str) -> List[Dict[str, str]]:
    """把整条回复切成句，并将【内心】/（）动作挂到对应句上当情绪锚点。"""
    source = str(reply or "")
    chunks: List[Tuple[int, str]] = []
    clean: List[str] = []
    index = 0
    pairs = (("【", "】"), ("（", "）"), ("(", ")"))
    while index < len(source):
        chunk = None
        for opener, closer in pairs:
            if source[index] == opener:
                end = source.find(closer, index + 1)
                if end >= 0:
                    chunks.append((len(clean), source[index:end + 1]))
                    chunk = (end + 1, True)
                    break
        if chunk is not None:
            index = chunk[0]
            continue
        clean.append(source[index])
        index += 1
    clean_text = "".join(clean)
    if not clean_text.strip():
        clean_text = str(spoken or "")
    out: List[Dict[str, str]] = []
    cursor = 0
    for sentence in split_sentences(clean_text, max_segments=0):
        start = clean_text.find(sentence, cursor)
        if start < 0:
            start = cursor
        end = start + len(sentence)
        cursor = end
        anchors = [text for pos, text in chunks if start <= pos < end]
        context = " ".join([sentence] + anchors)
        out.append({"text": sentence, "context": context})
    if len(out) > _MAX_SEGMENTS:
        tail = out[_MAX_SEGMENTS - 1:]
        out = out[:_MAX_SEGMENTS - 1] + [{
            "text": " ".join(item["text"] for item in tail),
            "context": " ".join(item["context"] for item in tail),
        }]
    return out


def _build_batch_messages(
    reply: str, items: List[Dict[str, Any]], allowed: Sequence[str]
) -> List[Dict[str, str]]:
    payload = [
        {"index": item["index"], "context": item["context"], "text": item["text"]}
        for item in items
    ]
    system_prompt = _render_prompt(
        _PROMPT_PATH, allowed=", ".join(allowed), reply=reply,
        items=json.dumps(payload, ensure_ascii=False),
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


async def analyze_emotions(
    ctx: Any,
    *,
    reply: str,
    spoken: str,
    allowed: Sequence[str],
    llm_task: str = "utils",
    timeout_seconds: float = 15.0,
) -> List[Dict[str, str]]:
    """逐句判定情绪，返回 [{text, emotion, source}, ...]。

    正则先行；所有未命中的句子合并成**一次** LLM 调用兜底。任何失败都只让
    对应句子变成不指定情绪，不影响其它句子，也永不抛异常。
    """
    allowed_list = [str(item).strip().lower() for item in (allowed or ()) if str(item).strip()]
    segments = segment_contexts(reply, spoken)
    if not allowed_list or not segments:
        return []
    results: List[Dict[str, str]] = [
        {"text": seg["text"], "emotion": "", "source": ""} for seg in segments
    ]
    pending: List[Dict[str, Any]] = []
    for index, seg in enumerate(segments):
        emotion = detect_rule(seg["context"], allowed_list)
        if emotion:
            results[index] = {"text": seg["text"], "emotion": emotion, "source": "rule"}
        else:
            pending.append({"index": index, "context": seg["context"], "text": seg["text"]})
    if not pending:
        return results
    llm = getattr(ctx, "llm", None)
    if llm is None or not hasattr(llm, "generate"):
        return results
    try:
        response = await llm.generate(
            prompt=_build_batch_messages(
                str(reply or spoken), pending, allowed_list
            ),
            model=str(llm_task or "utils"),
            temperature=0.1,
            max_tokens=64,
            timeout_ms=int(max(1.0, float(timeout_seconds)) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("语音情绪逐句 LLM 判定失败：%r", exc)
        return results
    if not isinstance(response, dict) or response.get("success") is False:
        return results
    raw = response.get("response", response.get("content", ""))
    choices: List[Any] = []
    try:
        text = str(raw or "").strip()
        start, end = text.find("["), text.rfind("]")
        if start >= 0 and end > start:
            parsed = json.loads(text[start:end + 1])
            if isinstance(parsed, list):
                choices = parsed
    except Exception:  # noqa: BLE001
        choices = []
    if not choices:
        # 退化解析：逗号/换行分隔的英文词
        choices = [item.strip() for item in re.split(r"[,\n]", str(raw or "")) if item.strip()]
    for position, item in enumerate(pending):
        if position >= len(choices):
            break
        value = choices[position]
        if isinstance(value, dict):
            value = value.get("emotion", value.get("label", ""))
        chosen = _parse_llm_choice(value, allowed_list)
        results[item["index"]]["emotion"] = chosen
        results[item["index"]]["source"] = "llm"
    return results


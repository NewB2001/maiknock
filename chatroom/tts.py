# -*- coding: utf-8 -*-
"""聊天室内置 TTS 客户端（服务商 → 模型 → 音色 三级树）。

协议参考 WhiteCloudOL_maimai-tts-plugin（AGPL-3.0）的两种可用接入方式：
- ``tencenthub``：腾讯云 TokenHub MiniMax 兼容接口，JSON 请求、``/data/audio`` 返回 Hex；
- ``siliconflow``：OpenAI 兼容 ``audio/speech``，直接返回音频二进制。

服务商树存在 ``[voice].providers_json``；没有就落到内置默认树
（``tts_defaults.json``，来自原插件导出数据）。每家服务商有自己的
API Key、接口地址和模型列表，每个模型挂自己的音色列表。API Key
只从插件配置读取，绝不写日志。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import mimetypes
import random
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

_MAX_TEXT_CHARS = 4096
_MAX_REFERENCE_BYTES = 4 * 1024 * 1024
_SUCCESS_VALUES = (0, 200, "0", "success")
_AUDIO_MIME_ALLOWED = {
    "application/octet-stream", "binary/octet-stream", "application/ogg",
}
_JSON_CONTENT_TYPES = ("application/json", "text/json")

# 2026-12-22：情绪（emotion）能力。
# - 情绪值全集按 MiniMax/TokenHub 协议定义；某模型实际支持哪些由 capability 决定。
# - 各服务商协议把情绪参数放在哪，登记在这里；未登记的服务商不会收到情绪参数。
#   新增服务商支持情绪时，只需在表里加一行 + 在 _build_payload 里准备好对应容器。
_EMOTION_VALUES: Tuple[str, ...] = (
    "happy", "sad", "angry", "fearful", "disgusted",
    "surprised", "calm", "fluent", "whisper",
)
# 2026-12-22：Qwen-Audio-TTS 的情绪标签（写进文本的行内标签，不是 JSON 字段）。
# 与 MiniMax 的 9 个**分组隔离**：allowed_emotions 只返回当前服务商那一组，
# 换回 MiniMax 时这 23 个标签完全不进入请求体，不会报错。
_QWEN_EMOTION_VALUES: Tuple[str, ...] = (
    "sad", "amazed", "deep and loud shouting", "trembling", "angry", "excited",
    "sarcastic", "curious", "like dracula", "bored", "tired", "scornful",
    "shouting", "asmr", "panicked", "mischievously", "empathetic", "whispers",
    "reluctantly", "crying", "serious", "very slowly", "very fast",
)
_EMOTION_PROVIDER_TARGETS: Dict[str, Tuple[str, str]] = {
    "tencenthub": ("voice_setting", "emotion"),
}
# Qwen 的情绪不是 JSON 字段，而是行内标签前缀写进 text；这里登记目标为文本。
_EMOTION_TEXT_PROVIDERS = frozenset({"qwen"})

# 2026-12-22：Qwen 的 23 个标签是「表演指令」，分属不同维度，可叠加（不是互斥单选）。
# - 可变维度：逐句判定、逐句不同——情绪的流动本来就该跟随台词。
# - 稳定维度：整段只取一个、全句共用——一个人一段话里不会忽耳语忽大吼、忽快忽慢。
#   稳定维度若逐句切换，听感就是「判若两人」，这正是维度化改造要治的病。
_QWEN_DIMENSIONS: Dict[str, Tuple[str, ...]] = {
    "emotion": (
        "sad", "amazed", "angry", "excited", "sarcastic", "curious",
        "bored", "tired", "scornful", "panicked", "mischievously",
        "empathetic", "reluctantly", "crying", "serious",
    ),
    "physical": ("trembling",),
    "volume": ("whispers", "shouting", "asmr", "deep and loud shouting"),
    "speed": ("very slowly", "very fast"),
    "timbre": ("like dracula",),
}
_QWEN_STABLE_DIMS = ("volume", "speed", "timbre")
_QWEN_DIM_OF: Dict[str, str] = {
    tag: dim for dim, tags in _QWEN_DIMENSIONS.items() for tag in tags
}


def qwen_dimension(tag: str) -> str:
    """返回标签所属维度；非 Qwen 标签返回空串。"""
    return _QWEN_DIM_OF.get(str(tag or "").strip().lower(), "")


def qwen_stable_tags(tags: Sequence[str]) -> List[str]:
    """从一堆(整段聚合的)命中标签里，每个稳定维度只保留一个。

    同一个维度里出现多个（如 whispers 与 shouting 同时命中）时，取出现次数
    最多的；次数相同取在全文中最先出现的那个，保证结果稳定、可复现。
    """
    counts: Dict[str, int] = {}
    first_pos: Dict[str, int] = {}
    for pos, tag in enumerate(tags or ()):
        value = str(tag or "").strip().lower()
        if not value or qwen_dimension(value) not in _QWEN_STABLE_DIMS:
            continue
        counts[value] = counts.get(value, 0) + 1
        first_pos.setdefault(value, pos)
    chosen: Dict[str, str] = {}
    for value in counts:
        dim = qwen_dimension(value)
        prev = chosen.get(dim)
        if prev is None or counts[value] > counts[prev] or (
            counts[value] == counts[prev] and first_pos[value] < first_pos[prev]
        ):
            chosen[dim] = value
    return list(chosen.values())
#: 情绪值 → 中文标签（落盘留档与页面提示用）。
_EMOTION_LABELS: Dict[str, str] = {
    "happy": "高兴", "sad": "悲伤", "angry": "愤怒", "fearful": "害怕",
    "disgusted": "厌恶", "surprised": "惊讶", "calm": "平静",
    "fluent": "生动", "whisper": "低语",
    # Qwen-Audio-TTS 行内标签
    "amazed": "惊叹", "deep and loud shouting": "深沉大喊", "trembling": "颤抖",
    "excited": "兴奋", "sarcastic": "讽刺", "curious": "好奇",
    "like dracula": "吸血鬼语气", "bored": "无聊", "tired": "疲倦",
    "scornful": "轻蔑", "shouting": "大喊", "asmr": "ASMR轻声",
    "panicked": "惊慌", "mischievously": "调皮", "empathetic": "共情",
    "whispers": "低声耳语", "reluctantly": "不情愿", "crying": "哭泣",
    "serious": "严肃", "very slowly": "非常缓慢", "very fast": "非常快速",
}


def emotion_label(emotion: str) -> str:
    """取情绪的中文标签；未知值返回空串。"""
    return _EMOTION_LABELS.get(str(emotion or "").strip().lower(), "")


def concat_audio(chunks: Sequence[bytes], response_format: str) -> bytes:
    """把逐句合成的音频拼成一条（WAV 无损重封装，MP3 直接拼接）。

    不支持的格式 / 参数不一致时返回空串，调用方应回退整段单请求。
    """
    data = [bytes(item) for item in (chunks or ()) if item]
    if not data:
        return b""
    fmt = str(response_format or "").strip().lower()
    if fmt == "wav":
        try:
            params = None
            frames: List[bytes] = []
            for item in data:
                with wave.open(io.BytesIO(item), "rb") as reader:
                    current = (
                        reader.getnchannels(), reader.getsampwidth(),
                        reader.getframerate(), reader.getcomptype(),
                    )
                    if params is None:
                        params = current
                    elif current != params:
                        return b""
                    frames.append(reader.readframes(reader.getnframes()))
            if params is None:
                return b""
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as writer:
                writer.setnchannels(params[0])
                writer.setsampwidth(params[1])
                writer.setframerate(params[2])
                writer.writeframes(b"".join(frames))
            return buffer.getvalue()
        except Exception:  # noqa: BLE001
            return b""
    if fmt in ("mp3", "mpeg"):
        return b"".join(data)
    return b""


class TTSError(RuntimeError):
    """TTS 配置或上游响应不可用（消息里不含 API Key）。"""

    def __init__(self, message: str, *, status: int = 0) -> None:
        super().__init__(message)
        #: 上游 HTTP 状态码（仅 429 等限流场景会带，便于调用方区分"限流"与"真超时"）。
        self.status = int(status or 0)


# 2026-12-22：上游 429 限流治理（成熟方案 = 漏桶节流 + 指数退避重试）。
# 实机：7 路瞬时并发全部撞 429；429 看的是**请求数**不是字数。
# ① 全局节流：相邻两次 TTS 请求至少间隔 _MIN_REQUEST_INTERVAL_S，把「瞬时并发」
#    摊成「有间隔的伪并发」。用 asyncio.Lock 串行化取号，保证多协程/多 Bot 都守约。
# ② 退避重试：单个请求遇 429 做指数退避 + 抖动（见 _post_json）。
_MIN_REQUEST_INTERVAL_S = 0.15
_request_lock: Optional[asyncio.Lock] = None
_next_request_at: float = 0.0


async def _throttle_request() -> None:
    """全局请求节流：任意两次 TTS 请求的发起间隔 ≥ _MIN_REQUEST_INTERVAL_S。

    这样即使上层把 7 句用 gather 并发打过来，底层也会错峰发出，
    不再是「同一瞬间 7 个请求」。这是漏桶的简化实现，锁内只做取号+等待，
    真正的网络请求在锁外并发，所以墙钟时间只增加 (N-1)×间隔，不是累加请求耗时。
    """
    global _request_lock, _next_request_at
    if _request_lock is None:
        _request_lock = asyncio.Lock()
    async with _request_lock:
        now = time.monotonic()
        wait = _next_request_at - now
        if wait > 0:
            await asyncio.sleep(wait)
        # 取号：本次请求之后，下一个请求最早的时间点。
        _next_request_at = max(now, _next_request_at) + _MIN_REQUEST_INTERVAL_S


_RETRY_429_CODES = (429,)
_RETRY_429_ATTEMPTS = 3
_RETRY_429_BASE_S = 0.4


def _default_tree() -> Dict[str, Any]:
    """内置默认服务商树（来自原 TTS 插件导出的 ``tts_defaults.json``）。"""
    path = Path(__file__).resolve().parent / "tts_defaults.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"providers": []}
    return payload if isinstance(payload, dict) else {"providers": []}


def _normalize_voice(raw: Any) -> Dict[str, Any]:
    """把任意输入收敛成一条音色记录（id 必填，其余可空）。"""
    data = raw if isinstance(raw, dict) else {}
    return {
        "id": str(data.get("id") or "").strip(),
        "name": str(data.get("name") or "").strip(),
        "reference_file": str(data.get("reference_file") or "").strip(),
        "reference_text": str(data.get("reference_text") or "").strip(),
    }


def _normalize_model(raw: Any) -> Dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    voices_raw = data.get("voices")
    voices: List[Dict[str, Any]] = []
    seen: set = set()
    for item in voices_raw if isinstance(voices_raw, list) else []:
        voice = _normalize_voice(item)
        if voice["id"] and voice["id"] not in seen:
            seen.add(voice["id"])
            voices.append(voice)
    model: Dict[str, Any] = {
        "id": str(data.get("id") or "").strip(),
        "name": str(data.get("name") or "").strip(),
        "voices": voices,
    }
    # 2026-12-22：模型条目可显式声明支持的 emotion 列表（空列表=明确不支持）；
    # 没有该键时由 allowed_emotions() 按服务商+模型名推断。
    if isinstance(data.get("emotions"), list):
        model["emotions"] = _normalize_emotion_list(data.get("emotions"))
    return model


def _normalize_emotion_list(values: Any) -> List[str]:
    # 两组全集都认：配置里显式写 Qwen 标签时不能被丢掉。
    known = set(_EMOTION_VALUES) | set(_QWEN_EMOTION_VALUES)
    result: List[str] = []
    for item in values if isinstance(values, list) else []:
        value = str(item or "").strip().lower()
        if value in known and value not in result:
            result.append(value)
    return result


def _infer_model_emotions(provider: str, model_id: str) -> List[str]:
    """按服务商协议 + 模型名推断支持的情绪；未登记服务商返回空（自动跳过）。"""
    kind = str(provider or "").strip().lower()
    # Qwen：23 个行内标签，独立一组，不与 MiniMax 混。
    if kind == "qwen":
        return list(_QWEN_EMOTION_VALUES) if "qwen-audio" in str(model_id or "").lower() else []
    if kind not in _EMOTION_PROVIDER_TARGETS:
        return []
    mid = str(model_id or "").strip().lower()
    if "minimax" not in mid and "speech" not in mid:
        # 非 MiniMax 语音模型：协议未确认支持情绪，保守返回空（不传 emotion）。
        return []
    if "2.8" in mid:
        # 2.8 系列：支持情绪控制，但不支持 whisper（腾讯云 TokenHub 文档）
        return [item for item in _EMOTION_VALUES if item != "whisper"]
    if "2.6" in mid:
        return list(_EMOTION_VALUES)
    if "02" in mid or "01" in mid:
        # 早期 02/01 系列：只支持基础情绪（无 fluent / whisper）
        return ["happy", "sad", "angry", "fearful", "disgusted", "surprised", "calm"]
    return [item for item in _EMOTION_VALUES if item != "whisper"]


def allowed_emotions(cfg: Optional[Mapping[str, Any]] = None) -> List[str]:
    """当前服务商/模型支持的情绪列表；不支持返回空列表。"""
    data = dict(cfg or {})
    provider = str(data.get("provider") or "").strip().lower()
    if provider not in _EMOTION_PROVIDER_TARGETS and provider not in _EMOTION_TEXT_PROVIDERS:
        return []
    if isinstance(data.get("emotions"), list):
        return _normalize_emotion_list(data.get("emotions"))
    return _infer_model_emotions(provider, str(data.get("model") or ""))


def _normalize_provider(raw: Any) -> Dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    models_raw = data.get("models")
    models: List[Dict[str, Any]] = []
    seen: set = set()
    for item in models_raw if isinstance(models_raw, list) else []:
        model = _normalize_model(item)
        if model["id"] and model["id"] not in seen:
            seen.add(model["id"])
            models.append(model)
    return {
        "id": str(data.get("id") or "").strip(),
        "kind": str(data.get("kind") or "").strip().lower(),
        "name": str(data.get("name") or "").strip(),
        "endpoint": str(data.get("endpoint") or "").strip(),
        "api_key": str(data.get("api_key") or "").strip(),
        "models": models,
    }


def _parse_providers_json(raw: Any) -> List[Dict[str, Any]]:
    """解析 ``providers_json`` 字段；坏 JSON 或结构不对都返回空列表。"""
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return []
    if isinstance(payload, dict):
        payload = payload.get("providers")
    items = payload if isinstance(payload, list) else []
    providers: List[Dict[str, Any]] = []
    seen: set = set()
    for item in items:
        provider = _normalize_provider(item)
        if provider["id"] and provider["id"] not in seen:
            seen.add(provider["id"])
            providers.append(provider)
    return providers


def providers_from_config(cfg: Optional[Mapping[str, Any]] = None) -> List[Dict[str, Any]]:
    """读取服务商树：先看 ``providers_json``，没有就落到内置默认树。

    API Key 优先用树内每家自己的；内置树里 Key 为空时再从旧的
    ``api_keys`` 映射 / ``api_key`` 字段补上，让旧配置无缝过渡。
    """
    data = dict(cfg or {})
    raw_tree = str(data.get("providers_json") or "").strip()
    if raw_tree:
        # 显式保存过的树是唯一数据源；否则已清空的 Key 会从旧字段复活。
        return _parse_providers_json(raw_tree)
    providers = [
        _normalize_provider(item) for item in _default_tree().get("providers", [])
    ]
    legacy_keys = data.get("api_keys")
    legacy_keys = legacy_keys if isinstance(legacy_keys, Mapping) else {}
    legacy_key = str(data.get("api_key") or "")
    for provider in providers:
        if not provider["api_key"]:
            provider["api_key"] = str(legacy_keys.get(provider["id"]) or "").strip() \
                or (legacy_key if provider["id"] == str(data.get("provider") or "") else "")
    return providers


def resolve_route(
    cfg: Optional[Mapping[str, Any]] = None,
    *,
    provider_id: Optional[str] = None,
    model_id: Optional[str] = None,
    voice_id: Optional[str] = None,
) -> Dict[str, Any]:
    """按 ``服务商 -> 模型 -> 音色`` 三级路由取当前要用的合成配置。

    输出是一份平铺 dict，直接喂 :func:`settings_from_config`。三级都缺省时
    用 ``active_provider/active_model/active_voice`` 指定的路由；某级找不到
    就逐级回退到第一个可用项。什么都没有时抛 :class:`TTSError`。
    """
    data = dict(cfg or {})
    providers = providers_from_config(data)
    if not providers:
        raise TTSError("还没有配置任何语音服务商")
    want_provider = str(provider_id or data.get("active_provider") or data.get("provider") or "").strip()
    provider = next((p for p in providers if p["id"] == want_provider), None) \
        or next((p for p in providers if p["kind"] == want_provider), None) \
        or providers[0]
    models = provider["models"]
    if not models:
        raise TTSError(f"服务商「{provider['name'] or provider['id']}」还没有模型")
    want_model = str(model_id or data.get("active_model") or data.get("model") or "").strip()
    model = next((m for m in models if m["id"] == want_model), None) or models[0]
    voices = model["voices"]
    if not voices:
        raise TTSError(f"模型「{model['name'] or model['id']}」还没有音色")
    want_voice = str(voice_id or data.get("active_voice") or data.get("voice") or "").strip()
    voice = next((v for v in voices if v["id"] == want_voice), None) or voices[0]
    route: Dict[str, Any] = {
        "provider": provider["kind"],
        "api_key": provider["api_key"],
        "endpoint": provider["endpoint"],
        "model": model["id"],
        "voice": voice["id"],
        "voice_name": voice["name"],
        "voice_reference_file": voice["reference_file"],
        "voice_reference_text": voice["reference_text"],
        "response_format": str(data.get("response_format") or "wav"),
        "speed": data.get("speed", 1.0),
        "timeout_seconds": data.get("timeout_seconds", 90),
        "max_audio_size_mb": data.get("max_audio_size_mb", 20),
    }
    # 解析结果附带「当前服务商/模型支持的情绪列表」；不支持时为空列表。
    route["emotions"] = allowed_emotions(route)
    return route


def resolve_bot_route(cfg: Optional[Mapping[str, Any]], bot_id: str) -> Dict[str, Any]:
    """解析 Bot 专属路由；未完整配置或路由已失效时拒绝回退到全局音色。"""
    data = dict(cfg or {})
    routes = data.get("bot_routes_json")
    if isinstance(routes, str):
        try:
            routes = json.loads(routes)
        except (TypeError, ValueError):
            routes = {}
    if not isinstance(routes, Mapping):
        raise TTSError("请先移步 配置-语音-Bot的音色使用情况 完成配置")
    route = routes.get(str(bot_id or ""))
    if not isinstance(route, Mapping):
        raise TTSError("请先移步 配置-语音-Bot的音色使用情况 完成配置")
    provider_id = str(route.get("provider") or "").strip()
    model_id = str(route.get("model") or "").strip()
    voice_id = str(route.get("voice") or "").strip()
    if not (provider_id and model_id and voice_id):
        raise TTSError("请先移步 配置-语音-Bot的音色使用情况 完成配置")
    providers = providers_from_config(data)
    provider = next((p for p in providers if p["id"] == provider_id), None)
    model = next((m for m in (provider or {}).get("models", []) if m["id"] == model_id), None)
    voice = next((v for v in (model or {}).get("voices", []) if v["id"] == voice_id), None)
    if not (provider and model and voice):
        raise TTSError("请先移步 配置-语音-Bot的音色使用情况 完成配置")
    return resolve_route(
        data,
        provider_id=provider_id,
        model_id=model_id,
        voice_id=voice_id,
    )


def describe_route(cfg: Optional[Mapping[str, Any]] = None) -> Dict[str, str]:
    """给 WebUI 试听返回一条人类可读的路由说明（不含 Key）。"""
    data = dict(cfg or {})
    providers = providers_from_config(data)
    want_provider = str(data.get("active_provider") or data.get("provider") or "").strip()
    provider = next((p for p in providers if p["id"] == want_provider), None) \
        or (providers[0] if providers else {})
    models = provider.get("models") or []
    want_model = str(data.get("active_model") or data.get("model") or "").strip()
    model = next((m for m in models if m["id"] == want_model), None) \
        or (models[0] if models else {})
    voices = model.get("voices") or []
    want_voice = str(data.get("active_voice") or data.get("voice") or "").strip()
    voice = next((v for v in voices if v["id"] == want_voice), None) \
        or (voices[0] if voices else {})
    return {
        "provider_id": str(provider.get("id") or ""),
        "provider_name": str(provider.get("name") or ""),
        "model_id": str(model.get("id") or ""),
        "model_name": str(model.get("name") or ""),
        "voice_id": str(voice.get("id") or ""),
        "voice_name": str(voice.get("name") or ""),
    }


class VoiceSettings(NamedTuple):
    provider: str
    api_key: str
    endpoint: str
    model: str
    voice: str
    response_format: str
    speed: float
    reference_file: str
    reference_text: str
    timeout_seconds: int
    max_audio_size_mb: int

    @property
    def ready(self) -> bool:
        return bool(self.api_key.strip() and self.endpoint.strip() and self.model.strip())


def settings_from_config(cfg: Optional[Mapping[str, Any]] = None) -> VoiceSettings:
    """把插件配置里的 [voice] 段规整成一份设置（缺项走默认值）。"""
    data = dict(cfg or {})
    provider = str(data.get("provider") or "tencenthub").strip().lower()
    keys = data.get("api_keys")
    if isinstance(keys, Mapping):
        api_key = str(keys.get(provider) or "")
    else:
        # 兼容还没有分服务商 Key 的旧配置。
        api_key = str(data.get("api_key") or "")
    try:
        speed = float(data.get("speed", 1.0))
    except (TypeError, ValueError):
        speed = 1.0
    try:
        timeout = int(data.get("timeout_seconds", 90))
    except (TypeError, ValueError):
        timeout = 90
    try:
        max_mb = int(data.get("max_audio_size_mb", 20))
    except (TypeError, ValueError):
        max_mb = 20
    return VoiceSettings(
        provider=provider,
        api_key=api_key.strip(),
        endpoint=str(data.get("endpoint") or "").strip(),
        model=str(data.get("model") or "").strip(),
        voice=str(data.get("voice") or "").strip(),
        response_format=str(data.get("response_format") or "wav").strip().lower(),
        speed=max(0.5, min(2.0, speed)),
        reference_file=str(data.get("voice_reference_file") or "").strip(),
        reference_text=str(data.get("voice_reference_text") or "").strip(),
        timeout_seconds=max(5, min(300, timeout)),
        max_audio_size_mb=max(1, min(100, max_mb)),
    )


def _pointer(payload: Any, path: str) -> Any:
    """取 JSON Pointer（只支持 ``/a/b``，TTS 响应用不到数组）。"""
    node = payload
    for part in [p for p in str(path or "").split("/") if p]:
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _success(value: Any) -> bool:
    return any(type(value) is type(item) and value == item for item in _SUCCESS_VALUES)


def _build_payload(
    settings: VoiceSettings, text: str, reference_uri: Optional[str] = None,
    emotion: str = "", instruction: str = "",
) -> Dict[str, Any]:
    if settings.provider == "tencenthub":
        # 与工作台里 tencenthub profile 的 custom 协议保持一致。
        payload: Dict[str, Any] = {
            "model": settings.model,
            "text": text,
            "voice_setting": {
                "voice_id": settings.voice,
                "speed": settings.speed,
                "vol": 1,
                "pitch": 0,
            },
            "audio_setting": {"sample_rate": 32000},
            "format": settings.response_format,
        }
    elif settings.provider == "qwen":
        # 千问 AI 平台非实时 TTS：input 嵌套结构，情绪是写进 text 的行内标签。
        # 23 个标签是表演指令、可叠加：[whispers][trembling]台词（已实测 HTTP 200）。
        # emotion 可传单个字符串或标签列表；列表时按维度顺序拼成多个前缀。
        if isinstance(emotion, (list, tuple)):
            tags = [str(t).strip() for t in emotion if str(t or "").strip()]
        else:
            tags = [str(emotion).strip()] if str(emotion or "").strip() else []
        spoken_text = "".join("[%s]" % t for t in tags) + text if tags else text
        instruction_text = str(instruction or "").strip()
        qwen_input: Dict[str, Any] = {
            "text": spoken_text,
            "voice": settings.voice,
            "format": settings.response_format,
            "sample_rate": 24000,
        }
        # 2026-12-22：自然语言语气指令——细腻语气（轻吟/娇喘/撒娇埋怨）靠它，
        # 23 个固定标签只是粗粒度补充。实测 instruction 生效且出合法音频。
        if instruction_text:
            qwen_input["instruction"] = instruction_text
        payload = {"model": settings.model, "input": qwen_input}
    else:
        payload = {
            "model": settings.model,
            "input": text,
            "voice": settings.voice,
            "response_format": settings.response_format,
            "speed": settings.speed,
        }
        if reference_uri:
            # 本地素材音色：用参考音频 + 原文替代云端音色 ID。
            payload.pop("voice", None)
            payload["references"] = [{"audio": reference_uri, "text": settings.reference_text}]
    # 2026-12-22：情绪参数按服务商协议落点写入；未登记/不支持的模型不会走到这里。
    if emotion:
        target = _EMOTION_PROVIDER_TARGETS.get(settings.provider)
        container = payload.get(target[0]) if target else None
        if target and isinstance(container, dict):
            container[target[1]] = emotion
    return payload


def _reference_data_uri(settings: VoiceSettings, data_dir: Path) -> str:
    raw = str(settings.reference_file or "").strip()
    if not raw:
        raise TTSError("本地素材音色缺少参考音频文件")
    if not settings.reference_text:
        raise TTSError("本地素材音色缺少参考录音文字")
    path = Path(raw)
    if not path.is_absolute():
        path = Path(data_dir) / path
    try:
        data = path.read_bytes()
    except OSError:
        raise TTSError("参考音频文件读取失败") from None
    if not data:
        raise TTSError("参考音频文件为空")
    if len(data) > _MAX_REFERENCE_BYTES:
        raise TTSError("参考音频文件超过 4 MiB")
    mime = mimetypes.guess_type(path.name)[0] or "audio/wav"
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _post_json(
    endpoint: str, headers: Mapping[str, str], payload: Mapping[str, Any],
    timeout: float, max_bytes: int,
) -> Tuple[int, bytes, str]:
    """同步 POST；在事件循环里由 asyncio.to_thread 调用，避免阻塞宿主。

    2026-12-22：上游返回 429 时做**有界退避重试**（带随机抖动，避免并发请求
    同时重试再撞限流）。重试总耗时算在 ``timeout`` 预算内，不突破调用方给的时限。
    """
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        endpoint, data=body, method="POST",
        headers=dict(headers, **{"Content-Type": "application/json"}),
    )
    deadline = time.monotonic() + max(1.0, float(timeout))
    for attempt in range(_RETRY_429_ATTEMPTS):
        try:
            with urllib.request.urlopen(request, timeout=max(1.0, deadline - time.monotonic())) as response:
                status = int(response.getcode() or 0)
                content_type = str(response.headers.get("Content-Type") or "")
                raw = response.read(max_bytes + 1)
            return status, raw, content_type
        except urllib.error.HTTPError as exc:
            # 只读错误码，不读响应体：上游可能把请求参数回显出来。
            if exc.code in (401, 403):
                raise TTSError("API Key 无效或无权使用该服务，请检查并重新填写。", status=exc.code) from None
            if exc.code in _RETRY_429_CODES and attempt + 1 < _RETRY_429_ATTEMPTS:
                delay = _RETRY_429_BASE_S * (2 ** attempt) + random.uniform(0, _RETRY_429_BASE_S)
                if time.monotonic() + delay < deadline:
                    time.sleep(delay)
                    continue
                # 预算不够再等 ⇒ 直接把 429 抛给调用方（真实原因不再伪装成超时）。
                raise TTSError(
                    f"语音接口限流（HTTP {exc.code}），重试预算不足。", status=exc.code
                ) from None
            raise TTSError(
                f"语音接口请求失败（HTTP {exc.code}），请稍后重试或检查服务商配置。",
                status=exc.code,
            ) from None
        except Exception:
            raise TTSError("语音接口连接失败，请检查网络和服务商地址后重试。") from None
    raise TTSError("语音接口限流（HTTP 429），请稍后重试。", status=429)


def _fetch_audio_url(url: str, timeout: float, max_bytes: int) -> bytes:
    """下载 Qwen 返回的音频 URL（同步，由 asyncio.to_thread 调用）。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            media = str(response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if media and not media.startswith("audio/") and media not in _AUDIO_MIME_ALLOWED:
                raise TTSError("音频下载链接返回的不是音频（%s）" % media[:40])
            return response.read(max_bytes + 1)
    except TTSError:
        raise
    except Exception as exc:
        raise TTSError("下载音频失败：%s" % exc) from None


def _validate_audio(data: bytes, settings: VoiceSettings) -> None:
    if not data:
        raise TTSError("语音接口返回了空音频")
    limit = settings.max_audio_size_mb * 1024 * 1024
    if len(data) > limit:
        raise TTSError(f"音频超过大小上限（{settings.max_audio_size_mb} MiB）")
    fmt = settings.response_format
    if fmt == "wav":
        if not (data[:4] == b"RIFF" and len(data) >= 12 and data[8:12] == b"WAVE"):
            raise TTSError("上游音频缺少有效 WAV 标识")
    elif fmt in ("mp3", "mpeg"):
        if not (data.startswith(b"ID3") or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)):
            raise TTSError("上游音频缺少有效 MP3 标识")


async def synthesize(
    text: str,
    cfg: Optional[Mapping[str, Any]] = None,
    *,
    data_dir: Path,
    timeout_s: Optional[float] = None,
    post_json: Optional[Callable[..., Tuple[int, bytes, str]]] = None,
) -> bytes:
    """合成一段语音并返回音频字节；失败抛 :class:`TTSError`。

    ``post_json`` 仅供离线测试注入，签名与模块内的 :func:`_post_json` 一致。
    """
    settings = settings_from_config(cfg)
    if not settings.ready:
        raise TTSError("语音未配置好：请填 API Key、接口地址和模型")
    if any(ord(char) > 127 or ord(char) < 32 for char in settings.api_key):
        raise TTSError("API Key 无效：密钥里有不支持的字符，请检查并重新填写。")
    spoken = str(text or "").strip()
    if not spoken:
        raise TTSError("朗读内容为空")
    if len(spoken) > _MAX_TEXT_CHARS:
        raise TTSError(f"朗读内容超过 {_MAX_TEXT_CHARS} 字")
    budget = settings.timeout_seconds
    if timeout_s is not None:
        budget = min(budget, max(1.0, float(timeout_s)))
    limit = settings.max_audio_size_mb * 1024 * 1024
    headers = {"Authorization": f"Bearer {settings.api_key}"}
    reference_uri: Optional[str] = None
    if settings.provider == "siliconflow" and settings.reference_file:
        reference_uri = await asyncio.to_thread(_reference_data_uri, settings, data_dir)
    # 2026-12-22：情绪必须同时满足「服务商协议支持 + 当前模型支持」，否则静默忽略。
    # Qwen 是多标签（列表），逐标签过滤；MiniMax 仍是单字符串（互斥单选）。
    allowed = allowed_emotions(cfg)
    raw_emotion = (cfg or {}).get("emotion") or ""
    if isinstance(raw_emotion, (list, tuple)):
        allowed_set = set(allowed)
        filtered = [str(t).strip().lower() for t in raw_emotion
                    if str(t or "").strip().lower() in allowed_set]
        if settings.provider == "qwen":
            emotion = filtered
        else:
            # 2026-12-23：MiniMax 侧（腾讯云 TokenHub 等）voice_setting.emotion 是单字符串，
            # 传数组会被 Go 结构拒为 HTTP 400。plugin 传来的 tags 列表在此归一为单值。
            emotion = filtered[0] if filtered else ""
    else:
        emotion = str(raw_emotion).strip().lower()
        if emotion not in allowed:
            emotion = ""
    # Qwen 的自然语言语气指令；MiniMax 忽略此字段。
    instruction = str((cfg or {}).get("instruction") or "").strip() if settings.provider == "qwen" else ""
    payload = _build_payload(settings, spoken, reference_uri, emotion, instruction)
    post = post_json or _post_json
    # 2026-12-22：发请求前先过全局节流（相邻请求错峰 ≥150ms），把瞬时并发摊开。
    # 429 的内部退避重试在 _post_json 里，不重复节流。
    await _throttle_request()
    status, raw, content_type = await asyncio.to_thread(
        post, settings.endpoint, headers, payload, budget, limit
    )
    if status < 200 or status >= 300:
        raise TTSError(f"语音接口返回 HTTP {status}")
    if settings.provider == "tencenthub":
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TTSError("语音接口返回的不是 JSON") from None
        code = _pointer(decoded, "/base_resp/status_code")
        if not _success(code):
            raise TTSError("语音接口业务状态不是成功")
        encoded = _pointer(decoded, "/data/audio")
        if not isinstance(encoded, str) or not encoded:
            raise TTSError("语音接口返回里没有音频数据")
        try:
            audio = binascii.unhexlify(encoded)
        except (ValueError, binascii.Error):
            raise TTSError("语音接口返回的音频不是有效 Hex") from None
    elif settings.provider == "qwen":
        # 千问返回的是音频 URL，需要二次下载（在剩余预算内）。
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TTSError("语音接口返回的不是 JSON") from None
        audio_url = _pointer(decoded, "/output/audio/url")
        if not isinstance(audio_url, str) or not audio_url:
            raise TTSError("语音接口返回里没有音频 URL")
        audio = await asyncio.to_thread(
            _fetch_audio_url, audio_url, max(1.0, budget - 2.0), limit
        )
    else:
        media = content_type.split(";", 1)[0].strip().lower()
        if media and not media.startswith("audio/") and media not in _AUDIO_MIME_ALLOWED \
                and not any(media.startswith(x) for x in _JSON_CONTENT_TYPES):
            raise TTSError(f"语音接口返回的不是音频（{media[:40]}）")
        audio = raw
    _validate_audio(audio, settings)
    return audio

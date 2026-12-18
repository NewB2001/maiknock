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
import json
import mimetypes
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Tuple

_MAX_TEXT_CHARS = 4096
_MAX_REFERENCE_BYTES = 4 * 1024 * 1024
_SUCCESS_VALUES = (0, 200, "0", "success")
_AUDIO_MIME_ALLOWED = {
    "application/octet-stream", "binary/octet-stream", "application/ogg",
}
_JSON_CONTENT_TYPES = ("application/json", "text/json")


class TTSError(RuntimeError):
    """TTS 配置或上游响应不可用（消息里不含 API Key）。"""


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
    return {
        "id": str(data.get("id") or "").strip(),
        "name": str(data.get("name") or "").strip(),
        "voices": voices,
    }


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
    return {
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
) -> Dict[str, Any]:
    if settings.provider == "tencenthub":
        # 与工作台里 tencenthub profile 的 custom 协议保持一致。
        return {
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
    payload: Dict[str, Any] = {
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
    """同步 POST；在事件循环里由 asyncio.to_thread 调用，避免阻塞宿主。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        endpoint, data=body, method="POST",
        headers=dict(headers, **{"Content-Type": "application/json"}),
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(response.getcode() or 0)
            content_type = str(response.headers.get("Content-Type") or "")
            raw = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        # 只读错误码，不读响应体：上游可能把请求参数回显出来。
        if exc.code in (401, 403):
            raise TTSError("API Key 无效或无权使用该服务，请检查并重新填写。") from None
        raise TTSError(f"语音接口请求失败（HTTP {exc.code}），请稍后重试或检查服务商配置。") from None
    except Exception:
        raise TTSError("语音接口连接失败，请检查网络和服务商地址后重试。") from None
    return status, raw, content_type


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
    payload = _build_payload(settings, spoken, reference_uri)
    post = post_json or _post_json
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
    else:
        media = content_type.split(";", 1)[0].strip().lower()
        if media and not media.startswith("audio/") and media not in _AUDIO_MIME_ALLOWED \
                and not any(media.startswith(x) for x in _JSON_CONTENT_TYPES):
            raise TTSError(f"语音接口返回的不是音频（{media[:40]}）")
        audio = raw
    _validate_audio(audio, settings)
    return audio

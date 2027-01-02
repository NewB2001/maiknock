# -*- coding: utf-8 -*-
"""聊天室语音页的参考音频分片上传与托管存储。"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

_MAX_BYTES = 4 * 1024 * 1024
_CHUNK_BYTES = 45 * 1024
_STALE_PART_AGE_S = 24 * 3600
_ORPHAN_REF_AGE_S = 7 * 24 * 3600


def _audio_suffix(data: bytes, name: str) -> str:
    suffix = Path(name).suffix.lower()
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return ".wav"
    if data.startswith(b"ID3") or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return ".mp3"
    if suffix == ".m4a" and len(data) > 12 and data[4:8] == b"ftyp":
        return ".m4a"
    if data.startswith(b"OggS") and suffix == ".ogg":
        return ".ogg"
    if suffix == ".aac" and (data.startswith(b"ADIF") or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xF6 == 0xF0)):
        return ".aac"
    raise ValueError("音频内容无效，仅支持 WAV、MP3、M4A、Ogg 或 AAC")


def _cleanup_staging(staging: Path, keep_id: str) -> None:
    """清理超过 24 小时仍未完成的旧上传分片（不碰当前上传）。"""
    now = time.time()
    try:
        items = list(staging.glob("*.part"))
    except OSError:
        return
    for item in items:
        if item.name == f"{keep_id}.part":
            continue
        try:
            if now - item.stat().st_mtime > _STALE_PART_AGE_S:
                item.unlink(missing_ok=True)
        except OSError:
            continue


def reference_files_from_providers_json(providers_json: Any) -> list:
    """从 providers_json 提取所有 reference_file 相对路径（只读解析，失败返回空）。"""
    try:
        tree = json.loads(str(providers_json or ""))
    except (TypeError, ValueError):
        return []
    raw_providers = tree.get("providers") if isinstance(tree, dict) else tree
    providers = raw_providers if isinstance(raw_providers, list) else []
    refs = []
    for provider in providers:
        if not isinstance(provider, dict):
            continue
        for model in provider.get("models") or []:
            if not isinstance(model, dict):
                continue
            for voice in model.get("voices") or []:
                if not isinstance(voice, dict):
                    continue
                ref = str(voice.get("reference_file") or "").strip()
                if ref:
                    refs.append(ref)
    return refs


def cleanup_unreferenced(
    root: Path, referenced_paths: Optional[Iterable[Any]] = None,
    *, max_age_s: float = _ORPHAN_REF_AGE_S,
) -> int:
    """清理 reference_audio/ 下超过保留期且未被当前音色树引用的文件。

    只处理 ``reference_audio/<文件名>`` 这一层的相对路径，不碰绝对路径、
    子目录或 reference_audio_uploads/ 暂存区；删除失败逐文件忽略。
    """
    directory = root / "reference_audio"
    if not directory.is_dir():
        return 0
    keep = set()
    for raw in referenced_paths or ():
        text = str(raw or "").strip().replace("\\", "/")
        if not text:
            continue
        path = Path(text)
        if path.is_absolute():
            continue
        parts = [part for part in path.parts if part not in ("", ".")]
        if len(parts) == 2 and parts[0] == "reference_audio":
            keep.add(parts[1])
    now = time.time()
    removed = 0
    try:
        items = list(directory.iterdir())
    except OSError:
        return 0
    for item in items:
        if not item.is_file() or item.name in keep:
            continue
        try:
            if now - item.stat().st_mtime > max_age_s:
                item.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def _save_chunk(root: Path, upload_id: str, name: str, offset: int, chunk: bytes, size: int, final: bool) -> Dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", upload_id or ""):
        raise ValueError("上传编号无效")
    safe_name = Path(name or "").name
    if not safe_name or len(safe_name) > 200:
        raise ValueError("音频文件名无效")
    if size <= 0 or size > _MAX_BYTES:
        raise ValueError("参考音频不能超过 4 MiB")
    if offset < 0 or len(chunk) > _CHUNK_BYTES or offset + len(chunk) > size:
        raise ValueError("上传分片数据无效")
    root.mkdir(parents=True, exist_ok=True)
    staging = root / "reference_audio_uploads"
    staging.mkdir(parents=True, exist_ok=True)
    _cleanup_staging(staging, upload_id)
    part = staging / f"{upload_id}.part"
    received = part.stat().st_size if part.exists() else 0
    if offset != received:
        raise ValueError("上传分片顺序错误，请重新选择文件")
    with part.open("ab") as stream:
        stream.write(chunk)
    received += len(chunk)
    if not final:
        return {"done": False, "received": received, "size": size}
    if received != size:
        part.unlink(missing_ok=True)
        raise ValueError("上传文件不完整，请重新选择文件")
    raw = part.read_bytes()
    try:
        suffix = _audio_suffix(raw, safe_name)
    except ValueError:
        part.unlink(missing_ok=True)
        raise
    stem = re.sub(r"[^\w-]", "_", Path(safe_name).stem)[:40] or "voice"
    directory = root / "reference_audio"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{stem}-{upload_id[-12:]}{suffix}"
    if destination.exists():
        part.unlink(missing_ok=True)
        raise ValueError("同名上传文件已存在，请重新选择文件")
    try:
        part.replace(destination)
    except OSError:
        part.unlink(missing_ok=True)
        raise
    return {"done": True, "path": f"reference_audio/{destination.name}"}


async def save_upload(
    root: Path, upload_id: str, name: str, offset: int, data: str, size: int, final: bool,
) -> Dict[str, Any]:
    try:
        chunk = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("上传数据不是有效的音频分片") from None
    return await asyncio.to_thread(_save_chunk, root, upload_id, name, offset, chunk, size, final)

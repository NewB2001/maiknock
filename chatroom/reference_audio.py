# -*- coding: utf-8 -*-
"""聊天室语音页的参考音频分片上传与托管存储。"""
from __future__ import annotations

import asyncio
import base64
import binascii
import re
from pathlib import Path
from typing import Any, Dict

_MAX_BYTES = 4 * 1024 * 1024
_CHUNK_BYTES = 45 * 1024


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

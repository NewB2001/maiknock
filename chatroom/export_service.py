# -*- coding: utf-8 -*-
"""麦麦聊天室 · 导出服务方法（2026-12-24，P2-1 模块拆分）。

从 ``service.py`` 拆出的独立领域 mixin：``ChatroomService`` 继承本类获得
``_export_with_media / shell_export_save / shell_export_room``。
依赖宿主提供 ``self._room_by_id / self._ledger / self._alread /
self._system_downloads_dir``；预览上限仍从 ``service.EXPORT_PREVIEW_MAX_CHARS``
动态读取（测试/配置可继续 monkeypatch service 模块常量）。
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import export as export_mod


class ExportServiceMixin:
    """房间导出：流式落盘保存 + 分页文本预览。"""

    async def _export_with_media(
        self, room_id: str, fmt: str, media_dir: Optional[Path] = None,
        include_media: bool = True,
    ) -> Dict[str, Any]:
        """导出文本 + 媒体文件清单（2026-12-07 目录导出）。

        从**账本原始行**取 emoji_data / voice_id（不走 _page_message 的分片裁剪），
        返回 ``content``（已带相对路径引用）、``media_files=[(relpath, bytes)]``。

        2026-12-24 P0-1：传入 ``media_dir`` 时改为**逐条流式落盘**（读一个写一个，
        不再把所有媒体字节同时攒在内存里），返回里的 ``media_files`` 为空、
        ``media_paths`` 记录已写相对路径。
        2026-12-24 P1-5：``include_media=False`` 只导出纯文本（不读/不写任何媒体文件）。
        """
        room = self._room_by_id(room_id)  # type: ignore[attr-defined]
        room_name = str((room or {}).get("name") or "")
        ledger = self._ledger()  # type: ignore[attr-defined]
        segments: List[Dict[str, Any]] = []
        if ledger is not None:
            segments = await self._alread(ledger.list_timeline, room_id, True) or []  # type: ignore[attr-defined]
        # 原始消息行（小列：emoji_media_id / voice_id；旧 inline 行按需单条读取）
        raw_by_id: Dict[str, Dict[str, Any]] = {}
        if ledger is not None and include_media:
            for row in await self._alread(ledger.list_messages, room_id, "", True) or []:  # type: ignore[attr-defined]
                raw_by_id[str(row.get("message_id") or "")] = row

        media_map: Dict[str, Dict[str, str]] = {}
        media_files: List[tuple] = []
        written: List[str] = []
        img_no = 0
        voice_no = 0

        def _emit_media(rel: str, blob: bytes) -> None:
            if media_dir is None:
                media_files.append((rel, blob))
                return
            media_dir.mkdir(parents=True, exist_ok=True)
            (media_dir / Path(rel).name).write_bytes(blob)
            written.append(rel)

        if include_media:
            for seg in segments:
                for m in (seg.get("messages") or []):
                    mid = str(m.get("message_id") or "")
                    raw = raw_by_id.get(mid) or {}
                    refs: Dict[str, str] = {}
                    # 图片：2026-12-24 起媒体外置（emoji_media_id）；兼容旧 inline 行。
                    if ledger is not None and (
                        raw.get("emoji_media_id") or raw.get("emoji_data")
                    ):
                        resolved = await self._alread(ledger.get_message_media, mid)  # type: ignore[attr-defined]
                        if resolved:
                            blob, mime, ext = resolved
                            if str(mime or "").split(";", 1)[0].strip().lower().startswith("image/"):
                                img_no += 1
                                rel = f"media/image-{img_no}.{ext or 'png'}"
                                _emit_media(rel, blob)
                                refs["image"] = rel
                    # 语音：voice_id → voice_blob（外置媒体或旧 data_uri）
                    vid = str(raw.get("voice_id") or "")
                    if vid and ledger is not None:
                        resolved_v = await self._alread(ledger.get_voice_media, vid)  # type: ignore[attr-defined]
                        if resolved_v:
                            vblob, vmime, vext = resolved_v
                            voice_no += 1
                            rel = f"media/voice-{voice_no}.{vext or 'wav'}"
                            _emit_media(rel, vblob)
                            refs["voice"] = rel
                    if refs:
                        media_map[mid] = refs

        if fmt == "json":
            content = export_mod.build_json(segments, room_name, room_id, media_map)
        else:
            content = export_mod.build_markdown(segments, room_name, room_id, media_map)
        msg_count = sum(len(s.get("messages") or []) for s in segments)
        return {
            "ok": True, "room_id": room_id, "room_name": room_name,
            "format": fmt, "content": content, "segments": len(segments),
            "messages": msg_count, "media_files": media_files,
            "media_paths": list(written), "include_media": bool(include_media),
            "media_count": len(written) if media_dir is not None else len(media_files),
        }

    async def shell_export_save(
        self, room_id: str, fmt: str = "markdown", target_dir: str = "",
        include_media: bool = True,
    ) -> Dict[str, Any]:
        """把房间导出写到本地**目录**（2026-12-07 改为目录导出）。

        目录结构：``<房间名>_<时间戳>/聊天记录.md|json`` + ``media/image-N.*``
        + ``media/voice-N.*``。文本里用相对路径引用媒体；JSON 里只记相对路径字段。

        ⚠️ **路径硬约束**：只允许写进系统下载目录及其子目录；越界一律拒绝。
        """
        fmt = str(fmt or "markdown").lower()
        if fmt not in ("markdown", "json"):
            return {"ok": False, "error": "保存类型只支持 markdown / json"}
        base = self._system_downloads_dir()  # type: ignore[attr-defined]
        raw = str(target_dir or "").strip()
        dest_dir = base
        if raw:
            try:
                dest_dir = Path(os.path.expandvars(raw)).expanduser().resolve()
            except Exception:
                return {"ok": False, "error": "保存路径无效"}
            try:
                if os.path.commonpath([str(base), str(dest_dir)]) != str(base):
                    return {"ok": False, "error": "只能保存到系统下载目录内"}
            except ValueError:
                return {"ok": False, "error": "只能保存到系统下载目录内"}
        if not dest_dir.is_dir():
            return {"ok": False, "error": "保存路径不是有效目录"}

        room = self._room_by_id(room_id)  # type: ignore[attr-defined]
        room_name = str((room or {}).get("name") or "")
        safe_base = export_mod.safe_filename(room_name, room_id, "")
        folder_name = safe_base.rstrip(".") + "_" + time.strftime("%Y%m%d-%H%M%S")
        out_dir = dest_dir / folder_name
        try:
            out_dir.mkdir(parents=True, exist_ok=False)
        except Exception as exc:
            return {"ok": False, "error": f"创建导出目录失败：{exc}"}
        # 2026-12-24 P0-1：媒体边读边落盘，避免整房间媒体字节同时驻留内存。
        try:
            result = await self._export_with_media(
                room_id, fmt, media_dir=out_dir / "media",
                include_media=bool(include_media),
            )
        except Exception as exc:
            shutil.rmtree(out_dir, ignore_errors=True)
            return {"ok": False, "error": f"写文件失败：{exc}"}
        if not result.get("ok"):
            shutil.rmtree(out_dir, ignore_errors=True)
            return result
        ext = "json" if fmt == "json" else "md"
        doc_name = "聊天记录." + ext
        try:
            (out_dir / doc_name).write_text(
                str(result.get("content") or ""), encoding="utf-8"
            )
        except Exception as exc:
            shutil.rmtree(out_dir, ignore_errors=True)
            return {"ok": False, "error": f"写文件失败：{exc}"}
        return {
            "ok": True,
            "path": str(out_dir),
            "filename": folder_name,
            "document": doc_name,
            "format": fmt,
            "messages": result.get("messages", 0),
            "media_count": result.get("media_count", 0),
            "include_media": bool(include_media),
        }

    async def shell_export_room(
        self, room_id: str, fmt: str = "markdown",
        offset: int = 0, max_chars: int = 0,
    ) -> Dict[str, Any]:
        """导出某个房间的剧情（S12）。

        ⚠️ **含已作废的段**（否则时间线对不上账）；⚠️ **绝不捎带 api_key**（只挑白名单字段）。
        :param fmt: ``markdown`` 或 ``json``
        :param offset: 分页预览起始字符偏移（2026-12-24 P0-1：预览全文按页加载）
        :param max_chars: 单页字符上限（0 = 默认 EXPORT_PREVIEW_MAX_CHARS，且不超过它）
        """
        from . import service as _service_mod

        room = self._room_by_id(room_id)  # type: ignore[attr-defined]
        room_name = str((room or {}).get("name") or "")
        segments: List[Dict[str, Any]] = []
        ledger = self._ledger()  # type: ignore[attr-defined]
        if ledger is not None:
            segments = await self._alread(ledger.list_timeline, room_id, True) or []  # type: ignore[attr-defined]
        fmt = str(fmt or "markdown").lower()
        if fmt == "json":
            content = export_mod.build_json(segments, room_name, room_id)
            filename = export_mod.safe_filename(room_name, room_id, "json")
        else:
            content = export_mod.build_markdown(segments, room_name, room_id)
            filename = export_mod.safe_filename(room_name, room_id, "md")
        total_chars = len(content)
        max_limit = int(getattr(_service_mod, "EXPORT_PREVIEW_MAX_CHARS", 60_000))
        try:
            page = int(max_chars or 0)
        except (TypeError, ValueError):
            page = 0
        if page <= 0:
            page = max_limit
        page = max(1, min(page, max_limit))
        try:
            start = int(offset or 0)
        except (TypeError, ValueError):
            start = 0
        start = max(0, min(start, total_chars))
        chunk = content[start:start + page]
        end = start + len(chunk)
        has_more = end < total_chars
        msg_count = sum(len(s.get("messages") or []) for s in segments)
        return {
            "ok": True,
            "room_id": room_id,
            "room_name": room_name,
            "format": fmt,
            "filename": filename,
            "content": chunk,
            "truncated": has_more,
            "total_chars": total_chars,
            "preview_limit": page,
            "offset": start,
            "next_offset": end,
            "has_more": has_more,
            "segments": len(segments),
            "messages": msg_count,
        }

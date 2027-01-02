# -*- coding: utf-8 -*-
"""麦麦聊天室 · 内容寻址媒体仓库（2026-12-24，P0-3）。

**病根**：账本 DB 里约 96 MB 是图片/语音 base64（``message.emoji_data`` 与
``voice_blob.data_uri``），而文本正文只有几十 KB；数据库读写、备份、VACUUM
都背着这些 bytes。

**方案**：媒体原始字节按 SHA-256 外置到
``<账本目录>/media/<sha256 前 2 位>/<sha256>.<ext>``；DB 只保留
``media_blob`` 元数据表（mime / ext / size）以及引用列
``message.emoji_media_id`` / ``voice_blob.media_id``。
- 同一份字节（无论图片还是语音）只存一份文件（按 sha256 天然去重）；
- 读取时按 mime + 原始字节重建原样的 ``data:<mime>;base64,...``；
- 旧的 base64 列保留但迁移后置空，读取同时兼容旧行；
- 删除/清理后通过 :func:`gc_unreferenced_media` 回收无引用文件，避免孤儿。

本模块只依赖标准库（sqlite3 / base64 / hashlib / pathlib），可离线单测。
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional, Set, Tuple

from .mediaref import MEDIA_CHUNK_CHARS

#: 常见 MIME → 文件扩展名（白名单；未知类型落 bin）。
MIME_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/avif": "avif",
    "image/bmp": "bmp",
    "image/svg+xml": "svg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "audio/aac": "aac",
    "audio/flac": "flac",
}

#: 能现算缩略图的图片 MIME（Pillow 可解码的常规位图）。
THUMB_MIMES = {
    "image/png", "image/jpeg", "image/jpg", "image/gif",
    "image/webp", "image/bmp", "image/avif",
}

#: 2027-01-02 W-04：参考图上传后、造型保存前的暂存引用保护。
#: 存在 meta 表 value（JSON {media_id: 上传时间戳}），GC 期间视为有引用；
#: 超过 PENDING_REF_TTL_SEC 自动失效（与上传暂存 30 分钟同口径）。
PENDING_REF_META_KEY = "ref_pending_json"
PENDING_REF_TTL_SEC = 1800.0
PENDING_REF_MAX = 500


def _valid_media_digest(value: Any) -> str:
    digest = str(value or "").strip().lower()
    if len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
        return digest
    return ""


def _load_pending_refs(conn: Any, now: Optional[float] = None) -> dict:
    """读 meta 里的未过期暂存参考图指纹 → {digest: 上传时间戳}；坏数据当空。"""
    now_t = time.time() if now is None else float(now)
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = ?", (PENDING_REF_META_KEY,)
        ).fetchone()
    except Exception:  # noqa: BLE001 - 老库 / 离线测试可能没有 meta 表
        return {}
    if row is None:
        return {}
    raw = str(row[0] or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict = {}
    for key, value in data.items():
        digest = _valid_media_digest(key)
        if not digest:
            continue
        try:
            ts = float(value)
        except (TypeError, ValueError):
            continue
        if ts > 0 and now_t - ts <= PENDING_REF_TTL_SEC:
            out[digest] = ts
    return out


def _pending_ref_ids(conn: Any) -> Set[str]:
    return set(_load_pending_refs(conn).keys())


def mark_pending_ref(conn: Any, media_id: Any, now: Optional[float] = None) -> None:
    """把刚上传、尚未挂到造型行的参考图登记为暂存引用（写事务内调用）。

    GC 读取 :func:`_referenced_media_ids` 时会把这些指纹视为有引用，避免
    「新建造型还没起名字保存」或「保存前 500ms 防抖窗口」期间被删掉；
    超过 30 分钟自动过期，不长期保留孤儿。
    """
    digest = _valid_media_digest(media_id)
    if not digest:
        return
    now_t = time.time() if now is None else float(now)
    data = _load_pending_refs(conn, now=now_t)
    data[digest] = now_t
    if len(data) > PENDING_REF_MAX:
        data = dict(sorted(data.items(), key=lambda kv: kv[1], reverse=True)[:PENDING_REF_MAX])
    try:
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            (
                PENDING_REF_META_KEY,
                json.dumps(data, ensure_ascii=False, separators=(",", ":")),
            ),
        )
    except Exception:  # noqa: BLE001 - meta 写入失败不影响上传本身
        pass


def normalize_mime(mime: str) -> str:
    """取 MIME 本体（去参数、小写）；空值按二进制流处理。"""
    raw = str(mime or "").split(";", 1)[0].strip().lower()
    return raw or "application/octet-stream"


def ext_for_mime(mime: str, default: str = "bin") -> str:
    return MIME_EXT.get(normalize_mime(mime), default)


def parse_data_uri(data_uri: str) -> Optional[Tuple[str, bytes]]:
    """data URI → ``(mime, raw_bytes)``；不是合法 base64 data URI 返回 None。"""
    raw = str(data_uri or "")
    if not raw.startswith("data:") or "," not in raw:
        return None
    head, _sep, payload = raw.partition(",")
    if ";base64" not in head:
        return None
    mime = normalize_mime(head[5:].split(";", 1)[0])
    clean = "".join(payload.split())
    if not clean:
        return None
    pad = (-len(clean)) % 4
    try:
        blob = base64.b64decode(clean + "=" * pad, validate=True)
    except Exception:  # noqa: BLE001 - 坏数据按不可迁移处理
        return None
    if not blob:
        return None
    return mime, blob


def build_data_uri(mime: str, blob: bytes) -> str:
    """原始字节 → 原样的 base64 data URI。"""
    return "data:%s;base64,%s" % (
        normalize_mime(mime),
        base64.b64encode(blob).decode("ascii"),
    )


def data_uri_chars(mime: str, size: int) -> int:
    """由 mime + 原始字节数推算重建后的 data URI 字符长度。"""
    try:
        n = max(0, int(size))
    except (TypeError, ValueError):
        n = 0
    prefix = len("data:%s;base64," % normalize_mime(mime))
    return prefix + ((n + 2) // 3) * 4


def data_uri_chunk_count(mime: str, size: int) -> int:
    """重建后的 data URI 需要分几片（至少 1）。"""
    return max(1, int(math.ceil(data_uri_chars(mime, size) / MEDIA_CHUNK_CHARS)))


class MediaStore:
    """内容寻址媒体文件仓库（线程安全由调用方/文件系统保证）。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def path_for(self, media_id: str, ext: str = "bin") -> Path:
        mid = str(media_id or "")
        suffix = str(ext or "bin").strip(".") or "bin"
        return self.root / mid[:2] / (mid + "." + suffix)

    def write(self, media_id: str, ext: str, blob: bytes) -> Path:
        """原子写文件（已存在则直接复用，天然去重）。"""
        path = self.path_for(media_id, ext)
        if path.is_file():
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(
            ".%s.%s.%s.tmp" % (path.name, os.getpid(), threading.get_ident())
        )
        try:
            with open(tmp, "wb") as fh:
                fh.write(blob)
                fh.flush()
                # ★ R-01（2027-01-01 体检）：媒体仓库是内容寻址缓存（media_id=sha256），
                #   旧实现在**账本专属单线程**里同步 os.fsync —— E 盘实测 1.4MB 写盘
                #   70~118ms，与 ComfyUI 同时写大图时可放大到 0.7~1.2s，直接拖慢
                #   append_message 并堵住后续所有账本读写。关闭文件句柄 + 原子
                #   os.replace 已保证「读到的要么是完整旧文件要么是完整新文件」，
                #   数据由操作系统页缓存随后刷盘；不再在热路径做逐文件 fsync。
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        return path

    def read(self, media_id: str, ext: str = "bin") -> Optional[bytes]:
        try:
            return self.path_for(media_id, ext).read_bytes()
        except OSError:
            return None

    def delete(self, media_id: str, ext: str = "bin") -> bool:
        path = self.path_for(media_id, ext)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError:
            return False
        # 二级目录空了顺手收掉（不影响别的文件）。
        try:
            path.parent.rmdir()
        except OSError:
            pass
        return True


def store_data_uri(store: MediaStore, data_uri: str) -> Optional[Tuple[str, str, str, int]]:
    """解析并外置一份 data URI，返回 ``(media_id, mime, ext, size)``；非法返回 None。"""
    parsed = parse_data_uri(data_uri)
    if not parsed:
        return None
    mime, blob = parsed
    media_id = hashlib.sha256(blob).hexdigest()
    ext = ext_for_mime(mime)
    try:
        store.write(media_id, ext, blob)
    except OSError:
        return None
    return media_id, mime, ext, len(blob)


def _referenced_media_ids(conn: Any) -> Set[str]:
    refs: Set[str] = set()
    try:
        for row in conn.execute(
            "SELECT DISTINCT emoji_media_id FROM message WHERE emoji_media_id != ''"
        ):
            if str(row[0] or ""):
                refs.add(str(row[0]))
    except Exception:  # noqa: BLE001 - 老库可能还没补列
        pass
    try:
        for row in conn.execute(
            "SELECT DISTINCT media_id FROM voice_blob WHERE media_id != ''"
        ):
            if str(row[0] or ""):
                refs.add(str(row[0]))
    except Exception:  # noqa: BLE001
        pass
    # 2026-12-30（图生图）：三张造型表的参考图引用列（JSON 数组，元素为公账指纹）。
    # 漏掉任何一张表都会导致「清理无引用图片」时误删衣橱 / 角色造型还在用的参考图。
    # 2027-01-02：character_dynamic_appearance.history_json 里的「上一套」快照参考图也要算引用，
    # 否则清理无引用图片会把历史造型的参考图删掉。
    for table in ("character_appearance", "character_dynamic_appearance", "wardrobe_outfit"):
        try:
            for row in conn.execute(
                f"SELECT ref_images FROM {table} WHERE ref_images != ''"
            ):
                raw = str(row[0] or "").strip()
                if not raw:
                    continue
                try:
                    items = json.loads(raw)
                except Exception:  # noqa: BLE001 - 坏数据跳过
                    continue
                if not isinstance(items, list):
                    continue
                for item in items:
                    digest = str(item or "").strip().lower()
                    if len(digest) == 64:
                        refs.add(digest)
        except Exception:  # noqa: BLE001 - 老库可能还没补列
            pass
    try:
        for row in conn.execute(
            "SELECT history_json FROM character_dynamic_appearance"
            " WHERE history_json != ''"
        ):
            try:
                hist = json.loads(str(row[0] or ""))
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(hist, dict) or not isinstance(hist.get("snapshots"), list):
                continue
            for snap in hist["snapshots"]:
                if not isinstance(snap, dict):
                    continue
                for item in (snap.get("ref_images") or []):
                    digest = str(item or "").strip().lower()
                    if len(digest) == 64:
                        refs.add(digest)
    except Exception:  # noqa: BLE001 - 老库可能还没补列
        pass
    # 2027-01-02 W-04：未保存草稿的参考图暂存引用同样受保护（30 分钟过期）
    try:
        refs.update(_pending_ref_ids(conn))
    except Exception:  # noqa: BLE001
        pass
    return refs


def gc_unreferenced_media(
    conn: Any,
    media_root: str | Path,
    min_age_sec: float = 300.0,
) -> dict:
    """回收无引用的 ``media_blob`` 行与媒体文件（防孤儿）。

    ``min_age_sec``：只清理“已经存在/创建超过这个秒数”的文件与行，避免误删
    另一进程刚写入文件、还没提交 DB 引用窗口期内的数据。返回统计 dict。
    """
    root = Path(media_root)
    now = time.time()
    cutoff = now - max(0.0, float(min_age_sec or 0.0))
    staff: dict = {"blobs": 0, "files": 0, "bytes": 0}
    if not root.is_dir() and not _table_exists(conn, "media_blob"):
        return staff
    refs = _referenced_media_ids(conn)
    # 1) 无引用的 media_blob 行（按 created_at 年龄保护）
    blob_rows = []
    if _table_exists(conn, "media_blob"):
        try:
            blob_rows = list(conn.execute(
                "SELECT media_id, ext, created_at FROM media_blob"
            ))
        except Exception:  # noqa: BLE001
            blob_rows = []
    dead: list = []
    for row in blob_rows:
        mid = str(row[0] or "")
        if not mid or mid in refs:
            continue
        try:
            created = float(row[2] or 0)
        except (TypeError, ValueError):
            created = 0.0
        if created and created > cutoff:
            continue
        dead.append((mid, str(row[1] or "bin")))
    store = MediaStore(root)
    for mid, ext in dead:
        try:
            conn.execute("DELETE FROM media_blob WHERE media_id = ?", (mid,))
        except Exception:  # noqa: BLE001
            continue
        staff["blobs"] += 1
        try:
            if store.delete(mid, ext):
                staff["files"] += 1
        except Exception:  # noqa: BLE001
            pass
    # 2) 扫描目录，清理无引用且足够旧的文件（含写了一半没入库的 .tmp）
    if root.is_dir():
        try:
            existing_meta = {
                str(row[0]) for row in conn.execute("SELECT media_id FROM media_blob")
            } if _table_exists(conn, "media_blob") else set()
        except Exception:  # noqa: BLE001
            existing_meta = set()
        for path in list(root.rglob("*")):
            if not path.is_file():
                continue
            name = path.name
            if name.endswith(".tmp"):
                media_id = ""
            else:
                media_id = name.split(".", 1)[0]
            if media_id and (media_id in refs or media_id in existing_meta):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_mtime > cutoff:
                continue
            try:
                size = int(stat.st_size or 0)
                path.unlink()
                staff["files"] += 1
                staff["bytes"] += size
            except OSError:
                pass
        # 收掉空目录
        try:
            for sub in root.iterdir():
                if sub.is_dir():
                    try:
                        sub.rmdir()
                    except OSError:
                        pass
        except OSError:
            pass
    return staff


def collect_gc_candidates(
    conn: Any,
    media_root: str | Path,
    min_age_sec: float = 300.0,
) -> dict:
    """只读预扫：列出可回收的 ``media_blob`` 行候选与磁盘文件候选（不写任何数据）。

    2026-12-26（阶段二补漏 #5）：口径与 :func:`gc_unreferenced_media` 一致 ——
    只收「无引用且足够旧」的。返回 ``{"blobs": [(media_id, ext), ...],
    "files": [(路径, 字节数), ...]}``；真正的删除由 :func:`apply_gc_blobs`
    （写事务内重检后删行）与调用方（提交后删文件）完成。
    """
    root = Path(media_root)
    now = time.time()
    cutoff = now - max(0.0, float(min_age_sec or 0.0))
    plan: dict = {"blobs": [], "files": []}
    if not root.is_dir() and not _table_exists(conn, "media_blob"):
        return plan
    refs = _referenced_media_ids(conn)
    # 1) 无引用的 media_blob 行候选（按 created_at 年龄保护）
    existing_meta: Set[str] = set()
    if _table_exists(conn, "media_blob"):
        try:
            blob_rows = list(conn.execute(
                "SELECT media_id, ext, created_at FROM media_blob"
            ))
        except Exception:  # noqa: BLE001
            blob_rows = []
        for row in blob_rows:
            mid = str(row[0] or "")
            if not mid:
                continue
            existing_meta.add(mid)
            if mid in refs:
                continue
            try:
                created = float(row[2] or 0)
            except (TypeError, ValueError):
                created = 0.0
            if created and created > cutoff:
                continue
            plan["blobs"].append((mid, str(row[1] or "bin")))
    # 2) 目录里的候选文件（无引用、不在 media_blob 里、足够旧）
    if root.is_dir():
        for path in list(root.rglob("*")):
            if not path.is_file():
                continue
            name = path.name
            if name.endswith(".tmp"):
                media_id = ""
            else:
                media_id = name.split(".", 1)[0]
            if media_id and (media_id in refs or media_id in existing_meta):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_mtime > cutoff:
                continue
            plan["files"].append((str(path), int(stat.st_size or 0)))
    return plan


def apply_gc_blobs(
    conn: Any,
    blob_candidates: Iterable[Tuple[str, str]],
    min_age_sec: float = 300.0,
) -> list:
    """写事务内按**最新**引用重检候选行并删除；返回实际删掉的 ``[(media_id, ext), ...]``。"""
    refs = _referenced_media_ids(conn)
    cutoff = time.time() - max(0.0, float(min_age_sec or 0.0))
    dead: list = []
    for mid, ext in list(blob_candidates or []):
        mid = str(mid or "")
        if not mid or mid in refs:
            continue
        try:
            row = conn.execute(
                "SELECT created_at FROM media_blob WHERE media_id = ?", (mid,)
            ).fetchone()
        except Exception:  # noqa: BLE001
            continue
        if not row:
            continue
        try:
            created = float(row[0] or 0)
        except (TypeError, ValueError):
            created = 0.0
        if created and created > cutoff:
            continue
        try:
            conn.execute("DELETE FROM media_blob WHERE media_id = ?", (mid,))
        except Exception:  # noqa: BLE001
            continue
        dead.append((mid, str(ext or "bin")))
    return dead


def _table_exists(conn: Any, name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    except Exception:  # noqa: BLE001
        return False
    return bool(row)


def orphan_voice_ids(conn: Any, older_than: str = "") -> list:
    """返回没有任何 message 引用的 voice_blob.voice_id 列表（可带时间上界）。"""
    if not _table_exists(conn, "voice_blob"):
        return []
    sql = (
        "SELECT voice_id FROM voice_blob"
        " WHERE voice_id NOT IN"
        " (SELECT voice_id FROM message WHERE voice_id != '')"
    )
    args: list = []
    if older_than:
        sql += " AND (created_at = '' OR created_at <= ?)"
        args.append(str(older_than))
    try:
        return [str(row[0] or "") for row in conn.execute(sql, args) if str(row[0] or "")]
    except Exception:  # noqa: BLE001
        return []

# -*- coding: utf-8 -*-
"""麦麦聊天室 · 错误扫描（把宿主的硬错误变成用户看得见的提示）。

**为什么需要这个**：宿主在 LLM 调用失败时（429 限流、超时、上游 5xx……）
会把完整快照写进**它自己实例**的
``<实例根>/logs/maisaka_prompt/llm_error/<会话目录>/<时间戳>_<请求id>.json``，
但**界面上什么都不显示** —— 聊天室的 Bot 就是"沉默"。

实测（2026-11-25）：两个 Bot 差 1 秒同时递话 ⇒ 上游返回
``429 - Request was rejected due to rate limiting. Details: RPM limit reached.``
⇒ 一个 Bot 重试后成功、另一个重试次数用尽 ⇒ **它一句都没说**，
而聊天室里只有一片安静。

⇒ **本模块**把这件事捡起来：扫快照 → 认出错 → 写进共享账本 → 中控推给前端。

**分工（跟「各 Bot 自报接入状态」同构）**：
- **每个 Bot 的插件实例只扫自己实例的日志目录**（一号在 ``<ws>/logs/``，
  二号在 ``<ws>/bots/<id>/logs/``）—— 各扫各的，**不越界读别人的**；
- 扫到的错误写进**共享账本** ⇒ 中控（一号）汇总时**二号的错也看得见**；
- 中控把未确认的错误推给前端 ⇒ 用户在标题行的提示栏看到红字。

**判定依据**（从快照里取，不猜）：
- ``generation_attempts[-1].error.type`` = ``RateLimitError`` ⇒ 限流
- ``...error.status_code`` = 429 ⇒ 限流
- ``...error.message`` 含 ``RPM limit`` / ``rate limiting`` ⇒ 限流
- 其余非空错误 ⇒ 上游错误

**纯逻辑模块**：不依赖宿主，只吃文件系统 ⇒ 可离线单测。
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 宿主把失败快照写在哪儿（相对实例根）
LLM_ERROR_SUBDIR = ("logs", "maisaka_prompt", "llm_error")

#: 快照文件的扩展名（``.events.jsonl`` 是事件流，不是摘要）
SNAPSHOT_SUFFIX = ".json"

#: 限流的判定关键词
_RATE_MARKERS = ("rpm limit", "rate limit", "too many requests", "请求过于频繁")

#: 超时的判定关键词（宿主 hard_timeout 消息形如「任务 'maisaka.replyer' 模型 'x' 触发硬超时 120s」）
_TIMEOUT_MARKERS = ("硬超时", "timed out", "timeout", "超时")


def instance_root_from_data_dir(data_dir: Path) -> Path:
    """从插件的 ``data_dir`` 反推**实例根**。

    插件的 data_dir = ``<实例根>/data/plugins/<plugin_id>`` ⇒ 上溯三级。
    ⚠️ 这依赖宿主的目录布局（``ctx.paths.data_dir`` 的约定），
    推导不出就返回 None（调用方据此跳过扫描，**不猜路径**）。
    """
    try:
        resolved = Path(data_dir).resolve()
    except OSError:
        return None
    # <root>/data/plugins/<id>  ⇒  <root> = parents[2]
    parents = resolved.parents
    if len(parents) < 3:
        return None
    root = parents[2]
    # 自检：root 下应该有 data/ 和 logs/（logs 可以还没有）
    if not (root / "data").is_dir():
        return None
    return root


def llm_error_dir(root: Path) -> Path:
    """实例根 → 宿主 LLM 错误快照目录。"""
    return Path(root).joinpath(*LLM_ERROR_SUBDIR)


#: 插件只治理自己的错误诊断子目录，不触碰普通日志、预览或图片缓存。
ERROR_SNAPSHOT_MAX_COUNT = 128
ERROR_SNAPSHOT_RETENTION_SECONDS = 30 * 24 * 60 * 60
ERROR_EVENT_MAX_BYTES = 1024 * 1024
ERROR_AUDIO_MAX_FILES = 128
ERROR_AUDIO_MAX_BYTES = 64 * 1024 * 1024
ERROR_DIAGNOSTIC_MAX_BYTES = 256 * 1024 * 1024
DIAGNOSTIC_CLEANUP_INTERVAL_SECONDS = 60.0
ERROR_TEMP_FILE_RETENTION_SECONDS = 24 * 60 * 60
_AUDIO_FILE_RE = re.compile(r"[0-9a-f]{64}\.[A-Za-z0-9]+\Z")
_TEMP_SNAPSHOT_RE = re.compile(r"\.\d{8}_\d{6}_\d+_.+\.json\.tmp\Z")
_AUDIO_REF_RE = re.compile(rb"data[/\\\\]{1,2}prompt_audio[/\\\\]{1,2}([0-9a-f]{64}\.[A-Za-z0-9]+)")


def _is_within(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except (OSError, ValueError):
        return False


def _safe_error_base(root: Path) -> Optional[Path]:
    """只接受实例根下的专用 llm_error 目录；拒绝符号链接越界。"""
    try:
        instance_root = Path(root).resolve()
        base = llm_error_dir(instance_root)
        current = instance_root
        for part in LLM_ERROR_SUBDIR:
            current = current / part
            if current.is_symlink():
                return None
        resolved = base.resolve()
        if resolved != base.absolute():
            return None
        resolved.relative_to(instance_root)
        return resolved if resolved.is_dir() else None
    except (OSError, ValueError):
        return None


def _safe_audio_dir(root: Path) -> Optional[Path]:
    """只管理宿主专用的 data/prompt_audio 平铺哈希缓存目录。"""
    try:
        instance_root = Path(root).resolve()
        data_dir = instance_root / "data"
        audio_dir = data_dir / "prompt_audio"
        if data_dir.is_symlink() or audio_dir.is_symlink() or not audio_dir.is_dir():
            return None
        resolved = audio_dir.resolve()
        if resolved != audio_dir.absolute():
            return None
        resolved.relative_to(instance_root / "data")
        return resolved
    except (OSError, ValueError):
        return None


def _unlink_owned(path: Path, owner_dir: Path) -> bool:
    """删除专用目录内的普通文件；不跟随符号链接，不越过所属目录。"""
    try:
        if path.is_symlink() or not path.is_file() or not _is_within(path, owner_dir):
            return False
        path.unlink()
        return True
    except OSError:
        return False


def _event_path(snapshot_path: Path) -> Path:
    return snapshot_path.with_suffix(".events.jsonl")


def _snapshot_path_from_event(event_path: Path) -> Path:
    suffix = ".events.jsonl"
    return event_path.with_name(event_path.name[:-len(suffix)] + ".json")


def _audio_names_in_file(
    path: Path,
    *,
    audio_dir: Path,
    reference_cache: Optional[Dict[str, tuple[int, int, frozenset[str]]]],
) -> Optional[frozenset[str]]:
    """分块检查音频引用并按文件签名缓存，避免反复载入大快照。"""
    try:
        stat = path.stat()
        key = str(path.resolve())
        signature = (stat.st_mtime_ns, stat.st_size)
        if reference_cache is not None:
            cached = reference_cache.get(key)
            if cached and cached[:2] == signature:
                return cached[2]
        names: set[str] = set()
        carry = b""
        with path.open("rb") as stream:
            while True:
                chunk = stream.read(64 * 1024)
                if not chunk:
                    break
                data = carry + chunk
                for match in _AUDIO_REF_RE.finditer(data):
                    try:
                        name = match.group(1).decode("ascii")
                    except UnicodeDecodeError:
                        continue
                    candidate = audio_dir / name
                    if _AUDIO_FILE_RE.fullmatch(name) and candidate.is_file() and not candidate.is_symlink():
                        names.add(name)
                carry = data[-128:]
        if reference_cache is not None:
            reference_cache[key] = (*signature, frozenset(names))
        return frozenset(names)
    except OSError:
        return None


def _remove_empty_error_dirs(base: Path) -> None:
    """清理本次淘汰后留下的空会话目录，不删除 llm_error 根目录。"""
    for current, directories, _files in os.walk(base, topdown=False, followlinks=False):
        path = Path(current)
        if path == base or path.is_symlink() or not _is_within(path, base):
            continue
        try:
            path.rmdir()
        except OSError:
            pass


def prune_diagnostic_cache(
    root: Path,
    *,
    now: Optional[float] = None,
    reference_cache: Optional[Dict[str, tuple[int, int, frozenset[str]]]] = None,
) -> Dict[str, int]:
    """有界回收插件所消费的错误快照及其专用音频引用。

    只触碰 ``logs/maisaka_prompt/llm_error`` 与 ``data/prompt_audio``：
    最多 128 份快照、30 天、单事件文件 1 MiB、音频 128 个/64 MiB，
    诊断文件与被引用音频合计不超过 256 MiB。超限时优先淘汰最旧快照。
    """
    stats = {
        "snapshots_deleted": 0,
        "events_deleted": 0,
        "audio_deleted": 0,
        "temp_files_deleted": 0,
        "bytes_deleted": 0,
        "snapshots_remaining": 0,
        "events_remaining": 0,
        "oversized_events_remaining": 0,
        "audio_files_remaining": 0,
        "audio_bytes_remaining": 0,
        "audio_inventory_ok": 1,
        "reference_scan_ok": 1,
        "file_inventory_ok": 1,
        "bytes_remaining": 0,
    }
    base = _safe_error_base(Path(root))
    if base is None:
        return stats
    audio_dir = _safe_audio_dir(Path(root))
    current_time = time.time() if now is None else float(now)
    cutoff = current_time - ERROR_SNAPSHOT_RETENTION_SECONDS
    try:
        temp_files = [
            path for path in base.rglob(".*.json.tmp")
            if _TEMP_SNAPSHOT_RE.fullmatch(path.name)
            and path.is_file() and not path.is_symlink() and _is_within(path, base)
        ]
    except OSError:
        temp_files = []
        stats["file_inventory_ok"] = 0
    for temp_path in temp_files:
        try:
            temp_stat = temp_path.stat()
        except OSError:
            continue
        if current_time - temp_stat.st_mtime >= ERROR_TEMP_FILE_RETENTION_SECONDS:
            if _unlink_owned(temp_path, base):
                stats["temp_files_deleted"] += 1
                stats["bytes_deleted"] += temp_stat.st_size

    try:
        snapshots = [
            path for path in base.rglob("*.json")
            if path.is_file() and not path.is_symlink() and _is_within(path, base)
        ]
    except OSError:
        stats["file_inventory_ok"] = 0
        return stats
    snapshots.sort(key=lambda path: (snapshot_time(path), str(path)))
    keep_from = max(0, len(snapshots) - ERROR_SNAPSHOT_MAX_COUNT)
    keep = [path for index, path in enumerate(snapshots) if index >= keep_from and snapshot_time(path) >= cutoff]
    keep_set = set(keep)

    def delete_snapshot_group(snapshot: Path) -> bool:
        event = _event_path(snapshot)
        event_existed = event.is_file() and not event.is_symlink()
        try:
            event_size = event.stat().st_size if event_existed else 0
        except OSError:
            event_size = 0
        if event_existed and not _unlink_owned(event, base) and event.exists():
            return False
        if event_existed and not event.exists():
            stats["events_deleted"] += 1
            stats["bytes_deleted"] += event_size
        snapshot_existed = snapshot.is_file() and not snapshot.is_symlink()
        try:
            snapshot_size = snapshot.stat().st_size if snapshot_existed else 0
        except OSError:
            snapshot_size = 0
        if snapshot_existed and not _unlink_owned(snapshot, base) and snapshot.exists():
            return False
        if snapshot_existed and not snapshot.exists():
            stats["snapshots_deleted"] += 1
            stats["bytes_deleted"] += snapshot_size
        if reference_cache is not None:
            reference_cache.pop(str(snapshot.resolve()), None)
            reference_cache.pop(str(event.resolve()), None)
        return True

    for snapshot in snapshots:
        if snapshot in keep_set:
            continue
        if not delete_snapshot_group(snapshot):
            keep.append(snapshot)
            keep_set.add(snapshot)
    keep.sort(key=lambda path: (snapshot_time(path), str(path)))

    # 事件流只随匹配快照保留，且每个文件自身有明确的字节上限。
    try:
        event_files = [
            path for path in base.rglob("*.events.jsonl")
            if path.is_file() and not path.is_symlink() and _is_within(path, base)
        ]
    except OSError:
        event_files = []
        stats["file_inventory_ok"] = 0
    active_snapshots = {path for path in keep if path.is_file()}
    for event in event_files:
        paired_snapshot = _snapshot_path_from_event(event)
        try:
            event_size = event.stat().st_size
        except OSError:
            continue
        if paired_snapshot not in active_snapshots or event_size > ERROR_EVENT_MAX_BYTES:
            if _unlink_owned(event, base):
                stats["events_deleted"] += 1
                stats["bytes_deleted"] += event_size
                if reference_cache is not None:
                    reference_cache.pop(str(event.resolve()), None)

    # 只统计内容哈希命名的专用音频文件；其它文件不触碰。
    managed_audio: Dict[str, Path] = {}
    audio_sizes: Dict[str, int] = {}
    audio_inventory_ok = True
    if audio_dir is not None:
        try:
            for path in audio_dir.iterdir():
                if path.is_file() and not path.is_symlink() and _AUDIO_FILE_RE.fullmatch(path.name):
                    managed_audio[path.name] = path
                    audio_sizes[path.name] = path.stat().st_size
        except OSError:
            audio_inventory_ok = False
            managed_audio.clear()
            audio_sizes.clear()

    # 建立每份快照的音频引用集；读取失败时本轮不回收任何音频，优先避免破坏仍需的引用。
    refs_by_snapshot: Dict[Path, frozenset[str]] = {}
    orphan_event_refs: set[str] = set()
    reference_scan_ok = audio_dir is None or audio_inventory_ok
    if audio_dir is not None:
        for snapshot in keep:
            refs: set[str] = set()
            for source in (snapshot, _event_path(snapshot)):
                if not source.is_file() or source.is_symlink():
                    continue
                names = _audio_names_in_file(
                    source, audio_dir=audio_dir, reference_cache=reference_cache
                )
                if names is None:
                    reference_scan_ok = False
                    break
                refs.update(names)
            refs_by_snapshot[snapshot] = frozenset(refs)
        for event in event_files:
            if not event.is_file() or event.is_symlink():
                continue
            if _snapshot_path_from_event(event) in refs_by_snapshot:
                continue
            names = _audio_names_in_file(
                event, audio_dir=audio_dir, reference_cache=reference_cache
            )
            if names is None:
                reference_scan_ok = False
                break
            orphan_event_refs.update(names)

    def snapshot_audio_names() -> set[str]:
        return set().union(*refs_by_snapshot.values()) if refs_by_snapshot else set()

    def active_audio_names() -> set[str]:
        names = snapshot_audio_names()
        names.update(orphan_event_refs)
        return names

    if audio_dir is not None and reference_scan_ok:
        referenced = active_audio_names()
        for name, path in list(managed_audio.items()):
            if name not in referenced and _unlink_owned(path, audio_dir):
                stats["audio_deleted"] += 1
                stats["bytes_deleted"] += audio_sizes.get(name, 0)
                managed_audio.pop(name, None)
                audio_sizes.pop(name, None)

    def record_total(*, include_orphan_events: bool = True) -> int:
        total = 0
        for snapshot in keep:
            if snapshot.is_file() and not snapshot.is_symlink():
                try:
                    total += snapshot.stat().st_size
                except OSError:
                    pass
        for event in event_files:
            if (not include_orphan_events
                    and _snapshot_path_from_event(event) not in keep):
                continue
            if event.is_file() and not event.is_symlink():
                try:
                    total += event.stat().st_size
                except OSError:
                    pass
        return total

    def temp_total() -> int:
        total = 0
        for temp_path in temp_files:
            if temp_path.is_file() and not temp_path.is_symlink():
                try:
                    total += temp_path.stat().st_size
                except OSError:
                    pass
        return total

    def current_total() -> int:
        total = record_total() + temp_total()
        if audio_dir is not None:
            total += sum(audio_sizes.values())
        return total

    def evictable_total() -> int:
        total = record_total(include_orphan_events=False)
        if audio_dir is not None and reference_scan_ok:
            total += sum(audio_sizes.get(name, 0) for name in snapshot_audio_names())
        return total

    def audio_over_limit() -> bool:
        if audio_dir is None or not reference_scan_ok:
            return False
        active = snapshot_audio_names()
        return (
            len(active) > ERROR_AUDIO_MAX_FILES
            or sum(audio_sizes.get(name, 0) for name in active) > ERROR_AUDIO_MAX_BYTES
        )

    # 总容量或音频配额超限时按时间从旧到新淘汰完整快照组。
    # 未引用但删除失败的文件计入实际占用，不会因此误删其它仍可用的快照。
    for snapshot in list(keep):
        remaining_count = sum(1 for path in keep if path.is_file())
        if (remaining_count <= ERROR_SNAPSHOT_MAX_COUNT
                and evictable_total() <= ERROR_DIAGNOSTIC_MAX_BYTES
                and not audio_over_limit()):
            break
        if not delete_snapshot_group(snapshot):
            continue
        keep.remove(snapshot)
        refs_by_snapshot.pop(snapshot, None)
        if audio_dir is not None and reference_scan_ok:
            active = active_audio_names()
            for name, path in list(managed_audio.items()):
                if name not in active and _unlink_owned(path, audio_dir):
                    stats["audio_deleted"] += 1
                    stats["bytes_deleted"] += audio_sizes.get(name, 0)
                    managed_audio.pop(name, None)
                    audio_sizes.pop(name, None)

    _remove_empty_error_dirs(base)
    if reference_cache is not None:
        live_cache_keys: set[str] = set()
        for snapshot in keep:
            for source in (snapshot, _event_path(snapshot)):
                if source.is_file() and not source.is_symlink():
                    try:
                        live_cache_keys.add(str(source.resolve()))
                    except OSError:
                        pass
        for key in list(reference_cache):
            if key not in live_cache_keys:
                reference_cache.pop(key, None)
        if len(reference_cache) > 2 * ERROR_SNAPSHOT_MAX_COUNT:
            reference_cache.clear()
    stats["snapshots_remaining"] = sum(1 for path in keep if path.is_file())
    stats["events_remaining"] = sum(1 for path in event_files if path.is_file())
    oversized_events = 0
    for event in event_files:
        if event.is_file() and not event.is_symlink():
            try:
                oversized_events += int(event.stat().st_size > ERROR_EVENT_MAX_BYTES)
            except OSError:
                pass
    stats["oversized_events_remaining"] = oversized_events
    stats["audio_files_remaining"] = len(managed_audio)
    stats["audio_bytes_remaining"] = sum(audio_sizes.values())
    stats["audio_inventory_ok"] = int(audio_inventory_ok)
    stats["reference_scan_ok"] = int(reference_scan_ok)
    stats["bytes_remaining"] = current_total()
    return stats


def _prune_with_host_storage_lock(
    root: Path,
    reference_cache: Dict[str, tuple[int, int, frozenset[str]]],
) -> Dict[str, int]:
    """复用宿主现有诊断文件写入锁，避免与快照/事件追加并发回收。"""
    try:
        from src.maisaka.display.prompt_preview_logger import PromptPreviewLogger

        lock_factory = getattr(PromptPreviewLogger, "_timed_storage_lock", None)
    except Exception:
        lock_factory = None
    if not callable(lock_factory):
        _log.debug("[聊天室] 宿主未提供 Prompt 存储锁，按插件受限规则执行清理")
        result = dict(prune_diagnostic_cache(root, reference_cache=reference_cache))
        result["lock_used"] = 0
        return result
    with lock_factory("maiknock.diagnostic_cache_cleanup", quiet=True):
        result = dict(prune_diagnostic_cache(root, reference_cache=reference_cache))
        result["lock_used"] = 1
        return result


def _classify(error: Dict[str, Any]) -> str:
    """错误 → 类别。"""
    etype = str(error.get("type") or "").lower()
    code = int(error.get("status_code") or 0)
    message = str(error.get("message") or "").lower()
    if etype == "ratelimiterror" or code == 429:
        return "rate_limit"
    if any(marker in message for marker in _RATE_MARKERS):
        return "rate_limit"
    if "timeout" in etype or "timedout" in etype or any(
        marker in message for marker in _TIMEOUT_MARKERS
    ):
        return "timeout"
    if code >= 500:
        return "upstream_error"
    if code:
        return "upstream_error"
    return "error"


def parse_snapshot(path: Path) -> Optional[Dict[str, Any]]:
    """读一份失败快照，抽出我们要的字段。读不出来返回 None（跳过，不报错）。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError:
        # 访问错误可能是暂时性的；让调用方保留扫描水位并在下一轮重试。
        raise
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    attempts = data.get("generation_attempts")
    if not isinstance(attempts, list) or not attempts:
        return None
    last = attempts[-1] if isinstance(attempts[-1], dict) else {}
    error = last.get("error") if isinstance(last.get("error"), dict) else {}
    if not error:
        return None
    message = str(error.get("message") or "").strip()
    if not message:
        return None
    return {
        "report_id": path.name,
        "kind": _classify(error),
        "status_code": int(error.get("status_code") or 0),
        "error_type": str(error.get("type") or ""),
        "provider": str(metadata.get("provider_name") or last.get("provider") or ""),
        "model": str(metadata.get("model_name") or last.get("model") or ""),
        "task": str(metadata.get("task_name") or ""),
        "session_id": str(metadata.get("session_id") or ""),
        "created_at": str(metadata.get("created_at") or ""),
        "message": message,
    }


def snapshot_time(path: Path) -> float:
    """快照的**真实发生时刻**（epoch 秒）。

    ⚠️ 优先用**文件名里的时间戳**，不用 mtime。
    宿主的命名是 ``{发生时刻:%Y%m%d_%H%M%S_%f}_{请求id}.json``
    （``request_snapshot.py:691``）⇒ 文件名里的时刻才是"这个错误什么时候发生的"。
    而 **mtime 会被复制保留**（``shutil.copy2``）⇒ 用 mtime 判新旧会把
    「新放进来的快照」当成旧的漏掉（实测踩过）。
    文件名不合规时回退 mtime。
    """
    parts = path.name.split("_")
    if len(parts) >= 2 and len(parts[0]) == 8 and len(parts[1]) >= 6:
        try:
            return float(time.mktime(time.strptime(parts[0] + "_" + parts[1][:6], "%Y%m%d_%H%M%S")))
        except (ValueError, OverflowError, OSError):
            pass
    try:
        return float(path.stat().st_mtime)
    except OSError:
        return 0.0


def scan_error_dir(
    root: Path,
    *,
    session_ids: Optional[Iterable[str]] = None,
    since_ts: float = 0.0,
) -> List[Dict[str, Any]]:
    """扫一个实例的 llm_error 目录，返回**新出现**的错误摘要。

    - ``session_ids``：只收这些会话的错（**虚拟群**的 session id）；
      传 None = 全收。
    - ``since_ts``：只收这个时间点之后**新增**的文件（增量扫描）。
    """
    requested_base = llm_error_dir(Path(root))
    base = _safe_error_base(Path(root))
    if base is None:
        if not requested_base.exists() and not requested_base.is_symlink():
            return []
        raise OSError("错误快照目录不可安全访问，保留本轮扫描水位")
    wanted = {str(item) for item in session_ids} if session_ids is not None else None
    found: List[Dict[str, Any]] = []
    try:
        candidates = sorted(
            path for path in base.rglob(f"*{SNAPSHOT_SUFFIX}")
            if path.is_file() and not path.is_symlink() and _is_within(path, base)
        )
    except OSError:
        raise
    for path in candidates:
        try:
            if path.name.endswith(".events.jsonl"):
                continue
            if since_ts and snapshot_time(path) <= since_ts:
                continue
        except OSError:
            continue
        item = parse_snapshot(path)
        if item is None:
            continue
        if wanted is not None and item["session_id"] not in wanted:
            continue
        found.append(item)
    return found


def describe_report(report: Dict[str, Any], bot_name: str = "") -> str:
    """把一条错误摘要写成**给用户看的白话**。

    ⚠️ 用户要的是「别让用户觉得插件在默默出错」⇒ 措辞要说清
    **谁**出的问题、**为什么**、**怎么办**。
    """
    who = bot_name or str(report.get("bot_name") or "") or "某个 Bot"
    kind = str(report.get("kind") or "")
    provider = str(report.get("provider") or "")
    model = str(report.get("model") or "")
    detail = str(report.get("message") or "")
    has_chat_session = bool(str(report.get("session_id") or "").strip())
    background_target = "后台 Embedding 调用" if "embedding" in " ".join(
        (provider, model, str(report.get("task") or ""))
    ).lower() else "后台调用"
    report_time = str(report.get("last_seen") or report.get("created_at") or "").strip().replace("T", " ")[:19] or "时间未知"
    occurrences = max(1, int(report.get("occurrence_count") or 1))
    recurrence = f"近 15 分钟累计 {occurrences} 次；最近发生：{report_time}"
    if kind == "overflow":
        return (
            f"{who} 故障摘要已达到容量上限；较旧的低频摘要已合并。"
            f"累计事件 {int(report.get('occurrence_count') or 0)} 次。"
        )
    if kind == "rate_limit":
        tip = (
            "上游触发了速率限流（同一账号下的多个 Bot 共用一份配额，"
            "换 API Key 不管用 —— 要让它们用不同的模型或不同的服务商）"
        )
        head = (
            f"{who} 回复失败：被上游限流了（429）"
            if has_chat_session else
            f"{who} {background_target}遇到上游限流（429）"
            f"（{recurrence}；不代表聊天室回复失败）"
        )
    elif kind == "timeout":
        tip = "模型响应超时；可调大 basic.llm_timeout_seconds 或换更快的模型"
        head = (
            f"{who} 回复失败：模型响应超时"
            if has_chat_session else
            f"{who} {background_target}超时"
            f"（{recurrence}；不代表聊天室回复失败）"
        )
    else:
        tip = "上游调用失败"
        head = (
            f"{who} 回复失败：上游调用出错"
            if has_chat_session else
            f"{who} {background_target}出错"
            f"（{recurrence}；不代表聊天室回复失败）"
        )
    parts = [head]
    if has_chat_session:
        parts.append(f"（{recurrence}）")
    if provider or model:
        parts.append(f"（走的是 {provider or '未知服务商'} 的 {model or '未知模型'}）")
    if tip:
        parts.append("→ " + tip)
    if detail:
        parts.append(f"原始报错：{detail[:120]}")
    return " ".join(parts)


def describe_reply_failure_bubble(report: Dict[str, Any]) -> str:
    """把一条聊天会话失败写成**聊天气泡**，与媒体失败同一口径。

    ★ 2026-12-24：宿主 planner / reply 超时、429、上游出错等文本回复失败，
    从顶部通知栏迁到聊天流气泡，用户不必盯标题红字才知道「这轮没回」。
    格式统一为「⚠️ 文字回复这次没出来：{原因}。{操作提示}」，
    由前端 isMediaFailureMessage 与后端 memory_write.is_system_notice 共同识别
    （不写进人物画像、也不让页面一直卡在「等待中」）。
    """
    kind = str(report.get("kind") or "")
    raw = str(report.get("message") or "")
    if kind == "timeout":
        match = re.search(r"(\d+(?:\.\d+)?)\s*s", raw, re.I)
        why = f"模型响应超时（{match.group(1)}s）" if match else "模型响应超时"
        hint = "可调大 basic.llm_timeout_seconds 或换更快的模型，稍后再发一句就能重试。"
    elif kind == "rate_limit":
        why = "被上游限流（429）"
        hint = "同一账号下多个 Bot 共用配额，稍后再发一句就能重试。"
    elif kind == "upstream_error":
        why = "上游调用出错"
        hint = "稍后再发一句就能重试。"
    else:
        why = "上游调用失败"
        hint = "稍后再发一句就能重试。"
    return f"⚠️ 文字回复这次没出来：{why.rstrip('。！!；;')}。{hint}"


class ErrorWatcher:
    """错误扫描器（每个 Bot 的插件实例各持有一个，只扫自己那份日志）。"""

    def __init__(
        self,
        data_dir: Optional[Path],
        bot_id: str = "",
        bot_name: str = "",
        *,
        interval: float = 5.0,
    ) -> None:
        self._data_dir = Path(data_dir) if data_dir else None
        self._bot_id = str(bot_id or "")
        self._bot_name = str(bot_name or "")
        self._interval = float(interval)
        self._root = instance_root_from_data_dir(self._data_dir) if self._data_dir else None
        # 文件名时间戳精度到秒；向前重叠 1 秒避免刚启动时漏掉同秒快照。
        self._last_ts = time.time() - 1.0
        self._reported = 0
        self._last_diagnostic_cleanup = 0.0
        self._diagnostic_reference_cache: Dict[str, tuple[int, int, frozenset[str]]] = {}
        self._pending_reports: Dict[str, Dict[str, Any]] = {}
        self._processed_report_ids: Dict[str, None] = {}
        self._last_report_write_warning = 0.0

    @property
    def root(self) -> Optional[Path]:
        """推导出的实例根（推不出就是 None ⇒ 不扫）。"""
        return self._root

    def _remember_processed_report(self, report_id: str) -> None:
        """在重叠扫描窗口内抑制同一快照重复计数；缓存有固定硬上限。"""
        if not report_id:
            return
        self._processed_report_ids.pop(report_id, None)
        self._processed_report_ids[report_id] = None
        max_ids = 2 * ERROR_SNAPSHOT_MAX_COUNT
        while len(self._processed_report_ids) > max_ids:
            self._processed_report_ids.pop(next(iter(self._processed_report_ids)), None)

    def poll(
        self, ledger: Any, session_ids: Optional[Iterable[str]] = None
    ) -> List[Dict[str, Any]]:
        """清理有界诊断缓存，再扫一次并登记新错误。"""
        if self._root is None:
            return []
        now = time.monotonic()
        if now - self._last_diagnostic_cleanup >= DIAGNOSTIC_CLEANUP_INTERVAL_SECONDS:
            try:
                cleanup = _prune_with_host_storage_lock(
                    self._root, self._diagnostic_reference_cache
                )
                if not cleanup.get("lock_used"):
                    _log.warning(
                        "[聊天室] 诊断缓存清理未拿到宿主存储锁（lock_used=false），按受限规则执行；引用中的文件一律不删"
                    )
                if (cleanup["snapshots_deleted"] or cleanup["events_deleted"]
                        or cleanup["audio_deleted"] or cleanup["temp_files_deleted"]):
                    _log.info(
                        "[聊天室] 诊断缓存清理完成：快照 %d、事件 %d、音频 %d、残留临时文件 %d；剩余 %d 份 / %d MiB",
                        cleanup["snapshots_deleted"], cleanup["events_deleted"],
                        cleanup["audio_deleted"], cleanup["temp_files_deleted"],
                        cleanup["snapshots_remaining"],
                        cleanup["bytes_remaining"] // (1024 * 1024),
                    )
                if (
                    cleanup["snapshots_remaining"] > ERROR_SNAPSHOT_MAX_COUNT
                    or cleanup["bytes_remaining"] > ERROR_DIAGNOSTIC_MAX_BYTES
                    or cleanup["oversized_events_remaining"] > 0
                    or cleanup["audio_files_remaining"] > ERROR_AUDIO_MAX_FILES
                    or cleanup["audio_bytes_remaining"] > ERROR_AUDIO_MAX_BYTES
                    or cleanup["audio_inventory_ok"] == 0
                    or cleanup["reference_scan_ok"] == 0
                    or cleanup["file_inventory_ok"] == 0
                ):
                    _log.warning(
                        "[聊天室] 诊断缓存未能完全收敛：快照 %d/%d、事件超限 %d、音频 %d 个 / %d MiB、总量 %d MiB；可能有文件被占用或无法安全确认引用",
                        cleanup["snapshots_remaining"], ERROR_SNAPSHOT_MAX_COUNT,
                        cleanup["oversized_events_remaining"],
                        cleanup["audio_files_remaining"],
                        cleanup["audio_bytes_remaining"] // (1024 * 1024),
                        cleanup["bytes_remaining"] // (1024 * 1024),
                    )
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 清理诊断缓存失败：%r", exc)
            self._last_diagnostic_cleanup = time.monotonic()
        if ledger is None:
            return []
        scan_started_at = time.time()
        try:
            items: Optional[List[Dict[str, Any]]] = scan_error_dir(
                self._root, session_ids=session_ids, since_ts=self._last_ts
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室] 扫描错误快照失败：%r", exc)
            items = None

        written: List[Dict[str, Any]] = []
        handled_ids: set[str] = set()
        retry_floor: Optional[float] = None
        write_failures = 0
        queued_for_retry = 0
        deferred_for_rescan = 0
        first_write_error = ""
        for report_id, pending in list(self._pending_reports.items()):
            try:
                if ledger.report_error(pending):
                    written.append(pending)
                    self._reported += 1
                self._remember_processed_report(report_id)
                self._pending_reports.pop(report_id, None)
            except Exception as exc:  # noqa: BLE001
                write_failures += 1
                if not first_write_error:
                    first_write_error = repr(exc)
            handled_ids.add(report_id)

        if items is not None:
            for item in items:
                payload = dict(item)
                payload["bot_id"] = self._bot_id
                payload["bot_name"] = self._bot_name
                report_id = str(payload.get("report_id") or "")
                if (not report_id or report_id in handled_ids
                        or report_id in self._pending_reports
                        or report_id in self._processed_report_ids):
                    continue
                try:
                    if ledger.report_error(payload):
                        written.append(payload)
                        self._reported += 1
                    self._remember_processed_report(report_id)
                except Exception as exc:  # noqa: BLE001
                    write_failures += 1
                    if not first_write_error:
                        first_write_error = repr(exc)
                    if len(self._pending_reports) < ERROR_SNAPSHOT_MAX_COUNT:
                        self._pending_reports[report_id] = payload
                        queued_for_retry += 1
                    else:
                        snapshot_ts = snapshot_time(Path(report_id))
                        retry_floor = min(
                            retry_floor if retry_floor is not None else scan_started_at - 1.0,
                            snapshot_ts - 1.0,
                        )
                        deferred_for_rescan += 1
            # 向前重叠 1 秒捕捉扫描期间的新快照；队列满时回退水位，确保未入队项重扫。
            next_watermark = scan_started_at - 1.0
            if retry_floor is not None:
                next_watermark = min(next_watermark, retry_floor)
            self._last_ts = next_watermark

        warning_now = time.monotonic()
        if write_failures and warning_now - self._last_report_write_warning >= 60.0:
            _log.warning(
                "[聊天室] 写错误摘要暂时失败：%d 条，已排队重试 %d 条、留在快照等待重扫 %d 条；例：%s",
                write_failures, queued_for_retry, deferred_for_rescan, first_write_error,
            )
            self._last_report_write_warning = warning_now

        if written:
            _log.warning(
                "[聊天室] 发现 %d 条上游错误（Bot %s），已登记待提示",
                len(written), self._bot_id[:12],
            )
        return written

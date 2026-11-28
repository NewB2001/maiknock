# -*- coding: utf-8 -*-
"""聊天室故障摘要：稳定聚合、静默窗口、14 天 TTL 与 200 行硬上限。"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chatroom.ledger import ChatroomLedger, ERROR_NOTICE_MAX_ROWS  # noqa: E402
from chatroom import errorscan  # noqa: E402
from chatroom.errorscan import describe_report  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


def plus_seconds(value: str, seconds: int) -> str:
    parsed = time.strptime(value, "%Y-%m-%d %H:%M:%S")
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.mktime(parsed) + seconds))


def mk_report(report_id: str, *, bot_id: str = "bot-a", model: str = "embedding-a",
              created_at: str = "2026-11-29T00:00:00", error_type: str = "ConnectionError") -> dict:
    return {
        "report_id": report_id,
        "bot_id": bot_id,
        "bot_name": bot_id,
        "kind": "error",
        "status_code": 0,
        "error_type": error_type,
        "provider": "TestProvider",
        "model": model,
        "task": "embedding",
        "room_id": "",
        "session_id": "",
        "created_at": created_at,
        "message": "Connection error.",
    }


def _write_diagnostic_snapshot(root: Path, timestamp: float, request_id: str,
                               *, audio_name: str = "", windows_audio: bool = False,
                               padding: int = 0) -> Path:
    folder = root / "logs" / "maisaka_prompt" / "llm_error" / "test-session"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(timestamp).strftime("%Y%m%d_%H%M%S_%f")
    path = folder / f"{stamp}_{request_id}.json"
    payload = {
        "metadata": {"created_at": datetime.fromtimestamp(timestamp).isoformat()},
        "generation_attempts": [],
    }
    if audio_name:
        separator = "\\" if windows_audio else "/"
        payload["request_items"] = [{"audio_path": f"data{separator}prompt_audio{separator}{audio_name}"}]
    if padding:
        payload["padding"] = "x" * padding
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_diagnostic_cache_retention() -> None:
    print("== 6. 插件错误诊断缓存有界清理（仅临时目录）==")
    now = time.time()
    with tempfile.TemporaryDirectory(prefix="diagnostic-cache-retention-") as tmp_dir:
        root = Path(tmp_dir)
        audio_dir = root / "data" / "prompt_audio"
        audio_dir.mkdir(parents=True)
        ordinary_log = root / "logs" / "app.log"
        ordinary_log.parent.mkdir(parents=True, exist_ok=True)
        ordinary_log.write_text("keep ordinary log", encoding="utf-8")
        preview_image = root / "data" / "prompt_imgs" / ("e" * 64 + ".png")
        preview_image.parent.mkdir(parents=True)
        preview_image.write_bytes(b"keep preview image")
        unrelated_audio_file = audio_dir / "manual-note.txt"
        unrelated_audio_file.write_text("keep unrelated file", encoding="utf-8")
        old_name = "a" * 64 + ".wav"
        live_name = "b" * 64 + ".wav"
        (audio_dir / old_name).write_bytes(b"old-audio")
        (audio_dir / live_name).write_bytes(b"live-audio")
        old = _write_diagnostic_snapshot(
            root, now - errorscan.ERROR_SNAPSHOT_RETENTION_SECONDS - 10, "old", audio_name=old_name
        )
        live = _write_diagnostic_snapshot(root, now - 1, "live", audio_name=live_name,
                                           windows_audio=True)
        errorscan._event_path(old).write_text('{"event":"old"}\n', encoding="utf-8")
        errorscan._event_path(live).write_bytes(b"x" * (errorscan.ERROR_EVENT_MAX_BYTES + 1))
        temp_stamp = datetime.fromtimestamp(now - errorscan.ERROR_TEMP_FILE_RETENTION_SECONDS - 1)
        stale_temp = live.parent / f".{temp_stamp.strftime('%Y%m%d_%H%M%S_%f')}_stale.json.tmp"
        stale_temp.write_text("interrupted temp", encoding="utf-8")
        stale_time = now - errorscan.ERROR_TEMP_FILE_RETENTION_SECONDS - 1
        os.utime(stale_temp, (stale_time, stale_time))
        cleanup = errorscan.prune_diagnostic_cache(root, now=now)
        check("30 天外快照与配对事件被清理", not old.exists() and not errorscan._event_path(old).exists()
              and cleanup["snapshots_deleted"] == 1)
        check("超 1 MiB 的事件文件被移除", not errorscan._event_path(live).exists()
              and cleanup["events_deleted"] >= 2)
        check("保留快照中的 Windows 转义路径音频不被误删",
              live.exists() and (audio_dir / live_name).exists())
        check("过期快照不再引用的音频被回收", not (audio_dir / old_name).exists())
        check("超过 24 小时的快照临时文件被清理",
              not stale_temp.exists() and cleanup["temp_files_deleted"] == 1)
        check("清理严格局限于插件诊断与专用音频目录",
              ordinary_log.exists() and preview_image.exists() and unrelated_audio_file.exists())

    with tempfile.TemporaryDirectory(prefix="diagnostic-cache-link-guard-") as tmp_dir:
        root = Path(tmp_dir)
        (root / "data" / "prompt_audio").mkdir(parents=True)
        outside = root / "unrelated-diagnostics"
        outside.mkdir()
        protected_file = outside / "keep.json"
        protected_file.write_text("keep", encoding="utf-8")
        external_stamp = datetime.fromtimestamp(now - 1).strftime("%Y%m%d_%H%M%S_%f")
        external_snapshot = outside / f"{external_stamp}_external.json"
        external_snapshot.write_text(json.dumps({
            "metadata": {"session_id": "external"},
            "generation_attempts": [{"error": {"message": "external failure"}}],
        }), encoding="utf-8")
        link = root / "logs" / "maisaka_prompt" / "llm_error"
        link.parent.mkdir(parents=True)
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            print("  SKIP  当前权限不允许建立目录链接，跳过链接越界测试")
        else:
            errorscan.prune_diagnostic_cache(root, now=now)
            check("诊断目录链接不得把清理范围扩展到其他目录",
                  protected_file.exists() and external_snapshot.exists())
            try:
                errorscan.scan_error_dir(root)
                scan_rejected_link = False
            except OSError:
                scan_rejected_link = True
            check("错误扫描拒绝跟随诊断目录链接", scan_rejected_link)

    with tempfile.TemporaryDirectory(prefix="diagnostic-scan-race-") as tmp_dir:
        root = Path(tmp_dir)
        data_dir = root / "data" / "plugins" / "maiknock"
        data_dir.mkdir(parents=True)
        (root / "logs" / "maisaka_prompt" / "llm_error").mkdir(parents=True)
        watcher = errorscan.ErrorWatcher(data_dir, "bot-test", "Test Bot")

        class CollectingLedger:
            def __init__(self) -> None:
                self.items: list[dict] = []

            def report_error(self, report: dict) -> bool:
                self.items.append(report)
                return True

        ledger = CollectingLedger()
        original_scan = errorscan.scan_error_dir
        original_prune = errorscan._prune_with_host_storage_lock
        injected = False

        def inject_after_scan(*args, **kwargs):
            nonlocal injected
            result = original_scan(*args, **kwargs)
            if not injected:
                injected = True
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                late_path = root / "logs" / "maisaka_prompt" / "llm_error" / "test-session" / f"{stamp}_late.json"
                late_path.parent.mkdir(parents=True, exist_ok=True)
                late_path.write_text(json.dumps({
                    "metadata": {"session_id": "session-late"},
                    "generation_attempts": [{"error": {
                        "message": "late failure", "status_code": 500, "type": "ServerError"
                    }}],
                }), encoding="utf-8")
            return result

        errorscan.scan_error_dir = inject_after_scan
        errorscan._prune_with_host_storage_lock = lambda path, cache: errorscan.prune_diagnostic_cache(
            path, reference_cache=cache
        )
        try:
            watcher.poll(ledger)
            watcher.poll(ledger)
            watcher.poll(ledger)
        finally:
            errorscan.scan_error_dir = original_scan
            errorscan._prune_with_host_storage_lock = original_prune
        check("扫描期间新落盘的快照能补报且重叠扫描不重复计数", len(ledger.items) == 1,
              str(len(ledger.items)))

    with tempfile.TemporaryDirectory(prefix="diagnostic-ledger-retry-") as tmp_dir:
        root = Path(tmp_dir)
        data_dir = root / "data" / "plugins" / "maiknock"
        data_dir.mkdir(parents=True)
        (root / "logs" / "maisaka_prompt" / "llm_error").mkdir(parents=True)
        watcher = errorscan.ErrorWatcher(data_dir, "bot-test", "Test Bot")
        original_scan = errorscan.scan_error_dir
        original_prune = errorscan._prune_with_host_storage_lock
        scan_calls = 0
        payload = {
            "report_id": "20261129_010000_000000_write-fail.json",
            "kind": "error", "status_code": 500, "message": "temporary db lock",
        }

        def one_scan_then_empty(*args, **kwargs):
            nonlocal scan_calls
            scan_calls += 1
            return [payload] if scan_calls == 1 else []

        class FailOnceLedger:
            def __init__(self) -> None:
                self.calls = 0
                self.stored: list[dict] = []

            def report_error(self, report: dict) -> bool:
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("temporary write failure")
                self.stored.append(report)
                return True

        ledger = FailOnceLedger()
        errorscan.scan_error_dir = one_scan_then_empty
        errorscan._prune_with_host_storage_lock = lambda path, cache: errorscan.prune_diagnostic_cache(
            path, reference_cache=cache
        )
        try:
            watcher.poll(ledger)
            watcher.poll(ledger)
        finally:
            errorscan.scan_error_dir = original_scan
            errorscan._prune_with_host_storage_lock = original_prune
        check("账本写入失败时摘要留在有界内存队列重试",
              ledger.calls == 2 and len(ledger.stored) == 1
              and not watcher._pending_reports)

    with tempfile.TemporaryDirectory(prefix="diagnostic-scan-retry-") as tmp_dir:
        root = Path(tmp_dir)
        data_dir = root / "data" / "plugins" / "maiknock"
        data_dir.mkdir(parents=True)
        (root / "logs" / "maisaka_prompt" / "llm_error").mkdir(parents=True)
        watcher = errorscan.ErrorWatcher(data_dir, "bot-test", "Test Bot")
        original_scan = errorscan.scan_error_dir
        original_prune = errorscan._prune_with_host_storage_lock
        scan_calls = 0
        item = {"report_id": "20261129_010001_000000_read-fail.json", "kind": "error",
                "status_code": 500, "message": "read retry"}

        def fail_scan_once(*args, **kwargs):
            nonlocal scan_calls
            scan_calls += 1
            if scan_calls == 1:
                raise OSError("temporary directory read failure")
            return [item]

        class StoringLedger:
            def __init__(self) -> None:
                self.items: list[dict] = []

            def report_error(self, report: dict) -> bool:
                self.items.append(report)
                return True

        ledger = StoringLedger()
        errorscan.scan_error_dir = fail_scan_once
        errorscan._prune_with_host_storage_lock = lambda path, cache: errorscan.prune_diagnostic_cache(
            path, reference_cache=cache
        )
        previous_watermark = watcher._last_ts
        try:
            watcher.poll(ledger)
            kept_watermark = watcher._last_ts == previous_watermark
            watcher.poll(ledger)
        finally:
            errorscan.scan_error_dir = original_scan
            errorscan._prune_with_host_storage_lock = original_prune
        check("扫描不完整时不推进水位，下一轮能补读", kept_watermark and len(ledger.items) == 1)

    with tempfile.TemporaryDirectory(prefix="diagnostic-pending-cap-") as tmp_dir:
        root = Path(tmp_dir)
        data_dir = root / "data" / "plugins" / "maiknock"
        data_dir.mkdir(parents=True)
        (root / "logs" / "maisaka_prompt" / "llm_error").mkdir(parents=True)
        watcher = errorscan.ErrorWatcher(data_dir, "bot-test", "Test Bot")
        original_scan = errorscan.scan_error_dir
        original_prune = errorscan._prune_with_host_storage_lock
        old_limit = errorscan.ERROR_SNAPSHOT_MAX_COUNT
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        many_items = [
            {"report_id": f"{stamp}_pending-{index}.json", "kind": "error",
             "status_code": 500, "message": f"pending {index}"}
            for index in range(old_limit + 3)
        ]

        def all_items(*args, **kwargs):
            return many_items

        class UnavailableLedger:
            def report_error(self, report: dict) -> bool:
                raise RuntimeError("ledger unavailable")

        errorscan.ERROR_SNAPSHOT_MAX_COUNT = 2
        errorscan.scan_error_dir = all_items
        errorscan._prune_with_host_storage_lock = lambda path, cache: errorscan.prune_diagnostic_cache(
            path, reference_cache=cache
        )
        try:
            watcher.poll(UnavailableLedger())
            bounded_pending = len(watcher._pending_reports) <= errorscan.ERROR_SNAPSHOT_MAX_COUNT
            watermark_rewound = watcher._last_ts < errorscan.snapshot_time(Path(many_items[-1]["report_id"]))
        finally:
            errorscan.ERROR_SNAPSHOT_MAX_COUNT = old_limit
            errorscan.scan_error_dir = original_scan
            errorscan._prune_with_host_storage_lock = original_prune
        check("待重试内存队列有 128 条硬上限且超额项保留重扫水位",
              bounded_pending and watermark_rewound)

    with tempfile.TemporaryDirectory(prefix="diagnostic-cache-count-") as tmp_dir:
        root = Path(tmp_dir)
        (root / "data" / "prompt_audio").mkdir(parents=True)
        count_snapshots = [
            _write_diagnostic_snapshot(root, now - 2000 + index, f"count-{index}")
            for index in range(errorscan.ERROR_SNAPSHOT_MAX_COUNT + 2)
        ]
        blocked_snapshot = count_snapshots[0]
        original_unlink = errorscan._unlink_owned

        def deny_one_snapshot(path: Path, owner_dir: Path) -> bool:
            if path == blocked_snapshot:
                return False
            return original_unlink(path, owner_dir)

        errorscan._unlink_owned = deny_one_snapshot
        try:
            cleanup = errorscan.prune_diagnostic_cache(root, now=now)
        finally:
            errorscan._unlink_owned = original_unlink
        check("删除单份受占用快照失败时仍继续收敛数量",
              cleanup["snapshots_remaining"] == errorscan.ERROR_SNAPSHOT_MAX_COUNT
              and blocked_snapshot.exists(), str(cleanup["snapshots_remaining"]))

    with tempfile.TemporaryDirectory(prefix="diagnostic-cache-audio-cap-") as tmp_dir:
        root = Path(tmp_dir)
        audio_dir = root / "data" / "prompt_audio"
        audio_dir.mkdir(parents=True)
        audio_limit = errorscan.ERROR_AUDIO_MAX_BYTES
        errorscan.ERROR_AUDIO_MAX_BYTES = 10
        try:
            older_name = "c" * 64 + ".wav"
            newer_name = "d" * 64 + ".wav"
            (audio_dir / older_name).write_bytes(b"1234567")
            (audio_dir / newer_name).write_bytes(b"7654321")
            older = _write_diagnostic_snapshot(root, now - 2, "audio-old", audio_name=older_name)
            newer = _write_diagnostic_snapshot(root, now - 1, "audio-new", audio_name=newer_name)
            cleanup = errorscan.prune_diagnostic_cache(root, now=now)
            check("音频缓存超额时淘汰最旧引用组",
                  not older.exists() and newer.exists()
                  and not (audio_dir / older_name).exists()
                  and (audio_dir / newer_name).exists()
                  and (audio_dir / newer_name).stat().st_size <= audio_limit)
        finally:
            errorscan.ERROR_AUDIO_MAX_BYTES = audio_limit

    with tempfile.TemporaryDirectory(prefix="diagnostic-cache-delete-failure-") as tmp_dir:
        root = Path(tmp_dir)
        audio_dir = root / "data" / "prompt_audio"
        audio_dir.mkdir(parents=True)
        (root / "logs" / "maisaka_prompt" / "llm_error").mkdir(parents=True)
        stuck_audio = audio_dir / ("f" * 64 + ".wav")
        stuck_audio.write_bytes(b"stuck-audio")
        original_unlink = errorscan._unlink_owned

        def deny_audio(path: Path, owner_dir: Path) -> bool:
            if path == stuck_audio:
                return False
            return original_unlink(path, owner_dir)

        errorscan._unlink_owned = deny_audio
        try:
            cleanup = errorscan.prune_diagnostic_cache(root, now=now)
        finally:
            errorscan._unlink_owned = original_unlink
        check("音频删除失败仍按实际磁盘占用报告",
              cleanup["audio_files_remaining"] == 1
              and cleanup["audio_bytes_remaining"] == len(b"stuck-audio")
              and cleanup["bytes_remaining"] >= len(b"stuck-audio"))

    with tempfile.TemporaryDirectory(prefix="diagnostic-cache-total-cap-") as tmp_dir:
        root = Path(tmp_dir)
        (root / "data" / "prompt_audio").mkdir(parents=True)
        total_limit = errorscan.ERROR_DIAGNOSTIC_MAX_BYTES
        errorscan.ERROR_DIAGNOSTIC_MAX_BYTES = 1000
        try:
            _write_diagnostic_snapshot(root, now - 2, "total-old", padding=700)
            _write_diagnostic_snapshot(root, now - 1, "total-new", padding=700)
            cleanup = errorscan.prune_diagnostic_cache(root, now=now)
            check("诊断文件与音频总量不超过配置硬上限",
                  cleanup["bytes_remaining"] <= errorscan.ERROR_DIAGNOSTIC_MAX_BYTES,
                  str(cleanup["bytes_remaining"]))
        finally:
            errorscan.ERROR_DIAGNOSTIC_MAX_BYTES = total_limit


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="error-retention-")
    path = os.path.join(tmp, "test.db")
    led = ChatroomLedger(path, bot_id="bot-a")
    led.open()

    print("== 1. 相同 Bot/任务/上游故障按稳定指纹聚合 ==")
    check("首个指纹为新增", led.report_error(mk_report("snapshot-1", created_at="2026-11-29T00:00:00")))
    check("相同指纹只是更新摘要", not led.report_error(mk_report("snapshot-2", created_at="2026-11-29T00:01:00")))
    check("第三次同类错误继续合并", not led.report_error(mk_report("snapshot-3", created_at="2026-11-29T00:02:00")))
    rows = led.list_errors(limit=10)
    check("只存一条摘要", len(rows) == 1, str(len(rows)))
    if rows:
        check("重复次数累计为 3", int(rows[0]["occurrence_count"]) == 3, str(rows[0]["occurrence_count"]))
        check("first_seen 保留首次快照时间", rows[0]["created_at"] == "2026-11-29 00:00:00", str(rows[0]["created_at"]))
        check("report_id 不再是原始快照文件名", str(rows[0]["report_id"]).startswith("evt_"), str(rows[0]["report_id"]))

    quiet_before = plus_seconds(time.strftime("%Y-%m-%d %H:%M:%S"), -31 * 60)
    with led.write() as conn:
        conn.execute("UPDATE error_report SET last_seen=?", (quiet_before,))
    check("静默后复发仍合并原指纹", not led.report_error(mk_report("snapshot-after-quiet")))
    rows = led.list_errors(limit=10)
    check("复发后近期计数从 1 重新开始", len(rows) == 1 and int(rows[0]["occurrence_count"]) == 1,
          str(rows[0]["occurrence_count"] if rows else None))

    print("== 2. 静默 30 分钟后不再出现在醒目提示列表 ==")
    future = plus_seconds(time.strftime("%Y-%m-%d %H:%M:%S"), 31 * 60)
    check("静默事件从 active 查询隐藏", led.list_errors(limit=10, now=future) == [])

    print("== 3. 14 天 TTL 清理过期摘要 ==")
    far_future = "2099-01-01 00:00:00"
    removed = led.prune_error_reports(now=far_future)
    with led.read() as conn:
        after_ttl = int(conn.execute("SELECT count(*) FROM error_report").fetchone()[0])
    check("过期行实际删除", removed >= 1 and after_ttl == 0, f"removed={removed}, count={after_ttl}")

    print("== 4. 全局摘要数硬上限为 200 ==")
    for i in range(ERROR_NOTICE_MAX_ROWS + 5):
        led.report_error(mk_report(f"unique-{i}", model=f"model-{i}"))
    with led.read() as conn:
        total = int(conn.execute("SELECT count(*) FROM error_report").fetchone()[0])
        overflow = conn.execute(
            "SELECT occurrence_count,message FROM error_report WHERE report_id='__error_notice_overflow__'"
        ).fetchone()
    check("总行数不超过硬上限", total <= ERROR_NOTICE_MAX_ROWS, f"{total}")
    check("超额摘要被压入可见的 overflow 项", overflow is not None, "overflow row missing")
    if overflow:
        check("overflow 汇总了被折叠事件", int(overflow["occurrence_count"]) >= 1
              and "合并" in str(overflow["message"]), str(dict(overflow)))
        overflow_text = describe_report({"kind": "overflow", "bot_name": "多个 Bot",
                                         "occurrence_count": overflow["occurrence_count"]})
        check("overflow 提示不会伪装成某个 Bot 的上游失败", "容量上限" in overflow_text
              and "多个 Bot 后台调用出错" not in overflow_text, overflow_text)

    led.close()

    print("== 5. 旧版账本迁移并忽略历史 ack 状态 ==")
    legacy_path = os.path.join(tmp, "legacy.db")
    legacy = sqlite3.connect(legacy_path)
    legacy.execute(
        "CREATE TABLE error_report ("
        "report_id TEXT PRIMARY KEY,bot_id TEXT NOT NULL DEFAULT '',"
        "bot_name TEXT NOT NULL DEFAULT '',kind TEXT NOT NULL DEFAULT '',"
        "status_code INTEGER NOT NULL DEFAULT 0,provider TEXT NOT NULL DEFAULT '',"
        "model TEXT NOT NULL DEFAULT '',task TEXT NOT NULL DEFAULT '',"
        "room_id TEXT NOT NULL DEFAULT '',session_id TEXT NOT NULL DEFAULT '',"
        "message TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL DEFAULT '',"
        "acked INTEGER NOT NULL DEFAULT 0)"
    )
    legacy_time = time.strftime("%Y-%m-%d %H:%M:%S")
    legacy.execute(
        "INSERT INTO error_report(report_id,bot_id,bot_name,kind,provider,model,message,created_at,acked)"
        " VALUES ('legacy-id','bot-a','bot-a','error','TestProvider','embedding-a','Connection error.',?,1)",
        (legacy_time,),
    )
    legacy.commit()
    legacy.close()
    migrated = ChatroomLedger(legacy_path, bot_id="bot-a")
    migrated.open()
    migrated_rows = migrated.list_errors(limit=10)
    check("旧表自动补齐摘要字段", bool(migrated_rows)
          and "last_seen" in migrated_rows[0] and "occurrence_count" in migrated_rows[0])
    check("旧 acked 不再影响故障查询", any(row["report_id"] == "legacy-id" for row in migrated_rows))
    check("last_seen 从旧 created_at 回填", bool(migrated_rows)
          and migrated_rows[0]["last_seen"] == legacy_time,
          str(migrated_rows[0].get("last_seen") if migrated_rows else None))
    migrated.close()
    test_diagnostic_cache_retention()
    print("\n=== 全部通过 ===" if not FAILED else f"\n=== 失败 {len(FAILED)} 项 ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())

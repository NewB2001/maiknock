# -*- coding: utf-8 -*-
"""启动时清理「已删 Bot」在共享账本和插件缓存里的残留（2026-12-17）。

用户目标：别让「对面 Bot 都没了，其他 Bot 还留着它的数据」。

只清**插件自己写的、键里带 32 位 Bot ID**的死数据：
- 共享账本：bot_status / error_report / turn_reply / timeline_clock /
  hidden_window / stream_pref / puppet_think_task / media_gate_* / delivery；
- 账本 meta：``collect_floor::private_bot_<id>_*`` 与
  ``proactive_chatroom_config.pairs`` 里 ``bot_<id>\\0...``；
- 插件数据目录：``bot_timelines.json`` 的 bot_id 键、
  ``runtime_state.json`` 里按 session 记的冷却/目标键（用 bot./peer. 的
  session_id 规则反推匹配）。

**不清**：成员表 / 聊天流 / 人物画像 / 记忆流 / 私聊暂停规则（另有一套清理），
宿主相通组（只走宿主 API 重同步），备份和归档文件（历史快照是预期留存）。
所有 ID 必须是标准 32 位十六进制，``bot_hinata`` 这类别名绝不误判。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set, Tuple

from .identity import session_id_for_private

BOT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
#: (表, bot_id 列) —— 只列明确按 Bot 记账的表
BOT_TABLES: Tuple[Tuple[str, str], ...] = (
    ("bot_status", "bot_id"),
    ("error_report", "bot_id"),
    ("turn_reply", "bot_id"),
    ("timeline_clock", "bot_id"),
    ("hidden_window", "bot_id"),
    ("stream_pref", "bot_id"),
    ("puppet_think_task", "bot_id"),
    ("media_gate_holder", "bot_id"),
    ("media_gate_wait", "bot_id"),
    ("delivery", "target_bot_id"),
)


def _ro_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def _rw_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=rw"


def _valid_ids(values: Iterable[Any]) -> Set[str]:
    out: Set[str] = set()
    for raw in values:
        text = str(raw or "").strip()
        if BOT_ID_RE.match(text):
            out.add(text)
    return out


_FLOOR_KEY_RE = re.compile(r"^collect_floor::private_(?:bot|peer)_([0-9a-f]{32})(?:_|$)")
_PAIR_BOT_RE = re.compile(r"^(?:bot|peer)_([0-9a-f]{32})(?:\x00|$)")


def _ids_from_meta(conn: sqlite3.Connection) -> Set[str]:
    """只从明确的 bot_id 位置抽 ID，绝不把 session_id 的 md5 当 Bot。"""
    out: Set[str] = set()
    try:
        rows = conn.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.Error:
        return out
    for key, value in rows:
        match = _FLOOR_KEY_RE.match(str(key or ""))
        if match:
            out.add(match.group(1))
        if str(key or "") != "proactive_chatroom_config":
            continue
        try:
            cfg = json.loads(str(value or ""))
        except (TypeError, ValueError):
            continue
        for pair in (cfg.get("pairs") or []) if isinstance(cfg, dict) else []:
            if not isinstance(pair, dict):
                continue
            match = _PAIR_BOT_RE.match(str(pair.get("id") or ""))
            if match:
                out.add(match.group(1))
    return out


def _ids_from_json(path: Path, *, bot_keys: bool = False) -> Set[str]:
    """读插件 JSON 收 Bot ID 候选。

    ⚠️ 只有 ``bot_timelines.json`` 的**顶层键**是 bot_id；
    ``runtime_state.json`` 里的 32 位十六进制是 session_id（md5），
    绝不能当 Bot ID 收进候选，否则会把普通会话误判成已删 Bot。
    """
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict) and bot_keys:
        return _valid_ids(data.keys())
    return set()


def collect_bot_ids(ledger_path: Path, data_dir: Path) -> Set[str]:
    """从所有相关存储里收 32 位 Bot ID 候选（只读）。"""
    ids: Set[str] = set()
    try:
        conn = sqlite3.connect(_ro_uri(Path(ledger_path)), uri=True, timeout=5.0)
    except sqlite3.Error:
        conn = None
    if conn is not None:
        try:
            tables = {
                str(r[0]) for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            for table, col in BOT_TABLES:
                if table not in tables:
                    continue
                ids.update(_valid_ids(
                    r[0] for r in conn.execute(f'SELECT DISTINCT "{col}" FROM "{table}"')
                ))
            # 替我想任务的「对方」写成 bot_<id>（bot_id 列却是本 Bot）
            if "puppet_think_task" in tables:
                ids.update(_valid_ids(
                    re.sub(r"^bot_", "", str(r[0] or ""))
                    for r in conn.execute(
                        "SELECT DISTINCT peer_member_id FROM puppet_think_task"
                    )
                ))
            ids.update(_ids_from_meta(conn))
        finally:
            conn.close()
    ids.update(_ids_from_json(Path(data_dir) / "bot_timelines.json", bot_keys=True))
    return ids


def _atomic_write_json(path: Path, data: Dict[str, Any], backup: bool = True) -> str:
    if backup:
        bak = path.with_name(
            path.name + ".bak-maiknock-orphan-" + time.strftime("%Y%m%d_%H%M%S")
        )
        bak.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return str(bak) if backup else ""


def purge_ledger(ledger_path: Path, orphans: Set[str]) -> Dict[str, int]:
    """按表删 bot_id / target_bot_id 命中的行，并清 meta 死键。"""
    removed: Dict[str, int] = {}
    if not orphans:
        return removed
    values = sorted(orphans)
    marks = ",".join("?" for _ in values)
    try:
        conn = sqlite3.connect(_rw_uri(Path(ledger_path)), uri=True, timeout=10.0)
    except sqlite3.Error as exc:
        raise RuntimeError(f"账本清理连接失败：{exc!r}") from exc
    try:
        tables = {
            str(r[0]) for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        conn.execute("BEGIN IMMEDIATE")
        for table, col in BOT_TABLES:
            if table not in tables:
                continue
            cur = conn.execute(
                f'DELETE FROM "{table}" WHERE "{col}" IN ({marks})', values
            )
            if cur.rowcount:
                removed[table] = cur.rowcount
        # 替我想的「对方」列（bot_<id>）
        if "puppet_think_task" in tables:
            cur = conn.execute(
                "DELETE FROM puppet_think_task WHERE peer_member_id IN (%s)"
                % ",".join("?" for _ in values),
                [f"bot_{x}" for x in values],
            )
            if cur.rowcount:
                removed["puppet_think_task.peer"] = cur.rowcount
        # collect_floor::private_bot_<id>_... / private_peer_<id>_...
        floor_keys = []
        for (key,) in conn.execute("SELECT key FROM meta"):
            match = _FLOOR_KEY_RE.match(str(key or ""))
            if match and match.group(1) in orphans:
                floor_keys.append(str(key))
        for key in floor_keys:
            conn.execute("DELETE FROM meta WHERE key=?", (key,))
        if floor_keys:
            removed["meta.collect_floor"] = len(floor_keys)

        # proactive_chatroom_config.pairs 里 bot_<id>\0<session>
        row = conn.execute(
            "SELECT value FROM meta WHERE key='proactive_chatroom_config'"
        ).fetchone()
        if row and row[0]:
            try:
                cfg = json.loads(str(row[0]))
                pairs = cfg.get("pairs")
                if isinstance(pairs, list):
                    kept = []
                    for p in pairs:
                        match = _PAIR_BOT_RE.match(str(
                            p.get("id") or ""
                        )) if isinstance(p, dict) else None
                        if match and match.group(1) in orphans:
                            continue
                        kept.append(p)
                    if len(kept) != len(pairs):
                        cfg["pairs"] = kept
                        conn.execute(
                            "UPDATE meta SET value=? WHERE key='proactive_chatroom_config'",
                            (json.dumps(cfg, ensure_ascii=False),),
                        )
                        removed["meta.proactive_pairs"] = len(pairs) - len(kept)
            except (TypeError, ValueError):
                pass
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return removed


def purge_json_files(data_dir: Path, orphans: Set[str]) -> Dict[str, int]:
    """删 bot_timelines.json 的 bot_id 键 + runtime_state.json 的死 session 键。"""
    removed: Dict[str, int] = {}
    if not orphans:
        return removed
    root = Path(data_dir)
    tl_path = root / "bot_timelines.json"
    if tl_path.is_file():
        try:
            data = json.loads(tl_path.read_text(encoding="utf-8"))
            doomed = [k for k in data if str(k) in orphans]
            if doomed:
                for key in doomed:
                    data.pop(key, None)
                _atomic_write_json(tl_path, data)
                removed["bot_timelines.json"] = len(doomed)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"清理 bot_timelines.json 失败：{exc!r}") from exc

    rt_path = root / "runtime_state.json"
    if rt_path.is_file():
        try:
            data = json.loads(rt_path.read_text(encoding="utf-8"))
            state = data.get("proactive_state")
            dead_sessions: Set[str] = set()
            for bid in orphans:
                for account in (f"bot.{bid}", f"peer.{bid}"):
                    dead_sessions.add(session_id_for_private(account))
            n = 0
            if isinstance(state, dict):
                for field in ("last_trigger", "last_trigger_manual", "silence_goal_sec"):
                    bucket = state.get(field)
                    if not isinstance(bucket, dict):
                        continue
                    for key in [k for k in bucket if str(k) in dead_sessions]:
                        bucket.pop(key, None)
                        n += 1
            if n:
                _atomic_write_json(rt_path, data)
                removed["runtime_state.json"] = n
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"清理 runtime_state.json 失败：{exc!r}") from exc
    return removed


def sweep(
    ledger_path: Path, data_dir: Path, live_bot_ids: Iterable[str], *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """一次性体检：所有 Bot 候选减去在册名单 ⇒ 孤儿，清掉其残留。"""
    live = _valid_ids(live_bot_ids)
    report: Dict[str, Any] = {
        "ok": False, "ran": False, "candidates": 0, "orphans": [],
        "removed": {}, "errors": [],
    }
    if not live:
        report["errors"].append("在册 Bot 名单为空，放弃清理")
        return report
    candidates = collect_bot_ids(Path(ledger_path), Path(data_dir))
    orphans = candidates - live
    report.update(ok=True, candidates=len(candidates), orphans=sorted(orphans))
    if dry_run or not orphans:
        report["ran"] = False
        return report
    try:
        report["removed"].update(purge_ledger(Path(ledger_path), orphans))
    except Exception as exc:  # noqa: BLE001
        report["ok"] = False
        report["errors"].append(f"账本清理失败：{exc!r}")
    try:
        report["removed"].update(purge_json_files(Path(data_dir), orphans))
    except Exception as exc:  # noqa: BLE001
        report["ok"] = False
        report["errors"].append(f"文件清理失败：{exc!r}")
    report["ran"] = True
    return report

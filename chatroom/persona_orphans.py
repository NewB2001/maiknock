"""首次启动时的一次性「垃圾人物画像」体检（2026-12-17）。

边界（很重要）：
- 只处理聊天室能认领的 webui 画像账号（``user.`` / ``bot.`` / ``peer.`` /
  ``g1_narrator...``）；真实 QQ 群友、``internal/self``、``internal/owner``
  一律不碰 —— 后者是**麦麦自己的画像**（本 Bot 写记忆要用），不是孤儿。
- 只清两类：①「空壳」——宿主主库已无对应身份、也没有任何活跃事实和画像
  快照的残留行；②**宿主侧已删除的 Bot** 的 `bot.<id>` / `peer.<id>` 画像，
  **连同记忆一起清**（2026-12-17 用户拍板纳入）。其余有事实/快照的画像
  一律保留。
- 只跑一次：扫完把版本写进共享账本 meta，之后启动直接跳过。
"""
from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import forget

_log = logging.getLogger(__name__)

#: 只认这些 webui 账号前缀（聊天室自己造的身份）。
CHATROOM_PREFIXES = ("user.", "bot.", "peer.", "g1_narrator")
PROTECTED_USER_IDS = {"self", "owner"}

PROFILE_TABLES = (
    "person_identity_aliases",
    "person_profile_snapshots",
    "person_profile_overrides",
    "person_profile_alias_overrides",
    "person_profile_refresh_queue",
    "person_profile_active_persons",
    "person_identities",
)


def _ro(path: Path) -> Optional[sqlite3.Connection]:
    if not path.is_file():
        return None
    return sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=5.0)


def _exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _counts(conn: sqlite3.Connection, table: str, col: str, where: str = "") -> Dict[str, int]:
    if not _exists(conn, table):
        return {}
    cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    if col not in cols:
        return {}
    sql = f'SELECT "{col}", COUNT(*) FROM "{table}"'
    if where:
        sql += f" WHERE {where}"
    sql += f' GROUP BY "{col}"'
    return {str(row[0] or ""): int(row[1]) for row in conn.execute(sql)}


def is_chatroom_identity(platform: str, user_id: str) -> bool:
    """只认聊天室自己造的 webui 身份；self / owner / 真实群友都不算。"""
    uid = str(user_id or "")
    return (
        str(platform or "").lower() == "webui"
        and uid not in PROTECTED_USER_IDS
        and uid.startswith(CHATROOM_PREFIXES)
    )


def is_deleted_bot_account(user_id: str, deleted_bot_ids: Set[str]) -> bool:
    """账号是否属于「宿主侧已删除的 Bot」（bot. / peer. 两种口径都认）。"""
    uid = str(user_id or "")
    for prefix in ("bot.", "peer."):
        if uid.startswith(prefix) and uid[len(prefix):] in deleted_bot_ids:
            return True
    return False


def pick_shells(
    identities: Sequence[Dict[str, Any]],
    live_ids: Set[str],
    facts: Dict[str, int],
    snapshots: Dict[str, int],
) -> List[Dict[str, Any]]:
    """挑出可安全物理删除的空壳画像。"""
    shells: List[Dict[str, Any]] = []
    for row in identities:
        pid = str(row.get("person_id") or "")
        if not pid or pid in live_ids:
            continue
        if not is_chatroom_identity(row.get("platform") or "", row.get("user_id") or ""):
            continue
        if int(facts.get(pid) or 0) or int(snapshots.get(pid) or 0):
            continue
        shells.append({
            "person_id": pid,
            "platform": str(row.get("platform") or ""),
            "user_id": str(row.get("user_id") or ""),
            "canonical_name": str(row.get("canonical_name") or ""),
        })
    return shells


def sweep(
    memory_db: Path, main_db: Path, *, dry_run: bool = False,
    keep_ids: Optional[Set[str]] = None,
    deleted_bot_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """扫一遍 A_memorix 画像库，清掉无主画像；有记忆的只记数，除非 Bot 已被宿主删除。

    ``keep_ids`` 传当前仍在用的账号（房间旁白、我方角色等）——
    她们可能还没有任何事实/快照，不能因为「暂时空着」就当垃圾清掉。
    ``deleted_bot_ids`` 是宿主 registry + 工作目录双确认过的已删 Bot；
    它们的 ``bot.`` / ``peer.`` 画像**连同记忆一起清**（用户 2026-12-17 拍板）。
    """
    report: Dict[str, Any] = {
        "ok": True, "action": "none", "scanned": 0, "shells": [],
        "with_memory": [], "purged": [], "purged_with_memory": [],
        "kept_with_data": 0, "orphan_claims": [], "errors": [],
    }
    mem = _ro(Path(memory_db))
    if mem is None:
        report["skipped"] = "记忆库不存在"
        return report
    main = _ro(Path(main_db))
    try:
        identities: List[Dict[str, Any]] = []
        if _exists(mem, "person_identities"):
            mem.row_factory = sqlite3.Row
            identities = [dict(r) for r in mem.execute("SELECT * FROM person_identities")]
        report["scanned"] = len(identities)

        main_rows: List[Dict[str, Any]] = []
        live_ids: Set[str] = set()
        if main is not None and _exists(main, "person_info"):
            main.row_factory = sqlite3.Row
            main_rows = [
                dict(r) for r in main.execute(
                    "SELECT person_id, platform, user_id, person_name FROM person_info"
                )
            ]
            live_ids = {str(r.get("person_id") or "") for r in main_rows}
        # 已删 Bot 的画像可能只存在于宿主主库（A_memorix 里没有身份行）。
        # 两个库的候选合并成一个清单，按 person_id 去重。
        candidates: Dict[str, Dict[str, Any]] = {
            str(r.get("person_id") or ""): dict(r) for r in identities
            if str(r.get("person_id") or "")
        }
        for row in main_rows:
            pid = str(row.get("person_id") or "")
            if pid and pid not in candidates:
                candidates[pid] = dict(row, canonical_name=row.get("person_name") or "")
        facts = _counts(
            mem, "fact_claims", "scope_id", "scope_type='person' AND status='active'"
        )
        snapshots = _counts(mem, "person_profile_snapshots", "person_id")
        known_ids = {str(r.get("person_id") or "") for r in identities}
        if _exists(mem, "fact_claims"):
            mem.row_factory = sqlite3.Row
            report["orphan_claims"] = [
                str(r[0] or "") for r in mem.execute(
                    "SELECT DISTINCT scope_id FROM fact_claims"
                    " WHERE scope_type='person' AND status='active'"
                    " AND fact_key LIKE 'maiknock_%'"
                ) if str(r[0] or "") and str(r[0] or "") not in known_ids
            ]

        protected = {str(x) for x in (keep_ids or set()) if str(x)}
        deleted_ids = {str(x) for x in (deleted_bot_ids or set()) if str(x)}
        shells = [
            s for s in pick_shells(identities, live_ids, facts, snapshots)
            if s["user_id"] not in protected
        ]
        with_memory = [
            row for row in candidates.values()
            if is_deleted_bot_account(row.get("user_id") or "", deleted_ids)
            and str(row.get("user_id") or "") not in protected
        ]
        report["shells"] = shells
        report["with_memory"] = [
            {"person_id": str(r.get("person_id") or ""),
             "user_id": str(r.get("user_id") or ""),
             "canonical_name": str(r.get("canonical_name") or "")}
            for r in with_memory
        ]
        doomed = {str(s["person_id"]) for s in shells}
        doomed.update(str(r.get("person_id") or "") for r in with_memory)
        doomed.discard("")
        report["kept_with_data"] = sum(
            1 for r in identities
            if is_chatroom_identity(r.get("platform") or "", r.get("user_id") or "")
            and str(r.get("person_id") or "") not in live_ids
            and str(r.get("person_id") or "") not in doomed
            and (int(facts.get(str(r.get("person_id") or "")) or 0)
                 or int(snapshots.get(str(r.get("person_id") or "")) or 0))
        )
        if not doomed or dry_run:
            report["action"] = "scanned"
            return report

        rw = sqlite3.connect(str(Path(memory_db)), timeout=10.0)
        try:
            rw.execute("BEGIN IMMEDIATE")
            # 空壳拿写锁后再核一次：扫描到删除之间若她又开口了，就别删。
            # 已删 Bot 的画像不受这条保护（Bot 都没了，不会再开口）。
            fresh_facts = _counts(
                rw, "fact_claims", "scope_id", "scope_type='person' AND status='active'"
            )
            fresh_snaps = _counts(rw, "person_profile_snapshots", "person_id")
            shell_pids = [
                pid for pid in doomed
                if pid in {str(r.get("person_id") or "") for r in with_memory}
                or (not int(fresh_facts.get(pid) or 0) and not int(fresh_snaps.get(pid) or 0))
            ]
            if not shell_pids:
                rw.commit()
                report["action"] = "scanned"
                return report
            # 复用「彻底遗忘」的同一套表清单与事实残渣清理，避免漏表。
            for pid in shell_pids:
                forget._delete_profile(rw, pid)
            forget.purge_fact_episode_residue(
                rw, person_ids=shell_pids,
                reason="maiknock:orphan_persona_sweep/deleted_bot",
            )
            rw.commit()
            report["purged"] = shell_pids
            report["purged_with_memory"] = [
                pid for pid in shell_pids
                if pid in {str(r.get("person_id") or "") for r in with_memory}
            ]
            report["action"] = "purged"
        except Exception as exc:  # noqa: BLE001
            rw.rollback()
            report["ok"] = False
            report["errors"].append(f"清理记忆库失败：{exc!r}")
        finally:
            rw.close()

        # 主库 person_info 也删掉，否则宿主人物页还会留一张空名片。
        # 只按 person_id 精确删；聊天记录/聊天流一律不动。
        if report["purged"] and Path(main_db).is_file():
            mw = sqlite3.connect(str(Path(main_db)), timeout=10.0)
            try:
                mw.execute("BEGIN IMMEDIATE")
                if _exists(mw, "person_info"):
                    ph = ",".join(["?"] * len(report["purged"]))
                    mw.execute(
                        f'DELETE FROM person_info WHERE person_id IN ({ph})', report["purged"]
                    )
                mw.commit()
            except Exception as exc:  # noqa: BLE001
                mw.rollback()
                report["ok"] = False
                report["errors"].append(f"清理主库名片失败：{exc!r}")
            finally:
                mw.close()
        return report
    finally:
        mem.close()
        if main is not None:
            main.close()


def sweep_stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")

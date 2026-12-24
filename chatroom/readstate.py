# -*- coding: utf-8 -*-
"""麦麦聊天室 · 未读/已读游标存储方法（2026-12-24，P1-4 + P2-1 模块拆分）。

从 ``ledger.py`` 拆出的独立领域 mixin：``ChatroomLedger`` 继承本类获得
``mark_read / unread_overview / _migrate_unread_state`` 等能力。
依赖宿主提供 ``self._readonly``、``self.read()``、``self.write()``、
``self.list_rooms()``、``self.list_private_rooms()``。
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Tuple


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class ReadStateMixin:
    """未读/已读服务端游标（read_state 表）。"""

    # ── 未读/已读服务端游标（2026-12-24，P1-4）──────────────────────────
    #    每个会话存一个「已读水位」message.rowid（同一幕追加回复也能区分）；
    #    未读数由后端按水位之后收到的、非我方/非旁白的有效消息实时统计。
    #    旧 unread_chatroom 整份 JSON 在 open() 时一次性迁移后删除。

    @staticmethod
    def _incoming_where_sql() -> str:
        """未读计数只算「收到的」有效消息：排除作废/分身/旁白/我方角色（含傀儡）。"""
        return (
            " AND COALESCE(m.voided, 0) = 0 AND COALESCE(s.voided, 0) = 0"
            " AND NOT EXISTS (SELECT 1 FROM merged_message mm WHERE mm.message_id = m.message_id)"
            " AND m.kind != 'narrator' AND m.speaker_member_id != 'narrator'"
            " AND m.speaker_member_id NOT IN"
            "   (SELECT member_id FROM member WHERE kind = 'user_role' OR puppet = 1)"
        )

    def _incoming_unread_count(self, conn: Any, room_id: str, cursor_rowid: int) -> int:
        row = conn.execute(
            "SELECT COUNT(*) FROM message m"
            " JOIN segment s ON s.segment_id = m.segment_id"
            " WHERE m.room_id = ? AND m.rowid > ?" + self._incoming_where_sql(),
            (room_id, int(cursor_rowid or 0)),
        ).fetchone()
        return int(row[0] or 0) if row else 0

    @staticmethod
    def _private_pair_key_for_conn(conn: Any, room_id: str) -> str:
        """私聊线程 room_id → 前端口径 key ``peer_member_id::my_member_id``。"""
        row = conn.execute(
            "SELECT d.target_bot_id, d.sender_member_id FROM delivery d"
            " LEFT JOIN member m ON m.member_id = d.sender_member_id"
            " WHERE d.room_id = ?"
            "   AND (COALESCE(m.bot_id, '') = '' OR d.target_bot_id != m.bot_id)"
            " ORDER BY (CASE WHEN d.delivery_id LIKE '%\\_back' ESCAPE '\\' THEN 1 ELSE 0 END) ASC,"
            "          d.created_at ASC, d.seq ASC LIMIT 1",
            (room_id,),
        ).fetchone()
        if not row:
            return ""
        peer_bot = str(row[0] or "")
        my_mid = str(row[1] or "")
        if not peer_bot or not my_mid:
            return ""
        mrow = conn.execute(
            "SELECT member_id FROM member WHERE bot_id = ? LIMIT 1", (peer_bot,)
        ).fetchone()
        peer_mid = str(mrow[0] or "") if mrow else ""
        return (peer_mid + "::" + my_mid) if peer_mid else ""

    def _cursor_for_legacy_unread(
        self, conn: Any, room_id: str, want: int
    ) -> Tuple[int, str, int]:
        """旧整份 JSON 里的未读数 → 等价游标（返回 rowid, message_id, seq）。"""
        want = max(0, int(want or 0))
        base = (
            "SELECT m.rowid, m.message_id, s.seq FROM message m"
            " JOIN segment s ON s.segment_id = m.segment_id"
            " WHERE m.room_id = ?" + self._incoming_where_sql()
        )
        if want <= 0:
            row = conn.execute(
                "SELECT m.rowid, m.message_id, s.seq FROM message m"
                " JOIN segment s ON s.segment_id = m.segment_id"
                " WHERE m.room_id = ?"
                "   AND COALESCE(m.voided, 0) = 0 AND COALESCE(s.voided, 0) = 0"
                " ORDER BY m.rowid DESC LIMIT 1",
                (room_id,),
            ).fetchone()
            if not row:
                return 0, "", 0
            return int(row[0] or 0), str(row[1] or ""), int(row[2] or 0)
        rows = conn.execute(
            base + " ORDER BY m.rowid DESC LIMIT ?", (room_id, want + 1)
        ).fetchall()
        if len(rows) <= want:
            return 0, "", 0
        row = rows[want]
        return int(row[0] or 0), str(row[1] or ""), int(row[2] or 0)

    @staticmethod
    def _set_read_cursor(
        conn: Any, room_id: str, scope_kind: str,
        rowid: int, message_id: str, seq: int, now: str,
    ) -> bool:
        existing = conn.execute(
            "SELECT last_read_rowid, last_read_message_id FROM read_state WHERE room_id = ?", (room_id,)
        ).fetchone()
        if existing is not None:
            old_alive = True
            old_mid = str(existing[1] or "")
            if old_mid:
                old_alive = conn.execute(
                    "SELECT 1 FROM message WHERE message_id = ? LIMIT 1", (old_mid,)
                ).fetchone() is not None
            if old_alive and int(existing[0] or 0) >= int(rowid):
                return False
        conn.execute(
            "INSERT INTO read_state(room_id, scope_kind, last_read_rowid,"
            " last_read_message_id, last_read_seq, read_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(room_id) DO UPDATE SET"
            " scope_kind = excluded.scope_kind,"
            " last_read_rowid = excluded.last_read_rowid,"
            " last_read_message_id = excluded.last_read_message_id,"
            " last_read_seq = excluded.last_read_seq,"
            " read_at = excluded.read_at, updated_at = excluded.updated_at",
            (room_id, scope_kind, int(rowid), message_id, int(seq), now, now),
        )
        return True

    def _migrate_unread_state(self) -> None:
        """把旧 ``unread_chatroom`` 整份 JSON 迁成 read_state 游标（幂等）。

        规则：旧计数为 N ⇒ 游标退到倒数第 N+1 条收到消息之前（保留最近 N 条未读）；
        旧计数为 0 ⇒ 游标对齐到会话最新有效消息（未读 0）。迁移成功后删除旧键。
        """
        if getattr(self, "_readonly", False):
            return
        log = logging.getLogger("plugin.maiknock.webui_companion")
        try:
            with self.write() as conn:  # type: ignore[attr-defined]
                row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'unread_chatroom'"
                ).fetchone()
                legacy_raw = str(row["value"] or "") if row else ""
                legacy: Dict[str, Any] = {}
                if legacy_raw:
                    try:
                        parsed = json.loads(legacy_raw)
                        if isinstance(parsed, dict):
                            legacy = parsed
                    except Exception:  # noqa: BLE001
                        legacy = {}
                legacy_room = legacy.get("room") if isinstance(legacy.get("room"), dict) else {}
                legacy_peer = legacy.get("peer") if isinstance(legacy.get("peer"), dict) else {}
                existing = {
                    str(r[0]) for r in conn.execute("SELECT room_id FROM read_state").fetchall()
                }
                room_ids: List[str] = []
                seen: set[str] = set()
                for sql in (
                    "SELECT room_id FROM room",
                    "SELECT DISTINCT room_id FROM segment",
                ):
                    for r in conn.execute(sql).fetchall():
                        rid = str(r[0] or "")
                        if rid and rid not in seen:
                            seen.add(rid)
                            room_ids.append(rid)
                added = 0
                for rid in room_ids:
                    if rid in existing:
                        continue
                    scope_kind = "peer" if rid.startswith("private_") else "room"
                    want = 0
                    if scope_kind == "room":
                        try:
                            want = int(legacy_room.get(rid, 0) or 0)
                        except (TypeError, ValueError):
                            want = 0
                    else:
                        pair = self._private_pair_key_for_conn(conn, rid)
                        if pair:
                            try:
                                want = int(legacy_peer.get(pair, 0) or 0)
                            except (TypeError, ValueError):
                                want = 0
                    cursor = self._cursor_for_legacy_unread(conn, rid, want)
                    conn.execute(
                        "INSERT OR IGNORE INTO read_state(room_id, scope_kind,"
                        " last_read_rowid, last_read_message_id, last_read_seq,"
                        " read_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                        (rid, scope_kind, cursor[0], cursor[1], cursor[2],
                         _now_str(), _now_str()),
                    )
                    added += 1
                if legacy_raw:
                    conn.execute("DELETE FROM meta WHERE key = 'unread_chatroom'")
                conn.execute(
                    "DELETE FROM read_state WHERE room_id NOT IN (SELECT room_id FROM room)"
                    " AND room_id NOT IN (SELECT DISTINCT room_id FROM segment)"
                )
            if added or legacy_raw:
                log.info(
                    "[聊天室] 未读游标迁移完成：新增 %d 个会话游标，旧 unread_chatroom %s",
                    added, "已清理" if legacy_raw else "不存在",
                )
        except Exception as exc:  # noqa: BLE001 - 迁移失败不能挡住启动
            log.warning("[聊天室] 未读游标迁移失败：%r", exc)

    def mark_read(
        self, room_id: str = "", message_id: str = "",
        scope_kind: str = "", all_rooms: bool = False,
    ) -> Dict[str, Any]:
        """推进会话已读游标（单调只增）：支持单会话按 message_id 或清空全部群聊。"""
        rid = str(room_id or "").strip()
        mid = str(message_id or "").strip()
        sk = str(scope_kind or "").strip()
        now = _now_str()
        with self.write() as conn:  # type: ignore[attr-defined]
            if all_rooms or (not rid and sk == "rooms"):
                rooms = [
                    str(r[0]) for r in conn.execute(
                        "SELECT room_id FROM room WHERE room_id NOT LIKE 'private\\_%' ESCAPE '\\'"
                        " UNION SELECT DISTINCT room_id FROM segment"
                        "  WHERE room_id NOT LIKE 'private\\_%' ESCAPE '\\'"
                    ).fetchall()
                ]
                updated = 0
                for r in rooms:
                    row = conn.execute(
                        "SELECT m.rowid, m.message_id, s.seq FROM message m"
                        " JOIN segment s ON s.segment_id = m.segment_id"
                        " WHERE m.room_id = ?"
                        "   AND COALESCE(m.voided, 0) = 0 AND COALESCE(s.voided, 0) = 0"
                        " ORDER BY m.rowid DESC LIMIT 1",
                        (r,),
                    ).fetchone()
                    if not row:
                        continue
                    if self._set_read_cursor(
                        conn, r, "room", int(row[0] or 0),
                        str(row[1] or ""), int(row[2] or 0), now,
                    ):
                        updated += 1
                return {"ok": True, "all_rooms": True, "updated": updated}
            if not rid:
                return {"ok": False, "error": "缺少会话标识"}
            kind = sk or ("peer" if rid.startswith("private_") else "room")
            if mid:
                row = conn.execute(
                    "SELECT m.rowid, m.message_id, s.seq FROM message m"
                    " JOIN segment s ON s.segment_id = m.segment_id"
                    " WHERE m.message_id = ? AND m.room_id = ? LIMIT 1",
                    (mid, rid),
                ).fetchone()
                if not row:
                    return {
                        "ok": True, "room_id": rid, "updated": False,
                        "reason": "message_not_found",
                    }
                cursor = (int(row[0] or 0), str(row[1] or ""), int(row[2] or 0))
            else:
                row = conn.execute(
                    "SELECT m.rowid, m.message_id, s.seq FROM message m"
                    " JOIN segment s ON s.segment_id = m.segment_id"
                    " WHERE m.room_id = ?"
                    "   AND COALESCE(m.voided, 0) = 0 AND COALESCE(s.voided, 0) = 0"
                    " ORDER BY m.rowid DESC LIMIT 1",
                    (rid,),
                ).fetchone()
                if not row:
                    return {
                        "ok": True, "room_id": rid, "updated": False,
                        "reason": "empty",
                    }
                cursor = (int(row[0] or 0), str(row[1] or ""), int(row[2] or 0))
            updated = self._set_read_cursor(
                conn, rid, kind, cursor[0], cursor[1], cursor[2], now
            )
            return {
                "ok": True, "room_id": rid, "updated": bool(updated),
                "cursor": {
                    "rowid": cursor[0],
                    "message_id": cursor[1],
                    "seq": cursor[2],
                },
            }

    def unread_overview(self) -> Dict[str, Any]:
        """返回所有会话当前未读数：``{room: {room_id: n}, peer: {pairKey: n}}``。"""
        rooms = [str(r.get("room_id") or "") for r in (self.list_rooms() or [])]  # type: ignore[attr-defined]
        threads = self.list_private_rooms() or []  # type: ignore[attr-defined]
        pairs: Dict[str, str] = {}
        with self.read() as conn:  # type: ignore[attr-defined]
            bot_map: Dict[str, str] = {}
            for r in conn.execute(
                "SELECT bot_id, member_id FROM member WHERE bot_id != ''"
            ).fetchall():
                bot_map.setdefault(str(r[0] or ""), str(r[1] or ""))
            for thread in threads:
                rid = str(thread.get("thread_id") or "")
                peer_bot = str(thread.get("peer_bot_id") or "")
                my_mid = str(thread.get("my_member_id") or "")
                if not rid or not my_mid:
                    continue
                peer_mid = bot_map.get(peer_bot, "")
                if peer_mid:
                    pairs[rid] = peer_mid + "::" + my_mid
            private_rooms = [
                str(r[0]) for r in conn.execute(
                    "SELECT DISTINCT room_id FROM segment"
                    " WHERE room_id LIKE 'private\\_%' ESCAPE '\\'"
                ).fetchall()
            ]
            convs = [rid for rid in dict.fromkeys(rooms + private_rooms) if rid]
            states = {
                str(r["room_id"]): r
                for r in conn.execute(
                    "SELECT room_id, last_read_rowid, last_read_message_id FROM read_state"
                ).fetchall()
            }
            room_counts: Dict[str, int] = {}
            peer_counts: Dict[str, int] = {}
            for rid in convs:
                row = states.get(rid)
                cursor = int(row["last_read_rowid"] or 0) if row else 0
                if row is not None and str(row["last_read_message_id"] or ""):
                    alive = conn.execute(
                        "SELECT 1 FROM message WHERE message_id = ? LIMIT 1",
                        (str(row["last_read_message_id"] or ""),),
                    ).fetchone()
                    if alive is None:
                        prev = conn.execute(
                            "SELECT COALESCE(MAX(rowid), 0) FROM message WHERE room_id = ? AND rowid < ?",
                            (rid, cursor),
                        ).fetchone()
                        cursor = int(prev[0] or 0) if prev else 0
                cnt = self._incoming_unread_count(conn, rid, cursor)
                if rid.startswith("private_"):
                    key = pairs.get(rid)
                    if key and cnt > 0:
                        peer_counts[key] = cnt
                elif cnt > 0:
                    room_counts[rid] = cnt
        return {"room": room_counts, "peer": peer_counts}

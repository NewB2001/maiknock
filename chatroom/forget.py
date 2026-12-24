# -*- coding: utf-8 -*-
"""麦麦聊天室 · 彻底遗忘（删除「我的角色」时联动清宿主数据）。

**为什么需要**（2026-11-27）：聊天室删角色只清自己的账本，宿主那边的通讯录名片、
聊天流、历史消息、长期记忆都还在 ⇒ 麦麦还记得一个"已经不存在"的角色 ⇒ 串台。
用户拍板：删角色 = 彻底遗忘，删不干净不如不删；共现段落（"鸣人和佐助钓鱼"）
一并删，不怕牵连。

**实现口径**（查过宿主源码，见 09-开发进度.md）：
1. **内容层**（A_memorix `paragraphs`/`entities`/`relations`）——**软删除**：
   `UPDATE is_deleted=1, deleted_at=..., deletion_reason=...`。
   宿主检索层有 69 处 `is_deleted` 过滤（FTS / BM25 / episode / fact），
   软删后即检索不到；这是宿主 `memory_delete_admin` 自己在用的机制。
   ⚠️ 2026-12-01 补：除别名 LIKE 外必须按 `source LIKE 'person_fact:<pid>%'`
   兜底 —— 画像事实段落大量是「他喜欢吃拉面」这种**不含人名**的第三人称，
   别名匹配必漏（备份库 14 行 person_fact 全中招）。
2. **画像层**（`person_identities`/`person_identity_aliases`/`person_profile_snapshots`/
   `person_profile_overrides`/`person_profile_alias_overrides`/
   `person_profile_refresh_queue`/`person_profile_active_persons`）——**物理删**：
   这些表没有 is_deleted 字段，只能 DELETE。aliases 有 ON DELETE CASCADE。
3. **身份/会话层**（MaiBot.db 的 `person_info`/`chat_sessions`/`mai_messages`）——**物理删**。
   ⚠️ 宿主每收到消息都会 `Person.register_person()` 重建名片（know_times=1），
   但重建的是**全新档案**（不继承旧昵称/know_counts）⇒ 只要记忆层已清，
   重建出来就是失忆的陌生人，效果=彻底遗忘。
4. **fact 账本 + episodes + 残渣**（2026-12-01 补，堵串台主通道）：
   `fact_claims`/`fact_evidence`/`fact_transitions` 物理删（无 is_deleted）；
   `episodes`/`episode_paragraphs`/`episode_rebuild_sources`/`external_memory_refs`
   连带清。同账号重建角色时 person_id 相同 ⇒ 残留 active claim 会被画像重建
   当「未确认事实」灌回新画像，这就是串台。删不干净不如不删。

**幂等**：全部用 `UPDATE ... WHERE is_deleted=0` / `DELETE WHERE ...`，
重复执行是空操作（0 行），不报错 ⇒ 两个 Bot 实例都触发也无害。

**失败处理**：**不抛异常吞掉**——每个库/每张表的失败都记进 errors 列表返回，
由调用方写 ledger.report_error（前端提示栏可见）+ 插件 logger。
"静默假装成功"是最不能接受的。
⚠️ 例外（2026-12-01）：**库文件不存在记 warning、不算失败** —— 没有库就说明这个
Bot 没有可忘的数据（新建但从未运行过），不是错误；按 error 报会让兜底提示栏
对一次正常删除持续飘假警。

**纯逻辑模块**：只依赖标准库 sqlite3 / pathlib ⇒ 可离线单测（传临时库路径）。
"""
from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 画像层要物理删的表（都没有 is_deleted 字段）
PROFILE_TABLES = (
    "person_identities",
    "person_identity_aliases",
    "person_profile_snapshots",
    "person_profile_overrides",
    "person_profile_alias_overrides",
    "person_profile_refresh_queue",
    "person_profile_active_persons",
)

#: 身份/会话层要物理删的表（主库）
IDENTITY_TABLES = (
    "person_info",
    "chat_sessions",
    "mai_messages",
)

#: 内容层要软删的表（都有 is_deleted/deleted_at，宿主检索认这个标记）
CONTENT_TABLES = ("paragraphs", "entities", "relations")

#: 会话级附属表（与宿主 `DELETE /api/chat/sessions/{sid}` 覆盖的一致）。
#: 停着的 Bot 走不了宿主 HTTP 路由 ⇒ 在这里按 session_id 直接删，补齐残渣。
SESSION_SCOPED_TABLES = (
    ("expressions", "session_id"),
    ("tool_records", "session_id"),
    ("statistics_message_hourly", "chat_id"),
    ("high_frequency_terms", "chat_id"),
    ("statistics_usage_hourly", "session_id"),
    ("maisaka_monitor_events", "session_id"),
)

#: 删除原因（写进 deletion_reason，方便事后审计）
DELETE_REASON = "chatroom:forget_role"


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, name: str) -> set:
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{name}")')}


def _placeholders(items: Sequence[str]) -> str:
    return ",".join(["?"] * len(items))


def _like_escape(value: str) -> str:
    """转义 LIKE 通配符（配合 ESCAPE '\\'）。"""
    return str(value).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_arg(value: str) -> str:
    return "%" + _like_escape(value) + "%"


def _soft_delete_content(
    conn: sqlite3.Connection,
    aliases: Sequence[str],
    reason: str,
    person_id: str = "",
) -> Dict[str, int]:
    """内容层软删：别名匹配 + person_fact source 兜底（含共现段落）。

    - paragraphs: `content LIKE '%别名%'` OR `source LIKE 'person_fact:<pid>%'`
    - entities:   `name IN (别名...)`
    - relations:  `subject/object` 命中别名
    返回 {表名: 软删条数}。
    """
    counts: Dict[str, int] = {}
    now = time.time()
    names = [str(a) for a in aliases if str(a).strip()]
    person_id = str(person_id or "").strip()
    if not names and not person_id:
        return counts

    if _table_exists(conn, "paragraphs"):
        cols = _columns(conn, "paragraphs")
        if {"is_deleted", "deleted_at"} <= cols:
            where_parts: List[str] = []
            para_args: List[Any] = []
            if names:
                # 共现段落一并删：content 命中任一别名即可（不怕牵连别人）
                like_clauses = " OR ".join(["content LIKE ? ESCAPE '\\'"] * len(names))
                where_parts.append(f"({like_clauses})")
                para_args.extend(_like_arg(name) for name in names)
            if person_id:
                # ⚠️ 画像事实大量是「他喜欢吃拉面」这种不含人名的段落，别名匹配必漏。
                #    文档早就承诺按 source 兜底，2026-12-01 补上真实现。
                where_parts.append("source LIKE ? ESCAPE '\\'")
                para_args.append("person_fact:" + _like_escape(person_id) + "%")
            sql = (
                f"UPDATE paragraphs SET is_deleted=1, deleted_at=?, "
                f"deletion_reason=? WHERE (is_deleted IS NULL OR is_deleted=0) "
                f"AND ({' OR '.join(where_parts)})"
            )
            cur = conn.execute(sql, [now, reason] + para_args)
            counts["paragraphs"] = int(cur.rowcount or 0)
        else:
            raise ValueError("paragraphs 缺 is_deleted/deleted_at 字段（宿主升级？）")

    if names:
        exact_marks = _placeholders(names)
        like_clauses_rel = " OR ".join(["subject LIKE ? ESCAPE '\\'"] * len(names))
        like_clauses_obj = " OR ".join(["object LIKE ? ESCAPE '\\'"] * len(names))
        like_args = [_like_arg(name) for name in names]

        if _table_exists(conn, "entities"):
            cols = _columns(conn, "entities")
            if {"is_deleted", "deleted_at"} <= cols:
                cur = conn.execute(
                    f"UPDATE entities SET is_deleted=1, deleted_at=? "
                    f"WHERE (is_deleted IS NULL OR is_deleted=0) AND name IN ({exact_marks})",
                    [now] + names,
                )
                counts["entities"] = int(cur.rowcount or 0)

        if _table_exists(conn, "relations"):
            cols = _columns(conn, "relations")
            if "is_deleted" in cols:
                cur = conn.execute(
                    f"UPDATE relations SET is_deleted=1, deleted_at=? "
                    f"WHERE (is_deleted IS NULL OR is_deleted=0) AND (({like_clauses_rel}) OR ({like_clauses_obj}))",
                    [now] + like_args + like_args,
                )
                counts["relations"] = int(cur.rowcount or 0)
            elif "is_inactive" in cols:
                # 老版本宿主只有 is_inactive，语义等价（检索不认它但是软标记）
                cur = conn.execute(
                    f"UPDATE relations SET is_inactive=1, inactive_since=? "
                    f"WHERE COALESCE(is_inactive,0)=0 AND (({like_clauses_rel}) OR ({like_clauses_obj}))",
                    [now] + like_args + like_args,
                )
                counts["relations"] = int(cur.rowcount or 0)
    return counts


def purge_fact_episode_residue(
    conn: sqlite3.Connection,
    *,
    person_ids: Sequence[str] = (),
    session_ids: Sequence[str] = (),
    reason: str = DELETE_REASON,
) -> Dict[str, int]:
    """清 fact 账本 + episodes + 残渣表（彻底遗忘 / 出厂重置共用）。

    顺序：软删 person_fact 段落 → 收集 claim_id → 删 evidence/transitions/claims
    → 删 episodes 及关联 → 清 rebuild/external 残渣。全部幂等，缺表跳过。
    """
    counts: Dict[str, int] = {}
    pids = [str(p).strip() for p in person_ids if str(p).strip()]
    sids = [str(s).strip() for s in session_ids if str(s).strip()]
    now = time.time()
    claim_ids: List[str] = []
    seen: set = set()

    def _add_claims(rows) -> None:
        for row in rows:
            cid = str(row[0] or "")
            if cid and cid not in seen:
                seen.add(cid)
                claim_ids.append(cid)

    # ① person_fact 段落（source 精确前缀，别名匹配覆盖不到）
    if pids and _table_exists(conn, "paragraphs"):
        cols = _columns(conn, "paragraphs")
        if {"is_deleted", "deleted_at"} <= cols:
            clause = " OR ".join(["source LIKE ?"] * len(pids))
            cur = conn.execute(
                f"UPDATE paragraphs SET is_deleted=1, deleted_at=?, deletion_reason=? "
                f"WHERE (is_deleted IS NULL OR is_deleted=0) AND ({clause})",
                [now, reason] + [f"person_fact:{p}%" for p in pids],
            )
            counts["person_fact_paragraphs"] = int(cur.rowcount or 0)

    # ①b 会话关联段落：覆盖 internal/owner 这类「非 webui 但事实在聊天室学到」的情况。
    #    只按 external_memory_refs（metadata 含 chat_id）的 paragraph_hash 精确删，
    #    不整段抹掉该人物的所有 person_fact —— 真 QQ 私聊里学到的事实不受影响。
    session_linked_pids: List[str] = []
    if sids and _table_exists(conn, "external_memory_refs"):
        meta_parts = []
        meta_args: List[Any] = []
        for sid in sids:
            meta_parts.append("metadata_json LIKE ?")
            meta_args.append(f'%"chat_id": "{sid}"%')
            meta_parts.append("metadata_json LIKE ?")
            meta_args.append(f'%"chat_id":"{sid}"%')
        rows = conn.execute(
            f"SELECT external_id, paragraph_hash FROM external_memory_refs "
            f"WHERE ({' OR '.join(meta_parts)})",
            meta_args,
        ).fetchall()
        if rows and _table_exists(conn, "paragraphs"):
            cols = _columns(conn, "paragraphs")
            if {"is_deleted", "deleted_at"} <= cols:
                for row in rows:
                    phash = str(row[1] or "")
                    eid = str(row[0] or "")
                    if phash:
                        cur = conn.execute(
                            "UPDATE paragraphs SET is_deleted=1, deleted_at=?, deletion_reason=? "
                            "WHERE hash=? AND (is_deleted IS NULL OR is_deleted=0)",
                            (now, reason, phash),
                        )
                        counts["session_linked_paragraphs"] = int(
                            counts.get("session_linked_paragraphs", 0) + (cur.rowcount or 0)
                        )
                        # 直接按 paragraph_hash 收 claim，不依赖 deletion_reason 一致
                        if _table_exists(conn, "fact_evidence"):
                            for crow in conn.execute(
                                "SELECT DISTINCT claim_id FROM fact_evidence "
                                "WHERE evidence_id=?",
                                (phash,),
                            ):
                                cid = str(crow[0] or "")
                                if cid and cid not in seen:
                                    seen.add(cid)
                                    claim_ids.append(cid)
                    # person_fact:<pid>:... → 记下 pid，供 rebuild 残渣清理
                    if eid.startswith("person_fact:"):
                        parts = eid.split(":")
                        if len(parts) >= 2 and parts[1]:
                            session_linked_pids.append(parts[1])
        # rebuild 队列按会话关联人物清（只清队列，不整人物删）
        if session_linked_pids and _table_exists(conn, "episode_rebuild_sources"):
            for pid in dict.fromkeys(session_linked_pids):
                cur = conn.execute(
                    "DELETE FROM episode_rebuild_sources WHERE source LIKE ?",
                    (f"person_fact:{pid}%",),
                )
                counts["episode_rebuild_sources"] = int(
                    counts.get("episode_rebuild_sources", 0) + (cur.rowcount or 0)
                )

    # ② 收集要删的 claim_id（person/chat scope + 证据指向本轮已软删段落）
    if _table_exists(conn, "fact_claims"):
        if pids:
            _add_claims(conn.execute(
                f"SELECT claim_id FROM fact_claims WHERE scope_type='person' "
                f"AND scope_id IN ({_placeholders(pids)})",
                pids,
            ))
        if sids:
            _add_claims(conn.execute(
                f"SELECT claim_id FROM fact_claims WHERE scope_type='chat' "
                f"AND scope_id IN ({_placeholders(sids)})",
                sids,
            ))
    if _table_exists(conn, "fact_evidence"):
        # 证据指向本轮已软删段落（含别名软删的共现段落）
        if _table_exists(conn, "paragraphs"):
            _add_claims(conn.execute(
                "SELECT DISTINCT fe.claim_id FROM fact_evidence fe "
                "JOIN paragraphs p ON p.hash = fe.evidence_id "
                "WHERE fe.evidence_type='paragraph' AND p.is_deleted=1 "
                "AND p.deletion_reason=?",
                (reason,),
            ))
        for pid in pids:
            _add_claims(conn.execute(
                "SELECT DISTINCT claim_id FROM fact_evidence "
                "WHERE evidence_id LIKE ?",
                (f"person_fact:{pid}%",),
            ))
        for sid in sids:
            _add_claims(conn.execute(
                "SELECT DISTINCT claim_id FROM fact_evidence WHERE evidence_id LIKE ?",
                (f"%{sid}%",),
            ))

    # ③ fact 账本物理删（无 is_deleted 字段）；evidence 有 CASCADE 但显式删更稳
    #    （SQLite 默认 foreign_keys=OFF，CASCADE 不一定触发）
    if claim_ids:
        ph = _placeholders(claim_ids)
        if _table_exists(conn, "fact_evidence"):
            cur = conn.execute(
                f"DELETE FROM fact_evidence WHERE claim_id IN ({ph})", claim_ids
            )
            counts["fact_evidence"] = int(cur.rowcount or 0)
        if _table_exists(conn, "fact_transitions"):
            cur = conn.execute(
                f"DELETE FROM fact_transitions WHERE old_claim_id IN ({ph}) "
                f"OR new_claim_id IN ({ph})",
                claim_ids + claim_ids,
            )
            counts["fact_transitions"] = int(cur.rowcount or 0)
        if _table_exists(conn, "fact_claims"):
            cur = conn.execute(
                f"DELETE FROM fact_claims WHERE claim_id IN ({ph})", claim_ids
            )
            counts["fact_claims"] = int(cur.rowcount or 0)

    # ④ episodes（source 命中会话/person_fact，或关联段落本轮已软删）
    if _table_exists(conn, "episodes"):
        where_parts = []
        ep_args: List[Any] = []
        if sids:
            where_parts.append(" OR ".join(["source LIKE ?"] * len(sids)))
            ep_args.extend(f"%:{s}%" for s in sids)
        if pids:
            where_parts.append(" OR ".join(["source LIKE ?"] * len(pids)))
            ep_args.extend(f"person_fact:{p}%" for p in pids)
        if _table_exists(conn, "episode_paragraphs") and _table_exists(conn, "paragraphs"):
            where_parts.append(
                "episode_id IN (SELECT ep.episode_id FROM episode_paragraphs ep "
                "JOIN paragraphs p ON p.hash=ep.paragraph_hash "
                "WHERE p.is_deleted=1 AND p.deletion_reason=?)"
            )
            ep_args.append(reason)
        if where_parts:
            cur = conn.execute(
                f"DELETE FROM episodes WHERE {' OR '.join(where_parts)}", ep_args
            )
            counts["episodes"] = int(cur.rowcount or 0)
        if _table_exists(conn, "episode_paragraphs"):
            cur = conn.execute(
                "DELETE FROM episode_paragraphs WHERE episode_id NOT IN "
                "(SELECT episode_id FROM episodes)"
            )
            counts["episode_paragraphs"] = int(cur.rowcount or 0)

    # ⑤ 残渣表
    if _table_exists(conn, "episode_rebuild_sources"):
        where_parts = []
        rb_args: List[Any] = []
        if sids:
            where_parts.append(" OR ".join(["source LIKE ?"] * len(sids)))
            rb_args.extend(f"%:{s}%" for s in sids)
        if pids:
            where_parts.append(" OR ".join(["source LIKE ?"] * len(pids)))
            rb_args.extend(f"person_fact:{p}%" for p in pids)
        if where_parts:
            cur = conn.execute(
                f"DELETE FROM episode_rebuild_sources WHERE {' OR '.join(where_parts)}",
                rb_args,
            )
            counts["episode_rebuild_sources"] = int(cur.rowcount or 0)

    if _table_exists(conn, "external_memory_refs"):
        where_parts = []
        ex_args: List[Any] = []
        if pids:
            where_parts.append(" OR ".join(["external_id LIKE ?"] * len(pids)))
            ex_args.extend(f"person_fact:{p}%" for p in pids)
            where_parts.append(" OR ".join(["metadata_json LIKE ?"] * len(pids)))
            ex_args.extend(f'%"person_id": "{p}"%' for p in pids)
        if sids:
            where_parts.append(" OR ".join(["metadata_json LIKE ?"] * len(sids)))
            ex_args.extend(f'%"chat_id": "{s}"%' for s in sids)
        if _table_exists(conn, "paragraphs"):
            where_parts.append(
                "paragraph_hash IN (SELECT hash FROM paragraphs "
                "WHERE is_deleted=1 AND deletion_reason=?)"
            )
            ex_args.append(reason)
        if where_parts:
            cur = conn.execute(
                f"DELETE FROM external_memory_refs WHERE {' OR '.join(where_parts)}",
                ex_args,
            )
            counts["external_memory_refs"] = int(cur.rowcount or 0)

    # person_entity_links：当前 schema 可能不存在，防御性清理
    if pids and _table_exists(conn, "person_entity_links"):
        cols = _columns(conn, "person_entity_links")
        if "person_id" in cols:
            cur = conn.execute(
                f"DELETE FROM person_entity_links WHERE person_id IN ({_placeholders(pids)})",
                pids,
            )
            counts["person_entity_links"] = int(cur.rowcount or 0)

    return counts


def _delete_profile(conn: sqlite3.Connection, person_id: str) -> Dict[str, int]:
    """画像层物理删（表无软删字段）。aliases 由外键 CASCADE，但显式删更稳。"""
    counts: Dict[str, int] = {}
    if not person_id:
        return counts
    for table in PROFILE_TABLES:
        if not _table_exists(conn, table):
            continue
        cols = _columns(conn, table)
        key = "person_id" if "person_id" in cols else ""
        if not key:
            continue  # 表结构变了，跳过并让上层报告（不要瞎删）
        cur = conn.execute(f'DELETE FROM "{table}" WHERE person_id=?', (person_id,))
        counts[table] = int(cur.rowcount or 0)
    return counts


def _delete_identity(
    conn: sqlite3.Connection,
    *,
    person_id: str,
    user_id: str,
    session_id: str,
) -> Dict[str, int]:
    """身份/会话层物理删（MaiBot.db）。按 id/user_id/session_id 精确匹配。"""
    counts: Dict[str, int] = {}
    for table in IDENTITY_TABLES:
        if not _table_exists(conn, table):
            continue
        cols = _columns(conn, table)
        if table == "person_info" and "person_id" in cols:
            cur = conn.execute("DELETE FROM person_info WHERE person_id=?", (person_id,))
            counts[table] = int(cur.rowcount or 0)
        elif table == "chat_sessions" and "session_id" in cols:
            cur = conn.execute("DELETE FROM chat_sessions WHERE session_id=?", (session_id,))
            counts[table] = int(cur.rowcount or 0)
        elif table == "mai_messages" and "user_id" in cols:
            cur = conn.execute("DELETE FROM mai_messages WHERE user_id=?", (user_id,))
            counts[table] = int(cur.rowcount or 0)
    # ⚠️ 会话级附属表（2026-12-01 补）：宿主「删聊天流」路由会清这几张表，但它要求
    #    **Bot 在运行**；停着的 Bot 走不了 HTTP ⇒ 只能在这里按 session_id 直接删，
    #    否则「彻底遗忘」在停着的 Bot 上会留残渣（用户口径：删不干净不如不删）。
    if session_id:
        for table, col in SESSION_SCOPED_TABLES:
            if not _table_exists(conn, table):
                continue
            if col not in _columns(conn, table):
                continue
            cur = conn.execute(f'DELETE FROM "{table}" WHERE "{col}"=?', (session_id,))
            counts[table] = int(cur.rowcount or 0)
    return counts


def forget_account(
    *,
    memory_db: Path,
    main_db: Path,
    person_id: str,
    user_id: str,
    session_id: str,
    aliases: Sequence[str],
    reason: str = DELETE_REASON,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """对一个 Bot 实例的两张库执行彻底遗忘。

    :param memory_db: a-memorix/metadata.db 路径（可能不存在 ⇒ 记 warning 跳过）
    :param main_db: MaiBot.db 路径
    :param aliases: 该角色的所有已知称呼（鸣人/路飞/历史昵称）
    :param dry_run: True = 只算命中数不提交（预览用）
    :returns: {"ok": bool, "counts": {...}, "errors": [str], "warnings": [str]}
    """
    result: Dict[str, Any] = {
        "ok": True, "counts": {}, "errors": [], "warnings": [],
        "memory_db": str(memory_db), "main_db": str(main_db),
    }

    def _open(path: Path, result: Dict[str, Any]) -> Optional[sqlite3.Connection]:
        if not path.is_file():
            # ⚠️ 库文件不存在 = **这个 Bot 本来就没有可忘的东西**（例如新建但从未
            #    运行过的实例，data/ 下两张库都没有）⇒ 属于「无事可做」，记 warning。
            #    原来按 error 报 ⇒ 删一个角色就飘「彻底遗忘失败」的假警（2026-12-01
            #    用户实测：兜底提示栏一直报错，其实一号那边已删干净）。
            result["warnings"].append(f"库文件不存在（跳过，无数据可忘）：{path}")
            return None
        try:
            conn = sqlite3.connect(str(path), timeout=5.0)
            conn.row_factory = sqlite3.Row
            return conn
        except sqlite3.Error as exc:
            result["errors"].append(f"打开库失败 {path}: {exc}")
            return None

    # ① 长期记忆库：内容层软删 + 画像层物理删 + fact/episode/残渣
    conn = _open(memory_db, result)
    if conn is not None:
        try:
            result["counts"]["memory"] = _soft_delete_content(
                conn, aliases, reason, person_id=person_id
            )
            result["counts"]["profile"] = _delete_profile(conn, person_id)
            result["counts"]["fact_episode"] = purge_fact_episode_residue(
                conn,
                person_ids=[person_id] if person_id else (),
                session_ids=[session_id] if session_id else (),
                reason=reason,
            )
            if dry_run:
                conn.rollback()
            else:
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"记忆库清理失败 {memory_db}: {type(exc).__name__}: {exc}")
            conn.rollback()
        finally:
            conn.close()

    # ② 主库：身份/会话物理删
    conn = _open(main_db, result)
    if conn is not None:
        try:
            result["counts"]["identity"] = _delete_identity(
                conn, person_id=person_id, user_id=user_id, session_id=session_id
            )
            if dry_run:
                conn.rollback()
            else:
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"主库清理失败 {main_db}: {type(exc).__name__}: {exc}")
            conn.rollback()
        finally:
            conn.close()

    result["ok"] = not result["errors"]
    return result


def collect_aliases(
    *,
    memory_db: Path,
    main_db: Path,
    person_id: str,
    user_id: str,
    extra_aliases: Sequence[str] = (),
) -> tuple:
    """从宿主两库里收集这个人的所有已知称呼（昵称/群名片/历史名）。

    删角色时要把「鸣人/路飞/曾用名」全捞出来，内容层软删才能按所有别名匹配，
    避免改过名的旧痕迹漏网。返回 ``(aliases, errors)``，**不抛异常**。
    """
    found: List[str] = [str(x).strip() for x in extra_aliases if str(x).strip()]
    errors: List[str] = []

    def _add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in found:
            found.append(text)

    if main_db.is_file():
        try:
            conn = sqlite3.connect(str(main_db), timeout=5.0)
            try:
                # ⚠️ 列名按实际表结构来：真库 MaiBot.db 的 mai_messages/person_info
                #    未必有 user_cardname（实测 2026-11-27 副本验证撞到），硬写会
                #    整段查询失败 ⇒ 别名只收到一个，漏掉历史称呼。按列存在性拼 SQL。
                for table, where in (
                    ("mai_messages", "user_id=?"),
                    ("person_info", "person_id=? OR user_id=?"),
                ):
                    if not _table_exists(conn, table):
                        continue
                    cols = _columns(conn, table)
                    fields = [f for f in ("user_nickname", "user_cardname") if f in cols]
                    if not fields:
                        continue
                    args = (user_id,) if table == "mai_messages" else (person_id, user_id)
                    for row in conn.execute(
                        f"SELECT {', '.join(fields)} FROM {table} WHERE {where}", args
                    ):
                        for value in row:
                            _add(value)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            errors.append(f"读主库别名失败 {main_db}: {exc}")

    if memory_db.is_file():
        try:
            conn = sqlite3.connect(str(memory_db), timeout=5.0)
            try:
                if _table_exists(conn, "person_identity_aliases"):
                    for row in conn.execute(
                        "SELECT DISTINCT alias FROM person_identity_aliases WHERE person_id=?",
                        (person_id,),
                    ):
                        _add(row[0])
                if _table_exists(conn, "person_identities"):
                    row = conn.execute(
                        "SELECT canonical_name FROM person_identities WHERE person_id=?",
                        (person_id,),
                    ).fetchone()
                    if row:
                        _add(row[0])
            finally:
                conn.close()
        except sqlite3.Error as exc:
            errors.append(f"读记忆库别名失败 {memory_db}: {exc}")

    return found, errors


def forget_account_all(
    *,
    workspace: Path,
    bot_dirs: Sequence[Path],
    person_id: str,
    user_id: str,
    session_id: str,
    aliases: Sequence[str],
    reason: str = DELETE_REASON,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """遍历所有 Bot 工作目录，对每个实例的两张库执行遗忘。

    `bot_dirs` 由调用方从 hostinfo.read_bots() + bot_working_dir() 算好传入
    （保持本模块纯逻辑、可离线单测）。
    """
    out: Dict[str, Any] = {
        "ok": True, "instances": [], "errors": [], "warnings": [], "dry_run": dry_run,
    }
    dirs = list(bot_dirs) or [workspace]
    for index, work in enumerate(dirs):
        work = Path(work)
        one = forget_account(
            memory_db=work / "data" / "a-memorix" / "metadata" / "metadata.db",
            main_db=work / "data" / "MaiBot.db",
            person_id=person_id, user_id=user_id, session_id=session_id,
            aliases=aliases, reason=reason, dry_run=dry_run,
        )
        out["instances"].append({"index": index, "work_dir": str(work), **one})
        out["errors"].extend(one["errors"])
        out["warnings"].extend(one["warnings"])
    out["ok"] = not out["errors"]
    return out

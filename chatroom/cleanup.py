# -*- coding: utf-8 -*-
"""麦麦聊天室 · 按 Bot 清理数据（回到「没进过聊天室」的状态）。

设计口径（2026-11-30 用户拍板）：
- **以 Bot 为中心**：一次清掉某个 Bot 在聊天室留下的**全部**数据 —— 所有房间的
  发言 / 投递 / 该 Bot 名下的私聊线程 / 错误报告 / 宿主会话消息 / 会话记忆；
  不是「按房间清一个 Bot」那种会留尾巴的粒度。
- **房间时间线不拆**：我方角色的台词、旁白、其他 Bot 的发言一律保留 —— 删了
  会把房间的时间线打断，连累别的 Bot（用户明确要求「别误伤」）。
- **按会话精确清记忆**：软删聊天室 session 的段落 / 摘要 / Episode / checkpoint；
  **2026-12-01 起按「出厂重置」升级**：聊天室人物（platform=webui）画像、fact 账本、
  episodes、person_fact 段落一并清 —— 串台主通道就是残留 claim 被画像重建灌回。
  真实 QQ 群友（platform=qq 等）画像/事实仍不动，按 person_id 精确区分。
- **不跨 Bot 清记忆**：只清**目标 Bot 自己工作目录**下的主库 / 记忆库；
  别的 Bot 记得它说过什么属于别的 Bot 的记忆，动它就算误伤（报告里如实提示）。
- **备份先行（2026-12-06 暂时封存）**：三个库全部用 sqlite backup API 在线备份成功才动手；
  任一库失败只回滚该库，错误进报告，绝不静默假装成功。
  ⚠️ 用户 2026-12-06 要求暂时禁用「重置数据」的备份功能：三处备份点
  （execute_cleanup 的库备份 / reset_timeline 的时间线复制 / forget_schedules
  的日程 JSON 复制）都用 `if False:` 关掉，恢复时把三处 False 改回 True 即可。
  封存期间重置不产生任何备份，删除动作不可回滚。
- **日程孤儿**（2026-12-04）：桌宠待办存在 ``data/schedules/<session_id>.json``，
  与聊天流是两套存储；删会话不会带走它，房间/成员先删后连 sid 都反推不出来。
  清理时按「指定会话 + 主库/账本都认不出的孤儿」删，删前备份 JSON，失败不静默。
- **幂等**：全部 DELETE / UPDATE WHERE ...，重复执行 0 行不报错。

本模块**纯逻辑**（只依赖标准库 sqlite3 / pathlib / hashlib），可离线单测：
所有路径由调用方传入，不碰 maibot_sdk、不碰插件状态。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import time
import urllib.error
import uuid
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

from .forget import purge_fact_episode_residue
from .mediastore import gc_unreferenced_media

_log = logging.getLogger("plugin.maiknock.webui_companion")

DELETE_REASON = "chatroom:cleanup_bot"

#: 记忆库里要软删的内容层表（都是宿主检索认 is_deleted 的表）
MEMORY_CONTENT_TABLES = ("paragraphs", "entities", "relations")
#: 画像层：聊天室人物（platform=webui）清，真实群友（qq 等）不动。
#: 2026-12-01 起「重置数据」= 出厂重置 —— 残留 claim 是串台主通道。

#: 宿主 DELETE /api/chat/sessions/{sid} **覆盖不到**的表 —— 只在补刀阶段删。
#: 其余表（mai_messages / chat_sessions / tool_records / expressions /
#: statistics_message_hourly / high_frequency_terms / jargon_*）全交给宿主路由，
#: 它还会清 chat_manager / heartflow 的内存缓存，避免 300 秒定时保存写回。
MAIN_SESSION_TABLES = ("maisaka_monitor_events",)

#: 宿主 `DELETE /api/chat/sessions/{sid}` 覆盖的会话级表（表名/键名与真库一致）。
#: ⚠️ 只在「Bot 没在运行、宿主接口用不了」时用来直连补删（2026-12-01）：
#:    宿主接口要求 Bot 在线（否则 503「此 Bot 未运行或尚未就绪」），
#:    而「重置数据」的承诺是删干净 ⇒ 没进程在跑时没有内存缓存可写回，直删是安全的。
HOST_SESSION_TABLES = (
    ("mai_messages", "session_id"),
    ("expressions", "session_id"),
    ("tool_records", "session_id"),
    ("statistics_message_hourly", "chat_id"),
    ("high_frequency_terms", "chat_id"),
    ("chat_sessions", "session_id"),
)

#: 剧情时间线：按 Bot 实例存的插件状态（ctx.paths.data_dir 下）。
#: 「重置数据」必须连它一起清 —— 否则删完聊天记录后虚构时间仍在，
#: query_memory 会继续查未来空窗并空转（2026-11-30 补丁 10 的触发条件）。
#: 2026-11-30 按流隔离：timelines/ 下一流一文件（tl_<hash>.json）；
#: 旧的全局 timeline.json 已被插件弃用（改名 .pre-multistream.bak 留档），
#: 清理时两处一起扫，把升级前的残留也兜住。
TIMELINE_RELATIVE_PATH = Path("data") / "plugins" / "maiknock.webui_companion" / "timeline.json"
TIMELINE_DIR_RELATIVE = TIMELINE_RELATIVE_PATH.parent / "timelines"


def _peek_timeline_file(path: Path, legacy: bool) -> Dict[str, Any]:
    """只读探一个账本文件：是否处于默认态（偏移 0 + 无叙事 + 无声明）。"""
    info: Dict[str, Any] = {"path": str(path), "legacy": legacy, "default": True}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        info["offset_sec"] = float(raw.get("offset_sec") or 0.0)
        info["narrative"] = str(raw.get("narrative") or "")
        info["declaration"] = str(raw.get("declaration") or "")
        info["default"] = (
            info["offset_sec"] == 0.0
            and not info["narrative"]
            and not info["declaration"]
        )
    except (OSError, ValueError, TypeError) as exc:
        info["error"] = str(exc)
        info["default"] = False
    return info


def preview_timeline(bot_work_dir: Path) -> Dict[str, Any]:
    """只读：报告这个 Bot 的剧情时间线状态（旧全局文件 + 各流账本一起扫）。"""
    root = Path(bot_work_dir)
    legacy_path = root / TIMELINE_RELATIVE_PATH
    files: List[Dict[str, Any]] = []
    if legacy_path.is_file():
        files.append(_peek_timeline_file(legacy_path, legacy=True))
    streams_dir = root / TIMELINE_DIR_RELATIVE
    if streams_dir.is_dir():
        for path in sorted(streams_dir.glob("tl_*.json")):
            files.append(_peek_timeline_file(path, legacy=False))
    non_default = [f for f in files if f.get("default") is False]
    return {
        "exists": bool(files),
        "path": str(legacy_path),
        "streams": len(files),
        "non_default": len(non_default),
        "default": not non_default,
        "files": files,
    }


def reset_timeline(bot_work_dir: Path, backup_dir: Path) -> Dict[str, Any]:
    """清空这个 Bot 的剧情时间线（旧全局文件 + 全部按流账本）。

    2026-11-30 按流隔离 ⇒ 「重置」= 把非默认的账本文件**删除**
    （文件不存在 = 时间线关闭，比写回默认态更干净）。
    全部都已是默认态 ⇒ 无事可做（reset=False）。

    ⚠️ 2026-12-06 暂时封存备份功能：原先的「先整份复制到 backup_dir 再删」已停用，
    现在直接删。恢复时把循环里的 `if False:` 改回 True，并把 backup_dir.mkdir
    那段 try/except 搬回循环之前即可。
    """
    root = Path(bot_work_dir)
    out: Dict[str, Any] = {
        "ok": True,
        "reset": False,
        "path": str(root / TIMELINE_RELATIVE_PATH),
        "streams": 0,
        "removed": 0,
    }
    info = preview_timeline(root)
    out["streams"] = int(info.get("streams") or 0)
    targets = [Path(f["path"]) for f in info.get("files", []) if f.get("default") is False]
    if not targets:
        return out
    stamp = time.strftime("%Y%m%d_%H%M%S")
    errors: List[str] = []
    removed = 0
    for path in targets:
        try:
            # ⚠️ 2026-12-06 用户要求：暂时封存「重置数据」的备份功能。
            #    时间线账本的「复制到 backup_dir」已停用（if False），
            #    恢复时把 False 改回 True 即可。
            if False:
                backup_dir.mkdir(parents=True, exist_ok=True)
                backup = backup_dir / f"timeline_{stamp}_{path.name}"
                shutil.copy2(path, backup)
            path.unlink()
            removed += 1
        except OSError as exc:
            errors.append(f"{path.name}：{exc}")
    out["reset"] = removed > 0
    out["removed"] = removed
    if errors:
        out["ok"] = False
        out["error"] = "重置剧情时间线部分失败：" + "；".join(errors)
    return out


def forget_timelines(bot_dirs: Sequence[Path], sessions: Sequence[str]) -> Dict[str, Any]:
    """按会话 id 删对应的时间线账本文件（删房间/删角色时随宿主会话一起清）。

    2026-11-30 按流隔离后，每个聊天流的剧情时间线存放在
    ``timelines/tl_<sha256(session_id)[:12]>.json``。宿主会话删掉后若不跟着删，
    就是死账本（孤儿数据）——键算法与 plugin.py 的 ``_timeline_key`` 完全一致。
    文件不存在⇒跳过；删除失败⇒记 error 不抛（调用方把 ok=False 报给前端）。
    """
    out: Dict[str, Any] = {"ok": True, "removed": [], "errors": []}
    keys: Set[str] = set()
    for sid in sessions or []:
        sid = str(sid or "").strip()
        if sid:
            keys.add(hashlib.sha256(sid.encode("utf-8")).hexdigest()[:12])
    if not keys:
        return out
    for work in bot_dirs or []:
        stream_dir = Path(work) / TIMELINE_DIR_RELATIVE
        if not stream_dir.is_dir():
            continue
        for key in sorted(keys):
            path = stream_dir / f"tl_{key}.json"
            if not path.is_file():
                continue
            try:
                path.unlink()
                out["removed"].append(str(path))
            except OSError as exc:
                out["errors"].append(f"{path.name}：{exc}")
    if out["errors"]:
        out["ok"] = False
    return out


# ---------------------------------------------------------------------------
# 基础小工具（与 forget.py 同口径，但独立实现以免模块间耦合）
# ---------------------------------------------------------------------------

def _ro_uri(path: Path) -> str:
    """Windows 上必须 as_uri()，手拼 file: 少一个斜杠会变相对路径（实测坑）。"""
    return path.resolve().as_uri() + "?mode=ro"


def _connect(path: Path, readonly: bool = True, timeout: float = 5.0) -> sqlite3.Connection:
    if readonly:
        return sqlite3.connect(_ro_uri(path), uri=True, timeout=timeout)
    return sqlite3.connect(str(path), timeout=timeout)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _columns(conn: sqlite3.Connection, name: str) -> Set[str]:
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{name}")')}


def _count(conn: sqlite3.Connection, table: str, where: str, args: Sequence[Any]) -> int:
    if not _table_exists(conn, table):
        return 0
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", args).fetchone()[0])
    except sqlite3.Error:
        return 0


def _placeholders(values: Sequence[Any]) -> str:
    return ",".join("?" for _ in values)


def _session_of_group(room_id: str) -> str:
    return hashlib.md5(f"webui_webui_virtual_group_{room_id}".encode()).hexdigest()


def _session_of_private(account: str) -> str:
    return hashlib.md5(f"webui_{account}_private".encode()).hexdigest()


# ---------------------------------------------------------------------------
# 桌宠日程 JSON（2026-12-04）：独立存储，删聊天流不会带走 ⇒ 必须显式清
# ---------------------------------------------------------------------------

def live_sessions_from_sources(
    ledger_path: Path,
    bot_dirs: Sequence[Path],
) -> Set[str]:
    """仍在使用的 session_id = 各 Bot 主库 chat_sessions ∪ 聊天室账本推算值。

    读库失败一律抛错，由调用方记 error 并**跳过**日程清理 —— 绝不能把「读不到」
    当成「没有 live session」，否则会把全部日程当孤儿删光。
    """
    live: Set[str] = set()
    for work in bot_dirs or []:
        db = Path(work) / "data" / "MaiBot.db"
        if not db.is_file():
            continue
        con = _connect(db)
        try:
            if _table_exists(con, "chat_sessions"):
                for (sid,) in con.execute("SELECT DISTINCT session_id FROM chat_sessions"):
                    if sid:
                        live.add(str(sid))
        finally:
            con.close()
    ledger = Path(ledger_path) if ledger_path else None
    if ledger is not None and ledger.is_file():
        con = _connect(ledger)
        try:
            if _table_exists(con, "room"):
                for (rid,) in con.execute("SELECT room_id FROM room"):
                    if rid:
                        live.add(_session_of_group(str(rid)))
            if _table_exists(con, "message"):
                for (rid,) in con.execute("SELECT DISTINCT room_id FROM message"):
                    if rid:
                        live.add(_session_of_group(str(rid)))
            if _table_exists(con, "member"):
                for (acct,) in con.execute(
                    "SELECT account FROM member WHERE kind='user_role' AND account != ''"
                ):
                    if acct:
                        live.add(_session_of_private(str(acct)))
        finally:
            con.close()
    return live


def forget_schedules(
    bot_dirs: Sequence[Path],
    sessions: Sequence[str] = (),
    live_sessions: Optional[Sequence[str]] = None,
    *,
    backup_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """删桌宠日程 JSON：指定会话 + 主库/账本都查不到的孤儿文件。

    ``data/schedules/<session_id>.json`` 是桌宠待办的独立存储，删聊天流不会带走它。
    删除条件（满足其一）：
      1. 文件名（即 session_id）在 ``sessions`` 里 —— 本次操作明确要删的流；
      2. ``live_sessions`` 非空且文件名不在其中 —— 无人认领的孤儿。
    ``live_sessions`` 为空时只删第 1 类（保守，防误删全部日程）。
    ⚠️ ``live_sessions`` 应由调用方从 ``live_sessions_from_sources()`` 取；
       读库失败就地报错，不在这里吞。
    """
    out: Dict[str, Any] = {
        "ok": True, "removed": [], "errors": [], "dry_run": bool(dry_run),
    }
    targets = {str(s).strip() for s in (sessions or []) if str(s).strip()}
    live = {str(s).strip() for s in (live_sessions or []) if str(s).strip()}
    if not targets and not live:
        out["ok"] = False
        out["errors"].append("缺少目标会话与有效会话清单，跳过日程清理（防误删）")
        return out

    backed = 0
    for work in bot_dirs or []:
        schedules_dir = Path(work) / "data" / "schedules"
        if not schedules_dir.is_dir():
            continue
        for path in sorted(schedules_dir.glob("*.json")):
            sid = path.stem
            if sid not in targets and not (live and sid not in live):
                continue
            try:
                # ⚠️ 2026-12-06 用户要求：暂时封存「重置数据」的备份功能。
                #    日程 JSON 的「复制到 backup_dir 再删」已停用（if False），
                #    恢复时把 False 改回 True 即可。
                if False:
                    if backup_dir is not None and not dry_run:
                        Path(backup_dir).mkdir(parents=True, exist_ok=True)
                        shutil.copy2(path, Path(backup_dir) / path.name)
                        backed += 1
                if not dry_run:
                    path.unlink()
                out["removed"].append(str(path))
            except OSError as exc:
                out["errors"].append(f"删除日程失败 {path.name}：{exc}")
    out["count"] = len(out["removed"])
    out["backed_up"] = backed
    if out["errors"]:
        out["ok"] = False
    return out


# ---------------------------------------------------------------------------
# 目标解析（账本反查，不依赖 service 的内存状态）
# ---------------------------------------------------------------------------

def _private_other_member(room_id: str, member_ids: Sequence[str]) -> str:
    """私聊线程 id ``private_<对方member_id>_<我方member_id>`` 里，取「目标之外」那一侧。"""
    rid = str(room_id or "")
    if not rid.startswith("private_"):
        return ""
    for mid in member_ids or ():
        mid = str(mid or "")
        if not mid:
            continue
        prefix = f"private_{mid}_"
        if rid.startswith(prefix) and len(rid) > len(prefix):
            return rid[len(prefix):]
    for mid in member_ids or ():
        mid = str(mid or "")
        if not mid:
            continue
        suffix = f"_{mid}"
        if rid.endswith(suffix) and len(rid) > len("private_") + len(suffix):
            return rid[len("private_"):-len(suffix)]
    return ""


def resolve_target(
    ledger_path: Path, bot_id: str, member_id: str = ""
) -> Dict[str, Any]:
    """从共享账本反查「这个 Bot 在聊天室的全部身份与活动范围」。

    返回 ``{ok, bot_id, member_ids, room_ids, private_rooms, my_accounts,
    sessions, errors}``。全部只读。
    """
    out: Dict[str, Any] = {
        "ok": True, "bot_id": str(bot_id or ""), "member_ids": [],
        "room_ids": [], "private_rooms": [], "my_accounts": [],
        "sessions": [], "errors": [],
    }
    if not out["bot_id"]:
        out["ok"] = False
        out["errors"].append("缺少 bot_id")
        return out
    if not ledger_path.is_file():
        out["ok"] = False
        out["errors"].append(f"账本不存在：{ledger_path}")
        return out

    try:
        conn = _connect(ledger_path)
    except sqlite3.Error as exc:
        out["ok"] = False
        out["errors"].append(f"打开账本失败：{exc}")
        return out
    try:
        # ① Bot 在账本里的所有 member_id（同名 bot_id 可能残留多条历史记录）
        member_ids: List[str] = []
        if _table_exists(conn, "member"):
            rows = conn.execute(
                "SELECT member_id FROM member WHERE kind='bot' AND bot_id=?",
                (out["bot_id"],),
            ).fetchall()
            member_ids = [str(r[0]) for r in rows]
        if member_id and member_id not in member_ids:
            member_ids.append(str(member_id))
        out["member_ids"] = member_ids

        # ② 房间范围：member 表关联 + 投递 + 发言的并集
        room_ids: Set[str] = set()
        if member_ids:
            ph = _placeholders(member_ids)
            for table, col in (("room_member", "member_id"), ("message", "speaker_member_id")):
                if _table_exists(conn, table):
                    for r in conn.execute(
                        f"SELECT DISTINCT room_id FROM {table} WHERE {col} IN ({ph})",
                        member_ids,
                    ):
                        room_ids.add(str(r[0]))
        if _table_exists(conn, "delivery"):
            for r in conn.execute(
                "SELECT DISTINCT room_id FROM delivery WHERE target_bot_id=?", (out["bot_id"],)
            ):
                room_ids.add(str(r[0]))

        # ②b 私聊线程按 room_id 命名兜底：
        #    room_id = private_<对方member_id>_<我方member_id>。
        #    目标 Bot 可能是「对方」（前缀）或「我的角色」（后缀）。
        #    ⚠️ 2026-12-15 实机（重置伊伊后旧记录变成「第1幕」）：
        #      旧线程里若只剩对方 Bot 的回复（目标 Bot 在那条线程里没有发言、
        #      投递又都投给对方），上面的 join 一条都命中不了 ⇒ 该线程被漏掉，
        #      重置后第一条新消息接在旧 seq 后面变成「第2幕」。
        if member_ids:
            candidate_rooms: Set[str] = set()
            for table in ("segment", "message", "delivery"):
                if _table_exists(conn, table):
                    for r in conn.execute(
                        f"SELECT DISTINCT room_id FROM {table}"
                        " WHERE room_id LIKE 'private_%'"
                    ):
                        candidate_rooms.add(str(r[0] or ""))
            for rid in candidate_rooms:
                if not rid.startswith("private_"):
                    continue
                for mid in member_ids:
                    if not mid:
                        continue
                    if rid.startswith(f"private_{mid}_") or rid.endswith(f"_{mid}"):
                        room_ids.add(rid)
                        break

        group_rooms = sorted(r for r in room_ids if not r.startswith("private_"))
        private_rooms = sorted(r for r in room_ids if r.startswith("private_"))
        out["room_ids"] = group_rooms
        out["private_rooms"] = private_rooms

        # ③ 我方角色账号（私聊 session 是按「我方角色账号」算的，不是按 Bot）
        accounts: List[str] = []
        if _table_exists(conn, "member"):
            for r in conn.execute(
                "SELECT account FROM member WHERE kind='user_role' AND account != ''"
            ):
                value = str(r[0] or "").strip()
                if value and value not in accounts:
                    accounts.append(value)
        out["my_accounts"] = accounts

        # ③b 目标 Bot 自己宿主里的私聊流：session 按**对端账号**算。
        #     · 目标是正常 Bot（对方）⇒ 对端是「我的角色」（含傀儡 Bot 账号）；
        #     · 目标是傀儡 Bot（我的角色）⇒ 对端是那只正常 Bot 的账号。
        #     旧口径只列 user_role 账号 ⇒ 傀儡 Bot 的 bot.<id> 账号会被漏掉。
        extra_private_accounts: List[str] = []
        if private_rooms:
            member_accounts: Dict[str, List[str]] = {}
            if _table_exists(conn, "member"):
                for r in conn.execute(
                    "SELECT member_id, account FROM member WHERE account != ''"
                ):
                    a = str(r[1] or "").strip()
                    if a:
                        bucket = member_accounts.setdefault(str(r[0] or ""), [])
                        if a not in bucket:
                            bucket.append(a)
            for rid in private_rooms:
                other = _private_other_member(rid, member_ids)
                for acct in member_accounts.get(other, []):
                    if acct not in extra_private_accounts:
                        extra_private_accounts.append(acct)

        # ④ 这个 Bot 主库里要清的 session 集合
        sessions = [_session_of_group(r) for r in group_rooms]
        sessions += [_session_of_private(a) for a in accounts]
        sessions += [_session_of_private(a) for a in extra_private_accounts]
        out["sessions"] = sorted(set(sessions))
    except sqlite3.Error as exc:
        out["errors"].append(f"查询账本失败：{exc}")
        out["ok"] = False
    finally:
        conn.close()
    return out


# ---------------------------------------------------------------------------
# 预览（只读，零写入）
# ---------------------------------------------------------------------------

def preview_cleanup(
    *,
    workspace: Path,
    ledger_path: Path,
    target: Dict[str, Any],
    bot_work_dir: Path,
) -> Dict[str, Any]:
    """统计「将要删什么」，不改任何数据。供页面预检展示。"""
    report: Dict[str, Any] = {
        "ok": True, "counts": {}, "errors": [], "target": target,
        "backup_paths": [], "bot_work_dir": str(bot_work_dir),
    }
    timeline_info = preview_timeline(bot_work_dir)
    report["timeline"] = timeline_info
    # 2026-11-30 按流隔离：计数 = 非默认的账本份数（旧全局文件 + 各流文件）
    report["counts"]["timeline.state"] = int(timeline_info.get("non_default") or 0)
    member_ids = list(target.get("member_ids") or [])
    bot_id = str(target.get("bot_id") or "")
    private_rooms = list(target.get("private_rooms") or [])
    sessions = list(target.get("sessions") or [])
    ph_m = _placeholders(member_ids) if member_ids else "''"
    ph_s = _placeholders(sessions) if sessions else "''"

    # ① 账本
    try:
        conn = _connect(ledger_path)
        try:
            counts = report["counts"]
            counts["ledger.group_messages"] = _count(
                conn, "message",
                f"room_id NOT LIKE 'private_%' AND speaker_member_id IN ({ph_m})", member_ids,
            )
            counts["ledger.deliveries"] = _count(
                conn, "delivery", "target_bot_id=?", (bot_id,)
            )
            counts["ledger.errors"] = _count(conn, "error_report", "bot_id=?", (bot_id,))
            # 2026-12-11：共享剧情时钟行（重置时会按 bot_id 精确删，预览如实显示）
            counts["ledger.timeline_clock"] = _count(
                conn, "timeline_clock", "bot_id=?", (bot_id,)
            )
            counts["ledger.room_memberships"] = _count(
                conn, "room_member", f"member_id IN ({ph_m})", member_ids,
            )
            if private_rooms:
                ph_p = _placeholders(private_rooms)
                counts["ledger.private_rooms"] = len(private_rooms)
                counts["ledger.private_messages"] = _count(
                    conn, "message", f"room_id IN ({ph_p})", private_rooms,
                )
                counts["ledger.private_segments"] = _count(
                    conn, "segment", f"room_id IN ({ph_p})", private_rooms,
                )
            else:
                counts["ledger.private_rooms"] = 0
                counts["ledger.private_messages"] = 0
                counts["ledger.private_segments"] = 0
        finally:
            conn.close()
    except sqlite3.Error as exc:
        report["errors"].append(f"账本预检失败：{exc}")
        report["ok"] = False

    # ③ 目标 Bot 的主库 —— 会话壳/消息/统计等**交给宿主 DELETE API**，这里只预检
    #    宿主覆盖不到的 maisaka_monitor_events（事件副本里有正文）。
    main_db = bot_work_dir / "data" / "MaiBot.db"
    try:
        if main_db.is_file():
            conn = _connect(main_db)
            try:
                for table in MAIN_SESSION_TABLES:
                    report["counts"][f"main.{table}"] = _count(
                        conn, table, f"session_id IN ({ph_s})", sessions,
                    )
                # 宿主 API 负责删的表也统计一下，只用于页面预检展示（不在这里删）
                for table in ("mai_messages", "chat_sessions"):
                    report["counts"][f"host.{table}"] = _count(
                        conn, table, f"session_id IN ({ph_s})", sessions,
                    )
            finally:
                conn.close()
    except sqlite3.Error as exc:
        report["errors"].append(f"主库预检失败 {main_db}：{exc}")
        report["ok"] = False

    # ③ 目标 Bot 的记忆库
    memory_db = bot_work_dir / "data" / "a-memorix" / "metadata" / "metadata.db"
    try:
        if memory_db.is_file():
            conn = _connect(memory_db)
            try:
                targets = _collect_reset_memory_targets(conn, sessions)
                target_paragraphs = len(targets.get("paragraphs") or [])
                report["counts"]["memory.summary_paragraphs"] = target_paragraphs
                if sessions:
                    report["counts"]["memory.checkpoints"] = _count(
                        conn, "chat_summary_checkpoints", f"chat_id IN ({ph_s})", sessions,
                    )
                    args = [f"%:{s}%" for s in sessions]
                    report["counts"]["memory.episodes"] = _count(
                        conn, "episodes", " OR ".join(["source LIKE ?" for _ in sessions]), args,
                    )
                else:
                    report["counts"]["memory.checkpoints"] = 0
                    report["counts"]["memory.episodes"] = len(targets.get("episodes") or [])
                report["counts"]["memory.relations"] = (
                    len(targets.get("relations") or [])
                    + len(targets.get("deleted_relations") or [])
                )
                report["counts"]["memory.facts"] = len(targets.get("claims") or [])
            finally:
                conn.close()
    except sqlite3.Error as exc:
        report["errors"].append(f"记忆库预检失败 {memory_db}：{exc}")
        report["ok"] = False

    # 日程 JSON 也纳入预检（2026-12-04）：dry_run 只读，口径与 execute_cleanup 一致
    try:
        live_preview = live_sessions_from_sources(ledger_path, [bot_work_dir])
        sched_preview = forget_schedules(
            [bot_work_dir], sessions=list(target.get("sessions") or []),
            live_sessions=sorted(live_preview), dry_run=True,
        )
        report["counts"]["schedule_files"] = len(sched_preview.get("removed") or [])
        report["errors"].extend(sched_preview.get("errors") or [])
        if not sched_preview.get("ok"):
            report["ok"] = False
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"日程预检失败：{exc}")
        report["ok"] = False

    total = sum(v for v in report["counts"].values() if isinstance(v, int))
    report["total"] = total
    return report


# ---------------------------------------------------------------------------
# 备份（用在线 backup API，WAL 下拷文件会拿到半截库）
# ---------------------------------------------------------------------------

def _backup_db_online(src: Path, dst: Path) -> None:
    """用 sqlite backup API 在线备份（WAL 下直接拷文件会拿到半截库）。"""
    source = _connect(src, readonly=True)
    target = sqlite3.connect(str(dst))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    if not dst.is_file() or dst.stat().st_size == 0:
        raise RuntimeError("备份文件为空")


def backup_reset_snapshot(
    *,
    workspace: Path,
    backup_dir: Path,
    ledger_path: Path,
    main_db: Path,
    memory_db: Path,
    bot_work_dir: Path,
) -> Dict[str, Any]:
    """重置插件数据前的**全量快照**：清空固定备份目录后再写入，失败即中止重置。

    2026-12-28 用户拍板：备份不只是文字消息，图片/语音/表情全部带上；
    老备份目录先清空再备份（每份都是干净的全量快照，不堆积历史）。
    覆盖：
    - 数据库：chatroom.db / MaiBot.db / metadata.db / trial_history.sqlite3（在线备份）
    - 媒体：artjournal_images（生图）、media（聊天图片/表情/语音）、voices（宿主 TTS 缓存）
    - 状态：schedules（桌宠日程）、timelines（剧情时间线）
    - 配置：console.json / console_self.json / config.toml（仅作备份，不参与清理；
      Bot 专属音色/生图模型与人物造型均保留不动）
    """
    out: Dict[str, Any] = {
        "ok": True, "dir": str(backup_dir), "paths": [], "counts": {}, "errors": [],
    }
    try:
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        out["ok"] = False
        out["errors"].append(f"清空备份目录失败 {backup_dir}：{type(exc).__name__}: {exc}")
        return out

    ws = Path(workspace)
    dbs = {
        "chatroom.db": ledger_path,
        "MaiBot.db": main_db,
        "metadata.db": memory_db,
        "trial_history.sqlite3": ws / "maichat" / "artjournal_data" / "trial_history.sqlite3",
    }
    for name, src in dbs.items():
        if not src.is_file():
            continue  # 库不存在 = 本来就没数据，不是错误
        dst = backup_dir / name
        try:
            _backup_db_online(src, dst)
            out["paths"].append(str(dst))
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            out["errors"].append(f"备份失败 {src} → {dst}：{type(exc).__name__}: {exc}")

    work = Path(bot_work_dir)
    trees = {
        "artjournal_images": ws / "maichat" / "artjournal_data" / "images",
        "media": ws / "maichat" / "media",
        "voices": ws / "data" / "voices",
        "schedules": work / "data" / "schedules",
        "timelines": work / TIMELINE_DIR_RELATIVE,
    }
    for name, src in trees.items():
        if not src.is_dir():
            continue
        try:
            shutil.copytree(src, backup_dir / name, dirs_exist_ok=True)
            out["counts"][name] = sum(1 for p in (backup_dir / name).rglob("*") if p.is_file())
            out["paths"].append(str(backup_dir / name))
        except OSError as exc:
            out["errors"].append(f"备份目录失败 {src}：{type(exc).__name__}: {exc}")

    configs = {
        "console.json": ws / "maichat" / "maiknock_data" / "console.json",
        "console_self.json": ws / "plugins" / "maiknock" / "console_self.json",
        "config.toml": ws / "plugins" / "maiknock" / "config.toml",
    }
    for name, src in configs.items():
        if not src.is_file():
            continue
        try:
            shutil.copy2(src, backup_dir / name)
            out["paths"].append(str(backup_dir / name))
        except OSError as exc:
            out["errors"].append(f"备份配置失败 {src}：{type(exc).__name__}: {exc}")

    out["ok"] = not out["errors"]
    return out


def purge_bot_media_records(
    *, workspace: Path, ledger_path: Path, target: Dict[str, Any]
) -> Dict[str, Any]:
    """清理目标 Bot 的生图与语音档案（只认不可变 ``bot_id``，绝不按昵称判定）。

    - ``trial_history.sqlite3`` / ``voice_archive``：删 ``bot_id = 目标 bot_id`` 的记录；
      控制台生图（``bot_id=''``）与其他 Bot（不同 ``bot_id``）的记录/图片一律不动。
    - ``artjournal_data/images``：按引用计数回收只被本次删除记录引用的图片文件。
    - 共享媒体文件交由 ``gc_unreferenced_media`` 按账本引用回收。
    """
    out: Dict[str, Any] = {"ok": True, "counts": {}, "errors": []}
    bid = str(target.get("bot_id") or "").strip()
    if not bid:
        out["ok"] = False
        out["errors"].append("缺少 bot_id，拒绝清理媒体档案")
        return out
    ws = Path(workspace)
    trial_path = ws / "maichat" / "artjournal_data" / "trial_history.sqlite3"
    image_dir = ws / "maichat" / "artjournal_data" / "images"

    # ① 生图库与图片文件
    if trial_path.is_file():
        try:
            conn = _connect(trial_path, readonly=False, timeout=10.0)
            try:
                if _table_exists(conn, "trial_history") and "bot_id" in _columns(conn, "trial_history"):
                    has_ref = "image_ref" in _columns(conn, "trial_history")
                    ref_col = "image_ref" if has_ref else "''"
                    rows = conn.execute(
                        f"SELECT job_id, {ref_col} FROM trial_history WHERE bot_id = ?", (bid,)
                    ).fetchall()
                    removed_refs = {
                        str(r[1] or "").strip()
                        for r in rows
                        if r[1] and str(r[1]).strip()
                    }
                    cur = conn.execute(
                        "DELETE FROM trial_history WHERE bot_id = ?", (bid,)
                    )
                    out["counts"]["trial_rows_removed"] = int(cur.rowcount or 0)
                    conn.commit()

                    # 只回收本次删掉的记录所引用、且已无其他记录引用的文件
                    if has_ref and removed_refs and image_dir.is_dir():
                        remaining = {
                            str(r[0] or "").strip()
                            for r in conn.execute("SELECT image_ref FROM trial_history")
                            if r[0]
                        }
                        files_removed = 0
                        for ref in removed_refs - remaining:
                            if "/" in ref or "\\" in ref or ".." in ref:
                                continue
                            target_file = image_dir / ref
                            if target_file.is_file():
                                try:
                                    target_file.unlink()
                                    files_removed += 1
                                except OSError as exc:
                                    out["errors"].append(f"删除图片失败 {target_file}：{exc}")
                        out["counts"]["trial_files_removed"] = files_removed
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            out["ok"] = False
            out["errors"].append(f"清理生图记录失败：{type(exc).__name__}: {exc}")

    # ② 语音档案表（无音频本体，只删档案行）
    if ledger_path.is_file():
        try:
            conn = _connect(ledger_path, readonly=False, timeout=10.0)
            try:
                if _table_exists(conn, "voice_archive") and "bot_id" in _columns(conn, "voice_archive"):
                    cur = conn.execute(
                        "DELETE FROM voice_archive WHERE bot_id = ?", (bid,)
                    )
                    out["counts"]["voice_archive_rows_removed"] = int(cur.rowcount or 0)
                    conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            out["ok"] = False
            out["errors"].append(f"清理语音档案失败：{type(exc).__name__}: {exc}")

    return out


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------

def _purge_ledger(
    ledger_path: Path, target: Dict[str, Any]
) -> Dict[str, Any]:
    """账本清理：删发言 / 投递 / 私聊线程 / 错误报告 / 房间归属。

    保留：room / segment（群聊）/ turn / member 登记表 / 我方角色名单。
    """
    out: Dict[str, Any] = {"ok": True, "counts": {}, "errors": []}
    member_ids = list(target.get("member_ids") or [])
    bot_id = str(target.get("bot_id") or "")
    private_rooms = list(target.get("private_rooms") or [])
    group_rooms_from_ledger = list(target.get("room_ids") or [])
    if not member_ids and not bot_id:
        out["errors"].append("没有可清理的身份")
        out["ok"] = False
        return out

    try:
        conn = _connect(ledger_path, readonly=False, timeout=10.0)
    except sqlite3.Error as exc:
        out["errors"].append(f"打开账本失败：{exc}")
        out["ok"] = False
        return out
    try:
        conn.execute("BEGIN IMMEDIATE")
        counts = out["counts"]
        ph_m = _placeholders(member_ids) if member_ids else "''"

        # ① 收集要一起清的语音附件 id（先收集再删 message）
        voice_ids: Set[str] = set()
        if private_rooms:
            ph_p = _placeholders(private_rooms)
            for r in conn.execute(
                f"SELECT DISTINCT voice_id FROM message"
                f" WHERE (room_id IN ({ph_p}) OR speaker_member_id IN ({ph_m}))"
                f" AND voice_id != ''",
                list(private_rooms) + member_ids,
            ):
                voice_ids.add(str(r[0]))
        elif member_ids:
            for r in conn.execute(
                f"SELECT DISTINCT voice_id FROM message WHERE speaker_member_id IN ({ph_m})"
                f" AND voice_id != ''", member_ids,
            ):
                voice_ids.add(str(r[0]))

        # ② 私聊线程：整线程删（消息 / 段 / 投递 / 语音）
        if private_rooms:
            ph_p = _placeholders(private_rooms)
            for table in ("message", "segment", "delivery"):
                if _table_exists(conn, table):
                    cur = conn.execute(
                        f"DELETE FROM {table} WHERE room_id IN ({ph_p})", private_rooms
                    )
                    counts[f"private.{table}"] = int(cur.rowcount or 0)
            if _table_exists(conn, "turn_reply"):
                cur = conn.execute(
                    f"DELETE FROM turn_reply WHERE room_id IN ({ph_p})", private_rooms
                )
                counts["private.turn_reply"] = int(cur.rowcount or 0)
            # 2026-12-24 P1-4：整线程删除时一并清掉该会话的已读游标（防孤儿）。
            if _table_exists(conn, "read_state"):
                cur = conn.execute(
                    f"DELETE FROM read_state WHERE room_id IN ({ph_p})", private_rooms
                )
                counts["private.read_state"] = int(cur.rowcount or 0)
            # 2026-12-15：写「回读收集下限」——对方 Bot 的宿主流里仍有旧历史，
            #   它的回读器下次扫到会把旧回复当新消息重新灌回账本（用户实机：
            #   重置后再发一条，旧记录全跑到第 2 幕去了）。下限之前的消息一律跳过。
            if _table_exists(conn, "meta"):
                floor = time.strftime("%Y-%m-%d %H:%M:%S")
                for rid in private_rooms:
                    conn.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                        (f"collect_floor::{rid}", floor),
                    )
                counts["private.collect_floors"] = len(private_rooms)

        # ③ 群聊里该 Bot 自己的发言（我方 / 旁白 / 别的 Bot 一律不动）
        if member_ids:
            cur = conn.execute(
                f"DELETE FROM message WHERE room_id NOT LIKE 'private_%'"
                f" AND speaker_member_id IN ({ph_m})", member_ids,
            )
            counts["group.messages"] = int(cur.rowcount or 0)
            if _table_exists(conn, "turn_reply"):
                cur = conn.execute(
                    f"DELETE FROM turn_reply WHERE member_id IN ({ph_m})"
                    f" OR (room_id NOT LIKE 'private_%' AND bot_id = ?)",
                    list(member_ids) + [bot_id],
                )
                counts["group.turn_reply"] = int(cur.rowcount or 0)

        # ④ 投递任务（含私聊，上面可能已删掉私聊的，幂等）
        cur = conn.execute("DELETE FROM delivery WHERE target_bot_id=?", (bot_id,))
        counts["deliveries"] = int(cur.rowcount or 0)

        # ④b 剧情时间线共享时钟（2026-12-15 修：重置后时间必须回到现实时间）。
        #    弹窗显示的时间走 service._timeline_clock_state → 优先读这张表。
        #    ★ 旧版这里是 DELETE 删行，但 2026-12-13 新增的「克隆自愈」
        #      _seed_clock_for_new_bot 发现没有时钟行就会从别的 Bot 把虚构偏移
        #      播种回来 ⇒ 重置后时间又变回虚构（用户实测 Bot1 伊伊踩到）。
        #    ★ 改成写「复位行」：offset=0 / story_cursor_ts=now / locked=0，
        #      即剧情时间=现实时间、未锁定。行存在 ⇒ 克隆自愈不再触发，
        #      _timeline_clock_state 读到的就是现实时间，稳定不回弹。
        #    按 bot_id 精确写（不碰别的 Bot），跟 delivery 同事务。
        if _table_exists(conn, "timeline_clock"):
            now_ts = float(time.time())
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                "INSERT INTO timeline_clock(bot_id, locked, offset_sec, story_cursor_ts, revision, updated_at)"
                " VALUES(?,0,0.0,?,1,?)"
                " ON CONFLICT(bot_id) DO UPDATE SET"
                " locked=0, offset_sec=0.0, story_cursor_ts=excluded.story_cursor_ts,"
                " revision=timeline_clock.revision+1, updated_at=excluded.updated_at",
                (bot_id, now_ts, stamp),
            )
            counts["timeline_clock"] = 1

        # ⑤ 语音附件本体
        if voice_ids:
            ph_v = _placeholders(list(voice_ids))
            cur = conn.execute(f"DELETE FROM voice_blob WHERE voice_id IN ({ph_v})", list(voice_ids))
            counts["voice_blobs"] = int(cur.rowcount or 0)

        # ⑥ 错误报告 / 房间归属（名单移除由 service 的内存态负责，这里清账本行）
        cur = conn.execute("DELETE FROM error_report WHERE bot_id=?", (bot_id,))
        counts["error_reports"] = int(cur.rowcount or 0)
        if member_ids:
            cur = conn.execute(
                f"DELETE FROM room_member WHERE member_id IN ({ph_m})", member_ids
            )
            counts["room_memberships"] = int(cur.rowcount or 0)

        # ⑦ 空段收尾（只清被本次删空的那些段，不动别的房间）
        touched_rooms = set(group_rooms_from_ledger) | set(private_rooms)
        if touched_rooms:
            ph_r = _placeholders(list(touched_rooms))
            cur = conn.execute(
                f"DELETE FROM segment WHERE room_id IN ({ph_r})"
                " AND segment_id NOT IN (SELECT DISTINCT segment_id FROM message)",
                list(touched_rooms),
            )
            counts["empty_segments"] = int(cur.rowcount or 0)
        else:
            counts["empty_segments"] = 0

        conn.commit()
        # 2026-12-24：清理后回收无引用的外置媒体文件/元数据（防孤儿）。
        try:
            media_gc = gc_unreferenced_media(
                conn, ledger_path.parent / "media", min_age_sec=0.0
            )
            counts["media_files"] = int(media_gc.get("files") or 0)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 主清理已提交，回收失败不判整单失败
            out["errors"].append(f"回收媒体文件失败：{exc}")
    except sqlite3.Error as exc:
        conn.rollback()
        out["errors"].append(f"账本清理失败（已回滚）：{exc}")
        out["ok"] = False
    finally:
        conn.close()
    return out


def _purge_main_db(main_db: Path, sessions: Sequence[str]) -> Dict[str, Any]:
    """按 session_id 清目标 Bot 主库里的聊天室会话痕迹。"""
    out: Dict[str, Any] = {"ok": True, "counts": {}, "errors": []}
    if not main_db.is_file() or not sessions:
        return out
    ph_s = _placeholders(sessions)
    try:
        conn = _connect(main_db, readonly=False, timeout=10.0)
    except sqlite3.Error as exc:
        out["errors"].append(f"打开主库失败 {main_db}：{exc}")
        out["ok"] = False
        return out
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table in MAIN_SESSION_TABLES:
            if not _table_exists(conn, table):
                continue
            cols = _columns(conn, table)
            col = "session_id" if "session_id" in cols else ""
            if not col:
                continue
            cur = conn.execute(f"DELETE FROM {table} WHERE {col} IN ({ph_s})", list(sessions))
            out["counts"][table] = int(cur.rowcount or 0)

        # 2027-01-01：聊天室用户（webui 平台）在宿主通讯录里的旧名片 / 个体也属于
        # 聊天室数据；不清会留「达不刈」这类孤儿名片。真实 QQ 平台名片不动。
        if _table_exists(conn, "person_info") and "platform" in _columns(conn, "person_info"):
            cur = conn.execute(
                "DELETE FROM person_info WHERE LOWER(COALESCE(platform, '')) = 'webui'"
            )
            out["counts"]["person_info_webui_deleted"] = int(cur.rowcount or 0)
        if _table_exists(conn, "individuals"):
            icols = _columns(conn, "individuals")
            if {"individual_id", "profile_sources_json"} <= icols:
                individual_ids: List[str] = []
                for row in conn.execute(
                    "SELECT individual_id, profile_sources_json FROM individuals"
                ).fetchall():
                    raw = str(row[1] or "")
                    try:
                        sources = json.loads(raw) if raw else []
                    except (ValueError, TypeError):
                        sources = []
                    if not isinstance(sources, list) or not sources:
                        continue
                    platforms = [
                        str(item.get("platform") or "").strip().lower()
                        for item in sources if isinstance(item, dict)
                    ]
                    if platforms and all(p == "webui" for p in platforms):
                        iid = str(row[0] or "").strip()
                        if iid:
                            individual_ids.append(iid)
                if individual_ids:
                    cur = conn.execute(
                        f"DELETE FROM individuals WHERE individual_id IN ({_placeholders(individual_ids)})",
                        individual_ids,
                    )
                    out["counts"]["individuals_webui_deleted"] = int(cur.rowcount or 0)

        # jargon_learning_records 被 jargon_evidence_links 引用 ⇒ 先收 id 再删子表
        if _table_exists(conn, "jargon_learning_records") and _table_exists(conn, "jargon_evidence_links"):
            ids = [
                str(r[0]) for r in conn.execute(
                    f"SELECT id FROM jargon_learning_records WHERE session_id IN ({ph_s})",
                    list(sessions),
                )
            ]
            if ids:
                ph_i = _placeholders(ids)
                cur = conn.execute(
                    f"DELETE FROM jargon_evidence_links WHERE jargon_id IN ({ph_i})", ids
                )
                out["counts"]["jargon_evidence_links"] = int(cur.rowcount or 0)
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        out["errors"].append(f"主库清理失败（已回滚）{main_db}：{exc}")
        out["ok"] = False
    finally:
        conn.close()
    return out


def purge_sessions_direct(main_db: Path, sessions: Sequence[str]) -> Dict[str, Any]:
    """直连目标 Bot 的主库，按 session_id 删掉整个聊天流（宿主路由的离线替身）。

    ⚠️ **只在 Bot 没在运行、宿主 HTTP 接口返回 503 时调用**：宿主路由的价值是
    顺带清 `chat_manager`/heartflow 的内存缓存（防 300 秒定时保存写回）；Bot 没跑
    就没有缓存可写回，直删是安全的。覆盖的表与宿主路由一致（HOST_SESSION_TABLES）。
    """
    out: Dict[str, Any] = {"ok": True, "counts": {}, "errors": []}
    session_list = [str(s).strip() for s in sessions if str(s).strip()]
    if not main_db.is_file() or not session_list:
        return out
    try:
        conn = _connect(main_db, readonly=False, timeout=10.0)
    except sqlite3.Error as exc:
        out["errors"].append(f"打开主库失败 {main_db}：{exc}")
        out["ok"] = False
        return out
    ph = _placeholders(session_list)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table, col in HOST_SESSION_TABLES:
            if not _table_exists(conn, table):
                continue
            if col not in _columns(conn, table):
                continue
            cur = conn.execute(
                f'DELETE FROM "{table}" WHERE "{col}" IN ({ph})', session_list
            )
            out["counts"][table] = int(cur.rowcount or 0)
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        out["errors"].append(f"主库补删失败（已回滚）{main_db}：{exc}")
        out["ok"] = False
    finally:
        conn.close()
    return out


def _collect_chatroom_person_ids(conn: sqlite3.Connection, sessions: Sequence[str]) -> List[str]:
    """收集「聊天室人物」person_id：webui 平台 + 无主孤儿（删角色漏下的残留）。

    真实 QQ 群友（person_identities.platform=qq 等）**不进这个列表**，画像/事实保留。
    孤儿 = person_fact/claim 里出现、但 person_identities 已没有对应行 —— 典型的
    「删角色只清画像、fact 留下」串台源，出厂重置必须一并抹掉。
    """
    known: Set[str] = set()
    webui: List[str] = []
    if _table_exists(conn, "person_identities"):
        for row in conn.execute("SELECT person_id, platform FROM person_identities"):
            pid = str(row[0] or "")
            if not pid:
                continue
            known.add(pid)
            if str(row[1] or "").lower() == "webui":
                webui.append(pid)

    found: Set[str] = set(webui)
    if _table_exists(conn, "paragraphs"):
        for row in conn.execute(
            "SELECT DISTINCT source FROM paragraphs WHERE source LIKE 'person_fact:%'"
        ):
            parts = str(row[0] or "").split(":")
            if len(parts) >= 2 and parts[1]:
                found.add(parts[1])
    if _table_exists(conn, "fact_claims"):
        for row in conn.execute(
            "SELECT DISTINCT scope_id FROM fact_claims WHERE scope_type='person'"
        ):
            if row[0]:
                found.add(str(row[0]))
    if _table_exists(conn, "external_memory_refs") and sessions:
        ph = ",".join(["?"] * len(sessions))
        for row in conn.execute(
            f"SELECT metadata_json FROM external_memory_refs WHERE metadata_json IS NOT NULL"
        ):
            meta = str(row[0] or "")
            if any(f'"chat_id": "{s}"' in meta or f'"chat_id":"{s}"' in meta for s in sessions):
                m = re.search(r'"person_id"\s*:\s*"([^"]+)"', meta)
                if m:
                    found.add(m.group(1))

    # 孤儿 = 不在 person_identities 里的残留（真实群友都有身份行，不会进来）
    result = list(webui)
    for pid in sorted(found):
        if pid not in known and pid not in result:
            result.append(pid)
    return result


def _purge_webui_profiles(conn: sqlite3.Connection, person_ids: Sequence[str]) -> Dict[str, int]:
    """物理删聊天室人物画像（platform=webui / 孤儿 pid）。真群友不动。"""
    counts: Dict[str, int] = {}
    pids = [str(p).strip() for p in person_ids if str(p).strip()]
    if not pids:
        return counts
    ph = ",".join(["?"] * len(pids))
    for table in (
        "person_identity_aliases",
        "person_profile_snapshots",
        "person_profile_overrides",
        "person_profile_alias_overrides",
        "person_profile_refresh_queue",
        "person_profile_active_persons",
        "person_identities",
    ):
        if not _table_exists(conn, table):
            continue
        cols = _columns(conn, table)
        if "person_id" not in cols:
            continue
        cur = conn.execute(f'DELETE FROM "{table}" WHERE person_id IN ({ph})', pids)
        counts[table] = int(cur.rowcount or 0)
    return counts


def _mem_json_obj(raw: Any) -> Dict[str, Any]:
    """容错解析记忆库里的 JSON 字段（metadata 历史上有 str / bytes 两种形态）。"""
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return {}
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _mem_chunks(values: Sequence[Any], size: int = 200):
    cleaned = [str(v).strip() for v in values if str(v or "").strip()]
    for index in range(0, len(cleaned), size):
        yield cleaned[index:index + size]


def _collect_reset_memory_targets(
    conn: sqlite3.Connection, sessions: Sequence[str]
) -> Dict[str, Any]:
    """2027-01-01：一次性盘清「重置插件数据」要清的记忆库对象。

    2027-01-01 用户实测：旧重置只软删了一部分段落，关系表（无 is_deleted 列）
    完全没动、旧聊天室的实体/事实/删除历史也留在表面 ⇒ 宿主「文字记录/记忆流」
    还能看到旧数据。这里按**聊天室归属**统一收集：
      - 当前账本会话 + 记忆库段落 metadata 里 platform=webui 的会话；
      - webui 人物（含历史 observed_person_names / person_fact 段落里的旧 pid）；
      - 旧版插件删除原因（chatroom:* / maiknock-*）留下的段落；
      - 插件自有事实（maiknock_plot_appointment / maiknock_heard_utterance 等）；
      - 以及由这些段落/事实串出来的关系、实体、episode、删除操作。
    真实 QQ 会话（无 webui 平台标记、chat_id 不在聊天室会话集合里）不进目标。
    """
    conn.row_factory = sqlite3.Row
    tables = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    col_cache: Dict[str, Set[str]] = {}

    def cols(name: str) -> Set[str]:
        if name not in col_cache:
            col_cache[name] = _columns(conn, name) if name in tables else set()
        return col_cache[name]

    chat_sessions: Set[str] = {
        str(item).strip() for item in (sessions or []) if str(item or "").strip()
    }
    webui_pids: Set[str] = set()
    try:
        for pid in _collect_chatroom_person_ids(conn, sorted(chat_sessions)):
            pid = str(pid or "").strip()
            if pid:
                webui_pids.add(pid)
    except Exception:  # noqa: BLE001
        pass
    if "person_identities" in tables:
        for row in conn.execute("SELECT * FROM person_identities"):
            platform = str(row["platform"] or "").strip().lower()
            uid = str(row["user_id"] or "").strip()
            pid = str(row["person_id"] or "").strip()
            if platform == "webui" and uid not in {"self", "owner"} and pid:
                webui_pids.add(pid)
    if "observed_person_names" in tables:
        for row in conn.execute("SELECT * FROM observed_person_names"):
            if str(row["platform"] or "").strip().lower() != "webui":
                continue
            pid = str(row["person_id"] or "").strip()
            if pid:
                webui_pids.add(pid)
            gid = str(row["group_id"] or "").strip()
            if gid.startswith("webui_virtual_group_"):
                chat_sessions.add(hashlib.md5(("webui_" + gid).encode()).hexdigest())

    para_infos: List[Dict[str, Any]] = []
    if "paragraphs" in tables and "hash" in cols("paragraphs"):
        pcols = cols("paragraphs")
        sel = [name for name in ("hash", "source", "metadata", "deletion_reason") if name in pcols]
        for row in conn.execute(f"SELECT {','.join(sel)} FROM paragraphs"):
            meta = _mem_json_obj(row["metadata"] if "metadata" in pcols else "")
            source = str(row["source"] or "").strip() if "source" in pcols else ""
            platform = str(meta.get("platform") or "").strip().lower()
            cids: Set[str] = set()
            raw_cid = meta.get("chat_id")
            if isinstance(raw_cid, str) and raw_cid.strip():
                cids.add(raw_cid.strip())
            raw_cids = meta.get("chat_ids")
            if isinstance(raw_cids, list):
                for item in raw_cids:
                    if isinstance(item, str) and item.strip():
                        cids.add(item.strip())
            for prefix in (
                "chat_summary:", "memory:", "chat_stream:",
                "chat_history:", "maibot.chat_history:",
            ):
                if source.startswith(prefix):
                    sid = source[len(prefix):].strip()
                    if sid:
                        cids.add(sid)
            pid = str(meta.get("person_id") or "").strip()
            if source.startswith("person_fact:") and not pid:
                pid = source.split(":", 1)[1].strip()
            meta_pids: Set[str] = set()
            raw_pids = meta.get("person_ids")
            if isinstance(raw_pids, list):
                for item in raw_pids:
                    if isinstance(item, str) and item.strip():
                        meta_pids.add(item.strip())
            attr = meta.get("attribution_fact_people")
            if isinstance(attr, dict):
                for values in attr.values():
                    if isinstance(values, list):
                        for item in values:
                            if isinstance(item, str) and item.strip():
                                meta_pids.add(item.strip())
            reason = str(row["deletion_reason"] or "").strip() if "deletion_reason" in pcols else ""
            para_infos.append({
                "hash": str(row["hash"] or "").strip(),
                "source": source,
                "platform": platform,
                "cids": cids,
                "pid": pid,
                "meta_pids": meta_pids,
                "reason": reason,
            })

    # 先按「明确属于聊天室」的段落扩展会话 / 人物集合，再反复归类其余段落。
    for item in para_infos:
        reason = item["reason"]
        if item["platform"] == "webui" or reason.startswith(("chatroom:", "maiknock-")):
            chat_sessions.update(item["cids"])
            if item["platform"] == "webui" and item["pid"]:
                webui_pids.add(item["pid"])
    target_paragraphs: Set[str] = set()
    changed = True
    while changed:
        changed = False
        for item in para_infos:
            phash = item["hash"]
            if not phash or phash in target_paragraphs:
                continue
            reason = item["reason"]
            hit = (
                item["platform"] == "webui"
                or reason.startswith(("chatroom:", "maiknock-"))
                or bool(item["cids"] & chat_sessions)
                or (item["source"].startswith("person_fact:") and item["pid"] in webui_pids)
                or (item["pid"] in webui_pids)
                or bool(item["meta_pids"] & webui_pids)
            )
            if not hit:
                continue
            target_paragraphs.add(phash)
            changed = True
            if item["cids"]:
                chat_sessions.update(item["cids"])
            if item["platform"] == "webui" and item["pid"]:
                webui_pids.add(item["pid"])

    target_claims: Set[str] = set()
    affected_pids: Set[str] = set(webui_pids)
    if "fact_claims" in tables:
        for row in conn.execute("SELECT * FROM fact_claims"):
            cid = str(row["claim_id"] or "").strip()
            if not cid:
                continue
            st = str(row["scope_type"] or "").strip()
            sid = str(row["scope_id"] or "").strip()
            fkey = str(row["fact_key"] or "").strip()
            hit = (
                fkey.startswith("maiknock_")
                or (st == "chat" and sid in chat_sessions)
                or (st == "person" and sid in webui_pids)
                or (sid and sid in chat_sessions)
            )
            if hit:
                target_claims.add(cid)
                if st == "person" and sid:
                    affected_pids.add(sid)

    if "fact_evidence" in tables:
        ev_rows = [dict(row) for row in conn.execute("SELECT * FROM fact_evidence")]
        changed = True
        while changed:
            changed = False
            for row in ev_rows:
                cid = str(row.get("claim_id") or "").strip()
                etype = str(row.get("evidence_type") or "").strip().lower()
                eid = str(row.get("evidence_id") or "").strip()
                emeta = _mem_json_obj(row.get("metadata_json"))
                chat_hit = False
                raw_cid = emeta.get("chat_id")
                if isinstance(raw_cid, str) and raw_cid.strip() in chat_sessions:
                    chat_hit = True
                raw_cids = emeta.get("chat_ids")
                if isinstance(raw_cids, list) and any(
                    isinstance(x, str) and x.strip() in chat_sessions for x in raw_cids
                ):
                    chat_hit = True
                pid_hit = bool(
                    eid.startswith("person_fact:")
                    and eid.split(":", 1)[1].strip() in webui_pids
                )
                if cid in target_claims and etype == "paragraph" and eid:
                    if eid not in target_paragraphs:
                        target_paragraphs.add(eid)
                        changed = True
                if eid and eid in target_paragraphs and cid and cid not in target_claims:
                    target_claims.add(cid)
                    changed = True
                if cid and (chat_hit or pid_hit) and cid not in target_claims:
                    target_claims.add(cid)
                    changed = True
                if (
                    cid and etype == "source" and eid
                    and any(sid and sid in eid for sid in chat_sessions)
                    and cid not in target_claims
                ):
                    target_claims.add(cid)
                    changed = True

    target_relations: Set[str] = set()
    if "relations" in tables:
        rcols = cols("relations")
        for row in conn.execute("SELECT * FROM relations"):
            rhash = str(row["hash"] or "").strip()
            source_paragraph = str(row["source_paragraph"] or "").strip() if "source_paragraph" in rcols else ""
            rmeta = _mem_json_obj(row["metadata"] if "metadata" in rcols else "")
            ext = str(rmeta.get("external_id") or "")
            if not rhash:
                continue
            if source_paragraph in target_paragraphs or (
                ext and any(sid and sid in ext for sid in chat_sessions)
            ):
                target_relations.add(rhash)

    target_deleted_relations: Set[str] = set()
    if "deleted_relations" in tables:
        drcols = cols("deleted_relations")
        for row in conn.execute("SELECT * FROM deleted_relations"):
            rhash = str(row["hash"] or "").strip()
            source_paragraph = str(row["source_paragraph"] or "").strip() if "source_paragraph" in drcols else ""
            rmeta = _mem_json_obj(row["metadata"] if "metadata" in drcols else "")
            ext = str(rmeta.get("external_id") or "")
            if rhash and (
                rhash in target_relations
                or source_paragraph in target_paragraphs
                or (ext and any(sid and sid in ext for sid in chat_sessions))
            ):
                target_deleted_relations.add(rhash)

    linked_entities: Set[str] = set()
    if "paragraph_entities" in tables and target_paragraphs:
        for chunk in _mem_chunks(sorted(target_paragraphs)):
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT DISTINCT entity_hash FROM paragraph_entities "
                f"WHERE paragraph_hash IN ({marks})",
                chunk,
            ):
                if row[0]:
                    linked_entities.add(str(row[0]))

    target_episode_ids: Set[str] = set()
    if "episode_paragraphs" in tables and target_paragraphs:
        for chunk in _mem_chunks(sorted(target_paragraphs)):
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT DISTINCT episode_id FROM episode_paragraphs "
                f"WHERE paragraph_hash IN ({marks})",
                chunk,
            ):
                if row[0]:
                    target_episode_ids.add(str(row[0]))

    target_ops: Set[str] = set()
    op_hashes = {h.lower() for h in (target_paragraphs | target_relations | linked_entities) if h}

    def _payload_hit(value: Any) -> bool:
        if isinstance(value, dict):
            for key in ("chat_id", "chat_ids"):
                raw = value.get(key)
                if isinstance(raw, str) and raw.strip() in chat_sessions:
                    return True
                if isinstance(raw, list) and any(
                    isinstance(x, str) and x.strip() in chat_sessions for x in raw
                ):
                    return True
            return any(_payload_hit(item) for item in value.values())
        if isinstance(value, list):
            return any(_payload_hit(item) for item in value)
        if isinstance(value, str):
            token = value.strip()
            if not token:
                return False
            if token.lower() in op_hashes:
                return True
            if any(
                token == f"chat_summary:{sid}" or token.startswith(f"chat_summary:{sid}")
                or token == f"memory:{sid}" or token.startswith(f"memory:{sid}")
                for sid in chat_sessions
            ):
                return True
            if token.startswith("person_fact:") and token.split(":", 1)[1].strip() in webui_pids:
                return True
            return False
        return False

    if "delete_operations" in tables:
        opcols = cols("delete_operations")
        for row in conn.execute("SELECT * FROM delete_operations"):
            opid = str(row["operation_id"] or "").strip()
            if not opid:
                continue
            reason = str(row["reason"] or "").strip() if "reason" in opcols else ""
            if reason.startswith(("maiknock", "chatroom:")):
                target_ops.add(opid)
                continue
            for key in ("summary_json", "selector"):
                if key not in opcols:
                    continue
                raw = str(row[key] or "")
                try:
                    parsed = json.loads(raw) if raw else None
                except (ValueError, TypeError):
                    parsed = raw
                if _payload_hit(parsed):
                    target_ops.add(opid)
                    break
    if "delete_operation_items" in tables and op_hashes:
        for chunk in _mem_chunks(sorted(op_hashes)):
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT DISTINCT operation_id FROM delete_operation_items "
                f"WHERE LOWER(COALESCE(item_hash, '')) IN ({marks})",
                chunk,
            ):
                if row[0]:
                    target_ops.add(str(row[0]))

    return {
        "sessions": sorted(chat_sessions),
        "webui_pids": sorted(webui_pids),
        "affected_pids": sorted(affected_pids),
        "paragraphs": sorted(target_paragraphs),
        "claims": sorted(target_claims),
        "relations": sorted(target_relations),
        "deleted_relations": sorted(target_deleted_relations),
        "linked_entities": sorted(linked_entities),
        "episodes": sorted(target_episode_ids),
        "delete_operations": sorted(target_ops),
    }


def _enqueue_memory_runtime_sync(
    conn: sqlite3.Connection,
    tables: Set[str],
    cols,
    *,
    paragraphs: Sequence[str],
    entities: Sequence[str],
    relations: Sequence[str],
) -> Dict[str, Any]:
    """写入宿主自己的存储清理 Outbox，让运行中的宿主同步图快照与向量池。

    背景（2027-01-01）：只改 ``metadata.db`` 清不掉宿主进程内存里的
    ``graph_store``（/memory/graph 仍返回旧节点，且自动保存会把旧图写回磁盘）
    和向量池里的旧实体/段落向量。宿主自带的后台循环每 10 秒消费
    ``storage_cleanup_jobs``：
      - ``graph_rebuild`` 会调用 ``_rebuild_graph_from_metadata()`` 并保存空图快照；
      - ``vector_delete`` 会从对应向量池删除这些已不在元数据库里的 id。
    这里创建一个临时 ``delete_operations``（reason=maiknock_reset_sync，不关联
    任何聊天流，记忆流不会展示）并挂上任务；清理 worker 结束后会等任务完成并
    把这套临时记录删掉。Bot 未运行时任务留在队列里，下次启动自动消费。
    """
    out: Dict[str, Any] = {"operation_id": "", "queued_jobs": 0, "errors": []}
    if "storage_cleanup_jobs" not in tables or "delete_operations" not in tables:
        return out
    job_cols = cols("storage_cleanup_jobs") if callable(cols) else set()
    if not {"operation_id", "resource_type", "resource_id", "action",
            "payload_json", "expected_state_json", "status",
            "attempt_count", "next_attempt_at", "created_at", "updated_at"}.issubset(job_cols):
        return out

    now = time.time()
    op_id = f"del_mkreset_{uuid.uuid4().hex}"
    job_specs: List[tuple] = []
    for resource_type, key, values in (
        ("paragraph", "paragraph_hashes", paragraphs),
        ("entity", "entity_hashes", entities),
        ("relation", "relation_hashes", relations),
    ):
        for chunk in _mem_chunks(values, 500):
            if chunk:
                job_specs.append(
                    (resource_type, "batch", "vector_delete", {key: chunk})
                )
    # 无论本次是否删到目标对象都重建一次图：旧版本遗留的“库空图不空”也能收敛。
    job_specs.append(("graph", "structure", "graph_rebuild", {}))

    expected_state = json.dumps(
        {"operation_status": "pending_cleanup"}, ensure_ascii=False
    )
    try:
        conn.execute(
            """
            INSERT INTO delete_operations (
                operation_id, mode, selector, reason, requested_by, status,
                created_at, restored_at, summary_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                op_id,
                "reset_sync",
                json.dumps({"purpose": "maiknock_reset_sync"}, ensure_ascii=False),
                "maiknock_reset_sync",
                "maiknock",
                "pending_cleanup",
                now,
                json.dumps(
                    {
                        "counts": {
                            "paragraphs": len(paragraphs),
                            "entities": len(entities),
                            "relations": len(relations),
                            "sources": 0,
                        },
                        "sources": [],
                        "state": "pending_cleanup",
                        "cleanup_jobs": len(job_specs),
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        for resource_type, resource_id, action, payload in job_specs:
            conn.execute(
                """
                INSERT INTO storage_cleanup_jobs (
                    operation_id, resource_type, resource_id, action,
                    payload_json, expected_state_json, status, attempt_count,
                    next_attempt_at, lease_token, lease_until, last_error,
                    created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, NULL, NULL, NULL, ?, ?, NULL)
                """,
                (
                    op_id,
                    resource_type,
                    resource_id,
                    action,
                    json.dumps(payload, ensure_ascii=False),
                    expected_state,
                    now,
                    now,
                    now,
                ),
            )
        out["operation_id"] = op_id
        out["queued_jobs"] = len(job_specs)
    except sqlite3.Error as exc:
        out["errors"].append(f"写入宿主记忆同步任务失败：{exc}")
    return out


def wait_and_finalize_memory_runtime_sync(
    memory_db: Path, operation_id: str, timeout_seconds: float = 25.0
) -> Dict[str, Any]:
    """等宿主后台消费完同步任务后，删掉临时的 delete_operations/任务记录。

    Bot 未运行或超时则保留任务，宿主下次启动后继续消费；不会阻断重置结果。
    """
    out: Dict[str, Any] = {"ok": True, "completed": False, "operation_id": operation_id}
    op_id = str(operation_id or "").strip()
    if not op_id or not Path(memory_db).is_file():
        return out
    deadline = time.monotonic() + max(0.5, float(timeout_seconds or 0.5))
    while True:
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _connect(Path(memory_db), readonly=False, timeout=10.0)
            conn.row_factory = sqlite3.Row
            tables = {
                str(row[0]) for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "storage_cleanup_jobs" not in tables:
                out["completed"] = True
                return out
            unfinished = int(
                conn.execute(
                    "SELECT COUNT(*) FROM storage_cleanup_jobs "
                    "WHERE operation_id = ? AND status IN ('pending','failed','running')",
                    (op_id,),
                ).fetchone()[0]
            )
            total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM storage_cleanup_jobs WHERE operation_id = ?",
                    (op_id,),
                ).fetchone()[0]
            )
            if unfinished == 0:
                if "delete_operation_items" in tables:
                    conn.execute(
                        "DELETE FROM delete_operation_items WHERE operation_id = ?",
                        (op_id,),
                    )
                conn.execute(
                    "DELETE FROM storage_cleanup_jobs WHERE operation_id = ?",
                    (op_id,),
                )
                conn.execute(
                    "DELETE FROM delete_operations WHERE operation_id = ?",
                    (op_id,),
                )
                conn.commit()
                out.update(completed=True, jobs=total, unfinished=0)
                return out
            out.update(jobs=total, unfinished=unfinished)
        except sqlite3.Error as exc:
            out["ok"] = False
            out["error"] = f"检查记忆同步任务失败：{exc}"
            return out
        finally:
            if conn is not None:
                conn.close()
        if time.monotonic() >= deadline:
            return out
        time.sleep(0.5)


def _purge_memory_db(
    memory_db: Path, sessions: Sequence[str], *, dry_run: bool = False
) -> Dict[str, Any]:
    """出厂重置记忆库：聊天室相关段落（硬删）+ 关系/实体/事实/画像/残渣全清。

    2027-01-01 用户实测修正：
    - 关系表没有 is_deleted 列，旧实现整段跳过 ⇒ 关系遗留在宿主「文字记录」；
    - 旧重置只软删段落，宿主「记忆流」时间线仍会展示这些软删段落（且重置后
      自动建流会把同一 session_id 的聊天流重建回来）；
    - 插件写入 self 名下的剧情设定事实（maiknock_plot_appointment）和旧 webui
      人物/实体/观察名单没有被清；
    因此改成按聊天室归属一次性**物理清理**（备份快照在 execute_cleanup 开头已完成），
    连带清 FTS/词表/证据/验证队列/旧删除操作/孤儿关系实体，真实 QQ 记忆不动。
    """
    out: Dict[str, Any] = {"ok": True, "counts": {}, "errors": [], "warnings": []}
    if not memory_db.is_file():
        return out
    try:
        conn = _connect(memory_db, readonly=False, timeout=15.0)
    except sqlite3.Error as exc:
        out["errors"].append(f"打开记忆库失败 {memory_db}：{exc}")
        out["ok"] = False
        return out
    counts: Dict[str, Any] = out["counts"]
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        targets = _collect_reset_memory_targets(conn, sessions)
        tables = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        col_cache: Dict[str, Set[str]] = {}

        def cols(name: str) -> Set[str]:
            if name not in col_cache:
                col_cache[name] = _columns(conn, name) if name in tables else set()
            return col_cache[name]

        def delete_in_chunks(table: str, column: str, values: Sequence[Any]) -> int:
            if table not in tables or column not in cols(table) or not values:
                return 0
            total = 0
            for chunk in _mem_chunks(values):
                marks = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f'DELETE FROM "{table}" WHERE "{column}" IN ({marks})', chunk
                )
                total += int(cur.rowcount or 0)
            return total

        chat_sessions = targets["sessions"]
        webui_pids = targets["webui_pids"]
        affected_pids = targets["affected_pids"]
        paragraphs = targets["paragraphs"]
        claims = targets["claims"]
        relations = targets["relations"]
        deleted_relations = targets["deleted_relations"]
        counts["chatroom_persons"] = len(webui_pids)

        # ① 旧的删除操作（记忆流里也会展示；其中含旧段落/来源信息）
        op_ids = targets["delete_operations"]
        if op_ids:
            n = delete_in_chunks("delete_operation_items", "operation_id", op_ids)
            if n:
                counts["delete_operation_items_deleted"] = n
            n = delete_in_chunks("delete_operations", "operation_id", op_ids)
            if n:
                counts["delete_operations_deleted"] = n
            if "storage_cleanup_jobs" in tables and "operation_id" in cols("storage_cleanup_jobs"):
                delete_in_chunks("storage_cleanup_jobs", "operation_id", op_ids)

        # ② 段落附属表：所有带 paragraph_hash 的表（链接/词表/验证/外部引用/版本）
        if paragraphs:
            for table in sorted(tables):
                if table == "paragraphs" or table.startswith("sqlite_"):
                    continue
                if "paragraph_hash" not in cols(table):
                    continue
                try:
                    deleted = delete_in_chunks(table, "paragraph_hash", paragraphs)
                except sqlite3.Error:
                    continue
                if deleted:
                    counts[f"{table}_deleted"] = counts.get(f"{table}_deleted", 0) + deleted

        # ③ checkpoint / episodes / rebuild 队列 / 外部引用
        if "chat_summary_checkpoints" in tables and "chat_id" in cols("chat_summary_checkpoints"):
            n = delete_in_chunks("chat_summary_checkpoints", "chat_id", chat_sessions)
            if n:
                counts["chat_summary_checkpoints_deleted"] = n
        episode_ids = targets["episodes"]
        if episode_ids and "episodes" in tables and "episode_id" in cols("episodes"):
            n = delete_in_chunks("episodes", "episode_id", episode_ids)
            if n:
                counts["episodes_deleted"] = n
        if "episode_paragraphs" in tables and "episodes" in tables:
            cur = conn.execute(
                "DELETE FROM episode_paragraphs WHERE episode_id NOT IN "
                "(SELECT episode_id FROM episodes)"
            )
            if int(cur.rowcount or 0):
                counts["episode_paragraphs_orphan_deleted"] = int(cur.rowcount or 0)
        if "episode_rebuild_sources" in tables and "source" in cols("episode_rebuild_sources"):
            n = 0
            for sid in chat_sessions:
                cur = conn.execute(
                    "DELETE FROM episode_rebuild_sources WHERE source LIKE ?",
                    (f"%:{sid}%",),
                )
                n += int(cur.rowcount or 0)
            for pid in webui_pids:
                cur = conn.execute(
                    "DELETE FROM episode_rebuild_sources WHERE source LIKE ?",
                    (f"person_fact:{pid}%",),
                )
                n += int(cur.rowcount or 0)
            if n:
                counts["episode_rebuild_sources_deleted"] = n
        if "external_memory_refs" in tables:
            n = 0
            if "paragraph_hash" in cols("external_memory_refs"):
                # 已在 ② 按目标段落删过；这里继续按 metadata/source 兜底
                pass
            if "metadata_json" in cols("external_memory_refs"):
                for sid in chat_sessions:
                    cur = conn.execute(
                        "DELETE FROM external_memory_refs WHERE CAST(metadata_json AS TEXT) LIKE ? "
                        "OR CAST(metadata_json AS TEXT) LIKE ?",
                        (f'%"chat_id": "{sid}"%', f'%"chat_id":"{sid}"%'),
                    )
                    n += int(cur.rowcount or 0)
                for pid in webui_pids:
                    cur = conn.execute(
                        "DELETE FROM external_memory_refs WHERE CAST(metadata_json AS TEXT) LIKE ? "
                        "OR CAST(metadata_json AS TEXT) LIKE ?",
                        (f'%"person_id": "{pid}"%', f'%"person_id":"{pid}"%'),
                    )
                    n += int(cur.rowcount or 0)
            if "external_id" in cols("external_memory_refs"):
                for pid in webui_pids:
                    cur = conn.execute(
                        "DELETE FROM external_memory_refs WHERE external_id LIKE ?",
                        (f"person_fact:{pid}%",),
                    )
                    n += int(cur.rowcount or 0)
            if n:
                counts["external_memory_refs_deleted"] = n

        # ④ fact 账本 / 证据 / 转移 / 验证队列
        if "fact_evidence" in tables:
            evcols = cols("fact_evidence")
            n = 0
            n += delete_in_chunks("fact_evidence", "claim_id", claims)
            if "evidence_id" in evcols:
                n += delete_in_chunks("fact_evidence", "evidence_id", paragraphs)
            if "metadata_json" in evcols:
                for sid in chat_sessions:
                    cur = conn.execute(
                        "DELETE FROM fact_evidence WHERE CAST(metadata_json AS TEXT) LIKE ? "
                        "OR CAST(metadata_json AS TEXT) LIKE ?",
                        (f'%"chat_id": "{sid}"%', f'%"chat_id":"{sid}"%'),
                    )
                    n += int(cur.rowcount or 0)
            if "evidence_id" in evcols:
                for pid in webui_pids:
                    cur = conn.execute(
                        "DELETE FROM fact_evidence WHERE evidence_id LIKE ?",
                        (f"person_fact:{pid}%",),
                    )
                    n += int(cur.rowcount or 0)
            if n:
                counts["fact_evidence_deleted"] = n
        if "fact_transitions" in tables and claims:
            n = 0
            for chunk in _mem_chunks(claims):
                marks = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"DELETE FROM fact_transitions WHERE old_claim_id IN ({marks}) "
                    f"OR new_claim_id IN ({marks})",
                    chunk + chunk,
                )
                n += int(cur.rowcount or 0)
            if n:
                counts["fact_transitions_deleted"] = n
        if "fact_claims" in tables and claims:
            n = delete_in_chunks("fact_claims", "claim_id", claims)
            if n:
                counts["fact_claims_deleted"] = n
        if "person_fact_verification" in tables:
            n = delete_in_chunks("person_fact_verification", "person_id", affected_pids)
            if n:
                counts["person_fact_verification_deleted"] = n
        if "person_writeback_candidates" in tables:
            n = delete_in_chunks("person_writeback_candidates", "person_id", affected_pids)
            if n:
                counts["person_writeback_candidates_deleted"] = n
        if "person_profile_snapshots" in tables and claims:
            n = 0
            for claim_id in claims:
                cur = conn.execute(
                    "DELETE FROM person_profile_snapshots WHERE fact_claim_ids_json LIKE ?",
                    (f"%{claim_id}%",),
                )
                n += int(cur.rowcount or 0)
            if n:
                counts["profile_snapshots_claim_deleted"] = n
        if "person_profile_refresh_queue" in tables:
            n = 0
            for pid in sorted(set(affected_pids) | {"self"}):
                cur = conn.execute(
                    "DELETE FROM person_profile_refresh_queue WHERE person_id = ?",
                    (pid,),
                )
                n += int(cur.rowcount or 0)
            cur = conn.execute(
                "DELETE FROM person_profile_refresh_queue WHERE reason LIKE 'maiknock%'"
            )
            n += int(cur.rowcount or 0)
            if n:
                counts["profile_refresh_queue_deleted"] = n
        if "observed_person_names" in tables and "platform" in cols("observed_person_names"):
            cur = conn.execute(
                "DELETE FROM observed_person_names WHERE LOWER(COALESCE(platform, '')) = 'webui'"
            )
            if int(cur.rowcount or 0):
                counts["observed_person_names_deleted"] = int(cur.rowcount or 0)
        if "memory_feedback_tasks" in tables and "session_id" in cols("memory_feedback_tasks"):
            n = delete_in_chunks("memory_feedback_tasks", "session_id", chat_sessions)
            if n:
                counts["memory_feedback_tasks_deleted"] = n

        # ⑤ 关系 / 墓碑关系：物理删（含关系链接表、图谱映射、回收站）
        if relations:
            for table in sorted(tables):
                if table == "relations" or table.startswith("sqlite_"):
                    continue
                if "relation_hash" not in cols(table):
                    continue
                try:
                    delete_in_chunks(table, "relation_hash", relations)
                except sqlite3.Error:
                    continue
            n = delete_in_chunks("relations", "hash", relations)
            if n:
                counts["relations_deleted"] = n
        all_deleted_relations = set(deleted_relations) | set(relations)
        if all_deleted_relations and "deleted_relations" in tables:
            n = delete_in_chunks("deleted_relations", "hash", sorted(all_deleted_relations))
            # 也按 source_paragraph 清（老墓碑的 hash 可能与现存关系不同）
            if "source_paragraph" in cols("deleted_relations"):
                n += delete_in_chunks(
                    "deleted_relations", "source_paragraph", paragraphs
                )
            if n:
                counts["deleted_relations_deleted"] = n

        # ⑥ 段落本体：硬删（备份快照已包含原库）——宿主记忆流不再出现旧段落
        if paragraphs and "paragraphs" in tables:
            n = 0
            for chunk in _mem_chunks(paragraphs):
                marks = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"DELETE FROM paragraphs WHERE hash IN ({marks})", chunk
                )
                n += int(cur.rowcount or 0)
            counts["paragraphs_soft_deleted"] = n   # 兼容旧前端报告键名
            counts["paragraphs_hard_deleted"] = n

        # ⑦ 实体：删完目标段落后没有剩余段落引用的（含旧孤儿零链接实体）
        deleted_entities: List[str] = []
        if "entities" in tables and "hash" in cols("entities"):
            candidates: Set[str] = set(targets["linked_entities"])
            if "paragraph_entities" in tables:
                remaining_links = {
                    str(row[0]) for row in conn.execute(
                        "SELECT DISTINCT pe.entity_hash FROM paragraph_entities pe "
                        "JOIN paragraphs p ON p.hash = pe.paragraph_hash"
                    )
                    if row[0]
                }
                for row in conn.execute("SELECT hash FROM entities"):
                    h = str(row[0] or "").strip()
                    if h and h not in remaining_links:
                        candidates.add(h)
                candidates -= remaining_links
            if candidates:
                if "paragraph_entities" in tables:
                    n = delete_in_chunks(
                        "paragraph_entities", "entity_hash", sorted(candidates)
                    )
                    if n:
                        counts["paragraph_entities_deleted"] = counts.get(
                            "paragraph_entities_deleted", 0
                        ) + n
                for table in sorted(tables):
                    if table in ("entities", "paragraph_entities") or table.startswith("sqlite_"):
                        continue
                    if "entity_hash" not in cols(table):
                        continue
                    try:
                        delete_in_chunks(table, "entity_hash", sorted(candidates))
                    except sqlite3.Error:
                        continue
                n = delete_in_chunks("entities", "hash", sorted(candidates))
                deleted_entities = sorted(candidates)
                if n:
                    counts["entities_deleted"] = n

        # ⑧ 聊天室人物画像物理删（真群友 platform!=webui 不在列表里）
        profiles = _purge_webui_profiles(conn, webui_pids)
        for key, value in profiles.items():
            counts[f"profile.{key}"] = value

        # ⑨ 宿主运行时同步：图快照/向量池由宿主清理队列重建和删除
        runtime_sync = _enqueue_memory_runtime_sync(
            conn, tables, cols,
            paragraphs=paragraphs,
            entities=deleted_entities,
            relations=sorted(set(relations) | set(all_deleted_relations)),
        )
        out["runtime_sync"] = runtime_sync
        if runtime_sync.get("errors"):
            out["errors"].extend(runtime_sync["errors"])
            out["ok"] = False

        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        out["errors"].append(f"记忆库清理失败（已回滚）{memory_db}：{exc}")
        out["ok"] = False
    finally:
        conn.close()
    if out.get("runtime_sync", {}).get("operation_id"):
        out["warnings"].append(
            "宿主记忆图谱/向量池由后台清理队列同步："
            f"已排队 {out['runtime_sync'].get('queued_jobs', 0)} 个同步任务"
            "（宿主运行中约 10 秒内重建图并删除旧向量；Bot 未运行时在下次启动后自动处理）。"
        )
    else:
        out["warnings"].append(
            "当前宿主记忆库不支持同步队列：图谱/向量残留可能仍在内存里，重启该 Bot 后会按库重建。"
        )
    out["warnings"].append(
        "其他 Bot 工作目录下的记忆未改动：那是它们各自的记忆，按 Bot 清会误伤真实群聊内容。"
    )
    out["warnings"].append(
        "真实 QQ 群友画像/事实保留：只有聊天室人物（webui/孤儿）按出厂重置清掉。"
    )
    return out


def execute_cleanup(
    *,
    workspace: Path,
    ledger_path: Path,
    target: Dict[str, Any],
    bot_work_dir: Path,
    backup_dir: Path,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """执行清理。dry_run=True 时只做预检 + 备份（用于联调，默认不用）。"""
    report: Dict[str, Any] = {
        "ok": True, "dry_run": dry_run, "counts": {}, "errors": [],
        "warnings": [], "backup": {}, "target": target,
    }
    if not target.get("ok"):
        report["ok"] = False
        report["errors"].extend(target.get("errors") or [])
        return report

    main_db = bot_work_dir / "data" / "MaiBot.db"
    memory_db = bot_work_dir / "data" / "a-memorix" / "metadata" / "metadata.db"

    # ① 备份先行：清空固定目录 → 全量快照（文本 + 图片 + 语音 + 配置），失败就整个不干。
    #    2026-12-28 用户拍板恢复并扩展备份：取代 2026-12-06 封存的三库备份。
    backup = backup_reset_snapshot(
        workspace=workspace, backup_dir=backup_dir,
        ledger_path=ledger_path, main_db=main_db, memory_db=memory_db,
        bot_work_dir=bot_work_dir,
    )
    report["backup"] = backup
    if not backup["ok"]:
        report["ok"] = False
        report["errors"].extend(backup["errors"])
        return report

    if dry_run:
        report["warnings"].append("dry_run：仅预检与备份，未删任何数据")
        return report

    # ③ 剧情时间线状态：备份后写回默认态。它是按实例存的插件文件，
    #    不在任何数据库里；不清的话删完聊天记录后虚构时间仍会生效。
    timeline_result = reset_timeline(bot_work_dir, backup_dir)
    report["timeline"] = timeline_result
    report["counts"]["timeline.reset"] = 1 if timeline_result.get("reset") else 0
    if not timeline_result.get("ok"):
        report["errors"].append(timeline_result.get("error") or "重置剧情时间线失败")

    sessions = list(target.get("sessions") or [])

    # ② 宿主会话删除**先做**：走宿主自己的 DELETE API，它会清掉 chat_manager /
    #    heartflow 的内存缓存 ⇒ 聊天流不会在 300 秒后被定时保存写回。
    host_result = delete_host_sessions(
        workspace=workspace, sessions=sessions,
        bot_ids=[str(target.get("bot_id") or "")],
    )
    report["host"] = {"deleted": host_result.get("deleted") or {},
                      "skipped": host_result.get("skipped") or [],
                      "not_running": host_result.get("not_running") or []}
    report["counts"]["host.sessions_deleted"] = len(host_result.get("deleted") or {})
    if not host_result.get("ok"):
        report["ok"] = False
        report["errors"].extend(host_result.get("errors") or [])
        report["warnings"].append(
            "宿主会话删除失败：聊天流条目可能还在「所有对话」列表里；请检查宿主 WebUI 是否在线。"
        )
    # ⚠️ 目标 Bot 没在运行 ⇒ 宿主接口用不了（503）。没有内存缓存可写回 ⇒ 直连
    #    它自己的库按 session_id 补删（表清单与宿主路由一致），否则「重置数据」
    #    在停着的 Bot 上会留下聊天流/消息残渣（2026-12-01 用户实测补齐）。
    if host_result.get("not_running"):
        direct = purge_sessions_direct(main_db, sessions)
        for key, value in (direct.get("counts") or {}).items():
            report["counts"][f"main.{key}"] = value
        report["errors"].extend(direct.get("errors") or [])
        report["warnings"].append(
            "目标 Bot 未运行：宿主接口删不了聊天流，已直连其数据库补删"
            "（与宿主路由覆盖的表一致）。"
        )

    # ③ 其余三层清理，各库独立事务；失败只影响该库，错误如实上报。
    #    主库这里只删宿主 API 覆盖不到的表（事件副本），不再直接删 chat_sessions。
    results = (
        ("ledger", _purge_ledger(ledger_path, target)),
        ("main", _purge_main_db(main_db, sessions)),
        ("memory", _purge_memory_db(memory_db, sessions)),
    )
    memory_runtime_sync: Dict[str, Any] = {}
    for name, result in results:
        for key, value in (result.get("counts") or {}).items():
            report["counts"][f"{name}.{key}"] = value
        report["errors"].extend(result.get("errors") or [])
        report["warnings"].extend(result.get("warnings") or [])
        if name == "memory":
            memory_runtime_sync = result.get("runtime_sync") or {}
    report["memory_runtime_sync"] = {
        **(memory_runtime_sync or {}),
        "operation_id": (memory_runtime_sync or {}).get("operation_id", ""),
    }

    # ④ 会话级 schedules 文件：删目标会话 + 主库/账本都认不出的孤儿（2026-12-04）
    #    旧实现只按 target.sessions 删 ⇒ 房间/成员先被删掉后 sid 反推不出来，
    #    日程 JSON 就成了没人认领的孤儿，反复「重置数据」也清不掉。
    try:
        live = live_sessions_from_sources(ledger_path, [bot_work_dir])
        sched = forget_schedules(
            [bot_work_dir], sessions=list(target.get("sessions") or []),
            live_sessions=sorted(live), backup_dir=backup_dir / "schedules",
        )
    except Exception as exc:  # noqa: BLE001
        sched = {"ok": False, "removed": [], "errors": [f"读取有效会话失败：{exc}"]}
    report["schedules"] = sched
    report["counts"]["schedule_files"] = len(sched.get("removed") or [])
    report["errors"].extend(sched.get("errors") or [])
    if not sched.get("ok"):
        report["ok"] = False

    # ⑤ 媒体档案：只清目标 Bot 的生图与语音档案；控制台生图一律不动
    media = purge_bot_media_records(
        workspace=workspace, ledger_path=ledger_path, target=target,
    )
    report["media"] = media
    for key, value in (media.get("counts") or {}).items():
        report["counts"][f"media.{key}"] = value
    report["errors"].extend(media.get("errors") or [])

    # ⑥ 出厂设置：傀儡 Bot → 正常 Bot（音色/生图模型配置与人物造型有特权，不清）
    factory = reset_bot_factory_settings(
        workspace=workspace, bot_id=str(target.get("bot_id") or ""),
        ledger_path=ledger_path,
    )
    report["factory_reset"] = factory
    for key, value in (factory.get("counts") or {}).items():
        report["counts"][f"factory.{key}"] = value
    report["errors"].extend(factory.get("errors") or [])

    report["ok"] = not report["errors"]
    return report


def make_backup_dir(workspace: Path, bot_id: str = "", bot_name: str = "") -> Path:
    """按 Bot 隔离的备份目录：每次重置只清空该 Bot 自己的子目录。

    2026-12-28 用户拍板：``backups/plugin_reset/<角色名>_<bot_id前8位>/``；
    多 Bot 并存时互不影响，弹窗直接展示这个地址。
    无 ``bot_id`` 时返回父目录（兼容按账号遗忘等跨 Bot 调用的日程备份）。
    """
    base = Path(workspace) / "backups" / "plugin_reset"
    bid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(bot_id or "").strip())[:64]
    if not bid:
        return base
    label = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(bot_name or "").strip())[:40]
    return base / (f"{label}_{bid[:8]}" if label else bid)


def reset_bot_factory_settings(
    *, workspace: Path, bot_id: str, ledger_path: Path
) -> Dict[str, Any]:
    """回到「插件内出厂设置」：傀儡 Bot → 正常 Bot。

    2026-12-28 用户拍板（三项特权，一律不清理）：
    - Bot 专属音色 / 生图模型配置（console.json / console_self.json / config.toml）
    - 人物造型 / 人设
    - 控制台生图（``bot_id=''``，由用户手动点「删除图片」清理）
    上述配置仍会进入 ``backup_reset_snapshot`` 快照，仅作为备份，不参与删除。
    ``puppet_pin`` 是「曾当过傀儡」的常驻标记（关系宿主聊天流/相通组），按原设计保留。
    """
    out: Dict[str, Any] = {"ok": True, "counts": {}, "errors": []}
    bid = str(bot_id or "").strip()
    if not bid:
        return out

    # ① 傀儡 Bot → 正常 Bot
    try:
        if ledger_path.is_file():
            conn = _connect(ledger_path, readonly=False, timeout=10.0)
            try:
                cur = conn.execute(
                    "UPDATE member SET puppet=0 WHERE bot_id=? AND puppet=1", (bid,)
                )
                out["counts"]["puppet_reverted"] = int(cur.rowcount or 0)
                conn.commit()
            finally:
                conn.close()
    except sqlite3.Error as exc:
        out["ok"] = False
        out["errors"].append(f"傀儡回退失败：{exc}")

    return out


# ---------------------------------------------------------------------------
# 宿主会话删除（必须走宿主自己的 API —— 它会清掉 chat_manager 的内存缓存）
# ---------------------------------------------------------------------------

def read_webui_port(workspace: Path, default: int = 8001) -> int:
    """从 host/config.toml 读 WebUI 端口（与 hostinfo 同口径，独立实现便于离线单测）。"""
    path = Path(workspace) / "host" / "config.toml"
    if not path.is_file():
        return default
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return default
    in_webui = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            in_webui = line.split("#", 1)[0].strip() == "[webui]"
            continue
        if not in_webui or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() == "port":
            try:
                return int(value.split("#", 1)[0].strip())
            except ValueError:
                break
    return default


#: 删房间（解散房间组）时软删段落的 deletion_reason，便于事后区分「重置数据」与「删房间」
ROOM_DELETE_REASON = "chatroom:room_deleted"
#: 与 memory_write.py::_HEARD_FACT_KEY 同值：旁听补写的事实没有 chat_id，只能按【房间名】前缀认
_HEARD_FACT_KEY = "maiknock_heard_utterance"


def _purge_room_memory_db(
    memory_db: Path,
    *,
    sessions: Sequence[str],
    room_names: Sequence[str],
    narrator_accounts: Sequence[str],
) -> Dict[str, Any]:
    """按**房间**清一个 Bot 记忆库里该房间产生的记忆（删房间用）。

    与 ``_purge_memory_db``（出厂重置：按会话 source 删 + 全清聊天室人物画像）不同，
    这里只动「本房间产生的」东西：

    - 段落：``metadata.chat_id`` 落在房间的活跃段落（摘要 + 人物事实）软删；
      被删 claim 指向的段落一并软删；
    - 段落附属：实体/关系链接、词表、验证队列、外部引用、孤儿实体/关系软删；
    - fact 账本（``fact_claims/evidence/transitions``）物理删：
      chat 作用域命中房间的 + source 证据全落在房间内的 + heard 事实（``【房间名】``前缀）；
    - 画像：只删引用了被删 claim 的快照，受影响人物重新排队重建；**不动人物身份**；
    - 摘要 checkpoint / episodes（证据全落在被删段落的）；
    - 房间旁白身份（``g1_narrator_room_<room_id>``）整条删（别名/快照/队列）。

    别的聊天的段落/事实、人物在别处的记忆一条不碰。幂等。
    """
    out: Dict[str, Any] = {"ok": True, "counts": {}, "errors": []}
    sids = [str(s) for s in sessions if str(s or "").strip()]
    if not memory_db.is_file() or not sids:
        return out
    try:
        conn = _connect(memory_db, readonly=False, timeout=15.0)
    except sqlite3.Error as exc:
        out["errors"].append(f"打开记忆库失败 {memory_db}：{exc}")
        out["ok"] = False
        return out
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        ph_s = _placeholders(sids)
        counts: Dict[str, Any] = out["counts"]

        # ── ① 房间来源的 claim ──
        claim_ids: Set[str] = set()
        if _table_exists(conn, "fact_claims"):
            for row in conn.execute(
                f"SELECT claim_id FROM fact_claims WHERE scope_type='chat' AND scope_id IN ({ph_s})",
                sids,
            ):
                claim_ids.add(str(row[0]))
            if _table_exists(conn, "fact_evidence"):
                # source 证据的 chat_id 全在房间内（且至少一条）⇒ 这条事实就是房间聊出来的
                for row in conn.execute(
                    "SELECT DISTINCT fc.claim_id FROM fact_claims fc"
                    " WHERE EXISTS (SELECT 1 FROM fact_evidence fe WHERE fe.claim_id=fc.claim_id"
                    "   AND fe.evidence_type='source'"
                    f"   AND json_extract(fe.metadata_json,'$.chat_id') IN ({ph_s}))"
                    " AND NOT EXISTS (SELECT 1 FROM fact_evidence fe WHERE fe.claim_id=fc.claim_id"
                    "   AND fe.evidence_type='source'"
                    f"   AND COALESCE(json_extract(fe.metadata_json,'$.chat_id'),'') NOT IN ({ph_s}))",
                    list(sids) + list(sids),
                ):
                    claim_ids.add(str(row[0]))
            like_names = [f"【{str(n).strip()}】%" for n in room_names if str(n or "").strip()]
            if like_names:
                where = " OR ".join(["value_text LIKE ?"] * len(like_names))
                for row in conn.execute(
                    f"SELECT claim_id FROM fact_claims WHERE fact_key=? AND ({where})",
                    [_HEARD_FACT_KEY] + like_names,
                ):
                    claim_ids.add(str(row[0]))
        cids = sorted(claim_ids)

        # ── ② 段落：房间段落 + 被删 claim 指向的段落 → 软删 ──
        hashes: Set[str] = set()
        if _table_exists(conn, "paragraphs"):
            for row in conn.execute(
                "SELECT hash FROM paragraphs WHERE (is_deleted IS NULL OR is_deleted=0)"
                f" AND json_extract(metadata,'$.chat_id') IN ({ph_s})",
                sids,
            ):
                hashes.add(str(row[0]))
            if cids and _table_exists(conn, "fact_evidence"):
                for i in range(0, len(cids), 200):
                    chunk = cids[i:i + 200]
                    for row in conn.execute(
                        "SELECT evidence_id FROM fact_evidence WHERE evidence_type='paragraph'"
                        f" AND claim_id IN ({_placeholders(chunk)})",
                        chunk,
                    ):
                        if row[0]:
                            hashes.add(str(row[0]))
            if hashes:
                hlist = sorted(hashes)
                n = 0
                for i in range(0, len(hlist), 200):
                    chunk = hlist[i:i + 200]
                    cur = conn.execute(
                        "UPDATE paragraphs SET is_deleted=1, deleted_at=?, deletion_reason=?"
                        f" WHERE (is_deleted IS NULL OR is_deleted=0) AND hash IN ({_placeholders(chunk)})",
                        [now, ROOM_DELETE_REASON] + chunk,
                    )
                    n += int(cur.rowcount or 0)
                counts["paragraphs_soft_deleted"] = n

        # ── ③ 段落附属：链接表 / 词表 / 验证队列 / 外部引用 / 关系 / 孤儿实体 ──
        if hashes:
            hlist = sorted(hashes)
            entity_hashes: Set[str] = set()
            if _table_exists(conn, "paragraph_entities"):
                for i in range(0, len(hlist), 200):
                    chunk = hlist[i:i + 200]
                    for row in conn.execute(
                        f"SELECT DISTINCT entity_hash FROM paragraph_entities"
                        f" WHERE paragraph_hash IN ({_placeholders(chunk)})",
                        chunk,
                    ):
                        if row[0]:
                            entity_hashes.add(str(row[0]))
            for table in (
                "paragraph_entities", "paragraph_relations", "paragraph_tokenized_fts",
                "paragraph_ngrams", "episode_paragraphs", "person_fact_verification",
                "external_memory_refs", "paragraph_vector_backfill", "paragraph_read_versions",
            ):
                if not _table_exists(conn, table) or "paragraph_hash" not in _columns(conn, table):
                    continue
                n = 0
                for i in range(0, len(hlist), 200):
                    chunk = hlist[i:i + 200]
                    try:
                        cur = conn.execute(
                            f'DELETE FROM "{table}" WHERE paragraph_hash IN ({_placeholders(chunk)})',
                            chunk,
                        )
                        n += int(cur.rowcount or 0)
                    except sqlite3.Error:
                        pass
                if n:
                    counts[f"{table}_deleted"] = n
            if _table_exists(conn, "relations") and "source_paragraph" in _columns(conn, "relations"):
                rel_hashes: Set[str] = set()
                for i in range(0, len(hlist), 200):
                    chunk = hlist[i:i + 200]
                    for row in conn.execute(
                        f"SELECT hash FROM relations WHERE source_paragraph IN ({_placeholders(chunk)})",
                        chunk,
                    ):
                        if row[0]:
                            rel_hashes.add(str(row[0]))
                if rel_hashes:
                    rlist = sorted(rel_hashes)
                    n = 0
                    for i in range(0, len(rlist), 200):
                        chunk = rlist[i:i + 200]
                        cur = conn.execute(
                            f"DELETE FROM relations WHERE hash IN ({_placeholders(chunk)})", chunk
                        )
                        n += int(cur.rowcount or 0)
                        if _table_exists(conn, "deleted_relations"):
                            conn.execute(
                                f"DELETE FROM deleted_relations WHERE hash IN ({_placeholders(chunk)})", chunk
                            )
                        if _table_exists(conn, "graph_edge_relation_map"):
                            conn.execute(
                                f"DELETE FROM graph_edge_relation_map WHERE relation_hash IN ({_placeholders(chunk)})",
                                chunk,
                            )
                    counts["relations_deleted"] = n
            if entity_hashes and _table_exists(conn, "entities"):
                for eh in sorted(entity_hashes):
                    left = None
                    if _table_exists(conn, "paragraph_entities"):
                        left = conn.execute(
                            "SELECT 1 FROM paragraph_entities WHERE entity_hash=? LIMIT 1", (eh,)
                        ).fetchone()
                    if not left:
                        conn.execute(
                            "UPDATE entities SET is_deleted=1, deleted_at=?"
                            " WHERE hash=? AND (is_deleted IS NULL OR is_deleted=0)",
                            (now, eh),
                        )
                        counts["entities_orphans_soft_deleted"] = counts.get("entities_orphans_soft_deleted", 0) + 1

        # ── ④ fact 账本：物理删（无软删列）──
        if cids and _table_exists(conn, "fact_claims"):
            for i in range(0, len(cids), 200):
                chunk = cids[i:i + 200]
                if _table_exists(conn, "fact_evidence"):
                    cur = conn.execute(
                        f"DELETE FROM fact_evidence WHERE claim_id IN ({_placeholders(chunk)})", chunk
                    )
                    counts["fact_evidence_deleted"] = counts.get("fact_evidence_deleted", 0) + int(cur.rowcount or 0)
                if _table_exists(conn, "fact_transitions"):
                    cur = conn.execute(
                        f"DELETE FROM fact_transitions WHERE old_claim_id IN ({_placeholders(chunk)})"
                        f" OR new_claim_id IN ({_placeholders(chunk)})",
                        chunk + chunk,
                    )
                    counts["fact_transitions_deleted"] = counts.get("fact_transitions_deleted", 0) + int(cur.rowcount or 0)
                cur = conn.execute(
                    f"DELETE FROM fact_claims WHERE claim_id IN ({_placeholders(chunk)})", chunk
                )
                counts["fact_claims_deleted"] = counts.get("fact_claims_deleted", 0) + int(cur.rowcount or 0)
        if hashes and _table_exists(conn, "fact_evidence"):
            # 指向已删段落的悬空证据（含「混合来源」claim 的房间侧证据）
            hlist = sorted(hashes)
            n = 0
            for i in range(0, len(hlist), 200):
                chunk = hlist[i:i + 200]
                cur = conn.execute(
                    f"DELETE FROM fact_evidence WHERE evidence_id IN ({_placeholders(chunk)})", chunk
                )
                n += int(cur.rowcount or 0)
            if n:
                counts["fact_evidence_orphan_deleted"] = n
        if _table_exists(conn, "fact_evidence"):
            # 混合来源 claim（房间 + 别的聊天都有证据）本身保留，但房间侧 source 证据要摘掉
            cur = conn.execute(
                "DELETE FROM fact_evidence WHERE evidence_type='source'"
                f" AND json_extract(metadata_json,'$.chat_id') IN ({ph_s})",
                sids,
            )
            if int(cur.rowcount or 0):
                counts["fact_evidence_room_source_deleted"] = int(cur.rowcount or 0)

        # ── ⑤ 画像快照：只删引用了被删 claim 的行；受影响人物重排刷新 ──
        affected: Set[str] = set()
        if cids and _table_exists(conn, "fact_claims"):
            for i in range(0, len(cids), 200):
                chunk = cids[i:i + 200]
                for row in conn.execute(
                    f"SELECT DISTINCT scope_id FROM fact_claims WHERE scope_type='person'"
                    f" AND claim_id IN ({_placeholders(chunk)})",
                    chunk,
                ):
                    if row[0]:
                        affected.add(str(row[0]))
        if _table_exists(conn, "paragraphs"):
            for h in sorted(hashes):
                row = conn.execute("SELECT source FROM paragraphs WHERE hash=?", (h,)).fetchone()
                src = str((row or [""])[0] or "")
                if src.startswith("person_fact:"):
                    affected.add(src.split(":", 1)[1].strip())
        if _table_exists(conn, "person_profile_snapshots"):
            dead = set(cids)
            dead_snaps: List[str] = []
            for row in conn.execute(
                "SELECT snapshot_id, fact_claim_ids_json FROM person_profile_snapshots"
            ):
                try:
                    ids = json.loads(row[1] or "[]")
                except (ValueError, TypeError):
                    ids = []
                if isinstance(ids, str):
                    ids = [ids]
                if dead & {str(x) for x in ids}:
                    dead_snaps.append(str(row[0]))
            for i in range(0, len(dead_snaps), 200):
                chunk = dead_snaps[i:i + 200]
                cur = conn.execute(
                    f"DELETE FROM person_profile_snapshots WHERE snapshot_id IN ({_placeholders(chunk)})",
                    chunk,
                )
                counts["profile_snapshots_deleted"] = counts.get("profile_snapshots_deleted", 0) + int(cur.rowcount or 0)

        # ── ⑥ 摘要 checkpoint / episodes ──
        if _table_exists(conn, "chat_summary_checkpoints"):
            cur = conn.execute(f"DELETE FROM chat_summary_checkpoints WHERE chat_id IN ({ph_s})", sids)
            counts["chat_summary_checkpoints_deleted"] = int(cur.rowcount or 0)
        if hashes and _table_exists(conn, "episodes"):
            n = 0
            for row in conn.execute("SELECT episode_id, evidence_ids_json FROM episodes"):
                try:
                    ids = {str(x) for x in json.loads(row[1] or "[]")}
                except (ValueError, TypeError):
                    continue
                if ids and ids <= hashes:
                    conn.execute("DELETE FROM episodes WHERE episode_id=?", (row[0],))
                    n += 1
            if n:
                counts["episodes_deleted"] = n

        # ── ⑦ 房间旁白身份整条删（房间都没了，这个账号不会再出现）──
        removed_pids: Set[str] = set()
        for account in narrator_accounts:
            account = str(account or "").strip()
            if not account or not _table_exists(conn, "person_identities"):
                continue
            for row in conn.execute("SELECT person_id FROM person_identities WHERE user_id=?", (account,)):
                pid = str(row[0] or "")
                if not pid:
                    continue
                removed_pids.add(pid)
                conn.execute("DELETE FROM person_identities WHERE person_id=?", (pid,))
                for table in (
                    "person_identity_aliases", "person_profile_snapshots",
                    "person_profile_refresh_queue", "person_profile_overrides",
                    "person_profile_alias_overrides",
                ):
                    if _table_exists(conn, table):
                        conn.execute(f"DELETE FROM {table} WHERE person_id=?", (pid,))
        if removed_pids:
            counts["narrator_identities_deleted"] = len(removed_pids)

        # ── ⑧ 受影响人物重排刷新（宿主只用剩下的干净事实重建画像）──
        affected -= removed_pids
        if affected and _table_exists(conn, "person_profile_refresh_queue"):
            for pid in sorted(affected):
                conn.execute(
                    "INSERT INTO person_profile_refresh_queue"
                    " (person_id, status, reason, source_query_tool_id, retry_count,"
                    " last_error, requested_at, updated_at)"
                    " VALUES (?, 'pending', 'chatroom_room_deleted', NULL, 0, NULL, ?, ?)"
                    " ON CONFLICT(person_id) DO UPDATE SET status='pending', reason=excluded.reason,"
                    " retry_count=0, last_error=NULL, requested_at=excluded.requested_at,"
                    " updated_at=excluded.updated_at",
                    (pid, now, now),
                )
            counts["profile_refresh_enqueued"] = len(affected)

        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        out["errors"].append(f"房间记忆清理失败（已回滚）{memory_db}：{exc}")
        out["ok"] = False
    finally:
        conn.close()
    return out


def _purge_narrator_cards(main_db: Path, narrator_accounts: Sequence[str]) -> int:
    """删宿主主库 ``person_info`` 里房间旁白的名片（账号固定，按 user_id 精确删）。"""
    accounts = [str(a).strip() for a in narrator_accounts if str(a or "").strip()]
    if not accounts or not main_db.is_file():
        return 0
    try:
        conn = _connect(main_db, readonly=False, timeout=10.0)
    except sqlite3.Error:
        return 0
    try:
        if not _table_exists(conn, "person_info"):
            return 0
        cur = conn.execute(
            f"DELETE FROM person_info WHERE user_id IN ({_placeholders(accounts)})", accounts
        )
        conn.commit()
        return int(cur.rowcount or 0)
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def purge_session_memory(
    *,
    bot_dirs: Sequence[Path],
    sessions: Sequence[str],
    room_names: Sequence[str] = (),
    narrator_accounts: Sequence[str] = (),
) -> Dict[str, Any]:
    """删房间（解散房间组）时清各 Bot 记忆库里**该房间产生的记忆**。

    2026-12-28 用户拍板：「Bot 退群 = 不遗忘；房间（群聊）解散 = 遗忘」。
    遍历所有在册 Bot 的工作目录（含中途退群的 Bot），按房间 sid + 房间名（heard
    事实前缀）+ 旁白账号精确清；别的聊天的记忆、人物身份与画像本体不动。
    """
    out: Dict[str, Any] = {"ok": True, "skipped": False, "instances": [], "errors": [], "warnings": []}
    for work in bot_dirs:
        work = Path(work)
        memory_db = work / "data" / "a-memorix" / "metadata" / "metadata.db"
        if not memory_db.is_file():
            continue
        one = _purge_room_memory_db(
            memory_db,
            sessions=sessions,
            room_names=room_names,
            narrator_accounts=narrator_accounts,
        )
        cards = _purge_narrator_cards(work / "data" / "MaiBot.db", narrator_accounts)
        if cards:
            one.setdefault("counts", {})["person_info_narrator_deleted"] = cards
        out["instances"].append({"work_dir": str(work), **one})
        out["errors"].extend(one.get("errors") or [])
    out["ok"] = not out["errors"]
    out["warnings"].append("向量库 / 图谱文件未改动：宿主检索层已按 is_deleted 过滤，进程内存里的向量需重启该 Bot 才释放。")
    out["warnings"].append("heard 事实按【房间名】前缀认：房间改过名时，旧名前缀的旁听事实认不出（会残留）。")
    return out


def delete_host_sessions(
    *, workspace: Path, sessions: Sequence[str], bot_ids: Sequence[str] = (),
    timeout: float = 10.0, host: str = "127.0.0.1"
) -> Dict[str, Any]:
    """调宿主代理的 `DELETE /api/host/bots/{bot_id}/proxy/api/chat/sessions/{sid}`。

    ⚠️ **路由归属**：删会话的路由在 **Bot 自己的 WebUI**（`src/webui/routers/chat/routes.py`），
       不在宿主 WebUI；宿主只提供 `/api/host/bots/{bot_id}/proxy/api/...` 转发
       （`src/host/proxy.py:234-240`）。直接打宿主的 `/api/chat/...` 会 404。
       代理路由自带 `_release_deleted_chat_runtime()`，会清 `chat_manager.sessions`
       和 heartflow 缓存 ⇒ 聊天流不会在 300 秒后被定时保存写回。

    鉴权复用 mk_common.py 的实测流程：`POST /api/webui/auth/verify` 拿 cookie；
    urllib + ProxyHandler({}) 避免沙箱代理把本机请求丢给外网。
    """
    out: Dict[str, Any] = {"ok": True, "deleted": {}, "errors": [], "skipped": [], "not_running": []}
    session_list = [str(s).strip() for s in sessions if str(s).strip()]
    if not session_list:
        return out

    port = read_webui_port(workspace)
    token_path = Path(workspace) / "host" / "webui.json"
    if not token_path.is_file():
        out["ok"] = False
        out["errors"].append(f"宿主凭据不存在：{token_path}")
        return out
    try:
        token = str(json.loads(token_path.read_text(encoding="utf-8")).get("access_token") or "")
    except (OSError, ValueError) as exc:
        out["ok"] = False
        out["errors"].append(f"读宿主凭据失败：{exc}")
        return out
    if not token:
        out["ok"] = False
        out["errors"].append("宿主 webui.json 没有 access_token")
        return out

    jar = CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar)
    )
    base = f"http://{host}:{port}"

    def _request(path: str, method: str, payload: Optional[Dict[str, Any]] = None) -> tuple:
        body = None
        headers: Dict[str, str] = {}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001 - 连不上/超时都要如实报
            return None, f"{type(exc).__name__}: {exc}"

    status, body = _request("/api/webui/auth/verify", "POST", {"token": token})
    if status != 200:
        out["ok"] = False
        out["errors"].append(f"宿主 WebUI 登录失败 HTTP {status}：{body[:200]}")
        return out
    try:
        if not json.loads(body).get("valid"):
            out["ok"] = False
            out["errors"].append(f"宿主 WebUI 登录被拒：{body[:200]}")
            return out
    except ValueError:
        out["ok"] = False
        out["errors"].append(f"宿主 WebUI 登录响应不是 JSON：{body[:200]}")
        return out

    targets = [str(b).strip() for b in bot_ids if str(b).strip()]
    if not targets:
        # 兜底：从 registry 读当前在册的 Bot（只读 URI，绝不误建库）
        registry = Path(workspace) / "host" / "registry.sqlite3"
        if registry.is_file():
            try:
                conn = sqlite3.connect(_ro_uri(registry), uri=True, timeout=3.0)
                try:
                    targets = [str(r[0]) for r in conn.execute(
                        "SELECT bot_id FROM bots WHERE desired_state='running'"
                    )]
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                out["errors"].append(f"读 Bot 名单失败：{exc}")
        if not targets:
            out["ok"] = False
            out["errors"].append("没有可用的 Bot 来转发删会话请求")
            return out

    for sid in session_list:
        for bot_id in targets:
            path = f"/api/host/bots/{bot_id}/proxy/api/chat/sessions/{sid}"
            status, body = _request(path, "DELETE")
            key = f"{bot_id}:{sid}"
            if status == 200:
                try:
                    out["deleted"][key] = int(json.loads(body).get("deleted_total") or 0)
                except (ValueError, TypeError) as exc:
                    # F-38：HTTP 200 但 body 坏掉 ≠ 删成功。以前记 -1 且
                    # report.ok 仍为 True，页面会误报「彻底遗忘成功」。
                    out["deleted"][key] = -1
                    out["ok"] = False
                    out["errors"].append(
                        f"删会话 {sid[:12]} (Bot {bot_id[:8]}) 返回体不是有效 JSON：{exc!r}；body={body[:120]}"
                    )
            elif status == 404:
                out["skipped"].append(key)   # 宿主那边的会话本来就不存在 = 幂等
            elif status == 503 and "未运行" in body:
                # ⚠️ Bot 停着 ⇒ 宿主代理连不上它自己的 WebUI（503「此 Bot 未运行或
                #    尚未就绪」）。这**不是删除失败**，是「这条通路用不了」：
                #    调用方对停着的 Bot 走直连补删（purge_sessions_direct），
                #    记成 skipped 即可，不该让兜底提示栏飘「彻底遗忘失败」的假警
                #    （2026-12-01 用户实测）。
                out["skipped"].append(key)
                if bot_id not in out["not_running"]:
                    out["not_running"].append(bot_id)
            else:
                out["ok"] = False
                out["errors"].append(f"删会话 {sid[:12]} (Bot {bot_id[:8]}) 失败 HTTP {status}：{body[:200]}")
    return out

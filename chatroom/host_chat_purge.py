# -*- coding: utf-8 -*-
"""「忘记」在**宿主聊天记录**这一层也做成真的（2026-12-09 国强拍板）。

背景
----
记忆库段落 / 事实账本 / 画像快照都已真删（``memory_forget.py``），但**宿主聊天
记录 ``mai_messages`` 一条不删** ⇒ 宿主每轮现算的「聊天印象」仍会带上被抹掉
那段，「忘记」在聊天记录这一层是假的。用户拍板：聊天记录这一层能删就删。

★ 现行口径（2026-12-27 国强拍板：失忆窗口退役，判据改为「本次回退的区间」）：
  不再读落盘的隐藏窗口（`hidden_window` 表 / `TimelineState.boundary_ts`），
  区间由调用方按**本次回退点**显式传入 ``(boundary_ts, until)``
  （`service._host_chat_purge(state, boundary=..., until=...)`，
  until 取回退时刻并合并宿主 /clear 标记落点）；缺参数就跳过，绝不退回累计窗口。
  旧事故：把历次回退并集窗口（左界被拉到 12-22）当判据，会把回退点之前其他私聊
  的记录也物理删掉。

口径（区间语义与旧 ``timeline.TimelineState.is_hidden`` 一致，不另立一套）
------------------------------------------------------------------------
- 只删区间 ``(boundary_ts, hidden_until_ts]`` 内的真实时刻消息（左开右闭）；
- 只删**本 Bot 的全部聊天流**（与 ``_swept_for_bot`` 删记忆用同一份流清单）；
- 区间之外（回退之前更早的记录，以及之后新产生的对话）**一个字不动**。

⚠️ 物理删：``mai_messages`` 没有 ``is_deleted`` 字段，**不可回收**。
⚠️ 任何失败只写日志 + 返回报告，**绝不阻断**时间线回退（回退本身已经落盘）。
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_log = logging.getLogger(__name__)

#: 单次删除的 id 批大小（SQLite 变量上限 999，留足余量）
_CHUNK = 500


def _parse_ts(value: Any) -> Optional[float]:
    """把 ``mai_messages.timestamp`` 解析成 epoch。

    宿主存的是**本地时间的 ISO 字符串**（``2026-12-09 01:35:40.296136``），
    个别行可能是 epoch 数字。解析不了返回 None（那一行不删，宁少删不错删）。
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        # naive 本地时间 → epoch（与宿主写入端同口径）
        return datetime.fromisoformat(text).timestamp()
    except (ValueError, OSError, OverflowError):
        return None


def host_messages_db(workspace: Any) -> Path:
    return Path(workspace) / "data" / "MaiBot.db"


def delete_host_message_by_id(workspace: Any, message_id: str) -> Dict[str, Any]:
    """★ 2026-12-28（方案 B）：按宿主 ``message_id`` 精确删一行 ``mai_messages``。

    用于「停止本轮 / 回档后到达的迟到回复」——Collector 按方案 B 不把它写进账本
    页面，它在宿主聊天记录里也不能留（否则宿主拼上下文、摘要写回时还会带上它）。
    只删这一行（``message_id`` 唯一），不按时间窗扫，绝无误伤新消息的风险。
    """
    report: Dict[str, Any] = {"ok": False, "deleted": 0, "reason": ""}
    mid = str(message_id or "").strip()
    if not mid:
        report["reason"] = "缺 message_id"
        return report
    path = host_messages_db(workspace)
    if not path.is_file():
        report["reason"] = "宿主聊天库不存在：%s" % path
        return report
    try:
        con = sqlite3.connect(str(path), timeout=10.0)
    except Exception as exc:  # noqa: BLE001
        report["reason"] = "打开宿主聊天库失败：%r" % (exc,)
        return report
    try:
        cur = con.execute("DELETE FROM mai_messages WHERE message_id = ?", (mid,))
        deleted = int(cur.rowcount or 0)
        con.commit()
        report["deleted"] = deleted
        report["ok"] = True
        return report
    except Exception as exc:  # noqa: BLE001
        try:
            con.rollback()
        except Exception:  # noqa: BLE001
            pass
        report["reason"] = "删除失败：%r" % (exc,)
        return report
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass


def purge_host_messages(
    workspace: Any,
    session_ids: Sequence[str],
    boundary_ts: float,
    hidden_until_ts: float,
    *,
    dry_run: bool = False,
    limit: int = 200000,
) -> Dict[str, Any]:
    """删掉本 Bot 各流在本次回退区间 ``(boundary_ts, hidden_until_ts]`` 内的宿主聊天记录。

    现行调用方为 ``service._host_chat_purge``（参数由本次回退点得出，非落盘隐藏窗口）。

    :param workspace: 宿主实例根（含 ``data/MaiBot.db``）
    :param session_ids: 要清理的宿主 ``session_id`` 清单（= 该 Bot 的全部流）
    :param boundary_ts: 隐藏区间左界（**开**）
    :param hidden_until_ts: 隐藏区间右界（**闭**）
    :param dry_run: 只统计不删
    :returns: ``{ok, matched, deleted, dry_run, sessions, samples, reason}``
    """
    report: Dict[str, Any] = {
        "ok": False,
        "matched": 0,
        "deleted": 0,
        "dry_run": bool(dry_run),
        "sessions": [str(s) for s in (session_ids or []) if str(s or "").strip()],
        "samples": [],
        "reason": "",
    }
    try:
        b = float(boundary_ts)
        u = float(hidden_until_ts)
    except (TypeError, ValueError):
        report["reason"] = "隐藏窗口时间非法"
        return report
    if not (b > 0 and u > b):
        report["ok"] = True
        report["reason"] = "隐藏窗口为空"
        return report
    sids = report["sessions"]
    if not sids:
        report["ok"] = True
        report["reason"] = "没有可清理的聊天流"
        return report

    path = host_messages_db(workspace)
    if not path.is_file():
        report["reason"] = "宿主聊天库不存在：%s" % path
        return report

    try:
        con = sqlite3.connect(str(path), timeout=10.0)
    except Exception as exc:  # noqa: BLE001
        report["reason"] = "打开宿主聊天库失败：%r" % (exc,)
        return report

    try:
        con.row_factory = sqlite3.Row
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mai_messages'"
        ).fetchone():
            report["reason"] = "宿主聊天库没有 mai_messages 表"
            return report

        ph = ",".join(["?"] * len(sids))
        hit_ids: List[Any] = []
        try:
            scan_limit = max(0, int(limit))
        except (TypeError, ValueError):
            scan_limit = 200000
        last_rid = 0
        scanned = 0
        while scanned < scan_limit:
            page_size = min(2000, scan_limit - scanned)
            page_rows = con.execute(
                "SELECT rowid AS _rid, id, session_id, timestamp, user_nickname, "
                "       substr(processed_plain_text, 1, 60) AS preview "
                "FROM mai_messages WHERE session_id IN (%s) AND rowid > ?"
                " ORDER BY rowid LIMIT ?" % ph,
                list(sids) + [last_rid, page_size],
            ).fetchall()
            if not page_rows:
                break
            last_rid = int(page_rows[-1]["_rid"])
            scanned += len(page_rows)
            for row in page_rows:
                ts = _parse_ts(row["timestamp"])
                if ts is None:
                    continue
                if b < ts <= u:
                    hit_ids.append(row["id"])
                    if len(report["samples"]) < 5:
                        report["samples"].append(
                            "%s %s %s" % (row["timestamp"], row["user_nickname"] or "", row["preview"] or "")
                        )
            if len(page_rows) < page_size:
                break
        report["matched"] = len(hit_ids)
        if dry_run or not hit_ids:
            report["ok"] = True
            if not hit_ids:
                report["reason"] = "隐藏区间内没有宿主聊天记录"
            return report

        deleted = 0
        try:
            for i in range(0, len(hit_ids), _CHUNK):
                chunk = hit_ids[i : i + _CHUNK]
                cph = ",".join(["?"] * len(chunk))
                cur = con.execute(
                    "DELETE FROM mai_messages WHERE id IN (%s)" % cph, chunk
                )
                deleted += int(cur.rowcount or 0)
            con.commit()
        except Exception as exc:  # noqa: BLE001
            con.rollback()
            report["reason"] = "删除失败：%r" % (exc,)
            return report

        report["deleted"] = deleted
        report["ok"] = True
        _log.info(
            "[聊天室][真删聊天记录] 隐藏区间 (%s, %s] 内：命中 %d 条 / 删 %d 条（流 %d 条）",
            b, u, report["matched"], deleted, len(sids),
        )
        return report
    except Exception as exc:  # noqa: BLE001
        report["reason"] = "清理宿主聊天记录失败：%r" % (exc,)
        return report
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass

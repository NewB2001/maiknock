# -*- coding: utf-8 -*-
"""「被时光机抹掉的那段时间」到底在宿主记忆里留下了什么 —— 只读盘点（兜底用）。

★ 现行口径（2026-12-27 国强拍板：失忆窗口 / 失忆声明退役）：
  正常回档已改为**全流深清**（`memory_forget.run_deep`：段落 + 账本 + 画像 + 关系等）
  + 宿主聊天记录真删 + 清宿主内存上下文（见 `timeline.py` 模块头）⇒ 不再挂隐藏窗口。
  `plugin._f2_state_for` 每轮会 `clear_hidden_window` 清空窗口字段 ⇒ 插件 hook 路径下
  不会调用 `plugin._hidden_memory_index`；只有直接调用/手工构造带窗口 state 时才会。
  ⇒ 本模块是 **R-18b 隐藏窗口期兜底过滤**的只读探针来源，正常回退后不会触发。

**为什么需要它（2026-12-09 用户追问「为什么 Bot 提取记忆还要精心挑选」，历史背景）**

宿主的三路记忆注入（启发式记忆 / 人物画像 / 图片记忆）是在 planner 请求
**之前**由宿主自己算好的（`reasoning_engine.py:703`），插件只能在
`maisaka.planner.before_request` 里事后处理。而注入文本里**没有任何时间戳**
⇒ 当时插件无法从文本判断哪一条来自被抹掉的时段 ⇒ 旧版只能「整段屏蔽」，
把窗口之外的合法记忆一起丢掉（用户实测：宿主算 17.5 秒、插件下一行就整段丢）。

本模块提供**精确判据**：直接**只读**打开宿主记忆库
（`<实例根>/data/a-memorix/metadata/metadata.db`），找出落在隐藏窗口内的
段落，得到：

- ``probes``：这些段落的正文探针（逐条匹配注入文本用）
- ``claim_ids``：这些段落带出来的 fact claim（判断画像快照是否被污染用）
- ``profile_dirty``：是否有画像快照引用了这些 claim
- ``observation_probes``：窗口内产生的图片观察文本探针

⚠️ **时间口径说明**：本模块使用独立的窗口判据，按 ``event_time_start`` /
``created_at`` 落在 ``(b, u]`` 内逐字段筛选（见下方 SQL）。它与现行回退清理
`memory_forget.collect_all_after` / `_purge_after_db` 的判据**不同**：
后者按单点 ``target_ts`` 切，摘要按 ``COALESCE(event_time_end, event_time_start) > T``
整条删、人物事实按 ``created_at > T``，且不限定 chat_id。本模块正常流程不触发
（见上），不要把它当成回退清理判据。
⚠️ **全程只读**（``file:...?mode=ro``），绝不写宿主记忆库。
⚠️ 读不到 / 出错 ⇒ ``ok=False`` ⇒ 调用方退回「整段屏蔽」（宁多丢不可漏，
   绝不因为新逻辑失效而放行被抹掉的记忆）。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

_log = logging.getLogger(__name__)

#: 注入文本里宿主会做的截断长度（heuristic_injector._format_reference 用 180）
_HOST_TRUNCATE = 180

#: 匹配探针长度：取段落正文前 N 个字符做「包含」判定。
#: 60 字足够具体（避免把无关条目误判成被抹掉的），又短于宿主截断长度。
_PROBE_LEN = 60

_WS_RE = re.compile(r"\s+")


def normalize(text: Any) -> str:
    """折叠所有空白（含换行）并去掉首尾 —— 与宿主 `_format_reference` 同口径。"""
    return _WS_RE.sub(" ", str(text or "")).strip()


def make_probe(text: Any) -> str:
    """把段落正文变成匹配探针；太短（<8 字）直接丢弃，避免误伤。"""
    norm = normalize(text)
    if len(norm) < 8:
        return ""
    return norm[:_PROBE_LEN]


@dataclass
class HiddenMemoryIndex:
    """隐藏窗口兜底盘点的结果（现行正常流程不触发）。``ok=False`` 时调用方必须退回整段屏蔽。"""

    ok: bool = False
    reason: str = ""
    #: 窗口内段落的匹配探针
    probes: List[str] = field(default_factory=list)
    #: 窗口内段落带出来的 fact claim
    claim_ids: Set[str] = field(default_factory=set)
    #: 是否有画像快照引用了窗口内的 claim
    profile_dirty: bool = False
    #: 窗口内产生的图片观察文本探针
    observation_probes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        """给 planner_processor 用的纯数据形态（该模块不 import 本模块）。"""
        return {
            "ok": bool(self.ok),
            "reason": self.reason,
            "probes": list(self.probes),
            "profile_dirty": bool(self.profile_dirty),
            "observation_probes": list(self.observation_probes),
        }

    def all_probes(self) -> List[str]:
        return list(self.probes) + list(self.observation_probes)


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    return bool(
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def build_hidden_memory_index(
    instance_root: Any,
    boundary_ts: float,
    hidden_until_ts: float,
    *,
    limit: int = 500,
) -> HiddenMemoryIndex:
    """盘点隐藏窗口 ``(boundary_ts, hidden_until_ts]`` 内在宿主记忆库留下的东西。

    仅由 ``plugin._hidden_memory_index`` 在传入的 state 带隐藏窗口时调用；
    插件 hook 每轮已清窗口，故正常流程不触发（R-18b 兜底）。

    :param instance_root: 本 Bot 的实例根（其下有 ``data/a-memorix/metadata/metadata.db``）
    :param boundary_ts: 隐藏左界（**开区间** —— 左界那一幕本身留下）
    :param hidden_until_ts: 隐藏右界（**闭区间**）
    :returns: :class:`HiddenMemoryIndex`；任何异常都收敛成 ``ok=False``
    """
    idx = HiddenMemoryIndex()
    try:
        root = Path(instance_root)
    except Exception as exc:  # noqa: BLE001
        idx.reason = f"实例根不可用：{exc!r}"
        return idx

    db_path = root / "data" / "a-memorix" / "metadata" / "metadata.db"
    if not db_path.is_file():
        idx.reason = f"记忆库不存在：{db_path}"
        return idx

    try:
        b = float(boundary_ts)
        u = float(hidden_until_ts)
    except (TypeError, ValueError):
        idx.reason = "隐藏窗口时间非法"
        return idx
    if not (b > 0 and u > b):
        idx.reason = "隐藏窗口为空"
        return idx

    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    except Exception as exc:  # noqa: BLE001
        idx.reason = f"打开记忆库失败：{exc!r}"
        return idx

    try:
        con.row_factory = sqlite3.Row
        if not _table_exists(con, "paragraphs"):
            idx.reason = "记忆库没有 paragraphs 表"
            return idx

        # 本模块自己的窗口判据（历史派生自 2026-12-05 版 memory_forget.collect，
        # 现行 collect 已改 COALESCE(event_time_end, event_time_start) 单点判据，不要混同）：
        #   event_time_start 落在 (b, u] 或 created_at 落在 (b, u] 都算。
        # ⚠️ 刻意**不按 chat_id 限定**：时光机时间线是**每只 Bot 一份**
        #    （tl_self.json），回退对这只 Bot 的所有流一起生效 ⇒ 别的流在窗口内
        #    产生的段落同样属于「已被抹掉」的内容。
        rows = con.execute(
            """
            SELECT content, metadata
            FROM paragraphs
            WHERE (is_deleted IS NULL OR is_deleted = 0)
              AND (
                    (event_time_start IS NOT NULL
                     AND event_time_start > ? AND event_time_start <= ?)
                 OR (created_at IS NOT NULL
                     AND created_at > ? AND created_at <= ?)
              )
            ORDER BY COALESCE(event_time_start, created_at) ASC
            LIMIT ?
            """,
            (b, u, b, u, int(limit)),
        ).fetchall()

        for row in rows:
            probe = make_probe(row["content"])
            if probe:
                idx.probes.append(probe)
            try:
                meta = json.loads(row["metadata"] or "{}")
            except (ValueError, TypeError):
                meta = {}
            raw_claims = meta.get("fact_claim_ids") or []
            if not isinstance(raw_claims, list):
                raw_claims = [raw_claims]
            for cid in raw_claims:
                cid = str(cid or "").strip()
                if cid:
                    idx.claim_ids.add(cid)

        # 图片观察：窗口内生成的观察文本同样属于被抹掉的内容
        if _table_exists(con, "image_observations"):
            try:
                obs_rows = con.execute(
                    """
                    SELECT text FROM image_observations
                    WHERE created_at IS NOT NULL AND created_at > ? AND created_at <= ?
                    LIMIT ?
                    """,
                    (b, u, int(limit)),
                ).fetchall()
                for row in obs_rows:
                    probe = make_probe(row["text"])
                    if probe:
                        idx.observation_probes.append(probe)
            except Exception as exc:  # noqa: BLE001
                # 读不到图片观察 ⇒ 保守：当作有污染，交给调用方按 profile_dirty 处理
                _log.warning("[MaiKnock][隐藏记忆盘点] 读图片观察失败：%r", exc)
                idx.observation_probes.append("__READ_FAILED__")

        # 画像快照：只要有任何快照引用了窗口内的 claim ⇒ 画像被污染
        if _table_exists(con, "person_profile_snapshots"):
            try:
                snap_rows = con.execute(
                    "SELECT fact_claim_ids_json FROM person_profile_snapshots"
                ).fetchall()
            except Exception as exc:  # noqa: BLE001
                _log.warning("[MaiKnock][隐藏记忆盘点] 读画像快照失败：%r", exc)
                idx.profile_dirty = True
                snap_rows = []
            for row in snap_rows:
                try:
                    ids = json.loads(row["fact_claim_ids_json"] or "[]")
                except (ValueError, TypeError):
                    continue
                if not isinstance(ids, list):
                    continue
                for cid in ids:
                    if str(cid or "").strip() in idx.claim_ids:
                        idx.profile_dirty = True
                        break
                if idx.profile_dirty:
                    break
        else:
            # 没有快照表 ⇒ 无法判断画像是否干净 ⇒ 保守当作脏
            idx.profile_dirty = True

        idx.ok = True
        idx.reason = ""
        return idx
    except Exception as exc:  # noqa: BLE001
        idx.ok = False
        idx.reason = f"盘点隐藏记忆失败：{exc!r}"
        _log.warning("[MaiKnock][隐藏记忆盘点] %s", idx.reason)
        return idx
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass


def line_hits_probes(line: str, probes: Sequence[str]) -> bool:
    """这一行注入文本是否命中任一被抹掉段落的探针。"""
    norm = normalize(line)
    if not norm:
        return False
    for probe in probes:
        if not probe:
            continue
        if probe == "__READ_FAILED__":
            continue
        if probe in norm:
            return True
    return False

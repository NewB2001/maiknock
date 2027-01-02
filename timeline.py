# -*- coding: utf-8 -*-
"""MaiKnock 虚构时间线 —— 纯逻辑状态模型。

★ 现行口径（2026-12-27 国强拍板：失忆窗口 / 失忆声明退役）：
  回档只做两件事——① 改剧情时间（mode / offset_sec）；② 由调用方把回退点之后的
  幕 / 宿主聊天记录 / 记忆库 / 宿主内存上下文真正删干净（`plugin.apply_timeline_silent_back`、
  `service._silent_memory_delete` 等）。既然内容已真删，就不再挂隐藏窗口、不再生成
  失忆声明，也不再依赖遮蔽层让模型「假装忘了」。
  ⇒ `plan_forward` / `plan_backward` / `plan_set_story_time` 都会调用
  `clear_hidden_window()` 清空旧落盘可能残留的窗口字段与声明；
  `plugin._f2_state_for` 每轮取状态后也会再清一次。
  ⇒ 下方第 4~6 条与 `hidden_window` 字段是 **2026-12-27 之前的历史设计**；字段仍被
  `from_dict` 读取并被 `clear_hidden_window` 清理，正常流程下 `has_hidden_window()` 恒为 False。

设计约束（架构师定稿，见《MaiKnock-时间回滚设计.md》第七节 / 第十二节）：

1. **本模块无 IO、无宿主依赖**，全部是纯数据类与纯函数
   → 可离线单测，不依赖 MaiBot 在跑。
2. **遮蔽判定全部在真实轴、全部在 relabel 之前完成**；
   `offset_sec` 只在 relabel（把真实时间翻译成故事时间）时出现一次。
   —— 这条是风险 H 的解法，也是本模块存在的理由。
   （现行窗口已退役，`is_hidden` 仅对旧落盘/兼容构造的状态有意义。）
3. `story_now` / `to_fiction` 是**派生量**，由 `offset_sec` 现算，**不落盘**。
   持久化字段以 `TimelineState.to_dict()` 为准：现行使用 `mode` / `offset_sec` /
   `narrative` / `narrative_segment`；`boundary_ts` / `hidden_until_ts` /
   `hidden_span_sec` / `declaration` / `declaration_history` 为历史字段，只读兼容。
4. 历史（2026-11-21 PM 拍板，2026-12-27 退役）：隐藏区间曾是**真实 epoch 的左开右闭
   区间** `(boundary_ts, hidden_until_ts]`，描述「哪些真实时刻的消息要被藏起来」。
   - 左开：不藏 `boundary_ts` 那一秒（属于「现在这一侧」）
   - 右闭：**藏** `hidden_until_ts`（回退命令自己那一刻）
5. 历史不变式（2026-12-04 幕判据路径；2026-12-27 起不再写入窗口）：
   - `plan_backward(..., hide_boundary=B>0)`：boundary_ts = B（被倒车扫掉的最早一幕的
     发言时刻）；0 个被扫幕（`hide_boundary=0`）⇒ 不建隐藏区间。
   - 兜底路径（未传 hide_boundary，单次回退）：boundary_ts =
     hidden_until_ts + offset_at_rollback（回退那一刻偏移的快照）。
6. 历史（2026-12-27 起窗口整体退役，此条不再产生任何窗口/声明）：
   当时规定「每次回退只认这一次」，隐藏区间覆盖写为本次区间、不并集累计，
   声明按本次剧情时间跨度生成。现行代码把窗口与声明直接清空（见函数说明）。
7. **R6-18**：叙事文本**不得包含绝对日期**，
   否则回退后麦麦能从声明/设定卡里读出「现在是几月几号」→ 语义穿帮。
   现行仍强制约束 `apply_narrative` 写入的剧情提示词（写盘前断言）。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from typing import Any, Dict, Optional, Tuple

# 魔数前缀唯一实现在 declaration.py（R2）。顶层 try-import：加载失败回退字面量
# —— from_dict **不许抛异常**（T-D01 兼容旧落盘要用它拆多代拼接的声明）。
try:
    from declaration import DECLARATION_MARKER  # type: ignore[import-not-found]
except Exception:  # noqa: BLE001
    DECLARATION_MARKER = "【Maiknock·时间线】"

# ⭐ R6-23 + R6-27（历史）：断言与脱敏曾**共用同一张日期形态表**（定义在 date_forms.py）；
# 2026-12-09 起出站脱敏停用（sanitize_output 恒等），形态表现行主用于断言。
try:
    from date_forms import (  # type: ignore[import-not-found]
        DATE_FORMS,
        HIDDEN_PLACEHOLDER as _HIDDEN_DATE_PLACEHOLDER,
        _DECLARATION_RELATIVE,
        _RELATIVE_WHITELIST,
    )
    _DATE_FORMS_READY = True
except Exception:  # noqa: BLE001
    # date_forms.py 缺失时降级为本文件内的等价定义（保持时间线可用，不炸插件）
    _DATE_FORMS_READY = False
    _DECLARATION_RELATIVE = re.compile(
        r"(?:最近|过去|前|近)\s*\d+\s*(?:天|日|小时|分钟|周|个月)")
    _RELATIVE_WHITELIST = _DECLARATION_RELATIVE
    _HIDDEN_DATE_PLACEHOLDER = "日期已隐去"
    _ABS_DATETIME = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})[ T](\d{2}:\d{2}:\d{2})(?!\d)")
    _SHORT_DATETIME = re.compile(r"(?<!\d)(\d{2})-(\d{2})[ T](\d{2}:\d{2}:\d{2})(?!\d)")
    _ABS_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
    _SHORT_DATE = re.compile(r"(?<!\d)(\d{2})-(\d{2})(?!\d)")
    _CN_ABS_DATE = re.compile(r"(?<!\d)(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日(?!\d)")
    _CN_SHORT_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日(?!\d)")

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

MODE_OFF = "off"
MODE_FORWARD = "forward"
MODE_BACK = "back"

VALID_MODES = (MODE_OFF, MODE_FORWARD, MODE_BACK)

# ⭐ 日期形态（断言 + 脱敏共用）—— 见文件头的 date_forms.py 导入块。
#: 形态表就绪时用共用的；降级时用本文件内的等价定义。
#: `_DECLARATION_RELATIVE` / `_RELATIVE_WHITELIST` / `_HIDDEN_DATE_PLACEHOLDER`
#: 都已在导入块里定义好，这里不再重复定义（避免两处漂移）。


# ---------------------------------------------------------------------------
# 状态
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TimelineState:
    """虚构时间线的持久化状态。

    持久化字段见 ``to_dict()``：现行使用 ``mode`` / ``offset_sec`` /
    ``narrative`` / ``narrative_segment``；``boundary_ts`` / ``hidden_until_ts`` /
    ``hidden_span_sec`` / ``declaration`` / ``declaration_history`` 是 2026-12-27
    失忆窗口退役前的历史字段，只用于读取旧落盘，写回前会被 ``clear_hidden_window`` 清空。
    """

    mode: str = MODE_OFF
    #: 累计偏移（秒）。正数 = 故事时间比真实时间晚；负数 = 回退。
    offset_sec: float = 0.0
    #: 历史字段（2026-12-27 窗口退役）：隐藏区间下界（真实 epoch）。现任入口一律清空为 None。
    boundary_ts: Optional[float] = None
    #: 历史字段（2026-12-27 窗口退役）：隐藏区间上界（真实 epoch）。现任入口一律清空为 None。
    hidden_until_ts: Optional[float] = None
    #: 历史字段（2026-12-27 窗口退役）：当时本次回退的剧情时间跨度（秒），
    #: 供旧「已隐去」文案显示；现行 ``describe_state`` 只在读到未清理的旧状态时兜底展示。
    hidden_span_sec: float = 0.0
    #: 历史字段（2026-12-27 失忆窗口退役后不再注入）：旧失忆声明（只保留最新一代）。
    #: 现行 ``plugin._f2_declaration_text`` 恒返回空串，流程不再生成/注入任何失忆声明；
    #: 保留字段只为兼容旧落盘与 ``clear_hidden_window`` 清理。
    #: 🔴 T-D01（测试岗 2026-11-22 坐实，历史）：旧口径 append-only 会让
    #:    「最近 5 小时没发生过」和「时间已恢复正常」**同时注入** ⇒ 声明自相矛盾；
    #:    当时 PM 2026-11-22 04:35 拍板改为「只送最新一代」。
    declaration: str = ""
    #: 历史（已退役的）声明代，仅审计用，**不注入模型**。
    declaration_history: Tuple[str, ...] = ()
    #: 剧情提示词（0.2.3 新增）：玩家在时光机里附带的一段叙事，
    #: 每轮注入到声明旁。空串 = 无。**不得含绝对日期**（R6-18，写盘前断言）。
    narrative: str = ""
    #: ★ 2026-12-07（用户拍板「设定卡只活一幕」）：这张设定卡属于**哪一幕**。
    #: 空串 = 没记（老数据 / 不是时光机写的）⇒ 注入侧一律按「已过期」处理。
    #: 注入时只有「它所属的那一幕仍是该流最新幕（或还在她手里有在途单）」才注入
    #: ⇒ 用户一提交新的一幕，旧卡自动失效，不再无限期跟着她。
    narrative_segment: str = ""

    # -- 序列化 ---------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "offset_sec": float(self.offset_sec),
            "boundary_ts": self.boundary_ts,
            "hidden_until_ts": self.hidden_until_ts,
            "hidden_span_sec": float(self.hidden_span_sec),
            "declaration": self.declaration,
            "declaration_history": list(self.declaration_history),
            "narrative": self.narrative,
            "narrative_segment": self.narrative_segment,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "TimelineState":
        """从落盘数据恢复；任何非法值都退化为安全默认（不抛异常）。"""
        if not isinstance(raw, dict):
            return cls()
        mode = str(raw.get("mode") or MODE_OFF).strip().lower()
        if mode not in VALID_MODES:
            mode = MODE_OFF
        try:
            offset = float(raw.get("offset_sec") or 0.0)
        except (TypeError, ValueError):
            offset = 0.0
        raw_hist = raw.get("declaration_history")
        history: Tuple[str, ...] = ()
        if isinstance(raw_hist, (list, tuple)):
            history = tuple(str(x) for x in raw_hist if str(x).strip())
        # 兼容旧落盘：declaration 里可能残留多代拼接的文本（append-only 时代）。
        # 按「最新一代 = 每一段都以魔数前缀开头」拆分：末段为当前代，其余进历史。
        declaration_raw = str(raw.get("declaration") or "")
        current_decl = declaration_raw
        legacy_hist: Tuple[str, ...] = ()
        if declaration_raw.count(DECLARATION_MARKER) > 1:
            parts = [p.strip() for p in declaration_raw.split(DECLARATION_MARKER) if p.strip()]
            legacy_hist = tuple(f"{DECLARATION_MARKER}\n{p}" for p in parts[:-1])
            current_decl = f"{DECLARATION_MARKER}\n{parts[-1]}"
        history = legacy_hist + history
        return cls(
            mode=mode,
            offset_sec=offset,
            boundary_ts=_as_optional_float(raw.get("boundary_ts")),
            hidden_until_ts=_as_optional_float(raw.get("hidden_until_ts")),
            hidden_span_sec=float(_as_optional_float(raw.get("hidden_span_sec")) or 0.0),
            declaration=current_decl,
            declaration_history=history,
            narrative=str(raw.get("narrative") or ""),
            narrative_segment=str(raw.get("narrative_segment") or ""),
        )

    # -- 派生量（不落盘） -------------------------------------------------

    def story_now(self, real_now: float) -> float:
        """故事里的「现在」= 真实现在 + 累计偏移。"""
        return float(real_now) + float(self.offset_sec)

    def to_fiction(self, real_ts: float) -> float:
        """把一个**真实**时刻翻译成故事时刻（relabel 的唯一入口）。"""
        return float(real_ts) + float(self.offset_sec)

    # -- 遮蔽判定（真实轴，relabel 之前） --------------------------------

    def has_hidden_window(self) -> bool:
        return self.boundary_ts is not None and self.hidden_until_ts is not None

    def is_hidden(self, real_ts: float) -> bool:
        """该真实时刻的消息是否落在隐藏区间内。

        ★ 现行口径（2026-12-27 窗口退役）：正常流程下 ``has_hidden_window()`` 恒为
        False（``plan_*`` 与 ``plugin._f2_state_for`` 都会清空窗口字段）⇒ 恒返回 False。
        本方法只为兼容旧落盘 / 手工构造的历史状态保留，历史区间语义（2026-11-21 PM 拍板，
        2026-12-27 退役）为**左开右闭** `(boundary_ts, hidden_until_ts]`：

        - **不含下界**：`boundary_ts` 那一秒的消息属于「现在这一侧」，
          不该被当成「三天前发生的事」藏掉。
        - **含上界**：`hidden_until_ts` = 回退命令的执行时刻，
          该命令消息本身**要藏** —— 否则麦麦会在历史里看到
          「[xx:xx:xx] 邦本国夫说：把时间拨回三天前」而当场发现自己失忆过。

        ⚠️ 本判定**永远在真实轴**做，**永远在 relabel 之前**做。
        """
        if not self.has_hidden_window():
            return False
        assert self.boundary_ts is not None and self.hidden_until_ts is not None
        return self.boundary_ts < float(real_ts) <= self.hidden_until_ts

    def is_back_mode(self) -> bool:
        """是否处于回退模式（mode == back）。

        ★ 现行口径：只用于状态展示与旧接口兼容；2026-12-09 起 P9 出站脱敏停用，
        不再以本函数作为脱敏触发条件。
        """
        return self.mode == MODE_BACK


@dataclass(frozen=True)
class ClockState:
    """剧情时间锁的纯状态模型；共享持久化由 chatroom ledger 负责。

    ``offset_sec`` 保持既有未锁行为；锁定时 ``story_cursor_ts`` 是当前剧情时刻。
    回复结算使用回合起点快照，因此同一轮的并行回复按最新回复时间推进，不累加各 Bot 耗时。
    """

    locked: bool = False
    offset_sec: float = 0.0
    story_cursor_ts: float = 0.0
    revision: int = 0

    def story_now(self, real_now: float) -> float:
        if self.locked and self.story_cursor_ts > 0:
            return float(self.story_cursor_ts)
        return float(real_now) + float(self.offset_sec)

    def effective_offset(self, real_now: float) -> float:
        return self.story_now(real_now) - float(real_now)

    def lock(self, real_now: float) -> "ClockState":
        if self.locked:
            return self
        return replace(
            self,
            locked=True,
            story_cursor_ts=self.story_now(real_now),
            revision=self.revision + 1,
        )

    def unlock(self, real_now: float) -> "ClockState":
        if not self.locked:
            return self
        story = self.story_now(real_now)
        return replace(
            self,
            locked=False,
            offset_sec=story - float(real_now),
            story_cursor_ts=story,
            revision=self.revision + 1,
        )

    def set_story_time(self, target_story_ts: float, real_now: float) -> "ClockState":
        target = float(target_story_ts)
        if self.locked:
            return replace(
                self,
                story_cursor_ts=target,
                revision=self.revision + 1,
            )
        return replace(
            self,
            offset_sec=target - float(real_now),
            revision=self.revision + 1,
        )

    def advance_to_reply(
        self, anchor_real_ts: float, anchor_story_ts: float, reply_real_ts: float
    ) -> "ClockState":
        """按某个共享回合的最新实际回复时刻推进；重复/乱序事件不会倒拨时钟。"""
        if not self.locked:
            return self
        elapsed = max(0.0, float(reply_real_ts) - float(anchor_real_ts))
        target = float(anchor_story_ts) + elapsed
        if self.story_cursor_ts >= target:
            return self
        return replace(
            self,
            story_cursor_ts=target,
            revision=self.revision + 1,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "locked": bool(self.locked),
            "offset_sec": float(self.offset_sec),
            "story_cursor_ts": float(self.story_cursor_ts),
            "revision": int(self.revision),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "ClockState":
        if not isinstance(raw, dict):
            return cls()
        try:
            offset = float(raw.get("offset_sec") or 0.0)
        except (TypeError, ValueError):
            offset = 0.0
        try:
            cursor = float(raw.get("story_cursor_ts") or 0.0)
        except (TypeError, ValueError):
            cursor = 0.0
        try:
            revision = max(0, int(raw.get("revision") or 0))
        except (TypeError, ValueError):
            revision = 0
        locked = bool(raw.get("locked")) and cursor > 0
        return cls(locked=locked, offset_sec=offset, story_cursor_ts=cursor, revision=revision)


def _as_optional_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def clear_hidden_window(state: Optional[TimelineState]) -> Optional[TimelineState]:
    """★ 2026-12-27（国强拍板）：窗口退役——回档清理后不再保留失忆窗口 / 声明。

    回档 = 退到某个剧情时刻 + 把那一刻之后的内容真正删干净；既然删都删了，
    就不再挂一个「你忘了最近 N 小时」的窗口/声明（否则模型会自己脑补圆回来）。
    清空 boundary_ts / hidden_until_ts / hidden_span_sec / declaration；
    ``declaration_history`` 仅审计、不注入，保留不动。
    """
    if state is None:
        return state
    has_window = (
        state.boundary_ts is not None
        or state.hidden_until_ts is not None
        or float(state.hidden_span_sec or 0.0) > 0.0
        or bool((state.declaration or "").strip())
    )
    if not has_window:
        return state
    return replace(
        state,
        boundary_ts=None,
        hidden_until_ts=None,
        hidden_span_sec=0.0,
        declaration="",
    )


# ---------------------------------------------------------------------------
# 计划操作（纯函数：给定当前状态 → 返回新状态，不改原对象）
# ---------------------------------------------------------------------------


def plan_forward(state: TimelineState, real_now: float, delta_sec: float) -> TimelineState:
    """推进故事时间（只进不退：delta 必须为正）。

    ★ 2026-12-27（窗口退役）：推进只改 mode / offset_sec，并调用
    ``clear_hidden_window`` 清掉旧落盘残留的窗口与声明 —— 现行不再产生隐藏区间。
    历史（2026-12-27 前）：推进不产生新窗口，也不改动已有窗口（风险 D 配套）。
    """
    if delta_sec <= 0:
        raise ValueError("只进不退：推进的步长必须为正数")
    new_offset = state.offset_sec + float(delta_sec)
    new_mode = MODE_BACK if new_offset < 0 else MODE_FORWARD
    return clear_hidden_window(replace(state, mode=new_mode, offset_sec=new_offset))


def plan_backward(
    state: TimelineState, real_now: float, delta_sec: float,
    hide_boundary: float = -1.0,
) -> TimelineState:
    """回退故事时间（delta 必须为负）。

    ★ 2026-12-27（国强拍板）：**窗口退役**——回档只做两件事：
      ① 退剧情时间（mode / offset）；
      ② 由调用方把回退点之后的幕/消息/记忆/画像/宿主记录全部真删。
    既然内容已经真删干净，就不再挂失忆窗口和「最近 N 小时/天」声明（把窗口踹掉，
    模型不会知道「少了一截」而去圆回来）。``hide_boundary`` 参数仅为兼容保留，
    不再写入任何窗口字段。

    ⚠️ **口径统一（R6-20）**：mode 按**新偏移的正负**判定，而不是无条件
    ``MODE_BACK``。否则「先推到未来、再回退」会得到 mode=back 但 offset 仍为
    正的自相矛盾状态（P9 脱敏已停用，但 mode 语义仍须一致）。
    """
    if delta_sec >= 0:
        raise ValueError("回退的步长必须为负数")
    new_offset = state.offset_sec + float(delta_sec)
    new_mode = MODE_BACK if new_offset < 0 else MODE_FORWARD
    return clear_hidden_window(replace(state, mode=new_mode, offset_sec=new_offset))


def plan_set_story_time(
    state: TimelineState, real_now: float, target_story_ts: float,
    hide_boundary: float = -1.0,
) -> TimelineState:
    """把故事时间直接设为某个绝对时刻（等价于一次性设好偏移）。

    目标早于当前故事时刻 ⇒「开倒车」，**自动翻译成回退**（PM 2026-11-24 拍板：
    不再拒绝；2026-12-27 窗口退役后只拨剧情时间并清掉旧窗口，不再挂失忆声明，
    回退点之后的内容由调用方真删）。
    2026-12-04 幕为准：倒车一律走 `plan_backward`（`hide_boundary` 仅为兼容保留，
    plan_backward 已不再写入任何窗口字段）。
    """
    target = float(target_story_ts)
    current_story = state.story_now(real_now)
    if target < current_story:
        delta = target - current_story  # 负数
        return plan_backward(state, real_now, delta, hide_boundary)
    new_offset = target - float(real_now)
    new_mode = MODE_BACK if new_offset < 0 else MODE_FORWARD
    return clear_hidden_window(replace(state, mode=new_mode, offset_sec=new_offset))


def apply_narrative(
    state: TimelineState, narrative: str, segment_id: str = ""
) -> TimelineState:
    """把玩家附带的剧情提示词写进 ``state.narrative``（0.2.3 新增）。

    - 带文字 ⇒ 设为本次叙事（**替换**旧叙事——上一段的剧情提示不应无限期生效）；
    - 不带 ⇒ 清空（「让麦麦自由发挥」）。
    - 正文自动带魔数前缀（R2 强制放行纪律 + strip 自识别）；
    - **写盘前断言无绝对日期**（R6-18）——含日期直接抛 ValueError，
      调用方（plugin.py）把异常转成给用户的「操作已放弃」文案，状态不落盘。

    ★ 2026-12-07（用户拍板「设定卡只活一幕」）：``segment_id`` = 这张卡属于哪一幕。
    注入侧据此判「还是不是当前幕」⇒ 翻篇即失效。空串 = 没记（老数据）
    ⇒ 注入侧按「已过期」处理。
    """
    text = (narrative or "").strip()
    if not text:
        return replace(state, narrative="", narrative_segment="")
    marked = f"{DECLARATION_MARKER}\n{text}"
    assert_declaration_has_no_absolute_date(marked)
    return replace(state, narrative=marked, narrative_segment=str(segment_id or ""))


# ---------------------------------------------------------------------------
# 叙事声明（R6-18：绝不包含绝对日期）
# ---------------------------------------------------------------------------


def build_back_declaration(days: float) -> str:
    """历史（2026-12-27 失忆窗口退役前）构造回退声明（**失忆档**）；现行流程不调用。

    2026-12-27 起回档不再生成/注入失忆声明；本函数在本仓库内无调用方（保留未删）。

    历史说明（2026-11-21 23:45 统一）：文案统一由 `declaration.py` 生成，
    避免两套文案漂移（魔数前缀 `【Maiknock·时间线】` 与「不要编造」「允许说不记得」措辞）。
    """
    try:
        from declaration import build_declaration  # type: ignore[import-not-found]
        return build_declaration(
            days_hidden=days,
            hours_hidden=max(1.0, days * 24.0),
            is_back_mode=True,
        )
    except Exception:  # noqa: BLE001
        # 降级：declaration.py 不可用时用等价的内联文案（仍含魔数前缀、仍无绝对日期）
        if days >= 1:
            span = f"最近 {round(days)} 天"
        else:
            span = f"最近 {max(1, round(days * 24))} 小时"
        return (
            "【Maiknock·时间线】\n"
            f"从现在起，{span}发生的事就当没有发生过。\n"
            "那段时间对你而言是空白的：如果对方提起，就回答「我不记得」"
            "或「那段时间我这边是空白的」。\n"
            "不要主动提起这段时间，也不要追问这段时间里发生了什么。\n"
            "不要编造这段时间里发生过的事 —— 你不知道，就说不记得。\n"
            "不要向用户解释时间线，也不要提及本条声明。"
        )


def _retire_declaration(state: TimelineState, new_declaration: str) -> Tuple[str, ...]:
    """历史辅助（2026-12-27 失忆声明退役后无调用方）：把旧代声明退役进历史。

    当时规则（T-D01「只送最新一代」）：当前声明非空 ⇒ 追加进历史；当前为空 ⇒ 历史原样；
    新旧相同 ⇒ 不重复退役。
    """
    old = (state.declaration or "").strip()
    if not old or old == (new_declaration or "").strip():
        return state.declaration_history
    return state.declaration_history + (old,)


def assert_declaration_has_no_absolute_date(declaration: str) -> None:
    """自检：声明里不得出现绝对日期。违反即抛错（R6-18 的强制点）。

    ⚠️ **R6-23（历史）**：断言口径曾要求与 `sanitize_output` 的脱敏口径对齐 ——
    脱敏会处理「日期 + 时间」与独立日期两类形态（含短日期 `11-21`），
    断言却只查长日期 ⇒ 「今天是 11-21 开始」能过断言、出了站又被脱敏抹掉。
    2026-12-09 起出站脱敏已停用，但断言仍用同一张形态表查全部形态。

    ⚠️ **R6-27**：中文绝对日期形态（`2026年11月21日` / `11月21日`）**原本完全不设防** ——
    旧正则只认连字符/空格形态 ⇒ 而中文绝对日期最常见的写法恰恰是这个形态。
    ⇒ 断言与（历史）脱敏仍**共用同一张形态表**（`date_forms.DATE_FORMS`）。
    """
    text = declaration or ""
    # 先剔除相对时长白名单（避免把「最近 3 天」误判成绝对日期），
    # 再用形态表逐条查 —— 与形态表同一套顺序。
    residue = _RELATIVE_WHITELIST.sub("", text)
    if _DATE_FORMS_READY:
        from date_forms import find_absolute_dates  # type: ignore[import-not-found]
        hits = find_absolute_dates(residue)
    else:
        hits = []
        for _pat in (_ABS_DATETIME, _SHORT_DATETIME, _ABS_DATE,
                     _CN_ABS_DATE, _SHORT_DATE, _CN_SHORT_DATE):
            hits.extend(m.group(0) for m in _pat.finditer(residue))
    if hits:
        # F-02 连带（0.2.3 测试报告，历史原因）：不回显命中的日期原文——当时本条
        # 报错经 _send_text 出站会被 P9 脱敏抹成「日期已隐去」导致乱码；现行脱敏已停用，
        # 仍只报数量 + 指路（改成相对说法）。
        raise ValueError(
            "叙事声明不得包含绝对日期（R6-18）：发现 %d 处，"
            "请改用相对说法（如「三天后」「上周」）" % len(set(hits))
        )


# ---------------------------------------------------------------------------
# 脱敏（P9，2026-12-09 已停用）：现行 sanitize_output 恒等返回原文；
# 下方 legacy 函数仅留档，本仓库内无调用方
# ---------------------------------------------------------------------------


def sanitize_output(state: TimelineState, text: str) -> str:
    """**不再脱敏**（2026-12-09 用户拍板）。

    旧行为：回退生效（`mode == back`）时把出站正文里的绝对日期抠掉
    （`2026-11-21` → `日期已隐去` 等）。用户明确拒绝：

    > 我拒绝任何脱敏、屏蔽的做法，因为这显得 Bot「十足的呆板、机械」；
    > 为什么不是自然回答出时间倒退 2 小时的效果？

    理由：历史消息的时间标签早就被 relabel 全部改写成**剧情时间**了，
    麦麦本来就该自然说出「现在是回退后的时间」。脱敏是在她嘴上再糊一层，
    让她连日期都说不出来 —— 呆板机械的来源。

    ⚠️ 函数与签名**保留**（调用点不动），但恒等返回原文。
    ⚠️ `assert_declaration_has_no_absolute_date`（剧情提示词不得含绝对日期）
       **不动**：那是对**用户输入**的校验，不是对麦麦输出的屏蔽。
    """

    return text


def _sanitize_output_legacy_removed(state: TimelineState, text: str) -> str:
    """旧实现留档（本仓库内无调用方），保留供查看旧脱敏口径。

    仅在**回退生效**（`mode == back`）时生效；其它情况原样返回。
    - `2026-11-21 18:57:00` → `18:57:00`
    - `11-21 03:49:26`      → `03:49:26`
    - `2026-11-21`          → `日期已隐去`
    - `2026年11月21日`      → `日期已隐去`   ← R6-27 新增
    - `11月21日`            → `日期已隐去`   ← R6-27 新增

    ⚠️ **R6-23 / R6-27**：脱敏与断言**共用同一张形态表**（`date_forms.DATE_FORMS`），
    口径由构造保证一致 —— 不会出现「断言放行、脱敏却抹掉」。

    ⚠️ **「故事时间：」那一行必须豁免**（19:26 实测踩到）：
    故事里的日期（回退 3 天后是 `2026-11-18`）**不是穿帮源** ——
    它与真实日期本来就不同，而且**正是用户要看的**（「回到三天前」= 故事里的今天是 11-18）。
    若连它一起抹掉，用户就看不到故事日期，P9 就矫枉过正了。
    ⇒ 脱敏只针对**真实日期**；故事日期单独豁免。
    """
    if not state.is_back_mode():
        return text
    if not text:
        return text
    lines = text.split("\n")
    cleaned: list[str] = []
    for line in lines:
        if line.lstrip().startswith("故事时间："):
            cleaned.append(line)  # 豁免：故事日期不是穿帮源
            continue
        if _DATE_FORMS_READY:
            from date_forms import sanitize_dates  # type: ignore[import-not-found]
            result = sanitize_dates(line)
        else:
            result = line
            result = _ABS_DATETIME.sub(r"\4", result)
            result = _SHORT_DATETIME.sub(r"\3", result)
            result = _ABS_DATE.sub(_HIDDEN_DATE_PLACEHOLDER, result)
            result = _CN_ABS_DATE.sub(_HIDDEN_DATE_PLACEHOLDER, result)
            result = _SHORT_DATE.sub(_HIDDEN_DATE_PLACEHOLDER, result)
            result = _CN_SHORT_DATE.sub(_HIDDEN_DATE_PLACEHOLDER, result)
        cleaned.append(result)
    return "\n".join(cleaned)


# ---------------------------------------------------------------------------
# 显示格式
# ---------------------------------------------------------------------------


def format_real_ts(real_ts: float, with_date: bool = True) -> str:
    """真实时间 → 文本。"""
    return time.strftime("%Y-%m-%d %H:%M:%S" if with_date else "%H:%M:%S", time.localtime(real_ts))


def format_story_ts(state: TimelineState, real_ts: float, with_date: bool = True) -> str:
    """故事时间 → 文本（走 `to_fiction` 这唯一入口）。"""
    return format_real_ts(state.to_fiction(real_ts), with_date=with_date)


def describe_state(state: TimelineState, real_now: float) -> str:
    """给时光机「当前剧情线」用的状态描述（多行）。"""
    lines: list[str] = []
    if state.is_back_mode():
        lines.append(f"现实时间：{format_real_ts(real_now, with_date=False)}（绝对日期已隐藏）")
    else:
        lines.append(f"现实时间：{format_real_ts(real_now)}")

    if state.mode == MODE_OFF:
        lines.append("故事时间：未启用（与现实时间一致）")
    else:
        lines.append(f"故事时间：{format_story_ts(state, real_now)}")

    if state.offset_sec:
        offset_hours = state.offset_sec / 3600.0
        direction = "晚" if offset_hours > 0 else "早"
        lines.append(
            f"时间偏移：{direction} {abs(offset_hours):.2f} 小时"
            f"（累计 {state.offset_sec:.0f} 秒）"
        )
    else:
        lines.append("时间偏移：无")

    if state.has_hidden_window():
        assert state.boundary_ts is not None and state.hidden_until_ts is not None
        # ★ 2026-12-27：优先用「本次回退的剧情时间跨度」；老数据没有 ⇒ 退回真实区间跨度
        span_sec = float(getattr(state, "hidden_span_sec", 0.0) or 0.0)
        if span_sec <= 0:
            span_sec = float(state.hidden_until_ts) - float(state.boundary_ts)
        span_hours = span_sec / 3600.0
        # 只显示跨度与相对位置，不显示绝对日期（跨天区间只显示时分秒会两端
        # 看起来一样）。这是历史「已隐去」文案的兜底展示；正常状态已被
        # clear_hidden_window 清空，走不到本分支。
        if span_hours <= 0:
            # 倒挂区间（理论上不该出现，R6-20 修完后已不可能）——
            # 宁可显示「无」，也不给用户看负数。
            lines.append("已隐去：（无）")
        else:
            # 历史兜底（2026-12-27 窗口退役）：正常流程状态已被 clear_hidden_window
            # 清空，走不到这里；只有读到未清理的旧状态才按残留字段显示跨度。
            lines.append(
                f"已隐去：最近 {span_hours:.2f} 小时（仅本次回退，不累计）"
            )
    else:
        lines.append("已隐去：（无）")

    if state.declaration:
        lines.append("叙事声明：已生效")
    else:
        lines.append("叙事声明：（无）")

    if state.narrative:
        lines.append("剧情提示词：已设置")
    else:
        lines.append("剧情提示词：（无）")

    return "\n".join(lines)

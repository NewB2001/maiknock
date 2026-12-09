# -*- coding: utf-8 -*-
"""麦麦聊天室 · 「活人感阀门」（查看频率运行时旋钮）。

**这是什么**（2026-11-26，取代 ㉘/㉙ 的 value=0 规则方案，见 09 文档 ㉚）：
宿主给插件留了官方能力 ``frequency.set_adjust`` —— 按**聊天流**随时改查看频率的
运行时乘数（``runtime._talk_frequency_adjust``，下限 0、无上限，热生效）：

- **拧到 0**：这条流上「静默自说自话」不触发（静默唤醒在触发时会重查频率，
  关着就不发作 —— ``group/scheduling.py`` 的 ``_check_silence``）；
- **拧到 1**：恢复正常（台词批概率放行 + @提及强制触发都能进 Planner）。

**阀门的开合节奏**：
- **开**：worker 递**台词**前（``ensure_group(group_id, open=True)``）——
  必须在 ``send_text`` **之前** await 成功，否则消息进流时阀门还关着，
  会被宿主「静默接收」吞掉（台词不丢：投递单还在，等下一轮重试）；
- **关**：后台回读循环每 2 秒扫一次账本，**没有在途台词投递**的群就关上
  （``sweep``）。旁白投递**不算在途**（拍板：旁白只推进剧情、不引发接话），
  私聊流不在阀门管辖内（㉘ 口径：私聊的静默续聊待用户反馈再定）。
- **立即关 + 闭锁**（★ 2026-12-09，用户拍板）：本轮 planner 一开始、或她一开口
  （回读入账）就 ``close_now`` —— 绕过租约、不等 sweep，并**置闭锁**：sweep 之后
  不许因为「投递在途」把阀重新打开，只有 worker 显式开阀才解除。
  起因：宿主自己的「静默查看判定」按当前频率采样，阀门开着就是 1.0 ⇒
  她刚说完话 0.017 秒后宿主就放行新一轮（2026-12-09 08:27 实测多嘴一次）。

**自愈**：每轮 sweep（2 秒）都 ``get_adjust`` 回读对账——宿主侧乘数被重置
（运行实例重建、心流实例刚建还没跟上）都能在 2 秒内纠回来；
插件重载后 ``_states`` 清空 ⇒ 首次 sweep 会对全集重新对账。
已删房间的幽灵会话直接遗忘（不再空转下发）。

**纯逻辑**：只吃一个 ``call_capability`` 异步可调用对象（注入），不直接依赖宿主 ⇒ 可离线单测。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, Optional

from .identity import session_id_for_group

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 开阀的乘数值（× talk_value ⇒ 恢复正常频率）
VALVE_OPEN_VALUE = 1.0

#: 关阀的乘数值（⇒ 查看频率 0，自说自话与消息批都不再进 Planner）
VALVE_CLOSED_VALUE = 0.0

#: 开阀租约（秒）：开阀后至少保持这么久才允许 sweep 关阀 ——
#: 覆盖宿主的消息防抖（2.5~6s）+ 查看判定窗口。无 @ 的寻常消息全靠
#: 阀门开着才会被宿主收下，租约防止 sweep 在判定前把频率拧回 0。
OPEN_LEASE_SECONDS = 10.0

#: 休眠会话的重试间隔（秒）。
#: ★ 2026-12-06（用户实机翻车后重做）：休眠**不是永久跳过**。
#:   旧实现一旦标休眠就由 sweep 永久 ``continue``，而唯一能唤醒它的
#:   ``ensure_group(open=True)`` 只在**有台词单**时才被调用 ⇒ 未勾选的静默者
#:   永远关不上阀 ⇒ 宿主侧乘数停在默认 1.0 ⇒ 宿主自己的「静默查看判定」
#:   每隔十来分钟放行一次，冷不丁冒话（实测 04:20:22，间隔 691 秒）。
#:   宿主聊天流实例是**第一条消息进流时才建的**，所以「当时关不上」不代表
#:   「永远关不上」⇒ 必须定期重试，实例一建好就能在下一个间隔内关上。
DORMANT_RETRY_SECONDS = 30.0

#: 阀门能力名（宿主 ``src/plugin_runtime/capabilities/data.py``）
CAP_FREQUENCY_SET = "frequency.set_adjust"
CAP_FREQUENCY_GET = "frequency.get_adjust"


class TalkValve:
    """按群管理查看频率乘数。``call_capability(name, **args) -> Any`` 由外部注入。

    ⚠️ **为什么每次都要回读核实**（㉛，2026-11-27 实测）：宿主的
    ``set_adjust`` 在**心流实例还不存在**时是**空转但报成功**（只打一条
    warning 日志）——阀门若信了它，会以为自己关上了，实际频率还是默认
    1.0 ⇒ 旁白/台词批照常触发，一整轮 16 回合的思考就烧起来了（实测
    一轮 100~292 秒）。⇒ 下发后必须 ``get_adjust`` 回读对账：
    - 对上了 ⇒ 记账；
    - 对不上（宿主没这个聊天流实例）⇒ **休眠**：sweep 在
      ``DORMANT_RETRY_SECONDS`` 内跳过该会话（不刷屏），到点**重试**；
      有人递台词（ensure_group）时立即唤醒。
      ★ 2026-12-06：休眠**必须带重试**——宿主实例是第一条消息进流时才建的，
      永久跳过会让静默者永远停在乘数 1.0（实测「不勾选也接话」的根因）。
    """

    def __init__(
        self,
        call_capability: Callable[..., Awaitable[Any]],
        *,
        log: Optional[logging.Logger] = None,
    ) -> None:
        self._call = call_capability
        self._log = log or _log
        # session_id -> 最后一次核实在位的开合状态（True=开）
        self._states: Dict[str, bool] = {}
        # session_id -> 最后一次成功下发的时间戳（用于周期重发）
        self._last_set: Dict[str, float] = {}
        # session_id -> 租约到期（monotonic）：开阀后至少保持这么久，
        # 覆盖宿主的消息防抖（2.5~6s）+ 查看判定窗口（㉝：无 @ 的寻常消息
        # 全靠阀门开着才不会被静默吞掉，不能让 sweep 提前关阀）
        self._lease_until: Dict[str, float] = {}
        # 休眠会话集合：宿主没这个聊天流实例 ⇒ 关阀暂时下发不进去。
        # ★ 2026-12-06：休眠**带重试时间**，不是永久跳过（见 DORMANT_RETRY_SECONDS）。
        self._dormant: set[str] = set()
        # session_id -> 下次允许重试关阀的时间（monotonic）
        self._dormant_retry_at: Dict[str, float] = {}
        # ★ 2026-12-09「闭锁」：本轮**已经开始**（planner 钩子）或她**已经开口**
        #   （回读入账）⇒ 立即关阀并锁住，sweep **不许**再因为「投递在途」把它打开。
        #   只有 worker 递下一条单时显式开阀（``ensure_group(open=True)``）才解除。
        #
        #   为什么必须有这把锁（2026-12-09 08:27 实测）：宿主自己的「静默查看判定」
        #   按当前查看频率采样（``group/scheduling.py``），阀门开着就是 1.0 ⇒
        #   她刚说完话，宿主 0.017 秒后就放行新的一轮 ⇒ 多嘴一次。那次事件里
        #   阀门 08:27:35 才被 sweep 关上，而新一轮 08:27:33 就已经放行了。
        #   光「立即关」不够 —— sweep 两秒后会因为她的投递单还在途
        #   （``inflight_valve_groups``）把阀重新打开。
        self._hold_closed: set[str] = set()

    # ---- 状态查询（给日志/调试用） ----

    def known_sessions(self) -> Dict[str, bool]:
        """{session_id: 是否开着}（插件内存态，重载即清零）。"""
        return dict(self._states)

    def is_dormant(self, session_id: str) -> bool:
        """这个会话当前是否「休眠」（宿主还没有聊天流实例，关阀下发对不上）。

        ★ 2026-12-06：worker 递「静默者只读不回」的单时要靠它区分两种失败——
        「宿主实例还没建（只有消息进流才建）」⇒ 只能先投、投完立刻关；
        「实例在、但关阀没核实上」⇒ 这轮不投，单留 pending 下轮再试。
        """
        return str(session_id) in self._dormant

    def is_hold_closed(self, session_id: str) -> bool:
        """★ 2026-12-09：这个会话当前是否被「闭锁」（sweep 不许再开阀）。"""
        return str(session_id) in self._hold_closed

    # ---- 宿主侧实际值 ----

    async def _get_adjust(self, session_id: str) -> Optional[float]:
        """读宿主侧当前乘数。读不到（RPC 失败/被拒/形状不认识）⇒ None。

        ⚠️ SDK 对 ``frequency.get_adjust`` 有专属解包
        （``_CAPABILITY_RESULT_KEYS`` 里映射到 ``value``）⇒
        正常返回是 **float 本身**；老版本/异常路径可能是
        ``{"success": True, "value": …}`` 或 ``{"success": True, "result": {…}}``
        的包裹形状 —— 三种都认，别只会读一种（实测：只按 dict 解析
        会恒拿到 None ⇒ 阀门每 2 秒盲发一次 set，日志刷屏）。
        """
        try:
            result = await self._call(CAP_FREQUENCY_GET, chat_id=session_id)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 阀门回读失败（session=%s）：%r", session_id[:12], exc)
            return None
        # 形状 1：SDK 已解包 ⇒ float 本身
        if isinstance(result, (int, float)) and not isinstance(result, bool):
            return float(result)
        if not isinstance(result, dict):
            return None
        # 形状 2：原始 dict {"success":…, "value":…}
        inner = result
        # 形状 3：RPC 包裹 {"success":…, "result": {"success":…, "value":…}}
        if "value" not in inner and isinstance(inner.get("result"), dict):
            inner = inner["result"]
        if inner.get("success") is False:
            return None
        try:
            return float(inner.get("value"))
        except (TypeError, ValueError):
            return None

    # ---- 单群操作 ----

    async def set_session(self, session_id: str, open_: bool) -> bool:
        """直接对会话下发乘数。宿主接受返回 True（**不代表真正生效**，要靠回读核实）。"""
        value = VALVE_OPEN_VALUE if open_ else VALVE_CLOSED_VALUE
        try:
            result = await self._call(CAP_FREQUENCY_SET, chat_id=session_id, value=value)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 阀门下发失败（session=%s open=%s）：%r", session_id[:12], open_, exc)
            return False
        # SDK 把该能力归一化成 bool（``_BOOLEAN_SUCCESS_CAPABILITIES``）；
        # 异常路径可能给 {"success": False, ...}（陷阱 6：失败不抛异常，必须自己判）
        if result is False or (isinstance(result, dict) and result.get("success") is False):
            self._log.warning(
                "[聊天室] 阀门下发被拒（session=%s open=%s）：%s",
                session_id[:12], open_, result,
            )
            return False
        return True

    async def ensure_session(self, session_id: str, open_: bool) -> bool:
        """把会话的实际乘数拧到期望位置。返回 True = 已核实就位。

        ⚠️ 期望「关」而对不上 ⇒ **不记账**（下轮 sweep 重试）；
        期望「开」而心流实例还没建（回读恒 1.0 = 开）⇒ 视为就位
        （新实例的默认乘数就是 1.0，语义一致）。
        """
        desired = VALVE_OPEN_VALUE if open_ else VALVE_CLOSED_VALUE
        actual = await self._get_adjust(session_id)
        if actual is not None and abs(actual - desired) < 1e-9:
            self._states[session_id] = bool(open_)
            self._last_set[session_id] = self._last_set.get(session_id, 0.0)
            self._dormant.discard(session_id)
            self._dormant_retry_at.pop(session_id, None)
            return True
        if not await self.set_session(session_id, open_):
            return False
        self._last_set[session_id] = time.monotonic()
        actual = await self._get_adjust(session_id)
        if actual is not None and abs(actual - desired) > 1e-9:
            # 下发被宿主空转了（心流实例还没建）⇒ 不记账
            if open_:
                # 期望开而实例未建 ⇒ 默认就是开 ⇒ 语义上等价就位（无需告警）
                self._states[session_id] = True
                return True
            # 期望关而对不上 ⇒ 休眠：宿主暂时没有聊天流实例。
            # ★ 2026-12-06：休眠**带重试时间**（DORMANT_RETRY_SECONDS）——
            #   宿主实例是第一条消息进流时才建的，永久跳过 = 静默者永远关不上阀。
            self._dormant.add(session_id)
            self._dormant_retry_at[session_id] = time.monotonic() + DORMANT_RETRY_SECONDS
            self._log.debug(
                "[聊天室] 阀门休眠（session=%s，宿主暂无聊天流实例，%ds 后重试）",
                session_id[:12], int(DORMANT_RETRY_SECONDS),
            )
            self._states.pop(session_id, None)
            return False
        self._states[session_id] = bool(open_)
        self._dormant.discard(session_id)
        self._dormant_retry_at.pop(session_id, None)
        return True

    async def ensure_group(self, group_id: str, open_: bool) -> bool:
        """把某个虚拟群的阀门拧到期望位置（worker 递台词前用）。"""
        session = session_id_for_group(group_id)
        # ⚠️ 有人明确操作这个群（递台词/显式关阀）⇒ 房间活了 ⇒ 唤醒休眠会话。
        self._dormant.discard(session)
        self._dormant_retry_at.pop(session, None)
        if open_:
            # ★ 2026-12-09：worker **显式**开阀（要递新的单给她了）⇒ 解除闭锁。
            # 闭锁只挡 sweep 的「在途 ⇒ 开」，挡不住 worker 的明确开阀。
            self._hold_closed.discard(session)
        ok = await self.ensure_session(session, open_)
        if ok and open_:
            # ⚠️ 开阀成功 ⇒ 立租约：这段时间内 sweep 不许关（覆盖宿主防抖判定）。
            self._lease_until[session] = time.monotonic() + OPEN_LEASE_SECONDS
        return ok

    async def close_now(
        self, session_id: str, *, hold: bool = True, reason: str = ""
    ) -> bool:
        """★ 2026-12-09：**立即**关阀（绕过开阀租约、不等 sweep 的 2 秒节奏）。

        用途：「一幕只说一次」—— 本轮一开始（planner 钩子）或她一开口（回读入账）
        就把阀门拧到 0，宿主自己的「静默查看判定」当场早退，不再冷不丁放行新一轮。

        ⚠️ 租约在这里**直接作废**：租约的语义是「刚开的阀别被 sweep 提前关掉」，
        而这里是明确的「现在就关」。
        ⚠️ ``hold=True``（默认）⇒ 置闭锁，sweep 之后**不许**因为「投递在途」重开；
        只有 worker 递下一条单时显式开阀才解除（见 ``ensure_group``）。
        ⚠️ 仍然走 ``ensure_session`` ⇒ **下发后回读核实**，对不上（宿主还没建聊天流
        实例）就按既有口径标休眠 + 带重试，不假装关上了。
        """
        session = str(session_id or "")
        if not session:
            return False
        self._lease_until.pop(session, None)
        if hold:
            self._hold_closed.add(session)
        # 休眠是「宿主还没建聊天流实例」⇒ 关阀下发不进去；这里明确要关，
        # 所以清掉休眠标记重新试一次（对不上会由 ensure_session 重新标休眠 + 重试时间）。
        self._dormant.discard(session)
        self._dormant_retry_at.pop(session, None)
        try:
            ok = await self.ensure_session(session, False)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 立即关阀异常（session=%s）：%r", session[:12], exc)
            return False
        if ok:
            self._log.info(
                "[聊天室] 已立即关阀%s（session=%s%s）",
                "并闭锁" if hold else "",
                session[:12],
                f"，触发={reason}" if reason else "",
            )
        else:
            self._log.info(
                "[聊天室] 立即关阀未核实上（session=%s%s，sweep 继续兜底）",
                session[:12],
                f"，触发={reason}" if reason else "",
            )
        return ok

    # ---- 后台收口 ----

    async def sweep(self, managed_session_ids: Iterable[str], open_session_ids: Iterable[str]) -> None:
        """按「聊天室管的会话全集」收口：在途 ⇒ 开，不在途 ⇒ 关。

        ⚠️ 必须传**全集**（聊天室房间对应的全部 session），不能只传在途的——
        否则插件重载后 ``_states`` 为空 ⇒ 没有已知会话 ⇒ 一轮也不下发，
        宿主侧乘数停在默认 1.0 ⇒ 重载后到第一句台词之间自言自语还活着。

        ⚠️ **已知但不在全集里的会话直接遗忘**（房间已删 ⇒ 群流已成幽灵，
        再对它下发只会每 60 秒刷一条「未找到聊天流」的 warning）。
        仅当全集非空时才遗忘（账本读挂了不该把记账全清了）。
        """
        managed = {str(s) for s in managed_session_ids if str(s)}
        open_sessions = {str(s) for s in open_session_ids if str(s)}
        if managed:
            for ghost in list(self._states):
                if ghost not in managed:
                    self._states.pop(ghost, None)
                    self._last_set.pop(ghost, None)
                    self._lease_until.pop(ghost, None)
                    self._dormant.discard(ghost)
                    self._dormant_retry_at.pop(ghost, None)
                    self._hold_closed.discard(ghost)
        for session in sorted(managed | set(self._states)):
            desired = session in open_sessions
            # ★ 2026-12-09「闭锁」：本轮已开始 / 她已开口 ⇒ **一律按「关」处理**，
            #   哪怕账本里还有在途投递（她的投递单要等回读入账才脱离在途，
            #   那个窗口正是宿主静默判定放行新一轮的窗口）。
            #   解除闭锁只有一条路：worker 递下一条单时显式开阀（ensure_group）。
            if desired and session in self._hold_closed:
                desired = False
            # ⚠️ **休眠会话**（★ 2026-12-06 改为节流重试）：宿主暂时没有聊天流
            #    实例，关阀下发对不上 ⇒ 在重试间隔内跳过（不回读、不下发、不日志）；
            #    到点**重试一次**——宿主实例是第一条消息进流时才建的，永久跳过会让
            #    静默者永远停在乘数 1.0（实测「不勾选也接话」的根因）。
            was_dormant = session in self._dormant
            if not desired and was_dormant:
                if time.monotonic() < self._dormant_retry_at.get(session, 0.0):
                    continue
                self._dormant.discard(session)
                self._dormant_retry_at.pop(session, None)
            # ⚠️ **开阀租约**：刚开过阀的会话在租约期内不许关 ——
            #    无 @ 的寻常消息靠阀门开着的窗口被宿主收下，
            #    投递一被 collected 就关阀会把还没做完的防抖判定掐死。
            if not desired and time.monotonic() < self._lease_until.get(session, 0.0):
                continue
            if not desired:
                self._lease_until.pop(session, None)
            try:
                ok = await self.ensure_session(session, desired)
            except Exception as exc:  # noqa: BLE001
                self._log.warning("[聊天室] 阀门收口异常（session=%s）：%r", session[:12], exc)
                continue
            if was_dormant and ok and not desired:
                # ★ 休眠后终于关上了 —— 留一条 info，实机验收要靠它确认。
                self._log.info(
                    "[聊天室] 阀门休眠已恢复：已关阀（session=%s）", session[:12]
                )

# -*- coding: utf-8 -*-
"""麦麦聊天室 · 投递 worker（领单 → 递话 → 回填状态）。

**这是什么**：每个 Bot 的插件实例里跑的一个后台循环，
做的是整个聊天室里**唯一**真正"把话递出去"的动作。

**为什么是「领单」而不是「中控直发」**（方案 B，08 ADR-13）：
- 每个 Bot 的实例只知道**自己**的 api_key ⇒ 只能递给自己；
- 中控不碰别的 Bot 的通道 ⇒ 跨 Bot 的协调靠**共享账本**里的投递任务；
- 各实例各领各的单 ⇒ 谁都在跑，谁都能接。

**串行**：一个实例**一次只处理一条** ⇒ 同一 Bot 的多条台词天然按顺序递
（FR-14：点名 = 按勾选顺序全串行接话）。
**跨 Bot 的严格串行**（等 A 说完再给 B）属于调度层（S8）。

**重试**：网关抖一下不该把这句话丢了 ⇒ 递话失败先**放回待办**，
超过次数上限才标超时（看得见"这句没递出去"）。

**纯逻辑**：只吃 ledger / gateway 两个对象，不直接依赖宿主 ⇒ 可离线单测。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any, Dict, Optional

from .identity import session_id_for_group
from .puppet import puppet_bot_ids

_log = logging.getLogger("plugin.maiknock.webui_companion")


def delivery_message_id(delivery_id: str) -> str:
    """同一条投递单重投时**沿用同一个 msg_id**（2026-12-27 回执重投用）。

    ⚠️ 宿主按 msg_id 去重（maim_message ``server_ws_api._processed_messages``）：
    第一次其实送到了、只是回执没等到 ⇒ 重投时会被宿主当重复消息忽略，不会回两遍。
    格式与 ``identity.new_message_id`` 一致：``msg_<12位hex>_<epoch>``；
    hex 取投递单 id 的摘要、epoch 取投递单里的毫秒时间戳（没有就 0）。
    """
    key = str(delivery_id or "")
    hex12 = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    m = re.search(r"(\d{13})", key)
    epoch = int(m.group(1)) // 1000 if m else 0
    return f"msg_{hex12}_{epoch}"

#: 「只进流、不接话」的单（2026-12-06「一条通道」改造后只有两类）：
#: 1. ``see_<turn_id>_<message_id>_<bot_id>`` —— **先看单 / 看全单**：
#:    把别的 Bot 的发言作为一条独立消息投进我的聊天流（发言人显示对方）。
#:    后答者开口前先看前面波次；静默者等本轮全部说完再看全轮。
#: 2. ``<segment_id>_listen<seq>_<bot_member_id>`` —— service 投的**用户台词旁听单**：
#:    在场但没被排进本轮的 Bot 也要看见用户/旁白说了什么。
#: ⚠️ 必须用**精确判断**而不是 ``"_listen" in delivery_id`` ——
#: 实测 ``line_no_listen_tag`` 这类普通接话单恰好含 ``_listen`` 子串。
_SEE_RE = re.compile(r"^see_[0-9A-Za-z_]+$")
_LISTEN_LINE_RE = re.compile(r"_listen\d+_[0-9A-Za-z_]+$")
#: 旧版（12-05）遗留的 peer 回灌单标记 —— 已不再生成，历史遗留单照旧收口。
_LISTEN_PEER_RE = re.compile(r"_listen_peer_[0-9A-Za-z]+$")

#: 领单间隔（秒）。太小会空转刷日志，太大会让"点了发送"迟迟没反应。
DEFAULT_POLL_INTERVAL = 2.0

#: 「我是不是傀儡」的刷新间隔（秒）—— 2026-12-12 傀儡Bot。
#: 决定的是「用户点『回到麦麦Bot』后多久恢复开口」，2 秒足够跟手。
PUPPET_STATE_REFRESH_SECONDS = 2.0

#: 递话失败最多重试几次（超过就标超时）
DEFAULT_MAX_ATTEMPTS = 3

#: 每次取待办**往前看几条**（2026-12-06 修「队首堵死」）。
#: 取回来的是「这轮轮到」的单、按 seq 升序，worker 只递第 0 条。
#: 以前只看 1 条 ⇒ 队首那条这轮不该递（要等前面波次说完）就整轮空转，
#: 后面已经完全轮到的台词被一起卡住。多看几条只是为了**跳过**不该递的，
#: 不改变「一次只递一条」「按顺序递」「等前面的人说完」这些老规矩。
#: 一轮的任务量本来就只有几个 Bot，50 足够宽。
_SCAN_LIMIT = 50


class DeliveryWorker:
    """投递 worker：把账本里派给我的台词递进我的虚拟群。"""

    def __init__(
        self,
        ledger: Any,
        gateway: Any,
        bot_id: str,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        log: Optional[logging.Logger] = None,
        valve: Any = None,
        rpc_allowed: Optional[Any] = None,
        on_listen_delivered: Optional[Any] = None,
        on_puppet_state: Optional[Any] = None,
        on_puppet_private_pause: Optional[Any] = None,
        on_puppet_think: Optional[Any] = None,
    ) -> None:
        self._ledger = ledger
        self._gateway = gateway
        self._bot_id = str(bot_id)
        self._poll_interval = float(poll_interval)
        self._max_attempts = int(max_attempts)
        self._log = log or _log
        self._stopping = False
        self._task: Optional[asyncio.Task] = None
        self._delivered = 0
        # ⚠️ **频率阀门**（㉚）：递台词前必须先开阀，否则消息进流时查看频率为 0，
        #    会被宿主「静默接收」吞掉（2026-11-26 实测两个 Bot 全哑巴）。
        #    旁白（turn_id 为空）**不开阀**——拍板：旁白只推进剧情、不引发接话。
        self._valve = valve
        # ⚠️ **RPC 闸门**：阀门下发是「插件→宿主」的 RPC，与宿主→插件的组件调用
        #    抢同一条 IPC 通道 ⇒ 组件调用进行中时不递话（下轮再试，单在 pending 丢不了）。
        self._rpc_allowed = rpc_allowed
        # ★ 2026-12-05「只看不说」记忆补写钩子：旁听单递成功后调用，
        #   由插件侧把「谁说了什么」写成说话人名下的人物事实（宿主只在 Bot 自己
        #   开口时才写记忆 ⇒ 静默者永远记不住）。签名见 deliver_once 里的调用。
        #   ⚠️ 同步/异步都接受；任何异常只记日志，绝不影响投递主链路。
        self._on_listen_delivered = on_listen_delivered
        # ★ 2026-12-12 傀儡Bot：把「我是不是傀儡」的变化**报给插件**。
        #    插件的回复钩子（``maisaka.replyer.before_request``）要靠它判断
        #    要不要拦下这次回复 ⇒ 钩子里不能读账本（会阻塞事件循环），
        #    所以由这个后台循环定期读账本、把结果缓存给钩子。
        self._on_puppet_state = on_puppet_state
        self._puppet_state: Optional[bool] = None
        self._puppet_refreshed_at: float = 0.0
        # ★ 2026-12-12 傀儡Bot：私聊「按流禁言」回调。回投单投递前调用，
        #    确保这条私聊流 paused=true（宿主走「静默消费」⇒ 不进 Planner）。
        #    ⚠️ 必须是 async 回调（内部走线程池 HTTP proxy），不可阻塞事件循环。
        self._on_puppet_private_pause = on_puppet_private_pause
        # ★ 2026-12-13 替我想：傀儡自己的进程领单后，调这个回调用她的 ctx 生成台词。
        #   async (task: dict) -> str；由 plugin 注入（worker 本身没有 ctx）。
        self._on_puppet_think = on_puppet_think

    # ---- 统计 ----

    @property
    def delivered_count(self) -> int:
        """已成功递出的条数（本实例）。"""
        return self._delivered

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ---- 阀门 ----
    #
    # ⚠️ **递台词前开阀**（``_open_valve_for_line``）：阀门关着时消息会被宿主
    #   「静默接收」⇒ 她不回答，台词白递。
    # ⚠️ **静默者只读不回**（``_deliver_silent``）：消息要进她的聊天流（她得读到），
    #   但绝不能让她开口 ⇒ 递前关阀核实 + 剥掉对她的 @ + 递后立刻再关核实。
    #   ★ 2026-12-06 用户拍板：「静默者是只读不回，不是不读不回」。
    #   实测坑（04:08 那一轮）：宿主聊天流实例是**第一条消息进流时才建的**，
    #   实例建好前关阀下发会空转 ⇒ 那时投递 = 静默者当场开口；
    #   另有「@提及 = 强制查看，无视频率」（日志 `调度=强制查看`）⇒ 必须剥 @。
    #   阀门休眠的永久跳过已改成 30 秒节流重试（talkvalve.py）。

    async def _still_in_room(self, task: Dict[str, Any]) -> bool:
        """核对：这条单的目标房间还在不在、**我还在不在这个房间里**。

        ⚠️ **退群后零投递**（2026-12-06）：别的进程把她移出房间后，本进程内存
        里的成员名单还是旧的 ⇒ 照旧递 ⇒ 她的群聊记忆继续增长 ⇒ 这里查**账本**
        （共享真相源）核一次。

        ⚠️ **只在真实的群聊房间上校验**：私聊（``room_id`` 以 ``private_`` 开头）、
        非房间类投递（``align_*`` 之类）一律放行，别误杀。
        读不到账本 ⇒ 放行（宁可递也不误杀）。
        """
        room_id = str(task.get("room_id") or "")
        if not room_id or room_id.startswith("private_"):
            return True
        try:
            still = await self._ledger.run(
                self._ledger.room_has_bot, room_id, self._bot_id
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 核对房间成员失败（%s）：%r", room_id, exc)
            return True
        if still is None:
            return True      # 不是房间类投递（房间被删时投递行本身也会被清掉）
        return bool(still)

    async def _has_line_inflight(self, room_id: str) -> bool:
        """本 Bot 在该房间有没有还没进终态的台词单（= 本轮要不要说话）。

        ⚠️ 查不到就按「要说话」处理 —— 宁可照旧投递，也不能把该说的台词吞掉。
        """
        try:
            return bool(await self._ledger.run(
                self._ledger.bot_inflight_line_in_room, self._bot_id, room_id
            ))
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查在途台词单失败（room=%s）：%r", str(room_id)[:24], exc)
            return True

    async def _self_names(self) -> list:
        """我自己的称呼（display_name / member_id）—— 剥 @ 用。"""
        try:
            member_id = await self._ledger.run(
                self._ledger.find_member_by_bot_id, self._bot_id
            )
            member = (await self._ledger.run(self._ledger.get_member, member_id)) if member_id else None
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查自己的昵称失败（Bot %s）：%r", self._bot_id[:12], exc)
            return []
        names: list = []
        for key in ("display_name", "member_id"):
            value = str((member or {}).get(key) or "").strip()
            if value and value not in names:
                names.append(value)
        return names

    async def _strip_self_mentions(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """把内容里对「我自己」的 ``@`` 剥掉（``@雏田`` → ``雏田``）。

        ⚠️ 宿主对 **@提及是强制查看**（日志 `调度=强制查看 外部频率=1.000`），
        频率拧到 0 也拦不住 ⇒ 静默者一旦被 @ 就一定会开口。

        ★ 2026-12-06「一幕只接一次」：接话 Bot 的**其余行**现在也走静默单，
        而且静默单**带图片**了（segments 非空）。所以这里改成：
        **静默单一律剥**（正文 + segments 里的文字段都剥）——
        否则静默单里残留的「@我自己」会让宿主强制查看 ⇒ 又多嘴一次。
        台词单（turn_id 非空）带图时保持原行为不剥（它本来就要接话）。
        """
        content = str(task.get("content") or "")
        segs_raw = str(task.get("segments") or "")
        is_silent = not str(task.get("turn_id") or "")
        if not is_silent:
            # 台词单：原行为 —— 带 segments 的不动；不带图的照旧剥正文
            if not content or "@" not in content or segs_raw:
                return task
        elif "@" not in content and "@" not in segs_raw:
            return task
        names = await self._self_names()
        if not names:
            return task

        def _strip(text: str) -> str:
            out = text
            for name in names:
                out = out.replace(f"@{name} ", f"{name} ").replace(f"@{name}", name)
            return out

        new_content = _strip(content)
        new_segs_raw = segs_raw
        if is_silent and segs_raw:
            try:
                segs = json.loads(segs_raw)
            except Exception:  # noqa: BLE001
                segs = None
            if isinstance(segs, list):
                changed = False
                for seg in segs:
                    if isinstance(seg, dict) and str(seg.get("type") or "") == "text":
                        old = str(seg.get("data") or "")
                        new = _strip(old)
                        if new != old:
                            seg["data"] = new
                            changed = True
                if changed:
                    new_segs_raw = json.dumps(segs, ensure_ascii=False)
        if new_content == content and new_segs_raw == segs_raw:
            return task
        out = dict(task)
        out["content"] = new_content
        if new_segs_raw != segs_raw:
            out["segments"] = new_segs_raw
        return out

    async def _strip_mentions_if_silent(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """★ 2026-12-06「堵死台词里的 @」（用户拍板）：**只有不开口的单**才剥 @ 我自己。

        为什么单独包一层：``_deliver_silent`` 只管「这一幕压根不说话」的 Bot；
        可**这一幕要开口的 Bot**，她的第二句、第三句台词（旁听单 / 先看单）是在
        她台词单在途时投的，走的是下面 ``_send_one`` 这条普通路 ⇒ 原来不剥 ⇒
        她第二句里手打的「@小樱」被宿主当成**强制查看** ⇒ 她又多嘴一次。

        台词单（``turn_id`` 非空）**一个字不动** —— 右下角「接话顺序」勾选时
        插件自己加的「@雏田」就写在那条正文前面，剥了「偷偷@」就没了。
        """
        if str(task.get("turn_id") or ""):
            return task
        return await self._strip_self_mentions(task)

    async def refresh_puppet_state(self, force: bool = False) -> bool:
        """刷新「我是不是傀儡」并（状态变化时）通知插件。

        ★ 2026-12-12：傀儡的「只读不回」要覆盖**所有**聊天流（群聊 / 私聊 /
        「麦麦找你」），而不只是排阵层 ⇒ 需要一个**全局**开关。
        这里读共享账本（唯一真相源，跨进程一致），把结果交给插件的回复钩子。

        ⚠️ 带节流（默认 2 秒）：这是后台循环，别把账本读得太频繁。
        ⚠️ 读失败 ⇒ 沿用上一次的结果（宁可保持现状，也不要突然放行/突然闭嘴）。
        """
        now = time.monotonic()
        if not force and (now - self._puppet_refreshed_at) < PUPPET_STATE_REFRESH_SECONDS:
            return bool(self._puppet_state)
        self._puppet_refreshed_at = now
        value = await self._am_i_puppet()
        if value is None:
            # 读失败：沿用上一次状态（不把傀儡误判成普通 Bot）
            return bool(self._puppet_state)
        if value != self._puppet_state:
            self._puppet_state = value
            callback = self._on_puppet_state
            if callback is not None:
                try:
                    callback(bool(value))
                except Exception as exc:  # noqa: BLE001
                    self._log.warning(
                        "[聊天室] 傀儡状态回调失败（Bot %s）：%r", self._bot_id[:12], exc
                    )
        return bool(value)

    async def _am_i_puppet(self) -> Optional[bool]:
        """我（这个 Bot 进程）是不是「傀儡 Bot」—— 发言权归用户，我永远不自己接话。

        ★ 2026-12-12：傀儡 Bot = 被用户从「麦麦Bot」窗口剪切进「我的角色」窗口的那只
        宿主 Bot（本体不变，只是业务上归我管）。她**自己绝不开口**（否则就是多嘴）。

        ⚠️ 判定必须**读共享账本**（``member.puppet``）：剪切动作发生在别的 Bot 进程的
        网页端，账本是唯一真相源（各 Bot 进程各读各的，判定结果一致）。

        这是**投递层的兜底**：排阵层（service）已经不给傀儡排台词单了，但万一有别的
        路径递了单过来，这一层保证她**不开口**（台词单取消，只读单走「只读不回」三道闸）。
        """
        try:
            rows = await self._ledger.run(self._ledger.list_members, "bot")
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查傀儡标记失败（Bot %s）：%r", self._bot_id[:12], exc)
            return None
        return str(self._bot_id or "") in puppet_bot_ids(rows or [])

    async def _close_valve_for_silent(self, group_id: str) -> bool:
        """静默者投递前/后关阀并**回读核实**。True = 已核实关上。"""
        if self._valve is None or not group_id:
            return True
        if self._rpc_allowed is not None and not self._rpc_allowed():
            return False
        try:
            return bool(await self._valve.ensure_group(group_id, False))
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 静默关阀异常（Bot %s）：%r", self._bot_id[:12], exc)
            return False

    def _valve_dormant(self, group_id: str) -> bool:
        """这个群对应的会话是不是「宿主还没建聊天流实例」。"""
        if self._valve is None or not group_id:
            return False
        try:
            return bool(self._valve.is_dormant(session_id_for_group(group_id)))
        except Exception:  # noqa: BLE001
            return False

    async def _deliver_silent(self, task: Dict[str, Any], group_id: str) -> bool:
        """静默者「只读不回」：消息照常进她的聊天流，但保证她不开口。

        三道闸：
        ① 递前关阀并回读核实 —— 核实不上**且不是休眠** ⇒ 这轮不投（单留 pending）；
           是休眠（宿主实例还没建，只有消息进流才建）⇒ 只能先投、投完立刻关；
        ② 剥掉内容里对「我自己」的 @（@提及 = 强制查看，无视频率）；
        ③ 投完立刻再关一次阀并核实，sweep 继续兜底。

        ★ 2026-12-12 私聊「按流禁言」：``group_id`` 为空 = 私聊回投单。私聊流
        宿主**不看频率门控**（private/scheduling.py 明写「私聊不设动态门控」）⇒
        光关群聊阀门没用，必然白烧一轮 Planner 才被 replyer 钩子 abort。
        投递前调 ``on_puppet_private_pause(sender_account)`` 让这条私聊流
        paused=true（宿主走「静默消费」⇒ 不进 Planner）。回调内部幂等 + 线程池 HTTP，
        任何失败只记日志、不挡投递主链路。
        """
        did = str(task.get("delivery_id") or "")
        # 私聊流（group_id 空）⇒ 按流禁言：确保这条流 paused，消息照进、不进 Planner。
        if not group_id and self._on_puppet_private_pause is not None:
            sender_account = str(task.get("sender_account") or "")
            try:
                await self._on_puppet_private_pause(sender_account)
            except Exception as exc:  # noqa: BLE001
                self._log.warning(
                    "[聊天室] 私聊流禁言回调失败（%s）：%r", sender_account[:24], exc
                )
        closed = await self._close_valve_for_silent(group_id)
        if not closed:
            if not self._valve_dormant(group_id):
                self._log.info("[聊天室] 静默者关阀未核实，本轮不投（单留 pending）：%s", did[:40])
                return False
            self._log.info(
                "[聊天室] 静默者首投（宿主聊天流实例未建，投完立即关阀）：%s", did[:40]
            )
        if not await self._send_one(await self._strip_self_mentions(task)):
            return False
        # ★ 2027-01-02 群聊体检 G-02：只读单（先看/看全/补投/旁听）没有回复可等，
        #   递出即收口；不收口会永久停在 delivered ⇒ 回读循环每秒重扫宿主群流，
        #   还会被在途轮判据当成「幽灵在途」。
        try:
            await self._ledger.run(self._ledger.mark_collected, did)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 只读单收口失败（%s）：%r", did[:40], exc)
        if not await self._close_valve_for_silent(group_id):
            self._log.warning("[聊天室] 静默者投后关阀未核实（有开口风险）：%s", did[:40])
        await self._notify_heard(task)
        return True

    async def _open_valve_for_line(self, group_id: str) -> bool:
        """递台词前开阀（失败就这轮不领，单留 pending 下轮再试）。"""
        if self._valve is None or not group_id:
            return True
        if self._rpc_allowed is not None and not self._rpc_allowed():
            return False
        try:
            opened = bool(await self._valve.ensure_group(group_id, True))
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 开阀异常（Bot %s）：%r", self._bot_id[:12], exc)
            return False
        if not opened:
            self._log.info(
                "[聊天室] 开阀未就位，本轮不递（Bot %s，group=%s）",
                self._bot_id[:12], str(group_id)[:24],
            )
        return opened

    # ---- 递送 ----

    async def _send_one(self, task: Dict[str, Any]) -> bool:
        """把**一条**单递出去（不动阀门）。True = 宿主确认收到。

        ⚠️ 「确认递到」就靠这个返回值 —— 先看单必须返回 True 才继续递台词单。
        """
        delivery_id = str(task.get("delivery_id") or "")
        content = str(task.get("content") or "")
        raw_group_id = str(task.get("group_id") or "")
        # ⚠️ **group_id 为空 ⇒ 私聊**（宿主按 group_info 是否为 None 分私聊/群聊）。
        send_group_id = raw_group_id if raw_group_id else None
        segments_raw = str(task.get("segments") or "")
        segments = None
        if segments_raw:
            try:
                segments = json.loads(segments_raw)
            except Exception:  # noqa: BLE001
                self._log.warning("[聊天室] 投递 %s 的消息段不是合法 JSON，按纯文本递", delivery_id)
                segments = None
        if not await self._ledger.run(self._ledger.claim_delivery, delivery_id, self._bot_id):
            return False
        send_started = time.monotonic()
        # 同一条投递单重投沿用同一个 msg_id（宿主按 msg_id 去重，不重复回话）
        message_id = delivery_message_id(delivery_id)
        try:
            if segments:
                ok = await self._gateway.send_segments(
                    self._bot_id,
                    segments,
                    user_id=str(task.get("sender_account") or ""),
                    user_nickname=str(task.get("sender_nickname") or ""),
                    group_id=send_group_id,
                    group_name=str(task.get("group_name") or ""),
                    message_id=message_id,
                )
            else:
                ok = await self._gateway.send_text(
                    self._bot_id,
                    content,
                    user_id=str(task.get("sender_account") or ""),
                    user_nickname=str(task.get("sender_nickname") or ""),
                    group_id=send_group_id,
                    group_name=str(task.get("group_name") or ""),
                    message_id=message_id,
                )
        except asyncio.CancelledError:
            # 发送被取消：把已 claim 的单退回待办，避免残留 delivered 直到超时
            try:
                await self._ledger.run(self._ledger.requeue_delivery, delivery_id, self._max_attempts)
            except Exception:  # noqa: BLE001
                pass
            raise
        except Exception as exc:  # noqa: BLE001
            ok = False
            self._log.warning("[聊天室] 递话给 Bot %s 时出错：%r", self._bot_id[:12], exc)
        if ok:
            self._delivered += 1
            scope = "private" if not raw_group_id else "group"
            self._log.info(
                "[聊天室] 投递成功：delivery=%s Bot=%s scope=%s send_ms=%.1f",
                delivery_id[:40], self._bot_id[:12], scope,
                max(0.0, time.monotonic() - send_started) * 1000.0,
            )
            return True
        try:
            requeued = await self._ledger.run(
                self._ledger.requeue_delivery, delivery_id, self._max_attempts
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 回填投递状态失败：%r", exc)
            return False
        if requeued:
            self._log.warning(
                "[聊天室] 递话失败，已放回待办（Bot %s）：%s", self._bot_id[:12], content[:40]
            )
        else:
            self._log.warning(
                "[聊天室] 递话连续失败 %d 次，标记超时（Bot %s）：%s",
                self._max_attempts, self._bot_id[:12], content[:40],
            )
        return False

    async def _deliver_see_before_line(self, room_id: str) -> bool:
        """递台词单**之前**，把本房间的「先看单」全部递完 —— 这就是「先看后答」。

        ★ 2026-12-06 用户拍板：**不等固定时间**，而是**确认「看到」那条已经递到**
        （gateway 返回 True）再发台词那条。

        ⚠️ 为什么要**紧接着**递（而不是留到下一轮）：两条消息要落在宿主的
        防抖窗口（2.5~6 秒）内，宿主才会合成一批处理 ⇒ 她只思考一次、只说一次，
        且上下文里已经有对方的话。留到下一轮（2 秒后）就可能被她当成两轮。
        ⚠️ 任一条先看单没递成功 ⇒ 这轮**不递台词**（单留 pending，下轮重来），
        绝不让她「没看到就先答」。
        """
        try:
            sees = await self._ledger.run(
                self._ledger.pending_see_deliveries, self._bot_id, room_id
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查先看单失败（Bot %s）：%r", self._bot_id[:12], exc)
            return True     # 查不到就照常递台词（别把她卡住）
        if not sees:
            return True
        for row in sees:
            did = str(row.get("delivery_id") or "")
            if not await self._send_one(await self._strip_mentions_if_silent(row)):
                self._log.info(
                    "[聊天室] 先看单未递成功 ⇒ 本轮不递台词（Bot %s）：%s",
                    self._bot_id[:12], did[:40],
                )
                return False
            # ★ 2027-01-02 群聊体检 G-02：先看单 / 其余台词行旁听单递出即收口。
            try:
                await self._ledger.run(self._ledger.mark_collected, did)
            except Exception as exc:  # noqa: BLE001
                self._log.warning("[聊天室] 先看单收口失败（%s）：%r", did[:40], exc)
            # 其余台词行旁听单是用户自己说的话，不是「听别人说」⇒ 不补写旁听记忆
            # （与第一行台词单同口径）；先看单（别的 Bot 的话）照旧补写。
            if _LISTEN_LINE_RE.search(did):
                continue
            await self._notify_heard(row)
        self._log.info(
            "[聊天室] 已先看 %d 条发言，再递台词（Bot %s）", len(sees), self._bot_id[:12]
        )
        return True

    async def _notify_heard(self, task: Dict[str, Any]) -> None:
        """静默/旁听来的消息进了流，宿主不会写记忆 ⇒ 插件补一条「谁说了什么」。

        ★ 2026-12-05 缺口二：宿主只在 Bot **自己开口**时才写记忆。
        ⚠️ 任何异常只记日志 —— 记忆补写失败绝不能把已递出的话判成失败。
        """
        if self._on_listen_delivered is None:
            return
        try:
            result = self._on_listen_delivered(task)
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:  # noqa: BLE001
            self._log.warning(
                "[聊天室] 旁听记忆补写异常（Bot %s）：%r", self._bot_id[:12], exc
            )

    # ---- 主循环 ----

    async def deliver_once(self) -> int:
        """处理**一条**待办。返回 1 = 递出去一条；0 = 没有或失败。

        ⚠️ **一次只递一条台词** —— 这是同一 Bot 内串行的保证。
        ★ 2026-12-06「先看后答」：递台词之前会先把本房间的先看单**紧接着**递完
        （那几条不算"台词"，不破坏串行）。
        ★ 2026-12-06「只读不回」：静默者（未勾选）的单**照常投进她的聊天流**，
        但走三道闸保证她不开口（见 ``_deliver_silent``）。

        **选单口径**：往前多看几条（``_SCAN_LIMIT``），跳过这轮不该递的，
        直接递第一条该递的 —— 队首那条若这轮不该递（要等前面波次说完），
        后面已经轮到的台词不该被一起卡住（实测踩过「一直思考中」的死锁）。
        """
        try:
            # 2026-12-26：同步账本读要抢 ledger._lock，写事务 1s 期间会卡住事件循环；
            #   同文件其它账本访问都走 ledger.run，这里补齐（返回值不变）。
            pendings = await self._ledger.run(
                self._ledger.pending_deliveries, self._bot_id, limit=_SCAN_LIMIT
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 领单失败（Bot %s）：%r", self._bot_id[:12], exc)
            return 0
        if not pendings:
            return 0
        task: Optional[Dict[str, Any]] = None
        is_see = False
        for cand in pendings:
            cand_id = str(cand.get("delivery_id") or "")
            cand_sender = str(cand.get("sender_account") or "")
            cand_is_see = bool(_SEE_RE.match(cand_id) or _LISTEN_LINE_RE.search(cand_id))
            # 旧版遗留的裸 peer 回灌单（12-05 那套）已废 ⇒ 收口，不再投进群流。
            if (
                cand_sender.startswith("peer.") or cand_id.startswith("peer_")
            ) and not cand_is_see and not _LISTEN_PEER_RE.search(cand_id):
                try:
                    await self._ledger.run(
                        self._ledger.cancel_pending_peer_delivery, cand_id, self._bot_id
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log.warning("[聊天室] 收口旧 peer 投递失败（%s）：%r", cand_id, exc)
                continue
            # ★ 2026-12-06：本 Bot 在这个房间**有台词单在途**时，先看单**不在这里单独递**——
            #   留给「递台词前先看」（``_deliver_see_before_line``）：那条路径**先开阀**再递，
            #   两条消息落在宿主同一个防抖窗口里 ⇒ 她只思考一次、且真的看得到。
            #   单独递的话阀门此刻是关的，宿主会「静默接收」⇒ 看了等于没看。
            if cand_is_see and not str(cand.get("turn_id") or ""):
                cand_room = str(cand.get("room_id") or "")
                if cand_room and await self._has_line_inflight(cand_room):
                    continue
            # ⚠️ **退群后零投递**（2026-12-06）：别的进程把她移出房间后，本进程
            #    内存里的名单还是旧的 ⇒ 领单时必须**查账本**核一次「我还在这个
            #    房间吗」。不在 ⇒ 这条单取消，不再递给她（她的记忆不再增长）。
            if not await self._still_in_room(cand):
                try:
                    await self._ledger.run(
                        self._ledger.cancel_delivery, cand_id, self._bot_id
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log.warning(
                        "[聊天室] 取消退群后的投递失败（%s）：%r", cand_id, exc
                    )
                continue
            task = cand
            is_see = cand_is_see
            break
        if task is None:
            return 0
        raw_group_id = str(task.get("group_id") or "")
        room_id = str(task.get("room_id") or "")
        is_line = bool(str(task.get("turn_id") or ""))
        # ★ 2026-12-12「傀儡 Bot」：**永远禁言** —— 她的发言权归用户（我替她说）。
        #    台词单（「你该说这句」）对她没有意义 —— 取消，不递（也免得占住队首）；
        #    只读单（旁听/先看）照常投进她的流（她得看得见场面、记忆照常补写），
        #    但走「只读不回」三道闸（关阀核实 / 剥@ / 投后再关核实）保证她不开口。
        puppet_now = await self._am_i_puppet()
        if puppet_now is not False:   # None=读失败 ⇒ 保守按傀儡处理（不递台词）
            if is_line:
                did = str(task.get("delivery_id") or "")
                try:
                    await self._ledger.run(self._ledger.cancel_delivery, did, self._bot_id)
                except Exception as exc:  # noqa: BLE001
                    self._log.warning("[聊天室] 傀儡 Bot 取消台词单失败（%s）：%r", did[:40], exc)
                self._log.info("[聊天室] 傀儡 Bot 不接话，已取消台词单：%s", did[:40])
                return 0
            did = str(task.get("delivery_id") or "")
            delivered = await self._deliver_silent(task, raw_group_id)
            # ★ 2026-12-12：**傀儡的所有只读单递到即收口**（群聊旁听 listen / 先看 see /
            #   回投 _back）—— 傀儡永远不回话 ⇒ 没人会把它们标成 collected ⇒
            #   ① 她的回读循环一直盯着这条流（每 2 秒 RPC，挤占组件调用 IPC）；
            #   ② 更严重：`pending_collect_targets` 把这些 delivered 单当在途 ⇒
            #      `_inflight_turns_by_flow` 给她所在的**群聊房间**挂一个假「在途轮」
            #      ⇒ 前端群员窗/消息窗一直禁用（用户报「把傀儡当普通 Bot 在等回复」）。
            #   这些单的目的只是「把话送进她的流」，递到即完成，不需要收件回执。
            #   ⚠️ 台词单（is_line）在上面 553 行已 cancel + return，走不到这里 ⇒
            #      这里只会碰到只读单，收口不影响「等回复」语义。
            if delivered:
                try:
                    await self._ledger.run(self._ledger.mark_collected, did)
                except Exception as exc:  # noqa: BLE001
                    self._log.warning("[聊天室] 傀儡只读单收口失败（%s）：%r", did[:40], exc)
            return 1 if delivered else 0
        # ★ 2026-12-06「只读不回」（用户拍板）：静默者是**只读不回，不是不读不回**。
        #   只进流不接话的单（看全单/用户台词旁听单）如果属于一个「本轮没有台词单
        #   在途」的 Bot ⇒ 它是静默者 ⇒ 消息**照常投进它的聊天流**（她得读到），
        #   但走三道闸保证她不开口（递前关阀核实 / 剥掉对她的 @ / 递后立刻再关核实）。
        #   ⚠️ 有台词单在途的 Bot（后答者）不受影响：先看单照常递，先看后答不变。
        if is_see and not is_line and room_id and not await self._has_line_inflight(room_id):
            return 1 if await self._deliver_silent(task, raw_group_id) else 0
        # ★ 递台词单：开阀 → **先看** → 递台词（顺序不能反）
        if is_line:
            if not await self._open_valve_for_line(raw_group_id):
                return 0
            if not await self._deliver_see_before_line(str(task.get("room_id") or "")):
                return 0
        # ⚠️ 走到这里的「只进流不接话」的单只剩一种：**有台词单在途**的先看单
        #   （静默者的已经在上面走三道闸递了）。它原来**一条阀门指令都不发**，
        #   靠后台 sweep 保证阀门开着（本 Bot 有台词单在途 ⇒ 开）。
        # ★ 2026-12-09：阀门多了「闭锁」（她本轮一开始 / 一开口就关阀并锁住，
        #   sweep 不再因为在途投递重开）⇒ 这里**必须显式开阀**，否则这条先看单
        #   会被宿主「静默接收」吞掉（看了等于没看）。
        #   ⚠️ 只对**先看单**开阀：旁白单（既不是先看单也没有 turn_id）照旧不开
        #   （拍板：旁白只推进剧情、不引发接话）。
        if is_see and not is_line:
            if not await self._open_valve_for_line(raw_group_id):
                return 0
        if not await self._send_one(await self._strip_mentions_if_silent(task)):
            return 0
        if is_see:
            await self._notify_heard(task)
        return 1

    async def puppet_think_once(self) -> int:
        """替我想：仅**傀儡自己的进程**领一条 pending 任务，生成台词并写回账本。

        ⚠️ 只用她的 ctx（经 ``on_puppet_think`` 回调）调宿主能力 ⇒ 用她的人设/记忆；
        任务完结**立刻收口**（finish/fail），绝不留在途行（参照回投单教训）。
        """
        if self._on_puppet_think is None:
            return 0
        if not await self._am_i_puppet():
            return 0
        try:
            rows = await self._ledger.run(self._ledger.next_pending_puppet_think, self._bot_id, 3)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[替我想] 领单失败（Bot %s）：%r", self._bot_id[:12], exc)
            return 0
        for task in rows or []:
            rid = str(task.get("request_id") or "")
            if not rid:
                continue
            # 原子领单（CAS）：别的进程/上一轮已领走就跳过
            try:
                claimed = await self._ledger.run(
                    self._ledger.claim_puppet_think_task, rid, self._bot_id
                )
            except Exception as exc:  # noqa: BLE001
                # F-19：CAS 异常不能当成「别人领走了」——那会让 pending 行一直
                # 被 next_pending 选出来，却永远没人处理。先显式作废并留痕。
                self._log.warning("[替我想] 原子领单失败（%s）：%r", rid[:40], exc)
                try:
                    await self._ledger.run(
                        self._ledger.fail_puppet_think_task, rid, f"领单失败：{exc}"
                    )
                except Exception as fail_exc:  # noqa: BLE001
                    self._log.warning(
                        "[替我想] 领单失败后作废任务也失败（%s）：%r", rid[:40], fail_exc
                    )
                continue
            if not claimed:
                continue
            try:
                text = await self._on_puppet_think(task)
                text = str(text or "").strip()
                if not text:
                    raise RuntimeError("生成返回了空文本")
                image_history_id = str(task.get("__image_history_id") or "") if isinstance(task, dict) else ""
                await self._ledger.run(
                    self._ledger.finish_puppet_think_task, rid, text, image_history_id
                )
                self._log.info(
                    "[替我想] 任务完成：%s（带图=%s）", rid[:40], bool(image_history_id)
                )
            except asyncio.CancelledError:
                # 热重载/停机：把行退回去重领，别留 running 僵死
                try:
                    await self._ledger.run(self._ledger.fail_puppet_think_task, rid, "生成被中断")
                except Exception as exc:  # noqa: BLE001
                    self._log.warning(
                        "[替我想] 中断后回退任务失败（%s）：%r", rid[:40], exc
                    )
                raise
            except Exception as exc:  # noqa: BLE001
                try:
                    await self._ledger.run(self._ledger.fail_puppet_think_task, rid, str(exc))
                except Exception as fail_exc:  # noqa: BLE001
                    self._log.warning(
                        "[替我想] 写任务失败状态也失败（%s）：%r", rid[:40], fail_exc
                    )
                self._log.warning("[替我想] 任务失败（%s）：%r", rid[:40], exc)
            return 1  # 一轮只处理一条，和 deliver_once 同节奏
        return 0

    async def run_forever(self) -> None:
        """后台循环：每隔 ``poll_interval`` 领一条单。"""
        self._stopping = False
        while not self._stopping:
            try:
                # ★ 2026-12-12：先把「我是不是傀儡」刷新出来（回复钩子要用）。
                await self.refresh_puppet_state()
                # 替我想：傀儡进程顺带领想话任务（不新起高频轮询）
                if self._puppet_state:
                    try:
                        await self.puppet_think_once()
                    except Exception as exc:  # noqa: BLE001
                        self._log.warning("[替我想] 领单循环异常（Bot %s）：%r", self._bot_id[:12], exc)
                await self.deliver_once()
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                self._log.warning("[聊天室] 投递循环异常（Bot %s）：%r", self._bot_id[:12], exc)
            try:
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                return

    def start(self) -> None:
        """起后台循环（幂等）。"""
        if self.running:
            return
        self._stopping = False
        self._task = asyncio.create_task(self.run_forever())
        self._log.info("[聊天室] 投递循环已启动（Bot %s）", self._bot_id[:12])

    async def stop(self) -> None:
        """停后台循环（热重载 / 卸载时必须停，否则成孤儿任务）。"""
        self._stopping = True
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: B014
                pass
        self._log.info("[聊天室] 投递循环已停止（Bot %s）", self._bot_id[:12])

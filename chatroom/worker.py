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
import json
import logging
from typing import Any, Dict, Optional

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 领单间隔（秒）。太小会空转刷日志，太大会让"点了发送"迟迟没反应。
DEFAULT_POLL_INTERVAL = 2.0

#: 递话失败最多重试几次（超过就标超时）
DEFAULT_MAX_ATTEMPTS = 3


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

    # ---- 统计 ----

    @property
    def delivered_count(self) -> int:
        """已成功递出的条数（本实例）。"""
        return self._delivered

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ---- 主循环 ----

    async def deliver_once(self) -> int:
        """处理**一条**待办。返回 1 = 递出去了；0 = 没有或失败。

        ⚠️ **一次只领一条** —— 这是同一 Bot 内串行的保证。
        """
        try:
            pendings = self._ledger.pending_deliveries(self._bot_id, limit=1)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 领单失败（Bot %s）：%r", self._bot_id[:12], exc)
            return 0
        if not pendings:
            return 0
        task: Dict[str, Any] = pendings[0]
        delivery_id = str(task.get("delivery_id") or "")
        sender_account = str(task.get("sender_account") or "")
        if sender_account.startswith("peer.") or delivery_id.startswith("peer_"):
            # 旧版待发的 peer 回灌不再投进群流，避免升级后触发额外回复。
            try:
                self._ledger.cancel_pending_peer_delivery(delivery_id, self._bot_id)
            except Exception as exc:  # noqa: BLE001
                self._log.warning("[聊天室] 收口旧 peer 投递失败（%s）：%r", delivery_id, exc)
            return 0
        raw_group_id = str(task.get("group_id") or "")
        is_line = bool(str(task.get("turn_id") or ""))
        # ⚠️ **开阀要在抢占之前**：开阀失败就这轮不领（单还在 pending，下轮再试），
        #    避免「领了单、开阀失败、话递出去被吞」的窗口。
        if self._valve is not None and raw_group_id and is_line:
            if self._rpc_allowed is not None and not self._rpc_allowed():
                return 0
            try:
                opened = await self._valve.ensure_group(raw_group_id, True)
            except Exception as exc:  # noqa: BLE001
                opened = False
                self._log.warning("[聊天室] 开阀异常（Bot %s）：%r", self._bot_id[:12], exc)
            if not opened:
                return 0
        # ⚠️ 抢占是**原子**的（条件 UPDATE）⇒ 两个实例不会递同一条
        if not self._ledger.claim_delivery(delivery_id, self._bot_id):
            return 0
        content = str(task.get("content") or "")
        # ⚠️ **group_id 为空 ⇒ 私聊**（宿主按 group_info 是否为 None 分私聊/群聊）。
        #    群聊任务一定带 group_id；只有私聊任务留空 ⇒ 传 None 让信封不带 group_info。
        send_group_id = raw_group_id if raw_group_id else None
        # ⚠️ 消息段（2026-11-29 用户发图）：segments 非空 ⇒ 递 seglist
        #    （text/image 段，图前带「[图N]」标号）；空 = 纯文本老路。
        segments_raw = str(task.get("segments") or "")
        segments = None
        if segments_raw:
            try:
                segments = json.loads(segments_raw)
            except Exception:  # noqa: BLE001
                self._log.warning("[聊天室] 投递 %s 的消息段不是合法 JSON，按纯文本递", delivery_id)
                segments = None
        try:
            if segments:
                ok = await self._gateway.send_segments(
                    self._bot_id,
                    segments,
                    user_id=str(task.get("sender_account") or ""),
                    user_nickname=str(task.get("sender_nickname") or ""),
                    group_id=send_group_id,
                    group_name=str(task.get("group_name") or ""),
                )
            else:
                ok = await self._gateway.send_text(
                    self._bot_id,
                    content,
                    user_id=str(task.get("sender_account") or ""),
                    user_nickname=str(task.get("sender_nickname") or ""),
                    group_id=send_group_id,
                    group_name=str(task.get("group_name") or ""),
                )
        except Exception as exc:  # noqa: BLE001
            ok = False
            self._log.warning(
                "[聊天室] 递话给 Bot %s 时出错：%r", self._bot_id[:12], exc
            )
        if ok:
            self._delivered += 1
            self._log.info(
                "[聊天室] 已递话（Bot %s）：%s", self._bot_id[:12], content[:40]
            )
            return 1
        # 失败 ⇒ 放回待办（次数用尽才标超时）
        try:
            requeued = self._ledger.requeue_delivery(delivery_id, self._max_attempts)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 回填投递状态失败：%r", exc)
            return 0
        if requeued:
            self._log.warning(
                "[聊天室] 递话失败，已放回待办（Bot %s）：%s", self._bot_id[:12], content[:40]
            )
        else:
            self._log.warning(
                "[聊天室] 递话连续失败 %d 次，标记超时（Bot %s）：%s",
                self._max_attempts, self._bot_id[:12], content[:40],
            )
        return 0

    async def run_forever(self) -> None:
        """后台循环：每隔 ``poll_interval`` 领一条单。"""
        self._stopping = False
        while not self._stopping:
            try:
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

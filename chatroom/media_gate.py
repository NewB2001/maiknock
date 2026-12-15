# -*- coding: utf-8 -*-
"""麦麦聊天室 · 跨 Bot 媒体生成闸门（2026-12-15）。

**为什么需要**：多个 Bot 往往共用同一个下游 API Key（RunningHub 生图 /
TTS 语音）。这类服务按「账号」限并发 —— 例如 RunningHub 不充会员只有
1 个并发，超出会返回 421 /「API queue limit reached」。群聊里「并行接话」
时几只 Bot 同时回复、又都开着图片/语音 ⇒ 几只 Bot 在同一秒各自发起生图 /
合成请求 ⇒ 只有一个成功，其余报错 / 回退文字。

**怎么做**：把闸门放进**共享账本**（`chatroom.db`，所有 Bot 进程都读写
同一份）—— 有限个槽位（默认每类媒体 1 个）+ FIFO 排队 + 租约续期。
这就是跨进程的「信号量 + 排号」，效果类似 Java 里的 `Semaphore(1)`
（`fair = true` 的公平信号量）：谁先来谁先画，后到的等着。

**两类闸门互相独立**：``image``（生图）与 ``voice``（语音合成）各一个队列，
互不阻塞（生图与 TTS 通常不是同一个服务/账号）。

**用法**（``ledger`` 为 ``ChatroomLedger``；没开账本时降级为不拦）::

    gate = MediaGate(ledger, bot_id=bot_id, log=logger)
    async with gate.slot("image", limit=1, label="...", wait_timeout=300.0) as ok:
        if not ok:
            return            # 排队超时
        await call_image_api(...)

**纯标准库**（asyncio / time / uuid / logging）⇒ 可离线单测。
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Optional

#: 闸门名
GATE_IMAGE = "image"
GATE_VOICE = "voice"

#: 默认并发槽数（1 = 全账号同一时刻只允许一个请求）
DEFAULT_LIMIT = 1

#: 默认等待上限（秒）：生图后台任务可以多等一会儿；语音在发送钩子里
#: （钩子超时 180 秒）要留出合成时间，所以短得多。
DEFAULT_WAIT_IMAGE = 300.0
DEFAULT_WAIT_VOICE = 90.0

#: 租约：持有者每 renew_interval 续一次；进程崩溃/被强杀时最多等一个 lease 周期
#: 自动回收槽位。必须 > renew_interval 且 > 轮询一次的最大卡顿。
DEFAULT_LEASE_SECONDS = 90.0
DEFAULT_RENEW_INTERVAL = 20.0
DEFAULT_POLL_INTERVAL = 0.4


def _clamp_limit(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = DEFAULT_LIMIT
    return max(1, min(8, n))


def _clamp_wait(value: Any, default: float) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return float(default)
    if f != f:  # NaN
        return float(default)
    return max(1.0, min(600.0, f))


class MediaGate:
    """跨进程媒体闸门客户端（每个 Bot 进程一个实例；底层共用共享账本）。"""

    def __init__(
        self,
        ledger: Any,
        *,
        bot_id: str = "",
        log: Optional[logging.Logger] = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        renew_interval: float = DEFAULT_RENEW_INTERVAL,
    ) -> None:
        self.ledger = ledger
        self.bot_id = str(bot_id or "")
        self._log = log or logging.getLogger("plugin.maiknock.webui_companion")
        self._poll_interval = max(0.05, float(poll_interval or DEFAULT_POLL_INTERVAL))
        self._lease_seconds = max(5.0, float(lease_seconds or DEFAULT_LEASE_SECONDS))
        self._renew_interval = max(1.0, float(renew_interval or DEFAULT_RENEW_INTERVAL))

    # ── 取号 / 放号 ─────────────────────────────────────────────────────

    async def acquire(
        self,
        gate: str,
        *,
        limit: int = DEFAULT_LIMIT,
        label: str = "",
        wait_timeout: float = DEFAULT_WAIT_IMAGE,
    ) -> Optional[str]:
        """排队直到拿到槽位。返回 holder_id；超时/被取消返回 None。

        账本为空（mock/未初始化）⇒ 返回空串 "" = 放行（不拦，保持旧行为）。
        """
        if self.ledger is None:
            return ""
        gate_s = str(gate or "").strip()
        if not gate_s:
            return ""
        limit_i = _clamp_limit(limit)
        holder_id = "%s:%s" % (self.bot_id or "bot", uuid.uuid4().hex[:12])
        deadline = time.monotonic() + _clamp_wait(wait_timeout, DEFAULT_WAIT_IMAGE)
        last_reason = ""
        try:
            while True:
                try:
                    res = await self.ledger.run(
                        self.ledger.media_gate_try_acquire,
                        gate_s,
                        holder_id,
                        self.bot_id,
                        str(label or ""),
                        limit_i,
                        self._lease_seconds,
                    )
                except Exception as exc:  # noqa: BLE001
                    # 账本单次失败（撞锁等）不致命：等下一轮再试
                    last_reason = repr(exc)
                    res = None
                if isinstance(res, dict) and res.get("acquired"):
                    return holder_id
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(self._poll_interval)
        except asyncio.CancelledError:
            await self._safe_abandon(gate_s, holder_id)
            raise
        # 超时：清掉自己的排队行，别堵住后面的人
        await self._safe_abandon(gate_s, holder_id)
        if self._log is not None:
            self._log.info(
                "[MaiKnock][媒体闸门] 排队超时（gate=%s 等了 %.0fs 仍未轮到%s）",
                gate_s, _clamp_wait(wait_timeout, DEFAULT_WAIT_IMAGE),
                ("，" + last_reason) if last_reason else "",
            )
        return None

    async def release(self, gate: str, holder_id: str) -> None:
        if self.ledger is None or not holder_id:
            return
        try:
            await self.ledger.run(self.ledger.media_gate_release, str(gate), str(holder_id))
        except Exception as exc:  # noqa: BLE001
            if self._log is not None:
                self._log.warning("[MaiKnock][媒体闸门] 释放槽位失败（%s）：%r", str(gate), exc)

    async def _safe_abandon(self, gate: str, holder_id: str) -> None:
        if self.ledger is None or not holder_id:
            return
        try:
            await self.ledger.run(self.ledger.media_gate_abandon_wait, str(gate), str(holder_id))
        except Exception:  # noqa: BLE001
            pass

    async def _renew_loop(self, gate: str, holder_id: str) -> None:
        while True:
            await asyncio.sleep(self._renew_interval)
            try:
                ok = await self.ledger.run(
                    self.ledger.media_gate_renew, gate, holder_id, self._lease_seconds
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if self._log is not None:
                    self._log.warning("[MaiKnock][媒体闸门] 续租失败（%s）：%r", gate, exc)
                continue
            if ok is False and self._log is not None:
                self._log.warning(
                    "[MaiKnock][媒体闸门] 续租时发现槽位已不在（gate=%s holder=%s）",
                    gate, holder_id,
                )

    @asynccontextmanager
    async def slot(
        self,
        gate: str,
        *,
        limit: int = DEFAULT_LIMIT,
        label: str = "",
        wait_timeout: float = DEFAULT_WAIT_IMAGE,
    ) -> AsyncIterator[bool]:
        """``async with gate.slot(...) as ok:`` —— 拿到槽位（ok=True）才干活，
        退出时自动释放；没拿到（超时）ok=False。"""
        holder = await self.acquire(
            gate, limit=limit, label=label, wait_timeout=wait_timeout
        )
        if holder is None:
            yield False
            return
        if not holder:  # 账本为空 ⇒ 放行（不持有、不释放）
            yield True
            return
        renew_task: Optional[asyncio.Task] = None
        try:
            renew_task = asyncio.create_task(self._renew_loop(str(gate), holder))
            yield True
        finally:
            if renew_task is not None:
                renew_task.cancel()
                try:
                    await renew_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            await self.release(str(gate), holder)

    async def state(self, gate: str) -> Dict[str, Any]:
        """调试/单测：当前持有者与等待队列。"""
        if self.ledger is None:
            return {"gate": str(gate), "holders": [], "waiters": []}
        try:
            return await self.ledger.run(self.ledger.media_gate_state, str(gate))
        except Exception:  # noqa: BLE001
            return {"gate": str(gate), "holders": [], "waiters": []}

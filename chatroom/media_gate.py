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

**生图闸门按模型卡片分流**（2026-12-20）：闸门键为 ``image:<模型卡片 id>``
（见 :func:`image_gate_key`）—— 同一个模型卡片下的多个 Bot 共用配置的并发槽数
（同一生图 API Key 的前提），不同模型卡片各自独立、互不排队。

**用法**（``ledger`` 为 ``ChatroomLedger``；没开账本时降级为不拦）::

    gate = MediaGate(ledger, bot_id=bot_id, log=logger)
    async with gate.slot("image", limit=1, label="...", wait_timeout=150.0) as ok:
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


def image_gate_key(model_id: str) -> str:
    """生图闸门键：按生图模型卡片分流（``image:<模型卡片 id>``）。

    模型 ID 为空时退回旧键 ``image``，兼容旧调用方。
    """
    mid = str(model_id or "").strip()
    return f"{GATE_IMAGE}:{mid}" if mid else GATE_IMAGE

#: 默认并发槽数（1 = 全账号同一时刻只允许一个请求；生图账号常见 1 并发）
DEFAULT_LIMIT = 1

#: 语音默认并发（默认 10：TokenHub MiniMax 语音文档未明示并发数，腾讯云传统 TTS
#: 的 20 路是另一套产品、不适用；10 为保守值。硅基流动按 RPM/TPM 限流）。
DEFAULT_VOICE_LIMIT = 10

#: 配置可设上限（放宽到 64，兼容可加购并发包的账号）
MAX_LIMIT = 64

#: 默认等待上限（秒）：生图后台任务可以多等一会儿；语音在发送钩子里
#: （钩子超时 180 秒）要留出合成时间，所以短得多。
#: 2026-12-16 用户拍板：生图 300 → 150，语音 90 → 45。
#: 2026-12-22 用户拍板：语音 45 → 30，且语义从「排队等待」改为
#: 「排队 + 并发合成 + 拼完最终音频」的总时限。
DEFAULT_WAIT_IMAGE = 150.0
DEFAULT_WAIT_VOICE = 30.0

#: 租约：持有者每 renew_interval 续一次；进程崩溃/被强杀时最多等一个 lease 周期
#: 自动回收槽位。必须 > renew_interval 且 > 轮询一次的最大卡顿。
DEFAULT_LEASE_SECONDS = 90.0
DEFAULT_RENEW_INTERVAL = 20.0
DEFAULT_POLL_INTERVAL = 0.4


class MediaGateLost(RuntimeError):
    """槽位在持有期间失效（续租失败 / 被别人抢走）。调用方必须中止下游 API 调用。"""


class MediaLease:
    """``slot`` 让出的租约句柄。

    保留 ``bool`` 语义（老调用方 ``if not ok`` 不用改），同时把「续租发现
    槽位已丢」这件事暴露出来：调用方可在真正调下游 API 前 ``ensure_valid()``。
    """

    def __init__(self, gate: str, holder_id: str) -> None:
        self.gate = str(gate)
        self.holder_id = str(holder_id)
        self.valid = True
        self.reason = ""
        self._lost = asyncio.Event()

    def __bool__(self) -> bool:
        return self.valid

    def mark_lost(self, reason: str) -> None:
        if self.valid:
            self.valid = False
            self.reason = str(reason)
            self._lost.set()

    async def ensure_valid(self) -> None:
        if not self.valid:
            raise MediaGateLost(
                "媒体闸门租约已失效（%s / %s）：%s" % (self.gate, self.holder_id, self.reason)
            )


def _clamp_limit(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, n))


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
        # F-28：lease 必须显著大于 renew_interval，否则「还没续上就过期」。
        # 旧实现各自 clamp，构造 MediaGate(lease=5, renew=20) 会得到永远
        # 抢不到槽的组合；这里直接规整，并在日志留痕。
        if self._lease_seconds <= self._renew_interval * 2:
            if log is not None:
                log.warning(
                    "[MaiKnock][媒体闸门] 续租间隔 %.1fs 对租约 %.1fs 过长，已收窄到 %.1fs",
                    self._renew_interval, self._lease_seconds,
                    max(1.0, self._lease_seconds / 3.0),
                )
            self._renew_interval = max(1.0, self._lease_seconds / 3.0)
        self._noop_warn_at = 0.0

    # ── 取号 / 放号 ─────────────────────────────────────────────────────

    def _warn_no_ledger(self, what: str) -> None:
        """ledger=None 是合法降级，但要有节流日志，别静默放行。"""
        now = time.monotonic()
        if self._log is not None and now - self._noop_warn_at >= 60.0:
            self._log.warning("[MaiKnock][媒体闸门] %s（60 秒内只提示一次）", what)
            self._noop_warn_at = now

    async def acquire(
        self,
        gate: str,
        *,
        limit: int = DEFAULT_LIMIT,
        label: str = "",
        wait_timeout: float = DEFAULT_WAIT_IMAGE,
    ) -> Optional[str]:
        """排队直到拿到槽位。返回 holder_id；超时/被取消返回 None。

        账本不可用（未初始化）⇒ 返回空串 "" = 放行（不拦，保持旧行为）。
        """
        if self.ledger is None:
            self._warn_no_ledger("闸门未就绪，本次不拦")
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

    async def release(self, gate: str, holder_id: str) -> bool:
        """归还槽位；返回是否真的从账本删掉了 holder。

        F-12：释放失败不能只 warning 就走人。先有界重试，仍失败就把这条
        holder 的租约压到 5 秒，避免后面的 Bot 白等一个 90 秒 lease 周期。
        """
        if self.ledger is None or not holder_id:
            if self.ledger is None:
                self._warn_no_ledger("释放时账本未就绪，跳过")
            return True
        gate_s, hid = str(gate), str(holder_id)
        last_exc: Any = None
        for attempt in range(3):
            try:
                ok = await self.ledger.run(self.ledger.media_gate_release, gate_s, hid)
                if ok is not False:
                    return True
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if self._log is not None:
                    self._log.warning(
                        "[MaiKnock][媒体闸门] 释放槽位失败（%s，第 %d 次）：%r",
                        gate_s, attempt + 1, exc,
                    )
            if attempt < 2:
                await asyncio.sleep(0.1 * (attempt + 1))
        try:
            await self.ledger.run(self.ledger.media_gate_renew, gate_s, hid, 5.0)
            if self._log is not None:
                self._log.warning(
                    "[MaiKnock][媒体闸门] 槽位释放失败，已把租约压到 5 秒（%s / %s）：%r",
                    gate_s, hid, last_exc,
                )
        except Exception as exc:  # noqa: BLE001
            if self._log is not None:
                self._log.warning(
                    "[MaiKnock][媒体闸门] 缩短残留租约也失败（%s / %s）：%r",
                    gate_s, hid, exc,
                )
        return False

    async def _safe_abandon(self, gate: str, holder_id: str) -> None:
        if self.ledger is None or not holder_id:
            return
        gate_s, hid = str(gate), str(holder_id)
        for attempt in range(2):
            try:
                await self.ledger.run(self.ledger.media_gate_abandon_wait, gate_s, hid)
                return
            except Exception as exc:  # noqa: BLE001
                if self._log is not None:
                    self._log.warning(
                        "[MaiKnock][媒体闸门] 放弃排队失败（%s，第 %d 次）：%r",
                        gate_s, attempt + 1, exc,
                    )
                if attempt == 0:
                    await asyncio.sleep(0.1)
        # 排队行删不掉也别让它堵 FIFO 到租约到期：直接把 lease_until 压到此刻。
        try:
            await self.ledger.run(self.ledger.media_gate_expire_wait, gate_s, hid)
        except Exception as exc:  # noqa: BLE001
            if self._log is not None:
                self._log.warning(
                    "[MaiKnock][媒体闸门] 作废排队行失败（%s / %s）：%r", gate_s, hid, exc
                )

    async def _renew_loop(self, gate: str, lease: MediaLease) -> None:
        consecutive = 0
        fail_limit = max(2, int(self._lease_seconds / self._renew_interval) - 1)
        # F-29：账本用 time.time() 记租约，本地排队用 monotonic()。墙上时钟
        # 前跳/后跳超过半个租约时，两者关系已不可信 ⇒ 立即让租约失效，
        # 不再让原持有者继续调下游 API。
        clock_anchor = time.time() - time.monotonic()
        while lease.valid:
            await asyncio.sleep(self._renew_interval)
            drift = abs((time.time() - time.monotonic()) - clock_anchor)
            if drift >= self._lease_seconds / 2:
                reason = f"检测到墙上时钟跳变 {drift:.0f}s（gate={gate}）"
                if self._log is not None:
                    self._log.warning("[MaiKnock][媒体闸门] %s，租约作废", reason)
                lease.mark_lost(reason)
                return
            try:
                ok = await self.ledger.run(
                    self.ledger.media_gate_renew, gate, lease.holder_id, self._lease_seconds
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                consecutive += 1
                if self._log is not None:
                    self._log.warning("[MaiKnock][媒体闸门] 续租失败（%s）：%r", gate, exc)
                if consecutive >= fail_limit:
                    lease.mark_lost(f"连续 {consecutive} 次续租异常：{exc}")
                    return
                continue
            consecutive = 0
            if ok is False:
                reason = "续租时发现槽位已不在（gate=%s holder=%s）" % (gate, lease.holder_id)
                if self._log is not None:
                    self._log.warning("[MaiKnock][媒体闸门] %s", reason)
                lease.mark_lost(reason)
                return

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
        退出时自动释放；没拿到（超时）ok=False。

        拿到的 ``ok`` 是 :class:`MediaLease`（保留 bool 语义）。若后台续租
        发现槽位已丢，``ok.valid`` 会变 False，调用方在真正调下游 API 前应
        ``await ok.ensure_valid()``；失效会抛 :class:`MediaGateLost`。
        """
        holder = await self.acquire(
            gate, limit=limit, label=label, wait_timeout=wait_timeout
        )
        if holder is None:
            yield False
            return
        if not holder:  # 账本为空 ⇒ 放行（不持有、不释放）
            yield True
            return
        lease = MediaLease(str(gate), holder)
        renew_task: Optional[asyncio.Task] = None
        try:
            renew_task = asyncio.create_task(self._renew_loop(str(gate), lease))
            yield lease
        finally:
            if renew_task is not None:
                renew_task.cancel()
                try:
                    await renew_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            await self.release(str(gate), holder)

    async def state(self, gate: str) -> Dict[str, Any]:
        """调试/单测：当前持有者与等待队列。**读失败如实回 error**，不再谎报空态。"""
        if self.ledger is None:
            self._warn_no_ledger("读闸门状态时账本未就绪")
            return {"ok": False, "error": "账本未就绪", "gate": str(gate),
                    "holders": [], "waiters": []}
        try:
            result = await self.ledger.run(self.ledger.media_gate_state, str(gate))
            out = dict(result) if isinstance(result, dict) else {}
            out.setdefault("ok", True)
            return out
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                    "gate": str(gate), "holders": [], "waiters": []}

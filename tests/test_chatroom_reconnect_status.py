# -*- coding: utf-8 -*-
"""聊天室 · 重连后状态回写（2026-11-28 恢复机制根因）离线单测。

运行：
    python test_chatroom_reconnect_status.py

钉死（用户报「启动 Bot2 后小樱依旧禁用」的根因）：
① 网关连上 / 断开时触发状态变化回调，且**只在连通性翻转时触发一次**
   （ping 成功、重复 connect 不再触发 ⇒ 不会刷爆账本）；
② 回调能让账本状态从 gateway_off 翻回 ready（模拟 Bot2 恢复）；
③ 未注册回调时什么都不做（不误伤不用账本的场景）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chatroom.gateway import MaimConnection  # noqa: E402
from chatroom.ledger import ChatroomLedger  # noqa: E402
from chatroom.roster import is_selectable  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


class FakeWS:
    def __init__(self, ping_fails: bool = False) -> None:
        self.ping_fails = ping_fails
        self.closed = 0

    async def ping(self):
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        if self.ping_fails:
            fut.set_exception(RuntimeError("gone"))
        else:
            fut.set_result(True)
        return fut

    async def close(self) -> None:
        self.closed += 1

    async def send(self, data: str) -> None:
        pass


async def _connect_with_fake(conn: MaimConnection, ws: FakeWS) -> bool:
    """绕开真实 websockets.connect，直接把假连接塞进去走连通路径。"""
    import chatroom.gateway as gw

    orig = gw.__dict__.get("websockets")

    class FakeModule:
        @staticmethod
        async def connect(*args, **kwargs):
            return ws

    # connect() 内部是 import websockets（局部导入）⇒ 塞进 sys.modules
    import types
    fake_mod = types.ModuleType("websockets")
    fake_mod.connect = FakeModule.connect  # type: ignore[attr-defined]
    sys.modules["websockets"] = fake_mod
    try:
        return await conn.connect()
    finally:
        if orig is None:
            sys.modules.pop("websockets", None)
        else:
            sys.modules["websockets"] = orig  # type: ignore[assignment]


def main() -> int:
    print("== 1. 连通性翻转回调只触发一次 ==")
    conn = MaimConnection("bot_x", "key")
    events: list[tuple] = []
    conn.set_connection_change_callback(lambda ok, err: events.append((ok, err)))

    async def scenario():
        ws = FakeWS()
        ok = await _connect_with_fake(conn, ws)
        check("假连接连上", ok is True)
        check("连上 ⇒ 回调(True)", len(events) == 1 and events[0][0] is True, str(events))

        # 再 connect / ping 成功：不应重复触发
        await conn.connect()
        await conn.ping_once()
        check("重复 connect + ping 不重复回调", len(events) == 1, str(events))

        # ping 失败 ⇒ 断线 ⇒ 回调(False)
        ws2 = FakeWS(ping_fails=True)
        conn._ws = ws2
        await conn.ping_once()
        check("断线 ⇒ 回调(False)", len(events) == 2 and events[1][0] is False, str(events))

        # 再连上 ⇒ 又回调(True)
        await _connect_with_fake(conn, FakeWS())
        check("重连 ⇒ 回调(True)", len(events) == 3 and events[2][0] is True, str(events))

    asyncio.run(scenario())

    print("== 2. 回调驱动账本状态 gateway_off → ready ==")
    import tempfile
    import os

    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "t.db")
        led = ChatroomLedger(db, bot_id="bot2")
        led.open()
        led.set_bot_status("bot2", "gateway_off", handshake_ok=False, detail="403")
        row = led.get_bot_status("bot2")
        check("初始 gateway_off 不可用", row and not is_selectable(row["status"]), str(row))

        # 模拟回调：连上 ⇒ 重写账本为 ready
        conn2 = MaimConnection("bot2", "key")
        seen: list[bool] = []

        def on_change(connected: bool, error: str) -> None:
            seen.append(connected)
            led.set_bot_status(
                "bot2", "ready" if connected else "gateway_off",
                handshake_ok=connected, detail="" if connected else error,
            )

        conn2.set_connection_change_callback(on_change)
        asyncio.run(_connect_with_fake(conn2, FakeWS()))
        row2 = led.get_bot_status("bot2")
        check("回调触发了", seen == [True], str(seen))
        check("账本翻成 ready 可用", row2 and is_selectable(row2["status"]), str(row2))
        led.close()

    print("== 3. 无回调不误伤 ==")
    conn3 = MaimConnection("bot_x", "key")
    ok = asyncio.run(_connect_with_fake(conn3, FakeWS()))
    check("无回调时连接照常成功", ok is True)

    print("\n=== 全部通过 ===" if not FAILED else f"\n=== 失败 {len(FAILED)} 项 ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())

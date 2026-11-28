# -*- coding: utf-8 -*-
"""聊天室 · 心跳失联检测（2026-11-28）离线单测。

运行：
    python test_chatroom_heartbeat_watch.py

钉死（用户问「中途突然停止运行能不能检测」）：
① 心跳超时判据：新鲜时间戳不算失联，超过阈值算失联，空值不误伤；
② build_roster 把「账本写 ready 但心跳超时」的 Bot 判成 stopped（不可用）；
③ 心跳新鲜的 Bot 仍判 ready；
④ ledger.touch_bot_status 只刷 updated_at，不碰 status/头像/风格。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chatroom.ledger import ChatroomLedger  # noqa: E402
from chatroom.roster import (  # noqa: E402
    HEARTBEAT_STALE_SECONDS,
    build_roster,
    is_heartbeat_stale,
    is_selectable,
)

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


def stamp(seconds_ago: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - seconds_ago))


def main() -> int:
    print("== 1. 心跳超时判据 ==")
    now = time.time()
    check("刚打卡不算失联", not is_heartbeat_stale(stamp(5), now=now))
    check("阈值内不算失联", not is_heartbeat_stale(stamp(60), now=now))
    check("超阈值算失联", is_heartbeat_stale(stamp(200), now=now))
    check("空时间不误伤", not is_heartbeat_stale("", now=now))
    check("乱格式不误伤", not is_heartbeat_stale("not-a-time", now=now))

    print("== 2. build_roster 失联覆盖 ==")
    reg = [{"bot_id": "b1", "name": "小樱", "directory": ".", "desired_state": "running"}]

    def status_row(updated: str) -> dict:
        return {
            "bot_id": "b1", "status": "ready", "detail": "",
            "handshake_ok": True, "style_fixed": True, "updated_at": updated,
        }

    # 账本写 ready + 心跳新鲜 ⇒ ready 可用
    fresh = build_roster(reg, [status_row(stamp(10))])[0]
    check("心跳新鲜 ⇒ ready 可用",
          fresh["status"] == "ready" and is_selectable(fresh["status"]), str(fresh))

    # 账本写 ready + desired_state=running + 心跳超时 ⇒ stopped 不可用（进程崩了的场景）
    dead = build_roster(reg, [status_row(stamp(300))])[0]
    check("心跳超时 ⇒ stopped 不可用",
          dead["status"] == "stopped" and not is_selectable(dead["status"]), str(dead))
    check("失联 detail 有说明", "心跳超时" in dead["detail"], str(dead["detail"]))

    # 本来就是 gateway_off 的，不该被失联逻辑影响（仍 gateway_off）
    off = dict(status_row(stamp(300)))
    off["handshake_ok"] = False
    off["status"] = "gateway_off"
    off_row = build_roster(reg, [off])[0]
    check("gateway_off 不被失联逻辑覆盖", off_row["status"] == "gateway_off", str(off_row))

    print("== 3. touch_bot_status 只刷时间戳 ==")
    with tempfile.TemporaryDirectory() as tmp:
        led = ChatroomLedger(os.path.join(tmp, "t.db"), bot_id="b1")
        led.open()
        led.set_bot_status("b1", "ready", handshake_ok=True, style_fixed=True, name="小樱")
        before = led.get_bot_status("b1")
        old_time = stamp(300)
        # 手工把时间戳改旧，模拟很久没打卡
        with led.write() as conn:
            conn.execute("UPDATE bot_status SET updated_at=? WHERE bot_id=?", (old_time, "b1"))
        check("打卡前时间戳是旧的", led.get_bot_status("b1")["updated_at"] == old_time)

        ok = led.touch_bot_status("b1")
        check("touch 返回 True", ok is True)
        after = led.get_bot_status("b1")
        check("时间戳被刷新", after["updated_at"] != old_time, str(after["updated_at"]))
        check("status 没被改", after["status"] == before["status"], str(after))
        check("头像/风格没被改", after["style_fixed"] == before["style_fixed"], str(after))
        led.close()

    print("\n=== 全部通过 ===" if not FAILED else f"\n=== 失败 {len(FAILED)} 项 ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())

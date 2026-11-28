# -*- coding: utf-8 -*-
"""聊天室 · Bot 可用性 + 轻量状态接口（2026-11-28）离线单测。

运行：
    python test_chatroom_bot_availability.py

钉死：
① roster.is_selectable 四态判据（ready/style_unfixed 可用，其余不可用）；
② ChatroomService.shell_bot_status 返回每个 Bot 的 status / available；
③ mock 模式能从成员池兜底状态，无状态的 Bot 不误伤（available=True）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chatroom.roster import is_selectable  # noqa: E402
from chatroom.service import ChatroomService  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


def main() -> int:
    print("== 1. 四态判据 ==")
    check("ready 可用", is_selectable("ready"))
    check("style_unfixed 可用（只提示不拦）", is_selectable("style_unfixed"))
    check("stopped 不可用", not is_selectable("stopped"))
    check("gateway_off 不可用", not is_selectable("gateway_off"))
    check("unknown 不可用", not is_selectable("unknown"))

    print("== 2. shell_bot_status（mock 模式，成员池兜底）==")
    svc = ChatroomService()
    result = asyncio.run(svc.shell_bot_status())
    check("返回 ok", result.get("ok") is True)
    bots = {b["peer_member_id"]: b for b in result.get("bots", [])}
    check("带出全部受管 Bot", len(bots) == 5, f"实际 {len(bots)}")

    # mock_data 实际分布：hinata=ready, sakura=stopped, kakashi=ready,
    #                      ino=gateway_off, shikamaru=stopped
    check("ready→available=True",
          bots.get("bot_hinata", {}).get("status") == "ready"
          and bots["bot_hinata"]["available"] is True,
          str(bots.get("bot_hinata")))
    check("stopped→available=False",
          bots.get("bot_sakura", {}).get("status") == "stopped"
          and bots["bot_sakura"]["available"] is False,
          str(bots.get("bot_sakura")))
    check("gateway_off→available=False",
          bots.get("bot_ino", {}).get("status") == "gateway_off"
          and bots["bot_ino"]["available"] is False,
          str(bots.get("bot_ino")))
    check("status_label 带出中文",
          bots.get("bot_hinata", {}).get("status_label") == "可接入",
          str(bots.get("bot_hinata")))

    print("== 3. 无状态不误伤 ==")
    check("status 空 ⇒ available=True", is_selectable("") is False)  # 判据本身：空不算 ready
    # 接口层对「完全没有状态信息」的 Bot 兜底 available=True，避免误伤
    svc2 = ChatroomService()
    # 造一个成员池里没状态、managed 里也没状态的场景
    for pid in list(svc2._members):
        member = svc2._members[pid]
        if member.get("kind") == "bot":
            member["status"] = ""
    # managed_bots（mock）没带 status ⇒ 从成员池取到空 ⇒ 接口兜底 True
    r2 = asyncio.run(svc2.shell_bot_status())
    check("全无状态时接口兜底可用",
          all(b["available"] is True for b in r2.get("bots", [])),
          str(r2.get("bots")))

    print("\n=== 全部通过 ===" if not FAILED else f"\n=== 失败 {len(FAILED)} 项 ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())

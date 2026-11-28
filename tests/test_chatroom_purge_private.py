# -*- coding: utf-8 -*-
"""聊天室 · 删「我的角色」时清理私聊数据（2026-11-28 补缺口）离线单测。

运行：
    python test_chatroom_purge_private.py

钉死：
① 按 delivery.sender_member_id 反查线程，物理删 message/segment/delivery/voice_blob；
② room_id 结尾兜底（没有投递行的孤儿线程也能删）；
③ 只删目标角色，别的角色 / 群聊房间数据一律不动；
④ 空 member_id 不误删。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chatroom.ledger import ChatroomLedger  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


def seed(led: ChatroomLedger) -> None:
    """造 2 个角色的私聊 + 1 个群聊房间的数据。"""
    def msg(seg: str, room: str, mid: str, content: str) -> dict:
        return {
            "message_id": f"m_{seg}", "segment_id": seg, "room_id": room,
            "speaker_member_id": mid, "speaker_name": mid, "kind": "reply",
            "content": content, "created_at": "2026-11-28 10:00:00",
        }

    led.append_segment("private_bot_a_role_naruto", "seg_n1", messages=[
        msg("seg_n1", "private_bot_a_role_naruto", "role_naruto", "鸣人的话")])
    led.append_segment("private_bot_b_role_naruto", "seg_n2", messages=[
        msg("seg_n2", "private_bot_b_role_naruto", "role_naruto", "鸣人另一句")])
    led.append_segment("private_bot_a_role_sasuke", "seg_s1", messages=[
        msg("seg_s1", "private_bot_a_role_sasuke", "role_sasuke", "佐助的话")])
    # 孤儿线程：只有 segment+message，没有 delivery（测兜底）
    led.append_segment("private_bot_c_role_naruto", "seg_n3", messages=[
        msg("seg_n3", "private_bot_c_role_naruto", "role_naruto", "孤儿线程里的话")])
    # 群聊房间数据
    led.append_segment("room_group_1", "seg_g1", messages=[
        msg("seg_g1", "room_group_1", "role_naruto", "群聊里鸣人的话")])
    # delivery 反查（鸣人 2 条 + 佐助 1 条）
    for did, rid, sender in [
        ("d1", "private_bot_a_role_naruto", "role_naruto"),
        ("d2", "private_bot_b_role_naruto", "role_naruto"),
        ("d3", "private_bot_a_role_sasuke", "role_sasuke"),
    ]:
        led.enqueue_delivery(delivery_id=did, target_bot_id="bot_x", content="x",
                             room_id=rid, segment_id=did, sender_member_id=sender,
                             sender_platform="webui", sender_account="a", sender_nickname="n",
                             group_id="g", group_name="g", seq=1, turn_id="", wave=0)
    # 语音附件（挂在鸣人的消息上）
    led.save_voice("voice_m_n1", "data:audio/mpeg;base64,AAAA")
    led.attach_voice("m_seg_n1", "voice_m_n1")


def count(led: ChatroomLedger, table: str, where: str = "") -> int:
    with led.read() as conn:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table} {where}").fetchone()[0])


def main() -> int:
    print("== 删 role_naruto 的私聊，其他不动 ==")
    with tempfile.TemporaryDirectory() as tmp:
        led = ChatroomLedger(os.path.join(tmp, "t.db"), bot_id="bot1")
        led.open()
        seed(led)
        check("初始 message=5", count(led, "message") == 5, str(count(led, "message")))
        check("初始 segment=5", count(led, "segment") == 5)
        check("初始 voice=1", count(led, "voice_blob") == 1)

        r = led.delete_private_threads_for_member("role_naruto")
        print("  purge:", r)
        check("threads=3（2 反查 + 1 兜底）", r["threads"] == 3, str(r))
        check("messages 删了 3（鸣人私聊 3 条）", r["messages"] == 3, str(r))
        check("segments 删了 3", r["segments"] == 3, str(r))
        check("deliveries 删了 2", r["deliveries"] == 2, str(r))
        check("voice 删了 1", r["voices"] == 1, str(r))

        check("剩 2 条 message（佐助 + 群聊鸣人，群聊不删）",
              count(led, "message") == 2, str(count(led, "message")))
        check("佐助的 segment 还在", count(led, "segment", "WHERE room_id='private_bot_a_role_sasuke'") == 1)
        check("群聊 segment 没被误删", count(led, "segment", "WHERE room_id='room_group_1'") == 1)
        check("群聊 message 没被误删", count(led, "message", "WHERE room_id='room_group_1'") == 1)
        check("佐助的 delivery 还在", count(led, "delivery") == 1)
        check("voice_blob 清空", count(led, "voice_blob") == 0)

        # 空 member_id 不误删
        r2 = led.delete_private_threads_for_member("")
        check("空 id 不删任何东西", r2 == {}, str(r2))
        check("佐助数据仍在", count(led, "message") == 2)
        led.close()

    print("\n=== 全部通过 ===" if not FAILED else f"\n=== 失败 {len(FAILED)} 项 ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())

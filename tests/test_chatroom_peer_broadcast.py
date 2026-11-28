# -*- coding: utf-8 -*-
"""聊天室 · 同幕并行回复隔离与旧 peer 投递兼容回归。

运行：python test_chatroom_peer_broadcast.py
真实回复只写共享账本，不作为 peer 用户消息回灌；串行/复合继续走波间接力。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chatroom.collector import (  # noqa: E402
    ReplyCollector, classify_message, PEER_ACCOUNT_PREFIX,
)
from chatroom.identity import (  # noqa: E402
    session_id_for_group, session_id_for_private, virtual_group_id,
)
from chatroom.ledger import ChatroomLedger  # noqa: E402
from chatroom.worker import DeliveryWorker  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


def mk_msg(account: str, text: str) -> dict:
    return {
        "message_id": "m_" + account + "_1",
        "message_info": {"user_info": {
            "user_id": account, "user_nickname": "春野樱",
        }},
        "processed_plain_text": text,
        "is_command": 0, "is_notify": 0,
    }


async def main() -> int:
    print("== 1. classify_message 认 peer. ==")
    kind, acct, nick = classify_message(mk_msg("peer.ddf73be", "小樱说的话"))
    check("peer. → peer 类", kind == "peer", f"{kind}")
    check("昵称带出来", nick == "春野樱", f"{nick}")
    kind2, _, _ = classify_message(mk_msg("self", "雏田自己"))
    check("self 仍是 bot", kind2 == "bot", f"{kind2}")
    check("前缀常量", PEER_ACCOUNT_PREFIX == "peer.")

    print("== 2. 准备并行群聊房间 ==")
    tmp = tempfile.mkdtemp(prefix="peer-bc-")
    led = ChatroomLedger(os.path.join(tmp, "t.db"), bot_id="7465370a")
    led.open()
    led.create_room("room1", "测试房间", group_id="webui_virtual_group_room1")
    # 三个 Bot 成员：自己 + 两个对方
    led.upsert_member({"member_id": "bot_hinata", "kind": "bot",
                       "display_name": "雏田", "bot_id": "7465370a", "account": "bot.7465370a"})
    led.upsert_member({"member_id": "bot_sakura", "kind": "bot",
                       "display_name": "小樱", "bot_id": "ddf73be", "account": "bot.ddf73be"})
    led.upsert_member({"member_id": "bot_ino", "kind": "bot",
                       "display_name": "井野", "bot_id": "111111", "account": "bot.111111"})
    for mid in ("bot_hinata", "bot_sakura", "bot_ino"):
        led.add_to_room("room1", mid)

    print("== 3. 并行两人回复，不向对方群流排新 peer 投递 ==")
    group_id = virtual_group_id("room1")
    led.append_segment("room1", "seg_parallel", messages=[{
        "message_id": "line_naruto", "speaker_name": "鸣人", "kind": "line",
        "content": "都给我过来！", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }])
    for bot, seq in (("7465370a", 1), ("ddf73be", 2)):
        delivery_id = "line_" + bot
        led.enqueue_delivery(delivery_id, bot, "都给我过来！", room_id="room1",
                             segment_id="seg_parallel", sender_account="user.naruto",
                             sender_nickname="鸣人", group_id=group_id,
                             turn_id="turn_parallel", wave=0, seq=seq)
        check("并行单已递出 " + bot, led.claim_delivery(delivery_id, bot))

    for bot, nickname, content in (("ddf73be", "小樱", "我先查看伤员。"),
                                    ("7465370a", "雏田", "鸣人君，大家都在呢。")):
        col = ReplyCollector(ctx=None, ledger=led, bot_id=bot, sessions={})

        async def fetch_reply(session_id: str, *, bot_id: str = bot,
                              name: str = nickname, text: str = content) -> list[dict]:
            if session_id != session_id_for_group(group_id):
                return []
            return [{"message_id": "reply_" + bot_id, "timestamp": time.time() + 2,
                     "message_info": {"user_info": {"user_id": "self", "user_nickname": name}},
                     "processed_plain_text": text, "is_command": 0, "is_notify": 0}]

        col._fetch = fetch_reply  # type: ignore[method-assign]
        check(nickname + "的回复被采集", await col.poll() == 1)

    with led.read() as conn:
        peer_count = conn.execute(
            "SELECT count(*) FROM delivery WHERE substr(delivery_id,1,5)='peer_'"
        ).fetchone()[0]
        replies = [dict(row) for row in conn.execute(
            "SELECT message_id,segment_id,kind FROM message WHERE kind='reply' AND room_id='room1'"
        ).fetchall()]
        loose_count = conn.execute(
            "SELECT count(*) FROM segment WHERE room_id='room1' AND kind='loose'"
        ).fetchone()[0]
    check("两名 Bot 的回复均归入同一幕", len(replies) == 2
          and all(row["segment_id"] == "seg_parallel" for row in replies), str(replies))
    check("没有新增 peer 回灌投递", peer_count == 0, str(peer_count))
    check("没有误建第二幕", loose_count == 0, str(loose_count))
    timeline = led.list_timeline("room1")
    scene = next(row for row in timeline if row["segment_id"] == "seg_parallel")
    check("时间线不出现重复 peer 气泡", sum(m["kind"] == "reply" for m in scene["messages"]) == 2
          and all(m["kind"] != "peer" for m in scene["messages"]))

    print("== 4. 旧 peer 投递不能抢走真实回复的幕归属 ==")
    legacy = led.enqueue_delivery("peer_legacy_1", "7465370a", "旧 peer 消息",
                                  room_id="room1", sender_account="peer.ddf73be", seq=90)
    led.claim_delivery("peer_legacy_1", "7465370a")
    real = led.find_delivery_for_reply("7465370a", "room1", str(legacy["created_at"]))
    check("旧 peer 单不被选作回复归属", bool(real) and real["delivery_id"] == "line_7465370a", str(real))
    check("旧 peer 单不进入待收/宽限候选",
          all(not str(row["delivery_id"]).startswith("peer_")
              for row in led.pending_collect_targets("7465370a") + led.recent_collect_targets("7465370a")))

    print("== 4b. 升级后旧 peer 待办不会再经网关回灌 ==")
    led.enqueue_delivery("peer_pending_legacy", "111111", "旧 peer 消息",
                         room_id="room1", sender_account="peer.7465370a", seq=100)

    class RecordingGateway:
        def __init__(self) -> None:
            self.sent: list = []

        async def send_text(self, *args: object, **kwargs: object) -> bool:
            self.sent.append((args, kwargs))
            return True

    gateway = RecordingGateway()
    worker = DeliveryWorker(led, gateway, "111111")
    await worker.deliver_once()
    check("旧 peer 待办取消，未发送任何网关消息", not gateway.sent
          and led.get_delivery("peer_pending_legacy")["state"] == "cancelled")

    print("== 5. 无群聊 session 时仍采集私聊回复 ==")
    private_room = "private_bot_ddf73be_custom_001"
    private_segment = "seg_private_empty_sessions"
    private_delivery = "delivery_private_empty_sessions"
    led.append_segment(private_room, private_segment, kind="normal")
    led.enqueue_delivery(
        delivery_id=private_delivery,
        target_bot_id="ddf73be",
        content="只用于离线回归测试",
        room_id=private_room,
        segment_id=private_segment,
        sender_member_id="custom_001",
        sender_platform="qq",
        sender_account="user.custom_001",
        sender_nickname="测试角色",
        group_id="",
        seq=1,
    )
    check("私聊测试投递进入 delivered", led.claim_delivery(private_delivery, "ddf73be"))
    collector = ReplyCollector(ctx=None, ledger=led, bot_id="ddf73be", sessions={})
    fetched_sessions: list[str] = []

    async def fetch_private(session_id: str) -> list[dict]:
        fetched_sessions.append(session_id)
        return [{
            "message_id": "reply_private_empty_sessions",
            "timestamp": time.time() + 30,
            "message_info": {"user_info": {
                "user_id": "self", "user_nickname": "春野樱",
            }},
            "processed_plain_text": "收到，这是离线回归测试回复。",
            "is_command": 0, "is_notify": 0,
        }]

    collector._fetch = fetch_private  # type: ignore[method-assign]
    collected = await collector.poll()
    expected_private_session = session_id_for_private("user.custom_001")
    with led.read() as conn:
        reply_row = conn.execute(
            "SELECT kind, room_id, segment_id, content FROM message"
            " WHERE message_id='reply_private_empty_sessions'"
        ).fetchone()
        delivery_row = conn.execute(
            "SELECT state, collected_at FROM delivery WHERE delivery_id=?",
            (private_delivery,),
        ).fetchone()
    check("空群聊 session 时 poll 仍回读", fetched_sessions == [expected_private_session], f"{fetched_sessions}")
    check("Bot 私聊回复写入对应时间线", bool(reply_row) and reply_row["kind"] == "reply"
          and reply_row["room_id"] == private_room and reply_row["segment_id"] == private_segment,
          f"{dict(reply_row) if reply_row else None}")
    check("成功收回复后投递标为 collected", bool(delivery_row)
          and delivery_row["state"] == "collected" and bool(delivery_row["collected_at"]),
          f"{dict(delivery_row) if delivery_row else None}")
    check("collector 计数为 1", collected == 1 and collector.collected_count == 1, f"{collected}")

    print("== 6. 群聊投递不依赖预先构造的 session map ==")
    group_room = "room_group_empty_sessions"
    group_id = virtual_group_id(group_room)
    group_segment = "seg_group_empty_sessions"
    group_delivery = "delivery_group_empty_sessions"
    led.create_room(group_room, "离线群聊回读测试", group_id=group_id)
    led.append_segment(group_room, group_segment, kind="normal")
    led.enqueue_delivery(
        delivery_id=group_delivery,
        target_bot_id="ddf73be",
        content="只用于离线群聊回归测试",
        room_id=group_room,
        segment_id=group_segment,
        sender_member_id="custom_001",
        sender_platform="webui",
        sender_account="user.custom_001",
        sender_nickname="测试角色",
        group_id=group_id,
        group_name="离线群聊回读测试",
        seq=2,
    )
    check("群聊测试投递进入 delivered", led.claim_delivery(group_delivery, "ddf73be"))
    group_collector = ReplyCollector(ctx=None, ledger=led, bot_id="ddf73be", sessions={})
    fetched_group_sessions: list[str] = []

    async def fetch_group(session_id: str) -> list[dict]:
        fetched_group_sessions.append(session_id)
        return [{
            "message_id": "reply_group_empty_sessions",
            "timestamp": time.time() + 30,
            "message_info": {"user_info": {
                "user_id": "self", "user_nickname": "春野樱",
            }},
            "processed_plain_text": "收到，这是离线群聊回归测试回复。",
            "is_command": 0, "is_notify": 0,
        }]

    group_collector._fetch = fetch_group  # type: ignore[method-assign]
    group_collected = await group_collector.poll()
    expected_group_session = session_id_for_group(group_id)
    with led.read() as conn:
        group_reply_row = conn.execute(
            "SELECT kind, room_id, segment_id FROM message"
            " WHERE message_id='reply_group_empty_sessions'"
        ).fetchone()
        group_delivery_row = conn.execute(
            "SELECT state, collected_at FROM delivery WHERE delivery_id=?",
            (group_delivery,),
        ).fetchone()
    check("空 session map 时按 group_id 派生群聊 session",
          fetched_group_sessions == [expected_group_session], f"{fetched_group_sessions}")
    check("群聊回复写回正确房间和段", bool(group_reply_row)
          and group_reply_row["kind"] == "reply"
          and group_reply_row["room_id"] == group_room
          and group_reply_row["segment_id"] == group_segment,
          f"{dict(group_reply_row) if group_reply_row else None}")
    check("群聊投递完成采集状态收口", bool(group_delivery_row)
          and group_delivery_row["state"] == "collected"
          and bool(group_delivery_row["collected_at"]),
          f"{dict(group_delivery_row) if group_delivery_row else None}")
    check("群聊 collector 计数为 1",
          group_collected == 1 and group_collector.collected_count == 1, f"{group_collected}")

    led.close()
    print("\n=== 全部通过 ===" if not FAILED else f"\n=== 失败 {len(FAILED)} 项 ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

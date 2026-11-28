# -*- coding: utf-8 -*-
"""聊天室 · 图片 + 语音（2026-11-28）离线单测。

运行：
    python test_chatroom_voice_media.py

钉死：
① 图片（is_picture=1）走 emoji_data_uri 提取，跟表情包同款；
② 语音 base64 / hash 兜底提取；
③ voice_blob 存取 + attach_voice + timeline 带 voice_id；
④ 音频不进 timeline（只带 id，按需 API 取）；
⑤ TTS 同文语音（2026-11-29）：语音消息与同轮文本回复同文，
   被剥引用吃空时音频要挂到同文回复行上，不整条丢、不新开重复气泡。
"""
from __future__ import annotations

import asyncio
import base64
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chatroom.collector import (  # noqa: E402
    ReplyCollector, emoji_data_uri, voice_component_text, voice_data_uri,
)
from chatroom.identity import session_id_for_group, virtual_group_id  # noqa: E402
from chatroom.ledger import ChatroomLedger  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


async def main() -> int:
    print("== 1. 图片提取（跟表情包同款）==")
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 20).decode()
    pic_msg = {"is_picture": 1, "is_emoji": 0,
               "raw_message": [{"type": "image", "binary_data_base64": png_b64}]}
    check("图片提取成 PNG data URI",
          (emoji_data_uri(pic_msg) or "").startswith("data:image/png;"),
          f"{str(emoji_data_uri(pic_msg))[:40]}")
    check("普通文本消息不提取", emoji_data_uri({"raw_message": [{"type": "text", "data": "x"}]}) is None)

    print("== 2. 语音提取 ==")
    mp3_b64 = base64.b64encode(b"ID3" + b"x" * 100).decode()
    voice_msg = {"raw_message": [{"type": "voice", "hash": "h1",
                                  "binary_data_base64": mp3_b64}]}
    check("语音 base64 → audio/mpeg",
          (voice_data_uri(voice_msg) or "").startswith("data:audio/mpeg;"),
          f"{str(voice_data_uri(voice_msg))[:40]}")
    check("没有语音组件 ⇒ None", voice_data_uri({"raw_message": [{"type": "text", "data": "x"}]}) is None)

    print("== 3. 语音 hash 兜底（二进制被清空）==")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vdir = root / "data" / "voices"
        vdir.mkdir(parents=True)
        (vdir / "abc123.mp3").write_bytes(b"ID3" + b"y" * 50)
        msg = {"raw_message": [{"type": "voice", "hash": "abc123", "data": "[语音: 你好]"}]}
        uri = voice_data_uri(msg, root)
        check("按 hash 找到语音文件", bool(uri and uri.startswith("data:audio/mpeg;")), f"{str(uri)[:40]}")
        check("错 hash ⇒ None", voice_data_uri({"raw_message": [{"type": "voice", "hash": "nope"}]}, root) is None)

        # ⚠️ 2026-11-29 真机踩坑回归：调用方把**插件数据目录**当实例根传入。
        #    一号布局：<实例根>/data/plugins/<id>；二号布局：<bot>/plugins/<id>/data。
        #    语音原件在 <实例根>/data/voices/，兜底要能往上找到它。
        bot1_layout = root / "data" / "plugins" / "maiknock.webui_companion"
        bot1_layout.mkdir(parents=True, exist_ok=True)
        uri = voice_data_uri(msg, bot1_layout)
        check("插件数据目录当根（一号布局）仍找到语音",
              bool(uri and uri.startswith("data:audio/mpeg;")), f"{str(uri)[:40]}")
        (root / "plugins" / "maiknock" / "data").mkdir(parents=True, exist_ok=True)
        bot2_layout = root / "plugins" / "maiknock" / "data"
        uri = voice_data_uri(msg, bot2_layout)
        check("插件数据目录当根（二号布局）仍找到语音",
              bool(uri and uri.startswith("data:audio/mpeg;")), f"{str(uri)[:40]}")
        deep = root / "a" / "b" / "c" / "d" / "e"
        deep.mkdir(parents=True, exist_ok=True)
        check("超出上溯层数 ⇒ None（不越界乱翻）",
              voice_data_uri(msg, deep) is None)

        # 真机消息形状（2026-11-29 03:14 实测）：组件只有 data + hash，没有 binary_data_base64
        real_msg = {"raw_message": [{"type": "voice", "data": "语音测试成功。",
                                     "hash": "abc123"}]}
        uri = voice_data_uri(real_msg, root)
        check("只有 hash 没有 base64 的真机消息也能找到音频",
              bool(uri and uri.startswith("data:audio/mpeg;")), f"{str(uri)[:40]}")

        print("== 4. 账本 voice_blob + 按需取 ==")
        db = os.path.join(tmp, "t.db")
        led = ChatroomLedger(db, bot_id="bot1")
        led.open()
        check("save_voice 新增", led.save_voice("voice_m1", uri or ""))
        check("重复 save 不覆盖", not led.save_voice("voice_m1", "data:audio/mpeg;base64,OTHER"))
        check("get_voice 取回原文", led.get_voice("voice_m1") == uri)
        check("不存在的 id ⇒ None", led.get_voice("nope") is None)

        led.append_message({
            "message_id": "m1", "segment_id": "seg", "room_id": "r",
            "speaker_name": "雏田", "kind": "reply",
            "content": "[语音: 你好]", "quote": "", "created_at": "2026-11-28 04:00:00",
        })
        led.attach_voice("m1", "voice_m1")
        with led.read() as conn:
            row = conn.execute("SELECT voice_id FROM message WHERE message_id='m1'").fetchone()
        check("attach_voice 挂上 id", row and row["voice_id"] == "voice_m1")

        # timeline 只带 voice_id，不带音频本体（防撑爆 bootstrap）
        with led.read() as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(message)")}
        check("voice_id 列存在", "voice_id" in cols)
        led.close()

    print("== 5. TTS 同文语音：剥引用吃空后音频挂到同文回复 ==")
    # ⚠️ 剥引用不得把正文剥空：完全相同 = 重复发言，不是引用壳
    t, q = ReplyCollector.strip_quoted_prefix("语音测试成功。", ["语音测试成功。"])
    check("同文不再被剥空（2026-11-29 整轮消失回归）",
          t == "语音测试成功。" and q == "", f"{t!r}/{q!r}")
    relay = "（这期间 春野樱 说：【佐助这话说得……】）"
    t, q = ReplyCollector.strip_quoted_prefix(relay + " 新正文", [relay])
    check("引用壳仍正常剥掉", t == "新正文" and q == relay, f"{t!r}/{q!r}")
    t, q = ReplyCollector.strip_quoted_prefix("我爱你。", ["我爱你"])
    check("过短引用候选不剥（修「。」空壳气泡）",
          t == "我爱你。" and q == "", f"{t!r}/{q!r}")
    check("voice_component_text 取组件文字",
          voice_component_text({"raw_message": [{"type": "voice", "data": " 你好 "}]}) == "你好")
    check("voice_component_text 无语音组件 ⇒ 空串",
          voice_component_text({"raw_message": [{"type": "text", "data": "x"}]}) == "")
    tmp2 = tempfile.mkdtemp(prefix="voice-twin-")
    root2 = Path(tmp2)
    (root2 / "data" / "voices").mkdir(parents=True)
    (root2 / "data" / "voices" / "hash999.wav").write_bytes(b"RIFF" + b"z" * 40)
    led2 = ChatroomLedger(os.path.join(tmp2, "t.db"), bot_id="7465370a")
    led2.open()
    led2.create_room("roomv", "语音测试房", group_id="webui_virtual_group_roomv")
    led2.upsert_member({"member_id": "bot_hinata", "kind": "bot",
                        "display_name": "雏田", "bot_id": "7465370a",
                        "account": "bot.7465370a"})
    led2.add_to_room("roomv", "bot_hinata")
    group_v = virtual_group_id("roomv")
    led2.append_segment("roomv", "seg_v", messages=[{
        "message_id": "line_u", "speaker_name": "鸣人", "kind": "line",
        "content": "请发一条真实语音",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }])
    led2.enqueue_delivery("dv1", "7465370a", "请发一条真实语音", room_id="roomv",
                          segment_id="seg_v", sender_account="user.naruto",
                          sender_nickname="鸣人", group_id=group_v,
                          turn_id="turn_v", wave=0, seq=1)
    check("语音测试单已递出", led2.claim_delivery("dv1", "7465370a"))

    collector = ReplyCollector(ctx=None, ledger=led2, bot_id="7465370a",
                               sessions={}, instance_root=root2)

    async def fetch_twin(session_id: str) -> list[dict]:
        # 复刻 2026-11-29 真机形状：文本回复 + 35ms 后同文语音消息（组件只有 data+hash）
        if session_id != session_id_for_group(group_v):
            return []
        now = time.time() + 2
        return [
            {"message_id": "twin_text", "timestamp": str(now),
             "message_info": {"user_info": {"user_id": "self", "user_nickname": "雏田"}},
             "processed_plain_text": "语音测试成功。",
             "is_command": 0, "is_notify": 0},
            {"message_id": "twin_voice", "timestamp": str(now + 0.05),
             "message_info": {"user_info": {"user_id": "self", "user_nickname": "雏田"}},
             "processed_plain_text": "语音测试成功。",
             "raw_message": [{"type": "voice", "data": "语音测试成功。", "hash": "hash999"}],
             "is_command": 0, "is_notify": 0},
        ]

    collector._fetch = fetch_twin  # type: ignore[method-assign]
    collected = await collector.poll()
    with led2.read() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT message_id, content, voice_id FROM message"
            " WHERE room_id='roomv' AND kind='reply'"
        ).fetchall()]
    check("同文语音不新开重复气泡", len(rows) == 1, str(rows))
    check("语音挂到同文回复行", bool(rows and rows[0]["voice_id"]), str(rows))
    if rows and rows[0]["voice_id"]:
        audio = led2.get_voice(rows[0]["voice_id"]) or ""
        check("音频本体可取回且是 wav", audio.startswith("data:audio/wav;"), audio[:30])
    check("采集数 1（文本行）", collected == 1, str(collected))

    # ⚠️ 会话只有在有待收/超时宽限投递时才被轮询 ⇒ 纯语音场景先补一张新单
    led2.enqueue_delivery("dv2", "7465370a", "请再发一条", room_id="roomv",
                          segment_id="seg_v", sender_account="user.naruto",
                          sender_nickname="鸣人", group_id=group_v,
                          turn_id="turn_v2", wave=0, seq=2)
    check("第二张测试单已递出", led2.claim_delivery("dv2", "7465370a"))

    async def fetch_voice_only(session_id: str) -> list[dict]:
        # 纯语音消息：没有 processed_plain_text，正文在组件 data 里
        if session_id != session_id_for_group(group_v):
            return []
        return [{"message_id": "voice_only", "timestamp": str(time.time() + 3),
                 "message_info": {"user_info": {"user_id": "self", "user_nickname": "雏田"}},
                 "raw_message": [{"type": "voice", "data": "第二条语音。", "hash": "hash999"}],
                 "is_command": 0, "is_notify": 0}]

    collector._fetch = fetch_voice_only  # type: ignore[method-assign]
    await collector.poll()
    with led2.read() as conn:
        row = conn.execute(
            "SELECT content, voice_id FROM message WHERE message_id='voice_only'"
        ).fetchone()
    check("纯语音消息用组件文字成行", bool(row and row["content"] == "第二条语音。"), str(row))
    check("纯语音消息带音频", bool(row and row["voice_id"]), str(row))

    print("== 6. 语音挂靠只认 5 分钟内的同文回复 ==")
    old_ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 600))
    led2.append_message({
        "message_id": "old_same", "segment_id": "seg_v", "room_id": "roomv",
        "speaker_name": "雏田", "kind": "reply",
        "content": "第二条语音。", "quote": "", "created_at": old_ts,
    })
    check("10 分钟前的同文行不挂语音", led2.find_recent_reply_id_for_voice("roomv", "第二条语音。") is None)
    led2.append_message({
        "message_id": "new_same", "segment_id": "seg_v", "room_id": "roomv",
        "speaker_name": "雏田", "kind": "reply",
        "content": "刚说的话。", "quote": "",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    check("5 分钟内的同文行可挂语音",
          led2.find_recent_reply_id_for_voice("roomv", "刚说的话。") == "new_same")
    led2.attach_voice("new_same", "voice_x")
    check("已挂过语音的行不再挂", led2.find_recent_reply_id_for_voice("roomv", "刚说的话。") is None)

    led2.close()

    print("\n=== 全部通过 ===" if not FAILED else f"\n=== 失败 {len(FAILED)} 项 ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

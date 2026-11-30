# -*- coding: utf-8 -*-
"""聊天室 · 媒体双胞胎「复活」回归（2026-12-01）。

运行：
    python test_chatroom_twin_resurrect.py

背景（实测症状）：上一幕的麦麦回复里有图片/语音时，一开下一幕，
这些图片/语音就在原地多出一份（同文同秒成对行、语音各挂一份）。

根因：宿主常把一次图片/语音拆成两条消息（正文相同、message_id 不同）。
采集时认出双胞胎只留一条，但「跳过」没落库；而回读只在有投递时才扫群流，
每次都把几小时内的消息全部重读 —— 开下一幕恢复扫描时，被跳过的分身
已过时间窗（语音 60s/300s、图片 120s）⇒ 被当新消息再写一遍。

钉死：
① 首次采集：语音/图片双胞胎只留一行（原有行为不变）；
② 跳过的分身要落库记进 merged_message（分身 id → 正身 id）；
③ 把正身行的时间倒退到时间窗之外（= 过了很久）、再造一张新投递
   （= 开下一幕恢复扫描），重扫同一批历史消息 ⇒ 分身**不复活**，
   消息行数不变。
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

from chatroom.collector import ReplyCollector  # noqa: E402
from chatroom.identity import session_id_for_group, virtual_group_id  # noqa: E402
from chatroom.ledger import ChatroomLedger  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


BOT_ID = "7465370a"


async def main() -> int:
    tmp = tempfile.mkdtemp(prefix="twin-resurrect-")
    led = ChatroomLedger(os.path.join(tmp, "t.db"), bot_id=BOT_ID)
    led.open()
    led.create_room("roomtw", "双胞胎房", group_id="webui_virtual_group_roomtw")
    led.upsert_member({"member_id": "bot_hinata", "kind": "bot",
                        "display_name": "雏田", "bot_id": BOT_ID,
                        "account": f"bot.{BOT_ID}"})
    led.add_to_room("roomtw", "bot_hinata")
    group_tw = virtual_group_id("roomtw")
    sid_tw = session_id_for_group(group_tw)
    base_ts = time.time() + 10     # 双胞胎的宿主时间戳（两条同秒）
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"img" * 16).decode()
    mp3_b64 = base64.b64encode(b"ID3" + b"snd" * 16).decode()

    def twin_messages() -> list[dict]:
        """同一批历史消息（重扫时原样返回 —— 宿主 get_recent 就是这么干的）。"""
        return [
            # 语音双胞胎：纯文本行 + 同文语音行（组件只有 data+hash，真机形状）
            {"message_id": "vt_text", "timestamp": str(base_ts),
             "message_info": {"user_info": {"user_id": "self", "user_nickname": "雏田"}},
             "processed_plain_text": "语音你好。",
             "is_command": 0, "is_notify": 0},
            {"message_id": "vt_voice", "timestamp": str(base_ts + 0.05),
             "message_info": {"user_info": {"user_id": "self", "user_nickname": "雏田"}},
             "processed_plain_text": "语音你好。",
             "raw_message": [{"type": "voice", "data": "语音你好。",
                              "binary_data_base64": mp3_b64, "hash": "h_vt"}],
             "is_command": 0, "is_notify": 0},
            # 图片双胞胎：工具裸图（正文恰好 [图片]）+ 带描述的同图（MD5 相同）
            {"message_id": "img_bare", "timestamp": str(base_ts + 1),
             "message_info": {"user_info": {"user_id": "self", "user_nickname": "雏田"}},
             "processed_plain_text": "[图片]",
             "is_picture": 1,
             "raw_message": [{"type": "image", "binary_data_base64": png_b64}],
             "is_command": 0, "is_notify": 0},
            {"message_id": "img_desc", "timestamp": str(base_ts + 9),
             "message_info": {"user_info": {"user_id": "self", "user_nickname": "雏田"}},
             "processed_plain_text": "[图片：一张测试图]",
             "is_picture": 1,
             "raw_message": [{"type": "image", "binary_data_base64": png_b64}],
             "is_command": 0, "is_notify": 0},
        ]

    async def fetch_history(session_id: str) -> list[dict]:
        return twin_messages() if session_id == sid_tw else []

    collector = ReplyCollector(ctx=None, ledger=led, bot_id=BOT_ID,
                               sessions={}, instance_root=None)
    collector._fetch = fetch_history  # type: ignore[method-assign]

    def claim(seq: int, content: str) -> None:
        led.enqueue_delivery(f"d_tw{seq}", BOT_ID, content, room_id="roomtw",
                             segment_id=f"seg_tw{seq}",
                             sender_account="user.naruto", sender_nickname="鸣人",
                             group_id=group_tw, turn_id=f"turn_tw{seq}", wave=0, seq=seq)
        assert led.claim_delivery(f"d_tw{seq}", BOT_ID)

    def reply_rows() -> list[dict]:
        with led.read() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT message_id, content, voice_id FROM message"
                " WHERE room_id='roomtw' AND kind='reply' ORDER BY rowid"
            ).fetchall()]

    print("== 1. 首次采集：双胞胎只留一行 ==")
    claim(1, "上一幕的台词")
    collected = await collector.poll()
    rows = reply_rows()
    ids = {r["message_id"] for r in rows}
    check("文本行留下", "vt_text" in ids, str(ids))
    check("语音分身没成行", "vt_voice" not in ids, str(ids))
    check("裸图行留下", "img_bare" in ids, str(ids))
    check("带描述分身没成行", "img_desc" not in ids, str(ids))
    check("总共两行", len(rows) == 2, str(rows))
    text_row = next((r for r in rows if r["message_id"] == "vt_text"), None)
    check("语音挂到文本行", bool(text_row and text_row["voice_id"]), str(text_row))
    bare_row = next((r for r in rows if r["message_id"] == "img_bare"), None)
    check("描述补到裸图行", bool(bare_row and bare_row["content"] == "[图片：一张测试图]"),
          str(bare_row))
    check("分身落库：语音", led.find_merged_message("vt_voice") == "vt_text",
          str(led.find_merged_message("vt_voice")))
    check("分身落库：图片", led.find_merged_message("img_desc") == "img_bare",
          str(led.find_merged_message("img_desc")))

    print("== 2. 开下一幕重扫历史：分身不复活 ==")
    # 把正身行的时间倒退 10 分钟 ⇒ 所有时间窗都关了（= 过了很久才开下一幕）
    with led.write() as conn:
        conn.execute("UPDATE message SET created_at = ?"
                     " WHERE message_id IN ('vt_text','img_bare')",
                     (time.strftime("%Y-%m-%d %H:%M:%S",
                                    time.localtime(time.time() - 600)),))
    claim(2, "下一幕的台词")     # 新投递 ⇒ 回读恢复扫描
    await collector.poll()
    rows2 = reply_rows()
    ids2 = {r["message_id"] for r in rows2}
    check("语音分身仍没成行", "vt_voice" not in ids2, str(ids2))
    check("图片分身仍没成行", "img_desc" not in ids2, str(ids2))
    check("仍然总共两行（不原地复制）", len(rows2) == 2, str(rows2))
    check("文本行还是只有一份语音",
          sum(1 for r in rows2 if r["voice_id"]) == 1, str(rows2))
    check("图片行还是只有一份（同二进制）",
          sum(1 for r in rows2 if r["content"].startswith("[图片：")) == 1, str(rows2))

    led.close()
    print("\n=== 全部通过 ===" if not FAILED else f"\n=== 失败 {len(FAILED)} 项 ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

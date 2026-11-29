# -*- coding: utf-8 -*-
"""聊天室 · 大媒体分片搬运（2026-11-29）离线单测。

运行：
    python test_media_chunk.py

钉死：
① mediaref 纯函数：分片数 / 切片越界语义 / 媒体 ID 词法 / 阈值判定；
② 分片往返：任意大 data URI 切片后 join **逐字节还原**，单片 ≤ 240K 字符；
③ mock 假回复：小媒体照旧内联（emoji_data / voice_data），大媒体改带
   emoji_ref / voice_ref + 分片数（不再塞整串 base64）；触发词
   发图片 / 发语音 / 发表情包 各出各的池子，序号越界钳到最后一张；
④ 账本时间线：小图内联不变，大图改 emoji_ref=msg:<id>（512 KiB JSON 上限）；
⑤ shell_media_chunk：五类媒体 ID（mock-img / mock-voice / mock-emoji /
   msg / voice）取片与原串一致；越界 / 未识 ID / 缺数据报错不炸。
"""
from __future__ import annotations

import asyncio
import os
import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chatroom.mediaref import (  # noqa: E402
    MEDIA_CHUNK_CHARS,
    MEDIA_INLINE_MAX_CHARS,
    is_inline,
    media_chunk,
    media_chunk_count,
    pack_media,
    parse_media_id,
)
from chatroom.ledger import ChatroomLedger  # noqa: E402
from chatroom.mock_data import EMOJI_POOL, IMAGE_POOL, VOICE_POOL  # noqa: E402
from chatroom.service import ChatroomService  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


def big_uri(kind: str, n_chars: int) -> str:
    """造一条超大 data URI（正文用可预测图案，便于比对）。"""
    body = "".join("ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"[i % 32] for i in range(n_chars))
    return f"data:{kind};base64," + body


# ── ① mediaref 纯函数 ──────────────────────────────────────────────
uri_small = "data:image/png;base64,AAAA"
uri_big = big_uri("image/png", 700_000)   # 700K 正文 + 22 前缀 ≈ 700K

check("阈值判定：小串内联", is_inline(uri_small))
check("阈值判定：大串不内联", not is_inline(uri_big))
check("阈值判定：恰等阈值内联", is_inline("x" * MEDIA_INLINE_MAX_CHARS))
check("阈值判定：超 1 字符不内联", not is_inline("x" * (MEDIA_INLINE_MAX_CHARS + 1)))

check("分片数：空串 1 片", media_chunk_count("") == 1)
check("分片数：小串 1 片", media_chunk_count(uri_small) == 1)
check("分片数：700K = 3 片", media_chunk_count(uri_big) == 3,
      str(media_chunk_count(uri_big)))

check("切片：index 0 = 前 240K", media_chunk(uri_big, 0) == uri_big[:MEDIA_CHUNK_CHARS])
check("切片：越界 None", media_chunk(uri_big, 3) is None)
check("切片：负数 None", media_chunk(uri_big, -1) is None)
check("切片：bool None", media_chunk(uri_big, True) is None)
check("切片：非 int None", media_chunk(uri_big, "0") is None)

parts = [media_chunk(uri_big, i) for i in range(media_chunk_count(uri_big))]
check("往返：join 逐字节还原", "".join(parts) == uri_big)
check("往返：单片不超上限", all(len(p) <= MEDIA_CHUNK_CHARS for p in parts))

check("pack_media 前缀", pack_media(uri_big, "mock-img-2", prefix="emoji_")
      == {"emoji_ref": "mock-img-2", "emoji_chunks": 3})
check("pack_media 无前缀", pack_media(uri_big, "v:1")
      == {"ref": "v:1", "chunks": 3})

check("ID 词法 mock-img", parse_media_id("mock-img-3") == ("mock-img", "3"))
check("ID 词法 mock-voice", parse_media_id("mock-voice-1") == ("mock-voice", "1"))
check("ID 词法 mock-emoji", parse_media_id("mock-emoji-2") == ("mock-emoji", "2"))
check("ID 词法 msg", parse_media_id("msg:m123") == ("msg", "m123"))
check("ID 词法 voice", parse_media_id("voice:v1") == ("voice", "v1"))
check("ID 词法 0 号拒绝", parse_media_id("mock-img-0") is None)
check("ID 词法 非数字拒绝", parse_media_id("mock-img-x") is None)
check("ID 词法 空参拒绝", parse_media_id("msg:") is None)
check("ID 词法 未知拒绝", parse_media_id("blob:1") is None)
check("ID 词法 空串拒绝", parse_media_id("") is None)
check("ID 词法 None 拒绝", parse_media_id(None) is None)

# ── ③ mock 假回复：小内联 / 大引用 ─────────────────────────────────
# ⚠️ 池子换成受控夹具（用户 mock_media/ 里放什么图都不影响本测试）
from chatroom.mock_data import MEMBER_POOL  # noqa: E402

svc = ChatroomService()
member = dict(MEMBER_POOL[2])

fake_big_img = big_uri("image/png", 400_000)
fake_big_voice = big_uri("audio/wav", 350_000)
fake_big_emoji = big_uri("image/gif", 320_000)
uri_small_voice = "data:audio/wav;base64,BBBB"
orig_images = list(IMAGE_POOL)
orig_voices = list(VOICE_POOL)
orig_emojis = list(EMOJI_POOL)
IMAGE_POOL[:] = [uri_small, fake_big_img]
VOICE_POOL[:] = [uri_small_voice, fake_big_voice]
EMOJI_POOL[:] = [uri_small, fake_big_emoji]
try:
    # 小媒体 ⇒ 照旧内联（emoji_kind 打标：image=图片 / emoji=表情包，2026-11-29）
    out = svc._compose_reply(member, "发图片", random.Random(0), "发图片")
    check("mock 小图内联", out == [
        {"kind": "reply", "content": "（发来一张图片）",
         "emoji_kind": "image", "emoji_data": uri_small}],
        str(out))
    out = svc._compose_reply(member, "发语音", random.Random(0), "发语音")
    check("mock 小语音内联", out == [
        {"kind": "reply", "content": "（发来一条语音）", "voice_data": uri_small_voice}],
        str(out))

    # 大媒体 ⇒ 只带引用 + 分片数（不塞整串）
    out = svc._compose_reply(member, "发图片2", random.Random(0), "发图片2")
    line = out[0]
    check("mock 大图改引用", "emoji_data" not in line
          and line.get("emoji_ref") == "mock-img-2"
          and line.get("emoji_kind") == "image"
          and line.get("emoji_chunks") == media_chunk_count(fake_big_img),
          str({k: (v[:20] if isinstance(v, str) else v) for k, v in line.items()}))
    out = svc._compose_reply(member, "发语音2", random.Random(0), "发语音2")
    line = out[0]
    check("mock 大语音改引用", "voice_data" not in line
          and line.get("voice_ref") == "mock-voice-2"
          and line.get("voice_chunks") == media_chunk_count(fake_big_voice),
          str({k: (v[:20] if isinstance(v, str) else v) for k, v in line.items()}))

    # 表情包触发（2026-11-29）：真实表情包池，kind reply + emoji_data（同真数据）
    out = svc._compose_reply(member, "发表情包", random.Random(0), "发表情包")
    check("mock 小表情包内联", out == [
        {"kind": "reply", "content": "（发来一个表情包）",
         "emoji_kind": "emoji", "emoji_data": uri_small}],
        str(out))
    out = svc._compose_reply(member, "发表情包2", random.Random(0), "发表情包2")
    line = out[0]
    check("mock 大表情包改引用", "emoji_data" not in line
          and line.get("emoji_ref") == "mock-emoji-2"
          and line.get("emoji_kind") == "emoji"
          and line.get("emoji_chunks") == media_chunk_count(fake_big_emoji),
          str({k: (v[:20] if isinstance(v, str) else v) for k, v in line.items()}))
    out = svc._compose_reply(member, "发表情包99", random.Random(0), "发表情包99")
    check("mock 表情包越界钳到最后一张", out[0].get("emoji_ref") == "mock-emoji-2",
          str(out)[:80])
    out = svc._compose_reply(member, "发图片 发表情包", random.Random(0), "发图片 发表情包")
    check("图+表情包同句各出各的", len(out) == 2
          and out[0].get("content") == "（发来一张图片）"
          and out[1].get("content") == "（发来一个表情包）", str(out)[:120])

    # ── ④ 账本时间线：小图内联 / 大图引用 ─────────────────────────────
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "t.db")
        led = ChatroomLedger(db, bot_id="bot1")
        led.open()
        try:
            led.append_segment("r1", "s1")       # 先建段（时间线按段组织）
            led.append_message({
                "message_id": "m_small", "segment_id": "s1", "room_id": "r1",
                "speaker_member_id": "bot_a", "speaker_name": "A", "kind": "reply",
                "content": "小图", "emoji_data": uri_small,
                "created_at": "2026-11-29 12:00:00",
            })
            led.append_message({
                "message_id": "m_big", "segment_id": "s1", "room_id": "r1",
                "speaker_member_id": "bot_a", "speaker_name": "A", "kind": "reply",
                "content": "大图", "emoji_data": uri_big,
                "created_at": "2026-11-29 12:01:00",
            })
            timeline = led.list_timeline("r1")
            msgs = timeline[0]["messages"] if timeline else []
            m_small = next(m for m in msgs if m["message_id"] == "m_small")
            m_big = next(m for m in msgs if m["message_id"] == "m_big")

            check("时间线小图内联不变", m_small.get("emoji_data") == uri_small
                  and "emoji_ref" not in m_small, str(m_small.get("emoji_data"))[:30])
            check("时间线大图改引用", m_big.get("emoji_data") == ""
                  and m_big.get("emoji_ref") == "msg:m_big"
                  and m_big.get("emoji_chunks") == media_chunk_count(uri_big),
                  str({k: m_big.get(k) for k in ("emoji_data", "emoji_ref", "emoji_chunks")}))

            # ── ⑤ shell_media_chunk 四类媒体 ID ─────────────────────
            # （受控池子：#1 小图、#2 大图；语音 #1 小、#2 大）
            svc2 = ChatroomService()
            svc2._ledger = lambda: led      # 钉死到账本（不动插件宿主）
            run = asyncio.run

            res = run(svc2.shell_media_chunk("mock-img-1", 0))
            check("取片 mock-img-1（小，1 片）", res.get("ok") and res["data"] == uri_small,
                  str(res)[:60])

            got = []
            n = media_chunk_count(fake_big_img)
            for i in range(n):
                r = run(svc2.shell_media_chunk("mock-img-2", i))
                check(f"取片 mock-img-2 #{i}", r.get("ok"), str(r)[:60])
                got.append(r.get("data") or "")
            check("mock-img-2 拼回还原", "".join(got) == fake_big_img)

            res = run(svc2.shell_media_chunk("mock-voice-1", 0))
            check("取片 mock-voice-1", res.get("ok") and res["data"] == uri_small_voice)

            res = run(svc2.shell_media_chunk("mock-emoji-1", 0))
            check("取片 mock-emoji-1（小，1 片）", res.get("ok") and res["data"] == uri_small,
                  str(res)[:60])
            got = []
            n = media_chunk_count(fake_big_emoji)
            for i in range(n):
                r = run(svc2.shell_media_chunk("mock-emoji-2", i))
                check(f"取片 mock-emoji-2 #{i}", r.get("ok"), str(r)[:60])
                got.append(r.get("data") or "")
            check("mock-emoji-2 拼回还原", "".join(got) == fake_big_emoji)

            res = run(svc2.shell_media_chunk("msg:m_big", 0))
            check("取片 msg:m_big #0", res.get("ok")
                  and res["data"] == uri_big[:MEDIA_CHUNK_CHARS], str(res)[:60])
            got = [res["data"]]
            for i in range(1, media_chunk_count(uri_big)):
                got.append(run(svc2.shell_media_chunk("msg:m_big", i))["data"])
            check("msg:m_big 拼回还原", "".join(got) == uri_big)

            led.save_voice("v_big", uri_big)
            res = run(svc2.shell_media_chunk("voice:v_big", 1))
            check("取片 voice:v_big #1", res.get("ok")
                  and res["data"] == uri_big[MEDIA_CHUNK_CHARS:2 * MEDIA_CHUNK_CHARS])

            # 错误路径：不炸、报错
            res = run(svc2.shell_media_chunk("mock-img-99", 0))
            check("越界 id 报错不炸", not res.get("ok"), str(res)[:60])
            res = run(svc2.shell_media_chunk("mock-img-1", 5))
            check("越界 index 报错不炸", not res.get("ok"), str(res)[:60])
            res = run(svc2.shell_media_chunk("msg:不存在", 0))
            check("缺数据报错不炸", not res.get("ok"), str(res)[:60])
            res = run(svc2.shell_media_chunk("垃圾id", 0))
            check("未知 id 报错不炸", not res.get("ok"), str(res)[:60])
            res = run(svc2.shell_media_chunk("msg:m_big", True))
            check("bool index 报错不炸", not res.get("ok"), str(res)[:60])
        finally:
            led.close()                     # 放开 sqlite 文件，别堵临时目录清理
finally:
    IMAGE_POOL[:] = orig_images
    VOICE_POOL[:] = orig_voices
    EMOJI_POOL[:] = orig_emojis

print()
if FAILED:
    print(f"==== {len(FAILED)} FAIL ====")
    sys.exit(1)
print("==== ALL PASS ====")

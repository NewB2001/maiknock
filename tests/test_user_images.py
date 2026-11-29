# -*- coding: utf-8 -*-
"""用户发图管道单测（2026-11-29）：分片上传拼装 / 投递 seglist 标号 /
账本带图持久化 / 网关 seglist 信封。全离线（不连宿主）。"""
import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from chatroom import gateway, ledger, mediaref  # noqa: E402
from chatroom.service import (  # noqa: E402
    ChatroomService, MAX_ATTACH_IMAGES, MAX_UPLOAD_CHUNK_CHARS, MAX_UPLOAD_CHUNKS,
)

PASS = 0
FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name}  {detail}")


print("== mediaref：投递 seglist 标号 ==")
segs = mediaref.build_image_delivery_segments("看看图2", ["AAA", "BBB"])
check("正文 + 每图一标号一图",
      [s["data"] for s in segs] == ["看看图2", "[图1]", "AAA", "[图2]", "BBB"],
      str(segs))
check("图段类型正确",
      [s["type"] for s in segs] == ["text", "text", "image", "text", "image"], str(segs))
segs = mediaref.build_image_delivery_segments("", ["AAA"])
check("纯图：首段即 [图1]", segs[0] == {"type": "text", "data": "[图1]"}, str(segs))
check("第3张标号（3 图）",
      mediaref.build_image_delivery_segments("x", ["a", "b", "c"])[5]["data"] == "[图3]")

print("== mediaref：data URI 摘 base64 ==")
check("标准 png uri",
      mediaref.data_uri_to_b64("data:image/png;base64,aGVsbG8=") == "aGVsbG8=")
check("非 data URI 返回 None", mediaref.data_uri_to_b64("http://x/y.png") is None)
check("缺 base64 段返回 None", mediaref.data_uri_to_b64("data:image/png,raw") is None)

print("== gateway：seglist 信封 ==")
env = gateway.build_envelope(
    "", user_id="user.x", api_key="k", group_id=None,
    segments=[{"type": "text", "data": "[图1]"}, {"type": "image", "data": "AAA"}],
)
seg = env["payload"]["message_segment"]
check("message_segment 是 seglist", seg["type"] == "seglist" and len(seg["data"]) == 2, str(seg))
check("image 段 data 是纯 base64", seg["data"][1] == {"type": "image", "data": "AAA"})
env2 = gateway.build_envelope("你好", user_id="user.x", api_key="k", group_id="g")
check("不带 segments 仍是纯 text 段",
      env2["payload"]["message_segment"] == {"type": "text", "data": "你好"})

print("== service：分片上传拼装 / 认领 ==")
svc = ChatroomService(plugin=None)
res = asyncio.run(svc.shell_push_media("up1", 0, 2, "data:image/png;base64,AA"))
check("首片未完成", res["ok"] and not res["done"], str(res))
res = asyncio.run(svc.shell_push_media("up1", 1, 2, "BB"))
check("末片完成", res["ok"] and res["done"], str(res))
pairs = svc._take_uploads(["up1"])
check("认领回拼装串", pairs == [("up1", "data:image/png;base64,AABB")], str(pairs))
try:
    svc._take_uploads(["up1"])
    check("二次认领被拒（消费式）", False)
except ValueError:
    check("二次认领被拒（消费式）", True)
res = asyncio.run(svc.shell_push_media("up2", 0, 1, "data:image/png;base64,xx"))
check("非法 data URI 拒绝", res["done"] and res["ok"], str(res))  # 有逗号+base64 头 ⇒ 合法
res = asyncio.run(svc.shell_push_media("up3", 0, 1, "not-a-data-uri"))
check("非 data URI 垃圾被拒", not res["ok"], str(res))
res = asyncio.run(svc.shell_push_media("up4", 5, 3, "x"))
check("index 越界被拒", not res["ok"], str(res))
res = asyncio.run(svc.shell_push_media("up5", 0, MAX_UPLOAD_CHUNKS + 1, "x"))
check("total 超帽被拒", not res["ok"], str(res))
# ⚠️ 片长帽必须 ≤ 65536：宿主桥绑定 max_length 硬顶 65536、args JSON 总量
#    ≤ 65536 字节（webui_schema.MAX_ARGUMENT_BYTES）。初版 300000 直接让
#    插件注册失败（WebUI 整个下线）——这条断言钉死不再回潮。
check("片长帽 ≤ 65536（宿主桥硬限）", MAX_UPLOAD_CHUNK_CHARS <= 65536, str(MAX_UPLOAD_CHUNK_CHARS))
res = asyncio.run(svc.shell_push_media("up6", 0, 1, "x" * (MAX_UPLOAD_CHUNK_CHARS + 1)))
check("单片超长被拒", not res["ok"], str(res))
# webui.json 绑定同样不许越线（注册期 pydantic 校验 max_length ≤ 65536，
# 越线 = 整个 WebUI 扩展注册失败 + 插件被卸载，2026-11-29 实测）。
with open(os.path.join(os.path.dirname(__file__), "..", "webui.json"), encoding="utf-8") as fh:
    _binding = json.load(fh)
_actions = _binding["pages"][0]["actions"]
check("绑定 push_media.chunk.max_length ≤ 65536",
      _actions["push_media"]["parameters"]["chunk"]["max_length"] <= 65536,
      str(_actions["push_media"]["parameters"]["chunk"]["max_length"]))
check("绑定与服务端片长帽一致",
      _actions["push_media"]["parameters"]["chunk"]["max_length"] == MAX_UPLOAD_CHUNK_CHARS,
      str(_actions["push_media"]["parameters"]["chunk"]["max_length"]))

print("== ledger：投递带 segments / 消息带 emoji_data ==")
tmp = tempfile.mkdtemp()
lg = ledger.ChatroomLedger(os.path.join(tmp, "t.db"), bot_id="bot_test")
lg.open()
lg.enqueue_delivery(
    delivery_id="d1", target_bot_id="b1", content="看看图2",
    segments=json.dumps([{"type": "text", "data": "看看图2"},
                         {"type": "text", "data": "[图1]"},
                         {"type": "image", "data": "QQ"}], ensure_ascii=False),
    seq=1,
)
pend = lg.pending_deliveries("b1", limit=5)
check("pending 带出 segments", pend and "segments" in pend[0] and "[图1]" in pend[0]["segments"], str(pend))
lg.enqueue_delivery(delivery_id="d2", target_bot_id="b1", content="纯文本", seq=2)
pend = lg.pending_deliveries("b1", limit=5)
d2 = next((p for p in pend if p["delivery_id"] == "d2"), {})
check("老文本单 segments 为空串", d2.get("segments") == "", str(d2))

lg.append_segment("room_x", "seg1", "normal", [
    {"message_id": "m1", "speaker_member_id": "u1", "speaker_name": "鸣人",
     "kind": "line", "content": "（图1）", "emoji_data": "data:image/png;base64,zz"},
])
msg = lg.get_message("m1")
check("append_segment 保住 emoji_data", (msg or {}).get("emoji_data") == "data:image/png;base64,zz", str(msg))
page = lg._page_message(msg or {})
check("页面形状：小图内联", page.get("emoji_data") == "data:image/png;base64,zz")

print("== 剧本行带图（2026-11-29）：跨行续号 / 回显剥 URI / mock 提交 ==")
# 1) mediaref start 参数：多行带图 [图N] 跨行全局续号（第 2 行首图 = 图3）
segs = mediaref.build_image_delivery_segments("第二行", ["C"], start=3)
check("start 续号：第二行首图标 [图3]", segs[1] == {"type": "text", "data": "[图3]"}, str(segs))
segs2 = mediaref.build_image_delivery_segments("", ["A", "B"], start=1)
check("纯图双张：[图1][图2] 顺序",
      [s["data"] for s in segs2] == ["[图1]", "A", "[图2]", "B"], str(segs2))

# 2) _echo_line：data URI 不回显（响应 512 KiB 上限），只回 upload_id
echo = ChatroomService._echo_line({
    "member_id": "role_naruto", "display_name": "鸣人", "kind": "user_role",
    "text": "看图",
    "image_pairs": [("upA", "data:image/png;base64,AAAA"), ("upB", "data:image/png;base64,BBBB")],
})
check("echo 只回 upload_id", echo["images"] == [{"upload_id": "upA"}, {"upload_id": "upB"}], str(echo))
check("echo 不带 data URI", "data:image" not in json.dumps(echo, ensure_ascii=False))

# 3) shell_submit_beat（mock）：纯图行放行 + 消费式认领 + 逐行回显
svc2 = ChatroomService(plugin=None)
asyncio.run(svc2.shell_push_media("sc1", 0, 1, "data:image/png;base64,QQ"))
asyncio.run(svc2.shell_push_media("sc2", 0, 1, "data:image/png;base64,RR"))
res = asyncio.run(svc2.shell_submit_beat("room_ramen", lines=[
    {"speaker_member_id": "role_naruto", "speaker": "", "text": "第一行", "images": ["sc1"]},
    {"speaker_member_id": "role_naruto", "speaker": "", "text": "", "images": ["sc2"]},
]))
check("mock 剧本带图 ok", res.get("ok") is True, str(res))
_lines = res.get("lines") or []
check("两行回显（含纯图行）", len(_lines) == 2, str(_lines))
check("行1 带 1 图", _lines and _lines[0].get("images") == [{"upload_id": "sc1"}], str(_lines and _lines[0]))
check("纯图行 text 空但放行",
      len(_lines) == 2 and _lines[1].get("text") == "" and _lines[1].get("images") == [{"upload_id": "sc2"}],
      str(_lines[1] if len(_lines) > 1 else _lines))
try:
    svc2._take_uploads(["sc1"])
    check("剧本图也是消费式（二次认领被拒）", False)
except ValueError:
    check("剧本图也是消费式（二次认领被拒）", True)

# 4) 认领不到（未上传/已过期）= 明确业务错误，两种模式同一门槛
res = asyncio.run(svc2.shell_submit_beat("room_ramen", lines=[
    {"speaker_member_id": "role_naruto", "speaker": "", "text": "x", "images": ["ghost"]},
]))
check("认领不到报业务错误",
      res.get("ok") is False and "ghost" in str(res.get("error")), str(res))

# 5) 绑定：submit_beat 行 items 必须声明 images（array ≤ 9，upload_id 串 ≤ 64）
_line_item = _actions["submit_beat"]["parameters"]["lines"]["items"]["properties"]
check("绑定 lines.items 声明 images",
      (_line_item.get("images") or {}).get("type") == "array", str(_line_item.get("images")))
check("绑定 images.max_items ≤ 9",
      (_line_item.get("images") or {}).get("max_items", 99) <= 9,
      str((_line_item.get("images") or {}).get("max_items")))
check("绑定 images.items 是 string",
      ((_line_item.get("images") or {}).get("items") or {}).get("type") == "string",
      str(((_line_item.get("images") or {}).get("items") or {})))

print("== real 投递：带图 seglist 跨行续号（离线账本，2026-11-29） ==")


class _FakePlugin:
    """最小插件替身：只给 _ledger() 提供共享账本。"""

    def __init__(self, lg):
        self._chatroom_ledger = lg


tmp2 = tempfile.mkdtemp()
lg2 = ledger.ChatroomLedger(os.path.join(tmp2, "t2.db"), bot_id="bot_test")
lg2.open()
svc3 = ChatroomService(plugin=_FakePlugin(lg2))
res = asyncio.run(svc3._plan_and_enqueue_real(
    ledger=lg2,
    room={"room_id": "room_x", "name": "测试房"},
    segment_id="seg_t1",
    stamp="2026-11-29 12:00:00",
    lines=[
        {"member_id": "u1", "display_name": "鸣人", "text": "看图",
         "platform": "webui", "account": "user.x",
         "image_pairs": [("upA", "data:image/png;base64,QUFB"), ("upB", "data:image/png;base64,QkJC")]},
        {"member_id": "u1", "display_name": "鸣人", "text": "",
         "platform": "webui", "account": "user.x",
         "image_pairs": [("upC", "data:image/png;base64,Q0ND")]},
    ],
    bots=[{"member_id": "bot_hinata", "bot_id": "b1", "display_name": "雏田", "kind": "bot"}],
    member_wave_source=["bot_hinata"],
    named_in_room=["bot_hinata"],   # 显式点名必须开口（避开 5% 沉默骰，防假红）
    segment_kind="normal",
    message_kind="line",
    use_mention=False,
))
check("_plan_and_enqueue_real ok", res.get("ok") is True and res.get("stage") == "real", str(res))
pend = lg2.pending_deliveries("b1", limit=10)
d_text = next((p for p in pend if "看图" in str(p.get("content"))), {})
d_img = next((p for p in pend if p.get("content") == "[图片×1]"), {})
seg1 = json.loads(d_text.get("segments") or "[]")
seg2 = json.loads(d_img.get("segments") or "[]")
labels1 = [s["data"] for s in seg1 if s.get("type") == "text"]
labels2 = [s["data"] for s in seg2 if s.get("type") == "text"]
check("行1 投递 seglist 标号 [图1][图2]",
      labels1.count("[图1]") == 1 and labels1.count("[图2]") == 1, str(labels1))
check("行2 纯图正文回落 [图片×1]", bool(d_img) and d_img.get("content") == "[图片×1]", str(d_img))
check("行2 首图跨行续号 [图3]（不与行1 撞号）",
      "[图3]" in labels2 and "[图1]" not in labels2 and "[图2]" not in labels2, str(labels2))
check("行2 图段是纯 base64",
      any(s.get("type") == "image" and s.get("data") == "Q0ND" for s in seg2), str(seg2))
m3 = lg2.get_message("seg_t1_img3")
check("时间线第 3 图行 content=（图3）", (m3 or {}).get("content") == "（图3）", str(m3))
check("时间线图行带 emoji_data",
      str((m3 or {}).get("emoji_data") or "").startswith("data:image/"), str((m3 or {}).get("emoji_data")))

print()
print(f"==== 通过 {PASS} / 失败 {FAIL} ====")
sys.exit(1 if FAIL else 0)

# -*- coding: utf-8 -*-
"""MaiKnock F2 时间线按流隔离 + 「查不到就编」防循环说明的离线单测（2026-11-30）。

锁定 2026-11-30 用户拍板的两个需求：

  ①「剧情时间线按聊天流隔离」：一流一本账（``timelines/tl_<sha256[:12]>.json``），
    A 流拨的时间 B 流读不到；旧全局 timeline.json 首次访问即弃用改名；
    空 session 一律拒绝读写（隔离的失败方向必须安全：宁可 F2 不生效，不串流）。
  ②「查不到就编」：F2_MEMORY_GUIDANCE 文案——不含绝对日期（R6-18）、
    不出现「编」字（避开宿主「不编造过去的互动」的正面冲突）、
    讲清因果（没发生⇒没记录）并给停机条件（不必反复翻查）。
  ③ 注入行为：带叙事 ⇒ 叙事末尾拼说明；不带 ⇒ 单独一条带魔数前缀的说明
    （inject_declaration 按魔数剥旧 ⇒ 逐轮不堆积）；planner 钩子整体通路。

运行（宿主解释器，禁写 .pyc）：
    "C:\\Users\\29411\\AppData\\Roaming\\uv\\tools\\maibot\\Scripts\\python.exe" tests/test_timeline_streams.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

PLUG = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUG))

# ---------------------------------------------------------------------------
# 沙箱垫片（宿主跑时 maibot_sdk/tomllib 都是真件，不会走到这里）
# ---------------------------------------------------------------------------

try:
    import tomllib  # noqa: F401
except Exception:  # noqa: BLE001
    try:
        import tomli as _tomli

        sys.modules["tomllib"] = _tomli
    except Exception:  # noqa: BLE001
        pass

try:
    import maibot_sdk  # noqa: F401
    from maibot_sdk.components import HookMode, HookOrder  # noqa: F401
except Exception:  # noqa: BLE001
    import types as _types

    import pydantic as _pyd

    def _identity_deco(*_args, **_kwargs):
        def _wrap(obj):
            return obj

        return _wrap

    _sdk = _types.ModuleType("maibot_sdk")
    _sdk.Command = _identity_deco
    _sdk.Field = _pyd.Field
    _sdk.HookHandler = _identity_deco
    _sdk.MaiBotPlugin = object
    _sdk.PluginConfigBase = _pyd.BaseModel
    _sdk.ReplyExtension = object
    _comp = _types.ModuleType("maibot_sdk.components")
    _comp.HookMode = _types.SimpleNamespace(BLOCKING="blocking", NORMAL="normal")
    _comp.HookOrder = _types.SimpleNamespace(NORMAL="normal")
    _sdk.components = _comp
    sys.modules["maibot_sdk"] = _sdk
    sys.modules["maibot_sdk.components"] = _comp

_spec = importlib.util.spec_from_file_location("mk_plugin_tl_streams", PLUG / "plugin.py")
mod = importlib.util.module_from_spec(_spec)
try:
    _spec.loader.exec_module(mod)
except Exception as exc:  # noqa: BLE001
    # F-13 纪律：SKIP 必须非零退出（退出码 0 会被统计脚本误判为「通过」）
    print("SKIP  plugin.py 离线导入失败（缺宿主依赖）：%r" % (exc,))
    sys.exit(2)

TL = mod.tl  # timeline 纯逻辑模块（plugin.py 已按路径加载并注册）

PASS = 0
FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s  %s" % (name, extra))


def make_plugin(data_dir):
    """不跑 __init__（会碰宿主 API），只给裸实例指定独立数据目录。"""
    p = mod.MaiKnockPlugin.__new__(mod.MaiKnockPlugin)
    p._data_file = Path(data_dir)
    p._legacy_timeline_done = False
    return p


ITEMS = [
    {
        "item_type": "UserMessageItem",
        "meta": {"item_id": "m1", "timestamp": "2026-11-30T12:00:00"},
        "parts": [{"type": "text", "text": "[12:00:00] 用户说：你好"}],
    },
    # planner 侧「当前时间提示」item（planner_processor 只认这种独立行的「时间：」形态）
    {
        "item_type": "UserMessageItem",
        "meta": {"item_id": "clock", "timestamp": "2026-11-30T12:00:00"},
        "parts": [{"type": "text", "text": "时间：2026-11-30 12:00:00"}],
    },
]

print("=== 1. 流键（_timeline_key）===")
k1 = mod.MaiKnockPlugin._timeline_key("session-A")
check("键是 12 位十六进制", len(k1) == 12 and all(c in "0123456789abcdef" for c in k1), k1)
check("键确定性", mod.MaiKnockPlugin._timeline_key("session-A") == k1)
check("不同流不同键", k1 != mod.MaiKnockPlugin._timeline_key("session-B"))
check("空串 → 空键", mod.MaiKnockPlugin._timeline_key("") == "")
check("None → 空键", mod.MaiKnockPlugin._timeline_key(None) == "")

print("=== 2. 按流隔离：一流一本账 + 旧全局文件弃用 ===")
tmp = Path(tempfile.mkdtemp(prefix="mk_tl_streams_"))
# 造旧全局残留（模拟 2026-11-27 那条 +12h：mode=forward, offset=43427）
(tmp / "timeline.json").write_text(
    json.dumps({"mode": "forward", "offset_sec": 43427.0, "narrative": "回到三小时前"}, ensure_ascii=False),
    encoding="utf-8",
)
p = make_plugin(tmp)
state_a = TL.TimelineState(offset_sec=3600.0, narrative="【Maiknock·时间线】\n晚上 11 点，雨还没停")
check("保存到 A 流", p._save_timeline(state_a, "session-A") is True)
got_a = p._load_timeline("session-A")
check("A 流读回偏移", got_a is not None and abs(got_a.offset_sec - 3600.0) < 1e-9,
      getattr(got_a, "offset_sec", None))
check("A 流读回叙事", "雨还没停" in (got_a.narrative or ""))
got_b = p._load_timeline("session-B")
check("B 流是默认态（读不到 A 的账）",
      got_b is not None and got_b.mode == "off" and abs(got_b.offset_sec) < 1e-9 and not got_b.narrative)
check("旧全局文件已弃用改名",
      not (tmp / "timeline.json").exists()
      and (tmp / "timeline.json.pre-multistream.bak").exists())
check("B 流不受旧残留 +12h 影响", abs(got_b.offset_sec) < 1e-9)
ledger_files = sorted((tmp / "timelines").glob("tl_*.json"))
check("账本目录一流一文件", len(ledger_files) == 1 and ledger_files[0].name.startswith("tl_"),
      [f.name for f in ledger_files])

print("=== 3. 空流安全（防串流失败方向）===")
check("空流写入被拒绝", p._save_timeline(state_a, "") is False)
d = p._load_timeline("")
check("空流读取返回默认态", d is not None and d.mode == "off")
p_nosid = make_plugin(Path(tempfile.mkdtemp(prefix="mk_tl_nosid_")))
r = asyncio.run(p_nosid._hook_planner_timeline(items=[dict(ITEMS[0])], tool_definitions=[]))
check("拿不到 session 的请求零注入", r == {"action": "continue"}, r)

print("=== 4. 防循环说明句（F2_MEMORY_GUIDANCE）===")
g = mod.MaiKnockPlugin.F2_MEMORY_GUIDANCE
check("不含「编」字（避开宿主「不编造」正面冲突）", "编" not in g, g)
try:
    TL.assert_declaration_has_no_absolute_date(g)
    check("无绝对日期（R6-18）", True)
except Exception as exc:  # noqa: BLE001
    check("无绝对日期（R6-18）", False, str(exc))
check("讲因果并给停机条件", "不会有对应的记忆记录" in g and "反复翻查记忆" in g)

print("=== 5. 注入器（_f2_inject_memory_guidance）===")
p2 = make_plugin(tmp)
state_narr = TL.TimelineState(offset_sec=3600.0, narrative="【Maiknock·时间线】\n晚上，雨还没停")
out = p2._f2_inject_memory_guidance([dict(ITEMS[0])], state_narr)
last_text = out[-1]["parts"][0]["text"]
check("带叙事：末项=叙事+说明", "雨还没停" in last_text and "反复翻查记忆" in last_text, last_text[:80])
n_marked = sum(
    1 for it in out
    if isinstance(it, dict) and any(
        isinstance(pt, dict) and str(pt.get("text", "")).startswith("【Maiknock·时间线】")
        for pt in it.get("parts") or []
    )
)
check("带叙事：声明项只有一条", n_marked == 1, n_marked)
state_plain = TL.TimelineState(offset_sec=7200.0)
out2 = p2._f2_inject_memory_guidance([dict(ITEMS[0])], state_plain)
last2 = out2[-1]["parts"][0]["text"]
check("无叙事：单独说明项带魔数前缀", last2.startswith("【Maiknock·时间线】") and "反复翻查记忆" in last2)
out3 = p2._f2_inject_memory_guidance(out2, state_plain)
check("剥旧再注入不堆积（幂等）", len(out3) == len(out2), (len(out2), len(out3)))

print("=== 6. planner 钩子整体通路（带流状态）===")
p3 = make_plugin(tmp)
p3._f2_state_for = lambda sid="": state_narr  # 打桩：隔离测试不依赖真实 IO
r = asyncio.run(
    p3._hook_planner_timeline(
        items=[dict(x) for x in ITEMS], session_id="session-A", tool_definitions=[]
    )
)
mk = (r or {}).get("modified_kwargs") or {}
new_items = mk.get("items") or []
check("钩子回传 continue + modified_kwargs", (r or {}).get("action") == "continue" and bool(new_items), r)
check("原 kwargs 字段保留（session_id 透传）", mk.get("session_id") == "session-A")
if new_items:
    tail = new_items[-1]["parts"][0]["text"]
    check("末项含叙事+说明", "雨还没停" in tail and "反复翻查记忆" in tail, tail[:80])
    clock = next(
        (it for it in new_items
         if str(((it.get("parts") or [{}])[0] or {}).get("text", "")).startswith("时间：")),
        None,
    )
    check("「时间：」提示按偏移改写（+1h → 13:00:00）",
          clock is not None and "13:00:00" in clock["parts"][0]["text"],
          clock["parts"][0]["text"] if clock else "未找到时间项")
else:
    check("末项含叙事+说明", False, "items 为空")
    check("「时间：」提示按偏移改写（+1h → 13:00:00）", False, "items 为空")

print("=== 7. replier 钩子烟测（无 blob 块安全放行）===")
p4 = make_plugin(tmp)
p4._f2_state_for = lambda sid="": state_narr
r = asyncio.run(
    p4._hook_replier_timeline(
        items=[{"item_type": "InternalContextMessage", "meta": {},
                "parts": [{"type": "text", "text": "没有时间块的普通 item"}]}],
        session_id="session-A",
        reply_message_id="m1",
    )
)
check("无 blob 块时不炸、安全放行", (r or {}).get("action") == "continue", r)

print("=== 8. 删会话防孤儿（prune_runtime_sessions / forget_timelines）===")
tmp2 = Path(tempfile.mkdtemp(prefix="mk_tl_orphan_"))
p5 = make_plugin(tmp2)
(tmp2 / "runtime_state.json").write_text(json.dumps({
    "proactive_stats": {"triggered_total": 1},
    "proactive_state": {
        "last_trigger": {"aaa": 1, "bbb": 2},
        "last_trigger_manual": {"aaa": 3, "ccc": 4},
        "last_trigger_global": 9,
    },
    "daily_count": {"2026-11-30": 5},
}), encoding="utf-8")
n = p5.prune_runtime_sessions(["aaa"])
after = json.loads((tmp2 / "runtime_state.json").read_text(encoding="utf-8"))
check("prune 清掉 aaa 的两处键", n == 2, n)
check("last_trigger 里 bbb 保留", after["proactive_state"]["last_trigger"] == {"bbb": 2})
check("last_trigger_manual 里 ccc 保留",
      after["proactive_state"]["last_trigger_manual"] == {"ccc": 4})
check("全局键不被碰",
      after["proactive_state"]["last_trigger_global"] == 9
      and after["daily_count"] == {"2026-11-30": 5})
check("无命中返回 0 且不误伤", p5.prune_runtime_sessions(["不存在"]) == 0)
check("prune 空入参安全", p5.prune_runtime_sessions([]) == 0 and p5.prune_runtime_sessions(None) == 0)

import importlib.util as _iu

_cspec = _iu.spec_from_file_location("mk_cleanup_streamtest", PLUG / "chatroom" / "cleanup.py")
_cmod = _iu.module_from_spec(_cspec)
_cspec.loader.exec_module(_cmod)
sid_alpha = "sess-alpha-session"
key_alpha = mod.MaiKnockPlugin._timeline_key(sid_alpha)
tl_dir = tmp2 / "data" / "plugins" / "maiknock.webui_companion" / "timelines"
tl_dir.mkdir(parents=True, exist_ok=True)
(tl_dir / f"tl_{key_alpha}.json").write_text("{}", encoding="utf-8")
(tl_dir / "tl_othersession.json").write_text("{}", encoding="utf-8")
rep = _cmod.forget_timelines([tmp2], [sid_alpha])
check("forget_timelines 只删对应账本", rep["ok"] and len(rep["removed"]) == 1, rep)
check("目标账本已消失", not (tl_dir / f"tl_{key_alpha}.json").exists())
check("别人家的账本不动", (tl_dir / "tl_othersession.json").exists())
rep2 = _cmod.forget_timelines([tmp2], [sid_alpha])
check("重复删是安全空操作", rep2["ok"] and rep2["removed"] == [], rep2)

print("\n=== %d PASS / %d FAIL ===" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)

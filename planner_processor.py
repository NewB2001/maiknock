# -*- coding: utf-8 -*-
"""MaiKnock planner 侧处理器 —— 逐条 item 的 relabel + 遮蔽。

★ 现行口径（2026-12-27 国强拍板：失忆窗口 / 失忆声明退役）：
  回档已改为全流深清 + 宿主聊天记录真删 + 清宿主内存上下文；``plugin._f2_state_for``
  每轮取状态后都会 ``clear_hidden_window``，正常流程不会走到本模块的隐藏窗口分支
  （R5 / T-F04 / R-18b / R-22 改 / 第 2 步遮蔽）。这些分支只作为直接调用或手工构造
  状态的**防御兜底**保留；判断「回退后记忆删干净没有」以 ``memory_forget.run_deep`` 为准。

**⚠️ 顺序（R6-28 / P18）**：planner 侧是 **先 relabel → 再遮蔽**，
与 replyer（blob）侧**相反**。原因：planner 侧的遮蔽判据用 `meta.timestamp`，
**不依赖文本** ⇒ 顺序无关。

**为什么 planner 侧要先 relabel**：
- `meta.timestamp` 是**原始时刻**，relabel 不会改它（我们只改文本）；
- 先 relabel 之后，遮蔽判定仍用原始 `meta.timestamp` ⇒ 结果一致；
- 而「先遮蔽」会**丢掉待改项**（被遮蔽的项也要改时间标签，
  否则它们虽然消失了，但若判定口径变化会不一致）。

**⚠️ relabel 只改文本，绝不动 `meta.timestamp`** ——
`meta.timestamp` 是判据本身，改了等于改答案。

**设计约束**：无 IO、无宿主依赖 ⇒ 可离线单测。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# ⚠️ **载体白名单统一在 `carriers.py`**（M4 第⑤步 J）——
#    planner 与 replyer 共用同一套判定，避免两边口径漂移。
# ⚠️ 本模块**不 import** carriers（由 plugin.py 预注册后注入）⇒
#    用 `set_carriers()` 在插件加载时注入；离线单测可直接 `sys.modules` 注入。
_CARRIERS = None


def set_carriers(mod) -> None:
    """注入 carriers 模块（由 plugin.py 在加载时调用）。"""
    global _CARRIERS
    _CARRIERS = mod


def _carriers():
    if _CARRIERS is None:
        raise RuntimeError("carriers 模块未注入（plugin.py 应调用 set_carriers）")
    return _CARRIERS


#: planner 侧历史消息的时间属性：`time="HH:MM:SS"`
#: （宿主 `planner_messages.py:64` 硬编码 `%H:%M:%S`，**不受配置影响**）
PLANNER_TIME_ATTR_RE = re.compile(r'(?P<attr>time=")(?P<val>\d{2}:\d{2}:\d{2})(?P<end>")')

#: planner 请求末尾的独立「时间：YYYY-MM-DD HH:MM:SS」item
#: ⚠️ **仅作兼容保留** —— 真正的判定在 `carriers.classify_planner_time_item`
#:    （R6-18 严格全串匹配，此处的 `(?m)^…$` 会被正文里的时间串误伤）。
PLANNER_CURRENT_TIME_RE = re.compile(
    r"(?m)^时间：(\d{4})-(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2})$"
)

RELABEL_FORMAT = "%Y-%m-%d %H:%M:%S"


# ---------------------------------------------------------------------------
# T-F04（P0，测试岗 2026-11-22 坐实）：宿主「待办/日程」是第二条泄漏通道。
# 宿主把「记住 X」落成 `data/schedules/<session>.json` 的 schedule 项
# （`desktop_pet/todo_context.py` → `chat_loop_service.py:1055-1060`），
# **原样追加进 planner 的 system prompt** —— 我们的遮蔽层只处理对话 item，
# 碰不到这份存储 ⇒ 被遮蔽的内容被麦麦自己写成待办、再被宿主喂回模型。
# ✅ 可行性：待办注入（:1055）**早于** hook 触发（:1262）⇒ system item 会经过
#    本 hook ⇒ 在这里把「创建时刻落在隐藏区间内」的待办项从 JSON 里滤掉即可，
#    不动宿主。待办 JSON 只进 planner 请求（replyer 侧无此注入）⇒ 拦一处全覆盖。
# ---------------------------------------------------------------------------

#: 待办 JSON 数组扫描的 span 上限（防病态超长文本）。
_SCHEDULE_JSON_MAX_SPAN = 200_000

# ---------------------------------------------------------------------------
# R-18（历史立项 2026-11-22 14:00 复测，P0 残留）：宿主「记忆类一次性注入」是
# 第三条泄漏通道。`reasoning_engine._build_planner_injected_user_messages`
# 每轮往 planner 请求注入三种记忆类内容，全部来自记忆存储（A_Memorix）。
# ⚠️ 下面「可能含被遮蔽时段条目 / 有隐藏窗口时整段屏蔽」是 **2026-11-22 的旧现状**：
#    当时「回到此处」只做单流段落删除、不清 fact 账本与画像快照（实测画像里
#    「目标人物喜欢草莓蛋糕」正是 11-22 00:04 那句「记住哦，我最喜欢吃草莓蛋糕」
#    提炼的）。2026-12-05 补了账本/画像清理，2026-12-27 又升级为**全流深清**
#    （`memory_forget.py::run_deep`）⇒ 正常回退后宿主注入已不含被抹掉日子的旧事。
# ✅ 现行实现（R-18b，2026-12-09 起，见第 1.6 步）：这道过滤是隐藏窗口期的**兜底**，
#    先按 `hidden_memory.py` 的只读探针逐条精确剔除；只有读不清 / 定位失败 /
#    确实有残留时才整段屏蔽。判断现状请以 `run_deep` + 第 1.6 步为准，
#    **不要把本段历史注释当成「回退后记忆仍会泄漏」的证据**。
# ✅ 可行性：三种注入都是 planner 请求的普通 item ⇒ 都过本 hook；
#    replyer 侧 blob 由 hook 之后的请求快照派生 ⇒ 拦一处全覆盖。
# ⚠️ 用 startswith 判定（三种注入的文本都以标记开头，person_profile.py:186 /
#    heuristic_injector.py:23 / image_injector.py:13）——
#    不用 `in`，防止把**正文里恰好提到这些标记的用户消息**误删。
# ---------------------------------------------------------------------------
MEMORY_INJECTION_MARKERS = (
    "【启发式记忆-内部参考】",
    "【人物画像-内部参考】",
    "【图片记忆-内部参考】",
)

#: 画像注入是**整段文本**（一个自然人一整块），无法按条拆 ⇒ 只能整体保留或整体丢；
#: 另两路是**逐条列表**，可以精确过滤。
PROFILE_INJECTION_MARKER = "【人物画像-内部参考】"

#: 逐条注入的正文行形态（宿主 heuristic_injector._format_reference / image_injector）
_NUMBERED_ITEM_RE = re.compile(r"(?m)^\s*\d+\.\s*\S")
_BULLET_ITEM_RE = re.compile(r"(?m)^\s*-\s*\S")

# ---------------------------------------------------------------------------
# R-22（历史立项 2026-11-22 14:40 复测，第四条记忆通道 = **模型主动检索**）：
# 当时 PM 拍板「有隐藏窗口时**摘除工具**」：把 query_memory / query_person_profile
# 从 tool_definitions 里剔除，工具调不到 ⇒ 没有输出 ⇒ 没有泄漏。
# ⚠️ 该「摘除工具」口径已于 2026-12-09（用户拍板）作废：代价是「回退 2 小时 =
#    整只麦麦不能翻任何记忆」，属过度防御 ⇒ 改为**保留工具、只过滤输出**
#    （现行实现见第 1.7 步 + plugin.py replyer 侧逐行剔除；窗口外结果原样保留）。
#    `filter_memory_tools()` 函数本体与 `MEMORY_TOOL_NAMES` 保留未删，
#    本仓库内已无调用点。
# ⚠️ 2026-12-27 起失忆窗口退役：正常回退后不会带隐藏窗口，本段路径仅作兜底。
# ---------------------------------------------------------------------------
MEMORY_TOOL_NAMES = ("query_memory", "query_person_profile")

#: R-22b（复测更正报告 2026-11-22 15:00；2026-12-09 起改为逐行精确剔除）：
#: query_memory 的检索结果还会被宿主 `_build_replyer_memory_reference`
#: （query_memory.py:146/335）构造成以该标记开头的**独立 item 自动透传给 replyer**
#: ⇒ replyer hook 也要拦（plugin.py 侧用 startswith 判定，防误删正文提及；
#: 2026-12-09 起不再整条剔除，改为按 hidden_memory 探针逐行剔、读不到库才置空兜底）。
#: 现行窗口已退役，仅旧状态带窗口时触发。
REPLYER_MEMORY_REFERENCE_MARKER = "【长期记忆检索结果-内部参考】"


def filter_memory_tools(
    tool_definitions: Any,
) -> Tuple[List[Any], int]:
    """历史（R-22，2026-11-22 口径）：从 hook 载荷的 tool_definitions 里剔除记忆检索工具。

    ⚠️ 2026-12-09 起 plugin.py 不再调用本函数（改为保留工具 + 第 1.7 步过滤输出）；
    本仓库内已无调用点，函数保留未删。

    :param tool_definitions: hook kwargs 里的 tool_definitions
        （OpenAI function 结构列表：`{"type":"function","function":{"name":...}}`）
    :returns: (新列表, 剔除数量)；载荷非法时原样返回 (原值, 0)
    ⚠️ 幂等：无命中时原样返回。
    """
    if not isinstance(tool_definitions, list):
        return tool_definitions, 0
    kept: List[Any] = []
    removed = 0
    for td in tool_definitions:
        name = ""
        if isinstance(td, dict):
            fn = td.get("function")
            if isinstance(fn, dict):
                name = str(fn.get("name") or "").strip()
            else:
                name = str(td.get("name") or "").strip()
        if name in MEMORY_TOOL_NAMES:
            removed += 1
            continue
        kept.append(td)
    return kept, removed


def _find_json_array_spans(text: str) -> List[Tuple[int, int]]:
    """扫描文本里所有**平衡的** JSON 数组 span（字符串感知），返回 [(start, end)]。

    只记录「深度回到 0」的**顶层**数组；引号内的括号不算结构。
    """
    spans: List[Tuple[int, int]] = []
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "]":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    if i - start <= _SCHEDULE_JSON_MAX_SPAN:
                        spans.append((start, i + 1))
                    start = -1
    return spans


def _looks_like_schedule_items(data: Any) -> bool:
    """判定解析出的 JSON 是否为宿主待办数组。

    识别特征（`src/services/schedules/store.py` 的 item 形状）：
    list[dict]，元素含数值型 `created_at` 与字符串 `text`。
    """
    if not isinstance(data, list) or not data:
        return False
    return all(
        isinstance(x, dict) and isinstance(x.get("created_at"), (int, float)) and "text" in x
        for x in data
    )


def scrub_schedule_json(text: str, is_hidden: Callable[[float], bool]) -> Tuple[str, int]:
    """把 system 文本里、**创建时刻落在隐藏区间内**的待办项从 JSON 数组中滤掉。

    :returns: (new_text, dropped_count)
    ⚠️ 幂等：无命中时原样返回。
    """
    if "[" not in text:
        return text, 0
    dropped_total = 0
    # 从后往前替换，避免前一次替换改变后续 span 的偏移
    for start, end in reversed(_find_json_array_spans(text)):
        raw = text[start:end]
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        if not _looks_like_schedule_items(data):
            continue
        kept: List[Dict[str, Any]] = []
        dropped = 0
        for it in data:
            try:
                created = float(it.get("created_at"))
            except (TypeError, ValueError):
                kept.append(it)
                continue
            if is_hidden(created):
                dropped += 1
                continue
            kept.append(it)
        if dropped:
            text = text[:start] + json.dumps(kept, ensure_ascii=False) + text[end:]
            dropped_total += dropped
    return text, dropped_total


@dataclass
class PlannerResult:
    """planner 侧处理结果。"""

    items: List[Dict[str, Any]]
    hidden_items: int = 0
    relabeled_items: int = 0
    current_time_relabeled: bool = False
    schedule_scrubbed: int = 0  # T-F04：从待办 JSON 里滤掉的条数
    #: R-18：整段丢弃的记忆类注入（启发式记忆/人物画像/图片记忆）条数
    memory_blocked: int = 0
    #: R-18b：精确过滤时，从注入里**逐条剔除**的被抹掉条目数
    memory_filtered: int = 0
    #: R5 丢弃的跨日提示数（落在隐藏区间内的那几条）
    r5_dropped: int = 0
    warnings: List[str] = field(default_factory=list)

    def summary(self) -> str:
        return "遮蔽 %d 项 / relabel %d 项%s" % (
            self.hidden_items,
            self.relabeled_items,
            (" / R5 丢 %d 条跨日提示" % self.r5_dropped) if self.r5_dropped else "",
        )


def _parse_iso_ts(value: Any) -> Optional[float]:
    """把 `meta.timestamp`（ISO 字符串）解析成 epoch。"""
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    try:
        import datetime as _dt

        # `2026-11-21T16:26:38.658947`
        return _dt.datetime.fromisoformat(value).timestamp()
    except Exception:
        return None


def _format_story(ts: float, offset_sec: float) -> str:
    return time.strftime(RELABEL_FORMAT, time.localtime(float(ts) + float(offset_sec)))


def _item_text(item: Dict[str, Any]) -> str:
    parts = item.get("parts") or []
    return "".join(p.get("text", "") for p in parts if isinstance(p, dict))


def _replace_item_text(item: Dict[str, Any], new_text: str) -> Dict[str, Any]:
    """返回**只替换了 text 的新 item**（⚠️ 不动 meta、不动其它字段）。"""
    new_item = dict(item)
    new_parts = []
    for p in item.get("parts") or []:
        if isinstance(p, dict) and p.get("type") == "text":
            q = dict(p)
            q["text"] = new_text
            new_parts.append(q)
        else:
            new_parts.append(p)
    new_item["parts"] = new_parts
    return new_item


def _tool_output_text(item: Dict[str, Any]) -> str:
    """工具结果 item（FunctionCallOutputItem）的正文在 `output` 字段，**不在 parts**。

    ⚠️ 宿主 `serialize_context_item_snapshot`（context_snapshot.py:152）对
    FunctionCallOutputItem 只吐 `{item_type, meta, call_id, output, success, tool_name}`，
    根本没有 `parts` ⇒ 用 `_item_text()` 读它必然得到空串。
    """
    out = item.get("output")
    return out if isinstance(out, str) else ""


def _replace_tool_output_text(item: Dict[str, Any], new_text: str) -> Dict[str, Any]:
    """返回**只替换了 `output`** 的新 item（⚠️ 不动 meta / call_id / tool_name / success）。"""
    new_item = dict(item)
    new_item["output"] = new_text
    return new_item


def _relabel_tool_prefixes(
    text: str,
    msg_id_ts: Dict[str, float],
    offset_sec: float,
    car,
) -> str:
    """R6-17 第三种载体：`HH:MM:SS[msg_id:…][说话人]正文` → 补上故事日期。

    **时间源 = `msg_id` 反查**（`get_recent` 返回的消息里有 `message_id` + `timestamp`）。
    ⚠️ **查不到 msg_id ⇒ 原样保留**（宁可少改不可错改）——
    只有 `HH:MM:SS` 没有日期时，无法换算成故事时刻。

    ⚠️ **只改时分秒那部分**，`[msg_id:…][说话人]` 一个字都不动。
    """
    hits = car.classify_tool_prefixes(text)
    if not hits:
        return text
    out: List[str] = []
    cursor = 0
    changed = False
    for hit in hits:
        mid = hit.msg_id
        if not mid or mid not in msg_id_ts:
            continue  # 查不到 ⇒ 保留
        out.append(text[cursor:hit.hms_start])
        out.append(_format_story(msg_id_ts[mid], offset_sec))
        cursor = hit.hms_end
        changed = True
    if not changed:
        return text
    out.append(text[cursor:])
    return "".join(out)


def _memory_body_left(text: str, marker: str) -> bool:
    """剔除之后，这条注入是否还剩下**正文条目**（只剩抬头就等于没内容）。"""
    if marker == "【启发式记忆-内部参考】":
        return bool(_NUMBERED_ITEM_RE.search(text or ""))
    if marker == "【图片记忆-内部参考】":
        return bool(_BULLET_ITEM_RE.search(text or ""))
    return bool((text or "").strip())


def _filter_memory_lines(text: str, probes: Sequence[str]) -> Tuple[str, int]:
    """逐行剔除命中「被抹掉时段段落」的条目；抬头/说明行原样保留。

    :returns: (新文本, 剔除行数)；无命中时返回 (原文本, 0)
    ⚠️ 幂等；不重排编号（宿主按序号引用，删行后编号留空即可）。
    """
    if not text or not probes:
        return text, 0
    lines = text.split("\n")
    kept: List[str] = []
    dropped = 0
    for line in lines:
        stripped = line.strip()
        is_item = bool(
            _NUMBERED_ITEM_RE.match(line) or _BULLET_ITEM_RE.match(line)
        )
        if is_item and _line_hits_probes(stripped, probes):
            dropped += 1
            continue
        kept.append(line)
    if not dropped:
        return text, 0
    return "\n".join(kept), dropped


def _line_hits_probes(line: str, probes: Sequence[str]) -> bool:
    """这一行是否命中任一探针（空白折叠后做「包含」判定）。"""
    if not line:
        return False
    norm = re.sub(r"\s+", " ", line).strip()
    if not norm:
        return False
    for probe in probes:
        p = str(probe or "")
        if not p or p == "__READ_FAILED__":
            continue
        if p in norm:
            return True
    return False


def process_planner_items(
    items: Sequence[Dict[str, Any]],
    is_hidden: Callable[[float], bool],
    offset_sec: float,
    *,
    now_ts: Optional[float] = None,
    relabel_items: bool = True,
    relabel_current_time: bool = True,
    msg_id_ts: Optional[Dict[str, float]] = None,
    drop_crossday_in_hidden: bool = True,
    scrub_schedule: bool = False,
    block_memory_injections: bool = False,
    hidden_memory: Optional[Dict[str, Any]] = None,
) -> PlannerResult:
    """处理 planner 侧的 items：**先 relabel → 再遮蔽**。

    :param items: hook 载荷里的 items（`item_type` / `meta` / `parts`）
    :param is_hidden: 判定某真实时刻是否落在隐藏区间（**真实轴**）
    :param offset_sec: 累计偏移
    :param now_ts: 「现在」的 epoch 秒（用于区分「当前时间提示」与「跨日提示」）
    :param msg_id_ts: ``msg_id → 真实 epoch`` 映射（R6-17 第三种载体用）
    :param drop_crossday_in_hidden: R5 —— 跨日提示若落在隐藏区间内则丢弃
    :param scrub_schedule: T-F04 —— 有隐藏区间时，滤掉 system 文本里
        创建于隐藏期内的宿主待办项（**只应有隐藏窗口时才传 True**）
    :param block_memory_injections: R-18 / R-18b —— 有隐藏区间时，过滤或兜底屏蔽
        宿主的记忆类一次性注入（启发式记忆/人物画像/图片记忆）
        （**只应有隐藏窗口时才传 True**；无隐藏时记忆注入原样放行。
        2026-12-27 窗口退役后正常流程恒不传 True，仅旧状态兜底）
    :param hidden_memory: R-18b（2026-12-09）—— 记忆库盘点结果
        （chatroom/hidden_memory.py 里 build_hidden_memory_index().as_dict()）。
        给了且 ok=True ⇒ **逐条精确过滤**，窗口之外的合法记忆全部保留；
        没给 / ok=False ⇒ 退回「整段屏蔽」（与 0.2.1 起的旧行为完全一致）。
    """
    warnings: List[str] = []
    out: List[Dict[str, Any]] = []
    hidden = 0
    relabeled = 0
    current_time_done = False
    r5_dropped = 0

    if now_ts is None:
        now_ts = time.time()
    car = _carriers()

    # ---------- 第 0 步：R5（风险 B · 解法③）—— 跨日提示若落在隐藏区间 ⇒ 丢弃 ----------
    # ⚠️ **必须在 relabel 之前**判断（用 relabel 之前的**原始 content 值**、**真实时间轴**）——
    #    否则文本里的日期已在虚构轴、隐藏区间在真实轴 ⇒ 量纲不一致，必然判错（风险 H）。
    # ⚠️ **只针对跨日提示**（content 里的时间 ≠ now）；当前时间提示永远保留。
    # ⚠️ **只在 planner 侧存在**（宿主 `chat_loop_service.py:1204`
    #    `include_day_boundary_time_messages=request_kind == "planner"`）。
    r5_drop_idx: set = set()
    if drop_crossday_in_hidden:
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            text = _item_text(item)
            if not text:
                continue
            hit = car.classify_planner_time_item(text, now_ts)
            if hit is None or hit.kind != car.CARRIER_PLANNER_CROSSDAY:
                continue
            if is_hidden(hit.real_ts):
                r5_drop_idx.add(idx)
                r5_dropped += 1
                warnings.append(
                    "R5：跨日提示（%s）落在隐藏区间内，已丢弃" % hit.raw
                )

    # ---------- 第 1 步：relabel ----------
    for idx, item in enumerate(items):
        if idx in r5_drop_idx:
            continue  # R5 判定要丢的跨日提示
        if not isinstance(item, dict):
            out.append(item)
            continue
        text = _item_text(item)
        if not text:
            out.append(item)
            continue

        new_text = text
        did = False

        # ① 当前时间提示 / 跨日提示 —— **整条 content 恰好是它**才改（R6-18）
        if relabel_current_time:
            hit = car.classify_planner_time_item(text, now_ts)
            if hit is not None:
                story = car.format_story(hit.real_ts, offset_sec, with_date=True)
                new_text = text[: hit.start] + "时间：" + story + text[hit.end:]
                current_time_done = True
                did = True

        # ② 历史消息的 `time="HH:MM:SS"` 属性（时间源 = meta.timestamp）
        if relabel_items:
            ts = _parse_iso_ts((item.get("meta") or {}).get("timestamp"))

            def _repl(m: "re.Match[str]") -> str:
                if ts is None:
                    return m.group(0)
                return "%s%s%s" % (
                    m.group("attr"),
                    _format_story(ts, offset_sec),
                    m.group("end"),
                )

            new_text2 = PLANNER_TIME_ATTR_RE.sub(_repl, new_text)
            if new_text2 != new_text:
                did = True
            new_text = new_text2

        # ③ R6-17 第三种载体：`HH:MM:SS[msg_id:…][说话人]正文`（工具结果文本）
        if relabel_items and msg_id_ts:
            new_text3 = _relabel_tool_prefixes(new_text, msg_id_ts, offset_sec, car)
            if new_text3 != new_text:
                did = True
            new_text = new_text3

        if did:
            relabeled += 1
            out.append(_replace_item_text(item, new_text))
        else:
            out.append(item)

    if relabel_current_time and not current_time_done:
        warnings.append(
            "未找到 planner 侧的「时间：」item（relabel 漏掉当前时间）"
        )

    # ---------- 第 1.5 步（T-F04 P0）：system 文本里的宿主「待办/日程」JSON ----------
    # 创建时刻落在隐藏区间内的待办 ⇒ 从注入文本里滤掉（否则麦麦被"自己的笔记"提醒）
    schedule_scrubbed = 0
    if scrub_schedule:
        for idx, item in enumerate(out):
            if not isinstance(item, dict):
                continue
            text0 = _item_text(item)
            if not text0 or "[" not in text0:
                continue
            new_text0, dropped = scrub_schedule_json(text0, is_hidden)
            if dropped:
                out[idx] = _replace_item_text(item, new_text0)
                schedule_scrubbed += dropped
        if schedule_scrubbed:
            warnings.append(
                f"已从宿主待办上下文隐藏 {schedule_scrubbed} 条创建于被遮蔽期内的日程项（T-F04）"
            )

    # ---------- 第 1.6 步（R-18b）：隐藏窗口下宿主「记忆类一次性注入」兜底过滤 ----------
    # 2026-12-27 起「回到此处」已做全流深清（memory_forget.run_deep），
    # 正常回退后记忆库里不再留被抹掉日子的条目 ⇒ 本步通常一条都不拦。
    # 仅作兜底：深清失败不阻断回退、读不清记忆库或隐藏窗口内确有残留时，
    # 按 hidden_memory 探针逐条剔除；读不到库才退回整段屏蔽（宁可少给不漏）。
    memory_blocked = 0
    memory_filtered = 0
    if block_memory_injections:
        precise = (
            isinstance(hidden_memory, dict) and bool(hidden_memory.get("ok"))
        )
        probes: List[str] = []
        profile_dirty = True
        if precise:
            probes = [
                str(p) for p in (hidden_memory.get("probes") or []) if str(p or "").strip()
            ]
            observation_probes = [
                str(p)
                for p in (hidden_memory.get("observation_probes") or [])
                if str(p or "").strip()
            ]
            # 读图片观察失败 ⇒ 保守当脏（宁多丢不可漏）
            if "__READ_FAILED__" in observation_probes:
                precise = False
            else:
                probes = probes + observation_probes
            profile_dirty = bool(hidden_memory.get("profile_dirty", True))

        kept_inj: List[Dict[str, Any]] = []
        for item in out:
            if not isinstance(item, dict):
                kept_inj.append(item)
                continue
            text_m = _item_text(item)
            head = text_m.lstrip() if text_m else ""
            marker = next(
                (mk for mk in MEMORY_INJECTION_MARKERS if head.startswith(mk)), ""
            )
            if not marker:
                kept_inj.append(item)
                continue

            # ★ 2026-12-09（实机坐实）：**工具输出 / 记忆检索结果让给第 1.7 步**。
            #   query_memory 的工具输出正文恰好以【启发式记忆-内部参考】这类标记开头，
            #   若留在本步，会被当成宿主一次性注入整段吞掉（实机 02:11 那一轮：
            #   屏蔽数每轮 +2 = 每轮新增的工具输出条数）⇒ 工具恢复了却拿不到结果。
            #   第 1.7 步对这两类 item 走**逐行精确剔除**，窗口外内容原样保留。
            _it_type = str(item.get("item_type") or item.get("type") or "")
            if (
                "FunctionCall" in _it_type
                or "ToolResult" in _it_type
                or head.startswith(REPLYER_MEMORY_REFERENCE_MARKER)
            ):
                kept_inj.append(item)
                continue

            # ---- 兜底：读不到记忆库 ⇒ 整段屏蔽（0.2.1 起的旧行为，一字不改）----
            if not precise:
                memory_blocked += 1
                continue

            # ---- 精确：画像是整块文本，只能整体判 ----
            if marker == PROFILE_INJECTION_MARKER:
                if profile_dirty:
                    memory_blocked += 1
                else:
                    kept_inj.append(item)
                continue

            # ---- 精确：启发式记忆 / 图片记忆 逐条剔 ----
            new_text, dropped = _filter_memory_lines(text_m, probes)
            if dropped:
                memory_filtered += dropped
            if not _memory_body_left(new_text, marker):
                # 条目被剔光 ⇒ 整条注入没有正文了 ⇒ 整条丢
                memory_blocked += 1
                continue
            kept_inj.append(
                _replace_item_text(item, new_text) if dropped else item
            )
        if memory_blocked or memory_filtered:
            out = kept_inj
            if memory_filtered:
                warnings.append(
                    "已精确剔除 %d 条被抹掉时段的记忆条目（R-18b，窗口外记忆全部保留）"
                    % memory_filtered
                )
            if memory_blocked:
                warnings.append(
                    "已整段屏蔽 %d 条宿主记忆类注入（启发式记忆/人物画像/图片记忆，R-18）"
                    % memory_blocked
                )

    # ---------- 第 1.7 步（R-22 改 · 2026-12-09）：工具输出 / 记忆检索结果精确剔除 ----------
    # 旧 R-22：为了堵「模型主动检索把被抹掉的内容带回来」，直接把
    # query_memory / query_person_profile 两个工具**整只摘掉**——
    # 代价是「回退 2 小时 = 整只麦麦不能翻任何记忆」（用户指出这是过度防御）。
    # 现在：工具保留，改成对**工具输出 item** 与 **【长期记忆检索结果-内部参考】item**
    # 用记忆库探针逐行剔除；窗口外的检索结果原样保留。
    # ⚠️ 读不到记忆库（hidden_memory 不可用）⇒ 这两类 item 整条丢弃（保守兜底）。
    tool_filtered = 0
    tool_blanked = 0
    if block_memory_injections:
        precise_t = isinstance(hidden_memory, dict) and bool(hidden_memory.get("ok"))
        probes_t: List[str] = []
        if precise_t:
            probes_t = [
                str(p) for p in (hidden_memory.get("probes") or []) if str(p or "").strip()
            ]
            obs_t = [
                str(p)
                for p in (hidden_memory.get("observation_probes") or [])
                if str(p or "").strip()
            ]
            if "__READ_FAILED__" in obs_t:
                precise_t = False
            else:
                probes_t = probes_t + obs_t

        # ⚠️ **绝不整条丢弃工具输出 item** —— 丢了会破坏 call/output 配对
        #    （宿主 `_validate_function_call_context_anchors` 会把整份 hook 结果作废）。
        #    只改写它的 `output` 文本。
        TOOL_OUTPUT_BLANK = "（这一段内容已不在记忆里）"
        kept_tool: List[Dict[str, Any]] = []
        for item in out:
            if not isinstance(item, dict):
                kept_tool.append(item)
                continue
            item_type = str(item.get("item_type") or item.get("type") or "")
            text_t = _item_text(item)
            is_mem_ref = bool(text_t) and text_t.lstrip().startswith(
                REPLYER_MEMORY_REFERENCE_MARKER
            )
            is_tool_output = (
                item_type == "FunctionCallOutputItem" or "ToolResult" in item_type
            )
            if not (is_tool_output or is_mem_ref):
                kept_tool.append(item)
                continue

            # 工具输出正文在 `output`；【长期记忆检索结果】是 parts 文本
            if is_tool_output and not is_mem_ref:
                body_t = _tool_output_text(item)
                if not isinstance(item.get("output"), str):
                    # 认不出的结构（FunctionCallItem / ProviderActivityItem 等）⇒ 不动
                    kept_tool.append(item)
                    continue
            else:
                body_t = text_t

            if not precise_t:
                # 保守兜底：读不到记忆库 ⇒ 内容一律置空，但**保留 item 本身**
                if is_tool_output and not is_mem_ref:
                    kept_tool.append(_replace_tool_output_text(item, TOOL_OUTPUT_BLANK))
                    tool_blanked += 1
                else:
                    kept_tool.append(_replace_item_text(item, TOOL_OUTPUT_BLANK))
                    tool_blanked += 1
                continue

            new_text_t, dropped_t = _filter_memory_lines(body_t, probes_t)
            if dropped_t:
                tool_filtered += dropped_t
            if not (new_text_t or "").strip():
                # 剔干净了 / 本来就是空结果 ⇒ 置空但保留 item（不能丢）
                if is_tool_output and not is_mem_ref:
                    kept_tool.append(_replace_tool_output_text(item, TOOL_OUTPUT_BLANK))
                else:
                    kept_tool.append(_replace_item_text(item, TOOL_OUTPUT_BLANK))
                tool_blanked += 1
                continue
            if not dropped_t:
                kept_tool.append(item)
                continue
            if is_tool_output and not is_mem_ref:
                kept_tool.append(_replace_tool_output_text(item, new_text_t))
            else:
                kept_tool.append(_replace_item_text(item, new_text_t))

        if tool_filtered or tool_blanked:
            out = kept_tool
            if tool_filtered:
                warnings.append(
                    "已从工具输出/记忆检索结果里精确剔除 %d 行被抹掉时段的内容（R-22 改）"
                    % tool_filtered
                )
            if tool_blanked:
                warnings.append(
                    "已置空 %d 条工具输出/记忆检索结果（内容不在记忆里，item 保留以维持配对）"
                    % tool_blanked
                )

    # ---------- 第 2 步：遮蔽（判据用 meta.timestamp，**与文本无关**） ----------
    kept: List[Dict[str, Any]] = []
    for item in out:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        ts = _parse_iso_ts((item.get("meta") or {}).get("timestamp"))
        if ts is not None and is_hidden(ts):
            hidden += 1
            continue  # 丢弃该 item
        kept.append(item)

    return PlannerResult(
        items=kept,
        hidden_items=hidden,
        relabeled_items=relabeled,
        current_time_relabeled=current_time_done,
        r5_dropped=r5_dropped,
        schedule_scrubbed=schedule_scrubbed,
        memory_blocked=memory_blocked,
        memory_filtered=memory_filtered,
        warnings=warnings,
    )

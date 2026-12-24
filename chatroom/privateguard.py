# -*- coding: utf-8 -*-
"""麦麦聊天室 · 私聊「未应答」兜底（插件侧 C 档）。

**为什么需要**（2026-12-09 实测，同一天复现两次：06:12 在 1.4.9、07:07 在 1.4.10）：

私聊里对方发来消息，Planner 偶尔只输出一个**无参数** ``wait{}`` ⇒ 宿主判
``wait:end`` ⇒ ``CycleEnd("planner_no_tool_end", "暂时不行动，等待新消息")``
⇒ **本轮彻底没有回复**，要等下一条新消息才可能再想一次。
用户看到的就是「我发了消息，Bot 不说话」。

插件侧此前已经做了两层，**都不够**：

1. ``plugin.py`` 的 planner 钩子会把 ``wait`` / ``schedule`` 从**工具目录**里摘掉
   （2026-12-01 起的根治）。但 ``wait`` **压根不在工具声明里**、宿主照样拦截执行
   ⇒ 摘了也没用。07:07 那轮日志里明明有「Planner 已摘除 wait / schedule
   （session=de0fa1c1）」，模型照样输出了 ``wait{}``。
2. 聊天流预热会往**私聊**上下文里塞「…暂不发言」（``warmup.py``）—— 长期挂在
   上下文里，是模型选 ``wait`` 的诱因之一。已由 A 档改成私聊专用文案。

本模块是最后一步：插件自己盯「对方最后一条消息有没有被回应」，超时未答就调
**宿主给插件的官方能力** ``maisaka.proactive.trigger`` 强制再派一轮思考。

⚠️ **不是 100% 硬保证**：宿主在 ``enqueue_proactive_task`` 里明确写了
「请结合当前聊天关系、记忆和上下文，**自行决定是否回复**以及如何表达」，
所以模型仍可能再选 ``wait``。要硬保证只能走 ``maisaka.reply.generate`` +
发送能力（绕过 planner，代价是丢掉记忆检索 / 工具 / 引用编排），本档**不做**。

**只管私聊**：群聊（虚拟群流）的沉默是设计内的「不多嘴」，一行都不碰。

**★ 2026-12-09 20:53 实测（用户报「Bot 多嘴」）—— 兜底自己造成的多嘴**：

    20:51:36  对方发来消息
    20:51:38  正常轮次开始 → planner 发出（**这一发卡了 98 秒**）
    20:52:03  本兜底判定「未应答」⇒ 催第 1 次 ⇒ 宿主排 proactive 任务
    20:53:04  仍判定「未应答」⇒ 催第 2 次 ⇒ 又排一个 proactive 任务
    20:53:19  正常轮次终于出声 ⇒ 第 1 条
    20:53:27  proactive 链出声  ⇒ 第 2 条   ← 同样的话说了两遍

⇒ **不是阀门**：私聊流本就不归阀门管（本模块也只管私聊）。
⇒ 两个洞：

    ① 看不见「她正在处理」⇒ planner 慢就误判成「对方没被回应」
       ⇒ 新增 :func:`is_thinking`（靠插件的 planner 开始/返回时刻判定）；
    ② 二次催的间隔（60 秒）**短于**实测响应延迟（101 秒）
       ⇒ 催完一轮、她还没出声就又催 ⇒ ``REFIRE_GAP_SECONDS`` 60 → 180。

**纯逻辑**：只吃注入的 ``fetch`` / ``trigger`` 异步可调用对象与 ``now``
⇒ 可离线单测，不碰宿主。
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 轮询间隔（秒）
POLL_SECONDS = 5.0

#: 对方消息进来多久还没回，才算「未应答」（秒）。
#: 必须盖住宿主自己的防抖 + 一整轮 planner + replyer 生成；
#: 太小会在她正在想的时候重复催，太大则用户干等。
UNANSWERED_AFTER_SECONDS = 25.0

#: 超过这个年龄的旧消息就不追了（秒）—— 隔夜的沉默不该被翻出来补话。
MAX_AGE_SECONDS = 600.0

#: 同一条未应答消息最多强制几轮（防空转）。
MAX_FIRES_PER_MESSAGE = 2

#: 同一轮强制之后，至少隔这么久才允许再催一次（秒）。
#: ⚠️ 2026-12-09 20:53 实测：planner 慢到 **98 秒**、整轮 **101 秒**才出声
#:    ⇒ 原来的 60 秒会在「她还在飞」时又催一次 ⇒ 宿主再排一个 proactive 任务
#:    ⇒ **同一句话说两遍**（用户报的「多嘴」）⇒ 改成 180 秒（> 实测延迟）。
REFIRE_GAP_SECONDS = 180.0

#: 规划刚返回后的**收尾宽限**（秒）：replyer 还要几秒才落地，催早了会撞车。
PLANNING_GRACE_SECONDS = 30.0

#: 「规划在飞」的最长容忍（秒）：超过就当这一轮挂了，按「未应答」处理。
#: ⚠️ **必须有**：一轮 planner 如果异常退出（``after_response`` 永远不来），
#:    「规划没回来」会永远成立 ⇒ 这条流的兜底**永久失效**（再也不催）。
PLANNING_TIMEOUT_SECONDS = 240.0

#: ★ 2026-12-16：`reply` / 直接正文这类**快输出**单独用更短的等待上限。
#: 实测 15:04:23 的消息，宿主 15:05:20 报 `model_empty_response`（planner 已交出
#: reply 工具但正文为空），兜底却因为 active_tool 走 240 秒窗口，到 15:08:29 才
#: 强制再派 ⇒ 用户白等 4 分 46 秒。快输出没有 draw_picture 那种几十秒到两分钟的
#: 真实工具耗时，120 秒足够盖住已实测 98~101 秒的正常整轮，又能把事故恢复提前约
#: 2 分钟；真正的长工具仍走 PLANNING_TIMEOUT_SECONDS。
QUICK_OUTPUT_TIMEOUT_SECONDS = 120.0

#: ★ 2026-12-24：插件刚启动的**冷启动保护期**（秒）。
#: 热重载会短暂中断钩子（旧进程已退、新进程刚起）。若消息恰好落在空窗里，
#: 入站钩子没记到 started，磁盘上也没有对应记录 ⇒ 兜底拿不到任何「在途」信息，
#: 25 秒后可能再催一轮，把宿主正在跑的正常回复撞成双回复。
#: 没有任何规划信息时，插件启动后先按「可能正在处理」对待一个快输出上限时长
#: （实测正常整轮 98~101 秒）；超过保护期仍未回复、且年龄还在 max_age 内，兜底照常救场。
BOOT_GRACE_SECONDS = 120.0

#: 读最近消息的时间窗（小时）与条数。
FETCH_HOURS = 0.5
FETCH_LIMIT = 20

#: ★ 2026-12-09 23:31 实测回归修复：:func:`pick_unanswered_ex` 的「没挑中」原因。
#: 「记录作废」与「只是这一轮不催」必须分开，否则触发计数会被反复清零
#: （详见 :func:`pick_unanswered_ex` 的 docstring）。
REASON_NONE = "none"          # 没有可用消息（空 / 脏输入）⇒ 记录作废
REASON_ANSWERED = "answered"  # 她已经回应 / 这条不该追 ⇒ 记录作废
REASON_TOO_OLD = "too_old"    # 旧账不翻 ⇒ 记录作废
REASON_TOO_NEW = "too_new"    # 还没到阈值，她可能正在想 ⇒ 记录保留
REASON_THINKING = "thinking"  # 规划在飞 / 刚返回在收尾 ⇒ 记录保留
REASON_PENDING = "pending"    # 挑中了待追的那条

#: 这些原因下，触发记录要**作废**（这条流已经不需要再追了）。
REASONS_DROP_RECORD = frozenset({REASON_NONE, REASON_ANSWERED, REASON_TOO_OLD})

#: 强制再派一轮时给麦麦的 intent（宿主会包进 ``<plugin_proactive_task>``）。
TRIGGER_INTENT = (
    "对方在私聊里发来消息后一直没有收到你的回应。"
    "请现在就回应对方刚才说的内容，直接输出发言指导，不要用 wait 结束本轮。"
)
TRIGGER_REASON = "私聊未应答兜底"

#: ★ 2026-12-09（用户拍板）：聊天室**私聊**流每轮追加的「必须回应」提示（B 档）。
#: 走 planner 钩子每轮注入到 items 末尾（与叙事声明同一套注入器）。
#: ⚠️ 必须带 ``【Maiknock·时间线】`` 魔数前缀 —— 宿主的时间线遮蔽只对带前缀的
#:    item 强制放行；没前缀的话，时光机隐藏窗口会把这条提示一起遮掉。
PRIVATE_MUST_REPLY_TEXT = (
    "【Maiknock·时间线】\n"
    "对方在私聊里发来消息，正在等你的回应。"
    "本轮必须直接回应对方刚才说的内容并输出发言指导，不要用 wait 结束本轮。"
)


def chatroom_bounded_guard_params(total_seconds: float) -> Tuple[float, float, int]:
    """聊天室私聊「总时限内重试」的兜底参数。

    ★ 2026-12-16 用户拍板：不是「失败一次就傻等」，也不是无限重试 ——
    失败要再派，但**整轮从发出到终止不得超过**
    ``[plugin].bot_reply_timeout_seconds``。

    - ``max_age`` 留 5 秒安全边：180 秒上限时最晚 175 秒还能催，避免和
      collector 在同一秒收口打架；
    - ``gap`` 默认压到总时限的 1/3（180 秒 ⇒ 60 秒），让第 2 次重试
      落在 180 秒以内；快输出那次仍由 120 秒窗口判「失败」后才催，
      不会因为 planner 还在飞就乱催（``is_thinking`` 照旧生效）；
    - 次数仍封顶 2 次，沿用 2026-12-09「连催三次说两遍」的实测教训。
    """
    try:
        seconds = float(total_seconds)
    except (TypeError, ValueError):
        seconds = 180.0
    seconds = max(30.0, min(600.0, seconds))
    max_age = max(10.0, seconds - 5.0)
    gap = min(REFIRE_GAP_SECONDS, max(60.0, seconds / 3.0))
    return max_age, gap, MAX_FIRES_PER_MESSAGE


# ---------------------------------------------------------------- 消息解析
def _user_id(message: Dict[str, Any]) -> str:
    info = message.get("message_info")
    if not isinstance(info, dict):
        return ""
    user_info = info.get("user_info")
    if not isinstance(user_info, dict):
        return ""
    return str(user_info.get("user_id") or "")


def _account_id(message: Dict[str, Any]) -> str:
    return str(message.get("account_id") or "")


def _timestamp(message: Dict[str, Any]) -> float:
    """取消息时间（秒）。宿主把 ``timestamp`` 序列化成 **字符串** 的 epoch。"""
    try:
        return float(message.get("timestamp") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def is_self_message(message: Dict[str, Any]) -> bool:
    """这条是不是麦麦自己发的。

    ⚠️ WebUI 通道里麦麦自己的消息 ``user_id`` / ``account_id`` 都记为 ``self``
    （实测 ``data\\MaiBot.db`` 的 ``mai_messages`` 表）；宿主的 ``is_bot_self()``
    对未配置账号的平台恒为 False，**不能**用它判。
    """
    return _user_id(message) == "self" or _account_id(message) == "self"


def message_list_has_self_reply(messages: Any) -> bool:
    """最近消息中的最新消息是 Bot 已发送的消息吗？用于完成待发送阶段。"""
    if not isinstance(messages, list):
        return False
    rows = [
        row for row in messages
        if isinstance(row, dict) and not row.get("is_notify") and _timestamp(row) > 0.0
    ]
    if not rows:
        return False
    return is_self_message(max(rows, key=_timestamp))


def planner_output_active_tools(output_items: Any) -> List[str]:
    """Planner 已交出的「活输出」类型列表（``reply`` / ``assistant`` / 工具名）。

    空列表 = 本轮没有要等待的工具或正文（例如 ``wait`` / ``schedule``）。
    返回类型而不是布尔值，是为了让调用方能区分「快输出」与 ``draw_picture``
    这类真正长耗时工具，分别套不同的兜底等待上限。
    """
    out: List[str] = []
    if not isinstance(output_items, list):
        return out
    for item in output_items:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get("item_type") or "")
        if item_type == "AssistantMessageItem":
            parts = item.get("parts")
            if isinstance(parts, list) and any(
                isinstance(part, dict) and str(part.get("text") or "").strip()
                for part in parts
            ):
                out.append("assistant")
            continue
        if item_type != "FunctionCallItem":
            continue
        call = item.get("tool_call")
        name = str(call.get("func_name") or "").strip() if isinstance(call, dict) else ""
        if name and name.lower() not in {"wait", "schedule"}:
            out.append(name.lower())
    return list(dict.fromkeys(out))


def planner_output_is_active(output_items: Any) -> bool:
    """Planner 已给出待执行工具或发言正文了吗？直到回复实际入账前都算在途。"""
    return bool(planner_output_active_tools(output_items))


def tool_call_is_active(since: float, now: float, timeout: float = PLANNING_TIMEOUT_SECONDS) -> bool:
    """工具调用在既有 planning timeout 窗口内仍未收到后续 planner 响应。"""
    try:
        started = float(since or 0.0)
        current = float(now or 0.0)
        return started > 0.0 and current >= started and (current - started) < float(timeout)
    except (TypeError, ValueError):
        return False


def is_thinking(
    planning_started: float,
    planning_returned: float,
    message_ts: float,
    now: float,
    *,
    grace: float = PLANNING_GRACE_SECONDS,
    timeout: float = PLANNING_TIMEOUT_SECONDS,
    active_tool: bool = False,
    active_tool_timeout: float = PLANNING_TIMEOUT_SECONDS,
) -> bool:
    """她是不是**正在处理**这条消息（含「还没进入规划」那段）。

    ⚠️ **判据为什么改成这样**（2026-12-10 03:29 实测，用户报「Bot 多嘴」）：

    宿主在 planner 发请求**之前**要花很久准备上下文 —— 实测这一轮
    「上下文准备完成: 总耗时=69.91s（……人物画像=69.89s）」⇒ 插件的 planner 钩子
    （``maisaka.planner.before_request``）**直到那一刻才触发** ⇒ 「规划开始」的
    标记比消息进来晚了 **70 秒**。

    ⇒ 旧判据「``planning_started < message_ts`` ⇒ 没在处理」在这 70 秒里**恒成立**
    ⇒ 兜底在 25 秒就判定「对方没被回应」⇒ 插进来催 ⇒ 宿主排了一个 proactive
    任务 ⇒ **正常轮次 + proactive 各出一条**（实测 03:30:50 / 03:30:54 两条回复，
    同一幕 ``seg_1796844572193``）⇒ 同一幅图也生两次 ⇒ 「生图失败」刷了两遍。

    现在的判据（按「这条消息进来之后，她有没有处理完」）：

    - **这一轮还在处理**（``started >= msg_ts`` 且 ``returned < started``）⇒ 她在想，
      上限 ``timeout``（240 秒）—— 与旧语义一致。
      ⚠️ ``started`` 现在由**入站钩子**在消息进门时就记（插件侧）⇒ 宿主那 70 秒的
      上下文准备期也在这个窗口里 ⇒ 不会被误催。
    - **这条消息进来之后，她还没处理完**（``0 < returned < msg_ts``）⇒ 她**还在
      处理**这条消息 ⇒ 不催（这是「入站钩子没赶上」时的兜底判据）。
      上限 ``timeout``（240 秒）：超了就当这轮挂了，兜底照旧能救。
    - **她已经处理完**（``returned >= msg_ts``）⇒ 刚回来 30 秒内算收尾中
      （``grace``），超过就不再算在处理 ⇒ 兜底照旧该催（模型选 ``wait{}`` 的老缺口）。
    - **Bot 可见回复入库**（``active_tool`` 阶段且最近消息尾部变成 self）
      ⇒ 本轮已产生一次可见输出；兜底不再对同一条用户消息重复触发。
    - **完全没有信息**（``started`` 与 ``returned`` 都是 0：消息进来时插件还没起来）
      ⇒ 老行为：不在处理中（照催）。

    ⚠️ 代价（已知）：模型选 ``wait{}`` 时，救援从「消息后 25 秒」变成
    「**规划返回后 30 秒**」（实测约 105 秒）—— 因为规划本身就要等那 70 秒上下文。
    这是「不误催」换来的，宁可晚救不可多嘴。
    """
    started = float(planning_started or 0.0)
    returned = float(planning_returned or 0.0)
    msg_ts = float(message_ts or 0.0)
    now_f = float(now or 0.0)

    if msg_ts <= 0.0:
        return False

    # ① 工具调用已从 planner 输出，但下一次 planner 响应尚未到达。
    #    工具可能长耗时（如 draw_picture）；planner.after_response 只表示模型交出
    #    了工具调用，并不表示整次处理结束。不能因此发 proactive 造成第二次回复。
    if active_tool:
        return tool_call_is_active(started or msg_ts, now_f, active_tool_timeout)

    # ② 规划在飞（必须是**这条消息之后**开始的那次规划）
    if started >= msg_ts and returned < started:
        return (now_f - started) < float(timeout)

    # ③ 这条消息进来之后，规划还没回来（returned 是**上一轮**的返回值）
    #    ⇒ 她还在处理这条消息（含宿主的上下文准备期）
    if 0.0 < returned < msg_ts:
        base = max(started, msg_ts)
        return (now_f - base) < float(timeout)

    # ③ 她想完了：刚回来算收尾，超过宽限就不再算在处理
    if returned >= msg_ts:
        return (now_f - returned) < float(grace)

    # ④ 完全没有规划信息（插件刚重启 / 这条流还没规划过）⇒ 老行为：不在处理中
    return False


def pick_unanswered_ex(
    messages: Any,
    now: float,
    *,
    min_age: float = UNANSWERED_AFTER_SECONDS,
    max_age: float = MAX_AGE_SECONDS,
    planning_started: float = 0.0,
    planning_returned: float = 0.0,
    chase_bot_sender: bool = False,
    active_tool: bool = False,
    active_tool_timeout: float = PLANNING_TIMEOUT_SECONDS,
    plugin_boot_at: float = 0.0,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """同 :func:`pick_unanswered`，但额外返回**没挑中的原因**。

    ★ 2026-12-09 23:31 实测（用户报「麦麦没回复」）发现的回归：
    上一轮加了 :func:`is_thinking` 之后，「她正在处理」和「她已经回应」都返回
    ``None`` ⇒ :func:`guard_once` 一律把触发记录**清空** ⇒ 每经过一次「正在处理」
    计数就归零、``REFIRE_GAP_SECONDS`` 与 ``MAX_FIRES_PER_MESSAGE`` 全部失效。
    实测兜底在 23:32:39 / 23:34:35 / 23:38:05 催了三次，**每次日志都写「第 1 次」**，
    间隔 116 秒 / 210 秒，180 秒的 gap 完全没起作用 ⇒ 兜底变成无上限空转，
    把一次「回复被表情扩展打死」放大成了连废三轮。

    所以调用方必须能区分原因：

    - **该作废记录**（这条流已经不需要追了）：
      ``REASON_NONE`` / ``REASON_ANSWERED`` / ``REASON_TOO_OLD``
    - **该保留记录**（只是这一轮不该催，账不能清）：
      ``REASON_TOO_NEW`` / ``REASON_THINKING``
    """
    if not isinstance(messages, list):
        return None, REASON_NONE

    rows: List[Tuple[float, Dict[str, Any]]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("is_notify"):
            continue
        stamp = _timestamp(message)
        if stamp <= 0.0:
            continue
        rows.append((stamp, message))

    if not rows:
        return None, REASON_NONE

    rows.sort(key=lambda row: row[0])
    stamp, last = rows[-1]

    if is_self_message(last):
        return None, REASON_ANSWERED
    if not chase_bot_sender and _user_id(last).startswith("bot."):
        # Bot↔Bot 私聊：接话节奏由聊天室的投递/阀门管，不在这里催。
        # ★ 2026-12-12 傀儡 Bot：傀儡那条流里说话的是**用户替她开口**的傀儡
        #   （对方该回话）⇒ 由调用方按流传 chase_bot_sender=True 放行。
        return None, REASON_ANSWERED

    age = now - stamp
    if age > max_age:
        return None, REASON_TOO_OLD
    if age < min_age:
        return None, REASON_TOO_NEW
    # 插件刚启动且没有任何规划信息（典型：热重载空窗里进来的消息没被入站钩子记到）
    # ⇒ 保护期内先不当「未应答」催，避免把正在跑的宿主轮次撞成第二遍。
    try:
        boot_at = float(plugin_boot_at or 0.0)
    except (TypeError, ValueError):
        boot_at = 0.0
    if (
        boot_at > 0.0
        and float(planning_started or 0.0) <= 0.0
        and float(planning_returned or 0.0) <= 0.0
        and 0.0 <= (now - boot_at) < BOOT_GRACE_SECONDS
    ):
        _log.debug(
            "[聊天室][未应答] 插件刚启动、无规划记录 ⇒ 保护期内先不催（msg=%s）",
            str(last.get("message_id") or "")[:16],
        )
        return None, REASON_THINKING
    if is_thinking(planning_started, planning_returned, stamp, now,
                   active_tool=active_tool, active_tool_timeout=active_tool_timeout):
        _log.debug(
            "[聊天室][未应答] 她正在处理这条消息 ⇒ 先不催（msg=%s）",
            str(last.get("message_id") or "")[:16],
        )
        return None, REASON_THINKING
    return last, REASON_PENDING


def pick_unanswered(
    messages: Any,
    now: float,
    *,
    min_age: float = UNANSWERED_AFTER_SECONDS,
    max_age: float = MAX_AGE_SECONDS,
    planning_started: float = 0.0,
    planning_returned: float = 0.0,
    chase_bot_sender: bool = False,
    active_tool: bool = False,
    active_tool_timeout: float = PLANNING_TIMEOUT_SECONDS,
    plugin_boot_at: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """从最近消息里挑出「对方最后一条、且还没被回应」的那条。

    没有未应答消息时返回 None。判据：

    - 最后一条是麦麦自己发的 ⇒ 已经回应过（她说完话对方还没接，不是「她没回」）；
    - 最后一条来自另一个 Bot（``bot.`` 前缀）⇒ 接话节奏归聊天室管，不催
      （★ 2026-12-12 傀儡 Bot：傀儡那条流例外 —— 那里说话的是用户替她开口的傀儡，
      对方该回话 ⇒ 调用方传 ``chase_bot_sender=True``）；
    - 最后一条是通知（``is_notify``）⇒ 不算对方在等回复；
    - 年龄不到 ``min_age`` ⇒ 她可能正在想，别催；
    - 年龄超过 ``max_age`` ⇒ 旧账不翻；
    - ★ 2026-12-09：**她正在处理这条消息**（规划在飞 / 刚规划完在收尾）⇒ 别催
      （催了就会说两遍，见 :func:`is_thinking`）。

    ⚠️ 需要知道「没挑中」的**原因**（决定触发记录该不该清空）时，用
    :func:`pick_unanswered_ex`；本函数只是它的薄封装，行为与语义完全一致。
    """
    pending, _reason = pick_unanswered_ex(
        messages, now,
        min_age=min_age, max_age=max_age,
        planning_started=planning_started, planning_returned=planning_returned,
        chase_bot_sender=chase_bot_sender, active_tool=active_tool,
        active_tool_timeout=active_tool_timeout,
        plugin_boot_at=plugin_boot_at,
    )
    return pending


# ---------------------------------------------------------------- 触发节流
def should_fire(
    record: Optional[Dict[str, Any]],
    message_id: str,
    now: float,
    *,
    max_fires: int = MAX_FIRES_PER_MESSAGE,
    gap: float = REFIRE_GAP_SECONDS,
) -> bool:
    """这条未应答消息现在该不该再催一次。"""
    if not isinstance(record, dict):
        return True
    if str(record.get("message_id") or "") != message_id:
        # 换了一条新的未应答消息 ⇒ 重新计数
        return True
    if int(record.get("count") or 0) >= max_fires:
        return False
    if now - float(record.get("last") or 0.0) < gap:
        return False
    return True


def mark_fired(
    record: Optional[Dict[str, Any]], message_id: str, now: float
) -> Dict[str, Any]:
    """记一笔「已催过」。"""
    if isinstance(record, dict) and str(record.get("message_id") or "") == message_id:
        return {
            "message_id": message_id,
            "count": int(record.get("count") or 0) + 1,
            "last": now,
        }
    return {"message_id": message_id, "count": 1, "last": now}


# ---------------------------------------------------------------- 规划态落盘
_PLANNING_TIME_FIELDS = (
    "started", "returned", "active_tool_at", "arrival_at", "planner_started_at",
)
_PLANNING_FLAG_FIELDS = ("planner_seen", "active_tool")


def serialize_planning_state(table: Any) -> Dict[str, Dict[str, Any]]:
    """把插件内存里的 ``_chatroom_planning`` 表转成可写入 JSON 的纯数据。

    ★ 2026-12-24（25 幕私聊双回复事故）：插件热重载会重建整个插件实例，
    内存里的「她正在处理」标记随之清空；重启后兜底把正在进行的那一轮当成
    「没人处理」，25 秒就强制再派一轮 ⇒ 同一条用户消息被回了两遍
    （正常轮 13:48:11 一条 + proactive 13:48:29 一条）。

    只落恢复 :func:`is_thinking` 判据需要的小字段；``slow_log_marks`` 是进程内
    日志去重集合，不落盘（重启后重新计时即可）。没有任何时刻的记录不落盘，
    避免空行让文件无限膨胀。
    """
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(table, dict):
        return out
    for sid, rec in table.items():
        if not isinstance(rec, dict):
            continue
        item: Dict[str, Any] = {}
        for key in _PLANNING_TIME_FIELDS:
            try:
                item[key] = float(rec.get(key) or 0.0)
            except (TypeError, ValueError):
                item[key] = 0.0
        for key in _PLANNING_FLAG_FIELDS:
            item[key] = bool(rec.get(key))
        kinds = rec.get("active_tool_kinds")
        item["active_tool_kinds"] = (
            [str(x) for x in kinds] if isinstance(kinds, (list, tuple, set)) else []
        )
        item["arrival_message_id"] = str(rec.get("arrival_message_id") or "")
        if any(item[key] > 0.0 for key in _PLANNING_TIME_FIELDS):
            out[str(sid)] = item
    return out


def restore_planning_state(raw: Any) -> Dict[str, Dict[str, Any]]:
    """把 :func:`serialize_planning_state` 的落盘数据恢复成内存表形态。

    脏数据逐字段回退零值，不抛异常（状态文件损坏不能把兜底带崩）。
    """
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return out
    for sid, rec in raw.items():
        if not isinstance(rec, dict):
            continue
        item: Dict[str, Any] = {}
        for key in _PLANNING_TIME_FIELDS:
            try:
                item[key] = float(rec.get(key) or 0.0)
            except (TypeError, ValueError):
                item[key] = 0.0
        for key in _PLANNING_FLAG_FIELDS:
            item[key] = bool(rec.get(key))
        kinds = rec.get("active_tool_kinds")
        item["active_tool_kinds"] = (
            [str(x) for x in kinds] if isinstance(kinds, (list, tuple, set)) else []
        )
        item["arrival_message_id"] = str(rec.get("arrival_message_id") or "")
        item["slow_log_marks"] = set()
        out[str(sid)] = item
    return out


# ---------------------------------------------------------------- 一轮巡检
async def guard_once(
    fetch: Callable[..., Awaitable[Any]],
    trigger: Callable[..., Awaitable[Any]],
    session_id: str,
    record: Optional[Dict[str, Any]],
    now: float,
    *,
    min_age: float = UNANSWERED_AFTER_SECONDS,
    max_age: float = MAX_AGE_SECONDS,
    max_fires: int = MAX_FIRES_PER_MESSAGE,
    gap: float = REFIRE_GAP_SECONDS,
    planning_started: float = 0.0,
    planning_returned: float = 0.0,
    chase_bot_sender: bool = False,
    active_tool: bool = False,
    active_tool_timeout: float = PLANNING_TIMEOUT_SECONDS,
    plugin_boot_at: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """巡一条私聊流。返回**新的**触发记录；没触发就原样把 ``record`` 带回来。

    ``fetch`` 签名：``fetch(chat_id=…, hours=…, limit=…, filter_mai=False)``
    ``trigger`` 签名：``trigger(stream_id=…, intent=…, reason=…, priority=…)``
    两者都由调用方注入（真跑时分别是 ``ctx.call_capability`` 与
    ``ctx.maisaka.proactive.trigger``）⇒ 本模块不依赖宿主。

    ⚠️ ``planning_started`` / ``planning_returned``：该流最近一次 planner 的
    「开始 / 返回」时刻（插件的 planner 钩子记）⇒ 用来判断她是否**正在处理**
    这条消息（见 :func:`is_thinking`）。

    ⚠️ ``chase_bot_sender``（2026-12-12 傀儡 Bot）：这条流是**傀儡的** ⇒
    说话的是用户替她开口的傀儡 ⇒ 对方该回话 ⇒ 即使发件人带 ``bot.`` 前缀
    也要追（默认 False = 保持「Bot↔Bot 私聊不催」的老口径）。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return record

    try:
        res = await fetch(
            chat_id=sid, hours=FETCH_HOURS, limit=FETCH_LIMIT, filter_mai=False
        )
    except Exception as exc:  # noqa: BLE001
        _log.debug("[聊天室][未应答] 读最近消息失败（session=%s）：%r", sid[:12], exc)
        return record

    if isinstance(res, list):
        messages: Any = res
    elif isinstance(res, dict):
        messages = res.get("messages")
    else:
        messages = None

    if active_tool and message_list_has_self_reply(messages):
        # Planner 已输出正文/工具后，Bot 的实际消息已进最近消息；原回复轮次已产生
        # 可见输出。若下一步仍需要 proactive（例如只发了图片），由上层业务判据决定，
        # 兜底不应再把同一条用户消息当作完全未回应而重复派发。
        active_tool = False
    pending, reason = pick_unanswered_ex(
        messages, now,
        min_age=min_age, max_age=max_age,
        planning_started=planning_started, planning_returned=planning_returned,
        chase_bot_sender=chase_bot_sender, active_tool=active_tool,
        active_tool_timeout=active_tool_timeout,
        plugin_boot_at=plugin_boot_at,
    )
    if pending is None:
        # ★ 2026-12-09 23:31 回归修复：只有「她已经回应 / 没得追 / 旧账」才作废
        #    计数；「正在处理」和「还没到阈值」必须把 record **原样带回来**
        #    （否则 REFIRE_GAP_SECONDS / MAX_FIRES_PER_MESSAGE 全部失效，
        #    兜底会无上限空转 —— 实测连催三次、每次都写「第 1 次」）。
        if reason in REASONS_DROP_RECORD:
            return None
        return record

    message_id = str(pending.get("message_id") or "").strip()
    if not message_id:
        return record
    if not should_fire(record, message_id, now, max_fires=max_fires, gap=gap):
        return record

    try:
        result = await trigger(
            stream_id=sid,
            intent=TRIGGER_INTENT,
            reason=TRIGGER_REASON,
            priority="high",
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("[聊天室][未应答] 强制再派一轮异常（session=%s）：%r", sid[:12], exc)
        return record

    if not (isinstance(result, dict) and result.get("success")):
        err = result.get("error") if isinstance(result, dict) else repr(result)
        _log.warning("[聊天室][未应答] 强制再派一轮被拒（session=%s）：%s", sid[:12], err)
        return record

    new_record = mark_fired(record, message_id, now)
    _log.warning(
        "[聊天室][未应答] 对方消息未获回应，已强制再派一轮"
        "（session=%s msg=%s 第 %d 次）",
        sid[:12], message_id[:16], new_record["count"],
    )
    return new_record

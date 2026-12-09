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


def is_thinking(
    planning_started: float,
    planning_returned: float,
    message_ts: float,
    now: float,
    *,
    grace: float = PLANNING_GRACE_SECONDS,
    timeout: float = PLANNING_TIMEOUT_SECONDS,
) -> bool:
    """她是不是**正在处理**这条消息（还在规划 / 刚规划完在收尾）。

    ⚠️ **为什么必须有这个判据**（2026-12-09 20:53 实测）：
    兜底原来只看「消息历史里最后一条是不是自己发的」，**看不见她正在规划** ——
    planner 慢到 98 秒时，25 秒后兜底就判定「对方没被回应」⇒ 插进来催
    ⇒ 宿主排了一个 proactive 任务 ⇒ 正常轮次 + proactive 各出一条
    ⇒ **同样的话说了两遍**（用户报的「多嘴」）。

    判据（两个时刻都由插件的 planner 钩子记）：

    - ``planning_started`` < ``message_ts`` ⇒ 这次规划**早于**这条消息 ⇒ 与它无关；
    - ``planning_returned`` < ``planning_started`` ⇒ **规划还没回来** ⇒ 她正在想
      （但超过 ``timeout`` 就当这轮挂了，否则一次 planner 异常会让兜底永久失效）；
    - 规划刚回来（距今 < ``grace``）⇒ replyer 还在收尾 ⇒ 仍算在处理中。
    """
    started = float(planning_started or 0.0)
    msg_ts = float(message_ts or 0.0)
    if started <= 0.0 or started < msg_ts:
        return False
    returned = float(planning_returned or 0.0)
    if returned < started:
        return (float(now or 0.0) - started) < float(timeout)
    return (float(now or 0.0) - returned) < float(grace)


def pick_unanswered_ex(
    messages: Any,
    now: float,
    *,
    min_age: float = UNANSWERED_AFTER_SECONDS,
    max_age: float = MAX_AGE_SECONDS,
    planning_started: float = 0.0,
    planning_returned: float = 0.0,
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
    if _user_id(last).startswith("bot."):
        # Bot↔Bot 私聊：接话节奏由聊天室的投递/阀门管，不在这里催。
        return None, REASON_ANSWERED

    age = now - stamp
    if age > max_age:
        return None, REASON_TOO_OLD
    if age < min_age:
        return None, REASON_TOO_NEW
    if is_thinking(planning_started, planning_returned, stamp, now):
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
) -> Optional[Dict[str, Any]]:
    """从最近消息里挑出「对方最后一条、且还没被回应」的那条。

    没有未应答消息时返回 None。判据：

    - 最后一条是麦麦自己发的 ⇒ 已经回应过（她说完话对方还没接，不是「她没回」）；
    - 最后一条来自另一个 Bot（``bot.`` 前缀）⇒ 接话节奏归聊天室管，不催；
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
) -> Optional[Dict[str, Any]]:
    """巡一条私聊流。返回**新的**触发记录；没触发就原样把 ``record`` 带回来。

    ``fetch`` 签名：``fetch(chat_id=…, hours=…, limit=…, filter_mai=False)``
    ``trigger`` 签名：``trigger(stream_id=…, intent=…, reason=…, priority=…)``
    两者都由调用方注入（真跑时分别是 ``ctx.call_capability`` 与
    ``ctx.maisaka.proactive.trigger``）⇒ 本模块不依赖宿主。

    ⚠️ ``planning_started`` / ``planning_returned``：该流最近一次 planner 的
    「开始 / 返回」时刻（插件的 planner 钩子记）⇒ 用来判断她是否**正在处理**
    这条消息（见 :func:`is_thinking`）。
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

    pending, reason = pick_unanswered_ex(
        messages, now,
        min_age=min_age, max_age=max_age,
        planning_started=planning_started, planning_returned=planning_returned,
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

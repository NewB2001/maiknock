# -*- coding: utf-8 -*-
"""麦麦聊天室 · 聊天流**预热**（让房间/角色一建好就有宿主运行实例）。

**为什么需要**（★ 2026-12-06 用户拍板：「房间刚建、宿主聊天流实例还不存在」
本身就是一个 bug —— 要像私聊那边一样，角色一创建出来就有聊天流，都不用发消息说话）：

宿主的心流**运行实例**（``heartflow_manager.heartflow_chat_list``）是
**第一条消息进流时**才建的。实例不存在时：

- ``frequency.set_adjust`` **空转**（只打一条 warning「无法调整频率，未找到…聊天流」）；
- ``frequency.get_adjust`` **恒读 1.0**（宿主对不存在的流直接返回 1.0）。

⇒ 静默者（未勾选的 Bot）在全新房间里**必然关不上阀** ⇒ 宿主自己的
「静默查看判定」定时器冷不丁放行一次，她当场开口（实测 04:08:46 / 04:08:58）。

**怎么建**：宿主只有三个插件能力会触发 ``get_or_create_heartflow_chat``：

1. ``maisaka.context.append`` —— 只往她的**内存上下文**追加一条内部消息，
   不开口、不烧 token、不进消息库（replyer 侧还会被过滤）⇒ **只用它**；
2. ``maisaka.proactive.trigger`` —— 会真的派一轮思考，可能开口 ⇒ 不用；
3. ``maisaka.reply.generate`` —— 要烧一次 LLM ⇒ 不用。

**幂等**：靠只读的 ``maisaka.context.resolve_image`` **探测实例是否已存在**
（它不创建实例；实例缺失时返回「该聊天流没有现存的 Maisaka 上下文」）。
实例已在就**一条都不注入**，不会每轮往她上下文里堆垃圾。

**预热完立刻关阀**：新实例的默认乘数是 **1.0（开）**，所以必须马上
``frequency.set_adjust 0`` 并 ``frequency.get_adjust`` **回读核实** ——
核实不上只记 warning，绝不谎报「已关上」。

⚠️ **文案口径**（用户 2026-12-06 拍板）：预热文案里**不许出现「聊天室」「房间」**
这类词（会让 Bot 以为自己在网络群聊），一律走「剧情 / 角色扮演」口径。

**纯逻辑**：只吃一个 ``call(name, **args)`` 异步可调用对象（注入）⇒ 可离线单测。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 预热时往她上下文里放的那一句。
#: ⚠️ 不许出现「聊天室」「房间」（用户拍板）—— 见模块 docstring。
WARMUP_TEXT = "（剧情幕间）这一幕的角色已经就位，先按人设待命，暂不发言。"

#: ★ 2026-12-09（用户拍板）：**私聊流**专用的预热文案 —— 去掉「暂不发言」。
#: 起因：私聊里对方发来消息，模型偶尔会选无参数 ``wait{}`` 结束本轮 ⇒ 宿主判
#: ``wait:end`` ⇒ **本轮彻底没有回复**（2026-12-09 06:12 / 07:07 各复现一次）。
#: 「暂不发言」长期挂在私聊上下文里是诱因之一。
#: ⚠️ 群聊**仍用原文案** —— 群聊的沉默是设计内的「不多嘴」，不能动。
#: ⚠️ 私聊仍然要预热（预热是为了把宿主运行实例建出来），只是换一句不带指令的话。
WARMUP_TEXT_PRIVATE = "（剧情幕间）这一幕的角色已经就位。"

#: 这条内部消息的来源标记（宿主侧 source_kind）。
WARMUP_SOURCE_KIND = "maiknock:warmup"

CAP_PROBE = "maisaka.context.resolve_image"
CAP_APPEND = "maisaka.context.append"
CAP_FREQUENCY_SET = "frequency.set_adjust"
CAP_FREQUENCY_GET = "frequency.get_adjust"

#: 宿主在「运行实例不存在」时给 ``maisaka.context.resolve_image`` 的报错文案。
#: ⚠️ 探测就靠这句 substring 判「没有实例」；宿主升级改了文案 ⇒ 探测失准，
#:   兜底仍是阀门 30 秒重试 + 首投「先投后关」（见 talkvalve.py / worker.py）。
NO_RUNTIME_MARK = "没有现存的 Maisaka 上下文"

#: 探测用的假图片引用（只要非空即可；实例在时它会因找不到图片而报别的错）。
_PROBE_SOURCE_ID = "maiknock:warmup-probe"


def _as_float(result: Any) -> Optional[float]:
    """把 ``frequency.get_adjust`` 的返回解成 float（三种形状都认）。

    ⚠️ 与 ``talkvalve.py`` 同一套口径：SDK 可能已解包成 float 本身，
    也可能是 ``{"success":…, "value":…}`` 或再包一层 ``result``。
    """
    if isinstance(result, (int, float)) and not isinstance(result, bool):
        return float(result)
    if not isinstance(result, dict):
        return None
    inner = result
    if "value" not in inner and isinstance(inner.get("result"), dict):
        inner = inner["result"]
    if inner.get("success") is False:
        return None
    try:
        return float(inner.get("value"))
    except (TypeError, ValueError):
        return None


async def has_runtime(call: Callable[..., Awaitable[Any]], session_id: str) -> Optional[bool]:
    """这条流**现在有没有**宿主运行实例。

    True = 有；False = 确认没有；None = 探测不出来（能力没放行 / RPC 抖了）。
    ⚠️ ``maisaka.context.resolve_image`` **不会创建实例** —— 纯只读探测。
    """
    try:
        res = await call(
            CAP_PROBE, stream_id=session_id, source_id=_PROBE_SOURCE_ID, index=0,
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("[聊天室][预热] 探测运行实例失败（session=%s）：%r", str(session_id)[:12], exc)
        return None
    if not isinstance(res, dict):
        return None
    if res.get("success"):
        return True
    error = str(res.get("error") or "")
    if NO_RUNTIME_MARK in error:
        return False
    if not error:
        # 既没成功也没错误文案 ⇒ 探测不出，不能当作「实例在」
        return None
    # 别的错（典型是「找不到图片引用」）⇒ 实例是在的，只是没这张图。
    return True


async def warm_stream(
    call: Callable[..., Awaitable[Any]],
    session_id: str,
    *,
    already_warmed: bool = False,
    text: str = WARMUP_TEXT,
    log: Optional[logging.Logger] = None,
    is_private: bool = False,
) -> Dict[str, Any]:
    """把一条流的运行实例**预热出来**，并立刻把阀门关上并核实。

    返回 ``{"warmed", "skipped", "failed", "valve_closed", "reason"}``：

    - ``skipped``  实例已在（或探测不出但本进程已预热过）⇒ 一条都不注入；
    - ``warmed``   真的注入了预热消息；
    - ``failed``   注入失败（宿主拒绝 / RPC 异常）；
    - ``valve_closed`` 预热后**回读核实**到乘数确实是 0。

    ⚠️ 探测不出（None）时：``already_warmed=True`` ⇒ 跳过（别重复注入）；
       ``already_warmed=False`` ⇒ **照样预热** —— 宁可多注入一条内部消息，
       也不能因为探测失准就永远建不起实例（那正是用户要修的 bug）。
    """
    lg = log or _log
    sid = str(session_id or "").strip()
    out: Dict[str, Any] = {
        "session_id": sid, "warmed": False, "skipped": False,
        "failed": False, "valve_closed": False, "reason": "",
    }
    if not sid:
        out.update(failed=True, reason="缺少 session_id")
        return out

    exists = await has_runtime(call, sid)
    if exists is True:
        out.update(skipped=True, reason="运行实例已在")
        return out
    if exists is None and already_warmed:
        out.update(skipped=True, reason="探测不出实例状态，本进程已预热过")
        return out
    if exists is None:
        lg.warning("[聊天室][预热] 探测不出实例状态，仍按「没有实例」预热（session=%s）", sid[:12])

    # ① 注入一条内部上下文消息 —— 宿主的这个能力内部会 get_or_create_heartflow_chat
    try:
        res = await call(
            CAP_APPEND,
            stream_id=sid,
            segments=[{"type": "text", "data": str(text)}],
            visible_text=str(text),
            replyable=False,          # ⚠️ 绝不能登记成「可回复的用户消息」
            source_kind=WARMUP_SOURCE_KIND,
        )
    except Exception as exc:  # noqa: BLE001
        out.update(failed=True, reason=f"预热注入异常：{exc!r}")
        lg.warning("[聊天室][预热] 注入失败（session=%s）：%r", sid[:12], exc)
        return out
    if not isinstance(res, dict) or not res.get("success"):
        err = str((res or {}).get("error") if isinstance(res, dict) else res)
        out.update(failed=True, reason=f"预热注入被拒：{err}")
        lg.warning("[聊天室][预热] 注入被拒（session=%s）：%s", sid[:12], err)
        return out
    out["warmed"] = True

    # ② 新实例默认乘数 1.0（开）⇒ 立刻关阀并**回读核实**
    # ★ R-02（2027-01-01 体检）：宿主 `frequency.get_adjust` 对**非群聊会话**固定返回 1.0
    #   （宿主 `plugin_runtime/capabilities/data.py` 的 `_get_frequency_adjust_value`：
    #   `if heartflow_chat is None or not is_group_session: return 1.0`）⇒ 私聊流
    #   set 后回读永远是 1.0，旧实现每次预热/补关都打「关阀均未核实」warning，全是误报。
    #   私聊仍尝试 set 一次（若宿主落实 adjust 可生效），但**不回读、不告警、不补关**。
    if is_private:
        try:
            await call(CAP_FREQUENCY_SET, chat_id=sid, value=0.0)
        except Exception as exc:  # noqa: BLE001
            lg.debug("[聊天室][预热] 私聊关阀下发异常（忽略）：%r", exc)
        out["valve_closed"] = None   # None = 私聊不适用回读核实（非失败）
        return out
    # 2026-12-25 D-09：宿主心流实例异步建立，首次 set 可能空转、get 恒读 1.0 ⇒ 最多重试 3 次（每次隔 3s）。
    actual = None
    max_attempts = 3
    for attempt in range(max_attempts):
        try:
            await call(CAP_FREQUENCY_SET, chat_id=sid, value=0.0)
            actual = _as_float(await call(CAP_FREQUENCY_GET, chat_id=sid))
        except Exception as exc:  # noqa: BLE001
            actual = None
            lg.warning("[聊天室][预热] 关阀异常（session=%s）：%r", sid[:12], exc)
        if actual is not None and abs(actual - 0.0) < 1e-9:
            out["valve_closed"] = True
            lg.info("[聊天室][预热] 已建好运行实例并关阀核实（session=%s，第%d次）", sid[:12], attempt + 1)
            break
        if attempt < max_attempts - 1:
            try:
                await asyncio.sleep(3.0)
            except Exception:  # noqa: BLE001
                break
    if not out["valve_closed"]:
        lg.warning(
            "[聊天室][预热] 实例已建好，%d 次关阀均未核实（读回=%s，session=%s）",
            max_attempts, actual, sid[:12],
        )
    return out


async def recheck_valve_closed(
    call: Callable[..., Awaitable[Any]], session_id: str,
) -> bool:
    """★ R-02（2026-12-31）：预热关阀未核实后的补关——再下发一次并回读核实。

    只做一次 set + get；调度/等待由调用方（service 的后台补关任务）负责。
    返回 True = 读回乘数为 0（本次补关成功，可出队）。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return False
    try:
        await call(CAP_FREQUENCY_SET, chat_id=sid, value=0.0)
        actual = _as_float(await call(CAP_FREQUENCY_GET, chat_id=sid))
    except Exception as exc:  # noqa: BLE001
        _log.warning("[聊天室][预热] 补关阀异常（session=%s）：%r", sid[:12], exc)
        return False
    return actual is not None and abs(actual - 0.0) < 1e-9

# -*- coding: utf-8 -*-
"""麦麦聊天室 · 媒体（生图）失败的**页面顶部通知**（纯逻辑，可离线单测）。

**背景（2026-12-09 实测）**：私聊里「图片」开关已开，但图没出来。
翻宿主日志才发现生图**确实触发了**，失败在下游「绘卷」插件的**提示词优化**这一步：

    09:16:37 [API] 开始优化提示词，backend=comfyui
    09:17:22 [MaiKnock][媒体开关] 生图失败：… 'error': '提示词优化失败:
               [E_TIMEOUT] 请求 cap.call 超时 (45000ms)'
    09:17:42 LLM请求总耗时: 64.3      ← 辅助 LLM 其实回来了，只是超过绘卷的 45 秒上限

⇒ 绘卷把**整次生图取消**了 ⇒ 聊天窗口里什么都没发生，用户只能自己去翻日志。

**这里做什么**：插件把这类失败**写进共享账本**（meta 表，两台实例共用一份
``chatroom.db`` ⇒ 哪个实例失败、哪个实例开页面都能看到），页面每 8 秒的
``errors`` 轮询顺带把它带回来 ⇒ 显示到**聊天窗口顶部通知栏**（群聊 / 私聊各一个）。

⚠️ **只做「把失败说清楚」**：不重试、不降级、不改下游插件的行为 ——
下游怎么修是用户的事（改配置 or 改插件），插件只负责**别让失败静悄悄**。
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, Optional

#: 共享账本 ``meta`` 表里的键（两台实例共用一份 chatroom.db）
META_KEY = "media_notice"

#: 提示的最长有效期（秒）：过期就当没有 ⇒ 页面重载后不会翻出陈年旧错。
TTL_SECONDS = 600.0

#: 审核失败的用户可见短句（用户 2026-12-17 拍板：不要长篇解释）
IMAGE_AUDIT_BUBBLE = "图片生成失败，下游审核判定画面违规！"

#: 作用域：私聊线程 / 虚拟群房间
SCOPE_PRIVATE = "private"
SCOPE_ROOM = "room"


def build_notice(
    text: str,
    *,
    scope: str = SCOPE_PRIVATE,
    session_id: str = "",
    bot_id: str = "",
    detail: str = "",
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """造一条通知。``id`` 用毫秒时间戳 ⇒ 同一条不会被重复展示。

    ⚠️ **``text`` 是通知栏里那一行**（标题行只有一行位置，长了会被省略号切掉）；
    ``detail`` 是**完整说明**，页面挂在 ``title`` 上 ⇒ 鼠标悬停才看得到。
    """
    ts = float(now if now is not None else time.time())
    scope_value = SCOPE_PRIVATE if str(scope) == SCOPE_PRIVATE else SCOPE_ROOM
    notice = {
        "id": str(int(ts * 1000)),
        "ts": ts,
        "text": str(text or ""),
        "scope": scope_value,
        "session_id": str(session_id or ""),
        "bot_id": str(bot_id or ""),
    }
    detail_value = str(detail or "").strip()
    if detail_value:
        notice["detail"] = detail_value
    return notice


def dumps(notice: Dict[str, Any]) -> str:
    """序列化成能塞进 meta 表的一行文本。"""
    return json.dumps(notice, ensure_ascii=False)


def loads(raw: str, *, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """从 meta 表读回通知；**过期或坏数据一律返回 None**（页面就当没有）。"""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        notice = json.loads(text)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(notice, dict):
        return None
    if not str(notice.get("text") or "").strip():
        return None
    try:
        ts = float(notice.get("ts") or 0.0)
    except (TypeError, ValueError):
        return None
    current = float(now if now is not None else time.time())
    if ts <= 0.0 or (current - ts) > TTL_SECONDS:
        return None      # 过期（含账本里残留的旧数据）
    notice.setdefault("id", str(int(ts * 1000)))
    notice.setdefault("scope", SCOPE_PRIVATE)
    return notice


def _classify_failure(error: Any) -> str:
    """把下游的失败原文归成几类（``queued`` / ``timeout`` / ``optimizer`` / ``other`` / ``empty``）。"""
    raw = str(error or "").strip()
    if not raw:
        return "empty"
    # ★ 2026-12-10：排队不是失败（绘卷随后会产出图）⇒ 单独归类，文案不给「失败」前缀。
    upper = raw.upper()
    if ("[QUEUED]" in upper
            or ("QUEUED" in upper and ("排队" in raw or "队列" in raw))
            or "已有画图任务在排队" in raw or "已有任务在排队" in raw):
        return "queued"
    if "cap.call 超时" in raw or "E_TIMEOUT" in raw:
        return "timeout"
    if "提示词优化失败" in raw:
        return "optimizer"
    # ★ 2026-12-17：绘卷/ComfyUI 的内容审核节点（RHAuditException: Porn 等）
    #   拒绝画面 ⇒ 图确实生成不了，但必须说清楚是「审核」而不是「服务挂了」。
    if (
        "RHAUDITEXCEPTION" in upper
        or "AUDITEXCEPTION" in upper
        or ("AUDIT" in upper and any(k in upper for k in ("PORN", "NSFW", "VIOLATION")))
        or "内容审核" in raw
        or ("审核" in raw and any(k in raw for k in ("违规", "不通过", "拒绝")))
    ):
        return "audit"
    return "other"


def _is_send_failure(raw: str) -> bool:
    """「图已经生成了、但没发出去」——不是生图失败，别套「生图失败：」的前缀。"""
    return str(raw or "").startswith("发图失败")


def describe_image_failure(error: Any) -> str:
    """把绘卷返回的失败整理成一句人能看懂的话（**完整版**，挂在通知栏的悬停提示上）。

    ⚠️ 只描述**现象 + 去哪儿调**，不猜原因：
    辅助 LLM 超时是这一类失败里最常见的（绘卷 ``basic.llm_timeout_seconds`` 默认 45 秒）。
    """
    raw = str(error or "").strip()
    kind = _classify_failure(raw)
    if kind == "empty":
        return "生图失败：下游生图插件没有给出原因"
    if kind == "queued":
        return "生图排队中：已有画图任务在处理，图片稍后会到，不用重试"
    if kind == "timeout":
        return (
            "生图失败：下游生图插件的辅助 LLM（提示词优化）超时"
            "——它会因此取消整次生图。可调大该插件 basic.llm_timeout_seconds，"
            "或把辅助任务换成更快的模型"
        )
    if kind == "optimizer":
        return (
            "生图失败：下游生图插件的提示词优化没成功，它已取消本次生图"
            "（可在该插件日志里看具体原因）"
        )
    if kind == "audit":
        return (
            "生图失败：下游内容审核节点拒绝了本幕画面（" + raw[:120] + "）。"
            "插件不替你改提示词绕审核；可调整剧情/用词，"
            "或在绘图插件里换工作流/审核节点"
        )
    if _is_send_failure(raw):
        return raw[:200]
    return "生图失败：" + raw[:160]


def describe_image_failure_brief(error: Any) -> str:
    """**通知栏里那一行**（标题行只有一行位置，长文本会被省略号切掉）。

    ⚠️ 2026-12-09 实测：完整版 86 个字，栏里只放得下约 55 个字 ⇒ 恰恰把
    「可调大 basic.llm_timeout_seconds」这个**可操作提示**切掉了。
    ⇒ 栏内只留结论 + 去处，完整说明走 ``title``（鼠标悬停可见）。
    """
    raw = str(error or "").strip()
    kind = _classify_failure(raw)
    if kind == "empty":
        return "生图失败：下游生图插件没有给出原因"
    if kind == "queued":
        return "生图排队中，图片稍后到"
    if kind == "timeout":
        return "生图失败：辅助 LLM 超时，已取消本次生图（可调大 basic.llm_timeout_seconds）"
    if kind == "optimizer":
        return "生图失败：提示词优化没成功，已取消本次生图"
    if kind == "audit":
        return IMAGE_AUDIT_BUBBLE
    if _is_send_failure(raw):
        return raw[:60]
    return "生图失败：" + raw[:40]


def is_audit_failure(error: Any) -> bool:
    """下游内容审核拒绝画面（RHAuditException: Porn 等）。"""
    return _classify_failure(error) == "audit"


def describe_image_failure_bubble(error: Any) -> str:
    """聊天流里那句失败提示的**原因段**（不带「生图失败：」前缀）。

    审核失败按用户拍板用固定短句；其它失败沿用通知栏的精简文案。
    """
    if is_audit_failure(error):
        return IMAGE_AUDIT_BUBBLE
    brief = describe_image_failure_brief(error)
    prefix = "生图失败："
    return brief[len(prefix):] if brief.startswith(prefix) else brief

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
import re
import time
from typing import Any, Dict, Optional

#: 共享账本 ``meta`` 表里的键（两台实例共用一份 chatroom.db）
META_KEY = "media_notice"

#: 提示的最长有效期（秒）：过期就当没有 ⇒ 页面重载后不会翻出陈年旧错。
TTL_SECONDS = 600.0

#: 审核失败的用户可见短句（用户 2026-12-17 拍板：不要长篇解释）
IMAGE_AUDIT_BUBBLE = "图片生成失败，下游审核判定画面违规！"

#: ★ 2026-12-23：生图模型配置类失败 ⇒ 聊天流气泡里的短句（说清是什么 + 去哪儿改）
CONFIG_FAILURE_BUBBLES = {
    "config_workflow_format": "生图模型配置有误：工作流不是 API 格式（请在 ComfyUI 用「导出（API）」重新导出）",
    "config_workflow_missing": "生图模型配置有误：找不到工作流文件，请检查控制台「图片」里的模型配置",
    "config_credential": "生图模型配置有误：模型缺少 API 密钥或请求地址，请到控制台「图片」补全",
    "config_model": "生图模型配置有误：这个 Bot 没有可用的生图模型，请到控制台「图片」配置",
    "config_connect": "连不上绘图服务：请确认 ComfyUI 已启动且模型里的地址端口正确",
    # ★ 2026-12-26：解密预检失败单独归类 —— 连不上的是**本地解密模型（ComfyUI）**，
    #   线上生图模型（RunningHub）没有报错、也没被调用；不能混进上面的「连不上绘图服务」。
    "decrypt_local": "本地解密模型（ComfyUI）没连上：线上生图模型没有报错、这次也还没被调用；请先启动本地 ComfyUI",
    "decrypt_other": "本地解密模型配置不完整：请到控制台「图片 → 解密模型」检查配置",
    # ★ 2026-12-27：绘图服务执行工作流失败 —— 不给用户看「节点 UNETLoader FileNotFoundError」这种原文。
    #   典型场景：本地 ComfyUI 导出的工作流配到了线上服务（或反过来），工作流要用的模型在所选服务里找不到。
    "model_missing": "绘图服务那边缺这个模型文件：工作流要用的模型在所选服务里找不到，多半是「服务来源」和工作流不配套，请到控制台「图片 → 模型配置」检查",
    "workflow_failed": "绘图服务执行工作流时出错了，多半是「服务来源」和工作流文件不配套，请到控制台「图片 → 模型配置」检查",
}

#: ★ 2026-12-27：从 ComfyUI 报错原文里抠出缺失的模型文件名
#: （例：Model in folder 'unet' with filename 'Diving-Anima_v9.0.safetensors' not found.）
_MISSING_MODEL_RE = re.compile(r"filename\s+'([^']+)'\s+not found", re.IGNORECASE)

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
    # ★ 2026-12-10：排队不是失败（旧版绘卷随后会产出图）⇒ 单独归类，文案不给「失败」前缀。
    # ★ 2026-12-27：内置生图下排队超时不会补发（滞留任务会被删掉）⇒ 文案改为如实说「没排上队、未生成」，
    #   由上层发气泡告知用户，不再静默。
    upper = raw.upper()
    if ("[QUEUED]" in upper
            or ("QUEUED" in upper and ("排队" in raw or "队列" in raw))
            or "已有画图任务在排队" in raw or "已有任务在排队" in raw):
        return "queued"
    if "cap.call 超时" in raw or "E_TIMEOUT" in raw:
        return "timeout"
    if "提示词优化失败" in raw:
        # ★ 2026-12-28：模型把输出额度（max_tokens）全花在「思考」上、正文为空（或纯空响应）
        #   ⇒ 单独归一类，文案要说清「是模型额度被思考吃光，不是你写的描述有问题」。
        if (
            "正文为空" in raw or "返回空响应" in raw or "只返回了思考" in raw
            or "没有给出正文" in raw or "max_tokens" in raw or "最大输出" in raw
        ):
            return "optimizer_empty"
        return "optimizer"
    # ★ 2026-12-26：解密预检失败（加密工作流在调用线上模型前先探测本地解密 ComfyUI）
    #   必须与「线上 / 绘图服务连不上」分开 —— 否则文案看着像线上模型不可用。
    if "解密环节失败" in raw:
        if ("连不上本地绘图服务" in raw or "连不上绘图服务" in raw
                or "无法连接绘图服务" in raw or "本地 ComfyUI 响应异常" in raw
                or "Connection refused" in raw or "ConnectionRefusedError" in raw
                or "URLError" in raw):
            return "decrypt_local"
        return "decrypt_other"
    # ★ 2026-12-23：环境/配置类失败（生图模型配错）——必须说人话并指出去哪儿改，
    #   不能让用户对着「生图失败：绘图失败:…」猜，更不能静默。
    if "不是 API 格式" in raw or "class_type" in raw:
        return "config_workflow_format"
    if "工作流文件不存在" in raw or "未配置工作流文件名" in raw:
        return "config_workflow_missing"
    if ("缺少 API 密钥" in raw or "缺少本地 ComfyUI 请求地址" in raw
            or "请为此模型填写" in raw):
        return "config_credential"
    if ("不存在或配置无效" in raw or "未配置生图模型" in raw
            or "没有配置生图模型" in raw or "模型不存在" in raw):
        return "config_model"
    if ("连不上绘图服务" in raw or "连不上本地绘图服务" in raw or "无法连接绘图服务" in raw
            or "Connection refused" in raw or "ConnectionRefusedError" in raw):
        return "config_connect"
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
    # ★ 2026-12-27：ComfyUI 执行到「加载模型」节点报文件找不到（UNETLoader / LoRA 等）⇒
    #   单独归类说人话，不能把「节点 UNETLoader FileNotFoundError…」这种原文丢给用户。
    #   注意必须排在 audit 之后：审核失败的原文里也带「ComfyUI 任务执行失败」。
    if (
        ("FileNotFoundError" in raw and ("Model in folder" in raw or "not found" in raw.lower()))
        or ("No such file or directory" in raw and "safetensors" in raw.lower())
    ):
        return "model_missing"
    # ★ 2026-12-27：其余「ComfyUI 任务执行失败」也不把节点名 / 异常类名暴露给用户。
    if "ComfyUI 任务执行失败" in raw:
        return "workflow_failed"
    return "other"


def _is_send_failure(raw: str) -> bool:
    """「图已经生成了、但没发出去」——不是生图失败，别套「生图失败：」的前缀。"""
    return str(raw or "").startswith("发图失败")


def describe_image_failure(error: Any) -> str:
    """把绘卷返回的失败整理成一句人能看懂的话（**完整版**，挂在通知栏的悬停提示上）。

    ⚠️ 只描述**现象 + 去哪儿调**，不猜原因：
    辅助 LLM 超时是这一类失败里最常见的（绘卷 ``basic.llm_timeout_seconds`` 默认 60 秒）。
    """
    raw = str(error or "").strip()
    kind = _classify_failure(raw)
    if kind == "empty":
        return "生图失败：下游生图插件没有给出原因"
    if kind == "queued":
        return (
            "生图排队超时：绘图队列正忙，本次在出图等待上限内没排上队，图片没有生成。"
            "文字回复已照常发出；稍后再发一句消息即可重试"
        )
    if kind == "timeout":
        return (
            "生图失败：下游生图插件的辅助 LLM（提示词优化）超时"
            "——它会因此取消整次生图。可调大该插件 basic.llm_timeout_seconds，"
            "或把辅助任务换成更快的模型"
        )
    if kind == "optimizer_empty":
        return (
            "生图失败：提示词优化时模型把输出额度（max_tokens）全花在「思考」上，"
            "导致最终提示词没写出来，本次生图取消。文字回复已照常发出"
        )
    if kind == "optimizer":
        return (
            "生图失败：下游生图插件的提示词优化没成功，它已取消本次生图"
            "（可在该插件日志里看具体原因）"
        )
    if kind == "config_workflow_format":
        return (
            "生图模型配置有误：这个模型的工作流文件是 ComfyUI 画布格式（不是 API 格式），"
            "无法提交生成。请在 ComfyUI 里打开该工作流，用「导出（API）」重新导出并覆盖原文件"
        )
    if kind == "config_workflow_missing":
        return (
            "生图模型配置有误：模型指定的工作流文件不存在或没填。"
            "请到控制台「图片 → 生图模型使用情况」检查该模型的工作流文件名"
        )
    if kind == "config_credential":
        return (
            "生图模型配置有误：模型缺少 API 密钥，或本地 ComfyUI 请求地址没填。"
            "请到控制台「图片 → 生图模型使用情况」补全该模型配置"
        )
    if kind == "config_model":
        return (
            "生图模型配置有误：这个 Bot 没有可用的生图模型（还没配置，或配置的模型卡片已删除）。"
            "请到控制台「图片 → 生图模型使用情况」为它选择模型"
        )
    if kind == "decrypt_local":
        return (
            "解密预检失败：本次用的是加密工作流，插件在调用线上生图模型之前先连接"
            "本地解密模型（本地 ComfyUI）做解密预检，现在连不上本地服务，所以这次没走到"
            "线上生成。线上 RunningHub 生图模型可用、没有报错。请先启动本地 ComfyUI，"
            "或在控制台「图片 → 解密模型」检查请求地址和端口"
        )
    if kind == "decrypt_other":
        return (
            "解密预检失败：" + raw[:160] +
            "。请到控制台「图片 → 解密模型」检查配置（线上生图模型没有报错）"
        )
    if kind == "config_connect":
        return (
            "连不上绘图服务：请确认本地 ComfyUI 已启动、模型里填的请求地址和端口正确"
            "（或 RunningHub 的网络 / 代理可用）"
        )
    if kind == "model_missing":
        match = _MISSING_MODEL_RE.search(raw)
        name = f"（{match.group(1)}）" if match else ""
        return (
            "生图模型配置有误：工作流要用的模型文件" + name + "在所选绘图服务里找不到。"
            "多半是「服务来源」和工作流不配套——本地 ComfyUI 导出的工作流配了线上服务，"
            "或线上工作流配到了本地。请到控制台「图片 → 模型配置」检查该模型的服务来源和工作流文件"
        )
    if kind == "workflow_failed":
        return (
            "生图失败：绘图服务执行工作流时出错了。"
            "多半是「服务来源」和工作流文件不配套，或工作流里用到的模型 / 节点在所选服务里没有；"
            "请到控制台「图片 → 模型配置」检查（具体报错见日志）"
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
        return "绘图队列正忙，排队超时（图片未生成）"
    if kind == "timeout":
        return "生图失败：辅助 LLM 超时，已取消本次生图（可调大 basic.llm_timeout_seconds）"
    if kind == "optimizer_empty":
        return "生图失败：提示词优化时模型把输出额度全花在思考上，最终提示词没写出来"
    if kind == "optimizer":
        return "生图失败：提示词优化没成功，已取消本次生图"
    if kind == "config_workflow_format":
        return "生图配置有误：工作流不是 API 格式，请用「导出（API）」重新导出"
    if kind == "config_workflow_missing":
        return "生图配置有误：找不到工作流文件，请检查模型配置"
    if kind == "config_credential":
        return "生图配置有误：模型缺少 API 密钥或请求地址"
    if kind == "config_model":
        return "生图配置有误：该 Bot 没有可用的生图模型"
    if kind == "decrypt_local":
        return "本地解密模型没连上（线上生图模型未调用），请先启动本地 ComfyUI"
    if kind == "decrypt_other":
        return "解密模型配置不完整，请检查「图片 → 解密模型」"
    if kind == "config_connect":
        return "连不上绘图服务：请确认 ComfyUI 已启动且地址正确"
    if kind == "model_missing":
        return "生图配置有误：工作流要用的模型在所选服务里找不到（服务来源和工作流不配套）"
    if kind == "workflow_failed":
        return "生图失败：绘图服务执行工作流出错，请检查模型配置"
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

    ★ 2026-12-24：统一由 ``_chatroom_send_media_failure`` 拼成
    「⚠️ 图片这次没出来：{原因}。{操作提示}」；审核失败只给一句原因，不堆解释
    （完整短句 ``IMAGE_AUDIT_BUBBLE`` 仍留给顶部通知栏用）。
    """
    if is_audit_failure(error):
        return "下游审核判定画面违规"
    kind = _classify_failure(error)
    if kind in CONFIG_FAILURE_BUBBLES:
        return CONFIG_FAILURE_BUBBLES[kind]
    if kind == "optimizer_empty":
        # ★ 2026-12-28：说清是模型把输出额度耗在思考上，而不是「提示词优化没成功」这种含糊话。
        return "提示词优化时模型把输出额度全花在思考上，导致最终提示词没写出来"
    if kind == "queued":
        # 2026-12-27：内置生图下排队超时不会补发，文案必须说清「这次没排上队」，
        # 不能再沿用旧版「稍后到」的说法误导用户干等。
        return "绘图队列正忙，等到时限也没排上队"
    brief = describe_image_failure_brief(error)
    prefix = "生图失败："
    return brief[len(prefix):] if brief.startswith(prefix) else brief


def image_failure_retry_tip(error: Any) -> str:
    """聊天流失败气泡末尾的「下一步能做什么」（按失败类型给最贴切的说法）。

    ★ 2026-12-28：``optimizer_empty`` 没有用户可操作的入口，尾句直接留空
    （气泡只保留原因，不说模型/额度等开发者事项）。
    """
    if _classify_failure(error) == "optimizer_empty":
        return ""
    return "文字回复已照常发出，改完再发一句就能重试。"

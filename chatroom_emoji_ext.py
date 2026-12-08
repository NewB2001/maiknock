# -*- coding: utf-8 -*-
"""麦麦聊天室 · 表情包「被动技能」回复扩展（2026-11-30）。

**要解决的问题**：passive_replyer 模式下宿主把 `reply` 工具整个隐藏
（`src/maisaka/builtin_tool/__init__.py:190-191`），而 `attach_emoji` 参数挂在
reply 工具上 ⇒ Planner 看不到表情包能力，`tool_search("表情包")` 也搜不到
（表情包不通过 deferred tool 通道暴露）⇒ 它在发言指导里写「我发不出去」，
Replyer 照抄、补充器也不配 emoji ⇒ 用户明明准备了 66 张素材，麦麦却总说没有。

**为什么不改宿主/补丁 2**：宿主有正式的 `reply_extension` 组件通道——
补充器把已注册的扩展列进「当前可用的插件回复能力」，模型通过
`plugin_options` 按完整名称选择。这是被动能力：模型在**任何**觉得该发表情的
语境都可能选用，不是关键词触发。且不动宿主源码、不动补丁 2（补丁 2 剥的是
补充器的工具调用，与本扩展的 plugin_options 编排无关）、不动分段守卫。

**概率控制**：扩展的 description 明确「仅在情绪明显、确实贴合时可选，
不要每句都发」；宿主补充器 prompt 本身也有「不要为了丰富内容强行发表情」的
克制条款 ⇒ 自然频率，不是 100%。

**处理阶段**：只在 `before_send` 工作——`prepare` 返回空（不注入正文要求）。
收到补充器已编好的 messages，在末尾插入一条 emoji 消息段；表情图由
`emoji.get_by_description` 按模型给的情绪/画面从用户素材库里挑。
"""
from __future__ import annotations

import base64
import logging
from typing import Any, Dict, List, Optional

from maibot_sdk import ReplyExtension

_log = logging.getLogger("plugin.maiknock.webui_companion")

EXT_DESCRIPTION = (
    "这是聊天室可用的回复能力，不是需要通过 tool_search 查找的工具，"
    "也不依赖 reply 或 attach_emoji 工具。想发表情包时，在发言指导中"
    "写明使用 maiknock.webui_companion.chatroom_emoji，并给出 emotion 或 content。"
    "当你表达的情绪很明显、或画面确实适合用表情回应时"
    "（开心、撒娇、害羞、惊讶、安慰等）可选；仅在贴合时选用，"
    "不要每句话都发，不要为了热闹强行加。"
    "不要说“我没有表情包功能”“发不出去”。"
    "填写你想表达的情绪或想要的画面，插件会从你的表情库里挑一张最贴切的。"
    "同一轮回复只发一张表情包：已经选用本扩展时，不要再在 parts 里写 emoji 节点"
    "（那会另外单发一条表情气泡，和正文里的表情重复）。"
)

# 参数 schema：只给语义描述，不暴露素材编号（让模型像用「被动技能」一样用）
PARAMETERS = {
    "type": "object",
    "properties": {
        "emotion": {
            "type": "string",
            "minLength": 1,
            "maxLength": 80,
            "description": "想表达的情绪或语气，如「开心地撒娇」「不好意思地笑」。",
        },
        "content": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
            "description": "想要的画面内容，如「一只害羞的小兔子」。与 emotion 至少填一个。",
        },
    },
    "anyOf": [{"required": ["emotion"]}, {"required": ["content"]}],
    "additionalProperties": False,
}


def _segment_types(message: Dict[str, Any]) -> List[str]:
    """取一条消息里所有消息段的类型。"""
    segments = message.get("segments")
    if not isinstance(segments, list):
        return []
    return [str(seg.get("type") or "") for seg in segments if isinstance(seg, dict)]


def _has_body(message: Dict[str, Any]) -> bool:
    """这条消息里除表情以外还有没有别的内容（文字/语音/图片/@ 等）。"""
    return any(kind != "emoji" for kind in _segment_types(message))


def _last_body_message_index(messages: List[Dict[str, Any]]) -> Optional[int]:
    """最后一条「带正文」的消息下标；整组都是纯表情时返回 None。"""
    for index in range(len(messages) - 1, -1, -1):
        if _has_body(messages[index]):
            return index
    return None


def _drop_standalone_emoji_messages(
    messages: List[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], int]:
    """正文已带表情时，把「整条只有表情」的消息整条去掉。

    返回 (保留的消息, 丢掉的条数)。正文没带表情时原样返回（不误伤
    宿主正常单发的表情气泡）。
    """
    body_has_emoji = any(
        _has_body(msg) and "emoji" in _segment_types(msg) for msg in messages
    )
    if not body_has_emoji:
        return messages, 0
    kept = [msg for msg in messages if _has_body(msg)]
    return kept, len(messages) - len(kept)


class ChatroomEmojiExtension:
    """通过混入类挂到 MaiKnockPlugin（宿主用 dir(instance) 收集组件）。"""

    @ReplyExtension(
        name="chatroom_emoji",
        description=EXT_DESCRIPTION,
        parameters=PARAMETERS,
        platforms=["webui"],
        timeout_ms=15000,
    )
    async def reply_extension_chatroom_emoji(self, **kwargs: Any) -> Dict[str, Any]:
        """扩展处理器：prepare 空操作；before_send 在消息末尾插入表情段。"""
        phase = str(kwargs.get("phase") or "")
        if phase != "before_send":
            return {}
        parameters = kwargs.get("parameters") or {}
        emotion = str(parameters.get("emotion") or "").strip()
        content = str(parameters.get("content") or "").strip()
        if not emotion and not content:
            return {}
        messages = kwargs.get("messages")
        if not isinstance(messages, list) or not messages:
            return {}

        # 走宿主现成的表情检索能力（用户 66 张素材就在里面）
        # 2026-12-02：把 emotion + content 两个维度都传过去。宿主已改走语义匹配，
        # 支持「情绪+画面」双维度取平均；只传一个会白白丢掉一半检索线索。
        # description 保留为老参数名兜底（兼容尚未打宿主补丁的环境）。
        try:
            result = await self.ctx.call_capability(
                "emoji.get_by_description",
                description=emotion or content,
                emotion=emotion,
                content=content,
            )
        except Exception as exc:  # noqa: BLE001 - 扩展失败不能拖垮整条回复
            _log.warning("[聊天室][表情扩展] 检索失败：%r", exc)
            return {}
        # 2026-12-02：兼容两种返回形态 —— SDK 会按 _CAPABILITY_RESULT_KEYS
        # 自动解包成裸 payload {"base64", "description", "emotion"}；老通道
        # 仍可能返回 {"success": true, "emoji": {...}}。两种都接受。
        # 日志只打结构摘要，绝不把 base64 写进去（一张图几十万字符）。
        if not isinstance(result, dict) or not result:
            _log.warning(
                "[聊天室][表情扩展] 检索返回异常：空结果或非 dict（%s）",
                type(result).__name__,
            )
            return {}
        emoji: Any = result
        if "success" in result or "emoji" in result:
            if not result.get("success", True):
                _log.warning(
                    "[聊天室][表情扩展] 检索失败：%s",
                    str(result.get("message") or result.get("error") or "")[:120],
                )
                return {}
            wrapped = result.get("emoji")
            emoji = wrapped if isinstance(wrapped, dict) else {}
        if not isinstance(emoji, dict) or not emoji.get("base64"):
            _log.info(
                "[聊天室][表情扩展] 没找到贴合的表情，本次不附加（返回键：%s）",
                ",".join(sorted(str(k) for k in emoji.keys()))
                if isinstance(emoji, dict)
                else type(emoji).__name__,
            )
            return {}
        encoded = str(emoji.get("base64") or "")
        if not encoded:
            return {}
        # 校验 base64，坏数据宁可不发（宿主 validate_reply_messages 会整条拒绝）
        try:
            base64.b64decode(encoded, validate=True)
        except Exception:  # noqa: BLE001
            _log.warning("[聊天室][表情扩展] 表情 base64 无效，跳过")
            return {}

        description = str(emoji.get("description") or "表情包").strip()
        segment = {
            "type": "emoji",
            "data": f"[表情包: {description}]",
            "binary_data_base64": encoded,
        }
        new_messages: List[Dict[str, Any]] = [
            dict(msg) for msg in messages if isinstance(msg, dict)
        ]
        if not new_messages:
            return {}
        # ⚠️ 2026-12-08：表情只能挂到「带正文的消息」上。
        #    宿主补充器会把 parts 里的 emoji 节点展开成**独立一条消息**，
        #    如果照旧追加到最后一条，就会变成「表情气泡里又套一个表情」。
        target_index = _last_body_message_index(new_messages)
        if target_index is None:
            _log.info("[聊天室][表情扩展] 本轮没有带正文的消息，不附加表情")
            return {}
        target = new_messages[target_index]
        segments = target.get("segments")
        if not isinstance(segments, list):
            return {}
        target["segments"] = list(segments) + [segment]
        _log.info("[聊天室][表情扩展] 已附加表情：%s", description[:30])

        # ⚠️ 2026-12-08 去重：正文气泡已经带表情时，宿主补充器另外单发的那条
        #    表情气泡就是赘述 —— 同一份编排里挑了两条表情，用户只要一条。
        kept, dropped = _drop_standalone_emoji_messages(new_messages)
        if dropped:
            _log.info(
                "[聊天室][表情扩展] 正文已带表情，丢弃 %d 条独立表情气泡（避免重复）",
                dropped,
            )
        return {"messages": kept if kept else new_messages}

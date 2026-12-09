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

import asyncio
import base64
import hashlib
import logging
import os
import time
from typing import Any, Dict, List, Optional

from maibot_sdk import ReplyExtension

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: ★ 2026-12-09 23:31 实测（用户报「麦麦在聊天室没回复」）：
#:
#:     23:32:11  replyer 生成完整回复（正文正常）
#:     23:32:14  本扩展发起 emoji 检索 → tokenhub-embedding 被上游 429 限流
#:     23:32:16  宿主 embedding 层退避，间隔拉到 106 秒
#:     23:32:29  **扩展 15 秒硬超时** ⇒ 宿主判「插件回复扩展处理失败」
#:               ⇒ ``reply`` 工具整条失败（src/maisaka/builtin_tool/reply.py:840
#:                  走 build_failure_result）⇒ **正文和语音全部作废**
#:     循环 6 / 7 / 8 连废三轮，直到 23:38:09 才投递成功（晚 6 分 13 秒）
#:
#: 根因是**超时预算结构性倒挂**：
#:     本扩展声明的 ``timeout_ms=15000``  <  RPC 层 cap.call 默认 30000ms
#:     <  embedding 硬超时 60000ms（429 后实测单次 81s / 178s / 202s）
#:
#: ⇒ 下面那个 ``except Exception → return {}`` **永远执行不到**：宿主在 15 秒时
#:   就把协程砍了，插件没有机会降级。注释里「扩展失败不能拖垮整条回复」在
#:   超时路径上是**假的**。
#:
#: ★ 修复：**插件必须保证自己在 timeout_ms 之内返回**。
#:   ① 走 SDK 原生的 ``timeout_ms``（RPC 层自己超时，不留悬挂协程）；
#:   ② 外面再套一层 ``asyncio.wait_for`` 兜底（RPC 超时机制万一不生效，
#:      也不允许拖过 15 秒 —— 代价是整条回复作废，太贵）；
#:   ③ 一次失败就**熔断**，冷却期内不再发起检索（429 之后宿主自己退避到
#:      106 秒，再撞一次纯属白等，还可能连带把后续回复一起拖死）。
#:   三条合起来的效果：上游限流时麦麦**只是不带表情**，文字一定发得出去。

#: 表情检索的 RPC 超时（毫秒）与外层兜底超时（秒）。
#: 6 秒远低于宿主给本扩展的 15000ms 上限，留足余量给 base64 校验与消息组装。
EMOJI_LOOKUP_TIMEOUT_MS = 6000
EMOJI_LOOKUP_HARD_TIMEOUT = 8.0

#: 熔断冷却（秒）。上游限流是账号级配额问题，短时间不会自己好；
#: 冷却期内直接跳过检索，避免每轮白等 6 秒。
EMOJI_BREAKER_COOLDOWN = 600.0

#: 进程内熔断状态。⚠️ 两个 runner 进程各有一份，不跨进程共享 ——
#: 最坏情况是两边各撞一次 6 秒，不会再打死回复（不值得为它引入文件共享）。
_BREAKER_UNTIL = 0.0


def _breaker_open(now: Optional[float] = None) -> bool:
    """熔断器现在是不是开着（冷却期内）。"""
    stamp = time.time() if now is None else float(now)
    return stamp < _BREAKER_UNTIL


def _trip_breaker(now: Optional[float] = None) -> None:
    """记一次失败 ⇒ 冷却 ``EMOJI_BREAKER_COOLDOWN`` 秒。"""
    global _BREAKER_UNTIL
    stamp = time.time() if now is None else float(now)
    _BREAKER_UNTIL = stamp + EMOJI_BREAKER_COOLDOWN


def _reset_breaker() -> None:
    """清空熔断状态（单测用）。"""
    global _BREAKER_UNTIL
    _BREAKER_UNTIL = 0.0

#: 2026-12-09：表情包发送概率（默认 25%）。
#: 聊天历史里每条自己的回复都带 `[表情包: 标签]` 图注 ⇒ 模型照抄，补充器
#: 15/15 轮都点选本扩展（实测 94% 回复带图）⇒ 这里加一道**硬闸门**，不依赖
#: 模型自觉。改 `config.toml` 的 [chatroom] emoji_probability，或环境变量
#: MAIKNOCK_EMOJI_PROBABILITY（0~1）覆盖。
DEFAULT_EMOJI_PROBABILITY = 0.25


def _emoji_probability() -> float:
    """读概率配置：环境变量 > config.toml > 默认 0.25；坏值回退默认。"""
    raw = os.environ.get("MAIKNOCK_EMOJI_PROBABILITY")
    if raw is None:
        try:
            import tomllib

            path = os.path.join(os.path.dirname(__file__), "config.toml")
            with open(path, "rb") as fh:
                cfg = tomllib.load(fh)
            raw = str((cfg.get("chatroom") or {}).get("emoji_probability", ""))
        except Exception:  # noqa: BLE001 - 配置坏了不能让表情功能整体失效
            raw = ""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = DEFAULT_EMOJI_PROBABILITY
    return value if 0.0 <= value <= 1.0 else DEFAULT_EMOJI_PROBABILITY


def _emoji_roll(emotion: str, content: str) -> bool:
    """按情绪/画面文本做稳定判定：同一轮多个 Bot 实例得到同一结果。

    不用 random.random()——日志实测每轮 before_send 被两个实例各调一次，
    独立掷骰会把 25% 变成约 44%。取 emotion+content 的哈希当随机源，
    相同输入恒定通过/不通过；不同轮次情绪描述不同 ⇒ 分布仍是随机的。
    """
    if not emotion and not content:
        return False
    probability = _emoji_probability()
    if probability <= 0.0:
        return False
    if probability >= 1.0:
        return True
    digest = hashlib.sha256(f"{emotion}\x00{content}".encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
    return bucket < probability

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
        """扩展处理器入口。

        ★ 2026-12-09：最外层兜底 —— 宿主对「回复扩展抛异常」的处理是**整条
        ``reply`` 工具失败**（``src/maisaka/builtin_tool/reply.py:840``），不是
        「忽略扩展继续发」。所以这里任何异常都不许外抛，宁可这一轮不发表情。
        """
        try:
            return await self._chatroom_emoji_handle(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 表情绝不能拖垮整条回复
            _log.warning("[聊天室][表情扩展] 处理异常，本轮不附加：%r", exc)
            return {}

    async def _chatroom_emoji_handle(self, **kwargs: Any) -> Dict[str, Any]:
        """扩展处理器的实际逻辑（prepare 空操作；before_send 在消息末尾插入表情段）。"""
        phase = str(kwargs.get("phase") or "")
        if phase != "before_send":
            return {}
        parameters = kwargs.get("parameters") or {}
        emotion = str(parameters.get("emotion") or "").strip()
        content = str(parameters.get("content") or "").strip()
        if not emotion and not content:
            return {}
        # 2026-12-09 硬闸门：概率不过就不查图、不附加（同一轮两实例判定一致）。
        if not _emoji_roll(emotion, content):
            _log.info(
                "[聊天室][表情扩展] 概率闸门未通过（%d%%），本轮不附加：%s",
                round(_emoji_probability() * 100), (emotion or content)[:40],
            )
            return {}
        messages = kwargs.get("messages")
        if not isinstance(messages, list) or not messages:
            return {}

        # ★ 2026-12-09：熔断短路 —— 上游刚限流过，冷却期内直接不查。
        #    不加这道的话，429 之后每一轮都要白等 6 秒，且会持续给限流计数器添砖。
        if _breaker_open():
            _log.info(
                "[聊天室][表情扩展] 熔断冷却中（至 %.0f 秒后），本轮不检索：%s",
                max(0.0, _BREAKER_UNTIL - time.time()),
                (emotion or content)[:40],
            )
            return {}

        # 走宿主现成的表情检索能力（用户 66 张素材就在里面）
        # 2026-12-02：把 emotion + content 两个维度都传过去。宿主已改走语义匹配，
        # 支持「情绪+画面」双维度取平均；只传一个会白白丢掉一半检索线索。
        # description 保留为老参数名兜底（兼容尚未打宿主补丁的环境）。
        #
        # ★ 2026-12-09：timeout_ms 走 SDK 原生参数（RPC 层自己超时，不留悬挂
        #    协程）；外面再套 wait_for 兜底，保证**无论如何都在 15 秒内返回**。
        try:
            result = await asyncio.wait_for(
                self.ctx.call_capability(
                    "emoji.get_by_description",
                    timeout_ms=EMOJI_LOOKUP_TIMEOUT_MS,
                    description=emotion or content,
                    emotion=emotion,
                    content=content,
                ),
                timeout=EMOJI_LOOKUP_HARD_TIMEOUT,
            )
        except asyncio.TimeoutError:
            _trip_breaker()
            _log.warning(
                "[聊天室][表情扩展] 检索超时（硬上限 %.1f 秒）⇒ 熔断 %.0f 秒，本轮不附加",
                EMOJI_LOOKUP_HARD_TIMEOUT, EMOJI_BREAKER_COOLDOWN,
            )
            return {}
        except Exception as exc:  # noqa: BLE001 - 扩展失败不能拖垮整条回复
            _trip_breaker()
            _log.warning(
                "[聊天室][表情扩展] 检索失败（%r）⇒ 熔断 %.0f 秒，本轮不附加",
                exc, EMOJI_BREAKER_COOLDOWN,
            )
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

# -*- coding: utf-8 -*-
"""麦麦聊天室 · 回读（把 Bot 的回复收进共享账本）。

**问题**：S5 只做了「递话」，麦麦回的话留在它**自己实例的库**里
⇒ 聊天室的页面上看不到回复（只有 WebUI 聊天页能看到）。

**解法**：每个 Bot 的插件实例**读自己的群流**（`message.get_recent`），
认出「哪些是 Bot 的回复」，写进**共享账本** ⇒ 中控汇总后渲染到时间线。

**分工**（跟「各 Bot 自报接入状态 / 错误」同构）：
- **每个 Bot 只读自己群流的副本**（各 Bot 的群流本来就是独立的副本，见 08 §3.3）
  ⇒ 一号读到的只有一号自己的回复，二号读到的只有二号的 ⇒ **天然不重复**
- 写进共享账本 ⇒ 中控（一号）把两边的都显示出来

**宿主能力的几个坑（都踩过）**：
1. SDK 的 ``ctx.message.get_recent(chat_id, limit)`` **不暴露 ``hours``**
   ⇒ 必须直连 ``ctx.call_capability("message.get_recent", chat_id=…, limit=…, hours=…)``；
2. ``hours`` 每次都要显式给（默认 24.0），跨天-span 的剧情读不到；
3. ``limit`` 要给足（SDK 默认 10）；
4. ``filter_mai`` **必须 False** —— 过滤掉麦麦自己的发言就认不出她的回复了；
5. 发言人字段是 ``message_info.user_info.user_id`` / ``user_nickname``
   （**不是** ``nickname`` / ``user_name`` ⇒ 按错键名取会**恒取不到**）；
6. 正文用 ``processed_plain_text``（别去解析 ``raw_message``）。

**纯逻辑部分**（认人、归属、去重）与宿主调用分离 ⇒ 可离线单测。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .identity import (
    session_id_for_group, session_id_for_private, virtual_group_id,
)

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 我方角色的账号前缀（`user.<member_id>`）⇒ 用它区分「谁说的话」
USER_ACCOUNT_PREFIX = "user."

#: Bot 的账号前缀（`bot.<bot_id>`）
BOT_ACCOUNT_PREFIX = "bot."

#: 旧版本将其他 Bot 的台词作为 `peer.<bot_id>` 消息回灌到群流。
#: 保留前缀识别以兼容历史数据，但新版不再创建此类回灌投递。
PEER_ACCOUNT_PREFIX = "peer."

#: ⚠️ **宿主给「Bot 自己发的消息」用的账号是字面量 ``self``**（不是 ``bot.<id>``）
#:    —— 实测（2026-11-26）：一号在群里的回复 ``user_id='self'``、``account_id='self'``、
#:    ``user_nickname='日向雏田'``。只按 ``bot.`` 前缀判会把 Bot 的回复全当"其它"丢掉。
HOST_SELF_ACCOUNT = "self"

#: ⚠️ 剥引用时"无条件认可"的最短长度（2026-11-29）。
#:    ``reply_quote_candidates`` 会把房间最近消息都列为候选，短台词
#:    （如「我爱你」）会把回复「我爱你。」误剥成「。」⇒ 显示成空壳气泡。
#:    真正的引用壳（接力前缀、被引长段原文）都远长于此阈值。
#:    ★ 2026-12-05：短于此阈值的候选不再一律丢弃 —— 宿主「回复」样式里
#:    被引原文可能只有几个字（实测「我不爱吃拉面了」7 字）。这种短引用
#:    只在「被引原文 + 空白 + 新正文」这个宿主拼接口径下才认（见
#:    strip_quoted_prefix），既接住短引用，又不误伤「我爱你。」这类重复发言。
MIN_QUOTE_PREFIX_LEN = 12

#: 剧情时间变更时插件投给 Planner 的**中性种子**（机制占位，不是 Bot 台词）。
#: ⚠️ 2026-12-05：宿主「回复」样式会把被引的种子拼进 processed_plain_text，
#:    变成「（剧情时间已更新） + 空格 + 真台词」（实测 07:55:41）。
#:    种子被 collector 主动跳过、不进账本 ⇒ reply_quote_candidates 里没有它
#:    ⇒ strip_quoted_prefix 无从剥起 ⇒ 种子残留在账本 content 开头。
SEED_MESSAGE = "（剧情时间已更新）"


def strip_seed_prefix(text: str) -> str:
    """剥掉正文开头的「中性种子 + 空白」，只留真正的台词。

    - ``（剧情时间已更新）``（剥完为空）⇒ 返回 ``""``，poll() 整条跳过；
    - ``（剧情时间已更新） 【他一直在等…】…`` ⇒ 返回 ``【他一直在等…】…``；
    - 不以种子开头 ⇒ 原样返回（不误伤正常台词）。

    ⚠️ 必须有**空白边界**才认：「（剧情时间已更新啦）」这类正常台词不误剥。
    ⚠️ 剥掉的种子**不写进 message.quote** —— 它是机制占位，不是她引用的话，
       前端不该为它画灰色引用块。
    """
    text = str(text or "")
    if not text.startswith(SEED_MESSAGE):
        return text
    rest = text[len(SEED_MESSAGE):]
    if rest[:1] and not rest[:1].isspace():
        return text
    return rest.strip()


def classify_message(message: Dict[str, Any]) -> Tuple[str, str, str]:
    """认一条消息 ⇒ (类别, 账号, 昵称)。

    类别：
    - ``bot``    —— 本 Bot 的回复（``self`` / 账号以 ``bot.`` 开头）
    - ``user``  —— 我方角色（账号以 ``user.`` 开头）
    - ``peer``  —— **别的 Bot 的台词**（账号以 ``peer.`` 开头，广播来的历史消息）
    - ``other`` —— 其它（旁白、未知来源）
    """
    info = message.get("message_info") if isinstance(message.get("message_info"), dict) else {}
    user = info.get("user_info") if isinstance(info.get("user_info"), dict) else {}
    account = str(user.get("user_id") or "")
    nickname = str(user.get("user_nickname") or user.get("user_cardname") or "")
    if account == HOST_SELF_ACCOUNT or account.startswith(BOT_ACCOUNT_PREFIX):
        return "bot", account, nickname
    if account.startswith(USER_ACCOUNT_PREFIX):
        return "user", account, nickname
    if account.startswith(PEER_ACCOUNT_PREFIX):
        return "peer", account, nickname
    return "other", account, nickname


def message_text(message: Dict[str, Any]) -> str:
    """取消息正文。

    ⚠️ 用 ``processed_plain_text``（宿主算好的纯文本）；
    实在没有才退回 ``raw_message`` 里的文本段。
    """
    text = message.get("processed_plain_text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    raw = message.get("raw_message")
    if isinstance(raw, dict):
        data = raw.get("data")
        if isinstance(data, str):
            return data.strip()
    return ""


def image_mime_of_base64(encoded: str) -> str:
    """按 base64 头几个字符识别图片格式（webp/png/jpeg/gif）。"""
    if encoded.startswith("UklGR"):        # "RIFF" base64 ⇒ WebP
        return "image/webp"
    if encoded.startswith("iVBOR"):        # PNG
        return "image/png"
    if encoded.startswith("/9j/"):         # JPEG
        return "image/jpeg"
    if encoded.startswith("R0lGOD"):       # GIF
        return "image/gif"
    return "image/webp"                    # 兜底：宿主缩略图默认 webp


def _emoji_uri_by_hash(
    image_hash: str, instance_root: Optional[Path] = None
) -> Optional[str]:
    """用宿主消息段里的 hash 回查图片库，把表情包原文件读成 data URI（2026-12-02）。

    宿主序列化 emoji 段时，只有组件内存里还留着二进制才会带
    ``binary_data_base64``；reply_extension 新发的表情常常跟正文合成
    **同一条普通消息**（``is_emoji=0``），二进制已被清空、只剩 hash。
    这时按 hash 去宿主 ``data/MaiBot.db`` 的 ``images`` 表查 ``full_path``，
    读原文件补齐 —— 跟 ``voice_data_uri()`` 用 hash 找语音是同一个套路。

    只读打开（``mode=ro``），绝不写宿主库；查不到就返回 None（文字兜底）。
    """
    if not image_hash or not instance_root:
        return None
    try:
        root = Path(instance_root)
        db_path: Optional[Path] = None
        # 调用方可能把插件数据目录当实例根传进来（同 voice_data_uri 的坑），
        # 往上最多 3 层找 data/MaiBot.db，也避免越过本实例读到别人的库。
        for candidate in (root, *root.parents[:3]):
            probe = candidate / "data" / "MaiBot.db"
            if probe.is_file():
                db_path = probe
                break
        if db_path is None:
            return None
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT full_path FROM images WHERE image_hash = ? LIMIT 1",
                (image_hash,),
            ).fetchone()
        finally:
            conn.close()
        if not row or not row[0]:
            _log.info(
                "[聊天室][表情回读] hash=%s 在宿主图片库没找到，本次只留文字",
                image_hash[:8],
            )
            return None
        rel = str(row[0])
        path = Path(rel)
        if not path.is_absolute():
            path = db_path.parent.parent / rel
        if not path.is_file():
            _log.info(
                "[聊天室][表情回读] hash=%s 的文件不存在：%s",
                image_hash[:8], path,
            )
            return None
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        if not encoded:
            return None
        _log.info("[聊天室][表情回读] hash=%s 已从宿主图片库补齐", image_hash[:8])
        return f"data:{image_mime_of_base64(encoded)};base64,{encoded}"
    except (OSError, sqlite3.Error, ValueError) as exc:
        _log.debug(
            "[聊天室][表情回读] hash=%s 读取失败：%s", image_hash[:8], exc
        )
        return None


def emoji_data_uri(
    message: Dict[str, Any], instance_root: Optional[Path] = None
) -> Optional[str]:
    """从宿主消息里提取**表情包或图片**的 data URI（2026-11-28 / 12-02 修）。

    ⚠️ 2026-12-02：不再要求 ``is_emoji=1`` / ``is_picture=1`` —— 插件
    reply_extension 附加的表情包会跟正文合成**同一条普通消息**
    （实测 ``is_emoji=0``），旧门控直接 return None ⇒ 图永远进不了账本。
    改成只看 ``raw_message`` 里有没有 emoji/image 段。

    段里优先用 ``binary_data_base64``；只有 hash 时走 ``_emoji_uri_by_hash``
    回宿主图片库找原文件。返回 ``data:image/<type>;base64,...``；
    没有图片数据 ⇒ None（文字兜底）。
    """
    raw = message.get("raw_message")
    if not isinstance(raw, list):
        return None
    component = next(
        (
            c for c in raw
            if isinstance(c, dict) and c.get("type") in ("emoji", "image")
        ),
        None,
    )
    if component is None:
        return None
    encoded = component.get("binary_data_base64")
    if isinstance(encoded, str) and encoded:
        return f"data:{image_mime_of_base64(encoded)};base64,{encoded}"
    return _emoji_uri_by_hash(str(component.get("hash") or ""), instance_root)


def voice_data_uri(message: Dict[str, Any], instance_root: Optional[Path] = None) -> Optional[str]:
    """从宿主消息里提取**语音音频**的 data URI（2026-11-28）。

    麦麦用 reply_voice 工具发语音 ⇒ raw_message 里有
    ``{"type":"voice", "hash":"...", "data":"[语音: 文字]", "binary_data_base64":"..."}``。
    宿主处理时可能清空 binary_data（跟表情包同款）⇒ 这时用 hash 去
    ``<实例根>/data/voices/<hash>.*`` 找原件（collector 的 instance_root）。

    返回 ``data:audio/<type>;base64,...``；没有音频 ⇒ None（只留文字兜底）。
    """
    raw = message.get("raw_message")
    if not isinstance(raw, list):
        return None
    voice = next(
        (c for c in raw if isinstance(c, dict) and c.get("type") == "voice"), None
    )
    if voice is None:
        return None
    encoded = voice.get("binary_data_base64")
    if isinstance(encoded, str) and encoded:
        # 识别音频格式（mp3/wav/ogg/m4a）
        if encoded.startswith("SUQz"):        # "ID3" ⇒ MP3
            mime = "audio/mpeg"
        elif encoded.startswith("UklGR"):     # RIFF ⇒ WAV
            mime = "audio/wav"
        elif encoded.startswith("T2dnSw"):    # "OggS" ⇒ OGG
            mime = "audio/ogg"
        else:
            mime = "audio/mpeg"              # 兜底MP3（MaiBot TTS 默认输出）
        return f"data:{mime};base64,{encoded}"
    # 二进制被清空 ⇒ 用 hash 去实例根找文件
    voice_hash = str(voice.get("hash") or "")
    if voice_hash and instance_root:
        try:
            # ⚠️ 调用方可能把**插件数据目录**（<实例根>/data/plugins/<id>）当实例根
            #    传进来（2026-11-29 真机踩坑 ⇒ 语音只剩文字）。从给定根往上最多
            #    找 3 层 ``data/voices``；限制层数也避免越过本实例目录读到别人的。
            root = Path(instance_root)
            voice_dir: Optional[Path] = None
            for candidate in (root, *root.parents[:3]):
                probe = candidate / "data" / "voices"
                if probe.is_dir():
                    voice_dir = probe
                    break
            if voice_dir is None:
                return None
            for path in voice_dir.iterdir():
                if path.is_file() and path.name.startswith(voice_hash):
                    data = path.read_bytes()
                    if not data:
                        return None
                    suffix = path.suffix.lower()
                    mime = {
                        ".mp3": "audio/mpeg", ".wav": "audio/wav",
                        ".ogg": "audio/ogg", ".m4a": "audio/mp4",
                    }.get(suffix, "audio/mpeg")
                    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        except OSError:
            pass
    return None


def voice_component_text(message: Dict[str, Any]) -> str:
    """取语音组件**自带的文字**（TTS 语音的 data 就是台词本身）。

    语音消息可能没有 ``processed_plain_text`` ⇒ 用组件 data 兜底，
    不然语音消息会因正文为空被整条跳过。
    """
    raw = message.get("raw_message")
    if not isinstance(raw, list):
        return ""
    for component in raw:
        if isinstance(component, dict) and component.get("type") == "voice":
            data = component.get("data")
            if isinstance(data, str) and data.strip():
                return data.strip()
    return ""


def message_time(message: Dict[str, Any]) -> str:
    """取消息时刻（``YYYY-MM-DD HH:MM:SS``）。

    ⚠️ 宿主给的 ``timestamp`` 是**秒级浮点的字符串**（``message_utils.py:431``），
    这里转成本地时间的可读格式。
    """
    raw = message.get("timestamp")
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(raw)))
    except (TypeError, ValueError):
        return str(raw or "")


class ReplyCollector:
    """回读器：把自己群流里的 Bot 回复收进共享账本。"""

    def __init__(
        self,
        ctx: Any,
        ledger: Any,
        bot_id: str,
        *,
        sessions: Optional[Dict[str, str]] = None,
        hours: float = 6.0,
        limit: int = 100,
        log: Optional[logging.Logger] = None,
        instance_root: Optional[Path] = None,
        offset_provider: Optional[Any] = None,
    ) -> None:
        self._ctx = ctx
        self._ledger = ledger
        self._bot_id = str(bot_id)
        #: 实例根（语音二进制被清空时按 hash 去 data/voices 找原件）
        self._instance_root = Path(instance_root) if instance_root else None
        #: 取「当前 Bot 剧情偏移」的回调（2026-12-04）：兜底幕创建时冻结当时的日期
        self._offset_provider = offset_provider
        #: {session_id: room_id} —— 哪些群流要采
        self._sessions = dict(sessions or {})
        self._hours = float(hours)
        self._limit = int(limit)
        self._log = log or _log
        self._seen: set = set()
        self._collected = 0
        #: 「有没有插件→宿主的 RPC 正在飞」——
        #: 组件调用（宿主→插件）要等它清零，避免**两个方向抢同一条 IPC 通道**。
        #:
        #: ⚠️ **组件调用与本回读器跑在同一个 Runner loop 上**（都是
        #:    ``asyncio.run()`` 里的协程），所以这个 Event 是**可以**跨协程等待的
        #:    —— 不是「跨 loop 等不到」那种坑。
        self.rpc_idle = asyncio.Event()
        self.rpc_idle.set()
        #: 文本回复（还没带语音）收下后，多盯几秒的会话 {session_id: (room_id, 截止时间)}。
        #: TTS 语音与文本是同一条回复拆成的两条消息，语音那条晚几十毫秒才到；
        #: 文本一收下就停读 ⇒ 语音被漏采，直到下一条消息触发重读才补上（还因
        #: 300s 同文窗过期变成重复气泡，2026-12-01 实测）。见 poll() 门槛。
        self._voice_pending: Dict[str, tuple] = {}

    def _bot_member_ids(self) -> List[str]:
        """这个 Bot 在账本里的所有 member_id（名义 id 可能不是 bot_<bot_id>，要反查）。"""
        found = self._ledger.find_member_by_bot_id(self._bot_id)
        return [found] if found else []

    @property
    def collected_count(self) -> int:
        """已收进账本的回复条数。"""
        return self._collected

    def set_sessions(self, sessions: Dict[str, str]) -> None:
        """更新要采的群流（房间会增删 ⇒ 要能变）。"""
        self._sessions = dict(sessions or {})

    async def _fetch(self, session_id: str) -> List[Dict[str, Any]]:
        """读一条群流的最近消息（**直连能力**，绕开 SDK 那层不带 hours 的封装）。

        ⚠️ **必须带超时**（实测 2026-11-26：一次 get_recent 卡了 114 秒才返回，
        期间整个回读循环被拖住 ⇒ 回复迟迟进不了账本）。超时就放弃这一轮，
        下一轮（2 秒后）再来 —— 反正消息还在宿主库里，丢不了。
        """
        self.rpc_idle.clear()
        try:
            result = await asyncio.wait_for(
                self._ctx.call_capability(
                    "message.get_recent",
                    chat_id=session_id,
                    limit=self._limit,
                    hours=self._hours,
                    filter_mai=False,   # ⚠️ 必须 False：过滤掉麦麦就认不出她的回复了
                    # ⚠️ 表情包要带图片二进制（2026-11-28）：否则 processed_plain_text
                    #    只有「[表情包: 害羞,萌系]」这种情感标签，聊天室显示不出图。
                    include_binary_data=True,
                ),
                timeout=15.0,
            )
        except asyncio.TimeoutError:
            self._log.warning(
                "[聊天室] 回读 %s：宿主 15 秒没响应，本轮放弃（下一轮再取）", session_id[:12]
            )
            return []
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 回读失败（session=%s）：%r", session_id[:12], exc)
            return []
        finally:
            self.rpc_idle.set()
        if isinstance(result, dict):
            messages = result.get("messages")
            return messages if isinstance(messages, list) else []
        return result if isinstance(result, list) else []

    @staticmethod
    def strip_quoted_prefix(text: str, quotes: List[str]) -> tuple:
        """剥掉回复消息开头的**被引原文**，返回 ``(新正文, 被引原文)``。

        陷阱 27：``processed_plain_text`` = 被引原文 + 空格 + 新正文 ——
        聊天流里引用是壳，账本里是拼在一起的。
        ⇒ 用「她可能引用的原文」做**最长前缀匹配**剥离，只留新正文，
        **同时把剥掉的原文返回**（2026-11-27 用户要引用提示：存进 message.quote，
        前端气泡上显示「回复了哪句」，不再像以前那样直接丢掉）。
        匹配不上就不动（宁可不剥也不能误伤正文），被引原文返回空串。

        ★ 2026-12-05 短引用补丁：短台词（< ``MIN_QUOTE_PREFIX_LEN``）不再
        一律不剥。宿主的「回复」样式里，被引原文可能只有几字（实测
        「我不爱吃拉面了」），宿主拼接口径仍是「被引原文 + 空白 + 新正文」，
        所以短候选**只有后面紧跟空白**才认 —— 这样短引用能剥掉，而
        「我爱你。」这种同文重复发言（后跟句号、且剥完会是空壳）依旧不误伤。
        """
        text = str(text or "")
        best = ""
        for quote in quotes or []:
            q = str(quote or "")
            if not q or not text.startswith(q):
                continue
            if len(q) < MIN_QUOTE_PREFIX_LEN:
                # 短候选必须有明确的「引用壳边界」才认：宿主拼接口径是
                # 「被引原文 + 空白 + 新正文」，有些路径直接接角色正文
                # （以【 / （ 开头）；「我爱你。」后跟句号 ⇒ 不认。
                tail = text[len(q):len(q) + 1]
                if not (tail.isspace() or tail in ("【", "（", "[", "「")):
                    continue
            if len(q) > len(best):
                best = q
        if best:
            remainder = text[len(best):].strip()
            if remainder:
                return remainder, best.strip()
            # ⚠️ 正文和被引原文完全相同（或剥完只剩空白）⇒ 不是引用壳，
            #    是**重复发言**（2026-11-29 实测：同一句测试词隔 20 分钟再发，
            #    被上一轮的同文消息整条剥空 ⇒ 消息彻底丢失）。原样保留。
        return text, ""

    def _member_id_for(self, account: str) -> str:
        """发言人的成员 id（要能与成员登记表对上，页面才能认出人）。

        - ``self`` ⇒ 是**本 Bot** ⇒ 用它在登记表里的 member_id
        - ``bot.<bot_id>`` ⇒ 按 bot_id 反查
        - 查不到 ⇒ 退回 ``bot_<bot_id>`` 形式（不至于认不出人）
        """
        if account == HOST_SELF_ACCOUNT:
            found = self._ledger.find_member_by_bot_id(self._bot_id)
            return found or f"bot_{self._bot_id}"
        if "." in account:
            bot_id = account.split(".", 1)[-1]
            found = self._ledger.find_member_by_bot_id(bot_id)
            return found or f"bot_{bot_id}"
        return account

    async def poll(self) -> int:
        """采一轮。返回新收进账本的条数。"""
        if self._ledger is None:
            return 0
        # ⚠️⚠️ **没有待收的投递 ⇒ 不去读群流**。
        #    没有投递就不可能有新回复 ⇒ 这一轮根本不用发「插件→宿主」的 RPC。
        #    这把 RPC 量降了约九成 ⇒ 组件调用与回读撞同一条 IPC 通道的概率大幅下降
        #    （实测：回读每 5 秒一次时，宿主调插件经常 10 秒超时）。
        try:
            pending = await self._ledger.run(
                self._ledger.pending_collect_targets, self._bot_id
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查待收投递失败：%r", exc)
            return 0
        # ⚠️ **宽限期**（㉛，2026-11-27 实测）：Bot 思考可以远超 150 秒（回复器
        #    实测一轮 218 秒）——超时一标、门槛一关，她**迟到的回复就永远
        #    进不了时间线**。⇒ 超时后 30 分钟内的单仍算「要盯着的流」，
        #    迟到的回复照常入账（归属匹配不看状态，自动挂回正确的段）。
        try:
            grace = await self._ledger.run(
                self._ledger.recent_collect_targets, self._bot_id
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查宽限期投递失败：%r", exc)
            grace = []
        if not pending and not grace:
            # 清掉已过期的「多盯」会话（voice_pending）。既没有待收投递、也没有
            # 多盯会话 ⇒ 不读群流（省 RPC + 防串流的硬门槛）。
            now = time.time()
            self._voice_pending = {
                sid: entry
                for sid, entry in self._voice_pending.items()
                if entry[1] > now
            }
            if not self._voice_pending:
                # ⚠️ 2026-11-30 曾试图加「裸图后多盯 90 秒」，结果门槛一开就把
                #    6 小时内的老消息全翻出来、错配到别的幕/别的聊天流 ⇒ 已回滚。
                #    这里的 30 秒例外只盯「刚收下文本回复」的那条流，且 message_id
                #    去重兜底，不会把老消息重写进账本。
                return 0
        # ⚠️ 活跃投递是本轮回读的最终依据：不能只依赖 room 表构造的 session map。
        #    私聊不建 room 表；群聊房间若被删/恢复滞后也可能暂时不在 map 中。
        #    两类都从待收投递直接派生 session，避免「Bot 已思考并回复、时间线却漏采」。
        sessions = dict(self._sessions)
        for row in list(pending) + list(grace):
            room_id = str(row.get("room_id") or "")
            group_id = str(row.get("group_id") or "")
            is_private = not group_id and room_id.startswith("private_")
            if is_private:
                # 私聊专属流：md5(webui_<发言人账号>_private)
                account = str(row.get("sender_account") or "")
                if not account:
                    continue
                sid = session_id_for_private(account)
            else:
                # 群聊流：优先使用投递快照里的 group_id；老/不完整投递则由 room_id 兜底。
                if not group_id:
                    if not room_id:
                        continue
                    group_id = virtual_group_id(room_id)
                sid = session_id_for_group(group_id)
            if room_id:
                sessions.setdefault(sid, room_id)
        # 多盯会话（文本回复后 30 秒内还要接着读这条流，接住晚到的语音）
        for sid, entry in list(self._voice_pending.items()):
            sessions.setdefault(sid, entry[0])
        collected = 0
        for session_id, room_id in list(sessions.items()):
            fetched = await self._fetch(session_id)
            # ⚠️ 回读每 2 秒一轮、门槛开着时会对**所有房间**都打这条日志
            #    （实测 2 条/2 秒、几千条/小时，把控制台刷爆）。真正的新回复
            #    下面另有「收到回复」INFO；这里降为 DEBUG，只留给排障用。
            self._log.debug(
                "[聊天室] 回读 %s：取到 %d 条（room=%s）",
                session_id[:12], len(fetched), room_id,
            )
            for message in fetched:
                if not isinstance(message, dict):
                    continue
                if message.get("is_command") or message.get("is_notify"):
                    continue        # 命令/通知不是剧情
                # ⚠️ 跳过剧情时间的「种子消息」（2026-11-27，2026-12-05 加强）：
                #    add/back/set 带剧情提示词时，插件先投一条「（剧情时间已更新）」
                #    给 Planner 当 reply_target，否则它报「没有可回复的真实消息」。
                #    这条是机制用的占位，不是 Bot 台词 —— 不能当 reply 收进账本，
                #    否则前端会把它当「她回了」提前收尾，还显示成鹦鹉学舌的假台词。
                #    ★ 2026-12-05：宿主「回复」样式会把种子拼进真台词的正文开头
                #      （「（剧情时间已更新） 【他一直在等…】…」）⇒ 这里先剥种子；
                #      剥完为空（纯种子消息）才整条跳过。剥掉的不进 quote —— 它是
                #      机制占位，不是 Bot 引用的话。
                #    ⚠️ 空文本不能跳过：纯语音消息的正文在语音组件里（见下方
                #       voice_component_text 兜底），message_text 为空是正常路径。
                _seed_probe = message_text(message)
                if _seed_probe and not strip_seed_prefix(_seed_probe):
                    continue
                kind, account, nickname = classify_message(message)
                # ⚠️ **别的 Bot 的台词（peer.）**：只写账本给前端显示，**不当回复认领**
                #    （不找归属投递/不标 collected/不接力）——否则会污染波次门控。
                if kind == "peer":
                    peer_id = str(message.get("message_id") or "")
                    peer_text = message_text(message)
                    if peer_id and peer_text:
                        await self._ledger.run(
                            self._ledger.append_message,
                            {
                                "message_id": peer_id,
                                "segment_id": "",
                                "room_id": room_id,
                                "speaker_member_id": account,
                                "speaker_name": nickname or account,
                                "kind": "peer",
                                "content": peer_text,
                                "quote": "",
                                "created_at": message_time(message),
                            },
                        )
                    continue
                if kind != "bot":
                    continue        # 只收 Bot 的回复（我方角色的话是"递出去"的，不回读）
                message_id = str(message.get("message_id") or "")
                if not message_id:
                    continue
                # ⚠️ **持久双胞胎去重**（2026-12-01）：这条消息此前某轮已被判定为
                #    「图片/语音双胞胎的分身」并入了别的行（merged_message 表）
                #    ⇒ 永久跳过。没有这一步，开下一幕恢复扫描重读历史时，分身
                #    已过时间窗 ⇒ 被当新消息再写一遍 ⇒ 上一幕的图片/语音原地
                #    复制一份（实测：账本里同文同秒成对行、各挂一份语音）。
                if await self._ledger.run(self._ledger.find_merged_message, message_id):
                    continue
                # ⚠️ **不在这里跳过已见过的**：归属规则改过之后要能**自愈**
                # （ledger.append_message 对已存在的行会更新归属段）。
                # 靠 ledger 的 message_id 去重，不会重复写内容。
                self._seen.add(message_id)
                text = message_text(message)
                # ★ 2026-12-05：宿主「回复」样式把中性种子拼进正文开头 ⇒
                #   先剥种子再走后续（剥掉的种子不进 quote，不是她引用的话）。
                text = strip_seed_prefix(text)
                if not text:
                    text = voice_component_text(message)
                if not text:
                    continue
                # ⚠️ 语音组件要在**剥引用之前**取好：剥引用可能把正文吃空
                #    （见下），那时再取就晚了。
                voice_uri = voice_data_uri(message, self._instance_root)
                quoted = ""     # 被引原文（剥壳时填；存进 message.quote 给前端画引用块）
                # 归属段：这条回复回应的是**哪一段**的投递
                # ⚠️ 用 find_delivery_for_reply（多返回 turn_id / wave）⇒
                #    S8 的接力要用「这条回复属于哪一轮、哪个波次」
                reply_delivery = await self._ledger.run(
                    self._ledger.find_delivery_for_reply,
                    target_bot_id=self._bot_id,
                    room_id=room_id,
                    reply_at=message_time(message),
                )
                # ⚠️ **剥引用壳**（陷阱 27）：回复消息的 processed_plain_text =
                #    被引原文 + 空格 + 新正文 —— 不剥的话，接力前缀和被引台词
                #    会整段拼进聊天室的消息里（实测症状：雏田的回复带着
                #    「这期间 春野樱 说：…」和整段被引原文）。
                if kind == "bot":
                    quotes = [str((reply_delivery or {}).get("content") or "")]
                    quotes.extend(
                        await self._ledger.run(
                            self._ledger.reply_quote_candidates, self._bot_id, room_id
                        )
                    )
                    text, quoted = self.strip_quoted_prefix(text, quotes)
                # ⚠️ TTS 语音与同轮文本回复**同文**（宿主 include_text=true）⇒
                #    优先把音频挂到**最近**的同文回复行上，不新开重复气泡。
                #    只认 5 分钟内、还没挂过语音的 reply 行 —— 更早的同文是新一轮
                #    的正常重复（2026-11-29 实测：同样的测试词隔 20 分钟再发，
                #    语音曾被错挂到老消息上、新的一轮反而消失），照常自成一格。
                if voice_uri and text:
                    # ⚠️ **同一句话被宿主拆成两条消息的时间去重**（2026-11-30
                    #    用户实测「语音原地克隆一份」）：两条 message_id 不同、
                    #    正文和时刻相同，且共用同一个 voice_id。若 5 分钟内同文
                    #    reply 已存在，**无论它挂没挂语音都不再新建消息**——
                    #    普通文本回复无 voice_uri，不受影响（连发同一句仍各是一行）。
                    dup_id = await self._ledger.run(
                        self._ledger.find_recent_reply_id_by_content,
                        room_id, text, 60.0, message_time(message),
                    )
                    # ⚠️ 找回来的是自己（先到的是语音这条、自己已挂语音成行）⇒
                    #    不算「已存在」，转而去找同文、**还没挂语音**的那条文本行。
                    if dup_id == message_id:
                        dup_id = None
                    existing_id = dup_id or await self._ledger.run(
                        self._ledger.find_recent_reply_id_for_voice, room_id, text
                    )
                    # ⚠️ 兜底（2026-12-01）：语音被漏采到 300s 窗过期后再扫到，
                    #    300s 窗口已失效 ⇒ 补挂不到文本行、语音原地复制一份。
                    #    此时按「同文 + 同一秒 + 无语音」精确补挂（跨轮次秒级不同，
                    #    不会误挂到新一轮的同文上）。
                    if not existing_id:
                        existing_id = await self._ledger.run(
                            self._ledger.find_twin_text_reply,
                            room_id, text, message_time(message),
                        )
                    if existing_id and existing_id != message_id:
                        # ⚠️ 跳过的分身要**落库记下**（merged_message 表）：
                        #    不记的话，开下一幕恢复扫描重读历史时它已过时间窗，
                        #    会被当新消息再写一遍 ⇒ 语音原地复制一份（2026-12-01）。
                        await self._ledger.run(
                            self._ledger.record_merged_message, message_id, existing_id
                        )
                        dup_row = await self._ledger.run(self._ledger.get_message, existing_id)
                        if dup_row and not dup_row.get("voice_id"):
                            voice_id = f"voice_{message_id}"
                            await self._ledger.run(
                                self._ledger.save_voice, voice_id, voice_uri
                            )
                            await self._ledger.run(
                                self._ledger.attach_voice, existing_id, voice_id
                            )
                            self._log.info(
                                "[聊天室] 语音补到同文回复（message=%s），未新建重复气泡",
                                existing_id[:24],
                            )
                        else:
                            self._log.info(
                                "[聊天室] 同文回复已带语音，跳过重复消息 %s", message_id[:24]
                            )
                        continue
                # ⚠️ **工具甩出的裸图不算「她回答完了」**（2026-11-30）：
                #    画图工具会先发一条正文恰好 `[图片]`、没有描述的图，
                #    然后 Bot 才看图说话、几十秒后补一段文字说明。
                #    旧逻辑把这张图当回复 ⇒ 当场标 collected ⇒ 回读门槛关闭
                #    ⇒ 后半句永远进不来（用户只看到图、看不到字）。
                #    ⇒ 裸图照常写账本，但**不收口这张投递**，让门槛自然保持；
                #    后面的文字回复才收口。全程不放宽扫描范围（防串流/重复）。
                is_tool_image = text.strip() == "[图片]" and bool(
                    emoji_data_uri(message, self._instance_root)
                )
                sticker_data = emoji_data_uri(message, self._instance_root)
                segment_id = str((reply_delivery or {}).get("segment_id") or "")
                if not segment_id:
                    # 没有对应的投递（可能是历史消息）⇒ 挂到房间的"未归属"段
                    _offset = None
                    if self._offset_provider is not None:
                        try:
                            _offset = float(self._offset_provider() or 0.0)
                        except Exception:  # noqa: BLE001
                            _offset = None
                    segment_id = await self._ledger.run(
                        self._ledger.ensure_open_segment, room_id, _offset
                    )
                member_id = self._member_id_for(account)
                # ⚠️ **写账本必须挪到线程里**：SQLite 写是**同步**的，
                #    跨进程抢锁时会阻塞插件的**事件循环** ⇒ 宿主调不动组件接口
                #    ⇒ 页面的查询全部超时（实测踩过：bootstrap / errors / timeline 全挂）。
                # ⚠️ 表情包（2026-11-28）：kind 仍保持 "reply"（前端靠它判断 Bot
                #    回了没 ⇒ 收尾判定不能坏），另加 emoji_data 让前端画图片而不是
                #    「[表情包: 害羞,萌系]」这种给 LLM 看的情感标签。
                # ⚠️ **同图去重**（2026-11-30 实测）：宿主把一次绘图发成两条 ——
                #    工具先发裸图（`[图片]`），回复补充器再把同一张图作为附件发一次
                #    （`[图片：描述]`，二进制 MD5 相同）。两条都收 ⇒ 页面两张一样的图。
                #    ⇒ 带描述的这条到来时，若**同一段、同一发言人**近处已有同图，
                #    只把描述补到那条上、不再新建气泡。
                #    严格限定同段同人 + 二进制 MD5 比对（不靠时间近似，防串幕）。
                if sticker_data and text.startswith("[图片：") and segment_id:
                    try:
                        import base64
                        import hashlib as _hl
                        _raw = base64.b64decode(sticker_data.split(",", 1)[1])
                        _md5 = _hl.md5(_raw).hexdigest()
                    except Exception:  # noqa: BLE001
                        _md5 = ""
                    if _md5:
                        # ⚠️ 2026-12-02 老 bug 复现：时间窗基准必须是**消息自身
                        #    时刻**，不能用 wall clock。reload/补采时消息是几分钟前
                        #    生成的，「现在 - 120s」会把真正的裸图挡在窗口外 ⇒
                        #    同图去重失效 ⇒ 账本两张一样的图。
                        _msg_at = message_time(message)
                        try:
                            _after = time.strftime(
                                "%Y-%m-%d %H:%M:%S",
                                time.localtime(
                                    time.mktime(time.strptime(_msg_at, "%Y-%m-%d %H:%M:%S"))
                                    - 120.0
                                ),
                            )
                        except (TypeError, ValueError):
                            _after = time.strftime(
                                "%Y-%m-%d %H:%M:%S",
                                time.localtime(time.time() - 120.0),
                            )
                            _msg_at = ""
                        same_id = await self._ledger.run(
                            self._ledger.find_recent_same_image_reply,
                            room_id, member_id, _md5, _after, _msg_at,
                        )
                        if same_id and same_id != message_id:
                            await self._ledger.run(
                                self._ledger.update_message_content, same_id, text
                            )
                            # ⚠️ 分身落库（同语音）：不记的话开下一幕扫描会把带描述
                            #    的这条再写一遍 ⇒ 图片原地复制（2026-12-01 实测）。
                            await self._ledger.run(
                                self._ledger.record_merged_message, message_id, same_id
                            )
                            self._log.info(
                                "[聊天室] 同一张图已存在（message=%s），只补描述不新建气泡",
                                same_id[:24],
                            )
                            continue
                written = await self._ledger.run(
                    self._ledger.append_message,
                    {
                        "message_id": message_id,
                        "segment_id": segment_id,
                        "room_id": room_id,
                        "speaker_member_id": member_id,
                        "speaker_name": nickname or member_id,
                        "kind": "reply",
                        "content": text,
                        "quote": quoted,
                        "created_at": message_time(message),
                        "emoji_data": sticker_data or "",
                    },
                )
                # ⚠️ 语音（2026-11-28）：音频本体存 voice_blob 表、消息只挂 voice_id，
                #    前端点播放时按需取（不进 bootstrap，多大都能听）。
                #    每次 poll 都尝试 ⇒ 老消息被重新扫到时也能补上语音。
                #    voice_uri 已在剥引用前取好（见上）。
                if voice_uri:
                    voice_id = f"voice_{message_id}"
                    await self._ledger.run(
                        self._ledger.save_voice, voice_id, voice_uri
                    )
                    await self._ledger.run(
                        self._ledger.attach_voice, message_id, voice_id
                    )
                elif text:
                    # ⚠️ 文本回复（还没带语音）写好后，多盯 30 秒别停读
                    #    （2026-12-01 实测）：TTS 语音与文本是同一条回复拆成的
                    #    两条消息，语音那条晚几十毫秒才到。立刻停读 ⇒ 语音漏采，
                    #    直到下一条消息触发重读才补上，此时 300s 同文窗已过
                    #    ⇒ 语音原地复制一份、变重复气泡。
                    self._voice_pending[session_id] = (room_id, time.time() + 30.0)
                if written:
                    collected += 1
                    self._collected += 1
                    self._log.info(
                        "[聊天室] 收到回复（Bot %s）：%s", self._bot_id[:12], text[:40]
                    )
                    # ── 接力（S8）：串行/复合阵型下，把这句回复带给后续波次 ──
                    # ⚠️ 只有**新写进去**的才接力（append_message 已按 message_id 去重
                    #    ⇒ 重复 poll 时 written=False ⇒ 不会重复接力）。
                    reply_delivery_id = str((reply_delivery or {}).get("delivery_id") or "")
                    turn_id = str((reply_delivery or {}).get("turn_id") or "")
                    # 2026-12-01：只接力真台词。[图片]/[表情包]/[语音] 这类
                    # 工具占位符没有语境价值，塞进后答 Bot 的正文只会污染 Planner。
                    relay_text = str(text or "").strip()
                    if (
                        turn_id
                        and relay_text
                        and not relay_text.startswith(("[图片", "[表情包", "[语音"))
                    ):
                        wave = int((reply_delivery or {}).get("wave") or 0)
                        relayed = await self._ledger.run(
                            self._ledger.relay_reply_to_later_waves,
                            turn_id,
                            wave,
                            relay_text,
                            nickname or member_id,
                        )
                        if relayed:
                            self._log.info(
                                "[聊天室] 已接力给后续波次（轮=%s，本波=%d，影响 %d 条）：%s",
                                turn_id[:16], wave, relayed, text[:30],
                            )
                    # 并行隔离：回复只进入共享账本，不作为新的 peer 用户消息
                    # 回灌其他 Bot 的群流。串行/复合的后续波次仍走上面的接力。
                    # ── 精确标记这一条投递为已收回 ──
                    # ⚠️⚠️ **原来是「本 Bot 收到任何回复就把所有 delivered 都标 collected」
                    #    ⇒ 会在 Bot 还没真回复时**提前推进波次门控**（实测踩过：
                    #    小樱没回，她的投递却被标 collected，雏田的下一波被提前放行）。
                    #    ⇒ 改成**只标这一条**（回复实际归属到哪条投递就标哪条）；
                    #    没回复的投递留在 delivered，由超时兜底。
                    if reply_delivery_id and not is_tool_image:
                        await self._ledger.run(
                            self._ledger.mark_collected, reply_delivery_id
                        )
                        # ⚠️ **波次收口**（实测：串行阵型每过一个波次白等 150 秒）——
                        #    这个 Bot 开口了 ⇒ 它这一波其余没被单独回复的单一起收口，
                        #    别让它们熬满 150 秒超时才放行下一波。
                        #    工具裸图**不算开口**：它只是中间步骤，真话还在后面。
                        _turn = str((reply_delivery or {}).get("turn_id") or "")
                        if _turn:
                            await self._ledger.run(
                                self._ledger.mark_wave_answered,
                                _turn,
                                int((reply_delivery or {}).get("wave") or 0),
                                self._bot_id,
                            )
                    elif is_tool_image:
                        self._log.info(
                            "[聊天室] 工具裸图已入账但不收口（等后续说明文字，message=%s）",
                            message_id[:24],
                        )
        # ⚠️ **超时兜底**：递出去一直不回的投递要标超时，否则波次门控会卡死整轮。
        try:
            await self._ledger.run(
                self._ledger.timeout_stale_deliveries,
                self._bot_id,
                150.0,
            )
        except Exception:  # noqa: BLE001
            pass
        # ⚠️ **孤儿投递收尾**：被删房间的遮蔽旁白递出并终态后，把行清掉
        #    （用户拍板：删除房间的数据永远消失，不残留）。
        try:
            await self._ledger.run(self._ledger.cleanup_orphan_deliveries)
        except Exception:  # noqa: BLE001
            pass
        return collected

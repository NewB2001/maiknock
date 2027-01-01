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
import difflib
import hashlib
import itertools
import logging
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .identity import (
    DEFAULT_PLATFORM,
    session_id_for_group, session_id_for_private, virtual_group_id,
)
from .textfmt import ensure_inner_paragraph_breaks

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 2026-12-19 日志降噪：表情「补齐成功」是逐条高频 DEBUG（实测约 1.1 万行/天），
#: 采样后每 50 条记 1 条。失败分支照旧每条都记，不影响排障。
_EMOJI_READBACK_LOG_TICK = itertools.count()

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

#: ⚠️ **复读串台判定**（2026-12-07）：同轮里**别的 Bot**刚说过一句几乎一字不差的话
#:   ⇒ 这条是复读（后答 Bot 把先答 Bot 那段话原样背了一遍），不是她自己的发言。
#:   归一化（去空白/标点）后逐字比对，阈值 0.90；正文太短（<20 字）不判复读
#:   ——「好的」「嗯」这种短句撞车很正常。
ECHO_SIMILARITY_THRESHOLD = 0.90
ECHO_MIN_CHARS = 20

#: 归一化时剔掉的字符：空白 + 常见中英标点 + 省略号（"嗯……" 与 "嗯" 只差一个省略号）
ECHO_STRIP_RE = re.compile(
    r"[\s\u3000，,。.！!？?、;；:：~～…—－\-_\u0022'\u201c\u201d\u2018\u2019"
    r"（）()【】\[\]《》〈〉<>/|\\*#]+"
)


def echo_similarity(a: str, b: str) -> float:
    """两句的「复读相似度」（0~1）：去空白标点后逐字比对。

    ⚠️ 任一句归一化后短于 ECHO_MIN_CHARS ⇒ 返回 0（不参与复读判定）。
    """
    na = ECHO_STRIP_RE.sub("", str(a or ""))
    nb = ECHO_STRIP_RE.sub("", str(b or ""))
    if not na or not nb:
        return 0.0
    if min(len(na), len(nb)) < ECHO_MIN_CHARS:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()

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
    - ``bot``    —— **本 Bot 自己开口**（账号是字面量 ``self``）
    - ``member`` —— **某个 Bot 成员以自己身份说的台词**（账号 ``bot.<bot_id>``）
    - ``user``   —— 我方角色（账号以 ``user.`` 开头）
    - ``peer``   —— **别的 Bot 的台词**（账号以 ``peer.`` 开头，广播来的历史消息）
    - ``other``  —— 其它（旁白、未知来源）

    ★ 2026-12-12 傀儡 Bot：**``bot.<bot_id>`` 不是「本 Bot 的回复」**。
      宿主给「Bot 自己发的消息」用的账号是字面量 ``self``（见 :data:`HOST_SELF_ACCOUNT`），
      ``bot.<bot_id>`` 是**某个成员的身份** —— 傀儡 Bot 由用户代她开口时用的就是这个账号。
      ⇒ 归成独立的 ``member`` 类：**不写账本**（发送方那边已经把这条台词写进
        时间线了，在这再写一遍就是同一个气泡出现两次），但宿主照样把发言人
        登记成「他者」、建人物画像。

    ⚠️ 实机核对（2026-12-12）：三个实例的 ``person_info`` 里只有 ``peer.*`` /
      ``user.*`` / ``g1_narrator*`` 这几种发件人，**从没出现过 ``bot.*``**
      ⇒ 改这一刀不会动到任何既有行为。
    """
    info = message.get("message_info") if isinstance(message.get("message_info"), dict) else {}
    user = info.get("user_info") if isinstance(info.get("user_info"), dict) else {}
    account = str(user.get("user_id") or "")
    nickname = str(user.get("user_nickname") or user.get("user_cardname") or "")
    if account == HOST_SELF_ACCOUNT:
        return "bot", account, nickname
    if account.startswith(BOT_ACCOUNT_PREFIX):
        return "member", account, nickname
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


#: 正文末尾的裸表情包占位符——模型从聊天历史里学来的机械尾巴。
#: ⚠️ 只匹配裸 `[表情包]`；带冒号的 `[表情包: 标签]` 是图注，前端单独剥。
_BARE_EMOJI_MARKER = re.compile(r"\[表情包\]")


def strip_bare_emoji_marker(text: str) -> str:
    """剥掉正文里的裸 `[表情包]`（模型照抄历史产生的赘述），不动带冒号图注。"""
    return _BARE_EMOJI_MARKER.sub("", str(text or "")).strip()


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
            _log.debug(
                "[聊天室][表情回读] hash=%s 在宿主图片库没找到，本次只留文字",
                image_hash[:8],
            )
            return None
        rel = str(row[0])
        path = Path(rel)
        if not path.is_absolute():
            path = db_path.parent.parent / rel
        if not path.is_file():
            _log.debug(
                "[聊天室][表情回读] hash=%s 的文件不存在：%s",
                image_hash[:8], path,
            )
            return None
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        if not encoded:
            return None
        if next(_EMOJI_READBACK_LOG_TICK) % 50 == 0:
            _log.debug("[聊天室][表情回读] hash=%s 已从宿主图片库补齐", image_hash[:8])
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


def voice_audio_hash(message: Dict[str, Any], voice_uri: Optional[str]) -> str:
    """取语音音频 sha256（语音情绪留档的索引键）。

    优先用宿主 voice 段自带的 hash（插件合成时写的就是音频 sha256）；
    宿主清空 hash 时退回从 data URI 里的 base64 现算。
    """
    raw = message.get("raw_message")
    if isinstance(raw, list):
        for component in raw:
            if isinstance(component, dict) and component.get("type") == "voice":
                digest = str(component.get("hash") or "").strip().lower()
                if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
                    return digest
    text = str(voice_uri or "")
    if "," not in text:
        return ""
    try:
        return hashlib.sha256(base64.b64decode(text.split(",", 1)[1])).hexdigest()
    except Exception:  # noqa: BLE001
        return ""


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
        bot_reply_timeout_seconds: float = 180.0,
        on_voided_reply: Optional[Any] = None,
    ) -> None:
        self._ctx = ctx
        self._ledger = ledger
        self._bot_id = str(bot_id)
        #: 实例根（语音二进制被清空时按 hash 去 data/voices 找原件）
        self._instance_root = Path(instance_root) if instance_root else None
        #: 取「当前 Bot 剧情偏移」的回调（2026-12-04）：兜底幕创建时冻结当时的日期
        self._offset_provider = offset_provider
        #: ★ 2026-12-28（方案 B）：丢弃「停止本轮 / 回档后到达的迟到回复」时回调
        #:   插件侧（删宿主 mai_messages 行 + 必要时补清记忆摘要），见 poll 里的丢弃分支。
        self._on_voided_reply = on_voided_reply
        #: {session_id: room_id} —— 哪些群流要采
        self._sessions = dict(sessions or {})
        self._hours = float(hours)
        self._limit = int(limit)
        # 2026-12-21：单个 Bot 回复等待上限（私聊群聊共用，来自 [plugin].bot_reply_timeout_seconds）
        self._bot_reply_timeout_seconds = float(bot_reply_timeout_seconds)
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
        #: ★ 2026-12-09：**本轮 poll 里「她自己开口了」的会话**（新写进账本的那些）。
        #: 插件回读循环 poll 完就取走（``take_reply_sessions``）⇒ 立即关阀 + 闭锁，
        #: 不等 2 秒一轮的 sweep（宿主静默判定就是在这个窗口里放行新一轮的）。
        self._reply_sessions: set = set()
        #: ★ 2026-12-17：本轮 poll 查到的「真私聊在途单」有没有。
        #: 插件回读循环据此决定要不要跑私聊超时巡检 —— 没有在途就不开账本写事务。
        self._private_inflight = False
        #: F-04：回读下限读失败时的 WARNING 去重（同一 room 60 秒一次）。
        self._collect_floor_warn_at: Dict[str, float] = {}
        #: 2026-12-19 日志降噪：回读成功 DEBUG 每 2 秒一轮刷屏（实测约 1 万行/天），
        #: 采样后每 30 条记 1 条；真正的新回复另有 INFO 记录，不影响可观测性。
        self._readback_log_tick = 0

    def _bot_member_ids(self) -> List[str]:
        """这个 Bot 在账本里的所有 member_id（名义 id 可能不是 bot_<bot_id>，要反查）。"""
        found = self._ledger.find_member_by_bot_id(self._bot_id)
        return [found] if found else []

    @property
    def collected_count(self) -> int:
        """已收进账本的回复条数。"""
        return self._collected

    @property
    def has_private_inflight(self) -> bool:
        """本轮 poll 有没有真私聊在途单（供插件决定是否跑超时巡检）。"""
        return bool(self._private_inflight)

    def set_sessions(self, sessions: Dict[str, str]) -> None:
        """更新要采的群流（房间会增删 ⇒ 要能变）。"""
        self._sessions = dict(sessions or {})

    def set_bot_reply_timeout_seconds(self, seconds: float) -> None:
        """更新单个 Bot 回复等待上限（配置页改了值 ⇒ 下一轮 poll 生效）。"""
        try:
            self._bot_reply_timeout_seconds = max(1.0, float(seconds))
        except (TypeError, ValueError):
            self._bot_reply_timeout_seconds = 180.0

    def take_reply_sessions(self) -> set:
        """★ 2026-12-09：取走「自上次调用以来，她自己开口了」的 session_id 集合。

        取走即清空 —— 插件回读循环拿到后立即关阀 + 闭锁（见 ``TalkValve.close_now``）。
        """
        out, self._reply_sessions = self._reply_sessions, set()
        return out

    async def _fetch(self, session_id: str) -> List[Dict[str, Any]]:
        """读一条群流的最近消息（**直连能力**，绕开 SDK 那层不带 hours 的封装）。

        ⚠️ **必须带超时**（实测 2026-11-26：一次 get_recent 卡了 114 秒才返回，
        期间整个回读循环被拖住 ⇒ 回复迟迟进不了账本）。超时就放弃这一轮，
        下一轮（2 秒后）再来 —— 反正消息还在宿主库里，丢不了。
        """
        self.rpc_idle.clear()
        fetch_task = None
        try:
            # 2026-12-24 修复：RPC 内层可能吞掉取消（见 plugin.py 8710-8716），
            # 不能用 wait_for（可能永不返回，rpc_idle 永远不恢复）；改用
            # 独立子任务 + asyncio.wait(timeout)，超时只放弃等待。
            fetch_task = asyncio.create_task(
                self._ctx.call_capability(
                    "message.get_recent",
                    chat_id=session_id,
                    limit=self._limit,
                    hours=self._hours,
                    filter_mai=False,   # ⚠️ 必须 False：过滤掉麦麦就认不出她的回复了
                    # ⚠️ 表情包要带图片二进制（2026-11-28）：否则 processed_plain_text
                    #    只有「[表情包: 害羞,萌系]」这种情感标签，聊天室显示不出图。
                    include_binary_data=True,
                )
            )
            try:
                done, _pending = await asyncio.wait({fetch_task}, timeout=15.0)
            except asyncio.CancelledError:
                fetch_task.cancel()
                raise
            if not done:
                fetch_task.cancel()
                fetch_task.add_done_callback(
                    lambda t: t.exception() if not t.cancelled() else None
                )
                self._log.warning(
                    "[聊天室] 回读 %s：宿主 15 秒没响应，本轮放弃（下一轮再取）", session_id[:12]
                )
                return []
            result = fetch_task.result()
        except asyncio.CancelledError:
            raise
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

    async def _member_id_for(self, account: str) -> str:
        """发言人的成员 id（要能与成员登记表对上，页面才能认出人）。

        - ``self`` ⇒ 是**本 Bot** ⇒ 用它在登记表里的 member_id
        - ``bot.<bot_id>`` ⇒ 按 bot_id 反查
        - 查不到 ⇒ 退回 ``bot_<bot_id>`` 形式（不至于认不出人）

        2026-12-26：原先是同步账本读（每条新消息一次，抢 ledger._lock）；
        改成走 ``ledger.run`` 专属线程（同文件其它账本访问都如此）。
        """
        if account == HOST_SELF_ACCOUNT:
            found = await self._ledger.run(self._ledger.find_member_by_bot_id, self._bot_id)
            return found or f"bot_{self._bot_id}"
        if "." in account:
            bot_id = account.split(".", 1)[-1]
            found = await self._ledger.run(self._ledger.find_member_by_bot_id, bot_id)
            return found or f"bot_{bot_id}"
        return account

    async def _queue_back_for_puppet(
        self,
        *,
        room_id: str,
        segment_id: str,
        reply_delivery: Dict[str, Any],
        message_id: str,
        text: str,
        member_id: str,
        nickname: str,
    ) -> bool:
        """★ 2026-12-12 傀儡 Bot：把这条私聊回复**回投**进傀儡自己的聊天流。

        傀儡本体是一只真 Bot —— 用户替她开口，她自己那条流里必须**听得见对方回的话**。
        不回投的话：她既不知道对方说了什么，也建不出对方的画像，
        用户替她写的下一句台词就完全没有依据（用户 2026-12-12 拍板：这是硬需求）。

        ⚠️ **只投给傀儡**（``member.puppet=1`` 且 ``kind=bot``）。普通「我的角色」是
           用户自己在网页上看回复，**不需要**回投（投了只会白白多一条陌生人消息）。
        ⚠️ ``turn_id`` 留空 ⇒ 她的 worker 走「只读不回」三道闸，``maisaka.replyer``
           钩子照样 abort ⇒ 她**绝不会**因为这句话自己开口。
        ⚠️ **幂等**：``delivery_id`` 由 ``message_id`` 派生，已存在就跳过
           （回读每轮重扫历史，靠 ``written`` 已经挡掉绝大部分，再加这一道）。
        ⚠️ 任何异常只记日志 —— 回投失败绝不能影响「回复入账」这条主链路。
        """
        speaker_mid = str((reply_delivery or {}).get("sender_member_id") or "")
        if not speaker_mid or not str(text or "").strip():
            return False
        try:
            member = await self._ledger.run(self._ledger.get_member, speaker_mid)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 回投前查对方成员失败（%s）：%r", speaker_mid[:24], exc)
            return False
        if not member:
            return False
        if not member.get("puppet") or str(member.get("kind") or "") != "bot":
            return False        # 对方不是傀儡 ⇒ 用户自己在网页上看得到，不用回投
        target_bot_id = str(member.get("bot_id") or "")
        if not target_bot_id or target_bot_id == self._bot_id:
            return False
        delivery_id = f"{message_id}_back"
        try:
            if await self._ledger.run(self._ledger.get_delivery, delivery_id):
                return False    # 已经投过
            seq = await self._ledger.run(self._ledger.next_delivery_seq)
            await self._ledger.run(
                self._ledger.enqueue_delivery,
                delivery_id=delivery_id,
                target_bot_id=target_bot_id,
                content=str(text or ""),
                room_id=str(room_id or ""),
                segment_id=str(segment_id or ""),
                sender_member_id=str(member_id or ""),
                sender_platform=DEFAULT_PLATFORM,
                sender_account=f"{BOT_ACCOUNT_PREFIX}{self._bot_id}",
                sender_nickname=str(nickname or member_id or ""),
                # ⚠️ group_id 留空 ⇒ 私聊（worker 传 None，信封不带 group_info）
                group_id="",
                group_name="",
                seq=int(seq or 0),
                # ⚠️ turn_id 留空 ⇒ 只进流不接话（她绝不因此开口）
                turn_id="",
                wave=0,
                segments="",
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning(
                "[聊天室] 回投给傀儡 Bot %s 失败（message=%s）：%r",
                target_bot_id[:12], str(message_id)[:24], exc,
            )
            return False
        self._log.info(
            "[聊天室] 已把这条私聊回复回投给傀儡 Bot %s：%s",
            target_bot_id[:12], str(text)[:40],
        )
        return True

    # ★ 2026-12-06「一条通道」改造：旧的无差别回灌 ``_fanout_to_peer_bots`` 已删除。
    #   它是「每说一句就投给房间里**所有**其他 Bot」—— 自嗨的燃料：
    #   被勾选的 Bot 也会收到对方的话 ⇒ 她闸门开着被唤醒 ⇒ 又说一句 ⇒ 又投回去。
    #   现在只按**轮次规则**投：后答者开口前先看前面波次；静默者等全轮说完再看。

    async def _quoted_image_source(
        self, room_id: str, member_id: str,
        sticker_data: str, msg_at: str,
    ) -> Optional[str]:
        """判「引用图片」回显 —— 命中返回被引那张图的 message_id（2026-12-13）。

        **背景**（用户实测 2026-12-13 12:35）：我以 Bot1 的身份给 Bot2 发了一张图，
        她的回复气泡里**又出现了同一张图**。查账本证实：她那条回复
        （``send_api_1797136527836``）的图与我的原图 base64 **一字不差**
        （MD5 相同），且 ``reply_to`` 正指向我那条图片消息 —— 也就是说，
        宿主把她「**引用**我这条图」这件事，实现成了把被引那张图的 image 段
        （hash 指向原图）原样塞进她的回复，正文给成 ``[图片：描述]``。

        用户要求：**「引用图片」这个概念整个去掉**（文字引用 —— 气泡上那句
        「她回的是哪句」—— 照旧保留，见 ``message.quote``）。

        判据（只认「别人发过的同一张图」，宁漏不误杀）：
        同房间 + 发言人不是我 + 二进制 MD5 完全相同 + 时间窗内。

        :param msg_at: 本条回复的**自身时刻**（时间窗基准，别用 wall clock）
        """
        if not (room_id and member_id and sticker_data):
            return None
        if "," not in sticker_data:
            return None
        try:
            raw = base64.b64decode(sticker_data.split(",", 1)[1])
            md5 = hashlib.md5(raw).hexdigest()
        except Exception as exc:  # noqa: BLE001
            # F-51：「宁漏不误杀」可以，但至少 DEBUG 留个线索（以前连日志都没有）。
            self._log.debug(
                "[聊天室] 引用图片解码失败，跳过同图去重（room=%s member=%s at=%s）：%r",
                str(room_id)[:16], str(member_id)[:16], msg_at, exc,
            )
            return None
        if not md5:
            return None
        # 时间窗以消息自身时刻为中心：往前 30 分钟（被引的图可能早发了一会儿）、
        # 往后 120 秒（宿主偶尔把图与回复拆成两条、先后差几十毫秒）。
        try:
            base = time.mktime(time.strptime(str(msg_at), "%Y-%m-%d %H:%M:%S"))
            after = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(base - 1800.0))
            before = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(base + 120.0))
        except (TypeError, ValueError):
            after = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 1800.0))
            before = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + 120.0))
        try:
            return await self._ledger.run(
                self._ledger.find_recent_image_other_speaker,
                str(room_id), str(member_id), md5, after, before,
            )
        except Exception as exc:  # noqa: BLE001 - 查不到就当没命中，照常入库
            self._log.warning("[聊天室] 「引用图片」判定失败（跳过判定）：%r", exc)
            return None

    async def _queue_see_for_later_waves(
        self,
        *,
        room_id: str,
        turn_id: str,
        wave: int,
        message_id: str,
        text: str,
        nickname: str,
    ) -> int:
        """把本 Bot 刚说的这句话，作为**一条独立发言**投给本轮**后面波次**的 Bot。

        ★ 2026-12-06「先看后答」（用户拍板）：后答的 Bot 必须**真的看到**先答者说了
        什么，才轮到她说。看见的方式 = 对方的话作为一条独立消息进她的聊天流
        （发言人显示对方昵称，宿主据此把对方登记成「他者」、建人物画像）。

        ⚠️ 只投给**后面波次、台词单还没进终态**的 Bot：
        - 同波（并行）的人之间**不互相投** —— 并行语义不变；
        - 已经说完的人不用再投（她看不到本轮后说的话，这是「先看后答」的定义）。

        ⚠️ 这条单 ``turn_id`` 留空 ⇒ 不参与波次门控、不会被当回复认领、
           也不会让阀门为它打开（见 ledger.inflight_valve_groups）。
        ⚠️ 工具占位符（``[图片]``/``[表情包]``/``[语音]``）不投 —— 没有语境价值。
        ⚠️ 任何异常只记日志，绝不影响本轮采集。
        """
        body = str(text or "").strip()
        if not body or body.startswith(("[图片", "[表情包", "[语音")):
            return 0
        if not room_id or not turn_id or str(room_id).startswith("private_"):
            return 0
        try:
            targets = await self._ledger.run(
                self._ledger.later_wave_bot_ids, turn_id, int(wave or 0)
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查后续波次失败（turn=%s）：%r", turn_id[:16], exc)
            return 0
        targets = [t for t in (targets or []) if t and t != self._bot_id]
        if not targets:
            return 0
        try:
            room = await self._ledger.run(self._ledger.get_room, room_id)
        except Exception:  # noqa: BLE001
            room = None
        group_id = str((room or {}).get("group_id") or "") or virtual_group_id(room_id)
        group_name = str((room or {}).get("name") or "")
        my_member_id = await self._member_id_for(HOST_SELF_ACCOUNT)
        queued = 0
        for target_bot_id in targets:
            did = f"see_{turn_id}_{message_id}_{target_bot_id}"
            try:
                if await self._ledger.run(self._ledger.delivery_exists, did):
                    continue        # 幂等：同一条发言不重复投
                seq = await self._ledger.run(self._ledger.next_delivery_seq)
                await self._ledger.run(
                    self._ledger.enqueue_delivery,
                    delivery_id=did,
                    target_bot_id=target_bot_id,
                    content=body,
                    room_id=room_id,
                    segment_id="",
                    sender_member_id=my_member_id,
                    sender_platform=DEFAULT_PLATFORM,
                    # ⚠️ 必须是 peer. 前缀：接收方 collector 靠它认出「这是别的 Bot
                    #    的话」⇒ 不当自己的回复认领、不重复写账本（见 poll 的 peer 分支）。
                    sender_account=f"{PEER_ACCOUNT_PREFIX}{self._bot_id}",
                    sender_nickname=str(nickname or my_member_id),
                    group_id=group_id,
                    group_name=group_name,
                    seq=int(seq),
                    turn_id="",     # ← 不开阀、不参与波次门控、不被认领
                    wave=0,
                )
                queued += 1
            except Exception as exc:  # noqa: BLE001
                self._log.warning(
                    "[聊天室] 排先看单失败（目标 Bot %s）：%r", target_bot_id[:12], exc
                )
        if queued:
            self._log.info(
                "[聊天室] 已把本 Bot 的发言排给 %d 个后答 Bot 先看：%s",
                queued, body[:30],
            )
        return queued

    async def _queue_see_all_for_silent_bots(self, *, room_id: str, turn_id: str) -> int:
        """本轮**全部说完**后，把全轮发言按顺序投给**没参与本轮**的 Bot（静默者）。

        ★ 2026-12-06（用户拍板）：静默者「只看不说」，而且是**等大家说完再看**
        —— 一次性、按发言顺序把全轮发言投进她的聊天流，闸门关着 ⇒ 只进流不开口。

        ⚠️ 一次性投（不是有人说一句就投一句）：中途每投一条都是在赌闸门全程严丝合缝，
        而实测闸门在「宿主聊天流还没建好」时会设不上 ⇒ 中途投 = 给静默者开口的机会。
        ⚠️ 每条发言一张单（不是拼成一条）：发言人才能正确显示，画像才建得对。
        """
        if not room_id or not turn_id or str(room_id).startswith("private_"):
            return 0
        try:
            replies = await self._ledger.run(self._ledger.turn_replies, turn_id)
            speakers = set(await self._ledger.run(self._ledger.turn_speaker_bot_ids, turn_id))
            members = await self._ledger.run(self._ledger.list_room_members, room_id)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查本轮发言/静默者失败（turn=%s）：%r", turn_id[:16], exc)
            return 0
        if not replies:
            return 0
        silent = [
            str(m.get("bot_id") or "")
            for m in (members or [])
            if str(m.get("kind") or "") == "bot"
            and str(m.get("bot_id") or "")
            and str(m.get("bot_id") or "") not in speakers
        ]
        if not silent:
            return 0
        try:
            room = await self._ledger.run(self._ledger.get_room, room_id)
        except Exception:  # noqa: BLE001
            room = None
        group_id = str((room or {}).get("group_id") or "") or virtual_group_id(room_id)
        group_name = str((room or {}).get("name") or "")
        queued = 0
        for target_bot_id in silent:
            for row in replies:
                body = str(row.get("content") or "").strip()
                if not body:
                    continue
                mid = str(row.get("message_id") or "")
                did = f"see_{turn_id}_{mid}_{target_bot_id}"
                try:
                    if await self._ledger.run(self._ledger.delivery_exists, did):
                        continue
                    seq = await self._ledger.run(self._ledger.next_delivery_seq)
                    await self._ledger.run(
                        self._ledger.enqueue_delivery,
                        delivery_id=did,
                        target_bot_id=target_bot_id,
                        content=body,
                        room_id=room_id,
                        segment_id="",
                        sender_member_id=str(row.get("member_id") or ""),
                        sender_platform=DEFAULT_PLATFORM,
                        sender_account=f"{PEER_ACCOUNT_PREFIX}{row.get('bot_id') or ''}",
                        sender_nickname=str(row.get("nickname") or ""),
                        group_id=group_id,
                        group_name=group_name,
                        seq=int(seq),
                        turn_id="",
                        wave=0,
                    )
                    queued += 1
                except Exception as exc:  # noqa: BLE001
                    self._log.warning(
                        "[聊天室] 排看全单失败（目标 Bot %s）：%r", target_bot_id[:12], exc
                    )
        if queued:
            self._log.info(
                "[聊天室] 本轮已全部说完 ⇒ 给 %d 个静默 Bot 排了 %d 条看全单",
                len(silent), queued,
            )
        return queued

    async def _queue_see_backfill_for_speakers(self, *, room_id: str, turn_id: str) -> int:
        """本轮**全部说完**后，给本轮说过话的 Bot 补投「她没看过的后波次发言」。

        ★ 2026-12-06 用户拍板：先答者**下一轮必须知道**后答者说了什么
        （已查证她不会自动知道 —— 她的流里没有那条消息、记忆里也没有对应事实），
        但**绝不能让她在本轮再说一次** ⇒ 补投安排在**收口之后**，而且这些单
        ``turn_id`` 留空、她此刻已无在途台词单 ⇒ worker 自动走「静默者只读不回」
        三道闸（递前关阀核实 / 剥掉对她的 @ / 递后立刻再关）。

        ⚠️ 只补**排在她后面波次**的发言：前面波次她开口前已经先看过
        （``_queue_see_for_later_waves``）；**同波并行不补**（并行互不看，用户拍板）；
        她自己的发言当然不投。
        ⚠️ 投递单 id 与先看单/看全单同一套（``see_{turn_id}_{消息id}_{bot_id}``）
        ⇒ ``delivery_exists`` 天然幂等，绝不重复投。
        ⚠️ 工具占位符（``[图片]``/``[表情包]``/``[语音]``）不投 —— 没有语境价值。
        """
        if not room_id or not turn_id or str(room_id).startswith("private_"):
            return 0
        try:
            replies = await self._ledger.run(self._ledger.turn_replies, turn_id)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查本轮发言失败（补投，turn=%s）：%r", turn_id[:16], exc)
            return 0
        if not replies:
            return 0
        # 每个发言 Bot 的波次（取她最早那一波）
        wave_of: Dict[str, int] = {}
        for row in replies:
            bid = str(row.get("bot_id") or "")
            if not bid:
                continue
            wave = int(row.get("wave") or 0)
            if bid not in wave_of or wave < wave_of[bid]:
                wave_of[bid] = wave
        if len(wave_of) < 2:
            return 0        # 只有一个人说话（或全在同一波）⇒ 没什么可补的
        try:
            room = await self._ledger.run(self._ledger.get_room, room_id)
        except Exception:  # noqa: BLE001
            room = None
        group_id = str((room or {}).get("group_id") or "") or virtual_group_id(room_id)
        group_name = str((room or {}).get("name") or "")
        queued = 0
        for target_bot_id, my_wave in wave_of.items():
            for row in replies:
                if int(row.get("wave") or 0) <= my_wave:
                    continue        # 前面波次她已先看过；同波并行互不看
                if str(row.get("bot_id") or "") == target_bot_id:
                    continue        # 自己的话不投
                body = str(row.get("content") or "").strip()
                if not body or body.startswith(("[图片", "[表情包", "[语音")):
                    continue
                mid = str(row.get("message_id") or "")
                if not mid:
                    continue
                did = f"see_{turn_id}_{mid}_{target_bot_id}"
                try:
                    if await self._ledger.run(self._ledger.delivery_exists, did):
                        continue    # 幂等：先看单/看全单已经投过就不再补
                    seq = await self._ledger.run(self._ledger.next_delivery_seq)
                    await self._ledger.run(
                        self._ledger.enqueue_delivery,
                        delivery_id=did,
                        target_bot_id=target_bot_id,
                        content=body,
                        room_id=room_id,
                        segment_id="",
                        sender_member_id=str(row.get("member_id") or ""),
                        sender_platform=DEFAULT_PLATFORM,
                        # ⚠️ 必须 peer. 前缀：接收方 collector 靠它认出「这是别的 Bot 的话」
                        sender_account=f"{PEER_ACCOUNT_PREFIX}{row.get('bot_id') or ''}",
                        sender_nickname=str(row.get("nickname") or ""),
                        group_id=group_id,
                        group_name=group_name,
                        seq=int(seq),
                        turn_id="",     # ← 不开阀、不参与波次门控、不被认领
                        wave=0,
                    )
                    queued += 1
                except Exception as exc:  # noqa: BLE001
                    self._log.warning(
                        "[聊天室] 排先答者补投单失败（目标 Bot %s）：%r",
                        target_bot_id[:12], exc,
                    )
        if queued:
            self._log.info(
                "[聊天室] 本轮已全部说完 ⇒ 给先答者补投了 %d 条后答发言（下一轮她才看得到）",
                queued,
            )
        return queued

    async def _settle_turns_for_room(self, room_id: str) -> None:
        """检查本房间还没收口的轮次：全部说完 ⇒ 标 done，并给静默者排「看全单」。

        ⚠️ ``mark_turn_done`` 返回「是不是这次标的」⇒ 保证看全单**只排一次**，
        不会每个实例每 2 秒重复排一遍。
        """
        if not room_id:
            return
        try:
            turns = await self._ledger.run(self._ledger.open_turns_of_room, room_id)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查未收口轮次失败（room=%s）：%r", room_id, exc)
            return
        for turn in turns or []:
            turn_id = str((turn or {}).get("turn_id") or "")
            if not turn_id:
                continue
            try:
                if not await self._ledger.run(self._ledger.turn_all_settled, turn_id):
                    continue
                if not await self._ledger.run(self._ledger.mark_turn_done, turn_id):
                    continue        # 别的实例已经标过 ⇒ 不重复排
            except Exception as exc:  # noqa: BLE001
                self._log.warning("[聊天室] 轮次收口失败（turn=%s）：%r", turn_id[:16], exc)
                continue
            await self._queue_see_all_for_silent_bots(room_id=room_id, turn_id=turn_id)
            # ★ 2026-12-06：先答者补投后答者的发言（收口后投 ⇒ 她本轮不会再开口）
            await self._queue_see_backfill_for_speakers(room_id=room_id, turn_id=turn_id)

    async def poll(self) -> int:
        """采一轮。返回新收进账本的条数。"""
        if self._ledger is None:
            return 0
        # ★ 2026-12-06「静默者等大家说完再看」：收口检查必须在**最前面**做。
        #   ⚠️ 不能放到末尾 —— 下面「没有待收投递就提前 return」的门槛会在
        #   所有台词单都收口之后**直接返回**，静默者就永远收不到看全单。
        for _room_id in {str(r) for r in (self._sessions or {}).values() if r}:
            await self._settle_turns_for_room(_room_id)
        # ⚠️⚠️ **没有待收的投递 ⇒ 不去读群流**。
        #    没有投递就不可能有新回复 ⇒ 这一轮根本不用发「插件→宿主」的 RPC。
        #    这把 RPC 量降了约九成 ⇒ 组件调用与回读撞同一条 IPC 通道的概率大幅下降
        #    （实测：回读每 5 秒一次时，宿主调插件经常 10 秒超时）。
        self._private_inflight = False
        try:
            pending = await self._ledger.run(
                self._ledger.pending_collect_targets, self._bot_id
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查待收投递失败：%r", exc)
            return 0
        # ★ 2026-12-17：顺手记下「真私聊在途」——pending 这一趟已经读过了，
        #    不再为超时巡检多查一次库。口径与 timeout_stale_private_deliveries 对齐：
        #    只认已递出待收（state=delivered）、private_ 房间、带 segment_id 的用户单；
        #    grace 里的 timeout/cancelled 单已经收口，不算在途。
        self._private_inflight = any(
            not str(row.get("group_id") or "")
            and str(row.get("room_id") or "").startswith("private_")
            and bool(str(row.get("segment_id") or ""))
            for row in pending or []
        )
        # ⚠️ **宽限期**（㉛，2026-11-27 实测）：Bot 思考可以远超 150 秒（回复器
        #    实测一轮 218 秒）——超时一标、门槛一关，她**迟到的回复就永远
        #    进不了时间线**。⇒ 超时后 30 分钟内的单仍算「要盯着的流」，
        #    迟到的回复照常入账（归属匹配不看状态，自动挂回正确的段）。
        # ★ 2026-12-07（方案 A）：**已递出后被「停止本轮」取消的单同样进宽限期** ——
        #    否则「她刚开口、还没收口时按了停止」会留下孤儿（群里有、页面没有）。
        try:
            grace = await self._ledger.run(
                self._ledger.recent_collect_targets, self._bot_id
            )
        except Exception as exc:  # noqa: BLE001
            self._log.warning("[聊天室] 查宽限期投递失败：%r", exc)
            grace = []
        # 2026-12-24 修复：每轮都回收过期多盯条目，不能只在 pending/grace 都为空时清理
        now_vp = time.time()
        self._voice_pending = {
            sid: entry
            for sid, entry in self._voice_pending.items()
            if entry[1] > now_vp
        }
        if not pending and not grace and not self._voice_pending:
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
            # ★ F-04：先读回读下限，再拉宿主流。读失败必须 fail-closed：
            #   「无下限」是合法常态（返回空串），「读失败」是故障（抛异常），
            #   旧版把两者混为一谈 ⇒ 重置后旧回复整批灌回（用户实机症状）。
            _collect_floor = ""
            try:
                _collect_floor = await self._ledger.run(
                    self._ledger.get_collect_floor, room_id
                )
            except Exception as exc:  # noqa: BLE001
                _now = time.time()
                _last = float(self._collect_floor_warn_at.get(room_id) or 0.0)
                if _now - _last >= 60.0:
                    self._log.warning(
                        "[聊天室] 读取回读下限失败，本轮跳过该流（room=%s），旧消息不会写回：%r",
                        str(room_id)[:16], exc,
                    )
                    self._collect_floor_warn_at[room_id] = _now
                else:
                    self._log.debug(
                        "[聊天室] 回读下限持续失败（room=%s）：%r", str(room_id)[:16], exc
                    )
                continue
            fetched = await self._fetch(session_id)
            # ⚠️ 回读每 2 秒一轮、门槛开着时会对**所有房间**都打这条日志
            #    （实测 2 条/2 秒、几千条/小时，把控制台刷爆）。真正的新回复
            #    下面另有「收到回复」INFO；这里降为 DEBUG，只留给排障用。
            # 2026-12-19：再叠加 1/30 采样，避免 DEBUG 写满日志文件。
            self._readback_log_tick += 1
            if self._readback_log_tick % 30 == 1:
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
                # ⚠️ **别的 Bot 的台词（peer.）**：**不写账本**、不当回复认领。
                #    ★ 2026-12-05：这类消息是「缺口一」的回灌产物 —— 说话的那个 Bot
                #      自己的回读器已经把这条回复写进共享账本了（kind="reply"），
                #      这里再写一遍会在房间时间线上出现**重复气泡**。
                #      它的作用只是「让本 Bot 的宿主流里看见这句话、宿主据此把对方
                #      登记成他者并建画像」，账本侧不需要它。
                if kind == "peer":
                    continue
                if kind == "member":
                    # ★ 2026-12-12 傀儡 Bot：``bot.<bot_id>`` = **某个 Bot 成员
                    #   以自己身份说的台词**（用户代傀儡开口时用的账号）。
                    #   发送方已经把这条台词写进时间线了 ⇒ 这里**不能再写一遍**
                    #   （否则同一个气泡出现两次）。宿主那边照样把发言人登记成
                    #   「他者」、建人物画像 —— 这条消息没被浪费。
                    continue
                if kind != "bot":
                    continue        # 只收 Bot 的回复（我方角色的话是"递出去"的，不回读）
                message_id = str(message.get("message_id") or "")
                if not message_id:
                    continue
                if _collect_floor:
                    _mtime = message_time(message)
                    if _mtime and _mtime <= _collect_floor:
                        continue        # 重置前的旧历史：不重新灌回账本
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
                # ★ 2026-12-09：剥掉「裸 [表情包] 尾巴」——模型在正文末尾自己写
                #    `[表情包]`（历史上下文里每条旧回复都带这个词，模型照抄）。
                #    ⚠️ 只剥**裸写法**，带冒号的 `[表情包: 标签]` 是给 LLM 看的图注、
                #    前端另有 stripImageCaption 处理，这里不动它（emoji_data 才是图）。
                #    ⚠️ 只在这里剥、不改 message_text()：去重/语音/收尾判定用的仍是
                #    宿主原文（它们按原文匹配），只让写进账本、给用户看的 content 干净。
                text = strip_bare_emoji_marker(text)
                # ★ 2026-12-05：宿主「回复」样式把中性种子拼进正文开头 ⇒
                #   先剥种子再走后续（剥掉的种子不进 quote，不是她引用的话）。
                text = strip_seed_prefix(text)
                # 纯图片消息必须保留：图片本体在 raw_message，正文用占位符入账。
                sticker_data = emoji_data_uri(message, self._instance_root)
                if not text and sticker_data:
                    text = "[图片]"
                if not text:
                    text = voice_component_text(message)
                if not text:
                    continue
                # ⚠️ 语音组件要在**剥引用之前**取好：剥引用可能把正文吃空
                #    （见下），那时再取就晚了。
                voice_uri = voice_data_uri(message, self._instance_root)
                # 2026-12-22：语音情绪留档（合成时按音频 sha256 暂存，这里挂到消息上）
                voice_emotion = ""
                voice_hash = voice_audio_hash(message, voice_uri) if voice_uri else ""
                if voice_hash:
                    try:
                        voice_emotion = await self._ledger.run(
                            self._ledger.get_voice_emotion, voice_hash
                        ) or ""
                    except Exception as exc:  # noqa: BLE001
                        self._log.warning("[聊天室] 语音情绪留档读取失败：%r", exc)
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
                # ★ 2026-12-28（方案 B，国强拍板）：**停止本轮 / 回档后到达的迟到回复
                #   直接丢弃，不写账本页面**。
                #   - 归属投递已被「停止本轮」取消（state=cancelled）⇒ 用户已经明确不要这一波；
                #   - 或归属幕已被「回到此处」作废（voided=1）⇒ 那一幕已经抹掉了。
                #   以前（12-07 方案 A）会把这种迟到回复照常画到页面上，实测症状：
                #   用户点了停止本轮 + 抹除剧情，页面还是冒出了 Bot 的回复，还把已作废
                #   的第 8 幕写脏了。现在不写账本、不记本轮发言、不收口，并回调插件把
                #   宿主 mai_messages 那一行删掉（否则宿主拼上下文/摘要还带着它）。
                #   记 merged_message 哨兵 ⇒ 之后每轮回读不再重判、不再刷日志。
                _drop_reason = ""
                if isinstance(reply_delivery, dict):
                    if str(reply_delivery.get("state") or "") == "cancelled":
                        _drop_reason = "cancelled"
                    else:
                        _dseg = str(reply_delivery.get("segment_id") or "")
                        if _dseg:
                            try:
                                if await self._ledger.run(self._ledger.segment_is_voided, _dseg):
                                    _drop_reason = "voided"
                            except Exception as exc:  # noqa: BLE001
                                self._log.debug(
                                    "[聊天室] 查归属幕是否作废失败（按未作废继续）：%r", exc
                                )
                if _drop_reason:
                    try:
                        await self._ledger.run(
                            self._ledger.record_merged_message,
                            message_id, f"drop_{_drop_reason}",
                        )
                    except Exception as exc:  # noqa: BLE001
                        self._log.warning(
                            "[聊天室] 记迟到回复丢弃标记失败（下轮会重判一次）：%r", exc
                        )
                    cb = getattr(self, "_on_voided_reply", None)
                    if cb is not None:
                        try:
                            await cb(
                                message_id=message_id,
                                segment_id=str((reply_delivery or {}).get("segment_id") or ""),
                                delivery_id=str((reply_delivery or {}).get("delivery_id") or ""),
                                reason=_drop_reason,
                                room_id=str(room_id or ""),
                                text=str(text or ""),
                            )
                        except Exception as exc:  # noqa: BLE001
                            self._log.warning("[聊天室] 迟到回复清理回调失败：%r", exc)
                    self._log.info(
                        "[聊天室] 丢弃迟到回复（%s）：Bot %s message=%s（不写账本）",
                        _drop_reason, self._bot_id[:12], message_id[:24],
                    )
                    continue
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
                                self._ledger.attach_voice, existing_id, voice_id, voice_emotion
                            )
                            if voice_hash:
                                await self._ledger.run(
                                    self._ledger.update_voice_archive_source,
                                    voice_hash, room_id, existing_id, voice_id,
                                    bot_id=self._bot_id,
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
                is_tool_image = text.strip() == "[图片]" and bool(sticker_data)
                segment_id = str((reply_delivery or {}).get("segment_id") or "")
                if not segment_id:
                    # 没有对应的投递（可能是历史消息）⇒ 挂到房间的"未归属"段
                    _offset = None
                    if self._offset_provider is not None:
                        try:
                            _value = self._offset_provider()
                            if asyncio.iscoroutine(_value):
                                _value = await _value
                            _offset = float(_value or 0.0)
                        except Exception:  # noqa: BLE001
                            _offset = None
                    segment_id = await self._ledger.run(
                        self._ledger.ensure_open_segment, room_id, _offset
                    )
                member_id = await self._member_id_for(account)
                # ── 「引用图片」不回显（2026-12-13 用户要求把概念整个删掉）────────
                # 症状：我发一张图 → 她「引用」我那条消息回话 → 宿主把被引那张图的
                #   image 段（hash 指向**我的原图**）原样塞进她的回复，正文给成
                #   `[图片：描述]` ⇒ 账本多收一条一模一样的图 ⇒ 页面看起来像
                #   「她把我的图发回来了」，且把我后续选图/发送的视线全搅乱。
                # 处置：这条的图**是别人发过的同一张**（MD5 一字不差）⇒ 不是她
                #   新画的图，是被引回显 ⇒ 丢图。若正文剥掉图片占位后一个字不剩
                #   （纯回显），连气泡都不写，但仍**收口投递**（否则她这波算没答，
                #   波次门控要白等 150 秒 —— 同 `blocked_echo` 的处理）。
                # ⚠️ 只认正文是 `[图片…]` 的真图片：
                #    · 表情包（`[表情包: …]`）反复发是正常表达，不碰；
                #    · 工具裸图（正文恰好 `[图片]`）也照判 —— 她**新画**的图不可能
                #      和别人的图 MD5 一样，判不中；反过来，被引回显若宿主没给描述、
                #      只留一个 `[图片]`，这里也能兜住。
                # ⚠️ **文字引用照旧**：`message.quote`（她引用了哪句话）照常入账，
                #   前端那个引用块不受影响 —— 用户要删的只是「引用图片」。
                if sticker_data and text.lstrip().startswith("[图片"):
                    _echo_src = await self._quoted_image_source(
                        str(room_id), str(member_id), sticker_data, message_time(message)
                    )
                    if _echo_src:
                        sticker_data = ""
                        _rest = text.strip()
                        _close = _rest.find("]")
                        if _close >= 0:
                            _rest = _rest[_close + 1:].strip()
                        if not _rest:
                            self._log.info(
                                "[聊天室] 「引用图片」不回显（被引 message=%s，本条 message=%s）",
                                _echo_src[:24], message_id[:24],
                            )
                            _rdid = str((reply_delivery or {}).get("delivery_id") or "")
                            if _rdid:
                                await self._ledger.run(self._ledger.mark_collected, _rdid)
                                _tid = str((reply_delivery or {}).get("turn_id") or "")
                                if _tid:
                                    await self._ledger.run(
                                        self._ledger.mark_wave_answered,
                                        _tid,
                                        int((reply_delivery or {}).get("wave") or 0),
                                        self._bot_id,
                                    )
                            # 留痕（同复读）：不记的话回读每轮重扫历史都会再判一次。
                            try:
                                await self._ledger.run(
                                    self._ledger.record_merged_message,
                                    message_id, "quoted_image",
                                )
                            except Exception as exc:  # noqa: BLE001
                                self._log.warning(
                                    "[聊天室] 记「引用图片」标记失败（下一轮会重判一次）：%r",
                                    exc,
                                )
                            continue
                        self._log.info(
                            "[聊天室] 「引用图片」只丢图、保留她自己的话（message=%s）",
                            message_id[:24],
                        )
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
                        _raw = base64.b64decode(sticker_data.split(",", 1)[1])
                        _md5 = hashlib.md5(_raw).hexdigest()
                    except Exception as exc:  # noqa: BLE001
                        self._log.debug(
                            "[聊天室] 同图去重解码失败，按新图保留（message=%s）：%r",
                            str(message_id)[:24], exc,
                        )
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
                                self._ledger.update_message_content,
                                same_id, ensure_inner_paragraph_breaks(text),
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
                # ⚠️ **复读串台护栏**（2026-12-07）：
                #   同轮里**别的 Bot**刚说过一句几乎一字不差的话 ⇒ 这条是复读
                #   （后答 Bot 把先答 Bot 那段话原样背了一遍）⇒ 不是她自己的发言
                #   ⇒ **不写账本**（不生成那条一模一样的气泡）+ 记日志。
                #   实测（2026-12-07 01:15 汤屋）：雏田说「小樱那样认真地夸我…」，
                #   小樱被判「被提及」强制唤起 ⇒ 逐字复述 ⇒ 两个 Bot 说了同一段话。
                #   ⚠️ 本护栏是**兜底**：宿主侧的根因补丁见 host_patches/补丁7。
                blocked_echo = False
                _turn_id = str((reply_delivery or {}).get("turn_id") or "")
                if _turn_id and kind == "bot":
                    try:
                        _rows = await self._ledger.run(self._ledger.turn_replies, _turn_id)
                    except Exception as exc:  # noqa: BLE001
                        self._log.warning("[聊天室] 查本轮发言失败（复读判定跳过）：%r", exc)
                        _rows = []
                    for _row in (_rows or []):
                        if str(_row.get("bot_id") or "") == self._bot_id:
                            continue        # 自己说的不算复读
                        _ratio = echo_similarity(str(_row.get("content") or ""), text)
                        if _ratio >= ECHO_SIMILARITY_THRESHOLD:
                            blocked_echo = True
                            self._log.warning(
                                "[聊天室] 检测到复读串台：Bot %s 复读了 %s 的话（相似度 %.2f）"
                                " ⇒ 不写账本（message=%s）",
                                self._bot_id[:12],
                                str(_row.get("nickname") or _row.get("bot_id") or "")[:12],
                                _ratio,
                                message_id[:24],
                            )
                            break
                if blocked_echo:
                    # ⚠️ 仍然收口：她**确实开口了**（平台消息已经发出去），只是内容是复读
                    #   ⇒ 不写账本、不排先看单（免得把复读再传给下一个 Bot），
                    #   但这一波要算她答过了（否则波次门控白等 150 秒超时）。
                    _reply_delivery_id = str((reply_delivery or {}).get("delivery_id") or "")
                    if _reply_delivery_id:
                        await self._ledger.run(
                            self._ledger.mark_collected, _reply_delivery_id
                        )
                        await self._ledger.run(
                            self._ledger.mark_wave_answered,
                            _turn_id,
                            int((reply_delivery or {}).get("wave") or 0),
                            self._bot_id,
                        )
                    # ⚠️ **判过复读必须留痕**（2026-12-07 实测）：这条**不写账本**，
                    #   不留痕的话回读每轮重扫历史都会再判一次、再打一条日志 ——
                    #   实测 01:15 那条复读从 03:54 起每 2 秒刷一次、刷了几千行。
                    #   并进 merged_message 表（target 记哨兵值，不指向任何真实消息）
                    #   ⇒ 上面「持久双胞胎去重」那一步直接跳过它，从此不再判、不再刷。
                    #   ⚠️ 这条本来就没写 message 表，所以时间线过滤不会误伤任何气泡。
                    try:
                        await self._ledger.run(
                            self._ledger.record_merged_message, message_id, "echo_blocked"
                        )
                    except Exception as exc:  # noqa: BLE001
                        self._log.warning(
                            "[聊天室] 记复读标记失败（下一轮会重判一次）：%r", exc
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
                        # ★ 2026-12-16（F-58）：宿主后处理偶发吞掉段首换行 ⇒
                        #   这里做最后一次「【 必须位于行首」兜底；正文一个字不改。
                        "content": ensure_inner_paragraph_breaks(text),
                        "quote": quoted,
                        "created_at": message_time(message),
                        "emoji_data": sticker_data or "",
                        "voice_emotion": voice_emotion,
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
                        self._ledger.attach_voice, message_id, voice_id, voice_emotion
                    )
                    # 2026-12-28：语音档案补来源Bot/来源聊天与消息关联
                    if voice_hash:
                        await self._ledger.run(
                            self._ledger.update_voice_archive_source,
                            voice_hash, room_id, message_id, voice_id,
                            bot_id=self._bot_id,
                        )
                elif text and written:
                    # ⚠️ 文本回复（还没带语音）**新写入**时，多盯 30 秒别停读
                    #    （2026-12-01 实测）：TTS 语音与文本是同一条回复拆成的
                    #    两条消息，语音那条晚几十毫秒才到。立刻停读 ⇒ 语音漏采，
                    #    直到下一条消息触发重读才补上，此时 300s 同文窗已过
                    #    ⇒ 语音原地复制一份、变重复气泡。
                    # ★ 2027-01-02 群聊体检 G-09（实机发现）：必须限定 written！
                    #   旧消息每轮被重扫都会走到这里续 30 秒 ⇒ _voice_pending 永不过期 ⇒
                    #   回读循环永久每秒重扫整条流（文字/群聊回复一次就触发）。
                    self._voice_pending[session_id] = (room_id, time.time() + 30.0)
                # ★ 2026-12-16（群聊补图漏采）：图片开关的补图是**回复收口之后**
                #   由插件再发一条（`_chatroom_send_image`，实测晚 36s）。群聊这边
                #   文本/语音一收口就没有 pending/grace ⇒ poll 提前 return ⇒
                #   那条图永远不进账本/时间线。
                # ★ 2026-12-17（私聊同病）：私聊靠「在途投递」兜底的假设对**收口之后**
                #   才到的补图/生图失败气泡不成立 —— 第 8 幕 10:30:48 回复收口，
                #   10:31:17 审核失败提示才发出去，此时已无在途 ⇒ 回读门槛关闭，
                #   失败气泡永远不进账本，用户只看到「图没了」。
                # ⇒ 私聊/群流统一在收到回复后再多盯 120s，靠 message_id 去重兜底，
                #   不会把老消息重写进账本；120s 覆盖常见生图延迟，超过仍可能漏。
                if written and room_id:
                    _until = time.time() + 120.0
                    _prev = self._voice_pending.get(session_id)
                    if not _prev or _until > float(_prev[1] or 0.0):
                        self._voice_pending[session_id] = (room_id, _until)
                if written:
                    collected += 1
                    self._collected += 1
                    if sticker_data:
                        self._log.info(
                            "[聊天室][图片回读] 图片已写入账本：message=%s room=%s segment=%s",
                            message_id[:24], room_id[:24], segment_id[:24],
                        )
                    # ★ 2026-12-09：记下「这条流上她自己开口了」⇒ 插件回读循环
                    #   poll 完立刻关阀 + 闭锁（不等 sweep 的 2 秒节奏）。
                    self._reply_sessions.add(session_id)
                    self._log.info(
                        "[聊天室] 收到回复（Bot %s）：%s", self._bot_id[:12], text[:40]
                    )
                    # ★ 2026-12-06「一条通道」：**接力塞正文已废掉**（用户拍板）。
                    #   现在只走一条通道 —— 把先答者的话作为**独立发言**投进后答者的
                    #   聊天流（见 ``_queue_see_for_later_waves``）。
                    #   ⚠️ 只有**新写进去**的才处理（append_message 按 message_id 去重
                    #      ⇒ 重复 poll 时 written=False ⇒ 不会重复投）。
                    reply_delivery_id = str((reply_delivery or {}).get("delivery_id") or "")
                    turn_id = str((reply_delivery or {}).get("turn_id") or "")
                    wave = int((reply_delivery or {}).get("wave") or 0)
                    # ① 记下「本轮这一波我说了什么」—— 先看单 / 看全单的内容都从这里取
                    if turn_id:
                        try:
                            await self._ledger.run(
                                self._ledger.record_turn_reply,
                                message_id=message_id,
                                turn_id=turn_id,
                                room_id=room_id,
                                wave=wave,
                                bot_id=self._bot_id,
                                member_id=member_id,
                                nickname=nickname or member_id,
                                content=text,
                                created_at=message_time(message),
                            )
                        except Exception as exc:  # noqa: BLE001
                            self._log.warning(
                                "[聊天室][时间锁] 记本轮发言失败（room=%s turn=%s wave=%s message=%s）：%r",
                                str(room_id or "")[:24], str(turn_id or "")[:24], wave,
                                str(message_id or "")[:24], exc,
                            )
                        # ② 排「先看单」：给本轮**后面波次**还没说完的 Bot
                        await self._queue_see_for_later_waves(
                            room_id=room_id,
                            turn_id=turn_id,
                            wave=wave,
                            message_id=message_id,
                            text=text,
                            nickname=nickname or member_id,
                        )
                    elif str(room_id or "").startswith("private_") and reply_delivery_id:
                        # 私聊没有 turn/wave；按这条 Bot 投递的共同起点结算，
                        # 多个并发私聊窗口取最新回复，不把窗口耗时相加。
                        try:
                            await self._ledger.run(
                                self._ledger.record_private_clock_reply,
                                reply_delivery_id, message_time(message), message_id,
                            )
                        except Exception as exc:  # noqa: BLE001
                            self._log.warning(
                                "[聊天室][时间锁] 私聊剧情时间结算失败（delivery=%s message=%s）：%r",
                                str(reply_delivery_id or "")[:24],
                                str(message_id or "")[:24], exc,
                            )
                    # ★ 2026-12-12 傀儡 Bot：这条私聊回复的**对方是傀儡** ⇒
                    #   回投一份进**她自己那条私聊流**（她必须听得见对面说了什么）。
                    #   ⚠️ 放在气泡合一之前：被并进前一条的分段也照投 ——
                    #   宁可她多收到一条，也绝不能让她漏掉后半句。
                    if str(room_id or "").startswith("private_") and reply_delivery:
                        await self._queue_back_for_puppet(
                            room_id=str(room_id or ""),
                            segment_id=str(segment_id or ""),
                            reply_delivery=reply_delivery,
                            message_id=str(message_id or ""),
                            text=str(text or ""),
                            member_id=str(member_id or ""),
                            nickname=str(nickname or ""),
                        )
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
                # ⚠️ **气泡合一兜底**（2026-12-07，用户实测「稀碎的气泡」）：
                #   宿主把一条回复拆成多个气泡发出来时（插件运行时正被宿主 file_watcher
                #   重启、钩子不在场的那一两秒），后续分段并进前一条
                #   ⇒ 聊天室时间线上**仍然只有一个气泡**。
                #   ⚠️ 只在**刚新建**这一行时并（written=True）⇒ 绝不会重复追加正文；
                #   ⚠️ 只并**纯文本**（无语音 / 无图片表情 / 无引用）⇒ 语音图片照旧不动；
                #   ⚠️ 判据在 ledger.find_split_continuation_target：
                #      同一房间 + 同一发言人 + 同一段 + 同一秒 + send_api 连号且更早。
                #   ⚠️ 记账（turn_reply / 先看单 / 收口）**照旧按原流程走完** ——
                #      这里只动「显示成几个气泡」，不改任何投递与接力逻辑。
                if written and text and not voice_uri and not sticker_data and not quoted:
                    try:
                        _merge_target = await self._ledger.run(
                            self._ledger.find_split_continuation_target,
                            room_id,
                            member_id,
                            segment_id,
                            message_id,
                            message_time(message),
                        )
                    except Exception as exc:  # noqa: BLE001
                        self._log.warning(
                            "[聊天室] 查气泡合一目标失败（照常保留气泡）：%r", exc
                        )
                        _merge_target = None
                    if _merge_target and _merge_target != message_id:
                        try:
                            _appended = await self._ledger.run(
                                self._ledger.append_message_content,
                                _merge_target,
                                text,
                            )
                            if _appended:
                                # ⚠️ 必须落库记「已并入」：回读每轮都重扫历史，
                                #   不记的话下一轮会把它当新消息再写一遍。
                                await self._ledger.run(
                                    self._ledger.record_merged_message,
                                    message_id,
                                    _merge_target,
                                )
                                self._log.info(
                                    "[聊天室] 气泡合一：%s 并入 %s"
                                    "（分段守卫没生效时的兜底）",
                                    message_id[:24],
                                    _merge_target[:24],
                                )
                            else:
                                self._log.warning(
                                    "[聊天室] 气泡合一失败（正文没接上，保留原气泡）：%s",
                                    message_id[:24],
                                )
                        except Exception as exc:  # noqa: BLE001
                            self._log.warning(
                                "[聊天室] 气泡合一出错（保留原气泡）：%r", exc
                            )
        # ★ 2026-12-21：恢复「单个 Bot 回复等待上限」保险丝（用户拍板）。
        #   口径：单个 Bot 各自计时；群聊中任一 Bot 递出后到点还没回 ⇒
        #   ledger.timeout_stale_room_deliveries 把**这一幕整幕收口**（不留僵尸在途单），
        #   前端按「expected 有人没回」判剧情残缺、锁定窗口、给友好提示，
        #   由用户手动点「回到此处」重试 —— **插件不自动截断剧情**。
        #   与 2026-12-07 被删的旧保险丝区别：
        #     - 旧版只标本 Bot 自己的单、波次门控把它当「说完」⇒ 下一个 Bot 抢话；
        #     - 新版整幕收口 + 前端残缺锁定，绝不抢话。
        #   迟到回复仍按 recent_collect_targets 宽限期补采（不制造孤儿）。
        try:
            stale_room = await self._ledger.run(
                self._ledger.timeout_stale_room_deliveries,
                self._bot_id,
                self._bot_reply_timeout_seconds,
            )
            if stale_room:
                self._log.info(
                    "[聊天室][群聊超时] 幕 %s 整幕收口 %d 张单（Bot %s 超时）",
                    ",".join(sorted({str(r.get("segment_id"))[:8] for r in stale_room}))[:60],
                    len(stale_room), self._bot_id[:12],
                )
        except Exception as exc:  # noqa: BLE001 - 保险丝失败不能拖垮回读循环
            self._log.warning("[聊天室][群聊超时] 保险丝执行失败：%r", exc)
        # ★ 收口检查已挪到 poll 最前面（见上）—— 放在这里会被「没有待收投递
        #   就提前 return」的门槛跳过，静默者就永远收不到看全单。
        # ⚠️ **孤儿投递收尾**：被删房间的遮蔽旁白递出并终态后，把行清掉
        #    （用户拍板：删除房间的数据永远消失，不残留）。
        await self._cleanup_orphans_after_poll()
        return collected

    async def _cleanup_orphans_after_poll(self) -> None:
        """F-34：孤儿投递清理失败要留 warning + 计数，不再裸 pass。"""
        try:
            await self._ledger.run(self._ledger.cleanup_orphan_deliveries)
        except Exception as exc:  # noqa: BLE001
            self._orphan_cleanup_failures = int(getattr(self, "_orphan_cleanup_failures", 0)) + 1
            if self._orphan_cleanup_failures <= 5 or self._orphan_cleanup_failures % 100 == 0:
                self._log.warning(
                    "[聊天室] 清理孤儿投递失败（累计 %d 次）：%r",
                    self._orphan_cleanup_failures, exc,
                )

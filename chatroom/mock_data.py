# -*- coding: utf-8 -*-
"""麦麦聊天室 · 演示数据（壳阶段原样搬过来，**内容一字未改**）。

**基本无 IO**：不联网、无宿主依赖 => 可离线单测；磁盘读只有两处媒体文件夹
（缺失/为空时静默跳过，见 _load_media_folder）：
``chatroom/mock_media/``（演示图/音投放）与 ``<MaiBot 根>/data/emoji``
（**真实表情包库**，2026-11-29，路径由本文件位置推导、不写死盘符）。
演示媒体素材：内置的（IMAGE_POOL 画笔款 / VOICE_POOL 提示音）在**内存里用标准库现合成**，
不落盘、参数写死 ⇒ 每次启动都是同一份；文件夹投放的素材按文件名排序插在池子**最前面**
（图片进 IMAGE_POOL、音频进 VOICE_POOL，按扩展名分拣）；
EMOJI_POOL 整池来自真实库，没有内置垫底。
⚠️ 模块级常量里的可变对象是**同一个对象**（踩坑 33）——
   登记表必须是**自己的副本**，改一个角色的名字不许改坏常量本身。
   （壳阶段 plugin.py:352 已有这个纪律，本模块沿用）

本模块只提供**出厂演示数据**；正式版接真数据源后，
这里的角色/房间会被账本里的真实记录取代（见 08 文档 §2.1 的逐项映射表）。
"""
from __future__ import annotations

import base64
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

VERSION = "0.1.0"

STATUS_READY = "ready"

STATUS_GATEWAY_OFF = "gateway_off"

STATUS_STOPPED = "stopped"

STATUS_LABELS = {
    STATUS_READY: "可接入",
    STATUS_GATEWAY_OFF: "未启用网关",
    STATUS_STOPPED: "未运行",
}

# 假回复的播放节奏（前端按 delay_seconds 逐个放出来）。
# 2026-11-29 用户拍板：mock 的用途是**测 UI**，亚秒级节奏即可。
# 旧「拟真节奏」（点名 23s / 自发 50s）已废——要恢复改这四个数就行。
DELAY_NAMED_SECONDS = 0.3

DELAY_SPONTANEOUS_SECONDS = 0.6

DELAY_MIN_SECONDS = 0.1

DELAY_MAX_SECONDS = 1.0

MEMBER_POOL: List[Dict[str, Any]] = [
    {
        "member_id": "role_naruto",
        "kind": "user_role",
        "display_name": "鸣人",
        "persona_label": "漩涡鸣人",
        "sort_order": 1,
        "status": None,
        "status_label": "我饰演",
        "bot_id": None,
        "bot_name": None,
        "avatar": "🧑",
        "editable": True,
    },
    {
        "member_id": "role_sasuke",
        "kind": "user_role",
        "display_name": "佐助",
        "persona_label": "宇智波佐助",
        "sort_order": 2,
        "status": None,
        "status_label": "我饰演",
        "bot_id": None,
        "bot_name": None,
        "avatar": "😤",
        "editable": True,
    },
    {
        "member_id": "bot_hinata",
        "kind": "bot",
        "display_name": "雏田",
        "persona_label": "日向雏田",
        "sort_order": 1,
        "status": STATUS_READY,
        "status_label": STATUS_LABELS[STATUS_READY],
        "bot_id": "7465370ac85c480e84eca97e1a0fc606",
        "bot_name": "麦麦一号",
        "avatar": "🌸",
        "editable": False,
    },
    {
        "member_id": "bot_sakura",
        "kind": "bot",
        "display_name": "小樱",
        "persona_label": "千手小樱",
        "sort_order": 3,
        "status": STATUS_STOPPED,
        "status_label": STATUS_LABELS[STATUS_STOPPED],
        "bot_id": "478de351a42d4ae59a4f1ed9a6a0c2b3",
        "bot_name": "麦麦二号",
        "avatar": "🍑",
        "editable": False,
    },
    # ── 私聊专用 Bot：为了让「最近聊过排序」有东西可看而加 ──
    # 三个接入状态各一个，界面上能对照展示（不塞进群聊房间，两种模式数据分开）。
    {
        "member_id": "bot_kakashi",
        "kind": "bot",
        "display_name": "卡卡西",
        "persona_label": "旗木卡卡西",
        "sort_order": 4,
        "status": STATUS_READY,
        "status_label": STATUS_LABELS[STATUS_READY],
        "bot_id": "11111111111111111111111111111111",
        "bot_name": "麦麦三号",
        "avatar": "😷",
        "editable": False,
    },
    {
        "member_id": "bot_ino",
        "kind": "bot",
        "display_name": "井野",
        "persona_label": "山中井野",
        "sort_order": 5,
        "status": STATUS_GATEWAY_OFF,
        "status_label": STATUS_LABELS[STATUS_GATEWAY_OFF],
        "bot_id": "22222222222222222222222222222222",
        "bot_name": "麦麦四号",
        "avatar": "🌼",
        "editable": False,
    },
    {
        "member_id": "bot_shikamaru",
        "kind": "bot",
        "display_name": "鹿丸",
        "persona_label": "奈良鹿丸",
        "sort_order": 6,
        "status": STATUS_STOPPED,
        "status_label": STATUS_LABELS[STATUS_STOPPED],
        "bot_id": "33333333333333333333333333333333",
        "bot_name": "麦麦五号",
        "avatar": "☁️",
        "editable": False,
    },
]

_IDENTITY: Dict[str, Tuple[str, str]] = {
    "role_naruto": ("webui", "user.naruto"),
    "role_sasuke": ("webui", "user.sasuke"),
    "bot_hinata": ("webui", "bot.7465370ac85c480e84eca97e1a0fc606"),
    "bot_sakura": ("webui", "bot.478de351a42d4ae59a4f1ed9a6a0c2b3"),
    "bot_kakashi": ("webui", "bot.11111111111111111111111111111111"),
    "bot_ino": ("webui", "bot.22222222222222222222222222222222"),
    "bot_shikamaru": ("webui", "bot.33333333333333333333333333333333"),
}

for _member in MEMBER_POOL:
    _member["platform"], _member["account"] = _IDENTITY[_member["member_id"]]

MANAGED_BOTS: List[Dict[str, Any]] = [
    {
        "bot_id": "7465370ac85c480e84eca97e1a0fc606",
        "bot_name": "麦麦一号",
        "peer_member_id": "bot_hinata",
    },
    {
        "bot_id": "478de351a42d4ae59a4f1ed9a6a0c2b3",
        "bot_name": "麦麦二号",
        "peer_member_id": "bot_sakura",
    },
    {
        "bot_id": "11111111111111111111111111111111",
        "bot_name": "麦麦三号",
        "peer_member_id": "bot_kakashi",
    },
    {
        "bot_id": "22222222222222222222222222222222",
        "bot_name": "麦麦四号",
        "peer_member_id": "bot_ino",
    },
    {
        "bot_id": "33333333333333333333333333333333",
        "bot_name": "麦麦五号",
        "peer_member_id": "bot_shikamaru",
    },
]

NARRATOR: Dict[str, Any] = {
    "member_id": "narrator",
    "kind": "narrator",
    "display_name": "剧情旁白",
    "persona_label": "旁白",
    "sort_order": 0,
    "status": None,
    "status_label": "系统",
    "bot_id": None,
    "bot_name": None,
    "avatar": "📖",
    "editable": False,
    # 平台同样是 `webui`（自定义平台会被适配器名单拦掉）；账号用 G2 实测脚本里的
    # 那个 `g1_narrator` —— **平台 + 账号必须永久固定**，否则旁白会裂成两张名片。
    "platform": "webui",
    "account": "g1_narrator",
    "fixed": True,
}

_SEED_MEMBER_MAP: Dict[str, Dict[str, Any]] = {
    member["display_name"]: member for member in MEMBER_POOL
}

_SEED_MEMBER_MAP[NARRATOR["display_name"]] = NARRATOR

_MESSAGE_COUNTER = {"n": 0}

def _build_segment(
    seq: int,
    kind: str,
    rows: List[Tuple[str, str, str, float]],
) -> Dict[str, Any]:
    """把一段的原始行组装成段结构。

    ``rows`` 每项是 ``(发言人显示名, 消息类型, 正文, 相对秒数)``，
    顺序即时间线上的顺序：**我方的台词在前，这一轮的 Bot 回复在后**。

    ``kind``：
      * ``normal`` —— 普通对话段（我方台词 + Bot 回复）
      * ``plot``   —— 剧情段（时光机生成），发言人是固定身份「剧情旁白」
    """
    messages: List[Dict[str, Any]] = []
    for speaker, msg_kind, content, offset in rows:
        member = _SEED_MEMBER_MAP.get(speaker)
        if member is None:
            continue
        _MESSAGE_COUNTER["n"] += 1
        messages.append(
            {
                "message_id": f"seed_{_MESSAGE_COUNTER['n']:03d}",
                "speaker_member_id": member["member_id"],
                "speaker_name": member["display_name"],
                "speaker_kind": member["kind"],
                "kind": msg_kind,
                "content": content,
                "time": _clock(offset),
            }
        )
    # 分隔符「第 N 幕（YYYY/M/D）」用（2026-12-01）：演示数据不落盘，
    # 段时刻按段内第一行的相对偏移现算（与消息上的 HH:MM 同一套基准）。
    first_offset = rows[0][3] if rows else 0.0
    created_at = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + first_offset)
    )
    return {
        "seq": seq,
        "kind": kind,
        "voided": False,
        "created_at": created_at,
        "messages": messages,
    }

ROOMS: List[Dict[str, Any]] = [
    {
        "room_id": "room_ramen",
        "name": "拉面店门口",
        "mode": "stage",
        "created_at": "2026-11-22 19:12",
        "member_ids": ["role_naruto", "role_sasuke", "bot_hinata", "bot_sakura"],
    },
    {
        "room_id": "room_mission",
        "name": "任务分配室",
        "mode": "stage",
        "created_at": "2026-11-22 19:20",
        "member_ids": ["role_naruto", "role_sasuke", "bot_sakura"],
    },
    {
        "room_id": "room_school",
        "name": "忍者学校",
        "mode": "stage",
        "created_at": "2026-11-22 19:31",
        "member_ids": ["role_naruto", "role_sasuke", "bot_hinata"],
    },
]

REPLY_TEMPLATES: Dict[str, List[str]] = {
    "bot_hinata": [
        "「{echo}」……鸣人君，别、别介意，我不在意这些的。",
        "那个……{echo}——听起来是件开心的事呢。",
        "呜……{echo}。不过，请不要再打架了，好吗？",
        "「{echo}」……我、我会记住的。",
    ],
    "bot_sakura": [
        "……你们俩能不能别在拉面店门口吵。",
        "喂！{echo}——这种事要一起扛啦，笨蛋。",
        "{echo}？哼，我可不会输给这种小场面。",
    ],
    "bot_kakashi": [
        "「{echo}」……嗯，有点意思。",
        "抱歉我迟到了，路上遇到点小麻烦。{echo}？",
        "{echo}——这种事，交给我吧。",
    ],
    "bot_ino": [
        "喂喂，{echo}——这可是都听说了哦。",
        "别小看山中一族的心转身之术，{echo}瞒不过我。",
        "哼，井野我可不会输给你。",
    ],
    "bot_shikamaru": [
        "「{echo}」……真麻烦。",
        "啊——{echo}这种事，想想都累。",
        "算了，反正也没什么大不了的。",
    ],
}

# 2026-11-29 清理：STICKER_POOL（「捂脸/点头/叉腰」文本标签词表）随
# 「【表情包·XX】」文本占位一起废除——表情包一律走真实表情包池 EMOJI_POOL。

def _clock(offset_seconds: float = 0.0) -> str:
    """返回 HH:MM 形式的假时刻。"""
    return time.strftime("%H:%M", time.localtime(time.time() + offset_seconds))


# ── 演示媒体素材（2026-11-29）────────────────────────────────────────
# mock 假回复偶尔带一张图 / 一段语音，用来零 token 测图片气泡和语音播放器。
# 与 REPLY_TEMPLATES 同理：固定内容，只是拼成 data URI。

def _make_png(painter) -> str:
    """56×56 RGBA PNG data URI。``painter(x, y) -> (r, g, b, a)``。"""
    import base64
    import zlib

    size = 56
    raw = bytearray()
    for y in range(size):
        raw.append(0)          # filter: None
        for x in range(size):
            raw.extend(painter(x, y))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            len(data).to_bytes(4, "big")
            + body
            + (zlib.crc32(body) & 0xFFFFFFFF).to_bytes(4, "big")
        )

    ihdr = (
        size.to_bytes(4, "big") + size.to_bytes(4, "big")
        + bytes([8, 6, 0, 0, 0])          # 8bit RGBA
    )
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _paint_sun(x: int, y: int):
    """奶黄底 · 橙色笑脸。"""
    if (x - 28) ** 2 + (y - 28) ** 2 <= 15 * 15:
        if (x - 22) ** 2 + (y - 24) ** 2 <= 4 or (x - 34) ** 2 + (y - 24) ** 2 <= 4:
            return (120, 60, 10, 255)                     # 眼睛
        if y == 35 and 24 <= x <= 32:
            return (120, 60, 10, 255)                     # 嘴
        return (255, 170, 60, 255)                        # 脸
    return (255, 236, 150, 255)                           # 底


def _paint_heart(x: int, y: int):
    """粉底 · 红心。"""
    in_heart = (
        (x - 21) ** 2 + (y - 23) ** 2 <= 8 * 8
        or (x - 35) ** 2 + (y - 23) ** 2 <= 8 * 8
        or (22 <= y <= 42 and abs(x - 28) <= int((42 - y) * 0.85))
    )
    return (232, 78, 108, 255) if in_heart else (255, 222, 232, 255)


def _paint_flower(x: int, y: int):
    """天蓝底 · 粉花黄蕊。"""
    import math

    for k in range(5):
        ang = math.pi / 2 + k * 2 * math.pi / 5
        px, py = 28 + 13 * math.cos(ang), 28 - 13 * math.sin(ang)
        if (x - px) ** 2 + (y - py) ** 2 <= 9 * 9:
            return (255, 152, 192, 255)                   # 花瓣
    if (x - 28) ** 2 + (y - 28) ** 2 <= 8 * 8:
        return (255, 212, 92, 255)                        # 花蕊
    return (222, 240, 255, 255)                           # 底


def _make_tone(notes: List[Tuple[float, float]], rate: int = 8000) -> str:
    """短提示音 data URI（8bit 单声道 WAV）。``notes`` = [(频率 Hz, 秒), ...]。"""
    import base64
    import io
    import math
    import wave

    frames = bytearray()
    for freq, dur in notes:
        n = int(rate * dur)
        for i in range(n):
            env = 1.0 - i / n
            v = math.sin(2 * math.pi * freq * (i / rate)) * env * 0.35
            frames.append(int(128 + 127 * v))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return "data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode()


# ── 演示媒体文件夹（2026-11-29）──────────────────────────────────────
# 往 chatroom/mock_media/ 丢素材文件即进池子，按文件名排序插到内置**前面**：
# 图片（png/jpg/jpeg/gif/webp）进 IMAGE_POOL，音频（mp3/wav/ogg）进 VOICE_POOL，
# 两个池子各扫各的扩展名白名单，互不混入。任意尺寸，大到走分片也照常。
# 文件夹不存在/为空 = 各自只剩内置（图 3 张 / 音 2 条）。
_MOCK_MEDIA_DIR = Path(__file__).resolve().parent / "mock_media"
# 真实表情包库（2026-11-29）：mock 素材直接取 MaiBot 自己的 emoji 数据目录，
# 路径由本文件位置推导（…/plugins/maiknock/chatroom/ 往上 3 级 = MaiBot 根），
# 不写死盘符。只读不写。目录缺失/为空 = EMOJI_POOL 空、触发词静默不出图。
_EMOJI_DIR = Path(__file__).resolve().parents[3] / "data" / "emoji"
_IMAGE_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_AUDIO_MIME_BY_EXT = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
}


def _load_media_folder(mime_by_ext: Dict[str, str], folder: Path) -> List[str]:
    """按扩展名白名单把文件夹素材读成 data URI 列表（文件名升序，忽略其余文件）。"""
    out: List[str] = []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return out
    for path in entries:
        if not path.is_file():
            continue
        mime = mime_by_ext.get(path.suffix.lower())
        if not mime:
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        out.append(f"data:{mime};base64," + base64.b64encode(data).decode())
    return out


IMAGE_POOL: List[str] = _load_media_folder(_IMAGE_MIME_BY_EXT, _MOCK_MEDIA_DIR) + [
    _make_png(_paint_sun),
    _make_png(_paint_heart),
    _make_png(_paint_flower),
]

VOICE_POOL: List[str] = _load_media_folder(_AUDIO_MIME_BY_EXT, _MOCK_MEDIA_DIR) + [
    _make_tone([(880.0, 0.28)]),                          # 叮
    _make_tone([(660.0, 0.22), (880.0, 0.30)]),           # 咚—叮
]

# 真实表情包池（2026-11-29）：整池来自 data/emoji/（gif/jpg/png/webp，文件名
# 升序定序号）。没有内置垫底——空目录就是空池，「发表情包N」不出图。
EMOJI_POOL: List[str] = _load_media_folder(_IMAGE_MIME_BY_EXT, _EMOJI_DIR)


# ── 固定触发台词（2026-11-29）────────────────────────────────────────
# 用户台词里出现触发词时，假回复**确定性**带上对应媒体（不掷骰）。
# 「发图片」= 池子第 1 张，「发图片3」= 第 3 张（1-based，越界钳到最后一张）；
# 「发语音N」同理；「发表情包N」= 真实表情包池（EMOJI_POOL）第 N 张，同款规则。
# 群聊 / 私聊两条 mock 链路共用。改触发词只动下面三个正则。
_TRIGGER_IMAGE_RE = re.compile(r"发图片(\d*)")
_TRIGGER_VOICE_RE = re.compile(r"发语音(\d*)")
_TRIGGER_EMOJI_RE = re.compile(r"发表情包(\d*)")


def parse_media_triggers(text: str) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """从用户台词解析媒体触发词 -> (图片序号, 语音序号, 表情包序号)。

    序号 1-based；没触发则对应项为 None。纯函数，可离线单测。
    同一触发词写多次时以**第一次**出现为准。
    """
    t = text or ""

    def _idx(match: Optional[re.Match]) -> Optional[int]:
        if match is None:
            return None
        return int(match.group(1)) if match.group(1) else 1

    return (
        _idx(_TRIGGER_IMAGE_RE.search(t)),
        _idx(_TRIGGER_VOICE_RE.search(t)),
        _idx(_TRIGGER_EMOJI_RE.search(t)),
    )

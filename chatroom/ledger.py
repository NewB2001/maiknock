# -*- coding: utf-8 -*-
"""麦麦聊天室 · 共享账本（SQLite 读写层）。

**这是什么**：跨 Bot 交换消息的**唯一**载体。
宿主插件的所有 `chat.*` / `message.*` 能力都是 **current-bot scoped**，
插件之间也没有直接调用通道 ⇒ 想让「一号的中控」和「二号的代理实例」说话，
只能靠一份**大家都读写得到的文件**。

**放哪**：所有 Bot 的 `data/` 之外（铁律：不动 Bot 的数据目录），
由插件配置 `[chatroom].ledger_path` 指定，**所有参与的 Bot 必须配成同一个**。

**并发**（多个 Bot 的 Runner 进程同时写一个 SQLite 文件 ⇒ 必须）：
- ``journal_mode = WAL`` —— 写不阻塞读
- ``busy_timeout = 5000`` —— 撞锁等 5 秒，而不是立刻报错
- 事务尽量短 —— 一条消息一个事务，**不要把网络 IO 包在事务里**
- ``database is locked`` ⇒ 重试 3 次，退避 50 / 100 / 200 ms
- **DDL 只在启动时做一次**（``CREATE TABLE IF NOT EXISTS``），别在热路径上跑

**账本不是唯一真相**：Bot 库里的原始消息是另一份。
两者不一致时（账本写失败、进程被 kill）**以 Bot 库为准**，账本可以重放重建
（`delivery.baseline_ts` 给了重放的起点）。

**纯逻辑模块**：无宿主导入 ⇒ 可离线单测。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .mediaref import media_chunk_count, pack_media
from .mediastore import (
    MediaStore,
    THUMB_MIMES,
    apply_gc_blobs,
    build_data_uri,
    collect_gc_candidates,
    data_uri_chunk_count,
    ext_for_mime,
    gc_unreferenced_media,
    mark_pending_ref,
    normalize_mime,
    orphan_voice_ids,
    parse_data_uri,
    store_data_uri,
)
from .readstate import ReadStateMixin
from .mock_data import NARRATOR
from .textfmt import ensure_inner_paragraph_breaks

#: 投递任务的状态机
DELIVERY_PENDING = "pending"
DELIVERY_DELIVERED = "delivered"
DELIVERY_COLLECTED = "collected"
DELIVERY_TIMEOUT = "timeout"
DELIVERY_CANCELLED = "cancelled"

#: 持久化故障摘要治理：同类错误聚合，15 分钟无复发后退出醒目提示，14 天过期。
#: 2026-12-02 用户拍板：30 → 15 分钟，故障提示更快退场。
ERROR_NOTICE_QUIET_SECONDS = 15 * 60
ERROR_NOTICE_RETENTION_SECONDS = 14 * 24 * 60 * 60
ERROR_NOTICE_MAX_ROWS = 200
ERROR_NOTICE_OVERFLOW_ID = "__error_notice_overflow__"

#: 旁白成员的固定 member_id（与 `mock_data.NARRATOR` 同一份真源，别抄字面量）
NARRATOR_MEMBER_ID = str(NARRATOR["member_id"])

#: 账本结构版本（2026-12-24 P2-2）：每次改表/索引/迁移递增并写进 meta 记录迁移历史。
#: 2026-12-29：加 personality_preset（人格库，全局一份）→ 6 → 7。
#: 2026-12-30：加 ref_images（参考图引用列：character_appearance / character_dynamic_appearance /
#: wardrobe_outfit 三张造型表）→ 7 → 8。
#: 2027-01-02：character_dynamic_appearance 加 history_json（随剧情变化造型的「上一套/下一套」历史栈）→ 8 → 9。
SCHEMA_VERSION = 9

#: 2027-01-02：「随剧情变化」历史栈最多保留几套（当前 + 前 2 套 = 共 3 套）。
DYNAMIC_HISTORY_LIMIT = 3

#: 「人物造型窗口」的五个字段（2026-12-20，顺序即需求文档里的顺序）。
#: ⚠️ 这张表是**按 Bot** 的：同一只 Bot 跨房间 / 跨聊天流共用一份。
APPEARANCE_FIELDS = ("gender", "age", "body", "hair", "clothing")

#: 参考图（2026-12-30 图生图）：每行造型数据最多挂几张参考图（衣橱 / 角色造型 / 随剧情变化统一）。
REF_IMAGE_LIMIT = 5
#: 参考图引用列（三种造型表同名列）：JSON 数组，元素为公账媒体指纹（64 位 sha256 hex）；
#: 空串 = 没有参考图。图片本体永远不落表（存公账 media_blob + media/ 文件）。
REF_IMAGES_COLUMN = "ref_images"


def normalize_ref_image_id(value: Any) -> str:
    """参考图指纹校验：只收 64 位小写 sha256 hex；不合法返回空串。"""
    digest = str(value or "").strip().lower()
    if len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
        return digest
    return ""


def parse_ref_images(raw: Any) -> List[str]:
    """解析造型行的参考图引用列（JSON 数组 / 已是列表）→ 去重保序的指纹列表；坏数据当空。"""
    if isinstance(raw, (list, tuple)):
        items: Any = list(raw)
    else:
        text = str(raw or "").strip()
        if not text:
            return []
        try:
            items = json.loads(text)
        except Exception:  # noqa: BLE001 - 坏数据按没有参考图处理
            return []
        if not isinstance(items, list):
            return []
    out: List[str] = []
    seen = set()
    for item in items:
        digest = normalize_ref_image_id(item)
        if digest and digest not in seen:
            seen.add(digest)
            out.append(digest)
    return out


def dump_ref_images(refs: Any) -> str:
    """参考图指纹列表 → 落列的 JSON 文本（最多前 REF_IMAGE_LIMIT 张；空列表存空串）。"""
    ids = parse_ref_images(refs)[:REF_IMAGE_LIMIT]
    return json.dumps(ids, ensure_ascii=False) if ids else ""


# ── 2027-01-02：「随剧情变化」最近 3 次变化的历史记录（上一套 / 下一套只用来回顾） ──
# 结构：{"snapshots": [最旧 ... 最新], "index": 当前正在回顾第几条}
# 每个快照 = {gender, age, body, hair, clothing, ref_images: [sha...]}。
# 就是一份历史记录，没有游标截断、没有「未来分支」：
#   - 每次真实变化（手动改五要素 / 参考图、剧情自动换装）只追加一条，超出 3 条顶掉最老的；
#   - 点上一套 / 下一套：只移动 index 并把该条写回生效，**不新增、不删除任何历史记录**；
#   - 回顾到旧记录后再手动改：照样只追加一条新记录，之前存着的一条都不删。

def dynamic_snapshot(five: Any, refs: Any) -> Dict[str, Any]:
    """五要素 + 参考图指纹 → 一份规范化历史快照。"""
    d = dict(five or {})
    return {
        field: str(d.get(field) or "").strip() for field in APPEARANCE_FIELDS
    } | {"ref_images": parse_ref_images(refs)}


def parse_dynamic_history(raw: Any) -> Dict[str, Any]:
    """解析 history_json；坏数据 / 空值回落空栈。"""
    empty: Dict[str, Any] = {"snapshots": [], "index": 0}
    text = str(raw or "").strip()
    if not text:
        return empty
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001
        return empty
    if not isinstance(data, dict):
        return empty
    items = data.get("snapshots")
    if not isinstance(items, list) or not items:
        return empty
    snaps: List[Dict[str, Any]] = []
    for it in items[-DYNAMIC_HISTORY_LIMIT:]:
        if not isinstance(it, dict):
            continue
        snaps.append(dynamic_snapshot(it, it.get("ref_images")))
    if not snaps:
        return empty
    try:
        idx = int(data.get("index") or 0)
    except (TypeError, ValueError):
        idx = 0
    idx = max(0, min(idx, len(snaps) - 1))
    return {"snapshots": snaps, "index": idx}


def dump_dynamic_history(hist: Dict[str, Any]) -> str:
    """历史栈 → 落列 JSON（空栈存空串）。"""
    snaps = list((hist or {}).get("snapshots") or [])[-DYNAMIC_HISTORY_LIMIT:]
    if not snaps:
        return ""
    idx = max(0, min(int((hist or {}).get("index") or 0), len(snaps) - 1))
    return json.dumps({"snapshots": snaps, "index": idx},
                      ensure_ascii=False, separators=(",", ":"))

# ---------------------------------------------------------------------------
# 2026-12-20：聊天气泡「开屏即出图」的小图。
#
# 病根：大图（> MEDIA_INLINE_MAX_CHARS）在 _page_message 里只带 ref + 分片数，
#      气泡先显示空 <img> + "图片加载中…"，要等前端按片取回拼好才显图 ⇒
#      页面刚打开就闪一堆破图图标 + 加载提示。
# 解法：账本行本来就有完整 base64，这里顺手缩一张 WebP 随时间线一起下发
#      ⇒ 气泡开屏就有图；点开放大时才去拉原图。
# 尺寸：气泡最大显示 228×420px（见 index.html）；小图按 1.25 倍超采样
#      285×525 / quality 75 生成，避免竖图被拉宽后发糊。
# 体积：宿主单条 JSON 上限 512 KiB，bootstrap 预算 380 KiB ⇒ 这里做两层闸：
#      单张 ≤ 24000 字符（超了降规格重做），整条时间线累计 ≤ 150000 字符
#      （超了后续消息不带小图，前端退回旧的按片取路径）。
# 缓存：按 data URI 的 sha256 缓存，最多 128 张（LRU 近似），避免每次重绘重算。
# ---------------------------------------------------------------------------
THUMB_MAX_CHARS = 24_000
THUMB_TOTAL_BUDGET = 150_000
THUMB_CACHE_LIMIT = 128
_thumb_cache: Dict[str, str] = {}
_thumb_lock = threading.Lock()


def _thumb_uri(data_uri: str) -> str:
    """把一张图片的 data URI 缩成气泡能直接显示的小图 data URI；失败返回空串。"""
    raw_uri = str(data_uri or "")
    if not raw_uri.startswith("data:image/") or "," not in raw_uri:
        return ""
    key = hashlib.sha256(raw_uri.encode("utf-8", "ignore")).hexdigest()
    with _thumb_lock:
        hit = _thumb_cache.get(key)
        if hit is not None:
            return hit
    try:
        from io import BytesIO

        from PIL import Image  # 宿主 Python 自带 Pillow；缺失时走旧路径，不影响启动

        encoded = raw_uri.split(",", 1)[1]
        with Image.open(BytesIO(base64.b64decode(encoded))) as image:
            image.load()
            image = image.convert("RGB") if image.mode not in ("RGB", "RGBA", "L") else image
            image.thumbnail((285, 525))
            payload = ""
            for size, quality in (((285, 525), 75), ((228, 420), 68), ((160, 280), 58)):
                image.thumbnail(size)
                buf = BytesIO()
                image.save(buf, format="WEBP", quality=quality)
                candidate = base64.b64encode(buf.getvalue()).decode("ascii")
                if len(candidate) <= THUMB_MAX_CHARS:
                    payload = candidate
                    break
            if not payload:
                return ""
        result = "data:image/webp;base64," + payload
    except Exception:
        return ""
    with _thumb_lock:
        if key not in _thumb_cache:
            if len(_thumb_cache) >= THUMB_CACHE_LIMIT:
                _thumb_cache.pop(next(iter(_thumb_cache)))
            _thumb_cache[key] = result
    return result

#: **只读单 / 静默回退命令单** —— 递出去之后**不期待任何回复**，永远不会让 Bot 开口。
#: ★ 2026-12-06 用户拍板：它们**不算「在途」**（「回到此处」不该被它们挡住）。
#:   实测根因：全项目唯一会把投递标 collected 的地方是「有回复归属到这条投递」，
#:   而这些单**永远不会有回复** ⇒ 它们一律停在 ``delivered`` 熬满 150 秒超时
#:   ⇒ 把「回到此处」白锁约 150 秒；「回到此处」自己投的 ``/mktl sback``
#:   回退命令单同理 ⇒ **上一次「回到此处」挡住下一次**（自锁）。
#: ⚠️ 必须**精确判断**而不是子串（与 ``worker.py`` 同一口径）：
#:   实测 ``line_no_listen_tag`` 这类普通接话单恰好含 ``_listen`` 子串。
#: ⚠️ **旁白单不在此列**（``{段}_d{seq}``、turn_id 空）：旁白期待接话，
#:   她在别的台词单开着阀时收到旁白仍可能开口 ⇒ 照旧算在途、照旧挡住。
#: ⚠️ 时光机跨 Bot 的 ``_xmktl`` 命令单也**不在此列**：它带剧情正文，
#:   对方执行后会自己开口 ⇒ 照旧算在途。
_INFLIGHT_EXEMPT_RES = (
    re.compile(r"^see_[0-9A-Za-z_]+$"),                 # 先看单 / 看全单 / 先答者补投单
    re.compile(r"_listen\d+_[0-9A-Za-z_]+$"),           # 用户台词旁听单（未勾选的 Bot）
    re.compile(r"^truncp?_[0-9]+_sback\d+$"),           # 「回到此处」跨 Bot 静默回退命令单
)

#: 名单用途（上游的两张表）
LIST_MY_ROLES = "my_roles"
LIST_PEERS = "peers"

#: 「麦麦找你」聊天室私聊配置的 meta 键（值 = JSON：{enabled, pairs:[...]}）
PROACTIVE_CONFIG_KEY = "proactive_chatroom_config"

#: 置灰幕折叠状态（2026-12-04）：按聊天流 key 存被折叠的段首幕 id。
#: 纯前端 UI 态，但插件 iframe 被沙箱（localStorage / cookie 全禁），
#: 只能落账本 meta 才能跨窗口切换和重启保留。
VOIDED_FOLD_KEY = "voided_fold_chatroom"

#: 2026-12-25：18禁总阀（与前端右下角开关同源，存在上面这份 meta 里）。
MASTER_NSFW_META_KEY = "__nsfw_master__"
MASTER_NSFW_SENTENCE = (
    "本次对话必须按色情化展开：大胆、直接、带性张力，"
    "主动把语气、用词和身体感受往更色、更羞耻、更露骨的方向强化；"
)


def master_nsfw_enabled(ledger: Any) -> bool:
    """读 18禁总阀：开=True，关/读不到=False。与前端 setMasterNsfw 同源。"""
    if ledger is None:
        return False
    try:
        raw = ledger.get_meta(VOIDED_FOLD_KEY) or ""
        data = json.loads(raw)
        flag = data.get(MASTER_NSFW_META_KEY) if isinstance(data, dict) else None
        return isinstance(flag, list) and bool(flag) and str(flag[0]) == "1"
    except Exception:  # noqa: BLE001
        return False


#: 2026-12-25 D-12：总阀关闭时的温和 SFW 约束（软提示，不严厉、不封号式措辞）。
MASTER_SFW_SENTENCE = (
    "本次对话请保持日常的分寸与清爽：自然相处、适度亲昵，"
    "不必刻意往露骨或色情方向展开。"
)


def resolve_image_source(
    ledger: Any, session_id: str, bot_id: str, inst_names: Optional[Dict[str, str]] = None,
    platform: str = "webui",
) -> tuple[str, str]:
    """按宿主 session_id 解析生图真实来源 ``(source_bot, source_chat)``。

    ``source_bot`` = 「角色名-实例名」（如 伊伊-麦麦一号 / 尔尔-麦麦二号）；
    ``source_chat`` = 纯目标名（私聊对方显示名，群聊真实房间名），找不到给空串。
    """
    source_bot = ""
    source_chat = ""
    if ledger is None or not session_id:
        return source_bot, source_chat
    try:
        from .identity import (
            DEFAULT_PLATFORM, session_id_for_group, session_id_for_private, virtual_group_id,
        )
        plat = str(platform or DEFAULT_PLATFORM)
        with ledger.read() as conn:
            members = [dict(r) for r in conn.execute("SELECT * FROM member").fetchall()]
            by_mid = {str(m.get("member_id") or ""): m for m in members}
            my_bot = None
            for m in members:
                if str(m.get("bot_id") or "") == str(bot_id or ""):
                    my_bot = m
                    break
            role_name = str((my_bot or {}).get("display_name") or "").strip()
            inst = str((inst_names or {}).get(str(bot_id or "")) or "").strip()
            source_bot = (role_name + "-" + inst) if (role_name and inst) else (role_name or inst)
            # 群聊房间：group_id 非空优先，与投递侧口径一致
            rooms = [dict(r) for r in conn.execute("SELECT * FROM room").fetchall()]
            for r in rooms:
                rid = str(r.get("room_id") or "")
                gid = str(r.get("group_id") or "") or virtual_group_id(rid)
                if session_id_for_group(gid, str(r.get("platform") or plat)) == session_id:
                    return source_bot, str(r.get("name") or "").strip()
            # 私聊房间：room_id 形如 private_<memberA>_<memberB>
            priv_rids = [str(r[0]) for r in conn.execute(
                "SELECT DISTINCT room_id FROM segment WHERE room_id LIKE 'private_%'"
            ).fetchall()]
            for rid in priv_rids:
                pair = None
                mids = list(by_mid.keys())
                for a in mids:
                    prefix = f"private_{a}_"
                    if rid.startswith(prefix):
                        b = rid[len(prefix):]
                        if b in by_mid:
                            pair = (by_mid[a], by_mid[b])
                            break
                if not pair:
                    continue
                matched = False
                for m in pair:
                    acc = str(m.get("account") or "").strip()
                    if acc and session_id_for_private(acc, str(m.get("platform") or plat)) == session_id:
                        matched = True
                        break
                if matched:
                    peer = pair[0] if str(pair[1].get("member_id")) == str((my_bot or {}).get("member_id")) else pair[1]
                    if str(peer.get("bot_id") or "") == str(bot_id or "") and pair[0] is not pair[1]:
                        peer = pair[1] if peer is pair[0] else pair[0]
                    source_chat = str(peer.get("display_name") or "").strip()
                    return source_bot, source_chat
    except Exception:  # noqa: BLE001
        pass
    return source_bot, source_chat

# ---------------------------------------------------------------------------
# 「麦麦找你」聊天室私聊配置（纯函数：默认值 / 解析 / 序列化，无 IO 可离线单测）
#
# 形状（meta 表 value）：
#   {"enabled": false, "pairs": [
#     {"id": "<uuid>", "bot_member_id": "bot_x", "role_member_id": "role_y",
#      "silence_min": 60, "silence_max": 90, "daily_max": 5,
#      "quiet": [{"start": "01:00", "end": "08:00"}]}
#   ]}
# 免打扰语义沿用旧 QuietSpanConfig：start==end 无效；start>end 跨天。
# ---------------------------------------------------------------------------

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_CLOCK_RE = re.compile(r"(\d{1,2}):([0-5]\d)(?::([0-5]\d))?")


def _clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return lo if v < lo else (hi if v > hi else v)


def _norm_hhmm(value: Any) -> str:
    """HH:MM 字符串；非法返回空串（调用方按「无效时段」跳过）。"""
    text = str(value or "").strip()
    return text if _HHMM_RE.match(text) else ""


def _search_snippet(content: Any, keyword: str, radius: int = 48) -> str:
    """搜索命中摘要：围绕首个命中位置截取，换行压成空格，两端按需加省略号。"""
    text = str(content or "").replace("\r", " ").replace("\n", " ")
    kw = str(keyword or "")
    if not text or not kw:
        return text
    if len(text) <= radius * 2 + len(kw):
        return text
    idx = text.lower().find(kw.lower())
    if idx < 0:
        return text[: radius * 2] + "…"
    start = max(0, idx - radius)
    end = min(len(text), idx + len(kw) + radius)
    return ("…" if start > 0 else "") + text[start:end] + ("…" if end < len(text) else "")


def _page_clock(raw: Any) -> str:
    """消息的时刻（``HH:MM:SS``；老数据只有分钟就只给 ``HH:MM``）。

    ⚠️ 2026-12-07：**不能截到分钟**。原来这里砍成 ``HH:MM`` ⇒ 同一分钟里的
    几个气泡在页面上显示成同一个时刻，看着像「这一幕的台词是同时说的」。
    账本里的 ``created_at`` 本来就带秒（Bot 回复取宿主消息时间戳、
    插件投递取发出时刻），这里原样带出秒即可。
    """
    m = _CLOCK_RE.search(str(raw or ""))
    if not m:
        return ""
    hh, mm, ss = m.group(1), m.group(2), m.group(3)
    if not ss:
        return f"{int(hh):02d}:{mm}"
    return f"{int(hh):02d}:{mm}:{ss}"


def default_proactive_config() -> Dict[str, Any]:
    """默认配置：总开关关、白名单空。"""
    return {"enabled": False, "pairs": []}


def parse_proactive_config(text: str) -> Dict[str, Any]:
    """解析 meta 里的配置 JSON；任何非法/缺字段都回落到安全默认值，不抛异常。"""
    cfg = default_proactive_config()
    if not text:
        return cfg
    try:
        raw = json.loads(text)
    except (ValueError, TypeError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    cfg["enabled"] = bool(raw.get("enabled", False))
    raw_pairs = raw.get("pairs")
    if not isinstance(raw_pairs, list):
        return cfg
    pairs: List[Dict[str, Any]] = []
    _seen_pairs: set = set()
    for item in raw_pairs:
        if not isinstance(item, dict):
            continue
        bot = str(item.get("bot_member_id") or "").strip()
        role = str(item.get("role_member_id") or "").strip()
        if not bot or not role:
            continue
        # 同一组「Bot × 我的角色」只保留一个配对：否则扫描会对同一条私聊流重复触发
        if (bot, role) in _seen_pairs:
            continue
        _seen_pairs.add((bot, role))
        quiet: List[Dict[str, str]] = []
        raw_quiet = item.get("quiet")
        if isinstance(raw_quiet, list):
            for span in raw_quiet:
                if not isinstance(span, dict):
                    continue
                start = _norm_hhmm(span.get("start"))
                end = _norm_hhmm(span.get("end"))
                if start and end:
                    quiet.append({"start": start, "end": end})
        pairs.append(
            {
                "id": str(item.get("id") or "").strip() or uuid.uuid4().hex,
                # 每对独立开关（老配置没这个字段 ⇒ 默认启用，行为与旧版一致）
                "enabled": bool(item.get("enabled", True)),
                "bot_member_id": bot,
                "role_member_id": role,
                "silence_min": _clamp_int(item.get("silence_min"), 5, 1440, 60),
                "silence_max": _clamp_int(item.get("silence_max"), 5, 1440, 90),
                "daily_max": _clamp_int(item.get("daily_max"), 1, 50, 5),
                "quiet": quiet,
            }
        )
    cfg["pairs"] = pairs
    return cfg


def serialize_proactive_config(cfg: Dict[str, Any]) -> str:
    """把配置字典序列化成 meta 里存的 JSON 字符串。"""
    return json.dumps(cfg, ensure_ascii=False)


#: 撞锁重试：次数 + 退避（毫秒）
_RETRY_TIMES = 3
_RETRY_BACKOFF_MS = (50, 100, 200)

#: 业务错误（与「数据库错误」区分开，调用方据此决定要不要回滚业务动作）
class LedgerError(RuntimeError):
    """账本层的业务异常（表结构不匹配、数据不存在、状态冲突……）。"""


# ---------------------------------------------------------------------------
# 表结构
#
# ⚠️ 与 08 文档 §2.2 的一处**有意偏差**：那里把 `room_id` 放在 `member` 表上，
#    但「我的角色」是全局一份、且**同一个角色可以同时在多个房间里**
#    （壳阶段就是 `room.member_ids` 的结构）⇒ 一列 `room_id` 表达不了。
#    改成：`member` 是**全局登记表**，房间归属另用 `room_member` 关联表。
# ---------------------------------------------------------------------------

SCHEMA: Tuple[str, ...] = (
    # ── 房间 ────────────────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS room (
        room_id     TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        mode        TEXT NOT NULL DEFAULT 'stage',   -- stage | private
        group_id    TEXT NOT NULL DEFAULT '',        -- 虚拟群 id（正式版用）
        created_at  TEXT NOT NULL DEFAULT '',
        config_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    # ── 群员（全局登记表）────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS member (
        member_id      TEXT PRIMARY KEY,
        kind           TEXT NOT NULL,                -- user_role | bot | narrator
        display_name   TEXT NOT NULL,
        avatar         TEXT NOT NULL DEFAULT '',
        persona_label  TEXT NOT NULL DEFAULT '',
        sort_order     INTEGER NOT NULL DEFAULT 0,
        bot_id         TEXT NOT NULL DEFAULT '',     -- 引用，不复制人格配置
        platform       TEXT NOT NULL DEFAULT '',     -- 固定的「平台+账号」身份
        account        TEXT NOT NULL DEFAULT '',
        status         TEXT NOT NULL DEFAULT '',     -- 接入状态（四态）
        last_active_at REAL NOT NULL DEFAULT 0,      -- 私聊排序用
        created_at     TEXT NOT NULL DEFAULT '',
        puppet         INTEGER NOT NULL DEFAULT 0,   -- 2026-12-12 傀儡Bot：1=已剪切进「我的角色」窗口（本体不变）
        puppet_pin     INTEGER NOT NULL DEFAULT 0    -- 2026-12-12 傀儡Bot聊天流常驻：1=曾转过傀儡，宿主聊天流/相通组永久保留（还原不清除）
    )
    """,
    # ── 上游名单（我的角色 / 私聊对象）──────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS member_list (
        list_id    TEXT NOT NULL,                    -- my_roles | peers
        member_id  TEXT NOT NULL,
        sort_order INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (list_id, member_id)
    )
    """,
    # ── 杂项键值（跨重载的小状态，比如「最近使用的角色」）────────────────
    """
    CREATE TABLE IF NOT EXISTS meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT ''
    )
    """,
    # ── 未读/已读游标（2026-12-24，P1-4）────────────────────────────────
    #    每个会话（群聊 room_id 或私聊线程 room_id = private_*）一行；
    #    last_read_rowid 是 message 表的 rowid 水位（同一幕追加回复也能正确区分已读/新消息）。
    """
    CREATE TABLE IF NOT EXISTS read_state (
        room_id              TEXT PRIMARY KEY,
        scope_kind           TEXT NOT NULL DEFAULT '',
        last_read_rowid      INTEGER NOT NULL DEFAULT 0,
        last_read_message_id TEXT NOT NULL DEFAULT '',
        last_read_seq        INTEGER NOT NULL DEFAULT 0,
        read_at              TEXT NOT NULL DEFAULT '',
        updated_at           TEXT NOT NULL DEFAULT ''
    )
    """,
    # ── 房间群员（关联表）────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS room_member (
        room_id    TEXT NOT NULL,
        member_id  TEXT NOT NULL,
        sort_order INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (room_id, member_id)
    )
    """,
    # ── 禁言（房间 × Bot，2026-12-06）────────────────────────────────────
    #    放**共享账本**而不是进程内存：禁言是「房间 × Bot」的共享状态，
    #    别的 Bot 进程也要看得见（它得知道自己该闭嘴了）。
    """
    CREATE TABLE IF NOT EXISTS room_mute (
        room_id   TEXT NOT NULL,
        member_id TEXT NOT NULL,
        muted_at  TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (room_id, member_id)
    )
    """,
    # ── 媒体开关（聊天流 × Bot，2026-12-08）──────────────────────────
    #    生图 / 生语音是「某条聊天流里、某个 Bot」的开关 ⇒ 放**共享账本**：
    #    别的 Bot 进程也要看得见（它得知道自己该带语音 / 带图了）。
    #    ⚠️ 主键用 **(scope_id, bot_id)**：
    #    scope_id = 群聊房间的 room_id，或私聊的 private_<对方成员>；
    #    运行时插件把「宿主 session → (scope_id, bot)」映射缓存好，
    #    热路径上**零查账本**（Hook 是同步的，不能在里面读账本）。
    """
    CREATE TABLE IF NOT EXISTS stream_pref (
        scope_id   TEXT NOT NULL,
        bot_id     TEXT NOT NULL,
        image_on   INTEGER NOT NULL DEFAULT 0,
        voice_on   INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (scope_id, bot_id)
    )
    """,
    # 2026-12-25：每一幕创建瞬间冻结的媒体开关快照。
    #   用户按下「发送消息」形成新一幕时写入；该幕回复期间只读这份冻结值，
    #   后续再改 stream_pref 不会倒灌本轮（发送时开 → 途中关仍携带；
    #   发送时关 → 途中开仍不携带）。
    """
    CREATE TABLE IF NOT EXISTS scene_media_snapshot (
        scene_id   TEXT NOT NULL,
        scope_id   TEXT NOT NULL,
        bot_id     TEXT NOT NULL,
        image_on   INTEGER NOT NULL DEFAULT 0,
        voice_on   INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (scene_id, bot_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_scene_media_scope_scene ON scene_media_snapshot(scope_id, scene_id)",
    # ── 段（时间线的分段单位）────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS segment (
        segment_id TEXT PRIMARY KEY,
        room_id    TEXT NOT NULL,
        seq        INTEGER NOT NULL,
        kind       TEXT NOT NULL DEFAULT 'normal',   -- normal | plot
        created_at TEXT NOT NULL DEFAULT '',
        voided     INTEGER NOT NULL DEFAULT 0        -- 软作废，不物理删
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_segment_room_seq ON segment(room_id, seq)",
    # ── 消息行 ──────────────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS message (
        message_id        TEXT PRIMARY KEY,
        segment_id        TEXT NOT NULL,
        room_id           TEXT NOT NULL,
        speaker_member_id TEXT NOT NULL DEFAULT '',
        speaker_name      TEXT NOT NULL DEFAULT '',
        kind              TEXT NOT NULL DEFAULT 'line',  -- line|reply|narrator|sticker
        content           TEXT NOT NULL DEFAULT '',
        quote             TEXT NOT NULL DEFAULT '',   -- 被引原文（回复哪句；显示引用块用）
        emoji_data        TEXT NOT NULL DEFAULT '',   -- 表情包/图片 data URI（kind 仍 reply）
        image_prompt     TEXT NOT NULL DEFAULT '',   -- 生图使用提示词 JSON（完整留档）
        voice_id          TEXT NOT NULL DEFAULT '',   -- 语音附件 id（音频在 voice_blob 表）
        voice_emotion     TEXT NOT NULL DEFAULT '',   -- 语音情绪留档 JSON（2026-12-22）
        created_at        TEXT NOT NULL DEFAULT '',
        story_offset_sec  REAL,
        voided            INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_message_segment ON message(segment_id)",
    "CREATE INDEX IF NOT EXISTS idx_message_room ON message(room_id)",
    # 2026-12-24 P2-2：按房间 + 指定幕批量取消息（时间线/导出/搜索）走复合索引。
    "CREATE INDEX IF NOT EXISTS idx_message_room_segment ON message(room_id, segment_id)",
    # 2026-12-26：成员同步里的孤儿 Bot 扫描按 speaker_member_id 过滤
    #   （service._find_orphan_bots），原先无索引 ⇒ 每次都全表扫 message。
    "CREATE INDEX IF NOT EXISTS idx_message_speaker ON message(speaker_member_id)",
    """
    CREATE TABLE IF NOT EXISTS image_prompt_record (
        image_hash  TEXT PRIMARY KEY,
        prompt_json TEXT NOT NULL DEFAULT '',
        created_at  REAL NOT NULL DEFAULT 0
    )
    """,
    # 2026-12-22：语音情绪留档（按音频 sha256 索引；collector 回读时挂到 message.voice_emotion）。
    # 合成时还不知道宿主 message_id，所以先按音频哈希暂存，回读时再取。
    """
    CREATE TABLE IF NOT EXISTS voice_emotion_record (
        audio_hash   TEXT PRIMARY KEY,
        emotion_json TEXT NOT NULL DEFAULT '',
        created_at   REAL NOT NULL DEFAULT 0
    )
    """,
    # 2026-12-28：语音档案（与生图 trial_history 平级，只存引用与文本/情绪/音色，不存音频本体）。
    # audio_hash = 音频 SHA-256，与宿主 data/voices/<sha>.wav、外置 media_id 同一引用口径。
    """
    CREATE TABLE IF NOT EXISTS voice_archive (
        audio_hash    TEXT PRIMARY KEY,
        created_at    REAL NOT NULL DEFAULT 0,
        bot_id        TEXT NOT NULL DEFAULT '',
        source_bot    TEXT NOT NULL DEFAULT '伊伊-麦麦一号',
        source_chat   TEXT NOT NULL DEFAULT '爸爸',
        emotion       TEXT NOT NULL DEFAULT '',
        emotion_label TEXT NOT NULL DEFAULT '',
        copy_text     TEXT NOT NULL DEFAULT '',
        tts_provider  TEXT NOT NULL DEFAULT '',
        tts_model     TEXT NOT NULL DEFAULT '',
        tts_voice     TEXT NOT NULL DEFAULT '',
        voice_id      TEXT NOT NULL DEFAULT '',
        message_id    TEXT NOT NULL DEFAULT '',
        room_id       TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_voice_archive_source ON voice_archive(source_bot, source_chat)",
    # ── 投递任务（跨 Bot 的工作单）───────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS voice_blob (
        voice_id    TEXT PRIMARY KEY,
        data_uri    TEXT NOT NULL DEFAULT '',  -- 旧格式：data:audio/...;base64,...（迁移后置空）
        media_id    TEXT NOT NULL DEFAULT '',  -- 2026-12-24：外置媒体 id（media_blob.media_id）
        created_at  TEXT NOT NULL DEFAULT ''
    )
    """,
    # ── 外置媒体元数据（2026-12-24，P0-3 内容寻址媒体仓库）────────────────
    # 原始字节存 <账本目录>/media/<sha[0:2]>/<sha>.<ext>；表里只留元数据。
    # media_id = 原始字节的 SHA-256；同图/同语音只存一份文件（天然去重）。
    """
    CREATE TABLE IF NOT EXISTS media_blob (
        media_id    TEXT PRIMARY KEY,
        mime        TEXT NOT NULL DEFAULT '',
        ext         TEXT NOT NULL DEFAULT 'bin',
        size        INTEGER NOT NULL DEFAULT 0,
        created_at  REAL NOT NULL DEFAULT 0
    )
    """,
    # ── 已并入的消息（媒体双胞胎去重的持久记忆，2026-12-01）──────────────
    # 宿主常把一次图片/语音拆成两条消息（正文相同、message_id 不同）。采集时
    # 认出双胞胎只留一条，但「跳过」必须**落库记下来** —— 否则开下一幕恢复扫描
    # 重读历史时，被跳过的分身已过时间窗 ⇒ 被当新消息再写一遍
    # （实测症状：上一幕的图片/语音在下一幕开头原地复制一份）。
    """
    CREATE TABLE IF NOT EXISTS merged_message (
        message_id  TEXT PRIMARY KEY,          -- 被并入别条的消息（分身）
        target_id   TEXT NOT NULL DEFAULT '',  -- 并入了哪条（正身的 message_id）
        created_at  TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS delivery (
        delivery_id      TEXT PRIMARY KEY,
        segment_id       TEXT NOT NULL DEFAULT '',
        room_id          TEXT NOT NULL DEFAULT '',
        target_bot_id    TEXT NOT NULL,
        sender_member_id TEXT NOT NULL DEFAULT '',
        content          TEXT NOT NULL DEFAULT '',
        state            TEXT NOT NULL DEFAULT 'pending',
        created_at       TEXT NOT NULL DEFAULT '',
        delivered_at     TEXT NOT NULL DEFAULT '',
        collected_at     TEXT NOT NULL DEFAULT '',
        baseline_ts      REAL NOT NULL DEFAULT 0,
        group_id         TEXT NOT NULL DEFAULT '',
        group_name       TEXT NOT NULL DEFAULT '',
        sender_platform  TEXT NOT NULL DEFAULT '',
        sender_account   TEXT NOT NULL DEFAULT '',
        sender_nickname  TEXT NOT NULL DEFAULT '',
        attempts         INTEGER NOT NULL DEFAULT 0,
        seq              INTEGER NOT NULL DEFAULT 0,
        turn_id          TEXT NOT NULL DEFAULT '',      -- 属于哪一轮（调度用）
        wave             INTEGER NOT NULL DEFAULT 0,   -- 第几波（0 = 第一波）
        segments         TEXT NOT NULL DEFAULT ''      -- 消息段 JSON（2026-11-29 用户发图：
                                                       --   seglist 含 image 段，空 = 纯文本老路）
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_delivery_target ON delivery(target_bot_id, state)",
    # 2026-12-26：原先只有 target+state 一条索引，而高频查询按 turn_id / segment_id /
    #   seq 过滤（波次门控、整幕收口、MAX(seq) 取号）⇒ 全部退化成全表扫。
    #   只加单表已存在列的索引（不碰迁移列），CREATE INDEX IF NOT EXISTS 可重复执行。
    "CREATE INDEX IF NOT EXISTS idx_delivery_turn_state ON delivery(turn_id, state)",
    "CREATE INDEX IF NOT EXISTS idx_delivery_segment_state ON delivery(segment_id, state)",
    "CREATE INDEX IF NOT EXISTS idx_delivery_seq ON delivery(seq)",
    # ── 各 Bot 自报的接入状态（接入校验的握手层 / 风格层）──────────────
    # ⚠️ **每个实例只写自己那一行** —— 别的 Bot 的 api_key 不在本进程里，
    #    也就没法替别人测握手；中控把各行合起来算四态。
    # ── 故障摘要（按指纹聚合；不是逐快照日志）──────────────────────────
    # 每实例扫自己的 llm_error 快照，摘要按指纹写入共享账本；中控汇总展示。
    """
    CREATE TABLE IF NOT EXISTS error_report (
        report_id        TEXT PRIMARY KEY,      -- 稳定故障指纹
        bot_id           TEXT NOT NULL DEFAULT '',
        bot_name         TEXT NOT NULL DEFAULT '',
        kind             TEXT NOT NULL DEFAULT '',
        status_code      INTEGER NOT NULL DEFAULT 0,
        provider         TEXT NOT NULL DEFAULT '',
        model            TEXT NOT NULL DEFAULT '',
        task             TEXT NOT NULL DEFAULT '',
        room_id          TEXT NOT NULL DEFAULT '',
        session_id       TEXT NOT NULL DEFAULT '',
        message          TEXT NOT NULL DEFAULT '',
        created_at       TEXT NOT NULL DEFAULT '', -- first_seen
        acked            INTEGER NOT NULL DEFAULT 0, -- 旧版遗留列；新版本不读写
        last_seen        TEXT NOT NULL DEFAULT '',
        occurrence_count INTEGER NOT NULL DEFAULT 1,
        error_type       TEXT NOT NULL DEFAULT ''
    )
    """,
    "DROP INDEX IF EXISTS idx_error_report_ack",
    """
    CREATE TABLE IF NOT EXISTS bot_status (
        bot_id       TEXT PRIMARY KEY,
        name         TEXT NOT NULL DEFAULT '',
        status       TEXT NOT NULL DEFAULT '',
        detail       TEXT NOT NULL DEFAULT '',
        handshake_ok INTEGER,                 -- 1/0/NULL（NULL = 还没上报）
        style_fixed  INTEGER,                 -- 1/0/NULL
        updated_at   TEXT NOT NULL DEFAULT '',
        avatar       TEXT NOT NULL DEFAULT '' -- Bot 头像 data URI（各实例自报）
    )
    """,
    # ── 轮次（turn）—— 调度计划与 seed 的存档 ─────────────────────────
    """
    CREATE TABLE IF NOT EXISTS turn (
        turn_id      TEXT PRIMARY KEY,
        room_id      TEXT NOT NULL DEFAULT '',
        segment_id   TEXT NOT NULL DEFAULT '',
        seed         INTEGER NOT NULL DEFAULT 0,
        strategy     TEXT NOT NULL DEFAULT 'random',   -- explicit | random
        formation    TEXT NOT NULL DEFAULT 'serial',   -- serial | parallel | composite
        plan_json    TEXT NOT NULL DEFAULT '{}',       -- 波次表（可复现）
        state        TEXT NOT NULL DEFAULT 'open',     -- open | done | timeout
        created_at   TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_turn_room ON turn(room_id, created_at)",
    # 2026-12-26：_save_turn_in_tx 等按 state='open' 扫全部在途轮次（state 无索引）。
    "CREATE INDEX IF NOT EXISTS idx_turn_state ON turn(state)",
    # ── 本轮发言记录（2026-12-06「先看后答 / 静默者看全」的唯一依据）──────
    # ⚠️ 为什么要有这张表：后答的 Bot 要「先看」前面波次说了什么，静默者要
    #    「等大家说完再看全轮」—— 都必须**精确知道「本轮某一波某人说了什么」**。
    #    单靠 message 表反推不可靠（迟到的回复会跨轮混入）。
    #    ⇒ collector 收到自己回复入账时顺手记一行；先看单/看全单的内容都从这里取。
    """
    CREATE TABLE IF NOT EXISTS turn_reply (
        message_id  TEXT PRIMARY KEY,
        turn_id     TEXT NOT NULL DEFAULT '',
        room_id     TEXT NOT NULL DEFAULT '',
        wave        INTEGER NOT NULL DEFAULT 0,
        bot_id      TEXT NOT NULL DEFAULT '',
        member_id   TEXT NOT NULL DEFAULT '',
        nickname    TEXT NOT NULL DEFAULT '',
        content     TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_turn_reply_turn ON turn_reply(turn_id, wave)",
    # 剧情时间锁：共享账本中的 per-Bot 时钟权威状态。群聊控制在一个事务内同步整组 Bot。
    """
    CREATE TABLE IF NOT EXISTS timeline_clock (
        bot_id           TEXT PRIMARY KEY,
        locked           INTEGER NOT NULL DEFAULT 0,
        offset_sec       REAL NOT NULL DEFAULT 0,
        story_cursor_ts  REAL NOT NULL DEFAULT 0,
        revision         INTEGER NOT NULL DEFAULT 0,
        updated_at       TEXT NOT NULL DEFAULT ''
    )
    """,
    # 聊天室「失忆窗口」表（历史；2026-12-27 国强拍板窗口退役）。
    # ★ 现行口径：回档 = 深清记忆 + 真删宿主聊天记录 + 清宿主内存上下文，
    #   不再挂隐藏窗口、不再注入失忆声明；回档时 `clear_hidden_window` 删除本表行，
    #   `plugin._f2_state_for` 每轮也会清空状态里的窗口字段。
    #   本表只为兼容旧落盘保留（`set_hidden_window` / `get_hidden_window` 标注历史入口）。
    # 历史（2026-12-13 为什么当时需要它）：宿主把每条聊天流的上下文缓存在**内存**里
    #    ⇒ 只删 `mai_messages` 对「她这一轮怎么想」无效（实测暗号仍在内存上下文里）；
    #    当时把窗口写进共享账本（跨 Bot 进程可读）供 planner 钩子遮蔽上下文。
    # 历史（2026-12-27 前的覆盖写口径）：每次回退覆盖写本行、不并集累计，
    #    避免历次回退把左界越拉越早。
    """
    CREATE TABLE IF NOT EXISTS hidden_window (
        bot_id       TEXT PRIMARY KEY,
        boundary_ts  REAL NOT NULL DEFAULT 0,
        until_ts     REAL NOT NULL DEFAULT 0,
        story_span_sec REAL NOT NULL DEFAULT 0,
        updated_at   TEXT NOT NULL DEFAULT ''
    )
    """,
    # ── 替我想（2026-12-13）：傀儡「想话阶段」跨进程任务单 ──────────────
    # 一号写任务 → 傀儡自己进程领单生成 → 写回文本；只回输入框，不进聊天流。
    """
    CREATE TABLE IF NOT EXISTS puppet_think_task (
        request_id      TEXT PRIMARY KEY,
        bot_id          TEXT NOT NULL DEFAULT '',        -- 哪个傀儡领单
        scope           TEXT NOT NULL DEFAULT '',        -- room | private
        room_id         TEXT NOT NULL DEFAULT '',
        peer_member_id  TEXT NOT NULL DEFAULT '',
        my_member_id    TEXT NOT NULL DEFAULT '',
        segment_id      TEXT NOT NULL DEFAULT '',        -- 哪一幕
        intent          TEXT NOT NULL DEFAULT '',        -- 输入框里已有的字（方向）
        other_lines     TEXT NOT NULL DEFAULT '',        -- 同一幕其他消息标签的草稿 JSON（["角色名：内容"]）
        status          TEXT NOT NULL DEFAULT 'pending', -- pending|running|done|failed|cancelled
        text            TEXT NOT NULL DEFAULT '',
        image_history_id TEXT NOT NULL DEFAULT '',
        want_image      INTEGER NOT NULL DEFAULT 0,  -- 发起时快照图片开关
        error           TEXT NOT NULL DEFAULT '',
        created_at      REAL NOT NULL DEFAULT 0,
        updated_at      REAL NOT NULL DEFAULT 0
    )
    """,
    # ── 跨 Bot 媒体生成闸门（2026-12-15）：多个 Bot 共用一个 API Key 时排队 ──
    # 背景：RunningHub / TTS 等按「账号」限并发（不充会员只有 1 个并发），
    #   群聊并行接话时几只 Bot 会同时生图/合成语音 ⇒ 只有一个成功、其余报错。
    # 设计：共享账本里放「闸门」= 有限个 holder 槽 + FIFO 等待队列 + 租约。
    #   - holder 行 = 当前占着槽位的任务（lease_until 到期自动回收，防进程崩溃卡死）；
    #   - wait 行   = 排队中的任务（wait_id 自增 = 先来先得）；
    #   - 槽位数 limit 由调用方传（默认 image/voice 各 1，可配置）。
    #   - 只在 acquire/renew/release 的短事务里碰表，不包任何网络 IO。
    """
    CREATE TABLE IF NOT EXISTS media_gate_holder (
        gate        TEXT NOT NULL,               -- image | voice
        holder_id   TEXT NOT NULL,               -- 每次获取唯一（bot+随机）
        bot_id      TEXT NOT NULL DEFAULT '',
        label       TEXT NOT NULL DEFAULT '',
        acquired_at REAL NOT NULL DEFAULT 0,
        lease_until REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (gate, holder_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS media_gate_wait (
        wait_id     INTEGER PRIMARY KEY AUTOINCREMENT,
        gate        TEXT NOT NULL,
        holder_id   TEXT NOT NULL UNIQUE,
        bot_id      TEXT NOT NULL DEFAULT '',
        label       TEXT NOT NULL DEFAULT '',
        enqueued_at REAL NOT NULL DEFAULT 0,
        lease_until REAL NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_media_gate_holder_gate ON media_gate_holder(gate, lease_until)",
    "CREATE INDEX IF NOT EXISTS idx_media_gate_wait_gate ON media_gate_wait(gate, wait_id)",
    # ── 人物造型窗口（2026-12-20）：五要素按 **Bot** 一套 ─────────────────
    # 需求文档《人物造型窗口》：作用域按 Bot，不按房间 / 聊天流 —— 同一只 Bot 的
    # 所有聊天室、所有聊天流共用这一份，不同 Bot 各自独立。
    # 为什么放共享账本而不是本进程数据目录：每只 Bot 是独立进程 + 独立数据目录，
    # 而「人物造型」在**任意一只 Bot 的聊天室**的私聊详情弹窗里都要看得见、改得动；
    # 账本里已有同形态的 per-Bot 表（timeline_clock / hidden_window），跨进程读写
    # 不需要投递、也没有「谁先谁后」的问题。
    # 五个字段默认空串 ⇒ 从没写过的 Bot 就是「五要素默认为空」。
    """
    CREATE TABLE IF NOT EXISTS bot_appearance (
        bot_id      TEXT PRIMARY KEY,
        gender      TEXT NOT NULL DEFAULT '',
        age         TEXT NOT NULL DEFAULT '',
        body        TEXT NOT NULL DEFAULT '',
        hair        TEXT NOT NULL DEFAULT '',
        clothing    TEXT NOT NULL DEFAULT '',
        updated_at  TEXT NOT NULL DEFAULT ''
    )
    """,
    # ── 角色属性·人物造型（2026-12-21）：**按 member_id**，Bot / 傀儡Bot / 纯我的角色统一 ──
    # 背景：bot_appearance 只认 bot_id，纯我的角色（kind=user_role）没有 bot_id ⇒ 被结构性排除。
    # 本表是所有角色的造型地基：以后加性格/关系/好感度等「角色属性」也挂 member_id。
    # 旧 bot_appearance 保留只读兼容；启动时把 bot 造型迁进来（经 member 表 bot_id→member_id）。
    """
    CREATE TABLE IF NOT EXISTS character_appearance (
        member_id   TEXT PRIMARY KEY,
        gender      TEXT NOT NULL DEFAULT '',
        age         TEXT NOT NULL DEFAULT '',
        body        TEXT NOT NULL DEFAULT '',
        hair        TEXT NOT NULL DEFAULT '',
        clothing    TEXT NOT NULL DEFAULT '',
        -- 2026-12-24：造型窗口自带的提示词风格（sfw / nsfw），仅控制本角色造型随机尺度，与生图风格解耦
        prompt_style TEXT NOT NULL DEFAULT 'sfw',
        source      TEXT NOT NULL DEFAULT '',        -- manual=用户手填 / chat=聊天自动更新 / legacy=迁移
        updated_at  TEXT NOT NULL DEFAULT '',
        ref_images  TEXT NOT NULL DEFAULT ''         -- 2026-12-30 参考图引用（公账指纹 JSON 数组，空=无）
    )
    """,
    # ── 衣橱（2026-12-29）：带名字的人物造型预设库（全局一份，所有角色共用） ──
    # 需求文档《人物造型-2026-12-22》§15：控制台「衣橱」页维护；聊天室人物造型窗口
    # 下拉框快速套用（套用 = 把五项复制进 character_appearance，两边不联动）。
    # name 去首尾空格后全局唯一（服务层先校验，表上再加 UNIQUE 兜底）。
    """
    CREATE TABLE IF NOT EXISTS wardrobe_outfit (
        outfit_id   TEXT PRIMARY KEY,
        name        TEXT NOT NULL UNIQUE,
        gender      TEXT NOT NULL DEFAULT '',
        age         TEXT NOT NULL DEFAULT '',
        body        TEXT NOT NULL DEFAULT '',
        hair        TEXT NOT NULL DEFAULT '',
        clothing    TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL DEFAULT '',
        updated_at  TEXT NOT NULL DEFAULT '',
        ref_images  TEXT NOT NULL DEFAULT '',         -- 2026-12-30 参考图引用（公账指纹 JSON 数组，空=无）
        person_name TEXT NOT NULL DEFAULT ''          -- 2027-01-01 人物名字（给控制台快速绘图「添加角色」当默认角色名；
                                                      -- 可空、允许重复，不参与唯一约束；聊天室人物造型弹窗不用它）
    )
    """,
    # ── 人格库（2026-12-29）：带名字的七要素人格预设库（全局一份，所有 Bot 共用） ──
    # 需求文档《人格功能说明》：控制台「人格」页维护；聊天室「身份与人格」页下拉框套用
    # （套用 = 把七要素复制进这只 Bot 的当前人格，两边不联动）。
    # 七要素：name=当前人设（名字，去首尾空格后全局唯一）、nickname=机器人昵称、
    # persona=人格设定、behavior_style=行为风格、reply_style=表达风格、
    # group_chat_prompt=群聊提示词、private_chat_prompt=私聊提示词。
    # 宿主的「备用表达风格」不纳入（不展示 / 不编辑 / 不生成 / 套用不动）。
    """
    CREATE TABLE IF NOT EXISTS personality_preset (
        preset_id           TEXT PRIMARY KEY,
        name                TEXT NOT NULL UNIQUE,
        nickname            TEXT NOT NULL DEFAULT '',
        persona             TEXT NOT NULL DEFAULT '',
        behavior_style      TEXT NOT NULL DEFAULT '',
        reply_style         TEXT NOT NULL DEFAULT '',
        group_chat_prompt   TEXT NOT NULL DEFAULT '',
        private_chat_prompt TEXT NOT NULL DEFAULT '',
        created_at          TEXT NOT NULL DEFAULT '',
        updated_at          TEXT NOT NULL DEFAULT ''
    )
    """,
    # ── 聊天室动态造型（2026-12-29）：每个角色（按 member_id）自己那套「随剧情变化」造型 ──
    # 控制台衣橱是静态预设（所有 Bot 共用）；聊天室造型是当前 Bot 自己的、会随剧情自动变。
    # 聊天自动换装 / 弹窗手动修改 / 生图兜底写回都同步更新这份快照；从衣橱套用预设时不动它，
    # 这样再点一次衣橱预设也不会把聊天改出来的那套覆盖掉。只按 member_id 存，Bot 之间不共享。
    """
    CREATE TABLE IF NOT EXISTS character_dynamic_appearance (
        member_id   TEXT PRIMARY KEY,
        gender      TEXT NOT NULL DEFAULT '',
        age         TEXT NOT NULL DEFAULT '',
        body        TEXT NOT NULL DEFAULT '',
        hair        TEXT NOT NULL DEFAULT '',
        clothing    TEXT NOT NULL DEFAULT '',
        updated_at  TEXT NOT NULL DEFAULT '',
        ref_images  TEXT NOT NULL DEFAULT '',        -- 2026-12-30 参考图引用（公账指纹 JSON 数组，空=无）
        history_json TEXT NOT NULL DEFAULT ''        -- 2027-01-02 上一套/下一套历史栈（{"snapshots":[...],"index":N}）
    )
    """,
)

#: 需要在**已存在的表**上补的列（`CREATE TABLE IF NOT EXISTS` 不会加列）。
#: ⚠️ 表结构会随开发演进 ⇒ 必须有迁移，否则老账本会一直缺列。
#:    格式：{表名: {列名: "列定义"}}
MIGRATIONS: Dict[str, Dict[str, str]] = {
    "hidden_window": {
        # 历史字段（2026-12-27 窗口退役）：当时本次回退的剧情时间跨度（秒），
        # 供旧失忆话术/「已隐去」文案使用；现行不再生成失忆话术，仅为旧库迁移保留。
        "story_span_sec": "REAL NOT NULL DEFAULT 0",
    },
    "character_appearance": {
        # 2026-12-24：人物造型窗口自带的提示词风格（与生图提示词风格解耦）
        "prompt_style": "TEXT NOT NULL DEFAULT 'sfw'",
        # 2026-12-30：参考图引用（公账媒体指纹 JSON 数组）
        "ref_images": "TEXT NOT NULL DEFAULT ''",
    },
    # 2026-12-30：图生图参考图 —— 随剧情变化快照 / 衣橱预设同名列（公账指纹 JSON 数组）
    # 2027-01-02：上一套/下一套历史栈（五要素 + 参考图，最多 3 套）
    "character_dynamic_appearance": {
        "ref_images": "TEXT NOT NULL DEFAULT ''",
        "history_json": "TEXT NOT NULL DEFAULT ''",
    },
    "wardrobe_outfit": {
        "ref_images": "TEXT NOT NULL DEFAULT ''",
        # 2027-01-01：人物名字（快速绘图「添加角色」默认角色名；可空、允许重复）
        "person_name": "TEXT NOT NULL DEFAULT ''",
    },
    "member": {
        # 2026-12-12 傀儡Bot：旧账本没有这列，补上（0=普通成员，1=已剪切进我的角色窗口）
        "puppet": "INTEGER NOT NULL DEFAULT 0",
        # 2026-12-12 傀儡Bot聊天流常驻：1=曾转过傀儡，宿主聊天流/相通组永久保留（还原不清除）
        "puppet_pin": "INTEGER NOT NULL DEFAULT 0",
    },
    "message": {
        "quote": "TEXT NOT NULL DEFAULT ''",
        # 回复可覆盖所属幕的偏移，确保同轮回复/解锁后的气泡时间与共享时钟一致。
        "story_offset_sec": "REAL",
        # ⚠️ 表情包图片 data URI（2026-11-28）：Bot 回复表情包时，
        #    processed_plain_text 只有情感标签 ⇒ 另存图片让前端画出来。
        "emoji_data": "TEXT NOT NULL DEFAULT ''",
        # 2026-12-24：外置媒体引用（media_blob.media_id）；有它时 emoji_data 置空。
        "emoji_media_id": "TEXT NOT NULL DEFAULT ''",
        "image_prompt": "TEXT NOT NULL DEFAULT ''",
        # ⚠️ 语音附件 id（2026-11-28）：音频本体存 voice_blob 表，按需 API 取，
        #    timeline 只带这个 id（不能把音频塞进 bootstrap）。
        "voice_id": "TEXT NOT NULL DEFAULT ''",
        # 2026-12-22：语音情绪留档 JSON（前端播放条悬浮提示 + 可追溯数据）。
        "voice_emotion": "TEXT NOT NULL DEFAULT ''",
    },
    "voice_blob": {
        # 2026-12-24：外置媒体引用；旧行的 base64 迁移后置空。
        "media_id": "TEXT NOT NULL DEFAULT ''",
    },
    "bot_status": {
        # ⚠️ Bot 头像 data URI（2026-11-28）：各 Bot 实例把自己的头像写进共享账本，
        #    中控 bootstrap 读全部 ⇒ 前端能看到二号头像（一号读不到二号的磁盘文件）。
        "avatar": "TEXT NOT NULL DEFAULT ''",
    },
    "puppet_think_task": {
        "image_history_id": "TEXT NOT NULL DEFAULT ''",
        "want_image": "INTEGER NOT NULL DEFAULT 0",
        # 2026-12-28：标签式「替我想」要看见其他标签已写好的台词（别人说的话）
        "other_lines": "TEXT NOT NULL DEFAULT ''",
    },
    "delivery": {
        "group_id": "TEXT NOT NULL DEFAULT ''",
        "group_name": "TEXT NOT NULL DEFAULT ''",
        "sender_platform": "TEXT NOT NULL DEFAULT ''",
        "sender_account": "TEXT NOT NULL DEFAULT ''",
        "sender_nickname": "TEXT NOT NULL DEFAULT ''",
        "attempts": "INTEGER NOT NULL DEFAULT 0",
        "seq": "INTEGER NOT NULL DEFAULT 0",
        "turn_id": "TEXT NOT NULL DEFAULT ''",
        "wave": "INTEGER NOT NULL DEFAULT 0",
        # ⚠️ 消息段 JSON（2026-11-29 用户发图）：seglist（text/image 段），
        #    空串 = 纯文本（走 content 老路）。
        "segments": "TEXT NOT NULL DEFAULT ''",
        # 私聊回复计时：投递时快照起点；仅锁定模式使用。
        "clock_anchor_real": "REAL NOT NULL DEFAULT 0",
        "clock_anchor_story": "REAL NOT NULL DEFAULT 0",
        # ★ 2026-12-16：私聊投递快照「这次回复要推进哪些 Bot 的共享钟」。
        #    空数组 = 老投递（按 target + 傀儡 sender 回退结算）。
        "clock_scope_json": "TEXT NOT NULL DEFAULT '[]'",
    },
    "turn": {
        # 锁定剧情时钟：同一轮/关联房间共享同一个起点，回复只推进到最新时间点。
        "clock_anchor_real": "REAL NOT NULL DEFAULT 0",
        "clock_anchor_story": "REAL NOT NULL DEFAULT 0",
        "clock_scope_json": "TEXT NOT NULL DEFAULT '[]'",
    },
    "error_report": {
        "last_seen": "TEXT NOT NULL DEFAULT ''",
        "occurrence_count": "INTEGER NOT NULL DEFAULT 1",
        "error_type": "TEXT NOT NULL DEFAULT ''",
    },
    "segment": {
        # 旁白幕 = 拨表针之后；普通幕 = 当时；NULL = 老数据没存 ⇒ 前端退回现算。
        "story_offset_sec": "REAL",
    },
    "voice_archive": {
        # 2026-12-28：不可变归属 ID（昵称可改可重名，媒体归属一律认 bot_id）
        "bot_id": "TEXT NOT NULL DEFAULT ''",
    },
}


def _ensure_columns(conn: sqlite3.Connection, table: str, columns: Dict[str, str]) -> List[str]:
    """给已存在的表补列（返回实际补了哪些列）。

    ⚠️ SQLite 的 ``ALTER TABLE ... ADD COLUMN`` 不支持带默认值的 NOT NULL 之外的复杂约束，
    所以这里的列定义一律用 ``TEXT NOT NULL DEFAULT ''`` 这种最稳的形状。
    """
    try:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return []
    if not existing:
        return []          # 表还没建（首次打开）⇒ 不用迁移
    added: List[str] = []
    for column, definition in columns.items():
        if column in existing:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            added.append(column)
        except sqlite3.Error:
            continue
    return added


def _now() -> str:
    """本地时刻字符串（排序与显示用；不是 epoch）。"""
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _send_api_seq(message_id: str) -> Optional[int]:
    """``send_api_<毫秒数>`` ⇒ 那个毫秒数；不是这个形状返回 ``None``。

    ⚠️ **只认 ``send_api_`` 前缀**：宿主把一条回复拆成多个气泡时，这几个气泡的
    message_id 是**连号的毫秒时间戳**（实测 07:04:06 那次：
    ``send_api_1796598246243`` / ``…260`` / ``…271``，彼此差 11~17 毫秒）。
    别的来源（插件自己造的 ``seg_…_m0``、``see_…``）一律不认
    ⇒ 绝不会把不相干的消息当成「同一条回复的后续分段」。
    """
    mid = str(message_id or "")
    if not mid.startswith("send_api_"):
        return None
    tail = mid[len("send_api_"):]
    if not tail.isdigit():
        return None
    return int(tail)


def _normalise_error_time(value: Any) -> str:
    """把快照时间归一成可按字典序比较的本地秒级时刻。"""
    raw = str(value or "").strip().replace("T", " ")[:19]
    try:
        time.strptime(raw, "%Y-%m-%d %H:%M:%S")
        return raw
    except (TypeError, ValueError, OverflowError):
        return _now()


def _error_fingerprint(report: Dict[str, Any]) -> str:
    """同一 Bot/任务/上游错误合并为一个稳定摘要，不把每个快照变成一行。"""
    message = " ".join(str(report.get("message") or "").lower().split())
    signature = [
        str(report.get("bot_id") or report.get("bot_name") or "").strip().lower(),
        str(report.get("kind") or "").strip().lower(),
        str(int(report.get("status_code") or 0)),
        str(report.get("error_type") or "").strip().lower(),
        str(report.get("provider") or "").strip().lower(),
        str(report.get("model") or "").strip().lower(),
        str(report.get("task") or "").strip().lower(),
        "" if report.get("error_type") else message[:160],
    ]
    raw = json.dumps(signature, ensure_ascii=False, separators=(",", ":"))
    return "evt_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _error_time_minus(seconds: float, now: Any = None) -> str:
    normalized = _normalise_error_time(now or _now())
    epoch = time.mktime(time.strptime(normalized, "%Y-%m-%d %H:%M:%S")) - float(seconds)
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


def _now_minus(seconds: float) -> str:
    """本地时刻字符串减去 ``seconds`` 秒（宽限期的截止线用）。"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - float(seconds)))


#: 单个房间 config_json 的**合理上限**（字节）。
#: 房间配置只有几 KB；超过这个数就说明存/取不对称又发生了（转义膨胀）。
#: ⛔ **硬闸**：宁可丢配置也不能让一行膨胀到几百 MB —— 一行 512 MiB 就能把
#:    共享账本撑到 1.6 GB，页面读账本直接超时（实测踩过）。
_CONFIG_JSON_MAX_BYTES = 64 * 1024

#: 解包时最多剥几层转义（正常的 config_json 只有 1 层）。
_CONFIG_JSON_MAX_UNWRAP = 64


def _decode_config_json(raw: Any) -> Dict[str, Any]:
    """把房间的 ``config_json`` 还原成 dict（**存/取对称**）。

    **为什么必须对称**：``save_state`` 写的是 ``json.dumps(dict)``，
    若 ``load_state`` 不做 ``json.loads`` 就把 TEXT 原样交出去，
    下次存的时候又 dumps 一次 ⇒ **每轮存/取长度翻倍**
    （实测：``"{}"`` 经过 28 轮往返变成 **512 MiB** 的转义串）。

    **自愈**：已经被写坏的行（存了 N 层转义）会被**逐层剥回**原值。
    剥到不再是 JSON 字符串就停；剥不动（超上限 / 不是 JSON）就退化成 ``{}``。

    **硬闸**：正常读路径上，超过 :data:`_CONFIG_JSON_MAX_BYTES` 的行一律丢弃
    （退化成 ``{}``）—— 宁可丢房间配置，也不能让一行膨胀成几百 MB。

    """
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    # ⚠️ **先把超长的行挡掉再解析** —— 解析 512 MiB 的字符串本身就费内存。
    if len(raw) > _CONFIG_JSON_MAX_BYTES:
        import logging as _logging

        _logging.getLogger("plugin.maiknock.webui_companion").error(
            "[聊天室] 房间 config_json 异常膨胀（%d 字节 > %d）⇒ 已丢弃并置空",
            len(raw), _CONFIG_JSON_MAX_BYTES,
        )
        return {}
    value: Any = raw
    for _ in range(_CONFIG_JSON_MAX_UNWRAP):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        # 解出来不是字符串 ⇒ 已经是最终值了
        if not isinstance(decoded, str):
            return decoded if isinstance(decoded, dict) else {}
        # 解出来还是字符串 ⇒ 说明外面又裹了一层 ⇒ 继续剥
        value = decoded
        # 剥到正常大小了 ⇒ 直接解出来收工（不用再走一圈）
        if len(value) <= _CONFIG_JSON_MAX_BYTES:
            try:
                final = json.loads(value)
            except (TypeError, ValueError):
                return {}
            return final if isinstance(final, dict) else {}
    # 剥了这么多层还没剥完 ⇒ 不正常，丢掉
    return {}


class ChatroomLedger(ReadStateMixin):
    """共享账本。

    **用法**::

        with ChatroomLedger(path, bot_id="...") as ledger:
            ledger.create_room("room_1", "拉面店门口")
            for d in ledger.pending_deliveries(my_bot_id):
                ledger.claim_delivery(d["delivery_id"], my_bot_id)

    **线程安全**：SQLite 连接默认不能跨线程用，这里开 ``check_same_thread=False``
    并用一把 ``RLock`` 串住所有写操作（插件跑在 asyncio 单线程里，
    但 ``asyncio.to_thread`` 会另起线程）。
    """

    def __init__(self, path: str, bot_id: str = "", readonly: bool = False) -> None:
        self._path = str(path or "")
        self._bot_id = str(bot_id or "")
        # 遗留只读开关（2026-12-01 为 mock 演示引入；2026-12-15 mock 模式已删除，
        # plugin.py 现行不传 readonly=True，恒为 False）：本仓库内无调用方传 True，
        # 参数与分支保留未删；只读时写事务提交回滚，一处拦在 write() ⇒ 覆盖所有写路径。
        self._readonly = bool(readonly)
        self._conn: Optional[sqlite3.Connection] = None
        self._lock = threading.RLock()
        # 2026-12-24：外置媒体仓库目录与背景：<账本目录>/media/
        self._media_root = (
            os.path.join(os.path.dirname(os.path.abspath(self._path)), "media")
            if self._path else ""
        )
        self._media_store_obj: Optional[MediaStore] = None
        # ★ R-01（2026-12-31）：高频只读列表（成员/房间/Bot 状态）的进程内短 TTL
        #   缓存（2 秒）。跨进程写入最多 2 秒后可见；本进程任何写事务提交即整体失效。
        self._read_cache: Dict[str, Any] = {}
        self._read_cache_ttl: float = 2.0
        # 2026-12-26（阶段二补漏 #6）：媒体 data URI 的小型 LRU（按 media_id 索引）。
        # 媒体按 sha256 内容寻址 ⇒ 同一 media_id 的 data URI 不会变；分片取图时
        # 每片都要整串 base64，缓存后同一条媒体只需读盘 + 编码一次。按字符总量封顶。
        self._uri_cache: "OrderedDict[str, str]" = OrderedDict()
        self._uri_cache_chars = 0
        self._uri_cache_lock = threading.Lock()
        # ⚠️⚠️ **专属单线程 executor** —— 账本的所有读写都在这**一个**线程里串行做。
        #    为什么不直接用 asyncio.to_thread：那是**默认线程池**
        #    （max_workers = min(32, cpu+4)）⇒ 回读一轮 14 条消息 × 2 次账本操作
        #    = 28 个任务，两个 Bot 的进程各一份 ⇒ **把默认池占满**
        #    ⇒ 宿主的组件调用（也要线程）排在后面 ⇒ **10 秒超时**（实测）。
        #    专属单线程 ⇒ 账本访问串行、不占默认池、跨进程写锁争用也最小。
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="chatroom-ledger"
        )

    # ── 进程内只读短缓存（★ R-01）────────────────────────────────────────
    #
    # 用途：`list_members` / `list_rooms` / `list_bot_status` 是页面与回读循环的
    # 高频纯读；旧版每次都排到专属线程、抢同一把账本锁。缓存 2 秒 + 写后失效，
    # 不改变调用方任何语义（返回的仍是独立 dict 列表，调用方改它不影响缓存）。
    def _read_cache_get(self, key: Any) -> Any:
        cache = getattr(self, "_read_cache", None)
        if not isinstance(cache, dict):
            return None
        item = cache.get(key)
        if not item:
            return None
        ts, value = item
        ttl = float(getattr(self, "_read_cache_ttl", 2.0) or 2.0)
        if (time.monotonic() - float(ts)) > ttl:
            cache.pop(key, None)
            return None
        return value

    def _read_cache_put(self, key: Any, value: Any) -> None:
        cache = getattr(self, "_read_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._read_cache = cache
        cache[key] = (time.monotonic(), value)

    def _read_cache_clear(self) -> None:
        cache = getattr(self, "_read_cache", None)
        if isinstance(cache, dict) and cache:
            cache.clear()

    #: 写事务 SQL 实际改到的表 → 需要失效的只读缓存名（★ R-01 2027-01-01）
    _READ_CACHE_TABLES = {
        "member": "list_members",
        "room": "list_rooms",
        "bot_status": "list_bot_status",
    }

    def _read_cache_clear_for_sql(self, sqls: Optional[List[str]]) -> None:
        """按写事务实际改到的表定向失效只读缓存。

        旧版每次写事务（包括每条消息的 append_message）都清空全部缓存 ⇒
        活跃聊天里 list_members/list_rooms/list_bot_status 几乎次次未命中。
        ``sqls is None``（trace 抓取失败）⇒ 退回全清，保证读己之写一致。
        """
        cache = getattr(self, "_read_cache", None)
        if not isinstance(cache, dict) or not cache:
            return
        if sqls is None:
            self._read_cache_clear()
            return
        names = set()
        pats = (
            r"^\s*(?:INSERT|REPLACE)\s+(?:OR\s+\w+\s+)?INTO\s+[\"`\[]?(\w+)",
            r"^\s*UPDATE\s+(?:OR\s+\w+\s+)?[\"`\[]?(\w+)",
            r"^\s*DELETE\s+FROM\s+[\"`\[]?(\w+)",
        )
        for sql in sqls:
            if not isinstance(sql, str):
                continue
            for pat in pats:
                m = re.match(pat, sql, re.IGNORECASE)
                if not m:
                    continue
                table = m.group(1).lower()
                cache_name = self._READ_CACHE_TABLES.get(table)
                if cache_name:
                    names.add(cache_name)
                    break
        if not names:
            return
        for key in list(cache.keys()):
            cname = key[0] if isinstance(key, tuple) and key else key
            if cname in names:
                cache.pop(key, None)

    # ── 身份 ────────────────────────────────────────────────────────────

    async def run(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        """把一个同步的账本操作丢到**专属单线程**上跑（不占默认线程池）。

        ⚠️ 组件调用（宿主→插件）走的是 ``runner_main._invoke_plugin_callable``：
        **同步函数丢默认线程池、异步函数直接 await** ⇒ 我们的账本操作
        如果用 ``asyncio.to_thread``，会和组件调用抢同一个池 ⇒ 超时。
        """
        import asyncio as _asyncio
        import logging as _lg
        import time as _tm
        _t0 = _tm.time()
        _exec_box: List[float] = []

        def _timed_call() -> Any:
            _t1 = _tm.time()
            try:
                return func(*args, **kwargs)
            finally:
                _exec_box.append(_tm.time() - _t1)

        result = await _asyncio.get_running_loop().run_in_executor(
            self._executor, _timed_call
        )
        _elapsed = _tm.time() - _t0
        if _elapsed > 0.5:
            _exec = _exec_box[0] if _exec_box else 0.0
            _queue = max(0.0, _elapsed - _exec)
            _lg.getLogger("plugin.maiknock.webui_companion").warning(
                "[聊天室] 账本操作慢：%s 用了 %.2fs（执行 %.2fs + 排队 %.2fs）",
                getattr(func, "__name__", func), _elapsed, _exec, _queue,
            )
        return result

    @property
    def path(self) -> str:
        return self._path

    @property
    def bot_id(self) -> str:
        """本实例代表的 Bot id（由调用方传入；账本自己不猜）。"""
        return self._bot_id

    @property
    def media_root(self) -> str:
        """外置媒体仓库目录（与账本同级的 ``media/``）。"""
        return self._media_root

    def _media_store(self) -> MediaStore:
        if self._media_store_obj is None:
            self._media_store_obj = MediaStore(self._media_root)
        return self._media_store_obj

    # ── 媒体 data URI 缓存（2026-12-26 阶段二补漏 #6）───────────────────
    #: 缓存总量上限（字符数）与单条上限：媒体按 sha256 寻址，不可变 ⇒ 无需按时间失效。
    _URI_CACHE_MAX_CHARS = 24_000_000
    _URI_CACHE_MAX_ITEM = 4_000_000

    def _uri_cache_get(self, media_id: str) -> str:
        key = str(media_id or "")
        lock = getattr(self, "_uri_cache_lock", None)
        if not key or lock is None:
            return ""
        with lock:
            val = self._uri_cache.get(key)
            if val is None:
                return ""
            try:
                self._uri_cache.move_to_end(key)
            except Exception:  # noqa: BLE001
                pass
            return val

    def _uri_cache_put(self, media_id: str, uri: str) -> None:
        key = str(media_id or "")
        lock = getattr(self, "_uri_cache_lock", None)
        if not key or not uri or lock is None:
            return
        if len(uri) > int(self._URI_CACHE_MAX_ITEM):
            return
        with lock:
            old = self._uri_cache.pop(key, None)
            if old is not None:
                self._uri_cache_chars -= len(old)
            self._uri_cache[key] = uri
            self._uri_cache_chars += len(uri)
            while self._uri_cache_chars > int(self._URI_CACHE_MAX_CHARS) and self._uri_cache:
                _key, _val = self._uri_cache.popitem(last=False)
                self._uri_cache_chars -= len(_val)

    def _drop_uri_cache(self, media_id: str) -> None:
        key = str(media_id or "")
        lock = getattr(self, "_uri_cache_lock", None)
        if not key or lock is None:
            return
        with lock:
            old = self._uri_cache.pop(key, None)
            if old is not None:
                self._uri_cache_chars -= len(old)

    def _store_data_uri(self, data_uri: str) -> Optional[Tuple[str, str, str, int]]:
        """把一份 data URI 写入外置仓库；非法/写盘失败返回 None。"""
        if not data_uri:
            return None
        try:
            return store_data_uri(self._media_store(), data_uri)
        except Exception:  # noqa: BLE001 - 外置失败按不可迁移处理
            return None

    @staticmethod
    def _insert_media_blob(conn: sqlite3.Connection, info: Tuple[str, str, str, int]) -> None:
        media_id, mime, ext, size = info
        conn.execute(
            "INSERT OR IGNORE INTO media_blob(media_id, mime, ext, size, created_at)"
            " VALUES (?,?,?,?,?)",
            (str(media_id), normalize_mime(mime), str(ext or "bin"), int(size), time.time()),
        )

    def _gc_ref_media_in_txn(self, conn: sqlite3.Connection) -> None:
        """参考图引用变更后顺手回收无人引用的公账媒体（失败不影响主流程）。

        ``min_age_sec=300``：刚写入、还没被任何行引用的新图受保护，不误删。
        回收口径已包含三处造型表的 ref_images 列（见 mediastore._referenced_media_ids）。
        """
        try:
            gc_unreferenced_media(conn, self.media_root, min_age_sec=300.0)
        except Exception:  # noqa: BLE001
            pass

    def store_ref_image(self, data_uri: str) -> Optional[Dict[str, Any]]:
        """把一张参考图 data URI 存进公账（MediaStore 文件 + media_blob 行）。

        返回 ``{"media_id", "mime", "ext", "size", "chunks"}``（media_id = 内容 sha256）；
        只读 / 非法 / 写盘失败返回 None。同一张图重复存入天然去重（同指纹同文件）。
        """
        if self._readonly:
            return None
        info = self._store_data_uri(data_uri)
        if not info:
            return None
        mid, mime, ext, size = info
        if len(str(mid)) != 64:
            return None
        try:
            with self.write() as conn:
                self._insert_media_blob(conn, info)
                # 2027-01-02 W-04：上传后先挂 30 分钟暂存引用，防止未保存草稿被 GC 误删
                mark_pending_ref(conn, mid)
        except Exception:  # noqa: BLE001
            return None
        clean_mime = normalize_mime(mime)
        return {
            "media_id": str(mid),
            "mime": clean_mime,
            "ext": str(ext or "bin"),
            "size": int(size),
            "chunks": int(data_uri_chunk_count(clean_mime, int(size))),
        }

    def get_media_meta(self, media_id: str) -> Optional[Dict[str, Any]]:
        """按公账媒体指纹取元数据（mime / ext / size / chunks）；非法 / 缺失返回 None。"""
        digest = normalize_ref_image_id(media_id)
        if not digest:
            return None
        meta = self._media_meta_by_id(digest)
        if not meta:
            return None
        mime, ext, size = meta
        return {
            "media_id": digest,
            "mime": mime,
            "ext": ext,
            "size": size,
            "chunks": int(data_uri_chunk_count(mime, size)),
        }

    def get_ref_image_uri(self, media_id: str) -> str:
        """按参考图指纹取完整 data URI（分片取图 ``ref:<sha>`` 用）；非法 / 缺失返回空串。"""
        digest = normalize_ref_image_id(media_id)
        if not digest:
            return ""
        return self._media_uri_by_id(digest)

    def _migrate_legacy_media(self) -> None:
        """把旧 ``emoji_data`` / ``voice_blob.data_uri`` 迁到外置媒体仓库。

        幂等、分批（每批 4 条，避免一次性把几十 MB base64 全读进内存）。
        迁移成功：写文件 + 写 media_blob + 清空旧列并填引用列；
        旧数据非法/解不开：按“不可迁移旧数据可丢弃”清理引用（绝不留下孤儿）。
        """
        import logging

        if self._readonly or not self._media_root:
            return
        log = logging.getLogger("plugin.maiknock.webui_companion")
        store = self._media_store()
        counts = {
            "msg_ok": 0, "msg_drop": 0,
            "voice_ok": 0, "voice_drop": 0,
            "voice_orphan": 0,
        }
        # ① message.emoji_data → emoji_media_id
        last_rowid = 0
        while True:
            with self.read() as conn:
                rows = conn.execute(
                    "SELECT rowid AS _rid, message_id, emoji_data FROM message"
                    " WHERE rowid > ? AND emoji_data != '' ORDER BY rowid LIMIT 4",
                    (last_rowid,),
                ).fetchall()
            if not rows:
                break
            last_rowid = int(rows[-1]["_rid"] or 0)
            prepared: List[Tuple[str, Optional[Tuple[str, str, str, int]]]] = []
            for row in rows:
                mid = str(row["message_id"] or "")
                raw_uri = str(row["emoji_data"] or "")
                info = store_data_uri(store, raw_uri) if raw_uri else None
                prepared.append((mid, info))
            with self.write() as conn:
                for mid, info in prepared:
                    if info:
                        self._insert_media_blob(conn, info)
                        conn.execute(
                            "UPDATE message SET emoji_data = '', emoji_media_id = ?"
                            " WHERE message_id = ?",
                            (info[0], mid),
                        )
                        counts["msg_ok"] += 1
                    else:
                        # 解不开的旧图：清掉旧 base64，不留半坏引用
                        conn.execute(
                            "UPDATE message SET emoji_data = '' WHERE message_id = ?",
                            (mid,),
                        )
                        counts["msg_drop"] += 1
        # ② voice_blob.data_uri → media_id
        last_rowid = 0
        while True:
            with self.read() as conn:
                rows = conn.execute(
                    "SELECT rowid AS _rid, voice_id, data_uri FROM voice_blob"
                    " WHERE rowid > ? AND data_uri != '' ORDER BY rowid LIMIT 4",
                    (last_rowid,),
                ).fetchall()
            if not rows:
                break
            last_rowid = int(rows[-1]["_rid"] or 0)
            prepared = []
            for row in rows:
                vid = str(row["voice_id"] or "")
                raw_uri = str(row["data_uri"] or "")
                info = store_data_uri(store, raw_uri) if raw_uri else None
                prepared.append((vid, info))
            with self.write() as conn:
                for vid, info in prepared:
                    if info:
                        self._insert_media_blob(conn, info)
                        conn.execute(
                            "UPDATE voice_blob SET data_uri = '', media_id = ?"
                            " WHERE voice_id = ?",
                            (info[0], vid),
                        )
                        counts["voice_ok"] += 1
                    else:
                        # 解不开的旧语音：删 voice_blob 并清掉消息上的坏引用
                        conn.execute("DELETE FROM voice_blob WHERE voice_id = ?", (vid,))
                        conn.execute(
                            "UPDATE message SET voice_id = '', voice_emotion = ''"
                            " WHERE voice_id = ?",
                            (vid,),
                        )
                        counts["voice_drop"] += 1
        # ③ 清掉没有任何音频内容的空 voice_blob 行
        with self.write() as conn:
            conn.execute(
                "DELETE FROM voice_blob WHERE data_uri = '' AND media_id = ''"
            )
        # ④ 清理无消息引用的旧语音行（按创建时间留 10 分钟保护窗口，避开
        #    save_voice → attach_voice 的正常写入窗口）。
        cutoff = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 600.0)
        )
        with self.read() as conn:
            orphan_ids = orphan_voice_ids(conn, older_than=cutoff)
        if orphan_ids:
            orphan_media: List[Tuple[str, str]] = []
            with self.write() as conn:
                for vid in orphan_ids:
                    vrow = conn.execute(
                        "SELECT media_id FROM voice_blob WHERE voice_id = ?",
                        (vid,),
                    ).fetchone()
                    cur = conn.execute(
                        "DELETE FROM voice_blob WHERE voice_id = ?"
                        " AND voice_id NOT IN"
                        " (SELECT voice_id FROM message WHERE voice_id != '')",
                        (vid,),
                    )
                    deleted = int(cur.rowcount or 0)
                    counts["voice_orphan"] += deleted
                    if not deleted:
                        continue
                    media_id = str(vrow["media_id"] or "") if vrow else ""
                    if not media_id:
                        continue
                    still = conn.execute(
                        "SELECT 1 FROM message WHERE emoji_media_id = ?"
                        " UNION SELECT 1 FROM voice_blob WHERE media_id = ? LIMIT 1",
                        (media_id, media_id),
                    ).fetchone()
                    if still:
                        continue
                    ext_row = conn.execute(
                        "SELECT ext FROM media_blob WHERE media_id = ?",
                        (media_id,),
                    ).fetchone()
                    ext = str(ext_row["ext"] or "bin") if ext_row else "bin"
                    conn.execute(
                        "DELETE FROM media_blob WHERE media_id = ?", (media_id,)
                    )
                    orphan_media.append((media_id, ext))
            # 事务提交后再删磁盘文件（这些是本次确认无引用的媒体）。
            for media_id, ext in orphan_media:
                try:
                    self._media_store().delete(media_id, ext)
                except Exception:  # noqa: BLE001
                    pass
        # ⑤ 回收无引用媒体文件/元数据（保护窗口 10 分钟）
        gc = self._gc_media_store(min_age_sec=600.0)
        if any(int(v or 0) for v in counts.values()) or int(gc.get("files") or 0):
            log.info(
                "[聊天室] 媒体外置迁移完成：图片 %d→文件(%d丢弃)，语音 %d→文件(%d丢弃)，"
                "孤儿语音 %d，回收文件 %d",
                counts["msg_ok"], counts["msg_drop"], counts["voice_ok"],
                counts["voice_drop"], counts["voice_orphan"],
                int(gc.get("files") or 0),
            )

    def _gc_media_store(self, min_age_sec: float = 0.0) -> Dict[str, Any]:
        """回收无引用媒体（DB 行 + 磁盘文件）；只读模式跳过。

        2026-12-26（阶段二补漏 #5）：把重活挪出写事务 ——
        ① 只读连接上预扫候选（无候选直接返回，不开写事务）；
        ② 短写事务内按最新引用重检、只删 ``media_blob`` 行；
        ③ 提交后再删磁盘文件与空目录。
        """
        if self._readonly or not self._media_root:
            return {}
        stats: Dict[str, Any] = {"blobs": 0, "files": 0, "bytes": 0}
        try:
            with self.read() as conn:
                plan = collect_gc_candidates(conn, self._media_root, min_age_sec=min_age_sec)
        except Exception:  # noqa: BLE001 - 回收失败不影响主流程
            return {}
        blob_cands = list(plan.get("blobs") or [])
        file_cands = list(plan.get("files") or [])
        if not blob_cands and not file_cands:
            return {}
        dead: List[Tuple[str, str]] = []
        if blob_cands:
            try:
                with self.write() as conn:
                    dead = apply_gc_blobs(conn, blob_cands, min_age_sec=min_age_sec)
            except Exception:  # noqa: BLE001 - 回收失败不影响主流程
                dead = []
        stats["blobs"] = len(dead)
        store = self._media_store()
        for media_id, ext in dead:
            self._drop_uri_cache(media_id)
            try:
                if store.delete(media_id, ext):
                    stats["files"] += 1
            except Exception:  # noqa: BLE001
                pass
        for raw_path, size in file_cands:
            try:
                os.unlink(str(raw_path))
                stats["files"] += 1
                stats["bytes"] += int(size or 0)
            except OSError:
                pass
        try:
            if os.path.isdir(self._media_root):
                for name in os.listdir(self._media_root):
                    sub = os.path.join(self._media_root, name)
                    if os.path.isdir(sub):
                        try:
                            os.rmdir(sub)
                        except OSError:
                            pass
        except OSError:
            pass
        return stats

    # ── 连接 ────────────────────────────────────────────────────────────

    def open(self) -> None:
        """打开连接 + 建表。

        ⚠️ **DDL 只在这里跑一次** —— 热路径上建表会拖慢每一次读写，
        也会在多进程同时建表时制造不必要的锁竞争。
        """
        if not self._path:
            raise LedgerError("账本路径为空：请在插件配置里填 [chatroom].ledger_path")
        parent = os.path.dirname(os.path.abspath(self._path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(
            self._path,
            timeout=5.0,
            isolation_level=None,      # 自己管事务（autocommit 模式）
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        self._apply_pragmas(conn)
        for ddl in SCHEMA:
            conn.execute(ddl)
        # ⚠️ 迁移：**已存在**的表要补列（CREATE TABLE IF NOT EXISTS 不会加列）
        for table, columns in MIGRATIONS.items():
            added = _ensure_columns(conn, table, columns)
            if added:
                self._log_migration(table, added)
        # 2026-12-12：backfill —— 迁移前已是傀儡(puppet=1)的老行补上常驻标记，
        # 让它们在本次升级后就享受「聊天流/相通组常驻」，不用重新转一次。
        # 幂等：只把 pin 从 0 补成 1，不动已经 pin=1 或普通 Bot。
        conn.execute(
            "UPDATE member SET puppet_pin=1 WHERE puppet=1 AND puppet_pin=0"
        )
        # 2026-12-21：bot_appearance → character_appearance 迁移（幂等）。
        # 只迁「目标还不存在」的 Bot 成员；已存在的行（用户后来手填过）绝不覆盖。
        # 映射：member.kind='bot' 且 member.bot_id = bot_appearance.bot_id。
        # 一个 bot_id 可能对应多个 member（本体 + 傀儡副本）⇒ 各自拿到同一份初始造型。
        try:
            conn.execute(
                "INSERT OR IGNORE INTO character_appearance"
                " (member_id, gender, age, body, hair, clothing, source, updated_at)"
                " SELECT m.member_id, b.gender, b.age, b.body, b.hair, b.clothing,"
                " 'legacy', b.updated_at"
                " FROM bot_appearance b JOIN member m ON m.bot_id = b.bot_id"
                " WHERE m.kind = 'bot'"
            )
        except Exception as exc:  # noqa: BLE001
            # 迁移失败不能挡住启动：旧表仍在，功能降级为「读不到旧造型」而非崩溃。
            import logging as _lg
            _lg.getLogger("plugin.maiknock.webui_companion").warning("角色造型迁移失败：%r", exc)
        # 2026-12-29：character_appearance → character_dynamic_appearance 回填（幂等）。
        # 老数据没有动态快照 ⇒ 用现有造型补一份，升级后下拉框「随剧情变化」不会空。
        try:
            conn.execute(
                "INSERT OR IGNORE INTO character_dynamic_appearance"
                " (member_id, gender, age, body, hair, clothing, updated_at)"
                " SELECT member_id, gender, age, body, hair, clothing, updated_at"
                " FROM character_appearance"
                " WHERE COALESCE(gender, '') <> '' OR COALESCE(age, '') <> ''"
                "    OR COALESCE(body, '') <> '' OR COALESCE(hair, '') <> ''"
                "    OR COALESCE(clothing, '') <> ''"
            )
        except Exception as exc:  # noqa: BLE001
            import logging as _lg
            _lg.getLogger("plugin.maiknock.webui_companion").warning("动态造型回填失败：%r", exc)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_error_report_last_seen ON error_report(last_seen)")
        # 遗留只读分支（现行恒 False）：若只读则跳过所有**直连写**的启动维护 ——
        # 它们不经过 write()，不受 write() 回滚保护。DDL / 补列是幂等结构操作，保留。
        if not self._readonly:
            conn.execute("UPDATE error_report SET last_seen=created_at WHERE last_seen=''")
            try:
                ver_row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'schema_version'"
                ).fetchone()
                cur_ver = str(ver_row[0]) if ver_row else ""
                if cur_ver != str(SCHEMA_VERSION):
                    conn.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                        (str(SCHEMA_VERSION),),
                    )
                    import logging as _lg_ver
                    _lg_log = _lg_ver.getLogger("plugin.maiknock.webui_companion")
                    _lg_log.info(
                        "[聊天室] 账本 schema 版本：%s → %s",
                        cur_ver or "(空)", SCHEMA_VERSION,
                    )
                    # 2026-12-24 P2-2：结构升级时顺带做一次 quick_check，异常只告警不拦启动。
                    try:
                        qc = conn.execute("PRAGMA quick_check").fetchone()
                        qc_text = str(qc[0]) if qc else ""
                        if qc_text and qc_text.lower() != "ok":
                            _lg_log.warning("[聊天室] 账本 quick_check 异常：%s", qc_text[:200])
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001 - 版本记录失败不影响启动
                pass
            # 2026-12-24 P2-2：每 24 小时最多做一次 quick_check 定期体检（异常只告警）。
            try:
                integ_row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'last_integrity_check_at'"
                ).fetchone()
                last_ts = 0.0
                if integ_row and str(integ_row[0] or "").strip():
                    try:
                        last_ts = float(integ_row[0])
                    except (TypeError, ValueError):
                        last_ts = 0.0
                now_ts = time.time()
                if now_ts - last_ts >= 86400.0:
                    qc = conn.execute("PRAGMA quick_check").fetchone()
                    qc_text = str(qc[0]) if qc else ""
                    if qc_text and qc_text.lower() != "ok":
                        logging.getLogger("plugin.maiknock.webui_companion").warning(
                            "[聊天室] 账本定期 quick_check 异常：%s", qc_text[:200],
                        )
                    conn.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES ('last_integrity_check_at', ?)",
                        (str(now_ts),),
                    )
            except Exception:  # noqa: BLE001
                pass
        self._conn = conn
        if self._readonly:
            return
        # 2026-12-24：把账本里旧的 base64 媒体迁移到外置内容寻址仓库（幂等）。
        try:
            self._migrate_legacy_media()
        except Exception as exc:  # noqa: BLE001 - 迁移失败不能挡住启动
            import logging as _lg
            _lg.getLogger("plugin.maiknock.webui_companion").warning(
                "[聊天室] 媒体外置迁移失败：%r", exc
            )
        # 2026-12-24：把旧 unread_chatroom 整份 JSON 迁成 read_state 游标（幂等）。
        try:
            self._migrate_unread_state()
        except Exception as exc:  # noqa: BLE001 - 迁移失败不能挡住启动
            import logging as _lg
            _lg.getLogger("plugin.maiknock.webui_companion").warning(
                "[聊天室] 未读游标迁移失败：%r", exc
            )
        # ⚠️⚠️ **自愈：修掉历史上被写坏的 config_json**（存/取不对称的遗留）。
        #    坏掉的行可能有几百 MB ⇒ 库文件涨到 GB 级 ⇒ 页面读账本直接超时。
        #    这里是**唯一**该做清理的地方：进程启动时跑一次，不在热路径上。
        self._repair_config_json()
        self.prune_error_reports()
        # ⚠️ **修完行还要把空间还回去**（VACUUM）——
        #    修好的行只占几 KB，但**文件不会自己缩**（释放的页还在 freelist 里）
        #    ⇒ 1.6 GB 的库文件会一直占着磁盘。
        #    ⚠️ VACUUM 需要**独占**这个库 ⇒ 另一个 Bot 进程开着就会失败
        #    ⇒ 失败就失败，不影响功能（每个进程启动时都会再试一次）。
        self._vacuum_if_wasted()

    def _repair_config_json(self) -> None:
        """把异常膨胀（或多层转义）的 ``config_json`` 修回正常值。

        ⚠️ **为什么需要**：早期版本的 ``load_state`` 没把 ``config_json`` 解析回 dict，
        ``save_state`` 又 dumps 一次 ⇒ 每轮存/取**长度翻倍**
        （实测：``"{}"`` 经过 28 轮往返变成 **512 MiB**，3 个房间把库撑到 **1.6 GB**）。

        修法：把每行的值**剥回**原样再写回；剥不动（超上限）就置空
        （房间配置不是核心数据，丢了不影响剧情）。
        """
        import logging

        log = logging.getLogger("plugin.maiknock.webui_companion")
        try:
            # ⚠️⚠️ **绝对不要 SELECT 整列** ——
            #    坏行可能有几百 MB ⇒ 一次性读进 Python 就是几个 GB 的内存 ⇒ OOM。
            #    只取**长度**和**首字符**（让 SQL 侧算，不进 Python）。
            with self.read() as conn:
                rows = conn.execute(
                    "SELECT room_id, LENGTH(config_json) AS n,"
                    " SUBSTR(config_json, 1, 1) AS head FROM room"
                ).fetchall()
        except sqlite3.Error as exc:
            log.warning("[聊天室] 检查房间 config_json 失败：%r", exc)
            return
        broken = []
        for row in rows:
            room_id = str(row["room_id"])
            size = int(row["n"] or 0)
            head = str(row["head"] or "")
            # ⚠️⚠️ **判据是「结构」不是「大小」** ——
            #    好的 config_json 是 **JSON 对象**（以 ``{`` 开头）；
            #    被裹了转义的坏行是 **JSON 字符串**（以 ``"`` 开头）。
            #    只按大小判断会漏掉「只裹了几层、但还没到 64 KiB」的行
            #    （那行照样会让每一轮存/取继续翻倍 ⇒ 迟早又膨胀回去）。
            if head == "{" and size <= _CONFIG_JSON_MAX_BYTES:
                continue        # 形状对 ⇒ 大概率没问题
            broken.append((room_id, size, head))
        if not broken:
            return
        log.error(
            "[聊天室] ⚠️ 发现 %d 个房间的 config_json 异常（%s）⇒ 正在修复",
            len(broken),
            "、".join(f"{rid}:{size}字节/首字符{head!r}" for rid, size, head in broken),
        )
        fixed = 0
        try:
            with self.write() as conn:
                for room_id, size, _head in broken:
                    if size > _CONFIG_JSON_MAX_BYTES:
                        # ⚠️ **太大的行：直接用 SQL 覆写，不进 Python**
                        #    （读进 Python 就是几百 MB 的内存 ⇒ OOM）
                        conn.execute(
                            "UPDATE room SET config_json = '{}' WHERE room_id = ?",
                            (room_id,),
                        )
                    else:
                        # 小行才值得剥：多层转义能被还原成原值
                        row = conn.execute(
                            "SELECT config_json FROM room WHERE room_id = ?",
                            (room_id,),
                        ).fetchone()
                        value = _decode_config_json(row["config_json"] if row else None)
                        conn.execute(
                            "UPDATE room SET config_json = ? WHERE room_id = ?",
                            (json.dumps(value, ensure_ascii=False), room_id),
                        )
                    fixed += 1
        except sqlite3.Error as exc:
            log.error("[聊天室] 修复房间 config_json 失败：%r", exc)
            return
        log.info("[聊天室] 已修复 %d 个房间的 config_json", fixed)

    def _vacuum_if_wasted(self) -> None:
        """库文件「虚胖」时做一次 VACUUM + checkpoint，把它缩回实际大小。

        ⚠️ **两种「虚胖」要分清**（踩过）：

        ① **freelist 里的空页** —— 数据被删/改小了，页还在文件里。
           ⇒ 靠 ``PRAGMA freelist_count`` 判断，``VACUUM`` 能解决。

        ② **主文件没被截断** —— WAL 模式下 ``VACUUM`` 只把新内容写进 WAL，
           **主库文件的大小不变**（实测：日志说「1538 MB → 0 MB」，
           磁盘上还是 1.6 GB！）。
           ⇒ 靠**磁盘实际大小 vs 逻辑大小**判断，``wal_checkpoint(TRUNCATE)`` 才能解决。

        两种都做：先按需 VACUUM，再无条件 checkpoint（把 WAL 写回主文件并截断）。
        """
        import logging
        import os

        log = logging.getLogger("plugin.maiknock.webui_companion")
        try:
            conn = self._require_conn()
            page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
            free_count = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
            page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        except sqlite3.Error as exc:
            log.warning("[聊天室] 读账本页数失败：%r", exc)
            return
        # ⚠️⚠️ **「实际用掉」的字节数 = (总页数 - freelist 页数) × 页大小** ——
        #    `page_count` **包含** freelist 里的空页！直接拿它算「逻辑大小」
        #    会得到和磁盘大小差不多的数 ⇒ 永远判定不出「虚胖」（我自己踩过）。
        used_bytes = max(0, page_count - free_count) * page_size
        try:
            disk_bytes = os.path.getsize(self._path)
        except OSError:
            disk_bytes = used_bytes
        # ★ N-12（2026-12-31）：旧判据「磁盘 > 实际用掉 ×1.5」在小库上恒成立（7 MB
        #   每次启动都判虚胖 → 空跑 checkpoint + 刷 INFO，大小 7 MB → 7 MB 不变）。
        #   改为「确实有可回收空间」才动手：freelist 空页 ≥1000，或磁盘比逻辑大小
        #   多出 >20 MB（主文件未截断/WAL 堆积）。
        wasted = free_count >= 1000 or (disk_bytes - used_bytes) > 20 * 1024 * 1024
        if not wasted:
            return
        before_mb = disk_bytes / (1024 * 1024)
        # ① freelist 里堆了空页 ⇒ 先 VACUUM（把空页扔掉）
        if free_count >= 1000:
            log.warning(
                "[聊天室] 账本有大量空页（%d/%d 页，实际只用 %.0f MB，磁盘占 %.0f MB）"
                "⇒ 正在 VACUUM 瘦身",
                free_count, page_count, used_bytes / (1024 * 1024), before_mb,
            )
            try:
                conn.execute("VACUUM")
                # 2026-12-24 修复：VACUUM 可能重排无显式 INTEGER PRIMARY KEY 的 message 表 rowid，
                # 用 last_read_message_id 重新对齐未读游标（read_state 表不存在时跳过）。
                try:
                    conn.execute(
                        "UPDATE read_state SET last_read_rowid = ("
                        " SELECT m.rowid FROM message m"
                        " WHERE m.message_id = read_state.last_read_message_id)"
                        " WHERE last_read_message_id != '' AND EXISTS ("
                        " SELECT 1 FROM message m"
                        " WHERE m.message_id = read_state.last_read_message_id)"
                    )
                except sqlite3.Error as cur_exc:
                    log.warning("[聊天室] VACUUM 后重建未读游标失败：%r", cur_exc)
            except sqlite3.Error as exc:
                # ⚠️ 另一个 Bot 进程开着这个库时会失败 ⇒ 不当回事
                log.warning("[聊天室] VACUUM 未能执行（可能有别的进程在用）：%r", exc)
        # ② ⚠️ **checkpoint(TRUNCATE) 才是真正让磁盘文件缩小的那一步** ——
        #    WAL 模式下 VACUUM 只写 WAL，主库文件大小不变。
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error as exc:
            log.warning("[聊天室] WAL checkpoint 未完成：%r", exc)
        try:
            disk_after = os.path.getsize(self._path)
        except OSError:
            disk_after = used_bytes
        after_mb = disk_after / (1024 * 1024)
        # ★ N-12：确实回收了空间（或做过 VACUUM）才记 INFO；只是空跑 checkpoint 降 debug
        if free_count >= 1000 or (before_mb - after_mb) >= 1.0:
            log.info(
                "[聊天室] 账本瘦身：%.0f MB → %.0f MB", before_mb, after_mb,
            )
        else:
            log.debug(
                "[聊天室] 账本 checkpoint 完成（无可回收空间）：%.0f MB → %.0f MB",
                before_mb, after_mb,
            )

    @staticmethod
    def _log_migration(table: str, added: List[str]) -> None:
        """迁移日志（补了列要说一声，别静默）。"""
        import logging

        logging.getLogger("plugin.maiknock.webui_companion").info(
            "[聊天室] 账本迁移：表 %s 补了列 %s", table, "、".join(added)
        )

    @staticmethod
    def _apply_pragmas(conn: sqlite3.Connection) -> None:
        """并发相关的 PRAGMA。**多进程同时设 WAL 可能报 locked ⇒ 忽略它**。"""
        for stmt in (
            "PRAGMA journal_mode=WAL",     # 写不阻塞读
            # ⚠️ **别等太久**：撞锁时这是**同步阻塞**，会卡住插件的事件循环
            #    ⇒ 宿主调不动插件的组件接口 ⇒ 页面全部超时（实测踩过）。
            #    等 1.5 秒拿不到锁就快速失败，让上层重试。
            "PRAGMA busy_timeout=1500",
            "PRAGMA synchronous=NORMAL",   # WAL 下的常规取舍：崩溃不丢、掉电可能丢最后几笔
            "PRAGMA foreign_keys=ON",
        ):
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError:
                # WAL 模式切换是全局的，多进程同时切会有一方拿到 locked —— 无所谓，
                # 已经有进程切好了。不许因此把整个账本判成不可用。
                pass

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def __enter__(self) -> "ChatroomLedger":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def connected(self) -> bool:
        return self._conn is not None

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise LedgerError("账本未打开：先调用 open()")
        return self._conn

    # ── 事务 ────────────────────────────────────────────────────────────

    @contextmanager
    def write(self):
        """写事务（BEGIN IMMEDIATE）。撞锁自动重试。

        ⚠️ **事务要短**：调用方不要在 `with ledger.write():` 里做网络 IO。
        """
        with self._lock:
            conn = self._require_conn()
            last_exc: Optional[Exception] = None
            wait_started = time.perf_counter()
            retries = 0
            for attempt in range(_RETRY_TIMES):
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    last_exc = exc
                    retries += 1
                    if not _is_locked(exc) or attempt == _RETRY_TIMES - 1:
                        raise
                    time.sleep(_RETRY_BACKOFF_MS[attempt] / 1000.0)
            else:  # pragma: no cover - 上面 break/raise 覆盖
                raise LedgerError(f"写事务开启失败：{last_exc}")
            # 2026-12-24 P2-3：账本锁等待/长事务纳入日志（多 Bot 并发时提前发现锁竞争）。
            wait_sec = time.perf_counter() - wait_started
            if wait_sec >= 0.5 or retries:
                logging.getLogger("plugin.maiknock.webui_companion").warning(
                    "[聊天室][账本锁] 写事务等待 %.2fs（重试 %d 次）",
                    wait_sec, retries,
                )
            tx_started = time.perf_counter()
            # ★ R-01（2027-01-01）：记录本事务改到的表，只失效对应只读缓存
            _traced_sqls: Optional[List[str]] = []
            try:
                conn.set_trace_callback(_traced_sqls.append)
            except Exception:  # noqa: BLE001
                _traced_sqls = None
            try:
                yield conn
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            else:
                if self._readonly:
                    # 遗留只读分支（现行恒 False）：事务内写对当前连接可见，
                    # 提交时回滚 ⇒ 账本文件不变。原为 mock 演示路径，2026-12-15 起未用。
                    conn.execute("ROLLBACK")
                else:
                    try:
                        conn.execute("COMMIT")
                    except sqlite3.Error:
                        try:
                            conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise
                # ★ R-01：按实际改到的表定向失效只读短缓存（读己之写一致）
                self._read_cache_clear_for_sql(_traced_sqls)
                tx_sec = time.perf_counter() - tx_started
                if tx_sec >= 1.0:
                    logging.getLogger("plugin.maiknock.webui_companion").warning(
                        "[聊天室][慢事务] 写事务耗时 %.2fs", tx_sec
                    )
            finally:
                try:
                    conn.set_trace_callback(None)
                except Exception:  # noqa: BLE001
                    pass

    @contextmanager
    def read(self):
        """只读访问。"""
        with self._lock:
            yield self._require_conn()

    # ── 剧情时间锁（所有 Bot 进程共享的时钟状态）────────────────────────

    @staticmethod
    def _clock_scope_ids(raw: Any) -> List[str]:
        """把回合里的 scope JSON 解析成稳定、去重的 Bot id 列表。"""
        try:
            value = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return []
        if not isinstance(value, list):
            return []
        return list(dict.fromkeys(str(x) for x in value if str(x)))

    @classmethod
    def _delivery_clock_scope_ids(
        cls, conn: sqlite3.Connection, row: Any
    ) -> List[str]:
        """一条私聊投递实际参与推进的 Bot 范围（兼容老投递）。

        新投递直接从 ``clock_scope_json`` 读；老投递没有这个字段时回退到
        「对方 Bot + 傀儡 sender」，与 F-59 止血版保持一致。
        """
        raw = row["clock_scope_json"] if "clock_scope_json" in row.keys() else ""
        ids = cls._clock_scope_ids(raw)
        if ids:
            return ids
        ids = []
        target = str(row["target_bot_id"] or "")
        if target:
            ids.append(target)
        sender_mid = str(row["sender_member_id"] or "")
        if sender_mid:
            member = conn.execute(
                "SELECT bot_id, kind, puppet FROM member WHERE member_id = ?",
                (sender_mid,),
            ).fetchone()
            if (member and str(member["kind"] or "") == "bot"
                    and bool(member["puppet"])):
                bid = str(member["bot_id"] or "")
                if bid and bid not in ids:
                    ids.append(bid)
        return ids

    @staticmethod
    def _active_room_turn_ids(
        conn: sqlite3.Connection, bot_ids: List[str]
    ) -> List[str]:
        """scope 与给定 Bot 有交集、且仍有台词单在途的 open 轮次。"""
        wanted = {str(x) for x in bot_ids if str(x)}
        if not wanted:
            return []
        out: List[str] = []
        rows = conn.execute(
            "SELECT turn_id, clock_scope_json FROM turn WHERE state = 'open'"
        ).fetchall()
        for row in rows:
            scope = set(ChatroomLedger._clock_scope_ids(row["clock_scope_json"]))
            if not wanted.intersection(scope):
                continue
            active = conn.execute(
                "SELECT 1 FROM delivery WHERE turn_id = ? AND state IN (?, ?) LIMIT 1",
                (str(row["turn_id"]), DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchone()
            if active:
                out.append(str(row["turn_id"]))
        return out

    @classmethod
    def _active_private_delivery_ids(
        cls, conn: sqlite3.Connection, bot_ids: List[str]
    ) -> List[str]:
        """scope 与给定 Bot 有交集的在途私聊投递。"""
        wanted = {str(x) for x in bot_ids if str(x)}
        if not wanted:
            return []
        rows = conn.execute(
            "SELECT delivery_id, target_bot_id, sender_member_id, clock_scope_json"
            " FROM delivery WHERE group_id = '' AND room_id LIKE 'private_%'"
            " AND state IN (?, ?)",
            (DELIVERY_PENDING, DELIVERY_DELIVERED),
        ).fetchall()
        return [
            str(row["delivery_id"])
            for row in rows
            if wanted.intersection(cls._delivery_clock_scope_ids(conn, row))
        ]

    @staticmethod
    def _clock_timestamp(raw: Any) -> float:
        """把消息时间戳（epoch 或本地日期串）转成 epoch 秒。"""
        try:
            return float(raw)
        except (TypeError, ValueError):
            text = str(raw or "").strip()
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    return float(time.mktime(time.strptime(text, fmt)))
                except (TypeError, ValueError, OverflowError):
                    continue
        return 0.0

    def get_timeline_clock(self, bot_id: str) -> Optional[Dict[str, Any]]:
        bid = str(bot_id or "").strip()
        if not bid:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM timeline_clock WHERE bot_id = ?", (bid,)
            ).fetchone()
        return dict(row) if row else None

    def set_hidden_window(
        self, bot_id: str, boundary_ts: float, until_ts: float,
        story_span_sec: float = 0.0,
    ) -> Dict[str, Any]:
        """历史入口（2026-12-27 窗口退役后现行回档不调用）：把失忆窗口覆盖写为本次区间。

        现行回档只调用 ``clear_hidden_window`` 删行（不再写窗口，也不再生成失忆声明）；
        本仓库内除 ``merge_hidden_window`` 转发外无调用方（方法保留未删）。

        历史（2026-12-27 前）：与 ``timeline.plan_backward`` 当时的隐藏区间口径一致，
        每次回退覆盖写、不并集累计；``story_span_sec`` = 本次回退的剧情时间跨度。
        """
        bid = str(bot_id or "").strip()
        try:
            b = float(boundary_ts)
            u = float(until_ts)
            sp = max(0.0, float(story_span_sec or 0.0))
        except (TypeError, ValueError):
            return {"ok": False, "error": "窗口时刻无效"}
        if not bid or b <= 0 or u <= b:
            return {"ok": False, "error": "窗口参数不合法"}
        with self.write() as conn:
            conn.execute(
                "INSERT INTO hidden_window(bot_id, boundary_ts, until_ts, story_span_sec, updated_at)"
                " VALUES(?,?,?,?,?) ON CONFLICT(bot_id) DO UPDATE SET"
                " boundary_ts=excluded.boundary_ts, until_ts=excluded.until_ts,"
                " story_span_sec=excluded.story_span_sec,"
                " updated_at=excluded.updated_at",
                (bid, b, u, sp, _now()),
            )
        return {"ok": True, "bot_id": bid, "boundary_ts": b, "until_ts": u, "story_span_sec": sp}

    def merge_hidden_window(
        self, bot_id: str, boundary_ts: float, until_ts: float,
        story_span_sec: float = 0.0,
    ) -> Dict[str, Any]:
        """旧名兼容入口（历史）：2026-12-27 起语义改为覆盖写，等同 set_hidden_window；
        窗口退役后现行流程同样不再调用。"""
        return self.set_hidden_window(bot_id, boundary_ts, until_ts, story_span_sec)

    def clear_hidden_window(self, bot_id: str) -> Dict[str, Any]:
        """★ 2026-12-27（国强拍板）：窗口退役——回档清理后删掉该 Bot 的失忆窗口行。"""
        bid = str(bot_id or "").strip()
        if not bid:
            return {"ok": False, "error": "缺 bot_id"}
        with self.write() as conn:
            cur = conn.execute("DELETE FROM hidden_window WHERE bot_id = ?", (bid,))
        return {"ok": True, "bot_id": bid, "cleared": int(cur.rowcount or 0)}

    def get_hidden_window(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """历史入口：读该 Bot 的失忆窗口行；现行回档后该行已清空/不存在 ⇒ None。"""
        bid = str(bot_id or "").strip()
        if not bid:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM hidden_window WHERE bot_id = ?", (bid,)
            ).fetchone()
        return dict(row) if row else None

    # ── 角色造型（2026-12-21）：按 member_id，Bot / 傀儡Bot / 纯我的角色统一 ──

    def get_character_appearance(self, member_id: str) -> Dict[str, str]:
        """读某角色的造型；从没写过 ⇒ 五字段全空、风格缺省 sfw。返回值恒含五字段 + prompt_style。"""
        mid = str(member_id or "").strip()
        out: Dict[str, str] = {field: "" for field in APPEARANCE_FIELDS}
        out["prompt_style"] = "sfw"
        if not mid:
            return out
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM character_appearance WHERE member_id = ?", (mid,)
            ).fetchone()
        if row is not None:
            for field in APPEARANCE_FIELDS:
                out[field] = str(row[field] or "").strip()
            style = str(row["prompt_style"] or "").strip().lower() if "prompt_style" in row.keys() else ""
            out["prompt_style"] = style if style in {"sfw", "nsfw"} else "sfw"
        return out

    @staticmethod
    def _dynamic_history_with_new(conn: Any, mid: str, five: Any, refs: Any) -> str:
        """把一次新的「随剧情变化」记入历史记录（最多 3 条），返回 history_json。

        就是一份历史记录：新变化追加一条、超出 3 条顶掉最老的；
        不因为当前正在回顾第几条而删除任何记录，也没有「未来分支」可截断。
        """
        row = conn.execute(
            "SELECT gender, age, body, hair, clothing, ref_images, history_json"
            " FROM character_dynamic_appearance WHERE member_id = ?", (mid,)
        ).fetchone()
        hist = parse_dynamic_history(row["history_json"] if row is not None else "")
        snaps = list(hist["snapshots"])
        new_snap = dynamic_snapshot(five, refs)
        # 旧库迁移：history_json 为空但动态行已有造型 ⇒ 把当前行作为第一条记录
        if not snaps and row is not None:
            cur = dynamic_snapshot(row, row["ref_images"])
            if any(cur.get(f) for f in APPEARANCE_FIELDS) or cur["ref_images"]:
                snaps = [cur]
        # 与最新一条完全相同 ⇒ 不重复记（例如重复保存同一次编辑）
        if snaps and snaps[-1] == new_snap:
            return dump_dynamic_history({"snapshots": snaps, "index": len(snaps) - 1})
        snaps = (snaps + [new_snap])[-DYNAMIC_HISTORY_LIMIT:]
        return dump_dynamic_history({"snapshots": snaps, "index": len(snaps) - 1})

    @classmethod
    def _write_dynamic_appearance(cls, conn: Any, mid: str, five: Any, refs: Any, now: str) -> None:
        """统一写「随剧情变化」快照行（五要素 + 参考图 + 历史栈）。"""
        five = dict(five or {})  # 兼容 sqlite3.Row 与 dict
        hist_json = cls._dynamic_history_with_new(conn, mid, five, refs)
        five_vals = [str(five.get(f) or "").strip() for f in APPEARANCE_FIELDS]
        conn.execute(
            "INSERT OR REPLACE INTO character_dynamic_appearance"
            " (member_id, gender, age, body, hair, clothing, updated_at, ref_images, history_json)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (mid, *five_vals, now, dump_ref_images(refs), hist_json),
        )

    def get_dynamic_appearance_history(self, member_id: str) -> Dict[str, Any]:
        """读「随剧情变化」历史栈按钮状态（只暴露给人物造型弹窗，控制台衣橱不用）。"""
        mid = str(member_id or "").strip()
        empty = {"can_prev": False, "can_next": False, "total": 0, "index": 0}
        if not mid:
            return empty
        with self.read() as conn:
            row = conn.execute(
                "SELECT history_json FROM character_dynamic_appearance WHERE member_id = ?", (mid,)
            ).fetchone()
        hist = parse_dynamic_history(row["history_json"] if row is not None else "")
        snaps = hist["snapshots"]
        idx = hist["index"]
        return {"can_prev": idx > 0, "can_next": idx < len(snaps) - 1,
                "total": len(snaps), "index": idx}

    def step_dynamic_appearance_history(self, member_id: str, direction: str) -> Optional[Dict[str, Any]]:
        """点「上一套 / 下一套」：回顾历史记录，把该条五要素 + 参考图立刻写回生效。

        direction='prev' / 'next'；不可移动 ⇒ 返回 None。
        只移动回顾位置，snapshots 一条不新增、一条不删除。
        """
        mid = str(member_id or "").strip()
        step = -1 if str(direction or "").strip().lower() == "prev" else (1 if str(direction or "").strip().lower() == "next" else 0)
        if not mid or not step:
            return None
        with self.write() as conn:
            row = conn.execute(
                "SELECT gender, age, body, hair, clothing, ref_images, history_json"
                " FROM character_dynamic_appearance WHERE member_id = ?", (mid,)
            ).fetchone()
            if row is None:
                return None
            hist = parse_dynamic_history(row["history_json"])
            snaps = hist["snapshots"]
            target = hist["index"] + step
            if not snaps or target < 0 or target >= len(snaps):
                return None
            snap = snaps[target]
            now = _now()
            hist_json = dump_dynamic_history({"snapshots": snaps, "index": target})
            ref_json = dump_ref_images(snap["ref_images"])
            five_vals = [snap[f] for f in APPEARANCE_FIELDS]
            conn.execute(
                "INSERT OR REPLACE INTO character_dynamic_appearance"
                " (member_id, gender, age, body, hair, clothing, updated_at, ref_images, history_json)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (mid, *five_vals, now, ref_json, hist_json),
            )
            conn.execute(
                "INSERT OR IGNORE INTO character_appearance(member_id, source, updated_at)"
                " VALUES(?, 'manual', ?)", (mid, now),
            )
            for field, value in zip(APPEARANCE_FIELDS, five_vals):
                conn.execute(
                    f"UPDATE character_appearance SET {field} = ?, source = 'manual', updated_at = ?"
                    " WHERE member_id = ?", (value, now, mid),
                )
            conn.execute(
                "UPDATE character_appearance SET ref_images = ?, updated_at = ? WHERE member_id = ?",
                (ref_json, now, mid),
            )
            self._gc_ref_media_in_txn(conn)
        return {"can_prev": target > 0, "can_next": target < len(snaps) - 1,
                "total": len(snaps), "index": target, "snapshot": snap}

    def get_character_dynamic_appearance(self, member_id: str) -> Optional[Dict[str, str]]:
        """读某角色聊天室自己那套「随剧情变化」造型快照；没有 / 五项全空 ⇒ None。

        2026-12-29：按 member_id 存，Bot 之间不共享；与 character_appearance（当前生效造型）
        分开，从衣橱套用预设时不覆盖它。
        """
        mid = str(member_id or "").strip()
        if not mid:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT gender, age, body, hair, clothing FROM character_dynamic_appearance"
                " WHERE member_id = ?",
                (mid,),
            ).fetchone()
        if row is None:
            return None
        out = {field: str(row[field] or "").strip() for field in APPEARANCE_FIELDS}
        return out if any(out.values()) else None

    def get_character_ref_images(self, member_id: str) -> List[str]:
        """读某角色当前造型行的参考图指纹列表（空 = 没有）。"""
        mid = str(member_id or "").strip()
        if not mid:
            return []
        with self.read() as conn:
            row = conn.execute(
                "SELECT ref_images FROM character_appearance WHERE member_id = ?", (mid,)
            ).fetchone()
        return parse_ref_images(row["ref_images"] if row is not None else "")

    def get_dynamic_ref_images(self, member_id: str) -> List[str]:
        """读某角色「随剧情变化」快照行的参考图指纹列表（空 = 没有）。"""
        mid = str(member_id or "").strip()
        if not mid:
            return []
        with self.read() as conn:
            row = conn.execute(
                "SELECT ref_images FROM character_dynamic_appearance WHERE member_id = ?", (mid,)
            ).fetchone()
        return parse_ref_images(row["ref_images"] if row is not None else "")

    def set_character_ref_images(
        self, member_id: str, refs: Any, sync_dynamic: bool = True
    ) -> List[str]:
        """整体替换某角色当前造型行的参考图（≤5 张；传空列表 = 清空），只动参考图列。

        ``sync_dynamic=True``（默认）：把参考图同步进该角色的「随剧情变化」快照
        （与 ``set_character_appearance(update_dynamic=True)`` 同口径；从衣橱套用预设时传 False）。
        变更后顺手回收无人引用的旧图。返回规范化后的指纹列表。
        """
        mid = str(member_id or "").strip()
        if not mid:
            raise ValueError("member_id 不能为空")
        ref_json = dump_ref_images(refs)
        with self.write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO character_appearance(member_id, source, updated_at)"
                " VALUES(?, ?, ?)",
                (mid, "manual", _now()),
            )
            conn.execute(
                "UPDATE character_appearance SET ref_images = ?, updated_at = ? WHERE member_id = ?",
                (ref_json, _now(), mid),
            )
            if sync_dynamic:
                # 2027-01-02：参考图与五要素同等待遇 —— 同步进动态快照并记一次历史栈。
                # 五要素优先沿用动态快照自己的（避免只改参考图时把衣橱预设的五要素带进来）。
                dyn = conn.execute(
                    "SELECT gender, age, body, hair, clothing FROM character_dynamic_appearance"
                    " WHERE member_id = ?", (mid,)
                ).fetchone()
                cur = conn.execute(
                    "SELECT gender, age, body, hair, clothing FROM character_appearance"
                    " WHERE member_id = ?", (mid,)
                ).fetchone()
                five = dyn if dyn is not None and any(str(dyn[f] or "").strip() for f in APPEARANCE_FIELDS) else cur
                if five is not None:
                    self._write_dynamic_appearance(conn, mid, five, parse_ref_images(ref_json), _now())
            self._gc_ref_media_in_txn(conn)
        return parse_ref_images(ref_json)

    def set_dynamic_ref_images(self, member_id: str, refs: Any) -> List[str]:
        """整体替换某角色「随剧情变化」快照行的参考图（≤5 张），不碰当前生效造型行。"""
        mid = str(member_id or "").strip()
        if not mid:
            raise ValueError("member_id 不能为空")
        ref_json = dump_ref_images(refs)
        with self.write() as conn:
            dyn = conn.execute(
                "SELECT gender, age, body, hair, clothing FROM character_dynamic_appearance"
                " WHERE member_id = ?", (mid,)
            ).fetchone()
            cur = conn.execute(
                "SELECT gender, age, body, hair, clothing FROM character_appearance"
                " WHERE member_id = ?", (mid,)
            ).fetchone()
            five = dyn if dyn is not None and any(str(dyn[f] or "").strip() for f in APPEARANCE_FIELDS) else cur
            self._write_dynamic_appearance(conn, mid, five, parse_ref_images(ref_json), _now())
            self._gc_ref_media_in_txn(conn)
        return parse_ref_images(ref_json)

    def set_character_appearance(
        self,
        member_id: str,
        fields: Dict[str, Any],
        source: str = "manual",
        update_dynamic: bool = True,
        ref_images: Optional[List[str]] = None,
    ) -> Dict[str, str]:
        """部分写入角色造型：只动 ``fields`` 里出现过的键（区分「没传」与「传空串」）。

        ``prompt_style`` 单独一列（仅接受 sfw / nsfw，缺省 sfw），与五字段一起部分写入。
        ``source`` 仅作来源标记（manual / chat / auto / legacy），供前端与冲突仲裁参考。
        ``update_dynamic``（2026-12-29）：默认把写回后的五项同步进该角色自己的
        「随剧情变化」快照；从衣橱套用预设时传 False，保留原来的动态造型。
        ``ref_images``（2027-01-02）：非 None 时同一事务内整体替换当前行参考图（空列表=清空），
        与五要素合并成**一次**动态快照写入，避免「五要素 + 参考图」两次写产生两条历史。
        """
        mid = str(member_id or "").strip()
        if not mid:
            raise ValueError("member_id 不能为空")
        patch = {
            field: str((fields or {}).get(field) or "").strip()
            for field in APPEARANCE_FIELDS
            if field in (fields or {})
        }
        if "prompt_style" in (fields or {}):
            style = str((fields or {}).get("prompt_style") or "").strip().lower()
            if style in {"sfw", "nsfw"}:
                patch["prompt_style"] = style
        src = str(source or "manual").strip() or "manual"
        ref_json = dump_ref_images(ref_images) if ref_images is not None else None
        with self.write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO character_appearance(member_id, source, updated_at)"
                " VALUES(?, ?, ?)",
                (mid, src, _now()),
            )
            for field, value in patch.items():
                conn.execute(
                    f"UPDATE character_appearance SET {field} = ?, source = ?, updated_at = ? WHERE member_id = ?",
                    (value, src, _now(), mid),
                )
            if ref_json is not None:
                conn.execute(
                    "UPDATE character_appearance SET ref_images = ?, updated_at = ? WHERE member_id = ?",
                    (ref_json, _now(), mid),
                )
            if update_dynamic:
                row = conn.execute(
                    "SELECT gender, age, body, hair, clothing FROM character_appearance"
                    " WHERE member_id = ?",
                    (mid,),
                ).fetchone()
                if row is not None:
                    if ref_json is not None:
                        dyn_refs = parse_ref_images(ref_json)
                    else:
                        # 2026-12-30：动态快照的参考图列不能因为 REPLACE 被顺带清空 ⇒ 先读出来带上。
                        dyn_row = conn.execute(
                            "SELECT ref_images FROM character_dynamic_appearance WHERE member_id = ?",
                            (mid,),
                        ).fetchone()
                        dyn_refs = parse_ref_images(dyn_row["ref_images"]) if dyn_row is not None else []
                    # 2027-01-02：所有动态写入统一走历史栈辅助（每次变化只追加一次新造型，最多 3 套）
                    self._write_dynamic_appearance(conn, mid, row, dyn_refs, _now())
            if ref_json is not None:
                self._gc_ref_media_in_txn(conn)
        return self.get_character_appearance(mid)

    def list_character_appearance(self, member_ids: List[str]) -> Dict[str, Dict[str, str]]:
        """批量读多个角色的造型（多人注入用）。key 恒为 member_id。"""
        ids = list(dict.fromkeys(str(x).strip() for x in (member_ids or []) if str(x).strip()))
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        out: Dict[str, Dict[str, str]] = {
            mid: {field: "" for field in APPEARANCE_FIELDS} for mid in ids
        }
        with self.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM character_appearance WHERE member_id IN ({marks})", ids
            ).fetchall()
        for row in rows:
            mid = str(row["member_id"])
            if mid in out:
                for field in APPEARANCE_FIELDS:
                    out[mid][field] = str(row[field] or "").strip()
        return out

    def list_all_character_appearance(self) -> Dict[str, Dict[str, str]]:
        """读全部角色造型（多人注入用）；只返回至少一个字段有值的行。"""
        out: Dict[str, Dict[str, str]] = {}
        with self.read() as conn:
            rows = conn.execute("SELECT * FROM character_appearance").fetchall()
        for row in rows:
            fields = {field: str(row[field] or "").strip() for field in APPEARANCE_FIELDS}
            if any(fields.values()):
                out[str(row["member_id"])] = fields
        return out

    # ── 衣橱（2026-12-29）：人物造型预设库（全局一份，所有角色共用） ──────

    _WARDROBE_FIELDS = ("name", "gender", "age", "body", "hair", "clothing", "person_name")

    def list_wardrobe_outfits(self) -> List[Dict[str, str]]:
        """列出衣橱里全部造型（按创建顺序：rowid 递增）。

        2026-12-30：每一行多带 ``ref_images``（参考图指纹 JSON 字符串列，空串=没有）。
        """
        with self.read() as conn:
            rows = conn.execute(
                "SELECT outfit_id, name, gender, age, body, hair, clothing,"
                " created_at, updated_at, ref_images, person_name"
                " FROM wardrobe_outfit ORDER BY rowid"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_wardrobe_outfit(self, outfit_id: str) -> Optional[Dict[str, str]]:
        """读一个衣橱造型；不存在返回 None。"""
        oid = str(outfit_id or "").strip()
        if not oid:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT outfit_id, name, gender, age, body, hair, clothing,"
                " created_at, updated_at, ref_images, person_name"
                " FROM wardrobe_outfit WHERE outfit_id = ?",
                (oid,),
            ).fetchone()
        return dict(row) if row else None

    def create_wardrobe_outfit(self, fields: Dict[str, Any]) -> Dict[str, str]:
        """新增一个衣橱造型。名字为空抛 ValueError("empty_name")；重名抛 ValueError("duplicate_name")。

        2026-12-30：可选字段 ``ref_images``（参考图指纹列表，≤5 张，存引用列）。
        """
        name = str((fields or {}).get("name") or "").strip()
        if not name:
            raise ValueError("empty_name")
        values = {
            field: str((fields or {}).get(field) or "").strip()
            for field in ("gender", "age", "body", "hair", "clothing", "person_name")
        }
        ref_json = dump_ref_images((fields or {}).get("ref_images"))
        oid = "wo_" + uuid.uuid4().hex[:12]
        now = _now()
        with self.write() as conn:
            dup = conn.execute(
                "SELECT outfit_id FROM wardrobe_outfit WHERE name = ?", (name,)
            ).fetchone()
            if dup is not None:
                raise ValueError("duplicate_name")
            conn.execute(
                "INSERT INTO wardrobe_outfit"
                " (outfit_id, name, gender, age, body, hair, clothing,"
                " created_at, updated_at, ref_images, person_name)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (oid, name, values["gender"], values["age"], values["body"],
                 values["hair"], values["clothing"], now, now, ref_json,
                 values["person_name"]),
            )
        return self.get_wardrobe_outfit(oid) or {}

    def update_wardrobe_outfit(self, outfit_id: str, fields: Dict[str, Any]) -> Dict[str, str]:
        """改写一个已有衣橱造型（只动传入的键）。

        不存在抛 ValueError("not_found")；改成的名字与别的造型重名抛 ValueError("duplicate_name")。
        2026-12-30：``ref_images`` 传列表（或 JSON 字符串）即整体替换参考图；不传不动。
        """
        oid = str(outfit_id or "").strip()
        if not oid:
            raise ValueError("missing_id")
        patch: Dict[str, str] = {}
        for field in self._WARDROBE_FIELDS:
            if field in (fields or {}):
                patch[field] = str((fields or {}).get(field) or "").strip()
        if "ref_images" in (fields or {}):
            patch["ref_images"] = dump_ref_images((fields or {}).get("ref_images"))
        if "name" in patch and not patch["name"]:
            raise ValueError("empty_name")
        with self.write() as conn:
            exists = conn.execute(
                "SELECT outfit_id FROM wardrobe_outfit WHERE outfit_id = ?", (oid,)
            ).fetchone()
            if exists is None:
                raise ValueError("not_found")
            if "name" in patch:
                dup = conn.execute(
                    "SELECT outfit_id FROM wardrobe_outfit WHERE name = ? AND outfit_id <> ?",
                    (patch["name"], oid),
                ).fetchone()
                if dup is not None:
                    raise ValueError("duplicate_name")
            if patch:
                sets = ", ".join(f"{key} = ?" for key in patch) + ", updated_at = ?"
                conn.execute(
                    f"UPDATE wardrobe_outfit SET {sets} WHERE outfit_id = ?",
                    (*patch.values(), _now(), oid),
                )
            if "ref_images" in patch:
                self._gc_ref_media_in_txn(conn)
        return self.get_wardrobe_outfit(oid) or {}

    def delete_wardrobe_outfit(self, outfit_id: str) -> bool:
        """删除一个衣橱造型；不存在返回 False（不影响任何角色的当前造型）。"""
        oid = str(outfit_id or "").strip()
        if not oid:
            return False
        with self.write() as conn:
            cur = conn.execute("DELETE FROM wardrobe_outfit WHERE outfit_id = ?", (oid,))
            if cur.rowcount:
                # 2026-12-30：造型删了，它引用的参考图若已无人引用则回收（不碰聊天里在用的图）。
                self._gc_ref_media_in_txn(conn)
            return bool(cur.rowcount)

    # ── 人格库（2026-12-29）：七要素人格预设库（全局一份，所有 Bot 共用） ──

    _PERSONALITY_FIELDS = (
        "name", "nickname", "persona", "behavior_style", "reply_style",
        "group_chat_prompt", "private_chat_prompt",
    )

    def list_personality_presets(self) -> List[Dict[str, str]]:
        """列出人格库里全部人格（按创建顺序：rowid 递增）。"""
        with self.read() as conn:
            rows = conn.execute(
                "SELECT preset_id, name, nickname, persona, behavior_style, reply_style,"
                " group_chat_prompt, private_chat_prompt, created_at, updated_at"
                " FROM personality_preset ORDER BY rowid"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_personality_preset(self, preset_id: str) -> Optional[Dict[str, str]]:
        """读一个人格库预设；不存在返回 None。"""
        pid = str(preset_id or "").strip()
        if not pid:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT preset_id, name, nickname, persona, behavior_style, reply_style,"
                " group_chat_prompt, private_chat_prompt, created_at, updated_at"
                " FROM personality_preset WHERE preset_id = ?",
                (pid,),
            ).fetchone()
        return dict(row) if row else None

    def create_personality_preset(self, fields: Dict[str, Any]) -> Dict[str, str]:
        """新增一个人格库预设。名字为空抛 ValueError("empty_name")；重名抛 ValueError("duplicate_name")。"""
        name = str((fields or {}).get("name") or "").strip()
        if not name:
            raise ValueError("empty_name")
        values = {
            field: str((fields or {}).get(field) or "").strip()
            for field in self._PERSONALITY_FIELDS if field != "name"
        }
        pid = "pp_" + uuid.uuid4().hex[:12]
        now = _now()
        with self.write() as conn:
            dup = conn.execute(
                "SELECT preset_id FROM personality_preset WHERE name = ?", (name,)
            ).fetchone()
            if dup is not None:
                raise ValueError("duplicate_name")
            conn.execute(
                "INSERT INTO personality_preset"
                " (preset_id, name, nickname, persona, behavior_style, reply_style,"
                "  group_chat_prompt, private_chat_prompt, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, name, values["nickname"], values["persona"], values["behavior_style"],
                 values["reply_style"], values["group_chat_prompt"],
                 values["private_chat_prompt"], now, now),
            )
        return self.get_personality_preset(pid) or {}

    def update_personality_preset(self, preset_id: str, fields: Dict[str, Any]) -> Dict[str, str]:
        """改写一个已有的人格库预设（只动传入的键）。

        不存在抛 ValueError("not_found")；改成的名字与别的人格重名抛 ValueError("duplicate_name")。
        """
        pid = str(preset_id or "").strip()
        if not pid:
            raise ValueError("missing_id")
        patch: Dict[str, str] = {}
        for field in self._PERSONALITY_FIELDS:
            if field in (fields or {}):
                patch[field] = str((fields or {}).get(field) or "").strip()
        if "name" in patch and not patch["name"]:
            raise ValueError("empty_name")
        with self.write() as conn:
            exists = conn.execute(
                "SELECT preset_id FROM personality_preset WHERE preset_id = ?", (pid,)
            ).fetchone()
            if exists is None:
                raise ValueError("not_found")
            if "name" in patch:
                dup = conn.execute(
                    "SELECT preset_id FROM personality_preset WHERE name = ? AND preset_id <> ?",
                    (patch["name"], pid),
                ).fetchone()
                if dup is not None:
                    raise ValueError("duplicate_name")
            if patch:
                sets = ", ".join(f"{key} = ?" for key in patch) + ", updated_at = ?"
                conn.execute(
                    f"UPDATE personality_preset SET {sets} WHERE preset_id = ?",
                    (*patch.values(), _now(), pid),
                )
        return self.get_personality_preset(pid) or {}

    def delete_personality_preset(self, preset_id: str) -> bool:
        """删除一个人格库预设；不存在返回 False（不影响任何 Bot 的当前人格）。"""
        pid = str(preset_id or "").strip()
        if not pid:
            return False
        with self.write() as conn:
            cur = conn.execute("DELETE FROM personality_preset WHERE preset_id = ?", (pid,))
            return bool(cur.rowcount)

    # ── 人物造型窗口（2026-12-20）：五要素按 Bot 一套（旧表，只读兼容） ────

    def get_bot_appearance(self, bot_id: str) -> Dict[str, str]:
        """读该 Bot 的「人物造型窗口」；从没写过 ⇒ 五个字段全空。

        返回值永远五个键齐全（缺失补空串），调用方不用再判 None。
        """
        bid = str(bot_id or "").strip()
        out: Dict[str, str] = {field: "" for field in APPEARANCE_FIELDS}
        if not bid:
            return out
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM bot_appearance WHERE bot_id = ?", (bid,)
            ).fetchone()
        if row is not None:
            for field in APPEARANCE_FIELDS:
                out[field] = str(row[field] or "").strip()
        return out

    def set_bot_appearance(self, bot_id: str, fields: Dict[str, Any]) -> Dict[str, str]:
        """部分写入造型窗口：只动 ``fields`` 里**出现过的键**。

        ⚠️ 必须区分「没传这个键」和「传了空串」：前者一个字节都不动，后者是
        用户手动删空 ⇒ 该字段交回系统，下次生图重新填。所以这里不做整行覆盖。
        """
        bid = str(bot_id or "").strip()
        if not bid:
            raise ValueError("bot_id 不能为空")
        patch = {
            field: str((fields or {}).get(field) or "").strip()
            for field in APPEARANCE_FIELDS
            if field in (fields or {})
        }
        with self.write() as conn:
            conn.execute(
                "INSERT INTO bot_appearance(bot_id, updated_at) VALUES(?, ?)"
                " ON CONFLICT(bot_id) DO UPDATE SET updated_at=excluded.updated_at",
                (bid, _now()),
            )
            for field, value in patch.items():
                # 列名只来自 APPEARANCE_FIELDS 常量，不吃外部字符串。
                conn.execute(
                    f"UPDATE bot_appearance SET {field} = ?, updated_at = ? WHERE bot_id = ?",
                    (value, _now(), bid),
                )
        return self.get_bot_appearance(bid)

    def list_timeline_clocks(self, bot_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        ids = list(dict.fromkeys(str(x) for x in (bot_ids or []) if str(x)))
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        with self.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM timeline_clock WHERE bot_id IN ({marks})", ids
            ).fetchall()
        return {str(row["bot_id"]): dict(row) for row in rows}

    @classmethod
    def _reset_open_clock_anchors(
        cls, conn: sqlite3.Connection, bot_ids: List[str], real_now: float, story_now: float
    ) -> None:
        """锁状态/剧情时刻被用户主动切换时，重置受影响在途工作的计时起点。"""
        wanted = set(str(x) for x in bot_ids if str(x))
        if not wanted:
            return
        rows = conn.execute(
            "SELECT turn_id, clock_scope_json FROM turn WHERE state = 'open'"
        ).fetchall()
        for row in rows:
            scope = set(ChatroomLedger._clock_scope_ids(row["clock_scope_json"]))
            if not wanted.intersection(scope):
                continue
            active = conn.execute(
                "SELECT 1 FROM delivery WHERE turn_id = ? AND state IN (?, ?) LIMIT 1",
                (str(row["turn_id"]), DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchone()
            if active:
                conn.execute(
                    "UPDATE turn SET clock_anchor_real = ?, clock_anchor_story = ?"
                    " WHERE turn_id = ?",
                    (float(real_now), float(story_now), str(row["turn_id"])),
                )
        # ★ 2026-12-16：私聊投递的 scope 已扩到房间连通组，不能只按
        #    target_bot_id 改锚点；否则时间锁切换后，同组其它 Bot 仍拿旧起点。
        rows = conn.execute(
            "SELECT delivery_id, target_bot_id, sender_member_id, clock_scope_json"
            " FROM delivery WHERE group_id = '' AND room_id LIKE 'private_%'"
            " AND state IN (?, ?)",
            (DELIVERY_PENDING, DELIVERY_DELIVERED),
        ).fetchall()
        affected = [
            str(row["delivery_id"])
            for row in rows
            if wanted.intersection(cls._delivery_clock_scope_ids(conn, row))
        ]
        if affected:
            marks = ",".join("?" for _ in affected)
            conn.execute(
                f"UPDATE delivery SET clock_anchor_real = ?, clock_anchor_story = ?"
                f" WHERE delivery_id IN ({marks})",
                [float(real_now), float(story_now), *affected],
            )

    def set_timeline_clock_group(
        self, bot_ids: List[str], locked: bool, story_ts: float, real_now: Optional[float] = None
    ) -> Dict[str, Any]:
        """一次事务更新一组 Bot 的锁状态与剧情时刻。"""
        ids = list(dict.fromkeys(str(x) for x in (bot_ids or []) if str(x)))
        if not ids:
            return {"ok": False, "error": "没有可更新的 Bot"}
        now = float(real_now if real_now is not None else time.time())
        story = float(story_ts)
        with self.write() as conn:
            # ★ 2026-12-13（需求 §2.4）：回复中禁止改锁 ⇒ 不再有"回复进行中解锁"
            #   场景，解锁不再结算在途回复耗时（删掉 _active_reply_story_progress
            #   调用）。解锁 = 从当前 story_ts 原样恢复自然增长。
            offset = story - now
            for bid in ids:
                conn.execute(
                    "INSERT INTO timeline_clock(bot_id, locked, offset_sec, story_cursor_ts, revision, updated_at)"
                    " VALUES(?,?,?,?,1,?) ON CONFLICT(bot_id) DO UPDATE SET"
                    " locked=excluded.locked, offset_sec=excluded.offset_sec,"
                    " story_cursor_ts=excluded.story_cursor_ts,"
                    " revision=timeline_clock.revision+1, updated_at=excluded.updated_at",
                    (bid, int(bool(locked)), offset, story, _now()),
                )
            # 开锁/解锁都可能发生在回复进行中；重置起点，避免旧计时跨过开关操作。
            self._reset_open_clock_anchors(conn, ids, now, story)
        return {"ok": True, "bot_ids": ids, "locked": bool(locked), "story_ts": story}

    def set_timeline_clock_time(
        self, bot_ids: List[str], story_ts: float, real_now: Optional[float] = None
    ) -> Dict[str, Any]:
        """同步三入口产生的新剧情时刻到锁时钟（不改变锁定状态）。"""
        ids = list(dict.fromkeys(str(x) for x in (bot_ids or []) if str(x)))
        if not ids:
            return {"ok": False, "error": "没有可更新的 Bot"}
        now = float(real_now if real_now is not None else time.time())
        story = float(story_ts)
        offset = story - now
        with self.write() as conn:
            for bid in ids:
                row = conn.execute(
                    "SELECT locked FROM timeline_clock WHERE bot_id = ?", (bid,)
                ).fetchone()
                locked = bool(row["locked"]) if row else False
                conn.execute(
                    "INSERT INTO timeline_clock(bot_id, locked, offset_sec, story_cursor_ts, revision, updated_at)"
                    " VALUES(?,?,?,?,1,?) ON CONFLICT(bot_id) DO UPDATE SET"
                    " offset_sec=excluded.offset_sec, story_cursor_ts=excluded.story_cursor_ts,"
                    " revision=timeline_clock.revision+1, updated_at=excluded.updated_at",
                    (bid, int(locked), offset, story, _now()),
                )
            self._reset_open_clock_anchors(conn, ids, now, story)
        return {"ok": True, "bot_ids": ids, "story_ts": story}

    def _advance_clock_scope(
        self, conn: sqlite3.Connection, bot_ids: List[str], target_story_ts: float
    ) -> bool:
        """把一组锁定钟一起推进到 target；有任一钟缺行/未锁则整组不动。

        ★ F-59：返回值表示「是否真的改了共享钟」。私聊结算调用它，这样
        对方 Bot 和我方傀儡 Bot 一次事务同时前进，不会只推进其中一只。
        """
        ids = list(dict.fromkeys(str(x) for x in (bot_ids or []) if str(x)))
        if not ids:
            return False
        marks = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT bot_id, locked, story_cursor_ts FROM timeline_clock WHERE bot_id IN ({marks})",
            ids,
        ).fetchall()
        if len(rows) != len(ids) or any(not bool(row["locked"]) for row in rows):
            return False
        current = [float(row["story_cursor_ts"] or 0.0) for row in rows]
        target = max(float(target_story_ts), *current)
        if all(abs(c - target) < 1e-6 for c in current):
            return False
        conn.execute(
            f"UPDATE timeline_clock SET story_cursor_ts = ?, offset_sec = ?,"
            f" revision = revision + 1, updated_at = ? WHERE bot_id IN ({marks}) AND locked = 1",
            [target, target - time.time(), _now(), *ids],
        )
        return True

    def record_private_clock_reply(
        self, delivery_id: str, reply_at: str, message_id: str = ""
    ) -> bool:
        """结算私聊回复；锁定或在途中切换时，给回复气泡写入精确剧情偏移。

        ★ 2026-12-16：推进范围来自投递时快照的 ``clock_scope_json``——
        对方 Bot、我方傀儡 Bot、以及傀儡所在房间与连通房间的所有 Bot 在同一次
        写事务里一起前进；老投递没有 scope 时回退到 target + 傀儡 sender。
        这样同一条回复事件只推进一次，不会按 Bot 数累加耗时。
        """
        did = str(delivery_id or "")
        reply_ts = self._clock_timestamp(reply_at)
        if not did or reply_ts <= 0:
            return False
        with self.write() as conn:
            row = conn.execute(
                "SELECT target_bot_id, sender_member_id, room_id, group_id,"
                " clock_anchor_real, clock_anchor_story, clock_scope_json"
                " FROM delivery WHERE delivery_id = ?", (did,)
            ).fetchone()
            if not row or str(row["group_id"] or "") or not str(row["room_id"] or "").startswith("private_"):
                return False
            anchor_real = float(row["clock_anchor_real"] or 0.0)
            anchor_story = float(row["clock_anchor_story"] or 0.0)
            if anchor_real <= 0 or anchor_story <= 0:
                return False
            target = anchor_story + max(0.0, reply_ts - anchor_real)
            if message_id:
                conn.execute(
                    "UPDATE message SET story_offset_sec = ? WHERE message_id = ?",
                    (target - reply_ts, str(message_id)),
                )
            # ★ 2026-12-16：优先按投递时快照的扩展范围一次推进整组；
            #    老投递没有 scope 时回退到 target + 傀儡 sender（F-59 口径）。
            scope = self._delivery_clock_scope_ids(conn, row)
            return self._advance_clock_scope(conn, scope, target)

    # ── 房间 ────────────────────────────────────────────────────────────

    def list_rooms(self) -> List[Dict[str, Any]]:
        _key = ("list_rooms",)
        _hit = self._read_cache_get(_key)
        if _hit is not None:
            return [dict(r) for r in _hit]
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM room ORDER BY created_at, room_id"
            ).fetchall()
        out = [dict(row) for row in rows]
        self._read_cache_put(_key, out)
        return [dict(r) for r in out]

    def list_private_rooms(self) -> List[Dict[str, Any]]:
        """私聊线程列表（room_id 形如 ``private_<peer>_<speaker>``）。

        ⚠️ 私聊不建 ``room`` 表行（那是群聊舞台），只靠 segment/message 的 room_id
        前缀区分 ⇒ 这里从 segment 表按前缀聚合，带**最后活动时刻**（用于排序，D11.3）。
        ⚠️ **线程的 (对方, 发言人) 从投递行反查**，不靠解析 room_id ——
        ``peer_member_id``（如 ``bot_ddf73be…``）本身带下划线，字符串切不可靠。
        """
        with self.read() as conn:
            rows = conn.execute(
                "SELECT room_id, MAX(created_at) AS last_at, COUNT(*) AS seg_count"
                " FROM segment WHERE room_id LIKE 'private\\_%' ESCAPE '\\'"
                " GROUP BY room_id"
            ).fetchall()
            if not rows:
                return []
            # 2026-12-24 P2-2：投递反查与末条消息各用一条窗口函数查询批量取回，
            # 不再每个线程各查一次（删除 N+1）。
            #   投递口径仍是「发起方那条」：先排除自投单，回投单排最后，再按时间/序号取最早。
            d_delivery = {
                str(r["room_id"]): (str(r["target_bot_id"]), str(r["sender_member_id"]))
                for r in conn.execute(
                    "SELECT room_id, target_bot_id, sender_member_id FROM ("
                    "  SELECT d.room_id AS room_id, d.target_bot_id AS target_bot_id,"
                    "         d.sender_member_id AS sender_member_id,"
                    "         ROW_NUMBER() OVER ("
                    "           PARTITION BY d.room_id ORDER BY"
                    "             (CASE WHEN d.delivery_id LIKE '%\\_back' ESCAPE '\\' THEN 1 ELSE 0 END) ASC,"
                    "             d.created_at ASC, d.seq ASC"
                    "         ) AS _rn"
                    "  FROM delivery d"
                    "  LEFT JOIN member m ON m.member_id = d.sender_member_id"
                    "  WHERE d.room_id LIKE 'private\\_%' ESCAPE '\\'"
                    "    AND (COALESCE(m.bot_id, '') = '' OR d.target_bot_id != m.bot_id)"
                    ") WHERE _rn = 1"
                ).fetchall()
            }
            d_last = {
                str(r["room_id"]): r
                for r in conn.execute(
                    "SELECT room_id, message_id, speaker_member_id, speaker_name,"
                    "       kind, content, created_at FROM ("
                    "  SELECT m.room_id AS room_id, m.message_id AS message_id,"
                    "         m.speaker_member_id AS speaker_member_id,"
                    "         m.speaker_name AS speaker_name, m.kind AS kind,"
                    "         m.content AS content, m.created_at AS created_at,"
                    "         ROW_NUMBER() OVER (PARTITION BY m.room_id ORDER BY m.rowid DESC) AS _rn"
                    "  FROM message m"
                    "  WHERE m.room_id LIKE 'private\\_%' ESCAPE '\\'"
                    "    AND m.voided = 0"
                    "    AND NOT EXISTS (SELECT 1 FROM merged_message mm WHERE mm.message_id = m.message_id)"
                    ") WHERE _rn = 1"
                ).fetchall()
            }
            out: List[Dict[str, Any]] = []
            for row in rows:
                room_id = str(row["room_id"])
                dpair = d_delivery.get(room_id)
                peer_bot = dpair[0] if dpair else ""
                my_member = dpair[1] if dpair else ""
                # 2026-12-24：线程列表改为纯元数据（不再带 segments）⇒ 顺手带一条
                # 末条消息预览，供未读判断与列表排序（正文截 200 字，不含任何媒体数据）。
                mrow = d_last.get(room_id)
                last_message: Dict[str, Any] = {}
                if mrow:
                    last_message = {
                        "message_id": str(mrow["message_id"] or ""),
                        "speaker_member_id": str(mrow["speaker_member_id"] or ""),
                        "speaker_name": str(mrow["speaker_name"] or ""),
                        "kind": str(mrow["kind"] or ""),
                        "content": str(mrow["content"] or "")[:200],
                        "time": _page_clock(mrow["created_at"]),
                    }
                out.append(
                    {
                        "thread_id": room_id,
                        "last_at": str(row["last_at"] or ""),
                        "seg_count": int(row["seg_count"] or 0),
                        "peer_bot_id": peer_bot,
                        "my_member_id": my_member,
                        "last_message": last_message,
                    }
                )
        return out

    def search_messages(self, room_id: str, keyword: str, limit: int = 50) -> Dict[str, Any]:
        """在当前会话（房间/私聊线程）内按关键词搜索历史消息（2026-12-24，P1-5）。

        只查文本 ``message.content``（不碰媒体列），排除已作废段/消息与双胞胎分身；
        按幕号倒序返回摘要，供前端点结果跳幕。不建索引（当前体量 LIKE 足够），
        不涉及任何数据结构迁移。
        """
        room = str(room_id or "").strip()
        kw = str(keyword or "").strip()
        try:
            lim = max(1, min(100, int(limit or 50)))
        except (TypeError, ValueError):
            lim = 50
        if not room or not kw:
            return {"results": [], "more": False}
        esc = kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = "%" + esc + "%"
        with self.read() as conn:
            rows = conn.execute(
                "SELECT m.message_id, m.segment_id, m.speaker_member_id, m.speaker_name,"
                " m.kind, m.content, m.created_at, s.seq"
                " FROM message m JOIN segment s ON s.segment_id = m.segment_id"
                " WHERE m.room_id = ? AND m.content LIKE ? ESCAPE '\\'"
                "   AND COALESCE(m.voided, 0) = 0 AND COALESCE(s.voided, 0) = 0"
                "   AND NOT EXISTS (SELECT 1 FROM merged_message mm WHERE mm.message_id = m.message_id)"
                " ORDER BY s.seq DESC, m.rowid DESC LIMIT ?",
                (room, pattern, lim + 1),
            ).fetchall()
        more = len(rows) > lim
        results: List[Dict[str, Any]] = []
        for row in rows[:lim]:
            results.append(
                {
                    "message_id": str(row["message_id"] or ""),
                    "room_id": room,
                    "segment_id": str(row["segment_id"] or ""),
                    "seq": int(row["seq"] or 0),
                    "speaker_member_id": str(row["speaker_member_id"] or ""),
                    "speaker_name": str(row["speaker_name"] or ""),
                    "kind": str(row["kind"] or ""),
                    "snippet": _search_snippet(row["content"], kw),
                    "time": _page_clock(row["created_at"]),
                }
            )
        return {"results": results, "more": more}

    def delete_private_threads_for_member(self, member_id: str) -> Dict[str, int]:
        """物理删除某个「我的角色」名下的**全部私聊线程**（2026-11-28 补缺口）。

        ⚠️ 为什么需要：私聊不建 room 行，删房间走不到私聊；以前删角色只清名单 +
        宿主记忆库，聊天室自己的私聊对话一直堆在账本里（实测 110 条 / 8 线程）。
        ⚠️ 线程归属判定**双保险**（跟 list_private_rooms 同源）：
          ① 主：delivery.sender_member_id = member_id 的 room_id；
          ② 兜底：segment 的 room_id 以 ``_<member_id>`` 结尾（防没有投递行的孤儿线程）。
          两者取并集 ⇒ 不漏删，也不会误删别的角色（结尾带下划线前缀，精确匹配）。
        ⚠️ 只删私聊（room_id LIKE 'private_%'），群聊房间数据一律不动。
        ⚠️ voice_blob 是被 message.voice_id 引用的音频 ⇒ _delete message 前先收集 id，
        随消息一起删（不留孤儿音频）。
        """
        mid = str(member_id or "")
        if not mid:
            return {}
        with self.write() as conn:
            # ① + ② 归属并集（只限 private_）
            from_delivery = {
                str(r[0]) for r in conn.execute(
                    "SELECT DISTINCT room_id FROM delivery"
                    " WHERE room_id LIKE 'private_%' AND sender_member_id = ?",
                    (mid,),
                ).fetchall()
            }
            from_segment = {
                str(r[0]) for r in conn.execute(
                    "SELECT DISTINCT room_id FROM segment"
                    " WHERE room_id LIKE 'private_%' AND room_id LIKE ?",
                    (f"%_{mid}",),
                ).fetchall()
            }
            rooms = from_delivery | from_segment
            counts: Dict[str, int] = {"threads": len(rooms), "messages": 0,
                                      "segments": 0, "deliveries": 0, "voices": 0}
            if not rooms:
                return counts
            # 收集要一起清的语音（删 message 前）
            voice_ids: set[str] = set()
            for rid in rooms:
                for r in conn.execute(
                    "SELECT voice_id FROM message WHERE room_id = ? AND voice_id != ''",
                    (rid,),
                ).fetchall():
                    voice_ids.add(str(r[0]))
            for rid in rooms:
                counts["messages"] += int(conn.execute(
                    "DELETE FROM message WHERE room_id = ?", (rid,)).rowcount or 0)
                counts["segments"] += int(conn.execute(
                    "DELETE FROM segment WHERE room_id = ?", (rid,)).rowcount or 0)
                counts["deliveries"] += int(conn.execute(
                    "DELETE FROM delivery WHERE room_id = ?", (rid,)).rowcount or 0)
                conn.execute("DELETE FROM turn_reply WHERE room_id = ?", (rid,))
                conn.execute("DELETE FROM read_state WHERE room_id = ?", (rid,))
                conn.execute("DELETE FROM scene_media_snapshot WHERE scope_id = ?", (rid,))
            for vid in voice_ids:
                counts["voices"] += int(conn.execute(
                    "DELETE FROM voice_blob WHERE voice_id = ?", (vid,)).rowcount or 0)
        # 事务提交后再回收无引用的外置媒体文件/元数据（防孤儿）。
        self._gc_media_store()
        return counts

    def get_room(self, room_id: str) -> Optional[Dict[str, Any]]:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM room WHERE room_id = ?", (room_id,)
            ).fetchone()
        return dict(row) if row else None

    def create_room(
        self,
        room_id: str,
        name: str,
        mode: str = "stage",
        group_id: str = "",
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        with self.write() as conn:
            now = _now()
            conn.execute(
                "INSERT INTO room(room_id, name, mode, group_id, created_at, config_json)"
                " VALUES (?,?,?,?,?,?)",
                (room_id, name, mode, group_id, now, json.dumps(config or {}, ensure_ascii=False)),
            )
            # 新房间初始化已读游标（0 起）：之后收到的新消息才计未读。
            conn.execute(
                "INSERT OR IGNORE INTO read_state(room_id, scope_kind, last_read_rowid,"
                " last_read_message_id, last_read_seq, read_at, updated_at)"
                " VALUES (?,?,0,'',0,?,?)",
                (room_id, "room", now, now),
            )
        room = self.get_room(room_id)
        assert room is not None
        return room

    def rename_room(self, room_id: str, name: str) -> Dict[str, Any]:
        with self.write() as conn:
            cur = conn.execute("UPDATE room SET name = ? WHERE room_id = ?", (name, room_id))
            if cur.rowcount == 0:
                raise LedgerError(f"房间不存在：{room_id}")
        room = self.get_room(room_id)
        assert room is not None
        return room

    def delete_room(self, room_id: str) -> None:
        """删房间：连同群员关联、段、消息、投递任务一起清。

        ⚠️ 与「回到此处」的**软作废**不同：这里是真的删房间（06 文档 3.1 的「✕」）。
        """
        with self.write() as conn:
            voice_ids = [
                str(row[0]) for row in conn.execute(
                    "SELECT DISTINCT voice_id FROM message"
                    " WHERE room_id = ? AND voice_id != ''",
                    (room_id,),
                ).fetchall()
            ]
            conn.execute("DELETE FROM room_member WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM message WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM segment WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM delivery WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM turn_reply WHERE room_id = ?", (room_id,))
            conn.execute("DELETE FROM read_state WHERE room_id = ?", (room_id,))
            for vid in voice_ids:
                conn.execute(
                    "DELETE FROM voice_blob WHERE voice_id = ?"
                    " AND voice_id NOT IN"
                    " (SELECT voice_id FROM message WHERE voice_id != '')",
                    (vid,),
                )
            conn.execute("DELETE FROM room WHERE room_id = ?", (room_id,))
        self._gc_media_store()

    # ── 群员（全局登记表）────────────────────────────────────────────────

    def upsert_member(self, member: Dict[str, Any]) -> Dict[str, Any]:
        """写入/更新一个群员（按 member_id）。"""
        fields = (
            "member_id", "kind", "display_name", "avatar", "persona_label",
            "sort_order", "bot_id", "platform", "account", "status",
            "last_active_at", "created_at",
        )
        values = [
            str(member.get("member_id") or ""),
            str(member.get("kind") or "user_role"),
            str(member.get("display_name") or ""),
            str(member.get("avatar") or ""),
            str(member.get("persona_label") or ""),
            int(member.get("sort_order") or 0),
            str(member.get("bot_id") or ""),
            str(member.get("platform") or ""),
            str(member.get("account") or ""),
            str(member.get("status") or ""),
            float(member.get("last_active_at") or 0),
            str(member.get("created_at") or _now()),
        ]
        placeholders = ",".join("?" for _ in fields)
        updates = ",".join(f"{f}=excluded.{f}" for f in fields if f != "member_id")
        with self.write() as conn:
            conn.execute(
                f"INSERT INTO member({','.join(fields)}) VALUES ({placeholders})"
                f" ON CONFLICT(member_id) DO UPDATE SET {updates}",
                values,
            )
        return self.get_member(str(member.get("member_id") or ""))

    def get_member(self, member_id: str) -> Optional[Dict[str, Any]]:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM member WHERE member_id = ?", (member_id,)
            ).fetchone()
        return dict(row) if row else None

    def delete_member(self, member_id: str) -> None:
        """删群员：从登记表、上游名单、房间关联里一并摘掉。"""
        with self.write() as conn:
            conn.execute("DELETE FROM member_list WHERE member_id = ?", (member_id,))
            conn.execute("DELETE FROM room_member WHERE member_id = ?", (member_id,))
            conn.execute("DELETE FROM member WHERE member_id = ?", (member_id,))
            conn.execute("DELETE FROM character_appearance WHERE member_id = ?", (member_id,))
            conn.execute("DELETE FROM character_dynamic_appearance WHERE member_id = ?", (member_id,))

    def list_members(self, kind: str = "") -> List[Dict[str, Any]]:
        _key = ("list_members", str(kind or ""))
        _hit = self._read_cache_get(_key)
        if _hit is not None:
            return [dict(r) for r in _hit]
        with self.read() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT * FROM member WHERE kind = ? ORDER BY sort_order, member_id",
                    (kind,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM member ORDER BY sort_order, member_id"
                ).fetchall()
        out = [dict(row) for row in rows]
        self._read_cache_put(_key, out)
        return [dict(r) for r in out]

    def touch_member_activity(self, member_id: str, when: Optional[float] = None) -> None:
        """记「最近一次来往」的时刻（私聊排序用）。"""
        ts = float(when if when is not None else time.time())
        with self.write() as conn:
            conn.execute(
                "UPDATE member SET last_active_at = ? WHERE member_id = ?", (ts, member_id)
            )

    # ── 杂项键值（meta）─────────────────────────────────────────────────
    # ⚠️ **为什么不用 member.last_active_at 记「最近使用的角色」**：
    #    persist_state 每次都拿**内存里的成员 dict** 整体覆写 member 表，
    #    内存 dict 不带 last_active_at ⇒ touch 完一次就被下一次存档抹回 0
    #    ⇒ 单独一张 meta 表最稳（save_state 的 DELETE 碰不到它）。

    def set_meta(self, key: str, value: str) -> None:
        with self.write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)",
                (str(key), str(value or "")),
            )

    def get_meta(self, key: str) -> str:
        with self.read() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (str(key),)).fetchone()
        return str(row["value"]) if row else ""

    # ★ 2026-12-28「停止本轮」宿主闸门（方案：发送前拦截，不写库、不写记忆）
    #   闸门键 = ``stop_gate:{session_id}``，值 = JSON
    #   ``{"wall": 停止时刻epoch, "wall_str": 本地时间串, "room_id": 房间id, "ttl": 秒}``。
    #   两份插件副本共享同一个 chatroom.db ⇒ 写进账本，另一只 Bot 进程也能读到。
    def list_meta_prefix(self, prefix: str) -> Dict[str, str]:
        """列出指定前缀的 meta 键值（读失败返回空 dict）。"""
        pre = str(prefix or "")
        try:
            with self.read() as conn:
                rows = conn.execute(
                    "SELECT key, value FROM meta WHERE key LIKE ?", (pre + "%",)
                ).fetchall()
        except Exception:  # noqa: BLE001
            return {}
        return {
            str(r["key"]): str(r["value"])
            for r in rows
            if str(r["value"] or "")
        }

    def max_delivery_seq(self, room_id: str) -> int:
        """该房间当前最大投递序号（★ N-04：停止闸门记录水位用；没有投递返回 0）。"""
        if not room_id:
            return 0
        try:
            with self.read() as conn:
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) AS mx FROM delivery WHERE room_id = ?",
                    (str(room_id),),
                ).fetchone()
            return int(row["mx"] or 0) if row is not None else 0
        except Exception:  # noqa: BLE001
            return 0

    def has_delivery_after(
        self, room_id: str, wall_stamp: str, after_seq: Optional[int] = None,
    ) -> bool:
        """该房间在 ``wall_stamp`` 之后是否新建过投递（停止闸门据此判定「新一轮已开始」）。

        ★ N-04（2026-12-31）：优先按**投递序号水位** ``seq > after_seq`` 判（同秒新投递
        也能作废闸门）；没传 ``after_seq`` 的旧闸门退回秒级 ``created_at > wall_stamp``。
        ⚠️ 查不到/读失败一律返回 True（宁可不拦，不可误拦下一轮正常回复）。
        """
        if not room_id:
            return True
        if after_seq is not None:
            try:
                _seq = int(after_seq)
            except (TypeError, ValueError):
                _seq = None
            if _seq is not None and _seq >= 0:
                try:
                    with self.read() as conn:
                        row = conn.execute(
                            "SELECT 1 FROM delivery WHERE room_id = ? AND seq > ? LIMIT 1",
                            (str(room_id), _seq),
                        ).fetchone()
                except Exception:  # noqa: BLE001
                    return True
                return bool(row)
        if not wall_stamp:
            return True
        try:
            with self.read() as conn:
                row = conn.execute(
                    "SELECT 1 FROM delivery WHERE room_id = ? AND created_at > ? LIMIT 1",
                    (str(room_id), str(wall_stamp)),
                ).fetchone()
        except Exception:  # noqa: BLE001
            return True
        return bool(row)

    def backup_database(
        self, dest_dir: Any, include_media: bool = True
    ) -> str:
        """在线备份账本（SQLite backup API）并可选拷贝 media 目录（P2-2 备份策略）。"""
        import shutil
        from pathlib import Path

        dest_root = Path(str(dest_dir))
        dest_root.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out_dir = dest_root / ("chatroom_backup_" + stamp)
        suffix = 2
        while out_dir.exists():
            out_dir = dest_root / ("chatroom_backup_%s_%d" % (stamp, suffix))
            suffix += 1
        out_dir.mkdir(parents=True, exist_ok=False)
        db_dest = out_dir / "chatroom.db"
        dst = sqlite3.connect(str(db_dest))
        try:
            self._require_conn().backup(dst)
        finally:
            dst.close()
        if include_media and getattr(self, "_media_root", None):
            media_root = Path(str(self._media_root))
            if media_root.is_dir():
                shutil.copytree(media_root, out_dir / "media")
        return str(out_dir)

    # ── 已忽略故障指纹（点「忽略」后永久不再提示，2026-12-20）────────────
    # 稳定指纹 report_id 存在 meta 里；故障复发只推 last_seen、指纹不变 ⇒
    # 按指纹过滤能真正「再也不冒」，不像旧的时间戳截止会被复发绕过。
    DISMISSED_ERRORS_KEY = "dismissed_error_report_ids"

    def list_dismissed_errors(self) -> set:
        """返回已忽略的故障指纹集合（坏数据当空集，绝不误伤）。"""
        raw = self.get_meta(self.DISMISSED_ERRORS_KEY)
        if not raw:
            return set()
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return set()
        if not isinstance(data, list):
            return set()
        return {str(x) for x in data if str(x)}

    def dismiss_errors(self, report_ids: list) -> int:
        """把若干故障指纹标记为永久忽略；返回本次新增条数。"""
        known = self.list_dismissed_errors()
        added = 0
        for rid in report_ids or []:
            rid = str(rid or "").strip()
            if rid and rid not in known:
                known.add(rid)
                added += 1
        self.set_meta(self.DISMISSED_ERRORS_KEY, json.dumps(sorted(known), ensure_ascii=False))
        return added

    def get_collect_floor(self, room_id: str) -> str:
        """该房间的回读收集下限（本地时刻字符串；空串=无下限）。

        ★ 2026-12-15：重置插件数据删掉私聊线程后，对方 Bot 宿主流里仍留着
          旧历史；它的回读器下次扫到会把旧回复当新消息重新灌回账本
          （变成下一幕全是对面旧记录）。cleanup 在删线程时写这条下限 ⇒
          回读器只收下限之后的消息。
        """
        rid = str(room_id or "").strip()
        if not rid:
            return ""
        return self.get_meta(f"collect_floor::{rid}")

    def list_rooms_with_members(self) -> List[Dict[str, Any]]:
        """**实时**房间快照：房间 + 它的 Bot 成员（跨进程真相源）。

        ⚠️ **为什么不能用服务层的内存态 ``self._rooms``**：那是**本进程缓存**。
        别的进程删了房间时，本进程内存里还留着 ⇒ ① 算相交集会多算；
        ② 相通组会把已删会话当成员留着（``member_ids`` 只收宿主已存在的
        session_id，留着就是坏成员）。账本是共享的，这里读到的就是当下真相。

        返回：``[{"room_id", "name", "bots": [{"member_id", "display_name", "bot_id"}]}]``
        —— ``bots`` 只含 ``kind == 'bot'`` 的成员；「我的角色」不算连通依据。
        """
        with self.read() as conn:
            rooms = [
                dict(r) for r in conn.execute(
                    "SELECT room_id, name FROM room ORDER BY created_at, room_id"
                ).fetchall()
            ]
            rows = conn.execute(
                "SELECT rm.room_id AS room_id, rm.member_id AS member_id, "
                "       m.kind AS kind, m.display_name AS display_name, m.bot_id AS bot_id "
                "  FROM room_member rm "
                "  LEFT JOIN member m ON m.member_id = rm.member_id "
                " ORDER BY rm.room_id, rm.sort_order"
            ).fetchall()
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            if str(row["kind"] or "") != "bot":
                continue
            grouped.setdefault(str(row["room_id"]), []).append({
                "member_id": str(row["member_id"] or ""),
                "display_name": str(row["display_name"] or ""),
                "bot_id": str(row["bot_id"] or ""),
            })
        return [
            {
                "room_id": str(room["room_id"] or ""),
                "name": str(room["name"] or ""),
                "bots": grouped.get(str(room["room_id"] or ""), []),
            }
            for room in rooms
        ]

    # ── 禁言（房间 × Bot）───────────────────────────────────────────────

    def set_room_mute(
        self, room_id: str, member_id: str, muted: bool = True,
    ) -> Dict[str, Any]:
        """给某个房间里的某个 Bot 设/解除禁言。

        ⚠️ **只记状态，不做别的**：禁言的语义是「不给她生成台词单」，
        由 service 层在排候选时剔除她 ⇒ 她自动走现成的静默者只读通道。
        """
        room_id = str(room_id or "").strip()
        member_id = str(member_id or "").strip()
        if not room_id or not member_id:
            return {"ok": False, "error": "缺少房间或成员"}
        with self.write() as conn:
            if muted:
                conn.execute(
                    "INSERT OR REPLACE INTO room_mute(room_id, member_id, muted_at)"
                    " VALUES (?,?,?)",
                    (room_id, member_id, _now()),
                )
            else:
                conn.execute(
                    "DELETE FROM room_mute WHERE room_id = ? AND member_id = ?",
                    (room_id, member_id),
                )
        return {"ok": True, "room_id": room_id, "member_id": member_id, "muted": bool(muted)}

    def list_room_mutes(self) -> List[Dict[str, Any]]:
        """所有禁言记录：``[{"room_id", "member_id", "muted_at"}]``（只读）。"""
        with self.read() as conn:
            rows = conn.execute(
                "SELECT room_id, member_id, muted_at FROM room_mute ORDER BY room_id, member_id"
            ).fetchall()
        return [
            {
                "room_id": str(r["room_id"] or ""),
                "member_id": str(r["member_id"] or ""),
                "muted_at": str(r["muted_at"] or ""),
            }
            for r in rows
        ]

    # ── 媒体开关（聊天流 × Bot）──────────────────────────────────────

    def set_stream_pref(
        self, scope_id: str, bot_id: str,
        image_on: Any = 0, voice_on: Any = 0,
    ) -> Dict[str, Any]:
        """设置「这条聊天流里、这个 Bot」的生图 / 生语音开关（三挡 0/1/2）。

        0=默认(白，按概率抽样) / 1=开启(黄，必生成) / 2=关闭(红，永不生成)。

        ⚠️ **只记状态，不做别的**：执行交给下游插件
        （语音 → TTS 插件；生图 → 绘卷插件）⇒ 聊天室插件只当「上级」。
        ⚠️ 兼容旧布尔调用：True→1、False→0。
        """
        from . import media_probability as mp
        scope_id = str(scope_id or "").strip()
        bot_id = str(bot_id or "").strip()
        if not scope_id or not bot_id:
            return {"ok": False, "error": "缺少聊天流或 Bot"}
        img_state = mp.normalize_state(image_on)
        voice_state = mp.normalize_state(voice_on)
        with self.write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO stream_pref"
                "(scope_id, bot_id, image_on, voice_on, updated_at)"
                " VALUES (?,?,?,?,?)",
                (scope_id, bot_id, img_state, voice_state, _now()),
            )
        return {
            "ok": True, "scope_id": scope_id, "bot_id": bot_id,
            "image_on": img_state, "voice_on": voice_state,
        }

    def get_stream_pref(self, scope_id: str, bot_id: str) -> Dict[str, Any]:
        """读一条开关（只读，返回三挡整数 0/1/2）。"""
        from . import media_probability as mp
        scope_id = str(scope_id or "").strip()
        bot_id = str(bot_id or "").strip()
        if not scope_id or not bot_id:
            return {"image_on": mp.STATE_DEFAULT, "voice_on": mp.STATE_DEFAULT}
        with self.read() as conn:
            row = conn.execute(
                "SELECT image_on, voice_on FROM stream_pref"
                " WHERE scope_id = ? AND bot_id = ?",
                (scope_id, bot_id),
            ).fetchone()
        if row is None:
            return {"image_on": mp.STATE_DEFAULT, "voice_on": mp.STATE_DEFAULT}
        return {
            "image_on": mp.normalize_state(row["image_on"]),
            "voice_on": mp.normalize_state(row["voice_on"]),
        }

    def latest_scene_media_snapshots(
        self, latest_segments: Optional[Dict[str, Dict[str, Any]]] = None
    ) -> Dict[str, Dict[str, Dict[str, int]]]:
        """读取每个聊天流**当前最新一幕**冻结的媒体开关快照（只读）。

        返回 ``{scope_id: {bot_id: {"image_on": int, "voice_on": int}}}``；
        该幕没有快照记录（老数据 / 该 Bot 当时没有开关行）时对应键缺席。
        """
        latest = latest_segments
        if latest is None:
            latest = self.latest_segments()
        out: Dict[str, Dict[str, Dict[str, int]]] = {}
        if not isinstance(latest, dict) or not latest:
            return out
        with self.read() as conn:
            for scope_id, info in latest.items():
                scope = str(scope_id or "")
                scene_id = str((info or {}).get("segment_id") or "")
                if not scope or not scene_id:
                    continue
                rows = conn.execute(
                    "SELECT bot_id, image_on, voice_on FROM scene_media_snapshot"
                    " WHERE scope_id = ? AND scene_id = ?",
                    (scope, scene_id),
                ).fetchall()
                if not rows:
                    # 2026-12-25 D-05：最新幕（如未走 append_segment 的兜底段 loose）没有快照行时，
                    # 向前回溯该流最近一个有快照的正常幕，不再直接跳过整条流导致退回活开关。
                    fb = conn.execute(
                        "SELECT segment_id FROM segment"
                        " WHERE room_id = ? AND voided = 0"
                        " AND segment_id IN (SELECT scene_id FROM scene_media_snapshot WHERE scope_id = ?)"
                        " ORDER BY seq DESC LIMIT 1",
                        (scope, scope),
                    ).fetchone()
                    if not fb:
                        continue
                    rows = conn.execute(
                        "SELECT bot_id, image_on, voice_on FROM scene_media_snapshot"
                        " WHERE scope_id = ? AND scene_id = ?",
                        (scope, str(fb[0])),
                    ).fetchall()
                if not rows:
                    continue
                out[scope] = {
                    str(row["bot_id"] or ""): {
                        "image_on": int(row["image_on"] or 0),
                        "voice_on": int(row["voice_on"] or 0),
                    }
                    for row in rows if str(row["bot_id"] or "")
                }
        return out

    def list_stream_prefs(self) -> List[Dict[str, Any]]:
        """所有开关记录（只读，页面渲染 + 运行时缓存用）。"""
        with self.read() as conn:
            rows = conn.execute(
                "SELECT scope_id, bot_id, image_on, voice_on, updated_at"
                " FROM stream_pref ORDER BY scope_id, bot_id"
            ).fetchall()
        from . import media_probability as mp
        return [
            {
                "scope_id": str(r["scope_id"] or ""),
                "bot_id": str(r["bot_id"] or ""),
                "image_on": mp.normalize_state(r["image_on"]),
                "voice_on": mp.normalize_state(r["voice_on"]),
                "updated_at": str(r["updated_at"] or ""),
            }
            for r in rows
        ]

    def clear_stream_prefs_for_bot(self, bot_id: str) -> int:
        """清掉某只 Bot 的全部媒体开关记录（返回删除行数）。

        ★ 2026-12-15 需求文档 3.3：开关持续生效，只有「用户手动关闭」或
          「这只 Bot 切换正常 / 傀儡身份」两种自动关闭情形。身份一变，方向就变了
          （正常 Bot 开关 = 对方回复配图；傀儡 Bot 开关 = 替我想我方配图），
          原身份下的开关值作废 ⇒ 转换 / 还原时把这只 Bot 的旧记录整批删掉。
        """
        bid = str(bot_id or "").strip()
        if not bid:
            return 0
        with self.write() as conn:
            cur = conn.execute("DELETE FROM stream_pref WHERE bot_id = ?", (bid,))
            return int(cur.rowcount or 0)

    def list_muted_member_ids(self, room_id: str) -> List[str]:
        """某个房间里被禁言的 member_id 列表（只读）。"""
        room_id = str(room_id or "").strip()
        if not room_id:
            return []
        with self.read() as conn:
            rows = conn.execute(
                "SELECT member_id FROM room_mute WHERE room_id = ? ORDER BY member_id",
                (room_id,),
            ).fetchall()
        return [str(r["member_id"] or "") for r in rows]

    def clear_room_mutes(self, room_id: str = "", member_id: str = "") -> Dict[str, Any]:
        """清禁言记录（房间被解散 / 群员退群时跟着清）。

        ⚠️ 这**不是**"自动解除"：成员关系没了，那条禁言记录本就没有意义
        （铁律 8：房间删除 / 群员删除都会解除禁言）。
        """
        with self.write() as conn:
            if room_id and member_id:
                cur = conn.execute(
                    "DELETE FROM room_mute WHERE room_id = ? AND member_id = ?",
                    (str(room_id), str(member_id)),
                )
            elif room_id:
                cur = conn.execute(
                    "DELETE FROM room_mute WHERE room_id = ?", (str(room_id),),
                )
            else:
                cur = conn.execute("DELETE FROM room_mute")
        return {"ok": True, "removed": int(cur.rowcount or 0)}

    # ── 房间删除（2026-11-26 用户拍板：删除即永远消失，无回收站）─────────

    def delete_room_data(self, room_id: str) -> Dict[str, int]:
        """**物理删除**一个房间的全部剧情数据（segment/message/turn/delivery/room）。

        ⚠️ **保留还没递完的旁白投递** ——「先发遮蔽旁白、后删数据」的顺序里，
        告别旁白可能还在队列中 ⇒ 删了它 Bot 就收不到旁白了。
        它们递出后由回读收口（``mark_collected``）、``cleanup_orphan_deliveries`` 清走。
        """
        with self.write() as conn:
            counts: Dict[str, int] = {}
            voice_ids = [
                str(row[0]) for row in conn.execute(
                    "SELECT DISTINCT voice_id FROM message"
                    " WHERE room_id = ? AND voice_id != ''",
                    (room_id,),
                ).fetchall()
            ]
            cur = conn.execute("DELETE FROM message WHERE room_id = ?", (room_id,))
            counts["messages"] = int(cur.rowcount or 0)
            cur = conn.execute("DELETE FROM segment WHERE room_id = ?", (room_id,))
            counts["segments"] = int(cur.rowcount or 0)
            conn.execute("DELETE FROM scene_media_snapshot WHERE scope_id = ?", (room_id,))
            cur = conn.execute("DELETE FROM turn WHERE room_id = ?", (room_id,))
            counts["turns"] = int(cur.rowcount or 0)
            conn.execute("DELETE FROM turn_reply WHERE room_id = ?", (room_id,))
            cur = conn.execute(
                "DELETE FROM delivery WHERE room_id = ?"
                " AND NOT (sender_member_id = ? AND state IN (?, ?))",
                (room_id, NARRATOR_MEMBER_ID, DELIVERY_PENDING, DELIVERY_DELIVERED),
            )
            counts["deliveries"] = int(cur.rowcount or 0)
            cur = conn.execute("DELETE FROM room_member WHERE room_id = ?", (room_id,))
            # 禁言记录跟着房间一起走（成员关系没了，禁言就没意义了）。
            cur = conn.execute("DELETE FROM room_mute WHERE room_id = ?", (room_id,))
            cur = conn.execute("DELETE FROM room WHERE room_id = ?", (room_id,))
            counts["rooms"] = int(cur.rowcount or 0)
            cur = conn.execute("DELETE FROM read_state WHERE room_id = ?", (room_id,))
            counts["read_state"] = int(cur.rowcount or 0)
            voice_deleted = 0
            for vid in voice_ids:
                voice_deleted += int(conn.execute(
                    "DELETE FROM voice_blob WHERE voice_id = ?"
                    " AND voice_id NOT IN"
                    " (SELECT voice_id FROM message WHERE voice_id != '')",
                    (vid,),
                ).rowcount or 0)
            counts["voices"] = voice_deleted
        self._gc_media_store()
        return counts

    def cleanup_orphan_deliveries(self) -> int:
        """清掉「房间已不存在」且已终态的投递行（遮蔽旁白递出后的收尾）。

        ⚠️ 私聊投递的 room_id 是 ``private_*``，不在 room 表里 —— **必须排除**，
        否则正常私聊任务会被误删。
        """
        with self.read() as conn:
            probe = conn.execute(
                "SELECT 1 FROM delivery WHERE state IN (?, ?, ?)"
                " AND room_id NOT LIKE 'private_%'"
                " AND room_id NOT IN (SELECT room_id FROM room) LIMIT 1",
                (DELIVERY_COLLECTED, DELIVERY_TIMEOUT, DELIVERY_CANCELLED),
            ).fetchone()
        if not probe:
            # 2026-12-26：没有可清的行 ⇒ 不进写事务（省掉一次跨进程 BEGIN IMMEDIATE）。
            return 0
        with self.write() as conn:
            cur = conn.execute(
                "DELETE FROM delivery WHERE state IN (?, ?, ?)"
                " AND room_id NOT LIKE 'private_%'"
                " AND room_id NOT IN (SELECT room_id FROM room)",
                (DELIVERY_COLLECTED, DELIVERY_TIMEOUT, DELIVERY_CANCELLED),
            )
            return int(cur.rowcount or 0)

    def list_room_member_ids(self, room_id: str) -> Optional[List[str]]:
        """某个房间里**当前**的成员 member_id（按排好的顺序）。

        ⚠️ **这是「退群后零投递」的真源**：服务层的内存名单（``room.member_ids``）
        只是**本进程缓存** —— 别的进程把她移出房间后，本进程还留着 ⇒
        照旧给她投递 ⇒ 她的记忆继续增长。账本是共享的，这里读到的才是当下真相。

        房间不存在 ⇒ 返回 ``None``（区别于「房间存在但没人」的空列表）。
        """
        room_id = str(room_id or "").strip()
        if not room_id:
            return None
        with self.read() as conn:
            exists = conn.execute(
                "SELECT 1 FROM room WHERE room_id = ?", (room_id,)
            ).fetchone()
            if not exists:
                return None
            rows = conn.execute(
                "SELECT member_id FROM room_member WHERE room_id = ? ORDER BY sort_order",
                (room_id,),
            ).fetchall()
        return [str(r["member_id"] or "") for r in rows]

    def list_room_bot_ids(self, room_id: str) -> Optional[List[str]]:
        """某个房间里**当前**的 Bot 的 bot_id（接收端核对"我还在这个房间吗"用）。"""
        room_id = str(room_id or "").strip()
        if not room_id:
            return None
        with self.read() as conn:
            exists = conn.execute(
                "SELECT 1 FROM room WHERE room_id = ?", (room_id,)
            ).fetchone()
            if not exists:
                return None
            rows = conn.execute(
                "SELECT m.bot_id FROM room_member rm "
                "  JOIN member m ON m.member_id = rm.member_id "
                " WHERE rm.room_id = ? AND m.kind = 'bot' AND m.bot_id != ''",
                (room_id,),
            ).fetchall()
        return [str(r["bot_id"] or "") for r in rows]

    def room_has_bot(self, room_id: str, bot_id: str) -> Optional[bool]:
        """某个房间里现在**还有没有**这个 Bot（接收端核对"我还在这个房间吗"）。

        ⚠️ 返回 ``None`` = **不是房间类投递**（房间不存在）⇒ 调用方放行。
        """
        room_id = str(room_id or "").strip()
        bot_id = str(bot_id or "").strip()
        if not room_id or not bot_id:
            return None
        with self.read() as conn:
            exists = conn.execute(
                "SELECT 1 FROM room WHERE room_id = ?", (room_id,)
            ).fetchone()
            if not exists:
                return None
            row = conn.execute(
                "SELECT 1 FROM room_member rm "
                "  JOIN member m ON m.member_id = rm.member_id "
                " WHERE rm.room_id = ? AND m.bot_id = ? LIMIT 1",
                (room_id, bot_id),
            ).fetchone()
        return row is not None

    def cancel_delivery(self, delivery_id: str, target_bot_id: str = "") -> bool:
        """把一条还没递出去的投递标成取消（退群后她不该再收到）。"""
        delivery_id = str(delivery_id or "").strip()
        if not delivery_id:
            return False
        with self.write() as conn:
            if target_bot_id:
                cur = conn.execute(
                    "UPDATE delivery SET state = ? WHERE delivery_id = ? AND target_bot_id = ?"
                    " AND state = ?",
                    (DELIVERY_CANCELLED, delivery_id, str(target_bot_id), DELIVERY_PENDING),
                )
            else:
                cur = conn.execute(
                    "UPDATE delivery SET state = ? WHERE delivery_id = ? AND state = ?",
                    (DELIVERY_CANCELLED, delivery_id, DELIVERY_PENDING),
                )
        return bool(cur.rowcount)

    # ── 上游名单（我的角色 / 私聊对象）──────────────────────────────────
    #    ⚠️ 下面这段注释是"群员"侧的：**我的角色**是全局一份、**同一个角色可以
    #    同时在多个房间里**（壳阶段就是 room.member_ids 的结构）⇒ 一列 room_id
    #    表达不了 ⇒ 成员是全局登记表，房间归属另用 room_member 关联表。

    def list_members_of(self, list_id: str) -> List[Dict[str, Any]]:
        """按名单顺序返回成员（join 登记表）。"""
        with self.read() as conn:
            rows = conn.execute(
                "SELECT m.* FROM member_list l JOIN member m ON m.member_id = l.member_id"
                " WHERE l.list_id = ? ORDER BY l.sort_order, l.member_id",
                (list_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_to_list(self, list_id: str, member_id: str, sort_order: int = 0) -> None:
        with self.write() as conn:
            conn.execute(
                "INSERT INTO member_list(list_id, member_id, sort_order) VALUES (?,?,?)"
                " ON CONFLICT(list_id, member_id) DO UPDATE SET sort_order = excluded.sort_order",
                (list_id, member_id, sort_order),
            )

    def remove_from_list(self, list_id: str, member_id: str) -> None:
        with self.write() as conn:
            conn.execute(
                "DELETE FROM member_list WHERE list_id = ? AND member_id = ?",
                (list_id, member_id),
            )

    def reorder_list(self, list_id: str, member_ids: Sequence[str]) -> None:
        """整张名单重排。没提到的排到后面，保持相对顺序。"""
        with self.write() as conn:
            current = [
                str(row[0])
                for row in conn.execute(
                    "SELECT member_id FROM member_list WHERE list_id = ? ORDER BY sort_order, member_id",
                    (list_id,),
                ).fetchall()
            ]
            given = [mid for mid in member_ids if mid in current]
            rest = [mid for mid in current if mid not in set(given)]
            for index, member_id in enumerate(given + rest):
                conn.execute(
                    "UPDATE member_list SET sort_order = ? WHERE list_id = ? AND member_id = ?",
                    (index, list_id, member_id),
                )

    # ── 房间群员 ────────────────────────────────────────────────────────

    def list_room_members(self, room_id: str) -> List[Dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                "SELECT m.* FROM room_member r JOIN member m ON m.member_id = r.member_id"
                " WHERE r.room_id = ? ORDER BY r.sort_order, m.member_id",
                (room_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_to_room(self, room_id: str, member_id: str, sort_order: int = 0) -> None:
        with self.write() as conn:
            conn.execute(
                "INSERT INTO room_member(room_id, member_id, sort_order) VALUES (?,?,?)"
                " ON CONFLICT(room_id, member_id) DO UPDATE SET sort_order = excluded.sort_order",
                (room_id, member_id, sort_order),
            )

    def remove_from_room(self, room_id: str, member_id: str) -> None:
        with self.write() as conn:
            conn.execute(
                "DELETE FROM room_member WHERE room_id = ? AND member_id = ?",
                (room_id, member_id),
            )

    def replace_in_room(self, room_id: str, old_member_id: str, new_member_id: str) -> None:
        """用新群员顶替旧的（**位置保持在原处**，不顶到末尾）。"""
        with self.write() as conn:
            row = conn.execute(
                "SELECT sort_order FROM room_member WHERE room_id = ? AND member_id = ?",
                (room_id, old_member_id),
            ).fetchone()
            if row is None:
                raise LedgerError(f"要替换的群员不在这个房间里：{old_member_id}")
            position = int(row[0])
            conn.execute(
                "DELETE FROM room_member WHERE room_id = ? AND member_id = ?",
                (room_id, old_member_id),
            )
            conn.execute(
                "DELETE FROM room_member WHERE room_id = ? AND member_id = ?",
                (room_id, new_member_id),
            )
            conn.execute(
                "INSERT INTO room_member(room_id, member_id, sort_order) VALUES (?,?,?)",
                (room_id, new_member_id, position),
            )

    # ── 段与消息 ────────────────────────────────────────────────────────

    def next_segment_seq(self, room_id: str) -> int:
        """下一个段号（**续编**，旧段不重排）。"""
        with self.read() as conn:
            row = conn.execute(
                "SELECT MAX(seq) FROM segment WHERE room_id = ?", (room_id,)
            ).fetchone()
        return int(row[0] or 0) + 1

    def append_segment(
        self,
        room_id: str,
        segment_id: str,
        kind: str = "normal",
        messages: Optional[Iterable[Dict[str, Any]]] = None,
        story_offset_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """追加一段（连同它的消息行）。段号自动续编。

        ``story_offset_sec``：这一幕创建那一刻的剧情偏移（2026-12-04 冻结用）。
        None = 不冻结（老数据/拿不到偏移时），前端退回现算。
        """
        seq = self.next_segment_seq(room_id)
        created = _now()
        rows = list(messages or [])
        # 2026-12-24：先把图片 data URI 外置到内容寻址仓库（文件 IO 在写事务外）。
        prepared: List[Tuple[Dict[str, Any], Optional[Tuple[str, str, str, int]]]] = []
        for msg in rows:
            emoji_uri = str(msg.get("emoji_data") or "")
            info = self._store_data_uri(emoji_uri) if emoji_uri else None
            prepared.append((msg, info))
        with self.write() as conn:
            conn.execute(
                "INSERT INTO segment(segment_id, room_id, seq, kind, created_at, voided, story_offset_sec)"
                " VALUES (?,?,?,?,?,0,?)",
                (segment_id, room_id, seq, kind, created, story_offset_sec),
            )
            for msg, info in prepared:
                # ⚠️ quote / emoji_data / voice_id 与 append_message 同列（2026-11-29
                #    用户发图补漏：此前这里漏了 emoji_data ⇒ 段内插的用户图会被丢掉）。
                if info:
                    self._insert_media_blob(conn, info)
                conn.execute(
                    "INSERT INTO message(message_id, segment_id, room_id, speaker_member_id,"
                    " speaker_name, kind, content, quote, emoji_data, emoji_media_id, voice_id,"
                    " created_at, voided)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)",
                    (
                        str(msg.get("message_id") or ""),
                        segment_id,
                        room_id,
                        str(msg.get("speaker_member_id") or ""),
                        str(msg.get("speaker_name") or ""),
                        str(msg.get("kind") or "line"),
                        str(msg.get("content") or ""),
                        str(msg.get("quote") or ""),
                        "",  # 不再把 base64 写进 DB（有效图片已外置；无效则丢弃）
                        info[0] if info else "",
                        str(msg.get("voice_id") or ""),
                        str(msg.get("created_at") or created),
                    ),
                )
            # 2026-12-25：新幕创建即冻结此刻该聊天流各 Bot 的媒体开关。
            #   scope_id 与 stream_pref 同口径（群聊=room_id；私聊=thread_id）。
            pref_rows = conn.execute(
                "SELECT bot_id, image_on, voice_on FROM stream_pref WHERE scope_id = ?",
                (room_id,),
            ).fetchall()
            for pref_row in pref_rows:
                conn.execute(
                    "INSERT OR REPLACE INTO scene_media_snapshot"
                    "(scene_id, scope_id, bot_id, image_on, voice_on, created_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (
                        segment_id,
                        room_id,
                        str(pref_row["bot_id"] or ""),
                        int(pref_row["image_on"] or 0),
                        int(pref_row["voice_on"] or 0),
                        created,
                    ),
                )
        segment = self.get_segment(segment_id)
        assert segment is not None
        return segment

    def get_segment(self, segment_id: str) -> Optional[Dict[str, Any]]:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM segment WHERE segment_id = ?", (segment_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_segments(self, room_id: str, include_voided: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM segment WHERE room_id = ?"
        if not include_voided:
            sql += " AND voided = 0"
        sql += " ORDER BY seq"
        with self.read() as conn:
            rows = conn.execute(sql, (room_id,)).fetchall()
        return [dict(row) for row in rows]

    def segment_is_voided(self, segment_id: str) -> bool:
        """★ 2026-12-28（方案 B）：该幕是否已作废（「回到此处」置灰）。

        Collector 用它判「迟到回复归属的幕已经被抹掉了」⇒ 不写账本页面。
        """
        sid = str(segment_id or "").strip()
        if not sid:
            return False
        with self.read() as conn:
            row = conn.execute(
                "SELECT voided FROM segment WHERE segment_id = ?", (sid,)
            ).fetchone()
        return bool(row[0]) if row else False

    def count_messages_since(self, wall_stamp: str) -> int:
        """★ 2026-12-28：``created_at > wall_stamp`` 的账本消息条数（回档守卫用）。

        回档后如果账本里还没有任何新消息 ⇒ 期间产生的迟到回复/摘要都还该清；
        一旦有了新消息，就说明用户已经接着往下玩了，不能再按旧回档边界深清。
        """
        with self.read() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM message WHERE created_at > ?", (str(wall_stamp or ""),)
            ).fetchone()
        return int(row[0] or 0) if row else 0

    def latest_segments(self) -> Dict[str, Dict[str, Any]]:
        """每个房间/线程**最新一幕**（不含被「回到此处」抹掉的幕）。

        ★ 2026-12-07（用户拍板「设定卡只活一幕」）：注入钩子是**同步**的、
        不能读账本 ⇒ 由后台循环调这个查询，把「每个流的最新幕」刷进缓存给钩子用。
        返回 ``{room_id: {"segment_id": ..., "created_at": ...}}``。
        """
        with self.read() as conn:
            # ⚠️ SQLite 语义：只带 MAX() 一个聚合时，裸列取**命中最大值那一行**的值。
            rows = conn.execute(
                "SELECT room_id, segment_id, created_at, MAX(seq) FROM segment"
                " WHERE voided = 0 GROUP BY room_id"
            ).fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            out[str(row[0] or "")] = {
                "segment_id": str(row[1] or ""),
                "created_at": str(row[2] or ""),
            }
        return out

    def inflight_delivery_segments(self, target_bot_id: str) -> Dict[str, List[str]]:
        """这个 Bot **在途投递单**所属的幕（按房间分组）。

        ★ 2026-12-07「设定卡只活一幕」：她可能还在回应**上一幕**的单
        （用户已经开了新的一幕）⇒ 那一幕的设定卡不能掐掉。
        """
        with self.read() as conn:
            rows = conn.execute(
                "SELECT room_id, segment_id FROM delivery"
                " WHERE target_bot_id = ? AND state IN (?, ?) AND segment_id != ''",
                (target_bot_id, DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchall()
        out: Dict[str, List[str]] = {}
        for room_id, seg in rows:
            out.setdefault(str(room_id or ""), []).append(str(seg or ""))
        return out

    def list_messages(
        self,
        room_id: str,
        segment_id: str = "",
        include_voided: bool = False,
        segment_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        # 2026-12-24：默认**不 SELECT 大媒体列**（emoji_data）——迁移后它已为空；
        # 仅对极少数尚未迁移/其它旧进程刚写入的旧行，才按 id 单独补齐 base64。
        sql = (
            "SELECT message_id, segment_id, room_id, speaker_member_id, speaker_name,"
            " kind, content, quote, image_prompt, voice_id, voice_emotion,"
            " created_at, story_offset_sec, voided, emoji_media_id,"
            " CASE WHEN emoji_data != '' THEN 1 ELSE 0 END AS _has_legacy_emoji"
            " FROM message WHERE room_id = ?"
        )
        params: List[Any] = [room_id]
        if segment_id:
            sql += " AND segment_id = ?"
            params.append(segment_id)
        if segment_ids is not None:
            ids = [str(sid) for sid in segment_ids if str(sid)]
            if not ids:
                return []
            sql += " AND segment_id IN (" + ",".join("?" for _ in ids) + ")"
            params.extend(ids)
        if not include_voided:
            sql += " AND voided = 0"
        # ⚠️ 双胞胎去重（2026-12-01）：被并入另一条的消息（merged_message 表
        #    记的是「分身 → 本尊」）不该再出现在时间线上。否则「先到的是语音
        #    那条、文本后到才合并」的分身行会残留，页面显示两条同文消息
        #    （实测：语音原地复制一份，看起来像 Bot 发了两遍）。
        sql += " AND NOT EXISTS (SELECT 1 FROM merged_message mm WHERE mm.message_id = message.message_id)"
        sql += " ORDER BY rowid"
        with self.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            messages = [dict(row) for row in rows]
            legacy_ids: List[str] = []
            for message in messages:
                has_legacy = int(message.pop("_has_legacy_emoji", 0) or 0)
                message["emoji_data"] = ""
                if has_legacy:
                    legacy_ids.append(str(message.get("message_id") or ""))
            if legacy_ids:
                marks = ",".join("?" for _ in legacy_ids)
                legacy_rows = conn.execute(
                    f"SELECT message_id, emoji_data FROM message"
                    f" WHERE message_id IN ({marks})",
                    legacy_ids,
                ).fetchall()
                legacy_map = {
                    str(row["message_id"] or ""): str(row["emoji_data"] or "")
                    for row in legacy_rows
                }
                for message in messages:
                    key = str(message.get("message_id") or "")
                    if key in legacy_map:
                        message["emoji_data"] = legacy_map[key]
            # 外置媒体元数据（mime/size，供 _page_message 算分片数）
            media_ids = sorted({
                str(message.get("emoji_media_id") or "")
                for message in messages
                if str(message.get("emoji_media_id") or "")
            })
            if media_ids:
                marks = ",".join("?" for _ in media_ids)
                meta_rows = conn.execute(
                    f"SELECT media_id, mime, size FROM media_blob"
                    f" WHERE media_id IN ({marks})",
                    media_ids,
                ).fetchall()
                meta_map = {
                    str(row["media_id"]): (
                        normalize_mime(row["mime"]),
                        int(row["size"] or 0),
                    )
                    for row in meta_rows
                }
                for message in messages:
                    mid = str(message.get("emoji_media_id") or "")
                    if mid in meta_map:
                        message["_media_mime"], message["_media_size"] = meta_map[mid]
            digests = set()
            for message in messages:
                media_id = str(message.get("emoji_media_id") or "")
                if media_id:
                    digests.add(media_id)
                    continue
                legacy_uri = str(message.get("emoji_data") or "")
                if legacy_uri:
                    digest = self._image_digest(legacy_uri)
                    if digest:
                        digests.add(digest)
            digests.discard("")
            if digests:
                marks = ",".join("?" for _ in digests)
                prompt_rows = conn.execute(
                    f"SELECT image_hash, prompt_json FROM image_prompt_record WHERE image_hash IN ({marks})",
                    tuple(digests),
                ).fetchall()
                prompts = {str(row["image_hash"]): str(row["prompt_json"] or "") for row in prompt_rows}
                for message in messages:
                    digest = str(message.get("emoji_media_id") or "")
                    if not digest:
                        digest = self._image_digest(str(message.get("emoji_data") or ""))
                    if digest:
                        message["_image_prompt_json"] = prompts.get(digest, "")
        return messages

    def preview_truncate(self, room_id: str, cutoff_seq: int) -> Dict[str, Any]:
        """「回到此处」只读预览：统计 cutoff_seq 起将被作废的正常幕与消息数。

        口径与页面上「回到此处」气泡一致：只数未作废的幕（voided=0），已作废的幕
        不再计入；消息数按时间线页面同口径排除 merged_message 分身。
        """
        try:
            cutoff = int(cutoff_seq)
        except (TypeError, ValueError):
            cutoff = 0
        with self.read() as conn:
            rows = conn.execute(
                "SELECT segment_id, seq, voided FROM segment WHERE room_id = ? ORDER BY seq",
                (room_id,),
            ).fetchall()
            active = [dict(row) for row in rows if not int(row["voided"] or 0)]
            keep = sum(1 for seg in active if int(seg["seq"] or 0) < cutoff)
            to_void = [seg for seg in active if int(seg["seq"] or 0) >= cutoff]
            void_count = len(to_void)
            message_count = 0
            if to_void:
                row = conn.execute(
                    "SELECT COUNT(*) FROM message WHERE room_id = ?"
                    " AND segment_id IN (SELECT segment_id FROM segment"
                    " WHERE room_id = ? AND voided = 0 AND seq >= ?)"
                    " AND NOT EXISTS (SELECT 1 FROM merged_message mm WHERE mm.message_id = message.message_id)",
                    (room_id, room_id, cutoff),
                ).fetchone()
                message_count = int(row[0] or 0) if row else 0
        last_seq = int(active[-1]["seq"] or 0) if active else cutoff
        return {
            "keep": keep,
            "void_count": void_count,
            "message_count": message_count,
            "first_seq": cutoff,
            "last_seq": last_seq,
        }

    def truncate_from(
        self, room_id: str, cutoff_seq: int, exclude_segment_id: str = ""
    ) -> int:
        """「回到此处」L1：**软作废**段序号 ≥ cutoff_seq 的所有段（连同消息行）。

        ⚠️ **不物理删**（02 文档 FR-12）：作废条件 = 段序号 ≥ 截断点，一条查询完成。
        返回被作废的段数。

        ``exclude_segment_id``（2026-12-04）：时光机**先投旁白段、后改时间**（私聊）
        或**改时间后投旁白段**（群聊，段号更高）——被扫幕的截断点之后会撞上刚投的
        那段，必须豁免，否则新旁白被自己刚触发的回退灰掉。
        """
        exclude = str(exclude_segment_id or "").strip()
        with self.write() as conn:
            if exclude:
                cur = conn.execute(
                    "UPDATE segment SET voided = 1 WHERE room_id = ? AND seq >= ?"
                    " AND segment_id != ?",
                    (room_id, cutoff_seq, exclude),
                )
            else:
                cur = conn.execute(
                    "UPDATE segment SET voided = 1 WHERE room_id = ? AND seq >= ?",
                    (room_id, cutoff_seq),
                )
            count = int(cur.rowcount or 0)
            if exclude:
                conn.execute(
                    "UPDATE message SET voided = 1 WHERE room_id = ?"
                    " AND segment_id IN (SELECT segment_id FROM segment WHERE room_id = ?"
                    " AND seq >= ? AND segment_id != ?)",
                    (room_id, room_id, cutoff_seq, exclude),
                )
            else:
                conn.execute(
                    "UPDATE message SET voided = 1 WHERE room_id = ?"
                    " AND segment_id IN (SELECT segment_id FROM segment WHERE room_id = ? AND seq >= ?)",
                    (room_id, room_id, cutoff_seq),
                )
        return count

    def void_segments_after(
        self, room_id: str, boundary_stamp: str, exclude_segment_id: str = ""
    ) -> int:
        """软作废 ``created_at > boundary_stamp`` 的段（连同消息行）。

        与 ``truncate_from`` 的区别：
        - ``truncate_from`` 按**段序号**切（「回到此处」点幕用）；
        - 本方法按**真实时间**切（时光机 back 填「退 N 小时」用），
          边界由调用方按本次回退点传入（真实轴；2026-12-27 窗口退役后不再读
          ``hidden_window`` 表或落盘窗口字段）。

        ``exclude_segment_id``：私聊时光机**先投旁白段、后改时间**，置灰时
        必须把刚投的那一段排除，否则新旁白会被自己刚触发的回退灰掉。

        ``boundary_stamp`` 格式与 ``segment.created_at`` 一致
        （``YYYY-MM-DD HH:MM:SS``，本地时间）；字符串比较即可，无需 mktime。
        """
        stamp = str(boundary_stamp or "").strip()
        if not stamp:
            return 0
        room = str(room_id or "").strip()
        if not room:
            return 0
        exclude = str(exclude_segment_id or "").strip()
        params: List[Any] = [room, stamp]
        sql = (
            "SELECT segment_id FROM segment WHERE room_id = ?"
            " AND voided = 0 AND created_at > ?"
        )
        if exclude:
            sql += " AND segment_id != ?"
            params.append(exclude)
        with self.write() as conn:
            ids = [str(row[0]) for row in conn.execute(sql, params).fetchall()]
            if not ids:
                return 0
            marks = ",".join("?" for _ in ids)
            conn.execute(
                f"UPDATE segment SET voided = 1 WHERE segment_id IN ({marks})", ids
            )
            conn.execute(
                f"UPDATE message SET voided = 1 WHERE segment_id IN ({marks})", ids
            )
        return len(ids)

    # ── 投递任务 ────────────────────────────────────────────────────────

    def has_delivery_prefix(self, prefix: str) -> bool:
        """是否存在以 ``prefix`` 开头的投递任务（幂等预检，避免 UNIQUE 冲突刷日志）。"""
        with self.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM delivery WHERE delivery_id LIKE ? LIMIT 1",
                (str(prefix) + "%",),
            ).fetchone()
        return row is not None

    @staticmethod
    def _enqueue_delivery_in_tx(
        conn: sqlite3.Connection,
        *,
        delivery_id: str,
        target_bot_id: str,
        content: str,
        room_id: str = "",
        segment_id: str = "",
        sender_member_id: str = "",
        baseline_ts: Optional[float] = None,
        group_id: str = "",
        group_name: str = "",
        sender_platform: str = "",
        sender_account: str = "",
        sender_nickname: str = "",
        seq: int = 0,
        turn_id: str = "",
        wave: int = 0,
        segments: str = "",
        clock_scope_ids: Optional[List[str]] = None,
    ) -> None:
        """在**调用方已持有的写事务里**插一条投递（不另开事务）。"""
        created = _now()
        scope_ids = list(dict.fromkeys(
            str(x) for x in (clock_scope_ids or []) if str(x)
        ))
        scope_json = json.dumps(scope_ids, ensure_ascii=False)
        columns = (
            "delivery_id", "segment_id", "room_id", "target_bot_id",
            "sender_member_id", "content", "state", "created_at",
            "delivered_at", "collected_at", "baseline_ts",
            "group_id", "group_name", "sender_platform", "sender_account",
            "sender_nickname", "attempts", "seq",
            "turn_id", "wave", "segments", "clock_anchor_real",
            "clock_anchor_story", "clock_scope_json",
        )
        values: List[Any] = [
            delivery_id, segment_id, room_id, target_bot_id,
            sender_member_id, content, DELIVERY_PENDING, created,
            "", "",
            float(baseline_ts if baseline_ts is not None else time.time()),
            group_id, group_name, sender_platform, sender_account,
            sender_nickname, 0, int(seq),
            str(turn_id or ""), int(wave), str(segments or ""), 0.0, 0.0,
            scope_json,
        ]
        if (not str(group_id or "") and str(room_id or "").startswith("private_")
                and not str(turn_id or "")):
            ids = scope_ids or ([str(target_bot_id)] if str(target_bot_id) else [])
            if ids:
                marks = ",".join("?" for _ in ids)
                clocks = conn.execute(
                    f"SELECT bot_id, locked, story_cursor_ts FROM timeline_clock"
                    f" WHERE bot_id IN ({marks})", ids,
                ).fetchall()
                if len(clocks) == len(ids) and all(bool(c["locked"]) for c in clocks):
                    wanted = set(ids)
                    active_rows = conn.execute(
                        "SELECT delivery_id, target_bot_id, sender_member_id,"
                        " clock_scope_json, clock_anchor_real, clock_anchor_story"
                        " FROM delivery WHERE group_id = '' AND room_id LIKE 'private_%'"
                        " AND state IN (?, ?) AND clock_anchor_real > 0"
                        " ORDER BY clock_anchor_real",
                        (DELIVERY_PENDING, DELIVERY_DELIVERED),
                    ).fetchall()
                    # 同一组里的老投递也要共用最早锚点 ⇒ 一次回复只算一次耗时。
                    active = next(
                        (row for row in active_rows
                         if wanted.intersection(
                             ChatroomLedger._delivery_clock_scope_ids(conn, row)
                         )),
                        None,
                    )
                    if active:
                        values[-3] = float(active["clock_anchor_real"] or 0.0)
                        values[-2] = float(active["clock_anchor_story"] or 0.0)
                    else:
                        values[-3] = time.time()
                        values[-2] = max(
                            float(c["story_cursor_ts"] or 0.0) for c in clocks
                        )
        conn.execute(
            f"INSERT INTO delivery({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
            tuple(values),
        )

    def enqueue_delivery(
        self,
        delivery_id: str,
        target_bot_id: str,
        content: str,
        room_id: str = "",
        segment_id: str = "",
        sender_member_id: str = "",
        baseline_ts: Optional[float] = None,
        group_id: str = "",
        group_name: str = "",
        sender_platform: str = "",
        sender_account: str = "",
        sender_nickname: str = "",
        seq: int = 0,
        turn_id: str = "",
        wave: int = 0,
        segments: str = "",
        clock_scope_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """登记一条投递任务（跨 Bot 的工作单）。

        ⚠️ **投递身份写进任务里**（平台 / 账号 / 昵称 / 群）——
        领单的那个 Bot 进程**没有**中控的角色登记表，
        身份随任务走才不会认错人（02 文档「平台身份固定」铁则）。
        ⚠️ ``seq`` 是**中控分配的单调序号**——``created_at`` 只有秒级精度，
        同一秒建的多条任务排序不确定 ⇒ 台词会乱序递。
        ⚠️ ``segments``（2026-11-29 用户发图）：消息段 JSON（text/image 段的
        seglist）；非空时 worker 递 seglist（图前带「[图N]」标号），空 = 纯文本。
        ⚠️ ``clock_scope_ids``（2026-12-16）：私聊投递快照这次回复要一起
        推进的共享钟范围；老调用不传 ⇒ 结算时按 target + 傀儡 sender 回退。
        """
        with self.write() as conn:
            self._enqueue_delivery_in_tx(
                conn,
                delivery_id=delivery_id,
                target_bot_id=target_bot_id,
                content=content,
                room_id=room_id,
                segment_id=segment_id,
                sender_member_id=sender_member_id,
                baseline_ts=baseline_ts,
                group_id=group_id,
                group_name=group_name,
                sender_platform=sender_platform,
                sender_account=sender_account,
                sender_nickname=sender_nickname,
                seq=seq,
                turn_id=turn_id,
                wave=wave,
                segments=segments,
                clock_scope_ids=clock_scope_ids,
            )
        row = self.get_delivery(delivery_id)
        assert row is not None
        return row

    def enqueue_private_batch(
        self, specs: List[Dict[str, Any]], clock_scope_ids: List[str],
        room_guard_scope_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """一次写事务里登记整批私聊投递，并做「群聊在途 ⇒ 拒绝私聊」校验。"""
        guard = list(dict.fromkeys(
            str(x) for x in (room_guard_scope_ids or []) if str(x)
        ))
        with self.write() as conn:
            active_turns = self._active_room_turn_ids(conn, guard)
            if active_turns:
                return {
                    "ok": False,
                    "error": (
                        "关联房间正在群聊回复中（%s），请等本轮结束后再私聊。"
                        % active_turns[0]
                    ),
                }
            for spec in specs:
                self._enqueue_delivery_in_tx(
                    conn, clock_scope_ids=clock_scope_ids, **spec
                )
        return {"ok": True, "queued": len(specs)}

    def next_delivery_seq(self) -> int:
        """下一个投递序号（**全局单调递增**）。

        ⚠️ 为什么需要它：``created_at`` 只有**秒级**精度 ⇒ 同一秒建的多条任务
        排序是不确定的 ⇒ 台词会乱序递。序号由中控分配，保证顺序。
        """
        with self.read() as conn:
            row = conn.execute("SELECT MAX(seq) FROM delivery").fetchone()
        return int(row[0] or 0) + 1

    def get_delivery(self, delivery_id: str) -> Optional[Dict[str, Any]]:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM delivery WHERE delivery_id = ?", (delivery_id,)
            ).fetchone()
        return dict(row) if row else None

    def pending_deliveries(self, target_bot_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """取属于某个 Bot 的待办任务（按创建顺序）。

        ⚠️⚠️ **按波次门控**：只返回「所在的波次已经轮到」的单。
        波次门控 = 同一轮里，**当前波之前的所有波都已经递出**才算轮到。
        这样：
        - 串行阵型（每波只有 1 个 Bot）⇒ 天然逐个递；
        - 并行阵型（全在同一波）⇒ 全部一次放行；
        - 复合阵型 ⇒ 波内并行、波间串行。
        光靠 SQL 不好表达，所以**取出来再在 Python 里过滤**
        （一轮的任务量很小：几个 Bot 而已）。
        """
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery WHERE target_bot_id = ? AND state = ?"
                " ORDER BY seq, created_at, delivery_id LIMIT ?",
                (target_bot_id, DELIVERY_PENDING, int(limit)),
            ).fetchall()
            pending = [dict(row) for row in rows]
            if not pending:
                return []
            # 收集这些任务涉及的轮次 ⇒ 查每轮「已进行到第几波」
            turn_ids = {str(r.get("turn_id") or "") for r in pending if r.get("turn_id")}
            wave_frontier: Dict[str, int] = {}
            for turn_id in turn_ids:
                wave_frontier[turn_id] = self._turn_wave_frontier(conn, turn_id)
        out = []
        for row in pending:
            turn_id = str(row.get("turn_id") or "")
            if not turn_id:
                out.append(row)             # 无轮次（历史/单条递话）⇒ 不门控
                continue
            if int(row.get("wave") or 0) <= wave_frontier.get(turn_id, 0):
                out.append(row)
        return out

    @staticmethod
    def _turn_wave_frontier(conn: sqlite3.Connection, turn_id: str) -> int:
        """某一轮**当前放行到第几波**。

        ⚠️ 语义：返回「下一个未完成的波号」。
        若第 0 波还有未递完的（pending/delivered），就只放行第 0 波（返回 0）；
        第 0 波全部进入 collected/timeout/cancelled ⇒ 放行到第 1 波（返回 1）……
        """
        rows = conn.execute(
            "SELECT wave, state FROM delivery WHERE turn_id = ?", (turn_id,)
        ).fetchall()
        if not rows:
            return 0
        # 未完成的 = 还会产生后续动作的波
        inflight = {int(r["wave"]) for r in rows if str(r["state"]) in (DELIVERY_PENDING, DELIVERY_DELIVERED)}
        done_max = -1
        for r in rows:
            if str(r["state"]) in (DELIVERY_COLLECTED, DELIVERY_TIMEOUT, DELIVERY_CANCELLED):
                done_max = max(done_max, int(r["wave"]))
        # 最小未完成的波号；没有未完成的 ⇒ 全部放行
        if not inflight:
            return 10 ** 6
        return min(inflight)

    def active_turn_inflight(self, turn_id: str) -> bool:
        """这一轮还有没有在途投递（pending / delivered）⇒ 判断状态条要不要恢复。

        ⚠️ 用途（2026-11-27）：插件 iframe 被宿主重建后，前端 state 全丢，
        状态条要能从账本快照恢复。但**只恢复仍在进行中的轮次**——
        已全部 collected/timeout 的旧轮次不该在重载后冒出一个「已等待」。
        """
        with self.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM delivery WHERE turn_id = ? AND state IN (?, ?) LIMIT 1",
                (turn_id, DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchone()
        return row is not None

    def bot_has_inflight_reply(self, bot_id: str) -> bool:
        """这只 Bot 在**任一条聊天流**里是否正处于回复在途。

        ★ 2026-12-15 需求文档 3.5：回复中的 Bot 不得切换「正常 / 傀儡」身份。
        判定 = 有派给她的未终态投递（群聊/私聊回复）或她有待生成/生成中的「替我想」任务。

        ⚠️ 2026-12-15 实机修正：只读单 / 静默回退命令单（``see_`` / ``trunc_*_sback``
           / ``_listen``）递出去之后**永远不会有回复** ⇒ 没人把它们标 collected，
           会一直停在 delivered。旧实现把它们也当「回复中」⇒ 用户点「我的角色-添加」
           被误拦（页面明明没有等回复）。与 ``room_inflight_deliveries`` 同一套豁免；
           ``peer.`` 广播单 / 傀儡回投 ``_back`` 单同样不期待她回复，一并排除。
        """
        bid = str(bot_id or "").strip()
        if not bid:
            return False
        with self.read() as conn:
            rows = conn.execute(
                "SELECT delivery_id, sender_account FROM delivery"
                " WHERE target_bot_id = ? AND state IN (?, ?)",
                (bid, DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchall()
            for r in rows:
                did = str(r["delivery_id"] or "")
                acct = str(r["sender_account"] or "")
                if acct.startswith("peer.") or did.startswith("peer_"):
                    continue
                if did.endswith("_back"):
                    continue
                if any(rx.search(did) for rx in _INFLIGHT_EXEMPT_RES):
                    continue
                return True
            row = conn.execute(
                "SELECT 1 FROM puppet_think_task WHERE bot_id = ?"
                " AND status IN ('pending', 'running') LIMIT 1",
                (bid,),
            ).fetchone()
        return row is not None

    def inflight_valve_groups(self, target_bot_id: str) -> List[str]:
        """「频率阀门」判定：某 Bot **有台词类投递在途**的群 group_id 列表。

        在途 = state ∈ {pending, delivered}（还没进终态）。
        ⚠️ **排除两类**（㉚）：
        - ``turn_id`` 为空 ⇒ 旁白单（拍板：旁白只推进剧情、不引发接话，不开阀）；
        - ``group_id`` 为空 ⇒ 私聊单（阀门只管聊天室群流，私聊的静默续聊口径未定）。
        """
        with self.read() as conn:
            rows = conn.execute(
                "SELECT DISTINCT group_id FROM delivery"
                " WHERE target_bot_id = ? AND state IN (?, ?)"
                " AND turn_id != '' AND group_id != ''",
                (target_bot_id, DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchall()
        return [str(r[0]) for r in rows if r[0]]

    # ★ 2026-12-06 删除 ``listen_inflight_groups()``：
    #   它是上一版「旁听在途 ⇒ 全房间强制关阀 / 接话单让路」的核心查询，
    #   而那套设计已经被用户实机证伪（勾选的 Bot 死锁在「思考中」、未勾的 Bot 反而开口）。
    #   根因：阀门是**每个 Bot 自己宿主进程**里的聊天流乘数，跨 Bot 查旁听单
    #   只会误伤别人；静默现在由 worker 在旁听单**递出后立刻关阀并核实**保证。
    #   留着这个函数只会让人再次把它接回去 ⇒ 直接删掉，别留坑。

    def recent_collect_targets(self, target_bot_id: str, within_seconds: float = 1800.0) -> List[Dict[str, Any]]:
        """「宽限期」内的**已超时 / 已递出后被取消**投递（迟到回复不许丢）。

        **背景**：回读只在「有 delivered 待收」时才读群流（省 RPC 的门槛）；
        但 Bot 思考可以远超 150 秒（实测回复器一轮 218 秒）——超时一标，
        门槛关闭，她**迟到的回复就永远进不了时间线**（2026-11-27 实测撞过）。
        ⇒ 超时后 ``within_seconds`` 秒内，这条单仍算「要盯着的流」，
        迟到的回复照常入账（归属匹配 ``find_delivery_for_reply`` 不看状态，
        会自动挂回正确的段；``mark_collected`` 会把行从 timeout 翻回 collected）。

        ★ 2026-12-07 用户拍板（方案 A）：**已递出后被「停止本轮」取消的单也进这个窗口**。
        否则「她刚开口、回读还没收口那几秒按了停止」会留下孤儿 —— 群里已经发出去了、
        她自己的聊天记录里也在，**页面却永远不画**。
        「停止」只管未来（这一波作废）；要抹掉已经说出口的话用「回到此处-抹除剧情」。
        ★ 2026-12-28（方案 B，国强拍板）：窗口语义**用途变了** —— 取消/作废单的迟到回复
        进窗口是为了让 Collector **认出它并丢掉**（不写账本页面），不再把它画到页面上
        （见 ``collector.poll`` 的「丢弃迟到回复」与 ``service._on_voided_reply_dropped``）。
        ⚠️ 只收 ``delivered_at`` 非空的取消单 —— 话从没递出去的那条（pending 就被取消）
        她不可能回话，不进窗口、不白盯。
        """
        cutoff = _now_minus(within_seconds)
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery WHERE target_bot_id = ? AND state IN (?, ?)"
                " AND delivered_at != '' AND delivered_at >= ?"
                " AND sender_account NOT LIKE 'peer.%'"
                " AND substr(delivery_id,1,5) != 'peer_'"
                " ORDER BY seq",
                (target_bot_id, DELIVERY_TIMEOUT, DELIVERY_CANCELLED, cutoff),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim_delivery(self, delivery_id: str, target_bot_id: str) -> bool:
        """**原子**地把任务从 pending 领走（防两个实例抢同一条）。

        返回 True = 领到了；False = 已被别人领走或状态已变。
        """
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE delivery SET state = ?, delivered_at = ?, attempts = attempts + 1"
                " WHERE delivery_id = ? AND target_bot_id = ? AND state = ?",
                (DELIVERY_DELIVERED, _now(), delivery_id, target_bot_id, DELIVERY_PENDING),
            )
            return bool(cur.rowcount)

    def mark_collected(self, delivery_id: str) -> None:
        with self.write() as conn:
            conn.execute(
                "UPDATE delivery SET state = ?, collected_at = ? WHERE delivery_id = ?",
                (DELIVERY_COLLECTED, _now(), delivery_id),
            )


    # ── 替我想：傀儡想话任务（跨进程）────────────────────────────────────
    def create_puppet_think_task(
        self, request_id: str, bot_id: str, scope: str, room_id: str,
        peer_member_id: str, my_member_id: str, segment_id: str, intent: str,
        want_image: bool = False, other_lines: str = "",
    ) -> bool:
        """写一条想话任务；同一（傀儡×聊天流×幕）旧的 pending/running 先作废（幂等）。"""
        bid = str(bot_id or "")
        rid = str(room_id or "")
        sid = str(segment_id or "")
        ts = time.time()
        with self.write() as conn:
            # 幂等：同键的在途行先取消，只留最新一条
            if bid and rid:
                conn.execute(
                    "UPDATE puppet_think_task SET status = 'cancelled', updated_at = ?"
                    " WHERE bot_id = ? AND room_id = ? AND segment_id = ?"
                    " AND status IN ('pending', 'running')",
                    (ts, bid, rid, sid),
                )
            conn.execute(
                "INSERT INTO puppet_think_task"
                " (request_id, bot_id, scope, room_id, peer_member_id, my_member_id,"
                "  segment_id, intent, other_lines, want_image, status, text, error,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', '', ?, ?)",
                (request_id, bid, str(scope or ""), rid, str(peer_member_id or ""),
                 str(my_member_id or ""), sid, str(intent or ""),
                 str(other_lines or ""), 1 if want_image else 0, ts, ts),
            )
        return True

    def claim_puppet_think_task(self, request_id: str, bot_id: str) -> bool:
        """傀儡领单：仅把 bot_id 等于自己的 pending 行标成 running（原子 CAS）。"""
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE puppet_think_task SET status = 'running', updated_at = ?"
                " WHERE request_id = ? AND bot_id = ? AND status = 'pending'",
                (time.time(), request_id, bot_id),
            )
            return bool(cur.rowcount)

    def get_puppet_think_task(self, request_id: str) -> Optional[Dict[str, Any]]:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM puppet_think_task WHERE request_id = ?", (request_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def finish_puppet_think_task(
        self, request_id: str, text: str, image_history_id: str = "",
    ) -> bool:
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE puppet_think_task SET status = 'done', text = ?,"
                " image_history_id = ?, error = '',"
                " updated_at = ? WHERE request_id = ? AND status IN ('running', 'pending')",
                (str(text or ""), str(image_history_id or ""), time.time(), request_id),
            )
            return bool(cur.rowcount)

    def fail_puppet_think_task(self, request_id: str, error: str) -> bool:
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE puppet_think_task SET status = 'failed', error = ?,"
                " updated_at = ? WHERE request_id = ? AND status IN ('running', 'pending')",
                (str(error or "")[:500], time.time(), request_id),
            )
            return bool(cur.rowcount)

    def cancel_puppet_think_task(self, request_id: str) -> bool:
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE puppet_think_task SET status = 'cancelled', updated_at = ?"
                " WHERE request_id = ? AND status IN ('running', 'pending')",
                (time.time(), request_id),
            )
            return bool(cur.rowcount)

    def next_pending_puppet_think(self, bot_id: str, limit: int = 5) -> List[Dict[str, Any]]:
        """傀儡 worker 领单：只查 bot_id 等于自己的 pending 行（不 CAS，CAS 在 claim）。"""
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM puppet_think_task WHERE bot_id = ? AND status = 'pending'"
                " ORDER BY created_at ASC LIMIT ?",
                (str(bot_id or ""), max(1, int(limit))),
            ).fetchall()
        return [dict(r) for r in rows]

    def has_inflight_puppet_think(self, room_id: str) -> bool:
        """该聊天流有无任一在途想话任务（任一傀儡）——submit_* 的后端校验用。"""
        with self.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM puppet_think_task WHERE room_id = ?"
                " AND status IN ('pending', 'running') LIMIT 1",
                (str(room_id or ""),),
            ).fetchone()
        return bool(row)

    def expire_stale_puppet_think(self, timeout_sec: float = 300.0) -> int:
        """超时作废（防僵死行把发送永久卡住）。"""
        cutoff = time.time() - max(1.0, float(timeout_sec))
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE puppet_think_task SET status = 'cancelled', updated_at = ?"
                " WHERE status IN ('pending', 'running') AND created_at < ?",
                (time.time(), cutoff),
            )
            return int(cur.rowcount or 0)

    def bot_inflight_line_in_room(self, target_bot_id: str, room_id: str) -> bool:
        """这个 Bot 在该房间里**有没有还没进终态的台词单**（= 它本轮是不是要说话）。

        ★ 2026-12-06「只读不回」：静默者（未勾选 / 沉默落选）要**只读不回**——
        判定口径就是这一条：有台词单在途 ⇒ 要说话（先看单照常递，阀门照常开）；
        没有 ⇒ 静默者，消息照常投进它的聊天流，但 worker 走三道闸保证它不开口。
        ⚠️ 只看 ``turn_id != ''``：旁听单/看全单/种子单/指令单都不算「要说话」。
        """
        bid = str(target_bot_id or "")
        rid = str(room_id or "")
        if not bid or not rid:
            return False
        with self.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM delivery WHERE target_bot_id = ? AND room_id = ?"
                " AND state IN (?, ?) AND turn_id != '' LIMIT 1",
                (bid, rid, DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchone()
        return bool(row)

    def cancel_pending_peer_delivery(self, delivery_id: str, target_bot_id: str) -> bool:
        """只收口目标 Bot 的旧版 peer 待发单，不动真实台词或其他 Bot。"""
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE delivery SET state = ? WHERE delivery_id = ? AND target_bot_id = ?"
                " AND state = ? AND (sender_account LIKE 'peer.%' OR substr(delivery_id,1,5) = 'peer_')",
                (DELIVERY_CANCELLED, delivery_id, target_bot_id, DELIVERY_PENDING),
            )
            return bool(cur.rowcount)

    def mark_wave_answered(self, turn_id: str, wave: int, target_bot_id: str) -> int:
        """把这个 Bot 在（本轮 × 本波）里**其余还没收口的投递**一起标 collected。

        ⚠️ **为什么需要**（实测 2026-11-26：串行阵型每过一个波次**固定白等 150 秒**）：
        波次门控要求上一波**每一条**投递都 collected/timeout 才放行，
        但 Bot 对一轮多句台词通常**只回一次** —— 没被单独回复的那几条
        只能干等 150 秒超时兜底 ⇒ 后一波固定慢 2.5 分钟
        （实测：小樱 15:56:22 就回了，雏田 15:58:33 才领到单）。
        ⇒ 语义修正：「这一波说完了」= 「这一波里每个 Bot 都开过口」，
          不是「每条台词各有一条回复」—— 这个 Bot 的回复既然配对到了
          它这一波的单，它这一波其余的单一起收口。
        ⚠️ 只动**本 Bot 自己**的单（同波其它 Bot 还得各自开口/各自超时）。
        """
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE delivery SET state = ?, collected_at = ?"
                " WHERE turn_id = ? AND wave = ? AND target_bot_id = ? AND state = ?",
                (DELIVERY_COLLECTED, _now(), str(turn_id), int(wave), target_bot_id,
                 DELIVERY_DELIVERED),
            )
            return int(cur.rowcount or 0)

    def mark_timeout(self, delivery_id: str) -> None:
        """超时：点名了却没开口。**只记状态，不产消息行**（FR-09：沉默不进时间线）。"""
        with self.write() as conn:
            conn.execute(
                "UPDATE delivery SET state = ? WHERE delivery_id = ? AND state IN (?, ?)",
                (DELIVERY_TIMEOUT, delivery_id, DELIVERY_PENDING, DELIVERY_DELIVERED),
            )

    def timeout_stale_room_deliveries(
        self, target_bot_id: str, timeout_seconds: float
    ) -> List[Dict[str, Any]]:
        """群聊「单个 Bot 回复等待上限」保险丝（2026-12-21 用户拍板恢复）。

        口径（用户原话）：**单个 Bot 各自计时**；群聊中只要有一个 Bot 到点还没回，
        就把**这一幕整幕收口**——不留僵尸在途单，返回剧情残缺提示，
        但**不做自动处理**（不自动「回到此处」），由用户手动重试。

        实现分两步（都在一个写事务里）：
        1. 找本 Bot 的群聊在途单里**递出超时**的（``group_id <> ''`` 排除私聊，
           ``delivered_at <= cutoff`` 或老数据退回 ``created_at``），取它们的
           ``segment_id``（幕）——这就是「哪个 Bot 超时了」的判定。
        2. 把这些幕下**所有 Bot** 的在途单（pending/delivered）一次性标 ``timeout``
           ⇒ 整幕收口、波次门控不再卡死、没有僵尸单；迟到回复仍按
           ``recent_collect_targets`` 宽限期补采（不制造孤儿）。

        只记状态、**不产消息行**（沉默不进时间线，FR-09）；提示由前端按
        「expected 有人没回」判定后给（groupAbortNote）。

        返回被收口的单（含 room_id / segment_id / target_bot_id），供日志统计。
        """
        try:
            seconds = max(1.0, float(timeout_seconds))
        except (TypeError, ValueError):
            seconds = 180.0
        cutoff_text = _now_minus(seconds)
        stale_sql = (
            "SELECT segment_id, room_id FROM delivery"
            " WHERE group_id <> '' AND segment_id <> ''"
            " AND target_bot_id = ?"
            # ★ 2027-01-02 群聊体检 G-05：旁听单/只读单没有「等待回复」语义，
            #   不能当台词单超时（否则正常幕 180s 后误报「群聊超时·整幕收口」）。
            " AND delivery_id NOT GLOB '*_listen[0-9]*'"
            " AND delivery_id NOT GLOB 'see_*'"
            " AND ((state = ? AND delivered_at != '' AND delivered_at <= ?)"
            "      OR (delivered_at = '' AND created_at != '' AND created_at <= ?))"
        )
        stale_params = (str(target_bot_id), DELIVERY_DELIVERED, cutoff_text, cutoff_text)
        # 2026-12-26：先只读预检 —— 没有超时的单就别白拿一次**跨进程写锁**；
        #   有候选再进写事务并按同一条件重查（预检与写入之间的竞态由重查兜住）。
        with self.read() as conn:
            probe = conn.execute(stale_sql + " LIMIT 1", stale_params).fetchone()
        if not probe:
            return []
        with self.write() as conn:
            # 1) 本 Bot 递出超时的群聊单 → 命中的幕
            stale_rows = conn.execute(stale_sql, stale_params).fetchall()
            segments = sorted({str(r["segment_id"]) for r in stale_rows if r["segment_id"]})
            if not segments:
                return []
            # 2) 这些幕下所有 Bot 的在途单一次性收口（不留僵尸）
            marks = ",".join("?" for _ in segments)
            rows = conn.execute(
                f"SELECT delivery_id, room_id, segment_id, target_bot_id FROM delivery"
                f" WHERE segment_id IN ({marks}) AND state IN (?, ?)",
                (*segments, DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchall()
            stale: List[Dict[str, Any]] = [dict(r) for r in rows]
            if stale:
                ids = ",".join("?" for _ in stale)
                conn.execute(
                    f"UPDATE delivery SET state = ?, collected_at = ?"
                    f" WHERE delivery_id IN ({ids}) AND state IN (?, ?)",
                    (DELIVERY_TIMEOUT, _now(),
                     *[str(r["delivery_id"]) for r in stale],
                     DELIVERY_PENDING, DELIVERY_DELIVERED),
                )
            # 3) 这些幕对应的轮次也标 timeout（整幕结束，波次门控彻底放行）
            conn.execute(
                f"UPDATE turn SET state = 'timeout' WHERE segment_id IN ({marks})"
                f" AND state = 'open'",
                (*segments,),
            )
            return stale

    def timeout_stale_private_deliveries(
        self, timeout_seconds: float, notice_text: str = ""
    ) -> List[Dict[str, Any]]:
        """私聊超过 ``timeout_seconds`` 仍无回复 ⇒ 收口在途并写一条友好提示。

        ★ 2026-12-16：用户拍板“失败可以重试，但整轮不得超过配置的总上限”。
        这里只认**私聊投递**（排除时光机命令和回投单），用 ``baseline_ts`` 精确计时；
        老数据没有 baseline 时退回 ``created_at``。收口后 ``inflight_turns_by_flow``
        不再看到这张单 ⇒ 前端“等待中”/发送按钮自动恢复。

        迟到回复仍按 ``recent_collect_targets`` 的宽限期补采（不制造孤儿），
        但**不再占用在途状态**。提示行按 message_id 去重，重复巡检不会刷屏。
        """
        try:
            seconds = max(1.0, float(timeout_seconds))
        except (TypeError, ValueError):
            seconds = 180.0
        cutoff = time.time() - seconds
        cutoff_text = _now_minus(seconds)
        with self.write() as conn:
            rows = conn.execute(
                "SELECT delivery_id, room_id, segment_id, sender_member_id,"
                " baseline_ts, created_at FROM delivery"
                " WHERE group_id = '' AND room_id LIKE 'private_%'"
                " AND segment_id <> ''"   # 内部时钟命令没有 segment_id，不该被当成用户消息收口
                " AND state IN (?, ?)"
                " AND (baseline_ts > 0 AND baseline_ts <= ?"
                "      OR baseline_ts <= 0 AND created_at <= ?)"
                " AND delivery_id NOT LIKE 'tlbot_%'"
                " AND delivery_id NOT LIKE '%\\_back' ESCAPE '\\'",
                (DELIVERY_PENDING, DELIVERY_DELIVERED,
                 float(cutoff), cutoff_text),
            ).fetchall()
            stale: List[Dict[str, Any]] = [dict(row) for row in rows]
            for row in stale:
                did = str(row["delivery_id"])
                conn.execute(
                    "UPDATE delivery SET state = ?, collected_at = ?"
                    " WHERE delivery_id = ? AND state IN (?, ?)",
                    (DELIVERY_TIMEOUT, _now(), did, DELIVERY_PENDING, DELIVERY_DELIVERED),
                )
                notice = str(notice_text or "").strip()
                if notice:
                    conn.execute(
                        "INSERT OR IGNORE INTO message(message_id, segment_id, room_id,"
                        " speaker_member_id, speaker_name, kind, content, quote, emoji_data,"
                        " created_at, voided) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                        (
                            f"timeout_{did}", str(row["segment_id"] or ""),
                            str(row["room_id"] or ""), "system", "聊天室提示",
                            "narrator", notice, "", "", _now(),
                        ),
                    )
        return stale

    def private_inflight_flows(self, limit: int = 200) -> List[Dict[str, Any]]:
        """中控页面恢复用：**所有目标 Bot** 的真私聊在途单。

        ★ 2026-12-16 实测补洞：私聊台词投给的是**对方 Bot**，而
        ``pending_collect_targets / pending_deliveries`` 都按 ``target_bot_id``
        只认本 Bot ⇒ 中控 bootstrap 的 ``inflight_turns`` 里根本没有这条单，
        页面重建后「等待中」消失、发送按钮提前恢复。这里跨 Bot 只看真私聊
        用户单（有 ``segment_id``），内部时钟命令、回投、peer 广播都不算。

        只给页面展示（``_inflight_turns_by_flow(strict=False)``）用；strict
        互斥判定仍按本 Bot 口径，避免把别的流的在途误当作本机「替我想」忙。
        """
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery WHERE group_id = ''"
                " AND room_id LIKE 'private_%' AND segment_id <> ''"
                " AND state IN (?, ?)"
                " AND sender_account NOT LIKE 'peer.%'"
                " AND substr(delivery_id,1,5) != 'peer_'"
                " AND delivery_id NOT LIKE 'tlbot_%'"
                " AND delivery_id NOT LIKE '%\\_back' ESCAPE '\\'"
                " ORDER BY seq DESC LIMIT ?",
                (DELIVERY_PENDING, DELIVERY_DELIVERED, int(limit)),
            ).fetchall()
        return [dict(row) for row in rows]

    def requeue_delivery(self, delivery_id: str, max_attempts: int = 3) -> bool:
        """递话失败 ⇒ **放回待办**（网关抖一下不该把这句话丢了）。

        超过 ``max_attempts`` 就不再重试 ⇒ 标超时（看得见"这句没递出去"）。
        返回 True = 已放回待办；False = 次数用尽，已标超时。
        """
        with self.write() as conn:
            row = conn.execute(
                "SELECT attempts FROM delivery WHERE delivery_id = ?", (delivery_id,)
            ).fetchone()
            if row is None:
                return False
            if int(row[0] or 0) >= max_attempts:
                conn.execute(
                    "UPDATE delivery SET state = ? WHERE delivery_id = ?",
                    (DELIVERY_TIMEOUT, delivery_id),
                )
                return False
            conn.execute(
                "UPDATE delivery SET state = ? WHERE delivery_id = ? AND state = ?",
                (DELIVERY_PENDING, delivery_id, DELIVERY_DELIVERED),
            )
            return True

    def cancel_deliveries(self, room_id: str) -> int:
        """「停止本轮」：把这个房间里**所有在途**的投递标成取消。

        ⚠️ **pending + delivered 一起取消**（2026-12-07 用户拍板）：
        已递出去、正等着她回话的那条才是真正卡住波次的那条 —— 只取消 pending
        的话，用户按了「停止本轮」那一波照样悬着（要等超时才放行），等于按钮没用。
        ⇒ 用户叫停 = 这一波作废。
        ⇒ **已经发出去的消息不收回、记忆也不抹**（跟「回到此处-抹除剧情」是两回事，
          后者才会置灰 + 删记忆）：她要是之后还是回话了，那句话已经进群了。
        ⇒ **迟到的回复照样补采**（2026-12-07 用户拍板，方案 A）：
          ``recent_collect_targets`` 现在同时认 timeout 和**已递出后被取消**的单
          ⇒ 取消后 30 分钟内回读仍盯着这条流，她那句话会如实画到页面上，
          页面与群里不再对不上（不产生孤儿）。
          「停止」只管未来（这一波作废）；要抹掉已经说出口的话用「回到此处-抹除剧情」。
        ★ 2026-12-28（方案 B，国强拍板）：**停止本轮 / 回档后到达的迟到回复不再画到页面** ——
          Collector 认出归属单已取消（或归属幕已 voided）就丢弃：不写账本、不记本轮发言、
          并把宿主 ``mai_messages`` 那一行删掉（避免宿主上下文/摘要再带上它）。
          见 ``collector.poll`` 的「丢弃迟到回复」。
        ⚠️ **回投单不取消**（2026-12-12）：``delivery_id`` 以 ``_back`` 结尾的是
          「把对方的回复送进傀儡自己的流」—— 它不属于「这一波要不要接话」，
          取消掉 = 傀儡永远听不到那句回复（用户拍板的硬需求）。
        """
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE delivery SET state = ? WHERE room_id = ? AND state IN (?, ?)"
                " AND delivery_id NOT LIKE '%\\_back' ESCAPE '\\'",
                (DELIVERY_CANCELLED, room_id, DELIVERY_PENDING, DELIVERY_DELIVERED),
            )
            return int(cur.rowcount or 0)


    # ── 各 Bot 的接入状态（自报）─────────────────────────────────────

    def set_bot_status(
        self,
        bot_id: str,
        status: str,
        *,
        name: str = "",
        detail: str = "",
        handshake_ok: Optional[bool] = None,
        style_fixed: Optional[bool] = None,
        avatar: str = "",
    ) -> None:
        """登记**本实例**的接入状态。

        ⚠️ 只写自己那一行 —— 别的 Bot 的握手要在它们自己的进程里测
        （api_key 不该跨 Bot 流通）。
        ★ R-01（2026-12-31）：字段与账本现有行完全一致时**跳过整个写事务**
        （返回 False）；存活时间由心跳打卡 `touch_bot_status` 单独刷新。
        """
        _av = str(avatar or "")
        _hs = None if handshake_ok is None else int(bool(handshake_ok))
        _sf = None if style_fixed is None else int(bool(style_fixed))
        try:
            with self.read() as conn:
                _row = conn.execute(
                    "SELECT name, status, detail, handshake_ok, style_fixed, avatar,"
                    " updated_at FROM bot_status WHERE bot_id = ?",
                    (str(bot_id),),
                ).fetchone()
            if _row is not None:
                _same = (
                    str(_row["name"] or "") == str(name)
                    and str(_row["status"] or "") == str(status)
                    and str(_row["detail"] or "") == str(detail)
                    and _row["handshake_ok"] == _hs
                    and _row["style_fixed"] == _sf
                    and (_av == "" or str(_row["avatar"] or "") == _av)
                )
                if _same:
                    # 字段没变且 updated_at 还新鲜（45s 内）⇒ 无需重复写；
                    # 过旧（如重载后首次自报）仍写一次以刷新存活时间。
                    try:
                        _ts = float(time.mktime(time.strptime(
                            str(_row["updated_at"] or ""), "%Y-%m-%d %H:%M:%S"
                        )))
                        _fresh = (time.time() - _ts) < 45.0
                    except (ValueError, TypeError, OverflowError):
                        _fresh = False
                    if _fresh:
                        return False
        except sqlite3.Error:
            pass
        with self.write() as conn:
            conn.execute(
                "INSERT INTO bot_status(bot_id, name, status, detail, handshake_ok,"
                " style_fixed, updated_at, avatar) VALUES (?,?,?,?,?,?,?,?)"
                " ON CONFLICT(bot_id) DO UPDATE SET name=excluded.name, status=excluded.status,"
                " detail=excluded.detail, handshake_ok=excluded.handshake_ok,"
                " style_fixed=excluded.style_fixed, updated_at=excluded.updated_at,"
                # ⚠️ 传空 avatar **不覆盖**已有值（本次没读到头像≠用户删了头像）
                " avatar=CASE WHEN excluded.avatar='' THEN bot_status.avatar ELSE excluded.avatar END",
                (
                    str(bot_id), str(name), str(status), str(detail),
                    _hs, _sf, _now(), _av,
                ),
            )
        return True

    # ── 故障摘要（按稳定指纹合并，带静默期/保留期/容量上限）──────────

    def report_error(self, report: Dict[str, Any]) -> bool:
        """登记一次故障观察；相同指纹只更新一行并累加次数。

        返回 True = 新故障指纹；False = 已有故障被再次观察到。
        """
        report_id = _error_fingerprint(report)
        bot_id = str(report.get("bot_id") or "")
        bot_name = str(report.get("bot_name") or "")
        created_at = _normalise_error_time(report.get("created_at"))
        error_type = str(report.get("error_type") or "")[:120]
        message = str(report.get("message") or "")[:240]
        now = _now()
        with self.write() as conn:
            is_new = conn.execute(
                "SELECT 1 FROM error_report WHERE report_id=?", (report_id,)
            ).fetchone() is None
            conn.execute(
                "INSERT INTO error_report(report_id,bot_id,bot_name,kind,status_code,"
                "provider,model,task,room_id,session_id,message,created_at,acked,"
                "last_seen,occurrence_count,error_type)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?,1,?)"
                " ON CONFLICT(report_id) DO UPDATE SET"
                " bot_name=excluded.bot_name, kind=excluded.kind,"
                " status_code=excluded.status_code, provider=excluded.provider,"
                " model=excluded.model, task=excluded.task, room_id=excluded.room_id,"
                " session_id=excluded.session_id, message=excluded.message,"
                " created_at=MIN(error_report.created_at,excluded.created_at),"
                " last_seen=MAX(error_report.last_seen,excluded.last_seen),"
                " occurrence_count=CASE WHEN error_report.last_seen < ? THEN 1"
                " ELSE error_report.occurrence_count+1 END,"
                " error_type=excluded.error_type",
                (
                    report_id, bot_id, bot_name, str(report.get("kind") or ""),
                    int(report.get("status_code") or 0),
                    str(report.get("provider") or "")[:120],
                    str(report.get("model") or "")[:120],
                    str(report.get("task") or "")[:120],
                    str(report.get("room_id") or "")[:200],
                    str(report.get("session_id") or "")[:120],
                    message, created_at, now, error_type,
                    _error_time_minus(ERROR_NOTICE_QUIET_SECONDS, now),
                ),
            )
            self._prune_error_reports_conn(conn, now)
        return is_new

    @staticmethod
    def _prune_error_reports_conn(conn: sqlite3.Connection, now: str) -> int:
        """仅保留 14 天摘要，最多 200 行；超额旧摘要折叠进一条溢出摘要。"""
        cutoff = _error_time_minus(ERROR_NOTICE_RETENTION_SECONDS, now)
        removed = int(conn.execute(
            "DELETE FROM error_report WHERE COALESCE(NULLIF(last_seen,''),created_at) < ?",
            (cutoff,),
        ).rowcount or 0)
        keep_limit = max(1, ERROR_NOTICE_MAX_ROWS - 1)
        dropped = conn.execute(
            "SELECT COUNT(*) AS groups_n,COALESCE(SUM(occurrence_count),0) AS events_n,"
            "MIN(created_at) AS first_at,MAX(last_seen) AS last_at"
            " FROM error_report WHERE report_id != ? AND report_id NOT IN ("
            " SELECT report_id FROM error_report WHERE report_id != ?"
            " ORDER BY last_seen DESC,report_id DESC LIMIT ?) ",
            (ERROR_NOTICE_OVERFLOW_ID, ERROR_NOTICE_OVERFLOW_ID, keep_limit),
        ).fetchone()
        dropped_groups = int(dropped["groups_n"] or 0)
        if dropped_groups:
            overflow = conn.execute(
                "SELECT created_at,last_seen,occurrence_count FROM error_report WHERE report_id=?",
                (ERROR_NOTICE_OVERFLOW_ID,),
            ).fetchone()
            overflow_count = int(dropped["events_n"] or 0) + (
                int(overflow["occurrence_count"] or 0) if overflow else 0
            )
            first_at = str(dropped["first_at"] or now)
            last_at = str(dropped["last_at"] or now)
            if overflow:
                first_at = min(first_at, str(overflow["created_at"] or first_at))
                last_at = max(last_at, str(overflow["last_seen"] or last_at))
            conn.execute(
                "DELETE FROM error_report WHERE report_id != ? AND report_id NOT IN ("
                " SELECT report_id FROM error_report WHERE report_id != ?"
                " ORDER BY last_seen DESC,report_id DESC LIMIT ?)",
                (ERROR_NOTICE_OVERFLOW_ID, ERROR_NOTICE_OVERFLOW_ID, keep_limit),
            )
            conn.execute(
                "INSERT INTO error_report(report_id,bot_id,bot_name,kind,status_code,"
                "provider,model,task,room_id,session_id,message,created_at,acked,"
                "last_seen,occurrence_count,error_type)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)"
                " ON CONFLICT(report_id) DO UPDATE SET"
                " created_at=excluded.created_at,last_seen=excluded.last_seen,"
                " occurrence_count=excluded.occurrence_count,message=excluded.message",
                (
                    ERROR_NOTICE_OVERFLOW_ID, "*", "多个 Bot", "overflow", 0, "", "", "", "", "",
                    f"故障摘要超过 {ERROR_NOTICE_MAX_ROWS} 条容量上限；较旧摘要已合并。累计事件 {overflow_count} 次。",
                    first_at, last_at, overflow_count, "",
                ),
            )
            removed += dropped_groups
        return removed

    def prune_error_reports(self, now: Optional[str] = None) -> int:
        """清理过期故障摘要并执行全局容量上限；可由启动/定时任务调用。"""
        if self._conn is None:
            return 0
        with self.write() as conn:
            return self._prune_error_reports_conn(conn, _normalise_error_time(now or _now()))

    def list_errors(self, limit: int = 5, active_within_seconds: float = ERROR_NOTICE_QUIET_SECONDS,
                    now: Optional[str] = None) -> List[Dict[str, Any]]:
        """只列最近仍在复现的故障摘要；沉寂超过窗口的不会占据标题提示。"""
        cutoff = _error_time_minus(active_within_seconds, now or _now())
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM error_report WHERE last_seen >= ?"
                " ORDER BY last_seen DESC,report_id DESC LIMIT ?",
                (cutoff, int(limit)),
            ).fetchall()
        # ⚠️ 历史遗留屏蔽（2026-11-30）：`forget_failed` / task=彻底遗忘 的那条
        #    TypeError 报告是**已修复 bug 的一次性残留**（同步函数错加 await），
        #    不再复现。账本里旧行没法从沙箱删（宿主活库写会 disk I/O error），
        #    ⇒ 读取时过滤掉，避免通知栏一直挂着误导用户。其它错误照常显示。
        stale = [dict(r) for r in rows if not (
            str(r["kind"] or "") == "forget_failed"
            and str(r["task"] or "") == "彻底遗忘"
            and "await" in str(r["message"] or "")
        )]
        return stale

    def find_member_by_bot_id(self, bot_id: str) -> str:
        """按 bot_id 找成员 id（回读时认人用）。

        ⚠️ 成员的 member_id **不一定是** ``bot_<bot_id>`` ——
        匹配到已有成员时会**保留原来的 member_id**（如壳阶段的 ``bot_hinata``），
        所以必须反查，不能自己拼。
        """
        if not bot_id:
            return ""
        with self.read() as conn:
            row = conn.execute(
                "SELECT member_id FROM member WHERE bot_id = ? LIMIT 1", (bot_id,)
            ).fetchone()
        return str(row[0]) if row else ""

    # ── 回读协作（S6）─────────────────────────────────────────────────

    def find_delivery_segment(
        self, target_bot_id: str, room_id: str, reply_at: str = ""
    ) -> str:
        """找「这条回复回应的是哪一次投递」。

        ⚠️ **按时间配对**，不能只取"最近一条"——
        否则一轮里所有回复都会堆到最后一段（实测踩过）。
        规则：取**投递时刻不晚于回复时刻**的那次投递里最近的一个
        ⇒ 一句话对上一次递话，天然对齐。

        ⚠️ 这里**不按 collected 过滤**：一个 Bot 可能对同一次投递回好几条
        （文本 + 表情包），第二条也要挂到同一段。
        """
        sql = (
            "SELECT segment_id FROM delivery"
            " WHERE target_bot_id = ? AND room_id = ?"
            " AND sender_account NOT LIKE 'peer.%'"
            " AND substr(delivery_id,1,5) != 'peer_'"
        )
        params: List[Any] = [target_bot_id, room_id]
        if reply_at:
            sql += " AND created_at <= ?"
            params.append(str(reply_at))
        sql += " ORDER BY created_at DESC, seq DESC LIMIT 1"
        with self.read() as conn:
            row = conn.execute(sql, params).fetchone()
        return str(row[0]) if row else ""

    def find_recent_reply_id_for_voice(
        self, room_id: str, content: str, within_seconds: float = 300.0
    ) -> Optional[str]:
        """找房间里**最近几分钟内**还没挂语音的同文回复行（TTS 同文语音挂靠用）。

        TTS 语音消息与同轮文本回复同文（include_text=true）⇒ 语音不必新开
        重复气泡，挂到刚收的同文回复上即可。只认 ``within_seconds`` 内的行：
        更早的同文是新一轮的正常重复，不能被挂上旧音频。找不到返回 None。
        """
        content = str(content or "").strip()
        if not room_id or not content:
            return None
        cutoff = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(time.time() - float(within_seconds))
        )
        with self.read() as conn:
            row = conn.execute(
                "SELECT message_id FROM message"
                " WHERE room_id = ? AND content = ? AND kind = 'reply'"
                " AND (voice_id IS NULL OR voice_id = '') AND created_at >= ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (str(room_id), content, cutoff),
            ).fetchone()
        return str(row["message_id"]) if row else None

    def find_twin_text_reply(self, room_id: str, content: str, created_at: str) -> Optional[str]:
        """找「同文、**同一秒**、还没挂语音」的回复行 —— 语音双胞胎的**修复用**匹配。

        与 :meth:`find_recent_reply_id_for_voice` 的区别：不带时间窗，改按
        ``created_at`` 精确匹配同一秒。仅用于「语音那条已先写成行、文本那条
        后到/漏采」的**补挂**场景（2026-12-01 实测：语音被漏采到 300s 窗过期，
        再扫到时 300s 窗口已失效 ⇒ 补挂不到文本行）。同一秒 + 同文 + 无语音
        是极强的锁定，不会跨轮次误挂（隔几十秒再说同一句是新一轮，秒级不同）。
        """
        content = str(content or "").strip()
        if not room_id or not content or not created_at:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT message_id FROM message"
                " WHERE room_id = ? AND content = ? AND kind = 'reply'"
                " AND (voice_id IS NULL OR voice_id = '') AND created_at = ?"
                " ORDER BY rowid LIMIT 1",
                (str(room_id), content, str(created_at)),
            ).fetchone()
        return str(row["message_id"]) if row else None

    def find_recent_reply_id_by_content(
        self, room_id: str, content: str, within_seconds: float = 60.0,
        reference_time: Optional[str] = None,
    ) -> Optional[str]:
        """找房间里**极短时间内同正文**的回复行（TTS 一条回复拆两条消息的去重）。

        宿主把一次 TTS 回复拆成文本 + 语音两条消息，message_id 不同但正文和
        时间戳相同。采集器先看到哪条不定 ⇒ 不去重就会留下两个气泡、甚至
        同一个 voice_id 挂到两行（2026-11-30 用户实测）。
        只认 ``within_seconds`` 内的行：隔几十秒再说同一句是正常复述，不能合并。

        ⚠️ **reference_time（2026-12-02）**：与同图去重同类的 bug —— 基准必须是
        消息自身时刻，不能用 wall clock，否则补采历史消息时窗口整体偏移、
        漏判同文双胞胎。传入后改用「消息时刻 ± within_seconds」对称窗口。
        不传则沿用旧行为（兼容旧调用）。
        """
        content = str(content or "").strip()
        if not room_id or not content:
            return None
        if reference_time:
            try:
                _base = time.mktime(time.strptime(str(reference_time), "%Y-%m-%d %H:%M:%S"))
            except (TypeError, ValueError):
                _base = time.time()
        else:
            _base = time.time()
        cutoff = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(_base - float(within_seconds))
        )
        upper = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(_base + float(within_seconds))
        )
        with self.read() as conn:
            row = conn.execute(
                "SELECT message_id FROM message"
                " WHERE room_id = ? AND content = ? AND kind = 'reply'"
                " AND created_at >= ? AND created_at <= ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (str(room_id), content, cutoff, upper),
            ).fetchone()
        return str(row["message_id"]) if row else None

    def reply_quote_candidates(self, target_bot_id: str, room_id: str, limit: int = 20) -> List[str]:
        """这个 Bot 在这个房间里**可能被引用**的原文候选（剥回复引用壳用）。

        ⚠️ 陷阱 27：回复消息的 ``processed_plain_text`` = 被引原文 + 空格 + 新正文
        ⇒ 拿「她最近的投递正文（台词/接力前缀）+ 房间最近的消息正文」做
        **最长前缀匹配**的候选，匹配上就剥掉，聊天室只显示她的新正文。
        """
        out: List[str] = []
        with self.read() as conn:
            rows = conn.execute(
                "SELECT content FROM delivery WHERE target_bot_id = ? AND room_id = ?"
                " ORDER BY seq DESC LIMIT ?",
                (target_bot_id, room_id, int(limit)),
            ).fetchall()
            out.extend(str(r["content"] or "") for r in rows)
            rows = conn.execute(
                "SELECT content FROM message WHERE room_id = ?"
                " ORDER BY created_at DESC LIMIT ?",
                (room_id, int(limit)),
            ).fetchall()
            out.extend(str(r["content"] or "") for r in rows)
        seen: set = set()
        uniq: List[str] = []
        for c in sorted(out, key=len, reverse=True):
            if c and c not in seen:
                seen.add(c)
                uniq.append(c)
        return uniq

    def find_delivery_for_reply(
        self, target_bot_id: str, room_id: str, reply_at: str = ""
    ) -> Optional[Dict[str, Any]]:
        """找「这条回复回应的是哪一次投递」的**完整任务**（含 turn_id / wave）。

        ⚠️ 规则与 :meth:`find_delivery_segment` **完全一致**（按时间配对），
        只是多返回 turn_id / wave —— S8 的接力与波次门控要用。
        """
        sql = (
            "SELECT * FROM delivery"
            " WHERE target_bot_id = ? AND room_id = ?"
            " AND sender_account NOT LIKE 'peer.%'"
            " AND substr(delivery_id,1,5) != 'peer_'"
        )
        params: List[Any] = [target_bot_id, room_id]
        if reply_at:
            sql += " AND created_at <= ?"
            params.append(str(reply_at))
        # ⚠️ 2026-12-07：**台词单优先**（turn_id 非空的才算「会引发开口的单」）。
        #    群聊时光机会给同一个 Bot 同时派**两条同源单**：旁白台词单（turn_id 非空）
        #    + /mktl 命令单（turn_id 为空），两条的 created_at **完全相同**。
        #    原来只按 created_at/seq 取最新 ⇒ seq 更大的命令单赢了 ⇒ 回复被挂到
        #    命令单上 ⇒ 收口那步（turn_id 非空才调）整个跳过 ⇒ 台词单一直悬着 ⇒
        #    波次门控白等 150 秒超时才放行下一波（实测 2026-12-07 第 9 幕：
        #    小樱 18:01:53 就回了，雏田 18:04:15 才领到单，隔了 2 分 30 秒）。
        #    ⇒ 台词单优先；一条台词单都没有时才回退到命令单（/mktl hi 这类）。
        sql += (
            " ORDER BY (COALESCE(turn_id,'') != '') DESC,"
            " created_at DESC, seq DESC LIMIT 1"
        )
        with self.read() as conn:
            row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    # ★ 2026-12-06「一条通道」改造：**接力塞正文已彻底删除**。
    #   用户拍板：接力是旧方案（当时还没意识到「Bot 应该在彼此的聊天流里互相看见」），
    #   与新的「把对方的话作为一条独立发言投进她的聊天流」撞车 —— 同一句话被听两遍
    #   = 给 Bot 制造噪音。⇒ 统一只走「独立发言进聊天流」这一条通道。
    #   原 ``relay_reply_to_later_waves`` / ``_clean_relay_text`` 连同正则一并删除，
    #   不留半截代码让人再接回去。

    # ---- 本轮发言记录（2026-12-06「先看后答 / 静默者看全」的唯一依据）----

    def record_turn_reply(
        self,
        *,
        message_id: str,
        turn_id: str,
        room_id: str,
        wave: int,
        bot_id: str,
        member_id: str,
        nickname: str,
        content: str,
        created_at: str,
    ) -> bool:
        """记一条「本轮某一波某人说了什么」（幂等；返回是否新写入）。

        ⚠️ 同一 message_id 重复 poll 只记一次 ⇒ 不会重复投「先看单」。
        """
        mid = str(message_id or "")
        tid = str(turn_id or "")
        if not mid or not tid:
            return False
        reply_ts = self._clock_timestamp(created_at)
        with self.write() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO turn_reply"
                " (message_id, turn_id, room_id, wave, bot_id, member_id, nickname,"
                "  content, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mid, tid, str(room_id or ""), int(wave or 0), str(bot_id or ""),
                    str(member_id or ""), str(nickname or ""), str(content or ""),
                    str(created_at or ""),
                ),
            )
            inserted = cur.rowcount > 0
            if not inserted or reply_ts <= 0:
                return inserted
            turn = conn.execute(
                "SELECT formation, clock_anchor_real, clock_anchor_story, clock_scope_json"
                " FROM turn WHERE turn_id = ?", (tid,)
            ).fetchone()
            if not turn:
                return inserted
            scope_ids = self._clock_scope_ids(turn["clock_scope_json"])
            anchor_real = float(turn["clock_anchor_real"] or 0.0)
            anchor_story = float(turn["clock_anchor_story"] or 0.0)
            if not scope_ids or anchor_real <= 0 or anchor_story <= 0:
                return inserted
            marks = ",".join("?" for _ in scope_ids)
            clock_rows = conn.execute(
                f"SELECT bot_id, locked, story_cursor_ts FROM timeline_clock WHERE bot_id IN ({marks})",
                scope_ids,
            ).fetchall()
            if len(clock_rows) != len(scope_ids):
                return inserted
            reply_story_ts = anchor_story + max(0.0, reply_ts - anchor_real)
            conn.execute(
                "UPDATE message SET story_offset_sec = ? WHERE message_id = ?",
                (reply_story_ts - reply_ts, mid),
            )
            if any(not bool(r["locked"]) for r in clock_rows):
                return inserted
            reply_rows = conn.execute(
                "SELECT wave, created_at FROM turn_reply WHERE turn_id = ?",
                (tid,),
            ).fetchall()
            if not reply_rows:
                return inserted
            if str(turn["formation"] or "") == "composite":
                last_wave = max(int(r["wave"] or 0) for r in reply_rows)
                reply_rows = [r for r in reply_rows if int(r["wave"] or 0) == last_wave]
            latest_reply = max(
                (self._clock_timestamp(r["created_at"]) for r in reply_rows),
                default=0.0,
            )
            if latest_reply <= 0:
                return inserted
            target = anchor_story + max(0.0, latest_reply - anchor_real)
            target = max(target, *(float(r["story_cursor_ts"] or 0.0) for r in clock_rows))
            conn.execute(
                f"UPDATE timeline_clock SET story_cursor_ts = ?, offset_sec = ?,"
                f" revision = revision + 1, updated_at = ? WHERE bot_id IN ({marks}) AND locked = 1",
                [target, target - time.time(), _now(), *scope_ids],
            )
            return inserted

    def prior_wave_replies(self, turn_id: str, before_wave: int) -> List[Dict[str, Any]]:
        """本轮里**排在我前面那些波次**已经说完的发言（按波次、时刻升序）。

        这是「先看后答」的内容来源：后答的 Bot 开口之前，必须先把这些发言
        作为**独立消息**投进她的聊天流。
        """
        tid = str(turn_id or "")
        if not tid:
            return []
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM turn_reply WHERE turn_id = ? AND wave < ?"
                " ORDER BY wave ASC, created_at ASC, message_id ASC",
                (tid, int(before_wave or 0)),
            ).fetchall()
        return [dict(r) for r in rows]

    def turn_replies(self, turn_id: str) -> List[Dict[str, Any]]:
        """本轮**全部**发言（按波次、时刻升序）—— 静默者「等大家说完再看」用。"""
        tid = str(turn_id or "")
        if not tid:
            return []
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM turn_reply WHERE turn_id = ?"
                " ORDER BY wave ASC, created_at ASC, message_id ASC",
                (tid,),
            ).fetchall()
        return [dict(r) for r in rows]

    def open_turns_of_room(self, room_id: str) -> List[Dict[str, Any]]:
        """该房间里**还没收口**的轮次（state = open）。"""
        rid = str(room_id or "")
        if not rid:
            return []
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM turn WHERE room_id = ? AND state = 'open'"
                " ORDER BY created_at ASC",
                (rid,),
            ).fetchall()
        return [dict(r) for r in rows]

    def turn_all_settled(self, turn_id: str) -> bool:
        """本轮的台词单是否**全部进了终态**（collected / timeout / 取消）。

        ⚠️ 本轮一条台词单都没有 ⇒ 不算收口（返回 False）—— 空轮不该触发「看全」。
        """
        tid = str(turn_id or "")
        if not tid:
            return False
        with self.read() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS total,"
                " SUM(CASE WHEN state IN (?, ?, ?) THEN 1 ELSE 0 END) AS settled"
                " FROM delivery WHERE turn_id = ?",
                (DELIVERY_COLLECTED, DELIVERY_TIMEOUT, DELIVERY_CANCELLED, tid),
            ).fetchone()
        if not row:
            return False
        total = int(row["total"] or 0)
        settled = int(row["settled"] or 0)
        return total > 0 and settled >= total

    def mark_turn_done(self, turn_id: str) -> bool:
        """把轮次标成 done（幂等）。返回是否是**这次**标的（保证「看全」只投一次）。"""
        tid = str(turn_id or "")
        if not tid:
            return False
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE turn SET state = 'done' WHERE turn_id = ? AND state = 'open'",
                (tid,),
            )
            return cur.rowcount > 0

    def turn_speaker_bot_ids(self, turn_id: str) -> List[str]:
        """本轮**有台词单**的 Bot（它们不是静默者）。"""
        tid = str(turn_id or "")
        if not tid:
            return []
        with self.read() as conn:
            rows = conn.execute(
                "SELECT DISTINCT target_bot_id FROM delivery WHERE turn_id = ?",
                (tid,),
            ).fetchall()
        return [str(r[0]) for r in rows if r[0]]

    def later_wave_bot_ids(self, turn_id: str, after_wave: int) -> List[str]:
        """本轮里**排在我后面波次**、台词单还没进终态的 Bot（先看单要投给它们）。"""
        tid = str(turn_id or "")
        if not tid:
            return []
        with self.read() as conn:
            rows = conn.execute(
                "SELECT DISTINCT target_bot_id FROM delivery"
                " WHERE turn_id = ? AND wave > ? AND state IN (?, ?)",
                (tid, int(after_wave or 0), DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchall()
        return [str(r[0]) for r in rows if r[0]]

    def delivery_exists(self, delivery_id: str) -> bool:
        """这条投递单是否已经建过（幂等判据）。"""
        did = str(delivery_id or "")
        if not did:
            return False
        with self.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM delivery WHERE delivery_id = ?", (did,)
            ).fetchone()
        return bool(row)

    def pending_see_deliveries(
        self, target_bot_id: str, room_id: str = ""
    ) -> List[Dict[str, Any]]:
        """派给我的、还没递出的「先看单 / 看全单」（delivery_id 以 ``see_`` 开头）。

        worker 递台词单**之前**必须先把它们递完 —— 这就是「先看后答」。
        """
        bid = str(target_bot_id or "")
        if not bid:
            return []
        # ⚠️ 用 substr 而不是 LIKE + ESCAPE：SQLite 对 ESCAPE 表达式挑版本，
        #    而「前 4 个字符是不是 see_」用 substr 判最直接、零歧义。
        # ★ 2027-01-02 群聊体检 G-01：接话者的「其余台词行」是 `_listen...` 旁听单，
        #   它们也必须和先看单一起在台词单**之前**递出（否则 Bot 只看第一行就回复）。
        sql = (
            "SELECT * FROM delivery WHERE target_bot_id = ? AND state = ?"
            " AND (substr(delivery_id, 1, 4) = 'see_'"
            "      OR delivery_id GLOB '*_listen[0-9]*')"
        )
        params: List[Any] = [bid, DELIVERY_PENDING]
        if room_id:
            sql += " AND room_id = ?"
            params.append(str(room_id))
        sql += " ORDER BY seq ASC"
        with self.read() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def room_inflight_deliveries(self, room_id: str) -> List[Dict[str, Any]]:
        """该房间里**还没进终态**的投递单（「回到此处」的前置校验用）。

        ⚠️ 有在途单就拒绝执行：否则时间线已经回退，Bot 还会把灰掉那一幕的
        台词说出来（要等 150 秒超时才收口）。

        ★ 2026-12-06 用户拍板：**只读单 / 静默回退命令单不算在途**
        （见 :data:`_INFLIGHT_EXEMPT_RES`）—— 它们不期待回复、永远不会让她开口，
        却会停在 ``delivered`` 熬满 150 秒超时，把「回到此处」白白锁死
        （含「回到此处」自己投的 sback 命令单 ⇒ 自锁）。
        ⚠️ **旁白单与台词单照旧算在途**（保护一点不放松）。
        """
        rid = str(room_id or "")
        if not rid:
            return []
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery WHERE room_id = ? AND state IN (?, ?)"
                " ORDER BY seq ASC",
                (rid, DELIVERY_PENDING, DELIVERY_DELIVERED),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            row = dict(r)
            did = str(row.get("delivery_id") or "")
            if any(rx.search(did) for rx in _INFLIGHT_EXEMPT_RES):
                continue        # 只读单 / 静默回退命令单：不会让她开口，不算在途
            out.append(row)
        return out

    def ensure_open_segment(self, room_id: str, story_offset_sec: Optional[float] = None) -> str:
        """给「没有对应投递的回复」开一个兜底段（历史消息、旁白等）。

        ⚠️ 兜底段也走正常的时间线渲染 ⇒ 用户至少能看到"她说过什么"，
        而不是回复凭空消失。
        """
        with self.read() as conn:
            row = conn.execute(
                "SELECT segment_id FROM segment WHERE room_id = ? AND kind = 'loose'"
                " ORDER BY seq DESC LIMIT 1", (room_id,)
            ).fetchone()
        if row:
            return str(row[0])
        seq = self.next_segment_seq(room_id)
        segment_id = f"seg_loose_{room_id}_{seq}"
        with self.write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO segment(segment_id, room_id, seq, kind, created_at, voided, story_offset_sec)"
                " VALUES (?,?,?,'loose',?,0,?)",
                (segment_id, room_id, seq, _now(), story_offset_sec),
            )
        return segment_id

    def pending_collect_targets(self, target_bot_id: str) -> List[Dict[str, Any]]:
        """我这边「已递出但还没收完」的投递任务。

        ⚠️ **回读只在有这些任务时才做** ——
        没有投递就不可能有新回复 ⇒ 不必去读群流。
        这把「插件→宿主」的 RPC 量降了约九成 ⇒ 组件调用与回读撞同一条 IPC 通道
        的概率大幅下降（实测：回读每 5 秒一次 ⇒ 宿主调插件时经常超时）。
        """
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery WHERE target_bot_id = ? AND state = ?"
                " AND sender_account NOT LIKE 'peer.%'"
                " AND substr(delivery_id,1,5) != 'peer_'"
                " ORDER BY seq",
                (target_bot_id, DELIVERY_DELIVERED),
            ).fetchall()
        # ★ 2027-01-02 群聊体检 G-02：只读单（先看/看全/补投/旁听/静默回退）永远不会有
        #   回复，不能算「等回复的已递出单」——否则一旦残留 delivered 就会让回读循环
        #   永久每 1 秒重扫宿主群流；这里统一排除（与 _INFLIGHT_EXEMPT_RES 同口径）。
        out: List[Dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            did = str(data.get("delivery_id") or "")
            if did and any(rx.search(did) for rx in _INFLIGHT_EXEMPT_RES):
                continue
            out.append(data)
        return out

    def mark_deliveries_collected(self, target_bot_id: str) -> int:
        """把该 Bot 已投递完的投递标记为 collected。"""
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE delivery SET state = ?, collected_at = ?"
                " WHERE target_bot_id = ? AND state = ?",
                (DELIVERY_COLLECTED, _now(), target_bot_id, DELIVERY_DELIVERED),
            )
            return int(cur.rowcount or 0)

    # ── 轮次（turn）—— 调度计划与 seed 的存档（S8）────────────────────
    # ⚠️ **为什么要存 seed**：随机轮次的阵型是掷骰子定的，
    #    不存的话「这一轮为什么是串行」事后无法复现、无法重演（FR-05/FR-14）。

    @staticmethod
    def _save_turn_in_tx(conn: sqlite3.Connection, turn: Dict[str, Any]) -> Dict[str, Any]:
        """在调用方已持有的写事务里登记一轮。"""
        turn_id = str(turn.get("turn_id") or "")
        if not turn_id:
            raise LedgerError("save_turn 需要 turn_id")
        plan = turn.get("plan") or {}
        plan_json = plan if isinstance(plan, str) else json.dumps(plan, ensure_ascii=False)
        scope_ids = list(dict.fromkeys(
            str(x) for x in (turn.get("clock_scope_bot_ids") or []) if str(x)
        ))
        scope_json = json.dumps(scope_ids, ensure_ascii=False)
        anchor_real = 0.0
        anchor_story = 0.0
        if scope_ids:
            marks = ",".join("?" for _ in scope_ids)
            clock_rows = conn.execute(
                f"SELECT bot_id, locked, story_cursor_ts FROM timeline_clock WHERE bot_id IN ({marks})",
                scope_ids,
            ).fetchall()
            if len(clock_rows) == len(scope_ids) and all(bool(r["locked"]) for r in clock_rows):
                open_rows = conn.execute(
                    "SELECT turn_id, clock_scope_json, clock_anchor_real, clock_anchor_story"
                    " FROM turn WHERE state = 'open' AND clock_anchor_real > 0"
                ).fetchall()
                active_anchors = []
                wanted = set(scope_ids)
                for old in open_rows:
                    if not wanted.intersection(ChatroomLedger._clock_scope_ids(old["clock_scope_json"])):
                        continue
                    active = conn.execute(
                        "SELECT 1 FROM delivery WHERE turn_id = ? AND state IN (?, ?) LIMIT 1",
                        (str(old["turn_id"]), DELIVERY_PENDING, DELIVERY_DELIVERED),
                    ).fetchone()
                    if active:
                        active_anchors.append((
                            float(old["clock_anchor_real"] or 0.0),
                            float(old["clock_anchor_story"] or 0.0),
                        ))
                if active_anchors:
                    anchor_real, anchor_story = min(active_anchors, key=lambda x: x[0])
                else:
                    anchor_real = float(turn.get("clock_start_real") or time.time())
                    anchor_story = max(float(r["story_cursor_ts"] or 0.0) for r in clock_rows)
        conn.execute(
            "INSERT OR REPLACE INTO turn(turn_id, room_id, segment_id, seed,"
            " strategy, formation, plan_json, state, created_at, clock_anchor_real,"
            " clock_anchor_story, clock_scope_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                turn_id,
                str(turn.get("room_id") or ""),
                str(turn.get("segment_id") or ""),
                int(turn.get("seed") or 0),
                str(turn.get("strategy") or "random"),
                str(turn.get("formation") or "serial"),
                plan_json,
                str(turn.get("state") or "open"),
                str(turn.get("created_at") or _now()),
                anchor_real,
                anchor_story,
                scope_json,
            ),
        )
        row = conn.execute("SELECT * FROM turn WHERE turn_id = ?", (turn_id,)).fetchone()
        assert row is not None
        return dict(row)

    def save_turn(self, turn: Dict[str, Any]) -> Dict[str, Any]:
        """登记一轮；锁定时快照 Bot 范围与共享计时起点。"""
        with self.write() as conn:
            return self._save_turn_in_tx(conn, turn)

    def save_turn_and_enqueue_group(
        self,
        turn: Dict[str, Any],
        delivery_specs: List[Dict[str, Any]],
        private_guard_scope_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """一次写事务里建轮 + 建投递，并做「私聊在途 ⇒ 拒绝群聊」校验。

        ★ 2026-12-16：校验与建轮/建单必须在同一 ``BEGIN IMMEDIATE`` 里，
        否则两边同时放行就又出现「傀儡 Bot 同时在群聊和私聊有在途单」。
        """
        guard = list(dict.fromkeys(
            str(x) for x in (private_guard_scope_ids or []) if str(x)
        ))
        with self.write() as conn:
            active_private = self._active_private_delivery_ids(conn, guard)
            if active_private:
                return {
                    "ok": False,
                    "error": (
                        "关联 Bot 正在私聊回复中（%s），请等私聊结束后再发群聊。"
                        % active_private[0]
                    ),
                }
            saved = self._save_turn_in_tx(conn, turn)
            for spec in delivery_specs:
                self._enqueue_delivery_in_tx(conn, **spec)
        return {"ok": True, "turn": saved, "queued": len(delivery_specs)}

    def get_turn(self, turn_id: str) -> Optional[Dict[str, Any]]:
        """读一轮（把 plan_json 解析回 dict —— **存/取必须对称**）。"""
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM turn WHERE turn_id = ?", (turn_id,)
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        # ⚠️ 存的时候 dumps、读的时候必须 loads —— 否则每轮往返多裹一层
        #    （账本 config_json 就是栽在这上面，见 _decode_config_json 的注释）
        data["plan"] = _decode_config_json(data.get("plan_json"))
        return data

    def update_turn_state(self, turn_id: str, state: str) -> None:
        """更新一轮的状态（open / done / timeout）。"""
        with self.write() as conn:
            conn.execute(
                "UPDATE turn SET state = ? WHERE turn_id = ?", (str(state), turn_id)
            )

    def list_turns(self, room_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        """某个房间最近的轮次（调试面板 / 重演用）。"""
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM turn WHERE room_id = ? ORDER BY created_at DESC LIMIT ?",
                (room_id, int(limit)),
            ).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            data["plan"] = _decode_config_json(data.get("plan_json"))
            out.append(data)
        return out

    def room_turn_states(self, room_id: str, limit: int = 30) -> Dict[str, str]:
        """该房间最近若干幕的轮次状态（segment_id → open/done/timeout）。

        ★ 2027-01-02 群聊体检 G-03：后端「单 Bot 超时 ⇒ 整幕收口」比前端
        「波数×上限」更早，前端需要能看到 timeout 才能当场收尾而不是干等。
        """
        rid = str(room_id or "")
        if not rid:
            return {}
        with self.read() as conn:
            rows = conn.execute(
                "SELECT segment_id, state FROM turn WHERE room_id = ?"
                " ORDER BY created_at DESC, turn_id DESC LIMIT ?",
                (rid, int(limit)),
            ).fetchall()
        out: Dict[str, str] = {}
        for row in rows:
            sid = str(row["segment_id"] or "")
            if sid and sid not in out:
                out[sid] = str(row["state"] or "")
        return out

    def turn_deliveries(self, turn_id: str) -> List[Dict[str, Any]]:
        """某一轮的全部投递任务（按波次、序号排）。"""
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery WHERE turn_id = ? ORDER BY wave, seq",
                (turn_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def turn_wave_state(self, turn_id: str) -> Dict[int, List[str]]:
        """某一轮**每一波**各任务的状态 ⇒ ``{波号: [state, ...]}``。

        ⚠️ 中控靠它判断「这一波说完了没」（串行/复合阵型靠它决定何时放下一波）：
        一波里的任务**全部**进入 collected/timeout/cancelled ⇒ 这一波结束。
        """
        out: Dict[int, List[str]] = {}
        for row in self.turn_deliveries(turn_id):
            out.setdefault(int(row.get("wave") or 0), []).append(str(row.get("state") or ""))
        return out

    # ── 消息（S6 回读落库）───────────────────────────────────────────

    def save_voice(self, voice_id: str, data_uri: str) -> bool:
        """存一份语音音频（按 id 去重）。返回 True = 新增。

        2026-12-24：合法 data URI 外置到媒体仓库（DB 只存 media_id）；解不开的
        旧式字符串仍按旧格式存（不丢新数据，下次启动迁移会再处理）。
        """
        if not voice_id or not data_uri:
            return False
        info = self._store_data_uri(data_uri)
        legacy = "" if info else str(data_uri)
        media_id = info[0] if info else ""
        with self.write() as conn:
            if info:
                self._insert_media_blob(conn, info)
            cur = conn.execute(
                "INSERT OR IGNORE INTO voice_blob(voice_id, data_uri, media_id, created_at)"
                " VALUES (?,?,?,?)",
                (str(voice_id), legacy, media_id, _now()),
            )
        return bool(cur.rowcount)

    def _media_meta_by_id(self, media_id: str) -> Optional[Tuple[str, str, int]]:
        with self.read() as conn:
            row = conn.execute(
                "SELECT mime, ext, size FROM media_blob WHERE media_id = ?",
                (str(media_id),),
            ).fetchone()
        if not row:
            return None
        return (
            normalize_mime(row["mime"]),
            str(row["ext"] or "bin"),
            int(row["size"] or 0),
        )

    def _media_bytes_by_id(self, media_id: str) -> Optional[Tuple[bytes, str, str]]:
        """按 media_id 取原始字节 → ``(bytes, mime, ext)``；缺失返回 None。"""
        meta = self._media_meta_by_id(media_id)
        if not meta:
            return None
        mime, ext, _size = meta
        raw = self._media_store().read(str(media_id), ext)
        if raw is None:
            return None
        return raw, mime, ext

    def _media_uri_by_id(self, media_id: str) -> str:
        cached = self._uri_cache_get(media_id)
        if cached:
            return cached
        resolved = self._media_bytes_by_id(media_id)
        if not resolved:
            return ""
        raw, mime, _ext = resolved
        uri = build_data_uri(mime, raw)
        self._uri_cache_put(media_id, uri)
        return uri

    def get_voice_media(self, voice_id: str) -> Optional[Tuple[bytes, str, str]]:
        """按 voice_id 取语音原始字节 → ``(bytes, mime, ext)``（导出用，不绕 base64）。"""
        if not voice_id:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT data_uri, media_id FROM voice_blob WHERE voice_id = ?",
                (str(voice_id),),
            ).fetchone()
        if not row:
            return None
        legacy = str(row["data_uri"] or "")
        if legacy:
            parsed = parse_data_uri(legacy)
            if not parsed:
                return None
            mime, raw = parsed
            return raw, mime, ext_for_mime(mime)
        media_id = str(row["media_id"] or "")
        if not media_id:
            return None
        return self._media_bytes_by_id(media_id)

    def get_voice(self, voice_id: str) -> Optional[str]:
        """按需取语音 data URI（前端点播放时才调，不进 bootstrap）。"""
        with self.read() as conn:
            row = conn.execute(
                "SELECT data_uri, media_id FROM voice_blob WHERE voice_id = ?",
                (str(voice_id),),
            ).fetchone()
        if not row:
            return None
        legacy = str(row["data_uri"] or "")
        if legacy:
            return legacy
        media_id = str(row["media_id"] or "")
        if not media_id:
            return None
        return self._media_uri_by_id(media_id) or None

    def save_voice_emotion(self, audio_hash: str, record_json: str) -> bool:
        """按音频 sha256 暂存语音情绪留档 JSON；同音频重试时更新。"""
        digest = str(audio_hash or "").strip().lower()
        payload = str(record_json or "")
        if len(digest) != 64 or not payload:
            return False
        with self.write() as conn:
            conn.execute(
                "INSERT INTO voice_emotion_record(audio_hash, emotion_json, created_at) VALUES (?,?,?) "
                "ON CONFLICT(audio_hash) DO UPDATE SET emotion_json=excluded.emotion_json, created_at=excluded.created_at",
                (digest, payload, time.time()),
            )
        return True

    def get_voice_emotion(self, audio_hash: str) -> str:
        """按音频 sha256 取语音情绪留档 JSON；没有返回空串。"""
        digest = str(audio_hash or "").strip().lower()
        if len(digest) != 64:
            return ""
        with self.read() as conn:
            row = conn.execute(
                "SELECT emotion_json FROM voice_emotion_record WHERE audio_hash = ?",
                (digest,),
            ).fetchone()
        return str(row["emotion_json"] or "") if row else ""

    def save_voice_archive(
        self, audio_hash: str, emotion_meta: Dict[str, Any],
        source_bot: str = "", source_chat: str = "", bot_id: str = "",
    ) -> bool:
        """语音档案：只存引用（音频 sha256）与文本/情绪/音色，不存音频本体。

        copy_text 与前端「更多-复制」(70-timeline.js:voiceCopyText) 同规则：
        逐句 [instruction] 或 [tags] 或 [label] + 台词，空格相连；
        无逐句时用 [label] + spoken。
        """
        digest = str(audio_hash or "").strip().lower()
        if len(digest) != 64:
            return False
        meta = emotion_meta if isinstance(emotion_meta, dict) else {}
        parts: List[str] = []
        segs = meta.get("segments")
        if isinstance(segs, list):
            for seg in segs:
                if not isinstance(seg, dict):
                    continue
                text = str(seg.get("text") or "").strip()
                if not text:
                    continue
                instr = str(seg.get("instruction") or "").strip()
                tags = seg.get("tags")
                if instr:
                    prefix = f"[{instr}]"
                elif isinstance(tags, list) and any(str(t or "").strip() for t in tags):
                    prefix = "".join(
                        f"[{str(t).strip()}]" for t in tags if str(t or "").strip()
                    )
                else:
                    label = str(seg.get("label") or "").strip()
                    prefix = f"[{label}]" if label else ""
                parts.append(prefix + text)
        copy_text = " ".join(parts) if parts else (
            (f"[{str(meta.get('label') or '').strip()}]"
             if str(meta.get("label") or "").strip() else "")
            + str(meta.get("spoken") or "")
        )
        with self.write() as conn:
            conn.execute(
                "INSERT INTO voice_archive(audio_hash, created_at, bot_id, source_bot, source_chat,"
                " emotion, emotion_label, copy_text, tts_provider, tts_model, tts_voice)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(audio_hash) DO UPDATE SET"
                " emotion=excluded.emotion, emotion_label=excluded.emotion_label,"
                " copy_text=excluded.copy_text, tts_provider=excluded.tts_provider,"
                " tts_model=excluded.tts_model, tts_voice=excluded.tts_voice,"
                " bot_id=CASE WHEN excluded.bot_id != '' THEN excluded.bot_id ELSE voice_archive.bot_id END",
                (
                    digest, time.time(), str(bot_id or ""),
                    str(source_bot or "伊伊-麦麦一号"), str(source_chat or "爸爸"),
                    str(meta.get("emotion") or ""), str(meta.get("label") or ""),
                    copy_text,
                    str(meta.get("provider") or ""), str(meta.get("model") or ""),
                    str(meta.get("voice") or ""),
                ),
            )
        return True

    def update_voice_archive_source(
        self, audio_hash: str, room_id: str = "", message_id: str = "",
        voice_id: str = "", source_bot: str = "", bot_id: str = "",
    ) -> bool:
        """collector 回读挂接时补来源Bot/来源聊天/消息ID；source_chat 按 room_id 解析。"""
        digest = str(audio_hash or "").strip().lower()
        if len(digest) != 64:
            return False
        source_chat = ""
        rid = str(room_id or "")
        if rid:
            with self.read() as conn:
                row = conn.execute(
                    "SELECT display_name FROM member WHERE member_id != ''"
                    " AND ? LIKE '%' || member_id || '%'"
                    " ORDER BY length(member_id) DESC LIMIT 1",
                    (rid,),
                ).fetchone()
                if row:
                    source_chat = str(row["display_name"] or "")
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE voice_archive SET"
                " bot_id = CASE WHEN ? != '' THEN ? ELSE bot_id END,"
                " source_bot = CASE WHEN ? != '' THEN ? ELSE source_bot END,"
                " source_chat = CASE WHEN ? != '' THEN ? ELSE source_chat END,"
                " message_id = CASE WHEN ? != '' THEN ? ELSE message_id END,"
                " voice_id = CASE WHEN ? != '' THEN ? ELSE voice_id END,"
                " room_id = CASE WHEN ? != '' THEN ? ELSE room_id END"
                " WHERE audio_hash = ?",
                (
                    str(bot_id or ""), str(bot_id or ""),
                    str(source_bot or ""), str(source_bot or ""),
                    source_chat, source_chat,
                    str(message_id or ""), str(message_id or ""),
                    str(voice_id or ""), str(voice_id or ""),
                    rid, rid, digest,
                ),
            )
        return bool(cur.rowcount)

    def get_message(self, message_id: str) -> Optional[Dict[str, Any]]:
        """按 message_id 取一条消息（不含大媒体列；媒体走专用 getter）。"""
        if not message_id:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT message_id, segment_id, room_id, speaker_member_id, speaker_name,"
                " kind, content, quote, image_prompt, voice_id, voice_emotion,"
                " created_at, story_offset_sec, voided, emoji_media_id,"
                " CASE WHEN emoji_data != '' THEN 1 ELSE 0 END AS _has_legacy_emoji"
                " FROM message WHERE message_id = ?",
                (str(message_id),),
            ).fetchone()
        if not row:
            return None
        out = dict(row)
        out.pop("_has_legacy_emoji", None)
        out["emoji_data"] = ""
        return out

    def get_message_media(self, message_id: str) -> Optional[Tuple[bytes, str, str]]:
        """按 message_id 取图片原始字节 → ``(bytes, mime, ext)``（外置/旧 inline 均支持）。"""
        if not message_id:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT emoji_data, emoji_media_id FROM message WHERE message_id = ?",
                (str(message_id),),
            ).fetchone()
        if not row:
            return None
        legacy = str(row["emoji_data"] or "")
        if legacy:
            parsed = parse_data_uri(legacy)
            if not parsed:
                return None
            mime, raw = parsed
            return raw, mime, ext_for_mime(mime)
        media_id = str(row["emoji_media_id"] or "")
        if not media_id:
            return None
        return self._media_bytes_by_id(media_id)

    def get_message_media_uri(self, message_id: str) -> str:
        """按 message_id 取图片完整 data URI（外置/旧 inline 均支持）。"""
        if not message_id:
            return ""
        with self.read() as conn:
            row = conn.execute(
                "SELECT emoji_data, emoji_media_id FROM message WHERE message_id = ?",
                (str(message_id),),
            ).fetchone()
        if not row:
            return ""
        legacy = str(row["emoji_data"] or "")
        if legacy:
            return legacy
        media_id = str(row["emoji_media_id"] or "")
        if not media_id:
            return ""
        return self._media_uri_by_id(media_id)

    def get_message_thumb(self, message_id: str) -> str:
        """按 message_id 取这张图的缩略图 data URI（``thumb:<id>`` 分片用）。"""
        uri = self.get_message_media_uri(message_id)
        if not uri:
            return ""
        return _thumb_uri(uri)

    def find_recent_same_image_reply(
        self, room_id: str, speaker_member_id: str,
        image_md5: str, created_after: str,
        reference_time: Optional[str] = None,
    ) -> Optional[str]:
        """找同一房间、同一发言人、指定时刻之后**图片二进制相同**的回复行。

        宿主把一次绘图发成两条：工具先发一条图，回复补充器再把**同一张图**
        作为附件发一次。两条 message_id 不同，采集后页面出现两张一样的图
        （2026-11-30 实测 MD5 相同）。

        ⚠️ **不按 segment_id 匹配**（2026-11-30 踩坑）：图先到时若投递还没配上，
        会被塞进 `seg_loose_...` 兜底段，后一条却归到正常段 ⇒ 段不同导致
        同图去重失效。改为**房间 + 发言人 + 二进制 MD5 + 时间**四重锁定，
        比段更可靠（段本身会漂移）。不跨房间、不跨人，不会串幕。

        ⚠️ **reference_time（2026-12-02 老 bug 复现）**：时间窗必须以**消息自身
        时刻**为基准，不能用当前 wall clock。reload / 补采历史消息时，消息是
        几分钟前生成的，用「现在 - 120s」当 cutoff 会把真正的裸图排除在窗口外
        ⇒ 同图去重失效 ⇒ 账本里裸图 + 带描述图各一行、页面两张一样的图。
        传入消息时刻后，窗口改为以它为中心的对称区间（前后各 120s）：既能找回
        同批次的裸图，又不会把下一幕的图误并进来。不传则沿用旧行为（兼容旧调用）。
        """
        if not (room_id and speaker_member_id and image_md5):
            return None
        upper = ""
        if reference_time:
            try:
                upper = time.strftime(
                    "%Y-%m-%d %H:%M:%S",
                    time.localtime(
                        time.mktime(time.strptime(str(reference_time), "%Y-%m-%d %H:%M:%S"))
                        + 120.0
                    ),
                )
            except (TypeError, ValueError):
                upper = ""
        sql = (
            "SELECT message_id, emoji_data, emoji_media_id FROM message"
            " WHERE room_id=? AND speaker_member_id=?"
            " AND kind='reply' AND created_at >= ?"
            " AND (emoji_data != '' OR emoji_media_id != '')"
        )
        args: List[Any] = [str(room_id), str(speaker_member_id), str(created_after)]
        if upper:
            sql += " AND created_at <= ?"
            args.append(upper)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT 20"
        with self.read() as conn:
            rows = conn.execute(sql, args).fetchall()
        for row in rows:
            raw: Optional[bytes] = None
            legacy = str(row["emoji_data"] or "")
            media_id = str(row["emoji_media_id"] or "")
            try:
                if legacy:
                    parsed = parse_data_uri(legacy)
                    if not parsed:
                        continue
                    raw = parsed[1]
                elif media_id:
                    resolved = self._media_bytes_by_id(media_id)
                    if not resolved:
                        continue
                    raw = resolved[0]
                if raw is not None and hashlib.md5(raw).hexdigest() == image_md5:
                    return str(row["message_id"])
            except Exception:  # noqa: BLE001 - 坏数据跳过，不误删
                continue
        return None

    def find_recent_image_other_speaker(
        self, room_id: str, speaker_member_id: str,
        image_md5: str, created_after: str, created_before: str = "",
    ) -> Optional[str]:
        """找同一房间、**别人**发过、二进制完全相同的图（2026-12-13）。

        用途只有一个：判「引用图片」回显 —— 她**引用**了别人那条图片消息回话时，
        宿主会把被引那张图的 image 段（hash 指向原图）原样塞进她的回复里，
        正文变成 ``[图片：描述]``。账本若照收，页面就再画一张一模一样的图，
        看起来像「她把我的图发回来了」。用户要求把这个概念整个去掉
        （**文字引用照旧**，见 ``message.quote``）。

        所以判据是：这条回复带的图，**别人**（通常是刚发图的我）已经发过、
        二进制 MD5 一字不差 ⇒ 不是她新画的图 ⇒ 是被引回显。

        ⚠️ 不按 segment 匹配（段会漂移，同 :meth:`find_recent_same_image_reply`）；
        ⚠️ 必须排除**自己**：她连着发同一张图（工具裸图 + 补充描述）走的是
        另一条去重逻辑（同发言人合并），不能在这里被判成引用。
        ⚠️ 时间窗以**消息自身时刻**为中心（同款理由：reload 补采历史消息时
        用 wall clock 会把真正的那张图挡在窗外）。

        :param created_after:  下界（含）
        :param created_before: 上界（含，空 = 不限）
        :return: 命中的 message_id；没命中 None
        """
        if not (room_id and speaker_member_id and image_md5):
            return None
        sql = (
            "SELECT message_id, emoji_data, emoji_media_id FROM message"
            " WHERE room_id=? AND speaker_member_id != ?"
            " AND (emoji_data != '' OR emoji_media_id != '')"
            " AND voided = 0 AND created_at >= ?"
        )
        args: List[Any] = [str(room_id), str(speaker_member_id), str(created_after)]
        if created_before:
            sql += " AND created_at <= ?"
            args.append(str(created_before))
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT 40"
        with self.read() as conn:
            rows = conn.execute(sql, args).fetchall()
        for row in rows:
            raw: Optional[bytes] = None
            legacy = str(row["emoji_data"] or "")
            media_id = str(row["emoji_media_id"] or "")
            try:
                if legacy:
                    parsed = parse_data_uri(legacy)
                    if not parsed:
                        continue
                    raw = parsed[1]
                elif media_id:
                    resolved = self._media_bytes_by_id(media_id)
                    if not resolved:
                        continue
                    raw = resolved[0]
                if raw is not None and hashlib.md5(raw).hexdigest() == image_md5:
                    return str(row["message_id"])
            except Exception:  # noqa: BLE001 - 坏数据跳过，不误判
                continue
        return None

    def update_message_content(self, message_id: str, content: str) -> bool:
        """给已有消息补写描述文字（同图去重时把 `[图片：…]` 补到裸图行上）。"""
        if not message_id or not content:
            return False
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE message SET content=? WHERE message_id=? AND (content='' OR content='[图片]')",
                (str(content), str(message_id)),
            )
        return bool(cur.rowcount)

    def attach_voice(self, message_id: str, voice_id: str, voice_emotion: str = "") -> None:
        """把语音 id 挂到一条消息上（声音本体在 voice_blob 表）。"""
        if not message_id or not voice_id:
            return
        with self.write() as conn:
            conn.execute(
                "UPDATE message SET voice_id = ?,"
                " voice_emotion = CASE WHEN ? != '' THEN ? ELSE voice_emotion END"
                " WHERE message_id = ?",
                (str(voice_id), str(voice_emotion or ""), str(voice_emotion or ""), str(message_id)),
            )

    def record_merged_message(self, message_id: str, target_id: str) -> bool:
        """记「这条消息已并入另一条」（媒体双胞胎去重的**持久**记忆）。

        ⚠️ 为什么必须落库（2026-12-01 实测）：回读只在有投递时才扫群流，
        而每次都把几小时内的消息**全部重读**。跳过双胞胎若只记在当下，
        开下一幕恢复扫描时分身已过时间窗 ⇒ 被当新消息再写一遍
        ⇒ 上一幕的图片/语音原地复制一份。按 message_id 记下后，
        无论过多久重扫到它都直接跳过（文本消息靠 message_id 主键天然没这问题）。

        返回 True = 新记录；False = 之前记过（保留原记录不动）。
        """
        message_id = str(message_id or "")
        target_id = str(target_id or "")
        if not message_id or not target_id or message_id == target_id:
            return False
        with self.write() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO merged_message(message_id, target_id, created_at)"
                " VALUES (?,?,?)",
                (message_id, target_id, _now()),
            )
        return bool(cur.rowcount)

    def find_merged_message(self, message_id: str) -> Optional[str]:
        """这条消息此前被并入了哪条；没记录过返回 None（采集器据此永久跳过）。"""
        if not message_id:
            return None
        with self.read() as conn:
            row = conn.execute(
                "SELECT target_id FROM merged_message WHERE message_id = ?",
                (str(message_id),),
            ).fetchone()
        return str(row["target_id"]) if row else None

    def find_split_continuation_target(
        self,
        room_id: str,
        member_id: str,
        segment_id: str,
        message_id: str,
        created_at: str,
        max_gap_ms: int = 1000,
    ) -> Optional[str]:
        """找「这条消息是不是同一条回复被宿主拆出来的后续分段」⇒ 前一条的 id。

        **要解决什么**（2026-12-07 用户实测「稀碎的气泡」）：宿主默认按规则把长回复
        拆成多个气泡发出来。插件在场时由分段守卫在源头关掉；但插件运行时被宿主
        file_watcher 重启的那一两秒里钩子不在场 ⇒ 拆开的几段照样发出来。
        这里是**数据侧兜底**：把后续分段并进前一条，让聊天室时间线上仍然只有一个气泡。

        **判据必须同时满足**（少一条都不并，宁可多留一个气泡也不能错并）：
        1. 同一房间、同一发言人、同一段、同一秒（``created_at`` 完全相等）；
        2. 两条都是 ``kind='reply'`` 的**纯文本**：没有引用（``quote``）、
           没有图片/表情（``emoji_data``）、没有语音（``voice_id``）；
        3. 两条都没被作废、也都没被并进别的行；
        4. message_id 都是 ``send_api_<毫秒>``，且前一条的毫秒数**更小**、
           差距不超过 ``max_gap_ms``（实测 11~17 毫秒）。

        :returns: 前一条的 ``message_id``；不该并则返回 ``None``。
        """
        cur_seq = _send_api_seq(message_id)
        if cur_seq is None:
            return None
        if not room_id or not member_id or not segment_id or not created_at:
            return None
        with self.read() as conn:
            rows = conn.execute(
                "SELECT message_id FROM message"
                " WHERE room_id = ? AND speaker_member_id = ? AND segment_id = ?"
                " AND kind = 'reply' AND created_at = ?"
                " AND quote = '' AND emoji_data = '' AND emoji_media_id = ''"
                " AND voice_id = '' AND voided = 0"
                " AND NOT EXISTS (SELECT 1 FROM merged_message mm WHERE mm.message_id = message.message_id)",
                (
                    str(room_id),
                    str(member_id),
                    str(segment_id),
                    str(created_at),
                ),
            ).fetchall()
        best: Optional[tuple] = None
        for row in rows:
            candidate = str(row["message_id"] or "")
            seq = _send_api_seq(candidate)
            if seq is None or seq >= cur_seq:
                continue
            if cur_seq - seq > int(max_gap_ms):
                continue
            if best is None or seq > best[0]:
                best = (seq, candidate)
        return best[1] if best else None

    def append_message_content(self, message_id: str, extra: str) -> bool:
        """把一段文字**接在**已有消息的正文后面（气泡合一兜底用）。

        ⚠️ 与 :meth:`update_message_content` 的区别：那个只在正文为空 / 是 ``[图片]``
        时才写（给裸图补描述），**不能**用来追加正文 —— 追加必须走这里。
        """
        if not message_id or not extra:
            return False
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE message SET content = content || ? WHERE message_id = ?",
                (str(extra), str(message_id)),
            )
        return bool(cur.rowcount)

    def append_message(self, message: Dict[str, Any]) -> bool:
        """追加一条消息行。**按 message_id 去重**（同一群消息只收一次）。

        ⚠️ **已存在的行会更新归属段**（segment_id / room_id）——
        回读的归属规则改过之后（比如从"取最近一条投递"改成"按时间配对"），
        重新收一遍就能**自愈**，不用手工清库。

        返回 True = 新增；False = 之前收过（已更新归属）。
        """
        message_id = str(message.get("message_id") or "")
        if not message_id:
            return False
        segment_id = str(message.get("segment_id") or "")
        room_id = str(message.get("room_id") or "")
        emoji_uri = str(message.get("emoji_data") or "")
        # 2026-12-24：图片 data URI 外置（文件 IO 放在写事务外）；无效数据丢弃。
        media_info = self._store_data_uri(emoji_uri) if emoji_uri else None
        media_id = media_info[0] if media_info else ""
        with self.write() as conn:
            if media_info:
                self._insert_media_blob(conn, media_info)
            image_prompt = str(message.get("image_prompt") or "")
            voice_emotion = str(message.get("voice_emotion") or "")
            if not image_prompt and (media_id or emoji_uri):
                image_hash = media_id or self._image_digest(emoji_uri)
                if image_hash:
                    prompt_row = conn.execute(
                        "SELECT prompt_json FROM image_prompt_record WHERE image_hash = ?",
                        (image_hash,),
                    ).fetchone()
                    image_prompt = str(prompt_row["prompt_json"] or "") if prompt_row else ""
            cur = conn.execute(
                "INSERT OR IGNORE INTO message(message_id, segment_id, room_id,"
                " speaker_member_id, speaker_name, kind, content, quote, emoji_data,"
                " emoji_media_id, image_prompt, voice_emotion, created_at, voided)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (
                    message_id,
                    segment_id,
                    room_id,
                    str(message.get("speaker_member_id") or ""),
                    str(message.get("speaker_name") or ""),
                    str(message.get("kind") or "line"),
                    str(message.get("content") or ""),
                    str(message.get("quote") or ""),
                    "",
                    media_id,
                    image_prompt,
                    voice_emotion,
                    str(message.get("created_at") or ""),
                ),
            )
            if cur.rowcount:
                return True
            # 已收过 ⇒ 更新归属（自愈）+ 补写 quote / emoji 引用 / voice_emotion（后加的字段）
            # ★ 2026-12-27（重制图被回读盖回旧图）：emoji_media_id / image_prompt **只在原来为空时补写**。
            #   宿主历史里那条消息存的还是旧图，回读每轮都会把最后 25 条重新 append 一遍；
            #   若这里无条件用回读值覆盖，控制台重制后刚换上的新图引用几秒内就被旧图盖回去
            #   （前端清缓存重绘也白搭）。已有图片引用必须保留，只在空位补写。
            conn.execute(
                "UPDATE message SET segment_id = ?, room_id = ?,"
                " quote = CASE WHEN ? != '' THEN ? ELSE quote END,"
                " emoji_media_id = CASE WHEN (emoji_media_id IS NULL OR emoji_media_id = '') AND ? != '' THEN ? ELSE emoji_media_id END,"
                " emoji_data = CASE WHEN (emoji_media_id IS NULL OR emoji_media_id = '') AND ? != '' THEN '' ELSE emoji_data END,"
                " image_prompt = CASE WHEN (image_prompt IS NULL OR image_prompt = '') AND ? != '' THEN ? ELSE image_prompt END,"
                " voice_emotion = CASE WHEN ? != '' THEN ? ELSE voice_emotion END"
                " WHERE message_id = ?",
                (segment_id, room_id,
                 str(message.get("quote") or ""), str(message.get("quote") or ""),
                 media_id, media_id, media_id,
                 image_prompt, image_prompt,
                 voice_emotion, voice_emotion, message_id),
            )
            return False

    def save_image_prompt(self, image_hash: str, prompt_json: str) -> bool:
        """按图片 SHA-256 持久保存完整提示词；同图重试时只更新该记录。"""
        digest = str(image_hash or "").strip().lower()
        payload = str(prompt_json or "")
        if len(digest) != 64 or not payload:
            return False
        with self.write() as conn:
            conn.execute(
                "INSERT INTO image_prompt_record(image_hash, prompt_json, created_at) VALUES (?,?,?) "
                "ON CONFLICT(image_hash) DO UPDATE SET prompt_json=excluded.prompt_json, created_at=excluded.created_at",
                (digest, payload, time.time()),
            )
        return True

    def replace_image_media(
        self, old_media_id: str, raw: bytes, mime: str = "image/png", prompt_json: str = ""
    ) -> List[str]:
        """重制覆盖后，把聊天账本里引用旧图哈希的消息切到新图哈希。

        2026-12-25：聊天窗口的图片是发出时外置进 ``media_blob`` 的副本，
        与绘画总账的 ``trial_history`` 不是同一份；重制覆盖主账后必须同步
        替换账本里的媒体引用，否则控制台是新的、聊天窗口还是旧图。
        返回被更新的 ``message_id`` 列表（前端据此清媒体缓存并重绘）。
        """
        old = str(old_media_id or "").strip().lower()
        raw_bytes = bytes(raw or b"")
        if len(old) != 64 or not raw_bytes:
            return []
        new = hashlib.sha256(raw_bytes).hexdigest()
        if new == old:
            return []
        mime_text = normalize_mime(mime or "image/png")
        ext = ext_for_mime(mime_text)
        try:
            self._media_store().write(new, ext, raw_bytes)
        except OSError:
            return []
        payload = str(prompt_json or "")
        with self.write() as conn:
            rows = conn.execute(
                "SELECT message_id FROM message WHERE emoji_media_id = ?", (old,)
            ).fetchall()
            mids = [str(row["message_id"]) for row in rows if row and row["message_id"]]
            if not mids:
                return []
            self._insert_media_blob(conn, (new, mime_text, ext, len(raw_bytes)))
            if not payload:
                prow = conn.execute(
                    "SELECT prompt_json FROM image_prompt_record WHERE image_hash = ?", (old,)
                ).fetchone()
                payload = str(prow["prompt_json"] or "") if prow else ""
            marks = ",".join("?" for _ in mids)
            conn.execute(
                f"UPDATE message SET emoji_media_id = ? WHERE message_id IN ({marks})",
                (new, *mids),
            )
            if payload:
                conn.execute(
                    "INSERT INTO image_prompt_record(image_hash, prompt_json, created_at)"
                    " VALUES (?,?,?) ON CONFLICT(image_hash) DO UPDATE SET"
                    " prompt_json=excluded.prompt_json, created_at=excluded.created_at",
                    (new, payload, time.time()),
                )
                conn.execute(
                    f"UPDATE message SET image_prompt = ? WHERE message_id IN ({marks})",
                    (payload, *mids),
                )
        return mids

    def _timeline_epoch_of(self, conn: sqlite3.Connection) -> int:
        """2026-12-30：聊天时间线「就地修改」代次（删图撤气泡等时 +1），供前端整页重拉。"""
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'timeline_epoch'"
            ).fetchone()
            return int(row[0] or 0) if row else 0
        except (sqlite3.Error, TypeError, ValueError):
            return 0

    def delete_image_messages(self, media_id: str) -> Dict[str, Any]:
        """2026-12-30：删除聊天账本里引用某张图片哈希的气泡（控制台删生图记录时同步）。

        聊天窗口的图片是发出时外置进 ``media_blob`` 的副本（``emoji_media_id`` = 图片
        SHA-256），与生图总账 ``trial_history`` 不是同一张表。用户在控制台删掉来自
        Bot 的生图记录时，这里把账本里对应的图片消息一并删掉（物理删，不是置灰），
        清理引用它们的关联行、空的幕、该图提示词记录，回收无引用的媒体文件，并把
        ``timeline_epoch`` +1（聊天页面下次轮询看到代次变化会整页重拉，旧画面里的
        气泡随之消失）。

        找不到对应消息时 ``removed=0``（控制台自己生成的图不在聊天里，属正常）。
        """
        digest = str(media_id or "").strip().lower()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            return {"ok": False, "error": "图片指纹无效。", "removed": 0,
                    "message_ids": [], "rooms": [], "segments": []}
        with self.write() as conn:
            rows = conn.execute(
                "SELECT message_id, room_id, segment_id FROM message"
                " WHERE lower(emoji_media_id) = ?",
                (digest,),
            ).fetchall()
            ids = [str(r[0] or "") for r in rows if str(r[0] or "")]
            rooms = list(dict.fromkeys(str(r[1] or "") for r in rows if str(r[1] or "")))
            segs = list(dict.fromkeys(str(r[2] or "") for r in rows if str(r[2] or "")))
            if not ids:
                return {"ok": True, "removed": 0, "message_ids": [], "rooms": [], "segments": []}
            marks = ",".join("?" for _ in ids)
            conn.execute(f"DELETE FROM message WHERE message_id IN ({marks})", ids)
            # 合并气泡 / 回合回复里引用到这些消息的关联行一并清掉，避免悬空引用
            for table in ("merged_message", "turn_reply"):
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if not exists:
                    continue
                if table == "merged_message":
                    conn.execute(
                        f"DELETE FROM merged_message WHERE message_id IN ({marks})"
                        f" OR target_id IN ({marks})",
                        ids + ids,
                    )
                else:
                    conn.execute(
                        f"DELETE FROM turn_reply WHERE message_id IN ({marks})", ids
                    )
            # 只清「被删空」的幕（同一幕还有文字/别的消息就保留）
            for seg_id in segs:
                conn.execute(
                    "DELETE FROM segment WHERE segment_id = ?"
                    " AND NOT EXISTS (SELECT 1 FROM message WHERE segment_id = ?)",
                    (seg_id, seg_id),
                )
            conn.execute("DELETE FROM image_prompt_record WHERE image_hash = ?", (digest,))
            epoch = self._timeline_epoch_of(conn) + 1
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('timeline_epoch', ?)",
                (str(epoch),),
            )
            try:
                gc_unreferenced_media(conn, self.media_root, min_age_sec=0.0)
            except Exception:  # noqa: BLE001 - 回收失败不影响删消息本身
                pass
        self._drop_uri_cache(digest)
        return {"ok": True, "removed": len(ids), "message_ids": ids,
                "rooms": rooms, "segments": segs}

    def get_image_prompt(self, image_hash: str) -> str:
        digest = str(image_hash or "").strip().lower()
        if len(digest) != 64:
            return ""
        with self.read() as conn:
            row = conn.execute(
                "SELECT prompt_json FROM image_prompt_record WHERE image_hash = ?",
                (digest,),
            ).fetchone()
        return str(row["prompt_json"] or "") if row else ""

    @staticmethod
    def _image_digest(data_uri: str) -> str:
        raw = str(data_uri or "")
        if not raw.startswith("data:image/") or "," not in raw:
            return ""
        try:
            return hashlib.sha256(base64.b64decode(raw.split(",", 1)[1])).hexdigest()
        except (ValueError, TypeError):
            return ""

    @staticmethod
    def _page_message(m: Dict[str, Any], with_thumb: bool = True) -> Dict[str, Any]:
        """一条消息的页面形状；附带按图片哈希找到的提示词记录。

        2026-12-24（经典三层分离，媒体按引用传）：
        任何响应都不再内联图片 base64 —— ``emoji_data`` 恒空，有图消息一律带
        ``emoji_ref`` + ``emoji_chunks``（原图）与 ``emoji_thumb_ref`` +
        ``emoji_thumb_chunks``（缩略图），前端按 ID 走 ``shell_media_chunk`` 分片取。
        2026-12-24 P0-3 起还支持外置媒体（``emoji_media_id``）：分片数由
        ``media_blob`` 的 mime/size 推算，不用把图片读进内存。
        """
        mid = m.get("message_id")
        emoji = str(m.get("emoji_data") or "")
        media_id = str(m.get("emoji_media_id") or "")
        image_prompt = str(m.get("image_prompt") or m.get("_image_prompt_json") or "")
        kind = str(m.get("kind") or "line")
        content = str(m.get("content") or "")
        # ★ F-58：老消息/别的进程写入的正文也可能被宿主吞掉段首换行。
        #   页面形状这里再兜一次底（不改库里的原文，避免破坏语音同文去重）。
        if kind == "reply" and "【" in content:
            content = ensure_inner_paragraph_breaks(content)
        row: Dict[str, Any] = {
            "message_id": mid,
            "speaker_member_id": m.get("speaker_member_id") or "",
            "speaker_name": m.get("speaker_name") or "",
            "kind": kind,
            "content": content,
            "quote": m.get("quote") or "",
            "image_prompt": image_prompt,
            # 2027-01-01：图片消息带上原始媒体指纹（图片 SHA-256）。前端聊天图片放大窗
            # 的「重制图片」用它反查生图记录（trial_history.output_sha256 与之相同）。
            "emoji_media_id": media_id,
            # ⚠️ 表情包图片（2026-11-28）：前端据此渲染图片而非情感标签。
            # 2026-12-24：不再内联（哪怕小图也走引用），确保响应里没有图片 base64。
            "emoji_data": "",
            "voice_id": m.get("voice_id") or "",
            "voice_emotion": str(m.get("voice_emotion") or ""),
            "time": _page_clock(m.get("created_at")),
            "story_offset_sec": m.get("story_offset_sec"),
        }
        if emoji:
            row.update(pack_media(emoji, f"msg:{mid}", prefix="emoji_"))
            # 2026-12-24：缩略图也按引用提供（只带 ref + 分片数，base64 走 media_chunk）
            thumb = _thumb_uri(emoji)
            if thumb:
                row["emoji_thumb_ref"] = f"thumb:{mid}"
                row["emoji_thumb_chunks"] = media_chunk_count(thumb)
        elif media_id:
            mime = normalize_mime(m.get("_media_mime") or "")
            size = int(m.get("_media_size") or 0)
            row["emoji_ref"] = f"msg:{mid}"
            row["emoji_chunks"] = data_uri_chunk_count(mime, size)
            # 缩略图固定 ≤ 24000 字符（一片）；Pillow 可解的图片才给缩略图引用。
            if with_thumb and mime in THUMB_MIMES:
                row["emoji_thumb_ref"] = f"thumb:{mid}"
                row["emoji_thumb_chunks"] = 1
        return row

    def list_timeline(self, room_id: str, include_voided: bool = True) -> List[Dict[str, Any]]:
        """一个房间的时间线（页面要的形状）。

        ⚠️ **默认把作废段也带上**（带 ``voided`` 标记）——「回到此处」之后，
        作废的内容要**灰显**在舞台上（D9.3），而不是凭空消失
        （壳阶段一直是这么演的：作废旧段保留、不重排、只是灰掉）。
        内容类逻辑（递话/接力/回读）不看这条时间线，所以带上无副作用。
        """
        segments = self.list_segments(room_id, include_voided=include_voided)
        messages = self.list_messages(room_id, include_voided=include_voided)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for msg in messages:
            grouped.setdefault(str(msg.get("segment_id") or ""), []).append(msg)
        timeline: List[Dict[str, Any]] = []
        for segment in segments:
            segment_id = str(segment.get("segment_id") or "")
            page_messages: List[Dict[str, Any]] = []
            for m in grouped.get(segment_id, []):
                page_messages.append(self._page_message(m))
            timeline.append(
                {
                    "segment_id": segment_id,
                    "seq": segment.get("seq"),
                    "kind": segment.get("kind") or "normal",
                    "voided": bool(segment.get("voided")),
                    "created_at": segment.get("created_at") or "",
                    # ★ 2026-12-04：每幕冻结的剧情偏移（None = 老数据没存 ⇒ 前端退回现算）
                    "story_offset_sec": segment.get("story_offset_sec"),
                    "messages": page_messages,
                }
            )
        return timeline

    def list_timeline_page(
        self,
        room_id: str,
        limit: int = 20,
        before_seq: Optional[int] = None,
        include_voided: bool = True,
    ) -> Dict[str, Any]:
        """一个房间的时间线分页（2026-12-24，游标分页）。

        - 不传 ``before_seq``：返回**最近** ``limit`` 幕（按 seq 升序）。
        - 传 ``before_seq``：返回 ``seq < before_seq`` 的最近 ``limit`` 幕。
        - 返回 ``{segments, has_more, next_before_seq, total}``；``next_before_seq``
          是当前页最小 seq（仅在 ``has_more=True`` 时有值），前端用它继续向上翻。
        纯读；只查这一页的 segment 与 message，不把全房间消息拉进内存/响应。
        """
        try:
            page_limit = int(limit)
        except (TypeError, ValueError):
            page_limit = 20
        page_limit = max(1, min(page_limit, 30))
        before = 0
        if before_seq is not None:
            try:
                before = int(before_seq)
            except (TypeError, ValueError):
                before = 0
        with self.read() as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) FROM segment WHERE room_id = ?", (room_id,)
            ).fetchone()
            total = int(total_row[0] or 0) if total_row else 0
            # 2026-12-30：时间线代次（删图撤气泡等就地修改时 +1，前端据此整页重拉）
            epoch = self._timeline_epoch_of(conn)
            sql = "SELECT * FROM segment WHERE room_id = ?"
            params: List[Any] = [room_id]
            if not include_voided:
                sql += " AND voided = 0"
            if before > 0:
                sql += " AND seq < ?"
                params.append(before)
            sql += " ORDER BY seq DESC LIMIT ?"
            params.append(page_limit + 1)
            rows = conn.execute(sql, params).fetchall()
        has_more = len(rows) > page_limit
        picked = [dict(row) for row in rows[:page_limit]]
        picked.reverse()
        seg_ids = [str(seg.get("segment_id") or "") for seg in picked]
        messages = self.list_messages(
            room_id, include_voided=include_voided, segment_ids=seg_ids
        )
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for msg in messages:
            grouped.setdefault(str(msg.get("segment_id") or ""), []).append(msg)
        segments: List[Dict[str, Any]] = []
        for segment in picked:
            segment_id = str(segment.get("segment_id") or "")
            page_messages = [self._page_message(m) for m in grouped.get(segment_id, [])]
            segments.append(
                {
                    "segment_id": segment_id,
                    "seq": segment.get("seq"),
                    "kind": segment.get("kind") or "normal",
                    "voided": bool(segment.get("voided")),
                    "created_at": segment.get("created_at") or "",
                    "story_offset_sec": segment.get("story_offset_sec"),
                    "messages": page_messages,
                }
            )
        next_before = None
        if has_more and segments:
            try:
                next_before = int(segments[0].get("seq"))
            except (TypeError, ValueError):
                next_before = None
        return {
            "segments": segments,
            "has_more": has_more,
            "next_before_seq": next_before,
            "total": total,
            "epoch": epoch,
        }

    def list_timeline_delta(
        self,
        room_id: str,
        since_seq: int,
        limit: int = 30,
        include_voided: bool = True,
    ) -> Dict[str, Any]:
        """时间线增量（轮询用）：返回 seq >= since_seq 的最近 limit 幕。

        ⚠️ 为什么包含 since_seq 本身：Bot 的回复常追加进**已存在的幕**里，
        只取 seq > since_seq 会漏掉当前最新幕新增的消息；返回边界幕 + 之后新幕，
        前端按 seq 合并即可。返回 ``{segments, delta, delta_has_more, total, latest_seq}``。
        """
        try:
            page_limit = int(limit)
        except (TypeError, ValueError):
            page_limit = 30
        page_limit = max(1, min(page_limit, 30))
        try:
            since = int(since_seq)
        except (TypeError, ValueError):
            since = 0
        with self.read() as conn:
            stat = conn.execute(
                "SELECT COUNT(*), MAX(seq) FROM segment WHERE room_id = ?", (room_id,)
            ).fetchone()
            total = int(stat[0] or 0) if stat else 0
            latest_seq = int(stat[1] or 0) if stat and stat[1] is not None else 0
            epoch = self._timeline_epoch_of(conn)  # 2026-12-30：时间线代次
            sql = "SELECT * FROM segment WHERE room_id = ? AND seq >= ?"
            params: List[Any] = [room_id, since]
            if not include_voided:
                sql += " AND voided = 0"
            sql += " ORDER BY seq DESC LIMIT ?"
            params.append(page_limit + 1)
            rows = conn.execute(sql, params).fetchall()
        delta_has_more = len(rows) > page_limit
        picked = [dict(row) for row in rows[:page_limit]]
        picked.reverse()
        seg_ids = [str(seg.get("segment_id") or "") for seg in picked]
        messages = self.list_messages(
            room_id, include_voided=include_voided, segment_ids=seg_ids
        )
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for msg in messages:
            grouped.setdefault(str(msg.get("segment_id") or ""), []).append(msg)
        segments: List[Dict[str, Any]] = []
        for segment in picked:
            segment_id = str(segment.get("segment_id") or "")
            page_messages = [self._page_message(m) for m in grouped.get(segment_id, [])]
            segments.append(
                {
                    "segment_id": segment_id,
                    "seq": segment.get("seq"),
                    "kind": segment.get("kind") or "normal",
                    "voided": bool(segment.get("voided")),
                    "created_at": segment.get("created_at") or "",
                    "story_offset_sec": segment.get("story_offset_sec"),
                    "messages": page_messages,
                }
            )
        return {
            "segments": segments,
            "delta": True,
            "delta_has_more": delta_has_more,
            "total": total,
            "latest_seq": latest_seq,
            "epoch": epoch,
        }

    # ── 聊天室状态快照（房间 / 群员 / 两个上游名单）────────────────────
    # ⚠️ 为什么用「整体快照」而不是逐表增量：这套状态很小（几个房间 + 十几个群员），
    #    整体写一次最简单，也**天然一致**（不会出现房间写了成员没写）。
    # ⚠️ 为什么要存：插件**每次重载都会丢内存态**（宿主改 .py 就重载）⇒
    #    用户加的 Bot、建的房间、重排的顺序全没了。

    def mark_rooms_deleted(self, room_ids: Sequence[str]) -> Dict[str, Any]:
        """记下被解散的房间（**墓碑**），挡住陈旧内存态把它们写回来。

        ⚠️ **为什么需要**：``save_state`` 是覆盖式写（先 DELETE 再全量 INSERT）。
        别的 Bot 进程的内存里还留着被解散的房间，它们一旦做写操作
        （``persist_state``），房间就会被**复活** —— 幽灵房间：页面还在，
        宿主聊天流已经删了。⇒ 墓碑只增不减（room_id 唯一，重建同名房间也是新 id）。
        """
        ids: List[str] = []
        for rid in room_ids or []:
            rid = str(rid or "").strip()
            if rid and rid not in ids:
                ids.append(rid)
        if not ids:
            return {"ok": True, "marked": []}
        with self.write() as conn:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'deleted_rooms'"
            ).fetchone()
            try:
                current = list(json.loads(str(row["value"] or ""))) if row else []
            except (TypeError, ValueError):
                current = []
            merged = list(current)
            for rid in ids:
                if rid not in merged:
                    merged.append(rid)
            merged = merged[-500:]  # 只留最近 500 条，防无限增长
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('deleted_rooms', ?)",
                (json.dumps(merged, ensure_ascii=False),),
            )
        return {"ok": True, "marked": ids}

    def save_state(
        self, state: Dict[str, Any], live_bot_ids: Optional[Any] = None,
        baseline_member_ids: Optional[Any] = None,
    ) -> None:
        """把聊天室的房间/群员/名单整体写进账本（覆盖式）。

        ⚠️ **被解散的房间不许被陈旧内存态写回来**（跨进程）：
        账本里的房间行被物理删掉后，别的 Bot 进程的 ``self._rooms`` 还留着它；
        那些进程一旦做写操作，覆盖式写会把房间**复活** ⇒ 用墓碑拦（见
        ``mark_rooms_deleted``），写回时直接跳过它们。

        ★ 2026-12-17：同一类复活还会发生在**已删 Bot 的成员行**上 ——
        别的进程内存里还留着那只 Bot ⇒ 整表覆盖会把它写回来。调用方传入
        ``live_bot_ids``（非空才生效）⇒ 这里先把它们的成员行与名单项滤掉。
        """
        rooms = state.get("rooms") or []
        members = state.get("members") or []
        my_roles = state.get("my_role_order") or []
        peers = state.get("peer_order") or []
        peers_custom = state.get("peer_order_custom") or []
        live = {str(x) for x in (live_bot_ids or []) if str(x)} if live_bot_ids else set()
        if live:
            import re as _re
            dead_member_ids: Set[str] = set()
            kept_members = []
            for member in members:
                bid = str(member.get("bot_id") or "")
                if _re.match(r"^[0-9a-f]{32}$", bid) and bid not in live:
                    dead_member_ids.add(str(member.get("member_id") or ""))
                    continue
                kept_members.append(member)
            members = kept_members
            my_roles = [m for m in my_roles if str(m) not in dead_member_ids]
            peers = [m for m in peers if str(m) not in dead_member_ids]
            peers_custom = [m for m in peers_custom if str(m) not in dead_member_ids]
        with self.write() as conn:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'deleted_rooms'"
            ).fetchone()
            try:
                tombstones = set(json.loads(str(row["value"] or ""))) if row else set()
            except (TypeError, ValueError):
                tombstones = set()
            # 2026-12-24 修复：不再整表 DELETE member；只删“基线里存在、本次快照已移除”的成员，
            # 其他进程在基线之后新增的成员保留（避免跨进程丢成员/角色复活）。
            snapshot_member_ids = {
                str(m.get("member_id") or "") for m in members if str(m.get("member_id") or "")
            }
            existing_member_ids = {
                str(r[0] or "") for r in conn.execute("SELECT member_id FROM member").fetchall()
            }
            preserved_list_rows = []
            if baseline_member_ids is None:
                delete_member_ids = existing_member_ids - snapshot_member_ids
            else:
                baseline = {str(x) for x in baseline_member_ids if str(x)}
                delete_member_ids = (baseline & existing_member_ids) - snapshot_member_ids
                preserved_ids = existing_member_ids - baseline - snapshot_member_ids
                if preserved_ids:
                    preserved_list_rows = [
                        (str(r[0]), str(r[1]), int(r[2] or 0))
                        for r in conn.execute(
                            "SELECT list_id, member_id, sort_order FROM member_list"
                        ).fetchall()
                        if str(r[1]) in preserved_ids
                    ]
            for _mid in delete_member_ids:
                conn.execute("DELETE FROM member WHERE member_id = ?", (_mid,))
                conn.execute("DELETE FROM character_appearance WHERE member_id = ?", (_mid,))
                conn.execute("DELETE FROM character_dynamic_appearance WHERE member_id = ?", (_mid,))
            conn.execute("DELETE FROM member_list")
            for room in rooms:
                if str(room.get("room_id") or "") in tombstones:
                    # 已解散的房间：陈旧内存态带来的复活请求，忽略。
                    continue
                # ⚠️ **只覆盖本进程自己那份房间的行**（2026-12-06，不再整表清空）：
                #    账本是**多进程共享**的 ⇒ 整表 DELETE 会把别的进程新建的房间、
                #    别的进程加的群员**抹掉**（跨进程丢房间 / 丢成员，
                #    「退群后零投递」会因此误伤别人）。
                rid = str(room.get("room_id") or "")
                conn.execute("DELETE FROM room_member WHERE room_id = ?", (rid,))
                conn.execute("DELETE FROM room WHERE room_id = ?", (rid,))
                conn.execute(
                    "INSERT OR REPLACE INTO room(room_id, name, mode, group_id, created_at, config_json)"
                    " VALUES (?,?,?,?,?,?)",
                    (
                        rid,
                        str(room.get("name") or ""),
                        str(room.get("mode") or "stage"),
                        str(room.get("group_id") or ""),
                        str(room.get("created_at") or ""),
                        json.dumps(
                            _decode_config_json(room.get("config_json")),
                            ensure_ascii=False,
                        ),
                    ),
                )
            for member in members:
                conn.execute(
                    "INSERT OR REPLACE INTO member(member_id, kind, display_name, avatar,"
                    " persona_label, sort_order, bot_id, platform, account, status,"
                    " last_active_at, created_at, puppet, puppet_pin)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(member.get("member_id") or ""),
                        str(member.get("kind") or "user_role"),
                        str(member.get("display_name") or ""),
                        str(member.get("avatar") or ""),
                        str(member.get("persona_label") or ""),
                        int(member.get("sort_order") or 0),
                        str(member.get("bot_id") or ""),
                        str(member.get("platform") or ""),
                        str(member.get("account") or ""),
                        str(member.get("status") or ""),
                        float(member.get("last_active_at") or 0),
                        str(member.get("created_at") or ""),
                        1 if member.get("puppet") else 0,
                        1 if member.get("puppet_pin") else 0,
                    ),
                )
            for list_id, order in (
                ("my_roles", my_roles), ("peers", peers),
                ("peer_order_custom", peers_custom),
            ):
                for index, member_id in enumerate(order):
                    conn.execute(
                        "INSERT OR REPLACE INTO member_list(list_id, member_id, sort_order)"
                        " VALUES (?,?,?)",
                        (list_id, str(member_id), index),
                    )
            for list_id, member_id, sort_order in preserved_list_rows:
                conn.execute(
                    "INSERT OR IGNORE INTO member_list(list_id, member_id, sort_order)"
                    " VALUES (?,?,?)",
                    (list_id, member_id, sort_order),
                )
            for room in rooms:
                for index, member_id in enumerate(room.get("member_ids") or []):
                    conn.execute(
                        "INSERT OR REPLACE INTO room_member(room_id, member_id, sort_order)"
                        " VALUES (?,?,?)",
                        (str(room.get("room_id") or ""), str(member_id), index),
                    )
            # ⚠️ **存过快照的标记**（room 表为空 ≠ 从未存过，见 load_state）
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('has_state', '1')"
            )

    def load_state(self) -> Optional[Dict[str, Any]]:
        """读回聊天室状态；账本里没有 ⇒ 返回 None（调用方保留出厂假数据）。

        ⚠️ **「房间被删光」也是一份合法状态**（2026-11-26 用户拍板：允许删到零）——
        不能拿「room 表为空」当「从未存过」的判据，否则删光后一重载，
        出厂演示房间会被当成首次运行**重新迁回账本**（比不让删还糟）。
        ⇒ 用 meta 表的 ``has_state`` 标记区分（save_state 落笔时打上）。
        """
        has_state = bool(self.get_meta("has_state"))
        with self.read() as conn:
            rooms = [dict(r) for r in conn.execute("SELECT * FROM room").fetchall()]
            if not rooms and not has_state:
                return None
            members = [dict(r) for r in conn.execute("SELECT * FROM member").fetchall()]
            # 2026-12-12 傀儡Bot：DB 里是 0/1，还原成 bool 给内存成员用
            #   puppet_pin = 曾转过傀儡的常驻标记（还原不清除，聊天流/相通组永久保留）
            for m in members:
                m["puppet"] = bool(m.get("puppet"))
                m["puppet_pin"] = bool(m.get("puppet_pin"))
            room_members = [
                dict(r) for r in conn.execute(
                    "SELECT room_id, member_id FROM room_member ORDER BY room_id, sort_order"
                ).fetchall()
            ]
            lists: Dict[str, List[str]] = {}
            for row in conn.execute("SELECT DISTINCT list_id FROM member_list").fetchall():
                lists[str(row["list_id"])] = [
                    str(r["member_id"]) for r in conn.execute(
                        "SELECT member_id FROM member_list WHERE list_id = ? ORDER BY sort_order",
                        (row["list_id"],),
                    ).fetchall()
                ]
        grouped: Dict[str, List[str]] = {}
        for row in room_members:
            grouped.setdefault(str(row["room_id"]), []).append(str(row["member_id"]))
        for room in rooms:
            room["member_ids"] = grouped.get(str(room["room_id"]), [])
            # ⚠️⚠️⚠️ **必须把 config_json 解析回 dict** ——
            #    不解析 ⇒ 拿到的是**未解码的 TEXT 字符串**，
            #    下次 save_state 又对它 json.dumps 一次 ⇒ **每轮存/取长度翻倍**。
            #    实测：原始 "{}" 经过 28 轮往返变成 **512 MiB** 的转义串，
            #    3 个房间把共享账本撑到 **1.6 GB** ⇒ bootstrap 读账本直接超时
            #    （实测：timeline 30ms / errors 4.8s / bootstrap 10s ERR）。
            #    根因是**存/取不对称**：存的时候 dumps，读的时候不 loads。
            room["config_json"] = _decode_config_json(room.get("config_json"))
        return {
            "rooms": rooms,
            "members": members,
            "my_role_order": lists.get("my_roles", []),
            "peer_order": lists.get("peers", []),
        }

    def touch_bot_status(self, bot_id: str) -> bool:
        """心跳打卡：只刷新 ``updated_at``，**不碰状态/头像/风格**。

        页面据此判活：太久没打卡 ⇒ Bot 进程可能崩了（哪怕账本状态还写着 ready、
        registry 的 desired_state 还是 running）。返回 True 表示确实更新了一行。
        """
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE bot_status SET updated_at=? WHERE bot_id=?",
                (_now(), str(bot_id)),
            )
        return bool(cur.rowcount)

    def get_bot_status(self, bot_id: str) -> Optional[Dict[str, Any]]:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM bot_status WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        return _status_row_to_dict(row) if row else None

    def list_bot_status(self) -> List[Dict[str, Any]]:
        """所有 Bot 自报的状态（没上报过的不会出现在这里）。"""
        _key = ("list_bot_status",)
        _hit = self._read_cache_get(_key)
        if _hit is not None:
            return [dict(r) for r in _hit]
        with self.read() as conn:
            rows = conn.execute("SELECT * FROM bot_status ORDER BY bot_id").fetchall()
        out = [_status_row_to_dict(row) for row in rows]
        self._read_cache_put(_key, out)
        return [dict(r) for r in out]

    # ── 跨 Bot 媒体生成闸门（2026-12-15）────────────────────────────────
    # 语义 = 有限并发槽（默认 image/voice 各 1） + FIFO 排队 + 租约续期。
    # 所有操作都在账本的专属单线程里跑（ledger.run），事务只有几条 SQL，很短。

    def media_gate_try_acquire(
        self,
        gate: str,
        holder_id: str,
        bot_id: str = "",
        label: str = "",
        limit: int = 1,
        lease_seconds: float = 90.0,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """尝试取得闸门槽位（**原子**）：排队 → 有空槽且轮到我 ⇒ 升级为持有者。

        返回::

            {"acquired": True, "holders": n}
            {"acquired": False, "holders": n, "ahead": m, "limit": k}

        - 已是持有者 ⇒ 续租并返回 acquired（幂等）；
        - 每次都续一下自己在队列里的租约（等待期间不太可能被当过期清掉）；
        - 过期的 holder / wait 行先清掉（进程崩溃、被杀后最多等一个租约周期）；
        - 遗留 ``readonly`` 分支（现行恒 False，原 mock 演示用）⇒ 直接放行，不写库。
        """
        gate_s = str(gate or "").strip()
        hid = str(holder_id or "").strip()
        if not gate_s or not hid:
            return {"acquired": False, "error": "缺 gate 或 holder_id"}
        if self._readonly:
            return {"acquired": True, "holders": 0, "readonly": True}
        limit_i = _clamp_int(limit, 1, 64, 1)
        lease = max(5.0, float(lease_seconds or 90.0))
        now_t = float(now if now is not None else time.time())
        label_s = str(label or "")[:120]
        bot_s = str(bot_id or "")
        with self.write() as conn:
            conn.execute(
                "DELETE FROM media_gate_holder WHERE gate = ? AND lease_until < ?",
                (gate_s, now_t),
            )
            conn.execute(
                "DELETE FROM media_gate_wait WHERE gate = ? AND lease_until < ?",
                (gate_s, now_t),
            )
            held = conn.execute(
                "SELECT 1 FROM media_gate_holder WHERE gate = ? AND holder_id = ?",
                (gate_s, hid),
            ).fetchone()
            if held:
                conn.execute(
                    "UPDATE media_gate_holder SET lease_until = ?"
                    " WHERE gate = ? AND holder_id = ?",
                    (now_t + lease, gate_s, hid),
                )
                holders = int(conn.execute(
                    "SELECT COUNT(*) FROM media_gate_holder WHERE gate = ? AND lease_until >= ?",
                    (gate_s, now_t),
                ).fetchone()[0])
                return {"acquired": True, "holders": holders}
            wrow = conn.execute(
                "SELECT wait_id FROM media_gate_wait WHERE gate = ? AND holder_id = ?",
                (gate_s, hid),
            ).fetchone()
            if wrow:
                wait_id = int(wrow["wait_id"])
                conn.execute(
                    "UPDATE media_gate_wait SET lease_until = ? WHERE wait_id = ?",
                    (now_t + lease, wait_id),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO media_gate_wait"
                    "(gate, holder_id, bot_id, label, enqueued_at, lease_until)"
                    " VALUES(?,?,?,?,?,?)",
                    (gate_s, hid, bot_s, label_s, now_t, now_t + lease),
                )
                wait_id = int(cur.lastrowid)
            holders = int(conn.execute(
                "SELECT COUNT(*) FROM media_gate_holder WHERE gate = ? AND lease_until >= ?",
                (gate_s, now_t),
            ).fetchone()[0])
            head = conn.execute(
                "SELECT wait_id FROM media_gate_wait WHERE gate = ? ORDER BY wait_id ASC LIMIT 1",
                (gate_s,),
            ).fetchone()
            ahead = int(conn.execute(
                "SELECT COUNT(*) FROM media_gate_wait WHERE gate = ? AND wait_id < ?",
                (gate_s, wait_id),
            ).fetchone()[0])
            if holders < limit_i and head is not None and int(head["wait_id"]) == wait_id:
                conn.execute("DELETE FROM media_gate_wait WHERE wait_id = ?", (wait_id,))
                conn.execute(
                    "INSERT INTO media_gate_holder"
                    "(gate, holder_id, bot_id, label, acquired_at, lease_until)"
                    " VALUES(?,?,?,?,?,?)",
                    (gate_s, hid, bot_s, label_s, now_t, now_t + lease),
                )
                return {"acquired": True, "holders": holders + 1}
            return {"acquired": False, "holders": holders, "ahead": ahead, "limit": limit_i}

    def media_gate_renew(
        self,
        gate: str,
        holder_id: str,
        lease_seconds: float = 90.0,
        now: Optional[float] = None,
    ) -> bool:
        """持有者续租。返回 False = 槽位已不在（租约过期被回收/被释放）。"""
        gate_s = str(gate or "").strip()
        hid = str(holder_id or "").strip()
        if not gate_s or not hid:
            return False
        if self._readonly:
            return True
        lease = max(5.0, float(lease_seconds or 90.0))
        now_t = float(now if now is not None else time.time())
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE media_gate_holder SET lease_until = ?"
                " WHERE gate = ? AND holder_id = ?",
                (now_t + lease, gate_s, hid),
            )
            return bool(cur.rowcount)

    def media_gate_release(self, gate: str, holder_id: str) -> bool:
        """释放槽位（持有者离开）并清掉自己的排队行（等待者放弃时也可调）。"""
        gate_s = str(gate or "").strip()
        hid = str(holder_id or "").strip()
        if not gate_s or not hid:
            return False
        if self._readonly:
            return True
        with self.write() as conn:
            c1 = conn.execute(
                "DELETE FROM media_gate_holder WHERE gate = ? AND holder_id = ?",
                (gate_s, hid),
            )
            conn.execute(
                "DELETE FROM media_gate_wait WHERE gate = ? AND holder_id = ?",
                (gate_s, hid),
            )
            return bool(c1.rowcount)

    def media_gate_abandon_wait(self, gate: str, holder_id: str) -> bool:
        """等待者退出队列（超时/被取消）—— 不碰 holder 表（还没拿到槽）。"""
        gate_s = str(gate or "").strip()
        hid = str(holder_id or "").strip()
        if not gate_s or not hid or self._readonly:
            return False
        with self.write() as conn:
            cur = conn.execute(
                "DELETE FROM media_gate_wait WHERE gate = ? AND holder_id = ?",
                (gate_s, hid),
            )
            return bool(cur.rowcount)

    def media_gate_expire_wait(self, gate: str, holder_id: str, now: Optional[float] = None) -> bool:
        """删不掉排队行时的兜底：把它的租约压到此刻，下一次 acquire 会清掉。

        F-12：``media_gate_abandon_wait`` 撞锁失败时，旧排队行会堵 FIFO
        一个 lease 周期（默认 90s）。这里只改 lease_until，不新增行。
        """
        gate_s = str(gate or "").strip()
        hid = str(holder_id or "").strip()
        if not gate_s or not hid or self._readonly:
            return False
        now_t = float(now) if now is not None else time.time()
        with self.write() as conn:
            cur = conn.execute(
                "UPDATE media_gate_wait SET lease_until = ? WHERE gate = ? AND holder_id = ?",
                (now_t, gate_s, hid),
            )
            return bool(cur.rowcount)

    def media_gate_state(self, gate: str, now: Optional[float] = None) -> Dict[str, Any]:
        """调试/单测用：看一眼当前持有者与等待队列。"""
        gate_s = str(gate or "").strip()
        now_t = float(now if now is not None else time.time())
        with self.read() as conn:
            holders = conn.execute(
                "SELECT * FROM media_gate_holder WHERE gate = ? AND lease_until >= ? ORDER BY acquired_at",
                (gate_s, now_t),
            ).fetchall()
            waiters = conn.execute(
                "SELECT * FROM media_gate_wait WHERE gate = ? AND lease_until >= ? ORDER BY wait_id",
                (gate_s, now_t),
            ).fetchall()
        return {
            "gate": gate_s,
            "holders": [dict(r) for r in holders],
            "waiters": [dict(r) for r in waiters],
        }


def _status_row_to_dict(row: Any) -> Dict[str, Any]:
    """``bot_status`` 行 → dict（把 1/0 还原成 True/False/None）。"""
    data = dict(row)
    for field in ("handshake_ok", "style_fixed"):
        value = data.get(field)
        data[field] = None if value is None else bool(value)
    return data


def _is_locked(exc: Exception) -> bool:
    """判断是不是「数据库被锁」这类**可以重试**的错误。"""
    text = str(exc).lower()
    return "locked" in text or "busy" in text

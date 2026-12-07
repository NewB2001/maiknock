# -*- coding: utf-8 -*-
"""麦麦聊天室 · custom（自定义/样板间）只读剧本数据源。

**定位**：给用户做「样板间」截图展示用 —— 数据完全可以自己编，谁在哪个群/私聊
说了什么、配什么图/语音，全部由 ``mock_media/script.json`` 决定。

**只读纪律**（用户 2026-12-07 明确拍板）：
  · 本模块**只读** script.json 和 mock_media/ 下的素材文件，**永不写回**。
  · 前端的点击/输入只改内存/临时账本，碰不到剧本文件与真实账本。
  · 剧本文件写错/缺失 ⇒ 静默退回空剧本 + 页面提示，不让插件崩。

**消息里的媒体字段**：``image`` / ``voice`` 填相对 ``mock_media/`` 的路径，
例如 ``pics/a.png`` / ``voices/hi.wav``。读出来转 data URI 直接塞进消息，
前端按既有媒体气泡渲染（不需要新前端代码）。

BY DESIGN：不联网、无宿主依赖，只用标准库，可离线单测。
"""
from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_LOGGER = logging.getLogger("plugin.maiknock.custom_data")

#: 剧本文件（跟素材同目录，方便用户「编辑一个目录」就能改全部展示内容）
SCRIPT_NAME = "script.json"
# 2026-12-07：所有实例（Bot1/Bot2/归档）共读**主插件目录**这一份剧本 ——
# 用户只编辑一个文件，7 处得到同一份样板数据；素材相对路径也基于这个目录。
def _shared_media_dir() -> Path:
    """向上找 MaiBot 根（同时含 host/ 与 bots/ 的那一层），统一读主插件剧本。

     archives / bots/<id> 实例目录下也有 mock_media，但**刻意不读**——
     这样用户只需编辑一份 script.json，7 处实例看到同一份样板数据。
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "host").is_dir() and (parent / "bots").is_dir():
            shared = parent / "plugins" / "maiknock" / "chatroom" / "mock_media"
            if shared.is_dir():
                return shared
    return here.parent / "mock_media"      # 兜底：孤立部署时读自己旁边


_SHARED_MEDIA_DIR = _shared_media_dir()
_SCRIPT_PATH = _SHARED_MEDIA_DIR / SCRIPT_NAME

#: 媒体扩展名 → MIME（跟 mock_data 保持同一套白名单）
_IMAGE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp",
}
_AUDIO_MIME = {
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
}

_KIND_USER = "user_role"
_KIND_BOT = "bot"


def script_path() -> Path:
    """剧本文件路径（暴露给页面提示用）。"""
    return _SCRIPT_PATH


def media_dir() -> Path:
    """素材根目录（暴露给页面提示用）。"""
    return _SHARED_MEDIA_DIR


def _safe_rel(raw: Any) -> Optional[Path]:
    """把用户填的相对路径限制在 mock_media/ 内，拒绝绝对路径与 .. 穿越。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    rel = Path(raw.strip().replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts:
        return None
    return rel


def _media_uri(raw: Any, mime_by_ext: Dict[str, str]) -> Optional[str]:
    """相对路径 → data URI；文件缺失/扩展名不对 ⇒ None（静默跳过媒体）。"""
    rel = _safe_rel(raw)
    if rel is None:
        return None
    mime = mime_by_ext.get(rel.suffix.lower())
    if not mime:
        return None
    try:
        data = (_SHARED_MEDIA_DIR / rel).read_bytes()
    except OSError:
        return None
    return "data:%s;base64,%s" % (mime, base64.b64encode(data).decode())


def _kind_of(value: Any) -> str:
    return _KIND_BOT if str(value or "").strip().lower() in ("bot", "麦麦bot", "maibot") else _KIND_USER


def load_script() -> Tuple[Dict[str, Any], Optional[str]]:
    """读取并返回规范化剧本。

    Returns:
        ``(data, error)`` —— data 恒为 dict（出错也是空结构），error 为 None 或人话错误。
        调用方即使拿到 error 也能安全渲染（空房间/空时间线）。
    """
    empty: Dict[str, Any] = {"members": [], "rooms": [], "segments": [], "private": []}
    if not _SCRIPT_PATH.is_file():
        return empty, "剧本文件不存在：%s" % _SCRIPT_PATH
    try:
        raw = json.loads(_SCRIPT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return empty, "剧本读取失败（%s）：%s" % (SCRIPT_NAME, exc)
    if not isinstance(raw, dict):
        return empty, "剧本格式错误：顶层必须是对象"

    # ---- 成员（名字是剧本里的主键，脚本里各处用 who 引用）----
    members: List[Dict[str, Any]] = []
    by_name: Dict[str, Dict[str, Any]] = {}
    for i, item in enumerate(raw.get("members") or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in by_name:
            continue
        kind = _kind_of(item.get("kind"))
        member: Dict[str, Any] = {
            "member_id": "custom_%s_%d" % (kind, i + 1),
            "kind": kind,
            "display_name": name,
            "persona_label": str(item.get("persona") or name),
            "sort_order": i + 1,
            "status": "ready" if kind == _KIND_BOT else None,
            "status_label": "" if kind == _KIND_BOT else "我饰演",
            # 样板 Bot 需要一个稳定 bot_id：私聊线程反查 (peer, my) 靠 delivery.target_bot_id
            "bot_id": ("custom_bot_%d" % (i + 1)) if kind == _KIND_BOT else None,
            "bot_name": str(item.get("bot_name") or "") if kind == _KIND_BOT else None,
            "avatar": str(item.get("avatar") or ("🤖" if kind == _KIND_BOT else "🧑")),
            "editable": kind == _KIND_USER,
        }
        members.append(member)
        by_name[name] = member

    _voice_counter = [0]

    def msg_of(row: Any, seq_index: int) -> Optional[Dict[str, Any]]:
        if not isinstance(row, dict):
            return None
        who = str(row.get("who") or "").strip()
        member = by_name.get(who)
        text = str(row.get("text") or "").strip()
        image = _media_uri(row.get("image"), _IMAGE_MIME)
        voice = _media_uri(row.get("voice"), _AUDIO_MIME)
        if member is None and not image and not voice:
            return None
        speaker = member or {
            "member_id": "custom_unknown", "kind": _KIND_BOT,
            "display_name": who or "旁白", "avatar": "📖",
        }
        msg: Dict[str, Any] = {
            "message_id": "custom_%d_%d" % (seq_index, len(str(row)) % 100000),
            "speaker_member_id": speaker["member_id"],
            "speaker_name": speaker["display_name"],
            "speaker_kind": speaker["kind"],
            "kind": "line" if speaker["kind"] == _KIND_USER else "reply",
            "content": text,
            "time": str(row.get("time") or "00:00:00"),
        }
        if image:
            msg["emoji_data"] = image           # 账本 message 行的图片列（既有前端渲染路径）
        if voice:
            # 语音走 voice_id + voice_blob 表（账本标准口径），id 稳定可复现
            _voice_counter[0] += 1
            vid = "custom_voice_%d" % _voice_counter[0]
            msg["voice_id"] = vid
            msg["voice_data"] = voice           # 同时内联一份，兼容前端直读路径
        return msg

    # ---- 房间（按名字建，成员名必须在 members 里声明过）----
    rooms: List[Dict[str, Any]] = []
    room_by_name: Dict[str, Dict[str, Any]] = {}
    for i, item in enumerate(raw.get("rooms") or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in room_by_name:
            continue
        ids = []
        for who in item.get("members") or []:
            m = by_name.get(str(who).strip())
            if m and m["member_id"] not in ids:
                ids.append(m["member_id"])
        room = {
            "room_id": "custom_room_%d" % (i + 1),
            "name": name,
            "mode": "stage",
            "created_at": str(item.get("created_at") or "2026-01-01 00:00"),
            "member_ids": ids,
        }
        rooms.append(room)
        room_by_name[name] = room

    # ---- 群聊时间线（每条 segment 用 room 名字挂到对应房间）----
    segments: List[Dict[str, Any]] = []
    for i, item in enumerate(raw.get("segments") or []):
        if not isinstance(item, dict):
            continue
        room = room_by_name.get(str(item.get("room") or "").strip())
        if room is None:
            continue
        msgs = [m for m in (msg_of(row, i + 1) for row in (item.get("messages") or [])) if m]
        if not msgs:
            continue
        segments.append({
            "room_id": room["room_id"],
            "seq": int(item.get("seq") or i + 1),
            "kind": str(item.get("kind") or "normal"),
            "voided": False,
            "created_at": str(item.get("created_at") or "2026-01-01 00:00:00"),
            "messages": msgs,
        })

    # ---- 私聊（peer=Bot 名，role=我方角色名；thread_id 跟真模式同款拼法）----
    private: List[Dict[str, Any]] = []
    for i, item in enumerate(raw.get("private") or []):
        if not isinstance(item, dict):
            continue
        peer = by_name.get(str(item.get("peer") or "").strip())
        role = by_name.get(str(item.get("role") or "").strip())
        if peer is None or role is None:
            continue
        msgs = [m for m in (msg_of(row, i + 1) for row in (item.get("messages") or [])) if m]
        if not msgs:
            continue
        private.append({
            "thread_id": "private_%s_%s" % (peer["member_id"], role["member_id"]),
            "peer_member_id": peer["member_id"],
            "my_member_id": role["member_id"],
            "seq": int(item.get("seq") or i + 1),
            "messages": msgs,
        })

    return {
        "members": members,
        "rooms": rooms,
        "segments": segments,
        "private": private,
    }, None

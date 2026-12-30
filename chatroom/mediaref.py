# -*- coding: utf-8 -*-
"""麦麦聊天室 · 大媒体分片搬运策略（2026-11-29）。

**病根**：宿主给 WebUI 页面搬数据的单条 JSON 上限 **512 KiB**（实测报
「JSON 超过 512 KiB」）；以前图片/语音的 base64 整段塞进一条 JSON ⇒
图一大就炸（2026-11-29 用户 2.7 MB 实图踩雷）。

**解法**（与麦麦手账 trial.py 同款，已在本生态验证）：
* 小媒体（data URI ≤ ``MEDIA_INLINE_MAX_CHARS``）**照旧内联**——行为零变化；
* 大媒体改带 ``emoji_ref`` / ``voice_ref`` + 分片数，前端按片取、拼回原串；
* 每片 ≤ ``MEDIA_CHUNK_CHARS``，单独一条 JSON ⇒ 永不顶到 512 KiB 上限。

**纯逻辑模块**：无 IO、无宿主依赖 ⇒ 可离线单测。
媒体 ID 词法（解析见 :func:`parse_media_id`）：
* ``mock-img-N`` / ``mock-voice-N`` / ``mock-emoji-N`` —— mock 素材池第 N 张/段
  （1-based；emoji 池是真实表情包库 ``data/emoji/``）；
* ``msg:<message_id>`` —— 真消息的 emoji_data（账本 message 表）；
* ``thumb:<message_id>`` —— 真消息图片的缩略图（由账本 emoji_data 现算并缓存）；
* ``voice:<voice_id>`` —— 真语音（voice_blob 表）；``tts-preview:<hash>`` —— 10 分钟内有效的临时试听媒体。
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

#: 小媒体直传上限（base64 data URI 的字符数）。
#: 2026-12-05：从 300000 下调到 60000 —— 多条线程聚合时，
#: 单条 300K 以内虽各自合规，合起来仍会顶爆宿主 512 KiB（实测私聊 553 KiB ⇒ 502）。
#: 超过就走分片，前端已支持 emoji_ref / emoji_chunks。
MEDIA_INLINE_MAX_CHARS = 60_000

#: 单片最大字符数（含 data: 前缀的整串切片）。
#: 参照麦麦手账 CHUNK_SIZE=240000：单片 JSON 独立落在 512 KiB 预算内。
MEDIA_CHUNK_CHARS = 240_000


def media_chunk_count(data_uri: str) -> int:
    """整串 data URI 要切成几片（至少 1）。"""
    return max(1, math.ceil(len(data_uri) / MEDIA_CHUNK_CHARS))


def media_chunk(data_uri: str, index: int) -> Optional[str]:
    """取第 index 片（0-based）。越界/负数返回 None。纯函数。"""
    total = media_chunk_count(data_uri)
    if not isinstance(index, int) or isinstance(index, bool):
        return None
    if index < 0 or index >= total:
        return None
    start = index * MEDIA_CHUNK_CHARS
    return data_uri[start:start + MEDIA_CHUNK_CHARS]


def pack_media(data_uri: str, ref: str, prefix: str = "") -> dict:
    """大媒体的引用字段（拼进消息行/计划行）。

    ``prefix="emoji_"`` => ``{"emoji_ref": ..., "emoji_chunks": ...}``。
    小媒体不走这里——调用方先比 ``MEDIA_INLINE_MAX_CHARS`` 决定内联还是引用。
    """
    return {
        f"{prefix}ref": ref,
        f"{prefix}chunks": media_chunk_count(data_uri),
    }


def is_inline(data_uri: str) -> bool:
    """小媒体直传、大媒体走分片的判定。"""
    return len(data_uri) <= MEDIA_INLINE_MAX_CHARS


def parse_media_id(media_id: str) -> Optional[Tuple[str, str]]:
    """拆媒体 ID -> (类别, 参数)；不认识返回 None。

    * ``mock-img-3``   -> ``("mock-img", "3")``
    * ``mock-voice-1`` -> ``("mock-voice", "1")``
    * ``mock-emoji-2`` -> ``("mock-emoji", "2")``
    * ``msg:abc``      -> ``("msg", "abc")``
    * ``thumb:abc``    -> ``("thumb", "abc")``
    * ``voice:abc``    -> ``("voice", "abc")``
    * ``tts-preview:abc`` -> ``("tts-preview", "abc")``
* ``art-history:<job_id>`` -> 绘图插件总账中的历史图片。
* ``ref:<sha256>`` -> 造型参考图（2026-12-30 图生图：衣橱 / 角色造型 / 随剧情变化的参考图）。
"""
    mid = str(media_id or "")
    if mid.startswith("mock-img-"):
        n = mid[len("mock-img-"):]
        return ("mock-img", n) if n.isdigit() and int(n) >= 1 else None
    if mid.startswith("mock-voice-"):
        n = mid[len("mock-voice-"):]
        return ("mock-voice", n) if n.isdigit() and int(n) >= 1 else None
    if mid.startswith("mock-emoji-"):
        n = mid[len("mock-emoji-"):]
        return ("mock-emoji", n) if n.isdigit() and int(n) >= 1 else None
    if mid.startswith("msg:"):
        rest = mid[len("msg:"):]
        return ("msg", rest) if rest else None
    if mid.startswith("thumb:"):
        rest = mid[len("thumb:"):]
        return ("thumb", rest) if rest else None
    if mid.startswith("tts-preview:"):
        rest = mid[len("tts-preview:"):]
        return ("tts-preview", rest) if rest else None
    if mid.startswith("voice:"):
        rest = mid[len("voice:"):]
        return ("voice", rest) if rest else None
    if mid.startswith("art-history:"):
        rest = mid[len("art-history:"):]
        return ("art-history", rest) if rest and len(rest) <= 40 else None
    if mid.startswith("ref:"):
        # 2026-12-30：造型参考图（公账媒体指纹，分片取 data URI 用）
        rest = mid[len("ref:"):].strip().lower()
        if len(rest) == 64 and all(ch in "0123456789abcdef" for ch in rest):
            return ("ref", rest)
        return None
    return None


def data_uri_to_b64(data_uri: str) -> Optional[str]:
    """``data:image/png;base64,XXXX`` → 纯 base64 ``XXXX``（maim image 段要的形状）。

    不是 data URI / 没有逗号分节 ⇒ None。纯函数。
    """
    raw = str(data_uri or "")
    if not raw.startswith("data:") or "," not in raw:
        return None
    head, body = raw.split(",", 1)
    if ";base64" not in head or not body:
        return None
    return body


def build_image_delivery_segments(
    text: str, images_b64: list, start: int = 1
) -> list:
    """一条「文字 + N 张图」投递的 seglist（2026-11-29 用户发图）。

    形状（maim_message seglist 的 data，image 段 data = 纯 base64）::

        [{"type": "text", "data": "正文"},
         {"type": "text", "data": "[图1]"}, {"type": "image", "data": <b64>},
         {"type": "text", "data": "[图2]"}, {"type": "image", "data": <b64>}]

    ⚠️ **「[图N]」标号是给麦麦定序的**：宿主把图片收成 ``[图片：描述]`` 占位，
    不带序号 ⇒ 不标号的话「图2」「第 3 张图片」没法钉到具体哪张图上。
    正文为空 ⇒ 只发图。纯函数。

    :param start: 标号起始值（默认 1）。剧本一幕多行各自成消息时，
          跨行**续号**（第 2 行的首图是「[图3]」）——多条消息里标号唯一，
          「第 3 张图片」才钉得住；私聊单条消息用默认 1 即可。
    """
    segs: list = []
    body = str(text or "").strip()
    if body:
        segs.append({"type": "text", "data": body})
    for offset, b64 in enumerate(images_b64 or []):
        segs.append({"type": "text", "data": f"[图{start + offset}]"})
        segs.append({"type": "image", "data": str(b64)})
    return segs

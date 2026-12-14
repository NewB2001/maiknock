# -*- coding: utf-8 -*-
"""聊天室 · 生图插件解耦层（2026-12-14）。

**设计**：聊天室插件只是「上游阀门」，不该写死任何下游生图插件。
当年把 ``_ART_PLUGIN_ID.generate_image`` 写死是设计缺陷：换/删绘图插件
就得改聊天室代码。这里改成运行时用宿主 ``api.list`` 能力**发现**谁能生图。

**发现规则**（不认插件 ID，认 API 契约）：
1. 插件配置里显式指定 ``image_api_name``（完整名或短名）⇒ 精确优先；
2. 否则在 api.list 结果里挑 name 含 ``generate_image`` / 描述或 metadata
   标了生图的 API；
3. 都找不到 ⇒ 返回空，调用方降级（台词照常、不生图）。

**返回契约**：调用方拿 ``api_name`` + ``version`` 走 ``api.call``，
args 统一 ``{"prompt": ...}``，返回体从 ``data``/直接业务字段里取
``image_base64`` —— 与绘卷现有 ``generate_image`` 接口一致。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

_log = logging.getLogger(__name__)

#: 生图 API 的名字特征（小写匹配）。
_IMAGE_NAME_HINTS = ("generate_image", "gen_image", "text2image", "text_to_image", "draw_image")
#: 描述/metadata 里出现这些词也认定为生图（中文优先）。
_IMAGE_TEXT_HINTS = ("生图", "绘图", "画图", "image generation", "generate image")


def _looks_like_image_api(entry: Dict[str, Any]) -> bool:
    name = str(entry.get("name") or "").lower()
    full = str(entry.get("full_name") or "").lower()
    desc = str(entry.get("description") or "")
    meta = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
    meta_text = " ".join(str(v) for v in meta.values())

    if any(h in name or h in full for h in _IMAGE_NAME_HINTS):
        return True
    blob = (desc + " " + meta_text).lower()
    return any(h.lower() in blob for h in _IMAGE_TEXT_HINTS)


async def discover_image_api(
    ctx: Any, preferred: str = "",
) -> Optional[Dict[str, str]]:
    """发现一个可用的生图 API，返回 ``{"api_name": full_name, "version": ...}``。

    * ``preferred`` = 配置里指定的 API 名（全名如 ``x.y.generate_image`` 或短名
      ``generate_image``）。指定后仍要在 api.list 里核实它确实存在，避免调空。
    * 找不到返回 ``None`` —— 调用方据此降级，绝不影响主流程（台词/回复照常）。
    """
    try:
        res = await ctx.call_capability("api.list")
    except Exception as exc:  # noqa: BLE001
        _log.warning("[聊天室][生图解耦] api.list 失败：%r", exc)
        return None
    apis = res.get("apis") if isinstance(res, dict) else None
    if not isinstance(apis, list) or not apis:
        return None

    # 只认 enabled 的条目（api.list 已按 enabled_only 过滤，这里再兜一道）
    usable = [a for a in apis if isinstance(a, dict) and a.get("enabled", True)]
    if not usable:
        return None

    pref = str(preferred or "").strip().lower()
    if pref:
        for a in usable:
            full = str(a.get("full_name") or "")
            name = str(a.get("name") or "")
            if pref == full.lower() or pref == name.lower() or pref == full.split(".")[-1].lower():
                return {"api_name": full, "version": str(a.get("version") or "1")}
        _log.warning("[聊天室][生图解耦] 配置指定的生图 API %r 不在可用列表里，改自动发现", preferred)

    for a in usable:
        if _looks_like_image_api(a):
            return {
                "api_name": str(a.get("full_name") or ""),
                "version": str(a.get("version") or "1"),
            }
    return None


async def call_image_api(
    ctx: Any, prompt: str, *, preferred: str = "", timeout_ms: int = 300000,
) -> Optional[str]:
    """发现 + 调用生图 API，返回图片 data URI（或 None 表示没图/失败）。

    这是聊天室调用生图的**唯一入口** —— 两处（对方回复配图 / 替我想配图）
    都走这里，换绘图插件只需换 api.list 里注册的实现，聊天室代码不动。
    """
    api = await discover_image_api(ctx, preferred)
    if not api or not api.get("api_name"):
        _log.warning("[聊天室][生图解耦] 没发现可用的生图 API（配置=%r），本次不出图", preferred)
        return None
    try:
        result = await ctx.call_capability(
            "api.call",
            timeout_ms=timeout_ms,
            api_name=api["api_name"],
            version=api.get("version") or "1",
            args={"prompt": prompt},
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("[聊天室][生图解耦] 调生图 API %s 失败：%r", api["api_name"], exc)
        return None

    # 兼容两种包装：api.call 的 ok/data 两层；或绘图插件直接回业务字段。
    payload = result if isinstance(result, dict) else {}
    if isinstance(payload.get("data"), dict):
        payload = payload["data"]
    b64 = str(payload.get("image_base64") or "")
    if not b64:
        return None
    return b64 if b64.startswith("data:") else ("data:image/png;base64," + b64)

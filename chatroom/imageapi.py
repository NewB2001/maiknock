# -*- coding: utf-8 -*-
"""聊天室 · 生图插件解耦层（2026-12-14）。

**设计**：聊天室插件只是「上游阀门」，不该写死任何下游生图插件。
当年把 ``_ART_PLUGIN_ID.generate_image`` 写死是设计缺陷：换/删绘图插件
就得改聊天室代码。这里改成运行时用宿主 ``api.list`` 能力**发现**谁能生图。

**发现规则**（不认插件 ID，认 API 契约；发现动作只在插件加载后的后台循环里跑，
Hook / 生图任务只读发现结果缓存，绝不现场调 api.list）：
1. 插件配置里显式指定 ``image_api_name``（完整名或短名）⇒ 精确优先；
2. 否则在 api.list 结果里挑 name 含 ``generate_image`` / 描述或 metadata
   标了生图的 API；
3. 都找不到 ⇒ 返回空，调用方降级（台词照常、不生图）。

**返回契约**：聊天室调用生图 API 时只取提示词元数据与绘图历史 ID；图片通过绘图插件的历史记录分片读取。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional

_log = logging.getLogger(__name__)

#: 内置生图后端（2026-12-20 合并画图插件后，聊天室生图直接本地调用，不再依赖外部插件）。
#: 由 ChatroomService._imagegen() 创建 ImageGenService 后注入。
_LOCAL_IMAGEGEN: Any = None


def set_local_imagegen(service: Any) -> None:
    """注入聊天室内置生图服务（ChatroomService._imagegen 创建后调用）。"""
    global _LOCAL_IMAGEGEN
    _LOCAL_IMAGEGEN = service


async def _call_local_image_api(
    local: Any, prompt: str, *, prompt_context: str = "roleplay", prompt_language: str = "",
    prompt_style: str = "", model_id: str = "",
    error_out: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """本地直调内置生图（逻辑同原外部 API 返回契约）。

    ``error_out``（2026-12-23）：可选字典，失败时回填 ``error_out["error"]`` =
    下游失败原文 ⇒ 调用方（如傀儡「替我想」）能把原因写进顶部通知栏，不再静默。
    """
    try:
        payload = await local.generate_image(
            prompt, model_id=model_id, prompt_context=prompt_context, optimize_prompt=True,
            prompt_language=prompt_language, prompt_style=prompt_style, include_image=False,
            # 聊天里的生图：这条链路上 Bot 有可能是在画自己 ⇒ 交给人物造型窗口判断
            # （2026-12-20）。控制台 / 试生成走别的入口，不传这个开关。
            apply_appearance=True,
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("[聊天室][内置生图] 调内置生图失败：%r", exc)
        if isinstance(error_out, dict):
            error_out["error"] = f"调内置生图失败：{exc}"
        return None
    if not isinstance(payload, dict) or not payload.get("success"):
        err = payload.get("error") if isinstance(payload, dict) else ""
        if err:
            _log.warning("[聊天室][内置生图] 生图失败：%s", str(err)[:200])
        if isinstance(error_out, dict):
            error_out["error"] = str(err or "生图失败（未返回原因）")
        return None
    history_job_id = str(payload.get("history_job_id") or "")
    if not history_job_id:
        _log.warning("[聊天室][内置生图] 生图未返回历史任务 ID，放弃保存/展示图片")
        if isinstance(error_out, dict):
            error_out["error"] = "生图未返回历史任务 ID"
        return None
    return {
        "original_prompt": payload.get("original_prompt") or prompt,
        "final_prompt": payload.get("final_prompt") or prompt,
        "prompt_context": payload.get("prompt_context") or prompt_context,
        "prompt_language": payload.get("prompt_language") or prompt_language,
        "prompt_style": payload.get("prompt_style") or prompt_style,
        "history_job_id": history_job_id,
    }


async def _fetch_local_history(local: Any, history_job_id: str) -> Optional[str]:
    """从内置生图的历史总账读图（分片口径同 trial.history_result）。"""
    try:
        meta = await asyncio.to_thread(local.trial_history_item, history_job_id)
        item = meta.get("item") if isinstance(meta, dict) else None
        if not isinstance(item, dict):
            _log.warning(
                "[聊天室][内置生图] 历史元数据无 item，job_id=%s error=%s",
                history_job_id, _safe_api_error(meta),
            )
            return None
        size = int(item.get("image_size") or 0)
        mime = str(item.get("image_mime") or "image/png")
        if size <= 0 or mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
            _log.warning(
                "[聊天室][内置生图] 历史元数据不含可读图片，job_id=%s size=%d mime=%s",
                history_job_id, size, mime[:80],
            )
            return None
        chunk_bytes = 180000
        chunk_count = (size + chunk_bytes - 1) // chunk_bytes
        if chunk_count > 200:
            _log.warning("[聊天室][内置生图] 历史图片分片超限，job_id=%s", history_job_id)
            return None
        chunks = []
        for index in range(chunk_count):
            part = await asyncio.to_thread(local.trial_history_result, history_job_id, index)
            data = str(part.get("data") or "") if isinstance(part, dict) else ""
            if not data or len(data) > 240000:
                _log.warning(
                    "[聊天室][内置生图] 历史图片分片无效，job_id=%s index=%d error=%s",
                    history_job_id, index, _safe_api_error(part),
                )
                return None
            chunks.append(data)
        return f"data:{mime};base64," + "".join(chunks)
    except Exception as exc:  # noqa: BLE001
        _log.warning(
            "[聊天室][内置生图] 读取历史图片异常，job_id=%s error=%s",
            history_job_id, " ".join(str(exc).split())[:240],
        )
        return None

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


async def _probe_api_list(ctx: Any, timeout_s: float = 8.0) -> Optional[List[Any]]:
    """拉一次 ``api.list``，带**硬超时**。返回 API 列表；失败/超时返回 None。

    ⚠️ 2026-12-14 实机（plugin._media_probe_api_list 的注释）：
       这条 RPC 路径上 ``timeout_ms`` 不生效（内层吞掉取消时 wait_for 会一直等）
       ⇒ 用「独立子任务 + asyncio.wait(timeout=)」只放弃等待，保证调用方必然往下走。

    ⚠️ SDK 已把 api.list 的返回拆过一层（``_CAPABILITY_RESULT_KEYS``）：
       正常拿到的是 **列表本身**，不是 ``{"apis": [...]}``。旧代码只认 dict
       ⇒ 永远取空 ⇒ 傀儡「替我想」开着图片也一律「没发现可用的生图 API」。
    """
    probe = asyncio.create_task(
        ctx.call_capability("api.list", timeout_ms=int(timeout_s * 1000))
    )
    try:
        done, _pending = await asyncio.wait({probe}, timeout=timeout_s)
    except asyncio.CancelledError:
        probe.cancel()
        raise
    if not done:
        probe.cancel()
        _log.warning("[聊天室][生图解耦] api.list 超过 %.0f 秒未返回，放弃本次发现", timeout_s)
        return None
    try:
        res = probe.result()
    except Exception as exc:  # noqa: BLE001
        _log.warning("[聊天室][生图解耦] api.list 失败：%r", exc)
        return None
    if isinstance(res, list):
        return res
    if isinstance(res, dict):
        apis = res.get("apis")
        if isinstance(apis, list):
            return apis
        inner = res.get("result") if "success" in res else None
        if isinstance(inner, list):
            return inner
        if isinstance(inner, dict) and isinstance(inner.get("apis"), list):
            return inner["apis"]
        return []
    _log.warning(
        "[聊天室][生图解耦] api.list 返回了意外类型：%r", type(res).__name__
    )
    return None


def _unwrap_api_payload(value: Any) -> Dict[str, Any]:
    """兼容宿主与插件可能叠加的 success/result/data 包络。"""
    cur = value
    for _ in range(5):
        if not isinstance(cur, dict):
            return {}
        if cur.get("success") is False or cur.get("ok") is False:
            return cur
        if isinstance(cur.get("result"), dict):
            cur = cur["result"]
            continue
        if isinstance(cur.get("data"), dict) and ("success" in cur or "ok" in cur):
            cur = cur["data"]
            continue
        return cur
    return cur if isinstance(cur, dict) else {}


async def discover_image_api(
    ctx: Any, preferred: str = "",
) -> Optional[Dict[str, str]]:
    """发现一个可用的生图 API，返回 ``{"api_name": full_name, "version": ...}``。

    * ``preferred`` = 配置里指定的 API 名（全名如 ``x.y.generate_image`` 或短名
      ``generate_image``）。指定后仍要在 api.list 里核实它确实存在，避免调空。
    * 找不到返回 ``None`` —— 调用方据此降级，绝不影响主流程（台词/回复照常）。
    """
    apis = await _probe_api_list(ctx)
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
    prompt_context: str = "roleplay", prompt_language: str = "", prompt_style: str = "",
    model_id: str = "", error_out: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """发现 + 调用生图 API，仅返回绘图历史 ID 与提示词元数据。

    ``error_out``（2026-12-23）：可选字典；失败时回填 ``error_out["error"]`` =
    下游失败原文（成功不写）。默认 None ⇒ 老调用方行为完全不变。
    """
    prompt_style = str(prompt_style or "").strip().lower()
    if prompt_style and prompt_style not in {"sfw", "nsfw"}:
        _log.warning("[聊天室][生图] 忽略不支持的提示词风格：%r", prompt_style)
        prompt_style = ""
    if _LOCAL_IMAGEGEN is not None:
        prompt_language = str(prompt_language or "").strip().lower()
        if prompt_language and prompt_language not in {"zh", "en"}:
            _log.warning("[聊天室][内置生图] 忽略不支持的提示词语言：%r", prompt_language)
            prompt_language = ""
        return await _call_local_image_api(
            _LOCAL_IMAGEGEN, prompt, prompt_context=prompt_context,
            prompt_language=prompt_language, prompt_style=prompt_style,
            model_id=str(model_id or "").strip(), error_out=error_out,
        )
    api = await discover_image_api(ctx, preferred)
    if not api or not api.get("api_name"):
        _log.warning("[聊天室][生图解耦] 没发现可用的生图 API（配置=%r），本次不出图", preferred)
        if isinstance(error_out, dict):
            error_out["error"] = "未发现可用的生图接口（绘图插件未启用或未注册生图 API）"
        return None
    prompt_language = str(prompt_language or "").strip().lower()
    if prompt_language and prompt_language not in {"zh", "en"}:
        _log.warning("[聊天室][生图解耦] 忽略不支持的提示词语言：%r", prompt_language)
        prompt_language = ""
    try:
        api_args = {
            "prompt": prompt, "prompt_context": prompt_context,
            "optimize_prompt": True, "prompt_language": prompt_language,
            "prompt_style": prompt_style, "include_image": False,
        }
        if str(model_id or "").strip():
            api_args["model_id"] = str(model_id).strip()
        result = await ctx.call_capability(
            "api.call",
            timeout_ms=timeout_ms,
            api_name=api["api_name"],
            version=api.get("version") or "1",
            args=api_args,
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("[聊天室][生图解耦] 调生图 API %s 失败：%r", api["api_name"], exc)
        if isinstance(error_out, dict):
            error_out["error"] = f"调生图接口失败：{exc}"
        return None

    payload = _unwrap_api_payload(result)
    if not isinstance(payload, dict) or not payload.get("success"):
        if isinstance(error_out, dict):
            error_out["error"] = str(
                (payload or {}).get("error") or "生图失败（未返回原因）"
            ) if isinstance(payload, dict) else "生图失败（未返回原因）"
        return None
    history_job_id = str(payload.get("history_job_id") or "")
    if not history_job_id:
        _log.warning("[聊天室][生图解耦] 生图 API 未返回绘图历史任务 ID，放弃保存/展示图片")
        if isinstance(error_out, dict):
            error_out["error"] = "生图未返回历史任务 ID"
        return None
    return {
        "original_prompt": payload.get("original_prompt") or prompt,
        "final_prompt": payload.get("final_prompt") or prompt,
        "prompt_context": payload.get("prompt_context") or prompt_context,
        "prompt_language": payload.get("prompt_language") or prompt_language,
        "prompt_style": payload.get("prompt_style") or prompt_style,
        "history_job_id": history_job_id,
    }


def _safe_api_error(value: Any) -> str:
    """提取有限长度错误摘要；绝不记录完整 RPC 包络或图片数据。"""
    payload = _unwrap_api_payload(value)
    error = payload.get("error") or payload.get("message") or ""
    text = " ".join(str(error).split())
    text = re.sub(r"(?i)(token|api[_ -]?key|authorization|password|secret)\s*[:=]\s*[^,;\s]+", r"\1=[已隐藏]", text)
    return text[:240] if text else "未提供错误详情"


async def fetch_image_history(ctx: Any, history_job_id: str, *, timeout_ms: int = 30000) -> Optional[str]:
    """从绘图插件的历史账本读取图片；聊天室不接收或保存独立副本。"""
    history_job_id = str(history_job_id or "").strip()
    if not history_job_id or len(history_job_id) > 40:
        _log.warning("[聊天室][生图解耦] 绘图历史编号格式无效，长度=%d", len(history_job_id))
        return None
    if _LOCAL_IMAGEGEN is not None:
        return await _fetch_local_history(_LOCAL_IMAGEGEN, history_job_id)
    stage = "元数据"
    try:
        metadata_result = await ctx.call_capability(
            "api.call", timeout_ms=timeout_ms,
            api_name="1021143806.mais_art_journal.trial_history_item", version="1",
            args={"job_id": history_job_id},
        )
        metadata = _unwrap_api_payload(metadata_result)
        item = metadata.get("item") if isinstance(metadata, dict) else None
        if not isinstance(item, dict):
            _log.warning(
                "[聊天室][生图解耦] 历史元数据无 item，job_id=%s type=%s keys=%s error=%s",
                history_job_id, type(metadata_result).__name__,
                sorted(metadata.keys())[:20] if isinstance(metadata, dict) else "<non-dict>",
                _safe_api_error(metadata_result),
            )
            return None
        size = int(item.get("image_size") or 0)
        mime = str(item.get("image_mime") or "image/png")
        if size <= 0 or mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
            _log.warning(
                "[聊天室][生图解耦] 历史元数据不含可读图片，job_id=%s size=%d mime=%s",
                history_job_id, size, mime[:80],
            )
            return None
        chunk_bytes = 180000
        chunk_count = (size + chunk_bytes - 1) // chunk_bytes
        if chunk_count > 200:
            _log.warning("[聊天室][生图解耦] 绘图历史图片分片超限，job_id=%s", history_job_id)
            return None
        chunks = []
        stage = "图片分片"
        for index in range(chunk_count):
            response = await ctx.call_capability(
                "api.call", timeout_ms=timeout_ms,
                api_name="1021143806.mais_art_journal.trial_history_result", version="1",
                args={"job_id": history_job_id, "index": index},
            )
            payload = _unwrap_api_payload(response)
            data = str(payload.get("data") or "") if isinstance(payload, dict) else ""
            if not data or len(data) > 240000:
                _log.warning(
                    "[聊天室][生图解耦] 历史图片分片无效，job_id=%s index=%d type=%s keys=%s error=%s",
                    history_job_id, index, type(response).__name__,
                    sorted(payload.keys())[:20] if isinstance(payload, dict) else "<non-dict>",
                    _safe_api_error(response),
                )
                return None
            chunks.append(data)
        return f"data:{mime};base64," + "".join(chunks)
    except Exception as exc:  # noqa: BLE001
        _log.warning(
            "[聊天室][生图解耦] 绘图历史读取异常，stage=%s job_id=%s error=%s",
            stage, history_job_id, " ".join(str(exc).split())[:240],
        )
        return None

"""Step: 解密预检（主生图模型执行之前）

若本次主工作流最终产出 ``.latent``（加密文件），在调用主生图模型**之前**先确认
解密模型可用：未配置 / 找不到 / 非本地 ComfyUI / 连不上本地服务 ⇒ 直接失败，
不再白跑一次主模型（省一次付费调用、也省用户等待）。

判定「主工作流是加密的」与 ComfyUI 客户端判定产物类型的口径一致：
工作流里有 SaveLatent 节点、且没有 SaveImage / PreviewImage 之类的图片输出节点。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from ..result import StepResult
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.precheck_decrypt")


def _collect_node_types(data: Any) -> List[str]:
    """兼容 ComfyUI API 格式（节点字典带 class_type）与 UI 画布格式（nodes 列表）。"""
    types: List[str] = []
    if not isinstance(data, dict):
        return types
    nodes = data.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if isinstance(node, dict) and isinstance(node.get("type"), str):
                types.append(node["type"])
        return types
    for node in data.values():
        if isinstance(node, dict) and isinstance(node.get("class_type"), str):
            types.append(node["class_type"])
    return types


def workflow_outputs_latent(plugin_dir: str, workflow_name: str) -> bool:
    """主工作流是否只产出 .latent（加密产物）。读不到工作流时按「否」处理，交给后续步骤报错。"""
    name = str(workflow_name or "").strip()
    if not name:
        return False
    path = name if os.path.isabs(name) else os.path.join(str(plugin_dir or ""), "workflow", name)
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    has_latent = False
    has_image = False
    for node_type in _collect_node_types(data):
        low = node_type.lower()
        if low.endswith("savelatent"):
            has_latent = True
        if "saveimage" in low or "previewimage" in low or low == "imagesave":
            has_image = True
    return has_latent and not has_image


def probe_local_service(model_config: Dict[str, Any], timeout: float = 5.0) -> Optional[str]:
    """探测本地 ComfyUI 是否可达；可达返回 None，否则返回失败原因（与提交任务时的文案一致）。"""
    from ...api_clients.comfyui_client import ComfyUIClient

    base_url = ComfyUIClient._base_url_from_config(
        str(model_config.get("source") or "local"),
        str(model_config.get("api_key") or ""),
        str(model_config.get("local_url") or ""),
    ).rstrip("/")
    use_proxy = bool(model_config.get("use_proxy", False))
    proxy_url = str(model_config.get("proxy_url") or "").strip()
    if use_proxy and proxy_url:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        request = urllib.request.Request(f"{base_url}/queue", method="GET")
        with opener.open(request, timeout=timeout) as response:
            if int(getattr(response, "status", 200) or 200) == 200:
                return None
        return "连不上本地绘图服务（ComfyUI）：本地服务没启动，或请求地址/端口不对。请先启动本地 ComfyUI，或检查模型里的地址（详细报错见日志）"
    except Exception as exc:  # noqa: BLE001
        logger.warning("探测本地 ComfyUI 失败: %s: %s", type(exc).__name__, exc)
        return "连不上本地绘图服务（ComfyUI）：本地服务没启动，或请求地址/端口不对。请先启动本地 ComfyUI，或检查模型里的地址（详细报错见日志）"


class PrecheckDecrypt(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        cfg = req.resolved_model_config or {}
        plugin_dir = str(getattr(ctx.plugin, "plugin_dir", "") or "")
        if not workflow_outputs_latent(plugin_dir, str(cfg.get("model") or "")):
            return None

        def fail(detail: str) -> StepResult:
            message = f"解密环节失败：{detail}"
            logger.warning(f"{req.log_prefix} {message}")
            return StepResult.fail(error=message, user_message=message)

        decrypt_section = getattr(getattr(ctx.plugin, "config", None), "decrypt", None)
        decrypt_model_id = str(getattr(decrypt_section, "model_id", "") or "").strip()
        if not decrypt_model_id:
            return fail("未配置解密模型，无法解密加密工作流产出的 .latent 文件；请到「图片 → 解密模型」选择解密模型。")

        from ...config import get_model_config

        decrypt_config = get_model_config(ctx.plugin, decrypt_model_id)
        if not decrypt_config:
            return fail(f"找不到解密模型 {decrypt_model_id!r}，请到「图片 → 解密模型」重新选择。")
        if str(decrypt_config.get("source") or "runninghub-intl") != "local":
            return fail("解密模型目前仅支持本地 ComfyUI（云端服务读不到本机保存的 latent 文件）。")

        save_dir = str(getattr(decrypt_section, "save_dir", "") or "").strip()
        if not save_dir:
            return fail("未填写「加密文件保存地址」，无法把 latent 文件交给解密模型。")
        try:
            directory = Path(save_dir).expanduser()
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return fail(f"加密文件保存地址「{save_dir}」不可用：{exc}")

        detail = await asyncio.to_thread(probe_local_service, decrypt_config)
        if detail:
            return fail(detail)
        return None

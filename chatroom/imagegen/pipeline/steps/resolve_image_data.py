"""Step: 把 URL / data URI 统一解析为 base64

- URL：下载转 base64
- data:image/... → 提取 base64
- 纯 base64 → 透传
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional

from ...utils import resolve_image_data
from ..result import StepResult
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.resolve_image")


class ResolveImageData(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        model_cfg = req.resolved_model_config or {}
        proxy_url = (
            str(model_cfg.get("proxy_url") or "").strip()
            if model_cfg.get("use_proxy")
            else ""
        ) or None

        def _download_fn(image_url: str):
            return ctx.image_processor.download_and_encode_base64(image_url, proxy_url=proxy_url)

        if not req.parsed_image_data:
            return StepResult.fail(error="无可解析的图片数据", user_message="API 返回数据格式错误")

        # latent 等非图片产物：客户端已返回原始 base64，不做图片前缀识别/下载，直接透传
        if req.artifact_kind == "latent" and not req.parsed_image_data.startswith(("http://", "https://", "data:")):
            req.resolved_image_data = req.parsed_image_data
            return None

        ok, resolved = await resolve_image_data(req.parsed_image_data, _download_fn, req.log_prefix)
        if not ok:
            return StepResult.fail(
                error=f"图片处理失败: {resolved}",
                user_message=f"图片处理失败：{resolved}",
            )

        req.resolved_image_data = resolved
        return None

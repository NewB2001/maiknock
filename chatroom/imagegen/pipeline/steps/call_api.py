"""Step: 调用 API 客户端生图

- client_factory(api_format) 获取客户端实例
- 失败 → fail（不自动重试）
"""
from __future__ import annotations

import logging
import traceback
from typing import TYPE_CHECKING, Optional

from ..result import StepResult
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.call_api")


class CallApi(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        if not req.resolved_model_config:
            return None

        # 2026-12-30 图生图：参考图只在模型工作流支持参考图输入时传入；
        # 文生图模型 / 判断不出 ⇒ 自动避让（不送图、照常按纯文字出图、不报错）。
        reference_images = list(req.reference_images or [])
        if reference_images:
            from ...utils.workflow_image_input import workflow_supports_image_input

            plugin_dir = str(getattr(ctx.plugin, "plugin_dir", "") or "")
            cfg = req.resolved_model_config or {}
            supported = workflow_supports_image_input(plugin_dir, str(cfg.get("model") or ""))
            if supported:
                logger.info(
                    f"{req.log_prefix} 本次携带 {len(reference_images)} 张参考图（模型工作流支持图生图）"
                )
            else:
                logger.info(
                    f"{req.log_prefix} 模型工作流不支持参考图（或判断不出），自动避让：本次按纯文字出图"
                )
                req.extras["reference_skipped"] = True
                reference_images = []

        try:
            client = ctx.client_factory(req.api_format)
            req.generation_started = True
            ok, result = await client.generate_image(
                prompt=req.description,
                model_config=req.resolved_model_config,
                size=req.final_size,
                max_retries=0,
                reference_images=reference_images or None,
            )
        except Exception as e:
            logger.error(f"{req.log_prefix} 异步请求执行失败: {e!r}", exc_info=True)
            traceback.print_exc()
            return StepResult.fail(
                error=f"API 异常: {e!r}",
                user_message=f"哎呀，绘图时遇到问题：{str(e)[:100]}",
            )

        if not ok:
            return StepResult.fail(
                error=f"绘图失败: {result}",
                user_message=f"哎呀，绘图时遇到问题：{result}",
            )

        # 客户端在下载产物时记录文件名与类型（图片 / latent 文件）
        artifact = getattr(client, "last_artifact", None)
        if isinstance(artifact, dict):
            req.artifact_kind = str(artifact.get("kind") or "image")
            req.artifact_filename = str(artifact.get("filename") or "")
            req.artifact_mime = str(artifact.get("mime") or "")
        # 2026-12-25 D-22：把本次随机 seed 带出给 trial_history 入账，供复现/展示
        last_seed = getattr(client, "last_seed", None)
        if last_seed is not None:
            req.extras["seed"] = last_seed

        req.raw_api_result = result
        return None

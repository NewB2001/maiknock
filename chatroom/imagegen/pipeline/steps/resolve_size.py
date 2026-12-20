"""Step: 保留调用方显式传入的合法尺寸

ComfyUI 的最终尺寸由工作流 JSON 决定；本步骤只校验并保留显式 size，
供图生图缩放等场景使用，不调用辅助 LLM、不注入任何尺寸配置。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from ...utils import validate_image_size
from ..result import StepResult
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext


class ResolveSize(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        if not req.resolved_model_config:
            return StepResult.fail(error="模型配置缺失，无法协商尺寸")

        req.final_size = req.size.strip() if req.size and validate_image_size(req.size) else ""
        return None

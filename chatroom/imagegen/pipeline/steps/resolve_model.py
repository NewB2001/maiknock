"""Step: 解析模型 ID

- 缺失 model_id 时回退到默认模型 basic.default_txt2img_model（内部字段名保持兼容）。
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional

from ...config import resolve_txt2img_model
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.resolve_model")


class ResolveModel(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        if not req.model_id:
            req.model_id = resolve_txt2img_model(ctx.plugin)
        return None

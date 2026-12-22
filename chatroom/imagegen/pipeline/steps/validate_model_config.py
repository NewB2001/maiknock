"""Step: 校验模型配置

- 通过 model_registry 找配置
- 检查服务来源；RunningHub 来源必须有 API 密钥，本地来源无需密钥
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional

from ...config import get_model_config
from ...utils.workflow_guidance import read_workflow_guidance
from ..result import StepResult
from ..step import BaseStep

logger = logging.getLogger("plugin.mais_art_journal.step.validate_model_config")

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext


class ValidateModelConfig(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        cfg = get_model_config(ctx.plugin, req.model_id)
        if not cfg:
            return StepResult.fail(
                error=f"模型 {req.model_id!r} 不存在或配置无效",
                user_message=f"指定的模型 '{req.model_id}' 不存在或配置无效，请检查配置文件。",
            )

        # 本地来源需要请求地址（可改端口/机器）；RunningHub 来源必须有密钥。
        api_format = "comfyui"
        source = str(cfg.get("source") or "runninghub-intl")
        api_key = str(cfg.get("api_key") or "").strip()
        if source == "local":
            if not str(cfg.get("local_url") or "").strip():
                return StepResult.fail(
                    error="缺少本地 ComfyUI 请求地址",
                    user_message="请为此模型填写本地 ComfyUI 请求地址，例如 http://127.0.0.1:8188。",
                )
        elif not api_key:
            return StepResult.fail(
                error="缺少 API 密钥",
                user_message="请为此模型填写 RunningHub API 密钥，或把服务来源改为本地 ComfyUI。",
            )

        # 2026-12-22：控制台「出图等待上限」覆盖模型卡片值（0=无限制）；
        # 覆盖值同时传给客户端轮询，保证「客户端轮询超时」与流水线预算口径一致。
        override = getattr(req, "wait_seconds_override", None)
        if override is not None:
            cfg = dict(cfg)
            cfg["wait_seconds"] = int(override)
        req.resolved_model_config = cfg
        try:
            req.workflow_guidance = read_workflow_guidance(
                ctx.plugin.plugin_dir, str(cfg.get("model") or "")
            )
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("[MaisArt] 无法读取工作流画风指导，继续使用原有优化规则: %r", exc)
            req.workflow_guidance = {"positive": [], "negative": []}
        req.api_format = api_format
        return None

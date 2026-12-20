"""Step: 通用提示词优化（仅配置文件开关控制）

- 开关 ``basic.prompt_optimizer_enabled`` 关闭时跳过（默认关闭，不在任何前端展示）
- 开启时调用宿主辅助 LLM，把聊天 LLM 填写的描述整理成专业英文提示词，再交给
  ComfyUI 工作流；优化失败时终止生成并明确提示，不退回原始描述。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import logging

from ...utils import optimize_prompt
from ..result import StepResult
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.optimize")


class OptimizePrompt(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        basic = getattr(getattr(ctx.plugin, "config", None), "basic", None)
        if not req.optimize_prompt:
            return None

        if not req.description.strip():
            return None

        if req.resolved_model_config is None:
            raise ValueError("提示词优化请求缺少已解析的模型配置")

        llm_task = str(getattr(basic, "llm_task_name", "") or "utils")
        try:
            timeout_seconds = float(getattr(basic, "llm_timeout_seconds", 45) or 45)
        except (TypeError, ValueError):
            timeout_seconds = 45.0
        prompt_language = req.prompt_language if req.prompt_language in {"zh", "en"} else "en"

        logger.info(
            "%s 已加载所选工作流提示词指导：positive=%d negative=%d",
            req.log_prefix,
            len(req.workflow_guidance.get("positive", [])),
            len(req.workflow_guidance.get("negative", [])),
        )
        character_age = ""
        character_gender = ""
        character_body = ""
        get_character_age = getattr(ctx.plugin, "get_character_age", None)
        if callable(get_character_age):
            try:
                character_age = str(await get_character_age() or "")
            except Exception:
                logger.exception("%s 读取人设年龄失败，本次不写入年龄", req.log_prefix)
        get_character_gender = getattr(ctx.plugin, "get_character_gender", None)
        if callable(get_character_gender):
            try:
                character_gender = str(await get_character_gender() or "")
            except Exception:
                logger.exception("%s 读取人设性别失败，本次不写入性别", req.log_prefix)
        get_character_body = getattr(ctx.plugin, "get_character_body", None)
        if callable(get_character_body):
            try:
                character_body = str(await get_character_body() or "")
            except Exception:
                logger.exception("%s 读取人设身材失败，本次不写入身材", req.log_prefix)
        if character_age or character_gender or character_body:
            logger.info(
                "%s 本次提示词优化沿用角色年龄=%s、性别=%s、身材=%s",
                req.log_prefix, character_age or "无", character_gender or "无", character_body or "无",
            )
        logger.info(f"{req.log_prefix} 开始优化提示词: {req.description[:50]}...")
        ok, optimized = await optimize_prompt(
            ctx.plugin.ctx,
            req.description,
            log_prefix=req.log_prefix,
            scene_only=False,
            llm_task=llm_task,
            timeout_seconds=timeout_seconds,
            api_format="comfyui",
            prompt_syntax="auto",
            is_img2img=False,
            output_size=req.final_size,
            template_name=(
                "prompt_optimizer_roleplay"
                if req.prompt_context == "roleplay"
                else "prompt_optimizer"
            ),
            prompt_language=prompt_language,
            prompt_style=(req.prompt_style if req.prompt_style in {"sfw", "nsfw"} else "sfw"),
            workflow_guidance=req.workflow_guidance,
            character_age=character_age,
            character_gender=character_gender,
            character_body=character_body,
        )
        if ok and optimized:
            logger.info(f"{req.log_prefix} 提示词优化完成: {optimized[:80]}...")
            req.original_description = req.description
            req.description = optimized
        else:
            return StepResult.fail(error=optimized or "提示词优化失败", user_message="提示词优化失败，本次生图已取消。")
        return None

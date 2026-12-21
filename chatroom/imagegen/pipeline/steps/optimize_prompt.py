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
        character_hair = ""
        character_clothing = ""
        # 人物造型窗口（2026-12-20）：只在聊天生图链路上跑；控制台 / 试生成不碰。
        # resolve_appearance 内部已经做完「是不是画自己」的判断、补齐与写回：
        #   返回 None ⇒ 不是画自己（或判断失败）⇒ 本次一个要素都不注入。
        resolve_appearance = getattr(ctx.plugin, "resolve_appearance", None)
        if req.apply_appearance and callable(resolve_appearance):
            try:
                appearance = await resolve_appearance(
                    req.description,
                    prompt_style=(req.prompt_style if req.prompt_style in {"sfw", "nsfw"} else "sfw"),
                )
            except Exception:
                logger.exception("%s 人物造型窗口处理失败，本次不注入任何要素", req.log_prefix)
                appearance = None
            if isinstance(appearance, dict):
                character_age = str(appearance.get("age") or "")
                character_gender = str(appearance.get("gender") or "")
                character_body = str(appearance.get("body") or "")
                character_hair = str(appearance.get("hair") or "")
                character_clothing = str(appearance.get("clothing") or "")
        # 2026-12-21 方案三：多人场景——读出所有已配置造型的角色（含纯我的角色），
        # 让 LLM 知道每个出场角色的性别/造型，避免「男女对话画成两个女人」。
        scene_characters: List[Dict[str, str]] = []
        resolve_scene = getattr(ctx.plugin, "resolve_scene_appearances", None)
        if req.apply_appearance and callable(resolve_scene):
            try:
                scene_characters = await resolve_scene() or []
            except Exception:
                logger.exception("读取多人造型失败，本次只按单角色处理")
                scene_characters = []
        # 控制台绘图性别/年龄（2026-12-21）：走独立参数通道，不混进 character_*（那是聊天室造型窗口的）。
        # 聊天室链路这两个值恒空 ⇒ 不受影响；有值时由映射表合成后锁住 LLM。
        if character_age or character_gender or character_body or character_hair or character_clothing:
            logger.info(
                "%s 本次提示词优化沿用角色年龄=%s、性别=%s、身材=%s、发型发色=%s、服装=%s",
                req.log_prefix, character_age or "无", character_gender or "无",
                character_body or "无", character_hair or "无", character_clothing or "无",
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
            character_hair=character_hair,
            character_clothing=character_clothing,
            identity_gender=req.prompt_gender,
            identity_age=req.prompt_age,
            scene_characters=scene_characters,
        )
        if ok and optimized:
            logger.info(f"{req.log_prefix} 提示词优化完成: {optimized[:80]}...")
            req.original_description = req.description
            req.description = optimized
        else:
            return StepResult.fail(error=optimized or "提示词优化失败", user_message="提示词优化失败，本次生图已取消。")
        return None

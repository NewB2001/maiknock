"""Step: 通用提示词优化（仅配置文件开关控制）

- 开关 ``basic.prompt_optimizer_enabled`` 关闭时跳过（默认关闭，不在任何前端展示）
- 开启时调用宿主辅助 LLM，把聊天 LLM 填写的描述整理成专业英文提示词，再交给
  ComfyUI 工作流；优化失败时终止生成并明确提示，不退回原始描述。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List, Optional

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
            # 2026-12-30：辅助 LLM 超时默认 45 → 60 秒（与衣橱 / 人格推荐统一上限）。
            timeout_seconds = float(getattr(basic, "llm_timeout_seconds", 60) or 60)
        except (TypeError, ValueError):
            timeout_seconds = 60.0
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
        self_member_id = ""
        self_name = ""
        # 控制台「快速绘图」角色栏（2026-12-30）：固定出场角色清单（冻结造型快照）。
        console_characters: List[Dict[str, str]] = list(
            getattr(req, "console_characters", None) or []
        )
        fixed_cast = bool(console_characters)
        # 人物造型窗口（2026-12-20）：只在聊天生图链路上跑；控制台 / 试生成不碰。
        # resolve_appearance 内部已经做完「是不是画自己」的判断、补齐与写回：
        #   返回 None ⇒ 不是画自己（或判断失败）⇒ 本次一个要素都不注入。
        resolve_appearance = getattr(ctx.plugin, "resolve_appearance", None)
        if req.apply_appearance and not fixed_cast and callable(resolve_appearance):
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
                # 本 Bot 的 member_id / 显示名：多人场景要把「自己」并进统一的出场角色清单
                # （同一套锚定、同一套格式），并把它从交给 LLM 的那份清单里剔掉。
                self_member_id = str(appearance.get("__member_id__") or "")
                self_name = str(appearance.get("__name__") or "")
        # 2026-12-21 方案三：多人场景——读出所有已配置造型的角色（含纯我的角色），
        # 让 LLM 知道每个出场角色的性别/造型，避免「男女对话画成两个女人」。
        # 2026-12-22：Bot 级「多人场景优化」开关——关掉时不读其他角色，scene_characters
        # 为空 ⇒ LLM 名单行不列其他角色、代码侧只锚当前 Bot 自己（只画自己）。纯参数控制，
        # 不动任何模板文件。
        scene_characters: List[Dict[str, str]] = []
        multi_scene = True
        if fixed_cast:
            # 2026-12-30：控制台角色栏是固定出场清单，不走聊天室的多人开关 / 场景角色读取。
            scene_characters = console_characters
        else:
            # ctx.plugin 是 ImageGenHost（伪插件），真插件在它的 _plugin 上；开关方法在真插件。
            real_plugin = getattr(ctx.plugin, "_plugin", None) or ctx.plugin
            resolve_multi = getattr(real_plugin, "_resolve_bot_multi_scene", None)
            if callable(resolve_multi):
                try:
                    scene_bot_id = str(getattr(real_plugin, "_chatroom_bot_id", "") or "")
                    multi_scene = bool(await resolve_multi(scene_bot_id))
                except Exception:
                    logger.exception("读取多人场景开关失败，按缺省开启")
                    multi_scene = True
            if not multi_scene:
                logger.info("%s 多人场景优化已关闭，本次只画当前 Bot 自己", req.log_prefix)
            resolve_scene = getattr(ctx.plugin, "resolve_scene_appearances", None)
            if multi_scene and req.apply_appearance and callable(resolve_scene):
                try:
                    scene_characters = await resolve_scene() or []
                except Exception:
                    logger.exception("读取多人造型失败，本次只按单角色处理")
                    scene_characters = []
        # ⚠️ 这里**不再**把「自己」从 scene_characters 里剔掉：代码侧要拿它合并成统一清单
        #    （2026-12-22 用户反馈：不能「一套锚定清单 + 一套裸拼的五要素」两套叠加）。
        #    交给 LLM 的那份清单由 prompt_optimizer 按 self_member_id 过滤。
        # 控制台绘图性别/年龄（2026-12-21）：走独立参数通道，不混进 character_*（那是聊天室造型窗口的）。
        # 聊天室链路这两个值恒空 ⇒ 不受影响；有值时由映射表合成后锁住 LLM。
        # 2026-12-30：角色栏有角色时，隐藏的性别/年龄不参与（后端再兜底清空一次）。
        if fixed_cast:
            logger.info(
                "%s 角色栏固定出场 %d 个角色：%s",
                req.log_prefix, len(console_characters),
                "、".join(str(item.get("name") or "") for item in console_characters),
            )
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
            solo_mode=(not multi_scene) and not fixed_cast,   # 2026-12-22：关掉多人开关 ⇒ 强制 LLM 只画当前 Bot 自己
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
            identity_gender="" if fixed_cast else req.prompt_gender,
            identity_age="" if fixed_cast else req.prompt_age,
            scene_characters=scene_characters,
            self_member_id=self_member_id,
            self_name=self_name,
            fixed_cast=fixed_cast,
        )
        if ok and optimized:
            logger.info(f"{req.log_prefix} 提示词优化完成: {optimized[:80]}...")
            req.original_description = req.description
            req.description = optimized
        else:
            return StepResult.fail(error=optimized or "提示词优化失败", user_message="提示词优化失败，本次生图已取消。")
        return None

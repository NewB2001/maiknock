"""Pipeline 主循环

按顺序执行 steps，按 StepResult 控制流程。
异常会被捕获并写入 req.error；失败时若有 user_message 会自动发送到 stream_id。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, List

import asyncio
import logging
import time

from ..api_clients.base_client import NonRetryableError

if TYPE_CHECKING:
    from .request import GenerationRequest
    from .step import PipelineContext, PipelineStep

logger = logging.getLogger("plugin.mais_art_journal.pipeline")


def _generation_deadline_seconds(ctx: "PipelineContext", req: "GenerationRequest") -> float:
    """生图等待上限（秒）：控制台覆盖值 > 模型卡片 wait_seconds；0 = 无限制。

    2026-12-22：控制台「快速绘图」可单独设「出图等待上限」，优先级高于模型卡片；
    聊天室出图不传覆盖值（None），始终按模型卡片的 wait_seconds。
    此时 ResolveModel 尚未执行，故按与它相同的优先级手动解析目标模型：
    显式 model_id → 默认模型。外层 Tool / API 的 660 秒时限由组件声明独立兜底。
    """
    override = getattr(req, "wait_seconds_override", None)
    if override is not None:
        try:
            return max(0.0, float(override))
        except (TypeError, ValueError):
            pass
    try:
        from ..config import get_model_config, resolve_txt2img_model

        model_id = req.model_id or resolve_txt2img_model(ctx.plugin)
        config = get_model_config(ctx.plugin, model_id)
        return max(0.0, float(config.get("wait_seconds", 120)))
    except (AttributeError, TypeError, ValueError):
        return 120.0


class Pipeline:
    """串行执行一组 Step"""

    def __init__(self, steps: List["PipelineStep"], name: str = "pipeline"):
        self.steps = steps
        self.name = name

    async def run(
        self,
        req: "GenerationRequest",
        ctx: "PipelineContext",
    ) -> "GenerationRequest":
        """统一期限内执行生图流水线。"""
        deadline_seconds = _generation_deadline_seconds(ctx, req)
        # 解密等后续步骤与主工作流共用同一个执行周期，按此绝对截止时间计算剩余预算。
        # 2026-12-22：0 = 无限制（不设 asyncio 超时，解密同样按无限制处理）。
        if deadline_seconds > 0:
            req.extras["pipeline_deadline"] = time.monotonic() + deadline_seconds
            timeout_seconds = deadline_seconds
        else:
            req.extras["pipeline_deadline"] = None
            timeout_seconds = None
        try:
            async with asyncio.timeout(timeout_seconds):
                return await self._run_steps(req, ctx)
        except TimeoutError:
            req.success = False
            if req.delivery_state == "unknown":
                req.error = "图片生成超过总时限，投递结果尚未确认；请勿重复提交"
            elif req.delivery_state == "sent":
                req.success = True
                req.error = None
                req.user_message = "图片已发送，后续处理超过总时限"
            else:
                req.error = "图片生成超过总时限，本次结果不会投递"
            logger.warning("%s %s", req.log_prefix, req.error or req.user_message)
            return req
        finally:
            if req.delivery_state == "sent" and not req.success:
                logger.warning("%s 图片已发送，后续步骤未完成：%s", req.log_prefix, req.error)
                req.success = True
                req.error = None
                req.user_message = "图片已发送，后续处理未完成，请管理员查看日志。"

    async def _run_steps(
        self, req: "GenerationRequest", ctx: "PipelineContext",
    ) -> "GenerationRequest":
        for step in self.steps:
            try:
                result = await step.run(req, ctx)
            except NonRetryableError as e:
                req.success = False
                req.error = str(e)
                logger.warning(f"{req.log_prefix} pipeline {self.name} 在 {step.name} 遇到不可重试错误: {e}")
                return req
            except Exception as e:
                req.success = False
                req.error = repr(e)
                logger.exception(f"{req.log_prefix} pipeline {self.name} 在 {step.name} 抛出异常")
                return req

            if result is None:
                continue

            if result.action == "continue":
                continue
            if result.action == "skip_remaining":
                break
            if result.action == "fail":
                if result.user_message and req.stream_id and req.delivery_state != "sent":
                    try:
                        await ctx.plugin.ctx.send.text(
                            result.user_message, req.stream_id,
                            sync_to_maisaka_history=True,
                            maisaka_source_kind="plugin_send_text",
                        )
                    except Exception as e:
                        logger.warning(f"{req.log_prefix} 发送失败信息失败: {e}")
                req.success = False
                req.error = result.error
                req.user_message = result.user_message
                return req
            if result.action == "done":
                req.success = True
                req.user_message = result.user_message
                return req

        req.success = True
        return req

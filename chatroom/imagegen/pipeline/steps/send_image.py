"""Step: 发送图片

- send_image=False 时跳过（standalone 用）
- 以宿主返回的明确结果为准，未确认时不允许自动重发
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import json
import logging

from ..result import StepResult
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.send")


class SendImage(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        if not req.send_image:
            return None

        if not req.resolved_image_data:
            return StepResult.fail(error="无图片数据可发送", user_message="图片数据缺失")

        if not req.stream_id:
            return StepResult.fail(error="缺少 stream_id", user_message=None)

        # latent 文件不是图片，聊天里不能作为图片发送：已落盘则告知保存位置。
        if req.artifact_kind == "latent":
            text = self._latent_message(req)
            req.delivery_state = "unknown"
            try:
                sent = await ctx.plugin.ctx.send.text(
                    text, req.stream_id,
                    return_details=True,
                    sync_to_maisaka_history=True,
                    maisaka_source_kind="plugin_send_text",
                )
            except Exception as e:
                logger.error(f"{req.log_prefix} 发送 latent 文件提示异常: {e!r}")
                return StepResult.fail(error=f"发送提示结果未知: {e!r}", user_message="文件已生成，但发送结果未确认，请勿重复提交。")
            if not isinstance(sent, dict) or sent.get("sent") is not True:
                return StepResult.fail(error="SDK 未返回明确的文本发送结果", user_message="文件已生成，但发送结果未确认，请管理员核对后再重试。")
            req.delivery_state = "sent"
            return None

        # SDK 返回前发生超时/取消，不能断言图片没有发出，更不能自动重发。
        req.delivery_state = "unknown"
        prompt_record = "\n⁣MAIKNOCK_PROMPT:" + json.dumps(
            {
                "original": req.original_description or req.description,
                "final": req.description,
            }, ensure_ascii=False, separators=(",", ":"),
        ) + "⁣"
        image_description = "[图片：" + req.description + "]" + prompt_record
        try:
            sent = await ctx.plugin.ctx.send.hybrid(
                segments=[{
                    "type": "image",
                    "data": image_description,
                    "binary_data_base64": req.resolved_image_data,
                }],
                stream_id=req.stream_id,
                return_details=True,
                sync_to_maisaka_history=True,
                maisaka_source_kind="plugin_send_image",
            )
        except Exception as e:
            logger.error(f"{req.log_prefix} 发送图片异常: {e!r}")
            return StepResult.fail(error=f"发送图片结果未知: {e!r}", user_message="图片已生成，但发送结果未确认，请勿重复提交。")

        if not isinstance(sent, dict) or sent.get("sent") is not True:
            # Host 会把平台超时、发送后的回执/历史落库异常也折叠为 False，不能据此断言未发送。
            return StepResult.fail(error="SDK 未返回明确的图片发送结果", user_message="图片发送结果未确认，请管理员核对后再重试。")
        req.delivery_state = "sent"

        return None

    @staticmethod
    def _latent_message(req: "GenerationRequest") -> str:
        """latent 产物的聊天提示文案：文件名 + 大小 + 本地保存路径。"""
        filename = req.artifact_filename or "latent 文件"
        encoded = req.resolved_image_data or ""
        padding = len(encoded) - len(encoded.rstrip("="))
        size = max(0, len(encoded) * 3 // 4 - padding)
        size_text = f"{size / (1024 * 1024):.1f} MB" if size >= 1024 * 1024 else f"{max(1, size // 1024)} KB"
        if req.artifact_saved_path:
            return (
                f"已生成加密 latent 文件：{filename}（{size_text}），"
                f"已保存到：{req.artifact_saved_path}（聊天中无法预览，请到该路径取用）"
            )
        return f"已生成加密 latent 文件：{filename}（{size_text}），但保存到本地失败，请查看插件日志。"

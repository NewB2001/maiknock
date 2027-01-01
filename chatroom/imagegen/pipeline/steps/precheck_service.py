"""Step: 本地绘图服务「心跳预检」（在提示词优化 / 提交生图之前）

2026-12-28（用户实测）：本地生图模型（如本机 ComfyUI）忘开时，原流程要等
文字回复发出 → 5 秒发布延迟 → LLM 提示词优化（实机约 18 秒）跑完 →
CallApi 提交任务才撞上「连接被拒」⇒ 用户过了很久才看到「图片这次没出来」。
⇒ 把「绘图服务在不在线」的探测前移到 OptimizePrompt 之前：
   本地来源连不上 ⇒ 立刻失败（直接省掉一次 LLM 提示词优化的 token 与等待），
   失败原因沿用「连不上本地绘图服务（ComfyUI）…」的直白文案，聊天流失败气泡的文案口径不变。

范围：只探测 ``source == "local"`` 的模型（本机 / 局域网 ComfyUI）。
RunningHub 等云端来源不在这里探测（``/queue`` 对云端无意义，网络问题交给 CallApi）。

探测实现复用 :func:`precheck_decrypt.probe_local_service`（GET ``{base_url}/queue``）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Optional

from ..result import StepResult
from ..step import BaseStep
from .precheck_decrypt import probe_local_service

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.precheck_service")

#: 本地心跳探测超时（秒）。同机连不上通常是毫秒级 ConnectionRefused；
#: 3 秒足够兜住「端口挂死 / 地址填错」这类不会立即返回的情况，又不至于拖慢失败提示。
PRECHECK_SERVICE_TIMEOUT = 3.0


class PrecheckService(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        cfg = req.resolved_model_config or {}
        if str(cfg.get("source") or "") != "local":
            return None
        detail = await asyncio.to_thread(
            probe_local_service, cfg, PRECHECK_SERVICE_TIMEOUT
        )
        if not detail:
            return None
        logger.warning(f"{req.log_prefix} 绘图服务心跳预检失败：{detail}")
        return StepResult.fail(
            error=detail,
            user_message=f"哎呀，绘图时遇到问题：{detail}",
        )

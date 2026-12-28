"""Pipeline 工厂 + 请求构造器 + 上下文构造器

入口（2 个）：
- build_action_pipeline()            智能 Tool 全流程
- build_standalone_pipeline()        generate_image_standalone 内部备用

辅助：
- build_request_from_tool_kwargs    把 @Tool 注入的 kwargs 解析成 GenerationRequest
- make_pipeline_context              构造 PipelineContext（image_processor / client_factory / request_ctx）
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional

import logging

from ..api_clients import build_client_context_from_plugin, get_client_class
from ..utils import ImageProcessor
from ..utils.request_context import RequestContext
from .pipeline import Pipeline
from .request import GenerationRequest
from .step import PipelineContext
from .steps import (
    CallApi,
    DecryptArtifact,
    OptimizePrompt,
    ParseResponse,
    PrecheckDecrypt,
    PrecheckService,
    ResolveImageData,
    ResolveModel,
    ResolveSize,
    SendImage,
    StoreArtifact,
    ValidateModelConfig,
)

if TYPE_CHECKING:
    from ..host import ImageGenHost

logger = logging.getLogger("plugin.mais_art_journal.factories")


# ==================== 3 个 Pipeline 工厂 ====================

def build_action_pipeline() -> Pipeline:
    """@Tool draw_picture 全流程（文生图）"""
    return Pipeline(
        [
            ResolveModel(),
            ValidateModelConfig(),
            PrecheckService(),
            PrecheckDecrypt(),
            ResolveSize(),
            OptimizePrompt(),
            CallApi(),
            ParseResponse(),
            ResolveImageData(),
            StoreArtifact(),
            DecryptArtifact(),
            SendImage(),
        ],
        name="action",
    )



def build_standalone_pipeline() -> Pipeline:
    """generate_image_standalone 内部备用编排（当前直接走 api_clients 入口）"""
    return Pipeline(
        [
            ValidateModelConfig(),
            PrecheckService(),
            PrecheckDecrypt(),
            ResolveSize(),
            OptimizePrompt(),
            CallApi(),
            ParseResponse(),
            ResolveImageData(),
            StoreArtifact(),
            DecryptArtifact(),
        ],
        name="standalone",
    )


# ==================== PipelineContext 构造 ====================

def make_pipeline_context(plugin: "ImageGenHost", req: GenerationRequest) -> PipelineContext:
    """构造一次请求的 PipelineContext"""
    request_ctx = RequestContext(
        plugin,
        log_prefix=req.log_prefix,
        command_message=req.command_message,
        chat_id=req.chat_id,
        stream_id=req.stream_id,
    )

    image_processor = ImageProcessor(request_ctx)

    # 按 api_format 缓存 client 实例（一次请求一份）
    client_ctx = build_client_context_from_plugin(plugin, log_prefix=req.log_prefix)
    client_cache: Dict[str, Any] = {}

    def client_factory(api_format: str):
        key = (api_format or "comfyui").lower()
        if key not in client_cache:
            client_cache[key] = get_client_class(key)(client_ctx)
        return client_cache[key]

    return PipelineContext(
        plugin=plugin,
        image_processor=image_processor,
        client_factory=client_factory,
        request_ctx=request_ctx,
    )


# ==================== GenerationRequest 构造 ====================


def _arg_get(kwargs: Dict[str, Any], key: str, default: Any = None) -> Any:
    """从 Tool kwargs 顶层取参数；空字符串视为缺失。

    SDK 2.x 的 @Tool 把 function_args 直接展开成 kwargs（含 stream_id/chat_id 等
    上下文）。
    """
    val = kwargs.get(key)
    if val not in (None, ""):
        return val
    return default


def _build_log_prefix(kwargs: Dict[str, Any]) -> str:
    """优先用群名/昵称，缺失时用群号/QQ号兜底。Tool 路径下宿主只传 id。"""
    group_name = kwargs.get("group_name")
    user_nickname = kwargs.get("user_nickname")
    group_id = str(kwargs.get("group_id") or "").strip()
    user_id = str(kwargs.get("user_id") or "").strip()
    if group_name or group_id:
        return f"[{group_name or '群' + group_id}]"
    if user_nickname or user_id:
        return f"[{user_nickname or 'QQ' + user_id} 的 私聊]"
    return "[MaisArt]"



async def build_request_from_tool_kwargs(
    plugin: "ImageGenHost",
    kwargs: Dict[str, Any],
) -> Optional[GenerationRequest]:
    """从 @Tool 注入的 kwargs 构造 GenerationRequest

    SDK 2.x 下 host 调用 Tool 时把 function_args 平铺进 kwargs，并附带
    stream_id / chat_id / group_id / user_id / platform 等上下文字段。

    返回 None 表示早退（插件被禁用 / 描述为空 / 模型禁用等已外层处理过的场景），
    调用方应直接返回 (False, msg)。
    """
    stream_id: str = str(kwargs.get("stream_id") or "")
    if not stream_id or stream_id.strip() != stream_id:
        raise ValueError("智能生图缺少宿主提供的真实 session_id")
    # 聊天流 ID 供下游步骤透传；chat_id 可能是平台目标 ID，不能与 session_id 混用。
    chat_id: str = stream_id
    log_prefix = _build_log_prefix(kwargs)

    # 2026-12-24 修复：聊天室内置生图不再受旧画图插件 plugin.enabled 开关影响
    # （默认 False 会导致 @Tool draw_picture 总是返回「已跳过」）。

    # 提取参数（Tool 路径直接从 kwargs 取）
    description = str(_arg_get(kwargs, "description", "") or "").strip()
    model_id = str(_arg_get(kwargs, "model_id", "") or "").strip()

    if not description:
        # LLM 必须通过 Tool 的 description 参数明确告诉我们要画什么
        if stream_id:
            try:
                await plugin.ctx.send.text(
                    "你需要告诉我想要画什么样的图片哦~ 比如说'画一只可爱的小猫'",
                    stream_id,
                )
            except Exception as e:
                logger.warning(f"{log_prefix} 发送空描述提示失败: {e}")
        return None

    if len(description) > 1000:
        description = description[:1000]

    return GenerationRequest(
        description=description,
        model_id=model_id,
        send_image=True,
        stream_id=stream_id,
        chat_id=chat_id,
        user_id=str(kwargs.get("user_id") or ""),
        group_id=str(kwargs.get("group_id") or ""),
        platform=str(kwargs.get("platform") or ""),
        log_prefix=log_prefix,
        source="tool",
        optimize_prompt=True,
        prompt_context="roleplay",
        prompt_language="en",
    )

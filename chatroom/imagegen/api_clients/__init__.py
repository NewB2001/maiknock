"""API客户端模块：ComfyUI 工作流客户端（线上 RunningHub / 本地实例共用同一实现）。

线上与本地通过 source（服务来源）+ api_key 区分：
runninghub-intl / runninghub-cn 走专用产物接口，local 走标准 ComfyUI HTTP API。
"""

from typing import Any, Dict, Optional, Tuple

from .base_client import BaseApiClient
from .client_context import ClientContext, ProxyConfig, build_client_context_from_plugin, build_client_context_from_extra
from .comfyui_client import ComfyUIClient

__all__ = [
    'BaseApiClient',
    'ClientContext',
    'ProxyConfig',
    'build_client_context_from_plugin',
    'build_client_context_from_extra',
    'ComfyUIClient',
    'get_client_class',
    'generate_image_standalone',
]


# API格式到客户端类的映射：当前仅 ComfyUI 工作流
CLIENT_MAPPING = {
    'comfyui': ComfyUIClient,
}


def get_client_class(api_format: str):
    """根据API格式获取对应的客户端类；未知格式回退到 ComfyUIClient。"""
    return CLIENT_MAPPING.get((api_format or "").lower(), ComfyUIClient)


async def generate_image_standalone(
    prompt: str,
    model_config: Dict[str, Any],
    size: str = "1024x1024",
    max_retries: int = 2,
    extra_config: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """独立的图片生成接口，不依赖 Action / Plugin 实例

    供外部插件直接调用，只做图片生成、不发送消息。ComfyUI 的画风、负面词和尺寸
    由工作流 JSON 决定，size 仅保留参数兼容，不参与渲染。

    Args:
        prompt: 提示词
        model_config: 模型配置字典，至少包含 source / api_key / model
        size: 兼容参数（ComfyUI 尺寸写在工作流 JSON 里，不生效）
        max_retries: 最大重试次数
        extra_config: 额外配置（如 proxy 设置），格式同 config.toml 结构

    Returns:
        (success, image_data): success 为 True 时 image_data 是 base64 或 URL
    """
    import logging
    _logger = logging.getLogger("plugin.mais_art_journal.standalone")

    client_ctx = build_client_context_from_extra(extra_config, log_prefix="[standalone]")
    client_class = get_client_class("comfyui")
    client = client_class(client_ctx)

    _logger.info(
        f"[standalone] 独立生图: model={model_config.get('model', '?')}, size={size}"
    )

    try:
        success, result = await client.generate_image(
            prompt=prompt,
            model_config=model_config,
            size=size,
            max_retries=max_retries,
        )
        if success:
            _logger.info(f"[standalone] 生图成功，数据长度: {len(result) if result else 0}")
        else:
            _logger.warning(f"[standalone] 生图失败: {result}")
        return success, result
    except Exception as e:
        _logger.error(f"[standalone] 生图异常: {e!r}")
        return False, f"独立生图异常: {str(e)[:100]}"

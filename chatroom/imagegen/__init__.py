"""聊天室内置生图模块（参考画图插件 core 移植，2026-12-20）。

- host.py     ImageGenHost：把画图 core 的 plugin 依赖接到聊天室插件
- service.py  ImageGenService：配置 / 工作流 / 试画 / 历史的入口
- config/     配置模型与读写（models / model_editor / migration / ui_schema）
- api_clients/ ComfyUI / RunningHub 客户端
- pipeline/   生图流水线（模型解析 → 校验 → 提示词优化 → 调用 → 解密 → 存储）
- webui/      trial.py：控制台绘图任务与提示词历史总账
"""
from .config import MaisArtConfig
from .host import ImageGenHost
from .pipeline import GenerationRequest, Pipeline, build_action_pipeline
from .service import ImageGenService
from .utils import ImageProcessor, RequestContext

__all__ = [
    "MaisArtConfig",
    "ImageGenHost",
    "ImageGenService",
    "Pipeline",
    "GenerationRequest",
    "build_action_pipeline",
    "ImageProcessor",
    "RequestContext",
]

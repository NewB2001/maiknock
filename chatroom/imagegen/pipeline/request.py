"""贯穿图片生成流水线的请求对象。

每次生图调用（Tool / 独立接口）都会构造一个 GenerationRequest，
沿着 Pipeline 的各个 Step 流转；中间状态共享在同一对象上，
行为开关控制每个 Step 是否短路。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional


SourceLiteral = Literal[
    "tool",          # @Tool draw_picture 智能生图
    "standalone",    # generate_image_standalone 外部调用
]

@dataclass
class GenerationRequest:
    """图片生成请求（贯穿流水线）"""

    # ==================== 输入参数 ====================
    description: str = ""
    original_description: str = ""
    prompt_context: Literal["general", "roleplay"] = "general"
    optimize_prompt: bool = False
    prompt_language: Literal["zh", "en"] = "en"
    # 提示词优化模板风格：sfw → templates，nsfw → templates/NSFW（2026-12-20）
    prompt_style: Literal["sfw", "nsfw"] = "sfw"
    # 控制台绘图专用（2026-12-21）：性别/年龄下拉框值，仅控制台链路传，聊天室恒空。
    # 有值时注入 payload 锁住 LLM 不再自行判断；空值时交 LLM 从描述推断。
    prompt_gender: Literal["", "female", "male"] = ""
    prompt_age: Literal["", "child", "teen", "young", "middle", "elder"] = ""
    # 控制台「快速绘图」角色栏（2026-12-30）：固定出场角色的冻结造型快照清单。
    # 非空时每个角色都必须出现在最终提示词里（不受 solo_mode / 多人开关影响）。
    console_characters: List[Dict[str, str]] = field(default_factory=list)
    # 图生图参考图（2026-12-30）：参考图 data URI 列表（按顺序，第 1 张主参考图；空=文生图）。
    # 模型工作流不支持参考图时由 CallApi 自动避让（不传、不报错）。
    reference_images: List[str] = field(default_factory=list)
    # 人物造型窗口（2026-12-20）：只有**聊天里的生图**才置 True —— 那条链路里
    # Bot 有可能是在画自己，需要 LLM 判断后套用 / 写回造型窗口。
    # 控制台、试生成、外部 API 调用保持 False（那边连 Bot 的概念都没有）。
    apply_appearance: bool = False
    model_id: str = ""
    size: str = ""
    # 2026-12-22：控制台专用出图等待上限覆盖（秒）；None=跟随模型卡片；0=无限制。
    # 聊天室出图不传（None），始终用模型卡片里的 wait_seconds。
    wait_seconds_override: Optional[int] = None

    # ==================== 行为开关（各 Step 自查短路） ====================
    send_image: bool = True

    # ==================== 上下文 ====================
    stream_id: str = ""
    chat_id: str = ""
    user_id: str = ""
    group_id: str = ""
    platform: str = ""
    log_prefix: str = "[MaisArt]"
    command_message: Any = None
    source: SourceLiteral = "tool"

    # ==================== 中间状态（Step 间共享） ====================
    resolved_model_config: Optional[Dict[str, Any]] = None
    workflow_guidance: Dict[str, Any] = field(default_factory=dict)
    api_format: str = ""
    final_size: str = ""
    raw_api_result: Any = None
    parsed_image_data: Optional[str] = None
    resolved_image_data: Optional[str] = None
    # 产物类型：image（正常图片）或 latent（工作流产出的 .latent 加密/张量文件，原样接收不解密）
    artifact_kind: str = "image"
    artifact_filename: str = ""
    artifact_mime: str = ""
    artifact_saved_path: str = ""
    # 进入客户端后可能已提交并计费；失败或取消不能重新放行同一用户请求。
    generation_started: bool = False
    # 只有 SDK 明确返回结果才能确认投递；取消/异常期间保留 unknown。
    delivery_state: Literal["not_sent", "unknown", "sent"] = "not_sent"

    # ==================== 输出 ====================
    success: bool = False
    error: Optional[str] = None
    user_message: Optional[str] = None
    """成功/失败时同步发送给用户的消息文案（已发送或将由 pipeline 发送）"""

    # ==================== 调试 / 额外字段 ====================
    extras: Dict[str, Any] = field(default_factory=dict)

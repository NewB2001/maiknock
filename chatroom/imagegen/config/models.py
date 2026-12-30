"""mais_art_journal 配置模型（SDK 2.x 强类型）

仅支持 ComfyUI 工作流接入：线上 RunningHub 与本地 ComfyUI 实例共用同一实现，
通过 source（来源）+ api_key 决定服务地址，用户无需手填 URL。
出图等待上限是模型级字段（ModelConfig.wait_seconds），每个模型可独立设置；
代理也是模型级字段（ModelConfig.proxy_url / use_proxy），按模型决定是否走本机代理。section：
- BasicSection：图片生成默认值
- ModelsSection：模型列表（含 items）
"""

from maibot_sdk import Field, PluginConfigBase
from pydantic import model_validator
from typing import List, Literal, Optional


# ==================== 插件元信息 ====================

class PluginSection(PluginConfigBase):
    """插件启用配置"""

    __ui_label__ = "插件启用配置"
    __ui_icon__ = "info"
    __ui_order__ = 1

    name: str = Field(
        default="麦麦绘卷",
        description="麦麦绘卷 — 基于 ComfyUI 工作流的智能图片生成插件，支持文生图/图生图自动识别",
        json_schema_extra={"label": "插件名称", "disabled": True, "order": 1},
    )
    config_version: str = Field(
        default="4.6.9",
        description="插件配置版本，由插件自动维护，升级时用于备份和迁移已有配置",
        json_schema_extra={"label": "配置版本", "disabled": True, "order": 2},
    )
    enabled: bool = Field(
        default=False,
        description="宿主加载绘卷的总开关；关闭后停止插件组件和后台任务",
        json_schema_extra={"label": "启用插件", "order": 3},
    )


# ==================== 基础配置（合并 6 块） ====================

class BasicSection(PluginConfigBase):
    """基础配置：图片生成默认值。"""

    __ui_label__ = "基础配置"
    __ui_icon__ = "settings"
    __ui_order__ = 2

    # ---- 图片生成默认 ----
    default_txt2img_model: str = Field(
        default="",
        description="默认文生图模型ID。未提供参考图的普通生图使用。留空时使用内置 model1",
        json_schema_extra={
            "label": "默认文生图模型",
            "hint": "对应模型管理中的模型ID（如model1、model2）",
            "placeholder": "model1",
            "order": 10,
        },
    )

    # ---- 提示词优化（仅配置文件开关，不在任何前端展示） ----
    prompt_optimizer_enabled: bool = Field(
        default=False,
        description="兼容旧配置；实际是否优化由每次绘图请求决定",
        json_schema_extra={"label": "提示词优化（兼容项）", "hidden": True, "order": 30},
    )
    prompt_language: Literal["zh", "en"] = Field(
        default="en",
        description="聊天室与绘图控制台优化按钮默认使用的提示词语言",
        json_schema_extra={"label": "提示词优化语言", "hidden": True, "order": 31},
    )
    prompt_style: Literal["sfw", "nsfw"] = Field(
        default="sfw",
        description="提示词优化模板风格：sfw 走 templates，nsfw 走 templates/NSFW",
        json_schema_extra={"label": "提示词风格", "hidden": True, "order": 32},
    )
    # 控制台绘图专用（2026-12-21）：性别/年龄下拉框，空白时交 LLM 自行判断。
    # 只影响控制台绘图页，聊天室生图走人物造型窗口 + 人格配置，不读这两个值。
    prompt_gender: Literal["", "female", "male"] = Field(
        default="",
        description="控制台绘图性别：空=交LLM判断，female/male=用户锁定",
        json_schema_extra={"label": "控制台绘图性别", "hidden": True, "order": 33},
    )
    prompt_age: Literal["", "child", "teen", "young", "middle", "elder"] = Field(
        default="",
        description="控制台绘图年龄档位：空=交LLM判断，其余为用户锁定",
        json_schema_extra={"label": "控制台绘图年龄", "hidden": True, "order": 34},
    )
    # 控制台「快速绘图」专用出图等待上限（2026-12-22）：留空=跟随模型卡片；0=无限制。
    # 聊天室出图不读这个字段，始终走所选模型的 wait_seconds（两边各有各的标准）。
    console_wait_seconds: Optional[int] = Field(
        default=None,
        ge=0,
        le=600,
        description="控制台「快速绘图」专用出图等待上限（秒）：留空=跟随模型卡片；0=无限制",
        json_schema_extra={"label": "控制台出图等待上限", "hidden": True, "order": 35},
    )
    # 控制台「快速绘图」角色栏持久化（2026-12-30）：标签列表（来源、冻结造型快照、角色名、顺序）。
    # TOML 不能存对象数组里混类型的情况，统一以 JSON 字符串保存，由前端读写、由后端校验。
    console_characters: str = Field(
        default="[]",
        description="控制台「快速绘图」角色栏的标签列表（JSON 字符串），保存用户已选角色与冻结的造型快照",
        json_schema_extra={"label": "控制台快速绘图角色栏", "hidden": True, "order": 36},
    )


# ==================== 模型管理 ====================

class ModelConfig(PluginConfigBase):
    """单个 ComfyUI 工作流配置"""

    __ui_label__ = "模型配置"

    id: str = Field(
        default="model1",
        description="模型内部编号，由插件自动分配，无需填写",
        json_schema_extra={"label": "模型编号（自动）", "group": "connection", "order": 0},
    )
    name: str = Field(
        default="我的绘图服务",
        description="模型显示名称，方便自己区分",
        json_schema_extra={"label": "模型名字", "group": "connection", "order": 1},
    )
    source: Literal["runninghub-intl", "runninghub-cn", "local"] = Field(
        default="runninghub-intl",
        description="绘图服务来源：RunningHub 国际版 / 国内版 / 本地 ComfyUI。服务地址由来源决定，无需填写",
        json_schema_extra={
            "label": "服务来源",
            "group": "connection",
            "order": 2,
        },
    )
    api_key: str = Field(
        default="",
        description="RunningHub 的 API 密钥；本地 ComfyUI 留空即可。服务地址由插件按来源自动拼接",
        json_schema_extra={
            "label": "API 密钥",
            "placeholder": "RunningHub 密钥（本地留空）",
            "group": "connection",
            "order": 3,
        },
    )
    local_url: str = Field(
        default="http://127.0.0.1:8188",
        description="本地 ComfyUI 的请求地址，换端口或换机器时修改这里",
        json_schema_extra={
            "label": "请求地址",
            "placeholder": "http://127.0.0.1:8188",
            "group": "connection",
            "order": 4,
        },
    )
    proxy_url: str = Field(
        default="http://127.0.0.1:7897",
        description="该模型走代理时使用的本机代理地址和端口，例如 Clash/Mihomo 的 http://127.0.0.1:7897",
        json_schema_extra={
            "label": "代理地址",
            "placeholder": "http://127.0.0.1:7897",
            "group": "connection",
            "order": 5,
        },
    )
    use_proxy: bool = Field(
        default=True,
        description="该模型是否走代理：勾选后请求经上面的代理地址转发，取消勾选则直连",
        json_schema_extra={"label": "走代理", "group": "connection", "order": 6},
    )
    model: str = Field(
        default="",
        description="从插件 workflow 目录选择的工作流 JSON 文件；提示词、画风、采样步数等绘图细节都由该文件决定",
        json_schema_extra={
            "label": "工作流文件",
            "placeholder": "选择一个 api.json 文件",
            "group": "connection",
            "order": 7,
        },
    )
    wait_seconds: int = Field(
        default=120,
        ge=0,
        le=600,
        description="此模型的出图等待上限（秒）：提交工作流后等待出图的最长时间，超时按失败处理；0=无限制（外层 Tool / API 的 660 秒时限仍生效）",
        json_schema_extra={"label": "出图等待上限（秒）", "group": "params", "order": 8},
    )


# ==================== Section 包装：解决 List 字段保存丢失 ====================


def _default_models() -> List[ModelConfig]:
    return [ModelConfig()]


class ModelsSection(PluginConfigBase):
    """模型管理"""

    __ui_label__ = "模型管理"
    __ui_icon__ = "cpu"
    __ui_order__ = 11

    items: List[ModelConfig] = Field(
        default_factory=_default_models,
        description="多模型列表。每项有独立 id 和工作流配置。可在 WebUI 增删",
        json_schema_extra={"label": "模型列表", "order": 1},
    )

    @model_validator(mode="after")
    def unique_ids(self) -> "ModelsSection":
        ids = [item.id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("模型 id 不能重复")
        return self


# ==================== 解密模型 ====================

class DecryptSection(PluginConfigBase):
    """latent 自动解密：主工作流产出 .latent 后用指定模型解出最终图片。"""

    __ui_label__ = "解密模型"
    __ui_icon__ = "lock"
    __ui_order__ = 12

    model_id: str = Field(
        default="",
        description="工作流产出 .latent 文件时自动使用的解密模型 ID；留空则关闭自动解密",
        json_schema_extra={
            "label": "解密模型",
            "hint": "从已有模型里选择负责解密的模型；留空不启用自动解密。",
            "placeholder": "选择已有模型，例如 model1",
            "order": 1,
        },
    )
    save_dir: str = Field(
        default="",
        description="加密（.latent）文件保存地址，也是解密工作流读取该文件的目录；本地 ComfyUI 的 LoadLatent 只能读取其 input 目录",
        json_schema_extra={
            "label": "加密文件保存地址",
            "hint": "latent 文件会保存到这个目录；用本地 ComfyUI 解密时请填 ComfyUI 的 input 目录。留空时保存到插件 data/latents 目录。",
            "placeholder": "例如 C:/Users/你/ComfyUI/input",
            "order": 2,
        },
    )


# ==================== 根配置 ====================

class MaisArtConfig(PluginConfigBase):
    """麦麦绘卷根配置"""

    plugin: PluginSection = Field(default_factory=PluginSection)
    basic: BasicSection = Field(default_factory=BasicSection)
    models: ModelsSection = Field(default_factory=ModelsSection)
    decrypt: DecryptSection = Field(default_factory=DecryptSection)

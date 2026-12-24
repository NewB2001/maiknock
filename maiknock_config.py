# -*- coding: utf-8 -*-
"""麦麦聊天室 · 配置模型（2026-12-24，P2-1 从 plugin.py 拆出）。

包含 PluginSection / ReplyFormatConfig / ChatroomConfig / MemoryCrossConfig /
VoiceConfig / MaiknockConfig、宿主配置页隐藏逻辑与「通用」可写字段白名单。
"""
from __future__ import annotations

from typing import Dict, Literal

from maibot_sdk import Field, PluginConfigBase

#: 插件版本号唯一来源（审计 A-3）：plugin.py 读取本模块 VERSION，文档/清单由启动自检比对。
VERSION = "0.5.0"


class PluginSection(PluginConfigBase):
    """麦麦聊天室的总开关。"""

    __ui_label__ = "插件设置"

    enabled: bool = Field(
        default=True, description="关掉后整个插件不会加载（此项由宿主读取，不是插件内部开关）",
        json_schema_extra={"label": "启用麦麦聊天室"})
    config_version: str = Field(
        default=VERSION, description="配置结构版本（宿主要求保留此项，无需修改）",
        json_schema_extra={"label": "配置版本", "hidden": True})
    sfx_enabled: bool = Field(
        default=True,
        description="页面操作音效总开关（默认打开）。关闭后聊天室页面不再播放任何提示音。",
        json_schema_extra={"label": "启用页面音效"})
    bot_reply_timeout_seconds: int = Field(
        default=180, ge=30, le=600,
        description="单个 Bot 从投递发出到回复的等待上限（秒，默认 180 秒 = 3 分钟）；"
        "私聊、群聊共用这一个上限。私聊：到点仍未回复就终止在途、写友好提示并恢复发送按钮；"
        "群聊：任一 Bot 到点未回就把这一幕整幕收口（不留僵尸在途单）、返回剧情残缺提示，"
        "等用户手动点「回到此处」重试，绝不自动截断剧情。",
        json_schema_extra={"label": "单个Bot回复等待上限（秒）"})


class ReplyFormatConfig(PluginConfigBase):
    """让麦麦的回复固定成三段式，就像这样：【他今天好像不太开心……】（把刚倒的水轻轻推到鸣人手边）先喝点水吧。并控制一条回复的篇幅。"""

    __ui_label__ = "回复格式"

    enabled: bool = Field(
        default=True,
        description="打开后，她的每条回复都会固定成三段：【】内心 →（动作）→ 直接说话。"
        "下面的「内心想法」「动作/环境」两个开关只有在这一项打开时才起作用",
        json_schema_extra={"label": "启用小说体格式"})
    内心想法: bool = Field(
        default=True,
        description="只在「启用小说体格式」打开时生效。开：每条回复都带【内心想法】（没有就让她重说一遍）；"
        "关：回复里永远不会出现【】内容",
        json_schema_extra={"label": "内心想法【】"})
    动作环境: bool = Field(
        default=True,
        description="只在「启用小说体格式」打开时生效。开：每条回复都带（动作或环境描写）（没有就让她重说一遍）；"
        "关：回复里永远不会出现（）内容",
        json_schema_extra={"label": "动作/环境（）"})

    # ⚠️ 配置窗口只有一个中文下拉档位——档位自带字数范围，从源头防呆：
    #    用户选不到「最大 < 最小」，不需要任何数值输入校验（0.3.3 用户拍板）
    #    「自由」= 不注入任何字数契约，麦麦完全自己决定篇幅
    # 宿主开关快捷入口：会直接写回宿主 bot_config.toml（上下游冲突，必须放在一起配）
    enable_response_post_process: bool = Field(
        default=True,
        description="宿主开关快捷入口（对应 [response_post_process] enable_response_post_process）。"
                    "关掉后宿主不再做错别字/分段等后处理；本插件的小说体格式由自己保证，不受影响。",
        json_schema_extra={"label": "宿主·启用回复后处理"})
    remove_bracket_content: bool = Field(
        default=False,
        description="宿主开关快捷入口（对应 [response_post_process] remove_bracket_content）。"
                    "⚠️ 开启会清掉（）里的动作/环境描写，残掉本插件的「小说体格式」，建议保持关闭。",
        json_schema_extra={"label": "宿主·清理括号内容（开启会破坏小说体）"})
    # 2026-12-22 用户重定梯度：每档宽60字、中点差40字、相邻重叠20字——
    # 超短 50~110 / 简短 90~150 / 适中 130~190 / 详细 170~230，「自由」不变。
    # 改档位名须同步 reply_length.py 的 PRESETS + webui/index.html 下拉 + config.example.toml。
    回复篇幅: Literal[
        "超短（50~110字）",
        "简短（90~150字）",
        "适中（130~190字）",
        "详细（170~230字）",
        "自由",
    ] = Field(
        default="简短（90~150字）",
        description="选一个档位决定麦麦一条回复的篇幅。字数按全文算（含【】内心和（）动作），"
        "是软性篇幅目标。超短=50到110字，简短=90到150字，适中=130到190字，"
        "详细=170到230字，自由=不限制、麦麦自己决定。",
        json_schema_extra={"label": "回复篇幅（一句话选档位）"})


class ChatroomConfig(PluginConfigBase):
    """聊天室行为参数：表情包概率、媒体生成排队闸门。"""

    __ui_label__ = "聊天室参数"

    # 2026-12-15：总开关 enabled / mock 模式已删除（聊天室=插件本体，恒开恒 real）。
    # 本次把原本隐藏的内部键暴露到本分组（用户拍板）：中文标题、可配置。
    emoji_probability: float = Field(
        default=0.25, ge=0.0, le=1.0,
        description="Bot 回复携带表情包的概率（0~1）。聊天历史里每条回复都带表情图注 ⇒ 模型会照抄、几乎每轮都发；"
        "这道闸门把实际发送频率压下来，不依赖模型自觉。",
        json_schema_extra={"label": "表情包概率", "step": 0.05})
    auto_purge_deleted_bot_streams: bool = Field(
        default=True,
        description="每次启动清理已被宿主删除的 Bot 对应的私聊流与账本孤儿（幂等，不删记忆）。"
        "⚠️ 高级项：不显示在配置窗口，直接改 config.toml。",
        json_schema_extra={"hidden": True})
    voice_probability: float = Field(
        default=0.2, ge=0.0, le=1.0,
        description="每条回复附带语音的概率。",
        json_schema_extra={"label": "生语音概率", "step": 0.05})
    image_probability: float = Field(
        default=0.05, ge=0.0, le=1.0,
        description="每条回复附带图片的概率。",
        json_schema_extra={"label": "生图片概率", "step": 0.05})
    media_gate_image_limit: int = Field(
        default=1, ge=1, le=8,
        description="生图并发槽数（基于同一生图 API Key 的前提：同一模型卡片下的生图任务共用此并发数，"
        "超出会排队；不同模型卡片各自独立）。多 Bot 共用一个下游账号时，超出并发上限会报 421/1520，排队可避开。",
        json_schema_extra={"label": "生图并发数"})
    media_gate_image_wait_seconds: int = Field(
        default=150, ge=1,
        description="生图排队最多等多少秒，超时则发失败提示。",
        json_schema_extra={"label": "生图排队超时（秒）"})
    media_gate_voice_limit: int = Field(
        default=10, ge=1, le=64,
        description="语音合成并发槽数（默认 10：TokenHub MiniMax 语音文档未明示并发数，"
        "腾讯云传统 TTS 的 20 路是另一套产品、不适用；10 为保守值。硅基流动按 RPM/TPM 限流）。"
        "排不到队时回退纯文字（黄字强制语音则整条不发）。",
        json_schema_extra={"label": "语音并发数"})
    media_gate_voice_wait_seconds: int = Field(
        default=30, ge=1,
        description="单条语音从开始到拿到最终音频的总时限（秒），排队和合成都算在内，"
        "超时算失败（黄字强制语音则整条不发）。",
        json_schema_extra={"label": "语音生成超时（秒）"})
    # 2026-12-24 修复：与 _GENERAL_CONFIG_FIELDS / console.json 对齐（按 Bot 分流生图配置）
    bot_image_models_json: str = Field(
        default="{}", description="按 Bot 分流生图模型（内部 JSON）",
        json_schema_extra={"hidden": True})
    bot_image_prompt_json: str = Field(
        default="{}", description="按 Bot 分流提示词语言/风格（内部 JSON）",
        json_schema_extra={"hidden": True})


class MemoryCrossConfig(PluginConfigBase):
    """跨流记忆：让麦麦能想起别的聊天流说过的话。⚠️ 改完需重启 Bot 才生效。"""

    __ui_label__ = "跨流记忆"

    # 宿主前端不支持 depends_on（见本文件 0.3.4 注释），联动放在后端保存时做：
    # 总闸关 ⇒ 后两个强制关；总闸从关翻到开 ⇒ 后两个自动全开（之后允许单独关）。
    # 这里用 description 把依赖关系写清楚，避免用户配出无效组合。
    heuristic_memory_cross_chat_enabled: bool = Field(
        default=True,
        description="⚠️ 总闸：允许从一个聊天流召回另一个聊天流的近期内容。"
                    "关掉时下面两个开关会被强制关闭（即使打开也不生效）；"
                    "从关翻到开时下面两个会自动全部打开，之后可单独关掉。"
                    "⚠️ 修改后需重启 Bot 才会生效。",
        json_schema_extra={"label": "允许跨聊天流拉起记忆"})
    heuristic_memory_group_to_private_enabled: bool = Field(
        default=True,
        description="私聊时能不能想起群聊里聊过的内容。"
                    "只在「允许跨聊天流拉起记忆」打开时生效；总闸关闭时会被强制关闭。"
                    "⚠️ 修改后需重启 Bot 才会生效。",
        json_schema_extra={"label": "私聊拉起群聊记忆"})
    heuristic_memory_private_to_group_enabled: bool = Field(
        default=True,
        description="群聊时能不能想起私聊里聊过的内容。"
                    "只在「允许跨聊天流拉起记忆」打开时生效；总闸关闭时会被强制关闭。"
                    "⚠️ 修改后需重启 Bot 才会生效。",
        json_schema_extra={"label": "群聊拉起私聊记忆"})
    mentioned_bot_reply: bool = Field(
        default=False,
        description="宿主开关快捷入口（对应 bot_config.toml 的 mentioned_bot_reply）。"
                    "开启它可能会导致麦麦Bot多嘴（提到名字就更容易回复，真群聊里也会生效）。",
        json_schema_extra={"label": "提及必回复（开启它可能会导致麦麦Bot多嘴）"})
    chat_summary_writeback_message_threshold: int = Field(
        default=18, ge=1, le=1000,
        description="攒够多少条消息才把聊天内容写成长期记忆（默认 18，宿主原值 36）。"
                    "调小能让刚说的话更快被别的流想起；但每次写回都会额外调用一次 LLM 生成摘要，"
                    "18→5 约 3.6 倍 token 开销。越小越费 token，别一上来就个位数。"
                    "⚠️ 修改后需重启 Bot 才会生效。",
        json_schema_extra={"label": "聊天摘要写回阈值"})
    heuristic_memory_recall_window_size: int = Field(
        default=20, ge=1, le=1000,
        description="生成「当前聊天印象」时回看本流最近多少条消息（宿主原值 20）。"
                    "这是目标流能否自然拉起跨流记忆的窗口门槛：调小能更快触发、更省 token，"
                    "但印象上下文变短，召回质量可能下降；答非所问时先调回 20 复测。"
                    "⚠️ 修改后需重启 Bot 才会生效。",
        json_schema_extra={"label": "召回印象窗口"})


class VoiceConfig(PluginConfigBase):
    """内置语音合成（第一版：所有 Bot 共用同一份服务商、音色与 Key）。"""

    __ui_label__ = "语音"

    provider: str = Field(
        default="tencenthub",
        description="当前服务商类型（兼容旧配置；三级树以 providers_json 为准）。",
        json_schema_extra={"label": "服务商"})
    api_key: str = Field(
        default="",
        description="当前服务商的 API Key，只保存在本机配置里，不会写进日志。",
        json_schema_extra={"label": "API Key"})
    api_keys: Dict[str, str] = Field(
        default_factory=dict,
        description="按服务商分开保存的 API Key，只保存在本机配置里。",
        json_schema_extra={"hidden": True, "label": "各服务商 API Key"})
    providers_json: str = Field(
        default="",
        description="服务商→模型→音色三级树的 JSON；空时用内置默认树。",
        json_schema_extra={"hidden": True, "label": "服务商树"})
    bot_routes_json: str = Field(
        default="{}",
        description="每个 Bot 单独选择的服务商、模型与音色路由。",
        json_schema_extra={"hidden": True, "label": "Bot 音色路由"})
    active_provider: str = Field(
        default="",
        description="当前用于合成的服务商 id。",
        json_schema_extra={"hidden": True, "label": "当前服务商"})
    active_model: str = Field(
        default="",
        description="当前用于合成的模型 id。",
        json_schema_extra={"hidden": True, "label": "当前模型"})
    active_voice: str = Field(
        default="",
        description="当前用于合成的音色 id。",
        json_schema_extra={"hidden": True, "label": "当前音色"})
    service_name: str = Field(
        default="腾讯云TokenHub",
        description="服务商显示名字，只用于页面区分。",
        json_schema_extra={"label": "服务商名字"})
    endpoint: str = Field(
        default="https://tokenhub.tencentmaas.com/v1/wand/minimax-tts/sync_tts",
        description="语音合成接口完整地址。切换服务商后要同步改这里。",
        json_schema_extra={"label": "接口地址"})
    model: str = Field(
        default="minimax-speech-2.8-turbo",
        description="语音模型 ID。",
        json_schema_extra={"label": "模型"})
    voice: str = Field(
        default="Chinese (Mandarin)_Warm_Girl",
        description="音色 ID。",
        json_schema_extra={"label": "音色"})
    voice_name: str = Field(
        default="温暖少女",
        description="音色显示名称，可修改。",
        json_schema_extra={"label": "音色名称"})
    voice_reference_file: str = Field(
        default="",
        description="本地素材音色使用的参考音频路径。",
        json_schema_extra={"label": "参考音频文件"})
    voice_reference_text: str = Field(
        default="",
        description="本地素材音色对应的参考录音文字。",
        json_schema_extra={"label": "参考录音文字"})
    voice_editor_mode: str = Field(
        default="id",
        description="音色编辑方式：id 为远程 ID 导入，reference 为本地素材导入。",
        json_schema_extra={"label": "音色导入方式"})
    response_format: Literal["wav", "mp3"] = Field(
        default="wav",
        description="音频输出格式。",
        json_schema_extra={"label": "音频格式"})
    speed: float = Field(
        default=1.0, ge=0.5, le=2.0,
        description="语速倍率。",
        json_schema_extra={"label": "语速", "step": 0.1})

    # 高级内部项，不在聊天室配置窗口显示，手改 config.toml 可覆盖。
    timeout_seconds: int = Field(
        default=90, ge=5, le=300,
        description="单次语音合成请求超时（秒）。",
        json_schema_extra={"hidden": True})
    max_audio_size_mb: int = Field(
        default=20, ge=1, le=100,
        description="单条音频大小上限（MiB）。",
        json_schema_extra={"hidden": True})
    # 2026-12-22：语音情绪自动判定（被动技能）总开关；默认开启，不显示在配置窗口。
    # 服务商/模型不支持 emotion 时即使开启也会自动跳过；关掉则完全按模型默认自动语气。
    emotion_optimize_enabled: bool = Field(
        default=True,
        description="语音情绪自动判定（被动技能）：正则词表先行 + LLM 兜底；服务商/模型不支持时自动跳过。",
        json_schema_extra={"hidden": True})


class MaiknockConfig(PluginConfigBase):
    """麦麦聊天室插件总配置。"""

    __ui_label__ = "麦麦聊天室"

    plugin: PluginSection = Field(default_factory=PluginSection, description="插件开关")

    reply_format: ReplyFormatConfig = Field(default_factory=ReplyFormatConfig, description="回复格式")

    chatroom: ChatroomConfig = Field(default_factory=ChatroomConfig, description="聊天室参数")

    memory_cross: MemoryCrossConfig = Field(default_factory=MemoryCrossConfig, description="跨流记忆")

    voice: VoiceConfig = Field(default_factory=VoiceConfig, description="语音")


def _clear_host_plugin_config_page() -> None:
    """宿主「插件扩展 → 麦麦聊天室」配置页不再展示任何字段。

    所有配置项已经收拢到聊天室使用页的「配置 → 通用」里；这里通过 SDK 的
    ``hidden`` 元数据把宿主自动生成的四个配置节清空，避免两边重复、互相矛盾。
    只改展示元数据，不动 config.toml 的读写与运行时默认值。
    """
    for section in (PluginSection, ReplyFormatConfig, ChatroomConfig, MemoryCrossConfig, VoiceConfig):
        section.__ui_label__ = ""
        section.__doc__ = ""
        for field in (getattr(section, "model_fields", None) or {}).values():
            extra = field.json_schema_extra
            if isinstance(extra, dict):
                extra["hidden"] = True
            else:
                field.json_schema_extra = {"hidden": True}


_clear_host_plugin_config_page()


#: 聊天室「使用页 → 通用」五个模块的可写字段白名单。
#: 格式：section -> key -> (类型, 最小值, 最大值, 可选值)。
#: 白名单之外的键（config_version / auto_purge_deleted_bot_streams / 子表等）一律不碰。
_GENERAL_CONFIG_FIELDS: Dict[str, Dict[str, tuple]] = {
    "plugin": {
        "sfx_enabled": ("bool", None, None, None),
        "bot_reply_timeout_seconds": ("int", 30, 600, None),
    },
    "reply_format": {
        "内心想法": ("bool", None, None, None),
        "动作环境": ("bool", None, None, None),
        "enable_response_post_process": ("bool", None, None, None),
        "remove_bracket_content": ("bool", None, None, None),
        "回复篇幅": ("enum", None, None, (
            "超短（50~110字）", "简短（90~150字）", "适中（130~190字）",
            "详细（170~230字）", "自由",
        )),
    },
    "chatroom": {
        "emoji_probability": ("float", 0.0, 1.0, None),
        "voice_probability": ("float", 0.0, 1.0, None),
        "image_probability": ("float", 0.0, 1.0, None),
        "media_gate_image_limit": ("int", 1, 8, None),
        "media_gate_image_wait_seconds": ("int", 1, None, None),
        "media_gate_voice_limit": ("int", 1, 64, None),
        "media_gate_voice_wait_seconds": ("int", 1, None, None),
        "bot_image_models_json": ("json", None, None, None),
        "bot_image_prompt_json": ("json", None, None, None),
    },
    "voice": {
        "provider": ("str", None, None, None),
        "api_key": ("str", None, None, None),
        "api_keys": ("dict", None, None, None),
        "providers_json": ("json", None, None, None),
        "bot_routes_json": ("json", None, None, None),
        "active_provider": ("str", None, None, None),
        "active_model": ("str", None, None, None),
        "active_voice": ("str", None, None, None),
        "service_name": ("str", None, None, None),
        "model": ("str", None, None, None),
        "voice": ("str", None, None, None),
        "voice_name": ("str", None, None, None),
        "voice_reference_file": ("str", None, None, None),
        "voice_reference_text": ("str", None, None, None),
        "voice_editor_mode": ("enum", None, None, ("id", "reference")),
        "response_format": ("enum", None, None, ("wav", "mp3")),
        "speed": ("float", 0.5, 2.0, None),
    },
    "memory_cross": {
        "heuristic_memory_cross_chat_enabled": ("bool", None, None, None),
        "heuristic_memory_group_to_private_enabled": ("bool", None, None, None),
        "heuristic_memory_private_to_group_enabled": ("bool", None, None, None),
        "mentioned_bot_reply": ("bool", None, None, None),
        "chat_summary_writeback_message_threshold": ("int", 1, 1000, None),
        "heuristic_memory_recall_window_size": ("int", 1, 1000, None),
    },
}

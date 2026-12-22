# -*- coding: utf-8 -*-
"""麦麦聊天室子包（插件的核心模块）。

**这是什么**：聊天室的中控 —— 挑人、写台词、递话、收话、管房间。
**和内核的关系**：内核是「能力内核」（小说体怎么写、剧情时间怎么算），
聊天室是「操作界面」（让人挑人写词看记录）。合并成一个插件后，
同一个插件同时提供这两样能力，**不需要插件间通信**（宿主没有那个通道）。

**目录**：
- ``mock_data.py`` —— 共享常量与媒体素材池（历史文件名，无演示模式逻辑）
- ``service.py``   —— 中控服务：业务逻辑（恒 real，真递话真收话）
- ``api.py``       —— WebUI 接口面（混入类；唯一依赖宿主的地方是 ``maibot_sdk.API``）
- ``ledger.py``    —— 共享账本（跨 Bot 交换消息的载体，SQLite）
- ``hostinfo.py``  —— 工作区定位 + 受管 Bot 名单 + 「我是哪个 Bot」
- ``splitter_guard.py`` —— 按会话关掉宿主分段（纯逻辑，可离线单测）

⚠️ **加载约定**（踩坑 22 的延续）：宿主按文件路径加载插件主文件，
``sys.path`` **不含**插件目录 ⇒ 兄弟模块不能裸 ``import``。
本包由 plugin.py 用 ``_load_package()`` 按路径加载并**先注册进 sys.modules**，
包内一律用**相对 import**（``from .mock_data import ...``）。

⚠️ **本包被 import 时不碰 maibot_sdk** —— 只有 ``api.py`` 需要它，
而它是**惰性**导入的（见本文件的 ``__getattr__``）⇒
``service`` / ``mock_data`` / ``ledger`` / ``hostinfo`` 都能离线单测。

版本：见 plugin.py 的 VERSION 常量。
"""
from __future__ import annotations

from typing import Any

# 这几个子模块**只依赖标准库**（talkrules 的 tomlkit 在函数内惰性导入）⇒ 直接导入，不走惰性
from . import (
    botavatar,
    collector,
    config_drift,
    errorscan,
    export,
    gateway,
    hostinfo,
    identity,
    imageapi,
    ledger,
    media_gate,
    media_probability,
    medianotice,
    mock_data,
    orphan_bot_data,
    private_pause,
    privateguard,
    puppet,
    service,
    splitter_guard,
    talkrules,
    talkvalve,
    tts,
    tts_emotion,
    worker,
)
from .gateway import GatewayPool, MaimConnection, build_envelope
from .identity import session_id_for_group, session_id_for_private, virtual_group_id
from .ledger import ChatroomLedger
from .puppet import should_abort_reply
from .service import ChatroomService
from .talkvalve import TalkValve
from .worker import DeliveryWorker

__all__ = [
    "ChatroomApiMixin",
    "ChatroomLedger",
    "ChatroomService",
    "DeliveryWorker",
    "GatewayPool",
    "MaimConnection",
    "TalkValve",
    "api_mixin",
    "build_envelope",
    "collector",
    "config_drift",
    "errorscan",
    "export",
    "gateway",
    "hostinfo",
    "identity",
    "imageapi",
    "ledger",
    "media_gate",
    "media_probability",
    "medianotice",
    "mock_data",
    "orphan_bot_data",
    "privateguard",
    "puppet",
    "service",
    "session_id_for_group",
    "session_id_for_private",
    "should_abort_reply",
    "splitter_guard",
    "talkrules",
    "talkvalve",
    "tts",
    "tts_emotion",
    "virtual_group_id",
    "worker",
]


def __getattr__(name: str) -> Any:
    """惰性导出（PEP 562）。

    ``ChatroomApiMixin`` 住在 ``api.py``，而 ``api.py`` 依赖 ``maibot_sdk``。
    做成惰性 ⇒ ``import chatroom``（或离线单测 service / mock_data / ledger / hostinfo）
    不会把宿主 SDK 拖进来。

    ⚠️⚠️ **绝对不能在函数体里写 ``from . import xxx``**（2026-12-06 实测事故）：
    ``from . import X`` 会先 ``getattr(本包, 'X')`` ⇒ 属性还不存在 ⇒ 又触发本函数
    ⇒ 再 ``from . import X`` ⇒ **无限递归**。实测报
    ``旁听记忆补写失败：RecursionError('maximum recursion depth exceeded')``，
    「静默 Bot 记住发生了什么」这个功能因此**一次都没生效过**。
    ⇒ 一律用 ``importlib.import_module`` 按全名导入子模块。
    """
    import importlib

    if name == "ChatroomApiMixin":
        return importlib.import_module(f"{__name__}.api").ChatroomApiMixin
    if name == "memory_write":
        # 2026-12-05：记忆补写由 plugin.py 的旁听钩子取用（包名不是 chatroom，
        # 外部不能写 ``from .chatroom.memory_write import``，只能走包属性）。
        return importlib.import_module(f"{__name__}.memory_write")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def api_mixin() -> Any:
    """返回 API 混入类（显式取用，避免属性式惰性导入在类定义处不好读）。"""
    from .api import ChatroomApiMixin

    return ChatroomApiMixin

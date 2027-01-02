# -*- coding: utf-8 -*-
"""麦麦聊天室 · 中控服务（聊天室的业务逻辑）。


无宿主导入（除类型标注）=> 可离线单测。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
import logging
import math
import os
import random
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .mediaref import (
    build_image_delivery_segments,
    data_uri_to_b64,
    is_inline,
    media_chunk,
    media_chunk_count,
    pack_media,
    parse_media_id,
)
from . import imageapi  # 内置生图后端注入（set_local_imagegen）与历史读取
from .imageapi import call_image_api, fetch_image_history, _unwrap_api_payload  # 生图 API + 由绘图插件总账读取图片
from .media_gate import MediaGate, image_gate_key  # 2026-12-15 跨 Bot 媒体生成闸门（共享账本排队）
from .mock_data import (
    DELAY_MAX_SECONDS,
    DELAY_MIN_SECONDS,
    DELAY_NAMED_SECONDS,
    DELAY_SPONTANEOUS_SECONDS,
    EMOJI_POOL,
    IMAGE_POOL,
    MEMBER_POOL,
    NARRATOR,
    ROOMS,
    STATUS_GATEWAY_OFF,
    STATUS_LABELS,
    STATUS_READY,
    STATUS_STOPPED,
    VOICE_POOL,
)
from . import botavatar
from . import medianotice as medianotice_mod
from . import warmup as warmup_mod
from .errorscan import describe_report
from .hostinfo import (
    bot_config_path, bot_working_dir, default_imagegen_data_dir, default_ledger_path,
    find_workspace_root, pick_bot_member, read_bot_config, read_bots,
)
from .identity import (
    DEFAULT_PLATFORM, account_of, session_id_for_group,
    session_id_for_private, virtual_group_id,
)
from .puppet import can_speak_as, drop_ids, is_puppet_member, puppet_member_ids
from .ledger import (
    APPEARANCE_FIELDS, MASTER_NSFW_SENTENCE, PROACTIVE_CONFIG_KEY, VOIDED_FOLD_KEY,
    default_proactive_config, master_nsfw_enabled,
    parse_proactive_config, serialize_proactive_config,
    REF_IMAGE_LIMIT, parse_ref_images,
    _INFLIGHT_EXEMPT_RES,
)

#: 新消息未读计数的 meta 键（2026-12-05）：{room:{room_id:n}, peer:{peer_id:n}}
#: iframe 沙箱禁 localStorage ⇒ 落账本 meta 才能跨窗口切换 / 重启保留。
UNREAD_KEY = "unread_chatroom"

# ★ 2026-12-28「停止本轮」宿主发送闸门：账本 meta 键前缀 + 兜底有效期（秒）。
#   命中后宿主 send_service.before_send 直接中止：不写 mai_messages、不触发
#   人物事实 / 摘要写回；该房间出现新投递（用户又发消息）即自动作废。
STOP_GATE_PREFIX = "stop_gate:"
STOP_GATE_TTL = 300.0
from .personality_store import (
    PERSONALITY_FIELDS as PERSONALITY_ELEMENTS,
    read_bot_personality, write_bot_personality,
)
from .roster import build_roster, is_selectable
from . import export as export_mod, formation, forget, narrator
from . import cleanup as cleanup_mod
from .export_service import ExportServiceMixin
from .unreadstate import UnreadStateMixin

_log = logging.getLogger("plugin.maiknock.webui_companion")
CHUNK_SIZE = 240000
#: 导出预览字符上限（宿主单条响应上限 512 KiB；完整导出走「保存到本地」后端落盘）
EXPORT_PREVIEW_MAX_CHARS = 60_000

#: 纯图片消息行的 content 形如「（图N）」——重放校验时不算「有可重放内容」
#: （2026-12-05：图片在重投范围里，但**旁白带图先不开发**，见 replay 相关注释）
_IMAGE_ONLY_RE = re.compile(r"^（图\d+）$")
#: 宿主 registry 的 bot_id 形如 32 位小写十六进制（2026-12-30：界面绝不能把它当名字显示）
_BOT_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _looks_like_bot_id(value: Any) -> bool:
    """看起来像不像原始 bot_id（32 位十六进制）。"""
    return bool(_BOT_ID_RE.match(str(value or "").strip().lower()))

# 聊天室子模块自己的版本号（插件总版本见 plugin.py 的 VERSION 常量）
CHATROOM_VERSION = "0.1.0"

# ── 用户发图限额（2026-11-29）──────────────────────────────────────
#: 一条消息最多带几张图（一次性发多张的「多张」帽；太多麦麦也数不过来）
MAX_ATTACH_IMAGES = 9
#: 单个上传的 data URI 字符数上限（≈9MB 图；base64 是 4/3 膨胀）
MAX_UPLOAD_CHARS = 12_000_000
#: 单片字符数上限。⚠️ 宿主桥两层硬限（2026-11-29 实测踩雷）：绑定参数
#: max_length ≤ 65536（webui_schema.Parameter），且**整个 args JSON ≤ 65536
#: 字节**（MAX_ARGUMENT_BYTES）⇒ 片长封顶 60000，给 upload_id/index 等
#: 结构留余量；240K/片的初版会让插件注册直接失败（WebUI 整个下线）。
MAX_UPLOAD_CHUNK_CHARS = 60_000
#: 单个上传最多切几片（60K/片 × 220 ≈ 13.2M 字符，与上面的帽互相兜底）
MAX_UPLOAD_CHUNKS = 220
#: 同时在暂存里的 upload 个数上限（防内存膨胀）
MAX_UPLOADS_LIVE = 24

# ── 衣橱逆向区图片（2026-12-30）：单张上限 5MB，分片上传暂存 ──────────
#: 单张图片原始字节上限 5MB（需求文档《人物造型-2026-12-22》§12.2 逆向区）
MAX_WARDROBE_IMAGE_BYTES = 5 * 1024 * 1024
#: data URI 字符数上限（5MB 原图 base64 后约 6.99M 字符，留点余量；超过直接按「图片太大」拒绝）
MAX_WARDROBE_IMAGE_DATA_CHARS = 7_000_000

# ── 原生「另存为」窗口（2026-12-23）：语音下载复用图片保存那套 ─────────
# 2026-12-23 提速：不再每次冷启动 PowerShell 跑 WinForms（约 1.2 秒），改由
# _ask_media_save_path 在进程内直接调用 Win32 GetSaveFileNameW（同一个系统
# 「另存为」对话框，实测弹出约 0.19 秒）。


class ChatroomService(UnreadStateMixin, ExportServiceMixin):
    """聊天室的业务逻辑（S1：全部演示数据）。"""

    def __init__(self, plugin: Any = None) -> None:
        super().__init__()
        # 插件实例（拿 ctx / 配置用）。⚠️ 构造时插件可能还没构造完 ⇒
        # 只存引用、不在这里读配置；一切读取都在调用时惰性做。
        self._plugin = plugin
        self._rooms: List[Dict[str, Any]] = [dict(room) for room in ROOMS]
        # 2026-12-01：标记「是否已从账本恢复」。未恢复前 _rooms 还是出厂假数据，
        # 若这时来写操作会把出厂假房间 persist 进真账本 ⇒ 必须先 restore 再写。
        self._state_restored = False
        # 2026-12-24：上次 restore 时的成员 id 基线（save_state 只删基线内且本次移除的成员）
        self._member_baseline: Optional[Set[str]] = None
        self._room_counter: int = len(self._rooms)
        # 预置时间线已经占掉第 1、2 幕，第一次提交要从第 3 幕开始，否则幕号会撞车。
        self._turn_counter: int = 2
        # 群员登记表：**必须是本实例自己的副本**。
        # 直接改模块级的 MEMBER_POOL 会把常量改坏 —— 改个名字就会让
        # 按名字查人的预置时间线查不到人，bootstrap 直接 502。
        self._members: Dict[str, Dict[str, Any]] = {
            member["member_id"]: dict(member) for member in MEMBER_POOL
        }
        # 用户在房间里自建的群员（假数据，只存在内存里）
        self._custom_counter: int = 0
        # 「我的角色」= 我自己演的那些角色，**全局一份、有顺序**（不挂在某个房间下）。
        # 顺序会影响剧本框里角色下拉的排列，也影响私聊窗口的默认发言人。
        self._my_role_order: List[str] = [
            member["member_id"] for member in MEMBER_POOL if member.get("kind") == "user_role"
        ]
        # 「最近使用的角色」—— 私聊窗口默认选中它（用户拍板：默认选最近操作的，
        # 只有最近没操作过任何角色才选前排）。iframe 沙箱没有 localStorage，
        # 跨重载只能记在共享账本的 meta 表里（提交台词时顺手写入，见 _real_submit_*）。
        self._last_used_role: str = ""
        # 禁言（房间 × Bot）：内存态一份
        # （写事务回滚），靠它保证当次会话内生效；real 模式另存共享账本（跨进程可见）。
        self._room_mutes: Dict[str, Set[str]] = {}

        # 「私聊对象」是另一个上游名单（Bot 群员）。
        # 层级：**我的角色 / 私聊对象（上游） → 房间群员（下游）**，
        # 下游只能用上游已经有的角色。
        self._peer_order: List[str] = [
            member["member_id"] for member in MEMBER_POOL if member.get("kind") == "bot"
        ]
        # 用户是否拖拽过私聊对象（2026-12-05）：拖过之后前端按这个顺序排，否则按聊天时间。
        self._peer_order_custom: bool = False
        # 用户发图的**分片上传暂存**（2026-11-29）：前端大图走 push_media 分片推，
        #    这里按 upload_id 拼装；submit 时取走（消费）转成消息/投递段。
        #    形状：{upload_id: {"chunks": {index: str}, "total": int, "at": float}}
        self._uploads: Dict[str, Dict[str, Any]] = {}

        # 「按 Bot 清理数据」的后台任务表（2026-11-30）：
        #   页面 action 只负责**启动**任务并返回 task_id ⇒ 避开宿主 10 秒超时；
        #   前端轮询 shell_cleanup_status 拿进度/报告。
        #   ⚠️ 内存态：插件热重载会丢 ⇒ 页面要提示「重载后请查日志」，
        #      但清理本身是幂等的，重复点不会造成二次伤害。
        self._cleanup_tasks: Dict[str, Dict[str, Any]] = {}

        # Bot 头像磁盘读取缓存（2026-11-30）：{bot_id: (文件签名, data URI)}。
        # 各 Bot 自报进账本的头像可能滞后 ⇒ 中控读**本人磁盘上的原图**为准；
        # 按 mtime/size 缓存，避免 8s 轮询反复解 2.5MB 原图。
        self._avatar_disk_cache: Dict[str, tuple] = {}

        # 内置生图服务（2026-12-20 合并自画图插件；懒建，见 _imagegen）
        self._imagegen_service: Any = None
        # 语音另存为窗口（2026-12-23）：后台线程弹窗 + 前端轮询 dialog_id
        self._save_dialogs: Dict[str, Any] = {}
        self._save_dialog_lock = threading.RLock()

        # 2026-12-23：网页按钮调 LLM 的通用后台任务表（同 _cleanup_tasks 口径）。
        # 宿主 WebUI action/query 网关硬超时 10s，LLM 常需 11~40s ⇒ 点下立刻返回
        # job_id、后台跑原函数、页面轮询状态，不动宿主、不改原函数一行。
        self._llm_jobs: Dict[str, Dict[str, Any]] = {}
        self._llm_jobs_lock = threading.RLock()
        self._llm_job_tasks: Dict[str, Any] = {}

    # ── 内置生图（2026-12-20 合并自画图插件）────────────────────

    def _imagegen_data_dir(self) -> Path:
        """内置生图数据目录：工作区根 ``maichat/artjournal_data``（多 Bot 共用一份）。

        2026-12-20：原来在插件目录 ``plugins/maiknock/artjournal_data``，
        多 Bot 各有一份插件副本时会各揣一套 ⇒ 挪到宿主侧共享位置（与账本同目录）。
        定位不到工作区时退回插件目录旧路径，保证生图功能不中断。
        """
        workspace = self._workspace()
        if workspace is None:
            workspace = find_workspace_root(Path(__file__).resolve().parent)
        if workspace is not None:
            return default_imagegen_data_dir(Path(workspace))
        _log.warning("[聊天室][内置生图] 找不到工作区根，生图数据退回插件目录旧路径")
        return Path(__file__).resolve().parent.parent / "artjournal_data"

    def _imagegen(self):
        """拿内置生图服务实例（懒建；配置/工作流/历史在工作区 maichat/artjournal_data/）。"""
        if getattr(self, "_imagegen_service", None) is None:
            from .imagegen.host import ImageGenHost
            from .imagegen.service import ImageGenService

            data_dir = self._imagegen_data_dir()
            self._imagegen_service = ImageGenService(ImageGenHost(self._plugin, data_dir))
            # 聊天室生图链路（imageapi.call_image_api / fetch_image_history）改为本地直调
            try:
                imageapi.set_local_imagegen(self._imagegen_service)
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][内置生图] 注入本地生图后端失败：%r", exc)
        return self._imagegen_service

    async def img_load(self) -> Dict[str, Any]:
        """读取图片标签页的模型配置（模型列表 / 默认模型 / 解密模型 / 字段元信息）。"""
        return self._imagegen().load_models()

    async def img_save(self, payload: str = "", revision: str = "") -> Dict[str, Any]:
        """保存图片标签页的模型配置（revision 乐观锁）。"""
        return self._imagegen().save_models(payload, revision)

    async def img_workflow_files(self) -> Dict[str, Any]:
        return self._imagegen().list_workflow_files()

    async def _console_optimize_prompt(
        self,
        prompt: str,
        *,
        prompt_language: str = "en",
        prompt_style: str = "sfw",
        prompt_gender: str = "",
        prompt_age: str = "",
        model_id: str = "",
        characters: Optional[List[Dict[str, str]]] = None,
        reference_images: Optional[List[str]] = None,
        log_prefix: str = "[控制台][提示词优化]",
    ) -> Tuple[bool, str]:
        """控制台专用的纯提示词优化（不生图）：与生图流水线 OptimizePrompt 同参。

        2026-12-22：提示词优化从「开始绘图」解耦成独立按钮；随机生成提示词的第二层也走这里。
        2026-12-30：``characters``（角色栏固定出场角色）非空时走固定出场分段格式，
        隐藏的性别/年龄不再参与提示词优化。
        """
        from .imagegen.config import get_model_config
        from .imagegen.utils import optimize_prompt
        from .imagegen.utils.workflow_guidance import read_workflow_guidance

        host = self._imagegen().host
        text = str(prompt or "").strip()
        if not text:
            return False, "请先填写想画什么。"
        lang = str(prompt_language or "en").strip().lower()
        if lang not in {"zh", "en"}:
            lang = "en"
        style = str(prompt_style or "sfw").strip().lower()
        if style not in {"sfw", "nsfw"}:
            style = "sfw"
        gender = str(prompt_gender or "").strip().lower()
        if gender not in {"", "female", "male"}:
            gender = ""
        age = str(prompt_age or "").strip().lower()
        if age not in {"", "child", "teen", "young", "middle", "elder"}:
            age = ""
        # 与生图流水线一致：按当前（或默认）主模型读工作流画风指导
        guidance: Dict[str, List[str]] = {"positive": [], "negative": []}
        try:
            cfg = get_model_config(host, str(model_id or "")) or {}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][提示词优化] 读取模型配置失败：%r", exc)
            cfg = {}
        if cfg:
            try:
                guidance = read_workflow_guidance(host.plugin_dir, str(cfg.get("model") or ""))
            except (OSError, ValueError, TypeError) as exc:
                _log.warning("[聊天室][提示词优化] 读取工作流指导失败：%r", exc)
        basic = getattr(getattr(host, "config", None), "basic", None)
        llm_task = str(getattr(basic, "llm_task_name", "") or "utils")
        try:
            # 2026-12-30：辅助 LLM 超时默认 45 → 60 秒（与衣橱 / 人格推荐统一上限）。
            timeout_seconds = float(getattr(basic, "llm_timeout_seconds", 60) or 60)
        except (TypeError, ValueError):
            timeout_seconds = 60.0
        fixed_cast = bool(characters)
        # 2026-12-30 图生图：参考图（data URI 列表）——带图时按图生图方向优化，并把图喂给 LLM
        ref_uris = [
            str(item).strip() for item in (reference_images or [])
            if isinstance(item, str) and str(item).strip().startswith("data:image/")
        ][:5]
        try:
            return await optimize_prompt(
                host.ctx,
                text,
                log_prefix=log_prefix,
                llm_task=llm_task,
                timeout_seconds=timeout_seconds,
                api_format="comfyui",
                prompt_syntax="auto",
                is_img2img=bool(ref_uris),
                reference_images=ref_uris or None,
                output_size="",
                template_name="prompt_optimizer",
                prompt_language=lang,
                prompt_style=style,
                workflow_guidance=guidance,
                identity_gender="" if fixed_cast else gender,
                identity_age="" if fixed_cast else age,
                scene_characters=characters if fixed_cast else None,
                fixed_cast=fixed_cast,
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("%s 提示词优化异常：%r", log_prefix, exc)
            return False, f"提示词优化失败：{exc}"

    async def img_optimize_prompt(
        self,
        prompt: str = "",
        prompt_language: str = "en",
        prompt_style: str = "sfw",
        prompt_gender: str = "",
        prompt_age: str = "",
        model_id: str = "",
        characters: str = "",
        reference_uploads: str = "",
    ) -> Dict[str, Any]:
        """控制台「提示词优化」独立按钮：把输入框里的提示词交给辅助 LLM 润色（不生图）。

        2026-12-30 图生图：``reference_uploads``（快速绘图参考图临时上传 id 列表）非空时，
        把参考图作为多模态图片一起喂给 LLM（按图生图方向优化）。
        """
        text = str(prompt or "").strip()
        if not text:
            return {"success": False, "error": "请先填写想画什么。"}
        from .imagegen.console_characters import parse_console_characters

        cast, cast_error = parse_console_characters(characters)
        if cast_error:
            return {"success": False, "error": cast_error}
        ref_uris: List[str] = []
        if str(reference_uploads or "").strip():
            ref_uris, ref_err = await self._resolve_img_ref_uploads(reference_uploads)
            if ref_err:
                return {"success": False, "error": ref_err}
        ok, result = await self._console_optimize_prompt(
            text,
            prompt_language=prompt_language,
            prompt_style=prompt_style,
            prompt_gender="" if cast else prompt_gender,
            prompt_age="" if cast else prompt_age,
            model_id=model_id,
            characters=None if ref_uris else (cast or None),
            reference_images=ref_uris or None,
        )
        if not ok:
            return {"success": False, "error": result or "提示词优化失败"}
        return {"success": True, "prompt": result, "original_prompt": text}

    async def img_random_prompt(
        self, gender: str = "", age: str = "", prompt_style: str = "sfw", prompt_language: str = "zh"
    ) -> Dict[str, Any]:
        """控制台「随机生成提示词」：两层——先按词表随机取人物五要素，再交给辅助 LLM 润色。

        2026-12-22：从「小按钮」搬到主按钮区，并补上第二层 LLM 润色；润色失败时明确
        返回词表原词并带 ``optimized: false`` + warning，不伪装成已润色。
        """
        try:
            from .imagegen.utils.prompt_optimizer import random_console_prompt

            raw = random_console_prompt(
                gender=gender, age=age, prompt_style=prompt_style, prompt_language=prompt_language
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][随机提示词] 生成失败：%r", exc)
            return {"success": False, "error": "随机生成失败"}
        if not raw:
            return {"success": False, "error": "随机生成失败"}
        ok, result = await self._console_optimize_prompt(
            raw,
            prompt_language=prompt_language,
            prompt_style=prompt_style,
            # 词表原词里已经带了「单人/性别/年龄/身材/发型/服装」，不再传 identity_* 锁定，
            # 否则优化结果会把性别年龄再前缀一遍（变成「男，少年，单人，男，少年…」）。
            log_prefix="[控制台][随机提示词]",
        )
        if ok and result:
            return {"success": True, "prompt": result, "raw_prompt": raw, "optimized": True}
        return {
            "success": True,
            "prompt": raw,
            "raw_prompt": raw,
            "optimized": False,
            "warning": str(result or "润色失败"),
        }

    async def img_upload_workflow(self, filename: str = "", content_b64: str = "") -> Dict[str, Any]:
        return self._imagegen().upload_workflow(filename, content_b64)

    async def img_ref_upload_push(
        self, upload_id: str = "", index: int = 0, total: int = 1, chunk: str = ""
    ) -> Dict[str, Any]:
        """控制台快速绘图「添加图片」参考图分片上传（2026-12-30 图生图）。

        仅内存暂存（不持久化、不进公账、不写历史记录，30 分钟过期）；拼完后返回
        ``{ok, done: true, upload_id, mime, size}``，供 img_optimize_prompt / img_trial_start 取图。
        """
        host = self._imagegen().host
        push = getattr(host, "quick_ref_push", None)
        if not callable(push):
            return {"ok": False, "error": "参考图上传功能不可用"}
        return push(upload_id, index=index, total=total, chunk=chunk)

    async def _resolve_img_ref_uploads(self, raw: Any) -> Tuple[List[str], str]:
        """快速绘图参考图临时上传 id（JSON 列表 / 逗号分隔）→ (data URI 列表, 错误文案)。"""
        host = self._imagegen().host
        resolve = getattr(host, "quick_ref_resolve", None)
        if not callable(resolve):
            return [], "参考图上传功能不可用"
        ids: Any
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return [], ""
            try:
                ids = json.loads(text)
            except Exception:  # noqa: BLE001
                ids = [part.strip() for part in text.split(",") if part.strip()]
        else:
            ids = raw
        if not isinstance(ids, list):
            return [], "参考图参数格式不对"
        try:
            result = resolve(ids)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][参考图] 解析临时参考图失败：%r", exc)
            return [], "参考图处理失败"
        if not isinstance(result, tuple) or len(result) != 2:
            return [], "参考图处理失败"
        return result

    async def img_trial_start(
        self, payload: str = "", request_id: str = "", characters: str = "",
        reference_uploads: str = "", from_chat: bool = False,
    ) -> Dict[str, Any]:
        return self._imagegen().trial_start(
            payload, request_id, characters, reference_uploads=reference_uploads,
            from_chat=from_chat,
        )

    async def img_trial_status(self, job_id: str = "") -> Dict[str, Any]:
        return self._imagegen().trial_status(job_id)

    async def img_trial_result(self, job_id: str = "", index: int = 0) -> Dict[str, Any]:
        return self._imagegen().trial_result(job_id, index)

    async def img_trial_cancel(self, job_id: str = "") -> Dict[str, Any]:
        return await self._imagegen().trial_cancel(job_id)

    async def img_trial_history(
        self, limit: int = 100, source_bot: str = "", source_chat: str = "", bot_id: str = ""
    ) -> Dict[str, Any]:
        # 2026-12-26：trial_history 是同步 SQLite（60MB+ 库、多条全表查询），
        #   直接在事件循环上跑会把整个插件卡住（同文件其它 TrialManager 调用都走 to_thread）。
        result = await asyncio.to_thread(
            self._imagegen().trial_history, limit, source_bot, source_chat, bot_id
        )
        return await self._apply_trial_bot_labels(result)

    async def _apply_trial_bot_labels(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """生图历史来源 Bot 的显示标签 = 此刻的「角色名-实例名」（键始终是 bot_id）。

        2026-12-28：``sources.bots`` / ``by_bot`` 的键是宿主 registry 的 ``bot_id``；
        改名后下拉框/列表要自动跟着变，不能靠 trial_history 里写入时的名字快照。
        2026-12-30：原实现查账本 ``member`` 表取 ``bot_name``，但该表根本没有这一列
        （实例名只在宿主 registry 的 ``name`` 里）⇒ SQL 报错被吞、``bot_labels`` 缺失，
        前端兜底把 32 位 bot_id 直接显示出来。现改为与「Bot 的生图模型使用情况」同一份
        实时名单（``_settings_bot_roster``：角色名 = Bot 自己的 nickname，实例名 = registry
        的 name），Bot 改名后下次刷新即跟随；快照只作 Bot 已不在名单时的兜底。
        """
        try:
            sources = result.get("sources") if isinstance(result, dict) else None
            if not isinstance(sources, dict):
                return result
            labels: Dict[str, str] = {}
            # ① 写入时快照兜底（仅取「非原始 bot_id」的友好名字）
            for key, val in (sources.get("bot_names") or {}).items():
                k = str(key or "").strip()
                v = str(val or "").strip()
                if k and v and v != k and not _looks_like_bot_id(v):
                    labels[k] = v
            # ② 实时名单：与「Bot 的生图模型使用情况」同一口径（角色名-实例名）
            try:
                roster = await self._settings_bot_roster()
            except Exception:  # noqa: BLE001
                roster = []
            for bot in roster or []:
                bid = str(bot.get("bot_id") or "").strip()
                if not bid:
                    continue
                peer = str(bot.get("peer_name") or "").strip()
                inst = str(bot.get("bot_name") or "").strip()
                parts = [x for x in (peer, inst) if x]
                if len(parts) == 2 and parts[0] == parts[1]:
                    parts = parts[:1]
                label = "-".join(parts)
                if label:
                    labels[bid] = label
            labels["__console__"] = "控制台"
            sources["bot_labels"] = labels
        except Exception:  # noqa: BLE001
            pass
        return result

    async def img_trial_history_item(self, job_id: str = "") -> Dict[str, Any]:
        return self._imagegen().trial_history_item(job_id)

    async def img_trial_history_find(self, digest: str = "") -> Dict[str, Any]:
        # 2027-01-01：聊天图片放大窗「重制图片」按图片 SHA-256 反查生图记录。
        # trial_history 60MB+ 同步 SQLite，放线程里跑，别卡事件循环。
        return await asyncio.to_thread(self._imagegen().trial_find_history_by_sha, digest)

    async def img_trial_history_result(self, job_id: str = "", index: int = 0) -> Dict[str, Any]:
        return self._imagegen().trial_history_result(job_id, index)

    async def img_trial_save_image(self, job_id: str = "", choose: bool = False) -> Dict[str, Any]:
        return self._imagegen().trial_save_image(job_id, choose)

    async def img_trial_save_status(self, dialog_id: str = "") -> Dict[str, Any]:
        return self._imagegen().trial_save_status(dialog_id)

    async def img_trial_delete_image(self, job_id: str = "") -> Dict[str, Any]:
        return self._imagegen().trial_delete_image(job_id)

    async def generate_image(self, prompt: str = "", **kwargs: Any) -> Dict[str, Any]:
        """对外公开 API：生图（内置生图，不发送到聊天流）。"""
        return await self._imagegen().generate_image(prompt, **kwargs)

    async def list_image_models(self) -> Dict[str, Any]:
        return self._imagegen().list_image_models()

    def _new_custom_member_id(self, prefix: str = "custom") -> str:
        """生成一个**永不复用**的自建角色/群员 id。

        ⚠️ 为什么不用递增计数器（2026-11-30 实测）：计数器每次从 0 开始，
        删掉「鸣人」(custom_001) 再建同名的，还是 custom_001 ⇒ 账号还是
        `user.custom_001` ⇒ 私聊流 id 由账号算出 ⇒ **复用旧聊天流**，
        麦麦直接接上旧记忆（用户实测）。⇒ 用时间戳+随机串，删了重建必是新流。
        计数器仍保留给 sort_order 用（显示顺序），不拿它当身份。
        """
        import uuid as _uuid
        stamp = int(time.time() * 1000)
        return f"{prefix}_{stamp}_{_uuid.uuid4().hex[:6]}"

    def _member_pool(self) -> List[Dict[str, Any]]:
        """全部可选群员 = 固定候选池 + 用户自建的（本实例自己的副本）。"""
        return list(self._members.values())

    def _member_map(self) -> Dict[str, Dict[str, Any]]:
        return self._members

    def _peer_list(self) -> List[Dict[str, Any]]:
        """「私聊对象」名单（上游）：可用的 Bot 群员。"""
        pool = self._member_map()
        peers = []
        for member_id in self._peer_order:
            member = pool.get(member_id)
            if member and member.get("kind") == "bot":
                peers.append(member)
        return peers

    def _stream_session_id(
        self,
        room_id: str = "",
        peer_member_id: str = "",
        my_member_id: str = "",
    ) -> str:
        """把「房间」或「私聊（对方 × 我方角色）」翻译成宿主 session_id。

        时光机锚点（shell_story_now）用：时间线 2026-11-30 起按聊天流隔离，
        页面要知道「当前开的这个窗口」对应哪本账。口径与投递侧完全一致：
        - 群聊（虚拟群）：``session_id_for_group(virtual_group_id(room_id))``
        - 私聊：按**我方角色**账号算 ``session_id_for_private(account, platform)``
          （与 shell_private_real 的专属流同口径——私聊流认发言人，不认对方）
        返回空串 = 认不出流（调用方按「未启用」处理，显示现实时间）。
        """
        room = str(room_id or "").strip()
        if room:
            return session_id_for_group(virtual_group_id(room))
        if str(peer_member_id or "").strip():
            me = self._member_map().get(str(my_member_id or "").strip())
            account = str((me or {}).get("account") or "")
            if account:
                return session_id_for_private(
                    account, str((me or {}).get("platform") or DEFAULT_PLATFORM)
                )
        return ""

    # ---- 按 Bot 的剧情时间档案（2026-12-04）----------------------------------
    # WebUI 的「加人校验」「剧情时间线对齐」用。宿主 Hook 只给 session 不给
    # bot 身份，Bot 说话仍读会话时间线；这份档案是 WebUI 可见/可比的状态，
    # 时光机操作后由本层顺手写进去。精确到秒比较。
    def _bot_id_of_member(self, member_id: str) -> str:
        member = self._member_map().get(str(member_id or "")) or {}
        return str(member.get("bot_id") or "")

    def _timeline_clock_fallback(self, bot_id: str) -> Dict[str, Any]:
        """没有共享时钟行时，从该 Bot 自己的 tl_self.json 建未锁视图。"""
        plugin = self._plugin
        bid = str(bot_id or "")
        my_bid = str(getattr(plugin, "_chatroom_bot_id", "") or "")
        state = None
        try:
            if bid and bid == my_bid and hasattr(plugin, "_load_timeline"):
                state = plugin._load_timeline("")
            elif bid and hasattr(plugin, "_load_peer_timeline"):
                state = plugin._load_peer_timeline(bid)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][时间锁] 读取 Bot 时间线失败（Bot=%s）：%r", bid[:12], exc)
        now = time.time()
        offset = float(getattr(state, "offset_sec", 0.0) or 0.0) if state is not None else 0.0
        return {
            "bot_id": bid,
            "locked": False,
            "offset_sec": offset,
            "story_cursor_ts": now + offset,
            "revision": 0,
        }

    async def _timeline_clock_state(self, bot_id: str) -> Dict[str, Any]:
        ledger = self._ledger()
        bid = str(bot_id or "")
        if ledger is not None and bid:
            try:
                row = await ledger.run(ledger.get_timeline_clock, bid)
                if row is not None:
                    return dict(row)
                # ★ 2026-12-13 克隆即时间一致：共享表里还没有这只 Bot 的时钟行
                #   （克隆出的新 bot_id 首次出现）⇒ 找一只已有 Bot 的时钟，
                #   用**同一个 now** 把 offset 播种过来。这样新 Bot 首次读到的
                #   剧情时刻就与源 Bot 严格相等，不必再手动用弹窗同步。
                seeded = await self._seed_clock_for_new_bot(ledger, bid)
                if seeded is not None:
                    return seeded
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][时间锁] 读取共享时钟失败（Bot=%s）：%r", bid[:12], exc)
        return self._timeline_clock_fallback(bid)

    async def _timeline_clock_state_required(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """写路径专用：只读真实共享时钟，失败返回 None，**绝不派生 fallback**。

        F-03：对齐/重置这类会改剧情时间的入口，若源时钟没读到，
        ``_timeline_clock_fallback`` 的 ``offset=0`` 会让「现在」冒充源时间，
        随后把精心拨过的日期清零。只读入口继续用宽松版，这里单独收口。
        """
        ledger = self._ledger()
        bid = str(bot_id or "")
        if ledger is None or not bid:
            return None
        try:
            row = await ledger.run(ledger.get_timeline_clock, bid)
            if row is not None:
                return dict(row)
            seeded = await self._seed_clock_for_new_bot(ledger, bid)
            return dict(seeded) if seeded is not None else None
        except Exception as exc:  # noqa: BLE001
            _log.warning(
                "[聊天室][对齐中止] 读共享时钟失败（Bot=%s）：%r", bid[:12], exc
            )
            return None

    async def _seed_clock_for_new_bot(
        self, ledger, bot_id: str
    ) -> Optional[Dict[str, Any]]:
        """给「共享表里还没行」的新 Bot 播种时钟，取自已登记的某只 Bot。

        读取优先用**已登记 Bot 列表**里第一个有共享时钟的，这样克隆出的新 Bot
        自动继承源 Bot（或任一现存 Bot）的 offset。locked 状态照抄，story_ts 用
        该源时钟的当前剧情时刻，now 现场取一次 ⇒ 两边 offset_sec 严格相等。
        本函数每只 bot_id 只尝试播种一次（进程内标记），失败也不反复重试。
        """
        bid = str(bot_id or "")
        if not bid or ledger is None:
            return None
        seeded_set: set = getattr(self, "_clock_seeded_bots", None) or set()
        if not hasattr(self, "_clock_seeded_bots"):
            self._clock_seeded_bots = seeded_set
        if bid in seeded_set:
            return None
        seeded_set.add(bid)
        try:
            # 候选：账本里所有 kind=bot 的 bot_id（本 Bot 之外），找第一个有共享时钟的。
            pool_ids = [
                str(m.get("bot_id") or "")
                for m in (self._member_map() or {}).values()
                if str(m.get("kind") or "") == "bot" and str(m.get("bot_id") or "")
            ]
            clocks = await ledger.run(ledger.list_timeline_clocks, pool_ids) or {}
            src = None
            for other in pool_ids:
                if other != bid and other in clocks:
                    src = clocks[other]
                    break
            if src is None:
                return None
            now = time.time()
            src_locked = bool(src.get("locked"))
            src_story = self._clock_story_now(dict(src), now)
            await ledger.run(
                ledger.set_timeline_clock_group, [bid], src_locked, src_story, now
            )
            row = await ledger.run(ledger.get_timeline_clock, bid)
            _log.info(
                "[聊天室][克隆自愈] 新 Bot %s 已从 %s 播种剧情时间（story=%.3f locked=%s）",
                bid[:12], (src.get("bot_id") or "?")[:12], src_story, src_locked,
            )
            return dict(row) if row else None
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][克隆自愈] 新 Bot %s 播种剧情时间失败：%r", bid[:12], exc)
            return None

    async def _clock_scope_bot_ids(self, room_id: str) -> List[str]:
        source = self._room_by_id(str(room_id or ""))
        if source is None:
            return []
        rooms = [source] + self._rooms_connected_to(str(room_id))
        ids: List[str] = []
        seen: Set[str] = set()
        pool = self._member_map()
        for room in rooms:
            for mid in await self._room_bot_member_ids_live(room):
                member = pool.get(str(mid)) or {}
                bid = str(member.get("bot_id") or "")
                if bid and bid not in seen:
                    seen.add(bid)
                    ids.append(bid)
        return ids

    async def _private_clock_scope_bot_ids(
        self, peer_bot_id: str, speaker_member_id: str
    ) -> List[str]:
        """私聊一次回复要一起推进的共享钟范围。

        对方 Bot 必进；我方发言人若是傀儡 Bot，则把她所在房间（含共有 Bot
        连通房间）里的所有 Bot 一起纳入。用「房间连通组」而不是只跟对方
        对齐：傀儡进群后她的剧情时间已经是整个连通组的公共状态。
        """
        ids: List[str] = []

        def add(bid: Any) -> None:
            value = str(bid or "")
            if value and value not in ids:
                ids.append(value)

        add(peer_bot_id)
        speaker = (self._member_map() or {}).get(str(speaker_member_id or "")) or {}
        if not is_puppet_member(speaker):
            return ids
        add(speaker.get("bot_id"))
        speaker_mid = str(speaker.get("member_id") or speaker_member_id or "")
        for room in (self._rooms or []):
            if speaker_mid not in {str(x) for x in (room.get("member_ids") or [])}:
                continue
            for bid in await self._clock_scope_bot_ids(str(room.get("room_id") or "")):
                add(bid)
        return ids

    def _puppet_guard_bot_ids(self, bot_ids: List[str]) -> List[str]:
        """给定 Bot 范围里，哪些是「已进群、需要群聊/私聊互斥」的傀儡 Bot。"""
        pool = self._member_map() or {}
        puppet_bots = set()
        for member in pool.values():
            if not is_puppet_member(member):
                continue
            if not self._bot_in_any_group(str(member.get("member_id") or "")):
                continue
            bid = str(member.get("bot_id") or "")
            if bid:
                puppet_bots.add(bid)
        return [str(bid) for bid in bot_ids if str(bid) in puppet_bots]

    @staticmethod
    def _clock_updated_at_epoch(value: Any) -> float:
        """账本时间戳兼容数字 epoch 与 `_now()` 写入的本地日期串。"""
        try:
            return float(value)
        except (TypeError, ValueError):
            text = str(value or "").strip()
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
                try:
                    return float(time.mktime(time.strptime(text, fmt)))
                except (TypeError, ValueError, OverflowError):
                    continue
        return 0.0

    @staticmethod
    def _clock_story_now(clock: Dict[str, Any], real_now: float) -> float:
        if bool(clock.get("locked")) and float(clock.get("story_cursor_ts") or 0.0) > 0:
            return float(clock["story_cursor_ts"])
        return float(real_now) + float(clock.get("offset_sec") or 0.0)

    @staticmethod
    def _clocks_aligned(states: List[Dict[str, Any]], real_now: Optional[float] = None) -> bool:
        """★ 全系统唯一的「多 Bot 剧情时间是否一致」判据（2026-12-16 统一口径）。

        房间状态 / 时间锁操作 / 群聊加人 / 私聊窗口**全部调这一处**，杜绝
        「一个变量多套口径」。判据：locked 状态全相同，且实时剧情时刻严格相等
        （round 到秒）——源头已改为「当前线程一次写共享表」，不再有跨进程
        慢半拍的偏差，因此不需要容差、也不能放宽（放宽会让加人校验漏拦）。
        """
        if not states:
            return False
        now = float(real_now if real_now is not None else time.time())
        locked_values = {bool(s.get("locked")) for s in states}
        if len(locked_values) != 1:
            return False
        stamps = {round(float(ChatroomService._clock_story_now(s, now))) for s in states}
        return len(stamps) == 1

    async def shell_timeline_clock_status(
        self, room_id: str = "", peer_member_id: str = ""
    ) -> Dict[str, Any]:
        """读取私聊单 Bot 或房间连通组的时间锁状态及当前剧情时刻。"""
        # 聊天室恒 real，时间锁直接走真实账本。
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，无法读取时间锁状态"}
        if room_id:
            ids = await self._clock_scope_bot_ids(str(room_id))
            if not ids:
                return {"ok": False, "error": "房间不存在或没有 Bot 成员"}
            room = self._room_by_id(str(room_id)) or {}
            names = [str(room.get("name") or room_id)]
            names.extend(str(r.get("name") or r.get("room_id") or "")
                         for r in self._rooms_connected_to(str(room_id)))
            mode = "room"
        elif peer_member_id:
            peer_id = str(peer_member_id)
            bid = self._bot_id_of_member(peer_id)
            if not bid:
                return {"ok": False, "error": "私聊对象不可用"}
            peer_room = next(
                (room for room in (self._rooms or [])
                 if peer_id in {str(x) for x in (room.get("member_ids") or [])}),
                None,
            )
            if peer_room is not None:
                peer_room_id = str(peer_room.get("room_id") or "")
                ids = await self._clock_scope_bot_ids(peer_room_id) or [bid]
                names = [str(peer_room.get("name") or peer_room_id)]
                names.extend(
                    str(r.get("name") or r.get("room_id") or "")
                    for r in self._rooms_connected_to(peer_room_id)
                )
                mode = "room"
            else:
                ids = [bid]
                mode = "private"
                names = []
        else:
            return {"ok": False, "error": "缺少房间或私聊 Bot"}
        now = time.time()
        states = [await self._timeline_clock_state(bid) for bid in ids]
        story = [self._clock_story_now(state, now) for state in states]
        locked_values = {bool(state.get("locked")) for state in states}
        aligned = self._clocks_aligned(states, now)
        return {
            "ok": True,
            "mode": mode,
            "locked": next(iter(locked_values)) if len(locked_values) == 1 else False,
            "story_ts": max(story) if story else now,
            "story_now": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(max(story) if story else now)),
            "consistent": aligned,
            "bot_count": len(ids),
            "room_names": names,
        }

    async def shell_timeline_clock_set(
        self, locked: bool, room_id: str = "", peer_member_id: str = ""
    ) -> Dict[str, Any]:
        """设置私聊单 Bot 或房间连通组的时间锁；成员范围在一个账本事务中更新。"""
        # 聊天室恒 real，时间锁直接走真实账本。
        #   旧版曾在此处误判数据来源并拒绝置锁，现已移除。
        #   不再有演示模式拦截。
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，无法修改时间锁"}
        if room_id:
            ids = await self._clock_scope_bot_ids(str(room_id))
            if not ids:
                return {"ok": False, "error": "房间不存在或没有 Bot 成员"}
        elif peer_member_id:
            peer_id = str(peer_member_id)
            if self._bot_in_any_group(peer_id):
                return {"ok": False, "error": "该 Bot 已加入房间，请使用「房间」行的集体锁定开关"}
            bid = self._bot_id_of_member(peer_id)
            if not bid:
                return {"ok": False, "error": "私聊对象不可用"}
            ids = [bid]
        else:
            return {"ok": False, "error": "缺少房间或私聊 Bot"}
        now = time.time()
        states = [await self._timeline_clock_state(bid) for bid in ids]
        stories = [self._clock_story_now(state, now) for state in states]
        # ★ 2026-12-15 用户定案：能加入同一房间的 Bot，剧情时间必然相同；
        #   房间时间锁只有「已锁」「未锁」，不存在「剧情时间不一致需先同步」这一态。
        #   删掉原先 aligned 拦截（它对同房 Bot 是冗余校验，且会误挡置锁）。
        #   置锁经 set_timeline_clock_group 一次事务把全组时间/lock 拉齐。
        current_locked = bool(states[0].get("locked"))
        story_now = max(stories)
        if current_locked == bool(locked):
            return {"ok": True, "locked": current_locked, "story_ts": story_now, "unchanged": True}
        try:
            result = await ledger.run(
                ledger.set_timeline_clock_group, ids, bool(locked), story_now, now
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning(
                "[聊天室][时间锁] 写入锁状态失败（bots=%s）：%r",
                ",".join(str(x)[:12] for x in ids), exc,
            )
            return {"ok": False, "error": f"时间锁状态写入失败：{exc}"}
        if not result.get("ok"):
            return result
        room_names = []
        if room_id:
            source = self._room_by_id(str(room_id)) or {}
            room_names = [str(source.get("name") or room_id)]
            room_names.extend(str(r.get("name") or r.get("room_id") or "")
                              for r in self._rooms_connected_to(str(room_id)))
        return {
            "ok": True, "locked": bool(locked),
            "story_ts": float(result.get("story_ts") or story_now),
            "bot_count": len(ids), "room_names": room_names,
        }

    def _write_bot_timeline_archive(
        self, bot_member_ids: List[str], session_id: str, story_ts: float = 0.0,
        *, allow_local_fallback: bool = True,
    ) -> None:
        """把剧情时间写进指定 Bot 成员的档案。

        2026-12-04：跨 Bot 时光机时时间在**对方进程**改，本进程读不到对方
        落盘 ⇒ 传 ``story_ts``（本次操作的目标真实时刻）直接写档案，避免
        用当前 Bot 的旧时间污染校验值。不传则仍读本地时间线（本地路径）。

        ⚠️ ``allow_local_fallback=False``（跨 Bot 路径必传）：``story_ts`` 为 0
        时**直接不写**，绝不回退读本进程 timeline —— 本进程的时间线是当前 Bot
        的（如 Bot1 的 +12h），回退会把它连同 offset_sec/narrative 一起串写进
        对方 Bot 的档案（2026-12-04 实测：私聊 Bot2 发 hi 后 Bot2 档案变成
        Bot1 的时间，时光机/编辑弹窗/气泡全跟着变）。
        """
        plugin = self._plugin
        if plugin is None or not hasattr(plugin, "_save_bot_timeline"):
            return
        try:
            # ★ 2026-12-04 修复：state 必须在分支外初始化 —— 传了 story_ts
            #   （跨 Bot 路径）时旧版 state 未定义 ⇒ UnboundLocalError，
            #   档案整份写不进去（加人校验因此拿不到新时间）。
            state = None
            ts = float(story_ts or 0.0)
            if not ts:
                if not allow_local_fallback:
                    # 跨 Bot 且本次命令不改时间（如 hi）⇒ 没有对方的时间可写，
                    # 宁可不写，也不能拿当前 Bot 的本地 state 顶替。
                    return
                state = plugin._load_timeline(session_id)
                ts = float(state.story_now(time.time())) if state is not None else time.time()
            story_ts = ts
            for mid in bot_member_ids:
                bid = self._bot_id_of_member(mid)
                if bid:
                    plugin._save_bot_timeline(bid, story_ts, state)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][时间档案] 写入失败：%r", exc)

    async def _member_timeline_mismatch(self, room: Dict[str, Any], member_id: str) -> bool:
        """待加 Bot 与房间首只 Bot 的实时剧情时刻/锁状态是否不同。"""
        first_bot_id = ""
        for mid in room.get("member_ids", []) or []:
            member = (self._member_map() or {}).get(str(mid)) or {}
            if member.get("kind") == "bot":
                first_bot_id = str(member.get("bot_id") or "")
                break
        new_bot_id = self._bot_id_of_member(member_id)
        if not first_bot_id or not new_bot_id:
            return False
        now = time.time()
        first = await self._timeline_clock_state(first_bot_id)
        new = await self._timeline_clock_state(new_bot_id)
        # ★ 2026-12-16：统一走 _clocks_aligned（时间+锁状态一个口径），
        #   杜绝与私聊窗口/房间/时间锁判断口径分裂。
        return not self._clocks_aligned([first, new], now)

    async def _sback_my_puppet(
        self, my_member_id: str, stamp: float, new_story: float,
        thread_id: str, speaker_account: str, speaker: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """私聊「回到此处」：用**相同参数**让我方傀儡 Bot 一起静默回退。

        2026-12-12「私聊双Bot同时改时间」：回到此处回退了对方 Bot 的时间，
        我方傀儡必须退到**同一时刻**，否则两只不一致 ⇒ 一致性禁用窗口锁死私聊。
        直接复用 sback 命令（参数 = 截断点 epoch + 回退后剧情 epoch），
        两只 Bot 用同一组参数 ⇒ 结果绝对一致，且不依赖跨进程读取对方新时间。
        只对「我方是傀儡 Bot、没进群」生效；否则返回 None。
        """
        pool = self._member_map() or {}
        mine = pool.get(str(my_member_id or "")) or {}
        if str(mine.get("kind") or "") != "bot" or not mine.get("puppet"):
            return None
        if not str(mine.get("bot_id") or ""):
            return None
        if self._bot_in_any_group(str(my_member_id or "")):
            return None
        ledger = self._ledger()
        if ledger is None:
            return None
        my_bid = str(mine.get("bot_id") or "")

        def _enqueue() -> int:
            seq = ledger.next_delivery_seq()
            ledger.enqueue_delivery(
                delivery_id=f"truncp_dual_{int(time.time() * 1000)}_sback{seq}",
                target_bot_id=my_bid,
                content=f"/mktl sback {float(stamp):.3f} {float(new_story):.3f}",
                room_id=thread_id,
                segment_id="",
                sender_member_id=str(my_member_id or ""),
                sender_platform=str(speaker.get("platform") or DEFAULT_PLATFORM),
                sender_account=speaker_account,
                sender_nickname=str(speaker.get("display_name") or ""),
                group_id="", group_name="",
                seq=seq, turn_id="", wave=0,
            )
            return 1

        try:
            queued = await ledger.run(_enqueue)
            _log.info(
                "[聊天室][私聊双Bot时间] 我方傀儡 %s 已投 sback 同步回退（stamp=%.3f story=%.3f）",
                str(my_member_id)[:20], float(stamp), float(new_story),
            )
            return {"ok": True, "queued": queued}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][私聊双Bot时间] 我方傀儡 sback 投递失败：%r", exc)
            return {"ok": False, "error": str(exc)}

    async def _align_my_puppet_to_peer(
        self, peer_member_id: str, my_member_id: str, target_story_ts: float,
        thread_id: str, speaker_account: str, speaker: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """私聊改时间后，把我方**傀儡 Bot** 也设到同一剧情时刻（双Bot同步）。

        2026-12-12 用户拍板：私聊「傀儡 Bot + 正常 Bot」且两者剧情时间相同、
        都没进群时，改剧情时间要**同时改两只**。否则只改了对方、我方不动 ⇒
        两者立刻不一致 ⇒ 刚加的「一致性禁用窗口」会把私聊锁死。

        ⚠️ **不读对方的新时间**（跨 Bot 时对方是异步改的，读共享时钟可能拿到
           旧值）——直接用时光机算好的绝对目标时刻 ``target_story_ts``，
           两只设到同一个值 ⇒ 必然一致、无时序依赖。
        ⚠️ **不带剧情正文** —— ``_cmd_timeline`` 只在有 prompt 时开口，
           纯 set 命令只改时间不说话 ⇒ 傀儡照旧闭嘴（发言权归用户）。

        满足全部条件才同步（否则返回 None）：
          - 我方是 Bot 且 puppet=True（不是纯我的角色）；
          - 我方 bot_id 有效、与对方不同；
          - 我方不在任何房间（进群的 Bot 私聊改时间已被后台锁封闭）。
        """
        pool = self._member_map() or {}
        mine = pool.get(str(my_member_id or "")) or {}
        peer = pool.get(str(peer_member_id or "")) or {}
        if str(mine.get("kind") or "") != "bot" or not mine.get("puppet"):
            return None
        my_bid = str(mine.get("bot_id") or "")
        peer_bid = str(peer.get("bot_id") or "")
        if not my_bid or not peer_bid or my_bid == peer_bid:
            return None
        if self._bot_in_any_group(str(my_member_id or "")):
            return None
        if not target_story_ts or float(target_story_ts) <= 0:
            return None
        ledger = self._ledger()
        if ledger is None:
            return None
        timestr = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(target_story_ts)))
        plugin = self._plugin
        my_bot_id = str(getattr(plugin, "_chatroom_bot_id", "") or "") if plugin else ""

        # 我方傀儡就是本进程宿主 ⇒ 本地直调纯 set（无 prompt ⇒ 不开口）
        if my_bid == my_bot_id and plugin is not None and hasattr(plugin, "apply_timeline_direct"):
            try:
                await plugin.apply_timeline_direct("set", timestr, "dual_puppet_sync", "g1_narrator")
                _log.info(
                    "[聊天室][私聊双Bot时间] 我方傀儡 %s 本地直调 set 到 %s（不开口）",
                    str(my_member_id)[:20], timestr,
                )
                return {"ok": True, "mode": "local", "story_ts": float(target_story_ts)}
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][私聊双Bot时间] 我方傀儡本地直调失败：%r", exc)
                return {"ok": False, "error": str(exc)}

        # 我方傀儡是别的进程 ⇒ 投纯 set 命令（无正文 ⇒ 不开口）
        def _enqueue() -> int:
            seq = ledger.next_delivery_seq()
            ledger.enqueue_delivery(
                delivery_id=f"dualp_{int(time.time() * 1000)}_set{seq}",
                target_bot_id=my_bid,
                content=f"/mktl set {timestr}",
                room_id=thread_id,
                segment_id="",
                sender_member_id=str(my_member_id or ""),
                sender_platform=str(speaker.get("platform") or DEFAULT_PLATFORM),
                sender_account=speaker_account,
                sender_nickname=str(speaker.get("display_name") or ""),
                group_id="", group_name="",
                seq=seq, turn_id="", wave=0,
            )
            return 1

        try:
            queued = await ledger.run(_enqueue)
            _log.info(
                "[聊天室][私聊双Bot时间] 我方傀儡 %s 已投纯 set 到 %s（不开口）",
                str(my_member_id)[:20], timestr,
            )
            return {"ok": True, "mode": "cross", "queued": queued, "story_ts": float(target_story_ts)}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][私聊双Bot时间] 我方傀儡 set 投递失败：%r", exc)
            return {"ok": False, "error": str(exc)}

    async def _apply_timeline_for_bot(
        self, bot_id: str, sub: str, rest: str,
        thread_id: str, speaker, speaker_account: str,
        segment_id: str = "", entry: str = "",
        account: str = "g1_narrator", hide_boundary: float = -1.0,
        stream_id_override: str = "", sender_nickname: str = "",
    ) -> Optional[Dict[str, Any]]:
        """★ 公共函数：把一次改剧情时间动作**施加到指定 Bot**。

        这是私聊三个入口（注入旁白 / 抹除剧情 / 重放剧情）改时间的**唯一出口**：
        传 ``bot_id`` 决定改哪只，函数内部按"是不是本进程宿主"选路：
          - bot_id == 本进程宿主 ⇒ 本地直调 ``plugin.apply_timeline_direct``，
            走宿主真正的 ``_cmd_timeline``，改它自己的 tl_self + 共享时钟；
          - bot_id != 本进程宿主 ⇒ 往账本投 ``/mktl <sub> <rest>`` 给该 bot_id，
            由对方进程的 ``handle_mk → _cmd_timeline`` 改它自己的时间线。

        参数 ``sub`` / ``rest`` 与时光机命令同口径：
          - set:  rest = "2026-12-12 18:36:55"（绝对时刻）
          - add:  rest = "3d"
          - back: rest = "2h"
          - sback: rest = "<截断点epoch> <回退后剧情epoch>"（静默回退）

        ⚠️ 不碰弹窗「同步剧情时间」那条链（bot_timeline_align），它是好的。
        ⚠️ 调用方负责守卫（两只 Bot / 不在群 / 时刻有效），本函数只管执行。
        """
        bid = str(bot_id or "")
        if not bid:
            return None
        ledger = self._ledger()
        if ledger is None:
            return None
        plugin = self._plugin
        if plugin is None:
            return None
        my_bot_id = str(getattr(plugin, "_chatroom_bot_id", "") or "")
        # 每只 bot 可指定自己的流（私聊里目标走 session_id、傀儡走 thread_id）
        stream_id = str(stream_id_override or thread_id or "")

        # 本进程宿主 ⇒ 本地直调真正的改时间实现
        if bid == my_bot_id and hasattr(plugin, "apply_timeline_direct"):
            try:
                if sub == "sback":
                    parts = str(rest or "").split()
                    stamp = float(parts[0]) if parts else 0.0
                    story = float(parts[1]) if len(parts) > 1 else None
                    # ★ 2026-12-13：共享时钟统一由 service 当前线程校准，
                    #   这里只做本地 tl_self 的隐藏区间/抹除，不回写共享表。
                    await plugin.apply_timeline_silent_back(
                        stamp, stream_id, target_story_ts=story,
                        skip_clock_write=True,
                    )
                else:
                    await plugin.apply_timeline_direct(
                        sub, rest, stream_id, account, hide_boundary, segment_id
                    )
                _log.info(
                    "[聊天室][改时间·公共] %s：宿主 %s 本地执行 %s %s",
                    entry or "-", bid[:12], sub, str(rest)[:40],
                )
                return {"ok": True, "mode": "local", "bot_id": bid, "sub": sub}
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][改时间·公共] %s 宿主本地执行失败：%r", entry or "-", exc)
                return {"ok": False, "error": str(exc)}

        # 别的进程 ⇒ 投内部命令给对方，由对方插件改自己的时间线
        def _enqueue() -> int:
            seq = ledger.next_delivery_seq()
            head = f"/mktl@{segment_id}" if segment_id else "/mktl"
            ledger.enqueue_delivery(
                delivery_id=f"tlbot_{int(time.time() * 1000)}_{seq}",
                target_bot_id=bid,
                content=f"{head} {sub} {rest}".strip(),
                room_id=stream_id,
                segment_id=segment_id,
                sender_member_id=str(getattr(speaker, "get", lambda *_: "")("member_id") or ""),
                sender_platform=str((speaker.get("platform") if hasattr(speaker, "get") else "") or DEFAULT_PLATFORM),
                sender_account=str(speaker_account or "g1_narrator_system"),
                # ★ 2026-12-13：跨进程命令的发言身份必须与「我方角色」一致，
                #   否则宿主按昵称把私聊会话改名成「时光机的私聊」（同类污染
                #   之前在剧情旁白上修过），且 sender_account 决定私聊流走向。
                sender_nickname=str(sender_nickname or "时光机"),
                group_id="", group_name="",
                seq=seq, turn_id="", wave=0,
            )
            return 1

        try:
            queued = await ledger.run(_enqueue)
            _log.info(
                "[聊天室][改时间·公共] %s：已投 %s 给 Bot %s 执行 %s %s",
                entry or "-", f"/mktl {sub}", bid[:12], sub, str(rest)[:40],
            )
            return {"ok": True, "mode": "cross", "bot_id": bid,
                    "sub": sub, "queued": queued}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][改时间·公共] %s 跨 Bot 投递失败：%r", entry or "-", exc)
            return {"ok": False, "error": str(exc)}

    async def _apply_timeline_to_bot_set(
        self,
        bot_ids,
        sub: str,
        rest,
        thread_id: str,
        speaker,
        speaker_account: str,
        segment_id: str = "",
        entry: str = "",
        account: str = "g1_narrator",
        hide_boundary: float = -1.0,
        validate=None,
        calibrate_story_ts: float = 0.0,
        clock_only: bool = False,
        clock_states: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """★ 统一集合执行器：一段剧情时间里**所有要改的 Bot** 都从这里走。

        用户 2026-12-12 拍板的架构："把待修改剧情时间的 Bot 整理成集合（放 bot_id），
        for 循环集合，每次带 bot_id 跑一次改时间代码。"本函数就是这个 for 循环：

          1. **去重保序**：同一个 bot_id 只执行一次（群聊当前房 ∪ 连坐房的场景）。
          2. **统一预检（事务前半段）**：先用 ``validate`` 回调检查集合里每一只；
             任何一只不合法 ⇒ **一只都不执行**，直接返回 ok=False。这样不存在
             "只成功了一部分"。
          3. **循环执行**：对每只 bot_id 调 ``_apply_timeline_for_bot``（唯一的改时间
             公共函数：本进程直调真 _cmd_timeline / 别的进程投 /mktl）。

        ⚠️ 事务边界（如实说明）：预检阶段可保证"要么全发起、要么都不发起"；
           但跨进程投递**没有回执**，投出去后对方是否执行成功本进程无法保证。
           这是跨进程通信的固有边界，不是本函数漏做。

        参数：
          - bot_ids: bot_id 集合（可含重复；内部去重保序）。
          - sub/rest: 改时间命令；rest 可以是 str（所有 Bot 用同一命令），
            也可以是 ``{bot_id: rest}``（每只 Bot 命令不同——如私聊里目标带剧情
            正文、我方傀儡只同步纯时间）。
          - validate: 可选 ``async (bot_id) -> None|str``；返回 None=通过，
            字符串=拒绝原因。不传则只做"非空 + 是合法 Bot"的通用预检。
        """
        # ① 去重保序
        uniq: List[str] = []
        seen: set = set()
        for raw in (bot_ids or []):
            bid = str(raw or "")
            if bid and bid not in seen:
                seen.add(bid)
                uniq.append(bid)
        if not uniq:
            return {"ok": True, "skipped": True, "reason": "集合为空",
                    "bot_ids": [], "reports": []}

        # ② 统一预检（事务：任一不合法，一个都不执行）
        ledger = self._ledger()
        pool = self._member_map() or {}
        valid_bids = {
            str(m.get("bot_id") or "")
            for m in pool.values()
            if str(m.get("kind") or "") == "bot" and str(m.get("bot_id") or "")
        }
        for bid in uniq:
            # 通用预检：必须是账本里登记过的合法 Bot（傀儡 Bot 的 kind 也是 bot ⇒ 通过）
            if bid not in valid_bids:
                return {"ok": False, "error": f"集合里有无效 Bot：{bid[:12]}",
                        "bot_ids": uniq, "aborted": True, "reports": []}
            # 场景预检回调
            if validate is not None:
                err = await validate(bid)
                if err:
                    return {"ok": False, "error": str(err), "bot_ids": uniq,
                            "aborted": True, "reports": []}
        _ = ledger  # 预检已用账本；保留句柄以便后续扩展

        # ③ 循环执行：每只 bot_id 带自己的命令跑一次公共函数
        #    rest 为 dict 时，值可以是：
        #      · 字符串           → 单条命令
        #      · spec dict        → {"rest","sub","account","hide_boundary","stream_id"}
        #      · list[spec|str]   → 该 Bot 要依次执行的多条命令（注入旁白可能 set+hi）
        #    ——私聊里目标 Bot 带剧情正文+session_id、傀儡只同步纯时间+thread_id。
        def _as_specs(value) -> List[Dict[str, Any]]:
            if isinstance(value, (list, tuple)):
                items = list(value)
            else:
                items = [value]
            out: List[Dict[str, Any]] = []
            for it in items:
                if isinstance(it, dict):
                    out.append({
                        "rest": it.get("rest", ""),
                        "sub": str(it.get("sub") or sub),
                        "account": str(it.get("account") or account),
                        "hide_boundary": float(it.get("hide_boundary", hide_boundary)),
                        "stream_id": str(it.get("stream_id") or ""),
                    })
                else:
                    out.append({
                        "rest": "" if it is None else str(it),
                        "sub": sub, "account": account,
                        "hide_boundary": hide_boundary, "stream_id": "",
                    })
            return out

        reports: List[Dict[str, Any]] = []
        # ★ 2026-12-16 clock_only：剧情时间真相源是**一张共享时钟表**，Bot 说话时
        #   _effective_timeline_state 读的就是它。纯时间对齐（弹窗）根本不需要逐个
        #   set——那只会在跨进程时慢半拍、用对方 now 把 offset 写歪。这里直接跳过
        #   set，只靠下面那步「一次写共享表」即可，两只严格相等、零时序问题。
        if not clock_only:
            for bid in uniq:
                raw = rest.get(bid, "") if isinstance(rest, dict) else rest
                bot_reports: List[Dict[str, Any]] = []
                for spec in _as_specs(raw):
                    rep = await self._apply_timeline_for_bot(
                        bid, spec["sub"], spec["rest"], thread_id, speaker, speaker_account,
                        segment_id, entry, account=spec["account"],
                        hide_boundary=spec["hide_boundary"],
                        stream_id_override=spec["stream_id"],
                    )
                    if not isinstance(rep, dict):
                        rep = {"result": rep}
                    bot_reports.append({"bot_id": bid, "rest": spec["rest"][:120], **rep})
                reports.extend(bot_reports)
        ok = all(bool(r.get("ok")) for r in reports) if reports else True

        # ★ 2026-12-16 完美同步：各 Bot 各自 set 时用各自的 now 反推 offset，
        #   只要某只卡了几秒/投递慢了几秒，offset 就不同 ⇒ 实时剧情时间出现亚秒~数秒
        #   偏差，一致性校验会误锁窗口。这里在**所有执行完成后**，用同一个 now 把
        #   参与集合的 Bot 共享时钟一次性校准到完全相同的 story_ts（offset 相同），
        #   locked 状态保持现状（不擅自上锁/解锁）。这样无论各自 set 偏差多少，
        #   最终两只读出的剧情时间严格相等，窗口判定 100% 通过。
        calib_report: Optional[Dict[str, Any]] = None
        calib_ts = float(calibrate_story_ts or 0.0)
        # ★ 单只 Bot（纯角色场景）也要校准：clock_only 跳过了 set，若长度1不写
        #   共享表，那只 Bot 的时间就完全没改。故条件是 >=1，不是 >=2。
        if ok and calib_ts > 0 and len(uniq) >= 1:
            try:
                now_calib = time.time()
                # ★ F-03：写路径传进来的时钟是严格读到的那一份；不在这里重新
                #   _timeline_clock_state（那会走 fallback，把未锁时钟误写成 now）。
                if clock_states is not None:
                    states = [clock_states.get(bid) for bid in uniq]
                    if any(s is None for s in states):
                        raise RuntimeError("参与对齐的 Bot 缺少严格时钟快照")
                else:
                    states = [await self._timeline_clock_state(bid) for bid in uniq]
                locked_vals = {bool(s.get("locked")) for s in states}
                use_locked = next(iter(locked_vals)) if len(locked_vals) == 1 else False
                if ledger is None:
                    ledger = self._ledger()
                if ledger is not None:
                    calib_report = await ledger.run(
                        ledger.set_timeline_clock_group, uniq, use_locked,
                        calib_ts, now_calib,
                    )
                    _log.info(
                        "[聊天室][改时间·集合] %s：共享时钟已校准 %d 只到同一时刻 %.3f（locked=%s）",
                        entry or "-", len(uniq), calib_ts, use_locked,
                    )
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][改时间·集合] %s 共享时钟校准失败：%r", entry or "-", exc)
                calib_report = {"ok": False, "error": str(exc)}
        # ★ F-03：共享时钟没写成功就不能报「对齐成功」——否则界面说同步好了，
        #   实际 Bot 说话读的还是旧时钟。
        if calib_report is not None and not bool(calib_report.get("ok", True)):
            ok = False

        _log.info(
            "[聊天室][改时间·集合] %s：集合 %d 只（去重后）执行完，成功=%s",
            entry or "-", len(uniq), ok,
        )
        return {"ok": ok, "bot_ids": uniq, "reports": reports,
                "calibration": calib_report}

    # ★ 2026-12-13 全系统唯一的「当前线程一次写共享时钟」出口。
    #   私聊/群聊 × 注入旁白/回到此处，四条路径全部调这里 —— 一个 Bot 集合、
    #   一个 now、一个 story_ts ⇒ 所有 Bot 的 offset_sec 严格相等。
    #   各 Bot 进程的改时间动作只动自己的 tl_self，不再各写共享表（见 plugin 侧
    #   `_cmd_timeline` / `apply_timeline_silent_back` 的 skip_clock_write）。
    async def _calibrate_shared_clock(
        self, ledger, bot_ids, story_ts: float, entry: str = ""
    ) -> Dict[str, Any]:
        ids = [b for b in dict.fromkeys(str(x or "") for x in (bot_ids or [])) if b]
        ts = float(story_ts or 0.0)
        if ledger is None or not ids or ts <= 0:
            return {"ok": False, "skipped": True, "bot_ids": ids, "story_ts": ts}
        try:
            now = time.time()
            states = [await self._timeline_clock_state(b) for b in ids]
            lv = {bool(s.get("locked")) for s in states}
            use_locked = next(iter(lv)) if len(lv) == 1 else False
            report = await ledger.run(
                ledger.set_timeline_clock_group, ids, use_locked, ts, now
            )
            _log.info(
                "[聊天室][共享时钟] %s：当前线程一次校准 %d 只到 %.3f（locked=%s）",
                entry or "-", len(ids), ts, use_locked,
            )
            return {"ok": True, "bot_ids": ids, "story_ts": ts,
                    "locked": use_locked, "report": report}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][共享时钟] %s 校准失败：%r", entry or "-", exc)
            return {"ok": False, "error": str(exc), "bot_ids": ids}

    async def _private_pair_bot_ids(
        self, peer_member_id: str, my_member_id: str,
    ) -> Optional[List[str]]:
        """私聊「两只 Bot」的守卫：都是 Bot、都没进群 ⇒ 返回两只 bot_id；否则 None。"""
        pool = self._member_map() or {}
        peer = pool.get(str(peer_member_id or "")) or {}
        mine = pool.get(str(my_member_id or "")) or {}
        if str(peer.get("kind") or "") != "bot":
            return None
        if str(mine.get("kind") or "") != "bot" or not mine.get("puppet"):
            return None
        peer_bid = str(peer.get("bot_id") or "")
        my_bid = str(mine.get("bot_id") or "")
        if not peer_bid or not my_bid or peer_bid == my_bid:
            return None
        if self._bot_in_any_group(str(peer_member_id or "")):
            return None
        if self._bot_in_any_group(str(my_member_id or "")):
            return None
        return [peer_bid, my_bid]

    async def shell_private_timeline_consistent(
        self, peer_member_id: str, my_member_id: str, strict: bool = False
    ) -> Dict[str, Any]:
        """私聊「俩 Bot 剧情时间是否一致」——前端据此禁用当前聊天流右侧窗口。

        2026-12-12 用户拍板：私聊里「对方 Bot」×「我方角色」；
          ① 我方是**纯角色**（无 bot_id）⇒ 不构成「俩 Bot」⇒ 放行（consistent=True）；
          ② 我方是**傀儡 Bot**（有 bot_id）⇒ 比对两只 Bot 的实时剧情时刻，
             秒级口径**照抄 _member_timeline_mismatch**（round(ts) + 锁状态），
             不一致 ⇒ consistent=False ⇒ 前端禁用当前私聊流右侧窗口。

        ⚠️ 用 ``_timeline_clock_state`` + ``_clock_story_now`` 实时算，
           **不读 bot_timelines.json 档案快照**（档案滞后、实测差过 7 小时）。
        ⚠️ 页面查询默认 ``strict=False``：读不到仍按「无依据不禁」返回可比较=False，
          不让页面在重载瞬间闪断。
        ★ 2026-12-16 用户拍板：后端**发消息必须 ``strict=True``** —— 两只 Bot
          时间不一致还私聊是严重违规；读不到时钟也不能当成一致放行。
        """
        ok_pass = {"ok": True, "consistent": True, "compare": False}
        ledger = self._ledger()
        if ledger is None:
            if strict:
                return {"ok": False, "consistent": False, "compare": False,
                        "error": "共享账本未就绪，无法确认两只 Bot 的剧情时间"}
            return ok_pass
        pool = self._member_map() or {}
        peer = pool.get(str(peer_member_id or "")) or {}
        mine = pool.get(str(my_member_id or "")) or {}
        # 只有「对方是 Bot」且「我方是傀儡 Bot」才比对；否则不构成俩 Bot。
        if str(peer.get("kind") or "") != "bot" or not mine.get("puppet"):
            return ok_pass
        x_bid = str(peer.get("bot_id") or "")
        y_bid = str(mine.get("bot_id") or "")
        if not x_bid or not y_bid:
            if strict:
                return {"ok": False, "consistent": False, "compare": False,
                        "error": "这两只 Bot 缺少可识别的身份，无法确认剧情时间"}
            return ok_pass
        now = time.time()
        try:
            x_state = await self._timeline_clock_state(x_bid)
            y_state = await self._timeline_clock_state(y_bid)
        except Exception as exc:  # noqa: BLE001
            if strict:
                return {"ok": False, "consistent": False, "compare": False,
                        "error": f"读取剧情时间失败，无法确认两只 Bot 是否一致：{exc}"}
            _log.debug("[聊天室][私聊时间一致性] 读时钟失败，放行：%r", exc)
            return ok_pass
        x_ts = self._clock_story_now(x_state, now)
        y_ts = self._clock_story_now(y_state, now)
        # ★ 2026-12-16：统一走 _clocks_aligned——与房间/时间锁/加人同口径。
        #   源头已改为「当前线程一次写共享表」，两只严格相等，无需容差。
        consistent = self._clocks_aligned([x_state, y_state], now)
        return {
            "ok": True,
            "consistent": bool(consistent),
            "compare": True,
            "peer_story_ts": x_ts,
            "my_story_ts": y_ts,
            "peer_story_now": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(x_ts)),
            "my_story_now": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(y_ts)),
        }

    # ---- 群聊时间线的「业务绑定」与连坐（2026-12-04）------------------------
    # 用户拍板三条规则：
    #   ① 同一房间的 Bot 剧情时间必须相同（加人时校验）；
    #   ② Bot 进了任一房间 ⇒ 私聊时光机隐藏（防它自己拨出独特时间）；
    #   ③ 房间之间靠「共有 Bot」连通：在 A 房拨表针，B 房（哪怕只有部分
    #      共有 Bot）也跟着拨，但 B 房**不投旁白、不触发开口**，只默默感知。
    def _room_bot_member_ids(self, room: Dict[str, Any]) -> List[str]:
        """房间里 Bot 成员的 member_id（只有 Bot 受时间线绑定约束）。"""
        pool = self._member_map()
        out: List[str] = []
        for mid in room.get("member_ids", []) or []:
            member = pool.get(str(mid)) or {}
            if str(member.get("kind") or "") == "bot":
                out.append(str(mid))
        return out

    def _bot_in_any_group(self, member_id: str) -> bool:
        """这个 Bot 成员是否出现在任一房间（群聊）——私聊时光机的隐藏判据。"""
        mid = str(member_id or "").strip()
        if not mid:
            return False
        for room in self._rooms or []:
            if mid in {str(x) for x in (room.get("member_ids") or [])}:
                return True
        return False

    def _reject_private_timeline_change(
        self, member_id: str, entry_label: str
    ) -> Optional[Dict[str, Any]]:
        """私聊侧改剧情时间入口的统一校验（2026-12-04 用户拍板「后台上锁」）。

        Bot 已加入任一房间 ⇒ **不继续执行并报错**（参考 Java 抛异常的语义：
        本次操作直接中止，错误带回给调用方/前端，绝不带着锁往下跑）。
        进群后私聊侧所有**改剧情时间**的入口全部封闭（注入旁白的时间组件 /
        回到此处 / 编辑·剧情时间线对齐），改剧情时间只能走房间的注入旁白
        ——注意不止「那个群」：房间之间靠「共有 Bot」手拉手连通，连通房间的
        注入旁白同样能改（外加静默连坐）。退群 / 删房后自动恢复放行。

        ⚠️ 只封「改时间」，不封注入旁白本身（2026-12-21 用户纠正）：
        不带时间参数的旁白走 ``/mk hi``、根本不拨时间线，调用方**不要**拿
        这道校验去拦它（见 ``_real_submit_narrator_private`` 的调用点）。

        返回 None = 放行；返回 {"ok": False, ...} = 拒绝，调用方直接 return。
        """
        if self._bot_in_any_group(str(member_id or "")):
            return {
                "ok": False,
                "error": (
                    f"该Bot已加入群聊，私聊「{entry_label}」已封闭："
                    "剧情时间只能从房间的注入旁白修改（含共有Bot连通的其他房间），"
                    "退群或删房后自动恢复"
                ),
                "private_timeline_hidden": True,
            }
        return None

    def _rooms_connected_to(self, room_id: str) -> List[Dict[str, Any]]:
        """BFS：与 room_id 靠「共有 Bot」连通的其它房间（不含自己，传递闭包）。

        例：汤屋={Bot1,Bot2}，居酒屋={Bot2,Bot3} ⇒ 两边连通；
        汤屋拨 3d ⇒ 居酒屋也拨 3d（Bot3 跟着变），但居酒屋不旁白。
        """
        source = self._room_by_id(str(room_id or ""))
        if source is None:
            return []
        pool = self._member_map()

        def bots_of(room: Dict[str, Any]) -> set:
            return {
                str(mid) for mid in (room.get("member_ids") or [])
                if str((pool.get(str(mid)) or {}).get("kind") or "") == "bot"
            }

        source_bots = bots_of(source)
        if not source_bots:
            return []
        seen = {str(source.get("room_id") or "")}
        queue: List[Dict[str, Any]] = [source]
        found: List[Dict[str, Any]] = []
        while queue:
            cur = queue.pop(0)
            cur_bots = bots_of(cur)
            for room in self._rooms or []:
                rid = str(room.get("room_id") or "")
                if not rid or rid in seen:
                    continue
                if bots_of(room) & cur_bots:
                    seen.add(rid)
                    found.append(room)
                    queue.append(room)
        return found

    @staticmethod
    def _parse_duration_token(token: str) -> float:
        """``3d`` / ``12h`` / ``90m`` → 秒；非法→0。"""
        import re as _re
        m = _re.match(r"^(\d+(?:\.\d+)?)([dhms])$", str(token or "").strip(), _re.I)
        if not m:
            return 0.0
        factor = {"d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0}[m.group(2).lower()]
        return float(m.group(1)) * factor

    def _archive_ts_after(self, bot_member_id: str, sub: str, rest: str) -> float:
        """按时光机动作在**现有档案**上推演该 Bot 变更后的剧情时刻。

        跨 Bot 时改时间在对方进程，本进程读不到对方 tl_self.json；档案是
        校验/对齐的唯一依据，必须用「旧档案 + 幅度」算，绝不能拿现实 now
        顶替（那样私聊 add 3d 写完的档案仍是 now ⇒ 加人校验漏拦）。
        """
        plugin = self._plugin
        if plugin is None or not hasattr(plugin, "_load_bot_timelines"):
            return 0.0
        bid = self._bot_id_of_member(bot_member_id)
        if not bid:
            return 0.0
        try:
            archive = plugin._load_bot_timelines() or {}
            old = float((archive.get(bid) or {}).get("story_ts") or 0.0) or time.time()
        except Exception:  # noqa: BLE001
            old = time.time()
        body = str(rest or "").strip()
        token = body.split(maxsplit=1)[0] if body else ""
        if sub in ("add", "back"):
            delta = self._parse_duration_token(token)
            if delta <= 0:
                return 0.0
            return old + delta if sub == "add" else old - delta
        if sub == "set":
            import re as _re
            m = _re.match(
                r"^(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{2}):(\d{2})(?::(\d{2}))?)?", body
            )
            if not m:
                return 0.0
            try:
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                hh, mm, ss = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
                return float(time.mktime((y, mo, d, hh, mm, ss, 0, 0, -1)))
            except (ValueError, OverflowError):
                return 0.0
        return 0.0

    async def shell_bot_timeline_status(self) -> Dict[str, Any]:
        """读取实时剧情时刻与锁状态，给同步弹窗和加人校验用。"""
        items: List[Dict[str, Any]] = []
        now = time.time()
        for member_id, member in (self._member_map() or {}).items():
            if not member or member.get("kind") != "bot":
                continue
            bid = str(member.get("bot_id") or "")
            if not bid:
                continue
            clock = await self._timeline_clock_state(bid)
            items.append({
                "member_id": str(member_id),
                "bot_id": bid,
                "display_name": str(member.get("display_name") or bid[:8]),
                "story_ts": self._clock_story_now(clock, now),
                "locked": bool(clock.get("locked")),
                "updated_at": self._clock_updated_at_epoch(clock.get("updated_at")),
                "in_group": self._bot_in_any_group(str(member_id)),
            })
        return {"ok": True, "bots": items}

    async def shell_bot_timeline_align(
        self, source_member_id: str, target_member_id: str
    ) -> Dict[str, Any]:
        """把目标 Bot 的剧情时间线**真的**设成源 Bot 的时刻（WebUI「剧情时间线对齐」）。

        2026-12-04 修正：旧版只复制 bot_timelines.json 里的档案 ⇒ 只是「看起来
        对齐」，Bot 实际说话仍读自己那份 tl_self.json（自欺欺人）。现在改成
        让目标 Bot 真正执行 set：

        - 目标 Bot 是当前进程 ⇒ 本地直调 apply_timeline_direct("set", ...)；
        - 目标 Bot 是另一个进程（如麦麦二号）⇒ 投递 /mktl set 命令给对方，
          由对方插件改自己的 tl_self.json（与时光机跨 Bot 同一条链）。
        对齐只动时间，不带剧情提示词 ⇒ 不会让 Bot 开口说多余的话。
        """
        # ★ 2026-12-04 后台上锁（用户拍板）：目标 Bot 已进群 ⇒ 私聊侧
        #   「编辑·剧情时间线对齐」入口封闭——不继续执行并报错，防旧 Tab /
        #   直接调 action 绕过前端隐藏，把群聊那条共用时间线从私聊拨歪。
        guard = self._reject_private_timeline_change(
            target_member_id, "编辑·剧情时间线对齐"
        )
        if guard is not None:
            return guard
        plugin = self._plugin
        if plugin is None:
            return {"ok": False, "error": "插件未就绪"}
        src_bid = self._bot_id_of_member(source_member_id)
        dst_bid = self._bot_id_of_member(target_member_id)
        if not src_bid or not dst_bid:
            return {"ok": False, "error": "源或目标 Bot 无效"}
        now_for_align = time.time()
        # ★ F-03：任何写之前先严格读源/目标时钟与旧偏移。读不到就中止，
        #   绝不用 fallback 派生的「现在」冒充源时间（会把剧情日期清零）。
        src_clock = await self._timeline_clock_state_required(src_bid)
        dst_clock = await self._timeline_clock_state_required(dst_bid)
        pre_offset = self._timeline_persisted_offset(dst_bid, strict=True)
        if src_clock is None or dst_clock is None or pre_offset is None:
            _log.warning(
                "[聊天室][对齐中止] 源=%s 目标=%s 剧情时钟不可读，未改动剧情时间",
                str(src_bid)[:12], str(dst_bid)[:12],
            )
            return {
                "ok": False,
                "error": "源/目标剧情时钟读取失败，已中止对齐（未改动剧情时间）",
                "clock_unavailable": True,
            }
        story_ts = self._clock_story_now(src_clock, now_for_align)
        # 目标时刻写成绝对时间串（set 支持 YYYY-MM-DD HH:MM:SS）。
        timestr = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(story_ts))
        my_bot_id = str(getattr(plugin, "_chatroom_bot_id", "") or "")
        local_dst = bool(dst_bid == my_bot_id or not my_bot_id)

        # ★ 2026-12-04 幕为准（国强拍板）：同步开倒车 = 被扫掉的幕「灰 N 忘 N」，
        #   0 个被扫幕就啥也别干（只拨表针）。先按流算被扫幕 + B，再改时间。
        #   判据 = 页面口径「created_at + 冻结偏移 > 同步点」（= 你看到的多出的幕）。
        pre_story_ts = self._clock_story_now(dst_clock, time.time())
        void_report: Dict[str, Any] = {"skipped": True, "reason": "非回退同步，无需置灰"}
        memory_reports: List[Dict[str, Any]] = []
        hide_boundary = -1.0
        ledger = self._ledger()

        if float(story_ts) < float(pre_story_ts) and ledger is not None:
            # ★ 2026-12-04 灰到哪忘到哪：_swept_for_bot 一体完成
            #   「逐流算被扫幕 → truncate_from 置灰 → 逐流删摘要（bot_id 指定，
            #   跨进程也删得到）」；hide_boundary = 各流最小 B。
            #   判据 = 页面口径「created_at + 冻结偏移 > 同步点」（= 你看到的多出的幕）。
            void_report = await self._swept_for_bot(
                ledger, dst_bid, float(story_ts), pre_offset
            )
            hide_boundary = float(void_report.get("hide_boundary") or 0.0)
            if hide_boundary <= 0:
                hide_boundary = 0.0  # 0 个被扫幕 ⇒ 只拨表针
            memory_reports = (
                [{"stream_id": "", "report": void_report.get("forget_all")}]
                if void_report.get("forget_all")
                else [
                    {
                        "stream_id": str(s.get("stream_id") or ""),
                        "report": s.get("forget"),
                    }
                    for s in (void_report.get("streams") or [])
                    if int(s.get("cutoff_seq") or 0) > 0
                ]
            )
            if not memory_reports:
                memory_reports.append({
                    "skipped": True, "reason": "没有被扫的幕 ⇒ 不删记忆（静默感知即可）",
                })

        # ★ 2026-12-12 统一架构：弹窗「同步剧情时间」也走统一集合执行器。
        #   集合 = 源 + 目标两只 Bot（去重），都拨到同一时刻 story_ts ⇒ 私聊两只
        #   剧情时间一致，右侧窗口不会被一致性校验锁死。源本来就在该时刻，重设
        #   一次无副作用；置灰+删记忆只对目标（回退时）在上面按幕干完。
        align_bids = list(dict.fromkeys([str(src_bid or ""), str(dst_bid or "")]))
        align_bids = [b for b in align_bids if b]
        align_report = await self._apply_timeline_to_bot_set(
            align_bids, "set", timestr, "align", None, "g1_narrator_system",
            entry="弹窗对齐", account="g1_narrator", hide_boundary=hide_boundary,
            calibrate_story_ts=float(story_ts), clock_only=True,
            clock_states={str(src_bid): src_clock, str(dst_bid): dst_clock},
        )
        if not align_report.get("ok"):
            return {
                "ok": False,
                "error": align_report.get("error")
                         or "对齐执行失败（共享时钟未写入）",
            }

        # ★ 幕为准：灰 + 忘都已在 _swept_for_bot 里按被扫幕干完
        #   （truncate_from 置灰 + 逐流删摘要，bot_id 指定目标 Bot）。

        # 档案同步写一份（加人校验/下拉显示即时跟上）。
        try:
            plugin._save_bot_timeline(dst_bid, story_ts, None)
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": True,
            "source_member_id": source_member_id,
            "target_member_id": target_member_id,
            "story_ts": story_ts,
            "cross_process": bool(dst_bid != my_bot_id and my_bot_id),
            "void": void_report,
            "memory": memory_reports,
        }

    # ---- 自动相通组（2026-12-02：跨流记忆的范围层）------------------------------
    #
    # 配置开关只是"许可"，相通组才是"范围"：宿主的记忆检索只在同一相通组的
    # 成员流之间共享。插件代建并维护一个固定组，用户零操作。
    async def _memory_cross_master(self) -> bool:
        """总闸 heuristic_memory_cross_chat_enabled（读插件配置，默认开）。"""
        try:
            raw = await self._plugin._plugin_config()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][相通组] 读总闸失败，按开启处理：%r", exc)
            return True
        mc = (raw or {}).get("memory_cross") if isinstance(raw, dict) else None
        if not isinstance(mc, dict):
            return True
        return bool(mc.get("heuristic_memory_cross_chat_enabled", True))

    async def _room_snapshot(self) -> List[Dict[str, Any]]:
        """**账本实时**房间快照（跨进程真相源）；读不到回退本进程内存态。

        ⚠️ 内存态 ``self._rooms`` 只是本进程缓存：别的进程删了房间后，
        本进程还留着旧房间 ⇒ 算相交集会多算、相通组会留坏成员。
        账本是共享的，读它才是"此刻到底有哪些房间"。
        """
        ledger = self._ledger()
        if ledger is None:
            return self._rooms_snapshot_fallback()
        try:
            rows = await ledger.run(ledger.list_rooms_with_members)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][房间快照] 读账本失败，回退本进程内存态：%r", exc)
            return self._rooms_snapshot_fallback()
        return list(rows or [])

    def _rooms_snapshot_fallback(self) -> List[Dict[str, Any]]:
        """账本不可用时的兜底快照：拿本进程内存态拼一份同结构的。"""
        pool = self._member_map()
        out: List[Dict[str, Any]] = []
        for room in self._rooms or []:
            bots = []
            for member_id in (room.get("member_ids") or []):
                member = pool.get(str(member_id)) or {}
                if str(member.get("kind") or "") != "bot":
                    continue
                bots.append({
                    "member_id": str(member_id),
                    "display_name": str(member.get("display_name") or ""),
                    "bot_id": str(member.get("bot_id") or ""),
                })
            out.append({
                "room_id": str(room.get("room_id") or ""),
                "name": str(room.get("name") or ""),
                "bots": bots,
            })
        return out

    @staticmethod
    def _connected_room_ids(
        snapshot: List[Dict[str, Any]], room_id: str,
    ) -> List[str]:
        """快照里的**交集连坐房间**（传递闭包，只认共有 Bot）；含源房间。

        ⚠️ 口径与 ``_rooms_connected_to`` 完全一致（BFS、传递闭包、
        **共有「我的角色」不算连通、没有 Bot 的房间不参与连通**），
        区别只是数据来源：这里吃账本实时快照，不吃本进程内存态。

        返回 room_id 列表，源房间排第一个。
        """
        rooms = {
            str(r.get("room_id") or ""): r
            for r in (snapshot or [])
            if str(r.get("room_id") or "")
        }
        source = rooms.get(str(room_id or ""))
        if source is None:
            return []

        def bots_of(room: Dict[str, Any]) -> set:
            return {
                str(b.get("member_id") or "")
                for b in (room.get("bots") or [])
                if str(b.get("member_id") or "")
            }

        source_bots = bots_of(source)
        if not source_bots:
            # 没有 Bot 的房间不参与连通 ⇒ 它自己一个，也不牵连别人。
            return [str(room_id)]
        seen = {str(room_id)}
        order = [str(room_id)]
        queue = [source]
        while queue:
            cur = queue.pop(0)
            cur_bots = bots_of(cur)
            for rid, room in rooms.items():
                if rid in seen:
                    continue
                if bots_of(room) & cur_bots:
                    seen.add(rid)
                    order.append(rid)
                    queue.append(room)
        return order

    def _self_is_normal_bot(self) -> bool:
        """本进程是不是「正常 Bot」（非傀儡）。

        ★ 2026-12-13：正常 Bot 采集「我的角色流」；傀儡 Bot 反过来采集
        「正常 Bot 流」（她自己是「我的角色」一员，对自己那类不采集）。

        ⚠️ 2026-12-15 实机（克隆出的新 Bot「叁叁」多出一条「用户bot.<尔尔>」私聊流）：
        刚克隆出来的 Bot，它的成员行还没被写进共享账本时，这里找不到自己 ⇒
        旧代码 return False 被当成**傀儡** ⇒ 走傀儡分支「逆向采集每个正常 Bot」
        ⇒ 把池子里所有正常 Bot（尔尔）的私聊流全建了一遍（多出来的那条）。
        口径改为：**找不到自己 ⇒ 按正常 Bot 处理**（傀儡是账本里显式的 puppet
        标记；没标过就不是傀儡）。正常分支只会建「我的角色(user_role) + 当过傀儡的
        Bot(puppet_pin) + 群聊」，正是新克隆 Bot 该有的三条流。
        """
        bid = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if not bid:
            return False
        for member in (self._member_map() or {}).values():
            if str(member.get("bot_id") or "") == bid:
                return str(member.get("kind") or "") == "bot" and not member.get("puppet")
        return True

    async def _existing_private_session_ids(self) -> set:
        """宿主侧**已经存在**的私聊 session_id（还原后「流常驻」的本地判据）。

        ★ 2026-12-16（新 Bot 凭空多出「用户bot.<正常 Bot>」流）：
        ``puppet_pin`` 是**全局账本**的「曾经当过傀儡」标记，所有 Bot 都读同一份；
        但宿主聊天流是**每个 Bot 各一份**。老代码把 ``puppet_pin=1`` 当成建流
        ⇒ 新克隆的 Bot 一上线就把别的 Bot 的私聊流全建出来（即使对方现在是
        正常 Bot）。真正需要常驻的是「**这个宿主自己已经建过的那条流**」：
        还原身份时不删流，新宿主却不会凭空补建。

        读失败返回空集（宁可不建，也不误建）；调用方对**当前仍是傀儡**的
        Bot 不依赖这个结果，转换身份那一下照样能建流。

        ★ 实机口径（2026-12-16）：``chat.get_private_streams`` 经 SDK 归一化后
        **直接返回 list**（不是 ``{"success": true, "streams": [...]}``），而且
        启动头一拍 ``chat_manager.sessions`` 还没装载完，可能空/list 少。
        所以优先只读本 Bot 自己的 ``data/MaiBot.db``（落盘的真值），能力调用只
        当回退；两种来源都按 list / dict 两种形状解析。
        """
        workspace = self._workspace()
        if workspace is not None:
            # ⚠️ workspace 是**共享工作区根**（两只 Bot 都是 E:\Softw\MaiBot），
            #   自己的库在 plugin.py 记的 `_chatroom_self_directory`（主 Bot 是 "."，
            #   克隆 Bot 是 "bots/<bot_id>"）。用根去拼会读到主 Bot 的库，
            #   实测导致还原后的常驻流被漏掉（日志自动建流只有 1 条）。
            self_dir = str(getattr(self._plugin, "_chatroom_self_directory", "") or ".").strip()
            db_root = Path(self_dir)
            if not db_root.is_absolute():
                db_root = Path(workspace) / db_root
            db = db_root / "data" / "MaiBot.db"
            if db.is_file():
                try:
                    conn = sqlite3.connect(cleanup_mod._ro_uri(db), uri=True, timeout=5.0)
                    try:
                        rows = conn.execute(
                            "SELECT session_id FROM chat_sessions WHERE platform=?",
                            (DEFAULT_PLATFORM,),
                        ).fetchall()
                    finally:
                        conn.close()
                    return {
                        sid for (raw,) in rows
                        if (sid := str(raw or "").strip())
                    }
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][自动建流] 读本 Bot 主库私聊流失败，回退宿主能力：%r", exc)
        ctx = getattr(self._plugin, "ctx", None)
        if ctx is None:
            _log.warning("[聊天室][自动建流] 读宿主私聊流失败：插件 ctx 未就绪")
            return set()
        try:
            res = await ctx.call_capability(
                "chat.get_private_streams", platform=DEFAULT_PLATFORM
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][自动建流] 读宿主私聊流失败：%r", exc)
            return set()
        if isinstance(res, list):
            items = res
        elif isinstance(res, dict) and res.get("success") is not False:
            items = res.get("streams") or []
        else:
            err = (res or {}).get("error") if isinstance(res, dict) else str(res)
            _log.warning("[聊天室][自动建流] 读宿主私聊流失败：%s", err)
            return set()
        ids = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("session_id") or item.get("stream_id") or "").strip()
            if sid:
                ids.add(sid)
        return ids

    async def _stream_targets(self) -> List[Tuple[str, Dict[str, Any]]]:
        """本 Bot 要建/加组的宿主流清单（建流与相通组**共用**，保证口径一致）。

        ★ 2026-12-13 用户拍板的新架构：
        - **正常 Bot**（puppet=0）：采集「我的角色」流 —— 自建 user_role + 当过
          傀儡的 Bot（puppet_pin=1，含已还原的）。正常 Bot 是采集方。
        - **傀儡 Bot**（puppet=1）：自己就是「我的角色」一员 ⇒ **不采集我的角色流**；
          改为**逆向采集每个正常 Bot 的私聊流**，这样它才能把对各正常 Bot 的
          记忆串在同一个相通组里。
        - **群聊流**：两种 Bot 都建，口径 = 「加过群」= 账本 rooms 里有；中途退群
          不删（流留在宿主库），房间真被删了才从清单消失（读实时快照）。

        ★ 2026-12-16 收紧 ``puppet_pin`` 的建流口径：它只是「曾经当过傀儡」的
        **全局账本**标记，不能当成「每个宿主都要建流」的指令。只有两种情形建
        Bot 私聊流：① 该 Bot **当前**是傀儡（转换身份那一下建）；② 本宿主
        **已经有这条流**（还原后常驻，见 ``_existing_private_session_ids``）。
        新克隆的宿主没有这条流、对方又是正常 Bot ⇒ 不建，避免凭空冒出
        「用户bot.<对方>」。

        返回 ``(label, args)``，args 直接可喂给宿主 ``chat.open_session``；
        session_id 由 ``_host_stream_ids`` 用同一套公式从 args 算。
        """
        targets: List[Tuple[str, Dict[str, Any]]] = []
        normal = self._self_is_normal_bot()
        live_bids = {
            str(e.get("bot_id") or "")
            for e in await self._real_roster()
            if str(e.get("bot_id") or "")
        }
        pool = list(self._member_pool())

        if normal:
            # 正常 Bot：采集「我的角色」= 自建角色 + 当前傀儡 Bot + 本宿主已建过的
            # 历史傀儡 Bot（后者的流是还原后常驻，不是每个新宿主都重建）
            existing_private_sids: Optional[set] = None
            for member_id in list(getattr(self, "_my_role_order", []) or []):
                member = self._member_map().get(str(member_id))
                if not member or member.get("kind") != "user_role":
                    continue
                account = str(member.get("account") or "").strip()
                if account:
                    targets.append((f"role:{member_id}", {
                        "platform": str(member.get("platform") or DEFAULT_PLATFORM),
                        "chat_type": "private", "user_id": account,
                    }))
            # ★ 2026-12-13：排除自己 —— 「回到麦麦Bot」还原后本 Bot puppet=0
            #   但 puppet_pin=1 常驻，若不排除就会把自己也当「我的角色」采集，
            #   给自己建一条永远没用的私聊流（实测还原后冒出的多余流）。
            # ★ 2026-12-16：puppet_pin=1 但 puppet=0（已还原）的 Bot，只有**本宿主
            #   已经建过那条流**才继续留着；新 Bot 不会因全局标记凭空补建。
            my_bid = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
            for member in pool:
                is_puppet = bool(member.get("puppet"))
                if str(member.get("kind") or "") != "bot" or not (is_puppet or member.get("puppet_pin")):
                    continue
                if my_bid and str(member.get("bot_id") or "") == my_bid:
                    continue
                if live_bids and str(member.get("bot_id") or "") not in live_bids:
                    continue
                account = str(member.get("account") or "").strip()
                if not account:
                    continue
                if not is_puppet:
                    if existing_private_sids is None:
                        existing_private_sids = await self._existing_private_session_ids()
                    platform = str(member.get("platform") or DEFAULT_PLATFORM)
                    if session_id_for_private(account, platform) not in existing_private_sids:
                        continue
                targets.append((f"puppet:{member.get('member_id')}", {
                    "platform": str(member.get("platform") or DEFAULT_PLATFORM),
                    "chat_type": "private", "user_id": account,
                }))
        else:
            # 傀儡 Bot：逆向采集「每个正常 Bot」的私聊流（不含自己、不含失效 Bot）
            for member in pool:
                if str(member.get("kind") or "") != "bot" or member.get("puppet"):
                    continue
                bid = str(member.get("bot_id") or "")
                if not bid or (live_bids and bid not in live_bids):
                    continue
                account = str(member.get("account") or "").strip()
                if account:
                    targets.append((f"peer_bot:{member.get('member_id')}", {
                        "platform": str(member.get("platform") or DEFAULT_PLATFORM),
                        "chat_type": "private", "user_id": account,
                    }))

        # 群聊流：读账本实时快照（房间删了才消失；退群不影响 room 存在性口径不变）
        for room in await self._room_snapshot():
            room_id = str(room.get("room_id") or "")
            if room_id:
                targets.append((f"room:{room_id}", {
                    "platform": DEFAULT_PLATFORM,
                    "chat_type": "group",
                    "group_id": virtual_group_id(room_id),
                }))
        return targets

    async def _host_stream_ids(self) -> List[str]:
        """本 Bot 要加进相通组的宿主 session_id（与``_stream_targets``同口径）。"""
        ids: List[str] = []
        for _label, args in await self._stream_targets():
            if str(args.get("chat_type") or "") == "group":
                ids.append(session_id_for_group(str(args.get("group_id") or "")))
            else:
                ids.append(session_id_for_private(
                    str(args.get("user_id") or ""),
                    str(args.get("platform") or DEFAULT_PLATFORM),
                ))
        return ids

    async def sync_sharing_group(self, retry_on_not_ready: int = 0) -> Dict[str, Any]:
        """按当前角色/房间，把宿主相通组同步到位（幂等、失败不影响主流程）。

        ⚠️ ``retry_on_not_ready`` 只给**启动引导**传（默认 0）：Bot 刚起来时插件
        比它自己的 WebUI 通道先就绪（实测早 1.5 秒），此时 proxy 返回 503
        「此 Bot 未运行或尚未就绪」。相通组有内存快照，**不能直连数据库补写**
        （会被宿主定时保存覆盖），唯一正确解是**等接口可用再试**。
        重试间隔 2/4/8 秒；只对 503 重试，其他错误立刻返回。
        变更钩子（用户操作）保持 0 次——那时 Bot 早就绪，重试只会拖慢页面。
        """
        result: Dict[str, Any] = {"ok": True, "skipped": ""}
        try:
            # ★ 2026-12-13：正常 Bot 与傀儡 Bot 都建相通组，但成员不同（见
            #   _stream_targets）—— 傀儡 Bot 逆向采集正常 Bot 流来串联记忆。
            if not await self._memory_cross_master():
                result["skipped"] = "总闸关闭"
                return result
            workspace = self._workspace()
            bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
            if workspace is None or not bot_id:
                result.update(ok=False, error="缺工作区或 bot_id")
                return result
            from .sharing_groups import SharingGroupManager
            manager = SharingGroupManager(workspace, bot_id)
            # 网络请求放线程池，别阻塞事件循环
            import asyncio
            members = await self._host_stream_ids()
            report = await asyncio.to_thread(manager.sync, members)
            attempts = max(0, min(int(retry_on_not_ready), 3))
            for round_no in range(attempts):
                errors = report.get("errors") or []
                if not any(
                    "503" in str(e) or "读列表失败" in str(e) for e in errors
                ):
                    break
                wait = 2 ** round_no
                _log.info(
                    "[聊天室][相通组] Bot 尚未就绪（503），%d 秒后重试（%d/%d）",
                    wait, round_no + 1, attempts,
                )
                await asyncio.sleep(wait)
                report = await asyncio.to_thread(manager.sync, members)
            result.update(report)
            if not report.get("ok"):
                _log.warning("[聊天室][相通组] 同步未成功：%s", str(report.get("errors"))[:300])
        except Exception as exc:  # noqa: BLE001
            result.update(ok=False, error=f"{type(exc).__name__}: {exc}")
            _log.warning("[聊天室][相通组] 同步异常：%r", exc)
        return result

    # ---- 自动建流（2026-12-02：跨流记忆的前置件）--------------------------------
    #
    # 为什么需要：宿主的记忆检索按 session_id 划范围。聊天室的角色/房间刚建好时
    # 宿主还没有对应聊天流 ⇒ 相通组加不进去、Bot 也无从跨流回忆。
    # 用宿主自带的 `chat.open_session` 能力**静默建流**：不发消息、不烧 token、
    # 不在界面冒气泡。已存在的流会返回 created=False（幂等）。
    #
    # 建哪些：
    #   - 每个「我的角色」一条私聊流：platform=webui, user_id=角色 account（不认对方）
    #   - 每个房间一条群聊流：platform=webui, group_id=webui_virtual_group_<房间号>
    # 参数刻意**不传** account_id / scope —— 宿主算 session_id 时会多两段，
    # 与插件 identity.py 的公式对不上（见 utils_session.py:32-42）。
    async def ensure_host_chat_streams(self) -> Dict[str, Any]:
        """确保聊天室已有的角色/房间在宿主侧都有对应聊天流（幂等）。

        ★ 2026-12-06 用户拍板：光有「会话记录」不够 —— 宿主的**运行实例**是
        第一条消息进流时才建的，实例不在时阀门关不上（``frequency.set_adjust``
        空转、``get_adjust`` 恒读 1.0）⇒ 静默者在全新房间里必然开口。
        所以建流成功后**立刻预热运行实例并关阀核实**（见 ``warmup.py``）。
        """
        result: Dict[str, Any] = {
            "ok": True, "created": 0, "existing": 0, "failed": 0, "details": [],
            "warmed": 0, "warm_skipped": 0, "warm_failed": 0, "valve_closed": 0,
        }
        try:
            pass
        except Exception as exc:  # noqa: BLE001
            result.update(ok=False, error=f"读取数据来源失败：{exc!r}")
            return result
        plugin = self._plugin
        ctx = getattr(plugin, "ctx", None)
        if ctx is None:
            result.update(ok=False, error="插件 ctx 未就绪")
            return result

        # ★ 2026-12-13：建流清单与相通组共用 _stream_targets —— 正常 Bot 建
        # 「我的角色」流，傀儡 Bot 逆向建「正常 Bot」流；群聊两边都按「加过群」
        # 建（退群不删、房间删了才从清单消失）。
        targets = await self._stream_targets()

        async def _cap_call(name: str, **kwargs):
            return await ctx.call_capability(name, **kwargs)

        for label, args in targets:
            try:
                res = await ctx.call_capability("chat.open_session", **args)
            except Exception as exc:  # noqa: BLE001
                result["failed"] += 1
                result["details"].append({"target": label, "error": repr(exc)})
                _log.warning("[聊天室][自动建流] %s 调用失败：%r", label, exc)
                continue
            if not isinstance(res, dict) or not res.get("success"):
                result["failed"] += 1
                err = (res or {}).get("error") if isinstance(res, dict) else str(res)
                result["details"].append({"target": label, "error": str(err)})
                _log.warning("[聊天室][自动建流] %s 建流失败：%s", label, err)
                continue
            if res.get("created"):
                result["created"] += 1
            else:
                result["existing"] += 1
            # ⚠️ 宿主没回 session_id 就按 identity.py 的公式自己算（参数口径与宿主一致）
            sid = str(res.get("session_id") or "").strip()
            if not sid:
                platform = str(args.get("platform") or DEFAULT_PLATFORM)
                sid = (
                    session_id_for_group(str(args.get("group_id") or ""), platform)
                    if args.get("chat_type") == "group"
                    else session_id_for_private(str(args.get("user_id") or ""), platform)
                )
            detail: Dict[str, Any] = {
                "target": label,
                "created": bool(res.get("created")),
                "session_id": sid,
            }
            # ★ 2026-12-06：预热运行实例 + 立刻关阀核实（失败只记日志，不影响建流结果）
            # ★ 2026-12-09：私聊流换用**不带「暂不发言」**的文案（见 warmup.py 的
            #   WARMUP_TEXT_PRIVATE）—— 那条指令长期挂在私聊上下文里会诱发模型选
            #   无参数 wait 结束本轮，导致对方发来消息却没有回复。群聊文案不动。
            is_private = str(args.get("chat_type") or "") == "private"
            try:
                warm = await warmup_mod.warm_stream(
                    _cap_call, sid,
                    already_warmed=sid in self._warmed_sessions(),
                    text=(
                        warmup_mod.WARMUP_TEXT_PRIVATE if is_private
                        else warmup_mod.WARMUP_TEXT
                    ),
                    log=_log,
                    is_private=is_private,
                )
            except Exception as exc:  # noqa: BLE001
                warm = {"warmed": False, "skipped": False, "failed": True,
                        "valve_closed": False, "reason": repr(exc)}
                _log.warning("[聊天室][预热] %s 预热异常：%r", label, exc)
            if warm.get("warmed"):
                result["warmed"] += 1
                self._warmed_sessions().add(sid)
            elif warm.get("skipped"):
                result["warm_skipped"] += 1
            else:
                result["warm_failed"] += 1
            if warm.get("valve_closed"):
                result["valve_closed"] += 1
            elif warm.get("warmed") and not is_private:
                # ★ R-02（2027-01-01 体检）：只对群聊流（宿主 get_adjust 有效）做补关；
                #   私聊流宿主 get_adjust 恒回 1.0，补关只会刷无用 warning。
                try:
                    self._schedule_warmup_valve_recheck(sid, is_private)
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][预热] 排补关阀任务异常（session=%s）：%r", sid[:12], exc)
            detail["warm"] = warm
            result["details"].append(detail)
        _log.info(
            "[聊天室][自动建流] 完成：新建=%d 已存在=%d 失败=%d｜预热=%d 已在=%d 预热失败=%d 关阀核实=%d",
            result["created"], result["existing"], result["failed"],
            result["warmed"], result["warm_skipped"], result["warm_failed"],
            result["valve_closed"],
        )
        return result

    def _schedule_warmup_valve_recheck(self, sid: str, is_private: bool = False) -> None:
        """★ R-02（2026-12-31）：预热「关阀未核实」的流进补关队列。

        后台任务按 30 秒 / 2 分钟各再补关一次（与 ``talkvalve.DORMANT_RETRY_SECONDS``
        同源节奏）；补关核实成功即出队。同一流不重复入队。
        """
        plugin = self._plugin
        sid = str(sid or "").strip()
        if plugin is None or not sid or is_private:
            # 私聊流宿主 get_adjust 恒回 1.0，不适用关阀回读，不进补关队列
            return
        pending = getattr(plugin, "_chatroom_valve_recheck_pending", None)
        if not isinstance(pending, dict):
            pending = {}
            plugin._chatroom_valve_recheck_pending = pending
        if pending.get(sid):
            return
        pending[sid] = True
        tasks = getattr(plugin, "_chatroom_valve_recheck_tasks", None)
        if not isinstance(tasks, set):
            tasks = set()
            plugin._chatroom_valve_recheck_tasks = tasks
        try:
            task = asyncio.create_task(
                self._warmup_valve_recheck_loop(sid, bool(is_private))
            )
        except Exception as exc:  # noqa: BLE001
            pending.pop(sid, None)
            _log.warning("[聊天室][预热] 排补关阀任务失败（session=%s）：%r", sid[:12], exc)
            return
        tasks.add(task)
        task.add_done_callback(lambda t, _s=tasks: _s.discard(t))

    async def _warmup_valve_recheck_loop(self, sid: str, is_private: bool = False) -> None:
        """★ R-02（2026-12-31）：后台补关阀——30s、2min 各补一次，成功出队。"""
        plugin = self._plugin
        pending = getattr(plugin, "_chatroom_valve_recheck_pending", {}) if plugin is not None else {}
        if is_private:
            if isinstance(pending, dict):
                pending.pop(str(sid or ""), None)
            return
        try:
            for idx, delay in enumerate((30.0, 120.0), start=1):
                await asyncio.sleep(delay)
                ctx = getattr(plugin, "ctx", None) if plugin is not None else None
                if ctx is None:
                    _log.warning(
                        "[聊天室][预热] 补关阀放弃（ctx 未就绪，session=%s）", sid[:12]
                    )
                    return

                async def _call(name: str, **kwargs):
                    return await ctx.call_capability(name, **kwargs)

                closed = await warmup_mod.recheck_valve_closed(_call, sid)
                if closed:
                    _log.info(
                        "[聊天室][预热] 补关阀核实成功（session=%s，第 %d 次补关，等待 %.0fs）",
                        sid[:12], idx, delay,
                    )
                    return
                _log.warning(
                    "[聊天室][预热] 补关阀未核实（session=%s，第 %d 次补关）",
                    sid[:12], idx,
                )
            _log.warning(
                "[聊天室][预热] 两次补关阀均未核实（session=%s，%s），交给回读循环兜底",
                sid[:12], "私聊" if is_private else "群聊",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][预热] 补关阀任务异常（session=%s）：%r", sid[:12], exc)
        finally:
            try:
                if isinstance(pending, dict):
                    pending.pop(sid, None)
            except Exception:  # noqa: BLE001
                pass

    async def maybe_purge_deleted_bot_streams(self) -> Dict[str, Any]:
        """每次启动清一次僵尸流（2026-12-15 用户拍板：由「每天首次」改为「每次启动」）。

        规则：
          - 开关 auto_purge_deleted_bot_streams 决定清不清（隐藏配置，手改 config.toml）；
          - 开关为 true（默认）⇒ 每次启动都实清一次，不再看账本日期；
          - 清理本身幂等（只删宿主已删 Bot 的流/孤儿），重复跑不会误伤。
        """
        out: Dict[str, Any] = {"ok": True, "ran": False, "reason": ""}
        if self._ledger() is None:
            out["reason"] = "账本未就绪"
            return out
        cfg_cache = getattr(self._plugin, "_chatroom_cfg_cache", None) or {}
        if cfg_cache.get("auto_purge_deleted_bot_streams", True) is False:
            out["reason"] = "配置关闭"
            return out
        report = await self.purge_deleted_bot_streams()
        out.update(report)
        out["ran"] = True
        return out

    def live_bot_ids(self) -> List[str]:
        """在册 Bot：宿主 registry 里的 + ``bots/`` 下目录还在的。

        私聊暂停规则的孤儿判据用它 —— 目录还在只当停用/故障，**不删规则**；
        只剩配置里的 bot.* 规则、Bot 本身没了才是孤儿。
        """
        workspace = self._workspace()
        if workspace is None:
            return []
        ids: Set[str] = set()
        try:
            ids.update(
                str(b.get("bot_id") or "")
                for b in read_bots(workspace)
                if str(b.get("bot_id") or "")
            )
        except Exception:  # noqa: BLE001
            pass
        my_bid = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if my_bid:
            ids.add(my_bid)
        try:
            for child in (Path(workspace) / "bots").iterdir():
                if child.is_dir():
                    ids.add(child.name)
        except OSError:
            pass
        return sorted(ids)

    def deleted_bot_ids(self) -> List[str]:
        """宿主侧已真正删掉的 Bot（与僵尸流清理同一套双确认口径）。

        名单读不到 / 账本读不到 ⇒ 返回空集，宁可漏清不可误删。
        """
        workspace = self._workspace()
        ledger_path = self._ledger()
        my_bid = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if workspace is None or ledger_path is None or not my_bid:
            return []
        try:
            live_ids = {
                str(b.get("bot_id") or "")
                for b in read_bots(workspace)
                if str(b.get("bot_id") or "")
            }
        except Exception:  # noqa: BLE001
            return []
        if not live_ids:
            return []
        candidates: Set[str] = set()
        try:
            conn = sqlite3.connect(cleanup_mod._ro_uri(Path(ledger_path)), uri=True, timeout=5.0)
            try:
                rows = conn.execute(
                    "SELECT bot_id FROM member WHERE kind='bot'"
                ).fetchall()
            finally:
                conn.close()
            candidates.update(str(r[0] or "") for r in rows if str(r[0] or ""))
        except Exception:  # noqa: BLE001
            return []
        # 账本可能已经把已删 Bot 清掉了，但画像还在 ⇒ 再从两张宿主库里补候选。
        for db_path in (
            Path(workspace) / "data" / "a-memorix" / "metadata" / "metadata.db",
            Path(workspace) / "data" / "MaiBot.db",
        ):
            if not db_path.is_file():
                continue
            try:
                conn = sqlite3.connect(cleanup_mod._ro_uri(db_path), uri=True, timeout=5.0)
                try:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(person_identities)")}
                    table = "person_identities" if "user_id" in cols else "person_info"
                    for (uid,) in conn.execute(f"SELECT DISTINCT user_id FROM {table}"):
                        text = str(uid or "")
                        for prefix in ("bot.", "peer."):
                            if text.startswith(prefix) and text[len(prefix):]:
                                candidates.add(text[len(prefix):])
                finally:
                    conn.close()
            except Exception:  # noqa: BLE001
                continue

        out: Set[str] = set()
        for bid in sorted(candidates):
            if bid == my_bid or bid in live_ids:
                continue
            try:
                if bot_working_dir(workspace, f"bots/{bid}").is_dir():
                    continue  # 目录还在，按停用/故障处理
            except Exception:  # noqa: BLE001
                continue
            out.add(bid)
        return sorted(out)

    async def maybe_sweep_orphan_personas(self) -> Dict[str, Any]:
        """首次启动体检一次垃圾人物画像（版本化 meta，只跑一次）。

        只清「无主空壳」（见 :mod:`persona_orphans`）：有事实、有快照的画像
        一律保留，麦麦自己的 internal/self 画像更是绝对不碰。
        """
        out: Dict[str, Any] = {"ok": True, "ran": False, "reason": ""}
        ledger = self._ledger()
        workspace = self._workspace()
        if ledger is None or workspace is None:
            out.update(ok=False, reason="账本或工作区未就绪")
            return out
        key = "mk_orphan_persona_sweep_v2"
        try:
            stamp = str(await ledger.run(ledger.get_meta, key) or "")
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, reason=f"读扫描标记失败：{exc}")
            return out
        if stamp:
            out["reason"] = "已体检过（" + stamp + "）"
            return out
        memory_db = Path(workspace) / "data" / "a-memorix" / "metadata" / "metadata.db"
        main_db = Path(workspace) / "data" / "MaiBot.db"
        import asyncio
        from . import persona_orphans
        try:
            deleted = set(self.deleted_bot_ids())
            keep_ids = set()
            for e in self.host_persona_entries():
                account = str(e.get("account") or "")
                if not account:
                    continue
                # 已删 Bot 虽然还留在账本名单里，但绝不能当「在用账号」保护起来。
                suffix = account.split(".", 1)[-1]
                if account.startswith(("bot.", "peer.")) and suffix in deleted:
                    continue
                keep_ids.add(account)
            report = await asyncio.to_thread(
                persona_orphans.sweep, memory_db, main_db,
                keep_ids=keep_ids, deleted_bot_ids=deleted,
            )
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, reason=f"扫描异常：{exc!r}")
            return out
        out.update(report)
        out["ran"] = True
        if report.get("ok"):
            try:
                await ledger.run(ledger.set_meta, key, persona_orphans.sweep_stamp())
            except Exception as exc:  # noqa: BLE001
                out["ok"] = False
                out["reason"] = f"写扫描标记失败：{exc}"
        return out

    async def maybe_sweep_orphan_private_pauses(self) -> Dict[str, Any]:
        """启动时一次性清掉 bot_config.toml 里指向已删 Bot 的私聊暂停规则。

        这些 ``bot.*`` 规则确实是插件的傀儡机制写的；宿主 WebUI 的删规则 API
        对不存在的流会 404，历史上一直没删掉。这里改走配置层（原子替换 + 备份），
        只删规则、不碰聊天流和记忆；``user.*`` / 在册 Bot 的规则一律保留。
        """
        out: Dict[str, Any] = {"ok": True, "ran": False, "reason": "", "removed": []}
        ledger = self._ledger()
        if ledger is None:
            out.update(ok=False, reason="账本未就绪")
            return out
        key = "mk_orphan_private_pause_sweep_v1"
        try:
            stamp = str(await ledger.run(ledger.get_meta, key) or "")
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, reason=f"读扫描标记失败：{exc}")
            return out
        if stamp:
            out["reason"] = "已体检过（" + stamp + "）"
            return out
        keep = set(self.live_bot_ids())
        if not keep:
            out.update(ok=False, reason="在册 Bot 名单为空，放弃清理")
            return out
        make_mgr = getattr(self._plugin, "_chatroom_pause_mgr", None)
        if make_mgr is None:
            out.update(ok=False, reason="暂停规则管理器不可用")
            return out
        try:
            mgr = make_mgr()
            if mgr is None:
                out.update(ok=False, reason="拿不到本 Bot 私有配置目录")
                return out
            report = await asyncio.to_thread(mgr.purge_orphan_rules, keep)
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, reason=f"清理异常：{exc!r}")
            return out
        out.update(report)
        out["ran"] = True
        if report.get("ok"):
            try:
                await ledger.run(
                    ledger.set_meta, key, time.strftime("%Y-%m-%d %H:%M:%S")
                )
            except Exception as exc:  # noqa: BLE001
                out["ok"] = False
                out["reason"] = f"写扫描标记失败：{exc}"
        return out

    async def maybe_sweep_orphan_bot_data(self) -> Dict[str, Any]:
        """一次性体检：清掉已删 Bot 在账本 / 插件缓存里的其它残留。

        覆盖私聊流、画像、记忆流、私聊暂停规则之外的面：bot_status、
        error_report、turn_reply、timeline_clock、hidden_window、stream_pref、
        puppet_think_task、media_gate_*、delivery、collect_floor meta、
        proactive 配置、bot_timelines.json、runtime_state.json。
        """
        out: Dict[str, Any] = {"ok": True, "ran": False, "reason": "", "removed": {}}
        ledger = self._ledger()
        workspace = self._workspace()
        if ledger is None or workspace is None:
            out.update(ok=False, reason="账本或工作区未就绪")
            return out
        key = "mk_orphan_bot_data_sweep_v1"
        try:
            stamp = str(await ledger.run(ledger.get_meta, key) or "")
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, reason=f"读扫描标记失败：{exc}")
            return out
        if stamp:
            out["reason"] = "已体检过（" + stamp + "）"
            return out
        live = set(self.live_bot_ids())
        if not live:
            out.update(ok=False, reason="在册 Bot 名单为空，放弃清理")
            return out
        raw_data_dir = getattr(self._plugin, "_data_file", None)
        data_dir = Path(str(raw_data_dir)) if raw_data_dir else (
            Path(workspace) / "data" / "plugins" / "maiknock.webui_companion"
        )
        from . import orphan_bot_data
        try:
            report = await asyncio.to_thread(
                orphan_bot_data.sweep, Path(ledger), Path(data_dir), live
            )
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, reason=f"扫描异常：{exc!r}")
            return out
        out.update(report)
        out["ran"] = True
        if report.get("ok"):
            try:
                await ledger.run(
                    ledger.set_meta, key, time.strftime("%Y-%m-%d %H:%M:%S")
                )
            except Exception as exc:  # noqa: BLE001
                out["ok"] = False
                out["reason"] = f"写扫描标记失败：{exc}"
        return out

    async def purge_deleted_bot_streams(self) -> Dict[str, Any]:
        """动态清理：宿主侧已删除的 Bot，清掉本 Bot 侧与它的私聊流 + 账本孤儿数据。

        ★ 2026-12-14 新增（僵尸聊天流）。与 ``ensure_host_chat_streams``（只补建、
        不删流）配套：那边把已删 Bot 从建流清单里排除，这边把**已经建出来的**
        私聊流真正清掉，避免删了 Bot 之后私聊流变成僵尸、只能手动清理。

        判据（务必同时满足，防误伤「禁用 / 没开启 / 出 bug」的 Bot）：
          ① 该 bot_id **不在**宿主 registry 的 bots 表里（宿主侧已删除，权威信号）；
          ② 它的工作目录**已不存在**（``bot_working_dir`` 判 is_dir）—— 宿主删除
             会把目录归档到 host/archives/ 或移除；目录还在 ⇒ 只当停用/故障，不清。
        registry 里还在（哪怕 desired_state=stopped 或心跳超时）⇒ 一律不清。

        删除范围（**不碰记忆层** —— 不让本 Bot「忘记」对方，只清流与孤儿数据）：
          - 宿主私聊流：本 Bot 主库里 ``bot.<被删bot_id>`` 对应的 session_id，
            走 ``cleanup.delete_host_sessions``（用本 Bot 的 WebUI 通道删）；
          - 账本孤儿：``delivery``（target_bot_id=被删 bot）、``room_member`` /
            ``member``（该 bot 的成员身份）。
          不调任何记忆库清理（``_purge_memory_db`` / ``purge_session_memory`` / 时间线）。

        失败只记日志、不抛给调用方；小时级调用，性能不敏感。
        """
        report: Dict[str, Any] = {
            "ok": True, "checked": 0, "purged": [], "skipped": [],
            "host": {}, "ledger": {}, "errors": [],
        }
        try:
            pass
        except Exception as exc:  # noqa: BLE001
            report["ok"] = False
            report["errors"].append(f"读数据来源失败：{exc!r}")
            return report

        workspace = self._workspace()
        ledger_path = self._ledger()
        my_bid = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if workspace is None or ledger_path is None or not my_bid:
            report["skipped"].append("工作区/账本/本 Bot ID 未就绪")
            return report

        # ① 宿主在册 bot_id 集合（权威信号）
        try:
            live_ids = {
                str(b.get("bot_id") or "")
                for b in read_bots(workspace)
                if str(b.get("bot_id") or "")
            }
        except Exception as exc:  # noqa: BLE001
            report["ok"] = False
            report["errors"].append(f"读宿主 Bot 名单失败：{exc!r}")
            return report
        if not live_ids:
            # 名单读不到时**绝不清理**（宁可漏清，不可误删）
            report["ok"] = False
            report["errors"].append("宿主 Bot 名单为空，跳过清理以防误删")
            return report

        # ② 账本里的 bot 成员，逐个判「已删除」
        candidates: List[Dict[str, str]] = []
        try:
            conn = sqlite3.connect(cleanup_mod._ro_uri(Path(ledger_path)), uri=True, timeout=5.0)
            try:
                rows = conn.execute(
                    "SELECT member_id, bot_id, account FROM member WHERE kind='bot'"
                ).fetchall()
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            report["ok"] = False
            report["errors"].append(f"读账本 bot 成员失败：{exc!r}")
            return report

        for member_id, bot_id, account in rows:
            bid = str(bot_id or "")
            if not bid or bid == my_bid or bid in live_ids:
                continue  # 在册 / 自己 → 不清（禁用、故障、stopped 都在册）
            # 双确认②：工作目录必须已不存在
            try:
                entry = next(
                    (b for b in read_bots(workspace) if str(b.get("bot_id") or "") == bid),
                    None,
                )
                # bot 已从 registry 移除 ⇒ 取不到 directory，用 bots/<bid> 兜底判断
                directory = str((entry or {}).get("directory") or f"bots/{bid}")
                work_dir = bot_working_dir(workspace, directory)
                if work_dir.is_dir():
                    report["skipped"].append(f"{bid[:8]}：目录仍在，按停用/故障处理")
                    continue
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"判目录失败 {bid[:8]}：{exc!r}")
                continue
            candidates.append({
                "bot_id": bid,
                "member_id": str(member_id or ""),
                "account": str(account or f"bot.{bid}"),
            })

        if not candidates:
            return report

        # ③ 删宿主私聊流（本 Bot 通道）+ 账本孤儿
        for item in candidates:
            bid = item["bot_id"]
            sid = session_id_for_private(item["account"], DEFAULT_PLATFORM)
            try:
                host_res = await asyncio.to_thread(
                    cleanup_mod.delete_host_sessions,
                    workspace=Path(workspace), sessions=[sid], bot_ids=[my_bid],
                )
                report["host"][bid[:8]] = host_res
                if not host_res.get("ok"):
                    report["errors"].append(f"删宿主私聊流失败 {bid[:8]}：{host_res.get('errors')}")
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"删宿主私聊流异常 {bid[:8]}：{exc!r}")

            try:
                ledger_res = await asyncio.to_thread(
                    self._purge_deleted_bot_ledger, Path(ledger_path), bid, item["member_id"]
                )
                report["ledger"][bid[:8]] = ledger_res
                if not ledger_res.get("ok"):
                    report["errors"].append(f"清账本孤儿失败 {bid[:8]}：{ledger_res.get('errors')}")
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"清账本孤儿异常 {bid[:8]}：{exc!r}")

            report["purged"].append(bid)
            _log.info(
                "[聊天室][僵尸流清理] 已清 Bot %s 的私聊流与账本孤儿（记忆未动）", bid[:8]
            )

        report["ok"] = not report["errors"]
        report["checked"] = len(rows)
        return report

    def _purge_deleted_bot_ledger(
        self, ledger_path: Path, bot_id: str, member_id: str
    ) -> Dict[str, Any]:
        """只删账本里该已删 Bot 的孤儿行：delivery / room_member / member。

        绝不碰 message 以外的记忆库、时间线、a_memorix —— 本功能只求「页面清净、
        无孤儿数据」，不要求本 Bot 忘记对方。message 表里该成员的历史发言保留
        （它是聊天记录，不是孤儿；删了反而是「忘记」）。
        """
        out: Dict[str, Any] = {"ok": True, "bot_id": bot_id, "deleted": {}, "errors": []}
        if not ledger_path.is_file():
            out["ok"] = False
            out["errors"].append(f"账本不存在：{ledger_path}")
            return out
        try:
            conn = sqlite3.connect(str(ledger_path), timeout=5.0)
            try:
                with conn:
                    tables = {
                        r[0] for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        )
                    }
                    jobs = [
                        ("delivery", "DELETE FROM delivery WHERE target_bot_id=?", (bot_id,)),
                    ]
                    if member_id and "room_member" in tables:
                        jobs.append(("room_member", "DELETE FROM room_member WHERE member_id=?", (member_id,)))
                    if member_id and "member" in tables:
                        jobs.append(("member", "DELETE FROM member WHERE member_id=?", (member_id,)))
                    for name, sql, args in jobs:
                        if name not in tables:
                            continue
                        cur = conn.execute(sql, args)
                        out["deleted"][name] = int(cur.rowcount or 0)
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            out["ok"] = False
            out["errors"].append(f"清账本失败：{exc!r}")
        return out

    def _warmed_sessions(self) -> set:
        """本进程已成功预热过的 session_id（探测失准时的去重兜底）。"""
        warmed = getattr(self, "_warmed_session_ids", None)
        if warmed is None:
            warmed = set()
            self._warmed_session_ids = warmed
        return warmed

    async def _managed_bot_list(self) -> List[Dict[str, Any]]:
        """宿主受管 Bot 列表（私聊对象的可选范围）。

        2026-12-01 起两种模式统一：真名单（registry 的名单层 + 账本里各实例
        自报的握手/风格层），附**四态**。
        """
        return await self._real_managed_bot_list()

    # ---- 状态持久化（重载不丢房间与群员）--------------------------------

    async def restore_state(self, strict: bool = False) -> bool:
        """从账本恢复房间/群员/名单。

        ⚠️ **为什么必须做**：插件每次被宿主重载（改 .py、配置变更、崩溃重启）
        内存态就没了 —— 用户加的 Bot、建的房间、重排的顺序全丢。
        账本是唯一能跨重载存活的地方。

        账本里还没有 ⇒ 把当前的出厂假数据**迁进去**（第一次 real 模式时的快照）。
        返回 True = 从账本恢复了；False = 用出厂数据并已写入账本。

        ★ 2026-12-06 方案 A「写前先刷新」：``strict=True`` 专给**要落盘之前**的
        刷新用 —— 读账本**失败就抛异常**、内存一个字节都不动，让调用方中止本次
        操作。默认 ``strict=False`` 保持既有行为（读失败按「账本为空」处理）。

        ⚠️ **为什么必须分开**：``_alread`` 把异常吞成 None ⇒「读失败」和「账本
        从没存过」混成同一条路 ⇒ 会把内存房间清空 ⇒ 紧接着 persist_state 就是把
        **空表**写回账本（房间 / 角色 / 群员全没）。所以写前刷新绝不能用它。
        """
        ledger = self._ledger()
        if ledger is None:
            return False
        if strict:
            state = await ledger.run(ledger.load_state)   # 读失败 ⇒ 抛出去
        else:
            state = await self._alread(ledger.load_state)
        self._state_restored = True   # 防止「未恢复的出厂内存态」被写操作落库
        if not state:
            self._rooms = []
            return False
        if state:
            self._rooms = list(state.get("rooms") or [])
            # 不加载出厂演示房间（2026-12-01）：room_ramen / room_mission /
            # room_school 是早期出厂演示房间，可能随历史迁移留在账本，
            # 之后每次 restore 都被当成合法状态原样读回来（用户看到的就是它们）。
            # 在 restore 入口按 id 过滤：用户新建房间的 id 一律是
            # room_mock_<毫秒时间戳>，永不撞车；只过滤内存态、**不动账本数据**。
            factory_ids = {str(r.get("room_id") or "") for r in ROOMS}
            kept = [
                r for r in self._rooms
                if str(r.get("room_id") or "") not in factory_ids
            ]
            if len(kept) != len(self._rooms):
                gone = [
                    str(r.get("name") or r.get("room_id") or "（未命名）")
                    for r in self._rooms
                    if str(r.get("room_id") or "") in factory_ids
                ]
                _log.info(
                    "[聊天室] 忽略 %d 个出厂演示房间（账本数据未动）：%s",
                    len(gone), "、".join(gone),
                )
                self._rooms = kept
            self._members = {str(m.get("member_id")): dict(m) for m in (state.get("members") or [])}
            self._member_baseline = set(self._members.keys())
            # ⚠️ 账号迁移（2026-11-27）：旧代码建的自建角色（如「井野」）没写
            #    platform/account，已持久化在账本里 ⇒ 重载后依然坏，发言报
            #    「平台身份缺失」。恢复时按 member_id 补账号（稳定，不裂名片），
            #    并回写账本，让所有实例都拿到同一份修复。
            fixed = False
            for mid, member in self._members.items():
                if member.get("kind") == "user_role" and not str(member.get("account") or "").strip():
                    member["platform"] = DEFAULT_PLATFORM
                    member["account"] = account_of(mid)
                    fixed = True
            self._my_role_order = list(state.get("my_role_order") or [])
            self._peer_order = list(state.get("peer_order") or [])
            self._peer_order_custom = bool(state.get("peer_order_custom"))
            # 「最近使用的角色」存在 meta 表（save_state 碰不到它）
            self._last_used_role = str(
                await self._alread(ledger.get_meta, "last_used_role") or ""
            )
            if fixed:
                await self.persist_state()   # 回写账本，修一次永久生效
                _log.info("[聊天室] 已为 %s 个旧自建角色补齐平台身份", sum(
                    1 for m in self._members.values()
                    if m.get("kind") == "user_role" and str(m.get("account") or "").startswith("user.custom")
                ))
            # 禁言状态挂到房间上（前端据此显示禁言态）；禁言本体在账本里，
            # 不进 room 表（save_state 只写固定字段）。
            await self._apply_mutes_to_rooms()
            return True
        # ⚠️ 第一次写账本（迁移）必须在「按真实名单清理完假 Bot」**之后**做
        #    —— 否则账本里会存下一份带假 Bot 的出厂数据。
        # ⚠️⚠️ **写账本必须挪到线程里**：SQLite 写是**同步**的，跨进程抢锁时
        #    会**阻塞插件的事件循环** ⇒ 宿主调不动插件的组件接口 ⇒
        #    页面的查询全部超时（实测：bootstrap / errors / timeline 全挂，
        #    宿主日志同时出现「Runner 健康检查失败」）。
        await self.persist_state()
        return False

    async def persist_state(self) -> bool:
        """把当前房间/群员/名单写回账本。

        ⚠️ **写操作挪到线程里**（同步 SQLite 写跨进程抢锁会阻塞事件循环）。
        ★ 2027-01-02 群聊体检 G-07：失败不再静默吞掉 —— 记日志并返回 False，
        由 api._svc_call 把「保存失败」写进结果 warnings 提示用户。
        """
        # 2026-12-01：写隔离统一交给账本的 readonly 开关（写事务提交时回滚），
        import asyncio as _asyncio
        ledger = self._ledger()
        if ledger is None:
            return True
        try:
            await ledger.run(
                ledger.save_state,
                {
                    "rooms": self._rooms,
                    "members": list(self._members.values()),
                    "my_role_order": self._my_role_order,
                    "peer_order": self._peer_order,
                    "peer_order_custom": self._peer_order_custom,
                },
                set(self.live_bot_ids()),  # 已删 Bot 不许被陈旧内存态写回
                set(self._member_baseline) if self._member_baseline is not None else None,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室] 保存状态失败（改动只在内存，重载后可能丢失）：%r", exc)
            return False

    async def refresh_before_write(self) -> None:
        """★ 2026-12-06 方案 A「写前先刷新」：要动内存并落盘之前，先对齐账本。

        **为什么**：落盘是**整份覆盖**（``save_state`` 先清表、再按内存整张插回）。
        本进程的内存只是账本的一份缓存 —— 别的进程刚做的改动（把某个 Bot 移出
        房间、新建「我的角色」）如果还没进本进程缓存，本进程一落盘就把它们**盖掉**：
        群员复活、别的进程新建的角色消失。房间删除有墓碑挡着，群员和角色没有。

        动手前先读一遍账本 ⇒ 落盘内容 = 账本最新 + 本次改动 ⇒ 不会覆盖别人。

        ⚠️ 读失败**抛异常**、内存不动（见 ``restore_state(strict=True)``）——
        调用方必须中止本次操作，不许接着写。
        ⚠️ 此处直接读真账本并刷新内存态：
        """
        await self.restore_state(strict=True)

    # ---- 真实名单（real 模式）-------------------------------------------

    async def shell_stop_turn(
        self,
        room_id: str = "",
        peer_member_id: str = "",
        my_member_id: str = "",
    ) -> Dict[str, Any]:
        """**用户叫停这一轮**（页面「停止本轮」按钮）。

        ⚠️ 2026-12-07 用户拍板：「插件不替用户做主」——
        慢模型不再有「等太久了就放弃、让下一个 Bot 先开口」的保险丝，
        等待权在用户手里 ⇒ **「停止本轮」必须真的能解开这个等待**。
        以前这个按钮只是前端的 UI 复位，后端什么都没取消 ⇒ 已递出去、
        正等回话的那条一直悬着 ⇒ 用户以为叫停了，其实这一轮还在跑。

        ⇒ 这里把该房间（群聊）/ 该对私聊的**在途投递**标成取消：
        波次门控立刻放行、后面的波次不再递、这一轮当场收口。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": True, "cancelled": 0}
        target = str(room_id or "")
        if not target and peer_member_id and my_member_id:
            target = f"private_{peer_member_id}_{my_member_id}"
        if not target:
            return {"ok": True, "cancelled": 0}
        try:
            cancelled = await self._alwrite(ledger.cancel_deliveries, target)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室] 叫停本轮失败（room=%s）：%r", target[:24], exc)
            return {"ok": False, "cancelled": 0, "error": f"叫停本轮失败：{exc}"}
        # ★ 2026-12-28「停止本轮 = 真停」：不只改账本，还给宿主发送闸门打标记 ——
        #   宿主随后要发送的这一轮回复会在 send_service.before_send 被直接中止：
        #   不写 mai_messages、不触发人物事实/摘要写回（记忆与画像零污染）。
        try:
            armed = await self._arm_stop_gate(
                target, peer_member_id=peer_member_id, my_member_id=my_member_id,
            )
            if armed:
                _log.info(
                    "[聊天室] 已设停止闸门（room=%s，会话 %d 个）：本轮宿主回复发送前拦截",
                    target[:24], armed,
                )
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室] 设置停止闸门失败（room=%s）：%r", target[:24], exc)
        _log.info(
            "[聊天室] 用户叫停本轮（room=%s）：取消在途投递 %s 条",
            target[:24], cancelled,
        )
        return {"ok": True, "cancelled": int(cancelled or 0)}

    async def _arm_stop_gate(
        self, target: str, peer_member_id: str = "", my_member_id: str = "",
    ) -> int:
        """给「停止本轮」对应的聊天室会话写宿主发送闸门（账本 meta + 本进程内存）。

        群聊 ⇒ 该房间虚拟群的会话；私聊 ⇒ **我的角色（用户侧）**的私聊会话。
        闸门带 room_id 与停止时刻：该房间一有**新投递**（用户又发消息）即自动作废，
        另加 300 秒 TTL 兜底 —— 绝不会误拦下一轮正常回复。
        ★ N-17（2027-01-01 体检）：私聊会话 id = md5(webui_<我的角色account>_private)
        （与 `_real_submit_narrator_private` 的 speaker_account 同口径）；旧实现拿
        peer_member_id（对方 Bot）的 account 去算 ⇒ 停止闸门写到另一个不存在的会话上，
        before_send 永远命不中 ⇒ 私聊点「停止本轮」实际拦不住宿主回复。
        """
        ledger = self._ledger()
        if ledger is None:
            return 0
        target = str(target or "")
        sids: List[str] = []
        if target.startswith("private_"):
            mine = str(my_member_id or "").strip()
            peer = str(peer_member_id or "").strip()
            account = ""
            if mine or peer:
                members = await self._alread(ledger.list_members) or []
                by_id = {
                    str(m.get("member_id") or ""): str(m.get("account") or "").strip()
                    for m in members if isinstance(m, dict)
                }
                # 私有会话的实际 session_id 由「我的角色（用户侧）」账号算出；
                # 仅在 my_member_id 缺失/没账号时才退回 peer（兼容旧调用）。
                account = by_id.get(mine, "") or by_id.get(peer, "")
            if account:
                sids.append(session_id_for_private(account))
        else:
            group_id = ""
            rooms = await self._alread(ledger.list_rooms) or []
            for r in rooms:
                if isinstance(r, dict) and str(r.get("room_id") or "") == target:
                    group_id = str(r.get("group_id") or "")
                    break
            if not group_id:
                group_id = virtual_group_id(target)
            sids.append(session_id_for_group(group_id))
        if not sids:
            return 0
        # ★ N-18（2027-01-01 体检）：停止本轮 = 真停 —— 取消该会话在途的生图任务，
        #   防止已启动的媒体任务继续调用生图/发图/写回造型。
        try:
            _by_sess = getattr(self._plugin, "_chatroom_media_tasks_by_session", None)
            if isinstance(_by_sess, dict):
                for _sid in sids:
                    for _t in list(_by_sess.get(_sid) or ()):
                        if not _t.done():
                            _t.cancel()
        except Exception as exc:  # noqa: BLE001
            _log.debug("[聊天室] 取消停止会话的在途生图任务失败：%r", exc)
        now = time.time()
        wall_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        # ★ N-04（2026-12-31）：记下该房间当前最大投递序号水位；之后有 seq 更大的新投递
        #   即作废闸门（同秒新投递也能识别，不再靠秒级时间串比较）。
        try:
            after_seq = int(await self._alread(ledger.max_delivery_seq, target) or 0)
        except Exception:  # noqa: BLE001
            after_seq = 0
        payload = json.dumps(
            {
                "wall": now,
                "wall_str": wall_str,
                "room_id": target,
                "after_seq": after_seq,
                "ttl": STOP_GATE_TTL,
            },
            ensure_ascii=False,
        )
        armed = 0
        for sid in sids:
            await self._alwrite(ledger.set_meta, STOP_GATE_PREFIX + sid, payload)
            armed += 1
        if armed:
            try:
                plugin = self._plugin
                cache = getattr(plugin, "_chatroom_stop_gates", None)
                if not isinstance(cache, dict):
                    cache = {}
                    setattr(plugin, "_chatroom_stop_gates", cache)
                for sid in sids:
                    cache[sid] = {
                        "wall": now, "wall_str": wall_str, "room_id": target,
                        "after_seq": after_seq, "ttl": STOP_GATE_TTL,
                    }
            except Exception as exc:  # noqa: BLE001
                _log.debug("[聊天室] 写本进程停止闸门缓存失败：%r", exc)
        return armed

    async def refresh_stop_gates(self) -> Dict[str, Dict[str, Any]]:
        """每秒刷新停止闸门：清理过期 / 已有新投递的，返回仍生效的 ``{session_id: gate}``。

        两个 Bot 进程各自跑自己的后台回读循环并共享同一账本 ⇒ 停在那只 Bot 页面上的
        「停止本轮」也能拦到另一只 Bot 进程里正要发出的回复。
        """
        ledger = self._ledger()
        if ledger is None:
            return {}
        raw = await self._alread(ledger.list_meta_prefix, STOP_GATE_PREFIX)
        active: Dict[str, Dict[str, Any]] = {}
        if not isinstance(raw, dict):
            return active
        now = time.time()
        for key, val in raw.items():
            if not val:
                continue
            try:
                gate = json.loads(str(val))
            except Exception:
                gate = None
            drop = not isinstance(gate, dict)
            sid = str(key)[len(STOP_GATE_PREFIX):]
            if not drop:
                try:
                    wall = float(gate.get("wall") or 0.0)
                except (TypeError, ValueError):
                    wall = 0.0
                try:
                    ttl = float(gate.get("ttl") or STOP_GATE_TTL)
                except (TypeError, ValueError):
                    ttl = STOP_GATE_TTL
                room_id = str(gate.get("room_id") or "")
                wall_str = str(gate.get("wall_str") or "")
                after_seq = gate.get("after_seq")
                if wall <= 0 or now - wall > ttl:
                    drop = True
                elif room_id:
                    try:
                        fresh = await self._alread(
                            ledger.has_delivery_after, room_id, wall_str, after_seq
                        )
                    except Exception:  # noqa: BLE001
                        fresh = True
                    if fresh is None or fresh:
                        drop = True
            if drop:
                try:
                    await self._alwrite(ledger.set_meta, key, "")
                except Exception:  # noqa: BLE001
                    pass
                continue
            active[sid] = gate
        return active

    async def shell_clear_active_turn(self, turn_id: str = "") -> Dict[str, Any]:
        """清掉「进行中轮次」快照（前端本轮结束 / 手动停止时调）。

        ⚠️ 只在快照的 turn_id 与请求一致时才清 —— 防止上一轮的迟到清理
        把新一轮刚写的快照误删。传空串则无条件清（兜底）。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": True}
        try:
            import json as _json
            raw = str(await self._alwrite(ledger.get_meta, "active_turn") or "")
            if turn_id and raw:
                snap = _json.loads(raw)
                if str(snap.get("turn_id") or "") != str(turn_id):
                    return {"ok": True}     # 新一轮已顶上 ⇒ 不动
            await self._alwrite(ledger.set_meta, "active_turn", "")
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            # ★ F-16：写失败必须如实回给前端，不能再吞成 ok=True。
            _log.warning("[聊天室] 清进行中轮次快照失败：%r", exc)
            return {"ok": False, "error": f"清进行中轮次失败：{exc}"}

    async def _next_turn_seed(self) -> int:
        """取下一轮的 seed —— **counter 存账本 meta，跨插件重载不重置**。

        ⚠️ 为什么必须持久化（2026-11-27 实测 bug）：``self._turn_counter`` 是
        内存态，宿主改 .py 就重载插件 ⇒ counter 归零到初值 2 ⇒
        ``next_seed(2, 1)`` 每轮都算出同一个 seed（实测连续 4 轮 128486）
        ⇒ 阵型/5% 掷骰全被钉死，「随机」名存实亡。
        ⇒ 改为每次从 meta 读、自增后写回（WAL + 短事务，开销可忽略）。

        ⚠️ 返回 ``(seed, counter)``，调用方还能拿 counter 做 beat_seq。
        """
        ledger = self._ledger()
        counter = self._turn_counter
        if ledger is not None:
            try:
                # F-36：这里必须用严格读；_alread 会把异常吞成 None，
                # 让下面的 except 成为死代码（同 F-16 教训）。
                raw = str(await ledger.run(ledger.get_meta, "turn_counter") or "")
                if raw.strip().isdigit():
                    counter = int(raw)
                else:
                    # ⚠️ 首次使用（老账本没有这个键）：用** epoch 秒**起头，
                    #    绝不能从 2 开始 —— 那会算出跟历史轮次一样的 seed
                    #    （连续几轮 128486 就是这么来的）。epoch 单调增长，
                    #    跨重载/跨版本都不会撞车。
                    counter = max(self._turn_counter, int(time.time()))
            except Exception as exc:  # noqa: BLE001
                # F-36：读失败不能只 pass —— 那会退回内存 counter 再次产出
                # 同一个 seed（历史事故：连续 4 轮 128486）。混入毫秒时间兜底。
                _log.warning("[聊天室] 读轮次 seed 计数失败，改用毫秒时间兜底：%r", exc)
                counter = max(counter, int(time.time() * 1000))
        counter += 1
        self._turn_counter = counter        # 内存也同步（账本暂时不可用时接着用）
        if ledger is not None:
            try:
                await self._alwrite(ledger.set_meta, "turn_counter", str(counter))
            except Exception as exc:  # noqa: BLE001
                # ★ F-16/F-36：seed 写回失败必须留痕，否则又回到「随机被钉死」。
                _log.warning("[聊天室] 写轮次 seed 计数失败：%r", exc)
        room_count = len(self._rooms)
        return formation.next_seed(counter, room_count)

    async def _set_active_turn(
        self, turn_id: str, room_id: str, label: str,
        expected_bots: Optional[List[str]] = None, segment_id: str = "",
        wave_count: int = 1,
    ) -> None:
        """记下「正在进行的轮次」快照（状态条跨 iframe 重建恢复用）。

        ⚠️ 为什么用账本 meta：插件页是 sandbox iframe（opaque origin），
        localStorage 不可用；宿主切走插件页再回来会**重建 iframe**
        （实测探针消失）⇒ 前端 state 全丢。只有账本能跨这个存活。
        ⚠️ expected_bots/segment_id（2026-11-27）：恢复路径的收尾判定要用——
        否则重载页面后「任意一条 reply 就算本轮结束」，把还没开口的 Bot 误判掉。
        """
        ledger = self._ledger()
        if ledger is None:
            return
        try:
            import json as _json
            await self._alwrite(
                ledger.set_meta,
                "active_turn",
                _json.dumps({
                    "turn_id": turn_id,
                    "room_id": room_id,
                    "label": label,
                    "started_ms": int(time.time() * 1000),
                    "expected_bots": [str(x) for x in (expected_bots or [])],
                    "segment_id": str(segment_id or ""),
                    # 2026-12-21：波数（波内共用、波外累加；恢复轮 deadline 据此算）
                    "wave_count": max(1, int(wave_count or 1)),
                }, ensure_ascii=False),
            )
        except Exception as exc:  # noqa: BLE001
            # ★ F-16：写快照失败至少要有日志，不能静默丢掉恢复依据。
            _log.warning("[聊天室] 写进行中轮次快照失败：%r", exc)

    async def _active_turn_snapshot(self) -> Dict[str, Any]:
        """读回进行中的轮次快照。**只在它真的还在途、且没过期时**返回。

        ⚠️ 轮次结束后不清 meta（前端结束/停止时会调 action 清）——
        这里再按「在途 + 5 分钟过期」双判据兜底，
        防止遗留快照在重载后冒出一个早已结束的「已等待」。
        """
        ledger = self._ledger()
        if ledger is None:
            return {}
        try:
            import json as _json
            raw = str(await self._alread(ledger.get_meta, "active_turn") or "")
            if not raw:
                return {}
            snap = _json.loads(raw)
            if not isinstance(snap, dict):
                return {}
            turn_id = str(snap.get("turn_id") or "")
            if not turn_id:
                return {}
            inflight = bool(await self._alread(ledger.active_turn_inflight, turn_id))
            if not inflight:
                return {}
            started = float(snap.get("started_ms") or 0)
            # 2026-12-21：过期判据按「波数 × 单 Bot 上限」放宽（波内共用、波外累加）。
            # 旧版写死 5 分钟会把三波 540s 的轮次在 300s 误判过期 ⇒ iframe 重建后
            # 恢复不出「等待中」。留 2 倍余量给迟到回复补采，最少仍是 5 分钟。
            wave_count = max(1, int(snap.get("wave_count") or 1))
            try:
                per_bot_sec = int(
                    getattr(self._plugin, "_chatroom_bot_reply_timeout_seconds", 180) or 180
                )
            except (TypeError, ValueError):
                per_bot_sec = 180
            expire_ms = max(5 * 60 * 1000, wave_count * per_bot_sec * 2 * 1000)
            if started <= 0 or (time.time() * 1000 - started) > expire_ms:
                return {}
            return {
                "turn_id": turn_id,
                "room_id": str(snap.get("room_id") or ""),
                "label": str(snap.get("label") or "等待接话"),
                "started_ms": started,
                "expected_bots": [str(x) for x in (snap.get("expected_bots") or [])],
                "segment_id": str(snap.get("segment_id") or ""),
                "wave_count": wave_count,
            }
        except Exception:  # noqa: BLE001
            return {}

    async def _inflight_turns_by_flow(self, strict: bool = False) -> List[Dict[str, Any]]:
        """按**聊天流**返回还没收口的轮次（「停止本轮」跨刷新/重启恢复用）。

        ★ 2026-12-10 用户拍板：等待权永远在用户手里 ⇒ 只要账本里这轮还有
        在途单，页面就必须能在**对应那个窗口**看到「停止本轮」，不论切房间、
        切对象、刷新还是重启。旧的单条 `active_turn` 快照有三个洞：
          ① 5 分钟过期 ⇒ 慢回复/卡单超时后按钮消失；
          ② 只在群聊调度路径写 ⇒ 私聊根本没有快照；
          ③ 单条 ⇒ 多个房间同时在途只能记住一个。
        这里直接以**账本在途单为准**（pending + delivered），按 room_id 分组，
        不限时间、群聊私聊都收，给前端自己按房间/私聊对恢复。

        不新增 ledger 方法：复用 `pending_collect_targets`（delivered）与
        `pending_deliveries`（pending）。两者都只认本 Bot、排除 peer.* 单。

        F-20：页面展示默认宽松（读失败按空）；发起「替我想」这类互斥判定
        必须 ``strict=True``，账本读失败要抛异常，调用方 fail-closed。
        """
        ledger = self._ledger()
        if ledger is None:
            if strict:
                raise RuntimeError("账本未就绪，无法确认在途轮次")
            return []
        bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if not bot_id:
            if strict:
                raise RuntimeError("当前 Bot 未识别，无法确认在途轮次")
            return []
        if strict:
            if not hasattr(ledger, "run"):
                raise RuntimeError("账本读接口不可用")
            delivered = await ledger.run(ledger.pending_collect_targets, bot_id) or []
            pending = await ledger.run(ledger.pending_deliveries, bot_id, 200) or []
            private_flows: list[dict[str, Any]] = []
        else:
            try:
                delivered = await self._alread(ledger.pending_collect_targets, bot_id) or []
                pending = await self._alread(ledger.pending_deliveries, bot_id, 200) or []
                # ★ 2026-12-16：私聊投递的目标是**对方 Bot**，光看本 Bot
                #   会漏掉中控页面自己发出的私聊在途 ⇒ 重建后等待态消失。
                private_flows = await self._alread(
                    ledger.private_inflight_flows, 200
                ) or []
            except Exception:  # noqa: BLE001
                return []
        grouped: Dict[str, Dict[str, Any]] = {}
        seen: set[str] = set()
        exempt = tuple(_INFLIGHT_EXEMPT_RES or ())
        for row in list(delivered) + list(pending) + list(private_flows):
            did = str(row.get("delivery_id") or "")
            if did and did in seen:
                continue
            if did:
                seen.add(did)
            # ★ 2027-01-02 群聊体检 G-02/G-06：只读单（先看/看全/补投/旁听）不是在途轮，
            #   不能把房间永久当成「还在等回复」，也不能盖掉真实台词单的 turn_id。
            if did and any(rx.search(did) for rx in exempt):
                continue
            room = str(row.get("room_id") or "")
            if not room:
                continue
            if not room.startswith("private_") and not str(row.get("turn_id") or ""):
                continue
            cur = grouped.get(room)
            if cur is None:
                cur = {
                    "room_id": room,
                    "turn_id": str(row.get("turn_id") or ""),
                    "segment_id": str(row.get("segment_id") or ""),
                    "label": "等待接话",
                    "created_at": str(row.get("created_at") or ""),
                    "count": 0,
                }
                # 私聊流带上 peer/my —— 页面重载后默认角色未必是这张单的角色，
                # 光靠 room_id 尾部切会认错对，这里由后端给准值。
                if room.startswith("private_"):
                    mine = str(row.get("sender_member_id") or "")
                    prefix = "private_"
                    tail = "_" + mine if mine else ""
                    if mine and room.startswith(prefix) and room.endswith(tail) and len(room) > len(prefix) + len(tail):
                        cur["peer_member_id"] = room[len(prefix):-len(tail)]
                    cur["my_member_id"] = mine
                grouped[room] = cur
            cur["count"] += 1
        # ★ 2027-01-02 群聊体检 G-06：恢复轮补齐 expected_bots / wave_count，
        #   前端 resumeRealBeat 不再因缺 expected 而把「第一个 Bot 回复」误判收尾。
        for cur in grouped.values():
            room = str(cur.get("room_id") or "")
            if room.startswith("private_"):
                continue
            tid = str(cur.get("turn_id") or "")
            if not tid:
                continue
            turn = await self._alread(ledger.get_turn, tid)
            plan = (turn or {}).get("plan") if isinstance(turn, dict) else {}
            if not isinstance(plan, dict):
                plan = {}
            speakers = []
            try:
                speakers = [str(x) for x in (plan.get("speakers") or []) if str(x)]
            except Exception:  # noqa: BLE001
                speakers = []
            waves_raw = plan.get("waves")
            waves = waves_raw if isinstance(waves_raw, list) else []
            try:
                wave_count = max(1, sum(1 for w in waves if w))
            except Exception:  # noqa: BLE001
                wave_count = 1
            if speakers:
                cur["expected_bots"] = speakers
            cur["wave_count"] = wave_count
        return list(grouped.values())

    async def _alread(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        """**异步读账本**（把同步的 SQLite 读挪到线程里）。

        ⚠️⚠️ **为什么连读也要挪**：WAL 模式下，读一个**正在被别的进程写**的库
        要拿 shm 锁 ⇒ 同步读会**阻塞插件的事件循环** ⇒ 宿主调不动插件的组件接口
        ⇒ 页面的查询全部超时（实测：bootstrap / errors / timeline 全挂，
        宿主同时报「Runner 健康检查失败」）。
        ⚠️ 只挪**读**不够，写同理（已在 persist_state / collector 里挪了）。
        """
        ledger = self._ledger()
        try:
            if ledger is not None and hasattr(ledger, "run"):
                return await ledger.run(func, *args, **kwargs)
            import asyncio as _asyncio
            import functools as _functools
            return await _asyncio.to_thread(_functools.partial(func, *args, **kwargs))
        except Exception:  # noqa: BLE001
            return None

    async def _alwrite(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        """**严格账本调用**：失败抛异常，不给写路径「假成功」的机会。

        F-16：写操作（取消在途、清 active_turn 等）若继续走 :meth:`_alread`，
        异常会被吞成 None ⇒ 外层 catch 是死代码 ⇒ 页面说「已取消 N 条」而
        账本一个字节没改。读路径继续用宽松版，这里只给写路径收口。
        """
        ledger = self._ledger()
        if ledger is None or not hasattr(ledger, "run"):
            raise RuntimeError("账本未就绪")
        return await ledger.run(func, *args, **kwargs)

    def _workspace(self):
        """工作区根（从插件实例拿；拿不到就返回 None）。"""
        return getattr(self._plugin, "_chatroom_workspace", None)

    def _ledger(self):
        """共享账本（从插件实例拿）。"""
        return getattr(self._plugin, "_chatroom_ledger", None)

    async def _real_roster(self) -> List[Dict[str, Any]]:
        """真实受管 Bot 名单 = registry（名单层）+ 账本里各实例自报的状态。

        ⚠️ 读不到工作区或账本就返回空列表，
        **不抛异常**（聊天室的毛病不该把页面搞崩）。
        ⚠️ 账本读走线程（同步读会阻塞事件循环 ⇒ 宿主调不动组件接口）。
        """
        workspace = self._workspace()
        ledger = self._ledger()
        if workspace is None or ledger is None:
            return []
        try:
            bots = read_bots(workspace)
        except Exception:  # noqa: BLE001
            return []
        statuses = await self._alread(ledger.list_bot_status) or []
        roster = build_roster(bots, statuses)
        return roster

    async def _real_managed_bot_list(self) -> List[Dict[str, Any]]:
        """真实模式下的「受管 Bot 列表」。

        每一项都带**四态**（ready / gateway_off / stopped / style_unfixed）——
        页面把状态放在**头像悬停提示**里（不占列）。
        """
        items: List[Dict[str, Any]] = []
        pool = self._member_map()
        for entry in await self._real_roster():
            # ⚠️ **按 bot_id 找成员，不能按派生的 id 找** ——
            #    `_sync_real_members` 匹配到已有成员时**保留原来的 member_id**
            #    （比如壳阶段的 bot_hinata 就还是 bot_hinata），
            #    按 `bot_<bot_id>` 查会查不到 ⇒ peer_name 退化成实例名。
            member = next(
                (
                    item
                    for item in pool.values()
                    if item.get("kind") == "bot"
                    and str(item.get("bot_id") or "") == str(entry["bot_id"])
                ),
                None,
            )
            member_id = member["member_id"] if member else f"bot_{entry['bot_id']}"
            # 2026-12-12 傀儡 Bot：已剪切进「我的角色」窗口的 Bot，不再出现在
            # 「麦麦Bot」窗口。只是显示归属变化，宿主里的 Bot 本体/config 都不动。
            if member and member.get("puppet"):
                continue
            # ⚠️ 名字也要用**解析后**的（bot_config.toml 的 nickname），
            #    而不是内存副本里的旧值 —— 否则改名后 peer_name 永久是旧名。
            profile = await self._load_bot_profile(entry["bot_id"])
            peer_name = (
                (profile or {}).get("display_name")
                or (member or {}).get("display_name")
                or entry["bot_name"]
            )
            items.append(
                {
                    "bot_id": entry["bot_id"],
                    "bot_name": entry["bot_name"],
                    "peer_member_id": member_id,
                    "peer_name": peer_name,
                    "status": entry["status"],
                    "status_label": entry["status_label"],
                    "selectable": entry["selectable"],
                    "detail": entry["detail"],
                    "added": member_id in self._peer_order,
                }
            )
        return items

    def _room_by_id(self, room_id: str) -> Optional[Dict[str, Any]]:
        return next((room for room in self._rooms if room["room_id"] == room_id), None)

    def _my_role_list(self) -> List[Dict[str, Any]]:
        """「我的角色」列表（有序）。

        2026-12-12 傀儡 Bot：除了自建的 user_role，还纳入带 ``puppet=True`` 的
        Bot 成员 —— 这是把麦麦 Bot「剪切」进本窗口的实现：Bot 本体（kind/bot_id/
        人设/头像/记忆）一律不动，只加一个标记让它在「我的角色」窗口显示。
        """
        pool = self._member_map()
        ordered: List[Dict[str, Any]] = []
        seen = set()
        for member_id in self._my_role_order:
            member = pool.get(member_id)
            if member and member.get("kind") == "user_role":
                ordered.append(member)
                seen.add(member_id)
        # 没进顺序表的自建角色，追加到末尾（不至于丢）
        for member in pool.values():
            if member.get("kind") == "user_role" and member["member_id"] not in seen:
                ordered.append(member)
                seen.add(member["member_id"])
        # 傀儡 Bot：本体是 Bot，因 puppet 标记出现在「我的角色」窗口（排在自建角色之后）
        for member in pool.values():
            if (member.get("puppet") and member.get("kind") == "bot"
                    and member["member_id"] not in seen):
                ordered.append(member)
                seen.add(member["member_id"])
        return ordered

    async def _bot_avatar_from_disk(self, workspace: Any, directory: str, bot_id: str) -> str:
        """从该 Bot 自己的工作目录读头像原图 → 缩图 data URI（按 mtime 缓存）。

        账本里的 `bot_status.avatar` 是各实例自报的，换头像后要等心跳才更新；
        中控能读共享工作区 ⇒ 直接读原图才是最新的。2.5MB 原图走线程解压，
        并按 (path, mtime_ns, size) 缓存，8s 轮询不会反复解同一张图。
        """
        import asyncio as _asyncio

        root = bot_working_dir(workspace, directory)
        sig = None
        try:
            found = botavatar.find_bot_avatar_path(root)
            if found is not None:
                st = found.stat()
                sig = (str(found), st.st_mtime_ns, st.st_size)
        except Exception as exc:  # noqa: BLE001
            _log.debug("[聊天室] 头像文件签名失败（%s）：%r", bot_id, exc)
        cached = self._avatar_disk_cache.get(bot_id)
        if cached is not None and cached[0] == sig:
            return cached[1]
        if sig is None:
            self._avatar_disk_cache[bot_id] = (None, "")
            return ""
        try:
            uri = await _asyncio.to_thread(botavatar.load_bot_avatar, root) or ""
        except Exception as exc:  # noqa: BLE001
            _log.debug("[聊天室] 头像磁盘读取失败（%s）：%r", bot_id, exc)
            uri = ""
        self._avatar_disk_cache[bot_id] = (sig, uri)
        return uri

    async def _load_bot_profile(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """从 Bot 自己的配置里读显示名 / 头像 / 人格标签。

        - **两种模式**（2026-12-01 起）：读该 Bot 自己的 ``config/bot_config.toml`` ——
          ``[bot].nickname`` 是它自称的名字（麦麦一号那边是「日向雏田」，
          这才是聊天室该显示的**角色名**，不是实例名「麦麦一号」），
          ``[personality].personality`` 是人格描述。
        - 读不到配置就返回 None，调用方回落到候选池兜底值。

        ⚠️ 02 文档 8.1 的边界表把「各 Bot 的人格 / 显示名 / 头像」列在**只读**里 ⇒
        读它没问题，**写**才是越界。

        返回值形状（约定）：``{"display_name": str, "avatar": str, "persona_label": str}``，
        字段可以缺；返回 None 表示「读不到，用兜底值」。
        """
        workspace = self._workspace()
        if workspace is None:
            return None
        _roster = await self._real_roster()
        entry = next((e for e in _roster if e["bot_id"] == bot_id), None)
        if entry is None:
            return None
        try:
            cfg = read_bot_config(workspace, entry["directory"])
        except Exception:  # noqa: BLE001
            return None
        if not cfg:
            return None
        profile: Dict[str, Any] = {}
        if cfg.get("nickname"):
            profile["display_name"] = str(cfg["nickname"])
        persona = str(cfg.get("personality") or "")
        if persona:
            profile["persona_label"] = persona[:24]
        # ⚠️ Bot 头像（2026-11-28）：各实例自报进共享账本的 bot_status.avatar。
        #    这里从账本读**所有 Bot** 的头像（本实例读不到别的实例磁盘文件），
        #    id 对不上就是没有头像 ⇒ _resolve_member 保留兜底 emoji。
        ledger = self._ledger()
        if ledger is not None:
            try:
                status = await self._alread(ledger.get_bot_status, bot_id)
                if status and status.get("avatar"):
                    profile["avatar"] = str(status["avatar"])
            except Exception:  # noqa: BLE001
                pass
        # ⚠️ 2026-11-30：账本自报会滞后 ⇒ 以**该 Bot 工作目录里的原图**为准。
        #    这样页面重载、手动刷新、8s 轮询都能立即看到新上传的头像。
        disk_avatar = await self._bot_avatar_from_disk(workspace, entry["directory"], bot_id)
        if disk_avatar:
            profile["avatar"] = disk_avatar
        return profile or None

    async def _resolve_member(self, member: Dict[str, Any]) -> Dict[str, Any]:
        """Bot 群员的显示名 / 头像 / 人格标签优先从它自己的配置里读。

        我方角色（user_role）没有「自己的配置」，名字和头像都由用户临场发挥。
        """
        resolved = dict(member)
        if member.get("kind") != "bot" or not member.get("bot_id"):
            return resolved
        profile = await self._load_bot_profile(member["bot_id"])
        if not profile:
            return resolved
        for key in ("display_name", "avatar", "persona_label"):
            if profile.get(key):
                resolved[key] = profile[key]
        return resolved

    async def _room_members(self, room: Dict[str, Any]) -> List[Dict[str, Any]]:
        """某个房间的群员（按候选池顺序）。"""
        pool = self._member_map()
        members = []
        for member_id in room.get("member_ids", []):
            member = pool.get(member_id)
            if member:
                members.append(await self._resolve_member(member))
        return sorted(members, key=lambda item: (item.get("kind") != "user_role", item.get("sort_order", 99)))

    async def _room_bot_members(self, room: Dict[str, Any]) -> List[Dict[str, Any]]:
        """某个房间里的麦麦 Bot（本轮接话的候选范围）。"""
        return [member for member in await self._room_members(room) if member["kind"] == "bot"]

    async def _room_bot_members_live(self, room: Dict[str, Any]) -> List[Dict[str, Any]]:
        """房间里**当前**的 Bot 成员（读共享账本实时成员表 ⇒ 跨进程正确）。

        ⚠️ **为什么不能只用内存名单**：``room.member_ids`` 只是**本进程缓存** ——
        别的进程把她移出房间后，本进程还留着 ⇒ 照旧给她投递 ⇒ 她的群聊记忆
        继续增长（用户实测撞到）。账本是共享真相源，读它才是"此刻谁在房里"。

        读不到账本 ⇒ 回退内存名单；读到了就**以账本为准**（它能否决陈旧内存态）。
        """
        room_id = str((room or {}).get("room_id") or "")
        ledger = self._ledger()
        if not room_id or ledger is None:
            return await self._room_bot_members(room)
        try:
            live_ids = await self._alread(ledger.list_room_member_ids, room_id)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][实时名单] 读账本失败（room=%s）：%r", room_id, exc)
            return await self._room_bot_members(room)
        if live_ids is None:
            return await self._room_bot_members(room)   # 房间不在账本里（罕见）⇒ 回退
        # 与本进程内存名单**取交集**：账本能**否决**内存（别的进程把她移出房间 ⇒
        # 立刻不投递），但不会引入本进程根本不认识的人（保持既有行为、不误伤）。
        mem_ids = {str(m or "") for m in (room.get("member_ids") or [])}
        live_ids = [mid for mid in live_ids if str(mid) in mem_ids]
        pool = self._member_map()
        out: List[Dict[str, Any]] = []
        for mid in live_ids:
            member = pool.get(str(mid))
            if not member:
                continue          # 本进程没登记这个成员（别的进程加的）⇒ 保守跳过
            if str(member.get("kind") or "") != "bot":
                continue
            out.append(await self._resolve_member(member))
        return out

    async def _room_bot_member_ids_live(self, room: Dict[str, Any]) -> List[str]:
        """房间里**当前**的 Bot member_id（实时名单；口径同 _room_bot_members_live）。"""
        room_id = str((room or {}).get("room_id") or "")
        ledger = self._ledger()
        if not room_id or ledger is None:
            return self._room_bot_member_ids(room)
        try:
            live_ids = await self._alread(ledger.list_room_member_ids, room_id)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][实时名单] 读账本失败（room=%s）：%r", room_id, exc)
            return self._room_bot_member_ids(room)
        if live_ids is None:
            return self._room_bot_member_ids(room)
        mem_ids = {str(m or "") for m in (room.get("member_ids") or [])}
        live_ids = [mid for mid in live_ids if str(mid) in mem_ids]
        pool = self._member_map()
        out: List[str] = []
        for mid in live_ids:
            member = pool.get(str(mid)) or {}
            if str(member.get("kind") or "") == "bot":
                out.append(str(mid))
        return out

    @staticmethod
    def _parse_script(script: str) -> List[Dict[str, str]]:
        """解析多行剧本：每行 ``角色：台词``。

        返回 [{speaker, line}]；无法解析的行会被标成 ``_invalid``，
        由页面负责提示用户，插件不静默丢弃。
        """
        parsed: List[Dict[str, str]] = []
        for raw_line in (script or "").splitlines():
            text = raw_line.strip()
            if not text:
                continue
            if "：" in text:
                speaker, _, content = text.partition("：")
            elif ":" in text:
                speaker, _, content = text.partition(":")
            else:
                parsed.append({"speaker": "", "line": text, "invalid": "1"})
                continue
            speaker = speaker.strip()
            content = content.strip()
            if not speaker:
                parsed.append({"speaker": "", "line": text, "invalid": "1"})
                continue
            parsed.append({"speaker": speaker, "line": content, "invalid": ""})
        return parsed


    async def shell_narrator_avatars(self) -> Dict[str, Any]:
        """读取插件目录 images/narrator 下的旁白头像，实时转 data URI。

        换掉目录里的图片后，页面自动重新拉取并替换头像，无需改代码或重打包。
        ``v`` 是文件签名（名字+大小+mtime），前端据此判断是否变化、避免无谓重绘。
        """
        avatars_dir = Path(__file__).resolve().parent.parent / "images" / "narrator"
        mime_by_ext = {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
        }
        entries: List[Any] = []
        try:
            if avatars_dir.is_dir():
                for entry in sorted(avatars_dir.iterdir(), key=lambda p: p.name):
                    if not (entry.is_file() and entry.suffix.lower() in mime_by_ext):
                        continue
                    try:
                        entries.append((entry, entry.stat()))
                    except OSError:
                        continue
        except OSError:
            entries = []
        # D-08：先算签名（纳秒 mtime，同秒换图也能识别），未变化直接回缓存，不再重复编码。
        sig = "|".join("%s:%d:%d" % (e.name, st.st_size, st.st_mtime_ns) for e, st in entries)
        cache = getattr(self, "_narrator_avatars_cache", None)
        if isinstance(cache, dict) and cache.get("v") == sig:
            return {"success": True, "avatars": cache["avatars"], "v": sig}
        # D-08：单文件 ≤256KB、原始总量 ≤300KB（base64 后约 400KB，低于宿主响应体积守卫）、最多 8 个。
        avatars: List[str] = []
        used = 0
        for entry, st in entries[:8]:
            if st.st_size <= 0 or st.st_size > 256 * 1024 or used + st.st_size > 300 * 1024:
                continue
            try:
                raw = entry.read_bytes()
                if not raw:
                    continue
                used += len(raw)
                avatars.append("data:%s;base64,%s" % (
                    mime_by_ext[entry.suffix.lower()], base64.b64encode(raw).decode("ascii")
                ))
            except OSError:
                continue
        self._narrator_avatars_cache = {"v": sig, "avatars": avatars}
        return {"success": True, "avatars": avatars, "v": sig}

    async def shell_bootstrap(self) -> Dict[str, Any]:
        """一次性拉取页面需要的全部初始数据。"""
        import logging as _lg
        import time as _tm
        _lg.getLogger("plugin.maiknock.webui_companion").info(
            "[聊天室] bootstrap 开始"
        )
        # ⚠️ **顺序要紧**（real 模式）：
        #    ① 先从账本恢复（重载不丢房间与群员）
        #    ② 再按真实名单同步 Bot 成员（清掉壳阶段的假 Bot、建真 Bot）
        #    ③ 最后写回账本（账本为空时，这一步就是「迁移」——
        #       写进去的是**清理后**的状态，不会把假 Bot 存进去）
        import logging as _lg
        import time as _tm
        _log = _lg.getLogger("plugin.maiknock.webui_companion")
        _t0 = _tm.time()
        await self.restore_state()
        _t1 = _tm.time()
        await self._sync_real_members()
        _t2 = _tm.time()
        # ⚠️ **bootstrap 是「读」路径，不再写账本**：每读一次就写一次 ⇒
        #    跨进程抢锁 ⇒ 阻塞插件事件循环 ⇒ 组件调用全超时（实测踩过）。
        #    状态由「用户改了东西」那条路径存（api 层的 _MUTATING 钩子）。
        _t3 = _tm.time()
        await self._refresh_peer_status()
        _t4 = _tm.time()
        _log.info(
            "[聊天室] bootstrap 分步耗时：restore=%.2fs sync=%.2fs persist=%.2fs refresh=%.2fs",
            _t1 - _t0, _t2 - _t1, _t3 - _t2, _t4 - _t3,
        )
        pool = []
        for member in self._member_pool():
            pool.append(await self._resolve_member(member))
        payload = {
            "version": CHATROOM_VERSION,
            "stage": "real",
            "notice": "正式模式：受管 Bot 名单与接入状态是真的；台词会真的递进各 Bot 的虚拟群，回复是麦麦真说的。",
            "member_pool": pool,
            "my_roles": self._my_role_list(),
            "peers": self._peer_list(),
            "managed_bots": await self._managed_bot_list(),
            "bot_voice_configured": await self._bot_voice_routes_status(),
            "bot_image_configured": await self._bot_image_routes_status(),
            "peer_order": list(self._peer_order),
            "peer_order_custom": self._peer_order_custom,
            "narrator": NARRATOR,
            # 「最近使用的角色」⇒ 私聊窗口默认选中它（无记录时前端选前排第一个）
            "last_used_role": str(getattr(self, "_last_used_role", "") or ""),
            # ⚠️ **进行中的轮次快照**（状态条跨 iframe 重建恢复）：
            #    宿主切走插件页再回来会重建 iframe ⇒ 前端 state 全丢。
            #    只在轮次仍在途、未过期时带回（否则空字典）。
            "active_turn": await self._active_turn_snapshot(),
            # ★ 2026-12-10：按聊天流隔离的在途轮次（「停止本轮」跨刷新/重启恢复）
            #    与 active_turn 并存：前者管状态条计时，这份管按钮可见性。
            "inflight_turns": await self._inflight_turns_by_flow(),
            "errors": await self._chatroom_errors(),
            "rooms": self._rooms,
            # ⚠️ **只带第一个房间的时间线** —— 全部房间的完整正文会撑爆宿主
            #    API 的 512 KiB 上限（实测报「JSON 超过 512 KiB」）。
            #    其余房间**切过去时再拉**（shell_timeline）。
            "timeline": await self._timeline_for_page(first_only=True),
            # ⚠️ **不带 private_threads**（私聊窗口的数据量大，改懒加载）
            "private_threads": [],
            # ★ 前端等待态按这个秒数收口，跟 [plugin].bot_reply_timeout_seconds 同源（私聊群聊共用）。
            "bot_reply_timeout_seconds": int(
                getattr(self._plugin, "_chatroom_bot_reply_timeout_seconds", 180) or 180
            ),
            "timing": {
                "named_seconds": DELAY_NAMED_SECONDS,
                "spontaneous_seconds": DELAY_SPONTANEOUS_SECONDS,
                "min_seconds": DELAY_MIN_SECONDS,
                "max_seconds": DELAY_MAX_SECONDS,
                "note": "实测参考：@点名 23s、无点名自发接话 51s、沉默观察 150s 超时。",
            },
        }
        self._log_payload_size(payload)
        return self._fit_budget(payload)

    # ---- 配置读取（真实数据源接上后，这里是唯一的入口）--------------

    async def _chatroom_cfg(self) -> Dict[str, Any]:
        """读插件配置的 [chatroom] 段。

        ⚠️ 读插件自己的配置**必须**用 `config.get_plugin` 能力；
        `ctx.config.get()` 读的是宿主全局主配置（插件陷阱 1）。

        ⚠️⚠️ **优先读插件的缓存，绝不在这里发 RPC**：
        bootstrap 是「宿主 → 插件」的调用，里面再发「插件 → 宿主」的
        `config.get_plugin` 就是**嵌套 RPC** ⇒ 实测直接把 bootstrap **卡到超时**
        （插件侧一行日志都没打出来，宿主报「插件调用超时」，超时上限 10 秒）。
        ⇒ 配置由插件在**加载时**读好放进 `plugin._chatroom_cfg_cache`，这里只读缓存。
        """
        plugin = self._plugin
        cached = getattr(plugin, "_chatroom_cfg_cache", None)
        if isinstance(cached, dict):
            return cached
        # 缓存没有（理论上不会）⇒ 退而求其次读一次完整配置（此时不在 RPC 路径上）
        getter = getattr(plugin, "_plugin_config", None)
        if getter is None:
            return {}
        try:
            raw = await getter()
        except Exception:  # noqa: BLE001
            return {}
        if not isinstance(raw, dict):
            return {}
        cfg = raw.get("chatroom")
        return cfg if isinstance(cfg, dict) else {}

    async def shell_rooms(self) -> Dict[str, Any]:
        """单独刷新房间列表用。"""
        return {"rooms": self._rooms}

    async def shell_my_roles(self) -> Dict[str, Any]:
        """「我的角色」= 我自己演的角色，全局一份、有顺序。"""
        return {"my_roles": self._my_role_list()}

    @staticmethod
    def _parse_voided_fold(text: str) -> Dict[str, List[str]]:
        """校验前端传来的置灰幕折叠状态。

        只收「流 key -> 段首幕 id 数组」，并把条数/长度卡死，
        避免前端 bug 或手抖把 meta 表写成一个无限膨胀的孤儿仓库。
        """
        out: Dict[str, List[str]] = {}
        if not text:
            return out
        try:
            raw = json.loads(text)
        except (ValueError, TypeError):
            return out
        if not isinstance(raw, dict):
            return out
        for key, val in raw.items():
            k = str(key)[:200]
            if not k or not isinstance(val, list):
                continue
            ids = [str(x)[:120] for x in val if isinstance(x, (str, int))][:200]
            if ids:
                out[k] = ids
            if len(out) >= 500:
                break
        return out

    async def shell_voided_fold_get(self) -> Dict[str, Any]:
        """读取「置灰幕折叠」状态（2026-12-04）。

        前端 iframe 沙箱禁 localStorage，折叠态落账本 meta，
        才能跨窗口切换 / 重启保留。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "folded": {}, "error": "共享账本没开，读不了折叠状态"}
        try:
            raw = ledger.get_meta(VOIDED_FOLD_KEY) or ""
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "folded": {}, "error": f"读折叠状态失败：{exc}"}
        return {"ok": True, "folded": self._parse_voided_fold(raw)}

    async def shell_voided_fold_save(self, state_json: str = "") -> Dict[str, Any]:
        """保存「置灰幕折叠」状态；``state_json`` = 页面序列化后的 JSON 字符串。"""
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，存不了折叠状态"}
        folded = self._parse_voided_fold(state_json)
        try:
            ledger.set_meta(VOIDED_FOLD_KEY, json.dumps(folded, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"写折叠状态失败：{exc}"}
        return {"ok": True, "folded": folded}

    async def shell_proactive_config_get(self) -> Dict[str, Any]:
        """读取「麦麦找你」聊天室私聊配置（总开关 + 配对白名单）。"""
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，读不了「麦麦找你」配置",
                    "config": default_proactive_config()}
        try:
            cfg = parse_proactive_config(ledger.get_meta(PROACTIVE_CONFIG_KEY))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"读「麦麦找你」配置失败：{exc}",
                    "config": default_proactive_config()}
        return {"ok": True, "config": cfg}

    async def shell_proactive_config_save(self, config_json: str = "") -> Dict[str, Any]:
        """保存「麦麦找你」聊天室私聊配置（总开关 + 配对白名单）。

        ``config_json`` = 页面序列化后的 JSON 字符串；服务端重新解析并做
        归一化（非法对/非法时段/越界数值都回落安全默认），再写进 meta 表。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，存不了「麦麦找你」配置"}
        cfg = parse_proactive_config(config_json or "")
        try:
            ledger.set_meta(PROACTIVE_CONFIG_KEY, serialize_proactive_config(cfg))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"写「麦麦找你」配置失败：{exc}"}
        return {"ok": True, "config": cfg}

    async def shell_sfx_enabled_get(self) -> Dict[str, Any]:
        """读插件配置窗口里的「启用页面音效」（默认开）。"""
        plugin = getattr(self, "_plugin", None)
        cfg = {}
        if plugin is not None:
            try:
                cfg = await plugin._plugin_config()
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 读取音效配置失败：%r", exc)
        section = cfg.get("plugin") if isinstance(cfg, dict) else {}
        return {"ok": True, "enabled": bool((section or {}).get("sfx_enabled", True))}

    async def shell_config_drift(self) -> Dict[str, Any]:
        """本机各 Bot 的宿主快捷开关是否偏离插件默认值（页面标红/顶部报错用）。"""
        plugin = getattr(self, "_plugin", None)
        getter = getattr(plugin, "host_shortcut_drift", None) if plugin is not None else None
        if getter is None:
            return {"ok": False, "fields": {}, "errors": ["插件实例还没就绪"]}
        try:
            return await asyncio.to_thread(getter)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "fields": {}, "errors": [f"检测失败：{exc!r}"]}

    async def _bot_voice_routes_status(self) -> Dict[str, bool]:
        """当前受管 Bot 的路由配置完整性快照，不返回任何 Key。"""
        plugin = getattr(self, "_plugin", None)
        if plugin is None:
            return {}
        try:
            cfg = await plugin._plugin_config()
            section = cfg.get("voice") if isinstance(cfg, dict) else {}
            from . import tts as _tts
            result: Dict[str, bool] = {}
            # ★ 2026-12-23 含傀儡 Bot（与图片页同一份名单）——
            #    用 `_managed_bot_list()` 会过滤掉傀儡 ⇒ 它的 voiceConfigured 永远缺失。
            for bot in await self._settings_bot_roster():
                bot_id = str(bot.get("bot_id") or "")
                try:
                    route = _tts.resolve_bot_route(section or {}, bot_id)
                    result[bot_id] = bool(_tts.settings_from_config(route).ready)
                except Exception:  # noqa: BLE001
                    result[bot_id] = False
            return result
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][Bot语音] 读取路由状态失败：%r", exc)
            return {}

    async def shell_bot_voice_routes(self) -> Dict[str, Any]:
        """供语音设置页编辑的 Bot 名称和 ID（含傀儡 Bot，与图片页同一份名单）。"""
        return {"ok": True, "bots": await self._settings_bot_roster()}

    async def _settings_bot_roster(self) -> List[Dict[str, Any]]:
        """设置页（语音 / 图片）用的 Bot 名单 **含傀儡 Bot**。

        2026-12-23 用户报：语音页「Bot的音色使用情况」只有正常 Bot 一个下拉项，
        傀儡 Bot 不在列。根因是语音页走 `_managed_bot_list()`，它把 puppet 过滤掉了
        （那是「麦麦Bot」窗口可选范围的口径，不该套到设置页）。

        字段约定（前端 ``formatBotUsageLabel`` 用，显示「角色名-实例名」）：
          - ``peer_name`` = 角色名（Bot 自己 bot_config 的 nickname，如「尔尔」）；
          - ``bot_name``  = 实例名（宿主 registry 的 name，如「麦麦二号」）。
        """
        try:
            roster = await self._real_roster()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][Bot名单] 读取 Bot 名单失败：%r", exc)
            return []
        pool = self._member_map() or {}
        by_bot: Dict[str, Dict[str, Any]] = {}
        for member in pool.values():
            bid = str(member.get("bot_id") or "")
            if bid and (member.get("puppet") or member.get("kind") == "bot"):
                by_bot[bid] = member
        bots: List[Dict[str, Any]] = []
        for entry in roster:
            bid = str(entry.get("bot_id") or "")
            if not bid:
                continue
            member = by_bot.get(bid) or {}
            profile = await self._load_bot_profile(bid)
            display = str(
                (profile or {}).get("display_name")
                or member.get("display_name")
                or entry.get("bot_name")
                or ""
            )
            bots.append({
                "bot_id": bid,
                "bot_name": str(entry.get("bot_name") or "") or display or bid,
                "peer_name": display or str(entry.get("bot_name") or "") or bid,
                "status": entry.get("status", ""),
                "status_label": entry.get("status_label", ""),
                "selectable": entry.get("selectable", True) is not False,
                "puppet": bool(member.get("puppet")),
            })
        return bots

    async def _image_bot_roster(self) -> List[Dict[str, Any]]:
        """生图模型分流用的 Bot 名单（含傀儡 Bot）—— 与语音页同一份口径。

        ⚠️ 不能直接用 `_managed_bot_list()`：它把傀儡 Bot 过滤掉了，而傀儡 Bot
          仍有 bot_id、也要在图片页配自己的生图模型，否则它的「图片」按钮永远被锁。
        """
        return await self._settings_bot_roster()

    async def _bot_image_routes_map(self) -> Dict[str, str]:
        """读 [chatroom].bot_image_models_json → {bot_id: model_id}（原始配置，不校验卡片是否存在）。"""
        plugin = getattr(self, "_plugin", None)
        if plugin is None:
            return {}
        try:
            # 2026-12-23：强制读磁盘最新，避免本进程旧缓存把别处保存的配置读成旧值
            cfg = await plugin._plugin_config(fresh=True)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][Bot生图] 读取 Bot 生图模型配置失败：%r", exc)
            return {}
        chat = cfg.get("chatroom") if isinstance(cfg, dict) else {}
        raw = (chat or {}).get("bot_image_models_json", "{}")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw or "{}")
            except (TypeError, ValueError):
                raw = {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(k): str(v or "").strip()
            for k, v in raw.items()
            if str(k or "").strip() and str(v or "").strip()
        }

    async def _bot_image_prompt_map(self) -> Dict[str, Dict[str, str]]:
        """读 [chatroom].bot_image_prompt_json → {bot_id: {prompt_language, prompt_style}}。

        2026-12-21：与模型分流平行，缺省 en/sfw；非法枚举归位缺省，不整条拒绝。
        """
        plugin = getattr(self, "_plugin", None)
        if plugin is None:
            return {}
        try:
            # 2026-12-23：强制读磁盘最新（页面展示 = 磁盘真值，不踩本进程旧缓存）
            cfg = await plugin._plugin_config(fresh=True)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][Bot生图] 读取 Bot 生图语言/风格配置失败：%r", exc)
            return {}
        chat = cfg.get("chatroom") if isinstance(cfg, dict) else {}
        raw = (chat or {}).get("bot_image_prompt_json", "{}")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw or "{}")
            except (TypeError, ValueError):
                _log.warning("[聊天室][Bot生图] Bot 生图语言/风格配置不是合法 JSON，按缺省处理")
                return {}
        if not isinstance(raw, dict):
            _log.warning("[聊天室][Bot生图] Bot 生图语言/风格配置损坏，按缺省处理")
            return {}
        out: Dict[str, Dict[str, str]] = {}
        for bot_id, val in raw.items():
            bid = str(bot_id or "").strip()
            if not bid or not isinstance(val, dict):
                continue
            lang = str(val.get("prompt_language") or "").strip().lower()
            style = str(val.get("prompt_style") or "").strip().lower()
            if lang not in {"zh", "en"} or style not in {"sfw", "nsfw"}:
                _log.warning(
                    "[聊天室][Bot生图] Bot %s 的生图语言/风格非法（language=%r style=%r），按缺省 en/sfw",
                    bid[-6:], lang, style,
                )
                lang = lang if lang in {"zh", "en"} else "en"
                style = style if style in {"sfw", "nsfw"} else "sfw"
            # 2026-12-22：多人场景优化开关，缺省 True（保持现状）；显式 false 才关。
            multi = val.get("multi_scene", True)
            if isinstance(multi, str):
                multi = multi.strip().lower() not in {"false", "0", "no", "off"}
            out[bid] = {
                "prompt_language": lang, "prompt_style": style,
                "multi_scene": bool(multi),
            }
        return out

    async def _bot_image_routes_status(self) -> Dict[str, bool]:
        """每个 Bot 是否已配置可用的生图模型（模型卡片存在才算配置完成）。"""
        routes = await self._bot_image_routes_map()
        try:
            host = self._imagegen().host
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][Bot生图] 读取生图模型列表失败：%r", exc)
            return {}
        from .imagegen.config.model_registry import resolve_bot_image_model
        result: Dict[str, bool] = {}
        for bot in await self._image_bot_roster():
            bot_id = str(bot.get("bot_id") or "")
            if not bot_id:
                continue
            try:
                result[bot_id] = bool(resolve_bot_image_model(host, routes, bot_id))
            except Exception:  # noqa: BLE001
                result[bot_id] = False
        return result

    async def shell_bot_image_routes(self) -> Dict[str, Any]:
        """供图片设置页编辑的 Bot 名单（含傀儡 Bot）。

        2026-12-21：每个 bot 附带 prompt_language / prompt_style（缺省 en/sfw），
        供前端单选框回填；与模型分流字段并存，不改 bot_image_models_json 结构。
        """
        bots = await self._image_bot_roster()
        prompt_map = await self._bot_image_prompt_map()
        for bot in bots:
            prefs = prompt_map.get(str(bot.get("bot_id") or ""), {})
            bot["prompt_language"] = str(prefs.get("prompt_language") or "en")
            bot["prompt_style"] = str(prefs.get("prompt_style") or "sfw")
            bot["multi_scene"] = bool(prefs.get("multi_scene", True))
        return {"ok": True, "bots": bots}

    # ── 人物造型窗口（2026-12-20）：五要素按 Bot 一套 ──────────────────
    # 需求文档《人物造型窗口》：作用域**按 Bot**，跨房间 / 跨聊天流共用一份，
    # 存共享账本 bot_appearance 表。详情弹窗给的是 member_id，这里换算成 bot_id。
    # ⚠️ 写进去的值只是「对下一次生图的建议」—— 本层不做任何在途拦截，
    #    也不区分「谁写的」：用户在窗口里改 / 删空，只影响下一次生图。

    def _appearance_bot_id(self, member_id: str) -> str:
        """详情弹窗的 member_id → 这只 Bot 的 bot_id；不是 Bot 行 ⇒ 空串。"""
        member = (self._member_map() or {}).get(str(member_id or "").strip()) or {}
        return str(member.get("bot_id") or "").strip()

    async def shell_bot_appearance_get(self, member_id: str = "") -> Dict[str, Any]:
        """读某角色的「人物造型窗口」（2026-12-21：Bot / 傀儡Bot / 纯我的角色通用）。

        从没写过 ⇒ 五个字段全空。统一走 character_appearance（member_id 主键），
        旧 bot_appearance 表的数据已在 ledger.open() 迁移进新表。
        """
        mid = str(member_id or "").strip()
        if not mid:
            return {"ok": False, "error": "member_id 不能为空"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，读不到人物造型窗口"}
        window = await self._alread(ledger.get_character_appearance, mid)
        if not isinstance(window, dict):
            return {"ok": False, "error": "读取人物造型窗口失败"}
        # 2026-12-29：一并返回该角色自己的「随剧情变化」造型快照（按 member_id，Bot 之间不共享）；
        #   没有 / 五项全空 ⇒ None。前端下拉框据此回填「随剧情变化」这一项。
        dynamic = await self._alread(ledger.get_character_dynamic_appearance, mid)
        if not isinstance(dynamic, dict):
            dynamic = None
        # 2026-12-24：人物造型窗口自带的提示词风格（sfw/nsfw，缺省 sfw），
        #   只控制本角色造型随机尺度，与生图提示词风格解耦。
        if str(window.get("prompt_style") or "").strip().lower() not in {"sfw", "nsfw"}:
            window["prompt_style"] = "sfw"
        # 2026-12-21：把「提示词最终语言」一并返回，供造型窗口按语言显示性别/年龄选项。
        prompt_language = "en"
        try:
            models = self._imagegen().load_models()
            lang = str(models.get("prompt_language", "")).strip().lower()
            if lang in {"zh", "en"}:
                prompt_language = lang
        except Exception:
            pass
        # 2026-12-30：参考图（图生图）——当前造型行与「随剧情变化」快照行各自的参考图清单。
        ref_images = await self._ref_image_entries(
            await self._alread(ledger.get_character_ref_images, mid)
        )
        dynamic_ref_images = await self._ref_image_entries(
            await self._alread(ledger.get_dynamic_ref_images, mid)
        )
        return {"ok": True, "member_id": mid, "appearance": window,
                "dynamic_appearance": dynamic, "prompt_language": prompt_language,
                "ref_images": ref_images, "dynamic_ref_images": dynamic_ref_images,
                # 2027-01-02：人物造型弹窗「上一套 / 下一套」按钮状态（最多 3 套）
                "dynamic_history": await self._alread(ledger.get_dynamic_appearance_history, mid)}

    async def shell_bot_appearance_history_step(
        self, member_id: str = "", direction: str = ""
    ) -> Dict[str, Any]:
        """「上一套 / 下一套」：移动「随剧情变化」历史下标，立即把该套写回动态快照与当前生效行。

        只移动下标，不产生新历史记录；direction = prev / next。
        """
        mid = str(member_id or "").strip()
        if not mid:
            return {"ok": False, "error": "member_id 不能为空"}
        step = str(direction or "").strip().lower()
        if step not in {"prev", "next"}:
            return {"ok": False, "error": "direction 只能是 prev 或 next"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，切换不了造型"}
        try:
            state = await self._alwrite(ledger.step_dynamic_appearance_history, mid, step)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][造型历史] 切换失败（member=%s）：%r", mid[:12], exc)
            return {"ok": False, "error": f"切换上一套/下一套失败：{exc}"}
        if not state:
            return {"ok": False, "error": "没有可切换的上一套 / 下一套造型"}
        window = await self._alread(ledger.get_character_appearance, mid)
        dynamic = await self._alread(ledger.get_character_dynamic_appearance, mid)
        return {"ok": True, "member_id": mid, "direction": step,
                "appearance": window, "dynamic_appearance": dynamic,
                "ref_images": await self._ref_image_entries(
                    await self._alread(ledger.get_character_ref_images, mid)),
                "dynamic_ref_images": await self._ref_image_entries(
                    await self._alread(ledger.get_dynamic_ref_images, mid)),
                "dynamic_history": {k: v for k, v in state.items() if k != "snapshot"}}

    async def shell_bot_appearance_random(
        self, field: str = "", gender: str = "", prompt_style: str = ""
    ) -> Dict[str, Any]:
        """人物造型窗口「随机」按钮：从对应字段的随机区取一个现成短语（不落盘，前端填框后自行保存）。

        2026-12-22：gender（female/male/空）用于性别分流——男性走 male 子表，女性/空走女池。
        2026-12-24：prompt_style（sfw/nsfw）由本角色造型窗口的「提示词风格」开关传入，
        不再读取控制台/生图的提示词风格（造型不是生图专属）。
        """
        key = str(field or "").strip().lower()
        if key not in {"body", "hair", "clothing"}:
            return {"ok": False, "error": "只能随机身材 / 发型 / 服装"}
        style = str(prompt_style or "").strip().lower()
        if style not in {"sfw", "nsfw"}:
            style = "sfw"
        try:
            from .imagegen.utils.prompt_optimizer import _random_pool, load_persona_keywords

            pool = _random_pool(key, load_persona_keywords(), style, gender=gender)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][造型随机] 读词表失败：%r", exc)
            return {"ok": False, "error": "读取词表失败"}
        if not pool:
            return {"ok": False, "error": "该字段词表为空"}
        return {"ok": True, "field": key, "value": random.choice(pool)}

    async def shell_bot_appearance_save(
        self, member_id: str = "", appearance_json: str = "", keep_dynamic: bool = False
    ) -> Dict[str, Any]:
        """保存某角色的造型窗口（2026-12-21：通用）：只写传进来的字段，空串 = 清空。

        手工保存 source='manual'，与聊天自动更新（source='chat'）区分。
        2026-12-29：默认把写回后的五项同步进该角色自己的「随剧情变化」快照；
        从衣橱点选预设时传 keep_dynamic=True，只改当前造型、保留原来的动态造型。
        """
        mid = str(member_id or "").strip()
        if not mid:
            return {"ok": False, "error": "member_id 不能为空"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，写不了人物造型窗口"}
        keep = (
            keep_dynamic
            if isinstance(keep_dynamic, bool)
            else str(keep_dynamic or "").strip().lower() in {"1", "true", "yes", "on"}
        )
        try:
            payload = json.loads(appearance_json or "{}")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"造型内容不是合法 JSON：{exc}"}
        if not isinstance(payload, dict):
            return {"ok": False, "error": "造型内容格式不对（应为字段字典）"}
        patch: Dict[str, str] = {}
        unknown: List[str] = []
        ref_ids: Optional[List[str]] = None
        for key, value in payload.items():
            name = str(key or "").strip()
            if name in APPEARANCE_FIELDS:
                patch[name] = str(value or "").strip()
            elif name == "prompt_style":
                # 2026-12-24：造型窗口的提示词风格（仅 sfw / nsfw，随本角色存）
                style = str(value or "").strip().lower()
                if style not in {"sfw", "nsfw"}:
                    return {"ok": False, "error": "提示词风格仅支持 sfw 或 nsfw"}
                patch[name] = style
            elif name == "ref_images":
                # 2026-12-30：参考图（指纹列表，只存引用；传空列表 = 清空参考图；不传 = 不动）
                ref_ids, ref_err = self._ref_image_ids_input(value)
                if ref_err:
                    return {"ok": False, "error": ref_err}
            else:
                unknown.append(name)
        if unknown:
            _log.warning("[聊天室][人物造型] 忽略未知字段：%s", "、".join(sorted(unknown))[:120])
        if not patch and ref_ids is None:
            return {"ok": False, "error": "没有可写入的造型字段"}
        try:
            # 2027-01-02：五要素 + 参考图合并为**一次**账本写入 ⇒ 一次手动修改只记一条历史，
            # 不会出现「修改被算成上一套 / 下一套错位」。
            window = await self._alwrite(
                ledger.set_character_appearance, mid, patch, "manual",
                update_dynamic=not keep, ref_images=ref_ids,
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][人物造型] 写入失败（member=%s）：%r", mid[:12], exc)
            return {"ok": False, "error": f"写入人物造型窗口失败：{exc}"}
        dynamic = await self._alread(ledger.get_character_dynamic_appearance, mid)
        if not isinstance(dynamic, dict):
            dynamic = None
        ref_public = await self._ref_image_entries(
            await self._alread(ledger.get_character_ref_images, mid)
        )
        dynamic_ref_public = await self._ref_image_entries(
            await self._alread(ledger.get_dynamic_ref_images, mid)
        )
        return {"ok": True, "member_id": mid, "appearance": window,
                "dynamic_appearance": dynamic,
                "ref_images": ref_public, "dynamic_ref_images": dynamic_ref_public,
                "dynamic_history": await self._alread(ledger.get_dynamic_appearance_history, mid)}

    # ── 衣橱（2026-12-29）：人物造型预设库（全局一份，所有角色共用） ──────
    # 需求文档《人物造型-2026-12-22》§15：
    # - 控制台「衣橱」页只管配置（增 / 改 / 删 / AI 推荐），不显示任何 Bot 的使用情况；
    # - 聊天室人物造型窗口的下拉框只做「快速套用」：把五项复制进 character_appearance；
    # - 两边不联动：控制台改 / 删预设不影响已套用的角色，角色随剧情自动换装也不影响预设。

    async def _wardrobe_prompt_language(self) -> str:
        """衣橱表单的性别 / 年龄选项按「提示词最终语言」显示（与造型弹窗同口径）。"""
        prompt_language = "en"
        try:
            models = self._imagegen().load_models()
            lang = str(models.get("prompt_language", "")).strip().lower()
            if lang in {"zh", "en"}:
                prompt_language = lang
        except Exception:
            pass
        return prompt_language

    # ── 造型参考图（2026-12-30 图生图）：衣橱 / 角色造型 / 随剧情变化三种造型行共用 ──

    @staticmethod
    def _ref_image_ids_input(value: Any) -> Tuple[List[str], str]:
        """前端传来的参考图指纹列表 → (规范化指纹列表, 错误文案)。

        接受列表或 JSON 字符串；只收 64 位 sha256 指纹；去重保序；超过上限报错。
        """
        if value is None:
            return [], ""
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return [], ""
            try:
                value = json.loads(text)
            except Exception:  # noqa: BLE001
                return [], "参考图列表不是合法 JSON"
        if not isinstance(value, (list, tuple)):
            return [], "参考图列表格式不对（应为数组）"
        ids: List[str] = []
        seen = set()
        for item in value:
            raw = str(item or "").strip().lower()
            if not raw:
                continue
            if len(raw) != 64 or any(ch not in "0123456789abcdef" for ch in raw):
                return [], "参考图指纹不合法"
            if raw not in seen:
                seen.add(raw)
                ids.append(raw)
        if len(ids) > REF_IMAGE_LIMIT:
            return [], f"参考图最多 {REF_IMAGE_LIMIT} 张"
        return ids, ""

    async def _ref_image_entries(self, ids: Any) -> List[Dict[str, Any]]:
        """参考图指纹列表 → 前端可用清单 ``[{id, mime, size, chunks}]``（公账里找不到的跳过）。"""
        ledger = self._ledger()
        if ledger is None:
            return []
        out: List[Dict[str, Any]] = []
        for digest in parse_ref_images(ids):
            meta = await self._alread(ledger.get_media_meta, digest)
            if not isinstance(meta, dict):
                continue
            out.append({
                "id": digest,
                "mime": str(meta.get("mime") or "image/png"),
                "size": int(meta.get("size") or 0),
                "chunks": int(meta.get("chunks") or 1),
            })
        return out

    async def _wardrobe_outfit_public(self, outfit: Any) -> Dict[str, Any]:
        """衣橱造型行 → 接口返回形状：参考图列（JSON 字符串）解析成前端可用清单。"""
        row = dict(outfit or {})
        row["ref_images"] = await self._ref_image_entries(row.get("ref_images"))
        return row

    # ★ N-06（2026-12-31）：分片上传暂存公共治理 —— 过期清理（push/取用都跑）、
    #   总量上限（字符计，约 64MB），防长时间开页面反复传大图把内存撑爆。
    _UPLOAD_STAGE_TTL = 1800.0
    _UPLOAD_STAGE_MAX_CHARS = 64 * 1024 * 1024

    @classmethod
    def _upload_stage_cleanup(cls, store: Any, now: Optional[float] = None) -> None:
        if not isinstance(store, dict):
            return
        now_t = float(now if now is not None else time.time())
        for key in [
            k for k, v in list(store.items())
            if now_t - float((v or {}).get("at") or 0) > cls._UPLOAD_STAGE_TTL
        ]:
            store.pop(key, None)

    @classmethod
    def _upload_stage_chars(cls, store: Any) -> int:
        total = 0
        if not isinstance(store, dict):
            return 0
        for v in store.values():
            if not isinstance(v, dict):
                continue
            data = v.get("data")
            if isinstance(data, str):
                total += len(data)
            chunks = v.get("chunks")
            if isinstance(chunks, dict):
                total += sum(len(str(c or "")) for c in chunks.values())
        return total

    @classmethod
    def _upload_stage_accepts(cls, store: Dict[str, Any], entry: Optional[Dict[str, Any]],
                              index: int, piece_len: int) -> bool:
        """按总量帽判断再收一片会不会超限（同片重传先扣掉旧片长度）。"""
        current = cls._upload_stage_chars(store)
        if isinstance(entry, dict):
            old = (entry.get("chunks") or {}).get(index)
            if isinstance(old, str):
                current -= len(old)
        return current + int(piece_len) <= cls._UPLOAD_STAGE_MAX_CHARS

    async def shell_ref_image_push(
        self, upload_id: str, index: int = 0, total: int = 1, chunk: str = "",
    ) -> Dict[str, Any]:
        """造型参考图分片上传（2026-12-30 图生图）：拼完后直接存公账并返回 media_id。

        与衣橱逆向区上传同款分片协议（data URI 按 60K 字符切片，args JSON ≤ 65536 字节）。
        只收 JPG / PNG / WebP，单张原始字节 ≤ 5MB；拼好的图片写入公账（MediaStore 文件 +
        media_blob 行，按内容 sha256 去重），返回 ``{done, media_id, mime, size, chunks}``，
        由衣橱 / 角色造型 / 随剧情变化造型的 ref_images 列引用；上传暂存 30 分钟过期。
        """
        uid = str(upload_id or "").strip()
        if not uid or len(uid) > 64:
            return {"ok": False, "error": "upload_id 不合法"}
        if not isinstance(total, int) or isinstance(total, bool) or not (1 <= total <= MAX_UPLOAD_CHUNKS):
            return {"ok": False, "error": f"total 必须是 1..{MAX_UPLOAD_CHUNKS} 的整数"}
        if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index < total):
            return {"ok": False, "error": "index 越界"}
        piece = str(chunk or "")
        if not piece:
            return {"ok": False, "error": "chunk 不能为空"}
        if len(piece) > MAX_UPLOAD_CHUNK_CHARS:
            return {"ok": False, "error": f"单片超长（上限 {MAX_UPLOAD_CHUNK_CHARS} 字符）"}
        ledger = self._ledger()
        if ledger is None or not hasattr(ledger, "store_ref_image"):
            return {"ok": False, "error": "共享账本没开，存不了参考图"}
        store = getattr(self, "_ref_image_uploads", None)
        if not isinstance(store, dict):
            store = {}
            self._ref_image_uploads = store
        now = time.time()
        self._upload_stage_cleanup(store, now)
        entry = store.get(uid)
        if entry is None and len(store) >= MAX_UPLOADS_LIVE:
            return {"ok": False, "error": "暂存的上传太多，请稍后再试"}
        if not self._upload_stage_accepts(store, entry, index, len(piece)):
            return {"ok": False, "error": "暂存的上传总大小超限，请稍后再试"}
        if entry is None:
            entry = {"chunks": {}, "total": total, "at": now}
            store[uid] = entry
        if int(entry.get("total") or 0) != total:
            return {"ok": False, "error": "total 与首片不一致"}
        entry["chunks"][index] = piece
        entry["at"] = now
        if len(entry["chunks"]) < total:
            return {"ok": True, "done": False,
                    "received": len(entry["chunks"]), "total": total}
        assembled = "".join(entry["chunks"].get(i, "") for i in range(total))
        store.pop(uid, None)
        if not assembled.startswith("data:image/") or ";base64," not in assembled:
            return {"ok": False, "error": "拼出来的不是图片上传"}
        head = assembled.split(";base64,", 1)[0]
        fmt = head[len("data:image/"):].strip().lower() if head.startswith("data:image/") else ""
        if fmt == "jpg":
            fmt = "jpeg"
        if fmt not in ("jpeg", "png", "webp"):
            return {"ok": False, "error": "只支持 JPG / PNG / WebP 图片"}
        if len(assembled) > MAX_WARDROBE_IMAGE_DATA_CHARS:
            return {"ok": False, "error": "图片太大（最大 5MB）"}
        try:
            raw_bytes = base64.b64decode(assembled.split(";base64,", 1)[1], validate=False)
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "图片数据损坏，请重新选择"}
        if not raw_bytes or len(raw_bytes) > MAX_WARDROBE_IMAGE_BYTES:
            return {"ok": False, "error": "图片太大（最大 5MB）"}
        if not self._looks_like_image_bytes(raw_bytes, fmt):
            return {"ok": False, "error": "图片数据损坏，请重新选择"}
        try:
            info = await self._alwrite(ledger.store_ref_image, assembled)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][参考图] 存公账失败：%r", exc)
            info = None
        if not isinstance(info, dict) or not info.get("media_id"):
            return {"ok": False, "error": "参考图保存失败，请重试"}
        return {
            "ok": True,
            "done": True,
            "media_id": str(info.get("media_id") or ""),
            "mime": str(info.get("mime") or ""),
            "size": int(info.get("size") or 0),
            "chunks": int(info.get("chunks") or 1),
        }

    @staticmethod
    def _looks_like_image_bytes(raw: bytes, fmt: str) -> bool:
        """按文件头校验 JPG / PNG / WebP 魔数，防止伪装成图片的非图片数据进公账。"""
        data = bytes(raw or b"")
        if fmt == "jpeg":
            return data[:3] == b"\xff\xd8\xff"
        if fmt == "png":
            return data[:8] == b"\x89PNG\r\n\x1a\n"
        if fmt == "webp":
            return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        return False

    async def shell_img_model_caps(self, model_id: str = "") -> Dict[str, Any]:
        """查询某生图模型的工作流能力（2026-12-30 图生图）：是否支持参考图输入。

        只读：读该模型绑定工作流做静态检测（有读图入口节点且接进出图流程才算支持）；
        读不到 / 判断不出 ⇒ 一律按不支持（supports_reference=False）。
        前端据此在参考图模式下给「当前模型不支持参考图」提示（不展示任何模型能力小标签）。
        """
        mid = str(model_id or "").strip()
        if not mid:
            return {"ok": False, "error": "model_id 不能为空"}
        workflow = ""
        try:
            from .imagegen.config import get_model_config
            from .imagegen.utils.workflow_image_input import analyze_workflow_image_input

            host = self._imagegen().host
            cfg = get_model_config(host, mid) or {}
            workflow = str(cfg.get("model") or "")
            info = analyze_workflow_image_input(str(getattr(host, "plugin_dir", "") or ""), workflow)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][模型能力] 检测工作流失败：%r", exc)
            return {"ok": True, "model_id": mid, "supports_reference": False,
                    "workflow": workflow, "loaders": 0, "error": str(exc)}
        return {
            "ok": True,
            "model_id": mid,
            "supports_reference": bool(info.get("supported")),
            "workflow": workflow,
            "loaders": len(info.get("wired") or []),
            "error": str(info.get("error") or ""),
        }

    async def shell_img_role_sources(self) -> Dict[str, Any]:
        """控制台「快速绘图」角色栏的造型来源（2026-12-30）。

        两组：衣橱已有造型（全局静态预设）＋各 Bot 的「随剧情变化」私人造型
        （正常 Bot + 傀儡 Bot，不含「我的角色」；五项全空的 Bot 不列出）。
        每次调用都读当下最新，供下拉框展开 / 选择时刷新选项。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，读不到造型"}
        outfits_raw = await self._alread(ledger.list_wardrobe_outfits)
        if not isinstance(outfits_raw, list):
            return {"ok": False, "error": "读取衣橱失败"}
        outfits: List[Dict[str, str]] = []
        for item in outfits_raw:
            if not isinstance(item, dict):
                continue
            oid = str(item.get("outfit_id") or "").strip()
            if not oid:
                continue
            outfits.append({
                "outfit_id": oid,
                "name": str(item.get("name") or "").strip(),
                # 2027-01-01：「添加角色」默认角色名优先用衣橱「人物名字」（空则前端退回造型名字）
                "person_name": str(item.get("person_name") or "").strip(),
                "gender": str(item.get("gender") or "").strip(),
                "age": str(item.get("age") or "").strip(),
                "body": str(item.get("body") or "").strip(),
                "hair": str(item.get("hair") or "").strip(),
                "clothing": str(item.get("clothing") or "").strip(),
                # 2026-12-30 图生图：「添加角色」悄悄带图用 —— 该造型的参考图指纹列表
                "ref_images": parse_ref_images(item.get("ref_images")),
            })
        bots: List[Dict[str, Any]] = []
        try:
            roster = await self._settings_bot_roster()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][角色栏] 读取 Bot 名单失败：%r", exc)
            roster = []
        member_by_bot: Dict[str, str] = {}
        for key, member in (self._member_map() or {}).items():
            if not isinstance(member, dict):
                continue
            bid = str(member.get("bot_id") or "").strip()
            mid = str(member.get("member_id") or key or "").strip()
            is_bot = bool(member.get("puppet")) or member.get("kind") == "bot"
            if bid and mid and is_bot:
                member_by_bot.setdefault(bid, mid)
        for entry in roster or []:
            bid = str(entry.get("bot_id") or "").strip()
            mid = member_by_bot.get(bid, "")
            if not bid or not mid:
                continue
            dynamic = await self._alread(ledger.get_character_dynamic_appearance, mid)
            if not isinstance(dynamic, dict):
                continue
            snapshot = {
                field: str(dynamic.get(field) or "").strip()
                for field in ("gender", "age", "body", "hair", "clothing")
            }
            if not any(snapshot.values()):
                continue
            peer = str(entry.get("peer_name") or "").strip()
            inst = str(entry.get("bot_name") or "").strip()
            parts = [part for part in (peer, inst) if part]
            if len(parts) == 2 and parts[0] == parts[1]:
                parts = parts[:1]
            label = "-".join(parts) or peer or inst or bid
            bots.append({
                "member_id": mid,
                "bot_id": bid,
                "label": label,
                "default_name": peer or inst or label,
                "dynamic": snapshot,
                # 2026-12-30 图生图：「添加角色」悄悄带图用 —— 该 Bot「随剧情变化」参考图指纹
                "ref_images": parse_ref_images(
                    await self._alread(ledger.get_dynamic_ref_images, mid)
                ),
            })
        return {"ok": True, "outfits": outfits, "bots": bots}

    async def shell_wardrobe_list(self) -> Dict[str, Any]:
        """读取衣橱里的全部造型（按创建顺序）+ 当前提示词语言。

        2026-12-30：每个造型带 ``ref_images``（参考图清单 [{id, mime, size, chunks}]）。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，读不到衣橱"}
        outfits_raw = await self._alread(ledger.list_wardrobe_outfits)
        if not isinstance(outfits_raw, list):
            return {"ok": False, "error": "读取衣橱失败"}
        outfits: List[Dict[str, Any]] = []
        for item in outfits_raw:
            outfits.append(await self._wardrobe_outfit_public(item))
        return {
            "ok": True,
            "outfits": outfits,
            "prompt_language": await self._wardrobe_prompt_language(),
        }

    async def shell_wardrobe_save(self, outfit_id: str = "", outfit_json: str = "") -> Dict[str, Any]:
        """保存衣橱造型：outfit_id 为空 = 新增；否则改写对应造型。

        自动保存由前端触发，但「造型名字」必填（空名不保存）；
        与已有造型重名时不保存、不覆盖旧造型，返回 code=duplicate_name 供前端提示。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，写不了衣橱"}
        try:
            payload = json.loads(outfit_json or "{}")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"造型内容不是合法 JSON：{exc}"}
        if not isinstance(payload, dict):
            return {"ok": False, "error": "造型内容格式不对（应为字段字典）"}
        fields: Dict[str, Any] = {}
        for key in ("name", "gender", "age", "body", "hair", "clothing", "person_name"):
            if key in payload:
                fields[key] = str(payload.get(key) or "").strip()
        if "ref_images" in payload:
            # 2026-12-30：参考图（指纹列表，只存引用；传空列表 = 清空参考图；不传 = 不动）
            ref_ids, ref_err = self._ref_image_ids_input(payload.get("ref_images"))
            if ref_err:
                return {"ok": False, "error": ref_err}
            fields["ref_images"] = ref_ids
        name = fields.get("name", "")
        if not name:
            return {"ok": False, "code": "empty_name", "error": "先给造型起个名字才会保存"}
        if len(name) > 60:
            return {"ok": False, "error": "造型名字太长了（最多 60 字）"}
        # 2027-01-01：人物名字（快速绘图「添加角色」默认角色名）——可空、允许重复，只限长度
        if len(fields.get("person_name", "")) > 60:
            return {"ok": False, "error": "人物名字太长了（最多 60 字）"}
        if "gender" in fields and fields["gender"] not in {"", "female", "male"}:
            return {"ok": False, "error": "性别仅支持 女 / 男"}
        if "age" in fields and fields["age"] not in {"", "child", "teen", "young", "middle", "elder"}:
            return {"ok": False, "error": "年龄选项不合法"}
        oid = str(outfit_id or "").strip()
        try:
            if oid:
                saved = await self._alwrite(ledger.update_wardrobe_outfit, oid, fields)
            else:
                saved = await self._alwrite(ledger.create_wardrobe_outfit, fields)
        except ValueError as exc:
            reason = str(exc)
            if reason == "duplicate_name":
                return {"ok": False, "code": "duplicate_name",
                        "error": f"已经有一个叫「{name}」的造型了，换个名字吧"}
            if reason == "not_found":
                return {"ok": False, "code": "not_found", "error": "这个造型已经不存在了，刷新一下页面吧"}
            return {"ok": False, "error": f"保存衣橱造型失败：{reason}"}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][衣橱] 保存失败：%r", exc)
            return {"ok": False, "error": f"保存衣橱造型失败：{exc}"}
        outfits_raw = await self._alread(ledger.list_wardrobe_outfits) or []
        outfits: List[Dict[str, Any]] = []
        for item in outfits_raw:
            outfits.append(await self._wardrobe_outfit_public(item))
        saved_public = await self._wardrobe_outfit_public(saved) if isinstance(saved, dict) else saved
        return {"ok": True, "outfit": saved_public, "outfits": outfits}

    async def shell_wardrobe_delete(self, outfit_id: str = "") -> Dict[str, Any]:
        """删除衣橱里的一个造型（任何角色当前造型不受影响）。"""
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，删不了衣橱造型"}
        oid = str(outfit_id or "").strip()
        if not oid:
            return {"ok": False, "error": "没有选中要删除的造型"}
        try:
            deleted = bool(await self._alwrite(ledger.delete_wardrobe_outfit, oid))
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][衣橱] 删除失败：%r", exc)
            return {"ok": False, "error": f"删除衣橱造型失败：{exc}"}
        outfits_raw = await self._alread(ledger.list_wardrobe_outfits) or []
        outfits: List[Dict[str, Any]] = []
        for item in outfits_raw:
            outfits.append(await self._wardrobe_outfit_public(item))
        return {"ok": True, "deleted": deleted, "outfits": outfits}

    async def shell_wardrobe_image_push(
        self, upload_id: str, index: int = 0, total: int = 1, chunk: str = "",
    ) -> Dict[str, Any]:
        """衣橱逆向区图片的**分片上传**（2026-12-30）。

        同 shell_push_media 的约定：前端把 data URI 按 60K 字符切片逐条推过来
        （args JSON 总量 ≤ 65536 字节），这里拼装进 ``self._wardrobe_image_uploads`` 暂存，
        逆向推荐时按 upload_id 取用（成功才消费、失败保留以便重试）；响应只报进度、不回传整串。
        单张原始字节上限 5MB（MAX_WARDROBE_IMAGE_BYTES）。
        """
        uid = str(upload_id or "").strip()
        if not uid or len(uid) > 64:
            return {"ok": False, "error": "upload_id 不合法"}
        if not isinstance(total, int) or isinstance(total, bool) or not (1 <= total <= MAX_UPLOAD_CHUNKS):
            return {"ok": False, "error": f"total 必须是 1..{MAX_UPLOAD_CHUNKS} 的整数"}
        if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index < total):
            return {"ok": False, "error": "index 越界"}
        piece = str(chunk or "")
        if not piece:
            return {"ok": False, "error": "chunk 不能为空"}
        if len(piece) > MAX_UPLOAD_CHUNK_CHARS:
            return {"ok": False, "error": f"单片超长（上限 {MAX_UPLOAD_CHUNK_CHARS} 字符）"}
        store = getattr(self, "_wardrobe_image_uploads", None)
        if not isinstance(store, dict):
            store = {}
            self._wardrobe_image_uploads = store
        now = time.time()
        self._upload_stage_cleanup(store, now)
        entry = store.get(uid)
        if isinstance(entry, dict) and entry.get("data") and not entry.get("chunks"):
            return {"ok": True, "done": True, "received": total, "total": total}
        if entry is None and len(store) >= MAX_UPLOADS_LIVE:
            return {"ok": False, "error": "暂存的上传太多，请稍后再试"}
        if not self._upload_stage_accepts(store, entry, index, len(piece)):
            return {"ok": False, "error": "暂存的上传总大小超限，请稍后再试"}
        if entry is None:
            entry = {"chunks": {}, "total": total, "at": now}
            store[uid] = entry
        if int(entry.get("total") or 0) != total:
            return {"ok": False, "error": "total 与首片不一致"}
        entry["chunks"][index] = piece
        entry["at"] = now
        done = len(entry["chunks"]) >= total
        if done:
            assembled = "".join(entry["chunks"].get(i, "") for i in range(total))
            if not assembled.startswith("data:image/") or ";base64," not in assembled:
                store.pop(uid, None)
                return {"ok": False, "error": "拼出来的不是图片上传"}
            head = assembled.split(";base64,", 1)[0]
            fmt = head[len("data:image/"):].strip().lower() if head.startswith("data:image/") else ""
            if fmt == "jpg":
                fmt = "jpeg"
            if fmt not in ("jpeg", "png", "webp"):
                store.pop(uid, None)
                return {"ok": False, "error": "只支持 JPG / PNG / WebP 图片"}
            if len(assembled) > MAX_WARDROBE_IMAGE_DATA_CHARS:
                store.pop(uid, None)
                return {"ok": False, "error": "图片太大（最大 5MB）"}
            try:
                raw_bytes = base64.b64decode(assembled.split(";base64,", 1)[1], validate=False)
            except Exception:  # noqa: BLE001
                store.pop(uid, None)
                return {"ok": False, "error": "图片数据损坏，请重新选择"}
            if not raw_bytes or len(raw_bytes) > MAX_WARDROBE_IMAGE_BYTES:
                store.pop(uid, None)
                return {"ok": False, "error": "图片太大（最大 5MB）"}
            # ★ N-07（2026-12-31）：衣柜逆向上传补齐图片文件头魔数校验
            if not self._looks_like_image_bytes(raw_bytes, fmt):
                store.pop(uid, None)
                return {"ok": False, "error": "图片数据损坏，请重新选择"}
            # ★ N-06：拼完即释放分片字典（旧版 data 与 chunks 同时留着 ≈ 双份内存）
            entry.pop("chunks", None)
            entry["data"] = assembled
            entry["bytes"] = len(raw_bytes)
            entry["total"] = total
            entry["at"] = now
        return {"ok": True, "done": done, "received": len(entry.get("chunks") or {}) if not done else total, "total": total}

    def _wardrobe_image_take(self, upload_id: str) -> Tuple[str, str, str]:
        """取逆向区暂存图片：返回 (格式, base64, 错误文案)。不在这里删，由调用方成功后消费。"""
        uid = str(upload_id or "").strip()
        if not uid:
            return "", "", ""
        store = getattr(self, "_wardrobe_image_uploads", None)
        # ★ N-06：取用时也清过期项（不再只在下次上传时才清）
        self._upload_stage_cleanup(store)
        entry = store.get(uid) if isinstance(store, dict) else None
        if not entry or not entry.get("data"):
            return "", "", "图片上传没完成或已过期，请重新选择图片"
        data_uri = str(entry["data"])
        prefix, _, b64 = data_uri.partition(";base64,")
        fmt = prefix[len("data:image/"):].strip().lower() if prefix.startswith("data:image/") else ""
        if fmt == "jpg":
            fmt = "jpeg"
        if fmt not in ("jpeg", "png", "webp") or not b64:
            return "", "", "只支持 JPG / PNG / WebP 图片"
        return fmt, b64, ""

    async def shell_wardrobe_recommend(
        self, description: str = "", outfit_id: str = "", prompt_style: str = "sfw",
        gender: str = "", age: str = "", preset_name: str = "", image_upload_id: str = "",
        person_name: str = "",
    ) -> Dict[str, Any]:
        """衣橱「AI 推荐」：按用户描述（和 / 或逆向区图片）填出造型五项（+ 新造型名字）。

        - outfit_id 非空 = 修改老内容：以该造型现有五要素为底，结合描述 / 图片补充改写；
        - outfit_id 为空 = 添加新内容：新起一个名字，与衣橱现有名字重名时本地加数字后缀。
        - prompt_style = 控制台衣橱尺度单选（sfw / nsfw）：sfw 读 SFW 模板、nsfw 读 NSFW 模板
          （两份完整模板，互不拼接）；与聊天室页面的 18禁总阀严格分流、互不影响。
        - gender / age = 控制台衣橱 AI 行性别 / 年龄下拉的偏好（"" = 未指定）：文字模式传给模型并按 prefs 优先、
          解析后本地再兜底对齐；图片模式不交给模型分析，直接作为结果的性别 / 年龄（空白即空白）。
        - preset_name = 逆向区「预设造型名字」输入框（"" = 没填）：有值严格照搬（修改模式等于改名），
          没值修改模式保持原名、新增模式由模型起名并本地去重。
        - image_upload_id = 逆向区图片分片上传后的 upload_id（"" = 纯文字模式）：取暂存图片一起发给模型，
          只分析身材 / 发型 / 服装三要素；成功才消费暂存、失败保留以便直接重试。
        - person_name = 预设人物名字（2027-01-01，"" = 没传）：人格「生成对应造型」时由「机器人昵称」
          传入并严格照搬（同一人物的多套造型同名）；没传时由模型按模板自行起名（修改模式默认保留原值）。
        只返回建议值，不直接落库；前端回填操作区后走自动保存。
        """
        from .wardrobe_optimizer import recommend_outfit

        desc = str(description or "").strip()
        img_uid = str(image_upload_id or "").strip()
        image_fmt, image_b64, image_err = self._wardrobe_image_take(img_uid)
        if image_err:
            return {"ok": False, "error": image_err}
        if not desc and not image_b64:
            return {"ok": False, "error": "先写一句你想要的造型描述，或者选一张图片，再点 AI 推荐"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，读不到衣橱"}
        oid = str(outfit_id or "").strip()
        existing = None
        if oid:
            existing = await self._alread(ledger.get_wardrobe_outfit, oid)
            if not existing:
                return {"ok": False, "code": "not_found", "error": "这个造型已经不存在了，刷新一下页面吧"}
        outfits = await self._alread(ledger.list_wardrobe_outfits) or []
        names = [str((o or {}).get("name") or "") for o in outfits]
        ok, payload = await recommend_outfit(
            self._plugin,
            desc,
            mode="update" if existing else "create",
            existing=existing,
            existing_names=names,
            prompt_style=prompt_style,
            gender=gender,
            age=age,
            preset_name=preset_name,
            preset_person_name=person_name,
            image_base64=image_b64,
            image_format=image_fmt,
        )
        if not ok:
            return {"ok": False, "error": payload}
        if img_uid:
            store = getattr(self, "_wardrobe_image_uploads", None)
            if isinstance(store, dict):
                store.pop(img_uid, None)
        return {"ok": True, **payload}

    # ── 人格库（2026-12-29）：七要素人格预设（全局一份，所有 Bot 共用） ──
    # 需求文档《人格功能说明》：
    # - 控制台「人格」页只管配置（增 / 改 / 删 / 许愿池），不显示任何 Bot 的使用情况；
    # - 聊天室「身份与人格」页的下拉框只做「套用」：把七要素复制进这只 Bot 的当前人格
    #   （写宿主 bot_config.toml，见 personality_store）；两边不联动；
    # - 宿主「备用表达风格」不纳入：不展示 / 不编辑 / 不生成 / 套用不动。

    _PERSONALITY_NAME_MAX = 60
    _PERSONALITY_NICKNAME_MAX = 60
    _PERSONALITY_TEXT_MAX = 8000

    def _clean_personality_fields(self, payload: Any) -> Tuple[Dict[str, str], str]:
        """从 JSON 字典里取七要素（只取认识的键，去掉首尾空格）；返回 (字段, 错误文案)。"""
        if not isinstance(payload, dict):
            return {}, "人格内容格式不对（应为字段字典）"
        fields: Dict[str, str] = {}
        for key in PERSONALITY_ELEMENTS:
            if key in payload:
                fields[key] = str(payload.get(key) or "").strip()
        name = fields.get("name", "")
        if len(name) > self._PERSONALITY_NAME_MAX:
            return {}, f"人格名字太长了（最多 {self._PERSONALITY_NAME_MAX} 字）"
        if len(fields.get("nickname", "")) > self._PERSONALITY_NICKNAME_MAX:
            return {}, f"机器人昵称太长了（最多 {self._PERSONALITY_NICKNAME_MAX} 字）"
        for key in ("persona", "behavior_style", "reply_style", "group_chat_prompt", "private_chat_prompt"):
            if len(fields.get(key, "")) > self._PERSONALITY_TEXT_MAX:
                return {}, f"内容太长了（单项最多 {self._PERSONALITY_TEXT_MAX} 字），精简一下再保存"
        return fields, ""

    @staticmethod
    def _personality_content_hash(preset: Any) -> str:
        """七要素（按 PERSONALITY_ELEMENTS 顺序、逐项 strip）的 FNV-1a 指纹。

        ★ N-02（2026-12-31）：用 UTF-16 码元逐位算，前端 ``charCodeAt`` 同款，
        用于「列表只回元信息」时前端仍能判断当前表单 == 哪套预设。
        """
        p = preset if isinstance(preset, dict) else {}
        text = "\x1f".join(
            str(p.get(key) or "").strip() for key in PERSONALITY_ELEMENTS
        )
        raw = text.encode("utf-16-le")
        h = 2166136261
        for i in range(0, len(raw), 2):
            cu = raw[i] | (raw[i + 1] << 8)
            h ^= (cu & 0xFFFF)
            h = (h * 16777619) & 0xFFFFFFFF
        return f"{h:08x}"

    @classmethod
    def _personality_meta(cls, preset: Any) -> Dict[str, Any]:
        """★ N-02：列表/下拉只回元信息（不带七要素全文），详情另走 personality_detail。"""
        p = preset if isinstance(preset, dict) else {}
        return {
            "preset_id": str(p.get("preset_id") or ""),
            "name": str(p.get("name") or ""),
            "nickname": str(p.get("nickname") or ""),
            "created_at": str(p.get("created_at") or ""),
            "updated_at": str(p.get("updated_at") or ""),
            "content_hash": cls._personality_content_hash(p),
        }

    @classmethod
    def _personality_meta_list(cls, presets: Any) -> List[Dict[str, Any]]:
        return [cls._personality_meta(p) for p in (presets or []) if isinstance(p, dict)]

    async def shell_personality_list(self) -> Dict[str, Any]:
        """读取人格库里的全部人格元信息（按创建顺序；全文按需走 personality_detail）。"""
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，读不到人格库"}
        presets = await self._alread(ledger.list_personality_presets)
        if not isinstance(presets, list):
            return {"ok": False, "error": "读取人格库失败"}
        return {"ok": True, "presets": self._personality_meta_list(presets)}

    async def shell_personality_detail(self, preset_id: str = "") -> Dict[str, Any]:
        """★ N-02：按需读取单套人格的七要素全文（列表接口只回元信息）。"""
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，读不到人格库"}
        pid = str(preset_id or "").strip()
        if not pid:
            return {"ok": False, "error": "没有选中要读取的人格"}
        preset = await self._alread(ledger.get_personality_preset, pid)
        if not preset:
            return {"ok": False, "code": "not_found", "error": "这套人格已经不存在了，刷新一下页面吧"}
        return {"ok": True, "preset": preset}

    async def shell_personality_save(self, preset_id: str = "", preset_json: str = "") -> Dict[str, Any]:
        """保存人格库预设：preset_id 为空 = 新增；否则改写对应人格。

        「当前人设」（名字）必填（空名不保存）；与已有人格重名时不保存、不覆盖旧人格，
        返回 code=duplicate_name 供前端提示。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，写不了人格库"}
        try:
            payload = json.loads(preset_json or "{}")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"人格内容不是合法 JSON：{exc}"}
        fields, err = self._clean_personality_fields(payload)
        if err:
            return {"ok": False, "error": err}
        name = fields.get("name", "")
        if not name:
            return {"ok": False, "code": "empty_name", "error": "先给这套人格起个名字才会保存"}
        pid = str(preset_id or "").strip()
        try:
            if pid:
                saved = await self._alwrite(ledger.update_personality_preset, pid, fields)
            else:
                saved = await self._alwrite(ledger.create_personality_preset, fields)
        except ValueError as exc:
            reason = str(exc)
            if reason == "duplicate_name":
                return {"ok": False, "code": "duplicate_name",
                        "error": f"已经有一个叫「{name}」的人格了，换个名字吧"}
            if reason == "not_found":
                return {"ok": False, "code": "not_found", "error": "这套人格已经不存在了，刷新一下页面吧"}
            return {"ok": False, "error": f"保存人格失败：{reason}"}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][人格库] 保存失败：%r", exc)
            return {"ok": False, "error": f"保存人格失败：{exc}"}
        presets = await self._alread(ledger.list_personality_presets) or []
        return {"ok": True, "preset": saved, "presets": self._personality_meta_list(presets)}

    async def shell_personality_delete(self, preset_id: str = "") -> Dict[str, Any]:
        """删除人格库里的一个人格（任何 Bot 的当前人格不受影响）。"""
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，删不了人格"}
        pid = str(preset_id or "").strip()
        if not pid:
            return {"ok": False, "error": "没有选中要删除的人格"}
        try:
            deleted = bool(await self._alwrite(ledger.delete_personality_preset, pid))
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][人格库] 删除失败：%r", exc)
            return {"ok": False, "error": f"删除人格失败：{exc}"}
        presets = await self._alread(ledger.list_personality_presets) or []
        return {"ok": True, "deleted": deleted, "presets": self._personality_meta_list(presets)}

    async def shell_personality_recommend(
        self, description: str = "", preset_id: str = "", prompt_style: str = "sfw",
        identity_prefix: str = "",
    ) -> Dict[str, Any]:
        """人格「许愿池」：按用户描述写出一套七要素人格。

        - preset_id 非空 = 修改老内容：以该人格现有七要素为底，结合描述改写，名字不变；
        - preset_id 为空 = 添加新内容：新起一个名字，与人格库现有名字重名时本地加数字后缀；
        - prompt_style = 随机区风格下拉（sfw / nsfw）：nsfw 时给大模型追加「NSFW 尺度补充」，sfw 维持现状。
        只返回建议值，不直接落库；前端回填操作区后走自动保存。
        """
        from .personality_optimizer import recommend_personality

        desc = str(description or "").strip()
        if not desc:
            return {"ok": False, "error": "先写一句你想要的人格描述，再点 AI 推荐"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，读不到人格库"}
        pid = str(preset_id or "").strip()
        existing = None
        if pid:
            existing = await self._alread(ledger.get_personality_preset, pid)
            if not existing:
                return {"ok": False, "code": "not_found", "error": "这套人格已经不存在了，刷新一下页面吧"}
        presets = await self._alread(ledger.list_personality_presets) or []
        names = [str((p or {}).get("name") or "") for p in presets]
        ok, payload = await recommend_personality(
            self._plugin,
            desc,
            mode="update" if existing else "create",
            existing=existing,
            existing_names=names,
            prompt_style=prompt_style,
            identity_prefix=identity_prefix,
        )
        if not ok:
            return {"ok": False, "error": payload}
        return {"ok": True, **payload}

    # ── 每只 Bot 的当前人格（2026-12-29）：聊天室「身份与人格」页的读写 ──
    # 权威来源：直接读 / 写这只 Bot 自己的 config/bot_config.toml（personality_store），
    # 宿主 600ms 热重载 ⇒ 改完下一次回复起生效。只按 bot_id 认 Bot（正常 / 傀儡都适用）。

    async def _bot_config_path_for(self, bot_id: str) -> Tuple[Optional[Path], str]:
        """bot_id → 这只 Bot 的 bot_config.toml 路径（经宿主名单拿它的工作目录）。"""
        bid = str(bot_id or "").strip()
        if not bid:
            return None, "没有指定是哪只 Bot"
        workspace = self._workspace()
        if workspace is None:
            return None, "找不到工作区根，读不到 Bot 配置"
        roster = await self._real_roster()
        entry = next((e for e in roster if str(e.get("bot_id") or "") == bid), None)
        if entry is None:
            return None, "宿主名单里找不到这只 Bot"
        try:
            path = bot_config_path(workspace, str(entry.get("directory") or "."))
        except Exception as exc:  # noqa: BLE001
            return None, f"定位这只 Bot 的配置文件失败：{exc}"
        if not path.is_file():
            return None, f"这只 Bot 的配置文件不存在：{path}"
        return path, ""

    async def shell_bot_personality_get(self, bot_id: str = "") -> Dict[str, Any]:
        """读某只 Bot 的当前人格七要素 + 人格库全部预设（身份与人格页下拉框用）。"""
        bid = str(bot_id or "").strip()
        path, err = await self._bot_config_path_for(bid)
        if err or path is None:
            return {"ok": False, "error": err or "定位不到 Bot 配置"}
        try:
            personality = await asyncio.to_thread(read_bot_personality, path)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][人格] 读取当前人格失败（bot=%s）：%r", bid[:12], exc)
            return {"ok": False, "error": f"读取当前人格失败：{exc}"}
        ledger = self._ledger()
        presets: List[Dict[str, Any]] = []
        if ledger is not None:
            got = await self._alread(ledger.list_personality_presets)
            if isinstance(got, list):
                # ★ N-02：下拉只需要元信息；全文按需走 personality_detail
                presets = self._personality_meta_list(got)
        return {"ok": True, "bot_id": bid, "personality": personality, "presets": presets}

    async def shell_bot_personality_save(
        self, bot_id: str = "", personality_json: str = ""
    ) -> Dict[str, Any]:
        """保存某只 Bot 的当前人格七要素（写回它的 bot_config.toml，改完即生效）。"""
        bid = str(bot_id or "").strip()
        path, err = await self._bot_config_path_for(bid)
        if err or path is None:
            return {"ok": False, "error": err or "定位不到 Bot 配置"}
        try:
            payload = json.loads(personality_json or "{}")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"人格内容不是合法 JSON：{exc}"}
        fields, clean_err = self._clean_personality_fields(payload)
        if clean_err:
            return {"ok": False, "error": clean_err}
        # ★ N-08（2026-12-31）：当前人设名字不能为空（空名会让宿主配置挂不上人设档案）
        if not str(fields.get("name") or "").strip():
            return {"ok": False, "code": "empty_name", "error": "当前人设名字不能为空"}
        if not fields:
            return {"ok": False, "error": "没有可写入的人格字段"}
        try:
            result = await asyncio.to_thread(write_bot_personality, path, fields)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][人格] 写回当前人格失败（bot=%s）：%r", bid[:12], exc)
            return {"ok": False, "error": f"保存人格失败：{exc}"}
        if not result.get("ok"):
            return {"ok": False, "error": f"保存人格失败：{result.get('reason') or '未知原因'}"}
        changed = bool(result.get("changed"))
        if changed:
            # 改名 / 改人设后立即同步成员显示名、人格标签与生图历史来源名（不等下一轮轮询）
            try:
                await self._sync_real_members()
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][人格] 保存后同步成员显示名失败（bot=%s）：%r", bid[:12], exc)
        try:
            personality = await asyncio.to_thread(read_bot_personality, path)
        except Exception:  # noqa: BLE001
            personality = {key: str(fields.get(key) or "") for key in PERSONALITY_ELEMENTS}
        return {
            "ok": True,
            "bot_id": bid,
            "changed": changed,
            "personality": personality,
            "display_name": str(personality.get("nickname") or ""),
        }

    async def shell_bot_image_prompt_save(
        self, bot_id: str = "", prompt_language: str = "", prompt_style: str = "",
        multi_scene: bool = True,
    ) -> Dict[str, Any]:
        """保存某 Bot 专属的生图语言/风格/多人场景开关（2026-12-22 加开关）。

        ⚠️ 只改 bot_image_prompt_json 里这一只 Bot 的条目，不动模型分流配置。
        """
        bid = str(bot_id or "").strip()
        if not bid:
            return {"ok": False, "error": "bot_id 不能为空"}
        lang = str(prompt_language or "").strip().lower()
        style = str(prompt_style or "").strip().lower()
        if lang not in {"zh", "en"}:
            return {"ok": False, "error": "提示词语言仅支持 zh 或 en"}
        if style not in {"sfw", "nsfw"}:
            return {"ok": False, "error": "提示词风格仅支持 sfw 或 nsfw"}
        plugin = getattr(self, "_plugin", None)
        if plugin is None:
            return {"ok": False, "error": "插件实例还没就绪，保存不了"}
        try:
            # 2026-12-23：保存前强制按磁盘最新合并（否则旧缓存会把别处刚保存的值覆盖回旧值）
            cfg = await plugin._plugin_config(fresh=True)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][Bot生图] 读配置失败，保存语言/风格中止：%r", exc)
            return {"ok": False, "error": f"读取配置失败：{exc}"}
        chat = cfg.get("chatroom") if isinstance(cfg, dict) else {}
        raw = (chat or {}).get("bot_image_prompt_json", "{}")
        if isinstance(raw, str):
            try:
                mapping = json.loads(raw or "{}")
            except (TypeError, ValueError):
                mapping = {}
        else:
            mapping = raw
        if not isinstance(mapping, dict):
            mapping = {}
        mapping[bid] = {
            "prompt_language": lang, "prompt_style": style,
            "multi_scene": bool(multi_scene),
        }
        try:
            save_fn = getattr(plugin, "save_bot_image_prompt_config", None)
            if not callable(save_fn):
                return {"ok": False, "error": "插件不支持保存生图语言/风格配置"}
            ok = await save_fn(mapping)
            if not ok:
                return {"ok": False, "error": "写配置失败，详见插件日志"}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][Bot生图] 保存语言/风格失败：%r", exc)
            return {"ok": False, "error": f"保存失败：{exc}"}
        return {"ok": True, "bot_id": bid, "prompt_language": lang, "prompt_style": style,
                "multi_scene": bool(multi_scene)}

    # ── 消息层造型更新（2026-12-21）：与生图解耦，任何聊天都可能改造型 ──────

    def _is_pure_user_role(self, member_id: str) -> bool:
        """这个成员是不是「纯我的角色」（用户自己的化身，没有 bot_id）。

        🔴 2026-12-21 用户拍板的红线：**纯我的角色的造型只能由用户在弹窗里手动改**。
        她不是 Bot，可以同时跟任意多只 Bot 私聊 / 群聊 —— 若允许任何一条会话自动改她的
        造型，A Bot 改一次、B Bot 再改一次就乱套了。所以聊天自动更新（source='chat'）
        与生图 LLM 提取这条通道都必须按 kind=user_role 排除。
        """
        member = (self._member_map() or {}).get(str(member_id or "").strip()) or {}
        return str(member.get("kind") or "") == "user_role"

    def note_chat_appearance(self, member_id: str, text: str, speaker_name: str = "") -> None:
        """台词落账本后调用：正则预筛命中才起异步任务判断造型变化。

        ⚠️ 同步秒回（只做词表预筛），LLM 判断丢后台 ⇒ 不阻塞聊天、不阻塞提交。
        ⚠️ 与生图概率 / apply_appearance 完全无关：生图设 0 也照常更新。
        🔴 纯我的角色（kind=user_role）**直接跳过**：她的造型只能手动改，见 `_is_pure_user_role`。
        """
        mid = str(member_id or "").strip()
        if not mid or not text:
            return
        # 🔴 红线：纯我的角色不参与任何自动造型更新（预筛都省掉，零 token）。
        if self._is_pure_user_role(mid):
            return
        try:
            from .imagegen.utils.appearance_chat import prefilter
            if not prefilter(str(text)):
                return
        except Exception as exc:  # noqa: BLE001
            _log.warning("[造型更新] 预筛失败（跳过）：%r", exc)
            return
        try:
            task = asyncio.create_task(
                self._async_chat_appearance(mid, str(text), str(speaker_name or ""))
            )
            bucket = getattr(self, "_appearance_chat_tasks", None)
            if not isinstance(bucket, set):
                bucket = set()
                self._appearance_chat_tasks = bucket
            bucket.add(task)
            task.add_done_callback(bucket.discard)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[造型更新] 起异步任务失败：%r", exc)

    def note_bot_reply_appearance(self, text: str) -> None:
        """Bot 回复落定后调用：找到本 Bot 对应的 member_id，走造型更新通道。

        2026-12-30 图生图 P5：延迟约 1.2 秒再决定 —— 等 after_response 的另一个 hook
        （生图 hook）先登记「本轮要生图」；要生图 ⇒ 本函数不跑文字分析，由生图任务结束后的
        「本幕造型分析」统一处理（有图带图、失败只带文字）；没生图 ⇒ 纯文字走词表预筛 + 文字分析。
        """
        plugin = getattr(self, "_plugin", None)
        bot_id = str(getattr(plugin, "_chatroom_bot_id", "") or "")
        if not bot_id or not text:
            return
        # 2026-12-23：傀儡 Bot 也是 Bot —— 转傀儡只是同一成员行翻 puppet=1。
        # 旧条件「kind=bot 且 puppet=0」会让傀儡的回复永远进不了造型自动更新；
        # 按 bot_id 认（含傀儡行），与其他造型链路同一套选择逻辑。
        mid, name = pick_bot_member(self._member_map() or {}, bot_id)
        if not mid:
            return
        if self._is_pure_user_role(mid):
            return
        try:
            task = asyncio.create_task(
                self._async_bot_reply_appearance(bot_id, mid, str(text), name)
            )
            bucket = getattr(self, "_appearance_chat_tasks", None)
            if not isinstance(bucket, set):
                bucket = set()
                self._appearance_chat_tasks = bucket
            bucket.add(task)
            task.add_done_callback(bucket.discard)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[造型更新] 起异步任务失败：%r", exc)

    async def _async_bot_reply_appearance(
        self, bot_id: str, member_id: str, text: str, speaker_name: str
    ) -> None:
        """Bot 回复的造型分析入口：本轮要生图就跳过（由生图结束后统一做）；否则纯文字分析。

        ★ N-13（2026-12-31）：不再固定 ``sleep(1.2)`` 赌 hook 先后，改为短轮询等待
        「生图 hook 已登记本轮 pending」或「已由生图结束流程处理」标记（最多 2 秒）。
        生图任务 1.2s 内失败/取消并由结束流程做过带文字分析时，靠 handled 标记跳过，
        不会同一句再分析一遍。
        """
        bid = str(bot_id or "").strip()
        want_text = str(text or "").strip()
        deadline = time.monotonic() + 2.0
        pending: Dict[str, Any] = {}
        while True:
            pending = self._find_bot_image_pending(bid, want_text)
            if pending or self._bot_image_handled_recent(bid, want_text):
                break
            if time.monotonic() >= deadline:
                break
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                raise
        if pending or self._bot_image_handled_recent(bid, want_text):
            return
        try:
            from .imagegen.utils.appearance_chat import prefilter
            if not prefilter(str(text)):
                return
        except Exception as exc:  # noqa: BLE001
            _log.warning("[造型更新] 预筛失败（跳过）：%r", exc)
            return
        await self._async_chat_appearance(member_id, text, speaker_name)

    # ── 本幕造型分析（2026-12-30 图生图 P5）：唯一的「收费站」与唯一写回者 ──────
    def _scene_pending(self) -> Dict[Any, Any]:
        bucket = getattr(self, "_bot_image_pending", None)
        if not isinstance(bucket, dict):
            bucket = {}
            self._bot_image_pending = bucket
        return bucket

    def mark_bot_image_pending(
        self, bot_id: str, session_id: str, scene: str, text: str
    ) -> None:
        """生图 hook 起任务时登记：本轮 Bot 回复要生图 → 台词造型分析延后到生图结束后统一做。

        ★ N-05（2026-12-31）：键改为 ``(bot_id, session_id)`` —— 同一 Bot 多条聊天流
        并发出图时各留各的台词/幕，不再单槽互相覆盖。
        """
        bid = str(bot_id or "").strip()
        if not bid or not str(text or "").strip():
            return
        mid, name = pick_bot_member(self._member_map() or {}, bid)
        self._scene_pending()[(bid, str(session_id or "").strip())] = {
            "bot_id": bid, "member_id": mid, "name": name,
            "session_id": str(session_id or ""), "scene": str(scene or ""),
            "text": str(text or ""), "at": time.time(),
        }

    def clear_bot_image_pending(self, bot_id: str, session_id: str = "") -> None:
        bid = str(bot_id or "").strip()
        bucket = self._scene_pending()
        if session_id:
            bucket.pop((bid, str(session_id).strip()), None)
            return
        for key in [k for k in bucket if isinstance(k, tuple) and k[0] == bid]:
            bucket.pop(key, None)

    def _find_bot_image_pending(self, bot_id: str, text: str) -> Dict[str, Any]:
        """按 Bot + 台词文本找本轮生图登记（★ N-05：pending 键为 (bot_id, session_id)）。"""
        bid = str(bot_id or "").strip()
        want = str(text or "").strip()
        if not bid or not want:
            return {}
        for key, val in list(self._scene_pending().items()):
            if not isinstance(val, dict):
                continue
            key_bid = key[0] if isinstance(key, tuple) and key else key
            if str(key_bid or "") != bid:
                continue
            if str(val.get("text") or "").strip() == want:
                return val
        return {}

    def _mark_bot_image_handled(self, bot_id: str, text: str) -> None:
        """★ N-13：记录「这句回复已由生图结束流程处理过」，防文字分析重复跑。"""
        bid = str(bot_id or "").strip()
        want = str(text or "").strip()
        if not bid or not want:
            return
        handled = getattr(self, "_bot_image_handled", None)
        if not isinstance(handled, dict):
            handled = {}
            self._bot_image_handled = handled
        now = time.time()
        handled[(bid, want)] = now
        for key in [k for k, ts in handled.items() if now - float(ts or 0.0) > 120.0]:
            handled.pop(key, None)
        if len(handled) > 64:
            for key in list(handled.keys())[:-32]:
                handled.pop(key, None)

    def _bot_image_handled_recent(self, bot_id: str, text: str) -> bool:
        handled = getattr(self, "_bot_image_handled", None)
        if not isinstance(handled, dict):
            return False
        key = (str(bot_id or "").strip(), str(text or "").strip())
        ts = handled.get(key)
        if ts is None:
            return False
        if (time.time() - float(ts or 0.0)) > 120.0:
            handled.pop(key, None)
            return False
        return True

    async def _push_appearance_notice(self, session_id: str, text: str, detail: str = "") -> None:
        """聊天窗口右上角（panel-head 通知栏，复用 media_notice 通道）提示造型分析失败等。"""
        plugin = getattr(self, "_plugin", None)
        ledger = self._ledger()
        if ledger is None:
            return
        try:
            private_sids = set(getattr(plugin, "_chatroom_private_session_ids", []) or [])
            scope = medianotice_mod.SCOPE_PRIVATE if str(session_id) in private_sids else medianotice_mod.SCOPE_ROOM
            notice = medianotice_mod.build_notice(
                str(text or ""), scope=scope, session_id=str(session_id or ""),
                bot_id=str(getattr(plugin, "_chatroom_bot_id", "") or ""), detail=str(detail or ""),
            )
            await ledger.run(ledger.set_meta, medianotice_mod.META_KEY, medianotice_mod.dumps(notice))
        except Exception as exc:  # noqa: BLE001
            _log.warning("[造型更新] 写造型提示失败：%r", exc)

    @staticmethod
    def _pre_appearance_is_self(plugin: Any, text: str) -> Optional[bool]:
        """2027-01-01：取生图前 resolve_appearance 记下的「是不是画自己」判定。

        返回 True / False；没记录或当时判不出（None）统一返回 None（调用方按「未注入造型」处理）。
        ⚠️ host 侧 resolve_appearance 收到的 description 是 plugin._image_prompt_from_reply(回复正文)
        （去掉【内心独白】、压空白、截断 600 字），这里按同一口径归一化后再查，否则 key 对不上。
        """
        store = getattr(plugin, "_chat_appearance_decisions", None)
        if not isinstance(store, dict):
            return None
        raw = str(text or "")
        norm = re.sub(r"【[^】]*】", " ", raw)
        norm = re.sub(r"\s+", " ", norm).strip()[:600]
        item = store.get(norm)
        if not isinstance(item, dict):
            item = store.get(raw.strip())
        if not isinstance(item, dict):
            return None
        val = item.get("is_self")
        return val if isinstance(val, bool) else None

    async def finish_bot_image_scene(
        self,
        bot_id: str,
        session_id: str,
        scene: str = "",
        *,
        image_uri: str = "",
        ok: bool = False,
    ) -> None:
        """生图任务结束（成功 / 失败 / 取消 / 被拦）后：跑一次「本幕造型分析」并写回。

        - 出图成功：带图分析 → 单人自画像且造型有可见变化 ⇒ 参考图整组换成这张图（当前固定 1 张）+
          按图重写五要素（随剧情变化造型）；造型没变化 ⇒ 参考图与五要素都不动（保持最初参考图稳定）；
          合影 / 非自己 ⇒ 只按文字结论 changed 写回五要素并清空参考图。
        - 没出成图：只带文字分析，changed 就写回五要素并清空参考图（台词里的变化不能丢）。
        - 分析失败：聊天窗口右上角提示「本次造型判断失败」，老数据不动。
        - 纯我的角色直接跳过（红线）。
        """
        plugin = getattr(self, "_plugin", None)
        ledger = self._ledger()
        bid = str(bot_id or "").strip()
        _sid = str(session_id or "").strip()
        # ★ N-05：按 (bot_id, session_id) 取本流登记的那一轮，别 pop 到另一条流的 pending
        pending = self._scene_pending().pop((bid, _sid), None) if bid else None
        if plugin is None or ledger is None:
            return
        mid = str((pending or {}).get("member_id") or "")
        speaker_name = str((pending or {}).get("name") or "")
        text = str((pending or {}).get("text") or "")
        if bid and text.strip():
            # ★ N-13：本句已由生图结束流程接管分析（带图/带文字）⇒ 文字分析通道据此跳过
            self._mark_bot_image_handled(bid, text)
        if not mid and bid:
            mid, speaker_name = pick_bot_member(self._member_map() or {}, bid)
        if not mid or not text.strip():
            return
        if self._is_pure_user_role(mid):
            return
        sess = str(session_id or (pending or {}).get("session_id") or "")
        # ★ N-18（2027-01-01 体检）：本轮已被用户停止 ⇒ 丢弃这轮生成结果的造型/参考图写回
        try:
            _gate_check = getattr(plugin, "_chatroom_check_stop_gate", None)
            if callable(_gate_check) and sess and await _gate_check(sess):
                _log.info(
                    "[造型更新] 本轮已停止 ⇒ 跳过本幕造型分析/写回（member=%s）", mid[-6:]
                )
                return
        except Exception:  # noqa: BLE001
            pass
        ctx = getattr(plugin, "ctx", None)
        if ctx is None:
            return
        has_image = bool(ok and str(image_uri or "").startswith("data:image/"))
        try:
            from .imagegen.utils.scene_appearance import analyze_scene
            from .imagegen.utils.appearance import merge_values

            window = await self._alread(ledger.get_character_appearance, mid)
            if not isinstance(window, dict):
                window = {field: "" for field in APPEARANCE_FIELDS}
            basic = getattr(getattr(plugin, "config", None), "basic", None)
            llm_task = str(getattr(basic, "llm_task_name", "") or "utils")
            try:
                timeout = float(getattr(basic, "llm_timeout_seconds", 60) or 60)
            except (TypeError, ValueError):
                timeout = 60.0
            prompt_style = "sfw"
            try:
                resolver = getattr(plugin, "_resolve_bot_image_prompt", None)
                if callable(resolver) and bid:
                    _lang, style = await resolver(bid)
                    if style in {"sfw", "nsfw"}:
                        prompt_style = style
            except Exception:  # noqa: BLE001
                pass
            decision = await analyze_scene(
                ctx, speaker=speaker_name, text=text, window=window,
                image_uri=(str(image_uri) if has_image else ""),
                prompt_style=prompt_style, llm_task=llm_task, timeout_seconds=timeout,
            )
            if decision is None:
                _log.warning("[造型更新] 本幕造型分析失败（member=%s）", mid[-6:])
                await self._push_appearance_notice(sess, "本次造型判断失败，造型与参考图未改动")
                return
            scene_type = str(decision.get("scene_type") or "") if has_image else ""
            # 2027-01-01 一致性（用户拍板）：生图前 resolve_appearance 已判过「这次是不是画 Bot 自己」。
            # 只有那次判成 True（造型真的注入了提示词）才允许按本次出图写回造型 / 换参考图；
            # 判 False 或判不出（提示词根本没带她的造型）⇒ 收尾不能反过来把她改成图里的样子。
            pre_self = self._pre_appearance_is_self(plugin, text)
            if pre_self is False:
                # 2027-01-01 一致性（用户拍板）：生图前 resolve_appearance 明确判了「这次不是在画她自己」，
                # 提示词根本没带她的造型 ⇒ 收尾一以贯之：本次出图/本幕完全不碰她的造型与参考图。
                _log.info(
                    "[造型更新] 生图前已判定本次不是在画 Bot 自己（造型未注入提示词）⇒ 本幕不更新造型与参考图（member=%s）",
                    mid[-6:],
                )
                return
            if has_image and scene_type == "self" and pre_self is True:
                # 规则 B：单人自画像成功 → 先判断造型相对当前有没有可见变化；
                # 没变化 ⇒ 参考图与五要素都不动（最初的造型最稳，避免每画一张就把参考图换成新图）。
                values = merge_values(window=window, llm=(decision.get("values") or {}))
                window_norm = {field: str(window.get(field) or "").strip() for field in APPEARANCE_FIELDS}
                values_norm = {field: str(values.get(field) or "").strip() for field in APPEARANCE_FIELDS}
                appearance_changed = decision.get("appearance_changed")
                if isinstance(appearance_changed, bool):
                    changed_now = appearance_changed
                else:
                    # 兼容没给 appearance_changed 的旧返回：按五要素文本是否真变判断
                    def _flat(text: str) -> str:
                        return re.sub(r"[\s，,。.;；、:：!！?？\"'“”‘’]+", "", text or "")
                    changed_now = any(
                        _flat(values_norm.get(field)) != _flat(window_norm.get(field))
                        for field in APPEARANCE_FIELDS
                    )
                if any(window_norm.values()) and not changed_now:
                    _log.info("[造型更新] 单人自画像造型未变化：参考图与五要素保持原样（member=%s）", mid[-6:])
                    return
                info = await self._alwrite(ledger.store_ref_image, str(image_uri))
                new_id = str((info or {}).get("media_id") or "")
                if not new_id:
                    await self._push_appearance_notice(sess, "本次参考图保存失败，造型与参考图未改动")
                    return
                refs: List[str] = [new_id]
                # ★ N-10：当前固定 1 张参考图（原先「超过 5 张不替换」的分支恒为假，已删）
                # 2027-01-02：五要素 + 参考图一次写入，历史栈只记一条
                await self._alwrite(ledger.set_character_appearance, mid, values, "chat", ref_images=refs)
                _log.info("[造型更新] 单人自画像造型有变化：参考图已替换为本次出图（member=%s）", mid[-6:])
                return
            if has_image and scene_type == "self":
                _log.info(
                    "[造型更新] 生图前判不出是否画自己（造型可能未注入提示词）⇒ 本次出图不按图写回造型与参考图，仅按文字结论处理（member=%s）",
                    mid[-6:],
                )
            # 合影 / 非自己 / 没出成图：按文字结论 changed 写回五要素并清空参考图
            fields = decision.get("fields") or {}
            if decision.get("changed") and fields:
                await self._alwrite(ledger.set_character_appearance, mid, fields, "chat", ref_images=[])
                _log.info("[造型更新] 本幕造型已更新（%s）：%s", scene_type or "纯文字", list(fields))
        except Exception as exc:  # noqa: BLE001
            _log.warning("[造型更新] 本幕造型分析后台处理失败：%r", exc)

    # ── 2027-01-01：聊天图片放大窗「重制图片」成功后的私人造型更新 ──────
    def note_chat_remake_appearance(
        self, bot_id: str = "", job_id: str = "", prompt: str = "",
        image_uri: str = "", prompt_style: str = "sfw",
    ) -> None:
        """聊天窗口发起的重制图成功后调用：起后台任务，按提示词判是否画自己并写回造型。"""
        plugin = getattr(self, "_plugin", None)
        ledger = self._ledger()
        if plugin is None or ledger is None:
            return
        bid = str(bot_id or "").strip() or str(getattr(plugin, "_chatroom_bot_id", "") or "")
        prompt_text = str(prompt or "").strip()
        image = str(image_uri or "")
        if not bid or not prompt_text or not image.startswith("data:image/"):
            return
        try:
            task = asyncio.create_task(
                self._async_chat_remake_appearance(
                    bid, str(job_id or ""), prompt_text, image,
                    str(prompt_style or "sfw"),
                )
            )
            bucket = getattr(self, "_appearance_chat_tasks", None)
            if not isinstance(bucket, set):
                bucket = set()
                self._appearance_chat_tasks = bucket
            bucket.add(task)
            task.add_done_callback(bucket.discard)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[造型更新] 聊天图片重制：起造型更新任务失败：%r", exc)

    async def _async_chat_remake_appearance(
        self, bot_id: str, job_id: str, prompt: str, image_uri: str, prompt_style: str,
    ) -> None:
        """2027-01-01：聊天窗口重制图成功后的造型更新。

        与聊天生图收尾的「本幕造型分析」同一口径：
        1. 先从重制提示词判断这次是不是在画该 Bot 自己（不是 / 判不出 ⇒ 整个跳过）；
        2. 再看新图是不是单人自画像，相对当前造型有没有可见变化；
        3. 有变化 ⇒ 新图存为参考图并重写五要素（同步写入「随剧情变化」私人造型）；
           没变化 / 非单人自画像 / 分析失败 ⇒ 老数据一律不动。
        """
        plugin = getattr(self, "_plugin", None)
        ledger = self._ledger()
        if plugin is None or ledger is None:
            return
        ctx = getattr(plugin, "ctx", None)
        if ctx is None:
            return
        bid = str(bot_id or "").strip()
        if not bid:
            return
        # 成员表现读（共享账本里含所有 Bot，重制别的 Bot 的图也能认准目标成员）
        member_map: Dict[str, Dict[str, Any]] = {}
        rows = await self._alread(ledger.list_members) or []
        for member in rows if isinstance(rows, list) else []:
            if isinstance(member, dict) and str(member.get("member_id") or ""):
                member_map[str(member.get("member_id"))] = member
        if not member_map:
            member_map = self._member_map() or {}
        mid, speaker_name = pick_bot_member(member_map, bid)
        if not mid:
            _log.info(
                "[造型更新] 聊天图片重制：找不到该 Bot 对应成员，跳过（bot=%s job=%s）",
                bid[-6:], job_id or "?",
            )
            return
        if self._is_pure_user_role(mid):
            return
        try:
            from .imagegen.utils.appearance import decide as decide_appearance
            from .imagegen.utils.appearance import merge_values
            from .imagegen.utils.scene_appearance import analyze_scene

            window = await self._alread(ledger.get_character_appearance, mid)
            if not isinstance(window, dict):
                window = {field: "" for field in APPEARANCE_FIELDS}
            basic = getattr(getattr(plugin, "config", None), "basic", None)
            llm_task = str(getattr(basic, "llm_task_name", "") or "utils")
            try:
                timeout = float(getattr(basic, "llm_timeout_seconds", 60) or 60)
            except (TypeError, ValueError):
                timeout = 60.0
            style = str(prompt_style or "sfw").strip().lower()
            if style not in {"sfw", "nsfw"}:
                style = "sfw"
            # ① 从重制提示词判断是不是画 Bot 自己（判不出 / 不是 ⇒ 不碰私人造型）
            pre = await decide_appearance(
                ctx, description=prompt, window=window,
                llm_task=llm_task, timeout_seconds=timeout,
                log_prefix="[造型更新][聊天重制]",
            )
            if pre is None:
                _log.warning(
                    "[造型更新] 聊天图片重制：提示词造型判断失败 ⇒ 不更新造型与参考图（member=%s job=%s）",
                    mid[-6:], job_id or "?",
                )
                return
            if not pre.get("is_self"):
                _log.info(
                    "[造型更新] 聊天图片重制：提示词判为不是在画 Bot 自己 ⇒ 不更新私人造型（member=%s job=%s）",
                    mid[-6:], job_id or "?",
                )
                return
            # ② 再看新图：只有单人自画像才按图写回（不吃提示词里可能被误读成「换装」的文字结论）
            decision = await analyze_scene(
                ctx, speaker=speaker_name, text="", window=window,
                image_uri=image_uri, prompt_style=style,
                llm_task=llm_task, timeout_seconds=timeout,
                log_prefix="[造型更新][聊天重制]", generation_prompt=prompt,
            )
            if decision is None:
                _log.warning(
                    "[造型更新] 聊天图片重制：新图造型分析失败 ⇒ 不更新造型与参考图（member=%s job=%s）",
                    mid[-6:], job_id or "?",
                )
                return
            scene_type = str(decision.get("scene_type") or "")
            if scene_type != "self":
                _log.info(
                    "[造型更新] 聊天图片重制：新图判为 %s（不是单人自画像）⇒ 不更新私人造型（member=%s job=%s）",
                    scene_type or "未知", mid[-6:], job_id or "?",
                )
                return
            values = merge_values(window=window, llm=(decision.get("values") or {}))
            window_norm = {field: str(window.get(field) or "").strip() for field in APPEARANCE_FIELDS}
            values_norm = {field: str(values.get(field) or "").strip() for field in APPEARANCE_FIELDS}
            appearance_changed = decision.get("appearance_changed")

            def _flat(raw_text: str) -> str:
                return re.sub(r"[\s，,。.;；、:：!！?？\"'“”‘’]+", "", raw_text or "")

            if isinstance(appearance_changed, bool):
                changed_now = appearance_changed
            else:
                changed_now = any(
                    _flat(values_norm.get(field)) != _flat(window_norm.get(field))
                    for field in APPEARANCE_FIELDS
                )
            if any(window_norm.values()) and not changed_now:
                _log.info(
                    "[造型更新] 聊天图片重制：单人自画像造型未变化 ⇒ 五要素与参考图保持原样（member=%s job=%s）",
                    mid[-6:], job_id or "?",
                )
                return
            info = await self._alwrite(ledger.store_ref_image, image_uri)
            new_id = str((info or {}).get("media_id") or "")
            if not new_id:
                _log.warning(
                    "[造型更新] 聊天图片重制：本次参考图保存失败 ⇒ 造型与参考图未改动（member=%s job=%s）",
                    mid[-6:], job_id or "?",
                )
                return
            await self._alwrite(ledger.set_character_appearance, mid, values, "chat", ref_images=[new_id])
            changed_fields = [
                field for field in APPEARANCE_FIELDS
                if _flat(values_norm.get(field)) != _flat(window_norm.get(field))
            ]
            _log.info(
                "[造型更新] 聊天图片重制：单人自画像造型有变化 ⇒ 已写入随剧情变化与参考图（member=%s job=%s 变化字段=%s）",
                mid[-6:], job_id or "?", changed_fields or list(values_norm.keys()),
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning(
                "[造型更新] 聊天图片重制：后台处理失败（member=%s job=%s）：%r",
                mid[-6:], job_id or "?", exc,
            )

    async def _async_chat_appearance(self, member_id: str, text: str, speaker_name: str) -> None:
        """后台：读当前造型 → LLM 判断 → 明确变化才写回 character_appearance。"""
        plugin = getattr(self, "_plugin", None)
        ledger = self._ledger()
        if plugin is None or ledger is None:
            return
        # 🔴 红线二次把关：任务起得再早，落地前也要再确认一次角色类型
        #   （成员表可能刚同步过；纯我的角色一个字节都不许自动写）。
        if self._is_pure_user_role(member_id):
            return
        ctx = getattr(plugin, "ctx", None)
        if ctx is None:
            return
        try:
            from .imagegen.utils.appearance_chat import decide_change
            window = await self._alread(ledger.get_character_appearance, member_id)
            basic = getattr(getattr(plugin, "config", None), "basic", None)
            llm_task = str(getattr(basic, "llm_task_name", "") or "utils")
            try:
                # 2026-12-30：造型变化判断超时 20 → 60 秒（与其余辅助 LLM 统一上限）。
                timeout = float(getattr(basic, "llm_timeout_seconds", 60) or 60)
            except (TypeError, ValueError):
                timeout = 60.0
            decision = await decide_change(
                ctx, text=text, speaker_name=speaker_name, window=window,
                llm_task=llm_task, timeout_seconds=timeout,
            )
            if not decision or not decision.get("changed"):
                return
            fields = decision.get("fields") or {}
            if not fields:
                return
            # 2026-12-30 图生图 P5（规则 A）：台词换装后旧参考图已与造型不符 → 清空该角色自己这一行的参考图
            # 2027-01-02：五要素 + 清空参考图一次写入，历史栈只记一条
            await self._alwrite(ledger.set_character_appearance, member_id, fields, "chat", ref_images=[])
            _log.info("[造型更新] 角色=%s 造型已更新：%s", member_id[-6:], fields)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[造型更新] 后台处理失败：%r", exc)

    async def shell_general_config_get(self) -> Dict[str, Any]:
        """读取「使用页 → 通用」四个模块与语音标签页的当前值（宿主插件配置原始段）。"""
        plugin = getattr(self, "_plugin", None)
        if plugin is None:
            return {"ok": False, "error": "插件实例还没就绪，读不了配置", "config": {}}
        try:
            # 2026-12-23：强制读磁盘最新 —— 前端拿这份结果做「读全量 → 改一项 → 写回」
            # 的合并基数（Bot 生图模型 / 音色路由），缓存旧值会把别处的修改覆盖回去
            cfg = await plugin._plugin_config(fresh=True)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"读取插件配置失败：{exc}", "config": {}}
        if not isinstance(cfg, dict):
            return {"ok": False, "error": "插件配置格式异常", "config": {}}
        sections = {}
        for name in ("plugin", "reply_format", "chatroom", "memory_cross", "voice"):
            section = cfg.get(name)
            section = dict(section) if isinstance(section, dict) else {}
            if name == "voice":
                # 语音页用三级树：把解析好的服务商树和当前路由一起给前端。
                try:
                    from . import tts as _tts
                    section["tree"] = {"providers": _tts.providers_from_config(section)}
                    section["route"] = _tts.describe_route(section)
                except Exception:  # noqa: BLE001
                    section["tree"] = {"providers": []}
            sections[name] = section
        drift = await self.shell_config_drift()
        return {"ok": True, "config": sections, "config_drift": drift}

    async def shell_general_config_save(self, config_json: str = "") -> Dict[str, Any]:
        """保存「使用页 → 通用」四个模块与语音标签页；只接受插件侧白名单字段。"""
        plugin = getattr(self, "_plugin", None)
        if plugin is None:
            return {"ok": False, "error": "插件实例还没就绪，保存不了配置"}
        try:
            patch = json.loads(config_json or "")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"配置内容不是合法 JSON：{exc}"}
        res = await plugin.save_general_plugin_config(patch)
        # 2027-01-02 V-07：语音树保存成功后，清理 reference_audio/ 里超过 7 天
        # 且不再被任何音色引用的孤儿参考音频（只处理插件数据目录内的相对路径）。
        if isinstance(res, dict) and res.get("ok") and isinstance(patch, dict):
            voice_patch = patch.get("voice")
            if isinstance(voice_patch, dict) and isinstance(voice_patch.get("providers_json"), str):
                try:
                    from . import reference_audio
                    refs = reference_audio.reference_files_from_providers_json(voice_patch.get("providers_json"))
                    root = Path(plugin._ensure_data_dir())
                    removed = await asyncio.to_thread(reference_audio.cleanup_unreferenced, root, refs)
                    if removed:
                        _log.info("[聊天室][语音] 已清理未引用的参考音频 %d 个", removed)
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][语音] 清理未引用参考音频失败：%r", exc)
        return res

    async def shell_tts_reference_upload(
        self, upload_id: str, name: str, offset: int, data: str, size: int, final: bool,
    ) -> Dict[str, Any]:
        """上传硅基流动本地素材音色的参考录音到 maiknock 插件数据目录。"""
        plugin = self._plugin
        if plugin is None:
            return {"ok": False, "error": "插件还没就绪"}
        try:
            from . import reference_audio
            root = Path(plugin._ensure_data_dir())
            result = await reference_audio.save_upload(root, upload_id, name, offset, data, size, final)
            return {"ok": True, **result}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    async def shell_tts_preview(self, text: str = "你好呀，我是麦麦。今天也想用声音，和你分享一点小小的快乐。") -> Dict[str, Any]:
        """用当前三级树路由（服务商→模型→音色）合成一句试听音频。"""
        import base64 as _b64

        plugin = getattr(self, "_plugin", None)
        if plugin is None:
            return {"ok": False, "error": "插件实例还没就绪"}
        try:
            raw = await plugin._plugin_config()
            voice_cfg = raw.get("voice") if isinstance(raw, dict) else None
            from . import tts as _tts
            route = _tts.resolve_route(voice_cfg if isinstance(voice_cfg, dict) else {})
            if not str(route.get("api_key") or "").strip():
                return {"ok": False, "error": "当前服务商还没填 API Key"}
            audio = await _tts.synthesize(
                str(text or "你好呀，我是麦麦。今天也想用声音，和你分享一点小小的快乐。"),
                route,
                data_dir=plugin._ensure_data_dir(),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"试听失败：{exc}"}
        mime = "audio/wav" if route.get("response_format") == "mp3" else "audio/wav"
        if str(route.get("response_format") or "").lower() in ("mp3", "mpeg"):
            mime = "audio/mpeg"
        uri = "data:%s;base64,%s" % (mime, _b64.b64encode(audio).decode("ascii"))
        route_info = _tts.describe_route(voice_cfg if isinstance(voice_cfg, dict) else {})
        raw_id = hashlib.sha256(uri.encode("utf-8")).hexdigest()[:32]
        self._tts_preview_media = getattr(self, "_tts_preview_media", {}) or {}
        now = time.time()
        self._tts_preview_media = {
            key: item for key, item in self._tts_preview_media.items()
            if now - float(item.get("at") or 0) < 600
        }
        self._tts_preview_media[raw_id] = {"uri": uri, "at": now}
        if len(self._tts_preview_media) > 4:
            oldest = sorted(self._tts_preview_media, key=lambda key: self._tts_preview_media[key]["at"])
            for key in oldest[:-4]:
                self._tts_preview_media.pop(key, None)
        return {
            "ok": True,
            "media_id": f"tts-preview:{raw_id}",
            "chunks": media_chunk_count(uri),
            "route": route_info,
        }

    async def shell_add_my_role(
        self,
        display_name: str,
        avatar: str = "",
        persona_label: str = "",
    ) -> Dict[str, Any]:
        """在**上游**「我的角色」里新建一个角色。

        上游登记过的角色，下游（房间群员、剧本框的角色下拉）才选得到。
        """
        clean = (display_name or "").strip()[:24]
        if not clean:
            return {"ok": False, "error": "角色名字不能为空"}
        if any(member["display_name"] == clean for member in self._member_pool()):
            return {"ok": False, "error": f"请勿重复使用「{clean}」"}

        self._custom_counter += 1
        # ⚠️ 唯一 id（2026-11-30）：不再用 custom_001 这种会复用的递增号，
        #    否则删掉重建同名角色会接上旧聊天流/旧记忆。sort_order 仍用计数器。
        member_id = self._new_custom_member_id("custom")
        member = {
            "member_id": member_id,
            "kind": "user_role",
            "display_name": clean,
            "persona_label": (persona_label or "").strip()[:24] or "自建角色",
            "sort_order": 100 + self._custom_counter,
            "status": None,
            "status_label": "我饰演",
            "bot_id": None,
            "bot_name": None,
            "avatar": (avatar or "").strip() or "🧑",
            "editable": True,
            "custom": True,
            # ⚠️ 平台身份（2026-11-27 修复）：「我的角色」面板新建走这条路，
            #    不是 shell_create_member（上一条路已修）。漏了这两项 ⇒ 私聊发言
            #    报「发言角色没有账号（平台身份缺失）」。与预置口径一致：
            #    account = user.custom_001（account_of(member_id)），member_id 稳定不裂名片。
            "platform": DEFAULT_PLATFORM,
            "account": account_of(member_id),
        }
        self._members[member_id] = member
        self._my_role_order.append(member_id)
        return {
            "ok": True,
            "my_roles": self._my_role_list(),
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
            "created": member,
        }

    async def shell_add_peer(self, bot_id: str) -> Dict[str, Any]:
        """把宿主**受管 Bot**加进上游「私聊对象」。

        可选范围只有受管 Bot —— 不能凭空造一个没有的 Bot。
        已经加过的会明确告诉你。两种模式统一走真实名单（2026-12-01）；
        账本同步写回 ⇒ 刷新后仍能恢复。
        """
        return await self._real_add_peer(bot_id)

    async def _real_add_peer(self, bot_id: str) -> Dict[str, Any]:
        """real 模式：把真实名单里的某个 Bot 加进「私聊对象」（**按需建群员**）。"""
        _roster = await self._real_roster()
        entry = next((e for e in _roster if e["bot_id"] == bot_id), None)
        if entry is None:
            return {"ok": False, "error": f"这不是受管 Bot：{bot_id}"}
        if not entry["selectable"]:
            return {
                "ok": False,
                "error": f"{entry['bot_name']} 现在不可接入（{entry['status_label']}）",
            }
        member_id = f"bot_{bot_id}"
        if member_id in self._peer_order:
            return {"ok": False, "error": f"{entry['bot_name']} 已经在私聊对象里了"}
        profile = await self._load_bot_profile(bot_id) or {}
        member = {
            "member_id": member_id,
            "kind": "bot",
            "display_name": profile.get("display_name") or entry["bot_name"],
            "persona_label": profile.get("persona_label") or entry["bot_name"],
            "sort_order": 100 + len(self._peer_order),
            "status": entry["status"],
            "status_label": entry["status_label"],
            "bot_id": bot_id,
            "bot_name": entry["bot_name"],
            "platform": DEFAULT_PLATFORM,
            "account": f"bot.{bot_id}",
            "avatar": "🤖",
            "editable": False,
            "custom": True,
        }
        self._members[member_id] = member
        self._peer_order.append(member_id)
        return {
            "ok": True,
            "peers": self._peer_list(),
            "managed_bots": await self._managed_bot_list(),
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
            "created": member,
        }

    async def shell_convert_bot_to_puppet(self, member_id: str) -> Dict[str, Any]:
        """2026-12-12：把一只麦麦 Bot「剪切」进「我的角色」窗口（傀儡 Bot）。

        ★ 语义（用户拍板）：傀儡 Bot **就是原来那只 Bot 本体** —— 让它进入
        「我的角色」窗口，而不是新造一套 Bot。所以这里只翻 ``puppet`` 标记，
        kind / bot_id / bot_name / 人设 / 头像 / 记忆全部原封不动，恢复时翻回来即可。
        """
        member = self._member_map().get(str(member_id or ""))
        if member is None or member.get("kind") != "bot" or not member.get("bot_id"):
            return {"ok": False, "error": "只能把麦麦 Bot 转成傀儡 Bot"}
        if member.get("puppet"):
            return {"ok": False, "error": "这只 Bot 已经是傀儡 Bot 了"}
        if await self._bot_reply_inflight(member.get("bot_id")):
            return {"ok": False, "error": "这只 Bot 正在回复中，等这次回复结束再切换身份"}
        try:
            await self._clear_bot_stream_prefs(member.get("bot_id"))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"转换身份失败：{exc}"}
        member["puppet"] = True
        # 2026-12-12：打上常驻标记 —— 一旦当过傀儡，宿主聊天流 + 相通组成员
        # 永久保留（还原成普通 Bot 时也不清除，见 shell_restore_puppet_to_bot）。
        member["puppet_pin"] = True
        return {
            "ok": True,
            "my_roles": self._my_role_list(),
            "peers": self._peer_list(),
            "managed_bots": await self._managed_bot_list(),
            "member_pool": [await self._resolve_member(m) for m in self._member_pool()],
            "rooms": self._rooms,
        }

    async def shell_restore_puppet_to_bot(self, member_id: str) -> Dict[str, Any]:
        """2026-12-12：把傀儡 Bot「还原」回「麦麦Bot」窗口（只翻 puppet 标记）。

        ⚠️ ``puppet_pin`` **不清** —— 这条 Bot 的宿主聊天流和相通组成员是
        常驻的，还原只是显示归属回到「麦麦Bot」，流本身不删（用户拍板）。

        ⚠️ 2026-12-12 用户拍板：**还在房间里时不给解除**（前端的「回到麦麦Bot」
        按钮同时隐藏，这里是后端兜底）—— 解除要按「先退出房间 → 再解除」的顺序，
        否则群里一个成员的身份在半路变了，房间名单和她此刻的样子对不上。
        """
        member = self._member_map().get(str(member_id or ""))
        if member is None or not member.get("puppet"):
            return {"ok": False, "error": "这个角色不是傀儡 Bot"}
        # ⚠️ ``self._rooms`` 在这里就是**账本实时**的：api 层对改动类操作先跑
        #    ``refresh_before_write()``（= 重新读账本覆盖内存态）⇒ 别的进程
        #    刚把她加进房间，这里立刻看得到。
        still_in = [
            str(room.get("name") or room.get("room_id") or "")
            for room in self._rooms
            if str(member_id) in (room.get("member_ids") or [])
        ]
        if still_in:
            return {"ok": False, "error": "她还在房间里，先把她移出房间再来"}
        if await self._bot_reply_inflight(member.get("bot_id")):
            return {"ok": False, "error": "这只 Bot 正在回复中，等这次回复结束再切换身份"}
        try:
            await self._clear_bot_stream_prefs(member.get("bot_id"))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"还原身份失败：{exc}"}
        member["puppet"] = False
        # puppet_pin 保持 True，不动 —— 保证建流/相通组清单仍认它。
        # ★ 2026-12-12：还原 = 变回正常 Bot ⇒ 清掉它私聊流的「按流禁言」规则，
        #   否则它当傀儡期间设的 paused=true 会残留，导致还原后私聊被静默吞掉
        #   （用户硬要求：还原后的 Bot 私聊必须恢复正常回复）。只删 bot.* 规则。
        clear_hook = getattr(self._plugin, "_chatroom_clear_puppet_private_pauses", None)
        if clear_hook is not None:
            try:
                await clear_hook()
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 还原后清除私聊禁言失败：%r", exc)
        return {
            "ok": True,
            "my_roles": self._my_role_list(),
            "peers": self._peer_list(),
            "managed_bots": await self._managed_bot_list(),
            "member_pool": [await self._resolve_member(m) for m in self._member_pool()],
            "rooms": self._rooms,
        }

    async def _bot_reply_inflight(self, bot_id: Any) -> bool:
        """2026-12-15 需求文档 3.5：这只 Bot 是否在任一条流里正处于回复在途。"""
        bid = str(bot_id or "").strip()
        ledger = self._ledger()
        if not bid or ledger is None or not hasattr(ledger, "bot_has_inflight_reply"):
            return False
        try:
            return bool(await self._alread(ledger.bot_has_inflight_reply, bid))
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][傀儡] 查在途回复失败（按未在途放行）：%r", exc)
            return False

    async def _clear_bot_stream_prefs(self, bot_id: Any) -> int:
        """2026-12-15 需求文档 3.3：Bot 切换正常/傀儡身份 ⇒ 原身份下的开关值作废。

        开关方向随身份翻转（正常 Bot = 对方回复配图；傀儡 Bot = 替我想我方配图），
        旧值不能带到新身份里；这里把该 Bot 名下所有媒体开关记录清掉。
        """
        bid = str(bot_id or "").strip()
        ledger = self._ledger()
        if not bid or ledger is None or not hasattr(ledger, "clear_stream_prefs_for_bot"):
            return 0
        try:
            n = await self._alwrite(ledger.clear_stream_prefs_for_bot, bid)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][媒体开关] 切换身份时清除旧开关失败（%s）：%r", bid[:12], exc)
            raise RuntimeError(f"清除该 Bot 旧媒体开关失败：{exc}") from exc
        if n:
            _log.info("[聊天室][媒体开关] 身份切换 ⇒ 已清除该 Bot 旧开关 %d 条（%s）", int(n), bid[:12])
        return int(n or 0)

    async def _refresh_peer_status(self) -> None:
        """按真实名单刷新各 Bot 群员的状态（页面拿的是群员上的 status）。"""
        pool = self._member_map()
        for entry in await self._real_roster():
            member = pool.get(f"bot_{entry['bot_id']}")
            if member is None:
                continue
            member["status"] = entry["status"]
            member["status_label"] = entry["status_label"]

    async def _sync_real_members(self) -> None:
        """real 模式：**Bot 群员以真实名单为准**重建。

        三件事：
        1. **同一个 bot_id 的**就地更新（保持 member_id 不变 ⇒ 房间里已有的引用不失效）；
        2. **名单里没有的**（壳阶段那些指向假 bot_id / 已不存在的 bot_id 的 Bot）
           从登记表、上游名单、房间成员里**摘掉** —— 留着就是拿一个不存在的 Bot 充数，
           界面上会出现同名角色出现两次；
        3. **名单里新增的**建一个新成员（显示名取它自己的 ``[bot].nickname``，
           也就是角色名而不是实例名）。

        ⚠️ 「我的角色」（我自建的）不受影响 —— 那是用户自己的角色，不归宿主管。
        """
        # ★ 2026-12-06 方案 A：本方法在成员池有变动时会**整份落盘**（见下方 stale）。
        #    落盘前先把内存对齐账本 —— 否则别的进程刚移出房间的群员会被本进程过期的
        #    内存盖回去（群员复活 / 别的进程新建的角色消失）。
        await self.refresh_before_write()
        roster = await self._real_roster()
        if not roster:
            return
        pool = self._member_map()
        real_by_bot_id = {str(entry["bot_id"]): entry for entry in roster}

        # ① 摘掉名单里没有的 Bot 成员
        #    ⚠️ 斩草除根（2026-12-02）：宿主删了 Bot ⇒ 这里原来只摘名单、不清账本，
        #    发言/投递就成了「孤儿」。member 查不到 + 账本无 speaker_kind 列 ⇒
        #    前端把已删 Bot 的发言误判成「我方」（绿色靠右，像用户自己发的）。
        #    故摘名单的同时，按 bot_id/member_id 反查账本并清掉它的一切残留。
        stale = [
            member_id
            for member_id, member in pool.items()
            if member.get("kind") == "bot"
            and str(member.get("bot_id") or "") not in real_by_bot_id
        ]
        #    (member_id, bot_id) 快照必须在 pool.pop 之前取 —— 否则反查不到身份
        stale_pairs = [
            (member_id, str(pool[member_id].get("bot_id") or ""))
            for member_id in stale
        ]
        # ★ 2026-12-06：名单结构变动就落盘，不再只盯 stale。
        #    新建 Bot 只会「增成员 + 补 peer_order」、没有 stale，旧条件
        #    永远不落盘 ⇒ member 表没有这行 ⇒ 私聊时光机查不到 peer、
        #    账本清理器又把她的发言当孤儿反复清掉（实测新 Bot「测试」）。
        changed = bool(stale)
        for member_id in stale:
            pool.pop(member_id, None)
            self._peer_order = [item for item in self._peer_order if item != member_id]
            for room in self._rooms:
                if member_id in room.get("member_ids", []):
                    room["member_ids"].remove(member_id)

        # ①-b 账本层斩草除根：清掉「已不在宿主名单里的 Bot」在账本里的一切残留。
        #     两类来源一起清：
        #       (a) 本轮刚从 pool 摘掉的 stale Bot；
        #       (b) 历史孤儿 —— member 行早被删、但发言/投递还留在 message 表里的 Bot。
        #           （前端查不到成员 + 账本无 speaker_kind 列 ⇒ 把这些发言误判成「我方」，
        #             绿色靠右、看起来像用户自己发的，2026-12-02 实测。）
        ledger = self._ledger()
        workspace = self._workspace()
        if ledger is not None and workspace is not None:
            ledger_path = Path(default_ledger_path(workspace))
            # 当前仍在宿主名单里的 Bot 的 member_id —— 这些绝不能误删。
            live_bot_mids = {
                str(m.get("member_id") or "")
                for m in pool.values()
                if m.get("kind") == "bot"
                and str(m.get("bot_id") or "") in real_by_bot_id
            }

            def _find_orphan_bots() -> List[Tuple[str, str]]:
                """扫账本：发言还在、但 Bot 已不在真实名单的孤儿 (member_id, bot_id)。

                2026-12-26（阶段二补漏 #9）：原先是「先 DISTINCT 扫全部 speaker，再逐人
                SELECT member」的 N+1；现改单条 LEFT JOIN 一次取回，连接超时对齐 1.5s。
                """
                import sqlite3 as _sq
                found: List[Tuple[str, str]] = []
                if not ledger_path.is_file():
                    return found
                conn = _sq.connect(str(ledger_path), timeout=1.5)
                try:
                    rows = conn.execute(
                        "SELECT DISTINCT m.speaker_member_id, b.bot_id"
                        " FROM message m LEFT JOIN member b"
                        "   ON b.member_id = m.speaker_member_id AND b.kind = 'bot'"
                        " WHERE m.speaker_member_id LIKE 'bot_%'"
                    ).fetchall()
                    for raw, bot_id in rows:
                        mid = str(raw or "")
                        if not mid or mid in live_bot_mids:
                            continue
                        # bot_id 优先取账本 member 表；member 行没了就从 member_id 推
                        bid = str(bot_id or "") or mid[len("bot_"):]
                        found.append((mid, bid))
                finally:
                    conn.close()
                return found

            orphans = await self._alread(_find_orphan_bots)
            # 合并「本轮 stale」+「历史孤儿」，按 member_id 去重，排除仍在名单里的 Bot
            purge_map: Dict[str, str] = {}
            for mid, bid in list(stale_pairs) + list(orphans or []):
                if mid and mid not in live_bot_mids:
                    purge_map[mid] = bid

            def _purge_gone_bot(mid: str, bid: str) -> Dict[str, Any]:
                try:
                    target = cleanup_mod.resolve_target(ledger_path, bid, mid)
                    if not target.get("ok"):
                        return {"ok": False, "errors": target.get("errors") or []}
                    # 复用账本层的完整清理：发言/投递/私聊线程/房间归属/
                    # 错误报告/空段一并清（主库/记忆库归宿主删 Bot 管，不重复动）。
                    res = cleanup_mod._purge_ledger(ledger_path, target)
                    return {
                        "ok": bool(res.get("ok")),
                        "counts": res.get("counts") or {},
                        "errors": res.get("errors") or [],
                    }
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"]}

            for mid, bid in purge_map.items():
                try:
                    result = await self._alwrite(_purge_gone_bot, mid, bid)
                except Exception as exc:  # noqa: BLE001
                    _log.warning(
                        "[聊天室] 清理已删 Bot「%s」残留失败（账本调用异常）：%r", mid, exc
                    )
                    continue
                if result and result.get("ok"):
                    _log.info(
                        "[聊天室] 已斩草除根：宿主名单里没有的 Bot「%s」残留数据 %s",
                        mid, result.get("counts") or {},
                    )
                else:
                    _log.warning(
                        "[聊天室] 清理已删 Bot「%s」残留失败：%s",
                        mid, (result or {}).get("errors") or "未知错误",
                    )

        # ② 名单里的 Bot：能对上就更新，对不上就新建
        # 2026-12-28：记录本轮检测到的改名（bot_id → 新「角色名-实例名」），
        #   循环后统一同步到它名下的生图历史（trial_history.source_bot）。
        renamed_bots: List[Tuple[str, str]] = []
        for entry in roster:
            bot_id = str(entry["bot_id"])
            profile = await self._load_bot_profile(bot_id) or {}
            existing = next(
                (
                    member
                    for member in pool.values()
                    if member.get("kind") == "bot" and str(member.get("bot_id") or "") == bot_id
                ),
                None,
            )
            member_id = existing["member_id"] if existing else f"bot_{bot_id}"
            # ⚠️ 必须在 member.update(next_fields) 之前取旧名（existing 是 pool 里的同一引用）
            old_display = str((existing or {}).get("display_name") or "").strip()
            member = existing or {
                "member_id": member_id,
                "kind": "bot",
                "sort_order": 100 + len(self._peer_order),
                "avatar": "🤖",
                "editable": False,
                "custom": True,
            }
            if existing is None:
                changed = True
            # 2026-12-28：Bot 改名 / 改人设后账本 member 表也要跟着落盘。
            #   以前只有「新增 / 摘除成员」才置 changed ⇒ 配置里改了 nickname 后
            #   这里只改内存、不写库；随后任何改动类操作前的 refresh_before_write
            #   （读账本覆盖内存）又把名字盖回旧值。实测：二号的 bot_config.toml
            #   已改名「尔尔」，但账本 member 行一直是拷贝一号时期的旧名「伊伊」
            #   ⇒ 「麦麦Bot」面板实时读配置显示尔尔，一转进「我的角色」（傀儡行直接
            #   用 member 行的 display_name）就显示成伊伊，看着像错拿了别人的 ID。
            #   显示相关字段与旧值不一致就置 changed（status 不参与，避免心跳状态
            #   变化导致每次 bootstrap 都写账本）。
            next_fields = {
                "display_name": profile.get("display_name") or entry["bot_name"],
                "persona_label": profile.get("persona_label") or entry["bot_name"],
                "bot_id": bot_id,
                "bot_name": entry["bot_name"],
                "platform": DEFAULT_PLATFORM,
                "account": f"bot.{bot_id}",
            }
            if any(
                str(member.get(key) or "") != str(val or "")
                for key, val in next_fields.items()
            ):
                changed = True
            member.update(next_fields)
            # 2026-12-28：Bot 改名 → 记下 (bot_id, 新来源名)。trial_history 的
            #   source_bot 是「角色名-实例名」的写入时快照，改名后旧行不会自己变，
            #   绘图页「来源Bot」下拉框就会残留旧名（实测二号从拷贝一号时期的
            #   「伊伊」改名「尔尔」后，历史里留着「伊伊-麦麦二号」这个选项）。
            new_display = str(next_fields.get("display_name") or "").strip()
            if existing is not None and old_display and new_display and old_display != new_display:
                inst = str(entry.get("bot_name") or "").strip()
                new_source_bot = (
                    (new_display + "-" + inst) if (new_display and inst) else (new_display or inst)
                )
                if new_source_bot:
                    renamed_bots.append((bot_id, new_source_bot))
            member.update(
                {
                    "status": entry["status"],
                    "status_label": entry["status_label"],
                }
            )
            pool[member_id] = member
            # ⚠️ **新 Bot 也要进「私聊对象」上游名单**（2026-12-01 实测 bug）：
            #    房间群员的候选来自 `_peer_list()`，而它遍历的是 `_peer_order`；
            #    这里原来只把新 Bot 放进成员池、不放进顺序表 ⇒ 新建的 Bot
            #    在「群员 → 添加」下拉里永远选不到，私聊对象里却看得到
            #    （私聊列表直接读 registry 真名单，走的是另一条路）。
            #    顺序表与真实名单保持一致：新来的追加到末尾，已有的保持原顺序。
            if member_id not in self._peer_order:
                self._peer_order.append(member_id)
                changed = True

        # ★ 2026-12-04 修「重建 Bot 后陈旧成员死灰复燃」；
        #   ★ 2026-12-06 扩到「新建 Bot 也要落盘」：
        #    上面 ① 摘死 ID / ② 建新成员只改了内存 pool；若本次调用来自 query
        #    （不走 api.py 的写后 persist_state），账本 member 表仍留着旧 ID /
        #    缺着新 ID —— 旧 ID 死灰复燃（时光机投错 Bot），新 ID 永久缺席
        #    （时光机报「私聊对象不可用」+ 清理器把她的发言当孤儿清掉）。
        #    名单结构有变动就立即落盘，保证账本与真实 roster 一致；
        #    稳态（只有 status 等字段刷新）仍不写，避免读路径反复抢锁。
        # 2026-12-28：Bot 改名后，把它名下生图历史的来源名同步成新名（含待发送草稿），
        #   避免绘图页「来源Bot」下拉框残留旧角色名（如「伊伊-麦麦二号」）。
        for renamed_bot_id, new_source_bot in renamed_bots:
            try:
                self._imagegen().trial_sync_source_bot(renamed_bot_id, new_source_bot)
            except Exception as exc:  # noqa: BLE001
                _log.warning(
                    "[聊天室] 同步生图历史来源名失败（bot=%s → %s）：%r",
                    renamed_bot_id, new_source_bot, exc,
                )
        if changed:
            try:
                await self.persist_state()
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 真实名单变动后落盘失败：%r", exc)

    # ── 按 Bot 清理数据（2026-11-30）────────────────────────────────────
    # 用户口径：「Bot 清理之后就回到它没进入过聊天室的状态」。
    # 入口在左栏 Bot 行（群员 / 私聊对象）的「清数据」按钮：
    #   preview → 展示将删什么 → execute（后台任务）→ status 轮询 → 报告。
    # 名单移除复用 shell_remove_member / shell_delete_peer（现成的初创功能），
    # 数据清理复用 forget.py 的软删机制，补齐它们漏掉的投递/监控事件/私聊线程。

    def _cleanup_member(self, member_id: str) -> Dict[str, Any]:
        """校验清理目标：必须是 Bot 成员，且能拿到 bot_id。"""
        member = self._member_map().get(str(member_id or ""))
        if member is None:
            return {"ok": False, "error": f"角色不存在：{member_id}"}
        if member.get("kind") != "bot":
            return {"ok": False, "error": "只能清理 Bot，不能清理「我的角色」"}
        bot_id = str(member.get("bot_id") or "").strip()
        if not bot_id:
            return {"ok": False, "error": "这个 Bot 没有 bot_id，无法定位它的宿主数据"}
        return {"ok": True, "member": member, "bot_id": bot_id}

    def _cleanup_context(self) -> Dict[str, Any]:
        """算出清理需要的工作区 / 账本 / Bot 工作目录。"""
        workspace = self._workspace()
        if workspace is None:
            return {"ok": False, "error": "找不到工作区根，无法清理宿主数据"}
        workspace = Path(workspace)
        ledger_path = Path(default_ledger_path(workspace))
        if not ledger_path.is_file():
            return {"ok": False, "error": f"共享账本不存在：{ledger_path}"}
        return {"ok": True, "workspace": workspace, "ledger_path": ledger_path}

    def _cleanup_bot_dir(self, bot_id: str, workspace: Path) -> Path:
        """目标 Bot 自己的工作目录（只清它自己，别的 Bot 不碰）。"""
        bots = read_bots(workspace)
        for bot in bots:
            if str(bot.get("bot_id") or "") == bot_id:
                return bot_working_dir(workspace, str(bot.get("directory") or "."))
        # 找不到就退回工作区根（一号）—— 报告里会记 warning
        return Path(workspace)

    async def shell_cleanup_preview(self, member_id: str) -> Dict[str, Any]:
        """只读预检：展示「将要删什么」，不写任何数据。"""
        target_check = self._cleanup_member(member_id)
        if not target_check.get("ok"):
            return target_check
        ctx = self._cleanup_context()
        if not ctx.get("ok"):
            return ctx
        member = target_check["member"]
        bot_id = target_check["bot_id"]
        bot_dir = self._cleanup_bot_dir(bot_id, ctx["workspace"])
        ledger = self._ledger()

        def _do() -> Dict[str, Any]:
            target = cleanup_mod.resolve_target(
                ctx["ledger_path"], bot_id, str(member_id)
            )
            report = cleanup_mod.preview_cleanup(
                workspace=ctx["workspace"], ledger_path=ctx["ledger_path"],
                target=target, bot_work_dir=bot_dir,
            )
            report["bot_id"] = bot_id
            report["bot_name"] = str(member.get("display_name") or bot_id)
            report["member_id"] = str(member_id)
            report["warning"] = (
                "预检只统计当前账本/宿主库中有多少数据；实际执行时会再备份并复核一次。"
            )
            return report

        try:
            if ledger is not None and hasattr(ledger, "run"):
                return await ledger.run(_do)
            return _do()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"预检失败：{type(exc).__name__}: {exc}"}

    async def shell_cleanup_bot(self, member_id: str, confirm: bool = False) -> Dict[str, Any]:
        """启动后台清理任务，立刻返回 task_id（避开宿主 10 秒 API 超时）。

        `confirm=True` 由前端二次确认弹窗传进来 —— 没有它一律拒绝启动。
        """
        if not confirm:
            return {"ok": False, "error": "需要二次确认（confirm=true）才能清理"}
        target_check = self._cleanup_member(member_id)
        if not target_check.get("ok"):
            return target_check
        ctx = self._cleanup_context()
        if not ctx.get("ok"):
            return ctx
        import asyncio as _asyncio
        import uuid as _uuid

        task_id = f"cleanup_{_uuid.uuid4().hex[:16]}"
        self._cleanup_tasks[task_id] = {
            "task_id": task_id, "state": "queued", "progress": "",
            "ok": False, "report": None, "error": "",
        }
        self._cleanup_tasks[task_id]["task"] = _asyncio.create_task(
            self._cleanup_worker(
                task_id, member_id, target_check, ctx
            )
        )
        return {"ok": True, "task_id": task_id, "state": "queued"}

    async def _cleanup_worker(
        self, task_id: str, member_id: str, target_check: Dict[str, Any],
        ctx: Dict[str, Any],
    ) -> None:
        """后台任务：备份 → 名单移除 → 账本/宿主库/记忆库清理 → 报告。"""
        slot = self._cleanup_tasks.get(task_id)
        if slot is None:
            return
        slot["state"] = "running"
        member = target_check["member"]
        bot_id = target_check["bot_id"]
        bot_name = str(member.get("display_name") or bot_id)
        ledger = self._ledger()
        workspace: Path = ctx["workspace"]
        ledger_path: Path = ctx["ledger_path"]
        bot_dir = self._cleanup_bot_dir(bot_id, workspace)

        try:
            slot["progress"] = "备份数据库"
            backup_dir = cleanup_mod.make_backup_dir(workspace, bot_id, bot_name)

            def _resolve_and_preview() -> Dict[str, Any]:
                target = cleanup_mod.resolve_target(ledger_path, bot_id, str(member_id))
                if not target.get("ok"):
                    return {"ok": False, "target": target, "errors": target.get("errors")}
                report = cleanup_mod.preview_cleanup(
                    workspace=workspace, ledger_path=ledger_path,
                    target=target, bot_work_dir=bot_dir,
                )
                return {"ok": report.get("ok"), "target": target, "preview": report}

            probe = await ledger.run(_resolve_and_preview) if ledger is not None else _resolve_and_preview()
            if not probe.get("ok"):
                slot.update(state="failed", ok=False,
                            error="；".join(str(e) for e in probe.get("errors") or [])[:500])
                return

            slot["progress"] = "移除名单"
            # ① 名单移除只做「退出房间」：复用 shell_remove_member（初创功能，
            #    只动内存态；由 api 层 persist_state 写回）。
            #    ⚠️ **绝不调 shell_delete_peer** —— 它会把 Bot 从 _peer_order
            #    （私聊对象上游名单）摘掉，而群员面板的添加下拉只从这份名单取候选
            #    ⇒ 清理后 Bot 再也无法加进任何房间（2026-11-30 用户实测踩到）。
            #    「重置数据」= 数据归零 + 退群，Bot 仍留在私聊对象名单里，随时能再加回来。
            removed_rooms: List[str] = []
            for room in list(self._rooms):
                if member_id in (room.get("member_ids") or []):
                    result = await self.shell_remove_member(str(room.get("room_id") or ""), member_id)
                    if result.get("ok"):
                        removed_rooms.append(str(room.get("room_id") or ""))
            # 有些 Bot 是从宿主名单同步来的「候选」，还没进过私聊名单 ——
            # 重置后补回 _peer_order，保证群员面板的添加下拉里一定有它。
            if member_id not in self._peer_order:
                self._peer_order.append(member_id)
            if ledger is not None:
                await self.persist_state()   # 把名单变化先写回账本

            slot["progress"] = "清理数据（备份 + 三层删除）"
            report = await ledger.run(
                cleanup_mod.execute_cleanup,
                workspace=workspace, ledger_path=ledger_path,
                target=probe["target"], bot_work_dir=bot_dir, backup_dir=backup_dir,
            ) if ledger is not None else cleanup_mod.execute_cleanup(
                workspace=workspace, ledger_path=ledger_path,
                target=probe["target"], bot_work_dir=bot_dir, backup_dir=backup_dir,
            )
            report["bot_id"] = bot_id
            report["bot_name"] = bot_name
            report["member_id"] = member_id
            report["removed_from_rooms"] = removed_rooms
            report["preview"] = probe.get("preview") or {}

            # ★ 2026-12-11：重置删掉了「我的角色私聊流 + 房间群流」
            #   （resolve_target 把 user_role 账号全列进删除集合），必须立刻重建，
            #   否则相通组没成员、第一幕注入旁白时 Bot 回复无处投递
            #   （宿主报「未找到聊天流」×N ⇒ 前端显示「不回复」）。
            #   重建失败只记 warning 并写进 report，**不把重置本身的 ok 改成 false**
            #   —— 数据已删成功，失败的是收尾；与 api.py 写操作收尾同款策略。
            #   execute_cleanup 跑在线程池里（同步，不能 await），所以重建放这层 async。
            #   ensure_host_chat_streams 幂等：已存在的跳过、被删的重建+预热+关阀；
            #   ⇒ 刚清空的数据不会被污染。
            try:
                stream_report = await self.ensure_host_chat_streams()
                report["rebuild_streams"] = stream_report
                if not stream_report.get("ok"):
                    report.setdefault("warnings", []).append(
                        "宿主聊天流重建未完全成功：" + str(stream_report.get("error") or "部分失败")[:200]
                    )
            except Exception as exc:  # noqa: BLE001
                report["rebuild_streams"] = {"ok": False, "error": repr(exc)}
                report.setdefault("warnings", []).append("宿主聊天流重建失败：%s" % (exc,))
                _log.warning("[聊天室] 重置后重建聊天流异常：%r", exc)
            # 流齐了再同步相通组（成员范围层），失败同上不推翻重置结果。
            try:
                sg_report = await self.sync_sharing_group()
                report["rebuild_sharing_group"] = sg_report
                if not sg_report.get("ok"):
                    report.setdefault("warnings", []).append(
                        "相通组同步失败："
                        + str(sg_report.get("errors") or sg_report.get("error") or "未知原因")[:200]
                    )
            except Exception as exc:  # noqa: BLE001
                report["rebuild_sharing_group"] = {"ok": False, "error": repr(exc)}
                report.setdefault("warnings", []).append("相通组同步失败：%s" % (exc,))
                _log.warning("[聊天室] 重置后相通组同步异常：%r", exc)

            # 记忆图谱/向量同步：宿主后台循环约每 10 秒消费一条 storage_cleanup_jobs，
            # 完成后把临时 delete_operations 记录收尾删掉；超时则留给宿主继续处理。
            sync_info = report.get("memory_runtime_sync") or {}
            if sync_info.get("operation_id"):
                memory_db = bot_dir / "data" / "a-memorix" / "metadata" / "metadata.db"
                try:
                    import asyncio as _asyncio
                    finalize = cleanup_mod.wait_and_finalize_memory_runtime_sync
                    if ledger is not None and hasattr(ledger, "run"):
                        fin = await ledger.run(
                            finalize, memory_db, str(sync_info["operation_id"]), 25.0
                        )
                    else:
                        fin = await _asyncio.to_thread(
                            finalize, memory_db, str(sync_info["operation_id"]), 25.0
                        )
                    sync_info["final"] = fin
                    if not fin.get("completed"):
                        report.setdefault("warnings", []).append(
                            "记忆图谱/向量同步任务仍在宿主后台处理中"
                            f"（剩余 {fin.get('unfinished', '?')} 条），完成后会自动收敛。"
                        )
                except Exception as exc:  # noqa: BLE001
                    sync_info["final"] = {"ok": False, "error": repr(exc)}
                    report.setdefault("warnings", []).append(
                        "等待记忆图谱/向量同步任务异常：%s" % (exc,)
                    )
                    _log.warning("[聊天室] 重置后等待记忆同步任务异常：%r", exc)

            slot.update(state="done", ok=bool(report.get("ok")), report=report, progress="完成")
            if not report.get("ok"):
                _log.error("[聊天室] 清理 Bot「%s」未完全成功：%s", bot_name,
                           "；".join(str(e) for e in report.get("errors", []))[:500])
        except Exception as exc:  # noqa: BLE001
            slot.update(state="failed", ok=False,
                        error=f"{type(exc).__name__}: {exc}", progress="失败")
            _log.exception("[聊天室] 清理 Bot「%s」异常", bot_name)

    async def shell_cleanup_status(self, task_id: str = "") -> Dict[str, Any]:
        """轮询清理任务状态 / 报告。task_id 为空 = 列最近的任务摘要。"""
        if task_id:
            slot = self._cleanup_tasks.get(str(task_id))
            if slot is None:
                return {"ok": False, "error": f"任务不存在或插件已重载：{task_id}"}
            task = slot.get("task")
            if task is not None and getattr(task, "done", lambda: False)() and not slot.get("report") and not slot.get("error"):
                try:
                    task.result()
                except Exception as exc:  # noqa: BLE001
                    slot.update(state="failed", ok=False, error=f"{type(exc).__name__}: {exc}")
            return {
                "ok": True, "task_id": task_id, "state": slot.get("state"),
                "progress": slot.get("progress"), "ok_done": slot.get("ok"),
                "report": slot.get("report"), "error": slot.get("error"),
            }
        return {
            "ok": True,
            "tasks": [
                {k: v for k, v in slot.items() if k != "task"}
                for slot in self._cleanup_tasks.values()
            ],
        }

    async def cancel_cleanup_tasks(self) -> None:
        """卸载时取消未完成的清理任务（热重载不留孤儿）。"""
        for slot in self._cleanup_tasks.values():
            task = slot.get("task")
            if task is not None and not task.done():
                task.cancel()
        self._cleanup_tasks.clear()

    async def shell_delete_peer(self, member_id: str) -> Dict[str, Any]:
        """从「私聊对象」里删掉一个 Bot（也会从各房间的成员名单里移除）。"""
        member = self._member_map().get(member_id)
        if member is None:
            return {"ok": False, "error": f"角色不存在：{member_id}"}
        if member.get("kind") != "bot":
            return {"ok": False, "error": "只能删「私聊对象」里的 Bot"}
        # 只把「用户自建的角色」从登记表里抹掉；
        # 雏田 / 小樱这种常驻角色只是「暂时不在私聊对象名单里」，
        # 还得留着，否则下拉框里再选一次就找不到了。
        if member.get("custom"):
            self._members.pop(member_id, None)
        self._peer_order = [item for item in self._peer_order if item != member_id]
        for room in self._rooms:
            if member_id in room.get("member_ids", []):
                room["member_ids"].remove(member_id)
        return {
            "ok": True,
            "peers": self._peer_list(),
            "managed_bots": await self._managed_bot_list(),
            "rooms": self._rooms,
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
        }

    async def shell_reorder_my_roles(self, order: Optional[List[str]] = None) -> Dict[str, Any]:
        """把「我的角色」按给定顺序重排；没提到的排到后面，保持相对顺序。"""
        pool = self._member_map()
        given = [
            member_id
            for member_id in (order or [])
            if member_id in pool and pool[member_id].get("kind") == "user_role"
        ]
        rest = [member_id for member_id in self._my_role_order if member_id not in given]
        self._my_role_order = given + rest
        return {
            "ok": True,
            "my_roles": self._my_role_list(),
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
        }

    async def shell_reorder_rooms(self, order: Optional[List[str]] = None) -> Dict[str, Any]:
        """按给定 room_id 顺序重排房间（2026-12-05：拖拽换位置）。
        没提到的房间排到后面，保持相对顺序。_rooms 本身会被 persist_state 写回账本。"""
        given = [rid for rid in (order or []) if any(r.get("room_id") == rid for r in self._rooms)]
        rest = [r.get("room_id") for r in self._rooms if r.get("room_id") not in given]
        by_id = {r.get("room_id"): r for r in self._rooms}
        self._rooms = [by_id[rid] for rid in given + rest if rid in by_id]
        return {"ok": True, "rooms": self._rooms}

    async def shell_reorder_peers(self, order: Optional[List[str]] = None) -> Dict[str, Any]:
        """按给定 member_id 顺序重排「私聊对象」（2026-12-05：拖拽换位置）。
        复用已有 _peer_order（账本持久化），没提到的排到后面。"""
        pool = self._member_map()
        given = [mid for mid in (order or []) if mid in pool and pool[mid].get("kind") == "bot"]
        rest = [mid for mid in self._peer_order if mid not in given]
        self._peer_order = given + rest
        self._peer_order_custom = True
        return {
            "ok": True,
            "peer_order": list(self._peer_order),
            "peer_order_custom": True,
            "managed_bots": await self._managed_bot_list(),
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
        }

    async def shell_reorder_members(
        self, room_id: str = "", order: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """重排某个房间的群员顺序（2026-12-05：群员两组拖拽换位置）。
        order 是完整的 member_ids 新顺序；只按给定列表里存在的 id 重排，
        房间原有但没提到的成员排到后面，避免误删。"""
        room = next((r for r in self._rooms if r.get("room_id") == room_id), None)
        if not room:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        old = list(room.get("member_ids") or [])
        given = [mid for mid in (order or []) if mid in old]
        rest = [mid for mid in old if mid not in given]
        room["member_ids"] = given + rest
        return {"ok": True, "rooms": self._rooms, "member_ids": list(room["member_ids"])}

    async def shell_delete_my_role(self, member_id: str) -> Dict[str, Any]:
        """删除一个「我的角色」= 从舞台撤走 + 彻底遗忘（2026-11-27 用户拍板）。

        ① 聊天室账本：成员表 / 角色顺序 / 所有房间名单（可逆的部分）；
        ①-b 私聊数据：该角色名下所有私聊线程（segment/message/delivery/voice）
           **物理删**（2026-11-28 补缺口 —— 以前只清名单，私聊对话一直堆在账本里）；
        ② 宿主库：通讯录 + 聊天流 + 消息 + 长期记忆（**不可逆**：用户口径
           「删角色 = 彻底遗忘，删出孤儿数据还不如不删」）。

        ⚠️ 清理失败**不静默**：写 ledger.report_error（前端提示栏可见）+ 插件日志，
        返回报告里带 forget.ok / forget.errors，让用户明确知道没删干净。
        """
        member = self._member_map().get(member_id)
        if member is None:
            return {"ok": False, "error": f"角色不存在：{member_id}"}
        if member.get("kind") != "user_role":
            return {"ok": False, "error": "只能删除「我的角色」，Bot 群员不在这里管"}

        # ① 账本层：先算出身份再删（删了 member 就拿不到 account 了）
        ledger = self._ledger()   # ①-b 私聊清理要用（补缺口 2026-11-28）
        account = str(member.get("account") or "")
        platform = str(member.get("platform") or DEFAULT_PLATFORM)
        display_name = str(member.get("display_name") or "")
        self._members.pop(member_id, None)
        self._my_role_order = [item for item in self._my_role_order if item != member_id]
        for room in self._rooms:
            if member_id in room.get("member_ids", []):
                room["member_ids"].remove(member_id)

        # ①-b 私聊数据：物理删该角色名下所有私聊线程（群聊数据不碰）。
        #     ⚠️ 失败不静默：报错到前端提示栏，但名单已经删了 ⇒ 必须让用户知道数据没清干净。
        private_purge: Dict[str, Any] = {"ok": True, "skipped": True}
        # 账本私聊线程与宿主记忆库都不许碰。
        if ledger is not None:
            try:
                private_purge = {
                    "ok": True, "skipped": False,
                    **await ledger.run(ledger.delete_private_threads_for_member, member_id),
                }
            except Exception as exc:  # noqa: BLE001
                private_purge = {"ok": False, "error": str(exc)}
                err_text = f"删除角色「{display_name}」的私聊记录失败：{exc}"
                try:
                    import uuid
                    await ledger.run(ledger.report_error, {
                        "report_id": f"purge_{uuid.uuid4().hex[:16]}",
                        "bot_id": str(getattr(self._plugin, "_chatroom_bot_id", "") or ""),
                        "kind": "purge_failed",
                        "task": "清理私聊记录",
                        "message": err_text,
                        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    })
                except Exception:  # noqa: BLE001
                    pass
                _log.warning("[聊天室] %s", err_text)

        # ② 宿主层：彻底遗忘（遍历所有 Bot 实例的两张库）
        forget_report: Dict[str, Any] = {"ok": True, "skipped": True}
        if account:
            forget_report = await self._forget_account(account, platform, display_name)

        return {
            "ok": True,
            "my_roles": self._my_role_list(),
            "rooms": self._rooms,
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
            "private_purge": private_purge,
            "forget": forget_report,
        }

    @staticmethod
    def _delete_host_sessions_with_fallback(
        workspace: Path, sessions: List[str], bot_ids: List[str], bot_dirs: List[Path]
    ) -> Dict[str, Any]:
        """删宿主聊天流；目标 Bot 未运行（503）时直连各 Bot 主库补删。

        ⚠️ `delete_host_sessions` 遇到停着的 Bot 只记 skipped/not_running（不算失败），
        因为它走不通宿主代理。此时没有 chat_manager 内存缓存可写回 ⇒ 直连数据库删是
        安全的（与删 Bot 流程 `cleanup.py:932` 同款兜底）。不补就留下「角色/房间删了、
        聊天流还在」的孤儿（2026-12-02 用户实测撞到）。
        """
        result = cleanup_mod.delete_host_sessions(
            workspace=workspace, sessions=sessions, bot_ids=bot_ids,
        )
        if result.get("not_running"):
            directs: List[Dict[str, Any]] = []
            for work in bot_dirs:
                direct = cleanup_mod.purge_sessions_direct(
                    work / "data" / "MaiBot.db", sessions
                )
                directs.append(direct)
                if not direct.get("ok"):
                    result.setdefault("errors", []).extend(direct.get("errors") or [])
                    result["ok"] = False
            result["direct_purge"] = directs
        return result

    async def _forget_account(self, account: str, platform: str, display_name: str) -> Dict[str, Any]:
        """按账号彻底遗忘：算 person_id/session_id → 收集别名 → 遍历两库清理。

        同步 SQLite 全部走 ledger.run（线程池）⇒ 不阻塞事件循环。
        失败写 error_report（前端可见）+ logger，返回报告。
        """
        workspace = self._workspace()
        ledger = self._ledger()
        if workspace is None:
            return {"ok": False, "errors": ["找不到工作区根，无法清理宿主数据"], "skipped": False}
        try:
            person_id = hashlib.md5(f"{platform}_{account}".encode()).hexdigest()
            session_id = hashlib.md5(f"{platform}_{account}_private".encode()).hexdigest()
            bots = read_bots(workspace)
            bot_dirs = [bot_working_dir(workspace, str(b.get("directory") or ".")) for b in bots]
            if not bot_dirs:
                bot_dirs = [Path(workspace)]

            def _do() -> Dict[str, Any]:
                # 别名从每个实例的库里捞（一号/二号昵称可能不同，取并集）
                aliases: List[str] = [display_name]
                alias_errors: List[str] = []
                for work in bot_dirs:
                    found, errs = forget.collect_aliases(
                        memory_db=work / "data" / "a-memorix" / "metadata" / "metadata.db",
                        main_db=work / "data" / "MaiBot.db",
                        person_id=person_id, user_id=account,
                    )
                    for item in found:
                        if item not in aliases:
                            aliases.append(item)
                    alias_errors.extend(errs)

                # ★ 2026-12-03 修复「删完又被写回」：先走宿主 DELETE API 清内存缓存。
                #    旧顺序是先 forget_account_all() 直连删库、后调 API —— 等 API
                #    到时库里会话已没 ⇒ 宿主 404 当幂等跳过 ⇒ chat_manager 内存没清
                #    ⇒ 300 秒定时全量写回把删除整批覆盖（19:03 删、19:06 复活的实测）。
                #    改为「API 先（库里还有会话 ⇒ 真删 + 清内存）、直删后（幂等补
                #    记忆库/身份/残留表）」。失败如实上报，不静默。
                def _delete_host_session() -> Dict[str, Any]:
                    return self._delete_host_sessions_with_fallback(
                        workspace=Path(workspace), sessions=[session_id],
                        bot_ids=[str(b.get("bot_id") or "") for b in bots],
                        bot_dirs=bot_dirs,
                    )
                host_result = _delete_host_session()

                res = forget.forget_account_all(
                    workspace=Path(workspace), bot_dirs=bot_dirs,
                    person_id=person_id, user_id=account, session_id=session_id,
                    aliases=aliases,
                )
                if alias_errors:
                    res["errors"].extend(alias_errors)
                    res["ok"] = False
                res["aliases"] = aliases
                # ④ 按流隔离的时间线账本随私聊会话一起删（防孤儿，2026-11-30）
                res["timeline"] = cleanup_mod.forget_timelines(
                    bot_dirs=bot_dirs, sessions=[session_id]
                )
                # ★ 2026-12-04：桌宠日程 JSON 随私聊会话一起删（含孤儿）。
                #    宿主会话的 DELETE API 已在 _do 开头先跑完，这里再删文件
                #    不会被运行中的宿主写回；失败如实并进报告，不静默。
                try:
                    sched_live = cleanup_mod.live_sessions_from_sources(
                        default_ledger_path(Path(workspace)), bot_dirs
                    )
                    res["schedules"] = cleanup_mod.forget_schedules(
                        bot_dirs=bot_dirs, sessions=[session_id],
                        live_sessions=sorted(sched_live),
                        backup_dir=cleanup_mod.make_backup_dir(Path(workspace)) / "schedules",
                    )
                    if not res["schedules"].get("ok"):
                        res["errors"].extend(res["schedules"].get("errors") or [])
                        res["ok"] = False
                except Exception as exc:  # noqa: BLE001
                    res["schedules"] = {"ok": False, "errors": [f"日程清理失败：{exc}"]}
                    res["errors"].append(f"日程清理失败：{exc}")
                    res["ok"] = False
                # ★ 2026-12-03：宿主会话删除结果并进报告（顺序已提前到 _do 开头，
                #    保证 API 先清内存、后直连补删；详见 _delete_host_session 注释）
                res["host_session"] = host_result
                return res

            if ledger is not None and hasattr(ledger, "run"):
                report = await ledger.run(_do)
            else:
                report = _do()   # 兜底：无账本时同步跑（离线场景）

            # ③ 宿主聊天流本身已在 _do() 内先于直连删库处理（2026-12-03 顺序修复）。
            host_result = report.get("host_session") or {"ok": False, "errors": ["宿主删除结果缺失"]}
            # runtime_state 里按会话记的冷却键随私聊会话一起清（防孤儿；失败不挡删除）
            try:
                self._plugin.prune_runtime_sessions([session_id])
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 清理 runtime_state 会话键失败（account=%s）：%r", account, exc)
            if not host_result.get("ok"):
                report.setdefault("errors", []).extend(host_result.get("errors") or [])
                report["ok"] = False
        except Exception as exc:  # noqa: BLE001
            report = {"ok": False, "errors": [f"彻底遗忘异常：{type(exc).__name__}: {exc}"]}

        report["skipped"] = False
        # ⚠️ 失败必须留痕：日志 + 共享账本（前端提示栏可见）
        if not report.get("ok"):
            reason = "；".join(str(e) for e in report.get("errors", []))[:500]
            _log.error("[聊天室] 彻底遗忘失败（account=%s）：%s", account, reason)
            if ledger is not None:
                try:
                    import uuid
                    ledger.report_error({
                        "report_id": f"forget_{uuid.uuid4().hex[:16]}",
                        "bot_id": str(getattr(self._plugin, "_chatroom_bot_id", "") or ""),
                        "kind": "forget_failed",
                        "task": "彻底遗忘",
                        "message": f"删除角色「{display_name}」({account}) 清理失败：{reason}",
                        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    })
                except Exception as exc:  # noqa: BLE001
                    _log.error("[聊天室] 写遗忘失败报告也失败：%r", exc)
        else:
            _log.info(
                "[聊天室] 彻底遗忘完成（account=%s，别名=%s）：%s",
                account, report.get("aliases"), report.get("counts"),
            )
        return report

    async def shell_create_room(self, name: str) -> Dict[str, Any]:
        """新建房间；只存在于内存，插件重载即消失。

        用户输入错误用 ``ok=False`` 返回业务结果，不抛异常——
        宿主会把异常翻译成「插件 API 执行失败」，反而看不出错在哪。
        """
        clean = (name or "").strip()[:40]
        if not clean:
            return {"ok": False, "error": "房间名不能为空"}
        self._room_counter += 1
        room = {
            # ⚠️ **id 用毫秒时间戳**（2026-11-26）：原来是「递增号」——
            #    用户「删了全部重来」+ 重载后计数器归零，新房间会撞上已删房间的
            #    旧 id ⇒ 账本里那份旧房间的 segment/message 还在 ⇒ **旧剧情诈尸**。
            #    时间戳永不重复。
            "room_id": f"room_mock_{int(time.time() * 1000)}",
            "name": clean,
            "mode": "stage",
            "created_at": time.strftime("%Y-%m-%d %H:%M"),
            # 新房间先保持空成员，由用户从群员窗口手动添加角色。
            "member_ids": [],
        }
        self._rooms.append(room)
        # ⚠️ 头像/人设跟 bootstrap 同源（2026-11-28 修）：这里必须走 _resolve_member，
        #    否则返回裸池会把 Bot 的真实头像覆盖成兜底 emoji（群聊建房间后头像消失）。
        pool = [await self._resolve_member(item) for item in self._member_pool()]
        return {"ok": True, "rooms": self._rooms, "member_pool": pool, "created": room}

    async def shell_rename_room(self, room_id: str, name: str) -> Dict[str, Any]:
        """重命名房间；只存在于内存，插件重载即恢复。"""
        clean = (name or "").strip()[:40]
        if not clean:
            return {"ok": False, "error": "房间名不能为空"}
        room = self._room_by_id(room_id)
        if room is None:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        old_name = str(room.get("name") or "")
        room["name"] = clean
        result = {"ok": True, "rooms": self._rooms, "renamed": room}
        if clean != old_name:
            # ★ 房间旁白 = 宿主里的固定画像账号（g1_narrator_room_<id>），
            #   房间改名后不同步 ⇒ Bot 仍按旧房间名认旁白。
            try:
                report = await self.reconcile_host_personas()
                if report.get("renamed"):
                    result["warnings"] = ["宿主画像名已同步：" + "；".join(report["renamed"])]
                if not report.get("ok"):
                    result.setdefault("warnings", []).append(
                        "宿主画像名同步失败：" + str(report.get("errors") or report.get("error"))
                    )
            except Exception as exc:  # noqa: BLE001
                result.setdefault("warnings", []).append(f"宿主画像名同步失败：{exc}")
        return result

    async def shell_add_member(self, room_id: str, member_id: str) -> Dict[str, Any]:
        """把候选池里选中的角色加进房间。

        WebUI 下拉框只从「我的角色」和「私聊对象」列候选，因此不再重复检查上游名单。
        """
        room = self._room_by_id(room_id)
        if room is None:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        member = self._member_map().get(member_id)
        if member is None:
            return {"ok": False, "error": f"角色不存在：{member_id}"}
        if member_id in room.setdefault("member_ids", []):
            return {"ok": False, "error": f"{member['display_name']} 已经在房间里了"}
        # ★ 2026-12-04：加 Bot 进房间前校验剧情时间线一致（精确到秒）。
        #   只对 Bot 生效；「我的角色」是用户本人，不受此约束。
        #   房间还没有 Bot（或两边没档案）时不拦——没基准可比。
        if str(member.get("kind") or "") == "bot":
            mismatch = await self._member_timeline_mismatch(room, member_id)
            if mismatch:
                return {
                    "ok": False,
                    "error": "添加失败，此Bot的剧情时间线未同步！",
                    "timeline_mismatch": True,
                }
        room["member_ids"].append(member_id)
        pool = [await self._resolve_member(item) for item in self._member_pool()]
        return {"ok": True, "rooms": self._rooms, "member_pool": pool, "changed": member}

    async def shell_remove_member(self, room_id: str, member_id: str) -> Dict[str, Any]:
        """把一个成员移出房间（时间线上他已有的发言保留）。"""
        room = self._room_by_id(room_id)
        if room is None:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        member_ids = room.setdefault("member_ids", [])
        if member_id not in member_ids:
            return {"ok": False, "error": "该群员不在这个房间里"}
        member_ids.remove(member_id)
        # ⚠️ 退群 ⇒ 这条禁言记录跟着消失（铁律 8：群员删除解除禁言）。
        #    这**不是**"自动解除"：成员关系没了，禁言本就没有意义。
        ledger = self._ledger()
        if ledger is not None:
            try:
                await ledger.run(ledger.clear_room_mutes, str(room_id), str(member_id))
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 清退群成员的禁言记录失败：%r", exc)
        self._room_mutes.get(str(room_id), set()).discard(str(member_id))
        await self._apply_mutes_to_rooms()
        pool = [await self._resolve_member(item) for item in self._member_pool()]
        return {"ok": True, "rooms": self._rooms, "member_pool": pool, "changed_id": member_id}

    async def shell_replace_member(
        self, room_id: str, old_member_id: str, new_member_id: str
    ) -> Dict[str, Any]:
        """把房间里的一个成员换成另一个 —— 实现上就是「先删后增」。

        放在一个接口里做，是为了保证这步是原子的：
        中间任何一步失败都不会留下「旧人没了新人也没进来」的空档。
        新成员如果本来就在房间里（比如刚自建的），会先把它挪走再插到旧成员的位置上，
        这样「用谁顶替谁」不会因为新人已在场而做不了。
        """
        room = self._room_by_id(room_id)
        if room is None:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        member_ids = room.setdefault("member_ids", [])
        if old_member_id not in member_ids:
            return {"ok": False, "error": "要替换的群员不在这个房间里"}
        if old_member_id == new_member_id:
            return {"ok": False, "error": "新群员和旧群员是同一个"}
        pool = self._member_map()
        new_member = pool.get(new_member_id)
        if new_member is None:
            return {"ok": False, "error": f"候选群员不存在：{new_member_id}"}
        # ★ 2026-12-04：替换 = 加入房间，走与「添加」同一条剧情时间校验。
        #   曾经漏了这里 ⇒ 用「替换」绕开「添加失败…时间线不同」的拦截。
        if str(new_member.get("kind") or "") == "bot":
            mismatch = await self._member_timeline_mismatch(room, new_member_id)
            if mismatch:
                return {
                    "ok": False,
                    "error": "添加失败，此Bot的剧情时间线未同步！",
                    "timeline_mismatch": True,
                }
        # 先删后增：位置保持在原处，成员排序不会被顶到末尾
        position = member_ids.index(old_member_id)
        member_ids.pop(position)
        if new_member_id in member_ids:
            member_ids.remove(new_member_id)
        member_ids.insert(position, new_member_id)
        pool = [await self._resolve_member(item) for item in self._member_pool()]
        return {
            "ok": True,
            "rooms": self._rooms,
            "member_pool": pool,
            "changed_id": new_member_id,
        }

    # ---- 禁言（房间 × Bot）→ 永久静默者 --------------------------------

    async def _muted_member_ids(self, room_id: str) -> set:
        """这个房间里被禁言的 Bot（**账本实时** ⇒ 跨进程可见）。

        ⚠️ 必须读账本，不能只读进程内存：禁言是「房间 × Bot」的共享状态，
        别的 Bot 进程也要知道（它可能负责排候选 / 投台词单）。
        内存态那一份是**补充**（账本暂时不可用时靠它生效）。
        """
        room_id = str(room_id or "")
        if not room_id:
            return set()
        ids = set(self._room_mutes.get(room_id) or ())
        ledger = self._ledger()
        if ledger is None:
            return ids
        try:
            rows = await self._alread(ledger.list_muted_member_ids, room_id)
            ids |= {str(x) for x in (rows or []) if str(x)}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][禁言] 读禁言名单失败（room=%s）：%r", room_id, exc)
        return ids

    async def _puppet_member_ids(self) -> set:
        """全部「傀儡 Bot」成员的 member_id（**账本实时** ⇒ 跨进程可见）。

        ★ 2026-12-12：傀儡 Bot = 被用户接管的宿主 Bot —— 她的**发言权归用户**
        （我替她说），她自己**永远闭嘴**（否则就是多嘴）。

        ⚠️ 必须读账本：剪切动作发生在别的 Bot 进程的网页端，账本是唯一真相源
        （同 ``_muted_member_ids`` 的口径：账本实时 + 内存态兜底）。
        """
        ledger = self._ledger()
        ids: set = set()
        if ledger is not None:
            try:
                rows = await self._alread(ledger.list_members, "bot")
                ids |= puppet_member_ids(rows)
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][傀儡] 读成员表失败：%r", exc)
        # 内存态兜底（账本暂时不可用时靠它生效）
        ids |= puppet_member_ids((self._member_map() or {}).values())
        return ids

    async def _apply_mutes_to_rooms(self) -> None:
        """把禁言名单挂到内存态房间上（前端据此显示禁言态）。"""
        ledger = self._ledger()
        mutes: Dict[str, Set[str]] = {
            rid: set(mids) for rid, mids in (self._room_mutes or {}).items()
        }
        if ledger is not None:
            try:
                for row in (await self._alread(ledger.list_room_mutes) or []):
                    rid = str(row.get("room_id") or "")
                    mid = str(row.get("member_id") or "")
                    if rid and mid:
                        mutes.setdefault(rid, set()).add(mid)
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][禁言] 读禁言表失败：%r", exc)
        for room in self._rooms or []:
            rid = str(room.get("room_id") or "")
            room["muted_member_ids"] = sorted(mutes.get(rid, set()))

    # ── 媒体开关（生图 / 生语音，2026-12-08）─────────────────────────
    #    聊天室插件只当「上级」：这里只记「哪个聊天流 × 哪个 Bot 要不要」，
    #    真正的生图 / 生语音交给下游插件（绘卷 / TTS）执行。

    def _media_pref_targets(
        self,
        rooms: Optional[List[Dict[str, Any]]] = None,
        members: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """列出所有「聊天流 × Bot」的开关目标（**纯计算，不读账本**）。

        - 群聊：scope_id = room_id，会话 = 群聊 session；
        - 私聊：scope_id = private_<对方成员>_<我的角色>（= 私聊线程 id），
          会话 = 私聊 session（本来就按**发言人账号**算 ⇒ 天然按角色分开）。

        ⚠️ 私聊的 scope_id **必须带我的角色**（2026-12-08 用户拍板）：
        「井野对雏田开了图片」不该作用到「天天对雏田」那条流上
        ⇒ 一个 Bot 对**每个我的角色**各有一套开关，不再共用。

        ``rooms``（2026-12-15）：可选。传了就用它当房间清单（调用方从账本实时读的），
        不传仍用内存态 ``self._rooms``。Hook 用的媒体缓存走实时房间清单 ⇒
        别的进程刚建/刚删房间时，本进程缓存不会因为内存态滞后而漏掉/残留群聊开关。

        ``members``（2026-12-23）：可选。传了就用它当成员表（调用方从账本实时读的，
        ``ledger.list_members`` 的列表或 {member_id: dict}），不传仍用内存态
        ``self._members``。后台媒体缓存必须走实时成员表 ⇒ 别的进程新克隆/新建的
        Bot 或角色，本进程内存态滞后也不会漏掉它们的媒体开关目标。
        """
        out: List[Dict[str, Any]] = []
        live = members is not None
        if isinstance(members, dict):
            member_map: Dict[str, Dict[str, Any]] = {
                str(k): v for k, v in members.items() if isinstance(v, dict)
            }
        elif members is not None:
            member_map = {
                str(m.get("member_id") or ""): m
                for m in members
                if isinstance(m, dict) and str(m.get("member_id") or "")
            }
        else:
            member_map = getattr(self, "_members", None) or {}
        room_list = list(rooms) if rooms is not None else list(getattr(self, "_rooms", None) or [])
        for room in room_list:
            room_id = str(room.get("room_id") or "")
            if not room_id:
                continue
            group_id = str(room.get("group_id") or "") or virtual_group_id(room_id)
            session_id = session_id_for_group(group_id)
            # F-10：账本实时快照（list_rooms_with_members）给的是 bots，
            # 内存态 _rooms 给的是 member_ids —— 两种形状都要认，且优先用
            # 快照自带的 bot_id/display_name，别被本进程滞后的 _members 卡住。
            room_bots = {
                str(b.get("member_id") or ""): b
                for b in (room.get("bots") or [])
                if isinstance(b, dict) and str(b.get("member_id") or "")
            }
            member_ids = list(room.get("member_ids") or []) or list(room_bots)
            for mid in member_ids:
                key = str(mid)
                bot_row = room_bots.get(key) or {}
                member = member_map.get(key) or {}
                if live:
                    # list_rooms_with_members 的 bots 已按 kind='bot' 过滤 ⇒ 实时模式
                    # 认快照里的 bot 行；内存表有记录时仍以记录为准。
                    kind = str(member.get("kind") or ("bot" if bot_row else ""))
                else:
                    kind = str(member.get("kind") or bot_row.get("kind") or "")
                if kind != "bot":
                    continue
                bot_id = str(member.get("bot_id") or bot_row.get("bot_id") or "")
                if not bot_id:
                    continue
                out.append({
                    "scope": "room",
                    "scope_id": room_id,
                    "member_id": key,
                    "member_name": str(member.get("display_name") or bot_row.get("display_name") or ""),
                    "bot_id": bot_id,
                    "session_id": session_id,
                })
        my_roles = list(getattr(self, "_my_role_order", None) or [])
        if live:
            # 实时成员表里新克隆/新建的角色，本进程顺序表可能还没收录
            for mid, member in member_map.items():
                if str(member.get("kind") or "") == "user_role" and str(mid) not in my_roles:
                    my_roles.append(str(mid))
        # 正常 Bot 回复给傀儡 Bot 时，傀儡 Bot 本身也是「我的角色」方向的一端。
        # 角色顺序表只列 user_role，故需把当前标为 puppet 的 Bot 成员纳入私聊目标；
        # 否则 UI 能写 private_<peer>_<puppet>，运行时缓存却没有对应 session×Bot 键。
        for mid, member in member_map.items():
            if is_puppet_member(member) and str(mid) not in my_roles:
                my_roles.append(str(mid))
        peer_ids = list(getattr(self, "_peer_order", None) or [])
        if live:
            # 实时成员表里新克隆/新建的 Bot，本进程 peer 顺序表可能还没收录
            for mid, member in member_map.items():
                if str(member.get("kind") or "") == "bot" and str(mid) not in peer_ids:
                    peer_ids.append(str(mid))
        for peer_id in peer_ids:
            peer = member_map.get(str(peer_id)) or {}
            bot_id = str(peer.get("bot_id") or "")
            if not bot_id:
                continue
            for my_id in my_roles:
                mine = member_map.get(str(my_id)) or {}
                account = str(mine.get("account") or "") or account_of(str(my_id))
                if not account:
                    continue
                out.append({
                    "scope": "private",
                    # ★ 私聊开关按「对方 Bot × 我的角色」分：与私聊线程 id 同形
                    "scope_id": f"private_{peer_id}_{my_id}",
                    "member_id": str(peer_id),
                    "member_name": str(peer.get("display_name") or ""),
                    "my_member_id": str(my_id),
                    "my_member_name": str(mine.get("display_name") or ""),
                    "bot_id": bot_id,
                    "session_id": session_id_for_private(
                        account, str(mine.get("platform") or DEFAULT_PLATFORM)
                    ),
                })
        return out

    async def shell_media_pref_targets(
        self,
        rooms: Optional[List[Dict[str, Any]]] = None,
        members: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """媒体开关目标清单（页面 + 运行时缓存共用）。

        ``rooms`` / ``members`` 可选：后台缓存用账本实时房间/成员清单覆盖内存态
        （见 _media_pref_targets）。
        """
        return {"ok": True, "targets": self._media_pref_targets(rooms=rooms, members=members)}

    async def shell_media_prefs(self) -> Dict[str, Any]:
        """所有「聊天流 × Bot」的媒体开关状态（页面渲染用）。"""
        ledger = self._ledger()
        prefs: Dict[str, Dict[str, Any]] = {}
        if ledger is not None:
            try:
                for row in await ledger.run(ledger.list_stream_prefs):
                    prefs[f"{row.get('scope_id')}::{row.get('bot_id')}"] = row
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][媒体开关] 读开关表失败：%r", exc)
        out: List[Dict[str, Any]] = []
        plugin = getattr(self, "_plugin", None)
        from . import media_probability as mp
        image_p = mp.normalize_probability(
            plugin._chatroom_media_probability("image_probability", 0.05) if plugin is not None else 0.05,
            0.05,
        )
        voice_p = mp.normalize_probability(
            plugin._chatroom_media_probability("voice_probability", 0.2) if plugin is not None else 0.2,
            0.2,
        )
        for item in self._media_pref_targets():
            rec = prefs.get(f"{item['scope_id']}::{item['bot_id']}") or {}
            out.append({
                **item,
                # 全局概率三档：1 强制显示开(1)、0 强制显示关(2)；中间档下发行内三挡值(0/1/2)。
                # 2026-12-22：三挡 0=默认(白) / 1=开启(黄) / 2=关闭(红)。
                "image_on": mp.display_state(image_p, mp.normalize_state(rec.get("image_on")), 0.1),
                "voice_on": mp.display_state(voice_p, mp.normalize_state(rec.get("voice_on")), 0.2),
            })
        route_status = await self._bot_voice_routes_status()
        image_status = await self._bot_image_routes_status()
        for item in out:
            bid = str(item.get("bot_id") or "")
            item["voice_configured"] = bool(route_status.get(bid))
            # ★ 2026-12-20 按 Bot 分流生图模型：未配置（或模型卡片已删）⇒ 图片固定为关
            item["image_configured"] = bool(image_status.get(bid))
            if not item["image_configured"]:
                item["image_on"] = mp.STATE_OFF
        # 2026-12-14：傀儡 Bot 的「替我想配图」开关用 selfimg_<member> 独立 scope，
        #   它不属于 _media_pref_targets（那套是对方Bot回复配图），但前端按钮渲染
        #   需要读到它的状态 ⇒ 把账本里所有 selfimg_ 记录原样并入返回。
        #   ⚠️ 不并进来前端 map 就没这个 key ⇒ 按钮永远显示关、点击后重绘又变回关。
        for _key, _rec in prefs.items():
            # ⚠️ key 的形状是 "<scope_id>::<bot_id>"，而 scope_id 形如
            #   "selfimg_bot_hinata" ⇒ 前缀判据必须只到 "selfimg_"，不能写
            #   "selfimg_::"（那会要求 scope_id 恰好等于 "selfimg_"，永远不成立，
            #   2026-12-14 实机踩过：按钮永远不亮）。
            _scope_id = _key.split("::", 1)[0]
            if not _scope_id.startswith("selfimg_"):
                continue
            _bid = str(_rec.get("bot_id") or _key.split("::", 1)[1])
            _img_ok = bool(image_status.get(_bid))
            out.append({
                "scope": "selfimg",
                "scope_id": _scope_id,
                "bot_id": _bid,
                "image_configured": _img_ok,
                "image_on": mp.display_state(image_p, mp.normalize_state(_rec.get("image_on")), 0.1) if _img_ok else mp.STATE_OFF,
                "voice_on": mp.STATE_OFF,   # 傀儡无语音开关
            })
        return {
            "ok": True,
            "prefs": out,
            "image_probability": image_p,
            "voice_probability": voice_p,
            # ★ 2026-12-23 全量配置状态（含傀儡 Bot）—— 前端据此设 state.imageConfigured /
            #   state.voiceConfigured。只从 prefs 行拼会漏掉「还没开过开关」的傀儡 Bot
            #   ⇒ 它的「图片」按钮永远解锁不了（用户实测：无论生图概率多少都灰）。
            "bot_image_configured": image_status,
            "bot_voice_configured": route_status,
        }

    async def sync_media_prefs_to_probability(
        self, patch: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """概率为 0/1 时，把所有聊天流的行内开关**真实写**成关/开。

        这样页面按钮和后端门控一致，不会出现「配置写 0、按钮却亮着」的感观撕裂。
        包括傀儡 Bot 的 ``selfimg_*`` 图片按钮；它们没有语音，语音恒 0。
        中间档不写行内按钮，之后开 = 必定生成、关 = 按配置概率抽样。
        """
        out: Dict[str, Any] = {"ok": True, "updated": 0, "errors": []}
        ledger = self._ledger()
        plugin = getattr(self, "_plugin", None)
        if ledger is None or plugin is None:
            out.update(ok=False, errors=["账本或插件未就绪"])
            return out
        try:
            cfg = patch if isinstance(patch, dict) else await plugin._plugin_config()
            chat_cfg = cfg.get("chatroom") if isinstance(cfg, dict) else None
            chat_cfg = chat_cfg if isinstance(chat_cfg, dict) else {}
            from . import media_probability as mp
            image_p = mp.normalize_probability(chat_cfg.get("image_probability", 0.05), 0.05)
            voice_p = mp.normalize_probability(chat_cfg.get("voice_probability", 0.2), 0.2)
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, errors=[f"读概率配置失败：{exc!r}"])
            return out

        # 2026-12-22 三挡：概率=1 真写"开启"(1)、概率=0 真写"关闭"(2)。
        # 用户拍板"真写账本"：显示与账本一致，不做显示层伪装。
        image_mode = mp.STATE_ON if image_p >= 1.0 else (mp.STATE_OFF if image_p <= 0.0 else None)
        voice_mode = mp.STATE_ON if voice_p >= 1.0 else (mp.STATE_OFF if voice_p <= 0.0 else None)
        if image_mode is None and voice_mode is None:
            return out

        try:
            existing = {
                f"{row.get('scope_id')}::{row.get('bot_id')}": row
                for row in await ledger.run(ledger.list_stream_prefs)
            }
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, errors=[f"读现有开关失败：{exc!r}"])
            return out

        desired: Dict[str, tuple] = {}

        def want(scope_id: str, bot_id: str, field: str, value: int) -> None:
            scope_id = str(scope_id or "")
            bot_id = str(bot_id or "")
            if not scope_id or not bot_id:
                return
            key = f"{scope_id}::{bot_id}"
            prev = desired.get(key)
            row = dict((prev[2] if prev else existing.get(key)) or {})
            row["scope_id"], row["bot_id"] = scope_id, bot_id
            row[field] = mp.normalize_state(value)
            desired[key] = (scope_id, bot_id, row)

        for item in self._media_pref_targets():
            if image_mode is not None:
                want(item.get("scope_id"), item.get("bot_id"), "image_on", image_mode)
            if voice_mode is not None:
                want(item.get("scope_id"), item.get("bot_id"), "voice_on", voice_mode)

        # 傀儡 Bot 的「替我想配图」：私聊按对方配对、群聊按房间 × 群员隔离。
        # 它们没有语音 ⇒ 语音恒 0，不写 voice_on。
        if image_mode is not None:
            members = getattr(self, "_members", None) or {}
            for mid, member in members.items():
                if not is_puppet_member(member):
                    continue
                bot_id = str(member.get("bot_id") or "")
                if not bot_id:
                    continue
                for peer_id in (getattr(self, "_peer_order", None) or []):
                    want(f"selfimg_pair_{peer_id}_{mid}", bot_id, "image_on", image_mode)
                for room in (getattr(self, "_rooms", None) or []):
                    room_id = str(room.get("room_id") or "")
                    if not room_id:
                        continue
                    room_mids = list(room.get("member_ids") or []) or [
                        str(b.get("member_id") or "")
                        for b in (room.get("bots") or []) if isinstance(b, dict)
                    ]
                    if str(mid) in room_mids:
                        want(f"selfimg_room_{room_id}_{mid}", bot_id, "image_on", image_mode)

        # 账本里可能留着当前内存态已不存在的行（页面/运行时仍可能读到），
        # 所以已有行一律按概率对齐；傀儡的 selfimg_* 没有语音，voice_on 恒关。
        for key, row in existing.items():
            scope_id = str(row.get("scope_id") or key.split("::", 1)[0])
            bot_id = str(row.get("bot_id") or key.split("::", 1)[1])
            if image_mode is not None:
                want(scope_id, bot_id, "image_on", image_mode)
            if voice_mode is not None and not scope_id.startswith("selfimg_"):
                want(scope_id, bot_id, "voice_on", voice_mode)

        for key, (scope_id, bot_id, row) in desired.items():
            if str(scope_id).startswith("selfimg_"):
                row["voice_on"] = mp.STATE_OFF

        for key, (scope_id, bot_id, row) in desired.items():
            old = existing.get(key) or {}
            if mp.normalize_state(old.get("image_on")) == mp.normalize_state(row.get("image_on")) and \
                    mp.normalize_state(old.get("voice_on")) == mp.normalize_state(row.get("voice_on")):
                continue
            try:
                await ledger.run(
                    ledger.set_stream_pref, scope_id, bot_id,
                    mp.normalize_state(row.get("image_on")), mp.normalize_state(row.get("voice_on")),
                )
                out["updated"] += 1
            except Exception as exc:  # noqa: BLE001
                out["errors"].append(f"{scope_id}: {exc!r}")
        out["ok"] = not out["errors"]
        return out

    async def shell_media_notice(self) -> Dict[str, Any]:
        """最近一次「生图失败」的提示（**聊天窗口顶部通知栏**用）。

        ★ 2026-12-09：私聊里「图片」开关开着却没出图，而失败发生在**下游生图插件**
        （提示词优化超时 ⇒ 它取消整次生图）⇒ 聊天窗口里什么都没发生，用户只能翻日志。
        ⇒ 插件把失败写进共享账本（meta 表），页面每 8 秒的 ``errors`` 轮询顺带取回。

        ⚠️ **只读**：不重试、不降级、不替下游插件做决定（那是用户自己调配置的事）。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "notice": None}
        try:
            raw = await ledger.run(ledger.get_meta, medianotice_mod.META_KEY)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][媒体开关] 读生图失败提示出错：%r", exc)
            return {"ok": False, "notice": None}
        return {"ok": True, "notice": medianotice_mod.loads(raw)}

    async def _refresh_media_cache_best_effort(self) -> None:
        """用户改开关 / 发送新幕后立刻刷一次插件媒体快照缓存（失败不影响主流程）。

        冻结快照本身已写进账本；这里只消掉后台 1 秒轮询的空窗，避免紧接着的
        回复读到上一幕的旧快照。
        """
        plugin = getattr(self, "_plugin", None)
        fn = getattr(plugin, "_chatroom_refresh_media_cache", None)
        if not callable(fn):
            return
        try:
            await fn()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][媒体开关] 立即刷新快照缓存失败（不影响主流程）：%r", exc)

    async def shell_set_media_pref(
        self, scope_id: str, bot_id: str,
        image_on: Any = 0, voice_on: Any = 0,
    ) -> Dict[str, Any]:
        """设置「这条聊天流里、这个 Bot」的生图 / 生语音开关（三挡 0/1/2）。

        0=默认(白) / 1=开启(黄) / 2=关闭(红)。兼容旧布尔调用 True→1、False→0。
        ⚠️ 开关**纯手动**：没有任何自动逻辑（不按剧情、不按人设决定）。
        ⚠️ 全局概率为 0 / 1 时对应开关被锁死，后端也拒绝改写（防绕过页面）。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "账本未就绪"}
        plugin = getattr(self, "_plugin", None)
        from . import media_probability as mp

        def prob(key: str, default: float) -> float:
            return (plugin._chatroom_media_probability(key, default)
                    if plugin is not None else default)

        img_state = mp.normalize_state(image_on)
        voice_state = mp.normalize_state(voice_on)
        modes = (
            ("image_on", "生图片概率", mp.media_mode(prob("image_probability", 0.05), 0.05), img_state),
            ("voice_on", "生语音概率", mp.media_mode(prob("voice_probability", 0.2), 0.2), voice_state),
        )
        if any(mode != "custom" for _, _, mode, _ in modes):
            try:
                old = await ledger.run(
                    ledger.get_stream_pref, str(scope_id or ""), str(bot_id or "")
                ) or {}
            except Exception:  # noqa: BLE001
                old = {}
            for field, label, mode, wanted in modes:
                if mode == "custom" or wanted == mp.normalize_state(old.get(field)):
                    continue
                action = {mp.STATE_ON: "开启", mp.STATE_OFF: "关闭", mp.STATE_DEFAULT: "恢复默认"}.get(
                    wanted, "修改")
                verb = "禁用" if mode == "off" else "启用"
                return {
                    "ok": False,
                    "error": f"已在设置-通用-聊天室参数-{label}{verb}，不能手动{action}",
                }
        try:
            await ledger.run(
                ledger.set_stream_pref,
                str(scope_id or ""), str(bot_id or ""),
                img_state, voice_state,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"写开关失败：{exc}"}
        await self._refresh_media_cache_best_effort()
        return {
            "ok": True,
            "scope_id": str(scope_id or ""),
            "bot_id": str(bot_id or ""),
            "image_on": img_state,
            "voice_on": voice_state,
        }

    async def shell_dismiss_errors(self, report_ids_json: str = "") -> Dict[str, Any]:
        """把当前这批故障标记为永久忽略（按稳定指纹 report_id）。

        前端点「忽略」调这里；之后即使故障复发、页面刷新、iframe 重建，
        指纹仍在账本 meta 里，列故障时会被剔除，红点不再冒出。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "账本未就绪"}
        try:
            ids = json.loads(str(report_ids_json or "[]"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "故障清单格式不对"}
        if not isinstance(ids, list):
            return {"ok": False, "error": "故障清单格式不对"}
        clean = [str(x or "").strip() for x in ids]
        clean = [x for x in clean if x]
        if not clean:
            return {"ok": False, "error": "没有可忽略的故障"}
        try:
            added = ledger.dismiss_errors(clean)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"记住忽略失败：{exc}"}
        return {"ok": True, "dismissed_count": added, "report_ids": clean}

    async def shell_set_room_mute(
        self, room_id: str, member_id: str, muted: bool = True,
    ) -> Dict[str, Any]:
        """给房间里的某只 Bot **禁言 / 解除禁言**。

        语义 = **永久静默者**（只读不回）：她看得见所有人说的话、记忆照常补写，
        但绝不开口。实现方式是**不给她生成台词单** ⇒ 她本轮没有台词单在途 ⇒
        自动落进现成的静默者只读通道（旁听单 / 看全单 / 补投单），
        **不另造机制**。

        ⚠️ 禁言**只对群聊房间里的 Bot**：「我的角色」（用户本人）、私聊窗口、
        「麦麦找你」都不受影响。开关**纯手动**，没有任何自动逻辑。
        """
        room_id = str(room_id or "")
        member_id = str(member_id or "")
        room = self._room_by_id(room_id)
        if room is None:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        member = (self._member_map() or {}).get(member_id) or {}
        if not member:
            return {"ok": False, "error": f"群员不存在：{member_id}"}
        if str(member.get("kind") or "") != "bot":
            return {"ok": False, "error": "只能禁言麦麦 Bot（不是「我的角色」）"}
        if member_id not in (room.get("member_ids") or []):
            return {"ok": False, "error": "这个 Bot 不在这个房间里"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，无法记录禁言"}
        try:
            await ledger.run(ledger.set_room_mute, room_id, member_id, bool(muted))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"记录禁言失败：{exc}"}
        # 内存态同步：共享账本暂时不可写时，
        mutes = self._room_mutes.setdefault(room_id, set())
        if muted:
            mutes.add(member_id)
        else:
            mutes.discard(member_id)
        await self._apply_mutes_to_rooms()
        return {
            "ok": True,
            "rooms": self._rooms,
            "room_id": room_id,
            "member_id": member_id,
            "muted": bool(muted),
        }

    async def shell_preview_delete_room(self, room_id: str) -> Dict[str, Any]:
        """删房间前的**预演**：将被解散的房间 + 每个房间对应的 Bot。

        口径：源房间 + 所有交集连坐房间（传递闭包，**只认共有 Bot**），
        按**账本实时快照**算（跨进程真相源，见 ``_room_snapshot``）。

        返回：``{"ok": True, "group_size": n, "rooms": [{"room_id", "name", "bots": [...]}]}``
        """
        room_id = str(room_id or "")
        snapshot = await self._room_snapshot()
        if not snapshot:
            snapshot = self._rooms_snapshot_fallback()
        group_ids = self._connected_room_ids(snapshot, room_id)
        if not group_ids:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        by_id = {str(r.get("room_id") or ""): r for r in snapshot}
        rooms: List[Dict[str, Any]] = []
        for rid in group_ids:
            room = by_id.get(rid) or {}
            rooms.append({
                "room_id": rid,
                "name": str(room.get("name") or rid),
                "bots": [
                    {
                        "member_id": str(b.get("member_id") or ""),
                        "display_name": str(b.get("display_name") or ""),
                        "bot_id": str(b.get("bot_id") or ""),
                    }
                    for b in (room.get("bots") or [])
                ],
            })
        return {"ok": True, "group_size": len(rooms), "rooms": rooms}

    async def shell_delete_room(self, room_id: str) -> Dict[str, Any]:
        """**解散房间组**：源房间 + 所有交集连坐房间（传递闭包，只认共有 Bot）。

        业务语义（2026-12-28 用户校正）：**Bot 退群 = 不遗忘；房间（群聊）解散 = 遗忘**。
        房间是记忆的载体，房间没了，它产生的记忆就该跟着清。

        - **删聊天流**：账本房间数据、宿主会话、页面聊天记录、该房间日程 / 冷却键。
          房间没了，**所有 Bot 宿主里这个房间的群流都要删**——含**中途退群、
          现在已不在房里的 Bot**（她们已经没机会回去，不删就成孤儿数据）。
        - **删该房间产生的记忆**：所有在册 Bot 记忆库里 chat_id 命中该房间的段落 /
          fact 账本 / 引用快照 / checkpoints、heard 事实（``【房间名】``前缀）、
          房间旁白身份与名片；别的聊天的记忆与人物身份不动。
        - **不动剧情时间**、**不动私聊**。
        - **不发遮蔽旁白**、**不备份**。
        """
        room_id = str(room_id or "")
        snapshot = await self._room_snapshot()
        if not snapshot:
            snapshot = self._rooms_snapshot_fallback()
        group_ids = self._connected_room_ids(snapshot, room_id)
        if not group_ids:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        by_id = {str(r.get("room_id") or ""): r for r in snapshot}
        ledger = self._ledger()

        # 每个房间一条宿主群流（session_id 由 room_id 纯函数派生）。
        sids = [session_id_for_group(virtual_group_id(rid)) for rid in group_ids]
        room_names = [str((by_id.get(rid) or {}).get("name") or rid) for rid in group_ids]
        narrator_accounts = [narrator.narrator_account_for_room(rid) for rid in group_ids]

        narration_sent = 0
        purged: Dict[str, int] = {}
        host_report: Dict[str, Any] = {"ok": True, "skipped": True}
        memory_report: Dict[str, Any] = {"ok": True, "skipped": True}
        timeline_report: Dict[str, Any] = {"ok": True, "skipped": True}
        schedule_report: Dict[str, Any] = {"ok": True, "skipped": True}
        workspace = self._workspace()
        if workspace is not None:
            # ── ① 清宿主聊天流（所有在册 Bot 都删这条群流）──
            # bot_ids 改成所有在册 Bot（跟删「我的角色」同款）：房间流可能散落在
            # 别的 Bot 库里，只删在场 Bot 会漏（含中途退群、已不在房里的 Bot）。
            # 顺序依旧「API 先删+清内存 → 直连补删」，反了会被宿主 300 秒写回覆盖。
            from .hostinfo import bot_working_dir, read_bots
            all_bots = read_bots(Path(workspace))
            bot_dirs = [
                bot_working_dir(Path(workspace), str(b.get("directory") or "."))
                for b in all_bots
            ] or [Path(workspace)]

            def _forget_rooms() -> Dict[str, Any]:
                """解散房间组：清宿主群流 + 该房间产生的记忆 + 死账本 + 日程。"""
                return {
                    # ② 宿主群流：所有在册 Bot 都删（含中途退群的 Bot）。
                    "host": self._delete_host_sessions_with_fallback(
                        workspace=Path(workspace), sessions=list(sids),
                        bot_ids=[str(b.get("bot_id") or "") for b in all_bots],
                        bot_dirs=bot_dirs,
                    ),
                    # ③ 该房间产生的记忆（2026-12-28 口径：房间解散 = 遗忘）：
                    #    所有在册 Bot 记忆库里 chat_id 命中房间的段落 / fact 账本 / 快照 /
                    #    checkpoints + heard 事实（【房间名】前缀）+ 房间旁白身份与名片。
                    #    别的聊天的记忆、人物身份与画像本体不动（只重排刷新队列重建）。
                    "memory": cleanup_mod.purge_session_memory(
                        bot_dirs=bot_dirs, sessions=list(sids),
                        room_names=room_names, narrator_accounts=narrator_accounts,
                    ),
                    # ④ 按流隔离的时间线死账本随房间一起清（tl_<会话>.json）；
                    #    **不动她那份整条时间**（tl_self.json）。
                    "timeline": cleanup_mod.forget_timelines(
                        bot_dirs=bot_dirs, sessions=list(sids)
                    ),
                    # ⑤ 桌宠日程 JSON 随房间会话一起删（含孤儿）
                    #    ⚠️ backup_dir 传 None：删房间**不备份**（铁律 5）。
                    "schedules": cleanup_mod.forget_schedules(
                        bot_dirs=bot_dirs, sessions=list(sids),
                        live_sessions=sorted(cleanup_mod.live_sessions_from_sources(
                            default_ledger_path(Path(workspace)), bot_dirs
                        )),
                        backup_dir=None,
                    ),
                }

            try:
                reports = await ledger.run(_forget_rooms) if ledger is not None else _forget_rooms()
                host_report = reports["host"]
                memory_report = reports.get("memory") or {"ok": True, "skipped": True}
                timeline_report = reports.get("timeline") or {"ok": True, "skipped": True}
                schedule_report = reports.get("schedules") or {"ok": True, "skipped": True}
                host_report["skipped"] = False
                memory_report["skipped"] = False
                if (not host_report.get("ok") or not memory_report.get("ok")
                        or not timeline_report.get("ok") or not schedule_report.get("ok")):
                    errors = ((host_report.get("errors") or []) + (memory_report.get("errors") or [])
                              + (timeline_report.get("errors") or [])
                              + (schedule_report.get("errors") or []))
                    _log.error("[聊天室] 解散房间组「%s」的清理失败：%s",
                               room_id, "；".join(str(e) for e in errors)[:500])
                    # 失败不静默：写进前端提示栏；但不阻断房间删除
                    try:
                        import uuid
                        ledger.report_error({
                            "report_id": f"room_forget_{uuid.uuid4().hex[:16]}",
                            "bot_id": str(getattr(self._plugin, "_chatroom_bot_id", "") or ""),
                            "kind": "room_forget_failed",
                            "task": "解散房间组时清理宿主聊天流",
                            "message": "；".join(str(e) for e in errors)[:500],
                            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        })
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as exc:  # noqa: BLE001
                host_report = {"ok": False, "skipped": False, "errors": [str(exc)]}
                memory_report = {"ok": False, "skipped": False, "errors": [str(exc)]}
                timeline_report = {"ok": False, "skipped": False, "errors": [str(exc)]}
                schedule_report = {"ok": False, "skipped": False, "errors": [str(exc)]}
                _log.exception("[聊天室] 解散房间组时清理宿主聊天流异常")

            # ⑤ runtime_state 里按会话记的「上次主动开口」冷却键随房间一起清
            #    （防孤儿；失败只告警，不挡房间删除）
            try:
                self._plugin.prune_runtime_sessions(list(sids))
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 清理 runtime_state 会话键失败（rooms=%s）：%r",
                             ",".join(group_ids), exc)

        # ── ② 后物理删房间数据（组内每个房间都删）──
        #    ⚠️ **不发遮蔽旁白**（铁律 4）：删房间就是解散群聊，不需要"告别"。
        try:
            for rid in group_ids:
                one = await ledger.run(ledger.delete_room_data, rid) if ledger is not None else {}
                for key, val in (one or {}).items():
                    purged[key] = int(purged.get(key) or 0) + int(val or 0)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"删除房间数据失败：{exc}"}
        # ③ 记墓碑：挡住别的进程用**陈旧内存态**把已解散的房间写回来
        #    （save_state 是覆盖式写，不记墓碑就会出现"页面还在、聊天流没了"的幽灵房间）。
        try:
            if ledger is not None:
                await ledger.run(ledger.mark_rooms_deleted, group_ids)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室] 写解散房间墓碑失败（rooms=%s）：%r",
                         ",".join(group_ids), exc)
        # 本进程内存态：被解散的房间（含相交房间）全部移除
        group_set = set(group_ids)
        for rid in group_ids:
            self._room_mutes.pop(rid, None)
        self._rooms = [
            item for item in self._rooms
            if str(item.get("room_id") or "") not in group_set
        ]
        deleted_rooms = [
            {
                "room_id": rid,
                "name": str((by_id.get(rid) or {}).get("name") or rid),
                "bots": [
                    {
                        "member_id": str(b.get("member_id") or ""),
                        "display_name": str(b.get("display_name") or ""),
                        "bot_id": str(b.get("bot_id") or ""),
                    }
                    for b in ((by_id.get(rid) or {}).get("bots") or [])
                ],
            }
            for rid in group_ids
        ]
        return {
            "ok": True,
            "rooms": self._rooms,
            "deleted": deleted_rooms[0] if deleted_rooms else None,
            "deleted_rooms": deleted_rooms,
            "group_size": len(deleted_rooms),
            "narration_sent": narration_sent,
            "purged": purged,
            "host_session_deleted": host_report,
            # 2026-12-28 起：房间解散 = 遗忘，返回真实清理报告（此前恒为 skipped）。
            "memory_purged": memory_report,
            "timeline_forgotten": timeline_report,
            "schedules_forgotten": schedule_report,
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
        }

    async def _silent_timeline_back(
        self, ledger, room_id: str, cutoff_seq: int, stream_id: str,
        stamp: Optional[float] = None, story_ts: Optional[float] = None,
        skip_clock_write: bool = False,
    ) -> Dict[str, Any]:
        """「回到此处」的内部半步：按截断点那一幕的发言时间秘密回退时间线。

        账本段 ``created_at`` 是本地时刻字符串 ``YYYY-MM-DD HH:MM:SS``（秒级），
        与时光机 ``plan_backward`` 要的 epoch 之间只差一次 mktime。
        ⚠️ 这是**附加效果**，失败不阻断账本作废（页面灰显照常生效），
        只把原因带回前端日志，便于排障。

        ★ 2026-12-13：``stamp`` / ``story_ts`` = 调用方**已经算好的落点**
          （「抹除剧情」落到**前一幕**时由调用方算好传进来）；
          不传就按截断点那一幕现算 —— **老口径**（剧情重放走这条路，一个字没改）。
        """
        plugin = self._plugin
        if plugin is None or not hasattr(plugin, "apply_timeline_silent_back"):
            return {"ok": False, "reason": "插件未提供静默回退入口"}
        if not stream_id:
            return {"ok": False, "reason": "聊天流标识缺失"}
        target_story_ts = 0.0
        hide_stamp = 0.0
        if stamp is not None and float(stamp or 0.0) > 0:
            hide_stamp = float(stamp)
            target_story_ts = float(story_ts or 0.0)
        else:
            try:
                segments = await self._alread(ledger.list_segments, room_id, True)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "reason": f"读截断点时间失败：{exc}"}
            target = next(
                (s for s in (segments or []) if int(s.get("seq") or 0) == int(cutoff_seq)), None
            )
            raw = str((target or {}).get("created_at") or "")
            try:
                hide_stamp = float(time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M:%S")))
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "reason": "截断点没有可用的发言时间"}
            try:
                story_offset = target.get("story_offset_sec")
                if story_offset is None:
                    story_offset = self._timeline_persisted_offset(
                    str(getattr(plugin, "_chatroom_bot_id", "") or "")
                )
                target_story_ts = hide_stamp + float(story_offset or 0.0)
            except (TypeError, ValueError):
                target_story_ts = 0.0
        try:
            result = await plugin.apply_timeline_silent_back(
                hide_stamp, stream_id, target_story_ts=target_story_ts or None,
                skip_clock_write=skip_clock_write,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"静默回退异常：{exc!r}"}
        out = dict(result) if isinstance(result, dict) else {"ok": bool(result)}
        # ★ 2026-12-27 修：删记忆用**本次回退的隐藏左界**（stamp / 截断幕时刻），
        #   不再用落盘的并集窗口（历次回退取并集的最早左界）——旧版把「只抹 1 秒」
        #   的窗口拉到 12-22，把回退点之前的记忆/人物事实也删了（实测事故）。
        #   判据 = 剧情时间：回退到 T ⇒ 只删剧情时间晚于 T 的内容。
        if out.get("ok"):
            out["target_ts"] = float(hide_stamp) if hide_stamp > 0 else 0.0
        else:
            out["target_ts"] = 0.0
        return out

    async def _silent_memory_delete(
        self, stream_id: str, target_ts: float, bot_id: str = "", *, force: bool = False
    ) -> Dict[str, Any]:
        """「回到此处」记忆深清：按时间把该 Bot **全部聊天流**在目标幕之后的记忆删干净。

        ★ 2026-12-27（国强拍板）：不再按「这条流」删——摘要 / 人物事实 / 画像快照 /
          长期记忆条目 / fact 账本全流深清（`MemoryForgetManager.run_deep`）。
          所以 **stream_id 可以为空**（深清不需要流标识；保留参数兼容旧调用）。
        ⚠️ 失败只写日志 + 随报告返回，不阻断账本作废与时间线回退（页面灰显照常生效）。
        ⚠️ 2026-12-04：``bot_id`` 指定删**哪个 Bot** 的记忆（宿主 API 按 bot_id 路由，
           跨进程也删得到）；不传才落本进程 Bot。
        """
        if not target_ts:
            return {"ok": False, "reason": "发言时间缺失"}
        workspace = self._workspace()
        bot_id = str(bot_id or getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if workspace is None or not bot_id:
            return {"ok": False, "reason": "缺工作区或 bot_id，无法真删记忆"}
        try:
            from .memory_forget import MemoryForgetManager
            manager = MemoryForgetManager(workspace, bot_id)
            # ★ 2026-12-27（国强拍板）：回档清理要干净利落——不再只删某一条流，
            #   而是按时间把该 Bot **全部聊天流**在回退点之后的段落/人物事实/画像/
            #   长期记忆条目/fact 账本一并清掉（见 MemoryForgetManager.run_deep）。
            # 同步 SQLite + urllib 必须挪到线程里，别阻塞事件循环
            import asyncio

            # ★ 2026-12-27（深清去重）：同一次回档会有两处先后调到这里——
            #   扫幕 `_swept_for_bot` 先按整只 Bot 的最小回退边界调一次，
            #   `apply_timeline_silent_back` 随后又按本次回退点调一次。第一次
            #   已经把该删的删干净，第二次只能查到「命中 0」——不但白跑一趟，
            #   还会把「0 命中 0 删除」当报告回给前端（实机看到 matched=0 但
            #   库里确实删了 2 条）。这里按 (bot_id, 20s 内) 复用第一次的报告，
            #   返回精确数字（两次传入的回退边界可以差几秒，所以不比较边界）。
            _cache = getattr(self, "_deep_forget_cache", None)
            if not isinstance(_cache, dict):
                _cache = {}
                self._deep_forget_cache = _cache
            _now = time.time()
            _tgt = float(target_ts)
            _hit = None
            # ★ X-02：缓存命中必须同时满足「同 Bot + 20s 内 + 边界相差 ≤2s」；
            #   旧版只比 bot_id ⇒ 20 秒内两次不同边界的回档，第二次整次跳过。
            if not force:
                for _k, _v in list(_cache.items()):
                    if not (isinstance(_k, tuple) and len(_k) == 2 and _k[0] == str(bot_id)):
                        continue
                    if not (isinstance(_v, tuple) and len(_v) == 3 and isinstance(_v[2], dict)):
                        continue
                    if (_now - float(_v[1])) > 20.0:
                        _cache.pop(_k, None)
                        continue
                    if abs(float(_v[0]) - _tgt) <= 2.0:
                        _hit = _v
                        break
            if _hit is not None:
                _rep = dict(_hit[2])
                _rep["reused"] = True
                return _rep
            rep = await asyncio.to_thread(manager.run_deep, _tgt)
            if isinstance(rep, dict) and rep.get("ok"):
                for _k in list(_cache.keys()):
                    _v = _cache.get(_k)
                    if not isinstance(_v, tuple) or len(_v) != 3 or (_now - float(_v[1])) > 20.0:
                        _cache.pop(_k, None)
                _cache[(str(bot_id), round(_tgt, 3))] = (_tgt, _now, rep)
                if len(_cache) > 32:
                    for _k in list(_cache.keys())[:-16]:
                        _cache.pop(_k, None)
            return rep
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"真删记忆异常：{exc!r}"}

    async def _host_chat_purge(
        self, state: Any,
        boundary: Optional[float] = None, until: Optional[float] = None,
    ) -> Dict[str, Any]:
        """把「忘记」在**宿主聊天记录**这一层也做成真的（2026-12-09 国强拍板）。

        记忆库段落 / 事实账本 / 画像快照都已真删（`memory_forget.py`），但宿主
        `mai_messages` 一条不删 ⇒ 宿主每轮现算的「聊天印象」仍会带上被抹掉那段，
        「忘记」在聊天记录这一层是假的。用户拍板：聊天记录这一层能删就删。

        ★ 2026-12-27 修（国强拍板：判据是**剧情时间**，不是「哪条流」）：
          回退到剧情时刻 T ⇒ 只抹**剧情时间晚于 T** 的内容（哪条聊天里的都算，
          因为一只 Bot 只有一条时间线）；T 之前的内容一条都不许动。
          旧版拿 ``state`` 里**历次回退取并集的隐藏窗口**（左界被旧回退拉到
          12-22）当判据清扫全部流 ⇒ 在达不刈私聊只抹了 1 秒，却把尔尔私聊
          12-25/26 的记录也物理删了 ⇒ 画像证据丢失（实测事故）。
          ⇒ 窗口必须由调用方传**本次操作**的区间 ``(boundary, until]``；
            没传就跳过，绝不退回累计并集窗口。

        ⚠️ 物理删（`mai_messages` 没有 `is_deleted` 字段），**不可回收**。
        ⚠️ 失败只写日志 + 返回报告，**绝不阻断**时间线回退（回退本身已落盘）。
        """
        try:
            # ★ 2026-12-27（窗口退役）：不再要求 state 带隐藏窗口——
            #   区间由调用方按本次回退点显式传入 (boundary, until]。
            if state is None:
                state = object()
        except Exception:  # noqa: BLE001
            return {"ok": True, "skipped": True, "reason": "时间线状态不可用"}
        workspace = self._workspace()
        bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if workspace is None or not bot_id:
            return {"ok": False, "reason": "缺工作区或 bot_id，无法真删聊天记录"}
        if boundary is None or until is None:
            return {
                "ok": True, "skipped": True,
                "reason": "缺本次隐藏区间（不按累计并集窗口清扫）",
            }
        try:
            b = float(boundary)
            u = float(until)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "隐藏窗口时间非法"}
        if b <= 0 or u <= b:
            return {"ok": True, "skipped": True, "reason": "隐藏窗口为空"}
        # 判据是剧情时间：窗口内的所有流都算「回退点之后」，窗口外（更早）一律不动
        root = self._bot_instance_root(bot_id) or workspace
        ledger = self._ledger()
        sids: List[str] = []
        if ledger is not None:
            try:
                streams = await self._bot_streams(ledger, bot_id)
                sids = [str(s.get("stream_id") or "") for s in (streams or [])]
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][真删聊天记录] 取本 Bot 聊天流清单失败：%r", exc)
        sids = [s for s in sids if s]
        if not sids:
            return {"ok": True, "skipped": True, "reason": "没有可清理的聊天流"}
        try:
            from .host_chat_purge import purge_host_messages
            import asyncio

            return await asyncio.to_thread(purge_host_messages, root, sids, b, u)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"真删聊天记录异常：{exc!r}"}

    async def _clear_host_sessions_context(
        self, bot_id: str, session_ids: List[str]
    ) -> Dict[str, Any]:
        """★ 2026-12-27（方案②）：让宿主自己清掉这些会话的内存上下文（发 /clear）。

        ⚠️ 临时绕路，不是长期设计（issue #2692）：宿主没给插件「清上下文」接口时才这么干
        ——改 bot_config.toml 白名单 + 角色账号模拟 /clear + 轮询 maisaka_context_cleared
        标记，依赖三处未文档化内部契约（command_permissions 结构 / 信封 user_nickname /
        数据库标记），宿主一改就可能静默失效（完整说明见 chatroom/host_clear.py 模块头）。
        不要在方案②这条链路上继续加功能；官方 API 落地后把本函数内部换成官方调用、
        删 host_clear.py，对外返回 ``{ok, sessions:{sid:{ok,sent,marker_ts}}, max_marker_ts}``
        的约定保持不变。

        ★ 2026-12-28（回档不再超时，国强拍板）：之前每个会话**同步**等宿主落标记 4 秒 +
        写白名单后等 1.2 秒热重载，实机把「回到此处」拖到 11.39 秒 > 宿主组件调用 10 秒
        硬上限 ⇒ 前端 504 报错、还正好卡在宿主生成中把 LLM 客户端热重载打断。现在：
          1. 白名单启动时预热（``prewarm_host_clear_whitelist``），这里只补缺（通常不写盘、
             不触发热重载）；
          2. 只**发** /clear 就立刻返回（``pending=True``、``max_marker_ts=0``）；
          3. 等标记 + 删标记交给后台任务 ``_watch_clear_markers``（宿主忙时补发一次）。

        背景：插件进程里 import 宿主 ``heartflow_manager`` 拿到的是空壳（2026-12-27
        实测无效）。宿主官方唯一的清理入口是 ``/clear`` 指令——插件以角色账号走 maim
        网关发一条 /clear（等同用户自己敲），宿主就会：停该会话的心流运行时 +
        清 planner 会话 + 清末条消息缓存 ⇒ 下一条消息进来时从**已删过的**库重建。
        跨 Bot 的会话由对方进程自己清（本进程没有它的网关连接）。
        """
        try:
            bid = str(bot_id or "").strip()
            own_bid = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
            sids: List[str] = []
            for s in session_ids or []:
                s = str(s or "").strip()
                if s and s not in sids:
                    sids.append(s)
            if not bid or not sids:
                return {"ok": False, "skipped": True, "reason": "缺 Bot 或会话"}
            if own_bid and bid != own_bid:
                return {"ok": False, "skipped": True, "reason": "对方 Bot 的会话由对方进程自己清"}
            gateway = getattr(self._plugin, "_chatroom_gateway", None)
            if gateway is None:
                return {"ok": False, "reason": "网关未就绪"}
            root = self._bot_instance_root(bid) or self._workspace()
            if root is None:
                return {"ok": False, "reason": "定位不到 Bot 实例目录"}
            root = Path(root)
            pool = self._member_map() or {}
            accounts: List[str] = []
            plat_of: Dict[str, str] = {}
            nick_of: Dict[str, str] = {}
            for m in pool.values():
                acc = str(m.get("account") or "").strip()
                if not acc:
                    continue
                plat = str(m.get("platform") or DEFAULT_PLATFORM).strip().lower() or DEFAULT_PLATFORM
                if acc not in accounts:
                    accounts.append(acc)
                plat_of.setdefault(acc, plat)
                if acc not in nick_of:
                    nick_of[acc] = str(
                        m.get("display_name") or m.get("nickname") or m.get("name") or acc
                    )
            if not accounts:
                return {"ok": False, "reason": "没有可用的角色账号"}
            # ★ 2026-12-28：群聊 /clear 固定用**本 Bot 自己**的角色账号（确定性），
            #   以前取 accounts[0]（成员表遍历顺序），换只 Bot/换台顺序就变。
            own_acct = ""
            for m in pool.values():
                if str(m.get("bot_id") or "") == own_bid and str(m.get("account") or "").strip():
                    own_acct = str(m.get("account") or "").strip()
                    break
            if not own_acct:
                own_acct = accounts[0]
            # 群聊会话 → 虚拟群 group_id（顺带群名：宿主 from_maim_message 断言
            # group_name 必须是 str，缺了直接 AssertionError 被 gather 吞掉 ⇒
            # 2026-12-28 实机：群聊 /clear 永远不执行、宿主日志一行都没有）
            gid_by_sid: Dict[str, str] = {}
            gname_by_sid: Dict[str, str] = {}
            try:
                rooms = await self._alread(self._ledger().list_rooms)
            except Exception:  # noqa: BLE001
                rooms = []
            for r in rooms or []:
                rid = str((r or {}).get("room_id") or "").strip()
                if not rid:
                    continue
                gid = str((r or {}).get("group_id") or "") or virtual_group_id(rid)
                sid_g = session_id_for_group(gid)
                gid_by_sid[sid_g] = gid
                gname_by_sid[sid_g] = str((r or {}).get("name") or rid)
            # 会话 → (发送者账号, 群 id；私聊为 None, 群名；私聊为 "", 昵称)
            plan: List[Tuple[str, str, Optional[str], str, str]] = []
            for sid in sids:
                if sid in gid_by_sid:
                    gid = gid_by_sid[sid]
                    plan.append((
                        sid, own_acct, gid, gname_by_sid.get(sid, gid),
                        nick_of.get(own_acct, own_acct),
                    ))
                    continue
                acct = ""
                for m in pool.values():
                    acc = str(m.get("account") or "").strip()
                    if not acc:
                        continue
                    plat = str(m.get("platform") or DEFAULT_PLATFORM)
                    if session_id_for_private(acc, plat) == sid:
                        acct = acc
                        break
                if not acct:
                    return {"ok": False, "reason": f"认不出会话对应的角色：{sid[:12]}"}
                plan.append((sid, acct, None, "", nick_of.get(acct, acct)))
            # ① 只给**本次真的会发 /clear 的账号**补白名单（启动已预热 ⇒ 通常无事发生）
            try:
                from .host_clear import ensure_clear_allow_users

                cfg_path = root / "config" / "bot_config.toml"
                need: List[str] = []
                for _sid, acct, _gid, _gname, _nick in plan:
                    sc = f"{plat_of.get(acct, DEFAULT_PLATFORM)}:{acct}"
                    if sc not in need:
                        need.append(sc)
                perm = await asyncio.to_thread(ensure_clear_allow_users, cfg_path, need)
                if isinstance(perm, dict) and perm.get("changed"):
                    # 正常不该走到这里（启动已预热）；只有新加角色/账号漏预热时才会写盘
                    _log.warning(
                        "[聊天室][清宿主上下文] 白名单缺账号，临时补写 core.clear：新增 %s"
                        "（等宿主热重载；会清一次 LLM 客户端缓存）",
                        perm.get("added"),
                    )
                    await asyncio.sleep(0.8)
                elif isinstance(perm, dict) and not perm.get("ok"):
                    _log.warning(
                        "[聊天室][清宿主上下文] 写 core.clear 白名单未成功：%s",
                        perm.get("reason"),
                    )
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][清宿主上下文] 补白名单异常：%r", exc)
            # ② 发 /clear（**不等标记**，后台任务负责确认 + 删标记）
            recent = getattr(self, "_recent_host_clears", None)
            if not isinstance(recent, dict):
                recent = {}
                self._recent_host_clears = recent
            now = time.time()
            detail: Dict[str, Dict[str, Any]] = {}
            sent_items: List[Dict[str, Any]] = []
            for sid, user_id, gid, gname, nick in plan:
                hit = recent.get(sid)
                if isinstance(hit, dict) and (now - float(hit.get("at") or 0.0)) < 8.0:
                    detail[sid] = {"ok": True, "sent": False, "reused": True, "marker_ts": 0.0}
                    continue
                sent = False
                t0 = time.time()
                # 先占位再 await：同一轮里 _swept_for_bot 与后面回退会并发各调一次
                # （2026-12-28 实测 30ms 内发了两条 /clear），占位后第二次直接复用。
                recent[sid] = {"at": t0}
                try:
                    # ⚠️ 必须带 user_nickname（缺了宿主 from_maim_message 断言失败被
                    #    gather 吞掉）与 group_name（群聊缺了同样断言失败被吞，群聊
                    #    /clear 一直静默不执行）。
                    sent = bool(
                        await gateway.send_text(
                            bid, "/clear", user_id=user_id,
                            user_nickname=nick, group_id=gid, group_name=gname,
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][清宿主上下文] 发 /clear 失败（会话 %s）：%r", sid[:12], exc)
                if not sent:
                    recent.pop(sid, None)
                    detail[sid] = {"ok": False, "sent": False}
                    continue
                detail[sid] = {"ok": True, "sent": True, "pending": True, "marker_ts": 0.0}
                recent[sid] = {"at": time.time()}
                sent_items.append(
                    {"sid": sid, "t0": t0, "user_id": user_id, "gid": gid,
                     "gname": gname, "nick": nick}
                )
            if sent_items:
                self._spawn_clear_watch(bid, root, sent_items)
            ok_n = sum(1 for v in detail.values() if v.get("ok"))
            _log.info(
                "[聊天室][清宿主上下文] 已发 /clear 会话 %d 个（后台等宿主落标记；本次共 %d 个会话）",
                len(sent_items), len(plan),
            )
            return {
                "ok": ok_n == len(plan) and ok_n > 0,
                "sessions": detail,
                "max_marker_ts": 0.0,
                "pending": bool(sent_items),
            }
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][清宿主上下文] 异常：%r", exc)
            return {"ok": False, "reason": f"清宿主上下文异常：{exc!r}"}

    def _spawn_clear_watch(
        self, bot_id: str, root: Path, items: List[Dict[str, Any]]
    ) -> None:
        """★ 2026-12-28：后台确认 /clear 落标记 + 删标记（不占回档同步链路）。"""
        try:
            task = asyncio.create_task(self._watch_clear_markers(bot_id, root, items))
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][清宿主上下文] 起后台确认任务失败：%r", exc)
            return
        tasks = getattr(self, "_clear_watch_tasks", None)
        if not isinstance(tasks, set):
            tasks = set()
            self._clear_watch_tasks = tasks
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def _watch_clear_markers(
        self, bot_id: str, root: Path, items: List[Dict[str, Any]]
    ) -> None:
        """后台任务：等每个会话的 ``maisaka_context_cleared`` 标记，确认后删掉标记行。

        ⚠️ 方案②临时绕路的一部分（issue #2692；见 host_clear.py 模块头）。
        宿主忙（正在生成回复）时 /clear 可能迟迟不执行甚至被静默吞掉（2026-12-28
        04:29 实机：发了两条都没落标记、宿主日志一条 clear 都没有）⇒ 等不到就
        隔 2 秒补发一次；仍等不到只记 WARNING（不阻断任何东西，可手动再点一次回档）。
        标记必须删：宿主恢复上下文按最后一条标记截断，留着会把回档保留的旧剧情也丢掉。
        """
        gateway = getattr(self._plugin, "_chatroom_gateway", None)
        db_path = Path(root) / "data" / "MaiBot.db"
        try:
            from .host_clear import delete_clear_markers, wait_clear_marker
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][清宿主上下文] 后台确认缺模块：%r", exc)
            return
        for item in items:
            sid = str(item.get("sid") or "")
            t0_first = float(item.get("t0") or time.time())
            try:
                mark = await asyncio.to_thread(wait_clear_marker, db_path, sid, t0_first, 10.0)
                if not (isinstance(mark, dict) and mark.get("ok")):
                    # 宿主可能正忙着生成：稍后补发一次
                    if gateway is not None:
                        await asyncio.sleep(2.0)
                        t0b = time.time()
                        try:
                            await gateway.send_text(
                                bot_id, "/clear",
                                user_id=str(item.get("user_id") or ""),
                                user_nickname=str(item.get("nick") or ""),
                                group_id=item.get("gid"),
                                group_name=str(item.get("gname") or ""),
                            )
                        except Exception as exc:  # noqa: BLE001
                            _log.warning("[聊天室][清宿主上下文] 补发 /clear 失败：%r", exc)
                        mark = await asyncio.to_thread(wait_clear_marker, db_path, sid, t0b, 8.0)
                if isinstance(mark, dict) and mark.get("ok"):
                    try:
                        n_del = await asyncio.to_thread(delete_clear_markers, db_path, sid, t0_first)
                    except Exception as exc:  # noqa: BLE001
                        n_del = 0
                        _log.warning(
                            "[聊天室][清宿主上下文] 删 /clear 标记失败（会话 %s）：%r",
                            sid[:12], exc,
                        )
                    _log.info(
                        "[聊天室][清宿主上下文] 后台确认宿主已执行 /clear（会话 %s，标记时间=%s），"
                        "已删标记消息 %d 条",
                        sid[:12], (mark or {}).get("marker_ts"), n_del,
                    )
                else:
                    _log.warning(
                        "[聊天室][清宿主上下文] 后台未等到 /clear 标记（会话 %s）：宿主可能正忙或"
                        "指令未执行，该会话内存上下文未清（可再点一次回档）",
                        sid[:12],
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][清宿主上下文] 后台确认异常（会话 %s）：%r", sid[:12], exc)

    async def prewarm_host_clear_whitelist(self) -> Dict[str, Any]:
        """★ 2026-12-28：启动时把 /clear 白名单**预先写好**（只加不删、幂等）。

        为什么放启动：回档中途写 bot_config.toml 会触发宿主热重载（清 LLM 客户端
        缓存）⇒ 把正在生成的模型请求打断（2026-12-28 04:29 实机：回档期间
        04:29:44/04:30:00 两次热重载，两只 Bot 的请求都被打断切备用模型）。
        启动时写一次（有变化才写盘），之后回档只发 /clear、不再碰配置文件。
        ⚠️ 方案②临时绕路（issue #2692）；失败只记日志。
        """
        try:
            bid = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
            if not bid:
                return {"ok": False, "reason": "缺 Bot 标识"}
            root = self._bot_instance_root(bid) or self._workspace()
            if root is None:
                return {"ok": False, "reason": "定位不到 Bot 实例目录"}
            pool = self._member_map() or {}
            scoped: List[str] = []
            for m in pool.values():
                acc = str(m.get("account") or "").strip()
                if not acc:
                    continue
                plat = str(m.get("platform") or DEFAULT_PLATFORM).strip().lower() or DEFAULT_PLATFORM
                sc = f"{plat}:{acc}"
                if sc not in scoped:
                    scoped.append(sc)
            if not scoped:
                return {"ok": True, "changed": False, "added": [], "reason": "没有角色账号"}
            from .host_clear import ensure_clear_allow_users

            perm = await asyncio.to_thread(
                ensure_clear_allow_users, Path(root) / "config" / "bot_config.toml", scoped
            )
            if isinstance(perm, dict) and perm.get("changed"):
                _log.info(
                    "[聊天室][清宿主上下文] 启动预热 core.clear 白名单：新增 %s（宿主将热重载一次）",
                    perm.get("added"),
                )
            elif isinstance(perm, dict) and not perm.get("ok"):
                _log.warning(
                    "[聊天室][清宿主上下文] 启动预热 core.clear 白名单未成功：%s",
                    perm.get("reason"),
                )
            return perm if isinstance(perm, dict) else {"ok": bool(perm)}
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][清宿主上下文] 启动预热白名单异常：%r", exc)
            return {"ok": False, "reason": f"预热白名单异常：{exc!r}"}

    def _note_rollback_guard(self, bot_id: str, boundary_ts: float) -> None:
        """★ 2026-12-28（方案 B）：记下最近一次回档边界，供「迟到回复丢弃后补清记忆」用。

        只在到达**新消息之前**有效：``_on_voided_reply_dropped`` 会查账本里回档之后
        有没有新消息，有就不敢再按旧边界深清（会误删新剧情刚产生的记忆）。
        """
        bid = str(bot_id or "").strip()
        try:
            b = float(boundary_ts)
        except (TypeError, ValueError):
            return
        if not bid or b <= 0:
            return
        guards = getattr(self, "_rollback_guard", None)
        if not isinstance(guards, dict):
            guards = {}
            self._rollback_guard = guards
        now = time.time()
        guards[bid] = {
            "boundary": b,
            "wall": now,
            "wall_str": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        }

    async def _on_voided_reply_dropped(
        self, bot_id: str = "", message_id: str = "", segment_id: str = "",
        delivery_id: str = "", reason: str = "", room_id: str = "", text: str = "",
    ) -> Dict[str, Any]:
        """★ 2026-12-28（方案 B）：Collector 丢弃迟到回复后，宿主侧也要清干净。

        1. 按 message_id 精确删掉宿主 ``mai_messages`` 那一行（不按时间窗扫，绝不
           误伤新消息）—— 否则宿主拼上下文、摘要写回仍会带着它；
        2. 若该 Bot 最近做过回档且回档后还没新消息（守卫有效），再按回档边界补清
           一次记忆（迟到回复可能触发宿主摘要，把已抹掉的内容又写回记忆库）。
        """
        report: Dict[str, Any] = {"ok": True, "host_deleted": 0, "memory": None}
        bid = str(bot_id or getattr(self._plugin, "_chatroom_bot_id", "") or "")
        try:
            root = self._bot_instance_root(bid) or self._workspace()
            if root is not None and message_id:
                from .host_chat_purge import delete_host_message_by_id

                rep = await asyncio.to_thread(delete_host_message_by_id, root, message_id)
                report["host_deleted"] = int((rep or {}).get("deleted") or 0)
        except Exception as exc:  # noqa: BLE001
            _log.warning(
                "[聊天室][迟到回复清理] 删宿主聊天记录失败（message=%s）：%r",
                str(message_id)[:24], exc,
            )
        guard = (getattr(self, "_rollback_guard", {}) or {}).get(bid)
        if isinstance(guard, dict):
            try:
                ledger = self._ledger()
                fresh = (
                    await self._alread(
                        ledger.count_messages_since, str(guard.get("wall_str") or "")
                    )
                    if ledger is not None else 1
                )
            except Exception:  # noqa: BLE001
                fresh = 1        # 查不到就当已有新消息：宁可不补清，不误删
            age = time.time() - float(guard.get("wall") or 0.0)
            boundary = float(guard.get("boundary") or 0.0)
            if int(fresh or 0) <= 0 and age <= 180.0 and boundary > 0:
                try:
                    report["memory"] = await self._silent_memory_delete(
                        "", boundary, bid, force=True
                    )
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][迟到回复清理] 补清记忆失败：%r", exc)
        _log.info(
            "[聊天室][迟到回复清理] 丢弃迟到回复（%s）message=%s：删宿主记录 %d 条%s",
            reason or "被取消/作废", str(message_id)[:24],
            int(report.get("host_deleted") or 0),
            "；并按回档边界补清记忆" if report.get("memory") else "",
        )
        return report

    # ---- 时光机 add / back 的记忆副作用（2026-12-03 国强拍板：都要能重算画像）----
    def _bot_instance_root(self, bot_id: str) -> Optional[Path]:
        """``bot_id`` → 该 Bot 的**实例根**（含 ``data/MaiBot.db``、``data/a-memorix``）。

        ⚠️ 2026-12-13：``self._workspace()`` 是**共享工作区根**（放 ``host/webui.json``
        的地方），不是某个 Bot 的实例根。一号的实例根恰好就是工作区根，所以
        「在一号进程里删一号的记录」一直是对的 —— 一旦跨 Bot（给二号改剧情时间）
        就会去翻**一号**的 ``data/``，那当然什么都找不到。按 registry 的
        ``directory`` 定位才准（与 ``memory_write.py`` / ``hostinfo.py`` 同一口径）。
        """
        workspace = self._workspace()
        bid = str(bot_id or "").strip()
        if workspace is None or not bid:
            return None
        try:
            from .hostinfo import bot_working_dir, read_bots
        except Exception:  # noqa: BLE001
            return None
        try:
            for row in read_bots(Path(workspace)):
                if str(row.get("bot_id") or "") == bid:
                    return bot_working_dir(
                        Path(workspace), str(row.get("directory") or ".")
                    )
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][真删聊天记录] 读 Bot 名单失败：%r", exc)
        return None

    async def _purge_host_chat_for_stream(
        self, bot_id: str, stream_id: str, boundary: float, until: float,
    ) -> Dict[str, Any]:
        """把「被忘掉的那一段」在**宿主聊天记录**里也真删掉（2026-12-13 立项）。

        ★ 现行口径（2026-12-27 起）：``boundary`` / ``until`` 由调用方按**本次回退点**
          传入（不再读落盘隐藏窗口；窗口已退役），只删 ``(boundary, until]`` 左开右闭；
          失败只回报告，绝不阻断。

        历史背景（2026-12-13）：用户实测注入旁白回到第 3 幕，Bot 却还记得第 3、4 幕
        并拿来调侃。当时三层数据里「忘」只做了两层：

        ============  ==========================================  ==========
        层            处理                                         状态
        ============  ==========================================  ==========
        插件账本幕    ``truncate_from`` 置灰（页面看不到）          早就做了
        记忆库摘要    ``memory_forget`` 软删 ``chat_summary:*``    当时只做摘要
        宿主聊天记录  ``mai_messages`` —— **一条没删**             这里补上
        ============  ==========================================  ==========
        （2026-12-27 起记忆库改为全流深清 ``run_deep``，不再只删摘要。）

        宿主每轮把最近消息拼进上下文 ⇒ 不删 ``mai_messages``，
        「忘记」在聊天记录这一层永远是假的（``host_chat_purge.py`` 早就写好了，
        只是**从来没人调用**）。
        区间之外（拨表之后新产生的对话）一个字不动。
        """
        sid = str(stream_id or "").strip()
        if not sid or boundary <= 0 or until <= boundary:
            return {"ok": True, "skipped": True, "reason": "缺流或窗口为空"}
        root = self._bot_instance_root(bot_id)
        if root is None:
            return {"ok": False, "reason": "定位不到该 Bot 的实例目录"}
        try:
            from .host_chat_purge import purge_host_messages
            import asyncio

            return await asyncio.to_thread(
                purge_host_messages, root, [sid], float(boundary), float(until)
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"真删聊天记录异常：{exc!r}"}

    # ---- 时光机 add / back 的记忆副作用（2026-12-03 国强拍板：都要能重算画像）----
    async def _timeline_memory_apply(
        self, sub: str, narrative: str, target_ts: float = 0.0,
        bot_id: str = "", old_story_now: float = 0.0, force: bool = False,
    ) -> Dict[str, Any]:
        """时光机改时间成功后，同步处理记忆层（不阻断剧情，失败只回报告）。

        - ``add`` / ``set``：把旁白写成 bot 名下的「已定约定」事实 → 宿主自动重算画像。
        - ``back``：① 撤回 target_ts 之后 add 写进去的约定事实；
                    ② 调 ``_silent_memory_delete`` 做**全流深清**（2026-12-27 起不再只删
                    单流摘要：摘要 / 人物事实 / 画像 / 长期记忆 / fact 账本一并清，同样触发画像重算）。
        ``set`` 一并删目标时刻之后的旧记忆——剧情被改写，旧记忆不该再撑着画像。
        ⚠️ 2026-12-04 跨 Bot 指挥：``bot_id`` 指定记忆写到**目标 Bot** 名下
           （私聊对方 Bot / 群聊房间内 Bot），不传才落到当前 Bot。
        """
        if sub not in ("add", "set", "back"):
            return {"ok": True, "skipped": True, "reason": "非 add/set/back"}
        workspace = self._workspace()
        bot_id = str(bot_id or getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if workspace is None or not bot_id:
            return {"ok": False, "reason": "缺工作区或 bot_id，无法处理记忆"}
        try:
            from .memory_write import MemoryWriteManager
            import asyncio

            manager = MemoryWriteManager(workspace, bot_id)
            if sub in ("add", "set"):
                report: Dict[str, Any] = {}
                if sub == "set" and target_ts > 0:
                    # ★ X-01（2026-12-31）：set 的 target_ts 是**剧情时刻**（故事墙钟
                    #   mktime），不是真实 epoch。必须按操作前的剧情偏移换算回真实时刻
                    #   再深清；且只有真正后退才清，前进一律不删任何记忆（旧代码把
                    #   剧情时刻当真实时刻 ⇒ offset<0 时前进 δ<|offset| 会误删最近
                    #   |offset|−δ 分钟的全流记忆）。
                    _old_story = float(old_story_now or 0.0)
                    if _old_story <= 0:
                        try:
                            _old_story = time.time() + float(
                                await self._effective_timeline_offset(bot_id)
                            )
                        except Exception:  # noqa: BLE001
                            _old_story = 0.0
                    _tgt_story = float(target_ts)
                    if _old_story > 0 and _tgt_story < _old_story:
                        _t_real = _tgt_story - (_old_story - time.time())
                        if _t_real > 0:
                            # 先清旧记忆，再写本次设定事实——否则刚写的 claim 会被同批删掉。
                            report["purge"] = await self._silent_memory_delete(
                                self._current_stream_id(), float(_t_real), bot_id
                            )
                written = await asyncio.to_thread(manager.write, narrative)
                report.update({"ok": bool(written.get("ok")), "write": written})
                return report

            # back：先撤回 add 写的约定，再删对话摘要
            retracted: List[str] = []
            if target_ts > 0:
                for cid in await asyncio.to_thread(manager.collect_appointments, target_ts):
                    res = await asyncio.to_thread(manager.retract, cid)
                    if isinstance(res, dict) and res.get("ok"):
                        retracted.append(cid)
            purged = await self._silent_memory_delete(
                self._current_stream_id(), float(target_ts), bot_id, force=force
            ) if target_ts > 0 else {"ok": False, "reason": "无目标时间，跳过摘要删除"}
            return {
                "ok": bool(purged.get("ok")) or bool(retracted),
                "retracted": retracted,
                "purge": purged,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"时光机记忆处理异常：{exc!r}"}

    def _current_stream_id(self) -> str:
        """当前正在操作的聊天流（由 _submit_narrator_* 在调用前置入）。"""
        return str(getattr(self, "_tl_active_stream", "") or "")

    @staticmethod
    def _timeline_target_ts(sub: str, rest: str) -> float:
        """从时光机子命令算出「目标真实时刻」，供记忆层按同一时间轴筛选。

        - back ``"10h"`` → 现在 - 10 小时
        - set ``"2026-12-03 09:00"`` → 该绝对时刻（真实轴）
        - add → 0（新写入约定，不需要删旧记忆）
        """
        import re as _re
        import time as _time
        parts = str(rest or "").strip().split(maxsplit=1)
        token = parts[0] if parts else ""
        if sub == "back":
            m = _re.match(r"^(\d+(?:\.\d+)?)([dhms])$", token)
            if not m:
                return 0.0
            factor = {"d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0}[m.group(2)]
            return float(_time.time()) - float(m.group(1)) * factor
        if sub == "set":
            m = _re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{2}):(\d{2})(?::(\d{2}))?)?", token)
            if not m:
                return 0.0
            try:
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                hh = int(m.group(4) or 0); mm = int(m.group(5) or 0); ss = int(m.group(6) or 0)
                return float(_time.mktime((y, mo, d, hh, mm, ss, 0, 0, -1)))
            except (ValueError, OverflowError):
                return 0.0
        return 0.0

    @staticmethod
    def _story_offset_for_timemachine(anchor_ts: float, number: Any, unit: str, direction: str) -> float:
        """时光机旁白幕要冻结的剧情偏移（故事时刻 − 现实时刻，2026-12-04）。

        与 build_mk_lines 同一套换算，只是多减一个现实时刻：
        - 前进：锚点 + 幅度；后退：锚点 − 幅度；没选时间：锚点（= 当前偏移）。
        """
        delta = narrator.duration_seconds(number, unit)
        anchor = float(anchor_ts or 0.0)
        if delta > 0 and str(direction or "forward").strip().lower() in ("back", "backward", "后退"):
            target = anchor - delta
        else:
            target = anchor + delta
        return float(target) - time.time()

    def _current_timeline_offset(self) -> float:
        """兼容旧同步调用的本地 offset。"""
        getter = getattr(self._plugin, "_current_timeline_offset", None)
        try:
            return float(getter() or 0.0) if getter is not None else 0.0
        except Exception:  # noqa: BLE001
            return 0.0

    async def _effective_timeline_offset(self, bot_id: str = "") -> float:
        """读取目标 Bot 的有效偏移；远端未有时钟行时读其 tl_self。"""
        plugin = self._plugin
        bid = str(bot_id or getattr(plugin, "_chatroom_bot_id", "") or "")
        ledger = self._ledger()
        if bid and ledger is not None:
            try:
                row = await ledger.run(ledger.get_timeline_clock, bid)
                if row is not None:
                    now = time.time()
                    if bool(row.get("locked")):
                        return float(row.get("story_cursor_ts") or 0.0) - now
                    return float(row.get("offset_sec") or 0.0)
                    # plugin imports the pure timeline module as ``tl``; the local
                    # self offset remains a safe fallback if that module is unavailable.
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][时间锁] 读取 Bot 时钟失败（Bot=%s）：%r", bid[:12], exc)
        host_bid = str(getattr(plugin, "_chatroom_bot_id", "") or "")
        if bid and host_bid and bid != host_bid:
            peer_reader = getattr(plugin, "_load_peer_timeline", None)
            if peer_reader is not None:
                try:
                    state = peer_reader(bid)
                    if state is not None:
                        return float(getattr(state, "offset_sec", 0.0) or 0.0)
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][时间锁] 读远端 Bot 时间失败（Bot=%s）：%r", bid[:12], exc)
        return self._current_timeline_offset()

    def _timeline_persisted_offset(
        self, bot_id: str = "", strict: bool = False
    ) -> Optional[float]:
        """读取旧时间线落盘偏移，供缺少幕偏移快照的历史幕回退使用。

        ``strict=True``（F-03 写路径）区分「确实没偏移」与「读失败」：
        失败返回 None，调用方必须中止对齐；旧调用点仍拿到 0.0。
        """
        plugin = self._plugin
        bid = str(bot_id or getattr(plugin, "_chatroom_bot_id", "") or "")
        host_bid = str(getattr(plugin, "_chatroom_bot_id", "") or "")
        try:
            if bid and bid == host_bid:
                getter = getattr(plugin, "_current_timeline_offset", None)
                return float(getter() or 0.0) if getter is not None else 0.0
            # ★ F-03 补强：strict 路径必须走严格读，旧包装会把坏 JSON/权限错误
            #   吞成 None ⇒ 0.0，导致「偏移读失败」仍按 0 偏移写共享时钟。
            if strict:
                strict_reader = getattr(plugin, "_load_peer_timeline_ex", None)
                if strict_reader is not None and bid:
                    probe = strict_reader(bid) or {}
                    if probe.get("kind") == "error":
                        raise RuntimeError(
                            "读取对方 Bot 时间线失败：" + str(probe.get("error") or "")
                        )
                    state = probe.get("state")
                    return float(getattr(state, "offset_sec", 0.0) or 0.0)
                # 没有严格读接口时，旧包装返回 None 无法区分故障，按失败处理。
                peer_reader = getattr(plugin, "_load_peer_timeline", None)
                state = peer_reader(bid) if bid and peer_reader is not None else None
                if state is None:
                    raise RuntimeError("旧时间线偏移不可读（无严格读接口）")
                return float(getattr(state, "offset_sec", 0.0) or 0.0)
            peer_reader = getattr(plugin, "_load_peer_timeline", None)
            state = peer_reader(bid) if bid and peer_reader is not None else None
            return float(getattr(state, "offset_sec", 0.0) or 0.0)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][时间锁] 读取旧时间线偏移失败（Bot=%s）：%r", bid[:12], exc)
            return None if strict else 0.0

    @staticmethod
    def _timeline_boundary(plugin: Any, stream_id: str, fallback: float = 0.0) -> float:
        """历史辅助（现行无调用方）：读时光机**落盘**的隐藏区间左界，读不到退回现算值。

        ★ 2026-12-27 窗口退役后 ``plan_backward`` 会清空窗口字段 ⇒
        ``plugin.get_timeline_boundary`` 正常返回 0；现行回退边界由调用方按本次操作传入。
        历史（2026-12-03）：back 删记忆当时以落盘隐藏区间为准，避免故事时间被 add
        推走后与「现在 − 本次幅度」错位。
        """
        getter = getattr(plugin, "get_timeline_boundary", None)
        if getter is None:
            return float(fallback or 0.0)
        try:
            value = float(getter(stream_id) or 0.0)
        except Exception:  # noqa: BLE001
            return float(fallback or 0.0)
        # ⚠️ 落盘 boundary=None（未来态回退不建隐藏区间）= 没有任何真实消息该藏
        #    ⇒ 返回 0，调用方据此**跳过**记忆删除/账本置灰。
        #    绝不能退回「现在−幅度」现算——那会在故事时间仍领先现实时误删记忆。
        return value if value > 0 else 0.0

    async def _void_by_boundary(
        self, ledger: Any, room_key: str, boundary_ts: float,
        exclude_segment_id: str = "",
    ) -> Dict[str, Any]:
        """时光机 back：按调用方传入的本次回退左界把旧段置灰（页面也跟着灰）。

        ``exclude_segment_id`` 用于私聊——私聊是先投旁白段再改时间，
        不排除的话刚投的旁白会被自己触发的回退灰掉。群聊投递在改时间之后，留空。
        """
        if ledger is None or not boundary_ts or boundary_ts <= 0:
            return {"ok": False, "reason": "无隐藏边界，跳过置灰"}
        try:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(boundary_ts)))
        except (ValueError, OverflowError, OSError) as exc:
            return {"ok": False, "reason": f"边界时间转换失败：{exc!r}"}
        try:
            count = await ledger.run(
                ledger.void_segments_after, room_key, stamp, exclude_segment_id
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"按时间置灰失败：{exc!r}"}
        return {"ok": True, "voided": int(count or 0), "boundary_stamp": stamp}

    # ---- 对齐开倒车的置灰（2026-12-04 用户拍板：等同点了「回到此处」）------
    #
    # 复用「回到此处」的三个零件：``truncate_from``（灰）+ 落盘隐藏左界
    # （失忆边界）+ ``_timeline_memory_apply("back")``（删摘要）。
    # ⚠️ 不能整函数调 shell_truncate_from：它的静默回退把剧情时间落到
    #    「那一幕的发言时刻」，而对齐必须落到源 Bot 的精确时刻（否则两边
    #    剧情时间仍不相等，同步白做）；私聊版还有「已进群聊就拒绝」守卫。
    #    所以时间走对齐自己的 set，置灰/删摘要走下面的零件。

    @staticmethod
    def _swept_cutoff(
        segments: List[Dict[str, Any]], new_story_ts: float,
        pre_offset: float = 0.0, exclude_segment_id: str = "",
        force_seq: int = 0,
    ) -> Tuple[int, float]:
        """被倒车扫掉的幕 → (截断点 seq, 隐藏左界 B)。0 个被扫幕 ⇒ (0, 0.0)。

        判据 = 页面口径「``created_at + 冻结偏移`` > 新剧情时刻」——就是你翻页面
        看到的「多出的幕」（2026-12-04 幕为准，国强拍板：有 N 个就灰 N 忘 N，
        0 个就啥也别干）。老幕没冻偏移（NULL）⇒ 退回 ``pre_offset``（前端同款）。

        ★ 2026-12-28（重放剧情修复）：``force_seq`` = 点的那一幕段号，命中即算被
          扫（即使它的剧情时刻 == 落点）。「剧情重放」落点就是被点那一幕自己的
          剧情时间，纯「严格大于」会把它自己排除掉（什么都不作废）；重放语义是
          「先抹除（含被点那一幕）再播放」，故由调用方传入本幕段号强制命中。
          「抹除剧情」与其它调用方（对齐/时光机）不传，行为与改前逐字一致。

        - 截断点 = 第一个被扫幕的 ``seq``（``truncate_from`` 从这幕起全作废，
          与「回到此处」同句；其后剧情时刻更早的倒挂幕一并扫掉）。
        - B = 那一幕的 ``created_at − 1s``（本次回退边界左开右闭，减 1 秒才罩得住那幕；
          变量沿用旧名 hide_boundary，2026-12-27 窗口退役后只作为删宿主记录/深清的边界）。
        - ``exclude_segment_id``：私聊先投旁白段再改时间，刚投那段不算被扫。
        """
        if new_story_ts is None or float(new_story_ts) <= 0:
            return 0, 0.0
        exclude = str(exclude_segment_id or "").strip()
        try:
            force = int(force_seq or 0)
        except (TypeError, ValueError):
            force = 0
        for seg in segments or []:
            if exclude and str(seg.get("segment_id") or "") == exclude:
                continue
            raw = str(seg.get("created_at") or "")
            try:
                ts = float(time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M:%S")))
            except (TypeError, ValueError, OverflowError):
                continue
            off = seg.get("story_offset_sec")
            try:
                off_f = float(off) if off is not None else float(pre_offset or 0.0)
            except (TypeError, ValueError):
                off_f = float(pre_offset or 0.0)
            try:
                seq = int(seg.get("seq") or 0)
            except (TypeError, ValueError):
                continue
            if ts + off_f > float(new_story_ts) or (force > 0 and seq == force):
                if seq > 0:
                    return seq, max(0.0, ts - 1.0)
        return 0, 0.0

    @staticmethod
    def _swept_until(
        segments: List[Dict[str, Any]], cutoff_seq: int, exclude_segment_id: str = "",
    ) -> float:
        """被扫区间的**右界**（真实轴，给「真删宿主聊天记录」用，2026-12-13）。

        为什么右界不能直接取 ``time.time()``：私聊是先投新旁白幕、再拨表 ——
        新旁白幕的 ``created_at`` 就是「旧剧情到此为止」的分界线。取 now 会把
        **她对着新旁白说的那句话**也一起删掉（那已经属于拨表之后的新对话）。

        ⇒ 右界 = 被排除的那一幕（新旁白）的 ``created_at``；没有新幕
        （「回到此处-抹除」/ 群聊投递在改时间之后）⇒ 删到此刻即可。

        左开右闭 ``(boundary, until]``，与新旁白幕同秒的消息仍算旧剧情（删）。
        """
        exclude = str(exclude_segment_id or "").strip()
        if exclude:
            for seg in segments or []:
                if str(seg.get("segment_id") or "") != exclude:
                    continue
                try:
                    if int(seg.get("seq") or 0) < int(cutoff_seq or 0):
                        break
                except (TypeError, ValueError):
                    break
                raw = str(seg.get("created_at") or "")
                try:
                    return float(time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M:%S")))
                except (TypeError, ValueError, OverflowError):
                    break
        return float(time.time())

    @staticmethod
    def _align_cutoff_seq(
        segments: List[Dict[str, Any]], target_story_ts: float, pre_offset: float = 0.0
    ) -> int:
        """对齐置灰的截断点（兼容入口，内部走 `_swept_cutoff`）。"""
        cutoff, _ = ChatroomService._swept_cutoff(segments, target_story_ts, pre_offset)
        return cutoff

    async def _align_target_streams(
        self, ledger: Any, dst_bid: str, dst_member_id: str
    ) -> List[Dict[str, Any]]:
        """目标 Bot 的全部聊天流：群聊房间（成员含它）+ 私聊线程（对方是它）。

        ``stream_id`` 供删摘要用：群聊 = 虚拟群 session（session_id_for_group）；
        私聊 = 发言人 session（session_id_for_private），拿不到发言人账号就留空
        （那条流只灰不删）。私聊归属双保险：投递反查 peer_bot_id == dst，
        或 room_id 前缀 ``private_<dst>_``（member id 自带下划线，只能前缀匹配）。
        """
        out: List[Dict[str, Any]] = []
        mid = str(dst_member_id or "")
        try:
            rooms = await self._alread(ledger.list_rooms)
        except Exception:  # noqa: BLE001
            rooms = []
        for room in rooms or []:
            room_id = str(room.get("room_id") or "")
            if not room_id:
                continue
            try:
                members = await self._alread(ledger.list_room_members, room_id)
            except Exception:  # noqa: BLE001
                continue
            ids = {str(m.get("member_id") or "") for m in members or []}
            if mid and mid in ids:
                gid = str(room.get("group_id") or "") or virtual_group_id(room_id)
                out.append({
                    "room_id": room_id,
                    "kind": "group",
                    "stream_id": session_id_for_group(gid),
                })
        try:
            threads = await self._alread(ledger.list_private_rooms)
        except Exception:  # noqa: BLE001
            threads = []
        pool = self._member_map() or {}
        for th in threads or []:
            tid = str(th.get("thread_id") or "")
            if not tid:
                continue
            peer = str(th.get("peer_bot_id") or "")
            mine = (str(dst_bid or "") and peer == str(dst_bid)) or (
                mid and tid.startswith(f"private_{mid}_")
            )
            if not mine:
                continue
            stream_id = ""
            my_member = pool.get(str(th.get("my_member_id") or "")) or {}
            account = str(my_member.get("account") or "")
            if account:
                stream_id = session_id_for_private(
                    account, str(my_member.get("platform") or DEFAULT_PLATFORM)
                )
            out.append({"room_id": tid, "kind": "private", "stream_id": stream_id})
        return out

    async def _align_void_streams(
        self, ledger: Any, dst_bid: str, dst_member_id: str,
        target_story_ts: float, pre_offset: float,
    ) -> Dict[str, Any]:
        """对齐回退：把「剧情时刻晚于同步点」的幕按流置灰（回到此处同款）。

        幕为准：每条流用 `_swept_cutoff` 找被扫幕，有才 `truncate_from`（软作废，
        与「回到此处」L1 同一句）；0 个被扫幕那条流跳过。返回每流报告
        （含 stream_id 与 hide_boundary；2026-12-27 窗口退役后 hide_boundary
        只作本次回退清理边界，不再写入隐藏窗口）。
        """
        streams = await self._align_target_streams(ledger, dst_bid, dst_member_id)
        reports: List[Dict[str, Any]] = []
        voided_total = 0
        min_boundary = 0.0
        for item in streams:
            room_id = str(item.get("room_id") or "")
            if not room_id:
                continue
            row: Dict[str, Any] = {
                "room_id": room_id,
                "kind": item.get("kind"),
                "stream_id": item.get("stream_id") or "",
            }
            try:
                segments = await self._alread(ledger.list_segments, room_id)
            except Exception as exc:  # noqa: BLE001
                row.update({"ok": False, "reason": f"读段失败：{exc!r}"})
                reports.append(row)
                continue
            cutoff, boundary = self._swept_cutoff(segments, target_story_ts, pre_offset)
            row["cutoff_seq"] = cutoff
            row["hide_boundary"] = boundary
            if boundary > 0 and (min_boundary <= 0 or boundary < min_boundary):
                min_boundary = boundary
            if cutoff <= 0:
                row.update({"ok": True, "voided": 0, "reason": "没有被扫的幕"})
                reports.append(row)
                continue
            try:
                count = await ledger.run(ledger.truncate_from, room_id, cutoff)
            except Exception as exc:  # noqa: BLE001
                row.update({"ok": False, "reason": f"置灰失败：{exc!r}"})
                reports.append(row)
                continue
            voided_total += int(count or 0)
            row.update({"ok": True, "voided": int(count or 0)})
            reports.append(row)
        return {
            "ok": True, "voided": voided_total, "streams": reports,
            "hide_boundary": min_boundary,
        }

    # ---- 「灰到哪忘到哪」核心件（2026-12-04 国强拍板）--------------------------
    #
    # 业务规则：**剧情时间倒了多少，就忘多少、灰多少**。幕是唯一量尺——
    # 操作范围内有 N 个幕就灰 N 忘 N，0 个就啥也别干（静默感知时间变了即可）。
    # 旧病根：/mktl 跨 Bot 指挥不带「从哪一幕开始忘」，接收侧只能按天数凑
    # （plan_backward 的老口径兜底 real_now + new_offset）⇒ 三个症状：
    # ①灰了她还提 ②她说忘了但页面亮着 ③两 Bot 答案打架。
    # 现在：发起进程灰所有受影响 Bot 的全部流（它知道要排除的新旁白段），
    # 每个 Bot 的 B 由共享账本按幕判据自算（参考时间 + 幕的时间都在手上）。

    async def _bot_streams(self, ledger: Any, bot_id: str) -> List[Dict[str, Any]]:
        """一个 Bot 的**全部**聊天流：它作为成员的群聊房间 + 它作为对方的私聊线程。

        与 `_align_target_streams`（按 member_id 归集）的区别：按 **bot_id** 归集，
        同一 Bot 有多个成员身份也不会漏流。`stream_id` 供删摘要用：
        群聊 = 虚拟群 session；私聊 = 发言人 session（拿不到发言人账号就留空，
        那条流只灰不删）。
        """
        bid = str(bot_id or "").strip()
        out: List[Dict[str, Any]] = []
        if not bid:
            return out
        try:
            rooms = await self._alread(ledger.list_rooms)
        except Exception:  # noqa: BLE001
            rooms = []
        for room in rooms or []:
            room_id = str(room.get("room_id") or "")
            if not room_id:
                continue
            try:
                members = await self._alread(ledger.list_room_members, room_id)
            except Exception:  # noqa: BLE001
                continue
            if not any(str(m.get("bot_id") or "") == bid for m in members or []):
                continue
            gid = str(room.get("group_id") or "") or virtual_group_id(room_id)
            out.append({
                "room_id": room_id,
                "kind": "group",
                "stream_id": session_id_for_group(gid),
            })
        try:
            threads = await self._alread(ledger.list_private_rooms)
        except Exception:  # noqa: BLE001
            threads = []
        pool = self._member_map() or {}
        my_mids = [
            str(mid) for mid, m in pool.items()
            if str(m.get("bot_id") or "") == bid
        ]
        for th in threads or []:
            tid = str(th.get("thread_id") or "")
            if not tid:
                continue
            peer = str(th.get("peer_bot_id") or "")
            mine = (peer == bid) or any(
                tid.startswith(f"private_{mid}_") for mid in my_mids
            )
            if not mine:
                continue
            stream_id = ""
            my_member = pool.get(str(th.get("my_member_id") or "")) or {}
            account = str(my_member.get("account") or "")
            if account:
                stream_id = session_id_for_private(
                    account, str(my_member.get("platform") or DEFAULT_PLATFORM)
                )
            out.append({"room_id": tid, "kind": "private", "stream_id": stream_id})
        return out

    async def _swept_for_bot(
        self, ledger: Any, bot_id: str, new_story_ts: float,
        pre_offset: float = 0.0, exclude_segment_id: str = "",
        story_span_sec: float = 0.0, force_seq: int = 0, force_room: str = "",
    ) -> Dict[str, Any]:
        """按 Bot 全流扫幕，**灰 + 忘一体**（2026-12-04 灰到哪忘到哪）。

        ★ 判据是**剧情时间**（不是「只扫某条流」）：回退到剧情时刻 T ⇒ 每一条流
          里剧情时间晚于 T 的幕才置灰/删记忆/删宿主记录；T 之前的（哪怕在别的
          聊天里）一条不碰——所以 B 聊天比 T 早的内容不会被误删，比 T 晚的才删
          （2026-12-27 国强口径）。

        幕为准：逐流用 `_swept_cutoff` 找被扫幕（判据 = 页面口径
        「created_at + 冻结偏移 > 新剧情时刻」），有幕才：
        ① `truncate_from` 置灰（软作废，与「回到此处」L1 同一句）；
        ② `_timeline_memory_apply("back")` 做**全流深清**（2026-12-27 起：按各流
           B 清该 Bot 全部流的摘要 / 人物事实 / 画像 / 长期记忆 / fact 账本；
           ``bot_id`` 指定清**哪个 Bot** 的记忆 ⇒ 跨进程也删得到）。
        0 个被扫幕 ⇒ 那条流只字不干。

        ⚠️ 段读取**含已置灰**（`include_voided=True`）：同一个房间会被多个
           受影响 Bot 的扫描反复路过——上一轮已灰的幕若被过滤掉，这一轮的
           截断点/B 会跟着漂（第二个 Bot 的记忆就漏删了）。`truncate_from`
           本身幂等；报告里的 `voided` 只数**新灰**的幕，不重复计数。

        返回 ``{ok, voided, streams, hide_boundary}``：
        - ``streams[i]`` = `{room_id, kind, stream_id, cutoff_seq, hide_boundary,
          voided, forget}`——`forget` 是该流的记忆删除报告；
        - ``hide_boundary`` = 各流最小 B（0 = 全部流都没有被扫幕）。2026-12-27 窗口退役后
          `plan_backward` / `plan_set_story_time` 不再写隐藏窗口（仅兼容接收该参数）；
          返回值供调用方做宿主记录清理/深清的本次回退边界。
        """
        bid = str(bot_id or "").strip()
        if not bid or new_story_ts is None or float(new_story_ts) <= 0:
            return {
                "ok": False, "voided": 0, "streams": [], "hide_boundary": 0.0,
                "reason": "缺 bot_id 或目标剧情时刻",
            }
        streams = await self._bot_streams(ledger, bid)
        reports: List[Dict[str, Any]] = []
        voided_total = 0
        min_boundary = 0.0
        exclude = str(exclude_segment_id or "").strip()
        for item in streams:
            room_id = str(item.get("room_id") or "")
            if not room_id:
                continue
            row: Dict[str, Any] = {
                "room_id": room_id,
                "kind": item.get("kind"),
                "stream_id": item.get("stream_id") or "",
            }
            try:
                segments = await self._alread(ledger.list_segments, room_id, True)
            except Exception as exc:  # noqa: BLE001
                row.update({"ok": False, "reason": f"读段失败：{exc!r}"})
                reports.append(row)
                continue
            # ★ 2026-12-28：force_seq 只在指定房间（force_room，缺省 = 不限）生效
            #   —— seq 按房间独立编号，别的聊天流可能有同号幕，不能误扫。
            _fseq = int(force_seq or 0)
            if _fseq and force_room and str(room_id) != str(force_room):
                _fseq = 0
            cutoff, boundary = self._swept_cutoff(
                segments or [], float(new_story_ts), pre_offset, exclude,
                force_seq=_fseq,
            )
            row["cutoff_seq"] = cutoff
            row["hide_boundary"] = boundary
            if boundary > 0 and (min_boundary <= 0 or boundary < min_boundary):
                min_boundary = boundary
            if cutoff <= 0:
                row.update({
                    "ok": True, "voided": 0, "reason": "没有被扫的幕",
                    "forget": {"skipped": True, "reason": "没有被扫的幕"},
                })
                reports.append(row)
                continue
            fresh = sum(
                1 for s in segments or []
                if int(s.get("seq") or 0) >= cutoff
                and not s.get("voided")
                and (not exclude or str(s.get("segment_id") or "") != exclude)
            )
            try:
                await ledger.run(ledger.truncate_from, room_id, cutoff, exclude)
            except Exception as exc:  # noqa: BLE001
                row.update({"ok": False, "reason": f"置灰失败：{exc!r}"})
                reports.append(row)
                continue
            voided_total += int(fresh)
            row.update({"ok": True, "voided": int(fresh)})
            stream_id = str(item.get("stream_id") or "")
            if not stream_id or boundary <= 0:
                row["forget"] = {
                    "skipped": True, "reason": "缺 stream_id 或边界，只灰不删",
                }
            else:
                # ★ 2026-12-27：记忆删除改为「整只 Bot 全流深清」一次干完
                #   （见循环后的 _timeline_memory_apply("back")），这里只记占位。
                row["forget"] = {
                    "skipped": True, "reason": "由整只 Bot 全流深清统一处理",
                }
                # ★ 2026-12-13 第三层「忘」：宿主聊天记录（mai_messages）。
                #   前两层（账本幕置灰 / 记忆库摘要软删）早就有，唯独这一层一条不删
                #   ⇒ 宿主每轮拼上下文时那几幕还在 ⇒ 用户看到「时间拨回去了，她还记得
                #   第 3、4 幕、还拿来调侃」。右界 = 新旁白幕的时刻（之后的对话不能删）。
                # ★ 2026-12-27（方案②）：先让宿主清掉该会话的**内存上下文**（发 /clear），
                #   再删宿主记录——/clear 的标记消息落在待删区间里，跟着一起删掉，
                #   不会留成「以后恢复上下文从 /clear 之后开始」的截断点。
                #   ⚠️ 方案②=临时绕路（issue #2692），非长期设计；改动前先读
                #   chatroom/host_clear.py 模块头，勿在这条链路上加功能。
                try:
                    _clr = await self._clear_host_sessions_context(bid, [stream_id])
                except Exception as exc:  # noqa: BLE001
                    _clr = {"ok": False, "reason": repr(exc)}
                row["host_clear"] = _clr
                _swept_until = self._swept_until(segments or [], cutoff, exclude)
                _mt = float((_clr or {}).get("max_marker_ts") or 0.0) if isinstance(_clr, dict) else 0.0
                if _mt > 0:
                    _swept_until = max(float(_swept_until), _mt + 0.5)
                row["host_purge"] = await self._purge_host_chat_for_stream(
                    bot_id=bid,
                    stream_id=stream_id,
                    boundary=float(boundary),
                    until=_swept_until,
                )
            reports.append(row)
        # ★ 2026-12-27（国强拍板）：窗口退役——回档清理干净后把窗口行删掉，
        #   不再写失忆窗口（也就不再有「最近 N 小时」的失忆声明让模型去圆）。
        # ★ 2026-12-27：全流深清记忆（全部流：摘要 / 人物事实 / 画像快照 / 长期记忆 / fact 账本）。
        deep_report: Dict[str, Any] = {
            "skipped": True, "reason": "没有被扫的幕，无需删记忆",
        }
        # ★ X-04（2026-12-31）：深清阈值按**每条流自己的边界**分别调用（旧版只取全流
        #   最小边界，混合冻结偏移时会把未置灰流的记忆也删掉）。不同边界各自真正
        #   执行（force=True，避开 X-02 缓存复用）；同一回档里后到的一次仍可复用缓存。
        if min_boundary > 0:
            _swept_boundaries = sorted({
                round(float(row.get("hide_boundary") or 0.0), 3)
                for row in reports
                if int(row.get("cutoff_seq") or 0) > 0
                and row.get("ok")
                and float(row.get("hide_boundary") or 0.0) > 0
            })
            for _b in _swept_boundaries:
                _report = await self._timeline_memory_apply(
                    "back", "", float(_b), bot_id=bid, force=True
                )
                deep_report = _report
                for _row in reports:
                    if (
                        int(_row.get("cutoff_seq") or 0) > 0
                        and _row.get("ok")
                        and abs(float(_row.get("hide_boundary") or 0.0) - float(_b)) < 0.001
                    ):
                        _row["forget"] = _report
        try:
            await ledger.run(ledger.clear_hidden_window, bid)
        except Exception as exc:  # noqa: BLE001
            _log.warning(
                "[MaiKnock][聊天室] 清失忆窗口行失败（Bot=%s）：%r", bid[:12], exc
            )
        if min_boundary > 0:
            # ★ 2026-12-28（方案 B）：记下本次回档边界与时刻，供「迟到回复丢弃后
            #   补清记忆」守卫用（回档后还没新消息才敢按旧边界再清一次）。
            try:
                self._note_rollback_guard(bid, float(min_boundary))
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室][回档守卫] 记录失败（不影响回档）：%r", exc)
        return {
            "ok": True, "voided": voided_total, "streams": reports,
            "hide_boundary": min_boundary, "forget_all": deep_report,
        }

    async def swept_boundary_for_bot(
        self, bot_id: str, new_story_ts: float, pre_offset: float = 0.0,
    ) -> float:
        """只读版「按 Bot 全流扫幕」：只算隐藏左界 B，不灰不删（2026-12-04）。

        接收侧（`/mktl` 跨 Bot 指挥到达本进程）用它按幕判据算 B，取代
        `plan_backward` 里「按天数凑」（``real_now + new_offset``）的老口径
        兜底——参考时间（新剧情时刻）和幕的时间（共享账本）都在手上，
        B 就是「被扫幕的 created_at − 1s」，不需要凑。

        返回 ≥ 0：0 = 范围内没有幕（只拨表针）；> 0 = 隐藏左界 B。
        拿不到账本抛异常，调用方退回老口径。
        """
        bid = str(bot_id or "").strip()
        if not bid or new_story_ts is None or float(new_story_ts) <= 0:
            return 0.0
        ledger = self._ledger()
        if ledger is None:
            raise RuntimeError("共享账本没开，无法按幕判据算 B")
        min_boundary = 0.0
        for item in await self._bot_streams(ledger, bid):
            room_id = str(item.get("room_id") or "")
            if not room_id:
                continue
            segments = await self._alread(ledger.list_segments, room_id, True) or []
            _cutoff, boundary = self._swept_cutoff(
                segments, float(new_story_ts), pre_offset
            )
            if boundary > 0 and (min_boundary <= 0 or boundary < min_boundary):
                min_boundary = boundary
        return min_boundary

    async def _cutoff_info(
        self, ledger: Any, room_id: str, cutoff_seq: int
    ) -> Dict[str, Any]:
        """读截断幕的真实时刻和它创建时冻结的剧情偏移。"""
        try:
            segments = await self._alread(ledger.list_segments, room_id, True)
        except Exception:  # noqa: BLE001
            return {"stamp": 0.0, "story_offset_sec": None}
        target = next(
            (s for s in (segments or []) if int(s.get("seq") or 0) == int(cutoff_seq)), None
        )
        raw = str((target or {}).get("created_at") or "")
        try:
            stamp = float(time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M:%S")))
        except (TypeError, ValueError, OverflowError):
            return {"stamp": 0.0, "story_offset_sec": None}
        try:
            raw_offset = (target or {}).get("story_offset_sec")
            story_offset = float(raw_offset) if raw_offset is not None else None
        except (TypeError, ValueError):
            story_offset = None
        return {"stamp": stamp, "story_offset_sec": story_offset}

    @staticmethod
    def _truncate_landing(
        segments: List[Dict[str, Any]], cutoff_seq: int,
        landing: str = "", pre_offset: float = 0.0,
    ) -> Dict[str, Any]:
        """算「回到此处」的**落点**：剧情时刻 + 本次回退左界（真实轴；旧称隐藏区间左界，
        2026-12-27 窗口退役后该边界只用于删宿主记录/记忆深清，不再写入隐藏窗口）。

        ★ 2026-12-13 用户拍板：「回到此处-抹除剧情」应当回到**前一幕**的剧情时间
          （第 3 幕抹除 ⇒ 回到第 2 幕的剧情时间），而不是第 3 幕自己的。
          「剧情重放」**维持老口径**（回到第 N 幕的剧情时间）—— 两条路不许混。

        ``landing``：
        - ``""`` / ``"cutoff"``：老口径 —— 落在**被点的那一幕**（剧情重放走这条）。
        - ``"prev"``：落在**可见序列**里被点那一幕的**前一幕**（抹除剧情走这条）。
          可见序列 = 没被作废的幕（页面上的「第 K 幕」就是这套编号）；
          作废的幕不参与 ⇒ 前一幕 = 抹掉这一幕之前还站着的最后一场。

        返回：
        - ``stamp``    = 本次回退左界（真实 epoch，旧称隐藏区间左界）。抹除口径 = **被点那一幕的发言
          时刻 − 1s**（这一幕整场都抹掉 ⇒ 整场都得清干净，与 ``_swept_cutoff``
          的 B 同一套算法）；老口径 = 被点那一幕的发言时刻。
        - ``story_ts`` = 剧情时刻（真实 epoch）= 落点那一幕的 ``created_at + 冻结偏移``。
        - ``seq``      = 落点那一幕的段号；``mode`` = ``"prev"`` / ``"cutoff"``。
        """

        def _stamp_of(seg: Any) -> float:
            raw = str((seg or {}).get("created_at") or "")
            try:
                return float(time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M:%S")))
            except (TypeError, ValueError, OverflowError):
                return 0.0

        def _story_of(seg: Any, fallback: float) -> float:
            stamp = _stamp_of(seg)
            if stamp <= 0:
                return 0.0
            try:
                raw = (seg or {}).get("story_offset_sec")
                offset = float(raw) if raw is not None else float(fallback or 0.0)
            except (TypeError, ValueError):
                offset = float(fallback or 0.0)
            return stamp + offset

        segs = list(segments or [])
        target = next(
            (s for s in segs if int(s.get("seq") or 0) == int(cutoff_seq)), None
        )
        target_stamp = _stamp_of(target)
        if str(landing or "").strip().lower() == "prev":
            prev = None
            for seg in segs:
                try:
                    seq = int(seg.get("seq") or 0)
                except (TypeError, ValueError):
                    continue
                if seq <= 0 or seq >= int(cutoff_seq):
                    continue
                if seg.get("voided"):
                    continue
                if prev is None or seq > int(prev.get("seq") or 0):
                    prev = seg
            if prev is not None:
                # 隐藏左界 = 被点那一幕的发言时刻 − 1s（这一幕整场抹掉 ⇒ 整场藏干净）
                hide_stamp = (target_stamp - 1.0) if target_stamp > 0 else _stamp_of(prev)
                return {
                    "stamp": max(0.0, float(hide_stamp)),
                    "story_ts": _story_of(prev, pre_offset),
                    "seq": int(prev.get("seq") or 0),
                    "mode": "prev",
                }
        # 老口径：落在被点的那一幕（剧情重放走这条）
        return {
            "stamp": target_stamp,
            "story_ts": _story_of(target, pre_offset),
            "seq": int(cutoff_seq),
            "mode": "cutoff",
        }

    async def _truncate_landing_info(
        self, ledger: Any, room_key: str, cutoff_seq: int,
        landing: str = "", pre_offset: float = 0.0,
    ) -> Dict[str, Any]:
        """读段 + 算落点（``_truncate_landing`` 的账本版外壳）。"""
        try:
            segments = await self._alread(ledger.list_segments, room_key, True) or []
        except Exception:  # noqa: BLE001
            segments = []
        return self._truncate_landing(segments, cutoff_seq, landing, pre_offset)

    @staticmethod
    def _landing_kwargs(
        landing_info: Dict[str, Any], stamp: float, story_ts: float,
    ) -> Dict[str, Any]:
        """「落到前一幕」时的落点覆盖参数；**老口径返回空 dict**。

        ⚠️ 走 **kwargs 而不是显式关键字参数：老口径下这个 dict 是空的 ⇒
        调用形态与改动前**逐字一致**（既有单测的桩函数只有 4 个位置参数，
        源码字面断言也照旧成立）。
        """
        if str(landing_info.get("mode") or "") == "prev":
            return {"stamp": float(stamp or 0.0), "story_ts": float(story_ts or 0.0)}
        return {}

    async def _cutoff_stamp(self, ledger: Any, room_id: str, cutoff_seq: int) -> float:
        """兼容旧调用方：只取截断幕的真实发言时刻。"""
        info = await self._cutoff_info(ledger, room_id, cutoff_seq)
        return float(info.get("stamp") or 0.0)

    async def shell_truncate_preview(
        self, room_id: str, cutoff_seq: int
    ) -> Dict[str, Any]:
        """「回到此处」预览（只读）：统计 cutoff_seq 起将被作废的幕与消息数。"""
        try:
            cutoff = int(cutoff_seq)
        except (TypeError, ValueError):
            return {"ok": False, "error": "cutoff_seq 必须是整数"}
        if not str(room_id or "").strip():
            return {"ok": False, "error": "缺少房间/线程编号"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，无法预览"}
        try:
            stats = await self._alread(ledger.preview_truncate, room_id, cutoff) or {}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"预览失败：{exc}"}
        return {
            "ok": True,
            "room_id": room_id,
            "cutoff_seq": cutoff,
            "keep": int(stats.get("keep") or 0),
            "void_count": int(stats.get("void_count") or 0),
            "message_count": int(stats.get("message_count") or 0),
            "first_seq": stats.get("first_seq", cutoff),
            "last_seq": stats.get("last_seq", cutoff),
        }

    async def shell_truncate_from(
        self, room_id: str, cutoff_seq: int, story_landing: str = "",
    ) -> Dict[str, Any]:
        """「回到此处」：作废段序号 ≥ ``cutoff_seq`` 的内容 + 秘密回退剧情时间线。

        ⚠️ **不物理删**（FR-12）：只 `voided=1`，查询时过滤。
        ⚠️ 粒度 = 段；截断点之前的段全保留，之后的全作废。
        ⚠️ 2026-12-03 用户拍板：旧方案只改账本 = 自欺欺人（Bot 记忆没动）。
           现在**接通时光机 back**——按截断点那一幕的发言时间把剧情时间拨回去，
           Bot 从此把那之后的事当空白；全程不发种子/不触发主动开口，
           用户只看到「回到此处」的灰显，Bot 不会"说"出自己被回退了。
        ⚠️ 账本不可用时返回失败，不再有前端本地作废的演示路径。

        ★ 2026-12-05 P0-3：从「单发」升级为**群发**，与群聊时光机等效 ——
           作用对象 = **源房间 Bot ∪ 连坐房间 Bot**，**不看宿主 Bot**（铁律 3）。
           旧版只拨本进程那只 Bot、只删她的记忆，连坐房间完全没参与。
        """
        try:
            cutoff = int(cutoff_seq)
        except (TypeError, ValueError):
            return {"ok": False, "error": "cutoff_seq 必须是整数"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，无法作废"}
        # ★ 2026-12-06 前置校验（用户拍板）：该房间**还有在途投递单**就直接拒绝执行。
        #   否则时间线已经回退、那一幕已经灰掉，Bot 还会把灰掉那一幕的台词说出来
        #   （要等 150 秒超时才收口）—— 剧情就乱了。
        #   ⚠️ 前端以后自己封按钮；这里是后端兜底，绕过前端也拦得住。
        try:
            inflight = await ledger.run(ledger.room_inflight_deliveries, room_id)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"查在途投递失败：{exc}"}
        if inflight:
            detail = "、".join(
                f"{str(r.get('target_bot_id') or '')[:8]}/{str(r.get('state') or '')}"
                for r in inflight[:5]
            )
            more = f" 等共 {len(inflight)} 条" if len(inflight) > 5 else f" 共 {len(inflight)} 条"
            return {
                "ok": False,
                "error": (
                    f"还有 {len(inflight)} 条投递没走完，现在不能回到此处"
                    f"（{detail}{more}）。等这一轮说完再试。"
                ),
                "inflight": len(inflight),
            }
        try:
            # ⚠️ 写账本**必须挪到线程里**（同步 SQLite 写会阻塞事件循环）
            count = await ledger.run(ledger.truncate_from, room_id, cutoff)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"作废失败：{exc}"}
        room = self._room_by_id(room_id)
        group_id = str((room or {}).get("group_id") or "") or virtual_group_id(str(room_id))
        stream_id = session_id_for_group(group_id)

        # ★ 2026-12-05 P0-3：受影响 Bot = 源房间 Bot ∪ 连坐房间 Bot，**不看宿主**。
        #   口径与群聊时光机（P0-1）完全一致 —— 宿主 Bot 哪怕根本不在这些房间里，
        #   也不许被扫幕 / 拨表针 / 删记忆（那会污染她的时间线和记忆）。
        bots = await self._room_bot_members_live(room) if room is not None else []
        affected_bids: List[str] = []
        seen_bids = set()
        # 每只 Bot 记「它被找到的那个房间」⇒ 跨 Bot 投递要有合法的房间/群上下文
        bot_room: Dict[str, Dict[str, Any]] = {}
        for _bot in bots:
            _bid = str(_bot.get("bot_id") or "")
            if _bid and _bid not in seen_bids:
                seen_bids.add(_bid)
                affected_bids.append(_bid)
                bot_room[_bid] = room or {}
        related_rooms = self._rooms_connected_to(str(room_id))
        for linked_room in related_rooms:
            for mid in await self._room_bot_member_ids_live(linked_room):
                member = (self._member_map() or {}).get(mid) or {}
                _bid = str(member.get("bot_id") or "")
                if _bid and _bid not in seen_bids:
                    seen_bids.add(_bid)
                    affected_bids.append(_bid)
                    bot_room[_bid] = linked_room
        my_bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        host_affected = bool(my_bot_id) and my_bot_id in seen_bids

        # 改时间**前**的冻结偏移（旧幕无快照时才作兜底）
        pre_offset = self._timeline_persisted_offset(
            affected_bids[0] if affected_bids else my_bot_id
        )
        # ★ 2026-12-13：落点口径 —— "prev"（抹除剧情）落到**前一幕**的剧情时间；
        #   "cutoff"/""（剧情重放）落到**被点那一幕**的剧情时间（老口径，一个字没改）。
        landing_info = await self._truncate_landing_info(
            ledger, room_id, cutoff, story_landing, pre_offset
        )
        stamp = float(landing_info.get("stamp") or 0.0)
        # 锁定后当前有效偏移会随现实空闲时间变化；落点必须用它创建时冻结的偏移。
        new_story = float(landing_info.get("story_ts") or 0.0)
        # 落点覆盖：只有「落到前一幕」才带；老口径 = 空 ⇒ 调用形态与改动前逐字一致
        tl_kwargs = self._landing_kwargs(landing_info, stamp, new_story)
        # ★ 2026-12-28（重放剧情修复）：老口径（mode=cutoff，即「剧情重放」/默认落点）
        #   的落点 = 被点那一幕自己的剧情时间，纯「严格大于」扫不到它自己 ⇒ 强制把
        #   该幕（仅本源房间的段号）算作被扫，让「先抹除再播放」真的把本幕及之后抹掉。
        #   「抹除剧情」（mode=prev）不强制，行为与改前一致。
        replay_seq = (
            int(cutoff)
            if str(landing_info.get("mode") or "cutoff") == "cutoff" else 0
        )

        # ① 灰 + 忘：每只受影响 Bot 的**全部流**（含连坐房间、含它自己的私聊线程）。
        #    判据是剧情时间：只有剧情时间晚于回退点 T 的幕才灰/忘（见 _swept_for_bot）。
        #    「灰到哪忘到哪」；0 个被扫幕就只拨表针。跨进程也删得到（bot_id 路由）。
        swept_reports: List[Dict[str, Any]] = []
        if new_story > 0:
            for _bid in affected_bids:
                rep = await self._swept_for_bot(
                    ledger, _bid, new_story, pre_offset,
                    force_seq=replay_seq, force_room=str(room_id),
                )
                swept_reports.append({"bot_id": _bid, "report": rep})

        # ② 拨表针 + 清剧情设定（本进程那只；其余 Bot 走下面的跨进程投递）
        #    ★ 2026-12-13：落点覆盖（老口径为空 ⇒ 与改动前逐字一致）。
        #    ★ 2026-12-13 统一口径：本进程也只改 tl_self，不写共享时钟 ——
        #    所有受影响 Bot 的时钟在末尾由当前线程一次校准（见 ④ 之后）。
        timeline = await self._silent_timeline_back(
            ledger, room_id, cutoff, stream_id, skip_clock_write=True, **tl_kwargs
        )
        memory: Dict[str, Any] = {"ok": False, "reason": "时间线未回退，跳过真删"}
        if timeline.get("ok") and timeline.get("target_ts"):
            # ★ 2026-12-27：全流深清已在 apply_timeline_silent_back 里做完（摘要 / 人物
            #   事实 / 画像快照 / 长期记忆 / fact 账本）⇒ 直接复用报告，不再重复调一次。
            _mem = timeline.get("memory")
            if isinstance(_mem, dict) and _mem.get("mode") == "deep_all_streams":
                memory = _mem
            else:
                self._tl_active_stream = stream_id
                memory = await self._timeline_memory_apply(
                    "back", "", float(timeline["target_ts"])
                )

        # ③ 跨 Bot：其余受影响 Bot 各自静默回退**自己**的时间线（绝不代写）。
        #    /mktl sback 收到后直接调 apply_timeline_silent_back：不投种子、不开口。
        cross_queued = 0
        cross_targets: List[Dict[str, Any]] = []
        if stamp > 0:
            for bid in affected_bids:
                if bid == my_bot_id:
                    continue   # 本进程那只已在 ② 直调过，别重复拨
                target_room = bot_room.get(bid) or {}
                rid = str(target_room.get("room_id") or room_id)
                gid = str(target_room.get("group_id") or "") or virtual_group_id(rid)
                cross_targets.append({
                    "target_bot_id": bid,
                    "room_id": rid,
                    "group_id": gid,
                    "group_name": str(target_room.get("name") or ""),
                })
        if cross_targets:
            trunc_segment = f"trunc_{int(time.time() * 1000)}"

            def _do_cross() -> int:
                seq = ledger.next_delivery_seq()
                queued = 0
                for item in cross_targets:
                    ledger.enqueue_delivery(
                        delivery_id=f"{trunc_segment}_sback{seq}",
                        target_bot_id=str(item["target_bot_id"]),
                        content=f"/mktl sback {stamp:.3f} {new_story:.3f}",
                        room_id=str(item["room_id"]),
                        segment_id=trunc_segment,
                        # 系统身份：连坐同步，不伪装成旁白/用户发言
                        sender_member_id=str(NARRATOR["member_id"]),
                        sender_platform=str(NARRATOR.get("platform") or DEFAULT_PLATFORM),
                        sender_account="g1_narrator",
                        sender_nickname=str(NARRATOR.get("display_name") or "时光机同步"),
                        group_id=str(item["group_id"]),
                        group_name=str(item["group_name"]),
                        seq=seq,
                        turn_id="",
                        wave=0,
                    )
                    seq += 1
                    queued += 1
                return queued

            try:
                cross_queued = await ledger.run(_do_cross)
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 「回到此处」跨 Bot 静默回退投递失败：%r", exc)

        # ④ 时间档案：源房间 + 连坐房间写**同一个浮点值**（隔几秒各读一次本地
        #    story_now 会把本来同步的 Bot 判成「时间不同」）。
        #    ★ 与 P0-1 同口径：宿主 Bot 不在受影响集合里时，本进程读到的是宿主
        #    自己的旧时间，写进档案就是污染 ⇒ 一律不写。
        archive_story_ts = 0.0
        plugin = self._plugin
        if host_affected and plugin is not None and hasattr(plugin, "_load_timeline"):
            try:
                local_state = plugin._load_timeline(stream_id)
                archive_story_ts = (
                    float(local_state.story_now(time.time()))
                    if local_state is not None else 0.0
                )
            except Exception:  # noqa: BLE001
                archive_story_ts = 0.0
        if archive_story_ts > 0:
            self._write_bot_timeline_archive(
                [str(bot.get("member_id") or "") for bot in bots],
                stream_id, story_ts=archive_story_ts,
            )
            for linked_room in related_rooms:
                linked_id = str(linked_room.get("room_id") or "")
                linked_gid = str(linked_room.get("group_id") or "") or virtual_group_id(linked_id)
                self._write_bot_timeline_archive(
                    await self._room_bot_member_ids_live(linked_room),
                    session_id_for_group(linked_gid),
                    story_ts=archive_story_ts,
                )
        else:
            _log.info(
                "[聊天室] 「回到此处」：宿主 Bot 不在源房间/连坐房间，"
                "跳过时间档案写入（不让宿主时间污染房间内 Bot）",
            )
        # ★ 2026-12-13 统一口径（与私聊回到此处同一函数）：本进程与跨进程
        #   都只改各自 tl_self；共享时钟在这里由当前线程用同一个 now 一次
        #   校准所有受影响 Bot —— 完美同步，与各进程快慢无关。
        clock_report = await self._calibrate_shared_clock(
            ledger, affected_bids, new_story, "群聊回到此处"
        )
        return {
            "ok": True,
            "voided": int(count or 0),
            "mode": "real",
            "clock_calibration": clock_report,
            "timeline": timeline,
            "memory": memory,
            # ★ P0-3 新增：群发报告（老字段一个没动，前端不受影响）
            "affected_bots": affected_bids,
            "host_affected": host_affected,
            "swept": swept_reports,
            "cross_queued": int(cross_queued or 0),
        }

    async def shell_truncate_from_private(
        self, peer_member_id: str, my_member_id: str, cutoff_seq: int,
        story_landing: str = "",
    ) -> Dict[str, Any]:
        """私聊「回到此处」：作废该私聊线程 + 秘密回退**私聊对象那只 Bot** 的剧情时间线。

        2026-12-03 之前私聊只在前端内存作废（刷新即丢、Bot 完全无感）——
        现在与群聊同构：账本软作废 + 按截断点发言时间 back 私聊 session。

        ★ 2026-12-05 P0-2：从「单发本进程」升级为**按私聊对象路由**。
           旧版三处都无条件落在本进程那只 Bot 上：
           ① ``_silent_timeline_back`` 本进程直调拨表针；
           ② ``_timeline_memory_apply("back")`` 删本进程的记忆；
           ③ 完全没有扫幕（群聊版用 ``_swept_for_bot`` 按幕判据「灰到哪忘到哪」）。
           ⇒ 私聊窗口选的是小樱（二号）、宿主是一号时，拨的是**一号**的表针、
           删的是**一号**的记忆，二号完全没被回退 —— 与群聊 P0-3 修之前同病。
           现在作用对象 = **私聊窗口选中的那只 Bot**，与宿主 / 页面所属 Bot 无关。
        """
        try:
            cutoff = int(cutoff_seq)
        except (TypeError, ValueError):
            return {"ok": False, "error": "cutoff_seq 必须是整数"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，无法作废"}
        await self._sync_real_members()
        pool = self._member_map()
        peer = pool.get(str(peer_member_id or ""))
        speaker = pool.get(str(my_member_id or ""))
        if peer is None or peer.get("kind") != "bot":
            return {"ok": False, "error": f"私聊对象不可用：{peer_member_id}"}
        # ★ 2026-12-04 后台上锁：「回到此处」会静默 back 剧情时间
        #   （_silent_timeline_back），与私聊时光机同款风险。对方 Bot 已在
        #   任一房间 ⇒ 不继续执行并报错，防旧 Tab / 直接调 action 绕过前端
        #   隐藏，把群聊那条共用时间线从私聊拨歪。
        guard = self._reject_private_timeline_change(
            str(peer.get("member_id") or peer_member_id), "回到此处"
        )
        if guard is not None:
            return guard
        if speaker is None or not can_speak_as(speaker):
            return {"ok": False, "error": f"我的角色不可用：{my_member_id}"}
        speaker_account = str(speaker.get("account") or "")
        if not speaker_account:
            return {"ok": False, "error": "我的角色没有账号（平台身份缺失）"}
        thread_id = f"private_{peer_member_id}_{my_member_id}"
        try:
            count = await ledger.run(ledger.truncate_from, thread_id, cutoff)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"作废失败：{exc}"}
        stream_id = session_id_for_private(
            speaker_account, str(speaker.get("platform") or DEFAULT_PLATFORM)
        )

        # ★ 2026-12-05 P0-2：作用对象 = 私聊对象那只 Bot，**不看宿主**。
        #   与群聊时光机（P0-1）/ 群聊回到此处（P0-3）同一口径。
        target_bid = str(peer.get("bot_id") or "")
        my_bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        cross_bot = bool(target_bid and my_bot_id and target_bid != my_bot_id)
        # ★ 2026-12-27：私聊双 Bot（我方傀儡）与目标 Bot 走**同一套**扫幕/清理口径。
        #   傀儡的剧情时间随后会被一起拨到同一时刻（下面 sback），所以它剧情时间
        #   晚于回退点的幕/记忆/宿主记录同样要抹掉（窗口已退役，只清账本窗口行）。
        pair_ids = await self._private_pair_bot_ids(
            str(peer_member_id or ""), str(my_member_id or "")
        )
        other_bid = pair_ids[1] if pair_ids else ""  # [peer_bid, my_bid]

        # 截断点那一幕的发言时刻（真实 epoch）——扫幕判据与跨 Bot 投递都用它。
        # ⚠️ 故意不复用 _silent_timeline_back 里的读法：本进程直调失败不该连累
        #   对方进程的跨 Bot 回退（与 P0-3 同款考量）。
        cutoff_info = await self._cutoff_info(ledger, thread_id, cutoff)
        stamp = float(cutoff_info.get("stamp") or 0.0)

        # 旧幕缺少快照时，使用目标 Bot 自己落盘的旧偏移兜底；新锁时钟的动态
        # 有效偏移不能倒套到历史发言时间。跨 Bot 必须读对方的 tl_self.json。
        pre_offset = 0.0
        if cross_bot:
            peer_state = None
            plugin = self._plugin
            if plugin is not None and hasattr(plugin, "_load_peer_timeline"):
                try:
                    peer_state = plugin._load_peer_timeline(target_bid)
                except Exception:  # noqa: BLE001
                    peer_state = None
            pre_offset = (
                float(getattr(peer_state, "offset_sec", 0.0) or 0.0)
                if peer_state is not None else self._timeline_persisted_offset(target_bid)
            )
        else:
            pre_offset = self._timeline_persisted_offset(target_bid)

        # 截断幕使用创建时冻结的偏移；新锁时钟不能把当前偏移倒套到旧发言时间上。
        cutoff_offset = cutoff_info.get("story_offset_sec")
        if cutoff_offset is None:
            cutoff_offset = pre_offset
        new_story = (stamp + float(cutoff_offset or 0.0)) if stamp > 0 else 0.0
        # ★ 2026-12-13：落点口径 —— "prev"（抹除剧情）落到**前一幕**的剧情时间；
        #   "cutoff"/""（剧情重放）维持上面算的老口径，一个字没改。
        landing_info = await self._truncate_landing_info(
            ledger, thread_id, cutoff, story_landing, pre_offset
        )
        if str(landing_info.get("mode") or "") == "prev":
            stamp = float(landing_info.get("stamp") or 0.0)
            new_story = float(landing_info.get("story_ts") or 0.0)
        # 落点覆盖：只有「落到前一幕」才带；老口径 = 空 ⇒ 调用形态与改动前逐字一致
        tl_kwargs = self._landing_kwargs(landing_info, stamp, new_story)
        # ★ 2026-12-28（重放剧情修复）：老口径（剧情重放）强制把被点那一幕算作被扫
        #   （只在本私聊线程内生效）；「抹除剧情」（mode=prev）不强制。
        replay_seq = (
            int(cutoff)
            if str(landing_info.get("mode") or "cutoff") == "cutoff" else 0
        )

        # ① 灰 + 忘：**目标 Bot** 的全部流（含它其他私聊线程）。
        #    判据是剧情时间：只有剧情时间晚于回退点 T 的幕才灰/忘（见 _swept_for_bot）。
        #    「灰到哪忘到哪」；0 个被扫幕就只拨表针。跨进程也删得到（bot_id 路由）。
        swept: Dict[str, Any] = {"ok": False, "reason": "没有可用的截断点时间，跳过扫幕"}
        puppet_swept: Dict[str, Any] = {}
        if new_story > 0 and target_bid:
            swept = await self._swept_for_bot(
                ledger, target_bid, new_story, pre_offset,
                force_seq=replay_seq, force_room=thread_id,
            )
            if other_bid and other_bid != target_bid:
                try:
                    puppet_swept = await self._swept_for_bot(
                        ledger, other_bid, new_story,
                        self._timeline_persisted_offset(other_bid),
                        force_seq=replay_seq, force_room=thread_id,
                    )
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室] 私聊「回到此处」傀儡扫幕失败：%r", exc)
                    puppet_swept = {"ok": False, "reason": str(exc)}

        # ② 拨表针 + 清剧情设定：**只有目标就是宿主**才本进程直调；
        #    否则投 /mktl sback，由对方进程自己回退（绝不代写）。
        timeline: Dict[str, Any] = {"ok": False, "reason": "跨 Bot：已投递给对方进程"}
        memory: Dict[str, Any] = {"ok": False, "reason": "记忆删除已由扫幕按 bot_id 路由完成"}
        cross_queued = 0
        if not cross_bot:
            # ★ 2026-12-13 统一口径：本进程只改 tl_self，共享时钟在末尾
            #   由当前线程一次校准（与群聊回到此处同一函数）。
            timeline = await self._silent_timeline_back(
                ledger, thread_id, cutoff, stream_id, skip_clock_write=True, **tl_kwargs
            )
            if timeline.get("ok") and timeline.get("target_ts"):
                # ★ 2026-12-27：全流深清已在 apply_timeline_silent_back 里做完（摘要 / 人物
                #   事实 / 画像快照 / 长期记忆 / fact 账本）⇒ 直接复用报告，不再重复调一次。
                _mem = timeline.get("memory")
                if isinstance(_mem, dict) and _mem.get("mode") == "deep_all_streams":
                    memory = _mem
                else:
                    self._tl_active_stream = stream_id
                    memory = await self._timeline_memory_apply(
                        "back", "", float(timeline["target_ts"])
                    )
        elif stamp > 0:
            # ③ 跨 Bot：投静默回退指令（复用 P0-3 建好的 /mktl sback 接收侧）。
            #    对方进程收到后直接调 apply_timeline_silent_back：不投种子、不开口、
            #    无回执。投递带私聊上下文 ⇒ 对方 handle_mk 拿到的就是这条私聊流。
            def _do_cross() -> int:
                seq = ledger.next_delivery_seq()
                ledger.enqueue_delivery(
                    delivery_id=f"truncp_{int(time.time() * 1000)}_sback{seq}",
                    target_bot_id=target_bid,
                    content=f"/mktl sback {stamp:.3f} {new_story:.3f}",
                    room_id=thread_id,
                    segment_id="",
                    sender_member_id=str(my_member_id or ""),
                    sender_platform=str(speaker.get("platform") or DEFAULT_PLATFORM),
                    sender_account=speaker_account,
                    sender_nickname=str(speaker.get("display_name") or ""),
                    group_id="",
                    group_name="",
                    seq=seq,
                    turn_id="",
                    wave=0,
                )
                return 1

            try:
                cross_queued = await ledger.run(_do_cross)
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 私聊「回到此处」跨 Bot 静默回退投递失败：%r", exc)

        # ④ 时间档案：只写**目标 Bot** 的，且只有目标就是宿主才写
        #   （P0-1 口径：本进程读到的是宿主自己的时间，写给别的 Bot 就是污染）。
        archive_story_ts = 0.0
        plugin = self._plugin
        if not cross_bot and plugin is not None and hasattr(plugin, "_load_timeline"):
            try:
                local_state = plugin._load_timeline(stream_id)
                archive_story_ts = (
                    float(local_state.story_now(time.time()))
                    if local_state is not None else 0.0
                )
            except Exception:  # noqa: BLE001
                archive_story_ts = 0.0
        if archive_story_ts > 0:
            self._write_bot_timeline_archive(
                [str(peer.get("member_id") or "")], stream_id,
                story_ts=archive_story_ts,
            )
        else:
            _log.info(
                "[聊天室] 私聊「回到此处」：目标 Bot 不是宿主，"
                "跳过本进程时间档案写入（不让宿主时间污染对方 Bot）",
            )
        # ★ 2026-12-12 统一架构：我方傀儡的静默回退走统一集合执行器（公共函数）。
        #   目标 Bot 的回退保留在上面（_silent_timeline_back 带 boundary 计算，
        #   不能丢）；这里只把我方傀儡这只加进集合，同一 sback 参数执行。
        dual_report: Optional[Dict[str, Any]] = None
        if stamp > 0 and new_story > 0:
            if other_bid:
                dual_report = await self._apply_timeline_to_bot_set(
                    [other_bid], "sback", {other_bid: f"{stamp:.3f} {new_story:.3f}"},
                    thread_id, speaker, speaker_account, "", "抹除剧情·傀儡",
                )
            # ★ 2026-12-13 完美同步：与群聊走同一函数 —— 当前线程用同一个
            #   now 一次校准所有参与 Bot（目标 + 我方傀儡；没有傀儡就只目标），
            #   严格相等，不受对方线程快慢影响。
            await self._calibrate_shared_clock(
                ledger, [target_bid, other_bid], new_story, "私聊回到此处"
            )
        return {
            "ok": True,
            "voided": int(count or 0),
            "mode": "real",
            "thread_id": thread_id,
            "dual_puppet_sback": dual_report,
            "timeline": timeline,
            "memory": memory,
            # ★ P0-2 新增：路由报告（老字段一个没动，前端不受影响）
            "target_bot_id": target_bid,
            "cross_bot": cross_bot,
            "swept": swept,
            "puppet_swept": puppet_swept,
            "cross_queued": int(cross_queued or 0),
        }

    async def shell_replay_guard_private(
        self, peer_member_id: str, my_member_id: str, cutoff_seq: int,
    ) -> Dict[str, Any]:
        """私聊「重放剧情」前置校验：**这一幕里有没有旁白 / 我的角色发言**。

        ⚠️ 2026-12-05 用户拍板：前后端都要这道校验，后端**必须**再校验一遍并抛异常
        —— 直接调接口也绕不过（口径同「进群上锁」的后端校验）。

        判定口径（只看**你点的那一幕**，不是那一幕起全部）：
        - 这一幕里有「旁白」或「我的角色」发言 ⇒ ``only_bot_spoke=False``，可重放；
        - 两者都没有（只有 Bot 发言）⇒ 说明是**「麦麦找你」定时程序**触发的
          ⇒ ``only_bot_spoke=True`` ⇒ 前端据此走「先抹除记忆、再复用麦麦找你」。

        ⚠️ 群聊不在这里判：群聊遇到这种幕**一律拒绝 + 抛异常**（群聊没有可复用的
        触发源），由 ``shell_replay_guard`` 负责。
        """
        try:
            cutoff = int(cutoff_seq)
        except (TypeError, ValueError):
            raise ValueError("cutoff_seq 必须是整数")
        ledger = self._ledger()
        if ledger is None:
            raise RuntimeError("共享账本没开，无法校验这一幕")
        await self._sync_real_members()
        pool = self._member_map()
        peer = pool.get(str(peer_member_id or ""))
        if peer is None or peer.get("kind") != "bot":
            raise ValueError(f"私聊对象不可用：{peer_member_id}")
        thread_id = f"private_{peer_member_id}_{my_member_id}"
        try:
            segments = await self._alread(ledger.list_segments, thread_id, True)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"读幕失败：{exc}") from exc
        seg = next(
            (s for s in (segments or []) if int(s.get("seq") or 0) == cutoff), None
        )
        if seg is None:
            raise ValueError(f"找不到这一幕（seq={cutoff}）")
        try:
            messages = await self._alread(
                ledger.list_messages, thread_id, str(seg.get("segment_id") or ""), True
            )
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"读这一幕的消息失败：{exc}") from exc
        has_replayable = False
        for m in messages or []:
            kind = str(m.get("kind") or m.get("speaker_kind") or "")
            if kind == "narrator":
                text = str(m.get("content") or "").strip()
                if text and not _IMAGE_ONLY_RE.match(text):
                    has_replayable = True
                    break
                continue
            mid = str(m.get("speaker_member_id") or "")
            member = pool.get(mid) or {}
            # ★ 2026-12-12 傀儡 Bot：她以自己的身份说的话**也是「你」说的**
            #   （发言权归用户）⇒ 一样算「这一幕有你的发言」。
            if can_speak_as(member):
                has_replayable = True
                break
        return {
            "ok": True,
            "only_bot_spoke": not has_replayable,
            "seq": cutoff,
            "mode": "real",
        }

    async def shell_replay_guard(self, room_id: str, cutoff_seq: int) -> Dict[str, Any]:
        """群聊「重放剧情」前置校验：这一幕没有旁白/我的角色发言 ⇒ **拒绝 + 抛异常**。

        ⚠️ 2026-12-05 用户拍板：「麦麦找你」只在私聊触发，群聊没有可复用的触发源
        ⇒ 群聊遇到「只有 Bot 发言」的幕，**一律拒绝并抛异常**（不做复用那套）。
        """
        try:
            cutoff = int(cutoff_seq)
        except (TypeError, ValueError):
            raise ValueError("cutoff_seq 必须是整数")
        ledger = self._ledger()
        if ledger is None:
            raise RuntimeError("共享账本没开，无法校验这一幕")
        room = self._room_by_id(room_id)
        if room is None:
            raise ValueError(f"房间不存在：{room_id}")
        try:
            segments = await self._alread(ledger.list_segments, room_id, True)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"读幕失败：{exc}") from exc
        seg = next(
            (s for s in (segments or []) if int(s.get("seq") or 0) == cutoff), None
        )
        if seg is None:
            raise ValueError(f"找不到这一幕（seq={cutoff}）")
        try:
            messages = await self._alread(
                ledger.list_messages, room_id, str(seg.get("segment_id") or ""), True
            )
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"读这一幕的消息失败：{exc}") from exc
        pool = self._member_map() or {}
        for m in messages or []:
            kind = str(m.get("kind") or m.get("speaker_kind") or "")
            if kind == "narrator":
                text = str(m.get("content") or "").strip()
                if text and not _IMAGE_ONLY_RE.match(text):
                    return {"ok": True, "only_bot_spoke": False, "seq": cutoff}
                continue
            member = pool.get(str(m.get("speaker_member_id") or "")) or {}
            # ★ 2026-12-12 傀儡 Bot：她以自己的身份说的话**也是「你」说的**。
            if can_speak_as(member):
                return {"ok": True, "only_bot_spoke": False, "seq": cutoff}
        # ★ 群聊：一律拒绝 + 抛异常（前端 showError，后端这里抛）
        raise ValueError(
            "这一幕里没有旁白，也没有你的角色发言（只有 Bot 发言）—— "
            "群聊不能重放。「麦麦找你」只在私聊触发，群聊没有可复用的触发源。"
        )

    def host_persona_entries(self) -> List[Dict[str, Any]]:
        """当前展示名 → 宿主画像账号的全量清单（角色 / 房间旁白 / Bot）。

        三项都按「固定账号 + 当前展示名」给，账号绝不变、只让名字跟着走：
        - 我方角色：账本里的 ``user.*``；
        - 房间旁白：每个房间一个 ``g1_narrator_room_<room_id>``，名字随房间名；
        - Bot 成员（含 peer）：名字以**该 Bot 自己的当前配置**为准 ——
          宿主侧改了 nickname，这里下次轮询就能感应到，不会刻舟求剑。
        """
        entries: Dict[Tuple[str, str], Dict[str, Any]] = {}
        # Bot 名以它自己**当前**的 bot_config.toml 为准（宿主侧改名也能感应）。
        # 这里必须走同步读：本方法在签名计算 / 启动体检里被同步调用。
        workspace = self._workspace()
        bot_dirs: Dict[str, Any] = {}
        if workspace is not None:
            try:
                bot_dirs = {
                    str(item.get("bot_id") or ""): item.get("directory")
                    for item in read_bots(workspace)
                    if str(item.get("bot_id") or "")
                }
            except Exception:  # noqa: BLE001
                bot_dirs = {}

        def add(account: Any, name: Any, platform: Any = DEFAULT_PLATFORM) -> None:
            acct = str(account or "").strip()
            label = str(name or "").strip()
            plat = str(platform or DEFAULT_PLATFORM)
            if acct and label:
                entries[(plat, acct)] = {
                    "platform": plat, "account": acct, "display_name": label,
                }

        for member_id in list(getattr(self, "_my_role_order", []) or []):
            member = self._member_map().get(str(member_id))
            if not member or member.get("kind") != "user_role":
                continue
            if str(member.get("account") or "").startswith("user."):
                add(member["account"], member.get("display_name"), member.get("platform"))

        for room in list(self._rooms or []):
            room_id = str(room.get("room_id") or "")
            if room_id:
                add(
                    narrator.narrator_account_for_room(room_id),
                    narrator.narrator_display_for_room(room.get("name") or ""),
                    DEFAULT_PLATFORM,
                )

        for member in list(self._member_pool()):
            if str(member.get("kind") or "") != "bot":
                continue
            account = str(member.get("account") or "").strip()
            if not (account.startswith("bot.") or account.startswith("peer.")):
                continue
            name = str(member.get("display_name") or "")
            bot_id = str(member.get("bot_id") or "")
            directory = bot_dirs.get(bot_id)
            if directory:
                try:
                    cfg = read_bot_config(workspace, directory) or {}
                    if cfg.get("nickname"):
                        name = str(cfg["nickname"])
                except Exception:  # noqa: BLE001
                    pass
            add(account, name, member.get("platform"))

        return [entries[key] for key in sorted(entries)]

    async def reconcile_host_personas(self) -> Dict[str, Any]:
        """把上面的全量清单对齐到宿主画像（改名后 Bot 不再按旧名认人）。"""
        workspace = self._workspace()
        bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        if workspace is None or not bot_id:
            return {"ok": False, "error": "缺工作区或 bot_id"}
        entries = self.host_persona_entries()
        if not entries:
            return {"ok": True, "action": "none"}
        import asyncio
        from .host_persona import PersonaManager
        manager = PersonaManager(workspace, bot_id)
        return await asyncio.to_thread(manager.sync_entries, entries)

    async def reconcile_role_personas(self) -> Dict[str, Any]:
        """兼容旧调用：只对账本里的自建角色做画像改名对账。"""
        return await self.reconcile_host_personas()

    async def shell_update_member(
        self,
        member_id: str,
        display_name: str = "",
        avatar: str = "",
        room_id: str = "",
    ) -> Dict[str, Any]:
        """改群员的名字和头像。

        **只允许改我方角色（user_role）** —— Bot 群员的显示名和头像来自它自己的配置
        （见 ``_load_bot_profile`` 的接口约定），在这里改会和配置打架。

        ``room_id`` 可以不给：给了就额外要求这个角色在那个房间里；
        不给（「我的角色」面板走这条）就只改角色本身。
        """
        member = self._member_map().get(member_id)
        if member is None:
            return {"ok": False, "error": f"群员不存在：{member_id}"}
        if room_id:
            room = self._room_by_id(room_id)
            if room is None:
                return {"ok": False, "error": f"房间不存在：{room_id}"}
            if member_id not in room.setdefault("member_ids", []):
                return {"ok": False, "error": "该群员不在这个房间里"}
        if member.get("kind") != "user_role" and not member.get("custom"):
            return {"ok": False, "error": "Bot 群员的名字和头像来自它自己的配置，不能在这里改"}

        old_name = str(member.get("display_name") or "")
        clean_name = (display_name or "").strip()[:24]
        if display_name and not clean_name:
            return {"ok": False, "error": "群员名字不能为空"}
        if clean_name:
            if room_id:
                # 同一个房间里不能重名
                clash = [
                    other
                    for other in room.get("member_ids", [])
                    if other != member_id
                    and (self._member_map().get(other) or {}).get("display_name") == clean_name
                ]
            else:
                # 「我的角色」是全局的，重名会让人分不清是谁
                clash = [
                    other
                    for other in self._member_map()
                    if other != member_id
                    and self._member_map()[other].get("display_name") == clean_name
                ]
            if clash:
                return {"ok": False, "error": f"已经有叫「{clean_name}」的了"}
            member["display_name"] = clean_name
        if avatar:
            # 头像**完整保存**，不做长度截断：
            # 头像可能是上传来的图片 data URI（几百 KB），
            # 截成 8 个字符就只剩 "data:ima"，页面只能退回首字圆牌。
            # 存储是插件内存态，没有长度上限；webui.json 那边也放开了 max_length。
            member["avatar"] = avatar
        result = {
            "ok": True,
            "rooms": self._rooms,
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
            "my_roles": self._my_role_list(),
            "changed_id": member_id,
        }
        if clean_name and clean_name != old_name:
            # ★ 2026-12-17：宿主按账号建档后不改名，不同步就会「叫错人」。
            #   失败只当警告带回页面，不推翻这次已经成功的改名。
            try:
                report = await self.reconcile_host_personas()
                if report.get("renamed"):
                    result["warnings"] = ["宿主画像名已同步：" + "；".join(report["renamed"])]
                if not report.get("ok"):
                    result.setdefault("warnings", []).append(
                        "宿主画像名同步失败：" + str(report.get("errors") or report.get("error"))
                    )
            except Exception as exc:  # noqa: BLE001
                result.setdefault("warnings", []).append(f"宿主画像名同步失败：{exc}")
        return result

    async def shell_create_member(
        self,
        room_id: str = "",
        display_name: str = "",
        kind: str = "user_role",
        avatar: str = "",
        persona_label: str = "",
    ) -> Dict[str, Any]:
        """自建一个群员。

        ``room_id`` 可以不给：
        * 给了 → 同时加进那个房间（群员面板的「新建并加入」走这条）；
        * 不给 → 只建出来，**我方角色**会进「我的角色」名单（私聊面板的「新增」走这条）。
        """
        room = self._room_by_id(room_id) if room_id else None
        if room_id and room is None:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        clean = (display_name or "").strip()[:24]
        if not clean:
            return {"ok": False, "error": "群员名字不能为空"}
        if kind not in {"user_role", "bot"}:
            return {"ok": False, "error": "群员类型只能是 user_role 或 bot"}
        if any(member["display_name"] == clean for member in self._member_pool()):
            return {"ok": False, "error": f"已经有叫「{clean}」的群员了"}

        self._custom_counter += 1
        # ⚠️ 唯一 id（2026-11-30）：不再用 custom_001 这种会复用的递增号，
        #    否则删掉重建同名角色会接上旧聊天流/旧记忆。sort_order 仍用计数器。
        member_id = self._new_custom_member_id("custom")
        member = {
            "member_id": member_id,
            "kind": kind,
            "display_name": clean,
            "persona_label": (persona_label or "").strip()[:24] or ("自建角色" if kind == "user_role" else "自建 Bot"),
            "sort_order": 100 + self._custom_counter,
            "status": None if kind == "user_role" else STATUS_STOPPED,
            "status_label": "我饰演" if kind == "user_role" else STATUS_LABELS[STATUS_STOPPED],
            "bot_id": None if kind == "user_role" else f"maichat-mock-custom-{self._custom_counter:03d}",
            "bot_name": None if kind == "user_role" else f"自建 Bot {self._custom_counter}",
            "avatar": (avatar or "").strip() or ("🧑" if kind == "user_role" else "🤖"),
            "editable": kind == "user_role",
            "custom": True,
            # ⚠️ 平台身份（2026-11-27 修复）：预置角色在数据表里写死了
            #    platform/account，自建角色原来没这两项 ⇒ 发言时报「平台身份缺失」。
            #    用 account_of(member_id) 推导（= user.custom_001），与预置口径一致；
            #    member_id 一旦生成就不变 ⇒ 账号稳定，麦麦认成同一个人（不裂名片）。
            "platform": DEFAULT_PLATFORM if kind == "user_role" else "",
            "account": account_of(member_id) if kind == "user_role" else "",
        }
        self._members[member_id] = member
        if kind == "user_role":
            self._my_role_order.append(member_id)
        if room is not None:
            room.setdefault("member_ids", []).append(member_id)
        return {
            "ok": True,
            "rooms": self._rooms,
            "member_pool": [await self._resolve_member(item) for item in self._member_pool()],
            "my_roles": self._my_role_list(),
            "created": member,
        }

    async def _resolve_lines(
        self,
        room: Dict[str, Any],
        lines: Optional[List[Dict[str, Any]]],
        script: str,
    ) -> Any:
        """把提交上来的台词行解析成「确定的发言人 + 台词」。

        优先用结构化的 ``lines``（页面选好了角色）；没有就用 ``script`` 纯文本
        （``角色：台词``），按**房间成员的名字**唯一匹配。
        匹配不上就明确报错，不猜。

        返回 ``[{member_id, display_name, kind, text, image_pairs}]``
        （``image_pairs`` = ``[(upload_id, data_uri)]``，剧本行带图时非空，
        2026-11-29 用户发图；无图行为 ``[]``）；
        出错时返回一个错误字符串（调用方据此返回 ok=False）。
        """
        raw: List[Dict[str, Any]] = []
        if lines:
            for item in lines:
                if not isinstance(item, dict):
                    continue
                raw.append(
                    {
                        "member_id": str(item.get("speaker_member_id") or "").strip(),
                        "speaker": str(item.get("speaker") or "").strip(),
                        "text": str(item.get("text") or "").strip(),
                        "image_pairs": list(item.get("image_pairs") or []),
                    }
                )
        elif script:
            for item in self._parse_script(script):
                if item.get("invalid"):
                    return f"台词格式不对，每行都要写成「角色：台词」：{item['line']}"
                raw.append(
                    {"member_id": "", "speaker": item["speaker"], "text": item["line"], "image_pairs": []}
                )

        room_members = await self._room_members(room)
        by_id = {member["member_id"]: member for member in room_members}
        by_name: Dict[str, List[Dict[str, Any]]] = {}
        for member in room_members:
            by_name.setdefault(member["display_name"], []).append(member)

        resolved: List[Dict[str, Any]] = []
        for index, item in enumerate(raw, start=1):
            text = item["text"]
            # 空文本只在**带图**时放行（纯图行：只发图不打字，2026-11-29）
            if not text and not item.get("image_pairs"):
                continue
            member = by_id.get(item["member_id"]) if item["member_id"] else None
            if member is None and item["speaker"]:
                matches = by_name.get(item["speaker"], [])
                if len(matches) == 1:
                    member = matches[0]
                elif len(matches) > 1:
                    return f"第 {index} 行的角色「{item['speaker']}」在这个房间里有好几个，请用下拉框选一个"
            if member is None:
                who = item["speaker"] or item["member_id"] or "（空）"
                return f"第 {index} 行的角色「{who}」不在这个房间里，请先在左边「群员」里加人或改这一行的角色"
            resolved.append(
                {
                    "member_id": member["member_id"],
                    "display_name": member["display_name"],
                    "kind": member["kind"],
                    "text": text,
                    "image_pairs": item.get("image_pairs") or [],
                }
            )
        return resolved

    # ---- 错误反馈（429 等硬错误，不许默默出错）------------------------

    #: bootstrap 的体积上限（宿主 API 硬上限是 512 KiB，留点余量）
    BOOTSTRAP_BUDGET = 380 * 1024

    @staticmethod
    def _log_payload_size(payload: Dict[str, Any]) -> None:
        """**量一量 bootstrap 有多大**（别靠猜）。

        ⚠️ 宿主 API 有 512 KiB 硬上限，超了直接「JSON 超过 512 KiB」，
        页面整个起不来 ⇒ 必须知道到底是谁大。
        """
        import json as _json
        import logging

        log = logging.getLogger("plugin.maiknock.webui_companion")
        try:
            total = len(_json.dumps(payload, ensure_ascii=False))
        except (TypeError, ValueError):
            return
        parts = []
        for key, value in payload.items():
            try:
                parts.append(f"{key}={len(_json.dumps(value, ensure_ascii=False))}")
            except (TypeError, ValueError):
                parts.append(f"{key}=?")
        log.info(
            "[聊天室] bootstrap 体积 %d 字节（上限 524288）：%s",
            total, " ".join(parts),
        )

    def _fit_budget(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """**bootstrap 体积兜底**——超过上限就逐级裁剪。

        ⚠️ 宿主的 API 有 512 KiB 硬上限，超了直接报错
        （实测：「ApiError: JSON 超过 512 KiB」）⇒ 页面整个起不来。
        裁剪顺序（从"最不影响使用"到"最影响"）：
        1. 时间线只留前 3 段、正文截到 500 字；
        2. 群员头像（data URI）截到 8 KB；
        3. 还超 ⇒ 房间只留第一个。

        ⚠️ 这是**兜底**，正常路径已经做了懒加载（时间线/私聊按需拉），
        正常情况下不该走到这里。
        """
        import json as _json

        def size(obj: Any) -> int:
            try:
                return len(_json.dumps(obj, ensure_ascii=False))
            except (TypeError, ValueError):
                return 0

        if size(payload) <= self.BOOTSTRAP_BUDGET:
            return payload
        # ① 时间线瘦身
        for room_id, segments in list((payload.get("timeline") or {}).items()):
            trimmed = []
            for seg in (segments or [])[:3]:
                seg = dict(seg)
                seg["messages"] = [
                    dict(m, content=str(m.get("content") or "")[:500])
                    for m in (seg.get("messages") or [])
                ]
                trimmed.append(seg)
            payload["timeline"][room_id] = trimmed
        if size(payload) <= self.BOOTSTRAP_BUDGET:
            return payload
        # ② 头像截断（data URI 可能是几十 KB）
        for member in payload.get("member_pool") or []:
            avatar = str(member.get("avatar") or "")
            if len(avatar) > 8192:
                member["avatar"] = avatar[:8192]
        if size(payload) <= self.BOOTSTRAP_BUDGET:
            return payload
        # ③ 房间只留第一个
        rooms = payload.get("rooms") or []
        if len(rooms) > 1:
            payload["rooms"] = rooms[:1]
        return payload

    async def shell_private_threads(self) -> Dict[str, Any]:
        """私聊窗口的线程列表（**懒加载**）。

        ⚠️ bootstrap 一次带全部线程会撑爆宿主的 API 上限（512 KiB，实测踩过）。
        real 模式：从账本读「有历史的私聊线程」，按**最后活动时刻**倒序（D11.3）；
        没有历史的对端由前端用「全部受管 Bot」列表兜底展示。
        """
        ledger = self._ledger()
        if ledger is None:
            # 没账本就返回空列表（前端会用「全部受管 Bot」兜底展示）。
            return {"private_threads": []}
        # ⚠️ 先同步真名单 —— 否则 self._members 还停在种子默认（不认识真 bot_id）
        await self._sync_real_members()
        rows = await self._alread(ledger.list_private_rooms) or []
        pool = self._member_map()
        threads: List[Dict[str, Any]] = []
        # 按最后活动时刻倒序（最近聊过的排最上面）
        for row in sorted(rows, key=lambda r: str(r.get("last_at") or ""), reverse=True):
            peer_bot = str(row.get("peer_bot_id") or "")
            peer_mid = ""
            if peer_bot:
                peer_mid = await self._alread(ledger.find_member_by_bot_id, peer_bot) or f"bot_{peer_bot}"
            peer = pool.get(peer_mid) if peer_mid else None
            my = pool.get(str(row.get("my_member_id") or ""))
            thread_id = str(row.get("thread_id") or "")
            # 2026-12-24（经典三层分离）：列表只返回元数据，**不再带 segments**
            #（全量 segments 曾让响应涨到 542 KiB ⇒ 超宿主 512 KiB 上限报 502）。
            # 消息历史由前端切到该线程时走 shell_timeline(room_id=thread_id) 分页拉。
            threads.append(
                {
                    "thread_id": thread_id,
                    "peer_member_id": peer_mid,
                    "peer_name": (peer or {}).get("display_name") or "",
                    "peer_kind": "bot",
                    "peer_status": (peer or {}).get("status") or STATUS_READY,
                    "peer_status_label": (peer or {}).get("status_label")
                    or STATUS_LABELS.get(STATUS_READY, ""),
                    "my_member_id": str(row.get("my_member_id") or ""),
                    "my_name": (my or {}).get("display_name") or "",
                    "last_at": str(row.get("last_at") or ""),
                    "seg_count": int(row.get("seg_count") or 0),
                    "last_message": row.get("last_message") or {},
                }
            )
        return {"private_threads": threads}

    async def shell_push_media(
        self,
        upload_id: str,
        index: int = 0,
        total: int = 1,
        chunk: str = "",
    ) -> Dict[str, Any]:
        """用户发图的**分片上传**（2026-11-29）。

        病根同大媒体下传：宿主 WebUI 桥单条 JSON 上限 512 KiB ⇒ 整图塞进
        submit 的参数里会炸。前端把 data URI 按 60K 字符切片逐条推过来
        （⚠️ 上传方向更紧：args JSON 总量 ≤ 65536 字节，片长封顶见
        ``MAX_UPLOAD_CHUNK_CHARS``），这里拼装进 ``self._uploads``；
        submit 时按 upload_id 取走（消费）。
        **不回传整串**（响应也过 512 KiB 桥）——只报拼装进度。
        """
        uid = str(upload_id or "").strip()
        if not uid or len(uid) > 64:
            return {"ok": False, "error": "upload_id 不合法"}
        if not isinstance(total, int) or isinstance(total, bool) or not (1 <= total <= MAX_UPLOAD_CHUNKS):
            return {"ok": False, "error": f"total 必须是 1..{MAX_UPLOAD_CHUNKS} 的整数"}
        if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index < total):
            return {"ok": False, "error": "index 越界"}
        piece = str(chunk or "")
        if not piece:
            return {"ok": False, "error": "chunk 不能为空"}
        if len(piece) > MAX_UPLOAD_CHUNK_CHARS:
            return {"ok": False, "error": f"单片超长（上限 {MAX_UPLOAD_CHUNK_CHARS} 字符）"}

        self._uploads = getattr(self, "_uploads", {}) or {}
        # 顺手清过期暂存（30 分钟没人认领就丢）+ 数量帽
        now = time.time()
        for key in [k for k, v in self._uploads.items() if now - float(v.get("at") or 0) > 1800]:
            self._uploads.pop(key, None)
        entry = self._uploads.get(uid)
        if entry is None and len(self._uploads) >= MAX_UPLOADS_LIVE:
            return {"ok": False, "error": "暂存的上传太多，请稍后再试"}
        if entry is None:
            entry = {"chunks": {}, "total": total, "at": now}
            self._uploads[uid] = entry
        if int(entry.get("total") or 0) != total:
            return {"ok": False, "error": "total 与首片不一致"}
        entry["chunks"][index] = piece
        entry["at"] = now
        done = len(entry["chunks"]) >= total
        if done:
            assembled = "".join(entry["chunks"].get(i, "") for i in range(total))
            if not assembled.startswith("data:image/") or "," not in assembled:
                self._uploads.pop(uid, None)
                return {"ok": False, "error": "拼出来的不是 data:image 上传"}
            if len(assembled) > MAX_UPLOAD_CHARS:
                self._uploads.pop(uid, None)
                return {"ok": False, "error": "图片太大（上限约 9MB）"}
            entry["data"] = assembled
        return {"ok": True, "done": done, "received": len(entry["chunks"]), "total": total}

    def _take_uploads(self, upload_ids: Optional[List[str]]) -> List[Tuple[str, str]]:
        """按顺序**消费**上传暂存 -> ``[(upload_id, data_uri), ...]``。

        认领不到的 id 抛 ValueError（调用方转成业务错误）。
        消费 = 从暂存弹出（一张图只发一次，不许重复引用）。
        """
        ids = [str(u or "").strip() for u in (upload_ids or []) if str(u or "").strip()]
        if len(ids) > MAX_ATTACH_IMAGES:
            raise ValueError(f"一条消息最多带 {MAX_ATTACH_IMAGES} 张图")
        store = getattr(self, "_uploads", {}) or {}
        out: List[Tuple[str, str]] = []
        for uid in ids:
            entry = store.get(uid)
            if not entry or not entry.get("data"):
                raise ValueError(f"图片上传没完成或已过期：{uid}")
            out.append((uid, str(entry["data"])))
        for uid, _ in out:
            store.pop(uid, None)
        # 2026-12-25（用户拍板）：用户真点「发送消息」把图发出时，若命中「替我想」草稿暂存，
        # 此时才正式写入 trial_history 生图历史库；未发送的草稿永不进生图记录。
        try:
            if out:
                local_img = self._imagegen()
                if local_img.trial_has_draft():
                    for _uid, _uri in out:
                        raw_b64 = str(_uri or "").split(",", 1)[-1]
                        raw_bytes = base64.b64decode(raw_b64, validate=False)
                        if raw_bytes:
                            sha = hashlib.sha256(raw_bytes).hexdigest()
                            local_img.trial_commit_draft_by_sha(sha)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室] 发送图片时转正替我想草稿失败（不影响发图）：%r", exc)
        return out

    async def shell_media_chunk(self, media_id: str, index: int = 0) -> Dict[str, Any]:
        """大媒体分片取用（2026-11-29）。

        纯读，不写任何数据。
        """
        parsed = parse_media_id(str(media_id or ""))
        if not parsed:
            return {"ok": False, "error": f"不认识的媒体 id: {media_id!r}"}
        kind, arg = parsed
        uri: Optional[str] = None
        if kind == "tts-preview":
            preview = (getattr(self, "_tts_preview_media", {}) or {}).get(arg)
            if preview and time.time() - float(preview.get("at") or 0) < 600:
                uri = str(preview.get("uri") or "")
        elif kind == "mock-img":
            n = int(arg)
            if n <= len(IMAGE_POOL):
                uri = IMAGE_POOL[n - 1]
        elif kind == "mock-voice":
            n = int(arg)
            if n <= len(VOICE_POOL):
                uri = VOICE_POOL[n - 1]
        elif kind == "mock-emoji":
            n = int(arg)
            if n <= len(EMOJI_POOL):
                uri = EMOJI_POOL[n - 1]
        elif kind == "msg":
            ledger = self._ledger()
            if ledger is None:
                return {"ok": False, "error": "账本未开"}
            uri = await self._alread(ledger.get_message_media_uri, arg) or ""
        elif kind == "thumb":
            ledger = self._ledger()
            if ledger is None:
                return {"ok": False, "error": "账本未开"}
            uri = await self._alread(ledger.get_message_thumb, arg) or ""
        elif kind == "ref":
            # 2026-12-30：造型参考图（公账媒体指纹，分片取 data URI 用）
            ledger = self._ledger()
            if ledger is None:
                return {"ok": False, "error": "账本未开"}
            uri = await self._alread(ledger.get_ref_image_uri, arg) or ""
        elif kind == "voice":
            ledger = self._ledger()
            if ledger is None:
                return {"ok": False, "error": "账本未开"}
            uri = await self._alread(ledger.get_voice, arg)
        elif kind == "art-history":
            return await self.shell_puppet_image_chunk(arg, index)
        if not uri:
            return {"ok": False, "error": "没有这份媒体"}
        if not isinstance(index, int) or isinstance(index, bool):
            return {"ok": False, "error": "index 必须是整数"}
        chunk = media_chunk(uri, index)
        if chunk is None:
            return {"ok": False, "error": f"分片越界: {index}"}
        return {"ok": True, "data": chunk, "chunks": media_chunk_count(uri)}


    @staticmethod
    def _system_downloads_dir() -> Path:
        """系统「下载」目录。

        Win10/11 优先读注册表 ``User Shell Folders`` 的 Downloads GUID
        （用户可能把「下载」重定向到 D 盘，不能写死 C:\\Users\\x\\Downloads）。
        读不到就回退 ``~/Downloads``。
        """
        if os.name == "nt":
            try:
                import winreg  # 仅 Windows 有；Linux 单测走回退分支
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
                ) as key:
                    raw, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
                expanded = os.path.expandvars(str(raw or ""))
                if expanded:
                    candidate = Path(expanded).expanduser()
                    if candidate.is_dir():
                        return candidate.resolve()
            except Exception:
                pass
        return (Path.home() / "Downloads").resolve()

    async def shell_downloads_dir(self) -> Dict[str, Any]:
        """给前端「保存路径」输入框的默认值（系统真实下载目录）。"""
        try:
            path = self._system_downloads_dir()
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            return {"ok": False, "error": f"读取下载目录失败：{exc}"}

    def _media_ext_from_uri(self, uri: str, default: str = "bin") -> str:
        """data URI → 扩展名（白名单，取不到用 default）。"""
        head = str(uri or "")[:80]
        mime = head[5:head.find(";")] if head.startswith("data:") and ";" in head else ""
        return {
            "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
            "image/webp": "webp", "image/avif": "avif", "image/bmp": "bmp",
            "audio/wav": "wav", "audio/x-wav": "wav", "audio/mpeg": "mp3",
            "audio/mp4": "m4a", "audio/ogg": "ogg", "audio/webm": "webm",
        }.get(mime, default)

    @staticmethod
    def _decode_data_uri(uri: str) -> Optional[bytes]:
        """data URI → bytes；不是合法 base64 data URI 返回 None。"""
        raw = str(uri or "")
        if not raw.startswith("data:") or "," not in raw:
            return None
        head, _sep, payload = raw.partition(",")
        if ";base64" not in head:
            return None
        try:
            return base64.b64decode(payload)
        except Exception:
            return None

    async def shell_save_image(
        self,
        upload_id: str = "",
        index: int = 0,
        total: int = 1,
        chunk: str = "",
        target_dir: str = "",
        choose: bool = False,
    ) -> Dict[str, Any]:
        """图片查看器「保存图片」/语音下载的分片落盘。

        宿主 iframe 没有 allow-downloads ⇒ 前端 <a download> 被拦；且 args JSON
        上限 65536 字节 ⇒ 整张 data URI 一次传不过来。前端按 60000 字符切片，
        这里攒进独立的 self._image_saves（不碰发图用的 _uploads——那个会被
        submit 消费掉），最后一片到齐时 base64 解码。

        ``choose=False``：旧行为，直接写到下载目录（图片查看器保存走这条）。
        ``choose=True``：2026-12-23 语音下载——弹系统「另存为」窗口让用户自己
        选路径，返回 pending + dialog_id，由 shell_save_media_status 轮询结果
        （与「快速绘图」的 img_trial_save_image 同一套交互，宿主 action 有 11 秒
        硬超时，不能同步等用户选完）。
        """
        uid = str(upload_id or "").strip()
        if not uid or len(uid) > 64:
            return {"ok": False, "error": "upload_id 不合法"}
        if not isinstance(total, int) or isinstance(total, bool) or not (1 <= total <= MAX_UPLOAD_CHUNKS):
            return {"ok": False, "error": f"total 必须是 1..{MAX_UPLOAD_CHUNKS} 的整数"}
        if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index < total):
            return {"ok": False, "error": "index 越界"}
        piece = str(chunk or "")
        if not piece or len(piece) > MAX_UPLOAD_CHUNK_CHARS:
            return {"ok": False, "error": f"单片必须是 1..{MAX_UPLOAD_CHUNK_CHARS} 字符"}
        self._image_saves = getattr(self, "_image_saves", {}) or {}
        now = time.time()
        for key in [k for k, v in self._image_saves.items() if now - float(v.get("at") or 0) > 1800]:
            self._image_saves.pop(key, None)
        entry = self._image_saves.get(uid)
        if entry is None and len(self._image_saves) >= MAX_UPLOADS_LIVE:
            return {"ok": False, "error": "暂存的保存任务太多，请稍后再试"}
        if entry is None:
            entry = {"chunks": {}, "total": total, "at": now, "target_dir": str(target_dir or "")}
            self._image_saves[uid] = entry
        if int(entry.get("total") or 0) != total:
            return {"ok": False, "error": "total 与首片不一致"}
        entry["chunks"][index] = piece
        entry["at"] = now
        if len(entry["chunks"]) < total:
            return {"ok": True, "done": False, "received": len(entry["chunks"]), "total": total}
        assembled = "".join(entry["chunks"].get(i, "") for i in range(total))
        self._image_saves.pop(uid, None)
        # 2026-12-22：语音下载复用本接口（图片走同一条保存链路），放行 data:audio/
        if not (assembled.startswith("data:image/") or assembled.startswith("data:audio/")):
            return {"ok": False, "error": "拼出来的不是 data:image/data:audio"}
        head, sep, payload = assembled.partition(",")
        if not sep or ";base64" not in head:
            return {"ok": False, "error": "媒体数据不是 base64 编码"}
        mime = head[5:head.find(";")] if ";" in head else "image/png"
        ext_map = {
            "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
            "image/webp": "webp", "image/avif": "avif", "image/bmp": "bmp",
            "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav",
            "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a",
            "audio/ogg": "ogg", "audio/webm": "webm",
        }
        ext = ext_map.get(mime)
        if not ext:
            return {"ok": False, "error": "不支持的媒体格式：" + mime}
        try:
            blob = base64.b64decode(payload)
        except Exception as exc:
            return {"ok": False, "error": f"图片解码失败：{exc}"}
        kind = "voice" if mime.startswith("audio/") else "image"
        if kind == "voice":
            # 与原版 <a download="maimai-voice.ext"> 保持同一个默认文件名
            filename = "maimai-voice." + ext
        else:
            filename = "maiknock-" + kind + "-" + time.strftime("%Y%m%d-%H%M%S") + "-" + \
                hashlib.md5(blob).hexdigest()[:6] + "." + ext
        if choose:
            # 2026-12-23：语音下载——弹系统「另存为」窗口，让用户自己选保存位置。
            # 与快速绘图 img_trial_save_image 同一套交互，不替用户决定路径；
            # 不依赖下载目录是否存在。
            return self._start_media_save_dialog(blob, filename, ext, kind)
        base = self._system_downloads_dir()
        raw = str(entry.get("target_dir") or "").strip()
        dest_dir = base
        if raw:
            try:
                dest_dir = Path(os.path.expandvars(raw)).expanduser().resolve()
            except Exception:
                return {"ok": False, "error": "保存路径无效"}
            try:
                if os.path.commonpath([str(base), str(dest_dir)]) != str(base):
                    return {"ok": False, "error": "只能保存到系统下载目录内"}
            except ValueError:
                return {"ok": False, "error": "只能保存到系统下载目录内"}
        if not dest_dir.is_dir():
            return {"ok": False, "error": "保存路径不是有效目录"}
        target = dest_dir / filename
        try:
            target.write_bytes(blob)
        except Exception as exc:
            return {"ok": False, "error": f"写文件失败：{exc}"}
        return {
            "ok": True, "done": True, "path": str(target),
            "filename": filename, "bytes": len(blob),
        }

    # ── 语音「另存为」窗口（2026-12-23，复用快速绘图那套）──────────────
    def _start_media_save_dialog(
        self, blob: bytes, filename: str, extension: str, kind: str
    ) -> Dict[str, Any]:
        """后台线程弹原生另存为窗口；同一时刻只允许一个保存窗口。"""
        with self._save_dialog_lock:
            for existing in self._save_dialogs.values():
                if existing.get("state") == "pending":
                    return {"ok": False, "error": "已有一个保存窗口打开，请先完成或关闭它。"}
            dialog_id = "dlg-" + uuid.uuid4().hex[:16]
            dialog: Dict[str, Any] = {
                "id": dialog_id, "kind": kind, "state": "pending",
                "path": "", "error": "", "started_at": time.time(),
            }
            self._save_dialogs[dialog_id] = dialog
            if len(self._save_dialogs) > 5:
                finished = sorted(
                    (key for key, item in self._save_dialogs.items() if item.get("state") != "pending"),
                    key=lambda key: self._save_dialogs[key]["started_at"],
                )
                for key in finished[: len(self._save_dialogs) - 5]:
                    self._save_dialogs.pop(key, None)
        threading.Thread(
            target=self._run_media_save_dialog, args=(dialog, blob, filename, extension),
            daemon=True, name="maiknock:media-save-dialog:" + dialog_id,
        ).start()
        return {"ok": True, "pending": True, "dialog_id": dialog_id}

    def _run_media_save_dialog(
        self, dialog: Dict[str, Any], blob: bytes, filename: str, extension: str
    ) -> None:
        try:
            chosen = self._ask_media_save_path(filename, extension, dialog.get("kind"))
        except subprocess.TimeoutExpired:
            dialog["state"] = "failed"
            dialog["error"] = "保存窗口等待超时，已取消。"
            return
        except Exception:  # noqa: BLE001
            _log.exception("打开语音保存窗口失败")
            dialog["state"] = "failed"
            dialog["error"] = "无法打开保存窗口，请查看插件日志。"
            return
        if not chosen:
            dialog["state"] = "cancelled"
            return
        try:
            target = Path(chosen)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
        except OSError:
            _log.exception("保存语音到所选路径失败：%s", chosen)
            dialog["state"] = "failed"
            dialog["error"] = "保存失败，请检查目标路径是否可写。"
            return
        dialog["path"] = str(target)
        dialog["state"] = "done"

    def _ask_media_save_path(self, filename: str, extension: str, kind: str = "voice") -> str:
        """弹系统「另存为」窗口（进程内 Win32 原生对话框），返回所选路径；取消返回空串。"""
        if os.name != "nt":
            raise RuntimeError("保存窗口仅支持 Windows")
        import ctypes
        from ctypes import wintypes

        ext = str(extension or "wav").lstrip(".").lower()
        if kind == "voice":
            labels = {"wav": "WAV 音频", "mp3": "MP3 音频", "m4a": "M4A 音频", "ogg": "OGG 音频", "webm": "WebM 音频"}
            title = "保存语音"
        else:
            labels = {"png": "PNG 图片", "jpg": "JPEG 图片", "webp": "WebP 图片", "gif": "GIF 图片"}
            title = "保存图片"
        label = labels.get(ext, ext.upper())
        others = "|".join(
            f"{labels[key]} (*.{key})|*.{key}" for key in labels if key != ext
        )
        filter_text = f"{label} (*.{ext})|*.{ext}|{others}|所有文件 (*.*)|*.*"
        filter_buffer = ctypes.create_unicode_buffer(
            "".join(part + "\0" for part in filter_text.split("|")) + "\0"
        )
        file_buffer = ctypes.create_unicode_buffer(
            str(filename or ("audio." + ext)), 4096
        )
        initial_dir = str(self._system_downloads_dir() or "")
        if initial_dir and not initial_dir.endswith(("\\", "/")):
            initial_dir += "\\"

        class _OpenFileNameW(ctypes.Structure):
            _fields_ = [
                ("lStructSize", wintypes.DWORD),
                ("hwndOwner", wintypes.HWND),
                ("hInstance", wintypes.HINSTANCE),
                ("lpstrFilter", ctypes.c_void_p),
                ("lpstrCustomFilter", ctypes.c_void_p),
                ("nMaxCustFilter", wintypes.DWORD),
                ("nFilterIndex", wintypes.DWORD),
                ("lpstrFile", ctypes.c_void_p),
                ("nMaxFile", wintypes.DWORD),
                ("lpstrFileTitle", ctypes.c_void_p),
                ("nMaxFileTitle", wintypes.DWORD),
                ("lpstrInitialDir", wintypes.LPCWSTR),
                ("lpstrTitle", wintypes.LPCWSTR),
                ("Flags", wintypes.DWORD),
                ("nFileOffset", wintypes.WORD),
                ("nFileExtension", wintypes.WORD),
                ("lpstrDefExt", wintypes.LPCWSTR),
                ("lCustData", wintypes.LPARAM),
                ("lpfnHook", ctypes.c_void_p),
                ("lpTemplateName", wintypes.LPCWSTR),
                ("pvReserved", ctypes.c_void_p),
                ("dwReserved", wintypes.DWORD),
                ("FlagsEx", wintypes.DWORD),
            ]

        ofn = _OpenFileNameW()
        ofn.lStructSize = ctypes.sizeof(_OpenFileNameW)
        ofn.lpstrFilter = ctypes.cast(filter_buffer, ctypes.c_void_p)
        ofn.lpstrFile = ctypes.cast(file_buffer, ctypes.c_void_p)
        ofn.nMaxFile = len(file_buffer)
        ofn.lpstrInitialDir = initial_dir or None
        ofn.lpstrTitle = title
        ofn.lpstrDefExt = ext
        # OFN_EXPLORER | OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_HIDEREADONLY
        ofn.Flags = 0x00080000 | 0x00000002 | 0x00000800 | 0x00000008 | 0x00000004

        ole32 = ctypes.windll.ole32
        hr = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        try:
            ok = ctypes.windll.comdlg32.GetSaveFileNameW(ctypes.byref(ofn))
        finally:
            if hr in (0, 1):  # S_OK / S_FALSE
                ole32.CoUninitialize()
        if not ok:
            return ""
        return str(file_buffer.value or "").strip()

    def shell_save_media_status(self, dialog_id: str = "") -> Dict[str, Any]:
        """轮询语音另存为窗口的结果（pending/done/cancelled/failed）。"""
        with getattr(self, "_save_dialog_lock", threading.RLock()):
            dialogs = getattr(self, "_save_dialogs", {})
            if dialog_id:
                dialog = dialogs.get(dialog_id)
            else:
                dialog = max(dialogs.values(), key=lambda item: item["started_at"], default=None)
        if dialog is None:
            return {"ok": False, "error": "保存窗口已失效。"}
        return {"ok": True, "dialog": dict(dialog)}

    async def shell_search_messages(
        self, room_id: str, keyword: str = "", limit: int = 50
    ) -> Dict[str, Any]:
        """在当前会话（房间/私聊线程）内搜索历史消息（2026-12-24，P1-5）。"""
        kw = str(keyword or "").strip()
        if not kw:
            return {"ok": False, "error": "请输入搜索关键词"}
        if len(kw) > 100:
            kw = kw[:100]
        room = str(room_id or "").strip()
        if not room:
            return {"ok": False, "error": "缺少会话标识"}
        ledger = self._ledger()
        if ledger is None:
            return {"ok": True, "room_id": room, "keyword": kw, "results": [], "more": False}
        try:
            data = await self._alread(ledger.search_messages, room, kw, limit) or {}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"搜索失败：{exc}"}
        return {
            "ok": True,
            "room_id": room,
            "keyword": kw,
            "results": data.get("results") or [],
            "more": bool(data.get("more")),
        }

    async def shell_timeline(
        self, room_id: str, limit: int = 20, before_seq: int = 0, since_seq: int = 0
    ) -> Dict[str, Any]:
        """一个房间/私聊线程的时间线（2026-12-24 改游标分页 + 增量轮询）。

        ⚠️ **按房间/线程懒加载 + 分页**：默认只返回最近 ``limit`` 幕（上限 30），
        更早的幕由前端用 ``before_seq=已加载最小 seq`` 向上滚动逐页拉取；
        避免全量塞进一条 JSON 顶爆宿主 512 KiB 上限。
        ``since_seq``（轮询增量）：只返回 ``seq >= since_seq`` 的最近 30 幕
        （含边界幕，捕获 Bot 追加进已存在幕里的回复），前端按 seq 合并。
        私聊历史复用本查询：``room_id = thread_id``（``private_<peer>_<me>``）。
        """
        # 时间线一律读真实账本，不再拿出厂假数据补空。
        ledger = self._ledger()
        try:
            since = int(since_seq or 0)
        except (TypeError, ValueError):
            since = 0
        # ★ 2027-01-02 群聊体检 G-03：把最近幕的 turn 状态带给前端，
        #   后端提前整幕 timeout 时轮询能当场收尾，不再按「波数×上限」空等。
        turn_states: Dict[str, str] = {}
        if ledger is not None:
            try:
                _raw_states = await self._alread(ledger.room_turn_states, room_id)
                if isinstance(_raw_states, dict):
                    turn_states = {str(k): str(v) for k, v in _raw_states.items()}
            except Exception:  # noqa: BLE001
                turn_states = {}
        if ledger is not None and since > 0:
            delta = await self._alread(
                ledger.list_timeline_delta, room_id, since, limit=30
            ) or {}
            return {
                "room_id": room_id,
                "segments": delta.get("segments") or [],
                "delta": True,
                "delta_has_more": bool(delta.get("delta_has_more")),
                "total": int(delta.get("total") or 0),
                "latest_seq": int(delta.get("latest_seq") or 0),
                "epoch": int(delta.get("epoch") or 0),
                "turn_states": turn_states,
            }
        if ledger is not None:
            page = await self._alread(
                ledger.list_timeline_page, room_id, limit=limit, before_seq=before_seq
            ) or {}
        else:
            page = {}
        segments = page.get("segments") or []
        return {
            "room_id": room_id,
            "segments": segments,
            "has_more": bool(page.get("has_more")),
            "next_before_seq": page.get("next_before_seq"),
            "total": int(page.get("total") or 0),
            "epoch": int(page.get("epoch") or 0),
            "turn_states": turn_states,
        }

    async def _timeline_for_page(self, first_only: bool = False) -> Dict[str, Any]:
        """页面要的时间线：统一从共享账本读，只返回真实存在的段（首屏只取最近一页）。"""
        ledger = self._ledger()
        if ledger is None:
            return {}
        timeline: Dict[str, Any] = {}
        rooms = await self._alread(ledger.list_rooms) or []
        for index, room in enumerate(rooms):
            room_id = str(room.get("room_id") or "")
            if not room_id:
                continue
            if first_only and index > 0:
                continue          # ⚠️ 只带第一个房间（见 bootstrap 处的说明）
            page = await self._alread(ledger.list_timeline_page, room_id) or {}
            segments = page.get("segments") or []
            if segments:
                timeline[room_id] = segments
        return timeline

    async def _chatroom_errors(self, limit: int = 200) -> List[Dict[str, Any]]:
        """取最近 30 分钟仍在复现的聚合故障摘要。"""
        ledger = self._ledger()
        if ledger is None:
            return []
        rows = await self._alread(ledger.list_errors, limit=limit) or []
        # 2026-12-20：点过「忽略」的故障指纹永久不再提示。
        # 故障复发只推 last_seen、指纹不变 ⇒ 按指纹过滤，杜绝红点反复冒。
        try:
            # 2026-12-26：同步账本读要抢 ledger._lock，写事务 1s 期间会把事件循环整段卡住；
            #   同函数其它读都走 _alread，这里补齐（返回集合不变）。
            dismissed = await self._alread(ledger.list_dismissed_errors)
        except Exception:  # noqa: BLE001
            dismissed = set()
        out: List[Dict[str, Any]] = []
        for row in rows:
            if str(row.get("report_id") or "") in dismissed:
                continue
            # ★ 2026-12-24：聊天会话里的回复失败（planner/reply 超时、429 等）
            #   已由 ErrorWatcher 转为聊天流气泡，不再挂顶部通知栏；
            #   顶部栏只保留后台调用故障（embedding / 表情检索等无会话归属）。
            if str(row.get("session_id") or "").strip():
                continue
            out.append(
                {
                    "report_id": str(row.get("report_id") or ""),
                    "kind": str(row.get("kind") or ""),
                    "bot_name": str(row.get("bot_name") or ""),
                    "created_at": str(row.get("created_at") or ""),
                    "last_seen": str(row.get("last_seen") or row.get("created_at") or ""),
                    "occurrence_count": int(row.get("occurrence_count") or 1),
                    "error_type": str(row.get("error_type") or ""),
                    "text": describe_report(row, str(row.get("bot_name") or "")),
                }
            )
        return out

    async def shell_bot_status(self) -> Dict[str, Any]:
        """页面轮询用的**轻量 Bot 快照**（状态 + 名字 + 小头像 data URI）。

        2026-11-30：原来只带状态 ⇒ 用户在宿主改名/换头像后页面不会自动更新；
        现在把解析后的 ``display_name`` / ``avatar`` 一起带上（缩图后各 ~4KB）。

        判据直接复用 roster.is_selectable：
        ``ready`` / ``style_unfixed`` ⇒ available，其余（``stopped`` /
        ``gateway_off`` / ``unknown``）⇒ 不可用。页面据此给私聊对象行、
        群员行加禁用样式，并把所属聊天/剧本窗口灰掉。

        - **real 模式**：从 _managed_bot_list（含四态）取，按 peer_member_id 对应；
        - managed_bots 没带状态 ⇒ 从成员池里按 member_id 兜底取
          （Bot 成员自带 status）。取不到就当可用，不误伤。
        """
        managed = await self._managed_bot_list()
        pool = self._member_map()
        items = []
        for bot in managed:
            peer_id = str(bot.get("peer_member_id") or "")
            status = str(bot.get("status") or "")
            if not status:
                member = pool.get(peer_id) or {}
                status = str(member.get("status") or "")
            # ⚠️ 2026-11-30：8s 轮询要带上**名字/头像**——否则用户在宿主改名/换头像后
            #    页面要等手动刷新才变。值走 _load_bot_profile（配置+磁盘头像，带缓存），
            #    只有几 KB，不会撑爆宿主桥。
            profile = await self._load_bot_profile(str(bot.get("bot_id") or "")) or {}
            items.append(
                {
                    "bot_id": str(bot.get("bot_id") or ""),
                    "peer_member_id": peer_id,
                    "status": status,
                    "status_label": str(bot.get("status_label") or STATUS_LABELS.get(status, "")),
                    "available": is_selectable(status) if status else True,
                    "display_name": str(profile.get("display_name") or (pool.get(peer_id) or {}).get("display_name") or ""),
                    "avatar": str(profile.get("avatar") or ""),
                }
            )
        return {
            "ok": True,
            "bots": items,
            # 旧版模式指纹已移除（聊天室恒 real）。
            # 立即重拉 bootstrap 刷新全部状态，而不是等 8s 轮询逐字段纠偏。
        }

    async def shell_bg_tick(
        self, limit: int = 200, peer_member_id: str = "",
        my_member_id: str = "", clock_room_id: str = "",
    ) -> Dict[str, Any]:
        """后台 8 秒轮询聚合（2026-12-24 P0-2）：一次返回错误摘要/Bot 状态/未读/
        私聊时间一致性/房间时间锁。

        把原来分开的 errors、bot_status、unread_get、private_timeline_consistent、
        timeline_clock_status 多次桥调用合成一次（按需传入 peer/my/clock_room_id），
        减少桥往返与排队；任何子项失败只降级该项自身，不影响其它面板刷新。
        """
        try:
            errors = await self._chatroom_errors(limit=limit)
        except Exception:  # noqa: BLE001
            errors = []
        try:
            notice = await self.shell_media_notice()
        except Exception:  # noqa: BLE001
            notice = {"notice": None}
        try:
            drift = await self.shell_config_drift()
        except Exception as exc:  # noqa: BLE001
            drift = {"ok": False, "fields": {}, "errors": [str(exc)]}
        try:
            status = await self.shell_bot_status()
            bots = status.get("bots") if isinstance(status, dict) else []
        except Exception:  # noqa: BLE001
            bots = []
        try:
            unread_res = await self.shell_unread_get()
            unread = (
                unread_res.get("unread")
                if isinstance(unread_res, dict)
                else {"room": {}, "peer": {}}
            )
        except Exception:  # noqa: BLE001
            unread = {"room": {}, "peer": {}}
        if not isinstance(unread, dict):
            unread = {"room": {}, "peer": {}}
        peer_mid = str(peer_member_id or "").strip()
        my_mid = str(my_member_id or "").strip()
        consistent: Optional[Dict[str, Any]] = None
        if peer_mid and my_mid:
            try:
                consistent = await self.shell_private_timeline_consistent(peer_mid, my_mid)
            except Exception:  # noqa: BLE001
                consistent = {"ok": False}
        clock_room = str(clock_room_id or "").strip()
        clock_status: Optional[Dict[str, Any]] = None
        if clock_room:
            try:
                clock_status = await self.shell_timeline_clock_status(room_id=clock_room)
            except Exception as exc:  # noqa: BLE001
                clock_status = {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "errors": errors or [],
            "media_notice": (notice or {}).get("notice"),
            "config_drift": drift,
            "bots": bots or [],
            "unread": {
                "room": unread.get("room") if isinstance(unread.get("room"), dict) else {},
                "peer": unread.get("peer") if isinstance(unread.get("peer"), dict) else {},
            },
            "private_consistent": consistent,
            "clock_status": clock_status,
        }

    # ---- real 模式：排阵 + 建轮 + 投递（台词与旁白共用）-------------------

    async def _plan_and_enqueue_real(
        self,
        *,
        ledger: Any,
        room: Dict[str, Any],
        segment_id: str,
        stamp: str,
        lines: List[Dict[str, Any]],
        bots: List[Dict[str, Any]],
        member_wave_source: List[str],
        named_in_room: List[str],
        segment_kind: str,
        message_kind: str,
        use_mention: bool,
        mention_name_of: Any = None,
        deliver_texts: Optional[List[str]] = None,
        seed_text: str = "",
        story_offset_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """把「一行一条发言」排成一轮并投递 —— **台词与旁白共用这一套**。

        为什么要共用（2026-11-27 时光机哑巴修复）：旁白原本不走建轮/开阀，
        导致 worker 判定 `turn_id` 为空 ⇒ 不开阀 ⇒ 宿主频率 0 时旁白被静默吞掉。
        用户拍板「旁白 = 我的角色发的一条消息」⇒ 接话走默认语义
        （在场 Bot 全接话 + 阵型随机、不带 @）⇒ 两种发送必须同一套排阵代码，
        否则以后改默认语义只改了一边又会漂移。

        :param lines: 已解析的发言行，每项含 ``member_id`` / ``display_name`` /
              ``text`` / ``platform`` / ``account``（**身份随任务走**）
        :param member_wave_source: 递话候选的 member_id 全集（旁白=在场 Bot，台词同）
        :param named_in_room: 显式点名的 member_id（旁白恒空 ⇒ 默认语义）
        :param use_mention: 是否给勾选者正文加 ``@显示名``（旁白恒 False）
        :param mention_name_of: 可选，按 member_id 取显示名的函数
        :param deliver_texts: 段里展示原文、投递给 Bot 的正文（时光机=mk 命令）
        :param seed_text: 可选，每条命令**之前**先排一条同身份的普通消息，
             给 Planner 当 reply_target（2026-11-27：命令被标 is_command，
             Planner 找不到真实消息 ⇒「没有可回复的真实消息」⇒ Bot 哑巴）。
             种子走同一条 gateway（带 group_id）⇒ 进群聊流，不像 ctx.send.text 进私聊流。
        :returns: 排阵/建轮结果（seed / turn_id / expected_bots / waves ...）
        """
        # ① 排阵：默认语义 = **在场 Bot 全接话**，再抽阵型（怎么接）。
        #    有勾选才走导演制（指定串行 + 藏 @）—— 与剧本窗口「啥也不勾」同款。
        #    ★ 2026-12-06 用户拍板：**去掉 5% 沉默掷骰**（原来无勾选轮次会
        #    按 5% 概率把某个 Bot 踢出接话名单 ⇒ 她退化成静默者、整幕不说话，
        #    而状态条只显示阵型「并行」⇒ 看着像 bug）。阵型随机仍在
        #    ``formation.plan_formation`` 内部用同一个 seed ⇒ 可复现不变。
        clock_start_real = time.time()
        seed = await self._next_turn_seed()
        # 计时范围包含当前房间与共有 Bot 连通房间；禁言者也在共享剧情时钟范围内。
        clock_scope_bot_ids: List[str] = []
        clock_scope_seen: Set[str] = set()
        for _bot in bots or []:
            _bid = str(_bot.get("bot_id") or "")
            if _bid and _bid not in clock_scope_seen:
                clock_scope_seen.add(_bid)
                clock_scope_bot_ids.append(_bid)
        for _linked_room in self._rooms_connected_to(str(room.get("room_id") or "")):
            for _mid in await self._room_bot_member_ids_live(_linked_room):
                _member = (self._member_map() or {}).get(_mid) or {}
                _bid = str(_member.get("bot_id") or "")
                if _bid and _bid not in clock_scope_seen:
                    clock_scope_seen.add(_bid)
                    clock_scope_bot_ids.append(_bid)
        # ★ 2026-12-16：只有「已进群的傀儡 Bot」需要群聊/私聊在途互斥。
        private_guard_scope_ids = self._puppet_guard_bot_ids(clock_scope_bot_ids)
        # ⚠️ **禁言的 Bot 一律不许接话**（永久静默者）：把她从点名名单和候选池
        #    里剔掉 ⇒ 她本轮没有台词单在途 ⇒ 自动落进现成的静默者只读通道
        #    （旁听单 / 看全单 / 补投单）：看得见、记忆照常补写、绝不开口。
        #    这一处覆盖群聊发言 + 旁白 + 时光机开口（它们都走这套排阵）。
        muted = await self._muted_member_ids(str(room.get("room_id") or ""))
        if muted:
            named_in_room = [mid for mid in named_in_room if mid not in muted]
            member_wave_source = [mid for mid in member_wave_source if mid not in muted]
        # ★ 2026-12-12「傀儡 Bot」：**永远禁言** —— 她的发言权归用户（我替她说），
        #    排阵一律不给她台词单 ⇒ 她自己绝不接话（避免多嘴）。
        #    ⚠️ 与「禁言」**并列**而不是并进去：禁言是「房间 × Bot」的手动开关
        #    （前端有开关按钮），傀儡是**成员级、全局**的；混在一起会让前端的
        #    禁言开关显示错状态（点「解除禁言」也解不掉傀儡）。
        puppet_ids = await self._puppet_member_ids()
        if puppet_ids:
            named_in_room = drop_ids(named_in_room, puppet_ids)
            member_wave_source = drop_ids(member_wave_source, puppet_ids)
        rand_candidates = list(member_wave_source)
        plan = formation.plan_formation(seed, rand_candidates, named_in_room)
        allowed_speakers = set(rand_candidates)
        member_wave: Dict[str, int] = {}
        for wave_index, wave_members in enumerate(plan.waves):
            for member_id in wave_members:
                member_wave.setdefault(member_id, wave_index)

        # ② ③ 写段 + 建轮 + 投递 —— 集中在一个同步函数里由 ledger.run 挪到线程执行。
        #    ⚠️ 同步 SQLite 写直接放在事件循环上会阻塞插件（实测：查询全超时）。
        turn_id = f"turn_{segment_id}"
        # ⚠️ 用户发图（2026-11-29 剧本行带图）：时间线上一图一行（emoji_data 复用
        #    表情包/图片管道，_page_message 自动内联/分片）；标号**跨行全局续号**
        #    （第 2 行的首图是「图3」）——多条消息里标号唯一，「第 3 张图片」才钉得住。
        messages: List[Dict[str, Any]] = []
        img_no = 0
        for index, line in enumerate(lines):
            if line.get("text"):
                messages.append(
                    {
                        "message_id": f"{segment_id}_m{index}",
                        "speaker_member_id": line["member_id"],
                        "speaker_name": line["display_name"],
                        "kind": message_kind,
                        "content": line["text"],
                        "created_at": stamp,
                    }
                )
            for _uid, uri in line.get("image_pairs") or []:
                img_no += 1
                messages.append(
                    {
                        "message_id": f"{segment_id}_img{img_no}",
                        "speaker_member_id": line["member_id"],
                        "speaker_name": line["display_name"],
                        "kind": message_kind,
                        "content": f"（图{img_no}）",
                        "emoji_data": uri,
                        "created_at": stamp,
                    }
                )
        group_id = virtual_group_id(str(room["room_id"]))

        def _do() -> Dict[str, Any]:
            turn_payload = {
                "turn_id": turn_id,
                "room_id": room["room_id"],
                "segment_id": segment_id,
                "seed": plan.seed,
                "strategy": plan.strategy,
                "formation": plan.formation,
                "plan": plan.to_dict(),
                "state": "open",
                "created_at": stamp,
                "clock_start_real": clock_start_real,
                "clock_scope_bot_ids": clock_scope_bot_ids,
            }
            specs: List[Dict[str, Any]] = []
            seq = ledger.next_delivery_seq()
            queued = 0
            # 各行图片的全局起始标号（跨行续号）——[图N] 在多条消息间唯一
            img_starts: List[int] = []
            running = 1
            for line in lines:
                img_starts.append(running)
                running += len(line.get("image_pairs") or [])
            for index, line in enumerate(lines):
                # ⚠️ 时光机：段里展示剧情原文，递给 Bot 的却是拼好的时间线命令
                #    （deliver_texts 由调用方给；台词入口不给 ⇒ 沿用 line["text"]）。
                body = str(deliver_texts[index]) if deliver_texts and index < len(deliver_texts) else line["text"]
                # ⚠️ 群聊时光机：命令被宿主标 is_command ⇒ 不算 Planner 的 reply_target
                #    ⇒「没有可回复的真实消息」⇒ Bot 哑巴。种子必须先于命令进**同一条群流**。
                #    用与命令完全相同的身份/group_id，走同一条 gateway（worker 递话）。
                #    collector 只收 bot(self/bot.) 的回复 ⇒ 旁白账号的种子不会被当假台词。
                if seed_text and member_wave:
                    for bot in bots:
                        bot_member_id = str(bot.get("member_id") or "")
                        if bot_member_id not in member_wave:
                            continue
                        specs.append({
                            "delivery_id": f"{segment_id}_seed{index}_{bot_member_id}",
                            "target_bot_id": str(bot.get("bot_id") or ""),
                            "content": seed_text,
                            "room_id": str(room["room_id"]),
                            "segment_id": segment_id,
                            "sender_member_id": str(line["member_id"]),
                            "sender_platform": str(line.get("platform") or DEFAULT_PLATFORM),
                            "sender_account": str(line.get("account") or ""),
                            "sender_nickname": str(line["display_name"]),
                            "group_id": group_id,
                            "group_name": str(room.get("name") or ""),
                            "seq": seq,
                            "turn_id": "",
                            "wave": int(member_wave.get(bot_member_id, 0)),
                        })
                        seq += 1
                # ★ 2026-12-05「只看不说」：在场但没被排进接话名单的 Bot，
                #   也要收到这一幕的台词 —— 消息照常进它的宿主聊天流、记忆照常写，
                #   但 turn_id 留空 ⇒ worker 不开阀 ⇒ 它不接话。
                #   否则被主动冷落的 Bot 会「错过这期间的剧情」，变成过时角色。
                #   ⚠️ 只补不发：已在 member_wave 里的 Bot 上面已投过，不重复。
                #   ⚠️ delivery_id 带 `_listen` 标记，便于排障一眼区分；不参与
                #      波次/接力（turn_id 空 ⇒ collector 的波次门控拿不到 turn）。
                for bot in bots:
                    bot_member_id = str(bot.get("member_id") or "")
                    # ★ 2026-12-12：**不把发言人自己那句回投给她自己** ——
                    #   傀儡当发言人时，这条旁听单会把「她自己说的话」送进她自己的流，
                    #   宿主据此把 `bot.<她自己的 id>` 登记成「他者」并建人物画像，
                    #   插件的旁听记忆补写还会把它写成**她自己名下**的人物事实
                    #   ⇒ 宿主重算她自己的画像（白烧 token）。
                    #   用户 2026-12-12 拍板：自己给自己画像是明显冗余 ⇒ 撤掉。
                    #   ⚠️ 别人说的话照常投给她（她得听得见场面）。
                    if bot_member_id and bot_member_id == str(line.get("member_id") or ""):
                        continue
                    in_wave = bot_member_id in member_wave
                    if in_wave and index == 0:
                        continue      # 第一行的接话者 ⇒ 留给下面第二趟的台词单
                    # ★ 2026-12-06「一幕只接一次」：接话者的**其余行**也走旁听单
                    #   —— 她要看全这一幕再一次性回。图片必须照发 ⇒ 静默单带 segments
                    #   （worker 递话那层本来就认 segments，见 worker._send_one）。
                    #   ⚠️ 本来就不接话的 Bot 保持原状**不带图**（不额外烧 token）。
                    listen_segments = ""
                    if in_wave:
                        listen_pairs = line.get("image_pairs") or []
                        if listen_pairs:
                            listen_segments = json.dumps(
                                build_image_delivery_segments(
                                    body,
                                    [data_uri_to_b64(uri) or "" for _uid, uri in listen_pairs],
                                    start=img_starts[index],
                                ),
                                ensure_ascii=False,
                            )
                    specs.append({
                        "delivery_id": f"{segment_id}_listen{seq}_{bot_member_id}",
                        "target_bot_id": str(bot.get("bot_id") or ""),
                        "content": body,
                        "segments": listen_segments,
                        "room_id": str(room["room_id"]),
                        "segment_id": segment_id,
                        "sender_member_id": str(line["member_id"]),
                        "sender_platform": str(line.get("platform") or DEFAULT_PLATFORM),
                        "sender_account": str(line.get("account") or ""),
                        "sender_nickname": str(line["display_name"]),
                        "group_id": group_id,
                        "group_name": str(room.get("name") or ""),
                        "seq": seq,
                        "turn_id": "",     # ← 不开阀不接话；消息仍照常进流写记忆
                        "wave": 0,
                    })
                    seq += 1
            # ★ 2026-12-06「一幕只接一次」第二趟：只给**第一行**投台词单。
            #   ⚠️ 顺序要紧：上面第一趟已把所有旁听单投完（seq 小、先递）⇒
            #   她被这一张台词单触发时，整幕台词都已在历史里 ⇒ 一次看全、一次回复。
            #   ⚠️ 根因（2026-12-06 实测 21:05）：原来**每行**都给接话 Bot 一张台词单 ⇒
            #   两张单同时在途 ⇒ 第一张回完阀门还开着（plugin.py:1384「有在途台词单就开」）
            #   ⇒ 宿主把她自己刚发的那条当新消息 ⇒ 又跑一轮 ⇒ 同一幕说两次、白烧 token。
            if lines:
                first_line = lines[0]
                first_body = (
                    str(deliver_texts[0])
                    if deliver_texts and len(deliver_texts) > 0
                    else first_line["text"]
                )
                for bot in bots:
                    bot_member_id = str(bot.get("member_id") or "")
                    if bot_member_id not in member_wave or bot_member_id not in allowed_speakers:
                        continue
                    use_at = bool(use_mention and bot_member_id in named_in_room)
                    content = first_body
                    if use_at and mention_name_of is not None:
                        content = f"@{mention_name_of(bot_member_id)} {content}"
                    image_pairs = first_line.get("image_pairs") or []
                    if image_pairs:
                        # 带图 ⇒ 合成**一条** seglist 投递（正文 + [图N] + 图，
                        # 标号接全局续号）——麦麦据此把「第 3 张图片」钉到具体哪张。
                        segs = build_image_delivery_segments(
                            content,
                            [data_uri_to_b64(uri) or "" for _uid, uri in image_pairs],
                            start=img_starts[0],
                        )
                        specs.append({
                            "delivery_id": f"{segment_id}_d{seq}",
                            "target_bot_id": str(bot.get("bot_id") or ""),
                            "content": content.strip() or f"[图片×{len(image_pairs)}]",
                            "segments": json.dumps(segs, ensure_ascii=False),
                            "room_id": str(room["room_id"]),
                            "segment_id": segment_id,
                            "sender_member_id": str(first_line["member_id"]),
                            "sender_platform": str(first_line.get("platform") or DEFAULT_PLATFORM),
                            "sender_account": str(first_line.get("account") or ""),
                            "sender_nickname": str(first_line["display_name"]),
                            "group_id": group_id,
                            "group_name": str(room.get("name") or ""),
                            "seq": seq,
                            "turn_id": turn_id,
                            "wave": int(member_wave.get(bot_member_id, 0)),
                        })
                    else:
                        specs.append({
                            "delivery_id": f"{segment_id}_d{seq}",
                            "target_bot_id": str(bot.get("bot_id") or ""),
                            "content": content,
                            "room_id": str(room["room_id"]),
                            "segment_id": segment_id,
                            "sender_member_id": str(first_line["member_id"]),
                            "sender_platform": str(first_line.get("platform") or DEFAULT_PLATFORM),
                            "sender_account": str(first_line.get("account") or ""),
                            "sender_nickname": str(first_line["display_name"]),
                            "group_id": group_id,
                            "group_name": str(room.get("name") or ""),
                            "seq": seq,
                            "turn_id": turn_id,
                            "wave": int(member_wave.get(bot_member_id, 0)),
                        })
                    seq += 1
                    queued += 1
            # ★ 2026-12-16：建轮 + 建单 + 「私聊在途 ⇒ 拒绝」原子完成。
            result = ledger.save_turn_and_enqueue_group(
                turn_payload, specs, private_guard_scope_ids
            )
            if not result.get("ok"):
                return result
            ledger.append_segment(room["room_id"], segment_id, segment_kind, messages, story_offset_sec)
            return {"ok": True, "queued": queued}

        result = await ledger.run(_do)
        if not result.get("ok"):
            return result
        queued = int(result.get("queued") or 0)

        # ④ 进行中轮次快照（状态条跨 iframe 重建恢复用）
        # 2026-12-21：有效波数（过滤空波）——波内共用、波外累加，恢复轮据此算 deadline
        _wave_count = max(1, sum(1 for _w in (plan.waves or []) if _w))
        await self._set_active_turn(
            turn_id, str(room["room_id"]), "调度：" + plan.label,
            expected_bots=[str(x) for x in plan.speakers], segment_id=segment_id,
            wave_count=_wave_count,
        )
        # 发送形成新幕 → 立刻把本幕冻结的媒体开关快照刷进插件缓存。
        await self._refresh_media_cache_best_effort()
        return {
            "ok": True,
            "stage": "real",
            "room_id": str(room["room_id"]),
            "turn_id": turn_id,
            "segment_id": segment_id,
            "queued": queued,
            "seed": plan.seed,
            "strategy": plan.strategy,
            "formation": plan.formation,
            "formation_label": plan.label,
            "waves": [list(w) for w in plan.waves],
            "named": list(named_in_room),
            "expected_bots": [
                str(bot.get("member_id") or "")
                for bot in bots
                if str(bot.get("member_id") or "") in member_wave
                and str(bot.get("member_id") or "") in allowed_speakers
            ],
        }

    async def _real_submit_beat(
        self,
        room_id: str,
        lines: Optional[List[Dict[str, Any]]] = None,
        script: str = "",
        speakers: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """real 模式：把这一幕**真的**排成投递任务（跨 Bot 的工作单）。

        流程：
        1. 解析台词（沿用壳阶段那套：角色要么是页面选好的 member_id，
           要么能被房间成员名唯一匹配上；**绝不猜**）；
        2. 写一段（segment）+ 若干消息行进共享账本；
        3. **每行 × 每个在场 Bot** 排一条投递任务 ——
           FR-07：同一句台词要递进**每个**在场 Bot 各自的群聊流；
        4. 点名的 Bot（``speakers``）的那份**在正文前加 ``@显示名``** ——
           02 文档 8.6 实测：@点名是麦麦**开口**的保证（23s vs 不点名 51s）。

        ⚠️ 投递**身份随任务走**（平台 / 账号 / 昵称）——领单的那个 Bot 进程
        没有中控的角色登记表，身份不写进任务就会认错人。
        ⚠️ 任务带**单调序号**（``seq``）——``created_at`` 只有秒级精度，
        同一秒建的多条任务排序不确定 ⇒ 台词会乱序递。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，聊天室暂时不能递话"}
        # ⚠️ 先同步成员（真名单的显示名 / 状态）—— @点名 用的是**当时的显示名**，
        #    不同步就会拿旧名字去点名（壳阶段的「雏田」而不是真名单的「日向雏田」）。
        await self._sync_real_members()
        await self._refresh_peer_status()
        room = self._room_by_id(room_id)
        if room is None:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        resolved = await self._resolve_lines(room, lines, script)
        if isinstance(resolved, str):
            return {"ok": False, "error": resolved}
        if not resolved:
            return {"ok": False, "error": "这一幕还没有台词"}
        # ★ 2027-01-02 群聊体检 G-08：一幕正文合计上限，避免超大 payload 撞宿主 IPC 上限
        _total_chars = sum(len(str(item.get("text") or "")) for item in resolved)
        if _total_chars > 12000:
            return {
                "ok": False,
                "error": "这一幕台词总字数超过 12000 字上限，请分两幕发送",
            }
        # 2026-12-21：消息层造型更新（与生图解耦）——用户代写的每行台词都可能改造型。
        #   只做同步预筛 + 起后台任务，不阻塞本幕投递。
        for line in resolved:
            try:
                self.note_chat_appearance(
                    str(line.get("member_id") or ""),
                    str(line.get("text") or ""),
                    str(line.get("display_name") or ""),
                )
            except Exception:
                pass
        # ⚠️ **实时名单**（退群后零投递）：别的进程把她移出房间后，本进程内存
        #    名单还是旧的 ⇒ 照旧投递 ⇒ 她的群聊记忆继续增长。
        bots = await self._room_bot_members_live(room)
        if not bots:
            return {"ok": False, "error": "这个房间里还没有麦麦 Bot，先在左边「群员」里加一个"}
        # ★ 2027-01-02 群聊体检 G-04：全禁言 / 全是傀儡 Bot 时没人能接话，
        #   不能再建一条空轮让前端干等 180 秒，直接给明确业务错误。
        try:
            _muted_ids = await self._muted_member_ids(str(room.get("room_id") or ""))
        except Exception:  # noqa: BLE001
            _muted_ids = set()
        try:
            _puppet_ids = await self._puppet_member_ids()
        except Exception:  # noqa: BLE001
            _puppet_ids = set()
        if not [
            b for b in bots
            if str(b.get("member_id") or "") not in _muted_ids
            and str(b.get("member_id") or "") not in _puppet_ids
        ]:
            return {
                "ok": False,
                "error": "房间里的 Bot 都被禁言（或都是傀儡），没有能接话的 Bot",
            }
        # ★ 2026-12-06：**保序**去重 —— 勾选顺序就是接话顺序（用户拍板）。
        #   旧写法用 set，顺序按字符串哈希随机 ⇒ 勾「1雏田 2小樱」结果小樱先开口。
        named = formation.ordered_unique(speakers or [])
        pool = self._member_map()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        segment_id = f"seg_{int(time.time() * 1000)}"
        # ⚠️ 身份随任务走（平台/账号/昵称）—— 领单的 Bot 进程没有中控的角色表。
        #    台词发言人用当时真名单里的身份，不写死 webui。
        enriched = []
        for line in resolved:
            sender = pool.get(str(line["member_id"])) or {}
            enriched.append(
                {
                    "member_id": line["member_id"],
                    "display_name": line["display_name"],
                    "text": line["text"],
                    "platform": sender.get("platform") or DEFAULT_PLATFORM,
                    "account": sender.get("account") or "",
                    # 剧本行带图（2026-11-29）：[(upload_id, data_uri)]，随行进投递合成
                    "image_pairs": line.get("image_pairs") or [],
                }
            )
        try:
            result = await self._plan_and_enqueue_real(
                ledger=ledger,
                room=room,
                segment_id=segment_id,
                stamp=stamp,
                lines=enriched,
                bots=bots,
                member_wave_source=[str(bot.get("member_id") or "") for bot in bots],
                named_in_room=[m for m in named if m in {str(b.get("member_id") or "") for b in bots}],
                segment_kind="normal",
                message_kind="line",
                use_mention=True,
                mention_name_of=lambda member_id: str(
                    (pool.get(member_id) or {}).get("display_name") or member_id
                ),
                story_offset_sec=await self._effective_timeline_offset(
                    str((bots[0] if bots else {}).get("bot_id") or "")
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"写投递任务失败：{exc}"}
        # ⚠️ 记「最近使用的角色」（私聊窗口默认选中它；见 __init__ 注释）
        self._last_used_role = str(resolved[0]["member_id"])
        ledger.set_meta("last_used_role", self._last_used_role)
        result["bots"] = [str(bot.get("display_name") or "") for bot in bots]
        # ⚠️ 回显剥掉 data URI，只带 upload_id（响应 512 KiB 上限）
        result["lines"] = [self._echo_line(item) for item in resolved]
        return result

    async def _real_submit_narrator_private(
        self,
        peer_member_id: str,
        my_member_id: str = "",
        lines: Optional[List[str]] = None,
        number: int = 0,
        unit: str = "",
        anchor_ts: float = 0.0,
        direction: str = "forward",
        images: Optional[List[str]] = None,
        trigger_proactive: bool = False,
    ) -> Dict[str, Any]:
        """私聊时光机：把剧情旁白投进「我 × 对方 Bot」那条专属私聊流。

        2026-12-01 用户定案：**私聊不产生旁白身份**——旁白台词直接以
        「我的角色」身份发给麦麦（账号、昵称都是我方角色）。
        ⚠️ 曾经的实现借我方角色账号但昵称写「剧情旁白」，宿主按最后发言者
        昵称标记聊天流 ⇒ 私聊流被改名成「剧情旁白」（实测 chat_sessions
        user_nickname 被污染），已改回我方角色昵称。
        命令正文由 narrator.build_mk_lines 拼好；走普通私聊投递（不带 @、
        不建 turn，与私聊旁白同款）⇒ Bot 收到旁白、就着剧情说
        台词，台词由 collector 收回这条私聊线程。账本时间线上的剧情段仍按
        kind=narrator 展示（纯页面显示，不进宿主）。

        ⚠️ 每条命令**之前**必须先投一条同身份的普通种子消息
        「（剧情时间已更新）」（2026-12-02 私聊时光机不生图修复）：
        命令被宿主标 is_command ⇒ Planner 找不到 reply_target、画图插件
        resolve_draw_message 也只认最近真实用户消息 ⇒ 私聊不发种子就既不开口
        也不生图（「发送消息」走普通消息所以正常）。种子字段与命令完全一致
        （我方角色账号/昵称、私聊无 group_id、turn_id 空），只内容不同；
        collector 按精确文本跳过它，不会当假台词/提前收尾。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，聊天室暂时不能生成剧情"}
        await self._sync_real_members()
        pool = self._member_map()
        peer = pool.get(peer_member_id)
        if peer is None or peer.get("kind") != "bot" or not str(peer.get("bot_id") or ""):
            return {"ok": False, "error": f"私聊对象不可用：{peer_member_id}"}
        # ★ 2026-12-04 后台上锁：Bot 一旦进群聊 ⇒ 私聊侧**改剧情时间**封闭。
        #   前端隐藏/禁用时间组件，这里再拦一道——防旧 Tab / 直接调 action
        #   绕过 ⇒ 在私聊拨出独特时间，污染整个连通房间组。
        # ★ 2026-12-21 用户纠正：封的是注入旁白**上面的时间组件**，不是注入旁白
        #   本身。不带时间参数（number=0 或单位空 ⇒ duration_seconds=0 ⇒
        #   build_mk_lines 走 `/mk hi`；共享时钟那步 calib_ts>0 才写）根本不拨
        #   时间线，必须放行。原先这里无条件拦 ⇒ 校验被误触：前端已把时间组件
        #   禁用、用户根本没法填时间，点「生成剧情」却只弹这句红字、聊天不动。
        if narrator.duration_seconds(number, unit) > 0:
            guard = self._reject_private_timeline_change(
                str(peer.get("member_id") or peer_member_id), "注入旁白·时间组件"
            )
            if guard is not None:
                return guard
        speaker_id = str(my_member_id or "").strip() or str(self._last_used_role or "")
        speaker = pool.get(speaker_id)
        if speaker is None or not can_speak_as(speaker):
            return {"ok": False, "error": f"我的角色不可用：{speaker_id}"}
        speaker_account = str(speaker.get("account") or "")
        if not speaker_account:
            return {"ok": False, "error": "我的角色没有账号（平台身份缺失）"}

        # ★ 2026-12-05「重放剧情」专用：这一幕只有 Bot 发言（说明是「麦麦找你」
        #   定时程序触发的）⇒ 前端已先抹除记忆，这里**复用「麦麦找你」手动路径**
        #   让 Bot 再开口一次。不投任何剧情原文、不改时间线、不写 narrative。
        #   ⚠️ 不新写函数：走 plugin.apply_timeline_direct("hi", ...) —— 它内部
        #   就是 _cmd_hi（先投中性种子当 reply_target，再 _do_proactive_trigger
        #   manual=True：不设冷却、不受免打扰/每日上限限制）。
        if trigger_proactive:
            session_id = session_id_for_private(
                speaker_account, str(speaker.get("platform") or DEFAULT_PLATFORM)
            )
            plugin = self._plugin
            if plugin is None or not hasattr(plugin, "apply_timeline_direct"):
                return {"ok": False, "error": "插件未就绪，无法让麦麦重新开口"}
            target_bot_id = str(peer.get("bot_id") or "")
            my_bot_id = str(getattr(plugin, "_chatroom_bot_id", "") or "")
            cross_bot = bool(target_bot_id and my_bot_id and target_bot_id != my_bot_id)
            if cross_bot:
                # 跨 Bot：投 /mktl hi 给对方进程，让**她**自己开口（不代开口）
                try:
                    await ledger.run(
                        ledger.enqueue_delivery,
                        delivery_id=f"replay_hi_{int(time.time() * 1000)}",
                        target_bot_id=target_bot_id,
                        content="/mktl hi",
                        room_id=f"private_{peer_member_id}_{speaker_id}",
                        segment_id="",
                        sender_member_id=str(speaker_id),
                        sender_platform=str(speaker.get("platform") or DEFAULT_PLATFORM),
                        sender_account=speaker_account,
                        sender_nickname=str(speaker.get("display_name") or ""),
                        group_id="", group_name="",
                        seq=0, turn_id="", wave=0,
                    )
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": f"跨 Bot 让麦麦开口失败：{exc}"}
                return {"ok": True, "mode": "real", "proactive": "cross_bot"}
            try:
                await plugin.apply_timeline_direct("hi", "", session_id, "g1_narrator_private")
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"让麦麦重新开口失败：{exc}"}
            return {"ok": True, "mode": "real", "proactive": "local", "stage": "real"}

        clean_lines = [str(x).strip() for x in (lines or []) if str(x).strip()]
        # ★ 2026-12-13 兜底必须用**本流的剧情时间**，绝不能用现实时间。
        #   前端 anchor_ts 来自 `story_now`（剧情时间）；查询还没回来时是 0，
        #   老代码 `or time.time()` 就拿现实时间当锚点 ⇒ 「back 10 分」被算成
        #   倒退 5 小时（实测把二号全房历史扫光、宿主删了 30 条聊天记录）。
        #   拿不到锚点 ⇒ 按目标 Bot 的共享时钟补（剧情时间 = now + offset）。
        anchor = float(anchor_ts or 0.0)
        if anchor <= 0:
            _anchor_bid = str(peer.get("bot_id") or "")
            try:
                anchor = time.time() + float(
                    await self._effective_timeline_offset(_anchor_bid)
                )
            except Exception:  # noqa: BLE001
                anchor = time.time()
        # ★ 2026-12-04：空剧情+选了时间 ⇒ 报时文案当台词递给 Bot。
        #   私聊剧情提示词走 rest → apply_narrative → timeline.narrative
        #   每轮注入 + 主动开口（2026-12-03 硬隔离后唯一通道）；把报时文案
        #   塞进 build_mk_lines 的剧情位即可复用同一条路，不动种子/collector。
        deliver_lines = clean_lines
        if not deliver_lines:
            clock_text = narrator.build_clock_text(number, unit, direction)
            if clock_text:
                deliver_lines = [clock_text]
        command_texts = narrator.build_mk_lines(deliver_lines, anchor, number, unit, direction)
        # ★ 2026-12-03：气泡显示加绝对时间前缀（【yyyy/mm/dd hh:mm】，空状态无前缀）；
        #    投递正文仍走 build_mk_lines（无绝对日期，R6-18），两者不得混用。
        #    ★ 气泡仍用原 clean_lines（空）⇒ build_display_texts 自己生成报时
        #    文案且不套前缀，避免与上面 command 的台词双重显示。
        display_texts = narrator.build_display_texts(
            clean_lines, number, unit, anchor, direction
        ) or [""]
        # ★ 2026-12-04：旁白幕日期冻结——记「拨表针之后」的剧情偏移，
        #    老幕不再随之后的时光机操作一起变（第 2 幕 12/10 不该被顶成 12/11）。
        story_offset_sec = self._story_offset_for_timemachine(anchor, number, unit, direction)
        narrator_member = dict(NARRATOR)

        thread_id = f"private_{peer_member_id}_{speaker_id}"
        session_id = session_id_for_private(speaker_account, str(speaker.get("platform") or DEFAULT_PLATFORM))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        segment_id = f"seg_{int(time.time() * 1000)}"
        messages = [
            {
                "message_id": f"{segment_id}_n{index}",
                "speaker_member_id": narrator_member["member_id"],
                "speaker_name": narrator_member["display_name"],
                "kind": "narrator",
                "content": text,
                "created_at": stamp,
            }
            for index, text in enumerate(display_texts)
        ]

        # ★ 2026-12-03 硬隔离：私聊时光机剧情不再以「我的角色」身份进聊天流。
        #    改时间 + 写 narrative + 主动开口全交给插件内部直调，
        #    聊天流里 Bot 只看得到中性种子「（剧情时间已更新）」当回复落点。
        #
        # ★ 2026-12-03 二次修复（吞消息 / 串幕）：采集器有硬门槛——账本里没有
        #    state=delivered 的投递就**根本不读那条流**。上一轮把 enqueue_delivery
        #    整段删掉后，剧情段只剩账本行、没有投递 ⇒ Bot 就着剧情说的回复滞留在
        #    宿主里，要等下一条普通消息登记投递才被扫出来；那时已找不到归属投递，
        #    被 ensure_open_segment 塞进 loose 段（页面显示成第 3 幕）。
        #    ⇒ 补登一条**静默投递**：只为打开采集门槛 + 给回复一个归属锚点
        #    （segment_id 指向剧情段 ⇒ 回复挂回第 1 幕）。内容沿用中性种子文本，
        #    collector 按精确文本跳过，不会显示成假台词；紧接着 claim 成 delivered，
        #    worker 只领 pending ⇒ 不会真的再发一遍种子（插件已直发过）。
        target_bot_id = str(peer.get("bot_id") or "")
        # ★ 2026-12-04 恢复跨 Bot 指挥：目标 Bot 不是当前进程时，改时间/开口
        #   必须投递给对方，由对方插件改自己的时间线、自己开口。
        #   我上一轮改成 WebUI 本地直调，导致所有私聊都写在当前 Bot 同一条流上
        #   （雏田 add / 小樱 back 互相抵消，开口永远是当前 Bot）——已修复。
        my_bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        cross_bot = bool(target_bot_id and my_bot_id and target_bot_id != my_bot_id)
        # 内部命令：用户手敲不出来（/mk 无注册），只有时光机投递用 /mktl。
        # ★ 2026-12-07「设定卡只活一幕」：带上**所属幕 id** ⇒ 接收侧把卡绑在这一幕。
        mktl_texts = [
            str(c).replace("/mk ", f"/mktl@{segment_id} ", 1) for c in command_texts
        ]

        def _do() -> int:
            # ★ 2026-12-03 硬隔离：剧情原文只写进账本「页面时间线」展示，
            #   **不再作为「我的角色」发言投递进宿主私聊流**——
            #   否则 Bot 会把第二人称剧情（「你对佐助…」）当成用户本人说的话，
            #   产生人称视角错乱。对话流里 Bot 只看得到插件即时投的中性种子，
            #   剧情本身走 timeline.narrative 每轮注入 + 主动开口 intent。
            ledger.append_segment(thread_id, segment_id, "plot", messages, story_offset_sec)
            seq = ledger.next_delivery_seq()
            # 静默种子：给 collector 开门槛 + 给回复一个归属锚点（本 Bot 直调路径也用）
            seed_id = f"{segment_id}_seed{seq}"
            ledger.enqueue_delivery(
                delivery_id=seed_id,
                target_bot_id=target_bot_id,
                content="（剧情时间已更新）",
                room_id=thread_id,
                segment_id=segment_id,
                sender_member_id=speaker_id,
                sender_platform=str(speaker.get("platform") or DEFAULT_PLATFORM),
                sender_account=speaker_account,
                sender_nickname=str(speaker.get("display_name") or ""),
                group_id="",
                group_name="",
                seq=seq,
                turn_id="",
                wave=0,
            )
            # worker 只领 pending ⇒ 标成 delivered 后不会重发种子；
            # 采集器的 pending_collect_targets 正好认 delivered。
            ledger.claim_delivery(seed_id, target_bot_id)
            # ★ 2026-12-12 统一架构：跨 Bot 的改时间命令不再在这里手写投递，
            #   改由下面的「集合执行器」与傀儡一起统一循环发出。本事务只负责
            #   段 + 静默种子（采集门槛），两者不依赖 mktl 是否同事务。
            return 0

        try:
            queued = await ledger.run(_do)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"写私聊旁白投递失败：{exc}"}

        # 门槛先开好，再让插件改时间/触发主动开口——Bot 的回复才有采集开关和归属。
        plugin = self._plugin
        # ★ 2026-12-03：记忆副作用（写约定 / 撤回+删摘要）按当前私聊流定位。
        self._tl_active_stream = session_id
        memory_reports: List[Dict[str, Any]] = []
        last_cmd_pair: Tuple[str, str] = ("", "")  # 最后一条改时间的命令（跨 Bot 推演档案用）
        # ★ 2026-12-04 灰到哪忘到哪：倒车（back）= 被扫幕「灰 N 忘 N」，
        #   0 个被扫幕就啥也别干（只拨表针，静默感知）。谁的时间被拨就扫谁的
        #   全部流（本地 = 当前 Bot；跨 Bot = 目标 Bot），灰 + 忘一体。
        #   新旁白段刚落库（上面 append_segment）⇒ 必须排除，别把它灰掉。
        hide_boundary = -1.0
        delta_sec_pv = narrator.duration_seconds(number, unit)
        is_backward_pv = (
            delta_sec_pv > 0
            and str(direction or "forward").strip().lower() in ("back", "backward", "后退")
        )
        new_story_pv = 0.0
        if delta_sec_pv > 0:
            if is_backward_pv:
                new_story_pv = float(anchor) - delta_sec_pv
            else:
                new_story_pv = float(anchor) + delta_sec_pv
        if is_backward_pv and ledger is not None:
            # 时钟表在锁态下是目标 Bot 的当前真值；未初始化时回退到其 tl_self。
            pre_offset_pv = await self._effective_timeline_offset(target_bot_id)
            affected_bid_pv = target_bot_id if cross_bot else (my_bot_id or target_bot_id)
            rep_pv = await self._swept_for_bot(
                ledger, affected_bid_pv, float(new_story_pv), pre_offset_pv,
                exclude_segment_id=segment_id,
            )
            memory_reports.append({
                "sub": "swept_for_bot", "bot_id": affected_bid_pv, "report": rep_pv,
            })
            hb_pv = float(rep_pv.get("hide_boundary") or 0.0)
            hide_boundary = hb_pv if hb_pv > 0 else 0.0
            # ★ 2026-12-27：私聊双 Bot 时，我方傀儡的剧情时间也会被一起拨回同一
            #   时刻（下面的 clock_only 校准）⇒ 它同样要按剧情时间扫幕、置灰、
            #   删记忆、清失忆窗口行（与正常 Bot 同一口径；窗口已退役，不再写入）。
            try:
                pair_ids_pv = await self._private_pair_bot_ids(
                    str(peer_member_id or ""), str(speaker_id or "")
                )
            except Exception:  # noqa: BLE001
                pair_ids_pv = None
            puppet_bid_pv = pair_ids_pv[1] if pair_ids_pv else ""
            if puppet_bid_pv and puppet_bid_pv != affected_bid_pv:
                try:
                    pre_off_pv2 = await self._effective_timeline_offset(puppet_bid_pv)
                    rep_pv2 = await self._swept_for_bot(
                        ledger, puppet_bid_pv, float(new_story_pv), pre_off_pv2,
                        exclude_segment_id=segment_id,
                    )
                    memory_reports.append({
                        "sub": "swept_for_bot", "bot_id": puppet_bid_pv, "report": rep_pv2,
                    })
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室] 私聊注入旁白·傀儡扫幕失败：%r", exc)
        elif delta_sec_pv > 0:
            hide_boundary = 0.0
        # ★ 2026-12-12 统一架构：目标 Bot 的改时间命令不再就地直调 / 就地投递，
        #   而是收集成 spec，和傀儡一起交给下面的集合执行器统一循环执行。
        #   目标 Bot 的命令带剧情正文、走 session_id、g1_narrator_private（会开口）；
        #   傀儡只同步纯时间、走 thread_id、g1_narrator（不开口）。
        target_specs: List[Dict[str, Any]] = []
        if plugin is not None and hasattr(plugin, "apply_timeline_direct"):
            for cmd in command_texts:
                sub, rest = self._split_mk_for_direct(cmd, keep_narrative=True)
                if not sub:
                    continue
                target_specs.append({
                    "sub": sub,
                    "rest": rest,
                    "account": "g1_narrator_private",
                    "hide_boundary": hide_boundary if sub in ("back", "set") else -1.0,
                    "stream_id": session_id,
                })
                # ★ 记忆层：add/set 写剧情设定（set 还撤回目标时刻后的旧摘要）；
                #   back 的「灰 + 忘」已在 _swept_for_bot 干完。私聊的 rest 里
                #   带剧情原文（keep_narrative=True），取出来写设定。
                narrative = rest.strip()
                target_ts = self._timeline_target_ts(sub, rest)
                if sub in ("add", "set", "back"):
                    # ★ 2026-12-04：档案要写「变更后的剧情时间」，不是现实时刻。
                    #   旧版 add 写 time.time() ⇒ Bot2 私聊 add 3d 后档案仍是 now，
                    #   再加群时校验看不见那 3 天 ⇒ 漏拦（用户第 4 问指出的漏洞）。
                    last_cmd_pair = (sub, rest)
                if sub == "back":
                    # ★ 灰 + 忘已在 _swept_for_bot 干完（灰到哪忘到哪），不重复。
                    continue
                # ★ 跨 Bot：记忆写到**目标 Bot**名下（否则写进当前 Bot 画像）。
                report = await self._timeline_memory_apply(
                    sub, narrative, target_ts,
                    bot_id=target_bot_id if cross_bot else "",
                    old_story_now=float(anchor),
                )
                memory_reports.append({"sub": sub, **report})
            # ★ 2026-12-04：时间变更后把剧情时间写进**私聊对象** Bot 的档案。
            #   跨 Bot 时时间在对方进程改 ⇒ 按「旧档案 + 本次幅度」推演，别读当前
            #   Bot 的旧时间，也别拿现实 now 顶替 add 的结果。
            #   ★ 修串线：跨 Bot 且本次不改时间（hi/纯旁白，last_cmd_pair 为空）
            #     ⇒ story_ts=0，必须关掉本地回退，否则会把 Bot1 的 +12h 连同
            #     offset_sec/narrative 串写进对方档案（实测 Bot2 被污染）。
            story_ts = 0.0
            if cross_bot and last_cmd_pair[0]:
                story_ts = self._archive_ts_after(
                    peer_member_id, last_cmd_pair[0], last_cmd_pair[1]
                )
            self._write_bot_timeline_archive(
                [peer_member_id], session_id,
                story_ts=story_ts if cross_bot else 0.0,
                allow_local_fallback=not cross_bot,
            )
            # ★ 2026-12-12 统一架构：把「待改剧情时间的 Bot」整理成集合，
            #   一次循环全部执行（改时间走同一个公共函数）。
            #   · 集合长度 1 = 纯我的角色 + 对方一只 Bot（只改对方）
            #   · 集合长度 2 = 我方傀儡 Bot + 对方正常 Bot（两只都改）
            #   目标 Bot 的命令带剧情正文（会开口）；傀儡只同步纯时间（不开口）。
            #   事务预检：任一只不在合法范围 ⇒ 一只都不执行。
            if target_specs:
                # ★ 2026-12-16 时间与开口解耦（根治跨进程覆盖）：
                #   剧情时间真相源是共享时钟表。旧做法给对方投 /mktl set（带正文，
                #   改时间+开口合一），但跨进程 set 晚到 1~2 秒，用对方 now 把当前
                #   线程校准好的 offset 覆盖 ⇒ 两只差几秒 ⇒ 窗口随机锁死。
                #   现在：时间由当前线程 clock_only 一次写共享表（严格相等）；对方的
                #   「开口」改用 hi 命令触发（_cmd_hi 只写设定卡+开口，绝不碰时钟）。
                pair_ids = await self._private_pair_bot_ids(peer_member_id, speaker_id)
                my_bid = pair_ids[1] if pair_ids else ""
                # ① 时间：当前线程一次写共享表，集合含对方+我方傀儡（都拨到同一时刻）
                clock_bids = list(dict.fromkeys([
                    str(target_bot_id or ""), str(my_bid or "")
                ]))
                clock_bids = [b for b in clock_bids if b]
                set_result = await self._apply_timeline_to_bot_set(
                    clock_bids, "", {},
                    thread_id, speaker, speaker_account, segment_id, "注入旁白",
                    calibrate_story_ts=float(new_story_pv) if delta_sec_pv > 0 else 0.0,
                    clock_only=True,
                )
                if not set_result.get("ok"):
                    _log.warning("[聊天室] 注入旁白·集合改时间被拒：%s", set_result.get("error"))
                else:
                    memory_reports.append({"sub": "timeline_bot_set", **set_result})
                # ② 开口：对方要就着剧情说台词 ⇒ 投 hi（带正文），不碰时钟。
                #    只有"真要开口"时才投：command_texts 里有 hi 或有时间命令带正文。
                speak_text = " ".join(str(x).strip() for x in deliver_lines if str(x).strip())
                if speak_text and plugin is not None:
                    try:
                        # ★ 2026-12-13：第 6 个位置参数必须是「我方角色账号」
                        #   （如 bot.7465…）⇒ 命令投进伊伊那条私聊流，对方回复
                        #   才能被采集器收回去。原来误传 "g1_narrator_private"，
                        #   回复跑到旁白账号的流，聊天室永远等不到。
                        #   account= 关键字只给本地 _cmd_hi 当种子判据，保持不动。
                        await self._apply_timeline_for_bot(
                            target_bot_id, "hi", speak_text,
                            session_id, speaker, speaker_account, segment_id,
                            "注入旁白", account="g1_narrator_private",
                            hide_boundary=-1.0, stream_id_override=session_id,
                            sender_nickname=str(speaker.get("display_name") or ""),
                        )
                    except Exception as exc:  # noqa: BLE001
                        _log.warning("[聊天室] 注入旁白·hi 开口投递失败：%r", exc)
        else:
            _log.warning("[聊天室] 插件无 apply_timeline_direct，私聊时光机时间变更未生效")
        return {
            "ok": True,
            "stage": "real",
            "thread_id": thread_id,
            "session_id": session_id,
            "peer_member_id": str(peer.get("member_id") or ""),
            "peer_name": str(peer.get("display_name") or ""),
            "my_member_id": speaker_id,
            "my_name": str(speaker.get("display_name") or ""),
            "segment_id": segment_id,
            "queued": queued,
            "texts": display_texts,
            "memory": memory_reports,
        }

    async def shell_submit_narrator_private(
        self,
        peer_member_id: str,
        my_member_id: str = "",
        lines: Optional[List[str]] = None,
        number: int = 0,
        unit: str = "",
        anchor_ts: float = 0.0,
        direction: str = "forward",
        images: Optional[List[str]] = None,
        trigger_proactive: bool = False,
    ) -> Dict[str, Any]:
        """私聊时光机 action 转发。

        ⚠️ ``images``（2026-12-05）：**旁白带图通道仅预留参数，先不开发**
        ——「时光机的发送图片功能」尚未实现，收下但**不接线**。
        ⚠️ ``trigger_proactive``（2026-12-05）：「重放剧情」遇到「这一幕只有
        Bot 发言」时用 —— 复用「麦麦找你」手动路径（不设冷却、不受免打扰/
        每日上限限制）让 Bot 重新开口；不投任何剧情原文、不改时间线。
        ⚠️ 2026-12-20：剧情旁白不能为空（``trigger_proactive`` 的「让麦麦重新
        开口」例外，那条路径本来就不带旁白文本）。
        """
        if not trigger_proactive:
            clean_lines = [str(x).strip() for x in (lines or []) if str(x or "").strip()]
            if not clean_lines:
                return {"ok": False, "error": "剧情旁白不能为空：请先写入剧情内容，再点「生成剧情」"}
        return await self._real_submit_narrator_private(
            peer_member_id, my_member_id, lines, number, unit, anchor_ts, direction,
            images, trigger_proactive,
        )

    async def shell_submit_narrator(
        self,
        room_id: str,
        lines: Optional[List[str]] = None,
        number: int = 0,
        unit: str = "",
        anchor_ts: float = 0.0,
        direction: str = "forward",
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """时光机「生成剧情」：把逐条剧情事件做成**旁白**投进虚拟群（S10）。

        旁白 = 一个**固定身份**（``platform=webui`` / ``account=g1_narrator``，
        **永久固定**，改了会裂成两张名片）。文本拼装见 ``narrator.build_narrator_texts``：
        时间单位只变成「三天后」这类**相对表述**，**绝不写绝对日期**；
        用户写什么旁白就说什么（不生成精妙叙事）。

        ⚠️ ``images``（2026-12-05）：**旁白带图通道仅预留参数，先不开发**
        ——「时光机的发送图片功能」尚未实现，收下但**不接线**（不会真投图）。

        无账本时返回失败，不再由前端本地插演示剧情段。
        real 模式：**时光机 = 时间线在聊天室里的图形入口**（2026-11-27 用户拍板）——
        段里展示的仍是用户写的剧情，但**投递给 Bot 的正文是拼好的时间线命令**：
        选时间 ⇒ set <锚点+相对时长算出时刻> <剧情>；不选 ⇒ hi <剧情>。
        命令会被宿主真实执行（改剧情时间），回执由插件侧按旁白身份静默；
        Bot 照常接话。接话机制与「发送消息」完全同一套。
        ⚠️ 2026-12-20：剧情旁白不能为空（空白/纯换行一律拒绝，不投空旁白气泡）。
        """
        clean_lines = [str(x).strip() for x in (lines or []) if str(x or "").strip()]
        if not clean_lines:
            return {"ok": False, "error": "剧情旁白不能为空：请先写入剧情内容，再点「生成剧情」"}
        return await self._real_submit_narrator(
            room_id, lines, number, unit, anchor_ts, direction, images
        )

    # 2026-12-23：网页按钮异步任务（统一避开宿主 WebUI 10 秒超时）。
    # key = 前端传来的 kind，value = (本 Service 方法名, 结果里的文本字段名)。
    _ASYNC_LLM_JOBS: Dict[str, Tuple[str, str]] = {
        "narrator_optimize": ("shell_narrator_optimize", "text"),
        "role_line_optimize": ("shell_role_line_optimize", "text"),
        "img_optimize_prompt": ("img_optimize_prompt", "prompt"),
        "img_random_prompt": ("img_random_prompt", "prompt"),
        # 2026-12-29：人格许愿池走后台任务（提示词加长后思考型模型常超 10 秒，直连会被宿主 WebUI 超时掐断）
        "personality_recommend": ("shell_personality_recommend", "persona"),
        # 2026-12-29：衣橱许愿池同样走后台任务（输出额度提到 6144 后思考时间变长，直连易被宿主 10 秒硬限掐断）
        "wardrobe_recommend": ("shell_wardrobe_recommend", "body"),
        # 2027-01-02 V-02：语音试听也可能超过宿主 10 秒硬超时，改走后台任务 + 轮询
        "tts_preview": ("shell_tts_preview", "media_id"),
    }

    async def shell_llm_job_start(
        self, kind: str = "", payload: str = ""
    ) -> Dict[str, Any]:
        """发起一次后台 LLM 润色，立刻返回 job_id；前端轮询 shell_llm_job_status。"""
        spec = self._ASYNC_LLM_JOBS.get(str(kind or ""))
        if not spec:
            return {"ok": False, "error": "不支持的后台任务类型"}
        try:
            args = json.loads(payload) if payload else {}
        except (TypeError, ValueError):
            return {"ok": False, "error": "任务参数不是合法 JSON"}
        if not isinstance(args, dict):
            return {"ok": False, "error": "任务参数必须是 JSON 对象"}
        method_name, text_key = spec
        fn = getattr(self, method_name, None)
        if fn is None or not callable(fn):
            return {"ok": False, "error": "任务处理函数不可用"}
        # 2027-01-02 P-03：只把目标方法认识的参数传进去，旧页面多带的键
        # （如实测日志里的 prefs）不再直接抛 TypeError 原文给用户。
        try:
            accepted = {
                name for name, param in inspect.signature(fn).parameters.items()
                if param.kind in (
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.KEYWORD_ONLY,
                )
            }
            unknown = sorted(k for k in args if k not in accepted)
            if unknown:
                _log.warning(
                    "[聊天室][异步LLM] 忽略未知任务参数 kind=%s：%s",
                    kind, "、".join(unknown)[:120],
                )
                args = {k: v for k, v in args.items() if k in accepted}
        except (TypeError, ValueError):
            pass
        job_id = "llmjob_%s_%s" % (int(time.time() * 1000), uuid.uuid4().hex[:8])
        now = time.time()
        with self._llm_jobs_lock:
            # 顺手清掉 10 分钟前的旧任务，避免内存无限增长
            for old_id in list(self._llm_jobs):
                if now - self._llm_jobs[old_id].get("created_at", now) > 600:
                    self._llm_jobs.pop(old_id, None)
            self._llm_jobs[job_id] = {
                "status": "running", "result": None, "error": "", "created_at": now,
            }

        async def _run() -> None:
            try:
                res = await fn(**args)
                result = res if isinstance(res, dict) else {}
                failed = (
                    result.get("ok") is False
                    or result.get("success") is False
                    or not str(result.get(text_key) or "").strip()
                )
                with self._llm_jobs_lock:
                    self._llm_jobs[job_id] = {
                        "status": "failed" if failed else "done",
                        "result": result,
                        "error": str(result.get("error") or "生成失败") if failed else "",
                        "created_at": now,
                    }
            except Exception as exc:  # noqa: BLE001
                err_text = str(exc) or "生成失败"
                if isinstance(exc, TypeError) and "unexpected keyword argument" in err_text:
                    _log.warning("[聊天室][异步LLM] 参数不匹配 kind=%s：%r", kind, exc)
                    err_text = "页面版本过旧，请刷新页面后重试"
                else:
                    _log.warning("[聊天室][异步LLM] 任务失败 kind=%s：%r", kind, exc)
                with self._llm_jobs_lock:
                    self._llm_jobs[job_id] = {
                        "status": "failed", "result": None,
                        "error": err_text, "created_at": now,
                    }

        task = asyncio.create_task(_run(), name="maiknock:llmjob:%s" % job_id)
        self._llm_job_tasks[job_id] = task

        def _on_job_done(t: Any, jid: str = job_id) -> None:
            self._llm_job_tasks.pop(jid, None)
            if not t.cancelled():
                try:
                    t.exception()
                except Exception:  # noqa: BLE001
                    pass

        task.add_done_callback(_on_job_done)
        return {"ok": True, "job_id": job_id}

    async def shell_llm_job_status(self, job_id: str = "") -> Dict[str, Any]:
        """查一次后台 LLM 任务的状态与结果（短响应，必在 10 秒内返回）。"""
        jid = str(job_id or "")
        with self._llm_jobs_lock:
            row = self._llm_jobs.get(jid)
            if row is None:
                return {"ok": False, "error": "没有这个任务（可能已过期或插件重启）"}
            return {
                "ok": True, "status": row["status"],
                "result": row["result"], "error": row["error"],
            }

    async def shell_llm_job_cancel(self, job_id: str = "") -> Dict[str, Any]:
        """取消后台 LLM 润色任务（控制台「提示词优化 / 随机生成提示词」的取消）。

        还在跑就取消 asyncio 任务并把状态标成 ``cancelled``；已结束 / 找不到的
        任务幂等返回 ``ok=True, cancelled=False``（双击取消不报错）。
        """
        jid = str(job_id or "")
        if not jid:
            return {"ok": False, "error": "任务编号为空"}
        task = self._llm_job_tasks.get(jid)
        cancelled = False
        with self._llm_jobs_lock:
            row = self._llm_jobs.get(jid)
            if row is not None and row.get("status") == "running":
                row["status"] = "cancelled"
                row["error"] = "已取消"
        if task is not None and not task.done():
            task.cancel()
            cancelled = True
        return {"ok": True, "cancelled": cancelled}

    async def shell_narrator_optimize(
        self,
        text: str = "",
        style: str = "sfw",
        number: int = 0,
        unit: str = "",
        direction: str = "forward",
        recent: Optional[List[str]] = None,
        characters: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """注入旁白「优化旁白」：调宿主辅助 LLM 按模板润色用户写的旁白。

        纯文本改写：不经过 Bot 对话轮次、不写账本、不动剧情时间；
        结果由前端直接回填到输入框（覆盖原文）。失败返回 ``{ok: False, error}``。
        ``characters`` = 当前聊天流的角色名单（名字+身份），模板据此要求用角色名而非「她/他」。
        """
        from .narrator_optimizer import optimize_narrator

        ok, payload = await optimize_narrator(
            self._plugin, text, style=style, number=number, unit=unit,
            direction=direction, recent=recent or [], characters=characters or [],
        )
        if not ok:
            return {"ok": False, "error": payload}
        return {"ok": True, "text": payload}

    async def shell_role_line_optimize(
        self,
        text: str = "",
        role_name: str = "",
        persona_label: str = "",
        style: str = "sfw",
        scope: str = "",
        recent: Optional[List[str]] = None,
        characters: Optional[List[str]] = None,
        other_lines: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """纯我的角色「精简版替我想」：调宿主辅助 LLM 起草/润色一句台词。

        纯文本改写：不经过 Bot、不写账本、不改时间；小说体格式受
        ``[reply_format].enabled`` 约束（关掉时只输出裸台词）。
        """
        from .role_line_optimizer import optimize_role_line

        novel_style = True
        try:
            raw_cfg = await self._plugin._plugin_config()
            section = raw_cfg.get("reply_format") if isinstance(raw_cfg, dict) else None
            if isinstance(section, dict) and "enabled" in section:
                novel_style = bool(section.get("enabled"))
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][精简替我想] 读取回复格式配置失败，按小说体开启处理：%r", exc)
        ok, payload = await optimize_role_line(
            self._plugin, text, role_name=role_name, persona_label=persona_label,
            style=style, scope=scope, novel_style=novel_style,
            recent=recent or [], characters=characters or [],
            other_lines=other_lines or [],
        )
        if not ok:
            return {"ok": False, "error": payload}
        return {"ok": True, "text": payload, "novel_style": novel_style}

    @staticmethod
    def _split_mk_for_direct(cmd: str, keep_narrative: bool = False) -> Tuple[str, str]:
        """把 build_mk_lines 产出的命令文本拆成 (sub, rest)。

        - keep_narrative=False（默认，群聊）：只留时刻/幅度，丢掉剧情；
          群聊剧情原文由投递链作为旁白消息进流，不重复写 narrative。
        - keep_narrative=True（私聊，2026-12-03 硬隔离）：保留「时刻+剧情」，
          让 apply_timeline_direct 把剧情写进 timeline.narrative，由 hook
          每轮注入 planner/replier（带魔数前缀，Bot 知道是剧情设定）。
          剧情不再以「我的角色发言」进聊天流 ⇒ 杜绝人称视角错乱。
        """
        import re as _re
        body = str(cmd or "").strip()
        if not body.startswith("/mk "):
            return "", ""
        body = body[4:].strip()
        sub, _, tail = body.partition(" ")
        tail = tail.strip()
        if sub == "set":
            m = _re.match(r"^\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?", tail)
            if not m:
                return sub, ""
            token = m.group(0)
            if keep_narrative:
                return sub, f"{token} {tail[m.end():].strip()}".strip()
            return sub, token
        if sub == "back":
            m = _re.match(r"^\d+(?:\.\d+)?[dhms]", tail)
            if not m:
                return sub, ""
            token = m.group(0)
            if keep_narrative:
                return sub, f"{token} {tail[m.end():].strip()}".strip()
            return sub, token
        if sub == "hi":
            return sub, (tail if keep_narrative else "")
        return sub, tail

    @staticmethod
    def _skip_hi_command(has_line_inflight: bool, cmd_sub: str,
                         time_only: bool = False) -> bool:
        """跨 Bot 时光机：这个命令要不要**不投**给目标 Bot。

        ★ 2026-12-06「同一幕只说一句」：本轮排阵已经给该 Bot 排了台词单
        （她会在这轮的正常轮里接话）⇒ 再投一条 "hi" 命令（纯开口）就是
        **同一幕说两遍**，而且第二遍的 reply_target 是**她自己的上一条**
        ⇒「自己回复自己」（实测 2026-12-06 18:52 雏田第一幕）。
        ⇒ 有台词单在途 ⇒ 不投 hi；
          改时间的 add/back/set **照投**（那是跨 Bot 时间同步，不该丢）。

        ★ 2026-12-12 ``time_only``：禁言/傀儡 Bot 只同步时间、不许开口 ⇒
          无条件跳过 hi，但 add/back/set 照投（进房间一律同步剧情时间）。
        """
        sub = str(cmd_sub or "")
        if time_only:
            return sub not in ("set", "back", "add")
        return bool(has_line_inflight) and sub == "hi"

    async def _real_submit_narrator(
        self,
        room_id: str,
        lines: Optional[List[str]] = None,
        number: int = 0,
        unit: str = "",
        anchor_ts: float = 0.0,
        direction: str = "forward",
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """群聊时光机。

        ⚠️ ``images``（2026-12-05）：**旁白带图通道仅预留参数，先不开发** ——
        「时光机的发送图片功能」尚未实现，收下但**不接线**（不会真把图投给 Bot）。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，聊天室暂时不能生成剧情"}
        await self._sync_real_members()
        room = self._room_by_id(room_id)
        if room is None:
            return {"ok": False, "error": f"房间不存在：{room_id}"}
        # ⚠️ **实时名单**（退群后零投递）：同 _real_submit_beat。
        bots = await self._room_bot_members_live(room)
        if not bots:
            return {"ok": False, "error": "这个房间里还没有麦麦 Bot，先加一个"}
        # 2026-12-03 用户定案：命令行入口整体取消（防误操作）。
        #    时光机不再投递命令给 Bot 执行，改成：
        #    ① 直接调插件内部函数改剧情时间（走当前 Bot 的流，账本内只有一个 Bot）
        #    ② 投递给 Bot 的正文换回剧情原文（普通消息，不再带命令前缀）
        #    页面时间线展示、剧情接话机制完全不变。
        texts = narrator.build_narrator_texts(lines, number, unit)
        # 剧情可以空（用户懒得写 ⇒ Bot 自由脑补）⇒ 时间照改
        clean_lines = [str(x).strip() for x in (lines or []) if str(x).strip()]
        if not texts:
            # ★ 2026-12-04：空剧情+选了时间 ⇒ 报时文案当台词投递给 Bot
            #   （群聊旁白身份真实发言 ⇒ Bot 就着它接话；与气泡同一句）。
            #   没选时间才留空占位，与投递条数对齐。
            clock_text = narrator.build_clock_text(number, unit, direction)
            texts = [clock_text] if clock_text else [""]
        # 锚点缺失时**用本房间 Bot 的剧情时间**兜底（绝不用现实时间）。
        # ★ 2026-12-13：老代码 `or time.time()` ⇒ 前端 anchor 没回来时按现实时间
        #   算，会把「back 10 分」算成倒退几小时，把整房历史扫光。群聊各 Bot
        #   时钟同组同步 ⇒ 取房间里第一个 Bot 的时钟当参考。
        anchor = float(anchor_ts or 0.0)
        if anchor <= 0:
            _anchor_bid = str((bots[0] or {}).get("bot_id") or "") if bots else ""
            try:
                anchor = time.time() + float(
                    await self._effective_timeline_offset(_anchor_bid)
                )
            except Exception:  # noqa: BLE001
                anchor = time.time()
        # ★ 2026-12-03：账本气泡专用（带【yyyy/mm/dd hh:mm】前缀，空状态无前缀）。
        #    条数与 texts 严格一致；投递正文仍用 texts（无绝对日期，R6-18）。
        display_texts = narrator.build_display_texts(
            clean_lines, number, unit, anchor, direction
        ) or [""]
        # 仍用 build_mk_lines 复用「前进→set 绝对时刻 / 后退→back / 不选→hi」的换算，
        # 但产出的命令文本只用来解析出 (sub, rest)，不再投递给宿主执行。
        # ★ 2026-12-07（用户拍板「每个 Bot 待遇一样」）：命令里的剧情位**与私聊同源** ——
        #   用户写了剧情就用剧情原文；没写但选了时间 ⇒ 用报时文案（「时间来到2天后」）。
        #   以前这里喂的是 clean_lines（空）⇒ 命令是裸的 ⇒ 跨进程 Bot 拿不到设定卡、
        #   宿主 Bot 的设定卡还被清空（阴阳合同）。
        cmd_lines = clean_lines
        if not cmd_lines:
            _clock_for_cmd = narrator.build_clock_text(number, unit, direction)
            if _clock_for_cmd:
                cmd_lines = [_clock_for_cmd]
        command_texts = narrator.build_mk_lines(cmd_lines, anchor, number, unit, direction)
        # ★ 2026-12-04 恢复跨 Bot 指挥：房间内 bot_id ≠ 当前进程的 Bot，
        #   把 /mktl 命令投递给它们，由各自进程改自己的时间线、自己开口。
        #   （旧版投递 /mk 命令的原路，前缀换成用户手敲不出来的 /mktl。）
        my_bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "")
        other_bots = [
            bot for bot in bots
            if str(bot.get("bot_id") or "") and str(bot.get("bot_id") or "") != my_bot_id
        ]
        # ★ 2026-12-07「设定卡只活一幕」：幕 id 必须在命令之前定好（命令要带它）。
        segment_id = f"seg_{int(time.time() * 1000)}"
        # ★ 2026-12-07：内部命令带上**所属幕 id**（/mktl@<幕id> set …）⇒
        #   接收侧把设定卡绑在这一幕上，翻篇即失效。
        mktl_texts = [
            str(c).replace("/mk ", f"/mktl@{segment_id} ", 1) for c in command_texts
        ]

        # ⚠️ 群聊旁白按房间独立身份（2026-11-27 用户拍板）：每个虚拟群一个账号
        #    ⇒ 麦麦的长期记忆按 person_id 隔离，汤屋/学校的剧情互不串台。
        #    member_id 仍用固定 "narrator"（账本/前端按 kind 认旁白，不靠 member_id 认人）。
        narrator_member = dict(NARRATOR)
        narrator_member["account"] = narrator.narrator_account_for_room(str(room_id))
        room_name = str(room.get("name") or "")
        narrator_member["display_name"] = narrator.narrator_display_for_room(room_name)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        # ⚠️ 旁白平台/账号/昵称按房间生成，不查真名单。它现在被当成「我的角色」
        #    的一句话 ⇒ 必须跟台词走同一套排阵/建轮/投递，才不会again出现「不开阀⇒静默吞掉」。
        lines_for_plan = [
            {
                "member_id": str(narrator_member["member_id"]),
                "display_name": str(narrator_member["display_name"]),
                "text": text,
                "platform": str(narrator_member.get("platform") or DEFAULT_PLATFORM),
                "account": str(narrator_member.get("account") or "g1_narrator"),
            }
            for text in display_texts
        ]
        # ★ 2026-12-03：直调插件内部函数改时间（取代命令投递）。
        #    把 build_mk_lines 产出的命令文本解析成 (sub, rest) 再直调；
        #    目标流 = 该虚拟群的 session_id，与宿主收这条消息时的流一致。
        group_id = str(room.get("group_id") or "") or virtual_group_id(str(room_id))
        target_session = session_id_for_group(group_id)
        # ★ 2026-12-03：记忆副作用（写约定 / 撤回+删摘要）按当前流定位。
        self._tl_active_stream = target_session
        memory_reports: List[Dict[str, Any]] = []
        # ★ 2026-12-04 灰到哪忘到哪：倒车（back）= 被扫幕「灰 N 忘 N」，
        #   0 个被扫幕就啥也别干（只拨表针，静默感知）。发起进程按「每个受影响
        #   Bot 的全部流」统一扫幕（它知道要排除的新旁白段）；/mktl 对方进程的
        #   隐藏左界 B 由接收侧按幕判据自算（指令不带 B，参考时间 + 幕的时间都在）。
        hide_boundary = -1.0
        new_story = 0.0
        delta_sec = narrator.duration_seconds(number, unit)
        is_backward = (
            delta_sec > 0
            and str(direction or "forward").strip().lower() in ("back", "backward", "后退")
        )
        if delta_sec > 0:
            if is_backward:
                new_story = float(anchor) - delta_sec
            else:
                new_story = float(anchor) + delta_sec
        # ★ 2026-12-05 铁律：受影响 Bot = 源房间 Bot ∪ 连坐房间 Bot，**不看宿主**。
        #   旧版这里无条件把当前进程的 Bot 塞进 affected_bids（注释写「它的表针
        #   必动」）⇒ 宿主 Bot 哪怕根本不在这些房间里，也会被扫幕、被拨表针、
        #   被删记忆 —— 就是「拨的是她整个人」被宿主噪音污染的根因。
        #   业务上「页面所属 / 宿主使用中的 Bot」对剧情时间毫无参考意义。
        affected_bids: List[str] = []
        seen_bids = set()
        for _bot in bots:
            _bid = str(_bot.get("bot_id") or "")
            if _bid and _bid not in seen_bids:
                seen_bids.add(_bid)
                affected_bids.append(_bid)
        related_rooms = self._rooms_connected_to(str(room.get("room_id") or ""))
        for linked_room in related_rooms:
            for mid in await self._room_bot_member_ids_live(linked_room):
                member = (self._member_map() or {}).get(mid) or {}
                _bid = str(member.get("bot_id") or "")
                if _bid and _bid not in seen_bids:
                    seen_bids.add(_bid)
                    affected_bids.append(_bid)
        # ★ 宿主 Bot 是否真的受影响（决定本地直调 / 档案写入是否该跑）
        host_affected = bool(my_bot_id) and my_bot_id in seen_bids
        if is_backward and ledger is not None:
            # 改时间前判据要用老偏移（NULL 偏移的幕退回它，前端同款）
            pre_offset = self._timeline_persisted_offset(
            affected_bids[0] if affected_bids else my_bot_id
        )
            for _bid in affected_bids:
                rep = await self._swept_for_bot(
                    ledger, _bid, float(new_story), pre_offset,
                    exclude_segment_id=segment_id,
                )
                memory_reports.append({
                    "sub": "swept_for_bot", "bot_id": _bid, "report": rep,
                })
                if _bid == my_bot_id:
                    _hb = float(rep.get("hide_boundary") or 0.0)
                    hide_boundary = _hb if _hb > 0 else 0.0
            if hide_boundary < 0:
                hide_boundary = 0.0
        elif delta_sec > 0:
            hide_boundary = 0.0
        # 同一时刻写进所有档案（源房间 + 连坐房间），避免秒级校验漂移
        archive_story_ts = 0.0
        plugin = self._plugin
        if plugin is not None and hasattr(plugin, "apply_timeline_direct"):
            for cmd in command_texts:
                # ★ 2026-12-07（用户拍板「每个 Bot 待遇一样」）：本地直调与跨进程命令
                #   **用同一份「时刻+剧情」**（keep_narrative=True）⇒ 宿主这个 Bot 也拿到
                #   设定卡，不再被清空。hi 也要走（它负责把设定卡写进去）。
                sub, rest = self._split_mk_for_direct(cmd, keep_narrative=True)
                if sub not in ("set", "back", "add", "hi"):
                    continue
                # ★ 2026-12-05 铁律：宿主 Bot 不在「源房间 ∪ 连坐房间」里 ⇒
                #   本进程**不许**直调改时间。旧版无条件直调 ⇒ 宿主 Bot 的表针
                #   每次都被拨（真正根因：这段不看 affected_bids）。
                #   ⚠️ 这里只是「本进程代劳自己的 Bot」（省一趟 RPC），口径与命令完全一致；
                #   记忆层不受它影响（那是对**房间里每个 Bot** 的，与宿主无关）。
                if host_affected:
                    try:
                        # ★ 2026-12-13 统一口径：本进程也只改 tl_self，不写
                        #   共享时钟；末尾由当前线程一次校准所有受影响 Bot。
                        await plugin.apply_timeline_direct(
                            sub, rest, target_session, narrator_member["account"],
                            hide_boundary if sub in ("back", "set") else -1.0,
                            segment_id, skip_clock_write=True,
                        )
                    except Exception as exc:  # noqa: BLE001
                        _log.warning("[聊天室] 时光机直调改时间失败（%s）：%r", sub, exc)
                else:
                    _log.info(
                        "[聊天室] 群聊时光机：宿主 Bot %s 不在源房间/连坐房间，"
                        "本进程不直调改时间（不拨宿主表针）", (my_bot_id or "?")[:12],
                    )
                # ★ 记忆层：add/set 写剧情设定；back 的「灰 + 忘」已在
                #   _swept_for_bot 里按被扫幕干完（灰到哪忘到哪），这里不重复。
                if sub == "back":
                    continue
                # ★ 2026-12-07（用户拍板「每个 Bot 待遇一样」）：记忆约定**写给源房间
                #   每一个 Bot**（以前只写给宿主 Bot）。剧情原文与设定卡同源（cmd_lines），
                #   保证「设定卡」与「长期记忆」两处口径一致。
                narrative = "\n".join(cmd_lines)
                target_ts = self._timeline_target_ts(sub, rest)
                for bot in bots:
                    bid = str(bot.get("bot_id") or "")
                    if not bid:
                        continue
                    report = await self._timeline_memory_apply(
                        sub, narrative, target_ts, bot_id=bid,
                        old_story_now=float(anchor),
                    )
                    memory_reports.append({"sub": sub, "bot_id": bid, **report})
            # ★ 2026-12-04：群聊时间变更后，把剧情时间写进房间内所有 Bot 的档案。
            #   连坐房间也要写**同一个浮点值**：档案校验精确到秒，隔几秒各读一次
            #   本地 story_now 会把本来同步的 Bot 判成「时间不同」。
            # ★ 2026-12-05：只有宿主 Bot 真的在受影响集合里，本进程的时间线才
            #   是「本次变更后的时间」；否则它读到的是宿主自己的旧时间，写进
            #   房间内所有 Bot 的档案就是污染 ⇒ 宿主不受影响时一律不写。
            if host_affected:
                try:
                    local_state = plugin._load_timeline(target_session)
                    archive_story_ts = float(
                        local_state.story_now(time.time())
                    ) if local_state is not None else 0.0
                except Exception:  # noqa: BLE001
                    archive_story_ts = 0.0
                self._write_bot_timeline_archive(
                    [str(bot.get("member_id") or "") for bot in bots],
                    target_session, story_ts=archive_story_ts,
                )
            else:
                _log.info(
                    "[聊天室] 群聊时光机：宿主 Bot 不在源房间/连坐房间，"
                    "跳过本进程时间档案写入（不让宿主时间污染房间内 Bot）",
                )
        else:
            _log.warning("[聊天室] 插件无 apply_timeline_direct，时光机时间变更未生效")
        try:
            result = await self._plan_and_enqueue_real(
                ledger=ledger,
                room=room,
                segment_id=segment_id,
                stamp=stamp,
                lines=lines_for_plan,
                bots=bots,
                member_wave_source=[str(bot.get("member_id") or "") for bot in bots],
                # 旁白没有「勾选谁接话」的入口 ⇒ 恒空 ⇒ 默认语义
                named_in_room=[],
                segment_kind="plot",
                message_kind="narrator",
                use_mention=False,
                # ★ 投递正文 = 剧情原文（普通消息），不再是命令。
                #   时间变更已由上面 apply_timeline_direct 直调完成并触发开口；
                #   这条普通消息作为 Planner 的 reply_target，让 Bot 就着剧情接话。
                deliver_texts=texts,
                story_offset_sec=self._story_offset_for_timemachine(
                    anchor, number, unit, direction
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"写旁白投递失败：{exc}"}
        # ★ 2026-12-04 跨 Bot 指挥：房间内 bot_id ≠ 当前进程的 Bot，
        #   把 /mktl 命令投递给它们各自执行（改自己的时间线、自己开口）。
        #   当前 Bot 已由上面的 apply_timeline_direct 直调改过，不重复投。
        #   命令执行方会自己投中性种子当 reply_target，这里只投命令本体。
        # ⚠️ **禁言的 Bot 不许被时光机点名开口**（按**源房间**口径）。
        # ★ 2026-12-12 修「傀儡/禁言 Bot 剧情时间脱节」：
        #   原版把这两类 Bot 从 other_bots **整只剔除** —— 连 add/back/set
        #   时间同步命令一起丢了 ⇒ 它们记忆写了设定、剧情时刻却停在原地，
        #   与房间其他 Bot 脱节（而「回到此处」不过滤，两操作效果不一致）。
        #   正确做法（用户铁律：进房间的 Bot 一律同步时间）：
        #     · 开口（hi）：照旧禁止 —— 发言权归用户/禁言。
        #     · 时间（set/back/add）：**必须照投** —— 与房间其他 Bot 对齐。
        #   所以这里不丢弃、只把它们挪进 time_only_bots，投递循环里
        #   用 _skip_hi_command 的 mute 判据只拦 hi、放行时间命令。
        muted_src = await self._muted_member_ids(str(room.get("room_id") or ""))
        puppet_src = await self._puppet_member_ids()
        no_speak_mids = set(muted_src or set()) | set(puppet_src or set())
        time_only_bots: List[Dict[str, Any]] = []
        if no_speak_mids:
            kept = []
            for bot in (other_bots or []):
                if str(bot.get("member_id") or "") in no_speak_mids:
                    time_only_bots.append(bot)
                else:
                    kept.append(bot)
            other_bots = kept
            if time_only_bots:
                _log.info(
                    "[聊天室] 群聊时光机：%d 个禁言/傀儡 Bot 只同步剧情时间、不点名开口",
                    len(time_only_bots),
                )
        if (other_bots or time_only_bots) and mktl_texts:
            # ★ 2026-12-12：禁言/傀儡 Bot 也进投递循环，但只收时间命令、不收 hi。
            time_only_bids = {
                str(b.get("bot_id") or "") for b in time_only_bots
                if str(b.get("bot_id") or "")
            }
            # ★ 2026-12-12 统一集合口径：当前房所有 Bot（含傀儡/禁言）构造成一个
            #   **去重**的 bot 集合再投递。傀儡 Bot 的 kind 仍是 bot ⇒ 本就在集合里，
            #   绝不因为它「能当我的角色发言」就从改时间集合里剔除。
            _cross_seen: set = set()
            cross_targets: List[Dict[str, Any]] = []
            for bot in list(other_bots or []) + list(time_only_bots or []):
                bid = str(bot.get("bot_id") or "")
                if bid and bid in _cross_seen:
                    continue
                if bid:
                    _cross_seen.add(bid)
                cross_targets.append(bot)
            # ★ 2026-12-06「同一幕只说一句」（实测 bug 修复）：
            #   群聊时光机同一幕里，本 Bot 的台词单（排阵产出，turn_id 非空）
            #   已经让她在正常轮里接话；跨 Bot 的 "hi" 命令又触发一次主动开口
            #   ⇒ **同一幕说两遍**，而且第二遍的 reply_target 是**她自己的上一条**
            #   ⇒「自己回复自己」（实测 2026-12-06 18:52 雏田第一幕）。
            #   ⇒ 本轮已有台词单的 Bot **不投 "hi" 命令**；
            #     改时间的 add/back/set 照投（那是跨 Bot 时间同步，不该丢）。
            cmd_subs = [self._split_mk_for_direct(c)[0] for c in command_texts]
            hi_idx = {i for i, s in enumerate(cmd_subs) if s == "hi"}
            skip_hi_bots: Set[str] = set()
            if hi_idx:
                for bot in other_bots:
                    bid = str(bot.get("bot_id") or "")
                    if not bid:
                        continue
                    try:
                        has_line = bool(await ledger.run(
                            ledger.bot_inflight_line_in_room,
                            bid, str(room.get("room_id") or ""),
                        ))
                    except Exception as exc:  # noqa: BLE001
                        _log.warning("[聊天室] 查台词单在途失败（Bot %s）：%r", bid[:12], exc)
                        has_line = False
                    if has_line:
                        skip_hi_bots.add(bid)
                if skip_hi_bots:
                    _log.info(
                        "[聊天室] 群聊时光机：本轮已有台词单 ⇒ 不再投 hi 命令给 %d 个 Bot"
                        "（同一幕只说一句，避免自己回复自己）",
                        len(skip_hi_bots),
                    )

            def _do_cross() -> int:
                seq = ledger.next_delivery_seq()
                for bot in cross_targets:
                    bid = str(bot.get("bot_id") or "")
                    for idx, cmd_text in enumerate(mktl_texts):
                        if self._skip_hi_command(
                            bid in skip_hi_bots, cmd_subs[idx],
                            time_only=(bid in time_only_bids),
                        ):
                            continue
                        ledger.enqueue_delivery(
                            delivery_id=f"{segment_id}_xmktl{seq}",
                            target_bot_id=bid,
                            content=cmd_text,
                            room_id=str(room["room_id"]),
                            segment_id=segment_id,
                            sender_member_id=str(narrator_member["member_id"]),
                            sender_platform=str(narrator_member.get("platform") or DEFAULT_PLATFORM),
                            sender_account=str(narrator_member.get("account") or "g1_narrator"),
                            sender_nickname=str(narrator_member.get("display_name") or ""),
                            group_id=group_id,
                            group_name=room_name,
                            seq=seq,
                            turn_id="",
                            wave=0,
                        )
                        seq += 1
                return seq
            try:
                await ledger.run(_do_cross)
            except Exception as exc:  # noqa: BLE001
                _log.warning("[聊天室] 群聊时光机跨 Bot 投递失败：%r", exc)

        # ★ 2026-12-04 群聊「连坐」（取交集）。与源房间共有 Bot 的所有房间：
        #   剧情时间同幅度跟着变，但**不投旁白段、不建轮、不触发开口** ——
        #   里面的 Bot 只是「默默感知」（知道过了 3 天就好，千万别说话）。
        #   实现：/mktl 只带时间参数、去掉剧情正文 ⇒ 对方 _cmd_timeline 的
        #   _apply 没有 prompt，改完时间就返回，既不写 narrative 也不主动开口。
        #   back 另按源房间同一落盘边界把连通房间的旧幕一起置灰。
        related_rooms = self._rooms_connected_to(str(room.get("room_id") or ""))
        if related_rooms:
            silent_pairs: List[Tuple[str, str]] = []
            for cmd in command_texts:
                sub, rest = self._split_mk_for_direct(cmd, keep_narrative=False)
                if sub in ("set", "back", "add") and rest:
                    silent_pairs.append((sub, rest))
            # 已拨过表针的 Bot 不再重复拨：源房间所有 Bot（上面本地直调已拨过
            # 源房间里的本进程 Bot；跨 Bot 的由 /mktl 投递拨）。
            # ★ 2026-12-05：不再无条件把宿主 Bot 加进 handled —— 宿主不在源房间
            #   时它**没被拨过**，若它出现在连坐房间里，必须照常投 /mktl。
            handled = {
                str(b.get("bot_id") or "") for b in bots if str(b.get("bot_id") or "")
            }
            linked_deliveries: List[Dict[str, Any]] = []
            linked_segment = f"{segment_id}_link"
            for linked_room in related_rooms:
                linked_id = str(linked_room.get("room_id") or "")
                linked_gid = str(linked_room.get("group_id") or "") or virtual_group_id(linked_id)
                linked_name = str(linked_room.get("name") or "")
                for mid in await self._room_bot_member_ids_live(linked_room):
                    member = (self._member_map() or {}).get(mid) or {}
                    bid = str(member.get("bot_id") or "")
                    if not bid or bid in handled:
                        continue
                    handled.add(bid)
                    for sub, rest in silent_pairs:
                        linked_deliveries.append({
                            "target_bot_id": bid,
                            "content": f"/mktl {sub} {rest}",
                            "room_id": linked_id,
                            "group_id": linked_gid,
                            "group_name": linked_name,
                        })
                # 档案同步：业务上连通房间与源房间时间必须相等 —— 用同一个
                # 浮点值，不能用「各读一次本地 story_now」（隔几秒就误判不同）。
                # ★ 2026-12-05：宿主 Bot 不在受影响集合里时 archive_story_ts=0，
                #   而 _write_bot_timeline_archive 收到 0 会**回退读本进程时间线**
                #   ⇒ 宿主自己的旧时间被写进连坐房间所有 Bot 的档案（污染）。
                #   ⇒ 必须关掉本地回退，宁可不写也不能拿宿主时间顶替。
                if archive_story_ts > 0:
                    self._write_bot_timeline_archive(
                        await self._room_bot_member_ids_live(linked_room),
                        session_id_for_group(linked_gid),
                        story_ts=archive_story_ts,
                    )
                else:
                    _log.info(
                        "[聊天室] 群聊时光机：宿主 Bot 不在受影响集合，"
                        "跳过连坐房间 %s 的时间档案写入（不让宿主时间污染）",
                        linked_id[:12],
                    )
                # ★ 2026-12-04 灰到哪忘到哪：连通房间的「灰 + 忘」已由上面的
                #   _swept_for_bot 按受影响 Bot 的全部流统一干完（含本房间），
                #   这里只剩静默 /mktl 投递 + 档案同步，不再逐房间重复扫幕。

            if linked_deliveries:
                def _do_linked() -> int:
                    seq = ledger.next_delivery_seq()
                    queued = 0
                    for item in linked_deliveries:
                        ledger.enqueue_delivery(
                            delivery_id=f"{linked_segment}_mktl{seq}",
                            target_bot_id=str(item["target_bot_id"]),
                            content=str(item["content"]),
                            room_id=str(item["room_id"]),
                            segment_id=linked_segment,
                            # 系统身份：命令是连坐同步，不伪装成旁白/用户发言
                            sender_member_id=str(NARRATOR["member_id"]),
                            sender_platform=str(NARRATOR.get("platform") or DEFAULT_PLATFORM),
                            sender_account="g1_narrator",
                            sender_nickname=str(NARRATOR.get("display_name") or "时光机同步"),
                            group_id=str(item["group_id"]),
                            group_name=str(item["group_name"]),
                            seq=seq,
                            turn_id="",
                            wave=0,
                        )
                        seq += 1
                        queued += 1
                    return queued

                try:
                    linked_queued = await ledger.run(_do_linked)
                    _log.info(
                        "[聊天室] 时光机连坐：%d 个连通房间，静默投递 %d 条（无旁白/无开口）",
                        len(related_rooms), linked_queued,
                    )
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室] 时光机连坐投递失败：%r", exc)
        # ★ 2026-12-13 统一口径（与私聊注入旁白同一原则）：所有 Bot 只改
        #   各自 tl_self；共享时钟由当前线程用同一个 now 一次校准到 new_story。
        #   集合 = 源房间 ∪ 连坐房间的全部 Bot（affected_bids 已去重）。
        #   不选时间（delta_sec=0 ⇒ 纯 hi 旁白）时不拨表针，跳过。
        if delta_sec > 0 and new_story > 0:
            clock_report = await self._calibrate_shared_clock(
                ledger, affected_bids, new_story, "群聊注入旁白"
            )
            result["clock_calibration"] = clock_report
        result["texts"] = texts
        result["bots"] = [str(bot.get("display_name") or "") for bot in bots]
        result["memory"] = memory_reports
        return result

    # ── 替我想（2026-12-13）：傀儡想话阶段 ──────────────────────────────
    def _puppet_think_flow_key(self, scope: str, room_id: str, peer_member_id: str, my_member_id: str) -> str:
        """想话任务在账本里的聊天流 key，与投递/在途判据同口径。"""
        sc = str(scope or "").strip()
        if sc == "private" or str(room_id or "").startswith("private_"):
            return str(room_id or ("private_%s_%s" % (peer_member_id, my_member_id)))
        return str(room_id or "")

    async def shell_puppet_think(
        self, scope: str = "", room_id: str = "", peer_member_id: str = "",
        my_member_id: str = "", intent: str = "", segment_id: str = "",
        want_image: bool = False, other_lines: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """发起「替我想」：校验双向互斥 + 目标确是傀儡，写一条任务行，立刻返回。

        ③ 不阻塞等结果：前端拿 request_id 去轮询 status。
        ④ 在途校验复用现有账本在途单判据（_inflight_turns_by_flow / 在途想话行）。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本未就绪"}
        sc = str(scope or "").strip() or ("private" if str(room_id or "").startswith("private_") else "room")
        rid = self._puppet_think_flow_key(sc, room_id, peer_member_id, my_member_id)
        mine = str(my_member_id or "")

        # 目标必须是傀儡 Bot（发言权归用户的那只）
        member = self._member_map().get(mine) or {}
        if not is_puppet_member(member):
            return {"ok": False, "error": "当前角色不是傀儡 Bot，不能替它想话"}
        bid = str(member.get("bot_id") or "")
        if not bid:
            return {"ok": False, "error": "这个傀儡 Bot 还没有可识别的 bot_id"}

        # 双向互斥之一：该流正在接话（在途轮）⇒ 拒绝发起
        try:
            inflight = await self._inflight_turns_by_flow(strict=True) or []
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][替我想] 在途轮次确认失败，已拒绝发起：%r", exc)
            return {"ok": False, "error": f"暂时无法确认是否有在途回复，请稍后重试：{exc}"}
        if any(str(x.get("room_id") or "") == rid for x in inflight):
            return {"ok": False, "error": "这一轮还在等回复，等它结束再替我想"}

        # 超时清理（防僵死行卡住后续发送），再写任务
        # 2026-12-28：标签式消息窗口里，其他标签已写好的台词（每个标签=一个角色）。
        #   它们将被标成「角色名：内容」交给模型当「别人说的话」参考，
        #   不是当前傀儡自己的想法草稿。上限/字数在这里收口，防止撑爆任务行。
        _others = [
            str(x).strip()[:1000]
            for x in (other_lines or [])
            if isinstance(x, str) and str(x).strip()
        ][:20]
        _others_json = json.dumps(_others, ensure_ascii=False) if _others else ""
        try:
            await self._alwrite(ledger.expire_stale_puppet_think, 300.0)
            request_id = "pthink_%s_%s" % (int(time.time() * 1000), format(random.getrandbits(32), "08x"))
            await self._alwrite(
                ledger.create_puppet_think_task,
                request_id, bid, sc, rid, str(peer_member_id or ""), mine,
                str(segment_id or ""), str(intent or ""), bool(want_image),
                _others_json,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "发起想话失败：%s" % exc}
        return {"ok": True, "request_id": request_id, "bot_id": bid}

    async def shell_puppet_think_status(self, request_id: str = "") -> Dict[str, Any]:
        """查一条想话任务的状态与文本。"""
        ledger = self._ledger()
        if ledger is None or not request_id:
            return {"ok": False, "error": "查询参数不完整"}
        try:
            row = await self._alread(ledger.get_puppet_think_task, request_id)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "查询想话状态失败：%s" % exc}
        if row is None:
            return {"ok": False, "error": "没有这条想话任务"}
        _status = str(row.get("status") or "")
        out: Dict[str, Any] = {
            "ok": True,
            "status": _status,
            "text": str(row.get("text") or ""),
            "error": str(row.get("error") or ""),
        }
        image_history_id = str(row.get("image_history_id") or "") if _status == "done" else ""
        if image_history_id:
            image_item = await self.shell_puppet_image_info(image_history_id)
            if image_item.get("ok"):
                out["image_history_id"] = image_history_id
                out["image_ref"] = "art-history:" + image_history_id
                out["image_chunks"] = image_item["chunks"]
                out["image_mime"] = image_item["mime"]
        return out

    async def shell_puppet_image_info(self, image_history_id: str) -> Dict[str, Any]:
        """读取替我想配图的绘图历史元数据（分片数与 mime）。

        ★ 2026-12-23 修复：聊天室 2026-12-20 已内置生图，历史账本就在本插件内；
        旧实现仍在调外部 API「1021143806.mais_art_journal.trial_history_item」
        （绘卷独立插件的名字，合并后早已不存在）⇒ 静默失败 ⇒ status 不带
        image_ref ⇒ 图已生成（ComfyUI/控制台生图记录都看得到）却挂不进消息窗
        附件区。改为本地账本优先，旧外部 API 仅作兼容回退。
        """
        job_id = str(image_history_id or "").strip()
        if not job_id:
            return {"ok": False, "error": "绘图历史图片编号为空"}
        try:
            local = self._imagegen()
            # 2026-12-25：未发送的替我想配图优先从草稿暂存读取（不在正式历史里）
            draft_info = await asyncio.to_thread(local.trial_draft_image_info, job_id)
            if draft_info and int(draft_info.get("size") or 0) > 0:
                size = int(draft_info["size"])
                chunk_bytes = CHUNK_SIZE // 4 * 3
                return {
                    "ok": True,
                    "chunks": max(1, math.ceil(size / chunk_bytes)),
                    "mime": str(draft_info.get("mime") or "image/png"),
                }
            meta = await asyncio.to_thread(local.trial_history_item, job_id)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室] 本地读取生图历史元数据失败：%r", exc)
            meta = None
        item = meta.get("item") if isinstance(meta, dict) and meta.get("success") else None
        if isinstance(item, dict):
            size = int(item.get("image_size") or 0)
            mime = str(item.get("image_mime") or "image/png")
            if size > 0:
                chunk_bytes = CHUNK_SIZE // 4 * 3
                return {
                    "ok": True,
                    "chunks": max(1, math.ceil(size / chunk_bytes)),
                    "mime": mime,
                }
        ctx = getattr(self._plugin, "ctx", None)
        if ctx is None:
            return {"ok": False, "error": "绘图插件不可用"}
        try:
            result = await ctx.call_capability(
                "api.call", timeout_ms=10000,
                api_name="1021143806.mais_art_journal.trial_history_item", version="1",
                args={"job_id": job_id},
            )
        except Exception as exc:
            _log.warning("[聊天室] 读取绘图历史图片元数据失败：%r", exc)
            return {"ok": False, "error": "无法读取绘图历史图片"}
        payload = _unwrap_api_payload(result)
        if isinstance(payload, dict) and isinstance(payload.get("item"), dict):
            payload = payload["item"]
        if not isinstance(payload, dict) or not payload.get("image_size"):
            return {"ok": False, "error": "绘图历史图片不存在"}
        size = int(payload["image_size"])
        return {
            "ok": True,
            "chunks": max(1, math.ceil(size / (CHUNK_SIZE // 4 * 3))),
            "mime": str(payload.get("image_mime") or "image/png"),
        }

    async def shell_puppet_image_chunk(self, image_history_id: str, index: int = 0) -> Dict[str, Any]:
        job_id = str(image_history_id or "").strip()
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            return {"ok": False, "error": "图片分片编号无效"}
        info = await self.shell_puppet_image_info(job_id)
        if not info.get("ok"):
            return info
        # 本地历史账本优先（与 shell_puppet_image_info 同口径），旧外部 API 回退
        try:
            local = self._imagegen()
            # 未发送草稿优先从草稿暂存读分片
            draft_b64 = await asyncio.to_thread(local.trial_draft_image_chunk, job_id, index)
            if draft_b64 is not None:
                data = draft_b64
                if index == 0:
                    data = f"data:{info['mime']};base64," + data
                return {"ok": True, "data": data, "chunks": info["chunks"]}
            part = await asyncio.to_thread(local.trial_history_result, job_id, index)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室] 本地分片读取生图历史失败：%r", exc)
            part = None
        if isinstance(part, dict) and part.get("success"):
            data = str(part.get("data") or "")
            if not data:
                return {"ok": False, "error": "绘图历史图片分片为空"}
            if index == 0:
                data = f"data:{info['mime']};base64," + data
            return {"ok": True, "data": data, "chunks": info["chunks"]}
        ctx = getattr(self._plugin, "ctx", None)
        if ctx is None:
            return {"ok": False, "error": "绘图插件不可用"}
        try:
            result = await ctx.call_capability(
                "api.call", timeout_ms=10000,
                api_name="1021143806.mais_art_journal.trial_history_result", version="1",
                args={"job_id": job_id, "index": index},
            )
        except Exception as exc:
            _log.warning("[聊天室] 分片读取绘图历史图片失败：%r", exc)
            return {"ok": False, "error": "无法读取绘图历史图片"}
        payload = _unwrap_api_payload(result)
        if not isinstance(payload, dict) or not payload.get("success"):
            return {"ok": False, "error": str(payload.get("error") or "无法读取绘图历史图片") if isinstance(payload, dict) else "无法读取绘图历史图片"}
        data = str(payload.get("data") or "")
        if not data:
            return {"ok": False, "error": "绘图历史图片分片为空"}
        if index == 0:
            data = f"data:{info['mime']};base64," + data
        return {"ok": True, "data": data, "chunks": info["chunks"]}

    async def shell_puppet_think_cancel(self, request_id: str = "") -> Dict[str, Any]:
        """取消一条想话任务（作废任务行；前端 token 是第二道保险）。"""
        ledger = self._ledger()
        if ledger is None or not request_id:
            return {"ok": False, "error": "取消参数不完整"}
        try:
            changed = await self._alwrite(ledger.cancel_puppet_think_task, request_id)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][想话] 取消任务写账本失败：%r", exc)
            return {"ok": False, "error": "取消想话失败：%s" % exc}
        return {"ok": True, "cancelled": bool(changed)}

    async def generate_puppet_think(self, task: Dict[str, Any]) -> str:
        """**在傀儡自己的进程里**执行：只读检索她的记忆 + 拼当前幕材料 + 生成台词。

        ⚠️ 由 plugin 经 worker 回调调用（她有自己的 ctx ⇒ 用她的人设/表达/记忆）。
        严格只读：不 send、不写 segment/message/delivery、不写记忆。
        """
        plugin = self._plugin
        ctx = getattr(plugin, "ctx", None)
        if ctx is None:
            raise RuntimeError("插件 ctx 未就绪")

        room_id = str(task.get("room_id") or "")
        scope = str(task.get("scope") or "")
        peer = str(task.get("peer_member_id") or "")
        mine = str(task.get("my_member_id") or "")
        intent = str(task.get("intent") or "")
        seg = str(task.get("segment_id") or "")

        # 1) 宿主 stream_id —— **必须落在本 Bot 自己宿主里那条真会话上**
        #    （2026-12-15 实机纠偏）：
        #    - 群聊：虚拟群 → session_id_for_group（各 Bot 同一个群 hash，不变）；
        #    - 私聊：宿主的私聊流是**按信封里的对端 user_id 算**的
        #      md5("{platform}_{对方账号}_private")（gateway.build_envelope →
        #      宿主 bot.py）。傀儡 Bot 自己的宿主里，她和对方 Bot 的对话落在
        #      **对方账号**那条流（对端成员 account = bot.<对方 bot_id>，回投单
        #      collector._queue_back_for_puppet 就是拿这个 account 投进来的）⇒
        #      伊伊宿主里的「尔尔的私聊」。
        #      ⚠️ 旧代码按**我方角色账号**算（_stream_session_id 的口径）——那是
        #      **对方宿主**里同一对私聊流的 session_id（在对方那边 user_id 才是我方）。
        #      在傀儡自己的宿主里它是一条不存在的流，旧代码还拿它去
        #      chat.open_session 补建 ⇒ 多出一条「用户bot.<自己 bot_id>」空流；
        #      首轮 reply.generate 落在这条刚建的新流上还会失败（第一次点「替我想」
        #      没生效），第二次才把台词写进那条错流。⇒ 现在只认对端账号那条真流，
        #      绝不再用我方账号建流。
        scope_s = str(scope or "").strip()
        if scope_s == "private":
            pool = self._member_map() or {}
            peer_member = pool.get(str(peer or "")) or {}
            peer_account = str(peer_member.get("account") or "").strip()
            if not peer_account and str(peer_member.get("bot_id") or ""):
                # 账本老行可能没填 account：按成员同步口径 bot.<bot_id> 兜底
                peer_account = "bot.%s" % str(peer_member.get("bot_id") or "")
            if not peer_account:
                raise RuntimeError("认不出这条私聊流对端 Bot 的账号")
            peer_platform = str(peer_member.get("platform") or DEFAULT_PLATFORM)
            stream_id = session_id_for_private(peer_account, peer_platform)
            open_args: Dict[str, Any] = {
                "platform": peer_platform,
                "chat_type": "private",
                "user_id": peer_account,
            }
        else:
            stream_id = session_id_for_group(virtual_group_id(room_id))
            open_args = {
                "platform": DEFAULT_PLATFORM,
                "chat_type": "group",
                "group_id": virtual_group_id(room_id),
            }

        # ★ 2026-12-23（用户拍板）：傀儡 Bot 的生图失败/模型配置错误走**顶部通知栏**，
        #   不能再只写日志静默（傀儡没有自己的回复气泡可挂提示 ⇒ 写共享账本 media_notice，
        #   页面轮询后显示在对应聊天窗口顶部；文案分类见 medianotice）。
        async def _push_puppet_image_notice(raw: str) -> None:
            try:
                push = getattr(plugin, "_chatroom_push_media_notice", None)
                if callable(push):
                    await push(
                        str(raw or "").strip() or "生图失败（未返回原因）",
                        session_id=str(stream_id or ""),
                        scope="private" if scope_s == "private" else "room",
                    )
            except Exception as exc:  # noqa: BLE001
                _log.warning("[替我想] 写顶部生图提示失败：%r", exc)

        # 1b) 确认宿主会话存在（幂等）：maisaka.reply.generate 要求流已建。
        #    ⚠️ 只确认**上面那条真流**（私聊 = 对端账号流；群聊 = 虚拟群流）。
        #    这条流在傀儡 Bot 转傀儡时已由 ensure_host_chat_streams 的
        #    「傀儡逆向建正常 Bot 私聊流」清单提前建好并预热（_stream_targets）；
        #    这里只是幂等兜底：已存在时宿主返回 created=false，无副作用；
        #    绝不拿我方账号补建（那正是多余流「用户bot.<自己>」的来源）。
        try:
            await ctx.call_capability(
                "chat.open_session", timeout_ms=15000, **open_args
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("[替我想] 确认宿主会话失败（继续尝试生成）：%r", exc)

        # 2) 当前幕对话拼 reference（只读账本）
        parts: List[str] = []
        try:
            ledger = self._ledger()
            timeline = await self._alread(ledger.list_timeline, room_id) if ledger else []
            cur = None
            for seg_row in timeline or []:
                if seg and str(seg_row.get("segment_id") or "") == seg:
                    cur = seg_row
                    break
            if cur is None:
                for seg_row in reversed(timeline or []):
                    if not seg_row.get("voided"):
                        cur = seg_row
                        break
            for m in (cur or {}).get("messages", []) or []:
                who = str(m.get("speaker_name") or "")
                txt = str(m.get("content") or "").strip()
                if txt:
                    parts.append(("%s：" % who if who else "") + txt)
        except Exception as exc:  # noqa: BLE001
            _log.warning("[替我想] 读当前幕材料失败：%r", exc)

        # 3) 只读检索她自己的记忆（失败不致命）
        try:
            search_query = (intent or "".join(parts)[:200] or "最近的剧情与人物关系").strip()
            mem = await ctx.call_capability(
                "knowledge.search", timeout_ms=20000, query=search_query, limit=5
            )
            if isinstance(mem, dict) and mem.get("success") and mem.get("content"):
                parts.append("[她的记忆] " + str(mem.get("content")))
        except Exception as exc:  # noqa: BLE001
            _log.warning("[替我想] 记忆检索失败（不影响生成）：%r", exc)

        # 2026-12-15 用户纠偏「参考视角」：输入框里用户先写的字是**傀儡自己
        #   的大概想法**（第一人称「我」= 傀儡本人），不是「用户替对方讲的话」。
        #   旧措辞「用户想表达的方向：我有点晕」会被模型当成对方说的话 ⇒
        #   写成「你还好吗？是不是低血糖…」（把「我」理解成对面在晕）。
        #   ⇒ 明确标注：这是她自己脑子里的想法草稿，保持第一人称展开成她的台词。
        my_member = (self._member_map() or {}).get(str(mine or "")) or {}
        my_name = str(my_member.get("display_name") or "").strip() or "她"
        # 2026-12-28：其他消息标签已写好的台词（标签式多角色窗口）。
        #   必须与「她的想法草稿」分开标注：这些是别人（如父女/群员）说的内容，
        #   不是她自己脑子里的第一人称草稿，否则模型会把「我」认错人。
        other_raw = task.get("other_lines") or ""
        other_lines: List[str] = []
        if isinstance(other_raw, str) and other_raw.strip():
            try:
                _parsed_other = json.loads(other_raw)
                if isinstance(_parsed_other, list):
                    other_lines = [str(x).strip() for x in _parsed_other if str(x).strip()]
            except Exception:  # noqa: BLE001
                other_lines = []
        elif isinstance(other_raw, list):
            other_lines = [str(x).strip() for x in other_raw if str(x).strip()]
        body = "\n".join(parts)
        ref_parts: List[str] = []
        if body.strip():
            ref_parts.append("当前这一幕的对话：\n" + body)
        if other_lines:
            who = "、".join(
                dict.fromkeys(line.split("：", 1)[0].strip() for line in other_lines if "：" in line)
            ) or "其他角色"
            ref_parts.append(
                "同一幕里其他角色已经写好、马上要说的话（每行是「角色名：内容」；"
                "这些是%s说的话，不是%s自己的想法草稿，也不是已经发生过的历史；"
                "%s可以顺着这些话自然接一句，但不要替他们说话、不要照抄）：\n%s"
                % (who, my_name, my_name, "\n".join(other_lines))
            )
        if intent:
            ref_parts.append(
                "她的想法草稿（第一人称「我」就是%s本人，不是对方/别人说的话，"
                "也不是要她回答的提问；请以%s自己的口吻、保持第一人称，"
                "把下面的意思自然展开成%s要说的一句台词）：%s"
                % (my_name, my_name, my_name, intent)
            )
        reference = "\n\n".join(ref_parts)
        if not reference.strip():
            reference = "（这段对话还没有台词，按她的人设即兴想一句）"

        # 4) 生成：只出台词正文
        format_instruction = (
            "只输出一句台词正文：不要引号、不要旁白、不要动作描写括号、不要前缀。"
        )
        if intent:
            format_instruction += (
                "注意：上面的「她的想法草稿」是%s自己心里的想法（草稿里的「我」= %s本人），"
                "要写成%s自己说出口的台词，绝不能理解成对方说的话或对别人那句话的回应。"
                % (my_name, my_name, my_name)
            )
        # 2026-12-25：18禁总阀波及「替我想」台词生成（生图提示词另有独立开关，不受影响）。
        if master_nsfw_enabled(self._ledger()):
            format_instruction += "\n" + MASTER_NSFW_SENTENCE
        # ⚠️ 2026-12-15 实机：组件调用**默认超时只有 30 秒** ⇒ 宿主直接抛
        #    「[E_TIMEOUT] 请求 cap.call 超时（30000ms）」，LLM 还没想完就被掐掉。
        #    这里显式拉长（150 秒 > 正常生成耗时，又小于前端 180 秒兜底，超时
        #    能把原因写回任务行给页面看到）。流号已经是真流后上下文更完整，
        #    生成耗时也更长，必须给足。
        res = await ctx.call_capability(
            "maisaka.reply.generate",
            timeout_ms=150000,
            stream_id=stream_id,
            reference=reference[:500000],
            format_instruction=format_instruction,
        )
        if not isinstance(res, dict) or not res.get("success"):
            err = str((res.get("error") if isinstance(res, dict) else "") or "生成失败")
            if "空文本" in err or "空响应" in err:
                err = "模型把输出额度全花在思考上了，台词没写完整，再点一次「替我想」试试"
            raise RuntimeError(err)
        text = str(res.get("text") or "").strip()
        if not text:
            raise RuntimeError("模型把输出额度全花在思考上了，台词没写完整，再点一次「替我想」试试")

        # 2026-12-19：按需把绘图插件历史图片分片读入输入框暂存，不在聊天室账本保存图片本体。
        if bool(task.get("want_image")):
            try:
                # 2026-12-20：确保内置生图已注入 imageapi（首次调用即本地直调，不走外部发现）
                self._imagegen()
                img_prompt = text[:120] or "角色回应"
                preferred = str(task.get("image_api_name") or "")
                data_uri = None
                # ★ 2026-12-20 按 Bot 分流生图模型：当前 Bot 没配生图模型 ⇒ 不带图（台词照常）。
                bot_id = str(task.get("bot_id") or getattr(plugin, "_chatroom_bot_id", "") or "")
                model_id = ""
                resolve_fn = getattr(plugin, "_resolve_bot_image_model", None)
                if callable(resolve_fn):
                    try:
                        model_id = await resolve_fn(bot_id)
                    except Exception:  # noqa: BLE001
                        model_id = ""
                # ★ 2026-12-21 按 Bot 分流生图语言/风格：显式解析，与「快速绘图」全局值解耦。
                prompt_language, prompt_style = "en", "sfw"
                prompt_resolve_fn = getattr(plugin, "_resolve_bot_image_prompt", None)
                if callable(prompt_resolve_fn):
                    try:
                        prompt_language, prompt_style = await prompt_resolve_fn(bot_id)
                    except Exception:  # noqa: BLE001
                        prompt_language, prompt_style = "en", "sfw"
                if not model_id:
                    _log.info("[替我想] 当前 Bot 未配置生图模型，本次不带图（台词照常返回）")
                    await _push_puppet_image_notice("未配置生图模型")
                else:
                    # ★ 2026-12-15 跨 Bot 生图闸门：按模型卡片分流（image:<模型id>），
                    #   同一模型卡片下的任务共用配置的并发槽数，不同卡片互不排队。
                    ledger = self._ledger()
                    gate_mgr = None
                    if ledger is not None:
                        gate_mgr = getattr(self, "_media_gate_mgr", None)
                        if gate_mgr is None or getattr(gate_mgr, "ledger", None) is not ledger:
                            gate_mgr = MediaGate(
                                ledger,
                                bot_id=str(getattr(plugin, "_chatroom_bot_id", "") or ""),
                                log=_log,
                            )
                            self._media_gate_mgr = gate_mgr
                    gate_key = image_gate_key(model_id)
                    error_out: Dict[str, str] = {}
                    gate_timed_out = False
                    if gate_mgr is not None:
                        g_limit, g_wait = 1, 60.0
                        settings_fn = getattr(plugin, "_chatroom_media_gate_settings", None)
                        if callable(settings_fn):
                            try:
                                g_limit, g_wait = settings_fn("image")
                            except Exception:  # noqa: BLE001
                                pass
                        # 前端「替我想」轮询兜底 180s ⇒ 排队最多等 60s，排不到就不带图（台词照常）
                        g_wait = min(float(g_wait), 60.0)
                        gate_label = "替我想配图 模型=%s 台词=%s" % (model_id, str(text or "")[:40])
                        async with gate_mgr.slot(
                            gate_key, limit=g_limit, label=gate_label, wait_timeout=g_wait
                        ) as gate_ok:
                            if gate_ok:
                                data_uri = await call_image_api(
                                    ctx, img_prompt, preferred=preferred, timeout_ms=300000,
                                    prompt_context="roleplay", prompt_language=prompt_language,
                                    prompt_style=prompt_style, model_id=model_id,
                                    error_out=error_out,
                                )
                            else:
                                gate_timed_out = True
                                _log.info(
                                    "[替我想] 生图排队超时（等了 %.0fs），本次不带图（台词照常返回）",
                                    g_wait,
                                )
                                await _push_puppet_image_notice(
                                    "生图排队超时（等了 %.0fs 仍未轮到）" % g_wait
                                )
                    else:
                        data_uri = await call_image_api(
                            ctx, img_prompt, preferred=preferred, timeout_ms=300000,
                            prompt_context="roleplay", prompt_language=prompt_language,
                            prompt_style=prompt_style, model_id=model_id,
                            error_out=error_out,
                        )
                    if data_uri is None and not gate_timed_out:
                        why = error_out.get("error") or "生图失败（未返回原因）"
                        _log.warning("[替我想] 生图未返回图片（台词照常返回）：%s", why)
                        await _push_puppet_image_notice(why)
                if data_uri:
                    history_job_id = str(data_uri["history_job_id"])
                    task["__image_history_id"] = history_job_id
                    # ★ 2026-12-23：替我想生成的图也必须享受正常 Bot 的待遇 ——
                    #   按图片 SHA-256 落一条提示词留档（与正常 Bot 补图链路同口径）
                    #   ⇒ 图片进消息窗口后，鼠标悬浮能看生图提示词、放大窗能复制提示词。
                    #   ★ 2026-12-28 修：留档必须**先于** trial_shelve_draft ——
                    #     草稿暂存会 DELETE FROM trial_history（trial.py:473），
                    #     原来先暂存再反查 trial_history_item / fetch_image_history
                    #     取哈希，记录已被删 ⇒ hash 为空 ⇒ 留档整段被跳过，
                    #     傀儡图放大窗的「保存图片 / 复制提示词」因此永远不出现。
                    #   只写留档，失败不影响出图与台词。
                    try:
                        original_prompt = str(data_uri.get("original_prompt") or "")
                        final_prompt = str(data_uri.get("final_prompt") or "")
                        image_hash = ""
                        local = self._imagegen()
                        meta = await asyncio.to_thread(local.trial_history_item, history_job_id)
                        item = meta.get("item") if isinstance(meta, dict) and meta.get("success") else None
                        if isinstance(item, dict):
                            image_hash = str(item.get("output_sha256") or "").strip().lower()
                            original_prompt = original_prompt or str(item.get("original_prompt") or "")
                            final_prompt = final_prompt or str(item.get("final_prompt") or "")
                        if len(image_hash) != 64:
                            # 兜底：历史记录没带哈希时按真实图片字节现算（与前端存图同源）
                            raw_uri = await fetch_image_history(ctx, history_job_id)
                            if raw_uri and "," in raw_uri:
                                image_hash = hashlib.sha256(
                                    base64.b64decode(raw_uri.split(",", 1)[1], validate=True)
                                ).hexdigest()
                        ledger_prompt = self._ledger()
                        if (
                            ledger_prompt is not None
                            and len(image_hash) == 64
                            and (original_prompt or final_prompt)
                        ):
                            prompt_record = json.dumps(
                                {"original": original_prompt, "final": final_prompt},
                                ensure_ascii=False,
                            )
                            saved = await self._alwrite(
                                ledger_prompt.save_image_prompt, image_hash, prompt_record
                            )
                            if not saved:
                                _log.warning(
                                    "[替我想] 图片提示词留档写入失败：hash=%s", image_hash[:12]
                                )
                        else:
                            _log.warning(
                                "[替我想] 图片提示词留档缺少关键字段，跳过：hash=%r has_original=%s has_final=%s",
                                image_hash[:12], bool(original_prompt), bool(final_prompt),
                            )
                    except Exception as exc:  # noqa: BLE001
                        _log.warning("[替我想] 保存图片提示词留档失败（不影响出图）：%r", exc)
                    # 2026-12-25（用户拍板）：傀儡「替我想」配图未点「发送消息」前不入生图历史库——
                    # 生成后立刻把图片与提示词挪进草稿暂存（记录真实来源），只有用户真正发送这张图时才正式写入 trial_history。
                    try:
                        resolve_src = getattr(plugin, "_chatroom_resolve_image_source", None)
                        sbot, schat = await asyncio.to_thread(
                            resolve_src, str(stream_id or ""), str(bot_id or "")
                        ) if callable(resolve_src) else ("", "")
                        local_img = self._imagegen()
                        shelved = await asyncio.to_thread(
                            local_img.trial_shelve_draft, history_job_id, sbot, schat, str(bot_id or "")
                        )
                        if shelved:
                            _log.info("[替我想] 配图已暂存为草稿（未发送不入库）：job=%s 来源=%s/%s", history_job_id, sbot, schat)
                    except Exception as exc:  # noqa: BLE001
                        _log.warning("[替我想] 草稿暂存失败（保留原记录不影响出图）：%r", exc)
                    # 出图成功 ⇒ 清掉上一条红色失败提示，别让陈旧提示挂着
                    clear_fn = getattr(plugin, "_chatroom_clear_media_notice", None)
                    if callable(clear_fn):
                        try:
                            await clear_fn()
                        except Exception as exc:  # noqa: BLE001
                            _log.warning("[替我想] 清除生图失败提示失败：%r", exc)
            except Exception as exc:  # noqa: BLE001
                _log.warning("[替我想] 生图失败（台词照常返回）：%r", exc)
                await _push_puppet_image_notice("生图异常：%s" % exc)
        return text

    async def shell_submit_beat(
        self,
        room_id: str,
        lines: Optional[List[Dict[str, Any]]] = None,
        script: str = "",
        speakers: Optional[List[str]] = None,
        auto_reply: bool = True,
    ) -> Dict[str, Any]:
        """一次提交 = 一幕。

        台词用**结构化的行**传进来（``[{"speaker_member_id": ..., "speaker": ..., "text": ...}]``），
        插件不需要、也不应该去猜「这段话是谁说的」——
        角色要么是页面选好的 member_id，要么是能被房间成员名唯一匹配上的名字。
        ``script``（纯文本 ``角色：台词``）保留为兼容入口，解析后走同一条路。

        返回的内容包括：解析后的台词、本轮的调度策略（显式点名 / 默认随机）、
        seed、每个 Bot 的等待秒数与它要产出的消息行。
        这里把「未来会发生什么」提前算好交给页面按节奏演出来；
        **real 模式**下会**真的**把台词写进共享账本、排成投递任务，
        由各 Bot 自己的插件实例领单递进虚拟群（S5）。

        ⚠️ ``lines[].images``（2026-11-29 剧本行带图）：每行是该行的 upload_id
        列表（分片上传 shell_push_media 认领），顺序 = 该行的图1..图N。真模式
        按行合成 seglist 投递（图前「[图N]」标号**跨行全局续号**）
        upload_id（前端拿本地数据画时间线，data URI 不回传——响应 512 KiB 上限）。
        """
        # 认领各行动图（消费式；认领不到 = 业务错误，两种模式同一门槛）
        prepared: List[Dict[str, Any]] = []
        try:
            for item in lines or []:
                if not isinstance(item, dict):
                    continue
                new_item = dict(item)
                new_item["image_pairs"] = self._take_uploads(item.get("images"))
                prepared.append(new_item)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        lines = prepared
        return await self._real_submit_beat(room_id, lines, script, speakers)


    @staticmethod
    def _echo_line(item: Dict[str, Any]) -> Dict[str, Any]:
        """台词行的**回显形状**：data URI 不回传（响应 512 KiB 上限），
        图片只回 ``images=[{upload_id}]``（2026-11-29 剧本行带图）。"""
        return {
            "member_id": item.get("member_id"),
            "display_name": item.get("display_name"),
            "kind": item.get("kind"),
            "text": item.get("text"),
            "images": [{"upload_id": uid} for uid, _uri in item.get("image_pairs") or []],
        }

    async def _real_submit_private(
        self,
        peer_member_id: str,
        lines: Optional[List[Dict[str, Any]]] = None,
        image_pairs: Optional[List[Tuple[str, str]]] = None,
    ) -> Dict[str, Any]:
        """真模式私聊：把台词递进「对方那个 Bot」的**专属私聊流**（S11）。

        ⚠️ **专属私聊流**：不传 group_info ⇒ 宿主把它当私聊，
        session_id = ``md5(f"webui_{发言人账号}_private")``。
        发言人账号是**我方角色**的账号（如 ``user.role_naruto``），
        **不是**用户自己的 WebUI 私聊（那是 ``internal_account:self_owner``）⇒ 天然不混流。
        ⚠️ 私聊只说给**对方那一个 Bot**（FR-15 可见性硬要求）；群聊才全员可见。
        ⚠️ 用户发图（2026-11-29）：``image_pairs`` = ``[(upload_id, data_uri)]``
        （顺序 = 图1..图N）。时间线上一图一行（emoji_data 复用表情包管道）；
        投递合成**一条 seglist 消息**（正文 + 每张图前「[图N]」标号），
        麦麦据此把「图2 / 第 3 张」钉到具体哪张图。
        """
        ledger = self._ledger()
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，聊天室暂时不能私聊"}
        await self._sync_real_members()
        pool = self._member_map()
        peer = pool.get(peer_member_id)
        if peer is None or peer.get("kind") != "bot":
            return {"ok": False, "error": f"私聊对象不存在：{peer_member_id}"}
        if not str(peer.get("bot_id") or ""):
            return {"ok": False, "error": "私聊对象没有可用的 bot_id"}

        # 解析台词：发言人必须是「我方角色」
        resolved: List[Dict[str, Any]] = []
        for item in (lines or []):
            if not isinstance(item, dict):
                continue
            mid = str(item.get("speaker_member_id") or "").strip()
            text = str(item.get("text") or "").strip()
            member = pool.get(mid)
            # ★ 2026-12-12 傀儡 Bot：她也能当发言人（发言权归用户，用户手动发）。
            if member is None or not can_speak_as(member):
                return {"ok": False, "error": f"发言人不是你的角色：{mid or '（空）'}"}
            # 空文本只在**带图**时放行（纯图消息：只发图不打字）
            if not text and not image_pairs:
                continue
            resolved.append(
                {
                    "member_id": mid,
                    "display_name": member["display_name"],
                    "kind": member["kind"],
                    "text": text,
                    "platform": str(member.get("platform") or DEFAULT_PLATFORM),
                    "account": str(member.get("account") or ""),
                }
            )
        if not resolved and not image_pairs:
            return {"ok": False, "error": "还没有台词"}
        if not resolved and image_pairs:
            return {"ok": False, "error": "纯图消息也要先选一个发言角色"}
        # 2026-12-21：私聊消息层造型更新（含用户代写的傀儡Bot台词），与生图解耦。
        for line in resolved:
            try:
                self.note_chat_appearance(
                    str(line.get("member_id") or ""),
                    str(line.get("text") or ""),
                    str(line.get("display_name") or ""),
                )
            except Exception:
                pass

        speaker = resolved[0]
        speaker_account = str(speaker.get("account") or "")
        if not speaker_account:
            return {"ok": False, "error": "发言角色没有账号（平台身份缺失）"}

        # ★ 2026-12-16 用户拍板：后端也拦「俩 Bot 时间不一致还私聊」。
        #   前端禁用只是 UI 层，绕过 UI 直接调 action 也必须拒绝（严禁，不是建议）。
        clock_check = await self.shell_private_timeline_consistent(
            peer_member_id, speaker["member_id"], strict=True
        )
        if not clock_check.get("ok") or not clock_check.get("consistent"):
            if clock_check.get("compare"):
                error = (
                    "这两只 Bot 的剧情时间不一致，私聊已禁用；"
                    "请先在「剧情时间 / 时间锁」里对齐后再发送。"
                    "（对方：%s；我方：%s）" % (
                        clock_check.get("peer_story_now") or "未知",
                        clock_check.get("my_story_now") or "未知",
                    )
                )
            else:
                error = clock_check.get("error") or "无法确认两只 Bot 的剧情时间，本次发送已拒绝"
            _log.warning("[聊天室][私聊时间一致性] 拒绝发送：%s", error)
            return {"ok": False, "error": error}

        # ★ 2026-12-16 业务返工：私聊推进范围 = 对方 Bot + 我方傀儡 Bot
        #   + 傀儡所在房间及连通房间的所有 Bot；投递时快照，回复结算按快照一次推进。
        clock_scope_ids = await self._private_clock_scope_bot_ids(
            str(peer.get("bot_id") or ""), speaker["member_id"]
        )
        room_guard_scope_ids = self._puppet_guard_bot_ids(clock_scope_ids)

        # ★ 2026-12-12 傀儡 Bot：发言人是傀儡时，**不再给她自己投一份** ——
        #   那一版（自留份）实测是纯浪费：宿主会把 `bot.<她自己的 id>` 登记成
        #   「他者」并建人物画像，插件的旁听记忆补写还会把这句话写成**她自己名下**
        #   的人物事实 ⇒ 宿主重算她自己的画像（白烧 token）。
        #   用户 2026-12-12 拍板：自己给自己画像是明显冗余 ⇒ 撤掉。
        #   她要听得见的是**对方的话**（走 collector 的回投，见 collector._queue_back_for_puppet）。
        thread_id = f"private_{peer_member_id}_{speaker['member_id']}"
        session_id = session_id_for_private(speaker_account, str(speaker.get("platform") or DEFAULT_PLATFORM))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        segment_id = f"seg_{int(time.time() * 1000)}"
        messages = [
            {
                "message_id": f"{segment_id}_m{index}",
                "speaker_member_id": line["member_id"],
                "speaker_name": line["display_name"],
                "kind": "line",
                "content": line["text"],
                "created_at": stamp,
            }
            for index, line in enumerate(resolved)
            if line["text"]
        ]
        # 用户图一图一行（顺序 = 图N）；emoji_data 走表情包/图片同款字段，
        # 页面 _page_message 自动做内联/分片（msg:<id>）。
        for i, (_uid, uri) in enumerate(image_pairs or [], start=1):
            messages.append(
                {
                    "message_id": f"{segment_id}_img{i}",
                    "speaker_member_id": speaker["member_id"],
                    "speaker_name": speaker["display_name"],
                    "kind": "line",
                    "content": f"（图{i}）",
                    "emoji_data": uri,
                    "created_at": stamp,
                }
            )

        texts = [line["text"] for line in resolved if line["text"]]
        joined = " ".join(texts)
        if image_pairs:
            # 带图 ⇒ 合成**一条** seglist 投递（正文 + [图N] + 图）。
            segs = build_image_delivery_segments(
                joined, [data_uri_to_b64(uri) or "" for _uid, uri in image_pairs]
            )
            delivery_rows = [
                {
                    "content": joined or f"[图片×{len(image_pairs)}]",
                    "segments": json.dumps(segs, ensure_ascii=False),
                }
            ]
        else:
            delivery_rows = [{"content": text, "segments": ""} for text in texts]

        # ★ 2026-12-04：普通聊天幕的冻结偏移，提前在事件循环上取（别在账本线程里读文件）。
        _normal_offset = await self._effective_timeline_offset(str(peer.get("bot_id") or ""))

        def _do() -> Dict[str, Any]:
            specs: List[Dict[str, Any]] = []
            seq = ledger.next_delivery_seq()
            for row in delivery_rows:
                specs.append({
                    "delivery_id": f"{segment_id}_d{seq}",
                    "target_bot_id": str(peer.get("bot_id") or ""),
                    "content": row["content"],
                    "segments": row["segments"],
                    "room_id": thread_id,
                    "segment_id": segment_id,
                    "sender_member_id": speaker["member_id"],
                    "sender_platform": speaker["platform"],
                    "sender_account": speaker["account"],
                    "sender_nickname": speaker["display_name"],
                    # ⚠️ group_id 留空 ⇒ 私聊（worker 会传 None 让信封不带 group_info）
                    "group_id": "",
                    "group_name": "",
                    "seq": seq,
                    "turn_id": "",
                    "wave": 0,
                })
                seq += 1
            # 校验 + 建单在同一写事务里：群聊在途时不放私聊单进来。
            result = ledger.enqueue_private_batch(
                specs, clock_scope_ids, room_guard_scope_ids
            )
            if not result.get("ok"):
                return result
            ledger.append_segment(thread_id, segment_id, "normal", messages, _normal_offset)
            # ⚠️ 记「最近使用的角色」（私聊窗口默认选中它；见 __init__ 注释）
            self._last_used_role = str(speaker["member_id"])
            ledger.set_meta("last_used_role", self._last_used_role)
            return result

        try:
            result = await ledger.run(_do)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"写私聊投递失败：{exc}"}
        if not result.get("ok"):
            return result
        queued = int(result.get("queued") or 0)
        # 发送形成新幕 → 立刻把本幕冻结的媒体开关快照刷进插件缓存。
        await self._refresh_media_cache_best_effort()
        return {
            "ok": True,
            "stage": "real",
            "thread_id": thread_id,
            "session_id": session_id,
            "peer_member_id": str(peer.get("member_id") or ""),
            "peer_name": str(peer.get("display_name") or ""),
            "my_member_id": speaker["member_id"],
            "my_name": speaker["display_name"],
            "queued": queued,
            "segment_id": segment_id,
            "lines": [{k: v for k, v in item.items() if k != "account" and k != "platform"} for item in resolved],
            # 用户发图回显（2026-11-29）：顺序 = 图N。真模式时间线从账本来，
            # 这个字段仅为保持响应形状一致（前端一般用不到）。
            "images": [{"upload_id": uid} for uid, _uri in (image_pairs or [])],
        }

    async def shell_submit_private(
        self,
        peer_member_id: str,
        lines: Optional[List[Dict[str, Any]]] = None,
        script: str = "",
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """私聊窗口的「发送」。

        和群聊一样收**结构化的行**；区别是：私聊没有「房间」，
        只有「和谁私聊」——对方固定是 ``peer_member_id`` 那个 Bot，
        没有多点名、没有随机顺序这回事。

        线程按「对方 × 我方角色」找：先认出发言人（我方角色），
        再找 (对方, 发言人) 那一对；找不到就用预置里同对方的线程当模板（内容留空）。

        返回的形状和群聊的调度计划一致（顺序 / 等待秒数 / 消息行），
        页面那边用同一套演法。

        ⚠️ ``images``（2026-11-29 用户发图）：分片上传（shell_push_media）认领
        出来的 upload_id 列表，顺序 = 图1..图N。真模式合成 seglist 投递给麦麦
        （图前带「[图N]」标号定序）。
        """
        # 认领上传（消费式；认领不到 = 业务错误，两种模式同一门槛）
        try:
            image_pairs = self._take_uploads(images)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        # ⚠️ **真模式**：私聊要真的递给对方那一个 Bot（专属私聊流），不是本地演。
        return await self._real_submit_private(peer_member_id, lines, image_pairs)

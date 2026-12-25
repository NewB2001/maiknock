"""聊天室内置生图 · 宿主适配层。

画图插件的 core 代码以「plugin 对象」为宿主入口（读取 config / ctx / plugin_dir /
get_config / api_generate_image / resolve_appearance）。移植到聊天室后，
由本文件构造 ImageGenHost 作为这个 plugin 对象：配置独立存在
maichat/artjournal_data/（工作区共享目录，多 Bot 共用一份），
宿主能力沿用聊天室插件自己的 ctx（同一套 SDK PluginContext）。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

import tomlkit

from .config.migration import normalize_config_for_upgrade
from .config.models import MaisArtConfig
from .config.ui_schema import build_config_ui
from .utils.appearance import FIELDS as APPEARANCE_FIELDS
from .utils.appearance import decide as decide_appearance
from .utils.appearance import merge_values, regex_candidates
from .utils.prompt_optimizer import extract_persona_bracket
from .webui.trial import TrialManager

if TYPE_CHECKING:
    from ..service import ChatroomService

logger = logging.getLogger("plugin.maiknock.imagegen")


def _generation_failure(error: str) -> Dict[str, Any]:
    """参数校验失败时也保留完整的公开返回结构。"""
    return {
        "success": False, "image_base64": "", "model_id": "", "size": "",
        "artifact_type": "image", "filename": "", "mime": "", "saved_path": "",
        "error": error,
        "original_prompt": "",
        "final_prompt": "",
        "prompt_context": "general",
    }


def _remove_decrypted_latent(path: str, log_prefix: str = "") -> None:
    """写入总账成功后删除遗留的加密文件；失败只记日志，不影响已入账的结果。"""
    path = str(path or "").strip()
    if not path:
        return
    try:
        Path(path).unlink()
        logger.info(f"{log_prefix} 已删除加密文件: {path}")
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning(f"{log_prefix} 删除加密文件失败（不影响已入账结果）: {path}: {exc}")


class ImageGenHost:
    """内置生图的「伪插件」对象：画图 core 把它当原插件实例用。"""

    def __init__(self, plugin: Any, data_dir: Path) -> None:
        self._plugin = plugin
        self._data_dir = Path(data_dir)
        self._config: Optional[MaisArtConfig] = None
        # ★ 2026-12-26：缓存的是「上一次解析时看到的文件原文」，用来判断磁盘是否变了。
        self._config_raw: Optional[bytes] = None
        self._config_lock = threading.RLock()
        self._pipeline = None
        self._trial_manager = TrialManager(self)
        # 人物造型窗口（2026-12-20）：按 Bot 存在共享账本里，这里不缓存 ——
        # 窗口随时可能被用户在别的聊天室里改，生图时现读现用。
        self._appearance_lock = asyncio.Lock()

    # ── 画图 core 期望的 plugin 接口 ─────────────────────────────

    @property
    def ctx(self) -> Any:
        """宿主能力（send / llm / personality / paths 等）沿用聊天室插件的 ctx。"""
        return self._plugin.ctx

    @property
    def plugin_dir(self) -> str:
        """生图数据根目录：config.toml、workflow/、data/latents/ 都在这里。"""
        return str(self._data_dir)

    @property
    def data_dir(self) -> Path:
        """历史总账 trial_history.sqlite3 所在目录（同 plugin_dir）。"""
        return self._data_dir

    @property
    def trial_manager(self) -> TrialManager:
        return self._trial_manager

    @property
    def config(self) -> MaisArtConfig:
        """当前生效的生图配置 —— **每次读取都核对磁盘，改完立刻生效**。

        ★ 2026-12-26（缺陷修复）：原来只在首次访问时加载并**永久缓存**，全代码只有
        「图片标签页保存」一条路径会清缓存，而且只清**保存时那个 Bot 实例**的缓存
        ⇒ 控制台改完 API 密钥 / 模型 / 等待上限后，别的 Bot、别的进程继续用旧值，
        必须重启才生效（实测：换完 key 仍报同一个错）。现在改成按**文件内容**比对：
        任何写入路径（面板保存、手改 config.toml、别的实例保存）之后的第一次读取
        就会重新解析，没有生效延迟，也不需要重启。

        代价只有每次读一个 2KB 小文件（可忽略）；内容没变就不重新解析、不重建对象。
        """
        with self._config_lock:
            raw = self._read_config_bytes()
            if raw is not None and raw != self._config_raw:
                parsed = self._parse_config(raw)
                # 解析失败也记下 raw：内容没变就不再重试（避免每次读取都刷日志），
                # 文件修好后 raw 变化会自然重新解析。
                self._config_raw = raw
                if parsed is not None:
                    self._config = parsed
            if self._config is None:
                self._config = self._default_config()
            return self._config

    def _config_path(self) -> Path:
        return self._data_dir / "config.toml"

    def _read_config_bytes(self) -> Optional[bytes]:
        """读 config.toml 原文。

        - 文件不存在 ⇒ ``b""``（按默认配置处理，与旧行为一致）
        - 读失败（IO 错 / 被占用）⇒ ``None``，调用方**沿用上一次生效的配置**，
          绝不因为一次读失败就把正在跑的配置换成默认值。
        """
        try:
            return self._config_path().read_bytes()
        except FileNotFoundError:
            return b""
        except OSError as exc:
            logger.warning("读取内置生图配置失败（%s），沿用上一次生效的配置", exc)
            return None

    def _parse_config(self, raw: bytes) -> Optional[MaisArtConfig]:
        """解析 + 校验；失败返回 ``None``（调用方沿用旧值 / 兜默认值）。"""
        data: Dict[str, Any] = {}
        if raw:
            try:
                data = tomlkit.parse(raw.decode("utf-8-sig")).unwrap()
            except Exception:  # noqa: BLE001
                logger.exception("解析内置生图配置失败，本次沿用上一次生效的配置")
                return None
        try:
            normalized, _ = normalize_config_for_upgrade(data)
            return MaisArtConfig.model_validate(normalized)
        except Exception:  # noqa: BLE001
            logger.exception("校验内置生图配置失败，本次沿用上一次生效的配置")
            return None

    @staticmethod
    def _default_config() -> MaisArtConfig:
        """没有任何可用配置时的兜底（与旧版「读不到就默认」一致）。"""
        normalized, _ = normalize_config_for_upgrade({})
        return MaisArtConfig.model_validate(normalized)

    def _load_config(self) -> MaisArtConfig:
        """（兼容旧调用）强制从磁盘重新解析一次并返回。"""
        raw = self._read_config_bytes()
        parsed = self._parse_config(raw if raw is not None else b"")
        return parsed if parsed is not None else self._default_config()

    def reload_config(self) -> None:
        """强制下次读取重新解析（内容比对之外的显式失效；保留给控制台保存调用）。"""
        with self._config_lock:
            self._config = None
            self._config_raw = None

    def get_config(self, key: str, default: Any = None) -> Any:
        current: Any = self.config
        for part in str(key).split("."):
            if isinstance(current, Mapping) and part in current:
                current = current[part]
            elif hasattr(current, part):
                current = getattr(current, part)
            else:
                return default
            if current is None:
                return default
        return current

    def build_config_schema(self, **kwargs: Any) -> Dict[str, Any]:
        """画图原配置 schema（聊天室主 build_config_schema 已清空，这里单独生成）。"""
        from maibot_sdk.config import generate_plugin_config_schema

        schema = generate_plugin_config_schema(
            MaisArtConfig,
            plugin_id=str(kwargs.get("plugin_id") or "maiknock.webui_companion"),
            plugin_name=str(kwargs.get("plugin_name") or "麦麦聊天室"),
            plugin_version=str(kwargs.get("plugin_version") or ""),
            plugin_description=str(kwargs.get("plugin_description") or ""),
            plugin_author=str(kwargs.get("plugin_author") or ""),
        )
        return build_config_ui(schema)

    # ── 人物造型窗口（2026-12-20）：五要素按 Bot 一套 ──────────────

    async def _read_persona_text(self) -> str:
        """读宿主「人格设定」的 personality 字段（只取这一个字段，不扫别的）。"""
        try:
            profile = await self.ctx.personality.get_current()
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取当前人设失败，本次只能靠造型窗口里的值：%s", exc)
            return ""
        if isinstance(profile, Mapping):
            return str(profile.get("personality") or "")
        return ""

    async def _self_member(self) -> tuple:
        """本 Bot 在成员表里的成员 (member_id, display_name)；找不到 ⇒ ("", "")。

        2026-12-21：造型已统一按 member_id 存（character_appearance），
        旧表 bot_appearance 只读兼容、不再写 —— 这里负责 bot_id → member_id 的换算。
        2026-12-22：连显示名一起返回 —— 多人场景要把「自己」并进统一的出场角色清单，
        清单里每个角色都得有名字/代词，不能只剩一个光秃秃的「女」字。
        2026-12-23：**傀儡 Bot 也是 Bot** —— 转傀儡只是把同一成员行翻 puppet=1，
        旧条件 ``not puppet`` 会让傀儡永远认不出自己 ⇒ 生图时造型窗口整段被跳过。
        现在按 bot_id 认（含傀儡行），选择逻辑统一在 ``hostinfo.pick_bot_member``。
        """
        bot_id = str(getattr(self._plugin, "_chatroom_bot_id", "") or "").strip()
        if not bot_id:
            return "", ""
        try:
            member_map = await self._plugin._chatroom_member_map()
        except Exception:  # noqa: BLE001
            logger.exception("读取成员表失败，人物造型窗口本次不可用")
            return "", ""
        from ..hostinfo import pick_bot_member

        return pick_bot_member(member_map or {}, bot_id)

    async def _self_member_id(self) -> str:
        mid, _ = await self._self_member()
        return mid

    async def resolve_appearance(self, description: str, prompt_style: str = "") -> Optional[Dict[str, str]]:
        """这次生图若在画 Bot 自己 ⇒ 返回要套用的五要素（并已写回窗口）；否则 None。

        口径（需求文档《人物造型窗口》）：
        - 是不是画自己交给 LLM 判断（§10）；不是 / 判断失败 ⇒ 完全不碰窗口。
        - 窗口有值就沿用，剧情明确变了才换新值；窗口为空的字段**只在第一对【】里找**（§6.1）。
        - 凑齐后、调用生图 API 之前写回窗口（§6）；写回只影响下一次生图（§5.1）。

        2026-12-21：读写统一走 ``character_appearance``（member_id 主键）——
        弹窗手动改 / 聊天自动更新写的是新表，这里若还读旧表 bot_appearance，
        用户在弹窗里改的造型生图链路就读不到（两边只在启动时迁移一次）。
        🔴 本函数只服务**本 Bot 自己**（kind=bot 的本体成员），纯我的角色（kind=user_role）
        永远进不来 ⇒ 人设【】提取 / 词表兜底天然碰不到她的造型。
        """
        ledger = getattr(self._plugin, "_chatroom_ledger", None)
        mid, self_name = await self._self_member()
        if ledger is None or not mid or not hasattr(ledger, "run"):
            logger.info("人物造型窗口不可用（共享账本或本 Bot 成员未就绪），本次不套用")
            return None

        window = await ledger.run(ledger.get_character_appearance, mid)
        if not isinstance(window, dict):
            window = {field: "" for field in APPEARANCE_FIELDS}
        # 2026-12-24：造型补齐/兜底随机的尺度只认本角色造型窗口自己保存的「提示词风格」，
        #   不再跟随生图提示词风格（造型不是生图专属；入参 prompt_style 保留兼容但不采用）。
        appearance_style = str(window.get("prompt_style") or "").strip().lower()
        if appearance_style not in {"sfw", "nsfw"}:
            appearance_style = "sfw"

        # 窗口五个字段都有值 ⇒ 根本不用读人设（省一次宿主调用）。
        need_persona = any(not str(window.get(field) or "").strip() for field in APPEARANCE_FIELDS)
        persona_text = await self._read_persona_text() if need_persona else ""
        bracket = extract_persona_bracket(persona_text)
        regex = regex_candidates(persona_text) if need_persona else {
            field: "" for field in APPEARANCE_FIELDS
        }

        basic = getattr(self.config, "basic", None)
        llm_task = str(getattr(basic, "llm_task_name", "") or "utils")
        try:
            timeout_seconds = float(getattr(basic, "llm_timeout_seconds", 45) or 45)
        except (TypeError, ValueError):
            timeout_seconds = 45.0

        async with self._appearance_lock:
            decision = await decide_appearance(
                self.ctx,
                description=description,
                bracket=bracket,
                window=window,
                llm_task=llm_task,
                timeout_seconds=timeout_seconds,
                log_prefix="[人物造型]",
            )
        if decision is None:
            # 判不出来就保守不套用：造型是 Bot 的私人信息，不能套到别人的画像上。
            logger.warning("造型判断失败，本次不套用人物造型窗口（也不写回）")
            return None
        if not decision.get("is_self"):
            logger.info("本次生图不是在画 Bot 自己，不套用人物造型窗口")
            return None

        values = merge_values(
            window=window,
            regex=regex,
            llm=decision.get("values") or {},
            seed_text=persona_text or bracket,
            prompt_style=appearance_style,
        )
        try:
            # source='auto'：人设【】提取 / 词表兜底这一路写回（与 manual / chat 区分）。
            await ledger.run(ledger.set_character_appearance, mid, values, "auto")
        except Exception:  # noqa: BLE001
            # 写回失败只影响「下次要不要重新凑」；本次仍按上面的值套用。
            logger.exception("写回人物造型窗口失败（本次仍按已算出的值套用）")
        logger.info(
            "本次画的是 Bot 自己，套用人物造型：性别=%s、年龄=%s、身材=%s、发型发色=%s、服装=%s",
            values.get("gender") or "无", values.get("age") or "无", values.get("body") or "无",
            values.get("hair") or "无", values.get("clothing") or "无",
        )
        # 带上本 Bot 的 member_id / 显示名：调用方据此把「自己」并进多人出场清单
        # （同一套锚定、同一套格式），并把它从交给 LLM 的清单里剔掉，别让 LLM 同时
        # 收到「这是权威设定」和「这些维度已锁定别写」两条矛盾指令。
        return {**values, "__member_id__": mid, "__name__": self_name}

    async def resolve_scene_appearances(self) -> List[Dict[str, str]]:
        """读所有已配置造型的角色（Bot / 傀儡Bot / 纯我的角色），供多人场景注入。

        2026-12-21 方案三：造型是角色属性，不再只属于画自己。
        返回 [{name, gender, age, body, hair, clothing}, ...]，只含至少一个字段有值的角色；
        读不到 / 账本没开 ⇒ 空列表（调用方按没有额外角色信息处理，不报错）。
        """
        ledger = getattr(self._plugin, "_chatroom_ledger", None)
        if ledger is None or not hasattr(ledger, "run"):
            return []
        try:
            all_apps = await ledger.run(ledger.list_all_character_appearance)
            member_map = await self._plugin._chatroom_member_map()
        except Exception:
            logger.exception("读取多人造型失败，本次不注入额外角色")
            return []
        out: List[Dict[str, str]] = []
        for member_id, fields in (all_apps or {}).items():
            member = (member_map or {}).get(member_id) or {}
            name = str(member.get("display_name") or "").strip() or str(member_id)
            item = {"name": name, "member_id": str(member_id)}
            item.update({field: str(fields.get(field) or "").strip() for field in APPEARANCE_FIELDS})
            out.append(item)
        return out

    # ── 生图主入口（逻辑同画图插件 api_generate_image） ─────────────

    def _get_pipeline(self):
        if self._pipeline is None:
            from .pipeline import build_action_pipeline
            self._pipeline = build_action_pipeline()
        return self._pipeline

    async def api_generate_image(
        self,
        prompt: str = "",
        model_id: str = "",
        size: str = "",
        prompt_context: str = "general",
        optimize_prompt: bool = False,
        prompt_language: str = "",
        prompt_style: str = "",
        prompt_gender: str = "",
        prompt_age: str = "",
        record_history: bool = True,
        include_image: bool = True,
        apply_appearance: bool = False,
        wait_seconds: Optional[int] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """生成图片并返回 base64，不发送到聊天流。

        ``apply_appearance``：只有**聊天里的生图**（Bot 有可能是在画自己）才传 True；
        控制台 / 试生成 / 外部调用默认 False —— 那边连 Bot 的概念都没有，不套人物造型窗口。
        """
        if kwargs:
            raise TypeError(f"未支持的生图参数: {', '.join(sorted(kwargs))}")
        prompt_context = str(prompt_context or "general").strip().lower()
        if prompt_context not in {"general", "roleplay"}:
            return _generation_failure("prompt_context 仅支持 general 或 roleplay")
        # 2026-12-21 解耦：语言/风格缺省固定 en/sfw，不再读 config.basic。
        # config.basic 的那两个全局值由「快速绘图」控制台写入，只服务控制台自己；
        # 聊天室生图已由 service 按 Bot 显式传值，public API 外部调用不传时也落到 en/sfw。
        prompt_language = str(prompt_language or "en").strip().lower()
        if prompt_language not in {"zh", "en"}:
            return _generation_failure("prompt_language 仅支持 zh 或 en")
        prompt_style = str(prompt_style or "sfw").strip().lower()
        if prompt_style not in {"sfw", "nsfw"}:
            return _generation_failure("prompt_style 仅支持 sfw 或 nsfw")
        # 控制台绘图性别/年龄（2026-12-21）：只从调用参数取，不读 config 默认值——
        # 聊天室链路不传这两个参数 ⇒ 恒空 ⇒ 不注入，造型仍走人物造型窗口 + 人格配置。
        prompt_gender = str(prompt_gender or "").strip().lower()
        if prompt_gender not in {"", "female", "male"}:
            return _generation_failure("prompt_gender 仅支持空、female 或 male")
        prompt_age = str(prompt_age or "").strip().lower()
        if prompt_age not in {"", "child", "teen", "young", "middle", "elder"}:
            return _generation_failure("prompt_age 年龄档位无效")
        # 2026-12-22：控制台「出图等待上限」覆盖（None=跟随模型卡片；0=无限制）。
        # 聊天室链路不传 ⇒ None ⇒ 用模型卡片里的 wait_seconds。
        if wait_seconds is not None:
            if isinstance(wait_seconds, bool):
                return _generation_failure("wait_seconds 必须是整数（0=无限制）")
            try:
                wait_seconds = int(wait_seconds)
            except (TypeError, ValueError):
                return _generation_failure("wait_seconds 必须是整数（0=无限制）")
            if wait_seconds < 0 or wait_seconds > 600:
                return _generation_failure("wait_seconds 必须在 0–600 秒之间（0=无限制）")

        if not prompt or not str(prompt).strip():
            return _generation_failure("prompt 不能为空")

        from .pipeline import (
            GenerationRequest,
            make_pipeline_context,
        )

        req = GenerationRequest(
            description=str(prompt).strip(),
            model_id=str(model_id or "").strip(),
            size=str(size or "").strip(),
            send_image=False,
            stream_id="",
            chat_id="",
            log_prefix="[API]",
            source="standalone",
            prompt_context=prompt_context,
            optimize_prompt=bool(optimize_prompt),
            prompt_language=prompt_language,
            prompt_style=prompt_style,
            prompt_gender=prompt_gender,
            prompt_age=prompt_age,
            apply_appearance=bool(apply_appearance),
            wait_seconds_override=wait_seconds,
        )

        pipeline = self._get_pipeline()
        pipeline_ctx = make_pipeline_context(self, req)
        out = await pipeline.run(req, pipeline_ctx)

        result = {
            "success": bool(out.success),
            "image_base64": out.resolved_image_data or "",
            "model_id": req.model_id,
            "size": req.final_size or req.size,
            "artifact_type": req.artifact_kind or "image",
            "filename": req.artifact_filename or "",
            "mime": req.artifact_mime or "",
            "saved_path": req.artifact_saved_path or "",
            "error": out.error or "",
            "original_prompt": req.original_description or str(prompt).strip(),
            "final_prompt": req.description,
            "prompt_context": req.prompt_context,
            "prompt_language": req.prompt_language,
            "prompt_style": req.prompt_style,
            "prompt_optimized": req.optimize_prompt,
            "seed": req.extras.get("seed"),
        }
        latent_path = str(req.extras.get("decrypted_latent_path") or "")
        if latent_path:
            result["latent_path"] = latent_path
        if record_history:
            try:
                result["history_job_id"] = self._trial_manager.record_api_result(result, str(prompt).strip())
            except Exception:  # noqa: BLE001
                logger.exception("API 生图提示词留档失败")
                result["success"] = False
                result["image_base64"] = ""
                result["error"] = "绘图历史存储失败，未交付本次图片。"
            else:
                _remove_decrypted_latent(latent_path, req.log_prefix)
                result.pop("latent_path", None)
        if not include_image:
            result["image_base64"] = ""
        return result

    def replace_chat_image_media(
        self, old_sha256: str, raw: bytes, mime: str = "image/png", prompt_json: str = ""
    ) -> List[str]:
        """重制覆盖后同步更新聊天账本里指向旧图哈希的媒体引用。"""
        plugin = getattr(self, "_plugin", None)
        ledger = getattr(plugin, "_chatroom_ledger", None) if plugin is not None else None
        if ledger is None:
            return []
        func = getattr(ledger, "replace_image_media", None)
        if not callable(func):
            return []
        return list(func(old_sha256, raw, mime, prompt_json) or [])

    async def close(self) -> None:
        try:
            await self._trial_manager.close()
        except Exception:  # noqa: BLE001
            logger.exception("关闭内置生图任务失败")

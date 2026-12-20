"""聊天室内置生图 · 宿主适配层。

画图插件的 core 代码以「plugin 对象」为宿主入口（读取 config / ctx / plugin_dir /
get_config / api_generate_image / get_character_age|gender）。移植到聊天室后，
由本文件构造 ImageGenHost 作为这个 plugin 对象：配置独立存在
maichat/artjournal_data/（工作区共享目录，多 Bot 共用一份），
宿主能力沿用聊天室插件自己的 ctx（同一套 SDK PluginContext）。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional

import tomlkit

from .config.migration import normalize_config_for_upgrade
from .config.models import MaisArtConfig
from .config.ui_schema import build_config_ui
from .utils.prompt_optimizer import extract_persona_profile, persona_keywords_mtime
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
        self._pipeline = None
        self._trial_manager = TrialManager(self)
        self._persona_age = ""
        self._persona_gender = ""
        self._persona_body = ""
        self._persona_text = ""
        self._persona_keywords_mtime: Optional[float] = None
        self._persona_loaded = False
        self._persona_lock = asyncio.Lock()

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
        if self._config is None:
            self._config = self._load_config()
        return self._config

    def _load_config(self) -> MaisArtConfig:
        path = self._data_dir / "config.toml"
        raw: Dict[str, Any] = {}
        if path.exists():
            try:
                raw = tomlkit.parse(path.read_text(encoding="utf-8-sig")).unwrap()
            except Exception:  # noqa: BLE001
                logger.exception("读取内置生图配置失败，改用默认配置")
                raw = {}
        normalized, _ = normalize_config_for_upgrade(raw)
        return MaisArtConfig.model_validate(normalized)

    def reload_config(self) -> None:
        """配置文件在磁盘上被改写（控制台保存）后调用，下次读取重新加载。"""
        self._config = None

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

    # ── 人设年龄/性别/身材缓存（提示词优化用；词表改动自动重新识别） ──

    async def _load_persona_profile(self) -> None:
        """首次生图读一次「人格设定」并缓存年龄/性别/身材；词表文件改动后自动重算。"""
        mtime = persona_keywords_mtime()
        if self._persona_loaded and self._persona_keywords_mtime == mtime:
            return
        async with self._persona_lock:
            mtime = persona_keywords_mtime()
            if self._persona_loaded and self._persona_keywords_mtime == mtime:
                return
            if not self._persona_loaded:
                self._persona_text = ""
                try:
                    profile = await self.ctx.personality.get_current()
                    if isinstance(profile, Mapping):
                        # 只取 personality 字段，不扫其他字段
                        self._persona_text = str(profile.get("personality") or "")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("读取当前人设失败，本次不写入年龄、性别和身材：%s", exc)
            result = extract_persona_profile(self._persona_text)
            self._persona_age = result["age"]
            self._persona_gender = result["gender"]
            self._persona_body = result["body"]
            self._persona_keywords_mtime = mtime
            self._persona_loaded = True
            if self._persona_age or self._persona_gender or self._persona_body:
                logger.info(
                    "已从当前人设识别年龄=%s、性别=%s、身材=%s（已缓存，词表改动会自动重算）",
                    self._persona_age or "无", self._persona_gender or "无", self._persona_body or "无",
                )
            else:
                logger.info("当前人设未提到年龄、性别和身材（已缓存，词表改动会自动重算）")

    async def get_character_age(self) -> str:
        await self._load_persona_profile()
        return self._persona_age

    async def get_character_gender(self) -> str:
        await self._load_persona_profile()
        return self._persona_gender

    async def get_character_body(self) -> str:
        await self._load_persona_profile()
        return self._persona_body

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
        record_history: bool = True,
        include_image: bool = True,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """生成图片并返回 base64，不发送到聊天流。"""
        if kwargs:
            raise TypeError(f"未支持的生图参数: {', '.join(sorted(kwargs))}")
        prompt_context = str(prompt_context or "general").strip().lower()
        if prompt_context not in {"general", "roleplay"}:
            return _generation_failure("prompt_context 仅支持 general 或 roleplay")
        prompt_language = str(prompt_language or getattr(self.config.basic, "prompt_language", "en") or "en").strip().lower()
        if prompt_language not in {"zh", "en"}:
            return _generation_failure("prompt_language 仅支持 zh 或 en")
        prompt_style = str(prompt_style or getattr(self.config.basic, "prompt_style", "sfw") or "sfw").strip().lower()
        if prompt_style not in {"sfw", "nsfw"}:
            return _generation_failure("prompt_style 仅支持 sfw 或 nsfw")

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
        }
        latent_path = str(req.extras.get("decrypted_latent_path") or "")
        if latent_path:
            result["latent_path"] = latent_path
        plain_image_path = str(req.extras.get("plain_image_path") or "")
        if plain_image_path:
            result["plain_image_path"] = plain_image_path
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

    async def close(self) -> None:
        try:
            await self._trial_manager.close()
        except Exception:  # noqa: BLE001
            logger.exception("关闭内置生图任务失败")

"""聊天室内置生图 · 服务入口（配置 / 工作流 / 试画 / 历史）。

供 chatroom/api.py（WebUI 接口面）与 chatroom/service.py（聊天室生图链路）调用。
"""
from __future__ import annotations

import base64
import datetime
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from .config.model_editor import load_editor, save_editor
from .config.model_registry import list_models, resolve_txt2img_model
from .host import ImageGenHost

logger = logging.getLogger("plugin.maiknock.imagegen")

_WIN_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)
}


class ImageGenService:
    """内置生图服务：画图插件原 @API 逻辑的本地化封装。"""

    def __init__(self, host: ImageGenHost) -> None:
        self.host = host

    def _config_path(self) -> Path:
        return Path(self.host.plugin_dir) / "config.toml"

    # ── 配置（模型列表 / 默认模型 / 解密模型）────────────────────

    def load_models(self) -> Dict[str, Any]:
        return load_editor(self._config_path(), self.host.build_config_schema())

    def save_models(self, payload: str, revision: str) -> Dict[str, Any]:
        result = save_editor(self._config_path(), payload, revision)
        if result.get("success"):
            self.host.reload_config()
        return result

    def list_image_models(self) -> Dict[str, Any]:
        try:
            items = list_models(self.host)
            models = [
                {"id": mid, "name": cfg.get("name", ""), "model": cfg.get("model", "")}
                for mid, cfg in items.items()
            ]
            return {
                "success": True,
                "default_txt2img_model": resolve_txt2img_model(self.host),
                "models": models,
            }
        except Exception as exc:  # noqa: BLE001
            logger.error("list_image_models 失败: %s", exc, exc_info=True)
            return {"success": False, "error": str(exc), "models": []}

    # ── 工作流文件 ──────────────────────────────────────────────

    def list_workflow_files(self) -> Dict[str, Any]:
        try:
            directory = Path(self.host.plugin_dir) / "workflow"
            files = sorted(
                item.name for item in directory.glob("*.json")
                if item.is_file() and not item.name.endswith(".json.bak")
            )
            return {"success": True, "files": files}
        except Exception as exc:  # noqa: BLE001
            logger.error("list_workflow_files 失败: %s", exc, exc_info=True)
            return {"success": False, "error": str(exc), "files": []}

    def upload_workflow(self, filename: str, content_b64: str) -> Dict[str, Any]:
        """上传工作流 JSON 到内置生图的 workflow 目录；同名文件先备份再覆盖。"""
        try:
            raw_name = str(filename or "").strip()
            if (
                not raw_name
                or len(raw_name) > 128
                or raw_name.startswith(".")
                or raw_name.endswith(".")
                or ".." in raw_name
                or any(ch in raw_name for ch in '\\/:*?"<>|')
                or any(ord(ch) < 32 for ch in raw_name)
            ):
                return {"success": False, "error": "文件名无效：不能包含 \\ / : * ? \" < > | 等特殊字符或路径符号。"}
            if not raw_name.lower().endswith(".json"):
                return {"success": False, "error": "只接受 .json 工作流文件。"}
            if raw_name.split(".", 1)[0].strip().upper() in _WIN_RESERVED_NAMES:
                return {"success": False, "error": "文件名是系统保留名，请换一个名字。"}
            try:
                payload = base64.b64decode(content_b64, validate=True)
            except Exception:  # noqa: BLE001
                return {"success": False, "error": "文件内容编码无效。"}
            if len(payload) > 40 * 1024:
                return {"success": False, "error": "文件过大，请上传小于 40 KB 的工作流 JSON。"}
            try:
                text = payload.decode("utf-8-sig")
                parsed = json.loads(text)
            except Exception:  # noqa: BLE001
                return {"success": False, "error": "不是有效的 UTF-8 JSON 文件。"}
            if not isinstance(parsed, dict) or not parsed:
                return {"success": False, "error": "工作流 JSON 必须是非空对象（ComfyUI API 格式）。"}

            directory = Path(self.host.plugin_dir) / "workflow"
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / raw_name
            data = json.dumps(parsed, ensure_ascii=False, indent=2).encode("utf-8")
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=directory, prefix=".workflow.", suffix=".tmp", delete=False
                ) as tf:
                    tmp_path = Path(tf.name)
                    tf.write(data)
                    tf.flush()
                    os.fsync(tf.fileno())
                if target.exists():
                    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    backup = directory / f"{raw_name}.bak_{stamp}"
                    target.replace(backup)
                os.replace(tmp_path, target)
                tmp_path = None
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
            return {"success": True, "filename": raw_name}
        except Exception as exc:  # noqa: BLE001
            logger.error("upload_workflow 失败: %s", exc, exc_info=True)
            return {"success": False, "error": str(exc)}

    # ── 试画（控制台绘图任务）──────────────────────────────────

    def trial_start(
        self, payload: str, request_id: str, characters: str = "",
        reference_uploads: str = "", from_chat: bool = False,
    ) -> Dict[str, Any]:
        return self.host.trial_manager.start(
            payload, request_id, characters, reference_uploads=reference_uploads,
            from_chat=from_chat,
        )

    def trial_status(self, job_id: str = "") -> Dict[str, Any]:
        return self.host.trial_manager.status(job_id)

    def trial_result(self, job_id: str, index: int) -> Dict[str, Any]:
        return self.host.trial_manager.chunk(job_id, index)

    async def trial_cancel(self, job_id: str) -> Dict[str, Any]:
        return await self.host.trial_manager.cancel(job_id)

    def trial_history(
        self, limit: int = 100, source_bot: str = "", source_chat: str = "", bot_id: str = ""
    ) -> Dict[str, Any]:
        return self.host.trial_manager.history(
            limit, source_bot=source_bot, source_chat=source_chat, bot_id=bot_id
        )

    def trial_history_item(self, job_id: str) -> Dict[str, Any]:
        return self.host.trial_manager.history_item(job_id)

    def trial_find_history_by_sha(self, sha256_hex: str) -> Dict[str, Any]:
        return self.host.trial_manager.find_history_by_sha(sha256_hex)

    def trial_update_source(
        self, job_id: str = "", source_bot: str = "", source_chat: str = "", bot_id: str = ""
    ) -> bool:
        return self.host.trial_manager.update_history_source(
            job_id, source_bot=source_bot, source_chat=source_chat, bot_id=bot_id
        )

    def trial_sync_source_bot(self, bot_id: str = "", source_bot: str = "") -> int:
        """Bot 改名后同步它名下历史生图记录的来源名（返回更新行数）。"""
        return self.host.trial_manager.sync_source_bot_name(bot_id, source_bot)

    def trial_shelve_draft(
        self, job_id: str = "", source_bot: str = "", source_chat: str = "", bot_id: str = ""
    ) -> bool:
        return self.host.trial_manager.shelve_to_draft(
            job_id, source_bot=source_bot, source_chat=source_chat, bot_id=bot_id
        )

    def trial_draft_image_info(self, job_id: str = "") -> Optional[Dict[str, Any]]:
        return self.host.trial_manager.draft_image_info(job_id)

    def trial_draft_image_chunk(self, job_id: str = "", index: int = 0) -> Optional[str]:
        return self.host.trial_manager.draft_image_chunk(job_id, index)

    def trial_has_draft(self) -> bool:
        return self.host.trial_manager.has_any_draft()

    def trial_commit_draft_by_sha(self, sha256_hex: str = "") -> bool:
        return self.host.trial_manager.commit_draft_by_sha256(sha256_hex)

    def trial_history_result(self, job_id: str, index: int) -> Dict[str, Any]:
        return self.host.trial_manager.history_result(job_id, index)

    def trial_save_image(self, job_id: str, choose: bool = False) -> Dict[str, Any]:
        return self.host.trial_manager.save_image(job_id, choose_path=bool(choose))

    def trial_save_status(self, dialog_id: str = "") -> Dict[str, Any]:
        return self.host.trial_manager.save_dialog_status(dialog_id)

    def trial_delete_image(self, job_id: str) -> Dict[str, Any]:
        return self.host.trial_manager.delete_image(job_id)

    # ── 聊天室生图链路（本地直调）──────────────────────────────

    async def generate_image(self, prompt: str = "", **kwargs: Any) -> Dict[str, Any]:
        return await self.host.api_generate_image(prompt=prompt, **kwargs)

    async def close(self) -> None:
        await self.host.close()

"""Step: 保存非图片产物（latent 文件）

工作流输出 ``.latent`` 时，把客户端下载到的原始字节落盘到插件
``data/latents/`` 目录，供用户自行取用（解密由用户后续处理，插件不解析）。
图片产物不落盘，仍走原有发送/预览流程。
"""
from __future__ import annotations

import base64
import binascii
import datetime
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from ..result import StepResult
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.store_artifact")

_INVALID_NAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class StoreArtifact(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        if req.artifact_kind != "latent" or not req.resolved_image_data:
            return None

        try:
            data = base64.b64decode(req.resolved_image_data, validate=True)
        except (ValueError, binascii.Error) as exc:
            # 落盘失败不中断生成：base64 仍会交给对外 API / 试画页。
            logger.warning(f"{req.log_prefix} latent 文件 base64 解码失败，跳过落盘: {exc}")
            return None
        if not data:
            logger.warning(f"{req.log_prefix} latent 文件内容为空，跳过落盘")
            return None

        try:
            # 「管理模型 → 解密模型」右侧的加密文件保存地址优先；未填写时落到插件 data/latents
            save_dir = ""
            try:
                save_dir = str(ctx.plugin.config.decrypt.save_dir or "").strip()
            except AttributeError:
                save_dir = ""
            if save_dir:
                directory = Path(save_dir).expanduser()
            else:
                directory = Path(ctx.plugin.plugin_dir) / "data" / "latents"
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / self._safe_name(req.artifact_filename)
            if target.exists():
                stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                target = directory / f"{target.stem}_{stamp}{target.suffix}"
            target.write_bytes(data)
            req.artifact_saved_path = str(target)
            logger.info(
                f"{req.log_prefix} latent 文件已保存: {target}（{len(data)} 字节）"
            )
        except OSError as exc:
            logger.warning(f"{req.log_prefix} latent 文件保存失败（不影响本次交付）: {exc}")
        return None

    @staticmethod
    def _safe_name(filename: str) -> str:
        """只取文件名部分并清理 Windows 非法字符，确保以 .latent 结尾。"""
        name = Path(str(filename or "").strip()).name
        name = _INVALID_NAME_CHARS.sub("_", name).strip().strip(".")
        if not name:
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            return f"latent_{stamp}.latent"
        if not name.lower().endswith(".latent"):
            name = f"{name}.latent"
        _stem = name.split(".", 1)[0].strip().upper()
        if _stem in ({"CON", "PRN", "AUX", "NUL"}
                     | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}):
            name = "_" + name
        if len(name) > 120:
            name = f"{name[:100]}.latent"
        return name

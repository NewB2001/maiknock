"""Step: 自动解密 latent 产物

主工作流产出 ``.latent`` 文件后，若「管理模型 → 解密模型」配置了解密模型，
则自动用该模型的工作流再执行一次，把 latent 解成最终图片。

- 解密与主工作流共用同一个执行周期（计入主模型的出图等待上限）
- 解密成功才替换为最终图片；解密失败统一返回「解密环节失败：...」提示
- 未配置解密模型时保持原行为（latent 原样交付）
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from ..result import StepResult
from ..step import BaseStep

if TYPE_CHECKING:
    from ..request import GenerationRequest
    from ..step import PipelineContext

logger = logging.getLogger("plugin.mais_art_journal.step.decrypt_artifact")


class DecryptArtifact(BaseStep):
    async def run(self, req: "GenerationRequest", ctx: "PipelineContext") -> Optional[StepResult]:
        if req.artifact_kind != "latent":
            return None

        decrypt_section = getattr(getattr(ctx.plugin, "config", None), "decrypt", None)
        decrypt_model_id = str(getattr(decrypt_section, "model_id", "") or "").strip()
        if not decrypt_model_id:
            return None  # 未配置解密模型：保留 latent 原样交付

        def fail(detail: str) -> StepResult:
            message = f"解密环节失败：{detail}"
            logger.warning(f"{req.log_prefix} {message}")
            return StepResult.fail(error=message, user_message=message)

        from ...config import get_model_config

        decrypt_config = get_model_config(ctx.plugin, decrypt_model_id)
        if not decrypt_config:
            return fail(f"找不到解密模型 {decrypt_model_id!r}，请到「图片 → 解密模型」重新选择。")
        if str(decrypt_config.get("source") or "runninghub-intl") != "local":
            return fail("解密模型目前仅支持本地 ComfyUI（云端服务读不到本机保存的 latent 文件）。")

        saved_path = str(req.artifact_saved_path or "").strip()
        if not saved_path or not Path(saved_path).is_file():
            save_dir = str(getattr(decrypt_section, "save_dir", "") or "").strip()
            where = save_dir or "插件 data/latents 目录"
            return fail(f"加密文件未能保存到「{where}」，无法交给解密模型；请检查「加密文件保存地址」是否有效、可写。")

        # 解密模型是「寄生者」：没有独立的出图等待上限，耗时全部计入主工作流剩余预算。
        # 2026-12-22：主模型等待上限=0（无限制）时 pipeline_deadline 为 None ⇒ 解密同样不设上限。
        extras = req.extras if isinstance(req.extras, dict) else {}
        deadline = extras.get("pipeline_deadline")
        decrypt_config = dict(decrypt_config)
        if isinstance(deadline, (int, float)):
            remaining = float(deadline) - time.monotonic()
        elif "pipeline_deadline" in extras:
            remaining = None  # 显式无限制
        else:
            # 兜底（正常 pipeline 一定会写入 deadline 键）：沿用主模型的等待上限
            main_cfg = req.resolved_model_config or {}
            try:
                main_wait = float(main_cfg.get("wait_seconds", 120))
            except (TypeError, ValueError):
                main_wait = 120.0
            remaining = None if main_wait <= 0 else main_wait
        if remaining is None:
            decrypt_config["wait_seconds"] = 0  # 0=无限制
        else:
            if remaining < 3:
                return fail("主工作流已用完全部等待时间，没有剩余时间执行解密（可适当调大主模型的「出图等待上限」）。")
            decrypt_config["wait_seconds"] = max(1, int(remaining) - 1)

        filename = Path(saved_path).name
        placeholders = {"latent": filename, "latent_file": filename, "latent_path": saved_path}
        logger.info(
            f"{req.log_prefix} 解密环节开始: model={decrypt_model_id}, latent={filename}, "
            f"剩余预算={'无限制' if remaining is None else f'{remaining:.1f}s'}"
        )
        try:
            client = ctx.client_factory(req.api_format)
            ok, result = await client.generate_image(
                prompt=req.description,
                model_config=decrypt_config,
                size="",
                max_retries=0,
                placeholders=placeholders,
            )
        except Exception as exc:  # noqa: BLE001
            return fail(f"调用解密模型异常：{exc!r}")
        if not ok:
            return fail(str(result or "解密模型返回失败").strip())

        artifact = getattr(client, "last_artifact", None)
        if isinstance(artifact, dict) and artifact.get("kind") == "latent":
            return fail("解密模型输出的仍是 latent 文件，请检查解密工作流最后是否用 SaveImage 输出图片。")

        req.resolved_image_data = result
        req.artifact_kind = "image"
        req.artifact_mime = ""
        req.artifact_filename = str(artifact.get("filename") or "") if isinstance(artifact, dict) else ""
        req.extras["decrypt_model"] = decrypt_model_id
        # 加密文件留到「写入总账成功」后再删除（plugin.py / trial.py 负责）；这里转交路径并清空对外保存路径
        req.extras["decrypted_latent_path"] = saved_path
        req.artifact_saved_path = ""
        logger.info(
            f"{req.log_prefix} 解密环节完成: 输出图片 {req.artifact_filename or '(未知文件名)'}"
        )
        return None

"""绘图后台任务；页面只收取短状态响应和有界图片分片。"""

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from typing import Literal

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import math
import os
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError

if TYPE_CHECKING:
    from ..host import ImageGenHost

logger = logging.getLogger("plugin.mais_art_journal.trial")
MAX_RESULT_BYTES = 32 * 1024 * 1024
CHUNK_SIZE = 240000  # Base64 分片独立落在宿主 512 KiB 返回预算内。
IMAGE_MIMES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}
_EXT_TO_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
_MIME_TO_EXT = {mime: ext for ext, mime in _EXT_TO_MIME.items()}


def _sniff_image_extension(raw: bytes, mime: str = "") -> str:
    """确定图片扩展名：先看记录的 mime，缺省/未知时按文件头 + PIL 兜底。

    2026-12-20：聊天室生图链路入账时 mime 可能是空的（ComfyUI 客户端不回填），
    旧逻辑直接报「图片格式不支持保存」⇒ 这里改成按真实字节识别。
    """
    key = str(mime or "").strip().lower()
    if key in _MIME_TO_EXT:
        return _MIME_TO_EXT[key]
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if raw.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    try:
        with Image.open(BytesIO(raw)) as image:
            fmt = str(image.format or "").upper()
    except Exception:  # noqa: BLE001
        return ""
    return {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}.get(fmt, "")


# Windows 原生「另存为」窗口（PowerShell WinForms）；参数走环境变量，结果写 UTF-8 文件，
# 避免中文路径在控制台代码页里乱码。
_SAVE_DIALOG_PS = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$dlg = New-Object System.Windows.Forms.SaveFileDialog
$dlg.Title = $env:MK_SAVE_TITLE
$dlg.Filter = $env:MK_SAVE_FILTER
$dlg.FileName = $env:MK_SAVE_NAME
$dlg.DefaultExt = $env:MK_SAVE_EXT
$dlg.AddExtension = $true
$dlg.OverwritePrompt = $true
$dlg.RestoreDirectory = $true
if ($env:MK_SAVE_INITDIR -and (Test-Path -LiteralPath $env:MK_SAVE_INITDIR)) {
  $dlg.InitialDirectory = $env:MK_SAVE_INITDIR
}
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.StartPosition = 'Manual'
$owner.Location = New-Object System.Drawing.Point(-32000, -32000)
$owner.Size = New-Object System.Drawing.Size(1, 1)
$owner.Opacity = 0
$owner.Show()
$result = $dlg.ShowDialog($owner)
$owner.Close()
$encoding = New-Object System.Text.UTF8Encoding($false)
if ($result -eq [System.Windows.Forms.DialogResult]::OK) {
  [System.IO.File]::WriteAllText($env:MK_SAVE_RESULT, $dlg.FileName, $encoding)
} else {
  [System.IO.File]::WriteAllText($env:MK_SAVE_RESULT, '', $encoding)
}
"""


def _ask_save_path(default_name: str, extension: str) -> str:
    """弹原生「另存为」窗口，返回用户选的路径；取消返回空串。"""
    if os.name != "nt":
        raise RuntimeError("保存窗口仅支持 Windows")
    ext = str(extension or ".png").lstrip(".").lower()
    labels = {"png": "PNG 图片", "jpg": "JPEG 图片", "webp": "WebP 图片", "gif": "GIF 图片"}
    label = labels.get(ext, ext.upper() + " 图片")
    others = "|".join(
        f"{labels[key]} (*.{key})|*.{key}" for key in ("png", "jpg", "webp", "gif") if key != ext
    )
    filter_text = f"{label} (*.{ext})|*.{ext}|{others}|所有文件 (*.*)|*.*"
    token = uuid.uuid4().hex
    script_file = Path(tempfile.gettempdir()) / f"mais_art_save_{token}.ps1"
    result_file = Path(tempfile.gettempdir()) / f"mais_art_save_{token}.txt"
    env = dict(os.environ)
    env.update({
        "MK_SAVE_TITLE": "保存图片",
        "MK_SAVE_FILTER": filter_text,
        "MK_SAVE_NAME": str(default_name or f"image.{ext}"),
        "MK_SAVE_EXT": ext,
        "MK_SAVE_INITDIR": str(TrialManager._downloads_dir()),
        "MK_SAVE_RESULT": str(result_file),
    })
    try:
        script_file.write_text(_SAVE_DIALOG_PS, encoding="utf-8")
        subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                "-File", str(script_file),
            ],
            env=env, timeout=180, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if not result_file.exists():
            raise RuntimeError("保存窗口未返回结果")
        return result_file.read_text(encoding="utf-8-sig").strip()
    finally:
        for path in (script_file, result_file):
            try:
                path.unlink()
            except OSError:
                pass


class TrialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    # 2026-12-25 D-24：优化后的最终提示词常超 2000 字（max_tokens=2048），放宽到 8000 避免重制被拦
    prompt: str = Field(min_length=1, max_length=8000, pattern=r"\S")
    model_id: str = Field(default="", max_length=100)
    size: str = Field(default="", max_length=30, pattern=r"^(?:[1-9][0-9]{1,4}x[1-9][0-9]{1,4})?$")
    optimize_prompt: bool = False
    prompt_language: Literal["zh", "en"] = "en"
    # 提示词风格：sfw → templates，nsfw → templates/NSFW（2026-12-20）
    prompt_style: Literal["sfw", "nsfw"] = "sfw"
    # 控制台绘图性别/年龄（2026-12-21）：下拉框值，空=交 LLM 自行判断
    prompt_gender: Literal["", "female", "male"] = ""
    prompt_age: Literal["", "child", "teen", "young", "middle", "elder"] = ""
    # 2026-12-22：控制台「出图等待上限」覆盖（秒）：缺省/None=跟随模型卡片；0=无限制
    wait_seconds: Optional[int] = Field(default=None, ge=0, le=600)
    # 2026-12-24：重制模式要覆盖的旧图记录 job_id（空=普通绘图，不覆盖）
    replace_job_id: str = Field(default="", max_length=40, pattern=r"^(?:[a-z0-9-]{1,40})?$")


@dataclass
class TrialJob:
    id: str
    request: TrialRequest
    started_at: float = field(default_factory=time.monotonic)
    state: str = "running"
    finished_at: Optional[float] = None
    error: str = ""
    model_id: str = ""
    size: str = ""
    image_base64: str = ""
    mime: str = ""
    kind: str = "image"
    filename: str = ""
    saved_path: str = ""
    size_bytes: int = 0
    original_prompt: str = ""
    final_prompt: str = ""
    prompt_context: str = "general"
    prompt_language: str = "en"
    prompt_style: str = "sfw"
    prompt_optimized: bool = False
    # 2026-12-30：控制台「快速绘图」角色栏的固定出场角色（冻结造型快照）；
    # 不放进 TrialRequest（避免每秒轮询的 snapshot 携带大段造型文本）。
    console_characters: List[Dict[str, str]] = field(default_factory=list)
    # 2026-12-30 图生图：参考图模式手加的参考图（data URI 列表，来自快速绘图临时上传；不持久化）
    reference_images: List[str] = field(default_factory=list)
    output_sha256: str = ""
    output_path: str = ""
    # 2026-12-24：重制后实际写入的历史记录 job_id（覆盖成功=旧图 job_id；否则=本次任务 id）
    replace_job_id: str = ""
    history_job_id: str = ""
    # 2026-12-25：重制成功后，聊天账本里同步切到新图的 message_id 列表（前端清缓存重绘用）
    replaced_message_ids: list[str] = field(default_factory=list)
    # 2026-12-25 D-22：本次随机 seed 入账（便于复刻）
    seed: Optional[int] = None
    # 2026-12-25：来源显式入账；控制台手动试画默认「控制台」，聊天出图随后由会话回填覆盖
    source_bot: str = ""
    source_chat: str = ""
    # 2026-12-28：不可变归属 ID（昵称可改可重名，媒体归属一律认 bot_id）
    bot_id: str = ""
    # 2027-01-01：聊天窗口放大窗「重制图片」发起的重制（成功后才跑一次 Bot 造型更新）
    from_chat: bool = False
    # 重制目标记录原先归属的 Bot（replace_job_id 对应 trial_history.bot_id，供造型写回定位）
    remake_bot_id: str = ""

    def snapshot(self) -> Dict[str, Any]:
        return {
            "id": self.id, "state": self.state, "error": self.error,
            "elapsed_seconds": round((self.finished_at or time.monotonic()) - self.started_at, 1),
            "model_id": self.model_id, "size": self.size,
            "mime": self.mime, "chunks": math.ceil(len(self.image_base64) / CHUNK_SIZE),
            "kind": self.kind, "filename": self.filename, "saved_path": self.saved_path,
            "size_bytes": self.size_bytes,
            "original_prompt": self.original_prompt,
            "final_prompt": self.final_prompt,
            "prompt_context": self.prompt_context,
            "prompt_language": self.prompt_language,
            "prompt_style": self.prompt_style,
            "prompt_optimized": self.prompt_optimized,
            "output_sha256": self.output_sha256,
            "output_path": self.output_path,
            "replace_job_id": self.replace_job_id,
            "history_job_id": self.history_job_id,
            "replaced_message_ids": list(self.replaced_message_ids),
            "seed": self.seed,
            "source_bot": self.source_bot or "控制台",
            "source_chat": self.source_chat or "",
            "reference_count": len(self.reference_images),
            "request": self.request.model_dump(),
        }


def _validate_image(data: bytes) -> str:
    if not data or len(data) > MAX_RESULT_BYTES:
        raise ValueError("生成图片超过 32 MB，无法在绘图页面预览。")
    with Image.open(BytesIO(data)) as image:
        if image.format not in IMAGE_MIMES or image.width * image.height > 40000000:
            raise ValueError("图片格式或尺寸不支持。")
        mime = IMAGE_MIMES[image.format]
        image.verify()
    return mime


def _prepare_result(value: str, kind: str = "image") -> tuple[str, str, int]:
    """校验试画结果：图片走 PIL 校验；latent 文件只校验大小并原样返回。"""
    if len(value) > 4 * math.ceil(MAX_RESULT_BYTES / 3):
        raise ValueError("生成结果超过 32 MB，无法在绘图页面传输。")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("生图服务未返回有效结果。") from exc
    if not data:
        raise ValueError("生图服务未返回有效结果。")
    if kind == "latent":
        if len(data) > MAX_RESULT_BYTES:
            raise ValueError("latent 文件超过 32 MB，无法在绘图页面传输。")
        return value, "application/octet-stream", len(data)
    return value, _validate_image(data), len(data)


class TrialManager:
    """每个插件实例最多一项绘图任务；提示词记录保存在插件数据目录。"""

    def __init__(self, plugin: "ImageGenHost") -> None:
        self.plugin = plugin
        self.job: Optional[TrialJob] = None
        self.task: Optional[asyncio.Task] = None
        self.closed = False
        self.history_path: Optional[Path] = None
        self._save_dialogs: Dict[str, Dict[str, Any]] = {}
        self._save_dialog_lock = threading.Lock()

    def _ensure_history(self) -> None:
        if self.history_path is None:
            self._init_history()

    # ── 图片本体外置（2026-12-28 架构纠正）──────────────────────────────
    # 共享目录与 trial_history.sqlite3 同在 workspace 级 maichat/artjournal_data 下，
    # 跨 Bot 唯一一份图片本体；SQL 只存内容寻址文件名（image_ref），不再存 BLOB。
    def _image_store_dir(self) -> Path:
        self._ensure_history()
        d = Path(self.history_path).resolve().parent / "images"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _store_image(self, raw: bytes, mime: str = "") -> str:
        if not raw:
            return ""
        ext = _sniff_image_extension(raw, mime) or ".png"
        name = f"{hashlib.sha256(raw).hexdigest()}{ext}"
        path = self._image_store_dir() / name
        if not (path.is_file() and path.stat().st_size == len(raw)):
            path.write_bytes(raw)
        return name

    def _load_image(self, image_ref: Any, legacy_blob: Any = None) -> bytes:
        ref = str(image_ref or "").strip()
        if ref and "/" not in ref and "\\" not in ref and ".." not in ref:
            path = self._image_store_dir() / ref
            return path.read_bytes() if path.is_file() else b""
        return bytes(legacy_blob or b"")

    def _image_ref_size(self, image_ref: Any, legacy_blob: Any = None) -> int:
        ref = str(image_ref or "").strip()
        if ref and "/" not in ref and "\\" not in ref and ".." not in ref:
            path = Path(self.history_path).resolve().parent / "images" / ref
            return path.stat().st_size if path.is_file() else 0
        return len(bytes(legacy_blob or b""))

    def _unlink_image_ref(self, image_ref: Any) -> None:
        """删记录时回收文件；内容寻址文件若仍被其它记录引用则保留。"""
        ref = str(image_ref or "").strip()
        if not ref or "/" in ref or "\\" in ref or ".." in ref:
            return
        path = Path(self.history_path).resolve().parent / "images" / ref
        try:
            conn = sqlite3.connect(self.history_path, timeout=5)
            try:
                still = conn.execute(
                    "SELECT 1 FROM trial_history WHERE image_ref = ? LIMIT 1", (ref,)
                ).fetchone()
            finally:
                conn.close()
            if still is None:
                path.unlink(missing_ok=True)
        except (sqlite3.Error, OSError):
            logger.exception("回收外置图片失败：%s", path)

    def _init_history(self) -> None:
        if self.history_path is None:
            self.history_path = Path(self.plugin.data_dir) / "trial_history.sqlite3"
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS trial_history ("
                "job_id TEXT PRIMARY KEY, created_at REAL NOT NULL, state TEXT NOT NULL, "
                "original_prompt TEXT NOT NULL, final_prompt TEXT NOT NULL, prompt_context TEXT NOT NULL, "
                "prompt_language TEXT NOT NULL DEFAULT 'en', prompt_optimized INTEGER NOT NULL DEFAULT 0, "
                "model_id TEXT NOT NULL, size TEXT NOT NULL, output_sha256 TEXT NOT NULL, "
                "output_path TEXT NOT NULL, error TEXT NOT NULL, image_data BLOB NOT NULL DEFAULT X'', "
                "image_mime TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'image', "
                "source_bot TEXT NOT NULL DEFAULT '伊伊-麦麦一号', "
                "source_chat TEXT NOT NULL DEFAULT '爸爸', seed INTEGER)"
            )
            columns = {row[1] for row in conn.execute("PRAGMA table_info(trial_history)")}
            additions = {
                "image_data": "BLOB NOT NULL DEFAULT X''",
                "image_ref": "TEXT NOT NULL DEFAULT ''",
                "image_mime": "TEXT NOT NULL DEFAULT ''",
                "kind": "TEXT NOT NULL DEFAULT 'image'",
                "prompt_language": "TEXT NOT NULL DEFAULT 'en'",
                "prompt_optimized": "INTEGER NOT NULL DEFAULT 0",
                "source_bot": "TEXT NOT NULL DEFAULT '伊伊-麦麦一号'",
                "source_chat": "TEXT NOT NULL DEFAULT '爸爸'",
                "bot_id": "TEXT NOT NULL DEFAULT ''",
                "seed": "INTEGER",
            }
            for name, definition in additions.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE trial_history ADD COLUMN {name} {definition}")
            # 2026-12-26：history() 按 created_at 倒序取最近 N 条、并按来源去重，
            #   而本表原先只有 job_id 主键 ⇒ 每次调用要全表扫描 + 排序（图片 BLOB
            #   与行同行，库已 60MB+）。补两条索引只改查询计划，不改任何结果。
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_trial_history_created"
                " ON trial_history(created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_trial_history_source"
                " ON trial_history(source_bot, source_chat)"
            )
            # 2026-12-25：清理旧代号与历史遗留表默认值的脏行（不再依赖列 DEFAULT）。
            #   控制台行来源聊天留空（来源聊天的下拉不放「控制台」，只由来源 Bot='控制台' 区分）；
            #   聊天行旧代号归「伊伊-麦麦一号」/「爸爸」。已标好的真实名字一律不动。
            conn.execute(
                "UPDATE trial_history SET source_bot = '控制台', source_chat = '' "
                "WHERE source_bot = '控制台' OR (job_id NOT LIKE 'api-%' AND "
                "(source_bot = 'Bot1' OR source_bot IS NULL OR source_bot = ''))"
            )
            conn.execute(
                "UPDATE trial_history SET source_bot = '伊伊-麦麦一号' "
                "WHERE source_bot IS NULL OR source_bot = '' OR source_bot = 'Bot1'"
            )
            conn.execute(
                "UPDATE trial_history SET source_chat = '爸爸' "
                "WHERE (source_chat IS NULL OR source_chat = '' "
                "OR source_chat = 'Bot1与爸爸的聊天流' OR source_chat LIKE '% ⇄ %') "
                "AND source_bot <> '控制台'"
            )
            # 2026-12-20：只保留「拿到了图片」的成品记录。旧版本失败时也会入账
            # （只有提示词、没有图片），这种半残数据没有任何意义 ⇒ 启动时顺手清掉。
            conn.execute(
                "DELETE FROM trial_history WHERE state <> 'ready' OR "
                "(length(image_ref) = 0 AND length(image_data) = 0)"
            )

    def _save_history(self, job: TrialJob) -> None:
        self._ensure_history()
        raw = base64.b64decode(job.image_base64, validate=True) if job.image_base64 else b""
        image_ref = self._store_image(raw, job.mime)
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            conn.execute(
                "INSERT INTO trial_history(job_id, created_at, state, original_prompt, final_prompt, "
                "prompt_context, prompt_language, prompt_optimized, model_id, size, output_sha256, output_path, error, image_data, image_ref, image_mime, kind, seed, source_bot, source_chat, bot_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(job_id) DO UPDATE SET state=excluded.state, original_prompt=excluded.original_prompt, "
                "final_prompt=excluded.final_prompt, prompt_context=excluded.prompt_context, "
                "prompt_language=excluded.prompt_language, prompt_optimized=excluded.prompt_optimized, "
                "model_id=excluded.model_id, size=excluded.size, output_sha256=excluded.output_sha256, "
                "output_path=excluded.output_path, error=excluded.error, image_data=excluded.image_data, "
                "image_ref=excluded.image_ref, image_mime=excluded.image_mime, kind=excluded.kind, seed=excluded.seed, "
                "source_bot=excluded.source_bot, source_chat=excluded.source_chat, bot_id=excluded.bot_id",
                (job.id, time.time(), job.state, job.original_prompt, job.final_prompt, job.prompt_context,
                 job.prompt_language, int(job.prompt_optimized), job.model_id, job.size, job.output_sha256,
                 job.output_path, job.error, b"", image_ref,
                 job.mime, job.kind, job.seed,
                 job.source_bot or "控制台", job.source_chat or "", str(job.bot_id or "")),
            )

    def update_history_source(
        self, job_id: str, source_bot: str = "", source_chat: str = "", bot_id: str = ""
    ) -> bool:
        """按真实会话回填一条历史记录的来源（只更新非空字段）。"""
        self._ensure_history()
        source_bot = str(source_bot or "").strip()
        source_chat = str(source_chat or "").strip()
        bot_id = str(bot_id or "").strip()
        sets: list[str] = []
        params: list = []
        if source_bot:
            sets.append("source_bot = ?")
            params.append(source_bot)
        if source_chat:
            sets.append("source_chat = ?")
            params.append(source_chat)
        if bot_id:
            sets.append("bot_id = ?")
            params.append(bot_id)
        if not sets or not job_id:
            return False
        params.append(str(job_id))
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            cur = conn.execute(
                f"UPDATE trial_history SET {', '.join(sets)} WHERE job_id = ?",
                tuple(params),
            )
            conn.commit()
            return bool(cur.rowcount)

    def sync_source_bot_name(self, bot_id: str, source_bot: str) -> int:
        """Bot 改名后，把它名下的生图历史（含待发送草稿）来源名同步成新名。

        2026-12-28：``source_bot`` 存的是写入当时的「角色名-实例名」快照（如
        「伊伊-麦麦二号」），Bot 改名（二号从拷贝一号时期的「伊伊」改成「尔尔」）
        后旧行不会自己更新 ⇒ 绘图页「来源Bot」下拉框残留旧名。改名时由
        ``service._sync_real_members`` 调本方法按稳定的 ``bot_id`` 精确刷新。
        """
        bot_id = str(bot_id or "").strip()
        source_bot = str(source_bot or "").strip()
        if not bot_id or not source_bot:
            return 0
        self._ensure_history()
        conn = sqlite3.connect(self.history_path, timeout=5)
        try:
            cur = conn.execute(
                "UPDATE trial_history SET source_bot = ? WHERE bot_id = ? AND source_bot <> ?",
                (source_bot, bot_id, source_bot),
            )
            conn.commit()
            updated = int(cur.rowcount or 0)
        finally:
            conn.close()
        # 待发送的傀儡配图草稿同样带着来源快照，转正时会写回 trial_history，一并改掉。
        draft_dir = Path(self.history_path).resolve().parent / "pending_puppet_images"
        if draft_dir.is_dir():
            for meta_path in draft_dir.glob("*.json"):
                try:
                    data = json.loads(meta_path.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    continue
                if str(data.get("bot_id") or "") != bot_id:
                    continue
                if str(data.get("source_bot") or "") == source_bot:
                    continue
                data["source_bot"] = source_bot
                try:
                    meta_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    continue
        return updated

    # ── 傀儡「替我想」配图草稿暂存（2026-12-25）────────────────────────────
    # 未点「发送消息」前图片只存这里，绝不留在 trial_history 正式生图历史里；
    # 用户真点发送消息发出该图时，按 SHA-256 匹配转正写回 trial_history 并删暂存。
    def _draft_dir(self) -> Path:
        self._ensure_history()
        d = Path(self.history_path).resolve().parent / "pending_puppet_images"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def shelve_to_draft(
        self, job_id: str, source_bot: str = "", source_chat: str = "", bot_id: str = ""
    ) -> bool:
        job_id = str(job_id or "").strip()
        if not job_id or not all(c in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in job_id):
            return False
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM trial_history WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                return False
            data = dict(row)
            raw = self._load_image(data.pop("image_ref", ""), data.pop("image_data", b""))
            if not raw:
                return False
            d = self._draft_dir()
            data["source_bot"] = source_bot or str(data.get("source_bot") or "控制台")
            data["source_chat"] = source_chat if source_chat is not None else str(data.get("source_chat") or "")
            if bot_id:
                data["bot_id"] = str(bot_id)
            (d / f"{job_id}.img").write_bytes(raw)
            (d / f"{job_id}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            conn.execute("DELETE FROM trial_history WHERE job_id = ?", (job_id,))
            conn.commit()
        # 顺手清理超过 24 小时仍未发送的草稿文件，避免磁盘悄悄膨胀
        try:
            cutoff = time.time() - 24 * 3600
            for f in d.glob("*.json"):
                if f.stat().st_mtime < cutoff:
                    stem = f.with_suffix("")
                    for ext in (".json", ".img"):
                        p = Path(str(stem) + ext)
                        if p.exists():
                            p.unlink()
        except Exception:  # noqa: BLE001
            pass
        return True

    def draft_image_info(self, job_id: str) -> Optional[Dict[str, Any]]:
        job_id = str(job_id or "").strip()
        if not job_id or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in job_id):
            return None
        d = self._draft_dir()
        jf = d / f"{job_id}.json"
        imf = d / f"{job_id}.img"
        if not jf.is_file() or not imf.is_file():
            return None
        try:
            meta = json.loads(jf.read_text(encoding="utf-8"))
            size = imf.stat().st_size
            if size <= 0:
                return None
            return {"size": size, "mime": str(meta.get("image_mime") or "image/png")}
        except Exception:  # noqa: BLE001
            return None

    def draft_image_chunk(self, job_id: str, index: int) -> Optional[str]:
        info = self.draft_image_info(job_id)
        if not info:
            return None
        raw = (self._draft_dir() / f"{str(job_id).strip()}.img").read_bytes()
        raw_size = len(raw)
        chunk_bytes = CHUNK_SIZE // 4 * 3
        start = index * chunk_bytes
        if start >= raw_size:
            return None
        end = min(start + chunk_bytes, raw_size)
        if end < raw_size:
            end -= (end - start) % 3
        if index == math.ceil(raw_size / chunk_bytes) - 1:
            end = raw_size
        return base64.b64encode(raw[start:end]).decode("ascii")

    def has_any_draft(self) -> bool:
        try:
            return any(self._draft_dir().glob("*.json"))
        except Exception:  # noqa: BLE001
            return False

    def commit_draft_by_sha256(self, sha256_hex: str) -> bool:
        target = str(sha256_hex or "").strip().lower()
        if len(target) != 64:
            return False
        d = self._draft_dir()
        for jf in d.glob("*.json"):
            try:
                meta = json.loads(jf.read_text(encoding="utf-8"))
                if str(meta.get("output_sha256") or "").lower() != target:
                    continue
                imf = jf.with_suffix(".img")
                raw = imf.read_bytes()
                job_id = jf.stem
                mime = str(meta.get("image_mime") or "image/png")
                image_ref = self._store_image(raw, mime)
                with sqlite3.connect(self.history_path, timeout=5) as conn:
                    conn.execute(
                        "INSERT INTO trial_history(job_id, created_at, state, original_prompt, final_prompt, "
                        "prompt_context, prompt_language, prompt_optimized, model_id, size, output_sha256, output_path, error, "
                        "image_data, image_ref, image_mime, kind, seed, source_bot, source_chat, bot_id) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (job_id, time.time(), "ready",
                         str(meta.get("original_prompt") or ""), str(meta.get("final_prompt") or ""),
                         str(meta.get("prompt_context") or "roleplay"),
                         str(meta.get("prompt_language") or "en"), int(meta.get("prompt_optimized") or 0),
                         str(meta.get("model_id") or ""), str(meta.get("size") or ""),
                         target, str(meta.get("output_path") or ""), "",
                         b"", image_ref, mime,
                         str(meta.get("kind") or "image"),
                         meta.get("seed"),
                         str(meta.get("source_bot") or "控制台"), str(meta.get("source_chat") or ""),
                         str(meta.get("bot_id") or "")),
                    )
                    conn.commit()
                jf.unlink(missing_ok=True)
                imf.unlink(missing_ok=True)
                logger.info("傀儡替我想配图已随消息发送，正式写入生图历史 job_id=%s", job_id)
                return True
            except Exception:  # noqa: BLE001
                logger.exception("转正替我想草稿图片失败：%s", jf)
        return False

    def _replace_history(self, target_job_id: str, job: TrialJob) -> tuple[bool, str]:
        """重制：用新图与本次生成信息覆盖旧记录（保留旧 job_id / 创建时间 / 来源）。

        返回 ``(是否覆盖成功, 被覆盖前旧图的 SHA-256)``；旧哈希用于同步聊天账本媒体引用。
        """
        self._ensure_history()
        raw = base64.b64decode(job.image_base64, validate=True) if job.image_base64 else b""
        image_ref = self._store_image(raw, job.mime)
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            old_row = conn.execute(
                "SELECT output_sha256, image_ref, image_data FROM trial_history WHERE job_id = ?",
                (target_job_id,),
            ).fetchone()
            old_sha = str(old_row[0] or "").strip().lower() if old_row else ""
            old_ref = str(old_row[1] or "") if old_row else ""
            if old_row and len(old_sha) != 64:
                legacy = self._load_image(old_ref, old_row[2])
                if legacy:
                    old_sha = hashlib.sha256(legacy).hexdigest()
            cursor = conn.execute(
                "UPDATE trial_history SET state=?, original_prompt=?, final_prompt=?, prompt_context=?, "
                "prompt_language=?, prompt_optimized=?, model_id=?, size=?, output_sha256=?, output_path=?, "
                "error=?, image_data=?, image_ref=?, image_mime=?, kind=?, seed=? WHERE job_id=?",
                (job.state, job.original_prompt, job.final_prompt, job.prompt_context,
                 job.prompt_language, int(job.prompt_optimized), job.model_id, job.size,
                 job.output_sha256, job.output_path, job.error, b"", image_ref, job.mime, job.kind,
                 job.seed, target_job_id),
            )
        if cursor.rowcount > 0 and old_ref and old_ref != image_ref:
            self._unlink_image_ref(old_ref)
        return cursor.rowcount > 0, old_sha

    def record_api_result(self, result: Dict[str, Any], prompt: str) -> str:
        """聊天室生图结果入总账；**只有拿到图片的成功结果才入账**。

        失败 / 没有图片 ⇒ 返回空串，不写库（避免「生图记录」里出现只有提示词、
        点开却没有图片的半残记录）。
        """
        image_base64 = str(result.get("image_base64") or "")
        if not result.get("success") or not image_base64:
            return ""
        job_id = f"api-{uuid.uuid4().hex}"
        original = str(result.get("original_prompt") or prompt)
        final = str(result.get("final_prompt") or original)
        job = TrialJob(
            job_id, TrialRequest(prompt=str(prompt)[:8000]), state="ready",
            original_prompt=original, final_prompt=final,
            prompt_context=str(result.get("prompt_context") or "roleplay"),
            prompt_language=str(result.get("prompt_language") or "en"),
            prompt_optimized=bool(result.get("prompt_optimized")),
            model_id=str(result.get("model_id") or ""), size=str(result.get("size") or ""),
            image_base64=image_base64, mime=str(result.get("mime") or ""),
            kind=str(result.get("artifact_type") or "image"),
            filename=str(result.get("filename") or ""), saved_path=str(result.get("saved_path") or ""),
            output_path=str(result.get("saved_path") or ""),
            error="", finished_at=time.monotonic(),
            seed=(int(result["seed"]) if result.get("seed") is not None else None),
        )
        try:
            raw_bytes = base64.b64decode(image_base64, validate=True)
            job.output_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        except (ValueError, binascii.Error):
            return ""
        # mime 缺失时按真实字节补上，生图记录预览 / 保存都靠它判断格式。
        if str(job.mime or "").strip().lower() not in _MIME_TO_EXT:
            extension = _sniff_image_extension(raw_bytes, "")
            job.mime = _EXT_TO_MIME.get(extension, job.mime)
        self._save_history(job)
        return job_id

    def history(
        self, limit: int = 100, source_bot: str = "", source_chat: str = "", bot_id: str = ""
    ) -> Dict[str, Any]:
        """读取生图历史 + 来源筛选选项。

        2026-12-28：来源 Bot **一律按 `bot_id` 认**（宿主 registry 的 32 位 id，不可变、
        全局唯一）；「人设名-实例名」只是显示标签，同名/改名都不影响筛选与分组。
        ``bot_id`` 取值：空 = 全部；``__console__`` = 控制台；``legacy:<旧名>`` = 无
        bot_id 的老数据（仅兼容历史库）；其余 = 精确 bot_id。
        """
        self._ensure_history()
        try:
            limit = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            limit = 100
        source_bot = str(source_bot or "").strip()
        source_chat = str(source_chat or "").strip()
        bot_key = str(bot_id or "").strip()
        where = "WHERE state = 'ready' AND (length(image_ref) > 0 OR length(image_data) > 0)"
        params: list = []
        if bot_key:
            if bot_key == "__console__":
                where += " AND COALESCE(bot_id, '') = '' AND (COALESCE(source_bot, '') = '' OR source_bot = '控制台')"
            elif bot_key.startswith("legacy:"):
                where += " AND COALESCE(bot_id, '') = '' AND source_bot = ?"
                params.append(bot_key[len("legacy:"):])
            else:
                where += " AND bot_id = ?"
                params.append(bot_key)
        elif source_bot:
            where += " AND source_bot = ?"
            params.append(source_bot)
        if source_chat:
            where += " AND source_chat = ?"
            params.append(source_chat)
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT job_id, created_at, state, original_prompt, final_prompt, prompt_context, "
                "model_id, size, output_sha256, output_path, error, image_mime, kind, "
                "prompt_language, prompt_optimized, source_bot, source_chat, seed, bot_id, "
                "image_ref, length(image_data) AS legacy_size "
                f"FROM trial_history {where} ORDER BY created_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
            # 筛选项始终取全表去重值，避免筛选后下拉框把可选项清空。
            # 2026-12-26：原来是 3 条 DISTINCT / GROUP BY 各扫一遍全表；改成 1 条
            #   DISTINCT(bot_id, source_bot, source_chat) 后在 Python 里拆出三份结果。
            triples = [
                (str(r[0] or ""), str(r[1] or ""), str(r[2] or ""))
                for r in conn.execute(
                    "SELECT DISTINCT bot_id, source_bot, source_chat FROM trial_history"
                ).fetchall()
            ]

        def _key_of(bid: str, sbot: str) -> str:
            bid = str(bid or "").strip()
            sbot = str(sbot or "").strip()
            if bid:
                return bid
            if not sbot or sbot == "控制台":
                return "__console__"
            return "legacy:" + sbot

        bot_keys = sorted({_key_of(b, _s) for b, _s, _c in triples})
        bot_names: dict = {}
        for bid, sbot, _c in triples:
            k = _key_of(bid, sbot)
            if k == "__console__":
                bot_names[k] = "控制台"
            elif sbot and k not in bot_names:
                bot_names[k] = sbot
        chats = sorted({c for _b, _s, c in triples if c and c != "控制台"})
        # 2026-12-25：来源 Bot → 该 Bot 真实聊过的目标列表（联动筛选，杜绝「自己和自己聊」的选项）
        by_bot: dict = {}
        for bot_v, chat_v in sorted(
            {(k, c) for b, s, c in triples for k in [_key_of(b, s)]
             if k != "__console__" and c and c != "控制台"},
            key=lambda item: item[1],
        ):
            by_bot.setdefault(bot_v, []).append(chat_v)
        # 后端兜底去重（防历史脏值在显示名映射后重复）
        chats = list(dict.fromkeys("爸爸" if (not c or c == "Bot1与爸爸的聊天流" or " ⇄ " in c) else c for c in chats))
        items = []
        for row in rows:
            item = dict(row)
            item["image_size"] = self._image_ref_size(
                item.pop("image_ref", ""), item.pop("legacy_size", 0)
            )
            items.append(item)
        return {"success": True, "items": items,
                "sources": {"bots": bot_keys, "bot_names": bot_names, "chats": chats, "by_bot": by_bot}}

    def start(
        self, payload: str, request_id: str, characters: str = "",
        reference_uploads: str = "", from_chat: bool = False,
    ) -> Dict[str, Any]:
        if self.closed:
            return {"success": False, "error": "绘图页面已停止。"}
        if len(request_id) != 32 or any(char not in "0123456789abcdef" for char in request_id):
            return {"success": False, "error": "绘图请求编号无效。"}
        self._ensure_history()
        # 请求回执遗失后的同编号重试只返回原任务，避免重复调用付费后端。
        if self.job and self.job.id == request_id:
            return {"success": True, "job": self.job.snapshot()}
        if self.job and self.job.state == "running":
            return {"success": False, "error": "已有一项绘图正在生成。", "job": self.job.snapshot()}
        from ..console_characters import parse_console_characters

        console_cast, cast_error = parse_console_characters(characters)
        if cast_error:
            return {"success": False, "error": cast_error}
        # 2026-12-30 图生图：参考图模式（手加的参考图）——从临时上传 id 解析 data URI；
        # 有参考图时性别 / 年龄 / 添加角色全部抛开（后端不参考）。
        ref_uris: List[str] = []
        ref_raw = str(reference_uploads or "").strip()
        if ref_raw:
            try:
                ref_ids = json.loads(ref_raw)
                if not isinstance(ref_ids, list):
                    ref_ids = [ref_ids]
            except Exception:  # noqa: BLE001
                ref_ids = [part.strip() for part in ref_raw.split(",") if part.strip()]
            resolver = getattr(self.plugin, "quick_ref_resolve", None)
            if not callable(resolver):
                return {"success": False, "error": "参考图上传功能不可用"}
            ref_uris, ref_err = resolver(ref_ids)
            if ref_err:
                return {"success": False, "error": ref_err}
            if ref_uris:
                console_cast = []
        source_bot_id = ""
        try:
            if len(payload.encode("utf-8")) > 16384:
                raise ValueError("绘图描述过长。")
            request = TrialRequest.model_validate_json(payload)
            if request.model_id and not any(model.id == request.model_id for model in self.plugin.config.models.items):
                raise ValueError("模型尚未保存，请先保存模型配置。")
            if request.replace_job_id:
                with sqlite3.connect(self.history_path, timeout=5) as conn:
                    target = conn.execute(
                        "SELECT bot_id FROM trial_history WHERE job_id = ? "
                        "AND (length(image_ref) > 0 OR length(image_data) > 0)",
                        (request.replace_job_id,),
                    ).fetchone()
                if target is None:
                    raise ValueError("要重制的图片已不存在，请重新选择图片。")
                source_bot_id = str(target[0] or "") if target is not None else ""
        except ValidationError:
            return {"success": False, "error": "绘图参数无效，请检查描述和尺寸。"}
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        # 2026-12-21：final_prompt 初始留空——它代表 LLM 优化后的结果，必须等 _generate 回填。
        # 之前填 request.prompt 会让「最终提示词」在开始绘图瞬间就显示原样输入，误导用户。
        self.job = TrialJob(
            request_id, request, original_prompt=request.prompt, final_prompt="",
            prompt_language=request.prompt_language, prompt_style=request.prompt_style,
            replace_job_id=request.replace_job_id,
            console_characters=console_cast,
            reference_images=list(ref_uris or []),
            from_chat=bool(from_chat and request.replace_job_id),
            remake_bot_id=source_bot_id if request.replace_job_id else "",
        )
        # 2026-12-20：不再在启动时先写一条空图片记录；只有拿到图片才入账（见 _generate）。
        self.task = asyncio.create_task(self._generate(self.job), name=f"mais-art:trial:{request_id}")
        return {"success": True, "job": self.job.snapshot()}

    def _request_wait_unlimited(self, request: TrialRequest) -> bool:
        """本次绘图是否无等待上限（控制台覆盖 0，或未覆盖且模型卡片 wait_seconds=0）。"""
        if request.wait_seconds is not None:
            return int(request.wait_seconds) == 0
        try:
            from ..config import get_model_config
            cfg = get_model_config(self.plugin, request.model_id or "") or {}
            return float(cfg.get("wait_seconds", 120) or 0) <= 0
        except Exception:  # noqa: BLE001
            return False

    async def _generate(self, job: TrialJob) -> None:
        latent_path = ""
        try:
            # 包含排队、图像下载与结果校验；后台任务不能因页面 RPC 时限而中断。
            # 2026-12-22：出图等待上限=0（无限制）时不再套 660 秒外层超时。
            outer_timeout = None if self._request_wait_unlimited(job.request) else 660
            async with asyncio.timeout(outer_timeout):
                has_refs = bool(job.reference_images)
                ref_images = list(job.reference_images or [])
                # 2027-01-01：聊天窗口放大窗发起的重制（from_chat）没手动带图时，
                # 沿用原图归属 Bot 私人造型里的参考图，别让需要参考图的工作流误报缺图。
                if not ref_images and job.from_chat:
                    loader = getattr(self.plugin, "chat_ref_images_for_bot", None)
                    if callable(loader):
                        try:
                            ref_images = list(await loader(str(job.remake_bot_id or "")) or [])[:5]
                        except Exception:  # noqa: BLE001
                            logger.exception("聊天图片重制：读取 Bot 私人造型参考图失败，job_id=%s", job.id)
                            ref_images = []
                    if ref_images:
                        logger.info(
                            "聊天图片重制：沿用 Bot 私人造型参考图 %d 张（job_id=%s bot=%s）",
                            len(ref_images), job.id, str(job.remake_bot_id or "")[-6:] or "?",
                        )
                result = await self.plugin.api_generate_image(
                    prompt=job.request.prompt, model_id=job.request.model_id,
                    size=job.request.size, optimize_prompt=job.request.optimize_prompt,
                    prompt_language=job.request.prompt_language,
                    prompt_style=job.request.prompt_style,
                    prompt_gender="" if has_refs else job.request.prompt_gender,
                    prompt_age="" if has_refs else job.request.prompt_age,
                    wait_seconds=job.request.wait_seconds,
                    console_characters=[] if has_refs else list(job.console_characters or []),
                    reference_images=ref_images or None,
                    record_history=False,
                )
                if not result.get("success"):
                    job.original_prompt = str(result.get("original_prompt") or job.original_prompt)
                    job.final_prompt = str(result.get("final_prompt") or job.original_prompt)
                    job.prompt_context = str(result.get("prompt_context") or "general")
                    job.prompt_language = str(result.get("prompt_language") or "en")
                    job.prompt_style = str(result.get("prompt_style") or job.prompt_style)
                    job.prompt_optimized = bool(result.get("prompt_optimized"))
                    job.error = str(result.get("error") or "绘图失败，请检查模型配置。")[:1000]
                    job.state = "failed"
                    return
                job.original_prompt = str(result.get("original_prompt") or job.original_prompt)
                job.final_prompt = str(result.get("final_prompt") or job.original_prompt)
                job.prompt_context = str(result.get("prompt_context") or "general")
                job.prompt_language = str(result.get("prompt_language") or "en")
                job.prompt_style = str(result.get("prompt_style") or job.prompt_style)
                job.prompt_optimized = bool(result.get("prompt_optimized"))
                job.seed = int(result["seed"]) if result.get("seed") is not None else None
                kind = str(result.get("artifact_type") or "image")
                job.image_base64, job.mime, job.size_bytes = await asyncio.to_thread(
                    _prepare_result, result["image_base64"], kind
                )
                job.output_sha256 = hashlib.sha256(base64.b64decode(job.image_base64, validate=True)).hexdigest()
                job.kind = kind
                job.filename = str(result.get("filename") or "")
                job.saved_path = str(result.get("saved_path") or "")
                job.output_path = str(job.saved_path or "")
                latent_path = str(result.get("latent_path") or "")
                job.model_id = str(result.get("model_id") or job.request.model_id or "")
                job.size = str(result.get("size") or job.request.size or "")
                job.state = "ready"
        except asyncio.CancelledError:
            job.state = "cancelled"
            raise
        except TimeoutError:
            job.state = "failed"
            job.error = "本次绘图超过等待时限。"
        except (ValueError, OSError):
            logger.exception("绘图结果不是可预览的图片")
            job.state = "failed"
            job.error = "生图服务返回的结果无法预览，请检查文件格式及大小。"
        except Exception:
            logger.exception("绘图后台任务失败")
            job.state = "failed"
            job.error = "绘图失败，请查看插件日志。"
        finally:
            job.finished_at = time.monotonic()
            # 2026-12-20：只有「拿到了图片」的成品才入账；失败/取消不写库，
            # 免得「生图记录」里出现只有提示词、没有图片的半残数据。
            saved = False
            if job.state == "ready" and job.image_base64:
                try:
                    # 2026-12-24：重制模式 → 先把新图覆盖到旧图同一 job_id 记录；
                    # 旧记录在生成期间已被删除时，退回普通入账（新的 job_id）。
                    replaced = False
                    old_sha = ""
                    if job.replace_job_id:
                        replaced, old_sha = self._replace_history(job.replace_job_id, job)
                    if replaced:
                        job.history_job_id = job.replace_job_id
                        saved = True
                        # 2026-12-25：聊天账本里外置的旧图副本同步切成新图，否则聊天窗一直显示旧图
                        if job.kind == "image" and old_sha and job.output_sha256 and old_sha != job.output_sha256:
                            try:
                                raw = base64.b64decode(job.image_base64, validate=True)
                                prompt_json = json.dumps(
                                    {"original": job.original_prompt, "final": job.final_prompt},
                                    ensure_ascii=False,
                                )
                                synced = self.plugin.replace_chat_image_media(
                                    old_sha, raw, job.mime, prompt_json
                                )
                                job.replaced_message_ids = list(synced or [])
                            except Exception:  # noqa: BLE001
                                logger.exception("重制后同步聊天窗口图片失败，job_id=%s", job.id)
                    else:
                        self._save_history(job)
                        job.history_job_id = job.id
                        saved = True
                except (OSError, sqlite3.Error):
                    logger.exception("绘图任务提示词留档失败，job_id=%s", job.id)
            # 2027-01-01：聊天窗口放大窗发起的重制成功 ⇒ 通知聊天室服务跑一次
            # 「提示词判是否画自己 → 新图造型分析 → 写回该 Bot 私人造型（随剧情变化）」。
            # 控制台手动重制 / 普通绘图不带 from_chat ⇒ 不触发。
            if saved and job.state == "ready" and job.from_chat and job.kind == "image" and job.image_base64:
                try:
                    mime = str(job.mime or "image/png").strip().lower()
                    if not mime.startswith("image/"):
                        mime = "image/png"
                    image_uri = f"data:{mime};base64,{job.image_base64}"
                    prompt_text = str(job.final_prompt or job.original_prompt or job.request.prompt or "")
                    notifier = getattr(self.plugin, "notify_chat_remake_appearance", None)
                    if callable(notifier):
                        notifier(
                            bot_id=str(job.remake_bot_id or ""),
                            job_id=str(job.history_job_id or job.id),
                            prompt=prompt_text,
                            image_uri=image_uri,
                            prompt_style=str(job.prompt_style or "sfw"),
                        )
                    else:
                        logger.warning("聊天重制图后未找到造型更新通知入口，job_id=%s", job.id)
                except Exception:  # noqa: BLE001
                    logger.exception("聊天重制图后启动造型更新失败，job_id=%s", job.id)
            # 写入总账成功后才删除解密前的加密文件；失败只记日志，不影响已入账结果。
            if saved and job.kind == "image" and latent_path:
                try:
                    Path(latent_path).unlink()
                    logger.info("已删除加密文件: %s", latent_path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.warning("删除加密文件失败（不影响已入账结果）: %s: %s", latent_path, exc)

    def status(self, job_id: str = "") -> Dict[str, Any]:
        if job_id and (not self.job or self.job.id != job_id):
            return {"success": False, "error": "绘图任务已失效，请重新绘图。"}
        return {"success": True, "job": self.job.snapshot() if self.job else {"state": "idle"}}

    def chunk(self, job_id: str, index: int) -> Dict[str, Any]:
        if not self.job or self.job.id != job_id or self.job.state != "ready":
            return {"success": False, "error": "绘图结果已失效。"}
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < math.ceil(len(self.job.image_base64) / CHUNK_SIZE):
            return {"success": False, "error": "图片分片编号无效。"}
        offset = index * CHUNK_SIZE
        return {"success": True, "data": self.job.image_base64[offset:offset + CHUNK_SIZE]}

    @staticmethod
    def _downloads_dir() -> Path:
        if os.name == "nt":
            try:
                import winreg
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
                ) as key:
                    raw, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
                directory = Path(os.path.expandvars(str(raw or ""))).expanduser()
                if directory.is_dir():
                    return directory.resolve()
            except OSError:
                logger.warning("读取系统下载目录失败，回退到用户目录")
        downloads = Path.home() / "Downloads"
        return (downloads if downloads.is_dir() else Path.home()).resolve()

    def save_image(self, job_id: str, choose_path: bool = False) -> Dict[str, Any]:
        """保存生图记录里的图片。

        ``choose_path=True``：在后台弹出系统「另存为」窗口让用户自己选路径，
        本次调用只返回 ``pending`` + ``dialog_id``，结果由 ``save_dialog_status`` 轮询
        （宿主页面 action 有 11 秒硬超时，不能同步等用户选完）。
        ``choose_path=False``：沿用旧行为，直接存到系统下载目录。
        """
        if not job_id or len(job_id) > 40 or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-" for char in job_id):
            return {"success": False, "error": "绘图历史编号无效。"}
        self._ensure_history()
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            row = conn.execute(
                "SELECT image_ref, image_data, image_mime, kind FROM trial_history WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            return {"success": False, "error": "这条记录没有可保存的图片。"}
        if str(row[3] or "image") != "image":
            return {"success": False, "error": "当前产物不是可保存的图片。"}
        raw = self._load_image(row[0], row[1])
        if not raw:
            return {"success": False, "error": "这条记录没有可保存的图片。"}
        extension = _sniff_image_extension(raw, str(row[2] or ""))
        if not extension:
            return {"success": False, "error": "图片格式不支持保存。"}
        if choose_path:
            return self._start_save_dialog(job_id, raw, extension)
        try:
            downloads = self._downloads_dir()
            downloads.mkdir(parents=True, exist_ok=True)
            target = downloads / f"mais_art_{uuid.uuid4().hex[:12]}{extension}"
            target.write_bytes(raw)
        except OSError:
            logger.exception("保存绘图图片到下载目录失败，job_id=%s", job_id)
            return {"success": False, "error": "保存失败，请检查下载目录权限。"}
        return {"success": True, "path": str(target)}

    def _start_save_dialog(self, job_id: str, raw: bytes, extension: str) -> Dict[str, Any]:
        """后台线程弹系统保存窗口；同一时刻只允许一个保存窗口。"""
        with self._save_dialog_lock:
            for existing in self._save_dialogs.values():
                if existing.get("state") == "pending":
                    return {"success": False, "error": "已有一个保存窗口打开，请先完成或关闭它。"}
            dialog_id = "dlg-" + uuid.uuid4().hex[:16]
            dialog: Dict[str, Any] = {
                "id": dialog_id, "job_id": job_id, "state": "pending",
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
        default_name = f"mais_art_{uuid.uuid4().hex[:12]}{extension}"
        threading.Thread(
            target=self._run_save_dialog, args=(dialog, raw, extension, default_name),
            daemon=True, name=f"mais-art:save-dialog:{dialog_id}",
        ).start()
        return {"success": True, "pending": True, "dialog_id": dialog_id}

    def _run_save_dialog(self, dialog: Dict[str, Any], raw: bytes, extension: str, default_name: str) -> None:
        try:
            chosen = _ask_save_path(default_name, extension)
        except subprocess.TimeoutExpired:
            dialog["state"] = "failed"
            dialog["error"] = "保存窗口等待超时，已取消。"
            return
        except Exception:  # noqa: BLE001
            logger.exception("打开保存窗口失败，job_id=%s", dialog.get("job_id"))
            dialog["state"] = "failed"
            dialog["error"] = "无法打开保存窗口，请查看插件日志。"
            return
        if not chosen:
            dialog["state"] = "cancelled"
            return
        try:
            target = Path(chosen)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        except OSError:
            logger.exception("保存图片到所选路径失败：%s", chosen)
            dialog["state"] = "failed"
            dialog["error"] = "保存失败，请检查目标路径是否可写。"
            return
        dialog["path"] = str(target)
        dialog["state"] = "done"

    def save_dialog_status(self, dialog_id: str = "") -> Dict[str, Any]:
        with self._save_dialog_lock:
            if dialog_id:
                dialog = self._save_dialogs.get(dialog_id)
            else:
                dialog = max(self._save_dialogs.values(), key=lambda item: item["started_at"], default=None)
        if dialog is None:
            return {"success": False, "error": "保存窗口已失效。"}
        return {"success": True, "dialog": dict(dialog)}

    def delete_image(self, job_id: str) -> Dict[str, Any]:
        if not job_id or len(job_id) > 40 or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-" for char in job_id):
            return {"success": False, "error": "绘图历史编号无效。"}
        self._ensure_history()
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            row = conn.execute(
                "SELECT image_ref, output_sha256 FROM trial_history WHERE job_id = ? "
                "AND (length(image_ref) > 0 OR length(image_data) > 0)",
                (job_id,),
            ).fetchone()
            if row is None:
                return {"success": False, "error": "这条记录没有可删除的图片。"}
            conn.execute("DELETE FROM trial_history WHERE job_id = ?", (job_id,))
        self._unlink_image_ref(row[0])
        # 2026-12-30：来自 Bot 的生图记录被删时，同步撤下聊天账本里引用同一张图
        # （output_sha256 == 聊天消息 emoji_media_id）的图片气泡，避免「控制台删了、
        # 聊天窗口还挂着」。控制台自己生成的图不在聊天账本里，removed=0 属正常。
        chat_removed = 0
        digest = str(row[1] or "").strip().lower()
        if len(digest) == 64:
            try:
                removed = self.plugin.remove_chat_image_messages(digest) or {}
                chat_removed = int(removed.get("removed") or 0)
            except Exception:  # noqa: BLE001
                logger.exception("同步删除聊天图片气泡失败，job_id=%s", job_id)
        if self.job and (self.job.id == job_id or self.job.history_job_id == job_id):
            self.job.image_base64 = ""
            self.job.mime = ""
            self.job.size_bytes = 0
        return {"success": True, "chat_removed": chat_removed}

    def history_item(self, job_id: str) -> Dict[str, Any]:
        if not job_id or len(job_id) > 40 or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-" for char in job_id):
            return {"success": False, "error": "绘图历史编号无效。"}
        self._ensure_history()
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT job_id, created_at, state, original_prompt, final_prompt, prompt_context, "
                "model_id, size, output_sha256, output_path, error, image_mime, kind, "
                "prompt_language, prompt_optimized, source_bot, source_chat, seed, "
                "image_ref, length(image_data) AS legacy_size "
                "FROM trial_history WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            return {"success": False, "error": "绘图历史记录不存在。"}
        item = dict(row)
        item["image_size"] = self._image_ref_size(
            item.pop("image_ref", ""), item.pop("legacy_size", 0)
        )
        return {"success": True, "item": item}

    def find_history_by_sha(self, sha256_hex: str) -> Dict[str, Any]:
        """2027-01-01：按图片 SHA-256 反查最近一条生图记录 job_id（聊天图片「重制图片」用）。"""
        digest = str(sha256_hex or "").strip().lower()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            return {"success": False, "error": "图片指纹无效。"}
        self._ensure_history()
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            row = conn.execute(
                "SELECT job_id FROM trial_history WHERE lower(output_sha256) = ? "
                "AND state = 'ready' AND (length(image_ref) > 0 OR length(image_data) > 0) "
                "ORDER BY created_at DESC LIMIT 1",
                (digest,),
            ).fetchone()
        if row is None or not str(row[0] or "").strip():
            return {"success": False, "error": "生图记录里找不到这张图片（可能已被删除）。"}
        return {"success": True, "job_id": str(row[0] or "")}

    def history_result(self, job_id: str, index: int) -> Dict[str, Any]:
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            return {"success": False, "error": "图片分片编号无效。"}
        self._ensure_history()
        with sqlite3.connect(self.history_path, timeout=5) as conn:
            row = conn.execute(
                "SELECT image_ref, image_data FROM trial_history WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            return {"success": False, "error": "绘图历史记录不存在。"}
        raw = self._load_image(row[0], row[1])
        raw_size = len(raw)
        chunk_bytes = CHUNK_SIZE // 4 * 3
        start = index * chunk_bytes
        if start >= raw_size:
            return {"success": False, "error": "图片分片编号无效。"}
        end = min(start + chunk_bytes, raw_size)
        if end < raw_size:
            end -= (end - start) % 3
        encoded = base64.b64encode(raw[start:end]).decode("ascii")
        if index == math.ceil(raw_size / chunk_bytes) - 1:
            encoded = base64.b64encode(raw[start:raw_size]).decode("ascii")
        return {"success": True, "data": encoded}

    async def cancel(self, job_id: str) -> Dict[str, Any]:
        if not self.job or self.job.id != job_id:
            return {"success": False, "error": "绘图任务已失效。"}
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            # 任务尚未获调度就被取消时，协程中的 finally 不会执行。
            if self.job.state == "running":
                self.job.state = "cancelled"
                self.job.finished_at = time.monotonic()
        return self.status(job_id)

    async def close(self) -> None:
        self.closed = True
        if self.job:
            await self.cancel(self.job.id)
        self.job = None
        self.task = None

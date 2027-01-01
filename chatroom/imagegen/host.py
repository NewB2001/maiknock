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
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

import tomlkit

from .config.migration import normalize_config_for_upgrade
from .config.models import MaisArtConfig
from .config.ui_schema import build_config_ui
from .utils.appearance import FIELDS as APPEARANCE_FIELDS
from .utils.appearance import decide as decide_appearance
from .utils.appearance import merge_values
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

    def _record_chat_appearance_decision(self, description: str, is_self: Optional[bool]) -> None:
        """2027-01-01：记下生图前「是不是画自己」的判定（True/False/None=判不出），
        供生图收尾的「本幕造型分析」保持一致：只有这里判成 True（造型已注入提示词）时，
        才允许按本次出图写回造型五要素 / 替换参考图；判 False 或判不出 ⇒ 收尾一律不按图写回。
        按台词文本存（同一条流并发时各存各的），只留最近 20 条。
        """
        key = str(description or "").strip()
        if not key:
            return
        store = getattr(self._plugin, "_chat_appearance_decisions", None)
        if not isinstance(store, dict):
            store = {}
            try:
                setattr(self._plugin, "_chat_appearance_decisions", store)
            except Exception:  # noqa: BLE001
                return
        store[key] = {"is_self": is_self, "at": time.time()}
        if len(store) > 20:
            for old in sorted(store, key=lambda k: store[k].get("at", 0))[: len(store) - 20]:
                store.pop(old, None)

    async def resolve_appearance(self, description: str, prompt_style: str = "") -> Optional[Dict[str, str]]:
        """这次生图若在画 Bot 自己 ⇒ 返回要套用的五要素（只读，不写回任何数据）；否则 None。

        口径（需求文档《人物造型窗口》）：
        - 是不是画自己交给 LLM 判断（§10）；不是 / 判断失败 ⇒ 完全不碰窗口。
        - 窗口有值就沿用，剧情明确变了才换新值；窗口为空的字段由 LLM 从画面描述里提取
          （2026-12-29：不再从人格设定【】里提取，也不再从词表随机兜底）。
        2026-12-30 图生图 P5：**收窄为只读** —— 不再写回人物造型窗口 / 参考图；
        写回全部交给生图结束后的「本幕造型分析」（service.finish_bot_image_scene / _async_chat_appearance）。

        2026-12-21：读写统一走 ``character_appearance``（member_id 主键）——
        弹窗手动改 / 聊天自动更新写的是新表，这里若还读旧表 bot_appearance，
        用户在弹窗里改的造型生图链路就读不到（两边只在启动时迁移一次）。
        🔴 本函数只服务**本 Bot 自己**（kind=bot 的本体成员），纯我的角色（kind=user_role）
        永远进不来 ⇒ 生图 LLM 提取天然碰不到她的造型。
        """
        ledger = getattr(self._plugin, "_chatroom_ledger", None)
        mid, self_name = await self._self_member()
        if ledger is None or not mid or not hasattr(ledger, "run"):
            logger.info("人物造型窗口不可用（共享账本或本 Bot 成员未就绪），本次不套用")
            self._record_chat_appearance_decision(description, None)
            return None

        window = await ledger.run(ledger.get_character_appearance, mid)
        if not isinstance(window, dict):
            window = {field: "" for field in APPEARANCE_FIELDS}

        basic = getattr(self.config, "basic", None)
        llm_task = str(getattr(basic, "llm_task_name", "") or "utils")
        try:
            # 2026-12-30：辅助 LLM 超时默认 45 → 60 秒（与衣橱 / 人格推荐统一上限）。
            timeout_seconds = float(getattr(basic, "llm_timeout_seconds", 60) or 60)
        except (TypeError, ValueError):
            timeout_seconds = 60.0

        async with self._appearance_lock:
            decision = await decide_appearance(
                self.ctx,
                description=description,
                window=window,
                llm_task=llm_task,
                timeout_seconds=timeout_seconds,
                log_prefix="[人物造型]",
            )
        if decision is None:
            # 判不出来就保守不套用：造型是 Bot 的私人信息，不能套到别人的画像上。
            logger.warning("造型判断失败，本次不套用人物造型窗口（也不写回）")
            self._record_chat_appearance_decision(description, None)
            return None
        if not decision.get("is_self"):
            logger.info("本次生图不是在画 Bot 自己，不套用人物造型窗口")
            self._record_chat_appearance_decision(description, False)
            return None

        values = merge_values(window=window, llm=decision.get("values") or {})
        logger.info(
            "本次画的是 Bot 自己，套用人物造型（只读，不写回）：性别=%s、年龄=%s、身材=%s、发型发色=%s、服装=%s",
            values.get("gender") or "无", values.get("age") or "无", values.get("body") or "无",
            values.get("hair") or "无", values.get("clothing") or "无",
        )
        # 带上本 Bot 的 member_id / 显示名：调用方据此把「自己」并进多人出场清单
        # （同一套锚定、同一套格式），并把它从交给 LLM 的清单里剔掉，别让 LLM 同时
        # 收到「这是权威设定」和「这些维度已锁定别写」两条矛盾指令。
        self._record_chat_appearance_decision(description, True)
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

    # ── 快速绘图「添加图片」临时参考图（2026-12-30 图生图）─────────────────
    # 仅内存暂存：不落盘、不进公账、不写历史记录，30 分钟过期；刷新页面即失去。
    # 分片协议同 shell_ref_image_push（data URI 按 60K 字符切片，args JSON ≤ 65536 字节）。
    _QUICK_REF_TTL = 1800.0
    _QUICK_REF_MAX_LIVE = 24
    _QUICK_REF_CHUNK_CHARS = 60_000
    _QUICK_REF_MAX_CHUNKS = 220
    _QUICK_REF_MAX_BYTES = 5 * 1024 * 1024
    _QUICK_REF_MAX_DATA_CHARS = 7_000_000

    def _quick_ref_store(self) -> Dict[str, Any]:
        store = getattr(self, "_quick_ref_uploads", None)
        if not isinstance(store, dict):
            store = {}
            self._quick_ref_uploads = store
        return store

    # ★ N-06（2026-12-31）：暂存治理与 service 侧同口径 —— 过期清理 + 总量帽
    _QUICK_REF_MAX_TOTAL_CHARS = 64 * 1024 * 1024

    def _quick_ref_cleanup(self, store: Dict[str, Any], now: Optional[float] = None) -> None:
        import time as _time

        if not isinstance(store, dict):
            return
        now_t = float(now if now is not None else _time.time())
        for key in [
            k for k, v in list(store.items())
            if now_t - float((v or {}).get("at") or 0) > self._QUICK_REF_TTL
        ]:
            store.pop(key, None)

    @staticmethod
    def _quick_ref_total_chars(store: Dict[str, Any]) -> int:
        total = 0
        for v in (store or {}).values():
            if not isinstance(v, dict):
                continue
            data = v.get("data")
            if isinstance(data, str):
                total += len(data)
            chunks = v.get("chunks")
            if isinstance(chunks, dict):
                total += sum(len(str(c or "")) for c in chunks.values())
        return total

    @staticmethod
    def _quick_ref_bytes_ok(raw: bytes, fmt: str) -> bool:
        data = bytes(raw or b"")
        if fmt == "jpeg":
            return data[:3] == b"\xff\xd8\xff"
        if fmt == "png":
            return data[:8] == b"\x89PNG\r\n\x1a\n"
        if fmt == "webp":
            return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        return False

    def quick_ref_push(
        self, upload_id: str, index: int = 0, total: int = 1, chunk: str = ""
    ) -> Dict[str, Any]:
        """快速绘图参考图分片上传（仅内存暂存、不持久化）。"""
        import base64 as _b64
        import time as _time

        uid = str(upload_id or "").strip()
        if not uid or len(uid) > 64:
            return {"ok": False, "error": "upload_id 不合法"}
        if not isinstance(total, int) or isinstance(total, bool) or not (1 <= total <= self._QUICK_REF_MAX_CHUNKS):
            return {"ok": False, "error": f"total 必须是 1..{self._QUICK_REF_MAX_CHUNKS} 的整数"}
        if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index < total):
            return {"ok": False, "error": "index 越界"}
        piece = str(chunk or "")
        if not piece:
            return {"ok": False, "error": "chunk 不能为空"}
        if len(piece) > self._QUICK_REF_CHUNK_CHARS:
            return {"ok": False, "error": f"单片超长（上限 {self._QUICK_REF_CHUNK_CHARS} 字符）"}
        store = self._quick_ref_store()
        now = _time.time()
        self._quick_ref_cleanup(store, now)
        entry = store.get(uid)
        if entry is None and len(store) >= self._QUICK_REF_MAX_LIVE:
            return {"ok": False, "error": "暂存的上传太多，请稍后再试"}
        _cur_chars = self._quick_ref_total_chars(store)
        if isinstance(entry, dict):
            _old = (entry.get("chunks") or {}).get(index)
            if isinstance(_old, str):
                _cur_chars -= len(_old)
        if _cur_chars + len(piece) > self._QUICK_REF_MAX_TOTAL_CHARS:
            return {"ok": False, "error": "暂存的上传总大小超限，请稍后再试"}
        if entry is None:
            entry = {"chunks": {}, "total": total, "at": now}
            store[uid] = entry
        if int(entry.get("total") or 0) != total:
            return {"ok": False, "error": "total 与首片不一致"}
        entry["chunks"][index] = piece
        entry["at"] = now
        if len(entry["chunks"]) < total:
            return {"ok": True, "done": False, "received": len(entry["chunks"]), "total": total, "upload_id": uid}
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
        if len(assembled) > self._QUICK_REF_MAX_DATA_CHARS:
            return {"ok": False, "error": "图片太大（最大 5MB）"}
        try:
            raw = _b64.b64decode(assembled.split(";base64,", 1)[1], validate=False)
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "图片数据损坏，请重新选择"}
        if not raw or len(raw) > self._QUICK_REF_MAX_BYTES:
            return {"ok": False, "error": "图片太大（最大 5MB）"}
        if not self._quick_ref_bytes_ok(raw, fmt):
            return {"ok": False, "error": "图片数据损坏，请重新选择"}
        store[uid] = {"data": assembled, "at": now, "total": total, "chunks": {}}
        mime = "image/jpeg" if fmt == "jpeg" else f"image/{fmt}"
        return {"ok": True, "done": True, "upload_id": uid, "mime": mime, "size": len(raw)}

    def quick_ref_resolve(self, upload_ids: Any) -> Any:
        """把快速绘图临时上传 id 列表解析成 data URI 列表 → ``(uris, error)``。"""
        import time as _time

        if upload_ids is None:
            return [], ""
        if isinstance(upload_ids, str):
            upload_ids = [upload_ids]
        if not isinstance(upload_ids, (list, tuple)):
            return [], "参考图参数格式不对"
        ids = [str(item or "").strip() for item in upload_ids if str(item or "").strip()]
        if not ids:
            return [], ""
        if len(ids) > 5:
            return [], "参考图最多 5 张"
        store = self._quick_ref_store()
        now = _time.time()
        # ★ N-06：取用时也清过期项（不再只在下次上传时才清）
        self._quick_ref_cleanup(store, now)
        uris: List[str] = []
        for uid in ids:
            entry = store.get(uid)
            if not isinstance(entry, dict) or not entry.get("data"):
                return [], "参考图上传没完成或已过期，请重新选择图片"
            if now - float(entry.get("at") or 0) > self._QUICK_REF_TTL:
                store.pop(uid, None)
                return [], "参考图上传已过期，请重新选择图片"
            uris.append(str(entry["data"]))
        return uris, ""

    async def _resolve_cast_ref_images(self, console_cast: Any) -> List[str]:
        """「添加角色」档位：按角色顺序收集标签自带参考图指纹 → 公账取 data URI（去重、≤5 张）。"""
        cast_refs: List[str] = []
        for item in console_cast or []:
            if not isinstance(item, dict):
                continue
            for digest in (item.get("ref_images") or []):
                digest = str(digest or "").strip().lower()
                if digest and digest not in cast_refs:
                    cast_refs.append(digest)
        cast_refs = cast_refs[:5]
        if not cast_refs:
            return []
        ledger = getattr(getattr(self, "_plugin", None), "_chatroom_ledger", None)
        getter = getattr(ledger, "get_ref_image_uri", None) if ledger is not None else None
        if not callable(getter):
            return []
        uris: List[str] = []
        for digest in cast_refs:
            try:
                uri = str(await asyncio.to_thread(getter, digest) or "")
            except Exception:  # noqa: BLE001
                uri = ""
            if uri.startswith("data:image/"):
                uris.append(uri)
        return uris

    async def _chat_ref_images_for(self, member_id: str) -> List[str]:
        """聊天生图（画 Bot 自己）时：取该 Bot 自己那一行造型数据的参考图 data URI 列表（≤5 张）。

        2026-12-30 图生图 P5：聊天里画的是 Bot 自己 → 按顺序带来当参考图；
        模型是文生图 / 判断不出时由 call_api 自动避让（不传图、不报错）。
        """
        ledger = getattr(self._plugin, "_chatroom_ledger", None)
        mid = str(member_id or "").strip()
        if ledger is None or not mid:
            return []
        getter_ids = getattr(ledger, "get_character_ref_images", None)
        getter_uri = getattr(ledger, "get_ref_image_uri", None)
        if not callable(getter_ids) or not callable(getter_uri):
            return []
        try:
            ids = await ledger.run(getter_ids, mid)
        except Exception:  # noqa: BLE001
            return []
        uris: List[str] = []
        for digest in list(ids or [])[:5]:
            try:
                uri = str(await asyncio.to_thread(getter_uri, digest) or "")
            except Exception:  # noqa: BLE001
                uri = ""
            if uri.startswith("data:image/"):
                uris.append(uri)
        return uris

    async def chat_ref_images_for_bot(self, bot_id: str = "") -> List[str]:
        """2027-01-01：聊天窗口发起的重制图，沿用原图归属 Bot 私人造型里的参考图。

        与正常聊天生图 ``_chat_ref_images_for(member_id)`` 同一份数据
        （``character_appearance.ref_images``，≤5 张 data URI）；按重制记录保存的
        ``bot_id`` 定位成员，避免误用当前实例 Bot 的参考图；纯控制台重制不走这里。
        """
        plugin = getattr(self, "_plugin", None)
        ledger = getattr(plugin, "_chatroom_ledger", None) if plugin is not None else None
        if ledger is None:
            return []
        bid = str(bot_id or "").strip() or str(getattr(plugin, "_chatroom_bot_id", "") or "")
        if not bid:
            return []
        mid = ""
        try:
            rows = await ledger.run(ledger.list_members) or []
            members = {
                str(m.get("member_id") or ""): m
                for m in rows
                if isinstance(m, dict) and str(m.get("member_id") or "")
            }
            from ..hostinfo import pick_bot_member

            mid, _name = pick_bot_member(members, bid)
        except Exception:  # noqa: BLE001
            logger.exception("读取 Bot 私人造型参考图：解析成员失败（bot=%s）", bid[-6:])
            mid = ""
        if not mid:
            return []
        return await self._chat_ref_images_for(mid)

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
        console_characters: Any = None,
        reference_images: Any = None,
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

        # 2026-12-30：控制台角色栏固定出场角色（冻结造型快照）。有角色时隐藏的性别/年龄不参与。
        from .console_characters import parse_console_characters

        console_cast, cast_error = parse_console_characters(console_characters)
        if cast_error:
            return _generation_failure(cast_error)
        if console_cast:
            prompt_gender = ""
            prompt_age = ""
        if not prompt or not str(prompt).strip():
            return _generation_failure("prompt 不能为空")

        # 2026-12-30 图生图：参考图（data URI 列表，按顺序，第 1 张主参考图；最多 5 张）。
        ref_list: List[str] = []
        if reference_images is not None:
            if not isinstance(reference_images, (list, tuple)):
                return _generation_failure("reference_images 必须是图片 data URI 列表")
            for item in reference_images:
                uri = str(item or "").strip()
                if not uri:
                    continue
                if not uri.startswith("data:image/"):
                    return _generation_failure("参考图必须是图片 data URI")
                ref_list.append(uri)
            if len(ref_list) > 5:
                return _generation_failure("参考图最多 5 张")

        # 2026-12-30 图生图：「添加角色」档位 —— 角色标签自带参考图（衣橱造型 / Bot 私人造型），
        # 没手动加图时按角色顺序收集悄悄传入（去重、最多 5 张；每张从公账按指纹取 data URI）。
        if not ref_list and console_cast:
            ref_list.extend(await self._resolve_cast_ref_images(console_cast))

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
            console_characters=console_cast,
            reference_images=ref_list,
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
            # 2026-12-30 图生图：本次是否带了参考图 / 是否因模型不支持而自动避让
            "reference_count": len(ref_list),
            "reference_skipped": bool(req.extras.get("reference_skipped")),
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

    def notify_chat_remake_appearance(
        self, *, bot_id: str = "", job_id: str = "", prompt: str = "",
        image_uri: str = "", prompt_style: str = "sfw",
    ) -> None:
        """2027-01-01：聊天窗口发起重制并成功出图后，通知聊天室服务跑一次造型更新。"""
        plugin = getattr(self, "_plugin", None)
        if plugin is None:
            return
        svc = getattr(plugin, "_chatroom", None)
        if svc is None:
            getter = getattr(plugin, "_svc", None)
            if callable(getter):
                try:
                    svc = getter()
                except Exception:  # noqa: BLE001
                    svc = None
        note = getattr(svc, "note_chat_remake_appearance", None) if svc is not None else None
        if not callable(note):
            logger.warning("聊天图片重制造型更新入口不可用（job_id=%s）", job_id)
            return
        note(
            bot_id=str(bot_id or ""), job_id=str(job_id or ""),
            prompt=str(prompt or ""), image_uri=str(image_uri or ""),
            prompt_style=str(prompt_style or "sfw"),
        )

    def remove_chat_image_messages(self, media_id: str) -> Dict[str, Any]:
        """2026-12-30：控制台删生图记录时，同步撤下聊天账本里对应的图片气泡。"""
        plugin = getattr(self, "_plugin", None)
        ledger = getattr(plugin, "_chatroom_ledger", None) if plugin is not None else None
        if ledger is None:
            return {"ok": False, "removed": 0}
        func = getattr(ledger, "delete_image_messages", None)
        if not callable(func):
            return {"ok": False, "removed": 0}
        try:
            return func(media_id) or {"ok": False, "removed": 0}
        except Exception:  # noqa: BLE001
            logger.exception("删除聊天图片气泡失败：%s", media_id)
            return {"ok": False, "removed": 0}

    async def close(self) -> None:
        try:
            await self._trial_manager.close()
        except Exception:  # noqa: BLE001
            logger.exception("关闭内置生图任务失败")

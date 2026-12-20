"""API 客户端上下文

给 API 客户端一个最小接口集（log_prefix + get_config + proxy + queue_owner_id）。

设计原则：
- 不依赖 SDK PluginContext，便于独立 / 桩测 / 外部插件调用
- 与 `RequestContext`、`ImageGenerationService` 等业务上下文解耦
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    from ..host import ImageGenHost


# 无宿主实例（standalone / 桩测 / 外部自定义 ctx）时的安全回退标识。
DEFAULT_QUEUE_OWNER_ID = "maibot-standalone"


def derive_queue_owner_id(data_dir: Any) -> str:
    """按每个 Bot 独立的数据目录推导 ComfyUI 队列归属标识。

    MaiBot 多 Bot 部署时，每个 Bot 的 ``ctx.paths.data_dir`` 指向各自实例目录
    （形如 host/archives/<bot_id>/instance/data），彼此不同。取该路径规范化后
    做 SHA-256，截前 12 位十六进制拼成 ``maibot-<hash>``：

    - 同一个 Bot 重启后路径不变 ⇒ 标识稳定，不会误伤自己排队中的旧任务；
    - 不同 Bot 目录不同 ⇒ 标识不同，共用同一 ComfyUI 服务时互不误判；

    Windows 下 normcase 统一大小写与分隔符，避免同一路径不同写法产生不同标识。
    """
    try:
        normalized = os.path.normcase(str(Path(data_dir).resolve()))
        return "maibot-" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
    except Exception:
        return DEFAULT_QUEUE_OWNER_ID


@dataclass
class ProxyConfig:
    """代理设置"""

    enabled: bool
    url: str
    timeout: int = 60


class ClientContext:
    """API 客户端依赖"""

    def __init__(
        self,
        *,
        log_prefix: str = "[MaisArt]",
        proxy: Optional[ProxyConfig] = None,
        config_getter: Optional[Callable[[str, Any], Any]] = None,
        queue_owner_id: Optional[str] = None,
        plugin_dir: str = "",
    ):
        self.log_prefix = log_prefix
        self._proxy = proxy
        self._get = config_getter or (lambda _key, default=None: default)
        # ComfyUI 队列去重用的归属标识：同一 Bot 固定、不同 Bot 互不相同。
        # 由调用方按 Bot 数据目录生成，不写入配置、不暴露给用户。
        self.queue_owner_id = str(queue_owner_id or DEFAULT_QUEUE_OWNER_ID)
        # 2026-12-20：生图数据根目录（workflow/ 所在，移植到聊天室后是 artjournal_data）。
        # 之前 comfyui_client 用 __file__ 向上三层推断插件根，移植后会指到 chatroom/ ⇒ 找不到工作流。
        self.plugin_dir = str(plugin_dir or "")

    def get_config(self, key: str, default: Any = None) -> Any:
        """读取客户端配置；读取错误必须传播，避免悄悄关闭用户的代理。"""
        return self._get(key, default)

    def get_proxy_config(self) -> Optional[dict]:
        """返回 requests/urllib 友好的代理配置（启用时返回 dict，否则 None）"""
        if not self._proxy or not self._proxy.enabled:
            return None
        return {
            "http": self._proxy.url,
            "https": self._proxy.url,
            "timeout": self._proxy.timeout,
        }


def build_client_context_from_plugin(
    plugin: "ImageGenHost",
    *,
    log_prefix: str = "[MaisArt]",
) -> ClientContext:
    """从 ImageGenHost 实例构造 ClientContext。

    queue_owner_id 由该 Bot 的 data_dir 推导，不读取也不写入用户配置：
    多个 Bot 连接同一 ComfyUI 服务时，各自的排队任务互不误判。

    代理是模型级字段（ModelConfig.proxy_url / use_proxy），由 ComfyUI 客户端按
    本次请求的模型配置决定；这里不再注入全局代理。
    """
    try:
        data_dir = plugin.ctx.paths.data_dir
    except AttributeError:
        data_dir = None
    owner_id = (
        derive_queue_owner_id(data_dir)
        if data_dir is not None
        else DEFAULT_QUEUE_OWNER_ID
    )
    return ClientContext(
        log_prefix=log_prefix,
        proxy=None,
        config_getter=plugin.get_config,
        queue_owner_id=owner_id,
        plugin_dir=str(getattr(plugin, "plugin_dir", "") or ""),
    )


def build_client_context_from_extra(
    extra_config: Optional[dict],
    *,
    log_prefix: str = "[standalone]",
) -> ClientContext:
    """从 generate_image_standalone 的 extra_config 字典构造 ClientContext

    standalone 没有宿主 Bot 实例；调用方可在 extra_config 里显式传
    queue_owner_id 区分自身，不传则使用安全回退标识。
    """
    proxy: Optional[ProxyConfig] = None
    owner_id: Optional[str] = None
    if isinstance(extra_config, dict):
        owner_id = extra_config.get("queue_owner_id")
        proxy_section = extra_config.get("proxy")
        if isinstance(proxy_section, dict) and proxy_section.get("enabled"):
            proxy = ProxyConfig(
                enabled=True,
                url=str(proxy_section.get("url", "http://127.0.0.1:7890") or "http://127.0.0.1:7890"),
                timeout=int(proxy_section.get("timeout", 60) or 60),
            )

    def _flat_get(key: str, default: Any = None) -> Any:
        obj: Any = extra_config or {}
        for part in key.split("."):
            if isinstance(obj, dict) and part in obj:
                obj = obj[part]
            else:
                return default
            if obj is None:
                return default
        return obj

    return ClientContext(
        log_prefix=log_prefix,
        proxy=proxy,
        config_getter=_flat_get,
        queue_owner_id=owner_id,
    )

"""读取当前强类型 models.items 配置，旧结构由升级入口迁移。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional

if TYPE_CHECKING:
    from ..host import ImageGenHost


def list_models(plugin: "ImageGenHost") -> Dict[str, Dict[str, Any]]:
    """返回 {id: config_dict} 形式的所有模型。"""
    return {
        item.id: item.model_dump(mode="python")
        for item in plugin.config.models.items
    }


def resolve_txt2img_model(plugin: "ImageGenHost") -> str:
    """解析默认绘图模型 ID，留空时使用 model1。"""
    return plugin.config.basic.default_txt2img_model.strip() or "model1"


def get_model_config(plugin: "ImageGenHost", model_id: Optional[str] = None) -> Dict[str, Any]:
    """按 ID 精确查找模型；未指定时使用默认模型，不存在时返回空字典。"""
    resolved_id = str(model_id or resolve_txt2img_model(plugin)).strip()
    return list_models(plugin).get(resolved_id, {})


def model_exists(plugin: "ImageGenHost", model_id: str) -> bool:
    return bool(model_id) and model_id in list_models(plugin)


def resolve_bot_image_model(
    plugin: "ImageGenHost",
    routes: Optional[Dict[str, Any]],
    bot_id: str,
) -> str:
    """解析某个 Bot 专属的生图模型卡片 ID。

    没配路由或卡片已被删除 ⇒ 返回空串（= 未配置，调用方应禁用该 Bot 的图片功能）。
    """
    mid = str((routes or {}).get(str(bot_id or "")) or "").strip()
    if not mid:
        return ""
    return mid if model_exists(plugin, mid) else ""

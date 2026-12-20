"""在 Runner 重建配置前完成旧版绘卷的数据迁移。"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import os
import re
import tempfile

from maibot_sdk.config import extract_plugin_config_version, rebuild_plugin_config_data

import tomlkit

from .backup import backup_config_if_version_changed
from .models import MaisArtConfig


def _version_key(version: str) -> Tuple[int, int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:[-+].*)?", version)
    if match is None:
        raise ValueError(f"绘卷配置版本格式无效：{version!r}")
    return tuple(int(part) for part in match.groups())


def _migrate_global_wait_seconds(data: Dict[str, Any]) -> None:
    """把旧版全局 [comfyui].wait_seconds 迁移到每个模型的 wait_seconds。

    等待上限已下沉为模型级字段；迁移只在模型字段缺失时填入旧全局值，
    不覆盖模型上已有的独立设置。迁移后移除废弃的 comfyui 段。
    """
    comfyui = data.get("comfyui")
    if not isinstance(comfyui, dict):
        return
    old_value = comfyui.get("wait_seconds")
    models = data.get("models")
    if isinstance(old_value, int) and isinstance(models, dict) and isinstance(models.get("items"), list):
        for item in models["items"]:
            if isinstance(item, dict) and "wait_seconds" not in item:
                item["wait_seconds"] = old_value
    data.pop("comfyui", None)


def _migrate_base_url_to_source(data: Dict[str, Any]) -> None:
    """把旧版 base_url（完整 URL 或裸密钥）拆成 source + api_key。

    - https://www.runninghub.ai/proxy/<key>  → runninghub-intl + <key>
    - https://www.runninghub.cn/proxy/<key>   → runninghub-cn + <key>
    - http://127.0.0.1:8188 等本地地址         → local + 空密钥
    - 裸密钥                                   → runninghub-intl + 密钥
    已带 source/api_key 的模型不覆盖。
    """
    models = data.get("models")
    if not isinstance(models, dict) or not isinstance(models.get("items"), list):
        return
    for item in models["items"]:
        if not isinstance(item, dict) or "base_url" not in item:
            continue
        raw = str(item.pop("base_url", "") or "").strip().rstrip("/")
        if "source" in item and "api_key" in item:
            if item.get("source") == "local" and raw.startswith("http") and not item.get("local_url"):
                item["local_url"] = raw
            continue
        if raw.startswith("http"):
            lowered = raw.lower()
            if "://127.0.0.1" in lowered or "://localhost" in lowered:
                item["source"], item["api_key"] = "local", ""
                item["local_url"] = raw
            elif "runninghub.cn" in lowered:
                item["source"] = "runninghub-cn"
                item["api_key"] = raw.rsplit("/proxy/", 1)[-1] if "/proxy/" in raw else ""
            else:
                item["source"] = "runninghub-intl"
                item["api_key"] = raw.rsplit("/proxy/", 1)[-1] if "/proxy/" in raw else ""
        else:
            item["source"], item["api_key"] = "runninghub-intl", raw


def _migrate_proxy_to_models(data: Dict[str, Any]) -> None:
    """把旧版全局 [proxy] 迁移到每个模型的代理字段（proxy_url / use_proxy）。

    - proxy_url：沿用旧全局地址（缺省 http://127.0.0.1:7897）
    - use_proxy：旧全局 enabled=false 时全部直连；否则按来源分流——
      RunningHub 国际版走代理，国内版与本地 ComfyUI 直连（已有字段不覆盖）
    迁移后移除废弃的 proxy 段。
    """
    proxy = data.pop("proxy", None)
    models = data.get("models")
    if not isinstance(models, dict) or not isinstance(models.get("items"), list):
        return
    url = ""
    enabled = None
    if isinstance(proxy, dict):
        url = str(proxy.get("url") or "").strip()
        if isinstance(proxy.get("enabled"), bool):
            enabled = proxy["enabled"]
    for item in models["items"]:
        if not isinstance(item, dict):
            continue
        if not item.get("proxy_url"):
            item["proxy_url"] = url or "http://127.0.0.1:7897"
        if "use_proxy" not in item:
            if enabled is False:
                item["use_proxy"] = False
            else:
                item["use_proxy"] = str(item.get("source") or "runninghub-intl") == "runninghub-intl"


def _assign_missing_model_ids(data: Dict[str, Any]) -> None:
    """原生列表新增项可留空编号；保存时分配未使用的编号，保留已有编号。"""
    section = data.get("models", {})
    if not isinstance(section, dict) or not isinstance(section.get("items", []), list):
        return  # 结构错误由后续配置校验报告。
    items = section.get("items", [])
    used = {item["id"] for item in items if isinstance(item, dict) and isinstance(item.get("id"), str)}
    next_number = 1
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id", "")
        if not isinstance(model_id, str) or model_id.strip():
            continue  # 非空重复编号和类型错误仍由配置校验报告。
        while f"model{next_number}" in used:
            next_number += 1
        item["id"] = f"model{next_number}"
        used.add(item["id"])
        next_number += 1


def normalize_config_for_upgrade(
    config_data: Optional[Mapping[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    """仅在配置入口转换旧结构；运行时始终使用当前版本的强类型配置。"""
    defaults = MaisArtConfig().model_dump(mode="python")
    if not config_data:
        return defaults, True
    current_version = extract_plugin_config_version(config_data)
    expected_version = extract_plugin_config_version(defaults)
    if _version_key(current_version) > _version_key(expected_version):
        raise ValueError(f"绘卷配置来自更新版本 {current_version}，不能降级到 {expected_version}")

    migrated = deepcopy(dict(config_data))
    _migrate_global_wait_seconds(migrated)
    _migrate_base_url_to_source(migrated)
    _migrate_proxy_to_models(migrated)
    _assign_missing_model_ids(migrated)
    # 交给 SDK 移除废弃字段、补齐默认值和更新版本号。
    rebuilt = rebuild_plugin_config_data(defaults, migrated)
    normalized = MaisArtConfig.model_validate(rebuilt).model_dump(mode="python")
    return normalized, normalized != config_data


def _toml_compatible(value: Any) -> Any:
    """TOML 没有 null；省略未指定的可选字段，读取时由配置模型恢复默认值。"""
    if isinstance(value, dict):
        return {key: _toml_compatible(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_toml_compatible(item) for item in value]
    return value


def _update_document(target: MutableMapping[str, Any], values: Dict[str, Any]) -> None:
    """尽量保留未变配置节的注释；原始完整文档另行逐字节备份。"""
    values = _toml_compatible(values)
    for key in list(target):
        if key not in values:
            del target[key]
    for key, value in values.items():
        existing = target.get(key)
        if isinstance(existing, MutableMapping) and isinstance(value, dict):
            _update_document(existing, value)
        elif key not in target or existing != value:
            target[key] = tomlkit.item(value)


def upgrade_config_file(config_path: Path) -> bool:
    """工厂创建时执行，早于宿主读文件；验证、备份、原子替换按顺序完成。"""
    try:
        original = config_path.read_bytes()
    except FileNotFoundError:
        return False
    document = tomlkit.parse(original.decode("utf-8-sig"))
    raw_config = document.unwrap()
    current_version = extract_plugin_config_version(raw_config)
    normalized, changed = normalize_config_for_upgrade(raw_config)
    if not changed:
        return False
    _update_document(document, normalized)
    content = tomlkit.dumps(document).encode("utf-8")
    backup_config_if_version_changed(
        str(config_path.parent), config_path.name,
        normalized["plugin"]["config_version"], current_version,
        force=True,
    )
    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=config_path.parent, prefix=f".{config_path.name}.", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, config_path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return True

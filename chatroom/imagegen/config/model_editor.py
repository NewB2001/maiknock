"""绘卷控制台的数据与保存接口；各分区沿用原有配置路径。"""

from copy import deepcopy
from pathlib import Path
from threading import Lock
from typing import Any, Dict

import hashlib
import json
import os
import tempfile

from pydantic import ValidationError

import tomlkit

from .backup import backup_config_if_version_changed
from .migration import _update_document, normalize_config_for_upgrade
from .models import ModelConfig
from .ui_schema import CHOICE_MEANINGS, MODEL_TEXT
from ..console_characters import normalize_console_store


DEFAULT_FIELDS = ("default_txt2img_model",)
_SAVE_LOCK = Lock()


class ModelEditorError(ValueError):
    """仅包含可公开给用户的错误提示，不携带原始配置。"""

# 当前仅支持 ComfyUI 一种格式，所有模型字段对其可见，无需按格式过滤。
FIELD_FORMATS: Dict[str, Any] = {}


def editor_fields(schema: Dict[str, Any]) -> Dict[str, Any]:
    fields = deepcopy(schema["sections"]["models"]["fields"]["items"]["item_fields"])
    for name, field in fields.items():
        info = ModelConfig.model_fields[name]
        extra = info.json_schema_extra or {}
        field["label"], field["hint"] = MODEL_TEXT.get(name, (field["label"], info.description or ""))
        field["group"] = extra.get("group", "params")
        field["formats"] = FIELD_FORMATS.get(name)
        field["choice_labels"] = CHOICE_MEANINGS.get(name, {})
        field["type"] = extra.get("input_type", field["type"])
        if field["type"] == "integer":
            field["step"] = 1
        elif field["type"] == "number":
            field["step"] = extra.get("step", "any")
        for constraint in info.metadata:
            # Pydantic 的数值约束是不同的 metadata 类型。
            if (minimum := getattr(constraint, "ge", None)) is not None:
                field["min"] = minimum
            if (maximum := getattr(constraint, "le", None)) is not None:
                field["max"] = maximum
    return fields


def _read_config(path: Path) -> tuple[Dict[str, Any], bytes]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = b""
    data = tomlkit.parse(raw.decode("utf-8-sig")).unwrap() if raw else None
    normalized, _ = normalize_config_for_upgrade(data)
    return normalized, raw


def _validation_message(error: ValidationError) -> str:
    return "；".join(
        f"{'.'.join(str(part) for part in item['loc'])}：{item['msg']}"
        for item in error.errors(include_input=False, include_url=False)[:5]
    )


def _console_characters_from(config: Dict[str, Any]) -> str:
    """读取角色栏持久化数据；配置损坏时按空角色栏处理，不阻塞页面加载。"""
    stored, error = normalize_console_store(config["basic"].get("console_characters", "[]"))
    return stored if not error else "[]"


def load_editor(path: Path, schema: Dict[str, Any]) -> Dict[str, Any]:
    try:
        with _SAVE_LOCK:
            config, raw = _read_config(path)
    except ValidationError as error:
        return {"success": False, "error": _validation_message(error)}
    except (ValueError, TypeError):
        return {"success": False, "error": "配置文件无法读取，请先修正插件配置。"}
    return {
        "success": True,
        "revision": hashlib.sha256(raw).hexdigest(),
        "items": config["models"]["items"],
        "defaults": {name: config["basic"][name] for name in DEFAULT_FIELDS},
        "prompt_language": config["basic"].get("prompt_language", "en"),
        "prompt_style": config["basic"].get("prompt_style", "sfw"),
        "prompt_gender": config["basic"].get("prompt_gender", ""),
        "prompt_age": config["basic"].get("prompt_age", ""),
        "console_wait_seconds": config["basic"].get("console_wait_seconds"),
        "console_characters": _console_characters_from(config),
        "decrypt": {
            "model_id": config.get("decrypt", {}).get("model_id", ""),
            "save_dir": config.get("decrypt", {}).get("save_dir", ""),
        },
        "fields": editor_fields(schema),
        "new_model": {**ModelConfig().model_dump(), "id": "", "model": ""},
    }


def save_editor(path: Path, payload: str, revision: str) -> Dict[str, Any]:
    """校验后备份并原子保存；版本冲突时保留用户当前表单，不覆盖其他修改。

    允许保存未填完整的模型草稿（例如控制台点「添加模型」后自动保存的空模型）：
    这里只校验结构与类型，API 密钥 / 请求地址 / 工作流文件是否齐全由生成流水线的
    ValidateModelConfig 在使用时校验，避免自动保存被必填项打断。
    """
    try:
        if len(payload.encode("utf-8")) > 65000:
            raise ModelEditorError("模型配置过大，请减少模型数量或角色数量。")
        patch = json.loads(payload)
        if not isinstance(patch, dict) or not {"items", "defaults"} <= set(patch) or set(patch) - {"items", "defaults", "decrypt", "prompt_language", "prompt_style", "prompt_gender", "prompt_age", "console_wait_seconds", "console_characters"}:
            raise ModelEditorError("模型配置结构无效。")
        if not isinstance(patch["items"], list) or not patch["items"]:
            raise ModelEditorError("请至少保留一个模型。")
        if not isinstance(patch["defaults"], dict) or set(patch["defaults"]) != set(DEFAULT_FIELDS):
            raise ModelEditorError("默认模型设置不完整。")
        prompt_language = patch.get("prompt_language", "en")
        if prompt_language not in {"zh", "en"}:
            raise ModelEditorError("提示词优化语言只能是 zh 或 en。")
        prompt_style = patch.get("prompt_style", "sfw")
        if prompt_style not in {"sfw", "nsfw"}:
            raise ModelEditorError("提示词风格只能是 sfw 或 nsfw。")
        prompt_gender = patch.get("prompt_gender", "")
        if prompt_gender not in {"", "female", "male"}:
            raise ModelEditorError("控制台绘图性别只能是空、female 或 male。")
        prompt_age = patch.get("prompt_age", "")
        if prompt_age not in {"", "child", "teen", "young", "middle", "elder"}:
            raise ModelEditorError("控制台绘图年龄档位无效。")
        # 2026-12-22：控制台专用出图等待上限。None/空=跟随模型卡片；0=无限制；其余 1–600。
        console_wait_seconds = patch.get("console_wait_seconds")
        if console_wait_seconds is not None:
            if isinstance(console_wait_seconds, bool) or not isinstance(console_wait_seconds, int):
                raise ModelEditorError("控制台出图等待上限必须是整数（留空=跟随模型卡片，0=无限制）。")
            if console_wait_seconds < 0 or console_wait_seconds > 600:
                raise ModelEditorError("控制台出图等待上限必须在 0–600 秒之间（0=无限制）。")
        # 2026-12-30：控制台「快速绘图」角色栏。缺省（未传）时保留配置文件里的旧值；
        # 传了就必须是合法 JSON 数组字符串，由 normalize_console_store 统一归一化。
        console_characters = None
        if "console_characters" in patch:
            raw_characters = patch.get("console_characters")
            if not isinstance(raw_characters, str):
                raise ModelEditorError("角色栏数据无效，请重新选择角色。")
            console_characters, console_error = normalize_console_store(raw_characters)
            if console_error:
                raise ModelEditorError(console_error)
        decrypt_patch = patch.get("decrypt")
        decrypt_model_id = ""
        decrypt_save_dir = ""
        if decrypt_patch is not None:
            if not isinstance(decrypt_patch, dict) or set(decrypt_patch) - {"model_id", "save_dir"}:
                raise ModelEditorError("解密模型配置结构无效。")
            decrypt_model_id = decrypt_patch.get("model_id", "")
            decrypt_save_dir = decrypt_patch.get("save_dir", "")
            if not isinstance(decrypt_model_id, str) or not isinstance(decrypt_save_dir, str):
                raise ModelEditorError("解密模型配置无效。")
            decrypt_model_id = decrypt_model_id.strip()
            decrypt_save_dir = decrypt_save_dir.strip()
        for index, item in enumerate(patch["items"], 1):
            if not isinstance(item, dict) or set(item) - set(ModelConfig.model_fields):
                raise ModelEditorError(f"第 {index} 个模型包含无效字段。")
            source = item.get("source", "runninghub-intl")
            if source not in {"runninghub-intl", "runninghub-cn", "local"}:
                raise ModelEditorError(f"第 {index} 个模型的服务来源无效。")
            key = item.get("api_key", "")
            if not isinstance(key, str):
                raise ModelEditorError(f"第 {index} 个模型的 API 密钥无效。")
            local_url = item.get("local_url", "")
            if not isinstance(local_url, str):
                raise ModelEditorError(f"第 {index} 个模型的请求地址无效。")
            local_url = local_url.strip().rstrip("/")
            if local_url and not local_url.lower().startswith(("http://", "https://")):
                local_url = "http://" + local_url
            item["source"] = source
            item["api_key"] = key.strip()
            item["local_url"] = local_url or "http://127.0.0.1:8188"
            use_proxy = item.get("use_proxy", True)
            if not isinstance(use_proxy, bool):
                raise ModelEditorError(f"第 {index} 个模型的代理开关无效。")
            proxy_url = item.get("proxy_url", "")
            if not isinstance(proxy_url, str):
                raise ModelEditorError(f"第 {index} 个模型的代理地址无效。")
            proxy_url = proxy_url.strip().rstrip("/")
            if proxy_url and not proxy_url.lower().startswith(("http://", "https://")):
                proxy_url = "http://" + proxy_url
            item["use_proxy"] = use_proxy
            item["proxy_url"] = proxy_url or "http://127.0.0.1:7897"
            if not isinstance(item.get("model"), str):
                raise ModelEditorError(f"第 {index} 个模型的工作流文件无效。")
            # 2026-12-22：出图等待上限必须 >=0（0=无限制），负数/非整数一律拒绝
            wait_value = item.get("wait_seconds", 120)
            if isinstance(wait_value, bool) or not isinstance(wait_value, int):
                raise ModelEditorError(f"第 {index} 个模型的「出图等待上限（秒）」必须是整数。")
            if wait_value < 0 or wait_value > 600:
                raise ModelEditorError(f"第 {index} 个模型的「出图等待上限（秒）」必须在 0–600 之间（0=无限制）。")
            item["wait_seconds"] = wait_value

        with _SAVE_LOCK:
            config, raw = _read_config(path)
            if hashlib.sha256(raw).hexdigest() != revision:
                return {"success": False, "error": "配置已在其他页面修改。请重新加载后再编辑保存。", "conflict": True}
            config["models"]["items"] = patch["items"]
            config["basic"].update(patch["defaults"])
            config["basic"]["prompt_language"] = prompt_language
            config["basic"]["prompt_style"] = prompt_style
            config["basic"]["prompt_gender"] = prompt_gender
            config["basic"]["prompt_age"] = prompt_age
            config["basic"]["console_wait_seconds"] = console_wait_seconds
            if console_characters is not None:
                config["basic"]["console_characters"] = console_characters
            if decrypt_patch is not None:
                config["decrypt"] = {"model_id": decrypt_model_id, "save_dir": decrypt_save_dir}
            normalized, _ = normalize_config_for_upgrade(config)
            ids = {item["id"] for item in normalized["models"]["items"]}
            for name in DEFAULT_FIELDS:
                model_id = normalized["basic"][name]
                if model_id and model_id not in ids:
                    raise ModelEditorError("请选择列表中存在的默认模型。")
            if not normalized["basic"]["default_txt2img_model"] and "model1" not in ids:
                raise ModelEditorError("请选择默认文生图模型。")
            decrypt_model = str(normalized["decrypt"].get("model_id") or "").strip()
            decrypt_dir = str(normalized["decrypt"].get("save_dir") or "").strip()
            if decrypt_model and decrypt_model not in ids:
                raise ModelEditorError(f"「解密模型」引用了不存在的模型 {decrypt_model}，请重新选择或留空。")
            if decrypt_model and not decrypt_dir:
                raise ModelEditorError("已选择解密模型，请填写「加密文件保存地址」（目录），例如本地 ComfyUI 的 input 目录。")
            for section, name, label in (
            ):
                model_id = normalized[section][name].strip()
                if model_id and model_id not in ids:
                    raise ModelEditorError(f"「{label}」引用了不存在的模型 {model_id}，请重新选择或留空。")
            # 合并整个文档以保留注释和模型页以外的设置。
            document = tomlkit.parse(raw.decode("utf-8-sig")) if raw else tomlkit.document()
            _update_document(document, normalized)
            content = tomlkit.dumps(document).encode("utf-8")
            if content != raw:
                version = normalized["plugin"]["config_version"]
                backup_config_if_version_changed(str(path.parent), path.name, version, version, force=True)
                temporary_path = None
                try:
                    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".model-config.", suffix=".tmp", delete=False) as temporary:
                        temporary_path = Path(temporary.name)
                        temporary.write(content)
                        temporary.flush()
                        os.fsync(temporary.fileno())
                    # 写临时文件期间若磁盘配置改变，仍拒绝覆盖。
                    current = path.read_bytes() if path.exists() else b""
                    if current != raw:
                        return {"success": False, "error": "保存期间配置发生变化，请重新加载。", "conflict": True}
                    os.replace(temporary_path, path)
                    temporary_path = None
                finally:
                    if temporary_path is not None:
                        temporary_path.unlink(missing_ok=True)
            return {
                "success": True, "revision": hashlib.sha256(content).hexdigest(),
                "items": normalized["models"]["items"],
                "defaults": {name: normalized["basic"][name] for name in DEFAULT_FIELDS},
                "prompt_language": normalized["basic"].get("prompt_language", "en"),
                "prompt_style": normalized["basic"].get("prompt_style", "sfw"),
                "prompt_gender": normalized["basic"].get("prompt_gender", ""),
                "prompt_age": normalized["basic"].get("prompt_age", ""),
                "console_wait_seconds": normalized["basic"].get("console_wait_seconds"),
                "console_characters": _console_characters_from(normalized),
                "decrypt": {
                    "model_id": normalized["decrypt"]["model_id"],
                    "save_dir": normalized["decrypt"]["save_dir"],
                },
            }
    except ValidationError as error:
        return {"success": False, "error": _validation_message(error)}
    except ModelEditorError as error:
        return {"success": False, "error": str(error)}
    except (ValueError, TypeError):
        # 不返回 JSON 解码器及类型异常里的原始输入，避免带出密钥。
        return {"success": False, "error": "配置无效，请检查地址、模型名称、编号和参数范围。"}

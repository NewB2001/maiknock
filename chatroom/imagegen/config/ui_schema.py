"""按首次配置流程组织 WebUI；展示分区仍指向原有配置路径。

当前仅支持 ComfyUI 工作流：线上 RunningHub 与本地实例共用同一实现。
"""

from typing import Any, Dict, List

from .models import ModelConfig


# 用户明确要求保留这些术语；这里只补充用途和填写示例。
FIELD_TEXT = {
    "basic.default_txt2img_model": ("默认使用哪个模型", "选择绘图服务的模型名字。"),
    "models.items": ("绘图服务列表", "先填写 ComfyUI 服务地址和对应的工作流 JSON 文件，再选择默认模型；编号用于命令引用。"),
    "decrypt.model_id": ("解密模型", "工作流产出 .latent 文件时，自动用这里选中的模型把 latent 解成最终图片；留空则不启用自动解密。"),
    "decrypt.save_dir": ("加密文件保存地址", "latent 文件保存到这个目录，解密工作流也从这里读取；用本地 ComfyUI 的 LoadLatent 解密时请填 ComfyUI 的 input 目录。"),
}

MODEL_TEXT = {
    "id": ("模型编号（自动）", "由插件自动分配，无需填写。"),
    "name": ("模型名字", "给这套绘图服务起个名字，方便自己区分。"),
    "source": ("服务来源", "选 RunningHub 国际版 / 国内版，或本地 ComfyUI；RunningHub 服务地址由插件按来源自动拼出。"),
    "api_key": ("API 密钥", "RunningHub 的密钥；选本地 ComfyUI 时留空即可。"),
    "local_url": ("请求地址", "本地 ComfyUI 的地址和端口，例如 http://127.0.0.1:8188；换端口或换机器改这里。"),
    "proxy_url": ("代理地址", "该模型走代理时使用的本机代理地址和端口，例如 http://127.0.0.1:7897。"),
    "use_proxy": ("走代理", "勾选后该模型的请求经代理转发；取消勾选则直连。"),
    "model": ("工作流文件", "从插件 workflow 目录选择 api.json；提示词、画风、采样步数等绘图细节都由该文件决定。"),
    "wait_seconds": ("出图等待上限（秒）", "提交工作流后等待此模型出图的最长时间，超时按失败处理；0=无限制，其余 0–600 秒。"),
}

# 无需展示枚举含义（format 字段已移除）。
CHOICE_MEANINGS = {}


def _choice_help(name: str) -> str:
    return "；".join(f"{value}：{label}" for value, label in CHOICE_MEANINGS.get(name, {}).items())


def _decorate_items(field: Dict[str, Any], model: Any, texts: Dict[str, Any]) -> None:
    """列表只支持标签、占位文字和基础控件，不依赖宿主的额外渲染功能。"""
    for name, item in field["item_fields"].items():
        info = model.model_fields[name]
        extra = info.json_schema_extra or {}
        for key in ("placeholder", "min", "max", "step"):
            if key in extra:
                item[key] = extra[key]
        label, hint = texts.get(name, (item["label"], info.description or ""))
        item["label"] = label
        item["placeholder"] = extra.get("placeholder") or hint


def build_config_ui(schema: Dict[str, Any]) -> Dict[str, Any]:
    """补全列表展示信息，并将分区按真实配置路径拆到不同标签页。"""
    sections = schema["sections"]
    for section_name, section in sections.items():
        for name, field in section["fields"].items():
            if text := FIELD_TEXT.get(f"{section_name}.{name}"):
                field["label"], field["hint"] = text
            elif not field.get("hint"):
                field["hint"] = field["description"]
            if field.get("input_type") in {"textarea", "password"}:
                field["ui_type"] = field["input_type"]
            choice_key = name
            if help_text := _choice_help(choice_key):
                field["hint"] += f" 选项含义：{help_text}。"

    model_list = sections["models"]["fields"]["items"]
    _decorate_items(model_list, ModelConfig, MODEL_TEXT)
    model_fields = model_list["item_fields"]
    common_fields = ["name", "source", "api_key", "local_url", "proxy_url", "use_proxy", "model", "wait_seconds"]
    # 列表编辑器按字典顺序显示；把 4 个可见字段排在前，编号（自动）放最后。
    model_list["item_fields"] = {
        name: model_fields[name] for name in common_fields + [name for name in model_fields if name not in common_fields]
    }
    model_list["hint"] = (
        "只需填写模型名字、服务来源、API 密钥（本地留空）、代理地址与是否走代理、工作流文件，以及出图等待上限。"
        "服务地址由来源自动决定；提示词、画风、采样步数等绘图细节都写在工作流 JSON 里；编号由插件自动分配。"
    )

    model_selectors = {
        "basic": {"default_txt2img_model": "使用 model1"},
    }
    for section_name, selectors in model_selectors.items():
        for name, empty_label in selectors.items():
            sections[section_name]["fields"][name].update(
                ui_type="text", placeholder=f"填写配置编号；留空{empty_label}" if empty_label else "填写配置编号，例如 model1",
            )

    def split(source: str, key: str, title: str, names: List[str], *, collapsed: bool = False, description: str = "") -> None:
        section = sections[source]
        sections[key] = {
            **section, "name": source, "title": title, "description": description,
            "collapsed": collapsed, "fields": {name: section["fields"].pop(name) for name in names},
        }

    split("basic", "model_defaults", "默认使用哪个模型", ["default_txt2img_model"], description="填写上方模型的配置编号；只用一个模型时通常保持默认。")
    sections["plugin"].update(title="开始使用", description="先到「模型配置」填写 ComfyUI 服务与工作流，再开启插件并保存；对麦麦说“画一只猫”验证。")
    sections["plugin"]["fields"]["name"]["hidden"] = True
    sections["plugin"]["fields"]["config_version"]["hidden"] = True
    sections["models"].update(title="模型列表", description="此处始终显示完整表单。启用插件并保存后，可打开侧栏「绘卷控制台」即时调整参数。", collapsed=False)
    sections["decrypt"].update(
        title="解密模型",
        description="工作流产出 .latent 文件时自动用所选模型解密出最终图片；解密模型留空则不启用。",
        collapsed=False,
    )
    sections["basic"].update(title="聊天画图", description="选择默认模型和使用方式；不确定的选项可以保持默认。")
    schema["layout"] = {"type": "tabs", "tabs": [
        {"id": "start", "title": "开始使用", "sections": ["plugin", "basic"]},
        {"id": "models", "title": "模型配置", "sections": ["models", "model_defaults", "decrypt"]},
    ]}
    return schema

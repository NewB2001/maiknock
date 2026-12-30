# -*- coding: utf-8 -*-
"""工作流「是否支持图生图（读参考图）」的静态检测（2026-12-30 图生图）。

口径（需求文档《需求文档-图生图-2026-12-30》§6）：
- 模型卡片**不加**「是否支持图生图」开关，由代码读该模型绑定的工作流判断；
- 看有没有「读取图片」的入口节点（LoadImage 系），**且**它接进了出图流程
  （沿连线能走到出图节点，不是孤立辅助节点）；
- 读不到 / 非 API 格式 / 扫不出 ⇒ 一律按**不支持**处理（保守：不送图、不报错）。

纯静态分析（只读工作流 JSON），可离线单测。
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List

#: name 里带这些词的加载器不是「读参考图」的入口（如 ImageOnlyCheckpointLoader）。
_NON_IMAGE_INPUT_HINTS = ("checkpoint", "lora", "vae", "clip", "unet", "model")


def is_image_loader_type(class_type: str) -> bool:
    """class_type 是不是「读取图片」的入口节点（LoadImage 系）。

    核心是 ``LoadImage``；兼容常见自定义命名（LoadImageMask / LoadImageBase64 /
    LoadImageFromUrl / ImageLoader 等）。名称里含模型类关键字的加载器一律排除。
    """
    low = str(class_type or "").strip().lower()
    if not low:
        return False
    if any(hint in low for hint in _NON_IMAGE_INPUT_HINTS):
        return False
    if low.startswith("loadimage") or low in {
        "imageload", "imageloader", "imageupload", "uploadimage",
        "loadimagefromurl", "loadimagebase64", "loadimagefrompath",
    }:
        return True
    return "loadimage" in low or "imageload" in low


def _is_output_type(class_type: str) -> bool:
    """出图节点（保存 / 预览）：SaveImage / PreviewImage / SaveLatent 等。"""
    low = str(class_type or "").strip().lower()
    return "save" in low or "preview" in low


def collect_nodes(workflow: Any) -> Dict[str, Dict[str, Any]]:
    """API 格式工作流 → ``{node_id: node}``；非 dict / 没有 class_type 返回空字典。"""
    if not isinstance(workflow, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for key, node in workflow.items():
        if isinstance(node, dict) and isinstance(node.get("class_type"), str):
            out[str(key)] = node
    return out


def _node_sort_key(node_id: str) -> Any:
    text = str(node_id)
    try:
        return (0, int(text))
    except (TypeError, ValueError):
        return (1, text)


def _link_targets(value: Any, known: Dict[str, Any]) -> List[str]:
    """解析一个 input 值里的连线目标（ComfyUI 连线形如 ``["5", 0]``）。

    只认「长度为 2 的列表、第二项是整数、第一项是已知节点 id」的形状，
    避免把 ``[width, height]`` 之类的普通数组误当连线。
    """
    if (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and isinstance(value[1], int)
        and not isinstance(value[1], bool)
        and str(value[0]) in known
    ):
        return [str(value[0])]
    return []


def find_image_input_nodes(workflow: Any) -> List[str]:
    """工作流里全部「读图入口」节点 id（按节点号升序）。"""
    nodes = collect_nodes(workflow)
    ids = [
        nid for nid, node in nodes.items()
        if is_image_loader_type(str(node.get("class_type") or ""))
    ]
    return sorted(ids, key=_node_sort_key)


def wired_image_input_nodes(workflow: Any) -> List[str]:
    """「读图入口」里**接进了出图流程**的那些（从输出节点反向可达；按节点号升序）。

    孤立的读图节点（输出没被任何节点消费、或连不到保存 / 预览节点）不算，
    避免把放大 / 修脸 / 辅助预处理节点误判成「支持图生图」。
    """
    nodes = collect_nodes(workflow)
    loaders = set(find_image_input_nodes(workflow))
    if not loaders:
        return []
    parents: Dict[str, List[str]] = {}
    for nid, node in nodes.items():
        ps: List[str] = []
        inputs = node.get("inputs")
        if isinstance(inputs, dict):
            for value in inputs.values():
                for target in _link_targets(value, nodes):
                    if target != nid and target not in ps:
                        ps.append(target)
        parents[nid] = ps
    outputs = [
        nid for nid, node in nodes.items()
        if _is_output_type(str(node.get("class_type") or ""))
    ]
    reachable = set()
    stack = list(outputs)
    while stack:
        cur = stack.pop()
        if cur in reachable:
            continue
        reachable.add(cur)
        for parent in parents.get(cur, ()):
            if parent not in reachable:
                stack.append(parent)
    return sorted((nid for nid in loaders if nid in reachable), key=_node_sort_key)


def _workflow_path(plugin_dir: str, workflow_name: str) -> str:
    name = str(workflow_name or "").strip()
    if not name:
        return ""
    if os.path.isabs(name):
        return name
    return os.path.join(str(plugin_dir or ""), "workflow", name)


def analyze_workflow_image_input(plugin_dir: str, workflow_name: str) -> Dict[str, Any]:
    """检测指定工作流是否支持参考图输入。

    返回 ``{"supported": bool, "loaders": [...], "wired": [...], "placeholder": bool, "error": str}``：
    ``loaders`` 是全部读图入口，``wired`` 是其中接进出图流程的；模板里显式写了
    ``${reference_image*}`` 占位符的（如 SnapRefSimple 不经过 LoadImage）也算支持。
    """
    result: Dict[str, Any] = {
        "supported": False, "loaders": [], "wired": [], "placeholder": False, "error": "",
    }
    name = str(workflow_name or "").strip()
    if not name:
        result["error"] = "未配置工作流"
        return result
    path = _workflow_path(plugin_dir, name)
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            raw_text = fh.read()
        data = json.loads(raw_text)
    except (OSError, ValueError) as exc:
        result["error"] = f"读取工作流失败：{exc}"
        return result
    nodes = collect_nodes(data)
    if not nodes:
        result["error"] = "工作流不是 API 格式（没有 class_type 节点）"
        return result
    result["loaders"] = find_image_input_nodes(data)
    result["wired"] = wired_image_input_nodes(data)
    result["placeholder"] = "${reference_image" in raw_text
    result["supported"] = bool(result["wired"]) or bool(result["placeholder"])
    return result


def workflow_supports_image_input(plugin_dir: str, workflow_name: str) -> bool:
    """布尔快捷方式：该工作流是否支持参考图输入（读不到 / 判断不出 ⇒ False）。"""
    return bool(analyze_workflow_image_input(plugin_dir, workflow_name).get("supported"))

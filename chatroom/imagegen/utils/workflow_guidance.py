"""Extract positive style and negative constraints from a ComfyUI API workflow."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

_MAX_GUIDANCE_CHARS = 1600
_MAX_NODE_CHARS = 500
_MAX_WORKFLOW_BYTES = 8 * 1024 * 1024


def _node_title(node: Dict[str, Any]) -> str:
    meta = node.get("_meta")
    return str(meta.get("title") or "").lower() if isinstance(meta, dict) else ""


def _workflow_path(plugin_dir: str, workflow_name: str) -> Path:
    root = (Path(plugin_dir) / "workflow").resolve()
    supplied = Path(str(workflow_name or "").strip())
    if not str(workflow_name or "").strip():
        raise ValueError("workflow name is empty")
    candidate = supplied.resolve() if supplied.is_absolute() else (root / supplied).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("workflow path escapes workflow directory")
    return candidate


def read_workflow_guidance(plugin_dir: str, workflow_name: str) -> Dict[str, List[str]]:
    """Read text encoder nodes marked as positive/negative guidance.

    Only static CLIPTextEncode text is exposed to the optimizer; prompt placeholders
    are excluded. Node metadata titles and conditioning graph links determine polarity.
    """
    path = _workflow_path(plugin_dir, workflow_name)
    if path.stat().st_size > _MAX_WORKFLOW_BYTES:
        raise ValueError("workflow file exceeds guidance scan limit")
    raw = path.read_text(encoding="utf-8")
    workflow = json.loads(raw)
    if not isinstance(workflow, dict):
        return {"positive": [], "negative": []}

    positive_ids: set[str] = set()
    negative_ids: set[str] = set()
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        title = _node_title(node)
        if any(word in title for word in ("negative", "负面", "不想要", "排除")):
            negative_ids.add(str(node_id))
        if any(word in title for word in ("positive", "正面", "主体", "画风", "风格")):
            positive_ids.add(str(node_id))

    reachable_positive_ids: set[str] = set()

    def trace(source: Any, visited: set[str]) -> None:
        if not isinstance(source, list) or not source:
            return
        node_id = str(source[0])
        if node_id in visited:
            return
        visited.add(node_id)
        upstream = workflow.get(node_id)
        if not isinstance(upstream, dict):
            return
        for value in (upstream.get("inputs") or {}).values():
            if isinstance(value, list) and value and isinstance(value[0], (str, int)):
                trace(value, visited)

    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        node_type = str(node.get("class_type") or "").lower()
        title = _node_title(node)
        inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
        if "conditioningcombine" in node_type or any(w in title for w in ("合并正面", "正面合并", "positive combine")):
            for input_name, target in inputs.items():
                if input_name.startswith(("positive", "conditioning", "条件")):
                    trace(target, reachable_positive_ids)
    positive_ids.update(reachable_positive_ids)

    guidance: Dict[str, List[str]] = {"positive": [], "negative": []}
    for node_id, node in workflow.items():
        if not isinstance(node, dict) or str(node.get("class_type") or "") != "CLIPTextEncode":
            continue
        text = str((node.get("inputs") or {}).get("text") or "").strip()
        if not text or "${" in text or "$prompt" in text:
            continue
        text = " ".join(text.split())[:_MAX_NODE_CHARS]
        title = _node_title(node)
        if str(node_id) in negative_ids:
            guidance["negative"].append(text)
        elif str(node_id) in positive_ids or not title:
            guidance["positive"].append(text)

    for key in guidance:
        guidance[key] = guidance[key][:4]
        guidance[key] = [text[:_MAX_GUIDANCE_CHARS] for text in guidance[key]]
    return guidance

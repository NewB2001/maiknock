"""控制台「快速绘图」角色栏：角色数据的校验与归一化（2026-12-30）。

角色栏的每个标签带一份冻结的造型快照（性别 / 年龄 / 身材 / 发型 / 服装）与角色名字。
校验全部在代码层完成（未选造型、名字非空、不重名），不交给大模型判断。

两种形态：
- ``parse_console_characters``：提交给开始绘图 / 提示词优化时的严格校验（草稿标签会被拒）。
- ``normalize_console_store``：保存到配置文件时的宽松归一化（允许未选造型、名字为空的草稿标签）。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

#: 角色名字最大长度（与前端输入框 maxlength 保持一致）
MAX_NAME_CHARS = 60
#: 单次最多角色数（防止异常大载荷）
MAX_CHARACTERS = 50
#: 造型快照里允许的字段
SNAPSHOT_FIELDS = ("gender", "age", "body", "hair", "clothing")
#: 持久化标签允许出现的来源
SOURCES = ("wardrobe", "bot")
#: 持久化 JSON 字符串的最大长度（字符）
MAX_STORE_CHARS = 60000


def _clean_ref_ids(raw: Any) -> List[str]:
    """参考图指纹列表（≤5 张、64 位小写 sha256、去重保序）；坏数据当空。

    2026-12-30 图生图：「添加角色」档位悄悄带图 —— 标签里带所选造型的参考图指纹，
    生图时由后端从公账按指纹取图（不在快速绘图窗口显示图片）。
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[str] = []
    for item in raw:
        digest = str(item or "").strip().lower()
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            continue
        if digest not in out:
            out.append(digest)
        if len(out) >= 5:
            break
    return out


def _store_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """把一个标签对象归一化为只含字符串字段的紧凑结构。"""
    return {
        "source": str(item.get("source") or "").strip(),
        "source_id": str(item.get("source_id") or "").strip(),
        "source_label": str(item.get("source_label") or "").strip(),
        "default_name": str(item.get("default_name") or "").strip(),
        "name": str(item.get("name") or "").strip(),
        **{field: str(item.get(field) or "").strip() for field in SNAPSHOT_FIELDS},
        "ref_images": _clean_ref_ids(item.get("ref_images")),
    }


def parse_console_characters(raw: Any) -> Tuple[List[Dict[str, str]], str]:
    """解析并校验控制台角色栏数据（提交生成 / 优化时使用）。

    ``raw`` 可以是 JSON 字符串、列表或 None；返回 ``(归一化后的角色列表, 错误提示)``。
    校验失败时列表为空、错误提示为人民语言；没有角色时返回 ``([], "")``。
    """
    if raw is None or raw == "" or raw == []:
        return [], ""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return [], ""
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return [], "角色栏数据无效，请重新选择角色。"
    else:
        data = raw
    if data is None:
        return [], ""
    if not isinstance(data, list):
        return [], "角色栏数据无效，请重新选择角色。"
    if len(data) > MAX_CHARACTERS:
        return [], f"角色太多了，一次最多选择 {MAX_CHARACTERS} 个角色。"
    out: List[Dict[str, str]] = []
    seen: Dict[str, int] = {}
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            return [], "角色栏数据无效，请重新选择角色。"
        source = str(item.get("source") or "").strip()
        if source not in SOURCES:
            return [], f"第 {index} 个角色还没选造型。"
        name = str(item.get("name") or "").strip()
        if not name:
            return [], f"第 {index} 个角色还没填角色名字。"
        if len(name) > MAX_NAME_CHARS:
            return [], f"第 {index} 个角色的名字太长了（最多 {MAX_NAME_CHARS} 个字）。"
        if name in seen:
            return [], f"角色名字不能重复：『{name}』已经用过了。"
        seen[name] = index
        entry: Dict[str, Any] = {"name": name, "source": source}
        for field in SNAPSHOT_FIELDS:
            entry[field] = str(item.get(field) or "").strip()
        entry["ref_images"] = _clean_ref_ids(item.get("ref_images"))
        out.append(entry)
    return out, ""


def normalize_console_store(raw: Any) -> Tuple[str, str]:
    """把角色栏持久化数据归一化为 JSON 字符串（保存配置时使用）。

    允许草稿标签（未选造型、名字为空）；只校验结构与长度，不做业务拦截。
    返回 ``(JSON 字符串, 错误提示)``；失败时字符串为空。
    """
    if raw is None or raw == "":
        return "[]", ""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return "[]", ""
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return "", "角色栏数据无效，请重新选择角色。"
    else:
        data = raw
    if data is None:
        return "[]", ""
    if not isinstance(data, list):
        return "", "角色栏数据无效，请重新选择角色。"
    if len(data) > MAX_CHARACTERS:
        return "", f"角色太多了，一次最多选择 {MAX_CHARACTERS} 个角色。"
    items: List[Dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            return "", "角色栏数据无效，请重新选择角色。"
        items.append(_store_item(item))
    encoded = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) > MAX_STORE_CHARS:
        return "", "角色栏内容太长了，请减少角色数量。"
    return encoded, ""

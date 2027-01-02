# -*- coding: utf-8 -*-
"""聊天室「通用」页宿主开关的跨 Bot 脱轨检测（纯逻辑，可离线单测）。

判据（2026-12-17 用户拍板）：**任一 Bot 的宿主开关值 ≠ 插件默认值** 就算脱轨，
不再以“当前 Bot”为基准 —— 当前 Bot 自己偏离默认值时也要报错。

背景：插件的「宿主配置」保存时会把快捷开关同步写进本机所有在册 Bot 的
bot_config.toml（写前备份），同时把插件配置镜像写到共享控制台存储；但各 Bot
的宿主开关仍可能被单独改动而成为独立真值。页面只显示当前 Bot 的值，看不出
哪些 Bot 偏离了插件默认值，这里把差异算出来，交给页面标红 + 顶部报错。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence, Tuple

#: (插件分组, 字段名, 页面显示名) —— 与 plugin._HOST_SHORTCUTS 一一对应
SHORTCUT_FIELDS: Tuple[Tuple[str, str, str], ...] = (
    ("reply_format", "enable_response_post_process", "回复后处理"),
    ("reply_format", "remove_bracket_content", "去掉括号内容"),
    ("memory_cross", "mentioned_bot_reply", "提及必回复"),
)


def _flag(value: Any) -> str:
    return "开启" if bool(value) else "关闭"


def compute(
    entries: Sequence[Dict[str, Any]],
    defaults: Mapping[Tuple[str, str], bool],
) -> Dict[str, Any]:
    """比较每个 Bot 的宿主开关真值与**插件默认值**。

    ``entries`` 每项：``{bot_id, name, is_self, values: {(section, key): bool}, error}``。
    读不到配置的 Bot 也列入提示（标成「读取失败」），不静默放过。
    """
    out: Dict[str, Any] = {
        "ok": True, "fields": {}, "errors": [],
        "self": next((
            str(e.get("name") or e.get("bot_id") or "")
            for e in entries if e.get("is_self")
        ), ""),
    }
    for section, key, label in SHORTCUT_FIELDS:
        default = defaults.get((section, key))
        if default is None:
            out["errors"].append(f"缺插件默认值：{section}.{key}")
            continue
        deviants: List[Dict[str, Any]] = []
        for entry in entries:
            name = str(entry.get("name") or entry.get("bot_id") or "未命名 Bot")
            err = str(entry.get("error") or "").strip()
            if err:
                deviants.append({
                    "name": name, "value": "读取失败", "reason": err,
                    "is_self": bool(entry.get("is_self")),
                })
                continue
            value = (entry.get("values") or {}).get((section, key))
            if value is None:
                # 宿主没写这个键 ⇒ 运行时按插件默认值走，不算脱轨。
                continue
            if bool(value) != bool(default):
                deviants.append({
                    "name": name, "value": _flag(value), "reason": "",
                    "is_self": bool(entry.get("is_self")),
                })
        if deviants:
            out["fields"][f"{section}.{key}"] = {
                "section": section,
                "key": key,
                "label": label,
                "default": _flag(default),
                "deviants": deviants,
            }
    return out


def describe(field: Dict[str, Any]) -> str:
    """给顶部通知栏 / 悬浮提示用的一行中文说明。"""
    deviants = ", ".join(
        f"{d.get('name')}({d.get('value')})" for d in field.get("deviants") or []
    )
    return (
        f"{field.get('label')}：插件默认「{field.get('default')}」，"
        f"但 {deviants} 不一致（宿主配置是每个 Bot 独立的，请在各自宿主页面对齐）"
    )

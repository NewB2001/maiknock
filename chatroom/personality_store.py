# -*- coding: utf-8 -*-
"""麦麦聊天室 · 每只 Bot「当前人格」的读写（宿主 bot_config.toml）。

需求文档《人格功能说明》§5：聊天室「身份与人格」页是这只 Bot 当前人格的权威来源，
既能读也能写——看到的七要素就是她正在用的，改完保存即生效（下一次回复起生效）。

七要素与宿主 ``bot_config.toml`` 的对应：

| 界面字段 | 配置位置 |
|---|---|
| name（当前人设 = 这套人格的名字） | ``[personality].selected_profile`` |
| nickname（机器人昵称） | ``[bot].nickname`` |
| persona（人格设定） | ``[personality].personality`` |
| behavior_style（行为风格） | ``[personality].behavior_style`` |
| reply_style（表达风格） | ``[personality].reply_style`` |
| group_chat_prompt（群聊提示词） | ``[chat.reply_style].group_chat_prompt`` |
| private_chat_prompt（私聊提示词） | ``[chat.reply_style].private_chat_prompts`` |

规则（§1 / 规则 1）：
- 宿主原本的「备用表达风格」（``multiple_reply_style`` / ``multiple_probability``）
  不展示、不编辑、不生成，本模块一个字都不碰；
- 写回只动这七个键（外加：若 ``[personality].profiles`` 里正好有与当前人设同名的
  那条宿主档案，把它的五项内容同步成刚写进去的值，避免宿主 WebUI 里那条档案显示旧值）；
  其余配置、注释、键顺序一律保留（tomlkit 读改写）；
- 改动前首次备份 ``bot_config.toml.maiknock.bak``（只留最初那份），写临时文件 +
  fsync + ``os.replace`` 原子替换；宿主对 bot_config.toml 是 600ms 热重载 ⇒ 改完即生效。

纯逻辑模块（只依赖标准库 + tomlkit，tomlkit 缺失时才报错）⇒ 可离线单测。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Mapping

#: 七要素（界面字段名，顺序即界面顺序）
PERSONALITY_FIELDS = (
    "name",
    "nickname",
    "persona",
    "behavior_style",
    "reply_style",
    "group_chat_prompt",
    "private_chat_prompt",
)

def _load_toml(text: str) -> Dict[str, Any]:
    """用标准库 tomllib（3.11+）或 tomli 解析；都没有返回空 dict。"""
    try:
        import tomllib

        data = tomllib.loads(text)
    except Exception:  # noqa: BLE001
        try:
            import tomli

            data = tomli.loads(text)
        except Exception:  # noqa: BLE001
            return {}
    return data if isinstance(data, dict) else {}


def _as_table(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def read_bot_personality(config_path: Any) -> Dict[str, str]:
    """读某只 Bot 的当前人格七要素；读不到 / 缺字段一律补空串（七键永远齐全）。"""
    out: Dict[str, str] = {field: "" for field in PERSONALITY_FIELDS}
    path = Path(config_path)
    if not path.is_file():
        return out
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    data = _load_toml(text)
    bot = _as_table(data.get("bot"))
    personality = _as_table(data.get("personality"))
    chat = _as_table(data.get("chat"))
    reply_style = _as_table(chat.get("reply_style"))
    out["name"] = str(personality.get("selected_profile") or "")
    out["nickname"] = str(bot.get("nickname") or "")
    out["persona"] = str(personality.get("personality") or "")
    out["behavior_style"] = str(personality.get("behavior_style") or "")
    out["reply_style"] = str(personality.get("reply_style") or "")
    out["group_chat_prompt"] = str(reply_style.get("group_chat_prompt") or "")
    out["private_chat_prompt"] = str(reply_style.get("private_chat_prompts") or "")
    return out


def _ensure_table(doc: Any, *keys: str) -> Any:
    """确保 doc 下有一条嵌套 table 路径（缺失就补空 table），返回最内层 table。"""
    import tomlkit

    cur = doc
    for key in keys:
        child = cur.get(key) if hasattr(cur, "get") else None
        if child is None or not hasattr(child, "get"):
            child = tomlkit.table()
            cur[key] = child
        cur = child
    return cur


def write_bot_personality(config_path: Any, fields: Mapping[str, Any]) -> Dict[str, Any]:
    """把七要素写回某只 Bot 的 ``bot_config.toml``（只动传入的键）。

    返回 ``{"ok": bool, "changed": bool, "reason": str, "path": str}``。
    - 没变化不写盘（``changed=False``）；
    - 改动前首次备份 ``<文件名>.maiknock.bak``（只留最初那份）；
    - tomlkit 保留注释与其余配置，tmp + fsync + os.replace 原子替换；
    - 若 ``[personality].profiles`` 里有与当前人设同名的档案，同步它的五项内容。
    """
    path = Path(config_path)
    if not path.is_file():
        return {"ok": False, "changed": False, "reason": f"配置文件不存在：{path}", "path": str(path)}
    try:
        import tomlkit
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "changed": False, "reason": f"缺 tomlkit：{exc!r}", "path": str(path)}
    try:
        text = path.read_text(encoding="utf-8")
        doc = tomlkit.parse(text)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "changed": False, "reason": f"解析失败：{exc!r}", "path": str(path)}

    patch: Dict[str, str] = {}
    for field in PERSONALITY_FIELDS:
        if field in fields:
            patch[field] = str(fields.get(field) or "").strip()

    try:
        if "nickname" in patch:
            bot_tbl = _ensure_table(doc, "bot")
            bot_tbl["nickname"] = patch["nickname"]
        if any(k in patch for k in ("name", "persona", "behavior_style", "reply_style")):
            pers_tbl = _ensure_table(doc, "personality")
            if "name" in patch:
                pers_tbl["selected_profile"] = patch["name"]
            if "persona" in patch:
                pers_tbl["personality"] = patch["persona"]
            if "behavior_style" in patch:
                pers_tbl["behavior_style"] = patch["behavior_style"]
            if "reply_style" in patch:
                pers_tbl["reply_style"] = patch["reply_style"]
        if "group_chat_prompt" in patch or "private_chat_prompt" in patch:
            chat_reply = _ensure_table(doc, "chat", "reply_style")
            if "group_chat_prompt" in patch:
                chat_reply["group_chat_prompt"] = patch["group_chat_prompt"]
            if "private_chat_prompt" in patch:
                chat_reply["private_chat_prompts"] = patch["private_chat_prompt"]
        # 宿主档案同步：与当前人设同名的那条档案，把五项内容对齐（不碰备用表达风格）
        pers_tbl = doc.get("personality") if hasattr(doc, "get") else None
        if hasattr(pers_tbl, "get"):
            selected = str(pers_tbl.get("selected_profile") or "").strip()
            profiles = pers_tbl.get("profiles")
            if selected and profiles is not None:
                for item in profiles:
                    if not hasattr(item, "get"):
                        continue
                    if str(item.get("name") or "").strip() != selected:
                        continue
                    if "persona" in patch:
                        item["personality"] = patch["persona"]
                    if "behavior_style" in patch:
                        item["behavior_style"] = patch["behavior_style"]
                    if "reply_style" in patch:
                        item["reply_style"] = patch["reply_style"]
                    if "group_chat_prompt" in patch:
                        item["group_chat_prompt"] = patch["group_chat_prompt"]
                    if "private_chat_prompt" in patch:
                        item["private_chat_prompts"] = patch["private_chat_prompt"]
                    break
        new_text = tomlkit.dumps(doc)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "changed": False, "reason": f"改写失败：{exc!r}", "path": str(path)}

    if new_text == text:
        return {"ok": True, "changed": False, "reason": "", "path": str(path)}
    try:
        bak = path.with_name(path.name + ".maiknock.bak")
        if not bak.exists():
            bak.write_text(text, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    try:
        tmp = path.with_name(path.name + ".maiknock.tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(new_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "changed": False, "reason": f"写回失败：{exc!r}", "path": str(path)}
    return {"ok": True, "changed": True, "reason": "", "path": str(path)}

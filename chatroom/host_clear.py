# -*- coding: utf-8 -*-
"""麦麦聊天室 · 回档收尾：让**宿主自己**清掉会话的内存上下文（2026-12-27 方案②）。

⚠️⚠️ 临时绕路，不是长期设计（2026-12-27 定调；改这个文件或调用方之前先读这一段）⚠️⚠️
    本文件是「宿主没给插件清上下文接口」时的权宜之计：改用户 bot_config.toml 白名单 +
    角色账号模拟发 /clear + 轮询数据库标记，依赖三处**未文档化**的宿主内部契约：
      1) plugin.command_permissions["core.clear"] 的配置结构；
      2) 入站信封 sender_info.user_info 必须带 user_nickname（缺了宿主静默吞异常、超时）；
      3) mai_messages 里 is_command=1 且 additional_config.maisaka_context_cleared 的标记。
    宿主一次重构就可能让这里静默失效；而且让插件去写用户配置本身就越界。
    → 官方诉求已提 issue：https://github.com/Mai-with-u/MaiBot/issues/2692
      （建议宿主提供 host.clear_chat_context(session_id) 之类的插件可调用能力）
    → 官方能力一旦可用：**本文件整文件删除**，service._clear_host_sessions_context 改调
      官方 API（对外返回 {ok, sessions:{sid:{ok,sent,marker_ts}}, max_marker_ts} 约定保留）。
      别在方案②上继续加功能。
    → 宿主发新版本 / 插件 SDK 更新 / #2692 有回复时：先核对宿主是否已有清上下文能力，
      再决定删还是留。迁移表与核对步骤见补丁详情文档
      《issue草稿-插件无法清空宿主会话运行时上下文建议开放正式接口.md》§3 / §4
      （本机桌面：麦麦注意事项/补丁详情/功能建议/）。

背景（为什么不是“在插件里直接调宿主函数”）：
- 宿主心流把每条聊天流的上下文缓存在**宿主进程内存**里（24 小时才淘汰）。
- 插件跑在独立的 Runner 进程；在插件里 ``import heartflow_manager`` 拿到的是
  本进程里的空单例（2026-12-27 实测：``运行时存在=False``，清了个寂寞）。
- 宿主能给插件的能力只有只读的 ``config.get/*``，没有“清某会话上下文”的入口；
  宿主官方清理入口只有 **``/clear`` 指令**（``bot.py`` →
  ``heartflow_manager.clear_chat_history_context``：停运行时 + 清 planner 会话 +
  清 chat_manager 末条消息缓存）。

所以这里走「插件模拟用户发一条 /clear」：
1. **权限**：``/clear`` 是受保护命令，``command_permissions["core.clear"]`` 默认
   只放 ``internal:owner``。插件像 ``talkrules`` / ``private_pause`` 一样**直接改
   宿主 ``bot_config.toml``**（tomlkit 保注释 → 只动自己的键 → tmp+os.replace
   原子替换），把聊天室角色账号（``webui:user.custom_…`` / ``webui:bot.…``）写进
   ``allow_users``。宿主对 bot_config.toml 是 600ms 热重载 ⇒ 改完 ~1 秒生效，
   不用重启、重启也不丢。
2. **执行**：调用方走 maim 网关以角色账号发 ``/clear``（platform=webui）。
3. **确认**：宿主执行成功会在 ``mai_messages`` 落一条 ``is_command=1`` 且
   ``additional_config`` 含 ``maisaka_context_cleared`` 的命令消息
   （``mark_clear_context_command``）——轮询到这条标记 =「宿主真的清了」。
4. **收尾**（2026-12-28 改为后台异步）：调用方只**发** /clear 立刻返回（同步链路
   不等标记，回档接口 10 秒硬上限），由 ``service._watch_clear_markers`` 在后台
   等标记；确认后**删掉这条标记消息**（``delete_clear_markers``）——宿主恢复上下文
   按最后一条标记截断（``select_messages_after_latest_clear_marker``），标记留在库里
   会把回档保留的旧剧情也丢掉。宿主忙时标记可能一直不来，后台会补发一次并记告警。

纯逻辑模块（无宿主导入）⇒ 可离线单测。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List

#: 宿主 /clear 命令 ID（受保护命令，走 command_permissions 白名单）
CLEAR_COMMAND_ID = "core.clear"

#: 宿主命令消息落库时写入 additional_config 的清理标记键
CLEAR_MARKER_KEY = "maisaka_context_cleared"

#: /clear 指令文本
CLEAR_COMMAND_TEXT = "/clear"


def _as_list(value: Any) -> List[str]:
    out: List[str] = []
    try:
        for item in value:
            s = str(item).strip()
            if s:
                out.append(s)
    except Exception:  # noqa: BLE001
        return []
    return out


def ensure_clear_allow_users(config_path: Path, scoped_users: Iterable[str]) -> Dict[str, Any]:
    """把 ``scoped_users`` 并入 bot_config.toml 的 core.clear 白名单（幂等）。

    ⚠️ 方案②临时绕路的一部分（改用户配置只是权宜之计，不是长期设计；见模块头 / #2692）。

    只加不删：``internal:owner`` 以及用户自己配的其它账号一律保留；
    ``allow_chats`` 与其它命令的规则一个字不动。没变化不写盘。
    改动前首次备份 ``bot_config.toml.maiknock.bak``（只留最初那份）。
    """
    path = Path(config_path)
    if not path.is_file():
        return {"ok": False, "changed": False, "reason": f"配置文件不存在：{path}"}
    want = [u for u in (str(x).strip() for x in scoped_users) if u]
    if not want:
        return {"ok": True, "changed": False, "added": [], "path": str(path)}
    try:
        import tomlkit
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "changed": False, "reason": f"缺 tomlkit：{exc!r}"}
    try:
        text = path.read_text(encoding="utf-8")
        doc = tomlkit.parse(text)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "changed": False, "reason": f"解析失败：{exc!r}"}

    # ⚠️ 路径是 plugin.command_permissions（bot_config.toml 的 [plugin] 段里）
    plugin_tbl = doc.get("plugin") if hasattr(doc, "get") else None
    cp = plugin_tbl.get("command_permissions") if hasattr(plugin_tbl, "get") else None
    if cp is None:
        return {"ok": False, "changed": False, "reason": "配置里没有 plugin.command_permissions"}
    rule = cp.get(CLEAR_COMMAND_ID) if hasattr(cp, "get") else None
    if rule is None:
        # 没有就按宿主默认形状补一条（只有 allow_users / allow_chats 两个键）
        try:
            rule = tomlkit.inline_table()
            rule["allow_users"] = tomlkit.array()
            rule["allow_chats"] = tomlkit.array()
            cp[CLEAR_COMMAND_ID] = rule
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "changed": False, "reason": f"补建 {CLEAR_COMMAND_ID} 规则失败：{exc!r}"}
    allow_users = rule.get("allow_users") if hasattr(rule, "get") else None
    if allow_users is None:
        try:
            allow_users = tomlkit.array()
            rule["allow_users"] = allow_users
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "changed": False, "reason": f"补建 allow_users 失败：{exc!r}"}
    existing = _as_list(allow_users)
    added: List[str] = []
    for u in want:
        if u not in existing:
            allow_users.append(u)
            existing.append(u)
            added.append(u)
    if not added:
        return {"ok": True, "changed": False, "added": [], "path": str(path)}

    try:
        bak = path.with_name(path.name + ".maiknock.bak")
        if not bak.exists():
            bak.write_text(text, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    try:
        new_text = tomlkit.dumps(doc)
        tmp = path.with_name(path.name + ".maiknock.tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(new_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "changed": False, "reason": f"写回失败：{exc!r}"}
    return {"ok": True, "changed": True, "added": added, "path": str(path)}


def _parse_ts(raw: Any) -> float:
    s = str(raw or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return float(time.mktime(time.strptime(s, fmt)))
        except (ValueError, OverflowError):
            continue
    return 0.0


def _is_clear_marker(additional_config: Any) -> bool:
    raw = str(additional_config or "").strip()
    if CLEAR_MARKER_KEY not in raw:
        return False
    try:
        cfg = json.loads(raw)
    except Exception:  # noqa: BLE001
        cfg = None
    if isinstance(cfg, dict):
        return cfg.get(CLEAR_MARKER_KEY) is True
    return True


def wait_clear_marker(
    db_path: Path,
    session_id: str,
    since_epoch: float,
    timeout: float = 4.0,
    poll: float = 0.15,
) -> Dict[str, Any]:
    """轮询宿主 ``mai_messages``，等该会话的 /clear 命令标记落库。

    ⚠️ 方案②临时绕路：靠宿主内部标记反推成功与否，官方清上下文 API 落地后随本文件一起删。

    返回 ``{ok, marker_ts}``；超时 ``{ok: False, reason}``。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return {"ok": False, "reason": "缺会话 id"}
    since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(since_epoch)))
    deadline = time.time() + max(0.2, float(timeout))
    dbp = str(db_path)
    while True:
        try:
            con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=1.0)
            try:
                rows = con.execute(
                    "SELECT timestamp, processed_plain_text, additional_config "
                    "FROM mai_messages WHERE session_id=? AND timestamp > ? "
                    "ORDER BY id DESC LIMIT 20",
                    (sid, since_str),
                ).fetchall()
            finally:
                con.close()
            for row in rows:
                txt = str(row[1] or "").strip()
                if txt != CLEAR_COMMAND_TEXT:
                    continue
                if _is_clear_marker(row[2]):
                    return {"ok": True, "marker_ts": _parse_ts(row[0])}
        except Exception:  # noqa: BLE001
            pass
        if time.time() >= deadline:
            return {"ok": False, "reason": "等 /clear 标记超时"}
        time.sleep(poll)


def delete_clear_markers(db_path: Path, session_id: str, since_epoch: float) -> int:
    """删掉该会话在 ``since_epoch`` 之后落库的 /clear 命令标记行（幂等，返回删了几条）。

    ⚠️ 方案②临时绕路的一部分（删标记是对宿主内部标记契约的补救，不是长期设计；
    官方清上下文 API 落地后随本文件一起删，见模块头 / issue #2692）。

    为什么必须删：宿主重建/恢复上下文时按**最后一条标记**截断
    （``select_messages_after_latest_clear_marker``）—— 标记留在库里，
    下次（或重启后）拼上下文会把标记**之前**的内容（也就是回档后保留的旧剧情）
    全部丢掉。标记只用于确认「宿主真的执行了 /clear」，确认完就删干净。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return 0
    since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(since_epoch)))
    dbp = str(db_path)
    try:
        con = sqlite3.connect(dbp, timeout=10.0)
    except Exception:  # noqa: BLE001
        return 0
    try:
        rows = con.execute(
            "SELECT id, processed_plain_text, additional_config FROM mai_messages"
            " WHERE session_id=? AND timestamp >= ?",
            (sid, since_str),
        ).fetchall()
        ids = [
            r[0] for r in rows
            if str(r[1] or "").strip() == CLEAR_COMMAND_TEXT and _is_clear_marker(r[2])
        ]
        if not ids:
            return 0
        ph = ",".join(["?"] * len(ids))
        cur = con.execute(f"DELETE FROM mai_messages WHERE id IN ({ph})", ids)
        con.commit()
        return int(cur.rowcount or 0)
    except Exception:  # noqa: BLE001
        try:
            con.rollback()
        except Exception:  # noqa: BLE001
            pass
        return 0
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass

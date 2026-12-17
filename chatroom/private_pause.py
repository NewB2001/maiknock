"""傀儡 Bot 私聊流「按流禁言」（2026-12-12）。

设计边界（用户拍板）：
- 禁言 = **只读不回、不进 Planner** —— 消息照常进流、记忆照常写。
- 禁言粒度 = **Bot 内每条聊天流**：某 Bot 对 A 私聊流禁言，不影响它对 B 私聊流、
  也不影响任何群聊流；「回到麦麦Bot」还原后该 Bot 的私聊流要恢复正常。
- 只碰 ``item_id`` 以 ``bot.`` 开头的私聊流（傀儡回投流专属约定，见
  ``collector.BOT_ACCOUNT_PREFIX``）；真实用户 ``user.*`` / QQ 号 / 群聊一律不碰。
- 走宿主现成 WebUI API ``PUT /api/chat/sessions/{sid}/private-reply-pause``，
  写 per-session 覆盖规则 + 宿主自动热重载（消息立即变「静默消费」，不进 Planner）。
  **不改宿主源码一行**，重启宿主后规则仍在（写在 bot_config.toml）。

为什么要这个模块（根因，2026-12-12 实测）：
- 宿主私聊调度 ``maisaka/turn_trigger/scheduler.py`` 的「静默消费」分支：
  ``_is_reply_frequency_silent()``（频率≤0）⇒ 消息进流、记忆写、**不进 Planner**。
- 私聊有效频率由 ``ChatConfigUtils.is_private_reply_paused(session_id)`` 决定，
  支持 per-session 规则 ``private_reply_pause_rules``（platform + item_id 精确匹配）。
- 傀儡私聊流收到对方回投 ⇒ 私聊本就无条件进 Planner ⇒ 白烧一轮 token 到
  replyer 才 abort。给这条流设 paused=true ⇒ 走静默消费 ⇒ Planner 根本不启动。

鉴权复用 ``sharing_groups.SharingGroupManager`` 的实测流程：读 host/webui.json
的 access_token → POST /api/webui/auth/verify 换 CookieJar → 带 cookie 打
``/api/host/bots/{bot}/proxy/api/chat/sessions/{sid}/private-reply-pause``。
所有失败只记日志、返回报告，**绝不抛异常**影响投递/转换主链路。
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from .identity import DEFAULT_PLATFORM, session_id_for_private

_log = logging.getLogger(__name__)

#: 只有 bot.* 账号的私聊流归本模块管辖（傀儡回投约定）；真实用户/群聊一律不碰。
BOT_ACCOUNT_PREFIX = "bot."


def _is_orphan_rule(item: str, rule_platform: str, keep: Set[str], platform: str) -> bool:
    """只有 webui 平台的 bot.* 规则、且 Bot 已不在册，才算孤儿。"""
    return (
        str(rule_platform or platform) == platform
        and str(item or "").startswith(BOT_ACCOUNT_PREFIX)
        and str(item)[len(BOT_ACCOUNT_PREFIX):] not in keep
    )


def _purge_rules_text(
    text: str, keep: Set[str], platform: str = "webui"
) -> tuple[str, List[str], int]:
    """无 tomlkit 时的纯文本兜底：整块删 ``[[...private_reply_pause_rules]]``。

    只认固定块头、逐行读 ``platform`` / ``item_id``；其它行（含注释）原样保留。
    """
    header = "[[chat.reply_timing.private_reply_pause_rules]]"
    lines = text.splitlines(keepends=True)
    out: List[str] = []
    removed: List[str] = []
    kept = 0
    i = 0
    while i < len(lines):
        if lines[i].strip() != header:
            out.append(lines[i])
            i += 1
            continue
        block = [lines[i]]
        i += 1
        while i < len(lines):
            stripped = lines[i].lstrip()
            if stripped.startswith("[") and not stripped.startswith("[["):
                break
            if stripped.startswith("[["):
                break
            block.append(lines[i])
            i += 1
        item = ""
        rule_platform = platform
        for raw in block[1:]:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key == "item_id":
                item = value
            elif key == "platform":
                rule_platform = value
        if _is_orphan_rule(item, rule_platform, keep, platform):
            removed.append(item)
            if i < len(lines) and not lines[i].strip():
                i += 1       # 顺手吃掉块后空行，别留一串空行
            continue
        kept += 1
        out.extend(block)
    return "".join(out), removed, kept


def purge_orphan_rules(
    config_path: Path, keep_bot_ids: Set[str], *, platform: str = "webui",
) -> Dict[str, Any]:
    """删掉 bot_config.toml 里指向**已不存在 Bot**的私聊暂停规则。

    ★ 2026-12-17：这些规则确实是插件的傀儡机制写的（见模块 docstring），
      但宿主 WebUI 的「删规则」走 ``PUT paused=null`` 对不存在的流会 404，
      所以历史上一直删不掉（日志里刷过 HTTP404）。启动体检改成直接改配置：
      tomlkit 保注释解析（缺库时走纯文本兜底）→ 只删 bot.* 且 ID 不在
      ``keep_bot_ids`` 的规则 → tmp + ``os.replace`` 原子替换，并留一份 bak。

    ``user.*`` / 真实 QQ 号 / 在册（或工作目录还在）的 Bot 规则一律保留。
    """
    out: Dict[str, Any] = {
        "ok": False, "changed": False, "removed": [], "kept": 0,
        "backup": "", "error": "",
    }
    path = Path(config_path)
    if not path.is_file():
        out["error"] = "bot_config.toml 不存在"
        return out
    keep = {str(x) for x in (keep_bot_ids or set()) if str(x)}
    if not keep:
        # 名单读不到 ⇒ 一条都不删（宁可留垃圾，不可误伤在册 Bot）。
        out["error"] = "在册 Bot 名单为空，放弃清理"
        return out
    try:
        text = path.read_text(encoding="utf-8")
        try:
            import tomlkit
        except ImportError:
            tomlkit = None

        if tomlkit is None:
            new_text, removed, kept = _purge_rules_text(text, keep, platform)
        else:
            doc = tomlkit.loads(text)
            chat = doc.get("chat")
            timing = chat.get("reply_timing") if chat is not None else None
            rules = timing.get("private_reply_pause_rules") if timing is not None else None
            if rules is None:
                out.update(ok=True, kept=0)
                return out
            kept_items: List[Any] = []
            removed = []
            for rule in list(rules):
                raw = rule.unwrap() if hasattr(rule, "unwrap") else rule
                if not isinstance(raw, dict):
                    kept_items.append(rule)
                    continue
                item = str(raw.get("item_id") or "")
                rule_platform = str(raw.get("platform") or platform)
                if _is_orphan_rule(item, rule_platform, keep, platform):
                    removed.append(item)
                    continue
                kept_items.append(rule)
            kept = len(kept_items)
            new_array = tomlkit.array()
            for rule in kept_items:
                new_array.append(rule)
            timing["private_reply_pause_rules"] = new_array
            new_text = tomlkit.dumps(doc)

        out["kept"] = kept
        if not removed:
            out.update(ok=True)
            return out

        # 备份只在真要改时留；同一秒重复跑有 bak 覆盖也没关系（内容一致）。
        backup = path.with_name(
            path.name + ".bak-maiknock-pause-" + time.strftime("%Y%m%d_%H%M%S")
        )
        backup.write_text(text, encoding="utf-8")

        tmp = str(path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_text)
        os.replace(tmp, path)
        out.update(ok=True, changed=True, removed=removed, backup=str(backup))
        return out
    except Exception as exc:  # noqa: BLE001
        out["error"] = repr(exc)
        return out


class PrivatePauseManager:
    """一台 Bot 的私聊流禁言管理器；每次调用自成一次登录会话（无状态、可重入）。"""

    def __init__(
        self, workspace: Path, bot_id: str, timeout: float = 10.0,
        config_root: Optional[Path] = None,
    ) -> None:
        self.workspace = Path(workspace)
        self.bot_id = str(bot_id)
        self.timeout = timeout
        # ★ 2026-12-13 多 Bot：bot_config.toml 是**每个 Bot 私有**的
        #   （根工作区一份、bots/<id>/ 下各一份）。克隆 Bot 继承来的暂停规则
        #   写在它自己那份里 ⇒ 必须从本 Bot 私有目录读，不能读根工作区那份。
        #   host/config.toml（端口）与 host/webui.json（token）仍在根工作区。
        self.config_root = Path(config_root) if config_root is not None else Path(workspace)
        self.port = self._read_port()

    def _config_path(self) -> Path:
        return self.config_root / "config" / "bot_config.toml"

    def _read_port(self, default: int = 8001) -> int:
        path = self.workspace / "host" / "config.toml"
        if not path.is_file():
            return default
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return default
        in_webui = False
        for raw in lines:
            line = raw.strip()
            if line.startswith("["):
                in_webui = line.split("#", 1)[0].strip() == "[webui]"
                continue
            if not in_webui or "=" not in line:
                continue
            key, _, value = line.partition("=")
            if key.strip() == "port":
                try:
                    return int(value.split("#", 1)[0].strip())
                except ValueError:
                    return default
        return default

    # ---------------- 基础设施 ----------------

    def _login(self) -> Optional[urllib.request.OpenerDirector]:
        token_path = self.workspace / "host" / "webui.json"
        if not token_path.is_file():
            _log.warning("[聊天室][私聊禁言] 宿主凭据不存在：%s", token_path)
            return None
        try:
            token = str(json.loads(token_path.read_text(encoding="utf-8")).get("access_token") or "")
        except (OSError, ValueError) as exc:
            _log.warning("[聊天室][私聊禁言] 读宿主凭据失败：%r", exc)
            return None
        if not token:
            _log.warning("[聊天室][私聊禁言] webui.json 无 access_token")
            return None
        jar = CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar)
        )
        try:
            body = json.dumps({"token": token}).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/webui/auth/verify",
                data=body, headers={"Content-Type": "application/json"}, method="POST",
            )
            with opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            if not data.get("valid"):
                _log.warning("[聊天室][私聊禁言] 宿主登录被拒：%s", str(data)[:200])
                return None
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][私聊禁言] 宿主登录异常：%r", exc)
            return None
        return opener

    def _request(
        self, opener: urllib.request.OpenerDirector, sid: str,
        paused: Optional[bool],
    ) -> tuple:
        """对 session 写私聊暂停规则。paused=None = 删除规则（恢复跟随全局）。"""
        url = (
            f"http://127.0.0.1:{self.port}/api/host/bots/{self.bot_id}"
            f"/proxy/api/chat/sessions/{sid}/private-reply-pause"
        )
        body = json.dumps({"paused": paused}).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="PUT"
        )
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            return None, f"{type(exc).__name__}: {exc}"

    # ---------------- 对外能力 ----------------

    def _already_paused(self, user_id: str, platform: str) -> bool:
        """读 bot_config.toml 判断这条 bot.* 流是否已有 paused=true 规则（幂等用）。"""
        config = self._config_path()
        if not config.is_file():
            return False
        try:
            text = config.read_text(encoding="utf-8")
        except OSError:
            return False
        in_block = False
        cur_item = ""
        cur_platform = ""
        cur_paused = False
        target = ""
        for raw in text.splitlines():
            line = raw.strip()
            hit = False
            if line.startswith("[["):
                if (in_block and cur_item == user_id and cur_platform == platform
                        and cur_paused):
                    hit = True
                in_block = line.startswith("[[chat.reply_timing.private_reply_pause_rules]]")
                cur_item = cur_platform = ""
                cur_paused = False
                if hit:
                    return True
                continue
            if line.startswith("[") and not line.startswith("[["):
                if (in_block and cur_item == user_id and cur_platform == platform
                        and cur_paused):
                    return True
                in_block = False
                continue
            if not in_block or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key == "item_id":
                cur_item = value
            elif key == "platform":
                cur_platform = value
            elif key == "paused":
                cur_paused = value.lower() == "true"
        return in_block and cur_item == user_id and cur_platform == platform and cur_paused

    def ensure_paused(self, user_id: str, *, platform: str = DEFAULT_PLATFORM) -> Dict[str, Any]:
        """幂等版：已有 paused=true 规则就跳过（不触发宿主热重载）。"""
        account = str(user_id or "").strip()
        if not account.startswith(BOT_ACCOUNT_PREFIX):
            return {"ok": False, "skipped": "非 bot.* 账号"}
        if self._already_paused(account, platform):
            return {"ok": True, "skipped": "已有 paused=true", "user_id": account}
        return self.set_paused(account, paused=True, platform=platform)

    def set_paused(self, user_id: str, *, paused: bool = True,
                   platform: str = DEFAULT_PLATFORM) -> Dict[str, Any]:
        """确保某条私聊流 paused。**只接受 bot.* 账号**，其他账号一律拒绝。"""
        account = str(user_id or "").strip()
        if not account.startswith(BOT_ACCOUNT_PREFIX):
            return {"ok": False, "skipped": "非 bot.* 账号，拒绝触碰", "user_id": account}
        sid = session_id_for_private(account, platform)
        opener = self._login()
        if opener is None:
            return {"ok": False, "error": "宿主登录失败", "session_id": sid}
        status, body = self._request(opener, sid, paused)
        ok = status == 200
        if not ok:
            _log.warning("[聊天室][私聊禁言] 设 paused=%s 失败 HTTP %s：%s",
                         paused, status, str(body)[:200])
        return {"ok": ok, "status": status, "session_id": sid,
                "user_id": account, "paused": paused}

    def clear_bot_rules(self, *, platform: str = DEFAULT_PLATFORM) -> Dict[str, Any]:
        """清除本 Bot 宿主里所有 bot.* 私聊流的暂停规则（「回到麦麦Bot」还原时用）。

        从 bot_config.toml 读现有规则，只删 ``item_id`` 以 bot. 开头的；
        user.* / QQ 号 / 用户手动设的暂停规则一律保留。
        """
        config = self._config_path()
        if not config.is_file():
            return {"ok": False, "error": "bot_config.toml 不存在", "cleared": 0}
        try:
            text = config.read_text(encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": repr(exc), "cleared": 0}
        # 解析 [[chat.reply_timing.private_reply_pause_rules]] 块里的 item_id + platform
        targets: List[str] = []
        in_block = False
        cur_item = ""
        cur_platform = ""
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith("[["):
                if in_block and cur_item.startswith(BOT_ACCOUNT_PREFIX):
                    targets.append(cur_item)
                in_block = line.startswith("[[chat.reply_timing.private_reply_pause_rules]]")
                cur_item = cur_platform = ""
                continue
            if line.startswith("[") and not line.startswith("[["):
                if in_block and cur_item.startswith(BOT_ACCOUNT_PREFIX):
                    targets.append(cur_item)
                in_block = False
                continue
            if not in_block or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key == "item_id":
                cur_item = value
            elif key == "platform":
                cur_platform = value
        if in_block and cur_item.startswith(BOT_ACCOUNT_PREFIX):
            targets.append(cur_item)

        # 只处理同平台（默认 webui）
        targets = [t for t in dict.fromkeys(targets) if t]
        if not targets:
            return {"ok": True, "cleared": 0, "skipped": "无 bot.* 规则"}
        opener = self._login()
        if opener is None:
            return {"ok": False, "error": "宿主登录失败", "cleared": 0}
        cleared = 0
        failed: List[str] = []
        for account in targets:
            sid = session_id_for_private(account, platform)
            status, body = self._request(opener, sid, None)   # None = 删规则
            if status == 200:
                cleared += 1
            else:
                failed.append(f"{account}:HTTP{status}")
                _log.warning("[聊天室][私聊禁言] 清除规则失败 %s HTTP %s：%s",
                             account, status, str(body)[:160])
        return {"ok": not failed, "cleared": cleared, "failed": failed, "platform": platform}

    def purge_orphan_rules(self, keep_bot_ids: Set[str]) -> Dict[str, Any]:
        """启动体检：只删指向「已不在册 Bot」的 bot.* 规则（不走 404 的宿主 API）。"""
        return purge_orphan_rules(self._config_path(), keep_bot_ids)

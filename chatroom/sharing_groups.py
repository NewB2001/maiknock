"""相通组自动维护（2026-12-02）。

设计边界（用户拍板）：
- 插件只是**调用者**，组数据始终在宿主（走宿主正规 HTTP 接口）；
- 总闸复用 ``heuristic_memory_cross_chat_enabled``，本模块不新增配置；
- 只碰**自己建的组**（note 里带固定标记），用户手动建的组一律不动；
- 只开 ``memory`` 能力，只用 ``member_ids`` 显式成员，不用通配符规则；
- 任何失败只记日志、返回报告，**绝不抛异常**影响角色/房间的增删改。

鉴权复用 ``cleanup.delete_host_sessions`` 的实测流程：读 ``host/webui.json``
的 access_token → ``POST /api/webui/auth/verify`` 换 CookieJar → 带 cookie 打
``/api/host/bots/{bot}/proxy/api/webui/sharing-groups``。数据写宿主后立即生效，
不需要重启 Bot（``save_group`` 会自己刷新内存快照）。
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Dict, List, Optional

_log = logging.getLogger(__name__)

#: 组名 + 认领标记（写进 note）。用户手动改了 note 就认领不到 ⇒ 不再维护，安全。
GROUP_NAME = "麦麦聊天室-跨流"
MANAGED_TAG = "[maiknock-managed]"
GROUP_NOTE = (
    f"{MANAGED_TAG} 由麦麦聊天室自动生成，请勿手动编辑；"
    "手动改动可能在下次角色/房间变动时被覆盖。"
)
GROUP_COLOR = "#39845A"

CAPABILITIES = {"memory": True}


def _empty_report(*, skipped: str = "") -> Dict[str, Any]:
    return {"ok": True, "skipped": skipped, "action": "none", "name": GROUP_NAME}


class SharingGroupManager:
    """一台 Bot 的相通组维护器；每次调用自成一次登录会话（无状态、可重入）。"""

    def __init__(self, workspace: Path, bot_id: str, timeout: float = 10.0) -> None:
        self.workspace = Path(workspace)
        self.bot_id = str(bot_id)
        self.timeout = timeout
        self.port = self._read_port()

    def _read_port(self, default: int = 8001) -> int:
        """WebUI 端口从 host/config.toml 读（与 cleanup.read_webui_port 同口径）。"""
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
        """密码换登录会话；失败返回 None。"""
        token_path = self.workspace / "host" / "webui.json"
        if not token_path.is_file():
            _log.warning("[聊天室][相通组] 宿主凭据不存在：%s", token_path)
            return None
        try:
            token = str(json.loads(token_path.read_text(encoding="utf-8")).get("access_token") or "")
        except (OSError, ValueError) as exc:
            _log.warning("[聊天室][相通组] 读宿主凭据失败：%r", exc)
            return None
        if not token:
            _log.warning("[聊天室][相通组] webui.json 无 access_token")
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
                _log.warning("[聊天室][相通组] 宿主登录被拒：%s", str(data)[:200])
                return None
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][相通组] 宿主登录异常：%r", exc)
            return None
        return opener

    def _request(
        self, opener: urllib.request.OpenerDirector, path: str,
        method: str = "GET", payload: Optional[Dict[str, Any]] = None,
    ) -> tuple:
        base = f"http://127.0.0.1:{self.port}"
        url = f"{base}/api/host/bots/{self.bot_id}/proxy/api/webui{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if body else {}
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            return None, f"{type(exc).__name__}: {exc}"

    def list_groups(self, opener: urllib.request.OpenerDirector) -> Optional[List[Dict[str, Any]]]:
        """读列表；失败返回 None（**绝不能当成「没有组」**。

        ★ 2026-12-17：读列表失败曾被当成「组不存在」⇒ 每次启动遇到一次 503/超时
        就新建一个同名组（实机积累了 7 个）。这里显式区分「没读到」和「确实没有」。
        """
        status, body = self._request(opener, "/sharing-groups")
        if status != 200:
            _log.warning("[聊天室][相通组] 读列表失败 HTTP %s：%s", status, body[:200])
            return None
        try:
            data = json.loads(body)
            groups = data.get("data", [])
            return [g for g in groups if isinstance(g, dict)]
        except (ValueError, TypeError) as exc:
            _log.warning("[聊天室][相通组] 列表解析失败：%r", exc)
            return None

    def _managed_group(self, groups: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """只认领 note 带标记且名字匹配的组（用户手动组一律不碰）。

        多个历史同名组并存时挑**维护得最多**的那个（revision 大、成员多），
        别把已经不用的老组又捡起来更新。
        """
        managed = [
            g for g in groups
            if g.get("name") == GROUP_NAME and MANAGED_TAG in str(g.get("note") or "")
        ]
        if not managed:
            return None

        def rank(group: Dict[str, Any]) -> tuple:
            revision = group.get("revision")
            rev = revision if isinstance(revision, int) and not isinstance(revision, bool) else 0
            return (rev, len(group.get("member_ids") or []))

        return max(managed, key=rank)

    # ---------------- 对外操作 ----------------

    def sync(self, member_ids: List[str]) -> Dict[str, Any]:
        """把成员同步到自动组：不存在就建，存在就按 revision 更新。

        ``member_ids`` 必须是宿主已存在的 session_id（建流时返回的那些）。
        """
        members = sorted({str(s) for s in member_ids if str(s).strip()})
        payload: Dict[str, Any] = {
            "name": GROUP_NAME,
            "color": GROUP_COLOR,
            "note": GROUP_NOTE,
            "enabled": True,
            "member_ids": members,
            "rules": [],
            "capabilities": dict(CAPABILITIES),
        }
        opener = self._login()
        if opener is None:
            return {"ok": False, "errors": ["宿主登录失败"], "action": "none"}

        groups = self.list_groups(opener)
        if groups is None:
            return {
                "ok": False, "action": "none",
                "errors": ["读宿主相通组列表失败，未做任何改动"],
            }
        current = self._managed_group(groups)
        if current is None:
            # 不存在 → 建。重名但无标记的组是用户自己的，不碰。
            status, body = self._request(opener, "/sharing-groups", "POST", payload)
            if status == 200:
                _log.info("[聊天室][相通组] 已建组「%s」，成员 %d 条", GROUP_NAME, len(members))
                return {"ok": True, "action": "created", "members": members}
            return {"ok": False, "action": "create", "errors": [f"HTTP {status}: {body[:300]}"]}

        # 已存在 → 幂等：成员/能力/备注都一样就什么都不做。
        same = (
            sorted(current.get("member_ids") or []) == members
            and bool((current.get("capabilities") or {}).get("memory")) is True
            and current.get("enabled") is True
            and str(current.get("note") or "") == GROUP_NOTE
        )
        if same:
            return {"ok": True, "action": "unchanged", "members": members}

        revision = current.get("revision")
        if not isinstance(revision, int) or revision < 1:
            return {"ok": False, "action": "update", "errors": ["自动组缺有效 revision，拒绝更新"]}
        payload["revision"] = revision
        status, body = self._request(
            opener, f"/sharing-groups/{current['id']}", "PUT", payload
        )
        if status == 200:
            _log.info(
                "[聊天室][相通组] 已更新组「%s」：成员 %d 条（原 %d 条）",
                GROUP_NAME, len(members), len(current.get("member_ids") or []),
            )
            return {"ok": True, "action": "updated", "members": members}
        return {"ok": False, "action": "update", "errors": [f"HTTP {status}: {body[:300]}"]}

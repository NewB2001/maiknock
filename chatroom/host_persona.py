"""宿主人物画像的改名同步（2026-12-17）。

实机定位：宿主 ``person_info`` 按「平台 + 账号」建档，**首次登记后不再改名字**。
聊天室里把角色「爸爸」改成「杂鱼哥布林」后，账号没变，宿主的画像名还是「爸爸」
⇒ Bot 虽然是往杂鱼哥布林的流里回话，提示词里认到的却是爸爸（实机回复里直接叫
「爸爸你变成哥布林」）。这层通过宿主 WebUI 的人物 API 把画像名改回账本当前名字。

边界：
- 只同步聊天室自建角色（``user_role`` / ``user.`` 账号），不碰 Bot、peer、真实群友；
- 走宿主正规 HTTP 接口，不直连写宿主数据库（宿主有内存缓存，直写会被覆盖）；
- 改名前带上 ``expected_individual_id`` / ``expected_profile`` 做并发校验，
  名字在读到和写入之间变了就拒绝本次更新，不把别人的改动盖掉。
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


class PersonaManager:
    """一台 Bot 的宿主画像维护器（无状态，每次调用自成一次登录会话）。"""

    def __init__(self, workspace: Path, bot_id: str, timeout: float = 10.0) -> None:
        self.workspace = Path(workspace)
        self.bot_id = str(bot_id)
        self.timeout = timeout
        self.port = self._read_port()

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

    def _login(self) -> Optional[urllib.request.OpenerDirector]:
        token_path = self.workspace / "host" / "webui.json"
        if not token_path.is_file():
            _log.warning("[聊天室][画像] 宿主凭据不存在：%s", token_path)
            return None
        try:
            token = str(json.loads(token_path.read_text(encoding="utf-8")).get("access_token") or "")
        except (OSError, ValueError) as exc:
            _log.warning("[聊天室][画像] 读宿主凭据失败：%r", exc)
            return None
        if not token:
            _log.warning("[聊天室][画像] webui.json 无 access_token")
            return None
        jar = CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar)
        )
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/webui/auth/verify",
                data=json.dumps({"token": token}).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            if not data.get("valid"):
                _log.warning("[聊天室][画像] 宿主登录被拒：%s", str(data)[:200])
                return None
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][画像] 宿主登录异常：%r", exc)
            return None
        return opener

    def _request(
        self, opener: urllib.request.OpenerDirector, path: str,
        method: str = "GET", payload: Optional[Dict[str, Any]] = None,
    ) -> tuple:
        url = f"http://127.0.0.1:{self.port}/api/host/bots/{self.bot_id}/proxy/api/webui{path}"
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

    # ---------------- 纯逻辑（离线可测） ----------------

    @staticmethod
    def find_person(
        persons: List[Dict[str, Any]], platform: str, user_id: str
    ) -> Optional[Dict[str, Any]]:
        """按「平台 + 账号」找画像，绝不按名字猜（两个角色可能同名）。"""
        for person in persons:
            if not isinstance(person, dict):
                continue
            if (str(person.get("platform") or "") == str(platform)
                    and str(person.get("user_id") or "") == str(user_id)):
                return person
        return None

    @staticmethod
    def rename_payload(person: Dict[str, Any], name: str) -> Dict[str, Any]:
        """改名的并发校验载荷：带上读到时的个体版本，名字变了就让宿主拒绝。"""
        return {
            "person_name": name,
            "nickname": name,
            "expected_individual_id": str(person.get("individual_id") or ""),
            "expected_profile": {
                "display_name": str(person.get("person_name") or ""),
                "is_known": bool(person.get("is_known")),
            },
        }

    @staticmethod
    def needs_rename(person: Dict[str, Any], name: str) -> bool:
        return (
            str(person.get("person_name") or "") != name
            or str(person.get("nickname") or "") != name
        )

    # ---------------- 对外操作 ----------------

    def list_persons(self, opener: urllib.request.OpenerDirector) -> List[Dict[str, Any]]:
        persons: List[Dict[str, Any]] = []
        page = 1
        while True:
            status, body = self._request(
                opener, f"/person/list?page={page}&page_size=100"
            )
            if status != 200:
                _log.warning("[聊天室][画像] 读宿主画像列表失败 HTTP %s：%s", status, body[:200])
                break
            try:
                data = json.loads(body)
                rows = [p for p in (data.get("data") or []) if isinstance(p, dict)]
            except (ValueError, TypeError) as exc:
                _log.warning("[聊天室][画像] 画像列表解析失败：%r", exc)
                break
            persons.extend(rows)
            total = int(data.get("total") or 0)
            if len(rows) < 100 or (total and page * 100 >= total):
                break
            page += 1
        return persons

    def sync_entries(self, entries: List[Dict[str, Any]]) -> Dict[str, Any]:
        """把 ``entries``（account/platform/display_name）的画像名对齐到当前展示名。

        调用方决定范围（角色 / 房间旁白 / Bot），这里只按账号找人、只改名字；
        已经一致的零写入，失败只汇报，不影响调用方主流程。
        """
        wanted = [
            r for r in entries
            if str(r.get("account") or "").strip()
            and str(r.get("display_name") or "").strip()
        ]
        if not wanted:
            return {"ok": True, "action": "none", "renamed": []}
        opener = self._login()
        if opener is None:
            return {"ok": False, "errors": ["宿主登录失败"], "renamed": []}
        persons = self.list_persons(opener)
        renamed: List[str] = []
        errors: List[str] = []
        for role in wanted:
            account = str(role["account"])
            name = str(role["display_name"]).strip()
            person = self.find_person(
                persons, str(role.get("platform") or "webui"), account
            )
            if person is None:
                # 宿主还没登记过这个人：下次她/他说话时会用新名字建档，不用管。
                continue
            if not self.needs_rename(person, name):
                continue
            payload = self.rename_payload(person, name)
            status, body = self._request(
                opener, f"/person/{person.get('person_id')}", "PATCH", payload
            )
            if status == 200:
                renamed.append(f"{account} → {name}")
                _log.info("[聊天室][画像] 展示名已同步：%s → %s", account, name)
            else:
                errors.append(f"{account}: HTTP {status}: {body[:200]}")
        return {"ok": not errors, "action": "updated" if renamed else "none",
                "renamed": renamed, "errors": errors}

    def sync_roles(self, roles: List[Dict[str, Any]]) -> Dict[str, Any]:
        """兼容旧调用：只同步聊天室自建角色（``user.`` 账号）。"""
        return self.sync_entries([
            r for r in roles if str(r.get("account") or "").startswith("user.")
        ])

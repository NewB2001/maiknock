# -*- coding: utf-8 -*-
"""时光机 add：把剧情旁白写成「已定的约定」记忆（2026-12-03，国强拍板）。

设计边界：
- add 的旁白是「接下来要演的场景」，不能直接塞进人物事实账本——Bot 会把
  「三天后我们去了海边」当成**过去已发生**。故统一加**通用**框架前缀：
  「【剧情设定·待演出】<旁白原文>」，写进 bot 自己（self）名下的事实，
  让 Bot 作为「自己记下的剧情安排」读，视角自然归位，不靠提示词硬扛你我他。
- 前缀**不预设场景**：写景、写情绪、写对话、写多人立场都适用。
  2026-12-03 国强指出「我们约好了」先入为主（喝酒/害怕/无所谓都不是约定）。
- 走官方 ``POST /memory/facts``（FactCreateRequest），写完宿主自动 enqueue
  画像重算（fact_admin_service._enqueue_profile_refresh）——这就是用户要的
  「add 也要能重算画像」。
- 每条写入记录 ``claim_id``，供 back 精确撤回（``POST /facts/{id}/retract``）。
- 任何失败只写日志 + 返回报告，绝不阻断剧情时间推进与旁白投递。

鉴权与通道照抄 ``memory_forget.py``（已在实机验证）：读 host/webui.json 的
access_token → POST /api/webui/auth/verify 换 CookieJar → 带 cookie 打宿主代理。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Dict, List, Optional

_log = logging.getLogger(__name__)

# 写在 bot 自己名下：宿主 person_identities 里 platform=internal / user_id=self
_SELF_SCOPE_ID = "self"
_FACT_KEY = "maiknock_plot_appointment"
_REASON = "maiknock-timeline-add"
# 「只看不说」旁听补写（2026-12-05）：静默 Bot 听到的话，写在**说话人**名下。
_HEARD_FACT_KEY = "maiknock_heard_utterance"
_HEARD_REASON = "maiknock-listen-only"
# 通用剧情框架：明确是「待演出的设定」，不是「发生过」，也不预设「约定」场景。
_APPOINTMENT_PREFIX = "【剧情设定·待演出】"

# ★ 2026-12-24：聊天流里的**系统失败提示**不是角色台词，绝不写进人物画像。
#   与 plugin._chatroom_send_media_failure / errorscan.describe_reply_failure_bubble
#   的统一格式同一口径：
#     「⚠️ {图片|语音|文字回复}这次没出来：{原因}。{操作提示}」
#   另兼容历史审核失败短句「图片生成失败，下游审核判定画面违规！」。
#   锚定行首 + 固定分隔符，避免误伤角色正常台词里偶尔提到的「图片生成失败」。
_SYSTEM_NOTICE_RE = re.compile(
    r"^\s*⚠️\s*(?:图片|语音|文字回复)这次没出来[：:]"
    r"|^\s*(?:图片|语音)生成失败[，,。！!：:]"
)


def is_system_notice(text: str) -> bool:
    """判断一条消息是不是插件发出的媒体/文本回复失败提示气泡。"""
    return bool(_SYSTEM_NOTICE_RE.match(str(text or "")))


class MemoryWriteManager:
    """一次调用自成一次登录会话（无状态、可重入），全部同步接口，由调用方放线程。"""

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

    # ---------------- 宿主 HTTP ----------------

    def _login(self) -> Optional[urllib.request.OpenerDirector]:
        token_path = self.workspace / "host" / "webui.json"
        if not token_path.is_file():
            _log.warning("[聊天室][写记忆] 宿主凭据不存在：%s", token_path)
            return None
        try:
            token = str(json.loads(token_path.read_text(encoding="utf-8")).get("access_token") or "")
        except (OSError, ValueError) as exc:
            _log.warning("[聊天室][写记忆] 读宿主凭据失败：%r", exc)
            return None
        if not token:
            _log.warning("[聊天室][写记忆] webui.json 无 access_token")
            return None
        jar = CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar)
        )
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/webui/auth/verify",
                data=json.dumps({"token": token}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            if not data.get("valid"):
                _log.warning("[聊天室][写记忆] 宿主登录被拒：%s", str(data)[:200])
                return None
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][写记忆] 宿主登录异常：%r", exc)
            return None
        return opener

    def _request(
        self, opener: urllib.request.OpenerDirector, path: str,
        method: str = "GET", payload: Optional[Dict[str, Any]] = None,
    ) -> tuple:
        url = (
            f"http://127.0.0.1:{self.port}/api/host/bots/{self.bot_id}"
            f"/proxy/api/webui{path}"
        )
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

    def _metadata_db(self) -> Optional[Path]:
        """这个 Bot 的记忆元数据库路径。

        ⚠️ 2026-12-05：一号（directory="."）的记忆库在 ``<ws>/data/a-memorix/...``，
        二号在 ``<ws>/bots/<id>/data/a-memorix/...`` —— 旧版硬编码根目录 data，
        于是**跨 Bot 写记忆时读的是一号的库**（查 person_id 查错人）。
        这里按 registry 的 ``directory`` 字段定位本 Bot 真正的库。
        """
        try:
            from .hostinfo import bot_working_dir, read_bots
        except Exception:  # noqa: BLE001
            return None
        root = self.workspace
        try:
            for row in read_bots(root):
                if str(row.get("bot_id") or "") == self.bot_id:
                    root = bot_working_dir(root, str(row.get("directory") or "."))
                    break
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][写记忆] 读 Bot 名单失败，退回工作区根：%r", exc)
        path = root / "data" / "a-memorix" / "metadata" / "metadata.db"
        return path if path.is_file() else None

    def _resolve_self_person_id(self) -> str:
        """从 person_identities 找 bot 自己的 person_id（platform=internal / user_id=self）。"""
        path = self._metadata_db()
        if path is None:
            return ""
        try:
            con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
            try:
                row = con.execute(
                    "SELECT person_id FROM person_identities "
                    "WHERE platform='internal' AND user_id='self' LIMIT 1"
                ).fetchone()
                return str(row[0]) if row else ""
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][写记忆] 查 self person_id 失败：%r", exc)
            return ""

    def _resolve_person_id(self, platform: str, user_id: str) -> str:
        """按「平台 + 账号」查这个人在**本 Bot 记忆库**里的 person_id。

        查不到就返回空串 —— 宿主是在**消息进流时**登记陌生人身份的，
        刚投递的那一瞬间可能还没落库；宁可这一轮不写，也不写错人。
        """
        path = self._metadata_db()
        if path is None or not platform or not user_id:
            return ""
        try:
            con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
            try:
                row = con.execute(
                    "SELECT person_id FROM person_identities "
                    "WHERE platform=? AND user_id=? LIMIT 1",
                    (str(platform), str(user_id)),
                ).fetchone()
                return str(row[0]) if row else ""
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][写记忆] 查 %s/%s 的 person_id 失败：%r", platform, user_id, exc)
            return ""

    # ---------------- 对外操作 ----------------

    def collect_appointments(self, after_ts: float) -> List[str]:
        """查出 ``after_ts`` 之后写入的 maiknock 约定 claim_id（back 精确撤回用）。

        用真实时间 ``created_at`` 过滤——与 back 的目标幕发言时间同一条轴。
        """
        if not after_ts or after_ts <= 0:
            return []
        path = self._metadata_db()
        if path is None:
            return []
        try:
            con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
            try:
                rows = con.execute(
                    "SELECT claim_id FROM fact_claims "
                    "WHERE fact_key=? AND status='active' AND created_at > ? "
                    "ORDER BY created_at ASC",
                    (_FACT_KEY, float(after_ts)),
                ).fetchall()
                return [str(row[0]) for row in rows if row and row[0]]
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][写记忆] 查待撤回约定失败：%r", exc)
            return []

    def write(self, narrative: str, *, story_ts: float = 0.0) -> Dict[str, Any]:
        """把旁白写成一条「剧情设定·待演出」人物事实，触发画像重算。

        :param narrative: 剧情旁白原文（可能多句，用换行拼）
        :param story_ts: 保留参数兼容调用方；``valid_from`` 与 ``created_at`` 一律
            用**真实时间**，back 才能按同一条时间轴精确撤回。
        """
        report: Dict[str, Any] = {
            "ok": False, "written": 0, "claim_id": "", "reason": "",
        }
        text = str(narrative or "").strip()
        if not text:
            report["ok"] = True
            report["reason"] = "无旁白可写"
            return report
        person_id = self._resolve_self_person_id() or _SELF_SCOPE_ID
        payload: Dict[str, Any] = {
            "scope_type": "person",
            "scope_id": person_id,
            "fact_key": _FACT_KEY,
            "value_text": (_APPOINTMENT_PREFIX + text)[:2000],
            "polarity": "positive",
            "stability": "temporal",     # 约定是会过期的剧情，不是稳定事实
            "profile_section": "recent_interactions",
            "authority": "manual",
            "confidence": 1.0,
            "reason": _REASON,
            "updated_by": "maiknock",
            "valid_from": float(time.time()),
        }
        opener = self._login()
        if opener is None:
            report["reason"] = "宿主登录失败"
            return report
        status, body = self._request(opener, "/memory/facts", "POST", payload)
        if status != 200:
            report["reason"] = f"写入失败 HTTP {status}: {str(body)[:200]}"
            _log.warning("[聊天室][写记忆] %s", report["reason"])
            return report
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            report["reason"] = "写入响应不是合法 JSON"
            _log.warning("[聊天室][写记忆] %s", report["reason"])
            return report
        if not isinstance(data, dict) or data.get("success") is not True:
            err = data.get("error") if isinstance(data, dict) else ""
            report["reason"] = f"写入被拒：{str(err)[:200]}"
            _log.warning("[聊天室][写记忆] %s", report["reason"])
            return report
        claim_id = str(
            data.get("claim_id") or data.get("id")
            or (data.get("data") or {}).get("claim_id") or ""
        )
        if not claim_id:
            report["reason"] = "写入响应缺少 claim_id"
            _log.warning("[聊天室][写记忆] %s", report["reason"])
            return report
        report["ok"] = True
        report["written"] = 1
        report["claim_id"] = claim_id
        _log.info(
            "[聊天室][写记忆] 流约定写入 person=%s claim=%s 画像重算=%s",
            str(person_id)[:12], claim_id or "-", bool(data.get("profile_refresh_queued")),
        )
        return report

    # ---------------- 「只看不说」的静默记忆补写（2026-12-05）----------------

    def write_heard(
        self,
        *,
        speaker_platform: str,
        speaker_account: str,
        speaker_name: str,
        text: str,
        scene: str = "",
    ) -> Dict[str, Any]:
        """把「别人刚在群里说的话」写成**说话人名下**的人物事实。

        为什么需要（2026-12-05 用户实机发现）：宿主的聊天摘要写回与人物事实写回
        **都挂在「Bot 自己发出消息」这个事件上** ⇒ 全程静默旁听的 Bot 虽然消息
        进了它的群流，却一个字记忆都不会写（实测：雏田不说 ⇒ 记忆与画像全无变化）。
        插件侧这里主动补一条「谁说了什么」的人物事实，写完宿主自动排队重算画像
        ⇒ 旁听者既知道发生了什么，也真正把说话人当成「他者」记住。

        ⚠️ 写在**说话人的 person_id** 名下（不是自己名下）—— 这样宿主重算的是
        那个人的画像，静默者的人物画像里才会出现小樱/鸣人这些人。
        ⚠️ 说话人身份查不到（宿主还没登记）就**这一轮不写**，绝不写错人。
        ⚠️ 任何失败只写日志、返回报告，绝不阻断投递主链路。
        """
        report: Dict[str, Any] = {
            "ok": False, "written": 0, "claim_id": "", "reason": "",
        }
        body = str(text or "").strip()
        if not body:
            report["ok"] = True
            report["reason"] = "无内容可写"
            return report
        # ★ 2026-12-24：系统失败提示（生图/生语音没出来）是给用户看的诊断信息，
        #   不是「谁说过的话」—— 不查身份、不写 fact_claims、不触发画像重算。
        #   返回 ok=True 让 _chatroom_retry_heard 也不会为它安排重试。
        if is_system_notice(body):
            report["ok"] = True
            report["reason"] = "系统失败提示不写画像"
            return report
        person_id = self._resolve_person_id(speaker_platform, speaker_account)
        if not person_id:
            report["reason"] = f"说话人身份未登记（{speaker_platform}/{speaker_account}）"
            _log.info("[聊天室][写记忆] %s，本轮跳过", report["reason"])
            return report
        who = str(speaker_name or speaker_account or "某人").strip()
        prefix = f"【{scene}】" if scene else ""
        payload: Dict[str, Any] = {
            "scope_type": "person",
            "scope_id": person_id,
            "fact_key": _HEARD_FACT_KEY,
            "value_text": f"{prefix}{who}说：{body}"[:2000],
            "polarity": "positive",
            # ★ 2026-12-06：必须是 ``stable`` —— 宿主的画像投影查询
            # （A_memorix/core/storage/metadata_fact.py:952-961）**只收
            # stability='stable'**（外加一种 uncertain 组合），写 temporal 的
            # claim 一条都进不了画像 ⇒ 人物画像永远全「暂无」（实测小樱名下
            # 6 条 active claim，画像 7 个 section 全空）。
            # 写 temporal 时那句「说过的话会过期」的顾虑由 profile_section=
            # recent_interactions 承担（渲染成「近期互动」，不进「稳定了解」）。
            "stability": "stable",
            "profile_section": "recent_interactions",
            "authority": "manual",
            "confidence": 1.0,
            "reason": _HEARD_REASON,
            "updated_by": "maiknock",
            "valid_from": float(time.time()),
        }
        opener = self._login()
        if opener is None:
            report["reason"] = "宿主登录失败"
            return report
        status, resp = self._request(opener, "/memory/facts", "POST", payload)
        if status != 200:
            report["reason"] = f"写入失败 HTTP {status}: {str(resp)[:200]}"
            _log.warning("[聊天室][写记忆] 旁听补写 %s", report["reason"])
            return report
        try:
            data = json.loads(resp)
        except (ValueError, TypeError):
            report["reason"] = "写入响应不是合法 JSON"
            _log.warning("[聊天室][写记忆] 旁听补写 %s", report["reason"])
            return report
        if not isinstance(data, dict) or data.get("success") is not True:
            err = data.get("error") if isinstance(data, dict) else ""
            report["reason"] = f"写入被拒：{str(err)[:200]}"
            _log.warning("[聊天室][写记忆] 旁听补写 %s", report["reason"])
            return report
        claim_id = str(
            data.get("claim_id") or data.get("id")
            or (data.get("data") or {}).get("claim_id") or ""
        )
        if not claim_id:
            report["reason"] = "写入响应缺少 claim_id"
            _log.warning("[聊天室][写记忆] 旁听补写 %s", report["reason"])
            return report
        report["ok"] = True
        report["written"] = 1
        report["claim_id"] = claim_id
        _log.info(
            "[聊天室][写记忆] 旁听补写 person=%s claim=%s 画像重算=%s：%s",
            str(person_id)[:12], claim_id or "-",
            bool(data.get("refresh_queued") or data.get("profile_refresh_queued")),
            body[:30],
        )
        return report

    def retract(self, claim_id: str) -> Dict[str, Any]:
        report: Dict[str, Any] = {"ok": False, "reason": ""}
        cid = str(claim_id or "").strip()
        if not cid:
            report["ok"] = True
            report["reason"] = "无 claim 可撤回"
            return report
        opener = self._login()
        if opener is None:
            report["reason"] = "宿主登录失败"
            return report
        status, body = self._request(
            opener, f"/memory/facts/{cid}/retract", "POST",
            {"requested_by": "maiknock", "reason": "maiknock-timeline-back"},
        )
        if status != 200:
            report["reason"] = f"撤回失败 HTTP {status}: {str(body)[:200]}"
            return report
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            report["reason"] = "撤回响应不是合法 JSON"
            return report
        if not isinstance(data, dict) or data.get("success") is not True:
            err = data.get("error") if isinstance(data, dict) else ""
            report["reason"] = f"撤回被拒：{str(err)[:200]}"
            return report
        report["ok"] = True
        return report

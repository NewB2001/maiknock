# -*- coding: utf-8 -*-
"""「回到此处」真删记忆（2026-12-03，国强拍板）。

设计边界：
- 只删 ``chat_summary:*`` 段落 —— 它们带准确事件时间，可按「那一幕之后」精确切。
- **不碰** ``person_fact:*``（人物事实没有发生时间，只能按生成时间猜，会误伤）；
  **不碰**独立的 ``fact_claims`` 事实账本；**不碰**宿主聊天记录。
- 走官方 ``/memory/delete/preview|execute``，保留 ``operation_id`` 供回收站还原。
- 任何失败只写日志 + 返回报告，绝不阻断账本作废与时间线回退。

鉴权照抄 ``sharing_groups.py`` 的实测流程：读 ``host/webui.json`` 的 access_token
→ ``POST /api/webui/auth/verify`` 换 CookieJar → 带 cookie 打宿主代理。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Dict, List, Optional

_log = logging.getLogger(__name__)


class MemoryForgetManager:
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
            _log.warning("[聊天室][真删记忆] 宿主凭据不存在：%s", token_path)
            return None
        try:
            token = str(json.loads(token_path.read_text(encoding="utf-8")).get("access_token") or "")
        except (OSError, ValueError) as exc:
            _log.warning("[聊天室][真删记忆] 读宿主凭据失败：%r", exc)
            return None
        if not token:
            _log.warning("[聊天室][真删记忆] webui.json 无 access_token")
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
                _log.warning("[聊天室][真删记忆] 宿主登录被拒：%s", str(data)[:200])
                return None
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][真删记忆] 宿主登录异常：%r", exc)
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

    # ---------------- 只读定位 ----------------

    def collect(self, chat_id: str, target_ts: float, limit: int = 500) -> List[Dict[str, Any]]:
        """找出该聊天流在 ``target_ts`` 之后产生的对话摘要段落。

        ⚠️ 只认 ``chat_summary:*`` 且有 ``event_time_start`` 的段落；
        人物事实（``person_fact:*``）与无事件时间的段落一律跳过。
        """
        if not chat_id or not target_ts:
            return []
        path = self.workspace / "data" / "a-memorix" / "metadata" / "metadata.db"
        if not path.is_file():
            return []
        sql = """
            SELECT hash, source, substr(content, 1, 120) AS preview,
                   created_at, event_time_start, event_time_end
            FROM paragraphs
            WHERE (is_deleted IS NULL OR is_deleted = 0)
              AND source LIKE 'chat_summary:%'
              AND event_time_start IS NOT NULL
              AND event_time_start > ?
              AND json_valid(metadata)
              AND json_extract(metadata, '$.chat_id') = ?
            ORDER BY event_time_start ASC
            LIMIT ?
        """
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            con.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in con.execute(sql, (float(target_ts), str(chat_id), int(limit)))
            ]
        finally:
            con.close()

    # ---------------- 对外操作 ----------------

    def run(self, chat_id: str, target_ts: float, *, dry_run: bool = False) -> Dict[str, Any]:
        """预览 → 真删；``dry_run=True`` 只预览不写。失败只返回报告，不抛异常。"""
        report: Dict[str, Any] = {
            "ok": False, "matched": 0, "deleted": 0,
            "operation_id": "", "reason": "", "mode": "chat_summary-only",
        }
        try:
            rows = self.collect(chat_id, target_ts)
        except Exception as exc:  # noqa: BLE001
            report["reason"] = f"读记忆库失败：{exc}"
            return report
        report["matched"] = len(rows)
        if not rows:
            report["ok"] = True
            report["reason"] = "没有可精确删除的对话摘要"
            return report
        report["previews"] = [str(row.get("preview") or "")[:60] for row in rows[:8]]

        hashes = [str(row.get("hash") or "") for row in rows if row.get("hash")]
        if not hashes:
            report["reason"] = "摘要没有可用编号"
            return report
        payload = {
            "mode": "paragraph",
            "selector": {"hashes": hashes},
            "reason": "maiknock-return-here",
            "requested_by": "webui",
        }
        opener = self._login()
        if opener is None:
            report["reason"] = "宿主登录失败"
            return report

        status, body = self._request(opener, "/memory/delete/preview", "POST", payload)
        if status != 200:
            report["reason"] = f"预览失败 HTTP {status}: {str(body)[:200]}"
            return report
        try:
            preview = json.loads(body)
        except (ValueError, TypeError):
            preview = {}
        if preview.get("success") is False:
            report["reason"] = f"预览被拒：{str(preview.get('error'))[:200]}"
            return report
        report["preview_count"] = int((preview.get("counts") or {}).get("paragraphs") or 0)
        if dry_run:
            report["ok"] = True
            return report

        status, body = self._request(opener, "/memory/delete/execute", "POST", payload)
        if status != 200:
            report["reason"] = f"删除失败 HTTP {status}: {str(body)[:200]}"
            return report
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            data = {}
        if data.get("success") is False:
            report["reason"] = f"删除被拒：{str(data.get('error'))[:200]}"
            return report
        report["ok"] = True
        report["deleted"] = int(
            data.get("deleted_paragraph_count")
            or data.get("deleted_count")
            or len(hashes)
        )
        report["operation_id"] = str(data.get("operation_id") or "")
        _log.info(
            "[聊天室][真删记忆] 流 %s 在 %s 之后：删 %s 条摘要，回收单 %s",
            str(chat_id)[:16], target_ts, report["deleted"], report["operation_id"] or "-",
        )
        return report

# -*- coding: utf-8 -*-
"""「回到此处」真删记忆（2026-12-03，国强拍板）。

设计边界（2026-12-05 修订）：
- 删「那一幕之后**这条流**学到的全部记忆」，两类段落都收：
  ``chat_summary:*``（按 ``event_time_start`` 切）+ ``person_fact:*``（按 ``created_at``
  切，靠 ``metadata.chat_id`` 精确限定到本流）。
- **连带清 fact 账本**（``fact_claims`` / ``fact_evidence`` / ``fact_transitions``，
  按 ``claim_id`` 精确删）+ **引用这些 claim 的画像快照**。只删段落不清账本
  ⇒ 宿主重算画像会把事实当"未确认事实"灌回，等于白删。
  ⚠️ 按 ``claim_id`` 精确删，**不按 person_id 全清** —— 同一人物在别的流、
  真 QQ 私聊学到的事实不受影响。
- 段落软删走官方 ``/memory/delete/preview|execute``，保留 ``operation_id`` 供回收站还原；
  fact 账本与画像快照无 ``is_deleted`` 字段，只能物理删（与宿主
  ``memory_delete_admin`` / ``forget.py`` 同口径），**不可回收**。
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
        # ★ F-21：区分「确实没有匹配」与「连记忆库都没定位到」，
        #   后者不能报「删成功 / 没有可精确删除的记忆」。
        self._locator_error: Optional[str] = None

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

    def _metadata_db(self) -> Optional[Path]:
        """**这个 Bot 的**记忆元数据库路径（2026-12-13 修跨 Bot 读错库）。

        ⚠️ 病根：旧版这里硬编码 ``self.workspace / "data" / "a-memorix"`` ——
        那是**麦麦一号**的库。跨 Bot 场景（在一号的页面里给二号改剧情时间）下
        ``bot_id`` 是二号，摘要却在 ``<ws>/bots/<二号>/data/a-memorix/...``，
        于是 ``collect()`` 在**一号的库**里翻半天，一条都翻不到 ⇒
        「忘」静默失效（返回 ``ok=True / 没有可精确删除的记忆``，看起来还像成功）。
        用户实测症状：注入旁白回到第 3 幕，剧情时间拨回去了，Bot 却还记得第 3、4 幕
        并拿来调侃。

        ⚠️ ``memory_write.py::_metadata_db`` 早在 2026-12-05 就修过同一个坑
        （写记忆读错库 ⇒ 查 person_id 查错人），**删除侧漏改了**。这里照抄同一份
        解析口径：按 registry 的 ``directory`` 定位本 Bot 真正的库。
        """
        self._locator_error = None
        try:
            from .hostinfo import bot_working_dir, read_bots_ex
        except Exception as exc:  # noqa: BLE001
            # ★ F-21：以前裸 return None 会让 run() 报「删成功」，这里留痕。
            self._locator_error = f"记忆库定位模块不可用：{exc}"
            _log.warning("[聊天室][真删记忆] 记忆库定位模块不可用：%r", exc)
            return None
        root = self.workspace
        try:
            listed = read_bots_ex(root)
            if listed.get("error"):
                self._locator_error = f"读 Bot 名单失败：{listed['error']}"
                _log.warning("[聊天室][真删记忆] 读 Bot 名单失败：%s", listed["error"])
            for row in listed.get("bots") or []:
                if str(row.get("bot_id") or "") == self.bot_id:
                    root = bot_working_dir(root, str(row.get("directory") or "."))
                    break
        except Exception as exc:  # noqa: BLE001
            # 名单读失败 ⇒ 退回工作区根是已知错误库口径，必须让 run() 知道
            self._locator_error = f"读 Bot 名单失败：{exc}"
            _log.warning("[聊天室][真删记忆] 读 Bot 名单失败，退回工作区根：%r", exc)
        path = root / "data" / "a-memorix" / "metadata" / "metadata.db"
        try:
            exists = path.is_file()
        except OSError as exc:
            exists = False
            self._locator_error = f"检查记忆库文件失败：{exc}"
        # ★ F-21 补强：记忆库文件本身不存在也是「定位失败」，不能报「没匹配 ⇒ 成功」。
        if not exists and not self._locator_error:
            self._locator_error = f"记忆库文件不存在：{path}"
        return path if exists else None

    def collect(self, chat_id: str, target_ts: float, limit: int = 500) -> List[Dict[str, Any]]:
        """找出该聊天流在 ``target_ts`` 之后产生的记忆段落（摘要 + 人物事实）。

        两类都收，判据各自取该类**真正可用**的时间字段：

        1. ``chat_summary:*`` —— 按**时间区间是否与遗忘窗口相交**切
           （``COALESCE(event_time_end, event_time_start) > target_ts``）；
        2. ``person_fact:*`` —— 按 ``created_at``（生成时间）切。

        ⚠️ 2026-12-13 修「跨幕摘要删不掉」：旧判据是
        ``event_time_start > target_ts`` —— 只删**整段都落在**窗口之后的摘要。
        实测一条摘要覆盖 13:10:50~13:16:05（第 1~4 幕），窗口左界 13:13:26，
        它 ``event_time_start`` 早于左界 ⇒ 整条保住 ⇒ 第 3、4 幕的内容继续躺在
        摘要里被每轮注入，Bot 照样记得、照样拿来调侃。摘要没法「改一半」，
        只要**尾巴压进窗口**就必须整条删掉（宁可多忘一幕，也不能漏忘）。

        ⚠️ 2026-12-05 修：旧版只认 ``chat_summary:*`` 且要求
        ``event_time_start IS NOT NULL``，把人物事实整体挡在门外 —— 时光机 back
        与「回到此处」共用本函数，于是**两个入口都删不掉人物事实**，出现
        「她嘴上说不记得、画像里还挂着」的矛盾（实测「鸣人喜欢吃东北臭鱼」）。
        旧注释的理由「人物事实没有发生时间，只能按生成时间猜，会误伤」不成立：
        ``person_fact`` 的 ``metadata`` 里**有 ``chat_id``**，能精确限定到本流，
        再按 ``created_at > target_ts`` 切，不会波及其他流 / 真 QQ 私聊学到的
        事实。段落级软删仍走宿主官方接口，保留回收站 ``operation_id`` 可还原。

        一并带出 ``claim_ids`` / ``person_id``，供 ``run`` 连带清 fact 账本与画像快照
        （只删段落不清账本 ⇒ 画像重算会把它当"未确认事实"灌回来）。
        """
        if not chat_id or not target_ts:
            return []
        path = self._metadata_db()
        if path is None:
            return []
        sql = """
            SELECT hash, source, substr(content, 1, 120) AS preview,
                   created_at, event_time_start, event_time_end, metadata
            FROM paragraphs
            WHERE (is_deleted IS NULL OR is_deleted = 0)
              AND json_valid(metadata)
              AND json_extract(metadata, '$.chat_id') = ?
              AND (
                    (source LIKE 'chat_summary:%'
                     AND COALESCE(event_time_end, event_time_start) IS NOT NULL
                     AND COALESCE(event_time_end, event_time_start) > ?)
                 OR (source LIKE 'person_fact:%'
                     AND created_at IS NOT NULL
                     AND created_at > ?)
              )
            ORDER BY COALESCE(event_time_start, created_at) ASC
            LIMIT ?
        """
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            con.row_factory = sqlite3.Row
            out: List[Dict[str, Any]] = []
            for row in con.execute(
                sql, (str(chat_id), float(target_ts), float(target_ts), int(limit))
            ):
                item = dict(row)
                # claim_ids / person_id 从 metadata 里取；metadata 非法已在 SQL 过滤
                try:
                    meta = json.loads(item.pop("metadata", None) or "{}")
                except (ValueError, TypeError):
                    meta = {}
                raw_claims = meta.get("fact_claim_ids") or []
                if not isinstance(raw_claims, list):
                    raw_claims = [raw_claims]
                item["claim_ids"] = [str(c) for c in raw_claims if str(c or "").strip()]
                item["person_id"] = str(meta.get("person_id") or "")
                out.append(item)
            return out
        finally:
            con.close()

    # ---------------- fact 账本 + 画像快照（2026-12-05 补） ----------------

    def purge_claims(self, claim_ids: List[str], person_ids: List[str]) -> Dict[str, Any]:
        """按 ``claim_id`` 精确清 fact 账本，并清掉引用这些 claim 的画像快照。

        ⚠️ 为什么必须跟着删（只删段落不够）：``fact_claims`` 里那条
        ``status='active'`` 的 claim 还在 ⇒ 宿主下次重算画像会把它当
        "未确认事实"灌回新快照（``forget.py`` 注释明写这就是串台主通道）。

        ⚠️ 为什么不用 ``forget.py`` 的 ``purge_fact_episode_residue``：那个是
        **按 person_id 全清**（彻底遗忘删角色用），会把这条流之外、真 QQ 私聊
        学到的同一人物的事实一并抹掉。这里只按 ``claim_id`` 精确删，
        绝不多删一个。

        画像快照：只删 ``fact_claim_ids_json`` 里命中本轮 claim 的那些行
        （删该 person 的全部快照会连带丢掉与本次无关的画像内容）。
        全部幂等（DELETE / WHERE 精确），重复执行是空操作。
        """
        result: Dict[str, Any] = {"ok": True, "claims": 0, "evidence": 0,
                                  "transitions": 0, "snapshots": 0, "errors": []}
        cids = [str(c).strip() for c in (claim_ids or []) if str(c).strip()]
        pids = [str(p).strip() for p in (person_ids or []) if str(p).strip()]
        if not cids:
            return result
        path = self._metadata_db()
        if path is None:
            result["ok"] = False
            result["errors"].append("记忆库不存在")
            return result

        def _exists(con: sqlite3.Connection, name: str) -> bool:
            return bool(
                con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
                ).fetchone()
            )

        # 写库：宿主检索层认 is_deleted，但 fact 账本无该字段 ⇒ 只能物理删
        con = sqlite3.connect(str(path), timeout=10.0)
        try:
            con.row_factory = sqlite3.Row
            ph = ",".join(["?"] * len(cids))
            try:
                if _exists(con, "fact_evidence"):
                    cur = con.execute(
                        f"DELETE FROM fact_evidence WHERE claim_id IN ({ph})", cids
                    )
                    result["evidence"] = int(cur.rowcount or 0)
                if _exists(con, "fact_transitions"):
                    cur = con.execute(
                        f"DELETE FROM fact_transitions "
                        f"WHERE old_claim_id IN ({ph}) OR new_claim_id IN ({ph})",
                        cids + cids,
                    )
                    result["transitions"] = int(cur.rowcount or 0)
                if _exists(con, "fact_claims"):
                    cur = con.execute(
                        f"DELETE FROM fact_claims WHERE claim_id IN ({ph})", cids
                    )
                    result["claims"] = int(cur.rowcount or 0)
                # 画像快照：只删引用了这些 claim 的行（精确，不整人物清空）
                if _exists(con, "person_profile_snapshots"):
                    cols = {c[1] for c in con.execute(
                        "PRAGMA table_info(person_profile_snapshots)"
                    )}
                    if "fact_claim_ids_json" in cols:
                        where = " OR ".join(
                            ["fact_claim_ids_json LIKE ?"] * len(cids)
                        )
                        args = [f"%{c}%" for c in cids]
                        if "person_id" in cols and pids:
                            where = f"({where}) AND person_id IN ({','.join(['?'] * len(pids))})"
                            args.extend(pids)
                        cur = con.execute(
                            f"DELETE FROM person_profile_snapshots WHERE {where}", args
                        )
                        result["snapshots"] = int(cur.rowcount or 0)
                con.commit()
            except Exception as exc:  # noqa: BLE001
                con.rollback()
                result["ok"] = False
                result["errors"].append(f"清 fact 账本失败：{exc!r}")
        finally:
            con.close()
        if result["ok"] and (result["claims"] or result["snapshots"] or result["evidence"]):
            _log.info(
                "[聊天室][真删记忆] fact 账本：claim %s / evidence %s / transitions %s / 画像快照 %s",
                result["claims"], result["evidence"], result["transitions"], result["snapshots"],
            )
        return result

    # ---------------- 对外操作 ----------------

    def run(self, chat_id: str, target_ts: float, *, dry_run: bool = False) -> Dict[str, Any]:
        """预览 → 真删段落 → 连带清 fact 账本与画像快照；失败只返回报告，不抛异常。

        ⚠️ 2026-12-05：删的是「那一幕之后**这条流**学到的全部记忆」——对话摘要
        + 人物事实（``person_fact``）都算。只删段落不清账本 ⇒ 画像重算会把
        事实灌回来，等于白删（用户实测「鸣人喜欢吃东北臭鱼」）。
        """
        report: Dict[str, Any] = {
            "ok": False, "matched": 0, "deleted": 0,
            "operation_id": "", "reason": "", "mode": "summary+person_fact",
            "person_fact_matched": 0,
        }
        try:
            rows = self.collect(chat_id, target_ts)
        except Exception as exc:  # noqa: BLE001
            report["reason"] = f"读记忆库失败：{exc}"
            return report
        # ★ F-21：定位失败时 collect() 也返回 []，不能走「没匹配 ⇒ 成功」。
        if self._locator_error:
            report["reason"] = "记忆库定位失败：" + self._locator_error
            return report
        report["matched"] = len(rows)
        report["person_fact_matched"] = sum(
            1 for r in rows if str(r.get("source") or "").startswith("person_fact:")
        )
        if not rows:
            report["ok"] = True
            report["reason"] = "没有可精确删除的记忆"
            return report
        report["previews"] = [str(row.get("preview") or "")[:60] for row in rows[:8]]

        hashes = [str(row.get("hash") or "") for row in rows if row.get("hash")]
        if not hashes:
            report["reason"] = "记忆段落没有可用编号"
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
            report["reason"] = "预览响应不是合法 JSON"
            return report
        if not isinstance(preview, dict) or preview.get("success") is not True:
            err = preview.get("error") if isinstance(preview, dict) else ""
            report["reason"] = f"预览被拒：{str(err)[:200]}"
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
            report["reason"] = "删除响应不是合法 JSON"
            return report
        if not isinstance(data, dict) or data.get("success") is not True:
            err = data.get("error") if isinstance(data, dict) else ""
            report["reason"] = f"删除被拒：{str(err)[:200]}"
            return report
        report["ok"] = True
        report["deleted"] = int(
            data.get("deleted_paragraph_count")
            or data.get("deleted_count")
            or len(hashes)
        )
        report["operation_id"] = str(data.get("operation_id") or "")
        _log.info(
            "[聊天室][真删记忆] 流 %s 在 %s 之后：删 %s 条段落（人物事实 %s 条），回收单 %s",
            str(chat_id)[:16], target_ts, report["deleted"],
            report["person_fact_matched"], report["operation_id"] or "-",
        )

        # ★ 段落软删后连带清 fact 账本 + 画像快照（只按本轮 claim_id 精确清）。
        #   失败不阻断（段落已删、时间线已回退），但必须进报告 + 留日志。
        claim_ids: List[str] = []
        person_ids: List[str] = []
        for row in rows:
            for cid in (row.get("claim_ids") or []):
                if cid not in claim_ids:
                    claim_ids.append(cid)
            pid = str(row.get("person_id") or "")
            if pid and pid not in person_ids:
                person_ids.append(pid)
        if claim_ids:
            ledger_report = self.purge_claims(claim_ids, person_ids)
            report["fact_ledger"] = ledger_report
            if not ledger_report.get("ok"):
                _log.warning(
                    "[聊天室][真删记忆] fact 账本/画像快照未清干净（段落已删）：%s",
                    "; ".join(ledger_report.get("errors") or []) or "未知原因",
                )
        return report

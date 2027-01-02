# -*- coding: utf-8 -*-
"""「回到此处」真删记忆（2026-12-03，国强拍板）。

★ 现行口径（2026-12-27 国强拍板）：下方「这条流」范围是 **2026-12-05 的历史设计**，
  现已被 ``run_deep`` / ``service.py::_silent_memory_delete`` 的**全流深清**取代：
  按回退时刻把该 Bot **全部聊天流**的段落（对话摘要 / 人物事实 / 其它长期记忆）、
  fact 账本、画像快照、关系 / 实体、待写回与验证队列、checkpoint / episode 一并删掉，
  不删人物身份。判断「回退后记忆删干净没有」一律以 ``run_deep`` 为准，
  不要只看下面这段旧设计边界。

设计边界（2026-12-05 修订，历史）：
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
import time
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
        """历史入口（2026-12-05 单流口径）：找出该聊天流在 ``target_ts`` 之后产生的记忆段落。

        ★ 现行口径（2026-12-27）：回档走 ``run_deep`` / ``collect_all_after``（全流），
        现行服务不调用本函数；本仓库内本函数的唯一调用方是旧单流入口 ``run()``，
        而 ``run()`` 自身已无调用方。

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

        ⚠️ 现行全流深清路径 ``run_deep`` 用的是 ``collect_all_after``，不经过本函数。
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

    # -------- fact 账本 + 画像快照（2026-12-05 补；现行用于旧 run() 单流路径） --------

    def purge_claims(self, claim_ids: List[str], person_ids: List[str]) -> Dict[str, Any]:
        """按 ``claim_id`` 精确清 fact 账本，并清掉引用这些 claim 的画像快照。

        ★ 现行口径（2026-12-27）：全流深清 ``run_deep`` 在 ``_purge_after_db`` 内自带
        同口径清理，不调用本函数；本仓库内本函数唯一调用方是旧单流入口 ``run()``
        （``run()`` 已无调用方）。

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
        """历史入口（2026-12-05 单流口径）：预览 → 真删该流段落 → 连带清 fact 账本与画像快照。

        ★ 现行口径（2026-12-27 国强拍板）：服务侧回档只调 ``run_deep``
        （全流深清，不按 chat_id 限定）；本函数在本仓库内已无调用方（保留未删）。
        失败只返回报告，不抛异常。

        ⚠️ 2026-12-05（历史）：当时删的是「那一幕之后**这条流**学到的全部记忆」——
        对话摘要 + 人物事实（``person_fact``）都算。只删段落不清账本 ⇒ 画像重算会把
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

    # ---------------- 2026-12-27：回档深清（全流 + 画像 + 事实 + 长期记忆） ----

    def collect_all_after(self, target_ts: float, limit: int = 5000) -> List[Dict[str, Any]]:
        """找出**全部聊天流**里在 ``target_ts`` 之后产生的记忆段落（不只是某条流）。

        判据（与旧 collect 同源，只是去掉 chat_id 限制）：
          - ``chat_summary:*``：按事件时间尾 ``COALESCE(event_time_end, event_time_start) > T``
            （摘要尾巴压进回退区间就整条删；无事件时间的按生成时间）；
          - ``person_fact:*``：按生成时间 ``created_at > T``；
          - 其它长期记忆段落：事件时间或生成时间晚于 T 都算。
        """
        if not target_ts or float(target_ts) <= 0:
            return []
        path = self._metadata_db()
        if path is None:
            return []
        sql = """
            SELECT hash, source, substr(content, 1, 120) AS preview,
                   created_at, event_time_start, event_time_end, metadata
            FROM paragraphs
            WHERE (is_deleted IS NULL OR is_deleted = 0)
              AND (
                    (source LIKE 'chat_summary:%' AND (
                        COALESCE(event_time_end, event_time_start) > ?
                        OR (COALESCE(event_time_end, event_time_start) IS NULL
                            AND COALESCE(created_at, 0) > ?)
                    ))
                 OR (source LIKE 'person_fact:%' AND COALESCE(created_at, 0) > ?)
                 OR (source NOT LIKE 'chat_summary:%' AND source NOT LIKE 'person_fact:%' AND (
                        COALESCE(event_time_end, event_time_start) > ?
                        OR COALESCE(created_at, 0) > ?
                    ))
              )
            ORDER BY COALESCE(created_at, event_time_start, 0) ASC
            LIMIT ?
        """
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            con.row_factory = sqlite3.Row
            out: List[Dict[str, Any]] = []
            for row in con.execute(
                sql,
                (
                    float(target_ts), float(target_ts), float(target_ts),
                    float(target_ts), float(target_ts), int(limit),
                ),
            ):
                item = dict(row)
                try:
                    meta = json.loads(item.pop("metadata", None) or "{}")
                except (ValueError, TypeError):
                    meta = {}
                raw_claims = meta.get("fact_claim_ids") or []
                if not isinstance(raw_claims, list):
                    raw_claims = [raw_claims]
                item["claim_ids"] = [str(c) for c in raw_claims if str(c or "").strip()]
                pids = meta.get("person_ids") or []
                if not isinstance(pids, list):
                    pids = [pids]
                pid = str(meta.get("person_id") or meta.get("target_person_id") or "")
                if pid:
                    pids.append(pid)
                src = str(item.get("source") or "")
                if src.startswith("person_fact:"):
                    tail = src.split(":", 1)[1].strip()
                    if tail:
                        pids.append(tail)
                item["person_ids"] = [str(p) for p in dict.fromkeys(pids) if str(p or "").strip()]
                out.append(item)
            return out
        finally:
            con.close()

    def _delete_hashes_via_host(
        self, hashes: List[str], chunk_size: int = 100
    ) -> Dict[str, Any]:
        """优先走宿主官方删除接口（顺带清向量 / 关系 / 回收单），失败返回失败列表。"""
        out: Dict[str, Any] = {
            "deleted": 0, "operation_ids": [], "failed": [], "reason": "",
        }
        if not hashes:
            return out
        opener = self._login()
        if opener is None:
            out["failed"] = list(hashes)
            out["reason"] = "宿主登录失败"
            return out
        for start in range(0, len(hashes), chunk_size):
            chunk = hashes[start:start + chunk_size]
            payload = {
                "mode": "paragraph",
                "selector": {"hashes": chunk},
                "reason": "maiknock-return-here-deep",
                "requested_by": "webui",
            }
            status, body = self._request(opener, "/memory/delete/preview", "POST", payload)
            if status != 200:
                out["failed"].extend(chunk)
                out["reason"] = f"预览失败 HTTP {status}: {str(body)[:160]}"
                continue
            status, body = self._request(opener, "/memory/delete/execute", "POST", payload)
            if status != 200:
                out["failed"].extend(chunk)
                out["reason"] = f"删除失败 HTTP {status}: {str(body)[:160]}"
                continue
            try:
                data = json.loads(body)
            except (ValueError, TypeError):
                out["failed"].extend(chunk)
                out["reason"] = "删除响应不是合法 JSON"
                continue
            if not isinstance(data, dict) or data.get("success") is not True:
                out["failed"].extend(chunk)
                out["reason"] = f"删除被拒：{str((data or {}).get('error') if isinstance(data, dict) else '')[:160]}"
                continue
            out["deleted"] += int(
                data.get("deleted_paragraph_count")
                or data.get("deleted_count")
                or len(chunk)
            )
            op = str(data.get("operation_id") or "")
            if op:
                out["operation_ids"].append(op)
        return out

    def _purge_after_db(
        self, target_ts: float, removed_hashes: List[str],
        fallback_hashes: List[str],
    ) -> Dict[str, Any]:
        """直连记忆库做全流深清：段落 / fact 账本 / 画像快照 / 关系 / 待写回等。

        与 ``purge_claims`` 同口径物理删 fact 账本与画像快照（无软删字段），
        段落仍以 ``is_deleted`` 标记（宿主检索层过滤）。时间判据 = ``target_ts``。
        """
        result: Dict[str, Any] = {"ok": True, "counts": {}, "errors": [], "persons": []}
        path = self._metadata_db()
        if path is None:
            result["ok"] = False
            result["errors"].append("记忆库不存在")
            return result

        def _exists(con: sqlite3.Connection, name: str) -> bool:
            return bool(con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone())

        def _placeholders(items: List[str]) -> str:
            return ",".join(["?"] * len(items))

        now = time.time()
        reason = "maiknock-return-here-deep"
        hashes = list(dict.fromkeys([h for h in (removed_hashes or []) if h]))
        t = float(target_ts)
        con = sqlite3.connect(str(path), timeout=15.0)
        try:
            con.row_factory = sqlite3.Row
            con.execute("BEGIN IMMEDIATE")
            # ① 段落：按时间判据兜底全量软删（宿主接口失败/未覆盖时也保证删干净）
            cur = con.execute(
                "UPDATE paragraphs SET is_deleted=1, deleted_at=?, deletion_reason=?"
                " WHERE (is_deleted IS NULL OR is_deleted=0) AND ("
                "   (source LIKE 'chat_summary:%' AND ("
                "      COALESCE(event_time_end, event_time_start) > ?"
                "      OR (COALESCE(event_time_end, event_time_start) IS NULL"
                "          AND COALESCE(created_at, 0) > ?)))"
                "   OR (source LIKE 'person_fact:%' AND COALESCE(created_at, 0) > ?)"
                "   OR (source NOT LIKE 'chat_summary:%' AND source NOT LIKE 'person_fact:%' AND ("
                "      COALESCE(event_time_end, event_time_start) > ?"
                "      OR COALESCE(created_at, 0) > ?))"
                " )",
                (now, reason, t, t, t, t, t),
            )
            result["counts"]["paragraphs_soft_deleted"] = int(cur.rowcount or 0)
            # 补齐 hashes 集合（含刚软删的）
            if _exists(con, "paragraphs"):
                cur = con.execute(
                    "SELECT hash FROM paragraphs WHERE deletion_reason=? AND deleted_at=?",
                    (reason, now),
                )
                for r in cur.fetchall():
                    hv = str(r["hash"] or "")
                    if hv and hv not in hashes:
                        hashes.append(hv)
            if not hashes:
                # 没删段落也要继续按时间清 fact/画像等残渣
                pass
            # ② 段落附属：实体/关系链接、词表、外部引用
            affected_entity_hashes: List[str] = []
            if hashes:
                ph = _placeholders(hashes)
                # 实体牵连必须在删 paragraph_entities 之前先记下来（否则到 ⑤ 时已查无此表行）
                if _exists(con, "paragraph_entities"):
                    for r in con.execute(
                        f"SELECT DISTINCT entity_hash FROM paragraph_entities"
                        f" WHERE paragraph_hash IN ({ph})",
                        hashes,
                    ):
                        eh = str(r["entity_hash"] or "").strip()
                        if eh and eh not in affected_entity_hashes:
                            affected_entity_hashes.append(eh)
                for table, col in (
                    ("paragraph_entities", "paragraph_hash"),
                    ("paragraph_relations", "paragraph_hash"),
                    ("paragraph_tokenized_fts", "paragraph_hash"),
                    ("paragraph_ngrams", "paragraph_hash"),
                    ("episode_paragraphs", "paragraph_hash"),
                ):
                    if _exists(con, table):
                        try:
                            cur = con.execute(
                                f'DELETE FROM "{table}" WHERE "{col}" IN ({ph})', hashes
                            )
                            result["counts"][f"{table}_deleted"] = int(cur.rowcount or 0)
                        except sqlite3.Error:
                            pass
                if _exists(con, "external_memory_refs"):
                    cur = con.execute(
                        f"DELETE FROM external_memory_refs WHERE paragraph_hash IN ({ph})"
                        " OR COALESCE(created_at, 0) > ?",
                        hashes + [t],
                    )
                    result["counts"]["external_refs_deleted"] = int(cur.rowcount or 0)
            elif _exists(con, "external_memory_refs"):
                cur = con.execute(
                    "DELETE FROM external_memory_refs WHERE COALESCE(created_at, 0) > ?", (t,)
                )
                result["counts"]["external_refs_deleted"] = int(cur.rowcount or 0)

            # ③ fact 账本：按时间 + 受删段落牵连的 claim 一并物理删
            claim_ids: List[str] = []
            person_ids: List[str] = []
            if _exists(con, "paragraphs") and hashes:
                ph = _placeholders(hashes)
                for r in con.execute(
                    f"SELECT metadata, source FROM paragraphs WHERE hash IN ({ph})", hashes
                ):
                    raw_source = str(r["source"] or "")
                    if raw_source.startswith("person_fact:"):
                        pid = raw_source.split(":", 1)[1].strip()
                        if pid and pid not in person_ids:
                            person_ids.append(pid)
                    try:
                        meta = json.loads(r["metadata"] or "{}")
                    except (ValueError, TypeError):
                        meta = {}
                    if isinstance(meta, dict):
                        raw_claims = meta.get("fact_claim_ids") or []
                        if not isinstance(raw_claims, list):
                            raw_claims = [raw_claims]
                        for cid in raw_claims:
                            cid = str(cid or "").strip()
                            if cid and cid not in claim_ids:
                                claim_ids.append(cid)
                        pids = meta.get("person_ids") or []
                        if not isinstance(pids, list):
                            pids = [pids]
                        for key in (meta.get("person_id"), meta.get("target_person_id")):
                            pids.append(key)
                        for pid in pids:
                            pid = str(pid or "").strip()
                            if pid and pid not in person_ids:
                                person_ids.append(pid)
            if _exists(con, "fact_claims"):
                # ★ X-03（2026-12-31）：主条件只按 created_at > t 整条删；点之前成立、
                #   点之后被再次确认（updated_at > t）的旧 claim 不连根删（见下文处理）。
                for r in con.execute(
                    "SELECT claim_id, scope_type, scope_id FROM fact_claims"
                    " WHERE COALESCE(created_at, 0) > ?",
                    (t,),
                ):
                    cid = str(r["claim_id"] or "").strip()
                    if cid and cid not in claim_ids:
                        claim_ids.append(cid)
                    if str(r["scope_type"] or "") == "person":
                        sid = str(r["scope_id"] or "").strip()
                        if sid and sid not in person_ids:
                            person_ids.append(sid)
                if hashes and _exists(con, "fact_evidence"):
                    ph = _placeholders(hashes)
                    for r in con.execute(
                        f"SELECT DISTINCT claim_id FROM fact_evidence"
                        f" WHERE evidence_id IN ({ph})",
                        hashes,
                    ):
                        cid = str(r["claim_id"] or "").strip()
                        if cid and cid not in claim_ids:
                            claim_ids.append(cid)
                # 补：受影响 claim 的 person scope
                if claim_ids:
                    phc = _placeholders(claim_ids)
                    for r in con.execute(
                        f"SELECT DISTINCT scope_id FROM fact_claims"
                        f" WHERE scope_type='person' AND claim_id IN ({phc})",
                        claim_ids,
                    ):
                        sid = str(r["scope_id"] or "").strip()
                        if sid and sid not in person_ids:
                            person_ids.append(sid)
            result["persons"] = list(person_ids)

            if claim_ids:
                phc = _placeholders(claim_ids)
                if _exists(con, "fact_evidence"):
                    cur = con.execute(
                        f"DELETE FROM fact_evidence WHERE claim_id IN ({phc})", claim_ids
                    )
                    result["counts"]["fact_evidence_deleted"] = int(cur.rowcount or 0)
                if _exists(con, "fact_transitions"):
                    cur = con.execute(
                        f"DELETE FROM fact_transitions"
                        f" WHERE old_claim_id IN ({phc}) OR new_claim_id IN ({phc})"
                        f" OR COALESCE(created_at, 0) > ?",
                        claim_ids + claim_ids + [t],
                    )
                    result["counts"]["fact_transitions_deleted"] = int(cur.rowcount or 0)
                if _exists(con, "fact_claims"):
                    cur = con.execute(
                        f"DELETE FROM fact_claims WHERE claim_id IN ({phc})", claim_ids
                    )
                    result["counts"]["fact_claims_deleted"] = int(cur.rowcount or 0)
            elif _exists(con, "fact_transitions"):
                cur = con.execute(
                    "DELETE FROM fact_transitions WHERE COALESCE(created_at, 0) > ?", (t,)
                )
                result["counts"]["fact_transitions_deleted"] = int(cur.rowcount or 0)
            if hashes and _exists(con, "fact_evidence"):
                ph = _placeholders(hashes)
                cur = con.execute(
                    f"DELETE FROM fact_evidence WHERE evidence_id IN ({ph})"
                    f" OR COALESCE(observed_at, 0) > ?",
                    hashes + [t],
                )
                result["counts"]["fact_evidence_orphan_deleted"] = int(cur.rowcount or 0)
            # ★ X-03（2026-12-31）：点之前成立、点之后被再次确认（updated_at > t）的
            #   旧 claim 保留，只删它点之后新增的证据（observed_at > t），并把
            #   last_confirmed_at / updated_at 回写到剩余证据的最大时间。
            if _exists(con, "fact_evidence"):
                _touched_old: List[str] = []
                if _exists(con, "fact_claims"):
                    for r in con.execute(
                        "SELECT claim_id FROM fact_claims"
                        " WHERE COALESCE(created_at, 0) <= ? AND COALESCE(updated_at, 0) > ?",
                        (t, t),
                    ):
                        cid = str(r["claim_id"] or "").strip()
                        if cid and cid not in claim_ids and cid not in _touched_old:
                            _touched_old.append(cid)
                if _touched_old:
                    phk = _placeholders(_touched_old)
                    cur = con.execute(
                        f"DELETE FROM fact_evidence WHERE claim_id IN ({phk})"
                        f" AND COALESCE(observed_at, 0) > ?",
                        _touched_old + [t],
                    )
                    result["counts"]["fact_evidence_after_deleted"] = int(cur.rowcount or 0)
                    if _exists(con, "fact_claims"):
                        for cid in _touched_old:
                            row_max = con.execute(
                                "SELECT MAX(observed_at) AS mx FROM fact_evidence"
                                " WHERE claim_id = ?",
                                (cid,),
                            ).fetchone()
                            mx = row_max["mx"] if row_max is not None else None
                            if mx is not None:
                                con.execute(
                                    "UPDATE fact_claims SET"
                                    " last_confirmed_at = CASE WHEN last_confirmed_at < ?"
                                    " THEN ? ELSE last_confirmed_at END,"
                                    " updated_at = MAX(created_at, ?)"
                                    " WHERE claim_id = ?",
                                    (float(mx), float(mx), float(mx), cid),
                                )
                            else:
                                con.execute(
                                    "UPDATE fact_claims SET last_confirmed_at = created_at,"
                                    " updated_at = created_at WHERE claim_id = ?",
                                    (cid,),
                                )

            # ④ 人物事实验证 / 待写回 / 画像快照 / 刷新队列
            if _exists(con, "person_fact_verification"):
                if hashes:
                    ph = _placeholders(hashes)
                    cur = con.execute(
                        f"DELETE FROM person_fact_verification WHERE paragraph_hash IN ({ph})",
                        hashes,
                    )
                    result["counts"]["person_fact_verification_deleted"] = int(cur.rowcount or 0)
            if person_ids:
                php = _placeholders(person_ids)
                if _exists(con, "person_writeback_candidates"):
                    cur = con.execute(
                        f"DELETE FROM person_writeback_candidates WHERE person_id IN ({php})",
                        person_ids,
                    )
                    result["counts"]["writeback_candidates_deleted"] = int(cur.rowcount or 0)
                if _exists(con, "person_profile_snapshots"):
                    cur = con.execute(
                        f"DELETE FROM person_profile_snapshots WHERE person_id IN ({php})",
                        person_ids,
                    )
                    result["counts"]["profile_snapshots_deleted"] = int(cur.rowcount or 0)
            if _exists(con, "person_profile_snapshots"):
                # 画像快照是「对你这个人的总结」：回退之后生成/更新的快照也一并删
                cur = con.execute(
                    "DELETE FROM person_profile_snapshots WHERE COALESCE(updated_at, 0) > ?",
                    (t,),
                )
                result["counts"]["profile_snapshots_after_deleted"] = int(cur.rowcount or 0)
                if claim_ids:
                    where = " OR ".join(["fact_claim_ids_json LIKE ?"] * len(claim_ids))
                    cur = con.execute(
                        f"DELETE FROM person_profile_snapshots WHERE {where}",
                        [f"%{cid}%" for cid in claim_ids],
                    )
                    result["counts"]["profile_snapshots_claim_deleted"] = int(cur.rowcount or 0)
            # 受影响人物重新排队重建画像（只用剩下的干净事实）
            if person_ids and _exists(con, "person_profile_refresh_queue"):
                for pid in person_ids:
                    con.execute(
                        "INSERT INTO person_profile_refresh_queue"
                        " (person_id, status, reason, source_query_tool_id, retry_count,"
                        " last_error, requested_at, updated_at)"
                        " VALUES (?, 'pending', 'maiknock_rollback_deep', NULL, 0, NULL, ?, ?)"
                        " ON CONFLICT(person_id) DO UPDATE SET status='pending',"
                        " reason=excluded.reason, retry_count=0, last_error=NULL,"
                        " requested_at=excluded.requested_at, updated_at=excluded.updated_at",
                        (pid, now, now),
                    )
                result["counts"]["profile_refresh_enqueued"] = len(person_ids)

            # ⑤ 关系 / 实体 / 摘要 checkpoint / episodes
            rel_hashes: List[str] = []
            if _exists(con, "relations"):
                if hashes:
                    ph = _placeholders(hashes)
                    for r in con.execute(
                        f"SELECT hash FROM relations WHERE source_paragraph IN ({ph})"
                        f" OR COALESCE(created_at, 0) > ?",
                        hashes + [t],
                    ):
                        hv = str(r["hash"] or "").strip()
                        if hv and hv not in rel_hashes:
                            rel_hashes.append(hv)
                else:
                    for r in con.execute(
                        "SELECT hash FROM relations WHERE COALESCE(created_at, 0) > ?", (t,)
                    ):
                        hv = str(r["hash"] or "").strip()
                        if hv and hv not in rel_hashes:
                            rel_hashes.append(hv)
                if rel_hashes:
                    phr = _placeholders(rel_hashes)
                    cur = con.execute(
                        f"DELETE FROM relations WHERE hash IN ({phr})", rel_hashes
                    )
                    result["counts"]["relations_deleted"] = int(cur.rowcount or 0)
                    if _exists(con, "deleted_relations"):
                        con.execute(
                            f"DELETE FROM deleted_relations WHERE hash IN ({phr})", rel_hashes
                        )
                    if _exists(con, "graph_edge_relation_map"):
                        con.execute(
                            f"DELETE FROM graph_edge_relation_map WHERE relation_hash IN ({phr})",
                            rel_hashes,
                        )
            if hashes and _exists(con, "paragraph_relations"):
                ph = _placeholders(hashes)
                con.execute(
                    f"DELETE FROM paragraph_relations WHERE paragraph_hash IN ({ph})", hashes
                )
            if affected_entity_hashes and _exists(con, "entities"):
                for eh in affected_entity_hashes:
                    remaining = con.execute(
                        "SELECT 1 FROM paragraph_entities WHERE entity_hash = ? LIMIT 1", (eh,)
                    ).fetchone() if _exists(con, "paragraph_entities") else None
                    if not remaining:
                        con.execute(
                            "UPDATE entities SET is_deleted=1, deleted_at=?"
                            " WHERE hash=? AND (is_deleted IS NULL OR is_deleted=0)",
                            (now, eh),
                        )
            if _exists(con, "chat_summary_checkpoints"):
                cur = con.execute(
                    "DELETE FROM chat_summary_checkpoints WHERE COALESCE(created_at, 0) > ?",
                    (t,),
                )
                result["counts"]["chat_summary_checkpoints_deleted"] = int(cur.rowcount or 0)
            if _exists(con, "episodes"):
                cur = con.execute(
                    "DELETE FROM episodes WHERE COALESCE(created_at, 0) > ?"
                    " OR COALESCE(updated_at, 0) > ?",
                    (t, t),
                )
                result["counts"]["episodes_deleted"] = int(cur.rowcount or 0)
            con.commit()
        except Exception as exc:  # noqa: BLE001
            try:
                con.rollback()
            except Exception:
                pass
            result["ok"] = False
            result["errors"].append(f"深度清理记忆库失败：{exc!r}")
        finally:
            con.close()
        return result

    def run_deep(self, target_ts: float) -> Dict[str, Any]:
        """回档深清（★ 现行唯一服务入口）：把该 Bot **全部聊天流**在 ``target_ts`` 之后
        产生的一切记忆删干净。由 ``service._silent_memory_delete`` 调用。

        覆盖：全流对话摘要 / 人物事实 / 其它长期记忆段落 + fact 账本
        （claims/evidence/transitions）+ 画像快照（含重建刷新）+ 关系/实体 +
        待写回队列 + 验证队列 + 摘要 checkpoint/episode。不删人物身份（账号↔person）。
        """
        report: Dict[str, Any] = {
            "ok": False, "mode": "deep_all_streams", "matched": 0, "deleted": 0,
            "operation_id": "", "reason": "", "person_fact_matched": 0,
        }
        try:
            t = float(target_ts or 0.0)
        except (TypeError, ValueError):
            t = 0.0
        if t <= 0:
            report["reason"] = "目标时间无效"
            return report
        if t > time.time():
            # ★ X-01 可选加固：目标时刻在未来 ⇒ 按「删此刻之后的记忆」语义本就无意义，
            #   直接返回空报告（防把剧情时刻当真实 epoch 的旧错误再次误删）。
            report["ok"] = True
            report["reason"] = "目标时间晚于当前时间，跳过深清"
            return report
        try:
            rows = self.collect_all_after(t)
        except Exception as exc:  # noqa: BLE001
            report["reason"] = f"读记忆库失败：{exc}"
            return report
        if self._locator_error:
            report["reason"] = f"记忆库定位失败：{self._locator_error}"
            return report
        report["matched"] = len(rows)
        report["person_fact_matched"] = sum(
            1 for r in rows if str(r.get("source") or "").startswith("person_fact:")
        )
        report["previews"] = [str(r.get("preview") or "")[:60] for r in rows[:8]]
        hashes = [str(r.get("hash") or "") for r in rows if r.get("hash")]
        host_rep = self._delete_hashes_via_host(hashes)
        fallback_hashes = list(host_rep.get("failed") or [])
        db_rep = self._purge_after_db(t, hashes, fallback_hashes)
        report["host_delete"] = {
            "deleted": int(host_rep.get("deleted") or 0),
            "operations": list(host_rep.get("operation_ids") or []),
            "failed": len(fallback_hashes),
            "reason": str(host_rep.get("reason") or ""),
        }
        report["db"] = db_rep
        report["ok"] = bool(db_rep.get("ok"))
        report["deleted"] = int(host_rep.get("deleted") or 0) + int(
            (db_rep.get("counts") or {}).get("paragraphs_soft_deleted") or 0
        )
        report["operation_id"] = (host_rep.get("operation_ids") or [""])[0]
        if report["ok"]:
            report["reason"] = "深度清理完成"
        else:
            report["reason"] = "；".join(db_rep.get("errors") or []) or "深度清理部分失败"
            _log.warning("[聊天室][回档深清] 未完全清理：%s", report["reason"])
        return report

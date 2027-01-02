# -*- coding: utf-8 -*-
"""麦麦聊天室 · WebUI API 层（转发给 ChatroomService）。

⚠️ 这层**只做转发**：签名与 @API 装饰器与壳阶段**逐字一致**
   （含默认值与类型标注）⇒ 页面（webui/index.html）一个字节都不用改。
⚠️ 混入类（mixin）而不是直接写在插件类里：
   * 聊天室的接口面全部关在子包里，plugin.py 不被一堆方法撑爆；
   * 宿主用 `dir(instance)` 收集组件（maibot_sdk/components.py:788），
     **MRO 上的方法都会被收进去** ⇒ 混入类一样能被 WebUI 调用；
   * 子包加载失败时，plugin.py 会换成桩类 ⇒ **内核本体照常工作**。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from maibot_sdk import API

_log = logging.getLogger("plugin.maiknock.webui_companion")

from .apiguard import guard_response
from .mediaref import is_inline, pack_media


class ChatroomApiMixin:
    """麦麦聊天室的 WebUI 接口面（混入插件类）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # 延迟到真正用到时再建 Service（避免半构造的插件实例被提前持有）
        self._chatroom = None

    #: 这些接口会**改动**聊天室的房间/群员/名单 ⇒ 返回成功后要写回账本
    _MUTATING = {
        "shell_create_room", "shell_rename_room", "shell_delete_room",
        "shell_add_member", "shell_remove_member", "shell_replace_member",
        "shell_create_member", "shell_update_member",
        "shell_add_my_role", "shell_delete_my_role", "shell_reorder_my_roles",
        "shell_convert_bot_to_puppet", "shell_restore_puppet_to_bot",
        "shell_reorder_rooms", "shell_reorder_peers", "shell_reorder_members",
        "shell_add_peer", "shell_delete_peer",
        "shell_proactive_config_save",
    }

    async def _svc_call(self, method_name: str, *args, **kwargs):
        """调服务的方法；**改动类**的成功结果顺手写回账本。

        ⚠️ **为什么写回要挂在这一层**：改动点散落在十几个接口里，
        逐个加 save 迟早漏一个 ⇒ 漏一个就是「这个操作重启后不见了」。
        这里统一兜住：**只要结果里 ok=True 就存**。
        """
        # ⚠️⚠️ **组件调用期间置 busy 标志** ——
        #    插件→宿主的 RPC（回读用的 message.get_recent）与宿主→插件的 RPC
        #    **抢同一条 IPC 通道** ⇒ 两者重叠时互相等 ⇒ **死锁**，
        #    表现为：页面所有查询超时 + 宿主日志「Runner 健康检查失败」。
        #    ⇒ 回读循环看到 busy 就跳过这一轮，**绝不与组件调用重叠**。
        # ⚠️⚠️ **等在飞的「插件→宿主 RPC」结束**（回读用的 message.get_recent）。
        #    两条方向抢同一条 IPC 通道 ⇒ 重叠就互相等 ⇒ 死锁
        #    （实测：页面所有查询超时 + 宿主报「Runner 健康检查失败」）。
        #    busy 标志只能挡「新发起」，挡不住「已在飞」⇒ 这里补上互斥。
        #
        #    ⚠️ **这个 Event 与组件调用在同一个 Runner loop 上**（都是
        #    ``asyncio.run()`` 里的协程）⇒ 等得到，不是跨 loop 的坑。
        #    ⚠️ 正常情况下**立即返回**（回读绝大多数时候没在飞）；
        #    2 秒只是**上限**，防止回读卡死时把组件调用一起拖死。
        #    ⇒ 「页面查询慢」不要往这里找：真正的原因是账本里的数据本身坏了
        #    （见 ledger._decode_config_json 的注释：存/取不对称 ⇒ 单行涨到 512 MiB）。
        started = time.perf_counter()
        collector = getattr(self, "_chatroom_collector", None)
        idle = getattr(collector, "rpc_idle", None)
        if idle is not None:
            try:
                await asyncio.wait_for(idle.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                # ★ F-18：等超时后**绝不能**继续调组件——注释明说重叠会死锁。
                #   以前这里 pass 然后照常 busy+=1，正是「等超时反而撞上去」。
                _log.warning("[聊天室] 后台回读仍占用通道，本次组件调用已拒绝")
                return {"ok": False, "error": "后台回读仍在占用通道，请稍后重试"}
        self._chatroom_api_busy = getattr(self, "_chatroom_api_busy", 0) + 1
        try:
            svc = self._svc()
            # 2026-12-01：service 刚构造时 _rooms 还是出厂假数据；若此时来写操作，
            # persist_state 会把假房间落进库（实测串台）。写前先确保已从账本恢复。
            # （2026-12-15 起聊天室恒 real，不再有 mock 演示模式，此守卫仍必要。）
            if not getattr(svc, "_state_restored", False):
                await svc.restore_state()
            if method_name in self._MUTATING:
                # ★ 2026-12-06 方案 A「写前先刷新」：改动类操作**动手前**把内存对齐
                #    账本。落盘是整份覆盖，本进程过期的内存会把别的进程刚做的改动
                #    盖掉（群员复活 / 别的进程新建的角色消失）。
                # ⚠️ 读账本失败 ⇒ **中止本次操作**，内存和账本都一个字节不动，
                #    失败如实回给页面（不许接着写，否则会把空表写进账本）。
                try:
                    await svc.refresh_before_write()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][写前刷新] 读账本失败，本次操作已中止：%r", exc)
                    return {
                        "ok": False,
                        "error": "读账本失败，本次操作已中止（没有改动任何数据）：%s" % (exc,),
                    }
            result = await getattr(svc, method_name)(*args, **kwargs)
            if method_name in self._MUTATING and isinstance(result, dict) and result.get("ok"):
                # ★ 2027-01-02 群聊体检 G-07：落盘失败不能再静默当成功。
                _persisted: Any = True
                try:
                    _persisted = await svc.persist_state()
                except Exception as exc:  # noqa: BLE001
                    _persisted = False
                    _log.warning("[聊天室] 保存状态异常（%s）：%r", method_name, exc)
                # ⚠️ 2026-12-06 P1「失败不静默」：改动**成功**但收尾没成
                #   （宿主聊天流补建失败 / 相通组同步失败）时，把失败**如实
                #   带给前端**（写进结果里的 warnings），由前端写进提示栏；
                #   插件日志照旧记一份。**不把 ok 改成 false** ——
                #   数据本身（房间/群员/禁言）已经改成功了，失败的是收尾。
                warnings = []
                if _persisted is False:
                    warnings.append("保存状态失败：本次改动只在本页内存，重载后可能丢失")
                # 2026-12-02：改动成功后确保宿主侧有对应聊天流（跨流记忆前置件）。
                # 只补建、不删流；失败只记日志，绝不影响本次操作的成功返回。
                try:
                    await svc.ensure_host_chat_streams()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][自动建流] 变更触发失败：%r", exc)
                    warnings.append("宿主聊天流补建失败：%s" % (exc,))
                # 2026-12-02：流齐了再同步相通组成员（建组/更新/删成员），
                # 失败只记日志，绝不影响本次操作成功返回。
                try:
                    report = await svc.sync_sharing_group()
                    if not report.get("ok"):
                        detail = str(report.get("errors") or report.get("error") or "")[:200]
                        _log.warning("[聊天室][相通组] 变更触发失败：%s", detail)
                        warnings.append("相通组同步失败：%s" % (detail or "未知原因"))
                except Exception as exc:  # noqa: BLE001
                    _log.warning("[聊天室][相通组] 变更触发失败：%r", exc)
                    warnings.append("相通组同步失败：%s" % (exc,))
                if warnings:
                    result = dict(result)
                    # 保留业务方法自己带回的警告（如画像改名同步失败），别覆盖掉。
                    result["warnings"] = list(result.get("warnings") or []) + warnings
            elapsed = time.perf_counter() - started
            if elapsed >= 1.5:
                _log.warning(
                    "[聊天室][慢接口] %s 耗时 %.2fs", method_name, elapsed
                )
            return self._guarded(method_name, result)
        finally:
            self._chatroom_api_busy = max(0, getattr(self, "_chatroom_api_busy", 1) - 1)

    def _guarded(self, method_name: str, result: Any) -> Any:
        """响应体积守卫（P0-1）：超 500 KB 降级为显式错误，避免宿主 502。"""
        guarded = guard_response(method_name, result)
        if guarded is not result:
            _log.warning(
                "[聊天室][响应守卫] %s 响应 %s 字节超过安全上限，已降级为错误提示",
                method_name, (guarded or {}).get("bytes") if isinstance(guarded, dict) else "?",
            )
        return guarded

    def _svc(self):
        """拿中控服务实例。"""
        if self._chatroom is None:
            from .service import ChatroomService

            self._chatroom = ChatroomService(self)
        return self._chatroom

    def _load_peer_timeline_ex(self, bot_id: str) -> Dict[str, Any]:
        """只读打开另一个 Bot 的 tl_self.json，并区分「没落盘」与「读坏了」。

        返回 ``{"state": Optional[TimelineState], "kind": ok|missing|error,
        "error": Optional[str]}``。``missing`` 是合法常态，静默按未启用处理；
        ``error`` 必须向上抛给调用方，绝不伪装成「对方没拨过时间线」（F-02）。

        ⚠️ 旧包装 :meth:`_load_peer_timeline` 保持 ``Optional[state]`` 签名，
        service 的兜底路径不受影响。
        """
        import json as _json
        import sys as _sys
        from pathlib import Path
        try:
            tl = _sys.modules.get("maiknock_timeline")
            if tl is None:
                return {"state": None, "kind": "error", "error": "剧情时间线模块未就绪"}
            workspace = self._svc()._workspace()
            if workspace is None:
                return {"state": None, "kind": "error", "error": "宿主工作区定位失败"}
            from .hostinfo import bot_working_dir, read_bots_ex
            listed = read_bots_ex(Path(workspace))
            if listed.get("error"):
                return {"state": None, "kind": "error", "error": str(listed["error"])}
            entry = next(
                (b for b in (listed.get("bots") or [])
                 if str(b.get("bot_id") or "") == bot_id),
                None,
            )
            if entry is None:
                # 名单里没有这只 Bot：按「对方未登记时间线」处理，不报故障。
                return {"state": None, "kind": "missing", "error": None}
            work = bot_working_dir(Path(workspace), str(entry.get("directory") or "."))
            path = work / "data" / "plugins" / "maiknock.webui_companion" / "timelines" / "tl_self.json"
            try:
                exists = path.is_file()
            except OSError as exc:
                return {"state": None, "kind": "error", "error": str(exc)}
            if not exists:
                return {"state": None, "kind": "missing", "error": None}
            try:
                raw = _json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    return {
                        "state": None, "kind": "error",
                        "error": "剧情时间文件顶层不是对象",
                    }
                state = tl.TimelineState.from_dict(raw)
            except Exception as exc:  # noqa: BLE001
                return {"state": None, "kind": "error", "error": str(exc)}
            return {"state": state, "kind": "ok", "error": None}
        except Exception as exc:  # noqa: BLE001
            return {"state": None, "kind": "error", "error": str(exc)}

    def _load_peer_timeline(self, bot_id: str):
        """旧签名包装：读不到/读坏了都返回 None；错误由严格版记录后上抛。"""
        return self._load_peer_timeline_ex(bot_id).get("state")

    @API("shell_bootstrap", description="读取剧本聊天室的初始假数据", version="1")
    async def shell_bootstrap(self) -> Dict[str, Any]:
        """一次性拉取页面需要的全部初始假数据。"""
        return await self._svc_call("shell_bootstrap", )

    @API(
        "shell_story_now",
        description="时光机锚点：读取某个聊天流（房间/私聊）的当前剧情时间",
        # ⚠️ 版本必须保持 "1"：webui.json 的 story_now 静态声明不带版本号，
        #    宿主默认按 <名字>@1 找；提到 @2 会 E_BAD_PAYLOAD、整个插件启动失败
    #    （2026-11-30 实机踩过）。新增可选参数不构成破坏性变更，不升版本。
        version="1",
    )
    async def shell_story_now(
        self,
        room_id: str = "",
        peer_member_id: str = "",
        my_member_id: str = "",
    ) -> Dict[str, Any]:
        """时光机的「当前剧情线」锚点（2026-11-30 起按聊天流隔离）。

        ⚠️ 房间与私聊各有各的时间线账本：
        - 带 ``room_id`` ⇒ 读那个房间（虚拟群）的流；
        - 带 ``peer_member_id``(+``my_member_id``) ⇒ 读那条私聊专属流
          （会话按「我方角色」账号算，与投递侧同口径）；
        - 什么都不带（旧版页面）⇒ 认不出流，按「未启用」返回现实时间。
        时间线状态与时光机「当前剧情线」显示的**同源**，不是另存一份。
        """
        import sys as _sys
        import time as _time
        try:
            svc = self._svc()
            # plugin.py 已按文件路径加载好 timeline 模块并注册进 sys.modules
            # （见 plugin.py 顶部加载逻辑）—— 复用同一份，避免第二份状态口径。
            _tl = _sys.modules.get("maiknock_timeline")
            now = _time.time()

            async def _attach_clock_status(data: Dict[str, Any]) -> Dict[str, Any]:
                status = await svc.shell_timeline_clock_status(
                    room_id=room_id, peer_member_id=peer_member_id
                )
                if status.get("ok"):
                    data["locked"] = bool(status.get("locked"))
                    data["clock_mode"] = str(status.get("mode") or "")
                    data["story_ts"] = float(status.get("story_ts") or data.get("story_ts") or now)
                    data["story_now"] = str(status.get("story_now") or data.get("story_now") or "")
                return data

            # ★ 2026-12-04 修「时光机弹窗显示错 Bot 的剧情时间」：
            #   插件是**跨 Bot** 的：页面里选中的私聊对象才是「当前 Bot」，
            #   剧情时间必须随它走。各 Bot 独立进程、独立 tl_self.json ⇒
            #   选中别的 Bot 时，本进程的时间线/档案都不是它的权威值。
            #   直接只读打开**那个 Bot 数据目录**的 tl_self.json，现算 story_now：
            #   - 实时（跟着现实时间流动，不像档案快照会停）；
            #   - 严格绑定选中的 Bot（按 bot_id → registry 目录定位）。
            #   读不到（对方没落盘 / 目录不存在）⇒ 按「未启用」显示现实时间。
            if peer_member_id and not room_id and _tl is not None:
                target_bid = svc._bot_id_of_member(peer_member_id)
                my_bid = str(getattr(self, "_chatroom_bot_id", "") or "")
                if target_bid and my_bid and target_bid != my_bid:
                    peer_read = self._load_peer_timeline_ex(target_bid)
                    if peer_read.get("kind") == "error":
                        # ★ F-02：文件坏/权限错/registry 读失败 ≠ 对方没拨过时间线。
                        #   立即返回错误，不调用 _attach_clock_status，也不碰本地读。
                        _log.warning(
                            "[聊天室][时光机] 读对方 Bot %s 剧情时间失败：%s",
                            str(target_bid)[:8], peer_read.get("error"),
                        )
                        return {
                            "ok": False,
                            "error": "读取对方 Bot 剧情时间失败：" + str(peer_read.get("error") or ""),
                            "from_peer": True,
                        }
                    peer_state = peer_read.get("state")
                    if peer_state is not None:
                        return await _attach_clock_status({
                            "ok": True,
                            "story_now": _tl.format_story_ts(peer_state, now),
                            "story_ts": float(peer_state.story_now(now)),
                            "mode": str(getattr(peer_state, "mode", "") or ""),
                            "from_peer": True,
                        })
                    # ★ 2026-12-04 修「改 Bot2 时 Bot1 剧情时间跟着变」：
                    #   对方 Bot 还没拨过时间线（tl_self.json 不存在）⇒ 不能退回
                    #   读本进程本地时间线——本进程是「当前 Bot」，本地时间是当前
                    #   Bot 的，会串给对方显示（实测 Bot2 add 3d 后 Bot1 也显示成
                    #   三天后）。按「未启用」返回现实时间。
                    return await _attach_clock_status({
                        "ok": True,
                        "story_now": _tl.format_story_ts(_tl.TimelineState(), now),
                        "story_ts": float(now),
                        "mode": "off",
                        "from_peer": True,
                    })
            # ★ 2026-12-05 修「卧室用时光机、客厅剧情时间跟着变」：
            #   上面那段跨 Bot 只读**只管私聊**（`peer_member_id and not room_id`），
            #   群聊分支一直是 `self._load_timeline(sid)` —— 而时间线是**每只 Bot
            #   一份**（plugin.py `_timeline_key` 忽略 session_id，恒为 tl_self.json）
            #   ⇒ 不管传哪个房间，读到的永远是**宿主 Bot 那一份**。
            #   实测：卧室=雏田+小樱、客厅=井野，两边**无交集 Bot**（连坐判定只认
            #   kind=="bot"，「我的角色」不算）；三号的 maiknock 目录是空的、账本里
            #   也没有任何投给三号的 /mktl ⇒ **数据完全没被改**，纯粹是读错了账。
            #   客厅面板却显示宿主的 +9.7h（14:33），连幕日期/气泡时分也一起被污染
            #   （前端 ensureStoryOffset 走的就是这个接口）。
            #   ⇒ 群聊分支补上与私聊对等的跨 Bot 只读：宿主不在这个房间里，就去读
            #   **房间内第一只 Bot** 自己落的 tl_self.json；读不到按「未启用」返回
            #   现实时间，**绝不退回读本地**（退回又是一轮串台）。
            #   ⚠️ 多 Bot 房间按 member_ids 顺序取第一只（与加人校验
            #   `_member_timeline_mismatch` 同口径）；时光机会把房间内所有 Bot 拨到
            #   同一时刻，但各进程落盘有先后（实测差 2.77s），显示精确到秒时会看到
            #   几秒偏差 —— 这是跨进程落盘的固有误差，不是串台。
            if room_id and not str(peer_member_id or "").strip() and _tl is not None:
                try:
                    room = svc._room_by_id(str(room_id))
                except Exception as exc:  # noqa: BLE001
                    # ★ F-01：查询异常 ≠ 房间不存在。异常时绝不落到 307-315 读
                    #   本进程时间线（那正是串台根源），直接明确报错。
                    _log.warning("[聊天室][时光机] 房间 %s 查询失败：%r", str(room_id)[:16], exc)
                    return {"ok": False, "error": f"房间查询失败，无法确认房间内 Bot：{exc}"}
                if room is not None:
                    my_bid = str(getattr(self, "_chatroom_bot_id", "") or "")
                    room_bids: List[str] = []
                    for _mid in room.get("member_ids", []) or []:
                        _bid = svc._bot_id_of_member(str(_mid))
                        if _bid and _bid not in room_bids:
                            room_bids.append(_bid)
                    # 宿主就在这个房间里 ⇒ 走下面的本地读（现状不变）
                    if room_bids and my_bid and my_bid not in room_bids:
                        peer_read = self._load_peer_timeline_ex(room_bids[0])
                        if peer_read.get("kind") == "error":
                            _log.warning(
                                "[聊天室][时光机] 读房间内 Bot %s 剧情时间失败：%s",
                                str(room_bids[0])[:8], peer_read.get("error"),
                            )
                            return {
                                "ok": False,
                                "error": "读取房间内 Bot 剧情时间失败："
                                         + str(peer_read.get("error") or ""),
                                "from_peer": True,
                            }
                        peer_state = peer_read.get("state")
                        if peer_state is not None:
                            return await _attach_clock_status({
                                "ok": True,
                                "story_now": _tl.format_story_ts(peer_state, now),
                                "story_ts": float(peer_state.story_now(now)),
                                "mode": str(getattr(peer_state, "mode", "") or ""),
                                "from_peer": True,
                            })
                        # 对方 Bot 还没落盘时间线 ⇒ 按「未启用」返回现实时间，
                        # **不能**退回读本进程（那正是串台的根源）。
                        return await _attach_clock_status({
                            "ok": True,
                            "story_now": _tl.format_story_ts(_tl.TimelineState(), now),
                            "story_ts": float(now),
                            "mode": "off",
                            "from_peer": True,
                        })
            sid = svc._stream_session_id(room_id, peer_member_id, my_member_id)
            state = self._load_timeline(sid)          # type: ignore[attr-defined]
            if state is not None and _tl is not None:
                return await _attach_clock_status({
                    "ok": True,
                    "story_now": _tl.format_story_ts(state, now),
                    "story_ts": float(state.story_now(now)),
                    "mode": str(getattr(state, "mode", "") or ""),
                })
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"读剧情时间失败：{exc}"}
        # 时间线模块没就绪 ⇒ 退回现实时间当锚点（时光机仍可用）
        fallback = {
            "ok": False,
            "story_now": _time.strftime("%Y-%m-%d %H:%M:%S"),
            "story_ts": float(_time.time()),
            "mode": "",
            "error": "剧情时间线模块未就绪，暂用现实时间",
        }
        # ★ 2026-12-11 时间锁：共享时钟**独立于** tl_self.json —— 即使本进程读
        #   不到时间线状态，「注入旁白」里的只读锁状态也必须显示出来，否则锁定
        #   的 Bot 会看起来像「没锁」。时钟读不到就原样返回兜底值（与旧行为一致）。
        try:
            return await _attach_clock_status(fallback)
        except Exception:  # noqa: BLE001
            return fallback

    @API("shell_timeline_clock_status", description="读取单 Bot 或关联房间组的剧情时间锁状态", version="1")
    async def shell_timeline_clock_status(
        self, room_id: str = "", peer_member_id: str = ""
    ) -> Dict[str, Any]:
        return await self._svc_call("shell_timeline_clock_status", room_id, peer_member_id)

    @API("shell_timeline_clock_set", description="设置单 Bot 或关联房间组的剧情时间锁", version="1")
    async def shell_timeline_clock_set(
        self, locked: bool, room_id: str = "", peer_member_id: str = ""
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_timeline_clock_set", locked, room_id, peer_member_id
        )

    @API("shell_bot_timeline_status", description="读取各 Bot 的剧情时间档案（加人校验/对齐用）", version="1")
    async def shell_bot_timeline_status(self) -> Dict[str, Any]:
        return await self._svc_call("shell_bot_timeline_status", )

    @API("shell_private_timeline_consistent", description="私聊俩Bot剧情时间是否一致（秒级，禁用右侧窗用）", version="1")
    async def shell_private_timeline_consistent(
        self, peer_member_id: str = "", my_member_id: str = ""
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_private_timeline_consistent", peer_member_id, my_member_id
        )

    @API(
        "shell_bot_timeline_align",
        description="把源 Bot 的剧情时间线对齐到目标 Bot",
        version="1",
    )
    async def shell_bot_timeline_align(
        self, source_member_id: str = "", target_member_id: str = ""
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_bot_timeline_align", source_member_id, target_member_id
        )

    @API("shell_errors", description="读取最近仍在复现的上游故障摘要", version="1")
    async def shell_errors(self, limit: int = 200) -> Dict[str, Any]:
        """读取最近 15 分钟有复现的聚合故障；旧摘要由 TTL 自动清理。

        ★ 2026-12-09：**顺带带回「最近一次生图失败」的提示**（``media_notice``）——
        页面每 8 秒就有一次 ``errors`` 轮询 ⇒ 不额外加请求，页面就能把
        「生图失败」写进聊天窗口顶部通知栏（以前只有插件日志里看得见）。
        """
        svc = self._svc()
        errors = await self._svc_call("_chatroom_errors", limit=limit)
        try:
            notice = await svc.shell_media_notice()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][媒体开关] 读生图失败提示出错：%r", exc)
            notice = {"notice": None}
        try:
            drift = await svc.shell_config_drift()
        except Exception as exc:  # noqa: BLE001
            _log.warning("[聊天室][宿主配置] 读跨 Bot 脱轨状态出错：%r", exc)
            drift = {"ok": False, "fields": {}, "errors": [str(exc)]}
        return {
            "errors": errors,
            "media_notice": (notice or {}).get("notice"),
            "config_drift": drift,
        }

    @API("shell_private_threads", description="读取私聊线程列表（懒加载）", version="1")
    async def shell_private_threads(self) -> Dict[str, Any]:
        """私聊窗口的线程列表。

        ⚠️ **懒加载**：bootstrap 一次带全部线程会超过宿主 API 上限（512 KiB）。
        """
        return self._guarded("shell_private_threads", await self._svc().shell_private_threads())

    @API("shell_timeline", description="读取某个房间/私聊线程的时间线（游标分页/增量）", version="1")
    async def shell_timeline(
        self, room_id: str, limit: int = 20, before_seq: int = 0, since_seq: int = 0
    ) -> Dict[str, Any]:
        """一个房间/私聊线程的时间线（默认最近 20 幕，`before_seq` 向上翻页）。

        `since_seq` 用于轮询增量：返回 `seq >= since_seq` 的最近 30 幕（含边界幕）。
        ⚠️ **按房间懒加载 + 分页**：一次把全部正文塞进 bootstrap/响应
        会超过宿主的 API 上限（512 KiB，实测报「JSON 超过 512 KiB」）。
        """
        return self._guarded(
            "shell_timeline",
            await self._svc().shell_timeline(
                room_id, limit=limit, before_seq=before_seq, since_seq=since_seq
            ),
        )

    @API("shell_search_messages", description="在当前房间/私聊线程内搜索历史消息", version="1")
    async def shell_search_messages(
        self, room_id: str, keyword: str = "", limit: int = 50
    ) -> Dict[str, Any]:
        """按关键词搜索当前会话的历史消息（只查文本正文，不碰媒体）。"""
        return await self._svc_call("shell_search_messages", room_id, keyword, limit)

    @API("shell_bg_tick", description="后台轮询聚合：错误摘要/Bot 状态/未读/一致性/时间锁一次返回", version="1")
    async def shell_bg_tick(
        self, limit: int = 200, peer_member_id: str = "",
        my_member_id: str = "", clock_room_id: str = "",
    ) -> Dict[str, Any]:
        """后台 8 秒轮询聚合接口（P0-2）。"""
        return await self._svc_call(
            "shell_bg_tick", limit, peer_member_id, my_member_id, clock_room_id
        )

    @API("shell_downloads_dir", description="读取系统下载目录（导出保存路径默认值）", version="1")
    async def shell_downloads_dir(self) -> Dict[str, Any]:
        """给前端「保存路径」输入框填默认值。"""
        return await self._svc().shell_downloads_dir()

    # ── 替我想（2026-12-13）────────────────────────────────────────────
    @API("shell_puppet_think", description="傀儡 Bot 替我想一句台词（发起后轮询状态）", version="1")
    async def shell_puppet_think(
        self, scope: str = "", room_id: str = "", peer_member_id: str = "",
        my_member_id: str = "", intent: str = "", segment_id: str = "",
        want_image: bool = False, other_lines: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        return await self._svc().shell_puppet_think(
            scope, room_id, peer_member_id, my_member_id, intent, segment_id,
            want_image, other_lines or [],
        )

    @API("shell_puppet_think_status", description="查询替我想任务的进度与台词", version="1")
    async def shell_puppet_think_status(self, request_id: str = "") -> Dict[str, Any]:
        return await self._svc().shell_puppet_think_status(request_id)

    @API("shell_puppet_think_cancel", description="停止替我想（作废在途任务）", version="1")
    async def shell_puppet_think_cancel(self, request_id: str = "") -> Dict[str, Any]:
        return await self._svc().shell_puppet_think_cancel(request_id)

    @API("shell_export_save", description="把房间导出保存到本地下载目录（限 .md/.json）", version="1")
    async def shell_export_save(
        self, room_id: str, fmt: str = "markdown", target_dir: str = "",
        include_media: bool = True,
    ) -> Dict[str, Any]:
        """保存导出文件；路径硬约束在下载目录内，内容是后端重新生成的。"""
        return await self._svc().shell_export_save(
            room_id, fmt, target_dir, include_media
        )

    @API("shell_save_image", description="分片保存图片/语音；choose=true 时弹系统另存为窗口", version="1")
    async def shell_save_image(
        self, upload_id: str = "", index: int = 0, total: int = 1,
        chunk: str = "", target_dir: str = "", choose: bool = False
    ) -> Dict[str, Any]:
        """分片保存图片/语音；choose=true 时最后一片弹系统另存为窗口。"""
        return await self._svc().shell_save_image(upload_id, index, total, chunk, target_dir, choose)

    @API("shell_save_media_status", description="查询语音另存为窗口结果（pending/done/cancelled/failed）", version="1")
    async def shell_save_media_status(self, dialog_id: str = "") -> Dict[str, Any]:
        return self._svc().shell_save_media_status(dialog_id)

    @API("shell_export_room", description="导出房间剧情（Markdown / JSON，含已作废段）", version="1")
    async def shell_export_room(
        self, room_id: str, fmt: str = "markdown", offset: int = 0, max_chars: int = 0
    ) -> Dict[str, Any]:
        """导出房间剧情（分页预览按 offset/max_chars 取片段）。

        ⚠️ 含已作废段（否则对不上账）；⚠️ 绝不捎带 api_key。
        """
        return self._guarded(
            "shell_export_room",
            await self._svc().shell_export_room(room_id, fmt, offset, max_chars),
        )

    @API("shell_rooms", description="读取房间列表（假数据）", version="1")
    async def shell_rooms(self) -> Dict[str, Any]:
        """单独刷新房间列表用。"""
        return await self._svc_call("shell_rooms", )

    @API("shell_my_roles", description="读取我的角色列表（有序，假数据）", version="1")
    async def shell_my_roles(self) -> Dict[str, Any]:
        """「我的角色」= 我自己演的角色，全局一份、有顺序。"""
        return await self._svc_call("shell_my_roles", )

    @API("shell_add_my_role", description="新建一个我的角色并登记（假数据）", version="1")
    async def shell_add_my_role(
        self,
        display_name: str,
        avatar: str = "",
        persona_label: str = "",
    ) -> Dict[str, Any]:
        """在**上游**「我的角色」里新建一个角色。

        上游登记过的角色，下游（房间群员、剧本框的角色下拉）才选得到。
        """
        return await self._svc_call("shell_add_my_role", display_name, avatar=avatar, persona_label=persona_label)

    @API("shell_convert_bot_to_puppet", description="把麦麦 Bot 剪切进我的角色窗口（傀儡 Bot）", version="1")
    async def shell_convert_bot_to_puppet(self, member_id: str) -> Dict[str, Any]:
        """让这只 Bot 出现在「我的角色」窗口；Bot 本体不动，只翻 puppet 标记。"""
        return await self._svc_call("shell_convert_bot_to_puppet", member_id)

    @API("shell_restore_puppet_to_bot", description="把傀儡 Bot 还原回麦麦Bot窗口", version="1")
    async def shell_restore_puppet_to_bot(self, member_id: str) -> Dict[str, Any]:
        """让这只 Bot 回到「麦麦Bot」窗口；Bot 本体不动，只翻 puppet 标记。"""
        return await self._svc_call("shell_restore_puppet_to_bot", member_id)

    @API("shell_add_peer", description="新建一个私聊对象（Bot）并登记（假数据）", version="1")
    async def shell_add_peer(self, bot_id: str) -> Dict[str, Any]:
        """把宿主**受管 Bot**加进上游「私聊对象」。

        可选范围只有受管 Bot（麦麦一号 / 麦麦二号）—— 不能凭空造一个没有的 Bot。
        已经加过的会明确告诉你。
        """
        return await self._svc_call("shell_add_peer", bot_id)

    @API("shell_delete_peer", description="删掉一个私聊对象（假数据）", version="1")
    async def shell_delete_peer(self, member_id: str) -> Dict[str, Any]:
        """从「私聊对象」里删掉一个 Bot（也会从各房间的成员名单里移除）。"""
        return await self._svc_call("shell_delete_peer", member_id)

    @API("shell_reorder_my_roles", description="调整我的角色的顺序（假数据）", version="1")
    async def shell_reorder_my_roles(self, order: Optional[List[str]] = None) -> Dict[str, Any]:
        """把「我的角色」按给定顺序重排；没提到的排到后面，保持相对顺序。"""
        return await self._svc_call("shell_reorder_my_roles", order=order)

    @API("shell_reorder_rooms", description="调整房间的顺序（拖拽换位置）", version="1")
    async def shell_reorder_rooms(self, order: Optional[List[str]] = None) -> Dict[str, Any]:
        """把房间按给定 room_id 顺序重排。"""
        return await self._svc_call("shell_reorder_rooms", order=order)

    @API("shell_reorder_peers", description="调整私聊对象的顺序（拖拽换位置）", version="1")
    async def shell_reorder_peers(self, order: Optional[List[str]] = None) -> Dict[str, Any]:
        """把私聊对象按给定 member_id 顺序重排。"""
        return await self._svc_call("shell_reorder_peers", order=order)

    @API("shell_reorder_members", description="调整群员顺序（拖拽换位置）", version="1")
    async def shell_reorder_members(
        self, room_id: str = "", order: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """把某房间的群员按给定 member_id 顺序重排。"""
        return await self._svc_call("shell_reorder_members", room_id=room_id, order=order)

    @API("shell_sfx_enabled_get", description="读取插件配置窗口里的页面音效开关（默认开）", version="1")
    async def shell_sfx_enabled_get(self) -> Dict[str, Any]:
        return await self._svc_call("shell_sfx_enabled_get")

    @API("shell_bot_voice_routes", description="读取受管 Bot 名单供语音路由配置", version="1")
    async def shell_bot_voice_routes(self) -> Dict[str, Any]:
        return await self._svc_call("shell_bot_voice_routes")

    @API("shell_bot_image_routes", description="读取 Bot 名单供生图模型分流配置", version="1")
    async def shell_bot_image_routes(self) -> Dict[str, Any]:
        return await self._svc_call("shell_bot_image_routes")

    @API("shell_bot_image_prompt_save", description="保存某只 Bot 专属的生图语言/风格/多人场景开关（与快速绘图控制台解耦）", version="1")
    async def shell_bot_image_prompt_save(
        self, bot_id: str = "", prompt_language: str = "", prompt_style: str = "",
        multi_scene: bool = True,
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_bot_image_prompt_save", bot_id=bot_id,
            prompt_language=prompt_language, prompt_style=prompt_style,
            multi_scene=multi_scene,
        )

    # 人物造型窗口（2026-12-20）：五要素按 Bot 一套，跨房间 / 跨聊天流共用。
    # ⚠️ 不进 _MUTATING —— 它们只写账本自己的 bot_appearance 表，不碰房间 / 群员，
    #    不该触发「写前刷新 + 整份落盘」那条重路径。
    @API("shell_bot_appearance_get", description="读取某只 Bot 的人物造型窗口（五要素，默认空）", version="1")
    async def shell_bot_appearance_get(self, member_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_bot_appearance_get", member_id=member_id)

    @API("shell_bot_appearance_save", description="保存某只 Bot 的人物造型窗口（只影响下一次生图；keep_dynamic=True 时保留随剧情变化快照）", version="1")
    async def shell_bot_appearance_save(
        self, member_id: str = "", appearance_json: str = "", keep_dynamic: bool = False
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_bot_appearance_save",
            member_id=member_id,
            appearance_json=appearance_json,
            keep_dynamic=keep_dynamic,
        )

    @API("shell_bot_appearance_history_step", description="人物造型弹窗「上一套 / 下一套」：移动随剧情变化造型的历史下标并立刻生效", version="1")
    async def shell_bot_appearance_history_step(
        self, member_id: str = "", direction: str = ""
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_bot_appearance_history_step", member_id=member_id, direction=direction
        )

    @API("shell_bot_appearance_random", description="人物造型窗口随机按钮：从词表随机区取一个短语（身材/发型/服装，按性别与角色自己的提示词风格分流）", version="1")
    async def shell_bot_appearance_random(
        self, field: str = "", gender: str = "", prompt_style: str = ""
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_bot_appearance_random", field=field, gender=gender, prompt_style=prompt_style
        )

    # ── 衣橱（2026-12-29）：人物造型预设库（全局一份，所有角色共用） ──────
    # ⚠️ 不进 _MUTATING —— 只写账本自己的 wardrobe_outfit 表，不碰房间 / 群员。
    @API("shell_wardrobe_list", description="读取衣橱里的全部人物造型", version="1")
    async def shell_wardrobe_list(self) -> Dict[str, Any]:
        return await self._svc_call("shell_wardrobe_list")

    @API("shell_wardrobe_save", description="保存衣橱造型（outfit_id 为空=新增，否则改写；重名不保存）", version="1")
    async def shell_wardrobe_save(self, outfit_id: str = "", outfit_json: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_wardrobe_save", outfit_id=outfit_id, outfit_json=outfit_json)

    @API("shell_wardrobe_delete", description="删除衣橱里的一个造型（不影响任何角色当前造型）", version="1")
    async def shell_wardrobe_delete(self, outfit_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_wardrobe_delete", outfit_id=outfit_id)

    @API("shell_wardrobe_image_push", description="衣橱逆向区图片分片上传（单张上限 5MB，按 upload_id 拼装；不回传整串）", version="1")
    async def shell_wardrobe_image_push(
        self, upload_id: str, index: int = 0, total: int = 1, chunk: str = "",
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_wardrobe_image_push",
            upload_id=upload_id,
            index=index,
            total=total,
            chunk=chunk,
        )

    @API("shell_ref_image_push", description="造型参考图分片上传（存公账并返回 media_id；JPG/PNG/WebP，单张上限 5MB）", version="1")
    async def shell_ref_image_push(
        self, upload_id: str, index: int = 0, total: int = 1, chunk: str = "",
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_ref_image_push",
            upload_id=upload_id,
            index=index,
            total=total,
            chunk=chunk,
        )

    @API("shell_wardrobe_recommend", description="衣橱 AI 推荐：按描述和 / 或图片填出造型五项（选中已有造型=修改，未选中=新增）", version="1")
    async def shell_wardrobe_recommend(
        self, description: str = "", outfit_id: str = "", prompt_style: str = "sfw",
        gender: str = "", age: str = "", preset_name: str = "", image_upload_id: str = "",
        person_name: str = "",
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_wardrobe_recommend",
            description=description,
            outfit_id=outfit_id,
            prompt_style=prompt_style,
            gender=gender,
            age=age,
            preset_name=preset_name,
            image_upload_id=image_upload_id,
            person_name=person_name,
        )

    # ── 人格库（2026-12-29）：七要素人格预设（全局一份，所有 Bot 共用） ──────
    # ⚠️ 不进 _MUTATING —— 只写账本自己的 personality_preset 表，不碰房间 / 群员。
    @API("shell_personality_list", description="读取人格库里的全部人格", version="1")
    async def shell_personality_list(self) -> Dict[str, Any]:
        return await self._svc_call("shell_personality_list")

    @API("shell_personality_detail", description="按需读取单套人格的七要素全文", version="1")
    async def shell_personality_detail(self, preset_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_personality_detail", preset_id=preset_id)

    @API("shell_personality_save", description="保存人格库预设（preset_id 为空=新增，否则改写；重名不保存）", version="1")
    async def shell_personality_save(self, preset_id: str = "", preset_json: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_personality_save", preset_id=preset_id, preset_json=preset_json)

    @API("shell_personality_delete", description="删除人格库里的一个人格（不影响任何 Bot 当前人格）", version="1")
    async def shell_personality_delete(self, preset_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_personality_delete", preset_id=preset_id)

    @API("shell_personality_recommend", description="人格许愿池：按描述写出七要素人格（选中已有人格=修改，未选中=新增）", version="1")
    async def shell_personality_recommend(
        self, description: str = "", preset_id: str = "", prompt_style: str = "sfw",
        identity_prefix: str = "",
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "shell_personality_recommend",
            description=description,
            preset_id=preset_id,
            prompt_style=prompt_style,
            identity_prefix=identity_prefix,
        )

    # ── 每只 Bot 的当前人格（2026-12-29）：聊天室「身份与人格」页读写 ──────
    # ⚠️ 写接口不进 _MUTATING —— 它只改该 Bot 的 bot_config.toml（+ 自己同步成员显示名），
    #    不碰房间 / 群员，不需要「写前刷新 + 整份落盘」那条重路径。
    @API("shell_bot_personality_get", description="读取某只 Bot 的当前人格七要素 + 人格库全部预设", version="1")
    async def shell_bot_personality_get(self, bot_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_bot_personality_get", bot_id=bot_id)

    @API("shell_bot_personality_save", description="保存某只 Bot 的当前人格七要素（写回它的 bot_config.toml，改完即生效）", version="1")
    async def shell_bot_personality_save(self, bot_id: str = "", personality_json: str = "") -> Dict[str, Any]:
        return await self._svc_call(
            "shell_bot_personality_save", bot_id=bot_id, personality_json=personality_json
        )

    @API("shell_general_config_get", description="读取聊天室通用与语音配置", version="1")
    async def shell_general_config_get(self) -> Dict[str, Any]:
        return await self._svc_call("shell_general_config_get")

    @API("shell_general_config_save", description="保存聊天室使用页通用四个模块与语音标签页的配置（全局，所有 Bot）", version="1")
    async def shell_general_config_save(self, config_json: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_general_config_save", config_json=config_json)

    @API("shell_tts_reference_upload", description="上传本地素材音色参考录音", version="1")
    async def shell_tts_reference_upload(
        self, upload_id: str = "", name: str = "", offset: int = 0, data: str = "",
        size: int = 0, final: bool = False,
    ) -> Dict[str, Any]:
        try:
            return await self._svc_call(
                "shell_tts_reference_upload", upload_id=upload_id, name=name,
                offset=offset, data=data, size=size, final=final,
            )
        except Exception:
            _log.exception("[聊天室][TTS参考音频上传] 插件 API 执行失败")
            return {"ok": False, "error": "上传失败：插件内部处理出错，详细原因已记入插件日志。"}

    @API("shell_tts_preview", description="用当前内置 TTS 配置合成一句试听音频", version="1")
    async def shell_tts_preview(self, text: str = "你好呀，我是麦麦。今天也想用声音，和你分享一点小小的快乐。") -> Dict[str, Any]:
        return await self._svc_call("shell_tts_preview", text=text)

    @API("shell_delete_my_role", description="删除一个我的角色（假数据）", version="1")
    async def shell_delete_my_role(self, member_id: str) -> Dict[str, Any]:
        """删除一个「我的角色」。

        会同时从群员登记表、我的角色顺序表、以及**所有房间**的成员名单里移除它
        —— 不然房间里会留一个查不到人的悬空成员。
        """
        return await self._svc_call("shell_delete_my_role", member_id)

    @API("shell_voided_fold_get", description="读取「置灰幕折叠」状态（按聊天流缓存，跨重启保留）", version="1")
    async def shell_voided_fold_get(self) -> Dict[str, Any]:
        """读折叠状态：流 key -> 被折叠的段首幕 id 数组。"""
        return await self._svc_call("shell_voided_fold_get", )

    @API("shell_voided_fold_save", description="保存「置灰幕折叠」状态（按聊天流缓存）", version="1")
    async def shell_voided_fold_save(self, state_json: str = "") -> Dict[str, Any]:
        """保存折叠状态；``state_json`` = 页面序列化后的 JSON 字符串。"""
        return await self._svc_call("shell_voided_fold_save", state_json=state_json)

    @API("shell_unread_get", description="读取新消息未读计数（跨窗口切换/重启保留）", version="1")
    async def shell_unread_get(self) -> Dict[str, Any]:
        """读未读计数：{room:{room_id:n}, peer:{peer_id:n}}。"""
        return await self._svc_call("shell_unread_get", )

    @API("shell_unread_save", description="保存新消息未读计数", version="1")
    async def shell_unread_save(self, state_json: str = "") -> Dict[str, Any]:
        """保存未读计数；``state_json`` = 页面序列化后的 JSON 字符串（已废弃兼容）。"""
        return await self._svc_call("shell_unread_save", state_json=state_json)

    @API("shell_mark_read", description="上报会话已读游标（服务端未读游标）", version="1")
    async def shell_mark_read(
        self, room_id: str = "", message_id: str = "",
        scope_kind: str = "", all_rooms: bool = False,
    ) -> Dict[str, Any]:
        """推进服务端已读游标（只增不减；支持清空全部群聊）。"""
        return await self._svc_call(
            "shell_mark_read", room_id, message_id, scope_kind, all_rooms
        )

    @API("shell_proactive_config_get", description="读取「麦麦找你」聊天室私聊配置（总开关+配对白名单）", version="1")
    async def shell_proactive_config_get(self) -> Dict[str, Any]:
        """读「麦麦找你」配置：总开关 + 配对白名单（每对含频率/免打扰时段）。"""
        return await self._svc_call("shell_proactive_config_get", )

    @API("shell_proactive_config_save", description="保存「麦麦找你」聊天室私聊配置（总开关+配对白名单）", version="1")
    async def shell_proactive_config_save(self, config_json: str = "") -> Dict[str, Any]:
        """保存「麦麦找你」配置；``config_json`` = 页面序列化后的 JSON 字符串。"""
        return await self._svc_call("shell_proactive_config_save", config_json=config_json)

    @API("shell_create_room", description="新建剧本房间（假数据）", version="1")
    async def shell_create_room(self, name: str) -> Dict[str, Any]:
        """新建房间；只存在于内存，插件重载即消失。

        用户输入错误用 ``ok=False`` 返回业务结果，不抛异常——
        宿主会把异常翻译成「插件 API 执行失败」，反而看不出错在哪。
        """
        return await self._svc_call("shell_create_room", name)

    @API("shell_rename_room", description="重命名剧本房间（假数据）", version="1")
    async def shell_rename_room(self, room_id: str, name: str) -> Dict[str, Any]:
        """重命名房间；只存在于内存，插件重载即恢复。"""
        return await self._svc_call("shell_rename_room", room_id, name)

    @API("shell_add_member", description="往房间里添加一个群员（假数据）", version="1")
    async def shell_add_member(self, room_id: str, member_id: str) -> Dict[str, Any]:
        """把**上游已有**的一个角色加进房间。

        上游 = 「我的角色」+「私聊对象」。下游（房间群员）不能出现上游没有的角色 ——
        必须先在上游添加好，这里才选得到。
        """
        return await self._svc_call("shell_add_member", room_id, member_id)

    @API("shell_remove_member", description="从房间里移除一个群员（假数据）", version="1")
    async def shell_remove_member(self, room_id: str, member_id: str) -> Dict[str, Any]:
        """把一个成员移出房间（时间线上他已有的发言保留）。"""
        return await self._svc_call("shell_remove_member", room_id, member_id)

    @API(
        "shell_replace_member",
        description="替换房间里的一个群员（先删后增的封装，假数据）",
        version="1",
    )
    async def shell_replace_member(
        self, room_id: str, old_member_id: str, new_member_id: str
    ) -> Dict[str, Any]:
        """把房间里的一个成员换成另一个 —— 实现上就是「先删后增」。

        放在一个接口里做，是为了保证这步是原子的：
        中间任何一步失败都不会留下「旧人没了新人也没进来」的空档。
        新成员如果本来就在房间里（比如刚自建的），会先把它挪走再插到旧成员的位置上，
        这样「用谁顶替谁」不会因为新人已在场而做不了。
        """
        return await self._svc_call("shell_replace_member", room_id, old_member_id, new_member_id)

    @API("shell_stop_turn", description="叫停当前这一轮（页面「停止本轮」按钮）", version="1")
    async def shell_stop_turn(
        self,
        room_id: str = "",
        peer_member_id: str = "",
        my_member_id: str = "",
    ) -> Dict[str, Any]:
        """用户叫停：把在途投递标成取消 ⇒ 这一轮当场收口、后面的波次不再递。

        ⚠️ 版本保持 "1"（同 webui.json 的静态声明口径，见 shell_story_now 的说明）。
        """
        return await self._svc_call(
            "shell_stop_turn", room_id, peer_member_id, my_member_id,
        )

    @API("shell_clear_active_turn", description="清掉进行中轮次快照（状态条收尾用）", version="1")
    async def shell_clear_active_turn(self, turn_id: str = "") -> Dict[str, Any]:
        """本轮结束 / 手动停止时清掉快照，防止重载后冒出旧的「已等待」。"""
        return await self._svc_call("shell_clear_active_turn", turn_id)

    @API("shell_preview_delete_room", description="删房间前的预演：将被解散的房间与对应 Bot", version="1")
    async def shell_preview_delete_room(self, room_id: str) -> Dict[str, Any]:
        """删房间是**解散整个交集房间组**（源房间 + 所有交集连坐房间）。

        这个接口只算范围、只读不删：前端拿它渲染确认弹窗（列出房间 +
        每个房间对应的 Bot），用户确认后才调 ``shell_delete_room``。
        """
        return await self._svc_call("shell_preview_delete_room", room_id)

    @API("shell_media_prefs", description="读取各聊天流的生图 / 生语音开关", version="1")
    async def shell_media_prefs(self) -> Dict[str, Any]:
        """（聊天流 × Bot）的媒体开关状态，页面渲染用。"""
        return await self._svc_call("shell_media_prefs")

    @API(
        "shell_set_media_pref",
        description="设置某条聊天流里某个 Bot 的生图 / 生语音开关",
        version="1",
    )
    async def shell_set_media_pref(
        self, scope_id: str, bot_id: str,
        image_on: int = 0, voice_on: int = 0,
    ) -> Dict[str, Any]:
        """三挡开关 0=默认 / 1=开启 / 2=关闭；兼容旧布尔 True→1、False→0。
        开关**纯手动**：聊天室插件只记「要不要」，执行交给下游插件。"""
        return await self._svc_call(
            "shell_set_media_pref", scope_id, bot_id, image_on, voice_on
        )

    @API(
        "shell_dismiss_errors",
        description="永久忽略当前这批后台故障（按指纹，复发和刷新都不再提示）",
        version="1",
    )
    async def shell_dismiss_errors(self, report_ids_json: str = "") -> Dict[str, Any]:
        """点「忽略」后把故障指纹记进账本，之后列故障时剔除。"""
        return await self._svc_call("shell_dismiss_errors", report_ids_json)

    @API("shell_set_room_mute", description="给房间里的某只 Bot 禁言 / 解除禁言", version="1")
    async def shell_set_room_mute(
        self, room_id: str, member_id: str, muted: bool = True,
    ) -> Dict[str, Any]:
        """禁言 = **永久静默者**（只读不回）：看得见所有人说的话、记忆照常补写，
        但绝不开口。

        ⚠️ 只对**群聊房间里的 Bot**有效；「我的角色」、私聊窗口不受影响。
        开关**纯手动**，没有任何自动逻辑。
        """
        return await self._svc_call("shell_set_room_mute", room_id, member_id, muted)

    @API("shell_delete_room", description="解散一个剧本房间组（源房间 + 所有交集连坐房间）", version="1")
    async def shell_delete_room(self, room_id: str) -> Dict[str, Any]:
        """解散房间组：只删聊天流，不删记忆、不动剧情时间、不动私聊。

        波及范围 = 源房间 + 所有交集连坐房间（传递闭包，只认共有 Bot）。
        """
        return await self._svc_call("shell_delete_room", room_id)

    @API("shell_truncate_preview", description="「回到此处」预览：只读统计将作废的幕与消息数", version="1")
    async def shell_truncate_preview(self, room_id: str, cutoff_seq: int) -> Dict[str, Any]:
        """确认气泡的数字以服务端统计为准（分页后前端只加载了部分幕）。"""
        return await self._svc().shell_truncate_preview(room_id, cutoff_seq)

    @API("shell_truncate_from", description="「回到此处」：作废某段及之后，并按发言时间秘密回退剧情时间线", version="1")
    async def shell_truncate_from(
        self, room_id: str, cutoff_seq: int, story_landing: str = "",
    ) -> Dict[str, Any]:
        """把段序号 ≥ ``cutoff_seq`` 的段（连同消息行）**软作废**，并接通时光机 back。

        ⚠️ **不物理删**（FR-12）：只是 ``voided=1``，查询时过滤掉。
        ⚠️ 粒度 = **段**，明确拒绝按单条消息回滚（段内半截状态会让账目混乱）。
        ⚠️ 历史（2026-12-15 前 mock 演示模式，已删除）：那时房间可能不在账本，
        服务端返回 ok 但不做事、由前端本地作废；现行恒 real，账本正常有房间。
        ⚠️ ``story_landing``（2026-12-13）：落点口径 —— ``"prev"`` 落到**前一幕**的
        剧情时间（「抹除剧情」）；``"cutoff"``/空 = 老口径，落到**这一幕**的剧情时间
        （「剧情重放」，一个字没改）。
        """
        return await self._svc_call(
            "shell_truncate_from", room_id, cutoff_seq, story_landing
        )

    @API("shell_truncate_from_private", description="私聊「回到此处」：作废该幕及之后，并秘密回退私聊剧情时间线", version="1")
    async def shell_truncate_from_private(
        self, peer_member_id: str, my_member_id: str, cutoff_seq: int,
        story_landing: str = "",
    ) -> Dict[str, Any]:
        """私聊版「回到此处」——原来私聊只在前端内存作废，现与群聊同构落账本+回退时间线。

        ⚠️ ``story_landing``（2026-12-13）：同群聊版 —— ``"prev"`` 落到**前一幕**的
        剧情时间（「抹除剧情」）；空 = 老口径（「剧情重放」）。
        """
        return await self._svc_call(
            "shell_truncate_from_private", peer_member_id, my_member_id, cutoff_seq,
            story_landing,
        )

    @API("replay_guard_private", description="私聊「重放剧情」前置校验：这一幕有没有旁白/我的角色发言", version="1")
    async def replay_guard_private(
        self, peer_member_id: str, my_member_id: str, cutoff_seq: int,
    ) -> Dict[str, Any]:
        """前后端双校验的**后端那一层**：直接调接口也绕不过（2026-12-05 拍板）。

        返回 ``only_bot_spoke=True`` ⇒ 这一暮是「麦麦找你」触发的，前端据此走
        「先抹除记忆、再复用麦麦找你」；群聊版 ``replay_guard`` 则一律抛异常拒绝。
        """
        return await self._svc_call(
            "shell_replay_guard_private", peer_member_id, my_member_id, cutoff_seq
        )

    @API("replay_guard", description="群聊「重放剧情」前置校验：这一幕没有旁白/我的角色发言则拒绝", version="1")
    async def replay_guard(self, room_id: str, cutoff_seq: int) -> Dict[str, Any]:
        """群聊版：这一幕只有 Bot 发言 ⇒ **拒绝并抛异常**（群聊没有可复用的触发源）。"""
        return await self._svc_call("shell_replay_guard", room_id, cutoff_seq)

    @API("shell_submit_narrator_private", description="私聊时光机：把剧情旁白投进私聊聊天流", version="1")
    async def shell_submit_narrator_private(
        self, peer_member_id: str, my_member_id: str = "", lines: Optional[List[str]] = None,
        number: int = 0, unit: str = "", anchor_ts: float = 0.0, direction: str = "forward",
        images: Optional[List[str]] = None,
        trigger_proactive: bool = False,
    ) -> Dict[str, Any]:
        """私聊时光机。

        ⚠️ ``images``（2026-12-05）：**旁白带图通道仅预留参数，先不开发**。
        「时光机的发送图片功能」尚未实现——参数收下但**不接线**（不会真的把图
        投给 Bot）。等该功能上线后再打通到 ``_real_submit_narrator_private``。
        ⚠️ ``trigger_proactive``（2026-12-05）：「重放剧情」遇到「这一幕只有 Bot
        发言」时用 —— 复用「麦麦找你」手动路径（不设冷却、不受免打扰/每日上限
        限制）让 Bot 重新开口，不投任何剧情原文。
        """
        return await self._svc_call(
            "shell_submit_narrator_private", peer_member_id, my_member_id,
            lines or [], number, unit, anchor_ts, direction,
            images or [], trigger_proactive,
        )

    @API("shell_submit_narrator", description="时光机「生成剧情」：把剧情事件做成旁白投进虚拟群", version="1")
    async def shell_submit_narrator(
        self, room_id: str, lines: Optional[List[str]] = None, number: int = 0,
        unit: str = "", anchor_ts: float = 0.0, direction: str = "forward",
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """生成一段旁白（固定身份「剧情旁白」）并投进虚拟群。

        ⚠️ 时间单位只变成「三天后」这类**相对表述**，**绝不写绝对日期**（R6-18）。
        ⚠️ 旁白**占一个普通段位**，可被「回到此处」截断（FR-17）。
        ⚠️ ``images``（2026-12-05）：**旁白带图通道仅预留参数，先不开发**。
        「时光机的发送图片功能」尚未实现——参数收下但**不接线**。
        """
        return await self._svc_call(
            "shell_submit_narrator", room_id, lines or [], number, unit,
            anchor_ts, direction, images or [],
        )

    @API(
        "shell_narrator_optimize",
        description="注入旁白「优化旁白」：用宿主辅助 LLM 按模板润色旁白文本（不写账本）",
        version="1",
    )
    async def shell_narrator_optimize(
        self,
        text: str = "",
        style: str = "sfw",
        number: int = 0,
        unit: str = "",
        direction: str = "forward",
        recent: Optional[List[str]] = None,
        characters: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """按旁白模板优化用户写的剧情旁白（SFW / NSFW 两套模板）。

        只做文本改写，不投递旁白、不改剧情时间、不写账本。
        ``characters`` = 当前聊天流的角色名单（名字+身份），供模板约束用角色名。
        """
        return await self._svc_call(
            "shell_narrator_optimize", text, style, number, unit, direction,
            recent or [], characters or [],
        )

    @API(
        "shell_role_line_optimize",
        description="纯我的角色「替我想」：按模板起草/润色一句台词（不写账本）",
        version="1",
    )
    async def shell_role_line_optimize(
        self,
        text: str = "",
        role_name: str = "",
        persona_label: str = "",
        style: str = "sfw",
        scope: str = "",
        recent: Optional[List[str]] = None,
        characters: Optional[List[str]] = None,
        other_lines: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """纯我的角色的精简版「替我想」：走辅助 LLM + 模板，结果回填输入框。"""
        return await self._svc_call(
            "shell_role_line_optimize", text, role_name, persona_label,
            style, scope, recent or [], characters or [], other_lines or [],
        )

    @API(
        "shell_llm_job_start",
        description="发起后台 LLM 润色任务，立刻返回 job_id（避开宿主 10 秒超时）",
        version="1",
    )
    async def shell_llm_job_start(self, kind: str = "", payload: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_llm_job_start", kind, payload)

    @API(
        "shell_llm_job_status",
        description="查询后台 LLM 润色任务的状态与结果",
        version="1",
    )
    async def shell_llm_job_status(self, job_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_llm_job_status", job_id)

    @API(
        "shell_llm_job_cancel",
        description="取消后台 LLM 润色任务（已结束的任务幂等返回 cancelled=false）",
        version="1",
    )
    async def shell_llm_job_cancel(self, job_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_llm_job_cancel", job_id)

    @API(
        "shell_update_member",
        description="改群员的名字 / 头像（只限我方角色，假数据）",
        version="1",
    )
    async def shell_update_member(
        self,
        member_id: str,
        display_name: str = "",
        avatar: str = "",
        room_id: str = "",
    ) -> Dict[str, Any]:
        """改群员的名字和头像。

        **只允许改我方角色（user_role）** —— Bot 群员的显示名和头像来自它自己的配置
        （见 ``_load_bot_profile`` 的接口约定），在这里改会和配置打架。

        ``room_id`` 可以不给：给了就额外要求这个角色在那个房间里；
        不给（「我的角色」面板走这条）就只改角色本身。
        """
        return await self._svc_call("shell_update_member", member_id, display_name=display_name, avatar=avatar, room_id=room_id)

    @API(
        "shell_create_member",
        description="新建一个群员并加进房间（假数据）",
        version="1",
    )
    async def shell_create_member(
        self,
        room_id: str = "",
        display_name: str = "",
        kind: str = "user_role",
        avatar: str = "",
        persona_label: str = "",
    ) -> Dict[str, Any]:
        """自建一个群员。

        ``room_id`` 可以不给：
        * 给了 → 同时加进那个房间（群员面板的「新建并加入」走这条）；
        * 不给 → 只建出来，**我方角色**会进「我的角色」名单（私聊面板的「新增」走这条）。
        """
        return await self._svc_call("shell_create_member", room_id=room_id, display_name=display_name, kind=kind, avatar=avatar, persona_label=persona_label)

    @API(
        "shell_submit_beat",
        description="提交一幕剧本，返回本轮调度计划（假数据）",
        version="1",
    )
    async def shell_submit_beat(
        self,
        room_id: str,
        lines: Optional[List[Dict[str, Any]]] = None,
        script: str = "",
        speakers: Optional[List[str]] = None,
        auto_reply: bool = True,
    ) -> Dict[str, Any]:
        """一次提交 = 一幕。

        台词用**结构化的行**传进来（``[{"speaker_member_id": ..., "speaker": ..., "text": ...}]``），
        插件不需要、也不应该去猜「这段话是谁说的」——
        角色要么是页面选好的 member_id，要么是能被房间成员名唯一匹配上的名字。
        ``script``（纯文本 ``角色：台词``）保留为兼容入口，解析后走同一条路。

        返回的内容包括：解析后的台词、本轮的调度策略（显式点名 / 默认随机）、
        seed、每个 Bot 的等待秒数与它要产出的消息行。
        **真实的递话与收话不在本阶段范围**，这里只是把「未来会发生什么」
        提前算好交给页面按节奏演出来。
        """
        return await self._svc_call("shell_submit_beat", room_id, lines=lines, script=script, speakers=speakers, auto_reply=auto_reply)

    @API(
        "shell_submit_private",
        description="提交一句私聊剧本，返回对方的假回复计划（假数据）",
        version="1",
    )
    async def shell_submit_private(
        self,
        peer_member_id: str,
        lines: Optional[List[Dict[str, Any]]] = None,
        script: str = "",
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """私聊窗口的「发送」。

        和群聊一样收**结构化的行**；区别是：私聊没有「房间」，
        只有「和谁私聊」——对方固定是 ``peer_member_id`` 那个 Bot，
        没有多点名、没有随机顺序这回事。

        线程按「对方 × 我方角色」找：先认出发言人（我方角色），
        再找 (对方, 发言人) 那一对；找不到就用预置里同对方的线程当模板（内容留空）。

        返回的形状和群聊的调度计划一致（顺序 / 等待秒数 / 消息行），
        页面那边用同一套演法。

        ⚠️ ``images``（2026-11-29 用户发图）：``shell_push_media`` 分片上传
        认领出来的 upload_id 列表（顺序 = 图1..图N）。
        """
        return await self._svc_call("shell_submit_private", peer_member_id, lines=lines, script=script, images=images)

    @API(
        "shell_push_media",
        description="用户发图的分片上传（按 upload_id 拼装；不回传整串）",
        version="1",
    )
    async def shell_push_media(
        self,
        upload_id: str,
        index: int = 0,
        total: int = 1,
        chunk: str = "",
    ) -> Dict[str, Any]:
        """用户发图的**分片上传**（2026-11-29）。

        前端把图片 data URI 按 240K 字符切片逐条推过来（单条 JSON 超 512 KiB
        会被宿主桥丢掉），这里按 ``upload_id`` 拼装进暂存；``submit_private``
        的 ``images`` 参数认领（消费）。响应只报进度，不回传整串。
        """
        return await self._svc_call(
            "shell_push_media", upload_id=upload_id, index=index, total=total, chunk=chunk
        )

    @API(
        "shell_voice",
        description="按需取一条消息的语音音频（点播放时才调，不进 bootstrap）",
        version="1",
    )
    async def shell_voice(self, voice_id: str) -> Dict[str, Any]:
        """取语音 data URI（2026-11-28）。

        ⚠️ 音频本体存 voice_blob 表、timeline 只带 voice_id ⇒ 页面点播放时才调这里，
        再大的语音也不会撑爆 bootstrap（512 KiB 上限）。
        ⚠️ 大语音（2026-11-29）：本响应自身也受 512 KiB 单条 JSON 上限约束 ⇒
        超阈值只回 ``ref`` + 分片数，前端用 shell_media_chunk 按片取拼回。
        """
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None:
            return {"ok": False, "error": "账本未开"}
        try:
            data_uri = await ledger.run(ledger.get_voice, voice_id)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        if not data_uri:
            return {"ok": False, "error": "没有这条语音"}
        if is_inline(data_uri):
            return {"ok": True, "data_uri": data_uri}
        return {
            "ok": True,
            **pack_media(data_uri, f"voice:{voice_id}"),
        }

    @API(
        "shell_media_chunk",
        description="大媒体分片取用（大图/大语音），每片独立落在宿主 512 KiB JSON 预算内",
        version="1",
    )
    async def shell_media_chunk(self, media_id: str, index: int = 0) -> Dict[str, Any]:
        """按片取一份大媒体（2026-11-29）。

        媒体 ID 见 mediaref.parse_media_id；返回单片 base64 切片（整串 data URI
        的一个窗口），前端拼回原串。纯读。
        """
        return await self._svc_call("shell_media_chunk", media_id, index=index)

    @API(
        "shell_bot_status",
        description="页面轮询用的轻量 Bot 可用性快照（含四态，用于禁用不可用 Bot 的窗口）",
        version="1",
    )
    async def shell_bot_status(self) -> Dict[str, Any]:
        """返回每个受管 Bot 的状态 / available（页面 8 秒轮询一次，自动解禁）。"""
        return await self._svc_call("shell_bot_status")

    @API(
        "shell_cleanup_preview",
        description="按 Bot 清理数据的只读预检：展示将删什么，不写任何数据",
        version="1",
    )
    async def shell_cleanup_preview(self, member_id: str) -> Dict[str, Any]:
        """预检某个 Bot 在聊天室里的数据分布（只读）。"""
        return await self._svc_call("shell_cleanup_preview", member_id)

    @API(
        "shell_cleanup_bot",
        description="启动按 Bot 清理的后台任务（需 confirm=true），返回 task_id",
        version="1",
    )
    async def shell_cleanup_bot(self, member_id: str, confirm: bool = False) -> Dict[str, Any]:
        """启动清理任务；宿主 10 秒超时内只返回 task_id，进度靠状态轮询。"""
        return await self._svc_call("shell_cleanup_bot", member_id, confirm=confirm)

    @API(
        "shell_cleanup_status",
        description="轮询按 Bot 清理任务的进度与最终报告",
        version="1",
    )
    async def shell_cleanup_status(self, task_id: str = "") -> Dict[str, Any]:
        """查清理任务状态；task_id 为空列出最近任务摘要。"""
        return await self._svc_call("shell_cleanup_status", task_id)

    # ── 内置生图（2026-12-20 合并自画图插件，图片标签页 + 聊天室生图）────

    @API("img_load", description="读取内置生图的模型配置（模型/默认模型/解密模型）", version="1")
    async def img_load(self) -> Dict[str, Any]:
        return await self._svc_call("img_load")

    @API("shell_img_role_sources", description="控制台快速绘图角色栏的造型来源（衣橱造型 + 各 Bot 随剧情变化的私人造型）", version="1")
    async def shell_img_role_sources(self) -> Dict[str, Any]:
        return await self._svc_call("shell_img_role_sources")

    @API("shell_img_model_caps", description="查询某生图模型的工作流能力：是否支持参考图（图生图）输入", version="1")
    async def shell_img_model_caps(self, model_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("shell_img_model_caps", model_id=model_id)

    @API("img_workflow_files", description="列出内置生图可用的工作流 JSON 文件", version="1")
    async def img_workflow_files(self) -> Dict[str, Any]:
        return await self._svc_call("img_workflow_files")

    @API("img_random_prompt", description="控制台随机生成提示词（词表随机 + 辅助 LLM 润色，人物五要素）", version="1")
    async def img_random_prompt(
        self, gender: str = "", age: str = "", prompt_style: str = "sfw", prompt_language: str = "zh"
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "img_random_prompt", gender=gender, age=age,
            prompt_style=prompt_style, prompt_language=prompt_language,
        )

    @API("img_optimize_prompt", description="控制台提示词优化：把输入框里的提示词交给辅助 LLM 润色（不生图；带参考图时多模态看图）", version="1")
    async def img_optimize_prompt(
        self, prompt: str = "", prompt_language: str = "en", prompt_style: str = "sfw",
        prompt_gender: str = "", prompt_age: str = "", model_id: str = "",
        characters: str = "", reference_uploads: str = "",
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "img_optimize_prompt", prompt=prompt, prompt_language=prompt_language,
            prompt_style=prompt_style, prompt_gender=prompt_gender,
            prompt_age=prompt_age, model_id=model_id, characters=characters,
            reference_uploads=reference_uploads,
        )

    @API("img_save", description="保存图片标签页的模型配置（revision 乐观锁）", version="1")
    async def img_save(self, payload: str, revision: str) -> Dict[str, Any]:
        return await self._svc_call("img_save", payload, revision)

    @API("img_upload_workflow", description="上传工作流 JSON 到内置生图目录", version="1")
    async def img_upload_workflow(self, filename: str, content_b64: str) -> Dict[str, Any]:
        return await self._svc_call("img_upload_workflow", filename, content_b64)

    @API("img_trial_start", description="启动内置生图的试画任务", version="1")
    async def img_trial_start(
        self, payload: str = "", request_id: str = "", characters: str = "",
        reference_uploads: str = "", from_chat: bool = False,
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "img_trial_start", payload, request_id, characters, reference_uploads,
            from_chat=from_chat,
        )

    @API("img_ref_upload_push", description="快速绘图参考图分片上传（仅内存暂存、不持久化；返回 upload_id）", version="1")
    async def img_ref_upload_push(
        self, upload_id: str = "", index: int = 0, total: int = 1, chunk: str = ""
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "img_ref_upload_push", upload_id=upload_id, index=index, total=total, chunk=chunk
        )

    @API("img_trial_status", description="查询内置生图试画任务状态", version="1")
    async def img_trial_status(self, job_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("img_trial_status", job_id)

    @API("img_trial_result", description="读取内置生图试画结果分片", version="1")
    async def img_trial_result(self, job_id: str, index: int) -> Dict[str, Any]:
        return await self._svc_call("img_trial_result", job_id, index)

    @API("img_trial_cancel", description="取消内置生图试画任务", version="1")
    async def img_trial_cancel(self, job_id: str) -> Dict[str, Any]:
        return await self._svc_call("img_trial_cancel", job_id)

    @API("shell_narrator_avatars", description="读取剧情旁白头像目录（实时转 data URI）", version="1")
    async def shell_narrator_avatars(self) -> Dict[str, Any]:
        return await self._svc_call("shell_narrator_avatars")

    @API("img_trial_history", description="读取内置生图的生图记录", version="1")
    async def img_trial_history(self, limit: int = 100, source_bot: str = "", source_chat: str = "", bot_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("img_trial_history", limit, source_bot, source_chat, bot_id)

    @API("img_trial_history_item", description="读取单条生图记录元数据", version="1")
    async def img_trial_history_item(self, job_id: str) -> Dict[str, Any]:
        return await self._svc_call("img_trial_history_item", job_id)

    @API("img_trial_history_find", description="按图片 SHA-256 反查所属生图记录", version="1")
    async def img_trial_history_find(self, digest: str) -> Dict[str, Any]:
        return await self._svc_call("img_trial_history_find", digest)

    @API("img_trial_history_result", description="读取生图记录图片分片", version="1")
    async def img_trial_history_result(self, job_id: str, index: int) -> Dict[str, Any]:
        return await self._svc_call("img_trial_history_result", job_id, index)

    @API("img_trial_save_image", description="把生图记录图片另存（choose=true 时弹系统保存窗口让用户选路径）", version="1")
    async def img_trial_save_image(self, job_id: str, choose: bool = False) -> Dict[str, Any]:
        return await self._svc_call("img_trial_save_image", job_id, choose)

    @API("img_trial_save_status", description="查询系统保存窗口的结果（pending/done/cancelled/failed）", version="1")
    async def img_trial_save_status(self, dialog_id: str = "") -> Dict[str, Any]:
        return await self._svc_call("img_trial_save_status", dialog_id)

    @API("img_trial_delete_image", description="删除生图记录中的图片数据", version="1")
    async def img_trial_delete_image(self, job_id: str) -> Dict[str, Any]:
        return await self._svc_call("img_trial_delete_image", job_id)

    # 对外公开 API（供其他插件调用，能力同原画图插件的 generate_image / list_image_models）
    @API(
        "generate_image",
        description="生成图片并返回 base64，不发送到聊天流（内置生图，供其他插件调用）",
        version="1",
        public=True,
        timeout_ms=660000,
    )
    async def generate_image(
        self,
        prompt: str = "",
        model_id: str = "",
        size: str = "",
        prompt_context: str = "general",
        optimize_prompt: bool = False,
        prompt_language: str = "",
        prompt_style: str = "",
        prompt_gender: str = "",
        prompt_age: str = "",
        record_history: bool = True,
        include_image: bool = True,
    ) -> Dict[str, Any]:
        return await self._svc_call(
            "generate_image", prompt, model_id=model_id, size=size,
            prompt_context=prompt_context, optimize_prompt=optimize_prompt,
            prompt_language=prompt_language, prompt_style=prompt_style,
            prompt_gender=prompt_gender, prompt_age=prompt_age,
            record_history=record_history,
            include_image=include_image,
        )

    @API(
        "list_image_models",
        description="列出内置生图已配置的模型（id / 名称 / 工作流文件）",
        version="1",
        public=True,
    )
    async def list_image_models(self) -> Dict[str, Any]:
        return await self._svc_call("list_image_models")


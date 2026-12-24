# -*- coding: utf-8 -*-
"""麦麦聊天室 · 未读/已读游标服务方法（2026-12-24，P2-1 模块拆分 + P1-4）。

从 ``service.py`` 拆出的独立领域 mixin：``ChatroomService`` 继承本类即可获得
``shell_unread_get / shell_unread_save / shell_mark_read`` 三个接口实现。
只依赖宿主注入的 ``self._ledger()`` / ``self._alread()``，不反向 import service。
"""
from __future__ import annotations

from typing import Any, Dict


class UnreadStateMixin:
    """未读计数与已读游标（基于账本 read_state）。"""

    async def shell_unread_get(self) -> Dict[str, Any]:
        """读取新消息未读计数（2026-12-24 P1-4）：由账本 read_state 游标实时统计。

        返回形状保持 ``{room:{room_id:n}, peer:{"peer::role":n}}``，前端无感换源；
        多窗口/刷新后都以服务端游标为准，不再依赖某窗口内存与整份 JSON 覆盖。
        """
        ledger = self._ledger()  # type: ignore[attr-defined]
        if ledger is None:
            return {"ok": False, "unread": {"room": {}, "peer": {}},
                    "error": "共享账本没开，读不了未读状态"}
        try:
            overview = await self._alread(ledger.unread_overview) or {}  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "unread": {"room": {}, "peer": {}},
                    "error": f"读未读状态失败：{exc}"}
        room = overview.get("room") if isinstance(overview.get("room"), dict) else {}
        peer = overview.get("peer") if isinstance(overview.get("peer"), dict) else {}
        return {"ok": True, "unread": {"room": room, "peer": peer}}

    async def shell_unread_save(self, state_json: str = "") -> Dict[str, Any]:
        """兼容旧页面：整份未读 JSON 已废弃（改服务端游标），不再写旧 meta。"""
        return await self.shell_unread_get()

    async def shell_mark_read(
        self, room_id: str = "", message_id: str = "",
        scope_kind: str = "", all_rooms: bool = False,
    ) -> Dict[str, Any]:
        """推进已读游标（2026-12-24 P1-4）：按 message_id 精确上报，或清空全部群聊。"""
        ledger = self._ledger()  # type: ignore[attr-defined]
        if ledger is None:
            return {"ok": False, "error": "共享账本没开，存不了已读游标"}
        try:
            res = await self._alread(  # type: ignore[attr-defined]
                ledger.mark_read, room_id, message_id, scope_kind, all_rooms
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"保存已读游标失败：{exc}"}
        return res if isinstance(res, dict) else {"ok": True}

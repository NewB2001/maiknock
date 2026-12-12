# -*- coding: utf-8 -*-
"""傀儡 Bot（2026-12-12）：**被我接管的宿主 Bot** —— 她的发言权归我，她自己永远闭嘴。

**是什么**：用户把一只宿主麦麦（真 Bot）从「麦麦Bot」窗口**剪切**进「我的角色」窗口，
本体不动（还是那只 Bot，人设/声音/记忆/跨流记忆全是它自己的），只是**业务上归我管**：
房间里我只说它的话，它自己绝不冒出来接话（否则就是多嘴 —— 上一轮刚修完的那个毛病）。

**为什么单独一个模块**：判据只有「这个成员是不是傀儡」，到处都要用
（排阵层、投递层、阀门层），所以抽成纯函数放这儿，只用标准库 ⇒ 可离线单测。

⚠️ 口径统一：**puppet 优先于 kind**。
成员表里傀儡的 ``kind`` 仍然是 ``bot``（本体不变），判据一律用 ``puppet`` 标记，
不要拿 ``kind == "user_role"`` 去套（那是自建角色）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Set

__all__ = [
    "is_puppet_member",
    "puppet_member_ids",
    "puppet_bot_ids",
    "filter_out_puppets",
    "drop_ids",
    "should_abort_reply",
    "can_speak_as",
    "PLUGIN_REPLY_REQUEST_TYPES",
]


def is_puppet_member(member: Mapping[str, Any] | None) -> bool:
    """这个成员是不是「傀儡 Bot」（真 Bot，但发言权归用户）。

    ⚠️ 口径：**puppet 优先于 kind** —— 傀儡的 ``kind`` 仍是 ``bot``（本体不变），
    只有 ``puppet`` 标记能认出它。别拿 ``kind`` 反推。
    """
    if not member:
        return False
    if not bool(member.get("puppet")):
        return False
    return str(member.get("kind") or "") == "bot"


def puppet_member_ids(members: Iterable[Mapping[str, Any]]) -> Set[str]:
    """全部傀儡成员的 member_id。"""
    return {
        str(m.get("member_id") or "")
        for m in (members or [])
        if is_puppet_member(m) and str(m.get("member_id") or "")
    }


def puppet_bot_ids(members: Iterable[Mapping[str, Any]]) -> Set[str]:
    """全部傀儡成员的 bot_id（用来判「我这个 Bot 进程是不是傀儡」）。"""
    return {
        str(m.get("bot_id") or "")
        for m in (members or [])
        if is_puppet_member(m) and str(m.get("bot_id") or "")
    }


def can_speak_as(member: Mapping[str, Any] | None) -> bool:
    """这个成员能不能当「发言人」（我替她说一句）。

    ★ 2026-12-12 傀儡 Bot：**她的发言权归用户** —— 用户手动点「发送消息」，
    她就能以自己的身份开口（私聊侧、群聊侧都算）。

    口径：
    - 自建角色（``kind == "user_role"``）⇒ 能（一直都能）；
    - 傀儡 Bot（``puppet`` 标记 + ``kind == "bot"``）⇒ 能（这一条是新加的）；
    - 别的麦麦 Bot（没当傀儡）⇒ **不能** —— 那是别人的本体，
      她自己会开口，用户不用代劳（也不该代劳）。

    ⚠️ **puppet 优先于 kind**：傀儡的 ``kind`` 仍是 ``bot``（本体不变），
    别拿 ``kind == "user_role"`` 去套（那是自建角色）。
    """
    if not member:
        return False
    if str(member.get("kind") or "") == "user_role":
        return True
    return is_puppet_member(member)


def filter_out_puppets(
    items: Iterable[Mapping[str, Any]],
    puppet_ids: Set[str],
    key: str = "member_id",
) -> List[Dict[str, Any]]:
    """把傀儡成员从一份成员列表里剔掉（排阵用）。"""
    if not puppet_ids:
        return [dict(x) for x in (items or [])]
    return [
        dict(x)
        for x in (items or [])
        if str(x.get(key) or "") not in puppet_ids
    ]


def drop_ids(ids: Iterable[str], puppet_ids: Set[str]) -> List[str]:
    """把傀儡的 member_id 从一份 id 名单里剔掉（排阵层用）。

    ⚠️ **这是 service 层排阵真正调用的那个函数** —— 单测直接测它，
    不要在 service 里另写一份列表推导（两处口径漂移 = 傀儡偶尔还会被排到）。
    """
    if not puppet_ids:
        return list(ids or [])
    return [str(i) for i in (ids or []) if str(i) not in puppet_ids]


#: **插件自己触发的**回复类型 —— 傀儡必须放行。
#: ``plugin.replyer`` = 宿主 ``ctx.maisaka.reply.generate``（插件侧主动生成），
#: 也就是「替我想」走的那条 ⇒ 傀儡在这里是想**替用户想一句**，不是自己接话。
PLUGIN_REPLY_REQUEST_TYPES = ("plugin.replyer",)


def should_abort_reply(request_type: str) -> bool:
    """这次「自然回复」要不要被傀儡的「只读不回」拦掉。

    ★ 2026-12-12 用户拍板：傀儡 Bot 在用户**不点「发送消息」**的情况下
    **永远只读不回** —— 发言权归用户，她自己绝不开口。

    口径：
    - ``maisaka.replyer``（群聊 / 私聊 / 「麦麦找你」的自然回复）⇒ **拦掉**；
    - ``plugin.replyer``（插件触发的生成，比如「替我想」）⇒ **放行**；
    - 拿不到类型 ⇒ **拦掉**（宁可少说一句，也不让她多嘴）。

    ⚠️ 群聊侧本来就有两道防线（排阵剔除 + 投递层取消台词单），这里是**兜底**：
    私聊流、「麦麦找你」、以及任何绕开排阵的路径，全靠这一道。
    """
    rt = str(request_type or "").strip()
    if not rt:
        return True
    return rt not in PLUGIN_REPLY_REQUEST_TYPES

# -*- coding: utf-8 -*-
"""麦麦聊天室 · 时光机旁白（纯逻辑，可离线单测）。

**这是什么**：时光机面板「生成剧情」背后的文本拼装 —— 用户写「一行一条剧情事件」，
这里把时间单位换成**相对表述**、逐行拼成旁白正文。

**两条铁规**（02 文档 R6-18 / 06 文档）：
1. **绝不写绝对日期** —— 只写「三天后」这类相对表述。写「2026 年 3 月 1 日」会跟现实日期打架
   （现实是 11 月，剧情可能是「三个月后已是盛夏」，绝对日期说不通）。
2. **不生成精妙叙事** —— 用户写什么，旁白就说什么（「剧情写留白，Bot 补脑更自然」）。

**时间单位只影响提示语，不改变宿主时间** —— 它唯一的作用就是把「3 日」变成旁白开头的「三天后，」。

**纯逻辑模块**：只依赖标准库 ⇒ 可离线单测。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

#: 时光机时间单位 → 秒（只保留 d/h/m/s，年/月无精确长度，已删除）
_UNIT_SECONDS = {
    "日": 86400.0, "d": 86400.0,
    "时": 3600.0, "h": 3600.0,
    "分": 60.0, "m": 60.0,
    "秒": 1.0, "s": 1.0,
}

#: 单位 → 中文量词（拼进相对表述时用；`日` 说成 `天` 更自然）
_UNIT_WORD = {
    "年": "年",
    "月": "个月",
    "日": "天",
    "时": "个小时",
    "分": "分钟",
    "秒": "秒",
}

#: 报时器单位 → 中文量词（**阿拉伯数字**，跟时光机面板的「2 日 / 2 分」同口径）。
#: ⚠️ 跟 _UNIT_WORD 分开：那边「时→个小时」是拼在剧情正文里的口语，
#:    报时器要「时间来到2小时后」这种短句，「个小时」读着别扭。
_CLOCK_UNIT_WORD = {
    "日": "天", "d": "天",
    "时": "小时", "h": "小时",
    "分": "分钟", "m": "分钟",
    "秒": "秒", "s": "秒",
}

#: 数字 → 中文（只覆盖常用的小数字；超出就退回阿拉伯数字，绝不写绝对日期）
_CN_NUM = {
    1: "一", 2: "两", 3: "三", 4: "四", 5: "五",
    6: "六", 7: "七", 8: "八", 9: "九", 10: "十",
    11: "十一", 12: "十二", 15: "十五", 20: "二十", 30: "三十",
}


def _cn_num(n: int) -> str:
    """整数 → 中文（1~30 常用词，其余退回阿拉伯数字）。"""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    if n in _CN_NUM:
        return _CN_NUM[n]
    return str(n)


def relative_phrase(number: Any, unit: str) -> str:
    """生成相对时间表述（如「三天后」）。

    - 数字缺失 / ≤0 ⇒ 返回空串（用户没选时间 ⇒ 旁白不带时间前缀）
    - **只产出相对表述，绝不产出绝对日期**
    """
    try:
        amount = int(number)
    except (TypeError, ValueError):
        return ""
    if amount <= 0:
        return ""
    word = _UNIT_WORD.get(str(unit or "").strip(), str(unit or "").strip())
    if not word:
        return ""
    return f"{_cn_num(amount)}{word}后"


def build_clock_text(
    number: Any = 0,
    unit: str = "",
    direction: str = "forward",
) -> str:
    """时光机「报时器」文案：没写剧情、只选了时间时气泡显示的话。

    - 前进 2 日 ⇒ ``时间来到2天后``
    - 后退 2 分 ⇒ ``时间回到2分钟前``
    - 没选时间（数字缺失 / ≤0 / 单位不在表内）⇒ 空串（气泡维持空白）

    ★ 2026-12-04：空剧情+选时间时，这句既进页面气泡（display_texts），
       也当台词递给 Bot——群聊进投递正文（deliver_texts），私聊进 rest
       再由 apply_narrative 写进 timeline.narrative（每轮注入 + 主动开口）。
       它是相对表述、不含绝对日期（R6-18 合规），Bot 读到的是中性的时间
       陈述（带魔数前缀标为「剧情设定」），不会人称错乱。
    """
    try:
        amount = int(number)
    except (TypeError, ValueError):
        return ""
    if amount <= 0:
        return ""
    word = _CLOCK_UNIT_WORD.get(str(unit or "").strip().lower())
    if not word:
        return ""
    backward = str(direction or "forward").strip().lower() in ("back", "backward", "后退")
    return f"时间回到{amount}{word}前" if backward else f"时间来到{amount}{word}后"


def absolute_stamp(
    anchor_ts: Any,
    number: Any = 0,
    unit: str = "",
    direction: str = "forward",
) -> str:
    """页面气泡用的目标时刻文本 ``yyyy/mm/dd hh:mm``（空状态返回空串）。

    ★ 2026-12-03：**只给页面显示**，绝不进 narrative / 投递正文（R6-18）。
    - 锚点 = 时光机显示的故事时间；前进 = 锚点 + 时长，后退 = 锚点 - 时长。
    - 数字缺失 / ≤0 ⇒ 空状态 ⇒ 返回空串（气泡不带前缀）。
    """
    delta = duration_seconds(number, unit)
    if delta <= 0:
        return ""
    base = float(anchor_ts or 0.0) or time.time()
    backward = str(direction or "forward").strip().lower() in ("back", "backward", "后退")
    target = base - delta if backward else base + delta
    return time.strftime("%Y/%m/%d %H:%M", time.localtime(target))


def build_display_texts(
    lines: Optional[List[str]],
    number: Any = 0,
    unit: str = "",
    anchor_ts: Any = 0.0,
    direction: str = "forward",
) -> List[str]:
    """把剧情事件拼成**页面气泡**文本：第一条带 ``【yyyy/mm/dd hh:mm】`` 前缀。

    ★ 2026-12-03：显示专用——绝对时间只出现在账本气泡里；给 Bot 的正文
    仍用 ``build_narrator_texts``（相对表述，无绝对日期），两者不得混用。
    - 空状态（数字空 + 剧情空）⇒ 不加任何前缀；
      只选了时间、剧情空 ⇒ 返回一句报时器文案（``build_clock_text``），
      **不带绝对时间前缀** —— 它本身就是「2 天后 / 2 分钟前」这类相对表述，
      再套 ``【yyyy/mm/dd hh:mm】`` 就重复报时了（用户 2026-12-04 需求）。
    - 前进 / 后退一律同一个 ``【yyyy/mm/dd hh:mm】`` 格式。
    """
    clean = [str(line).strip() for line in (lines or []) if str(line).strip()]
    if not clean:
        clock = build_clock_text(number, unit, direction)
        return [clock] if clock else []
    stamp = absolute_stamp(anchor_ts, number, unit, direction)
    if not stamp:
        return clean
    return [f"【{stamp}】{clean[0]}"] + clean[1:]


def build_narrator_texts(
    lines: Optional[List[str]],
    number: Any = 0,
    unit: str = "",
) -> List[str]:
    """把用户的「一行一条事件」拼成旁白正文（逐条）。

    :param lines: 每行一条剧情事件（空行会被丢弃）
    :param number: 时间数字（只用来拼相对表述）
    :param unit: 时间单位
    :returns: 旁白文本列表（每条对应一段旁白消息）

    ⚠️ 若给了相对时间，就把「三天后，」**并进第一条**事件（旁白自然读作
    「三天后，<第一件事>」）；没给就不加前缀。
    ⚠️ **不改写用户正文其余部分** —— 用户写什么旁白就说什么。
    """
    clean = [str(line).strip() for line in (lines or []) if str(line).strip()]
    if not clean:
        return []
    phrase = relative_phrase(number, unit)
    # ⚠️ 用户正文若已带同样的相对表述（如自己写了「两小时后，…」），
    #    不再重复加前缀（2026-11-27 实测：时光机显示「两小时后，两小时后，…」）。
    #    用户写的正文原样保留，只是不叠加自动前缀。
    if phrase and clean and not clean[0].startswith(phrase):
        clean = [f"{phrase}，{clean[0]}"] + clean[1:]
    return clean


#: 群聊旁白账号前缀（每个房间一个固定身份 ⇒ 长期记忆互不串台）。
#: ⚠️ 前缀必须保留 ``g1_narrator`` —— plugin.py 用它识别「时光机命令」：
#:    静默回执 + 跳过 auto_bind；改了前缀会把「【MaiKnock】…」回执顶进聊天流。
NARRATOR_ROOM_ACCOUNT_PREFIX = "g1_narrator_room_"


def narrator_account_for_room(room_id: str) -> str:
    """房间 id → 该房间专属的旁白账号（群聊）。

    ⚠️ 一个房间一个固定账号：麦麦按 ``md5(平台_账号)`` 认人 ⇒
    房间之间不会互相记得对方的剧情（不串台）。账号一旦定下就别改，
    改了等于换人、又裂一张名片（02 文档「平台身份固定」铁则）。
    """
    return f"{NARRATOR_ROOM_ACCOUNT_PREFIX}{room_id}"


def narrator_display_for_room(room_name: str) -> str:
    """房间名 → 旁白显示名：``【群聊】<房间名>的旁白``。"""
    name = str(room_name or "").strip() or "未命名房间"
    return f"【群聊】{name}的旁白"


def duration_seconds(number: Any, unit: str) -> float:
    """把「数字 + 单位」换成秒。单位只认 日/时/分/秒（或 d/h/m/s）。

    年/月没有精确长度，时光机已删除这两个单位（只留 d/h/m/s）。
    非法输入返回 0（= 不选时间）。
    """
    try:
        amount = float(number)
    except (TypeError, ValueError):
        return 0.0
    factor = _UNIT_SECONDS.get(str(unit or "").strip().lower())
    return amount * factor if factor else 0.0


def build_mk_lines(
    lines: Optional[List[str]],
    anchor_ts: float,
    number: Any = 0,
    unit: str = "",
    direction: str = "forward",
) -> List[str]:
    """时光机剧情文本生成器：把剧情翻成时间线命令正文（内部使用）。

    - 选了时间（数字+单位）：
      * 前进 ⇒ 锚点（故事现在）+ 相对时长算出目标时刻，
        用 set YYYY-MM-DD HH:MM:SS <剧情>（绝对时刻写法）；
      * 后退 ⇒ 用 back <幅度><单位> <剧情>（幅度用 d/h/m/s 写法）。
    - 没选时间 ⇒ hi <剧情>（不指定时间，Bot 自由脑补当前时间）。
    - 剧情可以空 ⇒ 命令后面不带正文，Bot 自己发挥。

    ⚠️ 时间用**锚点**（时光机显示的故事时间）推算，不是真实时钟 ⇒ 回退态下也正确。
    ⚠️ 多个剧情事件 ⇒ 每条各翻一条命令（跟原来「一行一条旁白」一致）。
    """
    clean = [str(line).strip() for line in (lines or []) if str(line).strip()]
    # 剧情可以空：空着就发一条纯命令，让 Bot 自由脑补
    bodies = clean or [""]
    delta = duration_seconds(number, unit)
    prefix = ""
    if delta > 0:
        if str(direction or "forward").strip().lower() in ("back", "backward", "后退"):
            # 回退幅度写法：d/h/m/s（中文单位换算回去）
            token = str(unit or "").strip()
            zh_to_mk = {"日": "d", "时": "h", "分": "m", "秒": "s"}
            unit_mk = zh_to_mk.get(token, token.lower())
            amount_text = str(int(number)) if float(number).is_integer() else str(number)
            prefix = f"/mk back {amount_text}{unit_mk} "
        else:
            target = float(anchor_ts) + delta
            target_text = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(target))
            prefix = f"/mk set {target_text} "
    else:
        prefix = "/mk hi "
    return [f"{prefix}{body}".rstrip() for body in bodies]


def build_narrator_segment(texts: List[str], narrator: Dict[str, Any]) -> Dict[str, Any]:
    """把旁白文本列表包成一个「剧情段」形状（页面时间线要的形状）。

    ⚠️ 旁白**占一个普通段位**（kind = ``plot``），可被「回到此处」截断（FR-17）。
    """
    return {
        "kind": "plot",
        "voided": False,
        "messages": [
            {
                "speaker_member_id": narrator.get("member_id") or "narrator",
                "speaker_name": narrator.get("display_name") or "剧情旁白",
                "kind": "narrator",
                "content": text,
            }
            for text in texts
        ],
    }

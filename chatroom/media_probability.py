# -*- coding: utf-8 -*-
"""全局媒体概率与行内图片/语音开关的优先级（纯逻辑，可离线单测）。

口径（2026-12-17 用户两次补充后的最终口径）：
- 概率 = 1 ⇒ 全局开启：行内按钮全部自动开、不许关；每条回复都生成。
- 概率 = 0 ⇒ 全局禁用：行内按钮全部关、不许开；任何回复都不生成。
- 0 < 概率 < 1 ⇒ 概率是「行内按钮关闭时的基线概率」：
  * 行内按钮开 = 必定生成（100%），不受概率值影响；
  * 行内按钮关 = 按这个概率逐条抽样，仍可能生成。
- 「本幕内刚改开关、下一幕生效」的延迟状态优先于概率：本幕照旧不生成，
  概率只影响下一次回复，不能让已经跑起来的这一轮立刻改变。
"""
from __future__ import annotations

from typing import Any


def normalize_probability(raw: Any, default: float) -> float:
    """把配置值夹到 [0, 1]；坏值走默认值。"""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value != value:      # NaN
        return float(default)
    return max(0.0, min(1.0, value))


def media_mode(probability: Any, default: float) -> str:
    """把概率归到三档：``off`` / ``on`` / ``custom``。"""
    p = normalize_probability(probability, default)
    if p <= 0.0:
        return "off"
    if p >= 1.0:
        return "on"
    return "custom"


def display_state(probability: Any, row_on: bool, default: float) -> bool:
    """页面行内按钮该显示成什么（全局 0/1 强制，中间档按行内按钮显示）。"""
    p = normalize_probability(probability, default)
    if p >= 1.0:
        return True
    if p <= 0.0:
        return False
    return bool(row_on)


def effective_media_on(probability: Any, row_on: bool, roll: float, default: float) -> bool:
    """一条消息是否真的生成图片/语音。

    中间档：行内按钮开 ⇒ 必定生成；行内按钮关 ⇒ 按全局概率抽样。
    ``roll`` 是本幕固定下来的随机数 [0,1)，同一幕的多个 Hook 必须复用。
    """
    p = normalize_probability(probability, default)
    if p <= 0.0:
        return False
    if p >= 1.0:
        return True
    if bool(row_on):
        return True
    try:
        draw = float(roll)
    except (TypeError, ValueError):
        return False
    if draw != draw:
        return False
    return max(0.0, min(1.0, draw)) < p

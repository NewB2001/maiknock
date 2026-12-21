# -*- coding: utf-8 -*-
"""全局媒体概率与行内图片/语音开关的优先级（纯逻辑，可离线单测）。

口径（2026-12-22 用户拍板后的最终口径）：
- 行内按钮三挡（每条「聊天流 × Bot」各存一状态整数）：
  * ``STATE_DEFAULT = 0`` 默认（白字）：按全局概率逐条抽样；
  * ``STATE_ON     = 1`` 开启（黄字）：该 Bot 下次回复必生成，不受概率影响；
  * ``STATE_OFF    = 2`` 关闭（红字）：该 Bot 永不生成（单独禁用它的媒体功能）。
- 全局概率三档：
  * 概率 = 1 ⇒ 全局开启：所有行内按钮强制显示"开启"、锁死不许改，每条回复都生成
    （**全局优先**，覆盖单 Bot 的"关闭"挡）；
  * 概率 = 0 ⇒ 全局禁用：所有行内按钮强制显示"关闭"、锁死不许改，任何回复都不生成；
  * 0 < 概率 < 1 ⇒ 行内三挡生效：开=必生成、关=禁用、默认=按概率抽样。
- 「本幕内刚改开关、下一幕生效」的延迟状态优先于概率：本幕照旧不生成。
- 概率 0/1 时 service 会把每条流的行内状态**真写**成关/开（用户拍板：显示与账本一致，
  不做显示层伪装）；概率回到中间档后，这些被写过的挡位保持其写入值。
"""
from __future__ import annotations

from typing import Any

# 行内媒体开关三挡的账本值（stream_pref.image_on / voice_on 存这个整数）
STATE_DEFAULT = 0
STATE_ON = 1
STATE_OFF = 2
_VALID_STATES = (STATE_DEFAULT, STATE_ON, STATE_OFF)


def normalize_probability(raw: Any, default: float) -> float:
    """把配置值夹到 [0, 1]；坏值走默认值。"""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value != value:      # NaN
        return float(default)
    return max(0.0, min(1.0, value))


def normalize_state(raw: Any, default: int = STATE_DEFAULT) -> int:
    """把账本/配置里的值归一成三挡整数 0/1/2。

    兼容旧布尔：``True -> 1``（开启）、``False -> 0``（默认）。
    这样升级前存进账本的 0/1、以及测试里传的 bool，都无需迁移即可继续工作。
    """
    if raw is True:
        return STATE_ON
    if raw is False:
        return STATE_DEFAULT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return int(default)
    return value if value in _VALID_STATES else int(default)


def media_mode(probability: Any, default: float) -> str:
    """把概率归到三档：``off`` / ``on`` / ``custom``。"""
    p = normalize_probability(probability, default)
    if p <= 0.0:
        return "off"
    if p >= 1.0:
        return "on"
    return "custom"


def display_state(probability: Any, state: Any, default: float) -> int:
    """页面行内按钮该显示成哪一挡（返回 0/1/2 三态整数）。

    全局 0 ⇒ 强制"关闭"(2)；全局 1 ⇒ 强制"开启"(1)；
    中间档 ⇒ 按这条流自己存的三挡值。
    """
    p = normalize_probability(probability, default)
    if p >= 1.0:
        return STATE_ON
    if p <= 0.0:
        return STATE_OFF
    return normalize_state(state)


def effective_media_on(probability: Any, state: Any, roll: float, default: float) -> bool:
    """一条消息是否真的生成图片/语音。

    全局 1 ⇒ 必生成（覆盖单 Bot 的"关闭"挡）；全局 0 ⇒ 不生成；
    中间档：开(1) ⇒ 必生成；关(2) ⇒ 永不生成；默认(0) ⇒ 按概率抽样。
    ``roll`` 是本幕固定下来的随机数 [0,1)，同一幕的多个 Hook 必须复用。
    """
    p = normalize_probability(probability, default)
    if p >= 1.0:
        return True
    if p <= 0.0:
        return False
    st = normalize_state(state)
    if st == STATE_OFF:
        return False
    if st == STATE_ON:
        return True
    try:
        draw = float(roll)
    except (TypeError, ValueError):
        return False
    if draw != draw:
        return False
    return max(0.0, min(1.0, draw)) < p

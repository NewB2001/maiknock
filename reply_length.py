# -*- coding: utf-8 -*-
"""MaiKnock 回复格式 · 消息分段管理 —— 功能 A「回复字数配置」纯逻辑模块（无 IO、无宿主依赖，可离线单测）。

**本期只做软约束**：把字数范围写成一条中文契约，请求前注入 items 末尾，
让模型第一遍就按范围写。没有硬截断（用户拍板：字数上限是「尽量约等于」不是「死规矩」）。

字数口径（固定，不暴露给用户）【2026-11-26 用户拍板改口径】：
  - 按**全文**算，`【】`内心 / `（）`动作**也算在内**——旧口径只算台词，
    导致"合同合规、用户看着 300+ 字"（字数形同虚设的根因）；
  - 上限措辞 2026-11-26 一度升级为「硬性」+ 仲裁条款，实测把 Replyer 拖进逐字数数的
    长推理（Bot2 单次隐藏思考 2474~5547 字）；2026-12-16 改回「大致范围 + 不要验算」，
    仍保留全文口径和用户选的字数档位，只是不再逼模型为精确到字反复改稿；
  - 下限仍用「尽量」——硬性下限会逼模型硬凑字数；
  - 配置窗口是**一个中文下拉档位**（简短/适中/详细/自由），前三个档位自带一对字数范围，
    「自由」= 不注入任何字数契约（麦麦完全自由发挥）；
    档位从源头防呆——用户选不到「最大 < 最小」，代码层不做数值输入校验；
  - 字数下限为 50（2026-12-11 新增「超短」档后由 60 下调；2026-12-22 档位重定为 50 起）；
  - 手改 config.toml 写错档位名时回落默认档（简短），不崩。

幂等：注入前先删同 item_id 的旧契约 item，再追加；同一段文本处理两次结果一致。
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

#: 字数契约 item 的类型（与 style_guard / declaration 同构，UserMessageItem 最容易被模型当上下文读）
CONTRACT_ITEM_TYPE = "UserMessageItem"

#: 契约 item 的固定 id（幂等替换的判定键）——**必须与 maiknock-style-guard-contract 不同**
CONTRACT_ITEM_ID = "maiknock-reply-length-contract"

#: 自由档：不注入任何字数契约，麦麦完全自由发挥（配置窗口的第四个选项）
FREE_PRESET = "自由"

#: 档位 → 字数范围。配置窗口只有**一个**中文下拉，选项即 key（自带范围说明，一眼看懂）。
#: 档位从源头防呆：用户只能选预设组合，选不到「最大 < 最小」。
#: 2026-12-22 用户拍板重定梯度：原方案每档宽 100 字、相邻重叠 70~80 字（70%~80% 重合）
#: 是「选啥都区别不大」的根源。改成**每档宽 60 字、中点差 40 字、相邻只重叠 20 字**：
#:   超短 50~110（中点80） / 简短 90~150（中点120） / 适中 130~190（中点160） / 详细 170~230（中点200）。
#: 留 20 字重叠是缓冲——零重叠会让模型稍微跑偏就掉到隔壁档，反而更焦虑。
#: ⚠️ 档位名即配置存储值，改名必须同步 webui/index.html 下拉 + config.example.toml
#:    + plugin.py 的 Literal/enum 校验，并检查 config.toml 里存的旧名（本次存「自由」，无旧名需迁移）。
PRESETS: Dict[str, Tuple[int, int]] = {
    "超短（50~110字）": (50, 110),
    "简短（90~150字）": (90, 150),
    "适中（130~190字）": (130, 190),
    "详细（170~230字）": (170, 230),
    FREE_PRESET: None,  # type: ignore[dict-item] —— 自由档无范围，单独处理
}

#: 默认档位（用户拍板：简短）
DEFAULT_PRESET = "简短（90~150字）"

#: 兜底规整：手改 config.toml 时防御——min 恒 >= 50，max 压到 2000 内，min>max 互换
#: （2026-12-11 由 60 下调：新增「超短」档，否则 50 会被抬回 60）
MIN_FLOOR = 50
MAX_CEILING = 2000


def is_free(preset: str) -> bool:
    """档位是否为「自由」（不注入字数契约）。"""
    return str(preset) == FREE_PRESET


def limits_from_preset(preset: str) -> Tuple[int, int]:
    """档位名 → 规整后的 (min, max)。未知档位回落默认档（简短）；自由档回落默认（调用方应先查 is_free）。"""
    got = PRESETS.get(str(preset))
    if got is None:  # 自由档或未知档 —— 都回落默认范围
        got = PRESETS[DEFAULT_PRESET]
    return normalize_limits(got[0], got[1])


def normalize_limits(min_chars: int, max_chars: int) -> Tuple[int, int]:
    """把一对字数规整成可用范围（仅作手改 config.toml 时的兜底，UI 走档位不会触发）。

    规则（均幂等）：
      1. min < 50 → 抬到 50（2026-12-11 下调，适配「超短」档）；
      2. max > 2000 → 压到 2000（防天文数字）；
      3. min > max → 互换（保证文案自洽）。
    """
    lo = int(min_chars)
    hi = int(max_chars)
    lo = max(lo, MIN_FLOOR)
    hi = min(hi, MAX_CEILING)
    if lo > hi:
        lo, hi = hi, lo
    return lo, hi


def build_contract(min_chars: int, max_chars: int) -> str:
    """按规整后的范围生成**软**字数契约（全文含括号，但不逼模型逐字数数）。

    ★ 2026-12-16 提速：旧文案写「{hi} 字是硬性上限，冲突就少写一轮【】（）」，
    实测 Bot2 的 Replyer 为此产生 2474~5547 字隐藏推理（反复试写、逐字数字数），
    占掉 13~27 秒。**但不能因此把文案弱化成「大致…不要验算」**——那种自我否定的
    写法等于告诉模型「这条不用管」，字数彻底失控（2026-12-22 用户实测反馈）。

    ★ 2026-12-22 重设计：保留「不逐字数数、一次写完」的提速内核，但去掉所有
    「大致 / 不要验算 / 明显超过才」的软话，改成**明确目标 + 句数锚点**：
      - 目标写清楚（"{lo}～{hi} 字"），不再加"大致"二字削弱它；
      - 给**句数范围**——模型天然擅长控制「写几句话」，比精确数字容易得多，
        且句数一到位字数自然落在区间内（每句中文约 20～30 字）；
      - 明确「一次写完，不反复改稿」——保持 12-16 的提速效果（杜绝反复试写）；
      - 不用「硬性上限 / 仲裁」这类逼模型逐字核对的词，避免退回 13~27 秒。

    字数口径仍是**全文**（含【】（）），避免退回「只看台词」的虚标。
    """
    lo, hi = normalize_limits(min_chars, max_chars)
    # 句数锚点：中文一句约 20～30 字，按范围**中点**换算成「几句」，让模型用擅长的
    # 单位控制篇幅。按中点算才能让相邻档位拉开（超短≈4句 / 简短≈5 / 适中≈6 / 详细≈7），
    # 若按上下限算会得到「2～8句」这种宽区间，档位之间区分不开。
    # 给 ±1 句的宽松区间，避免变成新的硬约束。
    mid = (lo + hi) / 2
    # 每 19 字一句：100/120/140/160 → 5/6/7/8 句，四档拉开一档一句。
    # （用 25 字会让 140/160 都四舍五入成 6，适中与详细又撞车。）
    sentences_center = max(3, round(mid / 19))
    sentences_lo = max(2, sentences_center - 1)
    sentences_hi = sentences_center + 1
    return (
        f"这条回复全文（含【】里的内心和（）里的动作）写到 {lo}～{hi} 字，"
        f"大约 {sentences_lo}～{sentences_hi} 句话。"
        f"按这个篇幅一次写完就好，不要反复改稿、不要为了字数来回重写。"
        f"写完直接给出，不需要逐字核对。"
    )


def build_contract_item(
    contract_text: str,
    *,
    item_id: str = CONTRACT_ITEM_ID,
    timestamp: str = "",
) -> Dict[str, Any]:
    """把契约文本包装成可注入的 item（与宿主 item 协议同构，过 context_protocol 校验）。"""
    return {
        "item_type": CONTRACT_ITEM_TYPE,
        "meta": {
            "item_id": item_id,
            "logical_turn_id": None,
            "timestamp": timestamp,
        },
        "parts": [
            {"type": "text", "text": contract_text},
        ],
    }


def _is_contract_item(item: Any) -> bool:
    """按 meta.item_id 自识别字数契约 item（幂等替换的判定键）。"""
    if not isinstance(item, dict):
        return False
    meta = item.get("meta")
    return isinstance(meta, dict) and meta.get("item_id") == CONTRACT_ITEM_ID


def strip_contract(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """移除 items 里所有字数契约 item（自由档用：清残留，避免切档后旧约束还挂着）。"""
    return [it for it in items if not _is_contract_item(it)]


def inject_contract(
    items: List[Dict[str, Any]],
    contract_text: str,
    *,
    timestamp: str = "",
) -> List[Dict[str, Any]]:
    """把字数契约注入到 items 末尾；先移除已有契约 item（幂等），再追加。

    ⚠️ 与小说体的契约各自独立：两者判定键不同（item_id 不同），互不覆盖。
    """
    base = strip_contract(items)
    base.append(build_contract_item(contract_text, timestamp=timestamp))
    return base

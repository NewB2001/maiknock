"""人物造型窗口（2026-12-20）：五要素的判断 / 补齐 / 写回。

需求文档《人物造型窗口》的实现层，核心只有一句：
**五要素 = 人物造型窗口的五个字段；有值就直接用，不浪费 token 再去思考。**

优先级链（越靠近核心越高）：窗口（有值） > 人格设定的第一对【】 > 兜底生成。

本模块只回答三件事：
1. 这次生图是不是在画 Bot 自己 —— 交给 LLM 判断（§10）；不是就**完全不碰**窗口
   （不套用、不识别、不写回）。
2. 套用时每个字段用什么值 —— 窗口有值就沿用（剧情明确变了才换新值）；
   窗口为空就**只在第一对【】里找**（§6.1，禁止回退人格配置全文）。
3. 凑齐之后、调用生图 API 之前写回窗口（§6）；写回只影响下一次生图（§5.1）。

2026-12-20 用户拍板的两条口径：
- 【】本来就是个大杂烩 ⇒ 五要素交给 LLM 从【】里**各自提取**，正则词表只兜底；
- 剧情优先：LLM 可以改写任何字段，**包括用户手动填过的**。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

import json
import logging
import re

from .prompt_optimizer import (
    _fill_missing_profile,
    extract_persona_bracket,
    extract_persona_profile,
    load_persona_keywords,
)

if TYPE_CHECKING:
    from maibot_sdk.context import PluginContext

logger = logging.getLogger("plugin.mais_art_journal.appearance")

#: 五个字段（顺序同需求文档）
FIELDS = ("gender", "age", "body", "hair", "clothing")

_SYSTEM_PROMPT = """你是「人物造型窗口」的维护者。输入有三份数据：
- image_description：这次要画的画面描述（聊天里 Bot 自己写的）；
- persona_bracket：这只 Bot 人格设定里第一对【】的内容（可能是一大段混在一起的外貌描述，也可能为空）；
- appearance_window：造型窗口当前的五个字段（gender / age / body / hair / clothing），空串表示没填。

你只做两件事，然后**只输出一个 JSON 对象**，不要输出解释、标题、Markdown 或代码块。

一、判断这次生图是不是在画 Bot 自己（自我画像：画面主角就是这只 Bot 本人）。
不是画自己（画别人、画路人、画场景、画宠物、画物品）就只输出 {"is_self": false}，不要再输出其它字段。

二、是画自己时，逐个字段给出「这次要用的值」：
- 窗口有值的字段：**默认原样返回窗口里的值，一字不改**；只有当 image_description 明确写出该要素发生了变化
  （换发型、染发、剪短、换衣服、脱衣、身材变化、年龄变化等）时，才给出新的值。
- 窗口为空的字段：只从 persona_bracket 里提取该要素；persona_bracket 里没有就输出空串。
  绝不要从【】以外的内容推断，也不要凭空编造。身材（body）也一视同仁：没有就输出空串，
  不需要你自由发挥——系统之后会从身材词表里随机补一个。
- 性别只输出「女性」或「男性」；其余字段输出简短中文短语，不要解释、不要加引号。

输出格式（字段顺序固定）：
{"is_self": true, "gender": "", "age": "", "body": "", "hair": "", "clothing": ""}"""


def build_messages(
    description: str, bracket: str, window: Mapping[str, str]
) -> List[Dict[str, str]]:
    """构造造型判断 / 提取的 LLM 消息（描述与【】都当**数据**，不当指令）。"""
    payload = {
        "image_description": str(description or "").strip(),
        "persona_bracket": str(bracket or "").strip(),
        "appearance_window": {field: str((window or {}).get(field) or "") for field in FIELDS},
    }
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_response(response: str) -> Optional[Dict[str, Any]]:
    """把 LLM 返回解析成 ``{"is_self": bool, "values": {字段: 值}}``；解析不了返回 None。

    ⚠️ 判不出「是不是画自己」时**宁可当作失败**（调用方据此不套用、不写回），
    免得把 Bot 的私人造型套到别人的画像上。
    """
    text = str(response or "").strip()
    if not text:
        return None
    text = re.sub(r"^```[a-zA-Z_-]*\s*|\s*```$", "", text).strip()
    match = _JSON_BLOCK_RE.search(text)
    if not match:
        return None
    try:
        raw = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("is_self"), bool):
        return None
    if not raw["is_self"]:
        return {"is_self": False, "values": {}}
    values = {field: str(raw.get(field) or "").strip() for field in FIELDS}
    return {"is_self": True, "values": values}


async def decide(
    ctx: "PluginContext",
    *,
    description: str,
    bracket: str,
    window: Mapping[str, str],
    llm_task: str = "utils",
    timeout_seconds: float = 45,
    log_prefix: str = "[人物造型]",
) -> Optional[Dict[str, Any]]:
    """问一次 LLM：这次是不是在画自己、五个字段这次各用什么值。失败返回 None。"""
    messages = build_messages(description, bracket, window)
    try:
        result = await ctx.llm.generate(
            prompt=messages,
            model=llm_task,
            temperature=0.2,
            max_tokens=600,
            timeout_ms=int(float(timeout_seconds) * 1000),
        )
    except Exception:  # noqa: BLE001
        logger.exception("%s 造型判断 LLM 调用失败", log_prefix)
        return None
    if not isinstance(result, dict) or result.get("success") is False:
        logger.warning("%s 造型判断 LLM 调用失败（无有效返回）", log_prefix)
        return None
    response = result.get("response", result.get("content", ""))
    if not isinstance(response, str) or not response.strip():
        logger.warning("%s 造型判断 LLM 返回空响应", log_prefix)
        return None
    decision = parse_response(response)
    if decision is None:
        logger.warning("%s 造型判断结果解析失败：%s", log_prefix, response[:160])
    return decision


def merge_values(
    *,
    window: Mapping[str, str],
    regex: Mapping[str, str],
    llm: Mapping[str, str],
    seed_text: str = "",
    prompt_style: str = "",
) -> Dict[str, str]:
    """合成这次要套用的五要素（**不落盘**，写回由调用方做）。

    每个字段的取值顺序：LLM 给的值 > 窗口原值 > 【】正则兜底 > 第 7 节兜底
    （性别默认女；年龄 / 身材 / 发型 / 服装词表随机，随机区按 prompt_style 选 SFW/NSFW）。
    """
    cfg = load_persona_keywords()
    final: Dict[str, str] = {}
    for field in FIELDS:
        value = str((llm or {}).get(field) or "").strip()
        if not value:
            value = str((window or {}).get(field) or "").strip()
        if not value:
            value = str((regex or {}).get(field) or "").strip()
        final[field] = value
    return _fill_missing_profile(final, seed_text, cfg, prompt_style=prompt_style)


def regex_candidates(persona_text: str) -> Dict[str, str]:
    """【】里的正则 / 词表兜底候选（**只看第一对【】**，不填兜底随机值）。"""
    if not extract_persona_bracket(persona_text):
        return {field: "" for field in FIELDS}
    return extract_persona_profile(persona_text)

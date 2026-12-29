"""造型字段「防写反」守卫（2026-12-30）。

背景（实测事故）：
- 生图辅助 LLM（宿主 utils 任务，当前首选是 Unlid 的 deepseek-v4.1-flash-abliterated:free）
  偶尔把造型 JSON 里的 ``body``（身材）和 ``hair``（发型 / 发色）两个字段写反，例如：
    body = "深棕黑色长发，齐刘海，高位半扎马尾……"      ← 其实是头发
    hair = "身材纤细匀称，身形娇小……胸部平缓自然，贫乳……"  ← 其实是身材
- 2026-12-30 凌晨实测两条路都中过：
  * 衣橱「AI 添加造型」：尔尔1（02:40）、尔尔2（04:28）存进衣橱时 body / hair 就是反的；
  * 生图造型判断（appearance.decide）：04:07 起造型窗口被套成反的，之后每次生图
    都沿用（窗口有值原样返回），一路写回 character_appearance / character_dynamic_appearance。
- 原解析只校验「字段非空」，写反照样通过 ⇒ 越写越深，还把错误造型带进生图提示词。

本模块只做一件事：拿到五要素字典后，按关键词粗判 body / hair 是否被互换，是就换回来
并记日志。原则是**宁可不动也不乱动**：只有两边都出现「对方的特征词」且对方特征词更多时
才判定为写反；不改写任何文字内容，不做翻译、不补空。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Mapping

logger = logging.getLogger("plugin.maiknock.appearance_guard")

#: 头发特征词（只收不容易在身材描述里出现的词，避免误判）
_HAIR_CUES = (
    "长发", "短发", "中长发", "卷发", "直发", "黑发", "金发", "银发", "白发", "红发",
    "棕发", "粉发", "蓝发", "紫发", "绿发", "灰发", "茶发", "染发", "挑染", "发色",
    "发型", "刘海", "齐刘海", "斜刘海", "马尾", "双马尾", "单马尾", "高马尾", "低马尾",
    "半扎", "半扎发", "辫子", "麻花辫", "双辫", "发辫", "盘发", "发髻", "低髻", "丸子头",
    "公主头", "姬发", "发丝", "发梢", "发尾", "碎发", "呆毛", "鬓角", "鬓发", "鬓边",
    "发夹", "发带", "发饰", "发箍", "发绳", "发圈", "蝴蝶结发夹", "齐肩发", "及肩发",
    "披肩发", "披散", "垂落", "垂肩", "羊毛卷", "波浪卷", "梨花头", "波波头", "双马尾卷",
    "hair", "bangs", "ponytail", "twintail", "braid", "hairstyle",
)

#: 身材特征词
_BODY_CUES = (
    "身材", "身形", "体型", "体态", "身段", "体形", "骨架", "肩宽", "肩线", "肩颈",
    "胸部", "胸型", "胸脯", "胸围", "平胸", "贫乳", "巨乳", "丰满", "胸", "腰线", "腰肢",
    "腰腹", "细腰", "腰部", "腰", "臀", "胯", "双腿", "大腿", "小腿", "长腿", "腿部",
    "腿", "四肢", "手臂", "胳膊", "锁骨", "曲线", "比例", "修长", "高挑", "娇小", "匀称",
    "纤细", "苗条", "纤细", "微胖", "圆润", "肌肉", "皮肤", "个子", "身高",
    "body", "breast", "waist", "hips", "legs", "slim", "slender", "curvy",
)


def _count_cues(text: str, cues: tuple) -> int:
    """统计 text 里命中的特征词个数（去重：同一个词只算一次）。"""
    s = str(text or "").lower()
    if not s:
        return 0
    return sum(1 for cue in cues if cue in s)


def looks_swapped(body: Any, hair: Any) -> bool:
    """粗判 body / hair 是否写反。

    判定条件（同时满足才认为写反）：
    1. body 里出现了头发特征词，hair 里出现了身材特征词；
    2. body 里的头发特征词 ≥ 它里面的身材特征词（说明 body 更像头发）；
    3. hair 里的身材特征词 ≥ 它里面的头发特征词（说明 hair 更像身材）。
    正常造型：body 命中身材词、几乎不命中头发词；hair 命中头发词、最多带一两个
    像「齐肩 / 修饰脸颊」这种擦边词 ⇒ 条件 1 或 2 不成立，不会误判。
    """
    b = str(body or "").strip()
    h = str(hair or "").strip()
    if not b or not h:
        return False
    hair_in_body = _count_cues(b, _HAIR_CUES)
    body_in_body = _count_cues(b, _BODY_CUES)
    body_in_hair = _count_cues(h, _BODY_CUES)
    hair_in_hair = _count_cues(h, _HAIR_CUES)
    if hair_in_body <= 0 or body_in_hair <= 0:
        return False
    return hair_in_body >= body_in_body and body_in_hair >= hair_in_hair


def fix_swapped_body_hair(
    values: Dict[str, Any],
    *,
    log_prefix: str = "",
) -> bool:
    """检测到 body / hair 写反就**原地**换回来，返回是否换过（不改文字内容）。

    ``values`` 可以是五要素字典，也可以是只含部分字段的补丁字典；
    body 或 hair 缺任意一个都不判（信息不足，宁可不动）。
    """
    if not isinstance(values, dict):
        return False
    if "body" not in values or "hair" not in values:
        return False
    body = str(values.get("body") or "")
    hair = str(values.get("hair") or "")
    if not looks_swapped(body, hair):
        return False
    values["body"], values["hair"] = hair, body
    logger.warning(
        "%s 检测到造型 body/hair 写反，已自动换回（原 body=%s… / 原 hair=%s…）",
        log_prefix or "[造型防写反]",
        body[:24].replace("\n", " "), hair[:24].replace("\n", " "),
    )
    return True


def normalize_copy(
    values: Mapping[str, Any],
    *,
    log_prefix: str = "",
) -> Dict[str, str]:
    """返回一份「必要时已把 body/hair 换回」的浅拷贝（不修改入参）。"""
    out: Dict[str, str] = {str(k): str(v or "") for k, v in (values or {}).items()}
    fix_swapped_body_hair(out, log_prefix=log_prefix)
    return out

# -*- coding: utf-8 -*-
"""聊天室正文的**最小显示规整**（纯字符串、无宿主依赖、幂等）。

小说体契约是 `【】` 内心 → `（）` 动作 → 裸文本台词；下一段内心必须从行首
开始。小概率下宿主后处理（分段/合并）会把插件规整好的连续换行吞掉，变成
`……刚才那些。【地母神…】`，页面看着就是「内心紧贴上一句」。

这里只补段首换行，**不改正文一个字**；已在行首/串首的原样放行，保证幂等。
"""
from __future__ import annotations

import re

#: `(?<!^)` 挡住串首，`(?<!\n)` 挡住已在行首的 ⇒ 只动「贴在前一句后面」的 `【`
_INNER_PARAGRAPH_ANCHOR = re.compile(r"(?<!^)(?<!\n)【")


def ensure_inner_paragraph_breaks(text: str) -> str:
    """让每个 `【…】` 内心段起点落在行首（幂等）。"""
    raw = str(text or "")
    if "【" not in raw:
        return raw
    return _INNER_PARAGRAPH_ANCHOR.sub("\n【", raw)

"""生图后端共用的提示词处理规则。"""

import re


def uses_weighted_tags(api_format: str, prompt_syntax: str = "auto") -> bool:
    """提示词优化器输出的语法：ComfyUI 工作流默认按分段自然语言（natural）整理。

    2026-12-30：用户拍板改成结构化分段格式（名单行 / 每人一段 / 环境与动作），
    不再默认 tags 长串；只有显式 prompt_syntax="tags" 才走标签语法。
    """
    if prompt_syntax not in {"auto", "natural", "tags"}:
        raise ValueError(f"未知提示词语法: {prompt_syntax}")
    if prompt_syntax != "auto":
        return prompt_syntax == "tags"
    return False


def strip_prompt_weights(text: str) -> str:
    """去除强调语法，保留词语和引号内需要画出的原始文字。"""
    def strip_segment(segment: str) -> str:
        previous = ""
        while previous != segment:
            previous = segment
            segment = re.sub(r"\(([^()]*?):[+-]?(?:\d+(?:\.\d*)?|\.\d+)\)", r"\1", segment)
            segment = re.sub(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*::([^:]+)::", r"\1", segment)
            segment = re.sub(r"\{([^{}]+)\}", r"\1", segment)
        return segment

    segments = re.split(r'''("(?:\\.|[^"\\])*"|(?<!\w)'(?:\\.|[^'\\])*'(?!\w))''', text)
    return "".join(segment if index % 2 else strip_segment(segment) for index, segment in enumerate(segments))

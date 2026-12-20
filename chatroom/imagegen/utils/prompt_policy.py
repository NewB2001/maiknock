"""生图后端共用的提示词处理规则。"""

import re


def uses_weighted_tags(api_format: str, prompt_syntax: str = "auto") -> bool:
    """提示词优化器输出的语法：ComfyUI 工作流默认按标签（tags）语法整理。"""
    if prompt_syntax not in {"auto", "natural", "tags"}:
        raise ValueError(f"未知提示词语法: {prompt_syntax}")
    if prompt_syntax != "auto":
        return prompt_syntax == "tags"
    return api_format in {"comfyui"}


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

"""加载随插件分发的多语言提示词，默认使用简体中文。

支持两套模板目录（2026-12-20）：
- sfw  → prompts/templates
- nsfw → prompts/templates/NSFW
"""

from functools import lru_cache
from pathlib import Path

_STYLE_DIRS = {"sfw": "", "nsfw": "NSFW"}


@lru_cache(maxsize=16)
def load_prompt_template(name: str, language: str = "zh", style: str = "sfw") -> str:
    """模板缺失或语言不受支持时直接报错，避免悄悄使用不同规则。"""
    if name not in {"prompt_optimizer", "prompt_optimizer_roleplay"}:
        raise ValueError(f"未知提示词模板: {name}")
    if language not in {"zh", "en", "ja"}:
        raise ValueError(f"不支持的提示词语言: {language}")
    style = str(style or "sfw").strip().lower()
    if style not in _STYLE_DIRS:
        raise ValueError(f"不支持的提示词风格: {style}")
    filename = f"{name}_{language}.txt"
    root = Path(__file__).parent / "templates"
    style_dir = root / _STYLE_DIRS[style] if _STYLE_DIRS[style] else root
    path = style_dir / filename
    if name == "prompt_optimizer_roleplay" and language != "zh" and not path.exists():
        path = style_dir / "prompt_optimizer_zh.txt"
    if not path.exists() and style != "sfw":
        # NSFW 目录缺某个文件时退回 SFW 同名模板，不让生图因为少一个模板文件直接失败。
        fallback = root / filename
        if name == "prompt_optimizer_roleplay" and language != "zh" and not fallback.exists():
            fallback = root / "prompt_optimizer_zh.txt"
        path = fallback
    return path.read_text(encoding="utf-8").strip()

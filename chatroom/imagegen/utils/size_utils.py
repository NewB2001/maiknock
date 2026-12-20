"""尺寸解析与校验工具

ComfyUI 的尺寸由工作流 JSON 决定；本模块仅提供显式请求尺寸的解析与校验，
用于图生图缩放等场景，不参与辅助 LLM 选尺寸。
"""
from typing import Tuple


def parse_pixel_size(size: str, default_width: int = 1024, default_height: int = 1024) -> Tuple[int, int]:
    """解析像素尺寸字符串，支持 ``WxH`` / ``W*H`` / ``WXH``。"""
    if not size or not isinstance(size, str):
        return default_width, default_height

    size_lower = size.lower().strip()
    for separator in ['x', '*']:
        if separator in size_lower:
            try:
                parts = size_lower.split(separator)
                if len(parts) == 2:
                    width = int(parts[0].strip())
                    height = int(parts[1].strip())
                    if width > 0 and height > 0:
                        return width, height
            except (ValueError, IndexError):
                pass

    return default_width, default_height


def validate_image_size(size: str) -> bool:
    """验证图片尺寸格式是否正确（像素 / 宽高比 / 分辨率档位）。"""
    if not size or not isinstance(size, str):
        return False

    size = size.strip()

    try:
        # 纯分辨率档位：1K / 2K / 4K
        if size.upper() in ("1K", "2K", "4K"):
            return True

        # 仅分辨率：-2K / -4K
        if size.startswith('-'):
            return size[1:].strip().upper() in ['1K', '2K', '4K']

        # 宽高比-分辨率：16:9-2K / 1:1-4K
        if '-' in size and ':' in size:
            aspect_part, resolution = size.split('-', 1)
            resolution = resolution.strip().upper()
            if ':' not in aspect_part:
                return False
            aspect_parts = aspect_part.split(':', 1)
            try:
                w = int(aspect_parts[0].strip())
                h = int(aspect_parts[1].strip())
                if w <= 0 or h <= 0:
                    return False
            except ValueError:
                return False
            return resolution in ['1K', '2K', '4K']

        # 纯宽高比：16:9 / 1:1
        if ':' in size and 'x' not in size.lower():
            parts = size.split(':', 1)
            try:
                w = int(parts[0].strip())
                h = int(parts[1].strip())
                return w > 0 and h > 0
            except ValueError:
                return False

        # 像素格式：1024x1024 / 512*512
        if 'x' in size.lower() or '*' in size:
            width, height = parse_pixel_size(size, 0, 0)
            return 64 <= width <= 4096 and 64 <= height <= 4096

        return False

    except (ValueError, AttributeError):
        return False

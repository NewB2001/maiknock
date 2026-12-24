# -*- coding: utf-8 -*-
"""麦麦聊天室 · WebUI 响应体积守卫（2026-12-24，P0-1）。

**病根**：宿主 WebUI 桥单条响应硬上限 512 KiB（524,288 字节），超了直接报 502
「JSON 超过 512 KiB」。过去只有 bootstrap 有自己的 ``BOOTSTRAP_BUDGET`` 兜底，
其它接口（时间线、导出预览、线程列表等）一旦增长就可能突然某天整接口不可用。

**做法**：在返回给宿主前估算最终 JSON 的 UTF-8 字节数；超过安全预算时，返回一个
**体积很小**的显式错误对象（``ok=False`` + ``code="response_too_large"``），并带上
接口名与字节数供日志/页面提示，而不是让宿主序列化后报 502。前端 ``maibotCall``
会把该错误当作请求失败抛出，调用方保留旧数据并展示友好提示。

纯标准库实现，可离线单测。
"""
from __future__ import annotations

import json
import logging
from typing import Any

_log = logging.getLogger("plugin.maiknock.webui_companion")

#: 宿主硬上限 524,288 字节；留约 24 KiB 余量给桥接信封与转义差异。
MAX_API_RESPONSE_BYTES = 500_000

#: 被守卫拦截时返回给前端的错误码（前端据此走统一错误提示）。
RESPONSE_TOO_LARGE_CODE = "response_too_large"


def json_size_bytes(result: Any) -> int:
    """估算结果序列化成 JSON 后的 UTF-8 字节数（失败返回 0，不干扰主流程）。"""
    try:
        text = json.dumps(result, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - 无法序列化时交给宿主自己报错
        return 0
    return len(text.encode("utf-8"))


def guard_response(
    endpoint: str,
    result: Any,
    *,
    budget: int = MAX_API_RESPONSE_BYTES,
) -> Any:
    """体积超限时把结果替换为显式错误对象；未超限原样返回。"""
    size = json_size_bytes(result)
    if size <= budget:
        # 2026-12-24 P2-3：接近上限（≥80%）提前 warning，便于在下一次 502 之前发现变胖的接口。
        try:
            if int(budget) > 0 and size >= int(budget) * 80 // 100 and size > 0:
                _log.warning(
                    "[聊天室][响应守卫] %s 响应接近上限：%d / %d 字节",
                    str(endpoint or ""), int(size), int(budget),
                )
        except Exception:  # noqa: BLE001
            pass
        return result
    limit = int(budget)
    return {
        "ok": False,
        "code": RESPONSE_TOO_LARGE_CODE,
        "endpoint": str(endpoint or ""),
        "bytes": int(size),
        "budget": limit,
        "error": (
            "响应内容过大（%d 字节，超过安全上限 %d 字节），已阻止发送以免接口报 502；"
            "请使用分页查看或「保存到本地」导出。" % (size, limit)
        ),
    }

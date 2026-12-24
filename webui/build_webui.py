# -*- coding: utf-8 -*-
"""麦麦聊天室前端构建脚本（2026-12-24，P2-1）。

源码拆分：
- ``webui/src/template.html`` —— 页面骨架（含 CSS/JS 占位符）
- ``webui/src/app.css``       —— 样式
- ``webui/src/js/*.js``       —— 按顶层分区拆分的脚本（文件名前缀排序拼接）

用等字节拼接生成宿主实际加载的单文件 ``webui/index.html``（保留 CRLF）：
    py webui/build_webui.py            # 生成 index.html
    py webui/build_webui.py --check    # 只校验 index.html 是否与 src 一致
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
CSS_PH = b"/*__MAIKNOCK_CSS__*/\r\n"
JS_PH = b"/*__MAIKNOCK_JS__*/\r\n"


def render() -> bytes:
    template = (SRC / "template.html").read_bytes()
    css = (SRC / "app.css").read_bytes()
    js_files = sorted((SRC / "js").glob("*.js"))
    if not js_files:
        raise SystemExit("缺少脚本源码：webui/src/js/*.js")
    js = b"".join(p.read_bytes() for p in js_files)
    if CSS_PH not in template or JS_PH not in template:
        raise SystemExit("模板缺少占位符：请检查 webui/src/template.html")
    return template.replace(CSS_PH, css).replace(JS_PH, js)


def main(argv: list[str]) -> int:
    out = render()
    target = ROOT / "index.html"
    if "--check" in argv:
        current = target.read_bytes() if target.is_file() else b""
        if current == out:
            print("OK webui/index.html 与 src 一致")
            return 0
        print("DIFF webui/index.html 与 src 不一致（请运行 py webui/build_webui.py）")
        return 1
    target.write_bytes(out)
    print("OK 已生成 webui/index.html（%d 字节）" % len(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

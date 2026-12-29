# -*- coding: utf-8 -*-
"""麦麦聊天室前端构建脚本（2026-12-24，P2-1）。

源码拆分：
- ``webui/src/template.html`` —— 页面骨架（含 CSS/JS 占位符）
- ``webui/src/app.css``       —— 样式
- ``webui/src/js/*.js``       —— 按顶层分区拆分的脚本（文件名前缀排序拼接）
- ``chatroom/prompts/personality/templates/personality_random.toml`` —— 人格许愿池随机区词表
  （按 风格(SFW/NSFW) × 性别 × 年龄 分区；构建时注入前端，运行时纯前端，不调后端）

用等字节拼接生成宿主实际加载的单文件 ``webui/index.html``（保留 CRLF）：
    py webui/build_webui.py            # 生成 index.html
    py webui/build_webui.py --check    # 只校验 index.html 是否与 src 一致
"""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
CSS_PH = b"/*__MAIKNOCK_CSS__*/\r\n"
JS_PH = b"/*__MAIKNOCK_JS__*/\r\n"
PHRASES_PH = b"/*__PERSONALITY_RANDOM_PHRASES__*/{}"
PHRASES_TOML = (
    ROOT.parent / "chatroom" / "prompts" / "personality" / "templates" / "personality_random.toml"
)
STYLES = ("sfw", "nsfw")
GENDERS = ("female", "male")
AGES = ("child", "teen", "young", "middle", "elder")


def load_random_phrases() -> bytes:
    """读取人格许愿池随机词表（风格 × 性别 × 年龄分区），校验后转成 JS 对象字面量。

    SFW 下 10 个分区都必须有句子；NSFW 允许为空（用户自己写），空的保持 []。
    """
    if not PHRASES_TOML.is_file():
        raise SystemExit(f"缺少人格随机词表：{PHRASES_TOML}")
    try:
        data = tomllib.loads(PHRASES_TOML.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"人格随机词表解析失败：{exc}")
    out: dict[str, dict[str, dict[str, list[str]]]] = {}
    for style in STYLES:
        style_sec = data.get(style)
        if not isinstance(style_sec, dict):
            raise SystemExit(f"人格随机词表缺少 [{style}] 分区")
        out[style] = {}
        for gender in GENDERS:
            section = style_sec.get(gender)
            if not isinstance(section, dict):
                raise SystemExit(f"人格随机词表缺少 [{style}.{gender}] 分区")
            out[style][gender] = {}
            for age in AGES:
                values = section.get(age)
                if not isinstance(values, list):
                    raise SystemExit(f"人格随机词表缺少 [{style}.{gender}] 的 {age} 数组")
                items = [str(item).strip() for item in values if str(item).strip()]
                if not items and style == "sfw":
                    raise SystemExit(f"人格随机词表 [{style}.{gender}] 的 {age} 分区为空")
                out[style][gender][age] = items
    # 保持 JS 源码 CRLF；续行统一缩进 2 格
    body = json.dumps(out, ensure_ascii=False, indent=2).replace("\n", "\r\n  ")
    return body.encode("utf-8")


def render() -> bytes:
    template = (SRC / "template.html").read_bytes()
    css = (SRC / "app.css").read_bytes()
    js_files = sorted((SRC / "js").glob("*.js"))
    if not js_files:
        raise SystemExit("缺少脚本源码：webui/src/js/*.js")
    js = b"".join(p.read_bytes() for p in js_files)
    if PHRASES_PH not in js:
        raise SystemExit("脚本缺少人格随机词表占位符：请检查 webui/src/js/95-settings-voice.js")
    js = js.replace(PHRASES_PH, load_random_phrases(), 1)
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

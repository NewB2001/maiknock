#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MaiKnock 聊天室必备宿主补丁 自检脚本。

用法：
    python verify_patches.py                # 自动定位 uv 工具安装的 MaiBot
    python verify_patches.py "D:\\某处\\src\\maisaka"   # 手动指定 maisaka 目录

输出每项检查 [OK]/[缺失]/[异常]，全部通过时退出码为 0，否则为 1。
只读文件，不做任何修改。
"""
import argparse
import os
import sys
from pathlib import Path

# 让输出在各类控制台下都不炸（GBK 控制台也能显示中文）
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

PATCH_FILES = ["reply_supplement.py", "runtime.py", "mode_policy.py", "reasoning_engine.py"]
# 补丁 4 改的是 src/plugin_runtime/capabilities/data.py，不在 maisaka 目录下
PATCH4_REL = Path("plugin_runtime") / "capabilities" / "data.py"


def locate_maisaka(explicit: str) -> Path:
    if explicit:
        p = Path(explicit)
        if not p.is_dir():
            raise SystemExit(f"[异常] 指定目录不存在: {p}")
        return p
    appdata = os.environ.get("APPDATA")
    if appdata:
        cand = Path(appdata) / "uv" / "tools" / "maibot" / "Lib" / "site-packages" / "src" / "maisaka"
        if cand.is_dir():
            return cand
    raise SystemExit(
        "[异常] 未找到 maisaka 目录。请把路径作为参数传入，例如：\n"
        '  python verify_patches.py "%APPDATA%\\uv\\tools\\maibot\\Lib\\site-packages\\src\\maisaka"'
    )


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="MaiKnock 聊天室必备宿主补丁自检")
    ap.add_argument("maisaka", nargs="?", help="src/maisaka 目录路径（默认自动定位）")
    args = ap.parse_args()
    base = locate_maisaka(args.maisaka)

    missing = [f for f in PATCH_FILES if not (base / f).is_file()]
    if missing:
        print(f"[异常] 目录 {base} 下缺少文件: {', '.join(missing)} —— 这不是 MaiBot 1.4.9 的 maisaka 源码目录？")
        return 1

    print(f"检查目录: {base}\n")

    results = []  # (名称, 通过?, 说明)

    # ---- 版本 ----
    site_packages = base.parent.parent  # .../Lib/site-packages
    v149 = (site_packages / "maibot-1.4.9.dist-info").is_dir()
    if v149:
        results.append(("宿主版本 1.4.9", True, "找到 maibot-1.4.9.dist-info"))
    else:
        dists = sorted(d.name for d in site_packages.glob("maibot-*.dist-info"))
        results.append((
            "宿主版本 1.4.9", False,
            f"未找到 maibot-1.4.9.dist-info（实际: {', '.join(dists) or '无'}）。"
            "本补丁包只验证过 1.4.9，其他版本请先核对补丁文档里的锚点是否匹配",
        ))

    rs = read(base / "reply_supplement.py")

    # ---- 补丁 1 ----
    n1 = rs.count("copy_with(tool_options=None")
    results.append((
        "补丁1 剥离工具声明", n1 >= 1,
        f"`copy_with(tool_options=None` 出现 {n1} 次" + ("" if n1 >= 1 else "（reply_supplement.py）"),
    ))

    # ---- 补丁 2 ----
    n_old = rs.count('"indices": list(range')
    n_new = rs.count('"index": index')
    ok2 = (n_old == 0) and (n_new >= 2)
    results.append((
        "补丁2 资源清单同构", ok2,
        f"`indices` 列表写法残留 {n_old} 处，`index` 单值写法 {n_new} 处"
        + ("" if ok2 else "（reply_supplement.py）"),
    ))

    mp = read(base / "mode_policy.py")
    rt = read(base / "runtime.py")
    re_ = read(base / "reasoning_engine.py")

    # ---- 补丁 3 ----
    ok_mp = ("REPEATED_TOOL_REMINDER_TEXT" in mp) and ("def build_repeated_tool_reminders" in mp)
    results.append(("补丁3/提醒文本 mode_policy.py", ok_mp,
                    "REPEATED_TOOL_REMINDER_TEXT + build_repeated_tool_reminders" + ("" if ok_mp else " 缺失")))

    ok_rt = ("_last_tool_signature" in rt) and ("def _record_repeated_tool_call" in rt) \
        and ('_reset_repeated_tool_count("stop_state")' in rt)
    results.append(("补丁3/计数器 runtime.py", ok_rt,
                    "签名计数器 + stop_state 重置" + ("" if ok_rt else " 缺失")))

    ok_re = ("build_repeated_tool_reminders" in re_) and ("_record_repeated_tool_call" in re_) \
        and ("invocation.arguments" in re_)
    results.append(("补丁3/接线 reasoning_engine.py", ok_re,
                    "导入+登记调用（arguments 字段）" + ("" if ok_re else " 缺失")))

    # ---- 补丁 4：表情检索语义匹配（src/plugin_runtime/capabilities/data.py）----
    src_dir = base.parent  # .../src
    data_py = src_dir / PATCH4_REL
    if data_py.is_file():
        dp = read(data_py)
        n_sem = dp.count("match_emoji_description")
        n_fb = dp.count("get_emoji_for_emotion")
        ok4 = (n_sem >= 1) and (n_fb >= 1)
        results.append(("补丁4 表情检索语义匹配", ok4,
                        f"`match_emoji_description` {n_sem} 处，`get_emoji_for_emotion` 回退 {n_fb} 处"
                        + ("" if ok4 else "（capabilities/data.py）")))
    else:
        results.append(("补丁4 表情检索语义匹配", False,
                        f"未找到 {data_py}（非致命：这是检索质量补丁，不影响消息投递）"))

    # ---- 汇总 ----
    print(f"{'检查项':<28} 结果")
    print("-" * 60)
    all_ok = True
    for name, ok, note in results:
        mark = "[OK]" if ok else "[缺失]"
        all_ok = all_ok and ok
        print(f"{name:<26} {mark}  {note}")
    print("-" * 60)
    if all_ok:
        print("结论: 全部通过。请重启 MaiBot 使补丁生效。")
        return 0
    print("结论: 有缺失项。请对照 host_patches/patches/ 下的对应补丁文档检查。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

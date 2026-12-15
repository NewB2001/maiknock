# -*- coding: utf-8 -*-
"""把根目录插件代码同步到**所有在册 Bot 的实例副本**。

为什么需要：MaiBot 多 Bot 部署下，每个 `owned=1` 的 Bot 在
`<workspace>/bots/<bot_id>/plugins/maiknock` 有**一份独立副本**（不是链接），
宿主只加载副本。只改根目录 ⇒ Bot2/Bot3 跑的还是旧代码
（2026-12-14 实机踩坑：Bot2 停在 08:44 版本，开关/失败提示全都没生效）。

规则：
1. **以宿主 registry 为准**（`host/registry.sqlite3` 的 bots 表）——
   目录地址有时效性，用户随时会删掉重建，绝不能写死 bot_id。
   `directory="."` 的是 Bot1（宿主自己），直接用根目录，无需副本。
2. 只同步**代码/契约**，不动实例私有数据：跳过 `data/`、`config.toml`、
   `config_back/`、`backups/`、`__pycache__`、`*.bak*`、`temp_*`。
3. 覆盖前把旧文件备份成 `*.bak-<YYYYMMDD>-sync`（同一文件同一天只备份一次）。

用法：
    python tools/sync_bot_copies.py            # 只报告差异（dry-run）
    python tools/sync_bot_copies.py --apply    # 真同步
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
from datetime import datetime

WORKSPACE = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
SRC = os.path.join(WORKSPACE, "plugins", "maiknock")
REGISTRY = os.path.join(WORKSPACE, "host", "registry.sqlite3")

SKIP_DIRS = {
    "backups", "__pycache__", ".git", ".idea", ".playwright-mcp",
    ".publish", ".codebuddy", ".venv", "node_modules", "data", "config_back",
}
SKIP_FILES = {"config.toml"}
SKIP_SUFFIX = (".pyc", ".pyo")


def _skip(name: str) -> bool:
    if name in SKIP_FILES:
        return True
    if name.endswith(SKIP_SUFFIX):
        return True
    if ".bak" in name:
        return True
    return name.startswith("temp_")


def _md5(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.md5(fh.read()).hexdigest()


def _walk(base: str):
    out = {}
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if _skip(fn):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, base).replace("\\", "/")
            out[rel] = full
    return out


def registered_bots():
    """从宿主 registry 读在册 Bot（directory != "." 的才有独立副本）。"""
    if not os.path.isfile(REGISTRY):
        print("!! 找不到宿主 registry：%s" % REGISTRY)
        return []
    conn = sqlite3.connect("file:%s?mode=ro" % REGISTRY, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT bot_id, name, directory, desired_state FROM bots"
        )]
    finally:
        conn.close()
    out = []
    for row in rows:
        directory = str(row.get("directory") or ".").strip()
        if directory in ("", "."):
            continue
        out.append(row)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="真同步（默认只报告）")
    args = parser.parse_args()

    if not os.path.isdir(SRC):
        print("!! 源目录不存在：%s" % SRC)
        return 2

    src_files = _walk(SRC)
    bots = registered_bots()
    print("源（根目录 = Bot1）：%d 个文件" % len(src_files))
    if not bots:
        print("registry 里没有其它在册 Bot —— 无需同步")
        return 0

    stamp = datetime.now().strftime("%Y%m%d")
    total_changed = 0
    for bot in bots:
        dest = os.path.join(WORKSPACE, str(bot["directory"]), "plugins", "maiknock")
        label = "%s（%s）" % (bot.get("name") or "?", str(bot["bot_id"])[:8])
        if not os.path.isdir(dest):
            print("\n=== %s：副本目录不存在，跳过\n    %s" % (label, dest))
            continue
        dest_files = _walk(dest)
        changed, added = [], []
        for rel, src_full in src_files.items():
            dst_full = os.path.join(dest, rel.replace("/", os.sep))
            if rel not in dest_files:
                added.append(rel)
            elif _md5(src_full) != _md5(dst_full):
                changed.append(rel)
        print("\n=== %s" % label)
        print("    需更新 %d 个，新增 %d 个" % (len(changed), len(added)))
        for rel in changed:
            print("      ~ %s" % rel)
        for rel in added:
            print("      + %s" % rel)
        if not (changed or added):
            print("    已同步")
            continue
        if not args.apply:
            continue
        for rel in changed:
            dst_full = os.path.join(dest, rel.replace("/", os.sep))
            bak = "%s.bak-%s-sync" % (dst_full, stamp)
            if not os.path.exists(bak):
                shutil.copy2(dst_full, bak)
            shutil.copy2(os.path.join(SRC, rel.replace("/", os.sep)), dst_full)
        for rel in added:
            dst_full = os.path.join(dest, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(dst_full), exist_ok=True)
            shutil.copy2(os.path.join(SRC, rel.replace("/", os.sep)), dst_full)
        total_changed += len(changed) + len(added)
        print("    已同步 %d 个文件" % (len(changed) + len(added)))

    if not args.apply and total_changed == 0:
        print("\n（dry-run）如确认无误，加 --apply 真正写入")
    return 0


if __name__ == "__main__":
    sys.exit(main())

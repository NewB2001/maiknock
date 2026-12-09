#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MaiKnock 聊天室必备宿主补丁 自检脚本。

适用版本：MaiBot 1.4.10（仅此版本）

用法：
    python verify_patches.py                # 自动定位 uv 工具安装的 MaiBot
    python verify_patches.py "D:\\某处\\src\\maisaka"   # 手动指定 maisaka 目录

输出每项检查 [OK]/[缺失]/[异常]，全部通过时退出码为 0，否则为 1。
只读文件，不做任何修改。

★ 2026-12-09 升级到 1.4.10：补丁 1 / 3 / 4 已退役（上游原生覆盖），
  本脚本改为「退役状态检查」——确认本地没有残留、且上游确实带上了对应实现。
"""
import argparse
import os
import re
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
# 补丁 5 改 5 个文件：3 个 prompt + 2 个 py，路径都相对 src\
PATCH5_RELS = [
    Path("_resources") / "prompts" / "zh-CN" / "main" / "memory" / "a_memorix_chat_summary.prompt",
    Path("_resources") / "prompts" / "zh-CN" / "instructions" / "memory" / "planner_memory_group.prompt",
    Path("_resources") / "prompts" / "zh-CN" / "main" / "planner" / "focus" / "planner_focus.prompt",
    Path("A_memorix") / "core" / "utils" / "person_profile_service.py",
    Path("services") / "person_fact_verifier.py",
]
PATCH5_MARKERS = [
    "13. 剧情事实写入规则（角色扮演专属）",        # 摘要提示词：RP 专属写入（不限聊天流类型）
    "相通组授权的记忆可以在当前群聊中使用",       # 群聊记忆提示词
    "相通组授权的记忆可以关联",                   # 焦点提示词
    "麦麦聊天室里用户角色明确设定的剧情事实也归这里",  # 画像分类提示词
    'story_chat = platform == "webui" and group_id.startswith("webui_virtual_group_")',  # 事实校验
]

# 占位符基线（1.4.9 实测）。宿主升级若改了注入符名，这里的对比会报警：
# 我们直接改的是 C 盘内置 prompt，走不到宿主「自定义模板 vs 默认模板」的参数校验，
# 也不会触发 load_prompt 的 outdated 回退，只能靠这里盯。
PROMPT_PLACEHOLDER_BASELINE = {
    PATCH5_RELS[0]: {
        "bot_name", "chat_history", "identity_catalog", "image_evidence_catalog",
        "personality_context", "previous_summary_context",
    },
    PATCH5_RELS[1]: set(),
    PATCH5_RELS[2]: {
        "behavior_style", "bot_name", "personality", "query_memory_rule", "subagent_rule",
    },
}
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

# ★ 1.4.10 锁定版本
LOCKED_VERSION = "1.4.10"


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
        print(f"[异常] 目录 {base} 下缺少文件: {', '.join(missing)} —— 这不是 MaiBot {LOCKED_VERSION} 的 maisaka 源码目录？")
        return 1

    print(f"检查目录: {base}\n")

    results = []  # (名称, 通过?, 说明)

    # ---- 版本 ----
    site_packages = base.parent.parent  # .../Lib/site-packages
    v = (site_packages / f"maibot-{LOCKED_VERSION}.dist-info").is_dir()
    if v:
        results.append((f"宿主版本 {LOCKED_VERSION}", True, f"找到 maibot-{LOCKED_VERSION}.dist-info"))
    else:
        dists = sorted(d.name for d in site_packages.glob("maibot-*.dist-info"))
        results.append((
            f"宿主版本 {LOCKED_VERSION}", False,
            f"未找到 maibot-{LOCKED_VERSION}.dist-info（实际: {', '.join(dists) or '无'}）。"
            "本补丁包只验证过该版本，其他版本请先核对补丁文档里的锚点是否匹配",
        ))

    rs = read(base / "reply_supplement.py")
    rp = read(base / "builtin_tool" / "reply.py")
    mp = read(base / "mode_policy.py")
    re_ = read(base / "reasoning_engine.py")

    # ---- 退役补丁 1：上游原生覆盖（补充器不继承工具 + 失败不吞正文）----
    # 退役 = 不再本地打补丁，但必须确认上游确实带上了等价实现，且本地无残留。
    n_up_tool_choice = rs.count('tool_choice = "none"')
    n_up_strip = rs.count("strip_tools")
    n_up_fallback = rp.count("跳过补充附件并保留已生成回复正文")
    n_local_p1 = rs.count("copy_with(tool_options=None")
    ok_r1 = (n_up_tool_choice >= 1) and (n_up_fallback >= 1) and (n_local_p1 == 0)
    results.append((
        "退役补丁1 上游已覆盖", ok_r1,
        f"上游 tool_choice=none {n_up_tool_choice} 处 / 重试剥离工具 {n_up_strip} 处 / "
        f"正文兜底 {n_up_fallback} 处；本地残留 {n_local_p1} 处",
    ))

    # ---- 补丁 2：资源清单与 schema 同构（2026-12-09 起搁置观察）----
    # ★ 状态检查：「已打入」与「未打入（搁置）」都算通过，半打半留才算失败。
    n_old = rs.count('"indices": list(range')
    n_new = rs.count('"index": index')
    applied2 = (n_old == 0) and (n_new >= 2)
    inactive2 = (n_old >= 2) and (n_new <= 1)
    ok2 = applied2 or inactive2
    if applied2:
        state2 = "已打入"
    elif inactive2:
        state2 = "未打入（搁置，上游原版）"
    else:
        state2 = "状态异常（半打半留）"
    results.append((
        "补丁2 资源清单同构", ok2,
        f"{state2}：`indices` 列表写法 {n_old} 处，`index` 单值写法 {n_new} 处",
    ))

    # ---- 退役补丁 3：上游原生熔断 ----
    n_up_fuse = re_.count("_block_repeated_tool_call")
    n_up_limit = re_.count("_force_reply_without_tools")
    n_local_p3 = mp.count("REPEATED_TOOL_REMINDER_TEXT")
    ok_r3 = (n_up_fuse >= 1) and (n_up_limit >= 1) and (n_local_p3 == 0)
    results.append((
        "退役补丁3 上游已覆盖", ok_r3,
        f"上游熔断函数 {n_up_fuse} 处 / 强制回复裁剪 {n_up_limit} 处；本地残留 {n_local_p3} 处",
    ))

    # ---- 补丁 6：表情清单去重（2026-12-09 起随补丁 2 一起搁置）----
    # ★ 补丁 2 搁置后 inventory() 不再调用 _unique_emoji_entries，方法本身保留待重打。
    #   状态检查：「完整打入」与「搁置（方法在、未调用）」都算通过，半打半留才算失败。
    n_dedup = rs.count("_unique_emoji_entries")
    n_p6 = rs.count("MaiKnock 宿主补丁 6")
    applied6 = (n_dedup >= 2) and (n_p6 >= 1)   # 定义 + 调用
    inactive6 = (n_dedup == 1) and (n_p6 >= 1)  # 只留方法定义，未调用
    ok6 = applied6 or inactive6
    if applied6:
        state6 = "已打入"
    elif inactive6:
        state6 = "未打入（搁置，方法保留未调用）"
    else:
        state6 = "状态异常（半打半留）"
    results.append(("补丁6 表情清单去重", ok6,
                    f"{state6}：`_unique_emoji_entries` {n_dedup} 处，补丁标记 {n_p6} 处"))

    # ---- 退役补丁 4：上游原生语义匹配 ----
    src_dir = base.parent  # .../src
    data_py = src_dir / PATCH4_REL
    if data_py.is_file():
        dp = read(data_py)
        n_sem = dp.count("match_emoji_description")
        n_fb = dp.count("get_emoji_for_emotion")
        ok_r4 = (n_sem >= 1) and (n_fb >= 1)
        results.append(("退役补丁4 上游已覆盖", ok_r4,
                        f"上游 `match_emoji_description` {n_sem} 处，编辑距离回退 {n_fb} 处"
                        + ("" if ok_r4 else "（capabilities/data.py）")))
    else:
        results.append(("退役补丁4 上游已覆盖", False,
                        f"未找到 {data_py}"))

    # ---- 补丁 5：跨流记忆剧情事实写回（共用 src_dir）----
    for rel, marker in zip(PATCH5_RELS, PATCH5_MARKERS):
        p5 = src_dir / rel
        if not p5.is_file():
            results.append(("补丁5 " + rel.name, False, f"未找到 {p5}"))
            continue
        text = read(p5)
        ok5 = marker in text
        results.append(("补丁5 " + rel.name, ok5,
                        f"锚点 `{marker[:24]}` " + ("命中" if ok5 else "缺失")))

    # ---- 补丁 5 附项：群聊回复模板角色扮演专属化 ----
    rg_rel = Path("_resources") / "prompts" / "zh-CN" / "main" / "reply" / "group" / "reply_group.prompt"
    rmr_rel = (Path("_resources") / "prompts" / "zh-CN" / "main" / "reply" / "mai_replier" / "group"
               / "reply_group_mai_replier.prompt")
    rp_text = read(src_dir / rg_rel) if (src_dir / rg_rel).is_file() else ""
    rmr_text = read(src_dir / rmr_rel) if (src_dir / rmr_rel).is_file() else ""
    old_scene = ("你正在群里聊天" in rp_text) or ("你正在群里聊天" in rmr_text)
    new_scene = ("下面是这段角色扮演对话的内容" in rp_text) and ("下面是这段角色扮演对话的内容" in rmr_text)
    role_rule = ("始终以 {bot_name} 的角色身份发言" in rp_text) and ("始终以 {bot_name} 的角色身份发言" in rmr_text)
    ok_appendix = (not old_scene) and new_scene and role_rule
    results.append((
        "补丁5 附项 群聊模板角色扮演专属", ok_appendix,
        "旧群聊文案清零 / 新场景文案 2 处 / 角色身份约束 2 处"
        + ("" if ok_appendix else "（reply_group*.prompt）"),
    ))

    # ---- 注入符基线：官方若增删占位符，这里报警 ----
    drift: list[str] = []
    for rel, baseline in PROMPT_PLACEHOLDER_BASELINE.items():
        p = src_dir / rel
        if not p.is_file():
            continue
        current = set(_PLACEHOLDER_RE.findall(read(p)))
        added = sorted(current - baseline)
        removed = sorted(baseline - current)
        if added or removed:
            parts = []
            if added:
                parts.append("新增 " + ", ".join(added))
            if removed:
                parts.append("消失 " + ", ".join(removed))
            drift.append(f"{rel.name}: " + "; ".join(parts))
    results.append((
        "注入符基线未漂移", not drift,
        "3 个 prompt 的占位符与基线一致" if not drift
        else "官方模板已变更，请核对补丁锚点 → " + " | ".join(drift),
    ))

    # ---- 补丁5 判定口径：禁止「纯闲聊式 RP 仍排除」这类会关掉例外的措辞 ----
    summary_prompt = src_dir / PATCH5_RELS[0]
    sp_text = read(summary_prompt) if summary_prompt.is_file() else ""
    has_content_rule = "判定看内容不看形式" in sp_text and "三条判据" in sp_text
    has_killer = "纯闲聊式角色扮演仍排除" in sp_text
    results.append((
        "补丁5 判定口径正确", has_content_rule and not has_killer,
        "内容判据在、自杀式排除语无" if has_content_rule and not has_killer
        else f"内容判据={'有' if has_content_rule else '缺'}，"
             f"「纯闲聊式角色扮演仍排除」={'仍残留！' if has_killer else '无'}",
    ))

    # ---- 补丁 7：peer 投递不触发昵称提及（scenes/group/mentions.py）----
    # ★ 2026-12-07：补丁 7 **已搁置**（改用宿主自带开关「提及必回复」关闭）。
    #   本项改为**状态检查**：「已打入」与「未打入（搁置）」都算通过，
    #   只有半打半留（守卫在、辅助函数没了之类）才算失败 —— 方便日后随时重打。
    p7 = base / "scenes" / "group" / "mentions.py"
    if p7.is_file():
        t7 = read(p7)
        n_peer_const = t7.count('PEER_ACCOUNT_PREFIX = "peer."')
        n_helper = t7.count("def _is_peer_delivery")
        n_guard = t7.count("if not _is_peer_delivery(message):")
        n_raw = t7.count(chr(10) + "    is_mentioned = detect_text_mention(context, is_mentioned)")
        applied = (n_peer_const == 1) and (n_helper == 1) and (n_guard == 1) and (n_raw == 0)
        pristine = (n_peer_const == 0) and (n_helper == 0) and (n_guard == 0) and (n_raw == 1)
        ok7 = applied or pristine
        if applied:
            state = "已打入"
        elif pristine:
            state = "未打入（搁置，改用宿主开关）"
        else:
            state = "状态异常"
        results.append((
            "补丁7 peer不触发提及", ok7,
            f"{state}：peer 前缀 {n_peer_const} 处 / 判定函数 {n_helper} 处 / "
            f"守卫 {n_guard} 处 / 裸调用 {n_raw} 处",
        ))
    else:
        results.append(("补丁7 peer不触发提及", False, f"未找到 {p7}"))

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
        print(f"结论: 全部通过（{len(results)} 项）。请重启 MaiBot 使补丁生效。")
        return 0
    print("结论: 有缺失项。请对照 host_patches/patches/ 下的对应补丁文档检查。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""麦麦聊天室 —— WebUI 原生私聊伴侣插件。

功能规划：
- 麦麦找你（被动，聊天室私聊内部）：配对白名单内的流冷场超时后主动开口（官方 maisaka.proactive.trigger 能力）
- 剧情时间线：四条时间线命令（查看/推进/回退/指定），钩子改写注入给模型的「当前时间」与相对时间标注
- 麦麦找你（主动）：时光机可立即让麦麦开口

版本号单一来源：见下方 VERSION 常量（审计 A-3：此前版本号散落 6 处手动编辑——
文档串 / config_version / 加载日志 / help / _manifest.json / config.toml，极易漂移）。
_manifest.json 与 config.toml 无法引用 Python 常量，改由启动自检
_check_version_consistency() 比对并告警。

0.4.0（2026-11-24 已发布）：回复格式 · 消息分段管理 —— 回复字数配置 + 段落间空行。
    ⚠️ 版本号只在发布时前进，开发期小修小改不涨号（PM 2026-11-23 拍板）。
    0.4.0 由 PM 拍板定版（2026-11-24）：消息分段是面向用户的新功能（新配置项 + 新行为），
    按「体量/性质超补丁号 ⇒ 涨号」的既有判据（0.3.0 同判据）升 minor。
    本版本含消息分段两条新行为：
    - 功能 A 回复字数配置（新纯逻辑模块 reply_length.py + 配置节 [reply_length] 的
      「回复篇幅」下拉）：超短（50-170字）/ 简短（60-200字）/ 适中（100-400字）/ 详细（150-600字）/ 自由，
      五档；字数下限 50（2026-12-11 新增「超短」档后由 60 下调）；「自由」= 只放开字数，小说体格式、内心/动作
      开关、段落空行全都照常遵守；软约束（请求前注入中文契约），无硬截断。
    - 功能 B 段落间空行（style_guard.normalize_paragraph_breaks）：**插件被动技能**，
      没有开关、不用配置、所有字数档位生效（含「自由」）；段起点按内心/动作开关组合
      自动切换（【 开头 / （ 开头 / 句末标点），段间统一空一行，幂等。
    ⚠️ 下面 0.3.1~0.3.4 是**开发期迭代号**，从未作为发布号出现过，
       其内容一并收进 0.4.0 的 CHANGELOG 条目。

0.3.0（2026-11-24 已发布）：0.2.2 之后的**所有**变更统一累积在本版本。
    ⚠️ 版本号只在发布时前进，开发期小修小改不涨号（PM 2026-11-23 拍板）。
    0.3.0 由 PM 测试收尾时拍板改定（2026-11-24：命令面大改 + 开关真值
    新机制 + 两个新逻辑模块，体量远超补丁号，测试方建议采纳）。
    本版本命令面大改（PM 拍板：用户是来娱乐的，只留四条时间线命令）：
    - 四命令：查看剧情时间（唯一入口）/ 推进 3 天 [剧情提示词] /
      回退 10 小时 [剧情提示词] / 指定到 2026-11-25 09:00 [剧情提示词]。
      剧情提示词走 TimelineState.narrative，
      每轮与声明一同注入（带魔数前缀、无绝对日期断言）。
    - 删除命令：手动绑定（改为自动绑定）、诊断、风格守卫对照表、
      帮助、时间开关全家（含 off）。timeline.plan_off / plan_reset_to_real_now
      （指定到当前时刻，PM 2026-11-24 拍板删除）同步删除。
    - 配置节 [timeline]「启用剧情时间线」曾短暂加入又删除（PM 2026-11-24 拍板）：
      四条命令默认开启，不设开关——插件只是把麦麦本来就有的剧情时间概念做成可控，不是创造。

0.3.4 变更要点（2026-11-23，PM 五条拍板：纯文案与 UI 措辞，运行逻辑零变化）
    —— **开发期迭代号，内容已并入 0.4.0**：
    1) 主动私聊节描述去掉「防打扰的限制」尾巴；
    2) 冷场两字段改同名标题 + 最早/最晚后缀（前端大屏两列网格，相邻声明天然同行并排）；
    3) 「夜间免打扰时段」改名「免打扰时段（麦麦在这段时间内不会找你）」，描述不再提拖动；
    4) 风格守卫节描述改成一段麦麦发言示例（直观演示三段式）；
    5) 内心/动作开关描述显式标注「只在启用小说体格式时生效」。
       注：宿主前端不支持 depends_on（schema 有此键、dist JS 无处理），无法做
       「启用关闭→两开关自动隐藏/置灰」的联动 UI；运行时 enabled=false 时守卫
       整体跳过（两开关天然失效），语义等价，用文案补足依赖关系。

0.3.3 变更要点（2026-11-23，PM 三条拍板：抽签网格化 + 免打扰多时段 + 全量生效）：
- 抽签以 **2 分钟为步长**（偶数分钟）：与扫描节奏同网格（扫描 tick=120s），用户对 1~2 分钟
  误差无感，避免无谓的秒级粒度。⚠️ 语义澄清（PM 误以为每 2 分钟重抽）：goal 仍是**一次
  抽签落盘复用**——抽中 76 就在第 76 分钟找；没回复则触发后清空重抽。「再随机一次」
  0.3.2 就是这么实现的，本版只改抽签粒度。
- 免打扰时段重构：quiet_hours_start/end 两个文本框 → `免打扰时段: List[QuietSpanConfig]`
  多时段列表，每项是「开始/结束」双联整点下拉（00:00~23:00 共 24 档）。宿主前端列表
  编辑器支持添加/删除/拖拽排序（plugin-config JS 的 dnd-kit sortable 已查证）。
  语义：空清单=无免打扰；开始==结束=该段无效；开始>结束=跨天（如 22:00~06:00）。
- **删除 style_guard.scope / managed_group_ids**（PM：受管清单是「麦麦聊天室」插件的事，
  且未开发，不该出现在内核侧；内核默认影响所有聊天）。_f4_gate 简化为
  模块可用+enabled ⇒ 全量生效；风格守卫不再有受管对照表命令。
  style_guard.managed_session/compute_session_id 保留未删（宿主升级回归对照仍有价值）。
- 回滚备份：backups/maiknock-v033-quiet-spans-20261123/

0.3.2 变更要点（2026-11-23，主动私聊节奏人性化 + 开关中文化，PM 四条拍板）：
- 静默阈值改**随机区间**：silence_threshold_minutes(最早,60) + 新增 silence_threshold_max_minutes(最晚,90)。
  每次冷场在区间内抽一个「本次目标」（落盘 pstate.silence_goal_sec 复用，避免每轮重抽导致
  触发时刻分布偏向早端）；触发成功后清空重抽。不再有「60 分钟准点找」的机械感。
- **删除 min_interval_minutes（两次最小间隔）**：PM 认定与冷场区间冗余（120>90 完全覆盖，
  实际效果 = 第二次至少等 120 分钟，不自然）。防骚扰改由「**触发后冷场计时重置**」承担：
  _scan_once 里 silence = min(距用户最后发言, 距上次自动触发 last_effective)——找过一次
  （无论用户回没回）都要重新等满一个随机冷场区间。⚠️ 这是删 min_interval 后防连环骚扰的
  唯一屏障：没有它，用户持续不回复时 silence 恒超阈值，扫描循环会每 tick 触发。
- **删除 hi_cooldown_minutes（手动开口冷却）**：PM 拍板「手动技能不该有冷却，我不会给自己刷屏」。
  防叠触发靠 pending 锁位 + 回读窗口（原有）；_do_proactive_trigger 的 cooldown_sec 参数保留，
  两个调用方现均传 0。
- 开关中文化 + 扁平化：[style_guard.blocks] inner_enabled/action_enabled →
  [style_guard] 直属中文字段 `内心想法` / `动作环境`（TOML/Python/pydantic 均支持中文标识符；
  SDK extra="ignore" ⇒ 旧 blocks 节被忽略）。_f4_blocks 读新键、兼容回退旧 blocks.inner_enabled；
  _cmd_styleguard 同步。UI 不再出现英文 key 与嵌套类型行。
- 回滚备份：backups/maiknock-v032-interval-random-20261123/

0.3.1 变更要点（2026-11-23，配置页大瘦身——只动文案与字段增删，运行逻辑零变化）：
- 删 8 个用户永远不需要碰的内部配置项（代码侧 _cfg_int / fmt.get 本就有同值兜底，
  删字段 = 恒走默认值，行为不变）：proactive.scan_interval_seconds(120) /
  readback_poll_seconds(20) / readback_timeout_seconds(240) / silence_lookback_hours(720) /
  silence_probe_hours(87600)；style_guard.format 整节（inner_markers → DEFAULT_INNER_MARKERS、
  max_retries → 1、两条重生文案 → enforce() 签名默认值）
- scope 改 Literal 下拉（防手拼错）；config_version 加 hidden=true（SDK 支持，
  plugin-config 前端确认遵守）；所有 label/description/节 docstring 重写为大白话
- PluginConfigBase extra="ignore"（maibot_sdk/config.py:51）⇒ 旧 config.toml 残留键被忽略不报错

0.3.0 变更要点（2026-11-23，小说体风格守卫 —— 规格经外部技术评审 + 逐条复核）：
- 新增纯逻辑模块 style_guard.py（无 IO、无宿主依赖，可离线单测 tests/test_style_guard.py）：
  三段式契约生成（四种开关组合）、块扫描、显式内心标记转换（（内心：…）→【内心：…】，
  迁移主路径）、缺块判定、按开关删块（空正文保护）、会话识别（md5 公式镜像宿主
  utils_session.py:8-42）
- 挂两个新 hook（两个不动）：
  * before_model_request 第二个 handler，名 `maiknock_style_guard` —— ⚠️ 同 mode/order
    下按 handler 名字母序执行（hook_dispatcher.py:358-364），r < s ⇒ 排在
    `maiknock_replier_timeline` 之后，时间线的 strip_declarations 不会碰风格守卫的 item；
    **改名即翻车**
  * after_response，名 `maiknock_style_guard_after`（⚠️ 不可与 before 同名：宿主组件表
    full_name 全局唯一，同名时 after 覆盖 before 注册条目 → 契约注入静默失效）：
    缺块 → {"retry": true, ...}（插件侧上限 **2** 次，retry_count>=2 放行；
    2026-12-10 由 1 提到 2：宿主给 3 次重生预算、日志里 retry=n/3，插件原先只用 1 次，
    实测 5 次缺块重生 3 次补回 2 次没补回；提到 2 = 只在**已经缺块的那一轮**多一次
    模型调用，不是每轮都多一次）；
    格式问题 → {"response": 改写文本}。⚠️ 返回协议必须是
    {"action": "continue", "modified_kwargs": {...}}（hook_dispatcher.py:548/619-621
    只认 modified_kwargs，裸 dict 被静默丢弃——评审 P0-2）
- 配置段 [reply_format]（config.get_plugin 读取，禁用 ctx.config.get——早期踩过的坑）：
  enabled / "内心想法" / "动作环境" / "回复篇幅" / format.inner_markers / format.max_retries
  （format 子段同样以**原始 config.toml** 为准，见 _effective_style_guard 的 F-12 口径）
- 新命令风格守卫对照表（公式算出的 hash 并排打印，供宿主升级回归；已于 0.2.3 随 scope 功能删除）
- 已知边界见《MaiKnock-F4小说体风格守卫-需求理解与技术方案-20261123.md》§4：
  开=每轮必有是尽力保证（重生上限 2）；无标记内心不转换；整条全括号时空正文
  保护会残留关闭块
  ★（2026-12-10 已消解）原边界「宿主 reply_private.prompt:11 有『不要输出括号』与人格指令
  矛盾」：宿主那行固定行把**括号**列进「多余内容」，与本插件的（）动作契约正面拔河
  ⇒ 模型整块丢掉（）动作块、动作描写变裸文本被 TTS 当台词念。
  已用宿主官方「设置 → Prompt 管理」用户覆盖把 5 个回复模板的「括号」删掉
  （E:/Softw/MaiBot/data/custom_prompts/zh-CN/，**宿主升级不丢**），
  并把契约文案改成「【】和（）是并列的两个独立括号块，各自只装各的内容」。
  详见 host_patches/patches/补丁5-跨流记忆剧情事实写回.md 的「附项 · 文件 8」。

0.2.2 变更要点（2026-11-22 15:10，R-22/R-22b）：
- R-22【P0 第四通道】：有隐藏窗口时从 tool_definitions 摘除 query_memory /
  query_person_profile（模型主动检索会把记忆库内容经工具输出带回 prompt，
  整段屏蔽碰不到 FunctionCallOutputItem；工具调不到 ⇒ 没有输出 ⇒ 没有泄漏）
  ★ 现行（2026-12-09 用户拍板）：工具不再摘除（过度防御），改为保留工具 +
  第 1.7 步 / replyer 侧逐行精确剔除输出；`filter_memory_tools` 在本仓库已无调用方（保留未删）。
  2026-12-27 窗口退役后该兜底路径正常不触发。现行详见 planner_processor.py R-22 段。
- R-22b【结构缺口】：query_memory 检索结果会被宿主构造成
  【长期记忆检索结果-内部参考】独立 item 透传给 replyer ⇒ replyer hook
  在 blob 查找之前整条剔除（含无 blob 的提前 return 路径）
  ★ 现行（2026-12-09 起）：不再整条剔除，改为按 hidden_memory 探针逐行剔除
  （见本文件 _hook_replier 的 R-22b 段与 planner_processor.py 第 1.7 步）。
- 回归：224 项断言全过（+6）
- 记忆存储已按 PM 指令清理（<=2026-11-21 全清，详见《记忆存储清理报告-20261122_1505》）

0.2.1 变更要点（2026-11-22 复测修复，测试岗《修复复测报告-20261122_1400》）：
- R-18（P0 残留）：宿主「记忆类一次性注入」（启发式记忆/人物画像/图片记忆）
  可能含被遮蔽时段提炼的条目 ⇒ 有隐藏窗口时整段屏蔽（planner_processor
  第 1.6 步 MEMORY_INJECTION_MARKERS，startswith 判定防误删）
  ★ 现行（2026-12-27）：R-18 仅为历史立项；回退改为全流深清（run_deep），
  R-18b 只是隐藏窗口期兜底且窗口已退役，正常回退一条不拦。详见 planner_processor.py R-18 段。
- R-19（P2）：扩窗档位 24/96/384 收敛为 24/96 —— 永远失配的块不再驱动
  第三档 384h 取数（hook 超时上限 6000ms，库大了会贵）
- R-20（P2）：版本号 bump 0.2.1 + 诊断命令显示版本（修复前后可区分；诊断命令已于 0.2.3 删除）
- R-13b 语义拍板（PM 2026-11-22）：回退之后、回退会话期间新写下的
  待办/记忆 = 新时间线的新记忆，**不隐藏**（created_at 落在隐藏区间外
  本来就不滤，与实现一致；语义边界已写进《时间回滚设计》）
- R-17 判定为误诊：工具续跑轮走回 chat_loop_step（reasoning_engine.py:479
  → chat_loop_step，hook 挂在其中）⇒ hook 每轮触发；复测两份快照里
  草莓蛋糕待办两轮都不在 ⇒ 擦除未失效。第二轮出现的「绿萝」待办
  created_at=13:51:21 > 回退上界 13:49:54，属 R-13b 新记忆语义

本版变更要点（M2 扫描循环 + 审计 A 系列修复）：
- M2 扫描循环落地：_scan_loop / _scan_once / _in_quiet_hours（跨天安全）/
  _daily_quota_exceeded / _bump_daily_count / _silence_duration_seconds；
  幂等启动（on_load / on_config_update / handle_mk 三入口兜底），on_unload 取消任务
- 抽取 _do_proactive_trigger 公共链路，手动开口与扫描循环共用锁位/回读/计数
- A-1 修复：锁位登记提到 await trigger 之前（先占位落盘、失败回滚）——
  原实现 read-modify-write 跨了 await，并发窗口内可双触发、冷却值被旧快照覆盖
- A-2 修复：静默判定直连底层 message.get_recent 显式传 hours——SDK 封装只发
  chat_id+limit，宿主恒用 24h 窗口，24h 外取不到（睡了一夜她不会主动找你）
- A-4/A-5/A-6：配置页文案改真、daily_max 默认值与落盘对齐、exclude_texts 标注为预留位

前一版（0.1.4）13:24 审计加固：
- 回读排除完备化：所有时间线回复统一加【MaiKnock】前缀（止血①），
  此前 bind/diag/time/help 回复不带前缀，回读窗口内敲它们会被误判成麦麦开口
- 防骚扰锁位落盘：last_trigger（per-stream）+ last_trigger_global（全局层）入
  runtime_state.json——热重载清空内存态后冷却依然有效
- 全局冷却层：防打扰是用户级不是流级，跨流共享同一冷却（多流前置设计）
- on_unload 取消未完成回读任务（热重载防孤儿化）
- 0.1.3 = M3 最小闭环（手动触发主动开口）：
- 手动开口：调用 maisaka.proactive.trigger 让麦麦立刻主动开口（支持 <话头> 参数）
  - 触发不保证开口——后台轮询回读 get_recent 确认她是否真开口；
    未响应记入 runtime_state 计数。0.2.3 起回读结果**只写插件日志**，
    不再往聊天流发「【MaiKnock 回读】…」消息（PM 2026-11-24：那种系统日志腔
    会进对话历史被麦麦学舌，暴露插件存在）
  - 最小版锁位：per-stream 冷却 + pending 锁位，防止连环触发互相覆盖
  （将来麦麦找你定时器与手动开口共用同一组锁位）
- 0.1.2 = M1.6 评审修复 + 附录 C（N-1/N-2）：
- B-1 config_model 已挂载（WebUI 配置页 + config.toml 生成）
- B-2 移除宿主从不调用的 on_enable/on_disable，初始化挪进 on_load（保留惰性初始化兜底热重载）
- B-3 on_config_update 签名对齐宿主调用（scope, config_data, version）
- B-4 后半 命令回复改走 ctx.send.text 直发（旧路径 cmd_result 只进日志不投递）
- B-6 子命令解析前归一化 @机器人 前缀
- B-7 移除与硬编码 pattern 脱节的 command_prefix 配置项
- B-8 移除冗余的 get_config_reload_subscriptions 覆写
- N-1（评审 C.1）命令消息过滤助手：get_recent 拉回后排除 is_command/is_notify，
  否则时间线命令会把麦麦找你静默计时器归零（diag 已集成验证）
- N-2（评审 C.2）状态存储拆分 bindings.json / runtime_state.json + 原子写（tmp+os.replace），
  兼容迁移旧 state.json
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace as dataclass_replace
import hashlib
import json
import logging
import os
import random
import re
import shutil
import struct
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

# F-14（0.2.3 回归轮二·P2）：tomllib 是 Python 3.11+ 标准库；低版本用 tomli 兜底。
# 原先在函数内局部 import，ImportError 会被 except Exception 吞掉 → 静默回退宿主段
# （症状与 F-12 一模一样、零提示），提到模块级一次性定案
try:
    import tomllib  # Python 3.11+
except ImportError:  # Python < 3.11
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

from maibot_sdk import (
    Command, Field, HookHandler, MaiBotPlugin, PluginConfigBase, ReplyExtension, Tool,
)
# ⚠️ `HookMode` / `HookOrder` **不在 maibot_sdk 顶层导出**，只在 components 里
from maibot_sdk.components import HookMode, HookOrder
from pydantic import ValidationError

# Runner 的 IPC 日志白名单只放行 "plugin." / "plugin_runtime." / "_maibot_plugin_" 前缀
# （src/plugin_runtime/runner/log_handler.py:66）——自定义名（如 "maiknock"）会绕过
# 宿主日志管线、不走 IPC（P3，15:50 审计）。改为规范名 plugin.<plugin_id>，
# 与 SDK ctx.logger 的命名一致（maibot_sdk/context.py:235）。
# ⚠️ 必须定义在表情包扩展加载**之前**——它的失败兜底分支要用 logger
#    （2026-11-30 离线测试发现：原位置在兜底分支之后，扩展一旦加载失败
#    会 NameError: logger，把「插件照常启动」的降级设计整个打穿）。
logger = logging.getLogger("plugin.maiknock.webui_companion")


def _file_content_stamp(path: Any) -> Optional[Tuple[int, bytes]]:
    """文件**内容**指纹 ``(长度, blake2b 摘要)``；读不到返回 ``None``。

    ★ 2026-12-26（控制台即时生效）：配置新旧判断一律改用内容指纹。原来用
    ``(mtime_ns, size)``，**同长度改动**（换 API key、改数字、等长布尔/字符串）
    落在同一个时钟 tick 内就判不出变化 ⇒ 控制台保存完仍读旧值，必须重启才生效。
    内容指纹没有这个盲区；被读的只是几 KB 的小文件，开销可忽略。
    """
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    return (len(raw), hashlib.blake2b(raw, digest_size=16).digest())


# 表情包「被动技能」回复扩展：按文件绝对路径加载（宿主 sys.path 不含插件目录，
# 裸 import 会 ImportError —— 踩坑 66 同款；2026-11-30 实机踩过一次）。

class _EmojiExtStub:
    """扩展模块加载失败时的占位基类：插件照常启动，只是没有表情包扩展。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)


def _load_emoji_extension():
    """按路径加载 chatroom_emoji_ext.py，返回混入类。"""
    import importlib.util as _iu
    import sys as _sys

    path = Path(__file__).parent / "chatroom_emoji_ext.py"
    if not path.exists():
        raise ImportError(f"表情扩展文件不存在：{path}")
    spec = _iu.spec_from_file_location("maiknock_chatroom_emoji_ext", str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"无法为 {path} 创建 spec")
    mod = _iu.module_from_spec(spec)
    _sys.modules["maiknock_chatroom_emoji_ext"] = mod
    spec.loader.exec_module(mod)
    return mod.ChatroomEmojiExtension


try:
    _EMOJI_EXT_BASE = _load_emoji_extension()
except Exception as _ext_exc:  # noqa: BLE001 - 扩展失败绝不让插件加载不了
    _EMOJI_EXT_BASE = _EmojiExtStub
    logger.error("[MaiKnock] 表情包扩展加载失败（插件仍可用，只是没有该扩展）：%r", _ext_exc)

# Runner 的 IPC 日志白名单只放行 "plugin." / "plugin_runtime." / "_maibot_plugin_" 前缀
# （定义已上移到表情包扩展加载之前——它的失败兜底分支要用 logger）

#: replyer 侧 blob 的块起点正则（行首锚定）——
#: ⚠️ **只能用正则**，不能用字面量 "[HH:MM:SS]"（实际是 `[16:50:07]` 这种真实时刻）。
_MK_BLOCK_START_RE = re.compile(r"(?m)^\[\d{2}:\d{2}:\d{2}\]")

# 插件版本号唯一来源（审计 A-3）：Python 侧一律引用此常量；
# _manifest.json / config.toml 无法引用，由 _check_version_consistency() 启动自检比对告警。
try:  # 2026-12-24 P2-1：配置模型独立模块（按文件路径加载，与宿主加载方式同源）
    import importlib.util as _cfg_iu
    import sys as _cfg_sys

    _cfg_path = Path(__file__).parent / "maiknock_config.py"
    _cfg_spec = _cfg_iu.spec_from_file_location("maiknock_config", str(_cfg_path))
    if _cfg_spec is None or _cfg_spec.loader is None:
        raise ImportError(f"无法为 {_cfg_path} 创建模块 spec")
    _mk_config_mod = _cfg_iu.module_from_spec(_cfg_spec)
    _cfg_sys.modules["maiknock_config"] = _mk_config_mod
    _cfg_spec.loader.exec_module(_mk_config_mod)
except Exception as _cfg_exc:  # noqa: BLE001
    logger.error("[MaiKnock] 配置模型模块 maiknock_config.py 加载失败：%r", _cfg_exc)
    raise
VERSION = _mk_config_mod.VERSION

# ---------------------------------------------------------------------------
# 虚构时间线：纯逻辑模块 timeline.py
#
# 为什么单独成文件：timeline.py 是**无 IO、无宿主依赖**的纯函数集，
# 可以离线单测（temp/mk_timeline_test.py），不必启动麦麦就能验算时间轴。
#
# 为什么不用 `import timeline`：宿主用 spec_from_file_location 以「包」的方式加载插件
# （plugin_runtime/runner/plugin_loader.py:594，submodule_search_locations=插件目录），
# 但临时加进 sys.path 的是插件的**父目录**而非插件目录本身 →
# 裸 `import timeline` 在插件目录有同名文件时不可靠。
# 故按文件路径显式加载：与宿主加载插件主模块的方式同源，且热重载时能拿到最新代码。
# ---------------------------------------------------------------------------
try:  # pragma: no cover - 加载失败只降级，不阻断插件其余功能
    import importlib.util as _importlib_util
    import sys as _sys

    # ⚠️ 必须**先**加载 date_forms.py 并注册进 sys.modules：
    # timeline.py 顶部 `from date_forms import ...` 依赖它。
    # 而宿主加载插件时 sys.path **不一定**含插件目录 ⇒ 裸 import 会失败
    # ⇒ timeline.py 会静默走降级分支（形态表不共用，R6-23/R6-27 的修复失效）。
    # ⇒ 这里用与 timeline 同样的方式按文件路径显式加载，先注册再执行。
    _date_forms_path = Path(__file__).parent / "date_forms.py"
    _date_forms_spec = _importlib_util.spec_from_file_location(
        "date_forms", str(_date_forms_path))
    if _date_forms_spec is None or _date_forms_spec.loader is None:
        raise ImportError(f"无法为 {_date_forms_path} 创建模块 spec")
    _date_forms_mod = _importlib_util.module_from_spec(_date_forms_spec)
    _sys.modules["date_forms"] = _date_forms_mod
    _date_forms_spec.loader.exec_module(_date_forms_mod)

    # ⚠️ **declaration.py 必须在 timeline.py 之前加载**（2026-11-21 23:45）：
    # timeline.py 的 `build_back_declaration`
    # 现在**转发**到 declaration.py（文案统一，避免两套漂移）。
    # ⇒ 顺序反了会让 timeline 永远走内联降级分支。
    _declaration_path = Path(__file__).parent / "declaration.py"
    _declaration_spec = _importlib_util.spec_from_file_location(
        "declaration", str(_declaration_path))
    if _declaration_spec is None or _declaration_spec.loader is None:
        raise ImportError(f"无法为 {_declaration_path} 创建模块 spec")
    _declaration_mod = _importlib_util.module_from_spec(_declaration_spec)
    _sys.modules["declaration"] = _declaration_mod
    _declaration_spec.loader.exec_module(_declaration_mod)

    _timeline_path = Path(__file__).parent / "timeline.py"
    _timeline_spec = _importlib_util.spec_from_file_location("maiknock_timeline", str(_timeline_path))
    if _timeline_spec is None or _timeline_spec.loader is None:
        raise ImportError(f"无法为 {_timeline_path} 创建模块 spec")
    tl = _importlib_util.module_from_spec(_timeline_spec)
    # ⚠️ 必须先注册进 sys.modules 再执行：
    # timeline.py 用了 `from __future__ import annotations`（注解全是字符串），
    # dataclasses 处理字符串注解时会回查 `sys.modules.get(cls.__module__).__dict__`
    # —— 没注册的话会抛 AttributeError("'NoneType' object has no attribute '__dict__'")。
    # （19:23 实测踩过：插件能加载，但时间线整体不可用）
    _sys.modules["maiknock_timeline"] = tl
    _timeline_spec.loader.exec_module(tl)
except Exception as _tl_exc:  # noqa: BLE001
    tl = None
    logger.error("[MaiKnock] 时间线模块 timeline.py 加载失败，时间线功能不可用：%r", _tl_exc)

# ⚠️ **R6-29：形态表降级必须可见，不能静默**
# `timeline.py` 顶部对 `from date_forms import ...` 做了 try/except 降级
# （改用本文件内的等价正则）⇒ 一旦 `date_forms.py` 加载失败，
# R6-27 的防护会**整体失效**（中文绝对日期又不设防），而插件侧**零日志、用户零感知**。
# ⇒ 这里显式检查并告警（timeline.py 是纯逻辑模块、不能打日志 ⇒ 检查必须放在这里）。
# ⚠️ logger 名在《技术事实与踩坑》第 4 条的白名单内，不要改。
if tl is not None and not getattr(tl, "_DATE_FORMS_READY", False):
    logger.warning(
        "[MaiKnock] 日期形态表加载失败，R6-27 防护已降级：绝对日期可能不被拦截。"
        "请检查 plugins/maiknock/date_forms.py 是否存在且可读。"
    )


# ---------------------------------------------------------------------------
# 第②步：匹配层与两侧处理器
#
# 三个模块都是**无 IO、无宿主依赖**的纯逻辑模块（可离线单测）：
# - `matcher.py`        ：把 replyer 侧 blob 的对话块对齐到真实消息（R6-30 / R6-31 / P21 / P22）
# - `blob_processor.py` ：replyer 侧（1.4.8 唯一路径）—— **先遮蔽 → 后 relabel**（R6-28）
# - `planner_processor.py`：planner 侧（逐条 item）—— **先 relabel → 再遮蔽**
#
# ⚠️ **加载顺序有依赖**（踩坑 66）：
# `blob_processor.py` 内部 `from matcher import ...` ⇒ **必须先把 matcher 注册进
# sys.modules**。裸 import 会失败（宿主 sys.path 不含插件目录）。
# ⚠️ 这里**不静默降级** —— 加载失败就明确报错，避免"防护失效但无人知晓"。
# ---------------------------------------------------------------------------
try:  # pragma: no cover - 加载失败只降级，不阻断插件其余功能
    import importlib.util as _importlib_util2
    import sys as _sys2

    def _load_sibling(module_name: str, filename: str):
        """按文件路径加载插件目录下的兄弟模块，并**先注册 sys.modules 再 exec**。"""
        path = Path(__file__).parent / filename
        spec = _importlib_util2.spec_from_file_location(module_name, str(path))
        if spec is None or spec.loader is None:
            raise ImportError(f"无法为 {path} 创建模块 spec")
        mod = _importlib_util2.module_from_spec(spec)
        _sys2.modules[module_name] = mod
        spec.loader.exec_module(mod)
        return mod

    # ⚠️ 顺序：matcher 必须先于 blob_processor
    mk_matcher = _load_sibling("matcher", "matcher.py")
    mk_blob = _load_sibling("blob_processor", "blob_processor.py")
    mk_planner = _load_sibling("planner_processor", "planner_processor.py")
    # ⚠️ declaration.py 已在**上面**（timeline 之前）加载过了 ⇒ 直接复用，不要重复加载
    mk_decl = _sys.modules.get("declaration")
    # ⚠️ carriers（relabel 载体白名单，M4 第⑤步 J）—— planner / blob 共用同一套判定
    mk_carriers = _load_sibling("carriers", "carriers.py")
    # ⚠️ **必须注入** —— planner_processor / blob_processor 都不 import 它
    #    （兄弟模块不能裸 import，踩坑 66）⇒ 由这里显式 set_carriers()
    mk_blob.set_carriers(mk_carriers)
    mk_planner.set_carriers(mk_carriers)
except Exception as _mk_exc:  # noqa: BLE001
    mk_matcher = None
    mk_blob = None
    mk_planner = None
    mk_decl = None
    mk_carriers = None
    logger.error(
        "[MaiKnock] 第②步模块（matcher / blob_processor / planner_processor / declaration / carriers）加载失败，"
        "时间线改写不可用：%r",
        _mk_exc,
    )

# ---------------------------------------------------------------------------
# 小说体风格守卫：纯逻辑模块 style_guard.py（无 IO、无宿主依赖，可离线单测）
#
# ⚠️ 必须按文件路径加载（裸 `import style_guard` 会 ImportError，踩坑 66：
#    宿主把插件**父目录**加进 sys.path，不是插件目录本身）。
# ⚠️ R6-29 纪律：加载失败必须可见（独立 error 日志），不许静默降级——
#    静默降级是本项目历史上最贵的坑。
# ---------------------------------------------------------------------------
mk_style_guard = None
try:  # pragma: no cover - 加载失败只降级风格守卫，不阻断插件其余功能
    mk_style_guard = _load_sibling("style_guard", "style_guard.py")
except Exception as _sg_exc:  # noqa: BLE001
    mk_style_guard = None
    logger.error("[MaiKnock] 风格守卫模块 style_guard.py 加载失败，风格守卫功能不可用：%r", _sg_exc)

# 功能 A 字数配置：纯逻辑模块 reply_length.py（全文口径+软范围措辞，无代码截断）
# ⚠️ 按文件路径加载（裸 import 会 ImportError，踩坑 66）；R6-29：加载失败必须可见
mk_reply_length = None
try:  # pragma: no cover - 加载失败只降级字数配置，不阻断插件其余功能
    mk_reply_length = _load_sibling("reply_length", "reply_length.py")
except Exception as _rl_exc:  # noqa: BLE001
    mk_reply_length = None
    logger.error("[MaiKnock] 字数模块 reply_length.py 加载失败，字数功能不可用：%r", _rl_exc)


# ---------------------------------------------------------------------------
# 纯逻辑模块：proactive_policy.py（麦麦找你策略）+ commands.py（命令参数解析）
#
# 0.2.3 测试报告建议 ⑤：这两个模块原先**内联在下面的实例方法里**，离线测不了
# （要 import 整个 plugin.py 就得把 maibot_sdk 一起桩起来）。
# 抽出后 UT-B 组（命令解析）与 UT-C 组（抽签/免打扰）可以纯 Python 离线单测。
#
# ⚠️ 只做「搬家」，判定口径逐字不变；调用点见下面各处转调。
# ⚠️ 必须按文件路径加载（裸 import 会 ImportError，踩坑 66）——
# ⚠️ R6-29 纪律：加载失败必须可见（独立 error 日志），不许静默降级。
# ---------------------------------------------------------------------------
mk_proactive_policy = None
mk_commands = None
try:  # pragma: no cover - 加载失败只降级这两块纯逻辑，不阻断插件其余功能
    mk_proactive_policy = _load_sibling("proactive_policy", "proactive_policy.py")
except Exception as _pp_exc:  # noqa: BLE001
    mk_proactive_policy = None
    logger.error("[MaiKnock] 纯逻辑模块 proactive_policy.py 加载失败，策略判定不可用：%r", _pp_exc)
try:  # pragma: no cover
    mk_commands = _load_sibling("commands", "commands.py")
except Exception as _cmd_exc:  # noqa: BLE001
    mk_commands = None
    logger.error("[MaiKnock] 纯逻辑模块 commands.py 加载失败，命令参数解析不可用：%r", _cmd_exc)


# ---------------------------------------------------------------------------
# 麦麦聊天室子包（chatroom/）：中控 + 30 个 WebUI 接口面
#
# ⚠️ 加载方式：**按目录**加载成一个包（`_load_package`），而不是按文件。
#    因为包内要用**相对 import**（`from .mock_data import ...`），
#    而宿主把插件**父目录**加进 sys.path、不是插件目录本身 ⇒
#    裸 `import chatroom` 会 ImportError（踩坑 66）。
# ⚠️ **先注册进 sys.modules 再 exec** —— 否则包内相对 import 找不到自己。
# ⚠️ R6-29 纪律：加载失败必须可见（独立 error 日志），不许静默降级。
# ⚠️ 失败时的降级策略：**换成桩基类**，插件照常加载、内核功能不受影响；
#    只是聊天室的 WebUI 接口不存在（页面上会报「插件无组件: shell_xxx」，
#    原因明确）——**绝不让聊天室的加载失败把整个插件拖下水**。
# ---------------------------------------------------------------------------


def _load_package(package_name: str, dirname: str):
    """按目录加载插件内的子包，并**先注册 sys.modules 再 exec**（支持包内相对 import）。"""
    import importlib.util as _iu
    import sys as _sys

    pkg_dir = Path(__file__).parent / dirname
    init_file = pkg_dir / "__init__.py"
    if not init_file.exists():
        raise ImportError(f"子包入口不存在：{init_file}")
    spec = _iu.spec_from_file_location(
        package_name, str(init_file), submodule_search_locations=[str(pkg_dir)]
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"无法为 {pkg_dir} 创建包 spec")
    mod = _iu.module_from_spec(spec)
    _sys.modules[package_name] = mod
    spec.loader.exec_module(mod)
    return mod


class _ChatroomStub:
    """聊天室子包加载失败时的占位基类。

    只提供 ``__init__`` 透传，**不提供任何 API** ⇒ 宿主收集组件时
    不会收进聊天室的接口，页面调用会得到明确的「插件无组件」错误，
    而内核本体照常工作。
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)


mk_chatroom = None
try:  # pragma: no cover - 加载失败只降级聊天室，不阻断插件其余功能
    mk_chatroom = _load_package("maichat_chatroom", "chatroom")
    _CHATROOM_BASE = mk_chatroom.api_mixin()
except Exception as _cr_exc:  # noqa: BLE001
    mk_chatroom = None
    _CHATROOM_BASE = _ChatroomStub
    logger.error(
        "[MaiKnock] 聊天室子包 chatroom/ 加载失败，聊天室功能不可用（内核本体不受影响）：%r",
        _cr_exc,
    )


# ---------------------------------------------------------------------------
# 配置模型（自动生成 config.toml 与 WebUI 配置页）
# 注意：__ui_label__ 在顶层和嵌套的 PluginConfigBase 子类上都会生效（宿主读 getattr）；
# config_version 必须位于 [plugin] 节内（宿主强制约定 runner_main.py）。
# ---------------------------------------------------------------------------


# 2026-12-24 P2-1：配置模型拆到 maiknock_config.py（上方按文件路径加载）；
# 这里保留同名模块级别名，插件其余代码引用不变。
PluginSection = _mk_config_mod.PluginSection
ReplyFormatConfig = _mk_config_mod.ReplyFormatConfig
ChatroomConfig = _mk_config_mod.ChatroomConfig
MemoryCrossConfig = _mk_config_mod.MemoryCrossConfig
VoiceConfig = _mk_config_mod.VoiceConfig
MaiknockConfig = _mk_config_mod.MaiknockConfig
_GENERAL_CONFIG_FIELDS = _mk_config_mod._GENERAL_CONFIG_FIELDS


# ---------------------------------------------------------------------------
# 插件本体
# ---------------------------------------------------------------------------


#: 下游插件 id（媒体开关的执行方）。
#: ⚠️ TTS 仍按 id 调（语音只有这一家）；**生图已在 2026-12-14 改为运行时发现**，
#:    不再写死绘图插件 id —— 见 _chatroom_send_image / chatroom/imageapi.py。
_TTS_PLUGIN_ID = "WhiteCloudOL.maimai-tts-plugin"

#: 媒体补发的错开秒数：保证**文字先发**，媒体随后单独一条
#: （顺带躲开宿主正在调本插件的 IPC 窗口——回读 / 组件调用同通道会互相等）。
_MEDIA_PUBLISH_DELAY = 5.0

#: 待办语音的有效期（秒）：回复正文登记后，宿主随即发送；
#: 超过这个时间还没发出去就作废，避免陈旧待办误伤后续消息。
_VOICE_PENDING_TTL = 300.0

#: F-13：发送钩子整体 timeout_ms=180000 ⇒ 排队 + TTS 合成 + 分块取音频
#: 必须共用一份预算，不能各自 90s/180s/180s 地加。留 8s 给钩子调度与消息组装。
_VOICE_HOOK_BUDGET_S = 172.0
_VOICE_FETCH_RESERVE_S = 3.0



def _voice_text_from_reply(text: str) -> str:
    """从回复正文里取出**要念出来的那句台词**。

    ⚠️ 三段式正文里：【…】= 内心独白（不念）、（…）= 动作描写（不念），
       剩下的才是她说出口的话。
    ⚠️ **不注入人设、不改写语气**（用户明确要求：语音不做成人设提示词）。
    """
    import re as _re

    cleaned = _re.sub(r"【[^】]*】", " ", str(text or ""))
    cleaned = _re.sub(r"（[^）]*）", " ", cleaned)
    cleaned = _re.sub(r"\([^\)]*\)", " ", cleaned)
    cleaned = _re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:600]


def _unwrap_api_result(value: Any) -> Any:
    """宿主把插件 API 的返回值包了一层 {"success":…, "result":…} ⇒ 拆到最里层。"""
    cur = value
    for _ in range(3):
        if (
            isinstance(cur, dict)
            and "success" in cur
            and isinstance(cur.get("result"), dict)
        ):
            cur = cur["result"]
            continue
        break
    return cur


#: 生图 API 的候选名字特征（小写子串匹配）。
#: ⚠️ 2026-12-14：不写死绘卷 ⇒ 换/删绘图插件不用改这里；
#:    只要 API 名里带这些特征之一，就当「生图能力」。
_IMAGE_API_HINTS = ("generate_image", "gen_image", "text2image", "text_to_image")


def _pick_image_api(apis: Any) -> Optional[Dict[str, Any]]:
    """从 ``api.list`` 的结果里挑一个生图 API（挑不到返回 None）。"""
    if not isinstance(apis, list):
        return None
    for entry in apis:
        if not isinstance(entry, dict) or not entry.get("enabled", True):
            continue
        name = str(entry.get("name") or "").lower()
        if any(hint in name for hint in _IMAGE_API_HINTS):
            return entry
    return None


def _chatroom_is_image_queued(error: Any) -> bool:
    """下游生图返回「排队中」判定（★ 2026-12-10：排队 ≠ 失败）。

    绘卷（local-comfyui）在有任务排队时会返回 ``success=False`` +
    ``error='文生图失败: [QUEUED] 当前已有画图任务在排队，请稍候'``，
    但排队的图随后会正常产出。插件不能把它当失败 ⇒ 否则误弹红字、
    还把这一幕标记结束、掐断补图链（实测 15:27/15:29 误报后图照出）。

    ⚠️ 只认**明确的排队措辞**，避免把真正的失败（超时/提示词优化失败）
    误判成排队。匹配面故意收窄：QUEUED 标签 + 中文「排队/队列」关键词。
    """
    raw = str(error or "").strip()
    if not raw:
        return False
    upper = raw.upper()
    # 最强信号：显式 [QUEUED] 标签
    if "[QUEUED]" in upper:
        return True
    # 次强信号： QUEUED 字样 + 中文排队措辞；或完整的中文排队句式
    if "QUEUED" in upper and ("排队" in raw or "队列" in raw):
        return True
    if "已有画图任务在排队" in raw or "已有任务在排队" in raw or "加入队列" in raw:
        return True
    return False


def _unwrap_api_data(value: Any) -> Any:
    """插件 API 的返回有两层外包装：宿主包 {"success":…,"result":…}，TTS 自己再包 {"ok":…,"data":…}。

    ⚠️ 两种包装混用（绘卷直接返回业务字段，TTS 统一走 ok/data）⇒ 两层都要拆。
    """
    cur = _unwrap_api_result(value)
    if (
        isinstance(cur, dict)
        and isinstance(cur.get("data"), dict)
        and ("ok" in cur or "success" in cur)
    ):
        cur = cur["data"]
    return cur


def _image_prompt_from_reply(text: str) -> str:
    """从回复正文里取出能当画面提示的部分。

    ⚠️ **只去内心独白**（【…】）：那是她心里想的，不是她做的事；
    （）动作描写留着 —— 正好就是画面。
    ⚠️ **不注入人设、不改写语气**（用户明确要求：图片不做成人设提示词）。
    """
    import re as _re

    cleaned = _re.sub(r"【[^】]*】", " ", str(text or ""))
    cleaned = _re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:600]


class MaiKnockPlugin(_CHATROOM_BASE, _EMOJI_EXT_BASE, MaiBotPlugin):
    """麦麦聊天室（含时间线 / 回复格式 / 私聊）。

    ⚠️ **基类顺序有意义**：`_CHATROOM_BASE`（聊天室的 API 混入类）在前、
       `MaiBotPlugin` 在后 ⇒
       * 宿主用 `dir(instance)` 收集组件（maibot_sdk/components.py:788），
         **MRO 上的方法都会被收进去** ⇒ 聊天室的接口照样能被 WebUI 调用；
       * 子包加载失败时 `_CHATROOM_BASE` 退化成 `_ChatroomStub` ⇒ 插件照常加载。
    """
    # B-1：挂载配置模型，宿主据此生成 config.toml 与 WebUI 配置页
    config_model = MaiknockConfig

    @classmethod
    def build_config_schema(cls, **kwargs: Any) -> Dict[str, Any]:
        """宿主「插件扩展」里的聊天室配置页留空。

        配置项已经全部收拢到聊天室使用页的「配置 → 通用」。这里返回空 Schema，
        宿主的插件配置页就不再生成任何字段卡片；config.toml 的默认值、校验和
        normalize_plugin_config 仍由 config_model 负责，不受影响。
        """
        return {
            "plugin_id": kwargs.get("plugin_id") or "maiknock.webui_companion",
            "plugin_info": {
                "name": kwargs.get("plugin_name") or "麦麦聊天室",
                "version": kwargs.get("plugin_version") or VERSION,
                "description": kwargs.get("plugin_description") or "",
                "author": kwargs.get("plugin_author") or "",
            },
            "sections": {},
            "layout": {"type": "auto", "tabs": []},
        }

    def __init__(self) -> None:
        super().__init__()
        self._data_file: Optional[Path] = None
        # 最小版锁位：per-stream 上次触发时刻 + 等待回读中的流
        # 注意：内存态在热重载时会清零——冷却的权威数据在 runtime_state.json
        # （proactive_state 段），每次触发前从盘上读，写穿回盘（审计 13:24 第 16 条）
        self._proactive_last_trigger: Dict[str, float] = {}
        # pending 锁位改存 target -> stamp（B-4：15:50 审计）。
        # 原 set 无从区分「是谁加的锁」→ _rollback_lock 无条件 discard 会把并发方
        # 刚成功的 pending 误清 → 锁位失效 → 下一轮可能在别人回读窗口内再触发。
        self._proactive_pending: Dict[str, float] = {}
        # 未完成的回读任务：热重载时 on_unload 统一取消，防孤儿任务继续发消息
        self._readback_tasks: set = set()
        # M2 扫描循环任务：单例、幂等启动（热重载不走 on_load，需多入口兜底）
        self._scan_task: Optional[asyncio.Task] = None
        # 扫描日志去重：宿主只输出插件 logger 的 info 级（debug 被过滤），
        # 故跳过原因「状态变化才打」，静默时长按 5 分钟档位变化才打，避免刷屏
        self._scan_last_reason: str = ""
        self._scan_last_silence_bucket: int = -1
        # 插件配置缓存（config.get_plugin 整份取回后本地做点分查找）
        self._config_cache: Optional[Dict[str, Any]] = None
        # 2026-12-23：这份缓存对应的（本实例 config.toml 签名, 共享控制台存储签名）。
        # 控制台数据已外置到 maichat/maiknock_data/console.json（唯一事实源），
        # 任何进程改了共享文件，其它进程靠共享文件签名变化自动失效缓存。
        self._config_cache_stamp: Optional[Tuple[Any, ...]] = None
        # 共享控制台存储（console.json）的原始读取缓存：((mtime_ns, size), data)
        self._console_store_cache: Optional[Tuple[Any, Dict[str, Any]]] = None
        # 连续配置读取失败计数（B-2：失败不写缓存，但连续失败要打 error）
        self._config_fail_count: int = 0
        # 配置自校验是否失败（C-2：插件侧用自己的模型再校验一遍宿主给的原始 TOML）
        self._config_invalid: bool = False
        # F-12（0.2.3 回归轮 2026-11-24 实测·P1）：宿主 config.get_plugin 返回的是
        # 它自己读文件后的**缓存段**（保留未知键、缺失新键不填默认值），且宿主
        # watchfiles 丢变更通知时缓存陈旧是永久的 ⇒ 开关真值一律以原始
        # config.toml 为准（_effective_style_guard）。这里缓存原始文件的
        # (mtime, [style_guard] 段)，mtime 没变就复用，变了才重读
        self._f4_raw_cache: Optional[Tuple[float, Dict[str, Any]]] = None
        # 旧格式 [style_guard.blocks] 接管的 warning 去重指纹（值组合变了才再打）
        self._f4_legacy_warn_key: Optional[Tuple[Optional[bool], Optional[bool]]] = None
        # ── 麦麦聊天室（S1 起的合并部分）────────────────────────────────
        # 共享账本（跨 Bot 交换消息的唯一载体，chatroom/ledger.py）
        self._chatroom_ledger = None
        # 我是哪个 Bot（从工作区 registry 反查，chatroom/hostinfo.py）
        self._chatroom_bot_id: str = ""
        self._chatroom_bot_name: str = ""
        # ★ 2026-12-21 造型共用：本 Bot 的造型串缓存（Hook 只读它，绝不读账本）。
        #    由后台循环从共享账本 character_appearance（按本 Bot 的成员行）拼好刷进来；
        #    Bot 级，私聊群聊共用一份，傀儡 Bot 同样生效。
        self._appearance_note: str = ""
        # ★ 2026-12-12 傀儡Bot：我是不是「傀儡」（发言权归用户、永远只读不回）。
        #    ⚠️ 由投递 worker 的后台循环刷新（它读共享账本）⇒ **钩子里只读这份缓存**，
        #    绝不在钩子里查账本（宿主在等钩子返回，同步 SQLite 读会阻塞事件循环）。
        self._chatroom_am_puppet: bool = False
        # 工作区根（Path 或 None）
        self._chatroom_workspace = None
        # maim 网关连接池（跨 Bot 递话的通道，chatroom/gateway.py）
        self._chatroom_gateway = None
        # [chatroom] 配置段的缓存（★避免在 WebUI 查询里发嵌套 RPC，见 service._chatroom_cfg）
        self._chatroom_cfg_cache: Optional[Dict[str, Any]] = None
        self._chatroom_bot_reply_timeout_seconds: int = 180
        # 组件调用进行中的计数（回读循环看到它就跳过 ⇒ 避免 IPC 通道互等死锁）
        self._chatroom_api_busy: int = 0
        # 聊天室后台初始化任务（on_load 不等它 ⇒ Runner 立刻 ready）
        self._chatroom_boot_task: Optional[asyncio.Task] = None
        # 账本切换串行锁（2026-12-01 事故修复）：宿主每次配置变更会触发两次
        # on_config_update（实测相隔 4ms），两次并发切账本 ⇒ 第二次 old.close()
        # 把第一次刚打开的账本又关掉 ⇒ 投递 worker 拿着作废连接空转，消息
        # 写进真库却投不出去。懒初始化避开 loop 绑定；进入时无 await 故原子。
        self._chatroom_switch_lock: Optional[asyncio.Lock] = None
        # 投递 worker（领单 → 递话 → 回填状态，chatroom/worker.py）
        self._chatroom_worker = None
        # 错误扫描器（把宿主的 429 等硬错误变成用户看得见的提示，chatroom/errorscan.py）
        self._chatroom_error_watcher = None
        self._chatroom_error_task = None
        # 回读器（把自己群流里的 Bot 回复收进共享账本，chatroom/collector.py）
        self._chatroom_collector = None
        self._chatroom_collector_task = None
        # 「活人感阀门」（㉚）：平时关（查看频率 0，不自言自语），递台词前开
        self._chatroom_valve = None
        # 房间虚拟群 session_id 的**快照**（{session_id: room_id}）
        # ⚠️ 由后台回读循环刷新 ⇒ **分段守卫的 Hook 只读这个** ——
        #    Hook 是同步的（宿主在等它返回）⇒ 不能在里面读账本（同步 SQLite 读会阻塞事件循环）
        self._chatroom_sessions_cache: Dict[str, str] = {}
        # ★ 2026-12-07「设定卡只活一幕」：每个流的「当前幕窗口」快照
        #    {session_id: {"latest": 最新幕 id, "inflight": [她手里在途单所属幕]}}
        #    注入钩子是同步的、不能读账本 ⇒ 由后台循环刷新，钩子只读这份。
        self._chatroom_card_windows: Dict[str, Dict[str, Any]] = {}
        # ★ 2026-12-10：生图失败 ⇒ **这一幕直接结束** ⇒ 记「失败的幕 id」。
        #    同一幕里再来的生图请求一律跳过（不补图、不追加）；对方又说话
        #    （新的一幕，segment 变了）⇒ 自动解封。
        self._chatroom_media_failed: Dict[str, str] = {}
        self._chatroom_voice_configured: Dict[str, bool] = {}
        # ★ 2026-12-20：每个 Bot 是否已配置可用的生图模型（未配置 ⇒ 图片按钮禁用、概率固定 0%）
        self._chatroom_image_configured: Dict[str, bool] = {}
        self._chatroom_voice_pending: Dict[str, Dict[str, Any]] = {}
        # ★ 2026-12-17：每幕固定一组生图/生语音的抽样随机数 ——
        #   voice/after_response 两个 Hook 对同一幕必须得到同一个判定，
        #   否则会出现「语音说要生成、图片说不生成」的自相矛盾。
        self._chatroom_media_prob_rolls: Dict[str, Dict[str, float]] = {}
        # ★ 2026-12-18：每轮回复开始时冻结一次媒体按钮状态；after_response 不能重新读
        #   用户在回复进行中刚改过的行内按钮，否则「下一次回复建议」会变成当前轮命令。
        self._chatroom_media_reply_snapshots: Dict[str, Dict[str, Any]] = {}
        # ★ 2026-12-14「她画了就不补」：{session_id: {"scene": 幕 id, "at": 时间戳}}
        #   她这轮**自己**甩过一张「工具裸图」（正文恰好 `[图片]` + 真图片段，
        #   与 collector 的 is_tool_image 同口径）⇒ 记一笔；after_response 钩子
        #   据此**不再补图**。根因：宿主是 deferred tools 机制，planner 里摘不掉
        #   绘卷的 draw_picture（工具不在 tool_definitions 里，是她 tool_search
        #   搜出来再调的）⇒ 只能在「事后」判，见 _chatroom_tool_image_guard。
        self._chatroom_tool_image_scene: Dict[str, Dict[str, Any]] = {}
        # 「Bot 资料」（头像文件 / 本 Bot 的 bot_config.toml）的签名缓存：
        # 心跳里比对，变了才重写账本 ⇒ 在宿主私聊窗口换头像/改名字后自动刷新（免重启）。
        self._chatroom_profile_sig: Optional[tuple] = None
        self._chatroom_profile_report_task: Optional[asyncio.Task] = None
        # 相通组自动轮询（2026-12-02）：账本是所有 Bot 共享的，但相通组每个 Bot
        # 各自一份 ⇒ Bot2 建角色后 Bot1 无从感知。低频比对成员签名，变了才同步。
        self._chatroom_sg_poll_task: Optional[asyncio.Task] = None
        self._chatroom_sg_sig: Optional[tuple] = None
        # 2026-12-15：宿主快捷开关「镜像随动」——宿主 bot_config.toml 变了就把真值
        # 刷进插件 config.toml（面板只是宿主配置的便捷入口，宿主才是唯一真值源）。
        self._host_shortcut_watch_task: Optional[asyncio.Task] = None
        self._host_shortcut_sig: Optional[tuple] = None

    # ---- 生命周期（B-2：宿主只调用 on_load/on_unload/on_config_update）----

    # ── 内置生图：聊天流 LLM 画图工具（2026-12-20 合并自画图插件）────

    _DRAW_TOOL_DESCRIPTION = (
        "智能图片生成：根据描述生成图片。"
        "仅在用户明确要求画图、生成图片时使用。"
        "不要响应发给其他机器人的画图命令（如 /nai、/sd、/mj）。"
    )

    _DRAW_TOOL_PARAMETERS = {
        "description": {
            "type": "string",
            "description": "图片描述文本（中文或英文均可），例如用户说'画一只小猫'则填写'一只小猫'。必填。",
            "required": True,
        },
        "model_id": {
            "type": "string",
            "description": "可选：要使用的模型 ID（如 model1）。不填则使用默认模型。",
        },
    }

    @Tool(
        "draw_picture",
        description=_DRAW_TOOL_DESCRIPTION,
        parameters=_DRAW_TOOL_PARAMETERS,
        timeout_ms=660000,
    )
    async def handle_draw_picture(self, **kwargs: Any):
        """智能生图入口（@Tool）：委托给聊天室内置生图 pipeline。"""
        try:
            host = self._svc()._imagegen().host
            from maichat_chatroom.imagegen.pipeline import (
                build_request_from_tool_kwargs,
                make_pipeline_context,
            )
            from maichat_chatroom.imagegen.host import _remove_decrypted_latent

            req = await build_request_from_tool_kwargs(host, kwargs)
            if req is None:
                return False, "已跳过"
            # ★ 2026-12-20 按 Bot 分流生图模型：Bot 配了专属模型 ⇒ 工具图也用它；
            #   生图闸门按模型卡片分流（image:<模型id>），同一模型卡片共用并发槽数。
            bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
            routed_model = await self._resolve_bot_image_model(bot_id) if bot_id else ""
            if routed_model:
                req.model_id = routed_model
            from maichat_chatroom.imagegen.config.model_registry import resolve_txt2img_model
            gate_model = str(req.model_id or "").strip() or resolve_txt2img_model(host)
            pipeline = host._get_pipeline()
            pipeline_ctx = make_pipeline_context(host, req)
            gate_mgr = self._chatroom_media_gate_mgr()
            if gate_mgr is not None:
                g_limit, g_wait = self._chatroom_media_gate_settings("image")
                gate_label = "智能生图 模型=%s 提示词=%s" % (
                    gate_model, (req.description or "")[:40]
                )
                async with gate_mgr.slot(
                    f"image:{gate_model}", limit=g_limit, label=gate_label, wait_timeout=g_wait
                ) as gate_ok:
                    if not gate_ok:
                        return False, f"生图排队超时（等了 {g_wait:.0f}s 仍未轮到）"
                    if not await self._chatroom_media_lease_guard(gate_ok, "生图"):
                        return False, "生图闸门租约失效，已放弃生成"
                    out = await pipeline.run(req, pipeline_ctx)
            else:
                out = await pipeline.run(req, pipeline_ctx)
            if out.success:
                _remove_decrypted_latent(str(req.extras.get("decrypted_latent_path") or ""), req.log_prefix)
            return out.success, out.user_message or out.error or ("生成成功" if out.success else "生成失败")
        except (ValueError, RuntimeError) as exc:
            logger.warning("[MaiKnock][内置生图] 智能生图已停止：%s", exc)
            return False, str(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[MaiKnock][内置生图] 智能生图异常")
            return False, str(exc)

    async def on_load(self) -> None:
        self._data_file = self._ensure_data_dir()
        logger.info("[MaiKnock] 插件加载：v%s，数据目录：%s", VERSION, self._data_file)
        self._check_version_consistency()
        # 跨流记忆：首次加载即把宿主 bot_config.toml 现状回显到插件 config.toml，
        # 配置窗口才会渲染「跨流记忆」这一组（宿主按 config.toml 已有分组渲染）。
        # ⚠️ 必须在 on_load 做 —— on_config_update 只有 WebUI 保存时才触发，
        #    等用户点保存就永远看不到这组配置（鸡生蛋）。
        try:
            self._sync_memory_cross_config({})
            self._sync_host_shortcuts({})
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][跨流记忆] 启动回显失败：%r", exc)
        # 2026-12-23：控制台按 bot_id 的克隆种子对账（加载即做一次，别等后台聊天室初始化）
        try:
            self._console_seed_reconcile()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][克隆种子] 加载对账失败：%r", exc)
        # 2026-12-15：宿主快捷开关镜像随动（5 秒 stat 宿主 bot_config.toml，变了才刷）
        self._ensure_host_shortcut_watch()
        # C-2：加载即体检——用插件自己的模型校验一遍读到的配置，
        # 让「配置非法」这件事在插件侧也留一条带字段名的日志（宿主日志有，插件侧原本零日志）
        try:
            raw_cfg = await self._plugin_config()
            self._validate_config_self(raw_cfg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 加载时配置自校验未能完成：%r", exc)
        # F-10/F-12：预热原始 config.toml 缓存并提前告警旧格式——
        # 开关真值每次 gate 都以原始文件为准（_effective_style_guard），
        # 这里只是让迁移 warning 在加载时就打出来，不等第一条消息
        self._detect_legacy_style_guard()
        self._ensure_scan_loop()
        # ⚠️⚠️⚠️ **聊天室的初始化必须放后台，on_load 立刻返回！**
        #
        # 宿主的「注册自定义页」阶段会**同步等**插件回一个
        # `plugin.webui.reload_documents` 的 RPC（宿主 src/webui/routers/plugin/
        # webui_extensions.py:165 → supervisor.reload_webui_documents）。
        # 而插件的 recv_loop 要等 Runner 初始化完成才启动
        # （rpc_client.py:141 在握手之后才 create_task(_recv_loop)）⇒
        # **插件 on_load 里 await 慢操作 ⇒ 两边互等 ⇒ Runner 永远不 ready**
        # ⇒ 表现为：health check 一直超时、宿主反复重启 Runner、
        #            页面的组件调用全部超时（而宿主自己的 API 一切正常）。
        #
        # ⇒ 实证：把 webui.json 挪走（没有那个调用）⇒ health check 立刻恢复正常。
        self._chatroom_boot_task = asyncio.create_task(self._chatroom_bootstrap_bg())
        # ★ 2026-12-14：生图 API 的发现放**后台**（见 _media_probe_api_list 的注释）。
        #   hook 里只读缓存 ⇒ 发现接口就算挂死，也绝不会连累任何一条聊天回复。
        self._media_api_discover_task = asyncio.create_task(self._media_image_api_loop())

    # ------------------------------------------------------------------
    # 麦麦聊天室 · 启动准备
    #
    # ⚠️ **任何一步失败都只记日志、不抛异常** —— 聊天室不可用不该把内核带下水。
    # ⚠️ 账本在**加载时就打开并建表**：路径不对、权限不够、目录不存在这类问题
    #    应当在日志里当场暴露，而不是等到 S5 递话时才发现。
    # ------------------------------------------------------------------

    async def _chatroom_config(self) -> Dict[str, Any]:
        """读插件配置的 [chatroom] 段（读不到就返回空 dict ⇒ 全走默认）。"""
        try:
            raw = await self._plugin_config()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 读取配置失败，走默认值：%r", exc)
            return {}
        if not isinstance(raw, dict):
            return {}
        cfg = raw.get("chatroom")
        return cfg if isinstance(cfg, dict) else {}

    async def _chatroom_bootstrap_bg(self) -> None:
        """后台初始化聊天室（读配置 → 定位工作区 → 开账本 → 连网关 → 起循环）。

        ⚠️ **整个过程放在后台 task 里跑**，on_load 不等它 —— 理由见 on_load 处的注释。
        """
        try:
            await self._chatroom_refresh_cfg_cache()
            await self._chatroom_bootstrap()
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 后台初始化失败：%r", exc)
            return
        # 2026-12-02：启动时为「已有的」角色/房间静默补建宿主聊天流（跨流记忆前置件）。
        # 只补建、不删流；失败只记日志，绝不影响聊天室其余初始化。
        if mk_chatroom is not None:
            try:
                svc = self._svc()
                if svc is not None:
                    await svc.restore_state()
                    await svc.ensure_host_chat_streams()
                    # ★ 2026-12-28（方案②临时绕路）：启动时预热 /clear 白名单（有变化才写盘、
                    #   宿主会热重载一次，但不在回档中途写 ⇒ 不打断正在生成的请求）。
                    try:
                        await svc.prewarm_host_clear_whitelist()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[MaiKnock][回档] 启动预热 /clear 白名单失败：%r", exc)
                    # 启动时也按概率 0/1 把行内按钮对齐一次（配置可能是手改的）
                    try:
                        link = await svc.sync_media_prefs_to_probability()
                        if link.get("updated"):
                            logger.info(
                                "[MaiKnock][媒体开关] 启动按概率联动了 %d 个行内按钮",
                                link["updated"],
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[MaiKnock][媒体开关] 启动联动行内按钮失败：%r", exc)
                    # ★ 2026-12-15：僵尸流清理——每次启动都清一次（用户拍板，由「每天首次」改来）。
                    #   开关 auto_purge_deleted_bot_streams 决定清不清（隐藏配置）。
                    #   失败只记日志，不影响启动。
                    try:
                        purge_report = await svc.maybe_purge_deleted_bot_streams()
                        if purge_report.get("purged"):
                            logger.info(
                                "[MaiKnock][聊天室][僵尸流清理] 已清 %d 个已删 Bot 的私聊流：%s",
                                len(purge_report["purged"]), purge_report["purged"],
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[MaiKnock][聊天室][僵尸流清理] 每日清理失败：%r", exc)
                    # ★ 2026-12-17：首次启动体检一次垃圾人物画像（只清无主空壳，
                    #   有记忆的画像/麦麦自己的 self 画像一律保留）。
                    try:
                        sweep_report = await svc.maybe_sweep_orphan_personas()
                        if sweep_report.get("purged"):
                            logger.info(
                                "[MaiKnock][聊天室][画像体检] 已清 %d 个无主画像"
                                "（其中已删 Bot 带记忆 %d 个）：%s",
                                len(sweep_report["purged"]),
                                len(sweep_report.get("purged_with_memory") or []),
                                ",".join(str(x)[:12] for x in sweep_report["purged"][:5]),
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[MaiKnock][聊天室][画像体检] 失败：%r", exc)
                    # ★ 2026-12-17：同批孤儿体检 —— 清掉 bot_config.toml 里
                    #   「宿主侧已删 Bot」的私聊暂停规则（傀儡回投流遗留，
                    #   宿主 WebUI 删规则对不存在的流会 404，历史一直删不掉）。
                    try:
                        pause_report = await svc.maybe_sweep_orphan_private_pauses()
                        if pause_report.get("removed"):
                            logger.info(
                                "[MaiKnock][私聊暂停][体检] 已清 %d 条已删 Bot 的规则：%s",
                                len(pause_report["removed"]),
                                ",".join(str(x)[:24] for x in pause_report["removed"][:5]),
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[MaiKnock][私聊暂停][体检] 失败：%r", exc)
                    # ★ 2026-12-17：同批体检的第三块 —— 账本 / 插件缓存里
                    #   按 bot_id 记的其它死数据（bot_status / timeline_clock /
                    #   stream_pref / puppet_think_task / bot_timelines.json 等）。
                    try:
                        stale_report = await svc.maybe_sweep_orphan_bot_data()
                        if stale_report.get("orphans"):
                            logger.info(
                                "[MaiKnock][孤儿数据][体检] 已清 %d 个已删 Bot 的残留：%s",
                                len(stale_report["orphans"]),
                                str(stale_report.get("removed") or "")[:300],
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[MaiKnock][孤儿数据][体检] 失败：%r", exc)
                    # 流齐后同步相通组（总闸在 sync_sharing_group 内读）。
                    # retry=3：Bot 的 WebUI 通道比插件晚就绪（实测 1.5 秒），
                    # 503 时等 2/4/8 秒重试，不直连写库（会被宿主快照覆盖）。
                    await svc.sync_sharing_group(retry_on_not_ready=3)
                    # ★ 2026-12-17：启动时把角色当前名字对齐宿主画像 ——
                    #    宿主按账号建档后不改名，历史遗留的旧名会让 Bot 叫错人。
                    try:
                        persona_report = await svc.reconcile_host_personas()
                        if persona_report.get("renamed"):
                            logger.info(
                                "[MaiKnock][聊天室][画像] 已同步角色改名：%s",
                                "；".join(persona_report["renamed"]),
                            )
                        elif not persona_report.get("ok"):
                            logger.debug(
                                "[MaiKnock][聊天室][画像] 本次未同步：%s",
                                persona_report.get("errors") or persona_report.get("error"),
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[MaiKnock][聊天室][画像] 启动同步失败：%r", exc)
                    # 启动后记录基线签名，并起轮询：其他 Bot 改共享账本时本 Bot 自动跟上。
                    self._chatroom_sg_sig = await self._chatroom_sg_members_signature()
                    if self._chatroom_sg_poll_task is None:
                        self._chatroom_sg_poll_task = asyncio.create_task(
                            self._chatroom_sg_poll_loop()
                        )
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室][自动建流/相通组] 启动补齐失败：%r", exc)

    async def _chatroom_sg_members_signature(self) -> Optional[tuple]:
        """共享账本里「角色账号 + 房间 id」的稳定签名。

        ⚠️ **房间部分必须读账本实时快照**，不能用本进程内存态 ``svc._rooms``：
        别的进程删了房间时，本进程内存里还留着 ⇒ 签名不变 ⇒ 永远不会触发同步
        ⇒ 本 Bot 的相通组里会一直留着已删会话（``member_ids`` 只收宿主已存在的
        session_id，留着就是坏成员）。
        """
        svc = self._svc()
        if svc is None:
            return None
        try:
            # ★ 2026-12-13 修「克隆新 Bot 后傀儡不建流」：签名原来只算 user_role
            #   + 房间 ⇒ 账本 Bot 成员变化（克隆出新正常 Bot）时签名不变，轮询
            #   不触发 ⇒ 傀儡 Bot 永远不知道来了新正常 Bot，不建逆向采集流。
            #   改为直接用建流清单的账号集合做签名（与 _stream_targets 同口径）。
            targets = await svc._stream_targets()
            accounts = tuple(sorted(
                (str((a or {}).get("chat_type") or ""),
                 str((a or {}).get("user_id") or ""),
                 str((a or {}).get("group_id") or ""))
                for _label, a in targets
            ))
            # ★ 2026-12-17：画像显示名也进签名 ——
            #   角色改名 / 房间改名 / 宿主侧把 Bot 改名，都要唤醒画像对账，
            #   不能只在插件自己的改名接口里同步（那会刻舟求剑）。
            try:
                names = tuple(sorted(
                    (str(e.get("account") or ""), str(e.get("display_name") or ""))
                    for e in svc.host_persona_entries()
                ))
            except Exception as exc:  # noqa: BLE001
                logger.debug("[聊天室][画像] 读展示名签名失败：%r", exc)
                names = ()
            return accounts, names
        except Exception as exc:  # noqa: BLE001
            logger.debug("[聊天室][相通组] 读成员签名失败：%r", exc)
            return None

    async def _chatroom_sg_poll_loop(self) -> None:
        """定期比对共享账本成员签名，变了才同步本 Bot 的相通组。

        ⚠️ 账本共享（`maichat/chatroom.db`）、相通组每 Bot 独立 ⇒ 没有这个循环时，
        Bot2 建的角色要等 Bot1 自己有操作（变更钩子）才会进 Bot1 的组。
        10 秒一次 + 签名未变不调用接口 ⇒ 平时零开销；失败只记日志，静默重试。
        """
        while True:
            try:
                await asyncio.sleep(10.0)
                sg_sig = await self._chatroom_sg_members_signature()
                if sg_sig is None or sg_sig == self._chatroom_sg_sig:
                    continue
                svc = self._svc()
                if svc is None:
                    continue
                # ⚠️ 组件调用正在进行（写操作在飞）⇒ 本轮跳过：
                #    restore_state 会用账本覆盖内存态，别在写操作中间插一脚。
                if int(getattr(self, "_chatroom_api_busy", 0) or 0) > 0:
                    continue
                # 账本变了（别的进程改了房间/角色）⇒ 先刷新本进程内存态，
                # 页面上的房间列表才不会一直显示已经被解散的房间。
                try:
                    await svc.restore_state()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[聊天室][相通组] 刷新内存态失败（不阻断同步）：%r", exc)
                # ⚠️ 2026-12-06 P1「防孤儿」：**先补建聊天流，再同步相通组**。
                #    相通组的 member_ids 只收宿主**确实存在**的 session；宿主里
                #    还没建的流（房间刚建、群流实例未创建）会被宿主打回
                #    409「聊天流不存在：xxx」⇒ **整次同步失败** ⇒ 本 Bot 的
                #    相通组从此更新不了（**已删会话也去不掉**）⇒ 孤儿。
                #    只在签名变化时走这条路，频率低（平时零开销）。
                try:
                    await svc.ensure_host_chat_streams()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[聊天室][相通组] 补建聊天流失败（可能同步不通）：%r", exc)
                report = await svc.sync_sharing_group()
                if report.get("ok"):
                    self._chatroom_sg_sig = sg_sig
                    logger.debug("[聊天室][相通组] 账本成员变化已同步：%s", report.get("action"))
                # ★ 画像对账独立于相通组：宿主侧改了 Bot 名 / 房间名后签名一变，
                #   哪怕组同步失败也要把名字对齐，避免按旧名片认人。
                try:
                    persona_report = await svc.reconcile_host_personas()
                    if persona_report.get("renamed"):
                        logger.info(
                            "[MaiKnock][聊天室][画像] 已同步改名：%s",
                            "；".join(persona_report["renamed"]),
                        )
                except asyncio.CancelledError:
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[MaiKnock][聊天室][画像] 对账失败：%r", exc)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("[聊天室][相通组] 轮询异常：%r", exc)

    async def _chatroom_stop_runtime(self) -> None:
        """停掉聊天室的全部运行时组件（重连账本/卸载时复用清理口径）。

        ⚠️ 不停「主动扫描循环」（那是插件本体功能，跟聊天室数据源无关）。
        """
        if self._chatroom_sg_poll_task is not None:
            self._chatroom_sg_poll_task.cancel()
            self._chatroom_sg_poll_task = None
        self._chatroom_sg_sig = None   # 引用一起清，避免重启后基线是旧的（吸取 error_watcher 教训）
        if self._chatroom_error_task is not None:
            self._chatroom_error_task.cancel()
            self._chatroom_error_task = None
        # ⚠️⚠️ 对象引用必须一起清（2026-12-02 事故根因）：
        #    只 cancel task、不清 _chatroom_error_watcher / _chatroom_collector
        #    ⇒ 重连账本重启时 _chatroom_start_error_watcher 的
        #       `if self._chatroom_error_watcher is not None: return` 提前返回，
        #       连带跳过它末尾的 _chatroom_start_collector()
        #    ⇒ 投递 worker 在跑、回读循环却永久没了 ⇒ Bot 思考/生图了但回复
        #       永远进不了共享账本 ⇒ 前端一直「等待中」（实测 Bot1 复现）。
        self._chatroom_error_watcher = None
        self._chatroom_collector = None
        if self._chatroom_collector_task is not None:
            self._chatroom_collector_task.cancel()
            self._chatroom_collector_task = None
        if getattr(self, "_chatroom_private_guard_task", None) is not None:
            self._chatroom_private_guard_task.cancel()
            self._chatroom_private_guard_task = None
        # ★ 2026-12-09：还没跑完的「立即关阀」任务也收掉（否则热重载后成孤儿任务）
        for _t in list(getattr(self, "_chatroom_valve_close_tasks", None) or ()):
            try:
                _t.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._chatroom_valve_close_tasks = set()
        # ★ R-02（2026-12-31）：预热关阀未核实后的补关任务也要收掉（否则热重载后成孤儿）
        for _t in list(getattr(self, "_chatroom_valve_recheck_tasks", None) or ()):
            try:
                _t.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._chatroom_valve_recheck_tasks = set()
        self._chatroom_valve_recheck_pending = {}
        if self._chatroom_worker is not None:
            try:
                await self._chatroom_worker.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 停投递循环时出错：%r", exc)
            self._chatroom_worker = None
        if self._chatroom_gateway is not None:
            try:
                await self._chatroom_gateway.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 关闭消息网关时出错：%r", exc)
            self._chatroom_gateway = None
        logger.info("[MaiKnock][聊天室] 运行时已停（网关/worker/回读/错误扫描）")

    async def _chatroom_switch_ledger(self, cfg: Dict[str, Any], runtime: bool = True) -> None:
        """重连共享账本并重置内存态（聊天室恒 real，无演示模式）。"""
        # ⚠️⚠️ **整段串行化**（2026-12-01 事故根因）：宿主每次配置变更会连发
        #    两次 on_config_update（实测间隔 4ms）。原来「先查 _chatroom_data_source
        #    再 later 赋值」是两段式，两次协程都通过幂等检查 ⇒ 各自 close 旧账本
        #    ⇒ 后一个把前一个刚 open 的账本又关掉 ⇒ 投递 worker 永久拿着
        #    _conn=None 的账本，报「账本未打开」，消息写进真库却领不了单。
        #    ⇒ 锁内**再查一次**才算数；且锁覆盖到 runtime 启停结束。
        if self._chatroom_switch_lock is None:
            self._chatroom_switch_lock = asyncio.Lock()
        async with self._chatroom_switch_lock:
            if getattr(self, "_chatroom_ledger_ready", False):
                return                  # 锁内二次校验：已连真账本 ⇒ 幂等跳过
            await self._chatroom_switch_ledger_locked(cfg, runtime)

    async def _chatroom_switch_ledger_locked(
        self, cfg: Dict[str, Any], runtime: bool
    ) -> None:
        """切换的实际动作（调用方必须已持有 _chatroom_switch_lock）。"""
        workspace = getattr(self, "_chatroom_workspace", None)
        if workspace is None:
            return
        real_path = mk_chatroom.hostinfo.default_ledger_path(workspace)

        # ⚠️ **顺序铁律（2026-12-01 事故）**：必须先停掉所有持有旧账本引用的
        #    运行时组件（worker / collector / error watcher / 网关），再关旧账本。
        #    否则 worker 的 run_forever 还在每 2s 用那个已被 close 的连接领单 ⇒
        #    「账本未打开」刷屏，投递链永久断掉（真库有消息但麦麦收不到）。
        await self._chatroom_stop_runtime()

        # 关掉旧账本连接（Windows 上文件被占着就删不掉 ⇒ 必须先关）
        old = getattr(self, "_chatroom_ledger", None)
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
            self._chatroom_ledger = None

        ledger_path = real_path

        try:
            ledger = mk_chatroom.ChatroomLedger(
                ledger_path, bot_id=self._chatroom_bot_id
            )
            ledger.open()
        except Exception as exc:  # noqa: BLE001
            logger.error("[MaiKnock][聊天室] 打开账本失败（%s）：%r", ledger_path, exc)
            return
        self._chatroom_ledger = ledger
        self._chatroom_ledger_ready = True
        # 内存态作废：下次组件调用重建 service ⇒ 从新账本读
        self._chatroom = None
        logger.info("[MaiKnock][聊天室] 账本已重连：账本=%s", ledger_path)

        # ⚠️ 运行时必须跟着模式走（2026-12-01 缺陷修复）：
        #   real 靠网关 keepalive 的打卡回调刷新 bot_status.updated_at，
        #   roster 才不会把 Bot 判成「心跳超时 ⇒ stopped」。只在插件加载时
        #   启一次还不够 —— 配置窗口热切换时必须同步启停，否则切到 real 后
        #   心跳永远不刷、全部 Bot 禁用（用户实测）。
        if not runtime:
            return                      # 首次 bootstrap：调用方会自己走 gateway bootstrap
        await self._chatroom_gateway_bootstrap(cfg)
        # ★ 2026-12-15：热切后补回 service 内存态与相通组轮询。
        #   复核 F-42：这段**不是死分支** —— on_config_update 在 :2960 仍会
        #   以 runtime=True 调 _chatroom_switch_ledger，恒 real 只删了 mock/shell
        #   切换，没删配置热重载路径；删掉这里会让媒体缓存重新永远未命中。
        #   上面刚把 self._chatroom 置 None；原路径只起网关/投递/回读 ⇒
        #   self._chatroom 一直是 None ⇒ 媒体开关缓存（_chatroom_refresh_media_cache）
        #   每次都直接 return ⇒ Hook 查开关永远「缓存未命中」（群聊语音/图片不生效），
        #   其它依赖 svc 内存态（我的角色私聊 session 集合等）也一起丢。
        try:
            svc = self._svc()
            if svc is not None:
                await svc.restore_state()
                await svc.sync_sharing_group()
                self._chatroom_sg_sig = await self._chatroom_sg_members_signature()
                if self._chatroom_sg_poll_task is None:
                    self._chatroom_sg_poll_task = asyncio.create_task(
                        self._chatroom_sg_poll_loop()
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 重连后恢复服务/相通组失败：%r", exc)
        logger.info("[MaiKnock][聊天室] 运行时已启动，等待网关心跳恢复")

    async def _chatroom_bootstrap(self) -> None:
        """定位工作区 → 认出我是哪个 Bot → 打开共享账本。"""
        if mk_chatroom is None:
            logger.warning("[MaiKnock][聊天室] 子包未加载，聊天室不可用")
            return
        data_dir = getattr(getattr(self.ctx, "paths", None), "data_dir", None)
        if data_dir is None:
            logger.warning("[MaiKnock][聊天室] 拿不到插件数据目录，聊天室不可用")
            return
        workspace = mk_chatroom.hostinfo.find_workspace_root(Path(data_dir))
        if workspace is None:
            logger.warning(
                "[MaiKnock][聊天室] 找不到工作区根（从 %s 向上找 %s/%s 失败），聊天室不可用",
                data_dir, mk_chatroom.hostinfo.HOST_DIR_NAME, mk_chatroom.hostinfo.REGISTRY_FILE_NAME,
            )
            return
        self._chatroom_workspace = workspace
        me = mk_chatroom.hostinfo.resolve_self_bot(workspace, Path(data_dir))
        if me is None:
            logger.warning("[MaiKnock][聊天室] 认不出自己是哪个 Bot（registry 里没有匹配的工作目录），聊天室不可用")
            return
        self._chatroom_bot_id = str(me.get("bot_id") or "")
        self._chatroom_bot_name = str(me.get("name") or "")
        # 自己 Bot 的工作目录（算自己那份 bot_config.toml 的路径用）
        self._chatroom_self_directory = str(me.get("directory") or ".")
        # 2026-12-23：控制台按 bot_id 的克隆种子对账（已配置刷新 / 新克隆继承）
        try:
            self._console_seed_reconcile()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][克隆种子] 启动对账失败：%r", exc)
        # 上次同步过「静默关闭规则」的房间集合（变了才重写配置）
        self._chatroom_synced_room_ids: Optional[frozenset] = None

        cfg = await self._chatroom_config()
        # 账本路径由**工作区根**推导 ⇒ 一号二号拿到的是同一个路径，不用人工对齐。
        ledger_path = mk_chatroom.hostinfo.default_ledger_path(workspace)
        logger.info(
            "[MaiKnock][聊天室] 配置：账本=%s（聊天室恒开、恒 real）",
            ledger_path,
        )
        # 工作区就绪时无条件连真账本（聊天室恒 real）。
        await self._chatroom_switch_ledger(cfg, runtime=False)  # 后面 gateway_bootstrap 会启运行时
        if getattr(self, "_chatroom_ledger", None) is None:
            return
        logger.info(
            "[MaiKnock][聊天室] 已就绪：我是 %s（bot_id=%s），账本=%s，工作区=%s",
            self._chatroom_bot_name or "（未命名）", self._chatroom_bot_id[:12] or "（空）",
            getattr(getattr(self, "_chatroom_ledger", None), "path", ledger_path), workspace,
        )
        await self._chatroom_gateway_bootstrap(cfg)

    async def _chatroom_gateway_bootstrap(self, cfg: Dict[str, Any]) -> None:
        """连上**本 Bot 自己**的 maim 网关（接入校验的**握手层**）。

        ⚠️ **只连自己**：方案 B（各 Bot 的代理实例各递各的）下，每个实例只需要
        知道自己那个 Bot 的 key —— 别的 Bot 的 key 根本不该出现在本进程里
        （凭据隔离）。别的 Bot 的状态由它们各自的实例写进共享账本。

        ⚠️ 2026-12-15：聊天室已是插件本体、恒开恒 real，不再有总开关与 mock 演示模式；
           原两道门槛（data_source / enabled）随之删除。
        """
        # Key 自动读**本 Bot 自己**那份 bot_config.toml ⇒ 凭据只有一处、不在插件配置里散落。
        # 每个实例只读自己那份（路径由 resolve_self_bot 得到的 directory 推导），别的 Bot 的 key 不进本进程。
        api_key = ""
        try:
            import tomllib
            cfg_path = mk_chatroom.hostinfo.bot_config_path(
                self._chatroom_workspace, self._chatroom_self_directory
            )
            with open(cfg_path, "rb") as fh:
                bot_cfg = tomllib.load(fh)
            maim = bot_cfg.get("maim_message") if isinstance(bot_cfg, dict) else None
            keys = maim.get("api_server_allowed_api_keys") if isinstance(maim, dict) else None
            if isinstance(keys, list) and keys:
                api_key = str(keys[0]).strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 读本 Bot 的消息服务 Key 失败：%r", exc)
        if not api_key:
            logger.warning(
                "[MaiKnock][聊天室] bot_config.toml 里 [maim_message].api_server_allowed_api_keys 为空，"
                "跳过握手（接入校验的握手层会判为未就绪）"
            )
            return
        port = mk_chatroom.hostinfo.read_webui_port(self._chatroom_workspace)
        pool = mk_chatroom.GatewayPool(host="127.0.0.1", port=port)
        pool.set_api_key(self._chatroom_bot_id, api_key)
        self._chatroom_gateway = pool
        # ⚠️⚠️ **连接状态变化 ⇒ 立刻重写账本**（2026-11-28 恢复机制的根因修复）：
        #    以前只在初始化报一次状态，保活循环后来重连成功了也没人改账本 ⇒
        #    二号明明连上了，账本还停在 403 的 gateway_off ⇒ 页面一直禁用。
        #    现在连上/断开都会回调这里重写状态，前端轮询读到 ready 就会自动解禁。
        conn = pool.connection(self._chatroom_bot_id)
        if conn is not None:
            conn.set_connection_change_callback(self._chatroom_on_connection_change)
            conn.set_heartbeat_callback(self._chatroom_on_heartbeat)
        conn = await pool.get(self._chatroom_bot_id)
        # ⚠️⚠️ **握手失败也要把「后台活儿」全起起来** ——
        #    插件的 on_load 比宿主的消息服务启动**早**（宿主要先把
        #    `/_maim/api` 路由挂到内部 FastAPI 上），所以**第一次握手大概率失败**。
        #    ⇒ 以前这里 `return` 掉 ⇒ 保活不起、**投递循环也不起**、错误扫描也不起
        #    ⇒ Bot 看起来「已就绪」但其实啥都不干（实测：二号重启后一直 403，
        #      网关几秒后就绪了，可它永远没去重连，也没递话）。
        #    ⇒ 改成：**保活负责重连，投递/回读/错误扫描一律照常起**。
        if conn is None or not conn.connected:
            reason = (conn.last_error if conn else "未知原因") or "未知原因"
            logger.warning(
                "[MaiKnock][聊天室] 握手层未通过（Bot %s）：%s ⇒ 已交给保活循环重连",
                self._chatroom_bot_id[:12], reason,
            )
            # ⚠️ pool.get() 失败时会返回 None ⇒ 拿不到连接对象 ⇒ 起不了保活。
            #    ⇒ 这里直接用 pool 里的连接对象（set_api_key 时已经建好）。
            conn = pool.connection(self._chatroom_bot_id)
            if conn is None:
                logger.error("[MaiKnock][聊天室] 拿不到自己的网关连接对象，无法保活")
                return
            await conn.start_keepalive()
        else:
            await conn.start_keepalive()
            logger.info(
                "[MaiKnock][聊天室] 握手层通过：已连上 %s 的消息网关（%s）",
                self._chatroom_bot_id[:12], conn.endpoint(),
            )
        # ⚠️ **不论握手成没成，投递/回读/错误扫描都要起** ——
        #    它们各自会等连接可用（投递走 pool.send_text ⇒ 内部会重连）。
        await self._chatroom_start_worker()
        await self._chatroom_report_status()

    async def _chatroom_start_worker(self) -> None:
        """起投递循环：把账本里派给**本 Bot** 的台词递进本 Bot 的虚拟群。

        ⚠️ **各 Bot 各领各的单**（方案 B）：每个实例只用自己的 key 递给自己，
        跨 Bot 的协调靠共享账本里的投递任务。
        """
        if self._chatroom_worker is not None:
            return
        ledger = self._chatroom_ledger
        pool = self._chatroom_gateway
        if ledger is None or pool is None:
            return
        if self._chatroom_valve is None:
            async def _valve_call(name: str, **args):
                return await self.ctx.call_capability(name, **args)
            self._chatroom_valve = mk_chatroom.TalkValve(_valve_call, log=logger)
        worker = mk_chatroom.DeliveryWorker(
            ledger, pool, self._chatroom_bot_id,
            valve=self._chatroom_valve,
            rpc_allowed=lambda: getattr(self, "_chatroom_api_busy", 0) == 0,
            on_listen_delivered=self._chatroom_on_listen_delivered,
            on_puppet_state=self._chatroom_on_puppet_state,
            on_puppet_private_pause=self._chatroom_puppet_private_pause,
            on_puppet_think=self._chatroom_puppet_think,
        )
        worker.start()
        self._chatroom_worker = worker
        logger.info("[MaiKnock][聊天室] 频率阀门已挂到投递循环（递台词前开阀，空闲由回读循环关阀）")
        # ⚠️ **先把 session_id 快照填上** —— 分段守卫的 Hook 靠它判别，
        #    而后台回读循环要等 5 秒才跑第一轮 ⇒ 不预热的话
        #    **插件重载后的第一条聊天消息不会被保护**（会被拆成多个气泡）。
        try:
            await self._chatroom_room_sessions_async()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 预热房间会话快照失败：%r", exc)
        await self._chatroom_start_error_watcher()
        # ⚠️ 2026-12-02 解耦：回读循环**独立于错误扫描**启动。
        #    原来它挂在 _chatroom_start_error_watcher() 末尾，而后者有两个
        #    提前 return（已启动的幂等检查 / 定位不到实例日志目录）——任一触发
        #    都会连累回读起不来 ⇒ Bot 思考了、回复却永远进不了账本、页面一直等待。
        #    回读是采集主链路，不能被错误提示这种附属功能牵连。
        await self._chatroom_start_collector()

    async def _chatroom_puppet_think(self, task: dict) -> str:
        """替我想：worker（傀儡进程）领到任务后回调——用她自己的 ctx 生成台词。

        生成逻辑在 service.generate_puppet_think（能拿 stream_id / 读账本 / 调能力）。
        任何异常向上抛，由 worker 写 failed 状态；这里不打日志重复报。
        """
        svc = self._svc()
        if svc is None:
            raise RuntimeError("聊天室服务未就绪")
        return await svc.generate_puppet_think(task)

    def _chatroom_on_puppet_state(self, is_puppet: bool) -> None:
        """worker 报了「我是不是傀儡」⇒ 更新缓存（回复钩子读它）。

        ★ 2026-12-12 傀儡Bot：傀儡 = **发言权归用户** ⇒ 她自己永远只读不回。
        这个开关是**全局**的（群聊 / 私聊 / 「麦麦找你」一视同仁），
        「回到麦麦Bot」一点就恢复（worker 2 秒内读到新状态）。

        ★ 2026-12-13 克隆自愈：worker 启动时首次报到「我不是傀儡」，且本进程
        还没清理过 ⇒ 清一次 bot_config.toml 里**继承来的** bot.* 私聊暂停规则。
        克隆 Bot 会复制源 Bot 的 bot_config.toml（含傀儡流的 paused=true），
        新 Bot 不是傀儡却继承了它 ⇒ 收到私聊走宿主「静默消费」不进 Planner ⇒
        对方永远等不到回复。正常 Bot 之间的私聊不需要、也不该有 bot.* 禁言；
        这套规则只由插件在「本 Bot 是傀儡、回投流」时写 ⇒ 清掉安全。
        每进程只做一次，且只删 bot.*（user.* 用户手动规则一律保留）。
        """
        flag = bool(is_puppet)
        # ★ 克隆自愈：非傀儡 + 本进程首次确认 ⇒ 后台清一次继承来的 bot.* 规则。
        #   放在 early-return 之前：启动首报 False 时 _chatroom_am_puppet 也是
        #   False，下面会 return，所以自愈必须在它之前判定。
        if not flag and not getattr(self, "_chatroom_clone_pause_healed", False):
            self._chatroom_clone_pause_healed = True
            try:
                import asyncio
                loop = asyncio.get_running_loop()
                self._chatroom_clear_puppet_task = loop.create_task(self._chatroom_clear_puppet_private_pauses())
            except Exception:  # noqa: BLE001
                # 没有事件循环时（极少）同步兜底：直接调一次，内部自己起线程。
                try:
                    loop = asyncio.new_event_loop()
                    loop.run_until_complete(self._chatroom_clear_puppet_private_pauses())
                    loop.close()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[MaiKnock][克隆自愈] 清继承禁言失败：%r", exc)
        if flag == bool(getattr(self, "_chatroom_am_puppet", False)):
            return
        self._chatroom_am_puppet = flag
        logger.info(
            "[MaiKnock][傀儡] 我%s傀儡 Bot（发言权归用户，只读不回）",
            "是" if flag else "不是",
        )

    # ------------------------------------------------------------------
    # 傀儡 Bot 私聊流「按流禁言」（2026-12-12）
    #   ★ 业务语义（用户拍板）：禁言 = 只读不回、**不进 Planner**，且粒度是
    #     「Bot 内的每条聊天流」——某 Bot 对 A 私聊流禁言，不影响它对 B 私聊流
    #     或任何群聊流。私聊流的暂停由宿主 per-session 规则控制（静默消费），
    #     所以这里走宿主现成 API，不改宿主源码。
    # ------------------------------------------------------------------

    def _chatroom_pause_mgr(self):
        """构造本 Bot 私有的 PrivatePauseManager（config/bot_config.toml 按 Bot 隔离）。"""
        workspace = getattr(self, "_chatroom_workspace", None)
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        if workspace is None or not bot_id or mk_chatroom is None:
            return None
        cfg_root = Path(str(getattr(self, "_chatroom_self_directory", "") or workspace))
        if not cfg_root.is_absolute():
            cfg_root = Path(workspace) / cfg_root
        return mk_chatroom.private_pause.PrivatePauseManager(
            workspace, bot_id, config_root=cfg_root
        )

    async def _chatroom_puppet_private_pause(self, user_id: str) -> None:
        """私聊回投单投递前：确保这条 bot.* 私聊流 paused=true（消息进流、不进 Planner）。

        由 worker 的 ``on_puppet_private_pause`` 回调触发；HTTP proxy 是阻塞 IO，
        必须丢线程池，绝不阻塞事件循环。幂等由 manager 读 config 判断（已有规则
        就跳过，不重复触发宿主热重载）。任何失败只记日志，不挡投递主链路。
        """
        workspace = getattr(self, "_chatroom_workspace", None)
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        if workspace is None or not bot_id:
            return
        if mk_chatroom is None or not hasattr(mk_chatroom, "private_pause"):
            return

        def _run():
            try:
                mgr = self._chatroom_pause_mgr()
                if mgr is None:
                    return {"ok": False, "error": "拿不到本 Bot 私有配置目录"}
                return mgr.ensure_paused(str(user_id or ""))
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": repr(exc)}

        try:
            import asyncio
            report = await asyncio.to_thread(_run)
            if report.get("ok") and not report.get("skipped"):
                logger.info(
                    "[MaiKnock][傀儡] 私聊流禁言已设（消息照进、不进 Planner）：%s",
                    str(user_id or "")[:28],
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][傀儡] 私聊流禁言回调异常：%r", exc)

    async def _chatroom_clear_puppet_private_pauses(self) -> None:
        """「回到麦麦Bot」还原后：清除本 Bot 所有 bot.* 私聊流的暂停规则。

        ★ 用户硬要求：还原后的 Bot 是正常 Bot，私聊必须恢复正常回复 —— 不能
          因为当过傀儡就一直被禁言。只删 bot.* 规则，user.* / 用户手动设的
          暂停规则一律保留。
        """
        workspace = getattr(self, "_chatroom_workspace", None)
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        if workspace is None or not bot_id:
            return
        if mk_chatroom is None or not hasattr(mk_chatroom, "private_pause"):
            return

        def _run():
            try:
                mgr = self._chatroom_pause_mgr()
                if mgr is None:
                    return {"ok": False, "error": "拿不到本 Bot 私有配置目录"}
                return mgr.clear_bot_rules()
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": repr(exc)}

        try:
            import asyncio
            report = await asyncio.to_thread(_run)
            logger.info(
                "[MaiKnock][傀儡] 还原后清除私聊禁言规则：cleared=%s failed=%s",
                report.get("cleared"), report.get("failed"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][傀儡] 清除私聊禁言规则异常：%r", exc)

    async def _chatroom_on_listen_delivered(self, task: dict) -> None:
        """旁听单递成功后的记忆补写（2026-12-05「只看不说」缺口二）。

        宿主的聊天摘要写回与人物事实写回**都挂在「Bot 自己发出消息」上**
        ⇒ 全程静默旁听的 Bot 虽然消息进了群流，却一个字记忆都不写
        （实测：雏田不说 ⇒ 记忆与画像全无变化）。

        这里主动把「谁说了什么」写成**说话人名下**的人物事实，宿主写完会自动
        排队重算那个人的画像 ⇒ 静默者既知道发生了什么，也真正把对方当「他者」记住。

        ⚠️ 只对旁听单触发（接话单由宿主自己写记忆，插件不重复插一脚）。
        ⚠️ 同步 SQLite + urllib 必须挪到线程里，别阻塞事件循环。
        ⚠️ 任何失败只记日志 —— 记忆补写绝不能影响投递主链路。
        """
        workspace = getattr(self, "_chatroom_workspace", None)
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        if workspace is None or not bot_id:
            return
        content = str(task.get("content") or "").strip()
        if not content:
            return
        try:
            # ⚠️ 聊天室子包按 ``maichat_chatroom`` 注册进 sys.modules（不是 chatroom）
            #    ⇒ 这里只能走包属性取惰性子模块，不能写相对 import。
            manager = mk_chatroom.memory_write.MemoryWriteManager(workspace, bot_id)
            report = await asyncio.to_thread(
                manager.write_heard,
                speaker_platform=str(task.get("sender_platform") or "webui"),
                speaker_account=str(task.get("sender_account") or ""),
                speaker_name=str(task.get("sender_nickname") or ""),
                text=content,
                scene=str(task.get("group_name") or ""),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 旁听记忆补写失败：%r", exc)
            return
        if report.get("ok"):
            return
        # ★ 2026-12-06：宿主是在**消息进流之后**才登记陌生人身份的，而本钩子在
        #   递出瞬间就触发 ⇒ 第一次见到的角色必然查不到 person_id。
        #   不重试的话「静默者记住新角色」这条永远落空（实测风险）。
        #   ⇒ 只在「身份未登记」这一种原因下延后重试；别的失败不重试（避免重复写）。
        if "身份未登记" not in str(report.get("reason") or ""):
            return
        pending = getattr(self, "_chatroom_heard_retry_tasks", None)
        if pending is None:
            pending = set()
            self._chatroom_heard_retry_tasks = pending
        retry = asyncio.create_task(self._chatroom_retry_heard(manager, task))
        pending.add(retry)
        retry.add_done_callback(pending.discard)

    async def _chatroom_retry_heard(self, manager: Any, task: dict) -> None:
        """旁听记忆补写的延后重试（只针对「说话人身份还没落库」）。"""
        for delay in (3.0, 8.0):
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
            try:
                report = await asyncio.to_thread(
                    manager.write_heard,
                    speaker_platform=str(task.get("sender_platform") or "webui"),
                    speaker_account=str(task.get("sender_account") or ""),
                    speaker_name=str(task.get("sender_nickname") or ""),
                    text=str(task.get("content") or ""),
                    scene=str(task.get("group_name") or ""),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 旁听记忆补写重试异常：%r", exc)
                return
            if report.get("ok"):
                logger.info("[MaiKnock][聊天室] 旁听记忆补写延后重试成功（%s）",
                            str(task.get("sender_nickname") or "")[:12])
                return
            if "身份未登记" not in str(report.get("reason") or ""):
                return
        logger.info("[MaiKnock][聊天室] 旁听记忆补写：说话人身份始终未登记，放弃本条")

    async def _chatroom_start_error_watcher(self) -> None:
        """起错误扫描循环：把宿主的 429 等硬错误捡起来，写进共享账本。

        ⚠️ **每个 Bot 只扫自己实例的日志目录**（一号在 ``<ws>/logs/``，
        二号在 ``<ws>/bots/<id>/logs/``）—— 不越界读别人的。
        扫到的写进**共享账本** ⇒ 中控（一号）汇总时二号的错也看得见。
        """
        if self._chatroom_error_watcher is not None:
            return
        data_dir = getattr(getattr(self.ctx, "paths", None), "data_dir", None)
        watcher = mk_chatroom.errorscan.ErrorWatcher(
            data_dir, self._chatroom_bot_id, self._chatroom_bot_name
        )
        if watcher.root is None:
            logger.info("[MaiKnock][聊天室] 定位不到本 Bot 的实例日志目录，错误提示功能不可用")
            return
        self._chatroom_error_watcher = watcher
        self._chatroom_error_task = asyncio.create_task(self._chatroom_error_loop())
        logger.info(
            "[MaiKnock][聊天室] 错误扫描已启动（实例日志：%s）", watcher.root
        )
        # 回读循环已由 gateway_bootstrap 独立启动，不挂在这里
        # （error_watcher 的两个提前 return 曾连累回读不起，见 2026-12-02 事故）。

    async def _chatroom_start_collector(self) -> None:
        """起回读循环：把 Bot 的回复收进共享账本（S6）。

        ⚠️ **每个 Bot 只读自己群流的副本** —— 各 Bot 的群流本来就是独立的副本
        （08 §3.3 实测：一号库里没有二号的回复）⇒ 天然不会重复收。
        写进**共享账本** ⇒ 中控汇总时两边的回复都显示得出来。
        """
        if self._chatroom_collector is not None:
            return
        if self._chatroom_ledger is None:
            return
        # ⚠️ instance_root：语音二进制被宿主清空时按 hash 去 data/voices 找原件。
        #    ⚠️ ctx.paths.data_dir 是**插件数据目录**（如 <实例根>/data/plugins/<id>），
        #    **不是实例根** —— 直接当 instance_root 用会去
        #    <插件数据目录>/data/voices 找文件 ⇒ 永远找不到 ⇒ 聊天室语音只剩文字
        #    （2026-11-29 真机踩坑）。用 errorscan 同款规则推导真正的实例根。
        _data_dir = getattr(getattr(self.ctx, "paths", None), "data_dir", None)
        _instance_root = None
        if _data_dir is not None:
            try:
                _instance_root = mk_chatroom.errorscan.instance_root_from_data_dir(
                    Path(_data_dir)
                )
            except Exception:  # noqa: BLE001
                _instance_root = None
            if _instance_root is None:
                _instance_root = Path(_data_dir)  # 推导失败 ⇒ 退回旧值
        collector = mk_chatroom.collector.ReplyCollector(
            self.ctx, self._chatroom_ledger, self._chatroom_bot_id,
            instance_root=_instance_root,
            offset_provider=lambda: self._effective_timeline_offset(),
            bot_reply_timeout_seconds=getattr(self, "_chatroom_bot_reply_timeout_seconds", 180),
            # ★ 2026-12-28（方案 B）：归属投递已取消 / 归属幕已作废的迟到回复
            #   不再入账，回调这里删宿主记录 + 按需补清记忆。
            on_voided_reply=self._handle_voided_reply_dropped,
        )
        self._chatroom_collector = collector
        self._chatroom_collector_task = asyncio.create_task(self._chatroom_collector_loop())
        logger.info("[MaiKnock][聊天室] 回读已启动（Bot %s）", self._chatroom_bot_id[:12])
        # ★ 2026-12-09（用户拍板 · C 档）：私聊「未应答」兜底巡检。
        # 对方发来消息、模型却用无参数 wait{} 把本轮结束 ⇒ 宿主判 wait:end
        # ⇒ 本轮彻底没有回复。插件自己盯，超时未答就调宿主给插件的官方能力
        # ``maisaka.proactive.trigger`` 强制再派一轮。**只管私聊**，群聊一行不碰。
        self._chatroom_private_guard_task = asyncio.create_task(
            self._chatroom_private_guard_loop()
        )
        logger.info("[MaiKnock][聊天室] 私聊未应答兜底已启动")

    # 规划态落盘文件名前缀（2026-12-24）：插件热重载后恢复「她正在处理」判据，
    # 防止兜底把重启前就开始、还在飞的那一轮当「没人处理」再催一轮 ⇒ 双回复。
    # 数据目录多 Bot 共用 ⇒ 文件名带 bot_id，避免并发写互相覆盖。
    _PLANNING_FILE = "planning_state.json"

    def _chatroom_planning_file(self) -> str:
        bot_id = re.sub(r"[^A-Za-z0-9_.-]", "", str(getattr(self, "_chatroom_bot_id", "") or ""))
        return f"planning_state_{bot_id or 'unknown'}.json"

    def _chatroom_planning_map(self) -> Dict[str, Any]:
        """取规划时刻表；首次访问时从磁盘恢复（热重载后内存表是空的）。"""
        table = getattr(self, "_chatroom_planning", None)
        if isinstance(table, dict):
            return table
        table = {}
        guard = getattr(mk_chatroom, "privateguard", None) if mk_chatroom is not None else None
        if guard is not None:
            try:
                raw = self._load_json(self._chatroom_planning_file())
                table = guard.restore_planning_state(raw)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][未应答] 恢复规划态失败（按空表处理）：%r", exc)
                table = {}
        self._chatroom_planning = table
        return table

    def _chatroom_persist_planning(self) -> None:
        """把规划时刻表落盘（小 JSON 原子写）⇒ 热重载/重启后兜底仍看得见在途轮次。"""
        table = getattr(self, "_chatroom_planning", None)
        guard = getattr(mk_chatroom, "privateguard", None) if mk_chatroom is not None else None
        if not isinstance(table, dict) or guard is None:
            return
        try:
            self._write_json(
                self._chatroom_planning_file(),
                guard.serialize_planning_state(table),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][未应答] 规划态落盘失败：%r", exc)

    def _chatroom_note_planning(
        self, session_id: str, *, returned: bool = False, from_planner: bool = False
    ) -> None:
        """记「这条流的这一轮**开始处理** / **处理完**」时刻 ⇒ 兜底据此判断「她在处理」。

        ⚠️ **为什么需要**（2026-12-09 20:53 实测，用户报「Bot 多嘴」）：
        私聊里 planner 慢到 **98 秒**（整轮 101 秒才出声），而「未应答」兜底在
        **25 秒**就判定「对方没被回应」⇒ 兜底插进来催 ⇒ 宿主排了一个 proactive
        任务 ⇒ **正常轮次 + proactive 各出一条** ⇒ 同样的话说了两遍。
        ⇒ 兜底必须能看见「她正在处理」，而不是只盯消息历史。

        ⚠️ **2026-12-10 03:29 又踩同一个坑**：原来「开始」只挂在 planner 请求上，
        而宿主在 planner 请求**之前**要花 **69.9 秒**准备上下文 ⇒ 标记晚 70 秒
        ⇒ 兜底照旧误判 ⇒ 又说两遍。
        ⇒ 现在**入站钩子**（消息一进门）也会调本方法 ⇒ 「开始」＝消息进来的那一刻。
        """
        sid = str(session_id or "")
        if not sid:
            return
        table = self._chatroom_planning_map()
        rec = table.get(sid)
        if not isinstance(rec, dict):
            rec = {
                "started": 0.0, "returned": 0.0, "planner_seen": False,
                "active_tool": False, "active_tool_at": 0.0,
                "arrival_at": 0.0, "planner_started_at": 0.0,
                "slow_log_marks": set(),
            }
            table[sid] = rec
        now = time.time()
        if returned:
            rec["returned"] = now
            rec["active_tool"] = False
            rec["active_tool_at"] = 0.0
        else:
            # 新一轮规划开始 ⇒ 上一次「已返回」作废（否则会以为规划还挂着）。
            # 新消息入站和工具回包后的 planner 都开启新处理阶段，因此一并清旧输出标记。
            rec["started"] = now
            rec["returned"] = 0.0
            rec["active_tool"] = False
            rec["active_tool_at"] = 0.0
        # ★ 2026-12-13：区分「入站记的假在途」和「planner 真启动过」。抹除/时光机
        #   命令会吞掉宿主调度 ⇒ planner 从不为那条消息启动 ⇒ 入站的 started 是
        #   假的，兜底却被 240 秒 thinking 窗口拖住（连续抹除+重放表现为没反应）。
        if from_planner:
            rec["planner_seen"] = True
            rec["planner_started_at"] = now
        self._chatroom_persist_planning()

    def _chatroom_active_tool(
        self, session_id: str, now: Optional[float] = None
    ) -> Tuple[bool, float]:
        """本轮是否已有 planner 输出、且尚未入账可见回复；（是否, 等待上限秒）。

        ★ 2026-12-16：`reply` / 直接正文属于快输出，没有 draw_picture 那种真实
        长工具耗时。宿主 15:05:20 报 `model_empty_response` 后，旧口径按 240 秒
        算「还在执行工具」，兜底拖到 15:08:29 才救场；这里把快输出单独压到
        120 秒，仍大于实测 98~101 秒正常整轮，不会把还在正常生成的回复误催。
        """
        table = self._chatroom_planning_map()
        if not isinstance(table, dict):
            return False, mk_chatroom.privateguard.PLANNING_TIMEOUT_SECONDS
        rec = table.get(str(session_id or ""))
        if not isinstance(rec, dict) or not rec.get("active_tool"):
            return False, mk_chatroom.privateguard.PLANNING_TIMEOUT_SECONDS
        kinds = [str(x).lower() for x in (rec.get("active_tool_kinds") or [])]
        timeout = (
            mk_chatroom.privateguard.QUICK_OUTPUT_TIMEOUT_SECONDS
            if kinds and all(k in {"reply", "assistant"} for k in kinds)
            else mk_chatroom.privateguard.PLANNING_TIMEOUT_SECONDS
        )
        try:
            since = float(rec.get("active_tool_at") or 0.0)
            current = float(now if now is not None else time.time())
            return mk_chatroom.privateguard.tool_call_is_active(since, current, timeout), timeout
        except (TypeError, ValueError, AttributeError):
            return False, timeout

    def _chatroom_planner_seen(self, session_id: str) -> bool:
        """这条流本次「在途」期间 planner 是否真的启动过（见 _chatroom_note_planning）。"""
        table = self._chatroom_planning_map()
        if not isinstance(table, dict):
            return False
        rec = table.get(str(session_id or ""))
        return bool(isinstance(rec, dict) and rec.get("planner_seen"))

    def _chatroom_planning_state(self, session_id: str) -> Tuple[float, float]:
        """取某条流最近一次 planner 的（开始, 返回）时刻；没有就是 (0, 0)。"""
        table = self._chatroom_planning_map()
        if not isinstance(table, dict):
            return 0.0, 0.0
        rec = table.get(str(session_id or ""))
        if not isinstance(rec, dict):
            return 0.0, 0.0
        try:
            return float(rec.get("started") or 0.0), float(rec.get("returned") or 0.0)
        except (TypeError, ValueError):
            return 0.0, 0.0

    def _chatroom_log_slow_private_wait(self, session_id: str, now: Optional[float] = None) -> None:
        """只对持续未完成的私聊按 30/60/120 秒留阶段告警，正常轮次不增加日志。"""
        table = self._chatroom_planning_map()
        rec = table.get(str(session_id or "")) if isinstance(table, dict) else None
        if not isinstance(rec, dict):
            return
        try:
            arrived = float(rec.get("arrival_at") or 0.0)
            current = float(now if now is not None else time.time())
        except (TypeError, ValueError):
            return
        if arrived <= 0.0 or current < arrived:
            return
        elapsed = current - arrived
        marks = rec.setdefault("slow_log_marks", set())
        if not isinstance(marks, set):
            marks = set()
            rec["slow_log_marks"] = marks
        for threshold in (30, 60, 120):
            if elapsed < threshold or threshold in marks:
                continue
            marks.add(threshold)
            if not rec.get("planner_seen"):
                stage = "planner_before_request"
            elif rec.get("active_tool"):
                stage = "planner_returned_waiting_reply"
            elif float(rec.get("returned") or 0.0) > float(rec.get("started") or 0.0):
                stage = "planner_returned_no_active_output"
            else:
                stage = "planner_running_or_stalled"
            planner_at = float(rec.get("planner_started_at") or 0.0)
            planner_elapsed = max(0.0, current - planner_at) if planner_at else 0.0
            tools = ",".join(str(x) for x in (rec.get("active_tool_kinds") or [])[:4])
            logger.warning(
                "[MaiKnock][私聊慢轮次] session=%s msg=%s age_s=%d stage=%s planner_age_s=%.1f tools=%s",
                str(session_id)[:12], str(rec.get("arrival_message_id") or "")[:16],
                threshold, stage, planner_elapsed, tools or "none",
            )

    async def _chatroom_watch_slow_private_wait(self, session_id: str) -> None:
        """巡检 RPC 等待期间独立记慢轮次阈值；巡检结束即取消，不留后台孤儿。"""
        table = self._chatroom_planning_map()
        rec = table.get(str(session_id or "")) if isinstance(table, dict) else None
        try:
            arrived = float(rec.get("arrival_at") or 0.0) if isinstance(rec, dict) else 0.0
        except (TypeError, ValueError):
            arrived = 0.0
        if arrived <= 0.0:
            return
        for threshold in (30, 60, 120):
            delay = max(0.0, arrived + threshold - time.time())
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
            self._chatroom_log_slow_private_wait(session_id)

    async def _chatroom_private_guard_loop(self) -> None:
        """★ 2026-12-09：私聊「未应答」兜底巡检（插件侧 C 档）。

        对方在私聊里发来消息、模型却用**无参数** ``wait{}`` 把本轮结束 ⇒ 宿主判
        ``wait:end`` ⇒ 本轮彻底没有回复（2026-12-09 06:12 / 07:07 各复现一次）。
        插件自己盯「对方最后一条消息有没有被回应」，超时未答就调宿主给插件的
        官方能力 ``maisaka.proactive.trigger`` 强制再派一轮。

        ⚠️ **只管私聊**：群聊（虚拟群流）的沉默是设计内的「不多嘴」，一行不碰。
        ⚠️ **不是 100% 硬保证**：宿主在 ``enqueue_proactive_task`` 里写了
           「自行决定是否回复」，模型仍可能再选 wait。详见 ``privateguard.py``。
        """
        guard = getattr(mk_chatroom, "privateguard", None) if mk_chatroom is not None else None
        if guard is None:
            logger.warning("[MaiKnock][聊天室] privateguard 不可用，私聊未应答兜底不启动")
            return

        records: Dict[str, Any] = {}
        # ★ 2026-12-24：本进程/本次热重载后兜底循环的启动时刻。没有规划记录的流
        #   在这之后的 BOOT_GRACE_SECONDS 内先按「可能正在处理」对待，避免热重载
        #   空窗里进来的消息被 25 秒误催成第二条回复（见 privateguard.BOOT_GRACE_SECONDS）。
        boot_at = time.time()

        async def _fetch(**kwargs):
            return await self.ctx.call_capability("message.get_recent", **kwargs)

        async def _trigger(**kwargs):
            return await self.ctx.maisaka.proactive.trigger(**kwargs)

        while True:
            try:
                await asyncio.sleep(guard.POLL_SECONDS)
            except asyncio.CancelledError:
                return
            sids = list(getattr(self, "_chatroom_private_session_ids", []) or [])
            if not sids:
                continue
            now = time.time()
            for sid in sids:
                self._chatroom_log_slow_private_wait(sid, now)
            # ⚠️⚠️ **组件调用进行中 ⇒ 跳过这一轮** —— 与回读循环同一纪律：
            #    巡检要发「插件→宿主」的 RPC，与宿主→插件的组件调用抢同一条 IPC 通道，
            #    重叠会死锁（实测：页面所有查询超时 + Runner 健康检查失败）。
            if getattr(self, "_chatroom_api_busy", 0) > 0:
                continue
            # ★ 2026-12-16 用户拍板：聊天室私聊**仍要重试**，但整轮总时长
            #   不得超过 [plugin].bot_reply_timeout_seconds（默认 180 秒 = 3 分钟）。
            #   旧代码把 sids 清空 = 失败一次就傻等到超时，不是用户要的效果。
            #   planner 的「必须回应」注入不受影响（请求前提示，不是 proactive）。
            timeout_sec = int(
                getattr(self, "_chatroom_bot_reply_timeout_seconds", 180) or 180
            )
            max_age, retry_gap, max_fires = guard.chatroom_bounded_guard_params(timeout_sec)
            now = time.time()
            for sid in sids:
                # ⚠️⚠️ **本轮巡检自己也要置忙**（★ 2026-12-09 用户拍板）：
                #    上面那次检查只保证「巡检开始时没有组件调用在飞」，但
                #    ``guard_once`` 里的 ``message.get_recent`` / ``maisaka.proactive.trigger``
                #    本身就是**插件→宿主的 RPC** —— 不置忙的话：
                #    ① 回读循环与投递循环会在同一时刻抢同一条 IPC 通道（重叠会死锁）；
                #    ② 宿主→插件的组件调用（api.py 那层）也看不到「有 RPC 在飞」。
                #    ⇒ 与 ``chatroom/api.py`` 同一写法：**逐条**先看有没有别人在飞、
                #    再自己 +1，finally 里 -1（取消/异常都要减干净，否则永久置忙）。
                if int(getattr(self, "_chatroom_api_busy", 0) or 0) > 0:
                    continue
                self._chatroom_api_busy = int(getattr(self, "_chatroom_api_busy", 0) or 0) + 1
                slow_watchdog = asyncio.create_task(self._chatroom_watch_slow_private_wait(sid))
                try:
                    self._chatroom_log_slow_private_wait(sid, now)
                    planning_started, planning_returned = self._chatroom_planning_state(sid)
                    # 入站 Hook 仅对非命令、非通知的真实私聊消息记 started；
                    # planner 可能在上下文准备数十秒后才启动。planner_seen=False
                    # 表示仍处在这段准备期，不能清空 started，否则到 25 秒会误触发
                    # proactive，与尚未完成的正常回复并发，造成同一消息双回复。
                    # 命令/通知已在 _hook_chat_receive_before_process 入口排除。
                    # ★ 2026-12-12 傀儡 Bot：傀儡那条流里，对方是**用户替她开口**的
                    #   傀儡 ⇒ 对方该回话 ⇒ 兜底要追（别被「Bot↔Bot 不催」那条规则挡掉）。
                    _chase_bot = sid in (getattr(self, "_chatroom_puppet_private_session_ids", None) or set())
                    _active_tool, _active_tool_timeout = self._chatroom_active_tool(sid, now)
                    # ★ N-19（2027-01-01 体检）：用户已点「停止本轮」⇒ 该流处于停止闸门有效期内，
                    #   不再让未应答兜底反复强制再派（旧版停止后仍每隔约 55~60s 重派一轮，空烧 LLM）。
                    try:
                        if await self._chatroom_check_stop_gate(sid):
                            records.pop(sid, None)
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                    new_record = await guard.guard_once(
                        _fetch, _trigger, sid, records.get(sid), now,
                        max_age=max_age,
                        max_fires=max_fires,
                        gap=retry_gap,
                        planning_started=planning_started,
                        planning_returned=planning_returned,
                        chase_bot_sender=_chase_bot,
                        active_tool=_active_tool,
                        active_tool_timeout=_active_tool_timeout,
                        plugin_boot_at=boot_at,
                    )
                    self._chatroom_log_slow_private_wait(sid, now)
                except asyncio.CancelledError:
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[MaiKnock][聊天室] 未应答巡检异常（session=%s）：%r",
                        str(sid)[:12], exc,
                    )
                    continue
                finally:
                    slow_watchdog.cancel()
                    self._chatroom_api_busy = max(
                        0, int(getattr(self, "_chatroom_api_busy", 0) or 0) - 1
                    )
                if new_record is None:
                    records.pop(sid, None)
                else:
                    records[sid] = new_record

    def _chatroom_close_valve_soon(self, session_id: str, *, reason: str) -> None:
        """★ 2026-12-09：把「立即关阀 + 闭锁」丢给后台任务（**不在钩子里发 RPC**）。

        为什么不在钩子里直接 await：planner 钩子是宿主→插件的**同步阻塞**调用，
        在里面回发 ``frequency.set_adjust`` 会与宿主抢同一条 IPC 通道 ⇒ 死锁风险。
        关阀晚几十毫秒无妨（宿主静默判定的窗口是秒级），所以丢给后台任务。

        只管聊天室的**虚拟群流**（``_chatroom_session_ids`` 读缓存，不读账本）；
        私聊流不在阀门管辖内，一行不碰。
        """
        valve = getattr(self, "_chatroom_valve", None)
        sid = str(session_id or "")
        if valve is None or not sid:
            return
        try:
            if sid not in set(self._chatroom_session_ids()):
                return
        except Exception as exc:  # noqa: BLE001
            # F-37：读归属缓存失败不能让关阀整段消失 —— 宁可多关一次本流，
            # 也不能在不确定时放任她连说两次（群聊多嘴是用户实测事故）。
            logger.warning("[聊天室] 读群聊流归属失败，仍尝试关阀（session=%s）：%r", sid[:12], exc)
        # 已经关着且锁着 ⇒ 不必再发 RPC（一轮里 planner 可能回调多次）
        try:
            if valve.is_hold_closed(sid) and valve.known_sessions().get(sid) is False:
                return
        except Exception:  # noqa: BLE001
            pass
        try:
            task = asyncio.create_task(self._chatroom_close_valve_now(sid, reason=reason))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[聊天室] 排立即关阀任务失败（session=%s）：%r", sid[:12], exc)
            return
        tasks = getattr(self, "_chatroom_valve_close_tasks", None)
        if tasks is None:
            tasks = set()
            self._chatroom_valve_close_tasks = tasks
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def _chatroom_close_valve_now(self, session_id: str, *, reason: str) -> None:
        """★ 2026-12-09：真正下发「立即关阀 + 闭锁」（与回读/巡检同一套置忙纪律）。"""
        valve = getattr(self, "_chatroom_valve", None)
        if valve is None:
            return
        # 宿主→插件的组件调用在飞时不要抢 IPC 通道；最多等 2 秒，
        # 一直有调用在飞就放弃这一次（sweep 仍会兜底关阀，不会漏）。
        for _ in range(20):
            if int(getattr(self, "_chatroom_api_busy", 0) or 0) == 0:
                break
            try:
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                return
        else:
            return
        try:
            await valve.close_now(session_id, hold=True, reason=reason)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[聊天室] 立即关阀失败（session=%s）：%r", session_id[:12], exc)

    async def _chatroom_collector_loop(self) -> None:
        """定期回读自己群流里的新回复。"""
        collector = self._chatroom_collector
        if collector is None:
            return
        while True:
            try:
                # ★ 2026-12-16：1 秒一轮（原 2 秒）——回复回显 = 本轮间隔 + 页面轮询。
                #    仍只在有投递待收时才发 RPC（collector.poll 里有门槛），
                #    且组件调用在飞时整轮跳过，空转/IPC 风险不变，回显最多省约 1 秒。
                await asyncio.sleep(1.0)
                # ⚠️⚠️ **组件调用进行中 ⇒ 跳过这一轮回读**：
                #    回读要发「插件→宿主」的 RPC（message.get_recent），
                #    与宿主→插件的组件调用**抢同一条 IPC 通道** ⇒ 重叠就死锁
                #    （实测：页面所有查询超时 + 宿主报「Runner 健康检查失败」）。
                if getattr(self, "_chatroom_api_busy", 0) > 0:
                    continue
                sessions = await self._chatroom_room_sessions_async()
                # ★ 2026-12-28「停止本轮」宿主闸门：每秒刷新一次（含清理过期/新投递作废）。
                #   另一只 Bot 进程写的闸门也在这里被读到 ⇒ 跨进程都能拦。
                try:
                    _gate_svc = getattr(self, "_chatroom", None)
                    if _gate_svc is not None and hasattr(_gate_svc, "refresh_stop_gates"):
                        self._chatroom_stop_gates = await _gate_svc.refresh_stop_gates()
                except Exception as _gate_exc:  # noqa: BLE001
                    logger.debug("[MaiKnock][聊天室] 刷新停止闸门失败：%r", _gate_exc)
                collector.set_sessions(sessions)
                await collector.poll()
                # ★ 2026-12-16：重试只在总时限内进行；到点直接收口在途、
                #   写友好提示；迟到回复仍按 recent_collect_targets 宽限期补采，
                #   但不再占住「等待中」和发送按钮。
                # ★ 2026-12-17：没有真私聊在途就不跑超时巡检 ——
                #    poll 刚查过待收投递，这里直接复用它的结论；空闲的 Bot 不必
                #    每 1 秒白开一次账本写事务（也不该刷一屏报错日志）。
                if getattr(collector, "has_private_inflight", False):
                    ledger = getattr(self, "_chatroom_ledger", None)
                    if ledger is not None and hasattr(ledger, "timeout_stale_private_deliveries"):
                        try:
                            timeout_sec = int(
                                getattr(self, "_chatroom_bot_reply_timeout_seconds", 180) or 180
                            )
                            minutes = max(1, round(timeout_sec / 60.0))
                            notice = (
                                f"超过 {minutes} 分钟没收到 Bot 回复，本次发送已终止。"
                                "若 Bot 稍后补回，仍会显示在时间线。"
                            )
                            # ★ 本类没有 _alwrite（那是 ChatroomService 的私有方法）：
                            #   插件侧的账本写路径直接走 ledger.run（失败照常抛给下面的 catch）。
                            stale = await ledger.run(
                                ledger.timeout_stale_private_deliveries, timeout_sec, notice
                            ) or []
                            if stale:
                                logger.info(
                                    "[聊天室][私聊超时] 收口 %d 张在途单（%s）",
                                    len(stale), ",".join(str(r.get("delivery_id")) for r in stale[:3]),
                                )
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("[聊天室][私聊超时] 巡检失败：%r", exc)
                valve = self._chatroom_valve
                # ★ 2026-12-09（用户拍板 · 第二道）：**她一开口就立即关阀**。
                #   回读刚把她的话写进账本 ⇒ 立刻把阀门拧到 0 并置闭锁，
                #   不等下面 2 秒一轮的 sweep、不看开阀租约。
                #   （第一道在 planner 钩子里：本轮一开始就关 —— 那一道才拦得住
                #    「她刚说完话、宿主 0.017 秒后就放行新一轮」这种。）
                replied = collector.take_reply_sessions()
                planning_table = self._chatroom_planning_map()
                if isinstance(planning_table, dict) and replied:
                    changed = False
                    for sid in replied:
                        rec = planning_table.get(str(sid))
                        if isinstance(rec, dict):
                            rec["arrival_at"] = 0.0
                            rec["arrival_message_id"] = ""
                            rec["slow_log_marks"] = set()
                            changed = True
                    if changed:
                        self._chatroom_persist_planning()
                if valve is not None:
                    # ⚠️⚠️ **只关「虚拟群流」的阀**（2026-12-09 修正）：
                    #    回读同时收**私聊流**的回复（私聊线程也走同一个 collector）
                    #    ⇒ 不加这道过滤的话，私聊流也会被 `close_now` 拧到 0
                    #    （实测日志：09:16:34「已调整聊天 de0fa1c1… 的说话频率为 0.0」）。
                    #    阀门的设计口径是「私聊流不在管辖内」（见 talkvalve 模块说明），
                    #    私聊也不受频率门控（宿主 private/scheduling.py：不设概率门控）
                    #    ⇒ 关它没有任何收益，只会留下越界状态与误报日志。
                    room_sids = set(self._chatroom_session_ids())
                    for sid in replied:
                        if str(sid) not in room_sids:
                            continue
                        try:
                            await valve.close_now(str(sid), hold=True, reason="collector")
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "[聊天室] 开口即关阀失败（session=%s）：%r", str(sid)[:12], exc
                            )
                # ⚠️ **阀门收口**（㉚）：聊天室管的全部会话里，没有在途台词投递的 ⇒ 关阀
                #    （查看频率回 0，自说自话不再触发）。必须传**全集**——否则插件重载后
                #    阀门不知道有哪些会话，宿主侧乘数停在默认 1.0，自言自语关不掉。
                #    旁白单/私聊单不算在途（见 ledger.inflight_valve_groups）；
                #    私聊流不在房间会话全集里 ⇒ 天然不受阀门管。
                #    跟回读共用同一段 api_busy 保护，不会与宿主→插件的调用抢通道。
                #    ★ 2026-12-09：被「闭锁」的会话即使账本里还有在途投递也一律按关处理
                #    （见 TalkValve.sweep）——闭锁只由 worker 递下一条单时的显式开阀解除。
                if valve is not None and self._chatroom_ledger is not None and self._chatroom_bot_id:
                    try:
                        groups = await self._chatroom_ledger.run(
                            self._chatroom_ledger.inflight_valve_groups, self._chatroom_bot_id
                        )
                        open_sessions = {mk_chatroom.session_id_for_group(g) for g in groups if g}
                        # ★ 2026-12-06（用户实机翻车后重做）：这里**不再**做「旁听在途 ⇒ 强制关阀」。
                        #   上一版查的是**所有 Bot** 的旁听单，会把本 Bot 自己该开的阀也关掉
                        #   （跨 Bot 误伤）；而且旁听单的静默已经由 worker 在**递出后立刻关阀并核实**
                        #   保证（见 chatroom/worker.py）⇒ 这段仲裁既多余又有害，删掉。
                        #   收口口径回到最原始的一条：**本 Bot 有接话单在途 ⇒ 开，否则关**。
                        await valve.sweep(sessions.keys(), open_sessions)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[聊天室] 阀门收口失败：%r", exc)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 回读循环异常：%r", exc)

    async def _chatroom_room_sessions_async(self) -> Dict[str, str]:
        """房间里所有虚拟群的 {session_id: room_id}（**异步读账本**）。

        ⚠️ **为什么必须是异步**：``ledger.list_rooms()`` 是**同步 SQLite 读** ——
        放在事件循环里跑会**阻塞整个插件** ⇒ 宿主调不动组件接口 ⇒ 页面全超时
        （实测踩过：这就是「所有查询超时」的成因之一）。
        ⇒ 账本读一律走 ``ledger.run()``（专属单线程池）。

        ⚠️ 顺带**刷新缓存**：分段守卫的 Hook 要用 session_id 判别，
        但 Hook 是**同步**的（宿主在等它返回）⇒ 不能在里面读账本
        ⇒ 靠这个后台循环把快照刷进 ``_chatroom_sessions_cache``。
        """
        out: Dict[str, str] = {}
        ledger = self._chatroom_ledger
        rooms: List[Dict[str, Any]] = []
        if ledger is not None:
            try:
                rooms = await ledger.run(ledger.list_rooms)
            except Exception:  # noqa: BLE001
                rooms = []
        if not rooms:
            svc = getattr(self, "_chatroom", None)
            rooms = list(getattr(svc, "_rooms", []) or [])
        for room in rooms:
            room_id = str(room.get("room_id") or "")
            if not room_id:
                continue
            group_id = str(room.get("group_id") or "") or mk_chatroom.virtual_group_id(room_id)
            out[mk_chatroom.session_id_for_group(group_id)] = room_id
        # ⚠️ **私聊 session 只进「分段守卫」的快照，不进回读的 session→room map**：
        #    回读把 out 的 value 当 room_id 写账本，私聊线程的正确 room_id 是
        #    `private_<bot_member>_<my_member>`（带对方 Bot），这里拼不出；
        #    若塞 `private_<mid>` 进去，语音/文字会被写到幽灵线程、页面看不到
        #    （2026-11-30 实测）。⇒ 私聊 session 单独存一个集合给 Hook 用。
        svc = getattr(self, "_chatroom", None)
        my_bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        private_sids: List[str] = []
        puppet_sids: List[str] = []
        # ★ 2026-12-23 私聊名单改**账本实时读**（原为 svc._my_role_order / _members 内存快照）：
        #    新建傀儡 Bot 后内存快照不刷新（实测 18:02:45 快照、18:03:04 新傀儡）⇒ 名单漏人
        #    ⇒ 那条私聊流不走「分段守卫」⇒ 整条回复被宿主拆成细碎气泡。
        #    口径与 service._my_role_list / _stream_targets 一致：
        #    自建角色(user_role)全量 + 当前傀儡 Bot(puppet=1、非自己)；账本读失败回退内存快照。
        #    ⚠️ 傀儡 Bot 那条私聊流也要纳入监控（2026-12-12）：用户替她开口 ⇒ 对方 Bot
        #       收到的就是这条流；不监控 ⇒ 「必须回应」提示与未应答兜底都不生效。
        #       **跳过我自己那条**（我就是那只傀儡时别逼自己回话 —— 傀儡只读不回）。
        members: Optional[List[Dict[str, Any]]] = None
        if ledger is not None:
            try:
                members = await ledger.run(ledger.list_members)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 读成员名单失败（回退内存快照）：%r", exc)
                members = None
        if members is not None:
            for member in members:
                if not isinstance(member, dict):
                    continue
                kind = str(member.get("kind") or "")
                account = str(member.get("account") or "").strip()
                if not account:
                    continue
                if kind == "user_role":
                    sid = mk_chatroom.session_id_for_private(account)
                    if sid not in private_sids:
                        private_sids.append(sid)
                elif kind == "bot" and member.get("puppet"):
                    if str(member.get("bot_id") or "") == my_bot_id:
                        continue
                    sid = mk_chatroom.session_id_for_private(account)
                    if sid not in private_sids:
                        private_sids.append(sid)
                    puppet_sids.append(sid)
        else:
            my_roles = list(getattr(svc, "_my_role_order", []) or [])
            member_map = getattr(svc, "_members", {}) or {}
            for mid in my_roles:
                member = member_map.get(mid) or {}
                account = str(member.get("account") or "")
                if account:
                    private_sids.append(mk_chatroom.session_id_for_private(account))
            for member in (member_map or {}).values():
                if not member.get("puppet") or str(member.get("kind") or "") != "bot":
                    continue
                if str(member.get("bot_id") or "") == my_bot_id:
                    continue
                account = str(member.get("account") or "")
                if not account:
                    continue
                sid = mk_chatroom.session_id_for_private(account)
                if sid not in private_sids:
                    private_sids.append(sid)
                puppet_sids.append(sid)
        self._chatroom_private_session_ids = private_sids
        # 傀儡那条流的「对方也是 Bot」豁免（私聊兜底用，见 chatroom/privateguard.py）
        self._chatroom_puppet_private_session_ids = set(puppet_sids)
        # ⚠️ **刷新快照**（Hook 只能读这个，不能碰账本）
        self._chatroom_sessions_cache = dict(out)
        # ★ 2026-12-07「设定卡只活一幕」：顺带把「每个流的当前幕窗口」刷进缓存。
        try:
            self._chatroom_card_windows = await self._chatroom_refresh_card_windows(
                out, live_members=members
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 刷新设定卡窗口失败（卡按过期处理）：%r", exc)
        # ⚠️ **维护 bot_config 的提及触发配置**（房间集合变了才写文件）：
        #    ㉚ 起不再写「查看频率=0」规则（那会把整条流焊死，实测两个 Bot 全哑巴），
        #    改为清掉历史写过的静音规则（2026-12-07 起**不再**托管
        #    mentioned_bot_reply —— 那是宿主全局开关，由用户自己关）；
        #    「平时闭嘴、递话才开口」由频率阀门（talkvalve）在运行时拧。
        #    文件 IO 挪线程（bot_config 是 600ms 热重载，改完即生效）。
        try:
            room_ids = frozenset(out.values())
            if room_ids != getattr(self, "_chatroom_synced_room_ids", None):
                self._chatroom_synced_room_ids = room_ids
                if self._chatroom_workspace is not None:
                    cfg_path = mk_chatroom.hostinfo.bot_config_path(
                        self._chatroom_workspace, self._chatroom_self_directory
                    )
                    changed = await asyncio.to_thread(
                        mk_chatroom.talkrules.ensure_talk_config, cfg_path
                    )
                    if changed:
                        logger.info(
                            "[MaiKnock][聊天室] 已清理 bot_config 的静音规则（%d 个房间）：%s",
                            len(room_ids), cfg_path,
                        )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 同步提及触发配置失败：%r", exc)
        # ★ 2026-12-08：顺带刷新「session × Bot → 媒体开关」缓存。
        #    Hook 是同步的、不能在里面读账本 ⇒ 靠这条后台循环刷快照。
        # 2026-12-26（用户拍板）：保持每秒刷，不做降频 —— 媒体开关必须即时生效。
        try:
            await self._chatroom_refresh_media_cache()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 刷新缓存失败：%r", exc)
        # ★ 2026-12-21 造型共用：把本 Bot 的造型串刷进内存缓存（Hook 只读快照）。
        try:
            await self._refresh_appearance_note()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][造型共用] 刷新造型串缓存失败：%r", exc)
        return out

    def _chatroom_room_sessions(self) -> Dict[str, str]:
        """房间里所有虚拟群的 {session_id: room_id}（**同步版，只读缓存**）。

        ⚠️ **只给「不能 await」的地方用**（比如 Hook 回调）——
        读的是后台循环刷好的缓存，**不碰账本** ⇒ 不会阻塞事件循环。
        """
        cached = getattr(self, "_chatroom_sessions_cache", None)
        if cached:
            return dict(cached)
        return {}

    async def _chatroom_live_session_ids(self) -> List[str]:
        """实时从账本算**全部聊天室会话 id**（虚拟群 + 私聊流）—— 分段守卫的兜底。

        ⚠️ 为什么要兜底：``_chatroom_sessions_cache`` / ``_chatroom_private_session_ids``
        都是后台刷新的快照，新建房间/新建傀儡到下一轮刷新前有空窗（room 表为空时
        群聊快照直接是空 dict）⇒ 空窗内的回复会被宿主按全局开关拆成细碎气泡
        （2026-12-23 实测）。这里**只读计算、无副作用**（不写缓存、不刷窗口），
        账本读走 ``ledger.run``（专属单线程，不阻塞事件循环）；
        账本不可用/读失败/超时返回 ``[]``（调用方回退快照）。
        """
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None:
            return []
        try:
            rooms = await asyncio.wait_for(ledger.run(ledger.list_rooms), timeout=1.5)
            members = await asyncio.wait_for(ledger.run(ledger.list_members), timeout=1.5)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 实时会话名单兜底失败（回退快照）：%r", exc)
            return []
        ids: List[str] = list(
            mk_chatroom.splitter_guard.collect_room_session_ids(rooms or [])
        )
        my_bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        for member in members or []:
            if not isinstance(member, dict):
                continue
            account = str(member.get("account") or "").strip()
            if not account:
                continue
            kind = str(member.get("kind") or "")
            if kind == "user_role" or (
                kind == "bot"
                and member.get("puppet")
                and str(member.get("bot_id") or "") != my_bot_id
            ):
                sid = mk_chatroom.session_id_for_private(account)
                if sid not in ids:
                    ids.append(sid)
        return ids

    async def _chatroom_own_line_inflight(self, session_id: str) -> bool:
        """这个聊天流对应的房间里，**本 Bot** 有没有还没进终态的**台词单**。

        ★ 2026-12-06「同一幕只说一句」（实测 bug 修复）：
        群聊时光机**同一幕**会给同一个 Bot 两个开口触发源——
        ① 排阵产出的**台词单**（``turn_id`` 非空）⇒ 她在正常轮里接话；
        ② 跨 Bot 的 **/mktl hi 命令** ⇒ 命令执行时又主动开口一次。
        ②比①晚到（命令是投给对方进程的），宿主此时已经跑完第一轮 ⇒
        **同一幕说两遍**，而且第二遍的 reply_target 是**她自己的上一条**
        （宿主拿最近一条消息当 target）⇒ 变成「自己回复自己」。

        判据用账本 ``bot_inflight_line_in_room``（只看 ``turn_id != ''``）：
        - 私聊 / 非房间流 ⇒ 查不到房间 ⇒ False ⇒ 主动开口照旧
          （「麦麦找你」、用户手敲 ``/mk hi`` 一概不受影响）；
        - 读不到账本 ⇒ False ⇒ 宁可多开口，也不让 Bot 哑掉。
        """
        ledger = getattr(self, "_chatroom_ledger", None)
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        if ledger is None or not bot_id or not session_id:
            return False
        try:
            sessions = await self._chatroom_room_sessions_async()
            room_id = str((sessions or {}).get(session_id) or "")
            if not room_id:
                return False
            return bool(await ledger.run(
                ledger.bot_inflight_line_in_room, bot_id, room_id
            ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 台词单在途核对失败（按「没有」处理）：%r", exc)
            return False

    async def _chatroom_error_loop(self) -> None:
        """定期扫错误快照 → 写账本。"""
        watcher = self._chatroom_error_watcher
        ledger = self._chatroom_ledger
        if watcher is None or ledger is None:
            return
        last_prune = 0.0
        while True:
            try:
                await asyncio.sleep(5.0)
                now = time.monotonic()
                if now - last_prune >= 3600.0:
                    try:
                        await ledger.run(ledger.prune_error_reports)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[聊天室] 清理过期故障摘要失败：%r", exc)
                    last_prune = now
                session_ids = self._chatroom_session_ids()
                # 2026-12-26：poll 是同步函数（rglob 全目录枚举 + 同步账本写），
                #   放在事件循环上会整段卡住插件；挪到线程里跑（返回值与语义不变）。
                written = await asyncio.to_thread(
                    watcher.poll, ledger, session_ids=session_ids or None
                ) or []
                await self._chatroom_send_text_failure_bubbles(written, session_ids)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 错误扫描循环异常：%r", exc)

    async def _chatroom_send_text_failure_bubbles(
        self, reports: List[Dict[str, Any]], session_ids: List[str]
    ) -> None:
        """宿主 planner / reply 等文本回复失败 ⇒ 发聊天流气泡，不挂顶部通知栏。

        ★ 2026-12-24：与媒体失败同通道（``ctx.send.text``）、同格式口径
        「⚠️ 文字回复这次没出来：{原因}。{操作提示}」，前端收尾判据与
        ``memory_write.is_system_notice`` 同步识别 ⇒ 既不写人物画像，
        也不让页面一直卡在「等待中」。
        只处理**有会话归属**的失败；后台调用错误照旧留在顶部通知栏。
        同一会话 30 秒冷却，防止切模型重试期间连续超时刷屏。
        """
        mod = getattr(mk_chatroom, "errorscan", None) if mk_chatroom is not None else None
        if mod is None or not reports:
            return
        known_sids = set(session_ids or ())
        if not known_sids:
            return
        now = time.monotonic()
        cooldown = getattr(self, "_chatroom_text_failure_cooldown", None)
        if not isinstance(cooldown, dict):
            cooldown = {}
            self._chatroom_text_failure_cooldown = cooldown
        for item in reports:
            sid = str(item.get("session_id") or "").strip()
            if sid not in known_sids:
                continue
            if now - float(cooldown.get(sid, 0.0)) < 30.0:
                continue
            text = str(mod.describe_reply_failure_bubble(item) or "").strip()
            if not text:
                continue
            try:
                await self.ctx.send.text(text, sid)
                cooldown[sid] = now
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][文本失败] 发提示气泡出错：%r", exc)

    def _chatroom_session_ids(self) -> List[str]:
        """本聊天室所有虚拟群的 session_id（用于过滤错误快照）。

        ⚠️ **读缓存，不读账本** —— 账本读是**同步 SQLite**，
        放在事件循环里会阻塞整个插件（实测踩过：所有查询超时）。
        缓存由后台回读循环刷新（见 ``_chatroom_room_sessions_async``）。
        """
        return list(getattr(self, "_chatroom_sessions_cache", {}) or {})

    def _narrative_should_speak(self, stream_id: str) -> bool:
        """拿到设定卡之后，要不要**因为它**主动开口。

        ★ 2026-12-07 用户拍板：群聊不许时光机替谁做主 —— **群聊不因设定卡开口**，
        谁说话全归排阵/波次（旁白段已经进了排阵，这一幕自然有人接话）。
        私聊 / 普通聊天没有排阵 ⇒ 照旧开口（不开口就没人说话）。
        """
        try:
            if stream_id and stream_id in set(self._chatroom_session_ids()):
                return False
        except Exception:  # noqa: BLE001
            pass
        return True

    async def _chatroom_refresh_card_windows(
        self,
        room_sessions: Dict[str, str],
        live_members: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """``{session_id: {"latest": 该流最新幕, "inflight": [她手里在途单所属幕]}}``。

        给注入钩子判「这张设定卡还活不活」：
        - 群聊：session → room_id 直接查账本最新幕；
        - 私聊：一个 session 可能对应多个线程（同一个「我的角色」对多个 Bot），
          取**创建时间最新**的那一幕；
        - 读账本失败 ⇒ 不给条目（钩子按「不注入」处理，宁可不生效）。

        ``live_members``（2026-12-23）：可选，账本实时读的成员列表
        （``ledger.list_members()``）。传了就不用本进程内存态 ``svc._members`` /
        ``svc._my_role_order`` —— 别的进程刚克隆/新建的 Bot 或角色，本进程内存
        没刷新也不会漏掉它们的私聊流幕窗口。
        """
        out: Dict[str, Dict[str, Any]] = {}
        ledger = self._chatroom_ledger
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        if ledger is None:
            return out
        latest = await ledger.run(ledger.latest_segments)
        inflight: Dict[str, List[str]] = {}
        if bot_id:
            try:
                inflight = await ledger.run(ledger.inflight_delivery_segments, bot_id)
            except Exception:  # noqa: BLE001
                inflight = {}

        def _pack(room_id: str) -> Optional[Dict[str, Any]]:
            row = latest.get(str(room_id) or "")
            seg = str((row or {}).get("segment_id") or "")
            flights = [s for s in (inflight.get(str(room_id) or "") or []) if s]
            if not seg and not flights:
                return None
            return {"latest": seg, "inflight": flights, "room_id": str(room_id or "")}

        for session_id, room_id in (room_sessions or {}).items():
            info = _pack(str(room_id) or "")
            if info:
                out[str(session_id)] = info
        # 私聊：session_id_for_private(我的角色账号) ↔ private_<对方Bot>_<我的角色>
        # ⚠️ 2026-12-23：傀儡 Bot 也是「我的角色」的一端（与 _media_pref_targets 同口径），
        #    漏掉它 ⇒ 傀儡账号的私聊流没有幕 id ⇒ 媒体开关快照 scene 恒为空 ⇒
        #    旧快照被永久复用（点开关不生效、伊伊/尔尔的图与语音全乱）。
        svc = getattr(self, "_chatroom", None)
        live = live_members is not None
        if live:
            member_map = {
                str(m.get("member_id") or ""): m
                for m in live_members
                if isinstance(m, dict) and str(m.get("member_id") or "")
            }
        else:
            member_map = getattr(svc, "_members", {}) or {}
        my_roles = list(getattr(svc, "_my_role_order", []) or []) if svc is not None else []
        for mid, member in (member_map or {}).items():
            if not isinstance(member, dict):
                continue
            kind = str(member.get("kind") or "")
            if live and kind == "user_role":
                # 实时成员表里新克隆/新建的角色，本进程顺序表可能还没收录
                if str(mid) not in my_roles:
                    my_roles.append(str(mid))
                continue
            if kind != "bot" or not member.get("puppet"):
                continue
            if str(mid) not in my_roles:
                my_roles.append(str(mid))
        bot_mids = [
            str(mid) for mid, member in (member_map or {}).items()
            if isinstance(member, dict) and str(member.get("kind") or "") == "bot"
        ]
        for role_mid in my_roles:
            role = member_map.get(role_mid) or {}
            account = str(role.get("account") or "")
            if not account or mk_chatroom is None:
                continue
            sid = mk_chatroom.session_id_for_private(account)
            best_at = ""
            best: Optional[Dict[str, Any]] = None
            for bot_mid in bot_mids:
                thread = f"private_{bot_mid}_{role_mid}"
                info = _pack(thread)
                if not info:
                    continue
                at = str((latest.get(thread) or {}).get("created_at") or "")
                if best is None or at >= best_at:
                    best_at, best = at, info
            if best:
                out[sid] = best
        return out

    async def _chatroom_refresh_cfg_cache(self) -> None:
        """读一次 [chatroom] 配置段并缓存。

        ⚠️ **必须在插件加载/配置变更时做，而不是在 WebUI 查询里做** ——
        查询是「宿主→插件」的调用，里面再发「插件→宿主」的 RPC 是**嵌套 RPC**，
        实测会把查询**直接卡到超时**（宿主上限 10 秒），页面整个起不来。
        """
        try:
            raw = await self._plugin_config()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 读取配置失败：%r", exc)
            return
        if not isinstance(raw, dict):
            return
        cfg = raw.get("chatroom")
        self._chatroom_cfg_cache = cfg if isinstance(cfg, dict) else {}
        # [plugin] 里的超时秒数要镜像给 service：bootstrap 不能发嵌套 RPC 读配置。
        # 2026-12-21：键名 private_reply_timeout_seconds → bot_reply_timeout_seconds；
        # 旧 config.toml 残留旧键时仍读它的值（extra=ignore 不会报错，但也不会自动搬），
        # 保证用户之前调好的秒数不丢；新键优先。
        plugin_cfg = raw.get("plugin") or {}
        raw_timeout = plugin_cfg.get(
            "bot_reply_timeout_seconds", plugin_cfg.get("private_reply_timeout_seconds", 180)
        )
        try:
            self._chatroom_bot_reply_timeout_seconds = int(raw_timeout)
        except (TypeError, ValueError):
            self._chatroom_bot_reply_timeout_seconds = 180

    async def _chatroom_style_fixed(self) -> Optional[bool]:
        """本 Bot 的说话风格是否已按内核侧固化。

        **判定口径**：小说体格式守卫在生效（``reply_format.enabled = true``，旧 ``style_guard`` 仅兜底）
        ⇒ 风格已固化；关掉 ⇒ 未固化；读不到 ⇒ 不知道（返回 None）。

        02 文档 8.4 第 3 条：「具体怎么判定由**内核侧**提供结果，聊天室只认这个结果、
        不关心实现」—— 这里就是内核侧，判定口径由本插件自己给。
        """
        try:
            raw = await self._plugin_config()
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(raw, dict):
            return None
        cfg = raw.get("reply_format")
        if not isinstance(cfg, dict):
            cfg = raw.get("style_guard")  # 兼容合并前的旧配置节
        if not isinstance(cfg, dict):
            return None
        try:
            effective = self._effective_style_guard(cfg)
        except Exception:  # noqa: BLE001
            return None
        return bool(effective.get("enabled", True))

    def _chatroom_instance_root(self) -> Optional[Path]:
        """从 ``ctx.paths.data_dir`` 反推**实例根**（它其实是插件数据目录）。

        ⚠️ 2026-12-16 F-24：推导失败**不再**退回 ``Path(data_dir)``——
        那是插件自己的数据目录，不是实例根（2026-11-30 真机坑：头像/语音永远找不到）。
        返回 None 让调用方显式降级并记日志。
        """
        data_dir = getattr(getattr(self.ctx, "paths", None), "data_dir", None)
        if data_dir is None:
            return None
        if mk_chatroom is None:
            logger.warning("[MaiKnock][聊天室] 子包未就绪，无法推导实例根")
            return None
        try:
            root = mk_chatroom.errorscan.instance_root_from_data_dir(Path(data_dir))
        except Exception as exc:  # noqa: BLE001
            logger.error("[MaiKnock][聊天室] 推导实例根失败，不退回插件数据目录：%r", exc)
            return None
        return root

    def _chatroom_profile_signature(self) -> Optional[tuple]:
        """本实例「头像文件 + bot_config.toml」的签名（路径, mtime_ns, size）。

        心跳里比对这个签名：变了才重写账本 ⇒ 用户在宿主私聊窗口换头像/
        改名后，聊天室 30s 内自动跟上（无需重启 Bot）。
        """
        root = self._chatroom_instance_root()
        if root is None:
            return None
        sig_avatar = None
        sig_cfg = None
        if mk_chatroom is not None:
            try:
                avatar = mk_chatroom.botavatar.find_bot_avatar_path(root)
                if avatar is not None:
                    st = avatar.stat()
                    sig_avatar = (str(avatar), st.st_mtime_ns, st.st_size)
            except Exception as exc:  # noqa: BLE001
                logger.debug("[MaiKnock][聊天室] 头像签名跳过：%r", exc)
            try:
                if self._chatroom_workspace is not None:
                    cfg = mk_chatroom.hostinfo.bot_config_path(
                        self._chatroom_workspace, self._chatroom_self_directory
                    )
                    # ★ 2026-12-26：配置签名改内容指纹（控制台写 bot_config.toml 后立刻识别）
                    cfg_stamp = _file_content_stamp(cfg)
                    if cfg_stamp is not None:
                        sig_cfg = (str(cfg), cfg_stamp[0], cfg_stamp[1])
            except Exception as exc:  # noqa: BLE001
                logger.debug("[MaiKnock][聊天室] 配置签名跳过：%r", exc)
        return sig_avatar, sig_cfg

    async def _chatroom_on_heartbeat(self) -> None:
        """网关心跳成功 ⇒ 打卡 + 检查本 Bot 资料有没有变。

        页面据此判活：某 Bot 太久没打卡 ⇒ 即使账本还写着 ready、registry 也写着
        running，也当成「失联/进程崩了」⇒ 回显禁用。这是「中途停止运行」的兜底。
        另外：头像/配置签名变化时异步重写状态行（不阻塞保活循环）。

        2026-12-26：打卡原本是**同步**账本写（抢 ledger._lock + 跨进程写锁重试），
        撞锁时会把事件循环整段卡住；改成走 ``ledger.run``（专属线程）。
        网关的 ``_notify_heartbeat`` 支持协程回调（自己起 task，不阻塞心跳）。
        """
        ledger = self._chatroom_ledger
        if ledger is None or not self._chatroom_bot_id:
            return
        # ★ R-01（2026-12-31）：心跳打卡降频——至少间隔 45s 才写一次账本
        #   （网关 30s 一跳 ⇒ 约每两跳写一次；失联阈值 90s 仍留 30s 余量）。
        _now_mono = time.monotonic()
        _last_touch = float(getattr(self, "_chatroom_last_touch_mono", 0.0) or 0.0)
        if _last_touch <= 0.0 or (_now_mono - _last_touch) >= 45.0:
            try:
                await ledger.run(ledger.touch_bot_status, self._chatroom_bot_id)
                self._chatroom_last_touch_mono = _now_mono
            except Exception as exc:  # noqa: BLE001
                logger.debug("[MaiKnock][聊天室] 心跳打卡失败（忽略）：%r", exc)
        if self._chatroom_profile_sig is None:
            # 第一次心跳：只记基线，正常启动时的自报已经写过一次了。
            self._chatroom_profile_sig = self._chatroom_profile_signature()
            return
        sig = self._chatroom_profile_signature()
        if sig is None or sig == self._chatroom_profile_sig:
            return
        task = self._chatroom_profile_report_task
        if task is not None and not task.done():
            return
        logger.info("[MaiKnock][聊天室] 检测到本 Bot 资料变化，重写接入状态（头像/名字）")
        self._chatroom_profile_report_task = asyncio.create_task(self._chatroom_report_status())

    async def _chatroom_on_connection_change(self, connected: bool, error: str) -> None:
        """网关连通性翻转时回调（连上 / 断开各一次）。

        ⚠️ 从回调里重写账本状态：连上 ⇒ ready（页面自动解禁），断开 ⇒ gateway_off。
        ⚠️ 刻意**不 await** 复杂操作，只调现成的 _chatroom_report_status（它读实时
        连接状态 + 风格 + 头像，写一个状态行），避免拖慢保活心跳。
        """
        logger.info(
            "[MaiKnock][聊天室] 网关连通性变化（Bot %s）：%s ⇒ 重写接入状态",
            self._chatroom_bot_id[:12], "已连上" if connected else ("断开：" + (error or "未知")),
        )
        await self._chatroom_report_status()

    async def _chatroom_report_status(self) -> None:
        """把**本实例**的接入状态写进共享账本（各 Bot 自报，中控汇总）。"""
        ledger = self._chatroom_ledger
        if ledger is None or not self._chatroom_bot_id:
            return
        pool = self._chatroom_gateway
        handshake_ok: Optional[bool] = None
        detail = ""
        if pool is not None:
            rows = [row for row in pool.status() if row.get("bot_id") == self._chatroom_bot_id]
            if rows:
                handshake_ok = bool(rows[0].get("connected"))
                detail = str(rows[0].get("error") or "")
        style_fixed = await self._chatroom_style_fixed()
        status = "ready"
        if handshake_ok is False:
            status = "gateway_off"
        elif style_fixed is False:
            status = "style_unfixed"
        # ⚠️ registry 里的实例名可能被改名（WebUI 多 Bot 管理）：每次自报都重读，
        #    别用启动时缓存的那一版（改名后账本里永久是旧名）。
        try:
            if mk_chatroom is not None and self._chatroom_workspace is not None:
                for bot in mk_chatroom.hostinfo.read_bots(self._chatroom_workspace):
                    if str(bot.get("bot_id") or "") == self._chatroom_bot_id:
                        self._chatroom_bot_name = str(bot.get("name") or self._chatroom_bot_name)
                        break
        except Exception as exc:  # noqa: BLE001
            logger.debug("[MaiKnock][聊天室] 刷新实例名失败（用旧值）：%r", exc)
        # ⚠️ 读本实例的 Bot 专属头像（data/avatar/internal/webui_bot_*.png）⇒
        #    写进共享账本，让中控/页面能看到**别的 Bot** 的头像
        #    （头像 uuid 只存在设置它的浏览器 localStorage 里，无法从 bot_id 推导 URL）。
        avatar = ""
        instance_root = self._chatroom_instance_root()
        try:
            if instance_root is not None and mk_chatroom is not None:
                avatar = mk_chatroom.botavatar.load_bot_avatar(instance_root) or ""
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 读 Bot 头像失败（回落默认）：%r", exc)
        if not avatar and instance_root is not None and mk_chatroom is not None:
            # 静默失效守卫：文件在却读不出来，必须留痕，不能悄悄退回 🤖。
            try:
                found = mk_chatroom.botavatar.find_bot_avatar_path(instance_root)
                if found is not None:
                    logger.warning("[MaiKnock][聊天室] 头像文件存在但读不出，回落默认：%s", found)
            except Exception:  # noqa: BLE001
                pass
        try:
            # 2026-12-26：账本写一律走 ledger.run（专属线程），不在事件循环上抢锁。
            await ledger.run(
                ledger.set_bot_status,
                self._chatroom_bot_id,
                status,
                name=self._chatroom_bot_name,
                detail=detail,
                handshake_ok=handshake_ok,
                style_fixed=style_fixed,
                avatar=avatar,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 写接入状态失败：%r", exc)
        # 签名以「本次已成功读到的文件」为准；写账本失败也记，避免心跳反复重写。
        self._chatroom_profile_sig = self._chatroom_profile_signature()

    def _check_version_consistency(self) -> None:
        """版本号一致性自检（审计 A-3）。

        VERSION 常量是唯一来源；_manifest.json / config.toml 是静态文件、无法引用
        Python 常量，故启动时比对并告警——避免「日志说一个版本、manifest 说另一个、
        文档说第三个」这种排查时误导人的漂移。
        """
        try:
            manifest = Path(__file__).parent / "_manifest.json"
            if manifest.exists():
                data = json.loads(manifest.read_text(encoding="utf-8"))
                mver = str(data.get("version") or "")
                if mver and mver != VERSION:
                    logger.warning(
                        "[MaiKnock] 版本不一致：plugin.py VERSION=%s，_manifest.json version=%s —— 请同步",
                        VERSION, mver,
                    )
            # B-5（15:50 审计）：config.toml 的 [plugin].config_version 也要比对——
            # 它恰恰是宿主回写配置时最会动的字段，漏检等于白检。
            cfg = Path(__file__).parent / "config.toml"
            if cfg.exists():
                cver = self._read_toml_config_version(cfg)
                if cver and cver != VERSION:
                    logger.warning(
                        "[MaiKnock] 版本不一致：plugin.py VERSION=%s，config.toml config_version=%s —— 请同步",
                        VERSION, cver,
                    )
        except Exception as exc:  # noqa: BLE001
            logger.debug("[MaiKnock] 版本自检跳过：%s", exc)

    @staticmethod
    def _read_toml_config_version(path: Path) -> str:
        """读 config.toml 的 [plugin].config_version（无 tomllib 或解析失败时返回空串）。"""
        if tomllib is None:  # F-14：Python < 3.11 且无 tomli
            return ""
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            return str((data.get("plugin") or {}).get("config_version") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _detect_legacy_style_guard(self) -> None:
        """启动/配置变更时预热原始 config.toml 缓存，并提前告警旧格式。

        ⚠️ 根因订正（0.2.3 回归轮 2026-11-24 实测，F-12·P1）：宿主
        ``config.get_plugin`` 返回的是它自己读文件后的**缓存段**——保留
        ``blocks`` 未知键、缺失新键**不填**默认值；宿主 watchfiles 丢变更
        通知时这份缓存**陈旧是永久的**（on_config_update 不触发）。早前
        「pydantic 归一化剥掉 blocks」的判断是错的，特此更正。

        ⇒ 开关真值不能信宿主段：``_effective_style_guard`` 每次 gate 都
        以原始 config.toml 为准（mtime 缓存）。本方法只负责 ①预热缓存；
        ②旧格式迁移 warning 在加载时就打，不等第一条消息。
        """
        self._f4_legacy_warn_key = None
        raw = self._raw_style_guard()
        if not raw:
            return
        blocks = raw.get("blocks")
        if (
            isinstance(blocks, dict)
            and ("inner_enabled" in blocks or "action_enabled" in blocks)
            and "内心想法" not in raw
            and "动作环境" not in raw
        ):
            key = (
                bool(blocks.get("inner_enabled", True)),
                bool(blocks.get("action_enabled", True)),
            )
            if self._f4_legacy_warn_key != key:
                self._f4_legacy_warn_key = key
                logger.warning(
                    "[MaiKnock] 检测到旧版配置 [style_guard.blocks]——开关真值已按它生效："
                    "内心想法=%s 动作/环境=%s。在 WebUI 配置页保存一次设置即可彻底迁移成新格式",
                    key[0], key[1],
                )

    async def on_unload(self) -> None:
        """SDK 契约要求：宿主卸载插件时调用。

        热重载 = 卸载 + 重建实例：未完成的回读任务若不取消会孤儿化
        （旧 task 继续跑并可能在错误时机发消息），这里统一取消。
        """
        _extra_tasks = []
        for _attr in ("_chatroom_boot_task", "_chatroom_private_guard_task",
                      "_chatroom_profile_report_task", "_chatroom_clear_puppet_task"):
            _t = getattr(self, _attr, None)
            if _t is not None and not _t.done():
                _t.cancel()
                _extra_tasks.append(_t)
        for _attr in ("_chatroom_valve_close_tasks", "_chatroom_heard_retry_tasks",
                      "_chatroom_valve_recheck_tasks"):
            for _t in list(getattr(self, _attr, None) or ()):
                if not _t.done():
                    _t.cancel()
                    _extra_tasks.append(_t)
            if hasattr(self, _attr):
                setattr(self, _attr, set())
        if hasattr(self, "_chatroom_valve_recheck_pending"):
            self._chatroom_valve_recheck_pending = {}
        if _extra_tasks:
            try:
                await asyncio.gather(*_extra_tasks, return_exceptions=True)
            except Exception:  # noqa: BLE001
                pass
            logger.info("[MaiKnock] 卸载时取消了 %d 个聊天室后台任务", len(_extra_tasks))
        cancelled = 0
        for task in list(self._readback_tasks):
            if not task.done():
                task.cancel()
                cancelled += 1
        if cancelled:
            logger.info("[MaiKnock] 卸载时取消了 %d 个未完成的回读任务", cancelled)
        # 生图任务同理：热重载后旧任务还活着会往聊天流里补发孤儿图片。
        _media_cancelled = 0
        for task in list(getattr(self, "_chatroom_media_tasks", ()) or ()):
            if not task.done():
                task.cancel()
                _media_cancelled += 1
        if _media_cancelled:
            logger.info("[MaiKnock] 卸载时取消了 %d 个未完成的生图任务", _media_cancelled)
        _discover_task = getattr(self, "_media_api_discover_task", None)
        if _discover_task is not None and not _discover_task.done():
            _discover_task.cancel()
            logger.info("[MaiKnock] 卸载时取消了生图能力发现任务")
        if self._scan_task is not None and not self._scan_task.done():
            self._scan_task.cancel()
            logger.info("[MaiKnock] 卸载时取消了扫描循环任务")
        if self._host_shortcut_watch_task is not None and not self._host_shortcut_watch_task.done():
            self._host_shortcut_watch_task.cancel()
            logger.info("[MaiKnock] 卸载时取消了宿主快捷开关感应任务")
        self._host_shortcut_watch_task = None
        if self._chatroom_ledger is not None:
            try:
                self._chatroom_ledger.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 关闭共享账本时出错：%r", exc)
            self._chatroom_ledger = None
        if self._chatroom_sg_poll_task is not None:
            self._chatroom_sg_poll_task.cancel()
            self._chatroom_sg_poll_task = None
        self._chatroom_sg_sig = None   # 引用一起清，避免重启后基线是旧的（吸取 error_watcher 教训）
        if self._chatroom_error_task is not None:
            self._chatroom_error_task.cancel()
            self._chatroom_error_task = None
        if self._chatroom_collector_task is not None:
            self._chatroom_collector_task.cancel()
            self._chatroom_collector_task = None
        if self._chatroom_worker is not None:
            try:
                await self._chatroom_worker.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 停投递循环时出错：%r", exc)
            self._chatroom_worker = None
        # 按 Bot 清理的后台任务：热重载时取消，不留孤儿继续写宿主库
        if self._chatroom is not None:
            try:
                await self._chatroom.cancel_cleanup_tasks()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 取消清理任务时出错：%r", exc)
        # 内置生图：热重载时取消未完成的试画任务，不留孤儿继续写历史总账
        _img_svc = getattr(self._chatroom, "_imagegen_service", None) if self._chatroom is not None else None
        if _img_svc is not None:
            try:
                await _img_svc.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][内置生图] 关闭内置生图任务时出错：%r", exc)
        if self._chatroom_gateway is not None:
            try:
                await self._chatroom_gateway.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 关闭消息网关连接时出错：%r", exc)
            self._chatroom_gateway = None
        logger.info("[MaiKnock] 已卸载")

    # ---- 跨流记忆：配置窗口 → 宿主 bot_config.toml（逐行替换，不重写整份）----
    _MEMORY_CROSS_FIELDS = (
        ("heuristic_memory_cross_chat_enabled", True),
        ("heuristic_memory_group_to_private_enabled", True),
        ("heuristic_memory_private_to_group_enabled", True),
        ("chat_summary_writeback_message_threshold", False),
        ("heuristic_memory_recall_window_size", False),
    )
    # 各字段在宿主 config 里的缺省值（宿主缺该行时回显用；阈值宿主原值 36，窗口原值 20）
    _MEMORY_CROSS_DEFAULTS = {
        "heuristic_memory_cross_chat_enabled": True,
        "heuristic_memory_group_to_private_enabled": True,
        "heuristic_memory_private_to_group_enabled": True,
        "chat_summary_writeback_message_threshold": 36,
        "heuristic_memory_recall_window_size": 20,
    }

    # 2026-12-11：宿主开关快捷入口 —— 插件配置窗口 ⇄ 宿主 bot_config.toml
    # 2026-12-15：宿主为唯一真值源（面板 = 便捷入口）：
    #   - 配置窗口保存 ⇒ 面板值定向写回宿主 + 刷新插件镜像；
    #   - 启动 / 后台感应 ⇒ 宿主真值无条件刷进插件镜像（旧实现只补缺键不覆盖 ⇒ 脱轨）；
    #   - 写回按配置表定位（section-aware），避免 ``enable`` 这类同名键误伤其他表。
    # (插件分组, 字段名, 宿主表(空=根，支持点分路径), 宿主键, 是否布尔, 宿主缺键时的缺省)
    # ⚠️ sfx_enabled 是插件自有开关（宿主 bot_config.toml 无此键），不列入宿主映射。
    _HOST_SHORTCUTS = (
        ("reply_format", "enable_response_post_process", "response_post_process", "enable_response_post_process", True, True),
        ("reply_format", "remove_bracket_content", "response_post_process", "remove_bracket_content", True, False),
        # 2026-12-15 修复：mentioned_bot_reply 在宿主 [chat.reply_timing] 下，不是根表
        ("memory_cross", "mentioned_bot_reply", "chat.reply_timing", "mentioned_bot_reply", True, False),
    )

    @staticmethod
    def _host_shortcut_value(host_data: Dict[str, Any], host_section: str, host_key: str, default: Any) -> bool:
        """按点分表路径从宿主 bot_config.toml 解析结果里取快捷开关真值。"""
        node: Any = host_data
        for part in (host_section.split(".") if host_section else ()):
            node = node.get(part) if isinstance(node, dict) else None
        raw = node.get(host_key, default) if isinstance(node, dict) else default
        return bool(raw)

    @staticmethod
    def _toml_section_bounds(lines: List[str], section: str) -> Optional[Tuple[int, int]]:
        """返回 ``[section]`` 表体在行列表里的半开区间 ``(start, end)``（不含表头行）。

        表头允许行尾注释（宿主 ``[chat.reply_timing] # ...``），数组表 ``[[x]]``
        也算下一张表的边界。找不到返回 None。
        """
        header_re = re.compile(r"^[ \t]*(?:\[\[([^\[\]]+)\]\]|\[([^\[\]]+)\])[ \t]*(?:#.*)?$")
        start = None
        for i, line in enumerate(lines):
            m = header_re.match(line.rstrip("\r\n"))
            if m is None:
                continue
            if start is not None:
                return start, i
            name = (m.group(1) or m.group(2) or "").strip()
            if name == section:
                start = i + 1
        if start is None:
            return None
        return start, len(lines)

    @classmethod
    def _ensure_toml_key(cls, text: str, section: str, key: str, token: str) -> str:
        """在指定 TOML 表里确保有 ``key = token``（有则替换，无则追加到表尾）。"""
        lines = text.splitlines(keepends=True)
        key_re = re.compile(rf"^([ \t]*{re.escape(key)}[ \t]*=[ \t]*)([^\s#]+)([ \t]*(?:#.*)?)(\r?\n?)$")
        bounds = cls._toml_section_bounds(lines, section)
        if bounds is not None:
            start, end = bounds
            for i in range(start, end):
                m = key_re.match(lines[i])
                if m is not None:
                    lines[i] = m.group(1) + token + m.group(3) + m.group(4)
                    return "".join(lines)
            if end > 0 and not lines[end - 1].endswith(("\n", "\r")):
                lines[end - 1] += "\n"
            lines.insert(end, f"{key} = {token}\n")
            return "".join(lines)
        body = text
        if body and not body.endswith("\n"):
            body += "\n"
        if body:
            body += "\n"
        return body + f"[{section}]\n{key} = {token}\n"

    @classmethod
    def _replace_toml_value_in_section(
        cls, text: str, section: str, key: str, value: Any, as_bool: bool
    ) -> Tuple[str, bool]:
        """只在 ``[section]`` 表体内替换 ``key = 旧值`` 的值部分（保留行尾注释与其余内容）。

        ⚠️ 2026-12-15 修复：旧版全文正则在宿主 ``enable`` 上会命中 6 处（回复分割 /
        匿名统计 / MCP 四项），关一次回复分割会把它们一起关掉。按表定位后只动目标键。
        """
        token = ("true" if bool(value) else "false") if as_bool else str(int(value))
        lines = text.splitlines(keepends=True)
        bounds = cls._toml_section_bounds(lines, section)
        if bounds is None:
            return text, False
        start, end = bounds
        key_re = re.compile(rf"^([ \t]*{re.escape(key)}[ \t]*=[ \t]*)([^\s#]+)([ \t]*(?:#.*)?)(\r?\n?)$")
        hit = False
        for i in range(start, end):
            m = key_re.match(lines[i])
            if m is None:
                continue
            hit = True
            if m.group(2) != token:
                lines[i] = m.group(1) + token + m.group(3) + m.group(4)
        if not hit:
            return text, False
        return "".join(lines), True

    @staticmethod
    def _host_config_signature(host_cfg: Path) -> Optional[tuple]:
        """宿主 bot_config.toml 的签名 (路径, 内容长度, 内容摘要)。

        ★ 2026-12-26：由 (mtime_ns, size) 改为内容指纹，同长度改动也能立刻识别。
        """
        stamp = _file_content_stamp(host_cfg)
        if stamp is None:
            return None
        return (str(host_cfg), stamp[0], stamp[1])

    def host_shortcut_drift(self) -> Dict[str, Any]:
        """比较本机所有 Bot 的宿主快捷开关，找出偏离插件默认值的 Bot。

        「宿主配置」面板保存时会同步写回本机所有在册 Bot 的 bot_config.toml；
        但各 Bot 仍可能被单独改动而成为独立真值 ⇒ 必须显式检测并把差异告诉
        用户，不能让页面只显示本机值。
        """
        if mk_chatroom is None:
            return {"ok": False, "errors": ["聊天室子包未就绪"], "fields": {}}
        workspace = getattr(self, "_chatroom_workspace", None)
        own_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        if workspace is None or not own_id:
            return {"ok": False, "errors": ["工作区或当前 Bot 未就绪"], "fields": {}}
        try:
            bots = mk_chatroom.hostinfo.read_bots(Path(workspace))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "errors": [f"读宿主 Bot 名单失败：{exc!r}"], "fields": {}}
        entries: List[Dict[str, Any]] = []
        for bot in bots or []:
            bid = str(bot.get("bot_id") or "")
            if not bid:
                continue
            root = mk_chatroom.hostinfo.bot_working_dir(
                Path(workspace), str(bot.get("directory") or ".")
            )
            cfg_path = root / "config" / "bot_config.toml"
            values: Dict[Tuple[str, str], bool] = {}
            error = ""
            if not cfg_path.is_file():
                error = "bot_config.toml 不存在"
            else:
                try:
                    data = tomllib.loads(cfg_path.read_text(encoding="utf-8")) if tomllib else {}
                    for section, field, host_section, host_key, _as_bool, default in self._HOST_SHORTCUTS:
                        values[(section, field)] = self._host_shortcut_value(
                            data, host_section, host_key, default
                        )
                except Exception as exc:  # noqa: BLE001
                    error = f"读取失败：{exc!r}"
            entries.append({
                "bot_id": bid,
                "name": str(bot.get("name") or bid[:12]),
                "is_self": bid == own_id,
                "values": values,
                "error": error,
            })
        defaults = {
            (section, field): bool(default)
            for section, field, _host_section, _host_key, _as_bool, default
            in self._HOST_SHORTCUTS
        }
        return mk_chatroom.config_drift.compute(entries, defaults)

    @staticmethod
    def _write_text_atomic(path: Path, text: str) -> None:
        """同目录唯一临时文件 + fsync + os.replace，避免写坏宿主配置留下半截文件。"""
        path = Path(path)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def _all_host_config_paths(self) -> List[Path]:
        """本机所有在册 Bot 的 config/bot_config.toml（含当前实例）。"""
        paths: List[Path] = []
        if mk_chatroom is not None:
            ws = self._console_workspace()
            if ws is not None:
                try:
                    for b in mk_chatroom.hostinfo.read_bots(ws):
                        work = mk_chatroom.hostinfo.bot_working_dir(ws, str(b.get("directory") or "."))
                        p = Path(work) / "config" / "bot_config.toml"
                        if p.is_file():
                            paths.append(p)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[MaiKnock][宿主配置] 读 Bot 名单失败：%r", exc)
        root = self._chatroom_instance_root()
        if root is not None:
            p = Path(root) / "config" / "bot_config.toml"
            if p.is_file() and p not in paths:
                paths.append(p)
        return paths

    def _apply_host_shortcut_values_to_file(
        self, path: Path, values: List[Tuple[str, str, bool, bool]]
    ) -> None:
        """把一批宿主快捷开关值写回某个 Bot 的 bot_config.toml（原子写+备份）。"""
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return
        new_text = text
        for host_section, host_key, val, as_bool in values:
            token = ("true" if val else "false") if as_bool else str(int(val))
            new_text, hit = self._replace_toml_value_in_section(
                new_text, host_section, host_key, val, as_bool
            )
            if not hit:
                new_text = self._set_toml_key(new_text, host_section, host_key, token)
        if new_text == text:
            return
        try:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            backup = path.with_name(path.name + f".bak-host-shortcuts-{stamp}")
            backup.write_bytes(path.read_bytes())
            self._write_text_atomic(path, new_text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][宿主快捷开关] 写回 %s 失败：%r", path, exc)

    def _sync_host_shortcuts(self, cfg: Dict[str, Any]) -> None:
        """宿主开关快捷入口同步（2026-12-15 起以宿主为唯一真值源）。

        - ``cfg`` 非空（配置窗口保存）：面板值定向写回宿主 + 刷新共享控制台镜像；
        - ``cfg`` 为空（启动回显 / 后台感应）：宿主真值无条件刷进共享镜像，
          **覆盖**共享存储里的旧镜像（旧实现只补缺键不覆盖 ⇒ 宿主关了插件还显示开着）。
        宿主侧写前备份、值没变不写、tmp + os.replace 原子替换；插件镜像写共享存储。
        """
        echo_only = not isinstance(cfg, dict) or not cfg
        root = self._chatroom_instance_root()
        if root is None:
            return
        host_cfg = root / "config" / "bot_config.toml"
        try:
            if not host_cfg.is_file():
                return
            host_text = host_cfg.read_text(encoding="utf-8")
            host_data = tomllib.loads(host_text) if tomllib else {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][宿主快捷开关] 读取配置失败：%r", exc)
            return

        new_host = host_text
        store_patch: Dict[str, Dict[str, Any]] = {}
        other_values: List[Tuple[str, str, bool, bool]] = []
        if echo_only:
            _existing = self._console_store_sections()
        else:
            _existing = {}
        for section, field, host_section, host_key, as_bool, default in self._HOST_SHORTCUTS:
            host_val = self._host_shortcut_value(host_data, host_section, host_key, default)
            if echo_only:
                val = host_val
                cur_sec = _existing.get(section) if isinstance(_existing, dict) else None
                if isinstance(cur_sec, dict) and field in cur_sec:
                    # 共享存储已有全局值：启动回显不覆盖已保存的设置（D-24）
                    continue
            else:
                raw = (cfg.get(section) or {}).get(field) if isinstance(cfg, dict) else None
                if raw is None:
                    val = host_val
                else:
                    val = bool(raw)
                    token = ("true" if val else "false") if as_bool else str(int(val))
                    new_host, hit = self._replace_toml_value_in_section(
                        new_host, host_section, host_key, val, as_bool)
                    if not hit:
                        new_host = self._set_toml_key(new_host, host_section, host_key, token)
            store_patch.setdefault(section, {})[field] = bool(val)
            if not echo_only and raw is not None:
                other_values.append((host_section, host_key, bool(val), bool(as_bool)))

        if new_host != host_text:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            try:
                backup = host_cfg.with_name(host_cfg.name + f".bak-host-shortcuts-{stamp}")
                backup.write_bytes(host_cfg.read_bytes())
                self._write_text_atomic(host_cfg, new_host)
                logger.info("[MaiKnock][宿主快捷开关] 已写回 %s（备份 %s）", host_cfg.name, backup.name)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][宿主快捷开关] 写回 %s 失败：%r", host_cfg.name, exc)
        if not echo_only and other_values:
            for _p in self._all_host_config_paths():
                if _p != host_cfg:
                    self._apply_host_shortcut_values_to_file(_p, other_values)
        if store_patch:
            self._console_store_patch(store_patch)
        self._config_cache = None
        self._chatroom_cfg_cache = None
        self._host_shortcut_sig = self._host_config_signature(host_cfg)

    def _ensure_host_shortcut_watch(self) -> None:
        """幂等启动宿主开关镜像感应循环（5 秒 stat 一次宿主 bot_config.toml）。"""
        if self._host_shortcut_watch_task is not None and not self._host_shortcut_watch_task.done():
            return
        self._host_shortcut_watch_task = asyncio.create_task(self._host_shortcut_watch_loop())

    async def _host_shortcut_watch_loop(self) -> None:
        """宿主 bot_config.toml 变了 ⇒ 把宿主真值刷进插件 config.toml 镜像。"""
        while True:
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                logger.info("[MaiKnock][宿主快捷开关] 感应循环已停止")
                raise
            try:
                self._refresh_host_shortcut_mirrors()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][宿主快捷开关] 感应刷新异常：%s", exc)

    def _refresh_host_shortcut_mirrors(self) -> None:
        """文件签名变化才刷新（平时只有一次 stat 的开销）。"""
        root = self._chatroom_instance_root()
        if root is None:
            return
        host_cfg = root / "config" / "bot_config.toml"
        sig = self._host_config_signature(host_cfg)
        if sig is None or sig == self._host_shortcut_sig:
            return
        self._sync_host_shortcuts({})

    @staticmethod
    def _replace_toml_value(text: str, key: str, value: Any, as_bool: bool) -> Tuple[str, bool]:
        """只替换 ``key = 旧值`` 的值部分，保留行尾注释与其余所有内容。"""
        token = ("true" if bool(value) else "false") if as_bool else str(int(value))
        pattern = re.compile(rf"(?m)^([ \t]*{re.escape(key)}[ \t]*=[ \t]*)([^\s#]+)([ \t]*(?:#.*)?)$")

        def _sub(m: "re.Match[str]") -> str:
            if m.group(2) == token:
                return m.group(0)
            return m.group(1) + token + m.group(3)

        return pattern.sub(_sub, text), pattern.search(text) is not None

    @staticmethod
    def _toml_key_literal(key: str) -> str:
        """TOML 裸键只能装 ASCII；中文键（如「内心想法」）必须带引号。"""
        return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key, ensure_ascii=False)

    @classmethod
    def _toml_key_re(cls, key: str):
        lit = re.escape(cls._toml_key_literal(key))
        return re.compile(rf"^([ \t]*(?:{lit})[ \t]*=[ \t]*)([^\r\n]*)(\r?\n?)\Z")

    @classmethod
    def _set_toml_key(cls, text: str, section: str, key: str, token: str) -> str:
        """在指定 TOML 表里写一个键，保留行尾注释、缩进、行尾风格与其余所有内容。"""
        lines = text.splitlines(keepends=True)
        bounds = cls._toml_section_bounds(lines, section)
        key_re = cls._toml_key_re(key)
        if bounds is not None:
            start, end = bounds
            for i in range(start, end):
                m = key_re.match(lines[i])
                if m is None:
                    continue
                # 值部分不含 #（我们只会写 true/false/数字/固定中文档位），
                # 所以第一个 # 之前的空白都算旧值尾随空白，之后的整段原样留作注释。
                tail = re.match(r"^(.*?)([ \t]*#.*)?$", m.group(2))
                comment = tail.group(2) if tail is not None and tail.group(2) else ""
                lines[i] = m.group(1) + token + comment + m.group(3)
                return "".join(lines)
            nl = "\r\n" if "\r\n" in text else "\n"
            if end > 0 and not lines[end - 1].endswith(("\n", "\r")):
                lines[end - 1] += nl
            lines.insert(end, f"{cls._toml_key_literal(key)} = {token}{nl}")
            return "".join(lines)
        nl = "\r\n" if "\r\n" in text else "\n"
        body = text
        if body and not body.endswith(("\n", "\r")):
            body += nl
        if body:
            body += nl
        return body + f"[{section}]{nl}{cls._toml_key_literal(key)} = {token}{nl}"

    @classmethod
    def _coerce_general_config_value(cls, section: str, key: str, raw: Any) -> Tuple[Any, Optional[str]]:
        spec = _GENERAL_CONFIG_FIELDS.get(section, {}).get(key)
        if spec is None:
            return None, f"不支持的配置项：{section}.{key}"
        kind, low, high, options = spec
        if kind == "bool":
            if isinstance(raw, bool):
                return raw, None
            if isinstance(raw, str):
                flag = raw.strip().lower()
                if flag in ("true", "1", "yes", "on"):
                    return True, None
                if flag in ("false", "0", "no", "off"):
                    return False, None
            return None, f"{section}.{key} 应为 true/false"
        if isinstance(raw, bool):
            return None, f"{section}.{key} 不能是布尔值"
        if kind in ("int", "float"):
            try:
                value = int(raw) if kind == "int" else float(raw)
            except (TypeError, ValueError):
                return None, f"{section}.{key} 应为数字"
            if low is not None and value < low:
                return None, f"{section}.{key} 不能小于 {low}"
            if high is not None and value > high:
                return None, f"{section}.{key} 不能大于 {high}"
            return value, None
        if kind == "dict":
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except (TypeError, ValueError):
                    return None, f"{section}.{key} 应为对象"
            if not isinstance(raw, dict):
                return None, f"{section}.{key} 应为对象"
            return {str(k): str(v) for k, v in raw.items()}, None
        if kind == "json":
            # providers_json 与 bot_routes_json：统一接受 JSON 对象并规范化存入 TOML。
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except (TypeError, ValueError):
                    return None, f"{section}.{key} 不是合法 JSON"
            if not isinstance(raw, dict):
                return None, f"{section}.{key} 应为 JSON 对象"
            if key == "bot_image_models_json":
                routes = {}
                for bot_id, raw_model in raw.items():
                    if not isinstance(bot_id, str) or not bot_id.strip():
                        return None, f"{section}.{key} 的 Bot 路由格式不正确"
                    if isinstance(raw_model, dict):
                        mid = str(raw_model.get("model_id") or raw_model.get("model") or "").strip()
                    else:
                        mid = str(raw_model or "").strip()
                    if not mid:
                        continue
                    routes[bot_id.strip()] = mid
                return json.dumps(routes, ensure_ascii=False), None
            if key == "bot_image_prompt_json":
                # 2026-12-21：每 Bot 独立的生图语言/风格，与模型分流平行。
                # 结构 {bot_id: {"prompt_language": "zh"|"en", "prompt_style": "sfw"|"nsfw"}}；
                # 非法枚举归位缺省（en/sfw），不整条拒绝，避免一条坏数据毁掉全部配置。
                prompts = {}
                for bot_id, raw_val in raw.items():
                    if not isinstance(bot_id, str) or not bot_id.strip():
                        return None, f"{section}.{key} 的 Bot 路由格式不正确"
                    if not isinstance(raw_val, dict):
                        continue
                    lang = str(raw_val.get("prompt_language") or "").strip().lower()
                    style = str(raw_val.get("prompt_style") or "").strip().lower()
                    lang = lang if lang in {"zh", "en"} else "en"
                    style = style if style in {"sfw", "nsfw"} else "sfw"
                    multi = raw_val.get("multi_scene", True)
                    if isinstance(multi, str):
                        multi = multi.strip().lower() not in {"false", "0", "no", "off"}
                    prompts[bot_id.strip()] = {
                        "prompt_language": lang, "prompt_style": style,
                        "multi_scene": bool(multi),
                    }
                return json.dumps(prompts, ensure_ascii=False), None
            if key == "bot_routes_json":
                routes = {}
                for bot_id, route in raw.items():
                    if not isinstance(bot_id, str) or not bot_id.strip() or not isinstance(route, dict):
                        return None, f"{section}.{key} 的 Bot 路由格式不正确"
                    provider_id = str(route.get("provider") or "").strip()
                    model_id = str(route.get("model") or "").strip()
                    voice_id = str(route.get("voice") or "").strip()
                    if not (provider_id or model_id or voice_id):
                        continue
                    if not (provider_id and model_id and voice_id):
                        return None, f"Bot「{bot_id}」的服务商、模型和音色必须全部选择"
                    routes[bot_id] = {"provider": provider_id, "model": model_id, "voice": voice_id}
                return json.dumps(routes, ensure_ascii=False), None
            if not isinstance(raw.get("providers"), list):
                return None, f"{section}.{key} 应为包含 providers 数组的对象"
            tts_mod = getattr(mk_chatroom, "tts", None) if mk_chatroom is not None else None
            if tts_mod is None:
                return None, "语音模块尚未加载，无法保存服务商"
            try:
                providers = tts_mod.providers_from_config(
                    {"providers_json": json.dumps(raw, ensure_ascii=False)})
            except Exception:  # noqa: BLE001
                return None, f"{section}.{key} 服务商数据格式不正确"
            if len(providers) != len(raw["providers"]):
                return None, f"{section}.{key} 存在空或重复的服务商 ID"
            return json.dumps({"providers": providers}, ensure_ascii=False), None
        text = str(raw)
        if options is not None and text not in options:
            return None, f"{section}.{key} 不在可选档位里"
        return text, None

    @staticmethod
    def _toml_token(value: Any, kind: str) -> str:
        if kind == "bool":
            return "true" if value else "false"
        if kind == "int":
            return str(int(value))
        if kind == "float":
            return repr(float(value))
        if kind == "dict":
            parts = []
            for key, item in (value or {}).items():
                raw_key = str(key)
                quoted_key = raw_key if re.fullmatch(r"[A-Za-z0-9_-]+", raw_key) \
                    else json.dumps(raw_key, ensure_ascii=False)
                parts.append(quoted_key + " = " + json.dumps(str(item), ensure_ascii=False))
            return "{" + ", ".join(parts) + "}"
        return json.dumps(str(value), ensure_ascii=False)

    # ------------------------------------------------------------------
    # 控制台共享配置（唯一事实源：<workspace>/maichat/maiknock_data/console.json）
    #
    # 2026-12-23 架构调整：控制台数据（音色 / 生图模型 / 提示词 / 概率 /
    # 回复格式 / 跨流记忆 / 宿主快捷开关镜像）不再存在每个 Bot 的插件目录
    # config.toml 里（那是宿主加载/校验插件的壳），统一外置到工作区根下
    # maichat/maiknock_data/console.json（与 artjournal_data 同级）。
    #   - 所有 Bot 进程读写同一个文件 ⇒ 不再「写全部副本」、不再跨进程缓存陈旧；
    #   - 写：文件锁 + 读改写 + tmp + os.replace 原子替换；
    #   - 读：_plugin_config() 以宿主配置为底、共享存储覆盖（共享优先）。
    # ------------------------------------------------------------------

    _CONSOLE_STORE_SCHEMA = 1
    _CONSOLE_LOCK_TIMEOUT_S = 8.0
    _CONSOLE_LOCK_STALE_S = 20.0
    _CONSOLE_SELF_FILE = "console_self.json"

    def _console_workspace(self) -> Optional[Path]:
        """定位共享控制台存储所在的工作区根（不依赖聊天室后台是否已初始化）。"""
        ws = getattr(self, "_chatroom_workspace", None)
        if ws is not None:
            return Path(ws)
        if mk_chatroom is None:
            return None
        starts: List[Path] = []
        data_dir = getattr(getattr(getattr(self, "ctx", None), "paths", None), "data_dir", None)
        if data_dir:
            starts.append(Path(data_dir))
        starts.append(Path(__file__).resolve().parent)
        for start in starts:
            try:
                found = mk_chatroom.hostinfo.find_workspace_root(start)
            except Exception:  # noqa: BLE001
                found = None
            if found is not None:
                return Path(found)
        return None

    def _console_store_path(self) -> Optional[Path]:
        ws = self._console_workspace()
        if ws is None or mk_chatroom is None:
            return None
        try:
            return Path(mk_chatroom.hostinfo.default_console_store_path(ws))
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _console_store_stamp(path: Optional[Path]) -> Optional[Tuple[int, bytes]]:
        """共享存储 console.json 的内容指纹（★ 2026-12-26：不再用 mtime+size）。"""
        if path is None:
            return None
        return _file_content_stamp(path)

    def _console_store_read_raw(self, path: Optional[Path] = None) -> Dict[str, Any]:
        """同步读共享存储原始 JSON（★ 2026-12-26 起按**内容指纹**缓存；缺失/损坏返回 {}）。"""
        p = path if path is not None else self._console_store_path()
        stamp = self._console_store_stamp(p)
        cached = getattr(self, "_console_store_cache", None)
        if cached is not None and cached[0] == stamp:
            return cached[1] if isinstance(cached[1], dict) else {}
        data: Dict[str, Any] = {}
        if p is not None and stamp is not None:
            try:
                loaded = json.loads(Path(p).read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
                else:
                    logger.warning("[MaiKnock][控制台存储] %s 顶层不是对象，按空存储处理", p)
            except Exception as exc:  # noqa: BLE001
                logger.error("[MaiKnock][控制台存储] 读取 %s 失败：%r", p, exc)
        self._console_store_cache = (stamp, data)
        return data

    @staticmethod
    def _console_extract_sections(raw_cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """从整份配置里只取控制台白名单字段（按 TOML 解析后的原生类型）。"""
        out: Dict[str, Dict[str, Any]] = {}
        if not isinstance(raw_cfg, dict):
            return out
        for section, fields in _GENERAL_CONFIG_FIELDS.items():
            src = raw_cfg.get(section)
            if not isinstance(src, dict):
                continue
            picked = {key: src[key] for key in fields if key in src}
            if picked:
                out[section] = picked
        return out

    def _console_local_sections(self) -> Dict[str, Dict[str, Any]]:
        """从本实例 config.toml 提取控制台种子字段（共享存储缺失时的初始化来源）。"""
        path = Path(__file__).resolve().parent / "config.toml"
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return {}
        raw: Dict[str, Any] = {}
        if tomllib is not None:
            try:
                raw = tomllib.loads(text)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][控制台存储] 解析本地 config.toml 种子失败：%r", exc)
                return {}
        return self._console_extract_sections(raw)

    def _console_store_write_atomic(self, path: Path, data: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.is_file():
                backup = path.with_name(path.name + ".bak")
                shutil.copy2(path, backup)
        except OSError as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][控制台存储] 备份 %s 失败（继续写）：%r", path, exc)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _console_lock(self, path: Path) -> bool:
        """获取共享存储写锁（跨进程原子 mkdir；带超时与陈旧锁清理）。"""
        lock_dir = path.with_name(path.name + ".lock")
        try:
            lock_dir.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        deadline = time.time() + self._CONSOLE_LOCK_TIMEOUT_S
        while True:
            try:
                os.mkdir(lock_dir)
                try:
                    (lock_dir / "owner").write_text(
                        f"{os.getpid()} {time.time()}", encoding="utf-8")
                except OSError:
                    pass
                return True
            except FileExistsError:
                # 陈旧锁（进程崩溃遗留）：超过阈值直接清掉重抢
                try:
                    age = time.time() - lock_dir.stat().st_mtime
                    if age > self._CONSOLE_LOCK_STALE_S:
                        shutil.rmtree(lock_dir, ignore_errors=True)
                        continue
                except OSError:
                    continue
                if time.time() >= deadline:
                    logger.error("[MaiKnock][控制台存储] 抢写锁超时：%s", lock_dir)
                    return False
                time.sleep(0.05)
            except OSError as exc:  # noqa: BLE001
                logger.error("[MaiKnock][控制台存储] 建写锁失败：%s：%r", lock_dir, exc)
                return False

    @staticmethod
    def _console_unlock(lock_dir: Path) -> None:
        shutil.rmtree(lock_dir, ignore_errors=True)

    def _console_store_ensure_locked(self, path: Path) -> Dict[str, Any]:
        """（持锁调用）读共享存储；不存在则用本地 config.toml 种子初始化并落盘。"""
        data: Dict[str, Any] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception as exc:  # noqa: BLE001
                logger.error("[MaiKnock][控制台存储] %s 解析失败，将按本地种子重建：%r", path, exc)
        sections = data.get("sections")
        if not isinstance(sections, dict) or not sections:
            data = {
                "schema": self._CONSOLE_STORE_SCHEMA,
                "sections": self._console_local_sections(),
            }
            self._console_store_write_atomic(path, data)
            logger.info("[MaiKnock][控制台存储] 首次初始化共享存储：%s", path)
        data["schema"] = self._CONSOLE_STORE_SCHEMA
        return data

    def _console_store_read(self) -> Dict[str, Any]:
        """读共享存储（缺失时自动初始化；异常保底返回空结构）。"""
        path = self._console_store_path()
        if path is None:
            return {"schema": self._CONSOLE_STORE_SCHEMA, "sections": {}}
        data = self._console_store_read_raw(path)
        sections = data.get("sections")
        if isinstance(sections, dict) and sections:
            return data
        if not self._console_lock(path):
            return {"schema": self._CONSOLE_STORE_SCHEMA, "sections": {}}
        try:
            data = self._console_store_ensure_locked(path)
        finally:
            self._console_unlock(path.with_name(path.name + ".lock"))
        self._console_store_cache = (self._console_store_stamp(path), data)
        return data

    def _console_store_sections(self) -> Dict[str, Dict[str, Any]]:
        data = self._console_store_read()
        sections = data.get("sections")
        return sections if isinstance(sections, dict) else {}

    def _console_store_patch(self, patch: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        """把控制台字段补丁合并进共享存储（唯一写入口：锁 + 原子替换）。"""
        if not isinstance(patch, dict) or not patch:
            return {"ok": True, "changed": False}
        path = self._console_store_path()
        if path is None:
            return {"ok": False, "error": "找不到工作区根，无法定位控制台共享配置", "changed": False}
        lock_dir = path.with_name(path.name + ".lock")
        if not self._console_lock(path):
            return {"ok": False, "error": "控制台共享配置正被其它进程写入，请稍后重试", "changed": False}
        try:
            data = self._console_store_ensure_locked(path)
            sections = data.get("sections")
            if not isinstance(sections, dict):
                sections = {}
                data["sections"] = sections
            changed = False
            for section, fields in patch.items():
                if not isinstance(fields, dict) or not fields:
                    continue
                target = sections.get(section)
                if not isinstance(target, dict):
                    target = {}
                    sections[section] = target
                for key, value in fields.items():
                    if key not in target or target.get(key) != value:
                        target[key] = value
                        changed = True
            if changed:
                data["schema"] = self._CONSOLE_STORE_SCHEMA
                self._console_store_write_atomic(path, data)
            self._console_store_cache = (self._console_store_stamp(path), data)
        except Exception as exc:  # noqa: BLE001
            logger.error("[MaiKnock][控制台存储] 写入 %s 失败：%r", path, exc)
            return {"ok": False, "error": f"写控制台共享配置失败：{exc}", "changed": False}
        finally:
            self._console_unlock(lock_dir)
        if changed:
            self._config_cache = None
            self._chatroom_cfg_cache = None
            self._f4_raw_cache = None
        return {"ok": True, "changed": changed}

    @staticmethod
    def _console_merge_cfg(base: Dict[str, Any], sections: Dict[str, Any]) -> Dict[str, Any]:
        """共享存储覆盖到宿主/本地配置之上（共享优先；未涉及的键保持原样）。"""
        if not isinstance(base, dict):
            base = {}
        if not isinstance(sections, dict) or not sections:
            return base
        merged = dict(base)
        for section, fields in sections.items():
            if not isinstance(fields, dict):
                continue
            current = merged.get(section)
            target = dict(current) if isinstance(current, dict) else {}
            target.update(fields)
            merged[section] = target
        return merged

    # ---- 克隆 Bot 的按 bot_id 配置继承（console_self.json 种子）----
    # 共享存储里按 bot_id 索引的三张地图（生图模型 / 生图提示词 / 音色路由）。
    # 宿主克隆 Bot 会整目录复制 plugins/maiknock，本插件在目录里维护一份
    # console_self.json（记录「本实例 bot_id + 它的条目」）：
    #   - 新 Bot 首次启动：共享存储里没有它的条目、而 seed 是源 Bot 的
    #     ⇒ 把源条目复制到新 bot_id 下（克隆继承配置）；
    #   - 任何进程保存这些地图时：顺手把相关 Bot 的 seed 刷新为最新值
    #     （即使是在 Bot1 控制台改 Bot2，Bot2 将来被克隆也能带走最新值）。

    def _console_self_bot_id(self) -> str:
        bid = str(getattr(self, "_chatroom_bot_id", "") or "").strip()
        if bid:
            return bid
        ws = self._console_workspace()
        data_dir = getattr(getattr(getattr(self, "ctx", None), "paths", None), "data_dir", None)
        if ws is None or not data_dir or mk_chatroom is None:
            return ""
        try:
            me = mk_chatroom.hostinfo.resolve_self_bot(Path(ws), Path(data_dir))
        except Exception:  # noqa: BLE001
            me = None
        if isinstance(me, dict):
            return str(me.get("bot_id") or "").strip()
        return ""

    @staticmethod
    def _console_seed_read(path: Path) -> Dict[str, Any]:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _console_seed_write(self, path: Path, seed: Dict[str, Any]) -> bool:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(path).with_name(f"{Path(path).name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(seed, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][克隆种子] 写 %s 失败：%r", path, exc)
            return False

    @staticmethod
    def _console_parse_json_map(raw: Any) -> Dict[str, Any]:
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else {}
            except (TypeError, ValueError):
                return {}
        return {}

    def _console_seed_entries_for(self, sections: Dict[str, Any], bot_id: str) -> Dict[str, Any]:
        """从共享存储的 sections 里取某个 bot 的三项配置（无则省略键）。"""
        chat = sections.get("chatroom") if isinstance(sections, dict) else {}
        voice = sections.get("voice") if isinstance(sections, dict) else {}
        models = self._console_parse_json_map((chat or {}).get("bot_image_models_json"))
        prompts = self._console_parse_json_map((chat or {}).get("bot_image_prompt_json"))
        routes = self._console_parse_json_map((voice or {}).get("bot_routes_json"))
        out: Dict[str, Any] = {}
        model = str(models.get(bot_id) or "").strip()
        if model:
            out["bot_image_model"] = model
        prompt = prompts.get(bot_id)
        if isinstance(prompt, dict) and prompt:
            out["bot_image_prompt"] = prompt
        route = routes.get(bot_id)
        if isinstance(route, dict) and route:
            out["bot_route"] = route
        return out

    def _console_seed_refresh_all(self, _patch: Any = None) -> None:
        """把所有受管 Bot 的 console_self.json 刷成共享存储当前值。"""
        ws = self._console_workspace()
        if ws is None:
            return
        sections = self._console_store_sections()
        targets: Dict[str, Path] = {}
        if mk_chatroom is not None:
            try:
                for b in mk_chatroom.hostinfo.read_bots(ws):
                    b_id = str(b.get("bot_id") or "").strip()
                    if not b_id:
                        continue
                    work = mk_chatroom.hostinfo.bot_working_dir(ws, str(b.get("directory") or "."))
                    targets[b_id] = Path(work) / "plugins" / "maiknock" / self._CONSOLE_SELF_FILE
            except Exception as exc:  # noqa: BLE001
                logger.debug("[MaiKnock][克隆种子] 读宿主 Bot 名单失败：%r", exc)
        my_id = self._console_self_bot_id()
        if my_id:
            targets.setdefault(my_id, Path(__file__).resolve().parent / self._CONSOLE_SELF_FILE)
        for b_id, path in targets.items():
            if not path.parent.is_dir():
                continue
            seed = {"bot_id": b_id, **self._console_seed_entries_for(sections, b_id)}
            if self._console_seed_read(path) != seed:
                self._console_seed_write(path, seed)

    def _console_seed_reconcile(self) -> None:
        """启动对账：已配置 → 刷 seed；未配置但 seed 克隆自源 Bot → 继承源配置。"""
        ws = self._console_workspace()
        bid = self._console_self_bot_id()
        if ws is None or not bid:
            return
        own_seed_path = Path(__file__).resolve().parent / self._CONSOLE_SELF_FILE
        seed = self._console_seed_read(own_seed_path)
        sections = self._console_store_sections()
        entries = self._console_seed_entries_for(sections, bid)
        if entries:
            self._console_seed_refresh_all()
            return
        seed_bid = str(seed.get("bot_id") or "").strip()
        src_entries = {
            k: seed[k] for k in ("bot_image_model", "bot_image_prompt", "bot_route")
            if seed.get(k)
        }
        if seed_bid != bid and src_entries:
            chat_patch: Dict[str, Any] = {}
            voice_patch: Dict[str, Any] = {}
            if src_entries.get("bot_image_model"):
                cur = self._console_parse_json_map((sections.get("chatroom") or {}).get("bot_image_models_json"))
                cur[bid] = src_entries["bot_image_model"]
                chat_patch["bot_image_models_json"] = json.dumps(cur, ensure_ascii=False)
            if isinstance(src_entries.get("bot_image_prompt"), dict):
                cur = self._console_parse_json_map((sections.get("chatroom") or {}).get("bot_image_prompt_json"))
                cur[bid] = src_entries["bot_image_prompt"]
                chat_patch["bot_image_prompt_json"] = json.dumps(cur, ensure_ascii=False)
            if isinstance(src_entries.get("bot_route"), dict):
                cur = self._console_parse_json_map((sections.get("voice") or {}).get("bot_routes_json"))
                cur[bid] = src_entries["bot_route"]
                voice_patch["bot_routes_json"] = json.dumps(cur, ensure_ascii=False)
            patch: Dict[str, Dict[str, Any]] = {}
            if chat_patch:
                patch["chatroom"] = chat_patch
            if voice_patch:
                patch["voice"] = voice_patch
            if patch:
                res = self._console_store_patch(patch)
                logger.info(
                    "[MaiKnock][克隆种子] 新 Bot %s 继承源 Bot %s 的控制台配置：%s",
                    bid[-6:], seed_bid[-6:] or "?", "成功" if res.get("ok") else res.get("error"),
                )
            self._console_seed_refresh_all()
            return
        # 未配置且不是克隆来源：种子里只留自己的 bot_id（防旧种子再传给下一只）
        if seed != {"bot_id": bid}:
            self._console_seed_write(own_seed_path, {"bot_id": bid})

    async def save_general_plugin_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """保存通用四个模块与语音标签页的白名单字段（写入共享控制台存储）。"""
        if not isinstance(patch, dict):
            return {"ok": False, "error": "配置内容不是对象"}
        clean: Dict[str, Dict[str, Any]] = {}
        for section, fields in patch.items():
            if section not in _GENERAL_CONFIG_FIELDS:
                return {"ok": False, "error": f"不支持的配置分组：{section}"}
            if not isinstance(fields, dict):
                return {"ok": False, "error": f"{section} 不是对象"}
            section_clean: Dict[str, Any] = {}
            for key, raw in fields.items():
                value, err = self._coerce_general_config_value(section, key, raw)
                if err is not None:
                    return {"ok": False, "error": err}
                section_clean[key] = value
            if section_clean:
                clean[section] = section_clean
        if not clean:
            return {"ok": False, "error": "没有可保存的配置项"}
        # 跨流记忆总闸联动：关 ⇒ 两个子开关强制关；关→开 ⇒ 两个子开关自动全开。
        if "memory_cross" in clean:
            mc = clean["memory_cross"]
            master_key = "heuristic_memory_cross_chat_enabled"
            if master_key in mc:
                old_cfg = await self._plugin_config()
                old_mc = old_cfg.get("memory_cross") if isinstance(old_cfg, dict) else {}
                old_on = bool((old_mc or {}).get(master_key, True))
                if not mc[master_key]:
                    mc["heuristic_memory_group_to_private_enabled"] = False
                    mc["heuristic_memory_private_to_group_enabled"] = False
                elif not old_on:
                    mc["heuristic_memory_group_to_private_enabled"] = True
                    mc["heuristic_memory_private_to_group_enabled"] = True
        # 2026-12-23：只写共享存储 console.json 这一份（不再循环写所有 Bot 的 config.toml）。
        res = self._console_store_patch(clean)
        if not res.get("ok"):
            return {"ok": False, "error": str(res.get("error") or "写控制台共享配置失败")}
        written = [str(self._console_store_path() or "")]
        self._config_cache = None
        self._chatroom_cfg_cache = None
        # 生图/音色/提示词按 bot_id 的条目变化时，把对应 Bot 的克隆种子刷新一份
        try:
            self._console_seed_refresh_all(clean)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][控制台存储] 刷新 Bot 克隆种子失败：%r", exc)
        # 概率写成 0/1 ⇒ 行内图片/语音按钮跟着真实写一遍，别让页面显示与门控打架
        try:
            svc = self._svc()
            if svc is not None and hasattr(svc, "sync_media_prefs_to_probability"):
                link = await svc.sync_media_prefs_to_probability(clean)
                if link.get("errors"):
                    logger.warning("[MaiKnock][媒体开关] 行内按钮联动没全成功：%s", link["errors"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 行内按钮联动失败：%r", exc)
        await self.on_config_update("plugin", clean, "chatroom-webui")
        return {"ok": True, "written": written, "config": clean}

    def _sync_memory_cross_config(self, cfg: Dict[str, Any]) -> None:
        """配置窗口保存后写回本机所有在册 Bot 的 bot_config.toml（写前备份），并同步共享控制台存储保证回显一致。

        三条硬规矩：
        1. 只替换四个目标行，绝不重写整份 TOML（里面有 API Key / 模型配置）；
        2. 写前备份，值没变就不写；
        3. 总闸关 ⇒ 后两个强制关；总闸从关翻到开 ⇒ 后两个自动全开（之后允许单独关）。

        首次（共享存储尚无 [memory_cross] 段）以宿主现状为准回显 ——
        不会把用户手改的宿主配置冲掉。
        """
        root = self._chatroom_instance_root()
        if root is None:
            logger.debug("[MaiKnock][跨流记忆] 无法定位本 Bot 实例根，跳过写回")
            return
        try:
            # 实例根下就是本 Bot 自己的 config/bot_config.toml（多 Bot 天然隔离）
            host_cfg = root / "config" / "bot_config.toml"
            if not host_cfg.is_file():
                logger.warning("[MaiKnock][跨流记忆] 找不到 %s，跳过写回", host_cfg)
                return
            host_text = host_cfg.read_text(encoding="utf-8")
            host_data = tomllib.loads(host_text) if tomllib else {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][跨流记忆] 读取配置失败，跳过写回：%r", exc)
            return

        integration = (host_data.get("a_memorix") or {}).get("integration") or {}
        host_vals = {
            key: integration.get(key, self._MEMORY_CROSS_DEFAULTS[key])
            for key, as_bool in self._MEMORY_CROSS_FIELDS
        }

        sections = self._console_store_sections()
        store_mc = sections.get("memory_cross") if isinstance(sections, dict) else None
        if not isinstance(store_mc, dict) or not store_mc:
            # 首次运行：以宿主 bot_config.toml 现状为准，回显到共享控制台存储
            echo = {
                key: (bool(host_vals[key]) if as_bool else int(host_vals[key]))
                for key, as_bool in self._MEMORY_CROSS_FIELDS
            }
            res = self._console_store_patch({"memory_cross": echo})
            if res.get("ok"):
                logger.info("[MaiKnock][跨流记忆] 首次回显：已按 bot_config.toml 现状写入共享控制台存储")
            else:
                logger.warning("[MaiKnock][跨流记忆] 首次回显写入失败：%s", res.get("error"))
            return

        mc = cfg.get("memory_cross") if isinstance(cfg, dict) else None
        if not isinstance(mc, dict):
            logger.debug("[MaiKnock][跨流记忆] 配置里没有 memory_cross 分组，跳过写回")
            return
        master = bool(mc.get("heuristic_memory_cross_chat_enabled", True))
        g2p = bool(mc.get("heuristic_memory_group_to_private_enabled", True))
        p2g = bool(mc.get("heuristic_memory_private_to_group_enabled", True))
        threshold = int(mc.get("chat_summary_writeback_message_threshold", 18) or 18)
        recall_window = int(mc.get("heuristic_memory_recall_window_size", 20) or 20)
        old_master = bool(host_vals["heuristic_memory_cross_chat_enabled"])
        if not master:
            g2p = p2g = False
        elif not old_master:
            g2p = p2g = True
        final = {
            "heuristic_memory_cross_chat_enabled": master,
            "heuristic_memory_group_to_private_enabled": g2p,
            "heuristic_memory_private_to_group_enabled": p2g,
            "chat_summary_writeback_message_threshold": threshold,
            "heuristic_memory_recall_window_size": recall_window,
        }

        # 插件侧回显：共享控制台存储
        self._console_store_patch({
            "memory_cross": {
                key: (bool(final[key]) if as_bool else int(final[key]))
                for key, as_bool in self._MEMORY_CROSS_FIELDS
            }
        })

        # 宿主侧：所有 Bot 的 bot_config.toml（只替换/补齐目标行，写前备份，原子替换）
        def _apply_memory_cross(text: str) -> str:
            out = text
            for key, as_bool in self._MEMORY_CROSS_FIELDS:
                token = ("true" if final[key] else "false") if as_bool else str(int(final[key]))
                out, hit = self._replace_toml_value_in_section(
                    out, "a_memorix.integration", key, final[key], as_bool
                )
                if not hit:
                    out = self._set_toml_key(out, "a_memorix.integration", key, token)
            return out

        new_host_text = _apply_memory_cross(host_text)
        targets = [host_cfg]
        for _p in self._all_host_config_paths():
            if _p != host_cfg and _p.is_file():
                targets.append(_p)
        for _p in targets:
            try:
                _old = host_text if _p == host_cfg else _p.read_text(encoding="utf-8")
                _new = new_host_text if _p == host_cfg else _apply_memory_cross(_old)
                if _new == _old:
                    continue
                stamp = time.strftime("%Y%m%d_%H%M%S")
                backup = _p.with_name(_p.name + f".bak-memory-cross-{stamp}")
                backup.write_bytes(_p.read_bytes())
                self._write_text_atomic(_p, _new)
                logger.info("[MaiKnock][跨流记忆] 已写回 %s（备份 %s）", _p.name, backup.name)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][跨流记忆] 写回 %s 失败：%r", _p, exc)
        self._config_cache = None

    async def on_config_update(self, scope: str, config_data: Dict[str, Any], version: str) -> None:
        """B-3：宿主以 3 个位置参数调用（runner_main.py:2640-2645）。"""
        logger.info("[MaiKnock] 配置已更新：scope=%s version=%s", scope, version)
        # 配置缓存失效：下次读取重新拉宿主里的插件配置（否则改完不生效）
        self._config_cache = None
        # 聊天室配置缓存也要刷新（否则 WebUI 查询里读到的是旧值）
        self._chatroom_cfg_cache = None
        # 概率改了 ⇒ 旧幕的抽样结果作废，下一幕按新概率重抽
        self._chatroom_media_prob_rolls = {}
        # C-2：配置变更后立刻用插件自己的模型校验一遍读到的值——
        # 宿主校验用的是「归一化后」的配置，插件读到的是「原始 TOML」，
        # 两边对同一文件的解读**可能不同**（宿主支持 normalize_plugin_config 钩子）。
        # 这里做双侧留痕：哪一项非法、什么原因，插件侧也记一份。
        raw_cfg: Dict[str, Any] = {}
        try:
            raw_cfg = await self._plugin_config()
            self._validate_config_self(raw_cfg)
            # 2026-12-21：超时上限改了 ⇒ 同步给 collector 的群聊保险丝（下一轮生效）。
            # 直接复用刚拿到的 raw_cfg，不再发一次嵌套 RPC。
            pc = raw_cfg.get("plugin") or {}
            raw_to = pc.get("bot_reply_timeout_seconds", pc.get("private_reply_timeout_seconds", 180))
            try:
                self._chatroom_bot_reply_timeout_seconds = int(raw_to)
            except (TypeError, ValueError):
                self._chatroom_bot_reply_timeout_seconds = 180
            collector = getattr(self, "_chatroom_collector", None)
            if collector is not None and hasattr(collector, "set_bot_reply_timeout_seconds"):
                collector.set_bot_reply_timeout_seconds(self._chatroom_bot_reply_timeout_seconds)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 配置变更后自校验未能完成：%r", exc)
        # 跨流记忆：配置窗口保存 ⇒ 联动后写回宿主 bot_config.toml（失败只记日志，不影响插件）
        if raw_cfg:
            try:
                self._sync_memory_cross_config(raw_cfg)
                self._sync_host_shortcuts(raw_cfg)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][跨流记忆] 配置写回失败：%r", exc)
        else:
            logger.warning("[MaiKnock] 未读到插件配置，跳过跨流记忆与宿主快捷开关写回")
        # 2026-12-15：热重载后兜底确保镜像感应循环在跑（幂等）
        self._ensure_host_shortcut_watch()
        # F-10：config.toml 可能被改过（WebUI 保存 / 手编），重新检测旧格式接管
        self._detect_legacy_style_guard()
        # 工作区就绪时重连账本，让保存配置后的 emoji/闸门等内部键变化即时生效。
        try:
            await self._chatroom_refresh_cfg_cache()
            cfg = await self._chatroom_config()
            if getattr(self, "_chatroom_workspace", None) is not None:
                await self._chatroom_switch_ledger(cfg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][聊天室] 配置切换账本失败：%r", exc)
        # M2：配置变更可能启用/调整扫描循环；幂等确保它在跑（热重载后宿主可能重新推配置）
        self._ensure_scan_loop()

    # ---- 数据存取（N-2：拆文件 + 原子写）----
    # bindings.json     —— 低频写（自动绑定时写入），绑定信息
    # runtime_state.json —— 高频写（麦麦找你扫描循环的每日计数/上次触发时间，M2 启用）
    # 两者均为原子写（tmp + os.replace），并发或崩溃不会损坏 JSON。
    # 注意：data_dir 不含 bot 维度（build_plugin_paths 用 project_root），多 bot 同跑会共享。
    # 当前按单 bot 使用；多 bot 命名空间待 M2 确定可靠的 bot 标识后再引入。

    _BINDINGS_FILE = "bindings.json"
    _RUNTIME_FILE = "runtime_state.json"
    _LEGACY_FILE = "state.json"
    # 虚构时间线状态（与绑定信息、运行时状态分开存，避免互相污染）。
    # 2026-11-30 用户拍板：时间线**按聊天流隔离**——
    #   旧的单文件 timeline.json 是全局共享的，聊天室里拨的时间会漏进
    #   宿主私聊/群聊（2026-11-27 私聊 9 轮 query_memory 空转事故的直接诱因）。
    #   ⇒ 新状态一律写 timelines/tl_<sha256(session_id)[:12]>.json，一流一份；
    #   ⇒ 旧文件不再读写，首次访问时改名留档（.pre-multistream.bak）后弃用。
    _TIMELINE_FILE = "timeline.json"
    _TIMELINE_DIR = "timelines"
    _TIMELINE_LEGACY_SUFFIX = ".pre-multistream.bak"

    def _ensure_data_dir(self) -> Path:
        """优先使用宿主统一持久化目录，回退到插件目录下 data/。"""
        try:
            data_dir = Path(self.ctx.paths.data_dir)
        except Exception:  # noqa: BLE001
            data_dir = Path(__file__).parent / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir

    def _ensure_data_dir_file(self) -> Optional[Path]:
        """惰性初始化数据目录（热重载路径不走 on_load，不能只在那里初始化）。"""
        if self._data_file is None:
            self._data_file = self._ensure_data_dir()
        return self._data_file

    def _load_json(self, filename: str) -> Dict[str, Any]:
        data_dir = self._ensure_data_dir_file()
        if data_dir is None:
            return {}
        path = data_dir / filename
        try:
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
            # 迁移：旧版单文件 state.json → bindings.json
            if filename == self._BINDINGS_FILE:
                legacy = data_dir / self._LEGACY_FILE
                if legacy.exists():
                    data = json.loads(legacy.read_text(encoding="utf-8"))
                    self._write_json(self._BINDINGS_FILE, data)
                    return data
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            # 审计第 18 条：只有「内容损坏」（JSON 解析失败 / 编码错误）才留证改名。
            # 瞬时 IO 故障（PermissionError / 杀软扫描 / 磁盘抖动）绝不能碰文件——
            # 否则会把一个完好的文件误改成 .corrupt，把瞬时故障升级成数据破坏。
            logger.warning("[MaiKnock] 读取 %s 失败（内容损坏）：%s", filename, exc)
            self._quarantine_corrupt(path)
        except Exception as exc:  # noqa: BLE001
            # 瞬时 IO 错误：只记 warning，绝不碰文件（第 18 条）。
            logger.warning("[MaiKnock] 读取 %s 失败（IO 错误，保留原文件）：%s", filename, exc)
        return {}

    def _quarantine_corrupt(self, path: Path) -> None:
        """把内容损坏的状态文件另存 .corrupt 留证（文件名带时间戳，避免覆盖上次证据）。"""
        try:
            if path.exists():
                corrupt = path.with_name(f"{path.name}.{int(time.time())}.corrupt")
                path.replace(corrupt)
                logger.warning("[MaiKnock] 已把损坏文件留证：%s", corrupt)
        except Exception:  # noqa: BLE001
            pass

    def _write_json(self, filename: str, data: Dict[str, Any]) -> bool:
        """原子写：先写 tmp 再 os.replace，避免并发/崩溃损坏。"""
        try:
            data_dir = self._ensure_data_dir_file()
            if data_dir is None:
                return False
            path = data_dir / filename
            # 审计二次核实（第 17 条）：tmp 名必须加 PID，否则多 bot 多 Runner 进程
            # 写同一个固定 tmp 名会互相截断，导致 os.replace 搬上半截内容 → 文件损坏。
            tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, path)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("[MaiKnock] 写入 %s 失败：%s", filename, exc)
            return False

    # 兼容旧调用名：绑定信息现在走 bindings.json
    def _load_state(self) -> Dict[str, Any]:
        return self._load_json(self._BINDINGS_FILE)

    def _save_state(self, state: Dict[str, Any]) -> bool:
        return self._write_json(self._BINDINGS_FILE, state)

    # ---- 虚构时间线：状态读写（每个 Bot 一份固定时间线，2026-12-04）----

    # 每个 Bot 一份时间线的固定键：该 Bot 的所有聊天流（全部私聊、全部群聊
    # 房间）都读写这一份。每个 Bot 是独立进程 + 独立数据目录 ⇒ 固定键天然
    # 按 Bot 隔离，不需要也不允许把锚点挂在「我的角色」/会话上。
    _SELF_TIMELINE_KEY = "self"

    def _timeline_key(self, session_id: str) -> str:
        """时间线状态键：**固定为 self**，与会话 /「我的角色」彻底解耦。

        2026-12-04 用户拍板：每个 Bot 一条独立剧情时间线，影响它自己的
        全部聊天流；锚点绝不能挂在「我的角色」会话上（否则换个人私聊就
        读错时间线、跨 Bot 操作互相抵消）。

        - 每个 Bot 独立进程 + 独立数据目录 ⇒ ``tl_self.json`` 就是这个 Bot
          的唯一时间线，天然不与别的 Bot 串。
        - 私聊 / 群聊 / 不同房间不再各存一份：同一 Bot 内全部共用这一份。
        - 跨 Bot 时光机：命令投递给目标 Bot，由对方进程改自己的
          ``tl_self.json``、自己开口；本进程不再代写别人的时间线。
        - session_id 保留在签名里只为兼容旧调用点，函数体完全忽略它。
        """
        return self._SELF_TIMELINE_KEY

    def _abandon_legacy_timeline(self) -> None:
        """一次性把旧的全局 timeline.json 改名弃用（进程内只做一次）。

        旧文件是「所有聊天流共用一份」时代的产物，里面装的多半是最后一次
        拨的时间（比如 2026-11-27 那条 +12h 残留）——按流隔离后它不属于
        任何流，读它等于把旧污染复活 ⇒ 改名留档、**永不迁移**。
        """
        if getattr(self, "_legacy_timeline_done", False):
            return
        self._legacy_timeline_done = True
        try:
            data_dir = self._ensure_data_dir_file()
            if data_dir is None:
                return
            legacy = data_dir / self._TIMELINE_FILE
            if legacy.exists():
                backup = legacy.with_name(legacy.name + self._TIMELINE_LEGACY_SUFFIX)
                os.replace(legacy, backup)
                logger.info(
                    "[MaiKnock] 旧全局时间线已弃用改名（按流隔离升级，不迁移）：%s -> %s",
                    legacy.name, backup.name,
                )
        except Exception as exc:  # noqa: BLE001
            # 改名失败只影响「旧文件还留在原地」——按流读写不会碰它，无害
            logger.warning("[MaiKnock] 弃用旧全局时间线失败（不影响按流时间线）：%r", exc)

    def _timeline_path_for(self, session_id: str) -> Optional[Path]:
        """某个聊天流的时间线状态文件路径；空标识返回 None。"""
        self._abandon_legacy_timeline()
        key = self._timeline_key(session_id)
        if not key:
            return None
        data_dir = self._ensure_data_dir_file()
        if data_dir is None:
            return None
        return data_dir / self._TIMELINE_DIR / f"tl_{key}.json"

    def _timeline_read(self, path: Path) -> Dict[str, Any]:
        """读时间线 JSON（损坏留证、瞬时 IO 错误保文件——与 _load_json 同纪律）。"""
        try:
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.warning("[MaiKnock] 时间线状态损坏，已留证：%s：%s", path.name, exc)
            self._quarantine_corrupt(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 时间线状态读取失败（IO 错误，保留原文件）：%s", exc)
        return {}

    def _timeline_write(self, path: Path, data: Dict[str, Any]) -> bool:
        """原子写时间线 JSON（tmp 带 PID + os.replace，与 _write_json 同纪律）。"""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, path)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("[MaiKnock] 时间线状态写入失败：%s：%r", path.name, exc)
            return False

    # ---- 按 Bot 的剧情时间档案（2026-12-04）----
    # WebUI 要在「加人校验」「剧情时间线对齐」里比较每个 Bot 的剧情时间。
    # 宿主 Hook 只给 session 不给 bot 身份 ⇒ 这里单独存一份**按 bot_id**的
    # 快照；时光机操作时由 service 层顺手写进来。它不参与 relabel（Bot 说话
    # 仍读会话时间线），只作为 WebUI 校验/对齐的可见状态。
    _BOT_TIMELINES_FILE = "bot_timelines.json"

    def _load_bot_timelines(self) -> Dict[str, Any]:
        data_dir = self._ensure_data_dir_file()
        if data_dir is None:
            return {}
        raw = self._load_json(self._BOT_TIMELINES_FILE)
        return raw if isinstance(raw, dict) else {}

    def _save_bot_timeline(self, bot_id: str, story_ts: float, state: Any = None) -> bool:
        """记一个 Bot 的当前剧情时间（epoch 秒）；供 WebUI 比对/对齐。"""
        bid = str(bot_id or "").strip()
        if not bid:
            return False
        all_data = self._load_bot_timelines()
        entry: Dict[str, Any] = {
            "story_ts": float(story_ts or 0.0),
            "updated_at": time.time(),
        }
        if state is not None:
            try:
                entry["offset_sec"] = float(getattr(state, "offset_sec", 0.0) or 0.0)
                entry["mode"] = str(getattr(state, "mode", "") or "")
                entry["boundary_ts"] = getattr(state, "boundary_ts", None)
                entry["hidden_until_ts"] = getattr(state, "hidden_until_ts", None)
                entry["narrative"] = str(getattr(state, "narrative", "") or "")
            except Exception:  # noqa: BLE001
                pass
        if all_data.get(bid) == entry:
            return True
        all_data[bid] = entry
        return self._write_json(self._BOT_TIMELINES_FILE, all_data)

    def _current_timeline_offset(self) -> float:
        """兼容旧同步调用的本地 offset；锁时钟读取走异步适配器。"""
        try:
            state = self._load_timeline("")
            if state is None:
                return 0.0
            return float(getattr(state, "offset_sec", 0.0) or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0

    async def _effective_timeline_offset(self, bot_id: str = "") -> float:
        """读共享剧情时钟；没有锁记录时保持旧 tl_self offset。"""
        bid = str(bot_id or getattr(self, "_chatroom_bot_id", "") or "")
        ledger = getattr(self, "_chatroom_ledger", None)
        if bid and ledger is not None:
            try:
                row = await ledger.run(ledger.get_timeline_clock, bid)
                if row and tl is not None:
                    return float(tl.ClockState.from_dict(row).effective_offset(time.time()))
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][时间锁] 读共享时钟失败（Bot=%s）：%r", bid[:12], exc)
        return self._current_timeline_offset()

    async def _effective_timeline_state(self, state: Any, real_now: Optional[float] = None):
        """把共享锁时钟投影到既有 TimelineState 视图，不改窗口字段或剧情设定。

        （2026-12-27 窗口退役后窗口字段正常已清空；本函数只改 mode / offset_sec。）
        """
        if state is None or tl is None:
            return state, False
        now = float(real_now if real_now is not None else time.time())
        bid = str(getattr(self, "_chatroom_bot_id", "") or "")
        ledger = getattr(self, "_chatroom_ledger", None)
        if not bid or ledger is None:
            return state, False
        try:
            row = await ledger.run(ledger.get_timeline_clock, bid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][时间锁] 读共享时钟失败（Bot=%s）：%r", bid[:12], exc)
            return state, False
        if not row:
            return state, False
        clock = tl.ClockState.from_dict(row)
        effective = float(clock.effective_offset(now))
        mode = str(getattr(state, "mode", "") or tl.MODE_OFF)
        if clock.locked and mode == tl.MODE_OFF:
            mode = tl.MODE_BACK if effective < 0 else tl.MODE_FORWARD
        return dataclass_replace(state, mode=mode, offset_sec=effective), bool(clock.locked)

    def _load_timeline(self, session_id: str = ""):
        """读**某个聊天流**的时间线状态。

        - 该流没设过 ⇒ 默认态（mode=off，等价「未启用」）；
        - timeline.py 模块不可用 ⇒ None（时间线整体降级，不影响插件其余功能）。
        ⚠️ 不再读旧全局文件——隔离的本意就是「别的流拨的时间与我无关」。
        """
        if tl is None:
            return None
        path = self._timeline_path_for(session_id)
        if path is None:
            return tl.TimelineState()
        try:
            return tl.TimelineState.from_dict(self._timeline_read(path))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 时间线状态读取失败，按未启用处理：%r", exc)
            return None

    def _save_timeline(self, state: Any, session_id: str = "") -> bool:
        """把状态写进**某个聊天流**的账本；流标识缺失 ⇒ 拒绝写（防串流）。"""
        if tl is None or state is None:
            return False
        path = self._timeline_path_for(session_id)
        if path is None:
            logger.error("[MaiKnock] 时间线写入被拒绝：聊天流标识为空（防串流）")
            return False
        return self._timeline_write(path, state.to_dict())

    def prune_runtime_sessions(self, session_ids) -> int:
        """清掉 runtime_state.json 里按会话记的键（删房间/删角色时防孤儿数据）。

        主动开口的冷却状态按「会话 id」记在 proactive_state.last_trigger /
        last_trigger_manual 两个字典里；宿主会话删掉后这些键就是死数据
        （2026-11-30 用户指出，实测文件里确有已删房间的残留键）。
        只动这两个字典，全局计数（proactive_stats / daily_count）不碰。
        返回清掉的键数；没有要清的就**不写盘**。
        """
        ids = {str(s or "").strip() for s in (session_ids or [])}
        ids.discard("")
        if not ids:
            return 0
        runtime = self._load_json(self._RUNTIME_FILE)
        state = runtime.get("proactive_state")
        if not isinstance(state, dict):
            return 0
        removed = 0
        for field in ("last_trigger", "last_trigger_manual"):
            bucket = state.get(field)
            if not isinstance(bucket, dict):
                continue
            for key in list(bucket.keys()):
                if str(key) in ids:
                    bucket.pop(key, None)
                    removed += 1
        if removed:
            self._write_json(self._RUNTIME_FILE, runtime)
            logger.info("[MaiKnock] 已清理 runtime_state 中 %d 个已删会话的冷却键", removed)
        return removed

    async def _send_text(self, text: str, stream_id: str) -> bool:
        """插件出站消息的**统一出口**。

        ★ 现行口径（2026-12-09 用户拍板）：**不再做绝对日期脱敏**——
        ``timeline.sanitize_output`` 恒等返回原文（用户：脱敏让 Bot 呆板机械，
        历史消息时间标签早已 relabel 成剧情时间，应自然说出回退后的时间）。
        本函数仍是插件出站统一出口（便于集中投递/日志），但不再改正文。

        历史（P9，2026-12-09 前）：曾要求回退生效期间插件出站消息里的绝对日期
        一律不出现，以免麦麦从诊断消息读出真实日期穿帮；因此统一走本出口。
        """
        # 按流取状态（2026-11-30 隔离）；sanitize_output 现行恒等，保留调用点兼容
        state = self._load_timeline(stream_id)
        payload = text
        if tl is not None and state is not None:
            payload = tl.sanitize_output(state, text)
        try:
            return bool(await self.ctx.send.text(payload, stream_id))
        except Exception as exc:  # noqa: BLE001
            logger.error("[MaiKnock] 消息发送失败：%s", exc)
            return False

    async def _ensure_reply_target(self, stream_id: str, text: str) -> bool:
        """往宿主这条流的历史里追加一条**可回复**的用户消息（当 Planner 的 reply_target）。

        ★ 2026-12-09（用户实机反馈）：**第一幕就用「注入旁白」时麦麦一声不吭**
        （旁白那一幕账本里有、她就是没接话）。根因链条：

        1. 剧情提示词走「插件主动聊天任务」触发（`maisaka.proactive.trigger`）；
        2. 宿主 Planner 需要一个 **reply_target** = 这条流历史里最后一条
           **收到的**非通知消息（`maisaka/reasoning_engine.py:733`）；
        3. 插件投的「（剧情时间已更新）」种子是**出站**消息（`ctx.send.text`）
           ⇒ 宿主 `_chat_history` 里**根本没有它**（出站消息只进平台，不进历史）；
        4. ⇒ **第一幕**（会话里还没有任何收到的用户消息）就找不到 reply_target
           ⇒ Planner 直接失败「没有可回复的真实消息」⇒ 沉默。
           （第二幕往后正常，是因为上一条用户消息垫底当 target。）

        修法：用宿主官方能力 `maisaka.context.append`（`replyable=True`）往这条流
        的历史里追加一条**可回复**的用户消息 —— 它**只追加历史、不触发入站回复**
        （不会让麦麦多回一句），但让 Planner 有落点。
        ⚠️ 失败不抛：只是回退到旧行为（沉默），不能把整个流程带崩。
        """
        if not stream_id:
            return False
        try:
            user_info = await self._reply_target_user_info(stream_id)
            result = await self.ctx.call_capability(
                "maisaka.context.append",
                timeout_ms=15000,
                stream_id=str(stream_id),
                segments=[{"type": "text", "data": str(text or "")}],
                visible_text=str(text or ""),
                message_id="mk_reply_target_%d" % int(time.time() * 1000),
                user_info=user_info,
                source_kind="plugin:maiknock.webui_companion",
                replyable=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[MaiKnock] 追加可回复上下文失败（stream=%s）：%r",
                str(stream_id)[:12], exc,
            )
            return False
        ok = bool(isinstance(result, dict) and result.get("success"))
        if not ok:
            logger.warning(
                "[MaiKnock] 追加可回复上下文被拒（stream=%s）：%s",
                str(stream_id)[:12],
                (result.get("error") if isinstance(result, dict) else repr(result)),
            )
        return ok

    async def _reply_target_user_info(self, stream_id: str = "") -> Dict[str, Any]:
        """reply_target 用的「我方角色」身份（宿主要求 user_id / user_nickname 都非空）。

        ★ 2026-12-09（实机抓包后修正）：**必须按这条流反推角色**，
        不能拿「最近使用的角色」凑数 —— 那玩意儿是「上次在窗口里操作过的角色」，
        用注入旁白时可能停在别的角色上。
        实测：天天那条流被署成「井野」⇒ planner 里渲染成 user="井野"，
        麦麦的回复也跟着署「回复了井野的消息」⇒ 认错人。

        私聊的 session_id = md5(f"{platform}_{account}_private")（chatroom/identity.py）
        ⇒ 拿每个「我的角色」的账号反算一遍，谁对上就是谁。
        对不上（群聊流 / 角色已被删）⇒ 退回「最近使用的角色」，再不行给中性身份。
        """
        try:
            members = await self._chatroom_member_map()
        except Exception:  # noqa: BLE001
            members = {}
        members = members or {}
        sid = str(stream_id or "")
        if sid and mk_chatroom is not None:
            for member in members.values():
                if str(member.get("kind") or "") != "user_role":
                    continue
                account = str(member.get("account") or "").strip()
                if not account:
                    continue
                platform = str(member.get("platform") or "webui")
                try:
                    if mk_chatroom.session_id_for_private(account, platform) != sid:
                        continue
                except Exception:  # noqa: BLE001
                    continue
                return {
                    "user_id": account,
                    "user_nickname": str(member.get("display_name") or "") or account,
                    "platform": platform,
                }
        svc = self._svc()
        role_id = str(getattr(svc, "_last_used_role", "") or "") if svc is not None else ""
        member = members.get(role_id) or {}
        return {
            "user_id": str(member.get("account") or "") or "user.maiknock",
            "user_nickname": str(member.get("display_name") or "") or "对方",
            "platform": str(member.get("platform") or "webui"),
        }

    # ---- 命令入口（仿绘卷 /dr：单一入口 + 子命令分发） ----
    # B-7：命令前缀固定（pattern 由 @Command 静态声明，无法跟随配置动态生成，
    # 故不提供可改前缀的配置项，避免「改了不生效」的误导）。

    # 2026-12-03 用户定案：用户手敲的 /mk 命令行入口整体取消，避免误操作。
    # 剧情时间的改动改由聊天室「时光机」完成。
    #
    # 2026-12-04 恢复跨 Bot 指挥：时光机把内部命令 /mktl 投递给目标 Bot，
    # 由目标 Bot 自己的插件执行（改自己的时间线、自己开口）。
    # /mktl 是时光机专用内部通道，不出现在任何用户可见帮助里；
    # /mk 依旧没有注册，用户手敲 /mk 仍是普通聊天消息。
    @Command(
        "mktl",
        description="麦麦聊天室内部通道：时光机跨 Bot 指挥（用户无需手敲）",
        pattern=r"^/mktl\b",
    )
    async def handle_mktl(self, **kwargs: Any):
        # 复用 handle_mk 的整套执行/静默回执逻辑，只把内部前缀归一成 /mk
        text = str(kwargs.get("text") or "").strip()
        if text.startswith("/mktl"):
            kwargs["text"] = "/mk" + text[len("/mktl"):]
        return await self.handle_mk(**kwargs)

    async def handle_mk(self, **kwargs: Any):
        # M2：命令入口兜底启动扫描循环（热重载不走 on_load，用户可能直接敲命令不配配置）
        self._ensure_scan_loop()
        text = str(kwargs.get("text") or "").strip()
        stream_id = str(kwargs.get("stream_id") or "")
        platform = str(kwargs.get("platform") or "")
        user_id = str(kwargs.get("user_id") or "")

        # B-6：归一化 @机器人 前缀（如「@麦麦 查看时间」），取命令起始部分
        idx = text.find("/mk")
        if idx > 0:
            text = text[idx:]

        parts = text.split(maxsplit=2)  # [命令前缀, 子命令, 其余]
        sub = parts[1].lower() if len(parts) >= 2 else ""
        rest = parts[2].strip() if len(parts) >= 3 else ""
        # ★ 2026-12-07「设定卡只活一幕」：时光机内部命令可带**所属幕 id**
        #   （``/mktl@<幕id> set …``）⇒ 接收侧把设定卡绑在这一幕上，翻篇即失效。
        #   老格式（``/mktl set …``）照旧能收：没带幕 id ⇒ 设定卡按「已过期」处理。
        _head = parts[0] if parts else ""
        segment_id = _head[4:] if _head.startswith("/mk@") else ""

        # ★ 2026-12-05 P0-3「回到此处」跨 Bot 静默回退（内部通道 /mktl sback <epoch>）。
        #   直接调 apply_timeline_silent_back —— 只改时间线 + 清剧情设定，
        #   **不投种子、不触发开口、无回执**，与本进程直调完全同构。
        #   ⚠️ 必须在这里**提前 return**：不走下面的回执/投递逻辑，命令本体被拦截
        #   不进聊天管线（否则「回到此处」会变成麦麦开口说话）。
        if sub == "sback":
            # ★ 2026-12-13：跨进程 /mktl 只做隐藏区间/记忆抹除，共享时钟由
            #   service 层用同一个 now 一次写。不让对方线程拿自己的 now 覆盖
            #   校准（否则两只 offset 差几秒 ⇒ 一致性校验误锁窗口）。
            return await self._cmd_sback(rest, stream_id, skip_clock_write=True)

        if sub == "hi":
            reply = await self._cmd_hi(rest, stream_id, user_id, segment_id)
        elif sub in ("now", "add", "back", "set"):
            # ★ 2026-12-13：跨进程 /mktl 时间命令只改本 Bot 的 tl_self、
            #   共享时钟由发起侧当前线程一次校准（同 sback），杜绝各进程
            #   用各自 now 写共享表造成的秒级误差。
            reply = await self._cmd_timeline(
                sub, rest, stream_id, user_id, segment_id=segment_id,
                skip_clock_write=True,
            )
        else:
            reply = (
                "麦麦聊天室命令：\n"
                "/mk now —— 看麦麦理解中的剧情时间\n"
                "/mk add 3d 这三天我们去了海边 —— 剧情时间推进 3 天（建议附带剧情提示）\n"
                "/mk back 10h 夜深之后 —— 剧情时间回到 10 小时前（建议附带剧情提示）\n"
                "/mk set 09:00 此时你只觉得 —— 直接指定剧情时间（建议附带剧情提示）\n"
                "/mk hi 马上过来给我讲讲今天的事 —— 让麦麦立刻主动开口（hi 后面直接写想让她做的事）"
            )

        # ⚠️ 时光机群发的命令（旁白身份 g1_narrator）：命令**照常执行**
        #    （上面 _cmd_hi/_cmd_timeline 已经跑完了），但**不投递回执**——
        #    否则「【MaiKnock】回退 2160 小时完成」那种回执会顶着 Bot 名片
        #    进聊天室时间线，盖掉正常剧情台词（2026-11-27 用户拍板）。
        #    用户在私聊手敲命令仍是普通 user_id ⇒ 回执照常，习惯不变。
        # ⚠️ 群聊旁白按房间独立账号（g1_narrator_room_<房间id>）⇒ 用前缀识别，
        #    精确等于会漏判，回执会顶着 Bot 名片进聊天流（踩过）。
        from_chatroom_narrator = str(user_id or "").startswith("g1_narrator")

        # 回复统一带【MaiKnock】前缀（审计 13:24 第 15 条加固）：回读排除规则
        # 「startswith('【MaiKnock')」因此对所有插件回复完备——否则回读窗口内
        # 敲 now/add/back/set/hi 会被误判成麦麦开口
        if not reply.startswith("【MaiKnock"):
            reply = f"【MaiKnock】{reply}"

        if from_chatroom_narrator:
            logger.info("[MaiKnock] 时光机 mk 命令已执行，静默回执：%s", text[:60])
            return True, "", True

        # ⚠️ 2026-11-27 用户拍板：add/back/set/hi **成功时不投递回执**——
        #    那种「【MaiKnock】推进 1.00 小时完成…」顶着 Bot 名片进聊天流，
        #    既干扰剧情台词又和「在群里查时间」的口径冲突。
        #    now 是纯查询，结果必须回显（用户靠它看当前剧情时间）。
        #    参数错误/失败仍回显（否则用户不知道自己敲错了）。
        # 成功回执的特征：_cmd_timeline 的「…完成。」/_cmd_hi 的「触发成功！」；
        # 参数错误/失败（「用法：…」「无法解析…」「失败：…」）仍回显给用户。
        _success_reply = (
            reply.startswith("【MaiKnock】")
            and ("完成。" in reply or "触发成功！" in reply)
            and "失败" not in reply
        )
        _quiet_on_success = sub in ("add", "back", "set", "hi") and _success_reply
        if _quiet_on_success:
            logger.info("[MaiKnock] %s 命令已执行，静默回执：%s", sub, text[:60])
            return True, "", True

        # B-4：回复经 ctx.send.text 系统直发（不过 LLM），命令本身拦截不进聊天管线
        # 走 _send_text 统一出口（历史 P9 脱敏已于 2026-12-09 停用，现仅统一投递）
        delivered = False
        if stream_id:
            delivered = await self._send_text(reply, stream_id)
        if not delivered:
            logger.warning("[MaiKnock] 回复未能投递（stream_id=%s），内容仅记日志：%s", stream_id, reply)

        return True, reply, True

    # ---- 时光机直调入口（2026-12-03：取代命令行）----
    async def apply_timeline_direct(
        self,
        sub: str,
        rest: str,
        stream_id: str,
        user_id_hint: str = "g1_narrator",
        hide_boundary: float = -1.0,
        segment_id: str = "",
        skip_clock_write: bool = False,
    ) -> str:
        """聊天室时光机直接改剧情时间/触发开口——不经过宿主命令分发。

        与已删除的命令行 ``handle_mk`` 走同一套底层逻辑（``_cmd_timeline`` /
        ``_cmd_hi``），所以时间线状态、按流隔离、种子消息、剧情提示词开口
        的行为完全不变；区别只是入口不再是一条人人可敲的命令。

        - sub: "set" / "back" / "hi"（时光机会先把前进换算成 set）
        - rest: 子命令参数（时刻/幅度 + 剧情提示词）
        - stream_id: 目标聊天流的 session_id（群聊虚拟群 / 私聊线程）
        - hide_boundary: 幕判据隐藏左界（2026-12-04）——``>0`` 被扫幕边界 B、
          ``==0`` 无被扫幕只拨表针、``<0`` 未传走老口径兜底。
        """
        self._ensure_scan_loop()
        action = str(sub or "").strip().lower()
        if action == "hi":
            # 2026-12-03：hi 与 add/back/set **同等对待**——唯一区别是「不指定剧情时间」
            # （offset_sec / hidden 区间保持原样，声明不变），剧情提示词照样写进
            # timeline.narrative，由 planner/replier 钩子每轮带魔数前缀注入。
            # 否则 hi 路径的剧情只活在主动开口 intent 的「话头：」里，模型会把它
            # 当成「用户刚说的话」⇒ 第二人称「你决定去…」被当成旁白/第三人发言，
            # Bot 就对着旁白征求意见（用户 18:26 实测）。
            # ★ 2026-12-07：写设定卡统一收进 ``_cmd_hi`` —— 以前只有这条路写，
            #   跨 Bot 的 ``/mktl hi`` 命令**根本没写**（剧情白扔了）。
            return await self._cmd_hi(
                rest or "", stream_id, user_id_hint, segment_id
            )
        if action in ("now", "add", "back", "set"):
            return await self._cmd_timeline(
                action, rest or "", stream_id, user_id_hint, hide_boundary, segment_id,
                skip_clock_write=skip_clock_write,
            )
        logger.warning("[MaiKnock] 时光机直调收到未知动作：%s", action)
        return ""

    # ---- 「回到此处」秘密接通时光机（2026-12-03）----
    async def _cmd_sback(
        self, rest: str, stream_id: str, skip_clock_write: bool = False
    ) -> tuple:
        """「回到此处」跨 Bot 静默回退的**接收侧**（内部通道，用户手敲不出来）。

        ``rest`` = 截断点那一幕 ``created_at`` 的 epoch。语义与本进程直调
        ``apply_timeline_silent_back`` 完全一致：只改时间线 + 清剧情设定，
        **不投种子、不触发开口、无回执**。
        ``skip_clock_write=True``（2026-12-13，/mktl 跨进程默认）：共享时钟
        由发起侧当前线程一次校准；这里只改本地 tl_self，绝不回写共享表。

        ⚠️ 任何失败都只记日志、不抛：静默通道没有回执可回，抛出去只会被宿主
        翻译成「插件 API 执行失败」噪音，反而盖掉真正的剧情时间问题。
        """
        raw = str(rest or "").strip()
        parts = raw.split()
        try:
            target = float(parts[0]) if parts else 0.0
            target_story_ts = float(parts[1]) if len(parts) > 1 else None
        except (TypeError, ValueError):
            logger.warning("[MaiKnock] sback 参数无效（应为 epoch [story_epoch]）：%r", rest)
            return True, "", True
        try:
            if target_story_ts is None:
                result = await self.apply_timeline_silent_back(
                    target, stream_id, skip_clock_write=skip_clock_write
                )
            else:
                result = await self.apply_timeline_silent_back(
                    target, stream_id, target_story_ts=target_story_ts,
                    skip_clock_write=skip_clock_write,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] sback 静默回退异常：%r", exc)
            return True, "", True
        logger.info("[MaiKnock] sback 跨 Bot 静默回退完成：%s", result)
        return True, "", True

    async def apply_timeline_silent_back(
        self, target_ts: float, stream_id: str,
        target_story_ts: Optional[float] = None,
        skip_clock_write: bool = False,
    ) -> Dict[str, Any]:
        """按目标幕的发言时间把剧情时间线拨回去——用户只看见「回到此处」。

        与时光机 ``back`` 走同一个 ``tl.plan_backward``，但**只改时间线状态**：
        - 不投种子消息、不触发主动开口 ⇒ Bot 不会"说"出自己被回退了；
        - 无命令回显 ⇒ 用户侧只看到「回到此处」的账本灰显，不暴露时光机。

        ★ 现行口径（2026-12-27 国强拍板：失忆窗口 / 失忆声明退役）：
          ``tl.plan_backward`` 只改 mode / offset_sec 并清空旧窗口字段，**不再**生成
          隐藏区间或失忆声明；回退点之后的内容由本函数后续步骤真删——
          清宿主内存上下文（/clear）→ 删宿主聊天记录（本次区间 (target, until]）→
          全流深清记忆（``_deep_forget_memory_after`` → ``memory_forget.run_deep``）。
          旧说法「隐藏区间、失忆声明、多次回退并集扩展一致」均为 2026-12-27 前历史。

        ★ 2026-12-05：「剧情设定」也是**幕的一部分**，「抹除记忆」的业务语义就是
        「干掉幕里所有内容」⇒ 这里**必须一并清掉 ``narrative``**（与时光机 back
        走 ``_cmd_timeline`` → ``_apply`` → ``apply_narrative(state, "")`` 清空的
        口径完全一致）。此前本函数刻意保留 narrative，已按需求文档 §4.7 修正。
        ⚠️ 仍是**清空**（回到「让麦麦自由发挥」），不做「回退到那一幕当时的历史
        版本」——需求明确不要那种复杂度。

        ``target_ts`` = 目标幕 ``created_at`` 的真实 epoch，同时作为本次回退清理
        区间的左界（旧称隐藏区间左界；仅用于删宿主记录/深清，不写入窗口字段）；
        ``target_story_ts``（可选）= 目标幕创建时保存的剧情时刻。
        有剧情时刻参数时，按「当前剧情时刻 - 目标剧情时刻」计算回退幅度，
        避免锁定期间把当前有效偏移倒套到旧消息。旧调用方不传时保持原来的换算。
        """
        if tl is None:
            return {"ok": False, "reason": "时间线模块未就绪"}
        try:
            target = float(target_ts)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "发言时间无效"}
        if target <= 0:
            return {"ok": False, "reason": "发言时间缺失"}
        now = time.time()
        state = self._load_timeline(stream_id) or tl.TimelineState()
        state, _clock_locked = await self._effective_timeline_state(state, now)
        current_story_ts = float(state.story_now(now))
        if target_story_ts is not None:
            try:
                target_story = float(target_story_ts)
            except (TypeError, ValueError):
                return {"ok": False, "reason": "目标幕剧情时间无效"}
            # plan_backward 要求负步长；同一秒内的截断至少回退 1 秒，维持旧约束。
            delta = max(1.0, current_story_ts - target_story)
        else:
            # 兼容旧内部调用：未提供冻结剧情时刻时沿用真实时间 + 当前偏移。
            delta = max(1.0, now - target)
        # 幕判据：本次回退左界 = 目标幕真实发言时刻（左开 ⇒ 那一幕本身留下，其后清理）。
        # 2026-12-27 窗口退役后 plan_backward 仅兼容接收 hide_boundary、不写窗口；
        # 该左界用于后续宿主记录真删与全流深清。
        new_state = tl.plan_backward(state, now, -delta, hide_boundary=target)
        # ★ 2026-12-05：「剧情设定」是幕的一部分 ⇒ 抹除必须一并清掉（§4.7）。
        #   与时光机 back 同一口径：apply_narrative(state, "") = 清空 narrative
        #   （空文本直接 replace，不触发「不许含绝对日期」断言，不会抛）。
        try:
            new_state = tl.apply_narrative(new_state, "")
        except Exception as exc:  # noqa: BLE001
            # 理论上空文本不会失败；真失败也不能让「回到此处」整体罢工，
            # 但**必须留痕**，否则「抹除没抹设定」会静默溜过去。
            logger.warning(
                "[MaiKnock] 「回到此处」清空剧情设定失败（流 %s）：%r",
                self._timeline_key(stream_id) or "（空）", exc,
            )
        # 与 _cmd_timeline 同款防溢出：先渲染成功再写盘
        if abs(float(new_state.offset_sec or 0.0)) > 100.0 * 365.25 * 86400.0:
            return {"ok": False, "reason": "时间偏移超出上限"}
        try:
            tl.describe_state(new_state, now)
        except (OverflowError, OSError, ValueError, struct.error) as exc:
            return {"ok": False, "reason": f"幅度超出可表示范围：{exc}"}
        if not self._save_timeline(new_state, stream_id):
            return {"ok": False, "reason": "时间线状态写入失败"}
        # ★ 2026-12-27（窗口退役）：不再写失忆窗口；账本里的窗口行一并删掉
        await self._sync_hidden_window_to_ledger(new_state)
        _ledger = getattr(self, "_chatroom_ledger", None)
        _bid = str(getattr(self, "_chatroom_bot_id", "") or "")
        # ★ 2026-12-28（方案 B）：记下回档守卫（边界 + 时刻），供本进程丢弃迟到回复后
        #   按需补清记忆；跨 Bot 的 /mktl sback 也在对方进程走这里 ⇒ 对方同样有守卫。
        try:
            _svc = self._svc()
            if _svc is not None and _bid:
                _svc._note_rollback_guard(_bid, target)
        except Exception:  # noqa: BLE001
            pass
        # ★ 2026-12-13：跨进程 sback 不回写共享时钟——时钟由发起侧当前线程
        #   用同一个 now 一次校准所有参与 Bot。对方进程只改自己的 tl_self，
        #   绝不拿它自己的 now 覆盖（实测覆盖后两只 offset 差 1.4s ⇒ 窗口误锁）。
        if not skip_clock_write and _ledger is not None and _bid:
            try:
                await _ledger.run(
                    _ledger.set_timeline_clock_time,
                    [_bid], float(new_state.story_now(now)), now,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[MaiKnock][时间锁] 同步回到此处时钟失败（Bot=%s 目标剧情=%s）：%r",
                    _bid[:12], float(new_state.story_now(now)), exc,
                )
        # ★ 2026-12-09：「忘记」在宿主聊天记录这一层也做成真的（区间内真删）
        # ★ 2026-12-27 修（国强口径：判据是剧情时间，不是「哪条流」）：只清
        #   **本次回退点之后**的区间 (target, now]——旧版拿落盘的累计并集窗口
        #   （左界被旧回退拉到 12-22）清扫全部流，把尔尔私聊 12-25/26 的记录也
        #   删了（实测事故）。本次区间之外的（更早的）记录一条不动。
        # ★ 2026-12-27（方案②）：先让宿主清内存上下文（发 /clear、等宿主落标记），
        #   再删宿主记录——标记消息落在待删区间里一起删掉，不留截断点。
        #   ⚠️ 方案②=临时绕路（issue #2692），非长期设计；改动前先读 chatroom/host_clear.py 模块头。
        _clear_rep = await self._clear_host_runtime_context(stream_id)
        _purge_until = now
        if isinstance(_clear_rep, dict) and _clear_rep.get("max_marker_ts"):
            try:
                _purge_until = max(_purge_until, float(_clear_rep["max_marker_ts"]) + 0.5)
            except (TypeError, ValueError):
                pass
        await self._host_chat_purge_after_save(
            new_state, boundary=target, until=_purge_until
        )
        # ★ 2026-12-27（国强拍板）：全流深清记忆（摘要 / 人物事实 / 画像快照 /
        #   长期记忆条目 / fact 账本），把回退点之后产生的一切真正删干净
        mem_report = await self._deep_forget_memory_after(target)
        logger.info(
            "[MaiKnock] 「回到此处」秘密回退（流 %s）：幅度 %.0fs 剧情现在=%s mode=%s",
            self._timeline_key(stream_id) or "（空）",
            delta, tl.format_story_ts(new_state, now), new_state.mode,
        )
        return {
            "ok": True,
            "delta_sec": round(delta, 3),
            "story_now": tl.format_story_ts(new_state, now),
            "mode": new_state.mode,
            "hidden_from": None,
            "hidden_until": None,
            "memory": mem_report,
        }

    async def _host_chat_purge_after_save(
        self, state: Any,
        boundary: Optional[float] = None, until: Optional[float] = None,
    ) -> None:
        """时间线落盘后，按**本次隐藏区间**真删宿主聊天记录（2026-12-09 拍板）。

        ★ 2026-12-27 修（国强口径：判据是剧情时间）：窗口必须用**本次操作**的
          ``boundary`` / ``until``（回退点之后的那一段）；拿不到就不删，绝不
          退回落盘的累计并集窗口（那会把回退点之前的内容也删掉）。

        ⚠️ 失败只记日志 —— 回退本身已经落盘，不能因为这层清理失败而回滚/报错。
        """
        try:
            svc = self._svc()
            if svc is None:
                return
            rep = await svc._host_chat_purge(
                state, boundary=boundary, until=until
            )
            if not isinstance(rep, dict):
                return
            if int(rep.get("deleted") or 0):
                logger.info(
                    "[MaiKnock] 已真删宿主聊天记录 %d 条（隐藏区间内，命中 %d 条）",
                    int(rep.get("deleted") or 0), int(rep.get("matched") or 0),
                )
            elif not rep.get("ok"):
                logger.warning(
                    "[MaiKnock] 宿主聊天记录清理未完成：%s", rep.get("reason") or "未知原因"
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 宿主聊天记录清理异常（不影响回退）：%r", exc)

    async def _sync_hidden_window_to_ledger(self, state: Any) -> None:
        """★ 2026-12-27（国强拍板）：窗口退役——回档清理后把账本里的失忆窗口行删掉。

        以前这里把本次回退窗口写进共享账本给 planner 遮蔽；现在回档会把内容
        真删干净（记忆库 + 宿主聊天记录 + 宿主内存上下文），不需要也不允许
        再挂一个失忆窗口/声明。失败只记日志，不影响回退本身。
        """
        try:
            ledger = getattr(self, "_chatroom_ledger", None)
            bid = str(getattr(self, "_chatroom_bot_id", "") or "")
            if ledger is None or not bid:
                return
            await ledger.run(ledger.clear_hidden_window, bid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][失忆窗口] 删共享窗口行失败（不影响回退）：%r", exc)

    async def _deep_forget_memory_after(self, boundary: float) -> Dict[str, Any]:
        """★ 2026-12-27：回档后把该 Bot 全流记忆按时间深清（摘要/人物事实/画像/长期记忆/事实账本）。"""
        try:
            b = float(boundary or 0.0)
        except (TypeError, ValueError):
            b = 0.0
        if b <= 0:
            return {"ok": False, "skipped": True, "reason": "缺回退点时间"}
        svc = self._svc()
        if svc is None or not hasattr(svc, "_silent_memory_delete"):
            return {"ok": False, "skipped": True, "reason": "聊天室服务不可用"}
        bid = str(getattr(self, "_chatroom_bot_id", "") or "")
        try:
            rep = await svc._silent_memory_delete("", b, bid)
            if isinstance(rep, dict):
                logger.info(
                    "[MaiKnock][回档深清] 记忆深清完成（Bot=%s）：段落命中 %s，已删 %s，画像/事实 %s",
                    bid[:12], rep.get("matched"), rep.get("deleted"),
                    ((rep.get("db") or {}).get("counts") or {}),
                )
            return rep if isinstance(rep, dict) else {"ok": bool(rep)}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][回档深清] 记忆深清异常（不影响回退）：%r", exc)
            return {"ok": False, "reason": f"记忆深清异常：{exc!r}"}

    async def _clear_host_runtime_context(self, stream_id: str) -> Dict[str, Any]:
        """★ 2026-12-27（方案②）：回档后让**宿主自己**清掉该会话的内存上下文（发 /clear）。

        ⚠️ 临时绕路，不是长期设计（issue #2692）：清上下文的实现全在
        service._clear_host_sessions_context + chatroom/host_clear.py；官方清上下文能力
        上线后替换它们、删 host_clear.py，本函数与调用方的 max_marker_ts 合并逻辑随之
        简化/删除。不要在这条链路上继续加功能（完整说明见 chatroom/host_clear.py 模块头）。

        旧版在插件进程里 ``from src.chat.heart_flow.heartflow_manager import ...``
        ——插件跑在独立 Runner 进程，拿到的是本进程的空单例，实测永远
        ``运行时存在=False``（2026-12-27 实机：删了 22:00 的对话，22:13 重发同样
        三句她仍回「刚才不是才说过吗」）。宿主官方唯一清理入口是 ``/clear`` 指令；
        这里改为走 maim 网关以角色账号发一条 /clear，由
        ``service._clear_host_sessions_context`` 负责：写 core.clear 白名单 +
        发 /clear + 等宿主落 ``maisaka_context_cleared`` 标记（= 真执行了）。

        返回报告里的 ``max_marker_ts`` 交给调用方延长宿主记录删除区间，
        使这条 /clear 标记消息也一起删掉。失败只记日志，绝不阻断回退。
        """
        sid = str(stream_id or "").strip()
        if not sid:
            return {"ok": False, "reason": "缺流标识"}
        try:
            svc = self._svc()
            bid = str(getattr(self, "_chatroom_bot_id", "") or "")
            if svc is None or not bid or not hasattr(svc, "_clear_host_sessions_context"):
                return {"ok": False, "reason": "聊天室服务或 Bot 标识不可用"}
            rep = await svc._clear_host_sessions_context(bid, [sid])
            if isinstance(rep, dict):
                _sessions = rep.get("sessions") or {}
                _sent_n = sum(1 for v in _sessions.values() if v.get("sent"))
                logger.info(
                    "[MaiKnock][回档] 清宿主内存上下文（/clear）：会话 %d 个，已发 /clear %d 个%s",
                    len(_sessions), _sent_n,
                    "（后台等宿主确认，不阻塞回档）" if rep.get("pending") else "",
                )
            return rep if isinstance(rep, dict) else {"ok": bool(rep)}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][回档] 清宿主内存上下文异常（不影响回退）：%r", exc)
            return {"ok": False, "reason": f"清内存上下文异常：{exc!r}"}

    async def _handle_voided_reply_dropped(self, **kwargs: Any) -> Dict[str, Any]:
        """★ 2026-12-28（方案 B）：Collector 丢弃迟到回复后的宿主侧清理（转发给 service）。

        参数由 Collector 回调传入：``message_id / segment_id / delivery_id / reason /
        room_id / text``；这里补上本进程 Bot 标识，转发到
        ``service._on_voided_reply_dropped``（删宿主 mai_messages 那一行 + 按回档
        边界补清记忆）。失败只记日志，绝不影响回读循环。
        """
        try:
            svc = self._svc()
            if svc is None or not hasattr(svc, "_on_voided_reply_dropped"):
                return {"ok": False, "reason": "聊天室服务不可用"}
            bid = str(getattr(self, "_chatroom_bot_id", "") or "")
            return await svc._on_voided_reply_dropped(bot_id=bid, **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][回档] 迟到回复清理异常（不影响回读）：%r", exc)
            return {"ok": False, "reason": f"迟到回复清理异常：{exc!r}"}

    def get_timeline_boundary(self, stream_id: str) -> float:
        """历史辅助：读该流**落盘**的隐藏区间左界（真实 epoch）；无则返回 0。

        ★ 2026-12-27 窗口退役后 ``plan_backward`` 会清空窗口字段 ⇒ 正常流程恒返回 0；
        现行回退边界由调用方按本次操作传入（见 apply_timeline_silent_back）。
        历史（2026-12-03）：曾用于时光机 back 的记忆清理/账本置灰，以落盘值对齐
        Bot 实际隐藏区间，避免故事时间被 add 推走后用「现在 − 本次幅度」错位。
        """
        state = self._load_timeline(stream_id)
        if state is None:
            return 0.0
        try:
            return float(getattr(state, "boundary_ts", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    async def _swept_boundary(self, new_story_ts: float, pre_offset: float) -> float:
        """接收侧按幕判据算本次回退左界 B（2026-12-04 灰到哪忘到哪）。

        `/mktl` 跨 Bot 指挥的指令不带「从哪一幕开始忘」⇒ 用共享账本自己算：
        参考时间（新剧情时刻）+ 各流幕的时间（天然量尺）都在手上，B 就是
        「被扫幕的 created_at − 1s」，不需要按天数凑。0 = 范围内没有幕
        （只拨表针，不清内容，也不挂失忆窗口/声明）。

        算不了（缺账本等）退回 -1，由 ``_op_purge_window`` 按真实回退量换算
        本次清理区间兜底（``plan_backward`` 仅兼容接收 hide_boundary，不再写窗口）。
        """
        try:
            svc = self._svc()
            bid = str(getattr(self, "_chatroom_bot_id", "") or "")
            if svc is None or not bid or float(new_story_ts or 0.0) <= 0:
                return -1.0
            value = await svc.swept_boundary_for_bot(
                bid, float(new_story_ts), float(pre_offset)
            )
            return float(value)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 接收侧按幕算 B 失败，退回老口径：%r", exc)
            return -1.0

    # ---- 子命令实现 ----

    # ---- N-1：消息过滤助手（麦麦找你静默判定的前置件）----
    # 命令消息（is_command=True）与通知（is_notify=True）都会入库，
    # get_recent 无法在服务端过滤——必须拉回后自行排除，
    # 否则每次敲命令都会把静默计时器归零，麦麦找你永远不触发（评审 C.1）。
    # 注意 SDK 封装 get_recent 默认 limit=10，必须显式给足。

    async def _get_real_user_messages(
        self, stream_id: str, limit: int = 50, hours: Optional[float] = None
    ) -> List[Dict[str, Any]]:
        """拉取最近消息，排除命令/通知/麦麦自己的消息，只留用户真实发言。

        评审 C.1（N-1）：命令消息会入库且 get_recent 无服务端过滤参数，
        不排除的话每次敲命令都会把麦麦找你静默计时器归零。
        注意：SDK 封装 get_recent 默认 limit=10（宿主默认 100），必须显式给足；
        返回值为裸 list，is_command/is_notify 在消息顶层。

        审计 A-2：SDK 封装（maibot_sdk/capabilities/message.py:20）只发 chat_id+limit，
        宿主侧 hours 恒取默认 24.0（data.py:509 → start_time = now - hours*3600）；
        而 find_messages 的时间过滤是 WHERE 条件、与 limit 相互独立
        （message_repository.py:140 start_time / :145 limit）⇒ limit 管条数不管时间跨度，
        用 limit 替代 hours 是无效的，24 小时外取不到。
        故需要跨天跨度时直连底层能力显式传 hours（manifest 已授权 message.get_recent）。
        """
        try:
            if hours is None:
                result = await self.ctx.message.get_recent(chat_id=stream_id, limit=limit)
            else:
                result = await self.ctx.call_capability(
                    "message.get_recent",
                    chat_id=stream_id,
                    limit=limit,
                    hours=float(hours),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] get_recent 失败（stream=%s）：%s", stream_id, exc)
            return []
        msgs = result if isinstance(result, list) else (
            result.get("messages", []) if isinstance(result, dict) else []
        )
        real = []
        for m in msgs:
            if m.get("is_command") or m.get("is_notify"):
                continue
            info = m.get("message_info") or {}
            uid = str((info.get("user_info") or {}).get("user_id") or "")
            acc = str(m.get("account_id") or "")
            # 麦麦自己的发言不算"用户说话"。
            # 2026-12-11 加固：uid/acc 任一为 self 都排除，与 privateguard.is_self_message 对齐
            # （WebUI 通道实测两者都可能记 self，只判 uid 有漏网前科）。
            if uid == "self" or acc == "self":
                continue
            # 2026-12-11 加固：旁白/群员代发等非真人身份不算"用户开过口"，
            # 否则空流里落了 g1_narrator*/peer.* 消息就会被误判成有真实发言。
            if uid.startswith("g1_narrator") or uid.startswith("peer."):
                continue
            real.append(m)
        return real



    # ---- 麦麦找你（手动路径）：时光机手动触发主动开口（M3 最小闭环）----
    # proactive.trigger 只是"提交任务"（enqueue_proactive_task），
    #       模型自决是否开口——必须后台轮询 get_recent 回读确认。
    # 主动任务会塌缩成一轮、后到覆盖先到（reasoning_engine.py:1148），
    #       用 per-stream 冷却 + pending 锁位防连环触发互相覆盖。

    _CONFIG_FAIL_ERROR_THRESHOLD = 3

    async def _plugin_config(self, fresh: bool = False) -> Dict[str, Any]:
        """取插件自身配置（整份 dict，带缓存，配置变更时失效）。

        ``fresh=True``（2026-12-23）：跳过内存缓存，强制重新读取（宿主每次直接读盘）。
        保存类接口（生图提示词/模型合并写入）必须用它 —— 若拿着本进程的旧缓存去做
        「读全量 → 改一项 → 写回」，会把别的进程刚保存的新值覆盖回旧值。

        ⚠️ 关键事实（15:30 实测发现，此前踩坑）：宿主 `config.get` 读的是
        **宿主全局主配置**（core.py:891-909 → _get_nested_config_value(global_config, key)），
        **不是插件配置**！查插件配置必须用 `config.get_plugin`（core.py:914-941）。
        此前所有 `ctx.config.get("proactive.xxx")` 都在读主配置 → 主配置里没有
        proactive 节 → 永远返回默认值 → 「用户在 WebUI 配置页改的值不生效」+
        「扫描循环 enabled 恒为 false 永不扫描」。

        注意 SDK 封装 `get_plugin()` 会显式传 plugin_name=None → 宿主
        `str(args.get("plugin_name", plugin_id))` = "None" → 找不到插件。故直连底层
        能力且**不传** plugin_name，让宿主回退到调用方 plugin_id。

        ⚠️ B-2（15:50 审计）：失败**绝不能写缓存**。宿主失败时返回
        `{"success": False, "value": None, "error": ...}`（core.py:939），
        而 SDK 因 `_CAPABILITY_RESULT_KEYS["config.get_plugin"] = "value"`
        （maibot_sdk/context.py:75）会把它规范化成 **None 且不抛异常**
        （context.py:320-323）——于是 except 分支根本不触发、插件拿到 None →
        若缓存成 {}，则「enabled 读回默认 false → 扫描永远不扫描」且**一条日志都没有**，
        症状与上面那个 bug 一模一样但更隐蔽；且空缓存要等下一次 on_config_update
        才被清 → **一次瞬时故障 = 配置读取永久失效**。
        故：失败一律**不写缓存**（保持 None，下次重试）+ 连续失败打 error。
        """
        # 2026-12-23：控制台数据唯一事实源 = 共享存储 maichat/maiknock_data/console.json
        # （所有 Bot 进程读写同一个文件）；宿主 config.get_plugin 只提供插件壳/默认值，
        # 然后被共享存储里的控制台字段覆盖。缓存签名 =（本地 config.toml 签名, 共享文件签名）。
        local_stamp = self._local_config_file_stamp()
        store_path = self._console_store_path()
        store_stamp = self._console_store_stamp(store_path)
        stamp = (local_stamp, store_stamp)
        if fresh:
            self._config_cache = None
            self._chatroom_cfg_cache = None
        if self._config_cache is not None:
            if stamp != self._config_cache_stamp:
                self._config_cache = None
                self._chatroom_cfg_cache = None
            else:
                return self._config_cache
        try:
            data = await self.ctx.call_capability("config.get_plugin")
        except Exception as exc:  # noqa: BLE001
            self._note_config_failure(f"能力调用异常：{exc!r}")
            return {}
        if data is None:
            self._note_config_failure("宿主返回空配置（能力调用失败，宿主未抛异常）")
            return {}
        value = data
        if isinstance(data, dict) and isinstance(data.get("value"), dict):
            value = data["value"]
        if not isinstance(value, dict):
            self._note_config_failure(f"配置内容类型异常：{type(value).__name__}")
            return {}
        value = self._console_merge_cfg(value, self._console_store_sections())
        self._config_cache = value
        self._config_cache_stamp = stamp
        self._chatroom_cfg_cache = (
            value.get("chatroom") if isinstance(value.get("chatroom"), dict) else {}
        )
        self._config_fail_count = 0
        self._validate_config_self(value)
        return self._config_cache

    def _local_config_file_stamp(self) -> Optional[Tuple[int, bytes]]:
        """本实例 config.toml 的内容指纹；读不到返回 None（此时不清缓存）。

        ★ 2026-12-26：改内容指纹（同长度改动也能立刻识别）。
        """
        return _file_content_stamp(Path(__file__).resolve().parent / "config.toml")

    def _validate_config_self(self, raw: Dict[str, Any]) -> None:
        """C-2（16:50 审计）：插件侧自校验配置。

        宿主读插件配置走 `_load_plugin_config_for_supervisor` → `tomlkit.load().unwrap()`
        （integration.py:2238-2239）→ **不跑 pydantic 校验**；宿主那份校验在
        `_apply_plugin_config` 里（runner_main.py:1063-1090 → `_normalize_plugin_config`），
        失败即 `meta.config_error` → **插件只加载配置管理、主逻辑不激活、插件侧零日志**
        （C-1 的完整证据链：runner_main.py:1759-1762 置 config_error 并打 warning →
        :1799 `if not meta.config_error:` 才调 on_load → supervisor.py:387-399 标 failed）。

        **本方法的价值定位（16:50 实测后的修正）**：宿主校验与插件校验用的是**同一个
        pydantic 模型**，且宿主先校验 → 宿主判非法时插件根本不会被激活，
        `on_load` 不执行、命令被 Runner 硬拦截（runner_main.py:2357-2359
        「插件配置错误，业务暂停」）⇒ **「宿主判非法而插件仍在跑」这个状态在设计上
        不存在**。所以本自校验**不是**为了补宿主的漏，而是：
        ① 把「哪个字段、什么原因」在**插件侧**也留一份带字段名的日志（宿主日志有，
           但插件侧零日志——排查时容易只盯一边）；
        ② 兜住「宿主归一化后合法、但原始 TOML 按插件模型解读非法」这类**解读差异**
           （宿主支持 `normalize_plugin_config` 钩子做归一化，两边对同一文件的
           解读可以不同）；
        ③ 给 `_ensure_scan_loop` 一道防线：配置自校验没过就不启动扫描循环。

        校验失败**不抛异常、不清缓存**：宿主此时已停用业务，插件侧报错即可；
        配置读取本身是成功的，缓存仍应保留（否则每次读都重试、刷日志）。

        ⚠️ F-08（0.2.3 测试报告 2026-11-24）：**最常见的失败路径上本方法不会被调用**——
        宿主判配置非法时插件只加载配置管理，on_load / on_config_update 都不执行，
        此时「插件侧零日志」是设计使然而非缺陷。本方法真正兜住的只有上面②的
        解读差异与正常运行期的配置变更；不要指望它在宿主判非法时留下插件侧日志。
        """
        try:
            MaiknockConfig(**raw)
        except ValidationError as exc:
            details = []
            for err in exc.errors():
                loc = ".".join(str(p) for p in err.get("loc", ())) or "(根)"
                details.append(f"{loc}：{err.get('msg', '')}")
            logger.error(
                "[MaiKnock] 插件配置自校验失败（%d 处）：%s —— "
                "请按上面的字段名修正 config.toml 或 WebUI 配置页"
                "（宿主侧同样会判定该插件「配置错误、仅加载配置管理」，主逻辑不激活）",
                len(details), "；".join(details),
            )
            self._config_invalid = True
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 配置自校验异常（不影响运行）：%r", exc)
            return
        self._config_invalid = False

    def _note_config_failure(self, detail: str) -> None:
        """记录一次配置读取失败（B-2）。

        失败**不写缓存**（_config_cache 保持 None）→ 下次调用会重试；
        连续失败达阈值打 error（避免「配置永久失效」无声无息）；首次失败打 warning 留痕。
        """
        self._config_fail_count += 1
        if self._config_fail_count == 1:
            logger.warning("[MaiKnock] 读取插件配置失败（将重试）：%s", detail)
        elif self._config_fail_count == self._CONFIG_FAIL_ERROR_THRESHOLD:
            logger.error(
                "[MaiKnock] 插件配置连续读取失败 %d 次，配置可能已永久失效：%s",
                self._config_fail_count, detail,
            )
        else:
            logger.warning(
                "[MaiKnock] 插件配置读取失败（第 %d 次）：%s", self._config_fail_count, detail
            )

    async def _cfg_value(self, key: str, default: Any = None) -> Any:
        """按点分键取插件配置值（如 proactive.enabled）。"""
        node: Any = await self._plugin_config()
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return default if node is None else node

    async def _cfg_int(self, key: str, default: int) -> int:
        """读插件配置值（点分键；读不到回默认值）。"""
        try:
            return int(await self._cfg_value(key, default))
        except Exception:  # noqa: BLE001
            return default

    async def _cfg_bool(self, key: str, default: bool) -> bool:
        """读布尔配置值（兼容字符串 "true"/"1"/"yes"/"on"）。"""
        try:
            value = await self._cfg_value(key, default)
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)
        except Exception:  # noqa: BLE001
            return default

    async def _cfg_str(self, key: str, default: str) -> str:
        """读字符串配置值。"""
        try:
            value = await self._cfg_value(key, default)
            return str(value) if value is not None else default
        except Exception:  # noqa: BLE001
            return default

    async def _do_proactive_trigger(
        self, target: str, intent: str, reason: str, cooldown_sec: int,
        exclude_texts: set, manual: bool = False
    ) -> tuple:
        """触发主动开口的公共链路：冷却检查 → trigger → 写锁位 → 回读。

        手动开口与 M2 扫描循环共用（审计 13:24 第 16 条：锁位权威数据落盘，防热重载清零；
        与手动开口共用同一组锁位防任务塌缩）。返回 (ok, msg)：
        ok=False 时 msg 是拒绝/失败原因，ok=True 时 msg 是「触发成功」反馈文本。

        manual=True（手动开口）与 manual=False（扫描自动）**分开计数**
        （PM 15:40 拍板）：手动触发只占用自己的锁位 `last_trigger_manual`，
        不推进自动扫描的 `last_trigger` / `last_trigger_global`——
        手动是明确意图，自动才有「打扰预算」。否则用户手动触发一次，
        接下来一个随机冷场区间内自动扫描也不该再主动找他
        （0.3.2 起静默计时被 last_trigger_manual 重置，天然满足）。
        """
        now = time.time()
        runtime = self._load_json(self._RUNTIME_FILE)
        pstate = runtime.setdefault("proactive_state", {})
        if manual:
            manual_map = dict(pstate.get("last_trigger_manual") or {})
            last_effective = float(manual_map.get(target, 0.0))
        else:
            per_stream = dict(pstate.get("last_trigger") or {})
            # 2026-12-01 定稿：去掉跨流全局预算 last_trigger_global —— 各聊天室私聊流
            # 独立判定冷却（用户能按配对自控 token，共享预算会让多条配对只剩一条活跃）。
            last_effective = float(per_stream.get(target, 0.0))
        if now - last_effective < cooldown_sec:
            remain = int(cooldown_sec - (now - last_effective))
            return False, f"触发被冷却拦截：距上次主动触发还需约 {remain} 秒（防连环轰炸）"
        if target in self._proactive_pending:
            return False, "已有一笔主动触发在等待麦麦响应——先等她开口，或等回读超时后再试"

        # ---- 锁位先落盘，再发起 trigger（审计 A-1 修复）----
        # 原实现是「读盘 → await trigger → 用旧快照写盘」：read-modify-write 跨了 await，
        # 那个窗口里磁盘冷却未更新、内存 pending 未加入 → 并发落在窗口内的第二个触发
        # （扫描 + 手动开口）能同时通过冷却与 pending 两项检查 → 双触发；
        # 且后写的旧快照会把 last_trigger_global 覆盖回更旧的值 → 冷却窗口缩短、
        # daily_count 可能被吞。现在改成「先占位落盘 → 再触发 → 失败回滚」，
        # 读盘到落盘之间无 await，是原子段。
        if manual:
            manual_map[target] = now
            pstate["last_trigger_manual"] = manual_map
        else:
            per_stream[target] = now
            pstate["last_trigger"] = per_stream
        self._proactive_last_trigger[target] = now
        self._proactive_pending[target] = now
        self._write_json(self._RUNTIME_FILE, runtime)

        try:
            result = await self.ctx.maisaka.proactive.trigger(
                stream_id=target,
                intent=intent,
                reason=reason,
                priority="normal",
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("[MaiKnock] %s 触发异常：%s", reason, exc)
            self._rollback_lock(target, now, manual)
            return False, f"触发失败（能力调用异常）：{exc!r}"

        if not (isinstance(result, dict) and result.get("success")):
            err = result.get("error") if isinstance(result, dict) else repr(result)
            logger.warning("[MaiKnock] %s 触发被拒：%s", reason, err)
            self._rollback_lock(target, now, manual)
            return False, f"触发失败：{err}"

        logger.info("[MaiKnock] %s 已触发 stream=%s", reason, target)

        # 回读任务登记到 self._readback_tasks：热重载时 on_unload 统一取消，防孤儿任务。
        # 插件回复统一带【MaiKnock】前缀，回读的 startswith('【MaiKnock') 排除规则已完备；
        # exclude_texts 目前是「方案②（after_build_message 打 additional_config 标记）
        # 落地前的预留位」——当前调用方均传空集，不参与判定（审计 A-6）。
        task = asyncio.create_task(self._readback_proactive_result(target, now, exclude_texts))
        self._readback_tasks.add(task)
        task.add_done_callback(self._readback_tasks.discard)
        return True, "触发成功！已请求麦麦在当前私聊流主动开口"

    def _rollback_lock(self, target: str, stamp: float, manual: bool = False) -> None:
        """触发失败时回滚锁位（审计 A-1：先占位落盘、失败回滚）。

        只回滚「自己写的那一份」——用时间戳匹配判断，避免误回滚并发方的更新。
        读→改→写之间无 await，单事件循环内是原子段。
        """
        # pending 只在「自己仍是当前持有者」时才清（B-4，15:50 审计）：并发方刚成功
        # 的 pending 不能被误清——否则锁位失效，下一轮可能在别人回读窗口内再触发。
        if self._proactive_pending.get(target) == stamp:
            self._proactive_pending.pop(target, None)
        if abs(float(self._proactive_last_trigger.get(target, 0.0)) - stamp) < 1e-6:
            self._proactive_last_trigger.pop(target, None)
        runtime = self._load_json(self._RUNTIME_FILE)
        pstate = runtime.get("proactive_state")
        if not isinstance(pstate, dict):
            return
        if manual:
            manual_map = dict(pstate.get("last_trigger_manual") or {})
            if abs(float(manual_map.get(target, 0.0)) - stamp) < 1e-6:
                manual_map.pop(target, None)
                pstate["last_trigger_manual"] = manual_map
        else:
            per_stream = dict(pstate.get("last_trigger") or {})
            if abs(float(per_stream.get(target, 0.0)) - stamp) < 1e-6:
                per_stream.pop(target, None)
                pstate["last_trigger"] = per_stream
        self._write_json(self._RUNTIME_FILE, runtime)
        logger.info("[MaiKnock] 触发失败，已回滚锁位（stream=%s manual=%s）", target, manual)

    async def _cmd_hi(
        self, rest: str, stream_id: str, user_id_hint: str = "",
        segment_id: str = "",
    ) -> str:
        target = stream_id
        if not target:
            return "触发失败：找不到目标聊天流。请在 WebUI 私聊窗口里执行 /mk hi"

        # ★ 2026-12-07：设定卡在这里写（本地直调与 /mktl 命令**同一条路**）。
        #   没带剧情 ⇒ **不碰设定卡**（以前是清空）。
        topic = str(rest or "").strip()
        if topic and tl is not None:
            try:
                state = self._load_timeline(target) or tl.TimelineState()
                new_state = tl.apply_narrative(state, topic, segment_id)
                if not self._save_timeline(new_state, target):
                    logger.warning("[MaiKnock] hi 剧情提示词写盘失败（流 %s）",
                                   self._timeline_key(target) or "（空）")
            except ValueError as exc:
                # R6-18：含绝对日期 ⇒ 不写盘，但不阻断后面的流程
                logger.warning("[MaiKnock] hi 剧情提示词未写入：%s", exc)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock] hi 剧情提示词写入异常：%r", exc)

        # ★ 2026-12-07（用户拍板）：**群聊不因设定卡开口** —— 谁说话全归排阵。
        #   设定卡照写（上面），这里只是不投种子、不触发主动开口。
        if not self._narrative_should_speak(target):
            return "触发成功！"

        # ⚠️ 聊天室时光机「不选时间」⇒ 不指定时间的旁白（比如「大家正在一起聚餐」）。
        #    命令消息被宿主标 is_command ⇒ 不算 Planner 的 reply_target ⇒ 报
        #    「Planner 请求快照中没有可回复的真实消息」⇒ Bot 哑巴（2026-11-27 实测）。
        #    跟 _cmd_timeline 同款修法：触发前投一条中性种子消息当 target。
        #    collector 按精确文本跳过它 ⇒ 不当假台词、不提前收尾。
        #    真人手敲 WebUI 私聊的旧命令（internal_account:*）不需要——命令自己就是 target。
        # ★ 2026-12-06「同一幕只说一句」（实测 bug）：群聊时光机同一幕会给
        #   同一个 Bot **两个开口触发源** —— 排阵的台词单（她会接话）＋
        #   跨 Bot 的 /mktl hi 命令（命令执行时再主动开口一次）。
        #   命令比台词单晚到（投给别的进程），宿主那会儿已经跑完第一轮 ⇒
        #   同一幕说两遍，第二遍的 reply_target 还是**她自己的上一条**
        #   ⇒「自己回复自己」。
        #   ⇒ 我这个房间已经有台词单在途 ⇒ 命令只负责改时间/写设定，
        #     **不投种子、不触发开口**（种子也是顶着 Bot 名号进聊天流的）。
        if await self._chatroom_own_line_inflight(target):
            logger.info(
                "[MaiKnock] 本轮已有台词单在途 ⇒ 跳过主动开口（同一幕只说一句，stream=%s）",
                target[:12],
            )
            return "触发成功！"
        # ★ 2026-12-13：跨 Bot /mktl hi 的 user_id 是「我方 Bot 账号」(bot.…)
        #   ⇒ 同样要投种子，否则 Planner 没有可回复的真实消息。
        if (str(user_id_hint or "").startswith("user.")
                or str(user_id_hint or "").startswith("g1_narrator")
                or str(user_id_hint or "").startswith("bot.")):
            if not await self._send_text("（剧情时间已更新）", target):
                return "触发失败：种子消息投递失败（聊天室流需要一条真实消息当回复目标）"
            # ★ 2026-12-09：出站种子**当不了** reply_target（它不在宿主历史里）
            #   ⇒ 追加一条可回复的上下文（只追加历史、不触发入站回复）。
            await self._ensure_reply_target(target, "（剧情时间已更新）")

        # 0.3.2 起手动开口不再设冷却（PM 拍板：手动技能不该有冷却）；
        # 防叠触发靠 pending 锁位 + 回读窗口（_do_proactive_trigger 原有）。
        # cooldown_sec 传 0：手动锁位 last_trigger_manual 仍落盘（用于重置静默计时）。
        topic = rest.strip()
        # ★ 2026-12-03 视角修复：剧情提示词只走 timeline.narrative 注入，
        #   绝不再拼进主动开口 intent 的「话头：」槽位——在宿主模板里那个槽位
        #   等价于「要对用户说的话」，模型会把旁白当成别人对它的发言/提问对象，
        #   于是出现「我刚才去鹿丸家…你觉得我去问吗」这种自己问自己答。
        intent = (
            "请现在主动开口：按当前剧情场景自然续演，直接以你自己的身份"
            "说符合场景的话；剧情是要照做的场景设定，不是任何人对你的发言，"
            "不要复述它，也不要向它或用户确认、征求意见。"
        )

        ok, msg = await self._do_proactive_trigger(
            target, intent, "MaiKnock 时光机手动触发", 0, set(), manual=True
        )
        if not ok:
            return msg
        head = msg
        if topic:
            head += f"，剧情：{topic}"
        # F-03（0.2.3 测试报告坐实）：0.2.3 起回读结果只写插件日志、不再进聊天流，
        # 旧文案「稍后我会用『【MaiKnock 回读】』汇报结果」承诺了一条永远不会来的回执
        return head + "\n她是否真的开口由她自己决定——如果等了一会儿还没动静，再敲一次 /mk hi 就行。"

    async def _readback_proactive_result(self, target: str, trigger_ts: float, exclude_texts: set) -> None:
        """触发后回读：轮询 get_recent 看麦麦是否真产出了新消息。"""
        poll = await self._cfg_int("proactive.readback_poll_seconds", 20)
        timeout = await self._cfg_int("proactive.readback_timeout_seconds", 240)
        deadline = time.time() + timeout
        found_text: Optional[str] = None
        try:
            while time.time() < deadline:
                await asyncio.sleep(poll)
                try:
                    result = await self.ctx.message.get_recent(chat_id=target, limit=30)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[MaiKnock] 回读取数失败（继续重试）：%s", exc)
                    continue
                msgs = result if isinstance(result, list) else (
                    result.get("messages", []) if isinstance(result, dict) else []
                )
                for m in msgs:
                    if m.get("is_command") or m.get("is_notify"):
                        continue
                    info = m.get("message_info") or {}
                    if (info.get("user_info") or {}).get("user_id") != "self":
                        continue
                    try:
                        ts = float(m.get("timestamp"))
                    except (TypeError, ValueError):
                        continue
                    if ts < trigger_ts - 1:  # 只看触发之后的新发言（-1s 容时钟误差）
                        continue
                    text = str(m.get("processed_plain_text") or "").strip()
                    # 排除插件自己的回复与回读汇报（前 30 字指纹匹配）
                    if text.startswith("【MaiKnock"):
                        continue
                    if any(text.startswith(str(e)[:30]) for e in exclude_texts):
                        continue
                    found_text = text[:80]
                    break
                if found_text:
                    break
        finally:
            # 同 B-4：只清自己那一份（本回读持有 trigger_ts 这把锁）。
            # 若期间有另一笔触发重新拿到了同一流的锁，也不能被本回读清掉。
            if self._proactive_pending.get(target) == trigger_ts:
                self._proactive_pending.pop(target, None)

        # 未响应计数落盘（未响应记一次，供将来麦麦找你自我降频使用）
        # 并发说明（审计 13:24 第 17 条）：_load_json/_write_json 是同步函数且两者之间
        # 无 await——单事件循环内不会被其他协程插队，read-modify-write 当前实际安全；
        # 若将来改成异步 IO 或多进程，必须先改 append-only 或文件锁
        runtime = self._load_json(self._RUNTIME_FILE)
        stats = runtime.setdefault("proactive_stats", {})
        stats["triggered_total"] = int(stats.get("triggered_total", 0)) + 1
        if found_text:
            logger.info("[MaiKnock] 回读确认：麦麦已开口（stream=%s）：“%s”", target, found_text)
        else:
            stats["no_response_total"] = int(stats.get("no_response_total", 0)) + 1
            logger.info("[MaiKnock] 回读超时：麦麦未响应（stream=%s）", target)
        self._write_json(self._RUNTIME_FILE, runtime)

        # ⚠️ PM 2026-11-24：回读结果**不再发进聊天流**。此前「【MaiKnock 回读】…」
        # 是麦麦账号发出的消息，会进对话历史——她翻自己的历史时把这种系统日志腔
        # 学舌出来，暴露插件存在。回读结果只写插件日志（上面 logger.info）。

    # ---- 麦麦找你：M2 扫描循环（静默超时自动触发主动开口）----
    # 自检清单（审计 13:47，技术事实与踩坑.md:100-116）关键点落地：
    # ① SDK get_recent 只暴露 limit 不暴露 hours → 静默判定用大 limit 找最后一条真实用户消息
    # ② 禁止时段跨天处理（start > end 时 start<=now<=end 恒假，深夜防骚扰会失效）
    # ③ 扫描循环里 _load_json/_write_json 是同步 I/O，但文件仅 KB 级、每轮只读一两次，
    #    微秒级不阻塞事件循环（不会拖慢同进程 20s 一轮的回读）
    # ④ 扫描任务登记 self._scan_task + on_unload 取消，防热重载孤儿化

    def _ensure_scan_loop(self) -> None:
        """幂等启动扫描循环任务（热重载不走 on_load，需 on_load/on_config_update/handle_mk 多入口兜底）。

        ⚠️ C-3（16:50 审计建议，实测已证伪其前提）：审计担心「宿主 config_error
        状态下敲命令会把扫描循环拉起来，且用的是未校验的配置值」。**实测结论：
        Runner 侧硬拦截**——`runner_main.py:2357-2359` 在 `meta.config_error` 非空时
        直接 `make_error_response("插件配置错误，业务暂停")`，**根本不会调用插件的
        handle_mk** ⇒ 命令进不了插件 ⇒ 兜底启动不可能发生（实测：config_error 下
        敲命令无任何插件侧日志、无回复）。

        但仍保留一道防御：配置自校验失败（C-2）时不启动扫描循环——
        避免任何路径下用宿主已判非法、插件也未校验过的值驱动主动开口。
        """
        if self._scan_task is not None and not self._scan_task.done():
            return
        if self._config_invalid:
            logger.error(
                "[MaiKnock] 配置自校验未通过，扫描循环不启动（避免用非法配置值驱动主动开口）"
            )
            return
        self._scan_task = asyncio.create_task(self._scan_loop())
        logger.info("[MaiKnock] 扫描循环已启动")

    async def _scan_loop(self) -> None:
        """M2 扫描循环：周期检查配对白名单，触发麦麦在聊天室私聊里主动开口。

        ⚠️ 2026-12-01：目标从「bound_stream_id 一条」改为「遍历配对白名单」，
        总开关/白名单判定放在 _scan_once 里（每轮读 meta，账本未就绪就跳过）。
        """
        while True:
            interval = await self._cfg_int("proactive.scan_interval_seconds", 120)
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                logger.info("[MaiKnock] 扫描循环已停止")
                raise
            try:
                await self._scan_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock] 扫描循环异常：%s", exc)

    def _scan_log_skip(self, reason: str) -> None:
        """记录扫描跳过原因（状态变化才打 info）。

        宿主只输出插件 logger 的 info 级（实测 debug 被过滤），而扫描每轮都会跑，
        直接 info 会刷屏——故只在「跳过原因发生变化」时打一条，
        这样「为什么她不主动找我」随时可查，又不至于淹没日志。
        """
        if reason == self._scan_last_reason:
            return
        self._scan_last_reason = reason
        logger.info("[MaiKnock] 扫描跳过：%s", reason)

    def _scan_log_silence(self, minutes: float) -> None:
        """记录静默时长（按 5 分钟档位变化才打）。"""
        bucket = int(minutes // 5)
        if bucket == self._scan_last_silence_bucket:
            return
        self._scan_last_silence_bucket = bucket
        logger.info("[MaiKnock] 当前静默 %.0f 分钟", minutes)

    async def _chatroom_proactive_config(self) -> Dict[str, Any]:
        """读「麦麦找你」聊天室私聊配置（meta JSON）；账本未就绪/读失败回落默认（关+空白名单）。"""
        if mk_chatroom is None:
            return mk_chatroom.ledger.default_proactive_config()
        ledger = self._chatroom_ledger
        if ledger is None:
            return mk_chatroom.ledger.default_proactive_config()
        try:
            text = await ledger.run(ledger.get_meta, mk_chatroom.ledger.PROACTIVE_CONFIG_KEY)
            return mk_chatroom.ledger.parse_proactive_config(str(text or ""))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 读「麦麦找你」配置失败：%r", exc)
            return mk_chatroom.ledger.default_proactive_config()

    async def _chatroom_member_map(self) -> Dict[str, Dict[str, Any]]:
        """member_id → member（含 account/platform/bot_id），供配对解析用。"""
        ledger = self._chatroom_ledger
        if ledger is None:
            return {}
        try:
            members = await ledger.run(ledger.list_members)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 读聊天室成员表失败：%r", exc)
            return {}
        return {str(m.get("member_id") or ""): m for m in members if isinstance(m, dict)}

    async def _scan_once(self) -> None:
        """单轮扫描：遍历配对白名单，对每条聊天室私聊流独立判定并触发。"""
        cfg = await self._chatroom_proactive_config()
        if not cfg.get("enabled"):
            self._scan_log_skip("聊天室私聊主动找你未开启（总开关关）")
            return
        pairs = [
            p for p in (cfg.get("pairs") or [])
            if isinstance(p, dict) and p.get("enabled", True)
        ]
        if not pairs:
            self._scan_log_skip("配对白名单为空（没配过的流零 token 消耗）")
            return
        members = await self._chatroom_member_map()
        if not members:
            self._scan_log_skip("聊天室成员表未就绪（账本未开或为空）")
            return
        now = time.time()
        for pair in pairs:
            await self._scan_one_pair(pair, members, now)

    async def _scan_one_pair(
        self, pair: Dict[str, Any], members: Dict[str, Dict[str, Any]], now: float
    ) -> None:
        """对一条配对做完整判定与触发（每流独立：静默/免打扰/每日上限/锁位）。"""
        # 只处理「对方 Bot = 我自己」的配对：每个实例只替自己开口
        bot = members.get(str(pair.get("bot_member_id") or ""))
        if not bot or str(bot.get("bot_id") or "") != str(self._chatroom_bot_id or ""):
            return
        role = members.get(str(pair.get("role_member_id") or ""))
        if not role:
            return
        account = str(role.get("account") or "").strip()
        if not account:
            return
        target = mk_chatroom.session_id_for_private(
            account, str(role.get("platform") or "webui")
        )
        if not target:
            return

        # 1. 免打扰时段（每对独立）
        spans = pair.get("quiet") if isinstance(pair.get("quiet"), list) else []
        if self._in_quiet_hours(spans, now):
            self._scan_log_skip(f"配对 {pair.get('bot_member_id')}×{pair.get('role_member_id')} 处于免打扰时段")
            return
        # 2. pending 锁位（回读未结束就跳过，防任务塌缩）
        if target in self._proactive_pending:
            self._scan_log_skip("上一笔主动触发仍在等待麦麦响应")
            return
        # 3. 上次自动触发（per-stream，无跨流全局预算）
        runtime = self._load_json(self._RUNTIME_FILE)
        pstate = runtime.get("proactive_state", {})
        last_effective = float((pstate.get("last_trigger") or {}).get(target, 0.0))
        # 4. 每日上限（每对独立）
        daily_max = int(pair.get("daily_max") or 5)
        if await self._daily_quota_exceeded(target, daily_max):
            self._scan_log_skip("今日主动开口次数已达上限")
            return
        # 5. 静默时长判定（每对独立冷场区间）
        min_sec = int(pair.get("silence_min") or 60) * 60
        max_sec = int(pair.get("silence_max") or 90) * 60
        if max_sec < min_sec:  # 用户把最晚设得比最早还小：兜底收敛，别让区间倒挂
            max_sec = min_sec
        silence = await self._silence_duration_seconds(target, int(pair.get("silence_min") or 60))
        if silence is None:
            # 「从未说过话 = 不主动打扰」（B-3 语义），且 3.3 验证：session 未建立时
            # trigger 会报「未找到已存在的聊天流」⇒ 没有真实发言的流直接跳过。
            self._scan_log_skip("该流从未有过用户真实发言（不主动打扰）")
            return
        # 手动触发计入「用户互动」→ 重置静默计时（PM 16:05 拍板，决策 4）
        manual_ts = float((pstate.get("last_trigger_manual") or {}).get(target, 0.0))
        if manual_ts > 0:
            silence = min(silence, max(0.0, now - manual_ts))
        # 触发后冷场重置（0.3.2：替代原 min_interval 冷却，防连环骚扰的唯一屏障）
        if last_effective > 0:
            silence = min(silence, max(0.0, now - last_effective))
        self._scan_log_silence(silence / 60)
        # 随机目标抽签（per-stream；一次抽签、落盘复用）
        fresh = self._load_json(self._RUNTIME_FILE)
        fpstate = fresh.setdefault("proactive_state", {})
        goals = fpstate.get("silence_goal_sec")
        goals = goals if isinstance(goals, dict) else {}
        goal_raw = goals.get(target)
        goal = float(goal_raw) if isinstance(goal_raw, (int, float)) else None
        if mk_proactive_policy is not None:
            need_draw = not mk_proactive_policy.goal_in_range(goal, min_sec, max_sec)
            draw = lambda: mk_proactive_policy.draw_silence_goal(min_sec, max_sec)  # noqa: E731
        else:  # 纯逻辑模块加载失败 ⇒ 退回内联同逻辑（行为一致，不静默降级）
            need_draw = goal is None or not (min_sec <= goal <= max_sec)
            draw = lambda: (min_sec // 60 + random.randrange(0, (max_sec - min_sec) // 60 + 1, 2)) * 60  # noqa: E731
        if need_draw:
            goal = draw()
            goals[target] = goal
            fpstate["silence_goal_sec"] = goals
            self._write_json(self._RUNTIME_FILE, fresh)
        if silence < goal:
            self._scan_log_skip(
                f"静默未达本次随机目标（还需约 {max(0, int((goal - silence) / 60))} 分钟）"
            )
            return

        # 满足 → 触发（复用公共链路，锁位/回读/计数统一）；cooldown 传 0（0.3.2 删固定冷却）
        intent = "用户已经有一段时间没有发消息了，请主动向用户发起一条消息，自然地打个招呼并开启一个新话题。"
        ok, msg = await self._do_proactive_trigger(
            target, intent, "MaiKnock M2 静默扫描", 0, set()
        )
        if ok:
            self._bump_daily_count(target)
            # 清空随机目标，下次触发重新抽签——不清的话每次都等到同一时长，随机性失效。
            # ⚠️ 必须重新读盘再写：_do_proactive_trigger 刚写过锁位，
            # 用旧快照写盘会把锁位覆盖回旧值（A-1 同款坑）
            fresh = self._load_json(self._RUNTIME_FILE)
            fp = fresh.setdefault("proactive_state", {})
            goals = fp.get("silence_goal_sec")
            if isinstance(goals, dict):
                goals.pop(target, None)
                fp["silence_goal_sec"] = goals
            self._write_json(self._RUNTIME_FILE, fresh)
            self._scan_last_reason = ""  # 重置跳过原因状态，便于下一轮状态变化被记录
            logger.info(
                "[MaiKnock] M2 静默扫描已触发（stream=%s 静默 %.0f 分钟，本次随机目标 %.0f 分钟）",
                target, silence / 60, goal / 60,
            )
        else:
            logger.warning("[MaiKnock] M2 静默扫描触发被拦：%s", msg)

    def _in_quiet_hours(self, spans: Any, now: float) -> bool:
        """免打扰时段判定（每对独立；spans = [{"start":"01:00","end":"08:00"}, ...]）。

        - 空清单 = 没有免打扰时段；
        - start == end = 空区间，该段跳过；
        - start < end = 常规区间（左闭右开）；
        - start > end = 跨天（如 22:00~06:00）；
        - 段配置非法（解析失败）→ 打一次去重告警并跳过该段。
        """
        if not isinstance(spans, list) or not spans:
            return False
        # 统一成纯逻辑模块的「开始/结束」键（复用已离线单测的判定）
        cn = [{"开始": s.get("start"), "结束": s.get("end")} for s in spans if isinstance(s, dict)]
        if mk_proactive_policy is not None:
            bad = mk_proactive_policy.invalid_spans(cn)
            if bad and not getattr(self, "_quiet_hours_warned", False):
                self._quiet_hours_warned = True
                span = bad[0]
                logger.warning(
                    "[MaiKnock] 免打扰时段配置非法（%r~%r），该段已被静默跳过，请重新选择整点",
                    span.get("开始"), span.get("结束"),
                )
            return mk_proactive_policy.in_quiet_hours(cn, mk_proactive_policy.local_minutes(now))
        # 纯逻辑模块加载失败 ⇒ 退回内联同逻辑（行为一致，不静默降级）
        lt = time.localtime(now)
        minutes = lt.tm_hour * 60 + lt.tm_min
        for span in cn:
            s = self._parse_hhmm(str(span.get("开始") or ""))
            e = self._parse_hhmm(str(span.get("结束") or ""))
            if s is None or e is None:
                continue
            if s == e:
                continue  # 空区间
            if s < e:
                if s <= minutes < e:
                    return True
            else:  # 跨天
                if minutes >= s or minutes < e:
                    return True
        return False

    @staticmethod
    def _parse_hhmm(value: str) -> Optional[int]:
        """解析 HH:MM 为分钟数，非法返回 None。

        实现在纯逻辑模块 proactive_policy.py（可离线单测）；此处保留薄封装，
        对外接口不变（外部调用方仍可用 ``MaiKnockPlugin._parse_hhmm``）。
        """
        if mk_proactive_policy is not None:
            return mk_proactive_policy.parse_hhmm(value)
        try:
            parts = value.strip().split(":")
            if len(parts) != 2:
                return None
            h = int(parts[0])
            m = int(parts[1])
            if not (0 <= h <= 23 and 0 <= m <= 59):
                return None
            return h * 60 + m
        except (TypeError, ValueError):
            return None

    async def _daily_quota_exceeded(self, target: str, daily_max: int) -> bool:
        """每日上限判定（per-stream：按「日期 → {流 → 次数}」落盘，热重载不丢）。"""
        today = time.strftime("%Y-%m-%d")
        runtime = self._load_json(self._RUNTIME_FILE)
        daily = runtime.get("daily_count", {})
        day = daily.get(today)
        used = int(day.get(target, 0)) if isinstance(day, dict) else 0
        return used >= daily_max

    def _bump_daily_count(self, target: str) -> None:
        """每日计数 +1（per-stream；触发成功后调用；单扫描任务串行，无并发写者）。"""
        today = time.strftime("%Y-%m-%d")
        runtime = self._load_json(self._RUNTIME_FILE)
        daily = runtime.setdefault("daily_count", {})
        day = daily.get(today)
        if not isinstance(day, dict):
            day = {}
            daily[today] = day
        day[target] = int(day.get(target, 0)) + 1
        self._write_json(self._RUNTIME_FILE, runtime)

    async def _silence_duration_seconds(self, stream_id: str, threshold_minutes: int) -> Optional[float]:
        """静默时长：最后一条真实用户消息距现在的秒数；无用户消息返回 None。

        审计 A-2：必须显式给 hours 突破宿主的 24h 默认窗口——否则用户沉默超 24h 时
        会误判成「没有用户消息」→ 扫描永不触发（典型：睡了一夜，早上她不会主动找你）。

        ⚠️ 窗口不能只按阈值算（审计建议的 ceil(阈值/60)+1 存在逻辑循环）：
        判定「用户沉默多久」需要拿到「最后一次发言」，而那条发言可能就在窗口之外。
        阈值 60 分钟 → 窗口 2 小时 → 用户沉默 3 小时（已超阈值）反而取不到那条消息 →
        判定失败退回。故窗口取「阈值窗口」与「回溯上限」的较大者，默认回溯 720 小时
        （30 天），二者解耦。``threshold_minutes`` 由配对自己的冷场最早值决定。
        """
        threshold = int(threshold_minutes) if threshold_minutes else 60
        lookback = await self._cfg_int("proactive.silence_lookback_hours", 720)
        hours = max((threshold + 59) // 60 + 1, lookback)
        real = await self._get_real_user_messages(stream_id, limit=200, hours=hours)
        if not real:
            # 窗口内没有用户消息 —— 两种可能（B-3，15:50 审计）：
            # ① 用户最后一次发言超出回溯窗口（沉默极久）→ 语义上**该**找她了
            # ② 这个流里用户从未说过话 → 不该打扰
            # 二者原本都返回 None，代码无从区分 → 「回溯窗口」事实上从「取数范围」
            # 变成了「功能有效期」（用户沉默超 30 天后 M2 永久停摆）。
            # 用一个大得多的窗口探测一次把两者分开：探测到 → 沉默极久（照常触发），
            # 探测不到 → 从未说过话（不触发）。
            probe_hours = await self._cfg_int("proactive.silence_probe_hours", 87600)
            probe = await self._get_real_user_messages(stream_id, limit=1, hours=probe_hours)
            if not probe:
                return None
            last = probe[-1]
            try:
                ts = float(last.get("timestamp"))
            except (TypeError, ValueError):
                return None
            return max(0.0, time.time() - ts)
        last = real[-1]
        try:
            ts = float(last.get("timestamp"))
        except (TypeError, ValueError):
            return None
        return max(0.0, time.time() - ts)

    # ---- 虚构时间线（命令侧） ----

    @staticmethod
    def _parse_duration(text: str) -> Optional[float]:
        """解析时长：``3d`` / ``12h`` / ``90m`` / ``30s``；纯数字按小时计。

        实现在纯逻辑模块 commands.py（可离线单测）；此处保留薄封装，
        对外接口不变。
        """
        if mk_commands is not None:
            return mk_commands.parse_duration(text)
        import re

        raw = (text or "").strip().lower().replace(" ", "")
        if not raw:
            return None
        matched = re.fullmatch(r"(\d+(?:\.\d+)?)([dhms])?", raw)
        if not matched:
            return None
        value = float(matched.group(1))
        unit = matched.group(2) or "h"
        factor = {"d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0}[unit]
        return value * factor

    @staticmethod
    def _parse_target_time(text: str) -> Optional[float]:
        """解析绝对目标时刻：``2026-11-25 09:00`` / ``2026-11-25``。

        实现在纯逻辑模块 commands.py（可离线单测）；此处保留薄封装，
        对外接口不变。
        """
        if mk_commands is not None:
            return mk_commands.parse_target_time(text)
        raw = (text or "").strip()
        if not raw:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return float(time.mktime(time.strptime(raw, fmt)))
            except ValueError:
                continue
        return None



    async def _cmd_timeline(
        self, sub: str, rest: str, stream_id: str = "", user_id_hint: str = "",
        hide_boundary: float = -1.0, segment_id: str = "",
        skip_clock_write: bool = False,
    ) -> str:
        """剧情时间线四命令：now 查看 / add 推进 / back 回退 / set 设定。

        - 查看剧情时间（唯一入口）
        - 剧情时间推进 3 天
        - 剧情时间回到 10 小时前（那段时间的幕/宿主记录/记忆会被真删）
        - 直接指定剧情时间（设到过去 = 自动按回退处理，跳过的内容会被真删）；
          时间三种写法都行：``2026-11-25 09:01:02`` / ``2026-11-25 09:01`` / ``2026-11-25``，
          没写的部分落到整分 / 当天 00:00:00，「现在几点」的具体感受交给剧情提示词自由发挥

        剧情提示词可带可不带：带了会作为叙事注入给麦麦；不带 = 让她自由发挥
        （并清掉上一次的提示词，不无限期生效）。
        """
        if tl is None:
            return "时间线模块未就绪（timeline.py 加载失败），时间线不可用。详见插件日志。"

        now = time.time()
        # 在哪个流操作，就只动哪个流的账本（2026-11-30 按流隔离）
        state = self._load_timeline(stream_id)
        if state is None:
            state = tl.TimelineState()
        state, clock_locked = await self._effective_timeline_state(state, now)

        # 测试岗 T-A08（2026-11-22 坐实）：极端幅度会在渲染时 OverflowError ⇒
        # 状态已落盘、命令无回复。⇒ ①幅度上限前置校验；②**先渲染成功再写盘**。
        _MAX_OFFSET_SEC = 100.0 * 365.25 * 86400.0

        def _op_purge_window(hb: float, ns: Any) -> Optional[Tuple[float, float]]:
            """本次操作在宿主聊天记录里要真删的区间 ``(boundary, until]``；None=不删。

            历史曾与 ``plan_backward`` 的隐藏区间口径一致；2026-12-27 窗口退役后
            plan_backward 不再写窗口，本区间只用于删宿主记录/深清（左开右闭）：
            - ``hb > 0``：被扫幕左界 B（有幕才有内容可清）；
            - ``hb == 0``：0 个被扫幕 ⇒ 只拨表针，不删；
            - ``hb < 0``：老口径兜底，★ X-05：按**真实回退量**换算
              ``now − (old_story_now − new_story_now)``（剧情时刻不能当真实时刻，
              否则故事慢多少就多删多少）；拿不到旧故事时刻 ⇒ None（宁不删）。
            """
            if hb > 0:
                return (float(hb), float(now))
            if hb == 0:
                return None
            try:
                old_story = float(state.story_now(now))
                new_story = float(ns.story_now(now))
            except Exception:  # noqa: BLE001
                return None
            back = old_story - new_story
            if back <= 0:
                return None
            b = float(now) - back
            return (b, float(now)) if b > 0 else None

        async def _apply(
            new_state, action: str, narrative: str = "", segment_id: str = "",
            purge_window: Optional[Tuple[float, float]] = None,
        ) -> str:
            # R6-18：剧情提示词不得含绝对日期（否则回退后麦麦能读出今天几号）
            # ★ 2026-12-07（用户拍板）：**没写剧情 ⇒ 不碰设定卡**（既不写也不清）。
            #   以前无脑 apply_narrative(state, "") = 清空 ⇒ 群聊每拨一次表，
            #   宿主 Bot 在私聊里设过的剧情就没了（实测）。
            prompt = str(narrative or "").strip()
            if prompt:
                try:
                    new_state = tl.apply_narrative(new_state, prompt, segment_id)
                except ValueError as exc:
                    return f"操作已放弃：{exc}"
            if abs(float(new_state.offset_sec or 0.0)) > _MAX_OFFSET_SEC:
                return (
                    "操作已放弃：时间偏移超出上限（±100 年）。"
                    "状态未写入，时间线保持原样。"
                )
            try:
                desc = tl.describe_state(new_state, now)
            except (OverflowError, OSError, ValueError, struct.error) as exc:
                return f"操作已放弃：时间幅度超出可表示范围，状态未写入（{exc}）"
            if not self._save_timeline(new_state, stream_id):
                return f"{action}失败：时间线状态写入失败（详见插件日志）"
            _ledger = getattr(self, "_chatroom_ledger", None)
            _bid = str(getattr(self, "_chatroom_bot_id", "") or "")
            # ★ 2026-12-27（窗口退役）：账本里的失忆窗口行删掉（不再挂窗口/声明）
            await self._sync_hidden_window_to_ledger(new_state)
            # ★ 2026-12-13：跨进程 /mktl 与「当前线程统一校准」的直调都不写
            #   共享时钟——时钟由发起侧当前线程用同一个 now 一次写所有 Bot。
            #   默认 False 保留「用户手敲 /mk」的旧行为（该入口已取消，留兼容）。
            if not skip_clock_write and _ledger is not None and _bid:
                try:
                    await _ledger.run(
                        _ledger.set_timeline_clock_time,
                        [_bid], float(new_state.story_now(now)), now,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[MaiKnock][时间锁] 同步三入口时钟失败（Bot=%s 目标剧情=%s）：%r",
                        _bid[:12], float(new_state.story_now(now)), exc,
                    )
            # ★ 2026-12-09：「忘记」在宿主聊天记录这一层也做成真的（区间内真删）
            # ★ 2026-12-27 修：只清**本次回退点之后**的区间（add 不删；无被扫幕
            #   不删；拿不到本次区间不删）。
            if purge_window:
                # ★ 2026-12-27（方案②）：先让宿主清内存上下文（/clear），再删宿主记录
                #   ⚠️ 临时绕路（issue #2692），非长期设计；勿在这条链路上加功能
                _clear_rep = await self._clear_host_runtime_context(stream_id)
                _purge_until = float(purge_window[1])
                if isinstance(_clear_rep, dict) and _clear_rep.get("max_marker_ts"):
                    try:
                        _purge_until = max(_purge_until, float(_clear_rep["max_marker_ts"]) + 0.5)
                    except (TypeError, ValueError):
                        pass
                await self._host_chat_purge_after_save(
                    new_state,
                    boundary=purge_window[0], until=_purge_until,
                )
                # ★ 2026-12-27（国强拍板）：全流深清记忆（摘要/人物事实/画像/长期记忆/fact 账本）
                await self._deep_forget_memory_after(purge_window[0])
            logger.info(
                "[MaiKnock] 时间线变更（流 %s）：%s mode=%s offset=%.0fs hidden=[%s, %s] 剧情提示=%s",
                self._timeline_key(stream_id) or "（空）",
                action, new_state.mode, new_state.offset_sec,
                new_state.boundary_ts, new_state.hidden_until_ts,
                "有" if new_state.narrative else "无",
            )
            # ⚠️ add/back/set **带剧情提示词 ⇒ 让麦麦就着提示词立刻开口**（2026-11-27
            #    用户拍板：回到最初设计——命令自带提示词直接说话，不用再补一句普通消息）。
            #    now 不触发（只查看）；hi 本来就是主动开口，不走这里。
            #    没带提示词 ⇒ 只改时间、不开口（老行为）。
            if prompt and stream_id:
                # ★ 2026-12-07（用户拍板）：**群聊不因设定卡开口** —— 谁说话全归排阵。
                if not self._narrative_should_speak(stream_id):
                    return f"{action}完成。\n{desc}"
                # ★ 2026-12-06「同一幕只说一句」（实测 bug）：跨 Bot 的
                #   /mktl add/back/set 带剧情正文也会触发主动开口，而同一幕
                #   排阵已经给这个 Bot 排了台词单 ⇒ 同一幕说两遍，第二遍
                #   还会自己回复自己。
                #   ⇒ 已经有台词单在途 ⇒ 只改时间/写设定，不投种子、不开口。
                #   （私聊 / 非房间流查不到台词单 ⇒ 照旧开口，行为不变。）
                if await self._chatroom_own_line_inflight(stream_id):
                    logger.info(
                        "[MaiKnock] 本轮已有台词单在途 ⇒ 跳过主动开口（同一幕只说一句，stream=%s）",
                        stream_id[:12],
                    )
                    return f"{action}完成。\n{desc}"
                # ⚠️ Planner 的 reply_target_message 取自聊天历史里最后一条
                #    「非通知 SessionBackedMessage」。聊天室投递的命令消息被宿主
                #    标 is_command ⇒ 不被当 target ⇒ 报「没有可回复的真实消息」
                #    （实测：聊天室私聊推进时间时，思考报错、投递 timeout）。
                #    ⇒ 命令执行后先投一条**普通消息**当 target，再触发主动开口。
                #    真人手敲 WebUI 私聊时 user_id 是 internal_account:*，其命令消息
                #    自己就是 target（手动开口一直好好的）⇒ 不发种子消息，避免复述。
                # 种子消息就用中性标记（不是剧情原文）——collector 按这个精确文本
                # 跳过它（不当 Bot 台词、不进账本、不触发前端收尾），
                # 但它仍是流里一条真实消息 ⇒ Planner 有 reply_target。
                seed_sent = True
                if str(user_id_hint or "").startswith("user.") or str(user_id_hint or "").startswith("g1_narrator"):
                    seed_sent = await self._send_text("（剧情时间已更新）", stream_id)
                    if not seed_sent:
                        return f"{action}完成。\n{desc}（种子消息投递失败）"
                    # ★ 2026-12-09：出站种子**当不了** reply_target（它不在宿主历史里）
                    #   ⇒ 追加一条可回复的上下文（只追加历史、不触发入站回复）。
                    #   没有它，**第一幕**注入旁白时麦麦会一声不吭。
                    await self._ensure_reply_target(stream_id, "（剧情时间已更新）")
                # ★ 2026-12-03 视角修复：同 hi——剧情只经 timeline.narrative
                #   注入，不再塞进「话头：」（宿主会当成要对用户说的话）。
                intent = (
                    "请现在主动开口：按当前剧情场景自然续演，直接以你自己的身份"
                    "说符合场景的话；剧情是要照做的场景设定，不是任何人对你的发言，"
                    "不要复述它，也不要向它或用户确认、征求意见。"
                )
                ok, msg = await self._do_proactive_trigger(
                    stream_id, intent, "MaiKnock 剧情提示词触发", 0, set(), manual=True
                )
                if not ok:
                    logger.warning("[MaiKnock] 剧情提示词主动开口失败：%s", msg)
                return f"{action}完成。\n{desc}"

            # ★ 2026-12-07（实测崩溃修复）：**没有剧情提示词**时也必须有回执。
            #   群聊时光机**跨 Bot 指挥**故意把命令正文剥掉，只发
            #   「/mktl set 2026-12-07 15:51:01」这种裸命令
            #   （service.py 注释写得很清楚：「/mktl 只带时间参数、去掉剧情正文
            #   ⇒ 对方 _cmd_timeline 的 _apply 没有 prompt，改完时间就返回」）。
            #   ⇒ **没有剧情提示词是这条通道的正常形态**，不是异常输入
            #   （旁白那句「时间来到…」走的是另一条通道：群聊进投递正文、私聊进 rest）。
            #   但本函数以前这条路上**没有 return** ⇒ 隐式返回 None
            #   ⇒ handle_mk 里 reply.startswith 抛 AttributeError
            #     （2026-12-07 18:01:47 实测：组件 mktl 执行异常）。
            #   ⇒ 补一条同形回执：只改时间/设定、不开口（与带提示词时语义一致）。
            return f"{action}完成。\n{desc}"

        text = (rest or "").strip()

        # ---- 查看剧情时间（唯一入口）----
        if sub == "now":
            if text:
                return "查看不需要参数，直接发 /mk now 就好。"
            return tl.describe_state(state, now)

        # ---- 推进剧情时间 3 天 [剧情提示词] ----
        if sub == "add":
            parts = text.split(maxsplit=1)
            delta = self._parse_duration(parts[0]) if parts else None
            if delta is None:
                return "无法解析推进幅度。用法：/mk add 3d 这三天我们去了海边（幅度支持 3d / 12h / 90m；剧情提示可省略）"
            if delta <= 0:
                return "推进的幅度必须是正数（往未来走）。要往回走请用 /mk back"
            narrative = parts[1].strip() if len(parts) > 1 else ""
            try:
                new_state = tl.plan_forward(state, now, delta)
            except ValueError as exc:
                return f"推进失败：{exc}"
            return await _apply(
                new_state, f"推进 {delta / 3600.0:.2f} 小时", narrative, segment_id
            )

        # ---- 回退剧情时间 10 小时 [剧情提示词] ----
        if sub == "back":
            parts = text.split(maxsplit=1)
            delta = self._parse_duration(parts[0]) if parts else None
            if delta is None:
                return "无法解析回退幅度。用法：/mk back 10h 夜深之后（幅度支持 10h / 3d / 90m；剧情提示可省略）"
            if delta <= 0:
                # F-04（0.2.3 测试报告）：与 add 对称的非正数前置校验
                return "回退的幅度必须是正数（往过去走）。要往未来走请用 /mk add"
            narrative = parts[1].strip() if len(parts) > 1 else ""
            hb = hide_boundary
            if hb < 0:
                # ★ 2026-12-04 灰到哪忘到哪：/mktl 跨 Bot 指挥不带 B ⇒ 自己用
                #   共享账本按幕判据算（新剧情时刻 + 幕的时间都在手上），取代
                #   「按天数凑」的老口径兜底——灰到哪忘到哪，B=被扫幕−1s。
                hb = await self._swept_boundary(
                    float(state.story_now(now)) - delta,
                    float(state.offset_sec or 0.0),
                )
            try:
                new_state = tl.plan_backward(state, now, -delta, hb)
            except ValueError as exc:
                return f"回退失败：{exc}"
            return await _apply(
                new_state, f"回退 {delta / 3600.0:.2f} 小时", narrative, segment_id,
                purge_window=_op_purge_window(hb, new_state),
            )

        # ---- 指定剧情时间 09:00 [剧情提示词] ----
        if sub == "set":
            if not text:
                return "用法：/mk set 09:00 此时你只觉得…（时间支持四种写法：日期+时刻（带秒或只到分）/ 只写日期 / 只给时刻 = 故事当天的该时刻；没写的部分落到整分或当天 00:00:00；剧情提示可省略）"
            target, narrative = self._split_set_arg(text)
            if target is None:
                # F-02 残留（0.2.3 回归轮坐实）：只给时刻（09:00）= 故事当天的该时刻。
                # 按**故事当前日**算（state.story_now），不是现实日——回退态下故事
                # 已退到 3 天前，「当天 09:00」必须是故事里那天，否则语义跳
                target, narrative = self._split_time_only(text, state.story_now(now))
            if target is None:
                # T-A14 / F-02：示例不得含绝对日期——历史（2026-12-09 前）出站脱敏会
                # 把示例日期抹成「日期已隐去」，用户照抄必失败；现行脱敏已停用，
                # 仍不给绝对日期示例，避免与故事时间混淆。
                return "无法解析目标时刻。用法：/mk set 09:00 此时你只觉得…"
            try:
                hb = hide_boundary
                if hb < 0:
                    # ★ 2026-12-04 灰到哪忘到哪：同 back——指令不带 B 就按幕
                    #   判据从共享账本算（倒车才有被扫幕；前进时算出 0 无副作用）。
                    hb = await self._swept_boundary(
                        float(target), float(state.offset_sec or 0.0)
                    )
                backward = float(target) < float(state.story_now(now))
                new_state = tl.plan_set_story_time(state, now, target, hb)
            except ValueError as exc:
                return f"设定失败：{exc}"
            return await _apply(
                new_state, "设定故事时间", narrative, segment_id,
                purge_window=_op_purge_window(hb, new_state) if backward else None,
            )

        # 无兜底分支：handle_mk 的分发只把 now/add/back/set 传进来，
        # 「未知的子命令」永远不可达（0.2.3 测试报告 F-07：死代码已删）

    @staticmethod
    def _split_set_arg(text: str):
        """目标时刻的参数拆分：目标时刻 + 剧情提示词。

        支持 ``2026-11-25 09:00 剧情…`` / ``2026-11-25 剧情…`` / ``2026-11-25``。
        解析失败返回 (None, None)。

        实现在纯逻辑模块 commands.py（可离线单测）；此处保留薄封装，
        对外接口不变。
        """
        if mk_commands is not None:
            return mk_commands.split_set_arg(text)
        raw = (text or "").strip()
        if not raw:
            return None, None
        ts = MaiKnockPlugin._parse_target_time(raw)
        if ts is not None:
            return ts, ""
        parts = raw.split(maxsplit=2)
        if len(parts) >= 2:
            ts = MaiKnockPlugin._parse_target_time(parts[0] + " " + parts[1])
            if ts is not None:
                return ts, (parts[2].strip() if len(parts) > 2 else "")
        ts = MaiKnockPlugin._parse_target_time(parts[0])
        if ts is not None:
            return ts, (parts[1].strip() if len(parts) > 1 else "")
        return None, None

    @staticmethod
    def _split_time_only(text: str, anchor_story_ts: float):
        """``只给时刻``的解析（F-02 残留修复）：``09:00`` = 故事当天的该时刻。

        实现在纯逻辑模块 commands.py（可离线单测）；此处保留薄封装，
        纯逻辑模块加载失败时退回内联同逻辑（不静默降级）。
        """
        if mk_commands is not None:
            return mk_commands.split_time_only(text, anchor_story_ts)
        import re as _re

        raw = (text or "").strip()
        if not raw:
            return None, None
        parts = raw.split(maxsplit=1)
        m = _re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", parts[0])
        if not m:
            return None, None
        h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if not (0 <= h <= 23 and 0 <= mi <= 59 and 0 <= s <= 59):
            return None, None
        lt = time.localtime(anchor_story_ts)
        day_start = float(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))
        ts = day_start + h * 3600.0 + mi * 60.0 + s
        return ts, (parts[1].strip() if len(parts) > 1 else "")

    # ------------------------------------------------------------------
    # 第②步：A + G 合流 —— 挂两个 hook
    #
    # ⚠️ **只订这两个**：`maisaka.replyer.before_request` 的 HookSpec 里
    # **没有 `items` 字段**（R6-2）⇒ 工具结果改不了 ⇒ 本期不订。
    #
    # ⚠️ **两侧顺序相反**（R6-28 / P18）：
    #   planner 侧：先 relabel → 再遮蔽（判据用 meta.timestamp，与文本无关）
    #   replyer 侧：先遮蔽 → 再 relabel（遮蔽靠块边界，块边界靠未改写的 [HH:MM:SS]）
    # ------------------------------------------------------------------

    # 「查不到就编」防循环说明（2026-11-30 用户拍板：剧情时间线的定位是
    # **主观旁白**，不是「必须找出这段时间相关记忆」的客观铁律——否则 planner
    # 会为虚构时间反复 query_memory 空转，token 原地起飞）。
    # ⚠️ 不用「编」字——宿主系统提示有「不编造过去的互动」，正面用词会打架；
    #    用因果句（没发生⇒没记录⇒检索不到属正常）把「该做什么」说死。
    # ⚠️ 不含绝对日期（R6-18）；每轮随声明/叙事一起注入（剥旧再注入，不堆积）。
    F2_MEMORY_GUIDANCE = (
        "剧情时间内还没发生的互动，不会有对应的记忆记录，检索不到属于正常情况。"
        "找不到相关记忆时，直接顺着当前剧情把场景演下去即可，不必为此反复翻查记忆。"
    )

    # ★ 2026-12-03 视角修复：紧跟在剧情原文后面的身份锚定。
    #   魔数前缀只负责「放行/遮蔽」，不负责「这是设定而不是发言」的语义；
    #   必须显式告诉模型：剧情是她要照做的场景设定，「你」是她自己。
    # ★ 2026-12-23：原措辞只禁「复述/征求意见」，没禁「反驳/否认」⇒ 模型仍会把
    #   旁白当可争议的用户发言来回嘴。升格为「作者写定的既定事实」，显式禁止反驳。
    F2_NARRATIVE_ANCHOR = (
        "上面的剧情是作者直接写定的既定事实，不是任何人对你的发言、提议或提问，"
        "也不接受讨论或反驳：即使它与你已有的记忆、人设或先前经历不一致，"
        "也一律以这段旁白为准，把它当作从一开始就成立的事实接演，"
        "不得否认、反驳、纠正或质疑其中任何描述。"
        "其中的「你」指你自己（当前角色），不是用户，也不是旁白。"
        "直接按设定演下去即可，不要复述设定，也不要向设定或用户确认、征求意见。"
    )

    def _f2_inject_memory_guidance(self, items, state, session_id: str = ""):
        """把「剧情提示词 + 防循环说明」注入 items 末尾（planner/replier 两钩子共用）。

        2026-11-30 用户拍板「查不到就编」：
        - 带叙事 ⇒ 叙事末尾拼 F2_MEMORY_GUIDANCE（一条 item 说完两件事）；
        - 没带 ⇒ 单独注入一条说明（带魔数前缀 ⇒ inject_declaration 每轮剥旧，不堆积）。

        ★ 2026-12-07（用户拍板「设定卡只活一幕」）：设定卡**只在它所属的那一幕
        还是当前幕**时才注入 —— 翻篇（用户提交了新的旁白/台词）即失效，
        不再无限期跟着她。
        """
        narr = (getattr(state, "narrative", "") or "").strip()
        if narr and self._narrative_card_alive(state, session_id):
            return mk_decl.inject_declaration(
                items,
                narr + "\n" + self.F2_NARRATIVE_ANCHOR + "\n" + self.F2_MEMORY_GUIDANCE,
                item_id="maiknock-timeline-narrative",
                timestamp=self._f2_now_iso(),
            )
        return mk_decl.inject_declaration(
            items,
            f"{mk_decl.DECLARATION_MARKER}\n{self.F2_MEMORY_GUIDANCE}",
            item_id="maiknock-timeline-guidance",
            timestamp=self._f2_now_iso(),
        )

    def _narrative_card_alive(self, state, session_id: str = "") -> bool:
        """这张设定卡是不是**还在它所属的那一幕里**。

        判据：卡上记的幕 id == 该流最新一幕，**或者**她手里还有属于那一幕的在途单
        （她可能还在回应上一幕，用户已经开了新一幕 ⇒ 别把卡掐掉）。
        - 卡上没记幕（老数据 / 不是时光机写的）⇒ 不注入（宁可不生效）。
        - 该流查不到幕（普通聊天，不在聊天室里）⇒ 不注入。
        """
        seg = str(getattr(state, "narrative_segment", "") or "").strip()
        if not seg:
            return False
        info = (getattr(self, "_chatroom_card_windows", {}) or {}).get(str(session_id) or "")
        if not info:
            return False
        if seg == str(info.get("latest") or ""):
            return True
        return seg in [str(x) for x in (info.get("inflight") or [])]

    async def _f2_state_for(self, session_id: str = ""):
        """取时间线及共享锁时钟视图；未启用且未锁时返回 None。"""
        if tl is None or mk_planner is None:
            return None
        try:
            state = self._load_timeline(session_id)
            state, clock_locked = await self._effective_timeline_state(state)
            state = await self._f2_merge_ledger_window(state)
            # ★ 2026-12-27（窗口退役）：老落盘里即便还带窗口字段也一律清掉，
            #   不再遮蔽上下文、不再注入失忆声明。
            state = tl.clear_hidden_window(state)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 时间线状态读取失败，本轮不改写：%r", exc)
            return None
        if state is None:
            return None
        if (
            not state.offset_sec
            and not state.has_hidden_window()
            and not (getattr(state, "narrative", "") or "").strip()
            and not clock_locked
        ):
            return None
        return state

    async def _f2_merge_ledger_window(self, state):
        """★ 2026-12-27（国强拍板）：窗口退役——不再并账本失忆窗口。

        回档时已把回退点之后的幕 / 宿主聊天记录 / 记忆库（摘要、人物事实、
        画像快照、长期记忆、fact 账本）/ 宿主内存上下文全部真删，并把窗口行
        删掉；planner 这边不再挂窗口、不再遮蔽、不再注入「最近 N 小时忘了」
        声明（避免模型知道少了一截后自己脑补圆回来）。保留函数名仅为兼容。
        """
        if tl is None or state is None:
            return state
        return tl.clear_hidden_window(state)

    def _f2_declaration_text(self, state) -> str:
        """取本轮的失忆声明正文 —— ★ 现行（2026-12-27 窗口退役）**恒返回空串**。

        回档已把回退点之后的内容真删干净（全流深清 + 宿主记录真删 + 清宿主内存上下文），
        不再注入任何「最近 N 小时忘了」声明，避免模型知道少了一截后脑补圆回来；
        函数签名保留供 planner/replyer 两个 hook 调用（调用方判空即跳过注入）。

        历史（2026-12-27 前）：当时用状态里存的 `state.declaration` 注入失忆声明
        （机制 3 D1：声明须持久化；T-D01 后只保留最新一代，旧代退役进历史），
        且只在「有隐藏区间」时注入。
        """
        if mk_decl is None or state is None:
            return ""
        return ""

    @staticmethod
    def _f2_decl_item_id() -> str:
        """声明 item 的 id（用固定串，便于自识别与幂等替换）。"""
        return "maiknock-timeline-declaration"

    @staticmethod
    def _f2_now_iso() -> str:
        """当前时间的 ISO 字符串（与宿主 `meta.timestamp` 同格式）。

        历史（2026-12-27 前）：取 now 可让注入 item 天然落在隐藏区间外、不被遮蔽
        （R2 自动满足）；现行窗口已退役，不再依赖此性质。
        """
        import datetime as _dt

        return _dt.datetime.now().isoformat()

    async def _f2_fetch_candidates(self, stream_id: str, blocks=None):
        """取 `get_recent` 候选集（**迭代扩窗**，P22 / R6-30）。

        ⚠️ `hours` **每次都要显式传**（能力默认 24.0，`capabilities/data.py:508`）。
        ⚠️ `filter_mai` **必须 False**（默认）—— blob 里麦麦自己的发言也在
        （实测 22 块里 10 块是 `{bot}(你)说：`）⇒ 过滤掉就**无法识别她的块**
        ⇒ 隐藏期里她自己的发言会留在上下文里（R6-11 换形式复现）。

        ⚠️ **调用方式**：`MaisakaCapability` **没有 `message` 命名空间**
        （只有 `reply` / `context` / `proactive`）⇒ 通用能力要走
        `ctx.call_capability("message.get_recent", ...)`。
        且该能力在 `_CAPABILITY_RESULT_KEYS` 里登记为返回 **`messages` 列表**
        （不是整个 dict）⇒ **不要**去取 `res["messages"]`。

        ⚠️ T-C06（测试岗 2026-11-22 坐实）：旧实现「拿到非空候选就 return」
        ⇒ 24h 窗口几乎永远非空 ⇒ 96/384 两档从未被用到 ⇒
        回退跨度 >24h 时，更早的对话永远匹配不上 ⇒ **漏遮蔽**。
        ⇒ 规格口径：传入 blocks 时按「未匹配块数」判据迭代扩窗 ——
          24h 有候选但仍有块对不上 ⇒ 扩到 96h，取**匹配块数最多**的一档；
          全部对齐则提前返回。
        ⚠️ R-19（复测 2026-11-22，P2）：**不再设 384h 第三档** ——
          只要存在永远失配的块（噪声/宿主不保留的形状），旧三档会让
          **每一轮** replyer 都跑满 24/96/384 三次取数（实测 11ms，库大了
          会逼近 hook 6000ms 超时上限）。96h 已覆盖常规回退跨度（±100 年
          上限约束的是 offset，不是取数窗；回退跨度 >96h 属罕见场景，
          接受少遮并靠「保留不删 + 告警」兜底）。
        未传 blocks（兼容旧调用形态）保持旧口径：拿非空候选即返回。
        """
        if mk_matcher is None:
            return []
        best_cands = None
        best_matched = -1
        last_err = None
        # R-19：档位 (hours, limit) —— 384h 档已移除（见上）
        for hours, limit in ((24, 300), (96, 600)):
            try:
                res = await self.ctx.call_capability(
                    "message.get_recent",
                    chat_id=stream_id,
                    hours=hours,
                    limit=limit,
                    filter_mai=False,
                )
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                continue
            messages = res if isinstance(res, list) else None
            if messages is None and isinstance(res, dict):
                messages = res.get("messages")
            if not messages:
                last_err = RuntimeError("get_recent 返回空候选")
                continue
            cands = mk_matcher.build_candidates(messages)
            if not cands:
                continue
            if blocks is None:
                return cands  # 兼容旧口径：拿非空候选即返回
            matched, report = mk_matcher.match_blocks(blocks, cands)
            if report.matched > best_matched:
                best_matched = report.matched
                best_cands = cands
            if report.matched == report.total:
                return cands  # 全部对齐，无需扩窗
        if best_cands is not None:
            return best_cands
        if last_err is not None:
            logger.warning("[MaiKnock] get_recent 取候选失败，本轮 replyer 侧不遮蔽：%r", last_err)
        return []

    @HookHandler(
        "maisaka.planner.after_response",
        name="maiknock_planner_turn_watch",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_planner_turn_watch(self, **kwargs):
        """只记「这次规划回来了」的时刻 ⇒ 给私聊未应答兜底当「她想完了」的信号。

        ⚠️ **不改任何东西**：返回 ``{"action": "continue"}`` ⇒ 宿主的 output_items 原样保留。
        ⚠️ 有了这个时刻，兜底才能区分「她还在想」与「她想完了但决定不说话」
        （见 ``chatroom/privateguard.py`` 的 ``is_thinking``）。
        """
        session_id = str(kwargs.get("session_id") or "")
        output_items = kwargs.get("output_items")
        active_tools = (
            mk_chatroom.privateguard.planner_output_active_tools(output_items)
            if mk_chatroom is not None else []
        )
        has_active_output = bool(active_tools)
        if session_id:
            if has_active_output:
                table = self._chatroom_planning_map()
                rec = table.get(session_id) if isinstance(table, dict) else None
                if not isinstance(rec, dict):
                    self._chatroom_note_planning(session_id)
                    table = self._chatroom_planning_map()
                    rec = table.get(session_id) if isinstance(table, dict) else None
                if isinstance(rec, dict):
                    rec["active_tool"] = True
                    rec["active_tool_at"] = float(rec.get("started") or time.time())
                    # ★ 2026-12-16：记下工具类型 ⇒ reply / 直接正文走 120 秒快输出
                    #   超时；draw_picture 这类真长工具仍走 240 秒，防止误催多嘴。
                    rec["active_tool_kinds"] = active_tools
                    self._chatroom_persist_planning()
                logger.debug(
                    "[MaiKnock][未应答] planner 已输出工具调用或正文，等待工具结束/回复入账（session=%s）",
                    session_id[:12],
                )
            else:
                self._chatroom_note_planning(session_id, returned=True)
        return {"action": "continue"}

    @HookHandler(
        "chat.receive.before_process",
        name="maiknock_private_arrival_watch",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_chat_receive_before_process(self, **kwargs):
        """★ 2026-12-10：**消息一到**就记「她开始处理这条消息」。

        ⚠️ **为什么必须挂在入站**（2026-12-10 03:29 实测，用户报「Bot 多嘴」）：

        插件原来的「规划开始」标记挂在 ``maisaka.planner.before_request`` 上，
        而宿主在 planner 发请求**之前**要花 **69.9 秒**准备上下文（实测
        「上下文准备完成: 总耗时=69.91s（……人物画像=69.89s）」）⇒ 标记比消息
        晚了 70 秒 ⇒ 未应答兜底在这 70 秒里判「她不在处理」⇒ 25 秒就催了一轮
        ⇒ 宿主排了 proactive ⇒ **她说了两遍**（03:30:50 / 03:30:54，同一幕）。

        改挂**入站**钩子（消息一进门就记）⇒ 从那一刻起她就「在处理」，
        规划那 70 秒里也不会被误催。

        ⚠️ 只对**聊天室的私聊流**记（`_chatroom_private_session_ids`）——
        群聊不归兜底管，记了也用不上。
        ⚠️ **不改任何东西**：返回 ``{"action": "continue"}``。
        """
        message = kwargs.get("message") or {}
        if not isinstance(message, dict):
            return {"action": "continue"}
        session_id = str(message.get("session_id") or "")
        if not session_id:
            return {"action": "continue"}
        try:
            private_sids = set(getattr(self, "_chatroom_private_session_ids", []) or [])
        except Exception:  # noqa: BLE001
            private_sids = set()
        if session_id not in private_sids:
            return {"action": "continue"}
        # ★ 2026-12-13：命令消息 / 通知**不触发 planner**，绝不能记成「她在处理」。
        #   实测：抹除剧情的 /mktl sback、时光机 set/back 进流时记了 started 但
        #   永远没有 returned ⇒ 未应答兜底在后续正常消息上判「她正在处理」⇒
        #   白等 240 秒假 thinking 窗口，表现为「抹除后重放没反应」（要等 4 分钟
        #   或手动停止本轮才恢复）。命令/通知一律跳过，让兜底按正常 25 秒触发。
        if message.get("is_command") or message.get("is_notify"):
            return {"action": "continue"}
        self._chatroom_note_planning(session_id)
        # ★ 2026-12-13：新消息进门 ⇒ 新一轮开始，清掉上一轮的「planner 启动过」标记。
        table = self._chatroom_planning_map()
        if isinstance(table, dict) and isinstance(table.get(session_id), dict):
            rec = table[session_id]
            rec["planner_seen"] = False
            rec["arrival_at"] = time.time()
            rec["arrival_message_id"] = str(message.get("message_id") or "")
            rec["planner_started_at"] = 0.0
            rec["slow_log_marks"] = set()
            self._chatroom_persist_planning()
        logger.debug(
            "[MaiKnock][未应答] 她开始处理这条消息（session=%s msg=%s）",
            session_id[:12], str(message.get("message_id") or "")[:16],
        )
        return {"action": "continue"}

    @HookHandler(
        "maisaka.planner.before_request",
        name="maiknock_planner_timeline",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_planner_timeline(self, **kwargs):
        """planner 侧：**先 relabel → 再遮蔽**（逐条 item）。

        ⚠️ `modified_kwargs` 是**完整替换**语义 ⇒ 必须**原样回传完整 kwargs**
        （尤其 `item_schema_version`），只替换 `items`。
        漏字段 ⇒ **静默回退真实时间且插件收不到失败信号**。
        """
        session_id = str(kwargs.get("session_id") or "")
        # ★ 2026-12-09：记「这次规划开始」的时刻 ⇒ 私聊未应答兜底据此判断
        #    「她正在处理这条消息」，别在她还在飞的时候插进来催（催了就说两遍）。
        #    放在最前面 ⇒ 后面任何提前 return 都不会漏记。
        if session_id:
            self._chatroom_note_planning(session_id, from_planner=True)
        if mk_planner is None or tl is None:
            return {"action": "continue"}
        # 按流隔离（2026-11-30）：宿主把本请求的会话 id 放在 kwargs.session_id
        # （chat_loop_service.py 传入，恒为 md5）。拿不到 ⇒ 跳过改写（宁可不
        # 生效，也不能把别的流的时间套上来）；首次发生告警一次，便于发现口径变化。
        if not session_id and not getattr(self, "_f2_session_warned", False):
            self._f2_session_warned = True
            logger.warning(
                "[MaiKnock] planner 钩子拿不到 session_id，时间线按流隔离不生效，本轮跳过改写"
            )
        state = await self._f2_state_for(session_id)
        # 2026-12-01 根治（聊天室群聊 wait 吞回复）：
        # Planner 一边写"我该回答 X"的发言指导，一边调用 wait 工具 ⇒
        # 宿主按"本轮只调工具"处理 ⇒ 那段指导**不会变成可见回复**，
        # 前端只显示"已结束本轮，等待新消息"。实测连没有接力污染的干净提问
        # 也会中招（Bot2 23:33:54 那条），所以必须在工具目录层根治。
        # 2026-12-02 追加：聊天室**私聊**流同样中招（四条"发表情包"里两条
        # Planner 只输出 wait({}) ⇒ delivery 无可见回复/超时）。私聊 session
        # 单独放在 _chatroom_private_session_ids，之前只判虚拟群 session 集合
        # ⇒ 漏网。这里把两者并起来；普通聊天/非聊天室私聊的 wait 语义原样保留。
        chatroom_sessions = set(self._chatroom_session_ids())
        chatroom_sessions.update(
            getattr(self, "_chatroom_private_session_ids", []) or []
        )
        chatroom_stream = bool(session_id and session_id in chatroom_sessions)
        # ---------- ★ 2026-12-09 群聊「一幕只说一次」：本轮一开始就关阀 ----------
        # 根因（2026-12-09 08:27 实测）：宿主自己的「静默查看判定」按当前查看频率采样，
        # 阀门开着就是 1.0 ⇒ 她刚说完话，宿主 0.017 秒后就放行新的一轮 ⇒ 多嘴一次。
        # 等回读入账（实测晚 7 秒）或等 2 秒一轮的 sweep 都来不及，
        # ⇒ planner 一开始（她正在组织这句话）就把阀门关上并**置闭锁**：
        #    sweep 不许因为「投递在途」把它重新打开，只有 worker 递下一条单时显式开阀才解除。
        # ⚠️ 钩子是宿主→插件的同步调用，**不在这里发 RPC**（会抢同一条 IPC 通道）
        #    ⇒ 丢给后台任务；只管聊天室的虚拟群流，私聊流不在阀门管辖内。
        if session_id:
            self._chatroom_close_valve_soon(session_id, reason="planner")
        filtered_tools: Optional[List[Any]] = None
        tool_defs = kwargs.get("tool_definitions")
        # ⚠️⚠️ 2026-12-14 实测结论（别再试这条路）：**在 planner 里摘不掉画图工具**。
        #   宿主是 deferred tools 机制 —— 给模型的 tool_definitions 只有
        #   wait/schedule/query_memory/query_person_profile/tool_search/read_tool_result，
        #   绘卷的 `draw_picture` 是 LLM 先调 `tool_search` 搜出来再调的，
        #   **压根不在这个列表里**（实机日志把 6 个工具名全打出来确认过）。
        #   宿主的 blocked_tools 也只覆盖内置 provider，管不到插件工具。
        #   ⇒ 「图片开关开着就别让她画」只能靠 **事后判据**：
        #     本幕已经有工具裸图 ⇒ 不再补图（见 _hook_replier_media_image）。
        if isinstance(tool_defs, list):
            kept_tools: List[Any] = []
            dropped: List[str] = []
            for tool in tool_defs:
                fn = tool.get("function") if isinstance(tool, dict) else None
                if isinstance(fn, dict):
                    name = str(fn.get("name") or "").strip()
                else:
                    name = str(tool.get("name") or "").strip() if isinstance(tool, dict) else ""
                # ★ 2026-12-07「关掉闹钟」（用户拍板）：聊天室里**不许她给自己排日程**。
                #   宿主把「日程到期」当强制唤醒 —— 到点直接把指令塞进她的思考队列，
                #   既不经过插件投递、也不看说话频率 ⇒ 插件的「一幕只说一次」管不到它。
                #   实测 2026-12-07 03:55 私聊：她排了条「按人设待命，暂不发言」，
                #   到点时间设成 1 秒后 ⇒ 反而把她叫起来多说了第二轮。
                #   ⚠️ 这是**从源头不让她排**，不是「排了之后不看」。
                #   ⚠️ 只摘聊天室的（群聊 + 聊天室私聊）；普通聊天照旧。
                #   ⚠️ 已经排在宿主 data/schedules 里**未完成**的条目仍会到期触发
                #     （那条路完全不经过插件），需要时用插件的清理能力删掉。
                if chatroom_stream and name in ("wait", "schedule"):
                    dropped.append(name)
                    continue
                kept_tools.append(tool)
            # ★ 2026-12-09（用户拍板）：**不再摘除记忆检索工具**。
            #   旧 R-22（2026-11-22）：有隐藏窗口就把 query_memory /
            #   query_person_profile 整只摘掉 —— 代价是「回退 2 小时 =
            #   整只麦麦不能翻任何记忆」，属于过度防御。
            #   现在有了精确判据（只读盘点宿主记忆库，知道哪几条来自被抹掉的
            #   时段），改成**保留工具、只过滤它的输出**（planner_processor
            #   第 1.7 步 + 下面 replyer 侧的逐行剔除）。
            #   ⚠️ filter_memory_tools() 函数本身保留未删，本仓库内无调用点。
            if len(kept_tools) != len(tool_defs):
                filtered_tools = kept_tools
                if chatroom_stream:
                    # ⚠️ 说明文字必须**跟着实际摘掉的工具走**，不能把两种理由都写死在
                    #    日志里 —— 否则「已摘除工具」这行永远含 draw_picture 字样，
                    #    看日志/写断言的人会误判成「摘了」（2026-12-14 验收踩过）。
                    _uniq = list(dict.fromkeys(dropped))
                    _why: List[str] = []
                    if any(n in ("wait", "schedule") for n in _uniq):
                        _why.append("wait/schedule=防发言指导被工具调用吞掉+禁排日程")
                    if "draw_picture" in _uniq:
                        _why.append("draw_picture=图片开关开着，生图统一由插件在文字后补")
                    logger.info(
                        "[MaiKnock][聊天室] Planner 已摘除工具：%s（%s，session=%s）",
                        "/".join(_uniq) or "?",
                        "；".join(_why) or "-",
                        session_id[:8],
                    )

        if state is None:
            # 没有时间线状态也要做上面的工具过滤 —— 否则这段根治会"看状态脸色"。
            if filtered_tools is None:
                return {"action": "continue"}
            only_tools = dict(kwargs)
            only_tools["tool_definitions"] = filtered_tools
            return {"action": "continue", "modified_kwargs": only_tools}

        items = kwargs.get("items")
        if not isinstance(items, list) or not items:
            return {"action": "continue"}

        try:
            # ★ 2026-12-27 窗口退役：_f2_state_for 已每轮 clear，插件 hook 路径下
            #   恒无隐藏窗口；下面几个 has_hidden_window 分支只对直接构造状态兜底。
            hidden_index = None
            if state.has_hidden_window():
                hidden_index = self._hidden_memory_index(state)
            res = mk_planner.process_planner_items(
                items,
                is_hidden=state.is_hidden,
                offset_sec=state.offset_sec,
                now_ts=time.time(),
                scrub_schedule=state.has_hidden_window(),
                block_memory_injections=state.has_hidden_window(),
                hidden_memory=hidden_index,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] planner 侧改写失败，本轮放行原样：%r", exc)
            return {"action": "continue"}

        if res.hidden_items or res.relabeled_items:
            logger.info(
                "[MaiKnock] planner 侧改写：%s，时间提示%s",
                res.summary(),
                "已改" if res.current_time_relabeled else "未找到",
            )
        if res.schedule_scrubbed:
            logger.info(
                "[MaiKnock] 已从宿主待办上下文隐藏 %d 条创建于遮蔽期内的日程（T-F04）",
                res.schedule_scrubbed,
            )
        if getattr(res, "memory_filtered", 0):
            logger.info(
                "[MaiKnock] 已精确剔除 %d 条被抹掉时段的记忆条目（R-18b，窗口外记忆全部保留）",
                res.memory_filtered,
            )
        if res.memory_blocked:
            logger.info(
                "[MaiKnock] 已整段屏蔽 %d 条宿主记忆类注入（启发式记忆/人物画像/图片记忆，R-18）",
                res.memory_blocked,
            )
        for w in res.warnings:
            logger.warning("[MaiKnock] planner 侧：%s", w)

        # ---------- 叙事声明注入（历史 机制 3 · R6-12；2026-12-27 已退役）----------
        # _f2_declaration_text 现行恒返回空串 ⇒ 本块正常不执行；保留结构供旧状态兼容。
        # 历史：必须在**遮蔽之后**注入，否则声明会被遮蔽/被倒扫挤出。
        final_items = res.items
        decl_text = self._f2_declaration_text(state)
        if decl_text:
            final_items = mk_decl.inject_declaration(
                final_items,
                decl_text,
                item_id=self._f2_decl_item_id(),
                timestamp=self._f2_now_iso(),
            )
        # 剧情提示词（0.2.3）+「查不到就编」防循环说明（2026-11-30），共用注入器
        final_items = self._f2_inject_memory_guidance(final_items, state, session_id)

        # ---------- ★ 2026-12-09 私聊「必须回应」提示（用户拍板 · B 档）----------
        # 私聊里模型偶尔会选**无参数** wait{} 结束本轮 ⇒ 宿主判 wait:end
        # ⇒ CycleEnd("planner_no_tool_end") ⇒ **本轮彻底没有回复**
        # （2026-12-09 06:12 / 07:07 各复现一次）。
        # 插件早已把 wait/schedule 从工具目录里摘掉，但 wait **压根不在工具声明里**、
        # 宿主照样拦截执行 ⇒ 摘了没用（07:07 那轮日志里明明有「已摘除 wait / schedule」）。
        # ⚠️ 必须放在**所有 inject_declaration 之后** —— 那个注入器会 strip 掉全部带
        #    魔数前缀的 item；这里用 build_declaration_item 直接追加，不走它。
        if mk_chatroom is not None and session_id in (
            getattr(self, "_chatroom_private_session_ids", []) or []
        ):
            try:
                final_items = [
                    *final_items,
                    mk_decl.build_declaration_item(
                        mk_chatroom.privateguard.PRIVATE_MUST_REPLY_TEXT,
                        item_id="maiknock-private-must-reply",
                        timestamp=self._f2_now_iso(),
                    ),
                ]
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 私聊必须回应提示注入失败：%r", exc)

        new_kwargs = dict(kwargs)
        new_kwargs["items"] = final_items
        if filtered_tools is not None:
            new_kwargs["tool_definitions"] = filtered_tools
        return {"action": "continue", "modified_kwargs": new_kwargs}

    def _hidden_memory_index(self, state: Any) -> Optional[Dict[str, Any]]:
        """盘点「被时光机抹掉的那段时间」在宿主记忆库里留下了什么（只读兜底）。

        ★ 现行口径（2026-12-27 窗口退役）：正常回档走全流深清（memory_forget.run_deep）
          + 宿主记录真删 + 清宿主内存上下文，且 `_f2_state_for` 每轮清窗口 ⇒
          插件 hook 路径下 `state.has_hidden_window()` 恒为 False，本函数不会被调用；
          只有直接调用/手工构造带窗口 state 时才会作为 R-18b 兜底过滤的探针来源。

        历史（R-18b，2026-12-09）：当时旧版把宿主三路记忆注入**整段丢**（窗口外合法
        记忆一起没了），改为只读打开宿主记忆库找出窗口内段落，交给 planner_processor
        **逐条精确剔除**。窗口筛选判据见 chatroom/hidden_memory.py 模块头
        （它按旧窗口 (b,u] 逐字段筛，与 memory_forget.collect_all_after 的单点判据
        并不相同；回退清理口径以 run_deep 为准）。

        ⚠️ 读不到 / 出错 ⇒ 返回 None（或 ok=False）⇒ planner 侧退回整段屏蔽，
           与旧行为完全一致（宁多丢不可漏）。
        ⚠️ 窗口不变就复用缓存：窗口是过去时段的固定区间，不会再长出新段落。
        """
        try:
            boundary = float(getattr(state, "boundary_ts", 0.0) or 0.0)
            until = float(getattr(state, "hidden_until_ts", 0.0) or 0.0)
        except (TypeError, ValueError):
            return None
        if boundary <= 0 or until <= boundary:
            return None

        cache = getattr(self, "_hidden_memory_cache", None)
        key = (round(boundary, 3), round(until, 3))
        if isinstance(cache, dict) and cache.get("key") == key:
            return cache.get("value")

        value: Optional[Dict[str, Any]] = None
        _hm = None
        try:
            import importlib as _importlib

            if mk_chatroom is not None:
                _pkg = str(getattr(mk_chatroom, "__name__", "") or "maichat_chatroom")
                _hm = _importlib.import_module("%s.hidden_memory" % _pkg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 隐藏记忆盘点模块不可用，退回整段屏蔽：%r", exc)
            _hm = None
        if _hm is not None:
            try:
                root = self._chatroom_instance_root()
                if root is None:
                    logger.warning("[MaiKnock] 定位不到实例根，退回整段屏蔽")
                else:
                    idx = _hm.build_hidden_memory_index(root, boundary, until)
                    value = idx.as_dict()
                    logger.info(
                        "[MaiKnock][隐藏记忆盘点] ok=%s 窗口内段落探针 %d 条 / claim %d 个 / 画像%s",
                        idx.ok, len(idx.probes), len(idx.claim_ids),
                        "被污染" if idx.profile_dirty else "干净",
                    )
                    if not idx.ok:
                        logger.warning("[MaiKnock][隐藏记忆盘点] %s", idx.reason)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock] 隐藏记忆盘点异常，退回整段屏蔽：%r", exc)
                value = None

        self._hidden_memory_cache = {"key": key, "value": value}
        return value

    @HookHandler(
        "maisaka.replyer.before_request",
        name="maiknock_media_reply_snapshot",
        mode=HookMode.BLOCKING,
        order=HookOrder.EARLY,
        timeout_ms=3000,
    )
    async def _hook_media_reply_snapshot(self, **kwargs: Any) -> Dict[str, Any]:
        """在回复启动时冻结行内媒体开关，后续 Hook 不得把新设置倒灌进当前回复。

        图片/语音开关的定义是「下一次回复建议」。只在 after_response 读取开关会有竞态：
        用户在本轮生成期间点击，后置 Hook 就可能把开关立刻消费到当前轮。这里在
        before_request 记录本轮的 (scene, image_on, voice_on)，供语音与图片 Hook 复用。
        """
        session_id = str(kwargs.get("session_id") or "")
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        if not session_id or not bot_id:
            return {"action": "continue"}
        # ★ 2026-12-25：回复启动前先把「发送瞬间冻结的幕快照」刷进缓存 ——
        #   用户刚改开关就发送（<1 秒）时旧缓存可能还停在上一幕，不能拿上一幕的值。
        if self._chatroom_session_maybe_media_target(session_id):
            try:
                await asyncio.wait_for(self._chatroom_refresh_media_cache(), timeout=2.0)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[MaiKnock][媒体开关] 回复启动前刷新快照失败（沿用现有缓存）：%r", exc
                )
        key = f"{session_id}::{bot_id}"
        pref = self._chatroom_media_pref(session_id, bot_id)
        scene = str(pref.get("scene_id") or "") or self._chatroom_scene_id(session_id)
        # Hook 覆盖整个宿主：插件外的宿主私聊/群聊没有媒体目标快照，必须放行且不留快照。
        if not pref.get("scope_id"):
            return {"action": "continue"}
        snapshots = getattr(self, "_chatroom_media_reply_snapshots", None)
        if not isinstance(snapshots, dict):
            snapshots = {}
        existing = snapshots.get(key)
        # 同一幕内可能有模型重试/工具续跑；保留第一次请求快照，不读入回复期间的新设置。
        # ⚠️ 2026-12-23：scene 为空时绝不能判「同一幕」——否则 "" == "" 恒真，
        #    该会话会永远复用第一份旧快照（幕窗口还没刷到 / 查不到幕时的兜底）。
        if isinstance(existing, dict) and scene and str(existing.get("scene") or "") == scene:
            return {"action": "continue"}
        snapshots[key] = {
            "scene": scene,
            "image_on": bool(pref.get("image_on")),
            "voice_on": bool(pref.get("voice_on")),
            "voice_forced": bool(pref.get("voice_forced")),
            "captured_at": time.time(),
        }
        if len(snapshots) > 128:
            # 字典保留最近一批；避免长时间运行的私聊 session 快照无界累积。
            snapshots = dict(list(snapshots.items())[-64:])
        self._chatroom_media_reply_snapshots = snapshots
        return {"action": "continue"}

    def _chatroom_media_pref_for_reply(self, session_id: str, bot_id: str) -> Dict[str, Any]:
        """取本轮启动时冻结的媒体偏好；旧宿主路径无快照时兼容读取当前缓存。"""
        key = f"{session_id}::{bot_id}"
        snapshot = (getattr(self, "_chatroom_media_reply_snapshots", None) or {}).get(key)
        if isinstance(snapshot, dict):
            pref = dict(snapshot)
            pref["snapshot"] = True
            return pref
        pref = self._chatroom_media_pref(session_id, bot_id)
        pref["snapshot"] = False
        return pref

    def _chatroom_session_maybe_media_target(self, session_id: str) -> bool:
        """这条会话是否可能属于聊天室（用于回复前只对聊天室刷媒体快照）。"""
        sid = str(session_id or "")
        if not sid:
            return False
        if sid in (getattr(self, "_chatroom_sessions_cache", None) or {}):
            return True
        if sid in (getattr(self, "_chatroom_private_session_ids", None) or []):
            return True
        cache = getattr(self, "_chatroom_media_cache", None) or {}
        prefix = f"{sid}::"
        return any(str(k).startswith(prefix) for k in cache)

    def _is_chatroom_media_session(self, session_id: str, bot_id: str = "") -> bool:
        """来源硬门槛：这条会话是不是**麦麦聊天室**自己的会话。

        ★ 2026-12-20：不拿「有没有 session_id」当来源判据 —— 那是所有聊天
          （真 QQ 群、真私聊）都有的通用标识，撞号就会误伤。改用聊天室
          **特有**的标识：聊天室的会话号由插件按 ``webui`` 平台 +
          ``webui_virtual_group_<房间>`` 虚拟群自己算出（chatroom/identity.py），
          普通 QQ 群 / 真私聊的会话号根本不在这张表里。

          白名单缓存 ``_chatroom_media_cache`` 由后台循环从聊天室账本的房间 /
          私聊线程实时刷新（_chatroom_refresh_media_cache），键 ``session_id::bot_id``。
          命中 = 聊天室自己的会话；缓存没刷到时保守判 False（宁可不出，绝不外溢）。
        """
        sid = str(session_id or "")
        if not sid:
            return False
        cache = getattr(self, "_chatroom_media_cache", None) or {}
        if not cache:
            return False
        if bot_id:
            return f"{sid}::{bot_id}" in cache
        prefix = f"{sid}::"
        return any(str(k).startswith(prefix) for k in cache)

    @HookHandler(
        "maisaka.replyer.before_model_request",
        name="maiknock_replier_timeline",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_replier_timeline(self, **kwargs):
        """replyer 侧（1.4.8 唯一路径）：**先遮蔽 → 后 relabel**（blob）。

        ⚠️ **顺序不能换**（R6-28）：块边界靠**未改写的** `[HH:MM:SS]` 识别；
        先 relabel 就切不出块 ⇒ **遮蔽彻底失效**。
        """
        if mk_blob is None or mk_matcher is None or tl is None:
            return {"action": "continue"}
        # 按流隔离（2026-11-30）：先取会话 id 再取状态（原实现先取状态后取 id）
        stream_id = str(kwargs.get("session_id") or "")
        state = await self._f2_state_for(stream_id)
        if state is None:
            return {"action": "continue"}

        items = kwargs.get("items")
        if not isinstance(items, list) or not items:
            return {"action": "continue"}

        reply_message_id = str(kwargs.get("reply_message_id") or "")

        # ---------- R-22b（复测更正报告 2026-11-22 15:00；2026-12-09 改逐行剔除）----------
        # `query_memory` 的检索结果会被宿主构造成以
        # 【长期记忆检索结果-内部参考】开头的独立 item 透传给 replyer
        # （query_memory.py:146/335）。
        # ★ 现行（2026-12-09 起）：不再整条剔除——按 hidden_memory 探针逐行精确剔除，
        #   窗口外结果原样保留；读不到记忆库才置空/整条剔除兜底（见下方代码）。
        # ★ 2026-12-27 窗口退役：_f2_state_for 每条流先 clear_hidden_window ⇒
        #   插件 hook 路径下 state.has_hidden_window() 恒 False，本段仅直接构造状态兜底。
        # ⚠️ startswith 判定（与 planner 侧同一纪律），防误删正文提及标记的消息。
        # ⚠️ 必须放在 blob 查找之前 —— 没有 blob 时也会提前 return，不能漏拦。
        new_items = None
        if state.has_hidden_window():
            # ★ 2026-12-09：不再「整条剔除」，改成**逐行精确剔除**——
            #   只删命中「被抹掉时段记忆段落」的那几行，窗口外的检索结果原样保留。
            #   ⚠️ 读不到记忆库（探针为空 / ok=False）⇒ 退回整条剔除（保守兜底，
            #      与 0.2.1 起的旧行为一致）。
            probes_r: List[str] = []
            precise_r = False
            try:
                idx_r = self._hidden_memory_index(state)
                if isinstance(idx_r, dict) and idx_r.get("ok"):
                    probes_r = [
                        str(p) for p in (idx_r.get("probes") or []) if str(p or "").strip()
                    ]
                    obs_r = [
                        str(p)
                        for p in (idx_r.get("observation_probes") or [])
                        if str(p or "").strip()
                    ]
                    if "__READ_FAILED__" not in obs_r:
                        probes_r = probes_r + obs_r
                        precise_r = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock] replyer 侧取记忆探针失败：%r", exc)
                precise_r = False

            kept_items = []
            ref_dropped = 0
            ref_filtered = 0
            ref_blanked = 0
            _BLANK = "（这一段内容已不在记忆里）"
            for it in items:
                if isinstance(it, dict):
                    _it_type = str(it.get("item_type") or it.get("type") or "")
                    _is_tool_out = (
                        _it_type == "FunctionCallOutputItem" or "ToolResult" in _it_type
                    )
                    # ⚠️ 工具结果正文在顶层 output 字段（没有 parts）
                    _has_output = isinstance(it.get("output"), str)
                    t = _mk_item_text(it)
                    body = it.get("output") if (_is_tool_out and _has_output) else t
                    if body and body.lstrip().startswith(
                        mk_planner.REPLYER_MEMORY_REFERENCE_MARKER
                    ):
                        if not precise_r:
                            # 保守兜底：读不到记忆库 ⇒ 内容置空
                            # ⚠️ 工具输出**绝不整条丢**（会破坏 call/output 配对）
                            if _is_tool_out and _has_output:
                                q = dict(it)
                                q["output"] = _BLANK
                                kept_items.append(q)
                                ref_blanked += 1
                                continue
                            ref_dropped += 1
                            continue
                        new_t, dropped = mk_planner._filter_memory_lines(body, probes_r)
                        if dropped:
                            ref_filtered += dropped
                        if not mk_planner._memory_body_left(
                            new_t, mk_planner.REPLYER_MEMORY_REFERENCE_MARKER
                        ):
                            if _is_tool_out and _has_output:
                                q = dict(it)
                                q["output"] = _BLANK
                                kept_items.append(q)
                                ref_blanked += 1
                                continue
                            ref_dropped += 1
                            continue
                        if dropped:
                            if _is_tool_out and _has_output:
                                q = dict(it)
                                q["output"] = new_t
                                kept_items.append(q)
                            else:
                                kept_items.append(_mk_replace_item_text(it, new_t))
                            continue
                kept_items.append(it)
            if ref_dropped or ref_filtered or ref_blanked:
                items = kept_items
                new_items = kept_items
                if ref_filtered:
                    logger.info(
                        "[MaiKnock] replyer 侧精确剔除 %d 行被抹掉时段的记忆检索结果（R-22b 改）",
                        ref_filtered,
                    )
                if ref_blanked:
                    logger.info(
                        "[MaiKnock] replyer 侧置空 %d 条记忆检索结果（内容不在记忆里）",
                        ref_blanked,
                    )
                if ref_dropped:
                    logger.info(
                        "[MaiKnock] 已屏蔽 %d 条长期记忆检索结果透传（R-22b）", ref_dropped
                    )

        # 找出承载 blob 的 UserMessageItem（replyer 侧历史恒为一块 blob）
        # ⚠️ 必须用**正则**判断，不能用字面量 "[HH:MM:SS]" —— 实际内容是
        # `[16:50:07]` 这种真实时刻，字面量匹配**永远不中**（23:10 实测踩过：
        # replyer 侧 hook 静默跳过，planner 侧却正常）。
        target_idx = -1
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            if item.get("item_type") != "UserMessageItem":
                continue
            text = _mk_item_text(item)
            if _MK_BLOCK_START_RE.search(text):
                target_idx = i
                break
        def _continue_with_filtered() -> Dict[str, Any]:
            """R-22b 已剔除记忆透传时的提前返回：必须把过滤后的 items 回传。"""
            if new_items is not None:
                return {"action": "continue", "modified_kwargs": {**dict(kwargs), "items": new_items}}
            return {"action": "continue"}

        if target_idx < 0:
            return _continue_with_filtered()

        # T-C06：先切块，再按「未匹配块数」判据迭代扩窗取候选集
        blocks = mk_matcher.split_blob(text) if mk_matcher else []
        cands = await self._f2_fetch_candidates(stream_id, blocks or None)
        if not cands:
            return _continue_with_filtered()

        item = items[target_idx]
        text = _mk_item_text(item)
        try:
            res = mk_blob.process_blob(
                text,
                cands,
                is_hidden=state.is_hidden,
                offset_sec=state.offset_sec,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] replyer 侧改写失败，本轮放行原样：%r", exc)
            return _continue_with_filtered()

        if res.hidden_blocks or res.relabeled_blocks or res.current_time_relabeled:
            logger.info(
                "[MaiKnock] replyer 侧改写：%s，时间提示%s",
                res.summary(),
                "已改" if res.current_time_relabeled else "未找到",
            )
        for w in res.warnings:
            logger.warning("[MaiKnock] replyer 侧：%s", w)

        new_items = list(items)
        new_items[target_idx] = _mk_replace_item_text(item, res.text)

        # ---------- R6-17：工具结果文本里的第三种载体 ----------
        # `HH:MM:SS[msg_id:…][说话人]正文`（宿主 `history.py:41` 产出）
        # ⚠️ **只在 replyer 侧做** —— 那边本来就要调 get_recent 拿候选集，
        #    planner 侧为省一次查询（hook 超时只有 6000ms）不做。
        try:
            msg_id_ts = mk_matcher.build_msg_id_ts(cands)
            new_items, tool_fixed = _f2_relabel_tool_outputs(
                new_items, msg_id_ts, state.offset_sec
            )
            if tool_fixed:
                logger.info(
                    "[MaiKnock] replyer 侧：工具结果第三种载体已 relabel %d 处", tool_fixed
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 工具结果 relabel 失败（本项跳过）：%r", exc)

        # ---------- 叙事声明注入（历史 机制 3 · R6-12；2026-12-27 已退役）----------
        # _f2_declaration_text 现行恒返回空串 ⇒ 本块正常不执行；保留结构供旧状态兼容。
        # 历史：replyer 侧当时也必须注入 —— 上下文里 `InternalContextMessage` 会被
        # `_is_replyer_filtered_history_message`（`maisaka_generator_base.py:663-669`）滤掉，
        # 不注入则声明只到 planner、到不了 replyer（R6-12 的原始问题）。
        decl_text = self._f2_declaration_text(state)
        if decl_text:
            new_items = mk_decl.inject_declaration(
                new_items,
                decl_text,
                item_id=self._f2_decl_item_id(),
                timestamp=self._f2_now_iso(),
            )
        # 剧情提示词 +「查不到就编」防循环说明（2026-11-30），与 planner 侧共用注入器
        new_items = self._f2_inject_memory_guidance(new_items, state, stream_id)

        new_kwargs = dict(kwargs)
        new_kwargs["items"] = new_items
        return {"action": "continue", "modified_kwargs": new_kwargs}

    # ------------------------------------------------------------------
    # 傀儡 Bot「永远只读不回」（2026-12-12 用户拍板）
    #
    # ⚠️ **为什么群聊已经有两道防线，这里还要第三道**：
    #    群聊侧靠「排阵剔除 + 投递层取消台词单」已经不会多嘴，
    #    但**私聊流**（傀儡作为对端被私聊）和「麦麦找你」（她主动找你）
    #    走的是宿主的**自然回复**链路，根本不经过排阵 ⇒ 那两条防线管不到。
    #    宿主在 ``maisaka.replyer.before_request`` 提供了 ``action=abort``
    #    （``chat_loop_service.py`` 的 HookSpec 里 ``allow_abort=True``），
    #    abort 之后本轮**不产生任何可见回复**（reply 工具只拿到一条
    #    「本次操作被插件主动拦截」的工具结果，宿主不会替她补话）。
    #
    # ⚠️ **放行 ``plugin.replyer``**：那是插件自己触发的生成（「替我想」），
    #    傀儡在这里是**替用户想一句**，不是自己接话 ⇒ 拦了就废了这个功能。
    # ------------------------------------------------------------------

    @HookHandler(
        "maisaka.replyer.before_request",
        name="maiknock_puppet_mute",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
        timeout_ms=3000,
    )
    async def _hook_puppet_mute(self, **kwargs):
        """傀儡 Bot：自然回复一律拦掉（她永远只读不回）——**仅限插件内聊天流**。

        ★ 2026-12-15 修（用户实测）：原先只判「我是不是傀儡」+ request_type，
        没有判「这条消息是不是聊天室插件的流」⇒ 傀儡标记（全局）把影响力
        传播到插件外：用户在**宿主私聊**里发消息，Bot1 也被静音不回。
        现按「覆盖所有**插件内**聊天流」口径：只有会话属于插件内流
        （虚拟群 + 私聊流，判据复用分段守卫同款缓存）才应用静音；
        **插件外的宿主私聊一律放行**，不归聊天室插件管。
        """
        if not getattr(self, "_chatroom_am_puppet", False):
            return {"action": "continue"}
        # ★ 先判流归属：非插件内聊天流 ⇒ 本插件无权干预，直接放行。
        session_id = str(kwargs.get("session_id") or "")
        if not session_id:
            return {"action": "continue"}
        try:
            room_sessions = self._chatroom_room_sessions() or {}
            private_sids = list(getattr(self, "_chatroom_private_session_ids", []) or [])
            in_plugin = session_id in set(room_sessions) or session_id in set(private_sids)
        except Exception:  # noqa: BLE001
            in_plugin = False
        if not in_plugin:
            return {"action": "continue"}
        request_type = str(kwargs.get("request_type") or "")
        try:
            should_abort = mk_chatroom.should_abort_reply(request_type)
        except Exception:  # noqa: BLE001
            should_abort = True
        if not should_abort:
            return {"action": "continue"}
        logger.info(
            "[MaiKnock][傀儡] 拦下本次自然回复（发言权归用户）：request_type=%s session=%s",
            request_type or "（空）",
            str(kwargs.get("session_id") or "")[:12],
        )
        return {
            "action": "abort",
            "custom_result": {"reason": "傀儡 Bot：发言权归用户（只读不回）"},
        }

    # ------------------------------------------------------------------
    # 小说体风格守卫（规格 §3.1 / §3.3 / §3.7）
    #
    # 三段式契约：【】内心 / （）环境动作 / 裸文本口头语言。
    # 两个 hook（时间线的两个不动）：
    #   * before_model_request —— 注入契约（本 handler 名必须按字母序排在
    #     `maiknock_replier_timeline` 之后：r < s；改名即翻车，见模块头 0.3.0 说明）
    #   * after_response —— 缺块打回重生（插件侧上限 1 次）/ 格式问题代码改写
    # ⚠️ 返回协议一律 {"action": "continue", "modified_kwargs": {...}}——
    #    裸 {"response": ...} / {"retry": ...} 会被宿主静默丢弃（hook_dispatcher.py:548/619-621）。
    # ------------------------------------------------------------------

    async def _f4_gate(self, session_id: str) -> Optional[Dict[str, Any]]:
        """闸门：模块可用 + 配置启用 ⇒ 返回 [style_guard] 配置段；否则 None。

        0.3.3 起**对所有聊天全量生效**（PM 拍板：受管清单是「麦麦聊天室」插件的事，
        内核不该管生效范围）——不再按 session 过滤。
        ⚠️ 配置只走 _plugin_config()（内部 config.get_plugin）——禁用 ctx.config.get，
        那读的是宿主全局主配置（早期踩过的坑，plugin.py:778-797）。
        """
        if mk_style_guard is None:
            return None
        try:
            cfg = await self._plugin_config()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 配置读取失败，本轮守卫不生效：%r", exc)
            return None
        sg = cfg.get("reply_format") if isinstance(cfg, dict) else None
        if not isinstance(sg, dict):
            sg = cfg.get("style_guard") if isinstance(cfg, dict) else None  # 兼容合并前的旧配置节
        if not isinstance(sg, dict) or not bool(sg.get("enabled", True)):
            return None
        # F-12（0.2.3 回归轮坐实·P1）：宿主段可能陈旧且永不刷新（watchfiles 丢
        # 变更通知时 on_config_update 不触发）⇒ 开关真值一律以原始 config.toml
        # 为准合成：原文新键 > 旧版 blocks 接管 > 宿主段兜底。mtime 没变只付
        # 一次 stat 的开销，宿主缓存陈旧与否不再影响开关
        return self._effective_style_guard(sg)

    def _raw_style_guard(self) -> Optional[Dict[str, Any]]:
        """读原始 config.toml 的 [reply_format] 段（mtime 指纹缓存，F-12 真值来源）。

        旧版 [style_guard] 段作为兜底，保证合并配置节前写的配置仍生效。

        返回值语义：dict = 文件里的 [reply_format]（可能为空 dict = 段不存在/解析失败）；
        None = config.toml 缺失或不可 stat。读失败会缓存 ``(mtime, {})`` 避免刷屏，
        mtime 一变自然重试。

        ⚠️ 本函数是开关真值的唯一来源（F-12）——任何读失败都意味着真值路径
        走不通、症状与「宿主缓存陈旧」一模一样，**一律 error 级喊出来**（F-14），
        不允许静默回退宿主段。
        """
        path = Path(__file__).parent / "config.toml"
        # ★ 2026-12-26：由 (mtime_ns, size) 改为内容指纹，同长度改动也能立刻识别。
        mtime = _file_content_stamp(path)
        if mtime is None:
            self._f4_raw_cache = None
            return None
        # 2026-12-23：控制台字段（reply_format 白名单键）以共享存储为准；
        # 缓存签名同时盯本地 config.toml 与共享存储，两者任一变化都重读。
        store_path = self._console_store_path()
        store_stamp = self._console_store_stamp(store_path)
        sig = (mtime, store_stamp)
        cached = self._f4_raw_cache
        if cached is not None and cached[0] == sig:
            return cached[1]
        if tomllib is None:
            # F-14：解析器不可用（Python < 3.11 且没装 tomli）——真值路径整体
            # 走不通，必须 error 级提示，不允许被 except 链静默吞掉
            logger.error(
                "[MaiKnock] 无可用 TOML 解析器（需 Python 3.11+ 的 tomllib，或 pip 安装 tomli），"
                "开关真值回退宿主段——请尽快补齐解析器"
            )
            self._f4_raw_cache = (sig, {})
            return {}
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._f4_raw_cache = None
            return None
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "[MaiKnock] 读取原始 config.toml 失败，开关真值回退宿主段（症状"
                "与宿主缓存陈旧相同，务必排查）：%r",
                exc,
            )
            self._f4_raw_cache = (sig, {})
            return {}
        sg = raw.get("reply_format")
        if not isinstance(sg, dict):
            sg = raw.get("style_guard")  # 兼容合并前的旧配置节
        if not isinstance(sg, dict):
            sg = {}
        try:
            sections = self._console_store_sections()
            shared_rf = sections.get("reply_format") if isinstance(sections, dict) else None
            if isinstance(shared_rf, dict) and shared_rf:
                sg = {**sg, **shared_rf}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 读取共享控制台配置失败（风格守卫回退本地值）：%r", exc)
        self._f4_raw_cache = (sig, sg)
        return sg

    def _effective_style_guard(self, host_sg: Dict[str, Any]) -> Dict[str, Any]:
        """合成真值——**原始 config.toml 优先，宿主段兜底**（F-12 同源扩展）。

        ★ 2026-12-10：**[reply_format.format] 子段也以原始 config.toml 为准**。
        理由与开关完全一样：宿主 `config.get_plugin` 给的是它自己读文件后的缓存段，
        watchfiles 丢变更通知时那份缓存**陈旧是永久的** ⇒ 用户在 config.toml 里写的
        `format.max_retries` 会被陈旧值吃掉，症状是「改了配置却不生效」。
        """
        merged = self._effective_style_guard_inner(host_sg)
        raw = self._raw_style_guard()
        raw_fmt = raw.get("format") if isinstance(raw, dict) else None
        if isinstance(raw_fmt, dict):
            base = dict(merged)
            host_fmt = host_sg.get("format") if isinstance(host_sg.get("format"), dict) else {}
            base["format"] = {**host_fmt, **raw_fmt}
            return base
        return merged

    def _effective_style_guard_inner(self, host_sg: Dict[str, Any]) -> Dict[str, Any]:
        """合成开关真值——**原始 config.toml 优先，宿主段兜底**（F-12）。

        优先级（0.2.3 回归轮拍板，同时闭合 F-10 / F-11 / F-12）：
          1. 原文写了新键（内心想法/动作环境）→ 以原文为准（用户亲手写的才是真相；
             缺的那侧按规格缺省 True，不吃陈旧宿主段的 legacy 值）；
          2. 原文只有旧版 [style_guard.blocks] → 用 blocks 旧键接管（F-10 场景）；
          3. 原文读不到 / 没有 [style_guard] 段 → 回退宿主段（尽力而为）。
        """
        raw = self._raw_style_guard()
        if not raw:
            return host_sg
        if "内心想法" in raw or "动作环境" in raw:
            merged = dict(host_sg)
            merged["内心想法"] = bool(raw.get("内心想法", True))
            merged["动作环境"] = bool(raw.get("动作环境", True))
            return merged
        blocks = raw.get("blocks")
        if isinstance(blocks, dict) and (
            "inner_enabled" in blocks or "action_enabled" in blocks
        ):
            overrides: Dict[str, bool] = {}
            if "inner_enabled" in blocks:
                overrides["内心想法"] = bool(blocks["inner_enabled"])
            if "action_enabled" in blocks:
                overrides["动作环境"] = bool(blocks["action_enabled"])
            key = (overrides.get("内心想法"), overrides.get("动作环境"))
            if self._f4_legacy_warn_key != key:
                self._f4_legacy_warn_key = key
                logger.warning(
                    "[MaiKnock] 开关真值取自旧版 [style_guard.blocks]（原始 config.toml）："
                    "内心想法=%s 动作/环境=%s。在 WebUI 配置页保存一次即可彻底迁移成新格式",
                    key[0], key[1],
                )
            return {**host_sg, **overrides}
        return host_sg

    @staticmethod
    def _f4_blocks(sg: Dict[str, Any]) -> "tuple[bool, bool]":
        """取两大块开关（缺省 true，规格 §1.2）。"""
        # F-12 订正：宿主 config.get_plugin 返回的是它读文件后的**缓存段**（保留
        # blocks、缺失新键不填默认值，且可能永久陈旧）⇒ 上面的 legacy 回退对宿主段
        # 也可能真的走到。_f4_gate 传入的 sg 已由 _effective_style_guard 以原始
        # config.toml 为准合成；这里的回退只是最后一道保险
        legacy = sg.get("blocks") if isinstance(sg.get("blocks"), dict) else {}
        return (
            bool(sg.get("内心想法", legacy.get("inner_enabled", True))),
            bool(sg.get("动作环境", legacy.get("action_enabled", True))),
        )

    @HookHandler(
        "maisaka.replyer.before_model_request",
        name="maiknock_style_guard",  # ⚠️ 字母序排在 maiknock_replier_timeline 之后，改名即翻车
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_replier_style_contract(self, **kwargs):
        """请求前：向 items 末尾注入三段式契约（按开关动态生成，注入幂等）。"""
        session_id = str(kwargs.get("session_id") or "")
        sg = await self._f4_gate(session_id)
        if sg is None:
            return {"action": "continue"}
        items = kwargs.get("items")
        if not isinstance(items, list) or not items:
            return {"action": "continue"}
        inner_enabled, action_enabled = self._f4_blocks(sg)
        contract = mk_style_guard.build_contract(inner_enabled, action_enabled)
        # ⚠️ 表情包被动能力（2026-11-30）：passive_replyer 下 reply 工具被隐藏，
        #    Planner 会误以为「没有表情包功能」并写进发言指导，带偏整条回复。
        #    这里在正文契约末尾补一句纠偏——对所有聊天流生效（内核全量生效，不按会话过滤）。
        #    不承诺每句都发（扩展 description 与宿主 prompt 都有克制条款）。
        contract = contract + (
            # 2026-12-09：原「表情包是你的自然表达能力：想表达情绪时正常表达
            # 即可」在实测里把「表达情绪」和「发表情包」绑成了条件反射——
            # 补充器 15/15 轮点选、94% 回复带图。改成克制表述；发送频率由
            # chatroom_emoji_ext 的硬概率闸门（emoji_probability）控制。
            "\n表情包只在情绪确实强烈、且画面非常贴合时偶尔用一张，"
            "大多数回复只说话就好，不要每句都带表情。"
            "不要说『我没有表情包功能』『发不出去』这类话。"
            # 聊天历史里旧回复末尾的裸 `[表情包]` 是附件图注的呈现物，
            # 模型会照抄进新正文 ⇒ 宿主聊天流和账本都露出机械尾巴。
            "\n不要在正文里写 `[表情包]`、`[表情包: 标签]` 之类的方括号占位符，"
            "那些是系统标记不是台词；你只管说话。"
            # 2026-12-10：中夹英治理（提示词层软约束）。
            # 实测样本：动作里「手指headed在盘沿」、内心里「but 不能让他得意」——
            # 中文句子里嵌孤零零的英文单词。宿主 system prompt 与人格配置都无
            # 语言约束，模型无依可循。这里正面给替代词（用中文词说出来），
            # 不只说「禁止」，避免重蹈表情包抽象禁令无效的覆辙。
            "\n台词、【】里的内心想法、（）里的动作描写，全部用自然的中文表达，"
            "不要在中文句子里夹英文单词；想说 but / headed 这类意思时，"
            "直接用『可是』『不过』『朝』『往』等中文词说出来。"
        )
        new_items = mk_style_guard.inject_contract(items, contract, timestamp=self._f2_now_iso())
        logger.info(
            "[MaiKnock] 契约已注入 session=%s（inner=%s action=%s）",
            session_id[:12] or "（空）", inner_enabled, action_enabled,
        )
        # ⚠️ 必须复制整份 kwargs 再改 items——只回 {"items": ...} 会丢
        #    item_schema_version 等字段（协议校验整包丢弃且只打一条 warning）
        new_kwargs = dict(kwargs)
        new_kwargs["items"] = new_items
        return {"action": "continue", "modified_kwargs": new_kwargs}

    # ── 媒体开关（生图 / 生语音，2026-12-08）───────────────────────────
    #    聊天室插件只当「上级」：这里**只做 yes/no**，
    #    真正的执行交给下游插件（TTS 语音 / 绘卷生图）。

    def _chatroom_media_probability(self, key: str, default: float) -> float:
        """同步读控制台共享存储里的媒体概率（2026-12-23 起以共享存储为准）。

        共享存储缺失或该键不存在时回退本地 config.toml（兼容旧环境）。
        """
        try:
            sections = self._console_store_sections()
            section = sections.get("chatroom") if isinstance(sections, dict) else None
            if isinstance(section, dict) and key in section:
                return float(section.get(key, default))
        except Exception:  # noqa: BLE001
            pass
        path = Path(__file__).resolve().parent / "config.toml"
        try:
            # ★ 2026-12-26：由 mtime 改为内容指纹，同长度改动也能立刻识别。
            stamp = _file_content_stamp(path)
            cache = getattr(self, "_media_probability_cache", None) or {}
            hit = cache.get(key)
            if stamp is not None and isinstance(hit, tuple) and hit[0] == stamp:
                return float(hit[1])
            with path.open("rb") as fp:
                raw_cfg = tomllib.load(fp)
            section = raw_cfg.get("chatroom") if isinstance(raw_cfg, dict) else None
            raw = (section or {}).get(key, default)
            value = float(raw)
            cache[key] = (stamp, value)
            self._media_probability_cache = cache
            return value
        except Exception:  # noqa: BLE001
            return float(default)

    def _chatroom_media_pref(
        self, session_id: str, bot_id: str, scene_at_override: str = "",
    ) -> Dict[str, Any]:
        """读「这条聊天流 × 这个 Bot」**本幕开始时**的媒体开关（只读缓存）。

        ⚠️ Hook 里不能读账本（同步 SQLite 会阻塞整个插件）⇒ 靠后台回读循环
        把快照刷进 _chatroom_media_cache。

        ★ 2026-12-16 用户拍板：行内「图片 / 语音」按钮 = **下一次回复的建议**，
        不是「这一幕正在回复的要求」。账本里的 stream_pref.updated_at 若晚于
        本幕第一条消息（segment.created_at），说明开关是本幕开始后才打开的，
        必须留到下一幕生效，不能把已经跑起来的这一轮改成语音/配图。


        """
        if not session_id or not bot_id:
            return {}
        cache = getattr(self, "_chatroom_media_cache", None) or {}
        item = cache.get(f"{session_id}::{bot_id}")
        if not isinstance(item, dict):
            return {}
        pref = dict(item)
        if pref.get("has_frozen_snapshot"):
            # 2026-12-25：本幕冻结快照优先 —— 发送消息那一刻是开就一直携带到本轮结束，
            #   途中关闭不改本轮；发送时是关则本轮不因途中打开而追认。
            pref["image_on"] = pref.get("frozen_image_on", pref.get("image_on", 0))
            pref["voice_on"] = pref.get("frozen_voice_on", pref.get("voice_on", 0))
        else:
            updated_at = str(pref.get("updated_at") or "")
            scene_at = str(scene_at_override or pref.get("scene_at") or "")
            changed_after_scene = False
            if updated_at and scene_at:
                try:
                    updated_dt = time.strptime(updated_at[:19], "%Y-%m-%d %H:%M:%S")
                    scene_dt = time.strptime(scene_at[:19], "%Y-%m-%d %H:%M:%S")
                    changed_after_scene = updated_dt > scene_dt
                except (TypeError, ValueError):
                    # 时间戳格式未知时按“尚未判定延后”处理，兼容旧缓存。
                    changed_after_scene = False
            if changed_after_scene:
                logger.info(
                    "[MaiKnock][媒体开关] 开关晚于本幕开始 ⇒ 留到下一次回复（session=%s 幕起=%s 开关改=%s）",
                    session_id[:12], scene_at, updated_at,
                )
                # ★ 2026-12-17：概率闸门不改变这条语义 —— 行内按钮仍是「下一次回复的建议」，
                #   本幕新开的开关（含概率 1）也不回头影响已经跑起来的这一轮。
                return {
                    "scope_id": str(pref.get("scope_id") or ""),
                    "image_on": False, "voice_on": False, "deferred": True,
                }

        # ★ 2026-12-22：行内三挡 0=默认(按概率抽样) / 1=开启(必生成) / 2=关闭(永不生成)。
        #   全局 p=1 强制开（覆盖单 Bot 关闭）、p=0 强制关；中间档按三挡生效（本幕固定随机数）。
        mp = getattr(mk_chatroom, "media_probability", None) if mk_chatroom is not None else None
        if mp is not None:
            scene = (
                str(pref.get("scene_id") or "")
                or self._chatroom_scene_id(session_id) or session_id
            )
            roll_key = f"{session_id}::{scene}::{bot_id}"
            rolls = getattr(self, "_chatroom_media_prob_rolls", None) or {}
            entry = rolls.get(roll_key)
            if not isinstance(entry, dict):
                entry = {"image": random.random(), "voice": random.random()}
                rolls[roll_key] = entry
                if len(rolls) > 64:
                    rolls = dict(list(rolls.items())[-32:])
                self._chatroom_media_prob_rolls = rolls
            for field, key, default, roll_field in (
                ("image_on", "image_probability", 0.05, "image"),
                ("voice_on", "voice_probability", 0.2, "voice"),
            ):
                # 黄字 = 该流强制开（STATE_ON）或全局概率 1；只有黄字才禁止回退。
                probability = self._chatroom_media_probability(key, default)
                forced = mp.display_state(
                    probability, pref.get(field), default,
                ) == mp.STATE_ON
                # 输出 bool（给 hook 判"这一条要不要生成"）；输入三挡整数不能被 bool() 压扁。
                pref[field] = bool(mp.effective_media_on(
                    probability, mp.normalize_state(pref.get(field)), entry.get(roll_field), default,
                ))
                if field == "voice_on":
                    pref["voice_forced"] = bool(forced) and pref[field]
        # ★ 2026-12-20：没配生图模型的 Bot，图片概率固定为 0%（行内按钮也被前端禁用）
        image_configured = getattr(self, "_chatroom_image_configured", None) or {}
        if not image_configured.get(str(bot_id), False):
            pref["image_on"] = False
        return pref

    # ── 跨 Bot 媒体生成闸门（2026-12-15）────────────────────────────────
    #    多 Bot 共用一个下游 API Key（RunningHub / TTS）⇒ 同时生图/语音会撞
    #    账号级并发上限（如 RunningHub 421/1520）。用共享账本做跨进程排队闸门。

    def _chatroom_media_gate_mgr(self):
        """拿本进程的 MediaGate 管理器（惰性建；账本/子包没就绪返回 None）。"""
        if mk_chatroom is None:
            return None
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None:
            return None
        mgr = getattr(self, "_chatroom_media_gate_manager", None)
        if mgr is None or getattr(mgr, "ledger", None) is not ledger:
            gate_mod = getattr(mk_chatroom, "media_gate", None)
            if gate_mod is None:
                return None
            mgr = gate_mod.MediaGate(
                ledger,
                bot_id=str(getattr(self, "_chatroom_bot_id", "") or ""),
                log=logger,
            )
            self._chatroom_media_gate_manager = mgr
        return mgr

    def _chatroom_media_gate_settings(self, gate: str) -> Tuple[int, float]:
        """(并发槽数, 最长等待秒数)。配置键（[chatroom]，都可省略）：

        - ``media_gate_image_limit``（默认 1）/ ``media_gate_voice_limit``（默认 10）
        - ``media_gate_image_wait_seconds``（默认 150）/ ``media_gate_voice_wait_seconds``（默认 30）
        """
        cfg = getattr(self, "_chatroom_cfg_cache", None) or {}
        gate_mod = getattr(mk_chatroom, "media_gate", None) if mk_chatroom is not None else None
        if str(gate or "") == "voice":
            default_wait = float(getattr(gate_mod, "DEFAULT_WAIT_VOICE", 30.0))
            default_limit = int(getattr(gate_mod, "DEFAULT_VOICE_LIMIT", 10))
            limit_key, wait_key = "media_gate_voice_limit", "media_gate_voice_wait_seconds"
        else:
            default_wait = float(getattr(gate_mod, "DEFAULT_WAIT_IMAGE", 150.0))
            default_limit = int(getattr(gate_mod, "DEFAULT_LIMIT", 1))
            limit_key, wait_key = "media_gate_image_limit", "media_gate_image_wait_seconds"
        raw_limit = cfg.get(limit_key, default_limit)
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            limit = default_limit
        limit = max(1, min(int(getattr(gate_mod, "MAX_LIMIT", 64)), limit))
        raw_wait = cfg.get(wait_key, default_wait)
        try:
            wait = float(raw_wait)
        except (TypeError, ValueError):
            wait = default_wait
        if wait != wait or wait <= 0:
            wait = default_wait
        wait = max(1.0, min(600.0, wait))
        return limit, wait

    async def _resolve_bot_image_model(self, bot_id: str) -> str:
        """解析某 Bot 专属的生图模型卡片 ID；未配置 / 卡片已删 / 读取失败 ⇒ 空串。

        ★ 2026-12-20 按 Bot 分流生图模型：配置存于 [chatroom].bot_image_models_json
          （{bot_id: model_id}）。没有配置的 Bot 不参与生图（图片按钮禁用、概率固定 0%）。
        """
        bid = str(bot_id or "").strip()
        if not bid:
            return ""
        try:
            raw_cfg = await self._plugin_config()
            chat = raw_cfg.get("chatroom") if isinstance(raw_cfg, dict) else {}
            raw = (chat or {}).get("bot_image_models_json", "{}")
            routes = json.loads(raw or "{}") if isinstance(raw, str) else (raw or {})
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][图片分流] 读取 Bot 生图模型配置失败：%r", exc)
            return ""
        if not isinstance(routes, dict):
            return ""
        mid = str(routes.get(bid) or "").strip()
        if not mid:
            return ""
        try:
            host = self._svc()._imagegen().host
            from maichat_chatroom.imagegen.config.model_registry import model_exists
            if not model_exists(host, mid):
                logger.warning(
                    "[MaiKnock][图片分流] Bot %s 的生图模型 %r 已不存在，按未配置处理",
                    bid[-6:], mid,
                )
                return ""
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][图片分流] 校验生图模型失败：%r", exc)
            return ""
        return mid

    async def _resolve_bot_image_prompt(self, bot_id: str) -> tuple[str, str]:
        """解析某 Bot 专属的生图语言/风格；未配置 / 损坏 / 非法 ⇒ ("en", "sfw")。

        ★ 2026-12-21 按 Bot 分流提示词语言与风格：配置存于
          [chatroom].bot_image_prompt_json（{bot_id: {prompt_language, prompt_style}}），
          与 bot_image_models_json 平行，**不读 config.basic**——那是「快速绘图」控制台的
          全局值，控制台一切换不该影响任何 Bot 的聊天室生图。
        """
        bid = str(bot_id or "").strip()
        if not bid:
            return "en", "sfw"
        try:
            raw_cfg = await self._plugin_config()
            chat = raw_cfg.get("chatroom") if isinstance(raw_cfg, dict) else {}
            raw = (chat or {}).get("bot_image_prompt_json", "{}")
            routes = json.loads(raw or "{}") if isinstance(raw, str) else (raw or {})
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][提示词分流] 读取 Bot 生图语言/风格配置失败：%r", exc)
            return "en", "sfw"
        if not isinstance(routes, dict):
            logger.warning("[MaiKnock][提示词分流] Bot 生图语言/风格配置损坏（非对象），按缺省 en/sfw 处理")
            return "en", "sfw"
        val = routes.get(bid)
        if not isinstance(val, dict):
            return "en", "sfw"
        lang = str(val.get("prompt_language") or "").strip().lower()
        style = str(val.get("prompt_style") or "").strip().lower()
        if lang not in {"zh", "en"} or style not in {"sfw", "nsfw"}:
            logger.warning(
                "[MaiKnock][提示词分流] Bot %s 的生图语言/风格非法（language=%r style=%r），按缺省 en/sfw 处理",
                bid[-6:], lang, style,
            )
            return "en", "sfw"
        return lang, style

    async def _resolve_bot_multi_scene(self, bot_id: str) -> bool:
        """解析某 Bot 的「多人场景优化」开关（2026-12-22）；缺省 True，显式 false 才关。

        与语言/风格同源（bot_image_prompt_json），但独立方法，不改 _resolve_bot_image_prompt
        的二元返回签名，避免破坏现有调用方。关掉时只画当前 Bot 自己。
        """
        bid = str(bot_id or "").strip()
        if not bid:
            return True
        try:
            raw_cfg = await self._plugin_config()
            chat = raw_cfg.get("chatroom") if isinstance(raw_cfg, dict) else {}
            raw = (chat or {}).get("bot_image_prompt_json", "{}")
            routes = json.loads(raw or "{}") if isinstance(raw, str) else (raw or {})
            val = routes.get(bid) if isinstance(routes, dict) else None
            if not isinstance(val, dict):
                return True
            multi = val.get("multi_scene", True)
            if isinstance(multi, str):
                return multi.strip().lower() not in {"false", "0", "no", "off"}
            return bool(multi)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][多人场景开关] 读取失败，按缺省开启：%r", exc)
            return True

    async def save_bot_image_prompt_config(self, mapping: Dict[str, Any]) -> bool:
        """把 {bot_id: {prompt_language, prompt_style, multi_scene}} 写进共享控制台存储。

        2026-12-23：写入共享存储 console.json 的 [chatroom].bot_image_prompt_json
        （与 config.toml 同格式的 JSON 字符串）；在写锁内读最新值再合并，避免
        两个 Bot 进程同时保存互相覆盖。
        """
        if not isinstance(mapping, dict):
            return False
        try:
            sections = self._console_store_sections()
            chat = sections.get("chatroom") if isinstance(sections, dict) else {}
            raw = (chat or {}).get("bot_image_prompt_json", "{}")
            current = json.loads(raw or "{}") if isinstance(raw, str) else (raw or {})
            if not isinstance(current, dict):
                current = {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][提示词分流] 读取共享配置失败：%r", exc)
            current = {}
        current.update(mapping)
        token = json.dumps(current, ensure_ascii=False)
        res = self._console_store_patch({"chatroom": {"bot_image_prompt_json": token}})
        if not res.get("ok"):
            logger.warning("[MaiKnock][提示词分流] 写共享配置失败：%s", res.get("error"))
            return False
        self._config_cache = None
        self._chatroom_cfg_cache = None
        try:
            self._console_seed_refresh_all({"chatroom": {"bot_image_prompt_json": token}})
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][提示词分流] 刷新克隆种子失败：%r", exc)
        return True

    async def _chatroom_media_lease_guard(self, lease: Any, media: str) -> bool:
        """F-11：调下游 API 前确认闸门租约还在；失效就回退，别撞 421。"""
        ensure = getattr(lease, "ensure_valid", None)
        if ensure is None:
            return True
        try:
            await ensure()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] %s闸门租约失效，放弃生成：%r", media, exc)
            return False

    def _chatroom_scene_id(self, session_id: str) -> str:
        """这条聊天流**当前这一幕**的 id（读不到 ⇒ 空串）。

        ★ 2026-12-10：幕 = 账本里的 segment。**对方每发一条消息就开一幕**
        （实测私聊线程：``seg_1796844572193`` = 03:29:32 那条消息 +
        03:30:50 / 03:30:54 两条回复**同属这一幕**）⇒ 幕 id 就是「这一幕」的
        天然标识，不用另造概念。

        ⚠️ **只读缓存**（``_chatroom_card_windows``，后台回读循环每 ~2 秒刷一次）——
        Hook 是同步的，不能在里面读账本。
        """
        if not session_id:
            return ""
        windows = getattr(self, "_chatroom_card_windows", None) or {}
        info = windows.get(str(session_id))
        if not isinstance(info, dict):
            return ""
        return str(info.get("latest") or "")

    def _chatroom_note_tool_image(self, session_id: str, message: Dict[str, Any]) -> None:
        """她本轮已经发出图片了吗？命中后不再调用付费生图 API。

        不以正文必须是裸 ``[图片]`` 为条件：绘图工具和回复补充器可能带图片说明，
        只看描述会漏判并导致一次回复重复生成两张图。
        """
        sid = str(session_id or "")
        if not sid:
            return
        text = str(message.get("processed_plain_text") or "").strip()
        raw = message.get("raw_message")
        has_image_segment = isinstance(raw, list) and any(
            isinstance(seg, dict) and seg.get("type") == "image" for seg in raw
        )
        if not has_image_segment:
            return
        marks = getattr(self, "_chatroom_tool_image_scene", None)
        if not isinstance(marks, dict):
            marks = {}
            self._chatroom_tool_image_scene = marks
        scene = self._chatroom_scene_id(sid)
        marks[sid] = {"scene": scene, "at": time.time()}
        logger.info(
            "[MaiKnock][媒体开关] 她自己发了工具裸图 ⇒ 本幕不再补图（session=%s 幕=%s）",
            sid[:12], scene or "?",
        )

    def _chatroom_tool_image_guard(self, session_id: str, scene: str = "") -> bool:
        """她这一幕**已经自己发过图**了吗？（是 ⇒ 图片开关不要再补一张）

        - 记的幕 与 当前幕 一致 ⇒ True；
        - 任一方拿不到幕 id（缓存没刷到）⇒ 也按 True（**宁可不补，绝不多烧一份生图**）；
        - 已经换幕（对方又说话了）⇒ False，照常补图；
        - 超过 15 分钟的标记作废（防插件长跑时残留）。
        """
        marks = getattr(self, "_chatroom_tool_image_scene", None)
        if not isinstance(marks, dict):
            return False
        sid = str(session_id or "")
        item = marks.get(sid)
        if not isinstance(item, dict):
            return False
        if time.time() - float(item.get("at") or 0.0) > 900.0:
            marks.pop(sid, None)
            return False
        marked = str(item.get("scene") or "")
        now_scene = str(scene or "")
        if marked and now_scene and marked != now_scene:
            return False
        return True

    async def _chatroom_scene_has_tool_image(self, session_id: str, scene: str) -> bool:
        """**账本口径**：这一幕里她已经发过「工具裸图」吗？

        与 ``_chatroom_tool_image_guard``（内存标记，快但依赖发送钩子真的被调到）
        互为兜底 —— 这个查的是账本**事实**，只在生图后台任务里用（可以 await，
        不阻塞事件循环）。判据与 ``collector.is_tool_image`` 完全一致：
        ``kind='reply'`` + 正文恰好 ``[图片]`` + 有图片数据。
        """
        ledger = getattr(self, "_chatroom_ledger", None)
        sid = str(session_id or "")
        seg = str(scene or "")
        if ledger is None or not sid or not seg:
            return False
        windows = getattr(self, "_chatroom_card_windows", None) or {}
        info = windows.get(sid)
        room_id = str((info or {}).get("room_id") or "") if isinstance(info, dict) else ""
        if not room_id:
            return False
        try:
            rows = await ledger.run(ledger.list_messages, room_id, seg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 核账本工具裸图失败（按「没有」处理）：%r", exc)
            return False
        for row in rows or []:
            if str(row.get("kind") or "") != "reply":
                continue
            if str(row.get("content") or "").strip().startswith("[图片") and (
                str(row.get("emoji_data") or "") or str(row.get("emoji_media_id") or "")
            ):
                return True
        return False

    # ── 造型共用（2026-12-21）：Bot 级造型串 → 注入回复上下文 ──────────
    # 需求：让 Bot「时刻记得自己的造型」，但不每句复读。做法照身体插件
    # maibot-body-emulator 的官方 Hook 范式：planner + replyer 两个 before_request
    # 各注入一次（只挂一个会出现「规划知道、回复不知道」的自相矛盾）。
    # 造型是 Bot 级（跨房间 / 私聊共用一份），按本 Bot 成员行读 character_appearance 五字段（含傀儡 Bot）。
    # ⚠️ Hook 里绝不读账本（同步 SQLite 会阻塞）⇒ 后台循环刷进 self._appearance_note。
    # 内容纯字符串拼接（五字段逗号连接），不调 LLM。

    async def _refresh_appearance_note(self) -> None:
        """把本 Bot 的造型五字段拼成一句提示，刷进内存缓存。

        2026-12-23：造型已统一按 member_id 存 ``character_appearance``（弹窗手动改 /
        聊天自动更新 / 生图兜底都写这张表）；旧表 ``bot_appearance`` 只读兼容、不再写。
        这里先按 bot_id 认成员表里的自己（**傀儡 Bot 也是 Bot**，同一成员行只翻
        puppet=1，不能漏），再读新表；认不出时才回退旧表兜底。
        """
        bid = str(getattr(self, "_chatroom_bot_id", "") or "").strip()
        if not bid:
            self._appearance_note = ""
            return
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None:
            return
        mid = ""
        try:
            pick = getattr(getattr(mk_chatroom, "hostinfo", None), "pick_bot_member", None)
            if callable(pick):
                mid, _ = pick(await self._chatroom_member_map(), bid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][造型共用] 认本 Bot 成员失败：%r", exc)
            mid = ""
        if mid:
            fields = await ledger.run(ledger.get_character_appearance, mid)
        else:
            fields = await ledger.run(ledger.get_bot_appearance, bid)
        if not isinstance(fields, dict):
            return
        # 纯拼接：gender,age,body,hair,clothing 五值，跳过空值，逗号连接。
        # 2026-12-30：新版服装是「每个单品一行」的多行文本 ⇒ 行间用「；」压成一行再拼，
        # 免得换行把注入给聊天 LLM 的这句造型提示截断成好几行。
        values = ["；".join(ln.strip() for ln in str(fields.get(k) or "").splitlines() if ln.strip())
                  for k in ("gender", "age", "body", "hair", "clothing")]
        note = "，".join(v for v in values if v)
        if note:
            note = self._APPEARANCE_PREFIX + note + self._APPEARANCE_SUFFIX
        self._appearance_note = note

    # 注入文本用的前缀/后缀——只陈述造型事实，不替宿主写说话风格。
    _APPEARANCE_PREFIX = "她当前的人物造型："
    _APPEARANCE_SUFFIX = "。谈及相关话题时以此为准，不必每句都提。"

    @HookHandler(
        "maisaka.planner.before_request",
        name="maiknock_appearance_context",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
    )
    async def _hook_appearance_context_planner(self, **kwargs: Any) -> Dict[str, Any]:
        """规划侧：把本 Bot 造型追加到系统消息（私聊群聊全覆盖，不过滤 session）。

        planner.before_request 的载荷有 items（含 SystemMessageItem），在末尾追加。
        """
        note = str(getattr(self, "_appearance_note", "") or "").strip()
        if not note:
            return {"action": "continue"}
        items = kwargs.get("items")
        if not isinstance(items, list):
            return {"action": "continue"}
        try:
            for item in reversed(items):
                if not isinstance(item, dict) or item.get("item_type") != "SystemMessageItem":
                    continue
                parts = item.get("parts")
                if not isinstance(parts, list):
                    item["parts"] = [{"type": "text", "text": note}]
                    return {"action": "continue", "modified_kwargs": kwargs}
                if parts and isinstance(parts[-1], dict) and parts[-1].get("type") == "text":
                    parts[-1]["text"] = (parts[-1].get("text") or "") + "\n\n" + note
                else:
                    parts.append({"type": "text", "text": note})
                return {"action": "continue", "modified_kwargs": kwargs}
        except Exception as exc:  # noqa: BLE001
            logger.debug("[MaiKnock][造型共用] 规划侧注入失败：%r", exc)
        return {"action": "continue"}

    @HookHandler(
        "maisaka.replyer.before_request",
        name="maiknock_appearance_context_replyer",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
    )
    async def _hook_appearance_context_replyer(self, **kwargs: Any) -> Dict[str, Any]:
        """回复侧：把同一句造型追加进 extra_prompt，避免「规划知道、回复不知道」。

        ⚠️ replyer.before_request 的 HookSpec **没有 items 字段**（R6-2），只有
        extra_prompt——照身体插件验证过的契约走，不能套 planner 的 items 写法。
        """
        note = str(getattr(self, "_appearance_note", "") or "").strip()
        if not note:
            return {"action": "continue"}
        try:
            extra = str(kwargs.get("extra_prompt") or "")
            merged = (extra.rstrip() + "\n" + note) if extra.strip() else note
            new_kwargs = dict(kwargs)
            new_kwargs["extra_prompt"] = merged
            return {"action": "continue", "modified_kwargs": new_kwargs}
        except Exception as exc:  # noqa: BLE001
            logger.debug("[MaiKnock][造型共用] 回复侧注入失败：%r", exc)
            return {"action": "continue"}

    async def _chatroom_refresh_media_cache(self) -> None:
        """刷新「session × Bot → 媒体开关」缓存（Hook 里不能读账本）。

        ⚠️ 2026-12-15 实机（群聊「语音」开了却不发语音）：Bot 进程里 Hook 查到
        「缓存=未命中」。两处会让这张缓存**漏掉群聊目标**：
          ① ``self._chatroom`` 还是 None（走配置热切账本的运行时分支持支路时
             service 不会被重建）⇒ 原来直接 return，缓存永远是空 {};
          ② service 内存态 ``_rooms`` 滞后于账本（别的进程刚建的房间）⇒
             目标清单里没有该群。
        ⇒ 现在：service 没建就按需建（``_svc()``），没恢复过内存态就恢复一次；
          房间清单用**账本实时读的、带 Bot 成员**的快照传给
          ``shell_media_pref_targets(rooms=…)``（F-10：``list_rooms()`` 不带
          member_ids，会让群聊目标全空）。
        """
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None:
            return
        svc = getattr(self, "_chatroom", None)
        if svc is None:
            try:
                svc = self._svc()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][媒体开关] 创建聊天室服务失败：%r", exc)
                svc = None
        if svc is not None and not getattr(svc, "_state_restored", False):
            try:
                await svc.restore_state()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][媒体开关] 恢复服务内存态失败：%r", exc)
        if svc is None:
            return
        rooms = None
        try:
            live_rooms = await ledger.run(ledger.list_rooms_with_members) or []
            rooms = [
                {
                    **room,
                    "member_ids": [
                        str(b.get("member_id") or "")
                        for b in (room.get("bots") or [])
                        if str(b.get("member_id") or "")
                    ],
                }
                for room in live_rooms
            ]
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 读实时房间快照失败（退回内存态）：%r", exc)
        # ★ 2026-12-23：成员表也走账本实时读（与房间同口径）——
        #    别的进程新克隆/新建的 Bot 或角色，本进程内存态没有 ⇒ 目标清单漏人
        #    ⇒ 那些 Bot 在群聊/私聊的媒体开关「缓存未命中」全失效。
        members = None
        try:
            members = await ledger.run(ledger.list_members)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 读实时成员快照失败（退回内存态）：%r", exc)
            members = None
        try:
            targets = await svc.shell_media_pref_targets(rooms=rooms, members=members)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 读目标清单失败：%r", exc)
            return
        # ★ 2026-12-16：每个 scope（群聊房间 / 私聊线程）本幕的开始时刻，
        #    用来判「开关是不是在本幕开始后才打开的」。按 scope_id 精确匹配，
        #    不能拿共享 session 里跨多个私聊线程的最新幕凑数。
        #    ⚠️ 先读幕起点再读开关：万一在这两次读之间用户点了按钮，宁可判成
        #       「下一幕生效」，也不能把正在跑的这一轮改成语音/配图。
        scene_at: Dict[str, str] = {}
        scene_ids: Dict[str, str] = {}
        scene_snapshots: Dict[str, Dict[str, Dict[str, int]]] = {}
        try:
            latest = await ledger.run(ledger.latest_segments) or {}
            scene_at = {
                str(k): str((v or {}).get("created_at") or "")
                for k, v in latest.items()
            }
            scene_ids = {
                str(k): str((v or {}).get("segment_id") or "")
                for k, v in latest.items()
            }
            snap_fn = getattr(ledger, "latest_scene_media_snapshots", None)
            if callable(snap_fn):
                scene_snapshots = await ledger.run(snap_fn, latest) or {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 读幕起点/开关快照失败（按旧行为处理）：%r", exc)
        try:
            prefs = await ledger.run(ledger.list_stream_prefs)
        except Exception as exc:  # noqa: BLE001
            # F-31：读失败**不能**按「全关」重建缓存——那会把上一版正确开关
            # 全抹成 off，Hook 侧立刻停止发图/语音，而且 UI 不显示 degraded。
            logger.warning("[MaiKnock][媒体开关] 读开关表失败，保留上一版缓存：%r", exc)
            self._chatroom_media_cache_degraded = True
            return
        self._chatroom_media_cache_degraded = False
        pmap = {
            f"{row.get('scope_id')}::{row.get('bot_id')}": row for row in (prefs or [])
        }
        cache: Dict[str, Dict[str, Any]] = {}
        for item in (targets or {}).get("targets") or []:
            session_id = str(item.get("session_id") or "")
            bot_id = str(item.get("bot_id") or "")
            if not session_id or not bot_id:
                continue
            rec = pmap.get(f"{item.get('scope_id')}::{bot_id}") or {}
            # 2026-12-22：缓存保留三挡整数 0/1/2（关闭态不能被 bool() 压成 0 误当默认）。
            _mp = getattr(mk_chatroom, "media_probability", None) if mk_chatroom is not None else None
            _norm = (lambda v: _mp.normalize_state(v)) if _mp is not None else (
                lambda v: (1 if v is True else (0 if v is False else int(v or 0))))
            scope_id = str(item.get("scope_id") or "")
            frozen = ((scene_snapshots.get(scope_id) or {}).get(bot_id))
            entry = {
                "scope_id": scope_id,
                "image_on": _norm(rec.get("image_on")),
                "voice_on": _norm(rec.get("voice_on")),
                # ★ 2026-12-16：带上开关改动时刻 + 本幕起点（无冻结快照时的兜底）。
                "updated_at": str(rec.get("updated_at") or ""),
                "scene_at": scene_at.get(scope_id, ""),
                # ★ 2026-12-25：本幕 id —— 回复快照按它判定是否同一幕。
                "scene_id": scene_ids.get(scope_id, ""),
            }
            if isinstance(frozen, dict):
                # 2026-12-25：本幕创建瞬间已冻结开关快照 —— 本轮只看这份值，
                #   回复途中关闭/打开都不改本轮，下一次新幕才重新快照。
                entry["frozen_image_on"] = _norm(frozen.get("image_on"))
                entry["frozen_voice_on"] = _norm(frozen.get("voice_on"))
                entry["has_frozen_snapshot"] = True
            cache[f"{session_id}::{bot_id}"] = entry
        try:
            self._chatroom_voice_configured = {
                str(bot_id): bool(configured)
                for bot_id, configured in (await svc._bot_voice_routes_status()).items()
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 刷新 Bot 音色状态失败，保留上一版：%r", exc)
        try:
            self._chatroom_image_configured = {
                str(bot_id): bool(configured)
                for bot_id, configured in (await svc._bot_image_routes_status()).items()
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 刷新 Bot 生图模型状态失败，保留上一版：%r", exc)
        self._chatroom_media_cache = cache

    @HookHandler(
        "maisaka.reply.before_post_process",
        name="maiknock_media_voice_post",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
        timeout_ms=3000,
    )
    async def _hook_reply_media_voice_post(self, **kwargs: Any) -> Dict[str, Any]:
        """语音开启时：回复**不拆段、不注错别字**，并登记「本轮要出语音」。

        ⚠️ 登记放在这里而不是 after_response：
           这里的 response 已经是风格守卫改写后的**最终正文**，
           气泡文字必须和宿主实际发出来的那条完全一致（小说体原样显示）。

        ⚠️ 形态 = **小说体文字 + 播放条**：
           气泡文字用原文（caption），音频用剔除内心想法与动作描写后的台词 ——
           文字是小说体，声音不是小说体。

        ★ 2026-12-16：只读**本幕开始时的**开关；回复进行中打开语音，留到下一幕。
        """
        session_id = str(kwargs.get("session_id") or "")
        response = str(kwargs.get("response") or "")
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        # ★ 来源硬门槛：只认聊天室自己的会话（webui 虚拟群/私聊），真群聊/私聊直接放行
        if not self._is_chatroom_media_session(session_id, bot_id):
            return {"action": "continue"}
        pref = self._chatroom_media_pref_for_reply(session_id, bot_id)
        if not session_id or not response.strip():
            return {"action": "continue"}
        if not pref.get("voice_on"):
            return {"action": "continue"}
        voice_configured = getattr(self, "_chatroom_voice_configured", None) or {}
        if not voice_configured.get(bot_id, False):
            logger.warning("[MaiKnock][语音] 当前 Bot 未完成专属音色配置，本轮仅发送文字")
            return {"action": "continue"}
        text = _voice_text_from_reply(response)
        if not text:
            return {"action": "continue"}
        # 这里只登记「本轮要出语音」；真正的合成与投递放在发送前钩子里做。
        # caption = 原文（气泡照常显示小说体）；text = 只念的台词。
        pending = getattr(self, "_chatroom_voice_pending", None) or {}
        pending[session_id] = {
            "text": text,
            "caption": response.strip(),
            "created": time.time(),
            # 黄字强制语音：失败时不回退纯文字（用户拍板 2026-12-22）
            "forced": bool(pref.get("voice_forced")),
        }
        self._chatroom_voice_pending = pending
        logger.info(
            "[MaiKnock][媒体开关] 语音开关已开 ⇒ 本轮回复改走语音气泡（session=%s）",
            session_id[:12] or "（空）",
        )
        modified = dict(kwargs)
        # ⚠️ 拆段会让宿主连发多条文字消息；替换语音时只会命中第一条，
        #    剩下的会漏成文字气泡。错别字则会污染朗读正文与气泡文字。
        modified["enable_splitter"] = False
        modified["enable_chinese_typo"] = False
        return {"action": "continue", "modified_kwargs": modified}

    @HookHandler(
        "send_service.after_send",
        name="maiknock_private_reply_output_settled",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
        timeout_ms=3000,
    )
    async def _hook_private_reply_output_settled(self, **kwargs: Any) -> Dict[str, Any]:
        """有图片工具先发图时，不要把图片误当整次回复已出；等可见文字/语音真正发出再收口。"""
        if not bool(kwargs.get("sent")):
            return {"action": "continue"}
        self_sent = kwargs.get("message")
        sent_sid = str((self_sent or {}).get("session_id") or kwargs.get("stream_id") or "") if isinstance(self_sent, dict) else ""
        if sent_sid and sent_sid in (getattr(self, "_chatroom_private_session_ids", []) or []):
            planning = self._chatroom_planning_map()
            rec = planning.get(sent_sid) if isinstance(planning, dict) else None
            if isinstance(rec, dict) and rec.get("active_tool"):
                raw = self_sent.get("raw_message")
                if isinstance(raw, list):
                    only_image = all(
                        isinstance(seg, dict) and str(seg.get("type") or "") in {"image", "emoji"}
                        for seg in raw
                    )
                    has_visible = any(
                        isinstance(seg, dict) and str(seg.get("type") or "") in {"text", "voice"}
                        and str(seg.get("data") or "").strip()
                        for seg in raw
                    )
                    settled = has_visible or not only_image
                else:
                    plain = str(self_sent.get("processed_plain_text") or "").strip()
                    settled = bool(plain and plain not in {"[图片]", "（图1）"})
                if settled:
                    rec["active_tool"] = False
                    rec["active_tool_at"] = 0.0
                    self._chatroom_persist_planning()
        message = kwargs.get("message")
        if not isinstance(message, dict):
            return {"action": "continue"}
        sid = str(message.get("session_id") or kwargs.get("stream_id") or "")
        if not sid or sid not in (getattr(self, "_chatroom_private_session_ids", []) or []):
            return {"action": "continue"}
        raw = message.get("raw_message")
        if isinstance(raw, list) and raw:
            # 工具裸图/生图图片的 send_service.after_send 不能结束等待阶段。
            only_image = all(
                isinstance(seg, dict) and str(seg.get("type") or "") in {"image", "emoji"}
                for seg in raw
            )
            if only_image:
                return {"action": "continue"}
            has_visible = any(
                isinstance(seg, dict) and str(seg.get("type") or "") in {"text", "voice"}
                and str(seg.get("data") or "").strip()
                for seg in raw
            )
            if not has_visible:
                return {"action": "continue"}
        else:
            plain = str(message.get("processed_plain_text") or "").strip()
            if not plain or plain in {"[图片]", "（图1）"}:
                return {"action": "continue"}
        self._chatroom_note_planning(sid, returned=True)
        return {"action": "continue"}

    async def _chatroom_check_stop_gate(self, session_id: str) -> Optional[Dict[str, Any]]:
        """★ 2026-12-28「停止本轮」宿主闸门：该会话是否处在「用户已停止、不许再发」窗口。

        命中 ⇒ 调用方在 send_service.before_send 直接 abort：宿主不写 mai_messages、
        不触发人物事实 / 摘要写回 ⇒ 这轮回复不生效、不进记忆、不刷画像。
        有效期：该房间出现新投递（用户又发消息）即作废，另有 300 秒 TTL 兜底。
        ⚠️ 本进程内存缓存（后台每秒刷）优先；未命中再读账本 meta（另一只 Bot
           进程写的闸门）。只对聊天室会话查账本，普通 QQ 流不碰。
        """
        sid = str(session_id or "").strip()
        if not sid:
            return None
        gate: Any = None
        gates = getattr(self, "_chatroom_stop_gates", None)
        if isinstance(gates, dict):
            gate = gates.get(sid)
        ledger = getattr(self, "_chatroom_ledger", None)
        prefix = "stop_gate:"
        try:
            _svc_mod = getattr(mk_chatroom, "service", None) if mk_chatroom is not None else None
            if _svc_mod is not None and getattr(_svc_mod, "STOP_GATE_PREFIX", ""):
                prefix = str(_svc_mod.STOP_GATE_PREFIX)
        except Exception:  # noqa: BLE001
            pass
        if not isinstance(gate, dict) or not gate.get("wall"):
            gate = None
            if ledger is not None:
                known = sid in (getattr(self, "_chatroom_sessions_cache", {}) or {})
                if not known:
                    known = sid in (getattr(self, "_chatroom_private_session_ids", []) or [])
                if known:
                    try:
                        raw = await ledger.run(ledger.get_meta, prefix + sid)
                    except Exception:  # noqa: BLE001
                        raw = ""
                    if raw:
                        try:
                            _g = json.loads(str(raw))
                        except Exception:  # noqa: BLE001
                            _g = None
                        if isinstance(_g, dict) and _g.get("wall"):
                            gate = _g
        if not isinstance(gate, dict) or not gate.get("wall"):
            return None
        try:
            wall = float(gate.get("wall") or 0.0)
            ttl = float(gate.get("ttl") or 300.0)
        except (TypeError, ValueError):
            return None
        now = time.time()
        if wall <= 0 or (now - wall) > ttl:
            if isinstance(gates, dict):
                gates.pop(sid, None)
            return None
        room_id = str(gate.get("room_id") or "")
        wall_str = str(gate.get("wall_str") or "")
        if room_id and ledger is not None:
            try:
                fresh = await ledger.run(
                    ledger.has_delivery_after, room_id, wall_str, gate.get("after_seq")
                )
            except Exception:  # noqa: BLE001
                fresh = True
            if fresh is None or fresh:
                if isinstance(gates, dict):
                    gates.pop(sid, None)
                return None
        return gate

    @HookHandler(
        "send_service.before_send",
        name="maiknock_media_voice_send",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
        timeout_ms=180000,
    )
    async def _hook_before_send_media_voice(self, **kwargs: Any) -> Dict[str, Any]:
        """发送前：把宿主这条回复消息换成「小说体文字 + 播放条」的语音气泡。

        ⚠️ 命中的判据：会话里有待办语音，且这条消息自己还没有语音段。
           TTS 原生语音路径的消息自带语音段 ⇒ 直接放行，不与它抢同一条消息。
        """
        message = kwargs.get("message")
        if not isinstance(message, dict):
            return {"action": "continue"}
        # ★ 2026-12-28「停止本轮 = 真停」：必须放最前 —— 文字/语音/图片任何类型都拦。
        #   命中即 abort ⇒ 宿主不落库、不触发人物事实/摘要写回（记忆零污染）。
        _gate_sid = str(message.get("session_id") or kwargs.get("stream_id") or "")
        if _gate_sid:
            _gate = await self._chatroom_check_stop_gate(_gate_sid)
            if _gate:
                try:
                    _vp = getattr(self, "_chatroom_voice_pending", None)
                    if isinstance(_vp, dict):
                        _vp.pop(_gate_sid, None)
                except Exception:  # noqa: BLE001
                    pass
                logger.info(
                    "[MaiKnock][停止闸门] 拦下宿主出站回复（session=%s message=%s）："
                    "用户已停止本轮，本条不发送、不写库、不写记忆",
                    _gate_sid[:12], str(message.get("message_id") or "")[:24],
                )
                return {
                    "action": "abort",
                    "custom_result": {"reason": "用户已停止本轮，这条回复不发送"},
                }
        raw = message.get("raw_message")
        if not isinstance(raw, list) or not raw:
            return {"action": "continue"}
        session_id = str(message.get("session_id") or kwargs.get("stream_id") or "")
        # ★ 2026-12-14「她画了就不补」：这里是最**及时**的观测点 ——
        #   她甩出工具裸图的那一刻（宿主真正发这条消息时）就能记下来，
        #   不用等后台回读把账本刷一遍（有 ~2 秒延迟，够让补图抢跑）。
        #   ⚠️ 必须放在下面的 early-return 之前：这条消息没有语音待办，
        #      语音分支会直接 return，观测就漏了。
        self._chatroom_note_tool_image(session_id, message)
        pending = getattr(self, "_chatroom_voice_pending", None) or {}
        item = pending.pop(session_id, None)
        self._chatroom_voice_pending = pending
        if not item:
            return {"action": "continue"}
        # ⚠️ 这条消息自带语音段 ⇒ 本轮已由 TTS 原生语音路径出声，直接放行。
        #    但待办必须在这里消费掉，否则它会残留去误伤后面的消息。
        if any(isinstance(seg, dict) and seg.get("type") == "voice" for seg in raw):
            return {"action": "continue"}
        if time.time() - float(item.get("created") or 0) > _VOICE_PENDING_TTL:
            logger.warning("[MaiKnock][媒体开关] 待办语音已过期，本轮回退为文字消息")
            return {"action": "continue"}
        spoken = str(item.get("text") or "")
        caption = str(item.get("caption") or "") or spoken
        if not spoken:
            return {"action": "continue"}
        audio_b64 = await self._chatroom_fetch_voice_audio(spoken, context=caption)
        if not audio_b64:
            # 2026-12-22：取合成层留下的**真实失败原因**（429 限流 / 连接失败 / 超时），
            # 不再一律写成「超时」。取完即清，避免串到下一条消息。
            failure_reason = str(getattr(self, "_chatroom_voice_failure_reason", "") or "").strip()
            self._chatroom_voice_failure_reason = ""
            why = failure_reason or "合成未能完成"
            # ★ 2026-12-22：黄字（强制语音）业务语义 = 下一次回复必须携带语音。
            #   失败不回退纯文字 ⇒ abort 整条消息，宁可这轮不出声也不发文字。
            if bool(item.get("forced")):
                logger.warning(
                    "[MaiKnock][媒体开关] 强制语音（黄字）生成失败，本轮不回退文字、整条不发（session=%s，原因=%s）",
                    session_id[:12], why,
                )
                # 不能沉默：像图片超时一样，在聊天流里发一条说明**真实原因**的提示气泡。
                await self._chatroom_send_media_failure(session_id, "语音", why)
                return {
                    "action": "abort",
                    "custom_result": {"reason": "强制语音生成失败（%s），未回退纯文字" % why},
                }
            logger.warning("[MaiKnock][媒体开关] 语音合成失败（%s），本轮回退为文字消息", why)
            return {"action": "continue"}
        segment = {
            "type": "voice",
            "data": caption,
            "hash": hashlib.sha256(base64.b64decode(audio_b64)).hexdigest(),
            "binary_data_base64": audio_b64,
        }
        updated = dict(
            message,
            raw_message=[segment],
            processed_plain_text=caption,
            is_at=False,
            is_emoji=False,
            is_picture=False,
        )
        logger.info(
            "[MaiKnock][媒体开关] 本轮回复已换成语音气泡（session=%s 文字=%s 朗读=%s）",
            session_id[:12] or "（空）", len(caption), len(spoken),
        )
        return {"action": "continue", "modified_kwargs": dict(kwargs, message=updated, set_reply=False)}

    def _chatroom_voice_fail(self, reason: str) -> str:
        """记下本次语音的**真实失败原因**并返回空串（调用方据此发气泡/回退）。

        2026-12-22：以前所有失败都被吞成 `return ""`，hook 只能一律写「超时」，
        实机出现 HTTP 429 却提示超时。这里把原因暂存，hook 取完即清。
        """
        self._chatroom_voice_failure_reason = str(reason or "合成未能完成").strip()[:120]
        return ""

    async def _chatroom_fetch_voice_audio(self, text: str, context: str = "") -> str:
        """向 TTS 插件要一段语音（Base64）—— 过跨 Bot 语音闸门后再合成。

        ``context``：整条回复原文（含【内心】和（）动作），只用于自动判定 emotion，
        不会进入朗读文本（朗读仍只用 ``text``）。
        ★ 2026-12-15：语音闸门与生图闸门同理（共享账本 FIFO 队列 + 限并发），
          多 Bot 共用一个 TTS 账号/Key 时不至于同时合成撞限流。
          在发送前钩子里（超时 180s）等槽 + 合成，只有「语音生成超时」一个总时限
          （2026-12-22：等槽、并发合成、拼接都算在内，超时算失败）。
        ★ F-13：等槽、合成、取音频共用这一份预算，不在各阶段各自重置。
        """
        started = time.monotonic()
        g_limit, g_wait = self._chatroom_media_gate_settings("voice")
        # 2026-12-22：只有「语音生成超时」这一个时限，等槽也用它，没有第二个超时。
        total_budget = max(1.0, min(float(g_wait), _VOICE_HOOK_BUDGET_S - _VOICE_FETCH_RESERVE_S))
        gate_mgr = self._chatroom_media_gate_mgr()
        if gate_mgr is None:
            return await self._chatroom_fetch_voice_audio_unlocked(
                text, timeout_ms=int(total_budget * 1000), context=context,
                max_concurrency=g_limit,
            )
        gate_label = "语音 文本=%s" % str(text or "")[:40]
        async with gate_mgr.slot(
            "voice", limit=g_limit, label=gate_label, wait_timeout=total_budget
        ) as gate_ok:
            if not gate_ok:
                why = "语音生成超时（%.0fs 内未拿到合成名额）" % total_budget
                logger.warning("[MaiKnock][媒体开关] %s，本轮失败", why)
                return self._chatroom_voice_fail(why)
            if not await self._chatroom_media_lease_guard(gate_ok, "语音"):
                return self._chatroom_voice_fail("未能取得语音合成许可")
            remaining = total_budget - (time.monotonic() - started) - _VOICE_FETCH_RESERVE_S
            if remaining <= 1.0:
                why = "语音生成超时（排队后预算用尽）"
                logger.warning("[MaiKnock][媒体开关] %s，本轮失败", why)
                return self._chatroom_voice_fail(why)
            return await self._chatroom_fetch_voice_audio_unlocked(
                text, timeout_ms=int(remaining * 1000), context=context,
                max_concurrency=g_limit,
            )

    async def _chatroom_fetch_voice_audio_unlocked(
        self, text: str, timeout_ms: Optional[int] = None, context: str = "",
        max_concurrency: int = 10,
    ) -> str:
        """向 TTS 插件要一段语音（Base64）—— 合成与音频格式都由它负责。

        ``timeout_ms`` 不给时按旧口径 180s；给了则合成与**所有**取块调用
        共用这一份预算，不再每块重置（F-13）。
        ``max_concurrency``：逐句并发请求数，直接取配置里的「语音并发数」，
        不再另设一套上限（2026-12-22 用户要求）。
        """
        budget_s = max(1.0, float(timeout_ms or 180000) / 1000.0)
        deadline = time.monotonic() + budget_s

        def remain_ms() -> int:
            return max(1, int((deadline - time.monotonic()) * 1000))

        # 2027-01-02 V-10：内置 TTS 优先。仅在内置 tts 子模块缺失时才回退旧语音插件；
        #   配置无效 / 未就绪 / 合成失败会直接记录原因并返回空串，不再走旧插件。
        local_tts = getattr(mk_chatroom, "tts", None) if mk_chatroom is not None else None
        voice_cfg: Dict[str, Any] = {}
        voice_section: Dict[str, Any] = {}
        if local_tts is not None:
            try:
                raw_cfg = await self._plugin_config()
                section = raw_cfg.get("voice") if isinstance(raw_cfg, dict) else None
                section = dict(section) if isinstance(section, dict) else {}
                voice_section = section
                voice_cfg = local_tts.resolve_bot_route(section, self._chatroom_bot_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][语音] 当前 Bot 的音色配置无效，本轮仅发送文字：%r", exc)
                return self._chatroom_voice_fail("语音配置无效：%s" % exc)
            try:
                settings = local_tts.settings_from_config(voice_cfg)
                if not settings.ready:
                    logger.warning("[MaiKnock][语音] 当前 Bot 的专属服务商配置未就绪，本轮仅发送文字")
                    return self._chatroom_voice_fail("语音服务商配置未就绪")
                # 2026-12-22：语音情绪自动判定（被动技能）。服务商/模型不支持时 allowed 为空，
                # 整段逻辑自动跳过（完全兼容不支持 emotion 的服务商与模型）。
                # 同时攒一份可追溯留档，合成成功后按音频 sha256 落账本。
                route_for_tts: Dict[str, Any] = voice_cfg
                emotion_meta: Dict[str, Any] = {
                    "emotion": "", "label": "", "source": "auto", "applied": False,
                    # 2026-12-22：可复制出去的「自然口语」= 真正念出来的台词（不含内心/动作）
                    "spoken": str(text or ""),
                    # 逐句情绪：[{text, emotion, label, source}, ...]
                    "segments": [],
                }
                multi_segments: List[Dict[str, Any]] = []
                try:
                    if not bool(voice_section.get("emotion_optimize_enabled", True)):
                        emotion_meta["source"] = "disabled"
                    else:
                        allowed_fn = getattr(local_tts, "allowed_emotions", None)
                        allowed = list(allowed_fn(voice_cfg) or []) if callable(allowed_fn) else []
                        emotion_meta["allowed"] = allowed
                        if not allowed:
                            # 服务商/模型不支持 emotion ⇒ 完全跳过判定与传参
                            emotion_meta["source"] = "unsupported"
                        else:
                            emotion_mod = getattr(mk_chatroom, "tts_emotion", None)
                            # 2026-12-22：Qwen 走纯 LLM 语气导演（instruction），
                            # 不走正则词表；MiniMax 照旧正则先行+LLM 兜底。
                            is_qwen = str(voice_cfg.get("provider") or "").strip().lower() == "qwen"
                            fn_name = "analyze_instructions" if is_qwen else "analyze_emotions"
                            analyze_fn = getattr(emotion_mod, fn_name, None) if emotion_mod else None
                            if callable(analyze_fn):
                                rows = await analyze_fn(
                                    getattr(self, "ctx", None),
                                    reply=str(context or text or ""),
                                    spoken=text,
                                    allowed=allowed,
                                    provider=str(voice_cfg.get("provider") or "").strip().lower(),
                                ) or []
                                label_fn = getattr(local_tts, "emotion_label", None)
                                segs: List[Dict[str, Any]] = []
                                for row in rows:
                                    emo = str(row.get("emotion") or "").strip().lower()
                                    label = str(label_fn(emo) or "") if (emo and callable(label_fn)) else ""
                                    tags_raw = str(row.get("tags") or "")
                                    tags = [t.strip().lower() for t in tags_raw.split(",") if t.strip()]
                                    segs.append({
                                        "text": str(row.get("text") or ""),
                                        "emotion": emo,
                                        "label": label,
                                        "source": str(row.get("source") or ""),
                                        "tags": tags,
                                        "instruction": str(row.get("instruction") or ""),
                                    })
                                emotion_meta["segments"] = segs
                                # Qwen 的 instruction 也算「已应用」（可能没有标签但有语气描述）
                                applied = [item for item in segs
                                           if item["emotion"] or item["instruction"]]
                                if applied:
                                    dominant = applied[0]
                                    emotion_meta.update({
                                        "emotion": dominant["emotion"],
                                        "label": dominant["label"],
                                        "applied": True,
                                        "source": dominant["source"] or ("llm" if is_qwen else "rule"),
                                        "mode": "multi" if len(applied) > 1 else "single",
                                    })
                                    if is_qwen:
                                        emotion_meta["instruction"] = dominant["instruction"]
                                    route_for_tts = dict(voice_cfg)
                                    fallback_tags = dominant.get("tags") or []
                                    route_for_tts["emotion"] = list(fallback_tags) if fallback_tags else dominant["emotion"]
                                    if dominant.get("instruction"):
                                        route_for_tts["instruction"] = dominant["instruction"]
                                    # 2026-12-23：Qwen 精简后大量句子 instruction 留空（保持基调），
                                    # 不能再按 applied>1 决定是否逐句合成——否则「只有 1 句有差异」
                                    # 会把那一句的指令套到整段，造成复制标签与实际语音不一致。
                                    # Qwen 只要多句就逐句合成（空的走模型自然语气）；MiniMax 口径不变。
                                    if len(segs) > 1 and (is_qwen or len(applied) > 1):
                                        multi_segments = segs
                                else:
                                    emotion_meta["source"] = "auto"
                                if is_qwen:
                                    logger.info(
                                        "[MaiKnock][语音情绪] Qwen 语气导演：基调=%s；逐句=%s",
                                        str(emotion_meta.get("instruction") or "")[:60],
                                        " | ".join(
                                            (item["instruction"] or item["emotion"] or "auto")[:40]
                                            for item in segs
                                        ) or "无",
                                    )
                                else:
                                    logger.info(
                                        "[MaiKnock][语音情绪] 逐句语气=%s（总体=%s，模型支持=%s）",
                                        ",".join(
                                            "%s:%s" % (item["emotion"] or "auto", item["source"] or "-")
                                            for item in segs
                                        ) or "无",
                                        emotion_meta["source"], ",".join(allowed),
                                    )
                            elif emotion_mod is not None:
                                # 老模块兜底：整段单情绪
                                emotion, emotion_source = await emotion_mod.analyze_emotion(
                                    getattr(self, "ctx", None),
                                    reply=str(context or text or ""),
                                    spoken=text,
                                    allowed=allowed,
                                )
                                emotion_meta["source"] = emotion_source or "auto"
                                if emotion:
                                    route_for_tts = dict(voice_cfg)
                                    route_for_tts["emotion"] = emotion
                                    emotion_meta.update({
                                        "emotion": emotion, "applied": True,
                                        "source": emotion_source or "rule",
                                    })
                                    label_fn = getattr(local_tts, "emotion_label", None)
                                    emotion_meta["label"] = str(
                                        label_fn(emotion) or ""
                                    ) if callable(label_fn) else ""
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[MaiKnock][语音情绪] 自动判定失败，按模型自动语气合成：%r", exc)
                    route_for_tts = voice_cfg
                    emotion_meta.update({"emotion": "", "label": "", "applied": False, "source": "error"})
                    multi_segments = []

                # 2026-12-22：逐句合成。请求节奏由 tts.py 的全局节流器控制
                # （固定间隔 + 429 退避重试），不在这里按字数砍句——展示多标签
                # 就必须真发多请求，绝不能出现「提示多情绪、实际单情绪」的阴阳合同。
                if multi_segments:
                    # 一句一次请求，并发跑 ⇒ 墙钟时间约等于最慢的一次请求，不是累加。
                    # 并发上限直接用配置里的「语音并发数」，不另起一套（2026-12-22 用户要求）。
                    try:
                        try:
                            limit = max(1, min(64, int(max_concurrency)))
                        except (TypeError, ValueError):
                            limit = 10
                        semaphore = asyncio.Semaphore(limit)
                        async def _synthesize_segment(seg: Dict[str, Any]) -> bytes:
                            async with semaphore:
                                seg_cfg = dict(voice_cfg)
                                # Qwen：把该句的全部标签叠加写进文本（稳定+可变维度）；
                                # MiniMax：仍是单情绪字符串（互斥单选）。
                                tags = seg.get("tags") or []
                                if tags:
                                    seg_cfg["emotion"] = list(tags)
                                elif seg.get("emotion"):
                                    seg_cfg["emotion"] = seg["emotion"]
                                if seg.get("instruction"):
                                    seg_cfg["instruction"] = seg["instruction"]
                                return await local_tts.synthesize(
                                    str(seg.get("text") or text), seg_cfg,
                                    data_dir=self._ensure_data_dir(), timeout_s=budget_s,
                                )
                        chunks = await asyncio.gather(*[_synthesize_segment(item) for item in multi_segments])
                        fmt = str(voice_cfg.get("response_format") or "wav").lower()
                        concat_fn = getattr(local_tts, "concat_audio", None)
                        audio = concat_fn(chunks, fmt) if callable(concat_fn) else b""
                        if not audio:
                            raise RuntimeError("逐句音频拼接失败（格式=%s）" % fmt)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[MaiKnock][语音情绪] 逐句合成失败，回退整段单请求：%r", exc)
                        emotion_meta["mode"] = "single-fallback"
                        audio = await local_tts.synthesize(
                            text, route_for_tts, data_dir=self._ensure_data_dir(), timeout_s=budget_s
                        )
                else:
                    audio = await local_tts.synthesize(
                        text, route_for_tts, data_dir=self._ensure_data_dir(), timeout_s=budget_s
                    )
                # 2026-12-22：语音情绪落盘。合成时还不知道宿主 message_id，
                # 先按音频 sha256 暂存；collector 回读到这条语音时再挂到消息行。
                try:
                    emotion_meta["provider"] = str(route_for_tts.get("provider") or "")
                    emotion_meta["model"] = str(route_for_tts.get("model") or "")
                    emotion_meta["voice"] = str(route_for_tts.get("voice") or "")
                    ledger = getattr(self, "_chatroom_ledger", None)
                    if ledger is not None:
                        audio_sha = hashlib.sha256(audio).hexdigest()
                        await ledger.run(
                            ledger.save_voice_emotion,
                            audio_sha,
                            json.dumps(emotion_meta, ensure_ascii=False),
                        )
                        # 2026-12-28：语音档案（只存引用/文本/情绪/音色，不存音频本体）
                        await ledger.run(
                            ledger.save_voice_archive, audio_sha, emotion_meta,
                            bot_id=str(getattr(self, "_chatroom_bot_id", "") or ""),
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[MaiKnock][语音情绪] 留档失败（不影响发声）：%r", exc)
                return base64.b64encode(audio).decode("ascii")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][语音] 当前 Bot 的专属 TTS 合成失败：%r", exc)
                return self._chatroom_voice_fail(str(exc))

        try:
            result = await self.ctx.call_capability(
                "api.call",
                timeout_ms=remain_ms(),
                api_name=f"{_TTS_PLUGIN_ID}.tts_simple",
                version="1",
                args={"text": text, "output": "audio"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 调语音接口失败：%r", exc)
            return ""
        payload = _unwrap_api_data(result)
        info = payload.get("audio") if isinstance(payload, dict) else None
        if not isinstance(info, dict):
            logger.warning("[MaiKnock][媒体开关] 语音接口返回里没有音频引用：%s", str(payload)[:200])
            return ""
        audio_id = str(info.get("audio_id") or "")
        if not audio_id:
            logger.warning("[MaiKnock][媒体开关] 语音接口返回里没有 audio_id：%s", str(info)[:200])
            return ""
        chunks: List[bytes] = []
        offset = 0
        try:
            while True:
                res = await self.ctx.call_capability(
                    "api.call",
                    timeout_ms=remain_ms(),
                    api_name=f"{_TTS_PLUGIN_ID}.tts_get_audio",
                    version="1",
                    args={"audio_id": audio_id, "offset": offset, "limit": 262144},
                )
                block = _unwrap_api_data(res)
                if not isinstance(block, dict):
                    logger.warning("[MaiKnock][媒体开关] 取音频返回异常：%s", str(block)[:200])
                    return ""
                data = str(block.get("data_base64") or "")
                if data:
                    chunks.append(base64.b64decode(data))
                if block.get("eof"):
                    break
                next_offset = int(block.get("next_offset") or 0)
                if next_offset <= offset:
                    break
                offset = next_offset
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 取音频失败：%r", exc)
            return ""
        if not chunks:
            return ""
        return base64.b64encode(b"".join(chunks)).decode("ascii")
    @HookHandler(
        "maisaka.replyer.after_response",
        name="maiknock_media_image",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
        timeout_ms=3000,
    )
    async def _hook_replier_media_image(self, **kwargs: Any) -> Dict[str, Any]:
        """生图开关：**文字先发，图随后单独发一条**（用户 2026-12-08 拍板）。

        ⚠️ 这里**不等待**生图：回复文本照常发出去，生图在后台跑，
        出图后用 ctx.send.image 补发一条图片消息 ⇒ 不卡回复。

        ★ 2026-12-16：只读**本幕开始时的**开关；回复进行中打开图片，留到下一幕。
        """
        session_id = str(kwargs.get("session_id") or "")
        response = str(kwargs.get("response") or "")
        if not session_id or not response.strip():
            return {"action": "continue"}
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        # ★ 来源硬门槛：只认聊天室自己的会话（webui 虚拟群/私聊），真群聊/私聊直接放行
        if not self._is_chatroom_media_session(session_id, bot_id):
            return {"action": "continue"}
        # ★ N-18（2027-01-01 体检）：用户已点「停止本轮」⇒ 本幕不生图（否则停止后
        #   仍白烧提示词优化 + ComfyUI，并可能把丢弃的出图写回造型/参考图）。
        try:
            if await self._chatroom_check_stop_gate(session_id):
                logger.info(
                    "[MaiKnock][媒体开关] 已停止本轮 ⇒ 本幕不生图（session=%s）",
                    session_id[:12],
                )
                return {"action": "continue"}
        except Exception as exc:  # noqa: BLE001
            logger.debug("[MaiKnock][媒体开关] 停止闸门检查异常（按未停止继续）：%r", exc)
        pref = self._chatroom_media_pref_for_reply(session_id, bot_id)
        # ★ 2026-12-14 诊断（排障用，别删）：这条 hook 出现过「开关开着、一张图没有、
        #   日志一片空白」⇒ 三个静默 return 分支无法区分。每次调用留一行，
        #   把「缓存是否命中 / 开关值 / 正文长度」一起记下来，一眼能看出断在哪。
        logger.info(
            "[MaiKnock][媒体开关] after_response 检查：session=%s bot=%s 缓存=%s image_on=%s 正文=%d字",
            session_id[:12], bot_id[-6:],
            "命中" if pref else "未命中",
            pref.get("image_on") if pref else None,
            len(response),
        )
        if not pref.get("image_on"):
            return {"action": "continue"}
        image_configured = getattr(self, "_chatroom_image_configured", None) or {}
        if not image_configured.get(bot_id, False):
            logger.warning("[MaiKnock][图片] 当前 Bot 未完成生图模型配置，本轮仅发送文字")
            return {"action": "continue"}
        scene = self._chatroom_scene_id(session_id)
        # ★ 2026-12-14「她画了就不补」（用户拍板）：这一轮她已经自己甩过
        #   工具裸图（draw_picture）⇒ 图片开关不再补第二张。
        #   ⚠️ 为什么不在 planner 里摘掉画图工具：宿主是 deferred tools 机制，
        #      tool_definitions 里只有 6 个基础工具，draw_picture 是她
        #      `tool_search` 搜出来再调的 ⇒ 插件层摘不掉（实测确认）。
        #   ⇒ 双图的代价是**绘卷被调两次、白烧一份生图算力**，这里必须拦住。
        if self._chatroom_tool_image_guard(session_id, scene):
            logger.info(
                "[MaiKnock][媒体开关] 本幕已有工具裸图 ⇒ 不再补图（session=%s 幕=%s）",
                session_id[:12], scene or "?",
            )
            return {"action": "continue"}
        prompt = _image_prompt_from_reply(response)
        if not prompt:
            logger.warning(
                "[MaiKnock][媒体开关] 正文里提不出画面提示，本次不出图（session=%s）",
                session_id[:12],
            )
            return {"action": "continue"}
        # A single reply scene may be retried by the host after post-processing. Keep
        # the guard keyed to the scene rather than prompt text: retries can rewrite it.
        # 2026-12-25 D-06：去重标记与概率 roll 键同口径（线程级 scene_id + bot_id），
        # 不再用 session 级最新幕（同一角色同时和两个 Bot 私聊时不再互相顶掉补图）。
        pref_scope = str(pref.get("scope_id") or "") or session_id
        pref_scene = str(pref.get("scene_id") or "") or scene
        marker = (
            f"{pref_scope}::scene::{pref_scene}::{bot_id}" if pref_scene
            else f"{pref_scope}::prompt::{hash(prompt)}::{bot_id}"
        )
        seen = getattr(self, "_chatroom_image_seen", None) or {}
        now = time.time()
        existing = float(seen.get(marker) or 0.0)
        if existing and now - existing < 900.0:
            logger.info(
                "[MaiKnock][媒体开关] 当前幕已经尝试过补图，跳过重复付费生图（session=%s scene=%s）",
                session_id[:12], scene or "?",
            )
            return {"action": "continue"}
        seen[marker] = now
        self._chatroom_image_seen = seen
        # 2026-12-30 图生图 P5：登记「本轮 Bot 回复要生图」→ 台词造型分析延后到生图结束后统一做
        # （有图带图分析、没出成图只带文字；两个 after_response hook 的先后顺序无关）。
        try:
            svc = self._svc()
            mark = getattr(svc, "mark_bot_image_pending", None)
            if callable(mark):
                mark(bot_id, session_id, pref_scene or scene, response)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[MaiKnock][造型更新] 登记本轮生图待分析失败：%r", exc)
        try:
            task = asyncio.create_task(
                self._chatroom_image_task_guard(session_id, prompt, scene)
            )
            # ⚠️⚠️ **必须落地任务引用**：`create_task` 的返回值不留引用，任务可能在
            #   执行到中途被垃圾回收 ⇒ 表现就是「开关开着、没有图、日志全空」
            #   （2026-12-14 实机：13:32 开关=开、回复正常，却连一行生图日志都没有）。
            #   这里跟 `_readback_tasks` 用同一套：集合持引用 + 完成即摘。
            bucket = getattr(self, "_chatroom_media_tasks", None)
            if not isinstance(bucket, set):
                bucket = set()
                self._chatroom_media_tasks = bucket
            bucket.add(task)
            # ★ N-18：同时按 session 记一份，停止本轮时才能定向取消该会话在途生图
            by_sess = getattr(self, "_chatroom_media_tasks_by_session", None)
            if not isinstance(by_sess, dict):
                by_sess = {}
                self._chatroom_media_tasks_by_session = by_sess
            by_sess.setdefault(session_id, set()).add(task)

            def _media_task_done(t, _sid=session_id, _b=bucket, _m=by_sess):
                _b.discard(t)
                s = _m.get(_sid)
                if isinstance(s, set):
                    s.discard(t)
                    if not s:
                        _m.pop(_sid, None)

            task.add_done_callback(_media_task_done)
            logger.info(
                "[MaiKnock][媒体开关] 已起生图任务（session=%s 提示词%d字 在途%d个）",
                session_id[:12], len(prompt), len(bucket),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 起生图任务失败：%r", exc)
        return {"action": "continue"}

    @HookHandler(
        "maisaka.replyer.after_response",
        name="maiknock_chat_appearance_update",  # 唯一名：不与 style_guard / media_image 冲突
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_chat_appearance_update(self, **kwargs: Any) -> Dict[str, Any]:
        """Bot 回复落定后：台词若明确提到造型变化，自动更新本 Bot 的人物造型。

        2026-12-21：与生图彻底解耦——生图概率设 0、不配置模型也照常更新。
        只做同步预筛 + 起后台任务，不阻塞回复；失败一律放行。
        """
        try:
            response = str(kwargs.get("response") or "")
            if not response.strip():
                return {"action": "continue"}
            # ★ N-18：已停止本轮的回复不做文字造型分析（避免靠台词改回造型/参考图）
            _sid = str(kwargs.get("session_id") or "")
            if _sid:
                try:
                    if await self._chatroom_check_stop_gate(_sid):
                        logger.info(
                            "[MaiKnock][造型更新] 已停止本轮 ⇒ 跳过文字造型分析（session=%s）",
                            _sid[:12],
                        )
                        return {"action": "continue"}
                except Exception:  # noqa: BLE001
                    pass
            svc = self._svc()
            note = getattr(svc, "note_bot_reply_appearance", None)
            if callable(note):
                note(response)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[MaiKnock][造型更新] after_response hook 跳过：%r", exc)
        return {"action": "continue"}

    async def _chatroom_push_media_notice(
        self, raw: str, *, session_id: str = "", scope: str = ""
    ) -> None:
        """★ 2026-12-09：把「媒体（生图）失败」写进**共享账本** ⇒ 页面顶部通知栏。

        ⚠️ 写账本必须走 ``ledger.run``（专属单线程池）—— 事件循环里不能同步读 SQLite。
        ⚠️ 作用域：私聊线程还是虚拟群房间 ⇒ 页面写到对应那个聊天窗口的顶部通知栏。
        ⚠️ 账本是**两台实例共用**的一份 ⇒ 哪个实例失败、哪个实例开页面都看得到。

        ⚠️ ``raw`` 是**下游返回的失败原文**（或"发图失败：…"这类已带前缀的说明），
        插件自己排版成两段：
        ① ``text``   = 通知栏里那一行（**精简版**——栏里放不下长文本，会被省略号切掉）
        ② ``detail`` = 完整说明（页面挂在 ``title`` 上，鼠标悬停才看得到）
        """
        ledger = getattr(self, "_chatroom_ledger", None)
        mod = getattr(mk_chatroom, "medianotice", None) if mk_chatroom is not None else None
        if ledger is None or mod is None or not str(raw or "").strip():
            return
        if not scope:
            private_sids = set(getattr(self, "_chatroom_private_session_ids", []) or [])
            scope = (
                mod.SCOPE_PRIVATE if str(session_id) in private_sids else mod.SCOPE_ROOM
            )
        notice = mod.build_notice(
            mod.describe_image_failure_brief(raw),
            scope=scope,
            session_id=session_id,
            bot_id=str(getattr(self, "_chatroom_bot_id", "") or ""),
            detail=mod.describe_image_failure(raw),
        )
        try:
            await ledger.run(ledger.set_meta, mod.META_KEY, mod.dumps(notice))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 写生图失败提示出错：%r", exc)

    async def _chatroom_send_media_failure(
        self, session_id: str, kind: str, reason: str = ""
    ) -> None:
        """图片/语音没生成 ⇒ 在聊天流里发一条**说清原因**的友好提示。

        ★ 2026-12-17（用户拍板）：不能只说「生成失败」就静默消失 ——
        要像私聊超时那样，告诉用户「发生了什么 + 文字还在 + 下一步能做什么」。
        失败文案仍由页面 ``isMediaFailureMessage`` 识别，用来结束「等图片」轮询。

        ★ ``reason`` 是下游失败原文。以前 ``_chatroom_push_media_notice``
        定义了却从没被调用 ⇒ 顶部通知栏永远拿不到原因；现在图片失败
        同时写共享账本，``queued`` 等非失败路径照旧不写。
        """
        if not session_id:
            return
        is_image = str(kind or "").startswith("图")
        label = "图片" if is_image else "语音"
        raw = str(reason or "").strip()
        mod = getattr(mk_chatroom, "medianotice", None) if mk_chatroom is not None else None
        if is_image and mod is not None and hasattr(mod, "describe_image_failure_bubble"):
            why = str(mod.describe_image_failure_bubble(raw) or "").strip()
        else:
            why = raw[:80]
        why = str(why or "下游没有给出原因").strip().rstrip("。！!；;")
        # ★ 2026-12-24：所有聊天流里的失败气泡统一一种格式——
        #   「⚠️ {图片|语音}这次没出来：{原因}。{操作提示}」
        #   ⇒ 页面 isMediaFailureMessage 与 memory_write.is_system_notice 同一口径，
        #   系统提示不再被旁听记忆补写当成「谁说过的话」写进人物画像。
        #   审核失败也走同一格式，原因段保持一句话，不堆解释（完整原因仍进顶部通知栏）。
        if is_image:
            # ★ 2026-12-28：尾部「下一步」按失败类型给（如额度耗在思考上 ⇒ 改完再发不贴切）。
            tip = "文字回复已照常发出，改完再发一句就能重试。"
            tip_rule = getattr(mod, "image_failure_retry_tip", None) if mod is not None else None
            if callable(tip_rule):
                try:
                    tip = str(tip_rule(raw) or tip)
                except Exception:  # noqa: BLE001
                    pass
            # 2026-12-28：``tip`` 为空（如提示词优化额度耗在思考上）时不拼尾句，只给原因。
            text = (
                f"⚠️ {label}这次没出来：{why}。{tip}" if tip
                else f"⚠️ {label}这次没出来：{why}。"
            )
        else:
            # 黄字强制语音：文字也不发 ⇒ 提示里不能说「文字已照常发出」。
            text = f"⚠️ {label}这次没出来：{why}。这条回复按「必须带语音」设置整条取消，稍后再试即可。"
        try:
            await self.ctx.send.text(text, session_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 发失败提示气泡出错：%r", exc)
        if is_image and raw:
            await self._chatroom_push_media_notice(raw, session_id=session_id)

    async def _chatroom_clear_media_notice(self) -> None:
        """生图成功 ⇒ 把上一条失败提示清掉（页面别再挂陈旧的红字）。"""
        ledger = getattr(self, "_chatroom_ledger", None)
        mod = getattr(mk_chatroom, "medianotice", None) if mk_chatroom is not None else None
        if ledger is None or mod is None:
            return
        try:
            await ledger.run(ledger.set_meta, mod.META_KEY, "")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 清除生图失败提示出错：%r", exc)

    def _chatroom_mark_scene_failed(self, session_id: str, scene: str) -> None:
        """记「这一幕的生图已经失败并结束」⇒ 同一幕不再补图。

        ★ 2026-12-10（用户拍板）：生图失败 ⇒ **聊天室插件直接结束这一幕**。
        对方又说话 ⇒ 新的一幕（新的 segment id）⇒ 钩子里比不上 ⇒ 自动解封。
        """
        if not session_id or not scene:
            return
        failed = getattr(self, "_chatroom_media_failed", None)
        if not isinstance(failed, dict):
            failed = {}
            self._chatroom_media_failed = failed
        failed[session_id] = scene

    async def _media_probe_api_list(self, timeout_s: float = 8.0) -> Optional[List[Any]]:
        """拉一次 ``api.list``，**硬超时**拿不到就返回 ``None``。

        ⚠️⚠️ 为什么不用 ``call_capability(..., timeout_ms=...)``（2026-12-14 实机）：
           实测该超时在这条路径上**不生效** —— 生图任务打完「开始发现生图能力」
           后再无任何日志，150 秒也不抛超时。根因是 RPC 层把超时实现为
           ``asyncio.wait_for(内层协程)``，一旦内层吞掉取消，``wait_for`` 会
           一直等下去，永远不返回。
           ⇒ 这里改成「独立子任务 + ``asyncio.wait(timeout=)``」：超时只放弃
              **等待**、不强依赖内层配合取消 ⇒ 调用方**必然**能往下走。
        """
        probe = asyncio.create_task(
            self.ctx.call_capability("api.list", timeout_ms=int(timeout_s * 1000))
        )
        try:
            done, _pending = await asyncio.wait({probe}, timeout=timeout_s)
        except asyncio.CancelledError:
            probe.cancel()
            raise
        if not done:
            # 放弃等待：把子任务撤掉（它若真的挂死也只是一条僵尸协程，不阻塞任何人）
            probe.cancel()
            logger.warning(
                "[MaiKnock][媒体开关] api.list 超过 %.0f 秒未返回，放弃本次发现", timeout_s
            )
            return None
        try:
            data = probe.result()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] api.list 调用失败：%r", exc)
            return None
        # ⚠️⚠️ `api.list` 的返回**已经被 SDK 拆过一层**：
        #   maibot_sdk/context.py 里 `_CAPABILITY_RESULT_KEYS = {..., "api.list": "apis"}`
        #   ⇒ call_capability 直接返回 **列表本身**，不是 {"apis": [...]}。
        #   （2026-12-14 实机：按 dict 取 ⇒ 永远取空 ⇒ 日志「本次共 0 个」，
        #     看着像「宿主没暴露 API」，其实是自己解析错了。）
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            apis = data.get("apis")
            return apis if isinstance(apis, list) else []
        logger.warning("[MaiKnock][媒体开关] api.list 返回了意外类型：%r", type(data).__name__)
        return []

    async def _media_image_api_loop(self) -> None:
        """后台把「生图 API」发现一次并缓存（**不在 hook 里现调**，理由见探针注释）。

        ⚠️ 必须放后台：``on_load`` 里 await 任何「插件→宿主」RPC 都可能与宿主的
           组件调用互等（见 on_load 处那段注释，实机踩过 Runner 永不 ready）。
        ⚠️ 找不到就隔一会儿再试：绘图插件可能比本插件晚加载 / 被临时禁用。
        """
        delay = 12.0
        misses = 0
        while True:
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
            if getattr(self, "_chatroom_image_api_cache", None):
                return
            apis = await self._media_probe_api_list()
            if apis is None:
                misses += 1
                delay = 60.0
                continue
            api = _pick_image_api(apis)
            if api:
                self._chatroom_image_api_cache = api
                logger.info(
                    "[MaiKnock][媒体开关] 已发现生图能力并缓存：%s（本次共 %d 个 API）",
                    str(api.get("full_name") or api.get("name") or "?"),
                    len(apis),
                )
                return
            misses += 1
            # 前 5 次说清楚，之后降噪（避免每 60 秒刷一行）
            if misses <= 5:
                logger.info(
                    "[MaiKnock][媒体开关] 暂未发现生图 API（本次共 %d 个），稍后重试", len(apis)
                )
            delay = 60.0 if misses <= 10 else 300.0

    async def _chatroom_image_scene_guard(
        self, session_id: str, scene: str, checkpoint: str
    ) -> bool:
        """仅在下一幕开始前允许补发当前幕生图。

        生图任务脱离回复后台执行，可能在下一幕台词已经发出后才完成。此时再补图，
        用户会看到已结束的上一幕突然冒图。调下游前和发送前各检查一次共享账本
        最新幕，按图片任务携带的稳定 segment_id 阻止迟到图片跨幕插入。
        开关只在 after_response 起任务时按本幕快照判定；后续用户改开关不取消本幕任务。
        """
        session_id = str(session_id or "")
        scene = str(scene or "")
        if not session_id or not scene:
            return True  # 兼容旧调用没有幕 id 的情况
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None:
            return True  # 尚未建立账本时保持旧行为
        try:
            segment = await ledger.run(ledger.get_segment, scene)
            if not isinstance(segment, dict):
                return True
            room_id = str(segment.get("room_id") or "")
            if not room_id:
                return True
            latest = await ledger.run(ledger.latest_segments) or {}
            current = str((latest.get(room_id) or {}).get("segment_id") or "")
            if current and current != scene:
                logger.info(
                    "[MaiKnock][媒体开关] 下一幕已开始，丢弃迟到图片（%s，session=%s 任务幕=%s 当前幕=%s）",
                    checkpoint, session_id[:12], scene, current,
                )
                return False
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[MaiKnock][媒体开关] %s 检查图片幕归属失败，取消补发以防跨幕（session=%s 幕=%s）：%r",
                checkpoint, session_id[:12], scene, exc,
            )
            return False

    def _chatroom_resolve_image_source(self, session_id: str, bot_id: str) -> tuple[str, str]:
        """同步计算某会话出图的（来源 Bot, 来源聊天），供生成后或暂存时调用。"""
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None or mk_chatroom is None:
            return "", ""
        inst_names: Dict[str, str] = {}
        ws = getattr(self, "_chatroom_workspace", None)
        if ws is not None:
            for b in mk_chatroom.hostinfo.read_bots(ws) or []:
                inst_names[str(b.get("bot_id") or "")] = str(b.get("name") or "")
        return mk_chatroom.ledger.resolve_image_source(ledger, session_id, bot_id, inst_names)

    async def _chatroom_record_image_source(
        self, session_id: str, history_job_id: str, bot_id: str
    ) -> None:
        """把刚入账的 trial_history 记录回填真实来源（来源 Bot / 来源聊天），失败不影响出图。"""
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None or not history_job_id:
            return

        def _write() -> None:
            try:
                sbot, schat = self._chatroom_resolve_image_source(session_id, bot_id)
                chat_svc = getattr(self, "_chatroom", None)
                img_svc = getattr(chat_svc, "_imagegen_service", None) if chat_svc is not None else None
                if img_svc is not None and (sbot or schat or bot_id):
                    img_svc.trial_update_source(history_job_id, sbot, schat, bot_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][生图] 回填来源失败：%r", exc)

        try:
            await ledger.run(_write)
        except Exception:  # noqa: BLE001
            pass

    async def _chatroom_image_task_guard(
        self, session_id: str, prompt: str, scene: str = ""
    ) -> None:
        """包一层：让生图任务的「被取消 / 异常」在日志里留痕。

        ⚠️ 2026-12-14 实机教训：任务在 await 里被取消时，``CancelledError``
           不是 ``Exception`` ⇒ 之前那个 ``except Exception`` 接不住 ⇒ 任务静默消失，
           日志一片空白，完全看不出断在哪。这里统一兜住并打一行收尾日志。
        """
        # ★ N-05（2026-12-31）：本次出图结果改为**任务局部**变量随调用传递，
        #   不再放 self._scene_image_result 单槽（同 Bot 双流并发出图会互相覆盖）。
        scene_result: Dict[str, Any] = {"ok": False, "image_uri": ""}
        try:
            await self._chatroom_send_image(session_id, prompt, scene, scene_result=scene_result)
        except asyncio.CancelledError:
            logger.warning("[MaiKnock][媒体开关] 生图任务被取消（session=%s）", session_id[:12])
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[MaiKnock][媒体开关] 生图任务异常退出（session=%s scene=%s）：%r",
                session_id[:12], scene or "?", exc,
            )
            await self._chatroom_send_media_failure(
                session_id, "图片", f"生图流程异常终止：{exc!r}"
            )
        finally:
            logger.info("[MaiKnock][媒体开关] 生图任务结束（session=%s）", session_id[:12])
            # 2026-12-30 图生图 P5：生图任务结束（成功 / 失败 / 取消 / 被拦）→ 跑一次「本幕造型分析」并写回
            # ★ N-18（2027-01-01）：被用户停止/取消的任务不做造型分析，防止丢弃出图改回造型
            if scene_result.get("stopped"):
                logger.info(
                    "[MaiKnock][造型更新] 本轮已停止 ⇒ 跳过本幕造型分析（session=%s）",
                    session_id[:12],
                )
            else:
                try:
                    svc = self._svc()
                    finish = getattr(svc, "finish_bot_image_scene", None)
                    if callable(finish):
                        await finish(
                            str(getattr(self, "_chatroom_bot_id", "") or ""),
                            session_id, scene,
                            image_uri=str(scene_result.get("image_uri") or ""),
                            ok=bool(scene_result.get("ok")),
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[MaiKnock][造型更新] 生图后的本幕造型分析调用失败：%r", exc)

    async def _chatroom_send_image(
        self, session_id: str, prompt: str, scene: str = "",
        *, scene_result: Optional[Dict[str, Any]] = None,
    ) -> None:
        """调绘卷插件生成图片，再**单独发一条**图片消息。

        ⚠️ 生图本身由下游插件（绘卷）执行 ⇒ 聊天室插件只当「上级」。
        ⚠️ ``scene`` = 这一幕的 id（账本 segment）⇒ 失败时用它把这一幕**结束掉**。
        ★ N-05：``scene_result`` 为任务局部结果字典（成功才写 ok/image_uri）。
        """
        # ★ 2026-12-14 诊断：任务是否真的开始跑（和「hook 没起任务」区分开）。
        logger.info(
            "[MaiKnock][媒体开关] 生图任务开始（session=%s 提示词%d字 幕=%s）",
            session_id[:12], len(prompt), scene or "?",
        )
        # 2026-12-30 图生图 P5：本次出图结果（成功才写）；生图任务结束后交给「本幕造型分析」
        # ★ N-05：任务局部传递，不再写 self._scene_image_result（并发会串台）
        if isinstance(scene_result, dict):
            scene_result.clear()
            scene_result.update({"ok": False, "image_uri": ""})
        # ★ N-18（2027-01-01 体检）：停止后不进入延迟/不调生图接口
        try:
            if await self._chatroom_check_stop_gate(session_id):
                if isinstance(scene_result, dict):
                    scene_result["stopped"] = True
                logger.info(
                    "[MaiKnock][媒体开关] 已停止本轮 ⇒ 取消本幕生图（session=%s）",
                    session_id[:12],
                )
                return
        except Exception:  # noqa: BLE001
            pass
        # ⚠️ 先等一小会儿：**保证文字已经发出去**（用户要求「文字先发，
        #    图随后单独发一条」）⇒ 图一定排在文字后面。
        #    顺带躲开「宿主正在调本插件」的 IPC 窗口（回读 / 组件调用同通道
        #    会互相等，实测能死锁 ⇒ 这里错开几秒）。
        await asyncio.sleep(_MEDIA_PUBLISH_DELAY)
        logger.info("[MaiKnock][媒体开关] 生图任务已过延迟，准备调生图接口（session=%s）", session_id[:12])
        if not await self._chatroom_image_scene_guard(session_id, scene, "调生图前"):
            return
        # ★ 2026-12-14「她画了就不补」第二道闸：延迟这几秒里她可能才把工具裸图
        #   发出来（draw_picture 跑 ComfyUI 要几十秒，图可能落在 after_response 之后）
        #   ⇒ 真去调生图接口之前再核一次，命中就整单取消，**不烧算力**。
        tool_image_marked = self._chatroom_tool_image_guard(session_id, scene)
        has_tool_image = await self._chatroom_scene_has_tool_image(session_id, scene)
        if has_tool_image:
            logger.info(
                "[MaiKnock][媒体开关] 本幕工具图已确认写入聊天室，跳过补图（session=%s 幕=%s）",
                session_id[:12], scene or "?",
            )
            return
        if tool_image_marked:
            reason = "检测到工具图片发送，但聊天室尚未确认入账；为避免重复生图费用，已取消补图"
            logger.error(
                "[MaiKnock][媒体开关] 工具图片发送未确认入账，补图已取消并提示（session=%s 幕=%s）",
                session_id[:12], scene or "?",
            )
            await self._chatroom_send_media_failure(session_id, "图片", reason)
            return
        # 2026-12-20：生图能力已内置进聊天室插件（合并自画图插件）⇒ 本地直调，
        # 不再依赖外部绘图插件的 api.list 发现结果（旧发现循环仅保留为兼容）。
        # ★ 2026-12-15 跨 Bot 生图闸门：多只 Bot 往往共用同一个下游账号
        #   （RunningHub 等按账号限并发，不充会员只有 1 个）⇒ 同一时刻只放行
        #   limit 个生图请求，其余按 FIFO 排队（闸门在共享账本里，跨进程生效）。
        #   ⚠️ 排队发生在「延迟 5 秒 + 闸门检查」之后、真调内置生图之前；
        #      拿到图/失败后立刻释放槽位（finally 由 slot 负责）。
        # ★ 2026-12-20 按 Bot 分流生图模型：没配生图模型 ⇒ 不补图（正常由上面钩子拦截，
        #   这里兜底防止配置在生图任务起跑后被删除）。
        bot_id = str(getattr(self, "_chatroom_bot_id", "") or "")
        model_id = await self._resolve_bot_image_model(bot_id)
        if not model_id:
            logger.warning(
                "[MaiKnock][媒体开关] 当前 Bot 未配置生图模型，跳过补图（session=%s bot=%s）",
                session_id[:12], bot_id[-6:],
            )
            # ★ 2026-12-23：正常 Bot 不静默 —— 发气泡把「没配置生图模型」说清楚。
            await self._chatroom_send_media_failure(session_id, "图片", "未配置生图模型")
            return
        # ★ 2026-12-21：按 Bot 分流生图语言/风格（自动补图链路）。
        #   与「替我想配图」链路一致：读本 Bot 专属配置，不再落到 host 的固定 en/sfw 缺省。
        prompt_language, prompt_style = "en", "sfw"
        try:
            prompt_language, prompt_style = await self._resolve_bot_image_prompt(bot_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 读取 Bot 生图语言/风格失败，按缺省 en/sfw：%r", exc)

        async def _call_image_cap():
            try:
                svc = self._svc()
                res = await svc._imagegen().generate_image(
                    prompt, model_id=model_id, prompt_context="roleplay", optimize_prompt=True,
                    prompt_language=prompt_language, prompt_style=prompt_style, include_image=False,
                    # 2026-12-20：聊天里的补图 ⇒ 可能是在画 Bot 自己，走人物造型窗口判断。
                    apply_appearance=True,
                )
                return res, None
            except Exception as exc:  # noqa: BLE001
                return None, exc

        gate_mgr = self._chatroom_media_gate_mgr()
        result = None
        call_exc = None
        if gate_mgr is not None:
            g_limit, g_wait = self._chatroom_media_gate_settings("image")
            gate_key = f"image:{model_id}"
            gate_label = "生图 session=%s 幕=%s 模型=%s 提示词=%s" % (
                session_id[:12], scene or "?", model_id, (prompt or "")[:40]
            )
            async with gate_mgr.slot(
                gate_key, limit=g_limit, label=gate_label, wait_timeout=g_wait
            ) as gate_ok:
                if not gate_ok:
                    logger.warning(
                        "[MaiKnock][媒体开关] 生图排队超时（等了 %.0fs 仍未轮到，session=%s）",
                        g_wait, session_id[:12],
                    )
                    await self._chatroom_send_media_failure(
                        session_id, "图片", f"生图排队超时（等了 {g_wait:.0f}s 仍未轮到）"
                    )
                    return
                if not await self._chatroom_media_lease_guard(gate_ok, "生图"):
                    await self._chatroom_send_media_failure(
                        session_id, "图片", "生图闸门租约失效，已放弃生成"
                    )
                    return
                result, call_exc = await _call_image_cap()
        else:
            result, call_exc = await _call_image_cap()
        if call_exc is not None:
            logger.warning("[MaiKnock][媒体开关] 调生图接口失败：%r", call_exc)
            # 2026-12-14 文档4.5：生成失败 ⇒ 发 1 条文字气泡提示异常终止（不静默）。
            await self._chatroom_send_media_failure(session_id, "图片", repr(call_exc))
            return
        payload = _unwrap_api_result(result)
        if not isinstance(payload, dict) or not payload.get("success"):
            err_text = str((payload or {}).get("error") or payload or "")[:300]
            # ★ 2026-12-27（用户拍板）：内置生图下「排队超时 / QUEUED」不会再补发 ——
            #   旧注释说的「绘卷随后会把图发出来」只适用于已废弃的外置绘卷链路；
            #   内置管线在 ComfyUI 被占用、解密/主任务排不上队时，会删掉滞留任务并返回 QUEUED。
            #   ⇒ 不能再静默 return：必须发一条友好气泡（+ 顶部通知）说明本次没图，
            #   文字回复照常保留，稍后再发一句即可重试。
            if _chatroom_is_image_queued(err_text):
                logger.info(
                    "[MaiKnock][媒体开关] 生图排队超时（未出图，发气泡提示；幕=%s）：%s",
                    scene or "?", err_text[:120],
                )
                await self._chatroom_send_media_failure(session_id, "图片", err_text)
                return
            # 2026-12-14 文档4.5：生成失败 ⇒ 发 1 条文字气泡提示异常终止（不静默、不封幕）。
            logger.warning(
                "[MaiKnock][媒体开关] 生图失败：%s", str(payload)[:200]
            )
            await self._chatroom_send_media_failure(session_id, "图片", err_text)
            return
        history_job_id = str(payload.get("history_job_id") or "")
        if not history_job_id:
            logger.error("[MaiKnock][媒体开关] 生图接口未返回绘图历史编号，停止发送未入总账的图片")
            await self._chatroom_send_media_failure(session_id, "图片", "绘图历史记录缺失，已取消发图")
            return
        # 2026-12-25 D-02：自动按真实聊天对象记录本图来源（来源 Bot / 来源聊天）
        await self._chatroom_record_image_source(session_id, history_job_id, bot_id)
        image_api = _sys.modules.get("maichat_chatroom.imageapi")
        if image_api is None:
            await self._chatroom_send_media_failure(session_id, "图片", "聊天室生图接口未加载")
            return
        logger.info(
            "[MaiKnock][媒体开关] 开始读取绘图历史：session=%s scene=%s history_id=%s",
            session_id[:12], scene or "?", history_job_id,
        )
        image_base64 = await image_api.fetch_image_history(self.ctx, history_job_id)
        if not image_base64:
            logger.error(
                "[MaiKnock][媒体开关] 绘图历史读取返回空：session=%s scene=%s history_id=%s",
                session_id[:12], scene or "?", history_job_id,
            )
            await self._chatroom_send_media_failure(session_id, "图片", "无法从绘图插件历史读取图片")
            return
        final_prompt = str(payload.get("final_prompt") or prompt)
        original_prompt = str(payload.get("original_prompt") or prompt)
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is not None:
            try:
                image_bytes = base64.b64decode(image_base64.split(",", 1)[-1], validate=True)
                image_hash = hashlib.sha256(image_bytes).hexdigest()
                prompt_record = json.dumps(
                    {"original": original_prompt, "final": final_prompt}, ensure_ascii=False
                )
                saved = await ledger.run(ledger.save_image_prompt, image_hash, prompt_record)
                if not saved:
                    logger.warning(
                        "[MaiKnock][媒体开关] 图片悬浮提示映射未写入：session=%s hash=%s",
                        session_id[:12], image_hash[:12],
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][媒体开关] 保存图片提示词悬浮记录失败：%r", exc)
        if not await self._chatroom_image_scene_guard(session_id, scene, "发图片前"):
            return
        # ★ N-18：生图完成后、真正发图前再查一次停止闸门（ctx.send.image 不经过 before_send）
        try:
            if await self._chatroom_check_stop_gate(session_id):
                if isinstance(scene_result, dict):
                    scene_result["stopped"] = True
                logger.info(
                    "[MaiKnock][媒体开关] 已停止本轮 ⇒ 不发送本幕图片（session=%s）",
                    session_id[:12],
                )
                return
        except Exception:  # noqa: BLE001
            pass
        try:
            if "," in image_base64:
                _mime_header, encoded_image = image_base64.split(",", 1)
            else:
                encoded_image = image_base64
            image_bytes = base64.b64decode(encoded_image, validate=True)
            image_hash = hashlib.sha256(image_bytes).hexdigest()
            send_result = await self.ctx.send.image(
                encoded_image,
                session_id,
                return_details=True,
                sync_to_maisaka_history=True,
                maisaka_source_kind="guided_reply",
            )
            if isinstance(send_result, dict):
                result_ok = bool(send_result.get("sent", send_result.get("success", False)))
                sent_message_id = str(send_result.get("message_id") or "")
            else:
                result_ok = send_result is True
                sent_message_id = ""
            logger.info(
                "[MaiKnock][媒体开关] 图片发送调用返回：sent=%s message_id=%s session=%s history_id=%s hash=%s",
                result_ok, sent_message_id[:24] or "?", session_id[:12],
                history_job_id, image_hash[:12],
            )
            if not result_ok:
                raise RuntimeError("宿主 send.image 返回失败")
            await self._chatroom_clear_media_notice()
            # 2026-12-30 图生图 P5：记下本次成功出的图（data URI），供生图结束后的「本幕造型分析」看图
            try:
                if isinstance(image_base64, str) and image_base64.startswith("data:image/"):
                    scene_image_uri = image_base64
                else:
                    scene_image_uri = "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")
                if isinstance(scene_result, dict):
                    scene_result["ok"] = True
                    scene_result["image_uri"] = scene_image_uri
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock][媒体开关] 发送图片失败：%r", exc)
            await self._chatroom_send_media_failure(session_id, "图片", f"发图失败：{exc!r}")

    @HookHandler(
        "maisaka.replyer.after_response",
        name="maiknock_style_guard_after",  # ⚠️ 不能与 before 同名：宿主组件表按 full_name 全局唯一，
        #     同名会让 after 覆盖 before 的注册条目 → 契约注入静默失效（2026-11-23 实机踩坑）
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_replier_style_enforce(self, **kwargs):
        """响应后：①显式内心标记转换 → ②缺块判定（打回重生，上限 1 次）→ ③按开关删块。

        ⚠️ 改写与重生一个回合二选一（宿主先改写再判重生，同时返回语义错乱）；
        ⚠️ retry_count >= max_retries 时不再打回，接受当前回复（尽力保证，非数学保证）。
        """
        session_id = str(kwargs.get("session_id") or "")
        sg = await self._f4_gate(session_id)
        if sg is None:
            return {"action": "continue"}
        response = str(kwargs.get("response") or "")
        if not response.strip():
            return {"action": "continue"}

        fmt = sg.get("format") if isinstance(sg.get("format"), dict) else {}
        markers_raw = fmt.get("inner_markers")
        markers = (
            [str(m) for m in markers_raw if str(m).strip()]
            if isinstance(markers_raw, list) else None
        )
        try:
            max_retries = int(fmt.get("max_retries", 2))
        except (TypeError, ValueError):
            max_retries = 2
        retry_inner = str(fmt.get("retry_reason_inner") or "").strip() or None
        retry_action = str(fmt.get("retry_reason_action") or "").strip() or None
        try:
            retry_count = int(kwargs.get("retry_count") or 0)
        except (TypeError, ValueError):
            retry_count = 0

        inner_enabled, action_enabled = self._f4_blocks(sg)
        # F-09（0.2.3 测试报告）：打回重生的指令按开关状态生成——关掉另一侧时
        # 明确告诉模型「禁写不等于可以省略」，降低二次重生率
        if not retry_inner:
            retry_inner = (
                "刚才的回复漏了【】内心想法——这不能省。请重新输出整条回复："
                "每段先用【】写她此刻真实但没说出口的想法，再说话。"
                + ("同时仍然不要出现任何（）动作/环境描写。" if not action_enabled else "")
            )
        if not retry_action:
            retry_action = (
                "刚才的回复漏了（）动作/环境描写——这不能省。请重新输出整条回复："
                "每段先用（）写贴合当下情绪的肢体动作或环境描写，再说话。"
                + ("注意：禁写内心想法不代表可以省略（），不要连动作一起丢掉。" if not inner_enabled else "")
            )
        result = mk_style_guard.enforce(
            response,
            inner_enabled=inner_enabled,
            action_enabled=action_enabled,
            markers=markers,
            retry_reason_inner=retry_inner,
            retry_reason_action=retry_action,
        )

        # ---- 缺块 → 打回重生（二选一：不产出改写文本）----
        if result.retry_reason:
            if retry_count >= max_retries:
                logger.info(
                    "[MaiKnock] 缺块（%s）但已达插件侧重生上限（retry_count=%s max=%s），放行当前回复",
                    result.matched_rule, retry_count, max_retries,
                )
                # 放行也要过第④步换行规整（被动技能：所有路径都生效）
                settled = mk_style_guard.normalize_paragraph_breaks(
                    response, inner_enabled=inner_enabled, action_enabled=action_enabled)
                if settled != response:
                    return {"action": "continue", "modified_kwargs": {"response": settled}}
                return {"action": "continue"}
            logger.info(
                "[MaiKnock] 缺块打回重生：%s（session=%s retry_count=%s）",
                result.matched_rule, session_id[:12] or "（空）", retry_count,
            )
            return {"action": "continue", "modified_kwargs": {
                "retry": True,
                "retry_reason": result.retry_reason,
                "matched_regex": result.matched_rule,
            }}

        # ---- ①②③ 格式问题 → 代码改写（免费、确定）----
        final = result.final_text if result.final_text is not None else response
        # ---- ④ 段落间空行（被动技能，所有字数档位生效）----
        settled = mk_style_guard.normalize_paragraph_breaks(
            final, inner_enabled=inner_enabled, action_enabled=action_enabled)

        if settled != response:
            parts = []
            if result.converted:
                parts.append(f"内心标记转换 {result.converted} 处")
            if result.deleted_inner:
                parts.append(f"删内心块 {result.deleted_inner} 处")
            if result.deleted_action:
                parts.append(f"删动作块 {result.deleted_action} 处")
            if result.empty_body_protected:
                parts.append("空正文保护生效（保留原文）")
            if settled != final:
                parts.append("段落空行规整")
            logger.info("[MaiKnock] 已改写回复：%s", "；".join(parts) or "（微调）")
            return {"action": "continue", "modified_kwargs": {"response": settled}}
        return {"action": "continue"}

    # ------------------------------------------------------------------
    # 功能 A 回复字数配置（软约束；无硬截断）
    #
    # 只挂一个 hook：before_model_request 注入字数契约到 items 末尾。
    # 契约没有代码层截断；口径仍是全文（含【】（）），但 2026-12-16 起措辞是
    # 「大致范围 + 不要逐字数数」——硬上限曾让 Replyer 花 13~27 秒反复验算字数。
    #
    # ⚠️ 返回协议一律 {"action":"continue","modified_kwargs":{...}}；
    #    before hook 必须复制**整份** kwargs 再改 items（只回 {"items":...} 会丢
    #    item_schema_version 等字段，宿主整包丢弃）。
    # ⚠️ 小说体/字数两个契约的 item_id 不同（style-guard-contract / reply-length-contract），
    #    各自幂等注入、互不覆盖。
    # ------------------------------------------------------------------

    @HookHandler(
        "maisaka.replyer.before_model_request",
        name="maiknock_reply_length",  # 字母序：r < s，排在 maiknock_style_guard 之前；无依赖
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_reply_length_contract(self, **kwargs):
        """字数请求前：注入字数范围契约（软约束），让模型第一遍就写在范围内。"""
        if mk_reply_length is None:
            return {"action": "continue"}
        try:
            cfg = await self._plugin_config()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MaiKnock] 配置读取失败，本轮字数约束不生效：%r", exc)
            return {"action": "continue"}
        rl = cfg.get("reply_format") if isinstance(cfg, dict) else None
        if not isinstance(rl, dict):
            rl = cfg.get("reply_length") if isinstance(cfg, dict) else None  # 兼容合并前的旧配置节
        if not isinstance(rl, dict):
            rl = {}
        # 手改 config.toml 可能留下旧版两个数字键（0.3.1）——兼容读取，但以档位为准
        preset = str(rl.get("回复篇幅") or "")
        items = kwargs.get("items")
        if not isinstance(items, list) or not items:
            return {"action": "continue"}

        # 「自由」档：不注入任何字数契约，并清掉历史里可能残留的旧契约——
        # 否则从别的档切过来时，旧字数要求还挂在上下文里，等于没切（切档一致性）
        if mk_reply_length.is_free(preset):
            cleaned = mk_reply_length.strip_contract(items)
            if len(cleaned) == len(items):
                return {"action": "continue"}
            new_kwargs = dict(kwargs)
            new_kwargs["items"] = cleaned
            logger.info("[MaiKnock] 自由档：已清除 %s 条历史字数契约", len(items) - len(cleaned))
            return {"action": "continue", "modified_kwargs": new_kwargs}

        lo, hi = mk_reply_length.limits_from_preset(preset)
        contract = mk_reply_length.build_contract(lo, hi)
        new_items = mk_reply_length.inject_contract(items, contract, timestamp=self._f2_now_iso())
        new_kwargs = dict(kwargs)
        new_kwargs["items"] = new_items
        logger.info("[MaiKnock] 字数契约已注入：档位=%s，要求 %s-%s 字", preset, lo, hi)
        return {"action": "continue", "modified_kwargs": new_kwargs}

    # ------------------------------------------------------------------
    # 18禁总阀波及正常 Bot 回复（2026-12-25；2026-12-25 D-12 改双档文案）
    #   总阀状态在共享账本 meta（与前端右下角开关同源）：
    #   开 → 往插件聊天室的 before_model_request items 末尾注入 NSFW 强化句；
    #   关 → 同一 item_id **覆盖**为温和 SFW 约束句（切档不残留，不是清空了事）。
    #   仅作用于聊天室会话；原生 QQ 流只清残留、不注入，也不碰生图提示词开关。
    # ------------------------------------------------------------------
    _NSFW_CONTRACT_ITEM_ID = "maiknock-nsfw-master-contract"

    async def _chatroom_known_session_ids(self) -> set:
        """聊天室已知会话集合（虚拟群 + 成员私聊流），5 秒缓存避免每次 hook 查库。

        2026-12-25 D-01：账本读一律走 ``ledger.run``（专属线程），不在事件循环上同步抢锁。
        """
        stamp = int(time.time() // 5)
        cached = getattr(self, "_nsfw_sids_cache", None)
        if cached and cached[0] == stamp:
            return cached[1]
        sids: set = set()
        ledger = getattr(self, "_chatroom_ledger", None)
        if mk_chatroom is not None and ledger is not None:
            ident = mk_chatroom.identity
            try:
                rooms = await ledger.run(ledger.list_rooms)
                members = await ledger.run(ledger.list_members)
                for r in rooms or []:
                    rid = str(r.get("room_id") or "")
                    if rid:
                        gid = str(r.get("group_id") or "") or ident.virtual_group_id(rid)
                        sids.add(ident.session_id_for_group(gid))
                for m in members or []:
                    acc = str(m.get("account") or "")
                    if acc:
                        sids.add(ident.session_id_for_private(
                            acc, str(m.get("platform") or ident.DEFAULT_PLATFORM)
                        ))
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock] 读取聊天室会话清单失败：%r", exc)
        self._nsfw_sids_cache = (stamp, sids)
        return sids

    @HookHandler(
        "maisaka.replyer.before_model_request",
        name="maiknock_nsfw_master_contract",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_nsfw_master_contract(self, **kwargs):
        """18禁总阀：开 → 注入 NSFW 强化句；关 → 同 item_id 覆盖为温和 SFW 约束句。

        仅对聊天室会话注入；非聊天室会话若残留本插件契约 item 则清掉后放行。
        """
        items = kwargs.get("items")
        if not isinstance(items, list) or not items or mk_chatroom is None or mk_style_guard is None:
            return {"action": "continue"}
        item_id = self._NSFW_CONTRACT_ITEM_ID

        def _is_ours(it):
            return isinstance(it, dict) and isinstance(it.get("meta"), dict) and it["meta"].get("item_id") == item_id

        # D-01：先做会话判定（走缓存），原生 QQ 流无残留时直接放行，不读总阀、不碰账本锁。
        sid = str(kwargs.get("session_id") or "")
        in_room = sid in await self._chatroom_known_session_ids()
        if not in_room:
            if not any(_is_ours(it) for it in items):
                return {"action": "continue"}
            new_kwargs = dict(kwargs)
            new_kwargs["items"] = [it for it in items if not _is_ours(it)]
            return {"action": "continue", "modified_kwargs": new_kwargs}
        ledger = getattr(self, "_chatroom_ledger", None)
        if ledger is None:
            on = False
        else:
            on = await ledger.run(mk_chatroom.ledger.master_nsfw_enabled, ledger)
        # D-12（用户拍板）：开=色情化强化句；关=温和 SFW 约束句（同一 item_id 覆盖，切档不残留）
        sentence = (
            mk_chatroom.ledger.MASTER_NSFW_SENTENCE if on
            else mk_chatroom.ledger.MASTER_SFW_SENTENCE
        )
        base = [it for it in items if not _is_ours(it)]
        base.append(mk_style_guard.build_contract_item(
            sentence,
            item_id=item_id, timestamp=self._f2_now_iso(),
        ))
        new_kwargs = dict(kwargs)
        new_kwargs["items"] = base
        return {"action": "continue", "modified_kwargs": new_kwargs}

    # ------------------------------------------------------------------
    # 麦麦聊天室 · 分段守卫（S7）
    #
    # ⚠️ **这个 hook 跟上面几个不是一类**：
    #    上面几个是「请求前注入契约」（replyer 侧），
    #    这个是「回复后处理前改策略」（reply 侧）——
    #    宿主专门留的口子，让插件能按**单次回复**关掉分段。
    #
    # ⚠️ **为什么要按会话关**：
    #    聊天室的回复是小说体（内心+动作+台词挤一段），拆开就散了
    #    ⇒ 聊天室要**整条一个气泡**；
    #    但全局 `[response_splitter] enable` 是**一刀切**的
    #    ⇒ 开着它，QQ/微信真群聊也会被拆 ⇒ 不能用它。
    #
    # ⚠️ **只关 enable_splitter，不用 skip_post_process** ——
    #    后者会把错别字注入等**全部**后处理一起关掉。
    # ------------------------------------------------------------------

    @HookHandler(
        "maisaka.reply.before_post_process",
        name="maichat_splitter_guard",  # ⚠️ 全局唯一：宿主组件表按 full_name 索引，同名会互相覆盖
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def _hook_chatroom_splitter_guard(self, **kwargs):
        """聊天室会话 ⇒ 关掉本次回复的分段（整条一个气泡）。

        ⚠️ **判据只能是 session_id**：载荷里既没有 platform 也没有 group_id，
        而 session_id **恒为 md5** ⇒ 只能自己算 hash，不能靠字符串前缀找群聊。

        ⚠️ **非聊天室的会话一律原样放行**（不带 modified_kwargs）
        ⇒ **真群聊绝不会被误伤**。
        """
        if mk_chatroom is None:
            return {"action": "continue"}
        session_id = str(kwargs.get("session_id") or "")
        if not session_id:
            return {"action": "continue"}
        # 房间 → session_id 快照（账本里的房间；读不到就用内存里的）
        sessions = self._chatroom_room_sessions()
        # ⚠️ 私聊 session 单独补进**守卫用的这份**（2026-11-30）：
        #    不能塞进回读的 session→room map（会写错 room_id 让语音消失），
        #    但分段守卫只认 session_id ⇒ 在这里合并是安全的。
        private = list(getattr(self, "_chatroom_private_session_ids", []) or [])
        guard_sessions = dict(sessions)
        for sid in private:
            guard_sessions.setdefault(sid, "")
        # ★ 2026-12-23 删掉原来的 `if not sessions: return` 短路：
        #    room 表为空时群聊快照就是空 dict ⇒ 直接放行 ⇒ 私聊名单根本没参与判断
        #    （实测傀儡私聊整条回复被拆成细碎气泡）。
        #    快照不命中（新建房间/新建傀儡/快照滞后）⇒ 实时查一次账本兜底。
        if session_id not in guard_sessions:
            try:
                for sid in await self._chatroom_live_session_ids():
                    guard_sessions.setdefault(sid, "")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 分段守卫实时名单兜底异常：%r", exc)
        if not guard_sessions:
            return {"action": "continue"}
        # ⚠️ **整包复制** —— 只回 {"enable_splitter": False} 会让其余 required 字段全丢
        #    ⇒ 宿主 ``reply.py:121`` 读到 None ⇒ ``_require_hook_bool`` 抛 TypeError
        #    ⇒ **整条回复报错**。详见 chatroom/splitter_guard.py 的注释。
        result = mk_chatroom.splitter_guard.build_hook_result(
            kwargs, session_id, guard_sessions.keys()
        )
        if result is None:
            return {"action": "continue"}
        if "modified_kwargs" in result:
            logger.info(
                "[MaiKnock][聊天室] 分段已关（session=%s）：本次回复整条一个气泡",
                session_id[:12],
            )
        return result

    # ------------------------------------------------------------------
    # 麦麦聊天室 · 气泡合一（第二道闸门，2026-12-07）
    #
    # ⚠️ **跟上面那道是两道不同的闸门**：
    #    上面是「回复后处理**前**」让宿主别拆（正常情况下这就够了）；
    #    这道是「宿主**已经拆完**、准备发出去之前」把分段并回一段。
    #
    # ⚠️ **为什么需要第二道**（实测 2026-12-07 07:04:06）：
    #    那天那条回复被拆成 3 个气泡，日志里**没有**「分段已关」——
    #    因为那一刻插件运行时正被宿主的 file_watcher 重启（07:04:06 卸载、
    #    07:04:08 重新加载），钩子整个不在场。
    #    ⇒ 只要插件在场，这道闸门就能把「已经拆开的分段」重新并成一段；
    #    插件不在场的那一两秒由回读器的数据侧兜底（见 chatroom/collector.py）。
    #
    # ⚠️ **order=EARLY**：必须排在别的 after_split 处理器（宿主内置的错别字插件）
    #    **前面** —— 先并成一段，后面的处理器才不会把「更正气泡」并进正文里。
    #    （本机错别字插件已关：config/builtin_plugins/chinese_typo/config.toml）
    #
    # ⚠️ **宿主协议很严**（src/maisaka/builtin_tool/context.py:403-428）：
    #    返回的 segments 必须非空、每项恰好四个键、类型全对，
    #    **任何一条不满足宿主直接抛 ValueError ⇒ 整条回复报错**。
    #    所以 splitter_guard.merge_segments 只在能产出合法结果时才动手。
    # ------------------------------------------------------------------

    @HookHandler(
        "maisaka.reply.after_split",
        name="maichat_after_split_merge",  # ⚠️ 全局唯一：宿主组件表按 full_name 索引
        mode=HookMode.BLOCKING,
        order=HookOrder.EARLY,
    )
    async def _hook_chatroom_after_split_merge(self, **kwargs):
        """聊天室会话 ⇒ 把宿主拆开的分段并回一段（整条一个气泡）。"""
        if mk_chatroom is None:
            return {"action": "continue"}
        session_id = str(kwargs.get("session_id") or "")
        if not session_id:
            return {"action": "continue"}
        # 房间 → session_id 快照 + 私聊 session（与分段守卫同一份口径）
        sessions = self._chatroom_room_sessions()
        private = list(getattr(self, "_chatroom_private_session_ids", []) or [])
        guard_sessions = dict(sessions)
        for sid in private:
            guard_sessions.setdefault(sid, "")
        # ★ 2026-12-23 与分段守卫同一套兜底：快照不命中 ⇒ 实时查账本
        if session_id not in guard_sessions:
            try:
                for sid in await self._chatroom_live_session_ids():
                    guard_sessions.setdefault(sid, "")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[MaiKnock][聊天室] 气泡合一实时名单兜底异常：%r", exc)
        result = mk_chatroom.splitter_guard.build_after_split_result(
            kwargs, session_id, guard_sessions.keys()
        )
        if "modified_kwargs" in result:
            _segs = kwargs.get("segments")
            logger.info(
                "[MaiKnock][聊天室] 气泡已合一（session=%s）：%s 段 ⇒ 1 个气泡",
                session_id[:12],
                len(_segs) if isinstance(_segs, list) else "?",
            )
        return result



def _mk_item_text(item: Dict[str, Any]) -> str:
    """取 item 的文本（所有 text 部件拼起来）。"""
    parts = item.get("parts") or []
    return "".join(p.get("text", "") for p in parts if isinstance(p, dict))


def _f2_relabel_tool_outputs(
    items: List[Dict[str, Any]],
    msg_id_ts: Dict[str, float],
    offset_sec: float,
):
    """R6-17 第三种载体：工具结果文本里的 `HH:MM:SS[msg_id:…][说话人]正文`。

    **为什么单独处理**：
    - 工具结果的文本在**顶层 `output` 字段**（不在 `parts` 里）
      ⇒ `_mk_item_text` 对它返回空串；
    - 该载体只在**工具结果文本**里出现（对话历史用的是 `[HH:MM:SS] 说：` 形态）。

    **时间源 = msg_id 反查**（`get_recent` 的消息里有展示用短 id + 真实时刻）。
    ⚠️ **查不到 msg_id ⇒ 原样保留**（宁可少改不可错改）——
    只有 `HH:MM:SS` 没有日期时，无法换算成故事时刻。

    :returns: ``(新 items, 改了几处)``
    """
    if mk_carriers is None or not msg_id_ts:
        return items, 0

    changed = 0
    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or item.get("item_type") != "FunctionCallOutputItem":
            out.append(item)
            continue
        output = item.get("output")
        if not isinstance(output, str) or not output:
            out.append(item)
            continue

        hits = mk_carriers.classify_tool_prefixes(output)
        if not hits:
            out.append(item)
            continue

        buf: List[str] = []
        cursor = 0
        did = False
        for hit in hits:
            mid = hit.msg_id
            if not mid or mid not in msg_id_ts:
                continue  # 查不到 ⇒ 保留
            buf.append(output[cursor:hit.hms_start])
            buf.append(mk_carriers.format_story(msg_id_ts[mid], offset_sec, with_date=True))
            cursor = hit.hms_end
            did = True
        if not did:
            out.append(item)
            continue
        buf.append(output[cursor:])
        new_item = dict(item)
        new_item["output"] = "".join(buf)
        out.append(new_item)
        changed += 1

    return out, changed


def _mk_replace_item_text(item: Dict[str, Any], new_text: str) -> Dict[str, Any]:
    """返回**只替换了 text** 的新 item（⚠️ 不动 meta、不动 item_type）。"""
    new_item = dict(item)
    new_parts = []
    for p in item.get("parts") or []:
        if isinstance(p, dict) and p.get("type") == "text":
            q = dict(p)
            q["text"] = new_text
            new_parts.append(q)
        else:
            new_parts.append(p)
    new_item["parts"] = new_parts
    return new_item


def create_plugin() -> MaiKnockPlugin:
    """宿主要求的插件工厂函数。"""
    return MaiKnockPlugin()

# MaiKnock 宿主补丁手册（唯一真相源）

**适用版本：MaiBot 1.4.10 / 1.4.11** ｜ 在册补丁：1（5）

> 本文件是宿主补丁的**唯一台账 + 唯一作业单**。桌面《麦麦注意事项-宿主补丁.md》已瘦身为指针，不再维护第二份内容。
> 升级纪律、在册表、体检命令、撤销动作、给 AI 的作业单，全在这一份里。
>
> ★ **2026-12-14 升级到 1.4.11**：补丁 5 的 7 处锚点逐字核对后已重打；附项 8 的 5 份 WebUI 覆盖已按 1.4.11 内置模板重做（私聊两份启用新版「对话历史在前、可变块在后」的前缀缓存顺序）。备份 `E:\Softw\MaiBot\backups\maiknock\2026-12-14-补丁5重打前\`。

---

## 一、总览（台账）

**一句话规则**：MaiBot 不升级。确需升级 = 主动决策 → 体检 → 按本手册逐条重打 → 启动、重启、F5。

### 版本

| 项 | 值 |
|---|---|
| 锁定版本 | **MaiBot 1.4.11**（v1.4.11 发布于 2026-12-12，target commit `efa9bdf`）；上一锁定版本 1.4.10（`7be744c`） |
| 在册补丁 | **5**（本目录内编号）；当前唯一在册补丁 |

### 升级纪律

1. 禁止 `uv tool upgrade maibot` 与 WebUI 更新按钮；升级必须停宿主后执行 `uv tool install maibot==<版本> --reinstall`。
2. 升级前后体检（见下），按本手册逐条重打，再启动一次、重启、F5。
3. 升级会清空 venv：停宿主后手动补装依赖
   `uv pip install --python "%USERPROFILE%\AppData\Roaming\uv\tools\maibot\Scripts\python.exe" "av>=14,<17" "silk-python>=0.2.8,<0.3"`。
4. **uv 硬链接坑**：site-packages 与 `%LOCALAPPDATA%\uv\cache\archive-v0\` 是硬链接，直接编辑源码会连缓存一起改。`uv tool install --reinstall` 不保证恢复纯净原版；回滚靠补丁文档的反向替换，或 `uv cache clean maibot` 后重装。
   ★ 实测补充（2026-12-09）：**先 `uv cache clean maibot` 再 `--reinstall`** 才能确保拿到纯净原版——本次升级前清缓存后，安装版 14 个关键文件与上游 tag **逐字节一致**（sha256 全对）。
5. ★ **停机命令**：`maibot host shutdown -d "E:\Softw\MaiBot"`（不指定 `-d` 会找错实例，报「宿主尚未运行」）。升级前必须确认进程全部退出。

### 在册补丁

| # | 补丁 | 文件 | 解决的问题 | 上游状态 |
|---|---|---|---|---|
| 5 | 跨流记忆剧情事实写回（附：回复模板角色扮演专属化） | 5 个 prompt + `person_profile_service.py` + `person_fact_verifier.py` + **附项 8 的 5 份 WebUI 覆盖**（`data\custom_prompts\zh-CN\`，非 site-packages 补丁） | 宿主摘要提示词排除角色扮演 → 跨流记忆完全不生效；群聊回复模板偏向网络群聊 → 破坏沉浸式 RP。2026-12-06 由「中性 + 共存」改版为「角色扮演专属」；★ 2026-12-10 新增**附项 8**：回复模板固定行把「括号」列进「多余内容」→ 模型整块丢掉（）动作块、动作描写变裸文本被 TTS 当台词念，覆盖件已去掉「括号」；★ 2026-12-14 在 1.4.11 重打，锚点零差异 | **未修复**（1.4.9→1.4.10→1.4.11 相关锚点逐字节未变）；issue [#2578](https://github.com/Mai-with-u/MaiBot/issues/2578) |

### 体检命令（一键）

```bash
cd E:\Softw\MaiBot\plugins\maiknock\host_patches
python verify_patches.py
```

共 **12 项**。**1.4.11 预期 10/12 `[OK]`**：`verify_patches.py` 的 `LOCKED_VERSION` 仍写死 1.4.10，版本项必报缺失；另有 2 项对应**已归档的搁置补丁**（归档在桌面 `补丁详情\宿主补丁\1220搁置\`），不在本手册范围。补丁 5 相关的 5 项 + 附项 + 注入符 + 判定口径须全部 `[OK]`。2026-12-15 在 1.4.11 上实测 10/12，补丁 5 相关项全过。

### 撤销

| # | 撤销动作 | 代价 |
|---|---|---|
| 5 | 按 `patches\补丁5-跨流记忆剧情事实写回.md` 逐段反向替换后重启。★ **附项 8（2026-12-10，回复模板「不要输出括号」禁令解除，角色扮演专属）走的是 WebUI「Prompt 管理」用户覆盖、不是 site-packages 补丁** ⇒ 单独回滚 = 在 Prompt 管理页把 5 个模板「恢复默认」或删 `data\custom_prompts\zh-CN\` 下对应覆盖与 `.versions\`，**不需停机** | 跨流记忆再次失效（附项 8 单独回滚时：动作/环境圆括号重新开始偶发丢失、被 TTS 当台词念） |

### 详情文档

| # | 执行文档（本目录，可执行） | 背景文档（桌面 `补丁详情\`，七节体例） |
|---|---|---|
| 5 | `patches\补丁5-跨流记忆剧情事实写回.md` | `补丁详情\宿主补丁\说明-补丁文件出处与重要性.md` |

---

## 二、给人看的说明（可跳过）

聊天室（F6 私人聊天室）让多个麦麦角色持续对话，对宿主的消息链路要求很高。**在册的补丁 5 打在「记忆能不能写进去」这条必经之路上**——不打则跨流记忆完全不生效；它只改宿主安装目录里的 Python 源文件与提示词，不碰数据库、不碰配置、不碰人设。

**用法**：把整个 `host_patches/` 目录交给任何 AI 助手，说一句：

> 请按 host_patches/README.md 给我的 MaiBot 打补丁。打完跑一遍自检并给我看结果。

---

## 三、给 AI 执行者的作业单

你要做的是：在用户的 MaiBot 1.4.11（或 1.4.10）安装源码里，打上 **补丁 5**（一份独立文档，在 `patches/` 下），然后验证、汇报。

### 铁律（违反任何一条就立即停下向用户汇报）

1. **适用 MaiBot 1.4.10 / 1.4.11**。其他版本停下汇报——1.4.11 的 14 处锚点已于 2026-12-14 逐字核对通过；别的版本盲改有风险。
2. **动手前确认 MaiBot 已完全停止**（进程退出、不再回消息）。改完不重启等于没打，改着改着用户又启动会出混乱。
3. **动手前先备份**要改的文件，备份放到 site-packages 和 uv cache 之外（建议 `E:\Softw\MaiBot\backups\maiknock\<日期>\`）。
4. **代码块逐字复制**：old 块应该在目标文件里恰好出现一次，找不到、找到多次、或内容对不上，都说明基线和预期不符——停下汇报，不要凭相似猜测去改。
5. **保持 UTF-8 编码（无 BOM）、保持原有缩进**。这些文件含中文注释，编码错了会直接语法错误。
6. 只改各补丁文档指明的位置。**不要顺手格式化、不要"优化"其他代码、不要升级或降级 MaiBot。**
7. 每打完一个补丁立刻做该文档里的验证步骤；全部打完跑 `verify_patches.py`。

### 第 0 步：定位安装目录并确认版本

uv 工具方式安装的默认路径（最常见）：

```
%APPDATA%\uv\tools\maibot\Lib\site-packages\src\maisaka\
```

（即 `C:\Users\<用户名>\AppData\Roaming\uv\tools\maibot\...`）

确认方法：

- 该目录下存在 `runtime.py`、`person_fact_verifier.py` 等文件；
- 它的上一级 `site-packages\` 里存在 **`maibot-1.4.11.dist-info`**（或 1.4.10）目录——这是版本判据；
- 也可以让用户执行 `uv tool list` 核对。

如果用户不是 uv 工具方式安装：找到实际包含 `src\maisaka\runtime.py` 的目录，**同样必须确认版本是 1.4.11 / 1.4.10**，否则停下汇报。

### 第 1 步：确认已停机 + 备份

1. 问用户一句「麦麦现在停了吗」，确认 MaiBot 进程已退出。命令行确认：`Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'maibot|maisaka' }`。
2. 备份下面 **7 个**物理文件到 site-packages 与 uv cache 之外的目录：

| # | 文件 | 被哪个补丁改 |
|---|---|---|
| 1 | `src\_resources\prompts\zh-CN\main\memory\a_memorix_chat_summary.prompt` | 补丁 5 |
| 2 | `src\_resources\prompts\zh-CN\instructions\memory\planner_memory_group.prompt` | 补丁 5 |
| 3 | `src\_resources\prompts\zh-CN\main\planner\focus\planner_focus.prompt` | 补丁 5 |
| 4 | `src\A_memorix\core\utils\person_profile_service.py` | 补丁 5 |
| 5 | `src\services\person_fact_verifier.py` | 补丁 5 |
| 6 | `src\_resources\prompts\zh-CN\main\reply\group\reply_group.prompt` | 补丁 5（附项） |
| 7 | `src\_resources\prompts\zh-CN\main\reply\mai_replier\group\reply_group_mai_replier.prompt` | 补丁 5（附项，**注意路径多一层 `group\`**） |

### 第 2 步：打补丁

补丁文档自包含，里面有精确的「找到这段 → 替换为这段」操作和打完即验的命令：

- `patches/补丁5-跨流记忆剧情事实写回.md`（逐段操作自包含，文档末尾附「从旧中性版升级到角色扮演专属版」对照表；⚠️ 判定口径必须按文档写，不可改回「纯闲聊式 RP 仍排除」）

如果补丁的锚点找不到，先跑一遍 `verify_patches.py`——很可能这个补丁已经打过了（跳过即可）。

### 第 3 步：总验收

1. 运行自检（在 `host_patches/` 目录下）：

   ```
   python verify_patches.py
   ```

   预期见上方「体检命令」段的 1.4.11 口径（补丁 5 相关项须全部 `[OK]`）。如果路径不是默认安装位置，把 maisaka 目录作为参数传入：`python verify_patches.py "D:\某处\src\maisaka"`。

2. 让用户启动 MaiBot，确认启动无 Traceback。
3. 正常聊一句，能收到回复。

### 回滚

停止 MaiBot → 用第 1 步的备份覆盖回原位置 → 启动。补丁 5 可单独回滚；附项 8 走的是 WebUI「Prompt 管理」用户覆盖，单独回滚 = 在 Prompt 管理页把 5 个模板「恢复默认」或删 `data\custom_prompts\zh-CN\` 下对应覆盖与 `.versions\`，**不需停机**。

### 汇报格式

打完向用户汇报：补丁 5 的验证结果、`verify_patches.py` 的输出、是否已重启并正常回话、备份目录路径。

---

## 附 1：补丁 5 的配置侧配套（不打则跨流记忆完全不生效）

补丁 5 只解决「写什么」。以下配置决定「何时跑、范围多大」，必须同时满足：

| 配置项 | 文件 | 值 |
|---|---|---|
| `heuristic_memory_cross_chat_enabled` 等三开关 | `E:\Softw\MaiBot\config\bot_config.toml` + 插件 `config.toml` 的 `[memory_cross]` | 全 `true` |
| `chat_summary_writeback_message_threshold` | 同上两处 | 9（可按需调） |
| `heuristic_memory_recall_window_size` | 宿主 `bot_config.toml` | 10（可按需调；调回 20 召回质量更高但更费消息） |
| 相通组 `麦麦聊天室-跨流` | WebUI 相通组页，`[maiknock-managed]` 标签 | enabled、`memory` 能力、成员覆盖所有测试流 |

## 附 2：补丁 5 的文件清单与目录分工（2026-12-15 定稿）

**补丁 5 共动 12 个文件，分两批、性质不同：**

| 批次 | 数量 | 位置 | 怎么打 | 宿主升级 |
|---|---|---|---|---|
| 主补丁（文件 1–7） | **7**（5 个 `.prompt` + 2 个 `.py`） | C 盘 uv 安装包 `…\site-packages\src\` | 按 `patches\补丁5-…md` 逐段查找替换 | **会丢**，需重打 |
| 附项 8 | **5** 个 `.prompt` 覆盖件 | `E:\Softw\MaiBot\data\custom_prompts\zh-CN\` | WebUI「Prompt 管理」用户覆盖，写文件即可 | **不丢**，官方覆盖通道 |

**目录分工（别找错）：**
- `patches\补丁5-…md` = **唯一作业单，且自包含**（逐段操作 + 判定口径 + 回滚，重打只需这一份）。
- `diff\` = 历史留档，行号基于 1.4.9，**仅供参考，不要直接套**。

## 附 3：diff 目录

`diff/` 存有「纯净 1.4.9 → 打完补丁后」的参考 diff（行号基于纯净文件，仅供 AI 比对参考；**打补丁请以 `patches/` 文档的查找替换为准**，不要直接套 diff）。⚠️ **这些 diff 是 1.4.9 时期的、行号已过时**，1.4.10 重打时只作背景参考。宿主升级后补丁会被覆盖，按本目录重打；新版本是否还需要这些补丁，先看总览表的上游状态列。

> ⚠️ `diff\参考diff_补丁5_跨流记忆剧情事实写回.diff` 对应的是 **2026-12-05 中性/共存版**，不是当前的「角色扮演专属」版（2026-12-06 改版）。以 `patches\补丁5-跨流记忆剧情事实写回.md` 为准。

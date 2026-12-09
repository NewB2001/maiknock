# MaiKnock 宿主补丁手册（唯一真相源）

**适用版本：MaiBot 1.4.10（仅此版本）** ｜ 在册补丁：3（2 / 5 / 6）｜ 已退役：3（1 / 3 / 4）｜ 搁置：1（7）

> 本文件是宿主补丁的**唯一台账 + 唯一作业单**。桌面《麦麦注意事项-宿主补丁.md》已瘦身为指针，不再维护第二份内容。
> 升级纪律、在册表、体检命令、撤销动作、给 AI 的作业单，全在这一份里。
>
> ★ **2026-12-09 升级到 1.4.10**：补丁 1 / 3 / 4 **已退役**（上游原生覆盖，见在册表备注）；
> 在册补丁改为 **2 / 5 / 6**，全部按 1.4.10 纯净源码重打并通过体检（15 项全 `[OK]`）。
> 完整升级留档见 `升级记录-1.4.9到1.4.10-20261209.md`。

---

## 一、总览（台账）

**一句话规则**：MaiBot 不升级。确需升级 = 主动决策 → 体检 → 按本手册逐条重打 → 启动、重启、F5。

### 版本

| 项 | 值 |
|---|---|
| 锁定版本 | **MaiBot 1.4.10**（2026-12-07 发布，target commit `7be744c`） |
| 在册补丁 | **2 / 5 / 6**（本目录内编号）＋ **7 = ⏸️ 搁置（未打入）** |
| 已退役 | **1 / 3 / 4**（2026-12-09，v1.4.10 上游原生覆盖 ⇒ 不再重打；文档保留供追溯） |
| 舍弃 / 退役（更早） | 全局 5（重试事件不回放）、6（停止即广播空闲）已弃用；全局 1 / 3 / 3b / 4 官方已修复退役（详情见 `补丁详情\宿主补丁\`） |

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
| 2 | 资源清单与 schema 同构 | `src\maisaka\reply_supplement.py` | `indices` 引发整轮 ValidationError | **未修复（1.4.8 起自带）｜尚无 issue**（2026-12-09 五组关键词检索 0 条同因；最近邻 [#2540](https://github.com/Mai-with-u/MaiBot/issues/2540)/[#2544](https://github.com/Mai-with-u/MaiBot/issues/2544)/[#2376](https://github.com/Mai-with-u/MaiBot/issues/2376) 均不同因）；v1.4.10 起节点校验放宽为 `extra="ignore"`，`Extra inputs` 不再报，但 `inventory()` 仍给 `indices`、`PictureNode.index` 仍必填 ⇒ **根因未除，本地补丁保留**；提交用材料：`补丁详情\宿主补丁\12090619\` |
| 5 | 跨流记忆剧情事实写回（附：群聊回复模板角色扮演专属化） | 5 个 prompt + `person_profile_service.py` + `person_fact_verifier.py` | 宿主摘要提示词排除角色扮演 → 跨流记忆完全不生效；群聊回复模板偏向网络群聊 → 破坏沉浸式 RP。2026-12-06 由「中性 + 共存」改版为「角色扮演专属」 | **未修复**（1.4.9→1.4.10 相关 prompt 逐字节零差异）；issue [#2578](https://github.com/Mai-with-u/MaiBot/issues/2578) |
| 6 | 表情清单按内容去重（不再反复发同一张） | `src\maisaka\reply_supplement.py` | 同一张表情图在窗口里出现 N 次 ⇒ 清单列 N 条 ⇒ 模型连发 N 个相同表情 | **部分覆盖**：v1.4.10 已用 `_is_bot_context_message` 排除 Bot 自己发的消息、用 `recent_emoji_hashes` 排除最近用过的表情，并扩充了语义匹配冷却窗口；**但未做同图去重** ⇒ 本地补丁只剩这一层职责；issue [#2544](https://github.com/Mai-with-u/MaiBot/issues/2544) |
| 7 ⏸️ | peer 投递不触发昵称提及（**搁置**） | `src\maisaka\scenes\group\mentions.py` | 前一个 Bot 在句子里提到后一个 Bot 的名字 ⇒ 后一个被 100% 强制唤起 ⇒ 逐字复读 ⇒ 两个 Bot 说了同一段话 | **搁置未打入**：改用宿主自带开关「提及必回复」= `mentioned_bot_reply = false`（2026-12-07 已关）；执行文档保留待命；上游 issue [#2597](https://github.com/Mai-with-u/MaiBot/issues/2597)；插件侧唯一必需的配套见文末小节 |

### 已退役补丁（2026-12-09，v1.4.10 上游原生覆盖 ⇒ **不要再打**）

| # | 原补丁 | 退役原因（上游 v1.4.10 的等价实现） |
|---|---|---|
| 1 | 补充器剥离工具声明 | `reply_supplement.py`：首次请求即 `tool_choice = "none"`；误调工具时重试剥离工具定义；`builtin_tool/reply.py` 兜底「补充器失败只丢附件、保留正文」（本补丁原本没有这层）。本条 issue [#2450](https://github.com/Mai-with-u/MaiBot/issues/2450) |
| 3 | 连续相同工具调用熔断 | `reasoning_engine.py`：`MAX_IDENTICAL_TOOL_CALLS_PER_TURN = 2` + `_block_repeated_tool_call()`（第 3 次直接阻断）+ `_force_reply_without_tools`（裁掉工具只留回复手段）——比本补丁的「尾部提醒」更硬。上游 issue [#2564](https://github.com/Mai-with-u/MaiBot/issues/2564) |
| 4 | 表情检索走语义匹配 | `plugin_runtime/capabilities/data.py`：`_cap_emoji_get_by_description` 改走 `match_emoji_description()`；仅在 Embedding 未就绪时回退编辑距离。上游 issue [#2571](https://github.com/Mai-with-u/MaiBot/issues/2571) |

> 退役项由 `verify_patches.py` 的「退役补丁N 上游已覆盖」自动核查：**既确认上游带了等价实现，也确认本地没有残留**。

### 体检命令（一键）

```bash
cd E:\Softw\MaiBot\plugins\maiknock\host_patches
python verify_patches.py
```

预期 **15 项全 `[OK]`**，退出码 0：宿主版本 1.4.10 + 退役补丁1/3/4 上游覆盖确认 + 补丁 2 + 补丁 5 五项 + 补丁 5 附项 + 补丁 6 + 注入符基线 + 判定口径 + 补丁 7（**状态检查**：已打入／未打入都算通过，半打半留才算失败）。

### 撤销

| # | 撤销动作 | 代价 |
|---|---|---|
| 2 | 还原 `inventory()` 的 `(source, index)` 展开 | 重现 `indices` ValidationError |
| 5 | 按 `patches\补丁5-跨流记忆剧情事实写回.md` 逐段反向替换后重启 | 跨流记忆再次失效 |
| 6 | 还原 `inventory()` 的 `context_emojis` 内联展开、删掉 `_unique_emoji_entries()` | 回到可能连发同一张表情 |
| 7 | **已于 2026-12-07 撤销**（宿主文件保持纯净，1.4.9→1.4.10 上游未动该文件，`scenes/group/mentions.py` sha256 `9683C0D2…13422`）；日后重打后要回滚 = 删掉 `if not _is_peer_delivery(message):` 守卫、还原成裸调用 `is_mentioned = detect_text_mention(context, is_mentioned)`，并删掉 `PEER_ACCOUNT_PREFIX` / `_is_peer_delivery` 两个新增块 | 跨 Bot 复读串台回归（当前靠宿主开关「提及必回复」= false 顶着） |

> 退役补丁 1 / 3 / 4 不需要撤销动作——它们**已不在本机**（升级 1.4.10 后由上游原生实现接管）。

### 详情文档

| # | 执行文档（本目录，可执行） | 背景文档（桌面 `补丁详情\`，七节体例） |
|---|---|---|
| 1 ⛔ | `patches\补丁1-补充器剥离工具声明.md`（**已退役，勿执行**） | `补丁详情\宿主补丁\补丁2-补充器剥离工具声明.md`；**提交用材料**：`补丁详情\宿主补丁\12090605\2026-12-09-补充器误调工具致整条回复作废-bug-提交用.md`（#2450 的复现步骤 / 成因 / 查重对照 / 上游进展补全） |
| 2 | `patches\补丁2-资源清单与schema同构.md` | `补丁详情\宿主补丁\补丁7-补充器资源清单与schema同构.md`；**提交用材料**：`补丁详情\宿主补丁\12090619\2026-12-09-补充器资源清单indices致整轮校验失败-bug-提交用.md`（**尚无 issue，待提交**） |
| 3 ⛔ | `patches\补丁3-连续相同工具调用熔断.md`（**已退役，勿执行**） | `补丁详情\宿主补丁\补丁10-连续相同工具调用熔断.md` |
| 4 ⛔ | `patches\补丁4-表情检索语义匹配.md`（**已退役，勿执行**） | `补丁详情\宿主补丁\补丁11-表情描述检索用编辑距离匹配中文.md` |
| 5 | `patches\补丁5-跨流记忆剧情事实写回.md` | `补丁详情\宿主补丁\说明-补丁文件出处与重要性.md` |
| 6 | `patches\补丁6-表情复读修复.md`（**1.4.10 适配版**：只做同图去重） | `补丁详情\宿主补丁\补丁9-表情复读修复.md` |
| 7 ⏸️ | `patches\补丁7-peer投递不触发昵称提及.md`（**搁置待命，不打**） | `补丁详情\宿主补丁\补丁13-群聊昵称命中致跨Bot复读.md`（上游 issue [#2597](https://github.com/Mai-with-u/MaiBot/issues/2597)；提交用文档在 `补丁详情\宿主补丁\12070229\`） |

---

## 二、给人看的说明（可跳过）

聊天室（F6 私人聊天室）让多个麦麦角色持续对话，对宿主的消息链路要求很高。**在册的补丁 2、5、6 恰好都打在「消息能不能发出来」和「记忆能不能写进去」这条必经之路上**——补丁 2 不打会整条回复被丢弃，补丁 5 不打跨流记忆完全不生效，补丁 6 不打表情会霸屏。它们只改宿主安装目录里的 Python 源文件与提示词，不碰数据库、不碰配置、不碰人设。

补丁 1 / 3 / 4 已于 2026-12-09 随 v1.4.10 **退役**：上游原生补上了等价实现（补充器不继承工具、重复工具调用熔断、表情语义匹配），本地再打就是重复劳动且会冲突。补丁 7（跨 Bot 复读串台）**仍搁置、未打入** —— 宿主自己就有开关：群聊设置里的「提及必回复」（`chat.reply_timing.mentioned_bot_reply`）关掉即可。宿主判定「被提及」的规则是**昵称只要出现在正文里就算被叫到**，而聊天室里 Bot 互相递话用的正是 `peer.` 账号 ⇒ 前一个 Bot 在句子里提到后一个 Bot 的名字，后一个就会被 100% 强制唤起、转身去复述那句**已经答完**的话 ⇒ 两个 Bot 说了同一段话；把「提及必回复」关掉，这条强制路径就没了。⚠️ 它是**全局**开关：关掉后真群聊里提到麦麦名字也不再保证回。补丁 7 的执行文档保留待命（真需要「叫名字必回」时照它重打），上游 issue [#2597](https://github.com/Mai-with-u/MaiBot/issues/2597)（2026-12-07 提交，标签 BUG）。★ 2026-12-07 补记：**光关开关还不够** —— 插件自己会把开关写回 `true`（实测写回两次：04:20:19 启动、04:31:05 房间集合变化）⇒ 唯一必需的插件改动就是「插件不再托管这个开关」。插件侧**不再补任何强制唤起通道**（业务目标＝不在群里多嘴）；`inevitable_at_reply`（At 必回复）保持用户原值 `false`、未动。详见文末「插件侧唯一必需的配套改动」小节。

**用法**：把整个 `host_patches/` 目录交给任何 AI 助手，说一句：

> 请按 host_patches/README.md 给我的 MaiBot 打补丁。打完跑一遍自检并给我看结果。

---

## 三、给 AI 执行者的作业单

你要做的是：在用户的 MaiBot 1.4.10 安装源码里，按顺序打上 **3 个补丁**（每个补丁一份独立文档，在 `patches/` 下），然后验证、汇报。**补丁 1 / 3 / 4 已退役（上游原生覆盖，不要打）；补丁 7 已搁置，不要打**（改用宿主自带开关「提及必回复」= false）。

### 铁律（违反任何一条就立即停下向用户汇报）

1. **只适用 MaiBot 1.4.10**。版本不对就不打——文档里的代码块锚点只在 1.4.10 上验证过，别的版本盲改有风险。
2. **动手前确认 MaiBot 已完全停止**（进程退出、不再回消息）。改完不重启等于没打，改着改着用户又启动会出混乱。
3. **动手前先备份**要改的文件，备份放到 site-packages **和 uv cache 之外**（建议 `E:\Softw\MaiBot\backups\maiknock\<日期>\`）。
4. **代码块逐字复制**：old 块应该在目标文件里恰好出现一次，找不到、找到多次、或内容对不上，都说明基线和预期不符——停下汇报，不要凭相似猜测去改。
5. **保持 UTF-8 编码（无 BOM）、保持原有缩进**。这些文件含中文注释，编码错了会直接语法错误。
6. 只改各补丁文档指明的位置。**不要顺手格式化、不要"优化"其他代码、不要升级或降级 MaiBot。**
7. 每打完一个补丁立刻做该文档里的验证步骤；全部打完跑 `verify_patches.py`。
8. ⛔ **不要打已退役的补丁 1 / 3 / 4**。它们在 v1.4.10 上会与上游实现重复或冲突。

### 第 0 步：定位安装目录并确认版本

uv 工具方式安装的默认路径（最常见）：

```
%APPDATA%\uv\tools\maibot\Lib\site-packages\src\maisaka\
```

（即 `C:\Users\<用户名>\AppData\Roaming\uv\tools\maibot\...`）

确认方法：

- 该目录下存在 `runtime.py`、`reply_supplement.py` 等文件；
- 它的上一级 `site-packages\` 里存在 **`maibot-1.4.10.dist-info`** 目录——这是版本为 1.4.10 的判据；
- 也可以让用户执行 `uv tool list` 核对。

如果用户不是 uv 工具方式安装：找到实际包含 `src\maisaka\runtime.py` 的目录，**同样必须确认版本是 1.4.10**，否则停下汇报。

### 第 1 步：确认已停机 + 备份

1. 问用户一句「麦麦现在停了吗」，确认 MaiBot 进程已退出。命令行确认：`Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'maibot|maisaka' }`。
2. 备份下面 **8 个**物理文件到 site-packages 与 uv cache 之外的目录（补丁 2/6 共用第 1 个）：

| # | 文件 | 被哪个补丁改 |
|---|---|---|
| 1 | `src\maisaka\reply_supplement.py` | 补丁 2、6 |
| 2 | `src\_resources\prompts\zh-CN\main\memory\a_memorix_chat_summary.prompt` | 补丁 5 |
| 3 | `src\_resources\prompts\zh-CN\instructions\memory\planner_memory_group.prompt` | 补丁 5 |
| 4 | `src\_resources\prompts\zh-CN\main\planner\focus\planner_focus.prompt` | 补丁 5 |
| 5 | `src\A_memorix\core\utils\person_profile_service.py` | 补丁 5 |
| 6 | `src\services\person_fact_verifier.py` | 补丁 5 |
| 7 | `src\_resources\prompts\zh-CN\main\reply\group\reply_group.prompt` | 补丁 5（附项） |
| 8 | `src\_resources\prompts\zh-CN\main\reply\mai_replier\group\reply_group_mai_replier.prompt` | 补丁 5（附项，**注意路径多一层 `group\`**） |

### 第 2 步：按顺序打补丁

按 **补丁 2 → 补丁 6 → 补丁 5** 的顺序（**补丁 7 已搁置，不打**）。**补丁 6 必须在补丁 2 之后**——它的 `inventory()` 锚点依赖补丁 2 打完后的形态。每个补丁的文档自包含，里面有精确的「找到这段 → 替换为这段」操作和打完即验的命令：

- `patches/补丁2-资源清单与schema同构.md`
- `patches/补丁6-表情复读修复.md`（与补丁 2 同一个文件，务必在补丁 2 之后；**1.4.10 适配版**：只做同图去重，不改 dataclass 字段、不改 `capture()`）
- `patches/补丁5-跨流记忆剧情事实写回.md`（改 5 个 prompt + 2 个 py，其中后 2 个 prompt 是 2026-12-05 并入、2026-12-06 改为「角色扮演专属」的附项；⚠️ 判定口径必须按文档写，不可改回「纯闲聊式 RP 仍排除」；当前版本的提示词全文见 `patches/补丁5草稿/`，文档末尾附「从旧中性版升级到角色扮演专属版」对照表）

⛔ **不要执行**：`patches/补丁1-…md`、`patches/补丁3-…md`、`patches/补丁4-…md`（已退役）、`patches/补丁7-…md`（搁置）。

如果某个补丁的锚点找不到，先跑一遍 `verify_patches.py`——很可能这个补丁已经打过了（跳过即可）。

### 第 3 步：总验收

1. 运行自检（在 `host_patches/` 目录下）：

   ```
   python verify_patches.py
   ```

   预期 **15 项全部 `[OK]`**。如果路径不是默认安装位置，把 maisaka 目录作为参数传入：`python verify_patches.py "D:\某处\src\maisaka"`。

2. 让用户启动 MaiBot，确认启动无 Traceback。
3. 正常聊一句，能收到回复。
4. （可选）检查新日志，以下**旧缺陷特征串**不应再出现：

   ```
   回复补充器不得调用工具              ← 补丁 1 修的整轮失败（1.4.10 由上游覆盖）
   indices Extra inputs are not permitted ← 补丁 2 修的整轮失败（1.4.10 上报错改为 parts.N.pic.index Field required）
   parts.N.pic.index Field required    ← 同上，1.4.10 的报错形态
   轮耗尽，整轮没有可见回复           ← 补丁 3 的兜底告警（1.4.10 由上游熔断接管）
       出现一次说明熔断提醒正常工作过（循环被记录、不再无声丢消息），
       频繁出现才需要反馈
   ```

### 回滚

停止 MaiBot → 用第 1 步的备份覆盖回原位置 → 启动。三个补丁相互独立（补丁 6 依赖补丁 2 的形态），也可以只回滚其中一个对应的文件改动。补丁 7 搁置中（宿主文件保持纯净 1.4.10）无需回滚；但**配置侧**另有一项要一起还原：`config\bot_config.toml` 的 `mentioned_bot_reply = false` ⇒ 改回 `true` 即恢复「叫名字必回」。★ 2026-12-07 起插件**不再托管**这个开关（`chatroom/talkrules.py` 只清静音规则）⇒ 回滚只需改配置，不会被插件写回。`inevitable_at_reply`（At 必回复）保持用户原值 `false`、未动。

### 汇报格式

打完向用户汇报：打了哪几个补丁、`verify_patches.py` 的输出、是否已重启并正常回话、备份目录路径。

---

## 附 1：纯净 1.4.10 基线 sha256（可选核对）

锚点对不上时，可以用哈希确认文件是不是纯净 1.4.10（哈希不一致不代表不能打，以锚点为准，但请在汇报里说明）。本表为 **2026-12-09 升级时实测**的官方 `v1.4.10` tag 哈希（清 uv cache 重装后，安装版与上游 tag 逐字节一致）；日后核对可从官方源重新下载比对：

| 文件 | sha256（纯净 1.4.10） | 备注 |
|---|---|---|
| `reply_supplement.py` | `00661bcaf07772bf79a2a8a83a2197dc606a299d8709fb40e68af5155ee6c487` | 补丁 2/6 会改这个文件，打完哈希必变 |
| `runtime.py` | `fc9539283a1ec7094ebd80d503f55cb9342c735347a2726977756c690fda7c6a` | 补丁 3 已退役 ⇒ **应保持此值** |
| `mode_policy.py` | `315e4b8ce645ad3f2f2389ff948a81de6295b8afc4f98f3fd153b4d4976cb12a` | 补丁 3 已退役 ⇒ **应保持此值**（与 1.4.9 相同，上游没动） |
| `reasoning_engine.py` | `6ff885cad35d71ad91f1f564b751b78ebbb33dc0d2945f5d4bb88d28a73afa5a` | 补丁 3 已退役 ⇒ **应保持此值** |
| `scenes/group/mentions.py` | `9683c0d26e2ea2fe7e3ab18937504c9995b7a96f5feb7e0a0383b1fac513c422` | 补丁 7 搁置 ⇒ **应保持此值**（与 1.4.9 相同，上游没动） |
| `plugin_runtime/capabilities/data.py` | `d898b2a58ffa01fc303cba6b72307395d56ddeb2a2a79a2eeaeffbb425fbf76c` | 补丁 4 已退役 ⇒ **应保持此值** |

## 附 2：补丁 5 的配置侧配套（不打则跨流记忆完全不生效）

补丁 5 只解决「写什么」。以下配置决定「何时跑、范围多大」，必须同时满足：

| 配置项 | 文件 | 值 |
|---|---|---|
| `heuristic_memory_cross_chat_enabled` 等三开关 | `E:\Softw\MaiBot\config\bot_config.toml` + 插件 `config.toml` 的 `[memory_cross]` | 全 `true` |
| `chat_summary_writeback_message_threshold` | 同上两处 | 9（可按需调） |
| `heuristic_memory_recall_window_size` | 宿主 `bot_config.toml` | 10（可按需调；调回 20 召回质量更高但更费消息） |
| 相通组 `麦麦聊天室-跨流` | WebUI 相通组页，`[maiknock-managed]` 标签 | enabled、`memory` 能力、成员覆盖所有测试流 |

## 附 3：diff 目录

`diff/` 存有「纯净 1.4.9 → 打完补丁后」的参考 diff（行号基于纯净文件，仅供 AI 比对参考；**打补丁请以 `patches/` 文档的查找替换为准**，不要直接套 diff）。⚠️ **这些 diff 是 1.4.9 时期的、行号已过时**，1.4.10 重打时只作背景参考。宿主升级后补丁会被覆盖，按本目录重打；新版本是否还需要这些补丁，先看总览表的上游状态列（v1.4.10 已退役 1/3/4）。

> 补丁 7 的参考 diff 在 `diff\参考diff_补丁7_peer投递不触发昵称提及.diff`（改的是全新文件 `scenes/group/mentions.py`，此前无补丁碰过）。**⏸️ 补丁 7 已搁置（2026-12-07 撤下），此 diff 仅留档备查。**

> ⚠️ `diff\参考diff_补丁5_跨流记忆剧情事实写回.diff` 对应的是 **2026-12-05 中性/共存版**，不是当前的「角色扮演专属」版（2026-12-06 改版）。以 `patches\补丁5-跨流记忆剧情事实写回.md` 和 `patches\补丁5草稿\` 为准。

### 插件侧唯一必需的配套改动（2026-12-07）：别让插件把开关写回 true

⚠️ **光在宿主里关开关是不够的** —— 聊天室插件自己会把开关**写回 `true`**：
`chatroom/talkrules.py` 的 `ensure_talk_config()` 只要房间集合变化就把
`chat.reply_timing.mentioned_bot_reply` 置 `true`（实测写回两次：04:20:19 插件启动、
04:31:05 运行中房间集合变化）⇒ 手工关掉的开关几分钟后就被还原。

**处置（唯一必需的一处插件改动）**：`talkrules.py` 只清静音规则，**不再写**
`mentioned_bot_reply`（也不再为它建空表）。改完重启实测：两处 `bot_config.toml`
的 mtime 不再变化（旧代码启动 6 秒内必写回）。

**除此之外插件侧不再补任何「强制唤起」通道** —— 业务目标是「不在群里多嘴」：

- 关掉全局开关后，「对方话里提到我名字 ⇒ 100% 强制唤起」这条路**彻底断了**
  （所以补丁 7 也不需要）；
- 聊天室照常运转：递台词前阀门开着 ⇒ 宿主走「概率查看 放行概率=1.000」进 Planner
  （2026-12-07 01:07:34 实测）⇒ 轮到谁说话谁说，不轮到就不说；
- 「@名字 ⇒ 硬保证必回」**故意不再补** —— 那正是多嘴的来源；
- `inevitable_at_reply`（At 必回复）保持用户原值 `false`、未动。

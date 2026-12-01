# MaiKnock 聊天室必备宿主补丁

**适用版本：MaiBot 1.4.9（仅此版本）** ｜ 补丁数：4 ｜ 涉及文件：5 个

## 给人看的说明（可跳过）

聊天室（F6 私人聊天室）让多个麦麦角色持续对话，对宿主的消息链路要求很高。上游 MaiBot 1.4.9 有三个缺陷恰好都打在「消息能不能发出来」这条必经之路上——各自的后果都是**整条回复被丢弃，或者悄无声息地丢掉**，在聊天室里的表现就是：某个角色明明该说话，却永远不说话，也不报错。

本目录的前三个补丁就是修这三个缺陷的。它们只改宿主安装目录里的 Python 源文件，不碰数据库、不碰配置、不碰人设。另有几个宿主补丁只影响 UI 显示（角标残留、状态条、表情去重），不会丢消息，不随聊天室发布，打了更好、不打也能用。补丁 4 是检索质量补丁（表情选图），不丢消息，但聊天室表情扩展依赖它才能选对图。

**用法**：把整个 `host_patches/` 目录交给任何 AI 助手，说一句：

> 请按 host_patches/README.md 给我的 MaiBot 打补丁。打完跑一遍自检并给我看结果。

---

## 给 AI 执行者的作业单

你要做的是：在用户的 MaiBot 1.4.9 安装源码里，按顺序打上 4 个补丁（每个补丁一份独立文档，在 `patches/` 下），然后验证、汇报。

### 铁律（违反任何一条就立即停下向用户汇报）

1. **只适用 MaiBot 1.4.9**。版本不对就不打——文档里的代码块锚点只在 1.4.9 上验证过，别的版本盲改有风险。
2. **动手前确认 MaiBot 已完全停止**（进程退出、不再回消息）。改完不重启等于没打，改着改着用户又启动会出混乱。
3. **动手前先备份**要改的文件，备份放到 site-packages **外面**（建议 `%USERPROFILE%\maiknock_patch_backup_<日期>\`）。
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

- 该目录下存在 `runtime.py`、`reply_supplement.py` 等文件；
- 它的上一级 `site-packages\` 里存在 **`maibot-1.4.9.dist-info`** 目录——这是版本为 1.4.9 的判据；
- 也可以让用户执行 `uv tool list` 核对。

如果用户不是 uv 工具方式安装：找到实际包含 `src\maisaka\runtime.py` 的目录，**同样必须确认版本是 1.4.9**，否则停下汇报。

### 第 1 步：确认已停机 + 备份

1. 问用户一句「麦麦现在停了吗」，确认 MaiBot 进程已退出。
2. 备份下面 5 个文件到 site-packages 之外的目录（补丁 1、2 只改第 1 个，补丁 3 改第 2–4 个，补丁 4 改第 5 个，全备最省事）：

| # | 文件 | 被哪个补丁改 |
|---|---|---|
| 1 | `src\maisaka\reply_supplement.py` | 补丁 1、补丁 2 |
| 2 | `src\maisaka\runtime.py` | 补丁 3 |
| 3 | `src\maisaka\mode_policy.py` | 补丁 3 |
| 4 | `src\maisaka\reasoning_engine.py` | 补丁 3 |
| 5 | `src\plugin_runtime\capabilities\data.py` | 补丁 4 |

### 第 2 步：按顺序打补丁

按 **补丁 1 → 补丁 2 → 补丁 3** 的顺序（1、2 改同一个文件，先后不影响，但固定顺序便于汇报）。每个补丁的文档自包含，里面有精确的「找到这段 → 替换为这段」操作和打完即验的命令：

- `patches/补丁1-补充器剥离工具声明.md`
- `patches/补丁2-资源清单与schema同构.md`
- `patches/补丁3-连续相同工具调用熔断.md`
- `patches/补丁4-表情检索语义匹配.md`（改的是 `src\plugin_runtime\capabilities\data.py`，不在 maisaka 目录下；检索质量补丁，不丢消息）

如果某个补丁的锚点找不到，先跑一遍 `verify_patches.py`——很可能这个补丁已经打过了（跳过即可）。

### 第 3 步：总验收

1. 运行自检（在 `host_patches/` 目录下）：

   ```
   python verify_patches.py
   ```

   预期输出 7 项全部 `[OK]`（宿主版本 + 补丁 1/2 + 补丁 3 三项接线 + 补丁 4）。如果路径不是默认安装位置，把 maisaka 目录作为参数传入：`python verify_patches.py "D:\某处\src\maisaka"`（补丁 4 会从 maisaka 的上一级 `src\` 自动找 `plugin_runtime\capabilities\data.py`）。

2. 让用户启动 MaiBot，确认启动无 Traceback。
3. 正常聊一句，能收到回复。
4. （可选）检查新日志，以下三种**旧缺陷特征串**不应再出现：

   ```
   回复补充器不得调用工具              ← 补丁 1 修的整轮失败
   indices Extra inputs are not permitted ← 补丁 2 修的整轮失败
   轮耗尽，整轮没有可见回复           ← 补丁 3 的兜底告警；
       出现一次说明熔断提醒正常工作过（循环被记录、不再无声丢消息），
       频繁出现才需要反馈
   ```

### 回滚

停止 MaiBot → 用第 1 步的备份覆盖回原位置 → 启动。四个补丁相互独立，也可以只回滚其中一个对应的文件改动。

### 汇报格式

打完向用户汇报：打了哪几个补丁、`verify_patches.py` 的输出、是否已重启并正常回话、备份目录路径。

---

## 附 1：纯净 1.4.9 基线 sha256（可选核对）

锚点对不上时，可以用哈希确认文件是不是纯净 1.4.9（哈希不一致不代表不能打，以锚点为准，但请在汇报里说明）：

| 文件 | sha256（纯净 1.4.9） |
|---|---|
| `reply_supplement.py` | `56ab73c330ced6db08692163b37861995f5203faf3c653a9b745d359e17f7e4a` |
| `runtime.py` | `ee4ff2acb00f20a6cff1b0615a44b2ff765fb2f508e3ab7ff2e841d59425a5f5` |
| `mode_policy.py` | `315e4b8ce645ad3f2f2389ff948a81de6295b8afc4f98f3fd153b4d4976cb12a` |
| `reasoning_engine.py` | `dd52aadae2fc0cd85d52ae4a8826c2c40cccada4097ea607db2eafee6d56cb4f` |

## 附 2：补丁对照表

| 发布号 | 名称 | 涉及文件 | MaiKnock 台账编号 | 上游状态 |
|---|---|---|---|---|
| 补丁 1 | 补充器剥离工具声明 | `reply_supplement.py` | 2 | 同病根 issue [#2376](https://github.com/Mai-with-u/MaiBot/issues/2376) 官方修过一版，但 1.4.9 实测仍复现 |
| 补丁 2 | 资源清单与 schema 同构 | `reply_supplement.py` | 7 | 未修复（1.4.8 起自带） |
| 补丁 3 | 连续相同工具调用熔断 | `runtime.py` `mode_policy.py` `reasoning_engine.py` | 10 | issue [#2564](https://github.com/Mai-with-u/MaiBot/issues/2564) |
| 补丁 4 | 表情检索走语义匹配 | `plugin_runtime/capabilities/data.py` | 11 | 已由用户自行提交上游 issue（2026-12-02） |

台账里另有若干 UI 类补丁，不丢消息、不随聊天室发布。`diff/` 目录存有「纯净 1.4.9 → 打完补丁后」的参考 diff（行号基于纯净文件，仅供 AI 比对参考；**打补丁请以 `patches/` 文档的查找替换为准**，不要直接套 diff）。宿主升级后补丁会被覆盖，需要按本目录重打；新版本是否还需要这些补丁，先看上表上游 issue 是否已修复关闭。

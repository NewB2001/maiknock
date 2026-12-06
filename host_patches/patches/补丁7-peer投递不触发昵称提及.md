# 补丁 7 · peer 投递（别的 Bot 的话）不触发「昵称提及」

> 适用版本：**MaiBot 1.4.9（仅此版本）** ｜ 改动文件：`src/maisaka/scenes/group/mentions.py`（1 个）
> 打补丁日期：2026-12-07 ｜ 自检项：`verify_patches.py` 的「补丁7 peer不触发提及」
> 上游 issue：[#2597](https://github.com/Mai-with-u/MaiBot/issues/2597)（2026-12-07 提交，标签 BUG，状态 open）
> ⏸️ **状态：搁置（2026-12-07）—— 本补丁当前未打入宿主。**
> 同一个问题宿主自带开关就能解：群聊设置「提及必回复」＝ `chat.reply_timing.mentioned_bot_reply`
> 置 `false`（两个 Bot 与 4 个归档实例的 `config\bot_config.toml` 均已关）。
> 2026-12-07 用户订正：宿主本来就有这个开关，为它打宿主补丁属于画蛇添足 ⇒ 补丁已从宿主撤下
> （`scenes/group/mentions.py` 已还原纯净 1.4.9，sha256 `9683C0D2…13422`）。
> **本文档保留待命**：日后若需要「叫名字必回」而开关顶不住，照下面第三节重打即可
> （自检项会从「未打入（搁置）」变成「已打入」）。

---

## 一、症状（实测 2026-12-07 01:15，房间「汤屋」）

群聊时光机里让 Bot 用语音回一句话，结果**两个 Bot 说了几乎一字不差的话**，
连聊天流里的内容都一样；两人的音色也相同（因为两个 Bot 共用同一份 TTS 配置）。

账本里的两条消息（`chatroom.db`）：

| message_id | 发言人 | 正文 |
|---|---|---|
| `send_api_1796577341457` | 雏田 | 嗯……我现在有点害羞，也有点开心。小樱那样认真地夸我…… |
| `send_api_1796577353106` | 小樱 | 我现在有点害羞，也有点开心。小樱那样认真地夸我…… |

（小樱那条只是少了开头的「嗯……」，其余逐字相同 —— 她在**复述**雏田那段话。）

## 二、根因（不是缓存、不是同进程串号）

宿主判定「这条消息提到了我」的规则里，有一条是**昵称/别名只要出现在正文里就算被提及**
（`src/maisaka/scenes/mentions.py::detect_text_mention` 第 7 步），
命中后 `reply_timing.mentioned_bot_reply` 会把**回复概率拉满 100%**。

聊天室的架构里，Bot 之间互相递话用的是 `peer.<bot_id>` 这个账号前缀
（见 `maiknock/chatroom/collector.py` 的 `PEER_ACCOUNT_PREFIX`），
本意是「这是别的 Bot 刚说的话，你**看看**」，结果被宿主当成了「**@你**」：

```
01:15:41  雏田发言："嗯……我现在有点害羞…小樱那样认真地夸我…"     ← 正文里出现「小樱」
01:15:44  小樱进程收到这条（peer 投递）
          [chat_utils] mentions :: 被提及，回复概率设置为100%          ← 昵称命中 ⇒ 强制唤起
          [maisaka_runtime] 检测到提及消息，下一轮 Planner 将强制触发
01:15:46  小樱的 Planner 被强制唤起，**回复目标是雏田那句已经答完的话**
01:15:49  小樱的 LLM 直接复述 ⇒ 逐字相同（只少了「嗯……」）
```

也就是说：**前一个 Bot 在句子里提到后一个 Bot 的名字，就会把后一个 Bot 从排阵里拽出来，
让她去回复那句「已经答完的话」⇒ 复读串台。**

插件侧已经排了「先看后答」（后答的 Bot 先看到先答者说了什么再接话），
所以这句话本来就该进她的上下文；但它**不该**因此获得 100% 的强制回复权。

## 三、补丁内容（只改一个判断）

让 `peer.` 账号投递的消息**不参与昵称/别名提及判定**；
显式 `@`（适配器标记 / 结构化 @ 组件 / 文本 `@账号`）**全部照旧生效**。

真实平台（QQ / 微信 …）不会出现 `peer.` 前缀 ⇒ 对真实群**零影响**。

### 找到这段（在 `src/maisaka/scenes/group/mentions.py`）

```python
    is_mentioned = detect_text_mention(context, is_mentioned)
```

### 替换为这段

```python
    # ★ 补丁7（2026-12-07）：peer 投递的消息（聊天室插件投给本 Bot 的「别的 Bot 的话」）
    #    **不参与昵称/别名提及判定** —— 否则前一个 Bot 在句子里提到后一个 Bot 的名字，
    #    就会把后一个 Bot 从排阵里拽出来、让她去回复那句**已经答完**的话 ⇒ 复读串台。
    #    （实测 2026-12-07 01:15：雏田说「小樱那样认真地夸我」⇒ 小樱被判「被提及」
    #     ⇒ 回复概率 100% ⇒ 逐字复述雏田那段 ⇒ 两个 Bot 说了同一段话。）
    #    显式 @ 仍然照旧生效（上面的 1)~5) 步不受影响）。
    if not _is_peer_delivery(message):
        is_mentioned = detect_text_mention(context, is_mentioned)
```

### 再在文件里加这个常量与函数（放在 `logger = get_logger("chat_utils")` 之后）

```python
#: 聊天室插件投给「别的 Bot 的话」时用的账号前缀
#: （见 maiknock/chatroom/collector.py 的 ``PEER_ACCOUNT_PREFIX``）。
#: peer. 账号的消息 = 同伴 Bot 的发言，**不是「叫到你了」**。
PEER_ACCOUNT_PREFIX = "peer."


def _is_peer_delivery(message: SessionMessage) -> bool:
    """这条消息是不是「别的 Bot 递过来的话」（peer.<bot_id> 账号）。

    ⚠️ 只对聊天室虚拟群有意义：``peer.`` 前缀是 maiknock 插件的投递约定，
    真实平台（QQ/微信…）永远不会出现 ⇒ 对真实群零影响。
    """
    try:
        account = str(message.message_info.user_info.user_id or "")
    except Exception:
        return False
    return account.startswith(PEER_ACCOUNT_PREFIX)
```

> ⚠️ 编码保持 **UTF-8 无 BOM**，行尾保持原样（该文件是 LF）。

## 四、打完即验

```bash
python -c "import py_compile; py_compile.compile(r'<site-packages>\src\maisaka\scenes\group\mentions.py', doraise=True); print('OK')"
python host_patches\verify_patches.py
```

自检里应多出这一行：

```
补丁7 peer不触发提及      [OK]  peer 前缀 1 处 / 判定函数 1 处 / 守卫 1 处，裸调用残留 0 处
```

**必须重启 MaiBot**（补丁在宿主源码里，热加载不生效）。

## 五、撤销

把上面那段 `if not _is_peer_delivery(message):` 守卫删掉、恢复成裸调用
`is_mentioned = detect_text_mention(context, is_mentioned)`，
并删掉 `PEER_ACCOUNT_PREFIX` / `_is_peer_delivery` 两个新增块，然后重启。

## 六、配套的插件侧兜底

`maiknock/chatroom/collector.py` 里加了「复读串台护栏」：
同轮内**别的 Bot**刚说过一句几乎一字不差的话（归一化后相似度 ≥ 0.90、正文 ≥ 20 字），
这条就不写账本（不生成那条一模一样的气泡）并记日志。
即使还有别的触发路径导致复读，页面上也不会再出现两条一模一样的气泡。

## 七、上游 issue

- **[#2597](https://github.com/Mai-with-u/MaiBot/issues/2597)**
  标题：`[BUG] 群聊中仅因正文出现昵称即被判「被提及」并强制 100% 回复，多 Bot 场景下导致跨 Bot 复读串台`
  提交日期：2026-12-07 ／ 标签：`BUG` ／ 状态：open ／ 分支：main ／ 版本号：1.4.9
- 提交用文档（Bug Report 模板逐节版）：
  `补丁详情\宿主补丁\12070229\2026-12-07-群聊昵称命中触发强制必回致跨Bot复读-bug-提交用.md`
- 本机补丁（`peer.` 前缀跳过昵称判定）＝上游建议修复方向 ②「给消息来源留标记位」的最小实现，可作参考。
- 上游建议的三个方向（均写在 issue 的「可能造成问题的原因」小节里）：
  ① 区分「显式 @」与「正文含昵称」，昵称命中只做概率提升；
  ② 给消息来源留标记位，让「他人投递的发言」不参与昵称提及判定；
  ③ 给昵称匹配加词边界，避免被引用/复述的名字被判成「@昵称」。

## 八、2026-12-07 收尾：为什么「关开关」关不住，以及为什么不再补补丁

### 8.1 真因二：插件自己把开关写回了 true

在宿主里把「提及必回复」关掉后，**几分钟后它又自己变回 `true`**。查证：
`chatroom/talkrules.py` 的 `ensure_talk_config()` 在**房间集合变化**时
（`plugin.py` 比对 `_chatroom_synced_room_ids`）会把
`chat.reply_timing.mentioned_bot_reply` 置 `true`。实测写回两次：

| 时刻 | 触发 | 后果 |
|---|---|---|
| 04:20:19 | 插件启动（首次同步房间集合） | 手工关掉的开关被还原 |
| 04:31:05 | 运行中房间集合变化 | 同样被还原 |

⇒ 处置（**唯一必需的插件改动**）：`talkrules.py` 只清静音规则，不再写这个键。
重启实测：两处 `bot_config.toml` 的 mtime 不再变化。

### 8.2 为什么插件侧不再补「@名字必回」

业务目标是**不在群里多嘴**。宿主那个开关一关，「对方话里提到我名字 ⇒ 100% 强制唤起」
这条路就断了，串台也就没了；而「@名字 ⇒ 硬保证必回」是**同一个强制唤起机制的另一面**，
把它补回来等于把多嘴的源头请回来。所以：

- 插件侧**不补**任何强制标记 / 强制唤起通道；
- 聊天室靠既有机制运转：递台词前阀门开着 ⇒ 宿主「概率查看 放行概率=1.000」进 Planner
  （2026-12-07 01:07:34 实测）⇒ 轮到谁说话谁说，不轮到就不说；
- `inevitable_at_reply`（At 必回复）保持用户原值 `false`、未动。

### 8.3 若日后真要「@名字必回」

再照第三、四节重打本补丁，并把 `mentioned_bot_reply` 置回 `true`。
**在那之前先想清楚**：那等于重新打开「多嘴」这条路。

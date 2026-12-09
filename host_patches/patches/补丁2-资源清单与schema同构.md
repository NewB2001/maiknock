# 补丁 2：资源清单与输出 schema 同构

> ⏸️ **2026-12-09 21:15 起搁置观察，暂勿执行本文档**：为观察 1.4.10 原生表现、攒提交用材料（`补丁详情\宿主补丁\12090619\`）的复现证据，`inventory()` 已恢复上游原版，补丁 6 随之失效（方法定义保留、未调用）。备份：`E:\Softw\MaiBot\backups\maiknock\2026-12-09-补丁2搁置前\`。决定重打时按本文 + 补丁 6 文档从「补丁 2 → 补丁 6」顺序执行即可。

**改 1 个文件**：`reply_supplement.py` ｜ **后果（不打）**：偶发整轮回复失败（校验不过，一个字也发不出去；聊天里表情包越多越容易触发）｜ **上游状态：未修复**（1.4.8 起自带；v1.4.10 只把节点校验放宽成 `extra="ignore"`，`PictureNode.index` 仍必填 ⇒ 模型照抄清单漏掉 `index` 时照样 `Field required` 失败）

> ★ **2026-12-09 适配 MaiBot 1.4.10**：锚点已按 1.4.10 纯净源码核对过（`inventory()` 结构未变）。上游 1.4.10 只做了半修（节点 `extra` 放宽），**清单与 schema 不同构的根因仍在**，本补丁必须保留。

## 判断是否已经打过

在 `reply_supplement.py` 里搜 `"indices": list(range`。搜不到、且能搜到 `"index": index` → 已打过，跳过本补丁。

## 操作

### 第一步：在文件中找到下面这段（应恰好出现一次；可先搜 `def inventory`）

```python
    def inventory(self) -> Dict[str, Any]:
        return {
            "message_ids": [to_display_message_id(key) for key in self.messages],
            "pictures": [{"source": key if key.startswith("tool_result:") else to_display_message_id(key),
                          "indices": list(range(len(images)))} for key, images in self.pictures.items()],
            "context_emojis": [{"source": to_display_message_id(key), "indices": list(range(len(emojis)))}
                               for key, emojis in self.context_emojis.items()],
            "allow_at": self.allow_at,
        }
```

### 第二步：整段替换为

```python
    def inventory(self) -> Dict[str, Any]:
        # [MaiKnock 宿主补丁 2] 资源清单与输出 schema 同构。
        # 原实现给的是 {"source": ..., "indices": [0,1,2,...]}，但 PictureNode / EmojiNode
        # 的输出字段是 index（单个 int）：模型照抄清单输出 indices → PictureNode 缺 index
        # → ValidationError(parts.N.pic.index Field required) → 整轮回复失败。
        # 展开成 (source, index) 对后，模型看见的格式与该输出的格式完全一致。
        # （1.4.10 上游只把节点 extra 放宽成 ignore，缺失必填字段照样报错，根因未除。）
        return {
            "message_ids": [to_display_message_id(key) for key in self.messages],
            "pictures": [
                {"source": key if key.startswith("tool_result:") else to_display_message_id(key),
                 "index": index}
                for key, images in self.pictures.items()
                for index in range(len(images))
            ],
            "context_emojis": [
                {"source": to_display_message_id(key), "index": index}
                for key, emojis in self.context_emojis.items()
                for index in range(len(emojis))
            ],
            "allow_at": self.allow_at,
        }
```

> ⚠️ 打完后**紧接着打补丁 6**：补丁 6 会把上面 `context_emojis` 的内联展开改成 `self._unique_emoji_entries()`（按内容去重）。顺序固定：**补丁 2 → 补丁 6**。

## 打完即验

在 `reply_supplement.py` 里确认两点：`"indices": list(range` **不再出现**；`"index": index` 出现 **≥2 次**（pictures 和 context_emojis 各一组）。命令行方式：

```bash
grep -c '"indices": list(range' reply_supplement.py    # 0
grep -c '"index": index' reply_supplement.py           # ≥ 2
```

## 回滚

把 `inventory()` 整个方法恢复成「操作」第一步的原始代码。

## 背景：为什么聊天室必须要它

回复补充器会给模型一份「可用资源清单」：上下文里有哪些图、哪些表情、分别在什么位置。原实现的清单格式是 `{"source": 消息ID, "indices": [0,1,2,…]}`（复数，列表），但输出 schema 里 `PictureNode` / `EmojiNode` 收的字段是 **`index`（单数，单个整数）**。模型照着清单的样子抄输出 → 校验失败 → 这一整轮回复直接作废。

- 1.4.8 / 1.4.9：节点基类是 `extra="forbid"` ⇒ 报 `parts.N.emoji.indices Extra inputs are not permitted`。
- **1.4.10**：节点基类放宽为 `extra="ignore"` ⇒ 多出来的 `indices` 不再报错，但 `PictureNode.index` 仍是必填 ⇒ 模型若照抄清单**只给 `indices` 而没给 `index`**，改为报 `parts.N.pic.index Field required`。**报错文案变了，病没变。**

聊天室恰恰是表情包和图片的高频场景，触发概率被拉高。修复思路是釜底抽薪：把清单本身展开成 `(source, index)` 对，让「看见的格式」和「该输出的格式」完全一致，模型没有理由再输出 `indices`。

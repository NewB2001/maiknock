# 补丁 2：资源清单与输出 schema 同构

**改 1 个文件**：`reply_supplement.py` ｜ **后果（不打）**：偶发整轮回复失败（校验不过，一个字也发不出去；聊天里表情包越多越容易触发）｜ 上游未修复（1.4.8 起自带）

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
        # 的输出字段是 index（单个 int），且 model_config 为 extra="forbid"：
        # 模型照抄清单输出 indices → ValidationError(parts.N.*.indices Extra inputs
        # are not permitted) → 整轮回复失败。展开成 (source, index) 对后无此矛盾。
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

## 打完即验

在 `reply_supplement.py` 里确认两点：`"indices": list(range` **不再出现**；`"index": index` 出现 **≥2 次**（pictures 和 context_emojis 各一组）。命令行方式：

```bash
grep -c '"indices": list(range' reply_supplement.py    # 0
grep -c '"index": index' reply_supplement.py           # ≥ 2
```

## 回滚

把 `inventory()` 整个方法恢复成「操作」第一步的原始代码。

## 背景：为什么聊天室必须要它

回复补充器会给模型一份「可用资源清单」：上下文里有哪些图、哪些表情、分别在什么位置。原实现的清单格式是 `{"source": 消息ID, "indices": [0,1,2,…]}`（复数，列表），但输出 schema 里 `PictureNode` / `EmojiNode` 收的字段是 **`index`（单数，单个整数）**，而且输出模型配置是 `extra="forbid"`（多给字段就报错）。模型照着清单的样子抄输出 → `ValidationError: parts.N.emoji.indices Extra inputs are not permitted` → 这一整轮回复直接作废。

聊天室恰恰是表情包和图片的高频场景，触发概率被拉高。修复思路是釜底抽薪：把清单本身展开成 `(source, index)` 对，让「看见的格式」和「该输出的格式」完全一致，模型没有理由再输出 `indices`。

# 补丁5 草稿 · 两个 .py 里的内嵌提示词 / 校验逻辑

> 状态：**草稿，未写入宿主**。宿主源码一个字节都没动。
> 路径基准：`%APPDATA%\uv\tools\maibot\Lib\site-packages\src\`

## 文件 4：`A_memorix\core\utils\person_profile_service.py`（约 945–951 行，画像分类提示词）

### 现状（已打补丁5，「共存」口径）

```python
            "- recent_interactions: 最近发生、对当前聊天有帮助但不应上升为长期事实的内容；麦麦聊天室里用户角色明确设定的剧情事实也归这里。\n"
            "- uncertain_notes: 证据不足、推测、玩笑、自嘲、临时状态或疑似偏好。\n\n"
            "要求：\n"
            "1. 每条内容必须是简短中文陈述句。\n"
            "2. 不要输出证据编号、hash 或置信度。\n"
            "3. chat_summary 来源通常只能归入 recent_interactions 或 uncertain_notes；麦麦聊天室的剧情设定归入 recent_interactions。\n"
            "4. 临时状态、计划、可能、似乎、玩笑类内容不能归入 stable_facts；聊天室剧情事实同样不归入 stable_facts。\n"
```

### 草稿（角色扮演专属）

```python
            "- recent_interactions: 最近发生、对当前聊天有帮助但不应上升为长期事实的内容；麦麦聊天室里用户角色明确设定的剧情事实也归这里，其他角色扮演流中的同类剧情设定同样归这里。\n"
            "- uncertain_notes: 证据不足、推测、玩笑、自嘲、临时状态或疑似偏好。\n\n"
            "要求：\n"
            "1. 每条内容必须是简短中文陈述句。\n"
            "2. 不要输出证据编号、hash 或置信度。\n"
            "3. chat_summary 来源通常只能归入 recent_interactions 或 uncertain_notes；角色扮演流的剧情设定一律归入 recent_interactions。\n"
            "4. 临时状态、计划、可能、似乎、玩笑类内容不能归入 stable_facts；剧情事实同样不归入 stable_facts。\n"
```

改动点：把「麦麦聊天室」这个流类型条件放宽为「所有角色扮演流」；`verify_patches.py` 的锚点串
`麦麦聊天室里用户角色明确设定的剧情事实也归这里` **仍然命中**（原句保留在前半段），自检不会掉。

保留的硬约束：剧情事实只进 `recent_interactions`，**绝不进** `stable_facts`——避免一次性 RP 设定被固化成永久人物画像。

## 文件 5：`services\person_fact_verifier.py`（`_verify_person_fact`）

### 现状（已打补丁5）

```python
    story_chat = platform == "webui" and group_id.startswith("webui_virtual_group_")
    ...
    if not quote or (not story_chat and any(marker in quote for marker in _TEMPORARY_MARKERS)):
        return False
```

### 草稿：**默认不改**

理由：这条只放宽「打算 / 计划」这类临时标记，而你的角色扮演全部发生在 webui 虚拟群（聊天室）里，
现有判定已经覆盖；把它放宽到所有会话会让 QQ 群 / 私聊的临时信息也能通过人物事实校验，属于纯粹的副作用。

### 可选放宽（仅当角色扮演也跑在非 `webui_virtual_group_` 的流里才需要）

```python
    story_chat = platform == "webui"
```

锚点 `story_chat = platform ==` 仍命中，自检不受影响。**要不要这条由你拍板，草稿默认不启用。**

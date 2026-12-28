# 麦麦聊天室 · 更新记录

## 2026-12-28

- **替我想 / 旁白 / 语气导演额度统一对齐为 1536，并补「输出额度被思考耗尽」友好提示；宿主 replyer 额度 4000→4096**：① `role_line_optimizer.LLM_MAX_TOKENS`、`narrator_optimizer.LLM_MAX_TOKENS`、`tts_emotion.DIRECTOR_MAX_TOKENS` 统一为 1536（日志实测：精简替我想 28 次最高 700、旁白 5 次最高 338，1536 留 2 倍余量；不降到 1024 是因历史上思考型模型在 1024 下仍偏紧）；生图提示词优化保持 3072。② 撞额度/只出思考不出正文时不再报冷冰冰的「LLM 返回空响应」：替我想返回「帮你想台词失败：模型把输出额度全花在思考上了，台词没写完整，再点一次试试」，旁白返回「旁白优化失败：模型把输出额度全花在思考上了，旁白没写完整，再点一次试试」，傀儡 Bot 替我想在宿主返回空文本/空响应时同样给出「模型把输出额度全花在思考上了，台词没写完整，再点一次「替我想」试试」；判定依据 `completion_tokens >= 上限` 或响应为空且带 `reasoning`，普通空响应保持原文案。③ `tts_emotion` 的 Qwen 语气导演撞额度时在日志中写明（仍静默降级不影响语音）。④ 宿主两份 `config/model_config.toml` 的 `[model_task_config.replyer] max_tokens` 4000→4096（二号独立配置同步改）。离线验证 `check_llm_token_limits.py` 24 项 ALL PASS；备份 `backups/maiknock/2026-12-28-额度对齐与友好提示/`（含两份 model_config.toml）。
- **提示词优化「额度耗在思考上」的失败气泡精简 + 额度定为 3072**：按用户拍板去掉开发者向尾句（页面没有对应配置入口），`medianotice` 中 `optimizer_empty` 原因段改为「提示词优化时模型把输出额度全花在思考上，导致最终提示词没写出来」，`image_failure_retry_tip` 对 `optimizer_empty` 返回空串，`plugin._chatroom_send_media_failure` 在 `tip` 为空时不拼尾句 ⇒ 气泡为「⚠️ 图片这次没出来：提示词优化时模型把输出额度全花在思考上，导致最终提示词没写出来。」；顶部通知栏一行/悬停详细版同步精简（去掉「换成不思考的模型/调大输出额度」提示）。`prompt_optimizer.OPTIMIZER_MAX_TOKENS` 由 4096 调为 3072（空响应重问一次保留）。未采用「模型目录克隆无思考条目」方案（用户否决）。验证：`py_compile` 通过、离线断言气泡逐字匹配且其它失败尾句不变、额度常量 3072。已同步 Bot2（3 个文件 cmp OK、py_compile OK）。备份 `backups/maiknock/2026-12-28-提示词优化文案精简与额度3072/`。
- **生图失败气泡：提示词优化被「思考」用光输出额度时说清楚（不再笼统「提示词优化没成功」）**：`medianotice._classify_failure` 新增 `optimizer_empty` 子类（`提示词优化失败` 且原文含 `正文为空` / `返回空响应` / `只返回了思考` / `没有给出正文` / `max_tokens` / `最大输出`）；气泡原因段改为「提示词优化时模型把输出额度全花在思考上，最终提示词没写出来」，尾部新增 `image_failure_retry_tip(raw)`（该类给「文字回复已照常发出，再发一句就能重试；若反复出现，可把提示词优化换成不思考的模型或调大它的输出额度」；其它失败沿用原「改完再发一句就能重试」），`plugin._chatroom_send_media_failure` 改用该函数；通知栏一行 / 悬停详细版同步区分 `optimizer_empty`（详细版说明 max_tokens 被思考耗尽 + 应对）。离线验证 `check_optimizer_empty_notice.py` 12 项 ALL PASS。已同步 Bot2。备份 `backups/maiknock/2026-12-28-提示词优化失败文案/`。
- **提示词优化偶发「LLM 返回空响应」导致整单生图失败（第 28 幕，18:15）**：根因不是网络也不是重试，而是 `utils` 任务当前跑的是思考型模型（`unlid-qwen4-35b-abliterated`），`prompt_optimizer._ask_llm` 把 `max_tokens` 硬编码为 2048（宿主 `model_task_config.utils` 配的是 8192），长模板/复杂 NSFW 场景下思考链把 2048 预算吃满（宿主日志 `finish_reason=length`：`类型=plugin.maiknock.webui_companion 提示词=2587 完成=2048`，`response` 无正文、`reasoning` 有内容）⇒ 抛出「返回空响应」。全量日志统计：61 次提示词优化调用仅 1 次撞顶（另 1 次 1908 已逼近上限），属偶发但预算明显偏紧。修复（`chatroom/imagegen/utils/prompt_optimizer.py`）：① 新增常量 `OPTIMIZER_MAX_TOKENS=4096` 替换硬编码 2048；② 正文为空（含「仅思考、无正文」与纯空响应）时自动重问一次（`OPTIMIZER_EMPTY_RETRY_HINT`：直接输出最终提示词），无上轮正文可回放时把提醒并进最后一条 user 消息（避免连续两条 user 被部分接口拒收），仍失败才报错；报错文案补上 `completion_tokens` 便于分辨是否撞上限；`success=False` 等其它失败不重问。失败气泡文案与归类不变（`medianotice` 仍按「提示词优化失败」归类）。离线验证 `check_prompt_optimizer_budget.py` 12 项 ALL PASS。已同步 Bot2。备份 `backups/maiknock/2026-12-28-提示词优化预算/`。
- **标签式「替我想」现在能看见其他标签已写好的台词（并标明是别人说的话）**：原来点某一行角色的「替我想」只送当前行输入框（`intent` / `text`）+ 账本最近幕，同一幕里其他标签的草稿（如点尔尔时爸爸行写着「尔尔上来，和爸爸亲亲」）完全不可见。现在前端 `collectOtherRowDrafts(rowIndex)` 收集当前房间其他标签里非空草稿，按「角色名：内容」组装成 `other_lines`（仅标签式群聊生效；排除正在想的那一行；每条截 300 字、最多 6 条；「无米之炊」门禁同口径把其他标签也算作参考材料）⇒ 两条替我想路径都接上：① 傀儡 Bot「替我想」：`shell_puppet_think` 新增 `other_lines` 参数，写入 `puppet_think_task.other_lines`（新列 + `MIGRATIONS` 自动补列，JSON 列表），`generate_puppet_think` 在 `reference` 里单独成段标注「同一幕里其他角色已经写好、马上要说的话（这些是爸爸说的话，不是尔尔自己的想法草稿…不要替他们说话、不要照抄）」，与原本「她的想法草稿」第一人称语义分开，避免「我」认错人；② 纯我的角色精简版「替我想」：`shell_role_line_optimize` / `optimize_role_line` 新增 `other_lines` 进 payload，SFW/NSFW 两套 `role_line_zh.txt` 模板补 `other_lines` 字段说明与规则（衔接别人的话但不替对方说、不照抄、不当成自己的草稿），空 input 但有 other_lines 时不再判「无米之炊」。`webui.json` 两个 action 声明 `other_lines`（`max_items:6, max_length:600`），并同步 `host/archives/*/instance/plugins/maiknock/webui.json`；`webui/index.html` 已重建。已同步 Bot2。离线验证 `check_other_tags_suggest.py` 19 项 ALL PASS（迁移补列 + 落库回读、傀儡 reference 分段标注、精简版 payload 带 other_lines 且空 input 可起草、两套模板校验、无参考仍拦截、前端/接口/webui.json 静态核对）。备份 `backups/maiknock/2026-12-28-替我想看其他标签/`。
- **傀儡 Bot 名字显示成别人（把尔尔加进傀儡后名字变「伊伊」）**：不是 ID 拿错，而是账本 `member` 表里二号的 `display_name` / `persona_label` 停在了建号时拷贝一号的旧值「伊伊」（二号 `bot_config.toml` 后来已改名尔尔）。`_sync_real_members()` 读配置发现改名后只 `member.update` 改内存、不置 `changed`（只有新增/摘除成员才落盘）；而任何改动类操作前 `refresh_before_write()` 会从账本重读覆盖内存 ⇒ 点「添加到我的角色」（`shell_convert_bot_to_puppet`）时先被刷新回旧名，转傀儡后「我的角色」列表（`_my_role_list()` 直接返回 member 行）就显示「伊伊」，随后 `persist_state()` 又把旧名写回账本（「麦麦Bot」面板因为实时读配置一直显示尔尔，所以看起来像转个身份就换了个人）。修复：①`_sync_real_members()` ② 同步循环中新增 `next_fields` 对比——显示相关字段（`display_name` / `persona_label` / `bot_id` / `bot_name` / `platform` / `account`）与旧值不一致即置 `changed=True` 落盘（`status` / `status_label` 不参与，避免心跳状态变化导致每次 bootstrap 写账本）；②一次性修正当前账本二号 member 行：`display_name=尔尔`、`persona_label=你是尔尔，18岁，身高168cm、体重52kg、`（puppet / puppet_pin 保持）。已同步 Bot2；备份 `backups/maiknock/2026-12-28-傀儡名字取错/`（chatroom.db 一致快照 + service.py + CHANGELOG.md）；离线验证 `check_puppet_name_fix.py` 5 项 ALL PASS（含旧名同步纠正并落盘一次、无变化不落盘）。
- **本地生图忘开 ComfyUI 时，失败提示不再拖到二十多秒后才出现**：生图管线新增「绘图服务心跳预检」步骤 `PrecheckService`（`chatroom/imagegen/pipeline/steps/precheck_service.py`，复用 `precheck_decrypt.probe_local_service` 的 GET `/queue` 探测，超时 3 秒；只对 `source=local` 的模型生效，RunningHub 等云端来源跳过）。两条管线（`build_action_pipeline`：聊天室自动补图 / `draw_picture` 工具 / 控制台试生成；`build_standalone_pipeline`）都在 `ValidateModelConfig` 之后、`PrecheckDecrypt` / `OptimizePrompt` 之前插入：本地 ComfyUI 没开时立即失败，错误串沿用「无法连接绘图服务（…）」⇒ 聊天流失败气泡文案口径不变（仍由 `medianotice` 归为 `config_connect`），且不再白跑一次 LLM 提示词优化（原流程：文字发出 → 5 秒发布延迟 → LLM 提示词优化约 18 秒 → 提交任务才撞连接被拒，约 23 秒后才报「图片这次没出来」；现在文字发出后约 5 秒即出失败气泡）。已同步 Bot2。离线验证 `check_image_heartbeat_precheck.py` 7 项 ALL PASS（两条管线顺序、local 未监听失败、假 200 `/queue` 放行、非 local 跳过、心跳失败时后续优化步骤一次未执行）。备份 `backups/maiknock/2026-12-28-生图心跳前置/`。
- **排查记录：「已起生图任务」日志出现两次 ≠ 生图跑了两遍**（2026-12-28 16:43 尔尔实测）：两条日志分别落在 Bot2 宿主主进程日志 `bots/<id>/logs/app_*.log.jsonl` 与插件 Runner 进程日志 `app_*_*.log.jsonl`，是同一事件的双落盘通道（时间戳差约 0.1s）；同一份时间线只有一次「after_response 检查」、一次「提示词优化完成」、一次「生图失败 / 任务结束」。生图链路没有重试：`CallApi` 固定传 `max_retries=0`、`Pipeline` 失败即终止；`base_client` 的重试循环只在未显式传 0 时生效（本链路不会触发）；提示词优化仅有一次「英文残留中文要求重译一次」的设计内兜底（当次未触发）。未做代码改动。
- **修群聊 `/clear` 静默不执行（缺 `group_name` 被宿主断言吞掉）**：`service._clear_host_sessions_context` 发 `/clear` 时群聊只传了 `group_id` 没传 `group_name`，宿主 `SessionMessage.from_maim_message` 里 `assert isinstance(grp_info.group_name, str)` 抛 `AssertionError`、被 maim `process_message` 的 `asyncio.gather(return_exceptions=True)` 吞掉 ⇒ 消息进了队列但宿主零日志、不落 `maisaka_context_cleared` 标记（04:29 第 8 幕「宿主确认 0 个」与 05:36 重放后「后台未等到 /clear 标记」都是这个原因；私聊因 `group_info=None` 不受影响）。现在从账本 `room.name` 取群名一并传（`_watch_clear_markers` 补发也传 `group_name`，`sent_items` 带 `gname`）。顺带修并发重发：同一会话两次调用在 `await` 前先占位 `_recent_host_clears[sid]`，不再 30ms 内发两条 `/clear`（发送失败会把占位清掉）。离线无法自测，需点一次回档/重放后看宿主日志出现「已通过 /clear 清空 Maisaka 历史上下文」。
- **修复「重放剧情」不抹除被点那一幕（重放变成“什么都没作废”）**：`_swept_cutoff` 新增 `force_seq` 参数（命中该段号即算被扫，即使其剧情时刻 == 落点）；`shell_truncate_from` / `shell_truncate_from_private` 按 `_truncate_landing` 的模式判定——`mode=cutoff`（重放/老口径）时把被点那一幕的段号作为 `force_seq` 传给 `_swept_for_bot`（`_swept_for_bot` 新增 `force_seq`/`force_room`，`force_room` 限定只有源房间/私聊线程内的同号段生效，因为 seq 按房间独立编号，防误扫别的流）；`mode=prev`（抹除剧情）和 `/mktl` 对齐、时光机等其它调用方不传 force，行为与改前逐字一致。根因：12-13 拆出「抹除=落前一幕 / 重放=落本幕」两套落点后，扫幕判据仍是「剧情时间 > 落点」，重放时本幕剧情时间 == 落点被排除 ⇒ 本幕不作废，前端接着报「已执行截断，但找不到作废后的目标幕；为避免错重放，已停止」且时间线已回退（做了一半）。离线模拟：单调时间线点任意一幕，重放/抹除都能从被点幕起作废（cutoff == target）；真实账本（11 幕）同样覆盖目标幕及之后；不传 force 的旧调用结果不变。只改 `chatroom/service.py`。
- **「停止本轮」改为宿主侧真拦截（发送前闸门，不再只是页面不显示）**：点停止本轮时除取消在途投递外，还往共享账本写 `stop_gate:{session_id}`（群聊=该房间虚拟群会话；私聊=对端成员的私聊会话；带 `room_id`/`wall`/`ttl=300s`），并同步本进程内存缓存。宿主 `send_service.before_send` hook（`plugin._hook_before_send_media_voice` 最开头）命中闸门即 `abort`：这条回复**不发送、不写 `mai_messages`、不触发人物事实/摘要写回**（宿主 `_send_via_platform_io` 在 abort 时直接 return，`_store_sent_message` 与 `_notify_memory_automation_on_message_sent` 都不执行）——从根上不再往人物画像/记忆库写东西，也不再需要事后删库。闸门在「该房间出现新投递（用户又发消息）」或 300 秒 TTL 到期时自动作废，不会误拦下一轮；两进程共享同一账本，另一只 Bot 进程的回复同样被拦（`plugin._chatroom_collector_loop` 每秒 `service.refresh_stop_gates()` 刷新缓存，hook 未命中缓存时对聊天室会话再读一次账本兜底；`ledger.list_meta_prefix` / `ledger.has_delivery_after` 新增）。原方案 B（回读丢弃迟到回复 + 删宿主行 + 回档守卫补清记忆）保留作为闸门失效时的兜底。实机事故证据：05:06 第 10 幕停止本轮后，宿主仍完成生成写库并在 05:06:44/05:06:50 写回两条 `person_fact`（证据消息 = 第 10 幕用户消息）——本次已用宿主官方删除接口清掉这两条（`deleted=2, operation_id=del_2cd014272994479f933d76b963155fff`）及受影响的爸爸画像快照 id=20（回退到 id=18），正常摘要触发的伊伊/尔尔快照未动。
- **回档不再超时、不再在顶部报 504（实机事故：04:29 第 8 幕点两下才有反应 + 顶部报错）**：`service._clear_host_sessions_context` 不再同步等宿主落 `/clear` 标记，只**发** `/clear` 就立刻返回（`pending=True`、`max_marker_ts=0`）；确认标记 + 删除标记行交给后台任务 `_watch_clear_markers`（等 10 秒 → 等不到隔 2 秒补发一次 → 再等 8 秒；确认后 `host_clear.delete_clear_markers` 删掉标记消息，避免宿主以后按最后一条标记截断把保留的旧剧情丢掉；仍等不到只记 WARNING「该会话内存上下文未清（可再点一次回档）」）。群聊 `/clear` 发送账号从成员表第一个改为本 Bot 自己的角色账号（确定性）。
- **`/clear` 白名单改为启动时预热，回档中途不再写配置**：新增 `service.prewarm_host_clear_whitelist()`，启动时把名册所有角色账号写进该 Bot 的 `config/bot_config.toml` → `core.clear.allow_users`（只加不删、幂等，无变化不写盘）；回档时只补本次缺的账号（正常不触发写盘）。之前回档中途写配置会触发宿主热重载（04:29:44 / 04:30:00 两次），清掉 LLM 客户端缓存把正在生成的请求打断（「Cannot send a request, as the client has been closed」）。`plugin._chatroom_bootstrap_bg` 启动时调用预热。
- **停止本轮 / 回档后的迟到回复直接丢弃（方案 B）**：Collector 入账前判断归属投递 `state == cancelled`（停止本轮）或归属幕 `voided == 1`（回到此处已抹除），命中就记 `merged_message` 哨兵 `drop_cancelled` / `drop_voided`（持久化，后续回读不再重判）→ 不写账本、不记发言、不收口；回调插件 `_handle_voided_reply_dropped` → `service._on_voided_reply_dropped`：按 `message_id` 精确删宿主 `mai_messages` 那一行（`host_chat_purge.delete_host_message_by_id`），且若该 Bot 最近刚回档（`_note_rollback_guard` 记边界，回档后账本无新消息、180 秒内）则按回档边界强制再深清一次记忆（`_silent_memory_delete(force=True)`，绕过 20 秒报告复用缓存），防止迟到回复触发的宿主摘要把已抹剧情写回记忆库。`ledger` 新增 `segment_is_voided`、`count_messages_since`。
- **前端：回档调用超过宿主 10 秒硬超时不再甩红字报错**：`70-timeline.js` 的 `confirmTruncate` 捕获到超时类错误（超时 / timeout / 504 / 仍在执行）时改为温和提示「处理较慢，后台仍在收尾，稍等几秒会自动刷新」，4 秒后自动重拉当前会话时间线；其它业务错误仍照旧显示红字。重新生成 `webui/index.html`（`build_webui.py --check` 一致）。
- **事故残留清理**（2026-12-28，备份在 `backups/maiknock/2026-12-28-第8幕残留清理/`）：第 8 幕（`seg_1798403372952`，已作废）上两条迟到回复 `message` 置 `voided=1` 并补 `drop_voided` 哨兵、两张投递单改回 `cancelled`、删 `turn_reply` 2 行；两只 Bot 宿主 `mai_messages` 各删 1 行（04:30:07 / 04:30:20）；二号记忆库按 04:29:31 边界补跑 `run_deep`（删摘要 checkpoint 1 条、画像快照 2 条、关系 2 条、外部引用 1 条；04:30:44 那条摘要内容只覆盖 04:08 之前的旧剧情、时间早于回档点，按「灰到哪忘到哪」口径保留）。

## 2026-12-27

- **方案② 在代码注释里标注为「临时绕路、非长期设计」**：在 `chatroom/host_clear.py` 模块头与两个函数 docstring、`service._clear_host_sessions_context`、`plugin._clear_host_runtime_context`、以及三处调用点（`plugin.apply_timeline_silent_back`、`_cmd_timeline._apply`、`service._swept_for_bot`）补醒目警告：方案②（改 `bot_config.toml` 白名单 + 角色账号模拟 `/clear` + 轮询 `maisaka_context_cleared` 标记）是宿主没给插件清上下文接口时的过渡绕路，依赖三处未文档化内部契约，宿主一改就可能静默失效；官方能力上线后整文件删 `host_clear.py`、`_clear_host_sessions_context` 改调官方 API（返回约定 `{ok, sessions, max_marker_ts}` 保留），勿在这条链路上加功能；并指到 issue https://github.com/Mai-with-u/MaiBot/issues/2692 及补丁详情文档 §3 迁移表 / §4 交接清单。只改注释与 docstring，逻辑零改动（py_compile 通过）。
- **回档后清宿主内存上下文改走方案②：插件以角色账号发 `/clear`（不改宿主源码）**：插件进程里 import 宿主的 `heartflow_manager` 拿到的是空壳，宿主唯一的清理入口是 `/clear` 指令。新增 `chatroom/host_clear.py`：`ensure_clear_allow_users()` 用 tomlkit 保注释、原子替换，把聊天室角色账号写进该 Bot 的 `config/bot_config.toml` → `plugin.command_permissions["core.clear"].allow_users`（保留 `internal:owner`、只加不删、首次备份 `.maiknock.bak`；宿主对 bot_config 是 600ms 热重载，写完等 ~1.2s 生效）；`wait_clear_marker()` 轮询宿主 `mai_messages` 等 `is_command=1` 且 `additional_config` 含 `maisaka_context_cleared` 的标记 = 宿主真的执行了。`service._clear_host_sessions_context(bot_id, session_ids)`：会话→发送者映射（私聊按 md5(`webui_<account>_private`) 反推角色账号，群聊按虚拟群 group_id，用角色账号发），同一会话 8 秒内复用已确认结果；`_swept_for_bot` 逐流先发 `/clear`、把宿主的标记时间并入待删区间右界再删宿主记录（标记消息跟着区间删掉，不会留成「以后恢复上下文从 /clear 之后开始」的截断点）；`plugin.apply_timeline_silent_back` / `_cmd_timeline._apply` 同顺序：先清上下文 → 再用延长后的右界删宿主记录 → 再深清记忆。跨 Bot 的会话由对方进程自己清（本进程没有它的网关连接）。
- **实机验证（2026-12-27 23:08，爸爸⇄伊伊第 73 幕抹除剧情）**：4 个被扫会话全部 `/clear` 成功，宿主日志 4 条 `已通过 /clear 清空 Maisaka 历史上下文: session_id=… 运行时是否存在=True`（运行时真的被清掉了）；插件日志 `[聊天室][清宿主上下文] /clear 会话 1 个，宿主确认（落标记）1 个`×4；`shell_truncate_from_private` 耗时 2.43s；前端回执 `{ok:true, delta_sec:48.8, hidden_from:null}` + 深清 `matched:4, deleted:4`；`hidden_window` 0 行、`tl_self` 无窗口无声明；claims 17→14、存活段落 8→5、`mai_messages` 52→46。随后发一句「什么？你刚才说的事还记得吗？」，伊伊只提 12-22 凌晨的旧事、对被删的三轮（回来啦/袜子/真乖/番茄鸡蛋面）毫无印象——与之前「刚才不是才说过吗」的失败表现正好相反。
- **实机排障记录**：首跑（23:01）`/clear` 一直无标记，排查发现 maim 入站信封里 `sender_info.user_info` 缺 `user_nickname` 时宿主 `message_process` 会抛异常、被 maim 的 `asyncio.gather(return_exceptions=True)` 静默吞掉（日志无任何报错）；带上 `user_nickname`（取名册 display_name）后立刻成功。`_clear_host_sessions_context` 已固定带 `user_nickname`。
- **深清只做一次、报告不再报 0**：实机发现同一次回档 `_swept_for_bot` 与 `apply_timeline_silent_back` 各调一次 `_silent_memory_delete`，第一次删干净、第二次按略不同的边界再查只剩 0 条，前端拿到「matched 0 / deleted 0」误报（其实库已删 2 条）。`service._silent_memory_delete` 加 20 秒同 Bot 报告复用缓存：第二次直接返回第一次的真实数字（实测日志「段落命中 1，已删 1」，前端 `matched: 1, deleted: 1, operation_id: del_…`）。
- **回档后「清宿主内存上下文」没生效（已由下方方案②解决）**：插件与宿主分属不同进程，`from src.chat.heart_flow.heartflow_manager import heartflow_manager` 拿到的是插件进程里空的单例（日志「运行时存在=False」），真正宿主进程里的心流运行时没被淘汰。实机证据：22:01 回档删掉 22:00 的 3 轮对话后，22:13 重发同样三句，伊伊回「刚才不是才说过吗 / 一句话翻来覆去说三遍」，日志 `开始思考 历史消息=26→30→34→38` 一路累加、无「已淘汰心流聊天」。需宿主侧支持（或改走 `/clear` 指令链路），待拍板。
- **回档把「失忆窗口」整个踹掉（不再挂窗口、不再给模型喂失忆话术）**：回档本质就是把剧情时间往回想拨，之前删掉的 Chat 记录就是不存在了，再挂一个「最近 N 小时已隐去」的提醒框纯属多余、还会让模型自己脑补「丢了一截要圆回来」。现在 `timeline.plan_backward / plan_forward / plan_set_story_time` 只改 `mode / offset_sec`（剧情时间指针），`clear_hidden_window` 把 `boundary_ts / hidden_until_ts / hidden_span_sec / declaration` 一律清空（`declaration_history`、剧情叙述保留）；`ledger.clear_hidden_window` 直接把共享账本 `hidden_window` 该 Bot 的行删掉（`_f2_merge_ledger_window` 同步改成清空而非补写）；`_f2_declaration_text` 恒返回空字符串——**任何入口（时光机 / 加到此刻 / 回到此处 / set 倒车 / 注入旁白 back / 对齐 / 跨 Bot sback）都不再产生失忆声明**。`_host_chat_purge` 改为不看窗口、由调用方直接传本次区间。
- **回档即全流深清（她对你这个人的总结、人物事实、长期记忆、别的聊天流同一时段的内容，一股脑删干净）**：`chatroom/memory_forget.py` 新增 `collect_all_after(T)` + `run_deep(target_ts)`——按剧情时间 T 在全流找该删的东西：`chat_summary:*` 按 `event_time_end > T`、`person_fact:*` 按 `created_at > T`、其它长期记忆按事件时间或创建时间；先走宿主 `/memory/delete/preview|execute`（`DELETED` 后）再直连记忆库兜底（`BEGIN IMMEDIATE`）：软删段落、清 `paragraph_entities / paragraph_relations / paragraph_tokenized_fts / paragraph_ngrams / episode_paragraphs / external_memory_refs`、物理删 `fact_evidence / fact_transitions / fact_claims`、删 `person_fact_verification / person_writeback_candidates / person_profile_snapshots`（按 person_id 整人 + updated_at > T + claim LIKE）、受影响人物进 `person_profile_refresh_queue`（reason=`maiknock_rollback_deep`）、删 `relations / deleted_relations / graph_edge_relation_map`、孤立实体标 `is_deleted=1`、删 `chat_summary_checkpoints / episodes`；返回 `{ok, mode:"deep_all_streams", matched, deleted, operation_id, person_fact_matched, previews, host_delete, db:{...}}`。`person_identities` 不动（身份档案不是剧情记忆）。
- **全流深清接线**：`service._silent_memory_delete(stream_id, boundary, bot_id)` 不再要求 stream_id，直接 `run_deep(target_ts)`；`_swept_for_bot` 循环里各流仍走 `truncate_from` + 宿主记录按本次区间删，但记忆改为扫完后按「被扫流里最小的回退边界」**一次性**深清整只 Bot（per-stream `forget` 改为 `{"skipped":True, "reason":"由整只 Bot 全流深清统一处理"}`，结果写回每流 + `forget_all`）；`plugin.apply_timeline_silent_back` 在删库后顺序做：`_sync_hidden_window_to_ledger`（删行）→ `_host_chat_purge_after_save(boundary=target, until=now)` → `_deep_forget_memory_after(target)`（`run_deep`，日志 `[MaiKnock][回档深清] 记忆深清完成（Bot=…）：段落命中 X，已删 Y，画像/事实 {…}`）→ `_clear_host_runtime_context(stream_id)`（宿主内存上下文）；`shell_truncate_from(_private)` 若 `timeline["memory"]` 已是 `deep_all_streams` 报告则直接复用，不再重复调一次 `_timeline_memory_apply("back")`（实机曾见「软删除标记 27 项」打两次）。
- **实机验证修掉两处**（2026-12-27 21:46 爸爸⇄伊伊 第 61 幕「回到此处→抹除剧情」实机日志暴露）：① `_silent_memory_delete` 旧守卫 `if not stream_id or not target_ts` 把 `plugin._deep_forget_memory_after` 传来的空 stream_id 直接拦掉（日志「段落命中 None，已删 None」）；改为只校 `target_ts`。② 深清「先删 `paragraph_entities` 再查 entity_hash 标孤儿」顺序错了（② 已经把 `paragraph_entities` 删空，⑤ 再查恒为空）；改为 ② 之前先把受影响 `entity_hash` 记进 `affected_entity_hashes`，⑤ 直接按这份清单标 `entities.is_deleted=1`。
- **实机效果（Chrome 实机，2026-12-27 21:46 / 21:50 两次）**：爸爸⇄伊伊 第 61 幕抹除 → `tl_self` 一号 `mode=back, offset=-424465.9s, boundary_ts=null, hidden_until_ts=null, hidden_span_sec=0.0, declaration=""`；`chatroom.db hidden_window` 0 行；`segment` 该幕及之后 voided=1；记忆库一号（a-memorix）：存活段落 32→5（剩余 5 条全是 12-21~12-22 04:29 的旧摘要，均早于回退点 12-23 17:37）、`fact_claims` 47→14、`fact_evidence` 109→29、`fact_transitions` 119→29、`person_profile_snapshots` 24→0、`person_writeback_candidates` 86→0、`person_fact_verification` 79→53、`relations` 1→0、`external_memory_refs` 56→5、`chat_summary_checkpoints` 22→10；`person_profile_refresh_queue` 进 4 条 `maiknock_rollback_deep`；二号记忆库未受影响（爸爸 thread 属一号）；宿主 `mai_messages` 早于回退点未动；日志「已清宿主内存上下文（流 self 及本进程活跃流 0 条）：运行时存在=False」。第二次（第 56 幕）复验：日志 `[MaiKnock][回档深清] 记忆深清完成（Bot=7465370ac85c）：段落命中 0，已删 0，画像/事实 {…全 0}`（新路径真正执行）、无第二次「软删除标记」、`hidden_window` 仍 0 行、声明空。
- **离线回归**：`verify_deep_rollback.py` 32 项 ALL PASS（含 G1 空 stream_id 也跑 `run_deep`、G2 缺 target_ts 跳过）；`verify_erase_time_scope.py` ALL PASS（口径改为「全流深清一次 + 账本清窗口行 + 落盘无窗口」）；旧口径的 `verify_rollback_window_single.py` 删除。备份 `E:/Softw/MaiBot/backups/maiknock/2026-12-27-窗口退役深清/`（两份 `tl_self.json`、`chatroom.db`、两份 `metadata.db`、两份 `MaiBot.db`）。
- **回档后立刻清宿主内存上下文（不等 24 小时）**：宿主心流把每条聊天流的上下文缓存在内存里、默认 24 小时才淘汰，只删库里的聊天记录管不到这份缓存（她这一轮仍按旧上下文想）。现在回档落盘后立刻调宿主官方清理入口（与 WebUI `/clear` 同一套：停运行时 + 清 planner 会话 + 清末条消息缓存 + 清工具结果），目标流与本进程所有活跃流一起清；跨 Bot 时对方进程收到 `sback` 后也会自己清。下一条消息进来时从已删过的库重建。
- **失忆话术改按剧情时间算**：回档后「最近 N 小时 / N 天」「已隐去」不再按真实钟表的窗口跨度说，而是按本次回退的**剧情时间幅度**（退半小时剧情就说「最近 1 小时」，与拨过表后真实过了多久无关）。时间线状态新增 `hidden_span_sec`；共享账本 `hidden_window` 新增 `story_span_sec` 列（启动自动补列）；扫幕写窗口按「回退前剧情时刻 − 回退点」写入，账本合并 / 补声明同样按剧情跨度（老数据无跨度时退回真实窗口兜底）。
- **修「回到此处 → 抹除剧情 / 重放剧情」点错幕**（实机事故）：气泡记的是「这一幕在列表里排第几」而不是幕号；滚动触发「加载更早」把旧页合并进列表后列表整体移位，气泡又被复用（文案没变），点下去就作用到了另一幕（实测点第 36 幕实际抹了第 21 幕，失忆窗口左界被拉到 04:43）。现在气泡按钮改为读当前目标、目标幕一律按幕号（seq）在当前列表里找，不再用数组下标；「重放剧情」同款修复。
- **投递回执确认**：聊天室递给 Bot 的消息现在要等到宿主回执（`sys_ack`）才算送到；等不到回执就判失败、重建连接并自动重投（重投沿用同一消息 id，宿主按 id 去重不会重复回话），修掉「显示投递成功但麦麦根本没收到、前端干等」的静默丢包。
- **英文提示词造型交给 LLM**：Bot 配了英文最终提示词时，身材 / 发型 / 服装整份交给 LLM 翻译；性别与年龄仍由代码硬锚定（不交给 LLM）。触发条件只看模型配置，不看字段是不是中文。
- **重制图片不再被旧图覆盖**：重制后回读聊天记录时只补空字段，不再用旧图 / 旧提示词盖掉新结果。
- **生图模型下拉框只显示模型名字**：Bot 生图模型路由、控制台默认模型、解密模型三个下拉不再附带内部编号（`model2` 这类 id），只留用户起的模型名字。
- **生图失败提示说人话**：绘图服务工作流执行失败时，聊天流气泡不再甩出「节点 UNETLoader FileNotFoundError…」这种原文；模型文件找不到（典型是「服务来源」和工作流不配套）与其它工作流执行失败分别给出直白原因和修改去处，技术原文只留在日志里。
- **「抹除剧情 / 回到此处」只抹回退点之后的内容**：以前抹除会拿历次回退累计的大时间段去清扫这只 Bot 的所有聊天记录——在达不刈私聊只抹了 1 秒，却把尔尔私聊更早的记录也物理删了（人物画像的证据消息丢失、画像变空）。现在统一按剧情时间判断：回退到哪个剧情时刻，就只抹剧情时间晚于那一刻的内容（哪条聊天里晚于它都算）；更早的内容——不管在哪个聊天——一律不动。
- **失忆范围只认这一次回退（不再越滚越大）**：上下文遮蔽 / 失忆话术 / 记忆盘点的隐藏窗口以前是历次回退取并集，回档几次后「已抹掉的时间」滚成「最近 5 天」。现在每次回退都把窗口覆盖为**本次**退掉的那一段，失忆话术按本次跨度说（退半小时就说「最近 1 小时」），共享账本的窗口也改为覆盖写；群聊、私聊、正常 Bot、傀儡 Bot 同一口径（私聊双 Bot 时傀儡 Bot 也一起按剧情时间扫幕/置灰/删记忆/写本次窗口）。

## 2026-12-25

- **图片重制闭环**：重制不再新增记录，而是直接覆盖原图历史（保留创建时间与来源）；采样 seed 改随机，避免同提示词重制出同一张图；聊天窗口里的旧图也同步换成新图，控制台和聊天窗不再各显示各的。
- **生图历史按来源筛选**：新增来源 Bot / 聊天流两列与筛选下拉，只显示真名、不露内部代号。
- **媒体开关按幕冻结**：按下「发送消息」那一刻就把当前图片 / 语音开关定格写进账本，本轮回复途中怎么改开关都不影响这一轮，下一幕才生效。
- **18禁总阀波及正常回复**：总阀除了管生图与造型，现在也管正常 Bot 回复和「替我想」台词（生图提示词仍走自己的开关）。
- **旁白头像目录化**：三张头像改由后端实时读 `images/narrator/`，换图不用改代码或重打包；前端 tooltip 文案统一精简。

## 2026-12-24

- **造型与配图**：造型窗口支持按角色存独立风格，傀儡 Bot 造型链路统一；「替我想」配图改读本地生图账本，并补齐失败提示。
- **聊天窗不再卡 512 KiB**：时间线响应不再内联大图 base64，统一走媒体引用 + 分片拉取；时间线改游标分页，私聊线程列表只回元数据。
- **P2 大拆分**：配置、响应守卫、媒体存储、已读未读、聚合轮询、消息搜索等拆成独立模块；前端源码拆到 `webui/src/` 并配构建脚本。
- **体验与稳定**：超时错误在聊天气泡里提示、旁白三头像稳定分配、18禁总阀统一 SFW/NSFW、审计健壮性修复、控制台视觉统一（绿块滑动、主色收敛）。

## 2026-12-23

- **语音导演体系**：Qwen 23 个表演标签 + 逐句自然语言指令，语音可「另存为」到系统窗口。
- **绕开宿主 10 秒超时**：LLM 润色 / 提示词优化统一改后台任务 + 轮询；旁白锚定升格为「既定事实，禁反驳」。
- **控制台配置外置**：配置存到共享 `console.json`，按 `bot_id` 克隆种子继承。

## 2026-12-22

- **语音情绪与节奏**：正则 + LLM 自动判情绪、429 限流治理、字数档重定。
- **多人场景与媒体开关**：多人角色硬锚定、行内媒体开关三挡化（默认概率 / 必开 / 必关）、单 Bot 回复超时（私聊群聊共用）。
- **推荐工作流定稿**：单人鬼影治理参数 + 多人版 + 成因文档。

## 2026-12-21

- **人物造型窗口**：五要素按 Bot 存账本，生图时由 LLM 判断「是不是在画自己」才套用；随后又支持台词触发造型更新，与生图解耦。
- **生图分流**：语言 / 风格按 Bot 解耦、按 Bot 分流生图模型、随机提示词人数锚定；加入作者推荐 RunningHub 国际站工作流与性别年龄锁定。
- **旁白草稿隔离**：按聊天隔离，优化门禁与有正常幕统一口径。

## 2026-12-20

- **画图插件合体**：图片标签页接通后端，生图全链路并入聊天室，以后只维护这一个插件。
- **「替我想」精简版**：起草「我的角色」台词、带上角色名单、空旁白拦截。
- **旁白优化器**：新增旁白优化、内置生图数据目录可配置；媒体开关加来源硬门槛，避免真群聊 / 私聊撞号误触发。

## 2026-12-19

- **生图账本与留痕**：改读绘卷历史总账分片，提示词按图哈希留档；补图异常显式提示、排除表情包、未入账时停补图。
- **前端串行队列**：查询与动作统一进队列，杜绝桥并发拒绝；日志降噪、复制按钮、双回复修复。
- **跨幕防串图**：回复启动时冻结媒体开关快照，迟到生图按幕校验。

## 2026-12-17

- **内置语音**：TTS 客户端并入聊天室，配置页「通用 → 语音」全局共用一份服务商 / Key / 音色；先支持腾讯云 TokenHub（JSON+Hex）与硅基流动（OpenAI 兼容）。配置齐全时不再调用外部语音插件，失败自动回退旧通道。协议参考 WhiteCloudOL_maimai-tts-plugin（AGPL-3.0），只实现聊天室需要的合成请求，未复制其工作台与其余 provider。
- **媒体闸门与体检**：新增全局图片 / 语音概率三档并与行内开关联动锁定；检测宿主开关跨 Bot 脱轨并标红提醒；启动体检清理已删 Bot 的私聊暂停规则与孤儿账本数据；画像对账扩到角色 / 房间旁白 / Bot 全量并纳入展示名签名。

## 2026-12-16

- **恒 real**：删除 mock 演示模式全链路；页面与账本都走真实投递，`bootstrap.stage="real"`。
- **在途轮次**：私聊恢复轮按 `segment_id` 认领并自动收尾；媒体失败 / 图片轮询异常不再把状态条卡死。
- **静默失败收口**：账本写操作统一走严格调用，叫停 / 清快照 / 取消想话 / 建任务失败都如实回 `ok=false`；房间快照读失败回退内存态；替我想领单失败写回 `failed`。
- **跨 Bot 媒体闸门**：租约失效可被下游感知；释放失败有界重试并压短残留租约；语音排队与 TTS 共用总预算。
- **测试与文档**：补 pytest 入口垫片、F-48 六组异常路径断言；交办单逐条记录修复与验证口径。

## 2026-12-15

- 媒体开关按「聊天流 × Bot」隔离；跨 Bot 生图 / 语音共用账本闸门排队。
- 剧情时间按 Bot 共享、按聊天流隔离消息；相通组与自动建流按当前身份统一口径。

## 更早

旧版变更记录见提交历史；此前的「重做中」占位已移除。

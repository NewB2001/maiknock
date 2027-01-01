(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };

  // 2026-12-24：18禁总阀（SFW/NSFW 统一模式开关）。
  // ⚠️ 宿主 iframe 沙箱禁 localStorage（SecurityError，见下方 voidedFolded 说明）⇒ 状态放内存，
  //    持久化复用「置灰幕折叠」同款后端 meta 通道（save_voided_fold / voided_fold_get）。
  // 同时驱动「替我想」「优化旁白」与详情弹窗-人物造型的提示词风格。
  var MASTER_NSFW_META_KEY = "__nsfw_master__";
  var masterNsfwState = false;
  function masterNsfwEnabled() { return masterNsfwState; }
  function masterNsfwStyle() { return masterNsfwState ? "nsfw" : "sfw"; }
  function syncMasterNsfwUi() {
    var on = masterNsfwState;
    ["nsfw-master-group", "nsfw-master-private"].forEach(function (id) {
      var b = $(id);
      if (!b) { return; }
      b.classList.toggle("is-nsfw", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.title = on ? "淫秽不堪" : "合乎周礼";
    });
  }
  function setMasterNsfw(on) {
    masterNsfwState = !!on;
    syncMasterNsfwUi();
    var flag = [masterNsfwState ? "1" : "0"];
    if (typeof voidedFolded === "object" && voidedFolded) {
      voidedFolded[MASTER_NSFW_META_KEY] = flag;
    }
    // 2026-12-25 D-04：写前先读最新再合并写回，避免拿本地旧快照把其他 Bot 刚拨的总阀或折叠态覆盖掉。
    enqueueQuery("voided_fold_get").then(function (latest) {
      var merged = (latest && latest.folded && typeof latest.folded === "object") ? latest.folded : {};
      merged[MASTER_NSFW_META_KEY] = flag;
      voidedFolded[MASTER_NSFW_META_KEY] = flag;
      return enqueueAction("save_voided_fold", { state_json: JSON.stringify(merged) });
    }).catch(function () {});
  }

  (function assignStableDomIds() {
    var nextId = 1;
    function assign(root) {
      if (!root || root.nodeType !== 1) { return; }
      if (!root.id) { root.id = "maiknock-dom-" + nextId++; }
      var descendants = root.querySelectorAll ? root.querySelectorAll("*") : [];
      for (var i = 0; i < descendants.length; i += 1) {
        if (!descendants[i].id) { descendants[i].id = "maiknock-dom-" + nextId++; }
      }
    }
    assign(document.body);
    var observer = new MutationObserver(function (records) {
      records.forEach(function (record) {
        record.addedNodes.forEach(function (node) {
          if (node.nodeType === 1) { assign(node); }
        });
      });
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }());

  // 只挑 Windows 10 自带 Segoe UI Emoji 里一定有的字形：
  // 🥷(Emoji 12) 和 🪄(Emoji 13) 在 Win10 上会显示成豆腐块 □，别用。

  var state = {
    version: "",
    // 2026-12-07：导出弹窗的「保存路径」= 全局保存路径（图片保存复用）
    exportTargetDir: "",
    notice: "",
    timing: {},
    memberPool: [],
    rooms: [],
    replaceTarget: null,
    // ★ 2026-12-09：最近一次「生图失败」提示的 id（同一条只往顶部通知栏写一次）
    lastMediaNoticeId: "",
    editingName: null,
    scriptRows: [],
    // 2026-12-08：草稿按会话分桶，避免 A 聊天内容带到 B 聊天
    //   群聊 key = room_id；私聊 key = "peer_member_id::my_member_id"
    scriptDraftsByRoom: {},
    scriptDomByRoom: {},     // room_id -> 已渲染的 .script-row 节点（切回时直接复用，避免下拉框重包装）
    privateDraftsByPair: {},
    narrator: null,
    privateTimeline: {},
    currentPeerId: null,
    truncateTarget: null,
    stage: "real",   // 聊天室恒 real；bootstrap 后仍显式写一次，避免旧快照误判
    tmGroup: null,
    tmPrivate: null,
    tmOpen: null,
    myRoles: [],
    peers: [],
    managedBots: [],
    peerOrder: [],   // 2026-12-05：拖拽私聊对象后的自定义顺序（空=按聊天时间）
    errors: [],
    errorsDismissedThrough: "",
    errorTimer: null,
    privateSpeaker: "",
    // 2026-12-12 傀儡Bot「替我想」状态（按聊天流隔离，仅限当前聊天）：
    //   key = "room:<roomId>" 或 "private:<peer>::<role>"（与 draft key 同口径）；
    //   值 = { phase: "idle"|"thinking"|"ready", token, timer }。
    //   thinking ⇒ 复用「停止本轮」按钮（语义=停止替我想）+ 冻结操作区；
    //   ready    ⇒ 回复已回填输入框、发送已解锁、按钮文案「再想想」。
    suggestState: {},
    // 2026-12-12 私聊「俩Bot剧情时间一致性」缓存（按聊天流 key = peer::role）：
    //   { consistent: bool, compare: bool, at: ts }；compare=false 表示不构成俩Bot（放行）。
    //   切行/切角色/8s轮询时刷新；不一致 ⇒ 禁用当前私聊流右侧窗口。
    privateTimeConsistency: {},
    timeline: {},
    // 2026-12-24：时间线游标分页状态（按房间 / 私聊对记 hasMore / loadingMore / initialized）
    timelinePaging: {},
    privateTimelinePaging: {},
    roomHasChat: {},   // 2026-12-11：房间是否有聊天记录（决定「导出」按钮显隐）
    privateThreads: [],
    privateThreadsLoaded: false,   // 2026-12-24：私聊线程元数据是否已拉过（防误判空态）
    privateThreadsMetaOnly: false, // 2026-12-24：线程列表是否为纯元数据（新后端）
    currentRoomId: null,
    currentThreadId: null,
    currentView: "stage",
    speakerOrder: [],
    // 界面上不再有「等待节奏」和「写完自动接话」的开关：
    // 等待一律走真实节奏（@点名 ≈0.3s / 自发 ≈0.6s，历史上的演示提速已删除），
    // 接话一律自动。
    autoReply: true,
    speed: 1,
    turn: null,
    lastTurn: null,
    // ⚠ 2026-12-06：私聊轮次状态**按「对方 × 我的角色」这一对存**——
    //   切对象/切角色不再清空 ⇒ 切回来时「已等待 X.Xs」还在（用户要求：
    //   「一切换聊天对象再回来，等待中就消失」）。
    //   key = "peer_member_id::my_member_id"；每对各有 turn / lastTurn / lock / token，
    //   不同对之间互不干扰（可以对 A 等待的同时对 B 递话）。
    privateTurns: {},
    // ★ 2026-12-16：iframe 重建后从账本在途单恢复出来的那一对私聊。
    //   loadPrivateThreads 懒加载到达时据此保住当前选择，不让「最近聊过的对象」
    //   把还在等待的那一对顶掉（等待条/禁用发送按钮因此不会早退）。
    restoredInflightPair: null,
    // 私聊回复超时（秒）：由 bootstrap 从 [plugin].private_reply_timeout_seconds 下发。
    botReplyTimeoutSeconds: 180,
    // ★ 2026-12-10：群聊「停止本轮」按房间持久化 —— 等账本在途单回来后
    //   逐房间恢复按钮；切房间只显示属于那一间的那一个（不会串台）。
    roomTurns: {},
    // ★ 2027-01-02 群聊体检 G-03：房间最近幕的轮次状态（segment_id → open/done/timeout），
    //   来自 shell_timeline.turn_states；后端提前整幕 timeout 时前端当场收尾。
    roomTurnStates: {},
    // ★ 2026-12-13：群聊「替我想」虚拟轮按房间存 —— 房间A/B可同时想，各自窗口独立显示。
    suggestGroupTurns: {},
    // ★ 2026-12-13：群聊「替我想」当前操作的行（{roomId,index,memberId}）——行=一条聊天流
    activeSuggestRow: null,
    // ⚠️ 异常/超时后的「持续锁定」（2026-11-28 用户拍板）：
    //    意外中断（Bot 缺人/上游错误）⇒ 提示点「回到此处」重试；
    //    超时（思考慢）⇒ 提示仍是「等待中」，让用户自己查聊天流/日志。
    //    两者都**保持发送窗口禁用**，直到用户点「回到此处」截断剧情（=重试入口）。
    //    按归属存（房间 / 私聊对），不影响其他房间/角色继续发。
    turnLock: null,          // { room_id, kind: "interrupted"|"timeout", note }
    turnToken: 0,
    // 用户发图（2026-11-29）：待发送的图（顺序 = 图N）+ upload_id → 本地 data URI
    //（大图走 push_media 分片上传，本地留一份画时间线/缩略图，不依赖响应回传）
    privateAttach: [],       // [{ upload_id, dataUri, name }]
    // 2026-12-08：群聊单角色样式用的独立待发图（跟私聊彻底分开，草稿不串台）
    groupSimpleAttach: [],
    localUploads: {},        // { upload_id: dataUri }
    // 剧行发图（2026-11-29）：点「插入图片」的当前行（隐藏选图框的目标）
    scriptAttachTarget: null,
    elapsedTimer: null,
    elapsedNode: null,
    privateElapsedTimer: null,
    privateElapsedNode: null,
    // 媒体开关（生图 / 生语音）：按「聊天流 × Bot」存
    mediaPrefs: {},
    voiceConfigured: {},
    // ★ 2026-12-23 语音设置页名册（含傀儡 Bot，来自 shell_bot_voice_routes）
    voiceRosterBots: [],
    // 2026-12-20：每个 Bot 是否已配置可用的生图模型（未配置 ⇒ 图片按钮禁用）
    imageConfigured: {},
    // 全局概率三档：off=全关锁定 / on=全开锁定 / custom=按行内开关
    mediaModes: {},
    // 2026-12-20：概率原始值（0~1）——custom 档的开关悬浮提示要显示「当前的概率是N%」
    mediaProbabilities: { image: 0.05, voice: 0.2 }
  };
  var roomClockStatusCache = {};


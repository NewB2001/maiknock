  // ── 私聊轮次状态：按「对方 × 我的角色」逐对存 ─────────────────────
  //   ★ 2026-12-06 用户要求：「一切换聊天对象再回来，等待中就消失」——
  //     根因是切对象时把 state.privateTurn 直接置 null ⇒ 整轮状态被销毁，
  //     切回来后前端已经没有任何东西可显示（后端其实还在回）。
  //   现在每对私聊各存各的：turn（进行中）/ lastTurn（刚结束）/ lock（异常锁定）/
  //   token（取消用）。不同对互不干扰 ⇒ 切走再回来，状态原样还在。
  function privatePairKey(peerId, myRoleId) {
    return String(peerId || "") + "::" + String(myRoleId || "");
  }
  function privatePairState(peerId, myRoleId) {
    var key = privatePairKey(peerId, myRoleId);
    if (!state.privateTurns[key]) {
      state.privateTurns[key] = { turn: null, lastTurn: null, lock: null, token: 0 };
    }
    return state.privateTurns[key];
  }
  function currentPrivatePair() {
    return privatePairState(state.currentPeerId, state.privateSpeaker);
  }
  function privatePairIsCurrent(peerId, myRoleId) {
    return privatePairKey(peerId, myRoleId)
      === privatePairKey(state.currentPeerId, state.privateSpeaker);
  }
  // 单个 Bot 回复等待上限（毫秒）：和后端 [plugin].bot_reply_timeout_seconds 同一口径，
  // 私聊群聊共用。页面拿不到 bootstrap（旧缓存/异常）时兜底 180 秒并夹在配置范围内。
  function botReplyTimeoutMs() {
    var sec = Number(state.botReplyTimeoutSeconds || 0);
    if (!isFinite(sec) || sec <= 0) { sec = 180; }
    sec = Math.max(30, Math.min(600, sec));
    return sec * 1000;
  }
  // 2026-12-21：群聊「波内共用、波外累加」——
  //   同一波里的 Bot 同时投递、共用一个 botReplyTimeoutMs；
  //   复合/串行接话按波次累加：N 波 ⇒ N × 上限（如三波 3×180=540 秒）。
  //   取有效波数（过滤空波；拿不到 waves 时退回 1 波=共用）。
  function waveCountOf(plan) {
    var waves = (plan && plan.waves) || (plan && plan.plan && plan.plan.waves) || [];
    if (!Array.isArray(waves)) { return 1; }
    var n = 0;
    for (var i = 0; i < waves.length; i += 1) {
      var w = waves[i];
      if (Array.isArray(w) ? w.length > 0 : (w && typeof w === "object")) { n += 1; }
    }
    return Math.max(1, n);
  }
  // 群聊整幕等待上限（毫秒）= 波数 × 单 Bot 上限。
  function groupTurnTimeoutMs(plan) {
    return botReplyTimeoutMs() * waveCountOf(plan);
  }
  // 恢复出来的那一对是否真的还在等。用它而不是「有任何一对在等」来跳过
  // loadPrivateThreads 的重绘早退，避免正常轮询每 1 秒重建语音 <audio>。
  function restoredInflightStillRunning() {
    var picked = state.restoredInflightPair;
    if (!picked) { return false; }
    var ps = privatePairState(picked.peer, picked.mine);
    return !!ps.turn;
  }
  // 某个私聊对象（不论当前选的是哪一对）是不是还有一轮在等
  function privatePeerIsWaiting(peerId) {
    var id = String(peerId || "");
    var keys = Object.keys(state.privateTurns);
    for (var i = 0; i < keys.length; i += 1) {
      var ps = state.privateTurns[keys[i]];
      if (!ps || !ps.turn) { continue; }
      // 2026-12-15：「替我想」的等待轮虽然记着 peer_member_id，但干活的是我方傀儡 Bot，
      // 不能再给对方行挂「回复中」（badge 移到「我的角色」行，见 syncPrivateWaitingMarks）。
      if (ps.turn.suggest) { continue; }
      if (String(ps.turn.peer_member_id || "") === id) { return true; }
    }
    return false;
  }
  // 有没有任何一对还在等（⇒ 「已等待」计时器要不要继续跑）
  function anyPrivateTurnRunning() {
    var keys = Object.keys(state.privateTurns);
    for (var i = 0; i < keys.length; i += 1) {
      var ps = state.privateTurns[keys[i]];
      if (ps && ps.turn) { return true; }
    }
    return false;
  }
  // 某个「对方 × 我的角色」的线程（**不依赖当前选择** ⇒ 轮询切走也不串台）
  function findPrivateThread(peerId, myRoleId) {
    for (var i = 0; i < state.privateThreads.length; i += 1) {
      var thread = state.privateThreads[i];
      if (thread.peer_member_id === peerId && thread.my_member_id === myRoleId) { return thread; }
    }
    return null;
  }
  // 某一对私聊的时间线段（按对定位 ⇒ 不受当前选择影响）
  // 2026-12-24：新后端线程列表不带 segments ⇒ 由 loadPrivateTimeline 按需拉取并
  // 写入 state.privateTimeline；这里保留旧内联 segments 的兼容回退（探针/旧后端）。
  function privateSegmentsOf(peerId, myRoleId) {
    var key = privatePairKey(peerId, myRoleId);
    if (!state.privateTimeline[key]) {
      var thread = findPrivateThread(peerId, myRoleId);
      if (thread && Array.isArray(thread.segments) && thread.segments.length) {
        state.privateTimeline[key] = thread.segments.map(cloneSegment);
      } else {
        return [];
      }
    }
    return state.privateTimeline[key];
  }

  // 2026-12-12 傀儡Bot：挑默认私聊对象时，只认**当前还在「麦麦Bot」名单里的** Bot。
  // 历史聊天里那个已变成傀儡 Bot 的旧对象不能再当默认窗口（否则一开聊天室
  // 就看到「自己跟自己的聊天记录」）。优先取名单里最近聊过的，否则第一个。
  function firstManagedPeer(myRoleId) {
    var ids = {};
    (state.managedBots || []).forEach(function (m) {
      if (m && m.peer_member_id) { ids[m.peer_member_id] = true; }
    });
    var recent = latestPeerFor(myRoleId);
    if (recent && ids[recent]) { return recent; }
    var threads = state.privateThreads || [];
    for (var i = threads.length - 1; i >= 0; i -= 1) {
      var t = threads[i];
      if (t && t.peer_member_id && ids[t.peer_member_id]) { return t.peer_member_id; }
    }
    return (state.managedBots || []).length ? state.managedBots[0].peer_member_id : null;
  }

  // 切到某个私聊对象。视角（当前操作的角色）由「我的角色」面板点选决定，
  // 不随点 Bot 而变；只有当前角色已失效时才兜底选第一个。
  function switchPeer(peerId) {
    savePrivateDraft();      // 2026-12-08：先存旧对方的草稿
    state.currentPeerId = peerId;
    state.peerPickedByUser = true;   // 用户手动接管选择 ⇒ loadPrivateThreads 不再自动跟随
    // ★ 2026-12-06：切对象**不再清空**轮次状态。
    //   轮次状态按「对方 × 我的角色」逐对存（privateTurns），切走只是切走，
    //   切回来时这一对的「已等待 X.Xs」原样还在（2026-12-04 那句「切对象时清干净」
    //   会把状态整个销毁 ⇒ 用户切回来连「对方还在不在回」都看不出来）。
    //   计时器也不停 ⇒ 切走期间照样在跳。
    if (!allMyRoles().some(function (m) { return m.member_id === state.privateSpeaker; })) {
      state.privateSpeaker = allMyRoles().length ? allMyRoles()[0].member_id : "";
    }
    loadPrivateDraft();      // 再取「新对方 × 当前角色」这一对的草稿
    syncTimeMachineLock();   // 2026-12-08：切换对象后立刻重算时间组件锁定态
    refreshPrivateTimeConsistency();  // 2026-12-12：切对象后重算俩Bot剧情时间一致性
    updateBotEditSync();
    // 分隔符的日期跟「时光机」同口径（2026-12-01）：换成新的一对就换时间线
    ensureStoryOffset("private", true, true);
    renderPrivatePeers();
    renderMyRoles();
    // 2026-12-08：消息区等线程数据到位后统一渲染一次，避免同步+异步两次重绘
    renderPrivateTurnState();
    updateSubmitButtons();   // 切私聊对象 ⇒ 按新的一对重算禁用
    // ⚠️ 切回来时重拉线程列表（2026-11-27）：这一对的 segments 可能在切走期间
    //    才由 collector 写进账本（比如迟到回复），本地 privateThreads
    //    还是旧的 ⇒ 会显示「还没有聊天记录」。重拉一次即可（失败保留旧内容）。
    loadPrivateThreads(false, true).then(function () {
      if (state.currentPeerId === peerId) { renderPrivate(); }
    });
  }

  // 切到另一个私聊对象：中间窗口的标题、时间线、剧本窗口、调试面板全跟着切
  function switchThread(threadId) {
    for (var i = 0; i < state.privateThreads.length; i += 1) {
      if (state.privateThreads[i].thread_id === threadId) {
        switchPeer(state.privateThreads[i].peer_member_id);
        return;
      }
    }
  }

  function nowClock() {
    var d = new Date();
    function pad(n) { return n < 10 ? "0" + n : "" + n; }
    // 2026-12-06：时分秒（用户要求，气泡头与我的角色都跟着变）
    return pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  // 完整时刻（2026-12-01）：与账本/宿主的 created_at 同口径
  // （``YYYY-MM-DD HH:MM:SS``），分隔符的日期后缀要用。
  function nowStamp() {
    var d = new Date();
    function pad(n) { return n < 10 ? "0" + n : "" + n; }
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate())
      + " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  // 账本 `YYYY-MM-DD HH:MM:SS` ⇒ 毫秒时间戳（恢复出来的轮次据此继续显示「已等待」）。
  // 解析不了就退回当前时刻——宁可显示 0 秒，也不让按钮算成 7 小时前的怪值。
  function nowMsFromClock(text) {
    var m = String(text || "").match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})/);
    if (!m) { return Date.now(); }
    var t = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime();
    return isFinite(t) && t > 0 ? t : Date.now();
  }


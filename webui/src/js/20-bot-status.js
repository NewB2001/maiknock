  // ── Bot 可用性（2026-11-28）────────────────────────────────────────────
  // 判据跟后端 roster.is_selectable 对齐：ready / style_unfixed 可用，
  // stopped / gateway_off / unknown 不可用。风格未固化只提示不拦。
  var AVAILABLE_STATUSES = { ready: 1, style_unfixed: 1 };
  function botAvailable(status) {
    var s = String(status || "");
    if (!s) { return true; }               // 没状态信息 ⇒ 不误伤（mock / 老账本）
    return !!AVAILABLE_STATUSES[s];
  }
  // 从受管名单里按 peer_member_id 找这个 Bot 的可用性快照（轮询会更新它）
  function managedBotById(peerMemberId) {
    for (var i = 0; i < (state.managedBots || []).length; i += 1) {
      if (state.managedBots[i].peer_member_id === peerMemberId) { return state.managedBots[i]; }
    }
    return null;
  }
  function isPeerUnavailable(peerMemberId) {
    var managed = managedBotById(peerMemberId);
    if (managed && managed.status) { return !botAvailable(managed.status); }
    var member = memberById(peerMemberId);
    if (member && member.status) { return !botAvailable(member.status); }
    return false;
  }
  // 2026-12-04：Bot 只要进了任一房间，私聊时光机就隐藏 ——
  // 群聊是「所有 Bot 共用一条剧情时间」，私聊再单独拨会把它拨歪。
  function peerInGroup(peerMemberId) {
    var id = String(peerMemberId || "");
    if (!id) { return false; }
    return (state.rooms || []).some(function (room) {
      return (room.member_ids || []).some(function (mid) { return String(mid) === id; });
    });
  }
  // 2026-12-13 修复：私聊「我方角色」（可能是傀儡 Bot）入群时，剧情时间由群统一管理，
  //   同样要禁用时间组件 / 隐藏「回到此处」。旧判据只查对方 peer ⇒ 漏判了傀儡 Bot。
  function privateRoleInGroup() {
    if (state.currentView !== "private" && !state.currentPeerId) { return false; }
    return peerInGroup(state.privateSpeaker);
  }
  // 私聊时间是否被群接管：对方入群 OR 我方角色（傀儡）入群。
  function privateTimeManaged() {
    return peerInGroup(state.currentPeerId) || privateRoleInGroup();
  }
  function syncPrivateTimeMachineVisibility() {
    // 2026-12-13：对方入群 OR 我方傀儡角色入群 ⇒ 时间由群统一控制
    var locked = privateTimeManaged();
    var btn = $("time-machine-private-btn");
    if (btn) {
      // 2026-12-11：恢复 12-08 策略 —— 锁定 Bot 仍显示「注入旁白」入口，
      // 只禁用弹窗里的时间调节组件（旁白本身照样能注入）
      btn.hidden = false;
      btn.title = locked
        ? "已入群，剧情时间由群聊统一控制"
        : "写一段旁白推进剧情，可指定时间";
    }
    syncTimeMachineLock();
    updateBotEditSync();
    return locked;
  }

  // 2026-12-08：Bot 已入群 ⇒ 私聊「注入旁白」弹窗里的时间调节组件禁用；
  // 剧情输入框和「生成剧情」仍可用（不指定时间 = 当前时间）。
  function syncTimeMachineLock() {
    // 2026-12-13：对方入群 OR 我方傀儡角色入群 ⇒ 禁用时间调节组件
    var locked = privateTimeManaged();
    var panel = state.tmPrivate;
    if (!panel || !panel.timeRow) { return locked; }
    panel.timeRow.classList.toggle("is-locked", locked);
    Array.prototype.forEach.call(panel.timeRow.querySelectorAll("select,input"), function (el) {
      el.disabled = locked;
      // 2026-12-11：锁定原因改为悬浮提示（不再占弹窗空间）
      if (el.dataset.tmTitleBase === undefined) { el.dataset.tmTitleBase = el.title || ""; }
      el.title = locked ? "退出群聊房间后才能改" : el.dataset.tmTitleBase;
    });
    return locked;
  }
  // 群房间里是否有「可用」Bot（沿用旧口径，供别处判断「一个能接话的都没有」）
  function roomHasUsableBot() {
    return botMembers().some(function (m) { return botAvailable(m.status); });
  }
  // 兼容旧调用名（语义 = 「没有可用 Bot」）
  function roomHasUnavailableBot() {
    return !roomHasUsableBot();
  }
  // ★ 2026-12-04 20:53 用户改口径：房间内**只要有一个 Bot 禁用** ⇒ 聊天窗 + 剧本窗整窗禁用。
  //    不再按「还有可用 Bot 就放行」处理（1 可用 + 1 禁用也算禁用）。
  //    ⚠️ 空房间（一个 Bot 都没有）不算「有禁用的」⇒ 交给 roomHasAvailableMember 那道判据管。
  function roomHasDisabledBot() {
    var bots = botMembers();
    return bots.length > 0 && bots.some(function (m) { return !botAvailable(m.status); });
  }
  // ── 2026-12-12 私聊「俩Bot剧情时间一致性」───────────────────────────
  // 当前私聊对 = 对方 Bot X（currentPeerId）× 我方角色 Y（privateSpeaker）。
  // Y 是傀儡 Bot 时才比对 X/Y 的剧情时间（秒级 round，后端口径）；
  // 不一致 ⇒ 禁用当前聊天流的右侧窗口，强制先去对齐剧情时间。
  // 2026-12-15：禁用提示里的两个名字，跟聊天窗标题「伊伊 ⇄ 尔尔」同源（人设昵称，不是实例名）。
  function privatePairNames() {
    var mine = "";
    (state.myRoles || []).forEach(function (item) {
      if (item.member_id === state.privateSpeaker) { mine = item.display_name || ""; }
    });
    var peer = null;
    (state.managedBots || []).some(function (item) {
      if (item.peer_member_id === state.currentPeerId) {
        peer = item.peer_name || item.bot_name || "";
        return true;
      }
      return false;
    });
    if (!peer) {
      var fromPool = memberById(state.currentPeerId);
      peer = fromPool ? (fromPool.display_name || "") : "";
    }
    return { mine: mine, peer: peer };
  }
  function privateMismatchTitle() {
    var names = privatePairNames();
    return (names.mine || "我方角色") + "和" + (names.peer || "对方 Bot")
      + "剧情时间对不上，先对齐再私聊";
  }
  function privateTimeConsistent() {
    // 没数据（还没拉取 / 拉取失败）⇒ 放行，绝不误禁。
    var c = state.privateTimeConsistency[privatePairKey(state.currentPeerId, state.privateSpeaker)];
    return !c || c.consistent !== false;
  }
  async function refreshPrivateTimeConsistency() {
    var peer = String(state.currentPeerId || "");
    var mine = String(state.privateSpeaker || "");
    if (!peer || !mine) { return; }
    try {
      var data = await enqueueQuery("private_timeline_consistent", {
        peer_member_id: peer, my_member_id: mine
      });
      state.privateTimeConsistency[privatePairKey(state.currentPeerId, state.privateSpeaker)] = {
        consistent: !!(data && data.consistent),
        compare: !!(data && data.compare),
        at: Date.now()
      };
      updateWindowDisabled();
    } catch (error) {
      // 拉取失败 ⇒ 不清旧值、不禁用（宁可放行也不误伤）。
    }
  }
  // 私聊可用性（2026-12-03）：同时要有「我的角色」和至少一个状态可用的私聊对象。
  // 受管 Bot 全部禁用 ⇒ 视同没有私聊对象（用户拍板）。
  function hasUsablePrivatePeer() {
    return (state.managedBots || []).some(function (managed) {
      return !isPeerUnavailable(managed.peer_member_id);
    });
  }
  function hasUsablePrivatePair() {
    return (state.myRoles || []).length > 0 && hasUsablePrivatePeer();
  }
  // 群聊可用性（2026-12-03）：有房间，且房间里至少有一个可用成员。
  // 「我的角色」无条件算可用；Bot 只有 ready / style_unfixed 算可用
  // （全是禁用 Bot 的空壳房间 ⇒ 视同没有角色）。
  function roomHasAvailableMember() {
    var room = currentRoom();
    if (!room) { return false; }
    return roomMembers(room).some(function (m) {
      return m.kind === "user_role" || !isPeerUnavailable(m.member_id);
    });
  }
  // 2026-12-07：房间里有没有可用的 Bot 角色。
  // 只有「我的角色」没有 Bot ⇒ 群聊接不了话，聊天窗 + 剧本窗整窗禁用。
  function roomHasBot() {
    var room = currentRoom();
    if (!room) { return false; }
    // 2026-12-12 傀儡Bot：傀儡是我方角色，不算「能接话的 Bot」
    return roomMembers(room).some(function (m) {
      return m.kind === "bot" && !m.puppet && !isPeerUnavailable(m.member_id);
    });
  }
  /* [UI_STATE] 单一派生态（2026-12-11）
     所有「由数据算出来的 UI 状态」只在这里算、只在 applyUiState 里写 DOM。
     改禁用/提示/消息窗模式时只动这两处，别再散到各 render 函数里。 */
  function deriveUiState() {
    var room = currentRoom();
    var hasRoom = !!room;
    // 2026-12-12 傀儡Bot：傀儡也是「我方角色」⇒ 有她在就不算「房间里没有我方角色」
    var noStageRole = hasRoom && !roomMembers(room).some(function (m) { return m.kind === "user_role" || !!m.puppet; });
    var noGroupBot = !roomHasBot();
    var noPrivatePair = !hasUsablePrivatePair();
    var noRole = !(state.myRoles || []).some(function (m) { return m.member_id === state.privateSpeaker; });
    var noPeer = !(state.managedBots || []).length;
    // 2026-12-15：只算一次；时间不一致时聊天窗 + 消息窗共用同一句带昵称的提示。
    var timeConsistent = privateTimeConsistent();
    var mismatchTip = timeConsistent ? "" : privateMismatchTitle();
    return {
      hasRoom: hasRoom,
      groupBlocked: !hasRoom || noStageRole || noGroupBot,
      noStageRole: noStageRole,
      noGroupBot: noGroupBot,
      // 2026-12-12：俩Bot剧情时间不一致 ⇒ 禁用当前私聊流右侧窗口
      privateUnavailable: noPrivatePair || isPeerUnavailable(state.currentPeerId) || !timeConsistent,
      noPrivatePair: noPrivatePair,
      privateTimeMismatch: !!mismatchTip,
      privateMismatchTitle: mismatchTip,
      privateComposerDisabled: noPeer || noRole,
      privateComposerTitle: mismatchTip || (noRole ? "先在左边选一个「我的角色」" : ""),
      composerSingleRole: composerSimpleStyle()
    };
  }
  function applyUiState(s) {
    var mainEl = document.querySelector("main.main");
    if (mainEl) {
      // ★ 2026-12-13 修「群聊禁用窜台到私聊」：main 的整窗禁用是群聊口径
      //   （房间内角色/Bot 齐不齐），只能作用于群聊模式。私聊模式的可用性
      //   由下面 private-view 的 privateUnavailable 单独管，不能拿群聊状态
      //   把私聊窗口也灰掉、还挂群聊提示（实测「回到麦麦Bot」后私聊被误禁）。
      var pvEl0 = $("private-view");
      var inPrivateMode = !!(pvEl0 && !pvEl0.hidden);
      var mainBlocked = !inPrivateMode && s.groupBlocked;
      mainEl.classList.toggle("is-unavailable", mainBlocked);
      mainEl.title = !mainBlocked ? ""
        : (!s.hasRoom ? "先创建房间" : "房间里「我的角色」和「麦麦Bot」各至少 1 个");
    }
    ["private-view", "composer-private"].forEach(function (id) {
      var el = $(id);
      if (!el) { return; }
      el.classList.toggle("is-unavailable", s.privateUnavailable);
      // 2026-12-15：聊天窗也挂同一句昵称提示；别的原因禁用（无可用对象等）不挂，
      //   免得把「无可用私聊」误说成时间不一致。消息窗 title 在下面统一写。
      if (id === "private-view") { el.title = s.privateMismatchTitle || ""; }
    });
    var privateTitle = $("private-title");
    if (privateTitle && s.noPrivatePair) { privateTitle.textContent = "无可用私聊"; }
    var privateComposer = $("composer-private");
    if (privateComposer) {
      privateComposer.classList.toggle("is-disabled", s.privateComposerDisabled);
      privateComposer.title = s.privateComposerTitle;
    }
    // 旧的两处禁用类统一清掉（兼容历史 DOM，真正禁用已上移到 main）
    var stageView = $("stage-view"), composerEl = $("composer");
    if (stageView) { stageView.classList.remove("is-unavailable"); stageView.title = ""; }
    if (composerEl) { composerEl.classList.remove("is-unavailable"); composerEl.title = ""; }
    var stageTitle = $("stage-room-name");
    if (stageTitle && (s.noStageRole || s.noGroupBot)) { stageTitle.textContent = "无可用群聊"; }
    var membersPanel = $("panel-members");
    if (membersPanel) {
      membersPanel.classList.toggle("is-disabled", !s.hasRoom);
      membersPanel.title = !s.hasRoom
        ? "先创建房间"
        : (freezeGroup() ? "等回复结束再操作群员" : "");
    }
    if (composerEl) { composerEl.classList.toggle("is-single-role", s.composerSingleRole); }
  }

  // 统一刷新两处窗口的禁用态：私聊看当前对方，群聊看当前房间。
  // 左栏列表不在这里动 —— 列表始终可点，才能切到别的 Bot 逃离禁用态。
  function updateWindowDisabled() {
    applyUiState(deriveUiState());
    var hasRoom = !!currentRoom();
    var allBotsMuted = roomAllBotsMuted();
    var timeMachineButton = $("time-machine-btn");
    // 2026-12-06「冻结操作」：这一轮还在等 Bot 回复 ⇒ 时光机也要禁
    if (timeMachineButton) {
      timeMachineButton.disabled = !hasRoom || allBotsMuted || freezeGroup();
    }
    if (!hasRoom && state.tmGroup) {
      state.tmGroup.hidden = true;
      if (state.tmOpen === "group") { state.tmOpen = null; }
    }
    // 2026-12-05「时刻战备」：私聊发送窗从不可用恢复后，文本框自动就位。
    focusPrivateText();
    syncFreezeUi();
  }

  // 私聊文本框「时刻战备」（2026-12-05）：有可聊天角色 + 发送窗可用时自动获得焦点。
  // ⚠️ 只做「就位」不做「霸占」——弹窗/配置浮层打开、或用户正在别的输入框里打字时
  //    不抢焦点，否则会打断重命名 / 麦麦找你 / 确认弹窗等操作。
  function focusPrivateText() {
    // ⚠️ 用 DOM 实际可见性判视图，不依赖 state.currentView ——
    // 页面 HTML 默认把私聊 tab 设为 is-active，而 state.currentView 初始是 "stage"，
    // 首屏用户看到的就是私聊页；若按状态变量判断会把自己挡掉（2026-12-05 实测坑）。
    var privateView = $("private-view");
    if (!privateView || privateView.hidden) { return; }
    var composer = $("composer-private");
    var text = $("private-text");
    if (!composer || !text || composer.hidden) { return; }
    if (composer.classList.contains("is-unavailable")) { return; }
    if (!hasUsablePrivatePair() || isPeerUnavailable(state.currentPeerId)) { return; }
    var blocking = ["confirm-overlay", "cleanup-overlay", "bot-edit-overlay", "role-detail-overlay", "proactive-pop"];
    for (var i = 0; i < blocking.length; i += 1) {
      var ov = $(blocking[i]);
      if (ov && !ov.hidden) { return; }
    }
    var active = document.activeElement;
    if (active && active !== text && active !== document.body) {
      var tag = (active.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || active.isContentEditable) { return; }
    }
    text.focus();
  }

  // 「时刻战备」焦点归还（2026-12-05 用户加强）：焦点被别的输入框借走后，
  // 一旦那次输入结束（blur / Enter 提交 / 点了别的按钮 / 浮层关闭），自动回到私聊文本框。
  // ⚠️ 只归还、不霸占：焦点若已落到**另一个**输入框（用户连续在几个框间打字），不抢。
  //    focusout 在 document 上冒泡，动态创建的重命名框 / 添加框都自动覆盖。
  document.addEventListener("focusout", function (event) {
    var from = event.target;
    if (!from || from.id === "private-text") { return; }   // 离开主文本框不用再归还
    var tag = (from.tagName || "").toLowerCase();
    if (tag !== "input" && tag !== "textarea" && !from.isContentEditable) { return; }
    // 等这一拍让新焦点落定（比如从重命名框 Tab 到添加框）
    setTimeout(function () {
      var active = document.activeElement;
      if (active && active !== document.body) {
        var activeTag = (active.tagName || "").toLowerCase();
        // 新焦点是任何可交互控件（含按钮/下拉）⇒ 用户还在操作，别抢
        if (activeTag === "input" || activeTag === "textarea" || activeTag === "select"
            || activeTag === "button" || activeTag === "a" || active.isContentEditable) { return; }
      }
      // 焦点落到 body / 非交互区域 = 刚才那个框的操作已收尾 ⇒ 归还
      focusPrivateText();
    }, 0);
  });

  function memberById(id) {
    for (var i = 0; i < state.memberPool.length; i += 1) {
      if (state.memberPool[i].member_id === id) { return state.memberPool[i]; }
    }
    return null;
  }

  // 当前房间的群员（成员是「房间级」的配置，每个房间一份名单）
  function roomMembers(room, keepOrder) {
    if (!room) { return []; }
    var list = [];
    (room.member_ids || []).forEach(function (id) {
      var member = memberById(id);
      if (member) { list.push(member); }
    });
    // 2026-12-05：拖拽换位置后，群员渲染必须按 room.member_ids 的原顺序，
    // 不能再按 sort_order 重排（否则拖完重绘就被排回去 = 看起来无效）。
    // 只给「渲染群员面板」传 keepOrder=true；别处的逻辑判断仍用旧排序。
    if (keepOrder) { return list; }
    list.sort(function (a, b) {
      var aUser = a.kind === "user_role";
      var bUser = b.kind === "user_role";
      if (aUser !== bUser) { return aUser ? -1 : 1; }
      return (a.sort_order || 99) - (b.sort_order || 99);
    });
    return list;
  }

  // 2026-12-12 傀儡Bot：她是不是还在某个房间里。
  //   用来决定「回到麦麦Bot」按钮给不给（还在房间里 ⇒ 不给，先退群再来）。
  function memberInAnyRoom(memberId) {
    var rooms = state.rooms || [];
    for (var i = 0; i < rooms.length; i += 1) {
      var ids = rooms[i].member_ids || [];
      if (ids.indexOf(memberId) >= 0) { return true; }
    }
    return false;
  }

  // 当前房间里的麦麦 Bot = 本轮接话的候选范围
  // 2026-12-12 傀儡Bot：傀儡已被剪切进「我的角色」⇒ 她不接话，不进这个口径
  //   （接话多选框 / 状态条等待提示的 Bot 数 / 全禁言判据 / 可用性判据都走这里）
  function botMembers() {
    return roomMembers(currentRoom()).filter(function (m) { return m.kind === "bot" && !m.puppet; });
  }

  // 这个房间里被禁言的 Bot（成员 id → true）
  function mutedMemberIds(room) {
    var map = {};
    if (!room) { return map; }
    (room.muted_member_ids || []).forEach(function (id) { map[id] = true; });
    return map;
  }
  // 2026-12-06：房间里有 Bot 且全部禁言 ⇒ 没人能接话，剧本窗/时光机/重放都要禁
  function roomAllBotsMuted() {
    var room = currentRoom();
    if (!room) { return false; }
    // 2026-12-06 终版：直接按房间原始 member_ids 判 Bot，不经过 memberById/DOM——
    // 那些路径在渲染时序里可能还没就绪，导致「红字禁言了但判定说没全禁」。
    var muted = mutedMemberIds(room);
    var idList = (room.member_ids || []).map(function (id) { return String(id); });
    var botIds = idList.filter(function (id) {
      var m = memberById(id);
      // 2026-12-12 傀儡Bot：傀儡不算「能接话的 Bot」，她禁言与否不影响全禁言判据
      return m && m.kind === "bot" && !m.puppet;
    });
    if (!botIds.length) { return false; }
    var byData = botIds.every(function (id) { return !!muted[id]; });
    if (byData) { return true; }
    // 兜底：DOM 实际状态（群员面板 Bot 区每行都带 is-muted）
    var rows = document.querySelectorAll("#members-bot > li");
    if (!rows.length) { return false; }
    return Array.prototype.every.call(rows, function (li) { return li.classList.contains("is-muted"); });
  }
  // ★ 2027-01-02 群聊体检 G-04：这个房间是否「没有任何能接话的正常 Bot」——
  //   全部正常 Bot 被禁言，或房间里只有傀儡 Bot / 我的角色（没有正常 Bot）。
  function roomNoSpeakableBots() {
    var room = currentRoom();
    if (!room) { return false; }
    var ids = (room.member_ids || []).map(function (id) { return String(id); });
    if (!ids.length) { return false; }
    var muted = mutedMemberIds(room);
    var normalBots = [];
    ids.forEach(function (id) {
      var m = memberById(id);
      if (m && m.kind === "bot" && !m.puppet) { normalBots.push(String(m.member_id || id)); }
    });
    if (!normalBots.length) { return true; }
    return normalBots.every(function (id) { return !!muted[id]; });
  }
  // 2026-12-06：刷新所有已打开的「回到此处」气泡里的重放按钮（气泡可能早于禁言变化就建好了）
  function refreshReplayDisabled() {
    var allMuted = roomAllBotsMuted();
    Array.prototype.forEach.call(document.querySelectorAll("[data-tc-replay]"), function (btn) {
      btn.disabled = allMuted;
      btn.title = allMuted ? "所有 Bot 都禁言了"
        : "抹掉这一幕，让 Bot 重说一遍";
    });
  }

  // 「我的角色」= 我自己演的角色，**全局一份、有顺序**（不挂在某个房间下）。
  function allMyRoles() {
    return state.myRoles;
  }

  // 剧本框里能选的角色**只有「我的角色」**——Bot 是接话方，不是说话方。
  function myRoleMembers(room) {
    if (!room) { return state.myRoles; }
    var inRoom = {};
    (room.member_ids || []).forEach(function (id) { inRoom[id] = true; });
    return state.myRoles.filter(function (m) { return inRoom[m.member_id]; });
  }

  /* [COMPOSER_LAYOUT] 消息窗模式 / 两挡高度 ───────────── */
  // 2026-12-08：群聊消息窗样式判据——房间内「我的角色」不足 2 个 ⇒ 私聊同款大输入框；
  // 只有 ≥2 个（要选谁说话）才用原来的台词行/标签栏样式。
  function composerSimpleStyle() {
    return state.currentView === "stage" && myRoleMembers(currentRoom()).length < 2;
  }
  function syncComposerMode() {
    applyUiState(deriveUiState());
    syncComposerHeightForRows();   // 单角色↔标签式切换时重算高度挡位
    syncComposerAttachExtra();     // 2026-12-13：换视图/换会话后带图高度重算
  }

  function currentRoom() {
    for (var i = 0; i < state.rooms.length; i += 1) {
      if (state.rooms[i].room_id === state.currentRoomId) { return state.rooms[i]; }
    }
    return null;
  }

  // 私聊线程 = 「对方 Bot」× 「我方角色」。切角色下拉时，聊天窗口就换到对应那一对。
  function currentThread() {
    return findPrivateThread(state.currentPeerId, state.privateSpeaker);
  }


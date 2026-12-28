  /* ── 我的角色（私聊模式下的管理面板）────────────────────── */

  function renderMyRoles() {
    var box = $("my-roles");
    var roles = allMyRoles();
    // 2026-12-20：只有一个角色时永远选中它；当前选中失效也回退第一个（不空着）
    if (roles.length && !roles.some(function (m) { return m.member_id === state.privateSpeaker; })) {
      state.privateSpeaker = roles[0].member_id;
    }
    box.innerHTML = "";
    $("my-role-count").textContent = roles.length + " 个";
    if (!roles.length) {
      var empty = document.createElement("li");
      empty.className = "muted";
      empty.textContent = "还没有我的角色，在上面新建一个。";
      box.appendChild(empty);
    }
    roles.forEach(function (member, index) {
      box.appendChild(myRoleRow(member, index, roles));
    });
    // 2026-12-12 傀儡Bot 步骤1：添加行拆两半 —— 左「新建」自建角色，右「添加」从麦麦Bot 剪切过来
    buildAddRow("my-role-new-row", "create", "user_role", function (args) {
      myRoleAction("add_my_role", args);
    }, "新建");
    buildAddBotRow();
    updateProactiveEntryBtn();
    updateSuggestButtons();   // 2026-12-12：当前角色是傀儡Bot ⇒ 显示「替我想」壳
  }

  // 2026-12-12 傀儡Bot：「替我想」按钮显隐 —— 只看当前选中的「我的角色」是不是傀儡Bot
  //（bot_id 非空）。后端逻辑这一轮不做，按钮点了先什么都不干（纯前端壳）。
  function updateSuggestButtons() {
    // 文案随当前聊天流的 suggest 状态走；显隐/禁用统一交给 syncSuggestExclusive()
    ["suggest-beat", "suggest-private"].forEach(function (id) {
      var btn = $(id);
      if (btn) { btn.textContent = suggestPhase() === "ready" ? "重新想" : "替我想"; }
    });
    syncSuggestExclusive();
  }

  // ════════════════════════════════════════════════════════════════════════
  // 2026-12-12 傀儡Bot「替我想」骨架（业务逻辑交给后续 AI 填写）
  // ────────────────────────────────────────────────────────────────────────
  // 需求三条（本骨架已把「状态流转 + UI 联动」全部接好）：
  //   ① 点击 ⇒ 跟「发送消息」一样带出「停止本轮」、冻住操作区（含「替我想」自己）；
  //      此时的「停止本轮」语义 = 停止这次「替我想」（停的是傀儡Bot，不是当前聊天的麦麦Bot）。
  //   ② 思考结束 ⇒ 回复全量覆盖进输入框，「发送消息」可点（不灰禁）。
  //   ③ 思考结束 ⇒ 按钮文案变「重新想」，直到点「发送消息」才变回「替我想」；仅限当前聊天流。
  //
  // ★★★ 后续 AI 只需填 1 个函数：callPuppetThink()（见下方 TODO）——
  //     把「让傀儡 Bot 生成一句台词」真正接上后端；返回 Promise<string> 即可。
  //     其余状态机/UI 联动已写好，不用改。
  // ════════════════════════════════════════════════════════════════════════

  // 当前聊天流的 suggest key（房间 / 私聊对）——与草稿 key 同口径，互不串台
  function suggestKey() {
    if (suggestIsPrivate()) {
      return "private:" + String(state.currentPeerId || "") + "::" + String(state.privateSpeaker || "");
    }
    // 群聊：按台词行（.script-row）隔离——每行一条聊天流
    var ar = state.activeSuggestRow;
    if (ar && String(ar.roomId) === String(state.currentRoomId || "")) {
      return "row:" + String(ar.roomId) + "::" + String(ar.index);
    }
    return "room:" + String(state.currentRoomId || "");
  }
  function suggestSlot() {
    var key = suggestKey();
    if (!state.suggestState[key]) {
      state.suggestState[key] = { phase: "idle", token: 0, timer: null };
    }
    return state.suggestState[key];
  }
  function suggestPhase() { return suggestSlot().phase; }
  // 当前流是否处于「替我想进行中」——供停止按钮/冻结判据复用
  function suggestThinking() { return suggestPhase() === "thinking"; }
  // 2026-12-13 实机修复：当前是否处于「私聊上下文」。
  // ⚠️ 不能只看 state.currentView === "private" —— 实机中用户点左侧私聊对象
  //    进入私聊后 currentView 可能仍是 "stage"（初始态），只是 currentPeerId 有值。
  //    suggestKey()/suggestInput() 一直用这个宽松口径，虚拟轮也必须一致，
  //    否则 thinking 的虚拟轮写进 state.turn（群聊）⇒ 私聊界面毫无反应。
  function suggestIsPrivate() {
    // 唯一权威判据：DOM 实际可见性。与主 IIFE 内的 unread 判据（:3590）同口径。
    // 绝不能掺 currentView/currentPeerId —— 群聊视图下 currentPeerId 仍有值，
    // 会误判成私聊，让 thinking 虚拟轮写错窗口（2026-12-13 实机双向窜台已复现）。
    // ⚠️ 不能调 isPrivateView()——它定义在另一个 IIFE（:13953），此处拿不到。
    return !!( $("private-view") && !$("private-view").hidden );
  }

  // 当前房间的群聊 suggest 虚拟轮（按房间存，供显示/计时/判据认领）。
  function groupSuggestTurnHere() {
    return state.suggestGroupTurns[suggestKey()] || null;
  }

  // 2026-12-14 用户定案：等待中按「消息窗口形态」分两种——
  //   ① 标签式（群聊多 .script-row，每条消息各有自己的「替我想」）⇒ 同一房间同时只显示
  //      一个等待徽章，挂在 state.activeSuggestRow 指向的那一行（F-44：原注释承诺每行一个，
  //      与实现不符；多对并发靠房间隔离与 suggestKey 认领，不靠多行徽章）；
  //   ② 输入框式（私聊 / 群聊单角色，全程只有一个傀儡 Bot）⇒ 不另造徽章，
  //      与「发送消息」共用顶部状态条（私聊 #private-turnstate / 群聊 #turnstate）。
  function suggestIsTagStyle() {
    if (suggestIsPrivate()) { return false; }
    var composer = $("composer");
    return !!composer && !composer.classList.contains("is-single-role");
  }

  // ── 标签式专属：行内「等待中」徽章的 turn / host ─────────────────
  function suggestWaitTurnHere() {
    if (!suggestIsTagStyle()) { return null; }
    var t = groupSuggestTurnHere();
    return (t && t.suggest) ? t : null;
  }
  function suggestWaitSeconds(turn) {
    return ((Date.now() - turn.started_at) * state.speed / 1000).toFixed(1) + "s";
  }
  function removeSuggestWaitBadges() {
    var old = document.querySelectorAll(".suggest-wait");
    for (var i = 0; i < old.length; i += 1) { old[i].remove(); }
  }
  function suggestWaitHost() {
    // 2026-12-14：输入框式不再有专属徽章 —— host 一律返回 null。
    if (!suggestIsTagStyle()) { return null; }
    var composer = $("composer");
    if (!composer || composer.classList.contains("is-single-role")) { return null; }
    // 标签式（多角色）：挂在活动 .script-row 自己的按钮行里。
    var ar = state.activeSuggestRow;
    if (ar && String(ar.roomId) === String(state.currentRoomId || "")) {
      var rowEl = document.querySelector(
        '#script-rows .script-row[data-suggest-index="' + ar.index + '"]');
      var actions = rowEl && rowEl.querySelector(".script-row-actions");
      if (actions) { return actions; }
    }
    return null;
  }
  function renderSuggestWaitBadge() {
    removeSuggestWaitBadges();
    var turn = suggestWaitTurnHere();
    var host = suggestWaitHost();
    if (!turn || !host) { return; }
    var badge = document.createElement("span");
    badge.className = "suggest-wait";
    badge.dataset.suggestWait = "1";
    badge.textContent = "等待中 " + suggestWaitSeconds(turn);
    host.insertBefore(badge, host.firstChild);
  }
  function updateSuggestWaitBadge() {
    var turn = suggestWaitTurnHere();
    var badge = document.querySelector(".suggest-wait");
    if (!turn) { if (badge) { badge.remove(); } return; }
    if (!badge) { renderSuggestWaitBadge(); return; }
    badge.textContent = "等待中 " + suggestWaitSeconds(turn);
  }

  // ── 替我想：复用「发送消息」的 turn 机制 ────────────────────────
  // thinking 时写入一个「仅前端」的虚拟轮到 state.turn / ps.turn —— 于是
  // 「已等待」提示、计时器、停止本轮、底栏 exclusive、冻结全部走发送消息
  // 现成那一套，不再另造状态条/计时器。suggest:true 让 stopTurn/stopPrivateTurn
  // 分流到 stopSuggest（绝不惊动后端接话）。
  function suggestBeginTurn(expectedKey) {
    // ★ F-14 补强：把「这一轮属于哪个 suggest key」写进虚拟轮，
    //   收尾时按 key 认领，不能靠遍历找到「第一条」suggest 轮。
    var key = String(expectedKey || suggestKey());
    if (suggestIsPrivate()) {
      var ps = currentPrivatePair();
      ps.turn = {
        peer_member_id: state.currentPeerId,
        my_member_id: state.privateSpeaker,
        started_at: Date.now(),
        suggest: true,
        suggestKey: key
      };
      // 私聊（输入框式）：复用发送消息那套顶部 private-turnstate。
      renderPrivateTurnState();
      syncPrivateWaitingMarks();   // 2026-12-15：「回复中」立刻挂到我方傀儡 Bot 行
      startPrivateElapsedTimer();
      syncStopPrivateTurnButton();
    } else if (suggestIsTagStyle()) {
      // 标签式：按行存虚拟轮，等待中画在每条消息自己的按钮行里。
      var _key = key;
      state.suggestGroupTurns[_key] = {
        room_id: state.currentRoomId,
        turn_id: "__suggest__",
        started_at: Date.now(),
        suggest: true,
        suggestKey: key
      };
      renderSuggestWaitBadge();
      if (state.elapsedTimer) { clearInterval(state.elapsedTimer); }
      state.elapsedTimer = setInterval(updateElapsed, 250);
      syncStopTurnButton();
    } else {
      // 群聊输入框式（单角色）：只有一个傀儡 Bot，与发送消息共用顶部 turnstate。
      // 直接写 state.turn，让已等待/计时/停止本轮/冻结全部走发送消息现成那套。
      state.turn = {
        room_id: state.currentRoomId,
        turn_id: "__suggest__",
        started_at: Date.now(),
        suggest: true,
        suggestKey: key
      };
      renderTurnState();
      if (state.elapsedTimer) { clearInterval(state.elapsedTimer); }
      state.elapsedTimer = setInterval(updateElapsed, 250);
      syncStopTurnButton();
    }
    updateSubmitButtons();
  }
  function suggestEndTurn(expectedKey) {
    var key = String(expectedKey || suggestKey());
    if (suggestIsPrivate()) {
      // ★ F-14 补强：按 startKey 精确认领，不能「找到第一条 suggest 就清」——
      //   两对私聊同时「替我想」时，旧补法会把先发起那对清掉、留下刚收尾的。
      var ps = null;
      var _keys = Object.keys(state.privateTurns);
      for (var _ki = 0; _ki < _keys.length; _ki += 1) {
        var _cand = state.privateTurns[_keys[_ki]];
        if (!_cand || !_cand.turn || !_cand.turn.suggest) { continue; }
        if (String(_cand.turn.suggestKey || "") === key) { ps = _cand; break; }
      }
      if (!ps && !expectedKey) { ps = currentPrivatePair(); }   // 旧状态兼容
      if (ps && ps.turn && ps.turn.suggest) {
        ps.turn = null;
        if (!anyPrivateTurnRunning()) { stopPrivateElapsedTimer(); }
      }
      renderSuggestWaitBadge();
      renderPrivateTurnState();
      syncPrivateWaitingMarks();   // 2026-12-15：替我想收尾立刻摘掉「回复中」
      syncStopPrivateTurnButton();
    } else if (suggestIsTagStyle()) {
      delete state.suggestGroupTurns[key];
      // 仅当没有任何房间的 suggest 轮、也没有真实接话轮时才停计时器
      //（别的房间还在想 ⇒ 计时器要继续给它跳秒）。
      var _anySuggest = Object.keys(state.suggestGroupTurns).length > 0;
      if (!_anySuggest && !state.turn && state.elapsedTimer) {
        clearInterval(state.elapsedTimer); state.elapsedTimer = null;
      }
      renderSuggestWaitBadge();
      renderTurnState();
      syncStopTurnButton();
    } else {
      // 群聊输入框式：只清「这一 key」的虚拟轮，别把另一轮 suggest 顺手干掉。
      if (state.turn && state.turn.suggest
          && (!expectedKey || String(state.turn.suggestKey || "") === key)) {
        state.turn = null;
        if (state.elapsedTimer) { clearInterval(state.elapsedTimer); state.elapsedTimer = null; }
      }
      renderSuggestWaitBadge();
      renderTurnState();
      syncStopTurnButton();
    }
    updateSubmitButtons();
  }

  // 2026-12-13：底栏「替我想」与「发送消息」用**同一份判据** —— 本轮是否在等
  //   （turn 存在 ⇒ 停止本轮可见 ⇒ 底栏其余按钮全收走，跟发送消息一模一样）。
  //   不再另用 suggest 状态机的 thinking/busy 去判断「互相隐藏」——那是重复轮子，
  //   也是按钮时隐时现的根源。thinking 时已写入虚拟轮 ⇒ 这里的 waiting 自动为真。
  //   标签式（行内 .script-suggest）是另一形态，保持常显置灰，见下方。
  function syncSuggestExclusive() {
    var thinking = suggestThinking();
    // 2026-12-13 隔离修复：群聊/私聊两个按钮各自算判据，绝不互相影响。
    // 私聊按钮：当前私聊这一对是否在等 + 该私聊角色是否傀儡。
    var privWaiting = !!currentPrivatePair().turn;
    var privRole = null;
    (state.myRoles || []).some(function (m) {
      if (String(m.member_id || "") === String(state.privateSpeaker || "")) { privRole = m; return true; }
      return false;
    });
    privRole = privRole || memberById(state.privateSpeaker) || {};
    var privIsPuppet = !!(privRole.puppet || privRole.bot_id);
    // 群聊按钮：当前房间是否在等 + 房间我的角色里是否有傀儡。
    // 替我想不收底栏按钮、不冻结任何窗口 ⇒ grpWaiting 只认真实接话轮
    var grpWaiting = turnBelongsHere(state.turn) || !!(state.currentRoomId && state.roomTurns[state.currentRoomId]);
    var grpIsPuppet = false;
    for (var _gi = 0; _gi < myRoleMembers(currentRoom()).length; _gi += 1) {
      var _gm = myRoleMembers(currentRoom())[_gi];
      if (_gm && (_gm.puppet || _gm.bot_id)) { grpIsPuppet = true; break; }
    }
    var beat = $("suggest-beat");
    // 标签式（多角色）每行已有自己的「替我想」⇒ 底部那个永远不出现。
    // 只有单角色输入框式才需要底部按钮。
    // ★ 2026-12-28：群聊底栏是不是标签式，按「当前房间的我的角色数」算，
    //   不读 #composer.is-single-role —— 那个 class 在私聊视图期间会被 applyUiState 清掉，
    //   导致切一次私/群聊拨片就把群聊底栏的「替我想」藏掉、输入内容才恢复。
    var tagStyle = myRoleMembers(currentRoom()).length >= 2;
    if (beat) {
      beat.hidden = tagStyle || grpWaiting || !grpIsPuppet;
      beat.disabled = !simpleSuggestHasRef("group");
    }
    var priv = $("suggest-private");
    if (priv) {
      priv.hidden = privWaiting || !privIsPuppet;
      priv.disabled = !simpleSuggestHasRef("private");
    }
    // 2026-12-20：傀儡 Bot「替我想」同样禁止「无米之炊」（无正常幕且输入框无参考内容）
    Array.prototype.forEach.call(document.querySelectorAll(".script-suggest"), function (b) {
      var rowEl = b.closest(".script-row");
      var idx = rowEl ? parseInt(rowEl.dataset.suggestIndex, 10) : -1;
      b.disabled = thinking || !simpleSuggestHasRef("group", idx);
    });
    // 2026-12-20：纯我的角色「精简版替我想」——SFW / NSFW 两套按钮。
    // 必须先有至少一个正常幕（置灰幕不算）才允许起草/润色。
    // 2026-12-20：纯我的角色「精简版替我想」——必须先有正常幕 + 输入框有参考内容。
    // 按钮始终显示（不满足条件时禁用置灰），只有角色类型不符/在途轮/标签式才隐藏。
    var grpPure = myRoleMembers(currentRoom()).some(isPureMyRole);
    var privPure = isPureMyRole(privRole);
    var grpHide = tagStyle || grpWaiting || !grpPure;
    var privHide = privWaiting || !privPure;
    var grpRef = simpleSuggestHasRef("group");
    var privRef = simpleSuggestHasRef("private");
    (function () {
      var b = $("suggest-simple");
      if (b) {
        if (b.dataset.busy === "1") { b.hidden = false; b.disabled = true; return; }
        b.hidden = grpHide; b.disabled = !grpRef;
      }
    })();
    (function () {
      var b = $("suggest-private-simple");
      if (b) {
        if (b.dataset.busy === "1") { b.hidden = false; b.disabled = true; return; }
        b.hidden = privHide; b.disabled = !privRef;
      }
    })();
    Array.prototype.forEach.call(document.querySelectorAll(".script-simple-suggest"), function (b) {
      if (b.dataset.busy === "1") { b.disabled = true; return; }
      var rowEl = b.closest(".script-row");
      var idx = rowEl ? parseInt(rowEl.dataset.suggestIndex, 10) : -1;
      var row = state.scriptRows[idx] || {};
      var m = memberById(row.member_id) || {};
      var ref = simpleSuggestHasRef("group", idx);
      b.hidden = !isPureMyRole(m);
      b.disabled = !ref;
      b.dataset.gate = ref ? "1" : "0";
    });
    // 行内按钮状态（文案/禁用/放弃想↔删除）已由 syncSuggestUi 按活动行精确管理，
    // 这里不再统一刷——否则会把别的行也禁用/显示放弃想（2026-12-13 修复）。
  }

  // 当前流的输入框（思考结束把回复全量覆盖进去）
  function suggestInput() {
    if (suggestIsPrivate()) { return $("private-text"); }
    // 群聊行级：回填到发起那一行的 .script-text
    var ar = state.activeSuggestRow;
    if (ar && String(ar.roomId) === String(state.currentRoomId || "")) {
      var el = document.querySelector(
        '#script-rows .script-row[data-suggest-index="' + ar.index + '"] .script-text');
      if (el) { return el; }
    }
    return $("group-simple-text") || null;
  }

  // 2026-12-28：标签式消息窗口里，其他标签已经写好的台词草稿（每个标签=一个角色的消息）。
  // 「替我想」时一并交给模型，并明确标成「角色名：内容」——是别人说的话，
  // 不是当前角色自己的想法草稿（后端会分开标注，避免把第一人称认错人）。
  function collectOtherRowDrafts(rowIndex) {
    var out = [];
    if (!suggestIsTagStyle()) { return out; }
    var rows = state.scriptRows || [];
    rows.forEach(function (row, i) {
      if (!row) { return; }
      if (typeof rowIndex === "number" && i === rowIndex) { return; }
      var text = String(row.text == null ? "" : row.text).replace(/\s+/g, " ").trim();
      if (!text) { return; }
      var m = (typeof memberById === "function" ? memberById(row.member_id) : null) || {};
      var who = String(row.speaker || m.display_name || m.bot_name || row.member_id || "").trim();
      if (!who) { who = "其他角色"; }
      if (text.length > 300) { text = text.slice(0, 300) + "…"; }
      out.push(who + "：" + text);
    });
    return out;
  }

  // 三个「替我想」按钮（台词行 + 群聊底栏 + 私聊底栏）
  function suggestButtons() {
    var out = [];
    var a = $("suggest-beat"); if (a) { out.push(a); }
    var b = $("suggest-private"); if (b) { out.push(b); }
    var rows = document.querySelectorAll(".script-suggest");
    for (var i = 0; i < rows.length; i += 1) { out.push(rows[i]); }
    return out;
  }

  // 2026-12-15 需求文档 4.6：点「替我想 / 重新想」时清空**目标区域**已贴的图片，
  //   避免「旧图 + 新生成图」混进同一次回复：
  //   · 输入框式（私聊 / 群聊单角色）→ 该输入框对应的待发附件；
  //   · 标签式（群聊多角色）→ 只清当前这条消息标签的图片，绝不误删别的标签。
  function clearSuggestTargetImages(privateMode, tagStyle, targetRow) {
    function dropRefs(arr) {
      (arr || []).forEach(function (it) {
        if (it && it.upload_id) { state.localUploads[it.upload_id] = ""; }
      });
    }
    if (privateMode) {
      if ((state.privateAttach || []).length) {
        dropRefs(state.privateAttach);
        state.privateAttach = [];
        renderAttachStrip();
      }
    } else if (tagStyle) {
      if (targetRow && (targetRow.images || []).length) {
        dropRefs(targetRow.images);
        targetRow.images = [];
        renderScriptRows();
      }
    } else if ((state.groupSimpleAttach || []).length) {
      dropRefs(state.groupSimpleAttach);
      state.groupSimpleAttach = [];
      renderAttachStrip("group");
    }
    updateSubmitButtons();
  }

  // ── 点击「替我想」/「再想想」的入口 ──────────────────────────────
  async function suggestThink(ctx) {
    ctx = ctx || {};
    // 2026-12-20：傀儡 Bot 也不做「无米之炊」——没有正常幕且输入框没参考内容就不发起
    var refScope0 = suggestIsPrivate() ? "private" : "group";
    if (!simpleSuggestHasRef(refScope0, ctx.rowIndex)) {
      showError("既没有正常幕，输入框也没有参考内容，替我想无从下手。");
      return;
    }
    // ★ 2026-12-13 窜台根因：群聊视图下 currentPeerId 仍残留着上一次私聊对象。
    //   这里一次性定死 scope，后续所有 payload 只认它；绝不按 peerId 反推私聊。
    var privateMode = suggestIsPrivate();
    // 群聊行按钮：先认领本行 ⇒ suggestKey/suggestSlot 都按这一行走
    if (!privateMode && ctx.rowIndex !== undefined && ctx.memberId !== undefined) {
      state.activeSuggestRow = {
        roomId: state.currentRoomId, index: ctx.rowIndex, memberId: ctx.memberId
      };
    }
    var slot = suggestSlot();
    var startKey = suggestKey();
    slot.suggestKey = startKey;   // F-14：停止按钮按发起 key 认领，不随当前会话漂移
    // 2026-12-15：群聊傀儡图片开关落地 —— 先把「当前形态 / 我的角色 / 目标行」定死，
    //   后续（含图片回来后挂附件）只认这几个快照，切视图不串台。
    var tagStyle = !privateMode && suggestIsTagStyle();
    var currentRoomObj = privateMode ? null : currentRoom();
    var singleGroupRole = (!privateMode && !tagStyle && currentRoomObj)
      ? (myRoleMembers(currentRoomObj)[0] || null) : null;
    var myRoleId = privateMode
      ? String(state.privateSpeaker || "")
      : (tagStyle
          ? String((state.activeSuggestRow || {}).memberId || "")
          : String((singleGroupRole || {}).member_id || ""));
    var myRoleMember = memberById(myRoleId) || {};
    var myRoleBotId = String(myRoleMember.bot_id || "");
    // 2026-12-15 需求文档 3.1/3.6/6.4/6.5：
    //   · 私聊按「傀儡 × 当前对话的正常 Bot」；
    //   · 群聊按「房间 × 傀儡群员」（群员级）。
    var wantScope = privateMode
      ? puppetImageScopePrivate(state.currentPeerId, myRoleId)
      : puppetImageScopeRoom(state.currentRoomId, myRoleId);
    var wantImage = !!myRoleId && !!myRoleBotId
      && mediaStateOf(mediaPref(wantScope, myRoleBotId).image_on) === 1;
    var targetRow = (tagStyle && state.activeSuggestRow
      && String(state.activeSuggestRow.roomId) === String(state.currentRoomId || ""))
      ? state.scriptRows[state.activeSuggestRow.index] : null;
    // 2026-12-28：标签式里把其他标签已写好的台词也带给「替我想」（标成「角色名：内容」）。
    var otherLines = tagStyle ? collectOtherRowDrafts(ctx.rowIndex) : [];
    // 2026-12-15 需求文档 4.6：点「替我想 / 重新想」先清空目标区域已贴的图片
    //   （输入框式清输入框附件；标签式只清当前这一行，不动别的消息标签）。
    clearSuggestTargetImages(privateMode, tagStyle, targetRow);
    // ready 态再点 = 「再想想」⇒ 重新生成一次（同一条流、覆盖旧结果）
    var token = ++slot.token;
    slot.phase = "thinking";
    suggestBeginTurn(startKey);  // 复用「发送消息」的等待机制（含已等待/计时/停止本轮/冻结）
    syncSuggestUi();      // 带出「停止本轮」+ 冻操作区（含替我想自己）
    updateSubmitButtons();
    try {
      var box0 = suggestInput();
      var reply = await callPuppetThink({
        key: startKey,
        scope: privateMode ? "private" : "room",
        roomId: privateMode ? "" : String(state.currentRoomId || ""),
        peerId: privateMode ? String(state.currentPeerId || "") : "",
        myRoleId: myRoleId,
        intent: box0 ? String(box0.value || "") : "",
        segmentId: "",
        slot: slot,
        wantImage: wantImage,
        otherLines: otherLines,
        // 图生成回来后挂到当前形态的待发位置：
        //   私聊 → 私聊输入框附件；群聊标签式 → 发起那一行（targetRow）；
        //   群聊单角色 → 群聊输入框附件（state.groupSimpleAttach）。
        //   附件按聊天流隔离：等待期间切了会话/角色/行 ⇒ 不挂到别的流上。
        onImage: function (b64) {
          if (token !== slot.token || suggestKey() !== startKey) { return Promise.resolve(); }
          if (privateMode) { return attachGeneratedImage(b64); }
          if (tagStyle) { return attachGeneratedImageToRow(b64, targetRow); }
          return attachGeneratedImage(b64, "group");
        },
        cancelled: function () { return token !== slot.token; }
      });
      if (token !== slot.token) { return; }   // 已被「停止替我想」取消 ⇒ 丢弃这次结果
      slot.phase = "ready";
      var text = String(reply || "");
      // ★ F-15：文本回填必须像图片回调一样认 startKey。切到别的会话后，
      //   绝不能把 A 的台词写进 B 的输入框（oninput 会污染 B 的草稿）。
      var stillHere = suggestKey() === startKey;
      if (stillHere) {
        var box = suggestInput();
        if (box) {
          box.value = text;
          // ★ 必须触发 input：台词行的 row.text / 私聊草稿都挂在 oninput 上。
          //   只改 DOM value 会让「双击大文本框」仍显示旧台词（2026-12-13 实机复现）。
          if (typeof Event === "function") { box.dispatchEvent(new Event("input", { bubbles: true })); }
          else if (box.oninput) { box.oninput(); }
        }
        // 若用户已经开着「双击大文本框」，同一个业务语义的输入框也同步回填。
        var arRow = tagStyle ? targetRow : null;
        if (state.lineEditorArea && arRow && state.lineEditorArea.__suggestRow === arRow) {
          state.lineEditorArea.value = text;
        }
      } else if (privateMode) {
        // 发起那一对的会话已经切走：把台词回填到**它自己的草稿**，A 的回复
        // 既不污染 B，也不会丢——切回 A 时 loadPrivateDraft 会原样取回。
        var _pk = String(startKey || "").slice("private:".length);
        if (_pk) {
          var _d = state.privateDraftsByPair[_pk] || { attach: [] };
          state.privateDraftsByPair[_pk] = {
            text: text,
            attach: (_d.attach || []).slice()
          };
        }
      } else {
        // ★ F-15 补强：群聊切房间也不能把台词丢掉。按 startKey 定位**发起那间房**
        //   的草稿桶（输入框式改 simpleText；标签式改对应行的 text）。
        var _gk = String(startKey || "");
        var _rid = "";
        var _idx = -1;
        if (_gk.indexOf("room:") === 0) {
          _rid = _gk.slice("room:".length);
        } else if (_gk.indexOf("row:") === 0) {
          var _rest = _gk.slice("row:".length);
          var _sep = _rest.lastIndexOf("::");
          if (_sep > 0) {
            _rid = _rest.slice(0, _sep);
            _idx = parseInt(_rest.slice(_sep + 2), 10);
          }
        }
        if (_rid) {
          var _gd = state.scriptDraftsByRoom[_rid] || {
            rows: [], simpleText: "", simpleAttach: []
          };
          if (_idx >= 0) {
            while (_gd.rows.length <= _idx) {
              _gd.rows.push({ member_id: "", speaker: "", text: "", images: [] });
            }
            _gd.rows[_idx].text = text;
          } else {
            _gd.simpleText = text;
          }
          state.scriptDraftsByRoom[_rid] = _gd;
        }
      }
      clearSuggestError();
    } catch (err) {
      if (token !== slot.token) { return; }
      slot.phase = "idle";
      showSuggestError("替我想失败：" + (err && err.message ? err.message : err));
    } finally {
      // 只有本次没被取消才收尾 UI（取消路径里已自己收尾）
      if (token === slot.token) { suggestEndTurn(startKey); syncSuggestUi(); updateSubmitButtons(); }
    }
  }

  // ── 停止「替我想」（thinking 态复用「停止本轮」按钮的语义）──────
  function stopSuggest() {
    var slot = suggestSlot();
    slot.token += 1;                 // 作废在途生成（前端第一道）
    var rid = String(slot.requestId || "");
    slot.requestId = "";
    if (rid) {
      // 后端第二道：真掐在途任务（失败也不挡前端复位）——上游已发出的 token 可能仍会烧。
      try {
        var _cancelResult = enqueueAction("puppet_think_cancel", { request_id: rid });
        if (_cancelResult && typeof _cancelResult.catch === "function") {
          _cancelResult.catch(function (error) {
            // ★ F-17：失败不再静默——前端已停，但后端任务可能还在烧。
            showError("停止替我想失败，后端任务可能仍在运行：" +
              (error && error.message ? error.message : String(error || "未知错误")));
          });
        } else if (_cancelResult === false) {
          showError("停止替我想失败：桥不可用，后端任务可能仍在运行。");
        }
      } catch (e) {
        showError("停止替我想失败：" + (e && e.message ? e.message : String(e || "未知错误")));
      }
    }
    if (slot.timer) { clearTimeout(slot.timer); slot.timer = null; }
    suggestEndTurn(slot.suggestKey || suggestKey());
    slot.phase = "idle";
    syncSuggestUi();
    updateSubmitButtons();
  }

  // ── 点「发送消息」成功后调用：ready ⇒ idle，文案变回「替我想」───
  //   只在当前这一条流上复位，别的聊天流的「再想想」不受影响。
  function markSuggestSent() {
    var slot = suggestSlot();
    slot.token += 1;
    slot.phase = "idle";
    syncSuggestUi();
    updateSuggestButtons();
  }

  // ── UI 联动：按钮文案 / 冻结态 / 停止本轮按钮 ───────────────────
  function syncSuggestUi() {
    var phase = suggestPhase();
    var thinking = phase === "thinking";
    var label = phase === "ready" ? "重新想" : "替我想";
    // 底栏两个按钮（输入框式/私聊）
    ["suggest-beat", "suggest-private"].forEach(function (id) {
      var b = $(id); if (b) { b.textContent = label; }
    });
    // 行内按钮：只刷当前活动行；其它行保持各自的替我想/禁用态
    var ar = state.activeSuggestRow;
    Array.prototype.forEach.call(document.querySelectorAll(".script-suggest"), function (b) {
      var rowEl = b.closest(".script-row");
      var isActive = ar && rowEl && String(ar.roomId) === String(state.currentRoomId || "")
        && rowEl.dataset.suggestIndex === String(ar.index);
      var rowIdx = rowEl ? parseInt(rowEl.dataset.suggestIndex, 10) : -1;
      var gate = simpleSuggestHasRef("group", rowIdx);
      if (isActive) {
        b.textContent = label;
        b.disabled = thinking || !gate;
      } else {
        b.textContent = "替我想";
        b.disabled = !gate;
      }
    });
    // 行内「放弃想」/「删除」：只活动行在 thinking 时互换
    Array.prototype.forEach.call(document.querySelectorAll(".script-row"), function (rowEl) {
      var isActive = ar && String(ar.roomId) === String(state.currentRoomId || "")
        && rowEl.dataset.suggestIndex === String(ar.index);
      var locked = !!(isActive && thinking);
      rowEl.classList.toggle("is-suggest-locked", locked);
      var text = rowEl.querySelector(".script-text");
      var select = rowEl.querySelector("select.script-speaker");
      if (locked) {
        if (text) { text.dataset.suggestLocked = "1"; text.readOnly = true; }
        if (select) { select.dataset.suggestLocked = "1"; select.disabled = true; }
      } else {
        if (text && text.dataset.suggestLocked === "1") {
          text.readOnly = false; delete text.dataset.suggestLocked;
        }
        if (select && select.dataset.suggestLocked === "1") {
          select.disabled = false; delete select.dataset.suggestLocked;
        }
      }
      var giveUp = rowEl.querySelector(".script-give-up");
      var del = rowEl.querySelector(".script-row-delete");
      if (giveUp) { giveUp.hidden = !(isActive && thinking); }
      if (del) { del.hidden = locked; }
    });
    syncSuggestExclusive();
    // 等待条跟着行按钮状态一起刷新；它只在当前消息标签内部。
    renderSuggestWaitBadge();
    // 「停止本轮」按钮：thinking 态也要显示（语义=停止替我想）
    syncStopTurnButton();
    syncStopPrivateTurnButton();
    syncFreezeUi();
  }

  function showSuggestError(msg) {
    // 复用各窗口已有的错误条；后续 AI 可细化
    try { showPrivateError(msg); } catch (e) { /* 群聊侧暂无独立错误条，先忽略 */ }
  }
  function clearSuggestError() {
    try { clearPrivateError(); } catch (e) { /* 同上 */ }
  }

  // ★ 替我想：发起任务 → 轮询状态 → 拿到台词（唯一接后端的函数）。
  // 返回 Promise<string>；只负责“生成文本”，不碰 UI。
  // 契约：ctx.slot 用来存 request_id 供「停止」取消；ctx.cancelled() 返回是否被取消。
  async function callPuppetThink(ctx) {
    // ★ 绝不用 peerId 反推私聊：群聊视图里 currentPeerId 是私聊残留。
    //   scope 由 suggestThink 在点击当下按 DOM 视图判定并显式传下来。
    var privateMode = String(ctx.scope || "") === "private";
    var payload = {
      scope: privateMode ? "private" : "room",
      room_id: privateMode ? "" : String(ctx.roomId || ""),
      peer_member_id: privateMode ? String(ctx.peerId || "") : "",
      my_member_id: String(ctx.myRoleId || ""),
      intent: String(ctx.intent || ""),
      segment_id: String(ctx.segmentId || ""),
      // 2026-12-14：傀儡「我的角色」图片开关快照（与麦麦Bot面板的开关彻底独立）。
      want_image: !!ctx.wantImage,
      // 2026-12-28：标签式里其他标签已写好的台词（「角色名：内容」），后端按「别人的话」标注。
      other_lines: Array.isArray(ctx.otherLines) ? ctx.otherLines : []
    };
    var started = await enqueueAction("puppet_think", payload);
    if (!started || !started.ok) {
      throw new Error((started && started.error) || "发起想话失败");
    }
    var rid = String(started.request_id || "");
    if (!rid) { throw new Error("后端未返回任务编号"); }
    if (ctx.slot) { ctx.slot.requestId = rid; }

    var deadline = Date.now() + 180000;   // 3 分钟兜底（后端另有 300s 作废）
    while (true) {
      if (ctx.cancelled && ctx.cancelled()) { return ""; }
      if (Date.now() > deadline) { throw new Error("她这次想得有点久，还没想出来"); }
      var st = await enqueueAction("puppet_think_status", { request_id: rid });
      if (!st || !st.ok) { throw new Error((st && st.error) || "查询想话状态失败"); }
      if (st.status === "done") {
        // 2026-12-14：图片按分片引用回传（避开宿主 512KiB JSON 预算）；
        // 取消后后端不回 ref ⇒ 这里不会拿到图 ⇒ 停止想真的能刹住配图。
        var imgRef = String(st.image_ref || "");
        if (imgRef && typeof ctx.onImage === "function") {
          try {
            var uri;
            uri = await resolveMedia(imgRef, Number(st.image_chunks || 1));
            if (uri) { await ctx.onImage(uri); }
          } catch (e) { /* 图挂失败不影响台词回填 */ }
        }
        return String(st.text || "");
      }
      if (st.status === "failed" || st.status === "cancelled") {
        throw new Error(st.error || "她这次没想出来");
      }
      await new Promise(function (resolve) { setTimeout(resolve, 800); });
    }
  }

  // 2026-12-12 傀儡Bot 步骤1：右半「添加」下拉框 —— 列出当前可用的麦麦 Bot。
  // 本步骤只搭界面骨架，选中+点击的「剪切」后端逻辑留到后续步骤接。
  function buildAddBotRow() {
    var row = $("my-role-addbot-row");
    if (!row) { return; }
    // 2026-12-12 防抖：节点只建一次，重绘时复用 —— 照搬标签式 scriptDomByRoom 的做法。
    // 原来每次 renderMyRoles 都 row.innerHTML="" 重建 select，宿主的 .wx-select
    // 会把原生 select 重新包装一遍，视觉上就是下拉框「抖一下/闪一下」。
    var sel = $("my-role-addbot-select");
    // ⚠️ 用固定 id 取「添加」按钮：宿主把 select 包进 .wx-select 后，
    // row.querySelector("button") 可能先撞上包装层的 .wx-select-trigger。
    var btn = $("my-role-addbot-btn");
    // ⚠️ 宿主把 select 包进 .wx-select（sel.parentNode 是包装层、不是 row），
    // 所以必须用 contains 而不是 parentNode，否则每次都会误判成要重建 ⇒ 白防抖。
    var needBuild = !sel || !btn || !row.contains(sel) || !row.contains(btn);
    if (needBuild) {
      row.innerHTML = "";
      sel = document.createElement("select");
      sel.className = "mini-select";
      sel.id = "my-role-addbot-select";
      btn = document.createElement("button");
      btn.id = "my-role-addbot-btn";
      btn.type = "button";
      btn.className = "maibot-button";
      btn.textContent = "添加";
      // 2026-12-12 傀儡Bot：剪切后端已接，点一下把选中的麦麦 Bot 挪进「我的角色」窗口
      // 2026-12-24：恢复通用确认框，改身份前让用户确认一次（同「我的角色-删除」）
      btn.onclick = function () {
        var memberId = sel.value;
        if (!memberId) { showError("请选择一个麦麦 Bot"); return; }
        var opt = sel.options[sel.selectedIndex];
        var name = (opt && opt.textContent) || memberId;
        askConfirm(
          "把「" + name + "」添加到我的角色？",
          "她会从「麦麦Bot」移到「我的角色」成为傀儡Bot，之后由你替她发言。",
          function () { myRoleAction("convert_bot_to_puppet", { member_id: memberId }); },
          "",
          "确认添加"
        );
      };
      row.appendChild(sel);
      row.appendChild(btn);
    }

    function fill() {
      var prev = sel.value;
      var bots = (state.peers || []).filter(function (m) {
        if (!m || m.kind !== "bot") { return false; }
        // 2026-12-12 步骤2：已入群的 Bot 不列出（加了会串剧情时间，跟私聊侧同口径）
        if (peerInGroup(m.member_id)) { return false; }
        // 2026-12-12 傀儡Bot：已剪切进「我的角色」的 Bot 不再出现在候选里
        if (m.puppet) { return false; }
        var st = m.status;
        if (!st) { var mb = managedBotById(m.member_id); st = mb && mb.status; }
        return botAvailable(st);   // 非禁用
      });
      // 候选一个没变 ⇒ 一个 DOM 节点都不碰（连 option 都不重建），彻底不抖。
      // 签名含每项 id+显示名 + 当前选中值是否仍有效，避免剪切/改名后留旧选项。
      var sig = bots.map(function (m) {
        return m.member_id + "\u0001" + (m.display_name || m.bot_name || m.member_id);
      }).join("\u0002");
      var prevStillThere = bots.some(function (m) { return m.member_id === prev; });
      if (!needBuild && sel.__botSig === sig && (prevStillThere || (!bots.length && !prev))) {
        return;
      }
      sel.__botSig = sig;
      sel.innerHTML = "";
      if (!bots.length) {
        // 2026-12-15 用户改口径：没可用 Bot 时下拉里要显示「无可用Bot」，别再空着。
        // 选项本身禁用（点不中）+ 组件照旧整体禁用，不浪费用户一次点击。
        var none = document.createElement("option");
        none.value = "";
        none.textContent = "无可用Bot";
        none.disabled = true;
        sel.appendChild(none);
        sel.value = "";
        sel.disabled = true;
        btn.disabled = true;
      } else {
        sel.disabled = false;
        bots.forEach(function (m) {
          var o = document.createElement("option");
          o.value = m.member_id;
          o.textContent = m.display_name || m.bot_name || m.member_id;
          sel.appendChild(o);
        });
        if (prev) { sel.value = prev; }
        btn.disabled = false;
      }
      // option 变了 ⇒ 同步包装层 .wx-select 的 trigger 文字/禁用态（照搬标签式）
      if (typeof sync === "function") { sync(sel); }
    }
    fill();
    row.__fillBots = fill;
  }

  function myRoleRow(member, index, roles) {
    var li = document.createElement("li");
    li.setAttribute("data-member-id", member.member_id);
    // 2026-12-08：拖拽触发范围从整行缩到 div.member-text
    li.classList.add("draggable-row");
    // ⚠️ 点整行 = 选这个角色作为「当前操作的角色」（2026-11-30：跟私聊对象一样点谁选谁）
    var selected = member.member_id === state.privateSpeaker;
    if (selected) { li.className += " is-current"; }
    // 悬浮提示只对「点了真会切换」的行出现：已选中行没有切换动作，别再提示
    li.title = selected ? "" : "点一下选为私聊对象";
    li.onclick = function () {
      if (state.privateSpeaker === member.member_id) { return; }
      savePrivateDraft();      // 2026-12-08：先存「旧对方 × 旧角色」的草稿
      state.privateSpeaker = member.member_id;
      // 2026-12-12 用户拍板：两个窗口的选中行**互不联动**。
      //   切「我的角色」只改自己，绝不碰「麦麦Bot」的选中行（哪怕那侧选中第一行也不动）；
      //   反过来切「麦麦Bot」同理（switchPeer 里只有「角色失效」时的兜底，不跟随切换）。
      //   原来这里会 firstManagedPeer() 把对方抢到「最近聊过的 Bot」，已移除。
      loadPrivateDraft();      // 再取新角色这一对的草稿
      // 分隔符的日期跟「时光机」同口径（2026-12-01）：换角色 = 换一条私聊时间线
      ensureStoryOffset("private", true, true);
      refreshPrivateTimeConsistency();  // 2026-12-12：切角色后重算俩Bot剧情时间一致性
      renderMyRoles();
      renderPrivatePeers();
      renderPrivate();
      renderPrivateTurnState();
      updateSubmitButtons();
      // 2026-12-24：切角色 = 换一对私聊 ⇒ 拉这一对的时间线（分页最近一页）
      var loadPeer = state.currentPeerId;
      var loadRole = state.privateSpeaker;
      loadPrivateTimeline(loadPeer, loadRole, false, true).then(function () {
        if (state.currentPeerId === loadPeer && state.privateSpeaker === loadRole) {
          renderPrivate();
        }
      });
    };

    // 2026-12-21：所有「我的角色」头像单击都开详情弹窗（Bot / 傀儡Bot / 纯我的角色一致）。
    //   纯我的角色的换头像功能迁到弹窗「基本信息」页的头像上，角色行不再直接上传。
    var isPuppetAvatar = !!member.bot_id;
    var avatar = document.createElement(isPuppetAvatar ? "div" : "button");
    if (!isPuppetAvatar) { avatar.type = "button"; }
    avatar.className = isPuppetAvatar ? "avatar is-bot" : "avatar";
    // 头像以解析后的成员池为准（跟麦麦Bot 行同口径），别用 my_roles 里那份过期的
    var fullMember = memberById(member.member_id) || {};
    fillAvatar(avatar, fullMember.avatar || member.avatar, member.display_name.slice(0, 1));
    avatar.title = "点开看详情";
    avatar.onclick = function (event) {
      event.stopPropagation();
      openRoleDetail(member.member_id, member.display_name, member.bot_name || fullMember.bot_name);
    };
    li.appendChild(avatar);

    var text = document.createElement("div");
    text.className = "member-text";
    text.draggable = true;   // 2026-12-08：只有名字块能拖起整行
    if (state.editingName === member.member_id) {
      var nameInput = document.createElement("input");
      nameInput.className = "name-edit";
      nameInput.value = member.display_name;
      nameInput.onkeydown = function (event) {
        if (event.key === "Enter") { event.preventDefault(); saveMyRoleName(member.member_id, nameInput.value); }
        if (event.key === "Escape") { state.editingName = null; renderMyRoles(); }
      };
      nameInput.onblur = function () { saveMyRoleName(member.member_id, nameInput.value); };
      text.appendChild(nameInput);
      setTimeout(function () { nameInput.focus(); nameInput.select(); }, 0);
    } else {
      var name = document.createElement("div");
      name.className = "member-name is-editable";
      name.textContent = member.display_name;
      name.title = "双击改名";
      // 2026-11-30：单击留给「选中角色」，改名改双击（单击太容易误触）
      name.ondblclick = function (event) {
        event.stopPropagation();
        state.editingName = member.member_id; renderMyRoles();
      };
      text.appendChild(name);
      // 2026-12-12 傀儡Bot：Bot 本体 ⇒ 跟「麦麦Bot-角色行」一样带一行副标题，
      // 显示它自己的真实实例名（bot_name，如「麦麦一号」）。自建 user_role 不显示。
      if (member.bot_id) {
        var sub = document.createElement("div");
        sub.className = "member-sub";
        sub.textContent = member.bot_name || fullMember.bot_name || "";
        text.appendChild(sub);
      }
    }
    li.appendChild(text);

    // 2026-12-12 傀儡Bot 步骤2：右侧改成上下两层（对齐「麦麦Bot-角色行」）——
    //   上层状态标签、下层操作按钮。傀儡Bot（bot_id 非空）=「回到麦麦Bot」，普通角色=「删除」。
    var actionsStack = document.createElement("div");
    actionsStack.className = "member-actions-stack";

    var badgeRow = document.createElement("div");
    badgeRow.className = "role-status-badges";
    // 2026-12-12 用户拍板：状态标签只显示真实状态，别自造「我饰演」。
    // ★ 2026-12-12 补：傀儡 Bot 还在房间里时，「回到麦麦Bot」按钮会被下面的门控
    //   藏起来（先退群再解除的顺序保护）。这里显式显示「已入群」标签说明原因，
    //   免得用户以为按钮丢了/是 bug。不在房间时放隐形占位撑住高度、跟麦麦Bot行对齐。
    if (!!member.bot_id && memberInAnyRoom(member.member_id)) {
      var roomBadge = document.createElement("span");
      roomBadge.className = "role-status-badge";
      roomBadge.textContent = "已入群";
      roomBadge.title = "还在房间里，先在「房间」移出，才能点「回到麦麦Bot」";
      badgeRow.appendChild(roomBadge);
    } else {
      var placeholder = document.createElement("span");
      placeholder.className = "role-status-placeholder";
      badgeRow.appendChild(placeholder);
    }
    actionsStack.appendChild(badgeRow);

    var actions = document.createElement("div");
    actions.className = "member-actions";
    // 步骤1方案：从麦麦Bot 剪切过来时把原 bot_id 填进来 ⇒ bot_id 非空即傀儡Bot
    var isPuppet = !!member.bot_id;
    if (isPuppet) {
      // 2026-12-14 傀儡Bot「图片」开关（重做）——语义与「麦麦Bot」面板彻底分开：
      //   · 这里 = 这只傀儡Bot「替我想」生成的台词是否总是带出一张图（我方发言配图）；
      //   · 麦麦Bot面板 = 对方Bot回复我时带不带图（对方回复配图）。
      //   ★ 2026-12-15 按需求文档 3.1/3.6：作用域 = 这只傀儡 Bot × 当前对话的正常 Bot
      //     （有向配对）⇒ scope 必须带当前 peer；只带 member 会让「对尔尔开的图」
      //     串到「对爸爸」的窗口（文档明令禁止）。
      var selfImgScope = puppetImageScopePrivate(state.currentPeerId, member.member_id);
      var selfImgBotId = String(member.bot_id || "");
      if (selfImgBotId && state.currentPeerId) {
        var selfImgTip = (member.display_name || "这只傀儡Bot") + "：替我想时带出图片";
        var selfImgBtn = mediaPrefButton(selfImgScope, selfImgBotId, "图片", "image", "", selfImgTip);
        actions.appendChild(selfImgBtn);
      }
      var backBtn = document.createElement("button");
      backBtn.type = "button";
      backBtn.className = "icon-btn";
      backBtn.textContent = "回到麦麦Bot";
      // 2026-12-12 傀儡Bot：还原 = 只翻 puppet 标记，把 Bot 挪回「麦麦Bot」窗口，本体不动
      // 2026-12-24：恢复通用确认框，改身份前让用户确认一次（同「我的角色-删除」）
      backBtn.onclick = function (event) {
        event.stopPropagation();
        var name = member.display_name || member.bot_name || member.member_id;
        askConfirm(
          "让「" + name + "」回到麦麦Bot？",
          "她会移回「麦麦Bot」窗口，恢复由麦麦自行接话；聊天记录和记忆不删。",
          function () { myRoleAction("restore_puppet_to_bot", { member_id: member.member_id }); },
          "",
          "确认还原"
        );
      };
      // 2026-12-12 用户拍板：傀儡Bot **还在房间里时不给「回到麦麦Bot」入口** ——
      //   解除要走「先退出房间 → 再解除」的顺序（群里直接改身份，房间名单就跟她
      //   此刻的样子对不上了）。后端 shell_restore_puppet_to_bot 同样拦一道。
      if (!memberInAnyRoom(member.member_id)) {
        actions.appendChild(backBtn);
      }
    } else {
      // 2026-12-08：移除行内「上移/下移」按钮——顺序仍可拖 div.member-text 调整
      var del = document.createElement("button");
      del.type = "button";
      del.className = "icon-btn is-danger";
      del.textContent = "删除";
      del.title = "删除角色，同时从所有房间移出";
      del.onclick = function (event) {
        event.stopPropagation();   // 别触发「选中这个角色」
        // 2026-12-24：删除确认只保留 deleteMyRole 里那份详细说明，不再双重弹窗
        deleteMyRole(member.member_id);
      };
      actions.appendChild(del);
    }
    actionsStack.appendChild(actions);
    li.appendChild(actionsStack);
    return li;
  }

  function moveMyRole(index, delta) {
    var roles = allMyRoles().slice();
    var at = index + delta;
    if (at < 0 || at >= roles.length) { return; }
    // ★ 2026-12-05：乐观更新——本地先换顺序并立即重绘，不等服务端往返。
    //   原来走 myRoleAction（等响应 + 8 次全量重绘，其中 renderMyRoles 两次）
    //   ⇒ 连点上移/下移明显迟滞，像页面卡住。
    var oldOrder = roles.map(function (m) { return m.member_id; });
    var moved = roles[index];
    roles[index] = roles[at];
    roles[at] = moved;
    state.myRoles = roles;
    renderMyRoles();   // 立刻响应，只重绘角色列表
    enqueueAction("reorder_my_roles", {
      order: roles.map(function (m) { return m.member_id; })
    }).then(function (result) {
      var failure = businessError(result);
      if (failure) { throw new Error(failure); }
      // 成功后只同步服务端给的权威顺序（若一致则不必再重绘）
      if (result.my_roles) {
        var fresh = result.my_roles.map(function (m) { return m.member_id; });
        if (fresh.join("|") !== roles.map(function (m) { return m.member_id; }).join("|")) {
          state.myRoles = result.my_roles;
          renderMyRoles();
        }
      }
    }).catch(function (error) {
      // 失败回滚到点击前的顺序
      var byId = {};
      state.myRoles.forEach(function (m) { byId[m.member_id] = m; });
      state.myRoles = oldOrder.map(function (id) { return byId[id]; }).filter(Boolean);
      renderMyRoles();
      showError("排序失败：" + (error && error.message ? error.message : error));
    });
  }

  function deleteMyRole(memberId) {
    var member = memberById(memberId);
    var name = member ? member.display_name : "这个角色";
    // ⚠️ 选中态先移到相邻角色（2026-11-30）：删掉正在用的角色后不能留空，
    //    否则消息编辑窗会被禁用、用户还得手动点一个。按当前列表取上/下一个。
    var remaining = allMyRoles().filter(function (m) { return m.member_id !== memberId; });
    var wasCurrentRole = state.privateSpeaker === memberId;
    var neighbor = null;
    if (wasCurrentRole) {
      var at = allMyRoles().findIndex(function (m) { return m.member_id === memberId; });
      neighbor = remaining[Math.max(0, Math.min(at, remaining.length - 1))];
    }
    // ⚠️ 彻底遗忘不可恢复（2026-11-27 用户拍板）：删角色 = 舞台撤走 + 宿主记忆清空，
    //    没有归档、没有恢复入口。确认文案必须说清，别让用户以为能反悔。
    askConfirm(
      "彻底删除角色「" + name + "」",
      "这会从聊天室移除该角色，并清空麦麦对它的通讯录、聊天流、历史消息和长期记忆（含提到它的所有剧情段落）。此操作不可恢复，删完无法复活。确定继续吗？",
      function () {
        enqueueAction("delete_my_role", { member_id: memberId }).then(function (result) {
          var failure = businessError(result);
          if (failure) { showError("删除角色失败：" + failure); return; }
          applyMemberResult(result);
          // 2026-12-24 修复：角色切换/草稿迁移只在确认删除成功后执行（取消不改状态）
          if (wasCurrentRole) {
            savePrivateDraft();
            state.privateSpeaker = neighbor ? neighbor.member_id : "";
            loadPrivateDraft();
            ensureStoryOffset("private", true, true);
          }
          // 2026-12-04：该角色的所有私聊流都删了 ⇒ 清掉对应的「折叠此处」缓存
          clearVoidedFolded({ scope: "private", role_id: memberId });
          clearError();
          // ⚠️ 删角色后必须清私聊缓存 + 重拉 bootstrap（2026-11-30 实测）：
          //    否则中间聊天窗口还在画旧角色的 timeline、左侧宿主「所有对话」
          //    还是删之前的快照 —— 用户得手动 F5 才对。
          clearPrivateTimelineCache();
          state.privateThreads = [];
          enqueueQuery("bootstrap").then(function (fresh) {
            state.peers = fresh.peers || state.peers;
            state.myRoles = fresh.my_roles || state.myRoles;
            state.managedBots = fresh.managed_bots || state.managedBots;
            state.rooms = fresh.rooms || state.rooms;
            state.privateThreads = fresh.private_threads || [];
            clearPrivateTimelineCache();
            state.currentPeerId = (fresh.managed_bots || []).length
              ? fresh.managed_bots[0].peer_member_id
              : null;
            renderPrivatePeers();
            renderMyRoles();
            renderPrivate();
            renderTimeline();
            // 2026-12-24：bootstrap 的 private_threads 恒为空表 ⇒ 重新按需拉线程 + 当前对时间线
            loadPrivateThreads();
          }).catch(function () { /* 刷新失败不覆盖当前视图 */ });
          renderMyRoles();
          renderMembers();
          renderSpeakerChecks();
          updateTurnHint();
          // ⚠️ renderScriptRows / renderTimeline 由上面的 bootstrap 回调负责，
          //    这里不再画一次（否则会用旧缓存闪一下）。
          // ⚠️ 清理失败必须让用户看见（后端也会写 error_report，这里是即时反馈）
          var forget = result.forget || {};
          if (forget.skipped) {
            showError("角色已从聊天室移除，但该账号没有平台身份，宿主数据未清理。");
          } else if (!forget.ok) {
            var reasons = (forget.errors || []).join("；").slice(0, 200);
            showError("角色已移除，但宿主数据清理失败：" + reasons + "（详情已记入错误报告，可重试删除或手动处理）");
          }
        }).catch(function (error) {
          showError("删除角色失败：" + error.message);
        });
      }
    );
  }

  function saveMyRoleName(memberId, value) {
    if (state.editingName !== memberId) { return; }
    state.editingName = null;
    var clean = (value || "").trim();
    var member = memberById(memberId);
    if (!member) { renderMyRoles(); return; }
    if (!clean) { renderMyRoles(); showError("名字不能为空"); return; }
    if (clean === member.display_name) { renderMyRoles(); return; }
    myRoleAction("update_member", { member_id: memberId, display_name: clean });
  }

  function myRoleAction(action, args, onOk) {
    enqueueAction(action, args).then(function (result) {
      var failure = businessError(result);
      if (failure) {
        // 2026-12-05：角色重名提示挪到「我的角色」标题行（可双击隐藏），不弹 toast
        if (failure.indexOf("请勿重复使用") === 0) {
          setNotice($("role-error"), "err", failure);
        } else {
          showError(failure);
        }
        renderMyRoles();
        return;
      }
      if (result.member_pool) { state.memberPool = result.member_pool; }
      if (result.my_roles) { state.myRoles = result.my_roles; }
      if (result.peers) { state.peers = result.peers; }
      if (result.managed_bots) { state.managedBots = result.managed_bots; }
      if (result.rooms) { state.rooms = result.rooms; }
      // 2026-12-12 傀儡Bot：刚被剪切成傀儡的 Bot 不能再留在「本轮谁接话」名单里
      state.speakerOrder = state.speakerOrder.filter(function (id) {
        var m = memberById(id);
        return m && !m.puppet;
      });
      clearError();
      renderMyRoles();
      renderPrivatePeers();
      renderMyRoles();
      renderPrivate();
      renderPrivateTurnState();
      updateSubmitButtons();
      renderMembers();
      renderSpeakerChecks();
      updateTurnHint();
      renderScriptRows();
      renderTimeline();
      // 2026-12-15 需求文档 3.3：切换正常/傀儡身份后，该 Bot 旧开关已被后端清掉
      //   ⇒ 立刻重拉开关清单，避免页面还留着旧身份的亮灯状态。
      if (action === "convert_bot_to_puppet" || action === "restore_puppet_to_bot") {
        loadMediaPrefs();
      }
      if (onOk) { onOk(); }
    }).catch(function (error) {
      showError("操作失败：" + error.message);
    });
  }




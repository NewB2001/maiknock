  /* ── 新消息未读气泡（2026-12-05 v2） ──────────────────────────────
     不新增任何请求：房间轮转复用原有 8s 一次的那 1 个 timeline 查询；
     私聊直接复用原有 private_threads 查询。按 message_id 去重，
     首屏历史只建基线；自己角色发的消息不计。 */
  var unread = { room: {}, peer: {} };
  var seenMessages = { room: {}, peer: {} };
  // 2026-12-12 傀儡Bot：私聊未读按「对方 × 我的角色」这一对计（key = "peer::role"）。
  //   傀儡 22 给 33 发的话落在 (33×22) 线程里；用户把「我的角色」切到伊伊后，窗口显示的是
  //   (33×伊伊)，33 回给 22 的那句**看不见** ⇒ 必须弹未读 + 响音效。
  //   旧口径按 peer 一锅端（peerMessages 拍平所有线程 + 只比 currentPeerId），
  //   会把落在别的线程里的回复误判成「用户正看着」⇒ 不弹泡、不响音效。
  function peerPairKey(peerId, myRoleId) {
    return String(peerId || "") + "::" + String(myRoleId || "");
  }
  function peerUnreadTotal(peerId) {
    var total = 0;
    var prefix = String(peerId || "") + "::";
    for (var k in unread.peer) {
      if (Object.prototype.hasOwnProperty.call(unread.peer, k) && k.indexOf(prefix) === 0) {
        total += unread.peer[k] || 0;
      }
    }
    return total;
  }
  var unreadRoomCursor = 0;
  // 2026-12-15：房间时间锁状态兜底刷新用的轮转游标（见 runBackgroundRefresh）。
  var roomClockCursor = 0;
  // 2026-12-05：当前会话是否贴在底部（用户滚动意图）。新消息到达时据此判定
  // 「用户正看着最新 ⇒ 不算未读」还是「正在回看 ⇒ 计未读 + 弹浮泡」。
  // 由 scroll 事件维护，不实时算 scrollHeight —— 内容变高时实时算会把贴底误判成回看。
  var unreadAtBottom = { room: true, peer: true };
  // 2026-12-24 P1-4：未读/已读改服务端游标（read_state）。
  //   - 前端 unread 只做徽标缓存；真实未读数由 unread_get 按游标统计；
  //   - 看到消息/滚到底/进入会话时上报 mark_read（单调只增，带 message_id 水位）；
  //   - 不再整份 JSON save_unread，多窗口最终一致（最多下一轮刷新对齐）。
  var unreadMarkChain = Promise.resolve();
  var unreadMarkLast = {};
  var unreadRefreshBusy = false;
  var unreadLoaded = false;   // 读回完成前不上报，免得把未初始化状态当已读

  function conversationRoomId(kind, key) {
    if (kind === "room") { return String(key || ""); }
    var pairKey = String(key || "");
    var found = "";
    (state.privateThreads || []).forEach(function (thread) {
      if (found) { return; }
      if (peerPairKey(thread.peer_member_id, thread.my_member_id) === pairKey) {
        found = String(thread.thread_id || "");
      }
    });
    if (found) { return found; }
    var parts = pairKey.split("::");
    if (parts.length >= 2 && parts[0] && parts[1]) {
      return "private_" + parts[0] + "_" + parts[1];
    }
    return "";
  }

  function latestMessageOf(kind, key) {
    var msgs = [];
    if (kind === "room") {
      msgs = roomMessages(key);
    } else {
      var parts = String(key || "").split("::");
      msgs = peerMessages(parts[0] || "", parts[1] || "");
    }
    if (!msgs.length) { return null; }
    return msgs[msgs.length - 1] || null;
  }

  function markRead(kind, key) {
    if (!unreadLoaded) { return; }
    var roomId = conversationRoomId(kind, key);
    if (!roomId) { return; }
    var last = latestMessageOf(kind, key);
    var messageId = String((last && last.message_id) || "");
    if (!messageId) { return; }
    if (unreadMarkLast[roomId] === messageId) { return; }
    unreadMarkLast[roomId] = messageId;
    var payload = {
      room_id: roomId,
      message_id: messageId,
      scope_kind: kind === "peer" ? "peer" : "room",
      all_rooms: false
    };
    unreadMarkChain = unreadMarkChain.catch(function () {}).then(function () {
      return enqueueAction("mark_read", payload);
    }).then(function (res) {
      if (!res || res.ok === false || res.updated === false) {
        if (unreadMarkLast[roomId] === messageId) { delete unreadMarkLast[roomId]; }
      }
    }).catch(function () {
      if (unreadMarkLast[roomId] === messageId) { delete unreadMarkLast[roomId]; }
    });
  }

  function markAllRoomsRead() {
    if (!unreadLoaded) { return; }
    unreadMarkChain = unreadMarkChain.catch(function () {}).then(function () {
      return enqueueAction("mark_read", {
        room_id: "", message_id: "", scope_kind: "rooms", all_rooms: true
      });
    }).catch(function () {});
  }

  function applyUnreadPayload(rawUnread) {
    var nextRoom = {};
    var nextPeer = {};
    if (rawUnread && typeof rawUnread === "object") {
      var room = rawUnread.room;
      var peer = rawUnread.peer;
      if (room && typeof room === "object") {
        Object.keys(room).forEach(function (k) {
          var n = Number(room[k]) || 0;
          if (n > 0) { nextRoom[k] = n; }
        });
      }
      if (peer && typeof peer === "object") {
        Object.keys(peer).forEach(function (k) {
          // 旧口径（一个 peer 一个 key）已作废：留着会在角色行上画出永远清不掉的气泡
          if (k.indexOf("::") < 0) { return; }
          var n = Number(peer[k]) || 0;
          if (n > 0) { nextPeer[k] = n; }
        });
      }
    }
    unread.room = nextRoom;
    unread.peer = nextPeer;
    refreshUnreadBadges();
  }

  async function loadUnread() {
    try {
      var data = await enqueueQuery("unread_get");
      if (data && data.unread && typeof data.unread === "object") {
        applyUnreadPayload(data.unread);
      }
    } catch (e) { /* 读失败 ⇒ 保留当前缓存，不挡渲染 */ }
    unreadLoaded = true;
  }

  async function refreshUnreadCounts() {
    if (unreadRefreshBusy) { return; }
    unreadRefreshBusy = true;
    try { await loadUnread(); } finally { unreadRefreshBusy = false; }
  }

  function unreadLabel(n) { return n > 99 ? "99+" : String(n); }

  function messageKey(message) {
    if (!message) { return ""; }
    if (message.message_id) { return "id:" + message.message_id; }
    return [message.time || "", message.speaker_member_id || "", message.content || ""].join("|");
  }

  function roomMessages(roomId) {
    var out = [];
    ((state.timeline || {})[roomId] || []).forEach(function (segment) {
      if (segment.voided) { return; }
      (segment.messages || []).forEach(function (m) { out.push(m); });
    });
    return out;
  }

  function peerMessages(peerId, myRoleId) {
    var out = [];
    var key = peerPairKey(peerId, myRoleId);
    // 2026-12-24：线程列表改为元数据（不带 segments）⇒ 已加载的时间线从
    // privateTimeline 取；其余线程用末条消息预览兜底判未读（有 message_id 即可去重）。
    (state.privateTimeline[key] || []).forEach(function (segment) {
      if (segment.voided) { return; }
      (segment.messages || []).forEach(function (m) { out.push(m); });
    });
    // 兼容旧后端/探针：线程里若仍内联了 segments，照旧计入
    if (!out.length) {
      (state.privateThreads || []).forEach(function (thread) {
        if (thread.peer_member_id !== peerId) { return; }
        // 2026-12-12：传了角色就只看这一对（未读按对计）；不传 = 兼容旧口径的拍平
        if (myRoleId && thread.my_member_id !== myRoleId) { return; }
        (thread.segments || []).forEach(function (segment) {
          if (segment.voided) { return; }
          (segment.messages || []).forEach(function (m) { out.push(m); });
        });
      });
    }
    (state.privateThreads || []).forEach(function (thread) {
      if (thread.peer_member_id !== peerId) { return; }
      if (myRoleId && thread.my_member_id !== myRoleId) { return; }
      var last = thread.last_message;
      if (!last || !last.message_id) { return; }
      var dup = out.some(function (m) { return m && m.message_id === last.message_id; });
      if (!dup) { out.push(last); }
    });
    return out;
  }

  function isOwnMessage(kind, message) {
    var id = String((message && message.speaker_member_id) || "");
    if (!id) { return false; }
    // 2026-12-07：旁白也是「我」写的指令 ⇒ 不算未读、不响回复音效（用户要求）
    if (id === "narrator" || (message && (message.speaker_kind === "narrator" || message.kind === "narrator"))) {
      return true;
    }
    if (kind === "peer") {
      // 2026-12-12：按「我方全部角色（含傀儡）」判，不能只比当前选中的发言角色——
      //   切角色后，别的我方角色（如傀儡 22）发出去的话会被误当成对方消息弹未读。
      return (state.myRoles || []).some(function (role) { return role.member_id === id; });
    }
    return (state.myRoles || []).some(function (role) { return role.member_id === id; });
  }

  function syncUnread(kind, key, messages, markOnly) {
    if (!key) { return; }
    var seen = seenMessages[kind][key];
    if (!seen) {
      seen = seenMessages[kind][key] = {};
      messages.forEach(function (m) { seen[messageKey(m)] = true; });
      return;
    }
    var fresh = 0;
    messages.forEach(function (m) {
      var k = messageKey(m);
      if (!k || seen[k]) { return; }
      seen[k] = true;
      // 2026-12-24：分页加载的更早历史只记 seen，不算新未读（避免一拉旧页就弹气泡）
      if (!markOnly && !isOwnMessage(kind, m)) { fresh += 1; }
    });
    if (fresh) {
      // 当前会话 + 窗口贴底：用户正看着，直接算已读，不弹泡
      // 2026-12-12：私聊要**连发言角色一起比**——只看 peer 的话，落在别的线程
      //   （如傀儡 22 那一对）里的回复会被误判成「正看着」。
      var curKey = kind === "peer"
        ? peerPairKey(state.currentPeerId, state.privateSpeaker)
        : state.currentRoomId;
      var curVisible = kind === "peer"
        ? !!( $("private-view") && !$("private-view").hidden )
        : !!( $("stage-view") && !$("stage-view").hidden );
      if (key === curKey && curVisible && unreadAtBottom[kind]) {
        // 当前会话且贴底：用户正看着 ⇒ 直接把服务端游标推进到最新，不计未读
        if (unread[kind] && unread[kind][key]) {
          delete unread[kind][key];
          refreshUnreadBadges();
        }
        markRead(kind, key);
        return;
      }
      unread[kind][key] = (unread[kind][key] || 0) + fresh;
      // 2026-12-06：只有「Bot 新回复 + 触发未读气泡」才响（这里 fresh 已排除自己发的消息）
      sfx.play("reply", 1);
      refreshUnreadBadges();
      // 2026-12-24 P1-4：不再整份写 meta；未读数由服务端游标实时统计，
      // 下一次 refreshUnreadCounts 会以服务端结果校准。
    }
  }

  function syncUnreadRoom(roomId, markOnly) {
    syncUnread("room", roomId, roomMessages(roomId), markOnly);
  }
  // 2026-12-12：按「对方 × 我的角色」逐对同步（传 myRoleId 只同步那一对）
  function syncUnreadPeer(peerId, myRoleId, markOnly) {
    var id = String(peerId || "");
    if (!id) { return; }
    (state.privateThreads || []).forEach(function (thread) {
      if (String(thread.peer_member_id || "") !== id) { return; }
      if (myRoleId && thread.my_member_id !== myRoleId) { return; }
      syncUnread("peer", peerPairKey(thread.peer_member_id, thread.my_member_id),
        peerMessages(thread.peer_member_id, thread.my_member_id), markOnly);
    });
  }

  function clearUnread(kind, key) {
    var dict = unread[kind] || (unread[kind] = {});
    var had = Object.prototype.hasOwnProperty.call(dict, key) && !!dict[key];
    if (had) {
      delete dict[key];
      refreshUnreadBadges();
    }
    // 2026-12-24 P1-4：把服务端游标推进到当前最新消息（markRead 按 message_id 去重，
    // 频繁重绘/滚动不会重复发请求）。
    markRead(kind, key);
  }

  // 2026-12-05：聊天窗滚动联动——记录贴底意图，滚回底部清未读，滚离底部恢复浮泡
  function bindUnreadScroll() {
    [["timeline", "room"], ["private-timeline", "peer"]].forEach(function (pair) {
      var box = $(pair[0]);
      if (!box) { return; }
      box.addEventListener("scroll", function () {
        var kind = pair[1];
        var atBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) <= 80;
        // 2026-12-26：滚动事件一拍能来好几回，原先每回都整份重建徽标 + 拨片气泡 + 回底箭头。
        // 重绘结果只取决于「是否贴底」和未读表，两者都没变时重绘纯属白做；
        // 其余改未读的路径（syncUnread / clearUnread / 服务端校准 / 切视图）自己都会重绘。
        var flipped = unreadAtBottom[kind] !== atBottom;
        var cleared = false;
        unreadAtBottom[kind] = atBottom;
        if (atBottom) {
          var key = kind === "peer"
            ? peerPairKey(state.currentPeerId, state.privateSpeaker)
            : state.currentRoomId;
          if (key) {
            if (unread[kind] && unread[kind][key]) { delete unread[kind][key]; cleared = true; }
            markRead(kind, key);
          }
        }
        if (flipped || cleared) { refreshUnreadBadges(); }
      }, { passive: true });
    });
  }

  function badgeEl(count) {
    var badge = document.createElement("span");
    badge.className = "unread-badge";
    badge.textContent = unreadLabel(count);
    return badge;
  }

  function refreshUnreadBadges() {
    Array.prototype.forEach.call(document.querySelectorAll("#roomlist > li"), function (li) {
      var old = li.querySelector(".unread-badge");
      if (old) { old.remove(); }
      if (li.classList.contains("is-current")) { return; }
      var count = unread.room[li.getAttribute("data-room-id")] || 0;
      if (!count) { return; }
      var name = li.querySelector(":scope > .room-name");
      if (name) { name.appendChild(badgeEl(count)); }
    });
    Array.prototype.forEach.call(document.querySelectorAll("#private-peers > li"), function (li) {
      var old = li.querySelector(".unread-badge");
      if (old) { old.remove(); }
      var peerId = li.getAttribute("data-peer-id");
      var count = peerUnreadTotal(peerId);
      if (li.classList.contains("is-current")) {
        // 2026-12-12：当前行不再一律不画——正在看的这一对不提示，但**别的对**
        //   （如傀儡 22 那一对）用户看不见，必须在这条角色行上弹出来。
        count -= unread.peer[peerPairKey(peerId, state.privateSpeaker)] || 0;
      }
      if (count <= 0) { return; }
      var name = li.querySelector(".member-name");
      if (name) { name.appendChild(badgeEl(count)); }
    });
    // 2026-12-07：拨片未读气泡 —— 私聊/群聊各自显示该视图下所有会话的未读之和。
    // 当前正在看的视图不显示气泡（人在这边，消息看得见）。
    // ⚠️ 放在函数前段：下面有若干提前 return（无未读/非底部），不能让它们跳过拨片刷新。
    (function refreshTabUnread() {
      var tabs = document.querySelectorAll(".viewtab[data-view]");
      if (!tabs.length) { return; }
      var pv = $("private-view");
      var isPrivateNow = !!(pv && !pv.hidden);
      Array.prototype.forEach.call(tabs, function (tab) {
        var old = tab.querySelector(".tab-unread");
        if (old) { old.remove(); }
        var view = tab.getAttribute("data-view");
        if (view === (isPrivateNow ? "private" : "stage")) { return; }
        var dict = view === "private" ? unread.peer : unread.room;
        var total = 0;
        for (var k in dict) {
          if (Object.prototype.hasOwnProperty.call(dict, k)) { total += dict[k] || 0; }
        }
        if (!total) { return; }
        var b = document.createElement("span");
        b.className = "tab-unread";
        b.textContent = unreadLabel(total);
        tab.appendChild(b);
      });
    })();

    ["stage-view", "private-view"].forEach(function (id) {
      var stage = $(id);
      var old = stage && stage.querySelector(":scope > .unread-float");
      if (old) { old.remove(); }
    });
    // 2026-12-05：回到底部箭头每次重绘都同步（放在「无未读提前 return」之前）
    syncBottomFloat();
    if (!state.ready) { return; }
    // 用 DOM 实际可见状态判视图（不依赖 state.currentView —— 默认私聊时它是 "stage"）
    var pv = $("private-view");
    var sv = $("stage-view");
    var isPrivate = !!(pv && !pv.hidden);
    if (!isPrivate && !(sv && !sv.hidden)) { return; }
    var kind = isPrivate ? "peer" : "room";
    var key = isPrivate ? peerPairKey(state.currentPeerId, state.privateSpeaker) : state.currentRoomId;
    var count = unread[kind][key] || 0;
    if (!count) { return; }
    // 条件2：窗口不在底部（正在回看历史）才值得提醒；贴底时消息已可见
    var box = $(isPrivate ? "private-timeline" : "timeline");
    if (!box || !userScrollingBack(box)) { return; }
    var stage = isPrivate ? pv : sv;
    var button = document.createElement("button");
    button.type = "button";
    button.className = "unread-float";
    button.textContent = unreadLabel(count);
    button.title = count + " 条新消息，点一下回到底部";
    button.onclick = function () {
      clearUnread(kind, key);
      scrollToBottom($(isPrivate ? "private-timeline" : "timeline"));
    };
    stage.appendChild(button);
  }

  var STATUS_TEXT = {
    ready: "可接入",
    gateway_off: "未启用网关",
    stopped: "未运行",
    style_unfixed: "风格未固化"
  };


  /* ── 提交一幕（群聊）──────────────────────────────────── */

  // ⚠️ **空态禁用**：没有房间/没有私聊对象时，整个窗口禁用。
  // ⚠️ 等待 Bot 回复**不在这里禁整块** —— 那样会把窗口里所有点击都挡死，
  //    连切出去都做不到（用户报过「一处等回复、处处禁用」）。
  //    等待只锁「输入框 + 发送按钮」，并由 updateSubmitButtons 统一管。
  function updateComposerDisabled() {
    // 房间数/私聊配对/消息窗模式的 DOM 写入统一走 [UI_STATE]
    applyUiState(deriveUiState());
  }

  // 「当前窗口归属有没有 Bot 正在回」—— 唯一的禁用判据。
  // 归属就是当前房间（群聊）或当前「对方 × 我的角色」这一对（私聊）。
  // 切到哪里，判据就跟着换：锁的是正在等的那个窗口，不是整个页面。
  function busyRoom() {
    var t = state.turn;
    if (t && t.room_id === state.currentRoomId) { return t; }
    // ★ 2026-12-10：账本恢复出来的在途轮同样算「忙」⇒ 刷新后也不会误发第二条。
    var restored = state.currentRoomId ? state.roomTurns[state.currentRoomId] : null;
    if (restored) { return restored; }
    // ⚠️ 异常/超时后的持续锁定也算「忙」⇒ 发送窗口一直禁用，直到回到此处重试。
    var lock = state.turnLock;
    return lock && lock.room_id === state.currentRoomId ? lock : null;
  }
  function busyPrivate() {
    // 2026-12-06：按「对方 × 我的角色」这一对取（状态逐对存，见 privateTurns）
    var ps = currentPrivatePair();
    return ps.turn || ps.lock || null;
  }

  // 2026-12-14：标签式消息窗的「发送消息」显隐判据——
  // 一张消息标签都没有，或所有标签都既没台词也没图 ⇒ 按钮整个不显示。
  // 单角色输入框式不走这条（仍用原来的禁用态，按钮常显）。
  function tagStyleHasSendableLine() {
    return (state.scriptRows || []).some(function (row) {
      return (row.text || "").trim() || (row.images || []).length;
    });
  }

  // 2026-12-14：当前房间标签式窗口里，任一消息标签的「替我想」仍在执行中。
  // suggestState 的行级 key = "row:<room_id>::<index>"；兜底认输入框式 "room:<room_id>"。
  function groupTagSuggestThinking() {
    if (suggestIsPrivate() || !suggestIsTagStyle()) { return false; }
    var rid = String(state.currentRoomId || "");
    if (!rid) { return false; }
    var prefix = "row:" + rid + "::";
    var fallback = "room:" + rid;
    var keys = Object.keys(state.suggestState || {});
    for (var i = 0; i < keys.length; i += 1) {
      if (keys[i].indexOf(prefix) !== 0 && keys[i] !== fallback) { continue; }
      if ((state.suggestState[keys[i]] || {}).phase === "thinking") { return true; }
    }
    return false;
  }

  // 「开演」「发送」在内容为空时直接禁用（不点就没提示）；
  // 当前归属正在等回复时也禁用（防手滑再发一条把 Bot 弄乱）。
  function updateSubmitButtons() {
    updateComposerDisabled();   // 窗口整体禁用态跟按钮状态一起算（同一判据）
    var single = composerSimpleStyle();
    var hasScript = state.scriptRows.some(function (row) {
      // 有字**或**有图都能开演（纯图行不打字，2026-11-29）
      return (row.text || "").trim() || (row.images || []).length;
    });
    var beatButton = $("submit-beat");
    var roomBusy = !!busyRoom();
    var roomNoSpeak = (typeof roomNoSpeakableBots === "function") && roomNoSpeakableBots();
    if (beatButton) {
      // 2026-12-08：单角色样式下发送依据是「大输入框 + 那一份附件」，不是台词行
      var simpleText = $("group-simple-text");
      var hasSimple = !!((simpleText && simpleText.value.trim())
        || state.groupSimpleAttach.length);
      var hasContent = single ? hasSimple : hasScript;
      beatButton.disabled = !hasContent || roomBusy || roomNoSpeak;
      beatButton.title = roomBusy
        ? "等 Bot 回复中，去别的房间接着写"
        : (roomNoSpeak ? "房间里的 Bot 都被禁言（或都是傀儡），没有能接话的 Bot" : "");
    }
    var simpleBox = $("group-simple-text");
    if (simpleBox) {
      simpleBox.readOnly = roomBusy;
      simpleBox.title = roomBusy ? "等 Bot 回复中，去别的房间接着写" : "";
    }
    // 群聊：只读锁输入行，不锁整个窗口（切换入口始终可点）
    var rows = $("script-rows");
    if (rows) {
      rows.classList.toggle("is-readonly", roomBusy);
      var inputs = rows.querySelectorAll("input,textarea,select,button");
      for (var i = 0; i < inputs.length; i += 1) {
        // 2026-12-13：替我想/放弃想由 suggest 状态机独立管禁用，
        // 不能被这里的 roomBusy 批量重置冲掉。
        if (inputs[i].classList.contains("script-suggest")
            || inputs[i].classList.contains("script-give-up")) { continue; }
        inputs[i].readOnly = !!roomBusy && inputs[i].tagName !== "SELECT"
          && inputs[i].tagName !== "BUTTON";
        inputs[i].disabled = !!roomBusy && (inputs[i].tagName === "SELECT"
          || inputs[i].tagName === "BUTTON");
      }
    }
    var text = $("private-text");
    var sendButton = $("submit-private");
    var privateBusy = !!busyPrivate();
    if (text) {
      text.readOnly = privateBusy;
      text.title = privateBusy ? "等回复中，换个角色或对象接着发" : "";
    }
    if (sendButton) {
      // 有字**或**有待发图都能发（纯图消息不打字，2026-11-29）
      sendButton.disabled = ((!text || !text.value.trim()) && !state.privateAttach.length) || privateBusy;
      sendButton.title = privateBusy ? "等回复中，换个角色或对象接着发" : "";
    }
    // 2026-12-14：台词/图片/替我想状态变了 ⇒ 重算两条新增的底栏显隐规则
    syncComposerExclusive();
  }

  function collectLines(rows) {
    return rows
      .filter(function (row) {
        // 纺图行（只有图没字）也放行（2026-11-29）
        return (row.text || "").trim() || (row.images || []).length;
      })
      .map(function (row) {
        return {
          speaker_member_id: row.member_id,
          speaker: row.speaker,
          text: (row.text || "").trim(),
          // 顺序 = 该行的图1..图N（真模式图前「[图N]」标号由后端跨行全局续号）
          images: (row.images || []).map(function (it) { return it.upload_id; })
        };
      });
  }

  async function submitBeat() {
    if (busyRoom()) {
      showError("这个房间正在等 Bot 回复，切到别的房间可以继续写。");
      return;
    }
    var room = currentRoom();
    if (!room) { showError("先选一个房间。"); return; }

    // 2026-12-08：房间只有 1 个「我的角色」⇒ 用私聊同款大输入框，内容仍发到**当前房间**
    var single = composerSimpleStyle();
    var simpleBox = $("group-simple-text");
    var lines;
    if (single) {
      var roles = myRoleMembers(room);
      if (!roles.length) { showError("这个房间还没有我的角色。"); return; }
      var text = ((simpleBox && simpleBox.value) || "").trim();
      var attach = state.groupSimpleAttach.slice();
      if (!text && !attach.length) { showError("还没写要说什么。"); return; }
      lines = [{
        speaker_member_id: roles[0].member_id,
        speaker: roles[0].display_name,
        text: text,
        images: attach.map(function (it) { return it.upload_id; })
      }];
    } else {
      lines = collectLines(state.scriptRows);
      if (!lines.length) { showError("这一幕还没有台词或图片。"); return; }
      var unassigned = lines.filter(function (line) { return !line.speaker_member_id; });
      if (unassigned.length) {
        showError("有 " + unassigned.length + " 行还没指定角色，请在每行左边的下拉框里选一个。");
        return;
      }
    }

    // ★ 2027-01-02 群聊体检 G-04：没人能接话的房间直接说明，不发出去空等。
    if (typeof roomNoSpeakableBots === "function" && roomNoSpeakableBots()) {
      showError("房间里的 Bot 都被禁言（或都是傀儡），没有能接话的 Bot");
      return;
    }
    // ★ 2027-01-02 群聊体检 G-08：提交前按宿主口径（整个 args JSON 的 UTF-8 字节数
    //   上限 64 KiB）先拦一道，给出可解释的中文提示而不是让宿主直接报 JSON 超限。
    var _probeArgs = {
      room_id: room.room_id,
      lines: lines,
      speakers: state.speakerOrder.slice(),
      auto_reply: state.autoReply
    };
    var _argBytes = 0;
    try {
      var _probeJson = JSON.stringify(_probeArgs);
      _argBytes = (typeof TextEncoder !== "undefined")
        ? new TextEncoder().encode(_probeJson).length
        : unescape(encodeURIComponent(_probeJson)).length;
    } catch (e) { _argBytes = 0; }
    if (_argBytes > 60000) {
      showError("这一幕台词太长（约 " + Math.ceil(_argBytes / 1024) + " KiB，超过单次发送约 60 KiB 上限），请分两幕发送。");
      return;
    }
    var button = $("submit-beat");
    button.disabled = true;
    try {
      var result = await enqueueAction("submit_beat", {
        room_id: room.room_id,
        lines: lines,
        speakers: state.speakerOrder.slice(),
        auto_reply: state.autoReply
      });
      var failure = businessError(result);
      if (failure) { showError(failure); return; }
      clearError();
      sfx.play("action", .8);   // 2026-12-06：发送消息成功
      markSuggestSent();        // 2026-12-12：发出后「再想想」变回「替我想」（仅当前流）
      // 2026-12-03 用户要求：发送成功后只清空每行的内容（台词 + 图片），
      // 保留行本身和已选角色，方便下一幕接着写。失败时不清，便于改错重发。
      state.scriptRows.forEach(function (row) {
        row.text = "";
        row.images = [];
      });
      if (single && simpleBox) {
        simpleBox.value = "";
        simpleBox.style.height = "";
      }
      if (single) {
        state.groupSimpleAttach = [];
        renderAttachStrip("group");
      }
      delete state.scriptDraftsByRoom[room.room_id];   // 这一房的草稿已送出，清掉
      renderScriptRows();
      updateSubmitButtons();
      await playBeat(room, result);
    } catch (error) {
      showError("提交失败：" + error.message);
    } finally {
      button.disabled = false;
    }
  }

  async function playBeat(room, plan) {
    var token = ++state.turnToken;
    var box = $("timeline");

    // ⚠️ **真实写账本**：台词已写进共享账本，
    //    回复由各 Bot **异步**产生（不像假数据那样能提前算好节奏）
    //    ⇒ 不做本地假动画，改为**轮询账本时间线**，回复到了就停。
    //    （旧逻辑拿不到 plan.plan 会误报「没有能接话的 Bot」且界面不刷新）
    if (plan && plan.stage === "real") {
      await pollRealBeat(room, plan, token);
      return;
    }

    // 这一段 = 我方这次提交的多条台词 + 紧随其后的一轮 Bot 回复
    var segments = segmentsOf("group");
    var segment = {
      seq: nextSeq(segments),
      kind: "normal",
      voided: false,
      // 分隔符的日期后缀（2026-12-01）：本地段先自带时刻，等账本回读再换成
      // 后端那条段自己的 created_at（两者同口径，日期不会跳）。
      created_at: nowStamp(),
      messages: []
    };
    insertSegment(segments, segment);
    var index = segments.indexOf(segment);
    renderTimeline();
    var wraps = $("timeline").querySelectorAll(".segment");
    var wrap = wraps[index] || null;

    // 用户发图（2026-11-29）：行带图 ⇒ 台词后一图一行；「（图N）」跨行全局续号，
    // 与投递「[图N]」、略缩图角标同一套数字。数据用本地暂存（localUploads）——
    // 大图不回传，避免顶爆 512 KiB 响应（echo 只回 upload_id）。
    var imgNo = 0;
    (plan.lines || []).forEach(function (line) {
      if (line.text) {
        var message = {
          message_id: "live_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
          speaker_member_id: line.member_id,
          speaker_name: line.display_name,
          speaker_kind: line.kind,
          kind: "line",
          content: line.text,
          time: nowClock()
        };
        segment.messages.push(message); bumpSegRender(segment);
        if (wrap && wrap.isConnected) { appendMessageRow(wrap, message); }
      }
      (line.images || []).forEach(function (im) {
        imgNo += 1;
        var local = state.localUploads[im.upload_id] || "";
        if (!local) { return; }
        var pic = {
          message_id: "live_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
          speaker_member_id: line.member_id,
          speaker_name: line.display_name,
          speaker_kind: line.kind,
          kind: "line",
          content: "（图" + imgNo + "）",
          emoji_data: local,
          emoji_kind: "image",   // 160px + 点图放大（表情包才 100px 不放大）
          time: nowClock()
        };
        segment.messages.push(pic); bumpSegRender(segment);
        if (wrap && wrap.isConnected) { appendMessageRow(wrap, pic); }
      });
    });
    scrollToBottom(box);

    var turn = {
      room_id: room.room_id,
      beat_seq: segment.seq,
      strategy: plan.strategy,
      strategy_label: plan.strategy_label,
      // 2026-12-06：阵型标签（并行 / 随机串行 / 随机复合）——群聊 ≥2 Bot 时显示
      formation_label: plan.formation_label || "",
      seed: plan.seed,
      // 2026-12-21：波数（波内共用、波外累加；恢复轮据此算 deadline）
      wave_count: waveCountOf(plan),
      silenced: plan.silenced || [],
      ordered: (plan.plan || []).map(function (item) { return item.display_name; }),
      started_at: Date.now(),
      index: 0
    };
    state.turn = turn;
    syncStopTurnButton();
    renderTurnState();
    // 2026-12-26：起轮前先清掉上一轮遗留的计时器（与 98-tail.js / 60-suggest.js 同款写法），
    // 避免异常收尾路径下没人 clear 而叠出多个 250ms 计时器。
    if (state.elapsedTimer) { clearInterval(state.elapsedTimer); }
    state.elapsedTimer = setInterval(updateElapsed, 250);
    updateSubmitButtons();   // 起轮即锁住这个房间（无论是否等图）

    if (!state.autoReply || !plan.plan || !plan.plan.length) {
      finishTurn(token, "这个房间里没有能接话的 Bot。");
      return;
    }

    for (var i = 0; i < plan.plan.length; i += 1) {
      if (token !== state.turnToken) { return; }
      var item = plan.plan[i];
      turn.index = i;
      var waiter = waitingRow(item.display_name);
      if (wrap && wrap.isConnected) { wrap.appendChild(waiter); }
      scrollToBottom(box);

      var deadline = Date.now() + item.delay_seconds * 1000 / state.speed;
      await waitUntil(deadline, token, "group");
      if (token !== state.turnToken) { return; }

      if (waiter.parentNode) { waiter.parentNode.removeChild(waiter); }
      // item.silenced 为真 = 这一轮她没开口：时间线上什么都不留（FR-09）。
      // 沉默名单由插件在计划里一次给出（turn.silenced），这里不要重复追加。
      if (!item.silenced) {
        (item.lines || []).forEach(function (line) {
          var message = {
            message_id: "live_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
            speaker_member_id: item.member_id,
            speaker_name: item.display_name,
            speaker_kind: item.kind,
            kind: line.kind,
            content: line.content,
            // 旧数据假媒体（图片/语音字段可能内联）：原样透传给气泡渲染
            emoji_data: line.emoji_data || "",
            emoji_kind: line.emoji_kind || "",   // "emoji"=表情包 / "image"=图片
            voice_data: line.voice_data || "",
            emoji_ref: line.emoji_ref || "",
            emoji_chunks: line.emoji_chunks || 0,
            voice_ref: line.voice_ref || "",
            voice_chunks: line.voice_chunks || 0,
            time: nowClock()
          };
          segment.messages.push(message); bumpSegRender(segment);
          if (wrap && wrap.isConnected) { appendMessageRow(wrap, message); }
        });
      }
      renderTurnState();
      updateElapsed();
      scrollToBottom(box);
    }

    finishTurn(token, null);
  }

  // ⚠️ 真模式：轮询账本时间线，直到本轮这段出现 Bot 回复（或超时）。
  //    台词已经在账本里（后端 append_segment 写过），所以这里不再本地插入，
  //    直接以账本为准刷新 —— 避免「本地一份 + 账本一份」重复显示。
  async function pollRealBeat(room, plan, token) {
    var targetRoom = room.room_id;
    state.turn = {
      room_id: targetRoom,
      turn_id: plan.turn_id || "",
      beat_seq: 0,
      strategy: plan.strategy,
      strategy_label: plan.formation_label ? ("调度：" + plan.formation_label) : "等待接话",
      // 2026-12-06：阵型标签（并行 / 随机串行 / 随机复合）——群聊 ≥2 Bot 时显示
      formation_label: plan.formation_label || "",
      seed: plan.seed,
      silenced: [],
      ordered: [],
      started_at: Date.now(),
      index: 0,
      real: true
    };
    syncStopTurnButton();
    renderTurnState();   // 不传 note：常驻的「已递话…」已按用户要求撤掉，只留策略+已等待
    // 2026-12-26：同上，先清掉上一轮遗留的计时器再起新的。
    if (state.elapsedTimer) { clearInterval(state.elapsedTimer); }
    state.elapsedTimer = setInterval(updateElapsed, 250);
    updateSubmitButtons();   // 开始等 ⇒ 锁住这个房间的剧本
    // ⚠️ **本轮该回的 Bot**（2026-11-27 收尾提示）：
    //    后端按勾选算出来的名单（★ 2026-12-06 已去掉 5% 沉默掷骰 ⇒
    //    不勾选时**在场 Bot 全接话**）；全回了 ⇒ 正常收尾，
    //    180s 还有缺 ⇒ 异常提示（重试机制以后再做）。
    state.turn.expected = plan.expected_bots || [];
    state.turn.segment_id = plan.segment_id || "";
    // ★ 2026-12-10：起轮快照每个 Bot 的图片开关 ⇒ 切窗口/偏好刷新不改变本轮等待决定
    state.turn.want_image_map = snapshotGroupWantImage(targetRoom, state.turn.expected);
    await loadRoomTimeline(targetRoom);
    var speed = Math.max(state.speed || 1, 0.1);
    // ★ 2026-12-21：群聊封顶 = 波数 × 单 Bot 上限（波内共用、波外累加）。
    //   并行接话 1 波 ⇒ 180s；三波复合 ⇒ 540s；每波内 Bot 共用那 180s。
    //   跟后端 [plugin].bot_reply_timeout_seconds / 群聊整幕收口保险丝同一口径。
    //   后端保险丝到点把整幕收口，前端按这个上限收尾判「剧情残缺」并锁定，
    //   等用户手动点「回到此处」重试（不自动截断）。
    var deadline = Date.now() + groupTurnTimeoutMs(plan) / speed;
    var _imgWaitSince = 0;   // 2026-12-09：等「图片气泡」的起算时刻（见 IMAGE_REPLY_GRACE_MS）
    while (token === state.turnToken && Date.now() < deadline) {
      await new Promise(function (resolve) { setTimeout(resolve, 1000); });
      if (token !== state.turnToken) { return; }
      await loadRoomTimeline(targetRoom);
      // ★ 2027-01-02 群聊体检 G-03：后端已整幕 timeout ⇒ 立即收尾，不等波数×上限。
      var _pollSegState = ((state.roomTurnStates || {})[targetRoom] || {})[plan.segment_id || ""] || "";
      if (_pollSegState === "timeout") { break; }
      var segs = state.timeline[targetRoom] || [];
      var last = null;
      for (var i = segs.length - 1; i >= 0; i -= 1) {
        if (!segs[i].voided) { last = segs[i]; break; }
      }
      // ⚠️ **收尾判定**（2026-11-27）：本轮段里每个「该回的 Bot」都有 reply 才算正常；
      //    全部到齐就提前结束（不必等满 300s）；180s 还有缺 ⇒ 异常提示。
      var mine = (segs || []).filter(function (s) {
        return s.voided ? false : (plan.segment_id ? s.segment_id === plan.segment_id : true);
      });
      var replied = {};
      var repliedText = {};
      var repliedMedia = {};
      mine.forEach(function (s) {
        (s.messages || []).forEach(function (m) {
          if (m.kind === "reply") {
            var _mediaFailed = isMediaFailureMessage(m);
            if (!isImageOnlyMessage(m)) { replied[m.speaker_member_id] = true; }
            if (isImageOnlyMessage(m) || _mediaFailed) { repliedMedia[m.speaker_member_id] = true; }
          }
        });
      });
      var expected = state.turn.expected || [];
      // ★ 2026-12-09：图片开着 ⇒ 还要等「图片气泡」到齐才算本轮结束。
      var allReplied = expected.length > 0 && expected.every(function (id) {
        if (!replied[id]) { return false; }
        // ★ 2026-12-10：读起轮快照，不再现场翻可能被刷新的全局开关
        if (!groupWantImageSnapshot(state.turn, targetRoom, id)) { return true; }
        return !!repliedMedia[id];
      });
      if (allReplied) { break; }
      // 都已开口、只差图片 ⇒ 继续等（但有上限：生图失败不能死等）
      if (expected.length && expected.every(function (id) { return replied[id]; })) {
        var _allImages = expected.every(function (id) {
          return !groupWantImageSnapshot(state.turn, targetRoom, id) || repliedMedia[id];
        });
        if (_allImages) { break; }
        if (!_imgWaitSince) { _imgWaitSince = Date.now(); }
        if (Date.now() - _imgWaitSince >= IMAGE_REPLY_GRACE_MS) { break; }
      }
      // ⚠️ **不再提前 180s 收尾**（2026-11-27 ㊱）：宿主思考实测可达 270s+
      //    （replyer 225s），180s 判「异常」会把迟到回复误判成没回——
      //    账本里其实已采集，只是前端停轮询后不再刷新 ⇒ 用户以为「没采集到」。
      //    现在只在 600s 封顶时按缺口如实提示；中途到齐照常提前结束。
    }
    // ⚠️ 600s 封顶收尾：到齐 ⇒ 正常提示；仍有缺 ⇒ 如实提示「部分角色未回复」
    //    （不再用 180s 那个过早的判据，见上方 pollRealBeat 注释）。
    var _stillMissing = false;
    if (state.turn && token === state.turnToken) {
      var _mineLate = (state.timeline[targetRoom] || []).filter(function (s) {
        return s.voided ? false : (plan.segment_id ? s.segment_id === plan.segment_id : true);
      });
      var _repliedLate = {};
      _mineLate.forEach(function (s) {
        (s.messages || []).forEach(function (m) {
          if (m.kind === "reply") { _repliedLate[m.speaker_member_id] = true; }
        });
      });
      _stillMissing = (state.turn.expected || []).some(function (id) { return !_repliedLate[id]; });
    }
    if (token === state.turnToken && _stillMissing) {
      // ★ 2026-12-21：群聊到点还有 Bot 没回 = 这一幕失败（剧情残缺），
      //   后端保险丝已把整幕收口。设锁 + 剧情残缺提示，窗口保持禁用，
      //   等用户手动点「回到此处」重试 —— 插件不自动截断剧情。
      var _aborted = hadUpstreamError();
      state.turnLock = {
        room_id: targetRoom,
        kind: _aborted ? "interrupted" : "timeout",
        note: groupAbortNote()
      };
      // ★ 2026-12-10：顶部友好提示（只提示，不改 turnLock/冻结/收尾）
      if (state.currentRoomId === targetRoom) { showReplyMissNotice(false, _aborted); }
      finishTurn(token, state.turnLock.note);
    } else {
      state.turnLock = null;
      finishTurn(token, token !== state.turnToken ? null : "本轮接话已结束，可以开始下一幕。");
    }
  }

  /* ── 提交（私聊）──────────────────────────────────────── */

  // ⚠️ iframe 重建后恢复的轮询（2026-11-27）：跟 pollRealBeat 同款等待逻辑，
  //    但 turn 已从账本快照恢复，不再重新提交。封顶从**原始起点**算
  //    （started_at 是后端提交时刻），不会因重载而延长等待。
  //    2026-12-21：封顶 = 波数 × 单 Bot 上限（波内共用、波外累加，同 pollRealBeat）。
  async function resumeRealBeat(roomId, turnId) {
    var token = state.turnToken;
    var speed = Math.max(state.speed || 1, 0.1);
    var waveN = Math.max(1, Number((state.turn || {}).wave_count || 0) || 1);
    var deadline = (state.turn ? state.turn.started_at : Date.now()) + botReplyTimeoutMs() * waveN / speed;
    var _imgWaitSince = 0;   // 2026-12-09：等「图片气泡」的起算时刻
    try {
    while (token === state.turnToken && Date.now() < deadline) {
      await new Promise(function (resolve) { setTimeout(resolve, 1000); });
      if (token !== state.turnToken) { return; }
      await loadRoomTimeline(roomId);
      // ★ 2027-01-02 群聊体检 G-03：恢复轮同样感知后端整幕 timeout。
      var _resSegId = (state.turn && state.turn.segment_id) || "";
      var _resSegState = ((state.roomTurnStates || {})[roomId] || {})[_resSegId] || "";
      if (_resSegState === "timeout") { break; }
      var segs = state.timeline[roomId] || [];
      var last = null;
      for (var i = segs.length - 1; i >= 0; i -= 1) {
        if (!segs[i].voided) { last = segs[i]; break; }
      }
      // ⚠️ 收尾判定跟 pollRealBeat 一致（2026-11-27 修复）：按 expected_bots
      //    全员到齐才算本轮结束。旧逻辑「最后一段有任意 reply 就 break」会在
      //    重载页面后把还没开口的 Bot 误判掉（小樱回了、雏田没回 ⇒ 提前提示结束）。
      var mine = (state.timeline[roomId] || []).filter(function (s) {
        return s.voided ? false : (state.turn && state.turn.segment_id
          ? s.segment_id === state.turn.segment_id : true);
      });
      var replied = {};
      var repliedMedia = {};
      mine.forEach(function (s) {
        (s.messages || []).forEach(function (m) {
          if (m.kind === "reply") {
            // ★ F-07：与 pollRealBeat 同口径——「图片生成失败」文案也算这一路已收口，
            //   否则恢复轮会一直等一张永远不会到的图。
            var failed = isMediaFailureMessage(m);
            if (!isImageOnlyMessage(m)) { replied[m.speaker_member_id] = true; }
            if (isImageOnlyMessage(m) || failed) { repliedMedia[m.speaker_member_id] = true; }
          }
        });
      });
      var expected = (state.turn && state.turn.expected) || [];
      // ★ 2026-12-09：图片开着 ⇒ 还要等「图片气泡」到齐才算本轮结束。
      var allReplied = expected.length > 0 && expected.every(function (id) {
        if (!replied[id]) { return false; }
        // ★ 2026-12-10：恢复轮没有快照 ⇒ 保守等图片（快照函数缺 map 时返回 true）
        if (!groupWantImageSnapshot(state.turn, roomId, id)) { return true; }
        return !!repliedMedia[id];
      });
      if (allReplied) { break; }
      // 都已开口、只差图片 ⇒ 继续等（但有上限：生图失败不能死等）
      if (expected.length && expected.every(function (id) { return replied[id]; })) {
        var _allImages = expected.every(function (id) {
          // ★ F-07：这里原先误用只在 pollRealBeat 里定义的 targetRoom ⇒
          //   文字齐、图片未齐时抛 ReferenceError，恢复轮永久卡死。
          return !groupWantImageSnapshot(state.turn, roomId, id) || repliedMedia[id];
        });
        if (_allImages) { break; }
        if (!_imgWaitSince) { _imgWaitSince = Date.now(); }
        if (Date.now() - _imgWaitSince >= IMAGE_REPLY_GRACE_MS) { break; }
      }
      // 老快照没带 expected_bots ⇒ 原本「任意 reply 即收尾」。
      // ★ 2026-12-10：那条回退会让「文字先到、图片后到」时提前解锁 ⇒ 前后端脱轨。
      //   改成同样保守：文字到了继续等图片，但封顶 IMAGE_REPLY_GRACE_MS（生图失败不死等）。
      if (!expected.length && last && (last.messages || []).some(function (m) { return m.kind === "reply"; })) {
        var hasMedia = (last.messages || []).some(function (m) {
          if (m.kind !== "reply") { return false; }
          // ★ F-07：与 pollRealBeat 同口径，媒体失败也算这一路已收口。
          return isMediaOnlyMessage(m) || isMediaFailureMessage(m);
        });
        if (hasMedia) { break; }
        if (!_imgWaitSince) { _imgWaitSince = Date.now(); }
        if (Date.now() - _imgWaitSince >= IMAGE_REPLY_GRACE_MS) { break; }
      }
    }
    var _missing = false;
    if (state.turn && token === state.turnToken) {
      var _expected = state.turn.expected || [];
      var _mineLate = (state.timeline[roomId] || []).filter(function (s) {
        return s.voided ? false : (state.turn.segment_id ? s.segment_id === state.turn.segment_id : true);
      });
      var _repliedLate = {};
      _mineLate.forEach(function (s) {
        (s.messages || []).forEach(function (m) {
          if (m.kind === "reply") { _repliedLate[m.speaker_member_id] = true; }
        });
      });
      _missing = _expected.length > 0 && _expected.some(function (id) { return !_repliedLate[id]; });
    }
    if (token === state.turnToken && _missing) {
      // ★ 2026-12-21：群聊到点还有 Bot 没回 = 剧情残缺（同 pollRealBeat），
      //   等用户手动点「回到此处」重试，不自动截断。
      var _aborted2 = hadUpstreamError();
      state.turnLock = {
        room_id: roomId,
        kind: _aborted2 ? "interrupted" : "timeout",
        note: groupAbortNote()
      };
      // ★ 2026-12-10：顶部友好提示（只提示，不改 turnLock/冻结/收尾）
      if (state.currentRoomId === roomId) { showReplyMissNotice(false, _aborted2); }
      finishTurn(token, state.turnLock.note);
    } else {
      state.turnLock = null;
      finishTurn(token, token !== state.turnToken ? null : "本轮接话已结束，可以开始下一幕。");
    }
    } catch (error) {
      // ★ F-07：恢复轮询里的任何异常都不能把等待态永久锁住（旧版 targetRoom
      //   未定义就是这个症状）；错误显式提示， finally 再保证解锁。
      showError("群聊收尾轮询异常：" + (error && error.message ? error.message : error));
    } finally {
      if (token === state.turnToken && state.turn) {
        state.turnLock = null;
        finishTurn(token, "收尾检查异常，已解除等待；请查看通知。");
      }
    }
  }

  // ── 用户发图（2026-11-29）──────────────────────────────────────
  // 「消息编辑」窗口右下「发送图片」：多选图片 → 按选择顺序编「图1、图2…」
  // → 随消息一起发给麦麦（真模式图前带「[图N]」标号，她能分辨第几张）。
  // ⚠️ 大图**不压缩**（用户拍板）：整图塞 action 参数会顶爆宿主 512 KiB
  //    单条 JSON ⇒ 走 push_media 分片上传。⚠️ 上传方向两层硬限（2026-11-29
  //    实测踩雷）：args JSON 总量 ≤ 65536 字节（webui_schema.MAX_ARGUMENT_BYTES）
  //    ⇒ 片长封顶 60K 字符（服务端 MAX_UPLOAD_CHUNK_CHARS 同步）；初版 240K/片
  //    会让插件注册失败、WebUI 整个下线。
  //    本地留一份（localUploads）画时间线，不依赖响应回传。
  var MAX_ATTACH = 9;

  function renderAttachStrip(which) {
    // 2026-12-08：which="group" ⇒ 群聊单角色样式的那份附件；默认仍是私聊那份
    var isGroup = which === "group";
    var strip = $(isGroup ? "group-attach-strip" : "attach-strip");
    if (!strip) { return; }
    var arr = isGroup ? state.groupSimpleAttach : state.privateAttach;
    strip.innerHTML = "";
    strip.hidden = arr.length === 0;
    // 拖拽换位（2026-11-30）：监听绑在常驻 strip 上，只绑一次；
    // 数组用 getter 现取——发送后数组会整体换新，捕获旧引用会失灵
    if (!strip.dataset.dragBound) {
      strip.dataset.dragBound = "1";
      // ⚠️ getter 必须现取 state 上的数组：发送后会整体换新数组，捕获 arr 会失灵
      bindAttachStripDrag(strip, function () {
        return which === "group" ? state.groupSimpleAttach : state.privateAttach;
      }, function () { renderAttachStrip(which); });
    }
    arr.forEach(function (item, i) {
      var cell = document.createElement("div");
      cell.className = "attach-item";
      var img = document.createElement("img");
      img.src = item.dataUri;
      img.alt = "图" + (i + 1);
      img.draggable = false;   // 拖拽由 pointer 流程接管，别让浏览器自己拖图片
      var no = document.createElement("span");
      no.className = "attach-no";
      no.textContent = "图" + (i + 1);
      var x = document.createElement("button");
      x.type = "button";
      x.className = "attach-x";
      x.textContent = "×";
      x.title = "移除这张";
      x.addEventListener("click", function () {
        state.localUploads[item.upload_id] = "";   // 清引用（发送前撤回不算已发）
        arr.splice(i, 1);
        renderAttachStrip(which);
        updateSubmitButtons();
        if (isGroup) { var box = $("group-simple-text"); if (box) { box.focus(); } }
        else { focusPrivateText(); }   // 2026-12-05「时刻战备」：移除图片后焦点归还
      });
      cell.appendChild(img);
      cell.appendChild(no);
      cell.appendChild(x);
      strip.appendChild(cell);
    });
    // 2026-12-13：图多/图少都会改消息窗高度 ⇒ 每次都重算（含清空后的回缩）
    syncComposerAttachExtra();
  }

  async function pushUpload(uid, dataUri) {
    var CHUNK = 60000;   // ⚠️ 宿主 args JSON ≤ 65536 字节（见上），片长不许放大
    var total = Math.max(1, Math.ceil(dataUri.length / CHUNK));
    for (var i = 0; i < total; i += 1) {
      var res = await enqueueAction("push_media", {
        upload_id: uid,
        index: i,
        total: total,
        chunk: dataUri.slice(i * CHUNK, (i + 1) * CHUNK)
      });
      var fail = businessError(res);
      if (fail) { throw new Error(fail); }
    }
  }

  // 2026-12-14：替我想生成的图片 → 上传成附件挂在输入框，随「发送消息」发出。
  //   2026-12-15：which="group" 时挂群聊单角色输入框的附件；默认挂私聊附件。
  // ⚠️ 取消后的图后端根本不回（status 守卫丢弃），所以这里不会挂上已作废的图。
  async function attachGeneratedImage(imageBase64, which) {
    var raw = String(imageBase64 || "");
    if (!raw) { return; }
    var dataUri = raw.indexOf("data:") === 0 ? raw : ("data:image/png;base64," + raw);
    var isGroup = which === "group";
    var arr = isGroup ? state.groupSimpleAttach : state.privateAttach;
    if (arr.length >= MAX_ATTACH) {
      var err = isGroup ? showError : showPrivateError;
      err("一条消息最多带 " + MAX_ATTACH + " 张图，生成的图没能挂上。");
      return;
    }
    var uid = "up_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
    await pushUpload(uid, dataUri);
    state.localUploads[uid] = dataUri;
    arr.push({ upload_id: uid, dataUri: dataUri, name: "替我想-生成图.png" });
    renderAttachStrip(isGroup ? "group" : undefined);
    updateSubmitButtons();
  }

  // 2026-12-15：群聊标签式（多角色台词行）的替我想配图 → 挂到发起的那一行；
  //   与行内「选择图片」走同一个行图片数组（row.images），提交时随该行发出。
  async function attachGeneratedImageToRow(imageBase64, row) {
    var raw = String(imageBase64 || "");
    if (!raw || !row) { return; }
    var dataUri = raw.indexOf("data:") === 0 ? raw : ("data:image/png;base64," + raw);
    if (!row.images) { row.images = []; }
    if (row.images.length >= MAX_ATTACH) {
      showError("一行最多带 " + MAX_ATTACH + " 张图，生成的图没能挂上。");
      return;
    }
    var uid = "up_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
    await pushUpload(uid, dataUri);
    state.localUploads[uid] = dataUri;
    row.images.push({ upload_id: uid, dataUri: dataUri, name: "替我想-生成图.png" });
    renderScriptRows();
    updateSubmitButtons();
  }

  function bindAttachPicker(which) {
    // 2026-12-08：群聊单角色样式复用同一套上传流程，只是换成自己的按钮/数组/错误位
    var isGroup = which === "group";
    var btn = $(isGroup ? "attach-images-group" : "attach-images");
    var input = $(isGroup ? "group-attach-input" : "attach-input");
    if (!btn || !input) { return; }
    // ⚠️ 2026-12-13 修「选完图、缩略图不出现（跟没选一样）」：
    //    附件数组会被**整体换新**——发送成功后 submitPrivate 里
    //    `state.privateAttach = []`，切窗口/刷新时 loadPrivateDraft 里
    //    `state.privateAttach = d.attach`。bind 那一刻捕获的 arr 就此变成
    //    **孤儿数组**：push 进去没人读，renderAttachStrip 读的是新数组
    //    ⇒ 页面一张缩略图都不画。所以必须**每次现取**（与 renderAttachStrip
    //    里拖拽那个 getter 同款写法，那里早就踩过同一个坑）。
    function currentAttach() {
      return isGroup ? state.groupSimpleAttach : state.privateAttach;
    }
    var err = isGroup ? showError : showPrivateError;
    btn.addEventListener("click", function () { input.click(); });
    input.addEventListener("change", async function () {
      var files = Array.prototype.slice.call(input.files || []);
      input.value = "";
      for (var f = 0; f < files.length; f += 1) {
        var file = files[f];
        if (currentAttach().length >= MAX_ATTACH) {
          err("一条消息最多带 " + MAX_ATTACH + " 张图。");
          break;
        }
        if (!/^image\//.test(file.type)) { err("只能选图片文件。"); continue; }
        try {
          // eslint-disable-next-line no-await-in-loop（上传完一张再下一张，保序）
          var dataUri = await new Promise(function (resolve, reject) {
            var reader = new FileReader();
            reader.onload = function () { resolve(String(reader.result || "")); };
            reader.onerror = function () { reject(new Error("读文件失败")); };
            reader.readAsDataURL(file);
          });
          var uid = "up_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
          // eslint-disable-next-line no-await-in-loop
          await pushUpload(uid, dataUri);
          state.localUploads[uid] = dataUri;
          currentAttach().push({ upload_id: uid, dataUri: dataUri, name: file.name });
        } catch (error) {
          err("图片上传失败：" + error.message);
        }
      }
      trimLocalUploads();
      renderAttachStrip(which);
      updateSubmitButtons();
      if (isGroup) {
        var box = $("group-simple-text"); if (box) { box.focus(); }
      } else {
        // 2026-12-05「时刻战备」：选完图（对话框关闭）后焦点回到私聊文本框
        focusPrivateText();
      }
    });
  }

  // 本地暂存留最近 40 份就够（发送后时间线已用上，旧的可弃）；
  // 待发送的（privateAttach / 各剧本行 images 引用的）绝不删
  function trimLocalUploads() {
    var pendingIds = {};
    state.privateAttach.forEach(function (it) { pendingIds[it.upload_id] = 1; });
    state.groupSimpleAttach.forEach(function (it) { pendingIds[it.upload_id] = 1; });
    state.scriptRows.forEach(function (row) {
      (row.images || []).forEach(function (it) { pendingIds[it.upload_id] = 1; });
    });
    var kept = Object.keys(state.localUploads).filter(function (k) { return !pendingIds[k]; });
    if (kept.length > 40) {
      kept.slice(0, kept.length - 40).forEach(function (k) { delete state.localUploads[k]; });
    }
  }

  // 剧行「插入图片」（2026-11-29）：目标行点按钮时记在 scriptAttachTarget，
  // 选中的图上传后挂到该行 images，略缩图条显示在这一行下方。
  function bindScriptAttachPicker() {
    var input = $("script-attach-input");
    if (!input) { return; }
    input.addEventListener("change", async function () {
      var row = state.scriptAttachTarget;
      var files = Array.prototype.slice.call(input.files || []);
      input.value = "";
      if (!row) { return; }
      row.images = row.images || [];
      for (var f = 0; f < files.length; f += 1) {
        var file = files[f];
        if (row.images.length >= MAX_ATTACH) {
          showError("一行最多带 " + MAX_ATTACH + " 张图。");
          break;
        }
        if (!/^image\//.test(file.type)) { showError("只能选图片文件。"); continue; }
        try {
          // eslint-disable-next-line no-await-in-loop（上传完一张再下一张，保序）
          var dataUri = await new Promise(function (resolve, reject) {
            var reader = new FileReader();
            reader.onload = function () { resolve(String(reader.result || "")); };
            reader.onerror = function () { reject(new Error("读文件失败")); };
            reader.readAsDataURL(file);
          });
          var uid = "up_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
          // eslint-disable-next-line no-await-in-loop
          await pushUpload(uid, dataUri);
          state.localUploads[uid] = dataUri;
          row.images.push({ upload_id: uid, dataUri: dataUri, name: file.name });
        } catch (error) {
          showError("图片上传失败：" + error.message);
        }
      }
      trimLocalUploads();
      renderScriptRows();
      updateSubmitButtons();
    });
  }

  // 2026-12-26：Ctrl+V 把剪贴板里的图片贴进附件区 —— 覆盖三处输入框：
  //   ①私聊 #private-text → state.privateAttach
  //   ②群聊单角色 #group-simple-text → state.groupSimpleAttach
  //   ③群聊标签式 .script-text → 该行 row.images
  //   绑在 document 上做委托：标签式行重绘重建输入框也不会丢监听。
  //   只有剪贴板带图片文件才 preventDefault；纯文本粘贴原样走原生逻辑。
  //   上传通道完全复用「选择图片」（FileReader → pushUpload 分片 → upload_id 入数组）。
  function bindComposerPasteImages() {
    function collectImages(cd) {
      var out = [];
      if (!cd || !cd.items) { return out; }
      for (var i = 0; i < cd.items.length; i += 1) {
        var it = cd.items[i];
        if (it && it.kind === "file" && /^image\//.test(it.type || "")) {
          var f = it.getAsFile();
          if (f) { out.push(f); }
        }
      }
      return out;
    }
    function readDataUri(file) {
      return new Promise(function (resolve, reject) {
        var reader = new FileReader();
        reader.onload = function () { resolve(String(reader.result || "")); };
        reader.onerror = function () { reject(new Error("读文件失败")); };
        reader.readAsDataURL(file);
      });
    }
    document.addEventListener("paste", async function (e) {
      var t = e.target;
      if (!t || !t.tagName) { return; }
      var mode = "";
      var row = null;
      var err = showError;
      if (t.id === "private-text") { mode = "private"; err = showPrivateError; }
      else if (t.id === "group-simple-text") { mode = "group"; }
      else if (t.classList && t.classList.contains("script-text") && t.__scriptRow) {
        mode = "row"; row = t.__scriptRow;
      } else {
        return;   // 搜索框/配置框/其它弹窗不受影响
      }
      var files = collectImages(e.clipboardData);
      if (!files.length) { return; }   // 无图片 ⇒ 原生文本粘贴
      e.preventDefault();
      e.stopPropagation();

      function currentList() {
        if (mode === "private") { return state.privateAttach; }
        if (mode === "group") { return state.groupSimpleAttach; }
        row.images = row.images || [];
        return row.images;
      }
      var overLimitReported = false;
      for (var f = 0; f < files.length; f += 1) {
        var file = files[f];
        if (currentList().length >= MAX_ATTACH) {
          if (!overLimitReported) {
            err(mode === "row" ? "一行最多带 " + MAX_ATTACH + " 张图。" : "一条消息最多带 " + MAX_ATTACH + " 张图。");
            overLimitReported = true;
          }
          break;
        }
        try {
          // 上传完一张再下一张，保序（同 bindAttachPicker）
          var dataUri = await readDataUri(file);
          var uid = "up_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
          await pushUpload(uid, dataUri);
          // 上传期间该行被删除 ⇒ 不挂到孤儿行上
          if (mode === "row" && state.scriptRows.indexOf(row) < 0) { break; }
          state.localUploads[uid] = dataUri;
          currentList().push({ upload_id: uid, dataUri: dataUri, name: file.name || "粘贴图片.png" });
        } catch (error) {
          err("图片上传失败：" + (error && error.message ? error.message : String(error)));
        }
      }
      trimLocalUploads();
      if (mode === "row") {
        var hadFocus = document.activeElement === t;
        renderScriptRows();
        updateSubmitButtons();
        // renderScriptRows 重建节点会弄丢焦点；仅在焦点是被这次重建弄丢时归还原行
        if (hadFocus) {
          var active = document.activeElement;
          if (!active || active === document.body || !document.contains(active)) {
            var idx = state.scriptRows.indexOf(row);
            var rowEls = $("script-rows") ? $("script-rows").querySelectorAll(".script-row") : [];
            var target = null;
            for (var k = 0; k < rowEls.length; k += 1) {
              if (rowEls[k].dataset && String(rowEls[k].dataset.suggestIndex) === String(idx)) { target = rowEls[k]; break; }
            }
            if (!target && rowEls[idx]) { target = rowEls[idx]; }
            var box = target ? target.querySelector(".script-text") : null;
            if (box) { box.focus(); try { box.setSelectionRange(box.value.length, box.value.length); } catch (_) {} }
          }
        }
      } else {
        renderAttachStrip(mode === "group" ? "group" : undefined);
        updateSubmitButtons();
      }
    });
  }

  async function submitPrivate() {
    if (busyPrivate()) {
      showPrivateError("这一对正在等对方回复，换个角色或换个对象可以继续发。");
      return;
    }
    // ⚠️ **没聊过的角色对没有线程**：线程是账本里「已发生的私聊」聚合出来的
    //    （list_private_rooms 只查 private_* 前缀的段），而第一句话还没发出去
    //    ⇒ 拿「无线程」当发送门槛 = 死锁（实测：清过聊天记录后，所有角色
    //      都发不出第一句，提示「还没有麦麦Bot」）。
    //    ⇒ 真正的门槛是「选没选对象」；无线程时造一个空壳——
    //      real 模式后端 submit_private 会按同款公式自己建线程（private_<peer>_<speaker>），
    //      前端空壳只为让「选了对象」这道门槛成立，不参与落账。
    if (!state.currentPeerId) { showPrivateError("还没有麦麦Bot。"); return; }
    var thread = currentThread() || {
      thread_id: "private_" + state.currentPeerId + "_" + (state.privateSpeaker || ""),
      peer_member_id: state.currentPeerId,
      my_member_id: state.privateSpeaker || "",
      segments: []
    };

    var text = ($("private-text").value || "").trim();
    var attach = state.privateAttach.slice();
    if (!text && !attach.length) { showPrivateError("还没写要说什么。"); return; }
    var speakerId = state.privateSpeaker;
    if (!speakerId) { return; }   // 没选角色 ⇒ 发送窗已整体禁用，走不到这里
    var speaker = memberById(speakerId);

    var button = $("submit-private");
    button.disabled = true;
    try {
      var result = await enqueueAction("submit_private", {
        peer_member_id: state.currentPeerId,
        lines: [{
          speaker_member_id: speakerId,
          speaker: speaker ? speaker.display_name : "",
          text: text
        }],
        // 用户发图（2026-11-29）：顺序 = 图N（图前「[图N]」标号由后端打给麦麦）
        images: attach.map(function (it) { return it.upload_id; })
      });
      var failure = businessError(result);
      if (failure) { showPrivateError(failure); return; }
      clearPrivateError();
      sfx.play("action", .8);   // 2026-12-06：私聊发送消息成功
      markSuggestSent();        // 2026-12-12：发出后「再想想」变回「替我想」（仅当前流）
      $("private-text").value = "";
      $("private-text").style.height = "";   // 2026-12-08：大文本增高复位
      state.privateAttach = [];
      delete state.privateDraftsByPair[draftPrivateKey()];   // 这一对的草稿已送出
      renderAttachStrip();
      updateSubmitButtons();
      // 2026-12-05「时刻战备」：发完一条接着写，焦点回到私聊文本框
      focusPrivateText();
      // ⚠️ 真模式：私聊已真的递进对方 Bot 的专属私聊流 ⇒ 轮询账本线程等回复。
      if (result && result.stage === "real") {
        await pollPrivateReal(thread, result);
        return;
      }
      await playPrivate(thread, result);
    } catch (error) {
      showPrivateError("发送失败：" + error.message);
    } finally {
      button.disabled = false;
    }
  }

  async function playPrivate(thread, plan) {
    // 2026-12-06：轮次状态逐对存 ⇒ 这一轮绑死在发起时的「对方 × 我的角色」上，
    //   切走再回来都不串台，也不跟别的对抢 token。
    var peerId = state.currentPeerId;
    var myRoleId = state.privateSpeaker;
    var ps = privatePairState(peerId, myRoleId);
    var token = ++ps.token;
    var box = $("private-timeline");

    var segments = privateSegmentsOf(peerId, myRoleId);
    var segment = {
      seq: nextSeq(segments),
      kind: "normal",
      voided: false,
      // 分隔符的日期后缀（2026-12-01）：私聊本地段同样先带时刻。
      created_at: nowStamp(),
      messages: []
    };
    insertSegment(segments, segment);
    var index = segments.indexOf(segment);
    renderPrivate();
    var wraps = $("private-timeline").querySelectorAll(".segment");
    var wrap = wraps[index] || null;

    (plan.lines || []).forEach(function (line) {
      var message = {
        message_id: "pv_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
        speaker_member_id: line.member_id,
        speaker_name: line.display_name,
        speaker_kind: line.kind,
        kind: "line",
        content: line.text,
        time: nowClock()
      };
      segment.messages.push(message); bumpSegRender(segment);
      if (wrap && wrap.isConnected) { appendMessageRow(wrap, message); }
    });
    // 用户发图（2026-11-29）：按「图1、图2…」顺序一图一行（emoji_kind=image
    // ⇒ 160px 压缩 + 点图放大，与图片气泡同款；表情包才 100px 不放大）。
    // 数据用本地暂存（localUploads）——大图不回传，避免顶爆 512 KiB 响应。
    (plan.images || []).forEach(function (im, i) {
      var local = state.localUploads[im.upload_id] || "";
      if (!local) { return; }
      var who = memberById(state.privateSpeaker) || {};
      var message = {
        message_id: "pv_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
        speaker_member_id: who.member_id || "",
        speaker_name: who.display_name || "",
        speaker_kind: who.kind || "user_role",
        kind: "line",
        content: "（图" + (i + 1) + "）",
        emoji_data: local,
        emoji_kind: "image",
        time: nowClock()
      };
      segment.messages.push(message); bumpSegRender(segment);
      if (wrap && wrap.isConnected) { appendMessageRow(wrap, message); }
    });
    scrollToBottom(box);

    var turn = {
      thread_id: thread.thread_id,
      // 2026-12-06：补上归属（mock 路径原来没有 ⇒ 逐对存之后认不出是哪一对）
      peer_member_id: peerId,
      my_member_id: myRoleId,
      peer_name: plan.peer_name,
      seed: plan.seed,
      ordered: (plan.plan || []).map(function (item) { return item.display_name; }),
      started_at: Date.now()
    };
    ps.turn = turn;
    syncStopPrivateTurnButton();
    renderPrivateTurnState();
    startPrivateElapsedTimer();

    for (var i = 0; i < (plan.plan || []).length; i += 1) {
      if (token !== ps.token) { return; }
      var item = plan.plan[i];
      var waiter = waitingRow(item.display_name);
      if (wrap && wrap.isConnected) { wrap.appendChild(waiter); }
      scrollToBottom(box);

      var deadline = Date.now() + item.delay_seconds * 1000 / state.speed;
      await waitUntil(deadline, token, "private", peerId, myRoleId);
      if (token !== ps.token) { return; }

      if (waiter.parentNode) { waiter.parentNode.removeChild(waiter); }
      (item.lines || []).forEach(function (line) {
        var message = {
          message_id: "pv_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
          speaker_member_id: item.member_id,
          speaker_name: item.display_name,
          speaker_kind: item.kind,
          kind: line.kind,
          content: line.content,
          // mock 假媒体（2026-11-29）：图片/语音透传给气泡渲染
          emoji_data: line.emoji_data || "",
          emoji_kind: line.emoji_kind || "",   // "emoji"=表情包 / "image"=图片
          voice_data: line.voice_data || "",
          emoji_ref: line.emoji_ref || "",
          emoji_chunks: line.emoji_chunks || 0,
          voice_ref: line.voice_ref || "",
          voice_chunks: line.voice_chunks || 0,
          time: nowClock()
        };
        segment.messages.push(message); bumpSegRender(segment);
        if (wrap && wrap.isConnected) { appendMessageRow(wrap, message); }
      });
      renderPrivateTurnState();
      updatePrivateElapsed();
      scrollToBottom(box);
    }

    finishPrivateTurn(token, null, peerId, myRoleId);
  }

  function waitingRow(name) {
    var row = document.createElement("div");
    row.className = "msg kind-waiting";

    var avatar = document.createElement("div");
    avatar.className = "avatar is-pending";
    avatar.textContent = "…";
    row.appendChild(avatar);

    var main = document.createElement("div");
    main.className = "msg-main";

    var head = document.createElement("div");
    head.className = "msg-head";
    var label = document.createElement("span");
    label.className = "name";
    label.textContent = name;
    head.appendChild(label);
    var tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = "麦麦 Bot";
    head.appendChild(tag);
    main.appendChild(head);

    var bubble = document.createElement("div");
    bubble.className = "bubble dots";
    bubble.textContent = "等待" + name + "接话";
    main.appendChild(bubble);

    row.appendChild(main);
    return row;
  }

  // 用墙上时钟算截止时间，而不是「数 tick」：
  // 标签页切到后台时浏览器会把定时器降频到 1Hz，数 tick 会让节奏严重走样；
  // 按时间戳算，切回来时会直接补上落后的那一段。
  // scope 决定用哪个 token 判定「这一轮被取消了」——
  // 群聊用 turnToken，私聊用 privateTurnToken，两个不能混。
  function waitUntil(deadline, token, scope, peerId, myRoleId) {
    return new Promise(function (resolve) {
      var timer = setInterval(function () {
        // 2026-12-06：私聊的取消 token 逐对存（对 A 等待不会取消对 B 的等待）
        var alive = scope === "private"
          ? token === privatePairState(peerId, myRoleId).token
          : token === state.turnToken;
        if (!alive) { clearInterval(timer); resolve(); return; }
        if (Date.now() >= deadline) { clearInterval(timer); resolve(); }
      }, 250);
    });
  }

  function clearActiveTurn(turnId) {
    // ⚠️ 非阻塞：本轮收尾不该卡在账本写入上；失败也无所谓
    //    （后端 bootstrap 有「在途 + 5 分钟」双判据兜底）。
    if (!turnId) { return; }
    enqueueAction("clear_active_turn", { turn_id: turnId }).catch(function () {});
  }

  // ⚠️ 异常/超时判定（2026-11-28 用户拍板）：
  //    - 中断（Bot 缺人 / 上游错误）⇒ 提示点「回到此处」重试，并持续锁定该窗口；
  //    - 超时（思考慢、没错误）⇒ 提示仍是「等待中…自己查聊天流/日志」，同样持续锁定。
  //    两者都**不解锁**，直到用户点「回到此处」截断剧情（confirmTruncate 成功时清锁）。
  function groupAbortNote() {
    return "本轮异常中断，部分角色没有接话（剧情已残缺）。请点聊天流里对应幕的「回到此处」重试；在此之前不能发送新消息。";
  }
  function groupTimeoutNote() {
    return "等待中——麦麦思考超时，尚未回复。请到聊天流或日志查找原因；也可点「回到此处」重试。";
  }
  function privateAbortNote() {
    return "本轮异常中断，对方没有接话（剧情已残缺）。请点聊天流里对应幕的「回到此处」重试；在此之前不能发送新消息。";
  }
  function privateTimeoutNote() {
    return "等待中——对方思考超时，尚未回复。请到聊天流或日志查找原因；也可点「回到此处」重试。";
  }
  // 有上游错误报告（429/5xx 等）⇒ 中断；否则 ⇒ 超时
  function hadUpstreamError() {
    return (state.errors || []).length > 0;
  }

  // ★ 2026-12-10：本轮「该回的 Bot 一个都没回」⇒ 在聊天窗标题行右侧弹一条
  //   友好人话（不暴露 HTTP 码/路径/服务商，不让用户以为是代码坏了）。
  //   ⚠️ 只做提示，不改判定：turnLock / 冻结 / 收尾逻辑全部原样。
  function showReplyMissNotice(isPrivate, upstream) {
    var box = $(isPrivate ? "private-script-error" : "script-error");
    var text = upstream
      ? (isPrivate
          ? "对方这边暂时没能接上话，换个说法再试一次就好。"
          : "麦麦这边暂时没能接上话，换个说法再试一次就好。")
      : (isPrivate
          ? "对方这次想得有点久，还没回；稍等一下或换个说法都行。"
          : "麦麦这次想得有点久，还没回；稍等一下或换个说法都行。");
    // 留 30 秒：这是「为什么她没出声」的解释，用户通常要回头看一眼。
    setNotice(box, "err", text, "reply_miss", 30000);
  }

  // ★ 2026-12-05 用户报「停止本轮 / 已等待没按房间隔离」：
  //   房间 A 起的轮次，切到房间 B 仍然看得见 A 的「停止本轮」按钮和「已等待 1.2s」。
  //   根因：state.turn / state.lastTurn 是**全局单例**，而
  //   ① $("stop-turn").hidden 只在起轮/收尾时改，切房间从不重算；
  //   ② renderTurnState 直接画 state.turn || state.lastTurn，不看 room_id。
  //   现在两处都按「轮次所属房间 === 当前房间」过滤；切房间时重算。
  function turnBelongsHere(turn) {
    return !!(turn && turn.room_id && turn.room_id === state.currentRoomId);
  }

  // 「停止本轮」按钮只属于起轮的那个房间。
  function syncStopTurnButton() {
    var btn = $("stop-turn");
    if (!btn) { return; }
    // ★ 2026-12-10：除了本地正在起的轮，还要认「从账本恢复出来的在途轮」——
    //   后者按房间存，刷新/重启/切房间回来照样在。
    var inFlightHere = !!(state.currentRoomId && state.roomTurns[state.currentRoomId]);
    // 2026-12-12：房间流「替我想」进行中 ⇒ 也带出这个按钮（语义=停止替我想）
    btn.hidden = !(turnBelongsHere(state.turn) || inFlightHere);
    syncFreezeUi();   // 2026-12-06：按钮出现/消失 ⇒ 冻结态跟着开/关
  }

  // 当前房间「要停的那轮」：本地刚起的优先，否则取账本恢复的。
  // 停止/计时都走这里 ⇒ 恢复出来的按钮点下去真的会通知后端取消。
  function activeTurnForCurrentRoom() {
    if (turnBelongsHere(state.turn)) { return state.turn; }
    var rid = String(state.currentRoomId || "");
    return rid ? (state.roomTurns[rid] || null) : null;
  }

  // ★ 2026-12-05：私聊「停止本轮」也要认主 —— 轮次属于「某一对私聊」
  //   （peer + 我的角色），切对象/切角色后必须隐藏，别跑到别人的窗口里。
  // ★ 2026-12-06：轮次状态改成**逐对存**（state.privateTurns）⇒ 这里直接取
  //   「当前这一对」的在途轮次；切走再回来时它还在，按钮也就还在。
  function syncStopPrivateTurnButton() {
    var btn = $("stop-private-turn");
    if (!btn) { return; }
    // 2026-12-12：私聊流「替我想」进行中 ⇒ 也带出这个按钮（语义=停止替我想）
    var suggestingHere = suggestIsPrivate() && suggestThinking();
    btn.hidden = !(currentPrivatePair().turn || suggestingHere);
    syncFreezeUi();   // 2026-12-06：同上
  }

  /* ── 冻结操作（2026-12-06 用户要求）──────────────────────────────
     「停止本轮」按钮可见 = 这个窗口正在等 Bot 回复 ⇒ 把会**写数据**的入口
     冻住，免得用户又跑去点别的写入操作，把正在跑的这一轮搅乱、放大 bug。
     冻结到「停止本轮」消失为止（群聊 state.turn 清空 / 私聊那一对的 turn 结束）。

     判据与按钮可见性共用同一份归属判据（群聊 turnBelongsHere / 私聊逐对状态），
     所以不会出现「按钮没了但还在冻」或「按钮在却没冻」的错位。

     冻结范围（按用户原话「对应聊天窗口（房间窗口选中的房间）」）：
       群聊这一轮在跑 ⇒ ①群聊「时光机」②群聊时间线的「回到此处」
                          ③群员窗口（整个窗口）④房间窗口当前选中的那一行
       私聊这一轮在跑 ⇒ ①私聊「时光机」②私聊时间线的「回到此处」

     ⚠️ 房间列表的**房间名仍可点**（只锁行内的改名/导出/删除）：
        列表必须能切房间，否则用户被锁死在当前房间出不来
        （本文件既有原则：「列表始终可点，才能切到别的 Bot 逃离禁用态」）。 */
  function freezeGroup() {
    // ★ 2026-12-10：恢复出来的在途轮同样算「这一轮还在等」⇒ 一并冻住写操作。
    // 2026-12-12：房间流「替我想」进行中也冻住（停止按钮语义=停止替我想）
    return turnBelongsHere(state.turn) || !!(state.currentRoomId && state.roomTurns[state.currentRoomId]);
  }
  function freezePrivate() {
    // 2026-12-06：逐对存 ⇒ 取「当前这一对」的在途轮次
    // 2026-12-12：私聊流「替我想」进行中也冻住
    return !!currentPrivatePair().turn || (suggestIsPrivate() && suggestThinking());
  }

  // 冻结/解冻一组控件：冻结时记下它原本的 disabled 状态，解冻时原样还回去
  //（免得把「上移」这类本来就该禁用的按钮误开）。
  function setFrozen(els, frozen) {
    for (var i = 0; i < els.length; i += 1) {
      var el = els[i];
      if (frozen) {
        if (el.getAttribute("data-freeze-was-disabled") === null) {
          el.setAttribute("data-freeze-was-disabled", el.disabled ? "1" : "0");
        }
        el.disabled = true;
        el.classList.add("is-frozen");
      } else {
        var was = el.getAttribute("data-freeze-was-disabled");
        if (was !== null) {
          el.disabled = was === "1";
          el.removeAttribute("data-freeze-was-disabled");
        }
        el.classList.remove("is-frozen");
      }
    }
  }

  // 时间线里的「回到此处」+ 截断确认气泡里的「抹除剧情 / 重放剧情」
  // ⚠️ 只冻「回到此处」（.beat-jump），**不冻**置灰幕的折叠开关（.beat-fold）
  //    —— 折叠只是本地显示切换，不是写入操作。
  function applyFreezeToTimeline(boxId, frozen) {
    var box = $(boxId);
    if (!box) { return; }
    var jumps = box.querySelectorAll("button.beat-jump:not(.beat-fold)");
    for (var i = 0; i < jumps.length; i += 1) {
      jumps[i].disabled = frozen;
      jumps[i].classList.toggle("is-frozen", frozen);
      jumps[i].title = frozen
        ? "等回复结束再操作"
        : "点开详情，可把剧情拉回这里";
    }
    // 「抹除剧情 / 重放剧情」是写入 ⇒ 冻；「取消」只收起气泡 ⇒ 不冻
    var acts = box.querySelectorAll(".tc-actions button:not([data-tc-safe])");
    for (var j = 0; j < acts.length; j += 1) {
      acts[j].disabled = frozen;
      acts[j].classList.toggle("is-frozen", frozen);
    }
  }

  // 底栏按钮显隐唯一汇总点（2026-12-10 停止本轮独占 + 2026-12-14 注入旁白规则）。
  // 由 syncFreezeUi 和 updateSubmitButtons 共同调用，避免多处写 el.hidden 互相覆盖。
  // ★ 2026-12-12 修复：suggest-beat / suggest-private **不进 exclusive**。
  //   这两个按钮 HTML 默认 hidden，由 updateSuggestButtons 按 puppet 显示；
  //   exclusive 用 stopExclusiveBase 记住「初始 hidden=1」⇒ 之后每次都把它藏回去
  //   ⇒ 用户看到「替我想」永远不出现。thinking 态的隐藏交给 syncSuggestUi 直接处理。
  function syncComposerExclusive() {
    var groups = [
      { foot: $("composer"),   stop: $("stop-turn"),         scope: "group",   ids: ["add-line", "submit-beat", "time-machine-btn", "attach-images-group"] },
      { foot: $("composer-private"), stop: $("stop-private-turn"), scope: "private", ids: ["submit-private", "time-machine-private-btn", "attach-images"] }
    ];
    groups.forEach(function (g) {
      if (!g.foot || !g.stop) { return; }
      // 停止按钮的显隐由冻结态自己算，不读它「当前」hidden（否则同步顺序会漏隐藏发送消息）。
      var stopVisible = g.scope === "group"
        ? (turnBelongsHere(state.turn)
          || !!(state.currentRoomId && state.roomTurns[state.currentRoomId]))
        : (!!currentPrivatePair().turn || (suggestIsPrivate() && suggestThinking()));
      g.stop.hidden = !stopVisible;
      g.ids.forEach(function (id) {
        var el = $(id);
        if (!el) { return; }
        if (el.dataset.stopExclusiveBase === undefined) {
          el.dataset.stopExclusiveBase = el.hidden ? "1" : "0";
        }
        var baseHidden = el.dataset.stopExclusiveBase === "1";
        // ★ 2026-12-28：「没内容就隐藏」改为「没内容就禁用」——「发送消息」常显，
        //   空内容/在途轮由 updateSubmitButtons 的 beatButton.disabled 统一管，
        //   不再写 el.hidden（否则切私/群聊拨片后按钮被误藏、输入内容才冒出来）。
        //   保留：任一消息标签的「替我想」执行中 ⇒ 收起「注入旁白」。
        if (g.scope === "group" && id === "time-machine-btn" && groupTagSuggestThinking()) { baseHidden = true; }
        el.hidden = stopVisible ? true : baseHidden;
      });
    });
  }

  // 冻结态总开关：所有「停止本轮」出现/消失的路径都会走到这里。
  function syncFreezeUi() {
    refreshReplayDisabled();   // 2026-12-06：全禁言时禁用重放（任何冻结态同步都刷一次）
    syncSuggestExclusive();    // 2026-12-13：等待回复 ⇄ 替我想 互相隐藏
    var groupFrozen = freezeGroup();
    var privateFrozen = freezePrivate();

    syncComposerExclusive();   // 2026-12-14：停止本轮独占 + 注入旁白显隐统一走这里

    // ① 时光机（窗口级）：禁按钮；面板正好开着就收掉（生成剧情也是写入操作）
    var tmGroup = $("time-machine-btn");
    if (tmGroup) {
      // 2026-12-06：全禁言也要禁（原来只算冻结/无房间，会把 updateWindowDisabled 的禁用覆盖掉）
      tmGroup.disabled = groupFrozen || !currentRoom() || roomAllBotsMuted();
      tmGroup.classList.toggle("is-frozen", groupFrozen);
      tmGroup.title = groupFrozen
        ? "等回复结束再用"
        : "写一段旁白推进剧情，可指定时间";
    }
    var tmPrivate = $("time-machine-private-btn");
    if (tmPrivate) {
      tmPrivate.disabled = privateFrozen;
      tmPrivate.classList.toggle("is-frozen", privateFrozen);
      tmPrivate.title = privateFrozen
        ? "等回复结束再用"
        : (peerInGroup(state.currentPeerId)
          ? "已入群，剧情时间由群聊统一控制"
          : "写一段旁白推进剧情，可指定时间");
    }
    if (state.tmOpen === "group" && groupFrozen) { closeTimeMachine(); }
    else if (state.tmOpen === "private" && privateFrozen) { closeTimeMachine(); }

    // ② 时间线里的「回到此处」（含截断气泡里的抹除/重放）
    applyFreezeToTimeline("timeline", groupFrozen);
    applyFreezeToTimeline("private-timeline", privateFrozen);

    // ③ 群员窗口（整个窗口）
    var members = $("panel-members");
    if (members) {
      members.classList.toggle("is-frozen", groupFrozen);
      setFrozen(members.querySelectorAll("button, input, select, textarea"), groupFrozen);
      if (groupFrozen) {
        members.title = "等回复结束再操作群员";
      } else if (!currentRoom()) {
        members.title = "先创建房间";
      } else {
        members.title = "";
      }
    }

    // ④ 房间窗口当前选中的那一行（只锁行内写入按钮，房间名仍可点 ⇒ 还能切房间）
    var list = $("roomlist");
    if (list) {
      var currentRow = list.querySelector("li.is-current");
      if (currentRow) {
        currentRow.classList.toggle("is-frozen", groupFrozen);
        setFrozen(currentRow.querySelectorAll("button, input"), groupFrozen);
      }
    }
  }

  function finishTurn(token, note) {
    if (token !== state.turnToken) { return; }
    // ★ 2026-12-05：收尾提示只给「起轮的那个房间」—— 用户可能已经切走了，
    //   全局收尾不该把 A 房间的结论写到 B 房间的状态条上。
    var here = turnBelongsHere(state.turn);
    var finishedRoom = state.turn ? String(state.turn.room_id || "") : "";
    if (state.turn) {
      state.turn.final_elapsed = (Date.now() - state.turn.started_at) * state.speed / 1000;
      state.turn.finalized_at = Date.now();   // 2026-12-08：结算时刻，5 秒后状态条自动消失
      state.lastTurn = state.turn;
      clearActiveTurn(state.turn.turn_id);
    }
    // ★ 2026-12-13：恢复出来的轮也按 roomTurns 存了一份，收尾必须一起清。
    //   否则 Bot 已经回复完，切走再回来仍看到「停止本轮」、底部按钮全被藏。
    if (finishedRoom && state.roomTurns[finishedRoom]) { delete state.roomTurns[finishedRoom]; }
    state.turn = null;
    if (state.elapsedTimer) { clearInterval(state.elapsedTimer); state.elapsedTimer = null; }
    syncStopTurnButton();
    renderTurnState(here ? (note || "本轮结束。") : null);
    updateSubmitButtons();   // 等完了 ⇒ 解锁当前房间
  }

  function stopTurn() {
    // 2026-12-12：房间流「替我想」进行中 ⇒ 这个「停止本轮」= 停止替我想（停傀儡Bot，不停麦麦Bot）
    // 标签式：停止走行内「放弃想」；输入框式（单角色）：suggest 轮写进了 state.turn，
    // 这里必须分流到 stopSuggest，绝不能拿它去调后端 stop_turn（会误停真实接话）。
    if (!suggestIsTagStyle() && !suggestIsPrivate() && state.turn && state.turn.suggest) {
      stopSuggest(); return;
    }
    // ★ 2026-12-10：恢复出来的在途轮也要能停（「永远能点停止本轮」）。
    var target = activeTurnForCurrentRoom();
    if (!target) { return; }
    // ⚠️ 2026-12-07：**必须通知后端**——以前这里只复位 UI，账本里的在途投递
    //   还在悬着（波次门控照旧等着），用户以为叫停了、其实这一轮还在跑。
    //   现在插件不再有「等太久就放弃」的保险丝 ⇒ 叫停只能靠这个按钮。
    //   ★ F-17：叫停失败不能再无条件说「已停止」——后端在途单还在，
    //   下次刷新会重新冒出等待条。失败要显式提示，并把状态条文案改成不确定口径。
    var stopNote = "本轮已手动停止。";
    function _stopTurnFailed(error) {
      var _why = error && error.message ? error.message : String(error || "未知错误");
      stopNote = "前端已复位，但叫停后端失败：" + _why + "；请刷新确认。";
      showError("叫停失败，后端可能仍在回复：" + _why);
      renderTurnState(stopNote);
    }
    try {
      var _stopResult = enqueueAction("stop_turn", { room_id: state.currentRoomId });
      if (_stopResult && typeof _stopResult.catch === "function") {
        _stopResult.catch(_stopTurnFailed);
      } else if (_stopResult === false) {
        _stopTurnFailed(new Error("桥不可用"));
      }
    } catch (e) { _stopTurnFailed(e); }
    // ★ 2026-12-05：只允许停「当前房间」的轮次（按钮已按房间隐藏，这里再兜一道，
    //   防旧 Tab / 直接调函数把别的房间的轮次停掉）。
    //   2026-12-10：target 已由 activeTurnForCurrentRoom() 按当前房间认领 ⇒ 这里直接用它。
    clearActiveTurn(target.turn_id);
    state.turnToken += 1;
    if (state.elapsedTimer) { clearInterval(state.elapsedTimer); state.elapsedTimer = null; }
    var box = $("timeline");
    var waiting = box.querySelectorAll(".kind-waiting");
    for (var i = 0; i < waiting.length; i += 1) { waiting[i].remove(); }
    // 手动停止 ⇒ 耗时在停止那一刻定格（同上）
    target.final_elapsed = (Date.now() - target.started_at) * state.speed / 1000;
    target.finalized_at = Date.now();   // 结算时刻，5 秒后状态条自动消失
    state.lastTurn = target;
    if (state.turn === target) { state.turn = null; }
    // ★ 2026-12-10：同时清掉恢复出来的那份 ⇒ 按钮立刻消失、下次刷新也不会再冒出来
    //   （后端已取消在途单，下一轮 bootstrap 就不会再给这个房间）。
    var rid = String(state.currentRoomId || "");
    if (rid && state.roomTurns[rid] === target) { delete state.roomTurns[rid]; }
    syncStopTurnButton();
    renderTurnState(stopNote);
    updateSubmitButtons();   // 手动停止 ⇒ 解锁
  }

  function renderTurnState(note) {
    var box = $("turnstate");
    // ★ 2026-12-05：按房间过滤 —— 别的房间的轮次/上一轮不画到当前房间的状态条。
    var turn = state.turn || state.lastTurn;
    if (!turnBelongsHere(turn)) { turn = null; }
    // ★ 2026-12-13：iframe 重建后只恢复了 roomTurns（没有 active_turn 快照）时，
    //   也要把这一轮的「已等待 X.Xs」画出来，不能只剩一个光秃秃的停止按钮。
    if (!turn && state.currentRoomId && state.roomTurns[state.currentRoomId]) {
      turn = state.roomTurns[state.currentRoomId];
    }
    // ★ 2026-12-13：顶部 turnstate 只给「发送消息」的在途/结算轮用。
    //   替我想的等待中已移到消息标签内部（群聊 .script-row / 输入框式 foot），
    //   这里绝不接 groupSuggestTurnHere()，否则又变成发送消息那套顶部等待。
    // 2026-12-08：结算态（无在途 turn、有 lastTurn）显示 5 秒后自动消失
    if (!state.turn && turn && turn.finalized_at && Date.now() - turn.finalized_at >= 5000) {
      state.lastTurn = null;
      turn = null;
    }
    if (turn && !state.turn && turn.finalized_at) {
      var remain = 5000 - (Date.now() - turn.finalized_at);
      if (state.turnstateFadeTimer) { clearTimeout(state.turnstateFadeTimer); }
      state.turnstateFadeTimer = setTimeout(function () {
        state.turnstateFadeTimer = null;
        renderTurnState();
      }, remain);
    }
    if (!turn && !note) { box.hidden = true; state.elapsedNode = null; return; }
    box.hidden = false;
    // 2026-12-08：「停止本轮」已移到 composer-foot（注入旁白左边），
    // 不再由 turnstate 托管——这里只清空等待提示，不再 insertBefore 把按钮抢回来。
    box.innerHTML = "";
    state.elapsedNode = null;
    if (turn) {
      // ★ 2026-12-07 终版：按「用户有没有勾接话人」决定——
      //   勾了人 = 我要指定谁接话、不要随机 ⇒ 策略无意义，不显示；
      //   一个没勾 = 让系统按房间 Bot 随机 ⇒ 策略照旧显示（原口径 Bot 数≥2）。
      //   ⚠️ expected 不能用：没勾选时后端也会把在场 Bot 全填进 expected。
      var _picked = state.speakerOrder && state.speakerOrder.length > 0;
      var _showStrategy = !_picked && botMembers().length >= 2;
      if (_showStrategy) {
        var _strategyText = turn.formation_label
          ? ("调度：" + turn.formation_label)
          : (turn.strategy_label || "");
        if (_strategyText) { addState(box, "策略", _strategyText); }
      }
      // 「沉默」项保留：FR-09 要求沉默只在调试面板体现，不进时间线。
      // ★ 2026-12-06：等待中按墙上时钟现算（原来写死 0 ⇒ 切回房间先闪一下 0.0s）
      var _gDone = turn.final_elapsed !== undefined;
      var _gSecs = _gDone
        ? turn.final_elapsed
        : (Date.now() - turn.started_at) * state.speed / 1000;
      state.elapsedNode = addState(box, "已等待", _gSecs.toFixed(1) + "s");
      if (turn.silenced && turn.silenced.length) {
        addState(box, "沉默（不进时间线）", turn.silenced.join("、"));
      }
    }
    // ⚠️ 收尾提示（㉞）：本轮结束/异常的说明要显示在状态条里 ——
    //    ㉜ 精简时把「说明」项删了，但那是常驻的「已递话，等麦麦接话……」，
    //    这里的收尾结论（正常/异常）是用户要的，必须露出来。
    // ⚠️ 异常/超时锁定期间，即使无参重绘（切房间/重载）也要把提示留在状态条上。
    //    ★ 2026-12-05：turnLock 本来就带 room_id 判据，天然按房间隔离。
    var shownNote = note;
    if (!shownNote && state.turnLock && state.turnLock.room_id === state.currentRoomId) {
      shownNote = state.turnLock.note;
    }
    if (shownNote) {
      var noteNode = document.createElement("span");
      noteNode.className = "turn-note";
      noteNode.textContent = shownNote;
      box.appendChild(noteNode);
    }
  }

  function updateElapsed() {
    // 顶部的「已等待」只属于真实发送消息轮（本地 turn 或账本恢复的 roomTurns）。
    var realTurn = turnBelongsHere(state.turn)
      ? state.turn
      : (state.currentRoomId ? (state.roomTurns[state.currentRoomId] || null) : null);
    if (state.elapsedNode && realTurn) {
      var scaled = (Date.now() - realTurn.started_at) * state.speed / 1000;
      state.elapsedNode.textContent = scaled.toFixed(1) + "s";
    }
    // 替我想的等待中在自己的消息标签/foot 里跳秒。
    updateSuggestWaitBadge();
  }

  // 某轮有没有真回复：发起轮询和「重载后的恢复轮询」共用同一套判据，
  // 否则会出现「麦麦已经回了、前端却因为没人在轮询而一直锁着发送框」。
  // ★ 按发起时那一对 + 那一幕定位，不读当前选择 ⇒ 切走/重载都不串台。
  function privateTurnReplyOf(peerId, myRoleId, segmentId) {
    var segs = privateSegmentsOf(peerId, myRoleId);
    var target = String(segmentId || "");
    var last = target
      ? (segs.find(function (s) { return s.segment_id === target; }) || null)
      : (segs.length ? segs[segs.length - 1] : null);
    var messages = (last && last.messages) || [];
    // ⚠️ 只把「真正的角色台词」当回复：排除 F2 种子消息（插件投的中性占位，
    //    collector 通常已跳过它，这里再兜一道，避免它提前收尾）。
    // ⚠️ 裸图也算「说完」（2026-12-01 用户拍板）：收尾判定只认「有没有 reply」，
    //    不再藏任何「多等一会儿」的被动机制；迟到的文字说明由 8 秒兜底刷新补上。
    var hasRealReply = messages.some(function (m) {
      return m.kind === "reply" && !isImageOnlyMessage(m)
        && m.content !== "（剧情时间已更新）";
    });
    var hasImageReply = messages.some(isGeneratedImageReply);
    var hasMediaFailure = messages.some(function (m) {
      return m.kind === "reply" && isMediaFailureMessage(m);
    });
    // ★ 2026-12-16：后端 3 分钟超时会写一条 timeout_<delivery_id> 的 narrator。
    //   前端要把它当这一轮的终止信号，否则发送框会一直锁到前端自己的 300s 封顶。
    var timeoutNotice = "";
    messages.some(function (m) {
      if (!m || m.kind !== "narrator") { return false; }
      if (String(m.message_id || "").indexOf("timeout_") !== 0) { return false; }
      timeoutNotice = String(m.content || "").trim()
        || "超过等待时间，本次发送已终止；若 Bot 稍后补回，仍会显示在时间线。";
      return true;
    });
    return {
      hasRealReply: hasRealReply, hasImageReply: hasImageReply,
      hasMediaFailure: hasMediaFailure, timeoutNotice: timeoutNotice
    };
  }

  // ⚠️ 真模式私聊：台词已递进对方 Bot 的专属私聊流，回复由她异步产生
  //    ⇒ 轮询账本线程直到出现回复（清私有缓存让 segmentsOf 从最新 thread.segments 重建）。
  // ★ 2026-12-06：轮询**绑死在发起时的那一对**（peer × 我的角色）——
  //    原来它读的是「当前选择」的线程，用户切走期间就去看别人的线程了 ⇒
  //    轮到别人的旧回复就把这一轮误判成结束。现在按对读，切走也只看自己那条。
  async function pollPrivateReal(thread, plan) {
    var peerId = state.currentPeerId;
    var myRoleId = state.privateSpeaker;
    var ps = privatePairState(peerId, myRoleId);
    var token = ++ps.token;
    ps.turn = {
      peer_member_id: peerId,
      my_member_id: myRoleId,
      started_at: Date.now(),
      index: 0,
      real: true,
      segment_id: String(plan.segment_id || ""),
      // ★ 2026-12-10：起轮快照「这轮要不要等图片」⇒ 切窗口/偏好刷新不改判
      want_image: privateWantImage(peerId, myRoleId)
    };
    syncStopPrivateTurnButton();
    renderPrivateTurnState();   // 等待中只显示「已等待 X.Xs」（用户拍板 2026-11-27）
    startPrivateElapsedTimer();
    updateSubmitButtons();   // 开始等 ⇒ 锁住这一对的发送框
    // ★ 2026-12-16：封顶改用 [plugin].private_reply_timeout_seconds（默认 180 秒），
    //   和后端「超时终止在途 + 友好提示」同一口径；1 秒一轮，回显更快。
    //   回显延迟 = 采集器(≤1s) + 本轮询(≤1s) ≈ 2 秒内。
    var deadline = Date.now() + botReplyTimeoutMs() / Math.max(state.speed || 1, 0.1);
    var _imgWaitSince = 0;
    var timeoutNote = "";
    while (token === ps.token && Date.now() < deadline) {
      // 2026-12-24：不再清整个私聊时间线缓存（会丢分页历史）；等待期只拉
      // 发起时那一对的时间线增量，不再每秒重拉 private_threads 元数据。
      await refreshPrivateReplyTimeline(peerId, myRoleId);
      // 2026-12-06：读**发起时那一对**的线程（不是「当前选择」的那一对）⇒
      //   用户切走期间也不会把别人的旧回复当成这一轮的回复（判据见 privateTurnReplyOf）。
      // 只验本次提交打开的幕；旧幕已经有文字/图片，不能被当成本次回复。
      var targetSegmentId = String((ps.turn || {}).segment_id || "");
      var reply = privateTurnReplyOf(peerId, myRoleId, targetSegmentId);
      var hasRealReply = reply.hasRealReply;
      if (reply.timeoutNotice) { timeoutNote = reply.timeoutNotice; break; }
      if (hasRealReply) {
        var wantImage = ps.turn && ps.turn.want_image !== undefined
          ? !!ps.turn.want_image : true;
        // 回复链收口的必要条件：文字/语音回复已出现；若本轮起轮时开图，
        // 还需纯图片气泡已入账。图片先到只记录，不结束等待。
        if (!wantImage || reply.hasImageReply || reply.hasMediaFailure) { break; }
        if (!_imgWaitSince) { _imgWaitSince = Date.now(); }
        if (Date.now() - _imgWaitSince >= IMAGE_REPLY_GRACE_MS) { break; }
      }
      await new Promise(function (resolve) { setTimeout(resolve, 1000); });
    }
    // 等待收口后补一次线程元数据刷新（替代等待期间每秒重拉），保持排序/末条时间最新。
    if (token === ps.token) { await loadPrivateThreads(false, true); }
    if (token !== ps.token) { return; }
    // ★ 2026-12-16：后端已按配置秒数收口在途并写入友好提示 ⇒ 前端直接结束等待，
    //    不再自己再挂一个「等待中」锁，也不把迟到回复算成正常收尾。
    if (token === ps.token && timeoutNote) {
      ps.lock = null;
      finishPrivateTurn(token, timeoutNote, peerId, myRoleId);
      return;
    }
    // ⚠️ 配置秒数封顶：没收到真回复 ⇒ 中断/超时（用户拍板 2026-11-28）
    //    不再无脑报「已结束」——那会让用户在 Bot 缺人时误以为聊完了。
    if (token === ps.token && !hasRealReply) {
      var _pAbort = hadUpstreamError();
      ps.lock = {
        peer_member_id: peerId,
        my_member_id: myRoleId,
        kind: _pAbort ? "interrupted" : "timeout",
        note: _pAbort ? privateAbortNote() : privateTimeoutNote()
      };
      // ★ 2026-12-10：顶部友好提示（只提示，不改 ps.lock/冻结/收尾）
      if (privatePairIsCurrent(peerId, myRoleId)) { showReplyMissNotice(true, _pAbort); }
      finishPrivateTurn(token, ps.lock.note, peerId, myRoleId);
    } else {
      ps.lock = null;
      finishPrivateTurn(token,
        token === ps.token ? "本轮接话已结束，可以开始发送新消息。" : null,
        peerId, myRoleId);
    }
  }

  // ★ F-08（2026-12-16）：iframe 重建后，账本在途单只恢复了 ps.turn / 「停止本轮」
  //    按钮，没人继续轮询 ⇒ 麦麦明明已经回了，发送框还是灰的、收尾提示也不出。
  //    这里补上恢复轮的等待：沿用 privateTurnReplyOf 的判据，绑死恢复出来的
  //    「那一对 × 那一轮」；手动停止或重新发消息令 token/turn 变化 ⇒ 立刻退出，
  //    绝不把别人的回复误算到这一轮，也不覆盖用户手动停掉的状态。
  // 2026-12-24 P0-2：等待回复期间只拉目标对的时间线增量（不再每秒重拉整份
  // private_threads 元数据）；回复收口时再刷新一次线程列表，排序/末条时间不丢。
  async function refreshPrivateReplyTimeline(peerId, myRoleId) {
    await loadPrivateTimeline(peerId, myRoleId, false, false);
  }

  //    封顶从后端 created_at + [plugin].private_reply_timeout_seconds 起算
  //    （不因重载续命），与 pollPrivateReal 一致。
  async function resumePrivateBeat(peerId, myRoleId, turnInfo) {
    var ps = privatePairState(peerId, myRoleId);
    if (!turnInfo || ps.turn !== turnInfo) { return; }
    var token = ps.token;
    var speed = Math.max(state.speed || 1, 0.1);
    var started = Number(turnInfo.started_at);
    if (!isFinite(started) || started <= 0) { started = Date.now(); }
    var deadline = started + botReplyTimeoutMs() / speed;
    var wantImage = turnInfo.want_image !== undefined ? !!turnInfo.want_image : true;
    var imgWaitSince = 0;
    var hasRealReply = false;
    var timeoutNote = "";
    // 先查一次再睡：回复在重载前就已经入账的情况下，不必白等 1 秒才解锁。
    while (token === ps.token && ps.turn === turnInfo) {
      // 2026-12-24：保留已加载分页历史；等待期只拉发起对的时间线增量
      await refreshPrivateReplyTimeline(peerId, myRoleId);
      if (token !== ps.token || ps.turn !== turnInfo) { return; }
      var reply = privateTurnReplyOf(peerId, myRoleId, turnInfo.segment_id);
      hasRealReply = reply.hasRealReply;
      if (reply.timeoutNotice) { timeoutNote = reply.timeoutNotice; break; }
      if (hasRealReply) {
        if (!wantImage || reply.hasImageReply || reply.hasMediaFailure) { break; }
        if (!imgWaitSince) { imgWaitSince = Date.now(); }
        if (Date.now() - imgWaitSince >= IMAGE_REPLY_GRACE_MS) { break; }
      }
      if (Date.now() >= deadline) { break; }
      await new Promise(function (resolve) { setTimeout(resolve, 1000); });
    }
    if (token !== ps.token || ps.turn !== turnInfo) { return; }
    await loadPrivateThreads(false, true);
    if (token !== ps.token || ps.turn !== turnInfo) { return; }
    if (timeoutNote) {
      ps.lock = null;
      finishPrivateTurn(token, timeoutNote, peerId, myRoleId);
      return;
    }
    if (!hasRealReply) {
      var aborted = hadUpstreamError();
      ps.lock = {
        peer_member_id: peerId,
        my_member_id: myRoleId,
        kind: aborted ? "interrupted" : "timeout",
        note: aborted ? privateAbortNote() : privateTimeoutNote()
      };
      if (privatePairIsCurrent(peerId, myRoleId)) { showReplyMissNotice(true, aborted); }
      finishPrivateTurn(token, ps.lock.note, peerId, myRoleId);
    } else {
      ps.lock = null;
      finishPrivateTurn(token, "本轮接话已结束，可以开始发送新消息。", peerId, myRoleId);
    }
  }

  function finishPrivateTurn(token, note, peerId, myRoleId) {
    // 2026-12-06：逐对收尾（状态存哪一对就收哪一对 ⇒ 别的对不受影响）
    var ps = privatePairState(peerId, myRoleId);
    if (token !== ps.token) { return; }
    // 2026-12-05：用户已切到别的对象 ⇒ 别把这一对的收尾结论写到别人窗口
    var here = privatePairIsCurrent(peerId, myRoleId);
    if (ps.turn) {
      ps.turn.final_elapsed = (Date.now() - ps.turn.started_at) * state.speed / 1000;
      ps.turn.finalized_at = Date.now();   // 2026-12-08：同上，私聊结算 5 秒后消失
      ps.lastTurn = ps.turn;
    }
    ps.turn = null;
    // 2026-12-06：还有别的对在等 ⇒ 计时器别停（切走的那对照样在跳）
    if (!anyPrivateTurnRunning()) { stopPrivateElapsedTimer(); }
    syncStopPrivateTurnButton();
    renderPrivateTurnState(here ? (note || "本轮接话已结束，可以开始发送新消息。") : null);
    renderPrivatePeers(); // 刚聊过，把对方排到最上面
    updateSubmitButtons();   // 等完了 ⇒ 解锁这一对
  }

  function stopPrivateTurn() {
    // 2026-12-12：私聊流「替我想」进行中 ⇒ 这个「停止本轮」= 停止替我想（停傀儡Bot，不停麦麦Bot）
    if (suggestIsPrivate() && (suggestThinking() || (currentPrivatePair().turn && currentPrivatePair().turn.suggest))) { stopSuggest(); return; }
    // 2026-12-06：只停「当前这一对」的在途轮次（逐对存）
    var ps = currentPrivatePair();
    if (!ps.turn) { return; }
    // ⚠️ 2026-12-07：同 stopTurn —— 叫停要**通知后端**，
    //   否则私聊那条在途投递还在悬着（插件不再有「等太久就放弃」的保险丝）。
    // ★ F-17：跟群聊同口径——后端叫停失败不能继续报「已手动停止」。
    var stopNote = "本轮已手动停止。";
    function _stopPrivateFailed(error) {
      var _why = error && error.message ? error.message : String(error || "未知错误");
      stopNote = "前端已复位，但叫停后端失败：" + _why + "；请刷新确认。";
      showError("叫停失败，后端可能仍在回复：" + _why);
      renderPrivateTurnState(stopNote);
    }
    try {
      var _stopResult = enqueueAction("stop_turn", {
        peer_member_id: state.currentPeerId,
        my_member_id: state.privateSpeaker
      });
      if (_stopResult && typeof _stopResult.catch === "function") {
        _stopResult.catch(_stopPrivateFailed);
      } else if (_stopResult === false) {
        _stopPrivateFailed(new Error("桥不可用"));
      }
    } catch (e) { _stopPrivateFailed(e); }
    ps.token += 1;
    var box = $("private-timeline");
    var waiting = box.querySelectorAll(".kind-waiting");
    for (var i = 0; i < waiting.length; i += 1) { waiting[i].remove(); }
    if (ps.turn) {
      // 2026-12-06：手动停止 ⇒ 耗时在停止那一刻定格
      //（不定格的话，切回来会看到「已等待」又从墙上时钟接着跳）
      ps.turn.final_elapsed = (Date.now() - ps.turn.started_at) * state.speed / 1000;
      ps.turn.finalized_at = Date.now();   // 2026-12-08：同上，私聊结算 5 秒后消失
      ps.lastTurn = ps.turn;
    }
    ps.turn = null;
    if (!anyPrivateTurnRunning()) { stopPrivateElapsedTimer(); }
    syncStopPrivateTurnButton();
    renderPrivateTurnState(stopNote);
    updateSubmitButtons();   // 手动停止 ⇒ 解锁这一对
  }

  function renderPrivateTurnState(note) {
    var box = $("private-turnstate");
    // 2026-12-06：取「当前这一对」的状态（逐对存 ⇒ 切走再回来原样还在）
    var ps = currentPrivatePair();
    // 2026-12-14：私聊（输入框式）「替我想」与发送消息共用顶部状态条 ——
    // ps.turn.suggest 不再另行隐藏，照常走下面的「已等待 X.Xs」渲染。
    var turn = ps.turn || ps.lastTurn;
    // 2026-12-08：私聊结算态也在 5 秒后自动消失
    if (!ps.turn && turn && turn.finalized_at && Date.now() - turn.finalized_at >= 5000) {
      ps.lastTurn = null;
      turn = null;
    }
    if (turn && !ps.turn && turn.finalized_at) {
      var remain = 5000 - (Date.now() - turn.finalized_at);
      if (state.privateFadeTimer) { clearTimeout(state.privateFadeTimer); }
      state.privateFadeTimer = setTimeout(function () {
        state.privateFadeTimer = null;
        renderPrivateTurnState();
      }, remain);
    }
    if (!turn && !note) {
      box.hidden = true;
      state.privateElapsedNode = null;
      syncPrivateWaitingMarks();
      return;
    }
    box.hidden = false;
    // 2026-12-08：同群聊——「停止本轮」已移到 composer-foot，不再 insertBefore 抢回 turnstate
    box.innerHTML = "";
    state.privateElapsedNode = null;
    if (turn) {
      // ⚠️ 2026-11-27 用户拍板精简：私聊等待中只留「已等待 X.Xs」——
      //    对方 / seed / 常驻说明（「已发出，等麦麦回复……」）都撤掉。
      //    seed 与对方仍完整存在账本里，排障能查，只是不占界面。
      // ⚠️ 结束态（有 final_elapsed）改叫「本轮耗时」——都结束了还写「已等待」会误导
      //    （2026-11-28 用户拍板）；等待中才叫「已等待」。
      // ★ 2026-12-06：等待中**按墙上时钟现算**（原来写死 0 ⇒ 切回来先闪一下 0.0s）
      var _done = turn.final_elapsed !== undefined;
      var _secs = _done
        ? turn.final_elapsed
        : (Date.now() - turn.started_at) * state.speed / 1000;
      state.privateElapsedNode = addState(box, _done ? "本轮耗时" : "已等待",
        _secs.toFixed(1) + "s");
    }
    // ⚠️ 锁定期间无参重绘（切角色/重载）也要把提示留在状态条上
    var shownNote = note;
    if (!shownNote && ps.lock) {
      shownNote = ps.lock.note;
    }
    if (shownNote) {
      // 收尾结论用独立的 note 节点（不叫「说明」，跟群聊状态条一致）
      var noteNode = document.createElement("span");
      noteNode.className = "turn-note";
      noteNode.textContent = shownNote;
      box.appendChild(noteNode);
    }
    syncPrivateWaitingMarks();
  }

  function updatePrivateElapsed() {
    // 2026-12-06：只刷「当前这一对」的计时节点（切走的那对不显示，但计时继续在跑）
    var ps = currentPrivatePair();
    // 2026-12-14：输入框式「替我想」与发送消息共用顶部计时，suggest 轮不能再跳过。
    if (state.privateElapsedNode && ps.turn) {
      var scaled = (Date.now() - ps.turn.started_at) * state.speed / 1000;
      state.privateElapsedNode.textContent = scaled.toFixed(1) + "s";
    }
    updateSuggestWaitBadge();
  }

  // 「已等待」计时器：只要还有任何一对在等就一直跑 ⇒ 切走再回来时长是准的
  function startPrivateElapsedTimer() {
    if (state.privateElapsedTimer) { return; }
    state.privateElapsedTimer = setInterval(updatePrivateElapsed, 250);
  }
  function stopPrivateElapsedTimer() {
    if (state.privateElapsedTimer) {
      clearInterval(state.privateElapsedTimer);
      state.privateElapsedTimer = null;
    }
  }

  // ★ 2026-12-10：切到别的窗口/标签后，浏览器会把后台 iframe 的 setInterval
  //   节流到 1s 甚至暂停 ⇒ 计时看着"卡住"。计时公式本来就是墙上时钟现算，
  //   所以回到页面时**立刻补算一次**即可跟上；同时重建被节流的定时器，
  //   否则后续刷新仍是慢速的（用户观察：切回私聊/群聊才刷成新值，但之后仍静态）。
  function resumeElapsedOnVisible() {
    if (document.hidden) { return; }
    // 群聊：本房间有在途轮或「替我想」行内等待 ⇒ 立刻刷一次并重建定时器
    if ((state.turn && turnBelongsHere(state.turn)) || suggestWaitTurnHere()) {
      updateElapsed();
      if (state.elapsedTimer) { clearInterval(state.elapsedTimer); }
      state.elapsedTimer = setInterval(updateElapsed, 250);
    }
    // 私聊：任何一对还在等 ⇒ 刷一次并重建（updatePrivateElapsed 只认当前这对）
    if (anyPrivateTurnRunning()) {
      updatePrivateElapsed();
      if (state.privateElapsedTimer) { clearInterval(state.privateElapsedTimer); }
      state.privateElapsedTimer = setInterval(updatePrivateElapsed, 250);
    }
  }

  function addState(box, key, value) {
    var span = document.createElement("span");
    var strong = document.createElement("b");
    strong.textContent = value;
    span.appendChild(document.createTextNode(key + " "));
    span.appendChild(strong);
    box.appendChild(span);
    return strong;
  }


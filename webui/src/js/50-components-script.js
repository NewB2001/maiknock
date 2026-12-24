  /* ── 成员增 / 删 / 换 / 改 ────────────────────────────── */

  function startReplace(memberId) {
    // 2026-12-05：再点同一个「替换」= 收起替换区
    state.replaceTarget = (state.replaceTarget === memberId) ? null : memberId;
    renderMemberPicker();
  }

  // 2026-12-05：收起替换区并清掉「替换」按钮高亮
  function closeReplaceZone() {
    state.replaceTarget = null;
    renderMemberPicker();
  }

  /* ── 添加组件（三个地方共用一个构建器）────────────────────
     · 上游（我的角色 / 私聊对象）：**新建**一个角色并登记 —— 名字输入 + 添加
     · 下游（房间群员）：**从上游挑**一个角色加进房间 —— 双联下拉 + 添加
     下游永远只列上游已经有的角色：上游没加过的，这里选不到。            */

  function buildAddRow(rowId, mode, kind, onDone, btnText) {
    var row = $(rowId);
    if (!row) { return; }
    // ★ 2026-12-05：切房间会重绘群员面板 ⇒ 原本每次 row.innerHTML="" 全量重建
    //   两个下拉 + 添加按钮，视觉上「抖一下」。结构/模式没变时只刷新候选项，
    //   不重建 DOM；切房间只是候选列表变了，fill() 已经会按当前房间重算。
    var signature = mode + ":" + (kind || "");
    if (row.__built === signature && typeof row.__fill === "function") {
      row.__onDone = onDone;
      row.__fill();
      return;
    }
    row.__built = signature;
    var previousKindSelect = mode === "pick" ? row.querySelector("select") : null;
    var previousKind = previousKindSelect ? previousKindSelect.value : "";
    row.innerHTML = "";

    if (mode === "create") {
      // 上游：新建
      var input = document.createElement("input");
      input.type = "text";
      input.className = "mini-select";
      input.maxLength = 24;
      input.placeholder = "角色名字";
      row.appendChild(input);
      var button = document.createElement("button");
      button.type = "button";
      button.className = "maibot-button";
      // 2026-12-12 傀儡Bot 步骤1：我的角色这一处按钮文案改为「新建」（默认仍是「添加」）
      button.textContent = btnText || "添加";
      // ★ 2026-12-04：空名提示挪回「我的角色」窗口自己的标题行（红色），
      //    文案统一成「请先输入角色名」，不再占顶部通知栏。
      input.oninput = function () { clearNotice($("role-error")); };
      button.onclick = function () {
        var name = (input.value || "").trim();
        if (!name) {
          setNotice($("role-error"), "err", "请先输入角色名");
          input.focus();
          return;
        }
        clearNotice($("role-error"));
        row.__onDone({ display_name: name });
        input.value = "";
      };
      row.appendChild(button);
      row.__onDone = onDone;
      return;
    }

    // 下游：从上游挑
    var kindSelect = document.createElement("select");
    kindSelect.className = "mini-select";
    // 2026-12-07：两个下拉的选项都在 fill() 里按「有没有可添加项」重建——
    // 没得加时两个都显示「无可用添加项」（旧版第一个还挂着「我的角色」，看着像能选）。
    if (previousKind === "user_role" || previousKind === "bot") {
      kindSelect.__restoreKind = previousKind;   // 从「无可用添加项」恢复时回到上次选的种类
    }
    row.appendChild(kindSelect);
    var memberSelect = document.createElement("select");
    memberSelect.className = "mini-select";
    row.appendChild(memberSelect);
    var addButton = document.createElement("button");
    addButton.type = "button";
    addButton.className = "maibot-button";
    addButton.textContent = "添加";
    row.appendChild(addButton);

    function fill() {
      var room = currentRoom();
      var hasRoom = !!room;
      var inRoom = {};
      (room && room.member_ids ? room.member_ids : []).forEach(function (id) { inRoom[id] = true; });
      // ★ 2026-12-08 修「删群员后添加下拉点不动」：重建 options 之前先记住用户当前选的种类。
      //   原代码无条件把 kindSelect.value 重置回 user_role（除非 __restoreKind），
      //   于是点「麦麦Bot」→ change → fill() 又弹回「我的角色」⇒ 看着像没反应。
      var previousSelectedKind = kindSelect.value;

      // 2026-12-01 用户要求：当前房间下「我的角色」全加完 ⇒ 自动切「麦麦Bot」；
      // 连 Bot 也加完/全不可用 ⇒ 整个添加组件禁用。恢复走同一条重算路径。
      function freeOf(kind) {
        // 2026-12-12 傀儡Bot：分类按「业务归属」而非 member.kind ——
        // 傀儡 Bot 本体 kind 仍是 "bot"，但已剪切进「我的角色」，业务上算「我的角色」，
        // 不能再当「麦麦Bot」列出。判定依据 = puppet 标记（puppet 优先于 kind）。
        var upstream = kind === "user_role" ? state.myRoles : state.peers;
        return (upstream || []).filter(function (member) {
          if (!member || inRoom[member.member_id]) { return false; }
          var isPuppet = !!member.puppet;
          if (kind === "user_role") {
            // 我的角色：普通自建角色（kind=user_role）＋ 傀儡 Bot（puppet）
            if (member.kind !== "user_role" && !isPuppet) { return false; }
            return true;
          }
          // 麦麦Bot：只认真 Bot，排除已剪切成傀儡的
          if (member.kind !== "bot" || isPuppet) { return false; }
          // 自身状态 + 受管名单/成员池快照，任一明确不可用就不列
          if (member.status && !botAvailable(member.status)) { return false; }
          return !isPeerUnavailable(member.member_id);
        });
      }
      var freeByKind = { user_role: freeOf("user_role"), bot: freeOf("bot") };
      var anyFree = freeByKind.user_role.length || freeByKind.bot.length;
      // 2026-12-07 修复：chosen 必须在选项重建**之后**读——
      // 首次 fill 时 select 还没有 option，先读 .value 会得到 "" ⇒
      // freeByKind[""] 是 undefined ⇒ .length 报错（页面打不开）。
      // 2026-12-07：没得加时两个下拉都显示「无可用添加项」；有得加时恢复种类选择
      kindSelect.innerHTML = "";
      if (!hasRoom || !anyFree) {
        var noneKind = document.createElement("option");
        noneKind.value = "";
        noneKind.textContent = "无可用添加项";
        kindSelect.appendChild(noneKind);
      } else {
        [["user_role", "我的角色"], ["bot", "麦麦Bot"]].forEach(function (pair) {
          var option = document.createElement("option");
          option.value = pair[0];
          option.textContent = pair[1];
          kindSelect.appendChild(option);
        });
        // 优先级：用户当前选的 > 上次重建时记的 > 默认「我的角色」
        var keepKind = previousSelectedKind || kindSelect.__restoreKind;
        kindSelect.value = (keepKind === "bot") ? "bot" : "user_role";
        kindSelect.__restoreKind = kindSelect.value;
      }
      // 选项就绪后再读 chosen，并做「当前种类加完 ⇒ 自动切到另一种」的判断
      var chosen = kindSelect.value;
      // ⚠️ 没得加时 chosen 是「无可用添加项」的 ""，freeByKind[""] 不存在 ⇒ 用 (||[]) 兜底
      if (hasRoom && !(freeByKind[chosen] || []).length) {
        var other = chosen === "user_role" ? "bot" : "user_role";
        if ((freeByKind[other] || []).length) { chosen = other; kindSelect.value = other; }
      }
      var free = freeByKind[chosen] || [];
      kindSelect.disabled = !hasRoom || !anyFree;
      memberSelect.disabled = !hasRoom || !free.length;
      // 2026-12-11：房间硬上限 6 个角色（我的角色 + 麦麦Bot）
      var fullMembers = !!room && (room.member_ids || []).length >= 5;
      addButton.disabled = !hasRoom || !free.length || fullMembers;
      addButton.title = fullMembers ? "一个房间最多 5 个角色（我的角色+麦麦Bot）" : "";
      memberSelect.innerHTML = "";
      if (!hasRoom || !free.length) {
        var done = document.createElement("option");
        done.value = "";
        // 区分「没得加」和「Bot 全不可用」，别让用户以为名单丢了
        var botLeftBehind = (state.peers || []).some(function (m) {
          return m && m.kind === "bot" && !inRoom[m.member_id];
        });
        // 2026-12-07：两种上游都没得加 ⇒ 两个下拉统一显示「无可用添加项」；
        // 只有当前种类没得加（另一种还有）时才说「都已添加」/「全部不可用」。
        done.textContent = !hasRoom ? "无房间"
          : (!anyFree ? "无可用添加项" : (botLeftBehind ? "全部不可用" : "都已添加"));
        memberSelect.appendChild(done);
        return;
      }
      free.forEach(function (member) {
        var option = document.createElement("option");
        option.value = member.member_id;
        option.textContent = member.display_name;
        memberSelect.appendChild(option);
      });
      memberSelect.value = free[0].member_id;
    }
    kindSelect.onchange = fill;
    addButton.onclick = function () {
      row.__onDone({ member_id: memberSelect.value });
    };
    row.__onDone = onDone;
    row.__fill = fill;
    fill();
  }

  // 群员面板里的候选列表：**替换**某个人时用
  // · 就近出现：从「我的角色」点开就贴在 members-user 后，从「麦麦 Bot」点开就贴在 members-bot 后
  // · 候选只列**同类且不在房间里**的角色：我的角色只换我的角色、Bot 只换 Bot，
  //   而且已经在房间里的不再列出（否则选它只会把两个人换位，不是替换）
  function renderMemberPicker() {
    var box = $("member-picker");
    if (!state.replaceTarget) {
      box.hidden = true; box.innerHTML = "";
      clearReplaceActive();   // 收起时清掉「替换」按钮高亮
      return;
    }

    var target = memberById(state.replaceTarget);
    if (!target) {
      state.replaceTarget = null; box.hidden = true; box.innerHTML = "";
      clearReplaceActive();
      return;
    }
    var isUser = target.kind === "user_role";

    // 把操作栏挪到被替换者所属那一组的正下方，而不是一直待在面板底部
    var anchor = $(isUser ? "members-user" : "members-bot");
    if (anchor && anchor.nextSibling !== box) {
      anchor.parentNode.insertBefore(box, anchor.nextSibling);
    }

    box.hidden = false;
    box.innerHTML = "";

    var title = document.createElement("div");
    title.className = "picker-title";
    title.textContent = "用谁顶替「" + target.display_name + "」：";
    box.appendChild(title);

    var cands = document.createElement("div");
    cands.className = "picker-cands";
    // 已在房间里的成员（含被替换者自己）都不能当候选
    var room = currentRoom();
    var inRoom = {};
    (room && room.member_ids ? room.member_ids : []).forEach(function (id) { inRoom[id] = true; });
    // 只从同类上游里挑：我的角色 → state.myRoles；Bot → state.peers（与 buildAddRow 一致）
    var upstream = isUser ? state.myRoles : state.peers;
    var kind = isUser ? "user_role" : "bot";
    var free = upstream.filter(function (member) {
      return member.kind === kind && !inRoom[member.member_id];
    });
    if (!free.length) {
      var none = document.createElement("div");
      none.className = "muted";
      none.textContent = "（没有可替换的角色）";
      cands.appendChild(none);
    }
    free.forEach(function (member) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "picker-cand";
      button.textContent = member.display_name;
      button.onclick = function () {
        var oldId = state.replaceTarget;
        state.replaceTarget = null;
        memberAction("replace_member", { old_member_id: oldId, new_member_id: member.member_id });
      };
      cands.appendChild(button);
    });
    box.appendChild(cands);

    // 2026-12-05：删掉「取消」按钮 —— 改由「点替换区外 / 再点一次替换」收起。
    // 给带出替换区的那个「替换」按钮加高亮，提示它现在是开关。
    clearReplaceActive();
    var ownerRow = memberRowOf(state.replaceTarget);
    if (ownerRow) {
      var ownerBtn = ownerRow.querySelector(".member-replace-btn");
      if (ownerBtn) { ownerBtn.classList.add("is-active"); }
    }
  }

  // 清掉所有「替换」按钮的高亮（替换区收起时调用）
  function clearReplaceActive() {
    Array.prototype.forEach.call(
      document.querySelectorAll("#members-user .member-replace-btn, #members-bot .member-replace-btn"),
      function (btn) { btn.classList.remove("is-active"); }
    );
  }

  // 找到某个 member_id 对应的群员行 li（替换区高亮用）
  function memberRowOf(memberId) {
    var rows = document.querySelectorAll("#members-user > li[data-member-id], #members-bot > li[data-member-id]");
    for (var i = 0; i < rows.length; i += 1) {
      if (rows[i].getAttribute("data-member-id") === memberId) { return rows[i]; }
    }
    return null;
  }





  function pickCandidate(memberId) {
    if (state.replaceTarget) {
      var oldId = state.replaceTarget;
      state.replaceTarget = null;
      memberAction("replace_member", { old_member_id: oldId, new_member_id: memberId });
    } else {
      memberAction("add_member", { member_id: memberId });
    }
  }

  function removeMember(memberId) {
    memberAction("remove_member", { member_id: memberId });
  }

  // 禁言（2026-12-06）：房间 × Bot 的「永久静默者」。
  // ⚠️ 开关**纯手动**，没有任何自动逻辑。
  async function setRoomMute(memberId, muted) {
    var room = currentRoom();
    if (!room) { showError("没有选中的房间"); return; }
    try {
      var result = await enqueueAction("set_room_mute", {
        room_id: room.room_id,
        member_id: memberId,
        muted: !!muted
      });
      var failure = businessError(result);
      if (failure) { showError("设置禁言失败：" + failure); return; }
      // P1：收尾失败（补建聊天流 / 相通组同步）要写进提示栏，不许只落日志。
      showBackendWarnings(result);
      state.rooms = result.rooms || state.rooms;
      // 点名名单里如果还有她，摘掉（她已经不能接话）。
      var mutedMap = mutedMemberIds(currentRoom());
      var allowed = {};
      botMembers().forEach(function (m) { allowed[m.member_id] = true; });
      state.speakerOrder = state.speakerOrder.filter(function (id) {
        return allowed[id] && !mutedMap[id];
      });
      clearError();
      renderMembers();
      renderSpeakerChecks();
      updateTurnHint();
      // 2026-12-06：禁言状态变了 ⇒ 重算剧本窗/时光机的禁用态（原来漏了，全禁言后按钮没灰）
      updateWindowDisabled();
      syncFreezeUi();
      // 已打开的「回到此处」气泡里的重放按钮也要跟着更新（它是禁言前就建好的 DOM）
      refreshReplayDisabled();
    } catch (error) {
      var message = error && error.message ? error.message : String(error);
      showError("设置禁言失败：" + message);
    }
  }

  function createMember(displayName, kind, input) {
    if (!displayName || !displayName.trim()) { showError("先给新群员起个名字"); return; }
    memberAction("create_member", { display_name: displayName.trim(), kind: kind }, function () {
      if (input) { input.value = ""; }
    });
  }

  function saveName(memberId, value) {
    if (state.editingName !== memberId) { return; }
    state.editingName = null;
    var clean = (value || "").trim();
    var member = memberById(memberId);
    if (!member || !member.editable) { renderMembers(); return; }
    if (!clean) { renderMembers(); showError("名字不能为空"); return; }
    if (clean === member.display_name) { renderMembers(); return; }
    memberAction("update_member", { member_id: memberId, display_name: clean });
  }

  // 2026-12-15：剧情时间不一致提示 5 秒自动收起；重复触发时重置计时。
  var memberWarnTimer = null;

  function memberAction(action, args, onOk) {
    var room = currentRoom();
    if (!room) { showError("先选一个房间"); return; }
    var payload = { room_id: room.room_id };
    Object.keys(args || {}).forEach(function (key) { payload[key] = args[key]; });
    enqueueAction(action, payload).then(function (result) {
      var failure = businessError(result);
      if (failure) {
        // 2026-12-05：剧情时间线不一致 → 提示放群员标题行，不弹 toast
        // 2026-12-15：文案改成「<被添加的角色>与房间内Bot剧情时间不一致」，5 秒自动消失
        var warn = $("member-timeline-warn");
        if (result && result.timeline_mismatch && warn) {
          var added = memberById(args.member_id);
          warn.textContent = (added ? added.display_name : "我的角色")
            + "与房间内Bot剧情时间不一致";
          warn.hidden = false;
          if (memberWarnTimer) { clearTimeout(memberWarnTimer); }
          memberWarnTimer = setTimeout(function () {
            warn.hidden = true; memberWarnTimer = null;
          }, 5000);
        } else {
          showError(failure);
        }
        renderMembers();
        return;
      }
      var warn = $("member-timeline-warn");
      if (warn) { warn.hidden = true; }
      if (memberWarnTimer) { clearTimeout(memberWarnTimer); memberWarnTimer = null; }
      // P1：收尾失败（补建聊天流 / 相通组同步）要写进提示栏，不许只落日志。
      var hadWarnings = showBackendWarnings(result);
      state.rooms = result.rooms || state.rooms;
      if (result.member_pool) { state.memberPool = result.member_pool; }
      // 2026-12-08：删/换角色时只清掉属于该角色的台词行，别人的行保留
      var removedId = args.member_id || args.old_member_id;
      if (removedId) {
        var keptAfterRemove = state.scriptRows.filter(function (row) { return row.member_id !== removedId; });
        state.scriptRows.splice(0, state.scriptRows.length);
        Array.prototype.push.apply(state.scriptRows, keptAfterRemove);
        var draftRoom = state.scriptDraftsByRoom[(currentRoom() || {}).room_id];
        if (draftRoom) {
          draftRoom.rows = draftRoom.rows.filter(function (row) { return row.member_id !== removedId; });
        }
      }
      // 2026-12-04：加/删群员后立刻重绘麦麦Bot 行 —— Bot 进群即隐藏「编辑/重置数据」，
      // 退群即恢复；不等 8 秒的后台轮询。
      renderPrivatePeers();
      // 2026-12-12 傀儡Bot：傀儡进群/退群 ⇒ 私聊侧「回到麦麦Bot」按钮的给不给要跟着变
      //（在房间里不给，退群后才给）。同样不等 8 秒轮询。
      renderMyRoles();
      // 点名名单只保留还在本房间里的 Bot
      var allowed = {};
      botMembers().forEach(function (member) { allowed[member.member_id] = true; });
      state.speakerOrder = state.speakerOrder.filter(function (id) { return allowed[id]; });
      if (!hadWarnings) { clearError(); }
      renderMembers();
      renderSpeakerChecks();
      updateTurnHint();
      renderScriptRows();
      renderTimeline();
      // 2026-12-11：成员变化会改变「集体锁定」的作用范围（几只 Bot、是否一致），
      //   房间行的锁状态必须重新拉，不能留旧缓存（实测：加了第二只 Bot 后
      //   悬浮提示还写着「1 只 Bot」）。
      // ★ 2026-12-15：成员变化还会通过「共有 Bot 连通房」波及**其它房间**的
      //   时间锁一致性和作用范围 ⇒ 清全部房间缓存，不能只清当前房间。
      //   否则在当前房删掉一只 Bot 后，连通房那行仍挂着刷新前的旧锁状态。
      roomClockStatusCache = {};
      renderRooms();
      if (onOk) { onOk(); }
    }).catch(function (error) {
      showError("操作失败：" + error.message);
    });
  }

  /* ── 本轮谁接话 ───────────────────────────────────────── */

  function renderSpeakerChecks() {
    var box = $("speaker-checks");
    box.innerHTML = "";
    var mutedMap = mutedMemberIds(currentRoom());
    botMembers().forEach(function (member) {
      // 禁言的 Bot 不接话 ⇒ 不出现在「接话顺序」多选框里。
      if (mutedMap[member.member_id]) { return; }
      var label = document.createElement("label");
      label.className = "check";

      var input = document.createElement("input");
      input.type = "checkbox";
      input.value = member.member_id;
      input.checked = state.speakerOrder.indexOf(member.member_id) >= 0;
      input.onchange = function () {
        var at = state.speakerOrder.indexOf(member.member_id);
        if (input.checked) {
          if (at < 0) { state.speakerOrder.push(member.member_id); }
        } else if (at >= 0) {
          state.speakerOrder.splice(at, 1);
        }
        // 只刷新顺序角标，不重建 DOM —— 重建会把刚点中的复选框换掉，
        // 既丢焦点，也会让外部自动化检测不到状态变化。
        refreshSpeakerOrder();
        updateTurnHint();
      };
      label.appendChild(input);

      var name = document.createElement("span");
      name.textContent = member.display_name;
      label.appendChild(name);

      var order = document.createElement("span");
      order.className = "order";
      label.appendChild(order);

      box.appendChild(label);
    });
    refreshSpeakerOrder();
    // 2026-12-07：全部 Bot 禁言 或 只剩一个 Bot ⇒ 整个接话顺序组件（标题 + 多选框 + 操作项）
    // 一起隐藏——标题藏了却留着操作项是半吊子，用户明确要求整块消失。
    var hideChecks = roomAllBotsMuted() || box.querySelectorAll(".check").length <= 1;
    var wrap = $("speaker-checks-wrap");
    if (wrap) { wrap.hidden = hideChecks; }
    var title = $("speaker-hint-title");
    if (title) { title.hidden = hideChecks; }
  }

  function refreshSpeakerOrder() {
    var labels = document.querySelectorAll("#speaker-checks .check");
    for (var i = 0; i < labels.length; i += 1) {
      var input = labels[i].querySelector("input");
      var badge = labels[i].querySelector(".order");
      if (!input || !badge) { continue; }
      var at = state.speakerOrder.indexOf(input.value);
      badge.textContent = at >= 0 ? "#" + (at + 1) : "";
    }
  }

  // 勾了人时才给一句顺序反馈；一个都没勾时不显示任何字（面板标题已经说了「不勾选=随机接话」）
  function updateTurnHint() {
    // 2026-12-01 用户要求：接话顺序的提示（名字 + 约 0.3s 一人）整句删除。
    // 保留函数与调用点，直接置空，其他流程不用改。
    $("turn-hint").textContent = "";
  }

  /* ── 剧本（结构化行）──────────────────────────────────── */

  // 剧本框里能选的角色**只有「我的角色」**——Bot 是接话方，不是说话方。
  function renderScriptRows() {
    renderRowsInto($("script-rows"), state.scriptRows, myRoleMembers(currentRoom()));
    cacheScriptRowDom();
    syncComposerHeightForRows();
    // 标签式行重绘后，把「替我想」的等待条补回它自己那一行（不画到顶部）。
    if (typeof renderSuggestWaitBadge === "function") { renderSuggestWaitBadge(); }
  }

  // ★ 2026-12-11：标签式消息窗 = 两挡高度 + 6 个封顶（分水岭=一行3个）。
  //   ≤3 个（1 行）⇒ 矮挡；4~6 个（2 行）⇒ 高挡；到 6 个禁用「添加消息」。
  //   ⚠️ 高度不再拍像素：实测第一行 .script-row 的 offsetHeight + 容器 gap
  //      算出「一行高 / 两行高」写进 CSS 变量，grid 用变量 ⇒ 精确贴合、不跳。
  //   ⚠️ 只在多角色标签式生效；单角色大输入框 / 私聊保持定高不动。
  function syncComposerHeightForRows() {
    var composer = $("composer");
    var addBtn = $("add-line");
    if (!composer || composer.classList.contains("is-single-role")) {
      if (composer) { composer.classList.remove("rows-two"); }
      if (addBtn) { addBtn.disabled = false; }   // 单角色模式不走这套，恢复默认
      return;
    }
    var box = $("script-rows");
    var rowEls = box ? box.querySelectorAll(".script-row") : [];
    var rows = state.scriptRows.length;   // 用数据条数：封顶按「消息标签数」算
    composer.classList.toggle("rows-two", rows > 3);

    // 6 个封顶 ⇒ 禁用「添加消息」（用户明确：只要 6 个，第 7 个不让加）
    if (addBtn) {
      var full = rows >= 6;
      addBtn.disabled = full;
      addBtn.title = full ? "最多 6 条消息标签，先删掉一条再加。" : "";
    }

    // 实测一行高度 ⇒ 写两挡 CSS 变量。窗口若还没渲染出行（0 个标签），
    // 用一个临时行量一次即可；量不到就保留 CSS 里的回退值。
    var first = rowEls.length ? rowEls[0] : null;
    var probe = null;
    if (!first && box && typeof scriptRowEl === "function") {
      // 0 标签时插一个临时行量高度，量完立刻摘掉 ⇒ 首次加载两挡也精确
      try {
        probe = scriptRowEl(
          { member_id: "", speaker: "", text: "", images: [] },
          0, myRoleMembers(currentRoom()), state.scriptRows, 0
        );
        box.appendChild(probe);
        first = probe;
      } catch (e) { probe = null; }
    }
    if (first) {
      var rowH = first.offsetHeight;
      var gap = 0;
      try {
        var cs = window.getComputedStyle(box);
        gap = parseFloat(cs.rowGap || cs.gap) || 0;
      } catch (e) { gap = 8; }
      if (rowH > 0) {
        // 窗口 = head + 标签区 + foot + padding。基线取当前窗口里非标签部分高度。
        var headH = composer.querySelector(".composer-head");
        var footH = composer.querySelector(".composer-foot");
        var chrome = (headH ? headH.offsetHeight : 0) + (footH ? footH.offsetHeight : 0);
        var pad = 0;
        var flexGap = 0;   // 2026-12-11：标签式已改成跟私聊一致 gap:0（不再写死 20）
        try {
          var ccs = window.getComputedStyle(composer);
          pad = (parseFloat(ccs.paddingTop) || 0) + (parseFloat(ccs.paddingBottom) || 0);
          var rawGap = parseFloat(ccs.rowGap || ccs.gap);
          flexGap = (isFinite(rawGap) ? rawGap : 10) * 2;
        } catch (e2) { pad = 0; flexGap = 0; }
        // 2026-12-11：私聊同款盒模型下 .script-rows 自带 10px 上下 padding，必须计入；
        // gap 只在两行之间出现一次，单行不该加。
        var rowsPad = 0, rowsBorder = 0;
        try {
          var rcs = window.getComputedStyle(box);
          rowsPad = (parseFloat(rcs.paddingTop) || 0) + (parseFloat(rcs.paddingBottom) || 0);
          rowsBorder = (parseFloat(rcs.borderTopWidth) || 0) + (parseFloat(rcs.borderBottomWidth) || 0);
        } catch (e3) { rowsPad = 0; rowsBorder = 0; }
        // +4px 缓冲：实测因边框/子像素仍会差 2px，补掉避免任何滚动条
        var one = Math.ceil(chrome + pad + flexGap + rowsPad + rowsBorder + rowH) + 4;
        var two = Math.ceil(chrome + pad + flexGap + rowsPad + rowsBorder + rowH * 2 + gap) + 4;
        document.documentElement.style.setProperty("--composer-h1", one + "px");
        document.documentElement.style.setProperty("--composer-h2", two + "px");
      }
    }
    if (probe && probe.parentNode) { probe.parentNode.removeChild(probe); }
  }

  // ★ 2026-12-13：消息窗带图自动长高（用户报「加图后维持原高，把输入框挤成一条缝」）。
  //   做法：实测附件条高度 ⇒ 写 --attach-extra，CSS 里 .main.has-attach 把它加到
  //   grid 行2 上（行1 相应让出空间），输入框高度不变、整窗向上长。
  //   只对「私聊」和「群聊单角色输入框式」生效：标签式的图挂在 .script-row 里，
  //   由台词区自己滚，不参与这里；收起态（44px 窄栏）也不参与。
  function syncComposerAttachExtra() {
    var main = document.querySelector(".main");
    if (!main) { return; }
    // 2026-12-15：跟 focusPrivateText 同口径 —— 用 DOM 可见性判视图。
    // 首屏 HTML 默认私聊 tab 就是 active，但 state.currentView 初值是 "stage"；
    // 只看状态会把「替我想」生成图算到群聊窗上 ⇒ 私聊消息窗不自动长高。
    var pv = $("private-view");
    var isPrivate = !!(pv && !pv.hidden);
    var composer = $(isPrivate ? "composer-private" : "composer");
    var strip = $(isPrivate ? "attach-strip" : "group-attach-strip");
    var extra = 0;
    if (composer && strip && !composer.hidden && !strip.hidden
        && !composer.classList.contains("is-collapsed")
        && (isPrivate || composer.classList.contains("is-single-role"))) {
      extra = strip.offsetHeight;   // 条本身高（72px 图 + 上下 padding），换行时自动变高
      // 兜底：窗口太矮时别让消息窗把聊天区吃光（附件最多再加 55% 的窗口高）
      var cap = Math.round(main.clientHeight * 0.55);
      if (extra > cap) { extra = cap; }
    }
    if (extra > 0) {
      main.style.setProperty("--attach-extra", extra + "px");
      main.classList.add("has-attach");
    } else {
      main.classList.remove("has-attach");
      main.style.removeProperty("--attach-extra");
    }
  }
  // 窗口缩放会让附件条换行数变化 ⇒ 重新量一次（只在带图时有实际动作）
  window.addEventListener("resize", syncComposerAttachExtra);

  // 2026-12-08：按房间缓存已渲染的行节点 —— 切回该房间时直接复用，
  // 宿主的 .wx-select 不会再重新包装一遍（用户报「切换房间回来第一眼下拉框抖动」）。
  function cacheScriptRowDom() {
    var room = currentRoom();
    if (!room) { return; }
    state.scriptDomByRoom[room.room_id] = Array.prototype.slice.call(
      $("script-rows").querySelectorAll(".script-row")
    );
  }

  // 删行后只更新剩余行的按钮禁用态/图N 角标，不重建 DOM
  function refreshScriptRowChrome() {
    var els = $("script-rows").querySelectorAll(".script-row");
    var base = 0;
    Array.prototype.forEach.call(els, function (el, i) {
      var bs = el.querySelectorAll(".script-row-actions .icon-btn");
      if (bs[1]) { bs[1].disabled = i === 0; }
      if (bs[2]) { bs[2].disabled = i === els.length - 1; }
      var cells = el.querySelectorAll(".attach-item");
      Array.prototype.forEach.call(cells, function (cell, k) {
        var label = "图" + (base + k + 1);
        var no = cell.querySelector(".attach-no"); if (no) { no.textContent = label; }
        var im = cell.querySelector("img"); if (im) { im.alt = label; }
      });
      base += cells.length;
    });
  }

  function restoreScriptRows() {
    var room = currentRoom();
    var box = $("script-rows");
    var cached = room && state.scriptDomByRoom[room.room_id];
    box.innerHTML = "";
    if (!state.scriptRows.length || !cached || cached.length !== state.scriptRows.length) {
      renderScriptRows();
      return;
    }
    cached.forEach(function (el) { box.appendChild(el); });
    updateSubmitButtons();
  }

  /* ── 草稿分桶（2026-12-08）：切会话先存后取，A 聊天的内容不带到 B ── */
  function draftPrivateKey() {
    return String(state.currentPeerId || "") + "::" + String(state.privateSpeaker || "");
  }
  function cloneDraftRows(rows) {
    return (rows || []).map(function (r) {
      return { member_id: r.member_id, speaker: r.speaker, text: r.text, images: (r.images || []).slice() };
    });
  }
  function saveGroupDraft() {
    saveNarratorDrafts();   // 2026-12-21：注入旁白的草稿也记回旧房间
    var room = currentRoom();
    if (!room) { return; }
    var box = $("group-simple-text");
    state.scriptDraftsByRoom[room.room_id] = {
      rows: cloneDraftRows(state.scriptRows),
      simpleText: box ? box.value : "",
      simpleAttach: (state.groupSimpleAttach || []).slice()
    };
  }
  function loadGroupDraft() {
    var room = currentRoom();
    var d = room && state.scriptDraftsByRoom[room.room_id];
    // 必须原地替换数组内容：行节点缓存里的闭包引用的是同一个 state.scriptRows 对象
    var rows = d ? cloneDraftRows(d.rows) : [];
    state.scriptRows.splice(0, state.scriptRows.length);
    Array.prototype.push.apply(state.scriptRows, rows);
    state.groupSimpleAttach = d ? (d.simpleAttach || []).slice() : [];
    var box = $("group-simple-text");
    // 2026-12-08：切换会话时只换文字，不改高度 —— 高度变化会连带聊天窗抖动；
    // 增高只在用户实际输入（oninput）时发生。
    if (box) { box.value = d ? (d.simpleText || "") : ""; }
    renderAttachStrip("group");
    loadNarratorDrafts();   // 2026-12-21：面板开着就换成新房间的注入旁白草稿
  }
  function savePrivateDraft() {
    saveNarratorDrafts();   // 2026-12-21：注入旁白的草稿也记回旧聊天
    if (!state.currentPeerId) { return; }
    var box = $("private-text");
    state.privateDraftsByPair[draftPrivateKey()] = {
      text: box ? box.value : "",
      attach: (state.privateAttach || []).slice()
    };
  }
  function loadPrivateDraft() {
    var d = state.privateDraftsByPair[draftPrivateKey()];
    var box = $("private-text");
    // 2026-12-08：切换会话时只换文字，不改高度 —— 高度变化会连带聊天窗抖动；
    // 增高只在用户实际输入（oninput）时发生。
    if (box) { box.value = d ? (d.text || "") : ""; }
    state.privateAttach = d ? (d.attach || []).slice() : [];
    renderAttachStrip();
    loadNarratorDrafts();   // 2026-12-21：面板开着就换成新聊天的注入旁白草稿
  }

  // 略缩图条拖拽换位（私聊 + 剧本行共用，2026-11-30 三版·Pointer 自实现）：
  //   一版 HTML5 DnD：图间 8px 缝收不到 drop ⇒ 落到条兜底=图莫名挪尾（「顺序乱」）。
  //   二版 pointer capture + 插入缝语义：缝隙=插入点，但「拖图1想跟图2换」时提示条
  //   画在图2/图3 之间的缝上（视觉贴着图3），且压图2 左半是无提示死角——用户报障
  //   「特效显示在图3、要挪到图3 松手才和图2 换」。
  //   三版：压图=插到目标位置+顺移——「图1↔末张」得到 [末,图1,中]（图1 被挤到
  //   第 2 位），用户报障「图1 应该直接和最后一张图交换位置」。
  //   四版语义：**压到哪张图 = 与它直接对调位置**（替换特效亮在那张图身上，中间
  //   的图不动）；两图之间缝隙 = 插入中间（边线提示）；拖出条外 = 取消；原地 = 不动。
  // getItems() → 图片数组的**当前**引用（不许缓存：privateAttach 发送后会换新数组）；
  // onReordered() → 换位完成后的重渲染（角标按位重排，图N 跟位置走）。
  function bindAttachStripDrag(strip, getItems, onReordered) {
    var dragState = null;   // { pointerId, from, mode, to, moved, startX, startY }
    function dragCells() {
      return Array.prototype.slice.call(strip.querySelectorAll(".attach-item"));
    }
    function clearDropMarks() {
      strip.querySelectorAll(".is-drop-before,.is-drop-after,.is-drop-on").forEach(function (n) {
        n.classList.remove("is-drop-before", "is-drop-after", "is-drop-on");
      });
    }
    // 光标压中的格子（严格矩形内=「落到这张图上」）；没压中返回 -1
    function cellFromPoint(x, y) {
      var list = dragCells();
      for (var j = 0; j < list.length; j += 1) {
        var r = list[j].getBoundingClientRect();
        if (x >= r.left && x <= r.right && y >= r.top && y <= r.bottom) { return j; }
      }
      return -1;
    }
    // 缝隙插入缝：0=最前，n=最后（支持换行排布：先按行定位再按 x 中线分缝）
    function slotFromPoint(x, y) {
      var list = dragCells();
      var to = 0;
      for (var j = 0; j < list.length; j += 1) {
        var r = list[j].getBoundingClientRect();
        if (y > r.bottom) { to = j + 1; continue; }   // 指针在这格所在行之下 → 排它后面
        if (y < r.top) { break; }                     // 指针在它所在行之上 → 到此为止
        if (x > r.left + r.width / 2) { to = j + 1; }
      }
      return to;
    }
    function markTarget(mode, to, from) {
      clearDropMarks();
      if (to === null) { return; }
      var list = dragCells();
      if (mode === "cell") {
        if (to !== from && list[to]) { list[to].classList.add("is-drop-on"); }   // 替换特效亮在目标图
        return;
      }
      if (to === from || to === from + 1) { return; }   // 原地缝=无提示
      if (to < list.length) {
        list[to].classList.add("is-drop-before");
      } else {
        list[list.length - 1].classList.add("is-drop-after");
      }
    }
    function finishDrag(apply) {
      var d = dragState;
      dragState = null;
      if (!d) { return; }
      clearDropMarks();
      var list = dragCells();
      if (d.from < list.length) { list[d.from].classList.remove("is-dragging"); }
      if (!apply || !d.moved || d.to === null) {
        return;   // 条外松手 / 没拖动 ⇒ 顺序不动
      }
      var items = getItems();
      if (!items || d.from >= items.length) { return; }
      var to = d.to;
      if (d.mode === "cell") {
        // 压图：与目标图**直接对调位置**（四版语义）——中间的图不动。
        // 三版「插到目标位置+顺移」让「图1↔末张」变成 [末,图1,中]（图1 被挤到
        // 第 2 位）；用户口径：图1 应该直接和最后一张交换位置。
        if (to === d.from) { return; }   // 原地
        var swapped = items[d.from];
        items[d.from] = items[to];
        items[to] = swapped;
      } else {
        // 缝隙：插入到两张图之间（原地缝=不动）
        if (to === d.from || to === d.from + 1) { return; }
        if (to > d.from) { to -= 1; }   // 先摘掉，插入缝左移一位
        var movedSlot = items.splice(d.from, 1)[0];
        items.splice(to, 0, movedSlot);
      }
      onReordered();
    }

    strip.addEventListener("pointerdown", function (ev) {
      if (ev.button !== 0) { return; }
      var cell = ev.target.closest ? ev.target.closest(".attach-item") : null;
      if (!cell || !strip.contains(cell)) { return; }
      if (ev.target.closest && ev.target.closest(".attach-x")) { return; }   // × 留给 click
      var list = dragCells();
      var idx = list.indexOf(cell);
      if (idx < 0) { return; }
      dragState = {
        pointerId: ev.pointerId, from: idx, to: idx, moved: false,
        startX: ev.clientX, startY: ev.clientY
      };
      try { cell.setPointerCapture(ev.pointerId); } catch (ignore) { /* 无捕获也能跑 */ }
    });
    strip.addEventListener("pointermove", function (ev) {
      if (!dragState || ev.pointerId !== dragState.pointerId) { return; }
      if (!dragState.moved) {
        // 5px 阈值：区分「点击」和「拖拽」
        if (Math.abs(ev.clientX - dragState.startX) + Math.abs(ev.clientY - dragState.startY) < 5) {
          return;
        }
        dragState.moved = true;
        var list = dragCells();
        if (dragState.from < list.length) { list[dragState.from].classList.add("is-dragging"); }
      }
      ev.preventDefault();
      // 先看压没压中某张图（=替换）；没压中再算缝隙（=插入）；条外=取消
      var cell = cellFromPoint(ev.clientX, ev.clientY);
      if (cell >= 0) {
        dragState.mode = "cell";
        dragState.to = cell;
      } else {
        var sr = strip.getBoundingClientRect();
        if (ev.clientY < sr.top - 12 || ev.clientY > sr.bottom + 12) {
          dragState.mode = "none";
          dragState.to = null;
        } else {
          dragState.mode = "slot";
          dragState.to = slotFromPoint(ev.clientX, ev.clientY);
        }
      }
      markTarget(dragState.mode, dragState.to, dragState.from);
    });
    strip.addEventListener("pointerup", function (ev) {
      if (!dragState || ev.pointerId !== dragState.pointerId) { return; }
      finishDrag(true);
      // 2026-12-05「时刻战备」：拖拽收尾后焦点归还私聊文本框（群聊视图由守卫自动 no-op）
      focusPrivateText();
    });
    strip.addEventListener("pointercancel", function () {
      finishDrag(false);
      focusPrivateText();
    });
  }

  function renderRowsInto(box, rows, roles) {
    box.innerHTML = "";
    if (!rows.length) {
      var hint = document.createElement("div");
      hint.className = "muted script-hint";
      // 2026-12-05：拆两行，第一行说明状态、第二行给操作指引
      hint.innerHTML = "还没有台词。<br>点「添加消息」挑个角色写一句。";
      box.appendChild(hint);
      return;
    }
    // 图N 角标**跨行全局续号**（第 1 行 2 张 = 图1/图2，第 2 行首图 = 图3）——
    // 与真模式投递「[图N]」、时间线「（图N）」同一套数字，「第 3 张图片」才钉得住。
    var imgBase = 0;
    rows.forEach(function (row, index) {
      box.appendChild(scriptRowEl(row, index, roles, rows, imgBase));
      imgBase += (row.images || []).length;
    });
    // 2026-12-20：行内「替我想」按钮按角色/正常幕重新判显隐与禁用
    if (typeof syncSuggestExclusive === "function") { syncSuggestExclusive(); }
  }

  function scriptRowEl(row, index, roles, list, imgBase) {
    var el = document.createElement("div");
    el.className = "script-row" + (row.member_id ? "" : " is-unassigned");
    el.dataset.suggestIndex = String(index);   // 群聊替我想行级 key（.script-row div = 一条流）

    // 2026-12-07：角色 + 台词包一层 .script-row-top（flex 3:7，不再用 grid 跨列）
    var top = document.createElement("div");
    top.className = "script-row-top";
    el.appendChild(top);

    var select = document.createElement("select");
    select.className = "script-speaker";
    // 2026-12-07：去掉「未指派 / 选角色」占位噪音——第一个选项就是「我的角色」，
    // 没角色时整个剧本窗已禁用，不用考虑空列表。
    roles.forEach(function (member) {
      var option = document.createElement("option");
      option.value = member.member_id;
      option.textContent = member.display_name;
      if (member.member_id === row.member_id) { option.selected = true; }
      select.appendChild(option);
    });
    // 长名被省略号吃掉的部分，鼠标悬浮 title 看全名
    select.title = row.speaker || "选择角色";
    select.onchange = function () {
      row.member_id = select.value;
      var member = memberById(select.value);
      row.speaker = member ? member.display_name : "";
      renderScriptRows();
    };
    top.appendChild(select);

    var input = document.createElement("input");
    input.type = "text";
    input.className = "script-text";
    input.value = row.text;
    input.placeholder = "台词…";
    input.oninput = function () { row.text = input.value; updateSubmitButtons(); if (typeof syncSuggestExclusive === "function") { syncSuggestExclusive(); } };
    input.ondblclick = function () { showLineEditor(input, row); };
    input.title = "双击查看详情";
    // 2026-12-15 用户改口径：回车=发送消息，Shift+回车=添加消息（原来反过来）。
    // 走按钮 .click() 而非直接调函数：自动沿用按钮的禁用/冻结态与 6 条封顶口径。
    // 输入法选词的回车（isComposing / keyCode 229）一律忽略。
    input.onkeydown = function (event) {
      if (event.isComposing || event.keyCode === 229 || event.key !== "Enter") { return; }
      event.preventDefault();
      var btn = $(event.shiftKey ? "add-line" : "submit-beat");
      if (btn && !btn.disabled) { btn.click(); }
    };
    // 2026-12-07：台词框高度 30px（对齐 DevTools 里调出的 element.style）
    input.style.height = "30px";
    top.appendChild(input);

    // 2026-12-20：「替我想」按钮已从台词输入框挪到下方 actions（「右移」旁边），见下。
    var speakerMember = memberById(row.member_id) || {};

    // 2026-12-07：四个按钮包一层 .script-row-actions（flex 横排）
    var actions = document.createElement("div");
    actions.className = "script-row-actions";
    actions.style.paddingTop = "5px";
    el.appendChild(actions);

    // 「插入图片」：行很挤只放图标（lucide image-plus，与私聊「发送图片」同款素材）。
    // 选中的图以略缩图条挂在这一行下方，× 可移除。
    var imgBtn = document.createElement("button");
    imgBtn.type = "button";
    imgBtn.className = "icon-btn row-img-btn";
    imgBtn.style.paddingLeft = "8px";
    imgBtn.title = "添加图片";
    imgBtn.innerHTML = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none"'
      + ' stroke="currentColor" stroke-width="2" stroke-linecap="round"'
      + ' stroke-linejoin="round" aria-hidden="true">'
      + '<path d="M16 5h6"></path><path d="M19 2v6"></path>'
      + '<path d="M21 11.5V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h7.5"></path>'
      + '<path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"></path>'
      + '<circle cx="9" cy="9" r="2"></circle></svg>';
    // 2026-12-07：图标后加文字「选择图片」（用户要求，跟私聊发送图片按钮同款）
    var imgLabel = document.createElement("span");
    imgLabel.textContent = "选择图片";
    imgBtn.appendChild(imgLabel);
    imgBtn.onclick = function () {
      state.scriptAttachTarget = row;
      var picker = $("script-attach-input");
      if (picker) { picker.click(); }
    };
    actions.appendChild(imgBtn);

    // ←→ 调整这一行在剧本里的位置 —— 顺序很重要：
    // 它决定 Bot 读到台词的先后，等同于真实群聊里群友发言的先后。
    var up = document.createElement("button");
    up.type = "button";
    up.className = "icon-btn";
    up.style.paddingRight = "7px";
    up.textContent = "左移";
    up.title = "左移一行";
    up.disabled = index === 0;
    up.onclick = function () { moveRow(list, index, -1); };
    actions.appendChild(up);

    var down = document.createElement("button");
    down.type = "button";
    down.className = "icon-btn";
    down.style.paddingRight = "7px";
    down.textContent = "右移";
    down.title = "右移一行";
    down.disabled = index === list.length - 1;
    down.onclick = function () { moveRow(list, index, 1); };
    actions.appendChild(down);

    // 2026-12-20：「替我想」按钮统一放在「右移」旁边（输入框位置不够）。
    // 傀儡 Bot 用原来的整轮任务；纯我的角色用精简版（辅助 LLM + SFW/NSFW 模板）。
    if (speakerMember.puppet) {
      var rowSuggest = document.createElement("button");
      rowSuggest.type = "button";
      rowSuggest.className = "maibot-button script-suggest";
      rowSuggest.textContent = "替我想";
      rowSuggest.title = "让这个傀儡 Bot 替我想一句台词";
      rowSuggest.disabled = !simpleSuggestHasRef("group", index);
      rowSuggest.onclick = function () {
        suggestThink({ rowIndex: index, memberId: row.member_id, btn: rowSuggest, rowEl: el });
      };
      actions.appendChild(rowSuggest);
    } else if (isPureMyRole(speakerMember)) {
      [["sfw", "替我想-SFW"], ["nsfw", "替我想-NSFW"]].forEach(function (spec) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "maibot-button script-simple-suggest";
        btn.dataset.style = spec[0];
        btn.textContent = spec[1];
        btn.title = "按" + spec[0].toUpperCase() + "模板帮「" + (speakerMember.display_name || "我的角色") + "」想一句台词";
        // 先按当前幕状态/输入内容定初值；按钮始终显示（禁用置灰），不隐藏
        var gateReady = simpleSuggestHasRef("group", index);
        btn.hidden = false;
        btn.disabled = !gateReady;
        btn.dataset.gate = gateReady ? "1" : "0";
        btn.onclick = function () {
          simpleSuggestThink({ style: spec[0], rowIndex: index, memberId: row.member_id, btn: btn });
        };
        actions.appendChild(btn);
        // 行重绘期间其它 UI 同步可能把 disabled 抹掉 ⇒ 下一帧再兜一次
        if (!gateReady) { setTimeout(function () { btn.disabled = true; }, 0); }
      });
    }

    var del = document.createElement("button");
    del.type = "button";
    del.className = "icon-btn is-danger script-row-delete";
    del.textContent = "删除";
    del.title = "删掉这一行";
    del.onclick = function () { removeRow(row); };
    actions.appendChild(del);
    // 2026-12-13：「替我想」执行中，删除位换成「放弃想」——
    // 防止后端还没跑完就把前端入口关掉（傀儡Bot 行才有这个按钮）
    // ★ 2026-12-15：严格按消息标签隔离 —— 只有「发起这次替我想的那一行」才换成
    //   「放弃想」；思考中新增的傀儡行照常显示「删除」，不共用全局 thinking 状态。
    if (speakerMember.puppet) {
      var ar = state.activeSuggestRow;
      var rowThinking = !!ar && suggestThinking()
        && String(ar.roomId) === String(state.currentRoomId || "")
        && String(ar.index) === String(index);
      var giveUp = document.createElement("button");
      giveUp.type = "button";
      giveUp.className = "icon-btn is-danger script-give-up";
      giveUp.textContent = "放弃想";
      giveUp.title = "停止这次替我想";
      giveUp.onclick = function () { stopSuggest(); };
      giveUp.hidden = !rowThinking;
      actions.appendChild(giveUp);
      del.hidden = rowThinking;
    }

    // 行下略缩图条：选了图才出现，图N 角标接着前面行的张数往下编。
    // 拖拽换位（行内，2026-11-30 三版·Pointer 自实现，实现在 bindAttachStripDrag）：
    //   压到哪张图=落到那张图的位置（替换特效亮在那张图上）；缝隙=插入中间。
    if ((row.images || []).length) {
      var strip = document.createElement("div");
      strip.className = "attach-strip";
      bindAttachStripDrag(strip, function () { return row.images; }, renderScriptRows);

      row.images.forEach(function (item, i) {
        var cell = document.createElement("div");
        cell.className = "attach-item";
        var img = document.createElement("img");
        img.src = item.dataUri;
        img.alt = "图" + (imgBase + i + 1);
        img.draggable = false;   // 拖拽由 pointer 流程接管，别让浏览器自己拖图片
        var no = document.createElement("span");
        no.className = "attach-no";
        no.textContent = "图" + (imgBase + i + 1);
        var x = document.createElement("button");
        x.type = "button";
        x.className = "attach-x";
        x.textContent = "×";
        x.title = "移除这张";
        x.addEventListener("click", function () {
          state.localUploads[item.upload_id] = "";   // 清引用（发送前撤回不算已发）
          row.images.splice(i, 1);
          renderScriptRows();
          updateSubmitButtons();
        });
        cell.appendChild(img);
        cell.appendChild(no);
        cell.appendChild(x);
        strip.appendChild(cell);
      });
      el.appendChild(strip);
    }
    return el;
  }

  function moveRow(list, index, delta) {
    var at = index + delta;
    if (at < 0 || at >= list.length) { return; }
    // 2026-12-08：FLIP 滑动特效（像私聊/群聊拨片的 280ms 平滑移动）——
    // 移动前记录每行位置，重绘后把新行先"拉回"旧位置，下一帧过渡到新位置。
    var box = $("script-rows");
    var before = box ? Array.prototype.map.call(
      box.querySelectorAll(".script-row"), function (el) {
        var r = el.getBoundingClientRect();
        return { x: r.left, y: r.top };
      }
    ) : [];
    var moved = list[index];
    list[index] = list[at];
    list[at] = moved;
    renderScriptRows();
    if (!box || before.length < 2) { return; }
    var after = box.querySelectorAll(".script-row");
    // 只让「被移动的行」和「跟它交换位置的行」滑动（其余行不动，跟拨片一样只有滑块动）
    var pair = [index, at].sort(function (a, b) { return a - b; });
    pair.forEach(function (i) {
      var el = after[i];
      var old = before[i === index ? at : index];   // 该行移动前所在位置
      if (!el || !old) { return; }
      var r = el.getBoundingClientRect();
      var dx = old.x - r.left;
      var dy = old.y - r.top;
      if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) { return; }
      el.style.transition = "none";
      el.style.transform = "translate(" + dx + "px," + dy + "px)";
      // 强制 reflow：确保浏览器先渲染"拉回旧位置"这一帧，下一帧才过渡
      void el.offsetWidth;
      requestAnimationFrame(function () {
        el.style.transition = "transform 280ms cubic-bezier(.4, 0, .2, 1)";
        el.style.transform = "";
      });
      setTimeout(function () {
        el.style.transition = "";
        el.style.transform = "";
      }, 320);
    });
  }

  function removeRow(row) {
    var at = state.scriptRows.indexOf(row);
    if (at < 0) { return; }
    state.scriptRows.splice(at, 1);
    // 2026-12-08：只摘掉这一行的 DOM，别整表重建（否则其他行的下拉框会抖）
    var box = $("script-rows");
    var el = box.querySelectorAll(".script-row")[at];
    if (el && el.parentNode) { el.parentNode.removeChild(el); }
    if (!state.scriptRows.length) { renderScriptRows(); }
    else { refreshScriptRowChrome(); cacheScriptRowDom(); }
    syncComposerHeightForRows();   // ★ 2026-12-10：删行后按行数切回矮挡（如 4→3）
    updateSubmitButtons();
  }

  function addRowTo(list, preferMemberId) {
    // ★ 2026-12-11：最多 6 条消息标签（两行封顶）⇒ 第 7 条直接拒绝。
    if (list.length >= 6) { return; }
    var roles = myRoleMembers(currentRoom());
    var pick = preferMemberId || "";
    if (!pick) {
      // 沿用上一行的角色：连续说同一个角色最常见
      var last = list[list.length - 1];
      if (last && last.member_id && memberById(last.member_id)) {
        pick = last.member_id;
      } else if (roles.length) {
        pick = roles[0].member_id;
      }
    }
    var member = memberById(pick);
    var newRow = {
      member_id: pick,
      speaker: member ? member.display_name : "",
      text: "",
      images: []   // 用户发图（2026-11-29）：这一行带的图 [{upload_id, dataUri, name}]
    };
    list.push(newRow);
    // 2026-12-08：只追加新行，不整表重绘 —— 宿主的 .wx-select 会重新包装每个 select，
    // 整表重建会让已有行的角色下拉框闪一下（用户报「抖动」）。
    var box = $("script-rows");
    var hint = box.querySelector(".script-hint");
    if (hint) { hint.parentNode.removeChild(hint); }
    var imgBase = 0;
    for (var i = 0; i < list.length - 1; i += 1) { imgBase += (list[i].images || []).length; }
    box.appendChild(scriptRowEl(newRow, list.length - 1, roles, list, imgBase));
    updateSubmitButtons();
    syncComposerHeightForRows();   // ★ 2026-12-10：新增标签后按行数切高度挡位
    var inputs = document.querySelectorAll("#script-rows .script-text");
    if (inputs.length) { inputs[inputs.length - 1].focus(); }
  }


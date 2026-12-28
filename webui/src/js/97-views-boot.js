  /* ── 视图切换 ─────────────────────────────────────────── */

  function switchView(view) {
    state.currentView = view;
    var isPrivate = view === "private";
    // 2026-12-07：点/切到某个拨片 ⇒ 清掉该视图所有未读（气泡随之消失）
    // 2026-12-12：私聊未读按「对方 × 我的角色」对计 ⇒ 只清**马上要看的那一对**，
    //   别的对（如傀儡 22 那一对）用户还没看过，不能因为切了一下拨片就消失。
    if (isPrivate) {
      var pairNow = peerPairKey(state.currentPeerId, state.privateSpeaker);
      delete unread.peer[pairNow];
      markRead("peer", pairNow);
    } else {
      unread.room = {};
      // 2026-12-24 P1-4：切到群聊视图 = 清空全部群聊未读（服务端游标同步推进）。
      markAllRoomsRead();
    }
    refreshUnreadBadges();
    // ⚠️ **私聊线程懒加载**：bootstrap 一次带全部线程会超过宿主 API 上限（512 KiB）
    if (isPrivate) {
      if (!(state.privateThreads || []).length) {
        loadPrivateThreads();
      } else {
        // 2026-12-24：切回私聊时补拉当前对的时间线（分页后只按需拉）
        loadPrivateThreads(false, true).then(function () {
          if (state.currentView === "private") { renderPrivate(); }
        });
      }
    }
    // 换视图时把还开着的确认气泡收掉（两个视图各有一份，别串场）
    state.truncateTarget = null;
    // 2026-12-08：只认真正的视图拨片（带 data-view）。角色弹窗也用 .viewtab 做拨片，
    // 但它没有 data-view —— 若被这里扫到，getAttribute 返回 null，遇到 switchView(null)
    // 时 null===null 会把弹窗两个按钮全点亮，滑动高亮就卡死了。
    var tabs = document.querySelectorAll(".viewtab[data-view]");
    for (var i = 0; i < tabs.length; i += 1) {
      tabs[i].classList.toggle("is-active", tabs[i].getAttribute("data-view") === view);
    }
    // 2026-12-11：切视图时行数高度会从标签式挡位跳到 8:2，
    // 带 transition 就会看到「瞬间变矮」动画 ⇒ 这一帧先禁用过渡。
    var mainEl = document.querySelector(".main");
    if (mainEl) {
      mainEl.classList.add("no-grid-transition");
      void mainEl.offsetWidth;
      requestAnimationFrame(function () { mainEl.classList.remove("no-grid-transition"); });
    }
    // 中栏：群聊时间线 / 私聊时间线
    $("stage-view").hidden = isPrivate;
    $("private-view").hidden = !isPrivate;
    // 右栏：两套独立的剧本窗口
    $("composer").hidden = isPrivate;
    $("composer-private").hidden = !isPrivate;
    // 左栏：私聊没有「房间」这回事，只列私聊对象 + 我的角色
    $("panel-rooms").hidden = isPrivate;
    $("panel-members").hidden = isPrivate;
    $("panel-private").hidden = !isPrivate;
    $("panel-my-roles").hidden = !isPrivate;
    // 2026-12-20：隐藏期间渲染的列表，选中绿块 opacity=0；切回可见时重放一次，
    // 保证只有一个选项时那一行永远有选中态，不再空着。
    requestAnimationFrame(function () {
      ["roomlist", "private-peers", "my-roles"].forEach(function (id) {
        var list = $(id);
        if (list && typeof list.__selectionSlidePlace === "function") { list.__selectionSlidePlace(); }
      });
    });
    if (isPrivate) {
      renderPrivate();
      renderPrivatePeers();
      renderMyRoles();   // 2026-12-26：原来连着调了两次（函数内部先清空再重建，等价于白跑一遍），去掉重复
      renderPrivateTurnState();
    }
    syncComposerMode();   // 2026-12-08：切视图后按新归属重算群聊消息窗样式
    if (!isPrivate && typeof syncSuggestExclusive === "function") { syncSuggestExclusive(); }
    refreshUnreadBadges();
  }

  /* ── 启动 ─────────────────────────────────────────────── */

  /* ── 「麦麦找你」配置浮层（2026-12-01）────────────────────────────── */

  // 麦麦Bot 里「可用」的 Bot（顺序与左栏「麦麦Bot」一致：最近聊过的在前，其余按名字）
  function proactiveAvailableBots() {
    var bots = (state.managedBots || []).map(function (managed) {
      var full = memberById(managed.peer_member_id) || {};
      return {
        member_id: managed.peer_member_id,
        label: full.display_name || managed.peer_name || managed.bot_name || "未命名 Bot",
        status: managed.status || full.status || "",
        last: lastChatTime(managed.peer_member_id),
      };
    });
    // 不可用的 Bot（被关闭 / 出 bug）不进下拉、也不参与默认配对
    bots = bots.filter(function (b) { return botAvailable(b.status); });
    bots.sort(function (a, b) {
      if (a.last !== b.last) {
        if (!a.last) { return 1; }
        if (!b.last) { return -1; }
        return a.last < b.last ? 1 : -1;
      }
      return String(a.label).localeCompare(String(b.label), "zh-CN");
    });
    return bots;
  }

  function proactiveBotOptions() {
    return proactiveAvailableBots().map(function (b) {
      return { value: b.member_id, label: b.label };
    });
  }

  function proactivePairKey(botId, roleId) {
    return String(botId || "") + "\u0000" + String(roleId || "");
  }

  // 2026-12-09：详情窗「主动私聊」只服务当前 Bot（roleDetailMemberId）
  function proactiveCurrentBotId() {
    return roleDetailMemberId || state.currentPeerId || "";
  }
  function proactivePairsForBot(botId) {
    return ((state.proactiveDraft && state.proactiveDraft.pairs) || []).filter(function (p) {
      return p.bot_member_id === botId;
    });
  }

  // 按「当前 Bot 的每一条私聊流」自动生成配对栏：流的 my_member_id = 我的角色。
  // 已有配置沿用原设置，没配过的默认关；其他 Bot 的配对原样保留，保存时不丢。
  function syncProactivePairsForBot(botId) {
    if (!botId || !state.proactiveDraft) { return; }
    var roleOk = {};
    proactiveRoleOptions().forEach(function (o) { roleOk[o.value] = true; });
    var existing = state.proactiveDraft.pairs || [];
    var seen = {};
    var generated = [];
    (state.privateThreads || []).forEach(function (thread) {
      if (thread.peer_member_id !== botId) { return; }
      var roleId = thread.my_member_id || "";
      if (!roleOk[roleId]) { return; }
      var key = proactivePairKey(botId, roleId);
      if (seen[key]) { return; }
      seen[key] = true;
      var found = null;
      existing.forEach(function (p) {
        if (proactivePairKey(p.bot_member_id, p.role_member_id) === key) { found = p; }
      });
      generated.push(found || {
        id: key, enabled: false, bot_member_id: botId, role_member_id: roleId,
        silence_min: 60, silence_max: 90, daily_max: 5, quiet: []
      });
    });
    state.proactiveDraft.pairs = existing.filter(function (p) { return p.bot_member_id !== botId; })
      .concat(generated);
  }

  // 2026-12-09：滚轮切换配对栏用「当前索引」而不是原生 scrollTop —— 配对栏
  // 高度不一致时原生滚动会露出半栏，索引切换永远只显示一整栏，上/下都可靠。
  var proactiveViewIndex = 0;
  function showProactivePair(idx, flash) {
    var box = $("proactive-pairs");
    if (!box) { return; }
    var rows = Array.prototype.slice.call(box.querySelectorAll(".proactive-pair"));
    if (!rows.length) { return; }
    var next = Math.max(0, Math.min(rows.length - 1, idx));
    // 每次都强制应用 hidden：重绘后的新行默认可见，不能因为索引没变就跳过
    proactiveViewIndex = next;
    rows.forEach(function (row, i) { row.hidden = i !== proactiveViewIndex; });
    // 2026-12-23：滚轮切栏时同步配对 ID 下拉框的选中值
    box.querySelectorAll(".proactive-pair-index").forEach(function (sel) {
      sel.value = String(proactiveViewIndex);
    });
    if (flash) {
      var head = rows[proactiveViewIndex].querySelector(".proactive-pair-head");
      if (head) {
        head.classList.remove("is-flash");
        void head.offsetWidth;   // 强制重排，保证连续滚动也能重放动画
        head.classList.add("is-flash");
      }
    }
  }
  function stepProactiveScroller(direction) {
    showProactivePair(proactiveViewIndex + direction, true);
  }

  // 「添加一对」的默认值 = 第一个还没被占用的（可用 Bot × 我的角色）组合：
  // 先沿同一个 Bot 换下一个角色；该 Bot 的所有角色都用完了再换下一个 Bot、从第一个角色起。
  function proactiveNextFreePair() {
    var bots = proactiveAvailableBots();
    var roles = proactiveRoleOptions();
    var used = {};
    ((state.proactiveDraft && state.proactiveDraft.pairs) || []).forEach(function (p) {
      if (p.bot_member_id && p.role_member_id) {
        used[proactivePairKey(p.bot_member_id, p.role_member_id)] = true;
      }
    });
    for (var i = 0; i < bots.length; i += 1) {
      for (var j = 0; j < roles.length; j += 1) {
        if (!used[proactivePairKey(bots[i].member_id, roles[j].value)]) {
          return { bot_member_id: bots[i].member_id, role_member_id: roles[j].value };
        }
      }
    }
    return null;
  }

  // 其它配对已经占用的组合：同一角色下占用的 Bot、同一 Bot 下占用的角色
  // ⇒ 下拉里把这些选项置灰，杜绝出现两个相同的配对栏。
  function proactiveTakenFor(pair) {
    var bots = {};
    var roles = {};
    ((state.proactiveDraft && state.proactiveDraft.pairs) || []).forEach(function (other) {
      if (other === pair) { return; }
      if (String(other.role_member_id) === String(pair.role_member_id)) {
        bots[String(other.bot_member_id)] = true;
      }
      if (String(other.bot_member_id) === String(pair.bot_member_id)) {
        roles[String(other.role_member_id)] = true;
      }
    });
    return { bots: bots, roles: roles };
  }

  function updateProactiveAddBtn() { /* 2026-12-24：旧入口已删，保留空函数兼容调用 */ }

  // 「麦麦找你」入口按钮：没有可用 Bot 或没有我的角色时禁用（tooltip 说明原因）
  var PROACTIVE_ENTRY_TITLE = "设置哪个 Bot 主动找哪个角色";

  function updateProactiveEntryBtn() { /* 2026-12-24：旧入口已删，保留空函数兼容调用 */ }

  function proactiveRoleOptions() {
    return (state.myRoles || []).map(function (m) {
      return { value: m.member_id, label: m.display_name || m.member_id };
    });
  }

  function proactiveMakeSelect(options, selected, placeholder, disabledSet) {
    var sel = document.createElement("select");
    // 2026-12-07：不再创建「（选一个…）」占位项——新配对由 proactiveNextFreePair
    // 自动填充 bot/role，永远有真实值；下方「（已失效）」兜底保留（数据不丢）。
    void placeholder;
    options.forEach(function (o) {
      var opt = document.createElement("option");
      opt.value = o.value;
      opt.textContent = o.label;
      // 已经被别的配对占用的组合置灰（当前选中的这一项除外）
      if (disabledSet && disabledSet[String(o.value)] && o.value !== selected) {
        opt.disabled = true;
      }
      if (o.value === selected) { opt.selected = true; }
      sel.appendChild(opt);
    });
    // 已保存的值若不在当前候选里（角色/Bot 被删了）⇒ 补一个占位选项，别丢数据
    if (selected && !options.some(function (o) { return o.value === selected; })) {
      var gone = document.createElement("option");
      gone.value = selected;
      gone.textContent = "（已失效）";
      gone.selected = true;
      sel.appendChild(gone);
    }
    return sel;
  }

  function proactiveHourSelect(selected, allowBlank) {
    var sel = document.createElement("select");
    sel.className = "proactive-quiet-select";
    var hours = allowBlank ? [""] : [];
    for (var h = 0; h < 24; h += 1) {
      hours.push((h < 10 ? "0" + h : "" + h) + ":00");
    }
    // 老数据若不是整点，也补一个占位选项，避免丢值
    if (selected && hours.indexOf(selected) < 0) { hours.push(selected); }
    hours.forEach(function (v) {
      var opt = document.createElement("option");
      opt.value = v;
      opt.textContent = v || "—";
      if (v === (selected || "")) { opt.selected = true; }
      sel.appendChild(opt);
    });
    return sel;
  }

  // blank=true：新增的第 2/3 段不带默认值（首段仍用 01:00–08:00）
  function proactiveQuietRow(span, blank) {
    var row = document.createElement("div");
    row.className = "proactive-quiet-row";
    var start = proactiveHourSelect(span && span.start ? span.start : (blank ? "" : "01:00"), blank);
    row.appendChild(start);
    var dash = document.createElement("span");
    dash.className = "muted";
    dash.textContent = "–";
    row.appendChild(dash);
    var end = proactiveHourSelect(span && span.end ? span.end : (blank ? "" : "08:00"), blank);
    row.appendChild(end);
    var del = document.createElement("button");
    del.type = "button";
    del.className = "icon-btn";
    del.textContent = "删除";
    del.title = "删除这个时段";
    row.appendChild(del);
    return { row: row, start: start, end: end, del: del };
  }

  // 折叠状态缓存：优先落 localStorage —— 宿主切走插件页再回来会重建 iframe，
  // 只放内存里的话回来就全展开了（用户反馈）。隐私模式/沙箱禁存储则退回内存。
  var proactiveCollapsed = (function () {
    try {
      return JSON.parse(localStorage.getItem("maiknock_proactive_collapsed") || "{}") || {};
    } catch (e) {
      return {};
    }
  })();

  function saveProactiveCollapsed() {
    try {
      localStorage.setItem("maiknock_proactive_collapsed", JSON.stringify(proactiveCollapsed));
    } catch (e) { /* 忽略：退回内存态 */ }
  }

  function proactivePairBlock(pair, index) {
    var block = document.createElement("div");
    block.className = "proactive-pair";
    // 稳定 id：折叠状态按 id 缓存；新增对先在本地生成一个（保存时后端照收）
    if (!pair.id) {
      pair.id = "p_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 7);
    }

    var head = document.createElement("div");
    head.className = "proactive-pair-head";
    // 2026-12-23：配对 ID 做成下拉框，让用户一眼看到还有其它配对可切；
    // 滚轮切换仍保留（showProactivePair 会同步这里的选中值）。
    var title = document.createElement("select");
    title.className = "proactive-pair-index";
    title.title = "切换配对栏，滚轮也行";
    var pairTotal = proactivePairsForBot(proactiveCurrentBotId()).length;
    for (var pi = 0; pi < pairTotal; pi += 1) {
      var opt = document.createElement("option");
      opt.value = String(pi);
      opt.textContent = "配对 " + (pi + 1);
      title.appendChild(opt);
    }
    title.value = String(index);
    title.onchange = function () { showProactivePair(parseInt(title.value, 10) || 0, true); };
    head.appendChild(title);

    // 已被其它配对占用的组合（同一角色下的 Bot、同一 Bot 下的角色）⇒ 下拉置灰
    var taken = proactiveTakenFor(pair);

    // 每对独立开关：勾选=启用这一对，标签显示要执行的动作（停用/启用）
    var toggleLabel = document.createElement("label");
    toggleLabel.className = "proactive-pair-toggle";
    var toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.checked = pair.enabled !== false;
    var toggleText = document.createElement("span");
    toggleText.textContent = toggle.checked ? "启用中" : "停用中";
    toggleLabel.appendChild(toggle);
    toggleLabel.appendChild(toggleText);
    head.appendChild(toggleLabel);

    // 2026-12-09：展开/删除按钮已取消 —— 配对栏按私聊流自动生成，内容常开
    var body = document.createElement("div");
    body.className = "proactive-pair-body";
    block.appendChild(head);
    block.appendChild(body);
    if (pair.enabled === false) { block.classList.add("is-disabled"); }
    toggle.onchange = function () {
      pair.enabled = toggle.checked;
      toggleText.textContent = toggle.checked ? "启用中" : "停用中";
      block.classList.toggle("is-disabled", !toggle.checked);
      // 2026-12-09：这一对自己的开关，绝不能联动「开启/关闭此Bot的所有配对」总开关
      queueProactiveAutosave();
    };

    // 2026-12-23：麦麦Bot / 我的角色 改为输入框、左右并排，只读禁用。
    // 只展示配对 ID 对应的可读名字，禁止编辑，避免改名字导致 ID 对不上。
    var pairRow = document.createElement("div");
    pairRow.className = "proactive-pair-row";
    function proactiveNameInput(options, currentId) {
      var found = options.filter(function (o) { return o.value === currentId; })[0];
      var input = document.createElement("input");
      input.type = "text";
      input.readOnly = true;
      input.disabled = true;
      input.value = found ? found.label : (currentId || "");
      input.dataset.memberId = currentId || "";
      return input;
    }
    void taken;

    // 1. 麦麦Bot（左）
    var botOpts = proactiveBotOptions();
    var botField = document.createElement("div");
    botField.className = "proactive-field";
    var botLabel = document.createElement("label");
    botLabel.textContent = "麦麦Bot";
    botField.appendChild(botLabel);
    botField.appendChild(proactiveNameInput(botOpts, pair.bot_member_id));
    pairRow.appendChild(botField);

    // 2. 我的角色（右）
    var roleOpts = proactiveRoleOptions();
    var roleField = document.createElement("div");
    roleField.className = "proactive-field";
    var roleLabel = document.createElement("label");
    roleLabel.textContent = "我的角色";
    roleField.appendChild(roleLabel);
    roleField.appendChild(proactiveNameInput(roleOpts, pair.role_member_id));
    pairRow.appendChild(roleField);
    body.appendChild(pairRow);

    // 3. 频率（每对独立）
    var freqLabel = document.createElement("span");
    freqLabel.className = "muted";
    freqLabel.textContent = "主动私聊的频率";
    body.appendChild(freqLabel);
    var freqRow = document.createElement("div");
    freqRow.className = "proactive-freq-row";
    var silenceField = document.createElement("div");
    silenceField.className = "proactive-field";
    var silenceLabel = document.createElement("label");
    silenceLabel.textContent = "冷场（分钟）";
    silenceField.appendChild(silenceLabel);
    var silenceInput = document.createElement("input");
    silenceInput.type = "text";
    silenceInput.inputMode = "numeric";
    silenceInput.value = pair.silence_min;
    silenceInput.oninput = function () { var c = silenceInput.value.replace(/[^0-9]/g, ""); if (c !== silenceInput.value) { silenceInput.value = c; } };
    silenceField.appendChild(silenceInput);
    freqRow.appendChild(silenceField);
    var dailyField = document.createElement("div");
    dailyField.className = "proactive-field";
    var dailyLabel = document.createElement("label");
    dailyLabel.textContent = "每天最多（次）";
    dailyField.appendChild(dailyLabel);
    var dailyInput = document.createElement("input");
    dailyInput.type = "text";
    dailyInput.inputMode = "numeric";
    dailyInput.value = pair.daily_max;
    dailyInput.oninput = function () { var c = dailyInput.value.replace(/[^0-9]/g, ""); if (c !== dailyInput.value) { dailyInput.value = c; } };
    dailyField.appendChild(dailyInput);
    freqRow.appendChild(dailyField);
    body.appendChild(freqRow);

    // 4. 免打扰时段（每对可多段）
    var quietHead = document.createElement("div");
    quietHead.className = "proactive-quiet-head";
    var quietLabel = document.createElement("span");
    quietLabel.className = "muted";
    quietLabel.textContent = "免打扰时段";
    quietHead.appendChild(quietLabel);
    var quietAdd = document.createElement("button");
    quietAdd.type = "button";
    quietAdd.className = "icon-btn";
    quietAdd.textContent = "＋ 添加";
    quietHead.appendChild(quietAdd);
    body.appendChild(quietHead);
    var quietBox = document.createElement("div");
    quietBox.className = "proactive-quiet-list";
    body.appendChild(quietBox);

    // 2026-12-09：最多三个时段，防止配对栏无限长高
    function updateQuietAdd() {
      var n = quietBox.querySelectorAll(".proactive-quiet-row").length;
      quietAdd.disabled = n >= 3;
      quietAdd.title = n >= 3 ? "最多加 3 个免打扰时段" : "";
    }
    function syncQuiet() {
      var spans = [];
      quietBox.querySelectorAll(".proactive-quiet-row").forEach(function (r) {
        var selects = r.querySelectorAll("select");
        var s = (selects[0].value || "").trim();
        var e = (selects[1].value || "").trim();
        // 2026-12-09：第 2/3 段没填完整就不保存 ⇒ 下次切换时自然消失
        if (s && e) { spans.push({ start: s, end: e }); }
      });
      pair.quiet = spans;
      queueProactiveAutosave();
    }
    function appendQuietRow(span, blank) {
      var q = proactiveQuietRow(span, blank);
      q.del.onclick = function (event) {
        event.stopPropagation();
        q.row.remove();
        syncQuiet();
        if (!quietBox.children.length) { renderQuietEmpty(); }
        updateQuietAdd();
      };
      q.start.onchange = syncQuiet;
      q.end.onchange = syncQuiet;
      quietBox.appendChild(q.row);
      updateQuietAdd();
    }
    function renderQuietEmpty() {
      if (quietBox.children.length) { return; }
      var empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "（不设时段 = 随时都可以找）";
      quietBox.appendChild(empty);
    }
    (pair.quiet || []).slice(0, 3).forEach(function (span) { appendQuietRow(span, false); });
    if (pair.quiet && pair.quiet.length > 3) { pair.quiet = pair.quiet.slice(0, 3); }
    renderQuietEmpty();
    updateQuietAdd();
    quietAdd.onclick = function () {
      if (quietBox.querySelectorAll(".proactive-quiet-row").length >= 3) { return; }
      var empty = quietBox.querySelector(":scope > .muted");
      if (empty) { empty.remove(); }
      // 第一段给默认值；已有段落后再加的第 2/3 段留空
      var hasRows = quietBox.querySelectorAll(".proactive-quiet-row").length > 0;
      appendQuietRow(null, hasRows);
      syncQuiet();
    };

    // 双向绑定到 draft（Bot/角色输入框已在 proactiveNameInput 内绑定）
    silenceInput.onchange = function () { pair.silence_min = parseInt(silenceInput.value, 10) || 60; queueProactiveAutosave(); };
    dailyInput.onchange = function () { pair.daily_max = parseInt(dailyInput.value, 10) || 5; queueProactiveAutosave(); };

    return block;
  }

  function renderProactivePairs() {
    var box = $("proactive-pairs");
    if (!box) { return; }
    box.innerHTML = "";
    // 2026-12-09：只显示当前 Bot 的配对（按私聊流自动生成）
    var pairs = proactivePairsForBot(proactiveCurrentBotId());
    pairs.forEach(function (pair, i) {
      box.appendChild(proactivePairBlock(pair, i));
    });
    if (!pairs.length) {
      var empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "这个 Bot 还没有私聊流，所以没有配对栏。";
      box.appendChild(empty);
    }
    showProactivePair(proactiveViewIndex);   // 永远只显示当前一栏
    updateProactiveAddBtn();
  }

  // 2026-12-09：总开关只管当前 Bot 的配对（不再一键改所有 Bot）
  function syncProactiveMaster(botId) {
    botId = botId || proactiveCurrentBotId();
    var pairs = proactivePairsForBot(botId);
    var on = pairs.length > 0 && pairs.every(function (p) { return p.enabled !== false; });
    var row = $("proactive-master");
    var check = $("proactive-master-check");
    var label = $("proactive-master-label");
    if (row) { row.classList.toggle("is-on", on); }
    if (check) { check.checked = on; }
    if (label) { label.textContent = on ? "关闭此Bot的所有配对" : "开启此Bot的所有配对"; }
  }

  // 2026-12-09：总开关只默默改数据 + 就地刷新已有行的状态文案，
  // 绝不重绘配对区（重绘会把隐藏的其他栏暴露出来，还会把窗口撑破）。
  function syncVisibleProactiveToggles(botId) {
    var box = $("proactive-pairs");
    if (!box) { return; }
    var pairs = proactivePairsForBot(botId);
    var rows = box.querySelectorAll(".proactive-pair");
    pairs.forEach(function (pair, i) {
      var row = rows[i];
      if (!row) { return; }
      var input = row.querySelector(".proactive-pair-toggle input");
      var text = row.querySelector(".proactive-pair-toggle span");
      var on = pair.enabled !== false;
      if (input) { input.checked = on; }
      if (text) { text.textContent = on ? "启用中" : "停用中"; }
      row.classList.toggle("is-disabled", !on);
    });
  }

  // 2026-12-09：读配置 + 渲染表单抽出来，独立浮层和详情窗「主动私聊」页共用。
  function loadProactiveDraft(ready) {
    enqueueQuery("proactive_config").then(function (data) {
      var cfg = (data && data.config) || { enabled: false, pairs: [] };
      // 同一组关系（Bot × 我的角色）只保留一个配对栏：老数据里的重复项在加载时去掉
      var seen = {};
      var pairs = [];
      (cfg.pairs || []).forEach(function (p) {
        var botId = p.bot_member_id || "";
        var roleId = p.role_member_id || "";
        if (botId && roleId) {
          var key = proactivePairKey(botId, roleId);
          if (seen[key]) { return; }
          seen[key] = true;
        }
        pairs.push({
          id: p.id || "",
          enabled: p.enabled !== false,
          bot_member_id: botId,
          role_member_id: roleId,
          silence_min: p.silence_min || 60,
          silence_max: p.silence_max || 90,
          daily_max: p.daily_max || 5,
          quiet: (p.quiet || []).map(function (s) { return { start: s.start || "", end: s.end || "" }; }),
        });
      });
      state.proactiveDraft = { enabled: !!cfg.enabled, pairs: pairs };
      var botId = proactiveCurrentBotId();
      syncProactivePairsForBot(botId);
      syncProactiveMaster(botId);
      renderProactivePairs();
      if (ready) { ready(); }
    }, function () {
      showPrivateError("读「麦麦找你」配置失败");
    });
  }

  function proactiveIsEmbedded() {
    var pop = $("proactive-pop");
    return !!(pop && pop.parentNode && pop.parentNode.id === "role-detail-proactive-pane");
  }

  function openProactivePop() {
    loadProactiveDraft(function () {
      // 2026-12-04：灰底和浮层同时出现（和「编辑」弹窗一致）
      var mask = $("proactive-mask");
      if (mask) { mask.hidden = false; }
      $("proactive-pop").hidden = false;
    });
  }

  function closeProactivePop() {
    var pop = $("proactive-pop");
    // 搬进详情窗后这个节点常驻可见，不能被独立浮层的关闭逻辑藏掉
    if (pop && !proactiveIsEmbedded()) { pop.hidden = true; }
    var mask = $("proactive-mask");
    if (mask) { mask.hidden = true; }
  }

  function addProactivePair() {
    if (!state.proactiveDraft) { state.proactiveDraft = { enabled: false, pairs: [] }; }
    // 默认值 = 第一个还没被占用的（可用 Bot × 我的角色）组合；都占满了就不加
    var next = proactiveNextFreePair();
    if (!next) { updateProactiveAddBtn(); return; }
    state.proactiveDraft.pairs.push({
      id: "",
      enabled: true,
      bot_member_id: next.bot_member_id,
      role_member_id: next.role_member_id,
      silence_min: 60,
      silence_max: 90,
      daily_max: 5,
      quiet: [],
    });
    renderProactivePairs();
  }

  // silent=true：表单改动自动落盘，不弹「已保存」提示（失败照样报错）
  function saveProactiveConfig(silent) {
    // 2026-12-09：总开关改为「此 Bot 的所有配对」⇒ 全局 enabled 由有没有启用的配对决定
    var pairs = (state.proactiveDraft && state.proactiveDraft.pairs) || [];
    var enabled = pairs.some(function (p) { return p.enabled !== false; });
    var cfg = {
      enabled: enabled,
      pairs: pairs.map(function (p) {
        return {
          id: p.id,
          enabled: p.enabled !== false,
          bot_member_id: p.bot_member_id,
          role_member_id: p.role_member_id,
          silence_min: p.silence_min || 60,
          silence_max: p.silence_max || 90,
          daily_max: p.daily_max || 5,
          quiet: p.quiet || [],
        };
      }),
    };
    enqueueAction("save_proactive_config", { config_json: JSON.stringify(cfg) }).then(function (result) {
      // 后端 shell_proactive_config_save 返回 {ok:true, config}，不是 {success:true}
      if (result && (result.ok === true || result.success === true)) {
        if (!silent) {
          closeProactivePop();
          setNotice($("private-script-error"), "ok", "「麦麦找你」配置已保存");
        }
      } else {
        showPrivateError("保存失败：" + ((result && result.error) || "未知错误"));
      }
    }, function (err) {
      showPrivateError("保存失败：" + (err && err.message ? err.message : err));
    });
  }

  // 2026-12-09：底部保存按钮已删 ⇒ 表单改动防抖自动落盘
  var proactiveAutosaveTimer = null;
  function queueProactiveAutosave() {
    if (proactiveAutosaveTimer) { clearTimeout(proactiveAutosaveTimer); }
    proactiveAutosaveTimer = setTimeout(function () {
      proactiveAutosaveTimer = null;
      saveProactiveConfig(true);
    }, 400);
  }

  // 2026-12-05：拖拽后保存顺序。本地已乐观更新，这里只管持久化与错误提示。
  // 新 action（reorder_rooms/peers）若后端未重载会 reject ⇒ 提示重启而不是笼统「保存失败」。
  function saveReorder(action, ids, label, extra) {
    var payload = { order: ids };
    if (extra) { for (var k in extra) { if (extra.hasOwnProperty(k)) { payload[k] = extra[k]; } } }
    enqueueAction(action, payload).then(function (result) {
      if (result && result.ok === false) {
        showError(label + "排序未保存：" + (result.error || "未知错误"));
      }
    }).catch(function (error) {
      var msg = String((error && (error.message || error)) || "");
      // action 不存在 / 方法未注册 ⇒ 多数是后端 .py 改过但没重启
      if (/not found|unknown|不存在|未注册|no method|attribute/i.test(msg)) {
        showError(label + "排序已调整，但需重启麦麦后才会保存（后端接口未加载）");
      } else {
        showError(label + "排序保存失败：" + (msg || "请重启麦麦后重试"));
      }
    });
  }

  // 2026-12-05：列表行「鼠标拖拽换位置」——房间/私聊对象/我的角色共用。
  // 用法：installListDrag(listId, idAttr, onReorder)
  //   onReorder(newOrder) 收到重排后的 id 数组（含全部行），由调用方持久化。
  // 2026-12-09：拖拽换位后的 FLIP 滑动 —— 重绘前记位置，重绘后先把行拉回原位，
  // 下一帧过渡到新位置（跟台词行「左移/右移」同一套手感）。
  // 2026-12-09：选中行高亮滑动 —— 键盘/单击切换选中行时，绿块用同一条 280ms 过渡滑过去。
  // 2026-12-24：聊天室三个列表与控制台菜单共用这一套绿块滑动（itemSelector 可指定菜单选中态）
  function installSelectionSlide(listId, itemSelector) {
    var list = $(listId);
    if (!list) { return; }
    var curSelector = itemSelector || ":scope > li.is-current";
    var isSettingsNav = list.classList.contains("settings-nav");
    var slide = document.createElement("div");
    slide.className = isSettingsNav ? "row-slide settings-slide" : "row-slide";
    var obs;
    function place(instant) {
      if (slide.parentNode !== list) {
        obs.disconnect();
        list.insertBefore(slide, list.firstChild);
        obs.observe(list, { childList: true, attributes: true, subtree: true, attributeFilter: ["class"] });
      }
      var cur = list.querySelector(curSelector);
      // 列表只是被隐藏（如进控制台）时不要强行把绿块打成 opacity=0，
      // 否则重新可见且未重放 place() 时选中态会丢；等可见时再定位/显示。
      // 2026-12-25 D-10：无选中项（如删光最后一个角色）时隐藏绿块；仅「有选中但不可见」时保留现状
      if (!cur) { slide.style.opacity = "0"; return; }
      if (!cur.clientHeight) { return; }
      if (instant) { slide.style.transition = "none"; }
      slide.style.opacity = "1";
      slide.style.height = cur.offsetHeight + "px";
      slide.style.transform = "translateY(" + cur.offsetTop + "px)";
      if (instant) { void slide.offsetHeight; slide.style.transition = ""; }
      // 2026-12-24：绿块 280ms 滑到目标行后，行内按钮再变绿（保证 li 先绿、button 后绿）
      if (!isSettingsNav) {
        Array.prototype.forEach.call(list.querySelectorAll(":scope > li.is-btn-green"), function (li) {
          if (li !== cur) { li.classList.remove("is-btn-green"); }
        });
        if (!cur.classList.contains("is-btn-green")) {
          setTimeout(function () {
            if (cur.isConnected && cur.classList.contains("is-current")) { cur.classList.add("is-btn-green"); }
          }, 285);
        }
      }
    }
    // 2026-12-25 D-28：16ms 节流合并，子树批量 class 变化不再每次都强制重排
    var placeTimer = null;
    obs = new MutationObserver(function () {
      if (placeTimer) { return; }
      placeTimer = setTimeout(function () { placeTimer = null; place(); }, 16);
    });
    obs.observe(list, { childList: true, attributes: true, subtree: true, attributeFilter: ["class"] });
    // 2026-12-20：列表隐藏时渲染的绿块是 opacity=0；切到可见视图后要能手动重放
    list.__selectionSlidePlace = place;
    place(true);
  }

  function flipListRows(list, idAttr, before) {
    // 2026-12-09：先一次性读完所有新位置，再一次性写 transform —— 避免逐行
    // 读 getBoundingClientRect / 写 offsetWidth 造成强制重排，连带消息区抖一下。
    var rows = Array.prototype.slice.call(list.querySelectorAll("li[" + idAttr + "]"));
    var deltas = [];
    rows.forEach(function (el) {
      var old = before[el.getAttribute(idAttr)];
      var dy = (typeof old === "number") ? old - el.getBoundingClientRect().top : 0;
      deltas.push(Math.abs(dy) < 0.5 ? 0 : dy);
    });
    if (!deltas.some(function (d) { return d !== 0; })) { return; }
    // 选中绿块也在动时两套 280ms 过渡会抢同一帧 ⇒ 换位期间暂停它的过渡
    var slide = list.querySelector(".row-slide");
    if (slide) { slide.style.transition = "none"; }
    rows.forEach(function (el, i) {
      if (!deltas[i]) { return; }
      el.style.transition = "none";
      el.style.transform = "translateY(" + deltas[i] + "px)";
    });
    void list.offsetWidth;   // 只强制一次 reflow：先渲染「拉回原位」这一帧
    requestAnimationFrame(function () {
      rows.forEach(function (el, i) {
        if (!deltas[i]) { return; }
        el.style.transition = "transform 280ms cubic-bezier(.4, 0, .2, 1)";
        el.style.transform = "";
      });
    });
    setTimeout(function () {
      rows.forEach(function (el) { el.style.transition = ""; el.style.transform = ""; });
      if (slide) { slide.style.transition = ""; }
    }, 320);
  }

  function installListDrag(listId, idAttr, onReorder) {
    var list = $(listId);
    if (!list) { return; }
    var dragId = null;
    list.addEventListener("dragstart", function (ev) {
      // 行内按钮（改名/替换/删除…）不触发整行拖拽
      if (ev.target && ev.target.tagName === "BUTTON") { ev.preventDefault(); return; }
      var row = ev.target.closest("li");
      if (!row || !list.contains(row)) { return; }
      dragId = row.getAttribute(idAttr);
      row.classList.add("is-dragging");
      ev.dataTransfer.effectAllowed = "move";
      try { ev.dataTransfer.setData("text/plain", dragId); } catch (e) { /* noop */ }
      // 2026-12-09：去掉浏览器默认的拖拽快照 —— 选中行是绿底，会被「剥」出一块绿色方块跟着鼠标。
      // 用一张 1×1 透明图当拖影：拖拽本身照常，只是不再显示那个方块。
      try {
        var ghost = document.createElement("img");
        ghost.src = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
        ghost.style.position = "fixed";
        ghost.style.left = "-9999px";
        ghost.style.top = "0";
        document.body.appendChild(ghost);
        ev.dataTransfer.setDragImage(ghost, 0, 0);
        setTimeout(function () { if (ghost.parentNode) { ghost.parentNode.removeChild(ghost); } }, 0);
      } catch (e) { /* 老浏览器不支持 setDragImage 时保持原样 */ }
    });
    list.addEventListener("dragend", function () {
      dragId = null;
      Array.prototype.forEach.call(list.querySelectorAll("li"), function (li) {
        li.classList.remove("is-dragging", "is-drop-before", "is-drop-after");
      });
    });
    list.addEventListener("dragover", function (ev) {
      if (!dragId) { return; }
      ev.preventDefault();
      ev.dataTransfer.dropEffect = "move";
      var row = ev.target.closest("li");
      Array.prototype.forEach.call(list.querySelectorAll("li"), function (li) {
        li.classList.remove("is-drop-before", "is-drop-after");
      });
      if (!row || !list.contains(row) || row.getAttribute(idAttr) === dragId) { return; }
      var rect = row.getBoundingClientRect();
      row.classList.add(ev.clientY < rect.top + rect.height / 2 ? "is-drop-before" : "is-drop-after");
    });
    list.addEventListener("drop", function (ev) {
      if (!dragId) { return; }
      ev.preventDefault();
      var row = ev.target.closest("li");
      if (!row || !list.contains(row) || row.getAttribute(idAttr) === dragId) { return; }
      var rect = row.getBoundingClientRect();
      var after = ev.clientY >= rect.top + rect.height / 2;
      var ids = Array.prototype.map.call(
        list.querySelectorAll("li"), function (li) { return li.getAttribute(idAttr); }
      ).filter(Boolean);
      var from = ids.indexOf(dragId);
      var to = ids.indexOf(row.getAttribute(idAttr));
      if (from < 0 || to < 0) { return; }
      var beforeIds = ids.join("|");
      // 2026-12-09：记下旧位置，重绘后用 FLIP 让行滑到新位置
      var beforePos = {};
      Array.prototype.forEach.call(list.querySelectorAll("li[" + idAttr + "]"), function (li) {
        beforePos[li.getAttribute(idAttr)] = li.getBoundingClientRect().top;
      });
      ids.splice(from, 1);
      if (from < to) { to -= 1; }
      if (after) { to += 1; }
      ids.splice(to, 0, dragId);
      // 2026-12-07：拖拽换位置也要有换行音效（原来只有单击/键盘有）。
      // 只有真的换了顺序才响——拖回原位不响。
      if (ids.join("|") !== beforeIds) { sfx.play("tick", .3); }
      onReorder(ids);
      flipListRows(list, idAttr, beforePos);
      dragend();
    });
    function dragend() {
      dragId = null;
      Array.prototype.forEach.call(list.querySelectorAll("li"), function (li) {
        li.classList.remove("is-dragging", "is-drop-before", "is-drop-after");
      });
    }
  }


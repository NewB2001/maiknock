  /* ── 房间 ─────────────────────────────────────────────── */

  // 2026-12-11：关联组 = 靠「共有 Bot」连通的房间传递闭包（与后端时间锁口径一致）。
  // 同组同色、组内相邻；整组按「组内最近操作过的房间」排序。
  // 2026-12-11：用户要求只用黑灰两色、相邻关联组交替（#252525 / #3A3A3A）
  var ROOM_GROUP_COLORS = ["#252525", "#3A3A3A"];
  var roomGroupColorMap = {};
  function roomBotIds(room) {
    var out = {};
    (room && room.member_ids || []).forEach(function (id) {
      var m = memberById(id);
      if (m && m.kind === "bot") { out[String(id)] = true; }
    });
    return Object.keys(out);
  }
  function roomGroupSnapshot() {
    var rooms = state.rooms || [];
    var parent = {};
    rooms.forEach(function (r) { parent[String(r.room_id)] = String(r.room_id); });
    function find(x) {
      while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x]; }
      return x;
    }
    function union(a, b) {
      var ra = find(String(a)), rb = find(String(b));
      if (ra !== rb) { parent[rb] = ra; }
    }
    var botOwner = {};
    rooms.forEach(function (r) {
      roomBotIds(r).forEach(function (bid) {
        if (botOwner[bid] !== undefined) { union(botOwner[bid], r.room_id); }
        else { botOwner[bid] = String(r.room_id); }
      });
    });
    var groups = {};
    rooms.forEach(function (r, i) {
      var key = find(String(r.room_id));
      if (!groups[key]) { groups[key] = { rooms: [], bots: {}, score: -i }; }
      groups[key].rooms.push(r);
      roomBotIds(r).forEach(function (bid) { groups[key].bots[bid] = true; });
      groups[key].score = Math.max(groups[key].score, -i);
    });
    Object.keys(groups).forEach(function (key) {
      var g = groups[key];
      var ids = Object.keys(g.bots).sort();
      var groupKey = ids.join("|");
      g.color = "";
      if (!groupKey) { return; }
      // 按发现顺序分配尚未使用的颜色，保证不同组不撞色且同组稳定
      if (!roomGroupColorMap[groupKey]) {
        var used = {};
        Object.keys(roomGroupColorMap).forEach(function (k) { used[roomGroupColorMap[k]] = true; });
        var free = ROOM_GROUP_COLORS.filter(function (c) { return !used[c]; });
        roomGroupColorMap[groupKey] = free.length
          ? free[0]
          : ROOM_GROUP_COLORS[Object.keys(roomGroupColorMap).length % ROOM_GROUP_COLORS.length];
      }
      g.color = roomGroupColorMap[groupKey];
    });
    return groups;
  }
  function orderedRoomsForDisplay() {
    var rooms = state.rooms || [];
    if (rooms.length < 2) { return rooms.slice(); }
    var groups = roomGroupSnapshot();
    var touch = String(state.lastRoomTouchId || state.currentRoomId || "");
    var keys = Object.keys(groups);
    keys.sort(function (a, b) {
      var ga = groups[a], gb = groups[b];
      var ta = ga.rooms.some(function (r) { return String(r.room_id) === touch; }) ? 1 : 0;
      var tb = gb.rooms.some(function (r) { return String(r.room_id) === touch; }) ? 1 : 0;
      if (ta !== tb) { return tb - ta; }
      return gb.score - ga.score;
    });
    var out = [];
    keys.forEach(function (key) { out = out.concat(groups[key].rooms); });
    return out;
  }

  // 2026-12-15：空房 = 没有成员且没有聊天记录。只用来给房间名补 4px 占位对齐关联组行，
  // 不改任何业务状态；有成员或已有幕的房间不碰。
  function roomIsEmptyForMark(room) {
    if (!room) { return false; }
    if ((room.member_ids || []).length) { return false; }
    var segs = (state.timeline || {})[room.room_id] || [];
    return segs.length === 0;
  }

  function renderRooms() {
    var list = $("roomlist");
    // 2026-12-20：只有一个房间时永远选中它；当前选中失效也回退第一个（不空着）
    if (state.rooms.length && !state.rooms.some(function (r) { return r.room_id === state.currentRoomId; })) {
      state.currentRoomId = state.rooms[0].room_id;
    }
    list.innerHTML = "";
    $("room-count").textContent = state.rooms.length + " 个";
    updateComposerDisabled();
    var createBtn = $("room-create-form") && $("room-create-form").querySelector("button[type=submit]");
    if (createBtn) {
      createBtn.disabled = state.rooms.length >= 4;
      // 2026-12-20：删掉悬浮提示（用户嫌碍事）；禁用态本身已表达不可新建
    }
    var roomGroups = roomGroupSnapshot();
    orderedRoomsForDisplay().forEach(function (room) {
      var li = document.createElement("li");
      var groupKey = "";
      Object.keys(roomGroups).some(function (key) {
        if (roomGroups[key].rooms.indexOf(room) >= 0) { groupKey = key; return true; }
        return false;
      });
      if (groupKey && roomGroups[groupKey].color) {
        li.classList.add("room-group-marked");
        li.style.setProperty("--room-group-color", roomGroups[groupKey].color);
      } else if (roomIsEmptyForMark(room)) {
        li.classList.add("room-group-placeholder");
      }
      li.setAttribute("data-room-id", room.room_id);
      // 2026-12-11：房间行改按关联组自动排序，取消行内拖拽（含 grab 光标/落点指示）
      if (room.room_id === state.currentRoomId) { li.className += " is-current"; }
      var isEditing = room.room_id === state.editingRoomId;

      // 2026-12-05：房间改名改成「原地编辑」，跟我的角色一致——名字位置直接冒出输入框
      if (isEditing) {
        var nameInput = document.createElement("input");
        nameInput.className = "name-edit room-name-edit";
        nameInput.value = room.name;
        nameInput.onkeydown = function (event) {
          if (event.isComposing || event.keyCode === 229) { return; }
          if (event.key === "Enter") { event.preventDefault(); commitRename(room, nameInput.value); }
          else if (event.key === "Escape") { state.editingRoomId = null; renderRooms(); }
        };
        // 鼠标在别处点击 = 失焦 ⇒ 保存并收起输入框
        nameInput.onblur = function () { commitRename(room, nameInput.value); };
        li.appendChild(nameInput);
        setTimeout(function () { nameInput.focus(); nameInput.select(); }, 0);

        // 编辑态右侧只留一个「确认」：提醒用户改完名要点这里；回车/点别处同样生效
        var confirmBtn = document.createElement("button");
        confirmBtn.type = "button";
        confirmBtn.className = "icon-btn";
        confirmBtn.textContent = "确认";
        // 阻止输入框先失焦触发保存、把按钮从 DOM 里挤掉导致 click 落空
        confirmBtn.onmousedown = function (event) { event.preventDefault(); };
        confirmBtn.onclick = function () { commitRename(room, nameInput.value); };
        li.appendChild(confirmBtn);
      } else {
        var name = document.createElement("span");
        name.className = "room-name";
        name.textContent = room.name;
        // 2026-12-04：取消房间行的鼠标悬浮提示（用户嫌 room_id 那串碍眼）
        name.onclick = function () { switchRoom(room.room_id); };
        // 2026-12-11：跟「我的角色」一致 —— 单击切换，双击名字改名
        name.title = "双击改名";
        name.ondblclick = function (event) {
          event.stopPropagation();
          state.editingRoomId = room.room_id;
          renderRooms();
        };
        li.appendChild(name);
      }

      // 编辑态只留「确认」，导出/删除先收起，避免误触
      if (!isEditing) {
        // 2026-12-11：没有聊天记录的房间不显示「导出」（空记录导不出东西）
        var cachedSegments = state.timeline[room.room_id];
        var hasChat = cachedSegments
          ? cachedSegments.length > 0
          : !!state.roomHasChat[room.room_id];
        if (hasChat) {
          var exportButton = document.createElement("button");
          exportButton.type = "button";
          exportButton.className = "icon-btn";
          exportButton.textContent = "导出";
          exportButton.title = "导出这个房间的聊天记录";
          exportButton.onclick = function () { exportRoom(room); };
          li.appendChild(exportButton);
        }

        // 2026-12-11：房间没有 Bot 就没有时间锁可管，整个按钮不显示（别丢「无Bot」术语给用户）
        if (roomBotIds(room).length) {
          var clockButton = document.createElement("button");
          clockButton.type = "button";
          clockButton.className = "icon-btn room-clock-toggle";
          clockButton.textContent = "…";
          clockButton.disabled = true;
          clockButton.title = "管理当前房间及共有 Bot 连通房间的集体剧情时间锁";
          clockButton.onclick = function (event) {
            if (event && event.stopPropagation) { event.stopPropagation(); }
            toggleRoomClock(room.room_id, clockButton);
          };
          li.appendChild(clockButton);
          refreshRoomClockStatus(room.room_id, clockButton, false);
        }

        var remove = document.createElement("button");
        remove.type = "button";
        remove.className = "icon-btn is-danger";
        remove.textContent = "删除";
        remove.onclick = function () { confirmDeleteRoomGroup(room); };
        li.appendChild(remove);
      }

      list.appendChild(li);
    });
    refreshUnreadBadges();
    syncFreezeUi();   // 2026-12-06：房间行重画后重施冻结（否则行内新按钮可点）
  }

  async function refreshRoomClockStatus(roomId, button, force) {
    if (!roomId || !button) { return; }
    var cached = roomClockStatusCache[roomId];
    if (!force && cached && Date.now() - cached.at < 5000) {
      applyRoomClockStatus(button, cached.data);
      return;
    }
    button.disabled = true;
    try {
      var data = await enqueueQuery("timeline_clock_status", { room_id: roomId });
      roomClockStatusCache[roomId] = { at: Date.now(), data: data || {} };
      applyRoomClockStatus(button, data || {});
    } catch (error) {
      // F-32：刷新失败必须作废旧缓存，否则 toggle 会拿几十秒前的状态去改锁。
      delete roomClockStatusCache[roomId];
      button.textContent = "锁状态不可用";
      button.title = "读取时间锁状态失败，点击重试：" + (error && error.message ? error.message : error);
      button.disabled = false;
    }
  }

  function applyRoomClockStatus(button, data) {
    if (!button) { return; }
    button.classList.remove("is-locked");
    if (!data || !data.ok) {
      var clockError = String((data && data.error) || "读取时间锁状态失败");
      var noBot = clockError.indexOf("没有 Bot 成员") >= 0;
      button.textContent = noBot ? "无Bot" : "不可用";
      button.title = noBot
        ? "这个房间还没有 Bot 成员，先添加一只 Bot 才能锁定剧情时间"
        : clockError;
      button.disabled = true;
      return;
    }
    // 2026-12-15 用户定案：同一房间的 Bot 剧情时间必然一致 —— 房间时间锁
    // 只有「已锁」「未锁」两个形态，不再有「需同步」。忽略 consistent 字段。
    button.textContent = data.locked ? "已锁" : "未锁";
    button.classList.toggle("is-locked", !!data.locked);   // 已锁=黄色
    button.title = (data.locked ? "已锁定" : "未锁定")
      + Number(data.bot_count || 0) + "个Bot剧情时间线的自然增长";
    button.setAttribute("aria-pressed", data.locked ? "true" : "false");
    button.disabled = false;
  }

  // 2026-12-14：时间锁是「关联房集体总阀」——改完 A 房要立刻刷新同组其它房间行，
  // 不能让用户手动切 B 房窗口或 F5。关联口径与列表分组共用 roomGroupSnapshot()。
  async function refreshRelatedRoomClocks(roomId) {
    var groups = roomGroupSnapshot();
    var related = {};
    Object.keys(groups).forEach(function (key) {
      var g = groups[key];
      if (!g.rooms.some(function (r) { return String(r.room_id) === String(roomId); })) { return; }
      g.rooms.forEach(function (r) { related[String(r.room_id)] = true; });
    });
    var list = $("roomlist");
    if (!list) { return; }
    var jobs = [];
    Array.prototype.forEach.call(list.querySelectorAll("li[data-room-id]"), function (li) {
      var rid = String(li.getAttribute("data-room-id") || "");
      if (!related[rid] || rid === String(roomId)) { return; }
      var btn = li.querySelector(".room-clock-toggle");
      if (!btn) { return; }
      delete roomClockStatusCache[rid];
      jobs.push(refreshRoomClockStatus(rid, btn, true));
    });
    await Promise.all(jobs);
  }

  async function toggleRoomClock(roomId, button) {
    var cached = roomClockStatusCache[roomId];
    // 2026-12-15：房间时间锁只有「已锁」「未锁」，不再用 consistent 当拦截条件。
    if (!cached || !cached.data || !cached.data.ok) {
      await refreshRoomClockStatus(roomId, button, true);
      cached = roomClockStatusCache[roomId];
    }
    if (!cached || !cached.data || !cached.data.ok) { return; }
    var desired = !cached.data.locked;
    button.disabled = true;
    try {
      var result = await enqueueAction("timeline_clock_set", {
        room_id: roomId,
        locked: desired
      });
      if (!result || !result.ok) {
        setNotice($("room-error"), "err", (result && result.error) || "修改时间锁失败");
        delete roomClockStatusCache[roomId];
        await refreshRoomClockStatus(roomId, button, true);
        return;
      }
      delete roomClockStatusCache[roomId];
      await refreshRoomClockStatus(roomId, button, true);
      // 2026-12-14：同组关联房的时间锁按钮同步刷新（原先只有当前行变，B 房要手动切换才更新）
      await refreshRelatedRoomClocks(roomId);
      // ★ 2026-12-15：房间时间锁会改变房内 Bot 的有效剧情时刻 —— 若她正好是当前私聊
      //   对象（如 Bot2 ⇄ Bot1），不重算就会时间对不上却仍开着私聊窗，等于留了个
      //   篡改房内 Bot 剧情的入口（会让 Bot3 与 Bot2 脱轨）。与 Bot 详情页时间锁同口径。
      await refreshPrivateTimeConsistency();
      // 2026-12-11：提示收敛成一句「已锁定/解锁“房间名”及其相关房间的剧情时间」
      var room = (state.rooms || []).find(function (r) { return r.room_id === roomId; });
      var roomName = (room && room.name) || (cached.data.room_names || []).filter(Boolean)[0] || "该房间";
      setNotice($("room-error"), "ok",
        (desired ? "已锁定" : "已解锁") + "“" + roomName + "”及其相关房间的剧情时间");
    } catch (error) {
      setNotice($("room-error"), "err", "修改时间锁失败：" + (error && error.message ? error.message : error));
      delete roomClockStatusCache[roomId];
      await refreshRoomClockStatus(roomId, button, true);
    }
  }

  // 导出（2026-12-05）：弹窗外观对齐「重置数据」确认层，保存走后端写文件。
  // ⚠️ **不能走浏览器下载**：宿主把插件页放在 `<iframe sandbox="allow-scripts allow-forms">`
  //    （**没有 allow-downloads**）⇒ blob 下载被静默拦掉（实测零下载事件）。
  //    ⇒ 走 action "save_export"：后端自己重新生成内容并写到下载目录内。
  async function exportRoom(room) {
    try {
      var md = await enqueueQuery("export_room", { room_id: room.room_id, fmt: "markdown" });
      var dirResult = await enqueueQuery("downloads_dir");
      var downloadsPath = (dirResult && dirResult.ok && dirResult.path) || "";
      showExportModal(room, md || {}, downloadsPath);
    } catch (error) {
      showError("导出失败：" + (error && error.message ? error.message : error));
    }
  }

  // 导出弹窗：和「重置数据」同款 confirm-overlay + cleanup-card。
  // 字段：保存类型（Markdown/JSON）、保存路径（默认系统下载目录）、保存到本地。
  // 2026-12-24：Markdown 先拉预览，JSON 切过去时再懒加载；完整内容走后端保存到本地。
  function showExportModal(room, mdResult, downloadsPath) {
    var markdownText = String((mdResult && mdResult.content) || "");
    var count = (mdResult && mdResult.messages) || 0;
    var mdOffset = markdownText.length;
    var mdHasMore = !!(mdResult && (mdResult.has_more || mdResult.truncated));
    var jsonText = "";
    var jsonResult = null;
    var jsonLoaded = false;
    var jsonLoading = false;
    var jsonOffset = 0;
    var jsonHasMore = false;
    var moreLoading = false;
    var overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    var panel = document.createElement("div");
    panel.className = "confirm-card cleanup-card export-card";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");

    var title = document.createElement("div");
    title.className = "cf-title";
    title.textContent = "导出「" + room.name + "」";
    var detail = document.createElement("div");
    detail.className = "cf-detail";
    detail.textContent = (count || 0) + " 条消息（含已作废段）";
    panel.appendChild(title);
    panel.appendChild(detail);

    var fields = document.createElement("div");
    fields.className = "export-fields";

    var typeRow = document.createElement("div");
    typeRow.className = "export-field";
    var typeLabel = document.createElement("label");
    typeLabel.textContent = "保存类型";
    var typeSelect = document.createElement("select");
    [["markdown", "Markdown"], ["json", "JSON"]].forEach(function (pair) {
      var opt = document.createElement("option");
      opt.value = pair[0]; opt.textContent = pair[1];
      typeSelect.appendChild(opt);
    });
    typeRow.appendChild(typeLabel);
    typeRow.appendChild(typeSelect);

    var pathRow = document.createElement("div");
    pathRow.className = "export-field";
    var pathLabel = document.createElement("label");
    pathLabel.textContent = "保存路径";
    var pathInput = document.createElement("input");
    pathInput.type = "text";
    pathInput.value = downloadsPath || "";
    pathInput.placeholder = "留空则保存到系统下载目录";
    pathRow.appendChild(pathLabel);
    pathRow.appendChild(pathInput);

    var mediaRow = document.createElement("div");
    mediaRow.className = "export-field";
    var mediaLabel = document.createElement("label");
    mediaLabel.textContent = "附加媒体";
    var mediaCheck = document.createElement("input");
    mediaCheck.type = "checkbox";
    mediaCheck.id = "export-include-media";
    mediaCheck.checked = true;
    var mediaText = document.createElement("span");
    mediaText.className = "export-check-label";
    mediaText.textContent = "包含图片 / 语音（不勾选只导出纯文本）";
    mediaRow.appendChild(mediaLabel);
    mediaRow.appendChild(mediaCheck);
    mediaRow.appendChild(mediaText);

    var hint = document.createElement("div");
    hint.className = "export-hint";
    hint.textContent = "将导出一个目录（聊天记录 + 图片/语音），保存到系统下载目录及其子目录";

    var previewNote = document.createElement("div");
    previewNote.className = "export-hint";
    previewNote.hidden = true;
    var moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.id = "export-load-more";
    moreBtn.className = "maibot-button";
    moreBtn.textContent = "加载更多预览";
    moreBtn.hidden = true;

    var area = document.createElement("textarea");
    area.className = "export-text";
    area.value = markdownText;
    area.readOnly = true;

    function setPreviewNote(result) {
      if (result && (result.truncated || result.has_more)) {
        previewNote.hidden = false;
        if (Number(result.offset || 0) > 0) {
          previewNote.textContent = "已加载 " + Number(result.next_offset || 0)
            + " / " + (result.total_chars || 0)
            + " 字符，可继续点「加载更多预览」或直接保存到本地。";
        } else {
          previewNote.textContent = "预览已截断：仅显示前 " + (result.preview_limit || 60000)
            + " 字符（全文共 " + (result.total_chars || 0) + " 字符）。完整内容请点「保存到本地」由后端导出。";
        }
      } else {
        previewNote.hidden = true;
        previewNote.textContent = "";
      }
    }

    function syncMoreButton() {
      var isJson = typeSelect.value === "json";
      var hasMore = isJson ? (jsonLoaded && jsonHasMore) : mdHasMore;
      moreBtn.hidden = !hasMore;
      moreBtn.disabled = moreLoading;
    }

    function updatePreviewArea() {
      if (typeSelect.value === "json") {
        if (jsonLoaded) {
          area.value = jsonText;
          setPreviewNote(jsonResult);
          syncMoreButton();
          return;
        }
        area.value = "正在加载 JSON 预览…";
        setPreviewNote(null);
        syncMoreButton();
        if (!jsonLoading) {
          jsonLoading = true;
          enqueueQuery("export_room", { room_id: room.room_id, fmt: "json" }).then(function (js) {
            jsonLoading = false;
            jsonLoaded = true;
            jsonResult = js || {};
            jsonText = String(jsonResult.content || "");
            jsonOffset = jsonText.length;
            jsonHasMore = !!(jsonResult.has_more || jsonResult.truncated);
            if (typeSelect.value === "json") {
              area.value = jsonText;
              setPreviewNote(jsonResult);
              syncMoreButton();
            }
          }, function (error) {
            jsonLoading = false;
            if (typeSelect.value === "json") {
              area.value = "";
              previewNote.hidden = false;
              previewNote.textContent = "JSON 预览加载失败："
                + (error && error.message ? error.message : error);
              syncMoreButton();
            }
          });
        }
        return;
      }
      area.value = markdownText;
      setPreviewNote(mdResult);
      syncMoreButton();
    }
    moreBtn.onclick = function () {
      if (moreLoading) { return; }
      var fmt = typeSelect.value === "json" ? "json" : "markdown";
      var hasMore = fmt === "json" ? (jsonLoaded && jsonHasMore) : mdHasMore;
      if (!hasMore) { return; }
      var offset = fmt === "json" ? jsonOffset : mdOffset;
      moreLoading = true;
      moreBtn.disabled = true;
      enqueueQuery("export_room", {
        room_id: room.room_id, fmt: fmt, offset: offset, max_chars: 60000
      }).then(function (part) {
        moreLoading = false;
        part = part || {};
        var extra = String(part.content || "");
        if (fmt === "json") {
          jsonText += extra;
          jsonOffset = jsonText.length;
          jsonResult = part;
          jsonHasMore = !!(part.has_more || part.truncated);
        } else {
          markdownText += extra;
          mdOffset = markdownText.length;
          mdResult = part;
          mdHasMore = !!(part.has_more || part.truncated);
        }
        if (typeSelect.value === fmt) {
          area.value = fmt === "json" ? jsonText : markdownText;
          setPreviewNote(fmt === "json" ? jsonResult : mdResult);
        }
        syncMoreButton();
      }, function (error) {
        moreLoading = false;
        previewNote.hidden = false;
        previewNote.textContent = "加载更多失败："
          + (error && error.message ? error.message : error);
        syncMoreButton();
      });
    };
    typeSelect.onchange = updatePreviewArea;
    setPreviewNote(mdResult);
    syncMoreButton();

    fields.appendChild(typeRow);
    fields.appendChild(pathRow);
    fields.appendChild(mediaRow);
    fields.appendChild(hint);
    fields.appendChild(previewNote);
    fields.appendChild(moreBtn);
    fields.appendChild(area);
    panel.appendChild(fields);

    var actions = document.createElement("div");
    actions.className = "cf-actions";
    var cancelBtn = document.createElement("button");
    cancelBtn.type = "button"; cancelBtn.className = "maibot-button"; cancelBtn.textContent = "取消";
    var saveBtn = document.createElement("button");
    saveBtn.type = "button"; saveBtn.className = "maibot-button maibot-button-secondary"; saveBtn.textContent = "保存到本地";
    actions.appendChild(cancelBtn);
    actions.appendChild(saveBtn);
    panel.appendChild(actions);

    function closeExport() {
      if (overlay.parentNode) { overlay.parentNode.removeChild(overlay); }
      document.removeEventListener("keydown", onExportKey);
    }
    function onExportKey(event) { if (event.key === "Escape") { closeExport(); } }
    cancelBtn.onclick = closeExport;
    overlay.onclick = function (event) { if (event.target === overlay) { closeExport(); } };
    document.addEventListener("keydown", onExportKey);

    // 2026-12-07：保存路径作为全局值记住（图片保存等复用同一路径）
    pathInput.onchange = function () {
      state.exportTargetDir = (pathInput.value || "").trim();
    };
    saveBtn.onclick = function () {
      saveBtn.disabled = true;
      hint.textContent = "正在保存…";
      var dir = (pathInput.value || "").trim();
      state.exportTargetDir = dir;   // 点保存时也记一次
      enqueueAction("save_export", {
        room_id: room.room_id,
        fmt: typeSelect.value,
        target_dir: dir,
        include_media: !!mediaCheck.checked
      }).then(function (result) {
        saveBtn.disabled = false;
        if (result && result.ok) {
          var mediaNote = result.media_count ? "（含 " + result.media_count + " 个媒体文件）" : "";
          hint.textContent = "已保存目录：" + result.path;
          showInfo("导出目录已保存：" + result.filename + mediaNote);
        } else {
          hint.textContent = "保存失败：" + ((result && result.error) || "未知错误");
        }
      }).catch(function (error) {
        saveBtn.disabled = false;
        hint.textContent = "保存失败：" + (error && error.message ? error.message : error);
      });
    };

    overlay.appendChild(panel);
    document.body.appendChild(overlay);
    sfx.play("tick", .4);   // 2026-12-06：导出弹窗音效（动态 append，observer 抓不到）
    typeSelect.focus();
  }

  // 台词双击弹窗（2026-12-05）：复用导出弹窗的遮罩 + 深色卡片。
  // 只留「<角色>的台词」标题 + 一个可编辑 textarea，输入实时同步回本行输入框。
  function showLineEditor(input, row) {
    // 2026-12-13：替我想等待中，这一行的台词框和大文本框业务语义相同 ⇒ 一起锁。
    if (input && input.closest && input.closest(".script-row.is-suggest-locked")) { return; }
    var select = input.parentNode ? input.parentNode.querySelector("select.script-speaker") : null;
    var speaker = "未指派";
    if (select && select.selectedIndex > 0) { speaker = select.options[select.selectedIndex].textContent; }
    else if (row.speaker) { speaker = row.speaker; }

    var overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    var panel = document.createElement("div");
    panel.className = "confirm-card line-editor-card";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");

    var title = document.createElement("div");
    title.className = "cf-title";
    title.textContent = speaker + "的台词";
    var area = document.createElement("textarea");
    area.className = "line-editor-text";
    area.value = row.text || "";
    area.__suggestRow = row;              // 2026-12-13：想话完成要同步回填这个大文本框
    state.lineEditorArea = area;
    area.oninput = function () {
      row.text = area.value;
      input.value = area.value;
      updateSubmitButtons();
    };
    // 回车关闭弹窗；Shift+回车仍可换行（台词可能是多行）
    area.onkeydown = function (event) {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        closeEditor();
      }
    };
    panel.appendChild(title);
    panel.appendChild(area);

    function closeEditor() {
      if (overlay.parentNode) { overlay.parentNode.removeChild(overlay); }
      if (state.lineEditorArea === area) { state.lineEditorArea = null; }
      document.removeEventListener("keydown", onEditorKey);
    }
    function onEditorKey(event) { if (event.key === "Escape") { closeEditor(); } }
    overlay.onclick = function (event) { if (event.target === overlay) { closeEditor(); } };
    document.addEventListener("keydown", onEditorKey);

    overlay.appendChild(panel);
    document.body.appendChild(overlay);
    sfx.play("tick", .4);   // 2026-12-06：台词编辑弹窗音效（动态 append）
    area.focus();
  }

  function copyTo(area, btn) {
    try {
      area.select();
      document.execCommand("copy");
      var old = btn.textContent; btn.textContent = "已复制"; setTimeout(function () { btn.textContent = old; }, 1500);
    } catch (error) { /* 复制失败就留着让用户手动选 */ }
  }

  async function refreshRoomsAfterDeleteMiss(roomId) {
    var data = await enqueueQuery("bootstrap");
    if (!data || !Array.isArray(data.rooms)) {
      throw new Error("房间列表数据格式异常");
    }

    var previousRoomId = state.currentRoomId;
    state.rooms = data.rooms;
    var freshRoomIds = Object.create(null);
    state.rooms.forEach(function (item) { freshRoomIds[item.room_id] = true; });
    state.timeline = state.timeline || {};
    Object.keys(state.timeline).forEach(function (id) {
      if (!freshRoomIds[id]) { delete state.timeline[id]; }
    });

    if (!freshRoomIds[state.currentRoomId]) {
      state.currentRoomId = state.rooms.length ? state.rooms[0].room_id : null;
    }
    if (state.currentRoomId && state.currentRoomId !== previousRoomId) {
      switchRoom(state.currentRoomId);
    } else {
      if (!state.currentRoomId) {
        state.replaceTarget = null;
        state.editingName = null;
        $("rename-row").hidden = true;
      }
      renderRooms();
      renderMembers();
      renderSpeakerChecks();
      updateTurnHint();
      renderScriptRows();
      renderTimeline();
      updateSubmitButtons();
    }
    return !!freshRoomIds[roomId];
  }

  async function recoverMissingRoomDelete(roomId, failure) {
    try {
      var stillExists = await refreshRoomsAfterDeleteMiss(roomId);
      showInfo(stillExists
        ? "房间状态已同步，请再次尝试删除。"
        : "该房间已不存在，房间列表已刷新。");
    } catch (refreshError) {
      var detail = refreshError && refreshError.message ? refreshError.message : String(refreshError);
      showError("删除房间失败：" + failure + "；刷新房间列表失败：" + detail);
    }
  }

  // 删房间 = 解散**交集房间组**（源房间 + 所有交集连坐房间）。
  // 先向后端要波及范围（房间 + 每个房间对应的 Bot），再弹简单确认框。
  // ★ 2026-12-20：原来复用 showCleanup() —— 它内部会 showRoleDetailTab("reset")
  //   把确认卡片搬进 Bot 详情窗 ⇒ 删房间居然带出详情窗、「确认解散」还塞在里面。
  //   改成跟「我的角色-删除」同款 askConfirm()：独立确认框，清单压成一行 detail。
  async function confirmDeleteRoomGroup(room) {
    try {
      var preview = await enqueueAction("delete_room_preview", { room_id: room.room_id });
      var failure = businessError(preview);
      if (failure) {
        showError("无法读取待解散的房间：" + failure);
        return;
      }
      var group = preview.rooms || [];
      // 2026-12-20：恢复旧模板的清单块——当前房 + 关联房，每行带各自的 Bot
      var lines = group.map(function (item) {
        var names = (item.bots || []).map(function (b) { return b.display_name || b.member_id; });
        return "· " + (item.name || item.room_id) + "（" + (names.length ? names.join("、") : "没有 Bot") + "）";
      });
      askConfirm(
        group.length > 1 ? "解散这 " + group.length + " 个房间？" : "解散房间「" + (room.name || "") + "」？",
        group.length > 1
          ? "下面这些房间有共同的 Bot，会一起解散。聊天记录会一起清掉，不可撤销；Bot 的记忆不会被删除。"
          : "这个房间的聊天记录会一起清掉，不可撤销；Bot 的记忆不会被删除。",
        function () { deleteRoom(room); },
        lines.join("\n")
      );
    } catch (error) {
      var message = error && error.message ? error.message : String(error);
      showError("读取待解散的房间失败：" + message);
    }
  }

  async function deleteRoom(room) {
    try {
      var result = await enqueueAction("delete_room", { room_id: room.room_id });
      var failure = businessError(result);
      if (failure) {
        if (String(failure).indexOf("房间不存在") >= 0) {
          await recoverMissingRoomDelete(room.room_id, failure);
        } else {
          showError("解散房间失败：" + failure);
        }
        return;
      }
      // P1：房间删掉了，但**收尾**（宿主聊天流补建 / 相通组同步）可能没成
      //   ⇒ 写进提示栏，不许只落插件日志（防孤儿：组里留着已删会话）。
      var hadWarnings = showBackendWarnings(result);
      state.rooms = result.rooms || state.rooms;
      // 解散的是**一整组**房间：每个被解散的房间都要清掉前端缓存。
      var gone = (result.deleted_rooms || []).map(function (item) { return item.room_id; });
      if (!gone.length) { gone = [room.room_id]; }
      gone.forEach(function (roomId) {
        delete state.timeline[roomId];
        // 2026-12-04：房间聊天流没了 ⇒ 顺带清它的「折叠此处」缓存（别留孤儿 key）
        clearVoidedFolded({ scope: "group", room_id: roomId });
        if (state.currentRoomId === roomId) {
          state.currentRoomId = state.rooms.length ? state.rooms[0].room_id : null;
        }
      });
      // 2026-12-20：确认框已由 askConfirm 自动收起；成功提示改到房间面板
      //   （原来挂在 cleanup-status，那块在 Bot 详情窗里，用户看不见）
      if (!hadWarnings) {
        setNotice($("room-error"), "ok", gone.length > 1
          ? "已解散 " + gone.length + " 个房间，聊天记录已清除。"
          : "已解散房间「" + (room.name || room.room_id) + "」，聊天记录已清除。");
      }
      renderRooms();
      renderMembers();
      renderSpeakerChecks();
      updateTurnHint();
      renderScriptRows();
      renderTimeline();
    } catch (error) {
      var message = error && error.message ? error.message : String(error);
      if (message.indexOf("房间不存在") >= 0) {
        await recoverMissingRoomDelete(room.room_id, message);
      } else {
        showError("解散房间失败：" + message);
      }
    }
  }

  function switchRoom(roomId) {
    saveGroupDraft();        // 2026-12-08：先存旧房间草稿
    state.currentRoomId = roomId;
    state.lastRoomTouchId = roomId;   // 2026-12-11：整组按最近操作房间置顶
    loadGroupDraft();        // 再取目标房间草稿
    // 分隔符的日期跟「时光机」同口径（2026-12-01）：切房间就换一条时间线
    ensureStoryOffset("group", true, true);
    // ⚠️ **按房间懒加载时间线**：全部房间的完整正文一次塞进 bootstrap
    //    会超过宿主的 API 上限（512 KiB，实测报「JSON 超过 512 KiB」）。
    var timelineReady = loadRoomTimeline(roomId, false, true);
    state.replaceTarget = null;
    state.editingName = null;
    $("rename-row").hidden = true;
    // 点名名单只保留新房间里还在的 Bot
    var allowed = {};
    botMembers().forEach(function (member) { allowed[member.member_id] = true; });
    state.speakerOrder = state.speakerOrder.filter(function (id) { return allowed[id]; });
    // 2026-12-08：草稿按房间分桶后，这里只兜底剔掉不属于本房间的行
    //（原来用 isUserRole 兜底，导致 A 房间的我方角色台词跑到 B 房间）
    var inRoom = {};
    (currentRoom().member_ids || []).forEach(function (id) { inRoom[id] = true; });
    var keptRows = state.scriptRows.filter(function (row) {
      return !row.member_id || inRoom[row.member_id];
    });
    state.scriptRows.splice(0, state.scriptRows.length);
    Array.prototype.push.apply(state.scriptRows, keptRows);
    renderRooms();
    renderMembers();
    renderSpeakerChecks();
    updateTurnHint();
    restoreScriptRows();   // 2026-12-08：复用缓存节点，切房间回来不重建下拉框
    // 2026-12-08：等时间线数据到位后只渲染一次消息区（原来同步画一次、异步再画一次，红框里抖一下）
    timelineReady.then(function () {
      if (state.currentRoomId === roomId) { renderTimeline(); }
    });
    // ★ 2026-12-05：切房间必须重算「停止本轮」按钮与等待状态条 ——
    //   两者原先是全局单例，房间 A 起的轮次会把按钮和「已等待」带到房间 B。
    syncStopTurnButton();
    renderTurnState();
    updateSubmitButtons();   // 切房间 ⇒ 禁用判据按新房间重算
  }

  function isUserRole(memberId) {
    var member = memberById(memberId);
    return !!(member && member.kind === "user_role");
  }

  // 旧入口（单独改名组件已不再使用）：保留函数避免遗留绑定报错
  function beginRename(room) {
    state.editingRoomId = room.room_id;
    renderRooms();
  }

  async function createRoom(event) {
    event.preventDefault();
    var input = $("room-new-name");
    var name = input.value.trim();
    // ⚠️ 2026-11-28 用户拍板：空名/重名都要提示，不再静默失败。
    //    后端只拦空名、不查重名，所以这两道校验必须在前端做（口径见下）。
    // ★ 2026-12-04：空名提示挪回「房间」窗口自己的标题行（红色），不再占顶部通知栏。
    if (!name) {
      setNotice($("room-error"), "err", "请先输入房间名");
      input.focus();
      return;
    }
    clearNotice($("room-error"));   // 已经输入了 ⇒ 上次那条提示可以收掉
    if ((state.rooms || []).length >= 4) {
      setNotice($("room-error"), "err", "最多 4 个房间，先删掉一个再新建");
      return;
    }
    if ((state.rooms || []).some(function (room) { return room.name === name; })) {
      // 2026-12-05：重名提示挪到「房间」窗口自己的标题行（跟群员窗口一致，可双击隐藏）
      setNotice($("room-error"), "err", "请勿重复使用「" + name + "」");
      input.focus();
      return;
    }
    try {
      var result = await enqueueAction("create_room", { name: name });
      var failure = businessError(result);
      if (failure) { showError("新建房间失败：" + failure); return; }
      state.rooms = result.rooms || state.rooms;
      input.value = "";
      renderRooms();
      if (result.created) { switchRoom(result.created.room_id); }
    } catch (error) {
      showError("新建房间失败：" + error.message);
    }
  }

  // 原地改名：用被点击那一行的 room_id，不再依赖「当前房间」（否则改客厅会改到卧室）
  async function commitRename(room, value) {
    if (state.editingRoomId !== room.room_id) { return; }   // 已取消或已切走
    state.editingRoomId = null;
    var name = (value || "").trim();
    if (!name || name === room.name) { renderRooms(); return; }
    try {
      var result = await enqueueAction("rename_room", { room_id: room.room_id, name: name });
      var failure = businessError(result);
      if (failure) { showError("重命名失败：" + failure); renderRooms(); return; }
      state.rooms = result.rooms || state.rooms;
      renderRooms();
      renderTimeline();
    } catch (error) {
      showError("重命名失败：" + error.message);
      renderRooms();
    }
  }

  // 兼容旧按钮绑定（组件已永久隐藏，正常不会触发）
  function renameRoom() {
    var room = currentRoom();
    if (room) { commitRename(room, $("room-rename-name").value); }
  }

  /* ── 群员 ─────────────────────────────────────────────── */

  function renderMembers() {
    var userBox = $("members-user");
    var botBox = $("members-bot");
    userBox.innerHTML = "";
    botBox.innerHTML = "";

    var members = roomMembers(currentRoom(), true);   // 2026-12-05：按拖拽后的 member_ids 顺序渲染
    // 2026-12-04：群员标题加数量后缀，跟「房间 N 个」同款
    var memberCount = $("member-count");
    if (memberCount) { memberCount.textContent = members.length + " 个"; }
    // 2026-12-12 傀儡Bot：按业务归属分组，puppet 优先于 kind ——
    // 傀儡 Bot 本体 kind 仍是 bot，但已剪切进「我的角色」，群员列表里要归「我的角色」组，
    // 不能再当「麦麦Bot」显示（否则出现「禁言/图片/语音」这些只对真 Bot 有意义的操作）。
    var users = members.filter(function (m) { return m.kind === "user_role" || !!m.puppet; });
    var bots = members.filter(function (m) { return m.kind === "bot" && !m.puppet; });

    if (!members.length && currentRoom()) {
      var empty = document.createElement("li");
      empty.className = "muted";
      empty.textContent = "这个房间还没有群员，点「＋ 添加」挑人。";
      userBox.appendChild(empty);
    }
    users.forEach(function (member) { userBox.appendChild(memberRow(member, false)); });
    bots.forEach(function (member) { botBox.appendChild(memberRow(member, true)); });
    renderMemberPicker();
    // 下游的添加组件：只列上游（我的角色 / 私聊对象）已经有的角色
    buildAddRow("member-add-row", "pick", null, function (args) {
      memberAction("add_member", args);
    });
    updateWindowDisabled();   // 群员变化后同步「聊天 + 剧本」窗口禁用态
  }

  // 换头像：选图 → canvas 缩到 128×128 → JPEG → **data URI 直接交给插件**
  //
  // 这里**不走宿主的上传通道**（不申请 webui.claim_upload）：
  // 上传通道会把图片落到 <实例根>/data/plugins/<插件>/uploads/，
  // 而「不写 Bot 的 data/ 目录」是本项目的铁律 —— 原样保留，不申请豁免。
  // 改成纯内存：图片只在页面里缩一次，变成一段 data URI 传给插件，**一个字节都不落盘**。
  //
  // 代价：头像只活在插件内存里，插件重载就回出厂 emoji。
  // 这与壳阶段「房间 / 时间线也只存在内存」的语义一致，是特性不是缺陷。
  // 填肉阶段头像改随聊天室自己的 SQLite 存档走（data URI 存 TEXT），仍不碰宿主上传通道。
  function pickAvatarImage(memberId) {
    var input = $("avatar-file");
    input.value = "";
    input.onchange = function () {
      var file = input.files && input.files[0];
      if (!file) { return; }
      shrinkImage(file).then(function (dataUrl) {
        return enqueueAction("update_member", {
          member_id: memberId,
          avatar: dataUrl
        });
      }).then(function (result) {
        var failure = businessError(result);
        if (failure) { showError("头像设置失败：" + failure); return; }
        applyMemberResult(result);
        clearError();
      }).catch(function (error) {
        showError("头像设置失败：" + (error && error.message ? error.message : error));
      });
    };
    input.click();
  }

  // 宿主对 **整个 args JSON** 的上限是 65536 字节（src/plugin_runtime/webui_schema.py
  // 的 MAX_ARGUMENT_BYTES），不是单个参数的上限 —— avatar 的 data URI 得和其它参数
  // 一起算进这个总量，所以这里留出余量（member_id + JSON 结构开销）。
  // 128×128 的 JPEG 实测最坏情况（纯随机噪声）约 16655 字符，真实照片远小于此；
  // 万一超了，先降一档质量重编码，仍超才报错 —— 不让宿主抛一个看不懂的 schema 错。
  var AVATAR_MAX_CHARS = 48000;

  function shrinkImage(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onerror = function () { reject(new Error("图片读不出来")); };
      reader.onload = function () {
        var img = new Image();
        img.onerror = function () { reject(new Error("这张图打不开")); };
        img.onload = function () {
          var size = 128;
          var canvas = document.createElement("canvas");
          canvas.width = size;
          canvas.height = size;
          var ctx = canvas.getContext("2d");
          var scale = Math.max(size / img.width, size / img.height);
          var w = img.width * scale;
          var h = img.height * scale;
          ctx.drawImage(img, (size - w) / 2, (size - h) / 2, w, h);
          var dataUrl = canvas.toDataURL("image/jpeg", 0.85);
          if (dataUrl.length <= AVATAR_MAX_CHARS) {
            resolve(dataUrl);
            return;
          }
          // 超了：降一档质量再试
          var smaller = canvas.toDataURL("image/jpeg", 0.6);
          if (smaller.length <= AVATAR_MAX_CHARS) {
            resolve(smaller);
            return;
          }
          reject(new Error("这张图太大了，换一张或小一点的"));
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  // 上传 / 改名等操作回来的数据统一刷一遍
  function applyMemberResult(result) {
    if (result.member_pool) { state.memberPool = result.member_pool; }
    if (result.my_roles) { state.myRoles = result.my_roles; }
    if (result.peers) { state.peers = result.peers; }
    if (result.managed_bots) { state.managedBots = result.managed_bots; }
    if (result.rooms) { state.rooms = result.rooms; }
    renderMyRoles();
    renderPrivatePeers();
    renderMembers();
    renderSpeakerChecks();
    syncPrivateTimeMachineVisibility();  // 2026-12-04：刚加/删群员 ⇒ 私聊时光机立即跟着隐藏/恢复
    updateTurnHint();
    renderScriptRows();
    renderTimeline();
    loadMediaPrefs();        // 2026-12-08：群员变了 ⇒ 开关清单也跟着变
  }

  // 头像统一走这里，三种情况：
  //   · data URI（上传来的图）→ 渲染成 <img>；
  //   · 图片加载失败 → 退回「角色首字」的纯色圆牌（**绝不露出 alt 文本**，
  //     也绝不能让破图把圆牌撑大 —— 那会顺带把整条时间线撑出横向滚动条）；
  //   · emoji / 普通文字 → 直接当文字放进去。
  // 注意判断用的是 "data:" 而不是 "data:image"：万一某条路径把 data URI 截短了
  // （例如只剩 "data:ima"），它也该走「图片 → 加载失败 → 首字兜底」这条路，
  // 而不是当成普通文字把 "data:ima" 原样露出来。
  function fillAvatar(node, value, fallbackText) {
    node.innerHTML = "";
    var raw = value || "";
    if (raw.indexOf("data:") === 0) {
      var pic = document.createElement("img");
      pic.className = "avatar-img";
      pic.alt = "";
      pic.addEventListener("error", function () {
        node.innerHTML = "";
        node.textContent = fallbackText || "？";
        node.classList.add("is-fallback");
      });
      pic.src = raw;
      node.appendChild(pic);
      return;
    }
    node.textContent = raw || fallbackText || "？";
  }

  // ── 媒体开关（生图 / 生语音，2026-12-08）────────────────────────
  //    开关按「聊天流 × Bot」记：群里 scope = 房间 id，
  //    私聊 scope = private_<对方成员>。
  function mediaPrefKey(scopeId, botId) {
    return String(scopeId || "") + "::" + String(botId || "");
  }
  // 2026-12-22：三挡 0=默认(白) / 1=开启(黄) / 2=关闭(红)。兼容旧布尔 True→1、False→0。
  function mediaStateOf(raw) {
    if (raw === true) { return 1; }
    if (raw === false || raw == null || raw === "") { return 0; }
    var n = Number(raw);
    return (n === 0 || n === 1 || n === 2) ? n : 0;
  }
  function mediaPref(scopeId, botId) {
    var rec = (state.mediaPrefs || {})[mediaPrefKey(scopeId, botId)];
    return rec || { image_on: 0, voice_on: 0 };
  }
  // 按钮上写的是 "image"/"voice"，账本里的字段叫 "image_on"/"voice_on" ⇒ 这里统一换算。
  function mediaPrefField(kind) {
    if (kind === "image") return "image_on";
    if (kind === "voice") return "voice_on";
    return kind;
  }
  // 全局概率 0/1 锁死按钮；中间值才交给各 Bot 行内开关按 100%/0% 决定。
  function mediaProbabilityMode(raw, fallback) {
    var p = Number(raw);
    if (!isFinite(p)) { p = Number(fallback) || 0; }
    p = Math.max(0, Math.min(1, p));
    if (p <= 0) { return "off"; }
    if (p >= 1) { return "on"; }
    return "custom";
  }
  function mediaMode(kind) {
    return (state.mediaModes || {})[kind] || "custom";
  }
  // 2026-12-15 傀儡 Bot 图片开关作用域（需求文档 3.1 / 3.6 / 6.4 / 6.5）：
  //   · 私聊：按「这只傀儡 Bot × 当前对话的正常 Bot」有向配对隔离 —— 对尔尔开的图，
  //     切到爸爸时按钮必须显示关（绝不把对 A 的值串给 B）；
  //   · 群聊：群员级（房间 × 傀儡群员）—— 只影响这一个群员，不是房间级；
  //   · 前缀统一 selfimg_：shell_media_prefs 会把 selfimg_ 开头的记录并进返回。
  function puppetImageScopePrivate(peerId, memberId) {
    return "selfimg_pair_" + String(peerId || "") + "_" + String(memberId || "");
  }
  function puppetImageScopeRoom(roomId, memberId) {
    return "selfimg_room_" + String(roomId || "") + "_" + String(memberId || "");
  }
  function applyMediaPrefs(list) {
    var map = {};
    var configured = {};
    var imageConfigured = {};
    (list || []).forEach(function (item) {
      map[mediaPrefKey(item.scope_id, item.bot_id)] = {
        image_on: mediaStateOf(item.image_on),
        voice_on: mediaStateOf(item.voice_on)
      };
      var botId = String(item.bot_id || "");
      if (botId) {
        configured[botId] = !!item.voice_configured;
        imageConfigured[botId] = !!item.image_configured;
      }
    });
    state.mediaPrefs = map;
    state.voiceConfigured = configured;
    if (Object.keys(imageConfigured).length) { state.imageConfigured = imageConfigured; }
  }
  async function loadMediaPrefs() {
    try {
      var data = await enqueueQuery("media_prefs");
      if (data && data.prefs) {
        state.mediaModes = {
          image: mediaProbabilityMode(data.image_probability, 0.05),
          voice: mediaProbabilityMode(data.voice_probability, 0.2)
        };
        // 2026-12-20：留原始概率供悬浮提示显示 N%（配置保存后会重拉本函数，提示跟着变）
        function probOr(raw, fallback) {
          var p = Number(raw);
          return isFinite(p) ? Math.max(0, Math.min(1, p)) : fallback;
        }
        state.mediaProbabilities = {
          image: probOr(data.image_probability, 0.05),
          voice: probOr(data.voice_probability, 0.2)
        };
        applyMediaPrefs(data.prefs);
        // ★ 2026-12-23 全量配置状态（含傀儡 Bot）：applyMediaPrefs 只从 prefs 行拼配置状态，
        //   傀儡 Bot 没开过开关就没有对应行 ⇒ 它的 imageConfigured 丢失 ⇒ 图片按钮永远禁用。
        if (data.bot_image_configured) { state.imageConfigured = data.bot_image_configured; }
        if (data.bot_voice_configured) { state.voiceConfigured = data.bot_voice_configured; }
        renderMembers();
        renderPrivatePeers();
        // 2026-12-15：傀儡 Bot 的「图片」开关在「我的角色」面板 / 群员我的角色组 ⇒ 首次拉回也要重绘它
        renderMyRoles();
      }
    } catch (error) { /* 读不到就保持现状（开关不会误显示成已开） */ }
  }
  async function setMediaPref(scopeId, botId, kind) {
    if (mediaMode(kind) !== "custom") { return; }
    var rec = mediaPref(scopeId, botId);
    var next = { image_on: mediaStateOf(rec.image_on), voice_on: mediaStateOf(rec.voice_on) };
    // 2026-12-22：单击循环 默认(0)→开启(1)→关闭(2)→默认(0)。
    var field = mediaPrefField(kind);
    next[field] = (next[field] + 1) % 3;
    try {
      var result = await enqueueAction("set_media_pref", {
        scope_id: String(scopeId || ""),
        bot_id: String(botId || ""),
        image_on: next.image_on,
        voice_on: next.voice_on
      });
      var failure = businessError(result);
      if (failure) { showError("设置媒体开关失败：" + failure); return; }
      var map = state.mediaPrefs || {};
      map[mediaPrefKey(scopeId, botId)] = {
        image_on: next.image_on,
        voice_on: next.voice_on
      };
      state.mediaPrefs = map;
      // ★ 2026-12-23 不再整列重绘（renderMembers/renderPrivatePeers/renderMyRoles 会重建
      //   「我的角色」列表 ⇒ 点正常 Bot 的图片按钮时傀儡行闪一下）。原地替换受影响按钮即可。
      refreshMediaPrefButtons(scopeId, botId, kind);
    } catch (error) {
      showError("设置媒体开关失败：" + (error && error.message ? error.message : error));
    }
  }
  // 生图 / 生语音 两个小开关（2026-12-22 起三挡：默认白 / 开启黄 / 关闭红）
  function mediaPrefButton(scopeId, botId, label, kind, pairLabel, titleOverride) {
    var rec = mediaPref(scopeId, botId);
    var mstate = mediaStateOf(rec[mediaPrefField(kind)]);   // 0=默认 1=开启 2=关闭
    var mode = mediaMode(kind);                              // off / on / custom
    var noun = kind === "image" ? "图片" : (kind === "voice" ? "语音" : label);
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "icon-btn media-pref-btn";
    btn.textContent = label;
    // ★ 2026-12-23 记录按钮身份：setMediaPref 后**原地刷新**这个按钮（不再重绘整列列表 ⇒ 别的行不再闪）
    btn.dataset.mediaScope = String(scopeId || "");
    btn.dataset.mediaBot = String(botId || "");
    btn.dataset.mediaLabel = String(label || "");
    btn.dataset.mediaKind = String(kind || "");
    btn.dataset.mediaPair = String(pairLabel || "");
    btn.dataset.mediaTitle = String(titleOverride || "");
    function applyTitle(defaultTip) {
      btn.title = titleOverride || defaultTip;
    }

    // 概率全局锁死：off ⇒ 强制显示"关闭"红字；on ⇒ 强制显示"开启"黄字。
    // 用户拍板：位置与禁用状态不变（仍是 locked 不可点），只换字色。
    var displayState = mstate;
    if (mode === "off") { displayState = 2; }
    else if (mode === "on") { displayState = 1; }
    if (displayState === 1) { btn.classList.add("is-muted-on"); }
    else if (displayState === 2) { btn.classList.add("is-media-off"); }

    if (kind === "voice" && !(state.voiceConfigured || {})[String(botId || "")]) {
      btn.classList.add("is-locked");
      btn.disabled = true;
      btn.setAttribute("aria-disabled", "true");
      applyTitle("请先前往 设置-语音 为Bot配置音色");
      return btn;
    }
    // 2026-12-20：没配生图模型的 Bot 直接禁用图片按钮，生图概率固定为 0%
    if (kind === "image" && !(state.imageConfigured || {})[String(botId || "")]) {
      btn.classList.add("is-locked");
      btn.disabled = true;
      btn.setAttribute("aria-disabled", "true");
      applyTitle("请先前往 设置-图片 为Bot配置生图模型");
      return btn;
    }
    if (mode !== "custom") {
      var settingName = kind === "image" ? "生图片概率" : (kind === "voice" ? "生语音概率" : label);
      btn.classList.add("is-locked");
      btn.setAttribute("aria-disabled", "true");
      applyTitle("已在设置-通用-聊天室参数-" + settingName
        + (mode === "off" ? "禁用" : "启用（固定开启）"));
      btn.onclick = function (event) { event.stopPropagation(); };
      return btn;
    }
    // 中间档三挡提示（下一次回复起生效）。
    //   开启=本 Bot 必生成；关闭=本 Bot 永不生成；默认=按全局概率抽样。
    var rawProb = (state.mediaProbabilities || {})[kind];
    var prob = Number(rawProb);
    if (!isFinite(prob)) { prob = kind === "image" ? 0.1 : 0.2; }
    var pct = Math.round(prob * 1000) / 10;   // 0.15 ⇒ 15%，保留一位小数去掉浮点尾
    var prefTip;
    if (mstate === 2) {
      prefTip = "已关闭此Bot的" + noun + "：不再生成，单击恢复默认";
    } else if (mstate === 1) {
      prefTip = "下一次回复必带" + noun + "，当前的概率是" + pct + "%（单击关闭）";
    } else {
      prefTip = "默认：下次回复按当前概率 " + pct + "% 生成" + noun + "（单击开启）";
    }
    // ★ 私聊开关按「对方 Bot × 我的角色」分 ⇒ 提示里带上这一对，免得看串（pairLabel 已是「伊伊 ⇄ 爸爸」）
    applyTitle(pairLabel ? (pairLabel + "：" + prefTip) : prefTip);
    btn.onclick = function (event) {
      event.stopPropagation();
      setMediaPref(scopeId, botId, kind);
    };
    return btn;
  }

  // ★ 2026-12-23：按「scope/bot/kind」原地替换所有同名开关按钮（不重建任何列表，别的行不闪）。
  //   同一个开关可能同时出现在「麦麦Bot」行、「我的角色」行与私聊对象行 ⇒ 全部一起刷新。
  function refreshMediaPrefButtons(scopeId, botId, kind) {
    var nodes = document.querySelectorAll(".media-pref-btn");
    Array.prototype.forEach.call(nodes, function (old) {
      var ds = (old && old.dataset) || {};
      if (String(ds.mediaScope || "") !== String(scopeId || "")) { return; }
      if (String(ds.mediaBot || "") !== String(botId || "")) { return; }
      if (String(ds.mediaKind || "") !== String(kind || "")) { return; }
      if (!old.parentNode) { return; }
      var fresh = mediaPrefButton(
        ds.mediaScope, ds.mediaBot, ds.mediaLabel, ds.mediaKind,
        ds.mediaPair || "", ds.mediaTitle || ""
      );
      old.parentNode.replaceChild(fresh, old);
    });
  }

  function memberRow(member, isBot) {
    var li = document.createElement("li");
    li.setAttribute("data-member-id", member.member_id);
    // 2026-12-08：拖拽触发范围从整行缩到 div.member-text
    li.classList.add("draggable-row");

    // Bot 不可用（2026-11-28）：整行微微红底 + 悬浮提示「当前Bot不可用，请前往宿主侧检查它的状态。」。
    // ⚠️ 只标样式，不禁用「替换/删除」按钮 —— 得能把不可用 Bot 移出房间。
    var mutedMap = mutedMemberIds(currentRoom());
    var isMuted = isBot && !!mutedMap[member.member_id];
    var unavailable = isBot && !botAvailable(member.status);
    // 2026-12-06：提示文本从整行 li 挪到 .member-text（只覆盖名字+副标题那块 div），
    // 免得鼠标停在头像/行内按钮/空白也弹人设提示。
    var rowTip = "";
    if (isMuted) {
      li.classList.add("is-muted");
      rowTip = "已禁言（永久静默者）：看得见、记得住，但绝不开口。";
    } else if (unavailable) {
      // 2026-12-07：保留红底（用户要的视觉警示），但去掉禁止符 + 字色 !important
      // ——用独立的 is-unavailable-row（只管红底），不用旧的 is-unavailable（带禁止符/字色锁）。
      // 行内只留「删除」退群入口，删除 hover 能正常变红。
      li.classList.add("is-unavailable-row");
      rowTip = "当前Bot不可用，请前往宿主侧检查它的状态。";
    } else if (isBot) {
      // 不可用 Bot 优先提示状态，其次才是人设简略
      rowTip = String(member.persona_label || "") + " · …";
    }

    // 头像：我方角色可点（**上传图片**）；Bot 的头像来自它自己的配置，只读
    var avatar = document.createElement("button");
    avatar.type = "button";
    avatar.className = "avatar" + (isBot ? " is-bot" : "");
    fillAvatar(avatar, member.avatar, member.display_name.slice(0, 1));
    // ⚠️ 用 kind 判定，不用 member.editable —— 账本 member 表**没有 editable 列**，
    //    从账本恢复的角色 editable=undefined ⇒ 会被误当 Bot（2026-11-28 实测踩过）。
    // 2026-12-12：傀儡 Bot（puppet）业务上算「我的角色」，群员窗口按我方角色样式显示。
    var isMine = member.kind === "user_role" || !!member.puppet;
    if (isMine) {
      // ⚠️ 2026-11-28 用户拍板：群员窗口里我方角色**只读**——
      //    头像/名字的编辑入口只在「私聊 - 我的角色」面板，这里只给指路提示，
      //    不加 onclick（用 readonly class 消掉可点的视觉，但保留 hover title）。
      avatar.title = "可前往 私聊 - 我的角色 设置";
      avatar.classList.add("avatar-readonly");
    } else {
      // ⚠️ Bot 头像提示删除（2026-11-28 用户拍板）：不显示任何自己的 title
      //    （状态也不再塞这里，避免悬浮弹出一坨）。
      //    但 disabled 按钮会吞掉父 li 的 tooltip ⇒ 让它不拦鼠标事件，
      //    这样停头像 / 停名字 / 停整行任意处，显示的都是 li 上的人设提示。
      avatar.disabled = true;
      avatar.style.pointerEvents = "none";
    }
    li.appendChild(avatar);

    var text = document.createElement("div");
    text.className = "member-text";
    text.draggable = true;   // 2026-12-08：只有名字块能拖起整行
    // 2026-12-06：人设/状态提示只挂在名字这块 div 上（原来挂整行 li 太宽）
    if (rowTip) { text.title = rowTip; }

    // ⚠️ 群员窗口里所有人**只读**（2026-11-28）：我方角色编辑入口只在
    //    「私聊 - 我的角色」面板 ⇒ 不再有 inline name 编辑模式、不加 onclick。
    var name = document.createElement("div");
    name.className = "member-name";
    name.textContent = member.display_name;
    if (isMine) {
      name.title = "可前往 私聊 - 我的角色 设置";
    }
    // ⚠️ Bot 名字上不再挂 title（2026-11-28）：人设简略已挪到整行 li，
    //    名字再挂会抢走 li 的 tooltip，导致只有停名字才显示。
    text.appendChild(name);

    if (isBot || member.puppet) {
      // Bot 行多一行身份：人格标签 · Bot 名（我方角色只显示名字）
      // ★ 2026-12-08：Bot 名改成跟私聊「麦麦Bot」窗口同源——读 state.managedBots 的 bot_name。
      //   原来只读 state.memberPool 的 member.bot_name，添加新 Bot 后那一项还没补上
      //   ⇒ 显示「未登记 Bot」，要刷新页面才正常。受管名单是静态数据，加完即有。
      // 2026-12-12 傀儡Bot：归到「我的角色」组，但保留那行真实实例名（如「麦麦一号」）。
      var managed = null;
      (state.managedBots || []).some(function (item) {
        if (item.peer_member_id === member.member_id) { managed = item; return true; }
        return false;
      });
      var sub = document.createElement("div");
      sub.className = "member-sub";
      sub.textContent = (managed && managed.bot_name) || member.bot_name || (member.puppet ? "" : "未登记 Bot");
      text.appendChild(sub);
    }
    li.appendChild(text);

    var actions = document.createElement("div");
    actions.className = "member-actions";
    // 2026-12-08：群员 Bot 行五个按钮分两层 ——
    //   上层「禁言 | 生图 | 生语音」（黄色系开关），下层「替换 | 删除」（操作）。
    //   两层都复用 .member-actions 的纯文字/竖线样式；「我的角色」行维持单行不变。
    var actionsStack = null, actionsTop = null, actionsBottom = null;
    if (isBot && !unavailable) {
      actionsStack = document.createElement("div");
      actionsStack.className = "member-actions-stack";
      actionsTop = document.createElement("div");
      actionsTop.className = "member-actions member-actions-top";
      actionsBottom = document.createElement("div");
      actionsBottom.className = "member-actions member-actions-bottom";
      actionsStack.appendChild(actionsTop);
      actionsStack.appendChild(actionsBottom);
    }
    // 2026-12-07：按钮顺序对换为「替换 | 禁言 | 删除」——交通信号灯：绿 | 黄 | 红。
    // 不可用 Bot 只留「删除」退群入口 ⇒ 禁言/替换都不渲染。
    var replace = document.createElement("button");
    replace.type = "button";
    // 2026-12-05：member-replace-btn 用来标记「带出替换区」的那个按钮（再点一次可收起）
    replace.className = "icon-btn member-replace-btn";
    replace.textContent = "替换";
    // 2026-12-08：Bot 行加悬浮提示；「我的角色」行保持无提示
    if (isBot) { replace.title = "用新Bot取代此Bot"; }
    // 剧情时间线校验沿用后端（替换走 add_member 同款校验）
    replace.onclick = function (event) {
      event.stopPropagation();   // 别被「点替换区外收起」的全局监听当成外部点击
      startReplace(member.member_id);
    };
    if (!unavailable) { (actionsBottom || actions).appendChild(replace); }   // 2026-12-07：不可用 Bot 不显示「替换」
    // 禁言排在「替换」之后（交通信号灯：替换绿 → 禁言黄 → 删除红）
    if (isBot && !unavailable) {
      var muteBtn = document.createElement("button");
      muteBtn.type = "button";
      // 2026-12-06：文案统一「禁言」——未禁言=删除线表示「当前没禁」，已禁言=正常显示。
      // 单击直接切换，不再弹确认框。
      muteBtn.className = "icon-btn" + (isMuted ? " is-muted-on" : "");
      muteBtn.setAttribute("data-mute-btn", "1");
      muteBtn.textContent = "禁言";
      muteBtn.title = "让Bot保持沉默，只读不回。";
      muteBtn.onclick = function (event) {
        event.stopPropagation();
        setRoomMute(member.member_id, !isMuted);
      };
      (actionsTop || actions).appendChild(muteBtn);
      // 媒体开关（2026-12-08）：生图 / 生语音，按「这个房间 × 这个 Bot」记
      var mediaRoom = currentRoom();
      if (mediaRoom && member.bot_id) {
        (actionsTop || actions).appendChild(mediaPrefButton(mediaRoom.room_id, member.bot_id, "图片", "image"));
        (actionsTop || actions).appendChild(mediaPrefButton(mediaRoom.room_id, member.bot_id, "语音", "voice"));
      }
    }
    // 2026-12-14：群员「我的角色」组里的傀儡 Bot —— 补「图片」开关。
    //   2026-12-15：按需求文档 6.5「群员级」补齐：scope 用 房间 × 傀儡成员，
    //   与私聊「我的角色」面板（按 傀儡×对话对象）分开；发起「替我想」时
    //   前端只把这个开关的当前值作为 want_image 布尔快照随任务提交，后端不重读键。
    if (member.puppet && member.bot_id && !unavailable) {
      var gPuppetRoom = currentRoom();
      if (gPuppetRoom) {
        var gPuppetImgScope = puppetImageScopeRoom(gPuppetRoom.room_id, member.member_id);
        actions.appendChild(mediaPrefButton(gPuppetImgScope, member.bot_id, "图片", "image",
          (member.display_name || "这只傀儡Bot") + "：群聊替我想时带出图片"));
      }
    }
    var remove = document.createElement("button");
    remove.type = "button";
    remove.className = "icon-btn is-danger";
    remove.textContent = "删除";
    // 2026-12-08：「我的角色」行删除按钮不带悬浮提示
    if (isBot) { remove.title = "把Bot移出房间，不读不回。"; }
    else { remove.removeAttribute("title"); }
    remove.onclick = function () {
      askConfirm(
        "把「" + member.display_name + "」移出房间？",
        "她保留现在的群内记忆，但不会再知道群里后来聊了什么（退群后不再收到任何内容）。",
        function () { removeMember(member.member_id); }
      );
    };
    (actionsBottom || actions).appendChild(remove);
    if (isMuted) {
      // 禁言态：行内只有「解除禁言」可点（替换/删除都不可点）。
      replace.disabled = true;
      remove.disabled = true;
    }
    // ⚠️ 群员面板**不放**「清数据」按钮（2026-11-30 用户拍板）：
    //    这里的「删除」= Bot 退群，语义已经明确；清理是全聊天室级的不可逆操作，
    //    入口只放在私聊面板「麦麦Bot」行（那里每行就是一个受管 Bot，不跟退群混淆）。
    li.appendChild(actionsStack || actions);
    return li;
  }

  function statusDetail(member) {
    if (member.status === "ready") {
      return "名单层：Bot 运行中；握手层：maim 网关 api_key 连通 → 可接入";
    }
    if (member.status === "gateway_off") {
      return "名单层：Bot 在册；握手层：maim 网关未启用或 key 不对 → 去 bot_config.toml 的 [maim_message] 打开";
    }
    if (member.status === "style_unfixed") {
      return "名单层：Bot 运行中；握手层：maim 网关已连通 → 可以接入。\n"
        + "风格层：说话风格还没按内核侧的要求固化 → 建议先在内核侧固化风格再接入（不拦你）";
    }
    return "名单层：Bot 已停止 → 先在机器人管理里启动它";
  }


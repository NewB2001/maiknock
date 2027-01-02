  /* ── 提示 ─────────────────────────────────────────────── */

  // 系统提示写在**聊天窗口的标题行**（时光机右边），群聊 / 私聊各有一个。
  // 用 classList 只增删状态类，保住 head-notice 这个省略号样式类不被覆盖；
  // 全文始终挂在 title 上，文本再长也只省略显示、hover 能看全。
  function errorBox() {
    return state.currentView === "private" ? $("private-script-error") : $("script-error");
  }

  // source: "user"（用户操作提示，如「已经有叫佐助的角色了」）/ "upstream"（旧版上游轮询，现不再写入）
  //          / "media"（生图失败等媒体错误，2026-12-09）
  // ⚠️ 2026-12-01 起：这里是**纯操作反馈**，上游故障改走标题行小圆点（见 renderErrorNotice）。
  //    且反馈是临时的——4 秒（成功）/ 8 秒（错误）后自动消失，不再挂到下一次操作。
  //    ⚠️ 媒体错误（生图失败）**留 30 秒**：它关系到"为什么没出图"，
  //    用户通常要回头看一眼，8 秒太短（且顶部通知栏会自己收缩）。
  function setNotice(box, kind, text, source, keepMs) {
    if (!box) { return; }
    box.classList.remove("err", "ok");
    box.classList.add("head-notice", kind);
    box.textContent = text;
    box.title = text;
    box.dataset.noticeSource = source || "user";
    box.hidden = false;
    if (box.__clearTimer) { clearTimeout(box.__clearTimer); }
    box.__clearTimer = setTimeout(function () {
      box.__clearTimer = null;
      clearNotice(box);
    }, keepMs || (kind === "ok" ? 4000 : 8000));
  }

  function clearNotice(box) {
    if (!box) { return; }
    if (box.__clearTimer) { clearTimeout(box.__clearTimer); box.__clearTimer = null; }
    box.hidden = true;
    box.textContent = "";
    box.title = "";
    delete box.dataset.noticeSource;
  }

  function showError(text) {
    setNotice(errorBox(), "err", text);
  }

  // ★ 2026-12-06 P1「失败不静默」：删除 / 禁言这类改动**成功**、但收尾
  //   （宿主聊天流补建 / 相通组同步）没成时，后端把失败放进 result.warnings。
  //   ⇒ 写进聊天窗口标题行的提示栏（以前只落插件日志，用户看不见）。
  //   ⚠️ 不改操作本身的成功/失败判定 —— 数据已经改成功了，失败的是收尾。
  function showBackendWarnings(result) {
    var list = (result && result.warnings) || [];
    if (!list.length) { return false; }
    showError("操作已完成，但有收尾没成功：" + list.join("；"));
    return true;
  }

  function clearError() {
    ["script-error", "private-script-error", "room-error", "role-error"].forEach(function (id) { clearNotice($(id)); });
  }

  // 说明性提示（比如「导出还没实现」），跟错误分开放
  function showInfo(text) {
    setNotice($("script-error"), "ok", text);
  }

  function showPrivateError(text) {
    setNotice($("private-script-error"), "err", text);
  }

  /* ── 后台故障：标题行小圆点 + 点开清单（2026-12-01 重做）────────────
     旧版把故障摘要直接写进标题行那段文字，每 8 秒轮询重写一次 ⇒
     ① 常驻、点掉还会回来；② 顶掉「已添加 / 发送失败」这类操作反馈；
     ③ 路径、HTTP 码这种技术串直接糊在标题上。
     新版：标题行只留一个红色计数小圆点（有故障才出现），点开才是清单；
     点「全部忽略（本页）」后，本页不再提示当前这批故障。 */

  function activeErrors() {
    var all = state.errors || [];
    var cutoff = String(state.errorsDismissedThrough || "");
    return all.filter(function (item) {
      var lastSeen = String(item.last_seen || item.created_at || "").replace("T", " ");
      return !cutoff || lastSeen > cutoff;
    });
  }

  function alertKindLabel(kind) {
    var map = {
      forget_failed: "删除清理",
      llm_error: "模型调用",
      upstream: "上游服务",
      plugin_diag: "插件诊断"
    };
    return map[String(kind || "")] || (kind || "故障");
  }

  function fillAlertList(errs) {
    var list = $("alert-list");
    if (!list) { return; }
    list.innerHTML = "";
    errs.forEach(function (item) {
      var li = document.createElement("li");
      var meta = document.createElement("span");
      meta.className = "alert-item-meta";
      var stamp = String(item.last_seen || item.created_at || "").replace("T", " ");
      meta.textContent = "[" + alertKindLabel(item.kind) + "] " + (stamp.slice(5, 16) || "");
      li.appendChild(meta);
      li.appendChild(document.createTextNode(String(item.text || "（没有摘要）")));
      list.appendChild(li);
    });
    var title = $("alert-pop-title");
    if (title) { title.textContent = "后台故障 · " + errs.length + " 条"; }
  }

  function positionAlertPop(bell) {
    var pop = $("alert-pop");
    if (!pop || !bell) { return; }
    var r = bell.getBoundingClientRect();
    pop.style.top = Math.round(r.bottom + 6) + "px";
    pop.style.right = Math.max(8, Math.round(window.innerWidth - r.right)) + "px";
  }

  function openAlertPop(bell) {
    var errs = activeErrors();
    if (!errs.length) { return; }
    fillAlertList(errs);
    var pop = $("alert-pop");
    if (!pop) { return; }
    pop.hidden = false;
    positionAlertPop(bell);
  }

  function closeAlertPop() {
    var pop = $("alert-pop");
    if (pop) { pop.hidden = true; }
  }

  function toggleAlertPop(bell) {
    var pop = $("alert-pop");
    if (!pop) { return; }
    if (!pop.hidden) { closeAlertPop(); return; }
    openAlertPop(bell);
  }

  function renderErrorNotice() {
    var errs = activeErrors();
    // 标题行：只更新小圆点（有故障才出现；数字=当前这批的条数）
    ["alert-bell-group", "alert-bell-private"].forEach(function (id) {
      var bell = $(id);
      if (!bell) { return; }
      if (!errs.length) {
        bell.hidden = true;
        bell.textContent = "";
        bell.title = "";
      } else {
        bell.hidden = false;
        bell.textContent = String(errs.length);
        bell.title = "后台故障 " + errs.length + " 条，点开看看";
      }
    });
    // 清单开着就跟着刷新（故障可能新增/过期）
    // ★ 2026-12-19：用户已经打开时**绝不自动收起**——轮询里故障过期/被清会让 errs 变空，
    //   旧逻辑直接 closeAlertPop()，害得用户每次都得重新点开。现在只有用户主动点
    //   「忽略」/点弹窗外/Esc 才关；errs 为空时保留当前显示内容，小圆点照常隐藏。
    var pop = $("alert-pop");
    if (pop && !pop.hidden && errs.length) {
      fillAlertList(errs);
      var bell = state.currentView === "private" ? $("alert-bell-private") : $("alert-bell-group");
      if (bell && !bell.hidden) { positionAlertPop(bell); }
    }
    // 旧版会把「上游故障」写进标题行文字：这里兜底清掉残留，升级后不会再写。
    ["script-error", "private-script-error"].forEach(function (id) {
      var box = $(id);
      if (box && box.dataset.noticeSource === "upstream") { clearNotice(box); }
    });
  }

  // 2026-12-19：复制故障清单到剪贴板。iframe 沙箱（allow-scripts allow-forms，无
  // clipboard-write）⇒ navigator.clipboard 不可用，沿用 copyTo 的 execCommand 通路。
  // 复制内容 = 弹窗标题 + 每条故障的元信息与正文（即气泡里看得见的全部文字）。
  function copyAlertContent(btn) {
    var title = $("alert-pop-title");
    var list = $("alert-list");
    var lines = [];
    if (title) { lines.push(title.textContent.trim()); }
    if (list) {
      Array.prototype.forEach.call(list.querySelectorAll("li"), function (li) {
        lines.push((li.textContent || "").trim());
      });
    }
    var text = lines.join("\n");
    if (!text || !btn) { return; }
    try {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.left = "-9999px";   // 离屏但可 focus/select（display:none 时 execCommand 不生效）
      document.body.appendChild(area);
      area.focus();
      area.select();
      document.execCommand("copy");
      document.body.removeChild(area);
      var old = btn.textContent;
      btn.textContent = "已复制";
      setTimeout(function () { btn.textContent = old; }, 1500);
    } catch (error) {
      // 复制失败就留着让用户手动选文字，不弹错打扰
      btn.textContent = "复制失败";
      setTimeout(function () { btn.textContent = "复制"; }, 1500);
    }
  }

  async function dismissErrorsForPage() {
    // 2026-12-20：旧实现只记「最大 last_seen」到内存，故障一复发（last_seen 推进）
    // 就会重新冒出来，刷新页面更是全丢 ⇒ 点「忽略」形同虚设。
    // 现在按稳定指纹 report_id 交给后端永久记住；复发/刷新/iframe 重建都不再提示。
    var errs = activeErrors();
    if (!errs.length) { closeAlertPop(); renderErrorNotice(); return; }
    var ids = errs.map(function (item) { return String(item.report_id || ""); })
      .filter(function (x) { return !!x; });
    if (!ids.length) { closeAlertPop(); renderErrorNotice(); return; }
    try {
      var result = await enqueueAction("dismiss_errors", {
        report_ids_json: JSON.stringify(ids)
      });
      var failure = businessError(result);
      if (failure) { showError("忽略故障失败：" + failure); return; }
    } catch (error) {
      showError("忽略故障失败：" + (error && error.message ? error.message : error));
      return;
    }
    // 后端记住后立刻从本地列表剔除，红点当次就消失，不等下一轮轮询。
    var dismissed = {};
    ids.forEach(function (id) { dismissed[id] = true; });
    state.errors = (state.errors || []).filter(function (item) {
      return !dismissed[String(item.report_id || "")];
    });
    closeAlertPop();
    renderErrorNotice();
  }

  function applyErrorsData(data) {
    state.errors = (data && data.errors) || [];
    renderErrorNotice();
    // ★ 2026-12-09：顺带取「最近一次生图失败」的提示。
    //   下游生图插件失败时会**取消整次生图** ⇒ 聊天窗口里什么都没发生，
    //   用户只能自己翻日志才知道 ⇒ 这里写进**聊天窗口顶部通知栏**。
    applyMediaNotice(data && data.media_notice);
    applyConfigDriftBanner(data && data.config_drift);
  }

  async function pollErrors() {
    try {
      var data = await enqueueQuery("errors");
      applyErrorsData(data);
    } catch (error) {
      /* 轮询失败不打扰用户（可能是插件重载中） */
    }
  }

  // 生图失败提示 → 聊天窗口顶部通知栏（群聊 / 私聊各一个）。
  // ⚠️ **同一条只显示一次**（按 id 去重）：提示存在共享账本里，8 秒一轮会反复取到。
  // ⚠️ 失败发生在哪个作用域就写哪个窗口；若当前看的不是那个窗口，**两个都写**，
  //    保证用户不管在看群聊还是私聊都能看见（文案里也写明了是私聊还是群聊）。
  // 宿主配置脱轨 → 聊天窗口顶部通知栏（群聊 / 私聊各一个），持续到差异消失。
  // 与生图失败提示分开用 noticeSource="config-drift"，清理时只清自己那条。
  function applyConfigDriftBanner(drift) {
    var fields = (drift && drift.fields) || {};
    var keys = Object.keys(fields);
    var boxes = [$("script-error"), $("private-script-error")];
    if (!keys.length) {
      boxes.forEach(function (box) {
        if (box && box.dataset && box.dataset.noticeSource === "config-drift") { clearNotice(box); }
      });
      return;
    }
    var summaries = keys.map(function (key) {
      var f = fields[key];
      var names = (f.deviants || []).map(function (d) {
        return d.name + (d.is_self ? "(当前)" : "") + "(" + d.value + ")";
      });
      return f.label + "：默认" + f.default + "，脱轨 " + names.join("、");
    });
    var text = "⚠️ 宿主配置脱轨：" + summaries.slice(0, 2).join("；")
      + (summaries.length > 2 ? " 等 " + summaries.length + " 项" : "");
    var full = "以下 Bot 的宿主配置和插件默认不一致（每个 Bot 各自独立）：\n"
      + summaries.join("\n")
      + "\n去对应 Bot 的宿主页面改好后，回来点「重新读取」。";
    boxes.forEach(function (box) {
      if (!box) { return; }
      if (box.dataset && box.dataset.noticeSource === "config-drift" && box.title === full) { return; }
      setNotice(box, "err", text, "config-drift", 86400000);
      box.title = full;
    });
  }

  function applyMediaNotice(notice) {
    if (!notice || !notice.text) { return; }
    var id = String(notice.id || "");
    if (!id || id === state.lastMediaNoticeId) { return; }
    state.lastMediaNoticeId = id;
    var text = String(notice.text);
    // ★ 完整说明（**悬停**才看得到）：通知栏只有一行位置，86 个字会被省略号
    //   切掉，恰恰把「可调大 basic.llm_timeout_seconds」这个可操作提示切没了。
    var full = String(notice.detail || notice.text);
    var isPrivate = String(notice.scope || "") === "private";
    var boxes = isPrivate
      ? [$("private-script-error"), $("script-error")]
      : [$("script-error"), $("private-script-error")];
    boxes.forEach(function (box) {
      if (!box) { return; }
      // 已经显示过同一条（另一个窗口也写了）就不重复写
      if (box.dataset && box.dataset.noticeSource === "media" && box.title === full) { return; }
      setNotice(box, "err", text, "media", 30000);
      // setNotice 把 title 设成了 text ⇒ 这里换成完整说明（悬停可见）
      if (full !== text) { box.title = full; }
    });
  }

  // 轮询 Bot 可用性 + 资料（2026-11-28/30）：恢复后可自动解禁，改名/换头像也自动跟上。
  // ⚠️ 只在**真的变了**才重绘 —— 避免每隔 8 秒冲掉用户在聊天窗口的滚动位置。
  function applyBotStatusData(data) {
      var fresh = (data && data.bots) || [];
      if (!fresh.length) { return; }
      var changed = false;
      fresh.forEach(function (b) {
        var pid = String(b.peer_member_id || "");
        var newName = String(b.display_name || "");
        var newAvatar = String(b.avatar || "");
        var managed = managedBotById(pid);
        var member = memberById(pid);
        if (managed && String(managed.status || "") !== String(b.status || "")) {
          managed.status = b.status || "";
          changed = true;
        }
        // 资料变化：后端已从配置/头像原图解析好，前端只比对后更新并重绘。
        if (managed && newName && String(managed.peer_name || "") !== newName) {
          managed.peer_name = newName; changed = true;
        }
        if (managed && newAvatar && String(managed.avatar || "") !== newAvatar) {
          managed.avatar = newAvatar; changed = true;
        }
        if (member && String(member.status || "") !== String(b.status || "")) {
          member.status = b.status || "";
          changed = true;
        }
        if (member && newName && String(member.display_name || "") !== newName) {
          member.display_name = newName; changed = true;
        }
        if (member && newAvatar && String(member.avatar || "") !== newAvatar) {
          member.avatar = newAvatar; changed = true;
        }
      });
      if (changed) {
        renderPrivatePeers();   // 内部会刷私聊窗口禁用态
        renderMembers();        // 内部会刷群聊窗口禁用态
        renderTimeline();
        renderPrivate();
      }
  }

  async function pollBotStatus() {
    try {
      var data = await enqueueQuery("bot_status");
      applyBotStatusData(data);
    } catch (error) {
      /* 轮询失败不打扰用户（可能是插件重载中） */
    }
  }

  // 2026-12-24 P0-2：后台轮询聚合 —— 错误/Bot状态/未读/私聊时间一致性/房间时间锁
  // 合成一条 bg_tick；旧后端还没重启（无此接口）时自动退回原来的分离轮询，页面无感。
  async function pollBgTick(peerMemberId, myMemberId, clockRoomId) {
    var args = { limit: 200 };
    if (peerMemberId && myMemberId) {
      args.peer_member_id = String(peerMemberId);
      args.my_member_id = String(myMemberId);
    }
    if (clockRoomId) { args.clock_room_id = String(clockRoomId); }
    try {
      var data = await enqueueQuery("bg_tick", args);
      if (!data || data.ok === false) { throw new Error("bg_tick_unavailable"); }
      applyErrorsData(data);
      applyBotStatusData(data);
      if (data.unread && typeof data.unread === "object") {
        applyUnreadPayload(data.unread);
      }
      if (peerMemberId && myMemberId && data.private_consistent
          && typeof data.private_consistent === "object") {
        var pairKeyNow = String(peerMemberId) + "::" + String(myMemberId);
        state.privateTimeConsistency[pairKeyNow] = {
          consistent: !!data.private_consistent.consistent,
          compare: !!data.private_consistent.compare,
          at: Date.now()
        };
        updateWindowDisabled();
      }
      if (clockRoomId && data.clock_status && typeof data.clock_status === "object") {
        var cLi = document.querySelector('#roomlist li[data-room-id="' + clockRoomId + '"]');
        var cBtn = cLi && cLi.querySelector(".room-clock-toggle");
        if (cBtn) {
          if (data.clock_status.ok) {
            roomClockStatusCache[clockRoomId] = { at: Date.now(), data: data.clock_status };
            applyRoomClockStatus(cBtn, data.clock_status);
          } else {
            delete roomClockStatusCache[clockRoomId];
            applyRoomClockStatus(cBtn, data.clock_status);
          }
        }
      }
      return true;
    } catch (error) {
      try { await pollErrors(); } catch (e1) {}
      try { await pollBotStatus(); } catch (e2) {}
      try { await refreshUnreadCounts(); } catch (e3) {}
      if (peerMemberId && myMemberId) {
        try { await refreshPrivateTimeConsistency(); } catch (e4) {}
      }
      if (clockRoomId) {
        var cLi2 = document.querySelector('#roomlist li[data-room-id="' + clockRoomId + '"]');
        var cBtn2 = cLi2 && cLi2.querySelector(".room-clock-toggle");
        if (cBtn2) {
          try { await refreshRoomClockStatus(clockRoomId, cBtn2, true); } catch (e5) {}
        }
      }
      return false;
    }
  }

  // ⚠️ **后台兜底刷新必须串行**（2026-12-01 实测根因）：
  //    页面↔宿主的桥**同时只允许 2 个在途请求**，第 3 个直接报
  //    「Two requests are already running」。原来这里是四个查询一起发 ⇒
  //    errors / bot_status 占满两个槽、后面的 timeline / private_threads 每轮
  //    都被拒，又被各自的 catch 静默吞掉 —— 表现为「刷新一直在跑，数据永远拉不回来」
  //    （实测：私聊迟到的文字说明 10 秒就进了账本，页面却要手动刷新才显示）。
  //    ⇒ 逐个 await：任一时刻最多 1 个在途；上一轮没跑完就跳过本轮。
  var backgroundRefreshBusy = false;
  // F-33：六路各自计数，连续 3 次失败才提示一次，成功即清零（避免插件重载时刷屏）。
  var bgRouteFailures = {};
  function bgRouteOk(name) { bgRouteFailures[name] = 0; }
  function bgRouteFail(name, error) {
    var n = (bgRouteFailures[name] || 0) + 1;
    bgRouteFailures[name] = n;
    if (n === 3) {
      showError("后台刷新「" + name + "」连续失败：" + (error && error.message ? error.message : error));
    }
  }

  async function runBackgroundRefresh() {
    if (backgroundRefreshBusy) { return; }
    if (document.hidden) { return; }   // 隐藏页不轮询；回到可见时由 visibilitychange 补一次
    if (window.maibotQueueBusy && window.maibotQueueBusy()) { return; }  // 队列忙 ⇒ 本轮让路
    backgroundRefreshBusy = true;
    try {
      // 2026-12-24 P0-2：后台聚合上下文（私聊对 + 本轮轮转到的房间时间锁）
      var bgPeer = suggestIsPrivate() ? String(state.currentPeerId || "") : "";
      var bgMy = suggestIsPrivate() ? String(state.privateSpeaker || "") : "";
      var bgClockRoomId = "";
      var roomsForClock = state.rooms || [];
      if (roomsForClock.length) {
        var clockRoom = roomsForClock[roomClockCursor % roomsForClock.length];
        roomClockCursor = (roomClockCursor + 1) % roomsForClock.length;
        if (clockRoom && clockRoom.room_id) {
          var clockLi = document.querySelector('#roomlist li[data-room-id="' + clockRoom.room_id + '"]');
          var clockBtn = clockLi && clockLi.querySelector(".room-clock-toggle");
          if (clockBtn) { bgClockRoomId = String(clockRoom.room_id); }
        }
      }
      // 2026-12-24 P0-2：错误列表 + Bot 状态 + 未读数 + 一致性 + 时间锁一次聚合（旧后端自动回退）
      try { await pollBgTick(bgPeer, bgMy, bgClockRoomId); bgRouteOk("后台聚合"); }
      catch (error) { bgRouteFail("后台聚合", error); }
      if (window.maibotQueueBusy && window.maibotQueueBusy()) { return; }
      // 等待期由 pollRealBeat / pollPrivateReal 每 1s 拉，这里只兜底「收尾后」的空窗。
      // 2026-12-05 v2：仍是每轮 1 次查询，只在房间间轮转，不增加桥负载
      try {
        if (!state.turn) {
          var roomsForUnread = state.rooms || [];
          if (roomsForUnread.length) {
            var roomEntry = roomsForUnread[unreadRoomCursor % roomsForUnread.length];
            unreadRoomCursor = (unreadRoomCursor + 1) % roomsForUnread.length;
            if (roomEntry && roomEntry.room_id) { await loadRoomTimeline(roomEntry.room_id); }
          }
        }
        bgRouteOk("群聊时间线");
      } catch (error) { bgRouteFail("群聊时间线", error); }
      if (window.maibotQueueBusy && window.maibotQueueBusy()) { return; }
      try {
        // 2026-12-06：逐对存 ⇒ 判据改成「有没有任何一对还在等」
        //（原口径：全局只有一个 privateTurn 槽，非空就不重复拉）
        if (!anyPrivateTurnRunning()) {
          // 2026-12-24 P1-3：改为「有差异才渲染」——loadPrivateThreads 内部已按差异
          // 重绘线程列表与时间线；这里只在确实有变化却未渲染时补一次，避免每 8 秒
          // 空转重建整窗 DOM（迟到回复仍会被 timelinesEqual 差异判出来）。
          // ★ 2026-12-16 修：这里和下面的后台刷新都在 suggestIsPrivate() 所在 IIFE 内，
          //   不能调另一个 IIFE 的 isPrivateView()（实测 ReferenceError，触发 F-33 连续失败提示）。
          var privateRefresh = await loadPrivateThreads();
          if (suggestIsPrivate() && !anyPrivateTurnRunning()
              && privateRefresh && privateRefresh.changed && !privateRefresh.rendered) {
            renderPrivatePeers(); renderPrivate(true);
          }
        }
        bgRouteOk("私聊线程");
      } catch (error) { bgRouteFail("私聊线程", error); }
      // 时间一致性与房间时间锁已在顶部 bg_tick 聚合里一并刷新。
    } finally {
      backgroundRefreshBusy = false;
    }
  }

  function clearPrivateError() {
    clearNotice($("private-script-error"));
  }

  /* ── 危险操作的通用确认层 ────────────────────────────────
     只用于删房间 / 删角色 / 删群员 / 删私聊对象这类不可撤销的操作。
     点【确认删除】才真正执行；取消 / ESC / 点遮罩都只是关掉，什么都不做。
     同一时刻只显示一个，重复调用以最后一次为准。                    */
  var confirmAction = null;

  function closeConfirm() {
    confirmAction = null;
    var overlay = $("confirm-overlay");
    if (overlay) { overlay.hidden = true; }
  }

  // 2026-12-20：新增可选 body（列表文本）——房间解散要恢复「· 房间（Bot）」清单块，
  //   但不再借 showCleanup 把确认卡搬进 Bot 详情窗。不传 body 时行为完全不变。
  // 2026-12-24：新增可选 okLabel（确认按钮文案）——非删除类操作（添加/还原傀儡Bot）
  //   复用同一确认框，默认仍是「确认删除」，现有调用不受影响。
  function askConfirm(title, detail, onConfirm, body, okLabel) {
    var overlay = $("confirm-overlay");
    if (!overlay) { if (onConfirm) { onConfirm(); } return; }
    confirmAction = onConfirm || null;
    $("confirm-title").textContent = title;
    $("confirm-detail").textContent = detail || "这个操作不可撤销。";
    $("confirm-ok").textContent = okLabel || "确认删除";
    var bodyEl = $("confirm-body");
    if (bodyEl) {
      bodyEl.textContent = body || "";
      bodyEl.hidden = !body;
    }
    overlay.hidden = false;
    $("confirm-ok").focus();
  }

  function initConfirm() {
    $("confirm-ok").onclick = function () {
      var action = confirmAction;
      closeConfirm();
      if (action) { action(); }
    };
    $("confirm-cancel").onclick = closeConfirm;
    // 只点遮罩本身才算取消，点卡片内部不关
    $("confirm-overlay").onclick = function (event) {
      if (event.target === $("confirm-overlay")) { closeConfirm(); }
    };
    document.addEventListener("keydown", function (event) {
      // 2026-12-30：标记已处理，避免详情弹窗的 ESC 监听同时把底下的弹窗也关掉
      // 2027-01-02：stopImmediatePropagation 防止后续同层监听（如图片放大窗）在确认框关闭后再关掉底层窗
      if (event.key === "Escape" && !$("confirm-overlay").hidden) {
        event.preventDefault();
        event.stopImmediatePropagation();
        closeConfirm();
      }
    });
  }

  // 业务失败由插件用 ok=false 返回（不抛异常），这里统一取错误文案
  function businessError(result) {
    if (result && result.ok === false) {
      return result.error || "操作失败";
    }
    return null;
  }

  /* ── 按 Bot 清理数据（2026-11-30）──────────────────────────────────
     入口只在左栏「麦麦Bot」行（群员面板的「删除」= 退群，不放清理按钮）。
     点一下先预检（只读），展示将删什么；确认后才启动后台任务，
     轮询状态直到出报告。宿主 API 10 秒超时 ⇒ 执行必须异步。      */
  var cleanupAction = null;
  var cleanupTimer = null;

  function closeCleanup() {
    if (cleanupTimer) { clearInterval(cleanupTimer); cleanupTimer = null; }
    cleanupAction = null;
    var overlay = $("cleanup-overlay");
    if (overlay) { overlay.hidden = true; }
  }

  function showCleanup(title, detail, body, onOk, okLabel, hideCancel) {
    if (cleanupTimer) { clearInterval(cleanupTimer); cleanupTimer = null; }
    var overlay = $("cleanup-overlay");
    if (!overlay) { if (onOk) { onOk(); } return; }
    cleanupAction = onOk || null;
    $("cleanup-title").textContent = title;
    $("cleanup-detail").textContent = detail || "";
    $("cleanup-body").textContent = body || "";
    $("cleanup-ok").textContent = okLabel || "开始重置";
    $("cleanup-ok").hidden = !onOk;
    // 2026-12-09：每次打开清理/解散确认都清掉上一次的成功提示
    var st = $("cleanup-status");
    if (st) { st.hidden = true; st.textContent = ""; }
    // 2026-12-08：内容已搬进详情弹窗的「重置插件数据」页；取消按钮已删
    showRoleDetailTab("reset");
    // 2026-12-15：预检返回后按钮才出现 ⇒ 这里再刷一次入群禁用态
    updateCleanupLock();
    var detail = $("role-detail-overlay");
    if (detail) { detail.hidden = false; }
    var focusTarget = onOk && !isCleanupLocked() ? $("cleanup-ok") : null;
    if (focusTarget && !focusTarget.hidden) { focusTarget.focus(); }
  }

  function initCleanup() {
    $("cleanup-ok").onclick = function () {
      // ⚠️ 2026-12-30：「开始重置」按钮不是立刻执行（统计/预检在打开重置页时已展示）；
      //   它只触发确认框，真正清理必须由用户在确认框里点「确认重置」。
      // 2026-12-15：入群态硬拦截（即使按钮被别处误启用也不放行）
      if (isCleanupLocked()) {
        showError("该 Bot 已加入群聊，退出群聊-房间后才可重置插件数据");
        return;
      }
      // 2026-12-30：不清空 cleanupAction ——「开始重置」只弹确认框，取消/ESC 后还能再点
      var action = cleanupAction;
      if (action) { action(); }
    };
    $("cleanup-overlay").onclick = function (event) {
      if (event.target === $("cleanup-overlay")) { closeCleanup(); }
    };
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !$("cleanup-overlay").hidden) { closeCleanup(); }
    });
  }

  /* ── Bot 编辑弹窗：剧情时间线对齐（2026-12-04）─────────────────────
     入口在麦麦Bot 行「编辑」。当前时间静态读一次；下拉列可用 Bot（排除禁用、
     当前 Bot、同剧情时间戳、没档案的），无选项则禁用；选中才有「开始同步」。 */
  var botEditMemberId = "";
  // 2026-12-12：当前Bot剧情时间线改为静态 —— 打开弹窗时读一次，不再 3 秒轮询。
  function closeBotEdit() {
    botEditMemberId = "";
    var overlay = $("bot-edit-overlay");
    if (overlay) { overlay.hidden = true; }
  }

  function updateBotEditSync() {
    var sel = $("bot-edit-target");
    // 2026-12-08：Bot 已入群 ⇒ 详情弹窗「同步剧情时间」内容区整块禁用
    var inGroup = !!botEditMemberId && peerInGroup(botEditMemberId);
    // ★ 2026-12-13：Bot 正在回复中（还有没回话的聊天流）⇒ 同步禁用 ——
    //   此刻注入旁白/回到此处改的时间正与聊天对象联动，再来改时间锁/对齐会把
    //   两边拨脱轨。口径同「入群禁用」（anyPrivateTurnRunning 的按 Bot 版本）。
    var replying = !!botEditMemberId && privatePeerIsWaiting(botEditMemberId);
    var blocked = inGroup || replying;
    var pane = $("role-detail-sync-pane");
    if (pane) { pane.classList.toggle("is-locked", blocked); }
    var hint = $("bot-edit-lock-hint");
    if (hint) {
      hint.hidden = !blocked;
      if (replying && !inGroup) {
        hint.textContent = "这个 Bot 正在回复中，等回复完成后再同步剧情时间";
      } else {
        hint.textContent = "退出群聊-房间才可操作";
      }
    }
    // 2026-12-12：入群/回复中把「目标Bot / 开始同步」换成提示（时间锁状态仍常显）。
    var clockRow = $("bot-clock-row");
    if (clockRow) { clockRow.hidden = false; }
    // ★ 2026-12-13：目标 Bot 没有可用选项（都不可用 / 时间已相同 / 只有自己）⇒
    //   整个「目标Bot」组件（label + 下拉 + 提示）直接隐藏，不留空壳。
    var noOptions = !sel || sel.options.length === 0;
    var targetBlock = $("bot-edit-target-block");
    if (targetBlock) { targetBlock.hidden = blocked || noOptions; }
    var actions = $("bot-edit-actions");
    if (actions) { actions.hidden = blocked || noOptions; }
    if (sel) { sel.disabled = blocked || noOptions; }
    $("bot-edit-sync").disabled = blocked || noOptions || !sel || !sel.value;
    // ★ 2026-12-13：时间锁按钮也必须遵守「入群 / 回复中」禁用 —— 否则同步表单
    //   禁了但锁按钮照样能点，用户在 Bot 回复中改锁 ⇒ 与聊天对象剧情时间脱轨。
    //   （历史 bug：applyPrivateClockStatus 会把 disabled 无条件改回 false）
    var clockBtn = $("bot-clock-toggle");
    if (clockBtn) {
      clockBtn.dataset.uiBlocked = blocked ? "true" : "false";
      if (blocked) {
        clockBtn.disabled = true;
        clockBtn.title = replying && !inGroup
          ? "等它回完再改时间锁"
          : "退出群聊房间后才能改";
      } else {
        // 回复结束 ⇒ 恢复可点（状态文案/title 由 applyPrivateClockStatus 管）
        clockBtn.disabled = false;
        var lockOn = clockBtn.dataset.locked === "true";
        clockBtn.title = lockOn
          ? "点一下解锁，只有回复耗时会推进剧情时间" : "点一下锁住剧情时间";
      }
    }
  }

  function applyPrivateClockStatus(data) {
    var row = $("bot-clock-row");
    // 2026-12-11：独立的「锁定/解锁」按钮已删，状态文案本身即按钮
    var button = $("bot-clock-toggle");
    if (!row || !button) { return; }
    var inRoom = !!(data && data.clock_mode === "room") || peerInGroup(botEditMemberId);
    row.hidden = false;
    button.dataset.locked = "";
    if (inRoom) {
      // 入房后由「房间」行的集体总阀统一管理：这里只读显示，不给操作入口，
      // 但**不能整行藏起来**（用户会以为开关丢了）。
      button.textContent = (data && data.ok && typeof data.locked === "boolean")
        ? ("时间锁：" + (data.locked ? "已锁" : "未锁") + "（请移步房间窗口操作）")
        : "时间锁：由房间行统一管理";
      button.disabled = true;
      button.title = "已入群，去「房间」对应行的锁开关操作";
      return;
    }
    if (!data || !data.ok || typeof data.locked !== "boolean") {
      button.textContent = "时间锁：读取失败";
      button.disabled = true;
      return;
    }
    button.textContent = "时间锁：" + (data.locked ? "已锁" : "未锁");
    button.dataset.locked = data.locked ? "true" : "false";
    // ★ 2026-12-13：回复中/入群禁用态优先（updateBotEditSync 用 dataset.uiBlocked 传进来），
    //   不能被这里无条件改回可点。
    var uiBlocked = button.dataset.uiBlocked === "true";
    button.disabled = uiBlocked;
    button.title = uiBlocked
      ? (button.title || "当前不可操作")
      : (data.locked ? "点一下解锁，只有回复耗时会推进剧情时间" : "点一下锁住剧情时间");
  }

  async function togglePrivateClock() {
    var button = $("bot-clock-toggle");
    if (!button || !botEditMemberId || peerInGroup(botEditMemberId)) { return; }
    var desired = button.dataset.locked !== "true";
    button.disabled = true;
    try {
      var result = await enqueueAction("timeline_clock_set", {
        peer_member_id: botEditMemberId,
        locked: desired
      });
      if (!result || !result.ok) {
        showError((result && result.error) || "修改时间锁失败");
      } else {
        showInfo(desired ? "已锁定剧情时间" : "已解锁剧情时间");
      }
      var status = await enqueueQuery("timeline_clock_status", { peer_member_id: botEditMemberId });
      applyPrivateClockStatus(status);
      if (status && status.ok) {
        $("bot-edit-current").textContent = "当前Bot的剧情时间线：" + status.story_now;
      }
      // ★ 2026-12-13：时间锁切换后**立刻**重算右侧窗口的「剧情时间一致性」——
      //   上锁/解锁会改变这只 Bot 的有效剧情时刻，与聊天对象可能脱轨；不刷新的话
      //   要切一下聊天窗口才禁用（用户实测）。这里主动重拉并触发 updateWindowDisabled。
      await refreshPrivateTimeConsistency();
      await refreshPrivatePeersForTimeline();
    } catch (error) {
      showError("修改时间锁失败：" + (error && error.message ? error.message : error));
      applyPrivateClockStatus(null);
    }
  }

  // epoch 秒 → yyyy-mm-dd hh:mm:ss（本地时区，跟后端 story_ts 同一口径）
  function botStoryStamp(ts) {
    var n = Number(ts);
    if (!n) { return "未设置"; }
    var d = new Date(n * 1000);
    function pad(x) { return (x < 10 ? "0" : "") + x; }
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate())
      + " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  async function openBotEdit(memberId, displayName) {
    var overlay = $("bot-edit-overlay");
    if (!overlay) { return; }
    botEditMemberId = memberId;
    $("bot-edit-detail").textContent = "";
    $("bot-edit-detail").hidden = true;
    $("bot-edit-current").textContent = "当前Bot的剧情时间线：读取中…";
    var sel = $("bot-edit-target");
    sel.innerHTML = "";
    updateBotEditSync();
    // 2026-12-21：不再写死切回 sync —— 打开弹窗选哪个标签由 openRoleDetail 决定，
    // 这里只负责加载「同步剧情时间」页的数据，不再抢标签选中态。
    var detail = $("role-detail-overlay");
    if (detail) { detail.hidden = false; }
    try {
      // ★ 2026-12-04：每次打开都重新拉档案 ⇒ 下拉里的剧情线时间戳永远是最新的
      var data = await enqueueQuery("bot_timeline_status");
      var bots = (data && data.bots) || [];
      // ★ 2026-12-04 二改：第一行「当前Bot的剧情时间线」以**时光机弹窗**为准 ——
      //   走 story_now query（读真实时间线现算），不再用档案里的 story_ts 快照
      //   （档案是写操作时顺手记的，会滞后：实测差了 7 小时）。
      //   口径与 loadStoryAnchor 完全一致：对方 = 被编辑的 Bot，我方 = 当前私聊角色。
      var params = { peer_member_id: memberId };
      if (state.privateSpeaker) { params.my_member_id = state.privateSpeaker; }
      var nowData = await enqueueQuery("story_now", params);
      // ★ 2026-12-16：当前Bot时间显示改为跟下拉用**同一批数据**（bot_timeline_status
      //   的 bots，同一个 now 算出来的 story_ts），再用同一个 botStoryStamp 格式化。
      //   旧的 nowData.story_now 是**另一次请求、另一个 now**，经秒截断后会跟下拉
      //   差 1 秒（用户实测弹窗里两处时间永远差一点）。锁状态仍读 nowData。
      var selfEntry = bots.find(function (b) { return b.member_id === memberId; });
      var selfStamp = selfEntry ? botStoryStamp(selfEntry.story_ts) : "";
      $("bot-edit-current").textContent = "当前Bot的剧情时间线："
        + (selfStamp || ((nowData && nowData.story_now) ? nowData.story_now : "（读不到）"));
      applyPrivateClockStatus(nowData);
      // 可用 Bot：排除禁用 + 排除自己 + 必须有剧情时间档案 + 排除时间已相同的。
      // ★ 2026-12-16：恢复「排除跟当前 Bot 时间相同」过滤。与旧版不同——现在
      //   当前 Bot 和每个候选项的 story_ts 都来自**同一批 bots、同一个 now**（selfEntry
      //   也从 bots 取），不再拿档案快照和实时 story_now 两个口径比，所以不会闪进闪出。
      //   秒级 round 比较，与后端 _clocks_aligned 口径一致。
      var selfTs = selfEntry ? Number(selfEntry.story_ts) : 0;
      var available = bots.filter(function (b) {
        if (b.member_id === memberId) { return false; }
        if (!Number(b.story_ts)) { return false; }
        // 时间已和当前 Bot 一致（秒级）⇒ 无需对齐，不列为参照
        if (selfTs && Math.round(Number(b.story_ts)) === Math.round(selfTs)) { return false; }
        var managed = (state.managedBots || []).find(function (m) {
          return m.peer_member_id === b.member_id;
        });
        return !managed || botAvailable(managed.status);
      });
      available.forEach(function (b) {
        var option = document.createElement("option");
        option.value = b.member_id;
        option.textContent = b.display_name + "（" + botStoryStamp(b.story_ts) + "）";
        sel.appendChild(option);
      });
      sel.disabled = available.length === 0;
      sel.selectedIndex = -1;   // 默认空白，不占用任何选项
      updateBotEditSync();
    } catch (error) {
      $("bot-edit-current").textContent = "当前Bot的剧情时间线：读取失败";
      $("bot-edit-detail").textContent = "读取剧情时间失败：" + (error && error.message ? error.message : error);
    $("bot-edit-detail").hidden = false;
    }
    updateBotEditSync();
    sel.focus();
  }

  function initBotEdit() {
    $("bot-edit-target").onchange = updateBotEditSync;
    $("bot-clock-toggle").onclick = togglePrivateClock;
    $("bot-edit-overlay").onclick = function (event) {
      if (event.target === $("bot-edit-overlay")) { closeBotEdit(); }
    };
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !$("bot-edit-overlay").hidden) { closeBotEdit(); }
    });
    $("bot-edit-sync").onclick = function () {
      var sel = $("bot-edit-target");
      var target = sel ? sel.value : "";
      if (!target || !botEditMemberId) { return; }
      var btn = $("bot-edit-sync");
      btn.disabled = true;
      enqueueAction("bot_timeline_align", {
        source_member_id: target,
        target_member_id: botEditMemberId
      }).then(async function (result) {
        if (result && result.ok) {
          closeBotEdit();
          closeRoleDetail();
          showInfo("已对齐剧情时间线");
          // ★ 2026-12-15：对齐后立刻重算「俩Bot剧情时间一致性」缓存 ——
          //   漏掉这一步时同步成功右侧窗口仍锁着，要 F5 或切走聊天窗再切回来才解开（用户实测）。
          //   顺序与时间锁切换保持一致：先一致性，再重拉时间线。
          await refreshPrivateTimeConsistency();
          // ★ 2026-12-05：必须等重拉完成再返回 —— 对齐会扫掉一批幕，
          //   不重拉的话聊天窗口里本应置灰的幕还是原样（用户实测要手动刷新）。
          await refreshPrivatePeersForTimeline();
          return;
        }
        $("bot-edit-detail").textContent = (result && result.error) || "同步失败";
        $("bot-edit-detail").hidden = false;
        updateBotEditSync();
        return null;
      }).catch(function (error) {
        $("bot-edit-detail").textContent = "同步失败：" + (error && error.message ? error.message : error);
        $("bot-edit-detail").hidden = false;
        updateBotEditSync();
      });
    };
  }

  /* ── 角色弹窗（2026-12-08）：私聊「麦麦Bot」行双击头像+名字块打开 ──
     两个标签页直接复用旧「编辑」「重置数据」弹窗的内容节点与加载函数。 */
  var roleDetailMemberId = "";
  var roleDetailDisplayName = "";

  // 2026-12-15：重置面板入群禁用（口径只按「当前是否在群」peerInGroup，
  //   不含「回复中」—— 用户拍板与同步面板区分）。
  function isCleanupLocked() {
    return !!roleDetailMemberId && peerInGroup(roleDetailMemberId);
  }
  function updateCleanupLock() {
    var inGroup = isCleanupLocked();
    var pane = $("role-detail-reset-pane");
    if (pane) { pane.classList.toggle("is-locked", inGroup); }
    var hint = $("cleanup-lock-hint");
    if (hint) { hint.hidden = !inGroup; }
    var ok = $("cleanup-ok");
    if (ok) {
      ok.dataset.resetLocked = inGroup ? "1" : "0";
      // 2026-12-15：入群不再留一个灰掉的「开始重置」——直接隐藏；
      // 退群且预检已给出可执行动作时才恢复显示（沿用 showCleanup 的 onOk 口径）。
      ok.hidden = inGroup || !cleanupAction;
      ok.disabled = inGroup;
    }
  }

  // 2026-12-29：详情弹窗标签翻页器 —— 每页最多 3 个标签，左右箭头翻页。
  // 顺序：身份与人格 / 人物造型 / 同步剧情时间 | 主动私聊 / 重置插件数据。
  // 用 data-page-hidden 而不是 t.hidden：t.hidden 仍只表示「该角色有没有这个标签」，
  // 两者分开，切页不会污染角色可见性判断。
  var ROLE_DETAIL_TABS_PER_PAGE = 3;
  var roleDetailTabPage = 0;

  function roleDetailVisibleTabs() {
    var tabs = $("role-detail-tabs");
    if (!tabs) { return []; }
    return Array.prototype.filter.call(
      tabs.querySelectorAll(".viewtab"), function (t) { return !t.hidden; });
  }

  function roleDetailPageCount() {
    return Math.max(1, Math.ceil(roleDetailVisibleTabs().length / ROLE_DETAIL_TABS_PER_PAGE));
  }

  function renderRoleDetailTabPager() {
    var all = roleDetailVisibleTabs();
    var pages = Math.max(1, Math.ceil(all.length / ROLE_DETAIL_TABS_PER_PAGE));
    if (roleDetailTabPage >= pages) { roleDetailTabPage = pages - 1; }
    if (roleDetailTabPage < 0) { roleDetailTabPage = 0; }
    all.forEach(function (t, i) {
      if (Math.floor(i / ROLE_DETAIL_TABS_PER_PAGE) === roleDetailTabPage) {
        t.removeAttribute("data-page-hidden");
      } else {
        t.setAttribute("data-page-hidden", "1");
      }
    });
    var prev = $("role-detail-page-prev");
    var next = $("role-detail-page-next");
    if (prev) { prev.disabled = roleDetailTabPage <= 0; }
    if (next) { next.disabled = roleDetailTabPage >= pages - 1; }
  }

  function stepRoleDetailTabPage(delta) {
    var target = Math.max(0, Math.min(roleDetailPageCount() - 1, roleDetailTabPage + delta));
    if (target === roleDetailTabPage) { return; }
    roleDetailTabPage = target;
    var first = roleDetailVisibleTabs()[roleDetailTabPage * ROLE_DETAIL_TABS_PER_PAGE];
    if (!first) { renderRoleDetailTabPager(); return; }
    var which = showRoleDetailTab(first.getAttribute("data-tab"));
    loadRoleDetailTab(which);
  }

  function updateRoleDetailTabIndicator(which) {
    var tabs = $("role-detail-tabs");
    if (!tabs) { return; }
    // 只数当前页、且没被隐藏的标签：傀儡 Bot 藏了「主动私聊」，非 Bot 行藏了「人物造型」，
    // 翻页器还会把非当前页的标签标 data-page-hidden。
    var visible = Array.prototype.filter.call(
      tabs.querySelectorAll(".viewtab"), function (t) {
        return !t.hidden && !t.hasAttribute("data-page-hidden");
      });
    var index = 0;
    visible.forEach(function (t, i) {
      if (t.getAttribute("data-tab") === which) { index = i; }
    });
    tabs.style.setProperty("--tab-count", String(Math.max(1, visible.length)));
    tabs.style.setProperty("--tab-index", String(index));
  }

  // 首个可见标签（用于目标标签不可见时的兜底；默认打开落点见 openRoleDetail）。
  function firstVisibleRoleDetailTab() {
    var first = roleDetailVisibleTabs()[0];
    return first ? (first.getAttribute("data-tab") || "sync") : "sync";
  }

  function showRoleDetailTab(which) {
    var tabs = $("role-detail-tabs");
    var proactiveTab = tabs && tabs.querySelector('.viewtab[data-tab="proactive"]');
    var appearanceTab = tabs && tabs.querySelector('.viewtab[data-tab="appearance"]');
    var basicTab = tabs && tabs.querySelector('.viewtab[data-tab="basic"]');
    var identityTab = tabs && tabs.querySelector('.viewtab[data-tab="identity"]');
    which = which || firstVisibleRoleDetailTab();
    // 目标不可见时退回首个可见标签（傀儡藏主动私聊 / Bot 藏基本信息 / 各类隐藏）。
    if (which === "proactive" && (!proactiveTab || proactiveTab.hidden)) { which = firstVisibleRoleDetailTab(); }
    if (which === "appearance" && (!appearanceTab || appearanceTab.hidden)) { which = firstVisibleRoleDetailTab(); }
    if (which === "basic" && (!basicTab || basicTab.hidden)) { which = firstVisibleRoleDetailTab(); }
    if (which === "identity" && (!identityTab || identityTab.hidden)) { which = firstVisibleRoleDetailTab(); }
    // 定位到 which 所在页，刷新翻页器后再算绿色高亮位置
    var allVisible = roleDetailVisibleTabs();
    allVisible.forEach(function (t, i) {
      if (t.getAttribute("data-tab") === which) {
        roleDetailTabPage = Math.floor(i / ROLE_DETAIL_TABS_PER_PAGE);
      }
    });
    renderRoleDetailTabPager();
    $("role-detail-sync-pane").hidden = which !== "sync";
    $("role-detail-reset-pane").hidden = which !== "reset";
    $("role-detail-proactive-pane").hidden = which !== "proactive";
    $("role-detail-appearance-pane").hidden = which !== "appearance";
    $("role-detail-basic-pane").hidden = which !== "basic";
    $("role-detail-identity-pane").hidden = which !== "identity";
    // 2026-12-29：身份与人格页五个文本框自适应高度（面板刚显示时才能量到真实高度）
    if (which === "identity" && typeof autoGrowIdentityTextareas === "function") { autoGrowIdentityTextareas(); }
    // 2026-12-29：人物造型页三个文本框同样自适应高度
    if (which === "appearance" && typeof autoGrowAppearanceTextareas === "function") { autoGrowAppearanceTextareas(); }
    Array.prototype.forEach.call($("role-detail-tabs").querySelectorAll(".viewtab"), function (t) {
      t.classList.toggle("is-active", t.getAttribute("data-tab") === which);
    });
    updateRoleDetailTabIndicator(which);
    if (which === "reset") { updateCleanupLock(); }
    return which;  // 2026-12-21：返回归一化后的实际标签，供 openRoleDetail 驱动数据加载
  }

  function loadRoleDetailTab(which) {
    if (!roleDetailMemberId) { return; }
    if (which === "reset") { startCleanup(roleDetailMemberId, roleDetailDisplayName); }
    else if (which === "proactive") {
      proactiveViewIndex = 0;   // 每次切进这个标签都从第一对开始，只显示一栏
      loadProactiveDraft();     // 第三个标签：麦麦找你表单
    }
    else if (which === "appearance") { loadAppearance(); }
    else if (which === "basic") { loadBasicInfo(); }
    else if (which === "identity") { loadIdentity(); }
    else { openBotEdit(roleDetailMemberId, roleDetailDisplayName); }
  }

  function closeRoleDetail() {
    if (!$("role-detail-reset-pane").hidden) { closeCleanup(); }
    // 人物造型：还有没落盘的改动（防抖中）就立刻存掉，别丢
    if (appearanceSaveTimer) {
      clearTimeout(appearanceSaveTimer);
      appearanceSaveTimer = null;
      saveAppearance();
    }
    // 身份与人格：同样把防抖中的人格改动立刻存掉
    if (identitySaveTimer) {
      clearTimeout(identitySaveTimer);
      identitySaveTimer = null;
      saveIdentity();
    }
    roleDetailMemberId = "";
    roleDetailDisplayName = "";
    roleDetailTabPage = 0;
    setAppearanceStatus("", false);
    var overlay = $("role-detail-overlay");
    if (overlay) { overlay.hidden = true; }
  }

  function openRoleDetail(memberId, displayName, botName, which) {
    var overlay = $("role-detail-overlay");
    if (!overlay) { return; }
    // ★ 2026-12-16：恢复「主动私聊」标签，但只给正常 Bot；傀儡 Bot 仍隐藏。
    //   之前 12-12 的改动把整页删掉了，连带正常 Bot 也一起没了。
    var member = memberById(memberId) || {};
    var isPuppet = !!member.puppet;
    // 2026-12-21：造型是角色属性（Bot / 傀儡Bot / 纯我的角色通用），appearance 页对所有角色显示。
    var isBot = !!(member.bot_id || member.kind === "bot" || botName);
    // 纯我的角色：没有 bot_id、不是 bot 类型 ⇒ 详情弹窗只有「人物造型 + 基本信息」两页。
    var isPureRole = !isBot;
    var tabs = $("role-detail-tabs");
    if (tabs) {
      tabs.classList.toggle("is-puppet", isPuppet);
      var setTab = function (name, hidden) {
        var t = tabs.querySelector('.viewtab[data-tab="' + name + '"]');
        if (t) { t.hidden = hidden; }
      };
      setTab("appearance", false);              // 所有角色都有造型页
      setTab("basic", !isPureRole);             // 基本信息只给纯我的角色
      setTab("sync", isPureRole);               // 以下三页纯我的角色都没有
      setTab("reset", isPureRole);
      setTab("proactive", isPuppet || isPureRole);
      setTab("identity", isPureRole);       // 2026-12-29：身份与人格只给 Bot（正常 / 傀儡）；我的角色没有宿主 Bot 人格
    }
    // 身份与人格排在第一位，默认落点仍保持「人物造型」
    if (!which) { which = "appearance"; }
    if (isPuppet && which === "proactive") { which = "appearance"; }
    if (isPureRole && (which === "sync" || which === "reset" || which === "proactive")) {
      which = "appearance";
    }
    roleDetailMemberId = memberId || "";
    roleDetailDisplayName = displayName || "Bot";
    // 人设名（前端展示名）在上，Bot 本名（宿主侧 bot_name）在下
    $("role-detail-name").textContent = roleDetailDisplayName;
    $("role-detail-botname").textContent = botName || "";
    // 2026-12-21：用 showRoleDetailTab 归一化后的实际标签驱动数据加载。
    // 原来这里直接传原始 which（默认 undefined）→ loadRoleDetailTab 走 else → openBotEdit
    // 里面写死 showRoleDetailTab("sync")，把刚选好的第一个标签强行切回同步时间。
    var activeTab = showRoleDetailTab(which);
    overlay.hidden = false;
    loadRoleDetailTab(activeTab);
  }


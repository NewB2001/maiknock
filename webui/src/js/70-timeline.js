  /* ── 时间线 ───────────────────────────────────────────── */


  /* ── 段（segment）的基础操作 ──────────────────────────────
     一段 = 我方一次提交的多条台词 + 紧随其后的一轮 Bot 回复。
     时间线就是「一串段」，月光宝盒的截断就是在这串段上做。 */

  // 周期轮询（1s/8s）拉到的数据若和页面里已渲染的一样，就跳过重绘。
  // 否则每轮重建 <audio>，正在播的语音会被打断、进度归零
  // （2026-12-01 修的三个语音 bug 的共同根因）。
  function timelinesEqual(a, b) {
    if (a === b) { return true; }
    if (!a || !b || a.length !== b.length) { return false; }
    // 2026-12-24 P2-4：先比引用（合并后未变化的幕节点是同一对象），只对
    // 被替换的边界幕/变更幕做字符串比较，避免每 8 秒整段 stringify。
    for (var i = 0; i < a.length; i += 1) {
      var sa = a[i];
      var sb = b[i];
      if (sa === sb) { continue; }
      if (sa == null || sb == null) { return false; }
      if (sa.seq !== sb.seq) { return false; }
      if (JSON.stringify(sa) !== JSON.stringify(sb)) { return false; }
    }
    return true;
  }

  // ── 2026-12-24：时间线游标分页（经典 REST 三层分离）──────────────────
  // 后端 shell_timeline 默认只回最近 TIMELINE_PAGE_SIZE 幕 + has_more；
  // 向上滚动用 before_seq=已加载最小 seq 逐页补更早的幕；轮询只合并最新页，
  // **不丢弃已加载的更早页**。私聊历史复用同一查询（room_id = thread_id）。
  var TIMELINE_PAGE_SIZE = 20;
  // 2026-12-24 P2-4：会话时间线缓存按最近使用保留有限份数，切走很久的会话释放内存。
  var TIMELINE_CACHE_LIMIT = 12;
  var timelineCacheTouched = { room: {}, peer: {} };
  function touchTimelineCache(kind, key) {
    key = String(key || "");
    if (!key) { return; }
    timelineCacheTouched[kind][key] = Date.now();
    var map = kind === "room" ? (state.timeline || {}) : (state.privateTimeline || {});
    var keys = Object.keys(map);
    if (keys.length <= TIMELINE_CACHE_LIMIT) { return; }
    keys.sort(function (a, b) {
      return (timelineCacheTouched[kind][a] || 0) - (timelineCacheTouched[kind][b] || 0);
    });
    var keepCurrent = kind === "room"
      ? String(state.currentRoomId || "")
      : privatePairKey(state.currentPeerId, state.privateSpeaker);
    var drop = keys.length - TIMELINE_CACHE_LIMIT;
    for (var i = 0; i < keys.length && drop > 0; i += 1) {
      var k = keys[i];
      if (k === keepCurrent) { continue; }
      delete map[k];
      delete timelineCacheTouched[kind][k];
      if (kind === "room") { delete state.timelinePaging["room:" + k]; }
      else { delete state.privateTimelinePaging[k]; }
      drop -= 1;
    }
  }

  function clearPrivateTimelineCache() {
    state.privateTimeline = {};
    state.privateTimelinePaging = {};
  }

  function timelinePagingFor(map, key) {
    if (!map[key]) {
      map[key] = { hasMore: false, loadingMore: false, initialized: false };
    }
    return map[key];
  }

  function timelineQueryArgs(roomId, beforeSeq, sinceSeq) {
    var args = { room_id: roomId, limit: TIMELINE_PAGE_SIZE };
    if (beforeSeq) { args.before_seq = Number(beforeSeq) || 0; }
    if (sinceSeq) { args.since_seq = Number(sinceSeq) || 0; }
    return args;
  }

  function mergeTimelineSegments(existing, incoming) {
    var byKey = {};
    var order = 0;
    function keyOf(seg, fallback) {
      if (seg && seg.seq !== undefined && seg.seq !== null && seg.seq !== "") {
        return "s:" + String(seg.seq);
      }
      if (seg && seg.segment_id) { return "id:" + String(seg.segment_id); }
      return "i:" + String(fallback);
    }
    (existing || []).forEach(function (seg, i) {
      if (!seg) { return; }
      byKey[keyOf(seg, "e" + i)] = seg;
    });
    (incoming || []).forEach(function (seg, i) {
      if (!seg) { return; }
      byKey[keyOf(seg, "n" + i)] = cloneSegment(seg);
    });
    var out = Object.keys(byKey).map(function (k) {
      var item = { seg: byKey[k], ord: order };
      order += 1;
      return item;
    }).sort(function (a, b) {
      var sa = Number(a.seg && a.seg.seq);
      var sb = Number(b.seg && b.seg.seq);
      if (isFinite(sa) && isFinite(sb) && sa !== sb) { return sa - sb; }
      return a.ord - b.ord;
    }).map(function (item) { return item.seg; });
    return out;
  }

  function earliestTimelineSeq(segments) {
    var min = 0;
    (segments || []).forEach(function (seg) {
      var n = Number(seg && seg.seq);
      if (!isFinite(n) || n <= 0) { return; }
      if (!min || n < min) { min = n; }
    });
    return min;
  }

  function latestTimelineSeq(segments) {
    var max = 0;
    (segments || []).forEach(function (seg) {
      var n = Number(seg && seg.seq);
      if (!isFinite(n) || n <= 0) { return; }
      if (n > max) { max = n; }
    });
    return max;
  }

  function privateThreadIdOf(peerId, myRoleId) {
    var thread = findPrivateThread(peerId, myRoleId);
    if (thread && thread.thread_id) { return String(thread.thread_id); }
    return "private_" + String(peerId || "") + "_" + String(myRoleId || "");
  }

  // noRender：切对象时用 —— 线程拉完由 switchPeer 统一渲染一次，避免二次重绘
  async function loadPrivateThreads(force, noRender) {
    // 拉私聊线程列表（纯元数据）+ 当前对的时间线；失败时不影响群聊
    try {
      var data = await enqueueQuery("private_threads");
      var fresh = (data && data.private_threads) || [];
      state.privateThreadsLoaded = true;
      var metaOnly = state.privateThreadsMetaOnly;
      if (fresh.length) {
        metaOnly = fresh.every(function (t) {
          return !Object.prototype.hasOwnProperty.call(t || {}, "segments");
        });
        state.privateThreadsMetaOnly = metaOnly;
      }
      // ⚠️ 数据没变就别重绘（2026-12-01）：重绘会重建正在播的 <audio>，
      //    把私聊语音进度打断、归零。
      //    ★ 2026-12-05：force=true 时**必须重绘** —— 「编辑·剧情时间线对齐」
      //    刚扫掉一批幕，旧缓存必须作废，不能被 timelinesEqual 早退挡住。
      //    ★ 2026-12-16：iframe 重建后恢复出来的在途对，线程懒加载到达时
      //    若被 timelinesEqual 早退挡住，等待条/禁用态就没人重算 ⇒ 早退。
      var changed = force || !timelinesEqual(state.privateThreads, fresh)
        || restoredInflightStillRunning();
      if (changed) {
        // 旧后端/探针仍把 segments 内联在线程里 ⇒ 清缓存让它从 thread.segments 重建；
        // 新后端是纯元数据，**不清 timeline 缓存**（避免丢已挂载的历史页/闪空）。
        if (!metaOnly) { clearPrivateTimelineCache(); }
        state.privateThreads = fresh;
        // 2026-12-12：按「对方 × 我的角色」逐对同步未读（旧口径按 peer 去重，会把
        //   别的线程里的新回复算到当前正看着的那一对头上）
        fresh.forEach(function (thread) {
          if (!thread.peer_member_id) { return; }
          syncUnreadPeer(thread.peer_member_id, thread.my_member_id);
        });
        // 首屏 bootstrap 时 private_threads 是懒加载空表，那次 firstManagedPeer 拿不到数据
        // 会回退到名单第一个。线程到达后补一次「当前角色最近聊过、且仍在麦麦Bot名单里的 Bot」。
        // ★ 2026-12-12：这里原本用 latestPeerFor，线程一到就把已变傀儡的伊伊抢回来
        //   （首屏明明选了雏田、一秒后又跳回自己跟自己的窗口）——改用 firstManagedPeer 排除。
        // 只在尚未自动选成功过时补，且用户手动切过 peer 就不再抢（state.peerPickedByUser）。
        // ★ 2026-12-16：有从账本恢复出来的在途对时也不要抢 —— 它才是用户
        //   离开页面前真正看着、而且还在等的那一对。
        if (!state.peerPickedByUser && !restoredInflightStillRunning()) {
          var firstRecent = firstManagedPeer(state.privateSpeaker);
          if (firstRecent) { state.currentPeerId = firstRecent; }
        }
      }
      var timelineChanged = false;
      if (metaOnly && state.currentPeerId && state.privateSpeaker) {
        // 即使线程元数据没变也要刷新当前对的时间线：回复常追加进已存在的幕里
        //（segment 的 created_at/seg_count 不变，只有 message 变了）。
        var tl = await loadPrivateTimeline(
          state.currentPeerId, state.privateSpeaker, force, true
        );
        timelineChanged = !!(tl && tl.changed);
      }
      var needRender = !!(changed || force || timelineChanged);
      if (!noRender && needRender) {
        renderPrivatePeers(); renderPrivate();
        // 恢复轮等待期间，线程列表每次到达都要把顶部等待条和发送按钮状态
        // 重新算一次；否则 firstManagedPeer/重绘会把它冲掉，用户就看到「等待中」消失。
        if (restoredInflightStillRunning()) {
          syncStopPrivateTurnButton();
          renderPrivateTurnState();
          updateSubmitButtons();
        }
      }
      // 2026-12-24 P1-3：把「是否有变化 / 是否已渲染」回给后台刷新，
      // 没变化时不再无条件重建整窗 DOM。
      return { changed: needRender, rendered: !noRender && needRender };
    } catch (error) {
      /* 拉不到就先用已有的 */
      // 2026-12-24：失败也要收口「加载中…」，避免空态一直转圈
      state.privateThreadsLoaded = true;
      return { changed: false, rendered: false };
    }
  }

  // 拉一对私聊的时间线（新后端：room_id = thread_id）；返回 {segments, changed}
  // noRender：调用方稍后统一渲染；beforeSeq：向上加载更早一页
  async function loadPrivateTimeline(peerId, myRoleId, force, noRender, beforeSeq) {
    if (!peerId || !myRoleId) { return { segments: [], changed: false }; }
    var key = privatePairKey(peerId, myRoleId);
    var roomId = privateThreadIdOf(peerId, myRoleId);
    var paging = timelinePagingFor(state.privateTimelinePaging, key);
    var older = !!beforeSeq;
    if (older && paging.loadingMore) { return { segments: state.privateTimeline[key] || [], changed: false }; }
    if (older) { paging.loadingMore = true; }
    try {
      var old = state.privateTimeline[key] || [];
      var wasInitialized = paging.initialized;
      var latestSeq = latestTimelineSeq(old);
      var useDelta = !force && !older && wasInitialized && latestSeq > 0;
      var data = await enqueueQuery(
        "timeline", timelineQueryArgs(roomId, beforeSeq, useDelta ? latestSeq : 0)
      );
      var isDelta = !!(useDelta && data && data.delta);
      var resetToLatest = false;
      if (isDelta && data.delta_has_more) {
        // 增量超过 30 幕：退回最新一页整体替换，避免中间出现未加载的空洞
        var full = await enqueueQuery("timeline", timelineQueryArgs(roomId, 0, 0));
        if (full && full.segments) { data = full; isDelta = false; resetToLatest = true; }
      }
      var incoming = (data && data.segments) || [];
      old = state.privateTimeline[key] || [];
      var firstPage = force || !wasInitialized || resetToLatest;
      var merged;
      if (older) { merged = mergeTimelineSegments(old, incoming); }
      else if (firstPage) { merged = incoming.map(cloneSegment); }
      else { merged = mergeTimelineSegments(old, incoming); }
      if (firstPage || older) { paging.hasMore = !!(data && data.has_more); }
      paging.initialized = true;
      paging.loadError = false;
      var changed = force || older || resetToLatest || !timelinesEqual(old, merged);
      state.privateTimeline[key] = merged;
      touchTimelineCache("peer", key);
      syncUnreadPeer(peerId, myRoleId, older || !wasInitialized);
      var isCurrent = privatePairKey(state.currentPeerId, state.privateSpeaker) === key;
      if (isCurrent && !noRender && changed) { renderPrivate(); }
      return { segments: merged, changed: changed };
    } catch (error) {
      if (older || !(state.privateTimeline[key] || []).length) { paging.loadError = true; }
      return { segments: state.privateTimeline[key] || [], changed: false };
    } finally {
      if (older) { paging.loadingMore = false; }
    }
  }

  // noRender：切房间时用 —— 数据先加载完，由 switchRoom 统一渲染一次，避免二次重绘
  // beforeSeq：向上滚动加载更早一页
  async function loadRoomTimeline(roomId, force, noRender, beforeSeq) {
    // 拉某个房间的时间线；失败时保留旧内容，不打断界面
    var paging = timelinePagingFor(state.timelinePaging, "room:" + roomId);
    var older = !!beforeSeq;
    if (older && paging.loadingMore) { return null; }
    if (older) { paging.loadingMore = true; }
    try {
      var old = state.timeline[roomId] || [];
      var wasInitialized = paging.initialized;
      var latestSeq = latestTimelineSeq(old);
      var useDelta = !force && !older && wasInitialized && latestSeq > 0;
      var data = await enqueueQuery(
        "timeline", timelineQueryArgs(roomId, beforeSeq, useDelta ? latestSeq : 0)
      );
      var isDelta = !!(useDelta && data && data.delta);
      var resetToLatest = false;
      if (isDelta && data.delta_has_more) {
        // 增量超过 30 幕：退回最新一页整体替换，避免中间出现未加载的空洞
        var full = await enqueueQuery("timeline", timelineQueryArgs(roomId, 0, 0));
        if (full && full.segments) { data = full; isDelta = false; resetToLatest = true; }
      }
      var incoming = (data && data.segments) || [];
      old = state.timeline[roomId] || [];
      var firstPage = force || !wasInitialized || resetToLatest;
      var merged;
      if (older) { merged = mergeTimelineSegments(old, incoming); }
      else if (firstPage) { merged = incoming.map(cloneSegment); }
      else { merged = mergeTimelineSegments(old, incoming); }
      if (firstPage || older) { paging.hasMore = !!(data && data.has_more); }
      paging.initialized = true;
      paging.loadError = false;
      var changed = force || older || resetToLatest || !timelinesEqual(old, merged);
      state.timeline[roomId] = merged;
      touchTimelineCache("room", roomId);
      state.roomHasChat[roomId] = merged.length > 0;
      syncUnreadRoom(roomId, older);
      if (state.currentRoomId === roomId && !noRender && changed) { renderTimeline(); }
      return merged;
    } catch (error) {
      if (older || !(state.timeline[roomId] || []).length) { paging.loadError = true; }
      /* 拉不到就先用已有的，别把界面搞崩 */
      return null;
    } finally {
      if (older) { paging.loadingMore = false; }
    }
  }

  // 2026-12-24：向上滚到顶（≤80px）时用 before_seq 拉更早一页，并钉住视口锚点，
  // 让新增的更早内容垫在视口上方而不跳。群聊 / 私聊共用同一套逻辑。
  // force=true：顶部状态条点击「加载更早 / 重试」时允许不依赖滚动位置触发。
  var timelineOlderLoading = false;
  async function maybeLoadOlderTimeline(box, force) {
    if (!box || !box.clientHeight || timelineOlderLoading) { return; }
    if (!force && box.scrollTop > 80) { return; }
    var isPrivate = box.id === "private-timeline";
    var pairKey = "";
    var roomId = "";
    var paging = null;
    var segments = [];
    var beforeSeq = 0;
    if (isPrivate) {
      if (!state.currentPeerId || !state.privateSpeaker) { return; }
      pairKey = privatePairKey(state.currentPeerId, state.privateSpeaker);
      paging = (state.privateTimelinePaging || {})[pairKey];
      if (!paging || !paging.initialized || !paging.hasMore || paging.loadingMore) { return; }
      segments = state.privateTimeline[pairKey] || [];
      beforeSeq = earliestTimelineSeq(segments);
      if (!beforeSeq) { return; }
    } else {
      roomId = state.currentRoomId;
      if (!roomId) { return; }
      paging = (state.timelinePaging || {})["room:" + roomId];
      if (!paging || !paging.initialized || !paging.hasMore || paging.loadingMore) { return; }
      segments = state.timeline[roomId] || [];
      beforeSeq = earliestTimelineSeq(segments);
      if (!beforeSeq) { return; }
    }
    timelineOlderLoading = true;
    paging.loadError = false;
    syncTimelinePager(box);
    try {
      var loadingPromise;
      if (isPrivate) {
        loadingPromise = loadPrivateTimeline(
          state.currentPeerId, state.privateSpeaker, false, true, beforeSeq
        );
      } else {
        loadingPromise = loadRoomTimeline(roomId, false, true, beforeSeq);
      }
      // 同步 start 后 load* 已把 loadingMore 置 true，立刻刷新状态条
      syncTimelinePager(box);
      await loadingPromise;
      // 加载期间换了会话/对象 ⇒ 不重绘、不动滚动
      if (isPrivate) {
        if (privatePairKey(state.currentPeerId, state.privateSpeaker) !== pairKey) { return; }
      } else if (state.currentRoomId !== roomId) {
        return;
      }
      var prevCount = segments.length;
      var nowSegments = isPrivate
        ? (state.privateTimeline[pairKey] || [])
        : (state.timeline[roomId] || []);
      if (nowSegments.length <= prevCount) { return; }   // 没拿到更早的幕（失败/空页）
      var prevHeight = box.scrollHeight;
      var prevTop = box.scrollTop;
      var st = boxScrollState(box);
      st.stick = false;
      st.valid = true;
      st.top = prevTop;
      if (isPrivate) { renderPrivate(); } else { renderTimeline(); }
      var delta = box.scrollHeight - prevHeight;
      var targetTop = prevTop + Math.max(0, delta);
      if (box.clientHeight) { box.scrollTop = targetTop; }
      st.top = targetTop;
      st.valid = true;
      st.stick = !userScrollingBack(box);
      syncBottomFloat(box);
      refreshUnreadBadges();
    } catch (error) {
      /* 加载更早的幕失败：保留现状，由状态条给出重试入口 */
      paging.loadError = true;
    } finally {
      timelineOlderLoading = false;
      syncTimelinePager(box);
    }
  }

  function segmentsOf(scope) {
    if (scope === "private") {
      // 2026-12-06：按「对方 × 我的角色」这一对定位（与轮次状态同一套 key）
      return privateSegmentsOf(state.currentPeerId, state.privateSpeaker);
    }
    if (!state.timeline[state.currentRoomId]) {
      state.timeline[state.currentRoomId] = [];
    }
    return state.timeline[state.currentRoomId];
  }

  function cloneSegment(segment) {
    return {
      segment_id: segment.segment_id || "",
      seq: segment.seq,
      kind: segment.kind || "normal",
      voided: !!segment.voided,
      // 分隔符的日期后缀要用（2026-12-01）：漏了它，私聊线程的「第 N 幕」
      // 就只剩幕号（后端 list_timeline 每条段都带 created_at）。
      created_at: segment.created_at || "",
      skip: segment.skip || null,
      // 每幕冻结的剧情偏移（2026-12-04）：后端 list_timeline 带出；
      // null/undefined = 老数据没存 ⇒ 前端退回现算。
      story_offset_sec: (typeof segment.story_offset_sec === "number") ? segment.story_offset_sec : null,
      messages: (segment.messages || []).map(function (message) { return Object.assign({}, message); })
    };
  }

  function nextSeq(segments) {
    var max = 0;
    segments.forEach(function (segment) { if (segment.seq > max) { max = segment.seq; } });
    return max + 1;
  }

  // 新内容插到「舞台位置」= 最后一个未作废段之后。
  // 没截断过时它就是末尾（= 追加）；截断过时它就是「从这里继续」的那个位置。
  function insertSegment(segments, segment) {
    var at = 0;
    for (var i = 0; i < segments.length; i += 1) {
      if (!segments[i].voided) { at = i + 1; }
    }
    segments.splice(at, 0, segment);
    return segment;
  }

  /* ── 月光宝盒：回到过去（按段截断）────────────────────── */

  function openTruncateConfirm(scope, index) {
    // 2026-12-04：再点同一个「回到此处」按钮 = 收起气泡（跟点窗口外同款开关语义）
    var cur = state.truncateTarget;
    if (cur && cur.scope === scope && cur.index === index) {
      cancelTruncate();
      return;
    }
    var segments = segmentsOf(scope);
    var seg = segments[index];
    var target = {
      scope: scope,
      index: index,
      seq: seg ? seg.seq : null,
      preview: null
    };
    state.truncateTarget = target;
    // 保持滚动位置：点「回到此处」不该把聊天窗口拽到最底端
    renderScope(scope, true);
    fetchTruncatePreview(scope, target);
  }

  // ★ 2026-12-11 A：操作级 in-flight 去重（防「卡一下点了两次」⇒ 消息发两遍 / Bot 两次等待中）。
  //   同一个入口在上一条 async 链跑完前再点 ⇒ 直接忽略。key 按「入口 + scope + 目标幕」，
  //   不同房间/不同幕互不误伤。锁一直持有到整条链 settle（含 Bot 接话轮询）才释放。
  //   ⚠️ 只包在**按钮事件层**：replayTruncate 内部会调 confirmTruncate，
  //      两者若共一把锁会自己锁死自己 ⇒ 用不同 key 前缀（replay: / truncate:）。
  //   ⚠️ onAccepted 在「真正拿到锁」瞬间回调（B：点下即关窗），重复点不会误关。
  var _actionOnceLocks = Object.create(null);
  function runActionOnce(key, fn, onAccepted) {
    if (_actionOnceLocks[key]) { return; }
    _actionOnceLocks[key] = true;
    try {
      if (typeof onAccepted === "function") { onAccepted(); }
      var r = fn();
      // fn 为 async ⇒ 返回 Promise；等它 settle 才解锁（Bot 轮询全程都在锁内）
      if (r && typeof r.then === "function") {
        return r.then(
          function (v) { delete _actionOnceLocks[key]; return v; },
          function (e) { delete _actionOnceLocks[key]; throw e; }
        );
      }
      delete _actionOnceLocks[key];
      return r;
    } catch (e) {
      delete _actionOnceLocks[key];
      throw e;
    }
  }

  var truncateBubbleFading = false;
  // 2026-12-24：确认气泡平滑展开（高度 + 透明度同步过渡，下方消息柔和推移）
  function animateBubbleIn(card) {
    if (!card) { return; }
    var h = card.getBoundingClientRect().height;
    card.style.transition = "none";   // 先固化起点，避免已有 CSS transition 提前吃掉淡入
    card.style.overflow = "hidden";
    card.style.height = "0px";
    card.style.paddingTop = "0px";
    card.style.paddingBottom = "0px";
    card.style.marginTop = "0px";
    card.style.marginBottom = "0px";
    card.style.opacity = "0";
    void card.offsetHeight;   // 强制提交起点
    card.style.transition = "height .26s ease, opacity .24s ease, padding .26s ease, margin .26s ease";
    card.style.height = h + "px";
    card.style.paddingTop = "";
    card.style.paddingBottom = "";
    card.style.marginTop = "";
    card.style.marginBottom = "";
    card.style.opacity = "1";
    setTimeout(function () {
      if (!card.isConnected) { return; }
      card.style.height = "";
      card.style.overflow = "";
      card.style.transition = "";
      card.style.opacity = "";
    }, 300);
  }
  // 2026-12-24：确认气泡平滑收起（150ms），供「再点回到此处」「点窗外」「抹除/重放」共用
  function fadeOutTruncateBubble(after) {
    var card = document.querySelector(".truncate-confirm");
    if (!card || truncateBubbleFading) { if (after) { after(); } return; }
    truncateBubbleFading = true;
    var h = card.getBoundingClientRect().height;
    card.style.transition = "none";
    card.style.overflow = "hidden";
    card.style.height = h + "px";
    void card.offsetHeight;   // 强制提交起点
    card.style.transition = "height .15s ease, opacity .15s ease, padding .15s ease, margin .15s ease";
    card.style.height = "0px";
    card.style.paddingTop = "0px";
    card.style.paddingBottom = "0px";
    card.style.marginTop = "0px";
    card.style.marginBottom = "0px";
    card.style.opacity = "0";
    setTimeout(function () {
      truncateBubbleFading = false;
      if (after) { after(); }
    }, 150);
  }
  function cancelTruncate() {
    var scope = state.truncateTarget ? state.truncateTarget.scope : "group";
    if (truncateBubbleFading) { return; }
    fadeOutTruncateBubble(function () {
      state.truncateTarget = null;
      renderScope(scope, true);
    });
  }

  // 确认气泡里的文案（2026-12-04 重写）：只数「正常幕」（置灰幕不参与），
  // 用**数量**说话而不是穷举幕号 —— 100 幕也没法在这儿一一列出来。
  // 单位统一用「幕」。绝不拼「第 a~b 段」这种会倒挂（3~2）的范围。
  function formatTruncateSummaryText(keep, voidCount, count) {
    if (keep === 0) {
      // 从第一个正常幕开始 ⇒ 全部作废（不列幕号）
      return "将作废全部（共 " + voidCount + " 幕，" + count + " 条消息）";
    }
    if (voidCount === 1) {
      // 只作废当前这一幕 ⇒ 说清保留几幕 + 作废此幕
      return (keep === 1 ? "只保留第 1 幕" : "保留前 " + keep + " 幕")
        + "，作废此幕（共 " + count + " 条消息）";
    }
    // 保留前 K 幕，作废 V 幕（仍不列范围，避免倒挂）
    return "保留前 " + keep + " 幕，作废 " + voidCount + " 幕（共 " + count + " 条消息）";
  }

  function truncateSummary(scope, index) {
    var segments = segmentsOf(scope);
    if (!segments.length) { return { text: "这里还没有内容。", count: 0, first: 0, last: 0 }; }
    var target = segments[index];
    // 只统计正常幕；置灰幕已经废了，不该再算进「将作废」里
    var active = segments.filter(function (s) { return !s.voided; });
    var vi = active.indexOf(target);
    // 兜底：点到置灰幕时，从它往后找第一个正常幕作为起点
    if (vi < 0) {
      vi = active.length;
      for (var a = 0; a < active.length; a += 1) {
        if (segments.indexOf(active[a]) >= index) { vi = a; break; }
      }
    }
    var toVoid = active.slice(vi);
    var voidCount = toVoid.length;
    var keep = vi;                       // 前面保留的正常幕数
    var count = 0;                       // 将被作废的消息条数
    toVoid.forEach(function (s) { count += (s.messages || []).length; });
    var text = formatTruncateSummaryText(keep, voidCount, count);
    return {
      text: text, count: count, keep: keep, voidCount: voidCount,
      first: target.seq, last: active.length ? active[active.length - 1].seq : target.seq
    };
  }

  // 2026-12-24：分页后前端只加载了部分幕，气泡里的「将作废多少幕/消息」改以
  // 服务端只读统计为准；请求失败/旧后端时保留上面的本地 truncateSummary 兜底。
  async function fetchTruncatePreview(scope, target) {
    if (!target) { return; }
    var roomId = scope === "private"
      ? privateThreadIdOf(state.currentPeerId, state.privateSpeaker)
      : state.currentRoomId;
    var cutoff = Number(target.seq);
    if (!roomId || !isFinite(cutoff) || cutoff <= 0) { return; }
    try {
      var data = await enqueueQuery("truncate_preview", {
        room_id: roomId,
        cutoff_seq: cutoff
      });
      if (state.truncateTarget !== target) { return; }
      if (!data || !data.ok) { return; }
      target.preview = {
        cutoff: cutoff,
        keep: Number(data.keep) || 0,
        voidCount: Number(data.void_count) || 0,
        count: Number(data.message_count) || 0,
        first: data.first_seq,
        last: data.last_seq
      };
      if (target.scope === scope) { renderTruncateBubble(scope); }
    } catch (error) {
      /* 服务端不可用：保留本地统计兜底，不打断用户 */
    }
  }

  // ★ 2026-12-13：opts.story_landing = 落点口径 ——
  //   "prev"   = 落到**前一幕**的剧情时间（「抹除剧情」按钮用）
  //   "cutoff" = 落到**这一幕**的剧情时间（「剧情重放」用，老口径）
  //   不传     = 老口径（后端按老口径兜底）
  async function confirmTruncate(scope, index, opts) {
    var segments = segmentsOf(scope);
    var target = segments[index];
    var seq = target ? target.seq : 0;
    var snapRoomId = String(state.currentRoomId || "");
    var snapPeerId = String(state.currentPeerId || "");
    var snapMineId = String(state.privateSpeaker || "");
    var snapPair = privatePairKey(snapPeerId, snapMineId);
    var landing = (opts && opts.story_landing) ? String(opts.story_landing) : "";
    // ⚠️ **真模式**：必须真的写账本（软作废），否则刷新后作废就丢了。
    //    2026-12-03：群聊与私聊都在后端**同时**按这一幕的发言时间回退剧情时间线
    //    （时光机 back，静默：不发种子/不主动开口），Bot 从此当那之后是空白。
    //    假模式：只有前端内存，照旧本地作废即可（壳阶段一直这么演）。
    var isReal = true;
    var result = null;
    if (isReal && scope === "group" && snapRoomId) {
      try {
        var payloadG = { room_id: snapRoomId, cutoff_seq: seq };
        if (landing) { payloadG.story_landing = landing; }
        result = await enqueueAction("truncate_from", payloadG);
      } catch (error) {
        showError("「回到此处」失败：" + (error && error.message ? error.message : error));
        state.truncateTarget = null;
        renderScope(scope, true);
        return false;
      }
    } else if (isReal && scope === "private" && snapPeerId) {
      try {
        var payloadP = {
          peer_member_id: snapPeerId,
          my_member_id: snapMineId,
          cutoff_seq: seq
        };
        if (landing) { payloadP.story_landing = landing; }
        result = await enqueueAction("truncate_from_private", payloadP);
      } catch (error) {
        showError("「回到此处」失败：" + (error && error.message ? error.message : error));
        state.truncateTarget = null;
        renderScope(scope, true);
        return false;
      }
    }
    if (result !== null) {
      var failure = businessError(result);
      if (failure) {
        showError(failure);
        state.truncateTarget = null;
        renderScope(scope, true);
        return false;
      }
      // 静默回退的结果只留控制台，不弹窗、不进聊天流（真相不能让 Bot "说"出来）
      if (result && result.timeline) {
        console.info("[回到此处] 剧情时间线已回退：", result.timeline);
      }
      // 真删结果同样只留控制台：删了几条、回收单号多少，用户想还原时能查
      if (result && result.memory) {
        console.info("[回到此处] 记忆摘要删除结果：", result.memory);
      }
      state.truncateTarget = null;
      // 2026-12-24 修复：把目标会话已加载的段按 seq>=cutoff 本地置灰。
      // 分页增量刷新（since_seq=旧最新）只返回末尾段，若不本地置灰，
      // 中间被作废的幕仍显示正常，重放剧情的目标幕校验也会误判失败。
      var cachedSegs = scope === "group"
        ? (state.timeline[snapRoomId] || [])
        : (state.privateTimeline[snapPair] || []);
      for (var ti = 0; ti < cachedSegs.length; ti += 1) {
        if (Number(cachedSegs[ti].seq) >= Number(seq)) { cachedSegs[ti].voided = true; }
      }
      var stillSameConv = scope === "group"
        ? (String(state.currentRoomId || "") === snapRoomId)
        : (privatePairKey(state.currentPeerId, state.privateSpeaker) === snapPair);
      if (!stillSameConv) { return false; }   // 等待期间切了会话：不动新会话
      // ★ 2026-12-04：「回到此处」会静默 back 剧情时间 ⇒ 强制刷新偏移缓存，
      //    否则保留幕的时分/日期还按旧 offset 算（时间戳跳不回去）。
      await ensureStoryOffset(scope, true);
      // 作废段由后端置 voided，前端按 voided 灰显 ⇒ 从账本重新拉时间线
      if (scope === "group") { await loadRoomTimeline(snapRoomId); }
      else { await loadPrivateThreads(); }
    } else {
      for (var i = index; i < segments.length; i += 1) { segments[i].voided = true; }
      state.truncateTarget = null;
    }
    // ⚠️ 点「回到此处」= 用户主动重试入口 ⇒ 清掉对应窗口的异常/超时锁定
    //    （2026-11-28 用户拍板：剧情截断重来后，才允许继续发送新消息）。
    if (scope === "group") { state.turnLock = null; }
    else { currentPrivatePair().lock = null; }   // 2026-12-06：逐对存
    updateSubmitButtons();
    renderScope(scope, true);
    return true;
  }

  // ★ 2026-12-04「重放剧情」= 抹除剧情 + 我的角色/旁白重新发言。
  // 用途：想回到这一幕，但懒得把台词重新敲一遍。
  // 顺序：先照常抹除（真删记忆 + 静默回退时间线），成功后把作废段里
  //       「我的角色台词」和「旁白原文」挑出来，按原样重新投递一遍，
  //       Bot 会重新接话 ⇒ 等于原地重演这一幕。
  // ⚠️ 只重放「我的角色 + 旁白」——Bot 的旧台词不重发（否则 Bot 会复述自己）。
  //    旁白带的时间由 hi 语义处理，不再重复拨一遍时间线（抹除已经静默回退过了）。
  // ⚠️ 2026-12-05 范围修正：只重投**你点的那一幕**（不是那一幕起全部）。
  //    旧版从 index 一路收集到末尾 ⇒ 几十幕时页面当场卡死。
  // ⚠️ 2026-12-05 图片：我的角色发的图也在重投范围（旧版 /^（图\d+）$/ 直接跳过）。
  //    大图要先 resolveMedia 拼回完整 data URI，再 pushUpload 拿新 upload_id。
  // ⚠️ 2026-12-05 旁白带图：**先不开发**（时光机发送图片功能未做）。
  //    旁白段里的图片一律跳过，不重投；通道参数已在后端预留（见 api.py 的
  //    shell_submit_narrator/_private 的 images 参数），等时光机发图功能上线后再接。
  async function replayTruncate(scope, index) {
    // 2026-12-06：执行入口硬拦——不管按钮 disabled 有没有生效，全禁言时绝不重放
    if (scope === "group" && roomAllBotsMuted()) {
      showError("所有 Bot 都已禁言，无法重放剧情。");
      return;
    }
    var segments = segmentsOf(scope);
    var target = segments[index];
    var seq = target ? target.seq : 0;
    // 只收集**你点的那一幕**（单幕，不往后扫）——先按原顺序收，再抹除
    var replayItems = [];
    var seg = segments[index];
    (seg && seg.messages ? seg.messages : []).forEach(function (m) {
      var raw = String(m.content || "");
      var text = raw.trim();
      var isNarrator = m.kind === "narrator" || m.speaker_kind === "narrator";
      if (isNarrator) {
        // 旁白气泡带【yyyy/mm/dd hh:mm】显示前缀，回放只送原文（R6-18）
        var clean = text.replace(/^【[^】]*】\s*/, "").trim();
        // 旁白带图先不开发（时光机发图功能未做）⇒ 旁白的图片行直接跳过
        if (clean && !/^（图\d+）$/.test(text)) {
          replayItems.push({ role: "narrator", text: clean });
        }
        return;
      }
      var member = memberById(m.speaker_member_id);
      // Bot 的旧回复 / peer 广播不复述，只留「我的角色」台词。
      // 2026-12-15：按产生时的身份判（kind=line 才是我方/傀儡台词）；不能看
      //   成员现在的 puppet 标记，否则正常 Bot 的历史回复被转成傀儡后会误当我的台词复述。
      if (!(member && !messageOriginIsBot(m))) { return; }
      // 图片：纯图行（content 形如「（图N）」）也要重投 ⇒ 带上 emoji_data/ref
      var isImageLine = /^（图\d+）$/.test(text);
      var dataUri = String(m.emoji_data || "");
      var ref = String(m.emoji_ref || "");
      var chunks = m.emoji_chunks | 0;
      if (!text && !dataUri && !ref) { return; }   // 空消息跳过
      replayItems.push({
        role: "mine",
        member_id: member.member_id,
        speaker: member.display_name || m.speaker_name || "",
        text: isImageLine ? "" : text,
        // 图片本体（可能只有 ref，要 resolveMedia 拼回）
        imageUri: dataUri,
        imageRef: ref,
        imageChunks: chunks
      });
    });
    // ★ 2026-12-05 后端校验（前端这一层只是不让点，后端还会再校验一遍并抛异常）。
    //   这一幕既没有「旁白」也没有「我的角色」发言 ⇒ 说明是「麦麦找你」定时程序
    //   触发的，不是用户推进的。处置按模式分流：
    //   · 群聊 ⇒ 一律拒绝（群聊没有可复用的触发源）；
    //   · 私聊 ⇒ 不拒绝：先抹除记忆，再复用「麦麦找你」手动路径让她再开口。
    var hasReplayable = replayItems.length > 0;
    var isRealStage = true;
    if (!hasReplayable) {
      if (scope !== "private") {
        showError("这一幕里没有旁白，也没有你的角色发言 —— 群聊不能重放。");
        return;
      }
      if (isRealStage && state.currentPeerId) {
        // 后端再校验一遍：直接调接口也绕不过（口径同「进群上锁」的后端校验）
        var gr;
        try {
          gr = await enqueueAction("replay_guard_private", {
            peer_member_id: state.currentPeerId,
            my_member_id: state.privateSpeaker,
            cutoff_seq: seq
          });
        } catch (error) {
          showError("重放校验失败：" + (error && error.message ? error.message : error));
          return;
        }
        var gf = businessError(gr);
        if (gf) { showError(gf); return; }
        // 后端确认「只有 Bot 发言」⇒ 走麦麦找你分支
        if (gr && gr.only_bot_spoke === true) {
          // ① 先抹除记忆（这一步不能省！）
          //    ★ 2026-12-13：重放维持老口径 —— 回到**这一幕**的剧情时间。
          var truncatedP = await confirmTruncate(scope, index, { story_landing: "cutoff" });
          if (!truncatedP) { return; }
          var afterP = segmentsOf(scope);
          var targetAfterP = afterP.find(function (item) {
            return item && (String(item.segment_id || "") === String(target.segment_id || "")
              || Number(item.seq) === Number(seq));
          });
          if (!targetAfterP || !targetAfterP.voided) {
            showError("已执行截断，但找不到作废后的目标幕；为避免错重放，已停止。");
            return;
          }
          // ② 再复用「麦麦找你」手动路径（不设冷却、不受免打扰/每日上限限制）
          try {
            var pr = await enqueueAction("submit_narrator_private", {
              peer_member_id: state.currentPeerId,
              my_member_id: state.privateSpeaker,
              lines: [], number: 0, unit: "", anchor_ts: 0, direction: "forward",
              trigger_proactive: true
            });
            var pf = businessError(pr);
            if (pf) { showError("让麦麦重新开口失败：" + pf); return; }
            if (pr && pr.stage === "real") {
              await loadPrivateThreads();
              var thP = currentThread();
              if (thP) { await pollPrivateReal(thP, pr); }
            }
          } catch (error) {
            showError("让麦麦重新开口失败：" + (error && error.message ? error.message : error));
          }
          return;
        }
      }
      showError("这一幕没有可重放的台词或旁白。");
      return;
    }

    // ① 抹除剧情：复用同一个函数（含真删记忆、静默回退、清锁、重绘）
    //    ★ 2026-12-13：重放维持老口径 —— 回到**这一幕**的剧情时间（不跟抹除混）。
    var truncated = await confirmTruncate(scope, index, { story_landing: "cutoff" });
    if (!truncated) { return; }
    var after = segmentsOf(scope);
    var targetAfter = after.find(function (item) {
      return item && (String(item.segment_id || "") === String(target.segment_id || "")
        || Number(item.seq) === Number(seq));
    });
    if (!targetAfter || !targetAfter.voided) {
      showError("已执行截断，但找不到作废后的目标幕；为避免错重放，已停止。");
      return;
    }

    // ★ 2026-12-07 用户拍板：「重放剧情」= 原班人马，**不看**面板上勾了谁。
    //   所以重放一旦真的开始（抹除已成功），就把「接话顺序」多选框**全部清空**，
    //   回到「不勾选=随机接话」的默认状态 —— 面板不再留着上一轮的勾选，
    //   免得你以为重放也按那个名单来。
    //   ⚠️ 实测 2026-12-07 09:56：面板勾着小樱，点「重放剧情」后雏田也开口了
    //      （重放这条路的投递固定是「一个都不点名」⇒ 后端按随机让在场 Bot 全接话）。
    //      行为本身不改，只让面板如实反映「这次是随机」。
    //   ⚠️ 只在群聊做（私聊没有接话顺序面板；清了会白丢群聊那边的勾选）。
    //   ⚠️ 放在「抹除成功」之后 —— 抹除失败时不该白丢用户的勾选。
    if (scope === "group") {
      state.speakerOrder = [];
      renderSpeakerChecks();
      updateTurnHint();
    }

    // ② 重新发言：旁白归旁白 action，我的角色台词归普通发送 action。
    //    群聊/私聊各走各的投递链，与手动发送完全同款（含 Bot 接话轮询）。
    var narratorTexts = replayItems.filter(function (it) { return it.role === "narrator"; })
      .map(function (it) { return it.text; });
    var mineRaw = replayItems.filter(function (it) { return it.role === "mine"; });
    // ★ 2026-12-05：图片要重新上传拿新 upload_id（旧的 upload_id 已被消费）。
    //   大图只有 emoji_ref ⇒ 先 resolveMedia 按片拼回完整 data URI。
    // ⚠️ 2026-12-05 私聊修 bug（实机报错「ApiError: 参数不符合约定: lines」）：
    //   宿主 webui.json 里 submit_private 的 lines.items **只声明** speaker_member_id /
    //   speaker / text，没有 images ⇒ 行内带 images 会被宿主参数校验直接拦下。
    //   而且后端 shell_submit_private 也只认**顶层 images**（lines[].images 私聊没人处理）。
    //   ⇒ 私聊：行内**绝不带 images 键**，图汇总后走顶层 images（与手动发图同一条路）；
    //     群聊：submit_beat 的 lines.items 已声明 images ⇒ 行内带图保持原样。
    var mineLines = [];
    var privateImages = [];
    try {
      for (var mi = 0; mi < mineRaw.length; mi += 1) {
        var it = mineRaw[mi];
        var uploadIds = [];
        var uri = it.imageUri;
        if (!uri && it.imageRef) {
          // eslint-disable-next-line no-await-in-loop（按顺序拼，避免并发抢宿主桥槽位）
          uri = await resolveMedia(it.imageRef, it.imageChunks || 1);
        }
        if (uri) {
          var uid = "rp_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
          // eslint-disable-next-line no-await-in-loop
          await pushUpload(uid, uri);
          state.localUploads[uid] = uri;
          uploadIds.push(uid);
        }
        var lineObj = {
          speaker_member_id: it.member_id, speaker: it.speaker, text: it.text
        };
        if (scope === "private") {
          privateImages = privateImages.concat(uploadIds);
        } else {
          lineObj.images = uploadIds;
        }
        mineLines.push(lineObj);
      }
    } catch (error) {
      showError("重放图片失败：" + (error && error.message ? error.message : error));
      return;
    }
    // 私聊顶层 images 宿主上限 9 张（webui.json max_items）；超了截断并明确告知，不静默丢
    if (scope === "private" && privateImages.length > MAX_ATTACH) {
      showError("这一幕你的图片超过 " + MAX_ATTACH + " 张，只重投前 " + MAX_ATTACH + " 张。");
      privateImages = privateImages.slice(0, MAX_ATTACH);
    }
    var isReal = true;
    try {
      // 旁白：走时光机 hi（不指定时间 ⇒ 不拨时间线），剧情原文照旧注入
      if (narratorTexts.length) {
        var nr;
        if (scope === "private" && isReal && state.currentPeerId) {
          nr = await enqueueAction("submit_narrator_private", {
            peer_member_id: state.currentPeerId,
            my_member_id: state.privateSpeaker,
            lines: narratorTexts, number: 0, unit: "", anchor_ts: 0, direction: "forward"
          });
        } else if (scope === "group" && isReal && state.currentRoomId) {
          nr = await enqueueAction("submit_narrator", {
            room_id: state.currentRoomId,
            lines: narratorTexts, number: 0, unit: "", anchor_ts: 0, direction: "forward"
          });
        }
        if (nr) {
          var nf = businessError(nr);
          if (nf) { showError("重放旁白失败：" + nf); return; }
          if (isReal && nr.stage === "real") {
            if (scope === "private") {
              await loadPrivateThreads();
              var th = currentThread();
              if (th) { await pollPrivateReal(th, nr); }
            } else {
              var rm = currentRoom();
              if (rm) { await playBeat(rm, nr); }
            }
          }
        }
      }
      // 我的角色台词：走普通「发送消息」链（同 submitBeat / submitPrivate）
      if (mineLines.length) {
        var mr;
        if (scope === "private" && isReal && state.currentPeerId) {
          // ⚠️ 私聊的图走**顶层 images**（行内不能带 images，宿主会拒）
          mr = await enqueueAction("submit_private", {
            peer_member_id: state.currentPeerId, lines: mineLines,
            images: privateImages
          });
        } else if (scope === "group" && isReal && state.currentRoomId) {
          mr = await enqueueAction("submit_beat", {
            room_id: state.currentRoomId, lines: mineLines,
            speakers: [], auto_reply: state.autoReply
          });
        }
        if (mr) {
          var mf = businessError(mr);
          if (mf) { showError("重放台词失败：" + mf); return; }
          if (isReal && mr.stage === "real") {
            if (scope === "private") {
              await loadPrivateThreads();
              var th2 = currentThread();
              if (th2) { await pollPrivateReal(th2, mr); }
            } else {
              var rm2 = currentRoom();
              if (rm2) { await playBeat(rm2, mr); }
            }
          }
        }
      }
    } catch (error) {
      showError("重放剧情失败：" + (error && error.message ? error.message : error));
    }
  }

  /* ── 时光机：前往未来（生成剧情段）────────────────────── */

  // ── 2026-12-21：注入旁白输入框按聊天隔离 ──────────────────────────
  // 面板是「每种 scope 一个 DOM」（群聊一个、私聊一个），输入框内容以前全局共用：
  // 角色 A 写了 / 优化出旁白但没发，切到角色 B 再打开还能看到（用户实机反馈）。
  // 现在草稿按聊天各存各的：群聊按房间，私聊按「对方 Bot × 我的角色」。
  var narratorDrafts = {};

  function narratorDraftKey(scope) {
    if (scope === "private") {
      return "private:" + String(state.currentPeerId || "") + ":" + String(state.privateSpeaker || "");
    }
    return "group:" + String(state.currentRoomId || "");
  }

  // 面板开着时跟着聊天切换：切换前把输入框内容记回**旧**聊天，切换后装**新**聊天的草稿。
  // （用户手动切角色 / 切对象会点在外面 ⇒ 面板先关掉，重新打开时已按新聊天装载；
  //   这里兜的是程序自动换对象 / 删角色这类「面板还开着就换了聊天」的情况。）
  function saveNarratorDrafts() {
    [state.tmPrivate, state.tmGroup].forEach(function (panel) {
      var plot = panel && panel.plotEl;
      if (plot && typeof plot.__saveNarratorDraft === "function") { plot.__saveNarratorDraft(); }
    });
  }

  function loadNarratorDrafts() {
    [[state.tmPrivate, "private"], [state.tmGroup, "group"]].forEach(function (pair) {
      var panel = pair[0];
      if (!panel || panel.hidden || typeof panel.loadNarratorDraft !== "function") { return; }
      if (panel.__draftKey === narratorDraftKey(pair[1])) { return; }
      panel.loadNarratorDraft();
    });
  }

  function buildTimeMachine(scope, slotId) {
    var slot = $(slotId);
    if (!slot) { return; }
    slot.innerHTML = "";
    var panel = document.createElement("div");
    panel.className = "tm-panel";
    panel.hidden = true;

    var head = document.createElement("div");
    head.className = "tm-head";
    var title = document.createElement("span");
    // 2026-12-08：跟按钮文案统一改为「注入旁白」
    title.textContent = "注入旁白";
    head.appendChild(title);
    // 2026-12-05：删掉关闭 ✕ —— 点模态遮罩即可收起
    panel.appendChild(head);

    var row = document.createElement("div");
    row.className = "tm-row";
    // ⚠️ 方向下拉放在数字框前面（2026-11-27 用户要求）：前进=跳到未来，
    //    后退=回到过去（藏掉那段时间=永久失忆）。默认前进。
    var direction = document.createElement("select");
    direction.className = "tm-direction";
    [["forward", "前进"], ["back", "后退"]].forEach(function (pair) {
      var option = document.createElement("option");
      option.value = pair[0];
      option.textContent = pair[1];
      direction.appendChild(option);
    });
    row.appendChild(direction);
    var number = document.createElement("input");
    number.type = "text";
    number.inputMode = "numeric";
    number.className = "tm-number";
    number.placeholder = "数字";
    // 只允许数字
    number.oninput = function () {
      var clean = number.value.replace(/[^0-9]/g, "");
      if (clean !== number.value) { number.value = clean; }
    };
    row.appendChild(number);
    var unit = document.createElement("select");
    unit.className = "tm-unit";
    // ★ 2026-12-03：去掉「秒」和「（不选）」选项，默认「时」。
    //    空状态不再由单位下拉表达，只看数字框：数字空 ⇒ 整段时间组件为空（hi）。
    ["日", "时", "分"].forEach(function (item) {
      var option = document.createElement("option");
      option.value = item;
      option.textContent = item;
      if (item === "时") { option.selected = true; }
      unit.appendChild(option);
    });
    row.appendChild(unit);
    // ⚠️ 锚点 = 当前剧情时间（时光机跳时间的出发点）。
    //    放在单位右边，打开时光机时才拉（不去污染 bootstrap 体积）。
    var anchor = document.createElement("span");
    anchor.className = "tm-anchor muted";
    anchor.title = "当前剧情时间线（剧情时间）。相对时间以此为起点。";
    anchor.textContent = "当前剧情时间线：读取中…";
    row.appendChild(anchor);
    panel.appendChild(row);
    panel.anchorNode = anchor;
    panel.timeRow = row;   // 2026-12-08：锁定态要禁用这一整块时间调节组件

    var plot = document.createElement("textarea");
    plot.className = "tm-plot";
    plot.placeholder = " 此处写入剧情（推荐用旁白视角）…\n（回车发送，Shift+回车换行）";
    // 2026-12-13：回车=生成剧情，Shift+回车=换行；输入法选词回车不触发（跟消息框同口径）
    plot.onkeydown = function (event) {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) { return; }
      event.preventDefault();
      generate.click();
    };
    // 2026-12-20：无米之炊门禁——旁白内容变化实时刷新两个优化按钮的禁用态
    // 2026-12-21：顺手把草稿记到「当前聊天」名下（切角色 / 切对象不会串台）
    plot.__saveNarratorDraft = function () {
      narratorDrafts[narratorDraftKey(scope)] = String(plot.value || "");
    };
    plot.oninput = function () { plot.__saveNarratorDraft(); syncNarratorOptButtons(); };
    panel.appendChild(plot);
    panel.plotEl = plot;   // 2026-12-21：给「面板开着时跟着聊天切换」用

    // 2026-12-20：与精简版替我想/傀儡 Bot 同一套「无米之炊」门禁（hasNarrativeMaterial）
    // 有正常幕 或 输入框 >5 字参考内容 ⇒ 解禁；两者皆无才禁用
    function syncNarratorOptButtons() {
      var ready = hasNarrativeMaterial(scope, plot.value);
      optButtons.forEach(function (btn) {
        if (!btn) { return; }
        if (btn.dataset.busy === "1") { btn.disabled = true; return; }
        btn.disabled = !ready;
      });
    }
    plot.__syncNarratorOpt = syncNarratorOptButtons;
    panel.syncNarratorOptButtons = syncNarratorOptButtons;

    var hint = document.createElement("div");
    hint.className = "tm-hint";
    hint.textContent = "不指定时间=默认使用当前时间；剧情内容必填（不能为空）；";
    panel.appendChild(hint);

    // 2026-12-20：优化旁白的结果/错误提示（显示在弹窗内，弹窗打开时错误栏被遮罩挡住看不到）
    var optHint = document.createElement("div");
    optHint.className = "tm-hint tm-opt-status";
    optHint.hidden = true;
    panel.appendChild(optHint);
    panel.optHint = optHint;

    var generate = document.createElement("button");
    generate.type = "button";
    generate.className = "maibot-button maibot-button-primary";
    generate.id = "tm-generate";   // 2026-12-05：跟「发送消息」同款绿底白字
    generate.textContent = "生成剧情";
    generate.onclick = function () {
      // ★ 2026-12-11 A：同一弹窗连点去重（锁到整条链 settle）。
      // ★ 2026-12-21：**不再点下即关窗** —— 输入框空 / 时间数字填错时会被拦下，
      //   原来先把窗关了再校验 ⇒ 用户只看到「窗口消失、聊天纹丝不动」。
      //   现在校验不过就留在窗里提示；真正投递成功由 generatePlot 自己关窗。
      runActionOnce("narrator:" + scope, function () {
        return generatePlot(scope, number.value, unit.value, plot.value, panel, direction.value, plot);
      });
    };
    // 2026-12-24：「优化旁白」合并为单按钮，模式由右下角 18禁总阀决定，结果直接回填输入框
    var optButton = document.createElement("button");
    optButton.type = "button";
    optButton.className = "maibot-button";
    optButton.id = "tm-optimize";
    optButton.textContent = "优化旁白";
    optButton.onclick = function () {
      optimizePlot(scope, masterNsfwStyle(), number.value, unit.value, direction.value, plot, [optButton], optHint);
    };
    var optButtons = [optButton];
    syncNarratorOptButtons();   // 初始空输入 ⇒ 禁用
    var actionsRow = document.createElement("div");
    actionsRow.className = "tm-actions";
    actionsRow.append(generate, optButton);
    panel.appendChild(actionsRow);

    slot.appendChild(panel);
    panel.toggle = function () { panel.hidden = !panel.hidden; };
    // 2026-12-21：打开时按「当前聊天」装载草稿 —— 换角色 / 换对象看到的是那一条自己的内容
    panel.loadNarratorDraft = function () {
      panel.__draftKey = narratorDraftKey(scope);
      plot.value = narratorDrafts[panel.__draftKey] || "";
      syncNarratorOptButtons();
    };
    return panel;
  }

  async function generatePlot(scope, numberText, unit, plotText, panel, direction, plotEl) {
    // ★ 2026-12-21：失败一律留在窗里提示 —— 弹窗开着时全局错误栏被遮罩挡住，
    //   原来又是「点下即关窗」⇒ 校验不过时用户只看到窗口消失、聊天纹丝不动。
    var fail = function (message) {
      if (panel && panel.optHint) { setNarratorOptMessage(panel.optHint, message, true); }
      else { showError(message); }
    };
    // 2026-12-20：剧情旁白不能为空 —— 空白/纯换行一律拦下，不投递空旁白气泡
    var lines = (plotText || "").split(/\r?\n/).map(function (line) { return line.trim(); })
      .filter(function (line) { return line.length > 0; });
    if (!lines.length) {
      fail("剧情旁白不能为空：请先在输入框写入剧情内容（或先点「优化旁白」起草），再点「生成剧情」。");
      if (plotEl) { plotEl.focus(); }
      return;
    }
    // 2026-12-08：锁定 Bot 的时间调节已禁用 —— 即使框里还留着旧值也不带时间参数
    if (scope === "private" && peerInGroup(state.currentPeerId)) { numberText = ""; unit = ""; }
    // 2026-12-07：生成成功后清空剧情编辑框（失败/校验不过时保留用户写的内容）
    var clearPlot = function () {
      if (plotEl && typeof plotEl.value === "string") { plotEl.value = ""; }
      delete narratorDrafts[narratorDraftKey(scope)];   // 2026-12-21：这条聊天已发出 ⇒ 草稿一起清
    };
    var hasNumber = String(numberText || "").trim().length > 0;
    var amount = parseInt(numberText, 10);
    // ★ 2026-12-03 新口径：单位下拉恒有值（默认「时」），**空状态只看数字框**——
    //    数字框空 ⇒ 整段时间组件为空 ⇒ 走 hi，绝不触发 add/back/set；
    //    数字填了但不是正数 ⇒ 才算填错。
    if (!hasNumber) { amount = 0; unit = ""; }
    else if (!amount || amount <= 0) {
      fail("时间数字要填大于 0 的整数；留空就是不指定时间。");
      return;
    }
    // ⚠️ 私聊时光机（2026-11-27）：私聊不是真一对一，是「我 + Bot + 旁白」三人小群。
    //    后端把剧情作为旁白投进这条私聊流，Bot 就着剧情说台词 ⇒
    //    跟私聊「发送消息」一样走 pollPrivateReal 轮询回传，不再本地插假段。
    if (scope === "private" && state.currentPeerId) {
      var pr;
      try {
        pr = await enqueueAction("submit_narrator_private", {
          peer_member_id: state.currentPeerId,
          my_member_id: state.privateSpeaker,
          lines: lines,
          number: amount || 0,
          unit: unit || "",
          anchor_ts: panel && panel.anchorTs ? panel.anchorTs : 0,
          direction: direction || "forward"
        });
      } catch (error) {
        fail("生成剧情失败：" + (error && error.message ? error.message : error));
        return;
      }
      var pf = businessError(pr);
      if (pf) { fail(pf); return; }
      clearError();
      // ★ 2026-12-03：时光机 add/back 的记忆副作用（写约定 / 撤回+删摘要）只进控制台，
      //    不弹窗、不进聊天流——用户看到的是「剧情变了」，画像在后台自动重算。
      if (pr && pr.memory && pr.memory.length) {
        console.info("[时光机] 记忆/画像处理：", pr.memory);
      }
      sfx.play("action", .8);   // 2026-12-06：生成剧情成功
      clearPlot();   // 2026-12-07：生成成功后清空剧情编辑框
      // 2026-12-06 修复：必须走 closeTimeMachine() 才会连模态遮罩一起关掉
      closeTimeMachine();
      // ★ 2026-12-04 修复：时光机 add/back 刚拨过剧情时间 ⇒ 必须强制刷新偏移缓存，
      //    否则气泡头时分/幕日期仍按旧 offset（TTL 20s 内）算，add 12h 后还显示现实时刻。
      await ensureStoryOffset("private", true);
      if (pr && pr.stage === "real") {
        await loadPrivateThreads();
        var thread = currentThread();
        if (thread) {
          await pollPrivateReal(thread, pr);
        } else {
          await loadPrivateThreads();
        }
      } else {
        await loadPrivateThreads();
      }
      return;
    }
    // ⚠️ **真模式**：旁白要真的投进虚拟群（固定身份「剧情旁白」），
    //    写进账本后各 Bot 才感知得到「时间过去了/发生了什么」。时间单位只变成
    //    「三天后」这类相对表述，绝不写绝对日期。假模式维持本地插段。
    if (scope === "group" && state.currentRoomId) {
      var result;
      try {
        result = await enqueueAction("submit_narrator", {
          room_id: state.currentRoomId,
          lines: lines,
          number: amount || 0,
          unit: unit || "",
          anchor_ts: panel && panel.anchorTs ? panel.anchorTs : 0,
          direction: direction || "forward"
        });
      } catch (error) {
        fail("生成剧情失败：" + (error && error.message ? error.message : error));
        return;
      }
      var failure = businessError(result);
      if (failure) { fail(failure); return; }
      clearError();
      // ★ 2026-12-03：时光机 add/back 的记忆副作用（写约定 / 撤回+删摘要）只进控制台，
      //    不弹窗、不进聊天流——用户看到的是「剧情变了」，画像在后台自动重算。
      if (result && result.memory && result.memory.length) {
        console.info("[时光机] 记忆/画像处理：", result.memory);
      }
      sfx.play("action", .8);   // 2026-12-06：生成剧情成功
      clearPlot();   // 2026-12-07：生成成功后清空剧情编辑框
      // ⚠️ 生成成功 ⇒ 收起时光机面板（等于再点一次按钮），别让它常驻挡住聊天窗口。
      // 2026-12-06 修复：必须走 closeTimeMachine() 才会连模态遮罩一起关掉
      closeTimeMachine();
      // ★ 2026-12-04 修复：同私聊 —— add/back 后强制刷新偏移，气泡头时分才跟着变
      await ensureStoryOffset("group", true);
      // ⚠️ 旁白投递走建轮/开阀 ⇒ Bot 会接话 ⇒
      //    跟「发送消息」一样起状态条、停止本轮、轮询账本、按 expected_bots 收尾。
      var room = currentRoom();
      if (room && result && result.stage === "real") {
        await playBeat(room, result);
      } else {
        await loadRoomTimeline(state.currentRoomId);
      }
      return;
    }
    var narrator = state.narrator || { member_id: "narrator", display_name: "剧情旁白", kind: "narrator", avatar: "📖" };
    var segments = segmentsOf(scope);
    var segment = {
      seq: nextSeq(segments),
      kind: "plot",
      voided: false,
      // 分隔符的日期后缀（2026-12-01）：本地段也要带时刻，否则「第 N 幕」
      // 刷新后才有日期、点完当刻没有，闪一下很难看。
      created_at: nowStamp(),
      skip: { number: amount, unit: unit },
      messages: []
    };
    lines.forEach(function (line, index) {
      segment.messages.push({
        message_id: "plot_" + Date.now() + "_" + index,
        speaker_member_id: narrator.member_id,
        speaker_name: narrator.display_name,
        speaker_kind: narrator.kind,
        kind: "narrator",
        content: line,
        time: nowClock()
      });
    });
    insertSegment(segments, segment);
    clearPlot();   // 2026-12-07：生成成功后清空剧情编辑框
    clearError();
    closeTimeMachine();   // 2026-12-21：成功才关窗（原来靠「点下即关」，现在改成投递成功再关）
    renderScope(scope);
  }

  // ── 2026-12-20：注入旁白「优化旁白」──
  // 上下文三部分：① 用户写的旁白（>5 字）② 时间设定（前进/后退/无）③ 最近 3 个正常幕的对话
  // （正常幕 = 未置灰的段，按时间从早到晚；前面不够 3 幕有多少取多少；置灰幕一律跳过）
  function collectRecentBeatsForNarrator(scope) {
    var segs = (typeof segmentsOf === "function" ? segmentsOf(scope) : null) || [];
    var active = segs.filter(function (s) { return s && !s.voided; });
    var beats = [];
    active.slice(-3).forEach(function (seg) {
      var lines = [];
      (seg.messages || []).forEach(function (m) {
        if (!m) { return; }
        if (typeof isMediaOnlyMessage === "function" && isMediaOnlyMessage(m)) { return; }
        var content = String(m.content == null ? "" : m.content).replace(/\s+/g, " ").trim();
        if (!content) { return; }
        var isNarr = m.kind === "narrator" || m.speaker_kind === "narrator"
          || String(m.speaker_member_id || "") === "narrator";
        var who = isNarr ? "旁白" : String(m.speaker_name || "").trim();
        if (!who) { who = m.speaker_kind === "bot" ? "Bot" : "我"; }
        if (content.length > 300) { content = content.slice(0, 300) + "…"; }
        lines.push(who + "：" + content);
      });
      if (lines.length) { beats.push(lines.join("\n").slice(0, 2000)); }
    });
    return beats;
  }

  // 2026-12-20：纯我的角色（能接话的「我」，但不是傀儡 Bot）判定
  function isPureMyRole(member) {
    return !!(member && member.kind === "user_role" && !member.puppet && !member.bot_id);
  }
  // 2026-12-20：当前流是否已有「正常幕」（置灰幕不算）——精简版替我想的起草前提
  function hasNormalBeat(scope) {
    var segs = (typeof segmentsOf === "function" ? segmentsOf(scope) : null) || [];
    return segs.some(function (s) { return s && !s.voided; });
  }
  // 2026-12-20：统一的「无米之炊」门禁 = 有正常幕 **或** 输入框有 >5 字可用参考内容
  // 三处共用：优化旁白、精简版替我想、傀儡 Bot 替我想；两者皆无才禁用
  function hasNarrativeMaterial(scope, text) {
    var compact = String(text || "").replace(/\s+/g, "");
    return hasNormalBeat(scope) || compact.length > 5;
  }
  function simpleSuggestHasRef(scope, rowIndex) {
    var text = "";
    if (scope === "private") {
      var p = $("private-text");
      text = String(p && p.value || "");
    } else if (typeof rowIndex === "number") {
      var row = state.scriptRows[rowIndex] || {};
      text = String(row.text || "");
    } else {
      var g = $("group-simple-text");
      text = String(g && g.value || "");
    }
    return hasNarrativeMaterial(scope, text);
  }

  // 2026-12-20：当前聊天流的角色名单（名字+身份：Bot / 傀儡Bot / 我的角色），
  // 从角色行读取（群聊=当前房间的群员；私聊=对方 Bot + 我方角色），供模板要求「用角色名而不是她/他」
  function collectCharactersForNarrator(scope) {
    var out = [];
    var seen = {};
    function add(name, kind) {
      var text = String(name || "").trim();
      if (!text || seen[text]) { return; }
      seen[text] = true;
      out.push(kind ? (text + "（" + kind + "）") : text);
    }
    if (scope === "private") {
      var names = privatePairNames();
      var mineRole = null;
      (state.myRoles || []).some(function (item) {
        if (item && item.member_id === state.privateSpeaker) { mineRole = item; return true; }
        return false;
      });
      var mineKind = mineRole && mineRole.puppet ? "傀儡Bot" : "我的角色";
      add(names.peer, "Bot");
      add(names.mine, mineKind);
      if (!out.length) {
        var peer = memberById(state.currentPeerId);
        if (peer) { add(peer.display_name || peer.bot_name, "Bot"); }
        if (mineRole) { add(mineRole.display_name, mineKind); }
      }
      return out;
    }
    var members = (typeof roomMembers === "function" ? roomMembers(currentRoom()) : []) || [];
    members.forEach(function (m) {
      if (!m) { return; }
      var kind = "";
      if (m.kind === "bot") { kind = m.puppet ? "傀儡Bot" : "Bot"; }
      else if (m.kind === "user_role") { kind = "我的角色"; }
      if (!kind) { return; }
      add(m.display_name || m.bot_name || m.name || m.member_id, kind);
    });
    return out;
  }

  function setNarratorOptMessage(el, text, isError) {
    if (!el) { return; }
    el.textContent = text || "";
    el.hidden = !text;
    el.classList.toggle("is-error", !!isError);
  }

  async function optimizePlot(scope, style, numberText, unit, direction, plotEl, buttons, statusEl) {
    var text = plotEl ? String(plotEl.value || "") : "";
    // ★ 2026-12-21：点击时的拦截必须和按钮门禁同一口径 —— 有正常幕 **或** 输入框有 >5 字就能用。
    //   原来这里无条件要求输入框有字 ⇒ 30 多幕的聊天、输入框空着点下去也被「请先写入剧情旁白」拦掉。
    if (!hasNarrativeMaterial(scope, text)) {
      var compactLen = text.replace(/\s+/g, "").length;
      setNarratorOptMessage(statusEl, compactLen === 0
        ? "无米之炊：这条聊天还没有正常幕，请先写入剧情旁白再点优化。"
        : "字数不够：旁白至少需要超过 5 个字（当前 " + compactLen + " 字），或这条聊天已有正常幕。", true);
      if (plotEl) { plotEl.focus(); }
      return;
    }
    // 锁定 Bot 的时间调节已禁用 —— 即使框里还留着旧值也不带时间参数（与「生成剧情」同口径）
    if (scope === "private" && peerInGroup(state.currentPeerId)) { numberText = ""; unit = ""; }
    var hasNumber = String(numberText || "").trim().length > 0;
    var amount = parseInt(numberText, 10);
    if (!hasNumber || !amount || amount <= 0) { amount = 0; unit = ""; }
    var list = buttons || [];
    var clicked = null;
    for (var i = 0; i < list.length; i += 1) {
      if (list[i] && list[i].dataset && list[i].dataset.style === style) { clicked = list[i]; break; }
    }
    if (!clicked && list.length === 1) { clicked = list[0]; }
    var oldText = clicked ? clicked.textContent : "";
    list.forEach(function (btn) {
      if (btn) { btn.dataset.busy = "1"; btn.disabled = true; }
    });
    if (clicked) { clicked.textContent = "优化中…"; }
    setNarratorOptMessage(statusEl, "", false);
    try {
      var result = await runLlmJob("narrator_optimize", {
        text: text,
        style: style,
        number: amount || 0,
        unit: amount ? (unit || "") : "",
        direction: direction || "forward",
        recent: collectRecentBeatsForNarrator(scope),
        characters: collectCharactersForNarrator(scope)
      });
      var failure = businessError(result);
      if (failure) { setNarratorOptMessage(statusEl, failure, true); return; }
      var optimized = result && typeof result.text === "string" ? result.text : "";
      if (!optimized) { setNarratorOptMessage(statusEl, "旁白优化失败：没有返回内容", true); return; }
      if (plotEl) {
        plotEl.value = optimized; plotEl.focus();
        // 2026-12-21：回填的内容同样记到当前聊天的草稿里
        if (typeof plotEl.__saveNarratorDraft === "function") { plotEl.__saveNarratorDraft(); }
      }
      setNarratorOptMessage(statusEl, "已优化并回填（" + style.toUpperCase() + "），可继续修改后再点「生成剧情」。", false);
    } catch (error) {
      setNarratorOptMessage(statusEl, "旁白优化失败：" + (error && error.message ? error.message : error), true);
    } finally {
      list.forEach(function (btn) { if (btn) { delete btn.dataset.busy; } });
      // 按当前输入框内容重算门禁，而不是无条件解禁（避免优化后内容被清空仍亮着按钮）
      if (plotEl && typeof plotEl.__syncNarratorOpt === "function") {
        plotEl.__syncNarratorOpt();
      } else {
        list.forEach(function (btn) { if (btn) { btn.disabled = false; } });
      }
      if (clicked) { clicked.textContent = oldText; }
    }
  }

  // ── 2026-12-20：纯我的角色「精简版替我想」──
  // 与傀儡 Bot 的整轮「替我想」不同：不建轮、不冻结、不轮询，只调辅助 LLM 回填输入框。
  function simpleSuggestTarget(ctx, privateMode) {
    if (privateMode) { return { el: $("private-text"), rowEl: null }; }
    if (ctx && typeof ctx.rowIndex === "number") {
      var rowEl = document.querySelector('#script-rows .script-row[data-suggest-index="' + ctx.rowIndex + '"]');
      return { el: rowEl ? rowEl.querySelector(".script-text") : null, rowEl: rowEl };
    }
    return { el: $("group-simple-text"), rowEl: null };
  }

  function simpleSuggestButtons(scope, btn) {
    var list = [];
    if (btn && btn.parentElement) {
      list = Array.prototype.slice.call(btn.parentElement.querySelectorAll(".script-simple-suggest"));
    }
    if (!list.length) {
      // 底栏按钮没有 script-simple-suggest 类 ⇒ 按 scope 找那一个
      var id = scope === "private" ? "suggest-private-simple" : "suggest-simple";
      var b = $(id);
      if (b) { list = [b]; }
    }
    return list;
  }

  async function simpleSuggestThink(ctx) {
    ctx = ctx || {};
    var privateMode = suggestIsPrivate();
    var scope = privateMode ? "private" : "group";
    var target = simpleSuggestTarget(ctx, privateMode);
    var input = target.el;
    if (!input) { showError("找不到台词输入框，无法帮你想。"); return; }
    if (!simpleSuggestHasRef(scope, ctx.rowIndex)) {
      showError("请先写入参考台词，并确保前面至少有一个正常幕。");
      return;
    }
    var memberId = ctx.memberId || (privateMode ? state.privateSpeaker
      : (target.rowEl ? ((state.scriptRows[ctx.rowIndex] || {}).member_id || "") : ""));
    var member = memberById(memberId) || {};
    var style = masterNsfwStyle();
    var buttons = simpleSuggestButtons(scope, ctx.btn);
    var oldTexts = buttons.map(function (b) { return b.textContent; });
    buttons.forEach(function (b) { b.dataset.busy = "1"; b.disabled = true; });
    if (ctx.btn) { ctx.btn.textContent = "思考中…"; }
    try {
      var result = await runLlmJob("role_line_optimize", {
        text: String(input.value || ""),
        role_name: member.display_name || "我的角色",
        persona_label: member.persona_label || "",
        style: style,
        scope: scope,
        recent: collectRecentBeatsForNarrator(scope),
        characters: collectCharactersForNarrator(scope)
      });
      var failure = businessError(result);
      if (failure) { showError(failure); return; }
      var line = result && typeof result.text === "string" ? result.text : "";
      if (!line) { showError("帮你想台词失败：没有返回内容"); return; }
      input.value = line;
      if (typeof Event === "function") { input.dispatchEvent(new Event("input", { bubbles: true })); }
      else if (input.oninput) { input.oninput(); }
      if (target.rowEl && state.lineEditorArea
          && state.lineEditorArea.__suggestRow === state.scriptRows[ctx.rowIndex]) {
        state.lineEditorArea.value = line;
      }
    } catch (error) {
      showError("帮你想台词失败：" + (error && error.message ? error.message : error));
    } finally {
      var gateReady = simpleSuggestHasRef(scope, ctx.rowIndex);
      buttons.forEach(function (b, i) {
        delete b.dataset.busy;
        b.disabled = !gateReady;
        b.textContent = oldTexts[i];
      });
    }
  }

  function closeTimeMachine() {
    if (state.tmGroup) { state.tmGroup.hidden = true; }
    if (state.tmPrivate) { state.tmPrivate.hidden = true; }
    var backdrop = $("tm-backdrop");
    if (backdrop) { backdrop.hidden = true; }
    state.tmOpen = null;
  }

  function toggleTimeMachine(scope) {
    var panel = scope === "private" ? state.tmPrivate : state.tmGroup;
    if (!panel || (scope !== "private" && !currentRoom())) { return; }
    // 2026-12-08：锁定 Bot 也能打开注入旁白，只是时间调节禁用（进群 Bot 仍可注入旁白）
    if (scope === "private") { syncTimeMachineLock(); }
    if (state.tmOpen === scope) {
      closeTimeMachine();
    } else {
      closeTimeMachine();
      panel.hidden = false;
      if (panel.optHint) { panel.optHint.hidden = true; panel.optHint.textContent = ""; }
      // 2026-12-21：先按当前聊天装载草稿（换角色 / 换对象不串台），再刷新按钮门禁
      if (typeof panel.loadNarratorDraft === "function") { panel.loadNarratorDraft(); }
      if (typeof panel.syncNarratorOptButtons === "function") { panel.syncNarratorOptButtons(); }
      var backdrop = $("tm-backdrop");
      if (backdrop) { backdrop.hidden = false; }
      sfx.play("tick", .4);   // 2026-12-06：时光机弹窗出现音效（动态面板，observer 抓不到）
      state.tmOpen = scope;
      loadStoryAnchor(panel, scope);   // 打开时读一次「当前剧情时间线」（按流隔离，2026-11-30）
    }
  }

  // 读当前剧情时间，显示在时光机的时间下拉框右边。
  // ⚠️ 按流隔离（2026-11-30）：群聊带房间、私聊带「对方 + 我方角色」，
  //    后端据此读各自的时间线账本；不带参数只会读到「未启用」（现实时间）。
  async function loadStoryAnchor(panel, scope) {
    if (!panel || !panel.anchorNode) { return; }
    try {
      var params = {};
      if (scope === "group" && state.currentRoomId) {
        params.room_id = state.currentRoomId;
      } else if (scope === "private") {
        if (state.currentPeerId) { params.peer_member_id = state.currentPeerId; }
        if (state.privateSpeaker) { params.my_member_id = state.privateSpeaker; }
      }
      var data = await enqueueQuery("story_now", params);
      panel.anchorTs = data && data.story_ts ? Number(data.story_ts) : 0;
      // 2026-12-24：「当前剧情时间线」与「时间锁」改为上下两行并排
      function setAnchorLines(line1, line2) {
        var node = panel.anchorNode;
        node.textContent = "";
        var l1 = document.createElement("div");
        l1.textContent = line1;
        node.appendChild(l1);
        if (line2) {
          var l2 = document.createElement("div");
          l2.textContent = line2;
          node.appendChild(l2);
        }
      }
      if (data && data.story_now) {
        // 2026-12-11：统一口径「已锁/未锁」，操作入口固定指到麦麦Bot头像的同步页
        setAnchorLines("当前剧情时间线：" + data.story_now,
          "时间锁：" + (data.locked ? "已锁" : "未锁")
          + "（如需修改，请前往 麦麦Bot头像-同步剧情时间 操作。）");
      } else {
        setAnchorLines("当前剧情时间线：（读不到）", "");
      }
    } catch (error) {
      panel.anchorNode.textContent = "";
      var l = document.createElement("div");
      l.textContent = "当前剧情时间线：（读不到）";
      panel.anchorNode.appendChild(l);
    }
  }
  // ── 正在播的语音跨重绘保活（2026-12-01）───────────────────────────
  // 背景：新消息到达 / 轮询会重建整条时间线（box.innerHTML=""），正在播的
  // <audio> 被销毁 ⇒ 进度归零、被打断。这里在重建前把「还在播」的整条
  // .voice-bar 摘下来（脱离 DOM 不影响播放，引用还在就继续响），重建后按
  // message_id 原位放回；消息若已不在新时间线里（切房间/被删/作废）则停掉。
  var preservedVoiceBars = {};   // message_id -> 还在播的 .voice-bar

  function preservePlayingVoices(box) {
    // 防御：清掉上一轮残留（正常情况下 preserve/restore 成对，这里不该有）
    Object.keys(preservedVoiceBars).forEach(function (key) {
      var old = preservedVoiceBars[key];
      var a = old && old.querySelector("audio[data-mk-voice]");
      if (a) { try { a.pause(); } catch (err) { /* 已停 */ } }
      delete preservedVoiceBars[key];
    });
    if (!box) { return; }
    var audios = box.querySelectorAll("audio[data-mk-voice]");
    for (var i = 0; i < audios.length; i += 1) {
      var audio = audios[i];
      if (audio.paused || audio.ended) { continue; }
      var bar = audio.closest(".voice-bar");
      if (!bar) { continue; }
      var key = bar.getAttribute("data-mk-msg") || "";
      if (!key) { continue; }
      if (bar.parentNode) { bar.parentNode.removeChild(bar); }
      preservedVoiceBars[key] = bar;
    }
  }

  function restorePlayingVoices(box) {
    Object.keys(preservedVoiceBars).forEach(function (key) {
      var kept = preservedVoiceBars[key];
      delete preservedVoiceBars[key];
      if (!kept) { return; }
      var target = box.querySelector('.voice-bar[data-mk-msg="' + key + '"]');
      if (target && target !== kept) {
        target.parentNode.replaceChild(kept, target);
      } else {
        // 这条消息已不在新时间线里（切房间/删除/作废）⇒ 停掉，别当幽灵继续放
        var a = kept.querySelector("audio[data-mk-voice]");
        if (a) { try { a.pause(); } catch (err) { /* 已停 */ } }
      }
    });
  }

  // 2026-12-24 P1-3：键控增量渲染 —— 未变化的幕复用原 DOM 节点（保留图片/音频/观察器），
  // 只重建内容或上下文（头像/剧情偏移/折叠态）变化的幕；有语音正在播放时退回整体重建，
  // 保留原有的 preservePlayingVoices/restorePlayingVoices 语义。
  function clearBoxChildren(box) {
    if (!box) { return; }
    while (box.firstChild) { box.removeChild(box.firstChild); }
  }
  function hasPlayingVoiceInBox(box) {
    var audios = box ? box.querySelectorAll("audio[data-mk-voice]") : [];
    for (var i = 0; i < audios.length; i += 1) {
      if (!audios[i].paused && !audios[i].ended) { return true; }
    }
    return false;
  }
  function segmentRenderContextSig(scope) {
    var parts = [String((state.narrator && state.narrator.avatar) || "")];
    if (scope === "private") { parts.push("pm:" + (privateTimeManaged() ? "1" : "0")); }
    var pool = state.memberPool || [];
    for (var i = 0; i < pool.length; i += 1) {
      var m = pool[i] || {};
      parts.push(String(m.member_id || "") + ":" + String(m.kind || "") + ":"
        + String(m.display_name || "") + ":" + String(m.avatar || "") + ":"
        + String(m.puppet || 0) + ":" + String(m.bot_id || ""));
    }
    var roles = state.myRoles || [];
    for (var j = 0; j < roles.length; j += 1) {
      parts.push("r:" + String((roles[j] && roles[j].member_id) || ""));
    }
    var bots = state.managedBots || [];
    for (var k = 0; k < bots.length; k += 1) {
      parts.push("b:" + String((bots[k] && bots[k].peer_member_id) || "") + ":"
        + String((bots[k] && bots[k].status) || ""));
    }
    return parts.join("|");
  }
  function renderSegmentsIntoBox(box, segments, scope, convChanged) {
    if (!box) { return; }
    var reuse = !convChanged && !hasPlayingVoiceInBox(box);
    var oldNodes = {};
    if (reuse) {
      var oldSegs = box.querySelectorAll(":scope > .segment");
      for (var oi = 0; oi < oldSegs.length; oi += 1) {
        var oldEl = oldSegs[oi];
        var oldKey = oldEl.getAttribute("data-seg-key") || "";
        if (oldKey && !oldNodes[oldKey]) { oldNodes[oldKey] = oldEl; }
      }
    }
    clearBoxChildren(box);
    var ctxSig = segmentRenderContextSig(scope);
    segments.forEach(function (segment, index) {
      var key = (segment && segment.seq !== undefined && segment.seq !== null)
        ? ("s:" + String(segment.seq))
        : ("id:" + String((segment && segment.segment_id) || ""));
      var offset = (segment && typeof segment.story_offset_sec === "number")
        ? segment.story_offset_sec : storyOffsetOf(scope);
      var foldSig = "";
      if (segment && segment.voided && isVoidedRunStart(segments, index)) {
        foldSig = isVoidedFolded(scope, segment) ? "F1" : "F0";
      }
      var sig = ctxSig + "|" + String(offset) + "|" + foldSig + "|" + JSON.stringify(segment);
      var el = reuse ? oldNodes[key] : null;
      if (el && el.__segSig === sig && el.getAttribute("data-seg-key") === key) {
        el.classList.remove("is-folded");
        el.classList.remove("is-fold-hidden");
        el.classList.remove("is-search-hit");
        var jumpBtn = el.querySelector(".beat-jump:not(.beat-fold)");
        if (jumpBtn) { bindJumpFade(jumpBtn, scope, index); }
      } else {
        el = segmentElement(segment, index, scope);
        el.setAttribute("data-seg-key", key);
        el.__segSig = sig;
      }
      applyVoidedFold(el, segments, index, scope);
      box.appendChild(el);
    });
  }

  function renderTimeline(keepScroll) {
    activeClockScope = "group";   // 消息时分按群聊当前流的剧情偏移换算
    var box = $("timeline");
    var convChanged = resetScrollForConversation(box, String(state.currentRoomId || ""));
    // ⚠️ 隐藏期间（切去别的宿主页面 / iframe 重建还没排版）布局高度为 0：
    //    scrollTop 读到全是 0、写也白写 ⇒ 隐藏时不动滚动条，只标记「回来要补位」，
    //    由 installScrollRestore 在面板真正可见时按记忆恢复（见滚动管理注释）。
    // ⚠️ 只有「上一次也可见」才信任当前位置做快照（2026-12-01 实测踩过）：
    //    面板刚被显示时旧内容还停在顶部（隐藏期间写不进滚动条），做快照会被
    //    误判成「用户在看老剧情」⇒ 判定不跟随 ⇒ 永远回不到底部。新显示的面板
    //    一律交给 applyScrollAfterRender（默认贴底）。
    var st = boxScrollState(box);
    var hiddenNow = document.hidden || !box.clientHeight;
    if (!hiddenNow && !convChanged && st.visible) { snapshotScroll(box); }
    preservePlayingVoices(box);
    var room = currentRoom();
    // 顶栏标题直接显示房间名，不加「群聊 ·」前缀（视图本身已经说明了当前模式）
    $("stage-room-name").textContent = !roomHasAvailableMember()
      ? "无可用群聊"                      // 2026-12-03：无房间 / 房间里全是禁用 Bot
      : (room ? room.name : "群聊");

    // ⚠️ **空态**（2026-11-26 用户拍板）：没有房间 ⇒ 中栏提示 + 右栏窗口禁用
    if (!room) {
      clearBoxChildren(box);
      var none = document.createElement("div");
      none.className = "empty";
      none.textContent = "无可用聊天，请先创建房间。";
      box.appendChild(none);
      restorePlayingVoices(box);
      syncFreezeUi();   // 2026-12-06：重绘后重施冻结
      syncTimelinePager(box);
      if (window.__maiknockSyncBeatNav) { window.__maiknockSyncBeatNav(); }
      return;
    }

    var segments = segmentsOf("group");
    if (!segments.length) {
      clearBoxChildren(box);
      var empty = document.createElement("div");
      empty.className = "empty";
      var pagingNow = state.currentRoomId && state.timelinePaging["room:" + state.currentRoomId];
      if (pagingNow && pagingNow.loadError) {
        empty.style.cursor = "pointer";
        empty.textContent = "加载失败，点击重试";
        empty.onclick = function () {
          var rid = state.currentRoomId;
          if (!rid) { return; }
          loadRoomTimeline(rid, true, true).then(function () {
            if (state.currentRoomId === rid) { renderTimeline(); }
          });
        };
      } else {
        empty.textContent = "房间还没有聊天记录。";
      }
      box.appendChild(empty);
      renderTruncateBubble("group");   // 重绘后恢复「回到此处」确认气泡（轮询兜底会重绘）
      restorePlayingVoices(box);
      syncFreezeUi();   // 2026-12-06：重绘后重施冻结
      syncTimelinePager(box);
      if (window.__maiknockSyncBeatNav) { window.__maiknockSyncBeatNav(); }
      return;
    }
    pruneVoidedFoldIds("group", segments);
    renderSegmentsIntoBox(box, segments, "group", convChanged);
    if (hiddenNow) { st.pending = true; }
    else { applyScrollAfterRender(box, keepScroll, convChanged); }
    renderTruncateBubble("group");     // ⚠️ 任何重绘都要恢复气泡：8s 低频拉时间线会冲掉它
    restorePlayingVoices(box);
    syncUnreadRoom(state.currentRoomId);
    // 2026-12-24 P1-4：群聊窗口可见且贴底 ⇒ 上报已读游标（按最新消息去重）。
    var _svNow = $("stage-view");
    if (state.currentRoomId && _svNow && !_svNow.hidden && !userScrollingBack(box)) {
      clearUnread("room", state.currentRoomId);
    }
    refreshUnreadBadges();
    syncFreezeUi();   // 2026-12-06：重绘后重施冻结（新画的「回到此处」要重新禁掉）
    syncTimelinePager(box);
    if (window.__maiknockSyncBeatNav) { window.__maiknockSyncBeatNav(); }
    scheduleAutoFillOlder(box);
  }

  // 一段的 DOM：分隔线 + 这段的所有消息
  function segmentElement(segment, index, scope) {
    var wrap = document.createElement("div");
    wrap.className = "segment" + (segment.voided ? " is-voided" : "")
      + (segment.kind === "plot" ? " is-plot" : "");
    if (segment.seq !== undefined && segment.seq !== null) {
      wrap.setAttribute("data-seq", String(segment.seq));
    }
    wrap.appendChild(segmentDivider(segment, index, scope));
    // ⚠️ 2026-12-02 用户拍板：时光机剧情段**永远一个气泡**（像第 4 幕那样），
    //    不再「每个换行一个气泡」。账本里仍是一条输入一行消息（投递旁白
    //    也照旧逐条），只在渲染时把本段旁白消息用 \n 拼成一条 —— 气泡 CSS
    //    已是 white-space:pre-wrap，多行自然在同一个泡里换行。
    //    非剧情段（普通台词 / Bot 回复）一律不动。
    // ⚠️ 2026-12-07：重排提到 plot 分支**之前**算 —— 时光机生成的剧情段
    //    才是「图 + 文字」最密集的地方，之前它走 plot 分支（旁白合并）那条路，
    //    完全绕过了重排和「每条带头像」。
    // 2026-12-06：只有这一幕里同时有「图/语音 + 文字」时才重排（让图跟着自己的文），
    // 纯文字幕保持原样，零影响。
    var segMsgs = segment.messages || [];
    var hasMedia = segMsgs.some(isMediaOnlyMessage);
    var hasText = segMsgs.some(function (m) {
      return m && !isMediaOnlyMessage(m)
        && m.speaker_kind !== "narrator" && m.kind !== "narrator";
    });
    var didReorder = hasMedia && hasText;
    var renderList = didReorder ? reorderSegmentMessages(segMsgs) : segMsgs;
    // ⚠️ 2026-12-02 用户拍板：时光机剧情段**永远一个气泡**（像第 4 幕那样），
    //    不再「每个换行一个气泡」。账本里仍是一条输入一行消息（投递旁白
    //    也照旧逐条），只在渲染时把本段旁白消息用 \n 拼成一条 —— 气泡 CSS
    //    已是 white-space:pre-wrap，多行自然在同一个泡里换行。
    //    非剧情段（普通台词 / Bot 回复）一律不动。
    if (segment.kind === "plot") {
      var plotMessages = renderList.filter(function (m) {
        return m && (m.kind === "narrator" || m.speaker_kind === "narrator"
          || String(m.speaker_member_id || "") === "narrator");
      });
      if (plotMessages.length > 1) {
        var first = plotMessages[0];
        var merged = Object.assign({}, first, {
          content: plotMessages.map(function (m) { return String(m.content || ""); }).join("\n")
        });
        // ★ 2026-12-11：旁白是「因」、Bot 回复是「果」——按账本顺序合并泡必须在前。
        //    旧代码把非旁白消息先画、合并泡最后画，理由是「剧情段理论上没有非旁白消息」；
        //    但 Bot 回复会由 collector 按 segment_id 挂回同一剧情段（第一幕注入旁白后
        //    必现）⇒ 回复被画到旁白上面，时间显示也跟着倒挂。
        //    改为按 renderList 的实际顺序输出：走到「第一条旁白」时画合并泡（吸收全部
        //    旁白），其余消息（Bot 回复/其它）保持原位相对顺序 ⇒ 旁白在前、回复在后。
        var mergedDrawn = false;
        renderList.forEach(function (message) {
          if (plotMessages.indexOf(message) >= 0) {
            if (!mergedDrawn) {
              appendMessageRow(wrap, merged, segment.story_offset_sec, didReorder);
              mergedDrawn = true;
            }
            return;
          }
          appendMessageRow(wrap, message, segment.story_offset_sec, didReorder);
        });
        if (!mergedDrawn) {  // 兜底：理论上不会发生（plotMessages 都来自 renderList）
          appendMessageRow(wrap, merged, segment.story_offset_sec, didReorder);
        }
        return wrap;
      }
    }
    renderList.forEach(function (message) {
      // 重排过的组内消息强制不 merged：每条都保留头像，避免 ghost 绿方块
      appendMessageRow(wrap, message, segment.story_offset_sec, didReorder);
    });
    return wrap;
  }

  // 分隔符的日期后缀（2026-12-01 改）：用户要「第 3 幕（2026/12/1）」——
  // 一眼看出这一幕发生在哪一天，而不是只看到幕号。
  // ⚠️ 2026-12-01 二改：日期改为**剧情时间**（时光机里那句「当前剧情时间线」的
  //    年月日），不再是段的真实创建日 —— 时光机跳到「三天后」，日期就该是
  //    三天后。故事时刻 = 段的 created_at + 当前时间线偏移（后端 offset_sec，
  //    由 shell_story_now 现算；跟 relabel 对模型说的同一套口径）。
  //    拿不到偏移（时间线没启用/查询失败）就退回现实日期，不编日期。
  var storyOffsets = {};        // scopeKey → { offset: 秒, fetchedAt: 毫秒 }
  var storyOffsetPending = {};
  var STORY_OFFSET_TTL_MS = 20 * 1000;
  // ★ 2026-12-03 23:39：消息气泡里「角色名后面的时分」也要显示剧情时间，
  //    与幕分隔符日期同源（都是 现实时刻 + 当前流 offset）。messageRow 本身
  //    没有 scope 参数 ⇒ 用这个变量记住当前正在渲染哪条流，渲染入口负责设置。
  var activeClockScope = "group";

  function storyScopeKey(scope) {
    if (scope === "private") {
      return "private:" + (state.currentPeerId || "") + "::" + (state.privateSpeaker || "");
    }
    return "group:" + (state.currentRoomId || "");
  }

  function storyOffsetOf(scope) {
    var hit = storyOffsets[storyScopeKey(scope)];
    return hit ? hit.offset : null;
  }

  // 拉一次当前聊天流的剧情偏移（按流隔离：房间 / 私聊对象 + 我方角色）。
  // TTL 内复用缓存：真实模式每 1s/8s 重绘一次 ⇒ 最多 20s 查一次，不刷爆桥。
  // noRender：切会话时用 —— 偏移照常更新，但别在异步到达后再整屏重绘一次聊天窗
  function ensureStoryOffset(scope, force, noRender) {
    var key = storyScopeKey(scope);
    var params = {};
    if (scope === "private") {
      if (!state.currentPeerId) { return Promise.resolve(null); }
      params.peer_member_id = state.currentPeerId;
      if (state.privateSpeaker) { params.my_member_id = state.privateSpeaker; }
    } else {
      if (!state.currentRoomId) { return Promise.resolve(null); }
      params.room_id = state.currentRoomId;
    }
    var hit = storyOffsets[key];
    if (!force && hit && Date.now() - hit.fetchedAt < STORY_OFFSET_TTL_MS) {
      return Promise.resolve(hit);
    }
    if (storyOffsetPending[key]) { return storyOffsetPending[key]; }
    var task = enqueueQuery("story_now", params).then(function (data) {
      delete storyOffsetPending[key];
      var storyTs = data && data.ok ? Number(data.story_ts) || 0 : 0;
      if (!storyTs) {
        // ★ F-23：force 刷新（时光机刚改过时间）失败时，旧偏移必须作废——
        //   否则界面继续用旧日期，注释承诺的「退回现实时间」根本没发生。
        if (force) {
          delete storyOffsets[key];
          if (state.ready && !noRender && storyScopeKey(scope) === key) {
            renderScope(scope, true);
          }
          showError("剧情时间暂不可用：" +
            (data && data.error ? data.error : "读取失败"));
        }
        return null;
      }
      var offset = storyTs - Date.now() / 1000;
      var changed = !hit || Math.abs(hit.offset - offset) > 1;
      storyOffsets[key] = { offset: offset, fetchedAt: Date.now() };
      // 偏移变了（刚用时光机跳了几天）⇒ 立刻重画一次；首屏渲染前不动
      // （state.ready 在 boot 的首次渲染之后才置 true）。
      if (changed && state.ready && !noRender && storyScopeKey(scope) === key) {
        renderScope(scope, true);
      }
      return storyOffsets[key];
    }, function (error) {
      delete storyOffsetPending[key];
      if (force) {
        delete storyOffsets[key];
        if (state.ready && !noRender && storyScopeKey(scope) === key) {
          renderScope(scope, true);
        }
        showError("剧情时间暂不可用：" +
          (error && error.message ? error.message : "读取失败"));
      }
      return null;
    });
    storyOffsetPending[key] = task;
    return task;
  }

  function storyDate(raw, offset) {
    var m = String(raw || "").match(
      /(\d{4})\D(\d{1,2})\D(\d{1,2})(?:\D+(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?/
    );
    if (!m) { return ""; }
    var ts = new Date(
      +m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0), +(m[6] || 0)
    ).getTime();
    if (offset !== null) { ts += offset * 1000; }
    var d = new Date(ts);
    return d.getFullYear() + "/" + (d.getMonth() + 1) + "/" + d.getDate();
  }

  // 消息行「角色名后面的时分」（message.time = HH:MM:SS，现实时钟）→ 剧情时分。
  // 与 storyDate 同一套 offset：只显示 HH:MM，跨天只取换算后的时分。
  function storyClock(raw, offset) {
    // 2026-12-06：兼容 HH:MM 与 HH:MM:SS（本地消息现在带秒了，老账本还是 HH:MM）
    var m = String(raw || "").match(/(\d{1,2}):(\d{2})(?::(\d{2}))?/);
    if (!m) { return ""; }
    var now = new Date();
    var ts = new Date(now.getFullYear(), now.getMonth(), now.getDate(),
      +m[1], +m[2], +(m[3] || 0), 0).getTime();
    if (offset !== null) { ts += offset * 1000; }
    var d = new Date(ts);
    function pad(v) { return v < 10 ? "0" + v : "" + v; }
    // 2026-12-06：输出时分秒（用户要求）
    return pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  function segmentDate(segment, scope) {
    // ★ 2026-12-04：每幕日期冻结——优先用这一幕创建时存下的偏移；
    //    没存（老数据）才退回「当前流的最新偏移」现算。
    var offset = (segment && typeof segment.story_offset_sec === "number")
      ? segment.story_offset_sec
      : storyOffsetOf(scope);
    var date = storyDate(segment && segment.created_at, offset);
    if (date) { return date; }
    var messages = (segment && segment.messages) || [];
    for (var i = 0; i < messages.length; i += 1) {
      date = storyDate(messages[i] && messages[i].created_at, offset);
      if (date) { return date; }
    }
    return "";
  }

  // 2026-12-24：幕分隔符时间戳的时分秒 = 幕内第一个气泡的时间（与气泡同源的剧情偏移）
  function segmentFirstClock(segment, scope) {
    var offset = (segment && typeof segment.story_offset_sec === "number")
      ? segment.story_offset_sec
      : storyOffsetOf(scope);
    var msgs = (segment && segment.messages) || [];
    for (var i = 0; i < msgs.length; i += 1) {
      var m = msgs[i];
      if (!m) { continue; }
      var clock = storyClock(m.time || m.created_at, offset);
      if (clock) { return clock; }
    }
    return "";
  }

  /* ── 置灰幕「折叠此处」状态（2026-12-04）────────────────────────────
     缓存按「聊天流」绑定，落 localStorage：宿主切走插件页会重建 iframe，
     只放内存的话回来就全展开了（用户明确要求跨切换/重启保留）。
       key   = "group:<room_id>" / "private:<peer>::<my_role>"
       value = 被折叠的段首幕 id 数组
     段首 id 用 seq + created_at（截断不会改它，稳定）。                */
  // ⚠️ 插件 iframe 被宿主沙箱（localStorage / cookie / 父页面全禁，实测 SecurityError）
  //    ⇒ 折叠态只能经 window.maibot 桥落后端账本 meta，才能跨窗口切换和重启保留。
  var voidedFolded = {};
  var foldSaveChain = Promise.resolve();

  function saveVoidedFolded() {
    // 串行化：快速连点时不能让旧快照后到、覆盖掉新状态
    var snapshot = JSON.stringify(voidedFolded);
    foldSaveChain = foldSaveChain.catch(function () {}).then(function () {
      return enqueueAction("save_voided_fold", { state_json: snapshot });
    }).catch(function () { /* 存失败不影响当前折叠交互 */ });
  }

  async function loadVoidedFolded() {
    try {
      var data = await enqueueQuery("voided_fold_get");
      if (data && data.folded && typeof data.folded === "object") {
        voidedFolded = data.folded;
        // 2026-12-24：18禁总阀随折叠态 meta 一起装载
        var mf = voidedFolded[MASTER_NSFW_META_KEY];
        masterNsfwState = !!(Array.isArray(mf) && String(mf[0]) === "1");
        syncMasterNsfwUi();
      }
    } catch (e) { /* 读失败 ⇒ 空态起步，不挡页面渲染 */ }
  }

  function foldStreamKey(scope) {
    if (scope === "private") {
      return "private:" + (state.currentPeerId || "") + "::" + (state.privateSpeaker || "");
    }
    return "group:" + (state.currentRoomId || "");
  }

  function foldRunId(segment) {
    return String(segment && segment.seq || 0) + "@" + String(segment && segment.created_at || "");
  }

  // 段首 = 这一段连续 voided 幕的第一幕（前一幕不是 voided 或已到头）
  function isVoidedRunStart(segments, index) {
    return !!segments[index] && !!segments[index].voided
      && (index === 0 || !segments[index - 1].voided);
  }

  function isVoidedFolded(scope, segment) {
    var list = voidedFolded[foldStreamKey(scope)];
    return !!list && list.indexOf(foldRunId(segment)) >= 0;
  }

  // 2026-12-05：卷闸门动画——消息的「高度 + 透明度」同时过渡，
  // 收起时消息卷起淡出（动画完再重绘），展开时新消息卷落淡入（重绘后播放）。
  // 用 Web Animations API 测量真实高度，避免 CSS max-height 固定值导致长短不一。
  function shutterAnimate(box, startIndex, closing) {
    if (!box || !box.animate) { return Promise.resolve(); }
    var segs = box.querySelectorAll(":scope > .segment");
    var targets = [];
    for (var i = startIndex; i < segs.length; i += 1) {
      var seg = segs[i];
      if (!seg.classList.contains("is-voided")) { break; }
      if (i === startIndex) {
        // 段首：分隔线留着当入口，只卷消息
        Array.prototype.forEach.call(seg.querySelectorAll(":scope > .msg"), function (m) {
          if (m.getBoundingClientRect().height > 0) { targets.push(m); }
        });
      } else {
        // 后续作废幕：整幕卷起（连分隔线）
        if (seg.getBoundingClientRect().height > 0) { targets.push(seg); }
      }
    }
    if (!targets.length) { return Promise.resolve(); }
    var anims = targets.map(function (el) {
      var h = Math.max(1, el.getBoundingClientRect().height);
      var mb = parseFloat(getComputedStyle(el).marginBottom) || 0;
      var frames = closing
        ? [
            { height: h + "px", opacity: 1, marginBottom: mb + "px" },
            { height: "0px", opacity: 0, marginBottom: "0px" }
          ]
        : [
            { height: "0px", opacity: 0, marginBottom: "0px" },
            { height: h + "px", opacity: 1, marginBottom: mb + "px" }
          ];
      el.style.overflow = "hidden";
      var anim = el.animate(frames, {
        duration: 320,
        easing: closing ? "ease-in" : "ease-out",
        fill: closing ? "forwards" : "none"
      });
      return anim.finished.catch(function () {}).then(function () {
        if (!closing) { el.style.overflow = ""; }
      });
    });
    return Promise.all(anims);
  }

  function toggleVoidedFold(scope, segment, anchorBtn, startIndex, wasFolded) {
    var key = foldStreamKey(scope);
    var list = voidedFolded[key] || [];
    var id = foldRunId(segment);
    var at = list.indexOf(id);
    if (at >= 0) { list.splice(at, 1); } else { list.push(id); }
    if (list.length) { voidedFolded[key] = list; } else { delete voidedFolded[key]; }
    saveVoidedFolded();
    // 收起段时把「回到此处」确认气泡一起收掉，别让它挂在被藏起来的幕上
    if (state.truncateTarget && state.truncateTarget.scope === scope) {
      state.truncateTarget = null;
    }
    var box = $(scope === "private" ? "private-timeline" : "timeline");
    // 重绘前抓按钮所在段的分隔线做锚点：折叠/展开后按钮仍在光标下
    captureFoldAnchor(box, anchorBtn);
    renderScope(scope, true);
    // 展开：重绘后新消息卷落淡入
    if (wasFolded) { shutterAnimate(box, startIndex, false); }
    // 重绘会替换按钮 DOM ⇒ 若焦点还挂在上面会丢，补一次归还（自带防霸占）
    focusPrivateText();
  }

  // 流内收敛：只留当前还存在的段首 id（截断/重放后不会攒孤儿 id）
  function pruneVoidedFoldIds(scope, segments) {
    var key = foldStreamKey(scope);
    var list = voidedFolded[key];
    if (!list || !list.length) { return; }
    // 2026-12-24 修复：分页未加载完整时不能把「当前已加载幕」当全集，
    // 否则早于最新页的折叠段首 id 会被误删并写回后端。
    if (scope === "private") {
      var pp = state.privateTimelinePaging
        && state.privateTimelinePaging[privatePairKey(state.currentPeerId, state.privateSpeaker)];
      if (!pp || !pp.initialized || pp.hasMore) { return; }
    } else {
      var rp = state.currentRoomId && state.timelinePaging
        && state.timelinePaging["room:" + state.currentRoomId];
      if (!rp || !rp.initialized || rp.hasMore) { return; }
    }
    var alive = {};
    segments.forEach(function (seg, i) {
      if (isVoidedRunStart(segments, i)) { alive[foldRunId(seg)] = true; }
    });
    var kept = list.filter(function (id) { return !!alive[id]; });
    if (kept.length !== list.length) {
      if (kept.length) { voidedFolded[key] = kept; } else { delete voidedFolded[key]; }
      saveVoidedFolded();
    }
  }

  // 流级收敛：只留当前还活着的聊天流（房间 + 受管 Bot × 我的角色）。
  // 即使某个删除入口漏了显式清理，下次启动也会自动把孤儿 key 扫掉。
  function pruneVoidedFoldStreams() {
    var alive = {};
    (state.rooms || []).forEach(function (r) { alive["group:" + r.room_id] = true; });
    (state.managedBots || []).forEach(function (b) {
      (state.myRoles || []).forEach(function (role) {
        alive["private:" + b.peer_member_id + "::" + role.member_id] = true;
      });
    });
    var changed = false;
    Object.keys(voidedFolded).forEach(function (key) {
      if (key === MASTER_NSFW_META_KEY) { return; }  // 18禁总阀不是聊天流，别被清理
      if (!alive[key]) { delete voidedFolded[key]; changed = true; }
    });
    if (changed) { saveVoidedFolded(); }
  }

  // 显式清理：删除聊天流的功能调它。peer_id/role_id/room_id 缺省 = 通配。
  function clearVoidedFolded(opts) {
    var changed = false;
    Object.keys(voidedFolded).forEach(function (key) {
      if (key.indexOf("group:") === 0) {
        if (opts.scope !== "group") { return; }
        if (opts.room_id && key !== "group:" + opts.room_id) { return; }
      } else {
        if (opts.scope !== "private") { return; }
        var m = /^private:(.*)::(.*)$/.exec(key);
        if (!m) { return; }
        if (opts.peer_id && m[1] !== opts.peer_id) { return; }
        if (opts.role_id && m[2] !== opts.role_id) { return; }
      }
      delete voidedFolded[key];
      changed = true;
    });
    if (changed) { saveVoidedFolded(); }
  }

  // 渲染时把折叠态贴到段 DOM 上：段首收消息，段内整幕隐藏
  function applyVoidedFold(el, segments, index, scope) {
    if (!segments[index] || !segments[index].voided) { return; }
    var start = index;
    while (start > 0 && segments[start - 1].voided) { start -= 1; }
    if (!isVoidedFolded(scope, segments[start])) { return; }
    el.classList.add(index === start ? "is-folded" : "is-fold-hidden");
  }

  // 2026-12-24：只让被点的那一个「回到此处」播放入场淡入，
  // renderScope 重建整条时间线时其余幕的按钮保持原样，不再一起闪
  function fadeInOneJump(scope, index) {
    var box = $(scope === "private" ? "private-timeline" : "timeline");
    var seg = box && box.querySelectorAll(":scope > .segment")[index];
    var btn = seg && seg.querySelector(".beat-jump:not(.beat-fold)");
    if (!btn) { return; }
    btn.classList.add("is-entering");
    setTimeout(function () { btn.classList.remove("is-entering"); }, 300);
  }

  // 2026-12-24：「回到此处」点击淡出（新建节点 + 复用节点共用，
  // 避免 renderSegmentsIntoBox 复用分支把 onclick 覆盖成裸 openTruncateConfirm）
  function bindJumpFade(btn, scope, index) {
    btn.onclick = function () {
      var b = this;
      var cur = state.truncateTarget;
      var closing = cur && cur.scope === scope && cur.index === index;
      b.classList.add("is-fading");   // 跟「收起此处」一样先淡出
      if (closing) { fadeOutTruncateBubble(); }   // 收起时气泡与按钮同步淡出
      setTimeout(function () {
        if (closing) {
          truncateBubbleFading = false;
          state.truncateTarget = null;
          renderScope(scope, true);
        } else {
          openTruncateConfirm(scope, index);
        }
        b.classList.remove("is-fading");
        fadeInOneJump(scope, index);
      }, 150);
    };
  }

  function segmentDivider(segment, index, scope) {
    // 剧情日期要用当前流的偏移（缓存 20s，一次查询管很多次重绘）
    ensureStoryOffset(scope);
    var div = document.createElement("div");
    div.className = "beat-divider"
      + (segment.kind === "plot" ? " is-plot" : "")
      + (segment.voided ? " is-voided" : "")
      // 2026-12-05：段首作废幕会挂「收起/展开此处」按钮，加标记给 CSS 对齐「第N幕」
      + (segment.voided && isVoidedRunStart(segmentsOf(scope), index) ? " has-fold" : "");
    if (segment.seq !== undefined && segment.seq !== null) {
      div.setAttribute("data-seq", String(segment.seq));
    }

    var label = document.createElement("span");
    label.className = "beat-label";
    // ⚠️ 用 appendChild 拼，不能先 textContent 再 += —— 后者会把已经加进去的
    //    日期节点整段清掉（textContent 赋值 = 清空所有子节点）。
    label.appendChild(document.createTextNode("第 " + segment.seq + " 幕"));
    var beatDate = segmentDate(segment, scope);
    if (beatDate) {
      var beatClock = segmentFirstClock(segment, scope);
      var dateTag = document.createElement("span");
      dateTag.className = "beat-date";
      dateTag.textContent = "（" + beatDate + (beatClock ? " " + beatClock : "") + "）";
      label.appendChild(dateTag);
    }
    // 2026-12-04：旁白幕不再显示「 · 剧情」后缀（金色分隔线本身已表示剧情幕）
    // 2026-12-05：分隔符中间不再标「（已作废）」，置灰幕靠金色/灰化本身表达
    div.appendChild(label);

    if (segment.skip) {
      var skip = document.createElement("span");
      skip.className = "beat-skip";
      // ⚠️ 2026-12-02 用户拍板：没选时间（number 缺失 / NaN / ≤0）时只显示
      //    「⏳」，不再露出 NaN 这种术语；有有效数值才拼「+N 单位」。
      var amount = Number(segment.skip.number);
      var unit = String(segment.skip.unit || "").trim();
      skip.textContent = (amount > 0 && isFinite(amount))
        ? ("⏳ +" + segment.skip.number + (unit ? " " + unit : ""))
        : "⏳";
      div.appendChild(skip);
    }

    // ★ 2026-12-04 用户要求：置灰幕段的按钮按「段首 / 段内」分流——
    //    段首（前一幕不是 voided）：「折叠此处 / 展开此处」，带持久化缓存；
    //    段内其他幕：一个按钮都不渲染（原「回到此处」彻底隐藏）。
    //    正常幕：「回到此处」照旧；私聊里对方进群时仍按老规矩隐藏。
    var segs = segmentsOf(scope);
    if (segment.voided) {
      if (isVoidedRunStart(segs, index)) {
        var folded = isVoidedFolded(scope, segment);
        var foldBtn = document.createElement("button");
        foldBtn.type = "button";
        foldBtn.className = "beat-jump beat-fold";
        foldBtn.textContent = folded ? "▼ 展开此处" : "▲ 收起此处";
        // 2026-12-05：去掉悬浮提示——按钮文案已直意，title 反而是干扰
        foldBtn.onclick = function () {
          var btn = this;
          // 2026-12-05：折叠按钮不该抢走「时刻战备」的焦点——
          // 点它时把焦点还给私聊文本框；focusPrivateText 自带防霸占，
          // 若用户已在别的输入框打字则不会抢。
          focusPrivateText();
          btn.classList.add("is-fading");   // 按钮先淡出
          var box = $(scope === "private" ? "private-timeline" : "timeline");
          // 段索引：动画作用范围（从按钮所在段起的连续作废幕）
          var segs = box ? box.querySelectorAll(":scope > .segment") : [];
          var segIndex = Array.prototype.indexOf.call(segs, btn.closest(".segment"));
          if (folded) {
            // 展开：按钮淡出后切换，toggle 内重绘并播放卷落动画
            setTimeout(function () {
              toggleVoidedFold(scope, segment, btn, segIndex, true);
            }, 150);
          } else {
            // 收起：先播消息卷起动画，动画完再切换重绘
            shutterAnimate(box, segIndex, true).then(function () {
              toggleVoidedFold(scope, segment, btn, segIndex, false);
            });
          }
        };
        div.appendChild(foldBtn);
        // 2026-12-05：fold 按钮 absolute 出流后，补一个跟「回到此处」等宽的隐形占位，
        // 让 divider 右侧 flex 结构与普通幕一致 ⇒ 「第N幕」对齐、横线连上不断。
        var spacer = document.createElement("span");
        spacer.className = "beat-spacer";
        spacer.textContent = "↶ 回到此处";
        spacer.setAttribute("aria-hidden", "true");
        div.appendChild(spacer);
      }
    } else if (!(scope === "private" && privateTimeManaged())) {
      // 2026-12-13：私聊里对方入群 OR 我方傀儡角色入群 ⇒ 隐藏「回到此处」
      var jump = document.createElement("button");
      jump.type = "button";
      jump.className = "beat-jump";
      jump.textContent = "↶ 回到此处";
      jump.title = "让剧情回到这里，点击打开详情。";
      bindJumpFade(jump, scope, index);
      div.appendChild(jump);
    }

    return div;
  }

  // 确认气泡挂在对应分隔线的后面
  function renderScope(scope, keepScroll) {
    // 气泡重建已并入 renderTimeline/renderPrivate 末尾 —— 所有重绘路径都能恢复，
    // 不再只靠 renderScope 这一条（轮询的 loadRoomTimeline 直接调 renderTimeline 会冲掉气泡）。
    if (scope === "private") { renderPrivate(keepScroll); } else { renderTimeline(keepScroll); }
  }

  function renderTruncateBubble(scope) {
    if (truncateBubbleFading) { return; }   // 2026-12-24：淡出期间别被轮询/重绘硬复活
    var host = scope === "private" ? $("private-timeline") : $("timeline");
    if (!host) { return; }
    var old = host.querySelector(".truncate-confirm");
    var target = state.truncateTarget;
    if (!target || target.scope !== scope) { if (old) { old.remove(); } return; }

    var segments = segmentsOf(scope);
    var index = target.index;
    if (target.seq !== undefined && target.seq !== null) {
      for (var si = 0; si < segments.length; si += 1) {
        if (String(segments[si] && segments[si].seq) === String(target.seq)) {
          index = si;
          break;
        }
      }
    }
    if (index < 0 || index >= segments.length) {
      state.truncateTarget = null;
      if (old) { old.remove(); }
      return;
    }
    target.index = index;
    var summary = truncateSummary(scope, index);
    if (target.preview && String(target.preview.cutoff) === String(target.seq)) {
      summary = {
        text: formatTruncateSummaryText(
          target.preview.keep, target.preview.voidCount, target.preview.count
        ),
        count: target.preview.count,
        keep: target.preview.keep,
        voidCount: target.preview.voidCount,
        first: target.preview.first,
        last: target.preview.last
      };
    }

    var card = document.createElement("div");
    card.className = "truncate-confirm";
    // 2026-12-07：提示语改成两行，每行一句完整说明（数字仍按当前幕动态算）
    var text = document.createElement("div");
    text.className = "tc-text";
    text.textContent = "「抹除剧情」：" + summary.text
      + "，注意！这会造成麦麦 Bot 不可逆的记忆删除。";
    card.appendChild(text);
    var text2 = document.createElement("div");
    text2.className = "tc-text";
    // ★ 2026-12-13：抹除剧情 = 剧情时间回到**前一幕**（summary.keep = 保留的幕数
    //   = 前一幕的可见序号）。没有前一幕（点的是第一幕）时落回这一幕自己。
    text2.textContent = summary.keep > 0
      ? "「抹除剧情」：剧情时间回到第 " + summary.keep + " 幕，并抹掉这一幕及之后的剧情。"
      : "「抹除剧情」：剧情时间回到这一幕，并抹掉这一幕及之后的剧情。";
    card.appendChild(text2);

    var actions = document.createElement("div");
    actions.className = "tc-actions";
    var ok = document.createElement("button");
    ok.type = "button";
    // 2026-12-06 用户要求：普通灰按钮（跟「添加消息」一样），不再用 danger 红边
    ok.className = "maibot-button maibot-button-plain";
    ok.textContent = "抹除剧情";
    ok.onclick = function () {
      // ★ 2026-12-11 A+B：连点去重 + 点下即收起气泡（cancelTruncate 会保住滚动位置）
      runActionOnce("truncate:" + scope + ":" + index, function () {
        // ★ 2026-12-13：抹除剧情 = 回到**前一幕**的剧情时间（不是这一幕自己的）
        return confirmTruncate(scope, index, { story_landing: "prev" });
      }, cancelTruncate);
    };
    actions.appendChild(ok);
    // ★ 2026-12-04「重放剧情」：抹除 + 把作废段的「我的角色 / 旁白」原文重新投一遍。
    //   用途：想回到这一幕，但懒得把台词再敲一遍。
    //   2026-12-06：外观也改成普通灰按钮（与「抹除剧情」完全一致），不再绿底白字。
    var replay = document.createElement("button");
    replay.type = "button";
    // 与「抹除剧情」同一个 plain 类 ⇒ 形状/底色/边框完全一致
    replay.className = "maibot-button maibot-button-plain";
    replay.setAttribute("data-tc-replay", "1");   // 2026-12-06：禁言变化后统一刷新 disabled
    replay.textContent = "重放剧情";
    // 2026-12-06：全部 Bot 禁言 ⇒ 禁用重放。直接内联判定，不依赖任何辅助函数——
    // 房间 member_ids 里所有 kind==="bot" 的 id，必须全在 muted_member_ids 里。
    var _room = currentRoom();
    var _muted = _room ? (_room.muted_member_ids || []) : [];
    var _botIds = _room ? (_room.member_ids || []).filter(function (id) {
      var m = memberById(id); return m && m.kind === "bot" && !m.puppet;   // 2026-12-12：傀儡不接话
    }) : [];
    var _allMuted = _botIds.length > 0 && _botIds.every(function (id) {
      return _muted.indexOf(id) >= 0 || _muted.indexOf(String(id)) >= 0;
    });
    replay.disabled = _allMuted;
    // ⚠️ 无条件设属性 + 遮罩，确保浏览器层面不可点（光靠 disabled 属性若被覆盖就露馅）
    if (_allMuted) {
      replay.setAttribute("disabled", "disabled");
      // 不用 pointerEvents:none —— 那会让鼠标事件穿透，光标样式失效。
      // 靠 disabled 属性 + 不绑 onclick 已经不能点，这里只管视觉 + 禁止光标。
      replay.style.cursor = "not-allowed";
      replay.style.opacity = ".45";
      replay.onclick = null;
    }
    replay.title = replay.disabled ? "所有 Bot 都已禁言"
      : "抹除剧情后，把这一幕的台词和旁白重新说一遍，让 Bot 重新接话";
    if (!_allMuted) { replay.onclick = function () {
      // ★ 2026-12-11 A+B：连点去重 + 点下即收起气泡。
      //   key 用 replay: 前缀，与内部 confirmTruncate 的 truncate: 分开，避免自锁。
      runActionOnce("replay:" + scope + ":" + index, function () {
        return replayTruncate(scope, index);
      }, function () { cancelTruncate(); });
    }; }
    actions.appendChild(replay);
    var cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "maibot-button";
    cancel.textContent = "取消";
    // 2026-12-06「冻结操作」：冻结时「取消」仍可点（它只是收起气泡，不写数据）
    cancel.setAttribute("data-tc-safe", "1");
    // 走 cancelTruncate()，它会**保住滚动位置**。
    // 之前这里直接调 renderScope(scope)（少了 keepScroll），
    // 结果点一下「取消」时间线就被甩到最底端 —— 看着像"点了就跳走"。
    cancel.onclick = function () { cancelTruncate(); };
    actions.appendChild(cancel);
    card.appendChild(actions);

    // 2026-12-24：预览统计返回时若文案与重放按钮状态都没变，保留原节点，
    // 避免重建气泡打断淡入（视觉上再闪一次）
    var oldReplay = old && old.querySelector("[data-tc-replay]");
    if (old && old.textContent === card.textContent && oldReplay
      && oldReplay.disabled === replay.disabled) { return; }
    if (old) { old.remove(); }

    // 插到第 index 段的分隔线后面
    var wraps = host.querySelectorAll(".segment");
    if (wraps[index]) {
      wraps[index].insertBefore(card, wraps[index].children[1] || null);
    } else {
      host.appendChild(card);
    }
    // 气泡必须看得见：它挂在那一条分隔线下面，
    // 那一条要是落在视口外（或贴着视口下沿），用户就只会觉得"点了没反应"。
    // 只在看不见的时候才动滚动 —— 本来就看得见就一点都不动。
    revealCard(card, host);
    animateBubbleIn(card);     // 2026-12-24：高度 + 透明度平滑展开
    refreshReplayDisabled();   // 2026-12-06：插入 DOM 后再判一次全禁言，防止建按钮时数据还没就绪
  }

  // 把确认气泡挪进时间线的可视区（2026-12-22 二修，彻底重做）
  // 症状：点「回到此处」后气泡有时贴着时间线顶部、按钮被滚出视口 ⇒ 看着像"向上展开"。
  // 根因：旧逻辑以"气泡自身可见"为目标，遇到气泡底部超出视口就往下滚（scrollTop 增大），
  //       把按钮从视口上沿顶出去。按钮在气泡**上方**，两者相距不过几十像素，
  //       任何"往下滚让气泡露出来"的操作都会把按钮顶没。
  // 新策略：以**按钮**为锚，绝不往下滚（scrollTop 只减不增），只把按钮拉回视口上部固定位。
  //   · 按钮在视口上方（被顶没）⇒ 往上滚，把按钮带回距顶 48px；
  //   · 按钮在视口下方且下方空间不够气泡展开 ⇒ 同样往上滚到距顶 48px；
  //   · 按钮已在视口中部且下方空间充足 ⇒ 一动不动，气泡就地向下展开。
  // scrollTop 只减不增 ⇒ 内容只会下移、气泡只会往**下**走，绝不会"向上跑"。
  function revealCard(card, host) {
    var hostRect = host.getBoundingClientRect();
    var wrap = card.parentNode;
    var btn = wrap ? wrap.querySelector(".beat-jump:not(.beat-fold)") : null;
    var ANCHOR = 48;   // 按钮锚定在视口顶部往下 48px —— 气泡有足够空间在下方展开
    if (!btn) {
      // 兜底（气泡被插到 host 末尾）：只往上滚让气泡顶部进入视口，绝不往下滚
      var r = card.getBoundingClientRect();
      if (r.top < hostRect.top) { host.scrollTop += r.top - hostRect.top - 8; }
      return;
    }
    var br = btn.getBoundingClientRect();
    var top = br.top - hostRect.top;
    // 只处理"按钮贴顶 / 被顶出视口"：scrollTop 只减不增 ⇒ 内容只下移、气泡只往下走。
    // 按钮在视口下方时**刻意不滚** —— 往下滚（scrollTop 增大）会把内容整体上移，
    // 那正是用户看到的"向上跑"。此时气泡在按钮下方，用户自己滚一下即可看到。
    if (top < ANCHOR) {
      host.scrollTop += top - ANCHOR;   // 负数：内容下移，按钮回到距顶 48px
    }
  }

  // 注：旧版这里还有个 beatDivider(seq)，它调用的 jumpToBeat 从来没定义过，
  // 而且整段代码没有任何地方调用（真正在用的是 segmentDivider）——
  // 属于死代码，已删，免得以后有人误调它直接炸 ReferenceError。

  // ⚠️ 页面→宿主的**全量串行队列**（2026-12-01 二修）：宿主 WebUI 桥对同一插件
  //    只放行 2 个并发请求（桥 pending>=2 抛「Two requests are already
  //    running」、网关 _inflight>=2 回 429）。
  //    原来只有语音/大媒体分片走这条队，bootstrap / timeline / private_threads /
  //    errors / bot_status 仍是直达 ⇒ 图片分片的请求在页面刚打开时抢不到槽位，
  //    被拒后气泡退回 `[图片：…]` 文本，要等下一次时间线变化才重绘。
  //    ⇒ 现在**所有**页面查询都走这一条队，任一时刻最多 1 个在途请求。
  // ★ 2026-12-18：**action 也必须走同一条队**。原来 ~50 处 window.maibot.action
  //    是直达、不走队列：页面只要「队列里一个查询在飞 + 一个直达 action 在飞」
  //    就占满了桥的 2 个槽（实测每 8 秒后台刷新都会出现：save_unread 与
  //    private_timeline_consistent 同时 START），此时用户点开关/按钮发出的第 3 个
  //    请求会被桥直接拒掉：Two requests are already running。
  //    ⇒ 统一入口 maibotCall(kind, ...)：查询与动作共用一条串行队列；万一仍被
  //    桥/宿主并发上限拒掉，短暂退避重试（120/240/360ms），不把错误甩给用户。
  // 2026-12-24 P0-2：记录队列里尚未完成的调用数，后台刷新遇忙主动让路，
  // 不跟用户操作/媒体分片抢桥槽。
  window.maibotQueueBusy = function () {
    return (window.__maiknockPendingCalls || 0) > 0;
  };
  // 2026-12-24 P0-2/P2-3：显式优先级队列（用户动作/媒体分片高，普通查询中；
  // 同一优先级按入队顺序），并统一记录请求耗时/失败统计（__maiknockReqStats）。
  var maibotQueue = [];
  var maibotRunning = false;
  var maibotSeq = 0;
  window.__maiknockReqStats = window.__maiknockReqStats || {
    total: 0, failures: 0, retries: 0, calls: {}, recentFailures: []
  };
  // 2026-12-24 P2-3：设置页「请求统计（调试）」渲染（只读，展示最近接口耗时与失败）。
  function renderReqStatsPanel() {
    var el = $("req-stats-body");
    if (!el) { return; }
    var stats = window.__maiknockReqStats || { total: 0, failures: 0, retries: 0, calls: {}, recentFailures: [] };
    var lines = ["总请求 " + stats.total + "，失败 " + stats.failures
      + "，并发重试 " + (stats.retries || 0)];
    var names = Object.keys(stats.calls || {});
    names.sort(function (a, b) {
      var ta = (stats.calls[a] && stats.calls[a].totalMs) || 0;
      var tb = (stats.calls[b] && stats.calls[b].totalMs) || 0;
      if (tb !== ta) { return tb - ta; }
      return String(a).localeCompare(String(b));
    });
    names.slice(0, 20).forEach(function (name) {
      var s = stats.calls[name] || {};
      lines.push(name + "：次数 " + (s.count || 0) + "，失败 " + (s.failures || 0)
        + "，重试 " + (s.retries || 0)
        + "，最近 " + (s.lastMs || 0) + "ms，最大 " + (s.maxMs || 0)
        + "ms，累计 " + (s.totalMs || 0) + "ms");
    });
    var recent = (stats.recentFailures || []).slice(-8).reverse();
    if (recent.length) {
      lines.push("最近失败：");
      recent.forEach(function (f) {
        var d = new Date(Number(f.at) || 0);
        function pad(v) { return v < 10 ? "0" + v : "" + v; }
        lines.push("  [" + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":"
          + pad(d.getSeconds()) + "] " + String(f.name || "") + "：" + String(f.error || ""));
      });
    }
    el.textContent = lines.join("\n");
  }
  window.__maiknockRenderReqStats = renderReqStatsPanel;

  function noteReqStat(entry, ok, error) {
    var stats = window.__maiknockReqStats;
    if (!stats) { return; }
    var name = entry.name || "?";
    var elapsed = Math.max(0, Date.now() - entry.startedAt);
    var s = stats.calls[name] || (stats.calls[name] = {
      count: 0, failures: 0, retries: 0, totalMs: 0, maxMs: 0, lastMs: 0
    });
    stats.total += 1;
    s.count += 1;
    s.lastMs = elapsed;
    s.totalMs += elapsed;
    if (elapsed > s.maxMs) { s.maxMs = elapsed; }
    var retriesNow = Number(entry.retries) || 0;
    if (retriesNow) {
      stats.retries = (stats.retries || 0) + retriesNow;
      s.retries = (s.retries || 0) + retriesNow;
    }
    if (!ok) {
      stats.failures += 1;
      s.failures += 1;
      var msg = String((error && error.message) || error || "失败");
      stats.recentFailures.push({
        name: name, at: Date.now(), ms: elapsed, error: msg.slice(0, 200)
      });
      if (stats.recentFailures.length > 20) {
        stats.recentFailures.splice(0, stats.recentFailures.length - 20);
      }
    }
  }
  function maibotCall(kind, name, args, opts) {
    var priority = 1;
    if (opts && typeof opts.priority === "number") { priority = opts.priority; }
    else if (kind === "action" || name === "media_chunk") { priority = 2; }
    window.__maiknockPendingCalls = (window.__maiknockPendingCalls || 0) + 1;
    var startedAt = Date.now();
    return new Promise(function (resolve, reject) {
      var entry = {
        priority: priority, seq: ++maibotSeq, kind: kind, name: String(name || ""),
        args: args, startedAt: startedAt, resolve: resolve, reject: reject
      };
      var idx = maibotQueue.length;
      for (var i = 0; i < maibotQueue.length; i += 1) {
        if (maibotQueue[i].priority < priority) { idx = i; break; }
      }
      maibotQueue.splice(idx, 0, entry);
      pumpMaibotQueue();
    });
  }
  function pumpMaibotQueue() {
    if (maibotRunning || !maibotQueue.length) { return; }
    maibotRunning = true;
    var entry = maibotQueue.shift();
    var attempt = 0;
    function once() {
      var bridge = window.maibot;
      var call = entry.kind === "action"
        ? bridge.action(entry.name, entry.args)
        : bridge.query(entry.name, entry.args);
      return call.then(function (result) {
        // 2026-12-24 P0-1：后端响应体积守卫拦下大响应 ⇒ 当请求失败处理，
        // 让调用方保留旧数据并显示友好提示（不再让宿主序列化后直接 502）。
        if (result && result.ok === false && result.code === "response_too_large") {
          var tooBig = new Error(result.error || "响应内容过大，请使用分页查看或保存到本地导出");
          tooBig.code = result.code;
          throw tooBig;
        }
        return result;
      }).catch(function (error) {
        var msg = String((error && error.message) || error || "");
        if (attempt < 3
            && (msg.indexOf("Two requests are already running") >= 0
              || msg.indexOf("Concurrency limit reached") >= 0)) {
          attempt += 1;
          entry.retries = (Number(entry.retries) || 0) + 1;
          return new Promise(function (resolve) { setTimeout(resolve, 120 * attempt); }).then(once);
        }
        throw error;
      });
    }
    once().then(function (value) {
      noteReqStat(entry, true, null);
      window.__maiknockPendingCalls = Math.max(0, (window.__maiknockPendingCalls || 1) - 1);
      maibotRunning = false;
      entry.resolve(value);
      pumpMaibotQueue();
    }, function (error) {
      noteReqStat(entry, false, error);
      window.__maiknockPendingCalls = Math.max(0, (window.__maiknockPendingCalls || 1) - 1);
      maibotRunning = false;
      entry.reject(error);
      pumpMaibotQueue();
    });
  }
  function enqueueQuery(name, args, opts) { return maibotCall("query", name, args, opts); }
  function enqueueAction(name, args, opts) { return maibotCall("action", name, args, opts); }

  // 2026-12-23：网页按钮调 LLM 统一走后台任务 + 轮询。
  // 宿主 WebUI action/query 网关硬超时 10 秒，LLM 常需 11~40 秒 ⇒ 点下立刻拿
  // job_id，后台跑原函数，页面每 0.6 秒查一次状态；不动宿主、不改原业务函数。
  // 返回原业务结果对象（ok/text 或 success/prompt 口径保持原样）。
  async function runLlmJob(kind, args) {
    var started = await enqueueAction("llm_job_start", {
      kind: kind, payload: JSON.stringify(args || {})
    });
    if (!started || !started.ok) {
      throw new Error((started && started.error) || "发起任务失败");
    }
    var jobId = String(started.job_id || "");
    if (!jobId) { throw new Error("后端未返回任务编号"); }
    var deadline = Date.now() + 150000;
    while (true) {
      if (Date.now() > deadline) { throw new Error("任务等待超时，请稍后重试"); }
      await new Promise(function (r) { setTimeout(r, 600); });
      var st = await enqueueAction("llm_job_status", { job_id: jobId });
      if (!st || !st.ok) { throw new Error((st && st.error) || "查询任务状态失败"); }
      if (st.status === "done") { return st.result || {}; }
      if (st.status === "failed") { throw new Error(st.error || "生成失败"); }
    }
  }

  function enqueueVoiceFetch(voiceId) {
    return enqueueQuery("voice", { voice_id: voiceId });
  }

  // 2026-12-24：媒体缓存加朴素 LRU + 字符上限（默认约 64M 字符），防止长会话
  // 累积大量 data URI 把页面内存撑爆；命中/未命中/淘汰计数挂在
  // window.__maiknockMediaCacheStats 便于观测。
  var MEDIA_CACHE_MAX_CHARS = 64 * 1024 * 1024;

  function mediaCacheState() {
    var cache = window.__maiknockMediaCache;
    if (!cache || typeof cache !== "object") {
      cache = {};
      window.__maiknockMediaCache = cache;
    }
    var state = window.__maiknockMediaCacheState;
    if (!state || state.cache !== cache) {
      state = {
        cache: cache,
        lru: new Map(),
        sizes: Object.create(null),
        chars: 0,
        hits: 0,
        misses: 0,
        evictions: 0
      };
      Object.keys(cache).forEach(function (key) {
        var value = cache[key];
        if (typeof value !== "string" || !value) { return; }
        state.lru.set(key, true);
        state.sizes[key] = value.length;
        state.chars += value.length;
      });
      window.__maiknockMediaCacheState = state;
    }
    return state;
  }

  function syncMediaCacheStats(state) {
    window.__maiknockMediaCacheStats = {
      hits: state.hits,
      misses: state.misses,
      evictions: state.evictions,
      entries: state.lru.size,
      chars: state.chars,
      limit: MEDIA_CACHE_MAX_CHARS
    };
  }

  function mediaCacheGet(ref) {
    if (!ref) { return ""; }
    var state = mediaCacheState();
    var hit = Object.prototype.hasOwnProperty.call(state.cache, ref) ? state.cache[ref] : "";
    if (typeof hit !== "string" || !hit) {
      state.misses += 1;
      syncMediaCacheStats(state);
      return "";
    }
    state.hits += 1;
    if (state.sizes[ref] === undefined) {
      state.sizes[ref] = hit.length;
      state.chars += hit.length;
    }
    state.lru.delete(ref);
    state.lru.set(ref, true);
    syncMediaCacheStats(state);
    return hit;
  }

  function mediaCacheSet(ref, uri) {
    if (!ref || typeof uri !== "string" || !uri) { return; }
    if (uri.length > MEDIA_CACHE_MAX_CHARS) { return; }
    var state = mediaCacheState();
    if (Object.prototype.hasOwnProperty.call(state.cache, ref)) {
      state.chars -= (state.sizes[ref] !== undefined
        ? state.sizes[ref] : String(state.cache[ref] || "").length);
      if (state.chars < 0) { state.chars = 0; }
    }
    state.cache[ref] = uri;
    state.sizes[ref] = uri.length;
    state.chars += uri.length;
    state.lru.delete(ref);
    state.lru.set(ref, true);
    while (state.chars > MEDIA_CACHE_MAX_CHARS && state.lru.size > 0) {
      var oldest = state.lru.keys().next().value;
      if (oldest === ref && state.lru.size === 1) { break; }
      state.lru.delete(oldest);
      if (Object.prototype.hasOwnProperty.call(state.cache, oldest)) {
        state.chars -= (state.sizes[oldest] !== undefined
          ? state.sizes[oldest] : String(state.cache[oldest] || "").length);
        delete state.cache[oldest];
      }
      delete state.sizes[oldest];
      if (state.chars < 0) { state.chars = 0; }
      state.evictions += 1;
    }
    syncMediaCacheStats(state);
  }

  // ⚠️ 大媒体分片拼装（2026-11-29）：emoji_ref / voice_ref 指向的媒体按片取回
  //    整串 data URI（每片独立落在宿主 512 KiB JSON 预算内，整段塞会报
  //    「JSON 超过 512 KiB」）。结果缓存，翻页/重绘不重复取。
  function resolveMedia(ref, chunks) {
    var cached = mediaCacheGet(ref);
    if (cached) { return Promise.resolve(cached); }
    var pending = window.__maiknockMediaPending || (window.__maiknockMediaPending = {});
    if (pending[ref]) { return pending[ref]; }
    var total = Math.max(1, chunks | 0);
    var parts = [];
    var chain = Promise.resolve();
    for (var i = 0; i < total; i += 1) {
      (function (idx) {
        chain = chain.then(function () {
          return enqueueQuery("media_chunk", { media_id: ref, index: idx }).then(function (res) {
            if (!res || !res.ok || typeof res.data !== "string") {
              throw new Error("媒体分片取回失败: " + ref + "#" + idx);
            }
            parts[idx] = res.data;
          });
        });
      })(i);
    }
    var task = chain.then(function () {
      var uri = parts.join("");
      mediaCacheSet(ref, uri);
      delete pending[ref];
      return uri;
    }, function (err) {
      delete pending[ref];
      throw err;
    });
    pending[ref] = task;
    return task;
  }

  // ⚠️ 分片大图的重试与占位（2026-12-01）：页面刚打开时 boot() 会并行拉
  //    timeline / private_threads，和图片分片抢宿主桥的并发槽 ⇒ 分片被拒。
  //    旧逻辑被拒后直接把气泡改成 message.content（[图片：…]）且**不再重试**，
  //    要等下一次时间线变化才重绘。这里退避重试 3 次；仍失败给一个可点提示。
  // 2026-12-24：缩略图也按引用传（emoji_thumb_ref=thumb:<message_id>），先经
  // media_chunk 取缩略图显示，滚到可见再按 emoji_ref 取原图；响应里不再有内联图片。
  function loadChunkedImage(pic, bubble, message, ref, chunks, isEmojiPic) {
    var cachedFull = ref ? mediaCacheGet(ref) : "";
    if (cachedFull) {
      pic.__fullUri = cachedFull;
      pic.src = cachedFull;
      return;
    }
    function showThumbOnly(uri) {
      pic.src = uri;
      pic.__fullUri = uri;            // 查看器先用小图秒开，随后异步补原图
      pic.__thumbOnly = true;
      pic.__fullRef = ref;
      pic.__fullChunks = chunks;
      // 2026-12-20：滚到可见才自动补原图，不一口气全拉。
      // 此刻 img 还没插进时间线，closest() 找不到容器 ⇒ 等下一帧再注册观察器。
      setTimeout(function () { observeThumb(pic); }, 0);
    }
    // 兼容旧后端/旧缓存：内联小图仍在 emoji_thumb（新后端不再下发）
    var inlineThumb = String((message && message.emoji_thumb) || "");
    if (inlineThumb.indexOf("data:image/") === 0) {
      showThumbOnly(inlineThumb);
      return;
    }
    var thumbRef = String((message && message.emoji_thumb_ref) || "");
    var thumbChunks = (message && message.emoji_thumb_chunks) | 0;
    var cachedThumb = thumbRef ? mediaCacheGet(thumbRef) : "";
    if (cachedThumb) {
      showThumbOnly(cachedThumb);
      return;
    }
    var attempt = 0;
    var thumbFailed = false;
    var hint = null;
    var hintTimer = null;
    pic.style.visibility = "hidden";   // 没小图也别闪破图图标 + alt 文字

    function ensureHint() {
      if (hint || hintTimer) { return; }
      // 延迟出提示：按片取很快时压根不用看见「加载中」
      hintTimer = setTimeout(function () {
        hintTimer = null;
        if (hint || !pic.isConnected) { return; }
        hint = document.createElement("span");
        hint.className = "media-hint";
        hint.textContent = "图片加载中…";
        bubble.appendChild(hint);
      }, 600);
    }

    function clearHint() {
      if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
      if (hint) { hint.remove(); hint = null; }
    }

    function showRetry() {
      if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
      if (!hint && pic.isConnected) {
        hint = document.createElement("span");
        hint.className = "media-hint";
        bubble.appendChild(hint);
      }
      if (!hint) { return; }
      hint.classList.add("is-retry");
      hint.textContent = "图片加载失败，点此重试";
      hint.title = String(message.content || "");
      hint.onclick = function () {
        hint.classList.remove("is-retry");
        hint.textContent = "图片加载中…";
        attempt = 0;
        thumbFailed = false;
        startLoad();
      };
    }

    function tryLoadFull() {
      attempt += 1;
      ensureHint();
      resolveMedia(ref, chunks).then(function (uri) {
        if (!pic.isConnected) { return; }
        pic.__fullUri = uri;
        pic.src = uri;
        pic.style.visibility = "";
        pic.alt = isEmojiPic ? "表情包" : "图片";
        clearHint();
      }, function () {
        if (!pic.isConnected) { return; }
        if (attempt < 3) { setTimeout(tryLoadFull, attempt * 600); }
        else { showRetry(); }
      });
    }

    function tryLoadThumb() {
      attempt += 1;
      ensureHint();
      resolveMedia(thumbRef, thumbChunks).then(function (uri) {
        if (!pic.isConnected) { return; }
        showThumbOnly(uri);
        pic.style.visibility = "";
        pic.alt = isEmojiPic ? "表情包" : "图片";
        clearHint();
      }, function () {
        if (!pic.isConnected) { return; }
        if (attempt < 3) { setTimeout(tryLoadThumb, attempt * 600); }
        else {
          // 缩略图取不到 ⇒ 退回原图分片路径（图仍能显示）
          thumbFailed = true;
          attempt = 0;
          tryLoadFull();
        }
      });
    }

    function startLoad() {
      if (thumbRef && !thumbFailed) { tryLoadThumb(); }
      else { tryLoadFull(); }
    }

    startLoad();
  }

  // 2026-12-20：可见即加载 —— 只对滚到的图片发分片请求，避免聊天记录变多时被
  // 一堆原图请求堵死。观察器分别挂在群聊 #timeline / 私聊 #private-timeline 这两个
  // 真正滚动的容器上（不是整页），rootMargin 80px 只预加载上下一点点。
  // 失败静默（小图继续显示），加载成功就取消观察，之后翻页/重开直接命中缓存。
  var __thumbObservers = null;
  var __thumbObserved = [];
  function unobserveThumb(pic) {
    if (!pic) { return; }
    var at = __thumbObserved.indexOf(pic);
    if (at >= 0) { __thumbObserved.splice(at, 1); }
    if (!__thumbObservers) { return; }
    for (var i = 0; i < __thumbObservers.length; i += 1) {
      if (!__thumbObservers[i]) { continue; }
      try { __thumbObservers[i].unobserve(pic); } catch (e) {}
    }
  }
  function observeThumb(pic) {
    if (!pic || !pic.__thumbOnly || typeof IntersectionObserver === "undefined") { return; }
    var host = pic.closest("#timeline, #private-timeline");
    if (!host) { return; }
    if (!__thumbObservers) {
      __thumbObservers = ["timeline", "private-timeline"].map(function (id) {
        var box = $(id);
        if (!box) { return null; }
        var obs = new IntersectionObserver(function (entries) {
          var ready = [];
          for (var i = 0; i < entries.length; i += 1) {
            if (entries[i].isIntersecting) { ready.push(entries[i].target); }
          }
          // 错开 200ms 入队：快速划过多张图时不会一口气把分片请求全塞进串行队列
          for (var j = 0; j < ready.length; j += 1) {
            (function (target, delay) {
              setTimeout(function () {
                if (!target.isConnected || !target.__thumbOnly) { return; }
                // 复查：延迟期间已经滚出去的图不再加载，继续留小图
                var r = target.getBoundingClientRect();
                var br = box.getBoundingClientRect();
                if (r.bottom < br.top - 80 || r.top > br.bottom + 80) { return; }
                try { obs.unobserve(target); } catch (e) {}
                ensureFullImage(target);
              }, delay);
            })(ready[j], j * 200);
          }
        }, { root: box, rootMargin: "80px 0px", threshold: 0.01 });
        return obs;
      });
    }
    var obs = host.id === "private-timeline" ? __thumbObservers[1] : __thumbObservers[0];
    if (!obs) { return; }
    // 重绘后旧 img 节点已脱离 DOM，但观察器仍持有它们 ⇒ 顺手清掉，避免长会话累积
    for (var k = __thumbObserved.length - 1; k >= 0; k -= 1) {
      var stale = __thumbObserved[k];
      if (stale.isConnected) { continue; }
      for (var m = 0; m < __thumbObservers.length; m += 1) {
        if (!__thumbObservers[m]) { continue; }
        try { __thumbObservers[m].unobserve(stale); } catch (e) {}
      }
      __thumbObserved.splice(k, 1);
    }
    if (__thumbObserved.indexOf(pic) < 0) {
      obs.observe(pic);
      __thumbObserved.push(pic);
    }
  }

  // 2026-12-20：气泡是小图时，点开放大后才按片取原图；取回后：
  // ① 换掉查看器大图（不打断缩放/拖动）；② 把气泡也换成原图并清掉小图标记，
  // 后续翻页/重复打开直接命中缓存，不再走桥。失败静默（小图仍可看）。
  function ensureFullImage(pic) {
    if (!pic || !pic.__thumbOnly) { return Promise.resolve(); }
    var ref = pic.__fullRef || "";
    var chunks = pic.__fullChunks || 1;
    var cached = ref ? mediaCacheGet(ref) : "";
    if (cached) {
      pic.src = cached;
      pic.__fullUri = cached;
      delete pic.__thumbOnly;
      unobserveThumb(pic);
      return Promise.resolve();
    }
    return resolveMedia(ref, chunks).then(function (uri) {
      pic.src = uri;
      pic.__fullUri = uri;
      delete pic.__thumbOnly;
      unobserveThumb(pic);
      var v = __imgViewer;
      if (v && !v.hidden && v.__currentPic === pic && v.__big) { v.__big.src = uri; }
    }, function () {});
  }

  // ⚠️ 图片查看器（2026-11-29）：对齐宿主私聊的点图放大。单例 DOM，首次
  //    打开才建；关闭不销毁，翻页/重绘复用。
  //    官方能力一一对应：「保存图片」（下载 data URI，图标=宿主 lucide download
  //    素材）、× / ESC / 点遮罩关闭、滚轮缩放（锚定光标，光标下内容不动）、
  //    拖动平移、双击还原、翻上一张/下一张（←/→ 键或两侧大箭头钮，
  //    翻的范围=当前聊天窗口内的图片消息——群聊/私聊互不串台，用户发的图走同一渲染器一并可翻）。
  //    缩略图 URI 挂在 img.__fullUri（分片拼回后才有整串），切换用它取原图。
  var __imgViewer = null;
  function openImageViewer(pic, opts) {
    opts = opts || {};
    var srcUri = String((pic && pic.__fullUri) || "");
    var uriOk = srcUri.indexOf("data:image/") === 0 || (!!opts.allowBlob && srcUri.indexOf("blob:") === 0);
    if (!pic || !uriOk) { return; }
    var v = __imgViewer;
    if (!v) {
      v = document.createElement("div");
      v.className = "img-viewer";
      v.hidden = true;

      var saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "img-viewer-save";
      // 图标直接搬宿主 dashboard 的 lucide download 素材（download-DgKjYMGz.js
      // 三条 path 原样照抄，尺寸对齐宿主 h-4 w-4）——原来用文字「↓」跟汉字
      // 基线对不齐（用户 2026-11-29 反馈「都不在一行」），描边图标走 flex gap
      // 自然对齐。纯装饰，下载逻辑不变。
      saveBtn.innerHTML =
        '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor"' +
        ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<path d="M12 15V3"></path>' +
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>' +
        '<path d="m7 10 5 5 5-5"></path>' +
        "</svg><span>保存图片</span>";

      var copyPromptBtn = document.createElement("button");
      copyPromptBtn.type = "button";
      copyPromptBtn.className = "img-viewer-save";
      copyPromptBtn.style.left = "148px";
      copyPromptBtn.textContent = "复制提示词";
      copyPromptBtn.hidden = true;
      copyPromptBtn.addEventListener("click", function () {
        var promptText = String(v.__currentPic && v.__currentPic.__prompt || "");
        if (!promptText) { return; }
        var area = document.createElement("textarea");
        area.value = promptText;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.left = "-9999px";
        document.body.appendChild(area);
        area.focus();
        area.select();
        var copied = false;
        try { copied = document.execCommand("copy"); } catch (error) { copied = false; }
        document.body.removeChild(area);
        if (copied) {
          var oldText = copyPromptBtn.textContent;
          copyPromptBtn.textContent = "已复制";
          setTimeout(function () { copyPromptBtn.textContent = oldText; }, 1500);
        } else {
          copyPromptBtn.textContent = "复制失败";
          setTimeout(function () { copyPromptBtn.textContent = "复制提示词"; }, 1500);
        }
      });

      var stage = document.createElement("div");
      stage.className = "img-viewer-stage";
      var big = document.createElement("img");
      big.className = "img-viewer-img";
      big.alt = "图片预览";
      stage.appendChild(big);

      // 翻页钮（2026-11-29）：左右大箭头（内联 SVG 折线，不挂汉字）。
      // 显隐由 syncNav 按「有没有上一张/下一张」控制，与 ←/→ 键同走 gotoRel。
      var mkNavBtn = function (isPrev) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "img-viewer-nav " + (isPrev ? "img-viewer-nav-prev" : "img-viewer-nav-next");
        b.title = isPrev ? "上一张" : "下一张";
        b.setAttribute("aria-label", b.title);
        b.innerHTML =
          '<svg viewBox="0 0 24 24" width="56" height="56" fill="none" stroke="currentColor"' +
          ' stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">' +
          (isPrev
            ? '<polyline points="15 18 9 12 15 6"></polyline>'
            : '<polyline points="9 18 15 12 9 6"></polyline>') +
          "</svg>";
        return b;
      };
      var prevBtn = mkNavBtn(true);
      var nextBtn = mkNavBtn(false);

      // 2026-12-07：保存结果提示条（绿/红底，从按钮右侧滑出，常驻）
      var saveToast = document.createElement("div");
      saveToast.className = "img-viewer-toast";
      saveToast.hidden = true;

      v.appendChild(saveBtn);
      v.appendChild(copyPromptBtn);
      v.__copyPromptBtn = copyPromptBtn;
      v.__saveBtn = saveBtn;   // 2026-12-07：打开时按图片来源控制显隐
      v.appendChild(saveToast);
      v.__saveToast = saveToast;
      v.appendChild(prevBtn);
      v.appendChild(nextBtn);
      v.appendChild(stage);
      document.body.appendChild(v);

      // 变换状态（缩放/平移），全部落在 big 的 transform 上
      var view = { scale: 1, x: 0, y: 0, drag: false, lastX: 0, lastY: 0 };
      var applyView = function () {
        big.style.transform = "translate(" + view.x + "px, " + view.y + "px) scale(" + view.scale + ")";
        big.classList.toggle("is-grabbable", view.scale > 1);
      };
      var resetView = function () {
        view.scale = 1; view.x = 0; view.y = 0;
        applyView();
      };
      var closeViewer = function () {
        v.hidden = true;
        resetView();
      };

      // 滚轮缩放（锚定光标：光标下那点图像内容钉在原地，钳 0.2×–8×）；
      // preventDefault 防页面跟着滚
      stage.addEventListener("wheel", function (ev) {
        if (v.hidden) { return; }
        ev.preventDefault();
        var factor = ev.deltaY < 0 ? 1.15 : 1 / 1.15;
        var next = Math.min(8, Math.max(0.2, view.scale * factor));
        // 指针锚定：t' = a - (a - t)·(s'/s)，a = 指针相对**版面中心**的偏移。
        // ⚠️ getBoundingClientRect 是「变换后」的盒子，中心 = 版面中心 + 平移量
        //    ⇒ 必须扣掉 view.x/y 才还原版面中心（2026-11-29 修：漏扣时首次
        //    缩放正常，但 t≠0 后每次误差 t·(s'/s-1)，越滚越往中心漂——用户
        //    反馈「只有一处地方放大」就是它）。
        var rect = big.getBoundingClientRect();
        var anchorX = ev.clientX - (rect.left + rect.width / 2 - view.x);
        var anchorY = ev.clientY - (rect.top + rect.height / 2 - view.y);
        view.x = anchorX - (anchorX - view.x) * (next / view.scale);
        view.y = anchorY - (anchorY - view.y) * (next / view.scale);
        view.scale = next;
        applyView();
      }, { passive: false });

      // 拖动平移（缩放到 >1 才给抓手光标；按住即拖，跟手不丢）
      big.addEventListener("pointerdown", function (ev) {
        if (v.hidden) { return; }
        view.drag = true;
        view.lastX = ev.clientX;
        view.lastY = ev.clientY;
        big.classList.add("is-grabbing");
        big.setPointerCapture(ev.pointerId);
      });
      big.addEventListener("pointermove", function (ev) {
        if (!view.drag) { return; }
        view.x += ev.clientX - view.lastX;
        view.y += ev.clientY - view.lastY;
        view.lastX = ev.clientX;
        view.lastY = ev.clientY;
        applyView();
      });
      var endDrag = function (ev) {
        if (!view.drag) { return; }
        view.drag = false;
        big.classList.remove("is-grabbing");
        try { big.releasePointerCapture(ev.pointerId); } catch (e) { /* 指针已抬走 */ }
      };
      big.addEventListener("pointerup", endDrag);
      big.addEventListener("pointercancel", endDrag);

      // 双击还原（官方：双击还原）
      big.addEventListener("dblclick", function (ev) {
        ev.preventDefault();
        resetView();
      });

      // 2026-12-07：显示保存结果 —— 绿/红底白字，从按钮右侧滑出，常驻不自动消失。
      // 每次新结果都重放动画（移除 class → 强制 reflow → 加回）。
      var showSaveToast = function (ok, text) {
        saveToast.textContent = text;
        saveToast.className = "img-viewer-toast " + (ok ? "is-ok" : "is-err");
        saveToast.hidden = false;
        void saveToast.offsetWidth;   // 强制 reflow 让动画重放
        saveToast.classList.add("slide-in");
      };
      v.__hideSaveToast = function () {
        saveToast.hidden = true;
        saveToast.classList.remove("slide-in");
      };

      // 2026-12-07：保存走后端 —— 宿主 iframe 没有 allow-downloads，
      // <a download> 被静默拦掉；args JSON 上限 65536 ⇒ 按 60000 字符分片
      // （同发图 pushUpload），最后一片后端落盘。target_dir 跟随导出弹窗全局路径。
      saveBtn.addEventListener("click", async function () {
        // 2026-12-20：小图查看器里点保存 —— 先等原图拼回，别把缩略图存下去
        if (v.__currentPic && v.__currentPic.__thumbOnly) {
          saveBtn.disabled = true;
          await ensureFullImage(v.__currentPic);
          saveBtn.disabled = false;
        }
        var uri = String(big.src || "");
        if (uri.indexOf("data:image/") !== 0) { return; }
        var CHUNK = 60000;
        var uid = "save-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8);
        var total = Math.max(1, Math.ceil(uri.length / CHUNK));
        var dir = state.exportTargetDir || "";
        saveBtn.disabled = true;
        var oldLabel = saveBtn.querySelector("span");
        if (oldLabel) { oldLabel.textContent = "保存中…"; }
        try {
          var result = null;
          for (var i = 0; i < total; i += 1) {
            result = await enqueueAction("save_image", {
              upload_id: uid,
              index: i,
              total: total,
              chunk: uri.slice(i * CHUNK, (i + 1) * CHUNK),
              target_dir: dir
            });
            var fail = businessError(result);
            if (fail) { throw new Error(fail); }
          }
          if (result && result.ok && result.done) {
            showSaveToast(true, "保存成功：" + (result.path || result.filename));
          } else {
            showSaveToast(false, "保存失败：" + ((result && result.error) || "未知错误"));
          }
        } catch (error) {
          showSaveToast(false, "保存失败：" + (error && error.message ? error.message : error));
        } finally {
          saveBtn.disabled = false;
          if (oldLabel) { oldLabel.textContent = "保存图片"; }
        }
      });

      // 同屏可翻的图（2026-11-29，同日修范围）：只收**当前聊天窗口**内的图——
      // 群聊 #stage-view / 私聊 #private-view 各是各的翻页范围，互不串台。
      // ⚠️ 两个窗口的图都在 DOM 里（靠 hidden 切换显隐），全收会从群聊翻进私聊的图。
      // 范围跟着当前图走：closest 找它所在的窗口面板；兜底按可见面板/整页（正常不触发）。
      // 渲染同源 ⇒ 谁发的都进列表——用户发图功能上线后自动纳入，无需再改这里。
      var viewablePics = function () {
        var scope = (v.__currentPic && v.__currentPic.closest("#stage-view, #private-view"))
          || document.querySelector("#stage-view:not([hidden]), #private-view:not([hidden])")
          || document;
        return Array.prototype.slice.call(scope.querySelectorAll("img.sticker-img"))
          .filter(function (p) { return String(p.__fullUri || "").indexOf("data:image/") === 0; });
      };
      // 跳到相对当前的第 step 张（-1 上一张 / +1 下一张），跳完同步箭头显隐
      var gotoRel = function (step) {
        if (v.__noNav) { return; }
        var pics = viewablePics();
        var target = pics[pics.indexOf(v.__currentPic) + step];
        if (!target) { return; }
        v.__currentPic = target;
        big.src = target.__fullUri;
        // 2026-12-20：翻到小图时后台补原图，取回后 ensureFullImage 自动换大图
        if (target.__thumbOnly) { ensureFullImage(target); }
        if (v.__copyPromptBtn) {
          v.__copyPromptBtn.hidden = !target.__prompt;
          v.__copyPromptBtn.textContent = "复制提示词";
        }
        // 2026-12-23：翻页也按「有提示词留档才有保存按钮」同步，跟打开时同一口径
        if (v.__saveBtn) {
          v.__saveBtn.hidden = !!v.__hideActions || (!!target.__isMine && !target.__prompt);
        }
        resetView();
        syncNav();
        // 2026-12-07：翻页时隐藏保存结果提示（下一张图的提示该重置了）
        if (v.__hideSaveToast) { v.__hideSaveToast(); }
      };
      // 箭头显隐（对齐官方「有上一张/下一张才显示」）
      var syncNav = function () {
        if (v.__noNav) {
          prevBtn.style.display = "none";
          nextBtn.style.display = "none";
          return;
        }
        var pics = viewablePics();
        var cur = pics.indexOf(v.__currentPic);
        prevBtn.style.display = cur > 0 ? "" : "none";
        nextBtn.style.display = cur >= 0 && cur < pics.length - 1 ? "" : "none";
      };
      prevBtn.addEventListener("click", function () { gotoRel(-1); });
      nextBtn.addEventListener("click", function () { gotoRel(1); });

      // 点遮罩关闭：目标是查看器本体/舞台（点图不算）
      v.addEventListener("click", function (ev) {
        if (ev.target === v || ev.target === stage) { closeViewer(); }
      });
      document.addEventListener("keydown", function (ev) {
        if (v.hidden) { return; }
        if (ev.key === "Escape") { closeViewer(); return; }
        // ←/→ 翻图（与两侧箭头按钮同一套 gotoRel）
        if (v.__noNav) { return; }
        if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") { return; }
        gotoRel(ev.key === "ArrowLeft" ? -1 : 1);
      });

      v.__big = big;
      v.__stage = stage;
      v.__close = closeViewer;
      v.__syncNav = syncNav;
      v.__prevBtn = prevBtn;
      v.__nextBtn = nextBtn;
      v.__noNav = false;
      __imgViewer = v;   // ⚠️ 必须写回单例，否则每点一次图就多建一个查看器
    }
    // 2026-12-20：可选隐藏「保存图片 / 复制提示词」与翻页（图片页预览区复用放大功能时用）
    var hideActions = !!opts.hideActions;
    v.__noNav = !!opts.noNav;
    v.__hideActions = hideActions;
    v.__currentPic = pic;
    v.__big.src = pic.__fullUri;
    // 2026-12-20：小图秒开 → 后台按片取原图，取回后自动替换大图
    if (pic.__thumbOnly) { ensureFullImage(pic); }
    // 2026-12-07：我的角色发的图 = 本来就在本地 ⇒ 不显示「保存图片」
    // 2026-12-23：但带生图提示词留档的图（替我想/正常 Bot 生成）必须享受正常 Bot 同款待遇
    //   ⇒ 有 prompt 就显示「保存图片」；只有用户自己上传的无 prompt 图维持隐藏。
    if (v.__saveBtn) { v.__saveBtn.hidden = hideActions || (!!pic.__isMine && !pic.__prompt); }
    if (v.__copyPromptBtn) {
      v.__copyPromptBtn.hidden = hideActions || !pic.__prompt;
      v.__copyPromptBtn.textContent = "复制提示词";
    }
    // 2026-12-07：每次重新打开放大窗都清掉上一次的保存结果提示
    if (v.__hideSaveToast) { v.__hideSaveToast(); }
    v.hidden = false;
    v.__syncNav();   // 按当前这张在列表里的位置决定左右箭头显隐（noNav 时全部隐藏）
  }

  // 气泡行。merged = true 表示「同一个角色连着发的又一条」——
  // 这时不再重复画头像和名字/时间，只留一个空头像位保持左右对齐。
  // 2026-12-05：双击引用块 → 定位到被引原文那条消息并短暂高亮。
  // quote 存的是原文文本（非 message_id）⇒ 在当前时间线里按文本匹配，
  // 优先选引用块所在位置之前、离它最近的一条。
  function locateQuotedMessage(quote, fromEl) {
    if (!quote) { return; }
    var host = fromEl && fromEl.closest(".timeline");
    if (!host) { return; }
    var rows = host.querySelectorAll(".msg");
    var fromRow = fromEl.closest(".msg");
    var stop = fromRow ? Array.prototype.indexOf.call(rows, fromRow) : rows.length;
    var match = null;
    // 往前找最近一条正文含引用原文的（collector 剥壳后原文可能带前缀）
    for (var i = stop - 1; i >= 0; i -= 1) {
      var txt = rows[i].textContent || "";
      if (txt.indexOf(quote) >= 0) { match = rows[i]; break; }
    }
    // 往前没找到 ⇒ 全表找第一条
    if (!match) {
      for (var j = 0; j < rows.length; j += 1) {
        if ((rows[j].textContent || "").indexOf(quote) >= 0) { match = rows[j]; break; }
      }
    }
    if (!match) { return; }
    Array.prototype.forEach.call(host.querySelectorAll(".msg.quote-target"), function (el) {
      el.classList.remove("quote-target");
    });
    match.classList.add("quote-target");
    match.scrollIntoView({ block: "center", behavior: "smooth" });
    setTimeout(function () { match.classList.remove("quote-target"); }, 1800);
  }

  // 2026-12-15：消息气泡的左右归属 = **产生这条消息时的身份**，不随 Bot 现在
  //   是正常 Bot / 傀儡 Bot 而变。
  //   账本里消息的 kind 本身就是产生时的身份标记：
  //     · kind === "reply" ⇒ 当时是正常 Bot 的回复（左侧 Bot 气泡）；
  //     · kind === "line"  ⇒ 当时是我方角色 / 傀儡 Bot 替她说的台词（右侧我方气泡）。
  //   旧实现先看成员当前的 member.puppet ⇒ 把正常 Bot 的历史回复错判成我方。
  function messageOriginIsBot(message) {
    if (!message) { return false; }
    if (message.kind === "narrator" || message.speaker_kind === "narrator") { return false; }
    if (message.kind === "peer"
        || String(message.speaker_member_id || "").indexOf("peer.") === 0) { return true; }
    if (message.kind === "reply") { return true; }
    if (message.kind === "line") { return false; }
    if (message.speaker_kind === "bot") { return true; }
    if (message.speaker_kind === "user_role") { return false; }
    var member = memberById(message.speaker_member_id);
    return !!(member && member.kind === "bot" && !member.puppet);
  }

  // 2026-12-24：剧情旁白三张头像（pb1 / pb2 / pb3）。
  // 按消息稳定标识哈希分配：新旁白各自随机落在不同图上，
  // 同一条消息重绘/刷新不跳变（不会「一改全改」）。
  var NARRATOR_AVATARS = [
    "data:image/jpeg;base64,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",
    "data:image/jpeg;base64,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",
    "data:image/jpeg;base64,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",
  ];
  function narratorAvatarIndex(message) {
    var key = String((message && (message.message_id || message.id)) || "")
      + "|" + String((message && (message.created_at || message.timestamp)) || "")
      + "|" + String((message && message.content) || "");
    var h = 2166136261;
    for (var i = 0; i < key.length; i += 1) {
      h ^= key.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0) % NARRATOR_AVATARS.length;
  }

  function messageRow(message, merged, frozenOffset, hideTime) {
    var member = memberById(message.speaker_member_id);
    var isNarrator = message.speaker_kind === "narrator" || message.kind === "narrator";
    // 2026-12-15：按「产生时的身份」定气泡左右（见 messageOriginIsBot）。
    var isBot = isNarrator ? false : messageOriginIsBot(message);
    var isMine = !isBot && !isNarrator;

    var row = document.createElement("div");
    row.className = "msg kind-" + (message.kind || "line")
      + (isMine ? " is-mine" : "")
      + (merged ? " is-merged" : "");
    row.dataset.speaker = message.speaker_member_id || "";
    // 2026-12-07：标记是否我方消息，供「每幕只有第一条我方消息显示时间」判据用
    row.dataset.mine = isMine ? "1" : "";
    // 2026-12-06：Bot 回复音效已移到 syncUnread()（未读气泡出现时才响）。
    // 原来挂在这里，导致自己发的消息/换行重绘也响，串台。
    var avatar = document.createElement("div");
    avatar.className = "avatar" + (isBot ? " is-bot" : "");
    if (merged) {
      // 合并进来的这条不重复画头像，留个空位撑住宽度就行
      avatar.classList.add("is-ghost");
    } else if (isNarrator) {
      avatar.style.backgroundImage = 'url("' + NARRATOR_AVATARS[narratorAvatarIndex(message)] + '")';
    } else {
      // 头像可能是上传来的图片（data URI），也可能只是 emoji。
      // 统一走 fillAvatar：图片坏了就退回首字圆牌，
      // 绝不会把整串 data URI 当文字写进圆牌里（那会把时间线撑出横向滚动条）。
      fillAvatar(avatar, member && member.avatar, (message.speaker_name || "?").slice(0, 1));
    }
    row.appendChild(avatar);

    var main = document.createElement("div");
    main.className = "msg-main";

    if (!merged) {
      var head = document.createElement("div");
      head.className = "msg-head";
      var name = document.createElement("span");
      name.className = "name";
      name.textContent = message.speaker_name;
      // ★ 2026-12-04 用户要求：旁白气泡标题行只留一个「剧情旁白」——
      //    原来 speaker_name（白色加粗）+ tag（黄色）重复显示两遍，去掉白色那个。
      //    黄色 tag 的粗体在 CSS .msg.kind-narrator .msg-head .tag 里补到同级。
      if (!isNarrator) { head.appendChild(name); }
      // 2026-12-04：我方角色不再显示「我饰演」标签（用户嫌多余）⇒ 直接不建节点
      // 2026-12-06：Bot 名字后的「麦麦 Bot」标签也删掉（用户要求）；旁白「剧情旁白」保留
      var tagText = isNarrator ? "剧情旁白" : "";
      if (tagText) {
        var tag = document.createElement("span");
        tag.className = "tag";
        tag.textContent = tagText;
        head.appendChild(tag);
      }
      var time = document.createElement("span");
      time.className = "time";
      // ★ 2026-12-03 23:39：时分显示剧情时间（现实 HH:MM + 当前流 offset），
      //    与幕分隔符日期同源。取不到 offset 时退回原始现实时分。
      // ★ 2026-12-04：气泡时分也冻结——优先用所属幕的冻结偏移，没存才退回现算。
      var clockOffset = (typeof message.story_offset_sec === "number")
        ? message.story_offset_sec
        : ((typeof frozenOffset === "number")
          ? frozenOffset
          : storyOffsetOf(activeClockScope));
      time.textContent = storyClock(message.time, clockOffset) || (message.time || "");
      // 2026-12-07：同一幕里只有第一条我方消息显示时间（同时发出去的时间都一样，重复显示没意义）
      if (!(hideTime && isMine)) { head.appendChild(time); }
      main.appendChild(head);
    }

    // ⚠️ **引用提示**（2026-11-27）：Bot 回复某人时，账本会存下被引原文
    //    （collector 剥壳时留下来的 quote）。气泡上方画一个引用块，
    //    让她「在回哪句」一眼可见。老消息没有 quote ⇒ 不渲染，向后兼容。
    var quote = String(message.quote || "").trim();
    if (quote) {
      var quoteBox = document.createElement("div");
      quoteBox.className = "msg-quote";
      // 单行省略交给 CSS（截到刚好换行的位置 + ...），全文放 title
      quoteBox.textContent = quote;
      quoteBox.title = quote + "（双击定位到原文）";
      quoteBox.ondblclick = function () { locateQuotedMessage(quote, this); };
      main.appendChild(quoteBox);
    }

    var bubble = document.createElement("div");
    bubble.className = "bubble";
    // ⚠️ 表情包（2026-11-28）：Bot 回表情包时，宿主正文只有「[表情包: 标签]」
    //    这种给 LLM 看的情感标签；真图片在 message.emoji_data（data URI）。
    //    有图就画 <img>，加载失败回落文本。
    //    ⚠️ 表情包 vs 图片（2026-11-29）：emoji_kind 显式标记（"emoji"/"image"，
    //    老数据没标记 ⇒ 按 content 兜底（真表情包「[表情包: …]」/ 旧文案
    //    「（发来一个表情包）」都含「表情包」，图片文案不含）。
    //    表情包 = .emoji-img（100px、**不点开放大**）；图片 = .sticker-img
    //    （160px 压缩 + 点图打开查看器放大，2026-11-29 对齐宿主私聊）。
    //    ⚠️ 大图（2026-11-29）：emoji_data 整串塞 JSON 会顶爆宿主 512 KiB
    //    单条上限 ⇒ 超阈值只带 emoji_ref + 分片数，resolveMedia 拼回后填充。
    // ⚠️ 2026-12-02：文字 + 表情包**共存**。旧版是 if/else 二选一：有 emoji_data
    //    就只画 <img>、整条 content 被丢掉 ⇒ 用户看到「只有表情包、没有文字」。
    //    其实账本 content 一直有真台词（末尾带 [表情包: 标签] 的图注），只是没画。
    //    现在：剥掉给 LLM 看的 [表情包: ...] 图注，剩下的正文照常显示，图挂下面。
    //    版式对齐语音消息：文字气泡在上、媒体在下。
    var sticker = String(message.emoji_data || "");
    var stickerRef = String(message.emoji_ref || "");
    var rawText = String(message.content || "");
    // 剥掉「给 LLM 看的图注占位符」——图片本体在 emoji_data/ref 里，这些方括号
    // 标记只是宿主/补充器塞进正文的图片描述（[图片]、[图片：一大段描述]、[图片×N]，
    // 以及表情包 [表情包: 标签]），机械味浓、不该展示给用户。
    // ⚠️ 2026-12-07：stripImageCaption 提到模块层（isMediaOnlyMessage 判媒体也要用），
    //    这里调全局那份，行为完全一致。
    var bodyText = stripImageCaption(rawText);
    if (sticker.indexOf("data:image/") === 0 || stickerRef) {
      var isEmojiPic = String(message.emoji_kind || "") === "emoji"
        || (!message.emoji_kind && rawText.indexOf("表情包") >= 0);
    // 2026-12-05：纯图片行的「（图N）」是账本里的存档/投递编号（Bot 侧定序走
    // build_image_delivery_segments 的 [图N] seglist，跟这个文本无关），气泡里不显示。
    // ⚠️ 只改渲染：不动入库老数据；气泡样式照旧（带深色背景），只是不画这行编号文字。
    //    只有 text 恰好是「（图N）」才隐藏；真台词（如「（图1）好看吗」）不受影响。
    var isNumberOnly = /^（图\d+）$/.test(bodyText);
    var hasBody = !!bodyText;
    // 纯表情包（没台词）才用透明气泡；有台词就保留正常气泡样式
    if (!hasBody) {
      bubble.classList.add("is-sticker");
      // ⚠️ 2026-12-07：这里**不再隐藏头像**。
      //   原来（2026-12-05）纯图行前面不画头像，是因为那时候合并出来的
      //   ghost 行会显示成绿色实心方块（.avatar.is-bot 盖掉了 is-ghost 的
      //   transparent）⇒ 干脆整行藏掉。绿色方块本身已修（CSS 钉死 ghost 透明），
      //   用户要求「每条消息必须有头像、裸图和文字+图各自带头像」⇒ 恢复显示。
    }
    var caption = null;
    if (hasBody && !isNumberOnly) {
      caption = document.createElement("div");
      caption.className = "sticker-caption";
      caption.textContent = bodyText;
      bubble.appendChild(caption);
    }
      var pic = document.createElement("img");
      pic.className = isEmojiPic ? "emoji-img" : "sticker-img";
      pic.alt = isEmojiPic ? "表情包" : "图片";
      // 2026-12-07：标记是不是「我的角色」发的图 ⇒ viewer 里隐藏保存按钮
      // （自己的图本来就在本地，没必要再存一份）
      pic.__isMine = isMine;
      var promptRecord = imagePromptRecord(message.image_prompt);
      pic.__prompt = promptRecord ? (promptRecord.final || promptRecord.original) : "";
      pic.title = pic.__prompt;
      if (sticker.indexOf("data:image/") === 0) {
        pic.src = sticker;
        pic.__fullUri = sticker;
      } else {
        // 大图分片取用：先占位，拼回后填充（失败自动退避重试，见 loadChunkedImage）
        loadChunkedImage(pic, bubble, message, stickerRef, message.emoji_chunks, isEmojiPic);
      }
      pic.addEventListener("error", function () {
        // 图挂了：只撤掉图、台词留着（旧版 innerHTML="" 会把台词一起清空）
        if (pic.parentNode) { pic.parentNode.removeChild(pic); }
        bubble.classList.remove("is-sticker");
        // 图挂了才回退显示文本：同样剥掉图注占位符，别让机械的 [图片：…] 露出来
        var fallbackText = stripImageCaption(rawText);
        if (!hasBody && fallbackText) {
          if (!caption) {
            caption = document.createElement("div");
            bubble.appendChild(caption);
          }
          caption.textContent = fallbackText;
        }
      });
      // 只有图片进查看器；表情包不点开放大（2026-11-29）
      if (!isEmojiPic) {
        pic.addEventListener("click", function () {
          openImageViewer(pic);
        });
      }
      bubble.appendChild(pic);
    } else {
      bubble.textContent = message.content;
      // 2026-12-22：文本气泡双击复制正文；iframe 沙箱无 clipboard API，走 execCommand
      // （同「复制故障清单 / 复制提示词」的老做法）。复制内容取气泡实际显示的文本。
      bubble.title = "双击复制";
      bubble.addEventListener("dblclick", function () {
        var text = bubble.textContent || "";
        if (!text) { return; }
        var area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.left = "-9999px";
        document.body.appendChild(area);
        area.focus();
        area.select();
        try { document.execCommand("copy"); } catch (error) { /* 复制失败留给用户手动选 */ }
        document.body.removeChild(area);
      });
    }
    // ⚠️ 语音（2026-11-28，2026-11-29 重做播放条）：消息带 voice_id ⇒ 挂一条语音。
    //    音频不在页面数据里（会撑爆加载）：渲染时按需取一次（shell_voice 查询），
    //    结果缓存在 window 上，翻页/重绘不重复请求。
    //    ⚠️ 不能等 play 事件再取：<audio> 没有 src 时点播放不会触发 play 事件
    //       ⇒ 旧版永远 0:00 / 0:00（实测 2026-11-29）。
    //    播放条对齐宿主官方自建款（MaiBot 1.4.8，issue #2481 落地）：播放键 +
    //    可拖滑条 + 时间 + ⋯菜单（下载/倍速），无音量键；<audio> 只负责出声。
    var voiceId = String(message.voice_id || "");
    // 旧数据内联语音：消息自带音频 data URI，不查账本（现网真数据走 voice_id/voice_ref）
    var voiceInline = String(message.voice_data || "");
    // 大语音引用（2026-11-29）：超阈值的音频走分片拼回
    // （整段塞 JSON 会顶爆宿主 512 KiB 单条上限）
    var voiceRef = String(message.voice_ref || "");
    // 版式同宿主私聊（2026-11-29 对齐）：文字气泡在上、播放条在下
    main.appendChild(bubble);
    if (voiceId || voiceRef || voiceInline.indexOf("data:audio/") === 0) {
      var audio = document.createElement("audio");
      audio.setAttribute("data-mk-voice", "1");
      audio.preload = "auto";          // ⚠️ 2026-12-01 修「播几秒就归零」：data URI 下
                                       //    metadata 只取头，Chrome 会播到解码边界就停/回跳；
                                       //    auto 全量解码（data URI 无网络成本，WAV 解码瞬时）。
      audio.style.display = "none";      // 无 controls，不出原生条
      audio.title = "麦麦的语音";
      if (voiceInline.indexOf("data:audio/") === 0) {
        audio.src = voiceInline;
      }

      var bar = document.createElement("div");
      bar.className = "voice-bar";
      bar.setAttribute("data-mk-msg", String(message.message_id || ""));  // 跨重绘保活用
      // 2026-12-22：像图片气泡的提示词一样，鼠标悬浮显示这条语音的 emotion 留档
      var emotionTip = voiceEmotionTooltip(message.voice_emotion);
      if (emotionTip) { bar.title = emotionTip; }

      // —— 播放/暂停键（描边三角/双竖线，18px，同宿主图标体量）——
      var ICON_PLAY = '<svg width="18" height="18" viewBox="0 0 18 18" fill="currentColor"><path d="M5.5 3.5v11l9-5.5z"/></svg>';
      var ICON_PAUSE = '<svg width="18" height="18" viewBox="0 0 18 18" fill="currentColor"><rect x="4" y="3.5" width="3" height="11"/><rect x="11" y="3.5" width="3" height="11"/></svg>';
      var playBtn = document.createElement("button");
      playBtn.type = "button";
      playBtn.className = "voice-btn voice-play-btn";
      // 2026-12-20：删掉悬浮提示（用户嫌碍事）；aria-label 保留给读屏/无障碍
      playBtn.setAttribute("aria-label", "播放 / 暂停");
      playBtn.innerHTML = ICON_PLAY;

      // —— 进度条（点按/拖动 seek，方滑块平轨，flex-1 填满剩余宽度）——
      var track = document.createElement("div");
      track.className = "voice-track";
      track.setAttribute("role", "slider");
      track.setAttribute("aria-label", "语音进度");
      track.tabIndex = 0;
      var trackBar = document.createElement("div");
      trackBar.className = "voice-track-bar";
      var trackFill = document.createElement("div");
      trackFill.className = "voice-track-fill";
      var trackThumb = document.createElement("div");
      trackThumb.className = "voice-track-thumb";
      trackBar.appendChild(trackFill);
      trackBar.appendChild(trackThumb);
      track.appendChild(trackBar);

      // —— 时间（等宽数字，「当前 / 总长」同宿主）——
      var timeEl = document.createElement("span");
      timeEl.className = "voice-time";
      timeEl.textContent = "0:00 / 0:00";

      // —— ⋯ 菜单（下载 + 倍速，无音量）——
      var menuBtn = document.createElement("button");
      menuBtn.type = "button";
      menuBtn.className = "voice-btn voice-menu-btn";
      // 2026-12-20：删掉悬浮提示（用户嫌碍事）；aria-label 保留给读屏/无障碍
      menuBtn.setAttribute("aria-label", "更多");
      menuBtn.innerHTML = '<svg width="18" height="18" viewBox="0 0 18 18" fill="currentColor"><circle cx="4" cy="9" r="1.4"/><circle cx="9" cy="9" r="1.4"/><circle cx="14" cy="9" r="1.4"/></svg>';

      bar.appendChild(playBtn);
      bar.appendChild(track);
      bar.appendChild(timeEl);
      bar.appendChild(menuBtn);
      bar.appendChild(audio);   // 藏在条里：播放用，播一条暂停其他语音时扫得到

      var voiceCache = window.__maiknockVoiceCache || (window.__maiknockVoiceCache = {});
      var voiceLoading = false;
      var voiceRetryTimer = null;
      var showVoiceFail = function () {
        if (bubble.querySelector(".voice-fail")) { return; }
        var fail = document.createElement("span");
        fail.className = "voice-fail";
        fail.textContent = "（语音加载失败，点播放可重试）";
        bubble.appendChild(fail);
      };
      var clearVoiceFail = function () {
        var old = bubble.querySelector(".voice-fail");
        if (old) { old.remove(); }
      };
      var loadVoice = function (autoplay) {
        var cacheKey = voiceId || voiceRef;
        var cached = voiceCache[cacheKey];
        if (cached) {
          if (!audio.src) { audio.src = cached; }
          if (autoplay) { audio.play().catch(function () {}); }
          return;
        }
        if (voiceLoading) { return; }
        voiceLoading = true;
        // ⚠️ 走串行队列（enqueueQuery）：宿主只放行 2 个并发查询，
        //    全量重绘时 N 条语音同时挤兑会互相把对方挤掉。
        //    两条懒取路径（voice_ref 分片 / voice_id 查账本）在这里合一，
        //    取回的都是整串 data URI，失败重试语义完全一致。
        var fetchTask = voiceRef
          ? resolveMedia(voiceRef, message.voice_chunks)
          : enqueueVoiceFetch(voiceId).then(function (res) {
              if (res && res.ok && res.data_uri) { return res.data_uri; }
              // 大语音：shell_voice 只回引用 ⇒ 分片拼回
              if (res && res.ok && res.ref) {
                return resolveMedia(res.ref, res.chunks);
              }
              return null;
            });
        fetchTask.then(function (uri) {
          voiceLoading = false;
          if (uri) {
            clearVoiceFail();
            audio.__voiceRetries = 0;
            voiceCache[cacheKey] = uri;
            audio.src = uri;
            if (autoplay) { audio.play().catch(function () {}); }
          } else {
            scheduleVoiceRetry();
          }
        }).catch(function () {
          voiceLoading = false;
          scheduleVoiceRetry();
        });
      };
      // 失败不一次定生死（旧版 voiceFailed 一次拒就永久放弃）：
      // 退避自动重试 2 次（挤兑/超时多半是暂态），仍失败才显示提示；
      // 点击/播放还能手动再试。
      var scheduleVoiceRetry = function () {
        if (audio.__voiceRetries === undefined) { audio.__voiceRetries = 0; }
        if (audio.__voiceRetries < 2) {
          audio.__voiceRetries += 1;
          if (voiceRetryTimer) { clearTimeout(voiceRetryTimer); }
          voiceRetryTimer = setTimeout(function () {
            voiceRetryTimer = null;
            // 重绘把这行冲掉后就别再取了（播放器已脱离 DOM，取回来也没人用）
            if (!audio.isConnected) { return; }
            loadVoice(false);
          }, 800 * audio.__voiceRetries);
          return;
        }
        showVoiceFail();
      };

      // —— 播放条 UI 行为（对齐宿主官方组件）——
      var fmtTime = function (sec) {
        if (!isFinite(sec) || sec < 0) { sec = 0; }
        var mm = Math.floor(sec / 60);
        var ss = Math.floor(sec % 60);
        return mm + ":" + (ss < 10 ? "0" : "") + ss;
      };
      // 2026-12-24：语音条长度随实际时长线性伸缩（微信式自适应），上下限 200~400px，
      // 元数据到达前先给 220px 默认宽度，避免加载瞬间从 0 或固定长跳出。
      var applyVoiceWidth = function (dur) {
        var d = isFinite(dur) && dur > 0 ? dur : 0;
        var target = d > 0 ? Math.round(Math.min(400, Math.max(200, 200 + d * 5.5))) : 220;
        bar.style.setProperty("--voice-bar-width", target + "px");
      };
      applyVoiceWidth(0);
      var totalDur = 0;
      var renderTime = function () {
        var cur = audio.currentTime || 0;
        timeEl.textContent = fmtTime(cur) + " / " + fmtTime(totalDur);
        var ratio = totalDur > 0 ? Math.max(0, Math.min(1, cur / totalDur)) : 0;
        trackFill.style.width = (ratio * 100) + "%";
        trackThumb.style.left = (ratio * 100) + "%";
        trackThumb.style.opacity = ratio > 0 ? "1" : "0";
        track.setAttribute("aria-valuetext", fmtTime(cur) + " / " + fmtTime(totalDur));
      };
      var onMeta = function () {
        totalDur = isFinite(audio.duration) ? audio.duration : 0;
        applyVoiceWidth(totalDur);
        renderTime();
      };
      audio.addEventListener("loadedmetadata", onMeta);
      audio.addEventListener("durationchange", onMeta);
      audio.addEventListener("timeupdate", renderTime);
      audio.addEventListener("play", function () {
        // 播一条自动暂停其他语音（同宿主官方行为）
        var all = document.querySelectorAll("audio[data-mk-voice]");
        for (var ai = 0; ai < all.length; ai += 1) {
          if (all[ai] !== audio && !all[ai].paused) { all[ai].pause(); }
        }
        playBtn.innerHTML = ICON_PAUSE;
        playBtn.setAttribute("aria-label", "暂停");
        if (!audio.src) {
          // 兜底重试（正常情况下渲染时已取好）
          audio.__voiceRetries = 0;
          clearVoiceFail();
          loadVoice(true);
        }
      });
      var resetPlayIcon = function () {
        playBtn.innerHTML = ICON_PLAY;
        playBtn.setAttribute("aria-label", "播放 / 暂停");
      };
      audio.addEventListener("pause", resetPlayIcon);
      audio.addEventListener("ended", resetPlayIcon);
      audio.addEventListener("error", function () {
        resetPlayIcon();
        showVoiceFail();
      });
      var togglePlay = function () {
        if (!audio.src) {
          // 点播放时兜底重试（正常情况下渲染时已取好）
          audio.__voiceRetries = 0;
          clearVoiceFail();
          loadVoice(true);
          return;
        }
        if (!audio.paused) { audio.pause(); return; }
        audio.play().catch(function () {});
      };
      playBtn.addEventListener("click", togglePlay);

      // 点按/拖动 seek（pointer 事件，触屏可用）
      var seekTo = function (clientX) {
        if (!audio.src || totalDur <= 0) { return; }
        var rect = trackBar.getBoundingClientRect();
        if (rect.width <= 0) { return; }
        var ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
        audio.currentTime = ratio * totalDur;
        renderTime();
      };
      var dragging = false;
      var endDrag = function (e) {
        if (!dragging) { return; }
        dragging = false;
        try { track.releasePointerCapture(e.pointerId); } catch (err) { /* 已释放 */ }
      };
      track.addEventListener("pointerdown", function (e) {
        if (!audio.src) { togglePlay(); return; }   // 没音频时点进度条=重试取用
        dragging = true;
        try { track.setPointerCapture(e.pointerId); } catch (err) { /* 捕获失败也照常点按 seek */ }
        seekTo(e.clientX);
        e.preventDefault();
      });
      track.addEventListener("pointermove", function (e) {
        if (dragging) { seekTo(e.clientX); }
      });
      track.addEventListener("pointerup", endDrag);
      track.addEventListener("pointercancel", endDrag);
      // 指针被系统/别处夺走（lostpointercapture）时也要收住拖动态：
      // 否则 dragging 卡在 true，后续 pointermove 会一直 seek（一碰就跳回 0）。
      track.addEventListener("lostpointercapture", endDrag);
      track.addEventListener("keydown", function (e) {
        if (!audio.src || totalDur <= 0) { return; }
        if (e.key === "ArrowRight") {
          audio.currentTime = Math.min(totalDur, audio.currentTime + 5);
        } else if (e.key === "ArrowLeft") {
          audio.currentTime = Math.max(0, audio.currentTime - 5);
        } else if (e.key === " " || e.key === "Enter") {
          togglePlay();
          e.preventDefault();
          return;
        } else {
          return;
        }
        renderTime();
        e.preventDefault();
      });

      // ⋯ 菜单：下载 + 倍速（无音量键）。fixed 挂 body 防气泡裁切（同旧补丁策略），
      // 点外部 / Esc 关闭。
      var voiceExt = function (src) {
        var m = /^data:audio\/([a-z0-9.+-]+)/i.exec(src || "");
        var mime = m ? m[1].toLowerCase() : "";
        if (mime === "mpeg" || mime === "mp3") { return ".mp3"; }
        if (mime === "wav" || mime === "x-wav" || mime === "wave") { return ".wav"; }
        if (mime === "ogg" || mime === "vorbis") { return ".ogg"; }
        return ".audio";
      };
      var openMenu = null;
      var closeMenu = function () {
        if (openMenu) {
          openMenu.menu.remove();
          document.removeEventListener("click", openMenu.onDocClick);
          document.removeEventListener("keydown", openMenu.onEsc);
          openMenu = null;
        }
      };
      menuBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        if (openMenu) { closeMenu(); return; }
        var menu = document.createElement("div");
        menu.className = "voice-menu";
        // 2026-12-22：复制「情绪标签 + 自然口语」到剪贴板（在下载上面）。
        // iframe 沙箱禁了 clipboard API ⇒ 沿用离屏 textarea + execCommand 通路。
        var copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "voice-menu-item";
        copyBtn.textContent = "复制";
        copyBtn.addEventListener("click", function () {
          var text = voiceCopyText(message.voice_emotion, message);
          if (!text) {
            copyBtn.textContent = "无可复制内容";
            setTimeout(function () { copyBtn.textContent = "复制"; }, 1500);
            return;
          }
          try {
            var area = document.createElement("textarea");
            area.value = text;
            area.setAttribute("readonly", "");
            area.style.position = "fixed";
            area.style.left = "-9999px";   // 离屏但可 focus/select（display:none 时 execCommand 不生效）
            document.body.appendChild(area);
            area.focus();
            area.select();
            var copied = document.execCommand("copy");
            document.body.removeChild(area);
            copyBtn.textContent = copied ? "已复制" : "复制失败";
          } catch (error) {
            copyBtn.textContent = "复制失败";
          }
          setTimeout(function () { copyBtn.textContent = "复制"; }, 1500);
          closeMenu();
        });
        menu.appendChild(copyBtn);
        // 2026-12-23：语音下载走「快速绘图-保存图片」同一套方案 —— 后端弹系统
        // 「另存为」窗口让用户自己选路径（choose=true），不替用户决定、不自动复制。
        // 宿主 iframe 没有 allow-downloads ⇒ <a download> 被拦，故走 action 分片。
        var dl = document.createElement("button");
        dl.type = "button";
        dl.className = "voice-menu-item";
        dl.textContent = "下载";
        dl.addEventListener("click", async function () {
          closeMenu();  // 与原版 <a download> 一致：点完下载菜单即收起
          dl.disabled = true;
          try {
            var uri = String(audio.src || "");
            if (uri.indexOf("data:audio/") !== 0) {
              // 语音懒加载：没点过播放时 src 为空 ⇒ 先触发取回，轮询等 src
              audio.__voiceRetries = 0;
              clearVoiceFail();
              loadVoice(false);
              for (var w = 0; w < 50 && String(audio.src || "").indexOf("data:audio/") !== 0; w += 1) {
                await new Promise(function (r) { setTimeout(r, 200); });
              }
              uri = String(audio.src || "");
              if (uri.indexOf("data:audio/") !== 0) { return; }
            }
            // 发完分片后端弹系统「另存为」窗口，页面不再加任何提示（用户红线）。
            var CHUNK = 60000;
            var uid = "voice-save-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8);
            var total = Math.max(1, Math.ceil(uri.length / CHUNK));
            for (var i = 0; i < total; i += 1) {
              var result = await enqueueAction("save_image", {
                upload_id: uid, index: i, total: total,
                chunk: uri.slice(i * CHUNK, (i + 1) * CHUNK),
                choose: true
              });
              var fail = businessError(result);
              if (fail) { throw new Error(fail); }
            }
          } catch (error) {
            // 静默：不写顶部提示/绿 toast
          } finally {
            dl.disabled = false;
          }
        });
        menu.appendChild(dl);
        var label = document.createElement("div");
        label.className = "voice-menu-label";
        label.textContent = "播放速度";
        menu.appendChild(label);
        var rates = [0.75, 1, 1.25];
        for (var ri = 0; ri < rates.length; ri += 1) {
          (function (rate) {
            var item = document.createElement("button");
            item.type = "button";
            item.className = "voice-menu-item" + (Math.abs(audio.playbackRate - rate) < 0.01 ? " is-active" : "");
            item.textContent = rate + "×";
            item.addEventListener("click", function () {
              audio.playbackRate = rate;
              audio.defaultPlaybackRate = rate;   // 重新取用后保持倍速（同旧补丁行为）
              closeMenu();
            });
            menu.appendChild(item);
          })(rates[ri]);
        }
        document.body.appendChild(menu);
        // 贴按钮定位，夹紧视口；下方不够翻上方
        var rect = menuBtn.getBoundingClientRect();
        var left = Math.max(4, Math.min(rect.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - 4));
        var top = rect.bottom + 4;
        if (top + menu.offsetHeight > window.innerHeight - 4) {
          top = Math.max(4, rect.top - menu.offsetHeight - 4);
        }
        menu.style.left = left + "px";
        menu.style.top = top + "px";
        var onDocClick = function () { closeMenu(); };
        var onEsc = function (ev) { if (ev.key === "Escape") { closeMenu(); } };
        openMenu = { menu: menu, onDocClick: onDocClick, onEsc: onEsc };
        // 延一拍再挂文档监听：本次 click 冒泡到 body 不会立刻把菜单关掉
        setTimeout(function () {
          if (!openMenu) { return; }
          document.addEventListener("click", onDocClick);
          document.addEventListener("keydown", onEsc);
        }, 0);
      });

      if (!audio.src) { loadVoice(false); }
      main.appendChild(bar);
    }

    row.appendChild(main);
    return row;
  }

  // 2026-12-06：一幕内的消息重排 —— 宿主先发所有裸图、后发所有文字，
  // 账本按到达顺序存成「图1、图2、文1、文2」。显示时按发言人归组，
  // 组内「文字在前、图片在后」⇒「文1、图1、文2、图2」（自己的图跟着自己的文）。
  // 组间按该发言人**首次出现**的顺序，旁白不参与（保持在原位）。
  // 2026-12-06：媒体消息 = 正文只有「[图片]」/「[图N]」这类纯图片占位，
  // 或者纯语音。⚠️ 不能只靠 emoji_data 判——Bot 的台词经常「文字 + 附图」共存，
  // 那仍是文字消息（必须排在媒体前面），否则重排后看起来还是「图图图文」。
  // 剥掉「给 LLM 看的图注占位符」——图片本体在 emoji_data/ref 里，这些方括号
  // 标记只是宿主/补充器塞进正文的图片描述（[图片]、[图片：一大段描述]、[图片×N]，
  // 以及表情包 [表情包: 标签]，甚至连着好几个），机械味浓、不该展示给用户。
  // ⚠️ 只匹配**方括号 [] 的图注**，绝不碰角色小说体的【内心想法】/（舞台动作）——
  //    那是麦麦角色扮演的正文，删了就是拆东墙（2026-12-02 用户明确）。
  function stripImageCaption(text) {
    return String(text || "")
      .replace(/\n?⁣MAIKNOCK_PROMPT:[^⁣]*⁣/g, "")
      .replace(/\[表情包(?:[:：][^\]]*)?\]/g, "")
      .replace(/\[图片[：:][^\]]*\]/g, "")
      .replace(/\[图片[ ×xX]\d*\]/g, "")
      .replace(/^\[图片\]$/gm, "")
      .trim();
  }

  function imagePromptRecord(value) {
    if (!value) { return null; }
    try {
      var record = (typeof value === "string") ? JSON.parse(value) : value;
      return {
        original: String(record.original || ""),
        final: String(record.final || "")
      };
    } catch (error) {
      return null;
    }
  }

  // 2026-12-22：语音情绪留档解析（和生图提示词一样，数据落账本、页面只做悬浮提示）
  function voiceEmotionRecord(value) {
    if (!value) { return null; }
    try {
      var record = (typeof value === "string") ? JSON.parse(value) : value;
      return {
        emotion: String(record.emotion || ""),
        label: String(record.label || ""),
        source: String(record.source || ""),
        applied: record.applied === true,
        spoken: String(record.spoken || ""),
        segments: Array.isArray(record.segments) ? record.segments : [],
        provider: String(record.provider || ""),
        model: String(record.model || ""),
        voice: String(record.voice || "")
      };
    } catch (error) {
      return null;
    }
  }

  function voiceEmotionTooltip(value) {
    var rec = voiceEmotionRecord(value);
    if (!rec) { return ""; }
    var lines = [];
    var segLabels = [];
    var segInstr = [];
    Array.prototype.forEach.call(rec.segments || [], function (s) {
      if (s && String(s.instruction || "")) { segInstr.push(String(s.instruction)); }
      else if (s && String(s.label || "")) { segLabels.push(String(s.label)); }
    });
    if (segInstr.length) {
      lines.push("语音语气：" + segInstr[0].slice(0, 40));
      if (segInstr.length > 1) { lines.push("（逐句微调 " + segInstr.length + " 处）"); }
    } else if (segLabels.length > 1) {
      lines.push("语音情绪：" + segLabels.join(" → "));
    } else if (rec.emotion) {
      lines.push("语音情绪：" + (rec.label ? rec.label + "（" + rec.emotion + "）" : rec.emotion));
    } else if (rec.source === "unsupported") {
      lines.push("语音情绪：自动（当前模型不支持情绪参数）");
    } else if (rec.source === "disabled") {
      lines.push("语音情绪：自动（情绪优化已关闭）");
    } else if (rec.source === "error") {
      lines.push("语音情绪：自动（判定失败，模型自动匹配）");
    } else {
      lines.push("语音情绪：自动（模型自动匹配）");
    }
    var sourceNames = {
      rule: "词表规则", llm: "LLM 判定", auto: "未指定",
      disabled: "已关闭", unsupported: "模型不支持", error: "判定异常"
    };
    if (rec.source && sourceNames[rec.source] && rec.emotion && segLabels.length <= 1) {
      lines.push("判定来源：" + sourceNames[rec.source]);
    }
    var tail = [];
    if (rec.model) { tail.push("模型：" + rec.model); }
    if (rec.voice) { tail.push("音色：" + rec.voice); }
    if (tail.length) { lines.push(tail.join(" · ")); }
    return lines.join("\n");
  }

  // 2026-12-22：语音复制 —— 把「情绪标签 + 自然口语」贴到 fish.audio 等站点。
  // 老留档没有 spoken 字段 ⇒ 从消息正文按同款规则剥掉【内心】/（）动作兜底。
  function voiceSpokenFromMessage(message) {
    var text = String((message && message.content) || "")
      .replace(/【[^】]*】/g, " ")
      .replace(/（[^）]*）/g, " ")
      .replace(/\([^)]*\)/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    return text.slice(0, 600);
  }

  function voiceCopyText(record, message) {
    var rec = voiceEmotionRecord(record);
    var segs = rec ? rec.segments : [];
    if (segs && segs.length) {
      var parts = [];
      Array.prototype.forEach.call(segs, function (s) {
        var text = String((s && s.text) || "").trim();
        if (!text) { return; }
        // Qwen：instruction 是中文语气描述（轻吟/娇喘/撒娇埋怨），优先用它，
        // 复制成 [轻软娇嗔的语气，气息湿润]台词，贴合 fish.audio 自由标签；
        // 没有 instruction 时才退回英文 tags；MiniMax 仍用中文 label 单标签。
        var instr = String((s && s.instruction) || "").trim();
        var tags = Array.isArray(s && s.tags) ? s.tags : [];
        var prefix = "";
        if (instr) {
          prefix = "[" + instr + "]";
        } else if (tags.length) {
          var joined = [];
          Array.prototype.forEach.call(tags, function (t) {
            var v = String(t || "").trim();
            if (v) { joined.push("[" + v + "]"); }
          });
          prefix = joined.join("");
        } else {
          var label = String((s && s.label) || "").trim();
          prefix = label ? "[" + label + "]" : "";
        }
        parts.push(prefix + text);
      });
      if (parts.length) { return parts.join(" "); }
    }
    var spoken = rec ? rec.spoken : "";
    if (!spoken) { spoken = voiceSpokenFromMessage(message); }
    if (!spoken) { return ""; }
    var label = rec ? rec.label : "";
    return (label ? "[" + label + "]" : "") + spoken;
  }

  // 这条消息**带不带媒体**（图 / 表情包 / 语音）。
  // ⚠️ 2026-12-07 修（用户报「顺序问题又回来了」的根因）：
  //    后端对 **超过 60KB 的图**（MEDIA_INLINE_MAX_CHARS，见 chatroom/mediaref.py）
  //    不再内联 emoji_data，改成 emoji_ref + emoji_chunks（分片取用）。
  //    用户的所有大图（1.3~1.6MB）走的都是这条路 ⇒ 原来只认 emoji_data 的话，
  //    hasMedia 永远是 false ⇒ **重排和「每条带头像」两套机制全都没被触发过**。
  //    语音同理：真语音给 voice_id，大语音给 voice_ref，旧内联数据给 voice_data。
  function hasMediaPayload(m) {
    if (!m) { return false; }
    return !!(m.emoji_data || m.emoji_ref || m.emoji_chunks
      || m.voice_data || m.voice_id || m.voice_ref);
  }

  // 这条消息是不是「纯媒体行」——正文剥掉图注后没剩下字。
  // ⚠️ 不能只看 emoji_data（见上），也不能只看 content：
  //    Bot 的台词常「文字 + 附图」共存（content 是真台词 + 图本体在 emoji_data/ref），
  //    那仍是**文字**行（要排在媒体前面）；只有纯图 / 纯表情包才算媒体行。
  function isMediaOnlyMessage(m) {
    if (!m) { return false; }
    // 语音行算媒体（语音条本身是独立媒体块，哪怕同时带着台词）
    if (m.voice_data || m.voice_id || m.voice_ref) { return true; }
    if (!m.emoji_data && !m.emoji_ref && !m.emoji_chunks) { return false; }
    var body = stripImageCaption(m.content);
    if (!body) { return true; }                       // 纯图 / 纯表情包
    if (/^（图\d+）$/.test(body)) { return true; }     // 纯图片编号行（气泡里不显示）
    return false;
  }

  // 等待收尾专用：语音气泡含文字，不能误当成「文字回复还没来」；
  // 只有纯图片气泡才计作 image reply，而不是任意媒体气泡。
  function isImageOnlyMessage(m) {
    if (!m || (!m.emoji_data && !m.emoji_ref && !m.emoji_chunks)) { return false; }
    var body = stripImageCaption(m.content);
    return !body || /^（图\d+）$/.test(body);
  }

  // ★ 2026-12-21：等待收尾专用 —— 这条回复带的是不是「生图出来的那张图」。
  //   表情包不算数（实测 Bot1 × 爸爸 第 38 幕私聊：文字+表情包 00:01:18 入账，
  //   真图 00:02:30 才入账；老判据用「剥掉图注后正文变了」当图片到，被
  //   [表情包: …] 触发 ⇒ 「等待中」提前 72 秒解除，图还没出来）。
  //   只认两样：生图留档 image_prompt，或正文里的图片图注（[图片] / [图片：…] / [图片×N] / （图N））。
  function isGeneratedImageReply(m) {
    if (!m || m.kind !== "reply") { return false; }
    if (!m.emoji_data && !m.emoji_ref && !m.emoji_chunks) { return false; }
    if (m.image_prompt) { return true; }
    var raw = String(m.content || "");
    if (/\[图片(?:[：:][^\]]*|[ ×xX]\d*)?\]|（图\d+）/.test(raw)) { return true; }
    if (/\[表情包(?:[:：][^\]]*)?\]/.test(raw)) { return false; }
    // 没图注也没留档：只剩「纯媒体行」这一种可能（正文剥掉图注后没字）
    return isImageOnlyMessage(m);
  }

  function isMediaFailureMessage(m) {
    // 认「图片/语音/文字回复 + 生成失败/这次没出来」：短句「图片生成失败，下游审核判定画面违规！」
    // 和历史文案都要认，免得老气泡在页面重载后被当成「还没回」继续等图。
    // 2026-12-24：文本回复失败提示也走气泡，一并纳入判据，避免页面卡在「等待中」。
    return !!(m && /(?:图片|语音|文字回复)(?:这次没出来|生成失败)/.test(String(m.content || "")));
  }

  // ★ 2026-12-09：开启「图片」时 Bot 的回复是**异步两条**——先发「文字气泡」，
  //   再发「图片气泡」。收尾判据只认文字气泡的话，「等待中」会在图片还在
  //   路上时就解除禁用（用户实机反馈）⇒ 这里把「要不要等图片」算清楚。
  //   生图可能失败（插件调绘卷接口失败）⇒ 给了个上限，不死等。
  var IMAGE_REPLY_GRACE_MS = 120000;

  // 私聊对「对方 Bot × 我的角色」的图片开关是否开着。
  function privateWantImage(peerId, myRoleId) {
    var peer = memberById(peerId);
    if (!peer || !peer.bot_id || !myRoleId) { return false; }
    var scope = "private_" + (peer.member_id || peerId) + "_" + myRoleId;
    return mediaStateOf(mediaPref(scope, peer.bot_id).image_on) === 1;
  }

  // 群里某个成员（Bot）的图片开关是否开着。
  function groupWantImage(roomId, memberId) {
    var m = memberById(memberId);
    if (!m || !m.bot_id) { return false; }
    return mediaStateOf(mediaPref(roomId, m.bot_id).image_on) === 1;
  }

  // ★ 2026-12-10：图片开关**起轮快照**（防前后端锁定脱轨）。
  //   老逻辑每轮现场调 groupWantImage/privateWantImage ⇒ 切窗口、成员池刷新、
  //   mediaPrefs 整张替换都可能让「要不要等图片」中途变卦 ⇒ 文字一到就误判
  //   「不用等图」提前 break，按钮/禁用先于后端收口消失（实测 47s 图片被丢）。
  //   现在起轮时算一次存进 turn.want_image_map / ps.turn.want_image，后面只读快照。
  function snapshotGroupWantImage(roomId, expectedBots) {
    var map = {};
    (expectedBots || []).forEach(function (id) { map[id] = groupWantImage(roomId, id); });
    return map;
  }
  // 快照缺失（如账本恢复的旧轮）⇒ 保守返回 true：宁可等到图片/grace 上限，
  // 也不在没有依据时提前解锁（解锁早了比晚了更难补救）。
  function groupWantImageSnapshot(turn, roomId, memberId) {
    var map = (turn || {}).want_image_map;
    if (!map) { return true; }
    return map[memberId] === undefined ? true : !!map[memberId];
  }

  function reorderSegmentMessages(messages) {
    var list = (messages || []).slice();
    var groups = {};       // speaker -> {texts:[], medias:[]}
    var order = [];        // speaker 首次出现顺序
    var narrators = [];    // 旁白原位保留
    list.forEach(function (m, idx) {
      if (!m) { return; }
      if (m.speaker_kind === "narrator" || m.kind === "narrator") {
        narrators.push({ msg: m, idx: idx });
        return;
      }
      // 2026-12-06：按**显示名字**分组，不按 member_id——
      // 同一个「小樱」可能是两个 Bot 账号（小樱一号/二号，id 不同），
      // 用户看到的是同一个名字，图必须跟着她自己的文。
      var speaker = String(m.speaker_name || m.speaker_member_id || "");
      if (!groups[speaker]) {
        groups[speaker] = { texts: [], medias: [] };
        order.push(speaker);
      }
      if (isMediaOnlyMessage(m)) { groups[speaker].medias.push(m); }
      else { groups[speaker].texts.push(m); }
    });
    // 非旁白：按发言人分组，组内文字在前、媒体在后
    var nonNarr = [];
    order.forEach(function (sp) {
      groups[sp].texts.forEach(function (m) { nonNarr.push(m); });
      groups[sp].medias.forEach(function (m) { nonNarr.push(m); });
    });
    // 旁白插回原索引位置（按 idx 升序）
    narrators.forEach(function (n) {
      nonNarr.splice(Math.min(n.idx, nonNarr.length), 0, n.msg);
    });
    return nonNarr;
  }

  // 往一段里追加一条消息：若上一条是同一个人，就把这条并成「不带头像」的那条。
  function appendMessageRow(container, message, frozenOffset, forceNoMerge) {
    var speaker = message.speaker_member_id || "";
    // 2026-12-06：重排后的组内消息全部强制不合并——用户要每条都保留自己的头像，
    // 否则同 speaker 的文字紧跟图会被 merged 成 ghost 空位（绿方块，头像看着「消失」）。
    // 2026-12-07：同一幕里「我的角色」只有第一条显示时间——
    // 容器就是当前幕的 wrap，天然按幕分组；只看已渲染的行，不影响 Bot/旁白。
    var mineSeen = false;
    var kids = container.children;
    for (var k = 0; k < kids.length; k += 1) {
      if (kids[k].dataset && kids[k].dataset.mine === "1") { mineSeen = true; break; }
    }
    var hideTime = mineSeen;
    if (forceNoMerge) {
      container.appendChild(messageRow(message, false, frozenOffset, hideTime));
      return;
    }
    var merged = false;
    for (var i = kids.length - 1; i >= 0; i -= 1) {
      if (kids[i].classList && kids[i].classList.contains("msg")) {
        merged = !!speaker && kids[i].dataset.speaker === speaker;
        // 2026-12-06：带图的消息永不合并——图片是独立视觉块，必须保留自己的头像，
        // 否则旁白让 Bot 出图时图片气泡头像会「消失」（被当成上一条的延续）。
        // ⚠️ 2026-12-07：判据补上 emoji_ref / emoji_chunks / voice_id / voice_ref
        //    （大图走分片 ⇒ emoji_data 为空 ⇒ 原来判不出来 ⇒ 合并成绿方块）。
        if (hasMediaPayload(message)) { merged = false; }
        break;
      }
    }
    // 2026-12-07：把 hideTime 传下去（普通分支——之前漏传导致我方第二条时间没隐藏）
    container.appendChild(messageRow(message, merged, frozenOffset, hideTime));
  }

  function scrollToBottom(box) {
    box.scrollTop = box.scrollHeight;
  }

  // ⚠️ 用户在看老剧情吗？（2026-11-28 用户拍板修复）
  //    判定：距底部超过 80px 就算「正在回顾」——后台轮询重绘时必须保住位置，
  //    不能再无条件 scrollToBottom 把人拽回最新消息（8s 一次，非常烦人）。
  //    在底部附近（≤80px）才跟随新消息滚到底，符合聊天软件惯例。
  function userScrollingBack(box) {
    if (!box) { return false; }
    return (box.scrollHeight - box.scrollTop - box.clientHeight) > 80;
  }

  // 2026-12-24：分页加载状态条（时间线顶部居中）。显示规则：
  // · loading / failed 始终可见（即使已滚离顶部，失败时给可点击重试）；
  // · has_more / 已到最早 只在靠近顶部（≤120px）时显示，避免回看历史时挡视线。
  function timelinePagingContext(box) {
    if (!box) { return null; }
    if (box.id === "private-timeline") {
      if (!state.currentPeerId || !state.privateSpeaker) { return null; }
      var pairKey = privatePairKey(state.currentPeerId, state.privateSpeaker);
      return {
        paging: (state.privateTimelinePaging || {})[pairKey] || null,
        segments: (state.privateTimeline || {})[pairKey] || []
      };
    }
    if (!state.currentRoomId) { return null; }
    return {
      paging: (state.timelinePaging || {})["room:" + state.currentRoomId] || null,
      segments: (state.timeline || {})[state.currentRoomId] || []
    };
  }
  function syncTimelinePager(box) {
    if (!box) { return; }
    var isPrivate = box.id === "private-timeline";
    var host = isPrivate ? $("private-view") : $("stage-view");
    if (!host) { return; }
    var visible = !host.hidden;
    var ctx = timelinePagingContext(box);
    var el = host.querySelector(":scope > .timeline-pager");
    if (!visible || !box.clientHeight || !ctx || !ctx.paging
        || !ctx.paging.initialized || !ctx.segments.length) {
      if (el) { el.remove(); }
      return;
    }
    var paging = ctx.paging;
    var nearTop = box.scrollTop <= 120;
    var loading = !!paging.loadingMore;
    var failed = !!paging.loadError;
    var hasMore = !!paging.hasMore;
    if (!(loading || failed || nearTop)) {
      if (el) { el.remove(); }
      return;
    }
    var label = "";
    var stateName = "";
    var clickable = false;
    if (loading) {
      label = "正在加载更早…";
      stateName = "loading";
    } else if (failed) {
      label = "加载失败，点击重试";
      stateName = "error";
      clickable = true;
    } else if (hasMore) {
      label = "↑ 加载更早";
      stateName = "more";
      clickable = true;
    } else {
      label = "已到最早";
      stateName = "done";
    }
    if (!el) {
      el = document.createElement("button");
      el.type = "button";
      host.appendChild(el);
    }
    var cls = "timeline-pager is-" + stateName;
    if (el.className !== cls) { el.className = cls; }
    if (el.textContent !== label) { el.textContent = label; }
    if (el.disabled !== !clickable) { el.disabled = !clickable; }
    if (clickable) {
      el.title = stateName === "error" ? "重新加载更早的聊天记录" : "加载更早的聊天记录";
      el.onclick = function () { maybeLoadOlderTimeline(box, true); };
    } else {
      el.title = "";
      el.onclick = null;
    }
    var topStr = ((box.offsetTop || 0) + 8) + "px";
    if (el.style.top !== topStr) { el.style.top = topStr; }
  }

  // 2026-12-24：首屏内容不足一屏且还有更早的页时，自动补一页（防死循环由
  // hasMore / 无新增检查兜底；每次渲染后延时 60ms 等布局稳定）。
  var timelineAutofillTimers = {};
  function scheduleAutoFillOlder(box) {
    if (!box) { return; }
    var key = box.id || "timeline";
    if (timelineAutofillTimers[key]) { clearTimeout(timelineAutofillTimers[key]); }
    timelineAutofillTimers[key] = setTimeout(function () {
      delete timelineAutofillTimers[key];
      if (document.hidden || !box.clientHeight || timelineOlderLoading) { return; }
      if (box.scrollHeight > box.clientHeight + 8) { return; }
      maybeLoadOlderTimeline(box);
    }, 60);
  }

  // 2026-12-05：回到底部箭头——只在「回看历史」时出现在聊天窗口底部中央。
  // 跟未读气泡同款尺寸；点击滚到底并自隐（scroll 事件会再同步一次）。
  function syncBottomFloat(box) {
    var pv = $("private-view");
    var sv = $("stage-view");
    var isPrivate = !!(pv && !pv.hidden);
    var host = isPrivate ? pv : sv;
    if (!host) { return; }
    // 只处理当前可见视图对应的 timeline
    var activeBox = isPrivate ? $("private-timeline") : $("timeline");
    if (box && box !== activeBox) { return; }
    if (!activeBox || !activeBox.clientHeight) { return; }
    var show = userScrollingBack(activeBox);
    var btn = host.querySelector(":scope > .bottom-float");
    if (show && !btn) {
      btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bottom-float";   // 箭头由 CSS ::before 画，居中加粗
      btn.title = "回到底部";
      btn.onclick = function () { scrollToBottom(activeBox); };
      host.appendChild(btn);
    } else if (!show && btn) {
      btn.remove();
    }
  }

  // ── 滚动位置管理（2026-12-01 重做）──────────────────────────────
  // ① **贴底跟随**（stick）：用户停在底部时，新消息、尤其是**图片后加载把高度撑大**，
  //    都自动重新贴底。旧实现拿「离底 > 80px」当用户意图的替身 ⇒ 图片加载把视图
  //    顶上去后会被误判成「他在看老剧情」，此后每次重绘都忠实保住这个假位置
  //    ⇒ 永远停半路/顶端（实测症状）。
  // ② **用户回看不被抢**：用户真的往上滚（滚动事件）后只保位置、不贴底
  //    —— 不复活 2026-11-28 那个「按时把人拽回底部」的 bug。
  // ③ **隐藏→可见补位**：切去别的宿主页面时整个 iframe 会被销毁重建；重建后的
  //    首绘常常发生在「还没排版 / 面板还藏着」的时刻（高度 0，scrollTop 读写皆废）。
  //    等面板真正可见（ResizeObserver 抓到 0→有高度）再按记忆补位；没有记忆
  //    （刚重建）就贴底，不能停在顶端旧消息（实测症状）。
  var scrollState = {};
  // 2026-12-09：按会话记住阅读位置 —— 切房间/切私聊对象后回到上次停留处，
  // 不再无条件贴底（只有上次本来就在底部才继续跟随新消息）。
  var scrollByConv = {};

  // 2026-12-05：折叠/展开的「视觉锚点」——以被点的「折叠此处」按钮所在段的
  // 分隔线为锚，记它距视口顶部的偏移；重绘后把同一分隔线放回同一位置。
  // 这样鼠标光标钉在按钮上，不会被折叠掉的内容顶开（也不管是不是第一幕）。
  var foldScrollAnchor = null;

  function captureFoldAnchor(box, btn) {
    if (!box || !box.clientHeight) { foldScrollAnchor = null; return; }
    var seg = btn ? btn.closest(".segment") : null;
    if (!seg) { foldScrollAnchor = null; return; }
    var divider = seg.querySelector(".beat-divider");
    if (!divider) { foldScrollAnchor = null; return; }
    var index = Array.prototype.indexOf.call(box.querySelectorAll(":scope > .segment"), seg);
    if (index < 0) { foldScrollAnchor = null; return; }
    // 分隔线距视口顶部的像素（可为负：按钮在视口上方）
    var offset = divider.getBoundingClientRect().top - box.getBoundingClientRect().top;
    foldScrollAnchor = { index: index, offset: offset };
  }

  function applyFoldAnchor(box) {
    var a = foldScrollAnchor;
    foldScrollAnchor = null;
    if (!a || !box || !box.clientHeight) { return false; }
    var seg = box.querySelectorAll(":scope > .segment")[a.index];
    var divider = seg && seg.querySelector(".beat-divider");
    if (!divider) { return false; }
    // 重绘后同一分隔线的新偏移，差值就是要补的 scrollTop
    var now = divider.getBoundingClientRect().top - box.getBoundingClientRect().top;
    var delta = now - a.offset;
    if (Math.abs(delta) > 0.5) { box.scrollTop += delta; }
    return true;
  }

  function scrollKey(box) { return (box && box.id) || "box"; }

  function boxScrollState(box) {
    var key = scrollKey(box);
    var st = scrollState[key];
    if (!st) { st = scrollState[key] = {stick: true, top: 0, valid: false, pending: false, visible: false}; }
    return st;
  }

  // 重绘前：记下「当前在哪、是不是贴底」（没有布局时不覆盖，保住上次可见的快照）
  function snapshotScroll(box) {
    var st = boxScrollState(box);
    if (!box.clientHeight) { return; }
    st.top = box.scrollTop;
    st.stick = !userScrollingBack(box);
    st.valid = true;
  }

  // 重绘后：贴底就滚到新高度（跟随新消息/图片加载），否则回原位
  function applyScrollAfterRender(box, keepScroll, skipDelayed) {
    var st = boxScrollState(box);
    if (applyFoldAnchor(box)) { return; }   // 折叠/展开：按段锚点恢复，位置不漂
    if (keepScroll) { box.scrollTop = st.top; return; }
    if (!st.stick) { box.scrollTop = st.top; return; }
    box.scrollTop = box.scrollHeight;
    // 2026-12-08：换会话时不再 150ms 后二次贴底，否则消息区会再跳一下
    if (skipDelayed) { return; }
    // ⚠️ 图片解码/排版常常**在 <img> 已加载完之后**才把高度撑开（内联 data URI
    //    尤其如此，load 事件早就错过）⇒ 稍后按同一「贴底」意图再补一次。
    //    用户在这 150ms 里往上滚（滚动事件会把 stick 置假）就不补，不抢人。
    setTimeout(function () {
      var now = boxScrollState(box);
      if (now.stick && !document.hidden && box.clientHeight) { box.scrollTop = box.scrollHeight; }
    }, 150);
  }

  // 重新可见时补位：有记忆且用户当时在回看 ⇒ 回原位；否则（含刚重建、无记忆）贴底
  function restoreAfterReveal(box) {
    var st = boxScrollState(box);
    if (!box.clientHeight) { return; }   // 还不可见 ⇒ 留着下次再试
    st.pending = false;
    if (st.valid && !st.stick) { box.scrollTop = st.top; }
    else { box.scrollTop = box.scrollHeight; }
  }

  // 换房间 / 换私聊对象：先记住旧会话的阅读位置，再按新会话的记忆恢复。
  // 2026-12-09 用户拍板：不再无条件贴底 —— 回到上次停留的地方；
  // 只有上次本来就在底部（或从未访问过）才继续贴底。
  // 返回 true = 确实换了会话（此时不要再用旧内容的滚动位置做快照）
  function resetScrollForConversation(box, convKey) {
    var st = boxScrollState(box);
    if (st.conv === convKey) { return false; }
    var bkey = scrollKey(box);
    // 隐藏期间高度为 0，读写 scrollTop 都是假的 ⇒ 别污染记忆
    if (st.conv && box.clientHeight) {
      scrollByConv[bkey + "::" + st.conv] = {
        top: box.scrollTop,
        atBottom: !userScrollingBack(box)
      };
    }
    st.conv = convKey;
    var mem = scrollByConv[bkey + "::" + convKey];
    if (mem && !mem.atBottom) {
      st.top = mem.top;
      st.stick = false;    // 上次在回看 ⇒ 恢复原位，applyScrollAfterRender 会照此写回
      st.valid = true;
    } else {
      st.stick = true;
      st.valid = false;
      st.top = 0;
    }
    return true;
  }

  function installScrollRestore() {
    ["timeline", "private-timeline"].forEach(function (id) {
      var box = $(id);
      if (!box) { return; }
      var st = boxScrollState(box);
      // 用户滚动 ⇒ 更新「是否贴底」。程序化滚动触发的 scroll 也会走到这里，
      // 但结果与程序化的意图一致（滚到底=贴底、回原位=回看），不会打架。
      box.addEventListener("scroll", function () {
        if (!box.clientHeight) { return; }
        st.top = box.scrollTop;
        st.stick = !userScrollingBack(box);
        st.valid = true;
        syncBottomFloat(box);   // 2026-12-05：回看历史时显示「回到底部」箭头
        // 2026-12-24：滚到顶按游标拉更早一页
        if (box.scrollTop <= 80) { maybeLoadOlderTimeline(box); }
        syncTimelinePager(box);
      });
      // 图片后加载把高度撑大：贴底时重新贴底，别把视图顶在半路
      box.addEventListener("load", function (event) {
        if (event.target && event.target.tagName === "IMG"
            && st.stick && !document.hidden && box.clientHeight) {
          box.scrollTop = box.scrollHeight;
        }
      }, true);
      // 面板从「没布局/被藏起来」变成可见 ⇒ 补位（iframe 重建、页内切视图都走这里）
      if (typeof ResizeObserver !== "undefined") {
        var lastVisible = box.clientHeight > 0;
        st.visible = lastVisible;
        new ResizeObserver(function () {
          var visibleNow = box.clientHeight > 0;
          if (visibleNow && !lastVisible) {
            restoreAfterReveal(box);
            syncTimelinePager(box);
            scheduleAutoFillOlder(box);
          }
          lastVisible = visibleNow;
          st.visible = visibleNow;
        }).observe(box);
      }
    });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) { return; }
      ["timeline", "private-timeline"].forEach(function (id) {
        var box = $(id);
        if (!box) { return; }
        if (boxScrollState(box).pending) { restoreAfterReveal(box); }
        syncTimelinePager(box);
        scheduleAutoFillOlder(box);
      });
      // ★ 2026-12-10：回到页面立刻补算等待计时 + 重建被节流的定时器
      resumeElapsedOnVisible();
      // 隐藏期间暂停后台轮询 ⇒ 回到可见时立刻补一次（busy 防重入）
      if (state.ready) { runBackgroundRefresh(); }
    });
    // 宿主切走/切回插件页时可能只触发 focus 而不触发 visibilitychange ⇒ 双保险
    window.addEventListener("focus", resumeElapsedOnVisible);
  }

  function renderPrivate(keepScroll) {
    activeClockScope = "private";  // 消息时分按私聊当前流的剧情偏移换算
    // 2026-12-05：任何私聊重绘（切对象/切角色/刷新）都重算「停止本轮」归属，
    // 别让 A 对的按钮跑到 B 对窗口里。
    syncStopPrivateTurnButton();
    var box = $("private-timeline");
    var convChanged = resetScrollForConversation(
      box, String(state.currentPeerId || "") + "::" + String(state.privateSpeaker || "")
    );
    // ⚠️ 隐藏期间不动滚动条（理由同 renderTimeline）：布局高度为 0 时读写的
    //    都是假 0，回来就钉在顶端；标记 pending，由恢复回调在可见时补位。
    //    只有「上一次也可见」才信任当前位置做快照（同上：新显示的面板默认贴底）。
    var st = boxScrollState(box);
    var hiddenNow = document.hidden || !box.clientHeight;
    if (!hiddenNow && !convChanged && st.visible) { snapshotScroll(box); }
    preservePlayingVoices(box);
    // 标题按「对方 × 我方角色」拼，跟有没有线程无关。
    // 对方从受管 Bot / 成员池里找（私聊列表的数据源），不再依赖 state.peers。
    var peer = null;
    (state.managedBots || []).some(function (item) {
      if (item.peer_member_id === state.currentPeerId) {
        peer = { member_id: item.peer_member_id, display_name: item.peer_name || item.bot_name };
        return true;
      }
      return false;
    });
    if (!peer) { peer = memberById(state.currentPeerId); }
    var myName = "";
    state.myRoles.forEach(function (item) {
      if (item.member_id === state.privateSpeaker) { myName = item.display_name; }
    });
    // 2026-12-04：没选中「我的角色」⇒ 不显示「我 ⇄ XX」标题（红框那种空占位很碍眼）。
    //    有可用私聊但没选我方角色时，标题留空；选中后才拼「角色 ⇄ 对方」。
    $("private-title").textContent = !hasUsablePrivatePair()
      ? "无可用私聊"                      // 2026-12-03：没我的角色 / 私聊对象全禁用
      : (!myName ? "" : (peer ? (myName + " ⇄ " + peer.display_name) : "私聊"));
    // 2026-12-13：纯看「麦麦Bot」列表 DOM —— 一个 li 都没有（全被搬成傀儡Bot）⇒
    // 聊天区遮盖，只给「无可用聊天」；不掺状态/配对判断，避免自作聪明误伤。
    var botListEl = $("private-peers");
    if (botListEl && botListEl.querySelectorAll("li").length === 0) {
      clearBoxChildren(box);
      var noBot = document.createElement("div");
      noBot.className = "empty";
      noBot.textContent = "无可用聊天";
      box.appendChild(noBot);
      renderTruncateBubble("private");
      restorePlayingVoices(box);
      syncFreezeUi();
      syncTimelinePager(box);
      if (window.__maiknockSyncBeatNav) { window.__maiknockSyncBeatNav(); }
      return;
    }
    // ★ 2026-12-04：对方 Bot 已在任一群聊 ⇒ 隐藏私聊时光机。
    //    群聊时间线对该 Bot 的所有聊天流统一；私聊再单独拨会拨出独特时间。
    syncPrivateTimeMachineVisibility();

    var segments = segmentsOf("private");
    if (!segments.length) {
      clearBoxChildren(box);
      var empty2 = document.createElement("div");
      empty2.className = "empty";
      // 2026-12-24：线程元数据/当前对时间线还在按需加载时，别误报「还没有聊天记录」
      //（历史数据一直在账本里，只是懒加载 + 分页拉取尚未返回）。
      var pairKeyForLoading = privatePairKey(state.currentPeerId, state.privateSpeaker);
      var pagingForLoading = state.privateTimelinePaging[pairKeyForLoading] || null;
      var threadForLoading = findPrivateThread(state.currentPeerId, state.privateSpeaker);
      var timelineLoading = (state.currentPeerId && state.privateSpeaker)
        && (!state.privateThreadsLoaded
          || (threadForLoading && !(pagingForLoading && pagingForLoading.initialized)));
      if (pagingForLoading && pagingForLoading.loadError) {
        empty2.style.cursor = "pointer";
        empty2.textContent = "加载失败，点击重试";
        empty2.onclick = function () {
          var pk = privatePairKey(state.currentPeerId, state.privateSpeaker);
          loadPrivateTimeline(state.currentPeerId, state.privateSpeaker, true, true).then(function () {
            if (privatePairKey(state.currentPeerId, state.privateSpeaker) === pk) { renderPrivate(); }
          });
        };
      } else if (timelineLoading) {
        empty2.textContent = "加载中…";
      } else {
        // ⚠️ **空态**（2026-11-26 用户拍板）：没有可用私聊对象 ⇒ 给出明确指引
        empty2.textContent = !(state.managedBots || []).length
          ? "无可用聊天，麦麦Bot区域无可用对象。"
          : (peer
            ? "和「" + peer.display_name + "」还没有聊天记录。"
            : "还没有私聊线程。");
      }
      box.appendChild(empty2);
      renderTruncateBubble("private");  // 同群聊：重绘后恢复确认气泡
      restorePlayingVoices(box);
      syncFreezeUi();   // 2026-12-06：重绘后重施冻结
      syncTimelinePager(box);
      if (window.__maiknockSyncBeatNav) { window.__maiknockSyncBeatNav(); }
      return;
    }
    pruneVoidedFoldIds("private", segments);
    renderSegmentsIntoBox(box, segments, "private", convChanged);
    if (hiddenNow) { st.pending = true; }
    else { applyScrollAfterRender(box, keepScroll, convChanged); }
    renderTruncateBubble("private");    // ⚠️ 任何重绘都要恢复气泡
    restorePlayingVoices(box);
    syncUnreadPeer(state.currentPeerId, state.privateSpeaker);
    // 2026-12-12：这一对的消息此刻就在眼前（私聊视图可见 + 贴在底部）⇒ 直接算已读。
    //   切角色/切对象后重绘时不一定触发 scroll 事件，靠这里清掉这一对的未读；
    //   别的对（别的我方角色，如傀儡 22）的未读不动。
    var _pv = $("private-view");
    if (_pv && !_pv.hidden && !userScrollingBack(box)) {
      clearUnread("peer", peerPairKey(state.currentPeerId, state.privateSpeaker));
    }
    refreshUnreadBadges();
    updateSuggestButtons();  // 2026-12-13：私聊重绘后重算「替我想」归属（防时隐时现）
    syncFreezeUi();   // 2026-12-06：重绘后重施冻结（新画的「回到此处」要重新禁掉）
    syncTimelinePager(box);
    if (window.__maiknockSyncBeatNav) { window.__maiknockSyncBeatNav(); }
    scheduleAutoFillOlder(box);
  }

  // 「最近和当前操作角色聊过」的时间：新后端线程元数据带 last_at（完整时刻），
  // 旧后端/探针兜底仍从内联 segments 的最后一条消息 time 取；没聊过返回空串。
  function threadLastStamp(thread) {
    if (!thread) { return ""; }
    if (thread.last_at) { return String(thread.last_at); }
    var msgs = [];
    (thread.segments || []).forEach(function (seg) {
      (seg.messages || []).forEach(function (msg) { msgs.push(msg); });
    });
    if (!msgs.length) { return ""; }
    return String(msgs[msgs.length - 1].time || "");
  }

  function lastChatTime(peerMemberId) {
    var myId = state.privateSpeaker;
    if (!myId) { return ""; }
    var latest = "";
    (state.privateThreads || []).forEach(function (thread) {
      if (thread.peer_member_id !== peerMemberId || thread.my_member_id !== myId) { return; }
      var t = threadLastStamp(thread);
      if (t > latest) { latest = t; }
    });
    return latest;
  }

  // 「当前操作的角色最近聊过哪个 Bot」：取该角色名下所有私聊线程里最后活动时刻
  // 最晚的那个 peer；没聊过返回空串（调用方保持当前选择不变）。
  function latestPeerFor(myRoleId) {
    if (!myRoleId) { return ""; }
    var bestPeer = "";
    var bestTime = "";
    (state.privateThreads || []).forEach(function (thread) {
      if (thread.my_member_id !== myRoleId || !thread.peer_member_id) { return; }
      var t = threadLastStamp(thread);
      if (!t) { return; }
      if (!bestPeer || t > bestTime) {
        bestPeer = thread.peer_member_id;
        bestTime = t;
      }
    });
    return bestPeer;
  }

  // 手动刷新「麦麦Bot」：重新向宿主拉一次 bootstrap，只更新私聊相关的数据。
  // 页面本身不轮询，这是唯一的主动拉取入口。
  async function refreshPrivatePeers() {
    var btn = $("refresh-peers-btn");
    if (btn) { btn.disabled = true; }
    // 记住当前选中，刷新后尽量保住（对方若已不在名单里才回退到第一个）
    var keepPeerId = state.currentPeerId;
    var keepSpeakerId = state.privateSpeaker;
    try {
      var data = await enqueueQuery("bootstrap");
      if (data.member_pool) { state.memberPool = data.member_pool; }
      if (data.my_roles) { state.myRoles = data.my_roles; }
      if (data.managed_bots) { state.managedBots = data.managed_bots; }
      // ⚠️ 房间「群员 → 添加」的候选来自 state.peers（上游名单），刷新时一并更新
      //    （2026-12-01 实测：新建的宿主 Bot 在私聊对象里看得到，群员下拉却选不到）。
      if (data.peers) { state.peers = data.peers; }
      if (data.private_threads && data.private_threads.length) {
        state.privateThreads = data.private_threads;
        clearPrivateTimelineCache(); // 线程快照变了，旧的重绘缓存作废
      }
      // 当前对方：还在名单里就保留，否则回退到第一个
      var ids = (state.managedBots || []).map(function (b) { return b.peer_member_id; });
      state.currentPeerId = ids.indexOf(keepPeerId) >= 0 ? keepPeerId : (ids.length ? ids[0] : null);
      // 当前操作角色：还在角色列表里就保留，否则回退到第一个
      var roleIds = (state.myRoles || []).map(function (m) { return m.member_id; });
      state.privateSpeaker = roleIds.indexOf(keepSpeakerId) >= 0
        ? keepSpeakerId : (roleIds.length ? roleIds[0] : "");

      renderPrivatePeers();
      renderMyRoles();
      renderPrivate();
      renderMembers();          // 群员下拉的候选（state.peers）也变了 ⇒ 重建添加组件
      renderPrivateTurnState();
      // ⚠️ 真模式下私聊线程要单独拉（bootstrap 的 private_threads 是懒加载空表）
      clearPrivateTimelineCache();
      await loadPrivateThreads();
      clearPrivateError();
    } catch (error) {
      showPrivateError("刷新失败：" + (error && error.message ? error.message : error));
    } finally {
      if (btn) { btn.disabled = false; }
    }
  }

  // 私聊对象 = 宿主的**全部受管 Bot**（默认全展示，不提供增删）。
  // 排序：最近和「当前操作的角色」聊过的排上面；没聊过按名字首字母。
  function renderPrivatePeers() {
    var box = $("private-peers");
    box.innerHTML = "";
    updateComposerDisabled();     // 空态禁用（受管 Bot 变化时要刷新）
    var bots = (state.managedBots || []).map(function (managed) {
      // 补全展示字段：受管名单只有 bot_id / peer_member_id / peer_name
      var full = memberById(managed.peer_member_id) || {};
      return {
        member_id: managed.peer_member_id,
        bot_id: managed.bot_id || "",
        display_name: full.display_name || managed.peer_name || managed.bot_name || "未命名 Bot",
        bot_name: managed.bot_name || "",
        // 头像以解析后的成员池为准（配置名 + 磁盘原图）；轮询带回来的新值兜底
        avatar: full.avatar || managed.avatar || "🤖",
        status: managed.status || full.status || "",
        last: lastChatTime(managed.peer_member_id)
      };
    });
    // 2026-12-05：拖拽换位置后按 state.peerOrder（后端 _peer_order）排；
    // 没拖过（peerOrder 为空）仍按最近聊天时间排，保留原习惯。
    var peerOrder = state.peerOrder || [];
    bots.sort(function (a, b) {
      if (peerOrder.length) {
        var ia = peerOrder.indexOf(a.member_id);
        var ib = peerOrder.indexOf(b.member_id);
        if (ia >= 0 && ib >= 0 && ia !== ib) { return ia - ib; }
      }
      if (a.last !== b.last) {
        if (!a.last) { return 1; }
        if (!b.last) { return -1; }
        return a.last < b.last ? 1 : -1;
      }
      return a.display_name.localeCompare(b.display_name, "zh-CN");
    });

    // 2026-12-15：当前选中的「对方 Bot」已不在受管名单里（例如刚被转成傀儡 Bot）
    //   ⇒ 自动转移到名单里第一个可用 Bot；一个正常 Bot 都没有 ⇒ 置空（显示无可用聊天）。
    //   同时按聊天流隔离切换草稿（旧对象草稿先存，取新对象这一对的草稿）。
    var botIds = bots.map(function (b) { return b.member_id; });
    if (!state.currentPeerId || botIds.indexOf(state.currentPeerId) < 0) {
      var autoNext = bots.find(function (b) { return !isPeerUnavailable(b.member_id); })
        || bots[0] || null;
      var autoId = autoNext ? autoNext.member_id : null;
      if (autoId !== state.currentPeerId) {
        if (state.currentPeerId) { savePrivateDraft(); }
        state.currentPeerId = autoId;
        loadPrivateDraft();
        refreshPrivateTimeConsistency();
        (function (newPeer) {
          if (!newPeer || !state.privateSpeaker) { return; }
          loadPrivateTimeline(newPeer, state.privateSpeaker, false, true).then(function () {
            if (state.currentPeerId === newPeer) { renderPrivate(); }
          });
        })(autoId);
      }
    } else if (state.currentPeerId && isPeerUnavailable(state.currentPeerId)) {
      // 2026-12-05：当前选中的 Bot 若被禁用 ⇒ 自动转移给名单里下一个可用 Bot，
      // 不让「当前选中」停在点不动的禁用行上。按当前排序顺序找第一个可用的。
      var next = bots.find(function (b) { return !isPeerUnavailable(b.member_id); });
      if (next && next.member_id !== state.currentPeerId) {
        savePrivateDraft();
        state.currentPeerId = next.member_id;
        loadPrivateDraft();
        refreshPrivateTimeConsistency();
        (function (newPeer) {
          if (!newPeer || !state.privateSpeaker) { return; }
          loadPrivateTimeline(newPeer, state.privateSpeaker, false, true).then(function () {
            if (state.currentPeerId === newPeer) { renderPrivate(); }
          });
        })(next.member_id);
      }
    }
    $("private-peer-count").textContent = bots.length + " 个";
    var currentPeer = state.currentPeerId;
    bots.forEach(function (peer) {
      var li = document.createElement("li");
      li.setAttribute("data-peer-id", peer.member_id);
      // 2026-12-08：拖拽触发范围从整行缩到 div.member-text
      li.classList.add("draggable-row");
      var unavailable = !botAvailable(peer.status);
      // ⚠️ 2026-12-05 修复：这里原来是 li.className = ... 直接赋值，
      //    把刚加的 draggable-row 抹掉了 ⇒ 拖拽目标指示线（.draggable-row.is-drop-*）从不命中。
      //    必须用 classList.add，别再改回 className 赋值。
      li.classList.add(unavailable ? "is-unavailable" : "is-clickable");
      var isCurrent = peer.member_id === currentPeer;
      if (isCurrent) { li.classList.add("is-current"); }
      // 悬浮提示只对「点了真会切换」的行出现：已选中的行没有切换动作，别再提示
      li.title = unavailable ? "当前Bot不可用，请前往宿主侧检查它的状态。" : (isCurrent ? "" : "点一下切到这个私聊");

      // 2026-12-09：双击开「角色弹窗」只绑头像 —— 名字块留给单击切换 / 拖拽。
      var identity = document.createElement("div");
      identity.className = "peer-identity";
      li.appendChild(identity);

      var avatar = document.createElement("div");
      avatar.className = "avatar is-bot";
      fillAvatar(avatar, peer.avatar, peer.display_name.slice(0, 1));
      // 2026-12-12：从双击改为单击打开详情，提示同步改成「点击打开详情」
      avatar.title = "点击打开详情";
      avatar.onclick = function (event) {
        event.stopPropagation();
        openRoleDetail(peer.member_id, peer.display_name, peer.bot_name);
      };
      identity.appendChild(avatar);

      var text = document.createElement("div");
      text.className = "member-text";
      text.draggable = true;   // 2026-12-08：只有名字块能拖起整行
      var name = document.createElement("div");
      name.className = "member-name";
      name.textContent = peer.display_name;
      var sub = document.createElement("div");
      sub.className = "member-sub";
      sub.textContent = peer.bot_name || "麦麦Bot";
      text.appendChild(name);
      text.appendChild(sub);
      identity.appendChild(text);

      // 不可用的 Bot：整行标红、提示改文案、点不动（左栏其他 Bot 照常可切）
      if (!unavailable) {
        li.onclick = function () { switchPeer(peer.member_id); };
      }
      // 2026-12-08：状态标签 + 生图/生语音 上下叠加（原来并排把名字挤成竖排三行）
      var statusStack = null;
      // 2026-12-09：状态标签统一放这一层横排容器（已锁定 / 回复中 / 不可用并排）
      var badgeRow = document.createElement("div");
      badgeRow.className = "peer-status-badges";
      // 2026-12-04 用户要求：Bot 进了任一房间 ⇒ 私聊行里的「编辑 / 重置数据」入口全部隐藏。
      // 判据与「时光机」隐藏一致（peerInGroup）：群聊共用一条剧情时间，私聊侧再拨会把它拨歪。
      // 退群后重新渲染私聊名单即自动恢复，不用手动开关。
      if (unavailable) {
        // 2026-12-05：禁用 Bot 整行不可操作 —— 不渲染任何按钮，只显示提示
        var disabledHint = document.createElement("span");
        disabledHint.className = "peer-unavailable-hint";   // 2026-12-07：红色独立标签
        disabledHint.textContent = "不可用";
        disabledHint.title = "当前Bot不可用，请前往宿主侧检查它的状态。";
        // 2026-12-08：禁用行也用竖排容器 —— 红标签在上，下面留空占住按钮位
        statusStack = document.createElement("div");
        statusStack.className = "peer-actions-stack";
        badgeRow.appendChild(disabledHint);
        statusStack.appendChild(badgeRow);
        li.appendChild(statusStack);
      } else if (peerInGroup(peer.member_id)) {
        // 2026-12-08：行内「编辑 / 重置数据」已删除 —— 两处功能统一走
        //   双击头像+名字块打开的详情弹窗（同步剧情时间 / 重置插件数据两页）。
        // 2026-12-07：已入群的 Bot —— 原「锁定中」太含糊，改成直意的短标签
        // 「已入群 · 时间锁定」：点明原因（入群）+ 后果（时间锁），悬浮给完整解释。
        // 纯展示、不影响整行点击切换；退出群聊后自动恢复可编辑。
        // 2026-12-11：文案改回它真正的意思。旧的「已锁定」与本次新增的「时间锁
        //   （剧情时间不随现实增长）」撞名 —— 同屏出现两个「锁定」必然被误解。
        //   这里表达的是「已入群 ⇒ 私聊侧不能改时间」，与时间锁无关。
        var locked = document.createElement("span");
        locked.className = "peer-lock-hint";
        locked.textContent = "已入群";
        locked.title = "已加入群聊：私聊侧不能单独改剧情时间；剧情时间与时间锁请到「房间」行统一管理。";
        // 竖排容器：状态在上，媒体开关在下（下方 append），名字块因此能占满中间宽度
        statusStack = document.createElement("div");
        statusStack.className = "peer-actions-stack";
        badgeRow.appendChild(locked);
        statusStack.appendChild(badgeRow);
        li.appendChild(statusStack);
      }
      // 2026-12-08：没有状态标签（含禁用行）也建同样的竖排容器，上面放一个不可见的空标签占位，
      // 让右侧内容跟有状态标签的行一样落在第二层，对齐保持一致。
      if (!statusStack) {
        statusStack = document.createElement("div");
        statusStack.className = "peer-actions-stack";
        var emptyHint = document.createElement("span");
        emptyHint.className = "peer-lock-hint peer-lock-placeholder";
        badgeRow.appendChild(emptyHint);
        statusStack.appendChild(badgeRow);
        li.appendChild(statusStack);
      }
      // 禁用行没有媒体按钮，但下层按钮位仍要空出来，跟其他行保持同一布局
      // （没选「我的角色」时同理：这一对还不存在，开关无处可放）
      if ((unavailable || !state.privateSpeaker) && statusStack) {
        var disabledSpacer = document.createElement("span");
        disabledSpacer.className = "peer-lock-hint peer-lock-placeholder";
        badgeRow.appendChild(disabledSpacer);
      }
      // 媒体开关（2026-12-08）：私聊窗口也是一条聊天流。
      // ★ 开关按「聊天流」隔离：scope = private_<对方>_<我的角色>；
      //   「当前选中的我的角色」只用来定位是哪条流，不是开关的归属。
      // ★ 2026-12-12 用户纠正：按钮挂在谁身上，谁就排提示词第一个 ——
      //   这里是「麦麦Bot-对方行」⇒ "测试机 ⇄ 伊伊"；
      //   「我的角色」里的傀儡行 ⇒ "伊伊 ⇄ 测试机"（见 myRoleRow）。
      //   现在 Bot 也能进「我的角色」，同一只 Bot 两处都可能出现，光看窗口分不清。
      var prefRoleId = state.privateSpeaker || "";
      var prefRole = memberById(prefRoleId) || {};
      var prefPair = prefRoleId
        ? ((peer.display_name || "对方") + " ⇄ " + (prefRole.display_name || "我"))
        : "";
      var prefScope = "private_" + peer.member_id + "_" + prefRoleId;
      if (!unavailable && peer.bot_id && prefRoleId) {
        var imagePrefBtn = mediaPrefButton(prefScope, peer.bot_id, "图片", "image", prefPair);
        var voicePrefBtn = mediaPrefButton(prefScope, peer.bot_id, "语音", "voice", prefPair);
        if (statusStack) {
          // 外层竖排（状态在上），内层横排（两个开关并排在下）
          var mediaRow = document.createElement("div");
          mediaRow.className = "peer-media-btns";
          mediaRow.appendChild(imagePrefBtn);
          mediaRow.appendChild(voicePrefBtn);
          statusStack.appendChild(mediaRow);
        } else {
          li.appendChild(imagePrefBtn);
          li.appendChild(voicePrefBtn);
        }
      }
      box.appendChild(li);
    });
    updateWindowDisabled();   // 麦麦Bot 列表变化后同步「聊天 + 消息编辑」窗口禁用态
    updateProactiveEntryBtn();  // 「麦麦找你」入口按钮跟着「有没有可用 Bot」联动
    refreshUnreadBadges();
    syncPrivateWaitingMarks();  // 2026-12-06：刷「回复中」标记
  }

  // 2026-12-15：我方傀儡 Bot 是否在「替我想」等待中 —— badge 要挂在「我的角色」行
  function myRoleIsSuggesting(roleId) {
    var keys = Object.keys(state.privateTurns || {});
    for (var i = 0; i < keys.length; i += 1) {
      var turn = state.privateTurns[keys[i]] && state.privateTurns[keys[i]].turn;
      if (turn && turn.suggest && String(turn.my_member_id || "") === String(roleId || "")) { return true; }
    }
    return false;
  }

  // 私聊对象行上的「回复中」标记（2026-12-06）：
  //   用户切到别的对象时，靠这个一眼看得出「谁还在回」。
  //   只看 DOM，不动状态（状态在 state.privateTurns 里）。
  function syncPrivateWaitingMarks() {
    var rows = document.querySelectorAll("#private-peers > li");
    for (var i = 0; i < rows.length; i += 1) {
      var li = rows[i];
      var peerId = li.getAttribute("data-peer-id") || "";
      var old = li.querySelector(".peer-waiting");
      if (privatePeerIsWaiting(peerId)) {
        if (!old) {
          var badge = document.createElement("span");
          badge.className = "peer-waiting";
          badge.textContent = "回复中";
          badge.title = "这个 Bot 正在回复，切过去能看到等待时长";
          // 2026-12-09：跟「已锁定」放进同一条横排状态容器，并排在媒体按钮上方
          var stack = li.querySelector(":scope > .peer-actions-stack");
          var badgeRow = stack && stack.querySelector(".peer-status-badges");
          if (badgeRow) {
            var ph = badgeRow.querySelector(".peer-lock-placeholder");
            if (ph) { ph.hidden = true; }   // 占位标签给「回复中」让位，不多一层空白
            badgeRow.appendChild(badge);
          } else if (stack) {
            var media = stack.querySelector(".peer-media-btns");
            if (media) { stack.insertBefore(badge, media); }
            else { stack.appendChild(badge); }
          } else {
            var textBox = li.querySelector(".member-text");
            if (textBox && textBox.parentNode) {
              textBox.parentNode.insertBefore(badge, textBox.nextSibling);
            } else {
              li.appendChild(badge);
            }
          }
        }
      } else if (old) {
        old.remove();
        var stack2 = li.querySelector(":scope > .peer-actions-stack");
        var row2 = stack2 && stack2.querySelector(".peer-status-badges");
        var ph2 = row2 && row2.querySelector(".peer-lock-placeholder");
        if (ph2) { ph2.hidden = false; }
      }
    }
    // 2026-12-15：「替我想」干活的是我方傀儡 Bot ⇒「回复中」挂到「我的角色」那一行。
    var myRows = document.querySelectorAll("#my-roles > li[data-member-id]");
    for (var j = 0; j < myRows.length; j += 1) {
      var myLi = myRows[j];
      var myOld = myLi.querySelector(".peer-waiting");
      if (myRoleIsSuggesting(myLi.getAttribute("data-member-id") || "")) {
        if (!myOld) {
          var myBadge = document.createElement("span");
          myBadge.className = "peer-waiting";
          myBadge.textContent = "回复中";
          myBadge.title = "这个角色正在替我想台词，完成后自动填到消息窗";
          var myStack = myLi.querySelector(":scope > .member-actions-stack");
          var myBadgeRow = myStack && myStack.querySelector(".role-status-badges");
          if (myBadgeRow) {
            var myPh = myBadgeRow.querySelector(".role-status-placeholder");
            if (myPh) { myPh.hidden = true; }   // 让位给「回复中」，不叠两层空白
            myBadgeRow.appendChild(myBadge);
          } else {
            myLi.appendChild(myBadge);
          }
        }
      } else if (myOld) {
        myOld.remove();
        var myStack2 = myLi.querySelector(":scope > .member-actions-stack");
        var myBadgeRow2 = myStack2 && myStack2.querySelector(".role-status-badges");
        var myPh2 = myBadgeRow2 && myBadgeRow2.querySelector(".role-status-placeholder");
        if (myPh2) { myPh2.hidden = false; }
      }
    }
  }


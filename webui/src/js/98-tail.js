  /* ═══════════════════════════════════════════════════════════════════
     2026-12-06：聊天室音效（方案 C，素材 webui/sfx/c_*.wav）
     · 只给指定绿色组件 + Bot 回复响，其他操作静音
     · AudioContext 首次用户点击后 resume() 解锁（浏览器自动播放限制）
     · 静音开关存 localStorage；不改动现有 HTML 结构，按钮动态创建
     ═══════════════════════════════════════════════════════════════════ */
  /* [SFX_ASSETS] 音效资源（旧版备份在 backups/legacy_audio_data_uris.json） */
  var sfx = (function () {
    // 2026-12-06：音频内嵌为 data URI —— 插件页面由宿主代理提供，相对路径拿不到静态文件
    var FILES = {
      reply: "data:audio/wav;base64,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",
      action: "data:audio/wav;base64,UklGRiQKAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAKAAAAALgAaAL6A4UE2gN7AvwAaP8f/Yn58fT68BHwC/TM/OQHihF/FrMVoRAfCmgEwP+Y+kDz5+l94ZHeveQc9IAIJRvzJXomyh6zE48JtwFC+kzwHeP+1TTPiNRv50QD/R5zMb000SsmHSgPogQN/OvxheRV1mXN7c8/4KT6nBbxKh4ymSywH9wR+gav/uP1JOqG3PfRsdBP3Afz3g3mI4ouhSzEIXcUQgn4ACv5A+9g4vbWpNLm2a/sqgWQHCAqjitKI+YWgwsKA+L7J/O+5x/cgtXi2KrnNP4pFQkluykuJBUZvA36BCr+n/aM7DvhDNkZ2fjjovfsDXAfGSdiJO0a5A/aBh4Afvm/8B7mA91Z2o3hEvIOB4YZviPeI1kc8BGyCNwB3ftW9KbqMOFu3FDgk+27AH4TyR+jIkYdzROECnkD2P1c977uY+Uh3yHgKuoY+4YNXBu7IKYdahVNDAQFh//g+Vnyc+lB4trg0Oc/9swHnxY1HnMdtRYBDoYGAAHz+3X1Q+2d5VDidOZB8nYCuREoG6ocnheWDwQIWQKs/Rf4vPAL6Vjk/+Ul76f90wytF1AbGRj8EHwJnwMg/0r60/No7MjmU+bp7HT5EQjmE3AZHRgkEucK2wRhABv8g/aZ73bpTueC6+/1lgPxDxoXphcBEzsMFAaCAZz9zPiK8kDszejf6iHzgP/vC2MUuBaIE28NSAeRAt7+t/ot9Qbvrurp6gzx4vsACGMRWBWwE3QOdQiVA/L/Tvx996/xzeyG66jvzvhCBDQOkxN1E0EPkgmVBOUAn/15+Sr0Du+a7OnuTfbLAPEKeBHXEsoPmAqSBcYBt/4l+2j2VPEH7r/uYvSz/bUHGg/aEQgQfAuJBpwCpP+J/GT4ivOy7xXvC/MG+5YEjgyGEPYPNQx3B24DcgCv/Rv6n/WA8dTvPvLO+KwB6gnnDpMPugxUCD0ELgGj/pD7hvdb8+Xw8fEQ9wj/QgcMDeEOBA0aCQgF4AFw/8f8Ofkv9TDyEvLM9bj8rAQFC+YNDg2+Cc4FjAIgAMj9s/rt9qDzj/L89MX6OgLjCKoM1gw7CogGNQO+AJ3+9/uI+CL1V/OY9DT5/f+4BjcLXQyKCjEH3ANRAU//Bv37+aP2VvSS9Af4//2WBJwJpgumCsIHfwTfAef/6P1B+xb4ePXe9Dv3TPyLAuYHtwqNCjQIGwVpAmwAov5Z/HH5r/Zt9cr25/qmACMGmQk+CoMIqgXyAucAPf9F/az66vct9qr21Pnz/mEEVQi7CaoIKAZ5A1sBwP8K/sP7HvkR99D2EPl5/a8C9wYJCaUIjwb6A80BMACt/rX8QfoJ+DH3mfg+/BcBigUtCHUI2wZzBD0ClwA0/4P9TPsK+cD3Z/hF+6X/GgQwBxoIBwfgBKsC+ACm/y/+OvwI+nD4cviN+l7+sgIZBpcHEQc7BRcDVQEGAL7+C/37+jb5sPgV+kr9XAHzBPAG9waCBXwDsQFdADP/AAABAasC6AKtASkAD/4Y+sP1+/W8/fkIhA+RDRYHcgFK/P/zpuqr6Vn30gzgGlYZQg4CBAb8ZPDb4TPdou1YDOIjlSUlF+sH9/zp7qLbjdGJ4Z0HzSmQMZIhRg3x/iLv/teuyNjVCv+pKMU2MSidEZwBFvPf3bPL3dHI9bsg9DQ1Ky8VOwTO9n/joM97z2ntQBjkMYItzBjdBgL6uOgx1JzOJOaAD6gt8y5aHJUJzPxy7SPZHc8h4MYGXihqL7UfbAxL/6LxOd7P0HjbW/4yItQuuiJlD5sBRvU/43zTMth99lcbKi1CJXcS2gNp+Aro6tZK1mfvChRwKiknjxUcBh77euzf2qvVRumIDLYmUCiYGHMIe/178CHfNdY85BEFGSKgKHIb5gqZ/wX0fePA11zg5P29HAgo/x10DZIBGPfI5x7arN0199IWgyYeIBcQfgO/+dzrHd0n3DbxiBAWJLAhvhJvBQj8oe+J4LnbDOwYCtAgnCJUFXIHCP4F8zTkSNzU57cDyhzNIsEXjgnU/wP28eeu3Zzkmf0kGDYi6BnBC4MBnPia68XfaeLs9wcT1SCuGwQOKAPZ+hTvYuI04dnynw2tHvocSRDTBMf8RvJY5ezgge4ZCM4btB1+Eo8Gef4m9X/oeuH46qUCSxjOHY4UXwgAAK73s+u+4kzocP1EFDsdXxZECnAB3/nU7pbkgOae+NoP+xvaFzUM2QLD+8jx3OaM5VT0MwsSGusYJg5IBGX9f/Rs6WLlq/B4Bo0XfRkIEMYF1P7v9iLs7eW37c8BfhSFGcgRVQcgABL54O4R54DrX/0BEfgYUBP2CFoB7PqL8bDoCOpJ+TEN1xeNFKEKkAKE/A/0qupK6an1MgkmFmwVSgzLA+X9Xfbh7DbplfIjBfAT3hXlDRQFHP9s+Dbvu+kc8CkBRxHYFWEPbAY3ADv6j/HB6kfuYv1BDlMVqxDSB0MBy/vV8y7sFe3q+fgKTxS0EUAJTAIk/fn15u2B7Nr2iAfQEmoSrApcA0/+7ffP737sRPQPBOAQwhIKDHcEVv+s+dDx/Ow08qkAkA6yEkwNnwVGADP70vPm7a/wcv3xCzUSYg7TBisBhfzD9Sfvt++C+hwJSxE+Dw0IDwKo/ZX3pfBF7+v3KAb4D9MPRAn5AqT+PflL8k/vv/UuA0cOFhBuCuwDhP+3+gT0xe8G9EgARAz/D38L6wRQAAL8vPWW8MbyjP0ACooPaQz0BRQBH/1j967x/fEO+48HuQ4gDQEH1wEV/u/4+vKm8d/4BQWODZkNCwigAur+V/pn9LjxDPd5AhMMyw0JCXIDqP+X++H1JvKc9QAAUwqvDfAJTQRVAK78Wffg8pT0rf1eCEMNtAoxBf0An/3C+NXz8vOQ+0MGhwxMCxgGpQFv/hL69fSx87n5FQSAC64L+wZSAiP/Q/sv9snzMPjnATUK0gvTBwYDxP9S/HT3LvT+9sz/sAi0C5YIwwNYAD79tfjT9CT20f3+BlALOwmGBOcACf7p+ar1ovUH/C4FqQq5CUwFdwG4/gf7pPZz9Xr6UAPBCQgKDwYMAlH/Cfyy9471MflyAaAIIQrGBqcC2v/u/Mn46/Uy+Kb/TgcBCmsHSgNXALb92/l99n/3+P3XBaYJ9gfyA9IAYf7h+jn3F/d0/EgEEQleCJsETgH1/tT7Efj09iX7rQJFCJ0IQQXOAXb/r/z6+BL3EfoVAUkHrgjdBVQC6v9x/en5Z/c9+Y3/JAaOCGkG4AJVABn+0/ro96v4H/7gBDoI3QZwA78Aqv6z+4z4V/jX/IgDtgczBwEEKQEn/4H8R/lA+L37KAIDB2UHjgSXAZX/Ov0Q+l741vrLACYGbwcTBQoC9//e/dz6q/gm+n3/KAVPB4kFgwJSAGz+pfsd+a75R/4RBAQH6gX+AqwA",
      tick: "data:audio/wav;base64,UklGRvQCAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YdACAAAAACMBqAF0AKr+1fq8+mIDDwntBAAADfq+8vH5sguVDvgEpf198p/sAAAoFRwQEwPo+Cbp1OuLCwccCQ4AAC/xwOBn8hwZFB7iCXf7yubX3AAAgiQvGxQFgfSl23XgwxF4KogUAAC465HWhe5VH3UkpgvN+trjwdkAAMcldhsDBer0ut3o4ggQiSUmEgAAE+5h243wsRs5IEsKaPsf5zLeAABkIUUYbgQ09rXhSeYsDi0hChAAACjwot9Y8noYexwZCfD7A+of4gAAgx10FeoDV/c55UbphgxTHS0OAAD/8WTj7vOiFSwZCwhp/JHsl+UAABYa9hJ1A1n4Vujq6xIL6xmIDAAAoPO35lX1HxNAFhsH1PzT7qnoAAAOF8IQDwM8+RXrP+7JCegWEwsAABD1p+mS9uYQqhNIBjL90vBf6wAAYBTQDrQCBfqD7U/wpgg/FMoJAABV9j/sq/fwDmERjQWG/ZXyxO0AAAMSFw1jArf6qe8h8qQH5RGnCAAAdfeL7qP4Mw1dD+gEz/0k9OLvAADrD5ILHAJU+4/xvvPBBtEPpQcAAHP4kvB++asLlA1WBBH+hfXC8QAAEg46Ct0B3/s88yr1+AX7DcIGAABT+V3yP/pQCgAM1QNK/rz2afMAAG8MCgmmAVr8uPRt9kcFWwz5BQAAGvry8+r6HQmbCmMDff7Q99/0AAD+Cv0HdQHH/Af2ifeqBOwKRwUAAMn6WfWC+w4IYAn+Aqr+w/gq9gAAtwkPB0kBJ/0w94X4HwSnCaoEAABk+5X2B/wfB0kIpQLS/pv5T/cAAJYIPQYjAXv9Nvhj+aUDiAggBAAA7fut9338SwZTB1cC9f5Z+lH4AACXB4QFAQHG/R75KPo4A4oHpQMAAGf8pfjm/JAFeQYRAhT/Afs2+QAAtQbgBOMACP7q+db62AKqBjkDAADS/ID5Qv3qBLgF1AEw/5b7APo="
    };
    var KEY = "maiknock.sfx.muted";
    var ctx = null;
    var buffers = {};
    var muted = (function () {
      try { return localStorage.getItem(KEY) === "1"; } catch (e) { return false; }
    })();

    function init() {
      if (ctx) { return; }
      try {
        var AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) { return; }
        ctx = new AC();
        Object.keys(FILES).forEach(function (name) {
          try {
            var raw = atob(FILES[name].split(",")[1]);
            var bytes = new Uint8Array(raw.length);
            for (var i = 0; i < raw.length; i += 1) { bytes[i] = raw.charCodeAt(i); }
            ctx.decodeAudioData(bytes.buffer, function (d) { buffers[name] = d; }, function () {});
          } catch (e) {}
        });
      } catch (e) { ctx = null; }
    }
    function unlock() { init(); if (ctx && ctx.state === "suspended") { ctx.resume(); } }
    // 2026-12-06：音量整体 ×1.5（用户要求）；素材峰值已到 0.86~0.93，
    // 直接放大尖峰会削波 ⇒ 加软限幅（threshold -3dB / ratio 12）压住尖峰、保留感知响度提升。
    var limiter = null;
    function play(name, volume) {
      if (muted) { return; }
      init();
      if (!ctx || !buffers[name]) { return; }
      try {
        if (!limiter) {
          limiter = ctx.createDynamicsCompressor();
          limiter.threshold.value = -3;
          limiter.ratio.value = 12;
          limiter.attack.value = .003;
          limiter.release.value = .15;
          limiter.connect(ctx.destination);
        }
        var src = ctx.createBufferSource();
        src.buffer = buffers[name];
        var g = ctx.createGain();
        g.gain.value = ((typeof volume === "number") ? volume : 1) * 1.5;
        src.connect(g); g.connect(limiter);
        src.start(0);
      } catch (e) {}
    }
    // 2026-12-11：左下角喇叭按钮已删，开关移到插件配置窗口（默认开）
    function setEnabled(enabled) {
      muted = !enabled;
      try { localStorage.setItem(KEY, muted ? "1" : "0"); } catch (err) {}
    }
    function loadConfig() {
      try {
        if (!window.maibot || !window.maibot.action) { return; }
        enqueueAction("get_sfx_enabled").then(function (result) {
          if (result && typeof result.enabled === "boolean") {
            setEnabled(!!result.enabled);
          }
        }, function () { /* 读不到就沿用本地缓存/默认开 */ });
      } catch (e) {}
    }
    // 2026-12-06：所有弹窗出现时也响一声（复用换行音效 tick）。
    // 用 MutationObserver 监听 hidden 属性 true→false，一处覆盖全部弹窗，
    // 不逐个函数改；只盯明确的弹窗 ID，面板切换不误响。
    function watchPopups() {
      var POPUP_IDS = ["confirm-overlay", "cleanup-overlay", "bot-edit-overlay",
        "role-detail-overlay", "alert-pop", "proactive-pop", "img-viewer", "image-viewer"];
      POPUP_IDS.forEach(function (id) {
        var el = $(id);
        if (!el || el.dataset.sfxWatched) { return; }
        el.dataset.sfxWatched = "1";
        new MutationObserver(function (muts) {
          muts.forEach(function (m) {
            // 用 oldValue 判方向：hidden 从有到无 = 弹窗出现（同一 tick 内再关也不误判）
            if (m.attributeName === "hidden" && m.oldValue !== null && !el.hasAttribute("hidden")) {
              play("tick", .4);
            }
          });
        }).observe(el, { attributes: true, attributeFilter: ["hidden"], attributeOldValue: true });
      });
    }
    return {
      unlock: unlock, play: play, loadConfig: loadConfig, setEnabled: setEnabled, watchPopups: watchPopups,
      isMuted: function () { return muted; },
      __probeUriLengths: function () {
        return Object.keys(FILES).map(function (k) { return FILES[k].length; });
      }
    };
  })();

  // 2026-12-05：全局键盘导航 —— ①上下键切列表选中行 ②Tab 切私聊/群聊拨片 ③ESC 兜底关弹窗
  function bindKeyboardNav() {
    // 焦点是否在输入框/可编辑区（这里不拦截，保留原生键盘行为）
    // ⚠️ 2026-12-05 关键修正：#private-text 有「时刻战备」自动抢焦点机制（focusPrivateText），
    //    焦点几乎永远落在它上面。若把它当普通 textarea 挡掉 ⇒ 全局 ↑↓/Tab 永远不生效。
    //    它是「待命输入区」而非「正在打字」，所以这里放行。
    function inTyping(el) {
      if (!el) { return false; }
      if (el.id === "private-text") { return false; }
      var tag = el.tagName;
      return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
    }
    // 有没有弹窗/自定义下拉菜单开着（开着时让它们自己吃键盘）
    function modalOpen() {
      if (state.tmOpen) { return true; }
      // confirm-overlay 也覆盖动态创建的导出/台词编辑弹层
      if (document.querySelector(".confirm-overlay:not([hidden])")) { return true; }
      var ids = ["alert-pop", "proactive-pop"];
      for (var i = 0; i < ids.length; i += 1) {
        var el = $(ids[i]);
        if (el && !el.hidden) { return true; }
      }
      if (document.querySelector(".wx-select-menu.open")) { return true; }
      if (document.querySelector(".img-viewer:not([hidden])")) { return true; }
      return false;
    }
    // 2026-12-05 修：视图只用 DOM 实际可见性判，不依赖 state.currentView
    //（它初始是 "stage" 但首屏其实是私聊 ⇒ 键盘操作打到隐藏的房间列表 = 像没反应）
    function isPrivateView() {
      var pv = $("private-view");
      return !!(pv && !pv.hidden);
    }
    // 2026-12-05：鼠标悬停的列表 = 键盘 ↑↓ 的操作目标（三个列表共用一个方向键，
    // 必须有个区分信号；焦点一直在 #private-text 上，靠焦点永远够不到「我的角色」）。
    // 没悬停任何列表时回退到当前视图主列表（私聊=麦麦Bot，群聊=房间）。
    var hoverListId = null;
    var LIST_IDS = ["roomlist", "private-peers", "my-roles"];
    LIST_IDS.forEach(function (id) {
      var ul = $(id);
      if (!ul) { return; }
      ul.addEventListener("mouseenter", function () { hoverListId = id; });
      ul.addEventListener("mouseleave", function () {
        if (hoverListId === id) { hoverListId = null; }
      });
      // 2026-12-06：鼠标点选行也响（键盘切换的 tick 在 moveSelection 里，别重复）
      ul.addEventListener("click", function (e) {
        var li = e.target.closest && e.target.closest("li");
        if (li && !li.classList.contains("is-unavailable")
            && !(e.target.closest && e.target.closest("button"))) { sfx.play("tick", .3); }
      });
    });

    function activeList(el) {
      if (hoverListId) {
        var hovered = $(hoverListId);
        if (hovered && !hovered.hidden) { return hovered; }
      }
      var focused = el && el.closest ? el.closest("ul") : null;
      if (focused) {
        for (var i = 0; i < LIST_IDS.length; i += 1) {
          if (focused.id === LIST_IDS[i]) { return $(LIST_IDS[i]); }
        }
      }
      return isPrivateView() ? $("private-peers") : $("roomlist");
    }
    function moveSelection(dir) {
      var list = activeList(document.activeElement);
      if (!list || list.hidden) { return; }
      var items = Array.prototype.filter.call(list.children, function (li) {
        return li.tagName === "LI" && !li.hidden && !li.classList.contains("is-unavailable");
      });
      if (!items.length) { return; }
      var current = -1;
      for (var i = 0; i < items.length; i += 1) {
        if (items[i].classList.contains("is-current")) { current = i; break; }
      }
      var next = current < 0 ? 0 : current + dir;
      if (next < 0 || next >= items.length) { return; }
      var target = items[next];
      sfx.play("tick", .3);   // 2026-12-06：选择行键盘切换音效
      if (target.onclick) { target.onclick(); return; }
      var name = target.querySelector(".room-name");
      if (name && name.onclick) { name.onclick(); }
    }

    document.addEventListener("keydown", function (event) {
      // ③ ESC：时光机等没有自己 ESC 监听的弹窗兜底（其余弹窗各有监听，close 幂等）
      if (event.key === "Escape" && state.tmOpen) {
        event.preventDefault();
        closeTimeMachine();
        return;
      }
      if (modalOpen() || inTyping(event.target) || inTyping(document.activeElement)) { return; }

      // ② Tab：切私聊/群聊拨片（输入框里保留原生 Tab 导航）
      if (event.key === "Tab") {
        event.preventDefault();
        // 用 DOM 实际视图决定目标，别用 state.currentView（首屏不同步会「按两次才切」）
        switchView(isPrivateView() ? "stage" : "private");
        sfx.play("tick", .4);   // 2026-12-06：键盘切拨片也要响（原来只有鼠标点击有）
        return;
      }
      // ① 上下键：切当前列表选中行
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        moveSelection(event.key === "ArrowDown" ? 1 : -1);
      }
    });
  }

  // 2026-12-09：消息窗展开/收起。状态按群聊/私聊分别存 localStorage，刷新后保持。
  // 2026-12-24：用户点击时先淡出 150ms 再切箭头与布局，随后淡入（同「收起此处」）；
  //             初始化/程序调用不播动画，避免首屏闪一下。
  function setComposerCollapsed(scope, collapsed, animate) {
    var composer = scope === "private" ? $("composer-private") : $("composer");
    var btn = $(scope === "private" ? "composer-toggle-private" : "composer-toggle-group");
    if (!composer || !btn) { return; }
    function apply() {
      // 2026-12-24：.main 的 grid-template-rows 两端是 fr↔px（如 8fr/2fr ↔ 1fr/44px），
      // Chrome 无法插值 ⇒ 40ms 内硬跳，视觉上就是「卡死前闪烁」。
      // 这里先让 CSS 算出真实目标像素，再用 px↔px 内联过渡 280ms，结束后清除内联还原响应式。
      var main = document.querySelector(".main");
      var startRows = animate && main ? getComputedStyle(main).gridTemplateRows : "";
      // 关键：先关掉 CSS 行高过渡，再切 class，才能立刻读到准确的目标像素行高
      // （否则 fr↔px 的 CSS 过渡会把 computed 停在旧值，误判为无需过渡）
      if (animate && main && /px\s+[\d.]+px/.test(startRows)) {
        main.style.setProperty("transition", "none");
      }
      composer.classList.toggle("is-collapsed", collapsed);
      btn.textContent = collapsed ? "↑" : "↓";   // 展开态显示下箭头（点了收起），收起态显示上箭头（点了展开）
      // 2026-12-20：删掉悬浮提示（用户嫌碍事）；aria-label 保留给读屏/无障碍
      btn.setAttribute("aria-label", collapsed ? "展开消息窗" : "收起消息窗");
      btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
      try { localStorage.setItem("maiknock.composer.collapsed." + scope, collapsed ? "1" : "0"); }
      catch (e) { /* 隐私模式下 localStorage 不可用就只管本次会话 */ }
      syncComposerAttachExtra();   // 2026-12-13：收起/展开后带图高度要跟着摘掉/恢复
      if (animate && main && /px\s+[\d.]+px/.test(startRows)) {
        var targetRows = getComputedStyle(main).gridTemplateRows;
        if (targetRows !== startRows) {
          main.style.setProperty("grid-template-rows", startRows, "important");
          void main.offsetHeight;   // 强制提交像素起点
          main.style.setProperty("transition", "grid-template-rows .28s ease");
          void main.offsetHeight;   // 让过渡属性先生效，不走 rAF（后台节流会错过过渡）
          main.style.setProperty("grid-template-rows", targetRows, "important");
          setTimeout(function () {
            main.style.removeProperty("grid-template-rows");
            main.style.removeProperty("transition");
          }, 340);
        } else {
          main.style.removeProperty("transition");
        }
      }
      btn.classList.remove("is-fading");
    }
    if (animate) {
      btn.classList.add("is-fading");
      setTimeout(apply, 150);
    } else {
      apply();
    }
  }

  function bindEvents() {
    // 2026-12-05：标题行提示统一「双击隐藏」——单击不收，方便鼠标选中复制文字。
    // 覆盖全部五处：房间 / 群员 / 我的角色 / 群聊剧本 / 私聊剧本。
    ["room-error", "member-timeline-warn", "role-error", "script-error", "private-script-error"].forEach(function (id) {
      var el = $(id);
      if (el) {
        el.onclick = null;   // 清掉旧的「单击即收」
        el.ondblclick = function () { el.hidden = true; };
      }
    });
    // 2026-12-05：三个列表行拖拽换位置（事件委托挂在 ul 上，一次绑定即可）
    installListDrag("private-peers", "data-peer-id", function (ids) {
      state.peerOrder = ids;
      renderPrivatePeers();
      saveReorder("reorder_peers", ids, "私聊对象");
    });
    // 2026-12-05：群员两组（我的角色 / 麦麦 Bot）组内拖拽换位置。
    // 两组各自重排后，把新顺序合并回房间的完整 member_ids 再持久化。
    function applyMemberOrder(userIds, botIds) {
      var room = currentRoom();
      if (!room) { return; }
      var ui = 0, bi = 0;
      var merged = (room.member_ids || []).map(function (id) {
        var m = memberById(id);
        if (m && m.kind === "user_role") { return userIds[ui++] || id; }
        return botIds[bi++] || id;
      });
      room.member_ids = merged;    // 乐观更新：先改内存顺序
      renderMembers();
      saveReorder("reorder_members", merged, "群员", { room_id: room.room_id });
    }
    installListDrag("members-user", "data-member-id", function (ids) {
      var botIds = Array.prototype.map.call(
        $("members-bot").querySelectorAll("li[data-member-id]"),
        function (li) { return li.getAttribute("data-member-id"); }
      );
      applyMemberOrder(ids, botIds);
    });
    installListDrag("members-bot", "data-member-id", function (ids) {
      var userIds = Array.prototype.map.call(
        $("members-user").querySelectorAll("li[data-member-id]"),
        function (li) { return li.getAttribute("data-member-id"); }
      );
      applyMemberOrder(userIds, ids);
    });
    installListDrag("my-roles", "data-member-id", function (ids) {
      var byId = {};
      (state.myRoles || []).forEach(function (m) { byId[m.member_id] = m; });
      state.myRoles = ids.map(function (id) { return byId[id]; }).filter(Boolean);
      renderMyRoles();
      saveReorder("reorder_my_roles", ids, "角色");
    });
    // 2026-12-09：键盘上下键/单击换选中行时，绿块也滑过去
    installSelectionSlide("roomlist");
    installSelectionSlide("private-peers");
    installSelectionSlide("my-roles");
    // 2026-12-05：点「替换区」外面收起替换区（点替换按钮本身由它自己的 onclick+toggle 处理）
    document.addEventListener("mousedown", function (event) {
      if (!state.replaceTarget) { return; }
      var box = $("member-picker");
      if (box && !box.hidden && box.contains(event.target)) { return; }
      if (event.target.closest && event.target.closest(".member-replace-btn")) { return; }
      closeReplaceZone();
    });
    bindKeyboardNav();
    // 2026-12-06：音效 —— 创建静音钮 + 弹窗监听 + 首次点击解锁 AudioContext
    sfx.loadConfig();
    sfx.watchPopups();
    document.addEventListener("pointerdown", function once() {
      sfx.unlock();
      document.removeEventListener("pointerdown", once);
    });
    initConfirm();
    initCleanup();
    initBotEdit();
    initRoleDetail();
    // 群聊/私聊 拨片现在在两个视图的标题栏里各有一份，用事件委托统一处理
    document.addEventListener("click", function (event) {
      // 只处理视图拨片；角色弹窗里的 .viewtab 没有 data-view，交给它自己的监听
      var target = event.target.closest(".viewtab[data-view]");
      if (target) { switchView(target.getAttribute("data-view")); sfx.play("tick", .4); }
    });
    $("room-create-form").onsubmit = createRoom;
    $("room-rename-save").onclick = renameRoom;
    $("room-rename-cancel").onclick = function () { $("rename-row").hidden = true; };
    $("add-line").onclick = function () { addRowTo(state.scriptRows); };
    $("refresh-peers-btn").onclick = refreshPrivatePeers;
    // 2026-12-08：私聊输入框随字数增高（>200 +25%、>400 +50%、>600 +100%），
    // 整个消息窗口随之向上扩展（grid 行2 auto）。基准 90px = .script-big 默认高度。
    function resizePrivateText() {
      var text = $("private-text");
      if (!text) { return; }
      var n = (text.value || "").length;
      var factor = n > 600 ? 2 : (n > 400 ? 1.5 : (n > 200 ? 1.25 : 1));
      text.style.height = Math.round(90 * factor) + "px";
    }
    $("private-text").oninput = function () {
      resizePrivateText();
      updateSubmitButtons();
      if (typeof syncSuggestExclusive === "function") { syncSuggestExclusive(); }
    };
    // 私聊文本框按键（2026-11-29）：**回车=发送，Shift+回车=换行**。
    //   ·拦掉非 Shift 的 Enter（textarea 默认插换行）⇒ 触发 submitPrivate()，
    //     校验/防重入与点「发送消息」按钮同一路径，行为完全一致；
    //   · Shift+Enter 不拦 ⇒ textarea 默认插换行；
    //   · 输入法选词的回车（isComposing / keyCode 229）绝不发送——否则中文
    //     打字按回车选词就把没打完的话发出去了；
    //   · 对方回复中（readOnly）时回车无动作，免得连按弹「正在等对方回复」。
    $("private-text").onkeydown = function (event) {
      if (event.key !== "Enter" || event.shiftKey) { return; }
      if (event.isComposing || event.keyCode === 229) { return; }
      if (this.readOnly) { return; }
      event.preventDefault();
      submitPrivate();
    };
    // 2026-12-08：群聊单角色样式的大输入框，复制私聊的同款行为（字数增高 + 回车发送）
    function resizeGroupText() {
      var box = $("group-simple-text");
      if (!box) { return; }
      var n = (box.value || "").length;
      var factor = n > 600 ? 2 : (n > 400 ? 1.5 : (n > 200 ? 1.25 : 1));
      box.style.height = Math.round(90 * factor) + "px";
    }
    $("group-simple-text").oninput = function () {
      resizeGroupText();
      updateSubmitButtons();
      if (typeof syncSuggestExclusive === "function") { syncSuggestExclusive(); }
    };
    $("group-simple-text").onkeydown = function (event) {
      if (event.key !== "Enter" || event.shiftKey) { return; }
      if (event.isComposing || event.keyCode === 229) { return; }
      if (this.readOnly) { return; }
      event.preventDefault();
      submitBeat();
    };
    $("submit-beat").onclick = submitBeat;
    // 2026-12-12 傀儡Bot：「替我想」两个底栏按钮接骨架（台词行按钮在渲染时单独绑）
    var suggestBeat = $("suggest-beat"); if (suggestBeat) { suggestBeat.onclick = function () { suggestThink(); }; }
    // 2026-12-24：纯我的角色精简版替我想（群聊底栏），模式由 18禁总阀决定
    var suggestSimple = $("suggest-simple");
    if (suggestSimple) { suggestSimple.onclick = function () { simpleSuggestThink({ btn: suggestSimple }); }; }
    // 2026-12-24：18禁总阀（群聊）
    var masterGroup = $("nsfw-master-group");
    if (masterGroup) { masterGroup.onclick = function () { setMasterNsfw(!masterNsfwEnabled()); }; }
    bindAttachPicker();        // 私聊：「发送图片」按钮 + 多选文件
    bindAttachPicker("group"); // 2026-12-08：群聊单角色样式同款图片按钮
    bindScriptAttachPicker();   // 剧行发图（2026-11-29）：行「插入图片」图标按钮
    bindComposerPasteImages();  // 2026-12-26：Ctrl+V 粘贴剪贴板图片到附件区（私聊/群聊单角色/标签式行）
    $("stop-turn").onclick = stopTurn;
    // 2026-12-09：消息窗展开/收起
    $("composer-toggle-group").onclick = function () {
      setComposerCollapsed("group", !$("composer").classList.contains("is-collapsed"), true);
    };
    $("composer-toggle-private").onclick = function () {
      setComposerCollapsed("private", !$("composer-private").classList.contains("is-collapsed"), true);
    };
    try {
      setComposerCollapsed("group", localStorage.getItem("maiknock.composer.collapsed.group") === "1");
      setComposerCollapsed("private", localStorage.getItem("maiknock.composer.collapsed.private") === "1");
    } catch (e) { /* localStorage 不可用时默认展开 */ }

    $("time-machine-btn").onclick = function () { toggleTimeMachine("group"); };
    $("time-machine-private-btn").onclick = function () { toggleTimeMachine("private"); };
    // 2026-12-24：翻幕器按真实幕号（segment.seq，分隔线上显示的「第 N 幕」）定位。
    // 分页后目标幕可能还没加载 ⇒ 用 before_seq 逐页向上补拉，再按 data-seq 查找；
    // 已加载的幕可能不是从 1 开始，所以输入上限取「已加载最新 seq」而不是 DOM 段数。
    function latestSeqForBox(box) {
      if (!box) { return 0; }
      if (box.id === "private-timeline") {
        var pk = privatePairKey(state.currentPeerId, state.privateSpeaker);
        return latestTimelineSeq(state.privateTimeline[pk] || []);
      }
      return latestTimelineSeq(state.timeline[state.currentRoomId] || []);
    }
    var beatJumpBusy = false;
    async function jumpToBeat(inputId, boxId) {
      var input = $(inputId);
      var box = $(boxId);
      if (!input || !box) { return; }
      var raw = parseInt(input.value, 10);
      if (!isFinite(raw) || raw < 1) { return; }   // 空/非法值：静默跳过（失焦会清空）
      var isPrivate = box.id === "private-timeline";
      if (isPrivate && (!state.currentPeerId || !state.privateSpeaker)) { return; }
      var roomId = isPrivate ? "" : state.currentRoomId;
      if (!isPrivate && !roomId) { return; }
      var pairKey = isPrivate ? privatePairKey(state.currentPeerId, state.privateSpeaker) : "";
      var segments = isPrivate
        ? (state.privateTimeline[pairKey] || [])
        : (state.timeline[roomId] || []);
      var maxSeq = latestSeqForBox(box);
      var desired = maxSeq > 0 ? Math.min(raw, maxSeq) : raw;
      if (beatJumpBusy) { return; }
      beatJumpBusy = true;
      try {
        function hasSeq(list) {
          for (var i = 0; i < list.length; i += 1) {
            if (Number(list[i] && list[i].seq) === desired) { return true; }
          }
          return false;
        }
        for (var guard = 0; guard < 200; guard += 1) {
          segments = isPrivate
            ? (state.privateTimeline[pairKey] || [])
            : (state.timeline[roomId] || []);
          if (hasSeq(segments)) { break; }
          var earliest = earliestTimelineSeq(segments);
          if (!earliest || earliest <= desired) { break; }
          var paging = isPrivate
            ? state.privateTimelinePaging[pairKey]
            : state.timelinePaging["room:" + roomId];
          if (!paging || !paging.hasMore) { break; }
          if (paging.loadingMore) {
            await new Promise(function (resolve) { setTimeout(resolve, 120); });
            continue;
          }
          var before = earliest;
          if (isPrivate) {
            await loadPrivateTimeline(state.currentPeerId, state.privateSpeaker, false, true, before);
          } else {
            await loadRoomTimeline(roomId, false, true, before);
          }
          // 加载期间换了房间/私聊对象 ⇒ 放弃，不把用户拉回旧会话
          if (isPrivate) {
            if (privatePairKey(state.currentPeerId, state.privateSpeaker) !== pairKey) { return; }
          } else if (state.currentRoomId !== roomId) {
            return;
          }
          var nowSegments = isPrivate
            ? (state.privateTimeline[pairKey] || [])
            : (state.timeline[roomId] || []);
          var nowEarliest = earliestTimelineSeq(nowSegments);
          if (!nowEarliest || nowEarliest >= before) { break; }   // 没拿到更早页：防死循环
          segments = nowSegments;
        }
        segments = isPrivate
          ? (state.privateTimeline[pairKey] || [])
          : (state.timeline[roomId] || []);
        // 补拉过更早页（noRender=true）后补一次渲染，再按真实 seq 定位
        if (box.querySelectorAll(".segment").length !== segments.length) {
          if (isPrivate) { renderPrivate(true); } else { renderTimeline(true); }
        }
        var target = box.querySelector('.segment[data-seq="' + desired + '"]');
        if (target) { target.scrollIntoView({ block: "start", behavior: "smooth" }); }
      } finally {
        beatJumpBusy = false;
      }
    }
    // 2026-12-24 P1-5：搜索/外部跳转统一入口 —— 按真实幕号定位（必要时自动补拉更早页）并高亮。
    window.__maiknockJumpToSeq = async function (boxId, seq) {
      var inputId = boxId === "private-timeline" ? "beat-nav-private-input" : "beat-nav-input";
      var input = $(inputId);
      if (!input) { return; }
      var n = Math.max(1, parseInt(seq, 10) || 0);
      input.value = String(n);
      try {
        await jumpToBeat(inputId, boxId);
        var box = $(boxId);
        var hit = box && box.querySelector('.segment[data-seq="' + n + '"]');
        if (hit) {
          hit.classList.add("is-search-hit");
          setTimeout(function () { hit.classList.remove("is-search-hit"); }, 2000);
        }
      } finally {
        input.value = "";
      }
    };
    // 2026-12-24：「跳转到幕」移入搜索弹窗，打开弹窗时按当前视图绑定
    function bindBeatNavInput(input, boxId) {
      if (!input) { return; }
      var inputId = input.id;
      // 输入时实时校验：只留数字；<1 钳到 1；>已加载最新幕号 钳到该幕号
      input.addEventListener("input", function () {
        var digits = (this.value || "").replace(/\D/g, "");
        if (!digits) { this.value = ""; return; }
        var n = parseInt(digits, 10);
        var max = latestSeqForBox($(boxId));
        if (n < 1) { n = 1; }
        if (max && n > max) { n = max; }
        this.value = String(n);
      });
      // 失焦 = 定位 + 清空（用户要求）
      input.addEventListener("blur", function () {
        jumpToBeat(inputId, boxId);
        this.value = "";
      });
      // 回车也定位（顺手保留，失焦时再清）
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter") { e.preventDefault(); this.blur(); }
      });
    }
    // 顶栏翻幕器已移除，弹窗内按需创建；保留入口避免渲染处调用报错
    function syncBeatNavVisibility() {}
    window.__maiknockSyncBeatNav = syncBeatNavVisibility;
    // 2026-12-24 P1-5：历史消息搜索浮层（搜索当前房间/私聊，点结果跳幕并高亮）
    function openChatSearch() {
      var pv = $("private-view");
      var isPrivate = !!(pv && !pv.hidden);
      var boxId = isPrivate ? "private-timeline" : "timeline";
      var scopeRoom = "";
      if (isPrivate) {
        if (!state.currentPeerId || !state.privateSpeaker) { return; }
        (state.privateThreads || []).forEach(function (t) {
          if (!scopeRoom && t.peer_member_id === state.currentPeerId
              && t.my_member_id === state.privateSpeaker) {
            scopeRoom = String(t.thread_id || "");
          }
        });
        if (!scopeRoom) {
          scopeRoom = "private_" + state.currentPeerId + "_" + state.privateSpeaker;
        }
      } else {
        if (!state.currentRoomId) { return; }
        scopeRoom = String(state.currentRoomId);
      }
      var oldOverlay = $("chat-search-overlay");
      if (oldOverlay) { oldOverlay.remove(); }
      var overlay = document.createElement("div");
      overlay.className = "confirm-overlay";
      overlay.id = "chat-search-overlay";
      var card = document.createElement("div");
      card.className = "confirm-card search-card";
      var title = document.createElement("div");
      title.className = "cf-title";
      title.textContent = isPrivate ? "搜索当前私聊" : "搜索当前房间";
      var detail = document.createElement("div");
      detail.className = "cf-detail";
      detail.textContent = "输入关键词查找，或者直接输入幕号。";
      // 2026-12-24：「跳转到幕」从聊天窗顶栏搬进搜索弹窗，紧跟提示语之后
      var beatNav = document.createElement("span");
      beatNav.className = "beat-nav";
      var beatLabel = document.createElement("button");
      beatLabel.type = "button";
      beatLabel.className = "maibot-button beat-nav-label";
      beatLabel.textContent = "跳转到幕";
      var beatInput = document.createElement("input");
      beatInput.type = "number";
      beatInput.setAttribute("inputmode", "numeric");
      beatInput.id = isPrivate ? "beat-nav-private-input" : "beat-nav-input";
      beatInput.placeholder = "幕号";
      beatInput.setAttribute("aria-label", "跳转到幕");
      beatNav.appendChild(beatLabel);
      beatNav.appendChild(beatInput);
      bindBeatNavInput(beatInput, isPrivate ? "private-timeline" : "timeline");
      // 2026-12-25：「跳转到幕」从标题改成按钮，点击即触发输入框失焦
      // （jumpToBeat 仍由 bindBeatNavInput 里输入框自身的 blur/回车事件负责，二者共用同一套定位逻辑）
      beatLabel.addEventListener("click", function () { beatInput.blur(); });
      var input = document.createElement("input");
      input.type = "text";
      input.id = "chat-search-input";
      input.className = "chat-search-input";
      input.placeholder = "输入关键词…";
      input.maxLength = 100;
      input.autocomplete = "off";
      input.setAttribute("aria-label", "搜索关键词");
      var status = document.createElement("div");
      status.className = "chat-search-status";
      status.id = "chat-search-status";
      var list = document.createElement("div");
      list.className = "chat-search-results";
      list.id = "chat-search-results";
      var searchBtn = document.createElement("button");
      searchBtn.type = "button";
      searchBtn.className = "maibot-button maibot-button-primary";
      // 2026-12-25：「搜索」改「搜索记录」，与「跳转到幕」同为 4 字，对齐长度
      searchBtn.textContent = "搜索记录";
      var searchRow = document.createElement("div");
      searchRow.className = "chat-search-row";
      // 2026-12-25：搜索按钮放到输入框前面
      searchRow.appendChild(searchBtn);
      searchRow.appendChild(input);
      card.appendChild(title);
      card.appendChild(detail);
      card.appendChild(beatNav);
      card.appendChild(searchRow);
      card.appendChild(status);
      card.appendChild(list);
      overlay.appendChild(card);
      document.body.appendChild(overlay);

      function closeSearch() {
        document.removeEventListener("keydown", onSearchKey, true);
        if (overlay.parentNode) { overlay.parentNode.removeChild(overlay); }
      }
      function onSearchKey(e) {
        if (e.key === "Escape") { e.preventDefault(); closeSearch(); }
      }
      document.addEventListener("keydown", onSearchKey, true);
      overlay.addEventListener("mousedown", function (e) {
        if (e.target === overlay) { closeSearch(); }
      });

      var searchToken = 0;
      async function runSearch() {
        var kw = String(input.value || "").trim();
        if (!kw) {
          status.textContent = "请输入搜索关键词";
          list.innerHTML = "";
          return;
        }
        var token = ++searchToken;
        status.textContent = "搜索中…";
        list.innerHTML = "";
        try {
          var res = await enqueueQuery("search_messages", {
            room_id: scopeRoom, keyword: kw, limit: 50
          });
          if (token !== searchToken || !overlay.parentNode) { return; }
          if (res && res.ok === false) {
            status.textContent = String(res.error || "搜索失败");
            return;
          }
          var rows = (res && res.results) || [];
          status.textContent = rows.length
            ? ("找到 " + rows.length + " 条" + (res && res.more ? "（仅显示前 50 条）" : ""))
            : "没有找到匹配的消息";
          rows.forEach(function (row) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "chat-search-result";
            var head = document.createElement("span");
            head.className = "chat-search-result-head";
            head.textContent = "第 " + String(row.seq || "?") + " 幕 · "
              + String(row.speaker_name || "未知")
              + (row.time ? " · " + String(row.time) : "");
            var body = document.createElement("span");
            body.className = "chat-search-result-text";
            body.textContent = String(row.snippet || "");
            btn.appendChild(head);
            btn.appendChild(body);
            btn.onclick = function () {
              var seq = Number(row.seq) || 0;
              closeSearch();
              if (seq > 0 && window.__maiknockJumpToSeq) {
                window.__maiknockJumpToSeq(boxId, seq);
              }
            };
            list.appendChild(btn);
          });
        } catch (error) {
          if (token !== searchToken || !overlay.parentNode) { return; }
          status.textContent = "搜索失败：" + (error && error.message ? error.message : error);
        }
      }
      searchBtn.onclick = runSearch;
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter") { e.preventDefault(); runSearch(); }
      });
      try { input.focus(); } catch (err) {}
    }
    var searchGroupBtn = $("chat-search-group");
    if (searchGroupBtn) { searchGroupBtn.onclick = openChatSearch; }
    var searchPrivateBtn = $("chat-search-private");
    if (searchPrivateBtn) { searchPrivateBtn.onclick = openChatSearch; }

    // 2026-12-05：遮罩关闭由已有的「面板外 mousedown」统一处理，这里不重复绑 click
    $("submit-private").onclick = submitPrivate;
    var suggestPrivate = $("suggest-private"); if (suggestPrivate) { suggestPrivate.onclick = function () { suggestThink(); }; }
    // 2026-12-24：纯我的角色精简版替我想（私聊底栏），模式由 18禁总阀决定
    var suggestPrivateSimple = $("suggest-private-simple");
    if (suggestPrivateSimple) { suggestPrivateSimple.onclick = function () { simpleSuggestThink({ btn: suggestPrivateSimple }); }; }
    // 2026-12-24：18禁总阀（私聊，与群聊共享同一持久化状态）
    var masterPrivate = $("nsfw-master-private");
    if (masterPrivate) { masterPrivate.onclick = function () { setMasterNsfw(!masterNsfwEnabled()); }; }
    syncMasterNsfwUi();
    $("stop-private-turn").onclick = stopPrivateTurn;
    // 标题行提示：2026-12-05 起统一双击隐藏（见上方绑定），单击不收，方便选中复制。
    // 一开始输入名字就收掉「请先输入房间名」——提示已经没意义了（输入触发，非点击）
    $("room-new-name").oninput = function () { clearNotice($("room-error")); };

    // 后台故障：小圆点 → 清单（2026-12-01 重做提示机制）
    ["alert-bell-group", "alert-bell-private"].forEach(function (id) {
      var bell = $(id);
      if (!bell) { return; }
      bell.onclick = function (event) {
        event.stopPropagation();   // 别让 document 的「点外面关闭」立刻把它关掉
        toggleAlertPop(bell);
      };
    });
    $("alert-dismiss").onclick = dismissErrorsForPage;
    var alertCopy = $("alert-copy");
    if (alertCopy) {
      alertCopy.onclick = function (event) {
        if (event && event.stopPropagation) { event.stopPropagation(); }
        copyAlertContent(this);
      };
    }

    // 「麦麦找你」配置浮层（2026-12-01）
    // 2026-12-09：左栏「麦麦找你」入口已删（详情窗第三个标签即入口）
    $("proactive-master-check").onchange = function () {
      if (!state.proactiveDraft) { return; }
      var on = $("proactive-master-check").checked;
      var botId = proactiveCurrentBotId();
      // 2026-12-09：只管当前 Bot 的配对，别动其他 Bot
      (state.proactiveDraft.pairs || []).forEach(function (pair) {
        if (pair.bot_member_id === botId) { pair.enabled = on; }
      });
      state.proactiveDraft.enabled = (state.proactiveDraft.pairs || []).some(function (p) {
        return p.enabled !== false;
      });
      syncProactiveMaster(botId);
      syncVisibleProactiveToggles(botId);   // 就地改文案，不重绘、不暴露其他栏
      queueProactiveAutosave();
    };
    document.addEventListener("click", function (event) {
      var pop = $("proactive-pop");
      if (!pop || pop.hidden || proactiveIsEmbedded()) { return; }
      // 删除确认框开着的时候不关弹窗
      var overlay = $("confirm-overlay");
      if (overlay && !overlay.hidden) { return; }
      // 确认框里的按钮点完会先 closeConfirm()（overlay.hidden 变 true），
      // 但点击事件仍会冒到这里 ⇒ 按「事件源是否在确认框内」再挡一次
      if (event.target.closest && event.target.closest("#confirm-overlay")) { return; }
      // 删除按钮点完会把自己从 DOM 摘掉 ⇒ target 已脱离文档，不算「点了外面」
      if (!document.contains(event.target)) { return; }
      if (pop.contains(event.target)) { return; }
      closeProactivePop();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { closeProactivePop(); }
    });
    // 时光机面板：在面板外按下鼠标才隐藏（2026-12-03 修正：原 click 监听会在
    // 「窗内按下拖选文字 → 窗外松开」时把 event.target 算成公共祖先 body，误判成点窗外）
    // 和入口按钮的开关并存
    document.addEventListener("mousedown", function (event) {
      if (!state.tmOpen) { return; }
      var panel = state.tmOpen === "private" ? state.tmPrivate : state.tmGroup;
      if (!panel || panel.hidden) { return; }
      if (panel.contains(event.target)) { return; }
      if (event.target.closest
          && event.target.closest("#time-machine-btn, #time-machine-private-btn")) { return; }
      closeTimeMachine();
    });
    // 「回到此处」确认气泡：点窗口外就收起（2026-12-04 用户要求）。
    // 用 mousedown 而非 click：窗内按下拖到窗外松开时 target 会变成 body，
    // 那样会误判成点窗外（时光机面板同款坑，已踩过）。
    document.addEventListener("mousedown", function (event) {
      if (!state.truncateTarget) { return; }
      var card = document.querySelector(".truncate-confirm");
      if (card && card.contains(event.target)) { return; }
      // 点「回到此处」按钮本身要放行，否则刚 point 开就被这里的监听关掉
      if (event.target.closest && event.target.closest(".beat-jump")) { return; }
      if (!document.contains(event.target)) { return; }
      cancelTruncate();   // 2026-12-24：点窗外也先淡出气泡，再收起
    });
    document.addEventListener("click", function (event) {
      var pop = $("alert-pop");
      if (!pop || pop.hidden) { return; }
      if (pop.contains(event.target)) { return; }
      if (event.target.closest && event.target.closest(".alert-bell")) { return; }
      closeAlertPop();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { closeAlertPop(); }
    });
    window.addEventListener("resize", function () {
      var pop = $("alert-pop");
      if (pop && !pop.hidden) {
        var bell = state.currentView === "private" ? $("alert-bell-private") : $("alert-bell-group");
        if (bell) { positionAlertPop(bell); }
      }
      // 2026-12-08：窗口尺寸变化 ⇒ 重算剧本窗/消息编辑窗高度（聊天窗的 70%）
    });

    // 2026-12-09：主动私聊配对区滚轮一次切一栏。上/下都走同一个函数，
    // 用全局捕获而不是重绘时重置 box.onwheel，避免向上滚失效。
    document.addEventListener("wheel", function (event) {
      var box = $("proactive-pairs");
      var overlay = $("role-detail-overlay");
      if (!box || !overlay || overlay.hidden) { return; }
      if (!box.contains(event.target)) { return; }
      if (box.querySelectorAll(".proactive-pair").length < 2) { return; }
      event.preventDefault();
      stepProactiveScroller(event.deltaY > 0 ? 1 : -1);
    }, { passive: false });
  }

  function applyContext(context) {
    if (!context) { return; }
    if (context.theme) {
      document.documentElement.setAttribute("data-theme", context.theme);
    }
  }

  async function boot() {
    bindEvents();
    loadMediaPrefs();        // 2026-12-08：拉各聊天流的生图 / 生语音开关
    bindUnreadScroll();       // 未读气泡：滚动贴底清未读 / 回看时恢复浮泡
    installScrollRestore();   // 隐藏期间渲染过的窗口，重新可见时恢复滚动位置
    try {
      var data = await enqueueQuery("bootstrap");
      state.version = data.version || "";
      state.notice = data.notice || "";
      // 聊天室恒 real：台词会真的写进共享账本。
      state.stage = "real";
      state.timing = data.timing || {};
      // ★ 2026-12-21：单个 Bot 回复等待上限跟后端配置走（[plugin].bot_reply_timeout_seconds）；
      //   私聊群聊共用。兼容旧键（后端还没重启时下发的旧字段名）。
      state.botReplyTimeoutSeconds = data.bot_reply_timeout_seconds || data.private_reply_timeout_seconds || 180;
      state.memberPool = data.member_pool || [];
      state.myRoles = data.my_roles || [];
      // ⚠️ **默认选中「最近使用的角色」**（用户拍板：最近操作过谁就默认谁，
      //    只有最近没操作过任何角色才退回前排第一个）。
      //    「最近使用」由后端在提交私聊/群聊台词时写进账本 meta 表（跨重载存活），
      //    bootstrap 带回来。页面内切群聊/私聊标签本来就保留选择，这里只管重载后。
      var lastUsedRole = String(data.last_used_role || "");
      if (lastUsedRole && (state.myRoles || []).some(function (m) { return m.member_id === lastUsedRole; })) {
        state.privateSpeaker = lastUsedRole;
      }
      state.peers = data.peers || [];
      state.managedBots = data.managed_bots || [];
      state.voiceConfigured = data.bot_voice_configured || {};
      state.imageConfigured = data.bot_image_configured || {};
      // 2026-12-05：拖拽过私聊对象后按后端顺序排（跨重载），否则按聊天时间
      state.peerOrder = data.peer_order_custom ? (data.peer_order || []) : [];
      state.errors = data.errors || [];
      state.narrator = data.narrator || null;
      state.rooms = data.rooms || [];
      state.timeline = data.timeline || {};
      state.privateThreads = data.private_threads || [];
      // 2026-12-11：房间时间线懒加载 ⇒ 启动时单独探一下每个房间有没有记录（最多 4 个）
      (state.rooms || []).forEach(function (room) {
        enqueueQuery("timeline", { room_id: room.room_id }).then(function (data2) {
          state.roomHasChat[room.room_id] = !!((data2 && data2.segments || []).length);
          renderRooms();
        }, function () {
          state.roomHasChat[room.room_id] = false;
          renderRooms();
        });
      });
      clearPrivateTimelineCache();
      // 2026-12-04：先从账本读折叠态，再收敛 —— 顺序不能反，
      // 否则空态 prune 会把已存的有效状态当孤儿清掉。
      await loadVoidedFolded();
      // 启动即收敛「折叠此处」缓存 —— 已删的房间/Bot/角色的 key
      // 在这里统一扫掉，保证缓存不会无限积累孤儿数据。
      pruneVoidedFoldStreams();
      // 2026-12-05：先读回落库的未读计数，再建首屏基线 ——
      // 基线只填 seen、不清 unread，顺序反了会用空态覆盖库里的计数。
      await loadUnread();
      state.currentRoomId = state.rooms.length ? state.rooms[0].room_id : null;
      state.currentThreadId = state.privateThreads.length ? state.privateThreads[0].thread_id : null;
      // 默认私聊对象 = 当前角色最近聊过、**且仍在「麦麦Bot」名单里**的 Bot（2026-12-12：
      // 排除已剪切成傀儡 Bot 的旧对象 —— 不开局就看到「自己跟自己的聊天记录」）；
      // 没聊过才退回名单第一个 / 线程第一个。
      state.currentPeerId = firstManagedPeer(state.privateSpeaker);

      // 2026-12-05：首屏历史只建未读基线，不当新消息报
      Object.keys(state.timeline || {}).forEach(function (roomId) { syncUnreadRoom(roomId); });
      (state.privateThreads || []).forEach(function (thread) {
        if (!thread.peer_member_id) { return; }
        syncUnreadPeer(thread.peer_member_id, thread.my_member_id);
      });

      // 分隔符的日期跟「时光机」同口径（2026-12-01）：首屏就把两条流的剧情偏移
      // 取回来，别先闪一下现实日期。查询失败只是没偏移（退回现实日期），不挡启动。
      await ensureStoryOffset("group");
      await ensureStoryOffset("private");

      // 时光机：群聊、私聊各一个面板（共用同一套逻辑）
      state.tmGroup = buildTimeMachine("group", "tm-slot-group");
      state.tmPrivate = buildTimeMachine("private", "tm-slot-private");

      // ⚠️ **恢复「进行中轮次」的状态条**（2026-11-27）：
      //    宿主切走插件页再回来会**重建 iframe**（实测探针消失）⇒ 前端 state 全丢。
      //    后端在提交时把快照写进账本 meta，bootstrap 带回（只在轮次仍在途时）。
      //    恢复 started_ms 作计时起点 ⇒ 「已等待」按墙上时钟继续跳；
      //    同时重启轮询，迟到的回复仍能被检测到并正常收尾。
      var activeTurn = data.active_turn || null;
      if (activeTurn && activeTurn.turn_id && activeTurn.started_ms) {
        state.turn = {
          room_id: activeTurn.room_id || state.currentRoomId,
          turn_id: activeTurn.turn_id,
          strategy_label: activeTurn.label || "等待接话",
          // 2026-12-06：后端存的是「调度：<阵型>」⇒ 剥掉前缀留阵型本身
          formation_label: String(activeTurn.label || "").replace(/^调度：/, ""),
          started_at: activeTurn.started_ms,
          expected: activeTurn.expected_bots || [],   // 收尾要按「本轮该回的 Bot」全员到齐判定
          segment_id: activeTurn.segment_id || "",
          // 2026-12-21：波数（波内共用、波外累加；恢复轮 deadline 据此算）
          wave_count: Math.max(1, Number(activeTurn.wave_count || 0) || 1),
          silenced: [],
          ordered: [],
          real: true,
          index: 0
        };
        state.currentRoomId = state.turn.room_id;
        syncStopTurnButton();
        if (state.elapsedTimer) { clearInterval(state.elapsedTimer); }
        state.elapsedTimer = setInterval(updateElapsed, 250);
        resumeRealBeat(state.turn.room_id, activeTurn.turn_id);
      }

      // ★ 2026-12-10：「停止本轮」按聊天流持久化 —— 等待权永远在用户手里。
      //   后端按账本在途单给出「哪些流还没收口」（不受 5 分钟过期限制、群聊私聊都收）。
      //   这里逐流恢复到对应房间/私聊对 ⇒ 切房间、切对象、刷新、重启后按钮都还在，
      //   且只出现在它自己的那个窗口，不会串到别的流上。
      //   ⚠️ 2026-12-16 F-08：恢复不只是「按钮可见 + 等了多久」——
      //   旧版没有轮询，回复进账本后发送框仍锁着；这里同时启动恢复轮收尾轮询。
      (function restoreInflightTurns() {
        var flows = data.inflight_turns || [];
        var pendingPrivate = [];
        for (var i = 0; i < flows.length; i += 1) {
          var flow = flows[i] || {};
          var room = String(flow.room_id || "");
          // ★ 2026-12-16 F-08 订正：2026-12-13 那条「没 turn_id 就一律不恢复」
          //   对私聊是错的——后端私聊投递本来就不建 turn（service.py 在途单
          //   turn_id 恒空），真发消息那张单靠 segment_id 定位；真正的只读单
          //   （旁听/先看/回投）才是 segment_id 空。⇒ 私聊按 segment_id 认，
          //   群聊仍按 turn_id 认，避免给只读单挂假在途。
          if (!room) { continue; }
          var isPrivateFlow = room.indexOf("private_") === 0;
          if (isPrivateFlow
            ? !String(flow.segment_id || "")
            : !String(flow.turn_id || "")) { continue; }
          if (isPrivateFlow) {
            // 私聊流：private_<peer>_<my> —— 优先用**当前选的角色**从尾部切；
            // 但重载后默认角色未必是这张单的角色，所以再从 private_threads 里
            // 找 thread_id 精确命中的那一对（thread_id 同款公式）兜底。
            var mine = String(flow.my_member_id || "") || (state.privateSpeaker || "");
            var peer = String(flow.peer_member_id || "");
            if (!peer && mine && room.slice(-(mine.length + 1)) === ("_" + mine)) {
              peer = room.slice("private_".length, -(mine.length + 1));
            }
            if (!peer || !mine) { continue; }   // 认不出这一对 ⇒ 不瞎恢复，避免按钮串台
            if (privatePairState(peer, mine).turn) { continue; }  // 本地已有（刚起的轮）⇒ 不覆盖
            pendingPrivate.push({ peer: peer, mine: mine, flow: flow });
          } else {
            // 群聊流：切到那个房间时由 syncStopTurnButton 按 room_id 认领。
            if (state.roomTurns[room]) { continue; }
            state.roomTurns[room] = {
              room_id: room,
              turn_id: flow.turn_id || "",
              segment_id: flow.segment_id || "",
              strategy_label: flow.label || "等待接话",
              started_at: nowMsFromClock(flow.created_at),
              real: true,
              restored: true,
              // ★ 2027-01-02 群聊体检 G-06：恢复轮补齐字段（后端 inflight_turns 已带）
              expected: flow.expected_bots || [],
              wave_count: Math.max(1, Number(flow.wave_count || 0) || 1),
              want_image_map: (typeof snapshotGroupWantImage === "function")
                ? snapshotGroupWantImage(room, flow.expected_bots || [])
                : undefined
            };
          }
        }
        // ★ 2026-12-16：iframe 重建会丢掉当前选中的聊天对象。原来的懒加载
        //   loadPrivateThreads() 会按「最近聊过」重选，把还在等回复的那一对顶掉
        //   ⇒ 顶部等待条被隐藏、发送按钮重新冒出来。这里先把当前选择钉在恢复出来的
        //   在途对上（优先当前角色），并让懒加载在收尾前不再抢。
        if (pendingPrivate.length && !state.peerPickedByUser) {
          var picked = null;
          for (var j = 0; j < pendingPrivate.length; j += 1) {
            if (pendingPrivate[j].mine === state.privateSpeaker) {
              picked = pendingPrivate[j]; break;
            }
          }
          if (!picked) { picked = pendingPrivate[0]; }
          state.currentPeerId = picked.peer;
          state.privateSpeaker = picked.mine;
          state.restoredInflightPair = { peer: picked.peer, mine: picked.mine };
        }
        var resumedPrivate = [];
        pendingPrivate.forEach(function (item) {
          var ps = privatePairState(item.peer, item.mine);
          if (ps.turn) { return; }
          ps.turn = {
            peer_member_id: item.peer,
            my_member_id: item.mine,
            turn_id: item.flow.turn_id || "",
            segment_id: item.flow.segment_id || "",
            strategy_label: item.flow.label || "等待接话",
            started_at: nowMsFromClock(item.flow.created_at),
            real: true,
            restored: true,
            // 后端在途单没有图片偏好快照；按当前偏好取一次，避免恢复轮
            // 因为「没记住要不要等图」而永久卡住或提前收尾。
            want_image: privateWantImage(item.peer, item.mine)
          };
          resumedPrivate.push({ peer: item.peer, mine: item.mine, turn: ps.turn });
          startPrivateElapsedTimer();
        });
        resumedPrivate.forEach(function (item) {
          syncStopPrivateTurnButton();
          renderPrivateTurnState();
          updateSubmitButtons();
          resumePrivateBeat(item.peer, item.mine, item.turn).catch(function (error) {
            showError("私聊收尾轮询异常：" + (error && error.message ? error.message : error));
          });
        });
      })();

      // ★ 2026-12-13：只有 roomTurns 恢复、没有 active_turn 快照时，也要启动收尾轮询。
      //   否则切走再回来 Bot 已经回完了，前端却没人收尾 ⇒ 停止本轮永远挂着。
      if (!state.turn && state.currentRoomId && state.roomTurns[state.currentRoomId]) {
        state.turn = state.roomTurns[state.currentRoomId];
        syncStopTurnButton();
        if (state.elapsedTimer) { clearInterval(state.elapsedTimer); }
        state.elapsedTimer = setInterval(updateElapsed, 250);
        resumeRealBeat(state.turn.room_id, state.turn.turn_id);
      }

      renderRooms();
      renderMembers();
      renderMyRoles();
      renderSpeakerChecks();
      updateTurnHint();
      renderScriptRows();
      renderMyRoles();
      renderTimeline();
      renderPrivate();
      renderPrivatePeers();
      renderTurnState();
      renderPrivateTurnState();
      updateSubmitButtons();
      renderErrorNotice();
      // 首屏渲染完成：之后偏移变化（时光机跳跃）才允许由 ensureStoryOffset 触发重画
      state.ready = true;
      refreshUnreadBadges();
      // 当前房间的时间线按需拉（bootstrap 只带第一个房间）
      if (state.currentRoomId) { loadRoomTimeline(state.currentRoomId); }
      // 私聊线程也懒加载（bootstrap 不带）
      loadPrivateThreads();
      // 2026-12-12：首屏也算一次俩Bot剧情时间一致性（决定私聊右侧窗是否禁用）
      refreshPrivateTimeConsistency();
      // 轮询上游错误 + 当前房间时间线（每 8 秒一次）。
      // ⚠️ 时间线常驻刷新（2026-11-27 ㊱）：等待窗口内由 pollRealBeat 每 1s 拉；
      //    收尾后改由这里低频兜底 —— 宿主思考可以远超 600s，collector 30 分钟
      //    宽限期捞到的迟到回复靠它自动显示，不再依赖用户手动切房间/刷新。
      //    loadRoomTimeline 幂等（按 message_id 去重、失败保留旧内容），重绘安全。
      if (state.errorTimer) { clearInterval(state.errorTimer); }
      // ⚠️ 每 8 秒一次、**串行执行**（见 runBackgroundRefresh 注释：页面桥同时
      //    只允许 2 个在途请求，并发发多个查询会被静默拒掉）。兜底「收尾后」的
      //    空窗：迟到的回复/文字说明靠它自动显示，不必手动刷新页面。
      state.errorTimer = setInterval(runBackgroundRefresh, 8000);
    } catch (error) {
      showError("读取初始假数据失败：" + error.message);
    }
  }

  window.addEventListener("maibot:context", function (event) { applyContext(event.detail); });

  window.maibot.ready.then(function (context) {
    applyContext(context);
    return boot();
  }).catch(function (error) {
    showError("页面初始化失败：" + (error && error.message ? error.message : error));
  });
})();

/* ════════════════════════════════════════════════════════════════════
   自定义下拉（2026-12-05）—— 只追加，不改上面任何原有函数。
   原生 select 保留在 DOM 里（仅隐藏），原代码照常读写它的 value，
   用户点自定义菜单时改 select.value 并派发 change，行为与原来一致。
   ════════════════════════════════════════════════════════════════════ */
(function () {
  "use strict";
  var FLAG = "data-wx-select";

  function label(opt) { return opt ? (opt.textContent || opt.value || "") : ""; }

  /* 2026-12-30：管理区搜索框（衣橱 / 人格）——鼠标移出搜索框时，按下拉选项文字做 like（不区分大小写的包含）
     过滤：只显示名字里包含关键字的选项；关键字为空恢复全部。过滤只动菜单显示（wrap._wxFilter），
     不改原生 select 的 options，原有取值 / 保存 / 选中逻辑完全不受影响。 */
  function applyFilter(sel) {
    var wrap = sel && sel.parentNode;
    if (!wrap || !wrap.classList.contains("wx-select")) { return; }
    var menu = wrap.querySelector(".wx-select-menu");
    if (!menu) { return; }
    var key = String(wrap._wxFilter || "");
    var oldHint = menu.querySelector(".wx-empty-hint");
    if (oldHint && oldHint.parentNode) { oldHint.parentNode.removeChild(oldHint); }
    var items = menu.querySelectorAll(".wx-option");
    var opts = sel.options || [];
    var visible = 0;
    for (var idx = 0; idx < items.length; idx += 1) {
      var it = items[idx];
      if (it.classList.contains("wx-empty-hint")) { continue; }
      // 2026-12-30：选项带 data-wx-search（如生图记录 = 最终提示词）时按它搜，否则按选项显示文字搜
      var opt = opts[idx];
      var hay = (opt && opt.hasAttribute && opt.hasAttribute("data-wx-search"))
        ? String(opt.getAttribute("data-wx-search") || "")
        : String(it.textContent || "");
      var hit = !key || hay.toLowerCase().indexOf(key) >= 0;
      it.classList.toggle("is-filtered-out", !hit);
      it.style.display = hit ? "" : "none";
      if (hit) { visible += 1; }
    }
    // 2026-12-31：分组标题（.wx-group）在其下选项全被过滤掉时一并隐藏，避免空组名悬着
    var flat = Array.prototype.slice.call(menu.children);
    var curGroup = null;
    var curVisible = false;
    for (var g = 0; g < flat.length; g += 1) {
      var el = flat[g];
      if (el.classList.contains("wx-group")) {
        if (curGroup) { curGroup.style.display = curVisible ? "" : "none"; }
        curGroup = el;
        curVisible = false;
      } else if (el.classList.contains("wx-option") && !el.classList.contains("wx-empty-hint")) {
        if (!el.classList.contains("is-filtered-out")) { curVisible = true; }
      }
    }
    if (curGroup) { curGroup.style.display = curVisible ? "" : "none"; }
    if (key && visible === 0) {
      var hint = document.createElement("div");
      hint.className = "wx-option wx-empty-hint disabled";
      hint.textContent = "无匹配项";
      menu.appendChild(hint);
    }
    // 当前键盘焦点项被过滤掉 ⇒ 焦点落到第一个可见项（没有可见项则清空焦点）
    if (key && typeof wrap._wxFocus === "number" && optionFilteredOut(wrap, wrap._wxFocus)) {
      var first = firstVisibleOption(wrap);
      wrap._wxFocus = first;
      Array.prototype.forEach.call(menu.querySelectorAll(".wx-option.is-focused"), function (it) {
        it.classList.remove("is-focused");
      });
      menu.classList.remove("has-focus");
    }
  }

  // 第 i 个选项（对应菜单里第 i 个非提示项）是否被搜索过滤隐藏
  function optionFilteredOut(wrap, i) {
    var menu = wrap.querySelector(".wx-select-menu");
    if (!menu) { return false; }
    var items = menu.querySelectorAll(".wx-option:not(.wx-empty-hint)");
    return !!(items[i] && items[i].classList.contains("is-filtered-out"));
  }

  // 第一个「没被禁用、没被过滤掉」的选项索引；没有返回 -1
  function firstVisibleOption(wrap) {
    var n = wrap._wxCount || 0;
    for (var i = 0; i < n; i += 1) {
      if (!selOptionDisabled(wrap, i) && !optionFilteredOut(wrap, i)) { return i; }
    }
    return -1;
  }

  // 把搜索框绑到对应 select：鼠标从搜索框移出（mouseleave）时才过滤
  function bindFilterInput(inputId, selectId) {
    var input = document.getElementById(inputId);
    var sel = document.getElementById(selectId);
    if (!input || !sel) { return; }
    input.addEventListener("mouseleave", function () {
      var wrap = sel.parentNode;
      if (!wrap || !wrap.classList.contains("wx-select")) { return; }
      wrap._wxFilter = String(input.value || "").trim().toLowerCase();
      applyFilter(sel);
    });
  }

  function closeMenus() {
    var menus = document.querySelectorAll(".wx-select-menu.open");
    for (var i = 0; i < menus.length; i += 1) {
      menus[i].classList.remove("open");
      menus[i].classList.remove("is-upward");
      menus[i].style.maxHeight = "";
    Array.prototype.forEach.call(menus[i].querySelectorAll(".wx-option.is-focused"), function (it) {
      it.classList.remove("is-focused");
    });
    menus[i].classList.remove("has-focus");   // 2026-12-07：焦点清掉，selected 恢复绿底
    }
  }

  document.addEventListener("click", function (e) {
    if (!e.target.closest || !e.target.closest(".wx-select")) closeMenus();
  });

  // 2026-12-05：选中第 i 项并派发 change（鼠标/键盘共用一条路径）
  function choose(sel, i) {
    var opt = sel.options[i];
    if (!opt || opt.disabled) { return; }
    sel.selectedIndex = i;
    sel.dispatchEvent(new Event("change", { bubbles: true }));
    sync(sel);
    closeMenus();
  }

  // 2026-12-05：键盘高亮第 i 项（只加视觉标记，不改真实 value，等回车/空格确认）
  function focusOption(wrap, i) {
    var menu = wrap.querySelector(".wx-select-menu");
    if (!menu) { return; }
    // 2026-12-30：被搜索过滤隐藏的选项不参与键盘高亮
    var items = menu.querySelectorAll(".wx-option:not(.disabled):not(.is-filtered-out)");
    // i 是 options 索引，items 里只含非 disabled 且未被过滤的 ⇒ 需要换算
    var pos = 0;
    for (var k = 0; k < i && k < wrap._wxCount; k += 1) {
      if (!selOptionDisabled(wrap, k) && !optionFilteredOut(wrap, k)) { pos += 1; }
    }
    Array.prototype.forEach.call(items, function (it) { it.classList.remove("is-focused"); });
    menu.classList.remove("has-focus");   // 2026-12-07：先撤旧焦点标记
    var target = items[pos];
    if (target) {
      target.classList.add("is-focused");
      menu.classList.add("has-focus");    // 让 selected 让位，绿底只跟焦点走
      if (target.scrollIntoView) { target.scrollIntoView({ block: "nearest" }); }
    }
    wrap._wxFocus = i;
  }

  function selOptionDisabled(wrap, i) {
    var sel = wrap.querySelector("select");
    return !!(sel && sel.options[i] && sel.options[i].disabled);
  }

  // 2026-12-05：从当前高亮项往 dir 方向找下一个可选索引（跳过 disabled，到头回绕）
  function nextEnabled(wrap, from, dir) {
    var n = wrap._wxCount || 0;
    if (!n) { return -1; }
    var i = from;
    for (var step = 0; step < n; step += 1) {
      i = (i + dir + n) % n;
      if (!selOptionDisabled(wrap, i) && !optionFilteredOut(wrap, i)) { return i; }
    }
    return -1;
  }

  function rebuild(sel) {
    var wrap = sel.parentNode;
    if (!wrap || !wrap.classList.contains("wx-select")) return;
    var menu = wrap.querySelector(".wx-select-menu");
    if (!menu) {
      menu = document.createElement("div");
      menu.className = "wx-select-menu";
      wrap.appendChild(menu);
    }
    menu.innerHTML = "";
    // 2026-12-31：支持 <optgroup> 分组 —— 组名渲染成不可点的 wx-group 标题（与快速绘图角色下拉同款样式），
    // 选项索引仍严格对应 sel.options（标题不是 .wx-option，搜索过滤/键盘高亮不受影响）。
    var lastGroup = null;
    Array.prototype.forEach.call(sel.options, function (opt, i) {
      var grp = (opt.parentNode && opt.parentNode.tagName === "OPTGROUP") ? opt.parentNode : null;
      if (grp !== lastGroup) {
        lastGroup = grp;
        if (grp) {
          var head = document.createElement("div");
          head.className = "wx-group";
          head.textContent = String(grp.label || "");
          menu.appendChild(head);
        }
      }
      var item = document.createElement("div");
      item.className = "wx-option" + (opt.selected ? " selected" : "") + (opt.disabled ? " disabled" : "");
      item.textContent = label(opt);
      item.addEventListener("click", function (ev) {
        ev.stopPropagation();
        choose(sel, i);
      });
      menu.appendChild(item);
    });
    wrap._wxCount = sel.options.length;
    applyFilter(sel);   // 2026-12-30：重建菜单后按当前搜索关键字重新过滤（新增 / 删除后仍保持过滤）
  }

  function sync(sel) {
    var wrap = sel.parentNode;
    if (!wrap || !wrap.classList.contains("wx-select")) return;
    var trig = wrap.querySelector(".wx-select-trigger");
    var text = label(sel.options[sel.selectedIndex]);
    if (trig && trig.textContent !== text) trig.textContent = text;
    if (sel.disabled !== wrap.classList.contains("is-disabled")) {
      wrap.classList.toggle("is-disabled", sel.disabled);
    }
    // 2026-12-07：不能只比数量——「我的角色→麦麦Bot」切换时选项数一样（都是2），
    // 内容却从「天天/井野」变成「雏田/小樱」，旧菜单不重建 ⇒ 显示旧选项、点中却是新值。
    // 用 value+text 拼指纹，内容变了就重建。
    var fp = "";
    Array.prototype.forEach.call(sel.options, function (opt) {
      fp += String(opt.value) + "\u0001" + label(opt) + "\u0002";
    });
    if (wrap._wxFingerprint !== fp) {
      wrap._wxFingerprint = fp;
      wrap._wxCount = sel.options.length;
      rebuild(sel);
    }
  }

  // 2026-12-08：只有台词行的角色下拉向上展开（消息窗贴着 iframe 底边）；
  // 其他 wx-select（群员窗口的添加下拉等）照旧向下，别串改。
  function placeMenu(menu, wrap) {
    menu.classList.remove("is-upward");
    menu.style.maxHeight = "";
    if (wrap && wrap.classList.contains("script-speaker")) {
      menu.classList.add("is-upward");
    }
  }

  function enhance(sel) {
    if (sel.getAttribute(FLAG)) return;
    sel.setAttribute(FLAG, "1");
    var wrap = document.createElement("div");
    wrap.className = "wx-select";
    /* 继承原 select 的布局类（mini-select / script-speaker 等），保持 flex 与宽度 */
    Array.prototype.forEach.call(sel.classList, function (c) { wrap.classList.add(c); });
    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(sel);

    var trig = document.createElement("button");
    trig.type = "button";
    trig.className = "wx-select-trigger";
    trig.textContent = label(sel.options[sel.selectedIndex]);
    trig.addEventListener("click", function (e) {
      e.stopPropagation();
      var menu = wrap.querySelector(".wx-select-menu");
      if (!menu || sel.disabled) return;
      var isOpen = menu.classList.contains("open");
      closeMenus();
      if (!isOpen) {
        applyFilter(sel);
        // 2026-12-30：选中项被搜索过滤掉时，打开后高亮落到第一个可见项
        var fi = sel.selectedIndex;
        if (fi < 0 || optionFilteredOut(wrap, fi)) {
          var fv = firstVisibleOption(wrap);
          fi = fv >= 0 ? fv : sel.selectedIndex;
        }
        menu.classList.add("open"); placeMenu(menu, wrap); focusOption(wrap, fi);
      }
    });
    // 2026-12-05：键盘控制 —— 上下键移动高亮 / 关闭态直接切项，回车空格确认
    trig.addEventListener("keydown", function (e) {
      if (sel.disabled) { return; }
      var menu = wrap.querySelector(".wx-select-menu");
      var isOpen = menu && menu.classList.contains("open");
      var k = e.key;
      if (k === "ArrowDown" || k === "ArrowUp") {
        e.preventDefault();
        var dir = k === "ArrowDown" ? 1 : -1;
        var cur = (typeof wrap._wxFocus === "number") ? wrap._wxFocus : sel.selectedIndex;
        if (!isOpen) {
          // 关闭态：直接切到下一个可选项（原生 select 的手感）
          var ni = nextEnabled(wrap, cur, dir);
          if (ni >= 0) { choose(sel, ni); wrap._wxFocus = ni; }
        } else {
          // 打开态：只移动高亮，回车/空格才确认
          var fi = nextEnabled(wrap, cur, dir);
          if (fi >= 0) { focusOption(wrap, fi); }
        }
        return;
      }
      if (k === "Enter" || k === " " || k === "Spacebar") {
        e.preventDefault();
        if (isOpen) {
          var pick = (typeof wrap._wxFocus === "number") ? wrap._wxFocus : sel.selectedIndex;
          if (pick >= 0) { choose(sel, pick); }
        } else {
          closeMenus();
          if (menu) { menu.classList.add("open"); placeMenu(menu, wrap); focusOption(wrap, sel.selectedIndex); }
        }
        return;
      }
      if (k === "Escape" && isOpen) { e.preventDefault(); closeMenus(); }
    });
    wrap.appendChild(trig);
    rebuild(sel);
    sel.style.display = "none";
  }

  /* 用轮询而非 MutationObserver：避免自定义菜单重建 DOM 让观察者自触发死循环 */
  bindFilterInput("wardrobe-search", "wardrobe-select");
  bindFilterInput("personality-search", "personality-select");
  bindFilterInput("img-history-search", "img-history-select");
  setInterval(function () {
    // 2026-12-26：页面不可见（切到别的宿主页面 / 浏览器标签在后台）时直接跳过，
    // 省掉每 150ms 一次的全文档 select 扫描；回到前台后下一拍自然补上。
    if (document.hidden) { return; }
    var fresh = document.querySelectorAll("select:not([" + FLAG + "])");
    Array.prototype.forEach.call(fresh, enhance);
    var all = document.querySelectorAll("select[" + FLAG + "]");
    Array.prototype.forEach.call(all, sync);
  }, 150);
})();

  /* 2026-12-24：取消角色行滚轮换行（房间 / 私聊对象 / 我的角色），
     滚轮统一交给侧栏面板原生滚动条；人多了窗口自然出滚动条。 */

  /* 2026-12-08：台词区滚轮「一滚一行」——原生滚轮按像素滚会停在半行，
     这里接管成按视觉行（3 条一段）对齐滚动，滚完正好卡在行首。 */
  (function () {
    var box = document.getElementById("script-rows");
    if (!box) { return; }
    var lastAt = 0;
    box.addEventListener("wheel", function (event) {
      if (!event.deltaY) { return; }
      var rows = box.querySelectorAll(".script-row");
      if (!rows.length) { return; }
      event.preventDefault();
      var now = Date.now();
      if (now - lastAt < 180) { return; }
      // 视觉行高 = 第一行 script-row 高度 + gap（三段一行，行内三块等高）
      var first = rows[0].getBoundingClientRect().height;
      var gap = parseFloat(getComputedStyle(box).rowGap) || 0;
      var step = first + gap;
      var maxScroll = box.scrollHeight - box.clientHeight;
      if (maxScroll <= 0) { return; }
      // 目标 = 当前位置按行对齐后 ± 一行
      var currentIdx = Math.round(box.scrollTop / step);
      var nextIdx = Math.max(0, Math.min(Math.floor(maxScroll / step) + 1,
        currentIdx + (event.deltaY > 0 ? 1 : -1)));
      var want = Math.min(maxScroll, nextIdx * step);
      lastAt = now;
      // 直接对齐到行首（不用 smooth：动画途中再滚会卡半行）
      box.scrollTop = want;
    }, { passive: false });
  })();

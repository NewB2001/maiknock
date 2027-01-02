  /* ── 人物造型窗口（2026-12-20）：五个字段；改完自动保存，不设保存按钮 ── */
  var APPEARANCE_FIELDS = ["gender", "age", "body", "hair", "clothing"];
  // 身材 / 发型发色 / 服装：双击开详情编辑框（照抄「台词」的双击弹窗）
  var APPEARANCE_TEXT_FIELDS = ["body", "hair", "clothing"];
  var APPEARANCE_LABELS = { gender: "性别", age: "年龄", body: "身材", hair: "发型", clothing: "服装" };
  var APPEARANCE_AUTO = "生图时自动生成";
  // 2026-12-21：性别/年龄内部存映射表 key（female/male、child/teen/young/middle/elder）。
  // 2026-12-29：人物造型弹窗的显示文本恒为中文；后端 prompt_language 仍动态读取、保存口径不变。
  var APPEARANCE_GENDER_VALUES = ["female", "male"];
  var APPEARANCE_AGE_VALUES = ["child", "teen", "young", "middle", "elder"];
  var APPEARANCE_IDENTITY_LABELS = {
    zh: { gender: ["女", "男"], age: ["儿童", "少年", "青年", "中年", "老年"], auto: "自动跟随剧情" },
    en: { gender: ["female", "male"], age: ["child", "teenager", "young adult", "middle-aged", "elderly"], auto: "auto" }
  };
  var appearanceLanguage = "en";  // 仍由 bot_appearance_get 返回的后端语言刷新（后端动态，不驱动弹窗显示）
  var appearanceSaveTimer = null;

  function appearanceField(field) { return $("appearance-" + field); }

  // 2026-12-29：人物造型三个文本框自适应高度（内容多高框就多高，隐藏内部滚动条与拖拽角标，整页只留外层一条滚动条）
  function autoGrowAppearanceTextareas() {
    APPEARANCE_TEXT_FIELDS.forEach(function (field) {
      var el = appearanceField(field);
      if (!el || !el.offsetParent) { return; }   // 面板隐藏时量不到高度，等显示后再算
      el.style.height = "auto";
      var h = el.scrollHeight;
      if (h > 0) { el.style.height = (h + 2) + "px"; }
    });
  }

  // 2027-01-02：衣橱身材/发型/服装 + 人格五项文本框自适应高度
  //   reset=true（切换/回填数据）：回到 rows 基准再按内容加高，避免沿用上一条的长框；
  //   reset=false（用户输入）：只加高不缩小，删字时维持当前高度。
  var AUTO_GROW_FORM_FIELDS = [
    "wardrobe-body", "wardrobe-hair", "wardrobe-clothing",
    "personality-persona", "personality-behavior", "personality-reply",
    "personality-group", "personality-private"
  ];
  function autoGrowFormTextarea(el, reset) {
    if (!el || !el.offsetParent) { return; }   // 面板隐藏时量不到高度，等显示后再算
    if (reset) { el.style.height = ""; }
    var prev = el.getBoundingClientRect().height;
    el.style.height = "auto";
    var need = el.scrollHeight + 2;            // +2 抵消 1px 上下边框（box-sizing: border-box）
    el.style.height = Math.max(reset ? 0 : prev, need) + "px";
  }
  function autoGrowFormTextareas(reset) {
    AUTO_GROW_FORM_FIELDS.forEach(function (id) { autoGrowFormTextarea($(id), reset); });
  }

  // 2026-12-24：造型的提示词风格随 18禁总阀走（不再由造型窗口单独设置）。
  function appearancePromptStyle() { return masterNsfwStyle(); }

  function setAppearanceStatus(text, isError) {
    var status = $("appearance-status");
    if (!status) { return; }
    status.textContent = text || "";
    status.classList.toggle("is-error", !!isError);
  }

  // 性别下拉：value 恒为 female/male（后端仍按 prompt_language 动态走）；
  // 2026-12-29：弹窗显示恒为中文，不随提示词最终语言切换；
  // 2027-01-02 W-02：恢复空白项（空字段不写死、不默认性别女），认不出的值按空白。
  function fillAppearanceGender(select, current) {
    if (!select) { return; }
    var dict = APPEARANCE_IDENTITY_LABELS.zh;
    select.innerHTML = "";
    var blank = document.createElement("option");
    blank.value = "";
    blank.textContent = dict.auto || "自动跟随剧情";
    select.appendChild(blank);
    APPEARANCE_GENDER_VALUES.forEach(function (value, i) {
      var opt = document.createElement("option");
      opt.value = value;
      opt.textContent = dict.gender[i];
      select.appendChild(opt);
    });
    var raw = String(current || "").trim();
    select.value = APPEARANCE_GENDER_VALUES.indexOf(raw) >= 0 ? raw : "";
  }

  // 年龄下拉：自动生成 + 五档；value 恒为 child/teen/young/middle/elder（后端仍动态）。
  // 2026-12-29：弹窗显示恒为中文；窗口里若有词表随机出来的非档位写法（如「二十出头」），原样作为唯一特殊选项显示。
  function fillAppearanceAge(select, current) {
    if (!select) { return; }
    var dict = APPEARANCE_IDENTITY_LABELS.zh;
    select.innerHTML = "";
    var auto = document.createElement("option");
    auto.value = "";
    auto.textContent = dict.auto;
    select.appendChild(auto);

    var raw = String(current || "").trim();
    var picked = APPEARANCE_AGE_VALUES.indexOf(raw) >= 0 ? raw : "";
    if (raw && !picked) {
      var special = document.createElement("option");
      special.value = raw;
      special.textContent = raw;
      special.setAttribute("data-special", "1");
      select.appendChild(special);
    }

    APPEARANCE_AGE_VALUES.forEach(function (value, i) {
      var opt = document.createElement("option");
      opt.value = value;
      opt.textContent = dict.age[i];
      select.appendChild(opt);
    });
    select.value = raw ? (picked || raw) : "";
  }

  // 2026-12-29：人物造型窗口「性别」左侧的造型下拉框（需求文档 §15.3）。
  //   第一项「随剧情变化」= 当前角色自己随剧情变的造型（按 member_id 单独存快照，Bot 之间不共享）；
  //   其余项是控制台衣橱的静态预设（所有角色共用）。
  //   选衣橱造型 = 只改当前生效造型、保留动态快照；选「随剧情变化」= 回填动态快照并生效。
  //   手动改 / 随机 / 改性别年龄 = 更新当前造型，同时同步更新动态快照。
  var APPEARANCE_DYNAMIC_VALUE = "__dynamic__";
  var appearanceWardrobeOutfits = [];
  var appearanceDynamic = null;
  // 2027-01-02：「随剧情变化」历史栈按钮状态（最多 3 套：当前 + 前 2 套）
  var appearanceHistory = { can_prev: false, can_next: false, total: 0, index: 0 };
  // 2027-01-02：造型读写请求序号 —— 旧响应一律丢弃，防止自动保存的迟到回包把「上一套」切换后的界面弹回旧样子
  var appearanceActionSeq = 0;
  // 2026-12-30 图生图：人物造型弹窗参考图区状态 ——
  //   appearanceRefImages = 当前生效造型行（character_appearance）的参考图：弹窗显示 / 编辑的就是它；
  //   appearanceDynamicRefImages = 该角色「随剧情变化」快照行的参考图（下拉选「随剧情变化」时回填）。
  var APPEARANCE_REF_MAX = 5;
  var APPEARANCE_REF_MAX_BYTES = 5 * 1024 * 1024;
  var APPEARANCE_REF_TYPES = ["image/jpeg", "image/png", "image/webp"];
  var APPEARANCE_REF_MAX_DATA_CHARS = 7 * 1024 * 1024;
  var appearanceRefImages = [];
  var appearanceDynamicRefImages = [];
  var appearanceRefPickingIndex = -1;

  function appearanceDynamicHasValue(data) {
    if (!data) { return false; }
    return APPEARANCE_FIELDS.some(function (field) {
      return String(data[field] || "").trim() !== "";
    });
  }

  // 2027-01-02：参考图指纹清单（忽略上传中 / 空位，避免半成品把下拉提前切走）
  function appearanceRefIds(list) {
    return (Array.isArray(list) ? list : []).filter(function (x) {
      return !!(x && x.id && !x.uploading);
    }).map(function (x) { return String(x.id); });
  }
  function appearanceOutfitRefIds(outfit) {
    return (Array.isArray(outfit && outfit.ref_images) ? outfit.ref_images : []).map(function (x) {
      return typeof x === "string" ? String(x) : String((x && x.id) || "");
    }).filter(Boolean);
  }
  function appearanceFormMatchesOutfit(outfit) {
    if (!outfit) { return false; }
    var form = readAppearanceForm();
    // 2027-01-02 W-02：五项按原始值精确比较（空性别不再被当成女，避免下拉回显错预设名）
    if (String(form.gender || "").trim().toLowerCase() !== String(outfit.gender || "").trim().toLowerCase()) { return false; }
    if (!APPEARANCE_TEXT_FIELDS.every(function (field) {
      return String(form[field] || "").trim() === String(outfit[field] || "").trim();
    }) || String(form.age || "").trim() !== String(outfit.age || "").trim()) { return false; }
    // 2027-01-02：参考图也纳入比对 —— 改了参考图就和这套衣橱预设不一致，
    // 下拉必须切回「随剧情变化」（与改五要素同一待遇），否则看起来像白改了。
    var curRefs = appearanceRefIds(appearanceRefImages);
    var presetRefs = appearanceOutfitRefIds(outfit);
    if (curRefs.length !== presetRefs.length) { return false; }
    for (var i = 0; i < curRefs.length; i += 1) {
      if (curRefs[i] !== presetRefs[i]) { return false; }
    }
    return true;
  }

  function updateAppearanceHistoryButtons() {
    var sel = $("appearance-wardrobe");
    var wrap = $("appearance-history-btns");
    var show = !!(sel && wrap && sel.value === APPEARANCE_DYNAMIC_VALUE);
    if (wrap) { wrap.hidden = !show; }
    var row = wrap ? wrap.parentElement : null;
    if (row) { row.classList.toggle("has-history", show); }
    var prevBtn = $("appearance-history-prev");
    var nextBtn = $("appearance-history-next");
    if (prevBtn) { prevBtn.disabled = !show || !(appearanceHistory && appearanceHistory.can_prev); }
    if (nextBtn) { nextBtn.disabled = !show || !(appearanceHistory && appearanceHistory.can_next); }
  }

  function syncAppearanceWardrobeSelect() {
    var sel = $("appearance-wardrobe");
    if (!sel) { return; }
    var matchId = "";
    for (var i = 0; i < appearanceWardrobeOutfits.length; i += 1) {
      if (appearanceFormMatchesOutfit(appearanceWardrobeOutfits[i])) {
        matchId = String(appearanceWardrobeOutfits[i].outfit_id || "");
        break;
      }
    }
    // 与任何衣橱造型都不一致 ⇒ 显示「随剧情变化」（角色自己这套）
    var target = matchId || APPEARANCE_DYNAMIC_VALUE;
    sel.value = target;
    if (sel.value !== target) { sel.value = APPEARANCE_DYNAMIC_VALUE; }
    // 宿主的 .wx-select 包装层不会自动跟着原生 select 变 ⇒ 同步 trigger 文字与选中态
    if (typeof sync === "function") { sync(sel); }
    updateAppearanceHistoryButtons();
  }

  function fillAppearanceWardrobeOptions(outfits) {
    var sel = $("appearance-wardrobe");
    appearanceWardrobeOutfits = Array.isArray(outfits) ? outfits : [];
    if (!sel) { return; }
    sel.innerHTML = "";
    var dynOpt = document.createElement("option");
    dynOpt.value = APPEARANCE_DYNAMIC_VALUE;
    dynOpt.textContent = "随剧情变化";
    sel.appendChild(dynOpt);
    appearanceWardrobeOutfits.forEach(function (outfit) {
      var opt = document.createElement("option");
      opt.value = String(outfit.outfit_id || "");
      opt.textContent = String(outfit.name || "");
      sel.appendChild(opt);
    });
    sel.value = APPEARANCE_DYNAMIC_VALUE;
    if (typeof sync === "function") { sync(sel); }
  }

  function loadAppearanceWardrobeOptions() {
    return enqueueQuery("wardrobe_list").then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取衣橱失败"); }
      fillAppearanceWardrobeOptions(res.outfits || []);
      syncAppearanceWardrobeSelect();
    }).catch(function () {
      // 衣橱读不到不影响造型窗口其余功能：下拉框只留「随剧情变化」
      fillAppearanceWardrobeOptions([]);
      syncAppearanceWardrobeSelect();
    });
  }

  function readAppearanceForm() {
    var payload = {};
    APPEARANCE_FIELDS.forEach(function (field) {
      var el = appearanceField(field);
      payload[field] = el ? String(el.value || "").trim() : "";
    });
    // 「岁」界面上不显示，保存时悄悄补上；特殊选项（窗口里原有的写法）原样存回去
    var ageEl = appearanceField("age");
    var ageOpt = ageEl && ageEl.options ? ageEl.options[ageEl.selectedIndex] : null;
    if (ageOpt && ageOpt.getAttribute("data-special") === "1") {
      payload.age = String(ageOpt.value || "").trim();
    }
    // 2026-12-24：提示词风格跟着角色一起存（仅 sfw / nsfw）
    payload.prompt_style = appearancePromptStyle();
    // 2026-12-30 图生图：参考图指纹列表（只传已选好图的；空标签 / 上传中的不传，不覆盖已有图）
    payload.ref_images = appearanceRefImages
      .filter(function (x) { return !!(x && x.id); })
      .map(function (x) { return String(x.id); });
    // 2026-12-21：档位 value（child/teen/...）直接存，不再补「岁」。
    return payload;
  }

  // 2026-12-21：基本信息页（纯我的角色专属）——头像点击换头像（从角色行迁移），名字只读、人设占位。
  function loadBasicInfo() {
    var memberId = roleDetailMemberId;
    if (!memberId) { return; }
    var member = memberById(memberId) || {};
    var avatarEl = $("role-detail-basic-avatar");
    if (avatarEl) {
      fillAvatar(avatarEl, member.avatar || "", String(member.display_name || "").slice(0, 1));
      avatarEl.onclick = function (event) {
        event.stopPropagation();
        pickAvatarImage(memberId);
      };
    }
    var nameEl = $("role-detail-basic-name");
    if (nameEl) { nameEl.value = String(member.display_name || ""); }
    var personaEl = $("role-detail-basic-persona");
    if (personaEl) { personaEl.value = ""; }  // 人设占位：暂不读写，纯备忘
  }

  function loadAppearance() {
    var memberId = roleDetailMemberId;
    if (!memberId) { return; }
    var seq = ++appearanceActionSeq;
    if (appearanceSaveTimer) { clearTimeout(appearanceSaveTimer); appearanceSaveTimer = null; }
    appearanceDynamic = null;
    setAppearanceStatus("读取中…", false);
    enqueueQuery("bot_appearance_get", { member_id: memberId }).then(function (res) {
      if (seq !== appearanceActionSeq) { return; }
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取失败"); }
      var data = res.appearance || {};
      appearanceDynamic = res.dynamic_appearance || null;
      appearanceHistory = res.dynamic_history || { can_prev: false, can_next: false, total: 0, index: 0 };
      appearanceLanguage = res.prompt_language === "zh" ? "zh" : "en";
      fillAppearanceGender(appearanceField("gender"), String(data.gender || ""));
      fillAppearanceAge(appearanceField("age"), String(data.age || ""));
      APPEARANCE_TEXT_FIELDS.forEach(function (field) {
        var el = appearanceField(field);
        if (el) { el.value = String(data[field] || ""); }
      });
      autoGrowAppearanceTextareas();
      // 2026-12-30 图生图：参考图（当前生效造型行 + 该角色「随剧情变化」快照行）
      appearanceRefImages = appearanceRefsFromEntries(res.ref_images);
      appearanceDynamicRefImages = appearanceRefsFromEntries(res.dynamic_ref_images);
      appearanceRenderRefs();
      // 2026-12-29：拉衣橱列表填下拉框，并按当前五项回显：匹配某个衣橱造型显示名字，否则显示「随剧情变化」
      loadAppearanceWardrobeOptions();
      setAppearanceStatus("", false);
    }).catch(function (error) {
      if (seq !== appearanceActionSeq) { return; }
      setAppearanceStatus("读取失败：" + (error && error.message ? error.message : error), true);
    });
  }

  function saveAppearance(options) {
    var memberId = roleDetailMemberId;
    if (!memberId) { return; }
    var opts = options || {};
    var keepDynamic = !!opts.keepDynamic;
    // 五个字段整体存：用户删空某一项 = 「这项交给你了」，后端按空串清空。
    // 2026-12-21：自动保存是默认行为，成功 / 进行中都不提示（只留失败提示）。
    // 2026-12-29：keepDynamic=True 仅用于「从衣橱点选预设」——只改当前造型、保留动态快照。
    var seq = ++appearanceActionSeq;
    enqueueAction("bot_appearance_save", {
      member_id: memberId,
      appearance_json: JSON.stringify(readAppearanceForm()),
      keep_dynamic: keepDynamic
    }).then(function (res) {
      if (seq !== appearanceActionSeq) { return; }
      if (!res || !res.ok) { throw new Error((res && res.error) || "保存失败"); }
      if (res.dynamic_appearance !== undefined) {
        appearanceDynamic = res.dynamic_appearance || null;
      } else if (!keepDynamic) {
        var form = readAppearanceForm();
        appearanceDynamic = {
          gender: form.gender, age: form.age, body: form.body,
          hair: form.hair, clothing: form.clothing
        };
      }
      // 2026-12-30 图生图：后端把参考图写回当前造型行（keep_dynamic=false 时同步写随剧情变化快照）
      if (res.ref_images !== undefined || res.dynamic_ref_images !== undefined) {
        if (res.ref_images !== undefined && !appearanceRefImages.some(function (x) { return x && (x.uploading || !x.id); })) {
          appearanceRefImages = appearanceRefsFromEntries(res.ref_images, appearanceRefImages);
          appearanceRenderRefs();
        }
        if (res.dynamic_ref_images !== undefined) {
          appearanceDynamicRefImages = appearanceRefsFromEntries(res.dynamic_ref_images);
          if (res.ref_images === undefined) {
            appearanceRefImages = appearanceRefsClone(appearanceDynamicRefImages);
            appearanceRenderRefs();
          }
        }
      } else if (!keepDynamic) {
        appearanceDynamicRefImages = appearanceRefsClone(appearanceRefImages.filter(function (x) { return x && x.id; }));
      }
      if (res.dynamic_history !== undefined) { appearanceHistory = res.dynamic_history || appearanceHistory; }
      updateAppearanceHistoryButtons();
      setAppearanceStatus("", false);
    }).catch(function (error) {
      if (seq !== appearanceActionSeq) { return; }
      setAppearanceStatus("保存失败：" + (error && error.message ? error.message : error), true);
    });
  }

  function scheduleAppearanceSave(delayMs) {
    if (appearanceSaveTimer) { clearTimeout(appearanceSaveTimer); }
    appearanceSaveTimer = setTimeout(function () {
      appearanceSaveTimer = null;
      saveAppearance();
    }, delayMs);
  }

  // 2027-01-02：点「上一套 / 下一套」→ 后端只移动历史下标并把该套五要素 + 参考图立刻生效。
  function appearanceHistoryStep(direction) {
    var memberId = roleDetailMemberId;
    if (!memberId) { return; }
    if (appearanceSaveTimer) { clearTimeout(appearanceSaveTimer); appearanceSaveTimer = null; }
    var seq = ++appearanceActionSeq;
    var prevBtn = $("appearance-history-prev");
    var nextBtn = $("appearance-history-next");
    if (prevBtn) { prevBtn.disabled = true; }
    if (nextBtn) { nextBtn.disabled = true; }
    enqueueAction("bot_appearance_history_step", {
      member_id: memberId, direction: direction
    }).then(function (res) {
      if (seq !== appearanceActionSeq) { return; }
      if (!res || !res.ok) { throw new Error((res && res.error) || "切换失败"); }
      var data = res.dynamic_appearance || res.appearance || {};
      appearanceDynamic = res.dynamic_appearance || data;
      if (res.dynamic_history !== undefined) { appearanceHistory = res.dynamic_history || appearanceHistory; }
      fillAppearanceGender(appearanceField("gender"), String(data.gender || ""));
      fillAppearanceAge(appearanceField("age"), String(data.age || ""));
      APPEARANCE_TEXT_FIELDS.forEach(function (field) {
        var el = appearanceField(field);
        if (el) { el.value = String(data[field] || ""); }
      });
      autoGrowAppearanceTextareas();
      appearanceRefImages = appearanceRefsFromEntries(res.ref_images || res.dynamic_ref_images || []);
      appearanceDynamicRefImages = appearanceRefsFromEntries(res.dynamic_ref_images || []);
      appearanceRenderRefs();
      syncAppearanceWardrobeSelect();
      updateAppearanceHistoryButtons();
      setAppearanceStatus("", false);
    }).catch(function (error) {
      if (seq !== appearanceActionSeq) { return; }
      updateAppearanceHistoryButtons();
      setAppearanceStatus("切换造型失败：" + (error && error.message ? error.message : error), true);
    });
  }

  // ── 2026-12-30 图生图：人物造型弹窗参考图区（当前角色自己那一行；与五要素同款自动保存） ──
  // 一行最多两个标签（CSS 两列网格）、尺寸比快速绘图再小一档、删除按钮悬浮右上角、点空标签选图 / Ctrl+V 粘贴。
  function appearanceRefsClone(list) {
    return (Array.isArray(list) ? list : []).map(function (x) {
      return {
        id: String((x && x.id) || ""), chunks: Number((x && x.chunks) || 1),
        uri: String((x && x.uri) || ""), uploading: !!(x && x.uploading)
      };
    });
  }
  function appearanceRefsFromEntries(entries, keepUris) {
    var uriById = {};
    (Array.isArray(keepUris) ? keepUris : []).forEach(function (x) {
      if (x && x.id && x.uri) { uriById[String(x.id)] = String(x.uri); }
    });
    var out = [];
    (Array.isArray(entries) ? entries : []).forEach(function (it) {
      if (!it) { return; }
      if (typeof it === "string" && it) {
        out.push({ id: it, chunks: 1, uri: uriById[it] || "", uploading: false });
      } else if (it && it.id) {
        var id = String(it.id);
        out.push({ id: id, chunks: Number(it.chunks || 1), uri: uriById[id] || "", uploading: false });
      }
    });
    return out.slice(0, APPEARANCE_REF_MAX);
  }
  function appearanceRenderRefs() {
    var wrap = $("appearance-ref-list");
    if (!wrap) { return; }
    wrap.replaceChildren();
    var list = Array.isArray(appearanceRefImages) ? appearanceRefImages : [];
    list.forEach(function (item, index) {
      var tag = document.createElement("div");
      var hasImg = !!(item.id || item.uri);
      tag.className = "appearance-ref-tag" + (hasImg ? " has-image" : "") + (item.uploading ? " is-uploading" : "");
      tag.setAttribute("data-ref-index", String(index));
      var img = document.createElement("img");
      img.className = "appearance-ref-img";
      img.alt = "参考图";
      img.hidden = true;
      var empty = document.createElement("span");
      empty.className = "appearance-ref-empty";
      empty.textContent = item.uploading ? "上传中…" : "点击上传 / 粘贴";
      tag.append(img, empty);
      if (item.uri) {
        img.src = item.uri; img.hidden = false; empty.hidden = true;
      } else if (item.id) {
        // 已存公账的参考图：按 ref:<sha> 分片取回显示（与衣橱参考图同款）
        resolveMedia("ref:" + item.id, Number(item.chunks || 1)).then(function (uri) {
          if (uri && !item.uri) {
            item.uri = uri;
            img.src = uri; img.hidden = false; empty.hidden = true;
          }
        }).catch(function () {});
      }
      var del = document.createElement("button");
      del.type = "button";
      del.className = "appearance-ref-del";
      del.title = "删除这张参考图";
      del.setAttribute("aria-label", "删除这张参考图");
      del.textContent = "×";
      del.addEventListener("click", function (ev) { ev.stopPropagation(); appearanceRemoveRef(index); });
      tag.append(del);
      tag.addEventListener("click", function () {
        if (item.uploading || item.id || item.uri) { return; }
        appearancePickRef(index);
      });
      // 2026-12-31：双击参考图放大预览（空标签不绑，避免双击误触发选图）
      if (hasImg) {
        tag.addEventListener("dblclick", function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          if (item.uri) { showRefImagePreview(item.uri); }
        });
      }
      wrap.append(tag);
    });
    var addBtn = $("appearance-ref-add");
    if (addBtn) {
      addBtn.disabled = list.length >= APPEARANCE_REF_MAX || list.some(function (x) { return !!(x && x.uploading); });
    }
    // 2027-01-02：参考图每次增删 / 上传完成 / 回填后，都按五要素同一口径刷新造型下拉，
    // 与所选衣橱预设不一致就自动切到「随剧情变化」（Bot 私人造型）。
    syncAppearanceWardrobeSelect();
  }
  function appearanceAddRef() {
    if (!Array.isArray(appearanceRefImages)) { appearanceRefImages = []; }
    if (appearanceRefImages.length >= APPEARANCE_REF_MAX) {
      setAppearanceStatus("参考图最多 " + APPEARANCE_REF_MAX + " 张", true);
      return;
    }
    appearanceRefImages.push({ id: "", chunks: 0, uri: "", uploading: false });
    appearanceRenderRefs();
  }
  function appearancePickRef(index) {
    var input = $("appearance-ref-file");
    if (!input) { return; }
    appearanceRefPickingIndex = index;
    input.value = "";
    input.click();
  }
  function appearanceRemoveRef(index) {
    if (!Array.isArray(appearanceRefImages)) { return; }
    if (index < 0 || index >= appearanceRefImages.length) { return; }
    appearanceRefImages.splice(index, 1);
    appearanceRenderRefs();
    // 改了就存：参考图与五要素同款自动保存（只写当前角色自己这一行）
    scheduleAppearanceSave(300);
  }
  function appearanceReadRefFile(file) {
    return new Promise(function (resolveFile, rejectFile) {
      var reader = new FileReader();
      reader.onload = function () { resolveFile(String(reader.result || "")); };
      reader.onerror = function () { rejectFile(new Error("读取图片失败")); };
      reader.readAsDataURL(file);
    });
  }
  async function appearancePushRef(dataUri) {
    var chunkSize = 60000;
    var total = Math.max(1, Math.ceil(dataUri.length / chunkSize));
    var uploadId = "a_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 8);
    var last = null;
    for (var i = 0; i < total; i += 1) {
      last = await enqueueAction("ref_image_push", {
        upload_id: uploadId, index: i, total: total,
        chunk: dataUri.slice(i * chunkSize, (i + 1) * chunkSize)
      });
      if (!last || !last.ok) { throw new Error((last && last.error) || "参考图上传失败"); }
    }
    if (!last || !last.done || !last.media_id) { throw new Error("参考图上传未完成"); }
    return last;
  }
  async function appearanceUploadRefFile(index, file) {
    if (!Array.isArray(appearanceRefImages)) { appearanceRefImages = []; }
    var list = appearanceRefImages;
    if (!file || index < 0 || index >= list.length) { return; }
    var type = String(file.type || "").toLowerCase();
    if (APPEARANCE_REF_TYPES.indexOf(type) < 0) {
      setAppearanceStatus("只支持 JPG / PNG / WebP 图片", true);
      return;
    }
    if (file.size > APPEARANCE_REF_MAX_BYTES) {
      setAppearanceStatus("图片太大（最大 5MB）", true);
      return;
    }
    list[index] = { id: "", chunks: 0, uri: "", uploading: true };
    appearanceRenderRefs();
    try {
      var dataUri = await appearanceReadRefFile(file);
      if (dataUri.length > APPEARANCE_REF_MAX_DATA_CHARS) { throw new Error("图片太大（最大 5MB）"); }
      var res = await appearancePushRef(dataUri);
      if (index >= appearanceRefImages.length) { return; }
      appearanceRefImages[index] = {
        id: String(res.media_id || ""),
        chunks: Number(res.chunks || 1),
        uri: dataUri,
        uploading: false
      };
      appearanceRenderRefs();
      // 上传成功立即保存（参考图属于当前角色自己那一行造型）
      saveAppearance();
    } catch (error) {
      if (index < appearanceRefImages.length) {
        appearanceRefImages[index] = { id: "", chunks: 0, uri: "", uploading: false };
      }
      appearanceRenderRefs();
      setAppearanceStatus("参考图上传失败：" + (error && error.message ? error.message : error), true);
    }
  }
  function appearanceOnRefPaste(ev) {
    var cd = ev.clipboardData || window.clipboardData;
    if (!cd) { return; }
    var files = [];
    var items = cd.items || [];
    for (var i = 0; i < items.length; i += 1) {
      var it = items[i];
      if (it && it.type && it.type.indexOf("image/") === 0) {
        var f = it.getAsFile && it.getAsFile();
        if (f) { files.push(f); }
      }
    }
    if (!files.length) { return; }
    ev.preventDefault();
    if (!Array.isArray(appearanceRefImages)) { appearanceRefImages = []; }
    var list = appearanceRefImages;
    var idx = -1;
    for (var j = 0; j < list.length; j += 1) {
      if (!list[j].id && !list[j].uploading && !list[j].uri) { idx = j; break; }
    }
    if (idx < 0) {
      if (list.length >= APPEARANCE_REF_MAX) {
        setAppearanceStatus("参考图最多 " + APPEARANCE_REF_MAX + " 张", true);
        return;
      }
      list.push({ id: "", chunks: 0, uri: "", uploading: false });
      idx = list.length - 1;
      appearanceRenderRefs();
    }
    appearanceUploadRefFile(idx, files[0]);
  }

  // 双击详情编辑框（2026-12-20）：与「台词」双击弹窗同一套（遮罩 + 深色卡片 + 大 textarea）
  function showAppearanceEditor(field) {
    var input = appearanceField(field);
    if (!input) { return; }
    var overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    var panel = document.createElement("div");
    panel.className = "confirm-card line-editor-card";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");

    var title = document.createElement("div");
    title.className = "cf-title";
    title.textContent = (roleDetailDisplayName || "Bot") + "的" + (APPEARANCE_LABELS[field] || field);
    var area = document.createElement("textarea");
    area.className = "line-editor-text";
    area.value = input.value || "";
    area.placeholder = APPEARANCE_AUTO;
    area.oninput = function () {
      input.value = area.value;
      autoGrowAppearanceTextareas();
      syncAppearanceWardrobeSelect();
      scheduleAppearanceSave(600);   // 详情框里改也走同一套自动保存
    };
    // 回车关闭弹窗；Shift+回车仍可换行（同台词弹窗口径）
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
      document.removeEventListener("keydown", onEditorKey);
    }
    function onEditorKey(event) { if (event.key === "Escape") { closeEditor(); } }
    // ★ 2026-12-21：同详情弹窗 —— 选中文字拖到框外再松开不能关（按下和松开都在遮罩上才关）
    var downOnMask = false;
    var upOnMask = false;
    overlay.onmousedown = function (event) { downOnMask = event.target === overlay; upOnMask = false; };
    overlay.onmouseup = function (event) { upOnMask = event.target === overlay; };
    overlay.onclick = function (event) {
      if (event.target === overlay && downOnMask && upOnMask) { closeEditor(); }
      downOnMask = false;
      upOnMask = false;
    };
    document.addEventListener("keydown", onEditorKey);

    overlay.appendChild(panel);
    document.body.appendChild(overlay);
    if (typeof sfx !== "undefined" && sfx && sfx.play) { sfx.play("tick", .4); }
    area.focus();
  }

  /* ── 身份与人格页（2026-12-29）：五个文本框双击开详情编辑框（照人物造型 showAppearanceEditor 同款） ── */
  var IDENTITY_TEXT_FIELDS = ["persona", "behavior", "reply", "group", "private"];
  var IDENTITY_FIELD_LABELS = { persona: "人格设定", behavior: "行为风格", reply: "表达风格", group: "群聊提示词", "private": "私聊提示词" };

  function identityField(field) { return $("identity-" + field); }

  function showIdentityEditor(field) {
    var input = identityField(field);
    if (!input) { return; }
    var overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    var panel = document.createElement("div");
    panel.className = "confirm-card line-editor-card";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");

    var title = document.createElement("div");
    title.className = "cf-title";
    title.textContent = (roleDetailDisplayName || "Bot") + "的" + (IDENTITY_FIELD_LABELS[field] || field);
    var area = document.createElement("textarea");
    area.className = "line-editor-text";
    area.value = input.value || "";
    area.placeholder = input.placeholder || "";
    // 空态：详情框里改的值只同步回原文本框（数据接口待接，不落盘）
    area.oninput = function () {
      input.value = area.value;
      autoGrowIdentityTextareas();
      renderIdentityPresetSelect();
      scheduleIdentitySave(600);
    };
    // 回车关闭弹窗；Shift+回车仍可换行（同台词弹窗口径）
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
      document.removeEventListener("keydown", onEditorKey);
    }
    function onEditorKey(event) { if (event.key === "Escape") { closeEditor(); } }
    // 同详情弹窗 —— 选中文字拖到框外再松开不能关（按下和松开都在遮罩上才关）
    var downOnMask = false;
    var upOnMask = false;
    overlay.onmousedown = function (event) { downOnMask = event.target === overlay; upOnMask = false; };
    overlay.onmouseup = function (event) { upOnMask = event.target === overlay; };
    overlay.onclick = function (event) {
      if (event.target === overlay && downOnMask && upOnMask) { closeEditor(); }
      downOnMask = false;
      upOnMask = false;
    };
    document.addEventListener("keydown", onEditorKey);

    overlay.appendChild(panel);
    document.body.appendChild(overlay);
    if (typeof sfx !== "undefined" && sfx && sfx.play) { sfx.play("tick", .4); }
    area.focus();
  }

  /* ── 身份与人格页（2026-12-29）：每只 Bot 的当前人格（读 / 写宿主 bot_config.toml） ──
     七要素：当前人设 / 机器人昵称 / 人格设定 / 行为风格 / 表达风格 / 群聊提示词 / 私聊提示词。
     自动保存（防抖 600ms）；下拉框第一项「当前生效人格」+ 控制台人格库全部预设；
     选中某个预设 = 把七要素回填并保存为这只 Bot 的当前人格（只影响这只 Bot、不影响预设）。 */
  var IDENTITY_FORM_FIELDS = [
    ["name", "name"],
    ["nickname", "nickname"],
    ["persona", "persona"],
    ["behavior", "behavior_style"],
    ["reply", "reply_style"],
    ["group", "group_chat_prompt"],
    ["private", "private_chat_prompt"]
  ];
  var IDENTITY_CURRENT_VALUE = "__current__";
  var identitySaveTimer = null;
  var identityState = { botId: "", presets: [], saved: null, loading: false, detailToken: 0 };

  function setIdentityStatus(text, isError) {
    var status = $("identity-status");
    if (!status) { return; }
    status.textContent = text || "";
    status.classList.toggle("is-error", !!isError);
  }

  function readIdentityForm() {
    var payload = {};
    IDENTITY_FORM_FIELDS.forEach(function (pair) {
      var el = identityField(pair[0]);
      payload[pair[1]] = el ? String(el.value || "").trim() : "";
    });
    return payload;
  }

  function fillIdentityForm(data) {
    var d = data || {};
    IDENTITY_FORM_FIELDS.forEach(function (pair) {
      var el = identityField(pair[0]);
      if (el) { el.value = String(d[pair[1]] || ""); }
    });
    autoGrowIdentityTextareas();
  }

  // 2027-01-02 P-02：读取当前人格 / 人格详情期间锁住表单，避免用户输入被返回内容覆盖
  function identitySetFormDisabled(disabled) {
    var flag = !!disabled;
    IDENTITY_FORM_FIELDS.forEach(function (pair) {
      var el = identityField(pair[0]);
      if (el) { el.disabled = flag; }
    });
  }

  // 2026-12-29：五个文本框自适应高度（内容多高框就多高，隐藏内部滚动条与拖拽角标，整页只留外层一条滚动条）
  function autoGrowIdentityTextareas() {
    IDENTITY_TEXT_FIELDS.forEach(function (field) {
      var el = identityField(field);
      if (!el || !el.offsetParent) { return; }   // 面板隐藏时量不到高度，等显示后再算
      el.style.height = "auto";
      var h = el.scrollHeight;
      if (h > 0) { el.style.height = (h + 2) + "px"; }
    });
  }

  function identityFindPreset(presetId) {
    var id = String(presetId || "");
    for (var i = 0; i < identityState.presets.length; i += 1) {
      if (String(identityState.presets[i].preset_id || "") === id) { return identityState.presets[i]; }
    }
    return null;
  }

  // ★ N-02（2026-12-31）：列表接口只回元信息（含 content_hash），这里用同款
  //   FNV-1a（UTF-16 码元）算当前表单指纹来比对，不必下载全部预设全文。
  function identityPayloadHash(data) {
    var text = IDENTITY_FORM_FIELDS.map(function (pair) {
      return String((data || {})[pair[1]] || "").trim();
    }).join("\x1f");
    var h = 2166136261;
    for (var i = 0; i < text.length; i += 1) {
      h ^= (text.charCodeAt(i) & 0xFFFF);
      h = Math.imul(h, 16777619) >>> 0;
    }
    return ("00000000" + h.toString(16)).slice(-8);
  }

  function identityFormMatchesPreset(preset) {
    if (!preset) { return false; }
    if (preset.content_hash) {
      return identityPayloadHash(readIdentityForm()) === String(preset.content_hash);
    }
    var form = readIdentityForm();
    return IDENTITY_FORM_FIELDS.every(function (pair) {
      return String(form[pair[1]] || "").trim() === String(preset[pair[1]] || "").trim();
    });
  }

  // 回显规则：当前七要素与人格库某套预设完全一致 → 显示那套预设；否则显示「当前生效人格」
  function renderIdentityPresetSelect() {
    var select = $("identity-personality-select");
    if (!select) { return; }
    select.innerHTML = "";
    var cur = document.createElement("option");
    cur.value = IDENTITY_CURRENT_VALUE;
    cur.textContent = "当前生效人格";
    select.appendChild(cur);
    var matchId = "";
    identityState.presets.forEach(function (preset) {
      var id = String(preset.preset_id || "");
      var opt = document.createElement("option");
      opt.value = id;
      opt.textContent = String(preset.name || "");
      select.appendChild(opt);
      if (!matchId && identityFormMatchesPreset(preset)) { matchId = id; }
    });
    select.value = matchId || IDENTITY_CURRENT_VALUE;
  }

  function identityCancelPendingSave() {
    if (identitySaveTimer) {
      clearTimeout(identitySaveTimer);
      identitySaveTimer = null;
    }
  }

  function saveIdentity() {
    identityCancelPendingSave();
    var botId = String(identityState.botId || "");
    if (!botId) { return Promise.resolve(null); }
    var payload = readIdentityForm();
    // ★ N-08（2026-12-31）：当前人设名字为空 ⇒ 暂缓保存（只是页面草稿），给可读提示
    if (!String(payload.name || "").trim()) {
      setIdentityStatus("先给当前人设起个名字才会保存", false);
      return Promise.resolve(null);
    }
    // ★ N-09（2026-12-31）：记下本次保存属于哪只 Bot；响应回来若已切走就丢弃，
    //   避免旧 Bot 的保存结果回填进新 Bot 的 identityState.saved。
    var forBot = botId;
    return enqueueAction("bot_personality_save", {
      bot_id: botId,
      personality_json: JSON.stringify(payload)
    }).then(function (res) {
      if (!res || !res.ok) {
        var err = new Error((res && res.error) || "保存失败");
        err.code = res && res.code;
        throw err;
      }
      if (identityState.botId !== forBot) { return null; }
      identityState.saved = res.personality || payload;
      setIdentityStatus("", false);
      return res;
    }).catch(function (error) {
      if (identityState.botId !== forBot) { return null; }
      setIdentityStatus("保存失败：" + (error && error.message ? error.message : error), true);
      return null;
    });
  }

  function scheduleIdentitySave(delayMs) {
    identityCancelPendingSave();
    identitySaveTimer = setTimeout(function () {
      identitySaveTimer = null;
      saveIdentity();
    }, delayMs);
  }

  function loadIdentityFromServer(memberId) {
    var member = memberById(memberId) || {};
    var botId = String(member.bot_id || "");
    if (!botId) {
      identityState.botId = "";
      identityState.presets = [];
      identityState.saved = null;
      identityState.detailToken = (identityState.detailToken || 0) + 1;
      identitySetFormDisabled(false);
      setIdentityStatus("这只角色不是 Bot，没有可读写的人格", true);
      renderIdentityPresetSelect();
      return;
    }
    identityState.botId = botId;
    identityState.detailToken = (identityState.detailToken || 0) + 1;
    identitySetFormDisabled(true);
    setIdentityStatus("读取中…", false);
    enqueueQuery("bot_personality_get", { bot_id: botId }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取失败"); }
      if (roleDetailMemberId !== memberId || identityState.botId !== botId) { return; }
      identityState.presets = Array.isArray(res.presets) ? res.presets : [];
      identityState.saved = res.personality || {};
      fillIdentityForm(identityState.saved);
      identitySetFormDisabled(false);
      renderIdentityPresetSelect();
      setIdentityStatus("", false);
    }).catch(function (error) {
      if (roleDetailMemberId !== memberId || identityState.botId !== botId) { return; }
      identitySetFormDisabled(false);
      setIdentityStatus("读取失败：" + (error && error.message ? error.message : error), true);
    });
  }

  function loadIdentity() {
    var memberId = roleDetailMemberId;
    if (!memberId) { return; }
    if (identitySaveTimer) {
      // 切角色前把上一只 Bot 还没落盘的改动先存掉，再读新角色的
      clearTimeout(identitySaveTimer);
      identitySaveTimer = null;
      saveIdentity().then(function () { loadIdentityFromServer(memberId); });
      return;
    }
    loadIdentityFromServer(memberId);
  }

  // 下拉框切换：选预设 = 回填并立即保存为这只 Bot 的当前人格；选「当前生效人格」= 只回填不改动
  function identityApplySelect() {
    var select = $("identity-personality-select");
    if (!select) { return; }
    var picked = String(select.value || "");
    if (picked === IDENTITY_CURRENT_VALUE) {
      // 2027-01-02 P-02：切回「当前生效人格」时作废在途的详情读取并恢复表单可编辑
      identityState.detailToken = (identityState.detailToken || 0) + 1;
      identitySetFormDisabled(false);
      fillIdentityForm(identityState.saved || {});
      renderIdentityPresetSelect();
      setIdentityStatus("", false);
      return;
    }
    var preset = identityFindPreset(picked);
    if (!preset) {
      identityState.detailToken = (identityState.detailToken || 0) + 1;
      identitySetFormDisabled(false);
      renderIdentityPresetSelect();
      return;
    }
    // ★ N-02：详情按需读取（列表只有元信息）
    var forBot = String(identityState.botId || "");
    var forMember = roleDetailMemberId;
    var token = (identityState.detailToken || 0) + 1;
    identityState.detailToken = token;
    identitySetFormDisabled(true);
    setIdentityStatus("读取人格中…", false);
    enqueueQuery("personality_detail", { preset_id: picked }).then(function (res) {
      if (identityState.detailToken !== token) { return; }
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取人格失败"); }
      if (forMember !== roleDetailMemberId || String(identityState.botId || "") !== forBot) { return; }
      fillIdentityForm(res.preset || {});
      identitySetFormDisabled(false);
      renderIdentityPresetSelect();
      setIdentityStatus("", false);
      saveIdentity();
    }).catch(function (error) {
      if (identityState.detailToken !== token) { return; }
      identitySetFormDisabled(false);
      setIdentityStatus("读取人格失败：" + (error && error.message ? error.message : error), true);
      renderIdentityPresetSelect();
    });
  }

  function initRoleDetail() {
    // 旧弹窗内容整体搬进详情弹窗（只搬一次，DOM 节点和原有函数都保留）
    var editCard = document.querySelector("#bot-edit-overlay .confirm-card");
    var cleanupCard = document.querySelector("#cleanup-overlay .confirm-card");
    if (editCard) { $("role-detail-sync-pane").appendChild(editCard); }
    if (cleanupCard) { $("role-detail-reset-pane").appendChild(cleanupCard); }
    // 2026-12-09：第三个标签「主动私聊」= 整个「麦麦找你」弹窗搬进来当内容区
    var proPop = $("proactive-pop");
    if (proPop) { $("role-detail-proactive-pane").appendChild(proPop); proPop.hidden = false; }
    // 2026-12-08：不再放关闭按钮 —— 点遮罩（或 Esc）即可关
    // ★ 2026-12-21：在弹窗里选中文字、拖到窗口外再松开 ⇒ click 的 target 会是遮罩
    //   （mousedown / mouseup 的公共祖先），四个标签页都会因此误关。
    //   改成「按下和松开都在遮罩上」才关。
    var roleDetailDownOnMask = false;
    var roleDetailUpOnMask = false;
    $("role-detail-overlay").onmousedown = function (event) {
      roleDetailDownOnMask = event.target === $("role-detail-overlay");
      roleDetailUpOnMask = false;
    };
    $("role-detail-overlay").onmouseup = function (event) {
      roleDetailUpOnMask = event.target === $("role-detail-overlay");
    };
    $("role-detail-overlay").onclick = function (event) {
      if (event.target === $("role-detail-overlay") && roleDetailDownOnMask && roleDetailUpOnMask) {
        closeRoleDetail();
      }
      roleDetailDownOnMask = false;
      roleDetailUpOnMask = false;
    };
    document.addEventListener("keydown", function (event) {
      // 2026-12-30：确认框（#confirm-overlay）开着时按 ESC 只关确认框，不连带关详情弹窗
      if (event.key === "Escape" && !$("role-detail-overlay").hidden && !event.defaultPrevented) { closeRoleDetail(); }
    });
    $("role-detail-tabs").addEventListener("click", function (event) {
      var tab = event.target.closest && event.target.closest(".viewtab");
      if (!tab) { return; }
      var which = tab.getAttribute("data-tab") || "sync";
      showRoleDetailTab(which);
      loadRoleDetailTab(which);
    });
    // 2026-12-29：标签翻页器左右箭头
    [["role-detail-page-prev", -1], ["role-detail-page-next", 1]].forEach(function (pair) {
      var btn = $(pair[0]);
      if (btn) { btn.addEventListener("click", function () { stepRoleDetailTabPage(pair[1]); }); }
    });
    // 人物造型：改完自动保存（跟另外三个标签页一样，不设保存按钮）
    ["gender", "age"].forEach(function (field) {
      var el = appearanceField(field);
      if (el) { el.onchange = function () { syncAppearanceWardrobeSelect(); saveAppearance(); }; }
    });
    APPEARANCE_TEXT_FIELDS.forEach(function (field) {
      var el = appearanceField(field);
      if (!el) { return; }
      el.oninput = function () { autoGrowAppearanceTextareas(); syncAppearanceWardrobeSelect(); scheduleAppearanceSave(600); };
      el.ondblclick = function () { showAppearanceEditor(field); };
    });
    // 2026-12-29：身份与人格页五个文本框双击开详情编辑框（照人物造型同款）；改完自动保存
    IDENTITY_TEXT_FIELDS.forEach(function (field) {
      var el = identityField(field);
      if (!el) { return; }
      el.ondblclick = function () { showIdentityEditor(field); };
      el.oninput = function () {
        autoGrowIdentityTextareas();
        renderIdentityPresetSelect();
        scheduleIdentitySave(600);
      };
    });
    ["name", "nickname"].forEach(function (field) {
      var el = identityField(field);
      if (!el) { return; }
      el.oninput = function () { renderIdentityPresetSelect(); scheduleIdentitySave(600); };
    });
    var identitySelect = $("identity-personality-select");
    if (identitySelect) { identitySelect.onchange = identityApplySelect; }
    // 2026-12-29：造型下拉框 —— 「随剧情变化」回填当前角色自己的动态造型快照；
    //   衣橱造型只改当前造型、保留动态快照（套用 = 复制，不反向改衣橱）。
    var appearancePrevBtn = $("appearance-history-prev");
    if (appearancePrevBtn) { appearancePrevBtn.onclick = function () { appearanceHistoryStep("prev"); }; }
    var appearanceNextBtn = $("appearance-history-next");
    if (appearanceNextBtn) { appearanceNextBtn.onclick = function () { appearanceHistoryStep("next"); }; }
    updateAppearanceHistoryButtons();
    var appearanceWardrobeSel = $("appearance-wardrobe");
    if (appearanceWardrobeSel) {
      appearanceWardrobeSel.onchange = function () {
        var pickedId = String(appearanceWardrobeSel.value || "");
        if (pickedId === APPEARANCE_DYNAMIC_VALUE) {
          if (!appearanceDynamicHasValue(appearanceDynamic)) {
            setAppearanceStatus("这个角色还没有随剧情变化产生的造型", false);
            syncAppearanceWardrobeSelect();
            return;
          }
          fillAppearanceGender(appearanceField("gender"), String(appearanceDynamic.gender || ""));
          fillAppearanceAge(appearanceField("age"), String(appearanceDynamic.age || ""));
          APPEARANCE_TEXT_FIELDS.forEach(function (field) {
            var el = appearanceField(field);
            if (el) { el.value = String(appearanceDynamic[field] || ""); }
          });
          autoGrowAppearanceTextareas();
          // 2026-12-30 图生图：「随剧情变化」→ 参考图回填该角色自己随剧情变化快照行的参考图
          appearanceRefImages = appearanceRefsClone(appearanceDynamicRefImages);
          appearanceRenderRefs();
          saveAppearance({ keepDynamic: true });
          setAppearanceStatus("", false);
          return;
        }
        var picked = null;
        for (var wi = 0; wi < appearanceWardrobeOutfits.length; wi += 1) {
          if (String(appearanceWardrobeOutfits[wi].outfit_id || "") === pickedId) {
            picked = appearanceWardrobeOutfits[wi];
            break;
          }
        }
        if (!picked) { syncAppearanceWardrobeSelect(); return; }
        fillAppearanceGender(appearanceField("gender"), String(picked.gender || ""));
        fillAppearanceAge(appearanceField("age"), String(picked.age || ""));
        APPEARANCE_TEXT_FIELDS.forEach(function (field) {
          var el = appearanceField(field);
          if (el) { el.value = String(picked[field] || ""); }
        });
        autoGrowAppearanceTextareas();
        // 2026-12-30 图生图：套用衣橱造型 = 五要素 + 参考图一起复制到当前角色自己这一行（不动衣橱预设行、不动随剧情变化快照）
        appearanceRefImages = appearanceRefsFromEntries(picked.ref_images || []);
        appearanceRenderRefs();
        saveAppearance({ keepDynamic: true });
        setAppearanceStatus("", false);
      };
    }
    // 2026-12-30 图生图：弹窗参考图区事件（添加图片 / 选图 / 粘贴）
    var appearanceRefAddBtn = $("appearance-ref-add");
    if (appearanceRefAddBtn) { appearanceRefAddBtn.onclick = function () { appearanceAddRef(); }; }
    var appearanceRefFileEl = $("appearance-ref-file");
    if (appearanceRefFileEl) {
      appearanceRefFileEl.addEventListener("change", function () {
        var idx = appearanceRefPickingIndex;
        appearanceRefPickingIndex = -1;
        var file = appearanceRefFileEl.files && appearanceRefFileEl.files[0];
        appearanceRefFileEl.value = "";
        if (!file || idx < 0) { return; }
        appearanceUploadRefFile(idx, file);
      });
    }
    var appearancePaneEl = $("role-detail-appearance-pane");
    if (appearancePaneEl) {
      appearancePaneEl.addEventListener("paste", function (ev) { appearanceOnRefPaste(ev); });
    }
    // 造型「随机」按钮（2026-12-21）：从词表随机区取一个短语，回填后走同一套自动保存。
    Array.prototype.forEach.call(document.querySelectorAll('#role-detail-overlay .appearance-random-btn'), function (btn) {
      btn.onclick = function () {
        var field = btn.getAttribute("data-random-field") || "";
        var el = appearanceField(field);
        if (!el || btn.disabled) { return; }
        btn.disabled = true;
        // 2026-12-22：按当前性别分流（男性走男池、女性/空走女池）
        // 2026-12-24：按本角色造型窗口的提示词风格开关选区（与生图风格无关）
        var genderEl = appearanceField("gender");
        enqueueQuery("bot_appearance_random", {
          field: field,
          gender: genderEl ? genderEl.value : "",
          prompt_style: appearancePromptStyle()
        }).then(function (res) {
          if (!res || !res.ok) { throw new Error((res && res.error) || "随机失败"); }
          el.value = String(res.value || "");
          autoGrowAppearanceTextareas();
          syncAppearanceWardrobeSelect();
          scheduleAppearanceSave(600);
        }).catch(function (error) {
          setAppearanceStatus("随机失败：" + (error && error.message ? error.message : error), true);
        }).then(function () {
          btn.disabled = false;
        });
      };
    });
  }

  // ★ 2026-12-05 用户报「编辑同步后页面不刷新」：对齐会把目标 Bot 的幕扫掉一批
  //   （后端 _swept_for_bot 已置灰 + 删记忆），但前端只清了 storyOffsets 缓存，
  //   **没重拉时间线 / 私聊线程** ⇒ 聊天窗口里本应置灰的幕还是原样，
  //   要手动刷新页面或点「重载页面」才变（8s 兜底轮询不可靠：轮次在途时它
  //   会整段跳过，且 timelinesEqual 早退）。
  //   现在对齐成功立刻强制重拉 + 清全部房间缓存 + 重绘。
  async function refreshPrivatePeersForTimeline() {
    if (typeof storyOffsets === "object") { storyOffsets = {}; }
    // ⚠️ 不整体清空 state.timeline / state.privateThreads：拉取失败时会把手上的
    //    旧内容也一起丢掉（窗口直接变空白）。改成「当前房间 + 私聊线程强制重拉」，
    //    别的房间切过去时 loadRoomTimeline 自然会比对新旧数据并重绘。
    clearPrivateTimelineCache();
    try {
      if (state.currentRoomId) { await loadRoomTimeline(state.currentRoomId, true); }
    } catch (error) { /* 拉不到就保留旧内容，别把界面搞崩 */ }
    try {
      await loadPrivateThreads(true);
    } catch (error) { /* 同上 */ }
    // 剧情时间真的变了 ⇒ 幕分隔符日期 / 气泡时分要按新偏移重画
    try { await ensureStoryOffset("group", true); } catch (error) { /* 偏移读不到就退回现实日期 */ }
    try { await ensureStoryOffset("private", true); } catch (error) { /* 同上 */ }
    renderTimeline();
    renderPrivate();
    renderPrivatePeers();
  }

  // 面向人说的话，不露表名 / 字段名 / "soft_deleted" 这类术语
  function cleanupText(preview) {
    var c = (preview && preview.counts) || {};
    var n = function (key) { return typeof c[key] === "number" ? c[key] : 0; };
    var rooms = n("ledger.room_memberships");
    var lines = ["会清掉："];
    var items = [
      ["这个 Bot 在群聊里的发言", n("ledger.group_messages")],
      ["给这个 Bot 的台词和回复", n("ledger.deliveries")],
      ["和这个 Bot 的私聊", n("ledger.private_messages")],
      ["这个 Bot 的记忆与摘要", n("memory.summary_paragraphs") + n("memory.checkpoints") + n("memory.episodes")],
      ["聊天记录里关于它的内容", n("host.mai_messages") + n("host.chat_sessions") + n("main.maisaka_monitor_events")],
      ["剧情时间线（虚构时间）", n("timeline.state")]
    ];
    items.forEach(function (item) {
      if (item[1] > 0) { lines.push("· " + item[0] + "：" + item[1] + " 条"); }
    });
    if (rooms > 0) { lines.push("· 从 " + rooms + " 个房间里移除"); }
    if (lines.length === 1) { lines.push("· 目前没有找到它的痕迹"); }
    return lines.join("\n");
  }

  function cleanupReportText(report) {
    if (!report) { return "（没收到清理结果）"; }
    var c = report.counts || {};
    var n = function (key) { return typeof c[key] === "number" ? c[key] : 0; };
    var lines = ["已经清掉："];
    var items = [
      ["群聊里的发言", n("ledger.group_messages")],
      ["给它的台词", n("ledger.deliveries")],
      ["和它的私聊", n("ledger.private_messages")],
      ["它的记忆与摘要", n("memory.paragraphs_soft_deleted") + n("memory.chat_summary_checkpoints_deleted") + n("memory.episodes_deleted")],
      ["聊天流和聊天记录", n("host.sessions_deleted") + n("main.maisaka_monitor_events")
        // Bot 未运行时走不了宿主接口 ⇒ 直连补删的条数也计入（2026-12-01）
        + n("main.chat_sessions") + n("main.mai_messages") + n("main.expressions")
        + n("main.tool_records") + n("main.statistics_message_hourly") + n("main.high_frequency_terms")],
      ["房间名单里的位置", n("ledger.room_memberships")],
      ["剧情时间线", n("timeline.reset")],
      ["Bot 生图记录与图片", n("media.trial_rows_removed")],
      ["Bot 语音档案", n("media.voice_archive_rows_removed")],
      ["傀儡还原为正常Bot", n("factory.puppet_reverted")]
    ];
    var any = false;
    items.forEach(function (item) {
      if (item[1] > 0) { lines.push("· " + item[0] + "：" + item[1] + " 条"); any = true; }
    });
    if (!any) { lines.push("· 本来就没有它的痕迹，不用删"); }
    lines.push("");
    var backup = report.backup || {};
    if (backup.dir) {
      lines.push("清之前的全部数据（含图片、语音）已备份到：" + backup.dir);
    } else {
      var paths = backup.paths || [];
      if (paths.length) {
        var folder = paths[0].replace(/\\/g, "/").replace(/\/[^\/]+$/, "");
        lines.push("清之前的数据已备份到：" + folder);
      }
    }
    if ((report.errors || []).length) {
      lines.push("");
      lines.push("还有这些没清干净，可以照着报错处理：" + report.errors.join("；"));
    }
    lines.push("");
    lines.push("· 它记住的东西要等麦麦重启后才会彻底释放。");
    lines.push("· 别人记得它的部分是别人自己的记忆，没有动，免得误删。");
    lines.push("· 控制台生图、Bot 音色/生图模型配置、人物造型均保留不动（控制台生图请手动点「删除图片」）。");
    return lines.join("\n");
  }

  // ⚠️⚠️ 2026-12-30 用户明确纠正（后续改动务必遵守，别再误解）：
  //   「开始重置」按钮**不是立刻执行**，也不是「点了才开始统计」——
  //   统计/预检结果（只读 cleanup_preview）在打开「重置插件数据」页时就已经展示给用户了；
  //   点「开始重置」只是弹确认框（confirmCleanup → askConfirm），绝不在这里调 runCleanup / cleanup_bot；
  //   只有用户在确认框里点「确认重置」，才允许真正清理。
  //   用户说「点击重置插件数据之后」= 走完确认框、点了确认之后，不是点按钮就清。
  function startCleanup(memberId, displayName) {
    showError("");
    enqueueQuery("cleanup_status", {}).catch(function () {}); // 预热（无害）
    enqueueAction("cleanup_preview", { member_id: memberId }).then(function (preview) {
      var failure = businessError(preview);
      if (failure) { showError("预检失败：" + failure); return; }
      if (!preview.ok) {
        showError("预检失败：" + ((preview.errors || []).join("；") || "未知错误"));
        return;
      }
      showCleanup(
        "清理「" + displayName + "」的聊天数据？",
        "",
        cleanupText(preview),
        function () { confirmCleanup(memberId, displayName, preview); },
        "开始重置"
      );
    }).catch(function (error) { showError("预检失败：" + error.message); });
  }

  // 2026-12-30：统计/预检在打开重置页时已展示；「开始重置」不是立刻执行——这里只弹确认框，
  //   点确认框里的「确认重置」才真正执行清理；取消 / ESC / 点遮罩都什么都不动。
  function confirmCleanup(memberId, displayName, preview) {
    var doRun = function () { runCleanup(memberId, displayName); };
    if (typeof askConfirm === "function") {
      askConfirm(
        "确认重置「" + displayName + "」的插件数据？",
        "还没有清理任何数据。点下面的「确认重置」才会真正开始；点「取消」什么都不动。",
        doRun,
        cleanupText(preview),
        "确认重置"
      );
    } else {
      doRun();
    }
  }

  // ⚠️ 唯一真正执行清理的入口：只能由确认框的「确认重置」调用，绝不能被「开始重置」直接调用。
  function runCleanup(memberId, displayName) {
    enqueueAction("cleanup_bot", { member_id: memberId, confirm: true })
      .then(function (result) {
        var failure = businessError(result);
        if (failure) { showError("清理启动失败：" + failure); return; }
        var taskId = result.task_id;
        showCleanup("正在清理「" + displayName + "」…", "别急，正在收拾它的东西。", "正在动手…", null);
        var ticks = 0;
        if (cleanupTimer) { clearInterval(cleanupTimer); }
        cleanupTimer = setInterval(function () {
          ticks += 1;
          enqueueQuery("cleanup_status", { task_id: taskId }).then(function (status) {
            var err = businessError(status);
            if (err) { closeCleanup(); showError("查询清理状态失败：" + err); return; }
            if (status.state === "done" || status.state === "failed") {
              closeCleanup();
              var okDone = !!status.ok_done;
              showCleanup(
                (okDone ? "清理完成：" : "清理未完全成功：") + displayName,
                okDone ? "它已回到插件内的出厂设置。" : "有些内容没清掉，可以照着下面的提示处理。",
                cleanupReportText(status.report || { errors: [status.error || ""] }),
                function () { closeCleanup(); closeRoleDetail(); }, "确认", true
              );
              // 名单可能变了（重置把傀儡Bot还原成正常Bot：puppet=0、退出房间与私聊名单）
              // ⇒ 按 refreshPrivatePeers 同口径重拉 bootstrap 全量刷新并重绘，
              // 否则「我的角色」里会残留旧傀儡行（带「回到麦麦Bot」），直到手动刷新页面。
              enqueueQuery("bootstrap").then(function (fresh) {
                if (fresh.member_pool) { state.memberPool = fresh.member_pool; }
                if (fresh.my_roles) { state.myRoles = fresh.my_roles; }
                if (fresh.managed_bots) { state.managedBots = fresh.managed_bots; }
                if (fresh.peers) { state.peers = fresh.peers; }
                if (fresh.rooms) { state.rooms = fresh.rooms; }
                // 当前选中角色/对方若已不在名单里，回退到第一个（同 refreshPrivatePeers）
                var roleIds = (state.myRoles || []).map(function (m) { return m.member_id; });
                if (roleIds.indexOf(state.privateSpeaker) < 0) {
                  state.privateSpeaker = roleIds.length ? roleIds[0] : "";
                }
                var botIds = (state.managedBots || []).map(function (b) { return b.peer_member_id; });
                if (botIds.indexOf(state.currentPeerId) < 0) {
                  state.currentPeerId = botIds.length ? botIds[0] : null;
                }
                // 2026-12-04：重置 Bot 数据 = 它的私聊聊天流被清 ⇒ 折叠缓存跟着清
                clearVoidedFolded({ scope: "private", peer_id: memberId });
                clearPrivateTimelineCache();
                renderRooms();
                renderMembers();
                renderPrivatePeers();
                renderMyRoles();
                renderPrivate();
                renderPrivateTurnState();
                return loadPrivateThreads();
              }).catch(function () { /* 刷新失败不覆盖当前视图 */ });
              return;
            }
            var stage = String(status.progress || "");
            var friendly = stage.indexOf("备份") >= 0 ? "正在备份它的聊天记录…"
              : stage.indexOf("名单") >= 0 ? "正在把它移出房间和私聊名单…"
              : stage.indexOf("清理数据") >= 0 ? "正在清理它的发言和记忆…"
              : stage.indexOf("完成") >= 0 || stage.indexOf("失败") >= 0 ? "快好了…"
              : "正在收拾它的东西…";
            $("cleanup-body").textContent = friendly;
          }).catch(function (error) {
            // 轮询失败不打扰（插件可能正在重载），超时后收手
            if (ticks > 120) { closeCleanup(); showError("清理状态查询超时：" + error.message); }
          });
        }, 2000);
      }).catch(function (error) { showError("清理启动失败：" + error.message); });
  }

  /* ── 使用页「通用」四个模块与语音标签页：配置读写（2026-12-17） ─────────── */
  var GENERAL_CONFIG_FIELDS = {
    plugin: [
      { key: "sfx_enabled", label: "页面音效", type: "bool", default: true,
        hint: "控制页面操作提示音。" },
      { key: "bot_reply_timeout_seconds", label: "单个Bot回复等待上限（秒）", type: "int",
        default: 180, min: 30, max: 600,
        hint: "单个 Bot 从投递到回复最多等多久，私聊群聊通用。群聊里任一 Bot 到点没回，这一幕就算结束（剧情残缺），由你手动点「回到此处」重试。" }
    ],
    reply_format: [
      { key: "内心想法", label: "内心想法", type: "bool", default: true,
        hint: "回复中保留【内心想法】。" },
      { key: "动作环境", label: "动作描写", type: "bool", default: true,
        hint: "回复中保留（动作或环境描写）。" },
      { key: "回复篇幅", label: "回复篇幅", type: "enum", default: "简短（90~150字）",
        options: ["超短（50~110字）", "简短（90~150字）", "适中（130~190字）", "详细（170~230字）", "自由"],
        hint: "选择回复字数档位。" }
    ],
    chatroom: [
      { key: "emoji_probability", label: "发表情包概率", type: "float", default: 0.25,
        min: 0, max: 1, step: 0.05, hint: "每条回复附带表情包的概率。" },
      { key: "voice_probability", label: "生语音概率", type: "float", default: 0.2,
        min: 0, max: 1, step: 0.05, hint: "0=全局关闭，1=全局开启，中间值=按钮开必生成、关则按此概率。" },
      { key: "image_probability", label: "生图片概率", type: "float", default: 0.05,
        min: 0, max: 1, step: 0.05, hint: "0=全局关闭，1=全局开启，中间值=按钮开必生成、关则按此概率。" },
      { key: "media_gate_image_limit", label: "生图并发数", type: "int", default: 1,
        min: 1, max: 8, hint: "基于同一生图 API Key 的前提：同一模型卡片下的生图任务共用这个并发数，超出会排队；不同模型卡片各自独立。" },
      { key: "media_gate_image_wait_seconds", label: "生图排队超时（秒）", type: "int", default: 150,
        min: 1, hint: "生图排队最多等待多久。" },
      { key: "media_gate_voice_limit", label: "语音并发数", type: "int", default: 10,
        min: 1, max: 64, hint: "一条语音回复可能有多个情绪标签，每个情绪标签都算一次并发任务。" },
      { key: "media_gate_voice_wait_seconds", label: "语音生成超时（秒）", type: "int", default: 30,
        min: 1, hint: "从排队到拿到最终语音的总时限；逐句并发合成也算在内，超时回退纯文字。" }
    ],
    memory_cross: [
      { key: "enable_response_post_process", storeSection: "reply_format", label: "回复后处理", type: "bool", default: true,
        hint: "让宿主继续修正回复文字。" },
      { key: "remove_bracket_content", storeSection: "reply_format", label: "清理括号内容", type: "bool", default: false,
        hint: "开启后会删掉动作描写，建议关闭。" },
      { key: "heuristic_memory_cross_chat_enabled", label: "跨流记忆", type: "bool", default: true,
        hint: "允许 Bot 读取其他聊天流的记忆。" },
      { key: "heuristic_memory_group_to_private_enabled", label: "私聊读群聊记忆", type: "bool", default: true,
        hint: "私聊时读取群聊里说过的话。" },
      { key: "heuristic_memory_private_to_group_enabled", label: "群聊读私聊记忆", type: "bool", default: true,
        hint: "群聊时读取私聊里说过的话。" },
      { key: "mentioned_bot_reply", label: "提及必回复", type: "bool", default: false,
        hint: "提到 Bot 名字时更容易触发回复。" },
      { key: "chat_summary_writeback_message_threshold", label: "记忆摘要阈值", type: "int",
        default: 18, min: 1, max: 1000, hint: "攒够多少条消息写一次记忆摘要（修改后需重启 Bot 才会生效）。" },
      { key: "heuristic_memory_recall_window_size", label: "记忆回看窗口", type: "int",
        default: 20, min: 1, max: 1000, hint: "生成聊天印象时回看多少条消息（修改后需重启 Bot 才会生效）。" }
    ]
  };
  var GENERAL_CONFIG_SECTIONS = ["plugin", "reply_format", "chatroom", "memory_cross"];

  function setGeneralConfigStatus(text, isError) {
    var el = $("settings-config-status");
    if (!el) { return; }
    el.textContent = text || "";
    el.style.color = isError ? "#e6a0a0" : "";
  }

  function makeGeneralConfigRow(groupSection, field, cfg) {
    var section = field.storeSection || groupSection;
    var sectionCfg = cfg[section] && typeof cfg[section] === "object" ? cfg[section] : {};
    var value = sectionCfg[field.key];
    var row = document.createElement("div");
    row.className = "config-field";
    var left = document.createElement("div");
    var label = document.createElement("div");
    label.className = "config-field-label";
    label.textContent = field.label;
    left.appendChild(label);
    if (field.hint) {
      var hint = document.createElement("div");
      hint.className = "config-field-hint";
      hint.textContent = field.hint;
      left.appendChild(hint);
    }
    var controlWrap = document.createElement("div");
    controlWrap.className = "config-field-control";
    var input;
    if (field.type === "bool") {
      input = document.createElement("input");
      input.type = "checkbox";
      input.checked = value === undefined ? !!field.default : !!value;
      var boolLabel = document.createElement("label");
      boolLabel.appendChild(input);
      boolLabel.appendChild(document.createTextNode(" 开启"));
      controlWrap.appendChild(boolLabel);
    } else if (field.type === "enum") {
      input = document.createElement("select");
      var options = field.options || [];
      for (var i = 0; i < options.length; i += 1) {
        var opt = document.createElement("option");
        opt.value = options[i];
        opt.textContent = options[i];
        input.appendChild(opt);
      }
      input.value = value === undefined ? field.default : String(value);
    } else if (field.type === "text" || field.type === "secret") {
      input = document.createElement("input");
      input.type = field.type === "secret" ? "password" : "text";
      input.value = value === undefined || value === null ? String(field.default || "") : String(value);
    } else {
      input = document.createElement("input");
      input.type = "number";
      if (field.min !== undefined) { input.min = String(field.min); }
      if (field.max !== undefined) { input.max = String(field.max); }
      input.step = field.step !== undefined ? String(field.step) : "1";
      input.value = value === undefined || value === null ? String(field.default) : String(value);
    }
    input.setAttribute("data-config-section", section);
    input.setAttribute("data-config-key", field.key);
    controlWrap.appendChild(input);
    row.appendChild(left);
    row.appendChild(controlWrap);
    return row;
  }

  function renderGeneralConfig(config) {
    var cfg = config && typeof config === "object" ? config : {};
    for (var s = 0; s < GENERAL_CONFIG_SECTIONS.length; s += 1) {
      var section = GENERAL_CONFIG_SECTIONS[s];
      var box = document.querySelector('.config-fields[data-config-section="' + section + '"]');
      if (!box) { continue; }
      box.textContent = "";
      var fields = GENERAL_CONFIG_FIELDS[section] || [];
      for (var i = 0; i < fields.length; i += 1) {
        box.appendChild(makeGeneralConfigRow(section, fields[i], cfg));
      }
    }
  }

  function readGeneralConfigValues(validate) {
    var patch = {};
    for (var s = 0; s < GENERAL_CONFIG_SECTIONS.length; s += 1) {
      patch[GENERAL_CONFIG_SECTIONS[s]] = {};
    }
    for (var g = 0; g < GENERAL_CONFIG_SECTIONS.length; g += 1) {
      var group = GENERAL_CONFIG_SECTIONS[g];
      var fields = GENERAL_CONFIG_FIELDS[group] || [];
      for (var i = 0; i < fields.length; i += 1) {
        var field = fields[i];
        var storeSection = field.storeSection || group;
        var input = document.querySelector(
          '.config-field-control [data-config-section="' + storeSection + '"][data-config-key="' + field.key + '"]'
        );
        if (!input) { continue; }
        if (field.type === "bool") {
          patch[storeSection][field.key] = !!input.checked;
        } else if (field.type === "enum") {
          patch[storeSection][field.key] = input.value;
        } else if (field.type === "text" || field.type === "secret") {
          patch[storeSection][field.key] = String(input.value || "").trim();
        } else {
          var raw = String(input.value || "").trim();
          if (validate) {
            if (raw === "") { throw new Error(field.label + " 不能为空"); }
            if (input.checkValidity && !input.checkValidity()) {
              throw new Error(field.label + " 的值不在允许范围");
            }
          }
          var num = Number(raw);
          if (validate && !isFinite(num)) { throw new Error(field.label + " 不是有效数字"); }
          patch[storeSection][field.key] = isFinite(num) ? num : raw;
        }
      }
    }
    return patch;
  }

  function readGeneralConfig() {
    return readGeneralConfigValues(true);
  }

  function diffGeneralConfig(full, baseline) {
    var patch = {};
    var sections = Object.keys(full || {});
    for (var s = 0; s < sections.length; s += 1) {
      var section = sections[s];
      var current = full[section] || {};
      var base = (baseline && typeof baseline[section] === "object" && baseline[section]) || {};
      var keys = Object.keys(current);
      for (var i = 0; i < keys.length; i += 1) {
        var key = keys[i];
        if (!Object.prototype.hasOwnProperty.call(base, key) || current[key] !== base[key]) {
          if (!patch[section]) { patch[section] = {}; }
          patch[section][key] = current[key];
        }
      }
    }
    return patch;
  }

  function setGeneralConfigControlsDisabled(disabled) {
    var box = $("settings-modules");
    if (!box) { return; }
    var controls = box.querySelectorAll(".config-fields input, .config-fields select, .config-fields textarea");
    for (var i = 0; i < controls.length; i += 1) {
      controls[i].disabled = !!disabled;
    }
  }

  // 宿主快捷开关是每个 Bot 独立的：只要任一 Bot 偏离插件默认值就标红，
  // 脱轨名单（含当前 Bot 自己）挂到 title 上。
  function configDriftTooltip(f) {
    var lines = (f.deviants || []).map(function (d) {
      return d.name + (d.is_self ? "（当前 Bot）" : "") + "：" + d.value
        + (d.reason ? "（" + d.reason + "）" : "");
    });
    return f.label + " 插件默认「" + f.default + "」，以下 Bot 不一致：\n"
      + lines.join("\n")
      + "\n去各 Bot 的宿主页面改好后重新读取。";
  }

  function applyGeneralConfigDrift(drift) {
    var fields = (drift && drift.fields) || {};
    var old = document.querySelectorAll(".config-field--drift");
    for (var i = 0; i < old.length; i += 1) {
      old[i].classList.remove("config-field--drift");
      old[i].title = "";
    }
    var keys = Object.keys(fields);
    for (var k = 0; k < keys.length; k += 1) {
      var f = fields[keys[k]];
      var input = document.querySelector(
        '.config-field-control [data-config-section="' + f.section + '"][data-config-key="' + f.key + '"]'
      );
      if (!input) { continue; }
      var row = input.closest ? input.closest(".config-field") : null;
      if (!row) { continue; }
      row.classList.add("config-field--drift");
      row.title = configDriftTooltip(f);
    }
    return keys.length;
  }

  var generalConfigReady = false;
  var generalConfigBaseline = {};

  function loadGeneralConfig(announce) {
    generalConfigReady = false;
    setGeneralConfigControlsDisabled(true);
    setGeneralConfigStatus("读取中…");
    return enqueueQuery("shell_general_config_get").then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取失败"); }
      renderGeneralConfig(res.config);
      generalConfigBaseline = readGeneralConfigValues(false);
      generalConfigReady = true;
      setGeneralConfigControlsDisabled(false);
      var driftCount = applyGeneralConfigDrift(res.config_drift);
      if (driftCount) {
        setGeneralConfigStatus("检测到 " + driftCount + " 项宿主配置与其它 Bot 不一致（已标红，悬停看详情）", true);
      } else {
        setGeneralConfigStatus(announce ? "已读取当前配置" : "");
      }
      return res;
    }).catch(function (err) {
      generalConfigReady = false;
      setGeneralConfigControlsDisabled(true);
      setGeneralConfigStatus("读取失败：" + (err && err.message ? err.message : err), true);
    });
  }

  function saveGeneralConfig() {
    if (!generalConfigReady) {
      setGeneralConfigStatus("配置还没读取成功，暂时不能保存；请先点「重新读取」。", true);
      return;
    }
    var full;
    try {
      full = readGeneralConfig();
    } catch (err) {
      setGeneralConfigStatus("保存失败：" + (err && err.message ? err.message : err), true);
      return;
    }
    var patch = diffGeneralConfig(full, generalConfigBaseline);
    if (!Object.keys(patch).length) {
      setGeneralConfigStatus("没有需要保存的改动");
      return;
    }
    setGeneralConfigStatus("保存中…");
    enqueueAction("shell_general_config_save", {
      config_json: JSON.stringify(patch)
    }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "保存失败"); }
      if (patch.plugin && Object.prototype.hasOwnProperty.call(patch.plugin, "sfx_enabled")
          && typeof sfx !== "undefined" && sfx && typeof sfx.setEnabled === "function") {
        sfx.setEnabled(!!patch.plugin.sfx_enabled);
      }
      setGeneralConfigStatus("已保存，并同步到本机所有安装聊天室插件的 Bot");
      loadMediaPrefs();
      return loadGeneralConfig(false);
    }).catch(function (err) {
      setGeneralConfigStatus("保存失败：" + (err && err.message ? err.message : err), true);
    });
  }

  renderGeneralConfig({});
  setGeneralConfigControlsDisabled(true);

  /* ── 使用页 / 配置页整体切换（2026-12-17 壳子） ─────────── */
  // 2026-12-24：控制台菜单直接复用聊天室角色栏的 installSelectionSlide，
  // 不再另起炉灶维护第二套绿块定位/过渡；这里只留一个无动画定位的薄封装。
  installSelectionSlide("settings-nav", ".settings-tab.is-active");
  function placeSettingsSlide(animate) {
    var nav = document.querySelector(".settings-nav");
    if (nav && typeof nav.__selectionSlidePlace === "function") {
      nav.__selectionSlidePlace(!animate);
    }
  }
  window.addEventListener("resize", function () { placeSettingsSlide(false); });

  function switchPage(page) {
    var toSettings = page === "settings";
    $("usage-view").hidden = toSettings;
    $("settings-view").hidden = !toSettings;
    if (toSettings) { placeSettingsSlide(false); }
    // 2026-12-24：从控制台返回聊天室时重放三个列表的选中绿块 ——
    // 控制台期间 #usage-view 隐藏，若此时 renderMyRoles() 等重渲染触发 place()，
    // 绿块会因 clientHeight=0 被置 opacity=0，回来后「我的角色」选中行样式就没了。
    else {
      requestAnimationFrame(function () {
        ["roomlist", "private-peers", "my-roles"].forEach(function (id) {
          var list = $(id);
          if (list && typeof list.__selectionSlidePlace === "function") { list.__selectionSlidePlace(); }
        });
      });
    }
  }
  // 设置页从隐藏变可见时立即定位绿块（不依赖入口函数，避免首次显示绿块停在 0）
  (function watchSettingsViewShow() {
    var v = $("settings-view");
    if (!v || typeof MutationObserver === "undefined") { return; }
    new MutationObserver(function () {
      if (!v.hidden) {
        placeSettingsSlide(false);
        autoGrowFormTextareas(true);   // 2027-01-02：从聊天室切回时补算衣橱/人格文本框高度
      }
    }).observe(v, { attributes: true, attributeFilter: ["hidden"] });
  }());

  /* ── 2026-12-31：参考图放大预览（衣橱 / 快速绘图 / 人物造型弹窗通用） ──
     直接复用聊天窗口的图片查看器 openImageViewer（单例：滚轮缩放锚定光标、拖动平移、
     双击还原、点遮罩 / Esc 关闭），隐藏「保存图片 / 复制提示词」并关闭翻页。 */
  function showRefImagePreview(uri) {
    var src = String(uri || "");
    if (!src) { return; }
    var holder = { __fullUri: src };
    openImageViewer(holder, { hideActions: true, noNav: true });
  }

  /* ── 衣橱标签页（2026-12-29）：人物造型预设库（需求文档 §15） ──────────
     - 只做配置：管理区（选已有造型 / 添加造型 / 删除造型）+ 操作区（AI 推荐 + 六项）；
     - 自动保存：没有保存按钮；「造型名字」有值才保存，没值只是页面草稿；
     - 重名不保存、不覆盖旧造型（后端返回 duplicate_name，这里提示）；
     - 与聊天室人物造型窗口不联动：套用只是复制五项。 */
  var wardrobeState = {
    loaded: false, loading: false,
    outfits: [], selectedId: "",
    // 2026-12-31：Bot 私人造型（人物造型表里「随剧情变化」那一行）—— 控制台衣橱下拉框里也有它们，
    // 选中即编辑该 Bot 自己那一行（保存走 bot_appearance_save，弹窗读同一行立即生效）。
    bots: [],
    // 2027-01-02：选中的 Bot 私人造型「随剧情变化」最近 3 次变化的历史记录状态
    history: { can_prev: false, can_next: false, total: 0, index: 0 },
    language: "en",
    saveTimer: null, aiBusy: false, aiSaveDeferred: false, copyBusy: false,
    // 2026-12-30 逆向区：选中的图片（一次一张）、上传后的暂存 id（同一张图重试复用）、重名校验状态
    imageName: "", imageDataUri: "", imageUploadId: "", imageUploading: false,
    nameDup: false,
    // 2026-12-30 图生图：衣橱参考图标签列表 [{id, chunks, uri, uploading}]
    refImages: []
  };

  // 2026-12-29：与聊天室「人物造型」弹窗同口径 —— 衣橱性别/年龄前端恒显示中文，
  // wardrobeState.language 仍由后端 prompt_language 刷新、写入仍用英文 value，后端口径不变。
  function wardrobeLabelDict() {
    return APPEARANCE_IDENTITY_LABELS.zh;
  }

  // 2026-12-29：kind 支持 "ok"（绿色 ✓）/ true（红色 ✗）/ false（普通灰字）；非空提示带轻弹入动画
  function setWardrobeStatus(text, kind) {
    var status = $("wardrobe-status");
    if (!status) { return; }
    var t = String(text || "");
    status.textContent = t ? ((kind === "ok" ? "✓ " : (kind === true ? "✗ " : "")) + t) : "";
    status.classList.toggle("is-error", kind === true);
    status.classList.toggle("is-ok", kind === "ok");
    if (t) {
      status.classList.remove("is-pop");
      void status.offsetWidth;
      status.classList.add("is-pop");
    }
  }

  // 性别下拉：空白 + 女 / 男（2026-12-29 恒显示中文，value 恒为英文 female/male）
  // 2026-12-29：性别下拉同时填两处——表单里的 #wardrobe-gender 与 AI 行的 #wardrobe-ai-gender（同一份值，双向同步）
  function fillWardrobeGenderSelect(select, current) {
    if (!select) { return; }
    var dict = wardrobeLabelDict();
    select.innerHTML = "";
    var blank = document.createElement("option");
    blank.value = "";
    blank.textContent = "空白";
    select.appendChild(blank);
    APPEARANCE_GENDER_VALUES.forEach(function (value, i) {
      var opt = document.createElement("option");
      opt.value = value;
      opt.textContent = dict.gender[i];
      select.appendChild(opt);
    });
    select.value = APPEARANCE_GENDER_VALUES.indexOf(current) >= 0 ? current : "";
  }

  function fillWardrobeGender(current) {
    fillWardrobeGenderSelect($("wardrobe-gender"), current);
    fillWardrobeGenderSelect($("wardrobe-ai-gender"), current);
  }

  // 年龄下拉：空白（value 空 = 不指定）+ 五档；非档位写法（如「二十出头」）原样作为特殊选项显示
  // 2026-12-29：「自动跟随剧情」是聊天室造型弹窗用语，衣橱里用「空白」与性别下拉同口径
  // 2026-12-29：同样同时填两处——表单里的 #wardrobe-age 与 AI 行的 #wardrobe-ai-age
  function fillWardrobeAgeSelect(select, current) {
    if (!select) { return; }
    var dict = wardrobeLabelDict();
    select.innerHTML = "";
    var blank = document.createElement("option");
    blank.value = "";
    blank.textContent = "空白";
    select.appendChild(blank);
    var raw = String(current || "").trim();
    var picked = APPEARANCE_AGE_VALUES.indexOf(raw) >= 0 ? raw : "";
    if (raw && !picked) {
      var special = document.createElement("option");
      special.value = raw;
      special.textContent = raw;
      special.setAttribute("data-special", "1");
      select.appendChild(special);
    }
    APPEARANCE_AGE_VALUES.forEach(function (value, i) {
      var opt = document.createElement("option");
      opt.value = value;
      opt.textContent = dict.age[i];
      select.appendChild(opt);
    });
    select.value = raw ? (picked || raw) : "";
  }

  function fillWardrobeAge(current) {
    fillWardrobeAgeSelect($("wardrobe-age"), current);
    fillWardrobeAgeSelect($("wardrobe-ai-age"), current);
  }

  function wardrobeReadForm() {
    var ageEl = $("wardrobe-age");
    var ageOpt = ageEl && ageEl.options ? ageEl.options[ageEl.selectedIndex] : null;
    var age = ageEl ? String(ageEl.value || "").trim() : "";
    if (ageOpt && ageOpt.getAttribute("data-special") === "1") {
      age = String(ageOpt.value || "").trim();
    }
    return {
      name: String(($("wardrobe-name") || {}).value || "").trim(),
      // 2027-01-01：人物名字（快速绘图「添加角色」默认角色名；可空、允许重复）
      person_name: String(($("wardrobe-person-name") || {}).value || "").trim(),
      gender: String(($("wardrobe-gender") || {}).value || ""),
      age: age,
      body: String(($("wardrobe-body") || {}).value || "").trim(),
      hair: String(($("wardrobe-hair") || {}).value || "").trim(),
      clothing: String(($("wardrobe-clothing") || {}).value || "").trim(),
      // 2026-12-30 图生图：参考图（只提交已上传成功的指纹，空标签不落库）
      ref_images: wardrobeRefs().filter(function (item) {
        return !!(item && item.id);
      }).map(function (item) { return item.id; })
    };
  }

  // 2026-12-29：衣橱表单（空白 / 添加造型 / 删除后重置）的性别、年龄默认选中 女 / 少年；
  // 选中已有造型时按它自己的值回显（旧造型是「空白」就显示空白，不篡改）。
  var WARDROBE_DEFAULT_GENDER = "female";
  var WARDROBE_DEFAULT_AGE = "teen";

  function wardrobeApplyDefaultIdentity() {
    ["wardrobe-gender", "wardrobe-ai-gender"].forEach(function (id) {
      var el = $(id);
      if (el) { el.value = WARDROBE_DEFAULT_GENDER; }
    });
    ["wardrobe-age", "wardrobe-ai-age"].forEach(function (id) {
      var el = $(id);
      if (el) { el.value = WARDROBE_DEFAULT_AGE; }
    });
  }

  // 2026-12-29：AI 行性别 / 年龄下拉与表单里的性别 / 年龄是同一份值（改一边另一边跟着变）
  function wardrobeSyncIdentity(sourceId, targetId) {
    var src = $(sourceId);
    var dst = $(targetId);
    if (!src || !dst) { return; }
    var v = String(src.value || "");
    dst.value = v;
    if (dst.value !== v) { dst.value = ""; }   // 目标下拉没有这个选项时退回空白（极端情况）
  }

  // AI 推荐时带给大模型的性别 / 年龄偏好（取 AI 行下拉；空串 = 用户没指定）
  function wardrobeAiIdentityValue(field) {
    var el = $("wardrobe-ai-" + field);
    return el ? String(el.value || "") : "";
  }

  // 只改 DOM 值、不触发 input 事件（不会反过来触发自动保存）
  function wardrobeFillForm(data) {
    var d = data || {};
    var nameEl = $("wardrobe-name");
    if (nameEl) { nameEl.value = String(d.name || ""); }
    // 2027-01-01：人物名字（数据里没有就清空——切换 / 新增 / 删除都要归位；
    // AI 推荐回填想保留现值时由调用方先读旧值自己传进来）
    var personEl = $("wardrobe-person-name");
    if (personEl) { personEl.value = String(d.person_name || ""); }
    fillWardrobeGender(String(d.gender || ""));
    fillWardrobeAge(String(d.age || ""));
    ["body", "hair", "clothing"].forEach(function (field) {
      var el = $("wardrobe-" + field);
      if (el) { el.value = String(d[field] || ""); autoGrowFormTextarea(el, true); }
    });
  }

  // ── 2026-12-30 图生图：衣橱「参考图区」（服装下方）前端辅助 ──────────
  // 上限 5 张、第 1 张主参考图；同一行左右并排；缩略图参考聊天窗口图片尺寸；
  // 删除按钮悬浮右上角；传图走 ref_image_push 分片上传到公账（只存指纹引用，不存图本体）。
  var WARDROBE_REF_MAX = 5;
  var WARDROBE_REF_MAX_BYTES = 5 * 1024 * 1024;
  var WARDROBE_REF_TYPES = ["image/jpeg", "image/png", "image/webp"];
  var wardrobeRefPickingIndex = -1;

  function wardrobeRefs() {
    if (!Array.isArray(wardrobeState.refImages)) { wardrobeState.refImages = []; }
    return wardrobeState.refImages;
  }

  function wardrobeSetRefImages(list) {
    var out = [];
    (Array.isArray(list) ? list : []).forEach(function (item) {
      if (!item) { return; }
      if (typeof item === "string" && item) {
        out.push({ id: item, chunks: 1, uri: "", uploading: false });
      } else if (item && item.id) {
        out.push({
          id: String(item.id),
          chunks: Number(item.chunks || 1),
          uri: String(item.uri || ""),
          uploading: false
        });
      }
    });
    wardrobeState.refImages = out.slice(0, WARDROBE_REF_MAX);
    wardrobeRenderRefImages();
  }

  function wardrobeRenderRefImages() {
    var wrap = $("wardrobe-ref-list");
    if (!wrap) { return; }
    var list = wardrobeRefs();
    wrap.innerHTML = "";
    list.forEach(function (item, index) {
      var tag = document.createElement("div");
      var hasImg = !!(item.id || item.uri);
      tag.className = "wardrobe-ref-tag" + (hasImg ? " has-image" : "") + (item.uploading ? " is-uploading" : "");
      var img = document.createElement("img");
      img.className = "wardrobe-ref-img";
      img.alt = "参考图";
      img.hidden = true;
      var empty = document.createElement("span");
      empty.className = "wardrobe-ref-empty";
      empty.textContent = item.uploading ? "上传中…" : "点击上传 / 粘贴";
      tag.appendChild(img);
      tag.appendChild(empty);
      var del = document.createElement("button");
      del.type = "button";
      del.className = "wardrobe-ref-del";
      del.title = "删除这张参考图";
      del.setAttribute("aria-label", "删除这张参考图");
      del.textContent = "×";
      del.addEventListener("click", function (ev) {
        ev.stopPropagation();
        wardrobeRemoveRefImage(index);
      });
      tag.appendChild(del);
      tag.addEventListener("click", function () {
        if (item.id || item.uploading) { return; }
        wardrobePickRefImage(index);
      });
      // 2026-12-31：双击参考图放大预览（空标签不绑，避免双击误触发选图）
      if (hasImg) {
        tag.addEventListener("dblclick", function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          if (item.uri) { showRefImagePreview(item.uri); }
        });
      }
      if (item.uri) {
        img.src = item.uri;
        img.hidden = false;
        empty.hidden = true;
      } else if (item.id) {
        // 已存公账的参考图：按 ref:<sha> 分片取回显示
        resolveMedia("ref:" + item.id, Number(item.chunks || 1)).then(function (uri) {
          if (uri && !item.uri) {
            item.uri = uri;
            img.src = uri;
            img.hidden = false;
            empty.hidden = true;
          }
        }).catch(function () {});
      }
      wrap.appendChild(tag);
    });
    var addBtn = $("wardrobe-ref-add");
    if (addBtn) {
      addBtn.disabled = list.length >= WARDROBE_REF_MAX || list.some(function (x) { return !!x.uploading; });
    }
  }

  function wardrobeAddRefImage() {
    var list = wardrobeRefs();
    if (list.length >= WARDROBE_REF_MAX) {
      setWardrobeStatus("参考图最多 " + WARDROBE_REF_MAX + " 张", true);
      return;
    }
    list.push({ id: "", chunks: 0, uri: "", uploading: false });
    wardrobeRenderRefImages();
  }

  function wardrobePickRefImage(index) {
    var input = $("wardrobe-ref-file");
    if (!input) { return; }
    wardrobeRefPickingIndex = index;
    input.value = "";
    input.click();
  }

  function wardrobeRemoveRefImage(index) {
    var list = wardrobeRefs();
    if (index < 0 || index >= list.length) { return; }
    list.splice(index, 1);
    wardrobeRenderRefImages();
    if (wardrobeReadForm().name) { scheduleWardrobeSave(); }
  }

  function wardrobeReadRefFile(file) {
    return new Promise(function (resolveFile, rejectFile) {
      var reader = new FileReader();
      reader.onload = function () { resolveFile(String(reader.result || "")); };
      reader.onerror = function () { rejectFile(new Error("读取图片失败")); };
      reader.readAsDataURL(file);
    });
  }

  async function wardrobePushRefImage(dataUri) {
    var chunkSize = 60000;
    var total = Math.max(1, Math.ceil(dataUri.length / chunkSize));
    var uploadId = "r_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 8);
    var last = null;
    for (var i = 0; i < total; i += 1) {
      last = await enqueueAction("ref_image_push", {
        upload_id: uploadId,
        index: i,
        total: total,
        chunk: dataUri.slice(i * chunkSize, (i + 1) * chunkSize)
      });
      if (!last || !last.ok) { throw new Error((last && last.error) || "参考图上传失败"); }
    }
    if (!last || !last.done || !last.media_id) { throw new Error("参考图上传未完成"); }
    return last;
  }

  async function wardrobeUploadRefFile(index, file) {
    var list = wardrobeRefs();
    if (!file || index < 0 || index >= list.length) { return; }
    var type = String(file.type || "").toLowerCase();
    if (WARDROBE_REF_TYPES.indexOf(type) < 0) {
      setWardrobeStatus("只支持 JPG / PNG / WebP 图片", true);
      return;
    }
    if (file.size > WARDROBE_REF_MAX_BYTES) {
      setWardrobeStatus("图片太大（最大 5MB）", true);
      return;
    }
    list[index] = { id: "", chunks: 0, uri: "", uploading: true };
    wardrobeRenderRefImages();
    try {
      var dataUri = await wardrobeReadRefFile(file);
      var res = await wardrobePushRefImage(dataUri);
      list[index] = {
        id: String(res.media_id || ""),
        chunks: Number(res.chunks || 1),
        uri: dataUri,
        uploading: false
      };
      wardrobeRenderRefImages();
      setWardrobeStatus("参考图已添加", false);
      if (wardrobeReadForm().name) { scheduleWardrobeSave(); }
    } catch (error) {
      list[index] = { id: "", chunks: 0, uri: "", uploading: false };
      wardrobeRenderRefImages();
      setWardrobeStatus("参考图上传失败：" + (error && error.message ? error.message : error), true);
    }
  }

  function wardrobeOnRefPaste(ev) {
    var cd = ev.clipboardData || window.clipboardData;
    if (!cd) { return; }
    var files = [];
    var items = cd.items || [];
    for (var i = 0; i < items.length; i += 1) {
      var it = items[i];
      if (it && it.type && it.type.indexOf("image/") === 0) {
        var f = it.getAsFile && it.getAsFile();
        if (f) { files.push(f); }
      }
    }
    if (!files.length) { return; }
    ev.preventDefault();
    var list = wardrobeRefs();
    var idx = -1;
    for (var j = 0; j < list.length; j += 1) {
      if (!list[j].id && !list[j].uploading) { idx = j; break; }
    }
    if (idx < 0) {
      if (list.length >= WARDROBE_REF_MAX) {
        setWardrobeStatus("参考图最多 " + WARDROBE_REF_MAX + " 张", true);
        return;
      }
      list.push({ id: "", chunks: 0, uri: "", uploading: false });
      idx = list.length - 1;
      wardrobeRenderRefImages();
    }
    wardrobeUploadRefFile(idx, files[0]);
  }

  // ── 2026-12-30 逆向区（图片反推造型）前端辅助 ───────────────────────
  // 单张图片上限 5MB（与后端 MAX_WARDROBE_IMAGE_BYTES 同口径）、只收 JPG / PNG / WebP、一次一张
  var WARDROBE_IMAGE_MAX_BYTES = 5 * 1024 * 1024;
  var WARDROBE_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];

  function wardrobePresetNameValue() {
    var el = $("wardrobe-ai-name");
    return el ? String(el.value || "").trim() : "";
  }
  // 2027-01-01：许愿池「预设人物名字」输入框（"" = 没填，交给模型 / 沿用原名）
  function wardrobePresetPersonNameValue() {
    var el = $("wardrobe-ai-person-name");
    return el ? String(el.value || "").trim() : "";
  }

  // 预设名字重名校验（鼠标离开输入框时触发）：与衣橱现有造型重名 → 返回 true（禁用 AI 按钮并提示）；
  // 修改模式下与当前正在修改的这个造型自己同名不算重名（与「造型名字不能重复」同口径：去首尾空格）
  function wardrobePresetNameIsDuplicate() {
    var name = wardrobePresetNameValue();
    if (!name) { return false; }
    var selfId = String(wardrobeState.selectedId || "");
    for (var i = 0; i < wardrobeState.outfits.length; i += 1) {
      var outfit = wardrobeState.outfits[i] || {};
      if (selfId && String(outfit.outfit_id || "") === selfId) { continue; }
      if (String(outfit.name || "").trim() === name) { return true; }
    }
    return false;
  }

  function wardrobeSetPresetDup(isDup, showHint) {
    wardrobeState.nameDup = !!isDup;
    var nameEl = $("wardrobe-ai-name");
    if (nameEl) { nameEl.classList.toggle("is-dup", wardrobeState.nameDup); }
    if (wardrobeState.nameDup) {
      if (showHint !== false) { setWardrobeStatus("造型名字和现有造型重复，请换一个名字", true); }
    } else if (showHint !== false) {
      setWardrobeStatus("", false);
    }
    wardrobeSyncAiButton();
  }

  function wardrobeValidatePresetName() {
    wardrobeSetPresetDup(wardrobePresetNameIsDuplicate(), true);
  }

  // 清空逆向区的临时输入（选中的图片 + 预设名字）；只清页面状态，不碰造型数据
  function wardrobeClearReverseZone(which) {
    var mode = which || "all";
    if (mode === "all" || mode === "name") {
      var nameEl = $("wardrobe-ai-name");
      if (nameEl) { nameEl.value = ""; nameEl.classList.remove("is-dup"); }
      var personNameEl = $("wardrobe-ai-person-name");
      if (personNameEl) { personNameEl.value = ""; }
      wardrobeState.nameDup = false;
    }
    if (mode === "all" || mode === "image") {
      var fileEl = $("wardrobe-ai-image");
      if (fileEl) { fileEl.value = ""; }
      wardrobeState.imageName = "";
      wardrobeState.imageDataUri = "";
      wardrobeState.imageUploadId = "";
    }
  }

  // 文件选择框选完：校验格式 / 大小 → 读成 data URI（data:image/...;base64,...）存进状态
  function wardrobeOnImagePicked() {
    var fileEl = $("wardrobe-ai-image");
    var file = fileEl && fileEl.files && fileEl.files[0] ? fileEl.files[0] : null;
    if (!file) { return; }
    var name = String(file.name || "");
    var lower = name.toLowerCase();
    var type = String(file.type || "").toLowerCase();
    var okType = WARDROBE_IMAGE_TYPES.indexOf(type) >= 0 ||
      /\.(jpe?g|png|webp)$/.test(lower);
    if (!okType) {
      wardrobeClearReverseZone("image");
      setWardrobeStatus("只支持 JPG / PNG / WebP 图片，换一张试试", true);
      wardrobeSyncAiButton();
      return;
    }
    if (Number(file.size || 0) > WARDROBE_IMAGE_MAX_BYTES) {
      wardrobeClearReverseZone("image");
      setWardrobeStatus("图片太大（最大 5MB）", true);
      wardrobeSyncAiButton();
      return;
    }
    var reader = new FileReader();
    reader.onload = function () {
      // 读图期间用户又换了图 / 清空了 → 丢弃这次结果
      var cur = fileEl && fileEl.files && fileEl.files[0] ? fileEl.files[0] : null;
      if (cur !== file) { return; }
      wardrobeState.imageName = name;
      wardrobeState.imageDataUri = String(reader.result || "");
      wardrobeState.imageUploadId = "";   // 新图重新上传
      setWardrobeStatus("已选择图片：" + name, false);
      wardrobeSyncAiButton();
    };
    reader.onerror = function () {
      wardrobeClearReverseZone("image");
      setWardrobeStatus("读取图片失败，换一张试试", true);
      wardrobeSyncAiButton();
    };
    reader.readAsDataURL(file);
  }

  // 图片分片上传（同发图 push_media 的 60K 分片约定：宿主 args JSON 总量 ≤ 65536 字节）；同一张图重试复用 upload_id
  async function wardrobeUploadImage() {
    if (wardrobeState.imageUploadId) { return wardrobeState.imageUploadId; }
    var dataUri = String(wardrobeState.imageDataUri || "");
    if (!dataUri) { throw new Error("图片还没读好，稍等一下再点"); }
    var uid = "wimg_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
    var CHUNK = 60000;
    var total = Math.max(1, Math.ceil(dataUri.length / CHUNK));
    for (var i = 0; i < total; i += 1) {
      var res = await enqueueAction("wardrobe_image_push", {
        upload_id: uid,
        index: i,
        total: total,
        chunk: dataUri.slice(i * CHUNK, (i + 1) * CHUNK)
      });
      if (!res || !res.ok) { throw new Error((res && res.error) || "图片上传失败"); }
    }
    wardrobeState.imageUploadId = uid;
    return uid;
  }

  // 2026-12-31：Bot 私人造型在下拉框里的 value 形如 "bot:<member_id>"（与衣橱造型 outfit_id 区分）
  var WARDROBE_BOT_PREFIX = "bot:";

  function wardrobeIsBotId(id) {
    return String(id || "").indexOf(WARDROBE_BOT_PREFIX) === 0;
  }

  function wardrobeFindBot(memberId) {
    var mid = String(memberId || "");
    var bots = Array.isArray(wardrobeState.bots) ? wardrobeState.bots : [];
    for (var i = 0; i < bots.length; i += 1) {
      if (String(bots[i].member_id || "") === mid) { return bots[i]; }
    }
    return null;
  }

  // 2027-01-02：仅选中「Bot 私人造型（随剧情变化）」时显示「上一套 / 下一套」，
  // 回顾最近 3 次变化的历史记录（与聊天室人物造型弹窗同一份历史）。
  function updateWardrobeHistoryButtons() {
    var wrap = $("wardrobe-history-btns");
    var show = !!(wrap && wardrobeIsBotId(wardrobeState.selectedId));
    if (wrap) { wrap.hidden = !show; }
    var h = wardrobeState.history || {};
    var prevBtn = $("wardrobe-history-prev");
    var nextBtn = $("wardrobe-history-next");
    if (prevBtn) { prevBtn.disabled = !show || !h.can_prev; }
    if (nextBtn) { nextBtn.disabled = !show || !h.can_next; }
  }

  function wardrobeRefreshHistoryButtons(id) {
    var curId = String(id || wardrobeState.selectedId || "");
    if (wardrobeIsBotId(curId)) {
      var mid = curId.slice(WARDROBE_BOT_PREFIX.length);
      enqueueQuery("bot_appearance_get", { member_id: mid }).then(function (res) {
        if (String(wardrobeState.selectedId || "") !== curId) { return; }
        wardrobeState.history = (res && res.ok && res.dynamic_history) || { can_prev: false, can_next: false, total: 0, index: 0 };
        updateWardrobeHistoryButtons();
      }).catch(function () {
        if (String(wardrobeState.selectedId || "") === curId) {
          wardrobeState.history = { can_prev: false, can_next: false, total: 0, index: 0 };
          updateWardrobeHistoryButtons();
        }
      });
    } else {
      wardrobeState.history = { can_prev: false, can_next: false, total: 0, index: 0 };
      updateWardrobeHistoryButtons();
    }
  }

  function wardrobeHistoryStep(direction) {
    var id = String(wardrobeState.selectedId || "");
    if (!wardrobeIsBotId(id)) { return; }
    var mid = id.slice(WARDROBE_BOT_PREFIX.length);
    wardrobeCancelPendingSave();
    var prevBtn = $("wardrobe-history-prev");
    var nextBtn = $("wardrobe-history-next");
    if (prevBtn) { prevBtn.disabled = true; }
    if (nextBtn) { nextBtn.disabled = true; }
    enqueueAction("bot_appearance_history_step", {
      member_id: mid, direction: direction
    }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "切换失败"); }
      if (String(wardrobeState.selectedId || "") !== id) { return; }
      var data = res.dynamic_appearance || res.appearance || {};
      var bot = wardrobeFindBot(mid);
      if (bot) {
        ["gender", "age", "body", "hair", "clothing"].forEach(function (f) {
          bot[f] = String(data[f] || "").trim();
        });
        bot.ref_images = Array.isArray(res.dynamic_ref_images) ? res.dynamic_ref_images : (res.ref_images || []);
      }
      var outfit = wardrobeFindOutfit(id);
      wardrobeFillForm(outfit || {});
      wardrobeSetRefImages(outfit ? outfit.ref_images : []);
      if (res.dynamic_history !== undefined) { wardrobeState.history = res.dynamic_history || {}; }
      updateWardrobeHistoryButtons();
      setWardrobeStatus("", false);
    }).catch(function (error) {
      if (String(wardrobeState.selectedId || "") !== id) { return; }
      updateWardrobeHistoryButtons();
      setWardrobeStatus("切换造型失败：" + (error && error.message ? error.message : error), true);
    });
  }

  // 读 Bot 私人造型（人物造型表「随剧情变化」那一行）：五要素 + 参考图清单（含分片数）
  function loadWardrobeBots() {
    return enqueueQuery("img_role_sources").then(function (rs) {
      var bots = (rs && rs.ok && Array.isArray(rs.bots)) ? rs.bots : [];
      return Promise.all(bots.map(function (b) {
        var mid = String((b && b.member_id) || "").trim();
        if (!mid) { return null; }
        var label = String((b && b.label) || (b && b.default_name) || mid);
        var fallbackDyn = (b && b.dynamic) || {};
        return enqueueQuery("bot_appearance_get", { member_id: mid }).then(function (res) {
          var dyn = (res && res.ok && res.dynamic_appearance) || fallbackDyn;
          var refs = (res && res.ok && Array.isArray(res.dynamic_ref_images)) ? res.dynamic_ref_images : [];
          return {
            member_id: mid, label: label, default_name: String((b && b.default_name) || ""),
            gender: String(dyn.gender || "").trim(), age: String(dyn.age || "").trim(),
            body: String(dyn.body || "").trim(), hair: String(dyn.hair || "").trim(),
            clothing: String(dyn.clothing || "").trim(), ref_images: refs
          };
        }).catch(function () {
          return {
            member_id: mid, label: label, default_name: String((b && b.default_name) || ""),
            gender: String(fallbackDyn.gender || "").trim(), age: String(fallbackDyn.age || "").trim(),
            body: String(fallbackDyn.body || "").trim(), hair: String(fallbackDyn.hair || "").trim(),
            clothing: String(fallbackDyn.clothing || "").trim(), ref_images: []
          };
        });
      }));
    }).then(function (list) {
      wardrobeState.bots = (list || []).filter(function (x) { return !!x; });
    }).catch(function () {
      wardrobeState.bots = [];
    });
  }

  function wardrobeFindOutfit(outfitId) {
    var id = String(outfitId || "");
    if (wardrobeIsBotId(id)) {
      var bot = wardrobeFindBot(id.slice(WARDROBE_BOT_PREFIX.length));
      if (!bot) { return null; }
      return {
        __bot__: bot.member_id, outfit_id: id,
        name: String(bot.label || bot.default_name || bot.member_id),
        gender: bot.gender, age: bot.age, body: bot.body, hair: bot.hair, clothing: bot.clothing,
        ref_images: bot.ref_images || []
      };
    }
    for (var i = 0; i < wardrobeState.outfits.length; i += 1) {
      if (String(wardrobeState.outfits[i].outfit_id || "") === id) { return wardrobeState.outfits[i]; }
    }
    return null;
  }

  function renderWardrobeSelect() {
    var select = $("wardrobe-select");
    if (!select) { return; }
    select.innerHTML = "";
    var ph = document.createElement("option");
    ph.value = "";
    ph.textContent = "请选择已有造型";
    select.appendChild(ph);
    // 2026-12-31：分组显示 —— Bot 私人造型在最上面，衣橱已有造型在下（不与公共造型混排）
    var bots = Array.isArray(wardrobeState.bots) ? wardrobeState.bots : [];
    if (bots.length) {
      var botGroup = document.createElement("optgroup");
      botGroup.label = "Bot 私人造型（随剧情变化）";
      bots.forEach(function (bot) {
        var opt = document.createElement("option");
        opt.value = WARDROBE_BOT_PREFIX + String(bot.member_id || "");
        opt.textContent = String(bot.label || bot.default_name || bot.member_id || "");
        botGroup.appendChild(opt);
      });
      select.appendChild(botGroup);
    }
    if (wardrobeState.outfits.length) {
      var outfitGroup = document.createElement("optgroup");
      outfitGroup.label = "衣橱已有造型";
      wardrobeState.outfits.forEach(function (outfit) {
        var opt = document.createElement("option");
        opt.value = String(outfit.outfit_id || "");
        opt.textContent = String(outfit.name || "");
        outfitGroup.appendChild(opt);
      });
      select.appendChild(outfitGroup);
    }
    select.value = wardrobeState.selectedId || "";
    if (select.value !== (wardrobeState.selectedId || "")) {
      select.value = "";
      wardrobeState.selectedId = "";
    }
    var delBtn = $("wardrobe-delete");
    if (delBtn) { delBtn.disabled = !!wardrobeState.aiBusy || !wardrobeState.selectedId || wardrobeIsBotId(wardrobeState.selectedId); }
    // 2026-12-31：复制造型要有选中造型才能点（没选中 / 复制进行中禁用）
    var copyBtn = $("wardrobe-copy");
    if (copyBtn) { copyBtn.disabled = !wardrobeState.selectedId || !!wardrobeState.copyBusy || !!wardrobeState.aiBusy; }
    // 2027-01-01：复制造型提示词同样要有选中造型（读当前表单六项，不依赖后端）
    var copyPromptBtn = $("wardrobe-copy-prompt");
    if (copyPromptBtn) { copyPromptBtn.disabled = !wardrobeState.selectedId; }
    updateWardrobeHistoryButtons();
  }

  function wardrobeCancelPendingSave() {
    if (wardrobeState.saveTimer) {
      clearTimeout(wardrobeState.saveTimer);
      wardrobeState.saveTimer = null;
    }
  }

  // 切换 / 添加 / AI 推荐前：把防抖中还没落盘的改动立刻存掉（别丢），再继续
  function wardrobeFlushPendingSave() {
    if (!wardrobeState.saveTimer) { return; }
    clearTimeout(wardrobeState.saveTimer);
    wardrobeState.saveTimer = null;
    wardrobeSave();
  }

  // 读取衣橱列表；返回 Promise<boolean>（供首次进入失败时允许下次重试）
  function wardrobeLoad() {
    if (wardrobeState.loading) { return Promise.resolve(true); }
    wardrobeState.loading = true;
    setWardrobeStatus("读取中…", false);
    return enqueueQuery("wardrobe_list").then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取衣橱失败"); }
      wardrobeState.outfits = Array.isArray(res.outfits) ? res.outfits : [];
      wardrobeState.language = res.prompt_language === "zh" ? "zh" : "en";
      // 2026-12-31：Bot 私人造型（每只 Bot「随剧情变化」那一行）也一起读出来放进下拉框
      return loadWardrobeBots().then(function () { return res; });
    }).then(function () {
      wardrobeState.loaded = true;
      // 构建性别 / 年龄选项（初始无选中 → 空白表单，默认选中 女 / 少年）
      fillWardrobeGender("");
      fillWardrobeAge("");
      wardrobeApplyDefaultIdentity();
      renderWardrobeSelect();
      wardrobeSyncAiButton();
      setWardrobeStatus("", false);
      return true;
    }).catch(function (error) {
      setWardrobeStatus("读取衣橱失败：" + (error && error.message ? error.message : error), true);
      return false;
    }).then(function (ok) {
      wardrobeState.loading = false;
      return ok;
    });
  }

  // 2026-12-31：重新进入衣橱页时静默刷新一次（衣橱造型 + 各 Bot 私人造型的最新五要素与参考图），
  // 修「聊天室那边已经换了造型/自画像，衣橱里参考图还是老图」。不重置未选中的草稿、不动 AI 在途状态。
  function wardrobeRefresh() {
    if (wardrobeState.loading || wardrobeState.aiBusy || wardrobeState.copyBusy) {
      return Promise.resolve(false);
    }
    if (wardrobeRefs().some(function (x) { return x && x.uploading; })) {
      return Promise.resolve(false);
    }
    wardrobeFlushPendingSave();
    var keepId = wardrobeState.selectedId || "";
    wardrobeState.loading = true;
    return enqueueQuery("wardrobe_list").then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取衣橱失败"); }
      wardrobeState.outfits = Array.isArray(res.outfits) ? res.outfits : [];
      wardrobeState.language = res.prompt_language === "zh" ? "zh" : "en";
      return loadWardrobeBots().then(function () { return res; });
    }).then(function () {
      if (keepId) {
        var fresh = wardrobeFindOutfit(keepId);
        if (fresh) {
          wardrobeState.selectedId = keepId;
          wardrobeFillForm(fresh);
          wardrobeSetRefImages(fresh.ref_images || []);
          var isBot = wardrobeIsBotId(keepId);
          var nameEl = $("wardrobe-name");
          if (nameEl) {
            nameEl.readOnly = isBot;
            nameEl.title = isBot ? "Bot 私人造型的名字只读（跟随 Bot 名字）" : "";
          }
        } else {
          wardrobeState.selectedId = "";
        }
      }
      renderWardrobeSelect();
      wardrobeSyncAiButton();
      wardrobeRefreshHistoryButtons(wardrobeState.selectedId);
      return true;
    }).catch(function () {
      return false;
    }).then(function (ok) {
      wardrobeState.loading = false;
      return ok;
    });
  }

  // 管理区下拉框切换：选中已有造型 → 回填操作区；选占位项 → 操作区清空
  function wardrobeSelectOutfit(outfitId) {
    if (wardrobeState.aiBusy) { renderWardrobeSelect(); return; }
    wardrobeFlushPendingSave();
    var id = String(outfitId || "");
    var outfit = wardrobeFindOutfit(id);
    wardrobeState.selectedId = outfit ? id : "";
    wardrobeFillForm(outfit || {});
    wardrobeSetRefImages(outfit ? outfit.ref_images : []);
    // 2026-12-31：Bot 私人造型的名字 = Bot 名字（只读）；衣橱造型照旧可改
    var isBot = !!outfit && wardrobeIsBotId(id);
    var nameElNow = $("wardrobe-name");
    if (nameElNow) {
      nameElNow.readOnly = isBot;
      nameElNow.title = isBot ? "Bot 私人造型的名字只读（跟随 Bot 名字）" : "";
    }
    if (!outfit) { wardrobeApplyDefaultIdentity(); }
    var descEl = $("wardrobe-ai-desc");
    if (descEl) { descEl.value = ""; }   // 描述框是草稿：切换造型即清空
    wardrobeClearReverseZone("all");     // 2026-12-30：逆向区的选图 / 预设名字同样是临时输入，切换造型即清空
    setWardrobeStatus("", false);
    renderWardrobeSelect();
    wardrobeSyncAiButton();
    // 2027-01-02：选中 Bot 私人造型时读最近 3 次变化的历史记录，决定「上一套 / 下一套」禁用态
    wardrobeRefreshHistoryButtons(wardrobeState.selectedId);
  }

  // 「添加造型」：清空操作区腾出位置（等同取消选中 + 清空六项 + 清空描述草稿）
  function wardrobeAddNew() {
    if (wardrobeState.aiBusy) { return; }
    wardrobeFlushPendingSave();
    wardrobeState.selectedId = "";
    wardrobeState.history = { can_prev: false, can_next: false, total: 0, index: 0 };
    wardrobeFillForm({});
    wardrobeSetRefImages([]);
    wardrobeApplyDefaultIdentity();
    var descEl = $("wardrobe-ai-desc");
    if (descEl) { descEl.value = ""; }
    wardrobeClearReverseZone("all");
    setWardrobeStatus("", false);
    renderWardrobeSelect();
    wardrobeSyncAiButton();
    var nameEl = $("wardrobe-name");
    if (nameEl) { nameEl.readOnly = false; nameEl.title = ""; nameEl.focus(); }
  }

  // 2026-12-31：复制造型 —— 以当前选中的造型（衣橱造型或 Bot 私人造型）为底，新建一个衣橱造型：
  // 新名字 = 原名字 + "_" + 时间戳（秒级 Unix 时间戳）；性别 / 年龄 / 身材 / 发型 / 服装 五要素原样复制；
  // 参考图只把原造型的公账指纹清单原样带上（同一个 sha 引用，不重新上传、不复制图片文件）。
  function wardrobeCopySelected() {
    if (wardrobeState.copyBusy || wardrobeState.aiBusy) { return Promise.resolve(null); }
    wardrobeFlushPendingSave();
    var srcId = wardrobeState.selectedId || "";
    if (!srcId) {
      setWardrobeStatus("先选一个要复制的造型", true);
      return Promise.resolve(null);
    }
    var src = wardrobeFindOutfit(srcId);
    if (!src) {
      setWardrobeStatus("当前选中的造型已经找不到了", true);
      return Promise.resolve(null);
    }
    var baseName = String(src.name || "").trim();
    if (!baseName) {
      setWardrobeStatus("这个造型还没有名字，先起个名字再复制", true);
      return Promise.resolve(null);
    }
    var newName = baseName + "_" + String(Math.floor(Date.now() / 1000));
    var refIds = (Array.isArray(src.ref_images) ? src.ref_images : []).map(function (item) {
      if (typeof item === "string") { return item; }
      return String((item && item.id) || "");
    }).filter(function (x) { return !!x; });
    var payload = {
      name: newName,
      // 2027-01-01：人物名字原样带上（复制出来的是同一人物的另一套造型）
      person_name: String(src.person_name || ""),
      gender: String(src.gender || ""),
      age: String(src.age || ""),
      body: String(src.body || ""),
      hair: String(src.hair || ""),
      clothing: String(src.clothing || ""),
      ref_images: refIds
    };
    wardrobeState.copyBusy = true;
    setWardrobeStatus("正在复制造型…", false);
    renderWardrobeSelect();
    return enqueueAction("wardrobe_save", {
      outfit_id: "", outfit_json: JSON.stringify(payload)
    }).then(function (res) {
      if (!res || !res.ok) {
        var err = new Error((res && res.error) || "复制失败");
        err.code = res && res.code;
        throw err;
      }
      wardrobeState.outfits = Array.isArray(res.outfits) ? res.outfits : wardrobeState.outfits;
      var saved = res.outfit || {};
      var newId = String(saved.outfit_id || "");
      if (newId) { wardrobeSelectOutfit(newId); }
      setWardrobeStatus("已复制为「" + newName + "」", "ok");
      return res;
    }).catch(function (error) {
      setWardrobeStatus("复制失败：" + (error && error.message ? error.message : error), true);
      return null;
    }).then(function (res) {
      wardrobeState.copyBusy = false;
      renderWardrobeSelect();
      return res;
    });
  }

  // 2027-01-01：复制造型提示词 —— 把当前选中造型的「人物名字 / 性别 / 年龄 / 身材 / 发型 / 发色 / 服装」
  // 整理成纯文本塞进剪贴板，方便直接贴到外部网页 AI 咨询造型建议（不含造型名字）。
  // 取表单当前值（含未落盘的编辑），性别 / 年龄取中文显示文案；空白项不输出。
  function wardrobeCopyPrompt() {
    if (!wardrobeState.selectedId) { setWardrobeStatus("先选一个要复制提示词的造型", true); return; }
    var lines = [];
    function pushLine(label, value) {
      var v = String(value == null ? "" : value).trim();
      if (v) { lines.push(label + "：" + v); }
    }
    pushLine("人物名字", ($("wardrobe-person-name") || {}).value);
    ["gender", "age"].forEach(function (field) {
      var el = $("wardrobe-" + field);
      if (!el || !String(el.value || "").trim()) { return; }
      var opt = el.selectedOptions && el.selectedOptions[0];
      pushLine(field === "gender" ? "性别" : "年龄", opt ? opt.textContent : el.value);
    });
    pushLine("身材", ($("wardrobe-body") || {}).value);
    pushLine("发型 / 发色", ($("wardrobe-hair") || {}).value);
    pushLine("服装", ($("wardrobe-clothing") || {}).value);
    var text = lines.join("\n");
    if (!text) { setWardrobeStatus("这个造型还没有可复制的内容", true); return; }
    var btn = $("wardrobe-copy-prompt");
    var copied = false;
    try {
      // iframe 沙箱禁了 clipboard API ⇒ 沿用离屏 textarea + execCommand("copy") 通路
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.left = "-9999px";
      document.body.appendChild(area);
      area.focus();
      area.select();
      copied = document.execCommand("copy");
      document.body.removeChild(area);
    } catch (error) { copied = false; }
    if (copied) {
      setWardrobeStatus("造型提示词已复制到剪贴板", "ok");
      if (btn) {
        btn.textContent = "已复制";
        setTimeout(function () { btn.textContent = "复制造型提示词"; }, 1500);
      }
    } else {
      setWardrobeStatus("复制失败，请检查浏览器剪贴板权限", true);
    }
  }

  // 保存：造型名字为空 ⇒ 不保存（只是页面草稿）；有值 ⇒ 新增（selectedId 为空）或改写
  function wardrobeSave() {
    wardrobeCancelPendingSave();
    var payload = wardrobeReadForm();
    var targetId = wardrobeState.selectedId || "";
    // 2026-12-31：选中的是 Bot 私人造型 → 写回该 Bot 自己那一行（弹窗读的是同一行，立即生效）
    if (wardrobeIsBotId(targetId)) {
      return wardrobeSaveBot(targetId.slice(WARDROBE_BOT_PREFIX.length), payload);
    }
    if (!payload.name) {
      setWardrobeStatus("起个造型名字才会自动保存", false);
      return Promise.resolve(null);
    }
    return enqueueAction("wardrobe_save", {
      outfit_id: targetId,
      outfit_json: JSON.stringify(payload)
    }).then(function (res) {
      if (!res || !res.ok) {
        var err = new Error((res && res.error) || "保存失败");
        err.code = res && res.code;
        throw err;
      }
      wardrobeState.outfits = Array.isArray(res.outfits) ? res.outfits : wardrobeState.outfits;
      var saved = res.outfit || {};
      var savedId = String(saved.outfit_id || targetId);
      if (!targetId && !wardrobeState.selectedId) {
        // 新增成功：只有用户没另起新造型（名字仍是刚保存的）时才自动选中这条
        if (wardrobeReadForm().name === payload.name) { wardrobeState.selectedId = savedId; }
      }
      renderWardrobeSelect();
      wardrobeSyncAiButton();
      setWardrobeStatus("", false);
      return res;
    }).catch(function (error) {
      setWardrobeStatus("保存失败：" + (error && error.message ? error.message : error), true);
      return null;
    });
  }

  // 2026-12-31：保存 Bot 私人造型 → bot_appearance_save（写该 Bot 自己那一行的五要素 + 参考图；
  // keep_dynamic=false ⇒ 同时同步「随剧情变化」快照行 → 弹窗里看到的、随剧情变化拿到的都是新值）。
  function wardrobeSaveBot(memberId, payload) {
    var body = {
      gender: payload.gender, age: payload.age, body: payload.body,
      hair: payload.hair, clothing: payload.clothing,
      ref_images: payload.ref_images || []
    };
    return enqueueAction("bot_appearance_save", {
      member_id: memberId,
      appearance_json: JSON.stringify(body),
      keep_dynamic: false
    }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "保存失败"); }
      var bot = wardrobeFindBot(memberId);
      if (bot) {
        var dyn = res.dynamic_appearance || res.appearance || {};
        ["gender", "age", "body", "hair", "clothing"].forEach(function (f) {
          bot[f] = String(dyn[f] != null ? dyn[f] : (payload[f] || "")).trim();
        });
        if (Array.isArray(res.dynamic_ref_images)) { bot.ref_images = res.dynamic_ref_images; }
        else if (Array.isArray(res.ref_images)) { bot.ref_images = res.ref_images; }
      }
      var label = bot ? String(bot.label || bot.default_name || memberId) : memberId;
      if (String(wardrobeState.selectedId || "") === WARDROBE_BOT_PREFIX + memberId) {
        if (res.dynamic_history !== undefined) { wardrobeState.history = res.dynamic_history || {}; }
        updateWardrobeHistoryButtons();
      }
      setWardrobeStatus("", false);
      return { ok: true, outfit: { name: label } };
    }).catch(function (error) {
      setWardrobeStatus("保存失败：" + (error && error.message ? error.message : error), true);
      return null;
    });
  }

  function scheduleWardrobeSave() {
    // 2026-12-29 后门：AI 添加/修改在途期间暂停自动保存（写盘/热重载会打断在途 LLM 请求）；
    // 期间用户若改过表单先记下，等 AI 结束（失败路径）再补存。
    if (wardrobeState.aiBusy) { wardrobeState.aiSaveDeferred = true; return; }
    wardrobeCancelPendingSave();
    wardrobeState.saveTimer = setTimeout(function () {
      wardrobeState.saveTimer = null;
      wardrobeSave();
    }, 500);
  }

  function wardrobeDoDelete(outfitId) {
    if (wardrobeIsBotId(outfitId) || wardrobeState.aiBusy) { return; }
    enqueueAction("wardrobe_delete", { outfit_id: outfitId }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "删除失败"); }
      wardrobeCancelPendingSave();
      wardrobeState.outfits = Array.isArray(res.outfits) ? res.outfits : [];
      wardrobeState.selectedId = "";
      wardrobeFillForm({});
      wardrobeSetRefImages([]);
      wardrobeApplyDefaultIdentity();
      var descEl = $("wardrobe-ai-desc");
      if (descEl) { descEl.value = ""; }
      wardrobeClearReverseZone("all");
      renderWardrobeSelect();
      wardrobeSyncAiButton();
      setWardrobeStatus("已删除", false);
    }).catch(function (error) {
      setWardrobeStatus("删除失败：" + (error && error.message ? error.message : error), true);
    });
  }

  function wardrobeDeleteSelected() {
    var id = wardrobeState.selectedId;
    if (!id || wardrobeState.aiBusy) { return; }
    if (wardrobeIsBotId(id)) {
      setWardrobeStatus("Bot 私人造型不能删除（它的肉身是 Bot 自己那一行造型，只能改内容）", true);
      return;
    }
    var outfit = wardrobeFindOutfit(id) || {};
    var name = String(outfit.name || "");
    var doDelete = function () { wardrobeDoDelete(id); };
    if (typeof askConfirm === "function") {
      askConfirm(
        "删除造型",
        "确定删除造型「" + name + "」吗？删掉后不能恢复；已经在用它的角色造型不受影响。",
        doDelete, "", "确认删除"
      );
    } else {
      doDelete();
    }
  }

  // 2026-12-29：按钮文案直接点明渠道与对象——选中已有造型=「AI 修改造型」，未选中=「AI 添加造型」
  function wardrobeAiLabel() {
    return wardrobeState.selectedId ? "AI 修改造型" : "AI 添加造型";
  }

  // 2026-12-29：衣橱尺度单选当前值（SFW / NSFW），缺省 SFW；控制台衣橱专用，与聊天室 18禁总阀严格分流
  function wardrobeAiStyleValue() {
    var checked = document.querySelector('#settings-wardrobe input[name="wardrobe-ai-style"]:checked');
    return checked ? String(checked.value || "sfw") : "sfw";
  }

  function wardrobeSyncAiButton() {
    var btn = $("wardrobe-ai-btn");
    var descEl = $("wardrobe-ai-desc");
    // 2027-01-02 W-01：AI 在途期间锁住会改变目标造型的控件，避免结果写错对象
    var aiBusyNow = !!wardrobeState.aiBusy;
    var selectEl = $("wardrobe-select");
    if (selectEl) { selectEl.disabled = aiBusyNow; }
    var addBtnEl = $("wardrobe-add");
    if (addBtnEl) { addBtnEl.disabled = aiBusyNow; }
    var delBtnEl = $("wardrobe-delete");
    if (delBtnEl) { delBtnEl.disabled = aiBusyNow || !wardrobeState.selectedId || wardrobeIsBotId(wardrobeState.selectedId); }
    var copyBtnEl = $("wardrobe-copy");
    if (copyBtnEl) { copyBtnEl.disabled = aiBusyNow || !wardrobeState.selectedId || !!wardrobeState.copyBusy; }
    if (!btn) { return; }
    // 2026-12-29：尺度选 NSFW 时 AI 按钮变粉红（#DB5E86），选 SFW 恢复主题绿
    btn.classList.toggle("is-nsfw", wardrobeAiStyleValue() === "nsfw");
    if (aiBusyNow) { btn.disabled = true; return; }
    btn.textContent = wardrobeAiLabel();
    // 2026-12-30 逆向区：可用 =（描述有字 或 选了合法图片）且 预设名字不重名 且 图片没在上传
    var hasDesc = !!(descEl && String(descEl.value || "").trim());
    var hasImage = !!(wardrobeState.imageDataUri && wardrobeState.imageName);
    btn.disabled = (!hasDesc && !hasImage) || !!wardrobeState.nameDup || !!wardrobeState.imageUploading;
  }

  // AI 推荐（按钮显示「AI 修改 / AI 添加」）：选中了已有造型 = 修改老内容；没选中 = 添加新内容
  // 2026-12-30 逆向区：描述框与图片可单独用也可同时用（两边冲突不拦截）；图片先分片上传再随任务带给后端；
  // 预设造型名字有则严格照搬、无则自由发挥（修改模式没填保持原名、添加模式由模型起名）
  function wardrobeAiRecommend() {
    var descEl = $("wardrobe-ai-desc");
    var btn = $("wardrobe-ai-btn");
    var description = descEl ? String(descEl.value || "").trim() : "";
    var hasImage = !!(wardrobeState.imageDataUri && wardrobeState.imageName);
    if ((!description && !hasImage) || wardrobeState.aiBusy) { return; }
    if (wardrobeState.nameDup) {
      setWardrobeStatus("造型名字和现有造型重复，请换一个名字", true);
      return;
    }
    // 2027-01-02 W-01：发起时锁定目标造型，AI 返回后只写回这个目标，避免覆盖等待期间切换到的造型
    var launchTargetId = String(wardrobeState.selectedId || "");
    var targetBotId = wardrobeIsBotId(launchTargetId) ? launchTargetId.slice(WARDROBE_BOT_PREFIX.length) : "";
    var editing = !!launchTargetId;
    var aiLabel = wardrobeAiLabel();
    wardrobeState.aiBusy = true;
    wardrobeState.aiSaveDeferred = false;
    if (btn) { btn.textContent = editing ? "修改中…" : "添加中…"; }
    wardrobeSyncAiButton();
    setWardrobeStatus(hasImage ? "AI 正在看图分析造型…" : "AI 正在想造型…", false);
    var uploadedId = "";
    // 2027-01-01：targetBotId 提到函数作用域（原来写在第一个 then 里，后续 then 读不到 → ReferenceError「targetBotId is not defined」，
    // 表单已回填却保存失败，一刷新就丢）。选中 Bot 私人造型时这里记它的 member_id，后面回填名字用。
    // 2027-01-02 W-01：targetBotId 改在发起时按 launchTargetId 计算，不再在 .then 里读当前选中。
    // 防抖中的改动先落盘（修改模式后端按库里现有五要素为底，别漏了刚改的）
    var flushed = wardrobeState.saveTimer ? wardrobeSave() : Promise.resolve(null);
    flushed.then(function () {
      if (!hasImage) { return ""; }
      wardrobeState.imageUploading = true;
      wardrobeSyncAiButton();
      setWardrobeStatus("正在上传图片…", false);
      return wardrobeUploadImage().then(function (uid) {
        uploadedId = uid;
        wardrobeState.imageUploading = false;
        wardrobeSyncAiButton();
        setWardrobeStatus("AI 正在看图分析造型…", false);
        return uid;
      }, function (err) {
        wardrobeState.imageUploading = false;
        wardrobeSyncAiButton();
        throw err;
      });
    }).then(function () {
      // 2027-01-02 W-01：目标已锁定在发起时的 launchTargetId；Bot 私人造型走「新造型」口径
      // （不带衣橱 outfit_id），结果回填表单后由 wardrobeSave 写回该 Bot 自己那一行。
      // 2026-12-29：改走后台任务轮询（runLlmJob）——输出额度提到 6144 后思考时间变长，
      // 直连会被宿主 WebUI 单次插件调用 10 秒硬限掐断（同人格许愿池）。
      var jobArgs = {
        description: description,
        outfit_id: targetBotId ? "" : launchTargetId,
        prompt_style: wardrobeAiStyleValue(),
        gender: wardrobeAiIdentityValue("gender"),
        age: wardrobeAiIdentityValue("age"),
        preset_name: wardrobePresetNameValue(),
        person_name: wardrobePresetPersonNameValue()
      };
      if (uploadedId) { jobArgs.image_upload_id = uploadedId; }
      return runLlmJob("wardrobe_recommend", jobArgs);
    }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || (aiLabel + "失败")); }
      // 2027-01-02 W-01：目标被切走（极端异步场景）⇒ 不覆盖任何数据，也不触发自动保存
      if (String(wardrobeState.selectedId || "") !== launchTargetId) {
        setWardrobeStatus("已切换造型，本次 AI 结果未保存；请切回目标后再重试", true);
        return null;
      }
      // 回填操作区（名字：预设名字有值=严格照搬；没值修改模式=原名、新增模式=新名字已本地去重）
      wardrobeState.aiSaveDeferred = false;
      // 2027-01-01：人物名字——AI 没给出（空）时保留输入框现值，不给用户填的值悄悄抹掉
      var prevPerson = String(($("wardrobe-person-name") || {}).value || "");
      wardrobeFillForm({
        name: res.name, gender: res.gender, age: res.age,
        body: res.body, hair: res.hair, clothing: res.clothing,
        person_name: String(res.person_name || prevPerson || "")
      });
      // 2026-12-31：Bot 私人造型的名字只读（回填后还原成 Bot 名字，不采用模型起的新名字）
      if (targetBotId) {
        var botNameEl = $("wardrobe-name");
        var botNow = wardrobeFindBot(targetBotId);
        if (botNameEl && botNow) { botNameEl.value = String(botNow.label || botNow.default_name || targetBotId); }
      }
      // 成功后自动清空已选图片（失败保留，方便直接重试）
      wardrobeClearReverseZone("image");
      setWardrobeStatus("", false);
      // 填完即走自动保存：造型名字有值 → 落盘（新增为新造型 / 写回当前造型）
      return wardrobeSave();
    }).then(function (saved) {
      // 2026-12-29：成功后给明确反馈（绿色 ✓ + 造型名），不用盯文本框也知道成了
      if (!saved) { return; }
      var savedName = String((saved.outfit && saved.outfit.name) || wardrobeReadForm().name || "");
      setWardrobeStatus((editing ? "已修改造型「" : "已添加造型「") + savedName + "」", "ok");
    }).catch(function (error) {
      wardrobeState.imageUploading = false;
      setWardrobeStatus(aiLabel + "失败：" + (error && error.message ? error.message : error), true);
    }).then(function () {
      wardrobeState.aiBusy = false;
      wardrobeSyncAiButton();
      // 2026-12-29 后门：AI 期间被拦下的自动保存（失败路径用户又改过表单）此时补存
      if (wardrobeState.aiSaveDeferred) {
        wardrobeState.aiSaveDeferred = false;
        scheduleWardrobeSave();
      }
    });
  }

  (function bindWardrobeTab() {
    var select = $("wardrobe-select");
    if (!select) { return; }
    select.onchange = function () { wardrobeSelectOutfit(select.value); };
    var historyPrevBtn = $("wardrobe-history-prev");
    if (historyPrevBtn) { historyPrevBtn.onclick = function () { wardrobeHistoryStep("prev"); }; }
    var historyNextBtn = $("wardrobe-history-next");
    if (historyNextBtn) { historyNextBtn.onclick = function () { wardrobeHistoryStep("next"); }; }
    var addBtn = $("wardrobe-add");
    if (addBtn) { addBtn.onclick = wardrobeAddNew; }
    var copyBtn = $("wardrobe-copy");
    if (copyBtn) { copyBtn.onclick = wardrobeCopySelected; }
    var copyPromptBtn = $("wardrobe-copy-prompt");
    if (copyPromptBtn) { copyPromptBtn.onclick = wardrobeCopyPrompt; }
    var delBtn = $("wardrobe-delete");
    if (delBtn) { delBtn.onclick = wardrobeDeleteSelected; }
    ["name", "person-name", "body", "hair", "clothing"].forEach(function (field) {
      var el = $("wardrobe-" + field);
      if (el) {
        el.oninput = function () {
          if (field === "body" || field === "hair" || field === "clothing") { autoGrowFormTextarea(el); }
          scheduleWardrobeSave();
        };
      }
    });
    ["gender", "age"].forEach(function (field) {
      var el = $("wardrobe-" + field);
      if (el) {
        el.onchange = function () {
          scheduleWardrobeSave();
          wardrobeSyncIdentity("wardrobe-" + field, "wardrobe-ai-" + field);
        };
      }
      // 2026-12-29：AI 行下拉改值 = 改表单同一项（触发自动保存），两边始终一致
      var aiEl = $("wardrobe-ai-" + field);
      if (aiEl) {
        aiEl.onchange = function () {
          wardrobeSyncIdentity("wardrobe-ai-" + field, "wardrobe-" + field);
          scheduleWardrobeSave();
        };
      }
    });
    var descEl = $("wardrobe-ai-desc");
    if (descEl) { descEl.oninput = function () { wardrobeSyncAiButton(); }; }
    // 2026-12-30 逆向区：选图片（一次一张）+ 预设造型名字（鼠标离开时校验重名）
    var imgEl = $("wardrobe-ai-image");
    if (imgEl) { imgEl.onchange = wardrobeOnImagePicked; }
    var presetEl = $("wardrobe-ai-name");
    if (presetEl) {
      presetEl.onblur = function () { wardrobeValidatePresetName(); };
      presetEl.oninput = function () {
        // 清空输入框立即恢复（不必等失焦）；改了别的字仍以离开那一刻校验为准
        if (wardrobeState.nameDup && !wardrobePresetNameValue()) { wardrobeSetPresetDup(false, true); return; }
        wardrobeSyncAiButton();
      };
    }
    var aiBtn = $("wardrobe-ai-btn");
    if (aiBtn) { aiBtn.onclick = wardrobeAiRecommend; }
    // 2026-12-29：衣橱尺度单选切换时同步 AI 按钮颜色（NSFW 粉红 / SFW 主题绿）
    Array.prototype.forEach.call(document.querySelectorAll('#settings-wardrobe input[name="wardrobe-ai-style"]'), function (radio) {
      radio.onchange = function () { wardrobeSyncAiButton(); };
    });
    // 随机按钮：沿用人物造型窗口同一个接口（按当前性别 + 衣橱尺度单选分流，不再受聊天室 18禁总阀影响），填完走自动保存
    Array.prototype.forEach.call(document.querySelectorAll("#settings-wardrobe .wardrobe-random-btn"), function (btn) {
      btn.onclick = function () {
        var field = btn.getAttribute("data-wardrobe-random") || "";
        var el = $("wardrobe-" + field);
        if (!el || btn.disabled) { return; }
        btn.disabled = true;
        var genderEl = $("wardrobe-gender");
        var style = wardrobeAiStyleValue();
        enqueueQuery("bot_appearance_random", {
          field: field,
          gender: genderEl ? genderEl.value : "",
          prompt_style: style
        }).then(function (res) {
          if (!res || !res.ok) { throw new Error((res && res.error) || "随机失败"); }
          el.value = String(res.value || "");
          autoGrowFormTextarea(el);   // 2027-01-02：随机回填不走 input 事件，手动补算自适应高度
          scheduleWardrobeSave();
        }).catch(function (error) {
          setWardrobeStatus("随机失败：" + (error && error.message ? error.message : error), true);
        }).then(function () {
          btn.disabled = false;
        });
      };
    });
    // 2026-12-30 图生图：衣橱参考图区（添加图片 / 点空标签选图 / 粘贴 / 删除）
    var refAddBtn = $("wardrobe-ref-add");
    if (refAddBtn) { refAddBtn.onclick = wardrobeAddRefImage; }
    var refFileEl = $("wardrobe-ref-file");
    if (refFileEl) {
      refFileEl.onchange = function () {
        var idx = wardrobeRefPickingIndex;
        wardrobeRefPickingIndex = -1;
        var file = refFileEl.files && refFileEl.files[0];
        refFileEl.value = "";
        if (file && idx >= 0) { wardrobeUploadRefFile(idx, file); }
      };
    }
    var refHost = $("settings-wardrobe");
    if (refHost) { refHost.addEventListener("paste", wardrobeOnRefPaste); }
    renderWardrobeSelect();
    wardrobeSyncAiButton();
  }());

  /* ── 人格标签页（2026-12-29）：人格库（需求文档《人格功能说明》§4） ──────
     - 只做配置：管理区（选已有人格 / 添加人格 / 删除人格）+ 操作区（许愿池 + 七要素）；
     - 自动保存：没有保存按钮；「当前人设」（名字）有值才保存，没值只是页面草稿；
     - 重名不保存、不覆盖旧人格（后端返回 duplicate_name，这里提示）；
     - 与每只 Bot 的当前人格不联动：套用只是复制七要素。 */
  var PERSONALITY_FORM_FIELDS = [
    ["name", "name"],
    ["nickname", "nickname"],
    ["persona", "persona"],
    ["behavior", "behavior_style"],
    ["reply", "reply_style"],
    ["group", "group_chat_prompt"],
    ["private", "private_chat_prompt"]
  ];
  var personalityState = {
    loaded: false, loading: false,
    presets: [], selectedId: "",
    saveTimer: null, aiBusy: false, aiSaveDeferred: false, copyBusy: false,
    lastRandomText: "",
    detailToken: 0, detailLoading: false
  };

  // 2026-12-29：人格许愿池「随机区」词表由 build_webui.py 从
  // chatroom/prompts/personality/templates/personality_random.toml 注入（按 风格 SFW/NSFW × 性别 × 年龄 分区）；
  // 改词表后运行 py webui/build_webui.py 重建 index.html 即生效（运行时纯前端，不调后端）。
  var PERSONALITY_RANDOM_PHRASES = /*__PERSONALITY_RANDOM_PHRASES__*/{};

  // 2026-12-29：kind 支持 "ok"（绿色 ✓）/ true（红色 ✗）/ false（普通灰字）；非空提示带轻弹入动画
  function setPersonalityStatus(text, kind) {
    var status = $("personality-status");
    if (!status) { return; }
    var t = String(text || "");
    status.textContent = t ? ((kind === "ok" ? "✓ " : (kind === true ? "✗ " : "")) + t) : "";
    status.classList.toggle("is-error", kind === true);
    status.classList.toggle("is-ok", kind === "ok");
    if (t) {
      status.classList.remove("is-pop");
      void status.offsetWidth;
      status.classList.add("is-pop");
    }
  }

  function personalityReadForm() {
    var payload = {};
    PERSONALITY_FORM_FIELDS.forEach(function (pair) {
      var el = $("personality-" + pair[0]);
      payload[pair[1]] = el ? String(el.value || "").trim() : "";
    });
    return payload;
  }

  // 2026-12-29：五要素（除当前人设 / 机器人昵称）字数计数，显示在各自标题后的括号里。
  // 纯前端代码统计（字符数含标点与换行），不交给 LLM。
  var PERSONALITY_COUNT_FIELDS = ["persona", "behavior", "reply", "group", "private"];

  function personalitySyncCounts() {
    PERSONALITY_COUNT_FIELDS.forEach(function (field) {
      var el = $("personality-" + field);
      var out = $("personality-count-" + field);
      if (out) { out.textContent = "（" + (el ? String(el.value || "").length : 0) + "）"; }
    });
  }

  // 只改 DOM 值、不触发 input 事件（不会反过来触发自动保存）
  function personalityFillForm(data) {
    var d = data || {};
    PERSONALITY_FORM_FIELDS.forEach(function (pair) {
      var el = $("personality-" + pair[0]);
      if (el) {
        el.value = String(d[pair[1]] || "");
        if (el.tagName === "TEXTAREA") { autoGrowFormTextarea(el, true); }
      }
    });
    personalitySyncCounts();
  }

  // 2027-01-02 P-02：按需读取人格详情期间锁住表单，避免用户输入被返回内容覆盖
  function personalitySetFormDisabled(disabled) {
    var flag = !!disabled;
    PERSONALITY_FORM_FIELDS.forEach(function (pair) {
      var el = $("personality-" + pair[0]);
      if (el) { el.disabled = flag; }
    });
  }

  function personalityFindPreset(presetId) {
    var id = String(presetId || "");
    for (var i = 0; i < personalityState.presets.length; i += 1) {
      if (String(personalityState.presets[i].preset_id || "") === id) { return personalityState.presets[i]; }
    }
    return null;
  }

  function renderPersonalitySelect() {
    var select = $("personality-select");
    if (!select) { return; }
    select.innerHTML = "";
    var ph = document.createElement("option");
    ph.value = "";
    ph.textContent = "请选择已有人格";
    select.appendChild(ph);
    personalityState.presets.forEach(function (preset) {
      var opt = document.createElement("option");
      opt.value = String(preset.preset_id || "");
      opt.textContent = String(preset.name || "");
      select.appendChild(opt);
    });
    select.value = personalityState.selectedId || "";
    if (select.value !== (personalityState.selectedId || "")) {
      select.value = "";
      personalityState.selectedId = "";
    }
    var delBtn = $("personality-delete");
    if (delBtn) { delBtn.disabled = !!personalityState.aiBusy || !personalityState.selectedId; }
    personalitySyncCopyButtons();
  }

  // 2027-01-02：两个复制按钮的禁用态与衣橱一致（无选中 / 详情读取中 / AI 在途禁用）
  function personalitySyncCopyButtons() {
    var locked = !!personalityState.aiBusy || !!personalityState.detailLoading;
    var copyBtn = $("personality-copy");
    if (copyBtn) { copyBtn.disabled = locked || !!personalityState.copyBusy || !personalityState.selectedId; }
    var copyPromptBtn = $("personality-copy-prompt");
    if (copyPromptBtn) { copyPromptBtn.disabled = !!personalityState.detailLoading || !personalityState.selectedId; }
  }

  function personalityCancelPendingSave() {
    if (personalityState.saveTimer) {
      clearTimeout(personalityState.saveTimer);
      personalityState.saveTimer = null;
    }
  }

  // 切换 / 添加 / AI 推荐前：把防抖中还没落盘的改动立刻存掉（别丢），再继续
  function personalityFlushPendingSave() {
    if (!personalityState.saveTimer) { return; }
    clearTimeout(personalityState.saveTimer);
    personalityState.saveTimer = null;
    personalitySave();
  }

  // 读取人格库列表；返回 Promise<boolean>（供首次进入失败时允许下次重试）
  function personalityLoad() {
    if (personalityState.loading) { return Promise.resolve(true); }
    personalityState.loading = true;
    setPersonalityStatus("读取中…", false);
    return enqueueQuery("personality_list").then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取人格库失败"); }
      personalityState.presets = Array.isArray(res.presets) ? res.presets : [];
      personalityState.loaded = true;
      personalityFillForm({});
      renderPersonalitySelect();
      personalitySyncAiButton();
      setPersonalityStatus("", false);
      return true;
    }).catch(function (error) {
      setPersonalityStatus("读取人格库失败：" + (error && error.message ? error.message : error), true);
      return false;
    }).then(function (ok) {
      personalityState.loading = false;
      return ok;
    });
  }

  // 管理区下拉框切换：选中已有人格 → 按需取详情回填操作区；选占位项 → 操作区清空
  function personalitySelectPreset(presetId) {
    if (personalityState.aiBusy) { renderPersonalitySelect(); return; }
    personalityFlushPendingSave();
    var id = String(presetId || "");
    var preset = personalityFindPreset(id);
    var descEl = $("personality-ai-desc");
    if (descEl) { descEl.value = ""; }   // 描述框是草稿：切换人格即清空
    if (!preset) {
      personalityState.selectedId = "";
      personalityState.detailToken = (personalityState.detailToken || 0) + 1;
      personalityState.detailLoading = false;
      personalitySetFormDisabled(false);
      personalityFillForm({});
      setPersonalityStatus("", false);
      renderPersonalitySelect();
      personalitySyncAiButton();
      return;
    }
    personalityState.selectedId = id;
    personalityState.detailToken = (personalityState.detailToken || 0) + 1;
    var token = personalityState.detailToken;
    personalityState.detailLoading = true;
    personalitySetFormDisabled(true);
    setPersonalityStatus("读取人格中…", false);
    renderPersonalitySelect();
    personalitySyncAiButton();
    // ★ N-02（2026-12-31）：列表接口只回元信息，七要素全文按需读取
    enqueueQuery("personality_detail", { preset_id: id }).then(function (res) {
      if (personalityState.detailToken !== token) { return; }
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取人格失败"); }
      personalityFillForm(res.preset || {});
      setPersonalityStatus("", false);
    }).catch(function (error) {
      if (personalityState.detailToken !== token) { return; }
      setPersonalityStatus("读取人格失败：" + (error && error.message ? error.message : error), true);
    }).then(function () {
      if (personalityState.detailToken !== token) { return; }
      personalityState.detailLoading = false;
      personalitySetFormDisabled(false);
      personalitySyncAiButton();
    });
  }

  // 「添加人格」：清空操作区腾出位置（等同取消选中 + 清空七项 + 清空描述草稿）
  function personalityAddNew() {
    if (personalityState.aiBusy) { return; }
    personalityFlushPendingSave();
    personalityState.selectedId = "";
    personalityState.detailToken = (personalityState.detailToken || 0) + 1;
    personalityState.detailLoading = false;
    personalitySetFormDisabled(false);
    personalityFillForm({});
    var descEl = $("personality-ai-desc");
    if (descEl) { descEl.value = ""; }
    setPersonalityStatus("", false);
    renderPersonalitySelect();
    personalitySyncAiButton();
    var nameEl = $("personality-name");
    if (nameEl) { nameEl.focus(); }
  }

  // 保存：当前人设（名字）为空 ⇒ 不保存（只是页面草稿）；有值 ⇒ 新增（selectedId 为空）或改写
  function personalitySave() {
    personalityCancelPendingSave();
    var payload = personalityReadForm();
    if (!payload.name) {
      setPersonalityStatus("起个名字才会自动保存", false);
      return Promise.resolve(null);
    }
    var targetId = personalityState.selectedId || "";
    return enqueueAction("personality_save", {
      preset_id: targetId,
      preset_json: JSON.stringify(payload)
    }).then(function (res) {
      if (!res || !res.ok) {
        var err = new Error((res && res.error) || "保存失败");
        err.code = res && res.code;
        throw err;
      }
      personalityState.presets = Array.isArray(res.presets) ? res.presets : personalityState.presets;
      var saved = res.preset || {};
      var savedId = String(saved.preset_id || targetId);
      if (!targetId && !personalityState.selectedId) {
        // 新增成功：只有用户没另起新人格（名字仍是刚保存的）时才自动选中这条
        if (personalityReadForm().name === payload.name) { personalityState.selectedId = savedId; }
      }
      renderPersonalitySelect();
      personalitySyncAiButton();
      setPersonalityStatus("", false);
      return res;
    }).catch(function (error) {
      setPersonalityStatus("保存失败：" + (error && error.message ? error.message : error), true);
      return null;
    });
  }

  function schedulePersonalitySave() {
    // 2026-12-29 后门：AI 添加/修改在途期间暂停自动保存（写盘/热重载会打断在途 LLM 请求）；
    // 期间用户若改过表单先记下，等 AI 结束（失败路径）再补存。
    if (personalityState.aiBusy) { personalityState.aiSaveDeferred = true; return; }
    // ★ N-02：按需读取详情的在途期间别把旧表单内容存到新选中的预设上
    if (personalityState.detailLoading) { return; }
    personalityCancelPendingSave();
    personalityState.saveTimer = setTimeout(function () {
      personalityState.saveTimer = null;
      personalitySave();
    }, 500);
  }

  // 2027-01-02：复制人格 —— 逻辑同衣橱「复制造型」：以当前选中人格为底新建一条，
  // 新名字 = 原名字 + "_" + 秒级时间戳；七要素原样复制，基于当前表单（含未落盘编辑）。
  function personalityCopySelected() {
    if (personalityState.copyBusy || personalityState.aiBusy || personalityState.detailLoading) { return Promise.resolve(null); }
    personalityFlushPendingSave();
    var srcId = personalityState.selectedId || "";
    if (!srcId) {
      setPersonalityStatus("先选一个要复制的人格", true);
      return Promise.resolve(null);
    }
    var src = personalityFindPreset(srcId);
    if (!src) {
      setPersonalityStatus("当前选中的人格已经找不到了", true);
      return Promise.resolve(null);
    }
    var baseName = String(src.name || "").trim();
    if (!baseName) {
      setPersonalityStatus("这个人格还没有名字，先起个名字再复制", true);
      return Promise.resolve(null);
    }
    var newName = baseName + "_" + String(Math.floor(Date.now() / 1000));
    var payload = personalityReadForm();
    payload.name = newName;
    personalityState.copyBusy = true;
    setPersonalityStatus("正在复制人格…", false);
    personalitySyncCopyButtons();
    return enqueueAction("personality_save", {
      preset_id: "", preset_json: JSON.stringify(payload)
    }).then(function (res) {
      if (!res || !res.ok) {
        var err = new Error((res && res.error) || "复制失败");
        err.code = res && res.code;
        throw err;
      }
      personalityState.presets = Array.isArray(res.presets) ? res.presets : personalityState.presets;
      var saved = res.preset || {};
      var newId = String(saved.preset_id || "");
      if (newId) { personalityState.selectedId = newId; }
      renderPersonalitySelect();
      personalitySyncAiButton();
      setPersonalityStatus("已复制为「" + newName + "」", "ok");
      return res;
    }).catch(function (error) {
      setPersonalityStatus("复制失败：" + (error && error.message ? error.message : error), true);
      return null;
    }).then(function (res) {
      personalityState.copyBusy = false;
      personalitySyncCopyButtons();
      return res;
    });
  }

  // 2027-01-02：复制人格提示词 —— 逻辑同衣橱「复制造型提示词」：把机器人昵称 + 五项人格文本
  // 整理成纯文本塞进剪贴板，方便贴给外部网页 AI 咨询人格建议（不含人格名字 / 当前人设）。
  function personalityCopyPrompt() {
    if (!personalityState.selectedId) { setPersonalityStatus("先选一个要复制提示词的人格", true); return; }
    var lines = [];
    function pushLine(label, value) {
      var v = String(value == null ? "" : value).trim();
      if (v) { lines.push(label + "：" + v); }
    }
    pushLine("机器人昵称", ($("personality-nickname") || {}).value);
    pushLine("人格设定", ($("personality-persona") || {}).value);
    pushLine("行为风格", ($("personality-behavior") || {}).value);
    pushLine("表达风格", ($("personality-reply") || {}).value);
    pushLine("群聊提示词", ($("personality-group") || {}).value);
    pushLine("私聊提示词", ($("personality-private") || {}).value);
    var text = lines.join("\n");
    if (!text) { setPersonalityStatus("这个人格还没有可复制的内容", true); return; }
    var btn = $("personality-copy-prompt");
    var copied = false;
    try {
      // iframe 沙箱禁了 clipboard API ⇒ 沿用离屏 textarea + execCommand("copy") 通路
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.left = "-9999px";
      document.body.appendChild(area);
      area.focus();
      area.select();
      copied = document.execCommand("copy");
      document.body.removeChild(area);
    } catch (error) { copied = false; }
    if (copied) {
      setPersonalityStatus("人格提示词已复制到剪贴板", "ok");
      if (btn) {
        btn.textContent = "已复制";
        setTimeout(function () { btn.textContent = "复制人格提示词"; }, 1500);
      }
    } else {
      setPersonalityStatus("复制失败，请检查浏览器剪贴板权限", true);
    }
  }

  function personalityDoDelete(presetId) {
    if (personalityState.aiBusy) { return; }
    enqueueAction("personality_delete", { preset_id: presetId }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "删除失败"); }
      personalityCancelPendingSave();
      personalityState.presets = Array.isArray(res.presets) ? res.presets : [];
      personalityState.selectedId = "";
      personalityState.detailLoading = false;
      personalityState.detailToken = (personalityState.detailToken || 0) + 1;
      personalitySetFormDisabled(false);
      personalityFillForm({});
      var descEl = $("personality-ai-desc");
      if (descEl) { descEl.value = ""; }
      renderPersonalitySelect();
      personalitySyncAiButton();
      setPersonalityStatus("已删除", false);
    }).catch(function (error) {
      setPersonalityStatus("删除失败：" + (error && error.message ? error.message : error), true);
    });
  }

  function personalityDeleteSelected() {
    var id = personalityState.selectedId;
    if (!id || personalityState.aiBusy) { return; }
    var preset = personalityFindPreset(id) || {};
    var name = String(preset.name || "");
    var doDelete = function () { personalityDoDelete(id); };
    if (typeof askConfirm === "function") {
      askConfirm(
        "删除人格",
        "确定删除人格「" + name + "」吗？删掉后不能恢复；已经套用它的 Bot 不受影响。",
        doDelete, "", "确认删除"
      );
    } else {
      doDelete();
    }
  }

  // 2026-12-29：按钮文案直接点明渠道与对象——选中已有人格=「AI 修改人格」，未选中=「AI 添加人格」
  function personalityAiLabel() {
    return personalityState.selectedId ? "AI 修改人格" : "AI 添加人格";
  }

  function personalitySyncAiButton() {
    var btn = $("personality-ai-btn");
    var descEl = $("personality-ai-desc");
    var randomBtn = $("personality-random-btn");
    var aiBusyNow = !!personalityState.aiBusy;
    // 2027-01-02 P-01：AI 在途期间锁住会改变目标人格的控件，避免结果写错对象
    var selEl = $("personality-select");
    if (selEl) { selEl.disabled = aiBusyNow; }
    var addBtnEl = $("personality-add");
    if (addBtnEl) { addBtnEl.disabled = aiBusyNow; }
    var delBtnEl = $("personality-delete");
    if (delBtnEl) { delBtnEl.disabled = aiBusyNow || !personalityState.selectedId; }
    personalitySyncCopyButtons();
    // 2026-12-29：随机按钮与 AI 在途互斥（生成期间不让描述被换掉）
    // 2027-01-02 P-02：读取人格详情期间同样禁用随机 / AI 按钮
    if (randomBtn) { randomBtn.disabled = aiBusyNow || !!personalityState.detailLoading; }
    if (!btn) { return; }
    // 2026-12-29：尺度选 NSFW 时 AI 按钮变粉红（#DB5E86），选 SFW 恢复主题绿
    btn.classList.toggle("is-nsfw", personalityRandomStyleValue() === "nsfw");
    if (aiBusyNow || personalityState.detailLoading) { btn.disabled = true; return; }
    btn.textContent = personalityAiLabel();
    btn.disabled = !(descEl && String(descEl.value || "").trim());
  }

  // 2026-12-29：随机区尺度单选框当前值（SFW / NSFW），缺省 SFW
  function personalityRandomStyleValue() {
    var checked = document.querySelector('#personality-random-zone input[name="personality-random-style"]:checked');
    return checked ? String(checked.value || "sfw") : "sfw";
  }

  // 2026-12-29：随机区取池：按 风格(SFW/NSFW) / 性别 / 年龄 筛选词表（不选=不限，跨全部；选一项=只取该分区）
  function personalityRandomPool(style, gender, age) {
    var cfg = (PERSONALITY_RANDOM_PHRASES || {})[style] || {};
    var genders = (gender && cfg[gender]) ? [gender] : Object.keys(cfg);
    var pool = [];
    genders.forEach(function (g) {
      var byAge = cfg[g] || {};
      var ages = age ? [age] : Object.keys(byAge);
      ages.forEach(function (a) {
        var list = byAge[a];
        if (!Array.isArray(list)) { return; }
        list.forEach(function (item) {
          var s = String(item || "").trim();
          if (s) { pool.push(s); }
        });
      });
    });
    return pool;
  }

  // 2026-12-29：该风格下是否一条词都没有（NSFW 留空时给更贴切的失败提示）
  function personalityRandomStyleEmpty(style) {
    var cfg = (PERSONALITY_RANDOM_PHRASES || {})[style] || {};
    return Object.keys(cfg).every(function (g) {
      var byAge = cfg[g] || {};
      return Object.keys(byAge).every(function (a) {
        var list = byAge[a];
        return !Array.isArray(list) || !list.some(function (item) { return String(item || "").trim(); });
      });
    });
  }

  // 2026-12-29：许愿池「随机」按钮（纯前端）：按随机区选中的风格 / 性别 / 年龄抽一句填进描述框，效果等同用户手写；
  // 不调后端 / 不调 LLM / 不落库；只填描述框并刷新按钮可用态，之后由用户决定改不改、点不点 AI。
  function personalityRandomDesc() {
    var descEl = $("personality-ai-desc");
    if (!descEl || personalityState.aiBusy) { return; }
    var style = personalityRandomStyleValue();
    var genderEl = $("personality-random-gender");
    var ageEl = $("personality-random-age");
    var gender = genderEl ? String(genderEl.value || "") : "";
    var age = ageEl ? String(ageEl.value || "") : "";
    var pool = personalityRandomPool(style, gender, age);
    if (!pool.length) {
      if (personalityRandomStyleEmpty(style)) {
        setPersonalityStatus(style === "nsfw" ? "随机失败：NSFW 词表还是空的，等你来写" : "随机失败：词表还是空的", true);
      } else {
        setPersonalityStatus("随机失败：该性别 / 年龄还没有词", true);
      }
      return;
    }
    var pick = String(pool[Math.floor(Math.random() * pool.length)] || "").trim();
    if (pool.length > 1 && pick === personalityState.lastRandomText) {
      // 同一分区多于一条时连续两次不抽到同一句
      pick = String(pool[(pool.indexOf(pick) + 1) % pool.length] || "").trim();
    }
    personalityState.lastRandomText = pick;
    descEl.value = pick;
    personalitySyncAiButton();
    setPersonalityStatus("", false);
  }

  // 2026-12-29：随机区性别 / 年龄下拉 → 喂给大模型的描述前缀（如「女，少年，」）；都没选返回空串
  function personalityRandomIdentityPrefix() {
    var genderEl = $("personality-random-gender");
    var ageEl = $("personality-random-age");
    var g = genderEl ? String(genderEl.value || "") : "";
    var a = ageEl ? String(ageEl.value || "") : "";
    var zh = APPEARANCE_IDENTITY_LABELS.zh;
    var parts = [];
    var gi = APPEARANCE_GENDER_VALUES.indexOf(g);
    if (gi >= 0) { parts.push(zh.gender[gi]); }
    var ai = APPEARANCE_AGE_VALUES.indexOf(a);
    if (ai >= 0) { parts.push(zh.age[ai]); }
    return parts.length ? parts.join("，") + "，" : "";
  }

  // 许愿池（按钮显示「AI 修改 / AI 添加」）：选中了已有人格 = 修改老内容（名字不变）；没选中 = 添加新内容
  function personalityAiRecommend() {
    var descEl = $("personality-ai-desc");
    var btn = $("personality-ai-btn");
    var genOutfitEl = $("personality-gen-outfit");
    var description = descEl ? String(descEl.value || "").trim() : "";
    if (!description || personalityState.aiBusy || personalityState.detailLoading) { return; }
    // 2026-12-29：随机区选了性别 / 年龄就在喂给大模型的描述前拼上「女，少年，」前缀（没选不拼）；
    // 2027-01-02 P-04：前缀单独传给后端，由后端先按用户原文校验 2000 字上限后再拼，避免写满被顶超。
    // 描述框保持干净，词表短语本身也不再写性别、年龄。
    var identityPrefix = personalityRandomIdentityPrefix();
    // 2026-12-29：随机区尺度单选决定是否给大模型追加「NSFW 尺度补充」（nsfw 注入 / sfw 维持现状）
    var promptStyle = personalityRandomStyleValue();
    // 2027-01-02 P-01：发起时锁定目标人格，AI 返回后只写回这个目标，避免覆盖等待期间切换到的人格
    var launchTargetId = String(personalityState.selectedId || "");
    var editing = !!launchTargetId;
    var aiLabel = personalityAiLabel();
    var genOutfit = !!(genOutfitEl && genOutfitEl.checked);
    var hint = "";
    var savedName = "";
    // 2027-01-01：机器人昵称提到函数作用域（第二个 then 里读不到第一个 then 的 res 参数，
    // 曾写成 res.nickname 直接 ReferenceError「res is not defined」——与 targetBotId 同款坑）
    var savedNickname = "";
    personalityState.aiBusy = true;
    personalityState.aiSaveDeferred = false;
    if (btn) { btn.textContent = editing ? "修改中…" : "添加中…"; }
    personalitySyncAiButton();
    setPersonalityStatus("AI 正在写人格…", false);
    // 防抖中的改动先落盘（修改模式后端按库里现有七要素为底，别漏了刚改的）
    var flushed = personalityState.saveTimer ? personalitySave() : Promise.resolve(null);
    flushed.then(function () {
      // 2027-01-02 P-01：目标已锁定在发起时的 launchTargetId
      var targetId = launchTargetId;
      // 2026-12-29：走后台任务轮询（runLlmJob）——宿主 WebUI 对单次插件调用硬限 10 秒，
      // 思考型模型写完整七要素经常超过 10 秒，直连会被「插件调用超时」掐断。
      return runLlmJob("personality_recommend", {
        description: description,
        identity_prefix: identityPrefix,
        preset_id: targetId,
        prompt_style: promptStyle
      });
    }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || (aiLabel + "失败")); }
      // 2027-01-02 P-01：目标被切走（极端异步场景）⇒ 不覆盖任何数据，也不触发自动保存
      if (String(personalityState.selectedId || "") !== launchTargetId) {
        setPersonalityStatus("已切换人格，本次 AI 结果未保存；请切回目标后再重试", true);
        return null;
      }
      // 回填操作区（修改模式：名字不变；新增模式：新名字已本地去重）
      personalityState.aiSaveDeferred = false;
      hint = String(res.appearance_hint || "").trim();
      savedNickname = String(res.nickname || "");
      personalityFillForm({
        name: res.name, nickname: res.nickname, persona: res.persona,
        behavior_style: res.behavior_style, reply_style: res.reply_style,
        group_chat_prompt: res.group_chat_prompt, private_chat_prompt: res.private_chat_prompt
      });
      setPersonalityStatus("", false);
      // 填完即走自动保存：当前人设有值 → 落盘（新增为新人格 / 写回当前人格）
      return personalitySave();
    }).then(function (saved) {
      if (!saved) { return null; }
      savedName = String((saved.preset && saved.preset.name) || personalityReadForm().name || "");
      if (!genOutfit) {
        // 2026-12-29：成功后给明确反馈（绿色 ✓ + 人格名），不用盯文本框也知道成了
        setPersonalityStatus((editing ? "已修改人格「" : "已添加人格「") + savedName + "」", "ok");
        return null;
      }
      // 2026-12-29：勾选「生成对应造型」→ 人格保存成功后，用人格 LLM 给出的「简单造型描述」
      // 串行调一次衣橱的 AI 添加造型（业务语义 = 在衣橱页手动点一遍「AI 添加造型」），结果新增存入衣橱。
      // 2027-01-01：人物名字由「机器人昵称」传入（preset 口径严格照搬），人格与造型不会叫两个名字。
      if (!hint) {
        // 部分失败：人格已生成并保存，只是模型没给造型描述 → 保留人格，只提示造型没生成
        setPersonalityStatus("人格已生成，造型没生成出来：模型没给出造型描述", true);
        return null;
      }
      setPersonalityStatus("人格已生成，AI 正在想造型…", false);
      var outfitPersonName = String(savedNickname || personalityReadForm().nickname || "").trim();
      return runLlmJob("wardrobe_recommend", { description: hint, outfit_id: "", prompt_style: personalityRandomStyleValue(), person_name: outfitPersonName }).then(function (outfitRes) {
        if (!outfitRes || !outfitRes.ok) { throw new Error((outfitRes && outfitRes.error) || "模型没返回造型"); }
        return enqueueAction("wardrobe_save", {
          outfit_id: "",
          outfit_json: JSON.stringify({
            name: outfitRes.name, gender: outfitRes.gender, age: outfitRes.age,
            body: outfitRes.body, hair: outfitRes.hair, clothing: outfitRes.clothing,
            person_name: String(outfitRes.person_name || outfitPersonName || "")
          })
        });
      }).then(function (saveRes) {
        if (!saveRes || !saveRes.ok) { throw new Error((saveRes && saveRes.error) || "造型没存进衣橱"); }
        if (Array.isArray(saveRes.outfits)) {
          wardrobeState.outfits = saveRes.outfits;
          renderWardrobeSelect();
          wardrobeSyncAiButton();
        }
        var outfitName = String((saveRes.outfit && saveRes.outfit.name) || "");
        setPersonalityStatus((editing ? "已修改人格「" : "已添加人格「") + savedName + "」" + (outfitName ? "，造型「" + outfitName + "」已存入衣橱" : "，造型已存入衣橱"), "ok");
      }).catch(function (outfitError) {
        // 部分失败：人格已经生成并保存成功，造型失败只提示一句，不丢弃人格
        setPersonalityStatus("人格已生成，造型没生成出来：" + (outfitError && outfitError.message ? outfitError.message : outfitError), true);
      });
    }).catch(function (error) {
      setPersonalityStatus(aiLabel + "失败：" + (error && error.message ? error.message : error), true);
    }).then(function () {
      personalityState.aiBusy = false;
      personalitySyncAiButton();
      // 2026-12-29 后门：AI 期间被拦下的自动保存（失败路径用户又改过表单）此时补存
      if (personalityState.aiSaveDeferred) {
        personalityState.aiSaveDeferred = false;
        schedulePersonalitySave();
      }
    });
  }

  (function bindPersonalityTab() {
    var select = $("personality-select");
    if (!select) { return; }
    select.onchange = function () { personalitySelectPreset(select.value); };
    var addBtn = $("personality-add");
    if (addBtn) { addBtn.onclick = personalityAddNew; }
    var copyBtn = $("personality-copy");
    if (copyBtn) { copyBtn.onclick = personalityCopySelected; }
    var copyPromptBtn = $("personality-copy-prompt");
    if (copyPromptBtn) { copyPromptBtn.onclick = personalityCopyPrompt; }
    var delBtn = $("personality-delete");
    if (delBtn) { delBtn.onclick = personalityDeleteSelected; }
    ["name", "nickname", "persona", "behavior", "reply", "group", "private"].forEach(function (field) {
      var el = $("personality-" + field);
      if (el) {
        el.oninput = function () {
          if (el.tagName === "TEXTAREA") { autoGrowFormTextarea(el); }
          personalitySyncCounts();
          schedulePersonalitySave();
        };
      }
    });
    var descEl = $("personality-ai-desc");
    if (descEl) { descEl.oninput = function () { personalitySyncAiButton(); }; }
    var aiBtn = $("personality-ai-btn");
    if (aiBtn) { aiBtn.onclick = personalityAiRecommend; }
    var randomBtn = $("personality-random-btn");
    if (randomBtn) { randomBtn.onclick = personalityRandomDesc; }
    // 2026-12-29：尺度单选切换时同步 AI 按钮颜色（NSFW 粉红 / SFW 主题绿）
    Array.prototype.forEach.call(document.querySelectorAll('#personality-random-zone input[name="personality-random-style"]'), function (radio) {
      radio.onchange = function () { personalitySyncAiButton(); };
    });
    renderPersonalitySelect();
    personalitySyncAiButton();
    personalitySyncCounts();
  }());

  // 2026-12-24：语音页只首次进入时拉配置（照搬聊天室「节点只建一次、切页只切 hidden」防抖），
  // 避免每次切回来都 root.innerHTML="" 重建 select ⇒ 150ms 轮询重新包装 .wx-select 造成抖动。
  var voiceTabLoaded = false;
  // 2026-12-29：衣橱页同样只在首次进入时拉一次列表（之后增删改都在本地状态里同步）
  var wardrobeTabLoaded = false;
  // 2026-12-29：人格页同样只在首次进入时拉一次人格库列表
  var personalityTabLoaded = false;
  function selectSettingsTab(tab) {
    var all = document.querySelectorAll(".settings-tab[data-setting-tab]");
    var changed = !tab.classList.contains("is-active");
    for (var i = 0; i < all.length; i += 1) {
      all[i].classList.toggle("is-active", all[i] === tab);
    }
    // 2026-12-24：与聊天室角色行换选中行同款音效（tick, .3），仅在真正换行时响
    if (changed && typeof sfx !== "undefined" && sfx && sfx.play) { sfx.play("tick", .3); }
    var tabName = tab.getAttribute("data-setting-tab");
    var isGeneral = tabName === "basic";
    var isVoice = tabName === "voice";
    var isImage = tabName === "image";   // 2026-12-20：图片页（前端骨架）
    var isWardrobe = tabName === "wardrobe";   // 2026-12-29：衣橱页
    var isPersonality = tabName === "personality";   // 2026-12-29：人格页
    $("settings-modules").hidden = !isGeneral;
    $("settings-voice").hidden = !isVoice;
    $("settings-image").hidden = !isImage;
    $("settings-wardrobe").hidden = !isWardrobe;
    $("settings-personality").hidden = !isPersonality;
    $("settings-placeholder").hidden = isGeneral || isVoice || isImage || isWardrobe || isPersonality;
    if (isWardrobe || isPersonality) { autoGrowFormTextareas(true); }
    if (!isGeneral && !isVoice && !isImage && !isWardrobe && !isPersonality) {
      $("settings-placeholder-title").textContent = tab.getAttribute("data-title") || "这里先占位，具体内容还没定。";
      $("settings-placeholder-hint").textContent = tab.getAttribute("data-hint") || "这个标签还没想好放什么。";
    }
    if (isWardrobe) {
      if (!wardrobeTabLoaded) {
        wardrobeTabLoaded = true;
        wardrobeLoad().then(function (ok) { if (!ok) { wardrobeTabLoaded = false; } });
      } else {
        // 2026-12-31：每次回到衣橱页都重读最新造型（五要素 + 参考图），避免沿用首次进入时的旧缓存
        wardrobeRefresh();
      }
    }
    if (isPersonality) {
      if (!personalityTabLoaded) {
        personalityTabLoaded = true;
        personalityLoad().then(function (ok) { if (!ok) { personalityTabLoaded = false; } });
      }
    }
    // 绿块滑动由 installSelectionSlide 的 MutationObserver 异步触发（与角色行同一套 280ms 手感）
    if (isVoice) {
      // 2026-12-25 D-11：首次未成功时切回自动重试（修首次超时后永久空白）；
      // 成功后不重建主表单（避免覆盖正在编辑的内容与 .wx-select 抖动），只静默刷新 Bot 音色分流。
      if (!voiceTabLoaded) {
        voiceTabLoaded = true;
        if (typeof loadVoiceStudio === "function") {
          loadVoiceStudio(function (ok) { if (!ok) { voiceTabLoaded = false; } });
        } else {
          voiceTabLoaded = false;
        }
      }
      if (voiceTabLoaded && typeof loadBotVoiceRoutes === "function") { loadBotVoiceRoutes(); }
    }
    // 2026-12-20：图片页首次进入时拉取模型配置/工作流/生图记录
    if (isImage && typeof window.__imgTabEnsureLoaded === "function") {
      window.__imgTabEnsureLoaded();
    }
  }

  /* ── 图片标签页（2026-12-20）：内置生图的配置/试画入口，接后端 img_* 接口 ── */
  (function bindImageTab() {
    var addBtn = $("img-add-model");
    var listBox = $("img-models");
    if (!addBtn || !listBox) { return; }
    // 模型卡片字段名/顺序/控件类型对齐画图插件（ui_schema.py）：
    //   RunningHub：模型名字|服务来源 / API密钥|代理地址(+走代理) / 工作流文件|出图等待上限（秒）
    //   本地 ComfyUI：把「API 密钥」换成「请求地址」，其余不变。
    var IMG_SOURCE_OPTIONS = [
      ["runninghub-intl", "RunningHub 国际版"],
      ["runninghub-cn", "RunningHub 国内版"],
      ["local", "本地 ComfyUI"]
    ];
    // 2027-01-02：模型卡片每页 5 个；搜索三个条件对应三个 || 条件（服务来源为下拉框；请求地址同时匹配 API 密钥）
    var IMG_MODEL_PAGE_SIZE = 5;
    var IMG_MODEL_SEARCH_INPUTS = [
      ["img-model-search-name", "name", "input"],
      ["img-model-search-source", "source", "change"],
      ["img-model-search-url", "url", "input"]
    ];
    var imgState = {
      loaded: false, busy: false, saving: false, dirty: false, promptBusy: false,
      // 2026-12-30：当前正在跑的提示词任务类型（"random" | "optimize"）与取消令牌（执行中再点=取消）
      promptKind: "", promptToken: null,
      items: [], defaults: { default_txt2img_model: "" },
      modelPage: 0, modelQuery: { name: "", source: "", url: "" },
      decrypt: { model_id: "", save_dir: "" },
      promptLanguage: "en",
      promptStyle: "sfw",
      promptGender: "",
      promptAge: "",
      consoleWaitSeconds: null,
      // 2026-12-30：快速绘图角色栏 —— 标签列表（来源 + 冻结造型快照 + 角色名）、造型来源缓存、当前页
      consoleCharacters: [], roleSources: { outfits: [], bots: [] }, roleSeq: 0, rolePage: 0,
      // 2026-12-30 图生图：快速绘图「添加图片」参考图模式 —— 临时参考图（只存页面内存、不持久化）、
      // 选图下标、模型是否支持参考图的查询缓存（按模型 id）
      refImages: [], refSeq: 0, refPickingIndex: -1, modelRefCaps: {},
      fields: {}, newModel: {},
      revision: "", workflowFiles: [],
      bots: [], botRoutes: {},
      loadPromise: null,
      timer: null
    };
    var imgTrial = { jobId: "", running: false, cancelling: false, pollTimer: null, imageUrl: "", previewJobId: "", historySig: "", sourcesSig: "", historyInflight: false, remakeJobId: "", remakeBackupPrompt: null, remakeBackupModel: "" };
    // D-14 / D-16 / D-26：统一退出重制模式（清目标、清备份；提示词由调用方决定是否还原）
    function imgClearRemakeState() {
      imgTrial.remakeJobId = "";
      imgTrial.remakeBackupPrompt = null;
      imgTrial.remakeBackupModel = "";
      if (typeof imgSyncTrialControls === "function") { imgSyncTrialControls(); }
    }

    function imgMessage(text, isError) {
      var el = $("img-status");
      if (!el) { return; }
      el.textContent = text || "";
      el.className = isError ? "is-error" : "";
    }
    // 2026-12-30：操作运行时长提示 —— 开始绘图 / 提示词优化 / 随机生成提示词 运行中在按钮行显示「已执行 N 秒」，结束隐藏
    var imgElapsed = { startAt: 0, timer: null };
    function imgElapsedRender() {
      var el = $("img-elapsed");
      if (!el) { return; }
      if (!imgElapsed.startAt) { el.textContent = ""; el.hidden = true; return; }
      var sec = Math.max(0, Math.floor((Date.now() - imgElapsed.startAt) / 1000));
      el.textContent = "已执行 " + sec + " 秒";
      el.hidden = false;
    }
    function imgElapsedStart() {
      if (imgElapsed.startAt) { return; }
      imgElapsed.startAt = Date.now();
      imgElapsedRender();
      clearInterval(imgElapsed.timer);
      imgElapsed.timer = setInterval(imgElapsedRender, 250);
    }
    function imgElapsedStop() {
      clearInterval(imgElapsed.timer);
      imgElapsed.timer = null;
      imgElapsed.startAt = 0;
      imgElapsedRender();
    }
    // 2026-12-22：出图等待上限输入解析（0=无限制；>600 或负数/小数视为非法；空串单独标记）
    function imgParseWaitSeconds(raw) {
      var text = String(raw == null ? "" : raw).trim();
      if (text === "") { return { empty: true, value: null }; }
      var n = Number(text);
      if (!isFinite(n) || Math.floor(n) !== n || n < 0 || n > 600) { return { empty: false, value: null }; }
      return { empty: false, value: n };
    }
    function imgModelTitle(item, index) {
      return String((item && item.name) || "").trim() || ("模型 " + (index + 1));
    }
    function imgField(index, key, labelText, type, options) {
      var wrap = document.createElement("div");
      wrap.className = "img-field";
      wrap.setAttribute("data-img-field", key);
      var label = document.createElement("label");
      label.textContent = labelText;
      label.htmlFor = "img-model-" + index + "-" + key;
      label.id = "img-label-model-" + index + "-" + key;
      var input;
      if (options) {
        input = document.createElement("select");
        options.forEach(function (opt) {
          var value = Array.isArray(opt) ? opt[0] : opt;
          var text = Array.isArray(opt) ? opt[1] : opt;
          var option = document.createElement("option");
          option.value = value; option.textContent = text;
          input.append(option);
        });
      } else {
        input = document.createElement("input");
        input.type = type || "text";
        input.placeholder = labelText;
      }
      input.id = label.htmlFor;
      wrap.append(label, input);
      return wrap;
    }
    function imgChanged() {
      imgState.dirty = true;
      clearTimeout(imgState.timer);
      imgState.timer = setTimeout(function () { imgSave(); }, 600);
    }
    function imgModelCard(item, index) {
      var card = document.createElement("section");
      card.className = "img-card";
      card.setAttribute("data-img-model-index", String(index));
      card.setAttribute("data-img-model-id", item.id || "");
      card.id = "img-model-card-" + index;
      var head = document.createElement("div");
      head.className = "img-model-head";
      var no = document.createElement("span");
      no.className = "img-model-no";
      no.textContent = String(index + 1).padStart(2, "0");
      var name = document.createElement("span");
      name.className = "img-model-name";
      name.textContent = imgModelTitle(item, index);
      name.id = "img-model-name-" + index;
      // 2027-01-02：复制模型 —— 从当前卡片整份克隆出一个新卡片，名字加「_时间戳」避免重名
      var copy = document.createElement("button");
      copy.type = "button";
      copy.className = "maibot-button img-model-copy";
      copy.textContent = "复制模型";
      copy.id = "img-model-copy-" + index;
      copy.onclick = function () {
        var srcIndex = imgState.items.indexOf(item);
        if (srcIndex < 0) { return; }
        var src = imgState.items[srcIndex];
        var cloned = Object.assign({}, src);
        var number = 1;
        while (imgState.items.some(function (m) { return m.id === "model" + number; })) { number += 1; }
        cloned.id = "model" + number;
        var base = imgModelTitle(src, srcIndex);
        var ts = Math.floor(Date.now() / 1000);
        var candidate = base + "_" + ts;
        while (imgState.items.some(function (m) { return String(m.name || "").trim() === candidate; })) {
          ts += 1;
          candidate = base + "_" + ts;
        }
        cloned.name = candidate;
        imgState.items.splice(srcIndex + 1, 0, cloned);
        imgModelJumpTo(cloned);
        imgMessage("已复制模型「" + base + "」为「" + candidate + "」。");
        imgChanged();
      };
      var del = document.createElement("button");
      del.type = "button";
      del.className = "maibot-button img-model-del";
      del.textContent = "删除模型";
      del.id = "img-model-delete-" + index;
      del.onclick = function () {
        var label = imgModelTitle(item, index);
        askConfirm("删除模型", "删除「" + label + "」？删除后会自动保存。", function () {
          var idx = imgState.items.indexOf(item);
          if (idx < 0) { return; }
          var removedId = item.id;
          imgState.items.splice(idx, 1);
          if (imgState.defaults.default_txt2img_model === removedId) { imgState.defaults.default_txt2img_model = ""; }
          if (imgState.decrypt.model_id === removedId) { imgState.decrypt.model_id = ""; }
          // 2026-12-20：删掉的模型卡片若正被某些 Bot 用作生图模型 ⇒ 同步清掉这些 Bot 的路由
          var affectedBots = Object.keys(imgState.botRoutes || {}).filter(function (bid) {
            return imgState.botRoutes[bid] === removedId;
          });
          imgRender();
          imgChanged();
          affectedBots.forEach(function (bid) { imgSaveBotRoute(bid, ""); });
        });
      };
      head.append(no, name, copy, del);

      var grid = document.createElement("div");
      grid.className = "img-grid img-model-grid";
      grid.id = "img-model-grid-" + index;

      // 第三格：API 密钥 / 请求地址（按来源切换）。切换来源只替换这一格，其余字段和值保留。
      function buildThirdField() {
        var isLocal = (item.source || "runninghub-intl") === "local";
        var key = isLocal ? "local_url" : "api_key";
        var wrap = imgField(index, key, isLocal ? "请求地址" : "API 密钥", "text", null);
        var input = wrap.querySelector("input");
        input.value = item[key] == null ? "" : String(item[key]);
        input.oninput = function () { item[key] = input.value; imgChanged(); };
        var oldThird = grid.querySelector('.img-field[data-img-field="api_key"], .img-field[data-img-field="local_url"]');
        if (oldThird && oldThird.parentNode) {
          oldThird.parentNode.replaceChild(wrap, oldThird);
        } else {
          var sourceField = grid.querySelector('[data-img-field="source"]');
          if (sourceField && sourceField.nextSibling) {
            grid.insertBefore(wrap, sourceField.nextSibling);
          } else {
            grid.append(wrap);
          }
        }
      }

      var fields = [
        ["name", "模型名字", "text", null],
        ["source", "服务来源", null, IMG_SOURCE_OPTIONS],
        [null, null, null, null],  // 第三格：API 密钥 / 请求地址，按来源变化
        ["proxy_url", "代理地址", "text", null],
        ["model", "工作流文件", null, null],
        ["wait_seconds", "出图等待上限（秒）", "number", null]
      ];
      fields.forEach(function (f, idx) {
        var wrap;
        if (idx === 2) {
          wrap = imgField(index, "api_key", "API 密钥", "text", null);
          var thirdInput = wrap.querySelector("input");
          var isLocalInit = (item.source || "runninghub-intl") === "local";
          if (isLocalInit) {
            wrap = imgField(index, "local_url", "请求地址", "text", null);
            thirdInput = wrap.querySelector("input");
          }
          var thirdKey = isLocalInit ? "local_url" : "api_key";
          thirdInput.value = item[thirdKey] == null ? "" : String(item[thirdKey]);
          thirdInput.oninput = function () { item[thirdKey] = thirdInput.value; imgChanged(); };
        } else if (f[0] === "source") {
          wrap = imgField(index, "source", "服务来源", null, IMG_SOURCE_OPTIONS);
          var sourceSel = wrap.querySelector("select");
          sourceSel.value = item.source || "runninghub-intl";
          sourceSel.onchange = function () {
            item.source = sourceSel.value;
            buildThirdField();
            imgChanged();
          };
        } else if (f[0] === "model") {
          var choices = (imgState.workflowFiles || []).slice();
          if (item.model && choices.indexOf(item.model) < 0) { choices.push(item.model); }
          var wfOptions = [["", "请选择工作流文件"]];
          choices.forEach(function (name) { wfOptions.push([name, name]); });
          wrap = imgField(index, "model", "工作流文件", null, wfOptions);
          var wfSel = wrap.querySelector("select");
          wfSel.value = item.model || "";
          wfSel.onchange = function () { item.model = wfSel.value; imgChanged(); };
        } else if (f[0] === "wait_seconds") {
          wrap = imgField(index, "wait_seconds", "出图等待上限（秒）", "number", null);
          var waitInput = wrap.querySelector("input");
          // 2026-12-22：必须 >=0（0=无限制），负数/非整数不写入，失焦回正
          waitInput.min = "0"; waitInput.max = "600";
          waitInput.value = item.wait_seconds == null ? "120" : String(item.wait_seconds);
          waitInput.title = "0 不限时，范围 0–600 秒";
          waitInput.oninput = function () {
            var parsed = imgParseWaitSeconds(waitInput.value);
            if (parsed.empty || parsed.value === null) {
              waitInput.classList.add("is-invalid");
              return;
            }
            waitInput.classList.remove("is-invalid");
            item.wait_seconds = parsed.value;
            imgChanged();
          };
          waitInput.onblur = function () {
            var parsed = imgParseWaitSeconds(waitInput.value);
            var next = parsed.value === null ? (item.wait_seconds == null ? 120 : item.wait_seconds) : parsed.value;
            item.wait_seconds = next;
            waitInput.value = String(next);
            waitInput.classList.remove("is-invalid");
            imgChanged();
          };
          // 2026-12-20：被选为解密模型的卡片 → 出图等待上限置灰（解密是寄生工作流，不单独计时）
          if (item.id && imgState.decrypt.model_id === item.id) {
            waitInput.disabled = true;
            waitInput.title = "解密不单独计时，算在主工作流里";
            wrap.classList.add("is-disabled");
            var decryptHint = document.createElement("p");
            decryptHint.className = "img-field-hint";
            decryptHint.textContent = "解密模型是寄生工作流：无法自行启动，耗时计入主工作流，不单独设置等待上限。";
            wrap.append(decryptHint);
          }
        } else if (f[0] === "name") {
          wrap = imgField(index, "name", "模型名字", "text", null);
          var nameInput = wrap.querySelector("input");
          nameInput.value = item.name == null ? "" : String(item.name);
          nameInput.oninput = function () {
            item.name = nameInput.value;
            name.textContent = imgModelTitle(item, index);
            imgRenderDefaults();
            imgRenderDecrypt();
            imgChanged();
          };
        } else if (f[0] === "proxy_url") {
          wrap = imgField(index, "proxy_url", "代理地址", "text", null);
          var proxyInput = wrap.querySelector("input");
          proxyInput.value = item.proxy_url == null ? "" : String(item.proxy_url);
          proxyInput.oninput = function () { item.proxy_url = proxyInput.value; imgChanged(); };
          var toggle = document.createElement("label");
          toggle.className = "img-proxy-toggle";
          toggle.id = "img-label-model-" + index + "-use_proxy";
          var box = document.createElement("input");
          box.type = "checkbox";
          box.id = "img-model-" + index + "-use_proxy";
          box.checked = item.use_proxy !== false;
          box.onchange = function () { item.use_proxy = box.checked; imgChanged(); };
          toggle.append(box, document.createTextNode("走代理"));
          wrap.append(toggle);
        }
        grid.append(wrap);
      });
      card.append(head, grid);
      return card;
    }
    // ── 2026-12-20：Bot 的生图模型使用情况（每 Bot 一行：只读输入框 Bot 名 + 下拉框模型卡片）──
    var imgRouteSaveQueue = Promise.resolve();
    // 2026-12-21：Bot 提示词语言/风格单选框的串行保存队列（与模型保存队列独立，互不阻塞）
    var imgPromptSaveQueue = Promise.resolve();
    function imgCurrentBotPrompt(botId) {
      var bot = (imgState.bots || []).find(function (b) {
        return b && String(b.bot_id) === botId;
      });
      return {
        lang: String((bot && bot.prompt_language) || "en"),
        style: String((bot && bot.prompt_style) || "sfw"),
        multi: bot ? bot.multi_scene !== false : true   // 2026-12-22：缺省true，显式false才关
      };
    }
    function imgSaveBotPrompt(botId, lang, style, multi) {
      lang = (lang === "zh" || lang === "en") ? lang : "en";
      style = (style === "sfw" || style === "nsfw") ? style : "sfw";
      multi = multi !== false;   // 2026-12-22：多人场景优化开关，缺省开
      // 乐观更新本地状态：连续切换语言/风格时，第二次 onchange 读到的是第一次的新值
      var bot = (imgState.bots || []).find(function (b) {
        return b && String(b.bot_id) === botId;
      });
      var prev = bot ? { lang: bot.prompt_language, style: bot.prompt_style, multi: bot.multi_scene } : null;
      if (bot) { bot.prompt_language = lang; bot.prompt_style = style; bot.multi_scene = multi; }
      imgPromptSaveQueue = imgPromptSaveQueue.then(function () {
        return enqueueAction("save_bot_image_prompt", {
          bot_id: botId, prompt_language: lang, prompt_style: style, multi_scene: multi
        }).then(function (result) {
          if (!result || !result.ok) {
            throw new Error((result && result.error) || "保存失败");
          }
          imgMessage("已保存该 Bot 的提示词语言 / 风格 / 多人场景优化。");
        }).catch(function (error) {
          // 失败回滚乐观更新，避免界面显示与实际配置不一致
          if (bot && prev) { bot.prompt_language = prev.lang; bot.prompt_style = prev.style; bot.multi_scene = prev.multi; }
          imgRenderBotRoutes();
          imgMessage("保存 Bot 提示词配置失败：" + (error && error.message ? error.message : error), true);
        });
      });
    }
    function imgApplyImageConfigured() {
      var configured = {};
      var decryptId = String((imgState.decrypt || {}).model_id || "");
      (imgState.bots || []).forEach(function (bot) {
        var id = String((bot && bot.bot_id) || "");
        if (!id) { return; }
        var mid = String((imgState.botRoutes || {})[id] || "");
        configured[id] = !!(mid && mid !== decryptId && imgState.items.some(function (it) { return it.id === mid; }));
      });
      state.imageConfigured = configured;
      if (typeof renderMembers === "function") { renderMembers(); }
      if (typeof renderPrivatePeers === "function") { renderPrivatePeers(); }
      if (typeof renderMyRoles === "function") { renderMyRoles(); }
    }
    // 2026-12-24：按 botId 复用行节点（尤其 <select>），只有选项/名字真变了才重建该行。
    //   宿主 150ms 轮询会把新 <select> 包成 .wx-select；切页时重建节点 = 下拉框「先原生后变形」抖动。
    function imgBotOptionsSignature(botOpts) {
      return botOpts.map(function (p) { return encodeURIComponent(p[0]) + ":" + encodeURIComponent(p[1]); }).join(";");
    }
    function imgRenderBotRoutes() {
      var root = $("img-bot-usage-rows");
      if (!root) { return; }
      var roster = (imgState.bots || []).filter(function (bot) {
        return bot && bot.bot_id && bot.selectable !== false;
      });
      if (!roster.length) {
        root.replaceChildren();
        var empty = document.createElement("div");
        empty.className = "img-bot-empty";
        empty.textContent = "当前没有可配置的受管 Bot。";
        root.appendChild(empty);
        return;
      }
      var existing = {};
      Array.prototype.forEach.call(root.children, function (child) {
        var bid = child.getAttribute && child.getAttribute("data-bot-id");
        if (bid) { existing[bid] = child; } else { child.remove(); }
      });
      var decryptId = String((imgState.decrypt || {}).model_id || "");
      var baseOptions = [["", "请选择生图模型"]];
      imgState.items.forEach(function (item, index) {
        // 2026-12-20：解密模型是寄生工作流，不能当生图模型用 —— 不出现在选项里
        if (decryptId && item.id === decryptId) { return; }
        baseOptions.push([item.id, imgModelTitle(item, index)]);
      });
      roster.forEach(function (bot) {
        var botId = String(bot.bot_id);
        var current = String((imgState.botRoutes || {})[botId] || "");
        var botOpts = baseOptions.slice();
        if (current && !imgState.items.some(function (it) { return it.id === current; })) {
          botOpts.push([current, current + "（模型不存在，请重新选择）"]);
        }
        var sig = imgBotOptionsSignature(botOpts);
        var label = formatBotUsageLabel(bot);
        // ★ 2026-12-26 缺陷修复：这三个值原先只在「复用旧行」分支里用 var 声明（JS 函数级提升），
        //   新建行时它们是 undefined ⇒ 语言 / 风格单选框一个都不选中（看着像「空白」），
        //   必须切一次菜单回来走复用分支才正常显示。提到分支外按 bot 取值，两条路径共用。
        var curLang = String(bot.prompt_language || "en");
        var curStyle = String(bot.prompt_style || "sfw");
        var curMulti = bot.multi_scene !== false;
        var row = existing[botId];
        if (row && row.getAttribute("data-opts-sig") === sig && row.getAttribute("data-bot-label") === label) {
          var sel = row.querySelector("select");
          if (sel && sel.value !== current) { sel.value = current; }
          Array.prototype.forEach.call(row.querySelectorAll("input[type=radio]"), function (ri) {
            if (ri.name === "img-bot-lang-" + botId) { ri.checked = (ri.value === curLang); }
            else if (ri.name === "img-bot-style-" + botId) { ri.checked = (ri.value === curStyle); }
            else if (ri.name === "img-bot-multi-" + botId) { ri.checked = ((ri.value === "on") === curMulti); }
          });
          root.appendChild(row);
          return;
        }
        var fresh = document.createElement("div");
        fresh.className = "img-bot-row";
        fresh.setAttribute("data-bot-id", botId);
        fresh.setAttribute("data-opts-sig", sig);
        fresh.setAttribute("data-bot-label", label);
        // 2026-12-21：与语音页同格式——纯文本名字，不要只读输入框的背景/边框
        var nameLabel = document.createElement("div");
        nameLabel.className = "img-bot-name";
        nameLabel.textContent = label;
        nameLabel.title = label;
        nameLabel.setAttribute("aria-label", "Bot 名字");
        var select = document.createElement("select");
        select.setAttribute("aria-label", label + "生图模型");
        botOpts.forEach(function (pair) {
          var opt = document.createElement("option");
          opt.value = pair[0];
          opt.textContent = pair[1];
          select.appendChild(opt);
        });
        select.value = current;
        select.onchange = function () { imgSaveBotRoute(botId, select.value || ""); };
        fresh.appendChild(nameLabel);
        fresh.appendChild(select);
        // 2026-12-21：模型下拉框后两组单选框（最终提示词语言 / 提示词风格）。
        //   按 Bot 持久化：值来自 bot.prompt_language / bot.prompt_style（缺省 en/sfw），
        //   onchange 立即调 save_bot_image_prompt 写回 config.toml，刷新/切窗口不丢。
        //   name 带 botId 避免与绘图区同名 radio 全局互斥。
        var opts = document.createElement("div");
        opts.className = "img-bot-prompt-opts";
        var langSpan = document.createElement("span");
        langSpan.className = "img-language";
        langSpan.textContent = "最终提示词语言";
        [["zh", "中文"], ["en", "英文"]].forEach(function (pair) {
          var lb = document.createElement("label");
          var ri = document.createElement("input");
          ri.type = "radio";
          ri.name = "img-bot-lang-" + botId;
          ri.value = pair[0];
          ri.checked = (pair[0] === curLang);
          ri.onchange = function () {
            var cur = imgCurrentBotPrompt(botId);
            imgSaveBotPrompt(botId, pair[0], cur.style, cur.multi);
          };
          lb.appendChild(ri);
          lb.appendChild(document.createTextNode(pair[1]));
          langSpan.appendChild(lb);
        });
        var styleSpan = document.createElement("span");
        styleSpan.className = "img-language";
        var styleLabel = document.createElement("span");
        styleLabel.className = "img-style-label";
        styleLabel.appendChild(document.createTextNode("提示词风格"));
        [["sfw", "SFW"], ["nsfw", "NSFW"]].forEach(function (pair) {
          var lb = document.createElement("label");
          var ri = document.createElement("input");
          ri.type = "radio";
          ri.name = "img-bot-style-" + botId;
          ri.value = pair[0];
          ri.checked = (pair[0] === curStyle);
          ri.onchange = function () {
            var cur = imgCurrentBotPrompt(botId);
            imgSaveBotPrompt(botId, cur.lang, pair[0], cur.multi);
          };
          lb.appendChild(ri);
          lb.appendChild(document.createTextNode(pair[1]));
          styleLabel.appendChild(lb);
        });
        styleSpan.appendChild(styleLabel);
        // 2026-12-22：多人场景优化开关（Bot 级，贴提示词风格后）——开/关两档，样式照抄风格标签。
        //   关掉时聊天室生图只画当前 Bot 自己（scene_characters 不传其他角色），不影响控制台。
        var multiSpan = document.createElement("span");
        multiSpan.className = "img-language";
        var multiLabel = document.createElement("span");
        multiLabel.className = "img-style-label";
        multiLabel.appendChild(document.createTextNode("多人场景优化"));
        [["on", "开启", true], ["off", "关闭", false]].forEach(function (triple) {
          var lb = document.createElement("label");
          var ri = document.createElement("input");
          ri.type = "radio";
          ri.name = "img-bot-multi-" + botId;
          ri.value = triple[0];
          ri.checked = (triple[2] === curMulti);
          ri.onchange = function () {
            var cur = imgCurrentBotPrompt(botId);
            imgSaveBotPrompt(botId, cur.lang, cur.style, triple[2]);
          };
          lb.appendChild(ri);
          lb.appendChild(document.createTextNode(triple[1]));
          multiLabel.appendChild(lb);
        });
        multiSpan.appendChild(multiLabel);
        opts.appendChild(langSpan);
        opts.appendChild(styleSpan);
        opts.appendChild(multiSpan);
        fresh.appendChild(opts);
        if (row) { row.replaceWith(fresh); } else { root.appendChild(fresh); }
      });
      // D-27：名单里已经不在（被删/不可选）的旧 Bot 行一并移除，不再残留
      var keepIds = {};
      (roster || []).forEach(function (bot) { keepIds[String(bot.bot_id)] = true; });
      Object.keys(existing).forEach(function (bid) {
        if (!keepIds[bid] && existing[bid] && existing[bid].parentNode === root) {
          existing[bid].remove();
        }
      });
    }
    function imgSaveBotRoute(botId, modelId) {
      var next = Object.assign({}, imgState.botRoutes || {});
      if (modelId) { next[botId] = modelId; } else { delete next[botId]; }
      imgState.botRoutes = next;
      imgApplyImageConfigured();
      imgRenderBotRoutes();
      imgMessage("Bot 的生图模型保存中…");
      imgRouteSaveQueue = imgRouteSaveQueue.then(function () {
        return enqueueQuery("shell_general_config_get").then(function (result) {
          if (!result || !result.ok) { throw new Error((result && result.error) || "读取 Bot 生图模型配置失败"); }
          var chat = ((result.config || {}).chatroom || {});
          var raw = chat.bot_image_models_json || "{}";
          var latest = {};
          try { latest = typeof raw === "string" ? JSON.parse(raw || "{}") : (raw || {}); }
          catch (e) { throw new Error("Bot 生图模型配置格式异常"); }
          var merged = Object.assign({}, latest);
          if (modelId) { merged[botId] = modelId; } else { delete merged[botId]; }
          return enqueueAction("shell_general_config_save", {
            config_json: JSON.stringify({ chatroom: { bot_image_models_json: JSON.stringify(merged) } })
          }).then(function (saveResult) {
            if (!saveResult || !saveResult.ok) {
              throw new Error((saveResult && saveResult.error) || "保存 Bot 生图模型失败");
            }
            imgState.botRoutes = merged;
            imgApplyImageConfigured();
            imgRenderBotRoutes();
            imgMessage("已保存 Bot 的生图模型。");
            if (typeof loadMediaPrefs === "function") { loadMediaPrefs(); }
          });
        }).catch(function (error) {
          imgMessage("保存 Bot 生图模型失败：" + (error && error.message ? error.message : error), true);
          imgLoadBotRoutes();
        });
      });
    }
    function imgLoadBotRoutes() {
      return Promise.all([
        enqueueQuery("bot_image_routes"),
        enqueueQuery("shell_general_config_get")
      ]).then(function (results) {
        var botsResult = results[0] || {};
        var genResult = results[1] || {};
        if (botsResult && botsResult.ok && Array.isArray(botsResult.bots)) {
          imgState.bots = botsResult.bots;
        }
        var chat = (((genResult || {}).config || {}).chatroom || {});
        var raw = chat.bot_image_models_json || "{}";
        try { imgState.botRoutes = typeof raw === "string" ? JSON.parse(raw || "{}") : (raw || {}); }
        catch (e) { imgState.botRoutes = {}; }
        imgRenderBotRoutes();
        imgApplyImageConfigured();
      }).catch(function () { /* 读不到保持现状 */ });
    }
    // 2026-12-20：解密模型是寄生工作流，不能当生图模型用 —— 从主模型与 Bot 路由中剔除指向它的选择
    function imgPurgeDecryptModel() {
      var dec = String((imgState.decrypt || {}).model_id || "");
      if (!dec) { return; }
      if (imgState.defaults && imgState.defaults.default_txt2img_model === dec) {
        imgState.defaults.default_txt2img_model = "";
        imgChanged();
      }
      var routes = imgState.botRoutes || {};
      Object.keys(routes).forEach(function (bid) {
        if (String(routes[bid] || "") === dec) { imgSaveBotRoute(bid, ""); }
      });
    }
    function imgRenderDefaults() {
      var sel = $("img-default-model");
      if (!sel) { return; }
      var decryptId = String((imgState.decrypt || {}).model_id || "");
      var current = imgState.defaults.default_txt2img_model || "";
      if (decryptId && current === decryptId) {
        current = "";
        imgState.defaults.default_txt2img_model = "";
      }
      sel.replaceChildren();
      var placeholder = document.createElement("option");
      placeholder.value = ""; placeholder.textContent = "请选择模型";
      sel.append(placeholder);
      imgState.items.forEach(function (item, index) {
        // 2026-12-20：解密模型不出现在主模型选项里
        if (decryptId && item.id === decryptId) { return; }
        var opt = document.createElement("option");
        opt.value = item.id;
        opt.textContent = imgModelTitle(item, index);
        sel.append(opt);
      });
      if (current && !imgState.items.some(function (it) { return it.id === current; })) {
        var missing = document.createElement("option");
        missing.value = current; missing.textContent = current + "（模型不存在，请重新选择）";
        sel.append(missing);
      }
      sel.value = current;
      if (imgRefMode()) { imgCheckRefModelSupport(); }
    }
    function imgRenderDecrypt() {
      var sel = $("img-decrypt-model");
      if (sel) {
        var current = imgState.decrypt.model_id || "";
        sel.replaceChildren();
        var none = document.createElement("option");
        none.value = ""; none.textContent = "不使用（关闭自动解密）";
        sel.append(none);
        imgState.items.forEach(function (item, index) {
          var opt = document.createElement("option");
          opt.value = item.id;
          opt.textContent = imgModelTitle(item, index);
          sel.append(opt);
        });
        if (current && !imgState.items.some(function (it) { return it.id === current; })) {
          var missing = document.createElement("option");
          missing.value = current; missing.textContent = current + "（模型不存在，请重新选择）";
          sel.append(missing);
        }
        sel.value = current;
      }
      var dir = $("img-decrypt-save-dir");
      if (dir && document.activeElement !== dir) { dir.value = imgState.decrypt.save_dir || ""; }
      imgSyncDecryptWaitState();
    }
    // 2026-12-20：解密模型切换后，只更新各卡片的「出图等待上限」禁用态（不重建整张卡片）
    function imgSyncDecryptWaitState() {
      imgState.items.forEach(function (item, index) {
        var card = $("img-model-card-" + index);
        if (!card) { return; }
        var field = card.querySelector('.img-field[data-img-field="wait_seconds"]');
        if (!field) { return; }
        var input = field.querySelector("input");
        var isDecrypt = !!item.id && imgState.decrypt.model_id === item.id;
        if (input) {
          input.disabled = isDecrypt;
          if (isDecrypt) { input.title = "解密不单独计时，算在主工作流里"; }
          else { input.removeAttribute("title"); }
        }
        field.classList.toggle("is-disabled", isDecrypt);
        var hint = field.querySelector(".img-field-hint");
        if (isDecrypt && !hint) {
          hint = document.createElement("p");
          hint.className = "img-field-hint";
          hint.textContent = "解密模型是寄生工作流：无法自行启动，耗时计入主工作流，不单独设置等待上限。";
          field.append(hint);
        } else if (!isDecrypt && hint) {
          hint.remove();
        }
      });
    }
    // 2027-01-02：模型卡片分页 + 搜索（三个输入框 = 三个 || 条件：模型名字 / 服务来源 / 请求地址）
    function imgModelQueryActive() {
      var q = imgState.modelQuery || {};
      return !!(String(q.name || "").trim() || String(q.source || "").trim() || String(q.url || "").trim());
    }
    function imgModelClearSearch() {
      imgState.modelQuery = { name: "", source: "", url: "" };
      IMG_MODEL_SEARCH_INPUTS.forEach(function (pair) {
        var el = $(pair[0]);
        if (el) { el.value = ""; }
      });
    }
    function imgModelMatchQuery(item, index) {
      var q = imgState.modelQuery || {};
      var name = String(q.name || "").trim().toLowerCase();
      var source = String(q.source || "").trim();
      var url = String(q.url || "").trim().toLowerCase();
      if (!name && !source && !url) { return true; }
      if (name && imgModelTitle(item, index).toLowerCase().indexOf(name) >= 0) { return true; }
      if (source && (item.source || "runninghub-intl") === source) { return true; }
      if (url && (String(item.local_url || "").toLowerCase().indexOf(url) >= 0 ||
                  String(item.api_key || "").toLowerCase().indexOf(url) >= 0)) { return true; }
      return false;
    }
    // 保留全局下标，卡片 ID / 序号 / 字段 ID 不随翻页或筛选变化
    function imgModelFiltered() {
      var out = [];
      (imgState.items || []).forEach(function (item, index) {
        if (imgModelMatchQuery(item, index)) { out.push({ item: item, index: index }); }
      });
      return out;
    }
    function imgModelRenderPager(total, pages) {
      var info = $("img-model-page-info");
      var prev = $("img-model-page-prev");
      var next = $("img-model-page-next");
      var active = imgModelQueryActive();
      if (info) {
        if (!total) {
          info.textContent = active ? "没有匹配的模型" : "共 0 个模型";
        } else {
          info.textContent = (active ? "匹配 " : "共 ") + total + " 个模型 · 第 " + (imgState.modelPage + 1) + "/" + pages + " 页";
        }
      }
      var showPager = pages > 1;
      if (prev) { prev.hidden = !showPager; prev.disabled = imgState.modelPage <= 0; }
      if (next) { next.hidden = !showPager; next.disabled = imgState.modelPage >= pages - 1; }
    }
    function imgModelRerender() {
      var filtered = imgModelFiltered();
      var pages = Math.max(1, Math.ceil(filtered.length / IMG_MODEL_PAGE_SIZE));
      if (imgState.modelPage > pages - 1) { imgState.modelPage = pages - 1; }
      if (imgState.modelPage < 0) { imgState.modelPage = 0; }
      var start = imgState.modelPage * IMG_MODEL_PAGE_SIZE;
      listBox.replaceChildren();
      filtered.slice(start, start + IMG_MODEL_PAGE_SIZE).forEach(function (entry) {
        listBox.append(imgModelCard(entry.item, entry.index));
      });
      imgModelRenderPager(filtered.length, pages);
    }
    // 新增 / 复制模型后跳到它所在页；若被当前搜索过滤掉则清空搜索再定位
    function imgModelJumpTo(target) {
      var filtered = imgModelFiltered();
      var pos = -1;
      for (var i = 0; i < filtered.length; i += 1) {
        if (filtered[i].item === target) { pos = i; break; }
      }
      if (pos < 0) {
        imgModelClearSearch();
        filtered = imgModelFiltered();
        for (var j = 0; j < filtered.length; j += 1) {
          if (filtered[j].item === target) { pos = j; break; }
        }
      }
      if (pos < 0) { imgRender(); return null; }
      imgState.modelPage = Math.floor(pos / IMG_MODEL_PAGE_SIZE);
      imgRender();
      var card = listBox.querySelector('[data-img-model-id="' + String(target.id || "") + '"]');
      if (card && card.scrollIntoView) { card.scrollIntoView({ block: "center" }); }
      return card;
    }
    function imgRender() {
      imgModelRerender();
      imgRenderDefaults();
      imgRenderRoleBar();
      imgRenderDecrypt();
      imgRenderBotRoutes();
      imgApplyImageConfigured();
    }
    async function imgSave() {
      clearTimeout(imgState.timer); imgState.timer = null;
      if (!imgState.loaded) { return false; }
      if (imgState.busy || imgState.saving) {
        if (imgState.dirty) { imgState.timer = setTimeout(function () { imgSave(); }, 500); }
        return false;
      }
      if (!imgState.items.length) { imgMessage("配置尚未保存：请至少保留一个模型。", true); return false; }
      var snapshot = JSON.stringify({
        items: imgState.items,
        defaults: imgState.defaults,
        prompt_language: imgState.promptLanguage,
        prompt_style: imgState.promptStyle,
        prompt_gender: imgState.promptGender,
        prompt_age: imgState.promptAge,
        console_wait_seconds: imgState.consoleWaitSeconds,
        console_characters: imgRoleSerialize(),
        decrypt: imgState.decrypt
      });
      imgState.saving = true;
      try {
        var result = await enqueueAction("img_save", { payload: snapshot, revision: imgState.revision });
        if (!result || !result.success) { throw new Error((result && result.error) || "保存失败"); }
        imgState.revision = result.revision || imgState.revision;
        var localNow = JSON.stringify({
          items: imgState.items,
          defaults: imgState.defaults,
          prompt_language: imgState.promptLanguage,
          prompt_style: imgState.promptStyle,
          prompt_gender: imgState.promptGender,
          prompt_age: imgState.promptAge,
          console_wait_seconds: imgState.consoleWaitSeconds,
          console_characters: imgRoleSerialize(),
          decrypt: imgState.decrypt
        });
        if (localNow === snapshot) { imgState.dirty = false; }
        imgMessage("已自动保存");
        return true;
      } catch (error) {
        imgMessage("自动保存失败：" + (error && error.message ? error.message : error), true);
        return false;
      } finally {
        imgState.saving = false;
        if (imgState.dirty) { imgState.timer = setTimeout(function () { imgSave(); }, 500); }
      }
    }
    async function imgLoadRun() {
      clearTimeout(imgState.timer); imgState.timer = null;
      imgState.busy = true;
      try {
        var results = await Promise.all([
          enqueueQuery("img_load"),
          enqueueQuery("img_workflow_files"),
          enqueueQuery("bot_image_routes"),
          enqueueQuery("shell_general_config_get"),
          enqueueQuery("img_role_sources")
        ]);
        var result = results[0] || {};
        var wfResult = results[1] || {};
        var botsResult = results[2] || {};
        var genResult = results[3] || {};
        var roleSourcesResult = results[4] || {};
        if (!result.success) { throw new Error(result.error || "加载失败"); }
        imgState.items = result.items || [];
        imgState.defaults = result.defaults || { default_txt2img_model: "" };
        imgState.fields = result.fields || {};
        imgState.promptLanguage = result.prompt_language || "en";
        imgState.promptStyle = result.prompt_style === "nsfw" ? "nsfw" : "sfw";
        imgState.promptGender = result.prompt_gender || "";
        imgState.promptAge = result.prompt_age || "";
        imgState.consoleWaitSeconds = (typeof result.console_wait_seconds === "number") ? result.console_wait_seconds : null;
        imgState.consoleCharacters = imgRoleParseStore(result.console_characters);
        imgState.rolePage = 0;
        imgState.modelPage = 0;
        imgState.roleSources = {
          outfits: (roleSourcesResult && roleSourcesResult.ok && Array.isArray(roleSourcesResult.outfits)) ? roleSourcesResult.outfits : [],
          bots: (roleSourcesResult && roleSourcesResult.ok && Array.isArray(roleSourcesResult.bots)) ? roleSourcesResult.bots : []
        };
        var consoleWaitEl = $("img-console-wait");
        if (consoleWaitEl) {
          consoleWaitEl.value = imgState.consoleWaitSeconds == null ? "" : String(imgState.consoleWaitSeconds);
          consoleWaitEl.classList.remove("is-invalid");
        }
        imgSyncLangRadios();
        imgSyncStyleRadios();
        imgSyncIdentitySelects();
        imgState.decrypt = {
          model_id: (result.decrypt && result.decrypt.model_id) || "",
          save_dir: (result.decrypt && result.decrypt.save_dir) || ""
        };
        imgState.newModel = result.new_model || {};
        imgState.revision = result.revision || "";
        imgState.workflowFiles = (wfResult.success && Array.isArray(wfResult.files)) ? wfResult.files : [];
        imgState.bots = (botsResult.ok && Array.isArray(botsResult.bots)) ? botsResult.bots : [];
        var chatCfg = (((genResult || {}).config || {}).chatroom || {});
        var rawBotRoutes = chatCfg.bot_image_models_json || "{}";
        try { imgState.botRoutes = typeof rawBotRoutes === "string" ? JSON.parse(rawBotRoutes || "{}") : (rawBotRoutes || {}); }
        catch (e) { imgState.botRoutes = {}; }
        imgPurgeDecryptModel();
        imgState.loaded = true;
        imgState.dirty = false;
        imgRender();
        imgMessage("");
      } catch (error) {
        imgMessage("加载失败：" + (error && error.message ? error.message : error), true);
      } finally {
        imgState.busy = false;
        imgSyncTrialControls();
        imgRefreshHistory();
      }
    }
    // 2027-01-01：同一时刻只跑一次加载（聊天图片点「重制图片」时切页也会触发
    // __imgTabEnsureLoaded → imgLoad，必须复用同一个在途 Promise 等它加载完）。
    function imgLoad() {
      if (imgState.loadPromise) { return imgState.loadPromise; }
      imgState.loadPromise = (async function () {
        try {
          await imgLoadRun();
        } finally {
          imgState.loadPromise = null;
        }
      }());
      return imgState.loadPromise;
    }
    addBtn.onclick = function () {
      if (!imgState.loaded) { imgLoad(); imgMessage("模型配置尚未加载，正在重新加载…"); return; }
      var item = Object.assign({}, imgState.newModel || {});
      var number = 1;
      while (imgState.items.some(function (m) { return m.id === "model" + number; })) { number += 1; }
      item.id = "model" + number;
      imgState.items.push(item);
      if (imgState.items.length === 1) { imgState.defaults.default_txt2img_model = item.id; }
      imgModelJumpTo(item);
      imgChanged();
    };
    // 2027-01-02：三个搜索条件输入框（|| 关系）与翻页按钮
    IMG_MODEL_SEARCH_INPUTS.forEach(function (pair) {
      var el = $(pair[0]);
      if (!el) { return; }
      el[pair[2] === "change" ? "onchange" : "oninput"] = function () {
        imgState.modelQuery[pair[1]] = el.value;
        imgState.modelPage = 0;
        imgModelRerender();
      };
    });
    var modelPrevBtn = $("img-model-page-prev");
    if (modelPrevBtn) {
      modelPrevBtn.onclick = function () {
        if (imgState.modelPage > 0) { imgState.modelPage -= 1; imgModelRerender(); }
      };
    }
    var modelNextBtn = $("img-model-page-next");
    if (modelNextBtn) {
      modelNextBtn.onclick = function () {
        var pages = Math.max(1, Math.ceil(imgModelFiltered().length / IMG_MODEL_PAGE_SIZE));
        if (imgState.modelPage < pages - 1) { imgState.modelPage += 1; imgModelRerender(); }
      };
    }

    var defaultSel = $("img-default-model");
    if (defaultSel) {
      defaultSel.onchange = function () {
        imgState.defaults.default_txt2img_model = defaultSel.value;
        imgChanged();
        // 2026-12-30 图生图：参考图模式下切换模型 → 重新查是否支持参考图并更新提示（不拦截）
        if (imgRefMode()) { imgCheckRefModelSupport(); }
      };
    }
    // 2026-12-22：控制台专用「出图等待上限」（留空=跟随模型卡片；0=无限制；优先级高于模型卡片）
    var consoleWaitInput = $("img-console-wait");
    if (consoleWaitInput) {
      consoleWaitInput.oninput = function () {
        var parsed = imgParseWaitSeconds(consoleWaitInput.value);
        if (parsed.empty) {
          consoleWaitInput.classList.remove("is-invalid");
          imgState.consoleWaitSeconds = null;
          imgChanged();
          return;
        }
        if (parsed.value === null) {
          consoleWaitInput.classList.add("is-invalid");
          return;
        }
        consoleWaitInput.classList.remove("is-invalid");
        imgState.consoleWaitSeconds = parsed.value;
        imgChanged();
      };
      consoleWaitInput.onblur = function () {
        var parsed = imgParseWaitSeconds(consoleWaitInput.value);
        if (!parsed.empty && parsed.value === null) {
          consoleWaitInput.value = imgState.consoleWaitSeconds == null ? "" : String(imgState.consoleWaitSeconds);
          consoleWaitInput.classList.remove("is-invalid");
        }
      };
    }
    var decryptSel = $("img-decrypt-model");
    if (decryptSel) {
      decryptSel.onchange = function () {
        imgState.decrypt.model_id = decryptSel.value;
        imgPurgeDecryptModel();
        imgSyncDecryptWaitState();
        imgRenderDefaults();
        imgRenderBotRoutes();
        imgApplyImageConfigured();
        imgChanged();
      };
    }
    var decryptDir = $("img-decrypt-save-dir");
    if (decryptDir) {
      decryptDir.oninput = function () {
        imgState.decrypt.save_dir = decryptDir.value;
        imgChanged();
      };
    }
    // 2026-12-20：最终提示词语言 —— 与配置同步，切换即写入配置（img_save 带 prompt_language）
    // 2026-12-29：文本框 placeholder 随语言切换；英文不用中文直译，换成美式民主风味的英文
    var IMG_PROMPT_PLACEHOLDER = {
      zh: "画一个爱国敬业好青年！鼓足干劲，力争上游，为祖国繁荣富强而奋斗！",
      en: "Draw a free-spirited young citizen before the Capitol at dawn, Stars and Stripes waving overhead, \"We the People\" carved in stone — liberty, hope, and cinematic Americana."
    };
    function imgSyncLangRadios() {
      var value = imgState.promptLanguage === "zh" ? "zh" : "en";
      var radios = document.querySelectorAll('input[name="img-prompt-language"]');
      for (var i = 0; i < radios.length; i += 1) {
        radios[i].checked = radios[i].value === value;
      }
      var promptEl = $("img-prompt");
      if (promptEl) { promptEl.placeholder = IMG_PROMPT_PLACEHOLDER[value]; }
    }
    Array.prototype.forEach.call(document.querySelectorAll('input[name="img-prompt-language"]'), function (radio) {
      radio.onchange = function () {
        if (!radio.checked) { return; }
        imgState.promptLanguage = radio.value === "zh" ? "zh" : "en";
        imgSyncLangRadios();
        if (typeof imgSyncIdentitySelects === "function") { imgSyncIdentitySelects(); }
        imgChanged();
      };
    });
    // 2026-12-20：提示词风格（SFW / NSFW）—— 切换即写入配置，聊天室生图与绘图页共用同一套模板目录
    function imgSyncStyleRadios() {
      var value = imgState.promptStyle === "nsfw" ? "nsfw" : "sfw";
      var radios = document.querySelectorAll('input[name="img-prompt-style"]');
      for (var i = 0; i < radios.length; i += 1) {
        radios[i].checked = radios[i].value === value;
      }
    }
    Array.prototype.forEach.call(document.querySelectorAll('input[name="img-prompt-style"]'), function (radio) {
      radio.onchange = function () {
        if (!radio.checked) { return; }
        imgState.promptStyle = radio.value === "nsfw" ? "nsfw" : "sfw";
        imgChanged();
      };
    });
    // 2026-12-21：控制台性别/年龄下拉框 —— value 恒定；2027-01-01：取消英文展示模式，前端恒显示中文
    // （最终提示词语言选英文时仍照常传英文给后端，后端映射表不动）
    var IDENTITY_LABELS = {
      zh: { gender: ["空白", "女", "男"], age: ["空白", "儿童", "少年", "青年", "中年", "老年"] }
    };
    function imgSyncIdentitySelects() {
      var dict = IDENTITY_LABELS.zh;
      var gSel = $("img-console-gender");
      var aSel = $("img-console-age");
      if (gSel) {
        var gVals = ["", "female", "male"];
        Array.prototype.forEach.call(gSel.options, function (opt, i) { opt.textContent = dict.gender[i]; });
        gSel.value = gVals.indexOf(imgState.promptGender) >= 0 ? imgState.promptGender : "";
      }
      if (aSel) {
        var aVals = ["", "child", "teen", "young", "middle", "elder"];
        Array.prototype.forEach.call(aSel.options, function (opt, i) { opt.textContent = dict.age[i]; });
        aSel.value = aVals.indexOf(imgState.promptAge) >= 0 ? imgState.promptAge : "";
      }
    }
    var genderSel = $("img-console-gender");
    if (genderSel) {
      genderSel.onchange = function () { imgState.promptGender = genderSel.value; imgChanged(); };
    }
    var ageSel = $("img-console-age");
    if (ageSel) {
      ageSel.onchange = function () { imgState.promptAge = ageSel.value; imgChanged(); };
    }

    // ── 角色栏（2026-12-30）：快速绘图多人角色的模块化造型选择 ──────────────
    // 每个标签带一份「冻结快照」（性别/年龄/身材/发型/服装）+ 来源 + 角色名；
    // 选项来自衣橱已有造型 + 各 Bot 的私人造型（随剧情变化）。只在重新选择造型时刷新快照。
    var ROLE_TABS_PER_PAGE = 4; // 2026-12-31：角色栏每行 4 个，与 .img-role-tabs 四列网格对齐
    var ROLE_GROUP_LABELS = { wardrobe: "衣橱已有造型", bot: "Bot 私人造型（随剧情变化）" };
    var roleMenuToken = 0;
    function imgRoleText(value) { return String(value == null ? "" : value); }
    function imgRoleKey() {
      imgState.roleSeq += 1;
      return "rc" + Date.now().toString(36) + "_" + imgState.roleSeq;
    }
    // 2026-12-30 图生图：「添加角色」标签带所选造型的参考图指纹（64 位 sha256，≤5 张）；
    // 不在快速绘图窗口显示图片，生图时由后端按指纹从公账取图悄悄传入工作流。
    function imgRoleRefIds(raw) {
      var out = [];
      (Array.isArray(raw) ? raw : []).forEach(function (x) {
        var d = imgRoleText(x).trim().toLowerCase();
        if (/^[0-9a-f]{64}$/.test(d) && out.indexOf(d) < 0) { out.push(d); }
      });
      return out.slice(0, 5);
    }
    function imgRoleTagFrom(raw) {
      var it = (raw && typeof raw === "object") ? raw : {};
      return {
        key: imgRoleKey(),
        source: imgRoleText(it.source).trim(),
        source_id: imgRoleText(it.source_id).trim(),
        source_label: imgRoleText(it.source_label).trim(),
        default_name: imgRoleText(it.default_name).trim(),
        name: imgRoleText(it.name),
        gender: imgRoleText(it.gender).trim(),
        age: imgRoleText(it.age).trim(),
        body: imgRoleText(it.body).trim(),
        hair: imgRoleText(it.hair).trim(),
        clothing: imgRoleText(it.clothing).trim(),
        ref_images: imgRoleRefIds(it.ref_images)
      };
    }
    function imgRoleParseStore(raw) {
      var data = [];
      try { data = typeof raw === "string" ? JSON.parse(raw || "[]") : (raw || []); } catch (e) { data = []; }
      if (!Array.isArray(data)) { data = []; }
      var out = [];
      data.forEach(function (item) {
        if (item && typeof item === "object") { out.push(imgRoleTagFrom(item)); }
      });
      return out.slice(0, 50);
    }
    function imgRoleSerialize() {
      var arr = (imgState.consoleCharacters || []).map(function (tag) {
        return {
          source: imgRoleText(tag.source).trim(),
          source_id: imgRoleText(tag.source_id).trim(),
          source_label: imgRoleText(tag.source_label).trim(),
          default_name: imgRoleText(tag.default_name).trim(),
          name: imgRoleText(tag.name),
          gender: imgRoleText(tag.gender).trim(),
          age: imgRoleText(tag.age).trim(),
          body: imgRoleText(tag.body).trim(),
          hair: imgRoleText(tag.hair).trim(),
          clothing: imgRoleText(tag.clothing).trim(),
          ref_images: imgRoleRefIds(tag.ref_images)
        };
      });
      return JSON.stringify(arr);
    }
    function imgRoleTagCount() { return (imgState.consoleCharacters || []).length; }
    // 2026-12-30：性别/年龄/角色栏的显隐统一由 imgRefSyncMode 管（参考图模式 > 角色标签 > 全手动三档位互斥）
    function imgRoleSyncIdentityVisibility() {
      imgRefSyncMode();
    }
    function imgRoleCloseMenus() {
      roleMenuToken += 1;
      var menus = document.querySelectorAll("#img-role-tabs .img-role-menu");
      Array.prototype.forEach.call(menus, function (menu) { menu.hidden = true; });
      var trigs = document.querySelectorAll("#img-role-tabs .img-role-trigger");
      Array.prototype.forEach.call(trigs, function (trig) { trig.setAttribute("aria-expanded", "false"); });
    }
    function imgRoleMenuOption(tag, source, sourceId, labelText) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "img-role-option" + (tag.source === source && tag.source_id === sourceId ? " is-selected" : "");
      btn.setAttribute("role", "option");
      btn.textContent = labelText;
      btn.title = labelText;
      btn.onclick = function (ev) {
        ev.stopPropagation();
        imgRoleChoose(tag, source, sourceId);
      };
      return btn;
    }
    function imgRoleFillMenu(tag, menu) {
      menu.replaceChildren();
      var sources = imgState.roleSources || {};
      var outfits = Array.isArray(sources.outfits) ? sources.outfits : [];
      var bots = Array.isArray(sources.bots) ? sources.bots : [];
      var any = false;
      // 2026-12-31：Bot 私人造型（随剧情变化）放在最上面，衣橱公共造型在下，分组显示不混排
      if (bots.length) {
        var g2 = document.createElement("div");
        g2.className = "img-role-group"; g2.textContent = ROLE_GROUP_LABELS.bot;
        menu.append(g2);
        bots.forEach(function (b) {
          var mid = imgRoleText(b && b.member_id).trim();
          if (!mid) { return; }
          var lb = imgRoleText(b && b.label).trim() || imgRoleText(b && b.default_name).trim() || mid;
          menu.append(imgRoleMenuOption(tag, "bot", mid, lb));
          any = true;
        });
      }
      if (outfits.length) {
        var g1 = document.createElement("div");
        g1.className = "img-role-group"; g1.textContent = ROLE_GROUP_LABELS.wardrobe;
        menu.append(g1);
        outfits.forEach(function (o) {
          var oid = imgRoleText(o && o.outfit_id).trim();
          if (!oid) { return; }
          var nm = imgRoleText(o && o.name).trim() || oid;
          menu.append(imgRoleMenuOption(tag, "wardrobe", oid, nm));
          any = true;
        });
      }
      if (!any) {
        var empty = document.createElement("div");
        empty.className = "img-role-empty"; empty.textContent = "暂无可选造型";
        menu.append(empty);
      }
    }
    function imgRoleOpenMenu(tag, trig, menu) {
      imgRoleCloseMenus();
      var token = roleMenuToken;
      trig.setAttribute("aria-expanded", "true");
      menu.hidden = false;
      menu.replaceChildren();
      var loading = document.createElement("div");
      loading.className = "img-role-empty"; loading.textContent = "正在读取最新造型…";
      menu.append(loading);
      // 每次展开都读最新：衣橱新增 / 修改、Bot 新变化出来的造型都会出现；失败时沿用上次来源
      enqueueQuery("img_role_sources").then(function (res) {
        if (res && res.ok) {
          imgState.roleSources = {
            outfits: Array.isArray(res.outfits) ? res.outfits : [],
            bots: Array.isArray(res.bots) ? res.bots : []
          };
        }
      }).catch(function () { /* 沿用上次来源 */ }).then(function () {
        if (token !== roleMenuToken || menu.hidden) { return; }
        imgRoleFillMenu(tag, menu);
      });
    }
    function imgRoleChoose(tag, source, sourceId) {
      var sources = imgState.roleSources || {};
      var labelText = "";
      var defaultName = "";
      var snap = null;
      var refIds = [];
      if (source === "wardrobe") {
        var outfits = Array.isArray(sources.outfits) ? sources.outfits : [];
        for (var i = 0; i < outfits.length; i += 1) {
          if (imgRoleText(outfits[i] && outfits[i].outfit_id).trim() === sourceId) { snap = outfits[i]; break; }
        }
        if (!snap) { imgMessage("这个造型在衣橱里已经找不到了，请重新选择。", true); imgRoleCloseMenus(); return; }
        labelText = imgRoleText(snap.name).trim() || sourceId;
        // 2027-01-01：默认角色名优先用衣橱「人物名字」（如"尔尔1/尔尔2"都是"尔尔"），
        // 没填人物名字再退回造型名字；输入框仍可手改（改过并保存的角色名不受影响）。
        defaultName = imgRoleText(snap.person_name).trim() || labelText;
        // 2026-12-30 图生图：衣橱造型自带参考图指纹（「添加角色」悄悄带图）
        refIds = imgRoleRefIds(snap.ref_images);
      } else if (source === "bot") {
        var bots = Array.isArray(sources.bots) ? sources.bots : [];
        for (var j = 0; j < bots.length; j += 1) {
          if (imgRoleText(bots[j] && bots[j].member_id).trim() === sourceId) { snap = bots[j]; break; }
        }
        if (!snap) { imgMessage("这只 Bot 的私人造型已经找不到了，请重新选择。", true); imgRoleCloseMenus(); return; }
        labelText = imgRoleText(snap.label).trim() || imgRoleText(snap.default_name).trim() || sourceId;
        defaultName = imgRoleText(snap.default_name).trim() || labelText;
        // Bot 的参考图在顶层 ref_images（该 Bot「随剧情变化」造型的参考图指纹）
        refIds = imgRoleRefIds(snap.ref_images);
        snap = snap.dynamic || {};
      } else {
        return;
      }
      var same = tag.source === source && tag.source_id === sourceId;
      tag.source = source;
      tag.source_id = sourceId;
      tag.source_label = labelText;
      tag.default_name = defaultName;
      // 切换成别的造型 → 角色名重置为新默认名；同一造型只是刷新快照 → 保留用户已改过的角色名
      if (!same) { tag.name = defaultName; }
      ["gender", "age", "body", "hair", "clothing"].forEach(function (field) {
        tag[field] = imgRoleText(snap[field]).trim();
      });
      tag.ref_images = refIds;
      imgRoleCloseMenus();
      imgRenderRoleBar();
      imgChanged();
    }
    function imgRoleDelete(tag) {
      var list = imgState.consoleCharacters || [];
      var idx = list.indexOf(tag);
      if (idx < 0) { return; }
      list.splice(idx, 1);
      var total = list.length;
      var pages = Math.max(1, Math.ceil(total / ROLE_TABS_PER_PAGE));
      if (imgState.rolePage > pages - 1) { imgState.rolePage = pages - 1; }
      if (imgState.rolePage < 0) { imgState.rolePage = 0; }
      if (total <= ROLE_TABS_PER_PAGE) { imgState.rolePage = 0; }
      imgRoleCloseMenus();
      imgRenderRoleBar();
      imgChanged();
    }
    function imgRoleTagEl(tag) {
      var el = document.createElement("div");
      el.className = "img-role-tag";
      el.setAttribute("data-role-key", tag.key);

      var pick = document.createElement("div");
      pick.className = "img-role-pick";
      var trig = document.createElement("button");
      trig.type = "button";
      trig.className = "img-role-trigger" + (tag.source ? "" : " is-placeholder");
      trig.setAttribute("aria-haspopup", "listbox");
      trig.setAttribute("aria-expanded", "false");
      var labelText = tag.source ? (tag.source_label || tag.default_name || "已选造型") : "选择造型";
      trig.title = labelText;
      var trigText = document.createElement("span");
      trigText.className = "img-role-trigger-text";
      trigText.textContent = labelText;
      trig.append(trigText);
      var menu = document.createElement("div");
      menu.className = "img-role-menu";
      menu.setAttribute("role", "listbox");
      menu.hidden = true;
      trig.onclick = function (ev) {
        ev.stopPropagation();
        var wasOpen = !menu.hidden;
        imgRoleCloseMenus();
        if (wasOpen) { return; }
        imgRoleOpenMenu(tag, trig, menu);
      };
      pick.append(trig, menu);

      var nameInput = document.createElement("input");
      nameInput.type = "text";
      nameInput.className = "img-role-name";
      nameInput.maxLength = 60;
      nameInput.placeholder = "人物名字";
      nameInput.value = tag.name || "";
      nameInput.setAttribute("aria-label", "人物名字");
      // 输入过程中不整栏重建（避免输入框失焦），只写回标签状态、触发自动保存并即时刷新按钮禁用态
      nameInput.oninput = function () { tag.name = nameInput.value; imgChanged(); imgSyncTrialControls(); };

      var delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "img-role-del";
      delBtn.title = "删除这个角色";
      delBtn.setAttribute("aria-label", "删除这个角色");
      delBtn.textContent = "×";
      delBtn.onclick = function (ev) { ev.stopPropagation(); imgRoleDelete(tag); };

      el.append(pick, nameInput, delBtn);
      return el;
    }
    function imgRenderRoleBar() {
      var tabsEl = $("img-role-tabs");
      var stripEl = $("img-role-strip");
      var prevBtn = $("img-role-page-prev");
      var nextBtn = $("img-role-page-next");
      if (!tabsEl || !stripEl) { return; }
      imgRoleCloseMenus();
      var list = imgState.consoleCharacters || [];
      var total = list.length;
      var pages = Math.max(1, Math.ceil(total / ROLE_TABS_PER_PAGE));
      if (imgState.rolePage > pages - 1) { imgState.rolePage = pages - 1; }
      if (imgState.rolePage < 0) { imgState.rolePage = 0; }
      if (total <= ROLE_TABS_PER_PAGE) { imgState.rolePage = 0; }
      imgRoleSyncIdentityVisibility();
      var refMode = imgRefMode();
      if (!total) {
        tabsEl.replaceChildren();
        stripEl.hidden = true;
        if (prevBtn) { prevBtn.hidden = true; }
        if (nextBtn) { nextBtn.hidden = true; }
        return;
      }
      stripEl.hidden = refMode;
      var showPager = !refMode && total > ROLE_TABS_PER_PAGE;
      if (prevBtn) { prevBtn.hidden = !showPager; prevBtn.disabled = imgState.rolePage <= 0; }
      if (nextBtn) { nextBtn.hidden = !showPager; nextBtn.disabled = imgState.rolePage >= pages - 1; }
      var start = imgState.rolePage * ROLE_TABS_PER_PAGE;
      tabsEl.replaceChildren();
      list.slice(start, start + ROLE_TABS_PER_PAGE).forEach(function (tag) {
        tabsEl.append(imgRoleTagEl(tag));
      });
    }
    // 代码层校验 + 采集：未选造型 / 没填名字（含纯空格）/ 重名 全部在调用大模型或生图前拦下
    function imgRoleCollect() {
      var list = imgState.consoleCharacters || [];
      if (!list.length) { return { characters: [], error: "" }; }
      var seen = {};
      var out = [];
      for (var i = 0; i < list.length; i += 1) {
        var tag = list[i] || {};
        var source = imgRoleText(tag.source).trim();
        if (source !== "wardrobe" && source !== "bot") {
          return { characters: [], error: "第 " + (i + 1) + " 个角色还没选造型。" };
        }
        var name = imgRoleText(tag.name).trim();
        if (!name) {
          return { characters: [], error: "第 " + (i + 1) + " 个角色还没填人物名字。" };
        }
        if (name.length > 60) {
          return { characters: [], error: "第 " + (i + 1) + " 个角色的名字太长了（最多 60 个字）。" };
        }
        if (Object.prototype.hasOwnProperty.call(seen, name)) {
          return { characters: [], error: "人物名字不能重复：『" + name + "』已经用过了。" };
        }
        seen[name] = true;
        out.push({
          name: name, source: source,
          gender: imgRoleText(tag.gender).trim(), age: imgRoleText(tag.age).trim(),
          body: imgRoleText(tag.body).trim(), hair: imgRoleText(tag.hair).trim(),
          clothing: imgRoleText(tag.clothing).trim(),
          // 2026-12-30 图生图：角色标签自带的参考图指纹（「添加角色」悄悄带图）
          ref_images: imgRoleRefIds(tag.ref_images)
        });
      }
      return { characters: out, error: "" };
    }
    var roleAddBtn = $("img-role-add");
    if (roleAddBtn) {
      roleAddBtn.onclick = function () {
        var tag = imgRoleTagFrom({});
        imgState.consoleCharacters.push(tag);
        imgState.rolePage = Math.floor((imgState.consoleCharacters.length - 1) / ROLE_TABS_PER_PAGE);
        // 2027-01-01：默认选中「Bot 私人造型」第一个，不让角色栏空着；没有 Bot 造型时退回衣橱第一个
        var sources = imgState.roleSources || {};
        var bots = Array.isArray(sources.bots) ? sources.bots : [];
        var outfits = Array.isArray(sources.outfits) ? sources.outfits : [];
        var firstBot = null;
        var firstOutfit = null;
        for (var bi = 0; bi < bots.length; bi += 1) {
          if (imgRoleText(bots[bi] && bots[bi].member_id).trim()) { firstBot = bots[bi]; break; }
        }
        for (var oi = 0; oi < outfits.length; oi += 1) {
          if (imgRoleText(outfits[oi] && outfits[oi].outfit_id).trim()) { firstOutfit = outfits[oi]; break; }
        }
        if (firstBot) {
          imgRoleChoose(tag, "bot", imgRoleText(firstBot.member_id).trim());
        } else if (firstOutfit) {
          imgRoleChoose(tag, "wardrobe", imgRoleText(firstOutfit.outfit_id).trim());
        } else {
          imgRenderRoleBar();
          imgChanged();
        }
      };
    }
    var rolePrevBtn = $("img-role-page-prev");
    if (rolePrevBtn) {
      rolePrevBtn.onclick = function () {
        if (imgState.rolePage > 0) { imgState.rolePage -= 1; imgRenderRoleBar(); }
      };
    }
    var roleNextBtn = $("img-role-page-next");
    if (roleNextBtn) {
      roleNextBtn.onclick = function () {
        var pages = Math.max(1, Math.ceil(imgRoleTagCount() / ROLE_TABS_PER_PAGE));
        if (imgState.rolePage < pages - 1) { imgState.rolePage += 1; imgRenderRoleBar(); }
      };
    }
    document.addEventListener("click", function (ev) {
      if (!ev.target || !ev.target.closest || !ev.target.closest("#img-role-tabs .img-role-pick")) {
        imgRoleCloseMenus();
      }
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") { imgRoleCloseMenus(); }
    });

    // ── 2026-12-30 图生图：快速绘图「添加图片」参考图模式（临时参考图，不持久化） ─────
    // 点「添加图片」即进入参考图模式：性别 / 年龄 / 添加角色 / 角色栏全部隐藏，该行由参考图标签占据；
    // 删光图片标签自动退出参考图模式。参考图只存页面内存（刷新 / 关闭即消失），
    // 上传走 img_ref_upload_push 仅内存暂存（不进公账、不写历史记录）。
    var QUICK_REF_MAX = 5;
    var QUICK_REF_MAX_BYTES = 5 * 1024 * 1024;
    var QUICK_REF_TYPES = ["image/jpeg", "image/png", "image/webp"];
    var QUICK_REF_MAX_DATA_CHARS = 7 * 1024 * 1024;

    function imgRefs() {
      if (!Array.isArray(imgState.refImages)) { imgState.refImages = []; }
      return imgState.refImages;
    }
    function imgRefMode() { return imgRefs().length > 0; }
    function imgCurrentModelId() {
      var el = $("img-default-model");
      return el ? String(el.value || "") : "";
    }
    // 参考图模式可见性：参考图模式（有图片标签）> 角色标签 > 性别/年龄（三档位互斥）
    function imgRefSyncMode() {
      var refMode = imgRefMode();
      var hasRoles = imgRoleTagCount() > 0;
      var gField = $("img-identity-gender-field");
      var aField = $("img-identity-age-field");
      if (gField) { gField.hidden = refMode || hasRoles; }
      if (aField) { aField.hidden = refMode || hasRoles; }
      var roleLabel = $("img-label-role-bar");
      var roleAdd = $("img-role-add");
      if (roleLabel) { roleLabel.hidden = refMode; }
      if (roleAdd) { roleAdd.hidden = refMode; }
      // 2026-12-31：角色模式（有角色标签、非参考图模式）隐藏「添加图片」，避免夹在添加角色与角色标签中间
      var refAdd = $("img-ref-add");
      if (refAdd) { refAdd.hidden = !refMode && hasRoles; }
      var roleStrip = $("img-role-strip");
      if (roleStrip && refMode) { roleStrip.hidden = true; }
      var refStrip = $("img-ref-strip");
      if (refStrip) { refStrip.hidden = !refMode; }
      imgRefSyncHint();
      // 2027-01-01：角色/参考图模式切换或角色栏重绘时同步「人物名字」空值禁用态
      if (typeof imgSyncTrialControls === "function") { imgSyncTrialControls(); }
    }
    // 当前模型不支持参考图时只提示、不拦截（不展示任何「文生图/图生图」模型标签）
    function imgRefSyncHint() {
      var hint = $("img-ref-hint");
      if (!hint) { return; }
      var show = false;
      if (imgRefMode()) {
        var mid = imgCurrentModelId();
        var caps = imgState.modelRefCaps || {};
        if (mid && Object.prototype.hasOwnProperty.call(caps, mid) && caps[mid] === false) { show = true; }
      }
      hint.hidden = !show;
      hint.textContent = show ? "当前模型不支持参考图，本次按纯文字出图。" : "";
    }
    async function imgCheckRefModelSupport() {
      if (!imgRefMode()) { imgRefSyncHint(); return; }
      var mid = imgCurrentModelId();
      if (!mid) { imgRefSyncHint(); return; }
      if (!imgState.modelRefCaps || typeof imgState.modelRefCaps !== "object") { imgState.modelRefCaps = {}; }
      if (!Object.prototype.hasOwnProperty.call(imgState.modelRefCaps, mid)) {
        try {
          var res = await enqueueQuery("img_model_caps", { model_id: mid });
          imgState.modelRefCaps[mid] = !!(res && res.ok && res.supports_reference);
        } catch (error) {
          // 查询失败不吓人：先当支持（不显示「不支持」提示），不阻断出图
          imgState.modelRefCaps[mid] = true;
        }
      }
      imgRefSyncHint();
    }
    function imgRenderQuickRefs() {
      var listEl = $("img-ref-list");
      if (!listEl) { return; }
      var list = imgRefs();
      listEl.replaceChildren();
      list.forEach(function (item, index) {
        var tag = document.createElement("div");
        tag.className = "img-ref-tag" + (item.uri ? " has-image" : "") + (item.uploading ? " is-uploading" : "");
        tag.setAttribute("data-ref-index", String(index));
        var img = document.createElement("img");
        img.className = "img-ref-img";
        img.alt = "参考图";
        img.hidden = true;
        var empty = document.createElement("span");
        empty.className = "img-ref-empty";
        empty.textContent = item.uploading ? "上传中…" : "点击上传 / 粘贴";
        tag.append(img, empty);
        if (item.uri) { img.src = item.uri; img.hidden = false; empty.hidden = true; }
        var del = document.createElement("button");
        del.type = "button";
        del.className = "img-ref-del";
        del.title = "删除这张参考图";
        del.setAttribute("aria-label", "删除这张参考图");
        del.textContent = "×";
        del.addEventListener("click", function (ev) { ev.stopPropagation(); imgRemoveQuickRef(index); });
        tag.append(del);
        tag.addEventListener("click", function () {
          if (item.uri || item.uploading) { return; }
          imgPickQuickRef(index);
        });
        // 2026-12-31：双击参考图放大预览（空标签不绑，避免双击误触发选图）
        if (item.uri) {
          tag.addEventListener("dblclick", function (ev) {
            ev.preventDefault();
            ev.stopPropagation();
            showRefImagePreview(item.uri);
          });
        }
        listEl.append(tag);
      });
      var addBtn = $("img-ref-add");
      if (addBtn) {
        addBtn.disabled = list.length >= QUICK_REF_MAX || list.some(function (x) { return !!x.uploading; });
      }
      imgRefSyncMode();
      if (imgRefMode()) { imgCheckRefModelSupport(); }
    }
    function imgAddQuickRef() {
      var list = imgRefs();
      if (list.length >= QUICK_REF_MAX) {
        imgMessage("参考图最多 " + QUICK_REF_MAX + " 张", true);
        return;
      }
      list.push({ uploadId: "", uri: "", uploading: false });
      imgRenderQuickRefs();
    }
    function imgPickQuickRef(index) {
      var input = $("img-ref-file");
      if (!input) { return; }
      imgState.refPickingIndex = index;
      input.value = "";
      input.click();
    }
    function imgRemoveQuickRef(index) {
      var list = imgRefs();
      if (index < 0 || index >= list.length) { return; }
      list.splice(index, 1);
      imgRenderQuickRefs();
      // 图片标签一张不剩 → 自动退出参考图模式，恢复性别 / 年龄 / 添加角色 / 角色栏
      if (!list.length) { imgRenderRoleBar(); }
    }
    function imgReadRefFile(file) {
      return new Promise(function (resolveFile, rejectFile) {
        var reader = new FileReader();
        reader.onload = function () { resolveFile(String(reader.result || "")); };
        reader.onerror = function () { rejectFile(new Error("读取图片失败")); };
        reader.readAsDataURL(file);
      });
    }
    async function imgPushQuickRef(dataUri) {
      var chunkSize = 60000;
      var total = Math.max(1, Math.ceil(dataUri.length / chunkSize));
      var uploadId = "q_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 8);
      var last = null;
      for (var i = 0; i < total; i += 1) {
        last = await enqueueAction("img_ref_upload_push", {
          upload_id: uploadId, index: i, total: total,
          chunk: dataUri.slice(i * chunkSize, (i + 1) * chunkSize)
        });
        if (!last || !last.ok) { throw new Error((last && last.error) || "参考图上传失败"); }
      }
      if (!last || !last.done) { throw new Error("参考图上传未完成"); }
      return uploadId;
    }
    async function imgUploadQuickRefFile(index, file) {
      var list = imgRefs();
      if (!file || index < 0 || index >= list.length) { return; }
      var type = String(file.type || "").toLowerCase();
      if (QUICK_REF_TYPES.indexOf(type) < 0) {
        imgMessage("只支持 JPG / PNG / WebP 图片", true);
        return;
      }
      if (file.size > QUICK_REF_MAX_BYTES) {
        imgMessage("图片太大（最大 5MB）", true);
        return;
      }
      list[index] = { uploadId: "", uri: "", uploading: true };
      imgRenderQuickRefs();
      try {
        var dataUri = await imgReadRefFile(file);
        if (dataUri.length > QUICK_REF_MAX_DATA_CHARS) { throw new Error("图片太大（最大 5MB）"); }
        var uid = await imgPushQuickRef(dataUri);
        if (index >= imgRefs().length) { return; }   // 上传期间标签被删
        imgRefs()[index] = { uploadId: uid, uri: dataUri, uploading: false };
        imgRenderQuickRefs();
        imgMessage("参考图已添加。");
      } catch (error) {
        if (index < imgRefs().length) { imgRefs()[index] = { uploadId: "", uri: "", uploading: false }; }
        imgRenderQuickRefs();
        imgMessage("参考图上传失败：" + (error && error.message ? error.message : error), true);
      }
    }
    // 收集本次参考图的临时上传 id（顺序 = 第 1 张为主参考图）
    function imgCollectRefUploads() {
      var list = imgRefs();
      if (!list.length) { return { ids: [], error: "" }; }
      var ids = [];
      for (var i = 0; i < list.length; i += 1) {
        var it = list[i] || {};
        if (it.uploading) { return { ids: [], error: "参考图还在上传，请稍候。" }; }
        if (!it.uploadId) { return { ids: [], error: "第 " + (i + 1) + " 张参考图还没选图。" }; }
        ids.push(String(it.uploadId));
      }
      return { ids: ids, error: "" };
    }
    function imgOnRefPaste(ev) {
      var cd = ev.clipboardData || window.clipboardData;
      if (!cd) { return; }
      var files = [];
      var items = cd.items || [];
      for (var i = 0; i < items.length; i += 1) {
        var it = items[i];
        if (it && it.type && it.type.indexOf("image/") === 0) {
          var f = it.getAsFile && it.getAsFile();
          if (f) { files.push(f); }
        }
      }
      if (!files.length) { return; }
      ev.preventDefault();
      var list = imgRefs();
      var idx = -1;
      for (var j = 0; j < list.length; j += 1) {
        if (!list[j].uploadId && !list[j].uploading && !list[j].uri) { idx = j; break; }
      }
      if (idx < 0) {
        if (list.length >= QUICK_REF_MAX) {
          imgMessage("参考图最多 " + QUICK_REF_MAX + " 张", true);
          return;
        }
        list.push({ uploadId: "", uri: "", uploading: false });
        idx = list.length - 1;
        imgRenderQuickRefs();
      }
      imgUploadQuickRefFile(idx, files[0]);
    }
    var refAddBtn = $("img-ref-add");
    if (refAddBtn) {
      refAddBtn.onclick = function () { imgAddQuickRef(); };
    }
    var refFileEl = $("img-ref-file");
    if (refFileEl) {
      refFileEl.addEventListener("change", function () {
        var idx = imgState.refPickingIndex;
        imgState.refPickingIndex = -1;
        var file = refFileEl.files && refFileEl.files[0];
        refFileEl.value = "";
        if (!file || idx < 0) { return; }
        imgUploadQuickRefFile(idx, file);
      });
    }
    var imgTabPanel = $("settings-image");
    if (imgTabPanel) {
      imgTabPanel.addEventListener("paste", function (ev) { imgOnRefPaste(ev); });
    }
    var uploadBtn = $("img-workflow-upload");
    var fileInput = $("img-workflow-file");
    if (uploadBtn && fileInput) {
      uploadBtn.onclick = async function () {
        var file = fileInput.files && fileInput.files[0];
        if (!file) { imgMessage("请先选择一个 .json 工作流文件。", true); return; }
        if (!/\.json$/i.test(file.name)) { imgMessage("只支持 .json 工作流文件。", true); return; }
        if (file.size > 40 * 1024) { imgMessage("文件过大，请上传小于 40 KB 的工作流 JSON。", true); return; }
        imgState.busy = true;
        try {
          var text = await file.text();
          var bytes = new TextEncoder().encode(text);
          var binary = "";
          for (var i = 0; i < bytes.length; i += 1) { binary += String.fromCharCode(bytes[i]); }
          var content_b64 = btoa(binary);
          var result = await enqueueAction("img_upload_workflow", { filename: file.name, content_b64: content_b64 });
          if (!result || !result.success) { throw new Error((result && result.error) || "上传失败"); }
          var list = await enqueueQuery("img_workflow_files");
          if (list && list.success && Array.isArray(list.files)) { imgState.workflowFiles = list.files; }
          fileInput.value = "";
          imgRender();
          imgMessage("已上传工作流：" + result.filename + "，可在各模型的「工作流文件」下拉框选择。");
        } catch (error) {
          imgMessage("上传失败：" + (error && error.message ? error.message : error), true);
        } finally {
          imgState.busy = false;
        }
      };
    }

    // ── 试画：启动 → 轮询状态 → 分片取图 → 预览 ────────────────
    function imgRequestId() {
      var bytes = new Uint8Array(16);
      if (window.crypto && window.crypto.getRandomValues) { window.crypto.getRandomValues(bytes); }
      else { for (var i = 0; i < 16; i += 1) { bytes[i] = Math.floor(Math.random() * 256); } }
      var hex = "";
      for (var j = 0; j < bytes.length; j += 1) { hex += bytes[j].toString(16).padStart(2, "0"); }
      return hex;
    }
    function imgShowPreview(url, jobId) {
      var img = $("img-preview");
      var empty = $("img-empty");
      var actions = $("img-preview-actions");
      if (imgTrial.imageUrl) { try { URL.revokeObjectURL(imgTrial.imageUrl); } catch (e) {} }
      imgTrial.imageUrl = url || "";
      imgTrial.previewJobId = url ? String(jobId || imgTrial.jobId || "") : "";
      if (!img) { return; }
      if (url) {
        img.__fullUri = url;   // 点图放大复用消息窗口的 openImageViewer（它读 __fullUri）
        img.src = url; img.hidden = false;
        if (empty) { empty.hidden = true; }
        if (actions) { actions.hidden = false; }
      } else {
        img.removeAttribute("src"); img.hidden = true;
        delete img.__fullUri;
        if (empty) { empty.hidden = false; }
        if (actions) { actions.hidden = true; }
      }
    }
    // 2026-12-20：生图记录的两段提示词（对齐画图插件 showTrialPromptRecord）。
    // record 可以是试画任务快照（original_prompt/final_prompt）或历史记录行。
    function imgShowPromptRecord(record) {
      var box = $("img-prompt-record");
      var rawEl = $("img-original-prompt");
      var finalEl = $("img-final-prompt");
      if (!box || !rawEl || !finalEl) { return; }
      // D-22：标签上带本次 seed（老记录没有 seed 则只显示原标题）
      var lbl = $("img-label-original-prompt");
      if (lbl) {
        var seedVal = record && record.seed !== undefined && record.seed !== null ? String(record.seed) : "";
        lbl.textContent = seedVal ? ("原始提示词 · seed " + seedVal) : "原始提示词";
      }
      var original = record && record.original_prompt ? String(record.original_prompt) : "";
      if (!original) {
        box.hidden = true;
        rawEl.value = "";
        finalEl.value = "";
        return;
      }
      box.hidden = false;
      rawEl.value = original;
      // 2026-12-21：最终提示词只在 LLM 优化完成后才有值；没回填前留空，不回退显示原始输入。
      finalEl.value = String(record.final_prompt || "");
    }
    // 2026-12-20：提示词复制按钮（iframe 沙箱下 navigator.clipboard 不可用，走离屏 textarea + execCommand）
    function imgCopyPrompt(inputId, btn) {
      var input = $(inputId);
      if (!input || !btn) { return; }
      var text = String(input.value || "");
      if (!text) { imgMessage("当前没有可复制的提示词。", true); return; }
      var copied = false;
      try {
        var area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.left = "-9999px";
        document.body.appendChild(area);
        area.focus();
        area.select();
        copied = document.execCommand("copy");
        document.body.removeChild(area);
      } catch (error) { copied = false; }
      var old = btn.textContent;
      btn.textContent = copied ? "已复制" : "复制失败";
      setTimeout(function () { btn.textContent = old; }, 1500);
    }
    function imgSyncTrialControls(submitting) {
      var startBtn = $("img-start");
      var randomBtn = $("img-random-prompt");
      var optimizeBtn = $("img-optimize-prompt");
      var running = !!imgTrial.running;
      var busy = imgTrial.running || imgTrial.cancelling || !!submitting;
      var promptBusy = !!imgState.promptBusy;
      var promptKind = promptBusy ? String(imgState.promptKind || "") : "";
      // 2027-01-01：角色模式（有角色标签、非参考图模式）下，任一「人物名字」为空就禁用开始绘图 / 提示词优化
      var roleNameMissing = !imgRefMode() && (imgState.consoleCharacters || []).some(function (tag) {
        return !String((tag && tag.name) || "").trim();
      });
      var cancelRemakeBtn = $("img-cancel-remake");
      var remakeImgBtn = $("trial-image-remake");
      var remake = !!imgTrial.remakeJobId;
      // 2026-12-30：三个操作（开始绘图 / 提示词优化 / 随机生成提示词）互斥——同一时刻只跑一个；
      // 执行中的那个不禁用、加「取消」前缀，再点一次=取消操作；另外两个禁用。
      if (startBtn) {
        // 2026-12-22：两个「开始绘图」合并为一个；提示词优化已解耦成独立按钮
        // 2026-12-24：重制模式下空闲态显示「开始重制」
        // 2026-12-30：执行中显示「取消开始绘图」/「取消开始重制」，点它=取消本次绘图
        startBtn.textContent = running
          ? (remake ? "取消开始重制" : "取消开始绘图")
          : (remake ? "开始重制" : "开始绘图");
        startBtn.disabled = running
          ? !!imgTrial.cancelling
          : (!!submitting || promptBusy || roleNameMissing);
      }
      if (cancelRemakeBtn) {
        cancelRemakeBtn.hidden = !remake;
        cancelRemakeBtn.disabled = busy || promptBusy;
      }
      // 2026-12-25：重制按钮不置灰——生成中点击由 imgBeginRemake 给出明确提示，避免「点了没反应」
      if (remakeImgBtn) { remakeImgBtn.disabled = false; }
      // 随机/优化是写提示词的按钮：一个在跑时另一个禁用；跑着的那个变「取消…」可点
      if (randomBtn) {
        var randomRunning = promptBusy && promptKind === "random";
        randomBtn.textContent = randomRunning ? "取消随机生成提示词" : "随机生成提示词";
        randomBtn.disabled = running || !!submitting || (promptBusy && !randomRunning);
      }
      if (optimizeBtn) {
        var optimizeRunning = promptBusy && promptKind === "optimize";
        optimizeBtn.textContent = optimizeRunning ? "取消提示词优化" : "提示词优化";
        optimizeBtn.disabled = running || !!submitting || (promptBusy && !optimizeRunning) || (roleNameMissing && !optimizeRunning);
      }
    }
    function imgDecodeBlob(encoded, mime) {
      var content = atob(encoded);
      var bytes = new Uint8Array(content.length);
      for (var i = 0; i < content.length; i += 1) { bytes[i] = content.charCodeAt(i); }
      return URL.createObjectURL(new Blob([bytes], { type: mime || "image/png" }));
    }
    async function imgFetchTrialResult(job) {
      try {
        var count = Math.max(1, Number(job.chunks || 1));
        var chunks = [];
        for (var index = 0; index < count; index += 1) {
          var part = await enqueueQuery("img_trial_result", { job_id: job.id, index: index });
          if (!part || !part.success || typeof part.data !== "string") {
            throw new Error((part && part.error) || "图片读取失败");
          }
          chunks.push(part.data);
        }
        // 2026-12-24：重制成功时历史记录仍是旧图 job_id（新图覆盖老图），预览/保存/删除都指向它
        imgShowPreview(imgDecodeBlob(chunks.join(""), job.mime || "image/png"), job.history_job_id || job.id);
        // 2026-12-25：后端已同步聊天账本媒体引用；清前端缓存并重绘聊天窗口，让聊天里的图也变新图
        if (Array.isArray(job.replaced_message_ids) && job.replaced_message_ids.length
            && typeof window.__maiknockInvalidateMessageMedia === "function") {
          window.__maiknockInvalidateMessageMedia(job.replaced_message_ids);
        }
        // D-14：重制成功即退出重制模式（下次点绘图走普通新增，不继续覆盖同一条记录）
        if (imgTrial.remakeJobId) { imgClearRemakeState(); }
        imgMessage("生成完成。");
        imgRefreshHistory(true);   // 2026-12-20：产出图片后自动刷新生图记录并选中这条
      } catch (error) {
        imgMessage("读取图片失败：" + (error && error.message ? error.message : error), true);
      } finally {
        imgElapsedStop();
        imgSyncTrialControls();
      }
    }
    function imgSchedulePoll() {
      clearTimeout(imgTrial.pollTimer);
      imgTrial.pollTimer = setTimeout(imgPollTrial, 1000);
    }
    function imgAcceptJob(job) {
      imgTrial.jobId = job.id || "";
      imgTrial.running = job.state === "running";
      imgShowPromptRecord(job);
      if (imgTrial.running) {
        imgElapsedStart();
        // 2026-12-30：去掉状态行的重复计时（秒数只在上方按钮行的「已执行 N 秒」显示）
        imgMessage("正在生成，请稍候…");
        imgSchedulePoll();
      } else if (job.state === "ready") {
        imgMessage("生成完成，正在读取图片…");
        imgFetchTrialResult(job);
      } else if (job.state === "failed") {
        imgElapsedStop();
        imgMessage(job.error || "绘图失败，请检查模型配置。", true);
      } else if (job.state === "cancelled") {
        imgElapsedStop();
        imgMessage("已停止等待；服务商已开始的请求可能仍会消耗额度。");
      } else {
        imgElapsedStop();
      }
      imgSyncTrialControls();
    }
    async function imgPollTrial() {
      if (!imgTrial.jobId) { return; }
      try {
        var result = await enqueueQuery("img_trial_status", { job_id: imgTrial.jobId });
        if (!result || !result.success) { throw new Error((result && result.error) || "状态读取失败"); }
        var job = result.job || {};
        if (job.state === "running") {
          imgTrial.running = true;
          imgMessage("正在生成，请稍候…");
          imgSyncTrialControls();
          imgSchedulePoll();
          return;
        }
        imgAcceptJob(job);
      } catch (error) {
        imgTrial.running = false;
        imgElapsedStop();
        imgSyncTrialControls();
        imgMessage("读取绘图状态失败：" + (error && error.message ? error.message : error), true);
      }
    }
    async function imgStartTrial(optimize, fromChat) {
      if (!imgState.loaded) { imgLoad(); imgMessage("模型配置尚未加载，正在重新加载…"); return; }
      if (imgTrial.running) { return; }
      var promptEl = $("img-prompt");
      var prompt = promptEl ? promptEl.value.trim() : "";
      if (!prompt) { imgMessage("请先填写想画什么。", true); if (promptEl) { promptEl.focus(); } return; }
      // 2026-12-30 图生图：参考图模式（手加参考图）—— 性别 / 年龄 / 添加角色全部抛开（后端也不参考）
      var refMode = imgRefMode();
      var refPick = refMode ? imgCollectRefUploads() : { ids: [], error: "" };
      if (refMode && refPick.error) { imgMessage(refPick.error, true); return; }
      // 2026-12-30：角色栏代码层校验（未选造型 / 没填名字 / 重名先拦下，不出图、不调 LLM）
      var rolePick = refMode ? { characters: [], error: "" } : imgRoleCollect();
      if (rolePick.error) { imgMessage(rolePick.error, true); return; }
      var hasRoles = !refMode && rolePick.characters.length > 0;
      var roleJson = hasRoles ? JSON.stringify(rolePick.characters) : "";
      var langEl = document.querySelector('input[name="img-prompt-language"]:checked');
      var styleEl = document.querySelector('input[name="img-prompt-style"]:checked');
      var modelEl = $("img-default-model");
      var request = {
        prompt: prompt,
        // 2026-12-25：直接带上当前「使用模型（主模型）」下拉框的值，避免自动保存延迟时仍走旧默认模型
        model_id: modelEl ? String(modelEl.value || "") : "",
        size: "",
        optimize_prompt: !!optimize,
        prompt_language: langEl ? langEl.value : "en",
        prompt_style: styleEl ? styleEl.value : (imgState.promptStyle || "sfw"),
        // 2026-12-30：有角色标签或参考图模式时，隐藏的性别/年龄不参与生图
        prompt_gender: (refMode || hasRoles) ? "" : (imgState.promptGender || ""),
        prompt_age: (refMode || hasRoles) ? "" : (imgState.promptAge || ""),
        wait_seconds: imgState.consoleWaitSeconds == null ? null : imgState.consoleWaitSeconds
      };
      // 2026-12-24：重制模式 → 生成完成后用新图覆盖目标图片的历史记录
      if (imgTrial.remakeJobId) { request.replace_job_id = imgTrial.remakeJobId; }
      var requestId = imgRequestId();
      imgSyncTrialControls(true);
      imgElapsedStart();
      imgMessage("正在提交绘图任务…");
      if (refMode) { imgCheckRefModelSupport(); }
      try {
        var startArgs = { payload: JSON.stringify(request), request_id: requestId };
        // 角色栏数据单独传（不放进每秒轮询的任务快照，避免轮询载荷过大）
        if (hasRoles) { startArgs.characters = roleJson; }
        // 2026-12-30 图生图：参考图模式的临时上传 id（顺序 = 第 1 张为主参考图）
        if (refMode && refPick.ids.length) { startArgs.reference_uploads = JSON.stringify(refPick.ids); }
        // 2027-01-01：聊天图片放大窗发起的重制 ⇒ 成功后补跑一次私人造型更新
        if (fromChat && imgTrial.remakeJobId) { startArgs.from_chat = true; }
        var result = await enqueueAction("img_trial_start", startArgs);
        if (!result || !result.success) { throw new Error((result && result.error) || "启动绘图失败"); }
        imgAcceptJob(result.job || {});
      } catch (error) {
        imgTrial.running = false; imgTrial.jobId = "";
        imgElapsedStop();
        var errText = String((error && error.message) || error || "");
        // D-16：重制目标已被删除 → 退出重制模式，不卡在「开始重制」反复报同一错
        if (imgTrial.remakeJobId && (errText.indexOf("不存在") >= 0 || errText.indexOf("重新选择图片") >= 0)) {
          imgClearRemakeState();
        }
        imgSyncTrialControls();
        imgMessage("启动绘图失败：" + errText, true);
      }
    }
    async function imgCancelTrial() {
      if (!imgTrial.jobId || imgTrial.cancelling) { return; }
      imgTrial.cancelling = true;
      imgSyncTrialControls();
      try {
        var result = await enqueueAction("img_trial_cancel", { job_id: imgTrial.jobId });
        if (result && result.success && result.job) { imgAcceptJob(result.job); }
        else { imgTrial.running = false; imgElapsedStop(); imgMessage((result && result.error) || "停止绘图失败", true); }
      } catch (error) {
        imgTrial.running = false;
        imgElapsedStop();
        imgMessage("停止绘图失败：" + (error && error.message ? error.message : error), true);
      } finally {
        imgTrial.cancelling = false;
        imgSyncTrialControls();
      }
    }
    var startBtn = $("img-start");
    if (startBtn) {
      startBtn.onclick = function () {
        if (imgTrial.running) { imgCancelTrial(); return; }
        imgStartTrial(false);
      };
    }
    // 2026-12-22：写提示词与生图解耦——随机生成提示词（词表随机 + LLM 润色）、提示词优化各自独立
    function imgPromptOptions() {
      var genderEl = $("img-console-gender");
      var ageEl = $("img-console-age");
      var langEl = document.querySelector('input[name="img-prompt-language"]:checked');
      var styleEl = document.querySelector('input[name="img-prompt-style"]:checked');
      return {
        gender: genderEl ? genderEl.value : "",
        age: ageEl ? ageEl.value : "",
        prompt_style: styleEl ? styleEl.value : "sfw",
        prompt_language: langEl ? langEl.value : "en"
      };
    }
    function imgSetPromptBusy(busy, kind) {
      imgState.promptBusy = !!busy;
      imgState.promptKind = imgState.promptBusy ? String(kind || "") : "";
      if (imgState.promptBusy) { imgElapsedStart(); } else { imgElapsedStop(); }
      imgSyncTrialControls();
    }
    // 2026-12-30：取消正在跑的「提示词优化 / 随机生成提示词」——
    // 立即恢复按钮与计时、通知后端取消后台任务（runLlmJob 下一个轮询点退出等待）。
    function imgCancelPromptJob() {
      var token = imgState.promptToken;
      if (!token || !imgState.promptBusy) { return; }
      var label = imgState.promptKind === "random" ? "随机生成提示词" : "提示词优化";
      token.cancelled = true;
      imgState.promptToken = null;
      imgSetPromptBusy(false);
      if (token.jobId) {
        try {
          Promise.resolve(enqueueAction("llm_job_cancel", { job_id: token.jobId })).catch(function () {});
        } catch (error) { /* 取消失败不阻塞界面恢复 */ }
      }
      imgMessage("已取消" + label + "。");
    }
    var randomPromptBtn = $("img-random-prompt");
    if (randomPromptBtn) {
      randomPromptBtn.onclick = function () {
        // 2026-12-30：正在跑的就是「随机生成提示词」→ 再点一次=取消操作
        if (imgState.promptBusy && imgState.promptKind === "random") { imgCancelPromptJob(); return; }
        if (imgState.promptBusy || imgTrial.running) { return; }
        var promptEl = $("img-prompt");
        var token = { cancelled: false, jobId: "" };
        imgState.promptToken = token;
        imgSetPromptBusy(true, "random");
        imgMessage("正在从词表随机并交给 LLM 润色，请稍候…");
        // 2026-12-30 图生图：随机生成提示词不喂图、不管图（固定代码随机抽取）；
        // 2027-01-02 W-05：参考图模式或角色栏模式下，隐藏的性别 / 年龄都不参与
        var randomArgs = imgPromptOptions();
        if (imgRefMode() || imgRoleTagCount() > 0) { randomArgs.gender = ""; randomArgs.age = ""; }
        runLlmJob("img_random_prompt", randomArgs, token).then(function (res) {
          if (!res || !res.success) { throw new Error((res && res.error) || "随机生成失败"); }
          if (promptEl) { promptEl.value = String(res.prompt || ""); }
          if (res.optimized === false) {
            imgMessage("已从词表随机（LLM 润色失败，填入的是词表原词）：" + String(res.warning || ""), true);
          } else {
            imgMessage("已生成随机提示词并完成润色。");
          }
        }).catch(function (error) {
          if (error && error.cancelled) { return; }   // 用户已取消：由 imgCancelPromptJob 提示并恢复界面
          imgMessage("随机生成失败：" + (error && error.message ? error.message : error), true);
        }).then(function () {
          if (imgState.promptToken === token) {
            imgState.promptToken = null;
            imgSetPromptBusy(false);
          }
        });
      };
    }
    var optimizePromptBtn = $("img-optimize-prompt");
    if (optimizePromptBtn) {
      optimizePromptBtn.onclick = function () {
        // 2026-12-30：正在跑的就是「提示词优化」→ 再点一次=取消操作
        if (imgState.promptBusy && imgState.promptKind === "optimize") { imgCancelPromptJob(); return; }
        if (imgState.promptBusy || imgTrial.running) { return; }
        var promptEl = $("img-prompt");
        var text = promptEl ? promptEl.value.trim() : "";
        if (!text) { imgMessage("请先填写想画什么。", true); if (promptEl) { promptEl.focus(); } return; }
        // 2026-12-30 图生图：参考图模式 —— 把参考图一起喂给 LLM（多模态，按图生图方向优化）；
        // 不锁性别 / 年龄 / 角色（隐藏的档位不参与优化）
        var refMode = imgRefMode();
        var refPick = refMode ? imgCollectRefUploads() : { ids: [], error: "" };
        if (refMode && refPick.error) { imgMessage(refPick.error, true); return; }
        // 2026-12-30：角色栏代码层校验（未选造型 / 没填名字 / 重名先拦下，不调 LLM）
        var rolePick = refMode ? { characters: [], error: "" } : imgRoleCollect();
        if (rolePick.error) { imgMessage(rolePick.error, true); return; }
        var hasRoles = !refMode && rolePick.characters.length > 0;
        var modelEl = $("img-default-model");
        var opts = imgPromptOptions();
        // 注意参数名：img_optimize_prompt 声明的是 prompt_gender / prompt_age（img_random_prompt 才是 gender / age）
        var payload = {
          prompt: text,
          prompt_language: opts.prompt_language,
          prompt_style: opts.prompt_style,
          // 2026-12-30：有角色标签或参考图模式时，隐藏的性别/年龄不参与提示词优化
          prompt_gender: (refMode || hasRoles) ? "" : opts.gender,
          prompt_age: (refMode || hasRoles) ? "" : opts.age,
          model_id: modelEl ? modelEl.value : ""
        };
        if (hasRoles) { payload.characters = JSON.stringify(rolePick.characters); }
        if (refMode && refPick.ids.length) {
          payload.reference_uploads = JSON.stringify(refPick.ids);
          imgCheckRefModelSupport();
        }
        var token = { cancelled: false, jobId: "" };
        imgState.promptToken = token;
        imgSetPromptBusy(true, "optimize");
        imgMessage("正在优化提示词，请稍候…");
        runLlmJob("img_optimize_prompt", payload, token).then(function (res) {
          if (!res || !res.success) { throw new Error((res && res.error) || "提示词优化失败"); }
          if (promptEl) { promptEl.value = String(res.prompt || ""); }
          imgMessage("提示词优化完成。");
        }).catch(function (error) {
          if (error && error.cancelled) { return; }   // 用户已取消：由 imgCancelPromptJob 提示并恢复界面
          imgMessage("提示词优化失败：" + (error && error.message ? error.message : error), true);
        }).then(function () {
          if (imgState.promptToken === token) {
            imgState.promptToken = null;
            imgSetPromptBusy(false);
          }
        });
      };
    }

    // ── 生图记录：列表 + 选中读图 ──────────────────────────────
    async function imgFetchHistoryImage(item) {
      var size = Number(item.image_size || 0);
      var chunkBytes = 180000;
      var count = Math.max(1, Math.ceil(size / chunkBytes));
      var chunks = [];
      for (var index = 0; index < count; index += 1) {
        var part = await enqueueQuery("img_trial_history_result", { job_id: item.job_id, index: index });
        if (!part || !part.success || typeof part.data !== "string" || part.data.length > 240000) {
          throw new Error((part && part.error) || "历史图片读取失败");
        }
        chunks.push(part.data);
      }
      return imgDecodeBlob(chunks.join(""), item.image_mime || "image/png");
    }
    // 2026-12-24：来源列只显示真名，绝不露出 Bot1 /「聊天流」这类内部代号。
    // 2026-12-28：来源 Bot 的身份一律用 bot_id（宿主 registry 的全局唯一 id）；
    //   「人设名-实例名」只是显示标签（同名/改名都不影响筛选，标签由后端按当前名字实时给）。
    // 2026-12-30：Bot 改名后「来源Bot」下拉框必须跟着变（与「Bot 的生图模型使用情况」
    //   同一口径：角色名-实例名）；任何情况下都不把 32 位 bot_id 露给用户。
    var imgHistoryBotLabels = {};
    function imgIsRawBotId(v) {
      return /^[0-9a-f]{32}$/i.test(String(v || "").trim());
    }
    function imgHistoryBotName(it) {
      var bid = String((it && it.bot_id) || "").trim();
      if (bid && imgHistoryBotLabels[bid]) { return imgHistoryBotLabels[bid]; }
      var b = String((it && it.source_bot) || "").trim();
      if (!b || b === "控制台") { return "控制台"; }
      if (b === "Bot1") { return "麦麦一号"; }
      if (b === "Bot2") { return "麦麦二号"; }
      if (imgIsRawBotId(b)) { return "未知 Bot"; }
      return b;
    }
    function imgHistoryChatName(it) {
      var c = String((it && it.source_chat) || "").trim();
      if (!c || c === "Bot1与爸爸的聊天流" || c.indexOf(" ⇄ ") >= 0) { return "爸爸"; }
      return c;
    }
    function imgModelDisplayName(modelId) {
      var id = String(modelId || "").trim();
      if (!id) { return ""; }
      var items = imgState.items || [];
      for (var i = 0; i < items.length; i += 1) {
        if (items[i] && String(items[i].id) === id) { return imgModelTitle(items[i], i); }
      }
      return id;
    }
    // 2026-12-25：来源聊天里的 Bot 展示与来源 Bot 同格式（「名字-实例」，如 伊伊-麦麦一号），用户角色名保持原样
    function imgHistoryChatLabel(rawChat, botNames) {
      var c = String(rawChat || "").trim();
      if (!c) { return ""; }
      var names = botNames || [];
      for (var i = 0; i < names.length; i += 1) {
        var bn = names[i];
        if (bn && bn !== "控制台" && bn.indexOf("-") > 0 && bn.split("-")[0] === c) { return bn; }
      }
      return c;
    }
    function imgSyncHistoryFilters(result) {
      var sources = (result && result.sources) || {};
      var rawLabels = (sources.bot_labels && typeof sources.bot_labels === "object") ? sources.bot_labels : {};
      var rawSnap = (sources.bot_names && typeof sources.bot_names === "object") ? sources.bot_names : {};
      // 2026-12-30：显示名表 = 实时标签（bot_labels，与「Bot 的生图模型使用情况」同源）优先，
      //   写入时快照（bot_names）兜底；原始 32 位 bot_id / 空值一律不认，界面上绝不露出 bot_id。
      var labels = {};
      Object.keys(rawSnap).forEach(function (k) {
        var v = String(rawSnap[k] || "").trim();
        if (k && v && v !== k && !imgIsRawBotId(v)) { labels[k] = v; }
      });
      Object.keys(rawLabels).forEach(function (k) {
        var v = String(rawLabels[k] || "").trim();
        if (k && v && !imgIsRawBotId(v)) { labels[k] = v; }
      });
      imgHistoryBotLabels = labels;
      // 选项值 = bot_id（控制台 = __console__），显示文字 = 后端给的当前「角色名-实例名」。
      // 两个 Bot 重名时会出现两个同名选项（值不同，后端照样分得清）。
      var botKeys = (Array.isArray(sources.bots) ? sources.bots : []).map(function (v) {
        return String(v || "");
      }).filter(function (v, i, arr) { return v && arr.indexOf(v) === i; });
      function imgHistoryBotLabel(key) {
        var lb = String(labels[key] || "").trim();
        if (lb && !imgIsRawBotId(lb)) { return lb; }
        if (key === "__console__") { return "控制台"; }
        if (key.indexOf("legacy:") === 0) {
          var legacy = String(key.slice(7) || "").trim();
          return (legacy && !imgIsRawBotId(legacy)) ? legacy : "历史来源";
        }
        return "未知 Bot";
      }
      var botLabels = botKeys.map(imgHistoryBotLabel);
      var botEl = $("img-history-bot");
      var chatEl = $("img-history-chat");
      if (botEl) {
        var prevBot = botEl.value;
        botEl.replaceChildren();
        var allBot = document.createElement("option");
        allBot.value = ""; allBot.textContent = "全部"; botEl.append(allBot);
        botKeys.forEach(function (key, idx) {
          var opt = document.createElement("option");
          opt.value = key; opt.textContent = botLabels[idx]; botEl.append(opt);
        });
        botEl.value = Array.prototype.some.call(botEl.options, function (o) { return o.value === prevBot; }) ? prevBot : "";
      }
      if (chatEl) {
        var curBot = botEl ? botEl.value : "";
        var prevChat = chatEl.value;
        var rawChats = [];
        if (curBot !== "__console__") {
          // 选了具体来源 Bot 时，只列该 Bot 真实聊过的目标（不把别的 Bot 的对象或它自己塞进来）
          var allRaw = (Array.isArray(sources.chats) ? sources.chats : []).map(function (v) {
            return String(v || "").trim();
          }).filter(function (v) { return v && v !== "控制台"; });
          if (curBot) {
            if (sources.by_bot && Array.isArray(sources.by_bot[curBot])) {
              rawChats = sources.by_bot[curBot];
            } else {
              var curLabel = imgHistoryBotLabel(curBot);
              var roleName = curLabel.indexOf("-") > 0 ? curLabel.split("-")[0] : "";
              rawChats = allRaw.filter(function (c) { return c !== curLabel && c !== roleName; });
            }
          } else {
            rawChats = allRaw;
          }
          rawChats = rawChats.filter(function (v, i, arr) { return v && arr.indexOf(v) === i; });
        }
        chatEl.replaceChildren();
        var allChat = document.createElement("option");
        allChat.value = ""; allChat.textContent = "全部"; chatEl.append(allChat);
        rawChats.forEach(function (val) {
          var opt = document.createElement("option");
          opt.value = val;
          opt.textContent = imgHistoryChatLabel(val, botLabels);
          chatEl.append(opt);
        });
        chatEl.value = (curBot !== "__console__" && Array.prototype.some.call(chatEl.options, function (o) { return o.value === prevChat; })) ? prevChat : "";
        // 来源 Bot 选「控制台」→ 来源聊天自动回「全部」并置灰（控制台图不属于任何聊天流）
        chatEl.disabled = (curBot === "__console__");
      }
    }
    // 2026-12-26：来源下拉框（Bot / 聊天）只在来源集合真的变了才重建——
    // 之前 4s 静默轮询每拍都 replaceChildren 一遍，用户正展开的下拉框会被冲掉。
    function imgHistorySourcesSig(result) {
      var sources = (result && result.sources) || {};
      var parts = [];
      var labels = (sources.bot_labels && typeof sources.bot_labels === "object") ? sources.bot_labels : {};
      var snap = (sources.bot_names && typeof sources.bot_names === "object") ? sources.bot_names : {};
      (Array.isArray(sources.bots) ? sources.bots : []).forEach(function (v) {
        parts.push("b:" + String(v) + "=" + String(labels[String(v)] || snap[String(v)] || ""));
      });
      (Array.isArray(sources.chats) ? sources.chats : []).forEach(function (v) { parts.push("c:" + String(v)); });
      var byBot = sources.by_bot && typeof sources.by_bot === "object" ? sources.by_bot : {};
      Object.keys(byBot).sort().forEach(function (k) {
        parts.push("B:" + k + "=" + (Array.isArray(byBot[k]) ? byBot[k].join(",") : ""));
      });
      return parts.join("|");
    }
    async function imgRefreshHistory(preferCurrent, silent) {
      var sel = $("img-history-select");
      if (!sel) { return; }
      // 2026-12-26：静默轮询期间上一次查询还没回来就直接跳过，
      // 避免慢接口（生图历史库 65MB）叠出多个在途请求互相挤占串行队列。
      if (silent && imgTrial.historyInflight) { return; }
      imgTrial.historyInflight = true;
      var botSel = $("img-history-bot");
      var chatSel = $("img-history-chat");
      var sourceBot = botSel ? botSel.value : "";
      var sourceChat = sourceBot === "__console__" ? "" : (chatSel ? chatSel.value : "");
      try {
        // 2026-12-25 D-03：来源筛选直接交给后端 SQL 全表过滤（不再只筛前端拿到的 100 条）；
        // 只选来源 Bot 时不传 source_chat（无条件）、只选来源聊天时不传 source_bot（互斥无条件）。
        // 2026-12-28：来源 Bot 传 bot_id（不再传名字 source_bot）。
        var qArgs = { limit: 500 };
        if (sourceBot) { qArgs.bot_id = sourceBot; }
        if (sourceChat) { qArgs.source_chat = sourceChat; }
        var result = await enqueueQuery("img_trial_history", qArgs);
        if (!result || !result.success || !Array.isArray(result.items)) {
          throw new Error((result && result.error) || "历史记录读取失败");
        }
        // 2026-12-26：非静默（用户切筛选 / 产出图片后）照旧无条件重建来源下拉框；
        // 静默轮询只在来源集合指纹变了才重建，其余拍直接跳过 DOM 重建。
        var srcSig = imgHistorySourcesSig(result);
        if (!silent || srcSig !== imgTrial.sourcesSig) {
          imgSyncHistoryFilters(result);
          imgTrial.sourcesSig = srcSig;
        }
        var items = result.items;
        // 2026-12-20：自动刷新（无「刷新记录」按钮）——轮询时记录列表没变就不重建下拉框
        var sig = sourceBot + "|" + sourceChat + "|" + items.map(function (it) { return it.job_id; }).join("|");
        if (silent && sig === imgTrial.historySig) { return; }
        imgTrial.historySig = sig;
        var previous = sel.value;
        sel.replaceChildren();
        var placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = items.length ? "选择一条生图记录…" : "暂无生图记录";
        sel.append(placeholder);
        items.forEach(function (item) {
          var date = item.created_at ? new Date(item.created_at * 1000).toLocaleString() : "未知时间";
          var raw = String(item.original_prompt || "").replace(/\s+/g, " ");
          var prompt = raw.length > 40 ? raw.slice(0, 40) + "…" : raw;
          var option = document.createElement("option");
          option.value = item.job_id;
          option.textContent = date + " · " + prompt;
          // 2026-12-30：搜索框按「最终提示词」过滤生图记录（98-tail.js 的 wx-select 过滤读这个属性，不显示在选项文字里）
          option.setAttribute("data-wx-search", String(item.final_prompt || ""));
          option.title = date + " · " + raw
            + " · 来自 " + imgHistoryBotName(item)
            + " / " + imgHistoryChatName(item);
          sel.append(option);
        });
        var preferId = imgTrial.previewJobId || imgTrial.jobId;
        if (preferCurrent && preferId
            && Array.prototype.some.call(sel.options, function (o) { return o.value === preferId; })) {
          sel.value = preferId;
        } else if (previous && Array.prototype.some.call(sel.options, function (o) { return o.value === previous; })) {
          sel.value = previous;
        } else {
          // 2026-12-20：默认不选中任何记录（停在「选择一条生图记录…」占位项），两段提示词也不显示
          sel.value = "";
        }
        // 2026-12-20：下拉框当前选中的记录 → 同步显示它的两段提示词
        var current = null;
        for (var ci = 0; ci < items.length; ci += 1) {
          if (items[ci].job_id === sel.value) { current = items[ci]; break; }
        }
        // 2026-12-24：筛选后当前记录不在结果里，预览、状态栏与提示词一起清空，避免挂着上一张图
        if (!preferCurrent && (!current || current.job_id !== previous)) {
          imgShowPreview("");
          imgMessage("");
        }
        imgShowPromptRecord(current);
      } catch (error) {
        imgShowPromptRecord(null);
        sel.replaceChildren();
        var failed = document.createElement("option");
        failed.value = "";
        failed.textContent = "读取失败：" + (error && error.message ? error.message : error);
        sel.append(failed);
      } finally {
        // 2026-12-26：无论成功 / 失败 / 提前 return 都放行下一拍轮询
        imgTrial.historyInflight = false;
      }
    }
    // 2026-12-25：切来源 Bot 时来源聊天重置为「全部」再查；切来源聊天时保留已选来源 Bot 条件
    var botFilterEl = $("img-history-bot");
    var chatFilterEl = $("img-history-chat");
    if (botFilterEl) {
      botFilterEl.onchange = function () {
        if (chatFilterEl) { chatFilterEl.value = ""; }
        imgRefreshHistory(false, false);
      };
    }
    if (chatFilterEl) {
      chatFilterEl.onchange = function () { imgRefreshHistory(false, false); };
    }
    var historySel = $("img-history-select");
    if (historySel) {
      historySel.onchange = async function () {
        var jobId = historySel.value;
        if (!jobId) { imgShowPreview(""); imgMessage(""); imgShowPromptRecord(null); return; }
        try {
          var meta = await enqueueQuery("img_trial_history_item", { job_id: jobId });
          if (!meta || !meta.success || !meta.item) { throw new Error((meta && meta.error) || "记录读取失败"); }
          var item = meta.item;
          imgShowPromptRecord(item);
          if (item.state !== "ready" || !(item.image_size > 0)) {
            imgShowPreview("");
            imgMessage("这条记录没有可预览的图片：" + (item.error || item.state || ""), true);
            return;
          }
          imgShowPreview(await imgFetchHistoryImage(item), item.job_id);
          imgMessage("已加载历史记录" + (item.model_id ? "：" + imgModelDisplayName(item.model_id) : "") + (item.size ? " · " + item.size : ""));
        } catch (error) {
          imgMessage("读取历史图片失败：" + (error && error.message ? error.message : error), true);
        }
      };
    }
    // 2026-12-20：删除「刷新记录」按钮 —— 改为自动刷新：产出图片后、删除后、切回图片页时，
    // 以及图片页可见期间每 4 秒静默比对一次（记录没变不重建下拉框，聊天里产出的图也会自动出现）。
    window.__imgTabRefreshHistory = function () { imgRefreshHistory(false, true); };
    setInterval(function () {
      var box = $("settings-image");
      if (!box || box.hidden || document.hidden || !imgState.loaded || imgTrial.running) { return; }
      imgRefreshHistory(false, true);
    }, 4000);

    // ── 预览区：点图放大 + 保存图片 / 删除图片（2026-12-20）────────
    // 放大复用消息窗口的 openImageViewer，但隐藏「保存图片」「复制提示词」并关闭翻页
    // （外面已经有保存/删除按钮，不需要两套；预览图也不属于聊天窗口的翻页序列）。
    var previewImg = $("img-preview");
    if (previewImg) {
      previewImg.onclick = function () {
        if (!imgTrial.imageUrl) { return; }
        openImageViewer(previewImg, { hideActions: true, noNav: true, allowBlob: true });
      };
    }
    function imgSleep(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }
    async function imgSavePreviewImage() {
      var jobId = imgTrial.previewJobId;
      if (!jobId) { imgMessage("当前没有可保存的图片。", true); return; }
      var btn = $("trial-image-save");
      if (btn) { btn.disabled = true; }
      try {
        // 2026-12-20：不替用户决定保存路径 —— 后端弹系统「另存为」窗口（后台线程），
        // 页面轮询结果（宿主页面 action 有 11 秒硬超时，不能同步等用户选完）。
        var result = await enqueueAction("img_trial_save_image", { job_id: jobId, choose: true });
        if (!result || !result.success) { throw new Error((result && result.error) || "保存失败"); }
        if (!result.pending) {
          if (result.path) { imgMessage("图片已保存到：" + result.path); }
          return;
        }
        var dialogId = result.dialog_id || "";
        imgMessage("请在弹出的窗口中选择保存位置…");
        var deadline = Date.now() + 200000;
        var dialog = null;
        while (Date.now() < deadline) {
          await imgSleep(500);
          var status = await enqueueQuery("img_trial_save_status", { dialog_id: dialogId });
          if (!status || !status.success || !status.dialog) {
            throw new Error((status && status.error) || "读取保存结果失败");
          }
          dialog = status.dialog;
          if (dialog.state !== "pending") { break; }
        }
        if (!dialog || dialog.state === "pending") { throw new Error("保存窗口等待超时"); }
        if (dialog.state === "done") { imgMessage("图片已保存到：" + dialog.path); }
        else if (dialog.state === "cancelled") { imgMessage("已取消保存。"); }
        else { throw new Error(dialog.error || "保存失败"); }
      } catch (error) {
        imgMessage("保存失败：" + (error && error.message ? error.message : error), true);
      } finally {
        if (btn) { btn.disabled = false; }
      }
    }
    async function imgDeletePreviewImage() {
      var jobId = imgTrial.previewJobId;
      if (!jobId) { imgMessage("当前没有可删除的图片。", true); return; }
      var btn = $("trial-image-delete");
      if (btn) { btn.disabled = true; }
      try {
        var result = await enqueueAction("img_trial_delete_image", { job_id: jobId });
        if (!result || !result.success) { throw new Error((result && result.error) || "删除失败"); }
        imgShowPreview("");
        // 2026-12-30：来自 Bot 的图在聊天室也有气泡（后端同一张图一起撤下）
        var chatRemoved = Number(result.chat_removed || 0);
        imgMessage(chatRemoved > 0 ? "图片已删除，聊天室里的图片气泡也一起删掉了。" : "图片已删除。");
        await imgRefreshHistory();
      } catch (error) {
        imgMessage("删除失败：" + (error && error.message ? error.message : error), true);
      } finally {
        if (btn) { btn.disabled = false; }
      }
    }
    // ── 重制图片（2026-12-24）：把当前预览图的最终提示词带回输入框并进入重制模式 ──
    async function imgBeginRemake() {
      if (imgTrial.running || imgTrial.cancelling || imgState.promptBusy) {
        imgMessage("当前正在生成或处理提示词，请稍后再重制。", true);
        return;
      }
      var jobId = imgTrial.previewJobId;
      if (!jobId) { imgMessage("当前没有可重制的图片。", true); return; }
      var finalPrompt = "";
      var recordModelId = "";
      try {
        var meta = await enqueueQuery("img_trial_history_item", { job_id: jobId });
        if (meta && meta.success && meta.item) {
          finalPrompt = String(meta.item.final_prompt || "");
          recordModelId = String(meta.item.model_id || "").trim();
        }
      } catch (error) { finalPrompt = ""; }
      if (!finalPrompt) {
        var finalEl = $("img-final-prompt");
        finalPrompt = finalEl ? String(finalEl.value || "") : "";
      }
      if (!finalPrompt) { imgMessage("这张图片没有最终提示词，无法重制。", true); return; }
      if (imgTrial.previewJobId !== jobId) { return; }   // 等待期间预览已切换
      var promptEl = $("img-prompt");
      // D-26：首次进入重制前备份用户原提示词；重复换图重制不覆盖最初草稿
      if (!imgTrial.remakeJobId) {
        imgTrial.remakeBackupPrompt = promptEl ? String(promptEl.value || "") : "";
        imgTrial.remakeBackupModel = imgState.defaults ? String(imgState.defaults.default_txt2img_model || "") : "";
      }
      if (finalPrompt.length > 8000) {
        finalPrompt = finalPrompt.slice(0, 8000);
        imgMessage("提示词超过 8000 字，已截到前 8000 字用于重制。", true);
      }
      imgTrial.remakeJobId = jobId;
      // 2026-12-25：重制时把「使用模型（主模型）」切回这张图原来使用的模型
      var modelSwitched = false;
      var modelMissing = "";
      var defaultModelEl = $("img-default-model");
      if (recordModelId && defaultModelEl) {
        var hasModelOption = Array.prototype.some.call(defaultModelEl.options, function (opt) {
          return opt.value === recordModelId;
        });
        if (hasModelOption) {
          if (defaultModelEl.value !== recordModelId) { defaultModelEl.value = recordModelId; }
          if (imgState.defaults && imgState.defaults.default_txt2img_model !== recordModelId) {
            imgState.defaults.default_txt2img_model = recordModelId;
            imgChanged();
          }
          modelSwitched = true;
        } else {
          modelMissing = "原图模型（" + recordModelId + "）已不在模型列表中，保持当前模型。";
        }
      }
      if (promptEl) {
        promptEl.value = finalPrompt;
        if (promptEl.scrollIntoView) { promptEl.scrollIntoView({ behavior: "smooth", block: "center" }); }
        try { promptEl.focus({ preventScroll: true }); } catch (e) { promptEl.focus(); }
      }
      imgSyncTrialControls();
      // 2026-12-30 图生图：重制模式切回原模型后，参考图模式的支持提示同步刷新
      if (imgRefMode()) { imgCheckRefModelSupport(); }
      var modelTip = modelSwitched ? ("模型已切换为「" + imgModelDisplayName(recordModelId) + "」") : modelMissing;
      imgMessage("已进入重制模式" + (modelTip ? "：" + modelTip : "") + "；修改提示词后点击「开始重制」，新图会覆盖原图（点「退出重制」会还原你原来的提示词和模型）。");
    }
    function imgCancelRemake() {
      var bakPrompt = imgTrial.remakeBackupPrompt;
      var bakModel = imgTrial.remakeBackupModel;
      imgClearRemakeState();
      var promptEl = $("img-prompt");
      if (promptEl) { promptEl.value = bakPrompt != null ? bakPrompt : ""; }
      // D-15：取消重制还原进入重制前的默认模型（并保存还原，避免下次绘图仍用错模型）
      var defaultModelEl = $("img-default-model");
      if (bakModel && defaultModelEl && imgState.defaults) {
        var exists = Array.prototype.some.call(defaultModelEl.options, function (opt) {
          return opt.value === bakModel;
        });
        if (exists && imgState.defaults.default_txt2img_model !== bakModel) {
          defaultModelEl.value = bakModel;
          imgState.defaults.default_txt2img_model = bakModel;
          imgChanged();
        }
      }
      imgSyncTrialControls();
      imgMessage("已取消重制" + (bakPrompt != null ? "，已还原你原来的提示词" : "") + "。");
    }
    var saveImgBtn = $("trial-image-save");
    if (saveImgBtn) { saveImgBtn.onclick = function () { imgSavePreviewImage(); }; }
    var remakeImgBtn = $("trial-image-remake");
    if (remakeImgBtn) { remakeImgBtn.onclick = function () { imgBeginRemake(); }; }
    var deleteImgBtn = $("trial-image-delete");
    if (deleteImgBtn) { deleteImgBtn.onclick = function () { imgDeletePreviewImage(); }; }
    var cancelRemakeBtn = $("img-cancel-remake");
    if (cancelRemakeBtn) {
      cancelRemakeBtn.onclick = function () {
        if (imgTrial.running || imgTrial.cancelling || imgState.promptBusy) { return; }
        imgCancelRemake();
      };
    }
    var copyOriginalBtn = $("img-original-prompt-copy");
    if (copyOriginalBtn) { copyOriginalBtn.onclick = function () { imgCopyPrompt("img-original-prompt", copyOriginalBtn); }; }
    var copyFinalBtn = $("img-final-prompt-copy");
    if (copyFinalBtn) { copyFinalBtn.onclick = function () { imgCopyPrompt("img-final-prompt", copyFinalBtn); }; }

    // ── 2027-01-01：聊天图片放大窗「重制图片」────────────────────────
    // 等价于到控制台 图片→快速绘图→生图记录里选中这张图，再依次点它的
    // 「重制图片」「开始重制」；开始前清掉上一次留下的「添加角色」「添加图片」，
    // 避免角色/参考图混进重制请求。
    function imgClearChatRemakeLeftovers() {
      var hadRoles = (imgState.consoleCharacters || []).length > 0;
      var hadRefs = imgRefs().length > 0;
      if (!hadRoles && !hadRefs) { return; }
      if (hadRoles) {
        imgState.consoleCharacters = [];
        imgState.rolePage = 0;
      }
      if (hadRefs) {
        imgState.refImages = [];
        imgState.refPickingIndex = -1;
      }
      imgRenderQuickRefs();
      imgRenderRoleBar();
      // 角色标签会随配置持久化（console_characters）⇒ 清空后照常走自动保存
      if (hadRoles) { imgChanged(); }
    }
    function imgWaitHistoryIdle() {
      return new Promise(function (resolve) {
        var waited = 0;
        (function tick() {
          if (!imgTrial.historyInflight || waited >= 10000) { resolve(); return; }
          waited += 50;
          setTimeout(tick, 50);
        }());
      });
    }
    async function imgSelectHistoryJob(jobId) {
      var sel = $("img-history-select");
      if (!sel) { return; }
      function hasOption() {
        return Array.prototype.some.call(sel.options, function (opt) { return opt.value === jobId; });
      }
      await imgWaitHistoryIdle();
      await imgRefreshHistory(false, false);
      if (!hasOption()) {
        // 当前筛选条件里没有这条记录 ⇒ 清掉来源筛选再刷一次（等同手动切回全部）
        var botSel = $("img-history-bot");
        var chatSel = $("img-history-chat");
        if (botSel) { botSel.value = ""; }
        if (chatSel) { chatSel.value = ""; }
        await imgRefreshHistory(false, false);
      }
      if (hasOption()) { sel.value = jobId; }
    }
    var imgChatRemakeBusy = false;
    window.__imgRemakeFromChat = async function (mediaId) {
      if (imgChatRemakeBusy) { return; }
      imgChatRemakeBusy = true;
      try {
        if (typeof switchPage === "function") { switchPage("settings"); }
        var imageTab = $("settings-tab-image");
        if (imageTab && typeof selectSettingsTab === "function") { selectSettingsTab(imageTab); }
        if (!imgState.loaded) { await imgLoad(); }
        if (!imgState.loaded) { imgMessage("图片配置尚未加载完成，无法重制。", true); return; }
        if (imgTrial.running || imgTrial.cancelling || imgState.promptBusy) {
          imgMessage("当前正在生成或处理提示词，请稍后再重制。", true);
          return;
        }
        var digest = String(mediaId || "").trim().toLowerCase();
        if (!/^[0-9a-f]{64}$/.test(digest)) {
          imgMessage("这张图片没有关联的生图记录，无法重制。", true);
          return;
        }
        imgMessage("正在查找这张图片的生图记录…");
        var found = null;
        try {
          found = await enqueueQuery("img_trial_history_find", { digest: digest });
        } catch (error) {
          imgMessage("查找生图记录失败：" + (error && error.message ? error.message : error), true);
          return;
        }
        if (!found || !found.success || !found.job_id) {
          imgMessage((found && found.error) || "生图记录里找不到这张图片，无法重制。", true);
          return;
        }
        var jobId = String(found.job_id || "");
        imgClearChatRemakeLeftovers();
        try {
          await imgSelectHistoryJob(jobId);
          var meta = await enqueueQuery("img_trial_history_item", { job_id: jobId });
          if (!meta || !meta.success || !meta.item) { throw new Error((meta && meta.error) || "记录读取失败"); }
          var item = meta.item;
          imgShowPromptRecord(item);
          if (item.state !== "ready" || !(item.image_size > 0)) {
            throw new Error("这条记录没有可预览的图片：" + (item.error || item.state || ""));
          }
          imgShowPreview(await imgFetchHistoryImage(item), item.job_id);
        } catch (error) {
          imgMessage("读取历史图片失败：" + (error && error.message ? error.message : error), true);
          return;
        }
        await imgBeginRemake();
        if (!imgTrial.remakeJobId) { return; }
        await imgStartTrial(false, true);
      } finally {
        imgChatRemakeBusy = false;
      }
    };

    // 2026-12-24：与语音页 voiceTabLoaded 对齐——首次进入拉配置，之后切页只静默刷历史，
    // 不再 imgLoadBotRoutes() 重建「Bot 的生图模型使用情况」下拉框（宿主轮询重新包装 .wx-select 会抖）。
    window.__imgTabEnsureLoaded = function () {
      if (!imgState.loaded && !imgState.busy) { imgLoad(); return; }
      // 2026-12-25 D-11：imgLoadBotRoutes 内部按 data-opts-sig 复用行，不重建 DOM，可安全每次进入刷新
      if (imgState.loaded) { imgLoadBotRoutes(); imgRefreshHistory(false, true); }
    };
    imgSyncTrialControls();
  }());

  /* ── 语音标签页：按原 TTS 工作台布局，第一版共用一套全局配置 ───────── */
    // 2027-01-02 V-01：只提供后端 tts.py 已实现请求/响应协议的服务商预设；
  //   其它预设（cosyvoice/minimax/bailian_minimax/volcengine/mimo/gpt_sovits）
  //   后端尚无对应协议分支，先不放入「添加服务商」下拉，避免选中后必失败。
  var VOICE_PROVIDER_OPTIONS = [["tencenthub","腾讯云TokenHub"],["siliconflow","硅基流动"],["breeze","BreezeTTS"],["openai","OpenAI"],["qwen","阿里云_千问"],["compatible","OpenAI兼容服务"]];
  var VOICE_PRESETS = {"breeze":{"label":"BreezeTTS","endpoint":"http://127.0.0.1:8080/v1/audio/speech","model":"breeze-tts-2","voice":""},"openai":{"label":"OpenAI","endpoint":"https://api.openai.com/v1/audio/speech","model":"gpt-4o-mini-tts","voice":"alloy"},"qwen":{"label":"阿里云_千问","endpoint":"https://dashscope.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer","model":"qwen-audio-3.1-tts-flash","voice":"longanhuan_v3.1"},"cosyvoice":{"label":"阿里云_CosyVoice","endpoint":"wss://dashscope.aliyuncs.com/api-ws/v1/inference","model":"cosyvoice-v3-flash","voice":"longanyang"},"minimax":{"label":"MiniMax","endpoint":"https://api.minimax.cn/v1/t2a_v2","model":"speech-2.8-hd","voice":"male-qn-qingse"},"bailian_minimax":{"label":"阿里云_MiniMax","endpoint":"https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation","model":"MiniMax/speech-2.8-turbo","voice":"male-qn-qingse"},"siliconflow":{"label":"硅基流动","endpoint":"https://api.siliconflow.cn/v1/audio/speech","model":"FunAudioLLM/CosyVoice2-0.5B","voice":"FunAudioLLM/CosyVoice2-0.5B:anna"},"volcengine":{"label":"火山引擎","endpoint":"https://openspeech.bytedance.com/api/v3/tts/unidirectional","model":"seed-tts-2.0","voice":"zh_female_vv_uranus_bigtts"},"mimo":{"label":"小米MiMo","endpoint":"https://api.xiaomimimo.com/v1/chat/completions","model":"mimo-v2.5-tts","voice":"mimo_default"},"gpt_sovits":{"label":"GPT-SoVITS","endpoint":"http://127.0.0.1:9880/tts","model":"","voice":""},"compatible":{"label":"OpenAI兼容服务","endpoint":"https://api.openai.com/v1/audio/speech","model":"tts-1","voice":"alloy"},"tencenthub":{"label":"腾讯云TokenHub","endpoint":"https://tokenhub.tencentmaas.com/v1/wand/minimax-tts/sync_tts","model":"minimax-speech-2.8-turbo","voice":"Chinese (Mandarin)_Warm_Girl"}};
  var VOICE_MODEL_LABELS = {};
  var VOICE_NAMES = {"alloy":"alloy","ash":"ash","coral":"coral","echo":"echo","fable":"fable","onyx":"onyx","nova":"nova","sage":"sage","shimmer":"shimmer","longanhuan_v3.1":"龙安欢_v3.1","longanlingxin_v3.1":"龙安灵心_v3.1","longanfengyue_v3.1":"龙安风悦_v3.1","xunanchuan_v3.1":"许南川","yuxiaoyun_v3.1":"于小云","qiaoxiaojiao_v3.1":"乔小娇","xiaxiaochen_v3.1":"夏小晨","anmingyuan_v3.1":"安明远","wenhuaiqing_v3.1":"温怀清","anxiaolan_v3.1":"安小岚","xieshurou_v3.1":"谢舒柔","baiqinglan_v3.1":"白清岚","xuyuyuan_v3.1":"许玉远","anruorou_v3.1":"安若柔","wenhuaizhi_v3.1":"闻怀之","xiaoxingzhi_v3.1":"萧行之","guyunshu_v3.1":"顾云舒","huozhuoshi_v3.1":"霍拙石","yeqinghe_v3.1":"叶清禾","yunhuanhuan_v3.1":"云欢欢","xuxiaoqiao_v3.1":"徐小俏","baianran_v3.1":"白安然","xuyanchu_v3.1":"许言初","yezhiqing_v3.1":"叶知晴","andi_v3.1":"安迪","anyuqing_v3.1":"安语晴","linxiaoling_v3.1":"林小灵","longfeifei_v3.1":"龙菲菲_v3.1","longjing_v3.1":"龙婧_v3.1","longqiang_v3.1":"龙嫱_v3.1","longyan_v3.1":"龙颜_v3.1","longxiaobai_v3.1":"龙小白_v3.1","longyue_v3.1":"龙悦_v3.1","longcheng_v3.1":"龙橙_v3.1","longlaotie_v3.1":"龙老铁_v3.1","longshao_v3.1":"龙邵_v3.1","longshu_v3.1":"龙书_v3.1","longze_v3.1":"龙泽_v3.1","longhao_v3.1":"龙浩_v3.1","longjin_v3.1":"龙津_v3.1","longnan_v3.1":"龙楠_v3.1","longshuo_v3.1":"龙硕_v3.1","longtian_v3.1":"龙天_v3.1","longxiaocheng_v3.1":"龙小诚_v3.1","longke_v3.1":"龙可_v3.1","loongbella_v3.1":"Bella_v3.1","Emily_v3.1":"Emily","Luna_v3.1":"Luna","Eric_v3.1":"Eric","Luca_v3.1":"Luca","Abby_v3.1":"Abby","Annie_v3.1":"Annie","Ava_v3.1":"Ava","Beth_v3.1":"Beth","Betty_v3.1":"Betty","Cally_v3.1":"Cally","Cindy_v3.1":"Cindy","Donna_v3.1":"Donna","Andy_v3.1":"Andy","Brian_v3.1":"Brian","David_v3.1":"David","longanyuanfei_v3.1":"龙安元妃_v3.1","longjielidou_v3.1":"龙杰力豆_v3.1","longanlingxi_v3.1":"龙安灵希_v3.1","longhuohuo_v3.1":"龙火火_v3.1","longyingtao_v3.1":"龙应桃_v3.1","longanya_v3.1":"龙安雅_v3.1","longwan_v3.1":"龙婉_v3.1","longxing_v3.1":"龙星_v3.1","longhua_v3.1":"龙华_v3.1","longhan_v3.1":"龙寒_v3.1","longanzhi_v3.1":"龙安智_v3.1","longzhe_v3.1":"龙哲_v3.1","longanyang_v3.1":"龙安洋_v3.1","libai_v3.1":"李白_v3.1","longling_v3.1":"龙铃_v3.1","longniuniu_v3.1":"龙牛牛_v3.1","longshanshan_v3.1":"龙闪闪_v3.1","longpaopao_v3.1":"龙泡泡_v3.1","loongstella_v3.1":"loongstella_v3.1","longyuan_v3.1":"龙媛_v3.1","longmiao_v3.1":"龙妙_v3.1","longsanshu_v3.1":"龙三叔_v3.1","longanli_v3.1":"龙安莉_v3.1","longanwen_v3.1":"龙安温_v3.1","longanlang_v3.1":"龙安朗_v3.1","longxiaoxia_v3.1":"龙小夏_v3.1","longanchong_v3.1":"龙安冲_v3.1","qwen-audio-3.1-tts-flash-zora_bg":"Zora本地名称: Зора","qwen-audio-3.1-tts-flash-linde_nl":"Linde本地名称: Linde","qwen-audio-3.1-tts-flash-hajnal_hu":"Hajnal本地名称: Hajnal","qwen-audio-3.1-tts-flash-senin_ro":"Senin本地名称: Senin","qwen-audio-3.1-tts-flash-birk_da":"Birk本地名称: Birk","qwen-audio-3.1-tts-flash-lipa_hr":"Lipa本地名称: Lipa","qwen-audio-3.1-tts-flash-avgi_el":"Avgi本地名称: Αυγή","qwen-audio-3.1-tts-flash-jitrenka_cs":"Jitrenka本地名称: Jitřenka","qwen-audio-3.1-tts-flash-solglimt_nn":"Solglimt本地名称: Solglimt","qwen-audio-3.1-tts-flash-glimma_sv":"Glimma本地名称: Glimma","qwen-audio-3.1-tts-flash-svar_hi":"Svar本地名称: स्वर","qwen-audio-3.1-tts-flash-iskra_sk":"Iskra本地名称: Iskra","qwen-audio-3.1-tts-flash-aava_fi":"Aava本地名称: Aava","qwen-audio-3.1-tts-flash-sahar_ur":"Sahar本地名称: سحر","qwen-audio-3.1-tts-flash-jasna_sr":"Jasna本地名称: Јасна","qwen-audio-3.1-tts-flash-brisa_es_mx":"Brisa本地名称: Brisa","qwen-audio-3.1-tts-flash-ausra_lt":"Ausra本地名称: Aušra","qwen-audio-3.1-tts-flash-rasa_lv":"Rasa本地名称: Rasa","qwen-audio-3.1-tts-flash-deniz_tr":"Deniz本地名称: Deniz","qwen-audio-3.1-tts-flash-ava_fa":"Ava本地名称: آوا","qwen-audio-3.1-tts-flash-or_he":"Or本地名称: אור","qwen-audio-3.1-tts-flash-ayalguu_mn":"Ayalguu本地名称: Аялгуу","qwen-audio-3.1-tts-flash-zarja_sl":"Zarja本地名称: Zarja","qwen-audio-3.1-tts-flash-ishiq_az":"Ishiq本地名称: İşıq","qwen-audio-3.1-tts-flash-zorza_pl":"Zorza本地名称: Zorza","qwen-audio-3.1-tts-flash-alba_ca":"Alba本地名称: Alba","qwen-audio-3.1-tts-flash-romduol_km":"Romduol本地名称: រំដួល","qwen-audio-3.1-tts-flash-aurora_pt_br":"Aurora本地名称: Aurora","qwen-audio-3.1-tts-flash-dao_lo":"Dao本地名称: ດາວ","qwen-audio-3.1-tts-flash-tsiskari_ka":"Tsiskari本地名称: ცისკარი","qwen-audio-3.1-tts-flash-lente_af":"Lente本地名称: Lente","qwen-audio-3.1-tts-flash-kiran_ne":"Kiran本地名称: किरण","qwen-audio-3.1-tts-flash-zorka_be":"Zorka本地名称: Зорка","qwen-audio-3.1-tts-flash-nilaav_ml":"Nilaav本地名称: നിലാവ്","qwen-audio-3.1-tts-flash-staer_lb":"Staer本地名称: Stär","qwen-audio-3.1-tts-flash-drita_sq":"Drita本地名称: Drita","qwen-audio-3.1-tts-flash-nila_ta":"Nila本地名称: நிலா","qwen-audio-3.1-tts-flash-aruna_si":"Aruna本地名称: අරුණ","qwen-audio-3.1-tts-flash-vennela_te":"Vennela本地名称: వెన్నెల","qwen-audio-3.1-tts-flash-sade_et":"Sade本地名称: Säde","qwen-audio-3.1-tts-flash-bituon_ceb":"Bituon本地名称: Bituon","qwen-audio-3.1-tts-flash-vedrina_bs":"Vedrina本地名称: Vedrina","qwen-audio-3.1-tts-flash-layaung_my":"LaYaung本地名称: လရောင်","qwen-audio-3.1-tts-flash-luys_hy":"Luys本地名称: Լույս","qwen-audio-3.1-tts-flash-lumen_la":"Lumen本地名称: Lumen","qwen-audio-3.1-tts-flash-birta_is":"Birta本地名称: Birta","qwen-audio-3.1-tts-flash-zerniq_mt":"Zerniq本地名称: Żerniq","qwen-audio-3.1-tts-flash-nuru_sw":"Nuru本地名称: Nuru","qwen-audio-3.1-tts-flash-arai_kk":"Arai本地名称: Арай","qwen-audio-3.1-tts-flash-zetwal_crs":"Zetwal本地名称: Zetwal","qwen-audio-3.1-tts-flash-zoria_uk":"Zoria本地名称: Зоря","longanfengyue":"龙安风悦","longanyuanfei":"龙安元妃","longanlingxi":"龙安灵希","longanxiaoxin":"龙安小昕","longanhuan_v3.6":"龙安欢","longjielidou_v3.6":"龙杰力豆","longpaopao_v3.6":"龙泡泡","longhuohuo_v3.6":"龙火火","longchuanshu_v3.6":"龙川叔","loongmary":"loongmary","loongeva_v3.6":"loongeva","loongjohn":"loongJohn","qwen-audio-3.0-tts-flash-longcanzhuyue":"龙璨竹月","qwen-audio-3.0-tts-flash-longrongzhihe":"龙蓉芷荷","qwen-audio-3.0-tts-flash-longlanghongmo":"龙朗虹沫","qwen-audio-3.0-tts-flash-longfengyueyao":"龙风月瑶","qwen-audio-3.0-tts-flash-longxiaoyuyue":"龙潇煜月","qwen-audio-3.0-tts-flash-longtongxuxian":"龙彤旭弦","qwen-audio-3.0-tts-flash-longzhiqingxi":"龙芷晴曦","qwen-audio-3.0-tts-flash-longlanbaixian":"龙嵐柏弦","qwen-audio-3.0-tts-flash-longyingsongliu":"龙莹松柳","qwen-audio-3.0-tts-flash-longzhengyaohe":"龙筝瑶鹤","qwen-audio-3.0-tts-flash-longlanyufu":"龙岚煜芙","qwen-audio-3.0-tts-flash-longnixiulian":"龙霓岫涟","qwen-audio-3.0-tts-flash-longxilingxuan":"龙溪凌璇","qwen-audio-3.0-tts-flash-longchengtaohui":"龙澄桃晦","qwen-audio-3.0-tts-flash-longxinruixuan":"龙昕蕊璇","qwen-audio-3.0-tts-flash-longqinheying":"龙琴鹤莹","qwen-audio-3.0-tts-flash-longxianshuohui":"龙弦朔晖","qwen-audio-3.0-tts-flash-longliannirong":"龙涟霓蓉","qwen-audio-3.0-tts-flash-longheweican":"龙鹤薇璨","qwen-audio-3.0-tts-flash-longzhishuoke":"龙芷朔珂","qwen-audio-3.0-tts-flash-longruifengyu":"龙蕊风瑜","qwen-audio-3.0-tts-flash-longluliuche":"龙露柳澈","qwen-audio-3.0-tts-flash-longliuxulan":"龙柳旭澜","qwen-audio-3.0-tts-flash-longjufuhe":"龙菊芙荷","qwen-audio-3.0-tts-flash-longxiamuyan":"龙霞暮燕","qwen-audio-3.0-tts-flash-longyuzhihe":"龙羽芷荷","qwen-audio-3.0-tts-flash-longyaolanshuang":"龙瑶岚霜","qwen-audio-3.0-tts-flash-longsongyibai":"龙松熠柏","qwen-audio-3.0-tts-flash-longyanhuilu":"龙燕辉露","qwen-audio-3.0-tts-flash-longhuifengyi":"龙辉峰漪","qwen-audio-3.0-tts-flash-longshuojizhu":"龙朔霁竹","qwen-audio-3.0-tts-flash-longhuiyanzhu":"龙晖妍竹","qwen-audio-3.0-tts-flash-longbaixiuyun":"龙柏岫云","qwen-audio-3.0-tts-flash-longxiaolanshan":"龙潇嵐杉","qwen-audio-3.0-tts-flash-longyilincan":"龙熠琳璨","qwen-audio-3.0-tts-flash-longsongyilan":"龙松翼嵐","qwen-audio-3.0-tts-flash-longhuikeyuan":"龙辉珂渊","qwen-audio-3.0-tts-flash-longyujunxuan":"龙羽珺萱","qwen-audio-3.0-tts-flash-longchexini":"龙澈溪霓","qwen-audio-3.0-tts-flash-longlanlianlan":"龙嵐涟兰","qwen-audio-3.0-tts-flash-longlingtongfu":"龙凌桐芙","qwen-audio-3.0-tts-flash-longliumolan":"龙柳沫岚","qwen-audio-3.0-tts-flash-longtongjunfeng":"龙彤珺凤","qwen-audio-3.0-tts-flash-longquetingqing":"龙鹊汀晴","qwen-audio-3.0-tts-flash-longzhiluyan":"龙芷露妍","qwen-audio-3.0-tts-flash-longxizhiyun":"龙曦芷云","qwen-audio-3.0-tts-flash-longruiloufeng":"龙蕊露风","qwen-audio-3.0-tts-flash-longquanxiangxuan":"龙泉湘萱","qwen-audio-3.0-tts-flash-longronglinglin":"龙蓉岭麟","qwen-audio-3.0-tts-flash-longqinxinque":"龙琴昕雀","qwen-audio-3.0-tts-flash-longlinfengni":"龙麟峰霓","qwen-audio-3.0-tts-flash-longyufengni":"龙雨凤霓","qwen-audio-3.0-tts-flash-longrongtaolian":"龙蓉桃涟","qwen-audio-3.0-tts-flash-longyanfengying":"龙燕枫莹","qwen-audio-3.0-tts-flash-longquanqueling":"龙泉鹊凌","qwen-audio-3.0-tts-flash-longxumoxiao":"龙旭沫晓","qwen-audio-3.0-tts-flash-longtonglinyuan":"龙桐麟渊","qwen-audio-3.0-tts-flash-longfengyutong":"龙凤雨桐","qwen-audio-3.0-tts-flash-longhongfuxiu":"龙鸿芙岫","qwen-audio-3.0-tts-flash-longxiannixiao":"龙弦霓霄","qwen-audio-3.0-tts-flash-longsongtaoxuan":"龙松桃璇","qwen-audio-3.0-tts-flash-longmuhongmo":"龙暮虹沫","qwen-audio-3.0-tts-flash-longyushuangmu":"龙雨霜暮","qwen-audio-3.0-tts-flash-longyuxiangxi":"龙雨湘溪","qwen-audio-3.0-tts-flash-longluhuilang":"龙露辉朗","qwen-audio-3.0-tts-flash-longfengmeiche":"龙凤梅澈","qwen-audio-3.0-tts-flash-longshuoxidie":"龙烁溪蝶","qwen-audio-3.0-tts-flash-longfuyingxuan":"龙芙樱暄","qwen-audio-3.0-tts-flash-longxuanfuluan":"龙萱芙鸾","qwen-audio-3.0-tts-flash-longxiuyulan":"龙岫瑜岚","qwen-audio-3.0-tts-flash-longxiushuoche":"龙岫烁澈","qwen-audio-3.0-tts-flash-longlianliuxiao":"龙涟柳潇","qwen-audio-3.0-tts-flash-longlanlurong":"龙岚露蓉","qwen-audio-3.0-tts-flash-longbaiquemo":"龙柏鹊沫","qwen-audio-3.0-tts-flash-longyanxuyi":"龙焱旭漪","qwen-audio-3.0-tts-flash-longxinzhenghe":"龙昕筝荷","qwen-audio-3.0-tts-flash-longzhengxialing":"龙筝霞凌","qwen-audio-3.0-tts-flash-longyingshuocan":"龙樱朔璨","qwen-audio-3.0-tts-flash-longlinghuiyan":"龙凌晦燕","qwen-audio-3.0-tts-flash-longzhuquanwang":"龙竹泉望","qwen-audio-3.0-tts-flash-longyimuling":"龙翼暮凌","qwen-audio-3.0-tts-flash-longlanxuejun":"龙兰雪珺","qwen-audio-3.0-tts-flash-longlingyingshuo":"龙翎樱朔","qwen-audio-3.0-tts-flash-longlingxiaolin":"龙翎霄麟","qwen-audio-3.0-tts-flash-longshanhongyue":"龙杉虹玥","qwen-audio-3.0-tts-flash-longxianzhenghe":"龙弦筝鹤","qwen-audio-3.0-tts-flash-longlingzhixing":"龙岭芷杏","qwen-audio-3.0-tts-flash-longlanjunrui":"龙岚珺蕊","qwen-audio-3.0-tts-flash-longxintaofeng":"龙昕桃凤","qwen-audio-3.0-tts-flash-longluyinglan":"龙露莹岚","qwen-audio-3.0-tts-flash-longlanglianyue":"龙朗涟玥","qwen-audio-3.0-tts-flash-longfushanmu":"龙芙杉暮","qwen-audio-3.0-tts-flash-longqueyuxiang":"龙雀煜湘","qwen-audio-3.0-tts-flash-longchengtaolian":"龙澄桃莲","qwen-audio-3.0-tts-flash-longyuntinglian":"龙云汀涟","qwen-audio-3.0-tts-flash-longyuquelu":"龙羽雀露","qwen-audio-3.0-tts-flash-longjilinxiao":"龙霁琳潇","qwen-audio-3.0-tts-flash-longyanchelin":"龙焱澈琳","qwen-audio-3.0-tts-flash-longlinjinying":"龙琳瑾樱","qwen-audio-3.0-tts-flash-longyaolanxuan":"龙瑶岚萱","qwen-audio-3.0-tts-flash-longzhixingju":"龙芷杏菊","qwen-audio-3.0-tts-flash-longronglingyan":"龙蓉岭焱","qwen-audio-3.0-tts-flash-longxiudieyi":"龙岫蝶熠","qwen-audio-3.0-tts-flash-longtongxianhong":"龙彤弦鸿","qwen-audio-3.0-tts-flash-longrongjuxu":"龙蓉菊旭","qwen-audio-3.0-tts-flash-longlanzhengyan":"龙岚筝燕","qwen-audio-3.0-tts-flash-longxiantingfeng":"龙弦汀峰","qwen-audio-3.0-tts-flash-longmeixiuhe":"龙梅岫荷","qwen-audio-3.0-tts-flash-longxuanyixiao":"龙暄漪霄","qwen-audio-3.0-tts-flash-longlanqueyan":"龙岚鹊焱","qwen-audio-3.0-tts-flash-longtingyuanyi":"龙汀渊熠","qwen-audio-3.0-tts-flash-longhesongrui":"龙荷松蕊","qwen-audio-3.0-tts-flash-longsonghuiliu":"龙松晦柳","qwen-audio-3.0-tts-flash-longlinyuemo":"龙麟玥沫","qwen-audio-3.0-tts-flash-longyuyingdie":"龙雨樱蝶","qwen-audio-3.0-tts-flash-longxianxinglan":"龙弦星嵐","qwen-audio-3.0-tts-flash-longchuanyunling":"龙川云翎","qwen-audio-3.0-tts-flash-longdielianxia":"龙蝶涟霞","qwen-audio-3.0-tts-flash-longyuanzhiwei":"龙渊芷薇","qwen-audio-3.0-tts-flash-longyuehongyan":"龙月鸿妍","qwen-audio-3.0-tts-flash-longjitongfeng":"龙霁桐峰","qwen-audio-3.0-tts-flash-longluanxiche":"龙鸾曦澈","qwen-audio-3.0-tts-flash-longxihuiyan":"龙溪晖燕","qwen-audio-3.0-tts-flash-longfengshuangfu":"龙枫霜芙","qwen-audio-3.0-tts-flash-longliuxiuke":"龙柳岫珂","qwen-audio-3.0-tts-flash-longyinglandie":"龙莹岚蝶","qwen-audio-3.0-tts-flash-longlingxingxia":"龙岭星霞","qwen-audio-3.0-tts-flash-longlanzhixu":"龙岚芷旭","qwen-audio-3.0-tts-flash-longlanyuerong":"龙岚月蓉","qwen-audio-3.0-tts-flash-longshuosongxuan":"龙烁松萱","qwen-audio-3.0-tts-flash-longxuanzhuche":"龙暄竹澈","qwen-audio-3.0-tts-flash-longxianlianyi":"龙弦莲翼","qwen-audio-3.0-tts-flash-longbaijunzheng":"龙柏珺筝","qwen-audio-3.0-tts-flash-longtongxingquan":"龙彤杏泉","qwen-audio-3.0-tts-flash-longyirongzheng":"龙熠蓉筝","qwen-audio-3.0-tts-flash-longshuohuimei":"龙朔辉梅","qwen-audio-3.0-tts-flash-longluxiaohui":"龙露潇晖","qwen-audio-3.0-tts-flash-longshanniting":"龙杉霓汀","qwen-audio-3.0-tts-flash-longnixiwei":"龙霓曦薇","qwen-audio-3.0-tts-flash-longcheyanxuan":"龙澈焱暄","qwen-audio-3.0-tts-flash-longyuelanke":"龙月澜珂","qwen-audio-3.0-tts-flash-longliulingfu":"龙柳翎芙","qwen-audio-3.0-tts-flash-longhuitongyuan":"龙晖彤渊","qwen-audio-3.0-tts-flash-longyaoxuanzhi":"龙瑶璇芷","qwen-audio-3.0-tts-flash-longjunxinmu":"龙珺昕暮","qwen-audio-3.0-tts-flash-longlingyilan":"龙凌漪岚","qwen-audio-3.0-tts-flash-longlingxianxiu":"龙翎弦岫","qwen-audio-3.0-tts-flash-longlianruimei":"龙莲蕊梅","qwen-audio-3.0-tts-flash-longyumeixia":"龙瑜梅霞","qwen-audio-3.0-tts-flash-longtaoliuhong":"龙桃柳虹","qwen-audio-3.0-tts-flash-longjixilan":"龙霁曦嵐","qwen-audio-3.0-tts-flash-longqintaoxuan":"龙琴桃璇","qwen-audio-3.0-tts-flash-longzhengxiaocheng":"龙筝晓澄","qwen-audio-3.0-tts-flash-longchuanqueyan":"龙川鹊妍","qwen-audio-3.0-tts-flash-longlianchuanzhu":"龙莲川竹","qwen-audio-3.0-tts-flash-longfengyuanquan":"龙凤渊泉","qwen-audio-3.0-tts-flash-longsongchelin":"龙松澈琳","qwen-audio-3.0-tts-flash-longmeixiaolan":"龙梅霄嵐","qwen-audio-3.0-tts-flash-longtingheqing":"龙汀鹤晴","qwen-audio-3.0-tts-flash-longxiyanjun":"龙曦燕珺","qwen-audio-3.0-tts-flash-longyanhongqin":"龙焱虹琴","qwen-audio-3.0-tts-flash-longyiliufu":"龙熠柳芙","qwen-audio-3.0-tts-flash-longbaixuanshan":"龙柏萱杉","qwen-audio-3.0-tts-flash-longbaiyunlin":"龙柏云麟","qwen-audio-3.0-tts-flash-longxuanfengrui":"龙璇风蕊","qwen-audio-3.0-tts-flash-longweijuquan":"龙薇菊泉","qwen-audio-3.0-tts-flash-longjunhuixia":"龙珺辉霞","qwen-audio-3.0-tts-flash-longquemeifeng":"龙鹊梅峰","qwen-audio-3.0-tts-flash-longxianfengwei":"龙弦凤薇","qwen-audio-3.0-tts-flash-longquexihui":"龙鹊溪辉","qwen-audio-3.0-tts-flash-longyaoruilang":"龙瑶蕊朗","qwen-audio-3.0-tts-flash-longlanlangwei":"龙嵐朗薇","qwen-audio-3.0-tts-flash-longyingfengmu":"龙莹枫暮","qwen-audio-3.0-tts-flash-longyaolinglan":"龙瑶岭岚","qwen-audio-3.0-tts-flash-longkexuanzheng":"龙珂暄筝","qwen-audio-3.0-tts-flash-longyuelinwang":"龙玥麟望","qwen-audio-3.0-tts-flash-longtaotingyu":"龙桃汀羽","qwen-audio-3.0-tts-flash-longxianyuanmei":"龙弦渊梅","qwen-audio-3.0-tts-flash-longhuibaijun":"龙晦柏珺","qwen-audio-3.0-tts-flash-longlinglinyao":"龙凌麟瑶","qwen-audio-3.0-tts-flash-longfengmeihui":"龙峰梅晖","qwen-audio-3.0-tts-flash-longlantongxuan":"龙澜彤璇","qwen-audio-3.0-tts-flash-longdiechuanling":"龙蝶川岭","qwen-audio-3.0-tts-flash-longlingjuhong":"龙凌菊鸿","qwen-audio-3.0-tts-flash-longyunjinji":"龙云瑾霁","qwen-audio-3.0-tts-flash-longsongqinglian":"龙松晴涟","qwen-audio-3.0-tts-flash-longyuelinglan":"龙玥凌嵐","qwen-audio-3.0-tts-flash-longxiuketao":"龙岫珂桃","qwen-audio-3.0-tts-flash-longchenghongrui":"龙澄鸿蕊","qwen-audio-3.0-tts-flash-longxueyuxia":"龙雪瑜霞","qwen-audio-3.0-tts-flash-longhongxinxu":"龙鸿昕旭","qwen-audio-3.0-tts-flash-longfenglanxiao":"龙风兰潇","qwen-audio-3.0-tts-flash-longqinqueyi":"龙琴鹊漪","qwen-audio-3.0-tts-flash-longquanlingfu":"龙泉岭芙","qwen-audio-3.0-tts-flash-longxuxiyue":"龙旭溪玥","qwen-audio-3.0-tts-flash-longmofengshuo":"龙沫风烁","qwen-audio-3.0-tts-flash-longyishuojin":"龙熠朔瑾","qwen-audio-3.0-tts-flash-longqueqinlan":"龙雀琴嵐","qwen-audio-3.0-tts-flash-longquetongwang":"龙鹊桐望","qwen-audio-3.0-tts-flash-longxuekeyu":"龙雪珂雨","qwen-audio-3.0-tts-flash-longyiqueju":"龙翼雀菊","qwen-audio-3.0-tts-flash-longcheshuofeng":"龙澈朔枫","qwen-audio-3.0-tts-flash-longlanmuju":"龙澜暮菊","qwen-audio-3.0-tts-flash-longcanlianxiu":"龙璨莲岫","qwen-audio-3.0-tts-flash-longcanyanwang":"龙璨燕望","qwen-audio-3.0-tts-flash-longlinxinghong":"龙琳杏鸿","qwen-audio-3.0-tts-flash-longchengxuanxian":"龙澄璇弦","qwen-audio-3.0-tts-flash-longyuxialan":"龙煜霞澜","qwen-audio-3.0-tts-flash-longruiyuling":"龙蕊煜翎","qwen-audio-3.0-tts-flash-longyiqinhui":"龙熠琴晖","qwen-audio-3.0-tts-flash-longquefengmu":"龙鹊风暮","qwen-audio-3.0-tts-flash-longyaoxuanke":"龙瑶璇珂","qwen-audio-3.0-tts-flash-longshanxinglan":"龙杉杏兰","qwen-audio-3.0-tts-flash-longyixiaowei":"龙漪潇薇","qwen-audio-3.0-tts-flash-longlianchuanxuan":"龙莲川璇","qwen-audio-3.0-tts-flash-longzhufengquan":"龙竹峰泉","qwen-audio-3.0-tts-flash-longlangjiluan":"龙朗霁鸾","qwen-audio-3.0-tts-flash-longyuyaoluan":"龙羽瑶鸾","qwen-audio-3.0-tts-flash-longlianmeixiu":"龙涟梅岫","qwen-audio-3.0-tts-flash-longmuhecan":"龙暮鹤璨","qwen-audio-3.0-tts-flash-longlangruiling":"龙朗蕊岭","qwen-audio-3.0-tts-flash-longyanzhihui":"龙焱芷晖","qwen-audio-3.0-tts-flash-longxianlinxu":"龙弦琳旭","qwen-audio-3.0-tts-flash-longhexuefeng":"龙荷雪风","qwen-audio-3.0-tts-flash-longzhuqinxuan":"龙竹琴萱","qwen-audio-3.0-tts-flash-longhongxiuyi":"龙鸿岫翼","qwen-audio-3.0-tts-flash-longxixiani":"龙曦霞霓","qwen-audio-3.0-tts-flash-longxuqinyuan":"龙旭琴渊","qwen-audio-3.0-tts-flash-longyingfengwang":"龙莹风望","qwen-audio-3.0-tts-flash-longquexuanyu":"龙鹊萱羽","qwen-audio-3.0-tts-flash-longmohuiling":"龙沫晖翎","qwen-audio-3.0-tts-flash-longyingtaomei":"龙莹桃梅","qwen-audio-3.0-tts-flash-longyaoxinliu":"龙瑶昕柳","qwen-audio-3.0-tts-flash-longshuangyuerong":"龙霜玥蓉","qwen-audio-3.0-tts-flash-longlulanling":"龙露嵐凌","qwen-audio-3.0-tts-flash-longruiyueju":"龙蕊玥菊","qwen-audio-3.0-tts-flash-longyingjulan":"龙莹菊兰","qwen-audio-3.0-tts-flash-longshanzhuxin":"龙杉竹昕","qwen-audio-3.0-tts-flash-longlanxiaoling":"龙兰晓翎","qwen-audio-3.0-tts-flash-longxikexing":"龙曦珂星","qwen-audio-3.0-tts-flash-longshuanglanhong":"龙霜兰虹","qwen-audio-3.0-tts-flash-longxialuling":"龙霞露岭","qwen-audio-3.0-tts-flash-longxiangxizheng":"龙湘曦筝","qwen-audio-3.0-tts-flash-longyanxueni":"龙焱雪霓","qwen-audio-3.0-tts-flash-longxiuhuiyue":"龙岫晖月","qwen-audio-3.0-tts-flash-longfengyanshuo":"龙凤燕朔","qwen-audio-3.0-tts-flash-longtongquequan":"龙彤鹊泉","qwen-audio-3.0-tts-flash-longyujulu":"龙煜菊露","qwen-audio-3.0-tts-flash-longshuocanmu":"龙烁璨暮","qwen-audio-3.0-tts-flash-longhehuiyi":"龙鹤辉漪","qwen-audio-3.0-tts-flash-longxiaoyuque":"龙潇煜雀","qwen-audio-3.0-tts-flash-longxulingji":"龙旭凌霁","qwen-audio-3.0-tts-flash-longqueqingrui":"龙雀晴蕊","qwen-audio-3.0-tts-flash-longxiufengdie":"龙岫凤蝶","qwen-audio-3.0-tts-flash-longyuyanxuan":"龙瑜燕暄","qwen-audio-3.0-tts-flash-longsongshuoling":"龙松朔岭","qwen-audio-3.0-tts-flash-longxiyaoque":"龙溪瑶雀","qwen-audio-3.0-tts-flash-longlanxiaoyu":"龙兰霄雨","qwen-audio-3.0-tts-flash-longxuanmeilin":"龙暄梅麟","qwen-audio-3.0-tts-flash-longjishuangjin":"龙霁霜瑾","qwen-audio-3.0-tts-flash-longlingzhengcheng":"龙翎筝澄","qwen-audio-3.0-tts-flash-longsongxinchuan":"龙松昕川","qwen-audio-3.0-tts-flash-longlanxiaoyi":"龙岚霄翼","qwen-audio-3.0-tts-flash-longchengzhiyan":"龙澄芷燕","qwen-audio-3.0-tts-flash-longyuxinwang":"龙煜昕望","qwen-audio-3.0-tts-flash-longfengweixian":"龙枫薇弦","qwen-audio-3.0-tts-flash-longyanlanyun":"龙妍岚云","qwen-audio-3.0-tts-flash-longchexinfeng":"龙澈昕凤","qwen-audio-3.0-tts-flash-longhongcanyue":"龙虹璨月","qwen-audio-3.0-tts-flash-longhediexiu":"龙鹤蝶岫","qwen-audio-3.0-tts-flash-longyijunji":"龙翼珺霁","qwen-audio-3.0-tts-flash-longshuangsongbai":"龙霜松柏","qwen-audio-3.0-tts-flash-longlangxiwei":"龙朗溪薇","qwen-audio-3.0-tts-flash-longyuanyuque":"龙渊煜鹊","qwen-audio-3.0-tts-flash-longliulanxiang":"龙柳岚湘","qwen-audio-3.0-tts-flash-longquezhujin":"龙雀竹瑾","qwen-audio-3.0-tts-flash-longyixuanjun":"龙漪暄珺","qwen-audio-3.0-tts-flash-longluanhuiyu":"龙鸾辉雨","qwen-audio-3.0-tts-flash-longlinliuhe":"龙琳柳荷","qwen-audio-3.0-tts-flash-longxuankemei":"龙璇珂梅","qwen-audio-3.0-tts-flash-longxiaqueshan":"龙霞雀杉","qwen-audio-3.0-tts-flash-longlianhuirui":"龙涟晦蕊","qwen-audio-3.0-tts-flash-longquanluanhong":"龙泉鸾虹","qwen-audio-3.0-tts-flash-longxingxiuquan":"龙星岫泉","qwen-audio-3.0-tts-flash-longchengyanfeng":"龙澄燕凤","qwen-audio-3.0-tts-flash-longxuanzhufeng":"龙璇竹凤","qwen-audio-3.0-tts-flash-longtongshuoxiu":"龙桐烁岫","qwen-audio-3.0-tts-flash-longyaoquezheng":"龙瑶雀筝","qwen-audio-3.0-tts-flash-longxifengyi":"龙曦凤漪","qwen-audio-3.0-tts-flash-longjunxiayan":"龙珺霞妍","qwen-audio-3.0-tts-flash-longtongquanxiang":"龙桐泉湘","qwen-audio-3.0-tts-flash-longyixiangtao":"龙漪湘桃","qwen-audio-3.0-tts-flash-longlannihui":"龙岚霓晖","qwen-audio-3.0-tts-flash-longxuanzhengju":"龙萱筝菊","qwen-audio-3.0-tts-flash-longshanyusong":"龙杉煜松","qwen-audio-3.0-tts-flash-longshanyilan":"龙杉熠澜","qwen-audio-3.0-tts-flash-longshuochehui":"龙朔澈晖","qwen-audio-3.0-tts-flash-longyiyusong":"龙熠瑜松","qwen-audio-3.0-tts-flash-longlingqueyi":"龙岭鹊熠","qwen-audio-3.0-tts-flash-longxiyuling":"龙曦雨翎","qwen-audio-3.0-tts-flash-longjunfengqing":"龙珺峰晴","qwen-audio-3.0-tts-flash-longyijinquan":"龙翼瑾泉","qwen-audio-3.0-tts-flash-longyanhuixiao":"龙焱辉潇","qwen-audio-3.0-tts-flash-longmulinghong":"龙暮凌虹","qwen-audio-3.0-tts-flash-longchengxutao":"龙澄旭桃","qwen-audio-3.0-tts-flash-longxiaosongyu":"龙潇松雨","qwen-audio-3.0-tts-flash-longyantongxi":"龙妍彤溪","qwen-audio-3.0-tts-flash-longxueronghui":"龙雪蓉晦","qwen-audio-3.0-tts-flash-longyitingyan":"龙漪汀焱","qwen-audio-3.0-tts-flash-longyijinhong":"龙翼瑾鸿","qwen-audio-3.0-tts-flash-longlanghuishuang":"龙朗辉霜","qwen-audio-3.0-tts-flash-longluyueqin":"龙露玥琴","qwen-audio-3.0-tts-flash-longjinlianji":"龙瑾莲霁","qwen-audio-3.0-tts-flash-longyueximu":"龙玥溪暮","qwen-audio-3.0-tts-flash-longlanjunxu":"龙岚珺旭","qwen-audio-3.0-tts-flash-longlanhuihui":"龙兰辉晦","qwen-audio-3.0-tts-flash-longxiaohehui":"龙霄鹤晖","qwen-audio-3.0-tts-flash-longlanxuanxian":"龙兰暄弦","qwen-audio-3.0-tts-flash-longhuixuanyan":"龙晖暄燕","qwen-audio-3.0-tts-flash-longxingyujun":"龙星羽珺","qwen-audio-3.0-tts-flash-longyanyuantao":"龙妍渊桃","qwen-audio-3.0-tts-flash-longsongquanxuan":"龙松泉璇","qwen-audio-3.0-tts-flash-longxiaomohong":"龙潇沫虹","qwen-audio-3.0-tts-flash-longxinyanshuo":"龙昕妍烁","qwen-audio-3.0-tts-flash-longsongbaifeng":"龙松柏枫","qwen-audio-3.0-tts-flash-longjiquexue":"龙霁鹊雪","qwen-audio-3.0-tts-flash-longlangjixuan":"龙朗霁萱","qwen-audio-3.0-tts-flash-longlanxiaqing":"龙岚霞晴","qwen-audio-3.0-tts-flash-longjunlingtao":"龙珺岭桃","qwen-audio-3.0-tts-flash-longfengjinhe":"龙峰瑾鹤","qwen-audio-3.0-tts-flash-longbaixingyu":"龙柏杏煜","qwen-audio-3.0-tts-flash-longshuanghuichuan":"龙霜晖川","qwen-audio-3.0-tts-flash-longlingzhengtong":"龙凌筝彤","qwen-audio-3.0-tts-flash-longjinxilan":"龙瑾溪嵐","qwen-audio-3.0-tts-flash-longqingxiangju":"龙晴湘菊","qwen-audio-3.0-tts-flash-longyaozhiqing":"龙瑶芷晴","qwen-audio-3.0-tts-flash-longdieshuangluan":"龙蝶霜鸾","qwen-audio-3.0-tts-flash-longxuanhongxi":"龙萱鸿溪","qwen-audio-3.0-tts-flash-longyueyuqin":"龙月瑜琴","qwen-audio-3.0-tts-flash-longjuhefeng":"龙菊荷风","qwen-audio-3.0-tts-flash-longxianhelan":"龙弦荷嵐","qwen-audio-3.0-tts-flash-longqingyanyun":"龙晴焱云","qwen-audio-3.0-tts-flash-longlianliusong":"龙莲柳松","qwen-audio-3.0-tts-flash-longzhujinxuan":"龙竹瑾萱","qwen-audio-3.0-tts-flash-longshuangxuandie":"龙霜萱蝶","qwen-audio-3.0-tts-flash-longluzhulan":"龙露竹澜","qwen-audio-3.0-tts-flash-longyixiangcheng":"龙熠湘澄","qwen-audio-3.0-tts-flash-longxuanyanyun":"龙璇燕云","qwen-audio-3.0-tts-flash-longxuanchengdie":"龙萱澄蝶","qwen-audio-3.0-tts-flash-longyiyulu":"龙漪羽露","qwen-audio-3.0-tts-flash-longhonglingxue":"龙鸿岭雪","qwen-audio-3.0-tts-flash-longyilianxia":"龙翼莲霞","qwen-audio-3.0-tts-flash-longlulanxuan":"龙露岚萱","qwen-audio-3.0-tts-flash-longyizhengmu":"龙熠筝暮","qwen-audio-3.0-tts-flash-longhexueling":"龙荷雪翎","qwen-audio-3.0-tts-flash-longhuishanshuo":"龙晖杉朔","qwen-audio-3.0-tts-flash-longyifenghe":"龙熠枫荷","qwen-audio-3.0-tts-flash-longfengxuanxing":"龙风璇杏","qwen-audio-3.0-tts-flash-longxueyujun":"龙雪瑜珺","qwen-audio-3.0-tts-flash-longmolinglian":"龙沫岭莲","qwen-audio-3.0-tts-flash-longjinlingshuang":"龙瑾翎霜","qwen-audio-3.0-tts-flash-longweimeiyi":"龙薇梅翼","qwen-audio-3.0-tts-flash-longxiaquehong":"龙霞鹊鸿","qwen-audio-3.0-tts-flash-longlanwangyi":"龙澜望翼","qwen-audio-3.0-tts-flash-longxiniyan":"龙溪霓燕","qwen-audio-3.0-tts-flash-longyufengmo":"龙煜枫沫","qwen-audio-3.0-tts-flash-longzhengxike":"龙筝溪珂","qwen-audio-3.0-tts-flash-longjunqingyu":"龙珺晴煜","qwen-audio-3.0-tts-flash-longtongwangque":"龙桐望鹊","qwen-audio-3.0-tts-flash-longxueniling":"龙雪霓翎","qwen-audio-3.0-tts-flash-longyuxiangxia":"龙羽湘霞","qwen-audio-3.0-tts-flash-longfenglanlu":"龙风兰露","qwen-audio-3.0-tts-flash-longyuhongche":"龙羽鸿澈","qwen-audio-3.0-tts-flash-longlangqingyi":"龙朗晴翼","qwen-audio-3.0-tts-flash-longlanquancheng":"龙嵐泉澄","qwen-audio-3.0-tts-flash-longluanyuxu":"龙鸾瑜旭","qwen-audio-3.0-tts-flash-longtinghongxiao":"龙汀鸿霄","qwen-audio-3.0-tts-flash-longfuhuiqing":"龙芙晦晴","qwen-audio-3.0-tts-flash-longwangyuanxing":"龙望渊杏","qwen-audio-3.0-tts-flash-longquanqingshan":"龙泉晴杉","qwen-audio-3.0-tts-flash-longyaoshuoyu":"龙瑶朔瑜","qwen-audio-3.0-tts-flash-longhuiluling":"龙晦露凌","qwen-audio-3.0-tts-flash-longlinbaitong":"龙琳柏彤","qwen-audio-3.0-tts-flash-longyuxiangzhi":"龙羽湘芷","qwen-audio-3.0-tts-flash-longhexuanlan":"龙荷萱澜","qwen-audio-3.0-tts-flash-longlingchengyi":"龙凌澄翼","qwen-audio-3.0-tts-flash-longyanyaolu":"龙焱瑶露","qwen-audio-3.0-tts-flash-longtongjichuan":"龙彤霁川","qwen-audio-3.0-tts-flash-longlinchengquan":"龙麟澄泉","qwen-audio-3.0-tts-flash-longhuiquanqing":"龙晖泉晴","qwen-audio-3.0-tts-flash-longlanlingcan":"龙兰凌璨","qwen-audio-3.0-tts-flash-longlanquexiao":"龙兰雀潇","qwen-audio-3.0-tts-flash-longmeitingsong":"龙梅汀松","qwen-audio-3.0-tts-flash-longbaikehui":"龙柏珂晦","qwen-audio-3.0-tts-flash-longtingjinxi":"龙汀瑾溪","qwen-audio-3.0-tts-flash-longcanlingying":"龙璨凌莹","qwen-audio-3.0-tts-flash-longyanlianyao":"龙焱涟瑶","qwen-audio-3.0-tts-flash-longximusong":"龙曦暮松","qwen-audio-3.0-tts-flash-longchexueyue":"龙澈雪月","qwen-audio-3.0-tts-flash-longhuichengfu":"龙晖澄芙","qwen-audio-3.0-tts-flash-longchengdieshuo":"龙澄蝶烁","qwen-audio-3.0-tts-flash-longlanyimo":"龙澜熠沫","qwen-audio-3.0-tts-flash-longchuanrongshuo":"龙川蓉朔","qwen-audio-3.0-tts-flash-longxiuquanwang":"龙岫泉望","qwen-audio-3.0-tts-flash-longquediechuan":"龙鹊蝶川","qwen-audio-3.0-tts-flash-longyanyuju":"龙妍煜菊","qwen-audio-3.0-tts-flash-longnilanfeng":"龙霓岚凤","qwen-audio-3.0-tts-flash-longxiangxiaozheng":"龙湘霄筝","qwen-audio-3.0-tts-flash-longfengmeiwei":"龙峰梅薇","qwen-audio-3.0-tts-flash-longjuqinshuang":"龙菊琴霜","qwen-audio-3.0-tts-flash-longyandierong":"龙焱蝶蓉","qwen-audio-3.0-tts-flash-longkechengji":"龙珂澄霁","qwen-audio-3.0-tts-flash-longlanbailan":"龙嵐柏澜","qwen-audio-3.0-tts-flash-longlanjunxing":"龙澜珺星","qwen-audio-3.0-tts-flash-longshuangjinlan":"龙霜瑾澜","qwen-audio-3.0-tts-flash-longjinlianxiao":"龙瑾涟晓","qwen-audio-3.0-tts-flash-longlanfengyu":"龙嵐凤羽","qwen-audio-3.0-tts-flash-longshuangchexiao":"龙霜澈霄","qwen-audio-3.0-tts-flash-longlingjinquan":"龙凌瑾泉","qwen-audio-3.0-tts-flash-longlanlingying":"龙嵐凌莹","qwen-audio-3.0-tts-flash-longlanqinluan":"龙兰琴鸾","qwen-audio-3.0-tts-flash-longxiaoyulan":"龙霄羽岚","qwen-audio-3.0-tts-flash-longyuxiangfeng":"龙煜湘凤","qwen-audio-3.0-tts-flash-longxuefenghe":"龙雪风荷","qwen-audio-3.0-tts-flash-longlingtingxiu":"龙岭汀岫","qwen-audio-3.0-tts-flash-longkeyanyu":"龙珂焱瑜","qwen-audio-3.0-tts-flash-longyanhonglin":"龙焱虹琳","qwen-audio-3.0-tts-flash-longxiaoxianglian":"龙潇湘涟","qwen-audio-3.0-tts-flash-longlingxingyi":"龙岭星翼","qwen-audio-3.0-tts-flash-longdiemujun":"龙蝶暮珺","qwen-audio-3.0-tts-flash-longhuilingfu":"龙辉岭芙","qwen-audio-3.0-tts-flash-longjishuangmu":"龙霁霜暮","qwen-audio-3.0-tts-flash-longjushuorong":"龙菊朔蓉","qwen-audio-3.0-tts-flash-longtaoxingque":"龙桃星鹊","qwen-audio-3.0-tts-flash-longsonglinwang":"龙松麟望","qwen-audio-3.0-tts-flash-longxiaoyanling":"龙潇焱岭","qwen-audio-3.0-tts-flash-longhuiheting":"龙晦荷汀","qwen-audio-3.0-tts-flash-longxinchuanyi":"龙昕川漪","qwen-audio-3.0-tts-flash-longshanxiulian":"龙杉岫涟","qwen-audio-3.0-tts-flash-longlangjishuo":"龙朗霁朔","qwen-audio-3.0-tts-flash-longyanchuantao":"龙焱川桃","qwen-audio-3.0-tts-flash-longxiaolinzhi":"龙霄琳芷","qwen-audio-3.0-tts-flash-longhuiyingwang":"龙晦樱望","qwen-audio-3.0-tts-flash-longyuchuanlan":"龙瑜川岚","qwen-audio-3.0-tts-flash-longjinmeicheng":"龙瑾梅澄","qwen-audio-3.0-tts-flash-longluanlanju":"龙鸾岚菊","qwen-audio-3.0-tts-flash-longjintongxi":"龙瑾彤溪","qwen-audio-3.0-tts-flash-longxulianxia":"龙旭莲霞","qwen-audio-3.0-tts-flash-longxinglianwei":"龙杏涟薇","qwen-audio-3.0-tts-flash-longweihezheng":"龙薇荷筝","qwen-audio-3.0-tts-flash-longrongshuangxuan":"龙蓉霜暄","qwen-audio-3.0-tts-flash-longcanruishuang":"龙璨蕊霜","qwen-audio-3.0-tts-flash-longyuetongling":"龙玥彤岭","qwen-audio-3.0-tts-flash-longyunlingbai":"龙云凌柏","qwen-audio-3.0-tts-flash-longchuanxuxing":"龙川旭杏","qwen-audio-3.0-tts-flash-longkejinhui":"龙珂瑾晖","qwen-audio-3.0-tts-flash-longxuchengrui":"龙旭澄蕊","qwen-audio-3.0-tts-flash-longshandiefeng":"龙杉蝶风","qwen-audio-3.0-tts-flash-longlanfengxia":"龙澜枫霞","qwen-audio-3.0-tts-flash-longfengxiaolin":"龙风晓琳","qwen-audio-3.0-tts-flash-longyuejinxiu":"龙玥瑾岫","qwen-audio-3.0-tts-flash-longhexiaofeng":"龙荷潇峰","qwen-audio-3.0-tts-flash-longzhuyuebai":"龙竹玥柏","qwen-audio-3.0-tts-flash-longhuiliantong":"龙晖莲彤","qwen-audio-3.0-tts-flash-longhongyanxuan":"龙虹妍璇","qwen-audio-3.0-tts-flash-longshanyancan":"龙杉焱璨","qwen-audio-3.0-tts-flash-longxiangkeyao":"龙湘珂瑶","qwen-audio-3.0-tts-flash-longfenghechuan":"龙枫荷川","qwen-audio-3.0-tts-flash-longyunfuhong":"龙云芙鸿","qwen-audio-3.0-tts-flash-longlanweiyue":"龙岚薇玥","qwen-audio-3.0-tts-flash-longfuxuyu":"龙芙旭羽","qwen-audio-3.0-tts-flash-longyuxuanmei":"龙雨暄梅","qwen-audio-3.0-tts-flash-longbaifengshuo":"龙柏凤朔","qwen-audio-3.0-tts-flash-longwangmeican":"龙望梅璨","qwen-audio-3.0-tts-flash-longyanzhihe":"龙焱芷荷","qwen-audio-3.0-tts-flash-longxiuxiayu":"龙岫霞煜","qwen-audio-3.0-tts-flash-longxianlingling":"龙弦凌岭","qwen-audio-3.0-tts-flash-longlanrongshuo":"龙嵐蓉朔","qwen-audio-3.0-tts-flash-longyiqinghui":"龙漪晴晦","qwen-audio-3.0-tts-flash-longchezhuyu":"龙澈竹雨","qwen-audio-3.0-tts-flash-longchengliansong":"龙澄涟松","qwen-audio-3.0-tts-flash-longtingquezhu":"龙汀鹊竹","qwen-audio-3.0-tts-flash-longtongmuyuan":"龙彤暮渊","qwen-audio-3.0-tts-flash-longyuxiulan":"龙雨岫兰","qwen-audio-3.0-tts-flash-longxiucheyu":"龙岫澈雨","qwen-audio-3.0-tts-flash-longlangjunji":"龙朗珺霁","qwen-audio-3.0-tts-flash-longlianyunxia":"龙莲云霞","qwen-audio-3.0-tts-flash-longmoyulu":"龙沫雨露","qwen-audio-3.0-tts-flash-longjinlinfeng":"龙瑾麟枫","qwen-audio-3.0-tts-flash-longqinghexi":"龙晴鹤溪","qwen-audio-3.0-tts-flash-longyilanni":"龙漪兰霓","qwen-audio-3.0-tts-flash-longlanxinglin":"龙岚星琳","qwen-audio-3.0-tts-flash-longjimoyan":"龙霁沫燕","qwen-audio-3.0-tts-flash-longruirongxiu":"龙蕊蓉岫","qwen-audio-3.0-tts-flash-longyingtaoji":"龙莹桃霁","qwen-audio-3.0-tts-flash-longfengxindie":"龙风昕蝶","qwen-audio-3.0-tts-flash-longxuanyinglu":"龙萱樱露","qwen-audio-3.0-tts-flash-longqinghuilang":"龙晴辉朗","qwen-audio-3.0-tts-flash-longronghongxue":"龙蓉虹雪","qwen-audio-3.0-tts-flash-longruimoliu":"龙蕊沫柳","qwen-audio-3.0-tts-flash-longhexiaoxuan":"龙荷潇璇","qwen-audio-3.0-tts-flash-longchengyuhui":"龙澄瑜辉","qwen-audio-3.0-tts-flash-longxuanlinju":"龙萱琳菊","qwen-audio-3.0-tts-flash-longlinlinying":"龙麟琳莹","qwen-audio-3.0-tts-flash-longyilangyan":"龙熠朗燕","qwen-audio-3.0-tts-flash-longshuanglanhui":"龙霜岚晖","qwen-audio-3.0-tts-flash-longyiyuxian":"龙漪瑜弦","qwen-audio-3.0-tts-flash-longsonglinhe":"龙松琳鹤","qwen-audio-3.0-tts-flash-longxuanzhilin":"龙萱芷琳","qwen-audio-3.0-tts-flash-longfengyuxiao":"龙峰雨霄","qwen-audio-3.0-tts-flash-longxiaoyihe":"龙霄漪荷","qwen-audio-3.0-tts-flash-longlianyingyue":"龙莲樱玥","qwen-audio-3.0-tts-flash-longqingyiyao":"龙晴翼瑶","qwen-audio-3.0-tts-flash-longshuangweihe":"龙霜薇鹤","qwen-audio-3.0-tts-flash-longquantaolan":"龙泉桃嵐","qwen-audio-3.0-tts-flash-longchuanyingyue":"龙川樱玥","qwen-audio-3.0-tts-flash-longliutaohong":"龙柳桃虹","qwen-audio-3.0-tts-flash-longrongxianyu":"龙蓉弦煜","qwen-audio-3.0-tts-flash-longluanxuanling":"龙鸾萱凌","qwen-audio-3.0-tts-flash-longhefenglian":"龙鹤峰涟","qwen-audio-3.0-tts-flash-longjunfuyu":"龙珺芙羽","qwen-audio-3.0-tts-flash-longfengqinji":"龙峰琴霁","qwen-audio-3.0-tts-flash-longyingyiyu":"龙樱翼瑜","qwen-audio-3.0-tts-flash-longchezhihong":"龙澈芷虹","qwen-audio-3.0-tts-flash-longfulingmu":"龙芙凌暮","qwen-audio-3.0-tts-flash-longxuansongxing":"龙璇松杏","qwen-audio-3.0-tts-flash-longhecherong":"龙鹤澈蓉","qwen-audio-3.0-tts-flash-longlianlanyuan":"龙莲嵐渊","qwen-audio-3.0-tts-flash-longxiutongni":"龙岫桐霓","qwen-audio-3.0-tts-flash-longtongheji":"龙桐荷霁","qwen-audio-3.0-tts-flash-longfengmohui":"龙枫沫晖","qwen-audio-3.0-tts-flash-longquanxuanshuang":"龙泉暄霜","qwen-audio-3.0-tts-flash-longlinheyi":"龙麟荷熠","qwen-audio-3.0-tts-flash-longhuisongxiao":"龙晦松晓","qwen-audio-3.0-tts-flash-longyiyushuo":"龙翼雨烁","qwen-audio-3.0-tts-flash-longxinyuanxing":"龙昕渊星","qwen-audio-3.0-tts-flash-longxiaoxingyi":"龙晓星漪","qwen-audio-3.0-tts-flash-longlianjinxing":"龙涟瑾星","qwen-audio-3.0-tts-flash-longshanzhengqin":"龙杉筝琴","qwen-audio-3.0-tts-flash-longxuantaoshuo":"龙萱桃烁","qwen-audio-3.0-tts-flash-longlingweiluan":"龙翎薇鸾","qwen-audio-3.0-tts-flash-longfengxiuche":"龙凤岫澈","qwen-audio-3.0-tts-flash-longlinshuoxi":"龙琳朔溪","qwen-audio-3.0-tts-flash-longyaofenghe":"龙瑶凤鹤","qwen-audio-3.0-tts-flash-longyucanxiao":"龙雨璨晓","qwen-audio-3.0-tts-flash-longxilanque":"龙溪澜雀","qwen-audio-3.0-tts-flash-longcheqinyi":"龙澈琴漪","qwen-audio-3.0-tts-flash-longxuequanshuo":"龙雪泉朔","qwen-audio-3.0-tts-flash-longshanyuxing":"龙杉瑜星","qwen-audio-3.0-tts-flash-longlantongluan":"龙岚彤鸾","qwen-audio-3.0-tts-flash-longbaichexuan":"龙柏澈萱","qwen-audio-3.0-tts-flash-longlangmoyue":"龙朗沫玥","qwen-audio-3.0-tts-flash-longwangjixi":"龙望霁溪","qwen-audio-3.0-tts-flash-longshuangqinque":"龙霜琴雀","qwen-audio-3.0-tts-flash-longkeyuecan":"龙珂月璨","qwen-audio-3.0-tts-flash-longyuanruiling":"龙渊蕊翎","qwen-audio-3.0-tts-flash-longquefengshuo":"龙雀枫朔","qwen-audio-3.0-tts-flash-longxishuoxuan":"龙溪烁璇","qwen-audio-3.0-tts-flash-longtongquanxi":"龙彤泉溪","qwen-audio-3.0-tts-flash-longhetongcan":"龙鹤彤璨","qwen-audio-3.0-tts-flash-longyuyuzheng":"龙瑜羽筝","qwen-audio-3.0-tts-flash-longjunqueyu":"龙珺鹊羽","qwen-audio-3.0-tts-flash-longzhenglanyao":"龙筝兰瑶","qwen-audio-3.0-tts-flash-longqingxiaoxiang":"龙晴霄湘","qwen-audio-3.0-tts-flash-longyueyaoling":"龙月瑶翎","qwen-audio-3.0-tts-flash-longlinhongxi":"龙麟鸿溪","qwen-audio-3.0-tts-flash-longchengtingtong":"龙澄汀桐","qwen-audio-3.0-tts-flash-longtonghewei":"龙桐荷薇","qwen-audio-3.0-tts-flash-longlanjulu":"龙澜菊露","qwen-audio-3.0-tts-flash-longyingdielin":"龙莹蝶琳","qwen-audio-3.0-tts-flash-longyulianrong":"龙羽莲蓉","qwen-audio-3.0-tts-flash-longhuiyanxing":"龙辉焱杏","qwen-audio-3.0-tts-flash-longquexuhui":"龙雀旭辉","qwen-audio-3.0-tts-flash-longkeyuwang":"龙珂煜望","qwen-audio-3.0-tts-flash-longyushanluan":"龙瑜杉鸾","qwen-audio-3.0-tts-flash-longweiquancheng":"龙薇泉澄","qwen-audio-3.0-tts-flash-loongolivialin":"Olivia Lin","qwen-audio-3.0-tts-flash-loonglunawang":"Luna Wang","qwen-audio-3.0-tts-flash-loongalexanderhu":"Alexander Hu","qwen-audio-3.0-tts-flash-loongnorahu":"Nora Hu","qwen-audio-3.0-tts-flash-loongadriangao":"Adrian Gao","qwen-audio-3.0-tts-flash-loongjameszhao":"James Zhao","qwen-audio-3.0-tts-flash-loongryanma":"Ryan Ma","qwen-audio-3.0-tts-flash-loongivyhu":"Ivy Hu","qwen-audio-3.0-tts-flash-longyingbaozi":"龙应宝子","qwen-audio-3.0-tts-flash-longyingyali":"龙应压力","qwen-audio-3.0-tts-flash-longyingyueyue":"龙应越越","qwen-audio-3.0-tts-flash-longyingxiaola":"龙应小辣","qwen-audio-3.0-tts-flash-longyingyifan":"龙应一帆","qwen-audio-3.0-tts-flash-longyinglanxin":"龙应岚心","qwen-audio-3.0-tts-flash-longyingmuyu":"龙应沐语","qwen-audio-3.0-tts-flash-longyingyulu":"龙应玉路","qwen-audio-3.0-tts-flash-longyingmomo":"龙应末末","qwen-audio-3.0-tts-flash-longyingshiyu":"龙应时渝","qwen-audio-3.0-tts-flash-longyinghaitai":"龙应海台","qwen-audio-3.0-tts-flash-longyinghaiyuan":"龙应海远","qwen-audio-3.0-tts-flash-longyingwumao":"龙应吾茂","longanlingxin":"龙安灵心","longanlufeng":"龙安鲁风","qwen-audio-3.0-tts-plus-longcanzhuyue":"龙璨竹月","qwen-audio-3.0-tts-plus-longrongzhihe":"龙蓉芷荷","qwen-audio-3.0-tts-plus-longlanghongmo":"龙朗虹沫","qwen-audio-3.0-tts-plus-longfengyueyao":"龙风月瑶","qwen-audio-3.0-tts-plus-longxiaoyuyue":"龙潇煜月","qwen-audio-3.0-tts-plus-longtongxuxian":"龙彤旭弦","qwen-audio-3.0-tts-plus-longzhiqingxi":"龙芷晴曦","qwen-audio-3.0-tts-plus-longlanbaixian":"龙嵐柏弦","qwen-audio-3.0-tts-plus-longyingsongliu":"龙莹松柳","qwen-audio-3.0-tts-plus-longzhengyaohe":"龙筝瑶鹤","qwen-audio-3.0-tts-plus-longlanyufu":"龙岚煜芙","qwen-audio-3.0-tts-plus-longnixiulian":"龙霓岫涟","qwen-audio-3.0-tts-plus-longxilingxuan":"龙溪凌璇","qwen-audio-3.0-tts-plus-longchengtaohui":"龙澄桃晦","qwen-audio-3.0-tts-plus-longxinruixuan":"龙昕蕊璇","qwen-audio-3.0-tts-plus-longqinheying":"龙琴鹤莹","qwen-audio-3.0-tts-plus-longxianshuohui":"龙弦朔晖","qwen-audio-3.0-tts-plus-longliannirong":"龙涟霓蓉","qwen-audio-3.0-tts-plus-longheweican":"龙鹤薇璨","qwen-audio-3.0-tts-plus-longzhishuoke":"龙芷朔珂","qwen-audio-3.0-tts-plus-longruifengyu":"龙蕊风瑜","qwen-audio-3.0-tts-plus-longluliuche":"龙露柳澈","qwen-audio-3.0-tts-plus-longliuxulan":"龙柳旭澜","qwen-audio-3.0-tts-plus-longjufuhe":"龙菊芙荷","qwen-audio-3.0-tts-plus-longxiamuyan":"龙霞暮燕","qwen-audio-3.0-tts-plus-longyuzhihe":"龙羽芷荷","qwen-audio-3.0-tts-plus-longyaolanshuang":"龙瑶岚霜","qwen-audio-3.0-tts-plus-longsongyibai":"龙松熠柏","qwen-audio-3.0-tts-plus-longyanhuilu":"龙燕辉露","qwen-audio-3.0-tts-plus-longhuifengyi":"龙辉峰漪","qwen-audio-3.0-tts-plus-longshuojizhu":"龙朔霁竹","qwen-audio-3.0-tts-plus-longhuiyanzhu":"龙晖妍竹","qwen-audio-3.0-tts-plus-longbaixiuyun":"龙柏岫云","qwen-audio-3.0-tts-plus-longxiaolanshan":"龙潇嵐杉","qwen-audio-3.0-tts-plus-longyilincan":"龙熠琳璨","qwen-audio-3.0-tts-plus-longsongyilan":"龙松翼嵐","qwen-audio-3.0-tts-plus-longhuikeyuan":"龙辉珂渊","qwen-audio-3.0-tts-plus-longyujunxuan":"龙羽珺萱","qwen-audio-3.0-tts-plus-longchexini":"龙澈溪霓","qwen-audio-3.0-tts-plus-longlanlianlan":"龙嵐涟兰","qwen-audio-3.0-tts-plus-longlingtongfu":"龙凌桐芙","qwen-audio-3.0-tts-plus-longliumolan":"龙柳沫岚","qwen-audio-3.0-tts-plus-longtongjunfeng":"龙彤珺凤","qwen-audio-3.0-tts-plus-longquetingqing":"龙鹊汀晴","qwen-audio-3.0-tts-plus-longzhiluyan":"龙芷露妍","qwen-audio-3.0-tts-plus-longxizhiyun":"龙曦芷云","qwen-audio-3.0-tts-plus-longruiloufeng":"龙蕊露风","qwen-audio-3.0-tts-plus-longquanxiangxuan":"龙泉湘萱","qwen-audio-3.0-tts-plus-longronglinglin":"龙蓉岭麟","qwen-audio-3.0-tts-plus-longqinxinque":"龙琴昕雀","qwen-audio-3.0-tts-plus-longlinfengni":"龙麟峰霓","qwen-audio-3.0-tts-plus-longyufengni":"龙雨凤霓","qwen-audio-3.0-tts-plus-longrongtaolian":"龙蓉桃涟","qwen-audio-3.0-tts-plus-longyanfengying":"龙燕枫莹","qwen-audio-3.0-tts-plus-longquanqueling":"龙泉鹊凌","qwen-audio-3.0-tts-plus-longxumoxiao":"龙旭沫晓","qwen-audio-3.0-tts-plus-longtonglinyuan":"龙桐麟渊","qwen-audio-3.0-tts-plus-longfengyutong":"龙凤雨桐","qwen-audio-3.0-tts-plus-longhongfuxiu":"龙鸿芙岫","qwen-audio-3.0-tts-plus-longxiannixiao":"龙弦霓霄","qwen-audio-3.0-tts-plus-longsongtaoxuan":"龙松桃璇","qwen-audio-3.0-tts-plus-longmuhongmo":"龙暮虹沫","qwen-audio-3.0-tts-plus-longyushuangmu":"龙雨霜暮","qwen-audio-3.0-tts-plus-longyuxiangxi":"龙雨湘溪","qwen-audio-3.0-tts-plus-longluhuilang":"龙露辉朗","qwen-audio-3.0-tts-plus-longfengmeiche":"龙凤梅澈","qwen-audio-3.0-tts-plus-longshuoxidie":"龙烁溪蝶","qwen-audio-3.0-tts-plus-longfuyingxuan":"龙芙樱暄","qwen-audio-3.0-tts-plus-longxuanfuluan":"龙萱芙鸾","qwen-audio-3.0-tts-plus-longxiuyulan":"龙岫瑜岚","qwen-audio-3.0-tts-plus-longxiushuoche":"龙岫烁澈","qwen-audio-3.0-tts-plus-longlianliuxiao":"龙涟柳潇","qwen-audio-3.0-tts-plus-longlanlurong":"龙岚露蓉","qwen-audio-3.0-tts-plus-longbaiquemo":"龙柏鹊沫","qwen-audio-3.0-tts-plus-longyanxuyi":"龙焱旭漪","qwen-audio-3.0-tts-plus-longxinzhenghe":"龙昕筝荷","qwen-audio-3.0-tts-plus-longzhengxialing":"龙筝霞凌","qwen-audio-3.0-tts-plus-longyingshuocan":"龙樱朔璨","qwen-audio-3.0-tts-plus-longlinghuiyan":"龙凌晦燕","qwen-audio-3.0-tts-plus-longzhuquanwang":"龙竹泉望","qwen-audio-3.0-tts-plus-longyimuling":"龙翼暮凌","qwen-audio-3.0-tts-plus-longlanxuejun":"龙兰雪珺","qwen-audio-3.0-tts-plus-longlingyingshuo":"龙翎樱朔","qwen-audio-3.0-tts-plus-longlingxiaolin":"龙翎霄麟","qwen-audio-3.0-tts-plus-longshanhongyue":"龙杉虹玥","qwen-audio-3.0-tts-plus-longxianzhenghe":"龙弦筝鹤","qwen-audio-3.0-tts-plus-longlingzhixing":"龙岭芷杏","qwen-audio-3.0-tts-plus-longlanjunrui":"龙岚珺蕊","qwen-audio-3.0-tts-plus-longxintaofeng":"龙昕桃凤","qwen-audio-3.0-tts-plus-longluyinglan":"龙露莹岚","qwen-audio-3.0-tts-plus-longlanglianyue":"龙朗涟玥","qwen-audio-3.0-tts-plus-longfushanmu":"龙芙杉暮","qwen-audio-3.0-tts-plus-longqueyuxiang":"龙雀煜湘","qwen-audio-3.0-tts-plus-longchengtaolian":"龙澄桃莲","qwen-audio-3.0-tts-plus-longyuntinglian":"龙云汀涟","qwen-audio-3.0-tts-plus-longyuquelu":"龙羽雀露","qwen-audio-3.0-tts-plus-longjilinxiao":"龙霁琳潇","qwen-audio-3.0-tts-plus-longyanchelin":"龙焱澈琳","qwen-audio-3.0-tts-plus-longlinjinying":"龙琳瑾樱","qwen-audio-3.0-tts-plus-longyaolanxuan":"龙瑶岚萱","qwen-audio-3.0-tts-plus-longzhixingju":"龙芷杏菊","qwen-audio-3.0-tts-plus-longronglingyan":"龙蓉岭焱","qwen-audio-3.0-tts-plus-longxiudieyi":"龙岫蝶熠","qwen-audio-3.0-tts-plus-longtongxianhong":"龙彤弦鸿","qwen-audio-3.0-tts-plus-longrongjuxu":"龙蓉菊旭","qwen-audio-3.0-tts-plus-longlanzhengyan":"龙岚筝燕","qwen-audio-3.0-tts-plus-longxiantingfeng":"龙弦汀峰","qwen-audio-3.0-tts-plus-longmeixiuhe":"龙梅岫荷","qwen-audio-3.0-tts-plus-longxuanyixiao":"龙暄漪霄","qwen-audio-3.0-tts-plus-longlanqueyan":"龙岚鹊焱","qwen-audio-3.0-tts-plus-longtingyuanyi":"龙汀渊熠","qwen-audio-3.0-tts-plus-longhesongrui":"龙荷松蕊","qwen-audio-3.0-tts-plus-longsonghuiliu":"龙松晦柳","qwen-audio-3.0-tts-plus-longlinyuemo":"龙麟玥沫","qwen-audio-3.0-tts-plus-longyuyingdie":"龙雨樱蝶","qwen-audio-3.0-tts-plus-longxianxinglan":"龙弦星嵐","qwen-audio-3.0-tts-plus-longchuanyunling":"龙川云翎","qwen-audio-3.0-tts-plus-longdielianxia":"龙蝶涟霞","qwen-audio-3.0-tts-plus-longyuanzhiwei":"龙渊芷薇","qwen-audio-3.0-tts-plus-longyuehongyan":"龙月鸿妍","qwen-audio-3.0-tts-plus-longjitongfeng":"龙霁桐峰","qwen-audio-3.0-tts-plus-longluanxiche":"龙鸾曦澈","qwen-audio-3.0-tts-plus-longxihuiyan":"龙溪晖燕","qwen-audio-3.0-tts-plus-longfengshuangfu":"龙枫霜芙","qwen-audio-3.0-tts-plus-longliuxiuke":"龙柳岫珂","qwen-audio-3.0-tts-plus-longyinglandie":"龙莹岚蝶","qwen-audio-3.0-tts-plus-longlingxingxia":"龙岭星霞","qwen-audio-3.0-tts-plus-longlanzhixu":"龙岚芷旭","qwen-audio-3.0-tts-plus-longlanyuerong":"龙岚月蓉","qwen-audio-3.0-tts-plus-longshuosongxuan":"龙烁松萱","qwen-audio-3.0-tts-plus-longxuanzhuche":"龙暄竹澈","qwen-audio-3.0-tts-plus-longxianlianyi":"龙弦莲翼","qwen-audio-3.0-tts-plus-longbaijunzheng":"龙柏珺筝","qwen-audio-3.0-tts-plus-longtongxingquan":"龙彤杏泉","qwen-audio-3.0-tts-plus-longyirongzheng":"龙熠蓉筝","qwen-audio-3.0-tts-plus-longshuohuimei":"龙朔辉梅","qwen-audio-3.0-tts-plus-longluxiaohui":"龙露潇晖","qwen-audio-3.0-tts-plus-longshanniting":"龙杉霓汀","qwen-audio-3.0-tts-plus-longnixiwei":"龙霓曦薇","qwen-audio-3.0-tts-plus-longcheyanxuan":"龙澈焱暄","qwen-audio-3.0-tts-plus-longyuelanke":"龙月澜珂","qwen-audio-3.0-tts-plus-longliulingfu":"龙柳翎芙","qwen-audio-3.0-tts-plus-longhuitongyuan":"龙晖彤渊","qwen-audio-3.0-tts-plus-longyaoxuanzhi":"龙瑶璇芷","qwen-audio-3.0-tts-plus-longjunxinmu":"龙珺昕暮","qwen-audio-3.0-tts-plus-longlingyilan":"龙凌漪岚","qwen-audio-3.0-tts-plus-longlingxianxiu":"龙翎弦岫","qwen-audio-3.0-tts-plus-longlianruimei":"龙莲蕊梅","qwen-audio-3.0-tts-plus-longyumeixia":"龙瑜梅霞","qwen-audio-3.0-tts-plus-longtaoliuhong":"龙桃柳虹","qwen-audio-3.0-tts-plus-longjixilan":"龙霁曦嵐","qwen-audio-3.0-tts-plus-longqintaoxuan":"龙琴桃璇","qwen-audio-3.0-tts-plus-longzhengxiaocheng":"龙筝晓澄","qwen-audio-3.0-tts-plus-longchuanqueyan":"龙川鹊妍","qwen-audio-3.0-tts-plus-longlianchuanzhu":"龙莲川竹","qwen-audio-3.0-tts-plus-longfengyuanquan":"龙凤渊泉","qwen-audio-3.0-tts-plus-longsongchelin":"龙松澈琳","qwen-audio-3.0-tts-plus-longmeixiaolan":"龙梅霄嵐","qwen-audio-3.0-tts-plus-longtingheqing":"龙汀鹤晴","qwen-audio-3.0-tts-plus-longxiyanjun":"龙曦燕珺","qwen-audio-3.0-tts-plus-longyanhongqin":"龙焱虹琴","qwen-audio-3.0-tts-plus-longyiliufu":"龙熠柳芙","qwen-audio-3.0-tts-plus-longbaixuanshan":"龙柏萱杉","qwen-audio-3.0-tts-plus-longbaiyunlin":"龙柏云麟","qwen-audio-3.0-tts-plus-longxuanfengrui":"龙璇风蕊","qwen-audio-3.0-tts-plus-longweijuquan":"龙薇菊泉","qwen-audio-3.0-tts-plus-longjunhuixia":"龙珺辉霞","qwen-audio-3.0-tts-plus-longquemeifeng":"龙鹊梅峰","qwen-audio-3.0-tts-plus-longxianfengwei":"龙弦凤薇","qwen-audio-3.0-tts-plus-longquexihui":"龙鹊溪辉","qwen-audio-3.0-tts-plus-longyaoruilang":"龙瑶蕊朗","qwen-audio-3.0-tts-plus-longlanlangwei":"龙嵐朗薇","qwen-audio-3.0-tts-plus-longyingfengmu":"龙莹枫暮","qwen-audio-3.0-tts-plus-longyaolinglan":"龙瑶岭岚","qwen-audio-3.0-tts-plus-longkexuanzheng":"龙珂暄筝","qwen-audio-3.0-tts-plus-longyuelinwang":"龙玥麟望","qwen-audio-3.0-tts-plus-longtaotingyu":"龙桃汀羽","qwen-audio-3.0-tts-plus-longxianyuanmei":"龙弦渊梅","qwen-audio-3.0-tts-plus-longhuibaijun":"龙晦柏珺","qwen-audio-3.0-tts-plus-longlinglinyao":"龙凌麟瑶","qwen-audio-3.0-tts-plus-longfengmeihui":"龙峰梅晖","qwen-audio-3.0-tts-plus-longlantongxuan":"龙澜彤璇","qwen-audio-3.0-tts-plus-longdiechuanling":"龙蝶川岭","qwen-audio-3.0-tts-plus-longlingjuhong":"龙凌菊鸿","qwen-audio-3.0-tts-plus-longyunjinji":"龙云瑾霁","qwen-audio-3.0-tts-plus-longsongqinglian":"龙松晴涟","qwen-audio-3.0-tts-plus-longyuelinglan":"龙玥凌嵐","qwen-audio-3.0-tts-plus-longxiuketao":"龙岫珂桃","qwen-audio-3.0-tts-plus-longchenghongrui":"龙澄鸿蕊","qwen-audio-3.0-tts-plus-longxueyuxia":"龙雪瑜霞","qwen-audio-3.0-tts-plus-longhongxinxu":"龙鸿昕旭","qwen-audio-3.0-tts-plus-longfenglanxiao":"龙风兰潇","qwen-audio-3.0-tts-plus-longqinqueyi":"龙琴鹊漪","qwen-audio-3.0-tts-plus-longquanlingfu":"龙泉岭芙","qwen-audio-3.0-tts-plus-longxuxiyue":"龙旭溪玥","qwen-audio-3.0-tts-plus-longmofengshuo":"龙沫风烁","qwen-audio-3.0-tts-plus-longyishuojin":"龙熠朔瑾","qwen-audio-3.0-tts-plus-longqueqinlan":"龙雀琴嵐","qwen-audio-3.0-tts-plus-longquetongwang":"龙鹊桐望","qwen-audio-3.0-tts-plus-longxuekeyu":"龙雪珂雨","qwen-audio-3.0-tts-plus-longyiqueju":"龙翼雀菊","qwen-audio-3.0-tts-plus-longcheshuofeng":"龙澈朔枫","qwen-audio-3.0-tts-plus-longlanmuju":"龙澜暮菊","qwen-audio-3.0-tts-plus-longcanlianxiu":"龙璨莲岫","qwen-audio-3.0-tts-plus-longcanyanwang":"龙璨燕望","qwen-audio-3.0-tts-plus-longlinxinghong":"龙琳杏鸿","qwen-audio-3.0-tts-plus-longchengxuanxian":"龙澄璇弦","qwen-audio-3.0-tts-plus-longyuxialan":"龙煜霞澜","qwen-audio-3.0-tts-plus-longruiyuling":"龙蕊煜翎","qwen-audio-3.0-tts-plus-longyiqinhui":"龙熠琴晖","qwen-audio-3.0-tts-plus-longquefengmu":"龙鹊风暮","qwen-audio-3.0-tts-plus-longyaoxuanke":"龙瑶璇珂","qwen-audio-3.0-tts-plus-longshanxinglan":"龙杉杏兰","qwen-audio-3.0-tts-plus-longyixiaowei":"龙漪潇薇","qwen-audio-3.0-tts-plus-longlianchuanxuan":"龙莲川璇","qwen-audio-3.0-tts-plus-longzhufengquan":"龙竹峰泉","qwen-audio-3.0-tts-plus-longlangjiluan":"龙朗霁鸾","qwen-audio-3.0-tts-plus-longyuyaoluan":"龙羽瑶鸾","qwen-audio-3.0-tts-plus-longlianmeixiu":"龙涟梅岫","qwen-audio-3.0-tts-plus-longmuhecan":"龙暮鹤璨","qwen-audio-3.0-tts-plus-longlangruiling":"龙朗蕊岭","qwen-audio-3.0-tts-plus-longyanzhihui":"龙焱芷晖","qwen-audio-3.0-tts-plus-longxianlinxu":"龙弦琳旭","qwen-audio-3.0-tts-plus-longhexuefeng":"龙荷雪风","qwen-audio-3.0-tts-plus-longzhuqinxuan":"龙竹琴萱","qwen-audio-3.0-tts-plus-longhongxiuyi":"龙鸿岫翼","qwen-audio-3.0-tts-plus-longxixiani":"龙曦霞霓","qwen-audio-3.0-tts-plus-longxuqinyuan":"龙旭琴渊","qwen-audio-3.0-tts-plus-longyingfengwang":"龙莹风望","qwen-audio-3.0-tts-plus-longquexuanyu":"龙鹊萱羽","qwen-audio-3.0-tts-plus-longmohuiling":"龙沫晖翎","qwen-audio-3.0-tts-plus-longyingtaomei":"龙莹桃梅","qwen-audio-3.0-tts-plus-longyaoxinliu":"龙瑶昕柳","qwen-audio-3.0-tts-plus-longshuangyuerong":"龙霜玥蓉","qwen-audio-3.0-tts-plus-longlulanling":"龙露嵐凌","qwen-audio-3.0-tts-plus-longruiyueju":"龙蕊玥菊","qwen-audio-3.0-tts-plus-longyingjulan":"龙莹菊兰","qwen-audio-3.0-tts-plus-longshanzhuxin":"龙杉竹昕","qwen-audio-3.0-tts-plus-longlanxiaoling":"龙兰晓翎","qwen-audio-3.0-tts-plus-longxikexing":"龙曦珂星","qwen-audio-3.0-tts-plus-longshuanglanhong":"龙霜兰虹","qwen-audio-3.0-tts-plus-longxialuling":"龙霞露岭","qwen-audio-3.0-tts-plus-longxiangxizheng":"龙湘曦筝","qwen-audio-3.0-tts-plus-longyanxueni":"龙焱雪霓","qwen-audio-3.0-tts-plus-longxiuhuiyue":"龙岫晖月","qwen-audio-3.0-tts-plus-longfengyanshuo":"龙凤燕朔","qwen-audio-3.0-tts-plus-longtongquequan":"龙彤鹊泉","qwen-audio-3.0-tts-plus-longyujulu":"龙煜菊露","qwen-audio-3.0-tts-plus-longshuocanmu":"龙烁璨暮","qwen-audio-3.0-tts-plus-longhehuiyi":"龙鹤辉漪","qwen-audio-3.0-tts-plus-longxiaoyuque":"龙潇煜雀","qwen-audio-3.0-tts-plus-longxulingji":"龙旭凌霁","qwen-audio-3.0-tts-plus-longqueqingrui":"龙雀晴蕊","qwen-audio-3.0-tts-plus-longxiufengdie":"龙岫凤蝶","qwen-audio-3.0-tts-plus-longyuyanxuan":"龙瑜燕暄","qwen-audio-3.0-tts-plus-longsongshuoling":"龙松朔岭","qwen-audio-3.0-tts-plus-longxiyaoque":"龙溪瑶雀","qwen-audio-3.0-tts-plus-longlanxiaoyu":"龙兰霄雨","qwen-audio-3.0-tts-plus-longxuanmeilin":"龙暄梅麟","qwen-audio-3.0-tts-plus-longjishuangjin":"龙霁霜瑾","qwen-audio-3.0-tts-plus-longlingzhengcheng":"龙翎筝澄","qwen-audio-3.0-tts-plus-longsongxinchuan":"龙松昕川","qwen-audio-3.0-tts-plus-longlanxiaoyi":"龙岚霄翼","qwen-audio-3.0-tts-plus-longchengzhiyan":"龙澄芷燕","qwen-audio-3.0-tts-plus-longyuxinwang":"龙煜昕望","qwen-audio-3.0-tts-plus-longfengweixian":"龙枫薇弦","qwen-audio-3.0-tts-plus-longyanlanyun":"龙妍岚云","qwen-audio-3.0-tts-plus-longchexinfeng":"龙澈昕凤","qwen-audio-3.0-tts-plus-longhongcanyue":"龙虹璨月","qwen-audio-3.0-tts-plus-longhediexiu":"龙鹤蝶岫","qwen-audio-3.0-tts-plus-longyijunji":"龙翼珺霁","qwen-audio-3.0-tts-plus-longshuangsongbai":"龙霜松柏","qwen-audio-3.0-tts-plus-longlangxiwei":"龙朗溪薇","qwen-audio-3.0-tts-plus-longyuanyuque":"龙渊煜鹊","qwen-audio-3.0-tts-plus-longliulanxiang":"龙柳岚湘","qwen-audio-3.0-tts-plus-longquezhujin":"龙雀竹瑾","qwen-audio-3.0-tts-plus-longyixuanjun":"龙漪暄珺","qwen-audio-3.0-tts-plus-longluanhuiyu":"龙鸾辉雨","qwen-audio-3.0-tts-plus-longlinliuhe":"龙琳柳荷","qwen-audio-3.0-tts-plus-longxuankemei":"龙璇珂梅","qwen-audio-3.0-tts-plus-longxiaqueshan":"龙霞雀杉","qwen-audio-3.0-tts-plus-longlianhuirui":"龙涟晦蕊","qwen-audio-3.0-tts-plus-longquanluanhong":"龙泉鸾虹","qwen-audio-3.0-tts-plus-longxingxiuquan":"龙星岫泉","qwen-audio-3.0-tts-plus-longchengyanfeng":"龙澄燕凤","qwen-audio-3.0-tts-plus-longxuanzhufeng":"龙璇竹凤","qwen-audio-3.0-tts-plus-longtongshuoxiu":"龙桐烁岫","qwen-audio-3.0-tts-plus-longyaoquezheng":"龙瑶雀筝","qwen-audio-3.0-tts-plus-longxifengyi":"龙曦凤漪","qwen-audio-3.0-tts-plus-longjunxiayan":"龙珺霞妍","qwen-audio-3.0-tts-plus-longtongquanxiang":"龙桐泉湘","qwen-audio-3.0-tts-plus-longyixiangtao":"龙漪湘桃","qwen-audio-3.0-tts-plus-longlannihui":"龙岚霓晖","qwen-audio-3.0-tts-plus-longxuanzhengju":"龙萱筝菊","qwen-audio-3.0-tts-plus-longshanyusong":"龙杉煜松","qwen-audio-3.0-tts-plus-longshanyilan":"龙杉熠澜","qwen-audio-3.0-tts-plus-longshuochehui":"龙朔澈晖","qwen-audio-3.0-tts-plus-longyiyusong":"龙熠瑜松","qwen-audio-3.0-tts-plus-longlingqueyi":"龙岭鹊熠","qwen-audio-3.0-tts-plus-longxiyuling":"龙曦雨翎","qwen-audio-3.0-tts-plus-longjunfengqing":"龙珺峰晴","qwen-audio-3.0-tts-plus-longyijinquan":"龙翼瑾泉","qwen-audio-3.0-tts-plus-longyanhuixiao":"龙焱辉潇","qwen-audio-3.0-tts-plus-longmulinghong":"龙暮凌虹","qwen-audio-3.0-tts-plus-longchengxutao":"龙澄旭桃","qwen-audio-3.0-tts-plus-longxiaosongyu":"龙潇松雨","qwen-audio-3.0-tts-plus-longyantongxi":"龙妍彤溪","qwen-audio-3.0-tts-plus-longxueronghui":"龙雪蓉晦","qwen-audio-3.0-tts-plus-longyitingyan":"龙漪汀焱","qwen-audio-3.0-tts-plus-longyijinhong":"龙翼瑾鸿","qwen-audio-3.0-tts-plus-longlanghuishuang":"龙朗辉霜","qwen-audio-3.0-tts-plus-longluyueqin":"龙露玥琴","qwen-audio-3.0-tts-plus-longjinlianji":"龙瑾莲霁","qwen-audio-3.0-tts-plus-longyueximu":"龙玥溪暮","qwen-audio-3.0-tts-plus-longlanjunxu":"龙岚珺旭","qwen-audio-3.0-tts-plus-longlanhuihui":"龙兰辉晦","qwen-audio-3.0-tts-plus-longxiaohehui":"龙霄鹤晖","qwen-audio-3.0-tts-plus-longlanxuanxian":"龙兰暄弦","qwen-audio-3.0-tts-plus-longhuixuanyan":"龙晖暄燕","qwen-audio-3.0-tts-plus-longxingyujun":"龙星羽珺","qwen-audio-3.0-tts-plus-longyanyuantao":"龙妍渊桃","qwen-audio-3.0-tts-plus-longsongquanxuan":"龙松泉璇","qwen-audio-3.0-tts-plus-longxiaomohong":"龙潇沫虹","qwen-audio-3.0-tts-plus-longxinyanshuo":"龙昕妍烁","qwen-audio-3.0-tts-plus-longsongbaifeng":"龙松柏枫","qwen-audio-3.0-tts-plus-longjiquexue":"龙霁鹊雪","qwen-audio-3.0-tts-plus-longlangjixuan":"龙朗霁萱","qwen-audio-3.0-tts-plus-longlanxiaqing":"龙岚霞晴","qwen-audio-3.0-tts-plus-longjunlingtao":"龙珺岭桃","qwen-audio-3.0-tts-plus-longfengjinhe":"龙峰瑾鹤","qwen-audio-3.0-tts-plus-longbaixingyu":"龙柏杏煜","qwen-audio-3.0-tts-plus-longshuanghuichuan":"龙霜晖川","qwen-audio-3.0-tts-plus-longlingzhengtong":"龙凌筝彤","qwen-audio-3.0-tts-plus-longjinxilan":"龙瑾溪嵐","qwen-audio-3.0-tts-plus-longqingxiangju":"龙晴湘菊","qwen-audio-3.0-tts-plus-longyaozhiqing":"龙瑶芷晴","qwen-audio-3.0-tts-plus-longdieshuangluan":"龙蝶霜鸾","qwen-audio-3.0-tts-plus-longxuanhongxi":"龙萱鸿溪","qwen-audio-3.0-tts-plus-longyueyuqin":"龙月瑜琴","qwen-audio-3.0-tts-plus-longjuhefeng":"龙菊荷风","qwen-audio-3.0-tts-plus-longxianhelan":"龙弦荷嵐","qwen-audio-3.0-tts-plus-longqingyanyun":"龙晴焱云","qwen-audio-3.0-tts-plus-longlianliusong":"龙莲柳松","qwen-audio-3.0-tts-plus-longzhujinxuan":"龙竹瑾萱","qwen-audio-3.0-tts-plus-longshuangxuandie":"龙霜萱蝶","qwen-audio-3.0-tts-plus-longluzhulan":"龙露竹澜","qwen-audio-3.0-tts-plus-longyixiangcheng":"龙熠湘澄","qwen-audio-3.0-tts-plus-longxuanyanyun":"龙璇燕云","qwen-audio-3.0-tts-plus-longxuanchengdie":"龙萱澄蝶","qwen-audio-3.0-tts-plus-longyiyulu":"龙漪羽露","qwen-audio-3.0-tts-plus-longhonglingxue":"龙鸿岭雪","qwen-audio-3.0-tts-plus-longyilianxia":"龙翼莲霞","qwen-audio-3.0-tts-plus-longlulanxuan":"龙露岚萱","qwen-audio-3.0-tts-plus-longyizhengmu":"龙熠筝暮","qwen-audio-3.0-tts-plus-longhexueling":"龙荷雪翎","qwen-audio-3.0-tts-plus-longhuishanshuo":"龙晖杉朔","qwen-audio-3.0-tts-plus-longyifenghe":"龙熠枫荷","qwen-audio-3.0-tts-plus-longfengxuanxing":"龙风璇杏","qwen-audio-3.0-tts-plus-longxueyujun":"龙雪瑜珺","qwen-audio-3.0-tts-plus-longmolinglian":"龙沫岭莲","qwen-audio-3.0-tts-plus-longjinlingshuang":"龙瑾翎霜","qwen-audio-3.0-tts-plus-longweimeiyi":"龙薇梅翼","qwen-audio-3.0-tts-plus-longxiaquehong":"龙霞鹊鸿","qwen-audio-3.0-tts-plus-longlanwangyi":"龙澜望翼","qwen-audio-3.0-tts-plus-longxiniyan":"龙溪霓燕","qwen-audio-3.0-tts-plus-longyufengmo":"龙煜枫沫","qwen-audio-3.0-tts-plus-longzhengxike":"龙筝溪珂","qwen-audio-3.0-tts-plus-longjunqingyu":"龙珺晴煜","qwen-audio-3.0-tts-plus-longtongwangque":"龙桐望鹊","qwen-audio-3.0-tts-plus-longxueniling":"龙雪霓翎","qwen-audio-3.0-tts-plus-longyuxiangxia":"龙羽湘霞","qwen-audio-3.0-tts-plus-longfenglanlu":"龙风兰露","qwen-audio-3.0-tts-plus-longyuhongche":"龙羽鸿澈","qwen-audio-3.0-tts-plus-longlangqingyi":"龙朗晴翼","qwen-audio-3.0-tts-plus-longlanquancheng":"龙嵐泉澄","qwen-audio-3.0-tts-plus-longluanyuxu":"龙鸾瑜旭","qwen-audio-3.0-tts-plus-longtinghongxiao":"龙汀鸿霄","qwen-audio-3.0-tts-plus-longfuhuiqing":"龙芙晦晴","qwen-audio-3.0-tts-plus-longwangyuanxing":"龙望渊杏","qwen-audio-3.0-tts-plus-longquanqingshan":"龙泉晴杉","qwen-audio-3.0-tts-plus-longyaoshuoyu":"龙瑶朔瑜","qwen-audio-3.0-tts-plus-longhuiluling":"龙晦露凌","qwen-audio-3.0-tts-plus-longlinbaitong":"龙琳柏彤","qwen-audio-3.0-tts-plus-longyuxiangzhi":"龙羽湘芷","qwen-audio-3.0-tts-plus-longhexuanlan":"龙荷萱澜","qwen-audio-3.0-tts-plus-longlingchengyi":"龙凌澄翼","qwen-audio-3.0-tts-plus-longyanyaolu":"龙焱瑶露","qwen-audio-3.0-tts-plus-longtongjichuan":"龙彤霁川","qwen-audio-3.0-tts-plus-longlinchengquan":"龙麟澄泉","qwen-audio-3.0-tts-plus-longhuiquanqing":"龙晖泉晴","qwen-audio-3.0-tts-plus-longlanlingcan":"龙兰凌璨","qwen-audio-3.0-tts-plus-longlanquexiao":"龙兰雀潇","qwen-audio-3.0-tts-plus-longmeitingsong":"龙梅汀松","qwen-audio-3.0-tts-plus-longbaikehui":"龙柏珂晦","qwen-audio-3.0-tts-plus-longtingjinxi":"龙汀瑾溪","qwen-audio-3.0-tts-plus-longcanlingying":"龙璨凌莹","qwen-audio-3.0-tts-plus-longyanlianyao":"龙焱涟瑶","qwen-audio-3.0-tts-plus-longximusong":"龙曦暮松","qwen-audio-3.0-tts-plus-longchexueyue":"龙澈雪月","qwen-audio-3.0-tts-plus-longhuichengfu":"龙晖澄芙","qwen-audio-3.0-tts-plus-longchengdieshuo":"龙澄蝶烁","qwen-audio-3.0-tts-plus-longlanyimo":"龙澜熠沫","qwen-audio-3.0-tts-plus-longchuanrongshuo":"龙川蓉朔","qwen-audio-3.0-tts-plus-longxiuquanwang":"龙岫泉望","qwen-audio-3.0-tts-plus-longquediechuan":"龙鹊蝶川","qwen-audio-3.0-tts-plus-longyanyuju":"龙妍煜菊","qwen-audio-3.0-tts-plus-longnilanfeng":"龙霓岚凤","qwen-audio-3.0-tts-plus-longxiangxiaozheng":"龙湘霄筝","qwen-audio-3.0-tts-plus-longfengmeiwei":"龙峰梅薇","qwen-audio-3.0-tts-plus-longjuqinshuang":"龙菊琴霜","qwen-audio-3.0-tts-plus-longyandierong":"龙焱蝶蓉","qwen-audio-3.0-tts-plus-longkechengji":"龙珂澄霁","qwen-audio-3.0-tts-plus-longlanbailan":"龙嵐柏澜","qwen-audio-3.0-tts-plus-longlanjunxing":"龙澜珺星","qwen-audio-3.0-tts-plus-longshuangjinlan":"龙霜瑾澜","qwen-audio-3.0-tts-plus-longjinlianxiao":"龙瑾涟晓","qwen-audio-3.0-tts-plus-longlanfengyu":"龙嵐凤羽","qwen-audio-3.0-tts-plus-longshuangchexiao":"龙霜澈霄","qwen-audio-3.0-tts-plus-longlingjinquan":"龙凌瑾泉","qwen-audio-3.0-tts-plus-longlanlingying":"龙嵐凌莹","qwen-audio-3.0-tts-plus-longlanqinluan":"龙兰琴鸾","qwen-audio-3.0-tts-plus-longxiaoyulan":"龙霄羽岚","qwen-audio-3.0-tts-plus-longyuxiangfeng":"龙煜湘凤","qwen-audio-3.0-tts-plus-longxuefenghe":"龙雪风荷","qwen-audio-3.0-tts-plus-longlingtingxiu":"龙岭汀岫","qwen-audio-3.0-tts-plus-longkeyanyu":"龙珂焱瑜","qwen-audio-3.0-tts-plus-longyanhonglin":"龙焱虹琳","qwen-audio-3.0-tts-plus-longxiaoxianglian":"龙潇湘涟","qwen-audio-3.0-tts-plus-longlingxingyi":"龙岭星翼","qwen-audio-3.0-tts-plus-longdiemujun":"龙蝶暮珺","qwen-audio-3.0-tts-plus-longhuilingfu":"龙辉岭芙","qwen-audio-3.0-tts-plus-longjishuangmu":"龙霁霜暮","qwen-audio-3.0-tts-plus-longjushuorong":"龙菊朔蓉","qwen-audio-3.0-tts-plus-longtaoxingque":"龙桃星鹊","qwen-audio-3.0-tts-plus-longsonglinwang":"龙松麟望","qwen-audio-3.0-tts-plus-longxiaoyanling":"龙潇焱岭","qwen-audio-3.0-tts-plus-longhuiheting":"龙晦荷汀","qwen-audio-3.0-tts-plus-longxinchuanyi":"龙昕川漪","qwen-audio-3.0-tts-plus-longshanxiulian":"龙杉岫涟","qwen-audio-3.0-tts-plus-longlangjishuo":"龙朗霁朔","qwen-audio-3.0-tts-plus-longyanchuantao":"龙焱川桃","qwen-audio-3.0-tts-plus-longxiaolinzhi":"龙霄琳芷","qwen-audio-3.0-tts-plus-longhuiyingwang":"龙晦樱望","qwen-audio-3.0-tts-plus-longyuchuanlan":"龙瑜川岚","qwen-audio-3.0-tts-plus-longjinmeicheng":"龙瑾梅澄","qwen-audio-3.0-tts-plus-longluanlanju":"龙鸾岚菊","qwen-audio-3.0-tts-plus-longjintongxi":"龙瑾彤溪","qwen-audio-3.0-tts-plus-longxulianxia":"龙旭莲霞","qwen-audio-3.0-tts-plus-longxinglianwei":"龙杏涟薇","qwen-audio-3.0-tts-plus-longweihezheng":"龙薇荷筝","qwen-audio-3.0-tts-plus-longrongshuangxuan":"龙蓉霜暄","qwen-audio-3.0-tts-plus-longcanruishuang":"龙璨蕊霜","qwen-audio-3.0-tts-plus-longyuetongling":"龙玥彤岭","qwen-audio-3.0-tts-plus-longyunlingbai":"龙云凌柏","qwen-audio-3.0-tts-plus-longchuanxuxing":"龙川旭杏","qwen-audio-3.0-tts-plus-longkejinhui":"龙珂瑾晖","qwen-audio-3.0-tts-plus-longxuchengrui":"龙旭澄蕊","qwen-audio-3.0-tts-plus-longshandiefeng":"龙杉蝶风","qwen-audio-3.0-tts-plus-longlanfengxia":"龙澜枫霞","qwen-audio-3.0-tts-plus-longfengxiaolin":"龙风晓琳","qwen-audio-3.0-tts-plus-longyuejinxiu":"龙玥瑾岫","qwen-audio-3.0-tts-plus-longhexiaofeng":"龙荷潇峰","qwen-audio-3.0-tts-plus-longzhuyuebai":"龙竹玥柏","qwen-audio-3.0-tts-plus-longhuiliantong":"龙晖莲彤","qwen-audio-3.0-tts-plus-longhongyanxuan":"龙虹妍璇","qwen-audio-3.0-tts-plus-longshanyancan":"龙杉焱璨","qwen-audio-3.0-tts-plus-longxiangkeyao":"龙湘珂瑶","qwen-audio-3.0-tts-plus-longfenghechuan":"龙枫荷川","qwen-audio-3.0-tts-plus-longyunfuhong":"龙云芙鸿","qwen-audio-3.0-tts-plus-longlanweiyue":"龙岚薇玥","qwen-audio-3.0-tts-plus-longfuxuyu":"龙芙旭羽","qwen-audio-3.0-tts-plus-longyuxuanmei":"龙雨暄梅","qwen-audio-3.0-tts-plus-longbaifengshuo":"龙柏凤朔","qwen-audio-3.0-tts-plus-longwangmeican":"龙望梅璨","qwen-audio-3.0-tts-plus-longyanzhihe":"龙焱芷荷","qwen-audio-3.0-tts-plus-longxiuxiayu":"龙岫霞煜","qwen-audio-3.0-tts-plus-longxianlingling":"龙弦凌岭","qwen-audio-3.0-tts-plus-longlanrongshuo":"龙嵐蓉朔","qwen-audio-3.0-tts-plus-longyiqinghui":"龙漪晴晦","qwen-audio-3.0-tts-plus-longchezhuyu":"龙澈竹雨","qwen-audio-3.0-tts-plus-longchengliansong":"龙澄涟松","qwen-audio-3.0-tts-plus-longtingquezhu":"龙汀鹊竹","qwen-audio-3.0-tts-plus-longtongmuyuan":"龙彤暮渊","qwen-audio-3.0-tts-plus-longyuxiulan":"龙雨岫兰","qwen-audio-3.0-tts-plus-longxiucheyu":"龙岫澈雨","qwen-audio-3.0-tts-plus-longlangjunji":"龙朗珺霁","qwen-audio-3.0-tts-plus-longlianyunxia":"龙莲云霞","qwen-audio-3.0-tts-plus-longmoyulu":"龙沫雨露","qwen-audio-3.0-tts-plus-longjinlinfeng":"龙瑾麟枫","qwen-audio-3.0-tts-plus-longqinghexi":"龙晴鹤溪","qwen-audio-3.0-tts-plus-longyilanni":"龙漪兰霓","qwen-audio-3.0-tts-plus-longlanxinglin":"龙岚星琳","qwen-audio-3.0-tts-plus-longjimoyan":"龙霁沫燕","qwen-audio-3.0-tts-plus-longruirongxiu":"龙蕊蓉岫","qwen-audio-3.0-tts-plus-longyingtaoji":"龙莹桃霁","qwen-audio-3.0-tts-plus-longfengxindie":"龙风昕蝶","qwen-audio-3.0-tts-plus-longxuanyinglu":"龙萱樱露","qwen-audio-3.0-tts-plus-longqinghuilang":"龙晴辉朗","qwen-audio-3.0-tts-plus-longronghongxue":"龙蓉虹雪","qwen-audio-3.0-tts-plus-longruimoliu":"龙蕊沫柳","qwen-audio-3.0-tts-plus-longhexiaoxuan":"龙荷潇璇","qwen-audio-3.0-tts-plus-longchengyuhui":"龙澄瑜辉","qwen-audio-3.0-tts-plus-longxuanlinju":"龙萱琳菊","qwen-audio-3.0-tts-plus-longlinlinying":"龙麟琳莹","qwen-audio-3.0-tts-plus-longyilangyan":"龙熠朗燕","qwen-audio-3.0-tts-plus-longshuanglanhui":"龙霜岚晖","qwen-audio-3.0-tts-plus-longyiyuxian":"龙漪瑜弦","qwen-audio-3.0-tts-plus-longsonglinhe":"龙松琳鹤","qwen-audio-3.0-tts-plus-longxuanzhilin":"龙萱芷琳","qwen-audio-3.0-tts-plus-longfengyuxiao":"龙峰雨霄","qwen-audio-3.0-tts-plus-longxiaoyihe":"龙霄漪荷","qwen-audio-3.0-tts-plus-longlianyingyue":"龙莲樱玥","qwen-audio-3.0-tts-plus-longqingyiyao":"龙晴翼瑶","qwen-audio-3.0-tts-plus-longshuangweihe":"龙霜薇鹤","qwen-audio-3.0-tts-plus-longquantaolan":"龙泉桃嵐","qwen-audio-3.0-tts-plus-longchuanyingyue":"龙川樱玥","qwen-audio-3.0-tts-plus-longliutaohong":"龙柳桃虹","qwen-audio-3.0-tts-plus-longrongxianyu":"龙蓉弦煜","qwen-audio-3.0-tts-plus-longluanxuanling":"龙鸾萱凌","qwen-audio-3.0-tts-plus-longhefenglian":"龙鹤峰涟","qwen-audio-3.0-tts-plus-longjunfuyu":"龙珺芙羽","qwen-audio-3.0-tts-plus-longfengqinji":"龙峰琴霁","qwen-audio-3.0-tts-plus-longyingyiyu":"龙樱翼瑜","qwen-audio-3.0-tts-plus-longchezhihong":"龙澈芷虹","qwen-audio-3.0-tts-plus-longfulingmu":"龙芙凌暮","qwen-audio-3.0-tts-plus-longxuansongxing":"龙璇松杏","qwen-audio-3.0-tts-plus-longhecherong":"龙鹤澈蓉","qwen-audio-3.0-tts-plus-longlianlanyuan":"龙莲嵐渊","qwen-audio-3.0-tts-plus-longxiutongni":"龙岫桐霓","qwen-audio-3.0-tts-plus-longtongheji":"龙桐荷霁","qwen-audio-3.0-tts-plus-longfengmohui":"龙枫沫晖","qwen-audio-3.0-tts-plus-longquanxuanshuang":"龙泉暄霜","qwen-audio-3.0-tts-plus-longlinheyi":"龙麟荷熠","qwen-audio-3.0-tts-plus-longhuisongxiao":"龙晦松晓","qwen-audio-3.0-tts-plus-longyiyushuo":"龙翼雨烁","qwen-audio-3.0-tts-plus-longxinyuanxing":"龙昕渊星","qwen-audio-3.0-tts-plus-longxiaoxingyi":"龙晓星漪","qwen-audio-3.0-tts-plus-longlianjinxing":"龙涟瑾星","qwen-audio-3.0-tts-plus-longshanzhengqin":"龙杉筝琴","qwen-audio-3.0-tts-plus-longxuantaoshuo":"龙萱桃烁","qwen-audio-3.0-tts-plus-longlingweiluan":"龙翎薇鸾","qwen-audio-3.0-tts-plus-longfengxiuche":"龙凤岫澈","qwen-audio-3.0-tts-plus-longlinshuoxi":"龙琳朔溪","qwen-audio-3.0-tts-plus-longyaofenghe":"龙瑶凤鹤","qwen-audio-3.0-tts-plus-longyucanxiao":"龙雨璨晓","qwen-audio-3.0-tts-plus-longxilanque":"龙溪澜雀","qwen-audio-3.0-tts-plus-longcheqinyi":"龙澈琴漪","qwen-audio-3.0-tts-plus-longxuequanshuo":"龙雪泉朔","qwen-audio-3.0-tts-plus-longshanyuxing":"龙杉瑜星","qwen-audio-3.0-tts-plus-longlantongluan":"龙岚彤鸾","qwen-audio-3.0-tts-plus-longbaichexuan":"龙柏澈萱","qwen-audio-3.0-tts-plus-longlangmoyue":"龙朗沫玥","qwen-audio-3.0-tts-plus-longwangjixi":"龙望霁溪","qwen-audio-3.0-tts-plus-longshuangqinque":"龙霜琴雀","qwen-audio-3.0-tts-plus-longkeyuecan":"龙珂月璨","qwen-audio-3.0-tts-plus-longyuanruiling":"龙渊蕊翎","qwen-audio-3.0-tts-plus-longquefengshuo":"龙雀枫朔","qwen-audio-3.0-tts-plus-longxishuoxuan":"龙溪烁璇","qwen-audio-3.0-tts-plus-longtongquanxi":"龙彤泉溪","qwen-audio-3.0-tts-plus-longhetongcan":"龙鹤彤璨","qwen-audio-3.0-tts-plus-longyuyuzheng":"龙瑜羽筝","qwen-audio-3.0-tts-plus-longjunqueyu":"龙珺鹊羽","qwen-audio-3.0-tts-plus-longzhenglanyao":"龙筝兰瑶","qwen-audio-3.0-tts-plus-longqingxiaoxiang":"龙晴霄湘","qwen-audio-3.0-tts-plus-longyueyaoling":"龙月瑶翎","qwen-audio-3.0-tts-plus-longlinhongxi":"龙麟鸿溪","qwen-audio-3.0-tts-plus-longchengtingtong":"龙澄汀桐","qwen-audio-3.0-tts-plus-longtonghewei":"龙桐荷薇","qwen-audio-3.0-tts-plus-longlanjulu":"龙澜菊露","qwen-audio-3.0-tts-plus-longyingdielin":"龙莹蝶琳","qwen-audio-3.0-tts-plus-longyulianrong":"龙羽莲蓉","qwen-audio-3.0-tts-plus-longhuiyanxing":"龙辉焱杏","qwen-audio-3.0-tts-plus-longquexuhui":"龙雀旭辉","qwen-audio-3.0-tts-plus-longkeyuwang":"龙珂煜望","qwen-audio-3.0-tts-plus-longyushanluan":"龙瑜杉鸾","qwen-audio-3.0-tts-plus-longweiquancheng":"龙薇泉澄","qwen-audio-3.0-tts-plus-loongolivialin":"Olivia Lin","qwen-audio-3.0-tts-plus-loonglunawang":"Luna Wang","qwen-audio-3.0-tts-plus-loongalexanderhu":"Alexander Hu","qwen-audio-3.0-tts-plus-loongnorahu":"Nora Hu","qwen-audio-3.0-tts-plus-loongadriangao":"Adrian Gao","qwen-audio-3.0-tts-plus-loongjameszhao":"James Zhao","qwen-audio-3.0-tts-plus-loongryanma":"Ryan Ma","qwen-audio-3.0-tts-plus-loongivyhu":"Ivy Hu","qwen-audio-3.0-tts-plus-longyingbaozi":"龙应宝子","qwen-audio-3.0-tts-plus-longyingyali":"龙应压力","qwen-audio-3.0-tts-plus-longyingyueyue":"龙应越越","qwen-audio-3.0-tts-plus-longyingxiaola":"龙应小辣","qwen-audio-3.0-tts-plus-longyingyifan":"龙应一帆","qwen-audio-3.0-tts-plus-longyinglanxin":"龙应岚心","qwen-audio-3.0-tts-plus-longyingmuyu":"龙应沐语","qwen-audio-3.0-tts-plus-longyingyulu":"龙应玉路","qwen-audio-3.0-tts-plus-longyingmomo":"龙应末末","qwen-audio-3.0-tts-plus-longyingshiyu":"龙应时渝","qwen-audio-3.0-tts-plus-longyinghaitai":"龙应海台","qwen-audio-3.0-tts-plus-longyinghaiyuan":"龙应海远","qwen-audio-3.0-tts-plus-longyingwumao":"龙应吾茂","Cherry":"芊悦","Serena":"苏瑶","Ethan":"晨煦","Chelsie":"千雪","Momo":"茉兔","Vivian":"十三","Moon":"月白","Maia":"四月","Kai":"凯","Nofish":"不吃鱼","Bella":"萌宝","Jennifer":"詹妮弗","Ryan":"甜茶","Katerina":"卡捷琳娜","Aiden":"艾登","Eldric":"沧明子","Mia":"Mia","Mochi":"沙小弥","Bellona":"燕铮莺","Vincent":"田叔","Bunny":"萌小姬","Neil":"阿闻","Elias":"墨讲师","Arthur":"徐大爷","Nini":"邻家妹妹","Seren":"小婉","Pip":"顽屁小孩","Stella":"少女阿月","Bodega":"博德加","Sonrisa":"索尼莎","Alek":"阿列克","Dolce":"多尔切","Sohee":"素熙","Ono":"小野杏","Lenn":"莱恩","Emilien":"埃米尔安","Andre":"安德雷","Radio":"拉迪奥·戈尔","Jada":"上海-阿珍","Dylan":"北京-晓东","Li":"南京-老李","Marcus":"陕西-秦川","Roy":"闽南-阿杰","Peter":"天津-李彼得","Sunny":"四川-晴儿","Eric":"四川-程川","Rocky":"粤语-阿强","Kiki":"粤语-阿清","longanyang":"龙安洋","longanhuan_v3":"龙安欢（V3）","longanhuan":"龙安欢","longhuhu_v3":"龙呼呼","longpaopao_v3":"龙泡泡","longjielidou_v3":"龙杰力豆","longxian_v3":"龙仙","longling_v3":"龙铃","longshanshan_v3":"龙闪闪","longniuniu_v3":"龙牛牛","longjiaxin_v3":"龙嘉欣","longjiayi_v3":"龙嘉怡","longanyue_v3":"龙安粤","longlaotie_v3":"龙老铁","longshange_v3":"龙陕哥","longanmin_v3":"龙安闽","loongkyong_v3":"loongkyong","loongriko_v3":"Riko","loongtomoka_v3":"loongtomoka","loongabby_v3":"loongabby","loongandy_v3":"loongandy","loongannie_v3":"loongannie","loongava_v3":"loongava","loongbeth_v3":"loongbeth","loongbetty_v3":"loongbetty","loongcally_v3":"loongcally","loongcindy_v3":"loongcindy","loongdavid_v3":"loongdavid","loongdonna_v3":"loongdonna","loongemily_v3":"loongemily","loongeric_v3":"loongeric","loongluna_v3":"loongluna","loongluca_v3":"loongluca","loongtomoya_v3":"loongtomoya","loongyuuna_v3":"Yuuna","loongyuuma_v3":"Yuuma","loongjihun_v3":"Jihun","loongindah_v3":"loongindah","longfei_v3":"龙飞","longyingxiao_v3":"龙应笑","longyingxun_v3":"龙应询","longyingjing_v3":"龙应静","longyingling_v3":"龙应聆","longyingtao_v3":"龙应桃","longxiaochun_v3":"龙小淳","longxiaoxia_v3":"龙小夏","longyumi_v3":"YUMI","longanyun_v3":"龙安昀","longanwen_v3":"龙安温","longanli_v3":"龙安莉","longanlang_v3":"龙安朗","longyingmu_v3":"龙应沐","longantai_v3":"龙安台","longhua_v3":"龙华","longcheng_v3":"龙橙","longze_v3":"龙泽","longzhe_v3":"龙哲","longyan_v3":"龙颜","longxing_v3":"龙星","longtian_v3":"龙天","longwan_v3":"龙婉","longqiang_v3":"龙嫱","longfeifei_v3":"龙菲菲","longhao_v3":"龙浩","longanrou_v3":"龙安柔","longhan_v3":"龙寒","longanzhi_v3":"龙安智","longanling_v3":"龙安灵","longanya_v3":"龙安雅","longanqin_v3":"龙安亲","longmiao_v3":"龙妙","longsanshu_v3":"龙三叔","longyuan_v3":"龙媛","longyue_v3":"龙悦","longxiu_v3":"龙修","longnan_v3":"龙楠","longwanjun_v3":"龙婉君","longyichen_v3":"龙逸尘","longlaobo_v3":"龙老伯","longlaoyi_v3":"龙老姨","longjiqi_v3":"龙机器","longhouge_v3":"龙猴哥","longdaiyu_v3":"龙黛玉","longanran_v3":"龙安燃","longanxuan_v3":"龙安宣","longshuo_v3":"龙硕","longshu_v3":"龙书","loongbella_v3":"Bella3.0","longyingxiao":"龙应笑","longjiqi":"龙机器","longhouge":"龙猴哥","longjixin":"龙机心","longanyue":"龙安粤","longshange":"龙陕哥","longanmin":"龙安敏","longdaiyu":"龙黛玉","longgaoseng":"龙高僧","longanli":"龙安莉","longanlang":"龙安朗","longanwen":"龙安温","longanyun":"龙安昀","longyumi_v2":"YUMI","longxiaochun_v2":"龙小淳","longxiaoxia_v2":"龙小夏","longyichen":"龙逸尘","longwanjun":"龙婉君","longlaobo":"龙老伯","longlaoyi":"龙老姨","longbaizhi":"龙白芷","longsanshu":"龙三叔","longxiu_v2":"龙修","longmiao_v2":"龙妙","longyue_v2":"龙悦","longnan_v2":"龙楠","longyuan_v2":"龙媛","longanqin":"龙安亲","longanya":"龙安雅","longanshuo":"龙安朔","longanling":"龙安灵","longanzhi":"龙安智","longanrou":"龙安柔","longqiang_v2":"龙嫱","longhan_v2":"龙寒","longxing_v2":"龙星","longhua_v2":"龙华","longwan_v2":"龙婉","longcheng_v2":"龙橙","longfeifei_v2":"龙菲菲","longxiaocheng_v2":"龙小诚","longzhe_v2":"龙哲","longyan_v2":"龙颜","longtian_v2":"龙天","longze_v2":"龙泽","longshao_v2":"龙邵","longhao_v2":"龙浩","kabuleshen_v2":"龙深","longhuhu":"龙呼呼","longanpei":"龙安培","longwangwang":"龙汪汪","longpaopao":"龙泡泡","longshanshan":"龙闪闪","longniuniu":"龙牛牛","longyingmu":"龙应沐","longyingxun":"龙应询","longyingcui":"龙应催","longyingda":"龙应答","longyingjing":"龙应静","longyingyan":"龙应严","longyingtian":"龙应甜","longyingbing":"龙应冰","longyingtao":"龙应桃","longyingling":"龙应聆","longanran":"龙安燃","longanxuan":"龙安宣","longanchong":"龙安冲","longanping":"龙安萍","longjielidou_v2":"龙杰力豆","longling_v2":"龙铃","longke_v2":"龙可","longxian_v2":"龙仙","longlaotie_v2":"龙老铁","longjiayi_v2":"龙嘉怡","longtao_v2":"龙桃","longfei_v2":"龙飞","libai_v2":"李白","longjin_v2":"龙津","longshu_v2":"龙书","loongbella_v2":"Bella2.0","longshuo_v2":"龙硕","longxiaobai_v2":"龙小白","longjing_v2":"龙婧","loongstella_v2":"loongstella","loongyuuna_v2":"loongyuuna","loongyuuma_v2":"loongyuuma","loongjihun_v2":"loongjihun","loongeva_v2":"loongeva","loongbrian_v2":"loongbrian","loongluna_v2":"loongluna","loongluca_v2":"loongluca","loongemily_v2":"loongemily","loongeric_v2":"loongeric","loongabby_v2":"loongabby","loongannie_v2":"loongannie","loongandy_v2":"loongandy","loongava_v2":"loongava","loongbeth_v2":"loongbeth","loongbetty_v2":"loongbetty","loongcindy_v2":"loongcindy","loongcally_v2":"loongcally","loongdavid_v2":"loongdavid","loongdonna_v2":"loongdonna","loongkyong_v2":"loongkyong","loongtomoka_v2":"loongtomoka","loongtomoya_v2":"loongtomoya","male-qn-qingse":"青涩青年音色","male-qn-jingying":"精英青年音色","male-qn-badao":"霸道青年音色","male-qn-daxuesheng":"青年大学生音色","female-shaonv":"少女音色","female-yujie":"御姐音色","female-chengshu":"成熟女性音色","female-tianmei":"甜美女性音色","male-qn-qingse-jingpin":"青涩青年音色-beta","male-qn-jingying-jingpin":"精英青年音色-beta","male-qn-badao-jingpin":"霸道青年音色-beta","male-qn-daxuesheng-jingpin":"青年大学生音色-beta","female-shaonv-jingpin":"少女音色-beta","female-yujie-jingpin":"御姐音色-beta","female-chengshu-jingpin":"成熟女性音色-beta","female-tianmei-jingpin":"甜美女性音色-beta","clever_boy":"聪明男童","cute_boy":"可爱男童","lovely_girl":"萌萌女童","cartoon_pig":"卡通猪小琪","bingjiao_didi":"病娇弟弟","junlang_nanyou":"俊朗男友","chunzhen_xuedi":"纯真学弟","lengdan_xiongzhang":"冷淡学长","badao_shaoye":"霸道少爷","tianxin_xiaoling":"甜心小玲","qiaopi_mengmei":"俏皮萌妹","wumei_yujie":"妩媚御姐","diadia_xuemei":"嗲嗲学妹","danya_xuejie":"淡雅学姐","Chinese (Mandarin)_Reliable_Executive":"沉稳高管","Chinese (Mandarin)_News_Anchor":"新闻女声","Chinese (Mandarin)_Mature_Woman":"傲娇御姐","Chinese (Mandarin)_Unrestrained_Young_Man":"不羁青年","Arrogant_Miss":"嚣张小姐","Robot_Armor":"机械战甲","Chinese (Mandarin)_Kind-hearted_Antie":"热心大婶","Chinese (Mandarin)_HK_Flight_Attendant":"港普空姐","Chinese (Mandarin)_Humorous_Elder":"搞笑大爷","Chinese (Mandarin)_Gentleman":"温润男声","Chinese (Mandarin)_Warm_Bestie":"温暖闺蜜","Chinese (Mandarin)_Male_Announcer":"播报男声","Chinese (Mandarin)_Sweet_Lady":"甜美女声","Chinese (Mandarin)_Southern_Young_Man":"南方小哥","Chinese (Mandarin)_Wise_Women":"阅历姐姐","Chinese (Mandarin)_Gentle_Youth":"温润青年","Chinese (Mandarin)_Warm_Girl":"温暖少女","Chinese (Mandarin)_Kind-hearted_Elder":"花甲奶奶","Chinese (Mandarin)_Cute_Spirit":"憨憨萌兽","Chinese (Mandarin)_Radio_Host":"电台男主播","Chinese (Mandarin)_Lyrical_Voice":"抒情男声","Chinese (Mandarin)_Straightforward_Boy":"率真弟弟","Chinese (Mandarin)_Sincere_Adult":"真诚青年","Chinese (Mandarin)_Gentle_Senior":"温柔学姐","Chinese (Mandarin)_Stubborn_Friend":"嘴硬竹马","Chinese (Mandarin)_Crisp_Girl":"清脆少女","Chinese (Mandarin)_Pure-hearted_Boy":"清澈邻家弟弟","Chinese (Mandarin)_Soft_Girl":"软软女孩","Cantonese_ProfessionalHost（F)":"专业女主持","Cantonese_GentleLady":"温柔女声","Cantonese_ProfessionalHost（M)":"专业男主持","Cantonese_PlayfulMan":"活泼男声","Cantonese_CuteGirl":"可爱女孩","Cantonese_KindWoman":"善良女声","Santa_Claus":"Santa Claus","Grinch":"Grinch","Rudolph":"Rudolph","Arnold":"Arnold","Charming_Santa":"Charming Santa","Charming_Lady":"Charming Lady","Sweet_Girl":"Sweet Girl","Cute_Elf":"Cute Elf","Attractive_Girl":"Attractive Girl","Serene_Woman":"Serene Woman","English_Trustworthy_Man":"Trustworthy Man","English_Graceful_Lady":"Graceful Lady","English_Aussie_Bloke":"Aussie Bloke","English_Whispering_girl":"Whispering girl","English_Diligent_Man":"Diligent Man","English_Gentle-voiced_man":"Gentle-voiced man","Japanese_IntellectualSenior":"Intellectual Senior","Japanese_DecisivePrincess":"Decisive Princess","Japanese_LoyalKnight":"Loyal Knight","Japanese_DominantMan":"Dominant Man","Japanese_SeriousCommander":"Serious Commander","Japanese_ColdQueen":"Cold Queen","Japanese_DependableWoman":"Dependable Woman","Japanese_GentleButler":"Gentle Butler","Japanese_KindLady":"Kind Lady","Japanese_CalmLady":"Calm Lady","Japanese_OptimisticYouth":"Optimistic Youth","Japanese_GenerousIzakayaOwner":"Generous Izakaya Owner","Japanese_SportyStudent":"Sporty Student","Japanese_InnocentBoy":"Innocent Boy","Japanese_GracefulMaiden":"Graceful Maiden","Korean_SweetGirl":"Sweet Girl","Korean_CheerfulBoyfriend":"Cheerful Boyfriend","Korean_EnchantingSister":"Enchanting Sister","Korean_ShyGirl":"Shy Girl","Korean_ReliableSister":"Reliable Sister","Korean_StrictBoss":"Strict Boss","Korean_SassyGirl":"Sassy Girl","Korean_ChildhoodFriendGirl":"Childhood Friend Girl","Korean_PlayboyCharmer":"Playboy Charmer","Korean_ElegantPrincess":"Elegant Princess","Korean_BraveFemaleWarrior":"Brave Female Warrior","Korean_BraveYouth":"Brave Youth","Korean_CalmLady":"Calm Lady","Korean_EnthusiasticTeen":"Enthusiastic Teen","Korean_SoothingLady":"Soothing Lady","Korean_IntellectualSenior":"Intellectual Senior","Korean_LonelyWarrior":"Lonely Warrior","Korean_MatureLady":"Mature Lady","Korean_InnocentBoy":"Innocent Boy","Korean_CharmingSister":"Charming Sister","Korean_AthleticStudent":"Athletic Student","Korean_BraveAdventurer":"Brave Adventurer","Korean_CalmGentleman":"Calm Gentleman","Korean_WiseElf":"Wise Elf","Korean_CheerfulCoolJunior":"Cheerful Cool Junior","Korean_DecisiveQueen":"Decisive Queen","Korean_ColdYoungMan":"Cold Young Man","Korean_MysteriousGirl":"Mysterious Girl","Korean_QuirkyGirl":"Quirky Girl","Korean_ConsiderateSenior":"Considerate Senior","Korean_CheerfulLittleSister":"Cheerful Little Sister","Korean_DominantMan":"Dominant Man","Korean_AirheadedGirl":"Airheaded Girl","Korean_ReliableYouth":"Reliable Youth","Korean_FriendlyBigSister":"Friendly Big Sister","Korean_GentleBoss":"Gentle Boss","Korean_ColdGirl":"Cold Girl","Korean_HaughtyLady":"Haughty Lady","Korean_CharmingElderSister":"Charming Elder Sister","Korean_IntellectualMan":"Intellectual Man","Korean_CaringWoman":"Caring Woman","Korean_WiseTeacher":"Wise Teacher","Korean_ConfidentBoss":"Confident Boss","Korean_AthleticGirl":"Athletic Girl","Korean_PossessiveMan":"Possessive Man","Korean_GentleWoman":"Gentle Woman","Korean_CockyGuy":"Cocky Guy","Korean_ThoughtfulWoman":"Thoughtful Woman","Korean_OptimisticYouth":"Optimistic Youth","Spanish_SereneWoman":"Serene Woman","Spanish_MaturePartner":"Mature Partner","Spanish_CaptivatingStoryteller":"Captivating Storyteller","Spanish_Narrator":"Narrator","Spanish_WiseScholar":"Wise Scholar","Spanish_Kind-heartedGirl":"Kind-hearted Girl","Spanish_DeterminedManager":"Determined Manager","Spanish_BossyLeader":"Bossy Leader","Spanish_ReservedYoungMan":"Reserved Young Man","Spanish_ConfidentWoman":"Confident Woman","Spanish_ThoughtfulMan":"Thoughtful Man","Spanish_Strong-WilledBoy":"Strong-willed Boy","Spanish_SophisticatedLady":"Sophisticated Lady","Spanish_RationalMan":"Rational Man","Spanish_AnimeCharacter":"Anime Character","Spanish_Deep-tonedMan":"Deep-toned Man","Spanish_Fussyhostess":"Fussy hostess","Spanish_SincereTeen":"Sincere Teen","Spanish_FrankLady":"Frank Lady","Spanish_Comedian":"Comedian","Spanish_Debator":"Debator","Spanish_ToughBoss":"Tough Boss","Spanish_Wiselady":"Wise Lady","Spanish_Steadymentor":"Steady Mentor","Spanish_Jovialman":"Jovial Man","Spanish_SantaClaus":"Santa Claus","Spanish_Rudolph":"Rudolph","Spanish_Intonategirl":"Intonate Girl","Spanish_Arnold":"Arnold","Spanish_Ghost":"Ghost","Spanish_HumorousElder":"Humorous Elder","Spanish_EnergeticBoy":"Energetic Boy","Spanish_WhimsicalGirl":"Whimsical Girl","Spanish_StrictBoss":"Strict Boss","Spanish_ReliableMan":"Reliable Man","Spanish_SereneElder":"Serene Elder","Spanish_AngryMan":"Angry Man","Spanish_AssertiveQueen":"Assertive Queen","Spanish_CaringGirlfriend":"Caring Girlfriend","Spanish_PowerfulSoldier":"Powerful Soldier","Spanish_PassionateWarrior":"Passionate Warrior","Spanish_ChattyGirl":"Chatty Girl","Spanish_RomanticHusband":"Romantic Husband","Spanish_CompellingGirl":"Compelling Girl","Spanish_PowerfulVeteran":"Powerful Veteran","Spanish_SensibleManager":"Sensible Manager","Spanish_ThoughtfulLady":"Thoughtful Lady","Portuguese_SentimentalLady":"Sentimental Lady","Portuguese_BossyLeader":"Bossy Leader","Portuguese_Wiselady":"Wise lady","Portuguese_Strong-WilledBoy":"Strong-willed Boy","Portuguese_Deep-VoicedGentleman":"Deep-voiced Gentleman","Portuguese_UpsetGirl":"Upset Girl","Portuguese_PassionateWarrior":"Passionate Warrior","Portuguese_AnimeCharacter":"Anime Character","Portuguese_ConfidentWoman":"Confident Woman","Portuguese_AngryMan":"Angry Man","Portuguese_CaptivatingStoryteller":"Captivating Storyteller","Portuguese_Godfather":"Godfather","Portuguese_ReservedYoungMan":"Reserved Young Man","Portuguese_SmartYoungGirl":"Smart Young Girl","Portuguese_Kind-heartedGirl":"Kind-hearted Girl","Portuguese_Pompouslady":"Pompous lady","Portuguese_Grinch":"Grinch","Portuguese_Debator":"Debator","Portuguese_SweetGirl":"Sweet Girl","Portuguese_AttractiveGirl":"Attractive Girl","Portuguese_ThoughtfulMan":"Thoughtful Man","Portuguese_PlayfulGirl":"Playful Girl","Portuguese_GorgeousLady":"Gorgeous Lady","Portuguese_LovelyLady":"Lovely Lady","Portuguese_SereneWoman":"Serene Woman","Portuguese_SadTeen":"Sad Teen","Portuguese_MaturePartner":"Mature Partner","Portuguese_Comedian":"Comedian","Portuguese_NaughtySchoolgirl":"Naughty Schoolgirl","Portuguese_Narrator":"Narrator","Portuguese_ToughBoss":"Tough Boss","Portuguese_Fussyhostess":"Fussy hostess","Portuguese_Dramatist":"Dramatist","Portuguese_Steadymentor":"Steady Mentor","Portuguese_Jovialman":"Jovial Man","Portuguese_CharmingQueen":"Charming Queen","Portuguese_SantaClaus":"Santa Claus","Portuguese_Rudolph":"Rudolph","Portuguese_Arnold":"Arnold","Portuguese_CharmingSanta":"Charming Santa","Portuguese_CharmingLady":"Charming Lady","Portuguese_Ghost":"Ghost","Portuguese_HumorousElder":"Humorous Elder","Portuguese_CalmLeader":"Calm Leader","Portuguese_GentleTeacher":"Gentle Teacher","Portuguese_EnergeticBoy":"Energetic Boy","Portuguese_ReliableMan":"Reliable Man","Portuguese_SereneElder":"Serene Elder","Portuguese_GrimReaper":"Grim Reaper","Portuguese_AssertiveQueen":"Assertive Queen","Portuguese_WhimsicalGirl":"Whimsical Girl","Portuguese_StressedLady":"Stressed Lady","Portuguese_FriendlyNeighbor":"Friendly Neighbor","Portuguese_CaringGirlfriend":"Caring Girlfriend","Portuguese_PowerfulSoldier":"Powerful Soldier","Portuguese_FascinatingBoy":"Fascinating Boy","Portuguese_RomanticHusband":"Romantic Husband","Portuguese_StrictBoss":"Strict Boss","Portuguese_InspiringLady":"Inspiring Lady","Portuguese_PlayfulSpirit":"Playful Spirit","Portuguese_ElegantGirl":"Elegant Girl","Portuguese_CompellingGirl":"Compelling Girl","Portuguese_PowerfulVeteran":"Powerful Veteran","Portuguese_SensibleManager":"Sensible Manager","Portuguese_ThoughtfulLady":"Thoughtful Lady","Portuguese_TheatricalActor":"Theatrical Actor","Portuguese_FragileBoy":"Fragile Boy","Portuguese_ChattyGirl":"Chatty Girl","Portuguese_Conscientiousinstructor":"Conscientious Instructor","Portuguese_RationalMan":"Rational Man","Portuguese_WiseScholar":"Wise Scholar","Portuguese_FrankLady":"Frank Lady","Portuguese_DeterminedManager":"Determined Manager","French_Male_Speech_New":"Level-Headed Man","French_Female_News Anchor":"Patient Female Presenter","French_CasualMan":"Casual Man","French_MovieLeadFemale":"Movie Lead Female","French_FemaleAnchor":"Female Anchor","French_MaleNarrator":"Male Narrator","Indonesian_SweetGirl":"Sweet Girl","Indonesian_ReservedYoungMan":"Reserved Young Man","Indonesian_CharmingGirl":"Charming Girl","Indonesian_CalmWoman":"Calm Woman","Indonesian_ConfidentWoman":"Confident Woman","Indonesian_CaringMan":"Caring Man","Indonesian_BossyLeader":"Bossy Leader","Indonesian_DeterminedBoy":"Determined Boy","Indonesian_GentleGirl":"Gentle Girl","German_FriendlyMan":"Friendly Man","German_SweetLady":"Sweet Lady","German_PlayfulMan":"Playful Man","Russian_HandsomeChildhoodFriend":"Handsome Childhood Friend","Russian_BrightHeroine":"Bright Queen","Russian_AmbitiousWoman":"Ambitious Woman","Russian_ReliableMan":"Reliable Man","Russian_CrazyQueen":"Crazy Girl","Russian_PessimisticGirl":"Pessimistic Girl","Russian_AttractiveGuy":"Attractive Guy","Russian_Bad-temperedBoy":"Bad-tempered Boy","Italian_BraveHeroine":"Brave Heroine","Italian_Narrator":"Narrator","Italian_WanderingSorcerer":"Wandering Sorcerer","Italian_DiligentLeader":"Diligent Leader","Arabic_CalmWoman":"Calm Woman","Arabic_FriendlyGuy":"Friendly Guy","Turkish_CalmWoman":"Calm Woman","Turkish_Trustworthyman":"Trustworthy man","Ukrainian_CalmWoman":"Calm Woman","Ukrainian_WiseScholar":"Wise Scholar","Dutch_kindhearted_girl":"Kind-hearted girl","Dutch_bossy_leader":"Bossy leader","Vietnamese_kindhearted_girl":"Kind-hearted girl","Thai_male_1_sample8":"Serene Man","Thai_male_2_sample2":"Friendly Man","Thai_female_1_sample1":"Confident Woman","Thai_female_2_sample2":"Energetic Woman","Polish_male_1_sample4":"Male Narrator","Polish_male_2_sample3":"Male Anchor","Polish_female_1_sample1":"Calm Woman","Polish_female_2_sample3":"Casual Woman","Romanian_male_1_sample2":"Reliable Man","Romanian_male_2_sample1":"Energetic Youth","Romanian_female_1_sample4":"Optimistic Youth","Romanian_female_2_sample1":"Gentle Woman","greek_male_1a_v1":"Thoughtful Mentor","Greek_female_1_sample1":"Gentle Lady","Greek_female_2_sample3":"Girl Next Door","czech_male_1_v1":"Assured Presenter","czech_female_5_v7":"Steadfast Narrator","czech_female_2_v2":"Elegant Lady","finnish_male_3_v1":"Upbeat Man","finnish_male_1_v2":"Friendly Boy","finnish_female_4_v1":"Assetive Woman","hindi_male_1_v2":"Trustworthy Advisor","hindi_female_2_v1":"Tranquil Woman","hindi_female_1_v2":"News Anchor","FunAudioLLM/CosyVoice2-0.5B:alex":"alex","FunAudioLLM/CosyVoice2-0.5B:benjamin":"benjamin","FunAudioLLM/CosyVoice2-0.5B:charles":"charles","FunAudioLLM/CosyVoice2-0.5B:david":"david","FunAudioLLM/CosyVoice2-0.5B:anna":"anna","FunAudioLLM/CosyVoice2-0.5B:bella":"bella","FunAudioLLM/CosyVoice2-0.5B:claire":"claire","FunAudioLLM/CosyVoice2-0.5B:diana":"diana","fnlp/MOSS-TTSD-v0.5:alex":"Alex（官方接口示例）","zh_female_vv_uranus_bigtts":"Vivi 2.0","zh_female_xiaohe_uranus_bigtts":"小何 2.0","zh_male_m191_uranus_bigtts":"云舟 2.0","zh_male_taocheng_uranus_bigtts":"小天 2.0","zh_male_liufei_uranus_bigtts":"刘飞 2.0","zh_female_sophie_uranus_bigtts":"魅力苏菲 2.0","zh_female_qingxinnvsheng_uranus_bigtts":"清新女声 2.0","zh_female_cancan_uranus_bigtts":"知性灿灿 2.0","zh_female_sajiaoxuemei_uranus_bigtts":"撒娇学妹 2.0","zh_female_tianmeixiaoyuan_uranus_bigtts":"甜美小源 2.0","zh_female_tianmeitaozi_uranus_bigtts":"甜美桃子 2.0","zh_female_shuangkuaisisi_uranus_bigtts":"爽快思思 2.0","zh_female_peiqi_uranus_bigtts":"佩奇猪 2.0","zh_female_linjianvhai_uranus_bigtts":"邻家女孩 2.0","zh_male_shaonianzixin_uranus_bigtts":"少年梓辛 2.0","zh_male_sunwukong_uranus_bigtts":"猴哥 2.0","zh_female_yingyujiaoxue_uranus_bigtts":"Tina老师 2.0","zh_female_kefunvsheng_uranus_bigtts":"暖阳女声 2.0","zh_female_xiaoxue_uranus_bigtts":"儿童绘本 2.0","zh_male_dayi_uranus_bigtts":"大壹 2.0","zh_female_mizai_uranus_bigtts":"黑猫侦探社咪仔 2.0","zh_female_jitangnv_uranus_bigtts":"鸡汤女 2.0","zh_female_meilinvyou_uranus_bigtts":"魅力女友 2.0","zh_female_liuchangnv_uranus_bigtts":"流畅女声 2.0","zh_male_ruyayichen_uranus_bigtts":"儒雅逸辰 2.0","en_male_tim_uranus_bigtts":"Tim","en_female_dacey_uranus_bigtts":"Dacey","en_female_stokie_uranus_bigtts":"Stokie","zh_female_wenroumama_uranus_bigtts":"温柔妈妈 2.0","zh_male_jieshuoxiaoming_uranus_bigtts":"解说小明 2.0","zh_female_tvbnv_uranus_bigtts":"TVB女声 2.0","zh_male_yizhipiannan_uranus_bigtts":"译制片男 2.0","zh_female_qiaopinv_uranus_bigtts":"俏皮女声 2.0","zh_female_zhishuaiyingzi_uranus_bigtts":"直率英子 2.0","zh_male_linjiananhai_uranus_bigtts":"邻家男孩 2.0","zh_male_silang_uranus_bigtts":"四郎 2.0","zh_male_ruyaqingnian_uranus_bigtts":"儒雅青年 2.0","zh_male_qingcang_uranus_bigtts":"擎苍 2.0","zh_male_xionger_uranus_bigtts":"熊二 2.0","zh_female_yingtaowanzi_uranus_bigtts":"樱桃丸子 2.0","zh_male_wennuanahu_uranus_bigtts":"温暖阿虎 2.0","zh_male_naiqimengwa_uranus_bigtts":"奶气萌娃 2.0","zh_female_popo_uranus_bigtts":"婆婆 2.0","zh_female_gaolengyujie_uranus_bigtts":"高冷御姐 2.0","zh_male_aojiaobazong_uranus_bigtts":"傲娇霸总 2.0","zh_male_lanyinmianbao_uranus_bigtts":"懒音绵宝 2.0","zh_male_fanjuanqingnian_uranus_bigtts":"反卷青年 2.0","zh_female_wenroushunv_uranus_bigtts":"温柔淑女 2.0","zh_female_gufengshaoyu_uranus_bigtts":"古风少御 2.0","zh_male_huolixiaoge_uranus_bigtts":"活力小哥 2.0","zh_male_baqiqingshu_uranus_bigtts":"霸气青叔 2.0","zh_male_xuanyijieshuo_uranus_bigtts":"悬疑解说 2.0","zh_female_mengyatou_uranus_bigtts":"萌丫头 2.0","zh_female_tiexinnvsheng_uranus_bigtts":"贴心女声 2.0","zh_female_jitangmei_uranus_bigtts":"鸡汤妹妹 2.0","zh_male_cixingjieshuonan_uranus_bigtts":"磁性解说男声 2.0","zh_male_liangsangmengzai_uranus_bigtts":"亮嗓萌仔 2.0","zh_female_kailangjiejie_uranus_bigtts":"开朗姐姐 2.0","zh_male_gaolengchenwen_uranus_bigtts":"高冷沉稳 2.0","zh_male_shenyeboke_uranus_bigtts":"深夜播客 2.0","zh_male_lubanqihao_uranus_bigtts":"鲁班七号 2.0","zh_female_jiaochuannv_uranus_bigtts":"娇喘女声 2.0","zh_female_linxiao_uranus_bigtts":"林潇 2.0","zh_female_lingling_uranus_bigtts":"玲玲姐姐 2.0","zh_female_chunribu_uranus_bigtts":"春日部姐姐 2.0","zh_male_tangseng_uranus_bigtts":"唐僧 2.0","zh_male_zhuangzhou_uranus_bigtts":"庄周 2.0","zh_male_kailangdidi_uranus_bigtts":"开朗弟弟 2.0","zh_male_zhubajie_uranus_bigtts":"猪八戒 2.0","zh_female_ganmaodianyin_uranus_bigtts":"感冒电音姐姐 2.0","zh_female_chanmeinv_uranus_bigtts":"谄媚女声 2.0","zh_female_nvleishen_uranus_bigtts":"女雷神 2.0","zh_female_qinqienv_uranus_bigtts":"亲切女声 2.0","zh_male_kuailexiaodong_uranus_bigtts":"快乐小东 2.0","zh_male_kailangxuezhang_uranus_bigtts":"开朗学长 2.0","zh_male_youyoujunzi_uranus_bigtts":"悠悠君子 2.0","zh_female_wenjingmaomao_uranus_bigtts":"文静毛毛 2.0","zh_female_zhixingnv_uranus_bigtts":"知性女声 2.0","zh_male_qingshuangnanda_uranus_bigtts":"清爽男大 2.0","zh_male_yuanboxiaoshu_uranus_bigtts":"渊博小叔 2.0","zh_male_yangguangqingnian_uranus_bigtts":"阳光青年 2.0","zh_female_qingchezizi_uranus_bigtts":"清澈梓梓 2.0","zh_female_tianmeiyueyue_uranus_bigtts":"甜美悦悦 2.0","zh_female_xinlingjitang_uranus_bigtts":"心灵鸡汤 2.0","zh_male_wenrouxiaoge_uranus_bigtts":"温柔小哥 2.0","zh_female_roumeinvyou_uranus_bigtts":"柔美女友 2.0","zh_male_dongfanghaoran_uranus_bigtts":"东方浩然 2.0","zh_female_wenrouxiaoya_uranus_bigtts":"温柔小雅 2.0","zh_male_tiancaitongsheng_uranus_bigtts":"天才童声 2.0","zh_female_wuzetian_uranus_bigtts":"武则天 2.0","zh_female_gujie_uranus_bigtts":"顾姐 2.0","zh_male_guanggaojieshuo_uranus_bigtts":"广告解说 2.0","zh_female_shaoergushi_uranus_bigtts":"少儿故事 2.0","ICL_uranus_en_female_charlie_tob":"Charlie 2.0","ICL_uranus_en_male_ethan_tob":"Ethan 2.0","ICL_uranus_en_male_alastor_tob":"Alastor 2.0","ICL_uranus_en_male_chucky_tob":"Chucky 2.0","ICL_uranus_en_male_noah_tob":"Noah 2.0","ICL_uranus_en_male_jigsaw_tob":"Jigsaw 2.0","ICL_uranus_en_male_clown_man_tob":"Clown Man 2.0","ICL_uranus_en_male_cartoon_chef_tob":"Cartoon Chef 2.0","ICL_uranus_en_male_frosty_man_tob":"Frosty Man 2.0","ICL_uranus_en_male_the_grinch_tob":"The Grinch 2.0","ICL_uranus_en_male_kevin_mccallister_tob":"Kevin McCallister 2.0","ICL_uranus_en_male_michael_tob":"Michael 2.0","ICL_uranus_en_male_big_boogie_tob":"Big Boogie 2.0","ICL_uranus_en_male_xavier_tob":"Xavier 2.0","ICL_uranus_en_male_zayne_tob":"Zayne 2.0","ICL_uranus_zh_female_kefuwanjun_tob":"客服婉君 2.0","ICL_uranus_zh_female_yingxiaokefu_v2_tob":"营销小楠 2.0","ICL_uranus_zh_female_aojiaonvyou_tob":"傲娇女友 2.0","ICL_uranus_zh_female_aomanjiaosheng_tob":"傲慢娇声 2.0","ICL_uranus_zh_female_xiemeinvwang_tob":"邪魅女王 2.0","ICL_uranus_zh_female_bingjiaojiejie_tob":"病娇姐姐 2.0","ICL_uranus_zh_female_bingjiaomengmei_tob":"病娇萌妹 2.0","ICL_uranus_zh_female_bingruoshaonv_tob":"病弱少女 2.0","ICL_uranus_zh_female_chengshuwenrou_tob":"成熟温柔 2.0","ICL_uranus_zh_female_chengshujiejie_tob":"成熟姐姐 2.0","ICL_uranus_zh_female_chunzhenshaonv_tob":"纯真少女 2.0","ICL_uranus_zh_female_chunchenvsheng_tob":"纯澈女生 2.0","ICL_uranus_zh_female_wumeikeren_tob":"妩媚可人 2.0","ICL_uranus_zh_female_guaiqiaokeer_tob":"乖巧可儿 2.0","ICL_uranus_zh_female_heainainai_tob":"和蔼奶奶 2.0","ICL_uranus_zh_female_huopodiaoman_tob":"活泼刁蛮 2.0","ICL_uranus_zh_female_huoponvhai_tob":"活泼女孩 2.0","ICL_uranus_zh_female_jiaohannvwang_tob":"娇憨女王 2.0","ICL_uranus_zh_female_jiaoruoluoli_tob":"娇弱萝莉 2.0","ICL_uranus_zh_female_jiaxiaozi_tob":"假小子 2.0","ICL_uranus_zh_female_jinglingxiangdao_tob":"精灵向导 2.0","ICL_uranus_zh_female_kailangtingting_tob":"开朗婷婷 2.0","ICL_uranus_zh_female_kefunvshengwenhecuishou_tob":"外呼凌凌 2.0","ICL_uranus_zh_female_kaixinxiaohong_tob":"开心小鸿 2.0","ICL_uranus_zh_female_keainvsheng_tob":"可爱女生 2.0","ICL_uranus_zh_female_lingdongxinxin_tob":"灵动欣欣 2.0","ICL_uranus_zh_female_linjuayi_tob":"邻居阿姨 2.0","ICL_uranus_zh_female_tianmeijiaoqiao_tob":"甜美娇俏 2.0","ICL_uranus_zh_female_qinglenggaoya_tob":"清冷高雅 2.0","ICL_uranus_zh_female_lixingyuanzi_tob":"理性圆子 2.0","ICL_uranus_zh_female_xingganmeihuo_tob":"性感魅惑 2.0","ICL_uranus_zh_female_nuanxinqianqian_tob":"暖心茜茜 2.0","ICL_uranus_zh_female_nuanxinxuejie_tob":"暖心学姐 2.0","ICL_uranus_zh_female_qingtianmeimei_tob":"清甜莓莓 2.0","ICL_uranus_zh_female_qingtiantaotao_tob":"清甜桃桃 2.0","ICL_uranus_zh_female_qingxixiaoxue_tob":"清晰小雪 2.0","ICL_uranus_zh_female_qingxinshaonv_tob":"倾心少女 2.0","ICL_uranus_zh_female_rouguhunshi_tob":"柔骨魂师 2.0","ICL_uranus_zh_female_ruanmengtangtang_tob":"软萌糖糖 2.0","ICL_uranus_zh_female_ruanmengtuanzi_tob":"软萌团子 2.0","ICL_uranus_zh_female_tianmeihuopo_tob":"甜美活泼 2.0","ICL_uranus_zh_female_tianmeixiaoju_tob":"甜美小橘 2.0","ICL_uranus_zh_female_tianmeixiaoyu_tob":"甜美小雨 2.0","ICL_uranus_zh_female_tiaopigongzhu_tob":"调皮公主 2.0","ICL_uranus_zh_female_tiexinnvyou_tob":"贴心女友 2.0","ICL_uranus_zh_female_wenrounvshen_tob":"温柔女神 2.0","ICL_uranus_zh_female_wenrouwenya_tob":"温柔文雅 2.0","ICL_uranus_zh_female_zhixinjiejie_tob":"知心姐姐 2.0","ICL_uranus_zh_female_wumeiyujie_tob":"妩媚御姐 2.0","ICL_uranus_zh_female_yuanqitianmei_tob":"元气甜妹 2.0","ICL_uranus_zh_female_xiemeiyujie_tob":"邪魅御姐 2.0","ICL_uranus_zh_female_xingganyujie_tob":"性感御姐 2.0","ICL_uranus_zh_female_xiuliqianqian_tob":"秀丽倩倩 2.0","ICL_uranus_zh_female_tiexinguimi_tob":"贴心闺蜜 2.0","ICL_uranus_zh_female_tiexinmeimei_tob":"贴心妹妹 2.0","ICL_uranus_zh_female_wenroubaiyueguang_tob":"温柔白月光 2.0","ICL_uranus_zh_female_chuliannvyou_tob":"初恋女友 2.0","ICL_uranus_zh_female_zhixingwenwan_tob":"知性温婉 2.0","ICL_uranus_zh_male_aoqilingren_tob":"傲气凌人 2.0","ICL_uranus_zh_male_anrenqinzhu_tob":"黯刃秦主 2.0","ICL_uranus_zh_male_aojiaogongzi_tob":"傲娇公子 2.0","ICL_uranus_zh_male_aojiaojingying_tob":"傲娇精英 2.0","ICL_uranus_zh_male_aomanqingnian_tob":"傲慢青年 2.0","ICL_uranus_zh_male_aomanshaoye_tob":"傲慢少爷 2.0","ICL_uranus_zh_male_zhenbiandiyu_tob":"枕边低语 2.0","ICL_uranus_zh_male_badaoshaoye_tob":"霸道少爷 2.0","ICL_uranus_zh_male_badaozongcai_tob":"霸道总裁 2.0","ICL_uranus_zh_male_bingjiaobailian_tob":"病娇白莲 2.0","ICL_uranus_zh_male_bingjiaodidi_tob":"病娇弟弟 2.0","ICL_uranus_zh_male_bingjiaogege_tob":"病娇哥哥 2.0","ICL_uranus_zh_male_bingjiaonanyou_tob":"病娇男友 2.0","ICL_uranus_zh_male_bingjiaoshaonian_tob":"病娇少年 2.0","ICL_uranus_zh_male_bingruogongzi_tob":"病弱公子 2.0","ICL_uranus_zh_male_bingruoshaonian_tob":"病弱少年 2.0","ICL_uranus_zh_male_bujiqingnian_tob":"不羁青年 2.0","ICL_uranus_zh_male_chunhoudiyin_tob":"醇厚低音 2.0","ICL_uranus_zh_male_paoxiaoxiaoge_tob":"咆哮小哥 2.0","ICL_uranus_zh_male_yangyang_tob":"炀炀 2.0","ICL_uranus_zh_male_chanruoshaoye_tob":"孱弱少爷 2.0","ICL_uranus_zh_male_chengshuzongcai_tob":"成熟总裁 2.0","ICL_uranus_zh_male_chenwenmingzai_tob":"沉稳明仔 2.0","ICL_uranus_zh_male_qingyisugan_tob":"清逸苏感 2.0","ICL_uranus_zh_male_chunzhenxuedi_tob":"纯真学弟 2.0","ICL_uranus_zh_male_cixingnansang_tob":"磁性男嗓 2.0","ICL_uranus_zh_male_cujingnansheng_tob":"醋精男生 2.0","ICL_uranus_zh_male_cujingnanyou_tob":"醋精男友 2.0","ICL_uranus_zh_male_diyinchenyu_tob":"低音沉郁 2.0","ICL_uranus_zh_male_fengfashaonian_tob":"风发少年 2.0","ICL_uranus_zh_male_ruyagongzi_tob":"儒雅公子 2.0","ICL_uranus_zh_male_fuheigongzi_tob":"腹黑公子 2.0","ICL_uranus_zh_male_ganjingshaonian_tob":"干净少年 2.0","ICL_uranus_zh_male_gaolengzongcai_tob":"高冷总裁 2.0","ICL_uranus_zh_male_guaogongzi_tob":"孤傲公子 2.0","ICL_uranus_zh_male_gugaogongzi_tob":"孤高公子 2.0","ICL_uranus_zh_male_guiyishenmi_tob":"诡异神秘 2.0","ICL_uranus_zh_male_guzhibingjiao_tob":"固执病娇 2.0","ICL_uranus_zh_male_hanhoudunshi_tob":"憨厚敦实 2.0","ICL_uranus_zh_male_huoliqingnian_tob":"活力青年 2.0","ICL_uranus_zh_male_huoponanyou_tob":"活泼男友 2.0","ICL_uranus_zh_male_huoposhuanglang_tob":"活泼爽朗 2.0","ICL_uranus_zh_male_huzishushu_tob":"胡子叔叔 2.0","ICL_uranus_zh_male_jijiazhineng_tob":"机甲智能 2.0","ICL_uranus_zh_male_jingyingqingnian_tob":"精英青年 2.0","ICL_uranus_zh_male_junyigongzi_tob":"俊逸公子 2.0","ICL_uranus_zh_male_kailangqingkuai_tob":"开朗轻快 2.0","ICL_uranus_zh_male_kailangqingnian_tob":"开朗青年 2.0","ICL_uranus_zh_male_lanyincaohunshi_tob":"蓝银草魂师 2.0","ICL_uranus_zh_male_lengaozongcai_tob":"冷傲总裁 2.0","ICL_uranus_zh_male_lengdanshuli_tob":"冷淡疏离 2.0","ICL_uranus_zh_male_lengjungaozhi_tob":"冷峻高智 2.0","ICL_uranus_zh_male_lengjunshangsi_tob":"冷峻上司 2.0","ICL_uranus_zh_male_lengkugege_tob":"冷酷哥哥 2.0","ICL_uranus_zh_male_lenglianxiongzhang_tob":"冷脸兄长 2.0","ICL_uranus_zh_male_lenglianxueba_tob":"冷脸学霸 2.0","ICL_uranus_zh_male_lengmonanyou_tob":"冷漠男友 2.0","ICL_uranus_zh_male_lengmoxiongzhang_tob":"冷漠兄长 2.0","ICL_uranus_zh_male_lingyunqingnian_tob":"凌云青年 2.0","ICL_uranus_zh_male_qinglengjingui_tob":"清冷矜贵 2.0","ICL_uranus_zh_male_lvchaxiaoge_tob":"绿茶小哥 2.0","ICL_uranus_zh_male_mengdongqingnian_tob":"懵懂青年 2.0","ICL_uranus_zh_male_menyoupingxiaoge_tob":"闷油瓶小哥 2.0","ICL_uranus_zh_male_xiaozhangxiaoge_tob":"嚣张小哥 2.0","ICL_uranus_zh_male_nianrennanyou_tob":"粘人男友 2.0","ICL_uranus_zh_male_neiliancaijun_tob":"内敛才俊 2.0","ICL_uranus_zh_male_nuanxintitie_tob":"暖心体贴 2.0","ICL_uranus_zh_male_pianpiangongzi_tob":"翩翩公子 2.0","ICL_uranus_zh_male_chenwenyouya_tob":"沉稳优雅 2.0","ICL_uranus_zh_male_qingsexiaosheng_tob":"青涩小生 2.0","ICL_uranus_zh_male_qingseqingnian_tob":"青涩青年 2.0","ICL_uranus_zh_male_qingshuangshaonian_tob":"清爽少年 2.0","ICL_uranus_zh_male_qingxinbobo_tob":"清新波波 2.0","ICL_uranus_zh_male_qinqieqingnian_tob":"亲切青年 2.0","ICL_uranus_zh_male_qinqiexiaozhuo_tob":"亲切小卓 2.0","ICL_uranus_zh_male_qinglangwenrun_tob":"清朗温润 2.0","ICL_uranus_zh_male_rexueshaonian_tob":"热血少年 2.0","ICL_uranus_zh_male_ruyacaijun_tob":"儒雅才俊 2.0","ICL_uranus_zh_male_ruyajunzi_tob":"儒雅君子 2.0","ICL_uranus_zh_male_ruyazongcai_tob":"儒雅总裁 2.0","ICL_uranus_zh_male_sajiaonansheng_tob":"撒娇男生 2.0","ICL_uranus_zh_male_sajiaonanyou_tob":"撒娇男友 2.0","ICL_uranus_zh_male_sajiaonianren_tob":"撒娇粘人 2.0","ICL_uranus_zh_male_satuoqingnian_tob":"洒脱青年 2.0","ICL_uranus_zh_male_shaonianjiangjun_tob":"少年将军 2.0","ICL_uranus_zh_male_shenchenzongcai_tob":"深沉总裁 2.0","ICL_uranus_zh_male_jilingxiaohuo_tob":"机灵小伙 2.0","ICL_uranus_zh_male_shenmifashi_tob":"神秘法师 2.0","ICL_uranus_zh_male_shuaizhenxiaohuo_tob":"率真小伙 2.0","ICL_uranus_zh_male_shuanglangxiaoyang_tob":"爽朗小阳 2.0","ICL_uranus_zh_male_dichenqianquan_tob":"低沉缱绻 2.0","ICL_uranus_zh_male_siwenqingnian_tob":"斯文青年 2.0","ICL_uranus_zh_male_tianxinanyou_tob":"甜系男友 2.0","ICL_uranus_zh_male_tiexinnanyou_tob":"贴心男友 2.0","ICL_uranus_zh_male_wenrounantongzhuo_tob":"温柔男同桌 2.0","ICL_uranus_zh_male_wenrounanyou_tob":"温柔男友 2.0","ICL_uranus_zh_male_wenrouxuezhang_tob":"温柔学长 2.0","ICL_uranus_zh_male_wenrunxuezhe_tob":"温润学者 2.0","ICL_uranus_zh_male_wenshunshaonian_tob":"温顺少年 2.0","ICL_uranus_zh_male_guayanxiaoge_tob":"寡言小哥 2.0","ICL_uranus_zh_male_xiaohouye_tob":"小侯爷 2.0","ICL_uranus_zh_male_naiqixiaosheng_tob":"奶气小生 2.0","ICL_uranus_zh_male_xiaosasuixing_tob":"潇洒随性 2.0","ICL_uranus_zh_male_wenrouneilian_tob":"温柔内敛 2.0","ICL_uranus_zh_male_xuebanantongzhuo_tob":"学霸男同桌 2.0","ICL_uranus_zh_male_xuebatongzhuo_tob":"学霸同桌 2.0","ICL_uranus_zh_male_yangguangyangyang_tob":"阳光洋洋 2.0","ICL_uranus_zh_male_wennuanshaonian_tob":"温暖少年 2.0","ICL_uranus_zh_male_yiqishaonian_tob":"意气少年 2.0","ICL_uranus_zh_male_younidashu_tob":"油腻大叔 2.0","ICL_uranus_zh_male_youmodaye_tob":"幽默大爷 2.0","ICL_uranus_zh_male_youmoshushu_tob":"幽默叔叔 2.0","ICL_uranus_zh_male_youroubangzhu_tob":"优柔帮主 2.0","ICL_uranus_zh_male_yourougongzi_tob":"优柔公子 2.0","ICL_uranus_zh_male_yuanqishaonian_tob":"元气少年 2.0","ICL_uranus_zh_male_zhangjianjunzi_tob":"仗剑君子 2.0","ICL_uranus_zh_male_zhangjianxiake_tob":"仗剑侠客 2.0","ICL_uranus_zh_male_zhengzhiqingnian_tob":"正直青年 2.0","ICL_uranus_zh_male_zhishuaiqingnian_tob":"直率青年 2.0","ICL_uranus_zh_male_zhongerqingnian_tob":"中二青年 2.0","ICL_uranus_zh_male_zifuqingnian_tob":"自负青年 2.0","ICL_uranus_zh_male_zixinqingnian_tob":"自信青年 2.0","ICL_uranus_zh_male_tiancaitongzhuo_tob":"天才同桌 2.0","ICL_uranus_zh_male_qingxinmumu_tob":"清新沐沐 2.0","ICL_uranus_zh_female_wenwanshanshan_tob":"温婉珊珊 2.0","ICL_uranus_zh_female_reqingaina_tob":"热情艾娜 2.0","ICL_uranus_zh_male_shuanglangshaonian_tob":"爽朗少年 2.0","ICL_uranus_zh_female_qingyingduoduo_tob":"轻盈朵朵 2.0","id_female_cesna_uranus_bigtts":"Cesna","id_male_ikbal_uranus_bigtts":"Ikbal","vi_female_f01507b_uranus_bigtts":"Hannah","es_male_mariano_uranus_bigtts":"Mariano","es_female_romina_uranus_bigtts":"Romina","ms_male_hazeem_uranus_bigtts":"Hazeem","ms_female_qis_uranus_bigtts":"Qis","th_male_angpao_uranus_bigtts":"Angpao","th_female_elle_uranus_bigtts":"Elle","th_female_cake_uranus_bigtts":"Cake","th_male_paran_uranus_bigtts":"Paran","id_female_prisma_uranus_bigtts":"Prisma","en_male_ryan_uranus_bigtts":"Ryan","ja_male_yusuke_uranus_bigtts":"Yusuke","mx_male_migu_uranus_bigtts":"Migu","it_male_luca_uranus_bigtts":"Luca","it_male_enzo2_uranus_bigtts":"Enzo2","es_male_angel_uranus_bigtts":"Angel","es_male_francisc_uranus_bigtts":"Francisc","ar_female_dina_uranus_bigtts":"Dina","ar_female_fatma_uranus_bigtts":"Fatma","ar_male_youssef_uranus_bigtts":"Youssef","de_female_bv081_uranus_bigtts":"Stella","de_male_sven_uranus_bigtts":"Sven","en_male_alberto_uranus_bigtts":"Alberto","en_male_alex_uranus_bigtts":"Alex","en_female_allison_uranus_bigtts":"Allison","en_male_bill_jones_corey_uranus_bigtts":"Bill","en_male_brad_pitt_p1_uranus_bigtts":"Brad_Pitt","en_female_brittney_uranus_bigtts":"Brittney","en_female_brittney_pimintel_uranus_bigtts":"Zoe","en_male_bruce_uranus_bigtts":"Adrian","en_male_chandler_p1_uranus_bigtts":"Leo","en_male_cowboy_john_b_uranus_bigtts":"John","en_male_david_uranus_bigtts":"David","en_male_diyuwenrounan_uranus_bigtts":"Julian","en_male_godfather_uranus_bigtts":"Godfather","en_male_gollum_uranus_bigtts":"Gollum","en_male_hades_uranus_bigtts":"Beau","en_female_hayley_uranus_bigtts":"Hayley","en_male_jamie_uranus_bigtts":"Jamie","en_female_jane_uranus_bigtts":"Jane","en_female_jenny_uranus_bigtts":"Jenny","en_male_jidongchuanjiaoshi_uranus_bigtts":"Blaze","en_male_jimmy_uranus_bigtts":"Jimmy","en_female_joanne_uranus_bigtts":"Joanne","en_male_joker_uranus_bigtts":"Joker","en_male_josh_uranus_bigtts":"Josh","en_male_josh_coery_uranus_bigtts":"Josiah","en_male_kevin_uranus_bigtts":"Kevin","en_male_knightley_uranus_bigtts":"Knightley","en_female_lana_del_rey_kelley_d_p1_uranus_bigtts":"Lynn","en_female_lana_del_rey_parky_s_p1_uranus_bigtts":"Ivy","en_male_marcus_uranus_bigtts":"Marcus","en_female_mel_uranus_bigtts":"Mel","en_male_michael_uranus_bigtts":"Hank","en_male_michael_kevin_uranus_bigtts":"Michael_Kevin","en_female_myra_uranus_bigtts":"Myra","en_female_myra_cmb_uranus_bigtts":"Sunny","en_female_nadia_uranus_bigtts":"Blair","en_female_natasha_uranus_bigtts":"Natasha","en_female_rachel_p1_uranus_bigtts":"Rachel","en_male_ronald_uranus_bigtts":"Ronald","en_male_russell_uranus_bigtts":"Russell","en_female_scarlet_p1_uranus_bigtts":"Scarlet","en_female_sharron_uranus_bigtts":"Sharron","en_male_simba_p1_uranus_bigtts":"Simba","en_female_skye_uranus_bigtts":"Skye","en_male_tom_hiddleston_p1_uranus_bigtts":"Tom","en_male_valentino_uranus_bigtts":"Valentino","en_male_valentino_corey_uranus_bigtts":"Clark","en_female_wenrouzhishijieshuonv_uranus_bigtts":"Megan","en_female_xinwenjieshuonv_uranus_bigtts":"Kayla","en_male_yangguangjieshuonan_uranus_bigtts":"Dylan","en_female_zendaya_p1_uranus_bigtts":"Zendaya","es_female_bv084_uranus_bigtts":"Gracie","es_male_dani_uranus_bigtts":"Dani","es_male_guillem_uranus_bigtts":"Guillem","es_female_ht_mx_f6_uranus_bigtts":"Marisol","fr_female_fr_bv078_uranus_bigtts":"Simone","fr_female_fr_f47_uranus_bigtts":"Camille","fr_male_fr_m29_uranus_bigtts":"Maurice","fr_male_usseau_uranus_bigtts":"Usseau","id_male_bv160_uranus_bigtts":"Rocco","id_male_bv160dialogue_uranus_bigtts":"Jude","id_male_bv160narration_uranus_bigtts":"Hugo","id_female_bv161_uranus_bigtts":"Clara","id_female_bv161dialogue_uranus_bigtts":"Sylvia","id_female_bv161narration_uranus_bigtts":"Celeste","id_female_bv164_uranus_bigtts":"Crew","id_male_bv164dialogue_uranus_bigtts":"Elian","id_male_bv164narration_uranus_bigtts":"Ronan","id_female_f20_uranus_bigtts":"Chloe","id_male_han_uranus_bigtts":"Han","id_male_m08_uranus_bigtts":"Kyle","id_female_phulia_uranus_bigtts":"Phulia","ja_female_bv024_uranus_bigtts":"Bonnie","ja_female_bv520_uranus_bigtts":"Poppy","ja_female_bv521_uranus_bigtts":"Aoi","ja_female_bv522_uranus_bigtts":"Hana","ja_female_bv523_uranus_bigtts":"Lily","ja_male_bv524_uranus_bigtts":"Ken","ja_female_minimi_uranus_bigtts":"Minimi","ja_female_shirou_uranus_bigtts":"Shirou","ko_male_bv545_uranus_bigtts":"Jay","ko_female_bv546_uranus_bigtts":"Momo","ko_male_m03_uranus_bigtts":"Minho","ko_male_shane_uranus_bigtts":"Shane","ms_male_ham_uranus_bigtts":"Ham","ms_male_naim_uranus_bigtts":"Naim","mx_female_bv065_uranus_bigtts":"Irene","mx_male_bv165dialogue_uranus_bigtts":"Diego","mx_male_bv165narrator_uranus_bigtts":"Marcos","mx_female_bv166dialogue_uranus_bigtts":"Lucy","mx_female_bv166emotion_uranus_bigtts":"Rosa","mx_female_bv166narrator_uranus_bigtts":"Freya","mx_male_felipe_uranus_bigtts":"Felipe","mx_male_ht_mx_m012_uranus_bigtts":"Derek","mx_female_leslie_uranus_bigtts":"Leslie","mx_male_marcelo_uranus_bigtts":"Marcelo","pt_male_bv172_uranus_bigtts":"Sam","pt_male_bv172dialogue_uranus_bigtts":"Walter","pt_male_bv172emotion_uranus_bigtts":"Vincent","pt_male_bv172narrator_uranus_bigtts":"Miles","pt_female_bv173_uranus_bigtts":"Diana","pt_female_bv173dialogue_uranus_bigtts":"Elena","pt_female_bv173emotion_uranus_bigtts":"Lola","pt_female_bv173narrator_uranus_bigtts":"Emma","pt_female_bv530_uranus_bigtts":"Sofia","pt_male_bv531_uranus_bigtts":"Arthur","pt_female_mari_uranus_bigtts":"Mari","pt_male_martins_uranus_bigtts":"Toby","pt_male_rael_uranus_bigtts":"Rael","ru_female_af07_uranus_bigtts":"Amelia","ru_female_irinae_uranus_bigtts":"Irinae","ru_male_pavel_uranus_bigtts":"Pavel","ru_female_sophie_uranus_bigtts":"Ksenia","ru_male_vlad_uranus_bigtts":"Silas","th_female_bv568_angry_uranus_bigtts":"Valeria","th_female_bv568_fear_uranus_bigtts":"Iris","th_female_bv568_happy_uranus_bigtts":"Zara","th_female_bv568_hate_uranus_bigtts":"Valentina","th_female_bv568_neutral_uranus_bigtts":"Mildred","th_female_bv568_sad_uranus_bigtts":"Lydia","th_female_bv568_suprise_uranus_bigtts":"Phoebe","tl_female_annika_uranus_bigtts":"Annika","tl_male_ed_uranus_bigtts":"Ed","tl_female_hervie_uranus_bigtts":"Hervie","vi_female_hong_uranus_bigtts":"Hong","vi_female_ling_uranus_bigtts":"Ling","vi_female_linh_uranus_bigtts":"Linh","vi_female_partner_uranus_bigtts":"Partner","vi_female_ruan_uranus_bigtts":"Ruan","vi_female_wu_uranus_bigtts":"Wu","vi_male_wumg_uranus_bigtts":"Wumg","it_male_enzo_uranus_bigtts":"Enzo","mimo_default":"mimo_default","冰糖":"冰糖","茉莉":"茉莉","苏打":"苏打","白桦":"白桦","Chloe":"Chloe","Milo":"Milo","Dean":"Dean","ref-sample-1":"音色素材 1","ref-sample-2":"音色素材 2","ref-sample-3":"音色素材 3","ref-sample-4":"音色素材 4","ref-sample-5":"音色素材 5","ref-sample-6":"音色素材 6","ref-sample-7":"音色素材 7","ref-hinata-shaonv":"日向雏田·少女（中文）","hinata-tencent":"雏田(腾讯云克隆)","Chinese_wenrounvxing":"治愈博主","Chinese_huolishaonv":"元气少女","Chinese_worker_female":"班味女社畜","Chinese_patitent_teacher":"温柔女教师","Chinese_sweet_girl_nv1":"甜美少女","Chinese_news_anchor_nv1":"新闻主播","Chinese_crisp_podcaster_nv1":"清爽女声","moss_audio_3dee3d0c-7ce6-11f0-8ff8-2a857e2646d2":"Wary Willow","moss_audio_aaa1346a-7ce7-11f0-8e61-2e6e3c7ee85d":"Grounded Grace","Chinese (Mandarin)_IntellectualGirl":"智性少女","Chinese (Mandarin)_Warm_HeartedGirl":"热心女孩","Chinese (Mandarin)_Laid_BackGirl":"松弛女声","Chinese (Mandarin)_ExplorativeGirl":"漫游少女","Chinese (Mandarin)_BashfulGirl":"腼腆女孩"};
  var VOICE_CATALOG = {"breeze":{"models":[["breeze-tts-2","breeze-tts-2"],["breeze-tts-2-multilingual","breeze-tts-2-multilingual"]],"voices":{"breeze-tts-2":[],"breeze-tts-2-multilingual":[]}},"openai":{"models":[["gpt-4o-mini-tts","gpt-4o-mini-tts"],["gpt-4o-mini-tts-2025-12-15","gpt-4o-mini-tts-2025-12-15"],["gpt-4o-mini-tts-2025-03-20","gpt-4o-mini-tts-2025-03-20"],["tts-1","tts-1"],["tts-1-hd","tts-1-hd"]],"voices":{"gpt-4o-mini-tts":[],"gpt-4o-mini-tts-2025-12-15":[],"gpt-4o-mini-tts-2025-03-20":[],"tts-1":[["alloy","alloy"],["ash","ash"],["coral","coral"],["echo","echo"],["fable","fable"],["onyx","onyx"],["nova","nova"],["sage","sage"],["shimmer","shimmer"]],"tts-1-hd":[["alloy","alloy"],["ash","ash"],["coral","coral"],["echo","echo"],["fable","fable"],["onyx","onyx"],["nova","nova"],["sage","sage"],["shimmer","shimmer"]]}},"qwen":{"models":[["qwen-audio-3.1-tts-flash","qwen-audio-3.1-tts-flash"],["qwen-audio-3.1-tts-plus","qwen-audio-3.1-tts-plus"],["qwen-audio-3.0-tts-flash","qwen-audio-3.0-tts-flash"],["qwen-audio-3.0-tts-plus","qwen-audio-3.0-tts-plus"],["qwen3-tts-flash","qwen3-tts-flash"],["qwen3-tts-instruct-flash","qwen3-tts-instruct-flash"],["qwen3-tts-instruct-flash-realtime","qwen3-tts-instruct-flash-realtime"],["qwen-tts","qwen-tts"],["qwen3-tts-vc-realtime-2026-01-15","qwen3-tts-vc-realtime-2026-01-15"],["qwen3-tts-flash-realtime","qwen3-tts-flash-realtime"]],"voices":{"qwen-audio-3.1-tts-flash":[["longanhuan_v3.1","龙安欢_v3.1"],["longanlingxin_v3.1","龙安灵心_v3.1"],["longanfengyue_v3.1","龙安风悦_v3.1"],["xunanchuan_v3.1","许南川"],["yuxiaoyun_v3.1","于小云"],["qiaoxiaojiao_v3.1","乔小娇"],["xiaxiaochen_v3.1","夏小晨"],["anmingyuan_v3.1","安明远"],["wenhuaiqing_v3.1","温怀清"],["anxiaolan_v3.1","安小岚"],["xieshurou_v3.1","谢舒柔"],["baiqinglan_v3.1","白清岚"],["xuyuyuan_v3.1","许玉远"],["anruorou_v3.1","安若柔"],["wenhuaizhi_v3.1","闻怀之"],["xiaoxingzhi_v3.1","萧行之"],["guyunshu_v3.1","顾云舒"],["huozhuoshi_v3.1","霍拙石"],["yeqinghe_v3.1","叶清禾"],["yunhuanhuan_v3.1","云欢欢"],["xuxiaoqiao_v3.1","徐小俏"],["baianran_v3.1","白安然"],["xuyanchu_v3.1","许言初"],["yezhiqing_v3.1","叶知晴"],["andi_v3.1","安迪"],["anyuqing_v3.1","安语晴"],["linxiaoling_v3.1","林小灵"],["longfeifei_v3.1","龙菲菲_v3.1"],["longjing_v3.1","龙婧_v3.1"],["longqiang_v3.1","龙嫱_v3.1"],["longyan_v3.1","龙颜_v3.1"],["longxiaobai_v3.1","龙小白_v3.1"],["longyue_v3.1","龙悦_v3.1"],["longcheng_v3.1","龙橙_v3.1"],["longlaotie_v3.1","龙老铁_v3.1"],["longshao_v3.1","龙邵_v3.1"],["longshu_v3.1","龙书_v3.1"],["longze_v3.1","龙泽_v3.1"],["longhao_v3.1","龙浩_v3.1"],["longjin_v3.1","龙津_v3.1"],["longnan_v3.1","龙楠_v3.1"],["longshuo_v3.1","龙硕_v3.1"],["longtian_v3.1","龙天_v3.1"],["longxiaocheng_v3.1","龙小诚_v3.1"],["longke_v3.1","龙可_v3.1"],["loongbella_v3.1","Bella_v3.1"],["Emily_v3.1","Emily"],["Luna_v3.1","Luna"],["Eric_v3.1","Eric"],["Luca_v3.1","Luca"],["Abby_v3.1","Abby"],["Annie_v3.1","Annie"],["Ava_v3.1","Ava"],["Beth_v3.1","Beth"],["Betty_v3.1","Betty"],["Cally_v3.1","Cally"],["Cindy_v3.1","Cindy"],["Donna_v3.1","Donna"],["Andy_v3.1","Andy"],["Brian_v3.1","Brian"],["David_v3.1","David"],["longanyuanfei_v3.1","龙安元妃_v3.1"],["longjielidou_v3.1","龙杰力豆_v3.1"],["longanlingxi_v3.1","龙安灵希_v3.1"],["longhuohuo_v3.1","龙火火_v3.1"],["longyingtao_v3.1","龙应桃_v3.1"],["longanya_v3.1","龙安雅_v3.1"],["longwan_v3.1","龙婉_v3.1"],["longxing_v3.1","龙星_v3.1"],["longhua_v3.1","龙华_v3.1"],["longhan_v3.1","龙寒_v3.1"],["longanzhi_v3.1","龙安智_v3.1"],["longzhe_v3.1","龙哲_v3.1"],["longanyang_v3.1","龙安洋_v3.1"],["libai_v3.1","李白_v3.1"],["longling_v3.1","龙铃_v3.1"],["longniuniu_v3.1","龙牛牛_v3.1"],["longshanshan_v3.1","龙闪闪_v3.1"],["longpaopao_v3.1","龙泡泡_v3.1"],["loongstella_v3.1","loongstella_v3.1"],["longyuan_v3.1","龙媛_v3.1"],["longmiao_v3.1","龙妙_v3.1"],["longsanshu_v3.1","龙三叔_v3.1"],["longanli_v3.1","龙安莉_v3.1"],["longanwen_v3.1","龙安温_v3.1"],["longanlang_v3.1","龙安朗_v3.1"],["longxiaoxia_v3.1","龙小夏_v3.1"],["longanchong_v3.1","龙安冲_v3.1"],["qwen-audio-3.1-tts-flash-zora_bg","Zora本地名称: Зора"],["qwen-audio-3.1-tts-flash-linde_nl","Linde本地名称: Linde"],["qwen-audio-3.1-tts-flash-hajnal_hu","Hajnal本地名称: Hajnal"],["qwen-audio-3.1-tts-flash-senin_ro","Senin本地名称: Senin"],["qwen-audio-3.1-tts-flash-birk_da","Birk本地名称: Birk"],["qwen-audio-3.1-tts-flash-lipa_hr","Lipa本地名称: Lipa"],["qwen-audio-3.1-tts-flash-avgi_el","Avgi本地名称: Αυγή"],["qwen-audio-3.1-tts-flash-jitrenka_cs","Jitrenka本地名称: Jitřenka"],["qwen-audio-3.1-tts-flash-solglimt_nn","Solglimt本地名称: Solglimt"],["qwen-audio-3.1-tts-flash-glimma_sv","Glimma本地名称: Glimma"],["qwen-audio-3.1-tts-flash-svar_hi","Svar本地名称: स्वर"],["qwen-audio-3.1-tts-flash-iskra_sk","Iskra本地名称: Iskra"],["qwen-audio-3.1-tts-flash-aava_fi","Aava本地名称: Aava"],["qwen-audio-3.1-tts-flash-sahar_ur","Sahar本地名称: سحر"],["qwen-audio-3.1-tts-flash-jasna_sr","Jasna本地名称: Јасна"],["qwen-audio-3.1-tts-flash-brisa_es_mx","Brisa本地名称: Brisa"],["qwen-audio-3.1-tts-flash-ausra_lt","Ausra本地名称: Aušra"],["qwen-audio-3.1-tts-flash-rasa_lv","Rasa本地名称: Rasa"],["qwen-audio-3.1-tts-flash-deniz_tr","Deniz本地名称: Deniz"],["qwen-audio-3.1-tts-flash-ava_fa","Ava本地名称: آوا"],["qwen-audio-3.1-tts-flash-or_he","Or本地名称: אור"],["qwen-audio-3.1-tts-flash-ayalguu_mn","Ayalguu本地名称: Аялгуу"],["qwen-audio-3.1-tts-flash-zarja_sl","Zarja本地名称: Zarja"],["qwen-audio-3.1-tts-flash-ishiq_az","Ishiq本地名称: İşıq"],["qwen-audio-3.1-tts-flash-zorza_pl","Zorza本地名称: Zorza"],["qwen-audio-3.1-tts-flash-alba_ca","Alba本地名称: Alba"],["qwen-audio-3.1-tts-flash-romduol_km","Romduol本地名称: រំដួល"],["qwen-audio-3.1-tts-flash-aurora_pt_br","Aurora本地名称: Aurora"],["qwen-audio-3.1-tts-flash-dao_lo","Dao本地名称: ດາວ"],["qwen-audio-3.1-tts-flash-tsiskari_ka","Tsiskari本地名称: ცისკარი"],["qwen-audio-3.1-tts-flash-lente_af","Lente本地名称: Lente"],["qwen-audio-3.1-tts-flash-kiran_ne","Kiran本地名称: किरण"],["qwen-audio-3.1-tts-flash-zorka_be","Zorka本地名称: Зорка"],["qwen-audio-3.1-tts-flash-nilaav_ml","Nilaav本地名称: നിലാവ്"],["qwen-audio-3.1-tts-flash-staer_lb","Staer本地名称: Stär"],["qwen-audio-3.1-tts-flash-drita_sq","Drita本地名称: Drita"],["qwen-audio-3.1-tts-flash-nila_ta","Nila本地名称: நிலா"],["qwen-audio-3.1-tts-flash-aruna_si","Aruna本地名称: අරුණ"],["qwen-audio-3.1-tts-flash-vennela_te","Vennela本地名称: వెన్నెల"],["qwen-audio-3.1-tts-flash-sade_et","Sade本地名称: Säde"],["qwen-audio-3.1-tts-flash-bituon_ceb","Bituon本地名称: Bituon"],["qwen-audio-3.1-tts-flash-vedrina_bs","Vedrina本地名称: Vedrina"],["qwen-audio-3.1-tts-flash-layaung_my","LaYaung本地名称: လရောင်"],["qwen-audio-3.1-tts-flash-luys_hy","Luys本地名称: Լույս"],["qwen-audio-3.1-tts-flash-lumen_la","Lumen本地名称: Lumen"],["qwen-audio-3.1-tts-flash-birta_is","Birta本地名称: Birta"],["qwen-audio-3.1-tts-flash-zerniq_mt","Zerniq本地名称: Żerniq"],["qwen-audio-3.1-tts-flash-nuru_sw","Nuru本地名称: Nuru"],["qwen-audio-3.1-tts-flash-arai_kk","Arai本地名称: Арай"],["qwen-audio-3.1-tts-flash-zetwal_crs","Zetwal本地名称: Zetwal"],["qwen-audio-3.1-tts-flash-zoria_uk","Zoria本地名称: Зоря"]],"qwen-audio-3.1-tts-plus":[["longanlingxin_v3.1","龙安灵心_v3.1"],["xunanchuan_v3.1","许南川"],["longanhuan_v3.1","龙安欢_v3.1"],["longanfengyue_v3.1","龙安风悦_v3.1"]],"qwen-audio-3.0-tts-flash":[["longanfengyue","龙安风悦"],["longanyuanfei","龙安元妃"],["longanlingxi","龙安灵希"],["longanxiaoxin","龙安小昕"],["longanhuan_v3.6","龙安欢"],["longjielidou_v3.6","龙杰力豆"],["longpaopao_v3.6","龙泡泡"],["longhuohuo_v3.6","龙火火"],["longchuanshu_v3.6","龙川叔"],["loongmary","loongmary"],["loongeva_v3.6","loongeva"],["loongjohn","loongJohn"],["qwen-audio-3.0-tts-flash-longcanzhuyue","龙璨竹月"],["qwen-audio-3.0-tts-flash-longrongzhihe","龙蓉芷荷"],["qwen-audio-3.0-tts-flash-longlanghongmo","龙朗虹沫"],["qwen-audio-3.0-tts-flash-longfengyueyao","龙风月瑶"],["qwen-audio-3.0-tts-flash-longxiaoyuyue","龙潇煜月"],["qwen-audio-3.0-tts-flash-longtongxuxian","龙彤旭弦"],["qwen-audio-3.0-tts-flash-longzhiqingxi","龙芷晴曦"],["qwen-audio-3.0-tts-flash-longlanbaixian","龙嵐柏弦"],["qwen-audio-3.0-tts-flash-longyingsongliu","龙莹松柳"],["qwen-audio-3.0-tts-flash-longzhengyaohe","龙筝瑶鹤"],["qwen-audio-3.0-tts-flash-longlanyufu","龙岚煜芙"],["qwen-audio-3.0-tts-flash-longnixiulian","龙霓岫涟"],["qwen-audio-3.0-tts-flash-longxilingxuan","龙溪凌璇"],["qwen-audio-3.0-tts-flash-longchengtaohui","龙澄桃晦"],["qwen-audio-3.0-tts-flash-longxinruixuan","龙昕蕊璇"],["qwen-audio-3.0-tts-flash-longqinheying","龙琴鹤莹"],["qwen-audio-3.0-tts-flash-longxianshuohui","龙弦朔晖"],["qwen-audio-3.0-tts-flash-longliannirong","龙涟霓蓉"],["qwen-audio-3.0-tts-flash-longheweican","龙鹤薇璨"],["qwen-audio-3.0-tts-flash-longzhishuoke","龙芷朔珂"],["qwen-audio-3.0-tts-flash-longruifengyu","龙蕊风瑜"],["qwen-audio-3.0-tts-flash-longluliuche","龙露柳澈"],["qwen-audio-3.0-tts-flash-longliuxulan","龙柳旭澜"],["qwen-audio-3.0-tts-flash-longjufuhe","龙菊芙荷"],["qwen-audio-3.0-tts-flash-longxiamuyan","龙霞暮燕"],["qwen-audio-3.0-tts-flash-longyuzhihe","龙羽芷荷"],["qwen-audio-3.0-tts-flash-longyaolanshuang","龙瑶岚霜"],["qwen-audio-3.0-tts-flash-longsongyibai","龙松熠柏"],["qwen-audio-3.0-tts-flash-longyanhuilu","龙燕辉露"],["qwen-audio-3.0-tts-flash-longhuifengyi","龙辉峰漪"],["qwen-audio-3.0-tts-flash-longshuojizhu","龙朔霁竹"],["qwen-audio-3.0-tts-flash-longhuiyanzhu","龙晖妍竹"],["qwen-audio-3.0-tts-flash-longbaixiuyun","龙柏岫云"],["qwen-audio-3.0-tts-flash-longxiaolanshan","龙潇嵐杉"],["qwen-audio-3.0-tts-flash-longyilincan","龙熠琳璨"],["qwen-audio-3.0-tts-flash-longsongyilan","龙松翼嵐"],["qwen-audio-3.0-tts-flash-longhuikeyuan","龙辉珂渊"],["qwen-audio-3.0-tts-flash-longyujunxuan","龙羽珺萱"],["qwen-audio-3.0-tts-flash-longchexini","龙澈溪霓"],["qwen-audio-3.0-tts-flash-longlanlianlan","龙嵐涟兰"],["qwen-audio-3.0-tts-flash-longlingtongfu","龙凌桐芙"],["qwen-audio-3.0-tts-flash-longliumolan","龙柳沫岚"],["qwen-audio-3.0-tts-flash-longtongjunfeng","龙彤珺凤"],["qwen-audio-3.0-tts-flash-longquetingqing","龙鹊汀晴"],["qwen-audio-3.0-tts-flash-longzhiluyan","龙芷露妍"],["qwen-audio-3.0-tts-flash-longxizhiyun","龙曦芷云"],["qwen-audio-3.0-tts-flash-longruiloufeng","龙蕊露风"],["qwen-audio-3.0-tts-flash-longquanxiangxuan","龙泉湘萱"],["qwen-audio-3.0-tts-flash-longronglinglin","龙蓉岭麟"],["qwen-audio-3.0-tts-flash-longqinxinque","龙琴昕雀"],["qwen-audio-3.0-tts-flash-longlinfengni","龙麟峰霓"],["qwen-audio-3.0-tts-flash-longyufengni","龙雨凤霓"],["qwen-audio-3.0-tts-flash-longrongtaolian","龙蓉桃涟"],["qwen-audio-3.0-tts-flash-longyanfengying","龙燕枫莹"],["qwen-audio-3.0-tts-flash-longquanqueling","龙泉鹊凌"],["qwen-audio-3.0-tts-flash-longxumoxiao","龙旭沫晓"],["qwen-audio-3.0-tts-flash-longtonglinyuan","龙桐麟渊"],["qwen-audio-3.0-tts-flash-longfengyutong","龙凤雨桐"],["qwen-audio-3.0-tts-flash-longhongfuxiu","龙鸿芙岫"],["qwen-audio-3.0-tts-flash-longxiannixiao","龙弦霓霄"],["qwen-audio-3.0-tts-flash-longsongtaoxuan","龙松桃璇"],["qwen-audio-3.0-tts-flash-longmuhongmo","龙暮虹沫"],["qwen-audio-3.0-tts-flash-longyushuangmu","龙雨霜暮"],["qwen-audio-3.0-tts-flash-longyuxiangxi","龙雨湘溪"],["qwen-audio-3.0-tts-flash-longluhuilang","龙露辉朗"],["qwen-audio-3.0-tts-flash-longfengmeiche","龙凤梅澈"],["qwen-audio-3.0-tts-flash-longshuoxidie","龙烁溪蝶"],["qwen-audio-3.0-tts-flash-longfuyingxuan","龙芙樱暄"],["qwen-audio-3.0-tts-flash-longxuanfuluan","龙萱芙鸾"],["qwen-audio-3.0-tts-flash-longxiuyulan","龙岫瑜岚"],["qwen-audio-3.0-tts-flash-longxiushuoche","龙岫烁澈"],["qwen-audio-3.0-tts-flash-longlianliuxiao","龙涟柳潇"],["qwen-audio-3.0-tts-flash-longlanlurong","龙岚露蓉"],["qwen-audio-3.0-tts-flash-longbaiquemo","龙柏鹊沫"],["qwen-audio-3.0-tts-flash-longyanxuyi","龙焱旭漪"],["qwen-audio-3.0-tts-flash-longxinzhenghe","龙昕筝荷"],["qwen-audio-3.0-tts-flash-longzhengxialing","龙筝霞凌"],["qwen-audio-3.0-tts-flash-longyingshuocan","龙樱朔璨"],["qwen-audio-3.0-tts-flash-longlinghuiyan","龙凌晦燕"],["qwen-audio-3.0-tts-flash-longzhuquanwang","龙竹泉望"],["qwen-audio-3.0-tts-flash-longyimuling","龙翼暮凌"],["qwen-audio-3.0-tts-flash-longlanxuejun","龙兰雪珺"],["qwen-audio-3.0-tts-flash-longlingyingshuo","龙翎樱朔"],["qwen-audio-3.0-tts-flash-longlingxiaolin","龙翎霄麟"],["qwen-audio-3.0-tts-flash-longshanhongyue","龙杉虹玥"],["qwen-audio-3.0-tts-flash-longxianzhenghe","龙弦筝鹤"],["qwen-audio-3.0-tts-flash-longlingzhixing","龙岭芷杏"],["qwen-audio-3.0-tts-flash-longlanjunrui","龙岚珺蕊"],["qwen-audio-3.0-tts-flash-longxintaofeng","龙昕桃凤"],["qwen-audio-3.0-tts-flash-longluyinglan","龙露莹岚"],["qwen-audio-3.0-tts-flash-longlanglianyue","龙朗涟玥"],["qwen-audio-3.0-tts-flash-longfushanmu","龙芙杉暮"],["qwen-audio-3.0-tts-flash-longqueyuxiang","龙雀煜湘"],["qwen-audio-3.0-tts-flash-longchengtaolian","龙澄桃莲"],["qwen-audio-3.0-tts-flash-longyuntinglian","龙云汀涟"],["qwen-audio-3.0-tts-flash-longyuquelu","龙羽雀露"],["qwen-audio-3.0-tts-flash-longjilinxiao","龙霁琳潇"],["qwen-audio-3.0-tts-flash-longyanchelin","龙焱澈琳"],["qwen-audio-3.0-tts-flash-longlinjinying","龙琳瑾樱"],["qwen-audio-3.0-tts-flash-longyaolanxuan","龙瑶岚萱"],["qwen-audio-3.0-tts-flash-longzhixingju","龙芷杏菊"],["qwen-audio-3.0-tts-flash-longronglingyan","龙蓉岭焱"],["qwen-audio-3.0-tts-flash-longxiudieyi","龙岫蝶熠"],["qwen-audio-3.0-tts-flash-longtongxianhong","龙彤弦鸿"],["qwen-audio-3.0-tts-flash-longrongjuxu","龙蓉菊旭"],["qwen-audio-3.0-tts-flash-longlanzhengyan","龙岚筝燕"],["qwen-audio-3.0-tts-flash-longxiantingfeng","龙弦汀峰"],["qwen-audio-3.0-tts-flash-longmeixiuhe","龙梅岫荷"],["qwen-audio-3.0-tts-flash-longxuanyixiao","龙暄漪霄"],["qwen-audio-3.0-tts-flash-longlanqueyan","龙岚鹊焱"],["qwen-audio-3.0-tts-flash-longtingyuanyi","龙汀渊熠"],["qwen-audio-3.0-tts-flash-longhesongrui","龙荷松蕊"],["qwen-audio-3.0-tts-flash-longsonghuiliu","龙松晦柳"],["qwen-audio-3.0-tts-flash-longlinyuemo","龙麟玥沫"],["qwen-audio-3.0-tts-flash-longyuyingdie","龙雨樱蝶"],["qwen-audio-3.0-tts-flash-longxianxinglan","龙弦星嵐"],["qwen-audio-3.0-tts-flash-longchuanyunling","龙川云翎"],["qwen-audio-3.0-tts-flash-longdielianxia","龙蝶涟霞"],["qwen-audio-3.0-tts-flash-longyuanzhiwei","龙渊芷薇"],["qwen-audio-3.0-tts-flash-longyuehongyan","龙月鸿妍"],["qwen-audio-3.0-tts-flash-longjitongfeng","龙霁桐峰"],["qwen-audio-3.0-tts-flash-longluanxiche","龙鸾曦澈"],["qwen-audio-3.0-tts-flash-longxihuiyan","龙溪晖燕"],["qwen-audio-3.0-tts-flash-longfengshuangfu","龙枫霜芙"],["qwen-audio-3.0-tts-flash-longliuxiuke","龙柳岫珂"],["qwen-audio-3.0-tts-flash-longyinglandie","龙莹岚蝶"],["qwen-audio-3.0-tts-flash-longlingxingxia","龙岭星霞"],["qwen-audio-3.0-tts-flash-longlanzhixu","龙岚芷旭"],["qwen-audio-3.0-tts-flash-longlanyuerong","龙岚月蓉"],["qwen-audio-3.0-tts-flash-longshuosongxuan","龙烁松萱"],["qwen-audio-3.0-tts-flash-longxuanzhuche","龙暄竹澈"],["qwen-audio-3.0-tts-flash-longxianlianyi","龙弦莲翼"],["qwen-audio-3.0-tts-flash-longbaijunzheng","龙柏珺筝"],["qwen-audio-3.0-tts-flash-longtongxingquan","龙彤杏泉"],["qwen-audio-3.0-tts-flash-longyirongzheng","龙熠蓉筝"],["qwen-audio-3.0-tts-flash-longshuohuimei","龙朔辉梅"],["qwen-audio-3.0-tts-flash-longluxiaohui","龙露潇晖"],["qwen-audio-3.0-tts-flash-longshanniting","龙杉霓汀"],["qwen-audio-3.0-tts-flash-longnixiwei","龙霓曦薇"],["qwen-audio-3.0-tts-flash-longcheyanxuan","龙澈焱暄"],["qwen-audio-3.0-tts-flash-longyuelanke","龙月澜珂"],["qwen-audio-3.0-tts-flash-longliulingfu","龙柳翎芙"],["qwen-audio-3.0-tts-flash-longhuitongyuan","龙晖彤渊"],["qwen-audio-3.0-tts-flash-longyaoxuanzhi","龙瑶璇芷"],["qwen-audio-3.0-tts-flash-longjunxinmu","龙珺昕暮"],["qwen-audio-3.0-tts-flash-longlingyilan","龙凌漪岚"],["qwen-audio-3.0-tts-flash-longlingxianxiu","龙翎弦岫"],["qwen-audio-3.0-tts-flash-longlianruimei","龙莲蕊梅"],["qwen-audio-3.0-tts-flash-longyumeixia","龙瑜梅霞"],["qwen-audio-3.0-tts-flash-longtaoliuhong","龙桃柳虹"],["qwen-audio-3.0-tts-flash-longjixilan","龙霁曦嵐"],["qwen-audio-3.0-tts-flash-longqintaoxuan","龙琴桃璇"],["qwen-audio-3.0-tts-flash-longzhengxiaocheng","龙筝晓澄"],["qwen-audio-3.0-tts-flash-longchuanqueyan","龙川鹊妍"],["qwen-audio-3.0-tts-flash-longlianchuanzhu","龙莲川竹"],["qwen-audio-3.0-tts-flash-longfengyuanquan","龙凤渊泉"],["qwen-audio-3.0-tts-flash-longsongchelin","龙松澈琳"],["qwen-audio-3.0-tts-flash-longmeixiaolan","龙梅霄嵐"],["qwen-audio-3.0-tts-flash-longtingheqing","龙汀鹤晴"],["qwen-audio-3.0-tts-flash-longxiyanjun","龙曦燕珺"],["qwen-audio-3.0-tts-flash-longyanhongqin","龙焱虹琴"],["qwen-audio-3.0-tts-flash-longyiliufu","龙熠柳芙"],["qwen-audio-3.0-tts-flash-longbaixuanshan","龙柏萱杉"],["qwen-audio-3.0-tts-flash-longbaiyunlin","龙柏云麟"],["qwen-audio-3.0-tts-flash-longxuanfengrui","龙璇风蕊"],["qwen-audio-3.0-tts-flash-longweijuquan","龙薇菊泉"],["qwen-audio-3.0-tts-flash-longjunhuixia","龙珺辉霞"],["qwen-audio-3.0-tts-flash-longquemeifeng","龙鹊梅峰"],["qwen-audio-3.0-tts-flash-longxianfengwei","龙弦凤薇"],["qwen-audio-3.0-tts-flash-longquexihui","龙鹊溪辉"],["qwen-audio-3.0-tts-flash-longyaoruilang","龙瑶蕊朗"],["qwen-audio-3.0-tts-flash-longlanlangwei","龙嵐朗薇"],["qwen-audio-3.0-tts-flash-longyingfengmu","龙莹枫暮"],["qwen-audio-3.0-tts-flash-longyaolinglan","龙瑶岭岚"],["qwen-audio-3.0-tts-flash-longkexuanzheng","龙珂暄筝"],["qwen-audio-3.0-tts-flash-longyuelinwang","龙玥麟望"],["qwen-audio-3.0-tts-flash-longtaotingyu","龙桃汀羽"],["qwen-audio-3.0-tts-flash-longxianyuanmei","龙弦渊梅"],["qwen-audio-3.0-tts-flash-longhuibaijun","龙晦柏珺"],["qwen-audio-3.0-tts-flash-longlinglinyao","龙凌麟瑶"],["qwen-audio-3.0-tts-flash-longfengmeihui","龙峰梅晖"],["qwen-audio-3.0-tts-flash-longlantongxuan","龙澜彤璇"],["qwen-audio-3.0-tts-flash-longdiechuanling","龙蝶川岭"],["qwen-audio-3.0-tts-flash-longlingjuhong","龙凌菊鸿"],["qwen-audio-3.0-tts-flash-longyunjinji","龙云瑾霁"],["qwen-audio-3.0-tts-flash-longsongqinglian","龙松晴涟"],["qwen-audio-3.0-tts-flash-longyuelinglan","龙玥凌嵐"],["qwen-audio-3.0-tts-flash-longxiuketao","龙岫珂桃"],["qwen-audio-3.0-tts-flash-longchenghongrui","龙澄鸿蕊"],["qwen-audio-3.0-tts-flash-longxueyuxia","龙雪瑜霞"],["qwen-audio-3.0-tts-flash-longhongxinxu","龙鸿昕旭"],["qwen-audio-3.0-tts-flash-longfenglanxiao","龙风兰潇"],["qwen-audio-3.0-tts-flash-longqinqueyi","龙琴鹊漪"],["qwen-audio-3.0-tts-flash-longquanlingfu","龙泉岭芙"],["qwen-audio-3.0-tts-flash-longxuxiyue","龙旭溪玥"],["qwen-audio-3.0-tts-flash-longmofengshuo","龙沫风烁"],["qwen-audio-3.0-tts-flash-longyishuojin","龙熠朔瑾"],["qwen-audio-3.0-tts-flash-longqueqinlan","龙雀琴嵐"],["qwen-audio-3.0-tts-flash-longquetongwang","龙鹊桐望"],["qwen-audio-3.0-tts-flash-longxuekeyu","龙雪珂雨"],["qwen-audio-3.0-tts-flash-longyiqueju","龙翼雀菊"],["qwen-audio-3.0-tts-flash-longcheshuofeng","龙澈朔枫"],["qwen-audio-3.0-tts-flash-longlanmuju","龙澜暮菊"],["qwen-audio-3.0-tts-flash-longcanlianxiu","龙璨莲岫"],["qwen-audio-3.0-tts-flash-longcanyanwang","龙璨燕望"],["qwen-audio-3.0-tts-flash-longlinxinghong","龙琳杏鸿"],["qwen-audio-3.0-tts-flash-longchengxuanxian","龙澄璇弦"],["qwen-audio-3.0-tts-flash-longyuxialan","龙煜霞澜"],["qwen-audio-3.0-tts-flash-longruiyuling","龙蕊煜翎"],["qwen-audio-3.0-tts-flash-longyiqinhui","龙熠琴晖"],["qwen-audio-3.0-tts-flash-longquefengmu","龙鹊风暮"],["qwen-audio-3.0-tts-flash-longyaoxuanke","龙瑶璇珂"],["qwen-audio-3.0-tts-flash-longshanxinglan","龙杉杏兰"],["qwen-audio-3.0-tts-flash-longyixiaowei","龙漪潇薇"],["qwen-audio-3.0-tts-flash-longlianchuanxuan","龙莲川璇"],["qwen-audio-3.0-tts-flash-longzhufengquan","龙竹峰泉"],["qwen-audio-3.0-tts-flash-longlangjiluan","龙朗霁鸾"],["qwen-audio-3.0-tts-flash-longyuyaoluan","龙羽瑶鸾"],["qwen-audio-3.0-tts-flash-longlianmeixiu","龙涟梅岫"],["qwen-audio-3.0-tts-flash-longmuhecan","龙暮鹤璨"],["qwen-audio-3.0-tts-flash-longlangruiling","龙朗蕊岭"],["qwen-audio-3.0-tts-flash-longyanzhihui","龙焱芷晖"],["qwen-audio-3.0-tts-flash-longxianlinxu","龙弦琳旭"],["qwen-audio-3.0-tts-flash-longhexuefeng","龙荷雪风"],["qwen-audio-3.0-tts-flash-longzhuqinxuan","龙竹琴萱"],["qwen-audio-3.0-tts-flash-longhongxiuyi","龙鸿岫翼"],["qwen-audio-3.0-tts-flash-longxixiani","龙曦霞霓"],["qwen-audio-3.0-tts-flash-longxuqinyuan","龙旭琴渊"],["qwen-audio-3.0-tts-flash-longyingfengwang","龙莹风望"],["qwen-audio-3.0-tts-flash-longquexuanyu","龙鹊萱羽"],["qwen-audio-3.0-tts-flash-longmohuiling","龙沫晖翎"],["qwen-audio-3.0-tts-flash-longyingtaomei","龙莹桃梅"],["qwen-audio-3.0-tts-flash-longyaoxinliu","龙瑶昕柳"],["qwen-audio-3.0-tts-flash-longshuangyuerong","龙霜玥蓉"],["qwen-audio-3.0-tts-flash-longlulanling","龙露嵐凌"],["qwen-audio-3.0-tts-flash-longruiyueju","龙蕊玥菊"],["qwen-audio-3.0-tts-flash-longyingjulan","龙莹菊兰"],["qwen-audio-3.0-tts-flash-longshanzhuxin","龙杉竹昕"],["qwen-audio-3.0-tts-flash-longlanxiaoling","龙兰晓翎"],["qwen-audio-3.0-tts-flash-longxikexing","龙曦珂星"],["qwen-audio-3.0-tts-flash-longshuanglanhong","龙霜兰虹"],["qwen-audio-3.0-tts-flash-longxialuling","龙霞露岭"],["qwen-audio-3.0-tts-flash-longxiangxizheng","龙湘曦筝"],["qwen-audio-3.0-tts-flash-longyanxueni","龙焱雪霓"],["qwen-audio-3.0-tts-flash-longxiuhuiyue","龙岫晖月"],["qwen-audio-3.0-tts-flash-longfengyanshuo","龙凤燕朔"],["qwen-audio-3.0-tts-flash-longtongquequan","龙彤鹊泉"],["qwen-audio-3.0-tts-flash-longyujulu","龙煜菊露"],["qwen-audio-3.0-tts-flash-longshuocanmu","龙烁璨暮"],["qwen-audio-3.0-tts-flash-longhehuiyi","龙鹤辉漪"],["qwen-audio-3.0-tts-flash-longxiaoyuque","龙潇煜雀"],["qwen-audio-3.0-tts-flash-longxulingji","龙旭凌霁"],["qwen-audio-3.0-tts-flash-longqueqingrui","龙雀晴蕊"],["qwen-audio-3.0-tts-flash-longxiufengdie","龙岫凤蝶"],["qwen-audio-3.0-tts-flash-longyuyanxuan","龙瑜燕暄"],["qwen-audio-3.0-tts-flash-longsongshuoling","龙松朔岭"],["qwen-audio-3.0-tts-flash-longxiyaoque","龙溪瑶雀"],["qwen-audio-3.0-tts-flash-longlanxiaoyu","龙兰霄雨"],["qwen-audio-3.0-tts-flash-longxuanmeilin","龙暄梅麟"],["qwen-audio-3.0-tts-flash-longjishuangjin","龙霁霜瑾"],["qwen-audio-3.0-tts-flash-longlingzhengcheng","龙翎筝澄"],["qwen-audio-3.0-tts-flash-longsongxinchuan","龙松昕川"],["qwen-audio-3.0-tts-flash-longlanxiaoyi","龙岚霄翼"],["qwen-audio-3.0-tts-flash-longchengzhiyan","龙澄芷燕"],["qwen-audio-3.0-tts-flash-longyuxinwang","龙煜昕望"],["qwen-audio-3.0-tts-flash-longfengweixian","龙枫薇弦"],["qwen-audio-3.0-tts-flash-longyanlanyun","龙妍岚云"],["qwen-audio-3.0-tts-flash-longchexinfeng","龙澈昕凤"],["qwen-audio-3.0-tts-flash-longhongcanyue","龙虹璨月"],["qwen-audio-3.0-tts-flash-longhediexiu","龙鹤蝶岫"],["qwen-audio-3.0-tts-flash-longyijunji","龙翼珺霁"],["qwen-audio-3.0-tts-flash-longshuangsongbai","龙霜松柏"],["qwen-audio-3.0-tts-flash-longlangxiwei","龙朗溪薇"],["qwen-audio-3.0-tts-flash-longyuanyuque","龙渊煜鹊"],["qwen-audio-3.0-tts-flash-longliulanxiang","龙柳岚湘"],["qwen-audio-3.0-tts-flash-longquezhujin","龙雀竹瑾"],["qwen-audio-3.0-tts-flash-longyixuanjun","龙漪暄珺"],["qwen-audio-3.0-tts-flash-longluanhuiyu","龙鸾辉雨"],["qwen-audio-3.0-tts-flash-longlinliuhe","龙琳柳荷"],["qwen-audio-3.0-tts-flash-longxuankemei","龙璇珂梅"],["qwen-audio-3.0-tts-flash-longxiaqueshan","龙霞雀杉"],["qwen-audio-3.0-tts-flash-longlianhuirui","龙涟晦蕊"],["qwen-audio-3.0-tts-flash-longquanluanhong","龙泉鸾虹"],["qwen-audio-3.0-tts-flash-longxingxiuquan","龙星岫泉"],["qwen-audio-3.0-tts-flash-longchengyanfeng","龙澄燕凤"],["qwen-audio-3.0-tts-flash-longxuanzhufeng","龙璇竹凤"],["qwen-audio-3.0-tts-flash-longtongshuoxiu","龙桐烁岫"],["qwen-audio-3.0-tts-flash-longyaoquezheng","龙瑶雀筝"],["qwen-audio-3.0-tts-flash-longxifengyi","龙曦凤漪"],["qwen-audio-3.0-tts-flash-longjunxiayan","龙珺霞妍"],["qwen-audio-3.0-tts-flash-longtongquanxiang","龙桐泉湘"],["qwen-audio-3.0-tts-flash-longyixiangtao","龙漪湘桃"],["qwen-audio-3.0-tts-flash-longlannihui","龙岚霓晖"],["qwen-audio-3.0-tts-flash-longxuanzhengju","龙萱筝菊"],["qwen-audio-3.0-tts-flash-longshanyusong","龙杉煜松"],["qwen-audio-3.0-tts-flash-longshanyilan","龙杉熠澜"],["qwen-audio-3.0-tts-flash-longshuochehui","龙朔澈晖"],["qwen-audio-3.0-tts-flash-longyiyusong","龙熠瑜松"],["qwen-audio-3.0-tts-flash-longlingqueyi","龙岭鹊熠"],["qwen-audio-3.0-tts-flash-longxiyuling","龙曦雨翎"],["qwen-audio-3.0-tts-flash-longjunfengqing","龙珺峰晴"],["qwen-audio-3.0-tts-flash-longyijinquan","龙翼瑾泉"],["qwen-audio-3.0-tts-flash-longyanhuixiao","龙焱辉潇"],["qwen-audio-3.0-tts-flash-longmulinghong","龙暮凌虹"],["qwen-audio-3.0-tts-flash-longchengxutao","龙澄旭桃"],["qwen-audio-3.0-tts-flash-longxiaosongyu","龙潇松雨"],["qwen-audio-3.0-tts-flash-longyantongxi","龙妍彤溪"],["qwen-audio-3.0-tts-flash-longxueronghui","龙雪蓉晦"],["qwen-audio-3.0-tts-flash-longyitingyan","龙漪汀焱"],["qwen-audio-3.0-tts-flash-longyijinhong","龙翼瑾鸿"],["qwen-audio-3.0-tts-flash-longlanghuishuang","龙朗辉霜"],["qwen-audio-3.0-tts-flash-longluyueqin","龙露玥琴"],["qwen-audio-3.0-tts-flash-longjinlianji","龙瑾莲霁"],["qwen-audio-3.0-tts-flash-longyueximu","龙玥溪暮"],["qwen-audio-3.0-tts-flash-longlanjunxu","龙岚珺旭"],["qwen-audio-3.0-tts-flash-longlanhuihui","龙兰辉晦"],["qwen-audio-3.0-tts-flash-longxiaohehui","龙霄鹤晖"],["qwen-audio-3.0-tts-flash-longlanxuanxian","龙兰暄弦"],["qwen-audio-3.0-tts-flash-longhuixuanyan","龙晖暄燕"],["qwen-audio-3.0-tts-flash-longxingyujun","龙星羽珺"],["qwen-audio-3.0-tts-flash-longyanyuantao","龙妍渊桃"],["qwen-audio-3.0-tts-flash-longsongquanxuan","龙松泉璇"],["qwen-audio-3.0-tts-flash-longxiaomohong","龙潇沫虹"],["qwen-audio-3.0-tts-flash-longxinyanshuo","龙昕妍烁"],["qwen-audio-3.0-tts-flash-longsongbaifeng","龙松柏枫"],["qwen-audio-3.0-tts-flash-longjiquexue","龙霁鹊雪"],["qwen-audio-3.0-tts-flash-longlangjixuan","龙朗霁萱"],["qwen-audio-3.0-tts-flash-longlanxiaqing","龙岚霞晴"],["qwen-audio-3.0-tts-flash-longjunlingtao","龙珺岭桃"],["qwen-audio-3.0-tts-flash-longfengjinhe","龙峰瑾鹤"],["qwen-audio-3.0-tts-flash-longbaixingyu","龙柏杏煜"],["qwen-audio-3.0-tts-flash-longshuanghuichuan","龙霜晖川"],["qwen-audio-3.0-tts-flash-longlingzhengtong","龙凌筝彤"],["qwen-audio-3.0-tts-flash-longjinxilan","龙瑾溪嵐"],["qwen-audio-3.0-tts-flash-longqingxiangju","龙晴湘菊"],["qwen-audio-3.0-tts-flash-longyaozhiqing","龙瑶芷晴"],["qwen-audio-3.0-tts-flash-longdieshuangluan","龙蝶霜鸾"],["qwen-audio-3.0-tts-flash-longxuanhongxi","龙萱鸿溪"],["qwen-audio-3.0-tts-flash-longyueyuqin","龙月瑜琴"],["qwen-audio-3.0-tts-flash-longjuhefeng","龙菊荷风"],["qwen-audio-3.0-tts-flash-longxianhelan","龙弦荷嵐"],["qwen-audio-3.0-tts-flash-longqingyanyun","龙晴焱云"],["qwen-audio-3.0-tts-flash-longlianliusong","龙莲柳松"],["qwen-audio-3.0-tts-flash-longzhujinxuan","龙竹瑾萱"],["qwen-audio-3.0-tts-flash-longshuangxuandie","龙霜萱蝶"],["qwen-audio-3.0-tts-flash-longluzhulan","龙露竹澜"],["qwen-audio-3.0-tts-flash-longyixiangcheng","龙熠湘澄"],["qwen-audio-3.0-tts-flash-longxuanyanyun","龙璇燕云"],["qwen-audio-3.0-tts-flash-longxuanchengdie","龙萱澄蝶"],["qwen-audio-3.0-tts-flash-longyiyulu","龙漪羽露"],["qwen-audio-3.0-tts-flash-longhonglingxue","龙鸿岭雪"],["qwen-audio-3.0-tts-flash-longyilianxia","龙翼莲霞"],["qwen-audio-3.0-tts-flash-longlulanxuan","龙露岚萱"],["qwen-audio-3.0-tts-flash-longyizhengmu","龙熠筝暮"],["qwen-audio-3.0-tts-flash-longhexueling","龙荷雪翎"],["qwen-audio-3.0-tts-flash-longhuishanshuo","龙晖杉朔"],["qwen-audio-3.0-tts-flash-longyifenghe","龙熠枫荷"],["qwen-audio-3.0-tts-flash-longfengxuanxing","龙风璇杏"],["qwen-audio-3.0-tts-flash-longxueyujun","龙雪瑜珺"],["qwen-audio-3.0-tts-flash-longmolinglian","龙沫岭莲"],["qwen-audio-3.0-tts-flash-longjinlingshuang","龙瑾翎霜"],["qwen-audio-3.0-tts-flash-longweimeiyi","龙薇梅翼"],["qwen-audio-3.0-tts-flash-longxiaquehong","龙霞鹊鸿"],["qwen-audio-3.0-tts-flash-longlanwangyi","龙澜望翼"],["qwen-audio-3.0-tts-flash-longxiniyan","龙溪霓燕"],["qwen-audio-3.0-tts-flash-longyufengmo","龙煜枫沫"],["qwen-audio-3.0-tts-flash-longzhengxike","龙筝溪珂"],["qwen-audio-3.0-tts-flash-longjunqingyu","龙珺晴煜"],["qwen-audio-3.0-tts-flash-longtongwangque","龙桐望鹊"],["qwen-audio-3.0-tts-flash-longxueniling","龙雪霓翎"],["qwen-audio-3.0-tts-flash-longyuxiangxia","龙羽湘霞"],["qwen-audio-3.0-tts-flash-longfenglanlu","龙风兰露"],["qwen-audio-3.0-tts-flash-longyuhongche","龙羽鸿澈"],["qwen-audio-3.0-tts-flash-longlangqingyi","龙朗晴翼"],["qwen-audio-3.0-tts-flash-longlanquancheng","龙嵐泉澄"],["qwen-audio-3.0-tts-flash-longluanyuxu","龙鸾瑜旭"],["qwen-audio-3.0-tts-flash-longtinghongxiao","龙汀鸿霄"],["qwen-audio-3.0-tts-flash-longfuhuiqing","龙芙晦晴"],["qwen-audio-3.0-tts-flash-longwangyuanxing","龙望渊杏"],["qwen-audio-3.0-tts-flash-longquanqingshan","龙泉晴杉"],["qwen-audio-3.0-tts-flash-longyaoshuoyu","龙瑶朔瑜"],["qwen-audio-3.0-tts-flash-longhuiluling","龙晦露凌"],["qwen-audio-3.0-tts-flash-longlinbaitong","龙琳柏彤"],["qwen-audio-3.0-tts-flash-longyuxiangzhi","龙羽湘芷"],["qwen-audio-3.0-tts-flash-longhexuanlan","龙荷萱澜"],["qwen-audio-3.0-tts-flash-longlingchengyi","龙凌澄翼"],["qwen-audio-3.0-tts-flash-longyanyaolu","龙焱瑶露"],["qwen-audio-3.0-tts-flash-longtongjichuan","龙彤霁川"],["qwen-audio-3.0-tts-flash-longlinchengquan","龙麟澄泉"],["qwen-audio-3.0-tts-flash-longhuiquanqing","龙晖泉晴"],["qwen-audio-3.0-tts-flash-longlanlingcan","龙兰凌璨"],["qwen-audio-3.0-tts-flash-longlanquexiao","龙兰雀潇"],["qwen-audio-3.0-tts-flash-longmeitingsong","龙梅汀松"],["qwen-audio-3.0-tts-flash-longbaikehui","龙柏珂晦"],["qwen-audio-3.0-tts-flash-longtingjinxi","龙汀瑾溪"],["qwen-audio-3.0-tts-flash-longcanlingying","龙璨凌莹"],["qwen-audio-3.0-tts-flash-longyanlianyao","龙焱涟瑶"],["qwen-audio-3.0-tts-flash-longximusong","龙曦暮松"],["qwen-audio-3.0-tts-flash-longchexueyue","龙澈雪月"],["qwen-audio-3.0-tts-flash-longhuichengfu","龙晖澄芙"],["qwen-audio-3.0-tts-flash-longchengdieshuo","龙澄蝶烁"],["qwen-audio-3.0-tts-flash-longlanyimo","龙澜熠沫"],["qwen-audio-3.0-tts-flash-longchuanrongshuo","龙川蓉朔"],["qwen-audio-3.0-tts-flash-longxiuquanwang","龙岫泉望"],["qwen-audio-3.0-tts-flash-longquediechuan","龙鹊蝶川"],["qwen-audio-3.0-tts-flash-longyanyuju","龙妍煜菊"],["qwen-audio-3.0-tts-flash-longnilanfeng","龙霓岚凤"],["qwen-audio-3.0-tts-flash-longxiangxiaozheng","龙湘霄筝"],["qwen-audio-3.0-tts-flash-longfengmeiwei","龙峰梅薇"],["qwen-audio-3.0-tts-flash-longjuqinshuang","龙菊琴霜"],["qwen-audio-3.0-tts-flash-longyandierong","龙焱蝶蓉"],["qwen-audio-3.0-tts-flash-longkechengji","龙珂澄霁"],["qwen-audio-3.0-tts-flash-longlanbailan","龙嵐柏澜"],["qwen-audio-3.0-tts-flash-longlanjunxing","龙澜珺星"],["qwen-audio-3.0-tts-flash-longshuangjinlan","龙霜瑾澜"],["qwen-audio-3.0-tts-flash-longjinlianxiao","龙瑾涟晓"],["qwen-audio-3.0-tts-flash-longlanfengyu","龙嵐凤羽"],["qwen-audio-3.0-tts-flash-longshuangchexiao","龙霜澈霄"],["qwen-audio-3.0-tts-flash-longlingjinquan","龙凌瑾泉"],["qwen-audio-3.0-tts-flash-longlanlingying","龙嵐凌莹"],["qwen-audio-3.0-tts-flash-longlanqinluan","龙兰琴鸾"],["qwen-audio-3.0-tts-flash-longxiaoyulan","龙霄羽岚"],["qwen-audio-3.0-tts-flash-longyuxiangfeng","龙煜湘凤"],["qwen-audio-3.0-tts-flash-longxuefenghe","龙雪风荷"],["qwen-audio-3.0-tts-flash-longlingtingxiu","龙岭汀岫"],["qwen-audio-3.0-tts-flash-longkeyanyu","龙珂焱瑜"],["qwen-audio-3.0-tts-flash-longyanhonglin","龙焱虹琳"],["qwen-audio-3.0-tts-flash-longxiaoxianglian","龙潇湘涟"],["qwen-audio-3.0-tts-flash-longlingxingyi","龙岭星翼"],["qwen-audio-3.0-tts-flash-longdiemujun","龙蝶暮珺"],["qwen-audio-3.0-tts-flash-longhuilingfu","龙辉岭芙"],["qwen-audio-3.0-tts-flash-longjishuangmu","龙霁霜暮"],["qwen-audio-3.0-tts-flash-longjushuorong","龙菊朔蓉"],["qwen-audio-3.0-tts-flash-longtaoxingque","龙桃星鹊"],["qwen-audio-3.0-tts-flash-longsonglinwang","龙松麟望"],["qwen-audio-3.0-tts-flash-longxiaoyanling","龙潇焱岭"],["qwen-audio-3.0-tts-flash-longhuiheting","龙晦荷汀"],["qwen-audio-3.0-tts-flash-longxinchuanyi","龙昕川漪"],["qwen-audio-3.0-tts-flash-longshanxiulian","龙杉岫涟"],["qwen-audio-3.0-tts-flash-longlangjishuo","龙朗霁朔"],["qwen-audio-3.0-tts-flash-longyanchuantao","龙焱川桃"],["qwen-audio-3.0-tts-flash-longxiaolinzhi","龙霄琳芷"],["qwen-audio-3.0-tts-flash-longhuiyingwang","龙晦樱望"],["qwen-audio-3.0-tts-flash-longyuchuanlan","龙瑜川岚"],["qwen-audio-3.0-tts-flash-longjinmeicheng","龙瑾梅澄"],["qwen-audio-3.0-tts-flash-longluanlanju","龙鸾岚菊"],["qwen-audio-3.0-tts-flash-longjintongxi","龙瑾彤溪"],["qwen-audio-3.0-tts-flash-longxulianxia","龙旭莲霞"],["qwen-audio-3.0-tts-flash-longxinglianwei","龙杏涟薇"],["qwen-audio-3.0-tts-flash-longweihezheng","龙薇荷筝"],["qwen-audio-3.0-tts-flash-longrongshuangxuan","龙蓉霜暄"],["qwen-audio-3.0-tts-flash-longcanruishuang","龙璨蕊霜"],["qwen-audio-3.0-tts-flash-longyuetongling","龙玥彤岭"],["qwen-audio-3.0-tts-flash-longyunlingbai","龙云凌柏"],["qwen-audio-3.0-tts-flash-longchuanxuxing","龙川旭杏"],["qwen-audio-3.0-tts-flash-longkejinhui","龙珂瑾晖"],["qwen-audio-3.0-tts-flash-longxuchengrui","龙旭澄蕊"],["qwen-audio-3.0-tts-flash-longshandiefeng","龙杉蝶风"],["qwen-audio-3.0-tts-flash-longlanfengxia","龙澜枫霞"],["qwen-audio-3.0-tts-flash-longfengxiaolin","龙风晓琳"],["qwen-audio-3.0-tts-flash-longyuejinxiu","龙玥瑾岫"],["qwen-audio-3.0-tts-flash-longhexiaofeng","龙荷潇峰"],["qwen-audio-3.0-tts-flash-longzhuyuebai","龙竹玥柏"],["qwen-audio-3.0-tts-flash-longhuiliantong","龙晖莲彤"],["qwen-audio-3.0-tts-flash-longhongyanxuan","龙虹妍璇"],["qwen-audio-3.0-tts-flash-longshanyancan","龙杉焱璨"],["qwen-audio-3.0-tts-flash-longxiangkeyao","龙湘珂瑶"],["qwen-audio-3.0-tts-flash-longfenghechuan","龙枫荷川"],["qwen-audio-3.0-tts-flash-longyunfuhong","龙云芙鸿"],["qwen-audio-3.0-tts-flash-longlanweiyue","龙岚薇玥"],["qwen-audio-3.0-tts-flash-longfuxuyu","龙芙旭羽"],["qwen-audio-3.0-tts-flash-longyuxuanmei","龙雨暄梅"],["qwen-audio-3.0-tts-flash-longbaifengshuo","龙柏凤朔"],["qwen-audio-3.0-tts-flash-longwangmeican","龙望梅璨"],["qwen-audio-3.0-tts-flash-longyanzhihe","龙焱芷荷"],["qwen-audio-3.0-tts-flash-longxiuxiayu","龙岫霞煜"],["qwen-audio-3.0-tts-flash-longxianlingling","龙弦凌岭"],["qwen-audio-3.0-tts-flash-longlanrongshuo","龙嵐蓉朔"],["qwen-audio-3.0-tts-flash-longyiqinghui","龙漪晴晦"],["qwen-audio-3.0-tts-flash-longchezhuyu","龙澈竹雨"],["qwen-audio-3.0-tts-flash-longchengliansong","龙澄涟松"],["qwen-audio-3.0-tts-flash-longtingquezhu","龙汀鹊竹"],["qwen-audio-3.0-tts-flash-longtongmuyuan","龙彤暮渊"],["qwen-audio-3.0-tts-flash-longyuxiulan","龙雨岫兰"],["qwen-audio-3.0-tts-flash-longxiucheyu","龙岫澈雨"],["qwen-audio-3.0-tts-flash-longlangjunji","龙朗珺霁"],["qwen-audio-3.0-tts-flash-longlianyunxia","龙莲云霞"],["qwen-audio-3.0-tts-flash-longmoyulu","龙沫雨露"],["qwen-audio-3.0-tts-flash-longjinlinfeng","龙瑾麟枫"],["qwen-audio-3.0-tts-flash-longqinghexi","龙晴鹤溪"],["qwen-audio-3.0-tts-flash-longyilanni","龙漪兰霓"],["qwen-audio-3.0-tts-flash-longlanxinglin","龙岚星琳"],["qwen-audio-3.0-tts-flash-longjimoyan","龙霁沫燕"],["qwen-audio-3.0-tts-flash-longruirongxiu","龙蕊蓉岫"],["qwen-audio-3.0-tts-flash-longyingtaoji","龙莹桃霁"],["qwen-audio-3.0-tts-flash-longfengxindie","龙风昕蝶"],["qwen-audio-3.0-tts-flash-longxuanyinglu","龙萱樱露"],["qwen-audio-3.0-tts-flash-longqinghuilang","龙晴辉朗"],["qwen-audio-3.0-tts-flash-longronghongxue","龙蓉虹雪"],["qwen-audio-3.0-tts-flash-longruimoliu","龙蕊沫柳"],["qwen-audio-3.0-tts-flash-longhexiaoxuan","龙荷潇璇"],["qwen-audio-3.0-tts-flash-longchengyuhui","龙澄瑜辉"],["qwen-audio-3.0-tts-flash-longxuanlinju","龙萱琳菊"],["qwen-audio-3.0-tts-flash-longlinlinying","龙麟琳莹"],["qwen-audio-3.0-tts-flash-longyilangyan","龙熠朗燕"],["qwen-audio-3.0-tts-flash-longshuanglanhui","龙霜岚晖"],["qwen-audio-3.0-tts-flash-longyiyuxian","龙漪瑜弦"],["qwen-audio-3.0-tts-flash-longsonglinhe","龙松琳鹤"],["qwen-audio-3.0-tts-flash-longxuanzhilin","龙萱芷琳"],["qwen-audio-3.0-tts-flash-longfengyuxiao","龙峰雨霄"],["qwen-audio-3.0-tts-flash-longxiaoyihe","龙霄漪荷"],["qwen-audio-3.0-tts-flash-longlianyingyue","龙莲樱玥"],["qwen-audio-3.0-tts-flash-longqingyiyao","龙晴翼瑶"],["qwen-audio-3.0-tts-flash-longshuangweihe","龙霜薇鹤"],["qwen-audio-3.0-tts-flash-longquantaolan","龙泉桃嵐"],["qwen-audio-3.0-tts-flash-longchuanyingyue","龙川樱玥"],["qwen-audio-3.0-tts-flash-longliutaohong","龙柳桃虹"],["qwen-audio-3.0-tts-flash-longrongxianyu","龙蓉弦煜"],["qwen-audio-3.0-tts-flash-longluanxuanling","龙鸾萱凌"],["qwen-audio-3.0-tts-flash-longhefenglian","龙鹤峰涟"],["qwen-audio-3.0-tts-flash-longjunfuyu","龙珺芙羽"],["qwen-audio-3.0-tts-flash-longfengqinji","龙峰琴霁"],["qwen-audio-3.0-tts-flash-longyingyiyu","龙樱翼瑜"],["qwen-audio-3.0-tts-flash-longchezhihong","龙澈芷虹"],["qwen-audio-3.0-tts-flash-longfulingmu","龙芙凌暮"],["qwen-audio-3.0-tts-flash-longxuansongxing","龙璇松杏"],["qwen-audio-3.0-tts-flash-longhecherong","龙鹤澈蓉"],["qwen-audio-3.0-tts-flash-longlianlanyuan","龙莲嵐渊"],["qwen-audio-3.0-tts-flash-longxiutongni","龙岫桐霓"],["qwen-audio-3.0-tts-flash-longtongheji","龙桐荷霁"],["qwen-audio-3.0-tts-flash-longfengmohui","龙枫沫晖"],["qwen-audio-3.0-tts-flash-longquanxuanshuang","龙泉暄霜"],["qwen-audio-3.0-tts-flash-longlinheyi","龙麟荷熠"],["qwen-audio-3.0-tts-flash-longhuisongxiao","龙晦松晓"],["qwen-audio-3.0-tts-flash-longyiyushuo","龙翼雨烁"],["qwen-audio-3.0-tts-flash-longxinyuanxing","龙昕渊星"],["qwen-audio-3.0-tts-flash-longxiaoxingyi","龙晓星漪"],["qwen-audio-3.0-tts-flash-longlianjinxing","龙涟瑾星"],["qwen-audio-3.0-tts-flash-longshanzhengqin","龙杉筝琴"],["qwen-audio-3.0-tts-flash-longxuantaoshuo","龙萱桃烁"],["qwen-audio-3.0-tts-flash-longlingweiluan","龙翎薇鸾"],["qwen-audio-3.0-tts-flash-longfengxiuche","龙凤岫澈"],["qwen-audio-3.0-tts-flash-longlinshuoxi","龙琳朔溪"],["qwen-audio-3.0-tts-flash-longyaofenghe","龙瑶凤鹤"],["qwen-audio-3.0-tts-flash-longyucanxiao","龙雨璨晓"],["qwen-audio-3.0-tts-flash-longxilanque","龙溪澜雀"],["qwen-audio-3.0-tts-flash-longcheqinyi","龙澈琴漪"],["qwen-audio-3.0-tts-flash-longxuequanshuo","龙雪泉朔"],["qwen-audio-3.0-tts-flash-longshanyuxing","龙杉瑜星"],["qwen-audio-3.0-tts-flash-longlantongluan","龙岚彤鸾"],["qwen-audio-3.0-tts-flash-longbaichexuan","龙柏澈萱"],["qwen-audio-3.0-tts-flash-longlangmoyue","龙朗沫玥"],["qwen-audio-3.0-tts-flash-longwangjixi","龙望霁溪"],["qwen-audio-3.0-tts-flash-longshuangqinque","龙霜琴雀"],["qwen-audio-3.0-tts-flash-longkeyuecan","龙珂月璨"],["qwen-audio-3.0-tts-flash-longyuanruiling","龙渊蕊翎"],["qwen-audio-3.0-tts-flash-longquefengshuo","龙雀枫朔"],["qwen-audio-3.0-tts-flash-longxishuoxuan","龙溪烁璇"],["qwen-audio-3.0-tts-flash-longtongquanxi","龙彤泉溪"],["qwen-audio-3.0-tts-flash-longhetongcan","龙鹤彤璨"],["qwen-audio-3.0-tts-flash-longyuyuzheng","龙瑜羽筝"],["qwen-audio-3.0-tts-flash-longjunqueyu","龙珺鹊羽"],["qwen-audio-3.0-tts-flash-longzhenglanyao","龙筝兰瑶"],["qwen-audio-3.0-tts-flash-longqingxiaoxiang","龙晴霄湘"],["qwen-audio-3.0-tts-flash-longyueyaoling","龙月瑶翎"],["qwen-audio-3.0-tts-flash-longlinhongxi","龙麟鸿溪"],["qwen-audio-3.0-tts-flash-longchengtingtong","龙澄汀桐"],["qwen-audio-3.0-tts-flash-longtonghewei","龙桐荷薇"],["qwen-audio-3.0-tts-flash-longlanjulu","龙澜菊露"],["qwen-audio-3.0-tts-flash-longyingdielin","龙莹蝶琳"],["qwen-audio-3.0-tts-flash-longyulianrong","龙羽莲蓉"],["qwen-audio-3.0-tts-flash-longhuiyanxing","龙辉焱杏"],["qwen-audio-3.0-tts-flash-longquexuhui","龙雀旭辉"],["qwen-audio-3.0-tts-flash-longkeyuwang","龙珂煜望"],["qwen-audio-3.0-tts-flash-longyushanluan","龙瑜杉鸾"],["qwen-audio-3.0-tts-flash-longweiquancheng","龙薇泉澄"],["qwen-audio-3.0-tts-flash-loongolivialin","Olivia Lin"],["qwen-audio-3.0-tts-flash-loonglunawang","Luna Wang"],["qwen-audio-3.0-tts-flash-loongalexanderhu","Alexander Hu"],["qwen-audio-3.0-tts-flash-loongnorahu","Nora Hu"],["qwen-audio-3.0-tts-flash-loongadriangao","Adrian Gao"],["qwen-audio-3.0-tts-flash-loongjameszhao","James Zhao"],["qwen-audio-3.0-tts-flash-loongryanma","Ryan Ma"],["qwen-audio-3.0-tts-flash-loongivyhu","Ivy Hu"],["qwen-audio-3.0-tts-flash-longyingbaozi","龙应宝子"],["qwen-audio-3.0-tts-flash-longyingyali","龙应压力"],["qwen-audio-3.0-tts-flash-longyingyueyue","龙应越越"],["qwen-audio-3.0-tts-flash-longyingxiaola","龙应小辣"],["qwen-audio-3.0-tts-flash-longyingyifan","龙应一帆"],["qwen-audio-3.0-tts-flash-longyinglanxin","龙应岚心"],["qwen-audio-3.0-tts-flash-longyingmuyu","龙应沐语"],["qwen-audio-3.0-tts-flash-longyingyulu","龙应玉路"],["qwen-audio-3.0-tts-flash-longyingmomo","龙应末末"],["qwen-audio-3.0-tts-flash-longyingshiyu","龙应时渝"],["qwen-audio-3.0-tts-flash-longyinghaitai","龙应海台"],["qwen-audio-3.0-tts-flash-longyinghaiyuan","龙应海远"],["qwen-audio-3.0-tts-flash-longyingwumao","龙应吾茂"]],"qwen-audio-3.0-tts-plus":[["longanlingxin","龙安灵心"],["longanlufeng","龙安鲁风"],["qwen-audio-3.0-tts-plus-longcanzhuyue","龙璨竹月"],["qwen-audio-3.0-tts-plus-longrongzhihe","龙蓉芷荷"],["qwen-audio-3.0-tts-plus-longlanghongmo","龙朗虹沫"],["qwen-audio-3.0-tts-plus-longfengyueyao","龙风月瑶"],["qwen-audio-3.0-tts-plus-longxiaoyuyue","龙潇煜月"],["qwen-audio-3.0-tts-plus-longtongxuxian","龙彤旭弦"],["qwen-audio-3.0-tts-plus-longzhiqingxi","龙芷晴曦"],["qwen-audio-3.0-tts-plus-longlanbaixian","龙嵐柏弦"],["qwen-audio-3.0-tts-plus-longyingsongliu","龙莹松柳"],["qwen-audio-3.0-tts-plus-longzhengyaohe","龙筝瑶鹤"],["qwen-audio-3.0-tts-plus-longlanyufu","龙岚煜芙"],["qwen-audio-3.0-tts-plus-longnixiulian","龙霓岫涟"],["qwen-audio-3.0-tts-plus-longxilingxuan","龙溪凌璇"],["qwen-audio-3.0-tts-plus-longchengtaohui","龙澄桃晦"],["qwen-audio-3.0-tts-plus-longxinruixuan","龙昕蕊璇"],["qwen-audio-3.0-tts-plus-longqinheying","龙琴鹤莹"],["qwen-audio-3.0-tts-plus-longxianshuohui","龙弦朔晖"],["qwen-audio-3.0-tts-plus-longliannirong","龙涟霓蓉"],["qwen-audio-3.0-tts-plus-longheweican","龙鹤薇璨"],["qwen-audio-3.0-tts-plus-longzhishuoke","龙芷朔珂"],["qwen-audio-3.0-tts-plus-longruifengyu","龙蕊风瑜"],["qwen-audio-3.0-tts-plus-longluliuche","龙露柳澈"],["qwen-audio-3.0-tts-plus-longliuxulan","龙柳旭澜"],["qwen-audio-3.0-tts-plus-longjufuhe","龙菊芙荷"],["qwen-audio-3.0-tts-plus-longxiamuyan","龙霞暮燕"],["qwen-audio-3.0-tts-plus-longyuzhihe","龙羽芷荷"],["qwen-audio-3.0-tts-plus-longyaolanshuang","龙瑶岚霜"],["qwen-audio-3.0-tts-plus-longsongyibai","龙松熠柏"],["qwen-audio-3.0-tts-plus-longyanhuilu","龙燕辉露"],["qwen-audio-3.0-tts-plus-longhuifengyi","龙辉峰漪"],["qwen-audio-3.0-tts-plus-longshuojizhu","龙朔霁竹"],["qwen-audio-3.0-tts-plus-longhuiyanzhu","龙晖妍竹"],["qwen-audio-3.0-tts-plus-longbaixiuyun","龙柏岫云"],["qwen-audio-3.0-tts-plus-longxiaolanshan","龙潇嵐杉"],["qwen-audio-3.0-tts-plus-longyilincan","龙熠琳璨"],["qwen-audio-3.0-tts-plus-longsongyilan","龙松翼嵐"],["qwen-audio-3.0-tts-plus-longhuikeyuan","龙辉珂渊"],["qwen-audio-3.0-tts-plus-longyujunxuan","龙羽珺萱"],["qwen-audio-3.0-tts-plus-longchexini","龙澈溪霓"],["qwen-audio-3.0-tts-plus-longlanlianlan","龙嵐涟兰"],["qwen-audio-3.0-tts-plus-longlingtongfu","龙凌桐芙"],["qwen-audio-3.0-tts-plus-longliumolan","龙柳沫岚"],["qwen-audio-3.0-tts-plus-longtongjunfeng","龙彤珺凤"],["qwen-audio-3.0-tts-plus-longquetingqing","龙鹊汀晴"],["qwen-audio-3.0-tts-plus-longzhiluyan","龙芷露妍"],["qwen-audio-3.0-tts-plus-longxizhiyun","龙曦芷云"],["qwen-audio-3.0-tts-plus-longruiloufeng","龙蕊露风"],["qwen-audio-3.0-tts-plus-longquanxiangxuan","龙泉湘萱"],["qwen-audio-3.0-tts-plus-longronglinglin","龙蓉岭麟"],["qwen-audio-3.0-tts-plus-longqinxinque","龙琴昕雀"],["qwen-audio-3.0-tts-plus-longlinfengni","龙麟峰霓"],["qwen-audio-3.0-tts-plus-longyufengni","龙雨凤霓"],["qwen-audio-3.0-tts-plus-longrongtaolian","龙蓉桃涟"],["qwen-audio-3.0-tts-plus-longyanfengying","龙燕枫莹"],["qwen-audio-3.0-tts-plus-longquanqueling","龙泉鹊凌"],["qwen-audio-3.0-tts-plus-longxumoxiao","龙旭沫晓"],["qwen-audio-3.0-tts-plus-longtonglinyuan","龙桐麟渊"],["qwen-audio-3.0-tts-plus-longfengyutong","龙凤雨桐"],["qwen-audio-3.0-tts-plus-longhongfuxiu","龙鸿芙岫"],["qwen-audio-3.0-tts-plus-longxiannixiao","龙弦霓霄"],["qwen-audio-3.0-tts-plus-longsongtaoxuan","龙松桃璇"],["qwen-audio-3.0-tts-plus-longmuhongmo","龙暮虹沫"],["qwen-audio-3.0-tts-plus-longyushuangmu","龙雨霜暮"],["qwen-audio-3.0-tts-plus-longyuxiangxi","龙雨湘溪"],["qwen-audio-3.0-tts-plus-longluhuilang","龙露辉朗"],["qwen-audio-3.0-tts-plus-longfengmeiche","龙凤梅澈"],["qwen-audio-3.0-tts-plus-longshuoxidie","龙烁溪蝶"],["qwen-audio-3.0-tts-plus-longfuyingxuan","龙芙樱暄"],["qwen-audio-3.0-tts-plus-longxuanfuluan","龙萱芙鸾"],["qwen-audio-3.0-tts-plus-longxiuyulan","龙岫瑜岚"],["qwen-audio-3.0-tts-plus-longxiushuoche","龙岫烁澈"],["qwen-audio-3.0-tts-plus-longlianliuxiao","龙涟柳潇"],["qwen-audio-3.0-tts-plus-longlanlurong","龙岚露蓉"],["qwen-audio-3.0-tts-plus-longbaiquemo","龙柏鹊沫"],["qwen-audio-3.0-tts-plus-longyanxuyi","龙焱旭漪"],["qwen-audio-3.0-tts-plus-longxinzhenghe","龙昕筝荷"],["qwen-audio-3.0-tts-plus-longzhengxialing","龙筝霞凌"],["qwen-audio-3.0-tts-plus-longyingshuocan","龙樱朔璨"],["qwen-audio-3.0-tts-plus-longlinghuiyan","龙凌晦燕"],["qwen-audio-3.0-tts-plus-longzhuquanwang","龙竹泉望"],["qwen-audio-3.0-tts-plus-longyimuling","龙翼暮凌"],["qwen-audio-3.0-tts-plus-longlanxuejun","龙兰雪珺"],["qwen-audio-3.0-tts-plus-longlingyingshuo","龙翎樱朔"],["qwen-audio-3.0-tts-plus-longlingxiaolin","龙翎霄麟"],["qwen-audio-3.0-tts-plus-longshanhongyue","龙杉虹玥"],["qwen-audio-3.0-tts-plus-longxianzhenghe","龙弦筝鹤"],["qwen-audio-3.0-tts-plus-longlingzhixing","龙岭芷杏"],["qwen-audio-3.0-tts-plus-longlanjunrui","龙岚珺蕊"],["qwen-audio-3.0-tts-plus-longxintaofeng","龙昕桃凤"],["qwen-audio-3.0-tts-plus-longluyinglan","龙露莹岚"],["qwen-audio-3.0-tts-plus-longlanglianyue","龙朗涟玥"],["qwen-audio-3.0-tts-plus-longfushanmu","龙芙杉暮"],["qwen-audio-3.0-tts-plus-longqueyuxiang","龙雀煜湘"],["qwen-audio-3.0-tts-plus-longchengtaolian","龙澄桃莲"],["qwen-audio-3.0-tts-plus-longyuntinglian","龙云汀涟"],["qwen-audio-3.0-tts-plus-longyuquelu","龙羽雀露"],["qwen-audio-3.0-tts-plus-longjilinxiao","龙霁琳潇"],["qwen-audio-3.0-tts-plus-longyanchelin","龙焱澈琳"],["qwen-audio-3.0-tts-plus-longlinjinying","龙琳瑾樱"],["qwen-audio-3.0-tts-plus-longyaolanxuan","龙瑶岚萱"],["qwen-audio-3.0-tts-plus-longzhixingju","龙芷杏菊"],["qwen-audio-3.0-tts-plus-longronglingyan","龙蓉岭焱"],["qwen-audio-3.0-tts-plus-longxiudieyi","龙岫蝶熠"],["qwen-audio-3.0-tts-plus-longtongxianhong","龙彤弦鸿"],["qwen-audio-3.0-tts-plus-longrongjuxu","龙蓉菊旭"],["qwen-audio-3.0-tts-plus-longlanzhengyan","龙岚筝燕"],["qwen-audio-3.0-tts-plus-longxiantingfeng","龙弦汀峰"],["qwen-audio-3.0-tts-plus-longmeixiuhe","龙梅岫荷"],["qwen-audio-3.0-tts-plus-longxuanyixiao","龙暄漪霄"],["qwen-audio-3.0-tts-plus-longlanqueyan","龙岚鹊焱"],["qwen-audio-3.0-tts-plus-longtingyuanyi","龙汀渊熠"],["qwen-audio-3.0-tts-plus-longhesongrui","龙荷松蕊"],["qwen-audio-3.0-tts-plus-longsonghuiliu","龙松晦柳"],["qwen-audio-3.0-tts-plus-longlinyuemo","龙麟玥沫"],["qwen-audio-3.0-tts-plus-longyuyingdie","龙雨樱蝶"],["qwen-audio-3.0-tts-plus-longxianxinglan","龙弦星嵐"],["qwen-audio-3.0-tts-plus-longchuanyunling","龙川云翎"],["qwen-audio-3.0-tts-plus-longdielianxia","龙蝶涟霞"],["qwen-audio-3.0-tts-plus-longyuanzhiwei","龙渊芷薇"],["qwen-audio-3.0-tts-plus-longyuehongyan","龙月鸿妍"],["qwen-audio-3.0-tts-plus-longjitongfeng","龙霁桐峰"],["qwen-audio-3.0-tts-plus-longluanxiche","龙鸾曦澈"],["qwen-audio-3.0-tts-plus-longxihuiyan","龙溪晖燕"],["qwen-audio-3.0-tts-plus-longfengshuangfu","龙枫霜芙"],["qwen-audio-3.0-tts-plus-longliuxiuke","龙柳岫珂"],["qwen-audio-3.0-tts-plus-longyinglandie","龙莹岚蝶"],["qwen-audio-3.0-tts-plus-longlingxingxia","龙岭星霞"],["qwen-audio-3.0-tts-plus-longlanzhixu","龙岚芷旭"],["qwen-audio-3.0-tts-plus-longlanyuerong","龙岚月蓉"],["qwen-audio-3.0-tts-plus-longshuosongxuan","龙烁松萱"],["qwen-audio-3.0-tts-plus-longxuanzhuche","龙暄竹澈"],["qwen-audio-3.0-tts-plus-longxianlianyi","龙弦莲翼"],["qwen-audio-3.0-tts-plus-longbaijunzheng","龙柏珺筝"],["qwen-audio-3.0-tts-plus-longtongxingquan","龙彤杏泉"],["qwen-audio-3.0-tts-plus-longyirongzheng","龙熠蓉筝"],["qwen-audio-3.0-tts-plus-longshuohuimei","龙朔辉梅"],["qwen-audio-3.0-tts-plus-longluxiaohui","龙露潇晖"],["qwen-audio-3.0-tts-plus-longshanniting","龙杉霓汀"],["qwen-audio-3.0-tts-plus-longnixiwei","龙霓曦薇"],["qwen-audio-3.0-tts-plus-longcheyanxuan","龙澈焱暄"],["qwen-audio-3.0-tts-plus-longyuelanke","龙月澜珂"],["qwen-audio-3.0-tts-plus-longliulingfu","龙柳翎芙"],["qwen-audio-3.0-tts-plus-longhuitongyuan","龙晖彤渊"],["qwen-audio-3.0-tts-plus-longyaoxuanzhi","龙瑶璇芷"],["qwen-audio-3.0-tts-plus-longjunxinmu","龙珺昕暮"],["qwen-audio-3.0-tts-plus-longlingyilan","龙凌漪岚"],["qwen-audio-3.0-tts-plus-longlingxianxiu","龙翎弦岫"],["qwen-audio-3.0-tts-plus-longlianruimei","龙莲蕊梅"],["qwen-audio-3.0-tts-plus-longyumeixia","龙瑜梅霞"],["qwen-audio-3.0-tts-plus-longtaoliuhong","龙桃柳虹"],["qwen-audio-3.0-tts-plus-longjixilan","龙霁曦嵐"],["qwen-audio-3.0-tts-plus-longqintaoxuan","龙琴桃璇"],["qwen-audio-3.0-tts-plus-longzhengxiaocheng","龙筝晓澄"],["qwen-audio-3.0-tts-plus-longchuanqueyan","龙川鹊妍"],["qwen-audio-3.0-tts-plus-longlianchuanzhu","龙莲川竹"],["qwen-audio-3.0-tts-plus-longfengyuanquan","龙凤渊泉"],["qwen-audio-3.0-tts-plus-longsongchelin","龙松澈琳"],["qwen-audio-3.0-tts-plus-longmeixiaolan","龙梅霄嵐"],["qwen-audio-3.0-tts-plus-longtingheqing","龙汀鹤晴"],["qwen-audio-3.0-tts-plus-longxiyanjun","龙曦燕珺"],["qwen-audio-3.0-tts-plus-longyanhongqin","龙焱虹琴"],["qwen-audio-3.0-tts-plus-longyiliufu","龙熠柳芙"],["qwen-audio-3.0-tts-plus-longbaixuanshan","龙柏萱杉"],["qwen-audio-3.0-tts-plus-longbaiyunlin","龙柏云麟"],["qwen-audio-3.0-tts-plus-longxuanfengrui","龙璇风蕊"],["qwen-audio-3.0-tts-plus-longweijuquan","龙薇菊泉"],["qwen-audio-3.0-tts-plus-longjunhuixia","龙珺辉霞"],["qwen-audio-3.0-tts-plus-longquemeifeng","龙鹊梅峰"],["qwen-audio-3.0-tts-plus-longxianfengwei","龙弦凤薇"],["qwen-audio-3.0-tts-plus-longquexihui","龙鹊溪辉"],["qwen-audio-3.0-tts-plus-longyaoruilang","龙瑶蕊朗"],["qwen-audio-3.0-tts-plus-longlanlangwei","龙嵐朗薇"],["qwen-audio-3.0-tts-plus-longyingfengmu","龙莹枫暮"],["qwen-audio-3.0-tts-plus-longyaolinglan","龙瑶岭岚"],["qwen-audio-3.0-tts-plus-longkexuanzheng","龙珂暄筝"],["qwen-audio-3.0-tts-plus-longyuelinwang","龙玥麟望"],["qwen-audio-3.0-tts-plus-longtaotingyu","龙桃汀羽"],["qwen-audio-3.0-tts-plus-longxianyuanmei","龙弦渊梅"],["qwen-audio-3.0-tts-plus-longhuibaijun","龙晦柏珺"],["qwen-audio-3.0-tts-plus-longlinglinyao","龙凌麟瑶"],["qwen-audio-3.0-tts-plus-longfengmeihui","龙峰梅晖"],["qwen-audio-3.0-tts-plus-longlantongxuan","龙澜彤璇"],["qwen-audio-3.0-tts-plus-longdiechuanling","龙蝶川岭"],["qwen-audio-3.0-tts-plus-longlingjuhong","龙凌菊鸿"],["qwen-audio-3.0-tts-plus-longyunjinji","龙云瑾霁"],["qwen-audio-3.0-tts-plus-longsongqinglian","龙松晴涟"],["qwen-audio-3.0-tts-plus-longyuelinglan","龙玥凌嵐"],["qwen-audio-3.0-tts-plus-longxiuketao","龙岫珂桃"],["qwen-audio-3.0-tts-plus-longchenghongrui","龙澄鸿蕊"],["qwen-audio-3.0-tts-plus-longxueyuxia","龙雪瑜霞"],["qwen-audio-3.0-tts-plus-longhongxinxu","龙鸿昕旭"],["qwen-audio-3.0-tts-plus-longfenglanxiao","龙风兰潇"],["qwen-audio-3.0-tts-plus-longqinqueyi","龙琴鹊漪"],["qwen-audio-3.0-tts-plus-longquanlingfu","龙泉岭芙"],["qwen-audio-3.0-tts-plus-longxuxiyue","龙旭溪玥"],["qwen-audio-3.0-tts-plus-longmofengshuo","龙沫风烁"],["qwen-audio-3.0-tts-plus-longyishuojin","龙熠朔瑾"],["qwen-audio-3.0-tts-plus-longqueqinlan","龙雀琴嵐"],["qwen-audio-3.0-tts-plus-longquetongwang","龙鹊桐望"],["qwen-audio-3.0-tts-plus-longxuekeyu","龙雪珂雨"],["qwen-audio-3.0-tts-plus-longyiqueju","龙翼雀菊"],["qwen-audio-3.0-tts-plus-longcheshuofeng","龙澈朔枫"],["qwen-audio-3.0-tts-plus-longlanmuju","龙澜暮菊"],["qwen-audio-3.0-tts-plus-longcanlianxiu","龙璨莲岫"],["qwen-audio-3.0-tts-plus-longcanyanwang","龙璨燕望"],["qwen-audio-3.0-tts-plus-longlinxinghong","龙琳杏鸿"],["qwen-audio-3.0-tts-plus-longchengxuanxian","龙澄璇弦"],["qwen-audio-3.0-tts-plus-longyuxialan","龙煜霞澜"],["qwen-audio-3.0-tts-plus-longruiyuling","龙蕊煜翎"],["qwen-audio-3.0-tts-plus-longyiqinhui","龙熠琴晖"],["qwen-audio-3.0-tts-plus-longquefengmu","龙鹊风暮"],["qwen-audio-3.0-tts-plus-longyaoxuanke","龙瑶璇珂"],["qwen-audio-3.0-tts-plus-longshanxinglan","龙杉杏兰"],["qwen-audio-3.0-tts-plus-longyixiaowei","龙漪潇薇"],["qwen-audio-3.0-tts-plus-longlianchuanxuan","龙莲川璇"],["qwen-audio-3.0-tts-plus-longzhufengquan","龙竹峰泉"],["qwen-audio-3.0-tts-plus-longlangjiluan","龙朗霁鸾"],["qwen-audio-3.0-tts-plus-longyuyaoluan","龙羽瑶鸾"],["qwen-audio-3.0-tts-plus-longlianmeixiu","龙涟梅岫"],["qwen-audio-3.0-tts-plus-longmuhecan","龙暮鹤璨"],["qwen-audio-3.0-tts-plus-longlangruiling","龙朗蕊岭"],["qwen-audio-3.0-tts-plus-longyanzhihui","龙焱芷晖"],["qwen-audio-3.0-tts-plus-longxianlinxu","龙弦琳旭"],["qwen-audio-3.0-tts-plus-longhexuefeng","龙荷雪风"],["qwen-audio-3.0-tts-plus-longzhuqinxuan","龙竹琴萱"],["qwen-audio-3.0-tts-plus-longhongxiuyi","龙鸿岫翼"],["qwen-audio-3.0-tts-plus-longxixiani","龙曦霞霓"],["qwen-audio-3.0-tts-plus-longxuqinyuan","龙旭琴渊"],["qwen-audio-3.0-tts-plus-longyingfengwang","龙莹风望"],["qwen-audio-3.0-tts-plus-longquexuanyu","龙鹊萱羽"],["qwen-audio-3.0-tts-plus-longmohuiling","龙沫晖翎"],["qwen-audio-3.0-tts-plus-longyingtaomei","龙莹桃梅"],["qwen-audio-3.0-tts-plus-longyaoxinliu","龙瑶昕柳"],["qwen-audio-3.0-tts-plus-longshuangyuerong","龙霜玥蓉"],["qwen-audio-3.0-tts-plus-longlulanling","龙露嵐凌"],["qwen-audio-3.0-tts-plus-longruiyueju","龙蕊玥菊"],["qwen-audio-3.0-tts-plus-longyingjulan","龙莹菊兰"],["qwen-audio-3.0-tts-plus-longshanzhuxin","龙杉竹昕"],["qwen-audio-3.0-tts-plus-longlanxiaoling","龙兰晓翎"],["qwen-audio-3.0-tts-plus-longxikexing","龙曦珂星"],["qwen-audio-3.0-tts-plus-longshuanglanhong","龙霜兰虹"],["qwen-audio-3.0-tts-plus-longxialuling","龙霞露岭"],["qwen-audio-3.0-tts-plus-longxiangxizheng","龙湘曦筝"],["qwen-audio-3.0-tts-plus-longyanxueni","龙焱雪霓"],["qwen-audio-3.0-tts-plus-longxiuhuiyue","龙岫晖月"],["qwen-audio-3.0-tts-plus-longfengyanshuo","龙凤燕朔"],["qwen-audio-3.0-tts-plus-longtongquequan","龙彤鹊泉"],["qwen-audio-3.0-tts-plus-longyujulu","龙煜菊露"],["qwen-audio-3.0-tts-plus-longshuocanmu","龙烁璨暮"],["qwen-audio-3.0-tts-plus-longhehuiyi","龙鹤辉漪"],["qwen-audio-3.0-tts-plus-longxiaoyuque","龙潇煜雀"],["qwen-audio-3.0-tts-plus-longxulingji","龙旭凌霁"],["qwen-audio-3.0-tts-plus-longqueqingrui","龙雀晴蕊"],["qwen-audio-3.0-tts-plus-longxiufengdie","龙岫凤蝶"],["qwen-audio-3.0-tts-plus-longyuyanxuan","龙瑜燕暄"],["qwen-audio-3.0-tts-plus-longsongshuoling","龙松朔岭"],["qwen-audio-3.0-tts-plus-longxiyaoque","龙溪瑶雀"],["qwen-audio-3.0-tts-plus-longlanxiaoyu","龙兰霄雨"],["qwen-audio-3.0-tts-plus-longxuanmeilin","龙暄梅麟"],["qwen-audio-3.0-tts-plus-longjishuangjin","龙霁霜瑾"],["qwen-audio-3.0-tts-plus-longlingzhengcheng","龙翎筝澄"],["qwen-audio-3.0-tts-plus-longsongxinchuan","龙松昕川"],["qwen-audio-3.0-tts-plus-longlanxiaoyi","龙岚霄翼"],["qwen-audio-3.0-tts-plus-longchengzhiyan","龙澄芷燕"],["qwen-audio-3.0-tts-plus-longyuxinwang","龙煜昕望"],["qwen-audio-3.0-tts-plus-longfengweixian","龙枫薇弦"],["qwen-audio-3.0-tts-plus-longyanlanyun","龙妍岚云"],["qwen-audio-3.0-tts-plus-longchexinfeng","龙澈昕凤"],["qwen-audio-3.0-tts-plus-longhongcanyue","龙虹璨月"],["qwen-audio-3.0-tts-plus-longhediexiu","龙鹤蝶岫"],["qwen-audio-3.0-tts-plus-longyijunji","龙翼珺霁"],["qwen-audio-3.0-tts-plus-longshuangsongbai","龙霜松柏"],["qwen-audio-3.0-tts-plus-longlangxiwei","龙朗溪薇"],["qwen-audio-3.0-tts-plus-longyuanyuque","龙渊煜鹊"],["qwen-audio-3.0-tts-plus-longliulanxiang","龙柳岚湘"],["qwen-audio-3.0-tts-plus-longquezhujin","龙雀竹瑾"],["qwen-audio-3.0-tts-plus-longyixuanjun","龙漪暄珺"],["qwen-audio-3.0-tts-plus-longluanhuiyu","龙鸾辉雨"],["qwen-audio-3.0-tts-plus-longlinliuhe","龙琳柳荷"],["qwen-audio-3.0-tts-plus-longxuankemei","龙璇珂梅"],["qwen-audio-3.0-tts-plus-longxiaqueshan","龙霞雀杉"],["qwen-audio-3.0-tts-plus-longlianhuirui","龙涟晦蕊"],["qwen-audio-3.0-tts-plus-longquanluanhong","龙泉鸾虹"],["qwen-audio-3.0-tts-plus-longxingxiuquan","龙星岫泉"],["qwen-audio-3.0-tts-plus-longchengyanfeng","龙澄燕凤"],["qwen-audio-3.0-tts-plus-longxuanzhufeng","龙璇竹凤"],["qwen-audio-3.0-tts-plus-longtongshuoxiu","龙桐烁岫"],["qwen-audio-3.0-tts-plus-longyaoquezheng","龙瑶雀筝"],["qwen-audio-3.0-tts-plus-longxifengyi","龙曦凤漪"],["qwen-audio-3.0-tts-plus-longjunxiayan","龙珺霞妍"],["qwen-audio-3.0-tts-plus-longtongquanxiang","龙桐泉湘"],["qwen-audio-3.0-tts-plus-longyixiangtao","龙漪湘桃"],["qwen-audio-3.0-tts-plus-longlannihui","龙岚霓晖"],["qwen-audio-3.0-tts-plus-longxuanzhengju","龙萱筝菊"],["qwen-audio-3.0-tts-plus-longshanyusong","龙杉煜松"],["qwen-audio-3.0-tts-plus-longshanyilan","龙杉熠澜"],["qwen-audio-3.0-tts-plus-longshuochehui","龙朔澈晖"],["qwen-audio-3.0-tts-plus-longyiyusong","龙熠瑜松"],["qwen-audio-3.0-tts-plus-longlingqueyi","龙岭鹊熠"],["qwen-audio-3.0-tts-plus-longxiyuling","龙曦雨翎"],["qwen-audio-3.0-tts-plus-longjunfengqing","龙珺峰晴"],["qwen-audio-3.0-tts-plus-longyijinquan","龙翼瑾泉"],["qwen-audio-3.0-tts-plus-longyanhuixiao","龙焱辉潇"],["qwen-audio-3.0-tts-plus-longmulinghong","龙暮凌虹"],["qwen-audio-3.0-tts-plus-longchengxutao","龙澄旭桃"],["qwen-audio-3.0-tts-plus-longxiaosongyu","龙潇松雨"],["qwen-audio-3.0-tts-plus-longyantongxi","龙妍彤溪"],["qwen-audio-3.0-tts-plus-longxueronghui","龙雪蓉晦"],["qwen-audio-3.0-tts-plus-longyitingyan","龙漪汀焱"],["qwen-audio-3.0-tts-plus-longyijinhong","龙翼瑾鸿"],["qwen-audio-3.0-tts-plus-longlanghuishuang","龙朗辉霜"],["qwen-audio-3.0-tts-plus-longluyueqin","龙露玥琴"],["qwen-audio-3.0-tts-plus-longjinlianji","龙瑾莲霁"],["qwen-audio-3.0-tts-plus-longyueximu","龙玥溪暮"],["qwen-audio-3.0-tts-plus-longlanjunxu","龙岚珺旭"],["qwen-audio-3.0-tts-plus-longlanhuihui","龙兰辉晦"],["qwen-audio-3.0-tts-plus-longxiaohehui","龙霄鹤晖"],["qwen-audio-3.0-tts-plus-longlanxuanxian","龙兰暄弦"],["qwen-audio-3.0-tts-plus-longhuixuanyan","龙晖暄燕"],["qwen-audio-3.0-tts-plus-longxingyujun","龙星羽珺"],["qwen-audio-3.0-tts-plus-longyanyuantao","龙妍渊桃"],["qwen-audio-3.0-tts-plus-longsongquanxuan","龙松泉璇"],["qwen-audio-3.0-tts-plus-longxiaomohong","龙潇沫虹"],["qwen-audio-3.0-tts-plus-longxinyanshuo","龙昕妍烁"],["qwen-audio-3.0-tts-plus-longsongbaifeng","龙松柏枫"],["qwen-audio-3.0-tts-plus-longjiquexue","龙霁鹊雪"],["qwen-audio-3.0-tts-plus-longlangjixuan","龙朗霁萱"],["qwen-audio-3.0-tts-plus-longlanxiaqing","龙岚霞晴"],["qwen-audio-3.0-tts-plus-longjunlingtao","龙珺岭桃"],["qwen-audio-3.0-tts-plus-longfengjinhe","龙峰瑾鹤"],["qwen-audio-3.0-tts-plus-longbaixingyu","龙柏杏煜"],["qwen-audio-3.0-tts-plus-longshuanghuichuan","龙霜晖川"],["qwen-audio-3.0-tts-plus-longlingzhengtong","龙凌筝彤"],["qwen-audio-3.0-tts-plus-longjinxilan","龙瑾溪嵐"],["qwen-audio-3.0-tts-plus-longqingxiangju","龙晴湘菊"],["qwen-audio-3.0-tts-plus-longyaozhiqing","龙瑶芷晴"],["qwen-audio-3.0-tts-plus-longdieshuangluan","龙蝶霜鸾"],["qwen-audio-3.0-tts-plus-longxuanhongxi","龙萱鸿溪"],["qwen-audio-3.0-tts-plus-longyueyuqin","龙月瑜琴"],["qwen-audio-3.0-tts-plus-longjuhefeng","龙菊荷风"],["qwen-audio-3.0-tts-plus-longxianhelan","龙弦荷嵐"],["qwen-audio-3.0-tts-plus-longqingyanyun","龙晴焱云"],["qwen-audio-3.0-tts-plus-longlianliusong","龙莲柳松"],["qwen-audio-3.0-tts-plus-longzhujinxuan","龙竹瑾萱"],["qwen-audio-3.0-tts-plus-longshuangxuandie","龙霜萱蝶"],["qwen-audio-3.0-tts-plus-longluzhulan","龙露竹澜"],["qwen-audio-3.0-tts-plus-longyixiangcheng","龙熠湘澄"],["qwen-audio-3.0-tts-plus-longxuanyanyun","龙璇燕云"],["qwen-audio-3.0-tts-plus-longxuanchengdie","龙萱澄蝶"],["qwen-audio-3.0-tts-plus-longyiyulu","龙漪羽露"],["qwen-audio-3.0-tts-plus-longhonglingxue","龙鸿岭雪"],["qwen-audio-3.0-tts-plus-longyilianxia","龙翼莲霞"],["qwen-audio-3.0-tts-plus-longlulanxuan","龙露岚萱"],["qwen-audio-3.0-tts-plus-longyizhengmu","龙熠筝暮"],["qwen-audio-3.0-tts-plus-longhexueling","龙荷雪翎"],["qwen-audio-3.0-tts-plus-longhuishanshuo","龙晖杉朔"],["qwen-audio-3.0-tts-plus-longyifenghe","龙熠枫荷"],["qwen-audio-3.0-tts-plus-longfengxuanxing","龙风璇杏"],["qwen-audio-3.0-tts-plus-longxueyujun","龙雪瑜珺"],["qwen-audio-3.0-tts-plus-longmolinglian","龙沫岭莲"],["qwen-audio-3.0-tts-plus-longjinlingshuang","龙瑾翎霜"],["qwen-audio-3.0-tts-plus-longweimeiyi","龙薇梅翼"],["qwen-audio-3.0-tts-plus-longxiaquehong","龙霞鹊鸿"],["qwen-audio-3.0-tts-plus-longlanwangyi","龙澜望翼"],["qwen-audio-3.0-tts-plus-longxiniyan","龙溪霓燕"],["qwen-audio-3.0-tts-plus-longyufengmo","龙煜枫沫"],["qwen-audio-3.0-tts-plus-longzhengxike","龙筝溪珂"],["qwen-audio-3.0-tts-plus-longjunqingyu","龙珺晴煜"],["qwen-audio-3.0-tts-plus-longtongwangque","龙桐望鹊"],["qwen-audio-3.0-tts-plus-longxueniling","龙雪霓翎"],["qwen-audio-3.0-tts-plus-longyuxiangxia","龙羽湘霞"],["qwen-audio-3.0-tts-plus-longfenglanlu","龙风兰露"],["qwen-audio-3.0-tts-plus-longyuhongche","龙羽鸿澈"],["qwen-audio-3.0-tts-plus-longlangqingyi","龙朗晴翼"],["qwen-audio-3.0-tts-plus-longlanquancheng","龙嵐泉澄"],["qwen-audio-3.0-tts-plus-longluanyuxu","龙鸾瑜旭"],["qwen-audio-3.0-tts-plus-longtinghongxiao","龙汀鸿霄"],["qwen-audio-3.0-tts-plus-longfuhuiqing","龙芙晦晴"],["qwen-audio-3.0-tts-plus-longwangyuanxing","龙望渊杏"],["qwen-audio-3.0-tts-plus-longquanqingshan","龙泉晴杉"],["qwen-audio-3.0-tts-plus-longyaoshuoyu","龙瑶朔瑜"],["qwen-audio-3.0-tts-plus-longhuiluling","龙晦露凌"],["qwen-audio-3.0-tts-plus-longlinbaitong","龙琳柏彤"],["qwen-audio-3.0-tts-plus-longyuxiangzhi","龙羽湘芷"],["qwen-audio-3.0-tts-plus-longhexuanlan","龙荷萱澜"],["qwen-audio-3.0-tts-plus-longlingchengyi","龙凌澄翼"],["qwen-audio-3.0-tts-plus-longyanyaolu","龙焱瑶露"],["qwen-audio-3.0-tts-plus-longtongjichuan","龙彤霁川"],["qwen-audio-3.0-tts-plus-longlinchengquan","龙麟澄泉"],["qwen-audio-3.0-tts-plus-longhuiquanqing","龙晖泉晴"],["qwen-audio-3.0-tts-plus-longlanlingcan","龙兰凌璨"],["qwen-audio-3.0-tts-plus-longlanquexiao","龙兰雀潇"],["qwen-audio-3.0-tts-plus-longmeitingsong","龙梅汀松"],["qwen-audio-3.0-tts-plus-longbaikehui","龙柏珂晦"],["qwen-audio-3.0-tts-plus-longtingjinxi","龙汀瑾溪"],["qwen-audio-3.0-tts-plus-longcanlingying","龙璨凌莹"],["qwen-audio-3.0-tts-plus-longyanlianyao","龙焱涟瑶"],["qwen-audio-3.0-tts-plus-longximusong","龙曦暮松"],["qwen-audio-3.0-tts-plus-longchexueyue","龙澈雪月"],["qwen-audio-3.0-tts-plus-longhuichengfu","龙晖澄芙"],["qwen-audio-3.0-tts-plus-longchengdieshuo","龙澄蝶烁"],["qwen-audio-3.0-tts-plus-longlanyimo","龙澜熠沫"],["qwen-audio-3.0-tts-plus-longchuanrongshuo","龙川蓉朔"],["qwen-audio-3.0-tts-plus-longxiuquanwang","龙岫泉望"],["qwen-audio-3.0-tts-plus-longquediechuan","龙鹊蝶川"],["qwen-audio-3.0-tts-plus-longyanyuju","龙妍煜菊"],["qwen-audio-3.0-tts-plus-longnilanfeng","龙霓岚凤"],["qwen-audio-3.0-tts-plus-longxiangxiaozheng","龙湘霄筝"],["qwen-audio-3.0-tts-plus-longfengmeiwei","龙峰梅薇"],["qwen-audio-3.0-tts-plus-longjuqinshuang","龙菊琴霜"],["qwen-audio-3.0-tts-plus-longyandierong","龙焱蝶蓉"],["qwen-audio-3.0-tts-plus-longkechengji","龙珂澄霁"],["qwen-audio-3.0-tts-plus-longlanbailan","龙嵐柏澜"],["qwen-audio-3.0-tts-plus-longlanjunxing","龙澜珺星"],["qwen-audio-3.0-tts-plus-longshuangjinlan","龙霜瑾澜"],["qwen-audio-3.0-tts-plus-longjinlianxiao","龙瑾涟晓"],["qwen-audio-3.0-tts-plus-longlanfengyu","龙嵐凤羽"],["qwen-audio-3.0-tts-plus-longshuangchexiao","龙霜澈霄"],["qwen-audio-3.0-tts-plus-longlingjinquan","龙凌瑾泉"],["qwen-audio-3.0-tts-plus-longlanlingying","龙嵐凌莹"],["qwen-audio-3.0-tts-plus-longlanqinluan","龙兰琴鸾"],["qwen-audio-3.0-tts-plus-longxiaoyulan","龙霄羽岚"],["qwen-audio-3.0-tts-plus-longyuxiangfeng","龙煜湘凤"],["qwen-audio-3.0-tts-plus-longxuefenghe","龙雪风荷"],["qwen-audio-3.0-tts-plus-longlingtingxiu","龙岭汀岫"],["qwen-audio-3.0-tts-plus-longkeyanyu","龙珂焱瑜"],["qwen-audio-3.0-tts-plus-longyanhonglin","龙焱虹琳"],["qwen-audio-3.0-tts-plus-longxiaoxianglian","龙潇湘涟"],["qwen-audio-3.0-tts-plus-longlingxingyi","龙岭星翼"],["qwen-audio-3.0-tts-plus-longdiemujun","龙蝶暮珺"],["qwen-audio-3.0-tts-plus-longhuilingfu","龙辉岭芙"],["qwen-audio-3.0-tts-plus-longjishuangmu","龙霁霜暮"],["qwen-audio-3.0-tts-plus-longjushuorong","龙菊朔蓉"],["qwen-audio-3.0-tts-plus-longtaoxingque","龙桃星鹊"],["qwen-audio-3.0-tts-plus-longsonglinwang","龙松麟望"],["qwen-audio-3.0-tts-plus-longxiaoyanling","龙潇焱岭"],["qwen-audio-3.0-tts-plus-longhuiheting","龙晦荷汀"],["qwen-audio-3.0-tts-plus-longxinchuanyi","龙昕川漪"],["qwen-audio-3.0-tts-plus-longshanxiulian","龙杉岫涟"],["qwen-audio-3.0-tts-plus-longlangjishuo","龙朗霁朔"],["qwen-audio-3.0-tts-plus-longyanchuantao","龙焱川桃"],["qwen-audio-3.0-tts-plus-longxiaolinzhi","龙霄琳芷"],["qwen-audio-3.0-tts-plus-longhuiyingwang","龙晦樱望"],["qwen-audio-3.0-tts-plus-longyuchuanlan","龙瑜川岚"],["qwen-audio-3.0-tts-plus-longjinmeicheng","龙瑾梅澄"],["qwen-audio-3.0-tts-plus-longluanlanju","龙鸾岚菊"],["qwen-audio-3.0-tts-plus-longjintongxi","龙瑾彤溪"],["qwen-audio-3.0-tts-plus-longxulianxia","龙旭莲霞"],["qwen-audio-3.0-tts-plus-longxinglianwei","龙杏涟薇"],["qwen-audio-3.0-tts-plus-longweihezheng","龙薇荷筝"],["qwen-audio-3.0-tts-plus-longrongshuangxuan","龙蓉霜暄"],["qwen-audio-3.0-tts-plus-longcanruishuang","龙璨蕊霜"],["qwen-audio-3.0-tts-plus-longyuetongling","龙玥彤岭"],["qwen-audio-3.0-tts-plus-longyunlingbai","龙云凌柏"],["qwen-audio-3.0-tts-plus-longchuanxuxing","龙川旭杏"],["qwen-audio-3.0-tts-plus-longkejinhui","龙珂瑾晖"],["qwen-audio-3.0-tts-plus-longxuchengrui","龙旭澄蕊"],["qwen-audio-3.0-tts-plus-longshandiefeng","龙杉蝶风"],["qwen-audio-3.0-tts-plus-longlanfengxia","龙澜枫霞"],["qwen-audio-3.0-tts-plus-longfengxiaolin","龙风晓琳"],["qwen-audio-3.0-tts-plus-longyuejinxiu","龙玥瑾岫"],["qwen-audio-3.0-tts-plus-longhexiaofeng","龙荷潇峰"],["qwen-audio-3.0-tts-plus-longzhuyuebai","龙竹玥柏"],["qwen-audio-3.0-tts-plus-longhuiliantong","龙晖莲彤"],["qwen-audio-3.0-tts-plus-longhongyanxuan","龙虹妍璇"],["qwen-audio-3.0-tts-plus-longshanyancan","龙杉焱璨"],["qwen-audio-3.0-tts-plus-longxiangkeyao","龙湘珂瑶"],["qwen-audio-3.0-tts-plus-longfenghechuan","龙枫荷川"],["qwen-audio-3.0-tts-plus-longyunfuhong","龙云芙鸿"],["qwen-audio-3.0-tts-plus-longlanweiyue","龙岚薇玥"],["qwen-audio-3.0-tts-plus-longfuxuyu","龙芙旭羽"],["qwen-audio-3.0-tts-plus-longyuxuanmei","龙雨暄梅"],["qwen-audio-3.0-tts-plus-longbaifengshuo","龙柏凤朔"],["qwen-audio-3.0-tts-plus-longwangmeican","龙望梅璨"],["qwen-audio-3.0-tts-plus-longyanzhihe","龙焱芷荷"],["qwen-audio-3.0-tts-plus-longxiuxiayu","龙岫霞煜"],["qwen-audio-3.0-tts-plus-longxianlingling","龙弦凌岭"],["qwen-audio-3.0-tts-plus-longlanrongshuo","龙嵐蓉朔"],["qwen-audio-3.0-tts-plus-longyiqinghui","龙漪晴晦"],["qwen-audio-3.0-tts-plus-longchezhuyu","龙澈竹雨"],["qwen-audio-3.0-tts-plus-longchengliansong","龙澄涟松"],["qwen-audio-3.0-tts-plus-longtingquezhu","龙汀鹊竹"],["qwen-audio-3.0-tts-plus-longtongmuyuan","龙彤暮渊"],["qwen-audio-3.0-tts-plus-longyuxiulan","龙雨岫兰"],["qwen-audio-3.0-tts-plus-longxiucheyu","龙岫澈雨"],["qwen-audio-3.0-tts-plus-longlangjunji","龙朗珺霁"],["qwen-audio-3.0-tts-plus-longlianyunxia","龙莲云霞"],["qwen-audio-3.0-tts-plus-longmoyulu","龙沫雨露"],["qwen-audio-3.0-tts-plus-longjinlinfeng","龙瑾麟枫"],["qwen-audio-3.0-tts-plus-longqinghexi","龙晴鹤溪"],["qwen-audio-3.0-tts-plus-longyilanni","龙漪兰霓"],["qwen-audio-3.0-tts-plus-longlanxinglin","龙岚星琳"],["qwen-audio-3.0-tts-plus-longjimoyan","龙霁沫燕"],["qwen-audio-3.0-tts-plus-longruirongxiu","龙蕊蓉岫"],["qwen-audio-3.0-tts-plus-longyingtaoji","龙莹桃霁"],["qwen-audio-3.0-tts-plus-longfengxindie","龙风昕蝶"],["qwen-audio-3.0-tts-plus-longxuanyinglu","龙萱樱露"],["qwen-audio-3.0-tts-plus-longqinghuilang","龙晴辉朗"],["qwen-audio-3.0-tts-plus-longronghongxue","龙蓉虹雪"],["qwen-audio-3.0-tts-plus-longruimoliu","龙蕊沫柳"],["qwen-audio-3.0-tts-plus-longhexiaoxuan","龙荷潇璇"],["qwen-audio-3.0-tts-plus-longchengyuhui","龙澄瑜辉"],["qwen-audio-3.0-tts-plus-longxuanlinju","龙萱琳菊"],["qwen-audio-3.0-tts-plus-longlinlinying","龙麟琳莹"],["qwen-audio-3.0-tts-plus-longyilangyan","龙熠朗燕"],["qwen-audio-3.0-tts-plus-longshuanglanhui","龙霜岚晖"],["qwen-audio-3.0-tts-plus-longyiyuxian","龙漪瑜弦"],["qwen-audio-3.0-tts-plus-longsonglinhe","龙松琳鹤"],["qwen-audio-3.0-tts-plus-longxuanzhilin","龙萱芷琳"],["qwen-audio-3.0-tts-plus-longfengyuxiao","龙峰雨霄"],["qwen-audio-3.0-tts-plus-longxiaoyihe","龙霄漪荷"],["qwen-audio-3.0-tts-plus-longlianyingyue","龙莲樱玥"],["qwen-audio-3.0-tts-plus-longqingyiyao","龙晴翼瑶"],["qwen-audio-3.0-tts-plus-longshuangweihe","龙霜薇鹤"],["qwen-audio-3.0-tts-plus-longquantaolan","龙泉桃嵐"],["qwen-audio-3.0-tts-plus-longchuanyingyue","龙川樱玥"],["qwen-audio-3.0-tts-plus-longliutaohong","龙柳桃虹"],["qwen-audio-3.0-tts-plus-longrongxianyu","龙蓉弦煜"],["qwen-audio-3.0-tts-plus-longluanxuanling","龙鸾萱凌"],["qwen-audio-3.0-tts-plus-longhefenglian","龙鹤峰涟"],["qwen-audio-3.0-tts-plus-longjunfuyu","龙珺芙羽"],["qwen-audio-3.0-tts-plus-longfengqinji","龙峰琴霁"],["qwen-audio-3.0-tts-plus-longyingyiyu","龙樱翼瑜"],["qwen-audio-3.0-tts-plus-longchezhihong","龙澈芷虹"],["qwen-audio-3.0-tts-plus-longfulingmu","龙芙凌暮"],["qwen-audio-3.0-tts-plus-longxuansongxing","龙璇松杏"],["qwen-audio-3.0-tts-plus-longhecherong","龙鹤澈蓉"],["qwen-audio-3.0-tts-plus-longlianlanyuan","龙莲嵐渊"],["qwen-audio-3.0-tts-plus-longxiutongni","龙岫桐霓"],["qwen-audio-3.0-tts-plus-longtongheji","龙桐荷霁"],["qwen-audio-3.0-tts-plus-longfengmohui","龙枫沫晖"],["qwen-audio-3.0-tts-plus-longquanxuanshuang","龙泉暄霜"],["qwen-audio-3.0-tts-plus-longlinheyi","龙麟荷熠"],["qwen-audio-3.0-tts-plus-longhuisongxiao","龙晦松晓"],["qwen-audio-3.0-tts-plus-longyiyushuo","龙翼雨烁"],["qwen-audio-3.0-tts-plus-longxinyuanxing","龙昕渊星"],["qwen-audio-3.0-tts-plus-longxiaoxingyi","龙晓星漪"],["qwen-audio-3.0-tts-plus-longlianjinxing","龙涟瑾星"],["qwen-audio-3.0-tts-plus-longshanzhengqin","龙杉筝琴"],["qwen-audio-3.0-tts-plus-longxuantaoshuo","龙萱桃烁"],["qwen-audio-3.0-tts-plus-longlingweiluan","龙翎薇鸾"],["qwen-audio-3.0-tts-plus-longfengxiuche","龙凤岫澈"],["qwen-audio-3.0-tts-plus-longlinshuoxi","龙琳朔溪"],["qwen-audio-3.0-tts-plus-longyaofenghe","龙瑶凤鹤"],["qwen-audio-3.0-tts-plus-longyucanxiao","龙雨璨晓"],["qwen-audio-3.0-tts-plus-longxilanque","龙溪澜雀"],["qwen-audio-3.0-tts-plus-longcheqinyi","龙澈琴漪"],["qwen-audio-3.0-tts-plus-longxuequanshuo","龙雪泉朔"],["qwen-audio-3.0-tts-plus-longshanyuxing","龙杉瑜星"],["qwen-audio-3.0-tts-plus-longlantongluan","龙岚彤鸾"],["qwen-audio-3.0-tts-plus-longbaichexuan","龙柏澈萱"],["qwen-audio-3.0-tts-plus-longlangmoyue","龙朗沫玥"],["qwen-audio-3.0-tts-plus-longwangjixi","龙望霁溪"],["qwen-audio-3.0-tts-plus-longshuangqinque","龙霜琴雀"],["qwen-audio-3.0-tts-plus-longkeyuecan","龙珂月璨"],["qwen-audio-3.0-tts-plus-longyuanruiling","龙渊蕊翎"],["qwen-audio-3.0-tts-plus-longquefengshuo","龙雀枫朔"],["qwen-audio-3.0-tts-plus-longxishuoxuan","龙溪烁璇"],["qwen-audio-3.0-tts-plus-longtongquanxi","龙彤泉溪"],["qwen-audio-3.0-tts-plus-longhetongcan","龙鹤彤璨"],["qwen-audio-3.0-tts-plus-longyuyuzheng","龙瑜羽筝"],["qwen-audio-3.0-tts-plus-longjunqueyu","龙珺鹊羽"],["qwen-audio-3.0-tts-plus-longzhenglanyao","龙筝兰瑶"],["qwen-audio-3.0-tts-plus-longqingxiaoxiang","龙晴霄湘"],["qwen-audio-3.0-tts-plus-longyueyaoling","龙月瑶翎"],["qwen-audio-3.0-tts-plus-longlinhongxi","龙麟鸿溪"],["qwen-audio-3.0-tts-plus-longchengtingtong","龙澄汀桐"],["qwen-audio-3.0-tts-plus-longtonghewei","龙桐荷薇"],["qwen-audio-3.0-tts-plus-longlanjulu","龙澜菊露"],["qwen-audio-3.0-tts-plus-longyingdielin","龙莹蝶琳"],["qwen-audio-3.0-tts-plus-longyulianrong","龙羽莲蓉"],["qwen-audio-3.0-tts-plus-longhuiyanxing","龙辉焱杏"],["qwen-audio-3.0-tts-plus-longquexuhui","龙雀旭辉"],["qwen-audio-3.0-tts-plus-longkeyuwang","龙珂煜望"],["qwen-audio-3.0-tts-plus-longyushanluan","龙瑜杉鸾"],["qwen-audio-3.0-tts-plus-longweiquancheng","龙薇泉澄"],["qwen-audio-3.0-tts-plus-loongolivialin","Olivia Lin"],["qwen-audio-3.0-tts-plus-loonglunawang","Luna Wang"],["qwen-audio-3.0-tts-plus-loongalexanderhu","Alexander Hu"],["qwen-audio-3.0-tts-plus-loongnorahu","Nora Hu"],["qwen-audio-3.0-tts-plus-loongadriangao","Adrian Gao"],["qwen-audio-3.0-tts-plus-loongjameszhao","James Zhao"],["qwen-audio-3.0-tts-plus-loongryanma","Ryan Ma"],["qwen-audio-3.0-tts-plus-loongivyhu","Ivy Hu"],["qwen-audio-3.0-tts-plus-longyingbaozi","龙应宝子"],["qwen-audio-3.0-tts-plus-longyingyali","龙应压力"],["qwen-audio-3.0-tts-plus-longyingyueyue","龙应越越"],["qwen-audio-3.0-tts-plus-longyingxiaola","龙应小辣"],["qwen-audio-3.0-tts-plus-longyingyifan","龙应一帆"],["qwen-audio-3.0-tts-plus-longyinglanxin","龙应岚心"],["qwen-audio-3.0-tts-plus-longyingmuyu","龙应沐语"],["qwen-audio-3.0-tts-plus-longyingyulu","龙应玉路"],["qwen-audio-3.0-tts-plus-longyingmomo","龙应末末"],["qwen-audio-3.0-tts-plus-longyingshiyu","龙应时渝"],["qwen-audio-3.0-tts-plus-longyinghaitai","龙应海台"],["qwen-audio-3.0-tts-plus-longyinghaiyuan","龙应海远"],["qwen-audio-3.0-tts-plus-longyingwumao","龙应吾茂"]],"qwen3-tts-flash":[["Cherry","芊悦"],["Serena","苏瑶"],["Ethan","晨煦"],["Chelsie","千雪"],["Momo","茉兔"],["Vivian","十三"],["Moon","月白"],["Maia","四月"],["Kai","凯"],["Nofish","不吃鱼"],["Bella","萌宝"],["Jennifer","詹妮弗"],["Ryan","甜茶"],["Katerina","卡捷琳娜"],["Aiden","艾登"],["Eldric","沧明子"],["Mia","乖小妹"],["Mochi","沙小弥"],["Bellona","燕铮莺"],["Vincent","田叔"],["Bunny","萌小姬"],["Neil","阿闻"],["Elias","墨讲师"],["Arthur","徐大爷"],["Nini","邻家妹妹"],["Seren","小婉"],["Pip","顽屁小孩"],["Stella","少女阿月"],["Bodega","博德加"],["Sonrisa","索尼莎"],["Alek","阿列克"],["Dolce","多尔切"],["Sohee","素熙"],["Ono","小野杏"],["Lenn","莱恩"],["Emilien","埃米尔安"],["Andre","安德雷"],["Radio","拉迪奥·戈尔"],["Jada","上海-阿珍"],["Dylan","北京-晓东"],["Li","南京-老李"],["Marcus","陕西-秦川"],["Roy","闽南-阿杰"],["Peter","天津-李彼得"],["Sunny","四川-晴儿"],["Eric","四川-程川"],["Rocky","粤语-阿强"],["Kiki","粤语-阿清"]],"qwen3-tts-instruct-flash":[],"qwen3-tts-instruct-flash-realtime":[],"qwen-tts":[],"qwen3-tts-vc-realtime-2026-01-15":[],"qwen3-tts-flash-realtime":[["Cherry","芊悦"],["Serena","苏瑶"],["Ethan","晨煦"],["Chelsie","千雪"],["Momo","茉兔"],["Vivian","十三"],["Moon","月白"],["Maia","四月"],["Kai","凯"],["Nofish","不吃鱼"],["Bella","萌宝"],["Jennifer","詹妮弗"],["Ryan","甜茶"],["Katerina","卡捷琳娜"],["Aiden","艾登"],["Eldric","沧明子"],["Mia","乖小妹"],["Mochi","沙小弥"],["Bellona","燕铮莺"],["Vincent","田叔"],["Bunny","萌小姬"],["Neil","阿闻"],["Elias","墨讲师"],["Arthur","徐大爷"],["Nini","邻家妹妹"],["Seren","小婉"],["Pip","顽屁小孩"],["Stella","少女阿月"],["Bodega","博德加"],["Sonrisa","索尼莎"],["Alek","阿列克"],["Dolce","多尔切"],["Sohee","素熙"],["Ono","小野杏"],["Lenn","莱恩"],["Emilien","埃米尔安"],["Andre","安德雷"],["Radio","拉迪奥·戈尔"],["Jada","上海-阿珍"],["Dylan","北京-晓东"],["Li","南京-老李"],["Marcus","陕西-秦川"],["Roy","闽南-阿杰"],["Peter","天津-李彼得"],["Sunny","四川-晴儿"],["Eric","四川-程川"],["Rocky","粤语-阿强"],["Kiki","粤语-阿清"]]}},"cosyvoice":{"models":[["cosyvoice-v3-flash","cosyvoice-v3-flash"],["cosyvoice-v3-plus","cosyvoice-v3-plus"],["cosyvoice-v3.5-flash","cosyvoice-v3.5-flash"],["cosyvoice-v3.5-plus","cosyvoice-v3.5-plus"],["cosyvoice-v2","cosyvoice-v2"]],"voices":{"cosyvoice-v3-flash":[["longanyang","龙安洋"],["longanhuan_v3","龙安欢（V3）"],["longanhuan","龙安欢"],["longhuhu_v3","龙呼呼"],["longpaopao_v3","龙泡泡"],["longjielidou_v3","龙杰力豆"],["longxian_v3","龙仙"],["longling_v3","龙铃"],["longshanshan_v3","龙闪闪"],["longniuniu_v3","龙牛牛"],["longjiaxin_v3","龙嘉欣"],["longjiayi_v3","龙嘉怡"],["longanyue_v3","龙安粤"],["longlaotie_v3","龙老铁"],["longshange_v3","龙陕哥"],["longanmin_v3","龙安闽"],["loongkyong_v3","loongkyong"],["loongriko_v3","Riko"],["loongtomoka_v3","loongtomoka"],["loongabby_v3","loongabby"],["loongandy_v3","loongandy"],["loongannie_v3","loongannie"],["loongava_v3","loongava"],["loongbeth_v3","loongbeth"],["loongbetty_v3","loongbetty"],["loongcally_v3","loongcally"],["loongcindy_v3","loongcindy"],["loongdavid_v3","loongdavid"],["loongdonna_v3","loongdonna"],["loongemily_v3","loongemily"],["loongeric_v3","loongeric"],["loongluna_v3","loongluna"],["loongluca_v3","loongluca"],["loongtomoya_v3","loongtomoya"],["loongyuuna_v3","Yuuna"],["loongyuuma_v3","Yuuma"],["loongjihun_v3","Jihun"],["loongindah_v3","loongindah"],["longfei_v3","龙飞"],["longyingxiao_v3","龙应笑"],["longyingxun_v3","龙应询"],["longyingjing_v3","龙应静"],["longyingling_v3","龙应聆"],["longyingtao_v3","龙应桃"],["longxiaochun_v3","龙小淳"],["longxiaoxia_v3","龙小夏"],["longyumi_v3","YUMI"],["longanyun_v3","龙安昀"],["longanwen_v3","龙安温"],["longanli_v3","龙安莉"],["longanlang_v3","龙安朗"],["longyingmu_v3","龙应沐"],["longantai_v3","龙安台"],["longhua_v3","龙华"],["longcheng_v3","龙橙"],["longze_v3","龙泽"],["longzhe_v3","龙哲"],["longyan_v3","龙颜"],["longxing_v3","龙星"],["longtian_v3","龙天"],["longwan_v3","龙婉"],["longqiang_v3","龙嫱"],["longfeifei_v3","龙菲菲"],["longhao_v3","龙浩"],["longanrou_v3","龙安柔"],["longhan_v3","龙寒"],["longanzhi_v3","龙安智"],["longanling_v3","龙安灵"],["longanya_v3","龙安雅"],["longanqin_v3","龙安亲"],["longmiao_v3","龙妙"],["longsanshu_v3","龙三叔"],["longyuan_v3","龙媛"],["longyue_v3","龙悦"],["longxiu_v3","龙修"],["longnan_v3","龙楠"],["longwanjun_v3","龙婉君"],["longyichen_v3","龙逸尘"],["longlaobo_v3","龙老伯"],["longlaoyi_v3","龙老姨"],["longjiqi_v3","龙机器"],["longhouge_v3","龙猴哥"],["longdaiyu_v3","龙黛玉"],["longanran_v3","龙安燃"],["longanxuan_v3","龙安宣"],["longshuo_v3","龙硕"],["longshu_v3","龙书"],["loongbella_v3","Bella3.0"]],"cosyvoice-v3-plus":[["longanyang","龙安洋"],["longanhuan","龙安欢"]],"cosyvoice-v3.5-flash":[],"cosyvoice-v3.5-plus":[],"cosyvoice-v2":[["longyingxiao","龙应笑"],["longjiqi","龙机器"],["longhouge","龙猴哥"],["longjixin","龙机心"],["longanyue","龙安粤"],["longshange","龙陕哥"],["longanmin","龙安敏"],["longdaiyu","龙黛玉"],["longgaoseng","龙高僧"],["longanli","龙安莉"],["longanlang","龙安朗"],["longanwen","龙安温"],["longanyun","龙安昀"],["longyumi_v2","YUMI"],["longxiaochun_v2","龙小淳"],["longxiaoxia_v2","龙小夏"],["longyichen","龙逸尘"],["longwanjun","龙婉君"],["longlaobo","龙老伯"],["longlaoyi","龙老姨"],["longbaizhi","龙白芷"],["longsanshu","龙三叔"],["longxiu_v2","龙修"],["longmiao_v2","龙妙"],["longyue_v2","龙悦"],["longnan_v2","龙楠"],["longyuan_v2","龙媛"],["longanqin","龙安亲"],["longanya","龙安雅"],["longanshuo","龙安朔"],["longanling","龙安灵"],["longanzhi","龙安智"],["longanrou","龙安柔"],["longqiang_v2","龙嫱"],["longhan_v2","龙寒"],["longxing_v2","龙星"],["longhua_v2","龙华"],["longwan_v2","龙婉"],["longcheng_v2","龙橙"],["longfeifei_v2","龙菲菲"],["longxiaocheng_v2","龙小诚"],["longzhe_v2","龙哲"],["longyan_v2","龙颜"],["longtian_v2","龙天"],["longze_v2","龙泽"],["longshao_v2","龙邵"],["longhao_v2","龙浩"],["kabuleshen_v2","龙深"],["longhuhu","龙呼呼"],["longanpei","龙安培"],["longwangwang","龙汪汪"],["longpaopao","龙泡泡"],["longshanshan","龙闪闪"],["longniuniu","龙牛牛"],["longyingmu","龙应沐"],["longyingxun","龙应询"],["longyingcui","龙应催"],["longyingda","龙应答"],["longyingjing","龙应静"],["longyingyan","龙应严"],["longyingtian","龙应甜"],["longyingbing","龙应冰"],["longyingtao","龙应桃"],["longyingling","龙应聆"],["longanran","龙安燃"],["longanxuan","龙安宣"],["longanchong","龙安冲"],["longanping","龙安萍"],["longjielidou_v2","龙杰力豆"],["longling_v2","龙铃"],["longke_v2","龙可"],["longxian_v2","龙仙"],["longlaotie_v2","龙老铁"],["longjiayi_v2","龙嘉怡"],["longtao_v2","龙桃"],["longfei_v2","龙飞"],["libai_v2","李白"],["longjin_v2","龙津"],["longshu_v2","龙书"],["loongbella_v2","Bella2.0"],["longshuo_v2","龙硕"],["longxiaobai_v2","龙小白"],["longjing_v2","龙婧"],["loongstella_v2","loongstella"],["loongyuuna_v2","loongyuuna"],["loongyuuma_v2","loongyuuma"],["loongjihun_v2","loongjihun"],["loongeva_v2","loongeva"],["loongbrian_v2","loongbrian"],["loongluna_v2","loongluna"],["loongluca_v2","loongluca"],["loongemily_v2","loongemily"],["loongeric_v2","loongeric"],["loongabby_v2","loongabby"],["loongannie_v2","loongannie"],["loongandy_v2","loongandy"],["loongava_v2","loongava"],["loongbeth_v2","loongbeth"],["loongbetty_v2","loongbetty"],["loongcindy_v2","loongcindy"],["loongcally_v2","loongcally"],["loongdavid_v2","loongdavid"],["loongdonna_v2","loongdonna"],["loongkyong_v2","loongkyong"],["loongtomoka_v2","loongtomoka"],["loongtomoya_v2","loongtomoya"]]}},"minimax":{"models":[["speech-2.8-hd","speech-2.8-hd"],["speech-2.8-turbo","speech-2.8-turbo"],["speech-2.6-hd","speech-2.6-hd"],["speech-2.6-turbo","speech-2.6-turbo"],["speech-02-hd","speech-02-hd"],["speech-02-turbo","speech-02-turbo"],["speech-01-hd","speech-01-hd"],["speech-01-turbo","speech-01-turbo"]],"voices":{"speech-2.8-hd":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"speech-2.8-turbo":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"speech-2.6-hd":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"speech-2.6-turbo":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"speech-02-hd":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"speech-02-turbo":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"speech-01-hd":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"speech-01-turbo":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]]}},"bailian_minimax":{"models":[["MiniMax/speech-02-hd","MiniMax/speech-02-hd"],["MiniMax/speech-02-turbo","MiniMax/speech-02-turbo"],["MiniMax/speech-2.8-hd","MiniMax/speech-2.8-hd"],["MiniMax/speech-2.8-turbo","MiniMax/speech-2.8-turbo"]],"voices":{"MiniMax/speech-02-hd":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"MiniMax/speech-02-turbo":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"MiniMax/speech-2.8-hd":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]],"MiniMax/speech-2.8-turbo":[["male-qn-qingse","青涩青年音色"],["male-qn-jingying","精英青年音色"],["male-qn-badao","霸道青年音色"],["male-qn-daxuesheng","青年大学生音色"],["female-shaonv","少女音色"],["female-yujie","御姐音色"],["female-chengshu","成熟女性音色"],["female-tianmei","甜美女性音色"],["male-qn-qingse-jingpin","青涩青年音色-beta"],["male-qn-jingying-jingpin","精英青年音色-beta"],["male-qn-badao-jingpin","霸道青年音色-beta"],["male-qn-daxuesheng-jingpin","青年大学生音色-beta"],["female-shaonv-jingpin","少女音色-beta"],["female-yujie-jingpin","御姐音色-beta"],["female-chengshu-jingpin","成熟女性音色-beta"],["female-tianmei-jingpin","甜美女性音色-beta"],["clever_boy","聪明男童"],["cute_boy","可爱男童"],["lovely_girl","萌萌女童"],["cartoon_pig","卡通猪小琪"],["bingjiao_didi","病娇弟弟"],["junlang_nanyou","俊朗男友"],["chunzhen_xuedi","纯真学弟"],["lengdan_xiongzhang","冷淡学长"],["badao_shaoye","霸道少爷"],["tianxin_xiaoling","甜心小玲"],["qiaopi_mengmei","俏皮萌妹"],["wumei_yujie","妩媚御姐"],["diadia_xuemei","嗲嗲学妹"],["danya_xuejie","淡雅学姐"],["Chinese (Mandarin)_Reliable_Executive","沉稳高管"],["Chinese (Mandarin)_News_Anchor","新闻女声"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Chinese (Mandarin)_Unrestrained_Young_Man","不羁青年"],["Arrogant_Miss","嚣张小姐"],["Robot_Armor","机械战甲"],["Chinese (Mandarin)_Kind-hearted_Antie","热心大婶"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Humorous_Elder","搞笑大爷"],["Chinese (Mandarin)_Gentleman","温润男声"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Male_Announcer","播报男声"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese (Mandarin)_Southern_Young_Man","南方小哥"],["Chinese (Mandarin)_Wise_Women","阅历姐姐"],["Chinese (Mandarin)_Gentle_Youth","温润青年"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Kind-hearted_Elder","花甲奶奶"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Radio_Host","电台男主播"],["Chinese (Mandarin)_Lyrical_Voice","抒情男声"],["Chinese (Mandarin)_Straightforward_Boy","率真弟弟"],["Chinese (Mandarin)_Sincere_Adult","真诚青年"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Stubborn_Friend","嘴硬竹马"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Pure-hearted_Boy","清澈邻家弟弟"],["Chinese (Mandarin)_Soft_Girl","柔和少女"],["Cantonese_ProfessionalHost（F)","专业女主持"],["Cantonese_GentleLady","温柔女声"],["Cantonese_ProfessionalHost（M)","专业男主持"],["Cantonese_PlayfulMan","活泼男声"],["Cantonese_CuteGirl","可爱女孩"],["Cantonese_KindWoman","善良女声"],["Santa_Claus","Santa Claus"],["Grinch","Grinch"],["Rudolph","Rudolph"],["Arnold","Arnold"],["Charming_Santa","Charming Santa"],["Charming_Lady","Charming Lady"],["Sweet_Girl","Sweet Girl"],["Cute_Elf","Cute Elf"],["Attractive_Girl","Attractive Girl"],["Serene_Woman","Serene Woman"],["English_Trustworthy_Man","Trustworthy Man"],["English_Graceful_Lady","Graceful Lady"],["English_Aussie_Bloke","Aussie Bloke"],["English_Whispering_girl","Whispering girl"],["English_Diligent_Man","Diligent Man"],["English_Gentle-voiced_man","Gentle-voiced man"],["Japanese_IntellectualSenior","Intellectual Senior"],["Japanese_DecisivePrincess","Decisive Princess"],["Japanese_LoyalKnight","Loyal Knight"],["Japanese_DominantMan","Dominant Man"],["Japanese_SeriousCommander","Serious Commander"],["Japanese_ColdQueen","Cold Queen"],["Japanese_DependableWoman","Dependable Woman"],["Japanese_GentleButler","Gentle Butler"],["Japanese_KindLady","Kind Lady"],["Japanese_CalmLady","Calm Lady"],["Japanese_OptimisticYouth","Optimistic Youth"],["Japanese_GenerousIzakayaOwner","Generous Izakaya Owner"],["Japanese_SportyStudent","Sporty Student"],["Japanese_InnocentBoy","Innocent Boy"],["Japanese_GracefulMaiden","Graceful Maiden"],["Korean_SweetGirl","Sweet Girl"],["Korean_CheerfulBoyfriend","Cheerful Boyfriend"],["Korean_EnchantingSister","Enchanting Sister"],["Korean_ShyGirl","Shy Girl"],["Korean_ReliableSister","Reliable Sister"],["Korean_StrictBoss","Strict Boss"],["Korean_SassyGirl","Sassy Girl"],["Korean_ChildhoodFriendGirl","Childhood Friend Girl"],["Korean_PlayboyCharmer","Playboy Charmer"],["Korean_ElegantPrincess","Elegant Princess"],["Korean_BraveFemaleWarrior","Brave Female Warrior"],["Korean_BraveYouth","Brave Youth"],["Korean_CalmLady","Calm Lady"],["Korean_EnthusiasticTeen","Enthusiastic Teen"],["Korean_SoothingLady","Soothing Lady"],["Korean_IntellectualSenior","Intellectual Senior"],["Korean_LonelyWarrior","Lonely Warrior"],["Korean_MatureLady","Mature Lady"],["Korean_InnocentBoy","Innocent Boy"],["Korean_CharmingSister","Charming Sister"],["Korean_AthleticStudent","Athletic Student"],["Korean_BraveAdventurer","Brave Adventurer"],["Korean_CalmGentleman","Calm Gentleman"],["Korean_WiseElf","Wise Elf"],["Korean_CheerfulCoolJunior","Cheerful Cool Junior"],["Korean_DecisiveQueen","Decisive Queen"],["Korean_ColdYoungMan","Cold Young Man"],["Korean_MysteriousGirl","Mysterious Girl"],["Korean_QuirkyGirl","Quirky Girl"],["Korean_ConsiderateSenior","Considerate Senior"],["Korean_CheerfulLittleSister","Cheerful Little Sister"],["Korean_DominantMan","Dominant Man"],["Korean_AirheadedGirl","Airheaded Girl"],["Korean_ReliableYouth","Reliable Youth"],["Korean_FriendlyBigSister","Friendly Big Sister"],["Korean_GentleBoss","Gentle Boss"],["Korean_ColdGirl","Cold Girl"],["Korean_HaughtyLady","Haughty Lady"],["Korean_CharmingElderSister","Charming Elder Sister"],["Korean_IntellectualMan","Intellectual Man"],["Korean_CaringWoman","Caring Woman"],["Korean_WiseTeacher","Wise Teacher"],["Korean_ConfidentBoss","Confident Boss"],["Korean_AthleticGirl","Athletic Girl"],["Korean_PossessiveMan","Possessive Man"],["Korean_GentleWoman","Gentle Woman"],["Korean_CockyGuy","Cocky Guy"],["Korean_ThoughtfulWoman","Thoughtful Woman"],["Korean_OptimisticYouth","Optimistic Youth"],["Spanish_SereneWoman","Serene Woman"],["Spanish_MaturePartner","Mature Partner"],["Spanish_CaptivatingStoryteller","Captivating Storyteller"],["Spanish_Narrator","Narrator"],["Spanish_WiseScholar","Wise Scholar"],["Spanish_Kind-heartedGirl","Kind-hearted Girl"],["Spanish_DeterminedManager","Determined Manager"],["Spanish_BossyLeader","Bossy Leader"],["Spanish_ReservedYoungMan","Reserved Young Man"],["Spanish_ConfidentWoman","Confident Woman"],["Spanish_ThoughtfulMan","Thoughtful Man"],["Spanish_Strong-WilledBoy","Strong-willed Boy"],["Spanish_SophisticatedLady","Sophisticated Lady"],["Spanish_RationalMan","Rational Man"],["Spanish_AnimeCharacter","Anime Character"],["Spanish_Deep-tonedMan","Deep-toned Man"],["Spanish_Fussyhostess","Fussy hostess"],["Spanish_SincereTeen","Sincere Teen"],["Spanish_FrankLady","Frank Lady"],["Spanish_Comedian","Comedian"],["Spanish_Debator","Debator"],["Spanish_ToughBoss","Tough Boss"],["Spanish_Wiselady","Wise Lady"],["Spanish_Steadymentor","Steady Mentor"],["Spanish_Jovialman","Jovial Man"],["Spanish_SantaClaus","Santa Claus"],["Spanish_Rudolph","Rudolph"],["Spanish_Intonategirl","Intonate Girl"],["Spanish_Arnold","Arnold"],["Spanish_Ghost","Ghost"],["Spanish_HumorousElder","Humorous Elder"],["Spanish_EnergeticBoy","Energetic Boy"],["Spanish_WhimsicalGirl","Whimsical Girl"],["Spanish_StrictBoss","Strict Boss"],["Spanish_ReliableMan","Reliable Man"],["Spanish_SereneElder","Serene Elder"],["Spanish_AngryMan","Angry Man"],["Spanish_AssertiveQueen","Assertive Queen"],["Spanish_CaringGirlfriend","Caring Girlfriend"],["Spanish_PowerfulSoldier","Powerful Soldier"],["Spanish_PassionateWarrior","Passionate Warrior"],["Spanish_ChattyGirl","Chatty Girl"],["Spanish_RomanticHusband","Romantic Husband"],["Spanish_CompellingGirl","Compelling Girl"],["Spanish_PowerfulVeteran","Powerful Veteran"],["Spanish_SensibleManager","Sensible Manager"],["Spanish_ThoughtfulLady","Thoughtful Lady"],["Portuguese_SentimentalLady","Sentimental Lady"],["Portuguese_BossyLeader","Bossy Leader"],["Portuguese_Wiselady","Wise lady"],["Portuguese_Strong-WilledBoy","Strong-willed Boy"],["Portuguese_Deep-VoicedGentleman","Deep-voiced Gentleman"],["Portuguese_UpsetGirl","Upset Girl"],["Portuguese_PassionateWarrior","Passionate Warrior"],["Portuguese_AnimeCharacter","Anime Character"],["Portuguese_ConfidentWoman","Confident Woman"],["Portuguese_AngryMan","Angry Man"],["Portuguese_CaptivatingStoryteller","Captivating Storyteller"],["Portuguese_Godfather","Godfather"],["Portuguese_ReservedYoungMan","Reserved Young Man"],["Portuguese_SmartYoungGirl","Smart Young Girl"],["Portuguese_Kind-heartedGirl","Kind-hearted Girl"],["Portuguese_Pompouslady","Pompous lady"],["Portuguese_Grinch","Grinch"],["Portuguese_Debator","Debator"],["Portuguese_SweetGirl","Sweet Girl"],["Portuguese_AttractiveGirl","Attractive Girl"],["Portuguese_ThoughtfulMan","Thoughtful Man"],["Portuguese_PlayfulGirl","Playful Girl"],["Portuguese_GorgeousLady","Gorgeous Lady"],["Portuguese_LovelyLady","Lovely Lady"],["Portuguese_SereneWoman","Serene Woman"],["Portuguese_SadTeen","Sad Teen"],["Portuguese_MaturePartner","Mature Partner"],["Portuguese_Comedian","Comedian"],["Portuguese_NaughtySchoolgirl","Naughty Schoolgirl"],["Portuguese_Narrator","Narrator"],["Portuguese_ToughBoss","Tough Boss"],["Portuguese_Fussyhostess","Fussy hostess"],["Portuguese_Dramatist","Dramatist"],["Portuguese_Steadymentor","Steady Mentor"],["Portuguese_Jovialman","Jovial Man"],["Portuguese_CharmingQueen","Charming Queen"],["Portuguese_SantaClaus","Santa Claus"],["Portuguese_Rudolph","Rudolph"],["Portuguese_Arnold","Arnold"],["Portuguese_CharmingSanta","Charming Santa"],["Portuguese_CharmingLady","Charming Lady"],["Portuguese_Ghost","Ghost"],["Portuguese_HumorousElder","Humorous Elder"],["Portuguese_CalmLeader","Calm Leader"],["Portuguese_GentleTeacher","Gentle Teacher"],["Portuguese_EnergeticBoy","Energetic Boy"],["Portuguese_ReliableMan","Reliable Man"],["Portuguese_SereneElder","Serene Elder"],["Portuguese_GrimReaper","Grim Reaper"],["Portuguese_AssertiveQueen","Assertive Queen"],["Portuguese_WhimsicalGirl","Whimsical Girl"],["Portuguese_StressedLady","Stressed Lady"],["Portuguese_FriendlyNeighbor","Friendly Neighbor"],["Portuguese_CaringGirlfriend","Caring Girlfriend"],["Portuguese_PowerfulSoldier","Powerful Soldier"],["Portuguese_FascinatingBoy","Fascinating Boy"],["Portuguese_RomanticHusband","Romantic Husband"],["Portuguese_StrictBoss","Strict Boss"],["Portuguese_InspiringLady","Inspiring Lady"],["Portuguese_PlayfulSpirit","Playful Spirit"],["Portuguese_ElegantGirl","Elegant Girl"],["Portuguese_CompellingGirl","Compelling Girl"],["Portuguese_PowerfulVeteran","Powerful Veteran"],["Portuguese_SensibleManager","Sensible Manager"],["Portuguese_ThoughtfulLady","Thoughtful Lady"],["Portuguese_TheatricalActor","Theatrical Actor"],["Portuguese_FragileBoy","Fragile Boy"],["Portuguese_ChattyGirl","Chatty Girl"],["Portuguese_Conscientiousinstructor","Conscientious Instructor"],["Portuguese_RationalMan","Rational Man"],["Portuguese_WiseScholar","Wise Scholar"],["Portuguese_FrankLady","Frank Lady"],["Portuguese_DeterminedManager","Determined Manager"],["French_Male_Speech_New","Level-Headed Man"],["French_Female_News Anchor","Patient Female Presenter"],["French_CasualMan","Casual Man"],["French_MovieLeadFemale","Movie Lead Female"],["French_FemaleAnchor","Female Anchor"],["French_MaleNarrator","Male Narrator"],["Indonesian_SweetGirl","Sweet Girl"],["Indonesian_ReservedYoungMan","Reserved Young Man"],["Indonesian_CharmingGirl","Charming Girl"],["Indonesian_CalmWoman","Calm Woman"],["Indonesian_ConfidentWoman","Confident Woman"],["Indonesian_CaringMan","Caring Man"],["Indonesian_BossyLeader","Bossy Leader"],["Indonesian_DeterminedBoy","Determined Boy"],["Indonesian_GentleGirl","Gentle Girl"],["German_FriendlyMan","Friendly Man"],["German_SweetLady","Sweet Lady"],["German_PlayfulMan","Playful Man"],["Russian_HandsomeChildhoodFriend","Handsome Childhood Friend"],["Russian_BrightHeroine","Bright Queen"],["Russian_AmbitiousWoman","Ambitious Woman"],["Russian_ReliableMan","Reliable Man"],["Russian_CrazyQueen","Crazy Girl"],["Russian_PessimisticGirl","Pessimistic Girl"],["Russian_AttractiveGuy","Attractive Guy"],["Russian_Bad-temperedBoy","Bad-tempered Boy"],["Italian_BraveHeroine","Brave Heroine"],["Italian_Narrator","Narrator"],["Italian_WanderingSorcerer","Wandering Sorcerer"],["Italian_DiligentLeader","Diligent Leader"],["Arabic_CalmWoman","Calm Woman"],["Arabic_FriendlyGuy","Friendly Guy"],["Turkish_CalmWoman","Calm Woman"],["Turkish_Trustworthyman","Trustworthy man"],["Ukrainian_CalmWoman","Calm Woman"],["Ukrainian_WiseScholar","Wise Scholar"],["Dutch_kindhearted_girl","Kind-hearted girl"],["Dutch_bossy_leader","Bossy leader"],["Vietnamese_kindhearted_girl","Kind-hearted girl"],["Thai_male_1_sample8","Serene Man"],["Thai_male_2_sample2","Friendly Man"],["Thai_female_1_sample1","Confident Woman"],["Thai_female_2_sample2","Energetic Woman"],["Polish_male_1_sample4","Male Narrator"],["Polish_male_2_sample3","Male Anchor"],["Polish_female_1_sample1","Calm Woman"],["Polish_female_2_sample3","Casual Woman"],["Romanian_male_1_sample2","Reliable Man"],["Romanian_male_2_sample1","Energetic Youth"],["Romanian_female_1_sample4","Optimistic Youth"],["Romanian_female_2_sample1","Gentle Woman"],["greek_male_1a_v1","Thoughtful Mentor"],["Greek_female_1_sample1","Gentle Lady"],["Greek_female_2_sample3","Girl Next Door"],["czech_male_1_v1","Assured Presenter"],["czech_female_5_v7","Steadfast Narrator"],["czech_female_2_v2","Elegant Lady"],["finnish_male_3_v1","Upbeat Man"],["finnish_male_1_v2","Friendly Boy"],["finnish_female_4_v1","Assetive Woman"],["hindi_male_1_v2","Trustworthy Advisor"],["hindi_female_2_v1","Tranquil Woman"],["hindi_female_1_v2","News Anchor"]]}},"siliconflow":{"models":[["FunAudioLLM/CosyVoice2-0.5B","FunAudioLLM/CosyVoice2-0.5B"],["fnlp/MOSS-TTSD-v0.5","fnlp/MOSS-TTSD-v0.5"]],"voices":{"FunAudioLLM/CosyVoice2-0.5B":[["FunAudioLLM/CosyVoice2-0.5B:alex","alex"],["FunAudioLLM/CosyVoice2-0.5B:benjamin","benjamin"],["FunAudioLLM/CosyVoice2-0.5B:charles","charles"],["FunAudioLLM/CosyVoice2-0.5B:david","david"],["FunAudioLLM/CosyVoice2-0.5B:anna","anna"],["FunAudioLLM/CosyVoice2-0.5B:bella","bella"],["FunAudioLLM/CosyVoice2-0.5B:claire","claire"],["FunAudioLLM/CosyVoice2-0.5B:diana","diana"],["ref-sample-1","音色素材 1"],["ref-sample-2","音色素材 2"],["ref-sample-3","音色素材 3"],["ref-sample-4","音色素材 4"],["ref-sample-5","音色素材 5"],["ref-sample-6","音色素材 6"],["ref-sample-7","音色素材 7"],["ref-hinata-shaonv","日向雏田·少女（中文）"]],"fnlp/MOSS-TTSD-v0.5":[["fnlp/MOSS-TTSD-v0.5:alex","Alex（官方接口示例）"]]}},"volcengine":{"models":[["seed-tts-2.0","seed-tts-2.0"],["seed-tts-2.0-standard","seed-tts-2.0-standard"],["seed-tts-2.0-expressive","seed-tts-2.0-expressive"]],"voices":{"seed-tts-2.0":[["zh_female_vv_uranus_bigtts","Vivi 2.0"],["zh_female_xiaohe_uranus_bigtts","小何 2.0"],["zh_male_m191_uranus_bigtts","云舟 2.0"],["zh_male_taocheng_uranus_bigtts","小天 2.0"],["zh_male_liufei_uranus_bigtts","刘飞 2.0"],["zh_female_sophie_uranus_bigtts","魅力苏菲 2.0"],["zh_female_qingxinnvsheng_uranus_bigtts","清新女声 2.0"],["zh_female_cancan_uranus_bigtts","知性灿灿 2.0"],["zh_female_sajiaoxuemei_uranus_bigtts","撒娇学妹 2.0"],["zh_female_tianmeixiaoyuan_uranus_bigtts","甜美小源 2.0"],["zh_female_tianmeitaozi_uranus_bigtts","甜美桃子 2.0"],["zh_female_shuangkuaisisi_uranus_bigtts","爽快思思 2.0"],["zh_female_peiqi_uranus_bigtts","佩奇猪 2.0"],["zh_female_linjianvhai_uranus_bigtts","邻家女孩 2.0"],["zh_male_shaonianzixin_uranus_bigtts","少年梓辛 2.0"],["zh_male_sunwukong_uranus_bigtts","猴哥 2.0"],["zh_female_yingyujiaoxue_uranus_bigtts","Tina老师 2.0"],["zh_female_kefunvsheng_uranus_bigtts","暖阳女声 2.0"],["zh_female_xiaoxue_uranus_bigtts","儿童绘本 2.0"],["zh_male_dayi_uranus_bigtts","大壹 2.0"],["zh_female_mizai_uranus_bigtts","黑猫侦探社咪仔 2.0"],["zh_female_jitangnv_uranus_bigtts","鸡汤女 2.0"],["zh_female_meilinvyou_uranus_bigtts","魅力女友 2.0"],["zh_female_liuchangnv_uranus_bigtts","流畅女声 2.0"],["zh_male_ruyayichen_uranus_bigtts","儒雅逸辰 2.0"],["en_male_tim_uranus_bigtts","Tim"],["en_female_dacey_uranus_bigtts","Dacey"],["en_female_stokie_uranus_bigtts","Stokie"],["zh_female_wenroumama_uranus_bigtts","温柔妈妈 2.0"],["zh_male_jieshuoxiaoming_uranus_bigtts","解说小明 2.0"],["zh_female_tvbnv_uranus_bigtts","TVB女声 2.0"],["zh_male_yizhipiannan_uranus_bigtts","译制片男 2.0"],["zh_female_qiaopinv_uranus_bigtts","俏皮女声 2.0"],["zh_female_zhishuaiyingzi_uranus_bigtts","直率英子 2.0"],["zh_male_linjiananhai_uranus_bigtts","邻家男孩 2.0"],["zh_male_silang_uranus_bigtts","四郎 2.0"],["zh_male_ruyaqingnian_uranus_bigtts","儒雅青年 2.0"],["zh_male_qingcang_uranus_bigtts","擎苍 2.0"],["zh_male_xionger_uranus_bigtts","熊二 2.0"],["zh_female_yingtaowanzi_uranus_bigtts","樱桃丸子 2.0"],["zh_male_wennuanahu_uranus_bigtts","温暖阿虎 2.0"],["zh_male_naiqimengwa_uranus_bigtts","奶气萌娃 2.0"],["zh_female_popo_uranus_bigtts","婆婆 2.0"],["zh_female_gaolengyujie_uranus_bigtts","高冷御姐 2.0"],["zh_male_aojiaobazong_uranus_bigtts","傲娇霸总 2.0"],["zh_male_lanyinmianbao_uranus_bigtts","懒音绵宝 2.0"],["zh_male_fanjuanqingnian_uranus_bigtts","反卷青年 2.0"],["zh_female_wenroushunv_uranus_bigtts","温柔淑女 2.0"],["zh_female_gufengshaoyu_uranus_bigtts","古风少御 2.0"],["zh_male_huolixiaoge_uranus_bigtts","活力小哥 2.0"],["zh_male_baqiqingshu_uranus_bigtts","霸气青叔 2.0"],["zh_male_xuanyijieshuo_uranus_bigtts","悬疑解说 2.0"],["zh_female_mengyatou_uranus_bigtts","萌丫头 2.0"],["zh_female_tiexinnvsheng_uranus_bigtts","贴心女声 2.0"],["zh_female_jitangmei_uranus_bigtts","鸡汤妹妹 2.0"],["zh_male_cixingjieshuonan_uranus_bigtts","磁性解说男声 2.0"],["zh_male_liangsangmengzai_uranus_bigtts","亮嗓萌仔 2.0"],["zh_female_kailangjiejie_uranus_bigtts","开朗姐姐 2.0"],["zh_male_gaolengchenwen_uranus_bigtts","高冷沉稳 2.0"],["zh_male_shenyeboke_uranus_bigtts","深夜播客 2.0"],["zh_male_lubanqihao_uranus_bigtts","鲁班七号 2.0"],["zh_female_jiaochuannv_uranus_bigtts","娇喘女声 2.0"],["zh_female_linxiao_uranus_bigtts","林潇 2.0"],["zh_female_lingling_uranus_bigtts","玲玲姐姐 2.0"],["zh_female_chunribu_uranus_bigtts","春日部姐姐 2.0"],["zh_male_tangseng_uranus_bigtts","唐僧 2.0"],["zh_male_zhuangzhou_uranus_bigtts","庄周 2.0"],["zh_male_kailangdidi_uranus_bigtts","开朗弟弟 2.0"],["zh_male_zhubajie_uranus_bigtts","猪八戒 2.0"],["zh_female_ganmaodianyin_uranus_bigtts","感冒电音姐姐 2.0"],["zh_female_chanmeinv_uranus_bigtts","谄媚女声 2.0"],["zh_female_nvleishen_uranus_bigtts","女雷神 2.0"],["zh_female_qinqienv_uranus_bigtts","亲切女声 2.0"],["zh_male_kuailexiaodong_uranus_bigtts","快乐小东 2.0"],["zh_male_kailangxuezhang_uranus_bigtts","开朗学长 2.0"],["zh_male_youyoujunzi_uranus_bigtts","悠悠君子 2.0"],["zh_female_wenjingmaomao_uranus_bigtts","文静毛毛 2.0"],["zh_female_zhixingnv_uranus_bigtts","知性女声 2.0"],["zh_male_qingshuangnanda_uranus_bigtts","清爽男大 2.0"],["zh_male_yuanboxiaoshu_uranus_bigtts","渊博小叔 2.0"],["zh_male_yangguangqingnian_uranus_bigtts","阳光青年 2.0"],["zh_female_qingchezizi_uranus_bigtts","清澈梓梓 2.0"],["zh_female_tianmeiyueyue_uranus_bigtts","甜美悦悦 2.0"],["zh_female_xinlingjitang_uranus_bigtts","心灵鸡汤 2.0"],["zh_male_wenrouxiaoge_uranus_bigtts","温柔小哥 2.0"],["zh_female_roumeinvyou_uranus_bigtts","柔美女友 2.0"],["zh_male_dongfanghaoran_uranus_bigtts","东方浩然 2.0"],["zh_female_wenrouxiaoya_uranus_bigtts","温柔小雅 2.0"],["zh_male_tiancaitongsheng_uranus_bigtts","天才童声 2.0"],["zh_female_wuzetian_uranus_bigtts","武则天 2.0"],["zh_female_gujie_uranus_bigtts","顾姐 2.0"],["zh_male_guanggaojieshuo_uranus_bigtts","广告解说 2.0"],["zh_female_shaoergushi_uranus_bigtts","少儿故事 2.0"],["ICL_uranus_en_female_charlie_tob","Charlie 2.0"],["ICL_uranus_en_male_ethan_tob","Ethan 2.0"],["ICL_uranus_en_male_alastor_tob","Alastor 2.0"],["ICL_uranus_en_male_chucky_tob","Chucky 2.0"],["ICL_uranus_en_male_noah_tob","Noah 2.0"],["ICL_uranus_en_male_jigsaw_tob","Jigsaw 2.0"],["ICL_uranus_en_male_clown_man_tob","Clown Man 2.0"],["ICL_uranus_en_male_cartoon_chef_tob","Cartoon Chef 2.0"],["ICL_uranus_en_male_frosty_man_tob","Frosty Man 2.0"],["ICL_uranus_en_male_the_grinch_tob","The Grinch 2.0"],["ICL_uranus_en_male_kevin_mccallister_tob","Kevin McCallister 2.0"],["ICL_uranus_en_male_michael_tob","Michael 2.0"],["ICL_uranus_en_male_big_boogie_tob","Big Boogie 2.0"],["ICL_uranus_en_male_xavier_tob","Xavier 2.0"],["ICL_uranus_en_male_zayne_tob","Zayne 2.0"],["ICL_uranus_zh_female_kefuwanjun_tob","客服婉君 2.0"],["ICL_uranus_zh_female_yingxiaokefu_v2_tob","营销小楠 2.0"],["ICL_uranus_zh_female_aojiaonvyou_tob","傲娇女友 2.0"],["ICL_uranus_zh_female_aomanjiaosheng_tob","傲慢娇声 2.0"],["ICL_uranus_zh_female_xiemeinvwang_tob","邪魅女王 2.0"],["ICL_uranus_zh_female_bingjiaojiejie_tob","病娇姐姐 2.0"],["ICL_uranus_zh_female_bingjiaomengmei_tob","病娇萌妹 2.0"],["ICL_uranus_zh_female_bingruoshaonv_tob","病弱少女 2.0"],["ICL_uranus_zh_female_chengshuwenrou_tob","成熟温柔 2.0"],["ICL_uranus_zh_female_chengshujiejie_tob","成熟姐姐 2.0"],["ICL_uranus_zh_female_chunzhenshaonv_tob","纯真少女 2.0"],["ICL_uranus_zh_female_chunchenvsheng_tob","纯澈女生 2.0"],["ICL_uranus_zh_female_wumeikeren_tob","妩媚可人 2.0"],["ICL_uranus_zh_female_guaiqiaokeer_tob","乖巧可儿 2.0"],["ICL_uranus_zh_female_heainainai_tob","和蔼奶奶 2.0"],["ICL_uranus_zh_female_huopodiaoman_tob","活泼刁蛮 2.0"],["ICL_uranus_zh_female_huoponvhai_tob","活泼女孩 2.0"],["ICL_uranus_zh_female_jiaohannvwang_tob","娇憨女王 2.0"],["ICL_uranus_zh_female_jiaoruoluoli_tob","娇弱萝莉 2.0"],["ICL_uranus_zh_female_jiaxiaozi_tob","假小子 2.0"],["ICL_uranus_zh_female_jinglingxiangdao_tob","精灵向导 2.0"],["ICL_uranus_zh_female_kailangtingting_tob","开朗婷婷 2.0"],["ICL_uranus_zh_female_kefunvshengwenhecuishou_tob","外呼凌凌 2.0"],["ICL_uranus_zh_female_kaixinxiaohong_tob","开心小鸿 2.0"],["ICL_uranus_zh_female_keainvsheng_tob","可爱女生 2.0"],["ICL_uranus_zh_female_lingdongxinxin_tob","灵动欣欣 2.0"],["ICL_uranus_zh_female_linjuayi_tob","邻居阿姨 2.0"],["ICL_uranus_zh_female_tianmeijiaoqiao_tob","甜美娇俏 2.0"],["ICL_uranus_zh_female_qinglenggaoya_tob","清冷高雅 2.0"],["ICL_uranus_zh_female_lixingyuanzi_tob","理性圆子 2.0"],["ICL_uranus_zh_female_xingganmeihuo_tob","性感魅惑 2.0"],["ICL_uranus_zh_female_nuanxinqianqian_tob","暖心茜茜 2.0"],["ICL_uranus_zh_female_nuanxinxuejie_tob","暖心学姐 2.0"],["ICL_uranus_zh_female_qingtianmeimei_tob","清甜莓莓 2.0"],["ICL_uranus_zh_female_qingtiantaotao_tob","清甜桃桃 2.0"],["ICL_uranus_zh_female_qingxixiaoxue_tob","清晰小雪 2.0"],["ICL_uranus_zh_female_qingxinshaonv_tob","倾心少女 2.0"],["ICL_uranus_zh_female_rouguhunshi_tob","柔骨魂师 2.0"],["ICL_uranus_zh_female_ruanmengtangtang_tob","软萌糖糖 2.0"],["ICL_uranus_zh_female_ruanmengtuanzi_tob","软萌团子 2.0"],["ICL_uranus_zh_female_tianmeihuopo_tob","甜美活泼 2.0"],["ICL_uranus_zh_female_tianmeixiaoju_tob","甜美小橘 2.0"],["ICL_uranus_zh_female_tianmeixiaoyu_tob","甜美小雨 2.0"],["ICL_uranus_zh_female_tiaopigongzhu_tob","调皮公主 2.0"],["ICL_uranus_zh_female_tiexinnvyou_tob","贴心女友 2.0"],["ICL_uranus_zh_female_wenrounvshen_tob","温柔女神 2.0"],["ICL_uranus_zh_female_wenrouwenya_tob","温柔文雅 2.0"],["ICL_uranus_zh_female_zhixinjiejie_tob","知心姐姐 2.0"],["ICL_uranus_zh_female_wumeiyujie_tob","妩媚御姐 2.0"],["ICL_uranus_zh_female_yuanqitianmei_tob","元气甜妹 2.0"],["ICL_uranus_zh_female_xiemeiyujie_tob","邪魅御姐 2.0"],["ICL_uranus_zh_female_xingganyujie_tob","性感御姐 2.0"],["ICL_uranus_zh_female_xiuliqianqian_tob","秀丽倩倩 2.0"],["ICL_uranus_zh_female_tiexinguimi_tob","贴心闺蜜 2.0"],["ICL_uranus_zh_female_tiexinmeimei_tob","贴心妹妹 2.0"],["ICL_uranus_zh_female_wenroubaiyueguang_tob","温柔白月光 2.0"],["ICL_uranus_zh_female_chuliannvyou_tob","初恋女友 2.0"],["ICL_uranus_zh_female_zhixingwenwan_tob","知性温婉 2.0"],["ICL_uranus_zh_male_aoqilingren_tob","傲气凌人 2.0"],["ICL_uranus_zh_male_anrenqinzhu_tob","黯刃秦主 2.0"],["ICL_uranus_zh_male_aojiaogongzi_tob","傲娇公子 2.0"],["ICL_uranus_zh_male_aojiaojingying_tob","傲娇精英 2.0"],["ICL_uranus_zh_male_aomanqingnian_tob","傲慢青年 2.0"],["ICL_uranus_zh_male_aomanshaoye_tob","傲慢少爷 2.0"],["ICL_uranus_zh_male_zhenbiandiyu_tob","枕边低语 2.0"],["ICL_uranus_zh_male_badaoshaoye_tob","霸道少爷 2.0"],["ICL_uranus_zh_male_badaozongcai_tob","霸道总裁 2.0"],["ICL_uranus_zh_male_bingjiaobailian_tob","病娇白莲 2.0"],["ICL_uranus_zh_male_bingjiaodidi_tob","病娇弟弟 2.0"],["ICL_uranus_zh_male_bingjiaogege_tob","病娇哥哥 2.0"],["ICL_uranus_zh_male_bingjiaonanyou_tob","病娇男友 2.0"],["ICL_uranus_zh_male_bingjiaoshaonian_tob","病娇少年 2.0"],["ICL_uranus_zh_male_bingruogongzi_tob","病弱公子 2.0"],["ICL_uranus_zh_male_bingruoshaonian_tob","病弱少年 2.0"],["ICL_uranus_zh_male_bujiqingnian_tob","不羁青年 2.0"],["ICL_uranus_zh_male_chunhoudiyin_tob","醇厚低音 2.0"],["ICL_uranus_zh_male_paoxiaoxiaoge_tob","咆哮小哥 2.0"],["ICL_uranus_zh_male_yangyang_tob","炀炀 2.0"],["ICL_uranus_zh_male_chanruoshaoye_tob","孱弱少爷 2.0"],["ICL_uranus_zh_male_chengshuzongcai_tob","成熟总裁 2.0"],["ICL_uranus_zh_male_chenwenmingzai_tob","沉稳明仔 2.0"],["ICL_uranus_zh_male_qingyisugan_tob","清逸苏感 2.0"],["ICL_uranus_zh_male_chunzhenxuedi_tob","纯真学弟 2.0"],["ICL_uranus_zh_male_cixingnansang_tob","磁性男嗓 2.0"],["ICL_uranus_zh_male_cujingnansheng_tob","醋精男生 2.0"],["ICL_uranus_zh_male_cujingnanyou_tob","醋精男友 2.0"],["ICL_uranus_zh_male_diyinchenyu_tob","低音沉郁 2.0"],["ICL_uranus_zh_male_fengfashaonian_tob","风发少年 2.0"],["ICL_uranus_zh_male_ruyagongzi_tob","儒雅公子 2.0"],["ICL_uranus_zh_male_fuheigongzi_tob","腹黑公子 2.0"],["ICL_uranus_zh_male_ganjingshaonian_tob","干净少年 2.0"],["ICL_uranus_zh_male_gaolengzongcai_tob","高冷总裁 2.0"],["ICL_uranus_zh_male_guaogongzi_tob","孤傲公子 2.0"],["ICL_uranus_zh_male_gugaogongzi_tob","孤高公子 2.0"],["ICL_uranus_zh_male_guiyishenmi_tob","诡异神秘 2.0"],["ICL_uranus_zh_male_guzhibingjiao_tob","固执病娇 2.0"],["ICL_uranus_zh_male_hanhoudunshi_tob","憨厚敦实 2.0"],["ICL_uranus_zh_male_huoliqingnian_tob","活力青年 2.0"],["ICL_uranus_zh_male_huoponanyou_tob","活泼男友 2.0"],["ICL_uranus_zh_male_huoposhuanglang_tob","活泼爽朗 2.0"],["ICL_uranus_zh_male_huzishushu_tob","胡子叔叔 2.0"],["ICL_uranus_zh_male_jijiazhineng_tob","机甲智能 2.0"],["ICL_uranus_zh_male_jingyingqingnian_tob","精英青年 2.0"],["ICL_uranus_zh_male_junyigongzi_tob","俊逸公子 2.0"],["ICL_uranus_zh_male_kailangqingkuai_tob","开朗轻快 2.0"],["ICL_uranus_zh_male_kailangqingnian_tob","开朗青年 2.0"],["ICL_uranus_zh_male_lanyincaohunshi_tob","蓝银草魂师 2.0"],["ICL_uranus_zh_male_lengaozongcai_tob","冷傲总裁 2.0"],["ICL_uranus_zh_male_lengdanshuli_tob","冷淡疏离 2.0"],["ICL_uranus_zh_male_lengjungaozhi_tob","冷峻高智 2.0"],["ICL_uranus_zh_male_lengjunshangsi_tob","冷峻上司 2.0"],["ICL_uranus_zh_male_lengkugege_tob","冷酷哥哥 2.0"],["ICL_uranus_zh_male_lenglianxiongzhang_tob","冷脸兄长 2.0"],["ICL_uranus_zh_male_lenglianxueba_tob","冷脸学霸 2.0"],["ICL_uranus_zh_male_lengmonanyou_tob","冷漠男友 2.0"],["ICL_uranus_zh_male_lengmoxiongzhang_tob","冷漠兄长 2.0"],["ICL_uranus_zh_male_lingyunqingnian_tob","凌云青年 2.0"],["ICL_uranus_zh_male_qinglengjingui_tob","清冷矜贵 2.0"],["ICL_uranus_zh_male_lvchaxiaoge_tob","绿茶小哥 2.0"],["ICL_uranus_zh_male_mengdongqingnian_tob","懵懂青年 2.0"],["ICL_uranus_zh_male_menyoupingxiaoge_tob","闷油瓶小哥 2.0"],["ICL_uranus_zh_male_xiaozhangxiaoge_tob","嚣张小哥 2.0"],["ICL_uranus_zh_male_nianrennanyou_tob","粘人男友 2.0"],["ICL_uranus_zh_male_neiliancaijun_tob","内敛才俊 2.0"],["ICL_uranus_zh_male_nuanxintitie_tob","暖心体贴 2.0"],["ICL_uranus_zh_male_pianpiangongzi_tob","翩翩公子 2.0"],["ICL_uranus_zh_male_chenwenyouya_tob","沉稳优雅 2.0"],["ICL_uranus_zh_male_qingsexiaosheng_tob","青涩小生 2.0"],["ICL_uranus_zh_male_qingseqingnian_tob","青涩青年 2.0"],["ICL_uranus_zh_male_qingshuangshaonian_tob","清爽少年 2.0"],["ICL_uranus_zh_male_qingxinbobo_tob","清新波波 2.0"],["ICL_uranus_zh_male_qinqieqingnian_tob","亲切青年 2.0"],["ICL_uranus_zh_male_qinqiexiaozhuo_tob","亲切小卓 2.0"],["ICL_uranus_zh_male_qinglangwenrun_tob","清朗温润 2.0"],["ICL_uranus_zh_male_rexueshaonian_tob","热血少年 2.0"],["ICL_uranus_zh_male_ruyacaijun_tob","儒雅才俊 2.0"],["ICL_uranus_zh_male_ruyajunzi_tob","儒雅君子 2.0"],["ICL_uranus_zh_male_ruyazongcai_tob","儒雅总裁 2.0"],["ICL_uranus_zh_male_sajiaonansheng_tob","撒娇男生 2.0"],["ICL_uranus_zh_male_sajiaonanyou_tob","撒娇男友 2.0"],["ICL_uranus_zh_male_sajiaonianren_tob","撒娇粘人 2.0"],["ICL_uranus_zh_male_satuoqingnian_tob","洒脱青年 2.0"],["ICL_uranus_zh_male_shaonianjiangjun_tob","少年将军 2.0"],["ICL_uranus_zh_male_shenchenzongcai_tob","深沉总裁 2.0"],["ICL_uranus_zh_male_jilingxiaohuo_tob","机灵小伙 2.0"],["ICL_uranus_zh_male_shenmifashi_tob","神秘法师 2.0"],["ICL_uranus_zh_male_shuaizhenxiaohuo_tob","率真小伙 2.0"],["ICL_uranus_zh_male_shuanglangxiaoyang_tob","爽朗小阳 2.0"],["ICL_uranus_zh_male_dichenqianquan_tob","低沉缱绻 2.0"],["ICL_uranus_zh_male_siwenqingnian_tob","斯文青年 2.0"],["ICL_uranus_zh_male_tianxinanyou_tob","甜系男友 2.0"],["ICL_uranus_zh_male_tiexinnanyou_tob","贴心男友 2.0"],["ICL_uranus_zh_male_wenrounantongzhuo_tob","温柔男同桌 2.0"],["ICL_uranus_zh_male_wenrounanyou_tob","温柔男友 2.0"],["ICL_uranus_zh_male_wenrouxuezhang_tob","温柔学长 2.0"],["ICL_uranus_zh_male_wenrunxuezhe_tob","温润学者 2.0"],["ICL_uranus_zh_male_wenshunshaonian_tob","温顺少年 2.0"],["ICL_uranus_zh_male_guayanxiaoge_tob","寡言小哥 2.0"],["ICL_uranus_zh_male_xiaohouye_tob","小侯爷 2.0"],["ICL_uranus_zh_male_naiqixiaosheng_tob","奶气小生 2.0"],["ICL_uranus_zh_male_xiaosasuixing_tob","潇洒随性 2.0"],["ICL_uranus_zh_male_wenrouneilian_tob","温柔内敛 2.0"],["ICL_uranus_zh_male_xuebanantongzhuo_tob","学霸男同桌 2.0"],["ICL_uranus_zh_male_xuebatongzhuo_tob","学霸同桌 2.0"],["ICL_uranus_zh_male_yangguangyangyang_tob","阳光洋洋 2.0"],["ICL_uranus_zh_male_wennuanshaonian_tob","温暖少年 2.0"],["ICL_uranus_zh_male_yiqishaonian_tob","意气少年 2.0"],["ICL_uranus_zh_male_younidashu_tob","油腻大叔 2.0"],["ICL_uranus_zh_male_youmodaye_tob","幽默大爷 2.0"],["ICL_uranus_zh_male_youmoshushu_tob","幽默叔叔 2.0"],["ICL_uranus_zh_male_youroubangzhu_tob","优柔帮主 2.0"],["ICL_uranus_zh_male_yourougongzi_tob","优柔公子 2.0"],["ICL_uranus_zh_male_yuanqishaonian_tob","元气少年 2.0"],["ICL_uranus_zh_male_zhangjianjunzi_tob","仗剑君子 2.0"],["ICL_uranus_zh_male_zhangjianxiake_tob","仗剑侠客 2.0"],["ICL_uranus_zh_male_zhengzhiqingnian_tob","正直青年 2.0"],["ICL_uranus_zh_male_zhishuaiqingnian_tob","直率青年 2.0"],["ICL_uranus_zh_male_zhongerqingnian_tob","中二青年 2.0"],["ICL_uranus_zh_male_zifuqingnian_tob","自负青年 2.0"],["ICL_uranus_zh_male_zixinqingnian_tob","自信青年 2.0"],["ICL_uranus_zh_male_tiancaitongzhuo_tob","天才同桌 2.0"],["ICL_uranus_zh_male_qingxinmumu_tob","清新沐沐 2.0"],["ICL_uranus_zh_female_wenwanshanshan_tob","温婉珊珊 2.0"],["ICL_uranus_zh_female_reqingaina_tob","热情艾娜 2.0"],["ICL_uranus_zh_male_shuanglangshaonian_tob","爽朗少年 2.0"],["ICL_uranus_zh_female_qingyingduoduo_tob","轻盈朵朵 2.0"],["id_female_cesna_uranus_bigtts","Cesna"],["id_male_ikbal_uranus_bigtts","Ikbal"],["vi_female_f01507b_uranus_bigtts","Hannah"],["es_male_mariano_uranus_bigtts","Mariano"],["es_female_romina_uranus_bigtts","Romina"],["ms_male_hazeem_uranus_bigtts","Hazeem"],["ms_female_qis_uranus_bigtts","Qis"],["th_male_angpao_uranus_bigtts","Angpao"],["th_female_elle_uranus_bigtts","Elle"],["th_female_cake_uranus_bigtts","Cake"],["th_male_paran_uranus_bigtts","Paran"],["id_female_prisma_uranus_bigtts","Prisma"],["en_male_ryan_uranus_bigtts","Ryan"],["ja_male_yusuke_uranus_bigtts","Yusuke"],["mx_male_migu_uranus_bigtts","Migu"],["it_male_luca_uranus_bigtts","Luca"],["it_male_enzo2_uranus_bigtts","Enzo2"],["es_male_angel_uranus_bigtts","Angel"],["es_male_francisc_uranus_bigtts","Francisc"],["ar_female_dina_uranus_bigtts","Dina"],["ar_female_fatma_uranus_bigtts","Fatma"],["ar_male_youssef_uranus_bigtts","Youssef"],["de_female_bv081_uranus_bigtts","Stella"],["de_male_sven_uranus_bigtts","Sven"],["en_male_alberto_uranus_bigtts","Alberto"],["en_male_alex_uranus_bigtts","Alex"],["en_female_allison_uranus_bigtts","Allison"],["en_male_bill_jones_corey_uranus_bigtts","Bill"],["en_male_brad_pitt_p1_uranus_bigtts","Brad_Pitt"],["en_female_brittney_uranus_bigtts","Brittney"],["en_female_brittney_pimintel_uranus_bigtts","Zoe"],["en_male_bruce_uranus_bigtts","Adrian"],["en_male_chandler_p1_uranus_bigtts","Leo"],["en_male_cowboy_john_b_uranus_bigtts","John"],["en_male_david_uranus_bigtts","David"],["en_male_diyuwenrounan_uranus_bigtts","Julian"],["en_male_godfather_uranus_bigtts","Godfather"],["en_male_gollum_uranus_bigtts","Gollum"],["en_male_hades_uranus_bigtts","Beau"],["en_female_hayley_uranus_bigtts","Hayley"],["en_male_jamie_uranus_bigtts","Jamie"],["en_female_jane_uranus_bigtts","Jane"],["en_female_jenny_uranus_bigtts","Jenny"],["en_male_jidongchuanjiaoshi_uranus_bigtts","Blaze"],["en_male_jimmy_uranus_bigtts","Jimmy"],["en_female_joanne_uranus_bigtts","Joanne"],["en_male_joker_uranus_bigtts","Joker"],["en_male_josh_uranus_bigtts","Josh"],["en_male_josh_coery_uranus_bigtts","Josiah"],["en_male_kevin_uranus_bigtts","Kevin"],["en_male_knightley_uranus_bigtts","Knightley"],["en_female_lana_del_rey_kelley_d_p1_uranus_bigtts","Lynn"],["en_female_lana_del_rey_parky_s_p1_uranus_bigtts","Ivy"],["en_male_marcus_uranus_bigtts","Marcus"],["en_female_mel_uranus_bigtts","Mel"],["en_male_michael_uranus_bigtts","Hank"],["en_male_michael_kevin_uranus_bigtts","Michael_Kevin"],["en_female_myra_uranus_bigtts","Myra"],["en_female_myra_cmb_uranus_bigtts","Sunny"],["en_female_nadia_uranus_bigtts","Blair"],["en_female_natasha_uranus_bigtts","Natasha"],["en_female_rachel_p1_uranus_bigtts","Rachel"],["en_male_ronald_uranus_bigtts","Ronald"],["en_male_russell_uranus_bigtts","Russell"],["en_female_scarlet_p1_uranus_bigtts","Scarlet"],["en_female_sharron_uranus_bigtts","Sharron"],["en_male_simba_p1_uranus_bigtts","Simba"],["en_female_skye_uranus_bigtts","Skye"],["en_male_tom_hiddleston_p1_uranus_bigtts","Tom"],["en_male_valentino_uranus_bigtts","Valentino"],["en_male_valentino_corey_uranus_bigtts","Clark"],["en_female_wenrouzhishijieshuonv_uranus_bigtts","Megan"],["en_female_xinwenjieshuonv_uranus_bigtts","Kayla"],["en_male_yangguangjieshuonan_uranus_bigtts","Dylan"],["en_female_zendaya_p1_uranus_bigtts","Zendaya"],["es_female_bv084_uranus_bigtts","Gracie"],["es_male_dani_uranus_bigtts","Dani"],["es_male_guillem_uranus_bigtts","Guillem"],["es_female_ht_mx_f6_uranus_bigtts","Marisol"],["fr_female_fr_bv078_uranus_bigtts","Simone"],["fr_female_fr_f47_uranus_bigtts","Camille"],["fr_male_fr_m29_uranus_bigtts","Maurice"],["fr_male_usseau_uranus_bigtts","Usseau"],["id_male_bv160_uranus_bigtts","Rocco"],["id_male_bv160dialogue_uranus_bigtts","Jude"],["id_male_bv160narration_uranus_bigtts","Hugo"],["id_female_bv161_uranus_bigtts","Clara"],["id_female_bv161dialogue_uranus_bigtts","Sylvia"],["id_female_bv161narration_uranus_bigtts","Celeste"],["id_female_bv164_uranus_bigtts","Crew"],["id_male_bv164dialogue_uranus_bigtts","Elian"],["id_male_bv164narration_uranus_bigtts","Ronan"],["id_female_f20_uranus_bigtts","Chloe"],["id_male_han_uranus_bigtts","Han"],["id_male_m08_uranus_bigtts","Kyle"],["id_female_phulia_uranus_bigtts","Phulia"],["ja_female_bv024_uranus_bigtts","Bonnie"],["ja_female_bv520_uranus_bigtts","Poppy"],["ja_female_bv521_uranus_bigtts","Aoi"],["ja_female_bv522_uranus_bigtts","Hana"],["ja_female_bv523_uranus_bigtts","Lily"],["ja_male_bv524_uranus_bigtts","Ken"],["ja_female_minimi_uranus_bigtts","Minimi"],["ja_female_shirou_uranus_bigtts","Shirou"],["ko_male_bv545_uranus_bigtts","Jay"],["ko_female_bv546_uranus_bigtts","Momo"],["ko_male_m03_uranus_bigtts","Minho"],["ko_male_shane_uranus_bigtts","Shane"],["ms_male_ham_uranus_bigtts","Ham"],["ms_male_naim_uranus_bigtts","Naim"],["mx_female_bv065_uranus_bigtts","Irene"],["mx_male_bv165dialogue_uranus_bigtts","Diego"],["mx_male_bv165narrator_uranus_bigtts","Marcos"],["mx_female_bv166dialogue_uranus_bigtts","Lucy"],["mx_female_bv166emotion_uranus_bigtts","Rosa"],["mx_female_bv166narrator_uranus_bigtts","Freya"],["mx_male_felipe_uranus_bigtts","Felipe"],["mx_male_ht_mx_m012_uranus_bigtts","Derek"],["mx_female_leslie_uranus_bigtts","Leslie"],["mx_male_marcelo_uranus_bigtts","Marcelo"],["pt_male_bv172_uranus_bigtts","Sam"],["pt_male_bv172dialogue_uranus_bigtts","Walter"],["pt_male_bv172emotion_uranus_bigtts","Vincent"],["pt_male_bv172narrator_uranus_bigtts","Miles"],["pt_female_bv173_uranus_bigtts","Diana"],["pt_female_bv173dialogue_uranus_bigtts","Elena"],["pt_female_bv173emotion_uranus_bigtts","Lola"],["pt_female_bv173narrator_uranus_bigtts","Emma"],["pt_female_bv530_uranus_bigtts","Sofia"],["pt_male_bv531_uranus_bigtts","Arthur"],["pt_female_mari_uranus_bigtts","Mari"],["pt_male_martins_uranus_bigtts","Toby"],["pt_male_rael_uranus_bigtts","Rael"],["ru_female_af07_uranus_bigtts","Amelia"],["ru_female_irinae_uranus_bigtts","Irinae"],["ru_male_pavel_uranus_bigtts","Pavel"],["ru_female_sophie_uranus_bigtts","Ksenia"],["ru_male_vlad_uranus_bigtts","Silas"],["th_female_bv568_angry_uranus_bigtts","Valeria"],["th_female_bv568_fear_uranus_bigtts","Iris"],["th_female_bv568_happy_uranus_bigtts","Zara"],["th_female_bv568_hate_uranus_bigtts","Valentina"],["th_female_bv568_neutral_uranus_bigtts","Mildred"],["th_female_bv568_sad_uranus_bigtts","Lydia"],["th_female_bv568_suprise_uranus_bigtts","Phoebe"],["tl_female_annika_uranus_bigtts","Annika"],["tl_male_ed_uranus_bigtts","Ed"],["tl_female_hervie_uranus_bigtts","Hervie"],["vi_female_hong_uranus_bigtts","Hong"],["vi_female_ling_uranus_bigtts","Ling"],["vi_female_linh_uranus_bigtts","Linh"],["vi_female_partner_uranus_bigtts","Partner"],["vi_female_ruan_uranus_bigtts","Ruan"],["vi_female_wu_uranus_bigtts","Wu"],["vi_male_wumg_uranus_bigtts","Wumg"],["it_male_enzo_uranus_bigtts","Enzo"]],"seed-tts-2.0-standard":[["zh_female_vv_uranus_bigtts","Vivi 2.0"],["zh_female_xiaohe_uranus_bigtts","小何 2.0"],["zh_male_m191_uranus_bigtts","云舟 2.0"],["zh_male_taocheng_uranus_bigtts","小天 2.0"],["zh_male_liufei_uranus_bigtts","刘飞 2.0"],["zh_female_sophie_uranus_bigtts","魅力苏菲 2.0"],["zh_female_qingxinnvsheng_uranus_bigtts","清新女声 2.0"],["zh_female_cancan_uranus_bigtts","知性灿灿 2.0"],["zh_female_sajiaoxuemei_uranus_bigtts","撒娇学妹 2.0"],["zh_female_tianmeixiaoyuan_uranus_bigtts","甜美小源 2.0"],["zh_female_tianmeitaozi_uranus_bigtts","甜美桃子 2.0"],["zh_female_shuangkuaisisi_uranus_bigtts","爽快思思 2.0"],["zh_female_peiqi_uranus_bigtts","佩奇猪 2.0"],["zh_female_linjianvhai_uranus_bigtts","邻家女孩 2.0"],["zh_male_shaonianzixin_uranus_bigtts","少年梓辛 2.0"],["zh_male_sunwukong_uranus_bigtts","猴哥 2.0"],["zh_female_yingyujiaoxue_uranus_bigtts","Tina老师 2.0"],["zh_female_kefunvsheng_uranus_bigtts","暖阳女声 2.0"],["zh_female_xiaoxue_uranus_bigtts","儿童绘本 2.0"],["zh_male_dayi_uranus_bigtts","大壹 2.0"],["zh_female_mizai_uranus_bigtts","黑猫侦探社咪仔 2.0"],["zh_female_jitangnv_uranus_bigtts","鸡汤女 2.0"],["zh_female_meilinvyou_uranus_bigtts","魅力女友 2.0"],["zh_female_liuchangnv_uranus_bigtts","流畅女声 2.0"],["zh_male_ruyayichen_uranus_bigtts","儒雅逸辰 2.0"],["en_male_tim_uranus_bigtts","Tim"],["en_female_dacey_uranus_bigtts","Dacey"],["en_female_stokie_uranus_bigtts","Stokie"],["zh_female_wenroumama_uranus_bigtts","温柔妈妈 2.0"],["zh_male_jieshuoxiaoming_uranus_bigtts","解说小明 2.0"],["zh_female_tvbnv_uranus_bigtts","TVB女声 2.0"],["zh_male_yizhipiannan_uranus_bigtts","译制片男 2.0"],["zh_female_qiaopinv_uranus_bigtts","俏皮女声 2.0"],["zh_female_zhishuaiyingzi_uranus_bigtts","直率英子 2.0"],["zh_male_linjiananhai_uranus_bigtts","邻家男孩 2.0"],["zh_male_silang_uranus_bigtts","四郎 2.0"],["zh_male_ruyaqingnian_uranus_bigtts","儒雅青年 2.0"],["zh_male_qingcang_uranus_bigtts","擎苍 2.0"],["zh_male_xionger_uranus_bigtts","熊二 2.0"],["zh_female_yingtaowanzi_uranus_bigtts","樱桃丸子 2.0"],["zh_male_wennuanahu_uranus_bigtts","温暖阿虎 2.0"],["zh_male_naiqimengwa_uranus_bigtts","奶气萌娃 2.0"],["zh_female_popo_uranus_bigtts","婆婆 2.0"],["zh_female_gaolengyujie_uranus_bigtts","高冷御姐 2.0"],["zh_male_aojiaobazong_uranus_bigtts","傲娇霸总 2.0"],["zh_male_lanyinmianbao_uranus_bigtts","懒音绵宝 2.0"],["zh_male_fanjuanqingnian_uranus_bigtts","反卷青年 2.0"],["zh_female_wenroushunv_uranus_bigtts","温柔淑女 2.0"],["zh_female_gufengshaoyu_uranus_bigtts","古风少御 2.0"],["zh_male_huolixiaoge_uranus_bigtts","活力小哥 2.0"],["zh_male_baqiqingshu_uranus_bigtts","霸气青叔 2.0"],["zh_male_xuanyijieshuo_uranus_bigtts","悬疑解说 2.0"],["zh_female_mengyatou_uranus_bigtts","萌丫头 2.0"],["zh_female_tiexinnvsheng_uranus_bigtts","贴心女声 2.0"],["zh_female_jitangmei_uranus_bigtts","鸡汤妹妹 2.0"],["zh_male_cixingjieshuonan_uranus_bigtts","磁性解说男声 2.0"],["zh_male_liangsangmengzai_uranus_bigtts","亮嗓萌仔 2.0"],["zh_female_kailangjiejie_uranus_bigtts","开朗姐姐 2.0"],["zh_male_gaolengchenwen_uranus_bigtts","高冷沉稳 2.0"],["zh_male_shenyeboke_uranus_bigtts","深夜播客 2.0"],["zh_male_lubanqihao_uranus_bigtts","鲁班七号 2.0"],["zh_female_jiaochuannv_uranus_bigtts","娇喘女声 2.0"],["zh_female_linxiao_uranus_bigtts","林潇 2.0"],["zh_female_lingling_uranus_bigtts","玲玲姐姐 2.0"],["zh_female_chunribu_uranus_bigtts","春日部姐姐 2.0"],["zh_male_tangseng_uranus_bigtts","唐僧 2.0"],["zh_male_zhuangzhou_uranus_bigtts","庄周 2.0"],["zh_male_kailangdidi_uranus_bigtts","开朗弟弟 2.0"],["zh_male_zhubajie_uranus_bigtts","猪八戒 2.0"],["zh_female_ganmaodianyin_uranus_bigtts","感冒电音姐姐 2.0"],["zh_female_chanmeinv_uranus_bigtts","谄媚女声 2.0"],["zh_female_nvleishen_uranus_bigtts","女雷神 2.0"],["zh_female_qinqienv_uranus_bigtts","亲切女声 2.0"],["zh_male_kuailexiaodong_uranus_bigtts","快乐小东 2.0"],["zh_male_kailangxuezhang_uranus_bigtts","开朗学长 2.0"],["zh_male_youyoujunzi_uranus_bigtts","悠悠君子 2.0"],["zh_female_wenjingmaomao_uranus_bigtts","文静毛毛 2.0"],["zh_female_zhixingnv_uranus_bigtts","知性女声 2.0"],["zh_male_qingshuangnanda_uranus_bigtts","清爽男大 2.0"],["zh_male_yuanboxiaoshu_uranus_bigtts","渊博小叔 2.0"],["zh_male_yangguangqingnian_uranus_bigtts","阳光青年 2.0"],["zh_female_qingchezizi_uranus_bigtts","清澈梓梓 2.0"],["zh_female_tianmeiyueyue_uranus_bigtts","甜美悦悦 2.0"],["zh_female_xinlingjitang_uranus_bigtts","心灵鸡汤 2.0"],["zh_male_wenrouxiaoge_uranus_bigtts","温柔小哥 2.0"],["zh_female_roumeinvyou_uranus_bigtts","柔美女友 2.0"],["zh_male_dongfanghaoran_uranus_bigtts","东方浩然 2.0"],["zh_female_wenrouxiaoya_uranus_bigtts","温柔小雅 2.0"],["zh_male_tiancaitongsheng_uranus_bigtts","天才童声 2.0"],["zh_female_wuzetian_uranus_bigtts","武则天 2.0"],["zh_female_gujie_uranus_bigtts","顾姐 2.0"],["zh_male_guanggaojieshuo_uranus_bigtts","广告解说 2.0"],["zh_female_shaoergushi_uranus_bigtts","少儿故事 2.0"],["ICL_uranus_en_female_charlie_tob","Charlie 2.0"],["ICL_uranus_en_male_ethan_tob","Ethan 2.0"],["ICL_uranus_en_male_alastor_tob","Alastor 2.0"],["ICL_uranus_en_male_chucky_tob","Chucky 2.0"],["ICL_uranus_en_male_noah_tob","Noah 2.0"],["ICL_uranus_en_male_jigsaw_tob","Jigsaw 2.0"],["ICL_uranus_en_male_clown_man_tob","Clown Man 2.0"],["ICL_uranus_en_male_cartoon_chef_tob","Cartoon Chef 2.0"],["ICL_uranus_en_male_frosty_man_tob","Frosty Man 2.0"],["ICL_uranus_en_male_the_grinch_tob","The Grinch 2.0"],["ICL_uranus_en_male_kevin_mccallister_tob","Kevin McCallister 2.0"],["ICL_uranus_en_male_michael_tob","Michael 2.0"],["ICL_uranus_en_male_big_boogie_tob","Big Boogie 2.0"],["ICL_uranus_en_male_xavier_tob","Xavier 2.0"],["ICL_uranus_en_male_zayne_tob","Zayne 2.0"],["ICL_uranus_zh_female_kefuwanjun_tob","客服婉君 2.0"],["ICL_uranus_zh_female_yingxiaokefu_v2_tob","营销小楠 2.0"],["ICL_uranus_zh_female_aojiaonvyou_tob","傲娇女友 2.0"],["ICL_uranus_zh_female_aomanjiaosheng_tob","傲慢娇声 2.0"],["ICL_uranus_zh_female_xiemeinvwang_tob","邪魅女王 2.0"],["ICL_uranus_zh_female_bingjiaojiejie_tob","病娇姐姐 2.0"],["ICL_uranus_zh_female_bingjiaomengmei_tob","病娇萌妹 2.0"],["ICL_uranus_zh_female_bingruoshaonv_tob","病弱少女 2.0"],["ICL_uranus_zh_female_chengshuwenrou_tob","成熟温柔 2.0"],["ICL_uranus_zh_female_chengshujiejie_tob","成熟姐姐 2.0"],["ICL_uranus_zh_female_chunzhenshaonv_tob","纯真少女 2.0"],["ICL_uranus_zh_female_chunchenvsheng_tob","纯澈女生 2.0"],["ICL_uranus_zh_female_wumeikeren_tob","妩媚可人 2.0"],["ICL_uranus_zh_female_guaiqiaokeer_tob","乖巧可儿 2.0"],["ICL_uranus_zh_female_heainainai_tob","和蔼奶奶 2.0"],["ICL_uranus_zh_female_huopodiaoman_tob","活泼刁蛮 2.0"],["ICL_uranus_zh_female_huoponvhai_tob","活泼女孩 2.0"],["ICL_uranus_zh_female_jiaohannvwang_tob","娇憨女王 2.0"],["ICL_uranus_zh_female_jiaoruoluoli_tob","娇弱萝莉 2.0"],["ICL_uranus_zh_female_jiaxiaozi_tob","假小子 2.0"],["ICL_uranus_zh_female_jinglingxiangdao_tob","精灵向导 2.0"],["ICL_uranus_zh_female_kailangtingting_tob","开朗婷婷 2.0"],["ICL_uranus_zh_female_kefunvshengwenhecuishou_tob","外呼凌凌 2.0"],["ICL_uranus_zh_female_kaixinxiaohong_tob","开心小鸿 2.0"],["ICL_uranus_zh_female_keainvsheng_tob","可爱女生 2.0"],["ICL_uranus_zh_female_lingdongxinxin_tob","灵动欣欣 2.0"],["ICL_uranus_zh_female_linjuayi_tob","邻居阿姨 2.0"],["ICL_uranus_zh_female_tianmeijiaoqiao_tob","甜美娇俏 2.0"],["ICL_uranus_zh_female_qinglenggaoya_tob","清冷高雅 2.0"],["ICL_uranus_zh_female_lixingyuanzi_tob","理性圆子 2.0"],["ICL_uranus_zh_female_xingganmeihuo_tob","性感魅惑 2.0"],["ICL_uranus_zh_female_nuanxinqianqian_tob","暖心茜茜 2.0"],["ICL_uranus_zh_female_nuanxinxuejie_tob","暖心学姐 2.0"],["ICL_uranus_zh_female_qingtianmeimei_tob","清甜莓莓 2.0"],["ICL_uranus_zh_female_qingtiantaotao_tob","清甜桃桃 2.0"],["ICL_uranus_zh_female_qingxixiaoxue_tob","清晰小雪 2.0"],["ICL_uranus_zh_female_qingxinshaonv_tob","倾心少女 2.0"],["ICL_uranus_zh_female_rouguhunshi_tob","柔骨魂师 2.0"],["ICL_uranus_zh_female_ruanmengtangtang_tob","软萌糖糖 2.0"],["ICL_uranus_zh_female_ruanmengtuanzi_tob","软萌团子 2.0"],["ICL_uranus_zh_female_tianmeihuopo_tob","甜美活泼 2.0"],["ICL_uranus_zh_female_tianmeixiaoju_tob","甜美小橘 2.0"],["ICL_uranus_zh_female_tianmeixiaoyu_tob","甜美小雨 2.0"],["ICL_uranus_zh_female_tiaopigongzhu_tob","调皮公主 2.0"],["ICL_uranus_zh_female_tiexinnvyou_tob","贴心女友 2.0"],["ICL_uranus_zh_female_wenrounvshen_tob","温柔女神 2.0"],["ICL_uranus_zh_female_wenrouwenya_tob","温柔文雅 2.0"],["ICL_uranus_zh_female_zhixinjiejie_tob","知心姐姐 2.0"],["ICL_uranus_zh_female_wumeiyujie_tob","妩媚御姐 2.0"],["ICL_uranus_zh_female_yuanqitianmei_tob","元气甜妹 2.0"],["ICL_uranus_zh_female_xiemeiyujie_tob","邪魅御姐 2.0"],["ICL_uranus_zh_female_xingganyujie_tob","性感御姐 2.0"],["ICL_uranus_zh_female_xiuliqianqian_tob","秀丽倩倩 2.0"],["ICL_uranus_zh_female_tiexinguimi_tob","贴心闺蜜 2.0"],["ICL_uranus_zh_female_tiexinmeimei_tob","贴心妹妹 2.0"],["ICL_uranus_zh_female_wenroubaiyueguang_tob","温柔白月光 2.0"],["ICL_uranus_zh_female_chuliannvyou_tob","初恋女友 2.0"],["ICL_uranus_zh_female_zhixingwenwan_tob","知性温婉 2.0"],["ICL_uranus_zh_male_aoqilingren_tob","傲气凌人 2.0"],["ICL_uranus_zh_male_anrenqinzhu_tob","黯刃秦主 2.0"],["ICL_uranus_zh_male_aojiaogongzi_tob","傲娇公子 2.0"],["ICL_uranus_zh_male_aojiaojingying_tob","傲娇精英 2.0"],["ICL_uranus_zh_male_aomanqingnian_tob","傲慢青年 2.0"],["ICL_uranus_zh_male_aomanshaoye_tob","傲慢少爷 2.0"],["ICL_uranus_zh_male_zhenbiandiyu_tob","枕边低语 2.0"],["ICL_uranus_zh_male_badaoshaoye_tob","霸道少爷 2.0"],["ICL_uranus_zh_male_badaozongcai_tob","霸道总裁 2.0"],["ICL_uranus_zh_male_bingjiaobailian_tob","病娇白莲 2.0"],["ICL_uranus_zh_male_bingjiaodidi_tob","病娇弟弟 2.0"],["ICL_uranus_zh_male_bingjiaogege_tob","病娇哥哥 2.0"],["ICL_uranus_zh_male_bingjiaonanyou_tob","病娇男友 2.0"],["ICL_uranus_zh_male_bingjiaoshaonian_tob","病娇少年 2.0"],["ICL_uranus_zh_male_bingruogongzi_tob","病弱公子 2.0"],["ICL_uranus_zh_male_bingruoshaonian_tob","病弱少年 2.0"],["ICL_uranus_zh_male_bujiqingnian_tob","不羁青年 2.0"],["ICL_uranus_zh_male_chunhoudiyin_tob","醇厚低音 2.0"],["ICL_uranus_zh_male_paoxiaoxiaoge_tob","咆哮小哥 2.0"],["ICL_uranus_zh_male_yangyang_tob","炀炀 2.0"],["ICL_uranus_zh_male_chanruoshaoye_tob","孱弱少爷 2.0"],["ICL_uranus_zh_male_chengshuzongcai_tob","成熟总裁 2.0"],["ICL_uranus_zh_male_chenwenmingzai_tob","沉稳明仔 2.0"],["ICL_uranus_zh_male_qingyisugan_tob","清逸苏感 2.0"],["ICL_uranus_zh_male_chunzhenxuedi_tob","纯真学弟 2.0"],["ICL_uranus_zh_male_cixingnansang_tob","磁性男嗓 2.0"],["ICL_uranus_zh_male_cujingnansheng_tob","醋精男生 2.0"],["ICL_uranus_zh_male_cujingnanyou_tob","醋精男友 2.0"],["ICL_uranus_zh_male_diyinchenyu_tob","低音沉郁 2.0"],["ICL_uranus_zh_male_fengfashaonian_tob","风发少年 2.0"],["ICL_uranus_zh_male_ruyagongzi_tob","儒雅公子 2.0"],["ICL_uranus_zh_male_fuheigongzi_tob","腹黑公子 2.0"],["ICL_uranus_zh_male_ganjingshaonian_tob","干净少年 2.0"],["ICL_uranus_zh_male_gaolengzongcai_tob","高冷总裁 2.0"],["ICL_uranus_zh_male_guaogongzi_tob","孤傲公子 2.0"],["ICL_uranus_zh_male_gugaogongzi_tob","孤高公子 2.0"],["ICL_uranus_zh_male_guiyishenmi_tob","诡异神秘 2.0"],["ICL_uranus_zh_male_guzhibingjiao_tob","固执病娇 2.0"],["ICL_uranus_zh_male_hanhoudunshi_tob","憨厚敦实 2.0"],["ICL_uranus_zh_male_huoliqingnian_tob","活力青年 2.0"],["ICL_uranus_zh_male_huoponanyou_tob","活泼男友 2.0"],["ICL_uranus_zh_male_huoposhuanglang_tob","活泼爽朗 2.0"],["ICL_uranus_zh_male_huzishushu_tob","胡子叔叔 2.0"],["ICL_uranus_zh_male_jijiazhineng_tob","机甲智能 2.0"],["ICL_uranus_zh_male_jingyingqingnian_tob","精英青年 2.0"],["ICL_uranus_zh_male_junyigongzi_tob","俊逸公子 2.0"],["ICL_uranus_zh_male_kailangqingkuai_tob","开朗轻快 2.0"],["ICL_uranus_zh_male_kailangqingnian_tob","开朗青年 2.0"],["ICL_uranus_zh_male_lanyincaohunshi_tob","蓝银草魂师 2.0"],["ICL_uranus_zh_male_lengaozongcai_tob","冷傲总裁 2.0"],["ICL_uranus_zh_male_lengdanshuli_tob","冷淡疏离 2.0"],["ICL_uranus_zh_male_lengjungaozhi_tob","冷峻高智 2.0"],["ICL_uranus_zh_male_lengjunshangsi_tob","冷峻上司 2.0"],["ICL_uranus_zh_male_lengkugege_tob","冷酷哥哥 2.0"],["ICL_uranus_zh_male_lenglianxiongzhang_tob","冷脸兄长 2.0"],["ICL_uranus_zh_male_lenglianxueba_tob","冷脸学霸 2.0"],["ICL_uranus_zh_male_lengmonanyou_tob","冷漠男友 2.0"],["ICL_uranus_zh_male_lengmoxiongzhang_tob","冷漠兄长 2.0"],["ICL_uranus_zh_male_lingyunqingnian_tob","凌云青年 2.0"],["ICL_uranus_zh_male_qinglengjingui_tob","清冷矜贵 2.0"],["ICL_uranus_zh_male_lvchaxiaoge_tob","绿茶小哥 2.0"],["ICL_uranus_zh_male_mengdongqingnian_tob","懵懂青年 2.0"],["ICL_uranus_zh_male_menyoupingxiaoge_tob","闷油瓶小哥 2.0"],["ICL_uranus_zh_male_xiaozhangxiaoge_tob","嚣张小哥 2.0"],["ICL_uranus_zh_male_nianrennanyou_tob","粘人男友 2.0"],["ICL_uranus_zh_male_neiliancaijun_tob","内敛才俊 2.0"],["ICL_uranus_zh_male_nuanxintitie_tob","暖心体贴 2.0"],["ICL_uranus_zh_male_pianpiangongzi_tob","翩翩公子 2.0"],["ICL_uranus_zh_male_chenwenyouya_tob","沉稳优雅 2.0"],["ICL_uranus_zh_male_qingsexiaosheng_tob","青涩小生 2.0"],["ICL_uranus_zh_male_qingseqingnian_tob","青涩青年 2.0"],["ICL_uranus_zh_male_qingshuangshaonian_tob","清爽少年 2.0"],["ICL_uranus_zh_male_qingxinbobo_tob","清新波波 2.0"],["ICL_uranus_zh_male_qinqieqingnian_tob","亲切青年 2.0"],["ICL_uranus_zh_male_qinqiexiaozhuo_tob","亲切小卓 2.0"],["ICL_uranus_zh_male_qinglangwenrun_tob","清朗温润 2.0"],["ICL_uranus_zh_male_rexueshaonian_tob","热血少年 2.0"],["ICL_uranus_zh_male_ruyacaijun_tob","儒雅才俊 2.0"],["ICL_uranus_zh_male_ruyajunzi_tob","儒雅君子 2.0"],["ICL_uranus_zh_male_ruyazongcai_tob","儒雅总裁 2.0"],["ICL_uranus_zh_male_sajiaonansheng_tob","撒娇男生 2.0"],["ICL_uranus_zh_male_sajiaonanyou_tob","撒娇男友 2.0"],["ICL_uranus_zh_male_sajiaonianren_tob","撒娇粘人 2.0"],["ICL_uranus_zh_male_satuoqingnian_tob","洒脱青年 2.0"],["ICL_uranus_zh_male_shaonianjiangjun_tob","少年将军 2.0"],["ICL_uranus_zh_male_shenchenzongcai_tob","深沉总裁 2.0"],["ICL_uranus_zh_male_jilingxiaohuo_tob","机灵小伙 2.0"],["ICL_uranus_zh_male_shenmifashi_tob","神秘法师 2.0"],["ICL_uranus_zh_male_shuaizhenxiaohuo_tob","率真小伙 2.0"],["ICL_uranus_zh_male_shuanglangxiaoyang_tob","爽朗小阳 2.0"],["ICL_uranus_zh_male_dichenqianquan_tob","低沉缱绻 2.0"],["ICL_uranus_zh_male_siwenqingnian_tob","斯文青年 2.0"],["ICL_uranus_zh_male_tianxinanyou_tob","甜系男友 2.0"],["ICL_uranus_zh_male_tiexinnanyou_tob","贴心男友 2.0"],["ICL_uranus_zh_male_wenrounantongzhuo_tob","温柔男同桌 2.0"],["ICL_uranus_zh_male_wenrounanyou_tob","温柔男友 2.0"],["ICL_uranus_zh_male_wenrouxuezhang_tob","温柔学长 2.0"],["ICL_uranus_zh_male_wenrunxuezhe_tob","温润学者 2.0"],["ICL_uranus_zh_male_wenshunshaonian_tob","温顺少年 2.0"],["ICL_uranus_zh_male_guayanxiaoge_tob","寡言小哥 2.0"],["ICL_uranus_zh_male_xiaohouye_tob","小侯爷 2.0"],["ICL_uranus_zh_male_naiqixiaosheng_tob","奶气小生 2.0"],["ICL_uranus_zh_male_xiaosasuixing_tob","潇洒随性 2.0"],["ICL_uranus_zh_male_wenrouneilian_tob","温柔内敛 2.0"],["ICL_uranus_zh_male_xuebanantongzhuo_tob","学霸男同桌 2.0"],["ICL_uranus_zh_male_xuebatongzhuo_tob","学霸同桌 2.0"],["ICL_uranus_zh_male_yangguangyangyang_tob","阳光洋洋 2.0"],["ICL_uranus_zh_male_wennuanshaonian_tob","温暖少年 2.0"],["ICL_uranus_zh_male_yiqishaonian_tob","意气少年 2.0"],["ICL_uranus_zh_male_younidashu_tob","油腻大叔 2.0"],["ICL_uranus_zh_male_youmodaye_tob","幽默大爷 2.0"],["ICL_uranus_zh_male_youmoshushu_tob","幽默叔叔 2.0"],["ICL_uranus_zh_male_youroubangzhu_tob","优柔帮主 2.0"],["ICL_uranus_zh_male_yourougongzi_tob","优柔公子 2.0"],["ICL_uranus_zh_male_yuanqishaonian_tob","元气少年 2.0"],["ICL_uranus_zh_male_zhangjianjunzi_tob","仗剑君子 2.0"],["ICL_uranus_zh_male_zhangjianxiake_tob","仗剑侠客 2.0"],["ICL_uranus_zh_male_zhengzhiqingnian_tob","正直青年 2.0"],["ICL_uranus_zh_male_zhishuaiqingnian_tob","直率青年 2.0"],["ICL_uranus_zh_male_zhongerqingnian_tob","中二青年 2.0"],["ICL_uranus_zh_male_zifuqingnian_tob","自负青年 2.0"],["ICL_uranus_zh_male_zixinqingnian_tob","自信青年 2.0"],["ICL_uranus_zh_male_tiancaitongzhuo_tob","天才同桌 2.0"],["ICL_uranus_zh_male_qingxinmumu_tob","清新沐沐 2.0"],["ICL_uranus_zh_female_wenwanshanshan_tob","温婉珊珊 2.0"],["ICL_uranus_zh_female_reqingaina_tob","热情艾娜 2.0"],["ICL_uranus_zh_male_shuanglangshaonian_tob","爽朗少年 2.0"],["ICL_uranus_zh_female_qingyingduoduo_tob","轻盈朵朵 2.0"],["id_female_cesna_uranus_bigtts","Cesna"],["id_male_ikbal_uranus_bigtts","Ikbal"],["vi_female_f01507b_uranus_bigtts","Hannah"],["es_male_mariano_uranus_bigtts","Mariano"],["es_female_romina_uranus_bigtts","Romina"],["ms_male_hazeem_uranus_bigtts","Hazeem"],["ms_female_qis_uranus_bigtts","Qis"],["th_male_angpao_uranus_bigtts","Angpao"],["th_female_elle_uranus_bigtts","Elle"],["th_female_cake_uranus_bigtts","Cake"],["th_male_paran_uranus_bigtts","Paran"],["id_female_prisma_uranus_bigtts","Prisma"],["en_male_ryan_uranus_bigtts","Ryan"],["ja_male_yusuke_uranus_bigtts","Yusuke"],["mx_male_migu_uranus_bigtts","Migu"],["it_male_luca_uranus_bigtts","Luca"],["it_male_enzo2_uranus_bigtts","Enzo2"],["es_male_angel_uranus_bigtts","Angel"],["es_male_francisc_uranus_bigtts","Francisc"],["ar_female_dina_uranus_bigtts","Dina"],["ar_female_fatma_uranus_bigtts","Fatma"],["ar_male_youssef_uranus_bigtts","Youssef"],["de_female_bv081_uranus_bigtts","Stella"],["de_male_sven_uranus_bigtts","Sven"],["en_male_alberto_uranus_bigtts","Alberto"],["en_male_alex_uranus_bigtts","Alex"],["en_female_allison_uranus_bigtts","Allison"],["en_male_bill_jones_corey_uranus_bigtts","Bill"],["en_male_brad_pitt_p1_uranus_bigtts","Brad_Pitt"],["en_female_brittney_uranus_bigtts","Brittney"],["en_female_brittney_pimintel_uranus_bigtts","Zoe"],["en_male_bruce_uranus_bigtts","Adrian"],["en_male_chandler_p1_uranus_bigtts","Leo"],["en_male_cowboy_john_b_uranus_bigtts","John"],["en_male_david_uranus_bigtts","David"],["en_male_diyuwenrounan_uranus_bigtts","Julian"],["en_male_godfather_uranus_bigtts","Godfather"],["en_male_gollum_uranus_bigtts","Gollum"],["en_male_hades_uranus_bigtts","Beau"],["en_female_hayley_uranus_bigtts","Hayley"],["en_male_jamie_uranus_bigtts","Jamie"],["en_female_jane_uranus_bigtts","Jane"],["en_female_jenny_uranus_bigtts","Jenny"],["en_male_jidongchuanjiaoshi_uranus_bigtts","Blaze"],["en_male_jimmy_uranus_bigtts","Jimmy"],["en_female_joanne_uranus_bigtts","Joanne"],["en_male_joker_uranus_bigtts","Joker"],["en_male_josh_uranus_bigtts","Josh"],["en_male_josh_coery_uranus_bigtts","Josiah"],["en_male_kevin_uranus_bigtts","Kevin"],["en_male_knightley_uranus_bigtts","Knightley"],["en_female_lana_del_rey_kelley_d_p1_uranus_bigtts","Lynn"],["en_female_lana_del_rey_parky_s_p1_uranus_bigtts","Ivy"],["en_male_marcus_uranus_bigtts","Marcus"],["en_female_mel_uranus_bigtts","Mel"],["en_male_michael_uranus_bigtts","Hank"],["en_male_michael_kevin_uranus_bigtts","Michael_Kevin"],["en_female_myra_uranus_bigtts","Myra"],["en_female_myra_cmb_uranus_bigtts","Sunny"],["en_female_nadia_uranus_bigtts","Blair"],["en_female_natasha_uranus_bigtts","Natasha"],["en_female_rachel_p1_uranus_bigtts","Rachel"],["en_male_ronald_uranus_bigtts","Ronald"],["en_male_russell_uranus_bigtts","Russell"],["en_female_scarlet_p1_uranus_bigtts","Scarlet"],["en_female_sharron_uranus_bigtts","Sharron"],["en_male_simba_p1_uranus_bigtts","Simba"],["en_female_skye_uranus_bigtts","Skye"],["en_male_tom_hiddleston_p1_uranus_bigtts","Tom"],["en_male_valentino_uranus_bigtts","Valentino"],["en_male_valentino_corey_uranus_bigtts","Clark"],["en_female_wenrouzhishijieshuonv_uranus_bigtts","Megan"],["en_female_xinwenjieshuonv_uranus_bigtts","Kayla"],["en_male_yangguangjieshuonan_uranus_bigtts","Dylan"],["en_female_zendaya_p1_uranus_bigtts","Zendaya"],["es_female_bv084_uranus_bigtts","Gracie"],["es_male_dani_uranus_bigtts","Dani"],["es_male_guillem_uranus_bigtts","Guillem"],["es_female_ht_mx_f6_uranus_bigtts","Marisol"],["fr_female_fr_bv078_uranus_bigtts","Simone"],["fr_female_fr_f47_uranus_bigtts","Camille"],["fr_male_fr_m29_uranus_bigtts","Maurice"],["fr_male_usseau_uranus_bigtts","Usseau"],["id_male_bv160_uranus_bigtts","Rocco"],["id_male_bv160dialogue_uranus_bigtts","Jude"],["id_male_bv160narration_uranus_bigtts","Hugo"],["id_female_bv161_uranus_bigtts","Clara"],["id_female_bv161dialogue_uranus_bigtts","Sylvia"],["id_female_bv161narration_uranus_bigtts","Celeste"],["id_female_bv164_uranus_bigtts","Crew"],["id_male_bv164dialogue_uranus_bigtts","Elian"],["id_male_bv164narration_uranus_bigtts","Ronan"],["id_female_f20_uranus_bigtts","Chloe"],["id_male_han_uranus_bigtts","Han"],["id_male_m08_uranus_bigtts","Kyle"],["id_female_phulia_uranus_bigtts","Phulia"],["ja_female_bv024_uranus_bigtts","Bonnie"],["ja_female_bv520_uranus_bigtts","Poppy"],["ja_female_bv521_uranus_bigtts","Aoi"],["ja_female_bv522_uranus_bigtts","Hana"],["ja_female_bv523_uranus_bigtts","Lily"],["ja_male_bv524_uranus_bigtts","Ken"],["ja_female_minimi_uranus_bigtts","Minimi"],["ja_female_shirou_uranus_bigtts","Shirou"],["ko_male_bv545_uranus_bigtts","Jay"],["ko_female_bv546_uranus_bigtts","Momo"],["ko_male_m03_uranus_bigtts","Minho"],["ko_male_shane_uranus_bigtts","Shane"],["ms_male_ham_uranus_bigtts","Ham"],["ms_male_naim_uranus_bigtts","Naim"],["mx_female_bv065_uranus_bigtts","Irene"],["mx_male_bv165dialogue_uranus_bigtts","Diego"],["mx_male_bv165narrator_uranus_bigtts","Marcos"],["mx_female_bv166dialogue_uranus_bigtts","Lucy"],["mx_female_bv166emotion_uranus_bigtts","Rosa"],["mx_female_bv166narrator_uranus_bigtts","Freya"],["mx_male_felipe_uranus_bigtts","Felipe"],["mx_male_ht_mx_m012_uranus_bigtts","Derek"],["mx_female_leslie_uranus_bigtts","Leslie"],["mx_male_marcelo_uranus_bigtts","Marcelo"],["pt_male_bv172_uranus_bigtts","Sam"],["pt_male_bv172dialogue_uranus_bigtts","Walter"],["pt_male_bv172emotion_uranus_bigtts","Vincent"],["pt_male_bv172narrator_uranus_bigtts","Miles"],["pt_female_bv173_uranus_bigtts","Diana"],["pt_female_bv173dialogue_uranus_bigtts","Elena"],["pt_female_bv173emotion_uranus_bigtts","Lola"],["pt_female_bv173narrator_uranus_bigtts","Emma"],["pt_female_bv530_uranus_bigtts","Sofia"],["pt_male_bv531_uranus_bigtts","Arthur"],["pt_female_mari_uranus_bigtts","Mari"],["pt_male_martins_uranus_bigtts","Toby"],["pt_male_rael_uranus_bigtts","Rael"],["ru_female_af07_uranus_bigtts","Amelia"],["ru_female_irinae_uranus_bigtts","Irinae"],["ru_male_pavel_uranus_bigtts","Pavel"],["ru_female_sophie_uranus_bigtts","Ksenia"],["ru_male_vlad_uranus_bigtts","Silas"],["th_female_bv568_angry_uranus_bigtts","Valeria"],["th_female_bv568_fear_uranus_bigtts","Iris"],["th_female_bv568_happy_uranus_bigtts","Zara"],["th_female_bv568_hate_uranus_bigtts","Valentina"],["th_female_bv568_neutral_uranus_bigtts","Mildred"],["th_female_bv568_sad_uranus_bigtts","Lydia"],["th_female_bv568_suprise_uranus_bigtts","Phoebe"],["tl_female_annika_uranus_bigtts","Annika"],["tl_male_ed_uranus_bigtts","Ed"],["tl_female_hervie_uranus_bigtts","Hervie"],["vi_female_hong_uranus_bigtts","Hong"],["vi_female_ling_uranus_bigtts","Ling"],["vi_female_linh_uranus_bigtts","Linh"],["vi_female_partner_uranus_bigtts","Partner"],["vi_female_ruan_uranus_bigtts","Ruan"],["vi_female_wu_uranus_bigtts","Wu"],["vi_male_wumg_uranus_bigtts","Wumg"],["it_male_enzo_uranus_bigtts","Enzo"]],"seed-tts-2.0-expressive":[["zh_female_vv_uranus_bigtts","Vivi 2.0"],["zh_female_xiaohe_uranus_bigtts","小何 2.0"],["zh_male_m191_uranus_bigtts","云舟 2.0"],["zh_male_taocheng_uranus_bigtts","小天 2.0"],["zh_male_liufei_uranus_bigtts","刘飞 2.0"],["zh_female_sophie_uranus_bigtts","魅力苏菲 2.0"],["zh_female_qingxinnvsheng_uranus_bigtts","清新女声 2.0"],["zh_female_cancan_uranus_bigtts","知性灿灿 2.0"],["zh_female_sajiaoxuemei_uranus_bigtts","撒娇学妹 2.0"],["zh_female_tianmeixiaoyuan_uranus_bigtts","甜美小源 2.0"],["zh_female_tianmeitaozi_uranus_bigtts","甜美桃子 2.0"],["zh_female_shuangkuaisisi_uranus_bigtts","爽快思思 2.0"],["zh_female_peiqi_uranus_bigtts","佩奇猪 2.0"],["zh_female_linjianvhai_uranus_bigtts","邻家女孩 2.0"],["zh_male_shaonianzixin_uranus_bigtts","少年梓辛 2.0"],["zh_male_sunwukong_uranus_bigtts","猴哥 2.0"],["zh_female_yingyujiaoxue_uranus_bigtts","Tina老师 2.0"],["zh_female_kefunvsheng_uranus_bigtts","暖阳女声 2.0"],["zh_female_xiaoxue_uranus_bigtts","儿童绘本 2.0"],["zh_male_dayi_uranus_bigtts","大壹 2.0"],["zh_female_mizai_uranus_bigtts","黑猫侦探社咪仔 2.0"],["zh_female_jitangnv_uranus_bigtts","鸡汤女 2.0"],["zh_female_meilinvyou_uranus_bigtts","魅力女友 2.0"],["zh_female_liuchangnv_uranus_bigtts","流畅女声 2.0"],["zh_male_ruyayichen_uranus_bigtts","儒雅逸辰 2.0"],["en_male_tim_uranus_bigtts","Tim"],["en_female_dacey_uranus_bigtts","Dacey"],["en_female_stokie_uranus_bigtts","Stokie"],["zh_female_wenroumama_uranus_bigtts","温柔妈妈 2.0"],["zh_male_jieshuoxiaoming_uranus_bigtts","解说小明 2.0"],["zh_female_tvbnv_uranus_bigtts","TVB女声 2.0"],["zh_male_yizhipiannan_uranus_bigtts","译制片男 2.0"],["zh_female_qiaopinv_uranus_bigtts","俏皮女声 2.0"],["zh_female_zhishuaiyingzi_uranus_bigtts","直率英子 2.0"],["zh_male_linjiananhai_uranus_bigtts","邻家男孩 2.0"],["zh_male_silang_uranus_bigtts","四郎 2.0"],["zh_male_ruyaqingnian_uranus_bigtts","儒雅青年 2.0"],["zh_male_qingcang_uranus_bigtts","擎苍 2.0"],["zh_male_xionger_uranus_bigtts","熊二 2.0"],["zh_female_yingtaowanzi_uranus_bigtts","樱桃丸子 2.0"],["zh_male_wennuanahu_uranus_bigtts","温暖阿虎 2.0"],["zh_male_naiqimengwa_uranus_bigtts","奶气萌娃 2.0"],["zh_female_popo_uranus_bigtts","婆婆 2.0"],["zh_female_gaolengyujie_uranus_bigtts","高冷御姐 2.0"],["zh_male_aojiaobazong_uranus_bigtts","傲娇霸总 2.0"],["zh_male_lanyinmianbao_uranus_bigtts","懒音绵宝 2.0"],["zh_male_fanjuanqingnian_uranus_bigtts","反卷青年 2.0"],["zh_female_wenroushunv_uranus_bigtts","温柔淑女 2.0"],["zh_female_gufengshaoyu_uranus_bigtts","古风少御 2.0"],["zh_male_huolixiaoge_uranus_bigtts","活力小哥 2.0"],["zh_male_baqiqingshu_uranus_bigtts","霸气青叔 2.0"],["zh_male_xuanyijieshuo_uranus_bigtts","悬疑解说 2.0"],["zh_female_mengyatou_uranus_bigtts","萌丫头 2.0"],["zh_female_tiexinnvsheng_uranus_bigtts","贴心女声 2.0"],["zh_female_jitangmei_uranus_bigtts","鸡汤妹妹 2.0"],["zh_male_cixingjieshuonan_uranus_bigtts","磁性解说男声 2.0"],["zh_male_liangsangmengzai_uranus_bigtts","亮嗓萌仔 2.0"],["zh_female_kailangjiejie_uranus_bigtts","开朗姐姐 2.0"],["zh_male_gaolengchenwen_uranus_bigtts","高冷沉稳 2.0"],["zh_male_shenyeboke_uranus_bigtts","深夜播客 2.0"],["zh_male_lubanqihao_uranus_bigtts","鲁班七号 2.0"],["zh_female_jiaochuannv_uranus_bigtts","娇喘女声 2.0"],["zh_female_linxiao_uranus_bigtts","林潇 2.0"],["zh_female_lingling_uranus_bigtts","玲玲姐姐 2.0"],["zh_female_chunribu_uranus_bigtts","春日部姐姐 2.0"],["zh_male_tangseng_uranus_bigtts","唐僧 2.0"],["zh_male_zhuangzhou_uranus_bigtts","庄周 2.0"],["zh_male_kailangdidi_uranus_bigtts","开朗弟弟 2.0"],["zh_male_zhubajie_uranus_bigtts","猪八戒 2.0"],["zh_female_ganmaodianyin_uranus_bigtts","感冒电音姐姐 2.0"],["zh_female_chanmeinv_uranus_bigtts","谄媚女声 2.0"],["zh_female_nvleishen_uranus_bigtts","女雷神 2.0"],["zh_female_qinqienv_uranus_bigtts","亲切女声 2.0"],["zh_male_kuailexiaodong_uranus_bigtts","快乐小东 2.0"],["zh_male_kailangxuezhang_uranus_bigtts","开朗学长 2.0"],["zh_male_youyoujunzi_uranus_bigtts","悠悠君子 2.0"],["zh_female_wenjingmaomao_uranus_bigtts","文静毛毛 2.0"],["zh_female_zhixingnv_uranus_bigtts","知性女声 2.0"],["zh_male_qingshuangnanda_uranus_bigtts","清爽男大 2.0"],["zh_male_yuanboxiaoshu_uranus_bigtts","渊博小叔 2.0"],["zh_male_yangguangqingnian_uranus_bigtts","阳光青年 2.0"],["zh_female_qingchezizi_uranus_bigtts","清澈梓梓 2.0"],["zh_female_tianmeiyueyue_uranus_bigtts","甜美悦悦 2.0"],["zh_female_xinlingjitang_uranus_bigtts","心灵鸡汤 2.0"],["zh_male_wenrouxiaoge_uranus_bigtts","温柔小哥 2.0"],["zh_female_roumeinvyou_uranus_bigtts","柔美女友 2.0"],["zh_male_dongfanghaoran_uranus_bigtts","东方浩然 2.0"],["zh_female_wenrouxiaoya_uranus_bigtts","温柔小雅 2.0"],["zh_male_tiancaitongsheng_uranus_bigtts","天才童声 2.0"],["zh_female_wuzetian_uranus_bigtts","武则天 2.0"],["zh_female_gujie_uranus_bigtts","顾姐 2.0"],["zh_male_guanggaojieshuo_uranus_bigtts","广告解说 2.0"],["zh_female_shaoergushi_uranus_bigtts","少儿故事 2.0"],["ICL_uranus_en_female_charlie_tob","Charlie 2.0"],["ICL_uranus_en_male_ethan_tob","Ethan 2.0"],["ICL_uranus_en_male_alastor_tob","Alastor 2.0"],["ICL_uranus_en_male_chucky_tob","Chucky 2.0"],["ICL_uranus_en_male_noah_tob","Noah 2.0"],["ICL_uranus_en_male_jigsaw_tob","Jigsaw 2.0"],["ICL_uranus_en_male_clown_man_tob","Clown Man 2.0"],["ICL_uranus_en_male_cartoon_chef_tob","Cartoon Chef 2.0"],["ICL_uranus_en_male_frosty_man_tob","Frosty Man 2.0"],["ICL_uranus_en_male_the_grinch_tob","The Grinch 2.0"],["ICL_uranus_en_male_kevin_mccallister_tob","Kevin McCallister 2.0"],["ICL_uranus_en_male_michael_tob","Michael 2.0"],["ICL_uranus_en_male_big_boogie_tob","Big Boogie 2.0"],["ICL_uranus_en_male_xavier_tob","Xavier 2.0"],["ICL_uranus_en_male_zayne_tob","Zayne 2.0"],["ICL_uranus_zh_female_kefuwanjun_tob","客服婉君 2.0"],["ICL_uranus_zh_female_yingxiaokefu_v2_tob","营销小楠 2.0"],["ICL_uranus_zh_female_aojiaonvyou_tob","傲娇女友 2.0"],["ICL_uranus_zh_female_aomanjiaosheng_tob","傲慢娇声 2.0"],["ICL_uranus_zh_female_xiemeinvwang_tob","邪魅女王 2.0"],["ICL_uranus_zh_female_bingjiaojiejie_tob","病娇姐姐 2.0"],["ICL_uranus_zh_female_bingjiaomengmei_tob","病娇萌妹 2.0"],["ICL_uranus_zh_female_bingruoshaonv_tob","病弱少女 2.0"],["ICL_uranus_zh_female_chengshuwenrou_tob","成熟温柔 2.0"],["ICL_uranus_zh_female_chengshujiejie_tob","成熟姐姐 2.0"],["ICL_uranus_zh_female_chunzhenshaonv_tob","纯真少女 2.0"],["ICL_uranus_zh_female_chunchenvsheng_tob","纯澈女生 2.0"],["ICL_uranus_zh_female_wumeikeren_tob","妩媚可人 2.0"],["ICL_uranus_zh_female_guaiqiaokeer_tob","乖巧可儿 2.0"],["ICL_uranus_zh_female_heainainai_tob","和蔼奶奶 2.0"],["ICL_uranus_zh_female_huopodiaoman_tob","活泼刁蛮 2.0"],["ICL_uranus_zh_female_huoponvhai_tob","活泼女孩 2.0"],["ICL_uranus_zh_female_jiaohannvwang_tob","娇憨女王 2.0"],["ICL_uranus_zh_female_jiaoruoluoli_tob","娇弱萝莉 2.0"],["ICL_uranus_zh_female_jiaxiaozi_tob","假小子 2.0"],["ICL_uranus_zh_female_jinglingxiangdao_tob","精灵向导 2.0"],["ICL_uranus_zh_female_kailangtingting_tob","开朗婷婷 2.0"],["ICL_uranus_zh_female_kefunvshengwenhecuishou_tob","外呼凌凌 2.0"],["ICL_uranus_zh_female_kaixinxiaohong_tob","开心小鸿 2.0"],["ICL_uranus_zh_female_keainvsheng_tob","可爱女生 2.0"],["ICL_uranus_zh_female_lingdongxinxin_tob","灵动欣欣 2.0"],["ICL_uranus_zh_female_linjuayi_tob","邻居阿姨 2.0"],["ICL_uranus_zh_female_tianmeijiaoqiao_tob","甜美娇俏 2.0"],["ICL_uranus_zh_female_qinglenggaoya_tob","清冷高雅 2.0"],["ICL_uranus_zh_female_lixingyuanzi_tob","理性圆子 2.0"],["ICL_uranus_zh_female_xingganmeihuo_tob","性感魅惑 2.0"],["ICL_uranus_zh_female_nuanxinqianqian_tob","暖心茜茜 2.0"],["ICL_uranus_zh_female_nuanxinxuejie_tob","暖心学姐 2.0"],["ICL_uranus_zh_female_qingtianmeimei_tob","清甜莓莓 2.0"],["ICL_uranus_zh_female_qingtiantaotao_tob","清甜桃桃 2.0"],["ICL_uranus_zh_female_qingxixiaoxue_tob","清晰小雪 2.0"],["ICL_uranus_zh_female_qingxinshaonv_tob","倾心少女 2.0"],["ICL_uranus_zh_female_rouguhunshi_tob","柔骨魂师 2.0"],["ICL_uranus_zh_female_ruanmengtangtang_tob","软萌糖糖 2.0"],["ICL_uranus_zh_female_ruanmengtuanzi_tob","软萌团子 2.0"],["ICL_uranus_zh_female_tianmeihuopo_tob","甜美活泼 2.0"],["ICL_uranus_zh_female_tianmeixiaoju_tob","甜美小橘 2.0"],["ICL_uranus_zh_female_tianmeixiaoyu_tob","甜美小雨 2.0"],["ICL_uranus_zh_female_tiaopigongzhu_tob","调皮公主 2.0"],["ICL_uranus_zh_female_tiexinnvyou_tob","贴心女友 2.0"],["ICL_uranus_zh_female_wenrounvshen_tob","温柔女神 2.0"],["ICL_uranus_zh_female_wenrouwenya_tob","温柔文雅 2.0"],["ICL_uranus_zh_female_zhixinjiejie_tob","知心姐姐 2.0"],["ICL_uranus_zh_female_wumeiyujie_tob","妩媚御姐 2.0"],["ICL_uranus_zh_female_yuanqitianmei_tob","元气甜妹 2.0"],["ICL_uranus_zh_female_xiemeiyujie_tob","邪魅御姐 2.0"],["ICL_uranus_zh_female_xingganyujie_tob","性感御姐 2.0"],["ICL_uranus_zh_female_xiuliqianqian_tob","秀丽倩倩 2.0"],["ICL_uranus_zh_female_tiexinguimi_tob","贴心闺蜜 2.0"],["ICL_uranus_zh_female_tiexinmeimei_tob","贴心妹妹 2.0"],["ICL_uranus_zh_female_wenroubaiyueguang_tob","温柔白月光 2.0"],["ICL_uranus_zh_female_chuliannvyou_tob","初恋女友 2.0"],["ICL_uranus_zh_female_zhixingwenwan_tob","知性温婉 2.0"],["ICL_uranus_zh_male_aoqilingren_tob","傲气凌人 2.0"],["ICL_uranus_zh_male_anrenqinzhu_tob","黯刃秦主 2.0"],["ICL_uranus_zh_male_aojiaogongzi_tob","傲娇公子 2.0"],["ICL_uranus_zh_male_aojiaojingying_tob","傲娇精英 2.0"],["ICL_uranus_zh_male_aomanqingnian_tob","傲慢青年 2.0"],["ICL_uranus_zh_male_aomanshaoye_tob","傲慢少爷 2.0"],["ICL_uranus_zh_male_zhenbiandiyu_tob","枕边低语 2.0"],["ICL_uranus_zh_male_badaoshaoye_tob","霸道少爷 2.0"],["ICL_uranus_zh_male_badaozongcai_tob","霸道总裁 2.0"],["ICL_uranus_zh_male_bingjiaobailian_tob","病娇白莲 2.0"],["ICL_uranus_zh_male_bingjiaodidi_tob","病娇弟弟 2.0"],["ICL_uranus_zh_male_bingjiaogege_tob","病娇哥哥 2.0"],["ICL_uranus_zh_male_bingjiaonanyou_tob","病娇男友 2.0"],["ICL_uranus_zh_male_bingjiaoshaonian_tob","病娇少年 2.0"],["ICL_uranus_zh_male_bingruogongzi_tob","病弱公子 2.0"],["ICL_uranus_zh_male_bingruoshaonian_tob","病弱少年 2.0"],["ICL_uranus_zh_male_bujiqingnian_tob","不羁青年 2.0"],["ICL_uranus_zh_male_chunhoudiyin_tob","醇厚低音 2.0"],["ICL_uranus_zh_male_paoxiaoxiaoge_tob","咆哮小哥 2.0"],["ICL_uranus_zh_male_yangyang_tob","炀炀 2.0"],["ICL_uranus_zh_male_chanruoshaoye_tob","孱弱少爷 2.0"],["ICL_uranus_zh_male_chengshuzongcai_tob","成熟总裁 2.0"],["ICL_uranus_zh_male_chenwenmingzai_tob","沉稳明仔 2.0"],["ICL_uranus_zh_male_qingyisugan_tob","清逸苏感 2.0"],["ICL_uranus_zh_male_chunzhenxuedi_tob","纯真学弟 2.0"],["ICL_uranus_zh_male_cixingnansang_tob","磁性男嗓 2.0"],["ICL_uranus_zh_male_cujingnansheng_tob","醋精男生 2.0"],["ICL_uranus_zh_male_cujingnanyou_tob","醋精男友 2.0"],["ICL_uranus_zh_male_diyinchenyu_tob","低音沉郁 2.0"],["ICL_uranus_zh_male_fengfashaonian_tob","风发少年 2.0"],["ICL_uranus_zh_male_ruyagongzi_tob","儒雅公子 2.0"],["ICL_uranus_zh_male_fuheigongzi_tob","腹黑公子 2.0"],["ICL_uranus_zh_male_ganjingshaonian_tob","干净少年 2.0"],["ICL_uranus_zh_male_gaolengzongcai_tob","高冷总裁 2.0"],["ICL_uranus_zh_male_guaogongzi_tob","孤傲公子 2.0"],["ICL_uranus_zh_male_gugaogongzi_tob","孤高公子 2.0"],["ICL_uranus_zh_male_guiyishenmi_tob","诡异神秘 2.0"],["ICL_uranus_zh_male_guzhibingjiao_tob","固执病娇 2.0"],["ICL_uranus_zh_male_hanhoudunshi_tob","憨厚敦实 2.0"],["ICL_uranus_zh_male_huoliqingnian_tob","活力青年 2.0"],["ICL_uranus_zh_male_huoponanyou_tob","活泼男友 2.0"],["ICL_uranus_zh_male_huoposhuanglang_tob","活泼爽朗 2.0"],["ICL_uranus_zh_male_huzishushu_tob","胡子叔叔 2.0"],["ICL_uranus_zh_male_jijiazhineng_tob","机甲智能 2.0"],["ICL_uranus_zh_male_jingyingqingnian_tob","精英青年 2.0"],["ICL_uranus_zh_male_junyigongzi_tob","俊逸公子 2.0"],["ICL_uranus_zh_male_kailangqingkuai_tob","开朗轻快 2.0"],["ICL_uranus_zh_male_kailangqingnian_tob","开朗青年 2.0"],["ICL_uranus_zh_male_lanyincaohunshi_tob","蓝银草魂师 2.0"],["ICL_uranus_zh_male_lengaozongcai_tob","冷傲总裁 2.0"],["ICL_uranus_zh_male_lengdanshuli_tob","冷淡疏离 2.0"],["ICL_uranus_zh_male_lengjungaozhi_tob","冷峻高智 2.0"],["ICL_uranus_zh_male_lengjunshangsi_tob","冷峻上司 2.0"],["ICL_uranus_zh_male_lengkugege_tob","冷酷哥哥 2.0"],["ICL_uranus_zh_male_lenglianxiongzhang_tob","冷脸兄长 2.0"],["ICL_uranus_zh_male_lenglianxueba_tob","冷脸学霸 2.0"],["ICL_uranus_zh_male_lengmonanyou_tob","冷漠男友 2.0"],["ICL_uranus_zh_male_lengmoxiongzhang_tob","冷漠兄长 2.0"],["ICL_uranus_zh_male_lingyunqingnian_tob","凌云青年 2.0"],["ICL_uranus_zh_male_qinglengjingui_tob","清冷矜贵 2.0"],["ICL_uranus_zh_male_lvchaxiaoge_tob","绿茶小哥 2.0"],["ICL_uranus_zh_male_mengdongqingnian_tob","懵懂青年 2.0"],["ICL_uranus_zh_male_menyoupingxiaoge_tob","闷油瓶小哥 2.0"],["ICL_uranus_zh_male_xiaozhangxiaoge_tob","嚣张小哥 2.0"],["ICL_uranus_zh_male_nianrennanyou_tob","粘人男友 2.0"],["ICL_uranus_zh_male_neiliancaijun_tob","内敛才俊 2.0"],["ICL_uranus_zh_male_nuanxintitie_tob","暖心体贴 2.0"],["ICL_uranus_zh_male_pianpiangongzi_tob","翩翩公子 2.0"],["ICL_uranus_zh_male_chenwenyouya_tob","沉稳优雅 2.0"],["ICL_uranus_zh_male_qingsexiaosheng_tob","青涩小生 2.0"],["ICL_uranus_zh_male_qingseqingnian_tob","青涩青年 2.0"],["ICL_uranus_zh_male_qingshuangshaonian_tob","清爽少年 2.0"],["ICL_uranus_zh_male_qingxinbobo_tob","清新波波 2.0"],["ICL_uranus_zh_male_qinqieqingnian_tob","亲切青年 2.0"],["ICL_uranus_zh_male_qinqiexiaozhuo_tob","亲切小卓 2.0"],["ICL_uranus_zh_male_qinglangwenrun_tob","清朗温润 2.0"],["ICL_uranus_zh_male_rexueshaonian_tob","热血少年 2.0"],["ICL_uranus_zh_male_ruyacaijun_tob","儒雅才俊 2.0"],["ICL_uranus_zh_male_ruyajunzi_tob","儒雅君子 2.0"],["ICL_uranus_zh_male_ruyazongcai_tob","儒雅总裁 2.0"],["ICL_uranus_zh_male_sajiaonansheng_tob","撒娇男生 2.0"],["ICL_uranus_zh_male_sajiaonanyou_tob","撒娇男友 2.0"],["ICL_uranus_zh_male_sajiaonianren_tob","撒娇粘人 2.0"],["ICL_uranus_zh_male_satuoqingnian_tob","洒脱青年 2.0"],["ICL_uranus_zh_male_shaonianjiangjun_tob","少年将军 2.0"],["ICL_uranus_zh_male_shenchenzongcai_tob","深沉总裁 2.0"],["ICL_uranus_zh_male_jilingxiaohuo_tob","机灵小伙 2.0"],["ICL_uranus_zh_male_shenmifashi_tob","神秘法师 2.0"],["ICL_uranus_zh_male_shuaizhenxiaohuo_tob","率真小伙 2.0"],["ICL_uranus_zh_male_shuanglangxiaoyang_tob","爽朗小阳 2.0"],["ICL_uranus_zh_male_dichenqianquan_tob","低沉缱绻 2.0"],["ICL_uranus_zh_male_siwenqingnian_tob","斯文青年 2.0"],["ICL_uranus_zh_male_tianxinanyou_tob","甜系男友 2.0"],["ICL_uranus_zh_male_tiexinnanyou_tob","贴心男友 2.0"],["ICL_uranus_zh_male_wenrounantongzhuo_tob","温柔男同桌 2.0"],["ICL_uranus_zh_male_wenrounanyou_tob","温柔男友 2.0"],["ICL_uranus_zh_male_wenrouxuezhang_tob","温柔学长 2.0"],["ICL_uranus_zh_male_wenrunxuezhe_tob","温润学者 2.0"],["ICL_uranus_zh_male_wenshunshaonian_tob","温顺少年 2.0"],["ICL_uranus_zh_male_guayanxiaoge_tob","寡言小哥 2.0"],["ICL_uranus_zh_male_xiaohouye_tob","小侯爷 2.0"],["ICL_uranus_zh_male_naiqixiaosheng_tob","奶气小生 2.0"],["ICL_uranus_zh_male_xiaosasuixing_tob","潇洒随性 2.0"],["ICL_uranus_zh_male_wenrouneilian_tob","温柔内敛 2.0"],["ICL_uranus_zh_male_xuebanantongzhuo_tob","学霸男同桌 2.0"],["ICL_uranus_zh_male_xuebatongzhuo_tob","学霸同桌 2.0"],["ICL_uranus_zh_male_yangguangyangyang_tob","阳光洋洋 2.0"],["ICL_uranus_zh_male_wennuanshaonian_tob","温暖少年 2.0"],["ICL_uranus_zh_male_yiqishaonian_tob","意气少年 2.0"],["ICL_uranus_zh_male_younidashu_tob","油腻大叔 2.0"],["ICL_uranus_zh_male_youmodaye_tob","幽默大爷 2.0"],["ICL_uranus_zh_male_youmoshushu_tob","幽默叔叔 2.0"],["ICL_uranus_zh_male_youroubangzhu_tob","优柔帮主 2.0"],["ICL_uranus_zh_male_yourougongzi_tob","优柔公子 2.0"],["ICL_uranus_zh_male_yuanqishaonian_tob","元气少年 2.0"],["ICL_uranus_zh_male_zhangjianjunzi_tob","仗剑君子 2.0"],["ICL_uranus_zh_male_zhangjianxiake_tob","仗剑侠客 2.0"],["ICL_uranus_zh_male_zhengzhiqingnian_tob","正直青年 2.0"],["ICL_uranus_zh_male_zhishuaiqingnian_tob","直率青年 2.0"],["ICL_uranus_zh_male_zhongerqingnian_tob","中二青年 2.0"],["ICL_uranus_zh_male_zifuqingnian_tob","自负青年 2.0"],["ICL_uranus_zh_male_zixinqingnian_tob","自信青年 2.0"],["ICL_uranus_zh_male_tiancaitongzhuo_tob","天才同桌 2.0"],["ICL_uranus_zh_male_qingxinmumu_tob","清新沐沐 2.0"],["ICL_uranus_zh_female_wenwanshanshan_tob","温婉珊珊 2.0"],["ICL_uranus_zh_female_reqingaina_tob","热情艾娜 2.0"],["ICL_uranus_zh_male_shuanglangshaonian_tob","爽朗少年 2.0"],["ICL_uranus_zh_female_qingyingduoduo_tob","轻盈朵朵 2.0"],["id_female_cesna_uranus_bigtts","Cesna"],["id_male_ikbal_uranus_bigtts","Ikbal"],["vi_female_f01507b_uranus_bigtts","Hannah"],["es_male_mariano_uranus_bigtts","Mariano"],["es_female_romina_uranus_bigtts","Romina"],["ms_male_hazeem_uranus_bigtts","Hazeem"],["ms_female_qis_uranus_bigtts","Qis"],["th_male_angpao_uranus_bigtts","Angpao"],["th_female_elle_uranus_bigtts","Elle"],["th_female_cake_uranus_bigtts","Cake"],["th_male_paran_uranus_bigtts","Paran"],["id_female_prisma_uranus_bigtts","Prisma"],["en_male_ryan_uranus_bigtts","Ryan"],["ja_male_yusuke_uranus_bigtts","Yusuke"],["mx_male_migu_uranus_bigtts","Migu"],["it_male_luca_uranus_bigtts","Luca"],["it_male_enzo2_uranus_bigtts","Enzo2"],["es_male_angel_uranus_bigtts","Angel"],["es_male_francisc_uranus_bigtts","Francisc"],["ar_female_dina_uranus_bigtts","Dina"],["ar_female_fatma_uranus_bigtts","Fatma"],["ar_male_youssef_uranus_bigtts","Youssef"],["de_female_bv081_uranus_bigtts","Stella"],["de_male_sven_uranus_bigtts","Sven"],["en_male_alberto_uranus_bigtts","Alberto"],["en_male_alex_uranus_bigtts","Alex"],["en_female_allison_uranus_bigtts","Allison"],["en_male_bill_jones_corey_uranus_bigtts","Bill"],["en_male_brad_pitt_p1_uranus_bigtts","Brad_Pitt"],["en_female_brittney_uranus_bigtts","Brittney"],["en_female_brittney_pimintel_uranus_bigtts","Zoe"],["en_male_bruce_uranus_bigtts","Adrian"],["en_male_chandler_p1_uranus_bigtts","Leo"],["en_male_cowboy_john_b_uranus_bigtts","John"],["en_male_david_uranus_bigtts","David"],["en_male_diyuwenrounan_uranus_bigtts","Julian"],["en_male_godfather_uranus_bigtts","Godfather"],["en_male_gollum_uranus_bigtts","Gollum"],["en_male_hades_uranus_bigtts","Beau"],["en_female_hayley_uranus_bigtts","Hayley"],["en_male_jamie_uranus_bigtts","Jamie"],["en_female_jane_uranus_bigtts","Jane"],["en_female_jenny_uranus_bigtts","Jenny"],["en_male_jidongchuanjiaoshi_uranus_bigtts","Blaze"],["en_male_jimmy_uranus_bigtts","Jimmy"],["en_female_joanne_uranus_bigtts","Joanne"],["en_male_joker_uranus_bigtts","Joker"],["en_male_josh_uranus_bigtts","Josh"],["en_male_josh_coery_uranus_bigtts","Josiah"],["en_male_kevin_uranus_bigtts","Kevin"],["en_male_knightley_uranus_bigtts","Knightley"],["en_female_lana_del_rey_kelley_d_p1_uranus_bigtts","Lynn"],["en_female_lana_del_rey_parky_s_p1_uranus_bigtts","Ivy"],["en_male_marcus_uranus_bigtts","Marcus"],["en_female_mel_uranus_bigtts","Mel"],["en_male_michael_uranus_bigtts","Hank"],["en_male_michael_kevin_uranus_bigtts","Michael_Kevin"],["en_female_myra_uranus_bigtts","Myra"],["en_female_myra_cmb_uranus_bigtts","Sunny"],["en_female_nadia_uranus_bigtts","Blair"],["en_female_natasha_uranus_bigtts","Natasha"],["en_female_rachel_p1_uranus_bigtts","Rachel"],["en_male_ronald_uranus_bigtts","Ronald"],["en_male_russell_uranus_bigtts","Russell"],["en_female_scarlet_p1_uranus_bigtts","Scarlet"],["en_female_sharron_uranus_bigtts","Sharron"],["en_male_simba_p1_uranus_bigtts","Simba"],["en_female_skye_uranus_bigtts","Skye"],["en_male_tom_hiddleston_p1_uranus_bigtts","Tom"],["en_male_valentino_uranus_bigtts","Valentino"],["en_male_valentino_corey_uranus_bigtts","Clark"],["en_female_wenrouzhishijieshuonv_uranus_bigtts","Megan"],["en_female_xinwenjieshuonv_uranus_bigtts","Kayla"],["en_male_yangguangjieshuonan_uranus_bigtts","Dylan"],["en_female_zendaya_p1_uranus_bigtts","Zendaya"],["es_female_bv084_uranus_bigtts","Gracie"],["es_male_dani_uranus_bigtts","Dani"],["es_male_guillem_uranus_bigtts","Guillem"],["es_female_ht_mx_f6_uranus_bigtts","Marisol"],["fr_female_fr_bv078_uranus_bigtts","Simone"],["fr_female_fr_f47_uranus_bigtts","Camille"],["fr_male_fr_m29_uranus_bigtts","Maurice"],["fr_male_usseau_uranus_bigtts","Usseau"],["id_male_bv160_uranus_bigtts","Rocco"],["id_male_bv160dialogue_uranus_bigtts","Jude"],["id_male_bv160narration_uranus_bigtts","Hugo"],["id_female_bv161_uranus_bigtts","Clara"],["id_female_bv161dialogue_uranus_bigtts","Sylvia"],["id_female_bv161narration_uranus_bigtts","Celeste"],["id_female_bv164_uranus_bigtts","Crew"],["id_male_bv164dialogue_uranus_bigtts","Elian"],["id_male_bv164narration_uranus_bigtts","Ronan"],["id_female_f20_uranus_bigtts","Chloe"],["id_male_han_uranus_bigtts","Han"],["id_male_m08_uranus_bigtts","Kyle"],["id_female_phulia_uranus_bigtts","Phulia"],["ja_female_bv024_uranus_bigtts","Bonnie"],["ja_female_bv520_uranus_bigtts","Poppy"],["ja_female_bv521_uranus_bigtts","Aoi"],["ja_female_bv522_uranus_bigtts","Hana"],["ja_female_bv523_uranus_bigtts","Lily"],["ja_male_bv524_uranus_bigtts","Ken"],["ja_female_minimi_uranus_bigtts","Minimi"],["ja_female_shirou_uranus_bigtts","Shirou"],["ko_male_bv545_uranus_bigtts","Jay"],["ko_female_bv546_uranus_bigtts","Momo"],["ko_male_m03_uranus_bigtts","Minho"],["ko_male_shane_uranus_bigtts","Shane"],["ms_male_ham_uranus_bigtts","Ham"],["ms_male_naim_uranus_bigtts","Naim"],["mx_female_bv065_uranus_bigtts","Irene"],["mx_male_bv165dialogue_uranus_bigtts","Diego"],["mx_male_bv165narrator_uranus_bigtts","Marcos"],["mx_female_bv166dialogue_uranus_bigtts","Lucy"],["mx_female_bv166emotion_uranus_bigtts","Rosa"],["mx_female_bv166narrator_uranus_bigtts","Freya"],["mx_male_felipe_uranus_bigtts","Felipe"],["mx_male_ht_mx_m012_uranus_bigtts","Derek"],["mx_female_leslie_uranus_bigtts","Leslie"],["mx_male_marcelo_uranus_bigtts","Marcelo"],["pt_male_bv172_uranus_bigtts","Sam"],["pt_male_bv172dialogue_uranus_bigtts","Walter"],["pt_male_bv172emotion_uranus_bigtts","Vincent"],["pt_male_bv172narrator_uranus_bigtts","Miles"],["pt_female_bv173_uranus_bigtts","Diana"],["pt_female_bv173dialogue_uranus_bigtts","Elena"],["pt_female_bv173emotion_uranus_bigtts","Lola"],["pt_female_bv173narrator_uranus_bigtts","Emma"],["pt_female_bv530_uranus_bigtts","Sofia"],["pt_male_bv531_uranus_bigtts","Arthur"],["pt_female_mari_uranus_bigtts","Mari"],["pt_male_martins_uranus_bigtts","Toby"],["pt_male_rael_uranus_bigtts","Rael"],["ru_female_af07_uranus_bigtts","Amelia"],["ru_female_irinae_uranus_bigtts","Irinae"],["ru_male_pavel_uranus_bigtts","Pavel"],["ru_female_sophie_uranus_bigtts","Ksenia"],["ru_male_vlad_uranus_bigtts","Silas"],["th_female_bv568_angry_uranus_bigtts","Valeria"],["th_female_bv568_fear_uranus_bigtts","Iris"],["th_female_bv568_happy_uranus_bigtts","Zara"],["th_female_bv568_hate_uranus_bigtts","Valentina"],["th_female_bv568_neutral_uranus_bigtts","Mildred"],["th_female_bv568_sad_uranus_bigtts","Lydia"],["th_female_bv568_suprise_uranus_bigtts","Phoebe"],["tl_female_annika_uranus_bigtts","Annika"],["tl_male_ed_uranus_bigtts","Ed"],["tl_female_hervie_uranus_bigtts","Hervie"],["vi_female_hong_uranus_bigtts","Hong"],["vi_female_ling_uranus_bigtts","Ling"],["vi_female_linh_uranus_bigtts","Linh"],["vi_female_partner_uranus_bigtts","Partner"],["vi_female_ruan_uranus_bigtts","Ruan"],["vi_female_wu_uranus_bigtts","Wu"],["vi_male_wumg_uranus_bigtts","Wumg"],["it_male_enzo_uranus_bigtts","Enzo"]]}},"mimo":{"models":[["mimo-v2.5-tts","mimo-v2.5-tts"],["mimo-v2.5-tts-voicedesign","mimo-v2.5-tts-voicedesign"],["mimo-v2.5-tts-voiceclone","mimo-v2.5-tts-voiceclone"]],"voices":{"mimo-v2.5-tts":[["mimo_default","mimo_default"],["冰糖","冰糖"],["茉莉","茉莉"],["苏打","苏打"],["白桦","白桦"],["Mia","Mia"],["Chloe","Chloe"],["Milo","Milo"],["Dean","Dean"]],"mimo-v2.5-tts-voicedesign":[],"mimo-v2.5-tts-voiceclone":[]}},"gpt_sovits":{"models":[],"voices":{}},"compatible":{"models":[["gpt-4o-mini-tts","gpt-4o-mini-tts"],["gpt-4o-mini-tts-2025-12-15","gpt-4o-mini-tts-2025-12-15"],["gpt-4o-mini-tts-2025-03-20","gpt-4o-mini-tts-2025-03-20"],["tts-1","tts-1"],["tts-1-hd","tts-1-hd"]],"voices":{"gpt-4o-mini-tts":[],"gpt-4o-mini-tts-2025-12-15":[],"gpt-4o-mini-tts-2025-03-20":[],"tts-1":[["alloy","alloy"],["ash","ash"],["coral","coral"],["echo","echo"],["fable","fable"],["onyx","onyx"],["nova","nova"],["sage","sage"],["shimmer","shimmer"]],"tts-1-hd":[["alloy","alloy"],["ash","ash"],["coral","coral"],["echo","echo"],["fable","fable"],["onyx","onyx"],["nova","nova"],["sage","sage"],["shimmer","shimmer"]]}},"tencenthub":{"models":[["minimax-speech-2.8-turbo","minimax-speech-2.8-turbo"],["speech-2.8-hd","speech-2.8-hd"],["speech-2.8-turbo","speech-2.8-turbo"],["speech-2.6-hd","speech-2.6-hd"],["speech-2.6-turbo","speech-2.6-turbo"],["speech-02-hd","speech-02-hd"],["speech-02-turbo","speech-02-turbo"],["speech-01-hd","speech-01-hd"],["speech-01-turbo","speech-01-turbo"],["MiniMax/speech-02-hd","MiniMax/speech-02-hd"],["MiniMax/speech-02-turbo","MiniMax/speech-02-turbo"],["MiniMax/speech-2.8-hd","MiniMax/speech-2.8-hd"],["MiniMax/speech-2.8-turbo","MiniMax/speech-2.8-turbo"],["gpt-4o-mini-tts","gpt-4o-mini-tts"],["gpt-4o-mini-tts-2025-12-15","gpt-4o-mini-tts-2025-12-15"],["gpt-4o-mini-tts-2025-03-20","gpt-4o-mini-tts-2025-03-20"],["tts-1","tts-1"],["tts-1-hd","tts-1-hd"]],"voices":{"minimax-speech-2.8-turbo":[["hinata-tencent","雏田(腾讯云克隆)"],["Chinese_wenrounvxing","治愈博主"],["Chinese_huolishaonv","元气少女"],["Chinese_worker_female","班味女社畜"],["Chinese_patitent_teacher","温柔女教师"],["Chinese (Mandarin)_Mature_Woman","傲娇御姐"],["Arrogant_Miss","嚣张小姐"],["Chinese (Mandarin)_HK_Flight_Attendant","港普空姐"],["Chinese (Mandarin)_Warm_Bestie","温暖闺蜜"],["Chinese (Mandarin)_Sweet_Lady","甜美女声"],["Chinese_sweet_girl_nv1","甜美少女"],["Chinese_news_anchor_nv1","新闻主播"],["Chinese_crisp_podcaster_nv1","清爽女声"],["moss_audio_3dee3d0c-7ce6-11f0-8ff8-2a857e2646d2","Wary Willow"],["moss_audio_aaa1346a-7ce7-11f0-8e61-2e6e3c7ee85d","Grounded Grace"],["Chinese (Mandarin)_Warm_Girl","温暖少女"],["Chinese (Mandarin)_Cute_Spirit","憨憨萌兽"],["Chinese (Mandarin)_Gentle_Senior","温柔学姐"],["Chinese (Mandarin)_Crisp_Girl","清脆少女"],["Chinese (Mandarin)_Soft_Girl","软软女孩"],["Chinese (Mandarin)_IntellectualGirl","智性少女"],["Chinese (Mandarin)_Warm_HeartedGirl","热心女孩"],["Chinese (Mandarin)_Laid_BackGirl","松弛女声"],["Chinese (Mandarin)_ExplorativeGirl","漫游少女"],["Chinese (Mandarin)_BashfulGirl","腼腆女孩"]],"speech-2.8-hd":[],"speech-2.8-turbo":[],"speech-2.6-hd":[],"speech-2.6-turbo":[],"speech-02-hd":[],"speech-02-turbo":[],"speech-01-hd":[],"speech-01-turbo":[],"MiniMax/speech-02-hd":[],"MiniMax/speech-02-turbo":[],"MiniMax/speech-2.8-hd":[],"MiniMax/speech-2.8-turbo":[],"gpt-4o-mini-tts":[],"gpt-4o-mini-tts-2025-12-15":[],"gpt-4o-mini-tts-2025-03-20":[],"tts-1":[],"tts-1-hd":[]}}};
  var VOICE_REFERENCES = {"ref-sample-1":{"name":"音色素材 1","file":"reference_audio/sample-1.wav","text":"今天天气不错，我打算去公园走走。路上遇到一位老朋友，我们聊了很久，还一起喝了杯咖啡。"},"ref-sample-2":{"name":"音色素材 2","file":"reference_audio/sample-2.wav","text":"今天天气不错，我打算去公园走走。路上遇到一位老朋友，我们聊了很久，还一起喝了杯咖啡。"},"ref-sample-3":{"name":"音色素材 3","file":"reference_audio/sample-3.wav","text":"今天天气不错，我打算去公园走走。路上遇到一位老朋友，我们聊了很久，还一起喝了杯咖啡。"},"ref-sample-4":{"name":"音色素材 4","file":"reference_audio/sample-4.wav","text":"今天天气不错，我打算去公园走走。路上遇到一位老朋友，我们聊了很久，还一起喝了杯咖啡。"},"ref-sample-5":{"name":"音色素材 5","file":"reference_audio/sample-5.wav","text":"今天天气不错，我打算去公园走走。路上遇到一位老朋友，我们聊了很久，还一起喝了杯咖啡。"},"ref-sample-6":{"name":"音色素材 6","file":"reference_audio/sample-6.wav","text":"今天天气不错，我打算去公园走走。路上遇到一位老朋友，我们聊了很久，还一起喝了杯咖啡。"},"ref-sample-7":{"name":"音色素材 7","file":"reference_audio/sample-7.wav","text":"今天天气不错，我打算去公园走走。路上遇到一位老朋友，我们聊了很久，还一起喝了杯咖啡。"},"ref-hinata-shaonv":{"name":"日向雏田·少女（中文）","file":"reference_audio/hinata-zh-shaonv.wav","text":"今天天气不错，我打算去公园走走。路上遇到一位老朋友，我们聊了很久，还一起喝了杯咖啡。"}};

  function voiceStudioStatus(text, isError) {
    var el = $("voice-status");
    if (!el) { return; }
    el.textContent = text || "";
    el.className = "config-save-status" + (isError ? " is-error" : "");
  }

  function voiceStudioFormStatus(id, text, isError) {
    var el = $(id);
    if (!el) { return; }
    el.textContent = text || "";
    el.classList.toggle("is-error", !!isError);
  }

  function voiceStudioSetOptions(select, pairs, selected) {
    if (!select) { return; }
    select.textContent = "";
    var placeholder = select.getAttribute("data-placeholder");
    if (placeholder) {
      var empty = document.createElement("option");
      empty.value = "";
      empty.textContent = placeholder;
      select.appendChild(empty);
    }
    var seen = {};
    for (var i = 0; i < pairs.length; i += 1) {
      if (seen[pairs[i][0]]) { continue; }
      seen[pairs[i][0]] = true;
      var opt = document.createElement("option");
      opt.value = pairs[i][0];
      opt.textContent = pairs[i][1] || pairs[i][0];
      select.appendChild(opt);
    }
    if (selected && !seen[selected]) {
      var custom = document.createElement("option");
      custom.value = selected;
      custom.textContent = selected;
      select.appendChild(custom);
    }
    select.value = selected || (placeholder ? "" : (pairs.length ? pairs[0][0] : ""));
  }

  /* ── 三级树状态：服务商 → 模型 → 音色，全部存在 providers_json ── */
  var voiceStudioLoading = false;
  var voiceAutosaveTimer = null;
  var voiceAutosaveInFlight = null;
  var voicePreviewBusy = false;
  var voicePreviewToken = null;
  var voiceStudioHidden = { response_format: "wav", speed: 1 };
  var voiceStudioRealKey = "";
  var voiceLocalEditingId = "";
  var voiceTree = { providers: [] };
  var voiceRoute = { provider: "", model: "", voice: "" };
  var botVoiceRoutes = {};
  var botVoiceRouteDrafts = {};
  var botVoiceSaveQueue = Promise.resolve();
  var botVoiceEditVersion = 0;
  var botVoiceRoutesLoading = false;
  var voiceStudioReady = Promise.resolve();
  var voicePreviewGeneration = 0;
  var voiceLastSyncedRoute = null;

  function voiceStudioClearPreview() {
    voicePreviewGeneration += 1;
    if (voicePreviewToken && !voicePreviewToken.cancelled) {
      voicePreviewToken.cancelled = true;
      if (voicePreviewToken.jobId) {
        try {
          enqueueAction("llm_job_cancel", { job_id: voicePreviewToken.jobId }).catch(function () {});
        } catch (e) {}
      }
    }
    voicePreviewToken = null;
    var player = $("voice-player");
    var wrap = $("voice-player-wrap");
    if (player) {
      try { player.pause(); player.removeAttribute("src"); player.load(); } catch (e) {}
    }
    if (wrap) { wrap.hidden = true; }
  }

  function voiceStudioMaskKey(key) {
    var raw = String(key || "");
    if (!raw) { return ""; }
    if (raw.length <= 8) { return raw.charAt(0) + "…" + raw.charAt(raw.length - 1); }
    return raw.slice(0, 4) + "*".repeat(Math.min(12, raw.length - 8)) + raw.slice(-4);
  }

  function voiceTreeProvider(id) {
    var want = id || voiceRoute.provider;
    var list = voiceTree.providers || [];
    for (var i = 0; i < list.length; i += 1) { if (list[i].id === want) { return list[i]; } }
    return list.length ? list[0] : null;
  }

  function voiceTreeModel(provider, id) {
    var p = provider || voiceTreeProvider();
    var models = (p && p.models) || [];
    var want = id || voiceRoute.model;
    for (var i = 0; i < models.length; i += 1) { if (models[i].id === want) { return models[i]; } }
    return models.length ? models[0] : null;
  }

  function voiceTreeVoice(model, id) {
    var m = model || voiceTreeModel();
    var voices = (m && m.voices) || [];
    var want = id || voiceRoute.voice;
    for (var i = 0; i < voices.length; i += 1) { if (voices[i].id === want) { return voices[i]; } }
    return voices.length ? voices[0] : null;
  }

  function voiceStudioRefreshProviderOptions() {
    var pairs = (voiceTree.providers || []).map(function (p) {
      var label = p.name || (VOICE_PRESETS[p.kind] && VOICE_PRESETS[p.kind].label) || p.id;
      return [p.id, label];
    });
    voiceStudioSetOptions($("voice-provider-select"), pairs, voiceRoute.provider);
    var addPairs = VOICE_PROVIDER_OPTIONS.filter(function (item) {
      return !!VOICE_PRESETS[item[0]];
    });
    voiceStudioSetOptions($("voice-provider-add-select"), addPairs, "");
  }

  function voiceStudioRefreshModelOptions() {
    var p = voiceTreeProvider();
    var models = (p && p.models) || [];
    var pairs = models.map(function (m) { return [m.id, m.name || m.id]; });
    voiceStudioSetOptions($("voice-model-select"), pairs, voiceRoute.model);
    var addModels = p ? ((VOICE_CATALOG[p.kind] || {}).models || []) : [];
    var presentModels = {};
    models.forEach(function (item) { presentModels[item.id] = true; });
    addModels = addModels.filter(function (item) { return !presentModels[item[0]]; });
    voiceStudioSetOptions($("voice-model-add-select"), addModels, "");
  }

  function voiceStudioRefreshVoiceOptions() {
    var p = voiceTreeProvider();
    var m = voiceTreeModel();
    var pairs = ((m && m.voices) || []).map(function (v) { return [v.id, v.name || v.id]; });
    voiceStudioSetOptions($("voice-select"), pairs, voiceRoute.voice);
    var catalog = (p && VOICE_CATALOG[p.kind]) || {};
    var defaults = (catalog.voices && m && catalog.voices[m.id]) || [];
    var current = {};
    pairs.forEach(function (pair) { current[pair[0]] = true; });
    var addPairs = defaults.filter(function (pair) { return !current[pair[0]]; });
    voiceStudioSetOptions($("voice-voice-add-select"), addPairs, "");
    var hasModel = !!m;
    $("voice-catalog-add").disabled = !hasModel || !addPairs.length;
    $("voice-add").disabled = !hasModel;
    $("voice-add-local").disabled = !hasModel || !p || p.kind !== "siliconflow";
  }

  function voiceStudioAskDelete(title, detail, onDelete) {
    var overlay = $("confirm-overlay");
    if (!overlay) { voiceStudioStatus("确认窗口不可用，未执行删除。", true); return; }
    // 通用确认窗口在 boot() 初始化；语音页可能先于 boot() 被打开。
    // 这里直接绑定确认/取消，确保按钮不是只打开弹窗却无法实际删除。
    var ok = $("confirm-ok");
    var cancel = $("confirm-cancel");
    $("confirm-title").textContent = title;
    $("confirm-detail").textContent = detail;
    ok.textContent = "确认删除";
    confirmAction = onDelete;
    ok.onclick = function () {
      var action = confirmAction;
      closeConfirm();
      if (action) { action(); }
    };
    cancel.onclick = closeConfirm;
    overlay.onclick = function (event) { if (event.target === overlay) { closeConfirm(); } };
    overlay.hidden = false;
    ok.focus();
  }

  function voiceStudioUniqueProviderId(kind) {
    var base = kind + "_" + Date.now().toString(36);
    var id = base, suffix = 2;
    while ((voiceTree.providers || []).some(function (p) { return p.id === id; })) {
      id = base + "_" + suffix++;
    }
    return id;
  }

  function voiceStudioSyncAll() {
    var p = voiceTreeProvider();
    var m = voiceTreeModel();
    var v = voiceTreeVoice();
    var nextRoute = {
      provider: p ? p.id : "",
      model: m ? m.id : "",
      voice: v ? v.id : ""
    };
    if (voiceLastSyncedRoute && (
      voiceLastSyncedRoute.provider !== nextRoute.provider
      || voiceLastSyncedRoute.model !== nextRoute.model
      || voiceLastSyncedRoute.voice !== nextRoute.voice
    )) {
      voiceStudioClearPreview();
    }
    voiceLastSyncedRoute = nextRoute;
    voiceRoute.provider = nextRoute.provider;
    voiceRoute.model = nextRoute.model;
    voiceRoute.voice = nextRoute.voice;
    voiceStudioRefreshProviderOptions();
    voiceStudioRefreshModelOptions();
    voiceStudioRefreshVoiceOptions();
    $("voice-service-name").value = p ? (p.name || "") : "";
    voiceStudioRealKey = p ? (p.api_key || "") : "";
    var keyField = $("voice-api-key");
    keyField.value = document.activeElement === keyField ? voiceStudioRealKey : voiceStudioMaskKey(voiceStudioRealKey);
    $("voice-name-input").value = v ? (v.name || "") : "";
    $("voice-id-input").value = v ? (v.id || "") : "";
    $("voice-remote-name").value = "";
    $("voice-remote-id").value = "";
    $("voice-local-name").value = "";
    $("voice-reference-file").value = v ? (v.reference_file || "") : "";
    $("voice-reference-text").value = v ? (v.reference_text || "") : "";
    voiceStudioRefreshLabels();
    voiceStudioShowLocalCreate(!!(p && p.kind === "siliconflow"));
    voiceStudioSetCurrentEnabled(!!v);
  }

  function voiceStudioSetCurrentEnabled(enabled) {
    var card = $("voice-current-card");
    if (card) { card.hidden = !enabled; }
    ["voice-recreate", "voice-remove"].forEach(function (id) {
      var button = $(id); if (button) { button.disabled = !enabled; }
    });
  }

  function voiceStudioShowLocalCreate(show) {
    var local = $("voice-local-create");
    var manualField = $("voice-manual-field");
    var remote = $("voice-remote-create");
    var hasModel = !!voiceTreeModel();
    if (local) { local.hidden = !(show && hasModel); }
    if (remote) { remote.hidden = !hasModel; }
    if (manualField) { manualField.hidden = !hasModel; }
  }


  function voiceStudioRefreshLabels() {
    var p = voiceTreeProvider();
    var m = voiceTreeModel();
    voiceStudioStatus("服务商 " + (voiceTree.providers || []).length + " 个 · 模型 "
      + ((p && p.models) || []).length + " 个 · 当前模型音色 "
      + ((m && m.voices) || []).length + " 个");
  }

  function voiceStudioRememberProvider() {
    var p = voiceTreeProvider();
    if (!p) { return; }
    p.name = $("voice-service-name").value.trim() || p.name;
    p.api_key = voiceStudioRealKey;
  }

  function voiceStudioRememberModel() {
    return;
  }

  function voiceStudioRememberVoice() {
    var v = voiceTreeVoice();
    if (!v) { return; }
    v.name = $("voice-name-input").value.trim() || v.name;
    var id = $("voice-id-input").value.trim();
    if (!id) {
      // 2027-01-02 V-06：空 ID 不回写，保持原 ID（界面在失焦时恢复显示并提示）。
      voiceRoute.voice = v.id;
      return;
    }
    if (id !== v.id) {
      var m = voiceTreeModel();
      var duplicated = ((m && m.voices) || []).some(function (item) {
        return item && item !== v && item.id === id;
      });
      if (duplicated) {
        // 重复 ID 不写入，保持旧 ID，避免同模型下出现两个同 ID 音色。
        voiceRoute.voice = v.id;
        return;
      }
      v.id = id;
    }
    voiceRoute.voice = v.id;
  }

  function isCompleteBotVoiceRoute(route) {
    return !!(route && route.provider && route.model && route.voice);
  }

  // 2027-01-02 V-04：与后端 _bot_voice_routes_status 同口径——
  //   路由在服务商树中存在、对应该服务商/模型/音色，且服务商有 Key 与接口地址。
  function isConfiguredBotVoiceRoute(route) {
    if (!isCompleteBotVoiceRoute(route)) { return false; }
    var providers = (voiceTree && voiceTree.providers) || [];
    var provider = providers.filter(function (item) {
      return item && item.id === route.provider;
    })[0];
    if (!provider) { return false; }
    if (!String(provider.api_key || "").trim() || !String(provider.endpoint || "").trim()) { return false; }
    var model = (provider.models || []).filter(function (item) {
      return item && item.id === route.model;
    })[0];
    if (!model) { return false; }
    return (model.voices || []).some(function (item) {
      return item && item.id === route.voice;
    });
  }

  function setBotVoiceRouteControlsDisabled(disabled) {
    var root = $("bot-voice-usage-rows");
    if (!root) { return; }
    Array.prototype.forEach.call(root.querySelectorAll("select"), function (select) {
      select.disabled = !!disabled;
    });
  }

  function saveBotVoiceRoutes() {
    botVoiceSaveQueue = botVoiceSaveQueue.then(function () {
      var completeDrafts = Object.entries(botVoiceRouteDrafts).filter(function ([, route]) {
        return isCompleteBotVoiceRoute(route);
      });
      if (!completeDrafts.length) { return; }
      return enqueueQuery("shell_general_config_get").then(function (result) {
        if (!result || !result.ok) { throw new Error((result && result.error) || "读取 Bot 音色配置失败"); }
        var voice = ((result.config || {}).voice || {});
        var raw = voice.bot_routes_json || "{}";
        var latestRoutes = {};
        try { latestRoutes = typeof raw === "string" ? JSON.parse(raw || "{}") : (raw || {}); }
        catch (e) { throw new Error("Bot 音色配置格式异常"); }
        var merged = Object.assign({}, latestRoutes);
        completeDrafts.forEach(function ([key, route]) {
          merged[key] = route;
        });
        return enqueueAction("shell_general_config_save", {
          config_json: JSON.stringify({ voice: { bot_routes_json: JSON.stringify(merged) } })
        }).then(function (saveResult) {
          if (!saveResult || !saveResult.ok) {
            throw new Error((saveResult && saveResult.error) || "保存 Bot 音色失败");
          }
          botVoiceRoutes = merged;
          completeDrafts.forEach(function ([key, route]) {
            if (botVoiceRouteDrafts[key] === route) {
              delete botVoiceRouteDrafts[key];
            }
          });
          renderBotVoiceConfiguredState();
          voiceStudioStatus("Bot 音色已保存。");
        });
      }).catch(function (error) {
        voiceStudioStatus(error.message || "保存 Bot 音色失败", true);
      });
    });
  }

  // 2026-12-21：语音页与图片页的 Bot 显示统一为「昵称-Bot名」。
  //   图片页名单的 bot_name 被后端填成昵称 ⇒ 按 bot_id 从受管名单补回真 Bot 名。
  //   必须定义在顶层作用域：图片页在嵌套作用域、语音页在顶层，两边都要能调到。
  function formatBotUsageLabel(bot) {
    var b = bot || {};
    var peer = String(b.peer_name || "").trim();
    var name = String(b.bot_name || "").trim();
    if (name && name === peer) {
      var managed = (state.managedBots || []).filter(function (m) {
        return String(m.bot_id || "") === String(b.bot_id || "");
      })[0];
      var real = managed ? String(managed.bot_name || "").trim() : "";
      if (real && real !== name) { name = real; }
    }
    var parts = [];
    if (peer) { parts.push(peer); }
    if (name && name !== peer) { parts.push(name); }
    return parts.join("-") || String(b.bot_id || "");
  }

  // ★ 2026-12-23 语音设置页的 Bot 名单**含傀儡 Bot**（后端 shell_bot_voice_routes 下发全量）。
  //   原来各处直接读 state.managedBots：那是「麦麦Bot」窗口口径（过滤掉傀儡）
  //   ⇒ 傀儡行不显示 / 交互重渲染后消失。
  function voiceRosterBots() {
    var cached = state.voiceRosterBots;
    if (cached && cached.length) { return cached; }
    return (state.managedBots || []).filter(function (bot) {
      return bot && bot.bot_id && bot.selectable !== false;
    });
  }

  function voiceStudioRenderBotRoutes(bots) {
    var root = $("bot-voice-usage-rows");
    if (!root) { return; }
    root.innerHTML = "";
    var roster = (bots || []).filter(function (bot) {
      return bot && bot.bot_id && bot.selectable !== false;
    });
    if (!roster.length) {
      var empty = document.createElement("div");
      empty.className = "bot-voice-empty";
      empty.textContent = "当前没有可配置的受管 Bot。";
      root.appendChild(empty);
      return;
    }
    roster.forEach(function (bot) {
      var botId = String(bot.bot_id);
      var saved = botVoiceRoutes[botId] || {};
      var draft = botVoiceRouteDrafts[botId];
      var current = draft ? {
        provider: draft.provider || "",
        model: draft.model || "",
        voice: draft.voice || ""
      } : {
        provider: saved.provider || "",
        model: saved.model || "",
        voice: saved.voice || ""
      };
      var row = document.createElement("div");
      row.className = "bot-voice-row";
      row.setAttribute("data-bot-id", botId);
      var name = document.createElement("div");
      name.className = "bot-voice-name";
      name.textContent = formatBotUsageLabel(bot);
      name.title = name.textContent;
      var selects = document.createElement("div");
      selects.className = "bot-voice-selects";
      var provider = document.createElement("select");
      var model = document.createElement("select");
      var voice = document.createElement("select");
      provider.setAttribute("aria-label", name.textContent + "服务商");
      model.setAttribute("aria-label", name.textContent + "模型");
      voice.setAttribute("aria-label", name.textContent + "音色");
      function options(select, entries, selected, placeholder) {
        select.innerHTML = "";
        var first = document.createElement("option");
        first.value = "";
        first.textContent = placeholder;
        select.appendChild(first);
        (entries || []).forEach(function (entry) {
          var option = document.createElement("option");
          option.value = entry.id;
          option.textContent = entry.name || entry.id;
          select.appendChild(option);
        });
        select.value = selected || "";
      }
      function selectedProvider() {
        return voiceTree.providers.find(function (item) { return item.id === provider.value; }) || null;
      }
      function selectedModel() {
        var p = selectedProvider();
        return ((p && p.models) || []).find(function (item) { return item.id === model.value; }) || null;
      }
      function persist() {
        var next = { provider: provider.value, model: model.value, voice: voice.value };
        botVoiceEditVersion += 1;
        botVoiceRouteDrafts[botId] = next;
        renderBotVoiceConfiguredState();
        var complete = isCompleteBotVoiceRoute(next);
        voiceStudioStatus(complete ? "Bot 音色保存中…" : "请选择完整的服务商、模型和音色后保存。", !complete);
        saveBotVoiceRoutes();
      }
      function refreshModels() {
        var p = selectedProvider();
        options(model, (p && p.models) || [], current.model, "选择模型");
        refreshVoices();
      }
      function refreshVoices() {
        var m = selectedModel();
        options(voice, (m && m.voices) || [], current.voice, "选择音色");
      }
      options(provider, voiceTree.providers, current.provider, "选择服务商");
      refreshModels();
      provider.addEventListener("change", function () {
        current = { provider: provider.value, model: "", voice: "" };
        options(model, (selectedProvider() || {}).models || [], "", "选择模型");
        options(voice, [], "", "选择音色");
        persist();
      });
      model.addEventListener("change", function () {
        current.model = model.value;
        current.voice = "";
        options(voice, (selectedModel() || {}).voices || [], "", "选择音色");
        persist();
      });
      voice.addEventListener("change", function () {
        current.voice = voice.value;
        persist();
      });
      selects.appendChild(provider);
      selects.appendChild(model);
      selects.appendChild(voice);
      row.appendChild(name);
      row.appendChild(selects);
      root.appendChild(row);
    });
    setBotVoiceRouteControlsDisabled(botVoiceRoutesLoading);
  }

  function renderBotVoiceConfiguredState() {
    var configured = {};
    // ★ 2026-12-23 含傀儡 Bot（与语音页名册同口径）—— 原来只遍历 managedBots
    //   ⇒ 傀儡 Bot 的 voiceConfigured 永远 false。
    voiceRosterBots().forEach(function (bot) {
      var id = String(bot.bot_id || "");
      configured[id] = isConfiguredBotVoiceRoute(botVoiceRoutes[id]);
    });
    state.voiceConfigured = configured;
    renderMembers();
    renderPrivatePeers();
  }

  function loadBotVoiceRoutes() {
    if (botVoiceRoutesLoading) { return; }
    botVoiceRoutesLoading = true;
    var loadVersion = botVoiceEditVersion;
    setBotVoiceRouteControlsDisabled(true);
    Promise.resolve(voiceStudioReady).then(function () {
      return botVoiceSaveQueue.then(function () {
        var routeTreePromise = enqueueQuery("shell_general_config_get").then(function (result) {
          var voice = ((result && result.config) || {}).voice || {};
          voiceTree = { providers: (voice.tree && voice.tree.providers) || [] };
          return voice;
        });
        return Promise.all([enqueueQuery("bot_voice_routes"), routeTreePromise]);
      });
    }).then(function (results) {
      var rosterResult = results[0] || {};
      var voice = results[1] || {};
      var raw = voice.bot_routes_json || "{}";
      var loadedRoutes = {};
      try { loadedRoutes = typeof raw === "string" ? JSON.parse(raw || "{}") : (raw || {}); }
      catch (e) { loadedRoutes = {}; }
      setBotVoiceRouteControlsDisabled(false);
      if (botVoiceEditVersion !== loadVersion || Object.keys(botVoiceRouteDrafts).length) { return; }
      botVoiceRoutes = loadedRoutes;
      botVoiceRouteDrafts = {};
      state.voiceRosterBots = rosterResult.bots || [];
      voiceStudioRenderBotRoutes(rosterResult.bots || []);
      renderBotVoiceConfiguredState();
    }).catch(function (error) {
      voiceStudioStatus(error.message || "读取 Bot 音色配置失败", true);
    }).then(function () {
      botVoiceRoutesLoading = false;
      setBotVoiceRouteControlsDisabled(false);
    });
  }

  function voiceStudioFill(cfg) {
    var c = cfg && typeof cfg === "object" ? cfg : {};
    voiceTree = { providers: (c.tree && c.tree.providers) || [] };
    var keys = (c.api_keys && typeof c.api_keys === "object") ? c.api_keys : {};
    (voiceTree.providers || []).forEach(function (p) {
      if (!p.api_key && keys[p.id]) { p.api_key = keys[p.id]; }
    });
    var route = c.route || {};
    voiceRoute = {
      provider: route.provider_id || ((voiceTree.providers[0] || {}).id || ""),
      model: route.model_id || "",
      voice: route.voice_id || ""
    };
    voiceStudioHidden = {
      response_format: c.response_format === "mp3" ? "mp3" : "wav",
      speed: c.speed === undefined ? 1 : Number(c.speed) || 1
    };
    voiceStudioSyncAll();
    voiceStudioRenderBotRoutes(voiceRosterBots());
  }

  function voiceStudioCollect() {
    voiceStudioRememberProvider();
    voiceStudioRememberModel();
    voiceStudioRememberVoice();
    var p = voiceTreeProvider();
    var v = voiceTreeVoice();
    var keys = {};
    (voiceTree.providers || []).forEach(function (item) { keys[item.id] = item.api_key || ""; });
    return {
      providers_json: JSON.stringify({ providers: voiceTree.providers }),
      active_provider: voiceRoute.provider,
      active_model: voiceRoute.model,
      active_voice: voiceRoute.voice,
      provider: p ? p.kind : "",
      api_key: p ? (p.api_key || "") : "",
      api_keys: keys,
      model: voiceRoute.model,
      voice: voiceRoute.voice,
      voice_name: v ? (v.name || "") : "",
      voice_reference_file: v ? (v.reference_file || "") : "",
      voice_reference_text: v ? (v.reference_text || "") : "",
      voice_editor_mode: (v && (v.reference_file || v.reference_text)) ? "reference" : "id",
      response_format: voiceStudioHidden.response_format,
      speed: voiceStudioHidden.speed
    };
  }

  function loadVoiceStudio(onDone) {
    if (voiceStudioLoading) { return; }
    voiceStudioLoading = true;
    voiceStudioStatus("读取中…");
    voiceStudioReady = enqueueQuery("shell_general_config_get").then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "读取失败"); }
      voiceStudioFill((res.config || {}).voice || {});
      voiceStudioStatus("配置已读取。");
      if (typeof onDone === "function") { onDone(true); }
    }).catch(function (err) {
      voiceStudioStatus(err && err.message ? err.message : "读取失败", true);
      if (typeof onDone === "function") { onDone(false); }
    }).then(function () { voiceStudioLoading = false; });
  }

  function saveVoiceStudio(silent) {
    var cfg = voiceStudioCollect();
    if (!silent) { voiceStudioStatus("保存中…"); }
    var task = enqueueAction("shell_general_config_save", {
      config_json: JSON.stringify({voice: cfg})
    }).then(function (res) {
      if (!res || !res.ok) { throw new Error((res && res.error) || "保存失败"); }
      voiceStudioStatus("已保存。");
      // 2027-01-02 V-04：主语音配置保存后按最新树刷新 Bot 语音可用态。
      if (typeof renderBotVoiceConfiguredState === "function") {
        renderBotVoiceConfiguredState();
      }
      return true;
    }).catch(function (err) {
      voiceStudioStatus(err.message || "保存失败", true);
      return false;
    });
    voiceAutosaveInFlight = task;
    task.then(function () {
      if (voiceAutosaveInFlight === task) { voiceAutosaveInFlight = null; }
    });
    return task;
  }

  function flushVoiceAutosave() {
    if (voiceAutosaveTimer) {
      clearTimeout(voiceAutosaveTimer);
      voiceAutosaveTimer = null;
      return saveVoiceStudio(true);
    }
    if (voiceAutosaveInFlight) { return voiceAutosaveInFlight; }
    return Promise.resolve(true);
  }

  function voiceStudioUploadReference(file) {
    var uploadId = "u_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 10);
    var chunkSize = 45 * 1024;
    var result = null;
    var chain = Promise.resolve();
    for (var offset = 0; offset < file.size; offset += chunkSize) {
      (function (start) {
        chain = chain.then(function () {
          return file.slice(start, Math.min(start + chunkSize, file.size)).arrayBuffer();
        }).then(function (buffer) {
          var bytes = new Uint8Array(buffer);
          var binary = "";
          for (var i = 0; i < bytes.length; i += 8192) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
          }
          return enqueueAction("shell_tts_reference_upload", {
            upload_id: uploadId, name: file.name, offset: start,
            data: btoa(binary), size: file.size, final: start + chunkSize >= file.size
          });
        }).then(function (response) {
          if (!response || !response.ok) { throw new Error((response && response.error) || "参考音频上传失败。"); }
          result = response;
        });
      }(offset));
    }
    return chain.then(function () {
      if (!result || !result.done || !result.path) { throw new Error("上传未完成：服务端没有确认文件已保存。"); }
      return result.path;
    }).catch(function (err) {
      var message = String(err && err.message || "");
      if (/API.*执行失败/i.test(message)) {
        throw new Error("上传被宿主拒绝：请确认插件已重新加载，并检查上传接口参数限制。");
      }
      throw new Error(message || "上传参考音频失败，请重新选择文件后重试。");
    });
  }

  function voicePreview() {
    if (voicePreviewBusy) { return; }
    voicePreviewBusy = true;
    var previewBtn = $("voice-preview");
    if (previewBtn) { previewBtn.disabled = true; }
    voiceStudioClearPreview();
    var generation = voicePreviewGeneration;
    var token = { cancelled: false, jobId: "" };
    voicePreviewToken = token;
    var player = $("voice-player");
    var wrap = $("voice-player-wrap");
    voiceStudioStatus("正在合成试听…");
    // 2027-01-02 V-03：先等 500ms 防抖的语音自动保存落地，再按最新配置试听。
    // 2027-01-02 V-02：试听改走后台任务 + 轮询（runLlmJob），避开宿主 10 秒硬超时。
    flushVoiceAutosave().then(function (saved) {
      if (saved === false) { throw new Error("配置自动保存失败，请重试后再试听"); }
      return runLlmJob("tts_preview", {
        text: "你好呀，我是麦麦。今天也想用声音，和你分享一点小小的快乐。"
      }, token);
    }).then(function (res) {
      if (generation !== voicePreviewGeneration) { return null; }
      if (!res || !res.ok || !res.media_id || !res.chunks) {
        throw new Error((res && res.error) || "试听接口没返回音频引用");
      }
      return resolveMedia(res.media_id, res.chunks);
    }).then(function (dataUri) {
      if (generation !== voicePreviewGeneration || !dataUri) { return; }
      if (!player || !wrap) { throw new Error("试听播放条不存在"); }
      wrap.hidden = false;
      player.src = dataUri;
      player.load();
      var playing = player.play();
      if (playing && typeof playing.catch === "function") {
        playing.catch(function () {
          if (generation === voicePreviewGeneration) {
            voiceStudioStatus("音频已生成；浏览器拦了自动播放，请点播放条。");
          }
        });
      } else {
        voiceStudioStatus("试听音频已生成。");
      }
    }).catch(function (err) {
      if (err && err.cancelled) { return; }
      if (generation === voicePreviewGeneration) { voiceStudioStatus(err.message || "试听失败", true); }
    }).then(function () {
      if (voicePreviewToken === token) { voicePreviewToken = null; }
      voicePreviewBusy = false;
      if (previewBtn) { previewBtn.disabled = false; }
    });
  }

  (function bindVoiceStudio() {
    if (!$("voice-provider-select")) { return; }
    $("voice-api-key").addEventListener("focus", function () {
      if (this.value === voiceStudioMaskKey(voiceStudioRealKey)) { this.value = voiceStudioRealKey; }
    });
    $("voice-api-key").addEventListener("input", function () {
      voiceStudioRealKey = this.value;
      voiceStudioRememberProvider();
      scheduleVoiceAutosave();
    });
    $("voice-api-key").addEventListener("blur", function () {
      this.value = voiceStudioMaskKey(voiceStudioRealKey);
    });
    $("voice-provider-select").addEventListener("change", function () {
      voiceStudioClearPreview();
      voiceStudioRememberProvider();
      voiceStudioRememberVoice();
      voiceRoute.provider = this.value;
      voiceRoute.model = "";
      voiceRoute.voice = "";
      voiceStudioSyncAll();
      scheduleVoiceAutosave();
    });
    $("voice-model-select").addEventListener("change", function () {
      voiceStudioClearPreview();
      voiceStudioRememberVoice();
      voiceRoute.model = this.value;
      voiceRoute.voice = "";
      voiceStudioSyncAll();
      scheduleVoiceAutosave();
    });
    $("voice-select").addEventListener("change", function () {
      voiceStudioClearPreview();
      voiceStudioRememberVoice();
      voiceRoute.voice = this.value;
      voiceStudioSyncAll();
      scheduleVoiceAutosave();
    });
    $("voice-provider-add").addEventListener("click", function () {
      var kind = $("voice-provider-add-select").value;
      var preset = VOICE_PRESETS[kind];
      if (!preset) { voiceStudioStatus("请先选择要添加的服务商。", true); return; }
      voiceStudioClearPreview();
      var id = voiceStudioUniqueProviderId(kind);
      voiceTree.providers.push({
        id: id, kind: kind, name: preset.label, endpoint: preset.endpoint || "",
        api_key: "", models: []
      });
      voiceStudioRefreshProviderOptions();
      voiceStudioRenderBotRoutes(voiceRosterBots());
      voiceStudioStatus("服务商空模板已加入管理列表。现在可从管理列表选择它并填写 API Key。");
      scheduleVoiceAutosave();
    });
    $("voice-provider-delete").addEventListener("click", function () {
      var p = voiceTreeProvider();
      if (!p) { voiceStudioStatus("请先在管理列表选择要删除的服务商。", true); return; }
      voiceStudioAskDelete("删除服务商", "删除「" + (p.name || p.id) + "」及其全部模型与音色？", function () {
        voiceTree.providers = voiceTree.providers.filter(function (item) { return item.id !== p.id; });
        voiceStudioClearPreview();
        voiceRoute = { provider: "", model: "", voice: "" };
        voiceStudioSyncAll();
        voiceStudioRenderBotRoutes(voiceRosterBots());
        renderBotVoiceConfiguredState();
        scheduleVoiceAutosave();
        voiceStudioStatus("服务商已删除。");
      });
    });
    $("voice-model-add").addEventListener("click", function () {
      var p = voiceTreeProvider();
      var id = $("voice-model-add-select").value;
      if (!p) { voiceStudioStatus("请先添加服务商。", true); return; }
      if (!id) { voiceStudioStatus("请选择要添加的模型。", true); return; }
      voiceStudioClearPreview();
      if ((p.models || []).some(function (m) { return m.id === id; })) {
        voiceStudioStatus("该模型已添加；请在管理列表中选择它。", true);
        return;
      }
      var catalog = VOICE_CATALOG[p.kind] || {};
      var pair = (catalog.models || []).filter(function (row) { return row[0] === id; })[0];
      p.models.push({ id: id, name: pair ? (pair[1] || id) : id, voices: [] });
      voiceStudioRefreshModelOptions();
      voiceStudioRenderBotRoutes(voiceRosterBots());
      voiceStudioStatus("模型已添加到当前服务商，请通过管理模型下拉框选择。 ");
      scheduleVoiceAutosave();
    });
    $("voice-model-remove").addEventListener("click", function () {
      var p = voiceTreeProvider();
      var m = voiceTreeModel();
      if (!p || !m) { voiceStudioStatus("请先在管理列表选择要删除的模型。", true); return; }
      voiceStudioAskDelete("删除模型", "删除「" + (m.name || m.id) + "」及其音色？", function () {
        p.models = p.models.filter(function (item) { return item.id !== m.id; });
        voiceStudioClearPreview();
        voiceRoute.model = "";
        voiceRoute.voice = "";
        voiceStudioSyncAll();
        voiceStudioRenderBotRoutes(voiceRosterBots());
        renderBotVoiceConfiguredState();
        scheduleVoiceAutosave();
        voiceStudioStatus("模型已删除。");
      });
    });
    $("voice-catalog-add").addEventListener("click", function () {
      var p = voiceTreeProvider();
      var m = voiceTreeModel();
      var id = $("voice-voice-add-select").value;
      if (!p || !m) { voiceStudioStatus("请先在管理列表选择服务商和模型。", true); return; }
      if (!id) { voiceStudioStatus("请选择要添加的音色。", true); return; }
      var catalog = VOICE_CATALOG[p.kind] || {};
      var pair = ((catalog.voices || {})[m.id] || []).filter(function (row) { return row[0] === id; })[0];
      if (!pair) { voiceStudioStatus("预设音色目录中找不到此音色。", true); return; }
      if ((m.voices || []).some(function (v) { return v.id === id; })) {
        voiceStudioStatus("该音色已添加；请在管理列表中选择它。", true);
        return;
      }
      var ref = VOICE_REFERENCES[id] || {};
      m.voices.push({ id: id, name: pair[1] || id,
        reference_file: ref.file || "", reference_text: ref.text || "" });
      voiceStudioRefreshVoiceOptions();
      voiceStudioRenderBotRoutes(voiceRosterBots());
      voiceStudioStatus("已快捷添加音色到当前模型的管理列表。 ");
      scheduleVoiceAutosave();
    });
    $("voice-add").addEventListener("click", function () {
      var m = voiceTreeModel();
      var id = $("voice-remote-id").value.trim();
      var name = $("voice-remote-name").value.trim();
      if (!m) { voiceStudioFormStatus("voice-remote-status", "请先选择模型。", true); return; }
      if (!id || !name) { voiceStudioFormStatus("voice-remote-status", "请填写音色名称和音色 ID。", true); return; }
      if ((m.voices || []).some(function (v) { return v.id === id; })) {
        voiceStudioFormStatus("voice-remote-status", "这个音色 ID 已存在。", true); return;
      }
      m.voices.push({ id: id, name: name, reference_file: "", reference_text: "" });
      $("voice-remote-name").value = "";
      $("voice-remote-id").value = "";
      voiceStudioRefreshVoiceOptions();
      voiceStudioRenderBotRoutes(voiceRosterBots());
      voiceStudioFormStatus("voice-remote-status", "远程音色已添加。", false);
      scheduleVoiceAutosave();
    });
    $("voice-add-local").addEventListener("click", function () {
      var m = voiceTreeModel();
      var name = $("voice-local-name").value.trim();
      var file = $("voice-reference-file-input").files && $("voice-reference-file-input").files[0];
      var text = $("voice-reference-text").value.trim();
      if (!voiceTreeProvider() || voiceTreeProvider().kind !== "siliconflow") {
        voiceStudioFormStatus("voice-local-status", "只有硅基流动支持本地素材音色。", true); return;
      }
      if (!m) { voiceStudioFormStatus("voice-local-status", "请先选择模型。", true); return; }
      var isEditing = !!voiceLocalEditingId;
      if (!name || (!file && !isEditing) || !text) {
        voiceStudioFormStatus("voice-local-status", "请填写音色名称、音频文件和音频文件台词。", true); return;
      }
      if (file && file.size > 4 * 1024 * 1024) { voiceStudioFormStatus("voice-local-status", "音频文件不能超过 4 MiB。", true); return; }
      voiceStudioFormStatus("voice-local-status", file ? "正在上传音频文件…" : "正在保存音色资料…");
      var upload = file ? voiceStudioUploadReference(file) : Promise.resolve($("voice-reference-file").value.trim());
      upload.then(function (path) {
        if (!path) { throw new Error("请选择音频文件。"); }
        var id = voiceLocalEditingId || ("reference_" + Date.now().toString(36));
        var existing = (m.voices || []).filter(function (v) { return v.id === id; })[0];
        if (existing) {
          existing.name = name;
          existing.reference_file = path;
          existing.reference_text = text;
        } else {
          m.voices.push({ id: id, name: name, reference_file: path, reference_text: text });
        }
        voiceLocalEditingId = "";
        $("voice-local-name").value = "";
        $("voice-reference-file").value = "";
        $("voice-reference-text").value = "";
        $("voice-reference-file-input").value = "";
        voiceStudioRefreshVoiceOptions();
        voiceStudioRenderBotRoutes(voiceRosterBots());
        voiceStudioFormStatus("voice-local-status", "本地素材音色已添加到管理列表。", false);
        scheduleVoiceAutosave();
      }).catch(function (err) {
        voiceStudioFormStatus("voice-local-status", err.message || "上传参考音频失败。", true);
      });
    });
    $("voice-reference-pick").addEventListener("click", function () { $("voice-reference-file-input").click(); });
    $("voice-reference-file-input").addEventListener("change", function () {
      var file = this.files && this.files[0];
      if (file) { $("voice-reference-file").value = file.name; }
      if (!file && !voiceLocalEditingId) { $("voice-reference-file").value = ""; }
    });
    $("voice-recreate").addEventListener("click", function () {
      var v = voiceTreeVoice();
      var p = voiceTreeProvider();
      if (!v || !p || p.kind !== "siliconflow") { return; }
      $("voice-local-name").value = v.name || "";
      $("voice-reference-file").value = v.reference_file || "";
      $("voice-reference-text").value = v.reference_text || "";
      voiceLocalEditingId = v.id;
      voiceStudioShowLocalCreate(true);
      voiceStudioStatus("本地素材音色已载入表单；替换音频或台词后点“手动添加音色-本地素材”添加为新音色。 ");
    });
    $("voice-remove").addEventListener("click", function () {
      var m = voiceTreeModel();
      var v = voiceTreeVoice();
      if (!m || !v) { return; }
      voiceStudioAskDelete("删除音色", "删除「" + (v.name || v.id) + "」？", function () {
        m.voices = m.voices.filter(function (item) { return item.id !== v.id; });
        voiceRoute.voice = "";
        voiceStudioSyncAll();
        voiceStudioRenderBotRoutes(voiceRosterBots());
        renderBotVoiceConfiguredState();
        scheduleVoiceAutosave();
        voiceStudioStatus("音色已删除。");
      });
    });
    $("voice-preview").addEventListener("click", voicePreview);
    var voiceRoot = $("settings-voice");
    function scheduleVoiceAutosave() {
      if (voiceAutosaveTimer) { clearTimeout(voiceAutosaveTimer); }
      voiceAutosaveTimer = setTimeout(function () {
        voiceAutosaveTimer = null;
        saveVoiceStudio(true);
      }, 500);
    }
    voiceRoot.addEventListener("change", function (ev) {
      var t = ev && ev.target;
      if (!t || t.id === "voice-player" || (t.closest && t.closest("#bot-voice-usage-rows"))) { return; }
      scheduleVoiceAutosave();
    });
    voiceRoot.addEventListener("input", function (ev) {
      var t = ev && ev.target;
      if (!t || (t.tagName !== "INPUT" && t.tagName !== "TEXTAREA")) { return; }
      if (t.id === "voice-service-name" || t.id === "voice-api-key") {
        voiceStudioRememberProvider();
      }
      if (t.id === "voice-name-input" || t.id === "voice-id-input") {
        voiceStudioRememberVoice();
        if (t.id === "voice-id-input") {
          var currentVoice = voiceTreeVoice();
          var typedId = String(t.value || "").trim();
          if (!typedId) {
            voiceStudioStatus("音色 ID 不能为空，保存时会保持原 ID「" + (currentVoice ? currentVoice.id : "") + "」。", true);
          } else if (currentVoice && typedId !== currentVoice.id) {
            voiceStudioStatus("音色 ID「" + typedId + "」已被当前模型下其它音色使用，已保留原 ID。", true);
          }
        }
        voiceStudioRefreshVoiceOptions();
      }
      scheduleVoiceAutosave();
    });
    $("voice-id-input").addEventListener("blur", function () {
      var v = voiceTreeVoice();
      if (!v) { return; }
      var typed = String(this.value || "").trim();
      if (!typed || typed !== v.id) {
        this.value = v.id || "";
        voiceStudioStatus("音色 ID 已恢复为「" + (v.id || "") + "」。", true);
      }
    });
  }());

  $("settings-entry").addEventListener("click", function () {
    switchPage("settings");
    loadGeneralConfig(false);
    if (window.__maiknockRenderReqStats) { window.__maiknockRenderReqStats(); }
  });
  $("settings-back").addEventListener("click", function () {
    switchPage("usage");
  });
  // 通用配置：改完即存（与项目其它操作口径一致），不再需要「保存配置」按钮。
  // change 覆盖勾选 / 下拉 / 数字框失焦；350ms 合并连续改动，避免一次滑动发多次写。
  var generalConfigAutosaveTimer = null;
  $("settings-modules").addEventListener("change", function (ev) {
    var target = ev && ev.target;
    if (!target || !target.getAttribute || !target.getAttribute("data-config-key")) { return; }
    if (generalConfigAutosaveTimer) { clearTimeout(generalConfigAutosaveTimer); }
    generalConfigAutosaveTimer = setTimeout(function () {
      generalConfigAutosaveTimer = null;
      saveGeneralConfig();
    }, 350);
  });
  $("settings-config-reload").addEventListener("click", function () { loadGeneralConfig(true); });
  (function bindSettingsTabs() {
    var tabs = document.querySelectorAll(".settings-tab[data-setting-tab]");
    for (var i = 0; i < tabs.length; i += 1) {
      tabs[i].addEventListener("click", function () { selectSettingsTab(this); });
    }
    placeSettingsSlide(false);
  }());


/**
 * 个人单词本前端交互逻辑。
 * 职责：
 * 1. 对接后端 REST API 完成查词预览、CRUD、状态筛选、复习打卡与导入导出；
 * 2. 统一发音调度（优先词典真人音频 / 后端 TTS 音频，异常时自动降级到 Web Speech API）；
 * 3. 在多设备访问场景下，所有列表与统计状态以服务端 SQLite 返回为准。
 */

const state = {
  items: [],
  stats: { total: 0, learning: 0, mastered: 0 },
  allTags: [],
  preview: null,
  currentAudio: null,
  reviewQueue: [],
  reviewIndex: 0,
  authRequired: false,
};

const el = (id) => document.getElementById(id);

function showToast(message) {
  const toast = el("toast");
  toast.textContent = message;
  toast.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    toast.classList.add("hidden");
  }, 2400);
}

async function apiRequest(url, options = {}) {
  const resp = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  const data = await resp.json().catch(() => ({ ok: false, error: "响应解析失败" }));
  if (!resp.ok || !data.ok) {
    if (resp.status === 401 && !url.startsWith("/api/auth/")) {
      openAuthModal();
    }
    const err = new Error(data.error || `请求失败 (${resp.status})`);
    err.status = resp.status;
    err.payload = data;
    throw err;
  }
  return data.data;
}

function openAuthModal() {
  el("auth-error").classList.add("hidden");
  el("auth-token-input").value = "";
  el("auth-modal").classList.remove("hidden");
  setTimeout(() => el("auth-token-input").focus(), 40);
}

async function handleAuthSubmit(event) {
  event.preventDefault();
  const token = el("auth-token-input").value.trim();
  const errEl = el("auth-error");
  errEl.classList.add("hidden");
  try {
    await apiRequest("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ token }),
    });
    el("auth-modal").classList.add("hidden");
    await fetchWords();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
}

async function handleLogout() {
  try {
    await apiRequest("/api/auth/logout", { method: "POST" });
  } catch (_err) {
    // 忽略退出异常，强制清空当前视图并弹出解锁框
  }
  state.items = [];
  state.stats = { total: 0, learning: 0, mastered: 0 };
  renderStats();
  renderWordList();
  openAuthModal();
}

function getPreferredAccent() {
  return el("accent-select").value || "us";
}

function getSpeechRate() {
  return Number(el("speed-select").value || "1") || 1;
}

function stopCurrentAudio() {
  if (state.currentAudio) {
    state.currentAudio.pause();
    state.currentAudio = null;
  }
  if ("speechSynthesis" in window) {
    window.speechSynthesis.cancel();
  }
}

function speakByWebSpeech(text, accent, rate) {
  if (!("speechSynthesis" in window)) {
    showToast("当前浏览器不支持语音合成");
    return;
  }
  const utter = new SpeechSynthesisUtterance(text);
  const hasChinese = /[\u4e00-\u9fff]/.test(text);
  utter.lang = hasChinese ? "zh-CN" : accent === "uk" ? "en-GB" : "en-US";
  utter.rate = rate;
  window.speechSynthesis.speak(utter);
}

/**
 * 统一朗读入口：统一走同源 /api/tts 代理音频流，避免外链音频在浏览器触发 ORB/CORS 拦截；
 * 仅在音频加载或播放失败时回退到浏览器原生 Web Speech API。
 */
async function speakText(text, accentOverride = null) {
  const clean = (text || "").trim();
  if (!clean) {
    showToast("请先输入需要朗读的内容");
    return;
  }
  const accent = accentOverride || getPreferredAccent();
  const rate = getSpeechRate();
  stopCurrentAudio();

  const candidateUrl = `/api/tts?text=${encodeURIComponent(clean)}&accent=${encodeURIComponent(accent)}`;

  try {
    const audio = new Audio(candidateUrl);
    audio.playbackRate = rate;
    state.currentAudio = audio;
    await audio.play();
  } catch (_err) {
    speakByWebSpeech(clean, accent, rate);
  }
}

function renderStats() {
  const { total, learning, mastered } = state.stats;
  el("stats-summary").textContent = `共 ${total} · 学习中 ${learning} · 已掌握 ${mastered}`;
}

function renderTagFilter() {
  const select = el("tag-filter");
  const current = select.value;
  select.innerHTML = '<option value="">全部标签</option>';
  for (const tag of state.allTags) {
    const opt = document.createElement("option");
    opt.value = tag;
    opt.textContent = tag;
    select.appendChild(opt);
  }
  if (state.allTags.includes(current)) {
    select.value = current;
  }
}

function renderWordList() {
  const listEl = el("word-list");
  const emptyEl = el("empty-state");
  listEl.innerHTML = "";

  if (!state.items.length) {
    emptyEl.classList.remove("hidden");
    return;
  }
  emptyEl.classList.add("hidden");

  for (const item of state.items) {
    const row = document.createElement("article");
    row.className = "word-row";

    const main = document.createElement("div");
    main.className = "word-main";

    const titleLine = document.createElement("div");
    titleLine.className = "word-title-line";

    const wordSpan = document.createElement("span");
    wordSpan.className = "word-text";
    wordSpan.textContent = item.word;
    titleLine.appendChild(wordSpan);

    if (item.phonetic) {
      const ph = document.createElement("span");
      ph.className = "phonetic";
      ph.textContent = item.phonetic;
      titleLine.appendChild(ph);
    }

    const statusBadge = document.createElement("span");
    statusBadge.className = item.mastered ? "badge badge-mastered" : "badge";
    statusBadge.textContent = item.mastered ? "已掌握" : "学习中";
    titleLine.appendChild(statusBadge);

    if (item.review_count > 0) {
      const reviewBadge = document.createElement("span");
      reviewBadge.className = "badge";
      reviewBadge.textContent = `复习 ${item.review_count}`;
      titleLine.appendChild(reviewBadge);
    }

    main.appendChild(titleLine);

    if (item.translation) {
      const trans = document.createElement("div");
      trans.className = "word-translation";
      trans.textContent = item.translation;
      main.appendChild(trans);
    }

    if (item.example) {
      const ex = document.createElement("div");
      ex.className = "word-sub";
      ex.textContent = `例句：${item.example}`;
      main.appendChild(ex);
    }

    if (item.note) {
      const note = document.createElement("div");
      note.className = "word-sub";
      note.textContent = `笔记：${item.note}`;
      main.appendChild(note);
    }

    if (item.tags && item.tags.length) {
      const tagBox = document.createElement("div");
      tagBox.className = "word-tags";
      for (const tag of item.tags) {
        const badge = document.createElement("span");
        badge.className = "badge";
        badge.textContent = `#${tag}`;
        tagBox.appendChild(badge);
      }
      main.appendChild(tagBox);
    }

    const actions = document.createElement("div");
    actions.className = "word-actions";

    const speakBtn = document.createElement("button");
    speakBtn.type = "button";
    speakBtn.className = "btn btn-sm btn-secondary";
    speakBtn.textContent = "朗读";
    speakBtn.addEventListener("click", () => {
      speakText(item.word, getPreferredAccent());
    });

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "btn btn-sm btn-secondary";
    toggleBtn.textContent = item.mastered ? "标为学习中" : "标为已掌握";
    toggleBtn.addEventListener("click", () => toggleMastered(item));

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn btn-sm btn-secondary";
    editBtn.textContent = "编辑";
    editBtn.addEventListener("click", () => openEditModal(item));

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-sm btn-danger";
    delBtn.textContent = "删除";
    delBtn.addEventListener("click", () => deleteWord(item));

    actions.append(speakBtn, toggleBtn, editBtn, delBtn);
    row.append(main, actions);
    listEl.appendChild(row);
  }
}

async function fetchWords() {
  const params = new URLSearchParams({
    q: el("search-input").value.trim(),
    status: el("status-filter").value,
    tag: el("tag-filter").value,
    sort: el("sort-select").value,
  });
  const data = await apiRequest(`/api/words?${params.toString()}`);
  state.items = data.items || [];
  state.stats = data.stats || { total: 0, learning: 0, mastered: 0 };
  state.allTags = data.all_tags || [];
  renderStats();
  renderTagFilter();
  renderWordList();
}

function renderPreviewCard(info) {
  state.preview = info;
  el("lookup-preview").classList.remove("hidden");
  el("preview-word-text").textContent = info.word;
  el("preview-phonetic").textContent = info.phonetic || "";

  const posBox = el("preview-pos-list");
  posBox.innerHTML = "";
  if (info.pos_details && info.pos_details.length) {
    posBox.classList.remove("hidden");
    for (const entry of info.pos_details) {
      const line = document.createElement("div");
      const posSpan = document.createElement("span");
      posSpan.className = "pos-tag";
      posSpan.textContent = entry.pos || "释义";
      line.appendChild(posSpan);
      line.appendChild(document.createTextNode((entry.definitions || []).slice(0, 2).join("; ")));
      posBox.appendChild(line);
    }
  } else {
    posBox.classList.add("hidden");
  }

  const warningEl = el("preview-warning");
  if (info.warnings && info.warnings.length) {
    warningEl.textContent = `部分在线词典响应异常，已支持手动补充释义（${info.warnings[0]}）`;
    warningEl.classList.remove("hidden");
  } else {
    warningEl.classList.add("hidden");
  }

  const existing = info.existing;
  if (existing) {
    el("preview-exists-badge").classList.remove("hidden");
    el("save-word-btn").textContent = "更新词条";
    el("preview-translation").value = existing.translation || info.translation || "";
    el("preview-example").value = existing.example || info.example || "";
    el("preview-note").value = existing.note || "";
    el("preview-tags").value = (existing.tags || []).join(", ");
  } else {
    el("preview-exists-badge").classList.add("hidden");
    el("save-word-btn").textContent = "加入单词本";
    el("preview-translation").value = info.translation || "";
    el("preview-example").value = info.example || "";
    el("preview-note").value = "";
    el("preview-tags").value = "";
  }
}

async function handleLookupSubmit(event) {
  event.preventDefault();
  const q = el("lookup-input").value.trim();
  if (!q) {
    showToast("请输入要查询的单词或短语");
    return;
  }

  const btn = el("lookup-btn");
  btn.disabled = true;
  btn.textContent = "查询中...";
  try {
    const info = await apiRequest(`/api/lookup?q=${encodeURIComponent(q)}`);
    renderPreviewCard(info);
  } catch (err) {
    // 即使接口彻底失败，也打开预览编辑卡让用户可手动录入。
    renderPreviewCard({
      word: q,
      phonetic: "",
      audio_us: "",
      audio_uk: "",
      translation: "",
      pos_details: [],
      example: "",
      warnings: [err.message],
      existing: null,
    });
  } finally {
    btn.disabled = false;
    btn.textContent = "查词翻译";
  }
}

async function savePreviewWord() {
  if (!state.preview) return;
  const payload = {
    word: state.preview.word,
    phonetic: state.preview.phonetic || "",
    audio_us: state.preview.audio_us || "",
    audio_uk: state.preview.audio_uk || "",
    translation: el("preview-translation").value.trim(),
    pos_details: state.preview.pos_details || [],
    example: el("preview-example").value.trim(),
    note: el("preview-note").value.trim(),
    tags: el("preview-tags").value.trim(),
    upsert: Boolean(state.preview.existing),
  };

  const btn = el("save-word-btn");
  btn.disabled = true;
  try {
    const res = await apiRequest("/api/words", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    showToast(res.created ? "已加入单词本" : "已更新词条");
    el("lookup-preview").classList.add("hidden");
    el("lookup-input").value = "";
    state.preview = null;
    await fetchWords();
  } catch (err) {
    if (err.status === 409 && err.payload?.existing) {
      state.preview.existing = err.payload.existing;
      el("preview-exists-badge").classList.remove("hidden");
      el("save-word-btn").textContent = "更新词条";
      showToast("单词已存在，可点击“更新词条”覆盖");
    } else {
      showToast(err.message);
    }
  } finally {
    btn.disabled = false;
  }
}

async function toggleMastered(item) {
  try {
    await apiRequest(`/api/words/${item.id}`, {
      method: "PUT",
      body: JSON.stringify({ mastered: !item.mastered }),
    });
    await fetchWords();
  } catch (err) {
    showToast(err.message);
  }
}

async function deleteWord(item) {
  if (!window.confirm(`确认删除词条“${item.word}”吗？`)) {
    return;
  }
  try {
    await apiRequest(`/api/words/${item.id}`, { method: "DELETE" });
    showToast("已删除");
    await fetchWords();
  } catch (err) {
    showToast(err.message);
  }
}

function openEditModal(item) {
  el("edit-id").value = item.id;
  el("edit-word").value = item.word;
  el("edit-phonetic").value = item.phonetic || "";
  el("edit-translation").value = item.translation || "";
  el("edit-example").value = item.example || "";
  el("edit-note").value = item.note || "";
  el("edit-tags").value = (item.tags || []).join(", ");
  el("edit-mastered").checked = Boolean(item.mastered);
  el("edit-modal").classList.remove("hidden");
}

function closeEditModal() {
  el("edit-modal").classList.add("hidden");
}

async function handleEditSubmit(event) {
  event.preventDefault();
  const id = Number(el("edit-id").value);
  const payload = {
    word: el("edit-word").value.trim(),
    phonetic: el("edit-phonetic").value.trim(),
    translation: el("edit-translation").value.trim(),
    example: el("edit-example").value.trim(),
    note: el("edit-note").value.trim(),
    tags: el("edit-tags").value.trim(),
    mastered: el("edit-mastered").checked,
  };
  try {
    await apiRequest(`/api/words/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    closeEditModal();
    showToast("已保存修改");
    await fetchWords();
  } catch (err) {
    showToast(err.message);
  }
}

function currentReviewItem() {
  return state.reviewQueue[state.reviewIndex] || null;
}

function renderReviewCard() {
  const item = currentReviewItem();
  const cardEl = el("review-card-content");
  const doneEl = el("review-done-state");

  if (!item) {
    cardEl.classList.add("hidden");
    doneEl.classList.remove("hidden");
    el("review-progress").textContent = `${state.reviewQueue.length}/${state.reviewQueue.length}`;
    return;
  }

  cardEl.classList.remove("hidden");
  doneEl.classList.add("hidden");
  el("review-progress").textContent = `${state.reviewIndex + 1} / ${state.reviewQueue.length}`;

  const mode = el("review-mode-select").value;
  el("review-translation").textContent = item.translation || "（暂无释义）";
  if (item.example) {
    el("review-example").textContent = item.example;
    el("review-example-row").classList.remove("hidden");
  } else {
    el("review-example-row").classList.add("hidden");
  }
  if (item.note) {
    el("review-note").textContent = item.note;
    el("review-note-row").classList.remove("hidden");
  } else {
    el("review-note-row").classList.add("hidden");
  }

  el("review-answer-area").classList.add("hidden");
  el("review-reveal-btn").classList.remove("hidden");
  el("review-grade-btns").classList.add("hidden");
  el("dictation-feedback").classList.add("hidden");
  el("dictation-input").value = "";

  if (mode === "dictation") {
    el("review-word").textContent = "••••••";
    el("review-phonetic").textContent = item.phonetic || "";
    el("dictation-area").classList.remove("hidden");
    el("dictation-hint").textContent = `释义提示：${item.translation || "请听发音拼写"}`;
    speakText(item.word, getPreferredAccent());
    setTimeout(() => el("dictation-input").focus(), 50);
  } else {
    el("review-word").textContent = item.word;
    el("review-phonetic").textContent = item.phonetic || "";
    el("dictation-area").classList.add("hidden");
  }
}

async function openReviewModal() {
  // 复习队列优先拉取全库学习中的词条；若全部已掌握则拉取全部词条复习巩固。
  try {
    const learningData = await apiRequest("/api/words?status=learning&sort=recent");
    let queue = learningData.items || [];
    if (!queue.length) {
      const allData = await apiRequest("/api/words?status=all&sort=recent");
      queue = allData.items || [];
    }
    if (!queue.length) {
      showToast("单词本暂无词条，请先添加单词");
      return;
    }
    state.reviewQueue = queue;
    state.reviewIndex = 0;
    el("review-modal").classList.remove("hidden");
    renderReviewCard();
  } catch (err) {
    showToast(err.message);
  }
}

function revealReviewAnswer() {
  const item = currentReviewItem();
  if (!item) return;
  el("review-word").textContent = item.word;
  el("review-answer-area").classList.remove("hidden");
  el("review-reveal-btn").classList.add("hidden");
  el("review-grade-btns").classList.remove("hidden");
}

function handleDictationCheck(event) {
  event.preventDefault();
  const item = currentReviewItem();
  if (!item) return;
  const typed = el("dictation-input").value.trim().toLowerCase();
  const target = item.word.trim().toLowerCase();
  const feedback = el("dictation-feedback");
  feedback.classList.remove("hidden", "ok", "err");
  if (typed === target) {
    feedback.textContent = "拼写正确";
    feedback.classList.add("ok");
  } else {
    feedback.textContent = `拼写不一致，正确答案：${item.word}`;
    feedback.classList.add("err");
  }
  revealReviewAnswer();
}

async function submitReviewGrade(remembered, markMastered = null) {
  const item = currentReviewItem();
  if (!item) return;
  try {
    await apiRequest(`/api/words/${item.id}/review`, {
      method: "POST",
      body: JSON.stringify({ remembered, mark_mastered: markMastered }),
    });
    state.reviewIndex += 1;
    renderReviewCard();
    await fetchWords();
  } catch (err) {
    showToast(err.message);
  }
}

async function handleImportFile(event) {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;

  try {
    const rawText = await file.text();
    const parsed = JSON.parse(rawText);
    const items = Array.isArray(parsed) ? parsed : parsed.items;
    if (!Array.isArray(items)) {
      throw new Error("JSON 文件格式需为词条数组或包含 items 字段");
    }
    const summary = await apiRequest("/api/import", {
      method: "POST",
      body: JSON.stringify({ items, overwrite: false }),
    });
    showToast(
      `导入完成：新增 ${summary.created}，跳过重复 ${summary.skipped}`
    );
    await fetchWords();
  } catch (err) {
    showToast(`导入失败：${err.message}`);
  }
}

function bindEvents() {
  el("lookup-form").addEventListener("submit", handleLookupSubmit);
  el("quick-speak-btn").addEventListener("click", () => {
    const q = el("lookup-input").value.trim() || state.preview?.word || "";
    speakText(q);
  });

  el("preview-speak-us").addEventListener("click", () => {
    if (state.preview) speakText(state.preview.word, "us");
  });
  el("preview-speak-uk").addEventListener("click", () => {
    if (state.preview) speakText(state.preview.word, "uk");
  });
  el("preview-close-btn").addEventListener("click", () => {
    el("lookup-preview").classList.add("hidden");
    state.preview = null;
  });
  el("save-word-btn").addEventListener("click", savePreviewWord);

  let searchTimer = null;
  el("search-input").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(fetchWords, 180);
  });
  el("status-filter").addEventListener("change", fetchWords);
  el("tag-filter").addEventListener("change", fetchWords);
  el("sort-select").addEventListener("change", fetchWords);

  el("edit-close-btn").addEventListener("click", closeEditModal);
  el("edit-cancel-btn").addEventListener("click", closeEditModal);
  el("edit-form").addEventListener("submit", handleEditSubmit);

  el("open-review-btn").addEventListener("click", openReviewModal);
  el("review-close-btn").addEventListener("click", () => {
    stopCurrentAudio();
    el("review-modal").classList.add("hidden");
  });
  el("review-mode-select").addEventListener("change", renderReviewCard);
  el("review-speak-btn").addEventListener("click", () => {
    const item = currentReviewItem();
    if (!item) return;
    speakText(item.word, getPreferredAccent());
  });
  el("review-reveal-btn").addEventListener("click", revealReviewAnswer);
  el("dictation-form").addEventListener("submit", handleDictationCheck);
  el("review-forgot-btn").addEventListener("click", () => submitReviewGrade(false, false));
  el("review-remember-btn").addEventListener("click", () => submitReviewGrade(true, null));
  el("review-master-btn").addEventListener("click", () => submitReviewGrade(true, true));

  el("export-json-btn").addEventListener("click", () => {
    window.location.href = "/api/export?format=json";
  });
  el("export-csv-btn").addEventListener("click", () => {
    window.location.href = "/api/export?format=csv";
  });
  el("import-btn").addEventListener("click", () => el("import-file-input").click());
  el("import-file-input").addEventListener("change", handleImportFile);
  el("auth-form").addEventListener("submit", handleAuthSubmit);
  el("logout-btn").addEventListener("click", handleLogout);
}

async function bootstrap() {
  try {
    const authStatus = await apiRequest("/api/auth/status");
    state.authRequired = Boolean(authStatus.auth_required);
    if (state.authRequired) {
      el("logout-btn").classList.remove("hidden");
    }
    if (authStatus.auth_required && !authStatus.authenticated) {
      openAuthModal();
      return;
    }
    await fetchWords();
  } catch (err) {
    showToast(err.message);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  bootstrap();
});

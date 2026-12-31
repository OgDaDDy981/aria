/* ARIA Flagship Desktop Controller — 100% Local Offline Loopback SPA (v5.1) */
"use strict";

(() => {
  const ACTIVE_STATES = new Set([
    "CREATED", "QUEUED", "PLANNING", "EXECUTING", "RUNNING",
    "AWAITING_APPROVAL", "WAITING_FOR_APPROVAL", "VERIFYING", "RECOVERING", "PAUSED",
  ]);

  const state = {
    theme: "obsidian",
    motionMode: localStorage.getItem("aria_motion_mode") || "full",
    focusMode: false,
    view: "command",
    libraryTab: "memories",
    settingsSec: "sec-general",
    activeConversationId: localStorage.getItem("aria_active_conv_id") || "",
    activeTask: null,         // Authoritative running/paused backend task summary
    isExecuting: false,
    isPaused: false,
    isRecording: false,
    attachments: [],
    citedVaultDocs: [],
    responseMode: "auto",
    activeProjectId: "",
    includeProjectContext: false,
    webSearchEnabled: false,
    webSearchImages: true,
    includeArchived: false,
    projects: [],
    bookmarks: [],
    promptHistory: [],
    historyIndex: -1,
    activeEventSource: null,
    activeStreamTaskId: "",
    lastEventSeq: {},         // task_id -> last processed seq
    taskStreamState: {},      // task_id -> { convId, text, components, activity, artifacts, attachments }
    convLoadSeq: 0,           // request-version guard for selectConversation / createNewChat
    reconnectAttempt: 0,
    logsEventSource: null,
    activePermId: null,
    taskStartTs: 0,
    timerHandle: null,
    statusTimer: null,
    diagTimer: null,
    previewPath: "",
    workflows: [],
    conversations: [],
    artifacts: [],
    modelsDetailed: [],
    currentModel: "",
    effectiveModel: "",
    effectiveProfile: "balanced",
    artifactFilter: "all",
    artifactViewMode: localStorage.getItem("aria_art_view") || "grid",
    paletteActions: [],
    paletteIdx: 0,
    backendOnline: true,
    userNavigated: false,
    cancelPendingStart: false,
    inspectorPinned: false,
    isRemoteSession: false,
    remoteScreenPeekEnabled: false,
    _settingsCache: null,
    _settingsCacheTs: 0,
    _seenPermIds: new Set(),
    _lastFocusEl: null,
    _mediaRecorder: null,
    _mediaStream: null,
    _mediaChunks: [],
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  // ── Security-First Escaping & Rich ARIA Canvas Markdown Bridge ─────────────
  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isNearFeedBottom() {
    const feed = $("#chat-feed");
    if (!feed) return true;
    return feed.scrollHeight - feed.scrollTop - feed.clientHeight < 110;
  }

  function scrollFeedToBottomIfNear(force = false) {
    const feed = $("#chat-feed");
    if (!feed) return;
    if (force || isNearFeedBottom()) feed.scrollTop = feed.scrollHeight;
  }

  async function saveCodeSnippetToFile(codeText, lang) {
    const extMap = {
      python: "py", py: "py",
      c: "c", cpp: "cpp", "c++": "cpp", h: "h", hpp: "hpp",
      javascript: "js", js: "js", mjs: "mjs", jsx: "jsx",
      typescript: "ts", ts: "ts", tsx: "tsx",
      json: "json", yaml: "yaml", yml: "yml", toml: "toml", xml: "xml",
      bash: "sh", sh: "sh", shell: "sh", zsh: "sh",
      powershell: "ps1", ps1: "ps1",
      sql: "sql", java: "java", go: "go", rust: "rs", rs: "rs",
      html: "html", css: "css", scss: "scss",
      md: "md", markdown: "md", txt: "txt", csv: "csv",
    };
    const ext = extMap[String(lang || "text").toLowerCase()] || "txt";
    const suggested = `aria_snippet_${Date.now().toString().slice(-5)}.${ext}`;
    const dlg = await promptInputDialog({ title: "Save Code Snippet", label1: "Filename", val1: suggested });
    if (!dlg || !dlg.val1?.trim()) return;
    try {
      const res = await api("/api/code/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: codeText, language: lang, filename: dlg.val1.trim() }),
      });
      toast(`Saved ${res.filename || "snippet"}`, "ok");
      loadArtifactsCount();
    } catch (e) {
      toast(e.message, "err");
    }
  }

  async function runCodeSnippetInAria(codeText, lang, wrapEl = null) {
    const rawLang = String(lang || "python").toLowerCase().trim();
    const cleanLang = rawLang === "ps1" ? "powershell" : rawLang;
    const runnable = ["python", "py", "c", "c++", "cpp", "powershell"].includes(cleanLang);
    if (runnable) {
      let outBox = wrapEl?.querySelector(".code-run-output");
      if (wrapEl && !outBox) {
        outBox = document.createElement("div");
        outBox.className = "code-run-output";
        wrapEl.appendChild(outBox);
      }
      if (outBox) outBox.innerHTML = `<span class="code-run-status running">Running in sandbox…</span>`;
      try {
        let res = await api("/api/code/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: codeText, language: cleanLang }),
        });
        if (res?.requires_approval) {
          const ok = await confirmDialog(
            "Sandbox Code Execution",
            res.reason || "Allow executing this code snippet inside ARIA's workspace sandbox?"
          );
          if (!ok) {
            if (outBox) outBox.innerHTML = `<span class="code-run-status err">Execution cancelled by user.</span>`;
            return;
          }
          res = await api("/api/code/run", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code: codeText, language: cleanLang, confirmed: true }),
          });
        }
        const statusCls = res.success ? "ok" : "err";
        const statusTxt = res.success ? "Completed" : "Failed";
        const bodyTxt = res.success ? (res.output || "(no stdout)") : (res.error || res.output || "Execution failed.");
        if (outBox) {
          outBox.innerHTML =
            `<div class="code-run-head"><span class="code-run-status ${statusCls}">${esc(statusTxt)}</span>` +
            `<button type="button" class="tiny-btn act-dismiss-run">Hide</button></div>` +
            `<pre class="code-run-pre">${esc(bodyTxt)}</pre>`;
          outBox.querySelector(".act-dismiss-run")?.addEventListener("click", () => outBox.remove());
        } else {
          toast(res.success ? "Code ran cleanly." : (res.error || "Execution failed."), res.success ? "ok" : "err");
        }
        return;
      } catch (e) {
        if (outBox) {
          outBox.innerHTML = `<span class="code-run-status err">${esc(e.message || "Sandbox run failed")}</span>`;
          return;
        }
        toast(e.message || "Sandbox run failed", "err");
        return;
      }
    }
    if (state.isExecuting) {
      toast("A task is already running. Wait or stop it first.", "err");
      return;
    }
    executeCommand(`Run this ${lang} code and show the output:\n\`\`\`${lang}\n${codeText}\n\`\`\``);
  }

  function renderRichMarkdownElement(targetEl, raw, streaming = false) {
    if (!targetEl) return;
    if (window.AriaMarkdown?.renderInto) {
      window.AriaMarkdown.renderInto(targetEl, raw, {
        streaming,
        onSaveCode: saveCodeSnippetToFile,
        onRunCode: runCodeSnippetInAria,
      });
      return;
    }
    targetEl.innerHTML = `<pre style="white-space:pre-wrap">${esc(raw)}</pre>`;
  }

  function renderMarkdown(raw) {
    const tmp = document.createElement("div");
    renderRichMarkdownElement(tmp, raw, false);
    return tmp.innerHTML;
  }

  function formatRelTime(ts) {
    if (!ts) return "";
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - Number(ts)));
    if (diff < 60) return "just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return new Date(Number(ts) * 1000).toLocaleDateString();
  }

  // ── Network Helpers, Toast & Modals ────────────────────────────────────────
  async function api(url, opts = {}) {
    const mergedOpts = { credentials: "same-origin", ...opts };
    const headers = new Headers(opts.headers || {});
    const savedTok = localStorage.getItem("aria_companion_token") || "";
    if (savedTok && !headers.has("Authorization")) {
      headers.set("Authorization", `Bearer ${savedTok}`);
    }
    mergedOpts.headers = headers;
    let res;
    try {
      res = await fetch(url, mergedOpts);
      state.backendOnline = true;
    } catch (netErr) {
      state.backendOnline = false;
      throw new Error("Cannot reach ARIA local backend.");
    }
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (res.status === 401 && !url.includes("/api/companion/pair/") && !url.includes("/api/companion/session")) {
      clearSessionOnLogout(true);
    }
    if (!res.ok) {
      throw new Error(data.error || data.message || `HTTP ${res.status}`);
    }
    return data;
  }

  function clearSessionOnLogout(fromUnauthorized = false) {
    try { localStorage.removeItem("aria_companion_token"); } catch (_) {}
    try { localStorage.removeItem("aria_active_conv_id"); } catch (_) {}
    if (state.activeEventSource) {
      try { state.activeEventSource.close(); } catch (_) {}
      state.activeEventSource = null;
    }
    if (state.logsEventSource) {
      try { state.logsEventSource.close(); } catch (_) {}
      state.logsEventSource = null;
    }
    if (state._companionEs) {
      try { state._companionEs.close(); } catch (_) {}
      state._companionEs = null;
    }
    state.activeConversationId = "";
    state.activeStreamTaskId = "";
    state.activeTask = null;
    state.activePermId = null;
    state.isExecuting = false;
    state.isPaused = false;
    state.conversations = [];
    state.artifacts = [];
    state.projects = [];
    state.bookmarks = [];
    state.workflows = [];
    state.attachments = [];
    state.citedVaultDocs = [];
    state._seenPermIds?.clear?.();
    const list = $("#messages-list");
    if (list) list.innerHTML = "";
    [
      "#tasks-history-list",
      "#artifacts-grid",
      "#memory-list",
      "#bookmarks-list",
      "#vault-folders-list",
      "#vault-results-list",
      "#todos-list",
      "#queue-list",
      "#undo-list",
      "#workflows-list",
      "#paired-devices-list",
    ].forEach((sel) => {
      const el = $(sel);
      if (el) el.innerHTML = "";
    });
    $("#empty-welcome")?.classList.remove("hidden");
    $("#modal-permission")?.classList.add("hidden");
    $("#btn-companion-logout")?.classList.add("hidden");
    $("#btn-mobile-logout")?.classList.add("hidden");
    if (fromUnauthorized || state.isRemoteSession) {
      $("#modal-pair")?.classList.remove("hidden");
    }
  }

  async function withBusy(btn, fn, busyLabel = "") {
    if (!btn || btn.disabled) return;
    const prevText = btn.textContent;
    btn.disabled = true;
    if (busyLabel) btn.textContent = busyLabel;
    try {
      return await fn();
    } finally {
      if (btn.isConnected) {
        btn.disabled = false;
        if (busyLabel) btn.textContent = prevText;
      }
    }
  }

  async function copyTextSafe(text, okMsg = "") {
    const ok = window.AriaMarkdown?.copyText
      ? await window.AriaMarkdown.copyText(text)
      : false;
    if (ok) {
      if (okMsg) toast(okMsg, "ok");
    } else {
      toast("Clipboard unavailable — select text and copy manually.", "warn");
    }
    return ok;
  }

  function toast(msg, kind = "ok") {
    const region = $("#toast-region");
    if (!region) return;
    const text = String(msg ?? "");
    const existing = Array.from(region.querySelectorAll(".toast")).find((el) => el.textContent === text);
    if (existing) existing.remove();
    while (region.children.length >= 3) {
      region.firstElementChild?.remove();
    }
    const box = document.createElement("div");
    box.className = `toast ${kind}`;
    if (kind === "err") box.setAttribute("role", "alert");
    box.textContent = text;
    region.appendChild(box);
    setTimeout(() => box.remove(), 3400);
  }
  window.ariaToast = toast;

  function restoreModalFocus() {
    const prev = state._lastFocusEl;
    state._lastFocusEl = null;
    if (prev && typeof prev.focus === "function" && prev.isConnected) {
      try { prev.focus(); } catch (_) {}
    }
  }

  let _confirmResolver = null;
  function confirmDialog(title, message) {
    if (_confirmResolver) {
      const prev = _confirmResolver;
      _confirmResolver = null;
      prev(false);
    }
    state._lastFocusEl = document.activeElement;
    $("#confirm-title").textContent = title;
    $("#confirm-message").textContent = message;
    $("#modal-confirm").classList.remove("hidden");
    $("#btn-confirm-ok")?.focus();
    return new Promise((resolve) => {
      _confirmResolver = resolve;
    });
  }

  function resolveConfirm(val) {
    $("#modal-confirm").classList.add("hidden");
    if (_confirmResolver) {
      const r = _confirmResolver;
      _confirmResolver = null;
      r(val);
    }
    restoreModalFocus();
  }

  let _inputDlgResolver = null;
  function promptInputDialog({ title, label1, val1 = "", label2 = null, val2 = "", allowEmpty = false }) {
    if (_inputDlgResolver) {
      const prev = _inputDlgResolver;
      _inputDlgResolver = null;
      prev(null);
    }
    state._lastFocusEl = document.activeElement;
    $("#input-dlg-title").textContent = title;
    $("#input-dlg-label1").childNodes[0].textContent = label1 + " ";
    const inp1 = $("#input-dlg-val1");
    inp1.value = val1;
    inp1.required = !allowEmpty;
    if (label2) {
      $("#input-dlg-label2").classList.remove("hidden");
      $("#input-dlg-label2").childNodes[0].textContent = label2 + " ";
      $("#input-dlg-val2").value = val2;
    } else {
      $("#input-dlg-label2").classList.add("hidden");
      $("#input-dlg-val2").value = "";
    }
    $("#modal-input-dialog").classList.remove("hidden");
    inp1.focus();
    return new Promise((resolve) => {
      _inputDlgResolver = resolve;
    });
  }

  function closeInputDialog(result = null) {
    $("#modal-input-dialog").classList.add("hidden");
    if (_inputDlgResolver) {
      const r = _inputDlgResolver;
      _inputDlgResolver = null;
      r(result);
    }
    restoreModalFocus();
  }

  // ── Theme & Navigation ─────────────────────────────────────────────────────
  function applyTheme(theme) {
    state.theme = theme === "ivory" ? "ivory" : "obsidian";
    document.documentElement.setAttribute("data-theme", state.theme);
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute("content", state.theme === "ivory" ? "#F7F5F0" : "#0E0D0C");
    const sel = $("#set-theme");
    if (sel) sel.value = state.theme;
    document.dispatchEvent(new CustomEvent("aria:theme-changed", { detail: { theme: state.theme } }));
  }

  const isMobileViewport = () => Boolean(window.matchMedia && window.matchMedia("(max-width: 900px)").matches);
  const isTabletViewport = () => Boolean(window.matchMedia && window.matchMedia("(max-width: 1180px)").matches);

  function syncMobileDrawers() {
    const grid = $("#workspace-grid");
    const backdrop = $("#mobile-drawer-backdrop");
    if (!grid || !backdrop) return;
    if (!isMobileViewport()) {
      backdrop.classList.add("hidden");
      return;
    }
    const studioDrawer = $("#studio-drawer");
    if (studioDrawer && studioDrawer.style.width) {
      studioDrawer.style.width = "";
    }
    const navOpen = !grid.classList.contains("nav-collapsed");
    const inspOpen = !grid.classList.contains("insp-collapsed");
    backdrop.classList.toggle("hidden", !(navOpen || inspOpen));
  }

  function closeMobileDrawers() {
    const menu = $("#mobile-more-menu");
    if (menu && !menu.classList.contains("hidden")) {
      menu.classList.add("hidden");
      $("#btn-mobile-more")?.setAttribute("aria-expanded", "false");
    }
    if (!isMobileViewport()) return;
    const grid = $("#workspace-grid");
    grid?.classList.add("nav-collapsed", "insp-collapsed");
    state.inspectorPinned = false;
    syncMobileDrawers();
  }

  function closeLogsStream() {
    if (state.logsEventSource) {
      try { state.logsEventSource.close(); } catch (_) {}
      state.logsEventSource = null;
    }
  }

  function switchView(view, settingsSec = null) {
    closeMobileDrawers();
    if (view !== "settings") closeLogsStream();
    const prevView = state.view;
    state.view = view;
    $("#app-shell")?.setAttribute("data-view", view);
    const grid = $("#workspace-grid");
    if (grid && !isMobileViewport()) {
      if (prevView === "command" && view !== "command") {
        state._inspOpenBeforeSubView = !grid.classList.contains("insp-collapsed");
        grid.classList.add("insp-collapsed");
      } else if (view !== "command") {
        grid.classList.add("insp-collapsed");
      } else if (prevView !== "command" && view === "command") {
        if (state._inspOpenBeforeSubView && !isTabletViewport()) {
          grid.classList.remove("insp-collapsed");
        } else if (state.inspectorPinned && !isTabletViewport()) {
          grid.classList.remove("insp-collapsed");
        }
      }
    }
    $$(".nav-tab").forEach((b) => {
      const act = b.dataset.view === view;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    $$(".view-panel").forEach((p) => p.classList.toggle("active", p.id === `view-${view}`));
    window.AriaAtelier?.syncSliders?.();
    renderActiveTaskBanner();
    if (view === "command" && state.activeConversationId) {
      // Reconcile latest state when returning to Command
      syncActiveStateAndUI();
    } else if (view === "artifacts") {
      loadArtifacts();
    } else if (view === "memory") {
      if (window.AriaAtelier?.switchLibraryTab) {
        window.AriaAtelier.switchLibraryTab(state.libraryTab || "memories");
      } else {
        loadMemories();
      }
    } else if (view === "settings") {
      if (settingsSec) {
        state.settingsSec = settingsSec;
        $$(".subnav-btn").forEach((b) => {
          const on = b.dataset.sec === settingsSec;
          b.classList.toggle("active", on);
          b.setAttribute("aria-selected", String(on));
        });
        $$(".setting-section").forEach((s) => s.classList.toggle("active", s.id === settingsSec));
      }
      refreshCurrentSettingsTab();
    }
  }

  function syncTtsPillUI(enabled) {
    const on = Boolean(enabled);
    const pill = $("#tts-pill-status");
    if (pill) {
      pill.textContent = on ? "TTS On" : "TTS Off";
      pill.classList.toggle("is-on", on);
      pill.setAttribute("aria-pressed", String(on));
    }
    const cb = $("#set-tts");
    if (cb) cb.checked = on;
  }

  function applySettingsSearch(rawQuery) {
    const q = String(rawQuery || "").trim().toLowerCase();
    const sections = $$("#view-settings .setting-section");
    const subnavBtns = $$("#view-settings .subnav-btn");
    const emptyEl = $("#settings-search-empty");
    if (!q) {
      sections.forEach((sec) => {
        sec.classList.toggle("active", sec.id === state.settingsSec);
        sec.querySelectorAll(".setting-row, .shortcut-row").forEach((r) => r.classList.remove("search-hidden"));
      });
      subnavBtns.forEach((b) => {
        b.classList.remove("hidden");
        const on = b.dataset.sec === state.settingsSec;
        b.classList.toggle("active", on);
        b.setAttribute("aria-selected", String(on));
      });
      emptyEl?.classList.add("hidden");
      return;
    }
    let totalMatches = 0;
    const matchedSecs = new Set();
    sections.forEach((sec) => {
      const headingTxt = (sec.querySelector("h2")?.textContent || "").toLowerCase() + " " + (sec.querySelector(".section-lead")?.textContent || "").toLowerCase();
      const rows = Array.from(sec.querySelectorAll(".setting-row, .shortcut-row"));
      let secMatches = 0;
      if (rows.length) {
        rows.forEach((row) => {
          const hit = row.textContent.toLowerCase().includes(q) || headingTxt.includes(q);
          row.classList.toggle("search-hidden", !hit);
          if (hit) secMatches += 1;
        });
      } else if (headingTxt.includes(q) || sec.textContent.toLowerCase().includes(q)) {
        secMatches = 1;
      }
      sec.classList.toggle("active", secMatches > 0);
      if (secMatches > 0) {
        matchedSecs.add(sec.id);
        totalMatches += secMatches;
      }
    });
    subnavBtns.forEach((b) => {
      b.classList.toggle("hidden", !matchedSecs.has(b.dataset.sec));
    });
    emptyEl?.classList.toggle("hidden", totalMatches > 0);
  }

  function switchSettingsSection(secId) {
    const searchInp = $("#settings-search");
    if (searchInp && searchInp.value.trim()) {
      searchInp.value = "";
      applySettingsSearch("");
    }
    if (secId !== "sec-logs") closeLogsStream();
    state.settingsSec = secId;
    $$(".subnav-btn").forEach((b) => {
      const on = b.dataset.sec === secId;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", String(on));
    });
    $$(".setting-section").forEach((s) => s.classList.toggle("active", s.id === secId));
    refreshCurrentSettingsTab();
  }

  function refreshCurrentSettingsTab() {
    loadSettings(false);
    if (state.settingsSec === "sec-privacy") {
      loadCompanionInfo();
      loadMcpServers();
    } else if (state.settingsSec === "sec-storage") loadStorage();
    else if (state.settingsSec === "sec-diagnostics") loadDiagnostics();
    else if (state.settingsSec === "sec-audit") loadAudit();
    else if (state.settingsSec === "sec-voice") loadVoiceSection();
    else if (state.settingsSec === "sec-models") loadModelsSection();
    else if (state.settingsSec === "sec-logs") connectLogStream();
  }

  // ── Persistent Active-Task Indicator & State Reconciliation ────────────────
  function renderActiveTaskBanner() {
    const banner = $("#active-task-banner");
    const t = state.activeTask;
    const isActive = Boolean(t && ACTIVE_STATES.has(String(t.state || "").toUpperCase()));
    const viewingActiveChat = state.view === "command" && t && state.activeConversationId === t.conversation_id;

    if (!isActive || viewingActiveChat) {
      banner.classList.add("hidden");
      return;
    }

    banner.classList.remove("hidden");
    const conv = state.conversations.find((c) => c.id === t.conversation_id);
    const convTitle = conv?.title && conv.title !== "New Chat" ? conv.title : "";
    const title = convTitle || t.command || "Active Task";
    const st = String(t.state || "EXECUTING").toUpperCase();
    $("#atb-title").textContent = title.slice(0, 42);
    const badge = $("#atb-state");
    badge.textContent = st;
    badge.className = `state-badge ${st.toLowerCase()}`;
    $("#atb-op").textContent = t.current_operation || "Running...";

    const paused = st === "PAUSED" || Boolean(t.is_paused);
    $("#btn-atb-pause").classList.toggle("hidden", paused);
    $("#btn-atb-resume").classList.toggle("hidden", !paused);
  }

  async function syncActiveStateAndUI() {
    try {
      const act = await api("/api/active_state");
      state.activeTask = act.active_task || null;
      state.isExecuting = Boolean(act.is_executing);
      state.isPaused = Boolean(act.is_paused);

      if (state.activeTask && ACTIVE_STATES.has(state.activeTask.state)) {
        const after = state.lastEventSeq[state.activeTask.task_id] || 0;
        if (state.activeStreamTaskId !== state.activeTask.task_id || !state.activeEventSource) {
          connectTaskStream(state.activeTask.task_id, after, state.activeTask.conversation_id || "", state.activeTask);
        }
      }
      renderActiveTaskBanner();

      // If currently viewing the conversation that owns activeTask, ensure controls match
      if (state.activeTask && state.activeTask.conversation_id === state.activeConversationId) {
        applyTaskSnapshotToInspector(state.activeTask);
        setExecutionUI(
          ACTIVE_STATES.has(state.activeTask.state),
          state.activeTask.state,
          state.activeTask.state.toLowerCase(),
          state.activeTask.started_at ? state.activeTask.started_at * 1000 : null
        );
        const streamKey = buildStreamKey(state.activeTask.conversation_id, state.activeTask.task_id);
        const liveCard = $("#messages-list").querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`);
        if (liveCard) {
          const st = state.taskStreamState[state.activeTask.task_id];
          if (st) renderLiveCardFromStreamState(liveCard, st, true);
        } else if (state.activeTask.streamed_text || (state.activeTask.components || []).length) {
          const st = state.taskStreamState[state.activeTask.task_id] || {
            convId: state.activeTask.conversation_id,
            text: state.activeTask.streamed_text || "",
            components: state.activeTask.components || [],
            activity: state.activeTask.activity || [],
            artifacts: state.activeTask.artifacts || [],
            attachments: state.activeTask.attachments || [],
          };
          state.taskStreamState[state.activeTask.task_id] = st;
          const card = ensureLiveAssistantCardForTask(state.activeTask.task_id, state.activeTask.conversation_id);
          renderLiveCardFromStreamState(card, st, true);
        } else {
          updateLiveChatProgress(state.activeTask.current_operation || "Working...", state.activeTask.state);
        }
      }
    } catch (_) {}
  }

  // ── Status & Diagnostics Polling (Zero Idle Overhead When Hidden) ──────────
  async function refreshStatus() {
    try {
      const s = await api("/api/status");
      $("#status-dot").className = "dot " + (s.is_executing ? "running" : s.ollama_online ? "online" : "");
      document.documentElement.dataset.engineState = s.is_executing ? "running" : s.ollama_online ? "online" : "offline";
      $("#status-model").textContent = s.current_model || "offline";
      $("#status-profile").textContent = (s.effective_profile || s.profile || "balanced").replace(/^./, (c) => c.toUpperCase());
      const tps = s.stats?.last_tokens_per_sec || s.stats?.avg_tokens_per_sec || 0;
      const tpsEl = $("#status-tps");
      if (tpsEl) {
        tpsEl.textContent = tps ? `${tps} tok/s` : (s.ollama_online ? "Ready" : "Offline");
        tpsEl.classList.toggle("is-offline", !s.ollama_online);
      }

      const eff = s.effective_profile || s.profile || "balanced";
      state.effectiveProfile = eff;
      state.currentModel = s.current_model || "";
      state.effectiveModel = s.effective_model || state.currentModel;
      if (Array.isArray(s.models_detailed) && s.models_detailed.length) {
        state.modelsDetailed = s.models_detailed;
      } else if (Array.isArray(s.models) && s.models.length && !state.modelsDetailed.length) {
        state.modelsDetailed = s.models.map((name) => ({ name }));
      }
      renderPopoverModelSwitcher();
      $$(".prof-btn").forEach((b) => b.classList.toggle("active", b.dataset.prof === eff));
      if (!state.isRemoteSession && s.theme && s.theme !== state.theme) applyTheme(s.theme);

      state.isExecuting = Boolean(s.is_executing);
      state.isPaused = Boolean(s.is_paused);
      if (s.active_task) {
        state.activeTask = { ...(state.activeTask || {}), ...s.active_task };
      } else if (!s.is_executing) {
        state.activeTask = null;
      }
      renderActiveTaskBanner();

      const banner = $("#profile-adaptation-banner");
      if (banner) {
        banner.textContent = `Active Mode: ${eff.toUpperCase()} (${s.adaptation_reason || "Normal headroom"}) — Configured Model: ${s.current_model}`;
      }
      return s;
    } catch (_) {
      $("#status-dot").className = "dot";
      document.documentElement.dataset.engineState = "offline";
      const tpsEl = $("#status-tps");
      if (tpsEl) {
        tpsEl.textContent = "Reconnecting…";
        tpsEl.classList.add("is-offline");
      }
      return null;
    }
  }

  async function refreshMiniTelemetry() {
    if (document.hidden) return;
    try {
      const d = await api("/api/diagnostics");
      const live = d.live || {};
      const gpu = live.gpu || {};
      $("#mini-ram").textContent = live.ram_free_gb != null ? `${Number(live.ram_free_gb).toFixed(1)}G free` : "—";
      $("#mini-vram").textContent = gpu.available ? `${Math.round(gpu.vram_used_mb || 0)}M` : "CPU";
      $("#mini-cpu").textContent = live.cpu_percent != null ? `${Math.round(live.cpu_percent)}%` : "—";
    } catch (_) {}
  }

  // ── Command Feed, Live Progress & Attachments ──────────────────────────────
  function renderAttachments() {
    const tray = $("#attachments-tray");
    const hasCited = Boolean(state.citedVaultDocs && state.citedVaultDocs.length);
    if (!state.attachments.length && !hasCited) {
      tray.classList.add("hidden");
      tray.innerHTML = "";
      return;
    }
    tray.classList.remove("hidden");
    tray.innerHTML = state.attachments
      .map((a, idx) => {
        const ext = (String(a.name || "").split(".").pop() || "FILE").slice(0, 6).toUpperCase();
        return `<span class="attach-chip"><span class="attach-badge">${esc(ext)}</span><button type="button" class="open-att-studio" data-path="${esc(a.path || "")}" data-name="${esc(a.name || "")}" title="Preview/inspect in Studio">${esc(a.name)}</button><button type="button" class="rm-att" data-idx="${idx}" title="Remove">✕</button></span>`;
      })
      .join("");
    tray.querySelectorAll(".rm-att").forEach((btn) => {
      btn.onclick = () => {
        state.attachments.splice(Number(btn.dataset.idx), 1);
        renderAttachments();
      };
    });
    tray.querySelectorAll(".open-att-studio").forEach((btn) => {
      btn.onclick = () => {
        if (btn.dataset.path && typeof window.openPathInStudio === "function") {
          window.openPathInStudio(btn.dataset.path, btn.dataset.name);
        }
      };
    });
    window.AriaAtelier?.renderCitedVaultChips?.();
  }

  window.ariaHandleNativeDrop = function (paths) {
    if (!Array.isArray(paths)) return;
    let added = 0;
    for (const p of paths) {
      const name = String(p).split(/[\\/]/).pop() || String(p);
      if (!state.attachments.some((a) => a.path === p)) {
        state.attachments.push({ name, path: String(p) });
        added++;
      }
    }
    renderAttachments();
    if (added) toast(`Attached ${added} local file(s).`);
  };

  async function uploadBrowserFiles(fileList) {
    if (!fileList || !fileList.length) return;
    const fd = new FormData();
    for (const f of fileList) fd.append("files", f);
    try {
      const res = await api("/api/attachments", { method: "POST", body: fd });
      for (const f of res.files || []) {
        if (!state.attachments.some((a) => a.path === f.path)) {
          state.attachments.push(f);
        }
      }
      renderAttachments();
      toast(`Attached ${(res.files || []).length} file(s).`);
    } catch (e) {
      toast(`Attachment upload failed: ${e.message}`, "err");
    }
  }

  function removeLiveChatProgress() {
    const existing = $("#live-chat-progress-card");
    if (existing) existing.remove();
  }

  function updateLiveChatProgress(message, statusText = "EXECUTING") {
    $("#empty-welcome").classList.add("hidden");
    const list = $("#messages-list");
    let card = $("#live-chat-progress-card");
    if (!card) {
      card = document.createElement("div");
      card.id = "live-chat-progress-card";
      card.className = "msg-card live-progress";
      list.appendChild(card);
    }
    card.innerHTML = `
      <div class="msg-meta">
        <strong>ARIA</strong>
        <span class="state-badge ${esc(String(statusText).toLowerCase())}">${esc(statusText)}</span>
      </div>
      <div class="live-status-line">
        <span class="dot running"></span>
        <span>${esc(message || "Working on your request...")}</span>
      </div>
    `;
    const feed = $("#chat-feed");
    feed.scrollTop = feed.scrollHeight;
  }

  function renderActivityAccordion(card, activityItems) {
    if (!card || !Array.isArray(activityItems) || !activityItems.length) return;
    let acc = card.querySelector(".activity-accordion");
    if (!acc) {
      acc = document.createElement("details");
      acc.className = "activity-accordion";
      const body = card.querySelector(".msg-body");
      if (body) card.insertBefore(acc, body);
      else card.appendChild(acc);
    }
    const isDoneStep = (it) => ["done", "completed", "ok", "verified"].includes(String(it?.status || "").toLowerCase());
    const doneCnt = activityItems.filter(isDoneStep).length;
    const failCnt = activityItems.filter((it) => String(it?.status || "").toLowerCase() === "failed").length;
    const latest = activityItems[activityItems.length - 1]?.label || "Execution Steps";
    const summaryLabel = failCnt
      ? `Activity (${doneCnt}/${activityItems.length} completed, ${failCnt} issue)`
      : `Execution Activity • ${doneCnt}/${activityItems.length} • ${latest}`;
    acc.innerHTML =
      `<summary><span>${esc(summaryLabel)}</span><span class="canvas-sub">Details</span></summary>` +
      `<div class="activity-list">${activityItems
        .map((it) => {
          const st = String(it.status || "completed").toLowerCase();
          const ic = isDoneStep(it) ? "✓" : st === "failed" ? "✗" : "●";
          return `<div class="activity-item ${esc(isDoneStep(it) ? "completed" : st)}"><span class="act-dot">${ic}</span><span>${esc(it.label || "")}</span>${it.detail ? `<span class="act-err">${esc(it.detail)}</span>` : ""}</div>`;
        })
        .join("")}</div>`;
  }

  function persistMessageWidgetState(messageId, template, widgetState) {
    if (!messageId || typeof messageId !== "number") return;
    api(`/api/messages/${encodeURIComponent(messageId)}/widget_state`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ widget_state: { template, ...widgetState } }),
    }).catch(() => {});
  }

  function renderArtifactsIntoCard(card, artifacts) {
    const old = card.querySelector(".msg-artifacts-strip");
    if (old) old.remove();
    if (!Array.isArray(artifacts) || !artifacts.length) return;

    const strip = document.createElement("div");
    strip.className = "msg-artifacts-strip";
    strip.innerHTML = artifacts
      .map((a) => {
        const sizeTxt = a.size_bytes ? ` • ${(Number(a.size_bytes) / 1024).toFixed(1)} KB` : "";
        return (
          `<div class="art-chip">` +
          `<span class="art-name">${esc(a.name || "Artifact")}<small class="canvas-sub">${esc(sizeTxt)}</small></span>` +
          `<button type="button" class="tiny-btn art-open-inline" data-path="${esc(a.file_path)}">Open</button>` +
          (a.id ? `<a class="tiny-btn" href="/api/artifacts/download/${encodeURIComponent(a.id)}" download="${esc(a.name || "artifact")}">Download</a>` : "") +
          `<button type="button" class="tiny-btn art-reveal-inline" data-path="${esc(a.file_path)}">Folder</button>` +
          `<button type="button" class="tiny-btn art-copy-inline" data-path="${esc(a.file_path)}">Copy Path</button>` +
          (a.id ? `<button type="button" class="tiny-btn art-rename-inline" data-id="${esc(a.id)}" data-name="${esc(a.name)}">Rename</button>` : "") +
          `</div>`
        );
      })
      .join("");

    strip.querySelectorAll(".art-open-inline").forEach((b) => (b.onclick = () => openArtifactOnDisk(b.dataset.path)));
    strip.querySelectorAll(".art-reveal-inline").forEach((b) => (b.onclick = () => revealArtifactOnDisk(b.dataset.path)));
    strip.querySelectorAll(".art-copy-inline").forEach((b) => {
      b.onclick = () => copyTextSafe(b.dataset.path || "", "Copied file path");
    });
    strip.querySelectorAll(".art-rename-inline").forEach((b) => {
      b.onclick = async () => {
        const dlg = await promptInputDialog({ title: "Rename Artifact", label1: "New filename", val1: b.dataset.name });
        if (!dlg || !dlg.val1?.trim() || dlg.val1.trim() === b.dataset.name) return;
        try {
          const res = await api(`/api/artifacts/${encodeURIComponent(b.dataset.id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: dlg.val1.trim() }),
          });
          if (res.artifact) {
            const idx = artifacts.findIndex((x) => x.id === b.dataset.id);
            if (idx >= 0) artifacts[idx] = res.artifact;
            renderArtifactsIntoCard(card, artifacts);
            toast(`Renamed to ${res.artifact.name}`, "ok");
          }
        } catch (e) {
          toast(e.message, "err");
        }
      };
    });
    card.appendChild(strip);
  }

  function attachAssistantActionBar(card, rawMarkdown, cmdForRegen = "", attachmentsForRegen = []) {
    const prev = card.querySelector(".msg-action-bar");
    if (prev) prev.remove();
    const bar = document.createElement("div");
    bar.className = "msg-action-bar";
    bar.innerHTML =
      `<button type="button" class="tiny-btn act-copy-msg">Copy</button>` +
      `<button type="button" class="tiny-btn act-export-md">Export .md</button>` +
      `<button type="button" class="tiny-btn act-save-mem">Save Note</button>` +
      (cmdForRegen ? `<button type="button" class="tiny-btn act-regen">Regenerate</button>` : "");

    bar.querySelector(".act-copy-msg").onclick = async (e) => {
      const btn = e.currentTarget;
      const ok = await copyTextSafe(rawMarkdown || "");
      btn.textContent = ok ? "Copied" : "Copy failed";
      setTimeout(() => (btn.textContent = "Copy"), 1300);
    };
    bar.querySelector(".act-export-md").onclick = () => {
      const blob = new Blob([rawMarkdown || ""], { type: "text/markdown;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `aria_response_${Date.now()}.md`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1500);
    };
    bar.querySelector(".act-save-mem").onclick = async () => {
      const snippet = String(rawMarkdown || "").slice(0, 600).trim();
      if (!snippet) return;
      const slug = snippet
        .replace(/^#+\s*/m, "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "_")
        .replace(/^_+|_+$/g, "")
        .slice(0, 40) || "note";
      const key = `${slug}_${Date.now().toString(36).slice(-4)}`;
      try {
        await api("/api/memory", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key, category: "notes", content: snippet, importance: 3 }),
        });
        toast("Saved note to Library Memories", "ok");
      } catch (e) {
        toast(e.message, "err");
      }
    };
    const regenBtn = bar.querySelector(".act-regen");
    if (regenBtn) {
      regenBtn.onclick = async () => {
        const hasSideEffect = /\b(open|launch|create|write|delete|remove|run|play|save|close|word|excel|chrome|edge)\b/i.test(cmdForRegen);
        if (hasSideEffect) {
          const ok = await confirmDialog(
            "Re-run Action Command?",
            `This command performs computer/file/browser actions:\n"${cmdForRegen}"\n\nRe-run it now?`
          );
          if (!ok) return;
        }
        executeCommand(cmdForRegen, { attachments: Array.isArray(attachmentsForRegen) ? attachmentsForRegen : [] });
      };
    }
    card.appendChild(bar);
  }

  function syncInspectorVisibility(mode) {
    const grid = $("#workspace-grid");
    if (!grid) return;
    if (mode === "open_action") {
      if (!isMobileViewport() || state.inspectorPinned) {
        grid.classList.remove("insp-collapsed");
        if (isMobileViewport()) grid.classList.add("nav-collapsed");
      }
    } else if (mode === "collapse_unless_pinned") {
      if (!state.inspectorPinned) grid.classList.add("insp-collapsed");
    }
    syncMobileDrawers();
  }

  function sendRenderAck(taskId, messageId, rendered, count, errors = [], msgCard = null, totalCount = null, failedComponents = [], componentResults = []) {
    if (!taskId && typeof messageId !== "number") return;
    const tot = Number(totalCount ?? count ?? 0);
    fetch("/api/messages/render_ack", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        task_id: taskId || "",
        conversation_id: state.activeConversationId || "",
        message_id: typeof messageId === "number" ? messageId : undefined,
        rendered: Boolean(rendered),
        component_count: tot,
        rendered_count: Number(count || 0),
        failed_components: Array.isArray(failedComponents) ? failedComponents : [],
        components: Array.isArray(componentResults) ? componentResults : [],
        error: Array.isArray(errors) ? errors.join("; ") : String(errors || ""),
      }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((res) => {
        if (msgCard) {
          const strip = msgCard.querySelector(".exec-summary-strip");
          if (strip && res?.verification) {
            const st = String(res.verification.overall_status || "").toLowerCase();
            if (!res.rendered || !rendered || res.verification.frontend_render_error) {
              strip.className = "exec-summary-strip tone-failed";
              strip.innerHTML = `<strong>Render Failed</strong><span>• ${esc(res.verification.summary || "Component failed to mount")}</span>`;
            } else if (st === "partial" || st === "partially_completed") {
              strip.className = "exec-summary-strip tone-partial";
              strip.innerHTML = `<strong>Partially Completed</strong><span>• ${esc(res.verification.summary || `${count}/${tot} rendered`)}</span>`;
            } else if (res.verification.verified && st !== "failed") {
              const basis = String(res.verification.verified_basis || "").toLowerCase();
              const isResp = basis === "response_delivered" && tot === 0;
              strip.className = `exec-summary-strip ${isResp ? "tone-neutral" : "tone-verified"}`;
              strip.innerHTML = `<strong>${isResp ? "Response Delivered" : "Verified Output"}</strong><span>• ${tot} visual${tot > 1 ? "s" : ""}</span>`;
            }
          }
        }
        if (!rendered && res && msgCard) {
          const bodyEl = msgCard.querySelector(".msg-body");
          if (bodyEl && !msgCard.querySelector(".render-fail-banner")) {
            const failBanner = document.createElement("div");
            failBanner.className = "render-fail-banner";
            failBanner.innerHTML = `<strong>Visual Preview Unavailable:</strong> ${esc(
              (Array.isArray(errors) && errors.length ? errors.join("; ") : res.verification?.summary) ||
                "Interactive component could not render in the viewport."
            )}`;
            bodyEl.insertBefore(failBanner, bodyEl.firstChild);
          }
          if (taskId && taskId === state.activeStreamTaskId || (res.verification && state.selectedTaskId === taskId)) {
            setExecutionUI(false, "FAILED", "failed");
            syncInspectorVisibility("open_action");
          }
        }
      })
      .catch(() => {});
  }

  function safeWebUrl(raw) {
    const s = String(raw || "").trim();
    return /^https?:\/\/[^\s<>"']+$/i.test(s) ? s : "";
  }

  function linkifyWebCitations(bodyEl, webSources) {
    if (!bodyEl || !Array.isArray(webSources) || !webSources.length) return;
    const byIdx = new Map();
    webSources.forEach((s, i) => {
      const idx = Number(s?.index || (i + 1));
      const u = safeWebUrl(s?.url);
      if (idx > 0 && u) byIdx.set(idx, { ...s, url: u, index: idx });
    });
    if (!byIdx.size) return;

    const SKIP_TAGS = new Set(["CODE", "PRE", "A", "SCRIPT", "STYLE", "BUTTON", "TEXTAREA", "INPUT", "MATH", "SVG"]);
    const walker = document.createTreeWalker(bodyEl, NodeFilter.SHOW_TEXT);
    const textNodes = [];
    let cur;
    while ((cur = walker.nextNode())) {
      const p = cur.parentElement;
      if (!p || !cur.nodeValue || !/\[\d{1,2}\]/.test(cur.nodeValue)) continue;
      let skip = false;
      let el = p;
      while (el && el !== bodyEl) {
        if (SKIP_TAGS.has(el.tagName) || el.classList?.contains("katex") || el.classList?.contains("katex-display")) {
          skip = true;
          break;
        }
        el = el.parentElement;
      }
      if (!skip) textNodes.push(cur);
    }
    for (const node of textNodes) {
      const txt = node.nodeValue || "";
      const re = /\[(\d{1,2})\]/g;
      let last = 0;
      let m;
      let changed = false;
      const frag = document.createDocumentFragment();
      while ((m = re.exec(txt)) !== null) {
        const idx = Number(m[1]);
        const src = byIdx.get(idx);
        if (!src) continue;
        changed = true;
        if (m.index > last) frag.appendChild(document.createTextNode(txt.slice(last, m.index)));
        const a = document.createElement("a");
        a.className = "web-cite-pill";
        a.href = src.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = String(idx);
        a.title = `${src.title || src.domain || "Source"}${src.domain ? ` — ${src.domain}` : ""}`;
        a.setAttribute("aria-label", `Source ${idx}: ${src.title || src.domain || src.url}`);
        frag.appendChild(a);
        last = re.lastIndex;
      }
      if (changed) {
        if (last < txt.length) frag.appendChild(document.createTextNode(txt.slice(last)));
        node.parentNode?.replaceChild(frag, node);
      }
    }
  }

  function renderWebSourcesStrip(card, webSources, webStatus = null) {
    if (!card) return;
    const oldStrip = card.querySelector(".web-sources-strip");
    if (oldStrip) oldStrip.remove();
    const oldNote = card.querySelector(".web-offline-note");
    if (oldNote) oldNote.remove();

    const validSources = Array.isArray(webSources)
      ? webSources.filter((s) => s && safeWebUrl(s.url))
      : [];

    const insertAfterEl = card.querySelector(".web-media-slot") || card.querySelector(".canvas-slot") || card.querySelector(".msg-body");

    if (!validSources.length) {
      if (webStatus && webStatus.offline_or_failed) {
        const note = document.createElement("div");
        note.className = "web-offline-note";
        note.textContent = "Web search was unavailable — this reply was generated offline from the local model.";
        if (insertAfterEl && insertAfterEl.nextSibling) card.insertBefore(note, insertAfterEl.nextSibling);
        else card.appendChild(note);
      }
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "web-sources-strip";
    wrap.setAttribute("aria-label", "Web sources");
    wrap.innerHTML =
      `<div class="web-sources-head"><span>SOURCES</span><span class="web-sources-count">${validSources.length}</span></div>` +
      `<div class="web-sources-grid">${validSources.slice(0, 8).map((s, i) => {
        const idx = Number(s.index || (i + 1));
        const href = safeWebUrl(s.url);
        const dom = String(s.domain || "").trim();
        const title = String(s.title || dom || href).trim();
        return `<a class="web-source-chip" href="${esc(href)}" target="_blank" rel="noopener noreferrer" title="${esc(title)}">` +
          `<span class="ws-idx">${idx}</span>` +
          `<span class="ws-text"><strong class="ws-title">${esc(title)}</strong>${dom ? `<span class="ws-domain">${esc(dom)}</span>` : ""}</span>` +
          `<span class="ws-ext" aria-hidden="true">↗</span>` +
          `</a>`;
      }).join("")}</div>`;

    if (insertAfterEl && insertAfterEl.nextSibling) {
      card.insertBefore(wrap, insertAfterEl.nextSibling);
    } else {
      card.appendChild(wrap);
    }
  }

  function syncWebSearchToggleUI(enabled) {
    state.webSearchEnabled = Boolean(enabled);
    const btn = $("#btn-web-search");
    if (btn) {
      btn.setAttribute("aria-pressed", String(state.webSearchEnabled));
      btn.classList.toggle("active", state.webSearchEnabled);
    }
    const cb = $("#set-web-search-enabled");
    if (cb) cb.checked = state.webSearchEnabled;
  }

  function populateCanvasComponents(card, components, messageId = null, savedWidgetState = null, taskId = "", isHistorical = false) {
    const isWebContextComp = (c) =>
      String(c?.type || "").toLowerCase() === "image_gallery" &&
      String(c?.data?.variant || "").toLowerCase() === "web_context";

    const listAll = Array.isArray(components) ? components : [];
    const standardComps = listAll.filter((c) => !isWebContextComp(c));
    const webMediaComps = listAll.filter((c) => isWebContextComp(c));

    let slot = card.querySelector(".canvas-slot");
    if (!slot) {
      slot = document.createElement("div");
      slot.className = "canvas-slot";
      const bodyRef = card.querySelector(".msg-body");
      if (bodyRef) card.insertBefore(slot, bodyRef);
      else card.appendChild(slot);
    }
    slot.innerHTML = "";

    let webSlot = card.querySelector(".web-media-slot");
    if (webMediaComps.length) {
      if (!webSlot) {
        webSlot = document.createElement("div");
        webSlot.className = "web-media-slot";
        const bodyRef = card.querySelector(".msg-body");
        if (bodyRef && bodyRef.nextSibling) card.insertBefore(webSlot, bodyRef.nextSibling);
        else card.appendChild(webSlot);
      }
      webSlot.innerHTML = "";
    } else if (webSlot) {
      webSlot.remove();
    }

    if (!listAll.length || !window.AriaCanvas) return;
    const saveTimers = new Map();
    const wByKey = { ...(savedWidgetState?.by_key || {}) };
    if (savedWidgetState?.template && !wByKey[savedWidgetState.template]) {
      wByKey[savedWidgetState.template] = savedWidgetState;
    }
    const scheduleSave = (cid, nextState) => {
      if (!messageId || typeof messageId !== "number") return;
      const k = cid || "default";
      wByKey[k] = nextState;
      const prevTimer = saveTimers.get(k);
      if (prevTimer) clearTimeout(prevTimer);
      saveTimers.set(
        k,
        setTimeout(() => {
          saveTimers.delete(k);
          persistMessageWidgetState(messageId, k, { ...nextState, by_key: wByKey });
        }, 120)
      );
    };
    let okCount = 0;
    const errs = [];
    const failedComps = [];
    const componentResults = [];
    const mountComp = (targetSlot, comp, idx) => {
      const cid = String(comp?.component_id || `idx-${idx}`);
      const legacyKey = comp?.data?.widget_type || comp?.data?.template || comp?.type || "";
      const wState = wByKey[cid] || wByKey[legacyKey] || (savedWidgetState && !savedWidgetState.template && !savedWidgetState.by_key ? savedWidgetState : null);
      let hydrated = false;
      const renderedCard = window.AriaCanvas.renderComponent(targetSlot, comp, {
        componentId: cid,
        widgetState: wState,
        onSaveWidgetState: (nextState) => {
          if (!hydrated) return;
          scheduleSave(cid, nextState);
        },
      });
      queueMicrotask(() => { hydrated = true; });
      const ok = Boolean(renderedCard && renderedCard.dataset.renderOk === "true");
      if (ok) {
        okCount += 1;
        componentResults.push({ component_id: cid, rendered: true, error: "" });
      } else {
        const compLabel = String(comp?.title || comp?.type || "component");
        const rErr = renderedCard?.dataset?.renderError || `Failed to render ${compLabel}`;
        failedComps.push({ component_id: cid, error: rErr });
        errs.push(rErr);
        componentResults.push({ component_id: cid, rendered: false, error: rErr });
      }
    };
    standardComps.forEach((comp, idx) => mountComp(slot, comp, idx));
    webMediaComps.forEach((comp, idx) => mountComp(webSlot, comp, standardComps.length + idx));
    if (!isHistorical && listAll.length > 0 && !card.dataset.renderAckSent) {
      card.dataset.renderAckSent = "1";
      sendRenderAck(taskId, messageId, okCount > 0 && errs.length === 0, okCount, errs, card, listAll.length, failedComps, componentResults);
    }
  }

  function buildStreamKey(convId, taskId) {
    return `${String(convId || "")}::${String(taskId || "")}::assistant`;
  }

  function renderUserAttachmentsIntoCard(card, attachments) {
    const old = card.querySelector(".msg-user-attachments");
    if (old) old.remove();
    if (!Array.isArray(attachments) || !attachments.length) return;
    const strip = document.createElement("div");
    strip.className = "msg-user-attachments";
    strip.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;";
    strip.innerHTML = attachments
      .map((a) => {
        const nm = String(a?.name || (a?.path ? String(a.path).split(/[\\/]/).pop() : "attachment"));
        const ext = (nm.split(".").pop() || "FILE").slice(0, 6).toUpperCase();
        const missing = a?.exists === false;
        return `<span class="attach-chip${missing ? " missing-source" : ""}"><span class="attach-badge">${esc(ext)}</span><button type="button" class="open-att-studio" data-path="${esc(a?.path || "")}" data-name="${esc(nm)}" title="${missing ? "Source file moved or missing on disk" : "Inspect in Studio"}">${esc(nm)}${missing ? " (missing)" : ""}</button></span>`;
      })
      .join("");
    strip.querySelectorAll(".open-att-studio").forEach((btn) => {
      btn.onclick = () => {
        if (btn.dataset.path && typeof window.openPathInStudio === "function") {
          window.openPathInStudio(btn.dataset.path, btn.dataset.name);
        }
      };
    });
    const body = card.querySelector(".msg-body");
    if (body) card.insertBefore(strip, body.nextSibling);
    else card.appendChild(strip);
  }

  function appendMessage(role, content, meta = "", artifacts = [], recoveryMeta = null, richOpts = {}) {
    const trimmed = String(content || "").trim();
    if (role === "assistant" && /^(?:assistant|model|user|system)$/i.test(trimmed) && !(richOpts.components || []).length) {
      return null;
    }
    removeLiveChatProgress();
    $("#empty-welcome").classList.add("hidden");
    const list = $("#messages-list");
    if (richOpts.messageId !== undefined && richOpts.messageId !== null && String(richOpts.messageId) !== "") {
      const existingByMsg = list.querySelector(`[data-msg-id="${CSS.escape(String(richOpts.messageId))}"]`);
      if (existingByMsg) return existingByMsg;
    } else if (richOpts.streamKey) {
      const existingLive = list.querySelector(`[data-stream-key="${CSS.escape(String(richOpts.streamKey))}"]`);
      if (existingLive) return existingLive;
    }
    const card = document.createElement("div");
    card.className = role === "assistant" ? "msg-card assistant editorial" : `msg-card ${role}`;
    card.dataset.role = String(role || "");
    if (richOpts.messageId !== undefined && richOpts.messageId !== null && String(richOpts.messageId) !== "") {
      card.dataset.msgId = String(richOpts.messageId);
    }
    if (richOpts.taskId) card.dataset.taskId = String(richOpts.taskId);
    if (richOpts.streamKey) card.dataset.streamKey = String(richOpts.streamKey);

    const head = document.createElement("div");
    head.className = "msg-meta";
    head.innerHTML = `<strong>${role === "user" ? "YOU" : "ARIA"}</strong><span>${esc(meta)}</span>`;
    card.appendChild(head);

    if (role === "assistant" && Array.isArray(richOpts.activity) && richOpts.activity.length) {
      renderActivityAccordion(card, richOpts.activity);
    }

    const body = document.createElement("div");
    body.className = "msg-body";
    if (role === "user") {
      body.innerHTML = `<p>${esc(content)}</p>`;
    } else {
      renderRichMarkdownElement(body, content, false);
    }
    card.appendChild(body);

    if (role === "user" && Array.isArray(richOpts.attachments) && richOpts.attachments.length) {
      renderUserAttachmentsIntoCard(card, richOpts.attachments);
    }

    if (role === "assistant") {
      populateCanvasComponents(card, richOpts.components || [], richOpts.messageId || null, richOpts.widgetState || null, richOpts.taskId || "", Boolean(richOpts.isHistorical));
      const wSources = Array.isArray(richOpts.webSources) ? richOpts.webSources : [];
      if (wSources.length) linkifyWebCitations(body, wSources);
      renderWebSourcesStrip(card, wSources, richOpts.webSearchStatus || null);
    }
    renderArtifactsIntoCard(card, artifacts);

    if (role === "assistant" && recoveryMeta && recoveryMeta.showRecovery) {
      const cmd = recoveryMeta.command || "";
      const retryAtts = Array.isArray(recoveryMeta.attachments) ? recoveryMeta.attachments : (Array.isArray(richOpts.attachments) ? richOpts.attachments : []);
      const rec = document.createElement("div");
      rec.className = "msg-recovery-strip";
      rec.innerHTML =
        (cmd ? `<button type="button" class="tiny-btn accent rec-retry" data-cmd="${esc(cmd)}">Retry Task</button>` : "") +
        (cmd ? `<button type="button" class="tiny-btn rec-edit" data-cmd="${esc(cmd)}">Edit Instruction</button>` : "") +
        (Array.isArray(artifacts) && artifacts.length ? `<button type="button" class="tiny-btn rec-open" data-path="${esc(artifacts[0].file_path)}">Open Partial Result</button>` : "") +
        `<button type="button" class="tiny-btn rec-inspect">View Error Details</button>`;
      rec.querySelectorAll(".rec-retry").forEach((b) => (b.onclick = () => executeCommand(b.dataset.cmd, { attachments: retryAtts })));
      rec.querySelectorAll(".rec-edit").forEach((b) => {
        b.onclick = () => {
          if (retryAtts.length) {
            for (const ra of retryAtts) {
              if (ra?.path && !state.attachments.some((x) => x.path === ra.path)) state.attachments.push({ name: ra.name, path: ra.path });
            }
            renderAttachments();
          }
          $("#command-input").value = b.dataset.cmd;
          $("#command-input").focus();
        };
      });
      rec.querySelectorAll(".rec-open").forEach((b) => (b.onclick = () => openArtifactOnDisk(b.dataset.path)));
      rec.querySelectorAll(".rec-inspect").forEach((b) => {
        b.onclick = () => {
          state.inspectorPinned = true;
          syncInspectorVisibility("open_action");
        };
      });
      card.appendChild(rec);
    }

    if (role === "assistant") {
      attachAssistantActionBar(card, content, recoveryMeta?.command || richOpts.command || "", richOpts.attachments || []);
      window.AriaAtelier?.decorateAssistantMessage?.(card, content, richOpts);
    } else if (role === "user") {
      window.AriaAtelier?.attachUserMessageUI?.(card, content, richOpts.messageId || null, richOpts.attachments || []);
    }

    list.appendChild(card);
    window.AriaAtelier?.refreshTimeline?.();
    scrollFeedToBottomIfNear(true);
    return card;
  }

  // ── Execution Inspector & Task Stream Synchronization ──────────────────────
  function setExecutionUI(running, badgeText = "IDLE", badgeClass = "idle", startMs = null) {
    const hasActiveTaskAnywhere = Boolean(state.activeTask && ACTIVE_STATES.has(String(state.activeTask.state || "").toUpperCase()));
    state.isExecuting = running || hasActiveTaskAnywhere;
    $("#btn-send").classList.toggle("hidden", running);
    $("#running-controls").classList.toggle("hidden", !running);
    $("#mobile-sticky-stop")?.classList.toggle("hidden", !state.isExecuting);
    $("#btn-topbar-stop")?.classList.toggle("hidden", !state.isExecuting);
    const badge = $("#insp-state-badge");
    badge.textContent = badgeText;
    badge.className = `state-badge ${badgeClass}`;

    const paused = String(badgeText).toUpperCase() === "PAUSED" || String(badgeText).toUpperCase() === "TAKEOVER";
    $("#btn-pause").classList.toggle("hidden", paused);
    $("#btn-resume").classList.toggle("hidden", !paused);

    if (running) {
      state.taskStartTs = startMs || state.taskStartTs || Date.now();
      clearInterval(state.timerHandle);
      const tick = () => {
        const txt = `${Math.max(0, (Date.now() - state.taskStartTs) / 1000).toFixed(1)}s`;
        $("#insp-timer").textContent = txt;
        $("#atb-timer").textContent = txt;
      };
      tick();
      state.timerHandle = setInterval(tick, 250);
    } else {
      clearInterval(state.timerHandle);
      $("#control-status-bar")?.classList.add("hidden");
    }
  }

  function resetInspector(contextLabel = "") {
    $("#insp-plan-block").classList.add("hidden");
    $("#insp-plan-list").innerHTML = "";
    const tg = $("#insp-task-graph");
    if (tg) {
      tg.innerHTML = "";
      tg.classList.add("hidden");
    }
    $("#insp-steps-list").innerHTML = `<div class="empty-hint">Live tool calls, safety checks, recovery attempts, and disk verification results appear here.</div>`;
    $("#insp-verify-block").classList.add("hidden");
    $("#insp-verify-checks").innerHTML = "";
    $("#insp-timer").textContent = "0.0s";
    const lbl = $("#insp-context-label");
    if (contextLabel) {
      lbl.textContent = `Task: ${contextLabel}`;
      lbl.classList.remove("hidden");
    } else {
      lbl.classList.add("hidden");
    }
  }

  function addStepCard(stepNum, tool, statusClass, detail) {
    const container = $("#insp-steps-list");
    const emptyHint = container.querySelector(".empty-hint");
    if (emptyHint) emptyHint.remove();

    let card = container.querySelector(`[data-step="${stepNum}"]`);
    if (!card) {
      card = document.createElement("div");
      card.dataset.step = String(stepNum);
      container.appendChild(card);
    }
    card.className = `step-card ${statusClass}`;
    card.innerHTML = `<div class="step-head"><span>#${stepNum} ${esc(tool)}</span><span>${statusClass === "ok" ? "✓" : statusClass === "err" ? "✗" : "…"}</span></div><div class="step-out">${esc(detail)}</div>`;
    container.scrollTop = container.scrollHeight;
  }

  function applyTaskSnapshotToInspector(snap) {
    if (!snap) {
      resetInspector("");
      setExecutionUI(false, "IDLE", "idle");
      return;
    }
    resetInspector(snap.command || "");
    if (Array.isArray(snap.plan) && snap.plan.length) {
      $("#insp-plan-block").classList.remove("hidden");
      $("#insp-plan-list").innerHTML = snap.plan.map((s) => `<li><strong>${esc(s.tool || "step")}:</strong> ${esc(s.title)}</li>`).join("");
    }
    if (Array.isArray(snap.task_graph) && snap.task_graph.length) {
      $("#insp-plan-block").classList.remove("hidden");
      window.AriaAtelier?.renderTaskGraphChecklist?.($("#insp-task-graph"), snap.task_id || "", snap.task_graph);
    }
    if (Array.isArray(snap.steps) && snap.steps.length) {
      for (const s of snap.steps) {
        addStepCard(s.step, s.tool, s.status || "ok", s.detail || "");
      }
    }
    if (snap.verification && Array.isArray(snap.verification.checks) && snap.verification.checks.length) {
      $("#insp-verify-block").classList.remove("hidden");
      const diagBits = [];
      if (snap.verification.failure_category) diagBits.push(`stage: ${snap.verification.failure_category}`);
      if (snap.verification.trace_id || snap.task_id) diagBits.push(`trace: ${snap.verification.trace_id || snap.task_id}`);
      const verSummary = snap.verification.summary || "";
      $("#insp-verify-summary").textContent = diagBits.length ? `${verSummary} (${diagBits.join(" • ")})` : verSummary;
      $("#insp-verify-checks").innerHTML = snap.verification.checks
        .map((c) => `<li>${c.passed ? "✓" : "✗"} <strong>${esc(c.target)}</strong>: ${esc(c.detail)}</li>`)
        .join("");
    } else if (snap.error || snap.verification?.failure_category) {
      $("#insp-verify-block").classList.remove("hidden");
      const stage = snap.verification?.failure_category ? `Stage: ${snap.verification.failure_category}` : "Diagnostic";
      const tr = snap.verification?.trace_id || snap.task_id || "";
      $("#insp-verify-summary").textContent = [stage, tr ? `trace: ${tr}` : ""].filter(Boolean).join(" • ");
      $("#insp-verify-checks").innerHTML = snap.error
        ? `<li>✗ <strong>Failure Detail</strong>: ${esc(snap.error)}</li>`
        : "";
    }
    const st = String(snap.state || "IDLE").toUpperCase();
    const isActive = ACTIVE_STATES.has(st);
    setExecutionUI(isActive, st, st.toLowerCase(), snap.started_at ? snap.started_at * 1000 : null);
    if (!isActive && snap.elapsed_ms != null) {
      $("#insp-timer").textContent = `${(Number(snap.elapsed_ms) / 1000).toFixed(1)}s`;
    }
    const hasActionSteps = Array.isArray(snap.steps) && snap.steps.some((s) => s.tool && s.tool !== "visualizer");
    if (st === "FAILED" || (isActive && hasActionSteps)) {
      syncInspectorVisibility("open_action");
    } else {
      syncInspectorVisibility("collapse_unless_pinned");
    }
  }

  function renderLiveCardFromStreamState(card, st, isStreaming = true) {
    if (!card || !st) return;
    if (Array.isArray(st.activity) && st.activity.length) {
      renderActivityAccordion(card, st.activity);
    }
    const body = card.querySelector(".msg-body");
    if (body && st.text) {
      renderRichMarkdownElement(body, st.text, isStreaming);
    }
    const slot = card.querySelector(".canvas-slot");
    if (slot && Array.isArray(st.components) && st.components.length && window.AriaCanvas) {
      const renderedCount = slot.querySelectorAll(".canvas-card").length;
      if (renderedCount < st.components.length) {
        slot.innerHTML = "";
        for (const comp of st.components) {
          window.AriaCanvas.renderComponent(slot, comp);
        }
      }
    }
  }

  function ensureLiveAssistantCardForTask(taskId, convIdHint = "") {
    const st = state.taskStreamState[taskId] || {};
    const effConv = convIdHint || st.convId || state.activeTask?.conversation_id || state.activeConversationId || "";
    const streamKey = buildStreamKey(effConv, taskId);
    const list = $("#messages-list");
    const existing =
      list.querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`) ||
      list.querySelector(`.msg-card.assistant.streaming-active[data-task-id="${CSS.escape(taskId)}"]`);
    if (existing) return existing;

    removeLiveChatProgress();
    $("#empty-welcome").classList.add("hidden");
    const card = document.createElement("div");
    card.className = "msg-card assistant editorial streaming-active";
    card.dataset.role = "assistant";
    card.dataset.taskId = String(taskId);
    card.dataset.streamKey = streamKey;
    card.innerHTML =
      `<div class="msg-meta"><strong>ARIA</strong><span>Streaming response...</span></div>` +
      `<div class="msg-body"><p class="empty-hint">Thinking...</p></div>` +
      `<div class="canvas-slot"></div>`;
    list.appendChild(card);
    if (st.text || (st.components || []).length || (st.activity || []).length) {
      renderLiveCardFromStreamState(card, st, true);
    }
    scrollFeedToBottomIfNear(true);
    return card;
  }

  function connectTaskStream(taskId, afterSeq = 0, convIdHint = "", initialSnap = null) {
    if (state.activeEventSource) {
      state.activeEventSource.close();
      state.activeEventSource = null;
    }
    state.activeStreamTaskId = taskId;
    state.reconnectAttempt = 0;

    const prevSt = state.taskStreamState[taskId] || {};
    const st = {
      convId: convIdHint || initialSnap?.conversation_id || prevSt.convId || state.activeTask?.conversation_id || "",
      text: initialSnap?.streamed_text ?? prevSt.text ?? "",
      finalAnswer: prevSt.finalAnswer || "",
      components: Array.isArray(initialSnap?.components) ? [...initialSnap.components] : [...(prevSt.components || [])],
      activity: Array.isArray(initialSnap?.activity) ? [...initialSnap.activity] : [...(prevSt.activity || [])],
      taskGraph: Array.isArray(initialSnap?.task_graph) ? [...initialSnap.task_graph] : [...(prevSt.taskGraph || [])],
      artifacts: Array.isArray(initialSnap?.artifacts) ? [...initialSnap.artifacts] : [...(prevSt.artifacts || [])],
      webSources: Array.isArray(prevSt.webSources) ? [...prevSt.webSources] : [],
      webSearchStatus: prevSt.webSearchStatus || null,
      attachments: Array.isArray(initialSnap?.attachments) ? [...initialSnap.attachments] : [...(prevSt.attachments || [])],
      command: initialSnap?.command || prevSt.command || state.activeTask?.command || "",
      model: initialSnap?.model_used || prevSt.model || state.activeTask?.model_used || "",
    };
    state.taskStreamState[taskId] = st;

    const effAfter = Math.max(Number(afterSeq || 0), Number(state.lastEventSeq[taskId] || 0));
    const es = new EventSource(`/api/task_stream/${encodeURIComponent(taskId)}?after_seq=${effAfter}`);
    state.activeEventSource = es;

    let streamTimer = null;
    let streamRafId = 0;
    let lastStreamFlushMs = 0;
    let completed = false;

    function cancelStreamSchedule() {
      if (streamTimer) { clearTimeout(streamTimer); streamTimer = null; }
      if (streamRafId) { cancelAnimationFrame(streamRafId); streamRafId = 0; }
    }

    function flushStreamMarkdown(isStreaming) {
      const convId = st.convId || state.activeTask?.conversation_id || "";
      if (state.activeConversationId !== convId) return;
      const card = ensureLiveAssistantCardForTask(taskId, convId);
      const body = card?.querySelector(".msg-body");
      if (body && st.text) {
        renderRichMarkdownElement(body, st.text, isStreaming);
        scrollFeedToBottomIfNear(false);
      }
    }

    es.onmessage = (ev) => {
      if (state.activeStreamTaskId !== taskId) {
        try { es.close(); } catch (_) {}
        return;
      }
      let evt;
      try { evt = JSON.parse(ev.data); } catch (_) { return; }
      if (evt.task_id && evt.task_id !== taskId) return;

      const seq = Number(evt.seq || 0);
      const prevSeq = state.lastEventSeq[taskId] || 0;
      if (evt.type !== "snapshot_sync" && seq > 0 && seq <= prevSeq) return;
      if (seq > 0) state.lastEventSeq[taskId] = Math.max(prevSeq, seq);

      if (evt.conversation_id) st.convId = evt.conversation_id;
      const convId = st.convId || state.activeTask?.conversation_id || "";
      const isViewingThisConv = state.activeConversationId === convId;

      if (state.activeTask && state.activeTask.task_id === taskId) {
        state.activeTask.state = evt.state || state.activeTask.state;
        if (evt.current_operation) state.activeTask.current_operation = evt.current_operation;
        state.activeTask.is_paused = evt.state === "PAUSED";
      }
      renderActiveTaskBanner();

      if (evt.type === "snapshot_sync") {
        if (typeof evt.streamed_text === "string" && evt.streamed_text.length >= st.text.length) {
          st.text = evt.streamed_text;
        }
        if (Array.isArray(evt.components)) st.components = [...evt.components];
        if (Array.isArray(evt.activity)) st.activity = [...evt.activity];
        if (Array.isArray(evt.artifacts)) st.artifacts = [...evt.artifacts];
        if (isViewingThisConv && (st.text || st.components.length || st.activity.length)) {
          const card = ensureLiveAssistantCardForTask(taskId, convId);
          renderLiveCardFromStreamState(card, st, true);
        }
        return;
      }

      if (evt.type === "plan_ready" && Array.isArray(evt.steps) && evt.steps.length && isViewingThisConv) {
        $("#insp-plan-block").classList.remove("hidden");
        $("#insp-plan-list").innerHTML = evt.steps.map((s) => `<li><strong>${esc(s.tool || "step")}:</strong> ${esc(s.title)}</li>`).join("");
      } else if (evt.type === "task_graph_update") {
        if (Array.isArray(evt.subgoals)) st.taskGraph = [...evt.subgoals];
        if (isViewingThisConv && st.taskGraph.length) {
          $("#insp-plan-block")?.classList.remove("hidden");
          window.AriaAtelier?.renderTaskGraphChecklist?.($("#insp-task-graph"), taskId, st.taskGraph);
        }
      } else if (evt.type === "activity_update") {
        if (Array.isArray(evt.items)) st.activity = [...evt.items];
        if (isViewingThisConv) {
          const streamKey = buildStreamKey(convId, taskId);
          const curCard = $("#messages-list").querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`);
          if (curCard) {
            renderActivityAccordion(curCard, st.activity);
          } else if (evt.latest?.label) {
            updateLiveChatProgress(evt.latest.label, evt.state || "EXECUTING");
          }
        }
      } else if (evt.type === "task_stage" && isViewingThisConv) {
        const streamKey = buildStreamKey(convId, taskId);
        const curCard = $("#messages-list").querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`);
        if (!curCard) updateLiveChatProgress(evt.message || evt.current_operation, evt.state || "EXECUTING");
        setExecutionUI(true, evt.state || "EXECUTING", String(evt.state || "executing").toLowerCase());
      } else if (evt.type === "tool_call" && isViewingThisConv) {
        addStepCard(evt.step, evt.tool, "active", JSON.stringify(evt.params || {}).slice(0, 180));
        if (evt.tool && evt.tool !== "visualizer") syncInspectorVisibility("open_action");
        if (evt.tool === "browser_control" || evt.tool === "desktop_automation") {
          const actLbl = String((evt.params || {}).action || "acting").replace(/_/g, " ");
          const tgtLbl = String((evt.params || {}).element_id || (evt.params || {}).ref || (evt.params || {}).control_id || (evt.params || {}).app_name || (evt.params || {}).url || "").slice(0, 42);
          const bar = $("#control-status-bar");
          if (bar) {
            bar.classList.remove("hidden");
            const dot = $("#control-status-dot");
            if (dot) dot.className = "control-dot";
            const mtag = $("#control-mode-tag");
            const ctrlMode = String(evt.control_mode || $("#set-control-mode")?.value || "isolated").toLowerCase();
            if (mtag) {
              const modeLabel = ctrlMode === "physical"
                ? "Shared Physical Mouse"
                : ctrlMode === "background"
                  ? "Background (Headless)"
                  : (evt.tool === "browser_control" ? "Isolated Virtual Cursor" : "Desktop UIA (Isolated)");
              mtag.textContent = modeLabel;
              mtag.classList.toggle("is-physical", ctrlMode === "physical");
              mtag.title = ctrlMode === "physical"
                ? "Moves the real Windows mouse pointer with HWND focus & click verification"
                : ctrlMode === "background"
                  ? "Runs headlessly without moving your real Windows mouse pointer"
                  : "Uses ARIA's isolated virtual cursor (real Windows mouse pointer stays untouched)";
            }
            const stxt = $("#control-status-text");
            if (stxt) stxt.textContent = tgtLbl ? `${actLbl} · ${tgtLbl}` : actLbl;
          }
        }
      } else if (evt.type === "step_progress" && isViewingThisConv) {
        const last = $("#insp-steps-list").lastElementChild;
        if (last && last.querySelector(".step-out")) last.querySelector(".step-out").textContent = evt.message || "";
        const streamKey = buildStreamKey(convId, taskId);
        const curCard = $("#messages-list").querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`);
        if (!curCard) updateLiveChatProgress(evt.message || "Working...", evt.state || "EXECUTING");
      } else if (evt.type === "tool_result" && isViewingThisConv) {
        addStepCard(
          evt.step,
          evt.tool,
          evt.success ? "ok" : "err",
          evt.success ? `${evt.output || "OK"} (${evt.duration_ms || 0} ms)` : `ERROR: ${evt.error}`
        );
        const ca = evt.cursor_action || {};
        if (ca.interaction_mode && $("#control-mode-tag")) {
          const modeMap = {
            browser_dom_pointer: "Isolated Virtual Cursor",
            semantic_dom: "Isolated DOM",
            semantic_uia: "UIA Semantic (Isolated)",
            physical_win32: "Shared Physical Mouse",
          };
          const mtagRes = $("#control-mode-tag");
          mtagRes.textContent = modeMap[ca.interaction_mode] || ca.interaction_mode;
          mtagRes.classList.toggle("is-physical", ca.interaction_mode === "physical_win32");
        }
        if (evt.perception_summary && $("#control-status-text") && !$("#control-status-bar")?.classList.contains("hidden")) {
          $("#control-status-text").textContent = evt.dead_click ? `No state change on ${evt.target_ref || "control"}` : String(evt.perception_summary).slice(0, 72);
        }
      } else if (evt.type === "visual_component" && evt.component) {
        st.components.push(evt.component);
        if (isViewingThisConv) {
          const card = ensureLiveAssistantCardForTask(taskId, convId);
          const isWebCtx = String(evt.component?.type || "").toLowerCase() === "image_gallery" && String(evt.component?.data?.variant || "").toLowerCase() === "web_context";
          let targetSlot = card.querySelector(isWebCtx ? ".web-media-slot" : ".canvas-slot");
          if (isWebCtx && !targetSlot) {
            targetSlot = document.createElement("div");
            targetSlot.className = "web-media-slot";
            const bodyRef = card.querySelector(".msg-body");
            if (bodyRef && bodyRef.nextSibling) card.insertBefore(targetSlot, bodyRef.nextSibling);
            else card.appendChild(targetSlot);
          }
          if (targetSlot && window.AriaCanvas) window.AriaCanvas.renderComponent(targetSlot, evt.component);
          scrollFeedToBottomIfNear(false);
        }
      } else if (evt.type === "web_sources") {
        st.webSources = Array.isArray(evt.sources) ? [...evt.sources] : [];
        st.webSearchStatus = evt.status || null;
        if (isViewingThisConv) {
          const card = ensureLiveAssistantCardForTask(taskId, convId);
          renderWebSourcesStrip(card, st.webSources, st.webSearchStatus);
          scrollFeedToBottomIfNear(false);
        }
      } else if (evt.type === "artifact_created" && evt.artifact) {
        st.artifacts.push(evt.artifact);
      } else if (evt.type === "answer_started") {
        if (isViewingThisConv) {
          const card = ensureLiveAssistantCardForTask(taskId, convId);
          if (st.activity.length) renderActivityAccordion(card, st.activity);
        }
      } else if (evt.type === "answer_delta") {
        st.text += evt.delta || "";
        if (isViewingThisConv) {
          ensureLiveAssistantCardForTask(taskId, convId);
          if (!streamRafId && !streamTimer) {
            const elapsed = performance.now() - lastStreamFlushMs;
            if (elapsed >= 45) {
              streamRafId = requestAnimationFrame(() => {
                streamRafId = 0;
                lastStreamFlushMs = performance.now();
                flushStreamMarkdown(true);
              });
            } else {
              streamTimer = setTimeout(() => {
                streamTimer = null;
                streamRafId = requestAnimationFrame(() => {
                  streamRafId = 0;
                  lastStreamFlushMs = performance.now();
                  flushStreamMarkdown(true);
                });
              }, Math.max(16, 45 - elapsed));
            }
          }
        }
      } else if (evt.type === "answer_completed") {
        cancelStreamSchedule();
        st.finalAnswer = evt.content || st.text;
        if (st.finalAnswer) st.text = st.finalAnswer;
        if (Array.isArray(evt.components) && evt.components.length && !st.components.length) {
          st.components = [...evt.components];
        }
        if (isViewingThisConv && st.finalAnswer) {
          flushStreamMarkdown(false);
        }
      } else if (evt.type === "recovery_attempt" && isViewingThisConv) {
        const note = document.createElement("div");
        note.className = "step-card active";
        note.innerHTML = `<div class="step-head"><span>Recovery</span><span>↻</span></div><div class="step-out">${esc(evt.note || "")}</div>`;
        $("#insp-steps-list").appendChild(note);
        const streamKey = buildStreamKey(convId, taskId);
        if (!$("#messages-list").querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`)) {
          updateLiveChatProgress(evt.note || "Recovering from error...", "RECOVERING");
        }
      } else if (evt.type === "permission_request") {
        syncInspectorVisibility("open_action");
        state.activePermId = evt.id;
        state._seenPermIds?.add?.(evt.id);
        $("#perm-risk-badge").textContent = `${String(evt.risk_level || "high").toUpperCase()} RISK`;
        $("#perm-title").textContent = evt.title || "Approval Required";
        $("#perm-message").textContent = (evt.message || "") + (evt.in_app_popup ? "\n\n(Also displayed directly inside the active app window.)" : "");
        $("#perm-peek-wrap")?.classList.add("hidden");
        $("#btn-perm-peek")?.classList.toggle("hidden", !canShowScreenPeek());
        $("#modal-permission").classList.remove("hidden");
        const bar = $("#control-status-bar");
        if (bar) {
          bar.classList.remove("hidden");
          if ($("#control-status-dot")) $("#control-status-dot").className = "control-dot awaiting";
          if ($("#control-status-text")) $("#control-status-text").textContent = evt.in_app_popup ? "Waiting for approval in active app window…" : `Waiting for approval: ${evt.title || ""}`;
        }
        if (isViewingThisConv) {
          setExecutionUI(true, "AWAITING_APPROVAL", "awaiting_approval");
          const streamKey = buildStreamKey(convId, taskId);
          if (!$("#messages-list").querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`)) {
            updateLiveChatProgress(`Waiting for your approval: ${evt.title}`, "AWAITING_APPROVAL");
          }
        }
      } else if (evt.type === "permission_resolved") {
        $("#modal-permission").classList.add("hidden");
        state.activePermId = null;
        if ($("#control-status-dot")) $("#control-status-dot").className = "control-dot";
        if ($("#control-status-text")) $("#control-status-text").textContent = evt.approved ? "Approved — continuing" : "Denied";
        if (isViewingThisConv) setExecutionUI(true, "EXECUTING", "executing");
      } else if (evt.type === "execution_paused") {
        state.isPaused = true;
        if ($("#control-status-dot")) $("#control-status-dot").className = "control-dot paused";
        if ($("#control-status-text")) $("#control-status-text").textContent = evt.takeover ? "You have control — click Resume when ready" : "Paused";
        if (isViewingThisConv) {
          setExecutionUI(true, evt.takeover ? "TAKEOVER" : "PAUSED", "paused");
          const streamKey = buildStreamKey(convId, taskId);
          if (!$("#messages-list").querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`)) {
            updateLiveChatProgress(evt.message || "Paused by user.", "PAUSED");
          }
        }
      } else if (evt.type === "execution_resumed") {
        state.isPaused = false;
        if (isViewingThisConv) {
          setExecutionUI(true, "EXECUTING", "executing");
          const streamKey = buildStreamKey(convId, taskId);
          if (!$("#messages-list").querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`)) {
            updateLiveChatProgress("Resuming execution...", "EXECUTING");
          }
        }
      } else if (evt.type === "verification_result" && isViewingThisConv) {
        $("#insp-verify-block").classList.remove("hidden");
        const diagBits = [];
        if (evt.failure_category) diagBits.push(`stage: ${evt.failure_category}`);
        if (evt.trace_id || taskId) diagBits.push(`trace: ${evt.trace_id || taskId}`);
        $("#insp-verify-summary").textContent = diagBits.length ? `${evt.summary || ""} (${diagBits.join(" • ")})` : (evt.summary || "");
        $("#insp-verify-checks").innerHTML = (evt.checks || [])
          .map((c) => `<li>${c.passed ? "✓" : "✗"} <strong>${esc(c.target)}</strong>: ${esc(c.detail)}</li>`)
          .join("");
      } else if (evt.type === "final_answer") {
        st.finalAnswer = evt.content || "";
        if (st.finalAnswer) st.text = st.finalAnswer;
        if (Array.isArray(evt.artifacts) && evt.artifacts.length) st.artifacts = [...evt.artifacts];
        if (Array.isArray(evt.components) && evt.components.length && !st.components.length) {
          st.components = [...evt.components];
        }
      } else if (evt.type === "complete" || evt.type === "task_cancelled") {
        completed = true;
        cancelStreamSchedule();
        es.close();
        if (state.activeStreamTaskId !== taskId) return;
        const modelLabel = evt.model || st.model || state.activeTask?.model_used || "ARIA";
        const cmdLabel = evt.command || st.command || state.activeTask?.command || "";
        const attList = Array.isArray(evt.attachments) ? evt.attachments : st.attachments;
        state.activeEventSource = null;
        state.activeStreamTaskId = "";
        state.activeTask = null;
        state.isExecuting = false;
        state.isPaused = false;
        state.activePermId = null;
        removeLiveChatProgress();
        $("#modal-permission").classList.add("hidden");
        renderActiveTaskBanner();

        if (isViewingThisConv) {
          const out = evt.final_output || st.finalAnswer || st.text || evt.message || "Completed.";
          const arts = evt.artifacts || st.artifacts || [];
          const comps = Array.isArray(evt.components) && evt.components.length ? evt.components : st.components;
          const act = Array.isArray(evt.activity) && evt.activity.length ? evt.activity : st.activity;
          const msgDbId = evt.message_id || null;
          const dur = evt.duration_ms ? `${(evt.duration_ms / 1000).toFixed(1)}s` : "";
          const metaStr = `${modelLabel}${dur ? " • " + dur : ""}`;
          const showRec = !evt.success && !evt.needs_clarification && !evt.cancelled;
          const streamKey = buildStreamKey(convId, taskId);
          const list = $("#messages-list");
          const existingByMsg = msgDbId ? list.querySelector(`[data-msg-id="${CSS.escape(String(msgDbId))}"]`) : null;
          const liveCard =
            existingByMsg ||
            list.querySelector(`[data-stream-key="${CSS.escape(streamKey)}"]`) ||
            list.querySelector(`.msg-card.assistant.streaming-active[data-task-id="${CSS.escape(taskId)}"]`);

          if (liveCard && liveCard.isConnected) {
            liveCard.classList.remove("streaming-active");
            if (msgDbId) liveCard.dataset.msgId = String(msgDbId);
            const metaEl = liveCard.querySelector(".msg-meta");
            if (metaEl) metaEl.innerHTML = `<strong>ARIA</strong><span>${esc(metaStr)}</span>`;
            if (act.length) renderActivityAccordion(liveCard, act);
            const bodyEl = liveCard.querySelector(".msg-body");
            if (bodyEl) renderRichMarkdownElement(bodyEl, out, false);
            populateCanvasComponents(liveCard, comps, msgDbId, null, taskId);
            const finalWSources = Array.isArray(evt.web_sources) && evt.web_sources.length ? evt.web_sources : (st.webSources || []);
            const finalWStatus = evt.web_search_status || st.webSearchStatus || null;
            if (bodyEl && finalWSources.length) linkifyWebCitations(bodyEl, finalWSources);
            renderWebSourcesStrip(liveCard, finalWSources, finalWStatus);
            renderArtifactsIntoCard(liveCard, arts);
            const oldRec = liveCard.querySelector(".msg-recovery-strip");
            if (oldRec) oldRec.remove();
            if (showRec) {
              const rec = document.createElement("div");
              rec.className = "msg-recovery-strip";
              rec.innerHTML =
                (cmdLabel ? `<button type="button" class="tiny-btn accent rec-retry" data-cmd="${esc(cmdLabel)}">Retry Task</button>` : "") +
                (cmdLabel ? `<button type="button" class="tiny-btn rec-edit" data-cmd="${esc(cmdLabel)}">Edit Instruction</button>` : "") +
                `<button type="button" class="tiny-btn rec-inspect">View Error Details</button>`;
              rec.querySelectorAll(".rec-retry").forEach((b) => (b.onclick = () => executeCommand(b.dataset.cmd, { attachments: attList })));
              rec.querySelectorAll(".rec-edit").forEach((b) => (b.onclick = () => {
                if (attList.length) {
                  for (const ra of attList) {
                    if (ra?.path && !state.attachments.some((x) => x.path === ra.path)) state.attachments.push({ name: ra.name, path: ra.path });
                  }
                  renderAttachments();
                }
                $("#command-input").value = b.dataset.cmd;
                $("#command-input").focus();
              }));
              rec.querySelectorAll(".rec-inspect").forEach((b) => (b.onclick = () => {
                state.inspectorPinned = true;
                syncInspectorVisibility("open_action");
              }));
              liveCard.appendChild(rec);
            }
            attachAssistantActionBar(liveCard, out, cmdLabel, attList);
            if (Array.isArray(evt.task_graph) && evt.task_graph.length) {
              st.taskGraph = evt.task_graph;
              $("#insp-plan-block")?.classList.remove("hidden");
              window.AriaAtelier?.renderTaskGraphChecklist?.($("#insp-task-graph"), taskId, st.taskGraph);
            }
            window.AriaAtelier?.decorateAssistantMessage?.(liveCard, out, {
              components: comps,
              activity: act,
              messageId: msgDbId,
              taskId,
              attachments: attList,
              contract: evt.contract || null,
              verification: evt.verification || null,
              timings: evt.timings || null,
              sources: evt.verification?.sources || evt.contract?.sources || [],
              coverage: evt.verification?.coverage || evt.contract?.coverage || null,
              command: cmdLabel,
              taskGraph: evt.task_graph || st.taskGraph || [],
              actionChips: evt.action_chips || [],
              pendingClarification: evt.pending_clarification || null,
            });
            window.AriaAtelier?.refreshTimeline?.();
            scrollFeedToBottomIfNear(false);
          } else {
            if (Array.isArray(evt.task_graph) && evt.task_graph.length) {
              st.taskGraph = evt.task_graph;
              $("#insp-plan-block")?.classList.remove("hidden");
              window.AriaAtelier?.renderTaskGraphChecklist?.($("#insp-task-graph"), taskId, st.taskGraph);
            }
            appendMessage("assistant", out, metaStr, arts, {
              showRecovery: showRec,
              command: cmdLabel,
              attachments: attList,
            }, {
              components: comps,
              activity: act,
              messageId: msgDbId,
              taskId,
              attachments: attList,
              contract: evt.contract || null,
              verification: evt.verification || null,
              timings: evt.timings || null,
              sources: evt.verification?.sources || evt.contract?.sources || [],
              coverage: evt.verification?.coverage || evt.contract?.coverage || null,
              command: cmdLabel,
              taskGraph: evt.task_graph || st.taskGraph || [],
              actionChips: evt.action_chips || [],
              webSources: Array.isArray(evt.web_sources) && evt.web_sources.length ? evt.web_sources : (st.webSources || []),
              webSearchStatus: evt.web_search_status || st.webSearchStatus || null,
              pendingClarification: evt.pending_clarification || null,
            });
          }

          if (evt.cancelled || evt.type === "task_cancelled" || String(evt.state || "").toUpperCase() === "CANCELLED") {
            setExecutionUI(false, "CANCELLED", "cancelled");
          } else if (evt.success) {
            setExecutionUI(false, "COMPLETED", "completed");
            const hadSysTools = Array.isArray(evt.steps) && evt.steps.some((s) => s.tool_name && s.tool_name !== "visualizer");
            if (!hadSysTools) syncInspectorVisibility("collapse_unless_pinned");
          } else if (evt.partial_success) {
            setExecutionUI(false, "PARTIALLY_COMPLETED", "partially_completed");
            syncInspectorVisibility("open_action");
          } else {
            setExecutionUI(false, "FAILED", "failed");
            syncInspectorVisibility("open_action");
          }
        } else {
          const wasCancelled = Boolean(evt.cancelled || evt.type === "task_cancelled" || String(evt.state || "").toUpperCase() === "CANCELLED");
          setExecutionUI(false, wasCancelled ? "CANCELLED" : (evt.success ? "COMPLETED" : "IDLE"), wasCancelled ? "cancelled" : (evt.success ? "completed" : "idle"));
          toast(
            wasCancelled
              ? "Background task cancelled."
              : (evt.success ? "Background task completed." : "Background task finished with issues."),
            evt.success ? "ok" : (wasCancelled ? "warn" : "err")
          );
        }

        delete state.taskStreamState[taskId];
        loadConversations();
        loadArtifactsCount();
        refreshStatus();
      }
    };

    es.onerror = async () => {
      if (completed || state.activeStreamTaskId !== taskId) {
        try { es.close(); } catch (_) {}
        return;
      }
      es.close();
      state.activeEventSource = null;

      // Attempt authoritative snapshot reconciliation & reconnect before giving up
      const attempt = ++state.reconnectAttempt;
      if (attempt <= 4) {
        setTimeout(async () => {
          if (state.activeStreamTaskId !== taskId) return;
          try {
            const snapRes = await api(`/api/tasks/${encodeURIComponent(taskId)}/snapshot`);
            const snap = snapRes.snapshot;
            if (!snap) {
              state.activeStreamTaskId = "";
              state.activeTask = null;
              state.isExecuting = false;
              state.isPaused = false;
              state.activePermId = null;
              delete state.taskStreamState[taskId];
              removeLiveChatProgress();
              $("#modal-permission")?.classList.add("hidden");
              setExecutionUI(false, "IDLE", "idle");
              renderActiveTaskBanner();
              loadConversations();
              return;
            }
            if (ACTIVE_STATES.has(snap.state)) {
              connectTaskStream(taskId, state.lastEventSeq[taskId] || 0, snap.conversation_id || st.convId, snap);
            } else {
              // Task finished while disconnected: reload conversation from backend!
              state.activeStreamTaskId = "";
              state.activeTask = null;
              state.isExecuting = false;
              state.isPaused = false;
              state.activePermId = null;
              $("#modal-permission")?.classList.add("hidden");
              delete state.taskStreamState[taskId];
              renderActiveTaskBanner();
              if (state.activeConversationId === snap.conversation_id) {
                await selectConversation(snap.conversation_id, false);
              }
              loadConversations();
            }
          } catch (_) {
            if (state.activeConversationId === (state.activeTask?.conversation_id || "")) {
              state.activePermId = null;
              setExecutionUI(false, "DISCONNECTED", "failed");
              updateLiveChatProgress("Connection to backend lost — reconnecting...", "DISCONNECTED");
            }
          }
        }, Math.min(4000, attempt * 1000));
      } else {
        state.activePermId = null;
        setExecutionUI(false, "DISCONNECTED", "failed");
        toast("Lost connection to backend stream.", "err");
      }
    };
  }

  // ── Command Execution ──────────────────────────────────────────────────────
  async function executeCommand(explicitText = null, execOpts = {}) {
    state.userNavigated = true;
    state.cancelPendingStart = false;
    const inputEl = $("#command-input");
    const cmd = (explicitText !== null ? explicitText : inputEl.value).trim();
    if (!cmd) return;

    if (state.isExecuting) {
      if (await confirmDialog("Queue Background Task?", "ARIA is currently running a task. Queue this command to run sequentially right after it finishes?")) {
        const hasExplicitAttsQ = Array.isArray(execOpts?.attachments);
        const pendingAttsQ = hasExplicitAttsQ ? [...execOpts.attachments] : [...state.attachments];
        const pendingCitedQ = hasExplicitAttsQ ? [] : [...(state.citedVaultDocs || [])];
        try {
          await api("/api/chat", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              command: cmd,
              queue_if_busy: true,
              conversation_id: state.activeConversationId,
              project_id: state.activeProjectId || "",
              response_mode: state.responseMode || "auto",
              attachments: pendingAttsQ,
              include_project_context: Boolean(state.includeProjectContext),
              web_search_enabled: Boolean(state.webSearchEnabled),
              vault_doc_ids: pendingCitedQ.map((d) => d.id),
            }),
          });
          if (explicitText === null) inputEl.value = "";
          if (!hasExplicitAttsQ) {
            state.attachments = [];
            state.citedVaultDocs = [];
            renderAttachments();
          }
          toast("Task added to background queue.", "ok");
        } catch (e) { toast(e.message, "err"); }
      }
      return;
    }

    if (state.dryRunMode && !execOpts?.skipDryRun) {
      try {
        const preview = await api("/api/chat/dry_run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ command: cmd, response_mode: state.responseMode || "auto" }),
        });
        const toolsTxt = (preview.allowed_tools || []).join(", ") || "none (direct chat)";
        const warnTxt = preview.requires_confirmation ? "Yes (approval-gated side effects)" : "No mutating approval needed";
        const okGo = await confirmDialog(
          "Plan Preview (Dry-Run)",
          `Intent: ${preview.intent} (${preview.response_mode})\nAllowed Tools (${preview.tool_budget}): ${toolsTxt}\nApproval Required: ${warnTxt}\n\nProceed with live execution?`
        );
        if (!okGo) return;
      } catch (e) { toast(`Dry-run preview failed: ${e.message}`, "err"); return; }
    }

    switchView("command");
    const hasExplicitAtts = Array.isArray(execOpts?.attachments);
    const pendingAtts = hasExplicitAtts ? [...execOpts.attachments] : [...state.attachments];
    const pendingCited = hasExplicitAtts ? [] : [...(state.citedVaultDocs || [])];
    const prevConvId = state.activeConversationId;
    const prevInputVal = explicitText === null ? inputEl.value : null;

    const attLabel = pendingAtts.length ? `📎 ${pendingAtts.map((a) => a.name).join(", ")}` : "";
    const userCard = appendMessage("user", cmd, attLabel, [], null, { attachments: pendingAtts });
    updateLiveChatProgress("Understanding your request...", "QUEUED");
    resetInspector(cmd);
    syncInspectorVisibility("collapse_unless_pinned");
    setExecutionUI(true, "QUEUED", "queued", Date.now());
    $("#btn-send").disabled = true;

    try {
      const start = await api("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          command: cmd,
          conversation_id: state.activeConversationId,
          attachments: pendingAtts,
          response_mode: state.responseMode || "auto",
          include_project_context: Boolean(state.includeProjectContext),
          web_search_enabled: Boolean(state.webSearchEnabled),
          vault_doc_ids: pendingCited.map((d) => d.id),
          project_id: state.activeProjectId || "",
        }),
      });
      if (explicitText === null) {
        state.promptHistory.unshift(cmd);
        state.historyIndex = -1;
        inputEl.value = "";
        inputEl.style.height = "auto";
      }
      if (!hasExplicitAtts) {
        state.attachments = [];
        state.citedVaultDocs = [];
        renderAttachments();
      }
      if (userCard) {
        userCard.dataset.role = "user";
        if (start.user_message_id) userCard.dataset.msgId = String(start.user_message_id);
        if (start.task_id) userCard.dataset.taskId = String(start.task_id);
        if (start.user_message_id) {
          window.AriaAtelier?.attachUserMessageUI?.(userCard, cmd, start.user_message_id, pendingAtts);
        }
      }
      if (prevConvId) window.AriaAtelier?.clearDraftForConv?.(prevConvId);
      if (start.conversation_id) window.AriaAtelier?.clearDraftForConv?.(start.conversation_id);
      if (!prevConvId) window.AriaAtelier?.clearDraftForConv?.("");
      state.activeConversationId = start.conversation_id;
      localStorage.setItem("aria_active_conv_id", start.conversation_id);
      state.activeTask = {
        task_id: start.task_id,
        conversation_id: start.conversation_id,
        command: cmd,
        state: "QUEUED",
        current_operation: "Understanding your request...",
        model_used: start.model,
        started_at: Date.now() / 1000,
        attachments: pendingAtts,
      };
      // Immediately refresh sidebar so the active conversation appears right away!
      loadConversations();
      connectTaskStream(start.task_id, 0, start.conversation_id, {
        conversation_id: start.conversation_id,
        command: cmd,
        model_used: start.model,
        attachments: pendingAtts,
      });
      if (state.cancelPendingStart) {
        state.cancelPendingStart = false;
        api("/api/cancel", { method: "POST" }).catch(() => {});
      }
    } catch (e) {
      removeLiveChatProgress();
      if (userCard && userCard.isConnected && !userCard.dataset.msgId) {
        userCard.remove();
        window.AriaAtelier?.refreshTimeline?.();
      }
      if (prevInputVal !== null) {
        inputEl.value = prevInputVal;
      }
      if (!hasExplicitAtts) {
        state.attachments = pendingAtts;
        state.citedVaultDocs = pendingCited;
        renderAttachments();
      }
      setExecutionUI(false, "FAILED", "failed");
      appendMessage("assistant", `Could not start task: ${e.message}`, "Error", [], { showRecovery: true, command: cmd, attachments: pendingAtts }, { attachments: pendingAtts });
      toast(e.message, "err");
    } finally {
      $("#btn-send").disabled = false;
    }
  }

  // ── Conversations, Workflows & Artifacts ───────────────────────────────────
  async function loadConversations() {
    const listReqSeq = (state._convListSeq = (state._convListSeq || 0) + 1);
    try {
      const q = ($("#conv-search")?.value || "").trim();
      const incArch = state.includeArchived ? "1" : "0";
      const pid = encodeURIComponent(state.activeProjectId || "");
      const data = await api(`/api/conversations?q=${encodeURIComponent(q)}&include_archived=${incArch}&project_id=${pid}`);
      if (listReqSeq !== state._convListSeq) return;
      state.conversations = data.conversations || [];
      if (!state.activeConversationId && data.active_conversation_id) {
        state.activeConversationId = data.active_conversation_id;
      }
      const emptyCount = state.conversations.filter((c) => c.is_empty_reusable).length;
      const cleanBtn = $("#btn-clean-empty-convs");
      if (cleanBtn) {
        const extra = Math.max(0, emptyCount - 1);
        cleanBtn.classList.toggle("hidden", extra === 0);
        cleanBtn.textContent = `Clean (${extra})`;
        cleanBtn.title = `Remove ${extra} duplicate empty New Chat conversation${extra === 1 ? "" : "s"}`;
      }
      renderActiveTaskBanner();

      if (window.AriaAtelier?.renderGroupedConversations) {
        window.AriaAtelier.renderGroupedConversations(state.conversations, state.activeConversationId);
        window.AriaAtelier.refreshWelcome();
        return;
      }

      const el = $("#tasks-history-list");
      if (!state.conversations.length) {
        el.innerHTML = `<div class="empty-hint">No conversations yet.</div>`;
        return;
      }

      el.innerHTML = state.conversations.map((c) => {
        const st = String(c.latest_task_status || c.status || "IDLE").toUpperCase();
        const isRun = Boolean(c.is_running) || ACTIVE_STATES.has(st);
        const icon = isRun ? "●" : st === "COMPLETED" ? "✓" : st === "FAILED" ? "✗" : st === "CANCELLED" || st === "INTERRUPTED" ? "⊘" : "•";
        const cls = isRun ? "running" : st === "COMPLETED" ? "ok" : (st === "FAILED" ? "err" : "");
        const activeCls = c.id === state.activeConversationId ? "active active-conv" : "";
        return `
          <div class="rail-item ${activeCls}" data-id="${esc(c.id)}">
            <button type="button" class="conv-main open-conv" data-id="${esc(c.id)}" title="${esc(c.title)}">
              <span class="rail-item-title">${esc(c.title)}</span>
              <span class="conv-sub">
                <span class="rail-item-meta ${cls}">${icon} ${esc(isRun ? st : formatRelTime(c.last_activity_at))}</span>
              </span>
            </button>
            <div class="conv-actions">
              <button type="button" class="tiny-btn ren-conv" data-id="${esc(c.id)}" data-title="${esc(c.title)}" title="Rename">✎</button>
              <button type="button" class="tiny-btn del-conv" data-id="${esc(c.id)}" data-running="${isRun ? "1" : "0"}" title="Delete">✕</button>
            </div>
          </div>
        `;
      }).join("");

      el.querySelectorAll(".open-conv").forEach((btn) => {
        btn.onclick = () => selectConversation(btn.dataset.id, true);
      });
      el.querySelectorAll(".ren-conv").forEach((btn) => {
        btn.onclick = async (ev) => {
          ev.stopPropagation();
          const res = await promptInputDialog({ title: "Rename Conversation", label1: "Title", val1: btn.dataset.title || "" });
          if (!res || !res.val1.trim()) return;
          try {
            await api(`/api/conversations/${encodeURIComponent(btn.dataset.id)}`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ title: res.val1.trim() }),
            });
            loadConversations();
          } catch (e) { toast(e.message, "err"); }
        };
      });
      el.querySelectorAll(".del-conv").forEach((btn) => {
        btn.onclick = async (ev) => {
          ev.stopPropagation();
          const isRunning = btn.dataset.running === "1";
          const ok = await confirmDialog(
            isRunning ? "Delete Active Conversation?" : "Delete Conversation?",
            isRunning
              ? "This conversation has an active running task. Stop the task and delete this conversation permanently?"
              : "Remove this conversation and its message history?"
          );
          if (!ok) return;
          try {
            const delRes = await api(`/api/conversations/${encodeURIComponent(btn.dataset.id)}?force=true`, { method: "DELETE" });
            if (state.activeConversationId === btn.dataset.id) {
              state.activeConversationId = delRes.active_conversation_id || "";
              localStorage.setItem("aria_active_conv_id", state.activeConversationId);
              state.attachments = [];
              state.citedVaultDocs = [];
              renderAttachments();
              if (state.activeConversationId) {
                await selectConversation(state.activeConversationId, false);
              } else {
                $("#messages-list").innerHTML = "";
                $("#empty-welcome").classList.remove("hidden");
                resetInspector("");
                window.AriaAtelier?.refreshWelcome?.();
              }
            }
            loadConversations();
            refreshStatus();
          } catch (e) { toast(e.message, "err"); }
        };
      });
    } catch (_) {}
  }

  async function selectConversation(convId, switchToCommand = true) {
    if (!convId) return;
    const reqSeq = ++state.convLoadSeq;
    const prevConvId = state.activeConversationId;
    if (switchToCommand) state.userNavigated = true;
    window.AriaAtelier?.saveConvScroll?.(prevConvId);
    try {
      const res = await api(`/api/conversations/${encodeURIComponent(convId)}`);
      if (reqSeq !== state.convLoadSeq) return;
      const conv = res.conversation;
      const snap = res.task_snapshot;
      state.activeConversationId = conv.id;
      localStorage.setItem("aria_active_conv_id", conv.id);
      if (prevConvId && prevConvId !== conv.id) {
        state.attachments = [];
        state.citedVaultDocs = [];
        renderAttachments();
      }

      if (switchToCommand && state.view !== "command") {
        switchView("command");
      } else if (switchToCommand) {
        closeMobileDrawers();
      }

      $("#messages-list").innerHTML = "";
      const rawMsgs = conv.messages || [];
      const msgs = rawMsgs.filter((m) => {
        const r = String(m?.role || "").toLowerCase();
        if (r !== "user" && r !== "assistant" && r !== "system") return false;
        const meta = m.metadata || {};
        const comps = meta.components || [];
        const txt = String(m.content || "").trim();
        if (r === "assistant" && !comps.length && /^(?:assistant|model|user|system)?$/i.test(txt)) return false;
        return true;
      });
      const taskAttachmentsById = {};
      for (const m of msgs) {
        if (m.task_id && Array.isArray(m.attachments) && m.attachments.length) {
          taskAttachmentsById[m.task_id] = m.attachments;
        }
      }
      if (!msgs.length) {
        $("#empty-welcome").classList.remove("hidden");
        window.AriaAtelier?.refreshWelcome?.();
      } else {
        $("#empty-welcome").classList.add("hidden");
        for (const m of msgs) {
          const meta = m.metadata || {};
          const arts = meta.artifacts || [];
          const msgAtts = (Array.isArray(m.attachments) && m.attachments.length)
            ? m.attachments
            : (m.role === "assistant" ? (meta.attachments || taskAttachmentsById[m.task_id] || []) : []);
          const infoParts = [];
          if (m.role === "user" && msgAtts.length) {
            infoParts.push(`📎 ${msgAtts.map((a) => a.name).join(", ")}`);
          }
          if (meta.model) infoParts.push(meta.model);
          if (meta.duration_ms) infoParts.push(`${(Number(meta.duration_ms) / 1000).toFixed(1)}s`);
          const isFailed = m.role === "assistant" && meta.success === false && !meta.needs_clarification;
          appendMessage(
            m.role,
            m.content,
            infoParts.join(" • "),
            arts,
            isFailed ? { showRecovery: true, command: meta.command || "", attachments: msgAtts } : null,
            {
              components: meta.components || [],
              activity: meta.activity || [],
              messageId: m.id,
              taskId: m.task_id || "",
              attachments: msgAtts,
              widgetState: meta.widget_state || null,
              contract: meta.contract || null,
              verification: meta.verification || null,
              timings: meta.timings || null,
              renderAck: meta.render_ack || null,
              sources: meta.verification?.sources || meta.contract?.sources || [],
              coverage: meta.verification?.coverage || meta.contract?.coverage || null,
              command: meta.command || "",
              taskGraph: meta.task_graph || [],
              actionChips: meta.action_chips || [],
              webSources: meta.web_sources || [],
              webSearchStatus: meta.web_search_status || null,
              pendingClarification: meta.pending_clarification || null,
              isHistorical: true,
            }
          );
        }
      }

      applyTaskSnapshotToInspector(snap);
      window.AriaAtelier?.restoreDraftForConv?.(conv);
      window.AriaAtelier?.refreshTimeline?.();
      window.AriaAtelier?.restoreConvScroll?.(conv.id);

      if (snap && ACTIVE_STATES.has(snap.state)) {
        state.activeTask = snap;
        const alreadyPersisted = Boolean(snap.task_id && msgs.some((m) => m.role === "assistant" && m.task_id === snap.task_id));
        if (!alreadyPersisted) {
          const liveSt = state.taskStreamState[snap.task_id] || {};
          const snapText = String(snap.streamed_text || "");
          const bufText = String(liveSt.text || "");
          const bestText = snapText.length >= bufText.length ? snapText : bufText;
          const bestComps = (snap.components && snap.components.length) ? snap.components : (liveSt.components || []);
          const bestAct = (snap.activity && snap.activity.length) ? snap.activity : (liveSt.activity || []);
          const bestArts = (snap.artifacts && snap.artifacts.length) ? snap.artifacts : (liveSt.artifacts || []);
          state.taskStreamState[snap.task_id] = {
            convId: conv.id,
            text: bestText,
            finalAnswer: liveSt.finalAnswer || "",
            components: [...bestComps],
            activity: [...bestAct],
            artifacts: [...bestArts],
            attachments: snap.attachments || taskAttachmentsById[snap.task_id] || liveSt.attachments || [],
            command: snap.command || liveSt.command || "",
            model: snap.model_used || liveSt.model || "",
          };
          if (snap.last_seq) {
            state.lastEventSeq[snap.task_id] = Math.max(Number(state.lastEventSeq[snap.task_id] || 0), Number(snap.last_seq || 0));
          }
          if (bestText || bestComps.length || bestAct.length) {
            const card = ensureLiveAssistantCardForTask(snap.task_id, conv.id);
            renderLiveCardFromStreamState(card, state.taskStreamState[snap.task_id], true);
          } else {
            updateLiveChatProgress(snap.current_operation || "Task is running...", snap.state);
          }
        }
        if (state.activeStreamTaskId !== snap.task_id || !state.activeEventSource) {
          connectTaskStream(snap.task_id, state.lastEventSeq[snap.task_id] || 0, conv.id, snap);
        }
      } else {
        removeLiveChatProgress();
      }

      renderActiveTaskBanner();
      loadConversations();
    } catch (e) {
      if (reqSeq === state.convLoadSeq) {
        toast(`Could not load conversation: ${e.message}`, "err");
      }
    }
  }

  async function createNewChat() {
    const activeConv = state.conversations.find((c) => c.id === state.activeConversationId);
    const localDraft = ($("#command-input")?.value || "").trim();
    const activeHasDomMsgs = Boolean($("#messages-list")?.children.length);
    const activeHasLiveTask = Boolean(
      state.activeTask &&
      ACTIVE_STATES.has(String(state.activeTask.state || "").toUpperCase()) &&
      state.activeTask.conversation_id === state.activeConversationId
    );
    if (
      activeConv &&
      activeConv.is_empty_reusable &&
      !activeHasDomMsgs &&
      !activeHasLiveTask &&
      !localDraft
    ) {
      state.userNavigated = true;
      state.attachments = [];
      state.citedVaultDocs = [];
      renderAttachments();
      switchView("command");
      $("#empty-welcome")?.classList.remove("hidden");
      resetInspector("");
      if (!state.isExecuting) setExecutionUI(false, "IDLE", "idle");
      window.AriaAtelier?.refreshWelcome?.();
      $("#command-input")?.focus();
      toast("Already in an empty conversation.", "ok");
      return;
    }

    const reqSeq = ++state.convLoadSeq;
    state.userNavigated = true;
    window.AriaAtelier?.saveConvScroll?.(state.activeConversationId);
    try {
      const res = await api("/api/conversations", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: "New Chat", project_id: state.activeProjectId || "" }),
      });
      if (reqSeq !== state.convLoadSeq) return;
      const conv = res.conversation;
      state.activeConversationId = conv.id;
      localStorage.setItem("aria_active_conv_id", conv.id);
      state.attachments = [];
      state.citedVaultDocs = [];
      renderAttachments();
      switchView("command");
      $("#messages-list").innerHTML = "";
      $("#empty-welcome").classList.remove("hidden");
      resetInspector("");
      if (!state.isExecuting) {
        setExecutionUI(false, "IDLE", "idle");
      }
      window.AriaAtelier?.restoreDraftForConv?.(conv);
      window.AriaAtelier?.refreshTimeline?.();
      window.AriaAtelier?.refreshWelcome?.();
      renderActiveTaskBanner();
      loadConversations();
      $("#command-input").focus();
      if (res.reused) {
        toast("Switched to your existing empty conversation.", "ok");
      }
    } catch (e) {
      toast(e.message, "err");
    }
  }

  async function cleanEmptyConversations() {
    const ok = await confirmDialog(
      "Clean Duplicate Empty Chats?",
      "Remove extra unused, draftless, unpinned 'New Chat' conversations? All real messages and one empty chat are preserved."
    );
    if (!ok) return;
    try {
      const res = await api("/api/conversations/cleanup_empty", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ keep_conv_id: state.activeConversationId || "", keep_one: true }),
      });
      const removed = Number(res.removed_count || 0);
      if (res.active_conversation_id && res.active_conversation_id !== state.activeConversationId) {
        state.activeConversationId = res.active_conversation_id;
        localStorage.setItem("aria_active_conv_id", state.activeConversationId);
      }
      toast(removed > 0 ? `Removed ${removed} duplicate empty chat${removed === 1 ? "" : "s"}.` : "No duplicate empty chats found.", "ok");
      await loadConversations();
      if (state.activeConversationId) {
        await selectConversation(state.activeConversationId, false);
      }
    } catch (e) {
      toast(e.message || "Could not clean empty conversations.", "err");
    }
  }

  async function runWorkflowPrompted(name, rawTemplate) {
    let cmd = String(rawTemplate || "");
    const paramNames = Array.from(new Set(Array.from(cmd.matchAll(/\{([a-zA-Z0-9_]+)\}/g)).map((m) => m[1])));
    for (const key of paramNames) {
      const dlg = await promptInputDialog({
        title: `Workflow Parameter: ${name || "Workflow"}`,
        label1: `Value for {${key}}`,
        val1: "",
      });
      if (!dlg || !String(dlg.val1 || "").trim()) {
        toast("Workflow cancelled.", "warn");
        return;
      }
      cmd = cmd.replaceAll(`{${key}}`, String(dlg.val1).trim());
    }
    const ok = await confirmDialog(`Run Workflow: ${name || "Saved Workflow"}?`, `ARIA will run:\n\n${cmd}`);
    if (!ok) return;
    executeCommand(cmd);
  }

  async function loadWorkflows() {
    try {
      const data = await api("/api/workflows");
      state.workflows = data.workflows || [];
      const el = $("#workflows-list");
      if (!state.workflows.length) {
        el.innerHTML = `<div class="empty-hint">No saved workflows.</div>`;
        return;
      }
      el.innerHTML = state.workflows
        .map((w) => {
          const stepCnt = Array.isArray(w.steps) ? w.steps.length : 0;
          const badge = stepCnt > 0
            ? `<span class="wf-badge" title="${w.auto_learned ? "Learned verified routine" : "Saved routine"}">${stepCnt} step${stepCnt > 1 ? "s" : ""}${Number(w.success_count || 0) > 1 ? ` · ${w.success_count}×` : ""}</span>`
            : "";
          return `<div class="rail-item"><button type="button" class="rail-item-title run-wf" style="background:none;border:none;color:inherit;text-align:left;cursor:pointer" data-id="${esc(w.id)}" data-cmd="${esc(w.command_template)}" title="${esc(w.description || w.command_template)}">${esc(w.name)}</button>${badge}<button type="button" class="tiny-btn del-wf" data-id="${esc(w.id)}" data-name="${esc(w.name)}" title="Delete">✕</button></div>`;
        })
        .join("");
      el.querySelectorAll(".run-wf").forEach((b) => {
        b.onclick = () => runWorkflowPrompted(b.textContent || "Workflow", b.dataset.cmd || "");
      });
      el.querySelectorAll(".del-wf").forEach((b) => {
        b.onclick = async () => {
          if (!(await confirmDialog("Delete Workflow", `Delete saved workflow '${b.dataset.name}'?`))) return;
          try {
            await api(`/api/workflows/${encodeURIComponent(b.dataset.id)}`, { method: "DELETE" });
            loadWorkflows();
            toast("Workflow removed.");
          } catch (e) { toast(e.message, "err"); }
        };
      });
    } catch (_) {}
  }

  async function loadArtifactsCount() {
    try {
      const d = await api("/api/artifacts");
      const cnt = (d.artifacts || []).length;
      const badge = $("#badge-artifacts-count");
      badge.textContent = String(cnt);
      badge.classList.toggle("hidden", cnt === 0);
    } catch (_) {}
  }

  async function openArtifactOnDisk(filePath) {
    try {
      await api("/api/artifacts/open", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file_path: filePath }) });
    } catch (e) { toast(e.message, "err"); }
  }

  async function revealArtifactOnDisk(filePath) {
    try {
      await api("/api/artifacts/reveal", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file_path: filePath }) });
    } catch (e) { toast(e.message, "err"); }
  }

  function classifyArtifactKind(a) {
    if (!a.exists) return "missing";
    const t = String(a.artifact_type || (a.name || "").split(".").pop() || "").toLowerCase();
    if (["pptx", "ppt", "key", "odp"].includes(t)) return "slides";
    if (["xlsx", "xls", "csv", "ods"].includes(t)) return "sheet";
    if (["docx", "doc", "pdf", "rtf", "odt", "tex"].includes(t)) return "doc";
    return "code";
  }

  function renderArtifactsGrid() {
    const grid = $("#artifacts-grid");
    if (!grid) return;
    const q = ($("#artifact-search")?.value || "").trim();
    const filter = state.artifactFilter || "all";
    grid.classList.toggle("list-view", state.artifactViewMode === "list");
    $("#btn-art-view-grid")?.classList.toggle("active", state.artifactViewMode !== "list");
    $("#btn-art-view-grid")?.setAttribute("aria-pressed", String(state.artifactViewMode !== "list"));
    $("#btn-art-view-list")?.classList.toggle("active", state.artifactViewMode === "list");
    $("#btn-art-view-list")?.setAttribute("aria-pressed", String(state.artifactViewMode === "list"));
    $$(".filter-chip[data-art-filter]").forEach((c) => c.classList.toggle("active", c.dataset.artFilter === filter));

    const all = state.artifacts || [];
    const ql = q.toLowerCase();
    const missingTotal = all.filter((a) => !a.exists).length;
    const filtered = all.filter((a) => {
      if (filter !== "all" && classifyArtifactKind(a) !== filter) return false;
      if (ql && !`${a.name || ""} ${a.artifact_type || ""} ${a.verification_summary || ""}`.toLowerCase().includes(ql)) return false;
      return true;
    });

    if (!filtered.length) {
      grid.innerHTML = all.length
        ? `<div class="empty-hint">No ${esc(filter === "all" ? "" : filter + " ")}artifacts match this filter.</div>`
        : (q
            ? `<div class="empty-hint">No artifacts match "${esc(q)}". Clear the filter to see all saved files.</div>`
            : `<div class="empty-hint">No artifacts created yet. Ask ARIA to build a document, spreadsheet, presentation, or program.</div>`);
      return;
    }

    const bannerHtml = (filter === "all" && missingTotal > 0)
      ? `<div class="art-missing-banner"><span><strong>${missingTotal}</strong> missing or moved file ${missingTotal === 1 ? "entry" : "entries"} detected.</span><button type="button" class="tiny-btn danger" id="btn-art-clean-banner">Clean Missing</button></div>`
      : "";

    const cardsHtml = filtered.map((a, idx) => {
      const kind = classifyArtifactKind(a);
      const extRaw = String(a.artifact_type || (a.name || "").split(".").pop() || "file").toUpperCase();
      const extShort = extRaw.slice(0, 4);
      const sizeTxt = `${(Number(a.size_bytes || 0) / 1024).toFixed(1)} KB`;
      const delay = Math.min(idx * 24, 240);
      const verifiedTxt = a.exists
        ? (a.verified ? `✓ ${esc(a.verification_summary || "Verified on disk")}` : "Present • Unverified")
        : "Moved or deleted from disk";
      const primaryBtn = a.exists
        ? `<button type="button" class="tiny-btn accent studio-art" data-id="${esc(a.id)}" data-name="${esc(a.name)}" data-path="${esc(a.file_path)}">Studio</button>` +
          `<button type="button" class="tiny-btn prev-art" data-id="${esc(a.id)}" data-name="${esc(a.name)}" data-path="${esc(a.file_path)}">Preview</button>`
        : "";
      const moreMenu = a.exists
        ? `<div class="art-more-wrap">
            <button type="button" class="icon-btn-sm art-more-toggle" aria-label="More actions for ${esc(a.name)}" aria-expanded="false">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="5" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="12" cy="19" r="1"/></svg>
            </button>
            <div class="art-overflow-menu hidden" role="menu">
              <a class="menu-row-btn" role="menuitem" href="/api/artifacts/download/${encodeURIComponent(a.id)}" download="${esc(a.name || "artifact")}">Download</a>
              <button type="button" class="menu-row-btn open-art" role="menuitem" data-path="${esc(a.file_path)}">Open Default App</button>
              <button type="button" class="menu-row-btn reveal-art" role="menuitem" data-path="${esc(a.file_path)}">Show in Folder</button>
              <button type="button" class="menu-row-btn copy-art" role="menuitem" data-path="${esc(a.file_path)}">Copy Path</button>
              <button type="button" class="menu-row-btn ren-art" role="menuitem" data-id="${esc(a.id)}" data-name="${esc(a.name)}">Rename</button>
              <button type="button" class="menu-row-btn attach-art" role="menuitem" data-name="${esc(a.name)}" data-path="${esc(a.file_path)}">Attach to Chat</button>
              <button type="button" class="menu-row-btn danger del-art" role="menuitem" data-id="${esc(a.id)}" data-name="${esc(a.name)}">Remove Entry</button>
            </div>
          </div>`
        : `<button type="button" class="tiny-btn danger del-art" data-id="${esc(a.id)}" data-name="${esc(a.name)}">Remove</button>`;

      return `<div class="artifact-card${a.exists ? "" : " is-missing"}" style="animation-delay:${delay}ms">
        <div class="art-top">
          <div class="art-id-wrap">
            <span class="art-type-glyph is-${esc(kind)}" aria-hidden="true">${esc(extShort)}</span>
            <div class="art-meta-col">
              <strong title="${esc(a.name)}">${esc(a.name)}</strong>
              <div class="mem-val">${sizeTxt} · ${a.exists ? "On disk" : "Missing"}</div>
            </div>
          </div>
          <span class="art-ext">${esc(extRaw)}</span>
        </div>
        <div class="art-verified" title="${esc(a.verification_summary || "")}">${verifiedTxt}</div>
        <div class="art-actions">${primaryBtn}${moreMenu}</div>
      </div>`;
    }).join("");

    grid.innerHTML = bannerHtml + cardsHtml;
    const cleanBtn = grid.querySelector("#btn-art-clean-banner");
    if (cleanBtn) {
      cleanBtn.onclick = async () => {
        try {
          const r = await api("/api/artifacts/prune", { method: "POST" });
          toast(`Removed ${r.removed || 0} missing artifact record(s).`);
          loadArtifacts();
          loadArtifactsCount();
        } catch (e) { toast(e.message, "err"); }
      };
    }

    grid.querySelectorAll(".art-more-toggle").forEach((btn) => {
      btn.onclick = (ev) => {
        ev.stopPropagation();
        const menu = btn.nextElementSibling;
        const wasOpen = menu && !menu.classList.contains("hidden");
        grid.querySelectorAll(".art-overflow-menu").forEach((m) => m.classList.add("hidden"));
        grid.querySelectorAll(".art-more-toggle").forEach((b) => b.setAttribute("aria-expanded", "false"));
        if (menu && !wasOpen) {
          menu.classList.remove("hidden");
          btn.setAttribute("aria-expanded", "true");
        }
      };
    });

    grid.querySelectorAll(".studio-art").forEach((b) => {
      b.onclick = () => window.AriaAtelier?.openArtifactInStudio?.({ id: b.dataset.id, name: b.dataset.name, file_path: b.dataset.path });
    });
    grid.querySelectorAll(".open-art").forEach((b) => (b.onclick = () => openArtifactOnDisk(b.dataset.path)));
    grid.querySelectorAll(".reveal-art").forEach((b) => (b.onclick = () => revealArtifactOnDisk(b.dataset.path)));
    grid.querySelectorAll(".copy-art").forEach((b) => (b.onclick = () => copyTextSafe(b.dataset.path || "", "Copied artifact path.")));
    applyRemoteCompanionControls();
    grid.querySelectorAll(".ren-art").forEach((b) => {
      b.onclick = async () => {
        const dlg = await promptInputDialog({ title: "Rename Artifact", label1: "Filename", val1: b.dataset.name });
        if (!dlg || !dlg.val1?.trim() || dlg.val1.trim() === b.dataset.name) return;
        try {
          await api(`/api/artifacts/${encodeURIComponent(b.dataset.id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: dlg.val1.trim() }),
          });
          toast("Artifact renamed.");
          loadArtifacts();
        } catch (e) { toast(e.message, "err"); }
      };
    });
    grid.querySelectorAll(".attach-art").forEach((b) => {
      b.onclick = () => {
        if (!state.attachments.some((x) => x.path === b.dataset.path)) {
          state.attachments.push({ name: b.dataset.name, path: b.dataset.path });
        }
        renderAttachments();
        switchView("command");
        $("#command-input").focus();
      };
    });
    grid.querySelectorAll(".prev-art").forEach((b) => {
      b.onclick = async () => {
        try {
          const p = await api(`/api/artifacts/preview/${encodeURIComponent(b.dataset.id)}`);
          state.previewPath = b.dataset.path;
          $("#preview-title").textContent = b.dataset.name;
          $("#preview-content").textContent = p.content || "(Empty preview)";
          $("#modal-preview").classList.remove("hidden");
        } catch (e) { toast(e.message, "err"); }
      };
    });
    grid.querySelectorAll(".del-art").forEach((b) => {
      b.onclick = async () => {
        if (!(await confirmDialog("Remove Artifact Entry", `Remove '${b.dataset.name}' from the ARIA Artifacts list? (The file on disk is not deleted.)`))) return;
        try {
          await api(`/api/artifacts/${encodeURIComponent(b.dataset.id)}`, { method: "DELETE" });
          loadArtifacts();
          loadArtifactsCount();
        } catch (e) { toast(e.message, "err"); }
      };
    });
  }

  async function loadArtifacts() {
    const q = ($("#artifact-search")?.value || "").trim();
    try {
      const d = await api(`/api/artifacts?q=${encodeURIComponent(q)}`);
      state.artifacts = d.artifacts || [];
      renderArtifactsGrid();
    } catch (e) { toast(e.message, "err"); }
  }

  // ── Memory CRUD (with Edit + Confirmation) ─────────────────────────────────
  async function loadMemories() {
    const q = ($("#memory-search")?.value || "").trim();
    try {
      const d = await api(`/api/memory?q=${encodeURIComponent(q)}`);
      const list = $("#memory-list");
      const items = d.memories || [];
      if (!items.length) {
        list.innerHTML = q
          ? `<div class="empty-hint">No memories match "${esc(q)}".</div>`
          : `<div class="empty-hint">No stored memories yet. Add a fact, preference, or project detail above so ARIA remembers it across chats.</div>`;
        return;
      }
      list.innerHTML = items
        .map((m) => `
          <div class="mem-row">
            <div class="mem-meta">
              <span class="mem-key">[${esc(m.category)}] ${esc(m.key)}</span>
              <span class="mem-val">${esc(m.content)}</span>
            </div>
            <div class="row-actions">
              <button type="button" class="tiny-btn edit-mem" data-id="${m.id}" data-cat="${esc(m.category)}" data-key="${esc(m.key)}" data-content="${esc(m.content)}">Edit</button>
              <button type="button" class="tiny-btn danger del-mem" data-id="${m.id}" data-key="${esc(m.key)}">Delete</button>
            </div>
          </div>
        `).join("");
      list.querySelectorAll(".edit-mem").forEach((b) => {
        b.onclick = async () => {
          const res = await promptInputDialog({
            title: "Edit Memory Fact",
            label1: "Key",
            val1: b.dataset.key || "",
            label2: "Details",
            val2: b.dataset.content || "",
          });
          if (!res || !res.val1.trim() || !res.val2.trim()) return;
          try {
            await api(`/api/memory/${b.dataset.id}`, {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ key: res.val1.trim(), content: res.val2.trim(), category: b.dataset.cat || "fact" }),
            });
            loadMemories();
            toast("Memory updated.");
          } catch (e) { toast(e.message, "err"); }
        };
      });
      list.querySelectorAll(".del-mem").forEach((b) => {
        b.onclick = async () => {
          if (!(await confirmDialog("Delete Memory", `Remove memory '${b.dataset.key}'?`))) return;
          try {
            await api(`/api/memory/${b.dataset.id}`, { method: "DELETE" });
            loadMemories();
            toast("Memory deleted.");
          } catch (e) { toast(e.message, "err"); }
        };
      });
    } catch (e) { toast(e.message, "err"); }
  }

  // ── Settings, Models, Voice, Storage, Diagnostics, Audit, Logs ──────────────
  function canShowScreenPeek() {
    return Boolean(state.isRemoteSession && state.remoteScreenPeekEnabled);
  }

  function applyRemoteCompanionControls() {
    const remote = Boolean(state.isRemoteSession);
    document.body.classList.toggle("remote-companion", remote);
    $("#remote-host-only-note")?.classList.toggle("hidden", !remote);
    const hostOnlySelectors = [
      "#btn-theme",
      "#btn-mobile-theme",
      "#set-theme",
      "#set-motion",
      "#btn-pull-model",
      ".del-model",
      ".use-model",
      ".pop-model-btn",
      "#popover-model-select",
      "#btn-unload-vram",
      "#btn-settings-unload",
      "#btn-test-tts",
      ".inst-pack",
      ".rm-pack",
      "#btn-mcp-sync",
      "#btn-clear-memory",
      "#btn-quick-undo",
      "#btn-mobile-undo",
      ".undo-rev-btn",
      "#btn-vault-add-folder",
      ".v-reidx",
      ".v-del",
      ".run-code-btn",
      ".save-code-btn",
      ".open-art",
      ".reveal-art",
      ".studio-art",
      "#btn-studio-revise",
      "#btn-storage-dryrun",
      "#btn-preview-open",
      "#btn-launch-onboarding",
    ];
    hostOnlySelectors.forEach((sel) => {
      $$(sel).forEach((el) => {
        if (remote) {
          el.setAttribute("aria-disabled", "true");
          if ("disabled" in el) el.disabled = true;
          if (sel === "#btn-theme" || sel === "#btn-mobile-theme" || sel === "#btn-quick-undo" || sel === "#btn-mobile-undo") {
            el.classList.add("hidden");
          }
        } else {
          el.removeAttribute("aria-disabled");
          if ("disabled" in el) el.disabled = false;
          if (sel === "#btn-theme" || sel === "#btn-mobile-theme" || sel === "#btn-quick-undo" || sel === "#btn-mobile-undo") {
            el.classList.remove("hidden");
          }
        }
      });
    });
    if (remote) {
      $("#view-settings")?.querySelectorAll("input, select, button.host-only-btn").forEach((el) => {
        if (el.id === "btn-refresh-companion" || el.id === "btn-refresh-diag" || el.id === "btn-refresh-audit" || el.id === "settings-search") return;
        el.disabled = true;
      });
    } else {
      $("#view-settings")?.querySelectorAll("input, select, button.host-only-btn").forEach((el) => {
        if (el.id === "set-model" && el.options.length === 1 && !el.value) return;
        el.disabled = false;
      });
    }
  }

  async function getSettingsCached(force = false) {
    if (!force && state._settingsCache && Date.now() - state._settingsCacheTs < 5000) {
      return state._settingsCache;
    }
    const s = await api("/api/settings");
    state._settingsCache = s;
    state._settingsCacheTs = Date.now();
    return s;
  }

  async function loadSettings(force = false) {
    try {
      const s = await getSettingsCached(force);
      state.remoteScreenPeekEnabled = Boolean(s.remote_screen_peek_enabled);
      $("#set-theme").value = s.theme || "obsidian";
      if ($("#set-motion") && (!state._userSetMotion || Date.now() - state._userSetMotion > 2000)) {
        $("#set-motion").value = s.motion_mode || "full";
        window.AriaAtelier?.applyMotionMode?.(s.motion_mode || "full");
      }
      if (typeof s.focus_mode === "boolean" && (!state._userSetFocus || Date.now() - state._userSetFocus > 2000)) {
        window.AriaAtelier?.toggleFocusMode?.(s.focus_mode, false);
      }
      $("#set-profile").value = s.performance_profile || "balanced";
      $("#set-auto-adapt").checked = Boolean(s.auto_adapt_profile);
      if ($("#set-idle-unload-seconds")) $("#set-idle-unload-seconds").value = String(s.idle_unload_seconds ?? 300);
      if ($("#set-auto-gpu-yield")) $("#set-auto-gpu-yield").checked = s.auto_gpu_yield !== false;
      if ($("#set-auto-start-deps")) $("#set-auto-start-deps").checked = s.auto_start_dependencies !== false;
      if ($("#set-stop-owned-on-exit")) $("#set-stop-owned-on-exit").checked = s.stop_owned_dependencies_on_exit !== false;
      if ($("#set-manage-optional-services")) $("#set-manage-optional-services").checked = s.manage_optional_services !== false;
      if ($("#set-auto-reclaim-idle")) $("#set-auto-reclaim-idle").checked = s.auto_reclaim_idle_resources !== false;
      if ($("#set-keep-ollama-running")) $("#set-keep-ollama-running").checked = Boolean(s.keep_ollama_running || s.stop_ollama_on_exit === false);
      $("#set-sandbox").checked = Boolean(s.sandbox_enabled);
      $("#set-autonomy").value = s.autonomy_level || "medium";
      if ($("#set-control-mode")) $("#set-control-mode").value = s.control_mode || "isolated";
      if ($("#set-in-app-hud")) $("#set-in-app-hud").checked = s.in_app_control_hud !== false;
      if ($("#set-desktop-hud")) $("#set-desktop-hud").checked = s.desktop_hud_enabled !== false;
      $("#set-remote").checked = Boolean(s.remote_access_enabled);
      if ($("#set-companion-same-network")) $("#set-companion-same-network").checked = s.companion_same_network !== false;
      if ($("#set-screen-peek")) $("#set-screen-peek").checked = Boolean(s.remote_screen_peek_enabled);
      $("#remote-token-status")?.classList.toggle("hidden", !s.remote_token_configured);
      if ($("#set-global-hotkey")) $("#set-global-hotkey").checked = Boolean(s.global_hotkey_enabled);
      if ($("#set-mcp-enabled")) $("#set-mcp-enabled").checked = Boolean(s.mcp_enabled);
      if ($("#set-browser-cdp-enabled")) $("#set-browser-cdp-enabled").checked = Boolean(s.browser_cdp_enabled);
      if ($("#set-browser-cdp-url")) $("#set-browser-cdp-url").value = s.browser_cdp_url || "http://127.0.0.1:9222";
      if ($("#set-manage-everything-lifecycle")) $("#set-manage-everything-lifecycle").checked = s.manage_everything_lifecycle !== false;
      if ($("#set-everything-enabled")) $("#set-everything-enabled").checked = s.everything_enabled !== false;
      if ($("#set-start-everything-with-aria")) $("#set-start-everything-with-aria").checked = Boolean(s.start_everything_with_aria);
      syncWebSearchToggleUI(Boolean(s.web_search_enabled));
      state.webSearchImages = s.web_search_images !== false;
      if ($("#set-web-search-images")) $("#set-web-search-images").checked = state.webSearchImages;
      $("#set-tts").checked = Boolean(s.voice_tts_enabled);
      $("#set-voice-lang").value = s.voice_language || "auto";
      $("#set-voice-rate").value = s.voice_rate || 1.0;
      $("#voice-rate-val").textContent = `${Number(s.voice_rate || 1.0).toFixed(1)}x`;
      syncTtsPillUI(Boolean(s.voice_tts_enabled));
      const micSel = $("#set-mic-device");
      if (micSel && s.voice_mic_device !== undefined) {
        micSel.dataset.saved = String(s.voice_mic_device || "");
        if (micSel.options.length) micSel.value = micSel.dataset.saved;
      }
      applyRemoteCompanionControls();
    } catch (_) {}
  }

  async function saveSettingsPatch(patch) {
    try {
      if ("focus_mode" in patch) state._userSetFocus = Date.now();
      const res = await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      state._settingsCache = null;
      state._settingsCacheTs = 0;
      refreshStatus();
      return res;
    } catch (e) {
      toast(`Settings error: ${e.message}`, "err");
      return null;
    }
  }

  async function loadMcpServers() {
    const box = $("#mcp-servers-list");
    if (!box) return;
    try {
      const res = await api("/api/mcp/servers");
      const servers = res.servers || [];
      const tools = res.registered_tools || [];
      if (!servers.length) {
        box.innerHTML = `<div class="empty-hint">No external tool servers configured.</div>`;
        return;
      }
      box.innerHTML = servers
        .map((srv) => {
          const argStr = Array.isArray(srv.args) && srv.args.length ? ` ${srv.args.join(" ")}` : "";
          return (
            `<div class="data-row">` +
            `<div class="mem-meta"><span class="mem-key">${esc(srv.name || srv.id)} ${srv.enabled ? "• Enabled" : "• Off"}</span>` +
            `<span class="mem-val">${esc((srv.command || "") + argStr)}</span></div>` +
            `<div class="row-actions"><button type="button" class="tiny-btn danger del-mcp-btn host-only-btn" data-id="${esc(srv.id)}">Remove</button></div>` +
            `</div>`
          );
        })
        .join("") + (tools.length ? `<div class="attach-meta-sub">${tools.length} tool(s) currently synced.</div>` : "");
      box.querySelectorAll(".del-mcp-btn").forEach((b) => {
        b.onclick = async () => {
          const ok = await confirmDialog("Remove Tool Server?", "Disconnect this external MCP server configuration?");
          if (!ok) return;
          try {
            await api(`/api/mcp/servers/${encodeURIComponent(b.dataset.id)}`, { method: "DELETE" });
            toast("Tool server removed.", "ok");
            loadMcpServers();
          } catch (e) { toast(e.message || "Could not remove server.", "err"); }
        };
      });
      applyRemoteCompanionControls();
    } catch (e) {
      box.innerHTML = `<div class="empty-hint">${esc(e.message || "Could not load tool servers.")}</div>`;
    }
  }

  function formatQuickModelLabel(name, md = null) {
    const raw = String(name || "");
    const param = String(md?.parameter_size || "").trim().toUpperCase();
    if (param && /^\d+(?:\.\d+)?[BM]$/.test(param)) return param.replace(/\.0([BM])$/, "$1");
    const m = raw.match(/:(\d+(?:\.\d+)?[bBmM])(?:-|$)/);
    if (m) return m[1].toUpperCase();
    return raw.split(":")[0].slice(0, 10) || raw;
  }

  function isHelperOrEmbedModel(name) {
    const low = String(name || "").toLowerCase();
    return /embed|mai-ui/.test(low);
  }

  function renderPopoverModelSwitcher() {
    const pillsEl = $("#popover-model-pills");
    const selEl = $("#popover-model-select");
    const noteEl = $("#popover-model-note");
    if (!pillsEl || !selEl) return;

    const detailed = Array.isArray(state.modelsDetailed) ? state.modelsDetailed : [];
    const active = state.currentModel || "";
    const effective = state.effectiveModel || active;

    if (!detailed.length) {
      pillsEl.innerHTML = "";
      selEl.innerHTML = `<option value="">${active ? esc(active) : "No local models installed"}</option>`;
      selEl.disabled = true;
      if (noteEl) noteEl.classList.add("hidden");
      return;
    }

    const chatModels = detailed.filter((md) => !isHelperOrEmbedModel(md.name));
    const paramSortVal = (md) => {
      const m = String(md.parameter_size || md.name || "").match(/(\d+(?:\.\d+)?)\s*([bBmM])/);
      if (!m) return Number(md.size_gb || 999);
      return Number(m[1]) * (m[2].toLowerCase() === "m" ? 0.001 : 1);
    };
    const quickList = (chatModels.length ? chatModels : detailed)
      .slice()
      .sort((a, b) => paramSortVal(a) - paramSortVal(b))
      .slice(0, 4);
    const seenLabels = new Set();
    pillsEl.innerHTML = quickList.map((md) => {
      let lbl = formatQuickModelLabel(md.name, md);
      if (seenLabels.has(lbl)) lbl = String(md.name).split(":")[1] || String(md.name).slice(0, 10);
      seenLabels.add(lbl);
      const isAct = md.name === active;
      const tipParts = [md.name];
      if (md.size_gb != null) tipParts.push(`${md.size_gb} GB`);
      if (/-text\b/i.test(md.name)) tipParts.push("text-only");
      return `<button type="button" class="pop-model-btn${isAct ? " active" : ""}" data-model="${esc(md.name)}" title="${esc(tipParts.join(" · "))}" aria-pressed="${isAct}"${state.isRemoteSession ? " disabled" : ""}>${esc(lbl)}</button>`;
    }).join("");
    pillsEl.querySelectorAll(".pop-model-btn").forEach((b) => {
      b.onclick = () => switchActiveModel(b.dataset.model);
    });

    selEl.innerHTML = detailed.map((md) => {
      const bits = [md.name];
      if (md.size_gb != null) bits.push(`${md.size_gb} GB`);
      if (/-text\b/i.test(md.name)) bits.push("text-only");
      else if (/mai-ui/i.test(md.name)) bits.push("vision helper");
      return `<option value="${esc(md.name)}">${esc(bits.join(" · "))}</option>`;
    }).join("");
    selEl.value = detailed.some((md) => md.name === active) ? active : detailed[0].name;
    selEl.disabled = Boolean(state.isRemoteSession);

    if (noteEl) {
      const notes = [];
      if (state.effectiveProfile === "eco" && effective && active && effective !== active) {
        notes.push(`Eco mode uses ${effective} fallback — pick Balanced or Perf to run ${active}.`);
      } else if (/-text\b/i.test(active)) {
        notes.push("Text-only model (uses vision helper for screenshots). Previous model unloads automatically on switch.");
      }
      if (notes.length) {
        noteEl.textContent = notes.join(" ");
        noteEl.classList.remove("hidden");
      } else {
        noteEl.textContent = "";
        noteEl.classList.add("hidden");
      }
    }
  }

  async function switchActiveModel(modelName) {
    const target = String(modelName || "").trim();
    if (!target || state.isRemoteSession) return;
    if (target === state.currentModel) return;
    const res = await saveSettingsPatch({ model: target });
    if (!res) return;
    state.currentModel = target;
    const setSel = $("#set-model");
    if (setSel) setSel.value = target;
    const extraNotes = [];
    if (state.effectiveProfile === "eco") extraNotes.push("Eco mode falls back to 2B — switch to Balanced or Perf to run it");
    if (/-text\b/i.test(target)) extraNotes.push("text-only");
    toast(`Switched model to ${target}${extraNotes.length ? ` (${extraNotes.join("; ")})` : ""}.`, "ok");
    if (state.view === "settings" && state.settingsSec === "sec-models") {
      await loadModelsSection();
    }
    await refreshStatus();
  }

  async function loadModelsSection() {
    try {
      const m = await api("/api/models");
      const sel = $("#set-model");
      const detailed = Array.isArray(m.models_detailed) ? m.models_detailed : [];
      state.modelsDetailed = detailed;
      state.currentModel = m.active_model || "";
      state.effectiveModel = m.effective_model || state.currentModel;
      state.effectiveProfile = m.effective_profile || state.effectiveProfile;
      if (detailed.length) {
        sel.innerHTML = detailed.map((md) => {
          const desc = [
            md.size_gb != null ? `${md.size_gb} GB` : "",
            md.parameter_size || "",
            /-text\b/i.test(md.name) ? "text-only" : (/mai-ui/i.test(md.name) ? "vision helper" : ""),
          ].filter(Boolean).join(" · ");
          return `<option value="${esc(md.name)}">${esc(md.name)}${desc ? ` — ${esc(desc)}` : ""}</option>`;
        }).join("");
        sel.value = m.active_model || detailed[0].name || "";
        sel.disabled = Boolean(state.isRemoteSession);
      } else {
        sel.innerHTML = `<option value="">No local models installed (start Ollama &amp; pull qwen3.5:4b)</option>`;
        sel.value = "";
        sel.disabled = true;
      }
      const testBtn = $("#btn-test-model");
      if (testBtn) testBtn.disabled = !sel.value;

      const tbl = $("#installed-models-table");
      tbl.innerHTML = detailed.map((md) => {
        const isAct = md.name === m.active_model;
        const roleTag = /-text\b/i.test(md.name)
          ? " • Text-only"
          : (/mai-ui/i.test(md.name) ? " • Vision helper" : "");
        return `
        <div class="data-row">
          <div class="mem-meta">
            <span class="mem-key">${esc(md.name)}${isAct ? " • ACTIVE" : ""}</span>
            <span class="mem-val">${esc(md.parameter_size || "Local model")} • ${md.size_gb} GB${md.quantization ? ` • ${esc(md.quantization)} compression` : ""}${roleTag}</span>
          </div>
          <div class="row-actions">
            ${isAct
              ? `<span class="badge-pill ok">Active</span>`
              : `<button type="button" class="tiny-btn accent use-model host-only-btn" data-model="${esc(md.name)}">Use</button><button type="button" class="tiny-btn del-model host-only-btn" data-model="${esc(md.name)}">Remove</button>`}
          </div>
        </div>
      `;
      }).join("") || `<div class="empty-hint">No local AI models installed yet. Install Ollama and pull <code>qwen3.5:4b</code> (balanced default) above.</div>`;
      tbl.querySelectorAll(".use-model").forEach((b) => {
        b.onclick = () => withBusy(b, () => switchActiveModel(b.dataset.model), "Switching…");
      });
      tbl.querySelectorAll(".del-model").forEach((b) => {
        b.onclick = () => withBusy(b, async () => {
          const ok = await confirmDialog("Remove Local Model", `Delete Ollama model '${b.dataset.model}' from disk?`);
          if (!ok) return;
          try {
            await api("/api/models/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: b.dataset.model }) });
            toast(`Removed ${b.dataset.model}`);
            loadModelsSection();
            refreshStatus();
          } catch (e) { toast(e.message, "err"); }
        });
      });
      renderPopoverModelSwitcher();
      applyRemoteCompanionControls();
    } catch (e) { toast(e.message, "err"); }
  }

  async function loadVoiceSection() {
    try {
      const [vs, pk, st] = await Promise.all([api("/api/voice/status"), api("/api/packs"), getSettingsCached(false)]);
      const micSel = $("#set-mic-device");
      const mics = Array.isArray(vs.microphones) ? vs.microphones : [];
      micSel.innerHTML = mics.length
        ? `<option value="">System Default Microphone</option>` + mics.map((mic) => `<option value="${mic.index}">${esc(mic.name)}</option>`).join("")
        : `<option value="">No microphones detected (using system default)</option>`;
      micSel.value = String(st.voice_mic_device || "");

      $("#packs-list").innerHTML = (pk.packs || []).map((p) => `
        <div class="data-row">
          <div class="mem-meta">
            <span class="mem-key">${esc(p.name)} (${p.size_mb} MB)</span>
            <span class="mem-val">${esc(p.description)}</span>
          </div>
          <div class="row-actions">
            ${p.installed
              ? `<button type="button" class="btn-danger-outline rm-pack" data-id="${esc(p.id)}" data-name="${esc(p.name)}">Remove</button>`
              : `<button type="button" class="btn-primary inst-pack" data-id="${esc(p.id)}">Install Pack</button>`}
          </div>
        </div>
      `).join("");
      $("#packs-list").querySelectorAll(".inst-pack").forEach((b) => {
        b.onclick = async () => {
          b.disabled = true; b.textContent = "Installing...";
          try {
            const res = await api("/api/packs/install", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: b.dataset.id }) });
            toast(res.message || "Pack installed.");
            loadVoiceSection();
          } catch (e) { toast(e.message, "err"); b.disabled = false; b.textContent = "Install Pack"; }
        };
      });
      $("#packs-list").querySelectorAll(".rm-pack").forEach((b) => {
        b.onclick = async () => {
          if (!(await confirmDialog("Remove Voice Pack", `Delete local files for '${b.dataset.name}'?`))) return;
          try {
            await api("/api/packs/remove", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: b.dataset.id }) });
            toast("Voice pack removed.");
            loadVoiceSection();
          } catch (e) { toast(e.message, "err"); }
        };
      });
      applyRemoteCompanionControls();
    } catch (_) {}
  }

  async function loadStorage() {
    const grid = $("#storage-breakdown-grid");
    if (grid && !grid.querySelector(".metric-box:not(.skeleton-box)")) {
      grid.innerHTML = ["Python Runtime", "AI Models", "Browser Cache", "Temp & __pycache__"]
        .map((lbl) => `<div class="metric-box skeleton-box"><span>${lbl}</span><strong>Loading…</strong><small>Measuring disk usage…</small></div>`)
        .join("");
    }
    try {
      const st = await api("/api/storage");
      const b = st.breakdown || {};
      const cards = [
        ["Python Environment (.venv)", `${b.venv_mb ?? 0} MB`, "Core runtime & packages"],
        ["Ollama AI Models", `${b.ollama_models_gb ?? 0} GB`, `${(st.models || []).length} installed local model(s)`],
        ["ARIA App Code", `${b.app_code_mb ?? 0} MB`, "Source Python + offline UI assets"],
        ["Packaged Build (dist)", `${b.dist_build_mb ?? 0} MB`, b.dist_build_mb > 0 ? "Compiled local bundle" : "Not currently built"],
        ["Browser Profile & Cache", `${b.browser_cache_mb ?? 0} MB`, `Persistent profile total: ${b.browser_profile_mb ?? 0} MB`],
        ["Reclaimable Caches & Temp", `${b.reclaimable_mb ?? 0} MB`, `Temp/shots ${((b.temp_mb || 0) + (b.screenshots_mb || 0)).toFixed(2)} MB • pycache ${b.pycache_mb ?? 0} MB`],
      ];
      if (grid) {
        grid.innerHTML = cards
          .map(([lbl, val, sub]) => `<div class="metric-box"><span>${lbl}</span><strong>${val}</strong><small>${sub}</small></div>`)
          .join("");
      }
    } catch (e) {
      if (grid) {
        grid.innerHTML = `<div class="metric-box"><span>Storage Unavailable</span><strong>Error</strong><small>${esc(e.message || "Could not read disk usage.")}</small></div>`;
      }
    }
  }

  function formatEngineDetail(raw) {
    const str = String(raw || "").trim();
    if (!str) return "";
    if (str.startsWith("{") || str.startsWith("[")) {
      try {
        const obj = JSON.parse(str);
        const chips = [];
        if (obj.version) chips.push(`v${obj.version}`);
        if (obj.data?.permissions && typeof obj.data.permissions === "object") {
          Object.entries(obj.data.permissions).forEach(([k, v]) => {
            const st = typeof v === "object" ? (v?.state || "") : String(v ?? "");
            if (st) chips.push(`${k.replace(/_/g, " ")}: ${st.replace(/_/g, " ")}`);
          });
        } else if (typeof obj === "object" && !Array.isArray(obj)) {
          Object.entries(obj).slice(0, 5).forEach(([k, v]) => {
            if (typeof v !== "object") chips.push(`${k}: ${v}`);
          });
        }
        if (chips.length) {
          return `<div class="doctor-kv-list">${chips.map((c) => `<span class="doctor-kv-chip">${esc(c)}</span>`).join("")}</div>`;
        }
      } catch (_) {}
      // Handle truncated JSON cleanly instead of dumping braces
      const verMatch = str.match(/"version"\s*:\s*"([^"]+)"/);
      const statePairs = [...str.matchAll(/"([a-z_]+)"\s*:\s*\{\s*"state"\s*:\s*"([^"]+)"/g)].map((m) => `${m[1].replace(/_/g, " ")}: ${m[2].replace(/_/g, " ")}`);
      const chips = [...(verMatch ? [`v${verMatch[1]}`] : []), ...statePairs];
      if (chips.length) {
        return `<div class="doctor-kv-list">${chips.map((c) => `<span class="doctor-kv-chip">${esc(c)}</span>`).join("")}</div>`;
      }
    }
    return `<small>${esc(str)}</small>`;
  }

  async function loadDiagnostics() {
    const cardsEl = $("#diagnostics-cards");
    if (cardsEl && !cardsEl.querySelector(".metric-box:not(.skeleton-box)")) {
      cardsEl.innerHTML = ["System", "Memory", "Graphics", "Runtime"]
        .map((lbl) => `<div class="metric-box skeleton-box"><span>${lbl}</span><strong>&nbsp;</strong><small>Inspecting device health…</small></div>`)
        .join("");
    }
    try {
      const d = await api("/api/diagnostics");
      const hw = d.hardware || {};
      const live = d.live || {};
      const gpu = live.gpu || {};
      const compilers = hw.compilers || {};
      const browsers = hw.browsers || {};
      const office = hw.office || {};
      const officeList = ["word", "excel", "powerpoint"].filter((k) => office[k]).map((k) => k[0].toUpperCase() + k.slice(1)).join("/") || "python-docx/pptx";
      const kv = d.inference?.kv_cache || {};
      const infStats = d.inference?.stats || {};
      const cpuPct = Math.max(0, Math.min(100, Number(live.cpu_percent || 0)));
      const ramTot = Number(live.ram_total_gb || hw.ram_total_gb || 0);
      const ramFree = Number(live.ram_free_gb || 0);
      const ramUsedPct = ramTot > 0 ? Math.max(0, Math.min(100, ((ramTot - ramFree) / ramTot) * 100)) : 0;
      const vramPct = gpu.available && gpu.vram_total_mb > 0 ? Math.max(0, Math.min(100, ((gpu.vram_used_mb || 0) / gpu.vram_total_mb) * 100)) : null;
      const meterTone = (p) => (p >= 85 ? "err" : p >= 65 ? "warn" : "ok");
      const meterBar = (pct) => pct === null ? "" : `<div class="metric-meter"><div class="metric-meter-fill ${meterTone(pct)}" style="--meter-pct:${(pct / 100).toFixed(3)}"></div></div>`;

      const cards = [
        ["CPU Load", `${Math.round(cpuPct)}%`, `${hw.cpu_name || "CPU"} (${hw.cpu_cores || "?"}C/${hw.cpu_threads || "?"}T)`, cpuPct],
        ["RAM Available", `${ramFree.toFixed(1)} / ${ramTot.toFixed(1)} GB`, `ARIA Process: ${live.aria_rss_mb || 0} MB`, ramUsedPct],
        ["NVIDIA GPU VRAM", gpu.available ? `${gpu.vram_used_mb} / ${gpu.vram_total_mb} MiB` : "Unavailable", `${gpu.name || "GPU"} • Free ${gpu.vram_free_mb || 0} MiB • Util ${gpu.gpu_util_pct || 0}%`, vramPct],
        ["KV Cache & Context", `${kv.kv_cache_type || "q8_0"} · ${d.inference?.num_ctx || 4096}`, `FlashAttn: ${kv.flash_attention ? "ON" : "OFF"} · Reuse: ${kv.prefix_reuse_rate_pct ?? 0}%`, null],
        ["Power & Battery", live.on_battery ? `Battery ${live.battery_percent ?? "?"}%` : "AC Power", `${hw.os || "Windows 11"} · ${hw.hostname || "PC"}`, live.on_battery && live.battery_percent != null ? Number(live.battery_percent) : null],
        ["Toolchain", `${compilers.gcc ? "GCC Ready" : "No GCC"} · ${browsers.edge ? "Edge" : browsers.chrome ? "Chrome" : "Browser"}`, `Office: ${officeList} · WebView2 ${hw.webview2_version || ""}`, null],
        ["Ollama Runtime", d.inference?.online ? "Online" : "Offline", `Loaded: ${(d.inference?.loaded_models || []).map((m) => m.name).join(", ") || "None (VRAM Idle)"} · Calls: ${infStats.total_calls || 0}`, null],
      ];
      $("#diagnostics-cards").innerHTML = cards
        .map(([lbl, val, sub, pct]) => `<div class="metric-box"><span>${lbl}</span><strong>${esc(val)}</strong><small>${esc(sub)}</small>${meterBar(pct)}</div>`)
        .join("");

      const doctorBox = $("#doctor-engines-list");
      const engines = d.accelerators?.engines || [];
      if (doctorBox) {
        doctorBox.innerHTML = engines.length
          ? engines.map((e) => {
              const copyBtn = !e.active && e.install_cmd
                ? `<button type="button" class="btn-ghost doctor-copy-btn" data-cmd="${esc(e.install_cmd)}">Copy Install</button>`
                : "";
              const pillCls = e.active ? "ok" : "idle";
              return `<div class="data-row">
                <div><strong>${esc(e.name)}</strong><span class="doctor-status-pill ${pillCls}">${esc(e.status_label)}</span><div>${formatEngineDetail(e.detail)}</div></div>
                ${copyBtn ? `<div class="row-actions">${copyBtn}</div>` : ""}
              </div>`;
            }).join("")
          : `<div class="empty-hint">No accelerator checks returned.</div>`;
        doctorBox.querySelectorAll(".doctor-copy-btn").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const cmd = btn.getAttribute("data-cmd") || "";
            if (!cmd) return;
            try {
              const ok = await copyTextSafe(cmd);
              if (!ok) return;
              const prev = btn.textContent;
              btn.textContent = "Copied!";
              setTimeout(() => { btn.textContent = prev || "Copy Install"; }, 1400);
            } catch (_) {}
          });
        });
      }

      const lcBox = $("#doctor-lifecycle-list");
      const lc = d.lifecycle || d.accelerators?.lifecycle || {};
      if (lcBox) {
        const loadedNames = (d.inference?.loaded_models || []).map((m) => m.name).join(", ") || "None (GPU memory idle)";
        const vramTxt = gpu.available ? `${gpu.vram_used_mb || 0} / ${gpu.vram_total_mb || 0} MiB` : "Unavailable";
        const evState = lc.everything_enabled === false
          ? "Built-in folder scan (Everything disabled)"
          : (lc.everything_started_by_aria ? "Managed by ARIA (active)" : "Idle (starts on demand)");
        const managedProcs = Array.isArray(lc.managed_processes) ? lc.managed_processes : [];
        const extProcs = Array.isArray(lc.external_services) ? lc.external_services : [];
        const browserProcs = managedProcs.filter((p) => p.category === "browser");
        const fmtProc = (p) => {
          const ram = p.ram_mb != null ? ` • ${p.ram_mb} MB` : "";
          const cpu = p.cpu_percent != null ? ` • ${p.cpu_percent}% CPU` : "";
          const vram = p.gpu_vram_mb != null ? ` • ${p.gpu_vram_mb} MiB VRAM` : "";
          const up = p.uptime_s != null ? ` • ${Math.round(p.uptime_s)}s` : "";
          const owner = p.owned || p.ownership_status === "aria_owned" ? "managed" : "external";
          return `${p.name} (${owner}${cpu}${ram}${vram}${up})`;
        };
        const procSummary = managedProcs.length
          ? managedProcs.map(fmtProc).join(", ")
          : "None running";
        const extSummary = extProcs.length
          ? extProcs.map(fmtProc).join(", ")
          : "None";
        const rows = [
          ["Process Cleanup Guard", lc.job_object_active ? "Active (auto-cleans on exit)" : "Inactive"],
          ["File Search Indexer", evState],
          ["Managed Browsers", browserProcs.length ? `${browserProcs.length} active (managed)` : "Idle"],
          ["Local AI Memory & Server", `${vramTxt} • Models: ${loadedNames} • ${lc.ollama_started_by_aria ? "Started by ARIA" : "External / idle"}`],
          ["ARIA-Managed Processes", procSummary],
          ["External Reused Services", extSummary],
          ["Background Workers", `${(lc.managed_threads || []).filter((t) => t.alive).length} active`],
        ];
        lcBox.innerHTML = rows
          .map(([k, v]) => `<div class="data-row"><strong>${esc(k)}</strong><span>${esc(v)}</span></div>`)
          .join("");
      }
    } catch (e) {
      if (cardsEl) {
        cardsEl.innerHTML = `<div class="metric-box"><span>Diagnostics Unavailable</span><strong>Offline</strong><small>${esc(e.message || "Could not read system diagnostics.")}</small></div>`;
      }
    }
  }

  async function loadAudit() {
    try {
      const d = await api("/api/audit");
      const box = $("#audit-table");
      const rows = d.entries || [];
      box.innerHTML = rows.length
        ? rows.map((r) => `<div class="data-row"><span>[${esc(r.category)}] ${esc(r.action)} • <strong>${esc(r.decision)}</strong></span><span class="mem-val">${esc(r.details_redacted || r.details || "")}</span></div>`).join("")
        : `<div class="empty-hint">No security events logged yet.</div>`;
    } catch (_) {}
  }

  function connectLogStream() {
    if (state.logsEventSource) return;
    const pre = $("#live-logs-box");
    pre.textContent = "";
    const es = new EventSource("/api/stream_logs");
    state.logsEventSource = es;
    es.onmessage = (ev) => {
      try {
        const l = JSON.parse(ev.data);
        const ts = l.timestamp || l.time || "";
        const lvl = l.level || "INFO";
        const cat = l.category || l.module || "SYSTEM";
        const line = `[${ts}] [${lvl}] ${cat}: ${l.message || ""}\n`;
        pre.textContent += line;
        if (pre.textContent.length > 24000) pre.textContent = pre.textContent.slice(-18000);
        pre.scrollTop = pre.scrollHeight;
      } catch (_) {}
    };
    es.onerror = () => {
      es.close();
      state.logsEventSource = null;
    };
  }

  // ── Command Palette (Ctrl+K with keyboard navigation) ──────────────────────
  function openPalette() {
    state._lastFocusEl = document.activeElement;
    $("#modal-palette").classList.remove("hidden");
    const inp = $("#palette-input");
    inp.value = "";
    state.paletteIdx = 0;
    renderPaletteItems("");
    inp.focus();
  }

  function renderPaletteItems(query) {
    const q = query.toLowerCase().trim();
    const extraActions = window.AriaAtelier?.getExtraPaletteItems ? window.AriaAtelier.getExtraPaletteItems(query) : [];
    const actions = [
      { label: "New Chat Conversation", hint: "Ctrl+N", run: createNewChat },
      { label: "Switch to Command Center", hint: "Alt+1", run: () => switchView("command") },
      { label: "Open Artifacts Workspace", hint: "Alt+2", run: () => switchView("artifacts") },
      { label: "Open Library (Memory, Bookmarks & Vault)", hint: "Alt+3", run: () => switchView("memory") },
      { label: "Open Settings & Hardware Diagnostics", hint: "Alt+4", run: () => switchView("settings") },
      { label: "Toggle Theme (Carbon Matte / Warm Alabaster)", hint: "Theme", run: () => saveSettingsPatch({ theme: state.theme === "obsidian" ? "ivory" : "obsidian" }) },
      ...(state.isRemoteSession ? [] : (state.modelsDetailed || []).map((md) => ({
        label: `Switch Model: ${md.name}`,
        hint: md.name === state.currentModel ? "Active" : (md.size_gb != null ? `${md.size_gb} GB` : "Model"),
        run: () => switchActiveModel(md.name),
      }))),
      ...(state.isRemoteSession ? [] : [{ label: "Free GPU Memory (Unload AI Model)", hint: "VRAM", run: () => api("/api/models/unload", { method: "POST" }).then(() => { toast("GPU memory released."); refreshMiniTelemetry(); }).catch((e) => toast(e.message, "err")) }]),
      { label: "Clean Temporary Files & Cache", hint: "Storage", run: () => { switchView("settings", "sec-storage"); } },
      ...state.workflows.map((w) => ({ label: `Run Workflow: ${w.name}`, hint: "Workflow", run: () => runWorkflowPrompted(w.name, w.command_template) })),
      ...state.conversations.slice(0, 12).map((c) => ({ label: `Open Chat: ${c.title}`, hint: c.is_running ? "Running" : "Chat", run: () => selectConversation(c.id, true) })),
      ...extraActions,
    ].filter((a) => !q || a.label.toLowerCase().includes(q) || String(a.hint || "").toLowerCase().includes(q));

    state.paletteActions = actions;
    if (state.paletteIdx >= actions.length) state.paletteIdx = 0;

    const container = $("#palette-results");
    if (!actions.length) {
      container.innerHTML = `<div class="palette-empty">No matching commands, workflows, or conversations.</div>`;
      return;
    }
    container.innerHTML = actions.map((a, idx) => `<button type="button" class="palette-item ${idx === state.paletteIdx ? "selected" : ""}" data-idx="${idx}"><span>${esc(a.label)}</span><span class="rail-item-meta">${esc(a.hint)}</span></button>`).join("");
    container.querySelectorAll(".palette-item").forEach((el) => {
      el.onclick = () => {
        $("#modal-palette").classList.add("hidden");
        actions[Number(el.dataset.idx)].run();
      };
    });
  }

  // ── Push-to-Talk Voice Recording (Laptop Mic or Remote Browser Upload) ─────
  function stopRemoteMediaTracks() {
    if (state._mediaStream) {
      try { state._mediaStream.getTracks().forEach((t) => t.stop()); } catch (_) {}
      state._mediaStream = null;
    }
  }

  async function toggleVoiceRecording() {
    const micBtn = $("#btn-voice-mic");
    const banner = $("#voice-live-banner");
    const liveLbl = $("#voice-live-label");
    if (!state.isRecording) {
      if (state.isRemoteSession) {
        if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
          toast("Audio recording is not supported in this browser.", "err");
          return;
        }
        try {
          const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
          const mime = MediaRecorder.isTypeSupported?.("audio/webm") ? "audio/webm" : "";
          const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
          state._mediaStream = stream;
          state._mediaRecorder = recorder;
          state._mediaChunks = [];
          recorder.ondataavailable = (ev) => {
            if (ev.data && ev.data.size > 0) state._mediaChunks.push(ev.data);
          };
          recorder.start();
          state.isRecording = true;
          micBtn.classList.add("recording");
          if (liveLbl) liveLbl.textContent = "Recording on this device…";
          banner.classList.remove("hidden");
        } catch (e) {
          stopRemoteMediaTracks();
          state._mediaRecorder = null;
          state.isRecording = false;
          toast(`Microphone unavailable: ${e.message}`, "err");
        }
        return;
      }
      try {
        const dev = $("#set-mic-device")?.value;
        await api("/api/voice/record/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(dev ? { device_index: Number(dev) } : {}),
        });
        state.isRecording = true;
        micBtn.classList.add("recording");
        if (liveLbl) liveLbl.textContent = "Listening locally on this device…";
        banner.classList.remove("hidden");
      } catch (e) {
        state.isRecording = false;
        toast(`Microphone unavailable: ${e.message}`, "err");
      }
    } else {
      micBtn.classList.remove("recording");
      banner.classList.add("hidden");
      if (state.isRemoteSession && state._mediaRecorder) {
        const recorder = state._mediaRecorder;
        state._mediaRecorder = null;
        try {
          const audioBlob = await new Promise((resolve, reject) => {
            recorder.onstop = () => resolve(new Blob(state._mediaChunks || [], { type: recorder.mimeType || "audio/webm" }));
            recorder.onerror = (ev) => reject(ev?.error || new Error("Recording error"));
            try { recorder.stop(); } catch (err) { reject(err); }
          });
          toast("Transcribing voice note…");
          const fd = new FormData();
          fd.append("audio", audioBlob, "voice.webm");
          fd.append("language", $("#set-voice-lang")?.value || "auto");
          const res = await api("/api/voice/transcribe", { method: "POST", body: fd });
          if (res.text) {
            const inp = $("#command-input");
            inp.value = (inp.value ? inp.value + " " : "") + res.text;
            inp.focus();
            toast("Voice transcribed.", "ok");
          }
        } catch (e) {
          toast(e.message || "Voice transcription failed.", "err");
        } finally {
          state.isRecording = false;
          state._mediaChunks = [];
          stopRemoteMediaTracks();
        }
        return;
      }
      try {
        toast("Transcribing voice locally…");
        const lang = $("#set-voice-lang")?.value || "auto";
        const res = await api("/api/voice/record/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ language: lang }),
        });
        if (res.text) {
          const inp = $("#command-input");
          inp.value = (inp.value ? inp.value + " " : "") + res.text;
          inp.focus();
          toast("Voice transcribed.", "ok");
        }
      } catch (e) {
        toast(e.message || "Voice transcription failed.", "err");
      } finally {
        state.isRecording = false;
      }
    }
  }

  // ── Onboarding Check ───────────────────────────────────────────────────────
  async function maybeShowOnboarding(force = false) {
    if (!force) {
      if (state.userNavigated || state.isRemoteSession) return;
      try {
        if (sessionStorage.getItem("aria_ob_dismissed") === "1") return;
      } catch (_) {}
    }
    try {
      const ob = await api("/api/onboarding/check");
      if (!force && (ob.completed || state.userNavigated)) return;
      const hw = ob.hardware || {};
      const live = ob.live || {};
      const ramGb = Number(live.ram_total_gb || hw.ram_total_gb || 0);
      const gpuLabel = live.gpu?.available
        ? `GPU accelerated${live.gpu?.name ? ` · ${live.gpu.name}` : ""}`
        : "CPU mode";
      const installed = Array.isArray(ob.installed_models) ? ob.installed_models : [];
      const modelList = installed.length ? installed.join(", ") : "None installed yet";
      const recModel = ob.recommended_model || "qwen3.5:4b";
      const ready = Boolean(ob.ollama_online && installed.length > 0);
      const engineHtml = ready
        ? `<div class="metric-box"><span>Local AI Engine</span><strong>Ready ✓</strong><small>Installed: ${esc(modelList)}</small></div>`
        : ob.ollama_online
          ? `<div class="metric-box"><span>Local AI Model</span><strong>Not Found</strong><small>Ollama is running, but no model is pulled yet. Run <code>ollama pull ${esc(recModel)}</code> in terminal, then click Retry.</small><div style="margin-top:6px;"><button type="button" id="btn-onboard-retry" class="tiny-btn accent">Retry Check</button></div></div>`
          : `<div class="metric-box"><span>Local AI Engine</span><strong>Offline</strong><small>1. <a href="https://ollama.com/download" target="_blank" rel="noopener">Download &amp; install Ollama</a><br/>2. Launch Ollama, then run <code>ollama pull ${esc(recModel)}</code></small><div style="margin-top:6px;"><button type="button" id="btn-onboard-retry" class="tiny-btn accent">Retry Check</button></div></div>`;
      $("#onboard-body").innerHTML = `
        <div class="metric-box"><span>Your Computer</span><strong>${esc(hw.os || "Windows")}</strong><small>${esc(hw.cpu_name || "Local processor")}</small></div>
        <div class="metric-box"><span>Memory &amp; Graphics</span><strong>${ramGb ? `${ramGb.toFixed(0)} GB RAM` : "Ready"}</strong><small>${esc(gpuLabel)}</small></div>
        ${engineHtml}
        <div class="metric-box"><span>Recommended Setup</span><strong>${esc(recModel)}</strong><small>Profile: ${esc((ob.recommended_profile || "balanced").replace(/^./, (c) => c.toUpperCase()))} · Private offline</small></div>
        <div class="metric-box"><span>Browser &amp; Pointer Isolation</span><strong>Isolated by Default</strong><small>ARIA uses its own Playwright profile (no personal Chrome/Edge cookies or open tabs) and an <strong>Isolated Virtual Cursor</strong> that never moves your real mouse. Switch to <strong>Shared Physical Mouse</strong> or loopback-only CDP (<code>127.0.0.1:9222</code>) anytime in <em>Settings → Privacy &amp; Sandbox</em>.</small></div>
      `;
      const finBtn = $("#btn-onboard-finish");
      const laterBtn = $("#btn-onboard-later");
      if (finBtn) {
        finBtn.disabled = !ready;
        finBtn.className = ready ? "btn-primary" : "btn-ghost";
        finBtn.textContent = ready ? "Finish Setup & Start" : "Finish Setup (Model Required)";
      }
      if (laterBtn) {
        laterBtn.className = ready ? "btn-ghost" : "btn-primary";
        laterBtn.textContent = ready ? "Skip for Now" : "Skip for Now (Set Up Later)";
      }
      $("#btn-onboard-retry")?.addEventListener("click", () => maybeShowOnboarding(true));
      state._lastFocusEl = document.activeElement;
      $("#modal-onboarding").classList.remove("hidden");
    } catch (_) {}
  }

  function renderCompanionConnectivity(conn) {
    const card = $("#companion-firewall-banner");
    if (!card || !conn) return;
    card.classList.remove("hidden", "is-warn", "is-ok");
    const badge = $("#companion-fw-badge");
    const sum = $("#companion-fw-summary");
    const fixRow = $("#companion-fw-fix-row");
    const fixCmd = $("#companion-fw-cmd");
    const isWarn = conn.status === "firewall_blocked" || conn.status === "listener_mismatch";
    const isOk = conn.status === "ok";
    card.classList.add(isWarn ? "is-warn" : isOk ? "is-ok" : "");
    if (badge) {
      badge.className = `badge-pill ${isWarn ? "warn" : isOk ? "ok" : ""}`;
      badge.textContent = conn.status === "firewall_blocked"
        ? `Firewall Blocked (${conn.network_profile || "Public"})`
        : conn.status === "listener_mismatch"
          ? "Rebinding Listener"
          : conn.status === "disabled"
            ? "Companion Off"
            : `OK · ${conn.listener_host || "127.0.0.1"}:${conn.network_profile || "Ready"}`;
    }
    if (sum) sum.textContent = conn.summary || "";
    if (fixRow && fixCmd) {
      if (conn.status === "firewall_blocked" && conn.fix_command) {
        fixCmd.textContent = conn.fix_command;
        fixRow.classList.remove("hidden");
      } else {
        fixRow.classList.add("hidden");
      }
    }
  }

  async function regeneratePairingQr() {
    const ch = await api("/api/companion/pair/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    state._lastCompanionBaseUrl = ch.base_url || "";
    $("#companion-qr-box")?.classList.remove("hidden");
    if ($("#companion-qr-svg")) $("#companion-qr-svg").innerHTML = ch.qr_svg || "";
    if ($("#companion-pair-code")) $("#companion-pair-code").textContent = ch.code || "";
    if ($("#companion-pair-url")) $("#companion-pair-url").textContent = ch.pair_url || "";
    if ($("#companion-transport-note")) {
      const baseNote = ch.network_note || "";
      const isPlainHttp = /^http:\/\//i.test(String(ch.pair_url || ""));
      $("#companion-transport-note").textContent = isPlainHttp
        ? `${baseNote ? baseNote + " • " : ""}Warning: plaintext HTTP link (use only on a trusted private Wi-Fi/hotspot, or enable Tailscale Serve for HTTPS).`
        : baseNote;
    }
    if (ch.connectivity) renderCompanionConnectivity(ch.connectivity);
    return ch;
  }

  async function loadCompanionInfo(forceRefresh = false) {
    try {
      const info = await api(`/api/companion/info${forceRefresh ? "?refresh=1" : ""}`);
      const ts = info.tailscale || {};
      const hint = $("#companion-tailscale-hint");
      if (hint) {
        hint.textContent = info.network_note || "";
        hint.classList.toggle("hidden", !hint.textContent);
      }
      renderCompanionConnectivity(info.connectivity);

      // Tailscale Serve Status & Quick Setup
      const tsBox = $("#companion-tailscale-setup");
      if (tsBox) {
        tsBox.classList.remove("hidden");
        const tsBadge = $("#companion-ts-badge");
        const tsDesc = $("#companion-ts-desc");
        const tsCmd = $("#companion-ts-cmd");
        if (tsCmd) tsCmd.textContent = ts.serve_command || "tailscale serve --bg 5050";
        if (ts.online && ts.serve_active && info.tailscale_url) {
          if (tsBadge) { tsBadge.className = "badge-pill ok"; tsBadge.textContent = "Serve Active (Anywhere HTTPS)"; }
          if (tsDesc) tsDesc.textContent = `Permanent URL ready: ${info.tailscale_url} — works across Phone Hotspot, Home Wi-Fi, and away on 4G/5G.`;
        } else if (ts.online) {
          if (tsBadge) { tsBadge.className = "badge-pill warn"; tsBadge.textContent = "Online · Serve Inactive"; }
          if (tsDesc) tsDesc.textContent = `Tailscale is signed in (${ts.dns_name || "node"}). Run the command below once in terminal, then click Refresh & Switch QR.`;
        } else if (ts.installed) {
          if (tsBadge) { tsBadge.className = "badge-pill"; tsBadge.textContent = "Installed · Offline"; }
          if (tsDesc) tsDesc.textContent = "Sign in to Tailscale on laptop & phone, then run the command below for one permanent anywhere link.";
        } else {
          if (tsBadge) { tsBadge.className = "badge-pill"; tsBadge.textContent = "Not Installed (Optional)"; }
          if (tsDesc) tsDesc.textContent = "For away-from-laptop 4G/5G access without changing Wi-Fi IPs, install Tailscale and run:";
        }
      }

      // Dynamic IP refresh: if QR is visible and hotspot/Wi-Fi/Tailscale URL changed, refresh QR automatically
      const qrOpen = $("#companion-qr-box") && !$("#companion-qr-box").classList.contains("hidden");
      if (qrOpen && info.preferred_base_url && state._lastCompanionBaseUrl && info.preferred_base_url !== state._lastCompanionBaseUrl) {
        await regeneratePairingQr();
        toast(`Updated QR for current network (${info.preferred_base_url})`, "ok");
      }

      const listEl = $("#paired-devices-list");
      const devs = info.paired_devices || [];
      const revAllBtn = $("#btn-revoke-all-devices");
      if (revAllBtn) revAllBtn.classList.toggle("hidden", devs.length === 0);
      if (listEl) {
        listEl.innerHTML = devs.length
          ? devs.map((d) => {
              const seen = d.last_seen_at ? formatRelTime(d.last_seen_at) : "never";
              return (
                `<div class="data-row"><span><strong>${esc(d.device_name)}</strong> <small class="muted">(${esc(d.id)} · active ${esc(seen)})</small></span>` +
                `<button type="button" class="tiny-btn danger btn-revoke-dev" data-id="${esc(d.id)}">Revoke</button></div>`
              );
            }).join("")
          : `<div class="empty-hint">No active paired mobile devices.</div>`;
        listEl.querySelectorAll(".btn-revoke-dev").forEach((b) => {
          b.onclick = async () => {
            const devName = b.closest(".data-row")?.querySelector("strong")?.textContent || "this device";
            const ok = await confirmDialog("Revoke Paired Device?", `Disconnect "${devName}" immediately? It will need to pair again to reconnect.`);
            if (!ok) return;
            try {
              await api(`/api/companion/devices/${encodeURIComponent(b.dataset.id)}/revoke`, { method: "POST" });
              toast("Device revoked immediately", "ok");
              loadCompanionInfo();
            } catch (e) {
              toast(e.message || "Could not revoke device.", "err");
            }
          };
        });
      }
    } catch (_) {}
  }

  // ── Event Bindings ─────────────────────────────────────────────────────────
  function bindEvents() {
    $$(".nav-tab").forEach((b) => (b.onclick = () => switchView(b.dataset.view)));
    $$(".subnav-btn").forEach((b) => (b.onclick = () => switchSettingsSection(b.dataset.sec)));
    $("#btn-brand-home")?.addEventListener("click", () => switchView("command"));
    $("#btn-settings-back-home")?.addEventListener("click", () => switchView("command"));
    $("#btn-artifacts-back-home")?.addEventListener("click", () => switchView("command"));
    $("#btn-library-back-home")?.addEventListener("click", () => switchView("command"));
    $("#settings-search")?.addEventListener("input", (e) => applySettingsSearch(e.target.value));
    $$(".starter-card").forEach((b) => {
      b.onclick = () => {
        if (b.dataset.action === "open-vault") {
          switchView("memory");
          window.AriaAtelier?.switchLibraryTab?.("vault");
        } else if (b.dataset.prompt) {
          executeCommand(b.dataset.prompt);
        }
      };
    });

    $("#btn-toggle-nav").onclick = () => {
      if (state.view === "settings" && !isMobileViewport()) {
        $("#settings-layout")?.classList.toggle("settings-nav-collapsed");
        return;
      }
      const grid = $("#workspace-grid");
      if (!grid) return;
      const opening = grid.classList.contains("nav-collapsed");
      grid.classList.toggle("nav-collapsed");
      if (opening && isMobileViewport()) grid.classList.add("insp-collapsed");
      syncMobileDrawers();
    };
    $("#btn-toggle-inspector").onclick = () => {
      const grid = $("#workspace-grid");
      if (!grid) return;
      const opening = grid.classList.contains("insp-collapsed");
      grid.classList.toggle("insp-collapsed");
      if (opening && isMobileViewport()) grid.classList.add("nav-collapsed");
      state.inspectorPinned = !grid.classList.contains("insp-collapsed");
      syncMobileDrawers();
    };
    $("#mobile-drawer-backdrop")?.addEventListener("click", closeMobileDrawers);
    $("#btn-mobile-more")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = $("#mobile-more-menu");
      if (!menu) return;
      const open = menu.classList.toggle("hidden") === false;
      e.currentTarget.setAttribute("aria-expanded", String(open));
    });
    document.addEventListener("click", (e) => {
      const menu = $("#mobile-more-menu");
      if (menu && !menu.classList.contains("hidden") && !e.target.closest?.(".mobile-more-wrap")) {
        menu.classList.add("hidden");
        $("#btn-mobile-more")?.setAttribute("aria-expanded", "false");
      }
    });
    $$("[data-mobile-nav]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const view = btn.dataset.mobileNav;
        if (view) switchView(view);
      });
    });
    $("#btn-mobile-studio")?.addEventListener("click", () => { closeMobileDrawers(); window.AriaAtelier?.toggleStudio?.(); });
    $("#btn-mobile-focus")?.addEventListener("click", () => { closeMobileDrawers(); window.AriaAtelier?.toggleFocusMode?.(null, true); });
    $("#btn-mobile-undo")?.addEventListener("click", () => { closeMobileDrawers(); $("#btn-quick-undo")?.click(); });
    $("#btn-mobile-theme")?.addEventListener("click", () => { closeMobileDrawers(); $("#btn-theme")?.click(); });
    $("#btn-mobile-palette")?.addEventListener("click", () => { closeMobileDrawers(); $("#btn-palette")?.click(); });
    $("#btn-mobile-logout")?.addEventListener("click", () => { closeMobileDrawers(); $("#btn-companion-logout")?.click(); });
    $("#btn-quick-storage").onclick = () => { switchView("settings", "sec-storage"); };
    $("#btn-quick-models")?.addEventListener("click", () => { $("#hardware-popover")?.classList.add("hidden"); $("#pill-status")?.setAttribute("aria-expanded", "false"); switchView("settings", "sec-models"); });
    $("#popover-model-select")?.addEventListener("change", (e) => switchActiveModel(e.target.value));
    $("#btn-palette").onclick = openPalette;

    $("#btn-theme").onclick = () => {
      const next = state.theme === "obsidian" ? "ivory" : "obsidian";
      applyTheme(next);
      if (state.isRemoteSession) {
        try { localStorage.setItem("aria_local_theme", next); } catch (_) {}
      } else {
        saveSettingsPatch({ theme: next });
      }
    };

    let _convSearchTimer = null;
    $("#btn-new-session").onclick = createNewChat;
    $("#btn-clean-empty-convs")?.addEventListener("click", cleanEmptyConversations);
    $("#btn-settings-clean-empty")?.addEventListener("click", cleanEmptyConversations);
    $("#conv-search").addEventListener("input", () => {
      clearTimeout(_convSearchTimer);
      _convSearchTimer = setTimeout(loadConversations, 150);
    });

    $$(".prof-btn").forEach((b) => {
      b.onclick = async () => {
        const res = await saveSettingsPatch({ performance_profile: b.dataset.prof });
        if (res) toast(`Profile switched to ${b.dataset.prof}`);
      };
    });

    $("#btn-unload-vram").onclick = async () => {
      try {
        const r = await api("/api/models/unload", { method: "POST" });
        toast((r.unloaded || []).length ? `Unloaded: ${r.unloaded.join(", ")}` : "VRAM already clean.");
        refreshMiniTelemetry();
      } catch (e) { toast(e.message, "err"); }
    };

    // Composer & Shortcuts
    const cmdInput = $("#command-input");
    cmdInput.addEventListener("input", () => {
      cmdInput.style.height = "auto";
      cmdInput.style.height = Math.min(cmdInput.scrollHeight, 150) + "px";
    });
    cmdInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        executeCommand();
      } else if (e.key === "ArrowUp" && (!cmdInput.value || state.historyIndex >= 0) && state.promptHistory.length) {
        e.preventDefault();
        state.historyIndex = Math.min(state.historyIndex + 1, state.promptHistory.length - 1);
        cmdInput.value = state.promptHistory[state.historyIndex];
      } else if (e.key === "ArrowDown" && state.historyIndex >= 0) {
        e.preventDefault();
        state.historyIndex--;
        cmdInput.value = state.historyIndex >= 0 ? state.promptHistory[state.historyIndex] : "";
      }
    });

    const handleStop = async () => {
      if (!state.activeTask && state.isExecuting) {
        state.cancelPendingStart = true;
        toast("Stopping task as soon as it starts...");
        return;
      }
      try {
        await api("/api/cancel", { method: "POST" });
        toast("Stopping task...");
        loadConversations();
      } catch (e) { toast(e.message, "err"); }
    };
    const handlePause = async () => {
      try {
        await api("/api/pause", { method: "POST" });
        state.isPaused = true;
        if (state.activeTask) {
          state.activeTask.state = "PAUSED";
          state.activeTask.is_paused = true;
          state.activeTask.current_operation = "Paused by user";
        }
        setExecutionUI(true, "PAUSED", "paused");
        renderActiveTaskBanner();
        loadConversations();
      } catch (e) { toast(e.message, "err"); }
    };
    const handleResume = async () => {
      try {
        await api("/api/resume", { method: "POST" });
        state.isPaused = false;
        if (state.activeTask) {
          state.activeTask.state = "EXECUTING";
          state.activeTask.is_paused = false;
          state.activeTask.current_operation = "Resuming...";
        }
        setExecutionUI(true, "EXECUTING", "executing");
        renderActiveTaskBanner();
        loadConversations();
      } catch (e) { toast(e.message, "err"); }
    };
    const handleTakeover = async () => {
      try {
        await api("/api/takeover", { method: "POST" });
        state.isPaused = true;
        if (state.activeTask) {
          state.activeTask.state = "PAUSED";
          state.activeTask.is_paused = true;
          state.activeTask.current_operation = "Manual take-over active";
        }
        setExecutionUI(true, "TAKEOVER", "paused");
        renderActiveTaskBanner();
        loadConversations();
      } catch (e) { toast(e.message, "err"); }
    };

    $("#btn-send").onclick = () => executeCommand();
    $("#btn-stop").onclick = handleStop;
    $("#btn-topbar-stop")?.addEventListener("click", handleStop);
    $("#mobile-sticky-stop")?.addEventListener("click", handleStop);
    $("#btn-pause").onclick = handlePause;
    $("#btn-resume").onclick = handleResume;
    $("#btn-takeover").onclick = handleTakeover;

    // Persistent Active-Task Banner controls
    $("#btn-atb-pause").onclick = handlePause;
    $("#btn-atb-resume").onclick = handleResume;
    $("#btn-atb-stop").onclick = handleStop;
    $("#btn-atb-return").onclick = () => {
      if (state.activeTask?.conversation_id) {
        selectConversation(state.activeTask.conversation_id, true);
      } else {
        switchView("command");
      }
    };

    // Attachments
    $("#btn-attach").onclick = async () => {
      try {
        if (window.pywebview?.api?.pick_files) {
          const files = await window.pywebview.api.pick_files();
          if (files && files.length) {
            for (const f of files) {
              if (!state.attachments.some((a) => a.path === f.path)) state.attachments.push(f);
            }
            renderAttachments();
            return;
          }
        }
        $("#file-picker-input").click();
      } catch (e) { toast(e.message, "err"); }
    };
    $("#file-picker-input").onchange = (e) => {
      uploadBrowserFiles(e.target.files);
      e.target.value = "";
    };
    $("#btn-camera-drop")?.addEventListener("click", () => $("#file-camera-input")?.click());
    $("#btn-menu-camera")?.addEventListener("click", () => {
      $("#composer-tools-menu")?.classList.add("hidden");
      $("#file-camera-input")?.click();
    });
    $("#file-camera-input")?.addEventListener("change", (e) => {
      uploadBrowserFiles(e.target.files);
      e.target.value = "";
    });

    let dragDepth = 0;
    const hasDraggedFiles = (e) => Array.from(e.dataTransfer?.types || []).includes("Files");
    const hideDrop = () => {
      dragDepth = 0;
      $("#drop-overlay")?.classList.add("hidden");
    };
    document.addEventListener("dragenter", (e) => {
      if (state.view !== "command" || !hasDraggedFiles(e)) return;
      e.preventDefault();
      dragDepth += 1;
      $("#drop-overlay")?.classList.remove("hidden");
    });
    document.addEventListener("dragover", (e) => {
      if (state.view !== "command" || !hasDraggedFiles(e)) return;
      e.preventDefault();
    });
    document.addEventListener("dragleave", (e) => {
      if (dragDepth <= 0) return;
      dragDepth -= 1;
      if (dragDepth <= 0 || e.clientX <= 0 || e.clientY <= 0 || e.clientX >= window.innerWidth || e.clientY >= window.innerHeight) {
        hideDrop();
      }
    });
    document.addEventListener("drop", (e) => {
      const files = e.dataTransfer?.files;
      hideDrop();
      if (state.view === "command" && files?.length) {
        e.preventDefault();
        uploadBrowserFiles(files);
      }
    });
    window.addEventListener("dragend", hideDrop);
    window.addEventListener("blur", hideDrop);

    // Voice
    $("#btn-voice-mic").onclick = toggleVoiceRecording;
    $("#btn-voice-stop").onclick = toggleVoiceRecording;

    // Permission modal
    $("#btn-perm-approve").onclick = (ev) => withBusy(ev.currentTarget, async () => {
      if (!state.activePermId) return;
      try {
        await api("/api/permission_response", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: state.activePermId, approved: true }) });
      } catch (e) { toast(e.message, "err"); }
    });
    $("#btn-perm-peek")?.addEventListener("click", async () => {
      const wrap = $("#perm-peek-wrap");
      const img = $("#perm-peek-img");
      if (!wrap || !img) return;
      try {
        const res = await fetch(`/api/companion/screen_peek?t=${Date.now()}`, {
          headers: localStorage.getItem("aria_companion_token") ? { Authorization: `Bearer ${localStorage.getItem("aria_companion_token")}` } : {},
        });
        if (!res.ok) {
          const j = await res.json().catch(() => ({}));
          throw new Error(j.error || `HTTP ${res.status}`);
        }
        const blob = await res.blob();
        const objUrl = URL.createObjectURL(blob);
        img.onload = () => {
          setTimeout(() => URL.revokeObjectURL(objUrl), 250);
        };
        img.onerror = () => URL.revokeObjectURL(objUrl);
        img.src = objUrl;
        wrap.classList.remove("hidden");
      } catch (e) {
        toast(e.message || "Screen peek unavailable", "err");
      }
    });

    $("#btn-perm-deny").onclick = (ev) => withBusy(ev.currentTarget, async () => {
      if (!state.activePermId) return;
      try {
        await api("/api/permission_response", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: state.activePermId, approved: false }) });
      } catch (e) { toast(e.message, "err"); }
    });

    // Modals & Confirm & Input Dialog
    $("#btn-confirm-cancel").onclick = () => resolveConfirm(false);
    $("#btn-confirm-ok").onclick = () => resolveConfirm(true);
    $("#btn-input-dlg-close").onclick = () => closeInputDialog(null);
    $("#btn-input-dlg-cancel").onclick = () => closeInputDialog(null);
    $("#form-input-dlg").onsubmit = (e) => {
      e.preventDefault();
      closeInputDialog({ val1: $("#input-dlg-val1").value, val2: $("#input-dlg-val2").value });
    };

    $("#btn-close-preview").onclick = () => { $("#modal-preview").classList.add("hidden"); restoreModalFocus(); };
    $("#btn-preview-copy").onclick = () => copyTextSafe($("#preview-content").textContent, "Copied preview text.");
    $("#btn-preview-open").onclick = () => state.previewPath && openArtifactOnDisk(state.previewPath);

    $("#btn-add-workflow").onclick = () => { state._lastFocusEl = document.activeElement; $("#modal-workflow").classList.remove("hidden"); $("#wf-name")?.focus(); };
    $("#btn-close-wf").onclick = () => { $("#modal-workflow").classList.add("hidden"); restoreModalFocus(); };
    $("#btn-cancel-wf").onclick = () => { $("#modal-workflow").classList.add("hidden"); restoreModalFocus(); };
    [
      ["#modal-palette", () => { $("#modal-palette").classList.add("hidden"); restoreModalFocus(); }],
      ["#modal-preview", () => { $("#modal-preview").classList.add("hidden"); restoreModalFocus(); }],
      ["#modal-workflow", () => { $("#modal-workflow").classList.add("hidden"); restoreModalFocus(); }],
      ["#modal-project", () => { $("#modal-project").classList.add("hidden"); restoreModalFocus(); }],
      ["#modal-confirm", () => resolveConfirm(false)],
      ["#modal-input-dialog", () => closeInputDialog(null)],
    ].forEach(([sel, closeFn]) => {
      $(sel)?.addEventListener("click", (ev) => {
        if (ev.target === ev.currentTarget) closeFn();
      });
    });
    $("#form-workflow").onsubmit = (e) => {
      e.preventDefault();
      const btn = e.currentTarget.querySelector('button[type="submit"]');
      return withBusy(btn, async () => {
        try {
          await api("/api/workflows", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: $("#wf-name").value, description: $("#wf-desc").value, command_template: $("#wf-cmd").value }),
          });
          $("#form-workflow").reset();
          $("#modal-workflow").classList.add("hidden");
          $("#workflows-sec")?.classList.remove("collapsed");
          loadWorkflows();
          toast("Workflow saved.");
        } catch (err) { toast(err.message, "err"); }
      });
    };

    // Artifacts & Memory
    $("#artifact-search").addEventListener("input", renderArtifactsGrid);
    $("#btn-refresh-artifacts").onclick = loadArtifacts;
    $$(".filter-chip[data-art-filter]").forEach((c) => {
      c.onclick = () => {
        state.artifactFilter = c.dataset.artFilter || "all";
        renderArtifactsGrid();
      };
    });
    $("#btn-art-view-grid")?.addEventListener("click", () => {
      state.artifactViewMode = "grid";
      localStorage.setItem("aria_art_view", "grid");
      renderArtifactsGrid();
    });
    $("#btn-art-view-list")?.addEventListener("click", () => {
      state.artifactViewMode = "list";
      localStorage.setItem("aria_art_view", "list");
      renderArtifactsGrid();
    });
    document.addEventListener("click", () => {
      $$("#artifacts-grid .art-overflow-menu").forEach((m) => m.classList.add("hidden"));
      $$("#artifacts-grid .art-more-toggle").forEach((b) => b.setAttribute("aria-expanded", "false"));
    });
    $("#btn-prune-artifacts").onclick = async () => {
      try {
        const r = await api("/api/artifacts/prune", { method: "POST" });
        toast(`Removed ${r.removed || 0} missing artifact record(s).`);
        loadArtifacts();
        loadArtifactsCount();
      } catch (e) { toast(e.message, "err"); }
    };
    let _memSearchTimer = null;
    $("#memory-search").addEventListener("input", () => {
      clearTimeout(_memSearchTimer);
      _memSearchTimer = setTimeout(loadMemories, 150);
    });
    $("#form-add-memory").onsubmit = (e) => {
      e.preventDefault();
      const btn = e.currentTarget.querySelector('button[type="submit"]');
      return withBusy(btn, async () => {
        try {
          await api("/api/memory", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ category: $("#mem-category").value, key: $("#mem-key").value, content: $("#mem-content").value }),
          });
          $("#mem-key").value = ""; $("#mem-content").value = "";
          loadMemories();
          toast("Memory saved.");
        } catch (err) { toast(err.message, "err"); }
      });
    };
    $("#btn-export-memory").onclick = async () => {
      try {
        const b = await api("/api/memory/export");
        const blob = new Blob([JSON.stringify(b, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "aria_memory_export.json";
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 2000);
      } catch (e) { toast(e.message, "err"); }
    };
    $("#btn-clear-memory").onclick = (ev) => withBusy(ev.currentTarget, async () => {
      if (!(await confirmDialog("Clear All Memory", "Permanently remove all stored personal memory facts? (Your conversations will not be deleted.)"))) return;
      try {
        await api("/api/memory/clear", { method: "POST" });
        loadMemories();
        toast("Personal memory cleared.");
      } catch (e) { toast(e.message, "err"); }
    });

    // Settings Handlers
    $("#set-theme").onchange = (e) => {
      applyTheme(e.target.value);
      if (state.isRemoteSession) {
        try { localStorage.setItem("aria_local_theme", e.target.value); } catch (_) {}
      } else {
        saveSettingsPatch({ theme: e.target.value });
      }
    };
    $("#set-profile").onchange = (e) => saveSettingsPatch({ performance_profile: e.target.value });
    $("#set-auto-adapt").onchange = (e) => saveSettingsPatch({ auto_adapt_profile: e.target.checked });
    $("#set-idle-unload-seconds")?.addEventListener("change", (e) => saveSettingsPatch({ idle_unload_seconds: Number(e.target.value) }));
    $("#set-auto-gpu-yield")?.addEventListener("change", (e) => saveSettingsPatch({ auto_gpu_yield: e.target.checked }));
    $("#set-auto-start-deps")?.addEventListener("change", (e) => saveSettingsPatch({ auto_start_dependencies: e.target.checked }));
    $("#set-stop-owned-on-exit")?.addEventListener("change", (e) => saveSettingsPatch({ stop_owned_dependencies_on_exit: e.target.checked }));
    $("#set-manage-optional-services")?.addEventListener("change", (e) => saveSettingsPatch({ manage_optional_services: e.target.checked }));
    $("#set-auto-reclaim-idle")?.addEventListener("change", (e) => saveSettingsPatch({ auto_reclaim_idle_resources: e.target.checked }));
    $("#set-keep-ollama-running")?.addEventListener("change", (e) => {
      const keep = Boolean(e.target.checked);
      saveSettingsPatch({ keep_ollama_running: keep, stop_ollama_on_exit: !keep });
    });
    $("#set-sandbox").onchange = (e) => saveSettingsPatch({ sandbox_enabled: e.target.checked });
    $("#set-autonomy").onchange = (e) => saveSettingsPatch({ autonomy_level: e.target.value });
    $("#set-control-mode")?.addEventListener("change", (e) => saveSettingsPatch({ control_mode: e.target.value }));
    $("#set-in-app-hud")?.addEventListener("change", (e) => saveSettingsPatch({ in_app_control_hud: e.target.checked }));
    $("#set-desktop-hud")?.addEventListener("change", (e) => saveSettingsPatch({ desktop_hud_enabled: e.target.checked }));
    $("#btn-ctl-bar-takeover")?.addEventListener("click", handleTakeover);
    $("#btn-ctl-bar-stop")?.addEventListener("click", () => $("#btn-stop")?.click());
    $("#set-remote").onchange = (e) => saveSettingsPatch({ remote_access_enabled: e.target.checked }).then(() => loadCompanionInfo(true));
    $("#set-companion-same-network")?.addEventListener("change", (e) =>
      saveSettingsPatch({ companion_same_network: e.target.checked }).then(() => loadCompanionInfo(true))
    );
    $("#btn-refresh-companion")?.addEventListener("click", () => loadCompanionInfo(true).then(() => toast("Network & firewall check refreshed", "ok")));
    $("#set-screen-peek")?.addEventListener("change", (e) => {
      state.remoteScreenPeekEnabled = Boolean(e.target.checked);
      saveSettingsPatch({ remote_screen_peek_enabled: e.target.checked });
    });
    $("#set-global-hotkey")?.addEventListener("change", (e) => saveSettingsPatch({ global_hotkey_enabled: e.target.checked }));
    $("#set-mcp-enabled")?.addEventListener("change", (e) => saveSettingsPatch({ mcp_enabled: e.target.checked }).then(() => loadMcpServers()));
    $("#btn-mcp-sync")?.addEventListener("click", (ev) => withBusy(ev.currentTarget, async () => {
      try {
        const res = await api("/api/mcp/sync", { method: "POST" });
        toast(`Synced ${(res.registered_tools || []).length} MCP tool(s).`, "ok");
        loadMcpServers();
      } catch (e) { toast(e.message || "MCP sync failed.", "err"); }
    }, "Syncing…"));
    $("#form-add-mcp")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = ($("#mcp-name-input")?.value || "").trim();
      const command = ($("#mcp-cmd-input")?.value || "").trim();
      const rawArgs = ($("#mcp-args-input")?.value || "").trim();
      if (!name || !command) return;
      const args = rawArgs ? rawArgs.split(/\s+/).filter(Boolean) : [];
      try {
        await api("/api/mcp/servers", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name, command, args, enabled: true }),
        });
        $("#mcp-name-input").value = "";
        $("#mcp-cmd-input").value = "";
        $("#mcp-args-input").value = "";
        toast(`Added tool server "${name}".`, "ok");
        loadMcpServers();
      } catch (err) {
        toast(err.message || "Could not add tool server.", "err");
      }
    });
    $("#set-browser-cdp-enabled")?.addEventListener("change", (e) => saveSettingsPatch({ browser_cdp_enabled: e.target.checked }));
    $("#set-browser-cdp-url")?.addEventListener("change", (e) => saveSettingsPatch({ browser_cdp_url: e.target.value.trim() || "http://127.0.0.1:9222" }));
    $("#set-manage-everything-lifecycle")?.addEventListener("change", (e) => saveSettingsPatch({ manage_everything_lifecycle: e.target.checked }));
    $("#set-everything-enabled")?.addEventListener("change", (e) => saveSettingsPatch({ everything_enabled: e.target.checked }));
    $("#set-start-everything-with-aria")?.addEventListener("change", (e) => saveSettingsPatch({ start_everything_with_aria: e.target.checked }));
    $("#set-web-search-enabled")?.addEventListener("change", (e) => {
      syncWebSearchToggleUI(e.target.checked);
      saveSettingsPatch({ web_search_enabled: e.target.checked });
    });
    $("#set-web-search-images")?.addEventListener("change", (e) => {
      state.webSearchImages = Boolean(e.target.checked);
      saveSettingsPatch({ web_search_images: state.webSearchImages });
    });
    $("#btn-web-search")?.addEventListener("click", () => {
      const next = !state.webSearchEnabled;
      syncWebSearchToggleUI(next);
      saveSettingsPatch({ web_search_enabled: next });
      toast(next ? "Web search enabled — keyless search + relevant website images." : "Web search disabled — offline local mode.", "ok");
    });
    $("#btn-dry-run")?.addEventListener("click", (e) => {
      state.dryRunMode = !state.dryRunMode;
      e.currentTarget.setAttribute("aria-pressed", String(state.dryRunMode));
      e.currentTarget.classList.toggle("active", state.dryRunMode);
    });
    const ensureRemoteAccessConfirmed = async () => {
      const remoteBox = $("#set-remote");
      if (remoteBox && remoteBox.checked) return true;
      const ok = await confirmDialog(
        "Enable Remote Companion?",
        "Creating a pairing QR code enables Remote Companion and opens port 5050 on your active LAN/hotspot network so authenticated phones can connect. Continue?"
      );
      return ok;
    };
    $("#btn-pair-mobile")?.addEventListener("click", (ev) => withBusy(ev.currentTarget, async () => {
      if (!(await ensureRemoteAccessConfirmed())) return;
      try {
        const ch = await regeneratePairingQr();
        if ($("#set-remote")) $("#set-remote").checked = true;
        if (ch?.pair_url && /^http:\/\//i.test(ch.pair_url)) {
          toast("Pairing QR uses plaintext HTTP — use only on trusted private networks.", "warn");
        }
        loadCompanionInfo(true);
      } catch (e) { toast(e.message, "err"); }
    }, "Creating QR…"));
    $("#btn-copy-fw-fix")?.addEventListener("click", async () => {
      const cmd = ($("#companion-fw-cmd")?.textContent || "").trim();
      if (!cmd) return;
      await copyTextSafe(cmd, "Firewall command copied (run in Admin PowerShell)");
    });
    $("#btn-copy-tailscale-cmd")?.addEventListener("click", async () => {
      const cmd = ($("#companion-ts-cmd")?.textContent || "").trim();
      if (!cmd) return;
      await copyTextSafe(cmd, "Tailscale command copied");
    });
    $("#btn-refresh-tailscale")?.addEventListener("click", (ev) => withBusy(ev.currentTarget, async () => {
      if (!(await ensureRemoteAccessConfirmed())) return;
      try {
        await loadCompanionInfo(true);
        const ch = await regeneratePairingQr();
        if ($("#set-remote")) $("#set-remote").checked = true;
        if (ch?.pair_url && /^http:\/\//i.test(ch.pair_url)) {
          toast("Refreshed (warning: link uses plaintext HTTP on LAN).", "warn");
        } else {
          toast("Refreshed Tailscale status and pairing QR", "ok");
        }
      } catch (e) {
        toast(e.message || "Could not refresh Tailscale status.", "err");
      }
    }, "Refreshing…"));
    $("#btn-copy-pair-url")?.addEventListener("click", async () => {
      const txt = ($("#companion-pair-url")?.textContent || "").trim();
      if (!txt) return;
      await copyTextSafe(txt, "Pairing link copied");
    });
    $("#btn-revoke-all-devices")?.addEventListener("click", (ev) => withBusy(ev.currentTarget, async () => {
      if (!(await confirmDialog("Revoke All Paired Phones", "Disconnect every paired mobile device immediately? They will need to scan a fresh QR code to reconnect."))) return;
      try {
        const res = await api("/api/companion/devices/revoke_all", { method: "POST" });
        toast(`Revoked ${res.revoked_count || 0} paired device(s)`, "ok");
        loadCompanionInfo();
      } catch (e) { toast(e.message, "err"); }
    }));
    $("#btn-companion-logout")?.addEventListener("click", async () => {
      try {
        await api("/api/companion/logout", { method: "POST" });
      } catch (_) {}
      clearSessionOnLogout(true);
      toast("Logged out from this phone", "ok");
    });
    $("#form-pair-exchange")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const code = ($("#pair-code-input")?.value || "").trim();
      const deviceName = ($("#pair-device-name")?.value || "").trim();
      if (!code) return;
      const btn = e.currentTarget.querySelector('button[type="submit"]');
      return withBusy(btn, async () => {
        try {
          await api("/api/companion/pair/exchange", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code, device_name: deviceName }),
          });
          localStorage.removeItem("aria_companion_token");
          $("#pair-error-banner")?.classList.add("hidden");
          $("#modal-pair")?.classList.add("hidden");
          toast("Phone paired! Stay signed in until Log Out.", "ok");
          if (window.location.search) window.history.replaceState({}, "", "/");
          await bootstrapAppSession();
        } catch (err) { toast(err.message || "Pairing failed", "err"); }
      }, "Connecting…");
    });
    $("#btn-settings-export-mem")?.addEventListener("click", () => $("#btn-export-memory")?.click());
    $("#btn-export-workspace")?.addEventListener("click", (ev) => withBusy(ev.currentTarget, async () => {
      try {
        const bundle = await api("/api/workspace/export");
        const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `aria_workspace_backup_${new Date().toISOString().slice(0, 10)}.json`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 2000);
        toast("Full workspace backup exported (secrets excluded).", "ok");
      } catch (e) { toast(e.message || "Backup export failed.", "err"); }
    }, "Exporting…"));
    $("#set-tts").onchange = (e) => { saveSettingsPatch({ voice_tts_enabled: e.target.checked }); syncTtsPillUI(e.target.checked); };
    $("#tts-pill-status")?.addEventListener("click", () => {
      if (state.isRemoteSession) return;
      const next = !$("#set-tts")?.checked;
      syncTtsPillUI(next);
      saveSettingsPatch({ voice_tts_enabled: next });
      toast(next ? "Spoken replies (TTS) enabled." : "Spoken replies (TTS) muted.", "ok");
    });
    $("#set-voice-lang").onchange = (e) => saveSettingsPatch({ voice_language: e.target.value });
    $("#set-voice-rate").oninput = (e) => ($("#voice-rate-val").textContent = `${Number(e.target.value).toFixed(1)}x`);
    $("#set-voice-rate").onchange = (e) => saveSettingsPatch({ voice_rate: Number(e.target.value) });
    $("#set-mic-device").onchange = (e) => saveSettingsPatch({ voice_mic_device: e.target.value });
    $("#set-model").onchange = (e) => switchActiveModel(e.target.value);

    $("#btn-gen-token").onclick = async () => {
      const r = await saveSettingsPatch({ generate_remote_token: true });
      if (r?.generated_token) {
        $("#remote-token-status")?.classList.remove("hidden");
        const bn = $("#remote-token-banner");
        bn.innerHTML =
          `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">` +
          `<span>New access token (copy now, shown once): <code>${esc(r.generated_token)}</code></span>` +
          `<button type="button" class="tiny-btn accent" id="btn-copy-gen-token">Copy Token</button>` +
          `</div>`;
        bn.querySelector("#btn-copy-gen-token")?.addEventListener("click", () => {
          copyTextSafe(r.generated_token, "Access token copied.");
        });
        bn.classList.remove("hidden");
      }
    };
    $("#btn-test-model").onclick = async () => {
      const btn = $("#btn-test-model");
      const bn = $("#model-test-output");
      const modelVal = $("#set-model")?.value || "";
      if (!modelVal) {
        toast("Select a local model first.", "warn");
        return;
      }
      btn.disabled = true;
      bn.textContent = "Testing local model response…";
      bn.classList.remove("hidden");
      try {
        const res = await api("/api/test_connection", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: modelVal }) });
        bn.textContent = res.message;
      } catch (e) { bn.textContent = `Test failed: ${e.message}`; }
      finally { btn.disabled = !$("#set-model")?.value; }
    };
    $("#btn-settings-unload").onclick = () => $("#btn-unload-vram").click();
    $("#btn-pull-model").onclick = async () => {
      const btn = $("#btn-pull-model");
      const tag = $("#input-pull-model").value.trim();
      if (!tag) return;
      btn.disabled = true;
      btn.textContent = "Pulling...";
      toast(`Pulling ${tag} in Ollama...`);
      try {
        const res = await api("/api/models/pull", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: tag }) });
        toast(res.message);
        loadModelsSection();
      } catch (e) { toast(e.message, "err"); }
      finally { btn.disabled = false; btn.textContent = "Pull"; }
    };
    $("#btn-test-tts").onclick = () => api("/api/voice/speak", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: "ARIA local voice output is ready." }) }).catch((e) => toast(e.message, "err"));
    $("#btn-stop-tts").onclick = () => api("/api/voice/stop_speak", { method: "POST" }).catch((e) => toast(e.message, "err"));

    $("#btn-storage-dryrun").onclick = (ev) => withBusy(ev.currentTarget, async () => {
      try {
        const r = await api("/api/storage/cleanup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: true }) });
        const bn = $("#storage-cleanup-result");
        bn.textContent = `Preview: ${r.files_affected} safe reclaimable cache/temp file(s) (${r.reclaimed_mb} MB). Active uploads & databases untouched.`;
        bn.classList.remove("hidden");
      } catch (e) { toast(e.message, "err"); }
    }, "Scanning…");
    $("#btn-storage-clean").onclick = (ev) => withBusy(ev.currentTarget, async () => {
      if (!(await confirmDialog("Clean Safe Caches & Temporary Files", "Delete safe temporary files, expired screenshots, browser HTTP caches, and __pycache__? Saved documents, memory, and conversations are preserved."))) return;
      try {
        const r = await api("/api/storage/cleanup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: false }) });
        const bn = $("#storage-cleanup-result");
        bn.textContent = `Cleaned ${r.files_affected} safe file(s), freed ${r.reclaimed_mb} MB.`;
        bn.classList.remove("hidden");
        loadStorage();
      } catch (e) { toast(e.message, "err"); }
    }, "Cleaning…");
    $("#btn-refresh-diag").onclick = loadDiagnostics;
    $("#btn-reclaim-idle")?.addEventListener("click", (ev) => withBusy(ev.currentTarget, async () => {
      try {
        const res = await api("/api/system/reclaim", { method: "POST" });
        toast(`Reclaimed background tools & GPU memory (${res.elapsed_ms ?? 0}ms, stopped ${res.processes_terminated ?? 0} process(es))`, "ok");
        await Promise.all([loadDiagnostics(), refreshStatus()]);
      } catch (e) { toast(`Reclaim failed: ${e.message}`, "err"); }
    }, "Stopping…"));
    $("#btn-copy-logs")?.addEventListener("click", () => {
      const txt = $("#live-logs-box")?.textContent || "";
      copyTextSafe(txt, "Logs copied.");
    });
    $("#btn-clear-logs")?.addEventListener("click", () => {
      const pre = $("#live-logs-box");
      if (pre) pre.textContent = "Display cleared. Waiting for new live system logs…\n";
    });
    $("#btn-refresh-audit").onclick = loadAudit;
    $("#btn-refresh-tasks").onclick = loadConversations;

    // Onboarding
    $("#btn-launch-onboarding").onclick = () => maybeShowOnboarding(true);
    const closeOnboard = async (markComplete) => {
      $("#modal-onboarding").classList.add("hidden");
      if (markComplete) {
        try { sessionStorage.removeItem("aria_ob_dismissed"); } catch (_) {}
        try { await api("/api/onboarding/complete", { method: "POST" }); } catch (_) {}
      } else {
        try { sessionStorage.setItem("aria_ob_dismissed", "1"); } catch (_) {}
      }
      restoreModalFocus();
    };
    $("#btn-onboard-skip").onclick = () => closeOnboard(false);
    $("#btn-onboard-later").onclick = () => closeOnboard(false);
    $("#btn-onboard-finish").onclick = () => closeOnboard(true);

    // Palette Search & Keyboard Nav + Global Keyboard Shortcuts
    const palInp = $("#palette-input");
    const syncPaletteSelection = () => {
      const items = $$("#palette-results .palette-item");
      items.forEach((el, idx) => {
        const sel = idx === state.paletteIdx;
        el.classList.toggle("selected", sel);
        if (sel) el.scrollIntoView({ block: "nearest" });
      });
    };
    palInp.addEventListener("input", (e) => {
      state.paletteIdx = 0;
      renderPaletteItems(e.target.value);
    });
    palInp.addEventListener("keydown", (e) => {
      if (!state.paletteActions.length) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        state.paletteIdx = (state.paletteIdx + 1) % state.paletteActions.length;
        syncPaletteSelection();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        state.paletteIdx = (state.paletteIdx - 1 + state.paletteActions.length) % state.paletteActions.length;
        syncPaletteSelection();
      } else if (e.key === "Enter") {
        e.preventDefault();
        const act = state.paletteActions[state.paletteIdx];
        $("#modal-palette").classList.add("hidden");
        restoreModalFocus();
        if (act) act.run();
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Tab") {
        const openModals = $$(".modal-backdrop:not(.hidden)");
        const topModal = openModals[openModals.length - 1];
        if (topModal) {
          const focusables = Array.from(
            topModal.querySelectorAll('button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])')
          ).filter((el) => el.offsetParent !== null);
          if (focusables.length) {
            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            if (e.shiftKey && (document.activeElement === first || !topModal.contains(document.activeElement))) {
              e.preventDefault();
              last.focus();
            } else if (!e.shiftKey && (document.activeElement === last || !topModal.contains(document.activeElement))) {
              e.preventDefault();
              first.focus();
            }
          }
        }
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openPalette();
      } else if (e.ctrlKey && e.shiftKey && e.code === "Space") {
        e.preventDefault();
        toggleVoiceRecording();
      } else if (e.altKey && e.key === "1") { e.preventDefault(); switchView("command"); }
      else if (e.altKey && e.key === "2") { e.preventDefault(); switchView("artifacts"); }
      else if (e.altKey && e.key === "3") { e.preventDefault(); switchView("memory"); }
      else if (e.altKey && e.key === "4") { e.preventDefault(); switchView("settings"); }
      else if (e.altKey && e.key.toLowerCase() === "n") { e.preventDefault(); $("#btn-toggle-nav").click(); }
      else if (e.altKey && e.key.toLowerCase() === "i") { e.preventDefault(); $("#btn-toggle-inspector").click(); }
      else if (e.key === "Escape") {
        const lb = document.querySelector(".img-lightbox-overlay, .chart-expand-overlay");
        if (lb) {
          const closeBtn = lb.querySelector(".img-lb-close, .chart-expand-close");
          if (closeBtn) closeBtn.click();
          else lb.remove();
          return;
        }
        if (!$("#modal-palette").classList.contains("hidden")) {
          $("#modal-palette").classList.add("hidden");
          restoreModalFocus();
        } else if ($("#mobile-more-menu") && !$("#mobile-more-menu").classList.contains("hidden")) {
          $("#mobile-more-menu").classList.add("hidden");
          $("#btn-mobile-more")?.setAttribute("aria-expanded", "false");
        } else if (!$("#modal-input-dialog").classList.contains("hidden")) closeInputDialog(null);
        else if (!$("#modal-confirm").classList.contains("hidden")) resolveConfirm(false);
        else if (!$("#modal-preview").classList.contains("hidden")) { $("#modal-preview").classList.add("hidden"); restoreModalFocus(); }
        else if (!$("#modal-workflow").classList.contains("hidden")) { $("#modal-workflow").classList.add("hidden"); restoreModalFocus(); }
        else if (!$("#modal-onboarding").classList.contains("hidden")) closeOnboard(false);
        else if (window.AriaAtelier?.handleEscapeOverlay?.()) return;
        else if (isMobileViewport() && (!$("#workspace-grid")?.classList.contains("nav-collapsed") || !$("#workspace-grid")?.classList.contains("insp-collapsed"))) {
          closeMobileDrawers();
        } else if (state.activePermId) $("#btn-perm-deny").click();
        else if (state.isExecuting && e.shiftKey) $("#btn-stop").click();
        else if (state.isExecuting) {
          confirmDialog("Stop Running Task?", "Stop the active ARIA task right now? (Tip: Shift+Esc stops immediately.)").then((ok) => {
            if (ok) $("#btn-stop").click();
          });
        } else if (state.view !== "command") {
          switchView("command");
        }
      }
    });
  }

  function startCompanionEvents() {
    if (state._companionEs) return;
    try {
      const compEs = new EventSource("/api/companion/events");
      state._companionEs = compEs;
      compEs.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data || "{}");
          if (msg.type === "permission_request" && msg.id) {
            if (state.activePermId === msg.id || (!state.isRemoteSession && state.activeEventSource && state._seenPermIds?.has?.(msg.id))) {
              return;
            }
            state._seenPermIds?.add?.(msg.id);
            state.activePermId = msg.id;
            if ($("#perm-risk-badge")) $("#perm-risk-badge").textContent = `${String(msg.risk_level || "high").toUpperCase()} RISK`;
            if ($("#perm-title")) $("#perm-title").textContent = msg.title || "Approval Required";
            $("#perm-message").textContent = msg.message || "";
            $("#perm-peek-wrap")?.classList.add("hidden");
            $("#btn-perm-peek")?.classList.toggle("hidden", !canShowScreenPeek());
            $("#modal-permission")?.classList.remove("hidden");
            setExecutionUI(true, "AWAITING_APPROVAL", "awaiting_approval");
          } else if (msg.type === "permission_resolved") {
            $("#modal-permission")?.classList.add("hidden");
            state.activePermId = null;
            if (state.isExecuting) setExecutionUI(true, "EXECUTING", "executing");
          } else if (msg.type === "emergency_stop") {
            $("#modal-permission")?.classList.add("hidden");
            state.activePermId = null;
            state.isExecuting = false;
            state.isPaused = false;
            state.activeTask = null;
            setExecutionUI(false, "CANCELLED", "cancelled");
            renderActiveTaskBanner();
            toast("Emergency stop triggered.", "warn");
          } else if (msg.type === "quick_command_trigger") {
            $("#command-input")?.focus();
            openPalette();
          } else if (msg.type === "task_completed" && msg.title) {
            toast(`Completed: ${msg.title}`, "ok");
          }
        } catch (_) {}
      };
    } catch (_) {}
  }

  async function bootstrapAppSession() {
    const urlParams = new URLSearchParams(window.location.search);
    if (urlParams.get("paired") === "1") {
      localStorage.removeItem("aria_companion_token");
      window.history.replaceState({}, "", "/");
      toast("Phone paired! Stay signed in until Log Out.", "ok");
    }
    const pairErr = urlParams.get("pair_error");
    if (pairErr) {
      const errBanner = $("#pair-error-banner");
      if (errBanner) {
        errBanner.textContent = pairErr === "disabled"
          ? "Remote Companion Mode is disabled on the laptop. Enable it in Desktop Settings."
          : "That QR pairing code expired or was already used. Generate a new QR code on your laptop.";
        errBanner.classList.remove("hidden");
      }
      window.history.replaceState({}, "", "/");
    }

    const pCode = urlParams.get("pair_code") || urlParams.get("code");
    if (pCode) {
      try {
        await api("/api/companion/pair/exchange", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: pCode, device_name: "" }),
        });
        localStorage.removeItem("aria_companion_token");
        $("#modal-pair")?.classList.add("hidden");
        window.history.replaceState({}, "", "/");
        toast("Phone paired automatically!", "ok");
      } catch (err) {
        if ($("#pair-code-input")) $("#pair-code-input").value = pCode;
        const errBanner = $("#pair-error-banner");
        if (errBanner && err?.message) {
          errBanner.textContent = err.message;
          errBanner.classList.remove("hidden");
        }
        $("#modal-pair")?.classList.remove("hidden");
        return false;
      }
    }

    let sess = { authenticated: true, is_loopback: true };
    try {
      sess = await api("/api/companion/session");
    } catch (_) {}

    state.isRemoteSession = Boolean(sess && sess.is_companion);
    if (sess && sess.is_companion) {
      try {
        const lt = localStorage.getItem("aria_local_theme");
        if (lt) applyTheme(lt);
      } catch (_) {}
      $("#btn-companion-logout")?.classList.toggle("hidden", !sess.authenticated);
      $("#btn-mobile-logout")?.classList.toggle("hidden", !sess.authenticated);
      applyRemoteCompanionControls();
      if (!sess.authenticated) {
        $("#modal-pair")?.classList.remove("hidden");
        return false;
      }
      $("#modal-pair")?.classList.add("hidden");
    } else {
      $("#btn-companion-logout")?.classList.add("hidden");
      $("#btn-mobile-logout")?.classList.add("hidden");
      applyRemoteCompanionControls();
    }

    const [st] = await Promise.all([refreshStatus(), loadConversations()]);
    loadWorkflows();
    loadArtifactsCount();
    refreshMiniTelemetry();

    if (!state.userNavigated) {
      let targetConv = st?.active_conversation_id || state.activeConversationId || "";
      if (targetConv && !state.conversations.some((c) => c.id === targetConv)) {
        targetConv = "";
      }
      if (!targetConv && state.conversations.length) {
        targetConv = state.conversations[0].id;
      }
      if (targetConv && !state.userNavigated) {
        await selectConversation(targetConv, false);
      }
    }
    await syncActiveStateAndUI();
    maybeShowOnboarding(false);
    startCompanionEvents();
    return true;
  }

  // ── Bootstrap ──────────────────────────────────────────────────────────────
  async function init() {
    if (!state._eventsBound) {
      state._eventsBound = true;
      if (isMobileViewport()) {
        $("#workspace-grid")?.classList.add("nav-collapsed", "insp-collapsed");
        syncMobileDrawers();
      } else if (isTabletViewport()) {
        $("#workspace-grid")?.classList.add("insp-collapsed");
      }
      if (state.isRemoteSession) {
        try {
          const lt = localStorage.getItem("aria_local_theme");
          if (lt) applyTheme(lt);
        } catch (_) {}
      }
      let wasMobile = isMobileViewport();
      window.addEventListener("resize", () => {
        const nowMobile = isMobileViewport();
        if (nowMobile && !wasMobile) {
          $("#workspace-grid")?.classList.add("nav-collapsed", "insp-collapsed");
          state.inspectorPinned = false;
        } else if (isTabletViewport() && !nowMobile && !state.inspectorPinned) {
          $("#workspace-grid")?.classList.add("insp-collapsed");
        }
        wasMobile = nowMobile;
        syncMobileDrawers();
      });
      bindEvents();
      window.AriaAtelier?.init?.({
        state,
        api,
        toast,
        confirmDialog,
        promptInputDialog,
        openPalette,
        switchView,
        switchSettingsSection,
        loadConversations,
        selectConversation,
        createNewChat,
        resetInspector,
        renderAttachments,
        executeCommand,
        runCodeSnippet: runCodeSnippetInAria,
        loadMemories,
        saveSettingsPatch,
        formatRelTime,
        ACTIVE_STATES,
      });
      if ("serviceWorker" in navigator) {
        navigator.serviceWorker.register("/sw.js").catch(() => {});
      }
      state.statusTimer = setInterval(() => {
        if (!document.hidden && $("#modal-pair")?.classList.contains("hidden")) refreshStatus();
      }, 8000);
      state.diagTimer = setInterval(() => {
        if (!document.hidden && $("#modal-pair")?.classList.contains("hidden")) {
          refreshMiniTelemetry();
          if (state.view === "settings" && state.settingsSec === "sec-diagnostics") loadDiagnostics();
          if (state.view === "settings" && state.settingsSec === "sec-privacy" && !$("#companion-qr-box")?.classList.contains("hidden")) {
            loadCompanionInfo(false);
          }
        }
      }, 8000);
    }
    await bootstrapAppSession();
  }

  document.addEventListener("DOMContentLoaded", init);
})();

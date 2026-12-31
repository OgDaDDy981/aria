/* ARIA Atelier — Productive Workspace, Studio, Library, Motion & Convenience Modules (v8.0) */
"use strict";

(() => {
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  const MODE_PLACEHOLDERS = {
    auto: "Ask ARIA anything…",
    quick: "Ask for a concise answer…",
    explain: "Ask for a visual walkthrough…",
    create: "Describe a doc, chart, or code…",
    operate: "Describe an action (approved first)…",
  };

  function moveSlider(groupSel, activeSel, sliderSel) {
    const group = $(groupSel);
    const slider = group?.querySelector(sliderSel);
    const active = group?.querySelector(activeSel);
    if (!group || !slider || !active || active.offsetWidth === 0) return;
    slider.style.width = `${Math.round(active.offsetWidth)}px`;
    slider.style.transform = `translateX(${Math.round(active.offsetLeft)}px)`;
    slider.style.opacity = "1";
    group.classList.add("slider-ready");
  }

  function syncSliders() {
    requestAnimationFrame(() => {
      moveSlider(".main-nav", ".nav-tab.active", ".nav-slider");
      moveSlider(".lib-subtabs", ".lib-tab.active", ".lib-slider");
      moveSlider(".mode-pills", ".mode-pill.active", ".mode-slider");
    });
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
      if (okMsg) ctx?.toast?.(okMsg, "ok");
    } else {
      ctx?.toast?.("Clipboard unavailable — select text and copy manually.", "warn");
    }
    return ok;
  }

  function promptWorkspacePicker(projs, currentProjId = "") {
    return new Promise((resolve) => {
      document.querySelector(".workspace-picker-backdrop")?.remove();
      const ov = document.createElement("div");
      ov.className = "modal-backdrop workspace-picker-backdrop";
      ov.style.zIndex = "115";
      ov.setAttribute("role", "dialog");
      ov.setAttribute("aria-modal", "true");
      ov.setAttribute("aria-label", "Assign to Workspace");
      ov.innerHTML =
        `<div class="modal-card">` +
        `<div class="modal-head"><h3>Assign to Workspace</h3><button type="button" class="tiny-btn wp-close" aria-label="Close">✕</button></div>` +
        `<label class="stack-form" style="gap:6px"><span>Choose workspace</span>` +
        `<select class="input-field wp-select">` +
        `<option value="">None (All Workspaces)</option>` +
        projs.map((p) => `<option value="${esc(p.id)}"${p.id === currentProjId ? " selected" : ""}>${esc(p.name)}</option>`).join("") +
        `</select></label>` +
        `<div class="modal-actions"><button type="button" class="btn-ghost wp-cancel">Cancel</button><button type="button" class="btn-primary wp-save">Assign</button></div>` +
        `</div>`;
      const done = (val) => {
        document.removeEventListener("keydown", onKey);
        ov.remove();
        resolve(val);
      };
      const onKey = (e) => {
        if (e.key === "Escape") { e.preventDefault(); done(null); }
      };
      document.addEventListener("keydown", onKey);
      ov.querySelector(".wp-close").onclick = () => done(null);
      ov.querySelector(".wp-cancel").onclick = () => done(null);
      ov.querySelector(".wp-save").onclick = () => done(ov.querySelector(".wp-select").value);
      ov.onclick = (e) => { if (e.target === ov) done(null); };
      document.body.appendChild(ov);
      ov.querySelector(".wp-select")?.focus();
    });
  }

  let ctx = null;
  let draftSaveTimer = null;
  let activeMenuEl = null;
  let studioDirty = false;
  let studioState = {
    open: false,
    mode: "empty", // empty | text | preview | visual | markdown
    title: "",
    path: "",
    artifactId: "",
    component: null,
    code: "",
    lang: "",
    onApply: null,
    slideNumber: null,
    sectionTitle: "",
  };
  let vaultSearchTimer = null;
  let bookmarkSearchTimer = null;

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  function closeFloatingMenus() {
    if (activeMenuEl) {
      activeMenuEl.remove();
      activeMenuEl = null;
    }
    $$(".rail-item.menu-open").forEach((r) => r.classList.remove("menu-open"));
    const tools = $("#composer-tools-menu");
    if (tools && !tools.classList.contains("hidden")) {
      tools.classList.add("hidden");
      $("#btn-composer-plus")?.setAttribute("aria-expanded", "false");
    }
    const mobMore = $("#mobile-more-menu");
    if (mobMore && !mobMore.classList.contains("hidden")) {
      mobMore.classList.add("hidden");
      $("#btn-mobile-more")?.setAttribute("aria-expanded", "false");
    }
  }

  // ── Motion & Focus Mode ────────────────────────────────────────────────────
  function applyMotionMode(mode) {
    const clean = ["full", "subtle", "reduced"].includes(mode) ? mode : "full";
    if (ctx) ctx.state.motionMode = clean;
    document.documentElement.dataset.motion = clean;
    localStorage.setItem("aria_motion_mode", clean);
    const sel = $("#set-motion");
    if (sel) sel.value = clean;
  }

  function toggleFocusMode(forceVal = null, persist = false) {
    const next = forceVal === null ? !document.body.classList.contains("focus-mode") : Boolean(forceVal);
    document.body.classList.toggle("focus-mode", next);
    if (ctx) ctx.state.focusMode = next;
    try { localStorage.setItem("aria_focus_mode", next ? "1" : "0"); } catch (_) {}
    const btn = $("#btn-focus-mode");
    if (btn) {
      btn.classList.toggle("active-toggle", next);
      btn.setAttribute("aria-pressed", String(next));
    }
    if (persist && ctx?.saveSettingsPatch) {
      ctx.saveSettingsPatch({ focus_mode: next });
    }
    return next;
  }

  function toggleHardwarePopover(forceOpen = null) {
    const pop = $("#hardware-popover");
    const pill = $("#pill-status");
    if (!pop || !pill) return;
    const open = forceOpen === null ? pop.classList.contains("hidden") : Boolean(forceOpen);
    pop.classList.toggle("hidden", !open);
    pill.setAttribute("aria-expanded", String(open));
  }

  // ── Response Mode & Project Context ────────────────────────────────────────
  function setResponseMode(mode) {
    const clean = MODE_PLACEHOLDERS[mode] ? mode : "auto";
    if (ctx) ctx.state.responseMode = clean;
    $$(".mode-pill").forEach((b) => b.classList.toggle("active", b.dataset.mode === clean));
    const inp = $("#command-input");
    if (inp) inp.placeholder = MODE_PLACEHOLDERS[clean];
    moveSlider(".mode-pills", ".mode-pill.active", ".mode-slider");
  }

  function syncProjectContextBtn() {
    const btn = $("#btn-attach-project-ctx");
    if (!btn || !ctx) return;
    const hasProj = Boolean(ctx.state.activeProjectId);
    btn.classList.toggle("hidden", !hasProj);
    btn.setAttribute("aria-pressed", String(Boolean(ctx.state.includeProjectContext)));
  }

  async function loadProjects() {
    if (!ctx) return;
    try {
      const res = await ctx.api("/api/projects");
      ctx.state.projects = res.projects || [];
      if (res.active_project_id !== undefined && !ctx.state._projectInitialized) {
        ctx.state.activeProjectId = res.active_project_id || "";
        ctx.state._projectInitialized = true;
      }
      const opts = [
        `<option value="">All Workspaces</option>`,
        ...ctx.state.projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`),
      ].join("");
      ["#topbar-project-select", "#project-filter-select"].forEach((id) => {
        const el = $(id);
        if (el) {
          el.innerHTML = opts;
          el.value = ctx.state.activeProjectId || "";
        }
      });
      syncProjectContextBtn();
      renderProjectsModalList();
      refreshWelcome();
    } catch (_) {}
  }

  async function setActiveProject(projectId) {
    if (!ctx) return;
    const pid = String(projectId || "");
    ctx.state.activeProjectId = pid;
    if (!pid) ctx.state.includeProjectContext = false;
    else ctx.state.includeProjectContext = true;
    try {
      await ctx.api("/api/projects/active", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_id: pid }),
      });
    } catch (_) {}
    ["#topbar-project-select", "#project-filter-select"].forEach((id) => {
      const el = $(id);
      if (el) el.value = pid;
    });
    syncProjectContextBtn();
    renderProjectsModalList();
    refreshWelcome();
    ctx.loadConversations();
  }

  function renderProjectsModalList() {
    const box = $("#projects-modal-list");
    if (!box || !ctx) return;
    const projs = ctx.state.projects || [];
    if (!projs.length) {
      box.innerHTML = `<div class="empty-hint">No workspaces yet. Create one to group chats, notes, and local folders.</div>`;
      return;
    }
    box.innerHTML = projs
      .map((p) => {
        const active = p.id === ctx.state.activeProjectId;
        return `
          <div class="proj-item-card ${active ? "active" : ""}">
            <div class="lib-card-head">
              <strong>${esc(p.name)}</strong>
              <span class="rail-item-meta">${active ? "Active" : ""}</span>
            </div>
            ${p.description ? `<small class="muted">${esc(p.description)}</small>` : ""}
            ${p.folder_path ? `<small class="attach-meta-sub">${esc(p.folder_path)}</small>` : ""}
            <div class="lib-card-actions">
              <button type="button" class="tiny-btn accent act-proj-use" data-id="${esc(p.id)}">${active ? "Active" : "Switch"}</button>
              <button type="button" class="tiny-btn act-proj-edit" data-id="${esc(p.id)}">Edit</button>
              <button type="button" class="tiny-btn danger act-proj-del" data-id="${esc(p.id)}">Delete</button>
            </div>
          </div>
        `;
      })
      .join("");
    box.querySelectorAll(".act-proj-use").forEach((b) => {
      b.onclick = async () => {
        await setActiveProject(b.dataset.id);
        $("#modal-project").classList.add("hidden");
      };
    });
    box.querySelectorAll(".act-proj-edit").forEach((b) => {
      b.onclick = async () => {
        const proj = projs.find((x) => x.id === b.dataset.id);
        if (!proj) return;
        const dlg = await ctx.promptInputDialog({
          title: "Edit Project Workspace",
          label1: "Workspace Name",
          val1: proj.name || "",
          label2: "Short Goal / Description",
          val2: proj.description || "",
        });
        if (!dlg || !dlg.val1.trim()) return;
        try {
          await ctx.api(`/api/projects/${encodeURIComponent(proj.id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: dlg.val1.trim(), description: (dlg.val2 || "").trim() }),
          });
          await loadProjects();
          ctx.loadConversations();
          ctx.toast(`Updated "${dlg.val1.trim()}".`, "ok");
        } catch (e) {
          ctx.toast(e.message || "Could not update workspace.", "err");
        }
      };
    });
    box.querySelectorAll(".act-proj-del").forEach((b) => {
      b.onclick = async () => {
        const ok = await ctx.confirmDialog("Delete Project Workspace?", "Conversations remain intact but unlinked from this workspace.");
        if (!ok) return;
        try {
          await ctx.api(`/api/projects/${encodeURIComponent(b.dataset.id)}`, { method: "DELETE" });
          if (ctx.state.activeProjectId === b.dataset.id) ctx.state.activeProjectId = "";
          await loadProjects();
          ctx.loadConversations();
          ctx.toast("Workspace deleted.", "ok");
        } catch (e) {
          ctx.toast(e.message || "Could not delete workspace.", "err");
        }
      };
    });
  }

  function openProjectModal() {
    if (ctx?.state) ctx.state._lastFocusEl = document.activeElement;
    renderProjectsModalList();
    $("#modal-project")?.classList.remove("hidden");
    $("#proj-name-input")?.focus();
  }

  // ── Persistent Drafts (Versioned + Stale-Write Safe) ─────────────────────
  const draftTimers = new Map();
  const draftVersions = new Map();
  let lastRestoredConvId = "__init__";

  function _draftMap() {
    try {
      const raw = JSON.parse(localStorage.getItem("aria_drafts_v1") || "{}");
      return raw && typeof raw === "object" ? raw : {};
    } catch (_) {
      return {};
    }
  }

  function _readLocalDraftEntry(convId) {
    const key = convId || "__new__";
    const entry = _draftMap()[key];
    if (entry === undefined) return null;
    if (typeof entry === "string") {
      return { text: entry, deleted: !entry.trim(), ts: 0, version: 0 };
    }
    if (entry && typeof entry === "object") {
      return {
        text: String(entry.text || ""),
        deleted: Boolean(entry.deleted),
        ts: Number(entry.ts || 0),
        version: Number(entry.version || 0),
      };
    }
    return null;
  }

  function _nextDraftVersion(key) {
    const nextV = (draftVersions.get(key) || 0) + 1;
    draftVersions.set(key, nextV);
    return nextV;
  }

  function _cancelPendingDraftTimer(key) {
    const t = draftTimers.get(key);
    if (t) {
      clearTimeout(t);
      draftTimers.delete(key);
    }
    if (draftSaveTimer) {
      clearTimeout(draftSaveTimer);
      draftSaveTimer = null;
    }
  }

  function saveLocalDraft(convId, text, deleted = false) {
    const key = convId || "__new__";
    const map = _draftMap();
    const version = draftVersions.get(key) || 0;
    if (!deleted && text && text.trim()) {
      map[key] = { text, deleted: false, ts: Date.now(), version };
    } else if (deleted) {
      map[key] = { text: "", deleted: true, ts: Date.now(), version };
    } else {
      delete map[key];
    }
    try {
      localStorage.setItem("aria_drafts_v1", JSON.stringify(map));
    } catch (_) {}
  }

  function onComposerInput() {
    if (!ctx) return;
    const inp = $("#command-input");
    if (!inp) return;
    const cid = ctx.state.activeConversationId || "";
    const key = cid || "__new__";
    const txt = inp.value;
    const v = _nextDraftVersion(key);
    const isDel = !txt.trim();
    saveLocalDraft(cid, txt, isDel);
    const stEl = $("#composer-draft-status");
    if (stEl) stEl.textContent = txt.trim() ? "Draft saved" : "";
    _cancelPendingDraftTimer(key);
    if (cid) {
      const timer = setTimeout(() => {
        draftTimers.delete(key);
        if ((draftVersions.get(key) || 0) !== v) return;
        const latestLocal = _readLocalDraftEntry(cid);
        if (latestLocal && latestLocal.deleted && txt.trim()) return;
        ctx.api(`/api/conversations/${encodeURIComponent(cid)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ draft_text: txt }),
        }).catch(() => {});
      }, 550);
      draftTimers.set(key, timer);
      draftSaveTimer = timer;
    }
  }

  function restoreDraftForConv(conv) {
    const inp = $("#command-input");
    if (!inp) return;
    const cid = conv?.id || (ctx?.state?.activeConversationId || "");
    const key = cid || "__new__";
    const switchedConv = lastRestoredConvId !== key;
    if (!switchedConv && document.activeElement === inp && inp.value.trim()) return;
    lastRestoredConvId = key;

    const localEntry = _readLocalDraftEntry(cid);
    const dbVal = String(conv?.draft_text || "");
    let best = "";
    if (localEntry !== null) {
      best = localEntry.deleted ? "" : localEntry.text;
    } else {
      best = dbVal;
    }
    inp.value = best;
    inp.style.height = "auto";
    if (best) inp.style.height = Math.min(inp.scrollHeight, 150) + "px";
    const stEl = $("#composer-draft-status");
    if (stEl) stEl.textContent = best.trim() ? "Draft restored" : "";
  }

  function clearDraftForConv(convId) {
    const cid = convId || "";
    const key = cid || "__new__";
    _cancelPendingDraftTimer(key);
    _nextDraftVersion(key);
    saveLocalDraft(cid, "", true);
    if (key !== "__new__") {
      _cancelPendingDraftTimer("__new__");
      _nextDraftVersion("__new__");
      saveLocalDraft("", "", true);
    }
    const stEl = $("#composer-draft-status");
    if (stEl) stEl.textContent = "";
    if (cid && ctx) {
      ctx.api(`/api/conversations/${encodeURIComponent(cid)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ draft_text: "" }),
      }).catch(() => {});
    }
  }

  // ── Cited Vault Pills & Clipboard Helper ───────────────────────────────────
  function renderCitedVaultChips() {
    if (!ctx) return;
    const tray = $("#attachments-tray");
    if (!tray) return;
    const cited = ctx.state.citedVaultDocs || [];
    tray.querySelectorAll(".vault-cite-chip").forEach((n) => n.remove());
    if (!cited.length) {
      if (!ctx.state.attachments.length) tray.classList.add("hidden");
      return;
    }
    tray.classList.remove("hidden");
    cited.forEach((doc, idx) => {
      const chip = document.createElement("span");
      chip.className = "attach-chip vault-cite-chip";
      chip.innerHTML =
        `<span class="attach-badge">VAULT</span>` +
        `<span>${esc(doc.file_name)} (p.${Number(doc.page_num || 1)})</span>` +
        `<button type="button" title="Remove citation">✕</button>`;
      chip.querySelector("button").onclick = () => {
        ctx.state.citedVaultDocs.splice(idx, 1);
        renderCitedVaultChips();
      };
      tray.appendChild(chip);
    });
  }

  async function pasteClipboardIntoComposer() {
    closeFloatingMenus();
    try {
      const txt = await navigator.clipboard.readText();
      if (!txt || !txt.trim()) {
        ctx?.toast("Clipboard text is empty.");
        return;
      }
      const inp = $("#command-input");
      if (!inp) return;
      const clean = txt.trim();
      if (clean.length > 360 || clean.includes("\n")) {
        const prefix = inp.value.trim() ? inp.value.trim() + "\n\n" : "Analyze / summarize this excerpt:\n\n";
        inp.value = `${prefix}\`\`\`\n${clean.slice(0, 6000)}\n\`\`\``;
      } else {
        inp.value = (inp.value ? inp.value + " " : "") + clean;
      }
      inp.style.height = "auto";
      inp.style.height = Math.min(inp.scrollHeight, 150) + "px";
      inp.focus();
      onComposerInput();
      ctx?.toast("Clipboard pasted cleanly.");
    } catch (e) {
      ctx?.toast("Clipboard read unavailable in this context; press Ctrl+V directly inside the composer.");
    }
  }

  // ── Smart Welcome Personalization ──────────────────────────────────────────
  function refreshWelcome() {
    if (!ctx) return;
    const welcome = $("#empty-welcome");
    if (!welcome) return;
    const h1 = $("#welcome-heading");
    const activeProj = (ctx.state.projects || []).find((p) => p.id === ctx.state.activeProjectId);
    if (h1) {
      h1.textContent = activeProj ? `${activeProj.name} Workspace` : "What are we working on today?";
    }
    const sub = welcome.querySelector(".welcome-sub");
    if (sub && activeProj) {
      sub.textContent = activeProj.description || "Focused offline workspace with project-scoped chats, Knowledge Vault search, and Studio artifacts.";
    } else if (sub) {
      sub.textContent = "Private local reasoning, mathematical & data visualization, formatted documents, code building, and calm desktop orchestration.";
    }

    const contSlot = $("#welcome-continue-slot");
    const recentRow = $("#welcome-recent-row");
    const convs = (ctx.state.conversations || []).filter((c) => !c.archived && (c.message_count || 0) > 0);
    if (contSlot) {
      if (convs.length) {
        const latest = convs[0];
        contSlot.classList.remove("hidden");
        contSlot.innerHTML = `<button type="button" class="continue-pill" data-cid="${esc(latest.id)}">Continue <strong>${esc(latest.title)}</strong> →</button>`;
        contSlot.querySelector("button").onclick = () => ctx.selectConversation(latest.id, true);
      } else {
        contSlot.classList.add("hidden");
        contSlot.innerHTML = "";
      }
    }
    if (recentRow) {
      const rest = convs.slice(1, 4);
      if (rest.length) {
        recentRow.classList.remove("hidden");
        recentRow.innerHTML =
          `<span class="muted" style="font-size:11.5px;">Recent:</span>` +
          rest.map((c) => `<button type="button" class="recent-chip-btn" data-cid="${esc(c.id)}">${esc(c.title)}</button>`).join("");
        recentRow.querySelectorAll("button").forEach((b) => (b.onclick = () => ctx.selectConversation(b.dataset.cid, true)));
      } else {
        recentRow.classList.add("hidden");
        recentRow.innerHTML = "";
      }
    }
  }

  // ── Grouped Conversations + Contextual Menu ────────────────────────────────
  function _bucketLabel(c, showingArchived) {
    if (showingArchived && c.archived) return "Archived";
    if (c.pinned) return "Pinned";
    const ts = Number(c.last_activity_at || c.updated_at || c.created_at || 0) * 1000;
    if (!ts) return "Older";
    const now = new Date();
    const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const startYest = startToday - 86400000;
    const start7d = startToday - 7 * 86400000;
    if (ts >= startToday) return "Today";
    if (ts >= startYest) return "Yesterday";
    if (ts >= start7d) return "Previous 7 Days";
    return "Older";
  }

  function renderGroupedConversations(convs, activeId) {
    if (!ctx) return;
    const el = $("#tasks-history-list");
    if (!el) return;
    if (!convs.length) {
      el.innerHTML = `<div class="empty-hint">${ctx.state.includeArchived ? "No archived conversations." : "No conversations yet."}</div>`;
      return;
    }

    const order = ctx.state.includeArchived
      ? ["Pinned", "Today", "Yesterday", "Previous 7 Days", "Older", "Archived"]
      : ["Pinned", "Today", "Yesterday", "Previous 7 Days", "Older"];
    const groups = new Map(order.map((k) => [k, []]));
    const projById = new Map((ctx.state.projects || []).map((p) => [p.id, p]));

    for (const c of convs) {
      const b = _bucketLabel(c, ctx.state.includeArchived);
      if (!groups.has(b)) groups.set(b, []);
      groups.get(b).push(c);
    }

    const html = [];
    for (const [label, items] of groups.entries()) {
      if (!items.length) continue;
      html.push(`<div class="conv-group-label">${esc(label)}</div>`);
      for (const c of items) {
        const st = String(c.latest_task_status || c.status || "IDLE").toUpperCase();
        const isRun = Boolean(c.is_running) || ctx.ACTIVE_STATES.has(st);
        const cls = isRun ? "running" : st === "COMPLETED" ? "ok" : st === "FAILED" ? "err" : "";
        const icon = isRun ? "●" : c.pinned ? "★" : st === "COMPLETED" ? "✓" : st === "FAILED" ? "✗" : "•";
        const activeCls = c.id === activeId ? "active active-conv" : "";
        const proj = c.project_id ? projById.get(c.project_id) : null;
        html.push(`
          <div class="rail-item ${activeCls}" data-id="${esc(c.id)}">
            <button type="button" class="conv-main open-conv" data-id="${esc(c.id)}" title="${esc(c.title)}">
              <span class="rail-item-title">${esc(c.title)}</span>
              <span class="conv-sub">
                <span class="rail-item-meta ${cls}">${icon} ${esc(isRun ? st : ctx.formatRelTime(c.last_activity_at))}</span>
                ${proj ? `<span class="conv-proj-dot">${esc(proj.name)}</span>` : ""}
              </span>
            </button>
            <button type="button" class="conv-more-btn" data-id="${esc(c.id)}" aria-label="Conversation actions">⋯</button>
          </div>
        `);
      }
    }
    el.innerHTML = html.join("");

    el.querySelectorAll(".open-conv").forEach((btn) => {
      btn.onclick = () => ctx.selectConversation(btn.dataset.id, true);
    });
    el.querySelectorAll(".conv-more-btn").forEach((btn) => {
      btn.onclick = (ev) => {
        ev.stopPropagation();
        const conv = convs.find((x) => x.id === btn.dataset.id);
        if (conv) openConvOverflowMenu(btn, conv);
      };
    });
  }

  function openConvOverflowMenu(anchorEl, conv) {
    closeFloatingMenus();
    const row = anchorEl.closest(".rail-item");
    if (row) row.classList.add("menu-open");
    const rect = anchorEl.getBoundingClientRect();
    const menu = document.createElement("div");
    menu.className = "conv-context-menu";
    menu.setAttribute("role", "menu");
    menu.style.top = `${Math.min(window.innerHeight - 210, rect.bottom + 4)}px`;
    menu.style.left = `${Math.min(window.innerWidth - 190, Math.max(8, rect.left - 130))}px`;

    const isRun = Boolean(conv.is_running) || ctx.ACTIVE_STATES.has(String(conv.latest_task_status || conv.status || "").toUpperCase());
    const projs = ctx.state.projects || [];
    menu.innerHTML =
      `<button type="button" role="menuitem" class="menu-row-btn m-pin">${conv.pinned ? "Unpin conversation" : "Pin to top"}</button>` +
      `<button type="button" role="menuitem" class="menu-row-btn m-ren">Rename</button>` +
      (projs.length
        ? `<button type="button" role="menuitem" class="menu-row-btn m-proj">${conv.project_id ? "Change workspace…" : "Assign to workspace…"}</button>`
        : "") +
      `<button type="button" role="menuitem" class="menu-row-btn m-arch">${conv.archived ? "Unarchive" : "Archive"}</button>` +
      `<button type="button" role="menuitem" class="menu-row-btn m-exp-md">Export as Markdown (.md)</button>` +
      `<button type="button" role="menuitem" class="menu-row-btn m-exp-json">Export as JSON (.json)</button>` +
      `<button type="button" role="menuitem" class="menu-row-btn danger m-del">Delete</button>`;

    menu.querySelector(".m-pin").onclick = async () => {
      closeFloatingMenus();
      try {
        await ctx.api(`/api/conversations/${encodeURIComponent(conv.id)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pinned: !conv.pinned }),
        });
        ctx.loadConversations();
      } catch (e) { ctx.toast(e.message || "Could not update conversation.", "err"); }
    };
    menu.querySelector(".m-ren").onclick = async () => {
      closeFloatingMenus();
      const res = await ctx.promptInputDialog({ title: "Rename Conversation", label1: "Title", val1: conv.title || "" });
      if (!res || !res.val1.trim()) return;
      try {
        await ctx.api(`/api/conversations/${encodeURIComponent(conv.id)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: res.val1.trim() }),
        });
        ctx.loadConversations();
      } catch (e) { ctx.toast(e.message || "Rename failed.", "err"); }
    };
    const projBtn = menu.querySelector(".m-proj");
    if (projBtn) {
      projBtn.onclick = async () => {
        closeFloatingMenus();
        const picked = await promptWorkspacePicker(projs, conv.project_id || "");
        if (picked === null) return;
        const pid = String(picked || "");
        try {
          await ctx.api(`/api/conversations/${encodeURIComponent(conv.id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ project_id: pid }),
          });
          ctx.loadConversations();
          ctx.toast(pid ? "Conversation assigned to workspace." : "Removed from workspace.", "ok");
        } catch (e) { ctx.toast(e.message || "Could not assign workspace.", "err"); }
      };
    }
    menu.querySelector(".m-arch").onclick = async () => {
      closeFloatingMenus();
      try {
        await ctx.api(`/api/conversations/${encodeURIComponent(conv.id)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ archived: !conv.archived }),
        });
        ctx.loadConversations();
      } catch (e) { ctx.toast(e.message || "Could not archive conversation.", "err"); }
    };
    menu.querySelector(".m-exp-md").onclick = () => {
      closeFloatingMenus();
      const a = document.createElement("a");
      a.href = `/api/conversations/${encodeURIComponent(conv.id)}/export?format=md`;
      a.download = "";
      document.body.appendChild(a);
      a.click();
      a.remove();
    };
    menu.querySelector(".m-exp-json").onclick = () => {
      closeFloatingMenus();
      const a = document.createElement("a");
      a.href = `/api/conversations/${encodeURIComponent(conv.id)}/export?format=json`;
      a.download = "";
      document.body.appendChild(a);
      a.click();
      a.remove();
    };
    menu.querySelector(".m-del").onclick = async () => {
      closeFloatingMenus();
      const ok = await ctx.confirmDialog(
        isRun ? "Delete Active Conversation?" : "Delete Conversation?",
        isRun
          ? "This conversation has an active running task. Stop the task and delete this conversation permanently?"
          : "Remove this conversation and its message history?"
      );
      if (!ok) return;
      try {
        const delRes = await ctx.api(`/api/conversations/${encodeURIComponent(conv.id)}?force=true`, { method: "DELETE" });
        if (ctx.state.activeConversationId === conv.id) {
          ctx.state.activeConversationId = delRes.active_conversation_id || "";
          localStorage.setItem("aria_active_conv_id", ctx.state.activeConversationId);
          ctx.state.attachments = [];
          ctx.state.citedVaultDocs = [];
          ctx.renderAttachments?.();
          if (ctx.state.activeConversationId) {
            await ctx.selectConversation(ctx.state.activeConversationId, false);
          } else {
            $("#messages-list").innerHTML = "";
            $("#empty-welcome").classList.remove("hidden");
            ctx.resetInspector?.("");
            refreshWelcome();
          }
        }
        ctx.loadConversations();
      } catch (e) { ctx.toast(e.message || "Could not delete conversation.", "err"); }
    };

    document.body.appendChild(menu);
    activeMenuEl = menu;
    const menuItems = Array.from(menu.querySelectorAll('[role="menuitem"]'));
    menuItems[0]?.focus();
    const closeOnScrollOrResize = () => {
      if (activeMenuEl === menu) closeFloatingMenus();
      window.removeEventListener("resize", closeOnScrollOrResize);
      $("#tasks-history-list")?.removeEventListener("scroll", closeOnScrollOrResize);
    };
    window.addEventListener("resize", closeOnScrollOrResize, { once: true });
    $("#tasks-history-list")?.addEventListener("scroll", closeOnScrollOrResize, { once: true });
    menu.addEventListener("keydown", (ev) => {
      if (!menuItems.length) return;
      const curIdx = menuItems.indexOf(document.activeElement);
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        menuItems[(curIdx + 1) % menuItems.length]?.focus();
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        menuItems[(curIdx - 1 + menuItems.length) % menuItems.length]?.focus();
      } else if (ev.key === "Home") {
        ev.preventDefault();
        menuItems[0]?.focus();
      } else if (ev.key === "End") {
        ev.preventDefault();
        menuItems[menuItems.length - 1]?.focus();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        closeFloatingMenus();
        anchorEl.focus?.();
      }
    });
  }

  // ── Timeline Outline & Scroll Memory ───────────────────────────────────────
  function refreshTimeline() {
    const tl = $("#conv-timeline");
    const list = $("#messages-list");
    const welcome = $("#empty-welcome");
    if (!tl || !list) return;
    if (welcome && !welcome.classList.contains("hidden")) {
      tl.classList.add("hidden");
      tl.innerHTML = "";
      return;
    }
    const cards = Array.from(list.querySelectorAll(".msg-card")).filter((c) => !c.classList.contains("hidden") && c.id !== "live-chat-progress-card");
    if (cards.length < 2) {
      tl.classList.add("hidden");
      tl.innerHTML = "";
      return;
    }
    const entries = [];
    cards.forEach((card, idx) => {
      if (card.classList.contains("user")) {
        const txt = (card.querySelector(".msg-body")?.textContent || "").trim().slice(0, 42);
        if (txt) entries.push({ el: card, label: txt, isUser: true });
      } else {
        const h = card.querySelector(".msg-body h2, .msg-body h1, .canvas-card-head strong");
        if (h && h.textContent.trim()) {
          entries.push({ el: card, label: h.textContent.trim().slice(0, 38), isUser: false });
        } else if (idx === cards.length - 1) {
          entries.push({ el: card, label: "Latest reply", isUser: false });
        }
      }
    });
    if (entries.length < 2) {
      tl.classList.add("hidden");
      tl.innerHTML = "";
      return;
    }
    const shown = entries.slice(-14);
    tl.classList.remove("hidden");
    tl.innerHTML = shown
      .map((e, i) => `<button type="button" class="tl-jump-btn${e.isUser ? " is-user" : ""}" data-i="${i}" aria-label="${esc(e.label)}"><span class="tl-tip">${esc(e.label)}</span></button>`)
      .join("");
    tl.querySelectorAll(".tl-jump-btn").forEach((b) => {
      b.onclick = () => {
        shown[Number(b.dataset.i)]?.el?.scrollIntoView({ behavior: "smooth", block: "start" });
      };
    });
  }

  function saveConvScroll(convId) {
    const feed = $("#chat-feed");
    if (!convId || !feed) return;
    try {
      sessionStorage.setItem(`aria_scroll_${convId}`, String(Math.round(feed.scrollTop)));
    } catch (_) {}
  }

  function restoreConvScroll(convId) {
    const feed = $("#chat-feed");
    if (!feed) return;
    try {
      const saved = sessionStorage.getItem(`aria_scroll_${convId}`);
      if (saved !== null) {
        requestAnimationFrame(() => {
          feed.scrollTop = Number(saved) || 0;
          updateJumpLatestBtn();
        });
        return true;
      }
    } catch (_) {}
    return false;
  }

  function updateJumpLatestBtn() {
    const feed = $("#chat-feed");
    const btn = $("#btn-jump-latest");
    const welcome = $("#empty-welcome");
    if (!feed || !btn) return;
    const welcomeVis = welcome && !welcome.classList.contains("hidden");
    const farUp = feed.scrollHeight - feed.scrollTop - feed.clientHeight > 240;
    const hasMsgs = Boolean($("#messages-list")?.children.length);
    btn.classList.toggle("hidden", Boolean(welcomeVis || !farUp || !hasMsgs));
  }

  // ── Non-Destructive Edit & Branch on User Messages ─────────────────────────
  function attachUserMessageUI(card, content, messageId, attachments = []) {
    if (!card || !messageId) return;
    card.dataset.msgId = String(messageId);
    if (Array.isArray(attachments) && attachments.length) {
      try { card.dataset.attachmentsJson = JSON.stringify(attachments); } catch (_) {}
    }
    if (card.querySelector(".user-msg-actions")) return;
    const bar = document.createElement("div");
    bar.className = "user-msg-actions";
    bar.innerHTML = `<button type="button" class="tiny-btn btn-edit-branch" title="Edit and branch into a new conversation">Edit &amp; Branch</button>`;
    bar.querySelector(".btn-edit-branch").onclick = () => {
      let savedAtts = Array.isArray(attachments) && attachments.length ? attachments : [];
      if (!savedAtts.length && card.dataset.attachmentsJson) {
        try { savedAtts = JSON.parse(card.dataset.attachmentsJson) || []; } catch (_) {}
      }
      startEditBranch(card, content, messageId, savedAtts);
    };
    card.appendChild(bar);
  }

  function startEditBranch(card, origText, messageId, origAttachments = []) {
    if (!ctx || ctx.state.isExecuting) {
      ctx?.toast("Finish or stop the running task before branching.", "err");
      return;
    }
    const body = card.querySelector(".msg-body");
    if (!body || card.querySelector(".user-edit-box")) return;
    const editWrap = document.createElement("div");
    editWrap.className = "user-edit-box";
    editWrap.innerHTML =
      `<textarea aria-label="Edit message">${esc(origText)}</textarea>` +
      `<div class="user-edit-actions">` +
      `<button type="button" class="tiny-btn act-cancel-edit">Cancel</button>` +
      `<button type="button" class="tiny-btn accent act-run-branch">Branch &amp; Run</button>` +
      `</div>`;
    body.classList.add("hidden");
    card.insertBefore(editWrap, body.nextSibling);
    const ta = editWrap.querySelector("textarea");
    ta.focus();

    editWrap.querySelector(".act-cancel-edit").onclick = () => {
      editWrap.remove();
      body.classList.remove("hidden");
    };
    editWrap.querySelector(".act-run-branch").onclick = (ev) => withBusy(ev.currentTarget, async () => {
      const nextCmd = ta.value.trim();
      if (!nextCmd) {
        ctx.toast("Enter a non-empty message before branching.", "warn");
        ta.focus();
        return;
      }
      const cid = ctx.state.activeConversationId;
      try {
        let br = await ctx.api(`/api/conversations/${encodeURIComponent(cid)}/branch`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message_id: messageId, confirmed: false }),
        });
        if (br.requires_confirmation) {
          const ok = await ctx.confirmDialog("Branch After Action Step?", br.warning);
          if (!ok) return;
          br = await ctx.api(`/api/conversations/${encodeURIComponent(cid)}/branch`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ message_id: messageId, confirmed: true }),
          });
        }
        if (br.success && br.conversation) {
          ctx.toast(`Branched safely into "${br.conversation.title}". Original thread kept intact.`);
          await ctx.selectConversation(br.conversation.id, true);
          await ctx.executeCommand(nextCmd, { attachments: Array.isArray(origAttachments) ? origAttachments : [] });
        }
      } catch (e) {
        ctx.toast(e.message, "err");
      }
    }, "Branching…");
  }

  // ── Assistant Adaptive Summary + Bookmarks ─────────────────────────────────
  function decorateAssistantMessage(card, rawMarkdown, richOpts = {}) {
    if (!card) return;
    if (richOpts.messageId) card.dataset.msgId = String(richOpts.messageId);

    // Honest execution/verification summary strip bound strictly to backend verification + render ack state
    const actCount = Array.isArray(richOpts.activity) ? richOpts.activity.length : 0;
    const compCount = Array.isArray(richOpts.components) ? richOpts.components.length : 0;
    const rawVer = (richOpts.verification && typeof richOpts.verification === "object") ? richOpts.verification : null;
    const renderAck = (richOpts.renderAck && typeof richOpts.renderAck === "object") ? richOpts.renderAck : null;
    const ver = rawVer ? { ...rawVer } : null;
    if (ver && renderAck && typeof renderAck.rendered === "boolean") {
      if (renderAck.rendered === false) {
        ver.frontend_rendered = false;
        ver.frontend_render_error = renderAck.error || ver.frontend_render_error || "Render failed";
      } else if (renderAck.rendered === true && ver.frontend_rendered !== false) {
        ver.frontend_rendered = true;
      }
    }
    const existingStrip = card.querySelector(".exec-summary-strip");
    if (existingStrip) existingStrip.remove();
    let badgeTone = "neutral";
    if (ver || actCount > 0 || compCount > 0) {
      let badgeLabel = "Response Delivered";
      if (ver) {
        const st = String(ver.overall_status || "").toLowerCase();
        const basis = String(ver.verified_basis || "").toLowerCase();
        const hasOpOutcome = (ver.outcomes || []).some((o) =>
          [
            "file_verified",
            "code_ran",
            "document_covered",
            "site_loaded",
            "target_disambiguated",
            "message_prepared",
            "message_sent",
            "form_submitted",
            "browser_action_verified",
            "desktop_action_verified",
            "setting_changed",
            "operation_verified",
            "file_op",
          ].includes(o.key)
        );
        if (ver.frontend_render_error || (compCount > 0 && ver.frontend_rendered === false)) {
          badgeLabel = "Render Failed";
          badgeTone = "failed";
        } else if (ver.auth_required) {
          badgeLabel = "Auth Required";
          badgeTone = "partial";
        } else if (st === "unverified") {
          badgeLabel = "Unverified Outcome";
          badgeTone = "partial";
        } else if (st === "partial" || st === "partially_completed") {
          badgeLabel = "Partially Completed";
          badgeTone = "partial";
        } else if (st === "failed" || ver.verified === false) {
          badgeLabel = "Verification Failed";
          badgeTone = "failed";
        } else if (compCount > 0 && ver.frontend_rendered !== true) {
          badgeLabel = "Awaiting Render";
          badgeTone = "pending";
        } else if (ver.verified === true && basis === "response_delivered" && compCount === 0 && !hasOpOutcome) {
          badgeLabel = "Response Delivered";
          badgeTone = "neutral";
        } else if (ver.verified === true) {
          badgeLabel = "Verified Output";
          badgeTone = "verified";
        } else if (st === "completed") {
          badgeLabel = hasOpOutcome ? "Unverified Outcome" : "Response Delivered";
          badgeTone = hasOpOutcome ? "partial" : "neutral";
        }
      } else if (compCount > 0) {
        badgeLabel = "Awaiting Render";
        badgeTone = "pending";
      }
      const parts = [];
      if (compCount > 0) parts.push(`${compCount} visual${compCount > 1 ? "s" : ""}`);
      if (actCount > 0) parts.push(`${actCount} step${actCount > 1 ? "s" : ""}`);
      if (ver && ver.summary && badgeTone !== "verified" && badgeTone !== "neutral") {
        parts.push(String(ver.summary).slice(0, 72));
      }
      const strip = document.createElement("div");
      strip.className = `exec-summary-strip tone-${badgeTone}`;
      strip.innerHTML = `<strong>${esc(badgeLabel)}</strong>${parts.length ? `<span>• ${esc(parts.join(" • "))}</span>` : ""}`;
      const body = card.querySelector(".msg-body");
      if (body) card.insertBefore(strip, body);
    }

    // Unified Collapsible Execution Trace Drawer (merges timing pills into activity accordion if present)
    const oldTrace = card.querySelector(".exec-trace-drawer");
    if (oldTrace) oldTrace.remove();
    const timings = (richOpts.timings && typeof richOpts.timings === "object") ? richOpts.timings : {};
    const actList = Array.isArray(richOpts.activity) ? richOpts.activity : [];
    const totalMs = Number(timings.total_ms || 0);
    const tps = Number(timings.tokens_per_sec || 0);
    const kvReuse = Number(timings.prefix_reused_turns || 0);
    const routineName = String(timings.routine_replayed || "");
    const existingActAcc = card.querySelector(".activity-accordion");
    const pills = [];
    if (actList.length > 0 && !existingActAcc) pills.push(`${actList.length} step${actList.length > 1 ? "s" : ""}`);
    if (totalMs > 0) pills.push(`${totalMs < 1000 ? `${totalMs} ms` : `${(totalMs / 1000).toFixed(2)} s`}`);
    if (tps > 0) pills.push(`${tps.toFixed(1)} tok/s`);
    if (kvReuse > 0) pills.push(`Cache ×${kvReuse}`);
    if (routineName) pills.push(`Routine: ${routineName}`);
    if (timings.resumed_from_takeover) pills.push("Resumed");

    if (existingActAcc && pills.length) {
      const sum = existingActAcc.querySelector("summary");
      if (sum) {
        sum.querySelector(".trace-pills-row")?.remove();
        const row = document.createElement("span");
        row.className = "trace-pills-row";
        row.innerHTML = pills.map((p) => `<span class="trace-pill">${esc(p)}</span>`).join("");
        sum.appendChild(row);
      }
    } else if (!existingActAcc && (actList.length > 0 || pills.length > 0)) {
      const traceEl = document.createElement("details");
      traceEl.className = "exec-trace-drawer";
      const pillHtml = pills.map((p) => `<span class="trace-pill">${esc(p)}</span>`).join("");
      const stepsHtml = actList.map((a) => {
        const st = String(a?.status || "completed").toLowerCase();
        const mark = st === "failed" ? "✕" : (st === "running" ? "…" : "✓");
        const det = a?.detail ? ` — ${a.detail}` : "";
        return `<li class="trace-step status-${esc(st)}"><span class="trace-mark">${mark}</span><span>${esc(a?.label || "Step")}${esc(det)}</span></li>`;
      }).join("");
      const verSummaryHtml = ver?.summary ? `<div class="trace-verdict"><strong>Verdict:</strong> ${esc(ver.summary)}</div>` : "";
      traceEl.innerHTML = `<summary><span>Execution Details</span><span class="trace-pills-row">${pillHtml}</span></summary>` +
        `<div class="trace-body">${stepsHtml ? `<ul class="trace-step-list">${stepsHtml}</ul>` : ""}${verSummaryHtml}</div>`;
      const body = card.querySelector(".msg-body");
      if (body && body.nextSibling) card.insertBefore(traceEl, body.nextSibling);
      else card.appendChild(traceEl);
    }

    // Source Inspector (concise grounded provenance disclosure)
    const oldSrc = card.querySelector(".source-inspector-strip");
    if (oldSrc) oldSrc.remove();
    const sources = Array.isArray(richOpts.sources) && richOpts.sources.length
      ? richOpts.sources
      : (Array.isArray(ver?.sources) && ver.sources.length ? ver.sources : (Array.isArray(richOpts.contract?.sources) ? richOpts.contract.sources : []));
    if (sources.length) {
      const srcEl = document.createElement("details");
      srcEl.className = "source-inspector-strip";
      const pills = sources.slice(0, 4).map((s) => {
        const st = String(s.status || "loaded");
        const tag = s.kind === "vault_doc" ? "Vault" : (s.kind === "model_estimated_historical" ? "Historical Est." : "Source");
        const nm = String(s.name || s.label || tag).slice(0, 40);
        return `<span class="source-chip-pill status-${esc(st)}" title="${esc(s.name || tag)}">${esc(tag)}: ${esc(nm)}</span>`;
      }).join("");
      const itemsHtml = sources.map((s) => {
        const bits = [s.name || s.kind || "source"];
        if (s.page_count) bits.push(`${s.page_count} page(s)`);
        if (s.page) bits.push(`p.${s.page}`);
        if (Array.isArray(s.sections) && s.sections.length) bits.push(`sections: ${s.sections.slice(0, 4).map((x) => (typeof x === "object" ? x.title : x)).join(", ")}`);
        if (s.truncation_note) bits.push(s.truncation_note);
        if (s.note) bits.push(s.note);
        if (s.error) bits.push(`error: ${s.error}`);
        return `<li>${esc(bits.join(" • "))}</li>`;
      }).join("");
      srcEl.innerHTML = `<summary>Sources (${sources.length}) ${pills}</summary><ul class="source-detail-list">${itemsHtml}</ul>`;
      card.appendChild(srcEl);
    }

    // Compact Coverage Manifest Strip
    const oldCov = card.querySelector(".coverage-manifest-strip");
    if (oldCov) oldCov.remove();
    const cov = (richOpts.coverage && typeof richOpts.coverage === "object")
      ? richOpts.coverage
      : (ver?.coverage && typeof ver.coverage === "object" ? ver.coverage : (richOpts.contract?.coverage || null));
    const humanItemLabel = (iid) => (cov?.display_labels?.[iid] || cov?.short_labels?.[iid] || String(iid));
    if (cov && Number(cov.expected_count || 0) > 0) {
      const covEl = document.createElement("div");
      const covStatus = String(cov.status || "pending");
      covEl.className = `coverage-manifest-strip cov-${esc(covStatus)}`;
      const secText = Array.isArray(cov.target_sections) && cov.target_sections.length ? ` (${cov.target_sections.join(", ")})` : "";
      const miss = Array.isArray(cov.missing_items) ? cov.missing_items.map(humanItemLabel) : [];
      const incomp = Array.isArray(cov.incomplete_items) ? cov.incomplete_items.map(humanItemLabel) : [];
      const covNum = Number(cov.substantive_count ?? cov.covered_count ?? 0);
      covEl.innerHTML = `<span><strong>Coverage${esc(secText)}:</strong> ${covNum} / ${Number(cov.expected_count || 0)} item(s)</span>`
        + (miss.length ? `<span class="cov-missing-list">Missing: ${esc(miss.slice(0, 8).join(", "))}</span>` : "")
        + (incomp.length ? `<span class="cov-missing-list">Incomplete: ${esc(incomp.slice(0, 6).join(", "))}</span>` : "");
      card.appendChild(covEl);
    }

    // Targeted Actionable Recovery & Diagnostics Bar (only on failed/partial outputs)
    const oldRecBar = card.querySelector(".targeted-recovery-bar");
    if (oldRecBar) oldRecBar.remove();
    const failCat = String(ver?.failure_category || "");
    const traceId = String(ver?.trace_id || richOpts.taskId || "");
    const rawMissing = [
      ...(Array.isArray(cov?.missing_items) ? cov.missing_items : []),
      ...(Array.isArray(cov?.incomplete_items) ? cov.incomplete_items : []),
    ];
    const covMissing = [...new Set(rawMissing)];
    const needsRecoveryBtns = badgeTone === "failed" || badgeTone === "partial" || covMissing.length > 0;
    if (needsRecoveryBtns && ctx?.executeCommand) {
      const rBar = document.createElement("div");
      rBar.className = "targeted-recovery-bar";
      const origCmd = String(richOpts.command || "");
      const retryAtts = Array.isArray(richOpts.attachments) ? richOpts.attachments : [];
      if (covMissing.length > 0) {
        const lbls = covMissing.map(humanItemLabel);
        const cBtn = document.createElement("button");
        cBtn.type = "button";
        cBtn.className = "tiny-btn accent";
        cBtn.textContent = `Continue Missing (${covMissing.length})`;
        cBtn.onclick = () => ctx.executeCommand(
          `Continue and solve ONLY the missing items (${lbls.join(", ")}) from the attached document, preserving exact requested format.`,
          { attachments: retryAtts }
        );
        rBar.appendChild(cBtn);
      }
      if (failCat === "extraction") {
        const eBtn = document.createElement("button");
        eBtn.type = "button";
        eBtn.className = "tiny-btn";
        eBtn.textContent = "Retry Extraction";
        eBtn.onclick = () => { if (origCmd) ctx.executeCommand(origCmd, { attachments: retryAtts }); };
        rBar.appendChild(eBtn);
      }
      if ((compCount > 0 || ver?.frontend_render_error || ver?.frontend_rendered === false) && badgeTone === "failed" && origCmd) {
        const vBtn = document.createElement("button");
        vBtn.type = "button";
        vBtn.className = "tiny-btn";
        vBtn.textContent = "Repair Visual";
        vBtn.onclick = () => ctx.executeCommand(origCmd, { attachments: retryAtts });
        rBar.appendChild(vBtn);
      }
      if (failCat || traceId) {
        const diag = document.createElement("span");
        diag.className = "diag-trace-meta";
        const friendlyStage = failCat ? String(failCat).replace(/_/g, " ") : "";
        diag.textContent = [friendlyStage ? `Step: ${friendlyStage}` : "", traceId ? `Ref: ${String(traceId).slice(0, 8)}` : ""].filter(Boolean).join(" • ");
        if (traceId || failCat) diag.title = [failCat ? `stage: ${failCat}` : "", traceId ? `trace: ${traceId}` : ""].filter(Boolean).join(" • ");
        rBar.appendChild(diag);
      }
      if (rBar.children.length > 0) card.appendChild(rBar);
    }

    // Add Bookmark button cleanly inside existing .msg-action-bar
    const bar = card.querySelector(".msg-action-bar");
    if (bar && !bar.querySelector(".act-bookmark-msg")) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tiny-btn act-bookmark-msg";
      btn.textContent = "Bookmark";
      btn.onclick = () => withBusy(btn, async () => {
        const firstH = card.querySelector(".msg-body h1, .msg-body h2, .canvas-card-head strong")?.textContent?.trim();
        const title = firstH || String(rawMarkdown || "").split(/\r?\n/)[0].replace(/^#+\s*/, "").slice(0, 60) || "Saved Response";
        try {
          await ctx.api("/api/bookmarks", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              title,
              content: rawMarkdown || "",
              kind: compCount > 0 ? "visual" : "answer",
              payload: { components: richOpts.components || [] },
              conversation_id: ctx.state.activeConversationId || "",
              message_id: Number(richOpts.messageId || card.dataset.msgId || 0),
              project_id: ctx.state.activeProjectId || "",
            }),
          });
          btn.textContent = "Bookmarked ✓";
          ctx.toast("Saved to Library Bookmarks", "ok");
        } catch (e) {
          ctx.toast(e.message, "err");
        }
      });
      bar.appendChild(btn);
    }
  }

  // ── ARIA Studio Side-by-Side Split Workspace ───────────────────────────────
  async function confirmDiscardStudioIfDirty() {
    if (!studioDirty) return true;
    if (!ctx?.confirmDialog) return true;
    const ok = await ctx.confirmDialog("Discard Unsaved Changes?", "You have unsaved edits in ARIA Studio. Discard them and continue?");
    if (ok) studioDirty = false;
    return ok;
  }

  function toggleStudio(forceOpen = null, { skipDirtyCheck = false } = {}) {
    const drawer = $("#studio-drawer");
    const btn = $("#btn-studio-toggle");
    if (!drawer) return;
    const next = forceOpen === null ? drawer.classList.contains("hidden") : Boolean(forceOpen);
    if (!next && studioState.open && !skipDirtyCheck && studioDirty) {
      confirmDiscardStudioIfDirty().then((ok) => {
        if (ok) toggleStudio(false, { skipDirtyCheck: true });
      });
      return;
    }
    studioState.open = next;
    drawer.classList.toggle("hidden", !next);
    if (btn) {
      btn.classList.toggle("active-toggle", next);
      btn.setAttribute("aria-pressed", String(next));
    }
  }

  function _resetStudioHeader({ badge = "STUDIO", title = "Workspace Preview", canSave = false, canBookmark = false }) {
    $("#studio-kind-badge").textContent = badge;
    $("#studio-title").textContent = title;
    $("#btn-studio-save")?.classList.toggle("hidden", !canSave);
    $("#btn-studio-bookmark")?.classList.toggle("hidden", !canBookmark);
    const bm = $("#btn-studio-bookmark");
    if (bm) bm.onclick = null;
    const sv = $("#btn-studio-save");
    if (sv) sv.onclick = null;
  }

  async function saveBookmark({ title, content, kind = "answer", payload = null }) {
    if (!ctx) return;
    try {
      await ctx.api("/api/bookmarks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: title || "Saved Item",
          content: content || "",
          kind,
          ...(payload ? { payload } : {}),
          conversation_id: ctx?.state?.activeConversationId || "",
          project_id: ctx?.state?.activeProjectId || "",
        }),
      });
      ctx?.toast("Saved to Library Bookmarks.", "ok");
    } catch (e) {
      ctx?.toast(e.message || "Could not save bookmark.", "err");
    }
  }

  async function openComponentInStudio(comp) {
    if (!comp) return;
    if (!(await confirmDiscardStudioIfDirty())) return;
    studioDirty = false;
    studioState = { open: true, mode: "visual", title: comp.title || comp.type || "Visual", path: "", artifactId: "", component: comp, code: "", lang: "" };
    if (ctx && ctx.state.view !== "command") ctx.switchView("command");
    toggleStudio(true, { skipDirtyCheck: true });
    _resetStudioHeader({ badge: String(comp.type || "VISUAL").toUpperCase(), title: studioState.title, canSave: false, canBookmark: true });
    const body = $("#studio-body");
    body.innerHTML = `<div class="studio-canvas-host"></div>`;
    const host = body.querySelector(".studio-canvas-host");
    if (window.AriaCanvas) window.AriaCanvas.renderComponent(host, comp, {});
    const bmBtn = $("#btn-studio-bookmark");
    if (bmBtn) {
      bmBtn.onclick = () => saveBookmark({
        title: studioState.title,
        content: `${comp.type}: ${studioState.title}`,
        kind: "visual",
        payload: { components: [comp] },
      });
    }
  }

  async function openCodeInStudio(code, lang = "text", title = "") {
    if (!(await confirmDiscardStudioIfDirty())) return;
    studioDirty = false;
    const cleanTitle = title || `${lang.toUpperCase()} Snippet`;
    studioState = { open: true, mode: "code", title: cleanTitle, path: "", artifactId: "", component: null, code: String(code || ""), lang };
    if (ctx && ctx.state.view !== "command") ctx.switchView("command");
    toggleStudio(true, { skipDirtyCheck: true });
    _resetStudioHeader({ badge: lang.toUpperCase(), title: cleanTitle, canSave: false, canBookmark: true });
    const body = $("#studio-body");
    const lines = studioState.code.split("\n").length;
    body.innerHTML =
      `<textarea id="studio-editor" class="studio-editor" spellcheck="false" aria-label="Studio code editor">${esc(studioState.code)}</textarea>` +
      `<div class="studio-meta-bar"><span>Scratch buffer (${lines} lines) • Copy or bookmark</span><span id="studio-char-count">${studioState.code.length} chars</span><button type="button" class="tiny-btn act-studio-copy">Copy</button></div>`;
    const ta = $("#studio-editor");
    if (ta) {
      ta.oninput = () => {
        studioDirty = ta.value !== studioState.code;
        const cc = $("#studio-char-count");
        if (cc) cc.textContent = `${ta.value.length} chars`;
      };
    }
    body.querySelector(".act-studio-copy").onclick = () => {
      copyTextSafe($("#studio-editor").value || "", "Copied code from Studio.");
    };
    const bmBtn = $("#btn-studio-bookmark");
    if (bmBtn) {
      bmBtn.onclick = () => {
        const val = $("#studio-editor")?.value || studioState.code;
        return saveBookmark({
          title: cleanTitle,
          content: "```" + lang + "\n" + val + "\n```",
          kind: "code",
        });
      };
    }
  }

  async function openPathInStudio(filePath, name = "", artifactId = "") {
    if (!filePath || !ctx) return;
    if (!(await confirmDiscardStudioIfDirty())) return;
    studioDirty = false;
    if (ctx.state.view !== "command") ctx.switchView("command");
    toggleStudio(true, { skipDirtyCheck: true });
    const body = $("#studio-body");
    body.innerHTML = `<div class="empty-hint">Loading ${esc(name || filePath)}...</div>`;
    try {
      const res = await ctx.api(`/api/artifacts/read_text?path=${encodeURIComponent(filePath)}`);
      studioState = { open: true, mode: "text", title: res.name, path: res.path, artifactId, component: null, code: res.content, lang: res.ext };
      _resetStudioHeader({ badge: (res.ext || "FILE").replace(".", "").toUpperCase(), title: res.name, canSave: true, canBookmark: false });
      body.innerHTML =
        `<textarea id="studio-editor" class="studio-editor" spellcheck="false" aria-label="Studio file editor"></textarea>` +
        `<div class="studio-meta-bar"><span id="studio-file-meta">${esc(res.path)}</span><span id="studio-char-count">${res.content.length} chars</span></div>`;
      const ta = $("#studio-editor");
      ta.value = res.content;
      ta.oninput = () => {
        studioDirty = ta.value !== studioState.code;
        const cc = $("#studio-char-count");
        if (cc) cc.textContent = `${ta.value.length} chars${studioDirty ? " • Unsaved" : ""}`;
      };
      $("#btn-studio-save").onclick = async () => {
        try {
          const sv = await ctx.api("/api/artifacts/save_text", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: studioState.path, content: ta.value }),
          });
          studioState.code = ta.value;
          studioDirty = false;
          const cc = $("#studio-char-count");
          if (cc) cc.textContent = `${ta.value.length} chars`;
          ctx.toast(`Saved ${res.name} (${sv.size} bytes). Backup logged in Undo Journal.`, "ok");
        } catch (e) {
          ctx.toast(e.message, "err");
        }
      };
    } catch (e) {
      if (artifactId) {
        try {
          const prev = await ctx.api(`/api/artifacts/preview/${encodeURIComponent(artifactId)}`);
          _resetStudioHeader({ badge: "PREVIEW", title: name || "Document Preview", canSave: false, canBookmark: false });
          body.innerHTML = `<pre class="preview-box" style="max-height:none;flex:1;">${esc(prev.content || "")}</pre>`;
          return;
        } catch (_) {}
      }
      _resetStudioHeader({ badge: "FILE", title: name || filePath, canSave: false, canBookmark: false });
      body.innerHTML = `<div class="empty-hint">${esc(e.message)}</div>`;
    }
  }

  function initStudioResizer() {
    const handle = $("#studio-resizer");
    const drawer = $("#studio-drawer");
    if (!handle || !drawer) return;
    let dragging = false;
    handle.addEventListener("mousedown", (e) => {
      e.preventDefault();
      dragging = true;
    });
    window.addEventListener("mousemove", (e) => {
      if (!dragging) return;
      const w = Math.max(300, Math.min(window.innerWidth * 0.62, window.innerWidth - e.clientX - 12));
      drawer.style.width = `${Math.round(w)}px`;
    });
    window.addEventListener("mouseup", () => {
      dragging = false;
    });
  }

  // ── Personal Knowledge Library (Bookmarks, Vault, Todos, Undo) ─────────────
  function switchLibraryTab(tabName) {
    const clean = ["memories", "bookmarks", "vault", "todos", "schedules", "undo"].includes(tabName) ? tabName : "memories";
    if (ctx) ctx.state.libraryTab = clean;
    $$(".lib-tab").forEach((b) => {
      const on = b.dataset.lib === clean;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", String(on));
    });
    $$(".lib-panel").forEach((p) => p.classList.toggle("active", p.id === `lib-panel-${clean}`));
    moveSlider(".lib-subtabs", ".lib-tab.active", ".lib-slider");
    if (clean === "memories") ctx?.loadMemories();
    else if (clean === "bookmarks") loadBookmarks();
    else if (clean === "vault") {
      loadVaultFolders();
      searchVault();
    } else if (clean === "todos") {
      loadTodos();
      loadQueue();
    } else if (clean === "schedules") {
      loadSchedules();
    } else if (clean === "undo") loadUndoJournal();
  }

  async function loadBookmarks() {
    if (!ctx) return;
    const q = ($("#bookmark-search")?.value || "").trim();
    const kind = ($("#bookmark-kind-filter")?.value || "").trim();
    const box = $("#bookmarks-list");
    if (!box) return;
    try {
      const res = await ctx.api(`/api/bookmarks?q=${encodeURIComponent(q)}&kind=${encodeURIComponent(kind)}`);
      const items = res.bookmarks || [];
      ctx.state.bookmarks = items;
      if (!items.length) {
        box.innerHTML = `<div class="empty-hint">No bookmarks yet. Save any answer, code snippet, or diagram from chat.</div>`;
        return;
      }
      box.innerHTML = items
        .map((b) => `
          <div class="lib-card">
            <div class="lib-card-head">
              <strong>${esc(b.title)}</strong>
              <span class="art-ext">${esc(b.kind || "answer")}</span>
            </div>
            <div class="lib-card-preview">${esc((b.content || "").slice(0, 220))}</div>
            <div class="lib-card-actions">
              ${b.conversation_id ? `<button type="button" class="tiny-btn accent bm-jump" data-cid="${esc(b.conversation_id)}" data-mid="${Number(b.message_id || 0)}">Open Chat</button>` : ""}
              ${(b.payload?.components || []).length ? `<button type="button" class="tiny-btn bm-studio" data-id="${esc(b.id)}">Studio</button>` : ""}
              <button type="button" class="tiny-btn bm-copy" data-id="${esc(b.id)}">Copy</button>
              <button type="button" class="tiny-btn danger bm-del" data-id="${esc(b.id)}">Delete</button>
            </div>
          </div>
        `)
        .join("");

      box.querySelectorAll(".bm-jump").forEach((btn) => {
        btn.onclick = async () => {
          await ctx.selectConversation(btn.dataset.cid, true);
          const mid = Number(btn.dataset.mid || 0);
          if (mid) {
            const target = document.querySelector(`[data-msg-id="${mid}"]`);
            target?.scrollIntoView({ behavior: "smooth", block: "center" });
          }
        };
      });
      box.querySelectorAll(".bm-studio").forEach((btn) => {
        btn.onclick = () => {
          const item = items.find((x) => x.id === btn.dataset.id);
          const comp = item?.payload?.components?.[0];
          if (comp) openComponentInStudio(comp);
        };
      });
      box.querySelectorAll(".bm-copy").forEach((btn) => {
        btn.onclick = () => {
          const item = items.find((x) => x.id === btn.dataset.id);
          copyTextSafe(item?.content || "", "Copied bookmark content.");
        };
      });
      box.querySelectorAll(".bm-del").forEach((btn) => {
        btn.onclick = () => withBusy(btn, async () => {
          try {
            await ctx.api(`/api/bookmarks/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
            loadBookmarks();
          } catch (e) { ctx.toast(e.message || "Could not delete bookmark.", "err"); }
        });
      });
    } catch (_) {}
  }

  async function loadVaultFolders() {
    if (!ctx) return;
    const box = $("#vault-folders-list");
    if (!box) return;
    try {
      const res = await ctx.api("/api/vault/folders");
      const folders = res.folders || [];
      if (!folders.length) {
        box.innerHTML = `<div class="empty-hint">No local folders added yet.</div>`;
        return;
      }
      box.innerHTML = folders
        .map((f) => `
          <div class="vault-row">
            <div style="min-width:0;flex:1;">
              <strong>${esc(f.label || f.folder_path)}</strong>
              <div class="attach-meta-sub">${esc(f.folder_path)} • ${Number(f.doc_count || 0)} indexed chunk(s)</div>
            </div>
            <div class="row-actions">
              <button type="button" class="tiny-btn host-only-btn v-reidx" data-id="${esc(f.id)}">Reindex</button>
              <button type="button" class="tiny-btn danger host-only-btn v-del" data-id="${esc(f.id)}">Remove</button>
            </div>
          </div>
        `)
        .join("");
      box.querySelectorAll(".v-reidx").forEach((b) => {
        b.onclick = () => withBusy(b, async () => {
          ctx.toast("Reindexing local folder...");
          try {
            const r = await ctx.api(`/api/vault/folders/${encodeURIComponent(b.dataset.id)}/reindex`, { method: "POST" });
            const st = r.stats || {};
            const parts = [`Indexed ${Number(st.indexed_files || 0)} updated file(s)`];
            if (st.removed_files) parts.push(`removed ${Number(st.removed_files)}`);
            const failed = Array.isArray(st.failed_files) ? st.failed_files.length : Number(st.failed_files || 0);
            if (failed) parts.push(`${failed} failed`);
            ctx.toast(`${parts.join(", ")}.`, failed ? "warn" : "ok");
            loadVaultFolders();
            searchVault();
          } catch (e) { ctx.toast(e.message || "Reindex failed.", "err"); }
        }, "Indexing…");
      });
      box.querySelectorAll(".v-del").forEach((b) => {
        b.onclick = () => withBusy(b, async () => {
          try {
            await ctx.api(`/api/vault/folders/${encodeURIComponent(b.dataset.id)}`, { method: "DELETE" });
            loadVaultFolders();
            searchVault();
          } catch (e) { ctx.toast(e.message || "Could not remove folder.", "err"); }
        });
      });
      box.dataset.folderCount = String(folders.length);
    } catch (_) {}
  }

  async function searchVault() {
    if (!ctx) return;
    const q = ($("#vault-search")?.value || "").trim();
    const box = $("#vault-results-list");
    if (!box) return;
    const folderCount = Number($("#vault-folders-list")?.dataset?.folderCount || 0);
    if (!q) {
      box.innerHTML = folderCount === 0
        ? `<div class="empty-hint">No folders indexed yet. Click <strong>+ Add Local Folder</strong> to search your PDFs, notes, and code offline.</div>`
        : `<div class="empty-hint">Enter search keywords above to query your ${folderCount} indexed folder(s) offline.</div>`;
      return;
    }
    try {
      const res = await ctx.api(`/api/vault/search?q=${encodeURIComponent(q)}`);
      const items = res.results || [];
      if (!items.length) {
        box.innerHTML = `<div class="empty-hint">No matches found for "${esc(q)}".</div>`;
        return;
      }
      box.innerHTML = items
        .map((r) => {
          const safeSnip = esc(r.snippet || "").replace(/&lt;b&gt;(.*?)&lt;\/b&gt;/gi, "<mark>$1</mark>");
          return `
            <div class="vault-res-card">
              <div class="vault-res-head">
                <strong>${esc(r.file_name)} <span class="canvas-badge">p.${Number(r.page_num || 1)}</span></strong>
                <button type="button" class="tiny-btn accent v-cite" data-id="${esc(r.id)}" data-name="${esc(r.file_name)}" data-page="${Number(r.page_num || 1)}" data-path="${esc(r.file_path)}">Cite in Chat</button>
              </div>
              <div class="attach-meta-sub">${esc(r.file_path)}</div>
              <div class="vault-snippet">${safeSnip}</div>
            </div>
          `;
        })
        .join("");
      box.querySelectorAll(".v-cite").forEach((b) => {
        b.onclick = () => {
          if (!ctx.state.citedVaultDocs.some((d) => d.id === b.dataset.id)) {
            ctx.state.citedVaultDocs.push({
              id: b.dataset.id,
              file_name: b.dataset.name,
              page_num: Number(b.dataset.page || 1),
              file_path: b.dataset.path,
            });
          }
          renderCitedVaultChips();
          ctx.switchView("command");
          $("#command-input")?.focus();
          ctx.toast(`Attached citation: ${b.dataset.name} (p.${b.dataset.page})`);
        };
      });
    } catch (_) {}
  }

  async function addVaultFolderFlow() {
    if (!ctx) return;
    let folderPath = "";
    try {
      if (window.pywebview?.api?.pick_folder) {
        folderPath = await window.pywebview.api.pick_folder();
      }
    } catch (_) {}
    if (!folderPath) {
      const dlg = await ctx.promptInputDialog({
        title: "Add Folder to Knowledge Vault",
        label1: "Local folder path (PDF, Markdown, Text, Code)",
        val1: "",
      });
      if (!dlg || !dlg.val1.trim()) return;
      folderPath = dlg.val1.trim();
    }
    try {
      ctx.toast("Indexing local folder into offline Vault...");
      const res = await ctx.api("/api/vault/folders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ folder_path: folderPath }),
      });
      ctx.toast(`Indexed ${res.stats?.indexed_files || 0} file(s) (${res.folder?.doc_count || 0} chunks total).`, "ok");
      loadVaultFolders();
    } catch (e) {
      ctx.toast(e.message, "err");
    }
  }

  async function loadTodos() {
    if (!ctx) return;
    const box = $("#todos-list");
    if (!box) return;
    try {
      const res = await ctx.api(`/api/todos?project_id=${encodeURIComponent(ctx.state.activeProjectId || "")}`);
      const todos = res.todos || [];
      if (!todos.length) {
        box.innerHTML = `<div class="empty-hint">No tasks yet. Add study items or follow-up reminders above.</div>`;
        return;
      }
      box.innerHTML = todos
        .map((t) => `
          <div class="todo-row ${t.completed ? "done" : ""}">
            <label class="inline-form" style="flex:1;cursor:pointer;">
              <input type="checkbox" class="todo-chk" data-id="${esc(t.id)}" ${t.completed ? "checked" : ""} />
              <span class="todo-title-text">${esc(t.title)}</span>
            </label>
            <button type="button" class="tiny-btn danger todo-del" data-id="${esc(t.id)}">✕</button>
          </div>
        `)
        .join("");
      box.querySelectorAll(".todo-chk").forEach((c) => {
        c.onchange = async () => {
          try {
            await ctx.api(`/api/todos/${encodeURIComponent(c.dataset.id)}`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ completed: c.checked }),
            });
            loadTodos();
          } catch (e) { ctx.toast(e.message || "Could not update task.", "err"); c.checked = !c.checked; }
        };
      });
      box.querySelectorAll(".todo-del").forEach((b) => {
        b.onclick = () => withBusy(b, async () => {
          try {
            await ctx.api(`/api/todos/${encodeURIComponent(b.dataset.id)}`, { method: "DELETE" });
            loadTodos();
          } catch (e) { ctx.toast(e.message || "Could not delete task.", "err"); }
        });
      });
    } catch (_) {}
  }

  async function loadQueue() {
    if (!ctx) return;
    const box = $("#queue-list");
    if (!box) return;
    try {
      const res = await ctx.api("/api/queue");
      const items = res.items || [];
      if (!items.length) {
        box.innerHTML = `<div class="empty-hint">No queued commands right now.</div>`;
        return;
      }
      box.innerHTML = items
        .map((q) => {
          const st = String(q.status || "queued").toLowerCase();
          const canCancel = st === "queued" || st === "pending" || st === "waiting";
          return `
            <div class="todo-row">
              <div style="min-width:0;flex:1;">
                <strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(q.command || "")}</strong>
                <div class="attach-meta-sub">${esc(st.toUpperCase())}${q.response_mode ? ` • ${esc(q.response_mode)}` : ""}</div>
              </div>
              <div class="row-actions">
                ${canCancel ? `<button type="button" class="tiny-btn danger q-cancel-btn" data-id="${esc(q.id)}">Cancel</button>` : `<span class="canvas-badge">${esc(st)}</span>`}
              </div>
            </div>
          `;
        })
        .join("");
      box.querySelectorAll(".q-cancel-btn").forEach((b) => {
        b.onclick = () => withBusy(b, async () => {
          try {
            await ctx.api(`/api/queue/${encodeURIComponent(b.dataset.id)}/cancel`, { method: "POST" });
            ctx.toast("Queued command cancelled.", "ok");
            loadQueue();
          } catch (e) { ctx.toast(e.message || "Could not cancel queued command.", "err"); }
        });
      });
    } catch (e) {
      box.innerHTML = `<div class="empty-hint">${esc(e.message || "Could not load queue.")}</div>`;
    }
  }

  async function loadSchedules() {
    if (!ctx) return;
    const box = $("#schedules-list");
    const sel = $("#sched-workflow-select");
    if (!box) return;
    try {
      const [schRes, wfRes] = await Promise.all([
        ctx.api("/api/schedules"),
        ctx.api("/api/workflows"),
      ]);
      const wfs = wfRes.workflows || [];
      const wfById = new Map(wfs.map((w) => [w.id, w]));
      if (sel) {
        const curVal = sel.value;
        sel.innerHTML = wfs.length
          ? `<option value="">Select a saved workflow…</option>` +
            wfs.map((w) => `<option value="${esc(w.id)}">${esc(w.name)}</option>`).join("")
          : `<option value="">No saved workflows yet — add one in the sidebar</option>`;
        if (curVal && wfById.has(curVal)) sel.value = curVal;
      }
      const list = schRes.schedules || [];
      if (!list.length) {
        box.innerHTML = `<div class="empty-hint">No scheduled routines yet. Save a workflow in the sidebar, then schedule it above.</div>`;
        return;
      }
      box.innerHTML = list
        .map((s) => {
          const wfName = wfById.get(s.routine_id)?.name || s.routine_id || "Workflow";
          const nextTxt = s.next_run_at ? new Date(Number(s.next_run_at) * 1000).toLocaleString() : "—";
          const flags = [
            `every ${Number(s.interval_minutes || 60)}m`,
            s.require_idle ? "idle only" : "any time",
            s.run_on_battery ? "battery ok" : "AC only",
            s.last_status ? `last: ${s.last_status}` : "",
          ].filter(Boolean).join(" • ");
          return `
            <div class="todo-row ${s.enabled ? "" : "done"}">
              <label class="inline-form" style="flex:1;cursor:pointer;min-width:0;">
                <input type="checkbox" class="todo-chk sched-toggle" data-id="${esc(s.id)}" ${s.enabled ? "checked" : ""} aria-label="Enable schedule ${esc(s.name)}" />
                <div style="min-width:0;flex:1;">
                  <strong class="todo-title-text" style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(s.name)}</strong>
                  <div class="attach-meta-sub">${esc(wfName)} • ${esc(flags)} • next: ${esc(nextTxt)}</div>
                </div>
              </label>
              <button type="button" class="tiny-btn danger sched-del" data-id="${esc(s.id)}" data-name="${esc(s.name)}">Delete</button>
            </div>
          `;
        })
        .join("");
      box.querySelectorAll(".sched-toggle").forEach((c) => {
        c.onchange = async () => {
          try {
            await ctx.api(`/api/schedules/${encodeURIComponent(c.dataset.id)}`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ enabled: c.checked }),
            });
            loadSchedules();
          } catch (e) {
            c.checked = !c.checked;
            ctx.toast(e.message || "Could not update schedule.", "err");
          }
        };
      });
      box.querySelectorAll(".sched-del").forEach((b) => {
        b.onclick = async () => {
          const ok = await ctx.confirmDialog("Delete Schedule?", `Remove scheduled routine '${b.dataset.name}'?`);
          if (!ok) return;
          try {
            await ctx.api(`/api/schedules/${encodeURIComponent(b.dataset.id)}`, { method: "DELETE" });
            loadSchedules();
            ctx.toast("Schedule deleted.", "ok");
          } catch (e) {
            ctx.toast(e.message || "Could not delete schedule.", "err");
          }
        };
      });
    } catch (e) {
      box.innerHTML = `<div class="empty-hint">${esc(e.message || "Could not load scheduled routines.")}</div>`;
    }
  }

  async function loadUndoJournal() {
    if (!ctx) return;
    const box = $("#undo-list");
    if (!box) return;
    try {
      const res = await ctx.api("/api/undo");
      const ops = res.operations || [];
      if (!ops.length) {
        box.innerHTML = `<div class="empty-hint">No file operations recorded yet in this workspace.</div>`;
        return;
      }
      box.innerHTML = ops
        .map((op) => {
          const canRevert = Boolean(op.reversible && !op.undone);
          const badge = op.undone ? "Undone" : op.reversible ? "Reversible" : "Not Reversible";
          return `
            <div class="undo-row">
              <div style="min-width:0;flex:1;">
                <strong>[${esc(op.op_type.toUpperCase())}] ${esc(op.detail || op.source_path)}</strong>
                <div class="attach-meta-sub">${esc(op.source_path)}${op.target_path ? ` → ${esc(op.target_path)}` : ""} • ${esc(ctx.formatRelTime(op.created_at))}</div>
              </div>
              <div class="row-actions">
                <span class="canvas-badge">${esc(badge)}</span>
                ${canRevert ? `<button type="button" class="tiny-btn accent host-only-btn undo-rev-btn" data-id="${esc(op.id)}">Undo</button>` : ""}
              </div>
            </div>
          `;
        })
        .join("");
      box.querySelectorAll(".undo-rev-btn").forEach((b) => {
        b.onclick = () => withBusy(b, async () => {
          try {
            const r = await ctx.api(`/api/undo/${encodeURIComponent(b.dataset.id)}/revert`, { method: "POST" });
            ctx.toast(r.message || "File change reverted.", "ok");
            loadUndoJournal();
          } catch (e) {
            ctx.toast(e.message, "err");
          }
        }, "Undoing…");
      });
    } catch (_) {}
  }

  // ── Command Palette Federated Results ──────────────────────────────────────
  function getExtraPaletteItems(query) {
    if (!ctx) return [];
    const q = (query || "").toLowerCase().trim();
    const out = [
      { label: "Toggle Reading Focus Mode", hint: "Alt+F", run: () => toggleFocusMode() },
      { label: "Toggle ARIA Studio Split Pane", hint: "Alt+S", run: () => toggleStudio() },
      { label: "Manage Project Workspaces", hint: "Projects", run: () => openProjectModal() },
      { label: "Open Bookmarks Library", hint: "Library", run: () => { ctx.switchView("memory"); switchLibraryTab("bookmarks"); } },
      { label: "Open Local Knowledge Vault", hint: "Vault", run: () => { ctx.switchView("memory"); switchLibraryTab("vault"); } },
      { label: "Open Local Tasks", hint: "Tasks", run: () => { ctx.switchView("memory"); switchLibraryTab("todos"); } },
      { label: "Open Scheduled Routines", hint: "Schedules", run: () => { ctx.switchView("memory"); switchLibraryTab("schedules"); } },
      { label: "Open Undo Journal", hint: "Undo", run: () => { ctx.switchView("memory"); switchLibraryTab("undo"); } },
      { label: "Data & Backup (Export Workspace)", hint: "Settings", run: () => ctx.switchView("settings", "sec-data") },
      { label: "Keyboard Shortcuts", hint: "Settings", run: () => ctx.switchView("settings", "sec-shortcuts") },
    ];
    for (const p of ctx.state.projects || []) {
      out.push({ label: `Switch Workspace: ${p.name}`, hint: "Project", run: () => setActiveProject(p.id) });
    }
    for (const b of ctx.state.bookmarks || []) {
      out.push({
        label: `Bookmark: ${b.title}`,
        hint: b.kind || "Saved",
        run: () => {
          if (b.conversation_id) ctx.selectConversation(b.conversation_id, true);
          else {
            ctx.switchView("memory");
            switchLibraryTab("bookmarks");
          }
        },
      });
    }
    for (const a of (ctx.state.artifacts || []).slice(0, 12)) {
      out.push({
        label: `Artifact: ${a.name}`,
        hint: "Studio",
        run: () => openPathInStudio(a.file_path, a.name, a.id),
      });
    }
    if (q.length >= 2) {
      clearTimeout(vaultSearchTimer);
      vaultSearchTimer = setTimeout(async () => {
        if ($("#modal-palette")?.classList.contains("hidden")) return;
        const curQ = ($("#palette-input")?.value || "").trim().toLowerCase();
        if (curQ !== q) return;
        try {
          const r = await ctx.api(`/api/vault/search?q=${encodeURIComponent(curQ)}`);
          const hits = (r.results || []).slice(0, 5);
          if (!hits.length || $("#modal-palette")?.classList.contains("hidden")) return;
          const container = $("#palette-results");
          if (!container) return;
          container.querySelectorAll(".palette-vault-hit").forEach((n) => n.remove());
          hits.forEach((doc) => {
            const idx = ctx.state.paletteActions.length;
            const item = {
              label: `Vault: ${doc.file_name} (p.${Number(doc.page_num || 1)})`,
              hint: "Cite Vault",
              run: () => {
                if (!ctx.state.citedVaultDocs.some((d) => d.id === doc.id)) {
                  ctx.state.citedVaultDocs.push({
                    id: doc.id,
                    file_name: doc.file_name,
                    page_num: Number(doc.page_num || 1),
                    file_path: doc.file_path,
                  });
                }
                renderCitedVaultChips();
                ctx.switchView("command");
                $("#command-input")?.focus();
                ctx.toast(`Attached citation: ${doc.file_name}`);
              },
            };
            ctx.state.paletteActions.push(item);
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "palette-item palette-vault-hit";
            btn.dataset.idx = String(idx);
            btn.innerHTML = `<span>${esc(item.label)}</span><span class="rail-item-meta">${esc(item.hint)}</span>`;
            btn.onclick = () => {
              $("#modal-palette")?.classList.add("hidden");
              item.run();
            };
            container.appendChild(btn);
          });
        } catch (_) {}
      }, 140);
    }
    return out.filter((item) => !q || item.label.toLowerCase().includes(q) || String(item.hint || "").toLowerCase().includes(q));
  }

  // ── Event Binding & Initialization ─────────────────────────────────────────
  function bindAtelierEvents() {
    $("#pill-status")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleHardwarePopover();
    });
    $("#btn-focus-mode")?.addEventListener("click", () => toggleFocusMode(null, true));
    $("#btn-studio-toggle")?.addEventListener("click", () => toggleStudio());
    $("#btn-quick-undo")?.addEventListener("click", (ev) => withBusy(ev.currentTarget, async () => {
      let previewLabel = "the latest reversible file change";
      try {
        const journal = await ctx.api("/api/undo");
        const latest = (journal.operations || []).find((op) => op.reversible && !op.undone);
        if (!latest) {
          ctx.toast("Nothing reversible to undo.", "warn");
          return;
        }
        previewLabel = `${String(latest.op_type || "change").toUpperCase()}: ${latest.detail || latest.source_path}`;
      } catch (_) {}
      const ok = await ctx.confirmDialog("Undo Latest File Change?", `Revert ${previewLabel}?`);
      if (!ok) return;
      try {
        const res = await ctx.api("/api/undo/latest/revert", { method: "POST" });
        ctx.toast(res.message || `Reverted ${previewLabel}`, "ok");
        loadUndoJournal();
      } catch (err) {
        ctx.toast(err.message || "Nothing reversible to undo", "warn");
      }
    }));
    $("#btn-studio-close")?.addEventListener("click", () => toggleStudio(false));
    $("#btn-studio-revise")?.addEventListener("click", () => reviseHighlightedStudioSelection());
    const studioBody = $("#studio-body");
    if (studioBody && typeof MutationObserver === "function") {
      new MutationObserver(() => {
        $("#btn-studio-revise")?.classList.toggle("hidden", !$("#studio-editor"));
      }).observe(studioBody, { childList: true });
    }

    $("#topbar-project-select")?.addEventListener("change", (e) => setActiveProject(e.target.value));
    $("#project-filter-select")?.addEventListener("change", (e) => setActiveProject(e.target.value));
    $("#btn-new-project")?.addEventListener("click", openProjectModal);
    $("#btn-proj-modal-close")?.addEventListener("click", () => $("#modal-project")?.classList.add("hidden"));
    $("#btn-proj-clear-active")?.addEventListener("click", async () => {
      await setActiveProject("");
      $("#modal-project")?.classList.add("hidden");
    });
    $("#btn-proj-pick-folder")?.addEventListener("click", async () => {
      try {
        const p = window.pywebview?.api?.pick_folder ? await window.pywebview.api.pick_folder() : "";
        if (p) $("#proj-folder-input").value = p;
      } catch (_) {}
    });
    $("#form-project-create")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const name = ($("#proj-name-input").value || "").trim();
      if (!name) return;
      const btn = e.currentTarget.querySelector('button[type="submit"]');
      return withBusy(btn, async () => {
        try {
          await ctx.api("/api/projects", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name,
              description: $("#proj-desc-input").value || "",
              context_note: $("#proj-note-input").value || "",
              folder_path: $("#proj-folder-input").value || "",
              activate: true,
            }),
          });
          $("#proj-name-input").value = "";
          $("#proj-desc-input").value = "";
          $("#proj-note-input").value = "";
          $("#proj-folder-input").value = "";
          ctx.state._projectInitialized = false;
          await loadProjects();
          $("#modal-project")?.classList.add("hidden");
          ctx.loadConversations();
          ctx.toast(`Workspace "${name}" created.`, "ok");
        } catch (err) {
          ctx.toast(err.message || "Could not create workspace.", "err");
        }
      });
    });

    $("#btn-toggle-archived")?.addEventListener("click", (e) => {
      ctx.state.includeArchived = !ctx.state.includeArchived;
      e.currentTarget.classList.toggle("active-pill", ctx.state.includeArchived);
      ctx.loadConversations();
    });

    const wfSec = $("#workflows-sec");
    if (wfSec && localStorage.getItem("aria_wf_open") === "1") {
      wfSec.classList.remove("collapsed");
      $("#btn-workflows-toggle")?.setAttribute("aria-expanded", "true");
    }
    $("#btn-workflows-toggle")?.addEventListener("click", () => {
      if (!wfSec) return;
      const collapsed = wfSec.classList.toggle("collapsed");
      $("#btn-workflows-toggle")?.setAttribute("aria-expanded", String(!collapsed));
      localStorage.setItem("aria_wf_open", collapsed ? "0" : "1");
    });

    $$(".mode-pill").forEach((b) => (b.onclick = () => setResponseMode(b.dataset.mode)));
    $("#btn-attach-project-ctx")?.addEventListener("click", () => {
      ctx.state.includeProjectContext = !ctx.state.includeProjectContext;
      syncProjectContextBtn();
    });
    $("#btn-cite-vault")?.addEventListener("click", () => {
      ctx.switchView("memory");
      switchLibraryTab("vault");
      $("#vault-search")?.focus();
    });

    $("#btn-composer-plus")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const m = $("#composer-tools-menu");
      if (!m) return;
      const open = m.classList.toggle("hidden") === false;
      e.currentTarget.setAttribute("aria-expanded", String(open));
    });
    $("#btn-menu-attach")?.addEventListener("click", () => {
      closeFloatingMenus();
      $("#btn-attach")?.click();
    });
    $("#btn-menu-voice")?.addEventListener("click", () => {
      closeFloatingMenus();
      $("#btn-voice-mic")?.click();
    });
    $("#btn-menu-cite-vault")?.addEventListener("click", () => {
      closeFloatingMenus();
      $("#btn-cite-vault")?.click();
    });
    $("#btn-menu-web-search")?.addEventListener("click", () => {
      closeFloatingMenus();
      $("#btn-web-search")?.click();
    });
    $("#btn-menu-dry-run")?.addEventListener("click", () => {
      closeFloatingMenus();
      if (!ctx) return;
      ctx.state.dryRunMode = !ctx.state.dryRunMode;
      const deskBtn = $("#btn-dry-run");
      if (deskBtn) {
        deskBtn.setAttribute("aria-pressed", String(ctx.state.dryRunMode));
        deskBtn.classList.toggle("active", ctx.state.dryRunMode);
      }
      ctx.toast(ctx.state.dryRunMode ? "Dry-Run preview enabled." : "Dry-Run preview disabled.", "ok");
    });
    $("#btn-menu-paste")?.addEventListener("click", pasteClipboardIntoComposer);
    $("#btn-menu-vault")?.addEventListener("click", () => {
      closeFloatingMenus();
      ctx.switchView("memory");
      switchLibraryTab("vault");
      $("#vault-search")?.focus();
    });
    $("#btn-menu-project")?.addEventListener("click", () => {
      closeFloatingMenus();
      openProjectModal();
    });

    $("#command-input")?.addEventListener("input", onComposerInput);
    $("#chat-feed")?.addEventListener("scroll", () => {
      saveConvScroll(ctx?.state?.activeConversationId);
      updateJumpLatestBtn();
    });
    $("#btn-jump-latest")?.addEventListener("click", () => {
      const feed = $("#chat-feed");
      if (feed) feed.scrollTo({ top: feed.scrollHeight, behavior: "smooth" });
    });

    $$(".lib-tab").forEach((b) => (b.onclick = () => switchLibraryTab(b.dataset.lib)));
    $("#bookmark-search")?.addEventListener("input", () => {
      clearTimeout(bookmarkSearchTimer);
      bookmarkSearchTimer = setTimeout(loadBookmarks, 160);
    });
    $("#bookmark-kind-filter")?.addEventListener("change", loadBookmarks);
    $("#btn-vault-add-folder")?.addEventListener("click", addVaultFolderFlow);
    $("#vault-search")?.addEventListener("input", () => {
      clearTimeout(vaultSearchTimer);
      vaultSearchTimer = setTimeout(searchVault, 180);
    });
    $("#form-add-todo")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const inp = $("#todo-title-input");
      const title = (inp?.value || "").trim();
      if (!title) return;
      const btn = e.currentTarget.querySelector('button[type="submit"]');
      return withBusy(btn, async () => {
        try {
          await ctx.api("/api/todos", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ title, project_id: ctx.state.activeProjectId || "" }),
          });
          inp.value = "";
          loadTodos();
        } catch (err) {
          ctx.toast(err.message || "Could not add task.", "err");
        }
      });
    });
    $("#btn-refresh-undo")?.addEventListener("click", loadUndoJournal);
    $("#btn-refresh-queue")?.addEventListener("click", loadQueue);
    $("#btn-refresh-schedules")?.addEventListener("click", loadSchedules);
    $("#form-add-schedule")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const routineId = ($("#sched-workflow-select")?.value || "").trim();
      if (!routineId) {
        ctx.toast("Select a saved workflow first.", "warn");
        return;
      }
      const wfLabel = $("#sched-workflow-select")?.selectedOptions?.[0]?.textContent || "Scheduled Routine";
      const name = ($("#sched-name-input")?.value || "").trim() || wfLabel;
      const intervalMinutes = Math.max(1, Number($("#sched-interval-input")?.value || 60));
      const runOnBattery = Boolean($("#sched-battery")?.checked);
      const requireIdle = Boolean($("#sched-idle")?.checked);
      const btn = e.currentTarget.querySelector('button[type="submit"]');
      return withBusy(btn, async () => {
        try {
          await ctx.api("/api/schedules", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              routine_id: routineId,
              name,
              interval_minutes: intervalMinutes,
              run_on_battery: runOnBattery,
              require_idle: requireIdle,
              enabled: true,
            }),
          });
          if ($("#sched-name-input")) $("#sched-name-input").value = "";
          ctx.toast("Scheduled routine created.", "ok");
          loadSchedules();
        } catch (err) {
          ctx.toast(err.message || "Could not create schedule.", "err");
        }
      });
    });
    $("#set-motion")?.addEventListener("change", async (e) => {
      if (ctx) ctx.state._userSetMotion = Date.now();
      applyMotionMode(e.target.value);
      await ctx.saveSettingsPatch({ motion_mode: e.target.value });
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".conv-context-menu") && !e.target.closest(".conv-more-btn") && !e.target.closest(".composer-plus-wrap")) {
        closeFloatingMenus();
      }
      if (!e.target.closest(".status-popover-wrap")) {
        toggleHardwarePopover(false);
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.altKey && e.key.toLowerCase() === "s") {
        e.preventDefault();
        toggleStudio();
      } else if (e.altKey && e.key.toLowerCase() === "f") {
        e.preventDefault();
        toggleFocusMode(null, true);
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "n") {
        e.preventDefault();
        ctx?.createNewChat();
      }
    });

    initStudioResizer();
  }

  async function openMarkdownInStudio(markdown, title = "Draft Response", onApply = null) {
    if (!(await confirmDiscardStudioIfDirty())) return;
    studioDirty = false;
    const cleanTitle = title || "Draft Response";
    studioState = {
      open: true,
      mode: "markdown",
      title: cleanTitle,
      path: "",
      artifactId: "",
      component: null,
      code: String(markdown || ""),
      lang: "markdown",
      onApply: typeof onApply === "function" ? onApply : null,
      slideNumber: null,
      sectionTitle: "",
    };
    if (ctx && ctx.state.view !== "command") ctx.switchView("command");
    toggleStudio(true, { skipDirtyCheck: true });
    _resetStudioHeader({ badge: "MARKDOWN", title: cleanTitle, canSave: false, canBookmark: true });
    const body = $("#studio-body");
    if (!body) return;
    const lines = studioState.code.split("\n").length;
    body.innerHTML =
      `<textarea id="studio-editor" class="studio-editor" spellcheck="true" aria-label="Studio markdown editor">${esc(studioState.code)}</textarea>` +
      `<div class="studio-meta-bar"><span>Highlight any paragraph &amp; click Revise Selection (${lines} lines)</span><span id="studio-char-count">${studioState.code.length} chars</span>` +
      `<div style="display:flex;gap:6px"><button type="button" class="tiny-btn act-studio-copy">Copy</button>` +
      `${studioState.onApply ? `<button type="button" class="tiny-btn accent act-studio-apply">Apply Draft</button>` : ""}</div></div>`;
    const ta = $("#studio-editor");
    if (ta) {
      ta.oninput = () => {
        studioDirty = ta.value !== studioState.code;
        const cc = $("#studio-char-count");
        if (cc) cc.textContent = `${ta.value.length} chars${studioDirty ? " • Unsaved" : ""}`;
      };
    }
    const bmBtn = $("#btn-studio-bookmark");
    if (bmBtn) {
      bmBtn.onclick = () => {
        const val = $("#studio-editor")?.value ?? studioState.code;
        return saveBookmark({ title: cleanTitle, content: val, kind: "answer" });
      };
    }
    $("#btn-studio-revise")?.classList.remove("hidden");
    body.querySelector(".act-studio-copy")?.addEventListener("click", () => {
      const val = $("#studio-editor")?.value ?? studioState.code;
      copyTextSafe(val, "Copied text from Studio.");
    });
    body.querySelector(".act-studio-apply")?.addEventListener("click", (ev) => withBusy(ev.currentTarget, async () => {
      const val = $("#studio-editor")?.value ?? studioState.code;
      studioState.code = val;
      if (studioState.path) {
        try {
          const sv = await ctx.api("/api/artifacts/save_text", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: studioState.path, content: val }),
          });
          studioDirty = false;
          const cc = $("#studio-char-count");
          if (cc) cc.textContent = `${val.length} chars`;
          studioState.onApply?.(val);
          ctx?.toast?.(`Saved changes (${sv.size} bytes) to disk.`, "ok");
        } catch (e) {
          ctx?.toast?.(e.message || "Could not save file.", "err");
        }
      } else {
        studioDirty = false;
        const cc = $("#studio-char-count");
        if (cc) cc.textContent = `${val.length} chars • Preview only`;
        studioState.onApply?.(val);
        ctx?.toast?.("Updated preview only — export or bookmark to keep changes.", "warn");
      }
    }));
  }

  async function reviseHighlightedStudioSelection() {
    if (!ctx) return;
    const ta = $("#studio-editor");
    if (!ta) {
      ctx.toast("Open an editable text, code, or markdown buffer in Studio first.", "err");
      return;
    }
    const fullText = ta.value || "";
    let start = typeof ta.selectionStart === "number" ? ta.selectionStart : 0;
    let end = typeof ta.selectionEnd === "number" ? ta.selectionEnd : 0;
    if (start === end) {
      if (!fullText.trim()) {
        ctx.toast("Nothing in the editor to revise.", "err");
        return;
      }
      // Mobile/no-selection fallback: isolate the paragraph surrounding the cursor (or entire short snippet)
      if (fullText.length <= 1200) {
        start = 0;
        end = fullText.length;
      } else {
        const pStart = fullText.lastIndexOf("\n\n", Math.max(0, start - 1));
        const pEnd = fullText.indexOf("\n\n", start);
        start = pStart >= 0 ? pStart + 2 : 0;
        end = pEnd >= 0 ? pEnd : fullText.length;
      }
    }
    const selection = fullText.slice(start, end);
    if (!selection.trim()) {
      ctx.toast("Select a non-empty paragraph, equation, or code block to revise.", "err");
      return;
    }
    const dlg = await ctx.promptInputDialog({
      title: `Revise Selection (${selection.length} chars)`,
      label1: "Instruction (e.g., simplify math, fix bug, make concise)",
      val1: "",
    });
    const instruction = (dlg?.val1 || "").trim();
    if (!instruction) return;
    const btn = $("#btn-studio-revise");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Revising…";
    }
    try {
      const res = await ctx.api("/api/studio/revise_selection", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          selection,
          before_context: fullText.slice(Math.max(0, start - 500), start),
          after_context: fullText.slice(end, Math.min(fullText.length, end + 500)),
          instruction,
          file_path: studioState.path || "",
          slide_number: studioState.slideNumber || undefined,
          section_title: studioState.sectionTitle || "",
          title: studioState.title || "",
        }),
      });
      const revised = typeof res.revised_text === "string" && res.revised_text
        ? res.revised_text
        : (typeof res.output === "string" ? res.output : "");
      if (!revised) {
        ctx.toast(res.error || "Could not revise selection.", "err");
        return;
      }
      ta.value = fullText.slice(0, start) + revised + fullText.slice(end);
      studioState.code = ta.value;
      const cc = $("#studio-char-count");
      ta.focus();
      ta.setSelectionRange(start, start + revised.length);
      if (studioState.path) {
        studioDirty = true;
        if (cc) cc.textContent = `${ta.value.length} chars • Unsaved`;
        $("#btn-studio-save")?.classList.remove("hidden");
        studioState.onApply?.(ta.value);
        ctx.toast("Revised selected text — click Save to write to disk.", "ok");
      } else {
        studioDirty = true;
        if (cc) cc.textContent = `${ta.value.length} chars • Preview only`;
        studioState.onApply?.(ta.value);
        ctx.toast("Updated preview only — export or bookmark to keep changes.", "warn");
      }
    } catch (e) {
      ctx.toast(e.message || "Revision failed.", "err");
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Revise";
      }
    }
  }

  function renderTaskGraphChecklist(container, taskId, subgoals) {
    if (!container) return;
    const list = Array.isArray(subgoals) ? subgoals : [];
    if (!list.length) {
      container.innerHTML = "";
      container.classList.add("hidden");
      return;
    }
    container.classList.remove("hidden");
    container.innerHTML = list
      .map((sg, idx) => {
        const st = String(sg.status || "pending").toLowerCase();
        const mark = st === "completed" ? "☑" : st === "failed" ? "⚠" : st === "running" ? "⟳" : "☐";
        const canRetry = Boolean(taskId) && (st === "failed" || st === "completed" || st === "pending");
        return (
          `<div class="task-graph-item status-${esc(st)}" data-step-id="${esc(sg.id || idx + 1)}">` +
          `<span class="tg-check" aria-hidden="true">${mark}</span>` +
          `<div class="tg-main">` +
          `<div class="tg-obj">${esc(sg.objective || `Step ${idx + 1}`)}</div>` +
          `<div class="tg-meta"><span>${esc(sg.domain || "general")}</span>${sg.artifact_path ? `<span>• ${esc(String(sg.artifact_path).split(/[\\/]/).pop())}</span>` : ""}${sg.error ? `<span class="tg-err">• ${esc(sg.error)}</span>` : ""}</div>` +
          `</div>` +
          (canRetry ? `<button type="button" class="tiny-btn step-retry-btn" data-step-id="${esc(sg.id || "")}" data-obj="${esc(sg.objective || "")}" title="Retry or tweak just this step">Retry Step</button>` : "") +
          `</div>`
        );
      })
      .join("");
    container.querySelectorAll(".step-retry-btn").forEach((b) => {
      b.onclick = async () => {
        const sid = b.dataset.stepId;
        const curObj = b.dataset.obj || "";
        const dlg = await ctx?.promptInputDialog?.({
          title: `Retry Sub-Goal (${sid})`,
          label1: "Objective (edit if needed)",
          val1: curObj,
        });
        if (!dlg || !dlg.val1?.trim()) return;
        b.disabled = true;
        b.textContent = "Retrying…";
        try {
          const res = await ctx.api(`/api/tasks/${encodeURIComponent(taskId)}/retry_step`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ step_id: sid, edited_objective: dlg.val1.trim() }),
          });
          if (Array.isArray(res.task_graph)) {
            renderTaskGraphChecklist(container, taskId, res.task_graph);
          }
          ctx?.toast?.(res.success ? "Sub-goal step succeeded." : (res.error || "Sub-goal retry finished with issues."), res.success ? "ok" : "err");
          if (res.success && ctx?.state?.activeConversationId) {
            ctx.loadConversations?.();
          }
        } catch (err) {
          ctx?.toast?.(err.message || "Retry failed", "err");
          b.disabled = false;
          b.textContent = "Retry Step";
        }
      };
    });
  }

  function renderDisambiguationCard(card, pendingClarification) {
    card.querySelector(".disambiguation-card")?.remove();
    if (!pendingClarification || !Array.isArray(pendingClarification.choices) || !pendingClarification.choices.length) return;
    const box = document.createElement("div");
    box.className = "disambiguation-card";
    box.innerHTML =
      `<div class="disambig-title">${esc(pendingClarification.question || "Choose the intended target:")}</div>` +
      `<div class="disambig-chips">` +
      pendingClarification.choices
        .map((c, idx) => {
          const label = String(c?.label || c?.name || c?.value || `Option ${idx + 1}`);
          const detail = String(c?.detail || "");
          return (
            `<button type="button" class="quick-pick-chip" data-idx="${idx}">` +
            `<span>${esc(label)}</span>` +
            (detail ? `<small>${esc(detail)}</small>` : "") +
            `</button>`
          );
        })
        .join("") +
      `</div>`;
    box.querySelectorAll(".quick-pick-chip").forEach((b) => {
      b.onclick = () => {
        const choice = pendingClarification.choices[Number(b.dataset.idx)];
        if (!choice || !ctx) return;
        if (ctx.state?.isExecuting) {
          ctx.toast("Wait for the current task to finish first.", "err");
          return;
        }
        const nextCmd =
          choice.command ||
          (pendingClarification.base_command
            ? `${pendingClarification.base_command} (use exact target: ${choice.value || choice.label})`
            : String(choice.value || choice.label || ""));
        box.querySelectorAll("button").forEach((btn) => (btn.disabled = true));
        b.classList.add("selected");
        ctx.executeCommand(nextCmd);
      };
    });
    const actionBar = card.querySelector(".msg-action-bar");
    if (actionBar) card.insertBefore(box, actionBar);
    else card.appendChild(box);
  }

  function renderContextualActionChips(card, actionChips, rawMarkdown, richOpts = {}) {
    card.querySelector(".contextual-action-chips")?.remove();
    const chips = Array.isArray(actionChips) ? actionChips.filter(Boolean) : [];
    if (!chips.length) return;
    const strip = document.createElement("div");
    strip.className = "contextual-action-chips";
    strip.setAttribute("aria-label", "Suggested follow-up actions");
    strip.innerHTML = chips
      .slice(0, 4)
      .map((c, idx) => `<button type="button" class="ctx-chip" data-idx="${idx}" title="${esc(c.hint || c.label || "")}">${esc(c.label || "Action")}</button>`)
      .join("");
    strip.querySelectorAll(".ctx-chip").forEach((b) => {
      b.onclick = () => {
        const c = chips[Number(b.dataset.idx)];
        if (!c || !ctx) return;
        const action = String(c.action || "");
        if (action === "run_code") {
          const runBtn = card.querySelector(".run-code-btn");
          if (runBtn) {
            runBtn.click();
            return;
          }
          if (ctx.runCodeSnippet && (c.code || rawMarkdown)) {
            if (c.code) {
              ctx.runCodeSnippet(c.code, c.language || "python", null);
              return;
            }
            const m = String(rawMarkdown).match(/```([a-zA-Z0-9_+#-]*)\n([\s\S]*?)```/);
            if (m) {
              ctx.runCodeSnippet(m[2], m[1] || "python", null);
              return;
            }
          }
        }
        if (action === "edit_studio" || action === "open_studio_markdown") {
          openMarkdownInStudio(rawMarkdown, richOpts.command || "Response Draft", (revised) => {
            const bodyEl = card.querySelector(".msg-body");
            if (bodyEl && window.AriaMarkdown?.renderInto) {
              window.AriaMarkdown.renderInto(bodyEl, revised, { streaming: false });
            }
          });
          return;
        }
        const followCmd = c.command || c.prompt;
        if (followCmd) {
          if (ctx.state?.isExecuting) {
            ctx.toast("A task is already running.", "err");
            return;
          }
          ctx.executeCommand(followCmd, { attachments: richOpts.attachments || [] });
        }
      };
    });
    card.appendChild(strip);
  }

  const _baseDecorateAssistantMessage = decorateAssistantMessage;
  decorateAssistantMessage = function (card, rawMarkdown, richOpts = {}) {
    _baseDecorateAssistantMessage(card, rawMarkdown, richOpts);
    if (Array.isArray(richOpts.taskGraph) && richOpts.taskGraph.length) {
      let tgWrap = card.querySelector(".msg-task-graph-slot");
      if (!tgWrap) {
        tgWrap = document.createElement("div");
        tgWrap.className = "msg-task-graph-slot task-graph-list";
        const body = card.querySelector(".msg-body");
        if (body && body.nextSibling) card.insertBefore(tgWrap, body.nextSibling);
        else card.appendChild(tgWrap);
      }
      renderTaskGraphChecklist(tgWrap, richOpts.taskId || "", richOpts.taskGraph);
    }
    if (richOpts.pendingClarification) {
      renderDisambiguationCard(card, richOpts.pendingClarification);
    }
    if (Array.isArray(richOpts.actionChips) && richOpts.actionChips.length) {
      renderContextualActionChips(card, richOpts.actionChips, rawMarkdown, richOpts);
    }
  };

  function init(appCtx) {
    ctx = appCtx;
    window.openComponentInStudio = openComponentInStudio;
    window.openCodeInStudio = openCodeInStudio;
    window.openMarkdownInStudio = openMarkdownInStudio;
    window.openPathInStudio = openPathInStudio;
    applyMotionMode(localStorage.getItem("aria_motion_mode") || "full");
    bindAtelierEvents();
    syncSliders();
    window.addEventListener("resize", syncSliders);
    loadProjects();
    loadBookmarks();
  }

  function togglePalette(forceVal = null) {
    const modal = $("#modal-palette");
    if (!modal) return false;
    const isOpen = !modal.classList.contains("hidden");
    const next = forceVal === null ? !isOpen : Boolean(forceVal);
    if (next) {
      if (ctx?.openPalette) ctx.openPalette();
      else modal.classList.remove("hidden");
    } else {
      modal.classList.add("hidden");
    }
    return next;
  }

  function handleEscapeOverlay() {
    if (activeMenuEl) {
      closeFloatingMenus();
      return true;
    }
    const tools = $("#composer-tools-menu");
    if (tools && !tools.classList.contains("hidden")) {
      closeFloatingMenus();
      return true;
    }
    const hwPop = $("#hardware-popover");
    if (hwPop && !hwPop.classList.contains("hidden")) {
      toggleHardwarePopover(false);
      return true;
    }
    const projModal = $("#modal-project");
    if (projModal && !projModal.classList.contains("hidden")) {
      projModal.classList.add("hidden");
      return true;
    }
    if (studioState.open) {
      toggleStudio(false);
      return true;
    }
    return false;
  }

  window.AriaAtelier = {
    init,
    applyMotionMode,
    toggleFocusMode,
    toggleStudio,
    togglePalette,
    handleEscapeOverlay,
    setResponseMode,
    syncSliders,
    loadProjects,
    refreshWelcome,
    renderGroupedConversations,
    refreshTimeline,
    saveConvScroll,
    restoreConvScroll,
    restoreDraftForConv,
    clearDraftForConv,
    renderCitedVaultChips,
    attachUserMessageUI,
    decorateAssistantMessage,
    renderTaskGraphChecklist,
    switchLibraryTab,
    loadQueue,
    openArtifactInStudio: (art) => openPathInStudio(art.file_path, art.name, art.id),
    openComponentInStudio,
    openCodeInStudio,
    openMarkdownInStudio,
    getExtraPaletteItems,
  };
})();

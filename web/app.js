/* ARIA Flagship Desktop Controller — 100% Local Offline Loopback SPA */
"use strict";

(() => {
  const state = {
    theme: "obsidian",
    view: "command",
    settingsSec: "sec-general",
    isExecuting: false,
    isPaused: false,
    isRecording: false,
    attachments: [],
    promptHistory: [],
    historyIndex: -1,
    activeEventSource: null,
    logsEventSource: null,
    activePermId: null,
    taskStartTs: 0,
    timerHandle: null,
    statusTimer: null,
    diagTimer: null,
    previewPath: "",
    workflows: [],
    tasks: [],
    artifacts: [],
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  // ── Security-First Escaping & Clean Markdown Renderer ──────────────────────
  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function inlineMd(text) {
    return esc(text)
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/\*(.+?)\*/g, "<em>$1</em>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
  }

  function renderMarkdown(raw) {
    const src = String(raw || "");
    const blocks = src.split(/(```[\s\S]*?```)/g);
    let html = "";
    for (const part of blocks) {
      if (part.startsWith("```") && part.endsWith("```")) {
        const inner = part.slice(3, -3);
        const nl = inner.indexOf("\n");
        const lang = nl >= 0 ? inner.slice(0, nl).trim() || "text" : "text";
        const code = nl >= 0 ? inner.slice(nl + 1) : inner;
        html += `<div class="code-block-wrap"><div class="code-block-head"><span>${esc(lang)}</span><button type="button" class="tiny-btn copy-code-btn">Copy</button></div><pre><code>${esc(code)}</code></pre></div>`;
        continue;
      }

      const lines = part.split(/\r?\n/);
      let i = 0;
      while (i < lines.length) {
        const ln = lines[i].trim();
        if (!ln) { i++; continue; }

        // Markdown Table
        if (ln.startsWith("|") && ln.endsWith("|") && i + 1 < lines.length && lines[i + 1].includes("---")) {
          const rows = [];
          while (i < lines.length && lines[i].trim().startsWith("|")) {
            const cells = lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
            rows.push(cells);
            i++;
          }
          if (rows.length >= 2) {
            html += `<table class="msg-table"><thead><tr>${rows[0].map((c) => `<th>${inlineMd(c)}</th>`).join("")}</tr></thead><tbody>`;
            for (let r = 2; r < rows.length; r++) {
              html += `<tr>${rows[r].map((c) => `<td>${inlineMd(c)}</td>`).join("")}</tr>`;
            }
            html += `</tbody></table>`;
            continue;
          }
        }

        if (ln.startsWith("### ")) { html += `<h3>${inlineMd(ln.slice(4))}</h3>`; i++; }
        else if (ln.startsWith("## ")) { html += `<h2>${inlineMd(ln.slice(3))}</h2>`; i++; }
        else if (ln.startsWith("# ")) { html += `<h1>${inlineMd(ln.slice(2))}</h1>`; i++; }
        else if (ln.startsWith("- ") || ln.startsWith("* ")) {
          html += "<ul>";
          while (i < lines.length && (lines[i].trim().startsWith("- ") || lines[i].trim().startsWith("* "))) {
            html += `<li>${inlineMd(lines[i].trim().slice(2))}</li>`;
            i++;
          }
          html += "</ul>";
        } else if (/^\d+\.\s+/.test(ln)) {
          html += "<ol>";
          while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
            html += `<li>${inlineMd(lines[i].trim().replace(/^\d+\.\s+/, ""))}</li>`;
            i++;
          }
          html += "</ol>";
        } else {
          html += `<p>${inlineMd(ln)}</p>`;
          i++;
        }
      }
    }
    return html || "<p></p>";
  }

  // ── Network Helpers & Toast ────────────────────────────────────────────────
  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) {
      throw new Error(data.error || data.message || `HTTP ${res.status}`);
    }
    return data;
  }

  function toast(msg, kind = "ok") {
    const box = document.createElement("div");
    box.className = `toast ${kind}`;
    box.textContent = msg;
    $("#toast-region").appendChild(box);
    setTimeout(() => box.remove(), 3400);
  }

  let _confirmResolver = null;
  function confirmDialog(title, message) {
    $("#confirm-title").textContent = title;
    $("#confirm-message").textContent = message;
    $("#modal-confirm").classList.remove("hidden");
    return new Promise((resolve) => {
      _confirmResolver = resolve;
    });
  }

  function resolveConfirm(val) {
    $("#modal-confirm").classList.add("hidden");
    if (_confirmResolver) {
      _confirmResolver(val);
      _confirmResolver = null;
    }
  }

  // ── Theme & Navigation ─────────────────────────────────────────────────────
  function applyTheme(theme) {
    state.theme = theme === "ivory" ? "ivory" : "obsidian";
    document.documentElement.setAttribute("data-theme", state.theme);
    const sel = $("#set-theme");
    if (sel) sel.value = state.theme;
  }

  function switchView(view) {
    state.view = view;
    $$(".nav-tab").forEach((b) => {
      const act = b.dataset.view === view;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    $$(".view-panel").forEach((p) => p.classList.toggle("active", p.id === `view-${view}`));
    if (view === "artifacts") loadArtifacts();
    else if (view === "memory") loadMemories();
    else if (view === "settings") refreshCurrentSettingsTab();
  }

  function switchSettingsSection(secId) {
    state.settingsSec = secId;
    $$(".subnav-btn").forEach((b) => b.classList.toggle("active", b.dataset.sec === secId));
    $$(".setting-section").forEach((s) => s.classList.toggle("active", s.id === secId));
    refreshCurrentSettingsTab();
  }

  function refreshCurrentSettingsTab() {
    loadSettings();
    if (state.settingsSec === "sec-storage") loadStorage();
    else if (state.settingsSec === "sec-diagnostics") loadDiagnostics();
    else if (state.settingsSec === "sec-audit") loadAudit();
    else if (state.settingsSec === "sec-voice") loadVoiceSection();
    else if (state.settingsSec === "sec-models") loadModelsSection();
    else if (state.settingsSec === "sec-logs") connectLogStream();
  }

  // ── Status & Diagnostics Polling (Zero Idle Overhead When Hidden) ──────────
  async function refreshStatus() {
    try {
      const s = await api("/api/status");
      $("#status-dot").className = "dot " + (s.is_executing ? "running" : s.ollama_online ? "online" : "");
      $("#status-model").textContent = s.current_model || "offline";
      $("#status-profile").textContent = (s.effective_profile || s.profile || "balanced").replace(/^./, (c) => c.toUpperCase());
      const tps = s.stats?.last_tokens_per_sec || s.stats?.avg_tokens_per_sec || 0;
      $("#status-tps").textContent = tps ? `${tps} tok/s` : (s.ollama_online ? "Ready" : "Ollama Off");

      const eff = s.effective_profile || s.profile || "balanced";
      $$(".prof-btn").forEach((b) => b.classList.toggle("active", b.dataset.prof === eff));
      if (s.theme && s.theme !== state.theme) applyTheme(s.theme);

      const banner = $("#profile-adaptation-banner");
      if (banner) {
        banner.textContent = `Active Mode: ${eff.toUpperCase()} (${s.adaptation_reason || "Normal headroom"}) — Configured Model: ${s.current_model}`;
      }
      return s;
    } catch (_) {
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

  // ── Command Feed & Attachments ─────────────────────────────────────────────
  function renderAttachments() {
    const tray = $("#attachments-tray");
    if (!state.attachments.length) {
      tray.classList.add("hidden");
      tray.innerHTML = "";
      return;
    }
    tray.classList.remove("hidden");
    tray.innerHTML = state.attachments
      .map((a, idx) => `<span class="attach-chip"><span>${esc(a.name)}</span><button type="button" data-idx="${idx}" title="Remove">✕</button></span>`)
      .join("");
    tray.querySelectorAll("button").forEach((btn) => {
      btn.onclick = () => {
        state.attachments.splice(Number(btn.dataset.idx), 1);
        renderAttachments();
      };
    });
  }

  window.ariaHandleNativeDrop = function (paths) {
    if (!Array.isArray(paths)) return;
    for (const p of paths) {
      const name = String(p).split(/[\\/]/).pop() || String(p);
      if (!state.attachments.some((a) => a.path === p)) {
        state.attachments.push({ name, path: String(p) });
      }
    }
    renderAttachments();
    toast(`Attached ${paths.length} local file(s).`);
  };

  async function uploadBrowserFiles(fileList) {
    if (!fileList || !fileList.length) return;
    const fd = new FormData();
    for (const f of fileList) fd.append("files", f);
    try {
      const res = await api("/api/attachments", { method: "POST", body: fd });
      for (const f of res.files || []) state.attachments.push(f);
      renderAttachments();
      toast(`Attached ${res.files.length} file(s).`);
    } catch (e) {
      toast(`Attachment upload failed: ${e.message}`, "err");
    }
  }

  function appendMessage(role, content, meta = "", artifacts = []) {
    $("#empty-welcome").classList.add("hidden");
    const list = $("#messages-list");
    const card = document.createElement("div");
    card.className = `msg-card ${role}`;

    const head = `<div class="msg-meta"><strong>${role === "user" ? "YOU" : "ARIA"}</strong><span>${esc(meta)}</span></div>`;
    const bodyHtml = role === "user" ? `<div class="msg-body"><p>${esc(content)}</p></div>` : `<div class="msg-body">${renderMarkdown(content)}</div>`;

    let artHtml = "";
    if (Array.isArray(artifacts) && artifacts.length) {
      artHtml = `<div class="msg-artifacts-strip">` +
        artifacts.map((a) => `<div class="art-chip"><span>${esc(a.name || "Artifact")}</span><button type="button" class="tiny-btn art-open-inline" data-path="${esc(a.file_path)}">Open</button><button type="button" class="tiny-btn art-reveal-inline" data-path="${esc(a.file_path)}">Folder</button></div>`).join("") +
        `</div>`;
    }

    card.innerHTML = head + bodyHtml + artHtml;
    card.querySelectorAll(".copy-code-btn").forEach((btn) => {
      btn.onclick = () => {
        const txt = btn.closest(".code-block-wrap").querySelector("code").textContent;
        navigator.clipboard?.writeText(txt);
        btn.textContent = "Copied";
        setTimeout(() => (btn.textContent = "Copy"), 1500);
      };
    });
    card.querySelectorAll(".art-open-inline").forEach((b) => {
      b.onclick = () => openArtifactOnDisk(b.dataset.path);
    });
    card.querySelectorAll(".art-reveal-inline").forEach((b) => {
      b.onclick = () => revealArtifactOnDisk(b.dataset.path);
    });

    list.appendChild(card);
    const feed = $("#chat-feed");
    feed.scrollTop = feed.scrollHeight;
  }

  // ── Task Execution, Inspector Timeline & HITL Approval ─────────────────────
  function setExecutionUI(running, badgeText = "IDLE", badgeClass = "idle") {
    state.isExecuting = running;
    $("#btn-send").classList.toggle("hidden", running);
    $("#running-controls").classList.toggle("hidden", !running);
    const badge = $("#insp-state-badge");
    badge.textContent = badgeText;
    badge.className = `state-badge ${badgeClass}`;

    if (running) {
      state.taskStartTs = Date.now();
      clearInterval(state.timerHandle);
      state.timerHandle = setInterval(() => {
        $("#insp-timer").textContent = `${((Date.now() - state.taskStartTs) / 1000).toFixed(1)}s`;
      }, 200);
    } else {
      clearInterval(state.timerHandle);
    }
  }

  function resetInspector() {
    $("#insp-plan-block").classList.add("hidden");
    $("#insp-plan-list").innerHTML = "";
    $("#insp-steps-list").innerHTML = "";
    $("#insp-verify-block").classList.add("hidden");
    $("#insp-verify-checks").innerHTML = "";
    $("#insp-timer").textContent = "0.0s";
  }

  function addStepCard(stepNum, tool, statusClass, detail) {
    const container = $("#insp-steps-list");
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

  async function executeCommand(explicitText = null) {
    if (state.isExecuting) return;
    const inputEl = $("#command-input");
    const cmd = (explicitText !== null ? explicitText : inputEl.value).trim();
    if (!cmd) return;

    switchView("command");
    if (explicitText === null) {
      state.promptHistory.unshift(cmd);
      state.historyIndex = -1;
      inputEl.value = "";
      inputEl.style.height = "auto";
    }

    const atts = [...state.attachments];
    state.attachments = [];
    renderAttachments();

    const attLabel = atts.length ? `📎 ${atts.map((a) => a.name).join(", ")}` : "";
    appendMessage("user", cmd, attLabel);
    resetInspector();
    setExecutionUI(true, "RUNNING", "running");

    try {
      const start = await api("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ command: cmd, attachments: atts }),
      });

      if (state.activeEventSource) state.activeEventSource.close();
      const es = new EventSource(`/api/task_stream/${start.task_id}`);
      state.activeEventSource = es;

      let latestFinalAnswer = "";
      let latestArtifacts = [];
      let completed = false;

      es.onmessage = (ev) => {
        let evt;
        try { evt = JSON.parse(ev.data); } catch (_) { return; }

        if (evt.type === "plan_ready" && Array.isArray(evt.steps) && evt.steps.length) {
          $("#insp-plan-block").classList.remove("hidden");
          $("#insp-plan-list").innerHTML = evt.steps.map((s) => `<li><strong>${esc(s.tool || "step")}:</strong> ${esc(s.title)}</li>`).join("");
        } else if (evt.type === "tool_call") {
          addStepCard(evt.step, evt.tool, "active", JSON.stringify(evt.params || {}).slice(0, 180));
        } else if (evt.type === "step_progress") {
          const last = $("#insp-steps-list").lastElementChild;
          if (last) last.querySelector(".step-out").textContent = evt.message || "";
        } else if (evt.type === "tool_result") {
          addStepCard(
            evt.step,
            evt.tool,
            evt.success ? "ok" : "err",
            evt.success ? `${evt.output || "OK"} (${evt.duration_ms || 0} ms)` : `ERROR: ${evt.error}`
          );
        } else if (evt.type === "recovery_attempt") {
          const note = document.createElement("div");
          note.className = "step-card active";
          note.innerHTML = `<div class="step-head"><span>Recovery</span><span>↻</span></div><div class="step-out">${esc(evt.note || "")}</div>`;
          $("#insp-steps-list").appendChild(note);
        } else if (evt.type === "permission_request") {
          state.activePermId = evt.id;
          $("#perm-risk-badge").textContent = `${String(evt.risk_level || "high").toUpperCase()} RISK`;
          $("#perm-title").textContent = evt.title || "Approval Required";
          $("#perm-message").textContent = evt.message || "";
          $("#modal-permission").classList.remove("hidden");
          setExecutionUI(true, "APPROVAL", "waiting");
        } else if (evt.type === "permission_resolved") {
          $("#modal-permission").classList.add("hidden");
          state.activePermId = null;
          setExecutionUI(true, "RUNNING", "running");
        } else if (evt.type === "execution_paused") {
          state.isPaused = true;
          $("#btn-pause").classList.add("hidden");
          $("#btn-resume").classList.remove("hidden");
          setExecutionUI(true, evt.takeover ? "TAKEOVER" : "PAUSED", "paused");
        } else if (evt.type === "execution_resumed") {
          state.isPaused = false;
          $("#btn-pause").classList.remove("hidden");
          $("#btn-resume").classList.add("hidden");
          setExecutionUI(true, "RUNNING", "running");
        } else if (evt.type === "verification_result") {
          $("#insp-verify-block").classList.remove("hidden");
          $("#insp-verify-summary").textContent = evt.summary || "";
          $("#insp-verify-checks").innerHTML = (evt.checks || [])
            .map((c) => `<li>${c.passed ? "✓" : "✗"} <strong>${esc(c.target)}</strong>: ${esc(c.detail)}</li>`)
            .join("");
        } else if (evt.type === "final_answer") {
          latestFinalAnswer = evt.content || "";
          latestArtifacts = evt.artifacts || [];
        } else if (evt.type === "complete" || evt.type === "task_cancelled") {
          completed = true;
          es.close();
          state.activeEventSource = null;
          $("#modal-permission").classList.add("hidden");
          $("#btn-pause").classList.remove("hidden");
          $("#btn-resume").classList.add("hidden");

          const out = evt.final_output || latestFinalAnswer || evt.message || "Completed.";
          const arts = evt.artifacts || latestArtifacts || [];
          const dur = evt.duration_ms ? `${(evt.duration_ms / 1000).toFixed(1)}s` : "";
          appendMessage("assistant", out, `${start.model} • ${dur}`, arts);

          if (evt.cancelled) setExecutionUI(false, "CANCELLED", "failed");
          else if (evt.success) setExecutionUI(false, "VERIFIED", "completed");
          else setExecutionUI(false, "FAILED", "failed");

          loadTaskHistory();
          loadArtifactsCount();
          refreshStatus();
        }
      };

      es.onerror = () => {
        if (!completed) {
          es.close();
          state.activeEventSource = null;
          setExecutionUI(false, "DISCONNECTED", "failed");
        }
      };
    } catch (e) {
      setExecutionUI(false, "ERROR", "failed");
      appendMessage("assistant", `Could not start task: ${e.message}`, "Error");
      toast(e.message, "err");
    }
  }

  // ── History, Workflows & Artifacts ─────────────────────────────────────────
  async function loadTaskHistory() {
    try {
      const data = await api("/api/tasks");
      state.tasks = data.tasks || [];
      const el = $("#tasks-history-list");
      if (!state.tasks.length) {
        el.innerHTML = `<div class="empty-hint">No tasks recorded yet.</div>`;
        return;
      }
      el.innerHTML = state.tasks
        .map((t) => `<button type="button" class="rail-item" data-cmd="${esc(t.command)}" title="${esc(t.command)}"><span class="rail-item-title">${esc(t.command)}</span><span class="rail-item-meta">${esc(t.status === "completed" ? "✓" : t.status === "failed" ? "✗" : "•")}</span></button>`)
        .join("");
      el.querySelectorAll(".rail-item").forEach((btn) => {
        btn.onclick = () => {
          $("#command-input").value = btn.dataset.cmd;
          switchView("command");
          $("#command-input").focus();
        };
      });
    } catch (_) {}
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
        .map((w) => `<div class="rail-item"><button type="button" class="rail-item-title run-wf" style="background:none;border:none;color:inherit;text-align:left;cursor:pointer" data-cmd="${esc(w.command_template)}" title="${esc(w.description || w.command_template)}">${esc(w.name)}</button><button type="button" class="tiny-btn del-wf" data-id="${esc(w.id)}" title="Delete">✕</button></div>`)
        .join("");
      el.querySelectorAll(".run-wf").forEach((b) => {
        b.onclick = () => executeCommand(b.dataset.cmd);
      });
      el.querySelectorAll(".del-wf").forEach((b) => {
        b.onclick = async () => {
          await api(`/api/workflows/${b.dataset.id}`, { method: "DELETE" });
          loadWorkflows();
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

  async function loadArtifacts() {
    const q = ($("#artifact-search")?.value || "").trim();
    try {
      const d = await api(`/api/artifacts?q=${encodeURIComponent(q)}`);
      state.artifacts = d.artifacts || [];
      const grid = $("#artifacts-grid");
      if (!state.artifacts.length) {
        grid.innerHTML = `<div class="empty-hint">No matching artifacts found.</div>`;
        return;
      }
      grid.innerHTML = state.artifacts
        .map((a) => `
          <div class="artifact-card">
            <div class="art-top">
              <div>
                <strong>${esc(a.name)}</strong>
                <div class="mem-val">${(Number(a.size_bytes || 0) / 1024).toFixed(1)} KB • ${a.exists ? "Present on disk" : "Moved/Deleted"}</div>
              </div>
              <span class="art-ext">${esc(a.artifact_type || "file")}</span>
            </div>
            <div class="art-verified">${a.verified ? "✓ " + esc(a.verification_summary || "Verified") : "Unverified"}</div>
            <div class="art-actions">
              <button type="button" class="tiny-btn prev-art" data-id="${esc(a.id)}" data-name="${esc(a.name)}" data-path="${esc(a.file_path)}">Preview</button>
              <button type="button" class="tiny-btn open-art" data-path="${esc(a.file_path)}">Open</button>
              <button type="button" class="tiny-btn reveal-art" data-path="${esc(a.file_path)}">Folder</button>
              <button type="button" class="tiny-btn attach-art" data-name="${esc(a.name)}" data-path="${esc(a.file_path)}">Follow Up</button>
            </div>
          </div>
        `).join("");

      grid.querySelectorAll(".open-art").forEach((b) => (b.onclick = () => openArtifactOnDisk(b.dataset.path)));
      grid.querySelectorAll(".reveal-art").forEach((b) => (b.onclick = () => revealArtifactOnDisk(b.dataset.path)));
      grid.querySelectorAll(".attach-art").forEach((b) => {
        b.onclick = () => {
          state.attachments.push({ name: b.dataset.name, path: b.dataset.path });
          renderAttachments();
          switchView("command");
          $("#command-input").focus();
        };
      });
      grid.querySelectorAll(".prev-art").forEach((b) => {
        b.onclick = async () => {
          try {
            const p = await api(`/api/artifacts/preview/${b.dataset.id}`);
            state.previewPath = b.dataset.path;
            $("#preview-title").textContent = b.dataset.name;
            $("#preview-content").textContent = p.content || "(Empty preview)";
            $("#modal-preview").classList.remove("hidden");
          } catch (e) { toast(e.message, "err"); }
        };
      });
    } catch (e) { toast(e.message, "err"); }
  }

  // ── Memory CRUD ────────────────────────────────────────────────────────────
  async function loadMemories() {
    const q = ($("#memory-search")?.value || "").trim();
    try {
      const d = await api(`/api/memory?q=${encodeURIComponent(q)}`);
      const list = $("#memory-list");
      const items = d.memories || [];
      if (!items.length) {
        list.innerHTML = `<div class="empty-hint">No stored memories yet.</div>`;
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
              <button type="button" class="tiny-btn del-mem" data-id="${m.id}">Delete</button>
            </div>
          </div>
        `).join("");
      list.querySelectorAll(".del-mem").forEach((b) => {
        b.onclick = async () => {
          await api(`/api/memory/${b.dataset.id}`, { method: "DELETE" });
          loadMemories();
        };
      });
    } catch (e) { toast(e.message, "err"); }
  }

  // ── Settings, Models, Voice, Storage, Diagnostics, Audit, Logs ──────────────
  async function loadSettings() {
    try {
      const s = await api("/api/settings");
      $("#set-theme").value = s.theme || "obsidian";
      $("#set-profile").value = s.performance_profile || "balanced";
      $("#set-auto-adapt").checked = Boolean(s.auto_adapt_profile);
      $("#set-sandbox").checked = Boolean(s.sandbox_enabled);
      $("#set-autonomy").value = s.autonomy_level || "medium";
      $("#set-remote").checked = Boolean(s.remote_access_enabled);
      $("#set-tts").checked = Boolean(s.voice_tts_enabled);
      $("#set-voice-lang").value = s.voice_language || "auto";
      $("#set-voice-rate").value = s.voice_rate || 1.0;
      $("#voice-rate-val").textContent = `${Number(s.voice_rate || 1.0).toFixed(1)}x`;
      $("#tts-pill-status").textContent = s.voice_tts_enabled ? "TTS On" : "TTS Off";
    } catch (_) {}
  }

  async function saveSettingsPatch(patch) {
    try {
      const res = await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      refreshStatus();
      return res;
    } catch (e) {
      toast(`Settings error: ${e.message}`, "err");
      return null;
    }
  }

  async function loadModelsSection() {
    try {
      const m = await api("/api/models");
      const sel = $("#set-model");
      sel.innerHTML = (m.models_detailed || []).map((md) => `<option value="${esc(md.name)}">${esc(md.name)} (${md.size_gb} GB • ${esc(md.quantization)})</option>`).join("");
      sel.value = m.active_model || "";

      const tbl = $("#installed-models-table");
      tbl.innerHTML = (m.models_detailed || []).map((md) => `
        <div class="data-row">
          <div class="mem-meta">
            <span class="mem-key">${esc(md.name)} ${md.name === m.active_model ? "• ACTIVE" : ""}</span>
            <span class="mem-val">${esc(md.parameter_size)} • ${esc(md.quantization)} • ${md.size_gb} GB</span>
          </div>
          <div class="row-actions">
            ${md.name !== m.active_model ? `<button type="button" class="tiny-btn del-model" data-model="${esc(md.name)}">Remove</button>` : `<span class="art-verified">Primary</span>`}
          </div>
        </div>
      `).join("") || `<div class="empty-hint">No Ollama models detected.</div>`;
      tbl.querySelectorAll(".del-model").forEach((b) => {
        b.onclick = async () => {
          const ok = await confirmDialog("Remove Local Model", `Delete Ollama model '${b.dataset.model}' from disk?`);
          if (!ok) return;
          await api("/api/models/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: b.dataset.model }) });
          toast(`Removed ${b.dataset.model}`);
          loadModelsSection();
          refreshStatus();
        };
      });
    } catch (e) { toast(e.message, "err"); }
  }

  async function loadVoiceSection() {
    try {
      const [vs, pk] = await Promise.all([api("/api/voice/status"), api("/api/packs")]);
      const micSel = $("#set-mic-device");
      micSel.innerHTML = `<option value="">System Default Microphone</option>` +
        (vs.microphones || []).map((mic) => `<option value="${mic.index}">${esc(mic.name)}</option>`).join("");
      $("#packs-list").innerHTML = (pk.packs || []).map((p) => `
        <div class="data-row">
          <div class="mem-meta">
            <span class="mem-key">${esc(p.name)} (${p.size_mb} MB)</span>
            <span class="mem-val">${esc(p.description)}</span>
          </div>
          <div class="row-actions">
            ${p.installed
              ? `<button type="button" class="btn-danger-outline rm-pack" data-id="${esc(p.id)}">Remove</button>`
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
          await api("/api/packs/remove", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: b.dataset.id }) });
          toast("Voice pack removed.");
          loadVoiceSection();
        };
      });
    } catch (_) {}
  }

  async function loadStorage() {
    try {
      const st = await api("/api/storage");
      const b = st.breakdown || {};
      const cards = [
        ["Python Environment (.venv)", `${b.venv_mb ?? 0} MB`, "Core runtime & packages"],
        ["Ollama AI Models", `${b.ollama_models_gb ?? 0} GB`, `${(st.models || []).length} installed model(s)`],
        ["ARIA App Code", `${b.app_code_mb ?? 0} MB`, "Local Python + UI assets"],
        ["Application Logs", `${b.logs_mb ?? 0} MB`, "Capped rotating audit/runtime logs"],
        ["Temp & Screenshots", `${((b.temp_mb || 0) + (b.screenshots_mb || 0)).toFixed(2)} MB`, "Auto-cleaned reclaimable files"],
        ["Cache", `${b.cache_mb ?? 0} MB`, "Search & path lookup cache"],
      ];
      $("#storage-breakdown-grid").innerHTML = cards
        .map(([lbl, val, sub]) => `<div class="metric-box"><span>${lbl}</span><strong>${val}</strong><small>${sub}</small></div>`)
        .join("");
    } catch (_) {}
  }

  async function loadDiagnostics() {
    try {
      const d = await api("/api/diagnostics");
      const hw = d.hardware || {};
      const live = d.live || {};
      const gpu = live.gpu || {};
      const compilers = hw.compilers || {};
      const browsers = hw.browsers || {};
      const office = hw.office || {};
      const officeList = ["word", "excel", "powerpoint"].filter((k) => office[k]).map((k) => k[0].toUpperCase() + k.slice(1)).join("/") || "python-docx/pptx";
      const cards = [
        ["CPU Load", `${Math.round(live.cpu_percent || 0)}%`, `${hw.cpu_name || "CPU"} (${hw.cpu_cores || "?"}C/${hw.cpu_threads || "?"}T)`],
        ["RAM Available", `${Number(live.ram_free_gb || 0).toFixed(1)} / ${Number(live.ram_total_gb || hw.ram_total_gb || 0).toFixed(1)} GB`, `ARIA Process: ${live.aria_rss_mb || 0} MB`],
        ["NVIDIA GPU VRAM", gpu.available ? `${gpu.vram_used_mb} / ${gpu.vram_total_mb} MiB` : "Unavailable", `${gpu.name || "GPU"} • Util ${gpu.gpu_util_pct || 0}%`],
        ["Power & Battery", live.on_battery ? `Battery ${live.battery_percent ?? "?"}%` : "AC Power", `${hw.os || "Windows 11"} • Host: ${hw.hostname || "PC"}`],
        ["Toolchain", `${compilers.gcc ? "GCC Ready" : "No GCC"} • ${browsers.edge ? "Edge" : browsers.chrome ? "Chrome" : "Browser"}`, `Office: ${officeList} • WebView2 ${hw.webview2_version || ""}`],
        ["Ollama Runtime", d.inference?.online ? "Online" : "Offline", `Loaded: ${(d.inference?.loaded_models || []).map((m) => m.name).join(", ") || "None (VRAM Idle)"}`],
      ];
      $("#diagnostics-cards").innerHTML = cards
        .map(([lbl, val, sub]) => `<div class="metric-box"><span>${lbl}</span><strong>${esc(val)}</strong><small>${esc(sub)}</small></div>`)
        .join("");
    } catch (_) {}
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
    const es = new EventSource("/api/stream_logs");
    state.logsEventSource = es;
    es.onmessage = (ev) => {
      try {
        const l = JSON.parse(ev.data);
        const line = `[${l.time || ""}] [${l.level || ""}] ${l.module || ""}: ${l.message || ""}\n`;
        pre.textContent += line;
        if (pre.textContent.length > 24000) pre.textContent = pre.textContent.slice(-18000);
        pre.scrollTop = pre.scrollHeight;
      } catch (_) {}
    };
  }

  // ── Command Palette (Ctrl+K) ───────────────────────────────────────────────
  function openPalette() {
    $("#modal-palette").classList.remove("hidden");
    const inp = $("#palette-input");
    inp.value = "";
    renderPaletteItems("");
    inp.focus();
  }

  function renderPaletteItems(query) {
    const q = query.toLowerCase().trim();
    const actions = [
      { label: "Switch to Command Center", hint: "Alt+1", run: () => switchView("command") },
      { label: "Open Artifacts Workspace", hint: "Alt+2", run: () => switchView("artifacts") },
      { label: "Open Memory & Workflows", hint: "Alt+3", run: () => switchView("memory") },
      { label: "Open Settings & Hardware Diagnostics", hint: "Alt+4", run: () => switchView("settings") },
      { label: "Toggle Theme (Obsidian / Ivory)", hint: "Theme", run: () => saveSettingsPatch({ theme: state.theme === "obsidian" ? "ivory" : "obsidian" }) },
      { label: "Unload AI Model from GPU VRAM", hint: "VRAM", run: () => api("/api/models/unload", { method: "POST" }).then(() => { toast("GPU VRAM released."); refreshMiniTelemetry(); }) },
      { label: "Clean Temporary Files & Cache", hint: "Storage", run: () => { switchView("settings"); switchSettingsSection("sec-storage"); } },
      { label: "New Chat Session", hint: "Reset", run: () => $("#btn-new-session").click() },
      ...state.workflows.map((w) => ({ label: `Run Workflow: ${w.name}`, hint: "Workflow", run: () => executeCommand(w.command_template) })),
    ].filter((a) => !q || a.label.toLowerCase().includes(q));

    const container = $("#palette-results");
    container.innerHTML = actions.map((a, idx) => `<button type="button" class="palette-item" data-idx="${idx}"><span>${esc(a.label)}</span><span class="rail-item-meta">${esc(a.hint)}</span></button>`).join("");
    container.querySelectorAll(".palette-item").forEach((el) => {
      el.onclick = () => {
        $("#modal-palette").classList.add("hidden");
        actions[Number(el.dataset.idx)].run();
      };
    });
  }

  // ── Push-to-Talk Voice Recording ───────────────────────────────────────────
  async function toggleVoiceRecording() {
    const micBtn = $("#btn-voice-mic");
    const banner = $("#voice-live-banner");
    if (!state.isRecording) {
      try {
        const dev = $("#set-mic-device")?.value;
        await api("/api/voice/record/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(dev ? { device_index: Number(dev) } : {}),
        });
        state.isRecording = true;
        micBtn.classList.add("recording");
        banner.classList.remove("hidden");
      } catch (e) {
        toast(`Microphone unavailable: ${e.message}`, "err");
      }
    } else {
      state.isRecording = false;
      micBtn.classList.remove("recording");
      banner.classList.add("hidden");
      try {
        toast("Transcribing locally on Whisper INT8...");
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
          toast("Voice transcribed.");
        }
      } catch (e) {
        toast(e.message, "err");
      }
    }
  }

  // ── Onboarding Check ───────────────────────────────────────────────────────
  async function maybeShowOnboarding(force = false) {
    try {
      const ob = await api("/api/onboarding/check");
      if (!force && ob.completed) return;
      const hw = ob.hardware || {};
      const live = ob.live || {};
      $("#onboard-body").innerHTML = `
        <div class="metric-box"><span>Host System</span><strong>${esc(hw.os || "Windows 11")} (${esc(hw.hostname || "PC")})</strong><small>${esc(hw.cpu_name || "")}</small></div>
        <div class="metric-box"><span>GPU &amp; Memory</span><strong>${live.gpu?.vram_total_mb || 0} MiB VRAM</strong><small>${Number(live.ram_total_gb || hw.ram_total_gb || 0).toFixed(1)} GB RAM</small></div>
        <div class="metric-box"><span>Local Ollama Engine</span><strong>${ob.ollama_online ? "Online ✓" : "Offline"}</strong><small>Installed: ${(ob.installed_models || []).join(", ") || "None"}</small></div>
        <div class="metric-box"><span>Recommended Config</span><strong>${esc(ob.recommended_model)}</strong><small>Profile: ${esc(ob.recommended_profile)} (Offline-first)</small></div>
      `;
      $("#modal-onboarding").classList.remove("hidden");
    } catch (_) {}
  }

  // ── Event Bindings ─────────────────────────────────────────────────────────
  function bindEvents() {
    $$(".nav-tab").forEach((b) => (b.onclick = () => switchView(b.dataset.view)));
    $$(".subnav-btn").forEach((b) => (b.onclick = () => switchSettingsSection(b.dataset.sec)));
    $$(".starter-card").forEach((b) => (b.onclick = () => executeCommand(b.dataset.prompt)));

    $("#btn-toggle-nav").onclick = () => $("#workspace-grid").classList.toggle("nav-collapsed");
    $("#btn-toggle-inspector").onclick = () => $("#workspace-grid").classList.toggle("insp-collapsed");
    $("#pill-status").onclick = () => { switchView("settings"); switchSettingsSection("sec-diagnostics"); };
    $("#btn-quick-storage").onclick = () => { switchView("settings"); switchSettingsSection("sec-storage"); };
    $("#btn-palette").onclick = openPalette;

    $("#btn-theme").onclick = () => {
      const next = state.theme === "obsidian" ? "ivory" : "obsidian";
      applyTheme(next);
      saveSettingsPatch({ theme: next });
    };

    $("#btn-new-session").onclick = async () => {
      await api("/api/reset", { method: "POST" });
      $("#messages-list").innerHTML = "";
      $("#empty-welcome").classList.remove("hidden");
      resetInspector();
      toast("Session cleared.");
    };

    $$(".prof-btn").forEach((b) => {
      b.onclick = async () => {
        await saveSettingsPatch({ performance_profile: b.dataset.prof });
        toast(`Profile switched to ${b.dataset.prof}`);
      };
    });

    $("#btn-unload-vram").onclick = async () => {
      const r = await api("/api/models/unload", { method: "POST" });
      toast((r.unloaded || []).length ? `Unloaded: ${r.unloaded.join(", ")}` : "VRAM already clean.");
      refreshMiniTelemetry();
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
      } else if (e.key === "ArrowUp" && !cmdInput.value && state.promptHistory.length) {
        state.historyIndex = Math.min(state.historyIndex + 1, state.promptHistory.length - 1);
        cmdInput.value = state.promptHistory[state.historyIndex];
      }
    });

    $("#btn-send").onclick = () => executeCommand();
    $("#btn-stop").onclick = () => api("/api/cancel", { method: "POST" });
    $("#btn-pause").onclick = () => api("/api/pause", { method: "POST" });
    $("#btn-resume").onclick = () => api("/api/resume", { method: "POST" });
    $("#btn-takeover").onclick = () => api("/api/takeover", { method: "POST" });

    // Attachments
    $("#btn-attach").onclick = async () => {
      if (window.pywebview?.api?.pick_files) {
        const files = await window.pywebview.api.pick_files();
        if (files && files.length) {
          state.attachments.push(...files);
          renderAttachments();
          return;
        }
      }
      $("#file-picker-input").click();
    };
    $("#file-picker-input").onchange = (e) => uploadBrowserFiles(e.target.files);

    // Drag & drop in browser
    const center = $("#center-stage");
    center.addEventListener("dragover", (e) => { e.preventDefault(); $("#drop-overlay").classList.remove("hidden"); });
    center.addEventListener("dragleave", (e) => { if (e.target === $("#drop-overlay")) $("#drop-overlay").classList.add("hidden"); });
    center.addEventListener("drop", (e) => {
      e.preventDefault();
      $("#drop-overlay").classList.add("hidden");
      if (e.dataTransfer?.files?.length) uploadBrowserFiles(e.dataTransfer.files);
    });

    // Voice
    $("#btn-voice-mic").onclick = toggleVoiceRecording;
    $("#btn-voice-stop").onclick = toggleVoiceRecording;

    // Permission modal
    $("#btn-perm-approve").onclick = async () => {
      if (!state.activePermId) return;
      await api("/api/permission_response", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: state.activePermId, approved: true }) });
    };
    $("#btn-perm-deny").onclick = async () => {
      if (!state.activePermId) return;
      await api("/api/permission_response", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: state.activePermId, approved: false }) });
    };

    // Modals & Confirm
    $("#btn-confirm-cancel").onclick = () => resolveConfirm(false);
    $("#btn-confirm-ok").onclick = () => resolveConfirm(true);
    $("#btn-close-preview").onclick = () => $("#modal-preview").classList.add("hidden");
    $("#btn-preview-copy").onclick = () => { navigator.clipboard?.writeText($("#preview-content").textContent); toast("Copied preview text."); };
    $("#btn-preview-open").onclick = () => state.previewPath && openArtifactOnDisk(state.previewPath);

    $("#btn-add-workflow").onclick = () => $("#modal-workflow").classList.remove("hidden");
    $("#btn-close-wf").onclick = () => $("#modal-workflow").classList.add("hidden");
    $("#btn-cancel-wf").onclick = () => $("#modal-workflow").classList.add("hidden");
    $("#form-workflow").onsubmit = async (e) => {
      e.preventDefault();
      await api("/api/workflows", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: $("#wf-name").value, description: $("#wf-desc").value, command_template: $("#wf-cmd").value }),
      });
      $("#form-workflow").reset();
      $("#modal-workflow").classList.add("hidden");
      loadWorkflows();
      toast("Workflow saved.");
    };

    // Artifacts & Memory
    $("#artifact-search").addEventListener("input", loadArtifacts);
    $("#btn-refresh-artifacts").onclick = loadArtifacts;
    $("#memory-search").addEventListener("input", loadMemories);
    $("#form-add-memory").onsubmit = async (e) => {
      e.preventDefault();
      await api("/api/memory", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ category: $("#mem-category").value, key: $("#mem-key").value, content: $("#mem-content").value }),
      });
      $("#mem-key").value = ""; $("#mem-content").value = "";
      loadMemories();
      toast("Memory saved.");
    };
    $("#btn-export-memory").onclick = async () => {
      const b = await api("/api/memory/export");
      const blob = new Blob([JSON.stringify(b, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "aria_memory_export.json";
      a.click();
    };
    $("#btn-clear-memory").onclick = async () => {
      if (!(await confirmDialog("Clear All Memory", "Permanently remove all stored facts in SQLite memory?"))) return;
      await api("/api/memory/clear", { method: "POST" });
      loadMemories();
      toast("Memory cleared.");
    };

    // Settings Handlers
    $("#set-theme").onchange = (e) => { applyTheme(e.target.value); saveSettingsPatch({ theme: e.target.value }); };
    $("#set-profile").onchange = (e) => saveSettingsPatch({ performance_profile: e.target.value });
    $("#set-auto-adapt").onchange = (e) => saveSettingsPatch({ auto_adapt_profile: e.target.checked });
    $("#set-sandbox").onchange = (e) => saveSettingsPatch({ sandbox_enabled: e.target.checked });
    $("#set-autonomy").onchange = (e) => saveSettingsPatch({ autonomy_level: e.target.value });
    $("#set-remote").onchange = (e) => saveSettingsPatch({ remote_access_enabled: e.target.checked });
    $("#set-tts").onchange = (e) => { saveSettingsPatch({ voice_tts_enabled: e.target.checked }); $("#tts-pill-status").textContent = e.target.checked ? "TTS On" : "TTS Off"; };
    $("#set-voice-lang").onchange = (e) => saveSettingsPatch({ voice_language: e.target.value });
    $("#set-voice-rate").oninput = (e) => ($("#voice-rate-val").textContent = `${Number(e.target.value).toFixed(1)}x`);
    $("#set-voice-rate").onchange = (e) => saveSettingsPatch({ voice_rate: Number(e.target.value) });
    $("#set-model").onchange = (e) => saveSettingsPatch({ model: e.target.value }).then(loadModelsSection);

    $("#btn-gen-token").onclick = async () => {
      const r = await saveSettingsPatch({ generate_remote_token: true });
      if (r?.generated_token) {
        const bn = $("#remote-token-banner");
        bn.textContent = `New DPAPI Bearer Token (copy now, shown once): ${r.generated_token}`;
        bn.classList.remove("hidden");
      }
    };
    $("#btn-test-model").onclick = async () => {
      const bn = $("#model-test-output");
      bn.textContent = "Testing local Ollama model response...";
      bn.classList.remove("hidden");
      try {
        const res = await api("/api/test_connection", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: $("#set-model").value }) });
        bn.textContent = res.message;
      } catch (e) { bn.textContent = `Test failed: ${e.message}`; }
    };
    $("#btn-settings-unload").onclick = () => $("#btn-unload-vram").click();
    $("#btn-pull-model").onclick = async () => {
      const tag = $("#input-pull-model").value.trim();
      if (!tag) return;
      toast(`Pulling ${tag} in Ollama...`);
      try {
        const res = await api("/api/models/pull", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: tag }) });
        toast(res.message);
        loadModelsSection();
      } catch (e) { toast(e.message, "err"); }
    };
    $("#btn-test-tts").onclick = () => api("/api/voice/speak", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: "ARIA local voice output is ready." }) });
    $("#btn-stop-tts").onclick = () => api("/api/voice/stop_speak", { method: "POST" });

    $("#btn-storage-dryrun").onclick = async () => {
      const r = await api("/api/storage/cleanup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: true }) });
      const bn = $("#storage-cleanup-result");
      bn.textContent = `Preview: ${r.files_affected} reclaimable temporary file(s) (${r.reclaimed_mb} MB).`;
      bn.classList.remove("hidden");
    };
    $("#btn-storage-clean").onclick = async () => {
      const r = await api("/api/storage/cleanup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: false }) });
      const bn = $("#storage-cleanup-result");
      bn.textContent = `Cleaned ${r.files_affected} temporary file(s), freed ${r.reclaimed_mb} MB.`;
      bn.classList.remove("hidden");
      loadStorage();
    };
    $("#btn-refresh-diag").onclick = loadDiagnostics;
    $("#btn-refresh-audit").onclick = loadAudit;
    $("#btn-refresh-tasks").onclick = loadTaskHistory;

    // Onboarding
    $("#btn-launch-onboarding").onclick = () => maybeShowOnboarding(true);
    const closeOnboard = async (markComplete) => {
      $("#modal-onboarding").classList.add("hidden");
      if (markComplete) await api("/api/onboarding/complete", { method: "POST" });
    };
    $("#btn-onboard-skip").onclick = () => closeOnboard(true);
    $("#btn-onboard-later").onclick = () => closeOnboard(true);
    $("#btn-onboard-finish").onclick = () => closeOnboard(true);

    // Palette Search + Global Keyboard Shortcuts
    $("#palette-input").addEventListener("input", (e) => renderPaletteItems(e.target.value));
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openPalette();
      } else if (e.ctrlKey && e.code === "Space") {
        e.preventDefault();
        toggleVoiceRecording();
      } else if (e.altKey && e.key === "1") { switchView("command"); }
      else if (e.altKey && e.key === "2") { switchView("artifacts"); }
      else if (e.altKey && e.key === "3") { switchView("memory"); }
      else if (e.altKey && e.key === "4") { switchView("settings"); }
      else if (e.altKey && e.key.toLowerCase() === "n") { $("#btn-toggle-nav").click(); }
      else if (e.altKey && e.key.toLowerCase() === "i") { $("#btn-toggle-inspector").click(); }
      else if (e.key === "Escape") {
        if (!$("#modal-palette").classList.contains("hidden")) $("#modal-palette").classList.add("hidden");
        else if (!$("#modal-preview").classList.contains("hidden")) $("#modal-preview").classList.add("hidden");
        else if (!$("#modal-workflow").classList.contains("hidden")) $("#modal-workflow").classList.add("hidden");
        else if (!$("#modal-confirm").classList.contains("hidden")) resolveConfirm(false);
        else if (state.activePermId) $("#btn-perm-deny").click();
        else if (state.isExecuting) $("#btn-stop").click();
      }
    });
  }

  // ── Bootstrap ──────────────────────────────────────────────────────────────
  async function init() {
    bindEvents();
    await refreshStatus();
    await Promise.all([loadTaskHistory(), loadWorkflows(), loadArtifactsCount(), refreshMiniTelemetry()]);

    // Restore prior messages only if user has active chat messages
    try {
      const d = await api("/api/tasks");
      const msgs = d.messages || [];
      if (msgs.length) {
        for (const m of msgs) appendMessage(m.role, m.content);
      }
    } catch (_) {}

    await maybeShowOnboarding(false);

    // Low-overhead polling when visible
    state.statusTimer = setInterval(() => {
      if (!document.hidden) refreshStatus();
    }, 10000);
    state.diagTimer = setInterval(() => {
      if (!document.hidden) {
        refreshMiniTelemetry();
        if (state.view === "settings" && state.settingsSec === "sec-diagnostics") loadDiagnostics();
      }
    }, 8000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();

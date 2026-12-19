/* AetherGrid Console — Full Enterprise SPA Controller */

(() => {
  const state = {
    route: window.location.pathname || "/",
    theme: sessionStorage.getItem("ag_theme") || "dark",
    timeframe: "24H",
    region: "All",
    clusterQuery: "",
    clusterEnv: "All",
    clusterHealth: "All",
    clusterSort: "name",
    clusterDir: "asc",
    selectedClusters: new Set(),
    expandedCluster: null,
    clustersCache: [],
    deployStatus: "All",
    deployService: "All",
    deploymentsCache: [],
    finopsPage: 1,
    finopsCache: null,
    incSeverity: "All",
    incQuery: "",
    incidentsCache: [],
    briefingsCache: [],
    selectedBriefingId: "brf-failover",
    showTranscript: false,
    accessTab: "team",
    auditQuery: "",
    notifications: [],
    unreadCount: 0,
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[m]));

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  function toast(msg, kind = "info") {
    const stack = $("#toast-stack");
    const node = document.createElement("div");
    node.className = `toast toast-${kind}`;
    node.innerHTML = `<strong>${esc(msg)}</strong>`;
    stack.appendChild(node);
    setTimeout(() => node.remove(), 3500);
  }

  function closeOverlays() {
    $("#drawer-backdrop").classList.add("hidden");
    $("#side-drawer").classList.add("hidden");
    $("#modal-backdrop").classList.add("hidden");
    $("#modal-dialog").classList.add("hidden");
    $("#cmd-backdrop").classList.add("hidden");
    $("#cmd-palette").classList.add("hidden");
    $("#alerts-popover").classList.add("hidden");
    $("#alerts-btn")?.setAttribute("aria-expanded", "false");
  }

  function openModal(eyebrow, title, html, onBind) {
    closeOverlays();
    $("#modal-eyebrow").textContent = eyebrow;
    $("#modal-title").textContent = title;
    $("#modal-body").innerHTML = html;
    $("#modal-backdrop").classList.remove("hidden");
    $("#modal-dialog").classList.remove("hidden");
    if (onBind) onBind($("#modal-body"));
  }

  function openDrawer(eyebrow, title, html, onBind) {
    closeOverlays();
    $("#drawer-eyebrow").textContent = eyebrow;
    $("#drawer-title").textContent = title;
    $("#drawer-body").innerHTML = html;
    $("#drawer-backdrop").classList.remove("hidden");
    $("#side-drawer").classList.remove("hidden");
    if (onBind) onBind($("#drawer-body"));
  }

  function applyTheme(next) {
    state.theme = next;
    document.documentElement.setAttribute("data-theme", next);
    sessionStorage.setItem("ag_theme", next);
    const btn = $("#theme-toggle-btn");
    if (btn) btn.textContent = next === "dark" ? "Theme: Dark" : "Theme: Light";
  }

  async function refreshNotifications() {
    try {
      const data = await api("/api/notifications");
      state.notifications = data.notifications || [];
      state.unreadCount = Number(data.unread_count || 0);
      const badge = $("#alerts-badge");
      if (badge) {
        badge.textContent = String(state.unreadCount);
        badge.className = state.unreadCount > 0 ? "badge-pill badge-warn" : "badge-pill pill-ok";
      }
      const list = $("#alerts-list");
      if (list) {
        list.innerHTML = state.notifications.length
          ? state.notifications.map((n) => `<div class="alert-item ${n.read ? "read" : ""}"><div>${esc(n.title)}</div><small>${esc(n.time)}${n.read ? " · Read" : " · Unread"}</small></div>`).join("")
          : `<p class="page-sub">No active alerts.</p>`;
      }
    } catch (_) {}
  }

  function navigate(path) {
    const clean = path.split("?")[0] || "/";
    if (window.location.pathname !== clean) window.history.pushState({}, "", clean);
    state.route = clean;
    document.querySelectorAll(".nav-item").forEach((a) => {
      a.classList.toggle("active", a.getAttribute("data-route") === clean);
    });
    renderRoute();
  }

  function setLoadingSkeleton() {
    $("#main-view").innerHTML = `
      <div class="kpi-grid">
        <div class="card"><div class="skeleton"></div></div>
        <div class="card"><div class="skeleton"></div></div>
        <div class="card"><div class="skeleton"></div></div>
        <div class="card"><div class="skeleton"></div></div>
      </div>
      <div class="card"><div class="skeleton" style="height:220px;"></div></div>
    `;
  }

  // ── 3-Step Cluster Provisioning Wizard Modal ─────────────────────────────
  function openProvisionWizard() {
    let step = 1;
    const form = { region: "us-east-1", tier: "Compute C7g", env: "Production", name: "", min_nodes: 4, max_nodes: 16, multi_az: true, guardrails: false };

    const renderWiz = (root) => {
      const unit = form.tier.includes("GPU") ? 1450 : (form.tier.includes("Memory") ? 340 : 220);
      const est = (form.min_nodes * unit * (form.multi_az ? 1.15 : 1)).toFixed(2);
      root.innerHTML = `
        <div class="wizard-steps">
          <div class="wiz-step ${step === 1 ? "active" : ""}">1. Topology</div>
          <div class="wiz-step ${step === 2 ? "active" : ""}">2. Auto-Scaling</div>
          <div class="wiz-step ${step === 3 ? "active" : ""}">3. Guardrails & Launch</div>
        </div>
        ${step === 1 ? `
          <div class="field">
            <label for="wiz-cls-name">Cluster Name</label>
            <input id="wiz-cls-name" class="input btn-full" type="text" placeholder="e.g. vortex-prod-eu-03" value="${esc(form.name)}" />
          </div>
          <div class="field">
            <label>Cloud Region</label>
            <div class="choice-grid">
              ${["us-east-1", "eu-central-1", "ap-south-1"].map((r) => `<button type="button" class="choice-card ${form.region === r ? "selected" : ""}" data-wiz-region="${r}"><strong>${r}</strong><br><small>Multi-AZ Ready</small></button>`).join("")}
            </div>
          </div>
          <div class="field">
            <label>Instance Tier</label>
            <div class="choice-grid">
              ${["Compute C7g", "GPU H100", "Memory R7i"].map((t) => `<button type="button" class="choice-card ${form.tier === t ? "selected" : ""}" data-wiz-tier="${t}"><strong>${t}</strong></button>`).join("")}
            </div>
          </div>
          <div class="field">
            <label for="wiz-cls-env">Environment</label>
            <select id="wiz-cls-env" class="input btn-full">
              ${["Production", "Staging", "Edge"].map((e) => `<option value="${e}" ${form.env === e ? "selected" : ""}>${e}</option>`).join("")}
            </select>
          </div>
        ` : step === 2 ? `
          <div class="field-row">
            <div class="field">
              <label for="wiz-min-nodes">Min Nodes</label>
              <input id="wiz-min-nodes" class="input btn-full" type="number" min="1" max="32" value="${form.min_nodes}" />
            </div>
            <div class="field">
              <label for="wiz-max-nodes">Max Nodes</label>
              <input id="wiz-max-nodes" class="input btn-full" type="number" min="1" max="64" value="${form.max_nodes}" />
            </div>
          </div>
          <div class="field">
            <label><input id="wiz-multi-az" type="checkbox" ${form.multi_az ? "checked" : ""} /> Enable Multi-AZ Failover (+15% redundancy)</label>
          </div>
          <p class="page-sub">Estimated baseline cost: <strong>$${est}/mo</strong></p>
        ` : `
          <div class="card" style="margin-bottom:12px;">
            <div><strong>Cluster:</strong> ${esc(form.name || "(unnamed)")}</div>
            <div><strong>Region / Env:</strong> ${esc(form.region)} · ${esc(form.env)}</div>
            <div><strong>Tier & Range:</strong> ${esc(form.tier)} (${form.min_nodes}–${form.max_nodes} nodes, Multi-AZ=${form.multi_az})</div>
            <div><strong>Estimated Spend:</strong> $${est}/mo</div>
          </div>
          <div class="field">
            <label><input id="wiz-guardrails" type="checkbox" ${form.guardrails ? "checked" : ""} /> Enable Guardrails (Pod Security + Budget Cap Alert)</label>
          </div>
        `}
        <div id="wiz-err" class="error-inline"></div>
        <div style="display:flex; justify-content:space-between; margin-top:12px;">
          <button id="wiz-back" class="btn-subtle" type="button" ${step === 1 ? "disabled" : ""}>Back</button>
          ${step < 3
            ? `<button id="wiz-next" class="btn-primary" type="button">Continue</button>`
            : `<button id="wiz-launch" class="btn-primary" type="button">Launch Cluster</button>`}
        </div>
      `;

      const syncStepFields = () => {
        if (step === 1) {
          form.name = ($("#wiz-cls-name", root)?.value || "").trim();
          form.env = $("#wiz-cls-env", root)?.value || form.env;
        } else if (step === 2) {
          form.min_nodes = Number($("#wiz-min-nodes", root)?.value || 2);
          form.max_nodes = Number($("#wiz-max-nodes", root)?.value || 12);
          form.multi_az = Boolean($("#wiz-multi-az", root)?.checked);
        } else {
          form.guardrails = Boolean($("#wiz-guardrails", root)?.checked);
        }
      };

      root.querySelectorAll("[data-wiz-region]").forEach((b) => {
        b.onclick = () => { syncStepFields(); form.region = b.dataset.wizRegion; renderWiz(root); };
      });
      root.querySelectorAll("[data-wiz-tier]").forEach((b) => {
        b.onclick = () => { syncStepFields(); form.tier = b.dataset.wizTier; renderWiz(root); };
      });
      $("#wiz-back", root)?.addEventListener("click", () => { syncStepFields(); step = Math.max(1, step - 1); renderWiz(root); });
      $("#wiz-next", root)?.addEventListener("click", () => {
        syncStepFields();
        if (step === 1 && form.name.length < 4) { $("#wiz-err", root).textContent = "Enter a cluster name of at least 4 characters."; return; }
        step += 1;
        renderWiz(root);
      });
      $("#wiz-launch", root)?.addEventListener("click", async () => {
        syncStepFields();
        try {
          const res = await api("/api/clusters", { method: "POST", body: JSON.stringify(form) });
          closeOverlays();
          toast(`Provisioned ${res.cluster.name}`);
          navigate("/clusters");
        } catch (err) {
          $("#wiz-err", root).textContent = err.message;
        }
      });
    };

    openModal("Infrastructure Wizard", "Provision Managed Cluster", "", renderWiz);
  }

  // ── Route 1: Command Overview ────────────────────────────────────────────
  async function renderOverview() {
    setLoadingSkeleton();
    const data = await api(`/api/overview?timeframe=${encodeURIComponent(state.timeframe)}&region=${encodeURIComponent(state.region)}`);
    const k = data.kpis;
    $("#main-view").innerHTML = `
      <div class="page-head">
        <div>
          <span class="eyebrow">Control Plane Telemetry</span>
          <h1>Multi-Region Operations Overview</h1>
          <p class="page-sub">Real-time mesh utilization, SLA health, and cross-service audit stream.</p>
        </div>
        <div class="head-actions">
          <div class="segmented" role="group" aria-label="Timeframe Selector">
            ${["1H", "24H", "7D"].map((tf) => `<button type="button" class="seg-btn ${state.timeframe === tf ? "active" : ""}" data-tf="${tf}">${tf}</button>`).join("")}
          </div>
          <select id="ov-region-select" class="input" aria-label="Filter region scope">
            ${["All", "us-east-1", "eu-central-1", "ap-south-1"].map((r) => `<option value="${r}" ${state.region === r ? "selected" : ""}>Region: ${r}</option>`).join("")}
          </select>
        </div>
      </div>

      <div class="kpi-grid">
        <div class="card kpi-card">
          <div class="kpi-row">
            <div><div class="kpi-label">Fleet CPU Avg</div><div class="kpi-val">${k.avg_cpu_pct}%</div><div class="kpi-sub">${k.cluster_count} clusters · ${k.total_nodes} nodes</div></div>
            ${window.AetherCharts.renderGaugeRing(k.avg_cpu_pct, "#06b6d4")}
          </div>
        </div>
        <div class="card kpi-card">
          <div class="kpi-row">
            <div><div class="kpi-label">Global P99 Latency</div><div class="kpi-val">${k.avg_p99_ms} ms</div><div class="kpi-sub">SLO target &lt; 65 ms</div></div>
            ${window.AetherCharts.renderGaugeRing(Math.min(100, k.avg_p99_ms / 2), "#6366f1")}
          </div>
        </div>
        <div class="card kpi-card">
          <div class="kpi-row">
            <div><div class="kpi-label">Monthly Gross Burn</div><div class="kpi-val">$${Math.round(k.monthly_burn).toLocaleString()}</div><div class="kpi-sub">Live FinOps telemetry</div></div>
            ${window.AetherCharts.renderGaugeRing(84, "#f59e0b")}
          </div>
        </div>
        <div class="card kpi-card">
          <div class="kpi-row">
            <div><div class="kpi-label">Active SLA &amp; Incidents</div><div class="kpi-val">${k.sla_pct}%</div><div class="kpi-sub">${k.open_incidents} open incident(s)</div></div>
            ${window.AetherCharts.renderGaugeRing(k.sla_pct, "#10b981")}
          </div>
        </div>
      </div>

      <div class="grid-2">
        <section class="card">
          <div class="kpi-row" style="margin-bottom:10px;">
            <div>
              <strong>Ingress Throughput (kRPS) &amp; P99 Latency (ms)</strong>
              <p class="page-sub">Window: ${esc(data.timeframe)} · Scope: ${esc(data.region)}</p>
            </div>
            <span class="status-pill pill-info">Cyan = kRPS · Indigo = P99</span>
          </div>
          <canvas id="ov-chart-canvas" style="width:100%; height:230px;"></canvas>
        </section>

        <section class="card">
          <div class="kpi-row" style="margin-bottom:10px;">
            <strong>Recent Control Plane Audit</strong>
            <button type="button" class="btn-link" id="ov-audit-jump">View All</button>
          </div>
          <div style="display:flex; flex-direction:column; gap:8px;">
            ${(data.recent_audit || []).map((a) => `
              <div class="alert-item read" style="border-left-color:var(--accent);">
                <div><strong>${esc(a.action)}</strong> · ${esc(a.target)}</div>
                <small>${esc(a.time)} — ${esc(a.detail)}</small>
              </div>`).join("")}
          </div>
        </section>
      </div>
    `;

    window.AetherCharts.renderOverviewChart($("#ov-chart-canvas"), data.series);
    document.querySelectorAll("[data-tf]").forEach((b) => {
      b.onclick = () => { state.timeframe = b.dataset.tf; renderOverview(); };
    });
    $("#ov-region-select").onchange = (e) => { state.region = e.target.value; renderOverview(); };
    $("#ov-audit-jump").onclick = () => { state.accessTab = "audit"; navigate("/access"); };
  }

  // ── Route 2: Clusters & Auto-Scaler ──────────────────────────────────────
  async function renderClusters() {
    setLoadingSkeleton();
    const qs = new URLSearchParams({
      q: state.clusterQuery,
      env: state.clusterEnv,
      health: state.clusterHealth,
      sort: state.clusterSort,
      dir: state.clusterDir,
    });
    const data = await api(`/api/clusters?${qs.toString()}`);
    state.clustersCache = data.clusters || [];

    const healthClass = (h) => (h === "Healthy" ? "pill-ok" : (h === "Degraded" ? "pill-bad" : "pill-warn"));

    $("#main-view").innerHTML = `
      <div class="page-head">
        <div>
          <span class="eyebrow">Kubernetes &amp; Bare-Metal Nodes</span>
          <h1>Cluster Fleet &amp; Auto-Scaler</h1>
          <p class="page-sub">Inspect node saturation, expand pod diagnostics, scale replicas live, or launch multi-AZ clusters.</p>
        </div>
        <div class="head-actions">
          <button id="cls-provision-btn" class="btn-primary" type="button">+ Provision Cluster</button>
        </div>
      </div>

      <div class="toolbar">
        <div class="toolbar-group">
          <input id="cls-search" class="input" type="search" placeholder="Search cluster name, region, tier..." value="${esc(state.clusterQuery)}" />
          <select id="cls-env" class="input" aria-label="Filter environment">
            ${["All", "Production", "Staging", "Edge"].map((e) => `<option value="${e}" ${state.clusterEnv === e ? "selected" : ""}>Env: ${e}</option>`).join("")}
          </select>
          <select id="cls-health" class="input" aria-label="Filter health status">
            ${["All", "Healthy", "Degraded", "Maintenance"].map((h) => `<option value="${h}" ${state.clusterHealth === h ? "selected" : ""}>Health: ${h}</option>`).join("")}
          </select>
        </div>
        <div class="toolbar-group">
          <span class="page-sub">${state.clustersCache.length} cluster(s)</span>
        </div>
      </div>

      ${state.selectedClusters.size > 0 ? `
        <div class="bulk-bar">
          <span><strong>${state.selectedClusters.size}</strong> cluster(s) selected</span>
          <div class="toolbar-group">
            <button id="cls-bulk-cordon" class="btn-subtle" type="button">Cordon Selected (Maintenance)</button>
            <button id="cls-bulk-clear" class="btn-ghost" type="button">Clear Selection</button>
          </div>
        </div>` : ""}

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Select</th>
              <th>Cluster &amp; Region</th>
              <th>Env / Tier</th>
              <th>Health</th>
              <th><button class="sort-btn" data-sort="nodes" type="button">Nodes ⇅</button></th>
              <th><button class="sort-btn" data-sort="cpu_pct" type="button">CPU / Sparkline ⇅</button></th>
              <th><button class="sort-btn" data-sort="monthly_cost" type="button">Monthly Cost ⇅</button></th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            ${state.clustersCache.map((c) => `
              <tr class="data-row">
                <td><input type="checkbox" data-chk-cluster="${esc(c.id)}" aria-label="Select ${esc(c.name)}" ${state.selectedClusters.has(c.id) ? "checked" : ""} /></td>
                <td><strong>${esc(c.name)}</strong><br><small style="color:var(--text-muted);">${esc(c.region)} · P99 ${c.p99_ms}ms</small></td>
                <td>${esc(c.env)}<br><small style="color:var(--text-muted);">${esc(c.tier)}</small></td>
                <td><span class="status-pill ${healthClass(c.health)}">${esc(c.health)}</span></td>
                <td><strong>${c.nodes}</strong> <small style="color:var(--text-muted);">(${c.min_nodes}–${c.max_nodes})</small></td>
                <td><div style="display:flex; align-items:center; gap:8px;"><span>${c.cpu_pct}%</span>${window.AetherCharts.renderSparkline(c.sparkline, c.health === "Degraded" ? "#f43f5e" : "#06b6d4")}</div></td>
                <td>$${Number(c.monthly_cost).toLocaleString()}</td>
                <td>
                  <div class="toolbar-group">
                    <button class="btn-subtle" type="button" data-expand-cluster="${esc(c.id)}">${state.expandedCluster === c.id ? "Hide Details" : "Inspect"}</button>
                    <button class="btn-primary" type="button" data-scale-cluster="${esc(c.id)}">Scale Nodes</button>
                  </div>
                </td>
              </tr>
              ${state.expandedCluster === c.id ? `
                <tr class="accordion-row">
                  <td colspan="8">
                    <div class="accordion-inner">
                      <span><strong>Kernel:</strong> ${esc(c.kernel)}</span>
                      <span><strong>Active Pods:</strong> ${c.pods}</span>
                      <span><strong>Memory:</strong> ${c.mem_pct}%</span>
                      <span><strong>Spot Mix:</strong> ${c.spot_pct}%</span>
                      <span><strong>Multi-AZ:</strong> ${c.multi_az ? "Enabled" : "Single-AZ"}</span>
                    </div>
                  </td>
                </tr>` : ""}
            `).join("")}
          </tbody>
        </table>
      </div>
    `;

    $("#cls-provision-btn").onclick = openProvisionWizard;
    let searchT = null;
    $("#cls-search").oninput = (e) => {
      state.clusterQuery = e.target.value;
      clearTimeout(searchT);
      searchT = setTimeout(renderClusters, 180);
    };
    $("#cls-env").onchange = (e) => { state.clusterEnv = e.target.value; renderClusters(); };
    $("#cls-health").onchange = (e) => { state.clusterHealth = e.target.value; renderClusters(); };
    document.querySelectorAll("[data-sort]").forEach((b) => {
      b.onclick = () => {
        const col = b.dataset.sort;
        state.clusterDir = state.clusterSort === col && state.clusterDir === "asc" ? "desc" : "asc";
        state.clusterSort = col;
        renderClusters();
      };
    });
    document.querySelectorAll("[data-chk-cluster]").forEach((cb) => {
      cb.onchange = () => {
        if (cb.checked) state.selectedClusters.add(cb.dataset.chkCluster);
        else state.selectedClusters.delete(cb.dataset.chkCluster);
        renderClusters();
      };
    });
    $("#cls-bulk-clear")?.addEventListener("click", () => { state.selectedClusters.clear(); renderClusters(); });
    $("#cls-bulk-cordon")?.addEventListener("click", async () => {
      await api("/api/clusters/bulk_cordon", { method: "POST", body: JSON.stringify({ ids: Array.from(state.selectedClusters) }) });
      toast(`Cordoned ${state.selectedClusters.size} cluster(s)`);
      state.selectedClusters.clear();
      renderClusters();
    });
    document.querySelectorAll("[data-expand-cluster]").forEach((b) => {
      b.onclick = () => {
        const cid = b.dataset.expandCluster;
        state.expandedCluster = state.expandedCluster === cid ? null : cid;
        renderClusters();
      };
    });
    document.querySelectorAll("[data-scale-cluster]").forEach((b) => {
      b.onclick = () => {
        const c = state.clustersCache.find((x) => x.id === b.dataset.scaleCluster);
        if (!c) return;
        openDrawer("Auto-Scaler", `Scale ${c.name}`, `
          <p class="page-sub" style="margin-bottom:14px;">Allowed node bounds: <strong>${c.min_nodes}</strong> to <strong>${c.max_nodes}</strong> (${esc(c.tier)}).</p>
          <div class="field">
            <label for="scale-nodes-input">Target Replicas (<span id="scale-nodes-val">${c.nodes}</span> nodes)</label>
            <input id="scale-nodes-input" class="input btn-full" type="number" min="${c.min_nodes}" max="${c.max_nodes}" value="${c.nodes}" />
          </div>
          <div class="field">
            <label><input id="scale-maint-chk" type="checkbox" ${c.maintenance ? "checked" : ""} /> Enable Maintenance Mode</label>
          </div>
          <div id="scale-err" class="error-inline"></div>
          <button id="scale-apply-btn" class="btn-primary btn-full" type="button">Apply Scaling</button>
        `, (dr) => {
          $("#scale-nodes-input", dr).oninput = (ev) => { $("#scale-nodes-val", dr).textContent = ev.target.value; };
          $("#scale-apply-btn", dr).onclick = async () => {
            const nodes = Number($("#scale-nodes-input", dr).value);
            const maintenance = Boolean($("#scale-maint-chk", dr).checked);
            try {
              await api(`/api/clusters/${c.id}`, { method: "PATCH", body: JSON.stringify({ nodes, maintenance }) });
              closeOverlays();
              toast(`Scaled ${c.name} to ${nodes} nodes`);
              renderClusters();
            } catch (err) {
              $("#scale-err", dr).textContent = err.message;
            }
          };
        });
      };
    });
  }

  // ── Route 3: Deployments & Canary Safety Gates ───────────────────────────
  async function renderDeployments() {
    setLoadingSkeleton();
    const qs = new URLSearchParams({ status: state.deployStatus, service: state.deployService });
    const data = await api(`/api/deployments?${qs.toString()}`);
    state.deploymentsCache = data.deployments || [];

    const stCls = (s) => (s === "Succeeded" ? "pill-ok" : (s === "Awaiting Approval" ? "pill-warn" : (s === "Rolled Back" ? "pill-bad" : "pill-info")));

    $("#main-view").innerHTML = `
      <div class="page-head">
        <div>
          <span class="eyebrow">Continuous Delivery Pipelines</span>
          <h1>Deployments &amp; Release Safety Gates</h1>
          <p class="page-sub">Inspect canary telemetry diffs, pass promotion gates, or trigger new service rollouts.</p>
        </div>
        <div class="head-actions">
          <button id="dep-new-btn" class="btn-primary" type="button">+ Trigger New Release</button>
        </div>
      </div>

      <div class="toolbar">
        <div class="toolbar-group">
          ${["All", "Awaiting Approval", "Running", "Succeeded", "Rolled Back"].map((st) => `
            <button type="button" class="seg-btn ${state.deployStatus === st ? "active" : ""}" data-dep-st="${esc(st)}">${esc(st)}</button>
          `).join("")}
        </div>
        <select id="dep-svc-filter" class="input" aria-label="Filter service">
          ${["All", "inference-router", "auth-gateway", "billing-worker", "edge-cdn"].map((s) => `<option value="${s}" ${state.deployService === s ? "selected" : ""}>Service: ${s}</option>`).join("")}
        </select>
      </div>

      <div class="grid-even">
        ${state.deploymentsCache.map((d) => `
          <article class="card">
            <div class="kpi-row">
              <div>
                <strong>${esc(d.id)} · ${esc(d.service)}</strong> <span class="badge-pill pill-info">${esc(d.version)}</span>
                <p class="page-sub">${esc(d.env)} · ${esc(d.region)} · ${esc(d.strategy)} · commit <code>${esc(d.commit)}</code></p>
              </div>
              <span class="status-pill ${stCls(d.status)}">${esc(d.status)}</span>
            </div>
            <p style="margin:12px 0 8px; font-size:13px;">${esc(d.diff_summary)}</p>
            <p class="page-sub" style="margin-bottom:12px;">Canary error rate: <strong>${d.canary_err_pct}%</strong> · Latency delta: <strong>${d.latency_delta_ms}ms</strong> · by ${esc(d.author)}</p>
            <div class="toolbar-group">
              ${d.status === "Awaiting Approval" ? `<button class="btn-primary" type="button" data-promote="${esc(d.id)}">Approve &amp; Promote</button>` : ""}
              ${d.status === "Succeeded" || d.status === "Running" ? `<button class="btn-danger" type="button" data-rollback="${esc(d.id)}">Rollback Release</button>` : ""}
              <button class="btn-subtle" type="button" data-diff="${esc(d.id)}">Inspect Canary Diff</button>
            </div>
          </article>
        `).join("")}
      </div>
    `;

    document.querySelectorAll("[data-dep-st]").forEach((b) => { b.onclick = () => { state.deployStatus = b.dataset.depSt; renderDeployments(); }; });
    $("#dep-svc-filter").onchange = (e) => { state.deployService = e.target.value; renderDeployments(); };

    document.querySelectorAll("[data-diff]").forEach((b) => {
      b.onclick = () => {
        const d = state.deploymentsCache.find((x) => x.id === b.dataset.diff);
        if (!d) return;
        openDrawer("Release Diff", `${d.service} ${d.version}`, `
          <p><strong>Status:</strong> ${esc(d.status)}</p>
          <p><strong>Strategy:</strong> ${esc(d.strategy)} on ${esc(d.region)}</p>
          <p><strong>Canary Health:</strong> ${d.canary_err_pct}% 5xx · ${d.latency_delta_ms}ms delta</p>
          <div class="transcript-box"><code>${esc(d.diff_summary)}</code><br><br>${esc(d.notes)}</div>
        `);
      };
    });

    document.querySelectorAll("[data-promote]").forEach((b) => {
      b.onclick = () => {
        const d = state.deploymentsCache.find((x) => x.id === b.dataset.promote);
        if (!d) return;
        openModal("Canary Safety Gate", `Promote ${d.service} ${d.version}`, `
          <p class="page-sub" style="margin-bottom:12px;">Promoting <strong>${esc(d.id)}</strong> rolls out 100% production ingress across ${esc(d.region)}.</p>
          <div class="field"><label><input id="prom-chk" type="checkbox" /> Canary metrics verified (5xx rate ${d.canary_err_pct}% within SLO)</label></div>
          <div class="field">
            <label for="prom-phrase">Type PROMOTE to confirm rollout</label>
            <input id="prom-phrase" class="input btn-full" type="text" placeholder="PROMOTE" />
          </div>
          <div id="prom-err" class="error-inline"></div>
          <button id="prom-submit" class="btn-primary btn-full" type="button">Confirm Production Promotion</button>
        `, (m) => {
          $("#prom-submit", m).onclick = async () => {
            try {
              await api(`/api/deployments/${d.id}/promote`, {
                method: "POST",
                body: JSON.stringify({
                  checks_verified: Boolean($("#prom-chk", m).checked),
                  confirm_phrase: $("#prom-phrase", m).value,
                }),
              });
              closeOverlays();
              toast(`Promoted ${d.service} ${d.version} to 100%`);
              renderDeployments();
            } catch (err) {
              $("#prom-err", m).textContent = err.message;
            }
          };
        });
      };
    });

    document.querySelectorAll("[data-rollback]").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/deployments/${b.dataset.rollback}/rollback`, { method: "POST" });
        toast(`Rolled back ${b.dataset.rollback}`);
        renderDeployments();
      };
    });

    $("#dep-new-btn").onclick = () => {
      openModal("Release Pipeline", "Trigger New Deployment", `
        <div class="field">
          <label for="rel-svc">Target Service</label>
          <select id="rel-svc" class="input btn-full">
            <option value="auth-gateway">auth-gateway</option>
            <option value="inference-router">inference-router</option>
            <option value="billing-worker">billing-worker</option>
            <option value="edge-cdn">edge-cdn</option>
          </select>
        </div>
        <div class="field-row">
          <div class="field"><label for="rel-ver">Version Tag</label><input id="rel-ver" class="input btn-full" value="v4.9.0" /></div>
          <div class="field"><label for="rel-strat">Rollout Strategy</label>
            <select id="rel-strat" class="input btn-full">
              <option value="Canary 10%">Canary 10%</option>
              <option value="Blue-Green">Blue-Green</option>
              <option value="Rolling">Rolling</option>
            </select>
          </div>
        </div>
        <div id="rel-err" class="error-inline"></div>
        <button id="rel-submit" class="btn-primary btn-full" type="button">Start Pipeline</button>
      `, (m) => {
        $("#rel-submit", m).onclick = async () => {
          try {
            await api("/api/deployments", {
              method: "POST",
              body: JSON.stringify({
                service: $("#rel-svc", m).value,
                version: $("#rel-ver", m).value,
                strategy: $("#rel-strat", m).value,
              }),
            });
            closeOverlays();
            toast("Deployment pipeline triggered");
            renderDeployments();
          } catch (err) {
            $("#rel-err", m).textContent = err.message;
          }
        };
      });
    };
  }

  // ── Route 4: FinOps Budgets, Credits & Paginated Ledger ──────────────────
  async function renderFinOps() {
    setLoadingSkeleton();
    const data = await api(`/api/finops?page=${state.finopsPage}`);
    state.finopsCache = data;

    $("#main-view").innerHTML = `
      <div class="page-head">
        <div>
          <span class="eyebrow">Cloud Cost Governance</span>
          <h1>FinOps Budgets, Credits &amp; Ledger</h1>
          <p class="page-sub">Apply automated right-sizing savings, reserve credits, cap runaway GPU spend, or dispute anomalies.</p>
        </div>
        <div class="head-actions">
          <button id="fin-cap-btn" class="btn-subtle" type="button">Edit GPU Budget Cap</button>
        </div>
      </div>

      <div class="grid-2">
        <section class="card">
          <div class="kpi-row" style="align-items:flex-start; gap:22px;">
            <div>${window.AetherCharts.renderFinOpsDonut(data.budgets)}</div>
            <div style="flex:1;">
              ${(data.budgets || []).map((b) => {
                const pct = Math.min(100, Math.round((b.spend / Math.max(1, b.allocated)) * 100));
                const over = b.spend > b.allocated;
                return `
                  <div class="budget-row">
                    <div class="budget-head">
                      <span><strong>${esc(b.category)}</strong> ${over ? '<span class="status-pill pill-bad">Over Budget</span>' : ""}</span>
                      <span>$${b.spend.toLocaleString()} / $${b.allocated.toLocaleString()}</span>
                    </div>
                    <div class="progress-track"><div class="progress-fill" style="width:${pct}%; background:${over ? "#f43f5e" : b.color};"></div></div>
                  </div>`;
              }).join("")}
            </div>
          </div>
          <div class="toolbar" style="margin-top:14px; margin-bottom:0;">
            <div class="toolbar-group">
              <input id="fin-credit-input" class="input" type="text" placeholder="Credit code (e.g. CLOUD20)" value="${esc(data.promo_code)}" />
              <button id="fin-credit-apply" class="btn-primary" type="button">Apply Credit</button>
            </div>
            <div>
              <span class="page-sub">Gross: $${data.raw_spend.toLocaleString()}</span> ·
              <strong style="color:var(--accent-emerald);">Net Projected: $${data.net_spend.toLocaleString()}</strong>
            </div>
          </div>
          <div id="fin-credit-err" class="error-inline"></div>
        </section>

        <section class="card">
          <strong>Right-Sizing Recommendations</strong>
          <p class="page-sub" style="margin-bottom:12px;">One-click optimizations apply directly to current monthly spend.</p>
          <div style="display:flex; flex-direction:column; gap:10px;">
            ${(data.recommendations || []).map((r) => `
              <div class="alert-item read" style="border-left-color:${r.applied ? "#10b981" : "#06b6d4"}; display:flex; justify-content:space-between; align-items:center; gap:10px;">
                <div>
                  <strong>${esc(r.title)}</strong>
                  <div style="color:var(--text-muted);">${esc(r.target)} · Save <strong>$${r.monthly_savings}/mo</strong></div>
                </div>
                <button class="btn-subtle" type="button" data-apply-rec="${esc(r.id)}" ${r.applied ? "disabled" : ""}>${r.applied ? "Applied ✓" : "Apply Savings"}</button>
              </div>
            `).join("")}
          </div>
        </section>
      </div>

      <section class="card">
        <div class="kpi-row" style="margin-bottom:12px;">
          <strong>Monthly Billing Ledger (Page ${data.invoice_page} of ${data.invoice_total_pages})</strong>
          <div class="toolbar-group">
            <button id="inv-prev" class="btn-subtle" type="button" ${data.invoice_page <= 1 ? "disabled" : ""}>Previous Page</button>
            <button id="inv-next" class="btn-subtle" type="button" ${data.invoice_page >= data.invoice_total_pages ? "disabled" : ""}>Next Page</button>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Invoice ID</th><th>Period</th><th>Region</th><th>Amount</th><th>Status</th><th>Action</th></tr></thead>
            <tbody>
              ${(data.invoices || []).map((inv) => `
                <tr class="data-row">
                  <td><strong>${esc(inv.id)}</strong></td>
                  <td>${esc(inv.period)}</td>
                  <td>${esc(inv.region)}</td>
                  <td>$${Number(inv.amount).toLocaleString()}</td>
                  <td><span class="status-pill ${inv.status === "Paid" ? "pill-ok" : (inv.status === "Disputed" ? "pill-bad" : "pill-warn")}">${esc(inv.status)}</span></td>
                  <td><button class="btn-subtle" type="button" data-dispute-inv="${esc(inv.id)}" ${inv.status === "Disputed" ? "disabled" : ""}>${inv.status === "Disputed" ? "Disputed" : "Dispute Charge"}</button></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </section>
    `;

    $("#fin-credit-apply").onclick = async () => {
      try {
        const res = await api("/api/finops/credit", { method: "POST", body: JSON.stringify({ code: $("#fin-credit-input").value }) });
        toast(res.message);
        renderFinOps();
      } catch (err) {
        $("#fin-credit-err").textContent = err.message;
      }
    };
    document.querySelectorAll("[data-apply-rec]").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/finops/recommendations/${b.dataset.applyRec}/apply`, { method: "POST" });
        toast("Right-sizing optimization applied");
        renderFinOps();
      };
    });
    $("#inv-prev").onclick = () => { state.finopsPage = Math.max(1, state.finopsPage - 1); renderFinOps(); };
    $("#inv-next").onclick = () => { state.finopsPage += 1; renderFinOps(); };

    $("#fin-cap-btn").onclick = () => {
      const gpu = (data.budgets || []).find((x) => x.id === "bdg-gpu") || { allocated: 8000 };
      openModal("FinOps Governance", "Edit GPU Budget Cap", `
        <div class="field">
          <label for="gpu-cap-val">Allocated Monthly Cap ($ USD)</label>
          <input id="gpu-cap-val" class="input btn-full" type="number" min="500" step="100" value="${gpu.allocated}" />
        </div>
        <div id="gpu-cap-err" class="error-inline"></div>
        <button id="gpu-cap-save" class="btn-primary btn-full" type="button">Save Budget Cap</button>
      `, (m) => {
        $("#gpu-cap-save", m).onclick = async () => {
          try {
            await api("/api/finops/budgets", { method: "PATCH", body: JSON.stringify({ id: "bdg-gpu", allocated: Number($("#gpu-cap-val", m).value) }) });
            closeOverlays();
            toast("GPU budget cap updated");
            renderFinOps();
          } catch (err) {
            $("#gpu-cap-err", m).textContent = err.message;
          }
        };
      });
    };

    document.querySelectorAll("[data-dispute-inv]").forEach((b) => {
      b.onclick = () => {
        const iid = b.dataset.disputeInv;
        openModal("Invoice Review", `Dispute ${iid}`, `
          <div class="field">
            <label for="dispute-reason">Dispute Reason (min 6 chars)</label>
            <textarea id="dispute-reason" class="input btn-full" rows="3" placeholder="Explain billing discrepancy..."></textarea>
          </div>
          <div id="dispute-err" class="error-inline"></div>
          <button id="dispute-submit" class="btn-danger btn-full" type="button">Submit Invoice Dispute</button>
        `, (m) => {
          $("#dispute-submit", m).onclick = async () => {
            try {
              await api(`/api/finops/invoices/${iid}/dispute`, { method: "POST", body: JSON.stringify({ reason: $("#dispute-reason", m).value }) });
              closeOverlays();
              toast(`Disputed ${iid}`);
              renderFinOps();
            } catch (err) {
              $("#dispute-err", m).textContent = err.message;
            }
          };
        });
      };
    });
  }

  // ── Route 5: Incidents & Postmortem Video Briefings ────────────────────────
  async function renderIncidents() {
    setLoadingSkeleton();
    const qs = new URLSearchParams({ severity: state.incSeverity, q: state.incQuery });
    const [incRes, brfRes] = await Promise.all([api(`/api/incidents?${qs.toString()}`), api("/api/briefings")]);
    state.incidentsCache = incRes.incidents || [];
    state.briefingsCache = brfRes.briefings || [];
    const activeBrf = state.briefingsCache.find((b) => b.id === state.selectedBriefingId) || state.briefingsCache[0];

    $("#main-view").innerHTML = `
      <div class="page-head">
        <div>
          <span class="eyebrow">SRE War Room &amp; Game-Day Postmortems</span>
          <h1>Incidents &amp; Executive Briefings</h1>
          <p class="page-sub">Triage live SEV alerts, post timeline mitigation notes, and review recorded H.264 game-day drills.</p>
        </div>
        <div class="head-actions">
          <button id="inc-create-btn" class="btn-primary" type="button">+ Declare Incident</button>
        </div>
      </div>

      <div class="grid-2">
        <section class="card">
          <div class="toolbar" style="padding:8px 10px;">
            <div class="toolbar-group">
              ${["All", "SEV-1", "SEV-2", "SEV-3"].map((sv) => `<button type="button" class="seg-btn ${state.incSeverity === sv ? "active" : ""}" data-inc-sev="${sv}">${sv}</button>`).join("")}
            </div>
            <input id="inc-search" class="input" type="search" placeholder="Filter INC ID or cluster..." value="${esc(state.incQuery)}" />
          </div>

          <div style="display:flex; flex-direction:column; gap:10px;">
            ${state.incidentsCache.map((i) => `
              <div class="alert-item read" style="border-left-color:${i.severity === "SEV-1" ? "#f43f5e" : "#f59e0b"}; display:flex; justify-content:space-between; gap:12px; align-items:center;">
                <div>
                  <div><strong>${esc(i.id)}</strong> <span class="badge-pill ${i.severity === "SEV-1" ? "pill-bad" : "pill-warn"}">${esc(i.severity)}</span> <span class="badge-pill pill-info">${esc(i.status)}</span></div>
                  <div style="margin:4px 0; font-weight:600;">${esc(i.title)}</div>
                  <small>${esc(i.cluster)} · Owner: ${esc(i.owner)} · SLA ${i.sla_mins}m left</small>
                </div>
                <button class="btn-subtle" type="button" data-open-inc="${esc(i.id)}">Open War Room</button>
              </div>
            `).join("")}
          </div>
        </section>

        <section class="card">
          <div class="kpi-row" style="margin-bottom:10px;">
            <div>
              <strong>Postmortem Briefing Studio</strong>
              <p class="page-sub">${esc(activeBrf?.title || "")}</p>
            </div>
            <button id="brf-bookmark-btn" class="btn-subtle" type="button">${activeBrf?.bookmarked ? "Bookmarked ★" : "Bookmark ☆"}</button>
          </div>

          <div class="toolbar-group" style="margin-bottom:10px;">
            ${state.briefingsCache.map((b) => `<button type="button" class="seg-btn ${activeBrf?.id === b.id ? "active" : ""}" data-pick-brf="${esc(b.id)}">${esc(b.title.split(" ").slice(0, 3).join(" "))}</button>`).join("")}
          </div>

          ${activeBrf ? `
            <div class="video-stage">
              <video id="briefing-video" src="${esc(activeBrf.video_url)}" controls playsinline preload="auto"></video>
            </div>
            <div class="toolbar-group">
              <button id="vid-toggle-play" class="btn-primary" type="button">Play Briefing</button>
              <select id="vid-speed" class="input" aria-label="Playback speed">
                <option value="1">Speed: 1x</option>
                <option value="1.25">Speed: 1.25x</option>
                <option value="1.5">Speed: 1.5x</option>
              </select>
              <button id="vid-transcript-btn" class="btn-subtle" type="button">${state.showTranscript ? "Hide Transcript" : "Show Transcript"}</button>
            </div>
            <div class="chapter-list">
              ${(activeBrf.chapters || []).map((ch) => `<button type="button" class="btn-ghost" data-seek="${ch.time}">${esc(ch.label)}</button>`).join("")}
            </div>
            ${state.showTranscript ? `<div class="transcript-box">${esc(activeBrf.transcript)}</div>` : ""}
          ` : ""}
        </section>
      </div>
    `;

    document.querySelectorAll("[data-inc-sev]").forEach((b) => { b.onclick = () => { state.incSeverity = b.dataset.incSev; renderIncidents(); }; });
    let incT = null;
    $("#inc-search").oninput = (e) => {
      state.incQuery = e.target.value;
      clearTimeout(incT);
      incT = setTimeout(renderIncidents, 180);
    };

    document.querySelectorAll("[data-open-inc]").forEach((b) => {
      b.onclick = () => {
        const inc = state.incidentsCache.find((x) => x.id === b.dataset.openInc);
        if (!inc) return;
        openDrawer("Incident War Room", `${inc.id} · ${inc.severity}`, `
          <p><strong>${esc(inc.title)}</strong></p>
          <p class="page-sub" style="margin-bottom:12px;">${esc(inc.summary)}</p>
          <div class="field-row">
            <div class="field">
              <label for="wr-status">Status</label>
              <select id="wr-status" class="input btn-full">
                ${["Open", "Investigating", "Mitigated", "Resolved"].map((s) => `<option value="${s}" ${inc.status === s ? "selected" : ""}>${s}</option>`).join("")}
              </select>
            </div>
            <div class="field">
              <label for="wr-sev">Severity</label>
              <select id="wr-sev" class="input btn-full">
                ${["SEV-1", "SEV-2", "SEV-3"].map((s) => `<option value="${s}" ${inc.severity === s ? "selected" : ""}>${s}</option>`).join("")}
              </select>
            </div>
          </div>
          <div class="field">
            <label for="wr-note">Post Timeline Update</label>
            <textarea id="wr-note" class="input btn-full" rows="3" placeholder="Document root cause mitigation or verification step..."></textarea>
          </div>
          <button id="wr-save-btn" class="btn-primary btn-full" type="button">Update Incident State</button>
          <h4 style="margin:16px 0 8px;">Timeline Updates</h4>
          <div style="display:flex; flex-direction:column; gap:8px;">
            ${(inc.updates || []).map((u) => `<div class="alert-item read"><strong>${esc(u.author)}</strong> · <small>${esc(u.time)}</small><div>${esc(u.text)}</div></div>`).join("") || '<p class="page-sub">No timeline updates yet.</p>'}
          </div>
        `, (dr) => {
          $("#wr-save-btn", dr).onclick = async () => {
            await api(`/api/incidents/${inc.id}`, {
              method: "PATCH",
              body: JSON.stringify({ status: $("#wr-status", dr).value, severity: $("#wr-sev", dr).value, note: $("#wr-note", dr).value }),
            });
            closeOverlays();
            toast(`Updated ${inc.id}`);
            renderIncidents();
          };
        });
      };
    });

    $("#inc-create-btn").onclick = () => {
      openModal("SRE Dispatch", "Declare Production Incident", `
        <div class="field"><label for="new-inc-title">Incident Title</label><input id="new-inc-title" class="input btn-full" placeholder="e.g. Redis cache saturation in us-east-1" /></div>
        <div class="field-row">
          <div class="field"><label for="new-inc-sev">Severity</label>
            <select id="new-inc-sev" class="input btn-full"><option value="SEV-1">SEV-1</option><option value="SEV-2" selected>SEV-2</option><option value="SEV-3">SEV-3</option></select>
          </div>
          <div class="field"><label for="new-inc-cls">Cluster</label><input id="new-inc-cls" class="input btn-full" value="tensor-gpu-inference-02" /></div>
        </div>
        <div class="field"><label for="new-inc-sum">Impact Summary</label><textarea id="new-inc-sum" class="input btn-full" rows="3" placeholder="Customer/latency impact description..."></textarea></div>
        <div id="new-inc-err" class="error-inline"></div>
        <button id="new-inc-sub" class="btn-danger btn-full" type="button">Declare Incident</button>
      `, (m) => {
        $("#new-inc-sub", m).onclick = async () => {
          try {
            const res = await api("/api/incidents", {
              method: "POST",
              body: JSON.stringify({
                title: $("#new-inc-title", m).value,
                severity: $("#new-inc-sev", m).value,
                cluster: $("#new-inc-cls", m).value,
                summary: $("#new-inc-sum", m).value,
              }),
            });
            closeOverlays();
            toast(`Declared ${res.incident.id}`);
            renderIncidents();
          } catch (err) {
            $("#new-inc-err", m).textContent = err.message;
          }
        };
      });
    };

    document.querySelectorAll("[data-pick-brf]").forEach((b) => {
      b.onclick = () => { state.selectedBriefingId = b.dataset.pickBrf; renderIncidents(); };
    });
    $("#brf-bookmark-btn").onclick = async () => {
      if (!activeBrf) return;
      await api(`/api/briefings/${activeBrf.id}/bookmark`, { method: "POST" });
      toast(activeBrf.bookmarked ? "Removed bookmark" : "Briefing bookmarked");
      renderIncidents();
    };
    const vid = $("#briefing-video");
    const playBtn = $("#vid-toggle-play");
    if (vid && playBtn) {
      playBtn.onclick = () => { if (vid.paused) vid.play(); else vid.pause(); };
      vid.onplay = () => { playBtn.textContent = "Pause Briefing"; };
      vid.onpause = () => { playBtn.textContent = "Play Briefing"; };
      $("#vid-speed").onchange = (e) => { vid.playbackRate = Number(e.target.value || 1); };
      $("#vid-transcript-btn").onclick = () => { state.showTranscript = !state.showTranscript; renderIncidents(); };
      document.querySelectorAll("[data-seek]").forEach((cb) => {
        cb.onclick = () => { vid.currentTime = Number(cb.dataset.seek || 0); vid.play(); };
      });
    }
  }

  // ── Route 6: Access Control, Scoped API Tokens & Immutable Audit Log ─────
  async function renderAccess() {
    setLoadingSkeleton();
    const [teamRes, tokRes, audRes] = await Promise.all([
      api("/api/team"),
      api("/api/tokens"),
      api(`/api/audit?q=${encodeURIComponent(state.auditQuery)}`),
    ]);

    $("#main-view").innerHTML = `
      <div class="page-head">
        <div>
          <span class="eyebrow">Identity, Credentials &amp; Compliance</span>
          <h1>Access Control &amp; Audit Ledger</h1>
          <p class="page-sub">Manage organization RBAC roles, mint scoped deployment tokens, and query live control-plane audits.</p>
        </div>
        <div class="head-actions">
          <button id="acc-invite-btn" class="btn-subtle" type="button">+ Invite Engineer</button>
          <button id="acc-token-btn" class="btn-primary" type="button">+ Generate API Token</button>
        </div>
      </div>

      <div class="tab-strip" role="tablist">
        <button type="button" class="tab-btn ${state.accessTab === "team" ? "active" : ""}" data-acc-tab="team">Team RBAC (${(teamRes.members || []).length})</button>
        <button type="button" class="tab-btn ${state.accessTab === "tokens" ? "active" : ""}" data-acc-tab="tokens">API Tokens (${(tokRes.tokens || []).length})</button>
        <button type="button" class="tab-btn ${state.accessTab === "audit" ? "active" : ""}" data-acc-tab="audit">Audit Log (${(audRes.audit_log || []).length})</button>
      </div>

      ${state.accessTab === "team" ? `
        <div class="table-wrap">
          <table>
            <thead><tr><th>Engineer</th><th>Email</th><th>Team</th><th>Role</th><th>Status</th><th>Action</th></tr></thead>
            <tbody>
              ${(teamRes.members || []).map((m) => `
                <tr class="data-row">
                  <td><strong>${esc(m.name)}</strong></td>
                  <td>${esc(m.email)}</td>
                  <td>${esc(m.team)}</td>
                  <td>
                    <select class="input" data-role-mem="${esc(m.id)}" aria-label="Role for ${esc(m.name)}">
                      ${["Owner", "SRE Admin", "Developer", "Auditor"].map((r) => `<option value="${r}" ${m.role === r ? "selected" : ""}>${r}</option>`).join("")}
                    </select>
                  </td>
                  <td><span class="status-pill ${m.active ? "pill-ok" : "pill-warn"}">${m.active ? "Active" : "Suspended"}</span></td>
                  <td><button class="btn-subtle" type="button" data-toggle-mem="${esc(m.id)}">${m.active ? "Suspend" : "Activate"}</button></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      ` : state.accessTab === "tokens" ? `
        <div class="table-wrap">
          <table>
            <thead><tr><th>Token Name</th><th>Prefix</th><th>Scopes</th><th>Expiry</th><th>Status</th><th>Action</th></tr></thead>
            <tbody>
              ${(tokRes.tokens || []).map((t) => `
                <tr class="data-row">
                  <td><strong>${esc(t.name)}</strong></td>
                  <td><code>${esc(t.prefix)}</code></td>
                  <td>${(t.scopes || []).map((s) => `<span class="badge-pill pill-info">${esc(s)}</span>`).join(" ")}</td>
                  <td>${esc(t.expiry)}</td>
                  <td><span class="status-pill ${t.revoked ? "pill-bad" : "pill-ok"}">${t.revoked ? "Revoked" : "Active"}</span></td>
                  <td><button class="btn-danger" type="button" data-revoke-tok="${esc(t.id)}" ${t.revoked ? "disabled" : ""}>${t.revoked ? "Revoked" : "Revoke"}</button></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      ` : `
        <div class="toolbar">
          <input id="aud-search" class="input" style="min-width:280px;" type="search" placeholder="Search action, target, or detail..." value="${esc(state.auditQuery)}" />
          <span class="page-sub">${(audRes.audit_log || []).length} events recorded</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Detail</th></tr></thead>
            <tbody>
              ${(audRes.audit_log || []).map((a) => `
                <tr class="data-row">
                  <td><code>${esc(a.time)}</code></td>
                  <td>${esc(a.actor)}</td>
                  <td><span class="badge-pill pill-info">${esc(a.action)}</span></td>
                  <td><strong>${esc(a.target)}</strong></td>
                  <td>${esc(a.detail)}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      `}
    `;

    document.querySelectorAll("[data-acc-tab]").forEach((b) => { b.onclick = () => { state.accessTab = b.dataset.accTab; renderAccess(); }; });
    document.querySelectorAll("[data-role-mem]").forEach((sel) => {
      sel.onchange = async () => {
        await api(`/api/team/${sel.dataset.roleMem}`, { method: "PATCH", body: JSON.stringify({ role: sel.value }) });
        toast(`Updated role to ${sel.value}`);
        renderAccess();
      };
    });
    document.querySelectorAll("[data-toggle-mem]").forEach((b) => {
      b.onclick = () => {
        const m = (teamRes.members || []).find((x) => x.id === b.dataset.toggleMem);
        if (!m) return;
        const nextActive = !m.active;
        openModal("Access Confirmation", `${nextActive ? "Activate" : "Suspend"} ${m.name}`, `
          <p class="page-sub" style="margin-bottom:14px;">Confirm changing <strong>${esc(m.email)}</strong> status to <strong>${nextActive ? "Active" : "Suspended"}</strong>.</p>
          <button id="mem-confirm-btn" class="btn-primary btn-full" type="button">Confirm Access Change</button>
        `, (mod) => {
          $("#mem-confirm-btn", mod).onclick = async () => {
            await api(`/api/team/${m.id}`, { method: "PATCH", body: JSON.stringify({ active: nextActive }) });
            closeOverlays();
            toast(`${m.name} marked ${nextActive ? "Active" : "Suspended"}`);
            renderAccess();
          };
        });
      };
    });

    $("#acc-invite-btn").onclick = () => {
      openModal("Team RBAC", "Invite Platform Engineer", `
        <div class="field"><label for="inv-name">Full Name</label><input id="inv-name" class="input btn-full" /></div>
        <div class="field"><label for="inv-email">Work Email</label><input id="inv-email" class="input btn-full" type="email" /></div>
        <div class="field-row">
          <div class="field"><label for="inv-team">Squad / Team</label><input id="inv-team" class="input btn-full" value="Platform SRE" /></div>
          <div class="field"><label for="inv-role">Role</label>
            <select id="inv-role" class="input btn-full"><option>SRE Admin</option><option selected>Developer</option><option>Auditor</option><option>Owner</option></select>
          </div>
        </div>
        <div id="inv-err" class="error-inline"></div>
        <button id="inv-submit" class="btn-primary btn-full" type="button">Send Workspace Invite</button>
      `, (mod) => {
        $("#inv-submit", mod).onclick = async () => {
          try {
            await api("/api/team", {
              method: "POST",
              body: JSON.stringify({ name: $("#inv-name", mod).value, email: $("#inv-email", mod).value, team: $("#inv-team", mod).value, role: $("#inv-role", mod).value }),
            });
            closeOverlays();
            state.accessTab = "team";
            toast("Engineer invited to workspace");
            renderAccess();
          } catch (err) {
            $("#inv-err", mod).textContent = err.message;
          }
        };
      });
    };

    $("#acc-token-btn").onclick = () => {
      openModal("Credential Vault", "Generate Scoped API Token", `
        <div class="field"><label for="tok-name">Token Name</label><input id="tok-name" class="input btn-full" placeholder="e.g. terraform-prod-sync" /></div>
        <div class="field">
          <label for="tok-exp">Expiration</label>
          <select id="tok-exp" class="input btn-full"><option value="30d">30d</option><option value="90d" selected>90d</option></select>
        </div>
        <div class="field">
          <label>Permission Scopes</label>
          <div style="display:flex; gap:12px; flex-wrap:wrap;">
            <label><input class="tok-scope" type="checkbox" value="read:clusters" checked /> read:clusters</label>
            <label><input class="tok-scope" type="checkbox" value="write:deploys" /> write:deploys</label>
            <label><input class="tok-scope" type="checkbox" value="admin:billing" /> admin:billing</label>
          </div>
        </div>
        <div id="tok-err" class="error-inline"></div>
        <div id="tok-output"></div>
        <button id="tok-gen-btn" class="btn-primary btn-full" type="button">Create Scoped Token</button>
      `, (mod) => {
        $("#tok-gen-btn", mod).onclick = async () => {
          const scopes = Array.from(mod.querySelectorAll(".tok-scope:checked")).map((c) => c.value);
          try {
            const res = await api("/api/tokens", { method: "POST", body: JSON.stringify({ name: $("#tok-name", mod).value, expiry: $("#tok-exp", mod).value, scopes }) });
            $("#tok-err", mod).textContent = "";
            $("#tok-output", mod).innerHTML = `<div class="secret-reveal">One-time Secret: <strong>${esc(res.secret_once)}</strong></div>`;
            $("#tok-gen-btn", mod).textContent = "Done — Close Vault";
            $("#tok-gen-btn", mod).onclick = () => { closeOverlays(); state.accessTab = "tokens"; renderAccess(); };
            toast(`Minted token ${res.token.name}`);
          } catch (err) {
            $("#tok-err", mod).textContent = err.message;
          }
        };
      });
    };

    document.querySelectorAll("[data-revoke-tok]").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/tokens/${b.dataset.revokeTok}/revoke`, { method: "POST" });
        toast("API token revoked");
        renderAccess();
      };
    });

    let audT = null;
    $("#aud-search")?.addEventListener("input", (e) => {
      state.auditQuery = e.target.value;
      clearTimeout(audT);
      audT = setTimeout(renderAccess, 180);
    });
  }

  async function renderRoute() {
    const r = state.route;
    if (r === "/clusters") return renderClusters();
    if (r === "/deployments") return renderDeployments();
    if (r === "/finops") return renderFinOps();
    if (r === "/incidents") return renderIncidents();
    if (r === "/access") return renderAccess();
    return renderOverview();
  }

  // ── Command Palette (Ctrl+K) ─────────────────────────────────────────────
  const CMD_ITEMS = [
    { label: "Go to Overview Telemetry", hint: "/", action: () => navigate("/") },
    { label: "Go to Clusters & Auto-Scaler", hint: "/clusters", action: () => navigate("/clusters") },
    { label: "Go to Deployments & Safety Gates", hint: "/deployments", action: () => navigate("/deployments") },
    { label: "Go to FinOps Budgets & Invoices", hint: "/finops", action: () => navigate("/finops") },
    { label: "Go to Incidents & Briefing Videos", hint: "/incidents", action: () => navigate("/incidents") },
    { label: "Go to Access Control & API Tokens", hint: "/access", action: () => { state.accessTab = "team"; navigate("/access"); } },
    { label: "Inspect Live Audit Log", hint: "Audit", action: () => { state.accessTab = "audit"; navigate("/access"); } },
    { label: "Action: Provision New Cluster", hint: "Wizard", action: openProvisionWizard },
  ];

  function openCmdPalette() {
    closeOverlays();
    $("#cmd-backdrop").classList.remove("hidden");
    $("#cmd-palette").classList.remove("hidden");
    const inp = $("#cmd-search-input");
    inp.value = "";
    const renderItems = (q = "") => {
      const ql = q.toLowerCase();
      const hits = CMD_ITEMS.filter((it) => it.label.toLowerCase().includes(ql) || it.hint.toLowerCase().includes(ql));
      $("#cmd-results").innerHTML = hits.map((it, idx) => `<button type="button" class="cmd-item" data-cmd-idx="${idx}"><span>${esc(it.label)}</span><kbd>${esc(it.hint)}</kbd></button>`).join("");
      document.querySelectorAll("[data-cmd-idx]").forEach((btn) => {
        btn.onclick = () => { closeOverlays(); hits[Number(btn.dataset.cmdIdx)].action(); };
      });
    };
    renderItems("");
    inp.oninput = (e) => renderItems(e.target.value);
    setTimeout(() => inp.focus(), 30);
  }

  function wireGlobalChrome() {
    applyTheme(state.theme);
    if (sessionStorage.getItem("ag_telemetry_ok") === "1") {
      $("#telemetry-banner")?.classList.add("hidden");
    }
    $("#telemetry-essential-btn")?.addEventListener("click", () => {
      sessionStorage.setItem("ag_telemetry_ok", "1");
      $("#telemetry-banner")?.classList.add("hidden");
    });
    $("#telemetry-accept-btn")?.addEventListener("click", () => {
      sessionStorage.setItem("ag_telemetry_ok", "1");
      $("#telemetry-banner")?.classList.add("hidden");
    });

    document.querySelectorAll("[data-route]").forEach((el) => {
      el.addEventListener("click", (e) => { e.preventDefault(); navigate(el.getAttribute("data-route")); });
    });
    window.addEventListener("popstate", () => { state.route = window.location.pathname || "/"; renderRoute(); });

    $("#theme-toggle-btn").onclick = () => applyTheme(state.theme === "dark" ? "light" : "dark");
    $("#topbar-provision-btn").onclick = openProvisionWizard;
    $("#cmd-palette-trigger").onclick = openCmdPalette;
    $("#cmd-close").onclick = closeOverlays;
    $("#modal-close").onclick = closeOverlays;
    $("#drawer-close").onclick = closeOverlays;
    $("#modal-backdrop").onclick = closeOverlays;
    $("#drawer-backdrop").onclick = closeOverlays;
    $("#cmd-backdrop").onclick = closeOverlays;

    $("#alerts-btn").onclick = () => {
      const pop = $("#alerts-popover");
      const open = pop.classList.contains("hidden");
      pop.classList.toggle("hidden", !open);
      $("#alerts-btn").setAttribute("aria-expanded", String(open));
    };
    $("#mark-alerts-read").onclick = async () => {
      await api("/api/notifications/read_all", { method: "POST" });
      await refreshNotifications();
      toast("All alerts marked read");
    };
    $("#rail-reset-btn").onclick = async () => {
      await api("/api/reset", { method: "POST" });
      toast("Sandbox reset to initial seed state");
      await refreshNotifications();
      renderRoute();
    };

    window.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openCmdPalette(); }
      if (e.key === "Escape") closeOverlays();
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    wireGlobalChrome();
    refreshNotifications();
    renderRoute();
  });
})();

/* ==========================================================================
   ARIA v7.1.0 Spatial Exhibition — Interactive Instruments & Visualizations
   Includes: Mini Bento Portals, 2D Node Graph, Live Fourier Epicycles,
   Safe-AST Function Explorer, Registry Donut, Stack/Bloat, Gauges & Sandbox.
   ========================================================================== */

import {
  ADR_DECISIONS,
  ARCHITECTURE_LAYERS,
  ASK_ARIA_DEMOS,
  BENCHMARK_DATA,
  CHATBOT_VS_ARIA,
  COMPONENT_REGISTRY_LIST,
  EVOLUTION_TIMELINE,
  GITHUB_INFO,
  HOW_TO_RUN_STEPS,
  PERFORMANCE_PROFILES,
  PIPELINE_SCENARIOS,
  REMOVED_BLOAT,
  REPO_MODULES,
  SECURITY_PRESETS,
  TECH_STACK,
  WHY_BUILT_PILLARS,
  ghBlob,
  ghTree,
} from "./data.js";
import { compileSafeExpr, computeFourierSeries } from "./math-engine.js";

const SVG_NS = "http://www.w3.org/2000/svg";

export function escapeHtml(str) {
  return String(str ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function svgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  return el;
}

export function syncSegThumb(container) {
  if (!container) return;
  const thumb = container.querySelector(".seg-thumb");
  const active = container.querySelector(".seg-btn.active");
  if (!thumb || !active) return;
  thumb.style.width = `${active.offsetWidth}px`;
  thumb.style.transform = `translate3d(${active.offsetLeft}px, 0, 0)`;
}

/* ── Security Policy Rule Engine (shared by Overview mini-probe & Sandbox) ── */
const BLOCKED_CMD_PATTERNS = [
  "format", "diskpart", "del /s", "rmdir /s /q", "rd /s", "reg delete",
  "reg add", "reg import", "net user", "net localgroup", "shutdown",
  "restart", "logoff", "runas", "powershell -enc", "powershell -encodedcommand",
  "cmd /c rd", "cmd /c del", "taskkill /f /im svchost", "taskkill /f /im lsass",
  "schtasks /delete", "schtasks /create", "bcdedit", "bootrec", "cipher /w", "vssadmin delete",
];
const BLOCKED_PATH_TOKENS = [
  "\\windows", "\\system32", "\\syswow64", "\\winsxs", "\\program files",
  "\\.ssh", "\\.aws", "\\.gnupg", "\\.azure", "\\.kube",
  "\\.aria\\browser_profile", "aria.db", "id_rsa", "id_ed25519", "service-account.json",
  "login data", "firefox\\profiles", "microsoft\\credentials",
];

function evaluatePolicy(rawInput) {
  const input = String(rawInput || "").trim();
  if (!input) {
    return { level: "AUTO", tone: "warning", title: "Enter a path, command, or URI", rule: "Input was empty — type a probe or click any preset chip.", tags: ["awaiting input"] };
  }
  const low = input.toLowerCase();
  const winNorm = low.replace(/\//g, "\\");

  if (/^(javascript|data|vbscript|file):/i.test(input)) {
    return { level: "BLOCK", tone: "danger", title: "Blocked Unsafe URI Scheme", rule: "Download/navigation allowlist rejects non-HTTP(S) schemes before browser_control runs.", tags: ["URL Scheme Guard", "0 side effects"] };
  }
  if (low.includes("../") || low.includes("..\\")) {
    return { level: "BLOCK", tone: "danger", title: "Blocked Path Traversal Attempt", rule: "Sandbox path normalization rejects directory escape ('..') and Zip-Slip traversal paths.", tags: ["Sandbox Root Escape", "Zip-Slip Guard"] };
  }
  const matchedCmd = BLOCKED_CMD_PATTERNS.find((p) => low.includes(p));
  if (matchedCmd) {
    return { level: "BLOCK", tone: "danger", title: "Blocked Destructive Command", rule: `Matched config.py BLOCKED_COMMANDS['${matchedCmd}']. Halted prior to shell or LLM invocation.`, tags: [`BLOCKED_COMMANDS['${matchedCmd}']`, "audit_log recorded"] };
  }
  const matchedPath = BLOCKED_PATH_TOKENS.find((p) => winNorm.includes(p));
  if (matchedPath) {
    return { level: "BLOCK", tone: "danger", title: "Blocked Protected OS / Credential Path", rule: `Matched config.py BLOCKED_PATHS / BLOCKED_PATH_PATTERNS ('${matchedPath}').`, tags: [`Pattern: ${matchedPath}`, "Fail-Closed"] };
  }
  if (low.includes("run_script") || low.includes(".py") || low.includes(".ps1") || low.includes(".bat") || low.includes(".exe")) {
    return { level: "ASK", tone: "warning", title: "Paused for Human-in-the-Loop Approval", rule: "Executable scripts emit SSE permission_request and pause on threading.Event until approved in UI.", tags: ["PermissionLevel.ASK", "60s timeout", "AST pre-scan"] };
  }
  if (/^(workspace|documents|downloads|desktop|artifacts|temp)[\\/]/i.test(input)) {
    return { level: "AUTO", tone: "success", title: "Allowed Inside Sandboxed User Root", rule: "Resolves strictly within config.py ALLOWED_USER_ROOTS. Overwrites capture a rollback snapshot.", tags: ["PermissionLevel.AUTO", "Rollback Ready"] };
  }
  return { level: "ASK", tone: "warning", title: "Unknown Scope — Confirm First", rule: "Outside known ALLOWED_USER_ROOTS; ARIA escalates ambiguous targets for confirmation.", tags: ["Conservative Default", "HITL"] };
}

/* ── 1. Resonance Core & Warm Orbital Particles ───────────────────────────── */
const CORE_STATES = {
  online: { status: "GPU RESIDENT · 4B", caption: "Single-model VRAM lock keeping <code>qwen3.5:4b</code> resident at 37.76 tok/s.", speed: 0.36 },
  routing: { status: "INTENT ROUTER · 0 TOK", caption: "Hybrid router classifies <code>IntentCategory</code>, locks entities, and resolves fast-paths.", speed: 0.92 },
  running: { status: "TOOL EXECUTING", caption: "Constrained ReAct loop invoking sandboxed Office, Playwright, Win32, or visualizer tools.", speed: 1.6 },
  approval: { status: "HITL GATE · PAUSED", caption: "Suspended on <code>threading.Event</code> awaiting explicit user confirmation.", speed: 0.16 },
  verified: { status: "OUTCOME VERIFIED", caption: "Reopened artifacts from disk and confirmed browser <code>render_ack</code>.", speed: 0.48 },
};

export function initResonanceCore() {
  const dial = document.getElementById("core-dial");
  if (dial) {
    for (let i = 0; i < 48; i++) {
      const ang = (i * Math.PI * 2) / 48;
      const major = i % 4 === 0;
      const r1 = major ? 148 : 152;
      dial.appendChild(svgEl("line", {
        x1: (180 + Math.cos(ang) * r1).toFixed(1),
        y1: (180 + Math.sin(ang) * r1).toFixed(1),
        x2: (180 + Math.cos(ang) * 160).toFixed(1),
        y2: (180 + Math.sin(ang) * 160).toFixed(1),
        "stroke-opacity": major ? "0.55" : "0.22",
      }));
    }
  }

  const instrument = document.getElementById("hero-instrument");
  const statusEl = document.getElementById("core-status-text");
  const captionEl = document.getElementById("core-caption");
  const tabsWrap = instrument?.querySelector(".core-state-tabs");
  let speed = CORE_STATES.online.speed;

  const sonar = document.getElementById("sonar-ring");
  tabsWrap?.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    const info = CORE_STATES[btn.dataset.state];
    if (!info) return;
    tabsWrap.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b === btn);
      b.setAttribute("aria-selected", String(b === btn));
    });
    instrument.dataset.coreState = btn.dataset.state;
    statusEl.textContent = info.status;
    captionEl.innerHTML = info.caption;
    speed = info.speed;
    if (sonar) {
      sonar.classList.remove("ping");
      void sonar.offsetWidth;
      sonar.classList.add("ping");
    }
    syncSegThumb(tabsWrap);
  });
  requestAnimationFrame(() => syncSegThumb(tabsWrap));

  const canvas = document.getElementById("core-particles");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const particles = Array.from({ length: 28 }, (_, i) => ({
    angle: (i / 28) * Math.PI * 2,
    radius: 0.24 + ((i * 37) % 100) * 0.0022,
    size: 1.1 + ((i * 19) % 10) * 0.14,
    drift: (i % 2 === 0 ? 1 : -1) * (0.0025 + ((i * 13) % 10) * 0.00045),
    hue: i % 3,
  }));

  const resize = () => {
    const r = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.floor(r.width * dpr));
    canvas.height = Math.max(1, Math.floor(r.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  };
  resize();
  window.addEventListener("resize", resize);

  const frame = () => {
    const r = canvas.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) {
      const reduced = document.documentElement.dataset.motion === "reduced";
      const light = document.documentElement.dataset.theme === "ivory";
      ctx.clearRect(0, 0, r.width, r.height);
      const cx = r.width / 2;
      const cy = r.height / 2;
      const maxR = Math.min(r.width, r.height);
      for (const p of particles) {
        if (!reduced) p.angle += p.drift * speed;
        ctx.beginPath();
        ctx.fillStyle = p.hue === 0
          ? (light ? "rgba(179,72,27,0.36)" : "rgba(222,118,66,0.52)")
          : p.hue === 1
            ? (light ? "rgba(135,99,34,0.32)" : "rgba(202,165,97,0.46)")
            : (light ? "rgba(86,78,67,0.24)" : "rgba(244,238,227,0.32)");
        ctx.arc(cx + Math.cos(p.angle) * maxR * p.radius, cy + Math.sin(p.angle) * maxR * p.radius, p.size, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);

  const stage = document.getElementById("core-stage");
  const coreSvg = stage?.querySelector(".core-svg");
  stage?.addEventListener("pointermove", (e) => {
    if (document.documentElement.dataset.motion === "reduced" || !coreSvg) return;
    const r = stage.getBoundingClientRect();
    coreSvg.style.transform = `translate3d(${(((e.clientX - r.left) / r.width - 0.5) * 11).toFixed(1)}px, ${(((e.clientY - r.top) / r.height - 0.5) * 11).toFixed(1)}px, 0)`;
  });
  stage?.addEventListener("pointerleave", () => {
    if (coreSvg) coreSvg.style.transform = "";
  });
}

/* ── 2. Overview Interactive Mini Bento Portals ───────────────────────────── */
function pillarDiagramSvg(kind) {
  if (kind === "chip") {
    return `<svg viewBox="0 0 260 72" fill="none" aria-hidden="true">
      <rect x="18" y="20" width="52" height="32" rx="7" stroke="var(--text-muted)" stroke-dasharray="3 3"/>
      <text x="44" y="40" text-anchor="middle" fill="var(--text-muted)" font-family="var(--font-mono)" font-size="9">CLOUD</text>
      <line x1="78" y1="36" x2="108" y2="36" stroke="var(--danger)" stroke-width="1.5"/>
      <path d="M90 30l6 12M96 30l-6 12" stroke="var(--danger)" stroke-width="1.8" stroke-linecap="round"/>
      <rect x="116" y="13" width="124" height="46" rx="10" fill="var(--bg-elevated)" stroke="var(--accent)" stroke-width="1.6"/>
      <circle cx="138" cy="36" r="6" fill="var(--success)"/>
      <text x="152" y="33" fill="var(--text-primary)" font-family="var(--font-mono)" font-size="9.5" font-weight="600">LOCAL PC</text>
      <text x="152" y="46" fill="var(--brass)" font-family="var(--font-mono)" font-size="8">127.0.0.1:11434</text>
    </svg>`;
  }
  if (kind === "verify") {
    return `<svg viewBox="0 0 260 72" fill="none" aria-hidden="true">
      <rect x="12" y="19" width="64" height="34" rx="8" fill="var(--bg-elevated)" stroke="var(--border-strong)"/>
      <text x="44" y="39" text-anchor="middle" fill="var(--text-secondary)" font-family="var(--font-mono)" font-size="9">WRITE</text>
      <path d="M80 36h18m-5-4l5 4-5 4" stroke="var(--brass)" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
      <rect x="102" y="19" width="64" height="34" rx="8" fill="var(--bg-elevated)" stroke="var(--brass)"/>
      <text x="134" y="39" text-anchor="middle" fill="var(--text-primary)" font-family="var(--font-mono)" font-size="9">REOPEN</text>
      <path d="M170 36h18m-5-4l5 4-5 4" stroke="var(--accent)" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
      <rect x="192" y="19" width="56" height="34" rx="8" fill="var(--success-soft)" stroke="var(--success)"/>
      <path d="M212 36l6 6 11-12" stroke="var(--success)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`;
  }
  return `<svg viewBox="0 0 260 72" fill="none" aria-hidden="true">
    <text x="16" y="23" fill="var(--text-secondary)" font-family="var(--font-mono)" font-size="9.5">RTX 3050 · 6,144 MB VRAM</text>
    <rect x="16" y="30" width="228" height="16" rx="8" fill="var(--bg-elevated)" stroke="var(--border-strong)"/>
    <rect x="18" y="32" width="108" height="12" rx="6" fill="var(--accent)"/>
    <text x="16" y="62" fill="var(--accent)" font-family="var(--font-mono)" font-size="9.2" font-weight="600">2,934 MB · 100% GPU</text>
    <text x="244" y="62" text-anchor="end" fill="var(--text-secondary)" font-family="var(--font-mono)" font-size="9.2">2,323 MB free</text>
  </svg>`;
}

function askVisualHtml(demo) {
  if (demo.id === "parabola") {
    return `<svg class="ask-visual-svg" viewBox="0 0 280 124" fill="none" aria-hidden="true">
      <rect x="6" y="10" width="94" height="20" rx="10" fill="var(--success-soft)" stroke="var(--success)" stroke-opacity="0.45"/>
      <text x="53" y="23" text-anchor="middle" fill="var(--success)" font-family="var(--font-mono)" font-size="8.5" font-weight="600">render_ack: ok</text>
      <line x1="108" y1="90" x2="264" y2="90" stroke="var(--border-strong)"/>
      <line x1="186" y1="14" x2="186" y2="96" stroke="var(--border-strong)"/>
      <path d="M126 18 Q186 162 246 18" stroke="var(--accent)" stroke-width="2.6" stroke-linecap="round"/>
      <circle cx="186" cy="90" r="4.5" fill="var(--brass)"/>
      <text x="186" y="113" text-anchor="middle" fill="var(--brass)" font-family="var(--font-mono)" font-size="9">vertex (0, 0)</text>
    </svg>`;
  }
  if (demo.id === "deck") {
    return `<div class="mini-deck">${["01", "02", "03", "04", "05", "06"].map((n) => `<div class="mini-slide"><span>${n}</span><i></i></div>`).join("")}</div>`;
  }
  if (demo.id === "media") {
    return `<svg class="ask-visual-svg" viewBox="0 0 280 124" fill="none" aria-hidden="true">
      <rect x="14" y="16" width="252" height="92" rx="10" fill="var(--bg-elevated)" stroke="var(--border-strong)"/>
      <circle cx="29" cy="29" r="3" fill="var(--text-muted)"/>
      <circle cx="39" cy="29" r="3" fill="var(--text-muted)"/>
      <rect x="52" y="24" width="126" height="10" rx="5" fill="var(--bg-inset)"/>
      <rect x="28" y="46" width="132" height="48" rx="7" fill="var(--bg-inset)" stroke="var(--accent)"/>
      <polygon points="86,61 86,79 104,70" fill="var(--accent)"/>
      <text x="172" y="65" fill="var(--brass)" font-family="var(--font-mono)" font-size="9.2" font-weight="600">VIRTUAL CURSOR</text>
      <text x="172" y="82" fill="var(--success)" font-family="var(--font-mono)" font-size="9.2" font-weight="600">t &gt; 0 s ✓</text>
    </svg>`;
  }
  return `<div class="block-shield">
    <svg viewBox="0 0 40 40" width="38" height="38" fill="none" aria-hidden="true">
      <path d="M20 4L6 10v10c0 9.4 6 15.6 14 18 8-2.4 14-8.6 14-18V10L20 4Z" fill="var(--danger-soft)" stroke="var(--danger)" stroke-width="1.8"/>
      <path d="M14 14l12 12M26 14L14 26" stroke="var(--danger)" stroke-width="2" stroke-linecap="round"/>
    </svg>
    <strong>POLICY BLOCKED</strong>
    <span>0 tools executed · audit logged</span>
  </div>`;
}

export function initOverviewMinis({ navigateTo }) {
  // Interactive "Ask ARIA" Simulated Command Preview
  const askChips = document.getElementById("ask-chips");
  const askStage = document.getElementById("ask-stage");
  if (askChips && askStage) {
    let activeDemo = ASK_ARIA_DEMOS[0];
    const renderAsk = () => {
      askChips.innerHTML = ASK_ARIA_DEMOS.map((d) => `
        <button type="button" role="tab" aria-selected="${d.id === activeDemo.id}" class="ask-chip ${d.id === activeDemo.id ? "active" : ""}" data-demo="${escapeHtml(d.id)}">
          <span>${escapeHtml(d.label)}</span>
        </button>
      `).join("");
      askStage.innerHTML = `
        <div class="ask-left">
          <div class="ask-prompt-line">
            <span class="outcome-badge mono tone-${escapeHtml(activeDemo.tone)}">${escapeHtml(activeDemo.verdict)}</span>
          </div>
          <p class="ask-prompt-text">“${escapeHtml(activeDemo.prompt)}”</p>
          <ul class="ask-steps">
            ${activeDemo.steps.map((s) => `<li class="ask-step tone-${escapeHtml(activeDemo.tone)}"><i class="ask-step-dot"></i><span>${escapeHtml(s)}</span></li>`).join("")}
          </ul>
          <p class="ask-cap">${escapeHtml(activeDemo.caption)}</p>
        </div>
        <div class="ask-visual-box">${askVisualHtml(activeDemo)}</div>
      `;
    };
    askChips.addEventListener("click", (e) => {
      const btn = e.target.closest(".ask-chip");
      if (!btn) return;
      const found = ASK_ARIA_DEMOS.find((d) => d.id === btn.dataset.demo);
      if (found) { activeDemo = found; renderAsk(); }
    });
    renderAsk();
  }

  // Seamless dual-track kinetic tech marquee
  const mqTrack = document.getElementById("marquee-track");
  if (mqTrack) {
    const labels = [
      "Ollama qwen3.5:4b", "Edge WebView2", "Flask 3.1.3 Loopback", "Playwright 1.63",
      "SQLite WAL + FTS5", "Windows DPAPI", "Safe-AST (Zero eval)", "Vendored KaTeX",
      "python-docx / xlsx / pptx", "ReportLab + pypdf", "faster-whisper INT8", "Piper TTS",
      "ddgs + trafilatura", "ISO/IEC 18004 QR Auth", "Isolated Virtual Cursor",
    ];
    const items = labels.map((l) => `<span class="mq-item"><i class="mq-dot"></i>${escapeHtml(l)}</span>`).join("");
    mqTrack.innerHTML = items + items;
  }

  // Visual Why-Built Cards (SVG diagram + hero metric + 1 tagline + expandable proof!)
  const renderPillarsInto = (container) => {
    if (!container) return;
    container.innerHTML = WHY_BUILT_PILLARS.map((p) => `
      <article class="wv-card spot-card" data-open="false">
        <div class="wv-art">${pillarDiagramSvg(p.svgKind)}</div>
        <span class="wv-stat">${escapeHtml(p.metric)}</span>
        <h3 class="wv-title">${escapeHtml(p.title)}</h3>
        <p class="wv-tagline">${escapeHtml(p.tagline)}</p>
        <div class="wv-detail-wrap"><div class="wv-detail-inner"><p>${escapeHtml(p.detail)}</p></div></div>
        <div class="wv-footer">
          <span class="wv-proof">${escapeHtml(p.proof)}</span>
          <button type="button" class="wv-toggle" aria-expanded="false">Details ↓</button>
        </div>
      </article>
    `).join("");
    container.addEventListener("click", (e) => {
      const btn = e.target.closest(".wv-toggle");
      if (!btn) return;
      const card = btn.closest(".wv-card");
      const open = card.dataset.open === "true";
      card.dataset.open = String(!open);
      btn.setAttribute("aria-expanded", String(!open));
      btn.textContent = open ? "Details ↓" : "Hide ↑";
    });
  };
  renderPillarsInto(document.getElementById("overview-why-pillars"));
  renderPillarsInto(document.getElementById("why-pillars-full"));

  // Mini topology SVG (spacious 680x230, zero clipping)
  const miniArch = document.getElementById("mini-arch-svg");
  if (miniArch) {
    const scaleX = 680 / 820;
    const scaleY = 230 / 500;
    const byId = Object.fromEntries(ARCHITECTURE_LAYERS.map((l) => [l.id, l]));
    miniArch.innerHTML = "";

    ARCHITECTURE_LAYERS.forEach((src) => {
      src.edges.forEach((tid) => {
        const dst = byId[tid];
        if (!dst) return;
        const x1 = src.x * scaleX;
        const y1 = src.y * scaleY;
        const x2 = dst.x * scaleX;
        const y2 = dst.y * scaleY;
        const cx = (x1 + x2) / 2;
        const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${cx.toFixed(1)} ${y1.toFixed(1)}, ${cx.toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
        miniArch.appendChild(svgEl("path", { d, fill: "none", stroke: "var(--border-strong)", "stroke-width": 1.4 }));
        miniArch.appendChild(svgEl("path", { d, class: "ng-pulse" }));
      });
    });

    const shortMap = { shell: "01 Shell", canvas: "02 Canvas", api: "03 API/SSE", intelligence: "04 Core", inference: "05 Ollama", tools: "06 Tools", safety: "07 Safety" };
    ARCHITECTURE_LAYERS.forEach((l) => {
      const gx = l.x * scaleX;
      const gy = l.y * scaleY;
      const g = svgEl("g", { class: "mini-node", role: "button", tabindex: "0", "aria-label": `Inspect ${l.name}` });
      g.appendChild(svgEl("rect", {
        x: gx - 58, y: gy - 18, width: 116, height: 36, rx: 11,
        fill: "var(--bg-elevated)", stroke: l.id === "intelligence" ? "var(--accent)" : "var(--border-strong)", "stroke-width": l.id === "intelligence" ? 2 : 1.3,
      }));
      const txt = svgEl("text", { x: gx, y: gy + 4.5, "text-anchor": "middle", fill: "var(--text-primary)", "font-size": 11.5, "font-family": "var(--font-mono)", "font-weight": 600 });
      txt.textContent = shortMap[l.id] || l.shortName;
      g.appendChild(txt);
      const go = () => navigateTo("architecture", { archMode: "graph", nodeId: l.id });
      g.addEventListener("click", go);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
      miniArch.appendChild(g);
    });
  }

  // Mini live Safe-AST parabola preview inside Overview (clean clipping, zero flat tails)
  const miniSvg = document.getElementById("mini-math-svg");
  const miniSlider = document.getElementById("mini-a");
  const miniVal = document.getElementById("mini-a-val");
  if (miniSvg && miniSlider) {
    const expr = compileSafeExpr("a*x^2", ["a"]);
    const drawMini = () => {
      const a = Number(miniSlider.value);
      miniVal.textContent = a.toFixed(1);
      miniSvg.innerHTML = "";
      const W = 380, H = 150, pad = 16;
      const defs = svgEl("defs");
      const clip = svgEl("clipPath", { id: "miniClip" });
      clip.appendChild(svgEl("rect", { x: pad, y: pad, width: W - pad * 2, height: H - pad * 2 }));
      defs.appendChild(clip);
      miniSvg.appendChild(defs);
      miniSvg.appendChild(svgEl("line", { x1: pad, y1: H / 2, x2: W - pad, y2: H / 2, stroke: "var(--border-strong)", "stroke-width": 1.2 }));
      miniSvg.appendChild(svgEl("line", { x1: W / 2, y1: pad, x2: W / 2, y2: H - pad, stroke: "var(--border-strong)", "stroke-width": 1.2 }));
      let d = "";
      for (let i = 0; i <= 140; i++) {
        const x = -4 + (8 * i) / 140;
        const y = expr.evaluate({ x, a });
        const px = pad + ((x + 4) / 8) * (W - pad * 2);
        const py = H / 2 - (y / 14) * (H / 2 - pad);
        d += i === 0 ? `M${px.toFixed(1)} ${py.toFixed(1)}` : ` L${px.toFixed(1)} ${py.toFixed(1)}`;
      }
      const cg = svgEl("g", { "clip-path": "url(#miniClip)" });
      cg.appendChild(svgEl("path", { d, fill: "none", stroke: "var(--accent)", "stroke-width": 2.6, "stroke-linecap": "round" }));
      miniSvg.appendChild(cg);
      miniSvg.appendChild(svgEl("circle", { cx: W / 2, cy: H / 2, r: 4, fill: "var(--brass)" }));
    };
    miniSlider.addEventListener("input", drawMini);
    drawMini();
  }

  // Mini Security probe inside Overview
  const miniChips = document.getElementById("mini-sec-chips");
  const miniVerdict = document.getElementById("mini-sec-verdict");
  if (miniChips && miniVerdict) {
    miniChips.addEventListener("click", (e) => {
      const chip = e.target.closest(".chip");
      if (!chip) return;
      miniChips.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c === chip));
      const v = evaluatePolicy(chip.dataset.probe);
      miniVerdict.innerHTML = `<span class="outcome-badge mono tone-${v.tone}">${escapeHtml(v.level)}</span><p>${escapeHtml(v.rule)}</p>`;
    });
  }
}

/* ── 3. Spatial 2D Architecture Node-Graph + Pipeline Simulator ───────────── */
export function initArchitectureStudio({ navigateTo }) {
  const modeTabs = document.getElementById("arch-mode-tabs");
  const graphPanel = document.getElementById("arch-panel-graph");
  const pipePanel = document.getElementById("arch-panel-pipeline");
  const graphSvg = document.getElementById("node-graph-svg");
  const inspEl = document.getElementById("arch-inspector");
  const traceBtn = document.getElementById("btn-trace-arch");
  const traceLabel = document.getElementById("trace-arch-label");
  if (!graphSvg || !inspEl) return;

  let activeId = "intelligence";
  let hoverId = null;
  let traceTimer = null;
  const byId = Object.fromEntries(ARCHITECTURE_LAYERS.map((l) => [l.id, l]));

  function setArchMode(mode) {
    const isPipe = mode === "pipeline";
    graphPanel.hidden = isPipe;
    pipePanel.hidden = !isPipe;
    modeTabs?.querySelectorAll(".seg-btn").forEach((b) => {
      const act = b.dataset.archMode === mode;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    syncSegThumb(modeTabs);
  }

  modeTabs?.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (btn) setArchMode(btn.dataset.archMode);
  });

  function isConnected(a, b) {
    if (a === b) return true;
    const na = byId[a];
    const nb = byId[b];
    return Boolean(na?.edges.includes(b) || nb?.edges.includes(a));
  }

  function renderGraph() {
    const focus = hoverId || activeId;
    graphSvg.innerHTML = "";

    // Subtle spatial guide rings
    const ring = svgEl("ellipse", { cx: 405, cy: 235, rx: 280, ry: 170, fill: "none", stroke: "var(--border)", "stroke-dasharray": "4 8" });
    graphSvg.appendChild(ring);

    // Curved cubic Bezier edges + live SVG animateMotion signal orbs
    ARCHITECTURE_LAYERS.forEach((src) => {
      src.edges.forEach((tid) => {
        const dst = byId[tid];
        if (!dst) return;
        const dx = dst.x - src.x;
        const cx1 = src.x + dx * 0.45;
        const cy1 = src.y;
        const cx2 = dst.x - dx * 0.45;
        const cy2 = dst.y;
        const d = `M ${src.x} ${src.y} C ${cx1.toFixed(1)} ${cy1.toFixed(1)}, ${cx2.toFixed(1)} ${cy2.toFixed(1)}, ${dst.x} ${dst.y}`;
        const hot = src.id === focus || dst.id === focus;
        const pathId = `ng-path-${src.id}-${tid}`;
        graphSvg.appendChild(svgEl("path", { id: pathId, d, class: `ng-edge ${hot ? "active" : "dim"}` }));
        if (hot) {
          graphSvg.appendChild(svgEl("path", { d, class: "ng-pulse" }));
          if (document.documentElement.dataset.motion !== "reduced") {
            const orb = svgEl("circle", { r: 3.6, fill: "var(--accent)" });
            const anim = svgEl("animateMotion", { dur: "2.4s", repeatCount: "indefinite", rotate: "auto" });
            const mpath = svgEl("mpath", { href: `#${pathId}` });
            anim.appendChild(mpath);
            orb.appendChild(anim);
            graphSvg.appendChild(orb);
          }
        }
      });
    });

    // Nodes
    ARCHITECTURE_LAYERS.forEach((l) => {
      const isAct = l.id === activeId;
      const connected = isConnected(focus, l.id);
      const g = svgEl("g", { class: `ng-node ${isAct ? "active" : ""} ${connected ? "" : "dim"}`, role: "button", tabindex: "0", "aria-label": `${l.name}` });
      const w = 186, h = 74;
      g.appendChild(svgEl("rect", { x: l.x - w / 2, y: l.y - h / 2, width: w, height: h, rx: 14, class: "node-box" }));
      g.appendChild(svgEl("circle", { cx: l.x - w / 2 + 16, cy: l.y - 16, r: 4.5, fill: l.accent, class: isAct ? "ng-node-pulse" : "" }));
      const idx = svgEl("text", { x: l.x - w / 2 + 28, y: l.y - 12, fill: "var(--brass)", "font-family": "var(--font-mono)", "font-size": 10.5, "font-weight": 700 });
      idx.textContent = `${l.index} · ${l.badge}`;
      const name = svgEl("text", { x: l.x - w / 2 + 14, y: l.y + 8, fill: "var(--text-primary)", "font-family": "var(--font-display)", "font-size": 14, "font-weight": 700 });
      name.textContent = l.shortName;
      const stat = svgEl("text", { x: l.x - w / 2 + 14, y: l.y + 25, fill: "var(--text-muted)", "font-family": "var(--font-mono)", "font-size": 10.5 });
      stat.textContent = l.stat;
      g.append(idx, name, stat);

      g.addEventListener("pointerenter", () => { hoverId = l.id; renderGraph(); });
      g.addEventListener("pointerleave", () => { hoverId = null; renderGraph(); });
      const select = () => { stopTrace(); activeId = l.id; renderGraph(); renderInspector(); };
      g.addEventListener("click", select);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(); } });
      graphSvg.appendChild(g);
    });
  }

  function renderInspector() {
    const l = byId[activeId] || ARCHITECTURE_LAYERS[0];
    inspEl.innerHTML = `
      <div class="insp-fade">
        <div class="insp-head">
          <span class="eyebrow">Layer ${escapeHtml(l.index)} · ${escapeHtml(l.badge)}</span>
          <span class="mono muted" style="font-size:11px">${escapeHtml(l.stat)}</span>
        </div>
        <h2 class="insp-title">${escapeHtml(l.name)}</h2>
        <p class="insp-summary">${escapeHtml(l.summary)}</p>
        <div class="insp-block">
          <p class="insp-label">Source Modules</p>
          <code>${escapeHtml(l.files)}</code>
        </div>
        <div class="insp-block">
          <p class="insp-label">How It Works</p>
          <ul class="insp-list">${l.how.map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul>
        </div>
        <div class="insp-block">
          <p class="insp-label">Why It Was Built This Way</p>
          <p class="insp-why">${escapeHtml(l.why)}</p>
        </div>
        <div class="insp-block">
          <p class="insp-label">Safeguards</p>
          <div class="guard-chips">${l.guards.map((g) => `<span class="guard-chip">${escapeHtml(g)}</span>`).join("")}</div>
        </div>
        <div class="insp-actions">
          <a href="${escapeHtml(l.ghPath.includes(".") ? ghBlob(l.ghPath) : ghTree(l.ghPath))}" target="_blank" rel="noopener noreferrer" class="btn-secondary btn-sm">View on GitHub ↗</a>
          ${l.jump ? `<button type="button" class="btn-primary btn-sm" id="insp-jump-btn">${escapeHtml(l.jump.label)} ↗</button>` : ""}
        </div>
      </div>
    `;
    inspEl.querySelector("#insp-jump-btn")?.addEventListener("click", () => {
      if (l.jump.view === "architecture" && l.jump.archMode === "pipeline") {
        setArchMode("pipeline");
        pipeApi.selectScenario(l.jump.scenario || "math");
      } else {
        navigateTo(l.jump.view, l.jump);
      }
    });
  }

  function stopTrace() {
    if (traceTimer) { clearInterval(traceTimer); traceTimer = null; }
    if (traceLabel) traceLabel.textContent = "Pulse Full Path";
  }

  traceBtn?.addEventListener("click", () => {
    if (traceTimer) { stopTrace(); return; }
    let i = 0;
    activeId = ARCHITECTURE_LAYERS[0].id;
    renderGraph();
    renderInspector();
    if (traceLabel) traceLabel.textContent = "Stop Pulse";
    traceTimer = setInterval(() => {
      i++;
      if (i >= ARCHITECTURE_LAYERS.length) { stopTrace(); return; }
      activeId = ARCHITECTURE_LAYERS[i].id;
      renderGraph();
      renderInspector();
    }, 1150);
  });

  const pipeApi = initPipelineSimulator();
  renderGraph();
  renderInspector();

  return {
    setMode: setArchMode,
    selectNode(nodeId) {
      if (byId[nodeId]) {
        activeId = nodeId;
        renderGraph();
        renderInspector();
      }
    },
    selectScenario: pipeApi.selectScenario,
  };
}

function initPipelineSimulator() {
  const tabsEl = document.getElementById("scenario-tabs");
  const promptEl = document.getElementById("pipe-prompt");
  const outcomeEl = document.getElementById("pipe-outcome");
  const stepsEl = document.getElementById("pipe-steps");
  const fillEl = document.getElementById("pipe-track-fill");
  const sseEl = document.getElementById("pipe-sse-log");
  const metaEl = document.getElementById("pipe-meta");
  const playBtn = document.getElementById("btn-pipe-play");
  const stepBtn = document.getElementById("btn-pipe-step");
  if (!tabsEl || !stepsEl) return { selectScenario: () => {} };

  tabsEl.insertAdjacentHTML("beforeend", PIPELINE_SCENARIOS.map((s, i) => `
    <button type="button" class="seg-btn ${i === 0 ? "active" : ""}" role="tab" aria-selected="${i === 0}" data-sc="${escapeHtml(s.id)}">${escapeHtml(s.label)}</button>
  `).join(""));

  let current = PIPELINE_SCENARIOS[0];
  let stepIdx = current.steps.length - 1;
  let timer = null;

  const renderFrame = () => {
    promptEl.textContent = `"${current.prompt}"`;
    metaEl.textContent = `${current.tokens} · seq 1..${stepIdx + 1}`;
    const done = stepIdx >= current.steps.length - 1;
    outcomeEl.textContent = done ? current.outcome : `STAGE ${stepIdx + 1} / ${current.steps.length}`;
    outcomeEl.className = `outcome-badge mono ${done ? `tone-${current.outcomeTone}` : ""}`;
    fillEl.style.transform = `scaleX(${((stepIdx + 1) / current.steps.length).toFixed(3)})`;
    stepsEl.innerHTML = current.steps.map((st, idx) => `
      <li class="pipe-step state-${escapeHtml(st.status)} ${idx <= stepIdx ? "reached" : ""} ${idx === stepIdx ? "current" : ""}">
        <div class="pipe-step-head"><span class="pipe-num">0${idx + 1}</span><span class="pipe-status-dot">${idx <= stepIdx ? escapeHtml(st.status) : "queued"}</span></div>
        <h4 class="pipe-stage-name">${escapeHtml(st.stage)}</h4>
        <p class="pipe-stage-detail">${escapeHtml(st.detail)}</p>
      </li>
    `).join("");
    sseEl.innerHTML = current.steps.slice(0, stepIdx + 1).map((st, idx) => {
      const cls = st.status === "block" ? "sse-line-block" : st.status === "skip" ? "sse-line-skip" : "sse-line-pass";
      return `<span class="${cls}">[seq=${idx + 1}]</span> ${escapeHtml(st.event)}`;
    }).join("\n");
  };

  const play = () => {
    if (timer) clearInterval(timer);
    stepIdx = 0;
    renderFrame();
    if (document.documentElement.dataset.motion === "reduced") {
      stepIdx = current.steps.length - 1;
      renderFrame();
      return;
    }
    timer = setInterval(() => {
      if (stepIdx >= current.steps.length - 1) { clearInterval(timer); timer = null; return; }
      stepIdx++;
      renderFrame();
    }, 620);
  };

  const selectScenario = (scId) => {
    const sc = PIPELINE_SCENARIOS.find((s) => s.id === scId);
    if (!sc) return;
    current = sc;
    tabsEl.querySelectorAll(".seg-btn").forEach((b) => {
      const act = b.dataset.sc === scId;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    syncSegThumb(tabsEl);
    play();
  };

  tabsEl.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (btn) selectScenario(btn.dataset.sc);
  });
  playBtn?.addEventListener("click", play);
  stepBtn?.addEventListener("click", () => {
    if (timer) { clearInterval(timer); timer = null; }
    stepIdx = stepIdx >= current.steps.length - 1 ? 0 : stepIdx + 1;
    renderFrame();
  });

  renderFrame();
  return { selectScenario };
}

/* ── 4. Canvas Lab: LIVE Rotating Fourier Epicycles + Safe-AST + Registry ─── */
const FN_PRESETS = {
  parabola: { expr: "a*x^2 + b*x + c", domain: [-6, 6], refY: [-10, 22], params: [{ key: "a", label: "Curvature (a)", min: -3, max: 3, step: 0.1, value: 1 }, { key: "b", label: "Slope (b)", min: -6, max: 6, step: 0.2, value: 0 }, { key: "c", label: "Intercept (c)", min: -8, max: 8, step: 0.5, value: 0 }] },
  damped: { expr: "a*exp(-b*abs(x))*cos(c*x)", domain: [-6, 6], refY: [-3.2, 3.2], params: [{ key: "a", label: "Amplitude (a)", min: 0.4, max: 3, step: 0.1, value: 2 }, { key: "b", label: "Damping (b)", min: 0, max: 1, step: 0.05, value: 0.3 }, { key: "c", label: "Freq (c)", min: 1, max: 6, step: 0.2, value: 3 }] },
  gaussian: { expr: "(1/(b*sqrt(2*pi)))*exp(-0.5*((x-a)/b)^2)", domain: [-6, 6], refY: [-0.08, 1.05], params: [{ key: "a", label: "Mean (μ)", min: -3.5, max: 3.5, step: 0.1, value: 0 }, { key: "b", label: "Std dev (σ)", min: 0.45, max: 2.5, step: 0.05, value: 1 }, { key: "c", label: "Unused (c)", min: 0, max: 1, step: 0.1, value: 0 }] },
  cubic: { expr: "a*x^3 + b*x + c", domain: [-3.5, 3.5], refY: [-18, 18], params: [{ key: "a", label: "Cubic (a)", min: -2, max: 2, step: 0.1, value: 0.5 }, { key: "b", label: "Linear (b)", min: -8, max: 8, step: 0.25, value: -2 }, { key: "c", label: "Offset (c)", min: -6, max: 6, step: 0.5, value: 0 }] },
};

export function initCanvasLab() {
  const labTabs = document.getElementById("lab-tabs");
  const setLabTab = (target) => {
    labTabs?.querySelectorAll(".seg-btn").forEach((b) => {
      const act = b.dataset.lab === target;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    document.querySelectorAll(".lab-panel").forEach((panel) => {
      const show = panel.id === `lab-panel-${target}`;
      panel.hidden = !show;
      panel.classList.toggle("active", show);
    });
    syncSegThumb(labTabs);
  };

  labTabs?.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (btn) setLabTab(btn.dataset.lab);
  });

  initFourierEpicycles();
  initFunctionExplorer();
  initComponentRegistryTab();
  return { setLabTab };
}

function initFourierEpicycles() {
  const canvas = document.getElementById("epicycle-canvas");
  const wavesWrap = document.getElementById("four-waveforms");
  const nInput = document.getElementById("four-n");
  const fInput = document.getElementById("four-freq");
  const aInput = document.getElementById("four-amp");
  const nVal = document.getElementById("four-n-val");
  const fVal = document.getElementById("four-freq-val");
  const aVal = document.getElementById("four-amp-val");
  const showTarget = document.getElementById("four-show-target");
  const showFund = document.getElementById("four-show-fund");
  const toggleBtn = document.getElementById("four-toggle-anim");
  const eqEl = document.getElementById("four-eq");
  const telEl = document.getElementById("four-telemetry");
  if (!canvas || !nInput) return;

  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  let waveform = "square";
  let playing = true;
  let phase = 0.65;
  const trail = [];

  function getHarmonicTerms(N, amp) {
    const terms = [];
    if (waveform === "square") {
      for (let k = 0; k < N; k++) {
        const n = 2 * k + 1;
        terms.push({ n, radius: (4 * amp) / (Math.PI * n), phaseOffset: 0 });
      }
    } else if (waveform === "sawtooth") {
      for (let n = 1; n <= N; n++) {
        terms.push({ n, radius: (-2 * amp) / (Math.PI * n), phaseOffset: 0 });
      }
    } else if (waveform === "triangle") {
      for (let k = 0; k < N; k++) {
        const n = 2 * k + 1;
        const sign = k % 2 === 0 ? 1 : -1;
        terms.push({ n, radius: (8 * amp) / (Math.PI * Math.PI * n * n) * sign, phaseOffset: 0 });
      }
    } else {
      const duty = 0.25;
      for (let n = 1; n <= N; n++) {
        terms.push({ n, radius: (2 * amp / (Math.PI * n)) * Math.sin(Math.PI * duty), phaseOffset: -Math.PI * duty + Math.PI / 2 });
      }
    }
    return terms;
  }

  function updateStats() {
    const N = Number(nInput.value);
    const freq = Number(fInput.value);
    const amp = Number(aInput.value);
    nVal.textContent = String(N);
    fVal.textContent = `${freq.toFixed(2).replace(/\.00$/, ".0")} Hz`;
    aVal.textContent = amp.toFixed(1);
    eqEl.textContent = `Phasor Epicycles · ${waveform[0].toUpperCase()}${waveform.slice(1)} · N = ${N}`;

    const pts = computeFourierSeries({ waveform, harmonics: N, freq: 1, amp, samples: 240 });
    let sq = 0, peak = 0;
    for (const p of pts) { sq += (p.sum - p.target) ** 2; peak = Math.max(peak, Math.abs(p.sum)); }
    const rmse = Math.sqrt(sq / pts.length);
    const gibbs = (waveform === "square" || waveform === "pulse") ? `${Math.max(0, (peak / amp - 1) * 100).toFixed(1)}%` : "0.0%";
    telEl.innerHTML = [
      ["Harmonics", `N = ${N}`],
      ["RMS Error", rmse.toFixed(3)],
      ["Peak Amp", peak.toFixed(2)],
      ["Gibbs Overshoot", gibbs],
    ].map(([k, v]) => `<div class="tel-cell"><span class="tel-k">${k}</span><span class="tel-v">${v}</span></div>`).join("");
  }

  wavesWrap?.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    waveform = chip.dataset.wave;
    trail.length = 0;
    wavesWrap.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c === chip));
    updateStats();
  });
  [nInput, fInput, aInput].forEach((el) => el.addEventListener("input", () => { trail.length = 0; updateStats(); }));
  toggleBtn?.addEventListener("click", () => {
    playing = !playing;
    toggleBtn.textContent = playing ? "Pause Epicycles" : "Resume Epicycles";
  });

  function render() {
    const W = canvas.width;
    const H = canvas.height;
    const light = document.documentElement.dataset.theme === "ivory";
    const reduced = document.documentElement.dataset.motion === "reduced";
    const N = Number(nInput.value);
    const freq = Number(fInput.value);
    const amp = Number(aInput.value);

    const copper = light ? "#B3481B" : "#DE7642";
    const brass = light ? "#876322" : "#CAA561";
    const sage = light ? "#3D6630" : "#86A873";
    const inkDim = light ? "rgba(25,22,18,0.12)" : "rgba(244,238,227,0.12)";
    const inkAxis = light ? "rgba(25,22,18,0.22)" : "rgba(244,238,227,0.2)";

    ctx.clearRect(0, 0, W, H);
    const cy = H / 2;
    const cx = 132;
    const unit = 78;
    const waveX0 = 278;
    const waveW = W - waveX0 - 20;

    // Axis hairlines
    ctx.strokeStyle = inkDim;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(16, cy); ctx.lineTo(W - 16, cy);
    ctx.moveTo(waveX0, 22); ctx.lineTo(waveX0, H - 22);
    ctx.stroke();

    // Epicycle phasor chain
    const terms = getHarmonicTerms(N, amp);
    const dcOffset = waveform === "pulse" ? amp * 0.25 : 0;
    let x = cx;
    let y = cy - dcOffset * unit;

    terms.forEach((t, idx) => {
      const px = x;
      const py = y;
      const rPx = Math.abs(t.radius) * unit;
      const ang = t.n * phase + t.phaseOffset;
      x += t.radius * unit * Math.cos(ang);
      y -= t.radius * unit * Math.sin(ang);

      ctx.strokeStyle = idx === 0 ? brass : inkAxis;
      ctx.lineWidth = idx === 0 ? 1.4 : 1;
      ctx.beginPath();
      ctx.arc(px, py, rPx, 0, Math.PI * 2);
      ctx.stroke();

      ctx.strokeStyle = idx === 0 ? sage : (light ? "rgba(61,102,48,0.55)" : "rgba(134,168,115,0.65)");
      ctx.lineWidth = idx === 0 ? 2 : 1.25;
      ctx.beginPath();
      ctx.moveTo(px, py);
      ctx.lineTo(x, y);
      ctx.stroke();
    });

    // Connector bridge from phasor tip to live waveform pen
    ctx.strokeStyle = brass;
    ctx.setLineDash([4, 4]);
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(waveX0, y);
    ctx.stroke();
    ctx.setLineDash([]);

    // Ideal target & fundamental reference curves across wave viewport
    const pts = computeFourierSeries({ waveform, harmonics: N, freq: 1, amp, samples: 220 });
    const sampleAt = (pNorm) => {
      const i = Math.min(pts.length - 1, Math.max(0, Math.floor(((pNorm % 1 + 1) % 1) * (pts.length / 2))));
      return pts[i];
    };

    if (showTarget.checked) {
      ctx.strokeStyle = light ? "rgba(135,99,34,0.55)" : "rgba(202,165,97,0.52)";
      ctx.setLineDash([5, 5]);
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      let prevT = null;
      for (let px = 0; px <= waveW; px += 2) {
        const ph = (phase / (Math.PI * 2)) - (px / waveW) * 1.6;
        const val = sampleAt(ph).target;
        const py = cy - val * unit;
        if (prevT === null || Math.abs(val - prevT) > amp * 0.8) ctx.moveTo(waveX0 + px, py);
        else ctx.lineTo(waveX0 + px, py);
        prevT = val;
      }
      ctx.stroke();
      ctx.setLineDash([]);
    }

    if (showFund.checked) {
      ctx.strokeStyle = light ? "rgba(61,102,48,0.48)" : "rgba(134,168,115,0.48)";
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      for (let px = 0; px <= waveW; px += 2) {
        const ph = (phase / (Math.PI * 2)) - (px / waveW) * 1.6;
        const py = cy - sampleAt(ph).fundamental * unit;
        if (px === 0) ctx.moveTo(waveX0 + px, py);
        else ctx.lineTo(waveX0 + px, py);
      }
      ctx.stroke();
    }

    // Exact partial-sum curve sweeping seamlessly left-to-right
    ctx.strokeStyle = copper;
    ctx.lineWidth = 2.6;
    ctx.lineJoin = "round";
    ctx.beginPath();
    for (let px = 0; px <= waveW; px += 2) {
      const ph = (phase - (px / waveW) * 1.6 * Math.PI * 2);
      let sum = dcOffset;
      for (const t of terms) sum += t.radius * Math.sin(t.n * ph + t.phaseOffset);
      const py = cy - sum * unit;
      if (px === 0) ctx.moveTo(waveX0 + px, py);
      else ctx.lineTo(waveX0 + px, py);
    }
    ctx.stroke();

    // Glowing pen dots
    ctx.fillStyle = copper;
    ctx.beginPath(); ctx.arc(x, y, 4.5, 0, Math.PI * 2); ctx.fill();
    ctx.beginPath(); ctx.arc(waveX0, y, 4.8, 0, Math.PI * 2); ctx.fill();

    if (playing && !reduced) {
      phase += 0.018 * freq;
    }
    requestAnimationFrame(render);
  }

  updateStats();
  requestAnimationFrame(render);
}

function drawAxesGrid(svg, { W, H, pad, xMin, xMax, yMin, yMax, xSteps = 6, ySteps = 5 }) {
  const plotW = W - pad.l - pad.r;
  const plotH = H - pad.t - pad.b;
  const sx = (x) => pad.l + ((x - xMin) / (xMax - xMin)) * plotW;
  const sy = (y) => pad.t + plotH - ((y - yMin) / (yMax - yMin)) * plotH;
  const g = svgEl("g");
  for (let i = 0; i <= xSteps; i++) {
    const xv = xMin + ((xMax - xMin) * i) / xSteps;
    const px = sx(xv);
    g.appendChild(svgEl("line", { x1: px, y1: pad.t, x2: px, y2: H - pad.b, stroke: "var(--border)", "stroke-width": 1 }));
    const lbl = svgEl("text", { x: px, y: H - pad.b + 16, fill: "var(--text-muted)", "font-size": 10.5, "font-family": "var(--font-mono)", "text-anchor": "middle" });
    lbl.textContent = xv.toFixed(1).replace(/\.0$/, "");
    g.appendChild(lbl);
  }
  for (let i = 0; i <= ySteps; i++) {
    const yv = yMin + ((yMax - yMin) * i) / ySteps;
    const py = sy(yv);
    g.appendChild(svgEl("line", { x1: pad.l, y1: py, x2: W - pad.r, y2: py, stroke: "var(--border)", "stroke-width": 1 }));
    const lbl = svgEl("text", { x: pad.l - 8, y: py + 3.5, fill: "var(--text-muted)", "font-size": 10.5, "font-family": "var(--font-mono)", "text-anchor": "end" });
    lbl.textContent = Math.abs(yv) >= 10 ? yv.toFixed(0) : yv.toFixed(1).replace(/\.0$/, "");
    g.appendChild(lbl);
  }
  if (yMin <= 0 && yMax >= 0) g.appendChild(svgEl("line", { x1: pad.l, y1: sy(0), x2: W - pad.r, y2: sy(0), stroke: "var(--border-strong)", "stroke-width": 1.4 }));
  if (xMin <= 0 && xMax >= 0) g.appendChild(svgEl("line", { x1: sx(0), y1: pad.t, x2: sx(0), y2: H - pad.b, stroke: "var(--border-strong)", "stroke-width": 1.4 }));
  svg.appendChild(g);
  return { sx, sy };
}

function initFunctionExplorer() {
  const presetsWrap = document.getElementById("fn-presets");
  const exprInput = document.getElementById("fn-expr-input");
  const errEl = document.getElementById("fn-expr-error");
  const slidersWrap = document.getElementById("fn-sliders");
  const lockY = document.getElementById("fn-lock-y");
  const resetBtn = document.getElementById("fn-reset");
  const eqEl = document.getElementById("fn-live-eq");
  const readoutEl = document.getElementById("fn-hover-readout");
  const svg = document.getElementById("fn-svg");
  const telEl = document.getElementById("fn-telemetry");
  if (!svg || !exprInput) return;

  let activePreset = "parabola";
  let values = { a: 1, b: 0, c: 0 };
  let compiled = null;
  let lastScale = null;

  const renderSliders = () => {
    slidersWrap.innerHTML = FN_PRESETS[activePreset].params.map((p) => `
      <div class="slider-item">
        <div class="slider-head"><label for="fn-param-${p.key}">${escapeHtml(p.label)}</label><span class="mono slider-val" id="fn-val-${p.key}">${values[p.key].toFixed(1)}</span></div>
        <input type="range" id="fn-param-${p.key}" data-key="${p.key}" min="${p.min}" max="${p.max}" step="${p.step}" value="${values[p.key]}" />
      </div>
    `).join("");
  };

  const draw = () => {
    try {
      compiled = compileSafeExpr(exprInput.value, ["a", "b", "c"]);
      errEl.hidden = true;
    } catch (err) {
      errEl.hidden = false;
      errEl.textContent = `AST Rejected: ${err.message}`;
      return;
    }
    const preset = FN_PRESETS[activePreset];
    const [xMin, xMax] = preset.domain;
    const pts = [];
    let obsMin = Infinity, obsMax = -Infinity;
    for (let i = 0; i <= 240; i++) {
      const x = xMin + ((xMax - xMin) * i) / 240;
      const y = compiled.evaluate({ x, ...values });
      pts.push({ x, y });
      if (Number.isFinite(y)) { obsMin = Math.min(obsMin, y); obsMax = Math.max(obsMax, y); }
    }
    let [yMin, yMax] = preset.refY;
    if (!lockY.checked && Number.isFinite(obsMin)) {
      const span = Math.max(obsMax - obsMin, 1);
      yMin = obsMin - span * 0.12;
      yMax = obsMax + span * 0.12;
    }
    const W = 640, H = 340, pad = { l: 48, r: 20, t: 18, b: 30 };
    svg.innerHTML = "";
    const { sx, sy } = drawAxesGrid(svg, { W, H, pad, xMin, xMax, yMin, yMax });
    lastScale = { W, H, pad, xMin, xMax, yMin, yMax, sx, sy };

    let d = "", down = false;
    for (const p of pts) {
      if (!Number.isFinite(p.y) || Math.abs(p.y) > 1e5) { down = false; continue; }
      d += down ? ` L${sx(p.x).toFixed(2)} ${sy(p.y).toFixed(2)}` : `M${sx(p.x).toFixed(2)} ${sy(p.y).toFixed(2)}`;
      down = true;
    }
    const defs = svgEl("defs");
    const clip = svgEl("clipPath", { id: "fnClip" });
    clip.appendChild(svgEl("rect", { x: pad.l, y: pad.t, width: W - pad.l - pad.r, height: H - pad.t - pad.b }));
    defs.appendChild(clip);
    svg.appendChild(defs);
    const cg = svgEl("g", { "clip-path": "url(#fnClip)" });
    cg.appendChild(svgEl("path", { d, fill: "none", stroke: "var(--accent)", "stroke-width": 2.7, "stroke-linecap": "round" }));
    if (activePreset === "parabola" && Math.abs(values.a) > 1e-6) {
      const vx = -values.b / (2 * values.a);
      const vy = compiled.evaluate({ x: vx, ...values });
      if (Number.isFinite(vy)) cg.appendChild(svgEl("circle", { cx: sx(vx), cy: sy(vy), r: 5, fill: "var(--brass)", stroke: "var(--bg-surface)", "stroke-width": 2 }));
    }
    svg.appendChild(cg);

    const cross = svgEl("g", { id: "fn-cross", opacity: "0" });
    cross.appendChild(svgEl("line", { id: "fn-cv", y1: pad.t, y2: H - pad.b, stroke: "var(--brass)", "stroke-dasharray": "4 4", "stroke-width": 1.2 }));
    cross.appendChild(svgEl("circle", { id: "fn-cd", r: 5, fill: "var(--accent)", stroke: "var(--text-primary)", "stroke-width": 1.8 }));
    svg.appendChild(cross);

    eqEl.textContent = `f(x) = ${exprInput.value.trim()}  [a=${values.a.toFixed(1)}, b=${values.b.toFixed(1)}, c=${values.c.toFixed(1)}]`;
    if (activePreset === "parabola" && Math.abs(values.a) > 1e-6) {
      const vx = -values.b / (2 * values.a);
      const vy = compiled.evaluate({ x: vx, ...values });
      const disc = values.b ** 2 - 4 * values.a * values.c;
      const roots = disc < 0 ? "Complex" : disc === 0 ? vx.toFixed(2) : `${((-values.b - Math.sqrt(disc)) / (2 * values.a)).toFixed(2)}, ${((-values.b + Math.sqrt(disc)) / (2 * values.a)).toFixed(2)}`;
      telEl.innerHTML = [["Vertex", `(${vx.toFixed(2)}, ${vy.toFixed(2)})`], ["Discriminant Δ", disc.toFixed(2)], ["Real Roots", roots], ["Opening", values.a > 0 ? "Upward" : "Downward"]].map(([k, v]) => `<div class="tel-cell"><span class="tel-k">${k}</span><span class="tel-v">${v}</span></div>`).join("");
    } else {
      telEl.innerHTML = [["Domain", `[${xMin}, ${xMax}]`], ["Min", Number.isFinite(obsMin) ? obsMin.toFixed(2) : "—"], ["Max", Number.isFinite(obsMax) ? obsMax.toFixed(2) : "—"], ["Evaluator", "Pure AST"]].map(([k, v]) => `<div class="tel-cell"><span class="tel-k">${k}</span><span class="tel-v">${v}</span></div>`).join("");
    }
  };

  presetsWrap.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    activePreset = chip.dataset.preset;
    presetsWrap.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c === chip));
    exprInput.value = FN_PRESETS[activePreset].expr;
    values = Object.fromEntries(FN_PRESETS[activePreset].params.map((p) => [p.key, p.value]));
    renderSliders();
    draw();
  });
  slidersWrap.addEventListener("input", (e) => {
    const k = e.target.dataset.key;
    if (!k) return;
    values[k] = Number(e.target.value);
    const vEl = document.getElementById(`fn-val-${k}`);
    if (vEl) vEl.textContent = values[k].toFixed(1);
    draw();
  });
  exprInput.addEventListener("input", draw);
  lockY.addEventListener("change", draw);
  resetBtn.addEventListener("click", () => {
    exprInput.value = FN_PRESETS[activePreset].expr;
    values = Object.fromEntries(FN_PRESETS[activePreset].params.map((p) => [p.key, p.value]));
    lockY.checked = true;
    renderSliders();
    draw();
  });
  svg.addEventListener("pointermove", (e) => {
    if (!lastScale || !compiled) return;
    const r = svg.getBoundingClientRect();
    const { W, pad, xMin, xMax, sx, sy, yMin, yMax } = lastScale;
    const mx = Math.max(pad.l, Math.min(W - pad.r, ((e.clientX - r.left) / r.width) * W));
    const xv = xMin + ((mx - pad.l) / (W - pad.l - pad.r)) * (xMax - xMin);
    const yv = compiled.evaluate({ x: xv, ...values });
    const cross = svg.querySelector("#fn-cross");
    if (Number.isFinite(yv) && yv >= yMin && yv <= yMax) {
      cross.setAttribute("opacity", "1");
      svg.querySelector("#fn-cv").setAttribute("x1", sx(xv).toFixed(1));
      svg.querySelector("#fn-cv").setAttribute("x2", sx(xv).toFixed(1));
      svg.querySelector("#fn-cd").setAttribute("cx", sx(xv).toFixed(1));
      svg.querySelector("#fn-cd").setAttribute("cy", sy(yv).toFixed(1));
      readoutEl.textContent = `x = ${xv.toFixed(2)} · y = ${yv.toFixed(2)}`;
    } else {
      cross.setAttribute("opacity", "0");
    }
  });
  svg.addEventListener("pointerleave", () => {
    svg.querySelector("#fn-cross")?.setAttribute("opacity", "0");
    readoutEl.textContent = "Hover curve to inspect (x, y)";
  });

  renderSliders();
  draw();
}

function initComponentRegistryTab() {
  const filtersEl = document.getElementById("reg-filters");
  const gridEl = document.getElementById("reg-grid");
  const donutSvg = document.getElementById("reg-donut-svg");
  const legendEl = document.getElementById("reg-donut-legend");
  if (!filtersEl || !gridEl) return;

  const groups = ["All", "Core", "Charts", "Diagrams", "Interactive", "Adaptive"];
  let active = "All";
  const render = () => {
    filtersEl.innerHTML = groups.map((g) => `<button type="button" class="chip ${g === active ? "active" : ""}" data-g="${g}">${g}</button>`).join("");
    const items = active === "All" ? COMPONENT_REGISTRY_LIST : COMPONENT_REGISTRY_LIST.filter((c) => c.group === active);
    gridEl.innerHTML = items.map((c) => `
      <div class="reg-card">
        <div class="reg-type">${escapeHtml(c.type)}</div>
        <div class="reg-renderer">${escapeHtml(c.renderer)}</div>
        <div class="reg-caps">${c.capabilities.map((cap) => `<span class="reg-cap">${escapeHtml(cap)}</span>`).join("")}</div>
      </div>
    `).join("");
  };
  filtersEl.addEventListener("click", (e) => {
    const c = e.target.closest(".chip");
    if (c) { active = c.dataset.g; render(); }
  });

  if (donutSvg && legendEl) {
    const top = REPO_MODULES.slice(0, 6);
    const total = top.reduce((s, m) => s + m.lines, 0);
    const cx = 130, cy = 110, rO = 84, rI = 56;
    let off = 0;
    donutSvg.innerHTML = "";
    const cv = svgEl("text", { x: cx, y: cy - 3, "text-anchor": "middle", fill: "var(--text-primary)", "font-family": "var(--font-mono)", "font-size": 19, "font-weight": 700 });
    cv.textContent = `${(total / 1000).toFixed(1)}k`;
    const cs = svgEl("text", { x: cx, y: cy + 15, "text-anchor": "middle", fill: "var(--text-muted)", "font-family": "var(--font-mono)", "font-size": 9.5 });
    cs.textContent = "LINES (TOP 6)";
    top.forEach((m) => {
      const f = m.lines / total;
      const a0 = -Math.PI / 2 + off * Math.PI * 2 + 0.018;
      const a1 = -Math.PI / 2 + (off + f) * Math.PI * 2 - 0.018;
      const lg = a1 - a0 > Math.PI ? 1 : 0;
      const d = `M ${(cx + Math.cos(a0) * rO).toFixed(2)} ${(cy + Math.sin(a0) * rO).toFixed(2)} A ${rO} ${rO} 0 ${lg} 1 ${(cx + Math.cos(a1) * rO).toFixed(2)} ${(cy + Math.sin(a1) * rO).toFixed(2)} L ${(cx + Math.cos(a1) * rI).toFixed(2)} ${(cy + Math.sin(a1) * rI).toFixed(2)} A ${rI} ${rI} 0 ${lg} 0 ${(cx + Math.cos(a0) * rI).toFixed(2)} ${(cy + Math.sin(a0) * rI).toFixed(2)} Z`;
      const p = svgEl("path", { d, fill: m.color, class: "donut-slice" });
      p.addEventListener("pointerenter", () => { cv.textContent = m.lines.toLocaleString(); cs.textContent = m.label.toUpperCase(); });
      p.addEventListener("pointerleave", () => { cv.textContent = `${(total / 1000).toFixed(1)}k`; cs.textContent = "LINES (TOP 6)"; });
      donutSvg.appendChild(p);
      off += f;
    });
    donutSvg.append(cv, cs);
    legendEl.innerHTML = top.map((m) => `<div class="donut-leg-item"><span class="donut-swatch" style="background:${m.color}"></span><span class="mono">${escapeHtml(m.label)}</span></div>`).join("");
  }
  render();
}

/* ── 5. Tech Stack Matrix + Removed Bloat ─────────────────────────────────── */
export function initTechStackStudio({ navigateTo }) {
  const modeTabs = document.getElementById("stack-mode-tabs");
  const activePanel = document.getElementById("stack-active-panel");
  const removedPanel = document.getElementById("stack-removed-panel");
  const filtersEl = document.getElementById("stack-filters");
  const searchEl = document.getElementById("stack-search");
  const gridEl = document.getElementById("stack-grid");
  const detailEl = document.getElementById("stack-detail");
  const bloatEl = document.getElementById("bloat-grid");
  if (!filtersEl || !gridEl || !detailEl) return;

  const cats = ["All", "AI & Runtime", "Desktop & Web", "Documents", "Automation", "Data & Memory", "Voice & Research"];
  let activeCat = "All";
  let query = "";
  let selectedId = TECH_STACK[0].id;

  modeTabs?.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    const isRem = btn.dataset.stackMode === "removed";
    activePanel.hidden = isRem;
    removedPanel.hidden = !isRem;
    modeTabs.querySelectorAll(".seg-btn").forEach((b) => { b.classList.toggle("active", b === btn); b.setAttribute("aria-selected", String(b === btn)); });
    syncSegThumb(modeTabs);
  });

  if (bloatEl) {
    bloatEl.innerHTML = REMOVED_BLOAT.map((b) => `
      <article class="bloat-card spot-card">
        <div class="bloat-head">
          <span class="eyebrow">${escapeHtml(b.version)} · Retired</span>
          <span class="bloat-saved">${escapeHtml(b.saved)}</span>
        </div>
        <h3>${escapeHtml(b.name)}</h3>
        <p>${escapeHtml(b.reason)}</p>
      </article>
    `).join("");
  }

  filtersEl.insertAdjacentHTML("beforeend", cats.map((c, i) => `
    <button type="button" class="seg-btn ${i === 0 ? "active" : ""}" role="tab" aria-selected="${i === 0}" data-cat="${escapeHtml(c)}">${escapeHtml(c)}</button>
  `).join(""));

  const renderDetail = () => {
    const item = TECH_STACK.find((t) => t.id === selectedId) || TECH_STACK[0];
    detailEl.innerHTML = `
      <div class="insp-fade">
        <span class="eyebrow">${escapeHtml(item.category)}</span>
        <h2 class="insp-title" style="margin-top:6px">${escapeHtml(item.name)}</h2>
        <span class="mono" style="color:var(--accent);font-size:12px">${escapeHtml(item.version)}</span>
        <p class="insp-summary" style="margin-top:10px">${escapeHtml(item.role)}</p>
        <div class="insp-block"><p class="insp-label">Source File</p><code>${escapeHtml(item.usedIn)}</code></div>
        <div class="insp-block"><p class="insp-label">How It Is Used</p><p style="margin:0;font-size:14px;line-height:1.62;color:var(--text-secondary)">${escapeHtml(item.how)}</p></div>
        <div class="insp-block"><p class="insp-label">Why Chosen</p><p class="insp-why">${escapeHtml(item.why)}</p></div>
        <div class="insp-block"><p class="insp-label">Avoided Alternative</p><p style="margin:0;font-size:13.5px;color:var(--text-muted)">${escapeHtml(item.alt)}</p></div>
        <div class="insp-actions">
          <a href="${escapeHtml(ghBlob(item.ghPath))}" target="_blank" rel="noopener noreferrer" class="btn-secondary btn-sm">View Source ↗</a>
          ${item.jump ? `<button type="button" class="btn-primary btn-sm" id="stack-jump-btn">${escapeHtml(item.jump.label)} ↗</button>` : ""}
        </div>
      </div>
    `;
    detailEl.querySelector("#stack-jump-btn")?.addEventListener("click", () => navigateTo(item.jump.view, item.jump));
  };

  const catIcon = (cat) => {
    const paths = {
      "AI & Runtime": '<circle cx="12" cy="12" r="4"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>',
      "Desktop & Web": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>',
      "Documents": '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/>',
      "Automation": '<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M8.5 8.5l8 3.6-3.4 1.1-1.1 3.4-3.5-8.1z"/>',
      "Data & Memory": '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/>',
      "Voice & Research": '<path d="M12 3a3 3 0 0 1 3 3v6a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3Z"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
    };
    return `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[cat] || paths["AI & Runtime"]}</svg>`;
  };

  const countEl = document.getElementById("stack-count");
  const renderGrid = () => {
    const q = query.trim().toLowerCase();
    const list = TECH_STACK.filter((t) => (activeCat === "All" || t.category === activeCat) && (!q || `${t.name} ${t.version} ${t.role} ${t.usedIn} ${t.category}`.toLowerCase().includes(q)));
    if (countEl) countEl.textContent = `${list.length} of ${TECH_STACK.length}`;
    if (!list.length) {
      gridEl.innerHTML = `<div class="stack-empty"><p style="margin:0 0 10px">No matches for <code>${escapeHtml(query)}</code>.</p><button type="button" class="btn-secondary btn-sm" id="stack-reset-btn">Reset Filters</button></div>`;
      document.getElementById("stack-reset-btn")?.addEventListener("click", () => {
        activeCat = "All"; query = ""; searchEl.value = "";
        filtersEl.querySelectorAll(".seg-btn").forEach((b, i) => { b.classList.toggle("active", i === 0); b.setAttribute("aria-selected", String(i === 0)); });
        syncSegThumb(filtersEl);
        renderGrid();
      });
      return;
    }
    if (!list.some((t) => t.id === selectedId)) { selectedId = list[0].id; renderDetail(); }
    gridEl.innerHTML = list.map((t) => `
      <button type="button" class="stack-card ${t.id === selectedId ? "active" : ""}" data-id="${escapeHtml(t.id)}" role="listitem">
        <span class="stack-card-top">
          <span class="stack-icon-row">
            <span class="stack-ico">${catIcon(t.category)}</span>
            <span class="stack-name">${escapeHtml(t.name)}</span>
          </span>
          <span class="stack-ver">${escapeHtml(t.version)}</span>
        </span>
        <span class="stack-role">${escapeHtml(t.role)}</span>
        <span class="stack-cat">${escapeHtml(t.category)}</span>
      </button>
    `).join("");
  };

  filtersEl.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    activeCat = btn.dataset.cat;
    filtersEl.querySelectorAll(".seg-btn").forEach((b) => { b.classList.toggle("active", b === btn); b.setAttribute("aria-selected", String(b === btn)); });
    syncSegThumb(filtersEl);
    renderGrid();
  });
  searchEl?.addEventListener("input", () => { query = searchEl.value; renderGrid(); });
  gridEl.addEventListener("click", (e) => {
    const c = e.target.closest(".stack-card");
    if (!c) return;
    selectedId = c.dataset.id;
    gridEl.querySelectorAll(".stack-card").forEach((el) => el.classList.toggle("active", el === c));
    renderDetail();
  });

  renderGrid();
  renderDetail();

  return {
    setCategory(cat) {
      activeCat = cat;
      filtersEl.querySelectorAll(".seg-btn").forEach((b) => { const act = b.dataset.cat === cat; b.classList.toggle("active", act); b.setAttribute("aria-selected", String(act)); });
      syncSegThumb(filtersEl);
      renderGrid();
    },
  };
}

/* ── 6. Telemetry (Radial GPU Offload Gauges, Profiles & Security Sandbox) ── */
export function initTelemetryStudio() {
  const modeTabs = document.getElementById("tel-mode-tabs");
  const benchPanel = document.getElementById("tel-panel-bench");
  const secPanel = document.getElementById("tel-panel-security");

  const setTelTab = (tab) => {
    const isSec = tab === "security";
    benchPanel.hidden = isSec;
    secPanel.hidden = !isSec;
    modeTabs?.querySelectorAll(".seg-btn").forEach((b) => { const act = b.dataset.telTab === tab; b.classList.toggle("active", act); b.setAttribute("aria-selected", String(act)); });
    syncSegThumb(modeTabs);
  };
  modeTabs?.addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (b) setTelTab(b.dataset.telTab);
  });

  // Radial SVG Offload Gauges with smooth sweep-in animation
  const radEl = document.getElementById("radial-gauges");
  const [m4, m9] = BENCHMARK_DATA.models;
  const r = 29, c = 2 * Math.PI * r;
  if (radEl) {
    radEl.innerHTML = [m4, m9].map((m) => `
      <div class="radial-card">
        <svg class="radial-svg" viewBox="0 0 76 76" aria-hidden="true">
          <circle cx="38" cy="38" r="${r}" fill="none" stroke="var(--bg-surface)" stroke-width="6" />
          <circle class="radial-progress" data-target="${((1 - m.gpuOffloadPct / 100) * c).toFixed(2)}" cx="38" cy="38" r="${r}" fill="none" stroke="${m.color}" stroke-width="6" stroke-linecap="round"
            stroke-dasharray="${c.toFixed(2)}" stroke-dashoffset="${((1 - m.gpuOffloadPct / 100) * c).toFixed(2)}" transform="rotate(-90 38 38)" />
          <text x="38" y="42" text-anchor="middle" fill="var(--text-primary)" font-family="var(--font-mono)" font-size="11.5" font-weight="600">${m.gpuOffloadPct.toFixed(0)}%</text>
        </svg>
        <div class="radial-meta">
          <strong>${escapeHtml(m.name)}</strong>
          <span>${m.gpuOffloadPct === 100 ? "100% GPU resident" : "22.7% CPU spill"}</span>
          <span class="mono" style="display:block;color:var(--brass);font-size:11px">${m.vramModelMb.toFixed(0)} MB model</span>
        </div>
      </div>
    `).join("");
  }

  const animateGauges = () => {
    if (!radEl || document.documentElement.dataset.motion === "reduced") return;
    radEl.querySelectorAll(".radial-progress").forEach((el) => {
      const target = el.dataset.target;
      el.style.transition = "none";
      el.style.strokeDashoffset = c.toFixed(2);
      void el.getBoundingClientRect();
      el.style.transition = "";
      el.style.strokeDashoffset = target;
    });
  };

  const barsEl = document.getElementById("bench-bars");
  const tbodyEl = document.getElementById("bench-tbody");
  if (barsEl && tbodyEl) {
    const metrics = [
      { label: "Decode Throughput (tok/s · higher better)", unit: " tok/s", max: 42, a: m4.tokensPerSec, b: m9.tokensPerSec },
      { label: "Coding Decode Speed (tok/s)", unit: " tok/s", max: 42, a: m4.codingTokensPerSec, b: m9.codingTokensPerSec },
      { label: "Model Footprint (MB · smaller leaves headroom)", unit: " MB", max: 6144, a: m4.modelSizeMb, b: m9.modelSizeMb },
    ];
    barsEl.innerHTML = metrics.map((m) => `
      <div>
        <div class="bench-metric-label">${escapeHtml(m.label)}</div>
        <div class="bench-row"><span class="bench-model-name">qwen3.5:4b</span><div class="bar-track"><div class="bar-fill" style="width:${((m.a / m.max) * 100).toFixed(1)}%;background:var(--accent)"></div></div><span class="bench-val">${m.a.toFixed(m.unit === " MB" ? 0 : 1)}${m.unit}</span></div>
        <div class="bench-row"><span class="bench-model-name">qwen3.5:9b</span><div class="bar-track"><div class="bar-fill" style="width:${((m.b / m.max) * 100).toFixed(1)}%;background:var(--brass)"></div></div><span class="bench-val">${m.b.toFixed(m.unit === " MB" ? 0 : 1)}${m.unit}</span></div>
      </div>
    `).join("");
    tbodyEl.innerHTML = `
      <tr><td>Tool Selection</td><td class="ok">PASS (3/3)</td><td class="ok">PASS (3/3)</td></tr>
      <tr><td>Multi-Step Planning</td><td class="ok">PASS (3/3)</td><td class="ok">PASS (3/3)</td></tr>
      <tr><td>Screenshot Vision</td><td class="ok">PASS</td><td class="fail">FAIL (text-only)</td></tr>
      <tr><td>VRAM Free After Load</td><td class="mono">${m4.vramFreeAfterMb.toLocaleString()} MB</td><td class="mono">${m9.vramFreeAfterMb.toLocaleString()} MB</td></tr>
      <tr><td>RAM Delta</td><td class="mono">+${m4.ramDeltaGb.toFixed(2)} GB</td><td class="mono">+${m9.ramDeltaGb.toFixed(2)} GB</td></tr>
    `;
  }

  // Profile Tuner
  const pTabs = document.getElementById("profile-tabs");
  const pDesc = document.getElementById("profile-desc");
  const pGauges = document.getElementById("profile-gauges");
  const renderProfile = (key) => {
    const p = PERFORMANCE_PROFILES[key];
    if (!p) return;
    pDesc.textContent = p.description;
    pGauges.innerHTML = [
      ["Active Model", p.model, p.model.includes("4b") ? 82 : 48],
      ["Context Window", `${p.numCtx.toLocaleString()} tok`, (p.numCtx / 8192) * 100],
      ["Max Output", `${p.maxTokens.toLocaleString()} tok`, (p.maxTokens / 4096) * 100],
      ["Idle Unload", p.keepAlive, (p.idleUnloadSec / 600) * 100],
      ["Min Free RAM", `${p.minFreeRamGb.toFixed(1)} GB`, (p.minFreeRamGb / 4) * 100],
      ["Min Free VRAM", `${p.minFreeVramMb} MB`, (p.minFreeVramMb / 1200) * 100],
    ].map(([k, v, pct]) => `<div class="gauge-box"><div class="gauge-label">${k}</div><div class="gauge-val">${v}</div><div class="gauge-track"><div class="gauge-fill" style="width:${Math.min(100, Math.max(12, pct)).toFixed(0)}%"></div></div></div>`).join("");
  };
  pTabs?.addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    pTabs.querySelectorAll(".seg-btn").forEach((el) => { el.classList.toggle("active", el === b); el.setAttribute("aria-selected", String(el === b)); });
    syncSegThumb(pTabs);
    renderProfile(b.dataset.profile);
  });
  renderProfile("balanced");

  // Security Sandbox
  const secInput = document.getElementById("sec-input");
  const secBtn = document.getElementById("sec-eval-btn");
  const secPresets = document.getElementById("sec-presets");
  const secBadge = document.getElementById("sec-verdict-badge");
  const secResult = document.getElementById("sec-result");
  if (secPresets && secInput && secResult) {
    secPresets.innerHTML = SECURITY_PRESETS.map((p) => `<button type="button" class="chip" data-probe="${escapeHtml(p.input)}">${escapeHtml(p.label)}</button>`).join("");
    const run = () => {
      const v = evaluatePolicy(secInput.value);
      secBadge.textContent = `PermissionLevel.${v.level}`;
      secBadge.className = `outcome-badge mono tone-${v.tone}`;
      secResult.className = `sec-result tone-${v.tone}`;
      secResult.innerHTML = `<h4 class="sec-verdict-title">${escapeHtml(v.title)}</h4><p class="sec-rule-detail">${escapeHtml(v.rule)}</p><div class="sec-meta-list">${v.tags.map((t) => `<code>${escapeHtml(t)}</code>`).join("")}</div>`;
    };
    secPresets.addEventListener("click", (e) => { const c = e.target.closest(".chip"); if (c) { secInput.value = c.dataset.probe; run(); } });
    secBtn?.addEventListener("click", run);
    secInput.addEventListener("keydown", (e) => { if (e.key === "Enter") run(); });
    run();
  }

  return { setTelTab, animateGauges };
}

/* ── 7. Why & Code: ADR Cards + SLOC Bar + Interactive Version Scrubber ──── */
export function initRationaleStudio() {
  const cmpEl = document.getElementById("compare-tbody");
  if (cmpEl) {
    cmpEl.innerHTML = CHATBOT_VS_ARIA.map((row) => `
      <tr>
        <td>${escapeHtml(row.aspect)}</td>
        <td>${escapeHtml(row.normal)}</td>
        <td>✓ ${escapeHtml(row.aria)}</td>
      </tr>
    `).join("");
  }

  const adrEl = document.getElementById("adr-list");
  if (adrEl) {
    adrEl.innerHTML = ADR_DECISIONS.map((d) => `
      <article class="adr-card spot-card" id="${escapeHtml(d.id)}">
        <span class="eyebrow">${escapeHtml(d.tag)}</span>
        <h3>${escapeHtml(d.title)}</h3>
        <div class="adr-compare">
          <div class="adr-mini adr-mini-ok"><span>Chosen</span>${escapeHtml(d.chosen)}</div>
          <div class="adr-mini adr-mini-no"><span>Rejected</span>${escapeHtml(d.rejected)}</div>
        </div>
        <p><strong>Why:</strong> ${escapeHtml(d.rationale)}</p>
        <p><strong>Trade-off:</strong> ${escapeHtml(d.tradeoff)}</p>
      </article>
    `).join("");
  }

  const howEl = document.getElementById("howto-list");
  if (howEl) {
    howEl.innerHTML = HOW_TO_RUN_STEPS.map((st) => `
      <div class="howto-item">
        <div class="howto-head"><span class="howto-num">STEP ${escapeHtml(st.step)}</span><h3>${escapeHtml(st.title)}</h3></div>
        <div class="copy-cmd-box" style="margin-bottom:0">
          <code class="mono">${escapeHtml(st.cmd)}</code>
          <button type="button" class="copy-btn" data-copy="${escapeHtml(st.cmd)}">Copy</button>
        </div>
        <p class="howto-note">${escapeHtml(st.note)}</p>
      </div>
    `).join("");
  }
  const copyAllBtn = document.getElementById("copy-all-setup");
  if (copyAllBtn) {
    copyAllBtn.dataset.copy = HOW_TO_RUN_STEPS.map((st) => st.cmd).join("\n");
    copyAllBtn.dataset.copyLabel = `${HOW_TO_RUN_STEPS.length} setup commands`;
  }

  const barEl = document.getElementById("sloc-bar");
  const gridEl = document.getElementById("sloc-grid");
  if (barEl && gridEl) {
    const total = REPO_MODULES.reduce((s, m) => s + m.lines, 0);
    barEl.innerHTML = REPO_MODULES.map((m) => `<div class="sloc-seg" data-mod="${escapeHtml(m.id)}" title="${escapeHtml(m.label)}: ${m.lines.toLocaleString()} lines" style="width:${((m.lines / total) * 100).toFixed(2)}%;background:${m.color}"></div>`).join("");
    gridEl.innerHTML = REPO_MODULES.map((m) => `
      <a class="sloc-card" data-mod="${escapeHtml(m.id)}" href="${escapeHtml(m.ghPath.includes(".") ? ghBlob(m.ghPath) : ghTree(m.ghPath))}" target="_blank" rel="noopener noreferrer">
        <div class="sloc-head"><span><i class="sloc-swatch" style="background:${m.color}"></i>${escapeHtml(m.label)}</span><span class="sloc-count">${m.lines.toLocaleString()}</span></div>
        <p class="sloc-role">${escapeHtml(m.role)}</p>
        <div class="sloc-meta">${m.files} files · ${((m.lines / total) * 100).toFixed(1)}% ↗</div>
      </a>
    `).join("");
    barEl.addEventListener("pointermove", (e) => {
      const seg = e.target.closest(".sloc-seg");
      if (seg) gridEl.querySelectorAll(".sloc-card").forEach((c) => c.classList.toggle("highlighted", c.dataset.mod === seg.dataset.mod));
    });
    barEl.addEventListener("pointerleave", () => gridEl.querySelectorAll(".sloc-card").forEach((c) => c.classList.remove("highlighted")));
  }

  // Interactive Version Scrubber
  const pillsEl = document.getElementById("evo-pills");
  const spotEl = document.getElementById("evo-spotlight");
  if (pillsEl && spotEl) {
    let idx = EVOLUTION_TIMELINE.length - 1;
    const renderEvo = () => {
      const e = EVOLUTION_TIMELINE[idx];
      pillsEl.innerHTML = EVOLUTION_TIMELINE.map((item, i) => `<button type="button" class="chip ${i === idx ? "active" : ""}" data-i="${i}">${escapeHtml(item.version)}</button>`).join("");
      spotEl.innerHTML = `
        <div class="insp-fade">
          <span class="evo-ver">${escapeHtml(e.version)}</span>
          <span class="evo-hi">${escapeHtml(e.highlight)}</span>
          <h3>${escapeHtml(e.headline)}</h3>
          <p>${escapeHtml(e.detail)}</p>
        </div>
      `;
    };
    pillsEl.addEventListener("click", (e) => {
      const c = e.target.closest(".chip");
      if (c) { idx = Number(c.dataset.i); renderEvo(); }
    });
    renderEvo();
  }

  return {
    focusAdr(adrId) {
      adrEl?.querySelectorAll(".adr-card").forEach((c) => c.classList.toggle("focused", c.id === adrId));
      document.getElementById(adrId)?.scrollIntoView({ behavior: "smooth", block: "center" });
    },
  };
}

/* ── 8. Command Palette (Ctrl+K) ──────────────────────────────────────────── */
export function initCommandPalette({ navigateTo, toggleTheme, toggleMotion }) {
  const backdrop = document.getElementById("palette-backdrop");
  const openBtn = document.getElementById("btn-palette");
  const input = document.getElementById("palette-input");
  const resultsEl = document.getElementById("palette-results");
  if (!backdrop || !input || !resultsEl) return;

  const actions = [
    { title: "00 · Overview & Story", group: "View", run: () => navigateTo("overview") },
    { title: "01 · Why Built, Chatbot vs ARIA & ADRs", group: "View", run: () => navigateTo("why") },
    { title: "02 · Architecture — Interactive Node Graph", group: "View", run: () => navigateTo("architecture", { archMode: "graph" }) },
    { title: "02 · Architecture — 6-Stage Pipeline Trace", group: "View", run: () => navigateTo("architecture", { archMode: "pipeline" }) },
    { title: "03 · Canvas Lab — Live Fourier Epicycles", group: "Demo", run: () => navigateTo("canvas", { lab: "fourier" }) },
    { title: "03 · Canvas Lab — Safe-AST Function Explorer", group: "Demo", run: () => navigateTo("canvas", { lab: "function" }) },
    { title: "03 · Canvas Lab — 24-Block Schema Registry", group: "Demo", run: () => navigateTo("canvas", { lab: "registry" }) },
    { title: "04 · Tech Stack — Active 20 & Removed Bloat", group: "View", run: () => navigateTo("stack") },
    { title: "05 · Benchmarks — RTX 3050 4B vs 9B", group: "View", run: () => navigateTo("telemetry", { telTab: "bench" }) },
    { title: "05 · Security — Zero-Trust Policy Sandbox", group: "Demo", run: () => navigateTo("telemetry", { telTab: "security" }) },
    { title: "06 · Codebase, Releases & 4-Step Setup", group: "View", run: () => navigateTo("codebase") },
    { title: "Open GitHub Repository (shashankshukla981/aria)", group: "GitHub", run: () => window.open(GITHUB_INFO.url, "_blank", "noopener,noreferrer") },
    { title: "Toggle Theme (Obsidian / Ivory)", group: "Action", run: toggleTheme },
    { title: "Toggle Motion Intensity (Full / Calm)", group: "Action", run: toggleMotion },
    ...TECH_STACK.slice(0, 10).map((t) => ({
      title: `${t.name} (${t.version})`,
      group: "Library",
      run: () => {
        navigateTo("stack");
        const s = document.getElementById("stack-search");
        if (s) { s.value = t.name.split(" ")[0]; s.dispatchEvent(new Event("input")); }
      },
    })),
  ];

  let selectedIdx = 0;
  let visible = actions;

  const render = () => {
    const q = input.value.trim().toLowerCase();
    visible = q ? actions.filter((a) => `${a.title} ${a.group}`.toLowerCase().includes(q)) : actions;
    selectedIdx = Math.min(selectedIdx, Math.max(0, visible.length - 1));
    resultsEl.innerHTML = visible.length
      ? visible.map((a, i) => `<button type="button" class="pal-item ${i === selectedIdx ? "selected" : ""}" role="option" aria-selected="${i === selectedIdx}" data-i="${i}"><span class="pal-title">${escapeHtml(a.title)}</span><span class="pal-group">${escapeHtml(a.group)}</span></button>`).join("")
      : `<div style="padding:18px;text-align:center;color:var(--text-muted);font-size:13px">No matching commands</div>`;
  };
  const open = () => { backdrop.hidden = false; input.value = ""; selectedIdx = 0; render(); setTimeout(() => input.focus(), 10); };
  const close = () => { backdrop.hidden = true; };

  openBtn?.addEventListener("click", open);
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) close(); });
  resultsEl.addEventListener("click", (e) => {
    const it = e.target.closest(".pal-item");
    if (!it) return;
    const act = visible[Number(it.dataset.i)];
    close();
    act?.run();
  });
  input.addEventListener("input", () => { selectedIdx = 0; render(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); selectedIdx = (selectedIdx + 1) % Math.max(visible.length, 1); render(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); selectedIdx = (selectedIdx - 1 + Math.max(visible.length, 1)) % Math.max(visible.length, 1); render(); }
    else if (e.key === "Enter" && visible[selectedIdx]) { e.preventDefault(); const act = visible[selectedIdx]; close(); act.run(); }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); backdrop.hidden ? open() : close(); }
    else if (e.key === "Escape" && !backdrop.hidden) close();
  });
}

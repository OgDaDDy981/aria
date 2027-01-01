/* ==========================================================================
   ARIA v7.1.0 Showcase — Interactive Modules & Instrument Controllers
   ========================================================================== */

import {
  ADR_DECISIONS,
  ARCHITECTURE_LAYERS,
  BENCHMARK_DATA,
  COMPONENT_REGISTRY_LIST,
  EVOLUTION_TIMELINE,
  PERFORMANCE_PROFILES,
  PIPELINE_SCENARIOS,
  REPO_MODULES,
  SECURITY_PRESETS,
  TECH_STACK,
} from "./data.js";
import { compileSafeExpr, computeFourierSeries } from "./math-engine.js";

const SVG_NS = "http://www.w3.org/2000/svg";

function escapeHtml(str) {
  return String(str ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

function svgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

/** Positions a sliding pill thumb behind the active button in a .segmented control. */
export function syncSegThumb(container) {
  if (!container) return;
  const thumb = container.querySelector(".seg-thumb");
  const active = container.querySelector(".seg-btn.active");
  if (!thumb || !active) return;
  thumb.style.width = `${active.offsetWidth}px`;
  thumb.style.transform = `translate3d(${active.offsetLeft}px, 0, 0)`;
}

/* ── 1. Hero Resonance Core & Orbital Particles ───────────────────────────── */
const CORE_STATES = {
  online: {
    status: "GPU RESIDENT · 4B",
    caption: "Single-model VRAM lock holding <code>qwen3.5:4b</code> resident at 37.76 tok/s on 6 GB RTX 3050.",
    speed: 0.35,
  },
  routing: {
    status: "INTENT ROUTER · 0 TOK",
    caption: "Hybrid router classifies <code>IntentCategory</code>, locks named entities, and checks deterministic fast-paths.",
    speed: 0.9,
  },
  running: {
    status: "TOOL EXECUTING",
    caption: "Constrained ReAct loop invoking sandboxed Office, Playwright, Win32, or Safe-AST visualizer tools.",
    speed: 1.55,
  },
  approval: {
    status: "HITL GATE · PAUSED",
    caption: "Execution suspended on <code>threading.Event</code> awaiting explicit user confirmation for a sensitive action.",
    speed: 0.16,
  },
  verified: {
    status: "OUTCOME VERIFIED",
    caption: "Independent engine reopened artifacts from disk and received <code>render_ack</code> confirming real success.",
    speed: 0.5,
  },
};

export function initResonanceCore() {
  const dial = document.getElementById("core-dial");
  if (dial) {
    for (let i = 0; i < 48; i++) {
      const ang = (i * Math.PI * 2) / 48;
      const major = i % 4 === 0;
      const r1 = major ? 148 : 152;
      const r2 = 160;
      dial.appendChild(
        svgEl("line", {
          x1: (180 + Math.cos(ang) * r1).toFixed(1),
          y1: (180 + Math.sin(ang) * r1).toFixed(1),
          x2: (180 + Math.cos(ang) * r2).toFixed(1),
          y2: (180 + Math.sin(ang) * r2).toFixed(1),
          "stroke-opacity": major ? "0.52" : "0.22",
        })
      );
    }
  }

  const instrument = document.getElementById("hero-instrument");
  const statusEl = document.getElementById("core-status-text");
  const captionEl = document.getElementById("core-caption");
  const tabsWrap = instrument?.querySelector(".core-state-tabs");
  let particleSpeed = CORE_STATES.online.speed;

  if (tabsWrap) {
    tabsWrap.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      const state = btn.dataset.state;
      const info = CORE_STATES[state];
      if (!info) return;
      tabsWrap.querySelectorAll(".seg-btn").forEach((b) => {
        const isAct = b === btn;
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-selected", String(isAct));
      });
      instrument.dataset.coreState = state;
      statusEl.textContent = info.status;
      captionEl.innerHTML = info.caption;
      particleSpeed = info.speed;
      syncSegThumb(tabsWrap);
    });
    requestAnimationFrame(() => syncSegThumb(tabsWrap));
  }

  // Subtle warm-toned orbital particle canvas (copper/brass/alabaster — ZERO BLUE)
  const canvas = document.getElementById("core-particles");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const particles = Array.from({ length: 28 }, (_, i) => ({
    angle: (i / 28) * Math.PI * 2,
    radius: 0.24 + ((i * 37) % 100) * 0.0022,
    size: 1.1 + ((i * 19) % 10) * 0.14,
    drift: ((i % 2 === 0 ? 1 : -1) * (0.0025 + ((i * 13) % 10) * 0.00045)),
    hueType: i % 3,
  }));

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  resize();
  window.addEventListener("resize", resize);

  function frame() {
    const motionOff = document.documentElement.dataset.motion === "reduced" ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const isLight = document.documentElement.dataset.theme === "ivory";
    const w = canvas.getBoundingClientRect().width;
    const h = canvas.getBoundingClientRect().height;
    ctx.clearRect(0, 0, w, h);

    const cx = w / 2;
    const cy = h / 2;
    const maxR = Math.min(w, h);

    for (const p of particles) {
      if (!motionOff) {
        p.angle += p.drift * particleSpeed;
      }
      const x = cx + Math.cos(p.angle) * maxR * p.radius;
      const y = cy + Math.sin(p.angle) * maxR * p.radius;
      let color = isLight ? "rgba(179, 72, 27, 0.36)" : "rgba(222, 118, 66, 0.52)";
      if (p.hueType === 1) color = isLight ? "rgba(135, 99, 34, 0.32)" : "rgba(200, 163, 96, 0.45)";
      if (p.hueType === 2) color = isLight ? "rgba(86, 78, 67, 0.25)" : "rgba(243, 237, 226, 0.32)";
      ctx.beginPath();
      ctx.fillStyle = color;
      ctx.arc(x, y, p.size, 0, Math.PI * 2);
      ctx.fill();
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  // Subtle parallax depth on hero instrument hover
  const stage = document.getElementById("core-stage");
  const coreSvg = stage?.querySelector(".core-svg");
  if (stage && coreSvg) {
    stage.addEventListener("pointermove", (e) => {
      if (document.documentElement.dataset.motion === "reduced") return;
      const r = stage.getBoundingClientRect();
      const dx = (e.clientX - r.left) / r.width - 0.5;
      const dy = (e.clientY - r.top) / r.height - 0.5;
      coreSvg.style.transform = `translate3d(${(dx * 12).toFixed(1)}px, ${(dy * 12).toFixed(1)}px, 0)`;
    });
    stage.addEventListener("pointerleave", () => {
      coreSvg.style.transform = "translate3d(0, 0, 0)";
    });
  }
}

/* ── 2. Interactive 7-Layer Architecture Blueprint ────────────────────────── */
export function initArchitectureBlueprint() {
  const listEl = document.getElementById("arch-layers");
  const inspEl = document.getElementById("arch-inspector");
  const packet = document.getElementById("arch-bus-packet");
  const traceBtn = document.getElementById("btn-trace-arch");
  const traceLabel = document.getElementById("trace-arch-label");
  if (!listEl || !inspEl) return;

  let activeIdx = 3; // Start focused on Intelligence & Contracts
  let traceTimer = null;

  function renderLayers() {
    listEl.innerHTML = ARCHITECTURE_LAYERS.map((layer, idx) => `
      <button
        type="button"
        role="tab"
        aria-selected="${idx === activeIdx}"
        class="arch-layer-btn ${idx === activeIdx ? "active" : "dimmed"}"
        data-idx="${idx}"
      >
        <span class="arch-idx">${escapeHtml(layer.index)}</span>
        <span style="min-width:0">
          <span class="arch-name" style="display:block">${escapeHtml(layer.name)}</span>
          <span class="arch-files" style="display:block">${escapeHtml(layer.files)}</span>
        </span>
        <span class="arch-stat-pill">${escapeHtml(layer.stat)}</span>
      </button>
    `).join("");

    if (packet) {
      const busSvg = document.getElementById("arch-bus-svg");
      const activeBtn = listEl.querySelector(`.arch-layer-btn[data-idx="${activeIdx}"]`);
      if (busSvg && activeBtn) {
        const busRect = busSvg.getBoundingClientRect();
        const btnRect = activeBtn.getBoundingClientRect();
        if (busRect.height > 0) {
          const yNorm = ((btnRect.top + btnRect.height / 2) - busRect.top) / busRect.height;
          const svgY = Math.max(24, Math.min(596, yNorm * 620));
          packet.setAttribute("cy", svgY.toFixed(1));
          packet.style.transform = "";
        }
      }
    }
  }

  function renderInspector() {
    const layer = ARCHITECTURE_LAYERS[activeIdx];
    inspEl.innerHTML = `
      <div class="insp-fade">
        <div class="insp-head">
          <span class="eyebrow">Layer ${escapeHtml(layer.index)} · ${escapeHtml(layer.badge)}</span>
          <span class="mono muted" style="font-size:11.5px">${escapeHtml(layer.stat)}</span>
        </div>
        <h3 class="insp-title">${escapeHtml(layer.name)}</h3>
        <p class="insp-summary">${escapeHtml(layer.summary)}</p>

        <div class="insp-block">
          <p class="insp-label">Source Modules</p>
          <code>${escapeHtml(layer.files)}</code>
        </div>

        <div class="insp-block">
          <p class="insp-label">How It Works</p>
          <ul class="insp-list">
            ${layer.how.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}
          </ul>
        </div>

        <div class="insp-block">
          <p class="insp-label">Why It Was Built This Way</p>
          <p class="insp-why">${escapeHtml(layer.why)}</p>
        </div>

        <div class="insp-block">
          <p class="insp-label">Active Safeguards</p>
          <div class="guard-chips">
            ${layer.guards.map((g) => `<span class="guard-chip">${escapeHtml(g)}</span>`).join("")}
          </div>
        </div>
      </div>
    `;
  }

  function stopTrace() {
    if (traceTimer) {
      clearInterval(traceTimer);
      traceTimer = null;
    }
    if (traceLabel) traceLabel.textContent = "Trace Request Flow";
  }

  listEl.addEventListener("click", (e) => {
    const btn = e.target.closest(".arch-layer-btn");
    if (!btn) return;
    stopTrace();
    activeIdx = Number(btn.dataset.idx);
    renderLayers();
    renderInspector();
  });

  if (traceBtn) {
    traceBtn.addEventListener("click", () => {
      if (traceTimer) {
        stopTrace();
        return;
      }
      activeIdx = 0;
      renderLayers();
      renderInspector();
      if (traceLabel) traceLabel.textContent = "Stop Trace";
      traceTimer = setInterval(() => {
        if (activeIdx >= ARCHITECTURE_LAYERS.length - 1) {
          stopTrace();
          return;
        }
        activeIdx++;
        renderLayers();
        renderInspector();
      }, 1350);
    });
  }

  renderLayers();
  renderInspector();
}

/* ── 3. Live 6-Stage Request Pipeline Simulator ───────────────────────────── */
export function initPipelineSimulator() {
  const tabsEl = document.getElementById("scenario-tabs");
  const promptEl = document.getElementById("pipe-prompt");
  const outcomeEl = document.getElementById("pipe-outcome");
  const stepsEl = document.getElementById("pipe-steps");
  const fillEl = document.getElementById("pipe-track-fill");
  const sseEl = document.getElementById("pipe-sse-log");
  const metaEl = document.getElementById("pipe-meta");
  const playBtn = document.getElementById("btn-pipe-play");
  const stepBtn = document.getElementById("btn-pipe-step");
  if (!tabsEl || !stepsEl) return;

  tabsEl.insertAdjacentHTML(
    "beforeend",
    PIPELINE_SCENARIOS.map((s, i) => `
      <button type="button" class="seg-btn ${i === 0 ? "active" : ""}" role="tab" aria-selected="${i === 0}" data-sc="${escapeHtml(s.id)}">
        ${escapeHtml(s.label)}
      </button>
    `).join("")
  );

  let current = PIPELINE_SCENARIOS[0];
  let stepIdx = 0;
  let timer = null;

  function clearTimer() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  function renderFrame() {
    promptEl.textContent = `"${current.prompt}"`;
    metaEl.textContent = `${current.tokens} · seq 1..${Math.max(stepIdx + 1, 1)}`;
    const finished = stepIdx >= current.steps.length - 1;
    outcomeEl.textContent = finished ? current.outcome : `STAGE ${stepIdx + 1} / ${current.steps.length}`;
    outcomeEl.className = `outcome-badge mono ${finished ? `tone-${current.outcomeTone}` : ""}`;
    fillEl.style.transform = `scaleX(${((stepIdx + 1) / current.steps.length).toFixed(3)})`;

    stepsEl.innerHTML = current.steps.map((st, idx) => {
      const reached = idx <= stepIdx;
      const isCur = idx === stepIdx;
      return `
        <li class="pipe-step state-${escapeHtml(st.status)} ${reached ? "reached" : ""} ${isCur ? "current" : ""}">
          <div class="pipe-step-head">
            <span class="pipe-num">0${idx + 1}</span>
            <span class="pipe-status-dot">${reached ? escapeHtml(st.status) : "queued"}</span>
          </div>
          <h4 class="pipe-stage-name">${escapeHtml(st.stage)}</h4>
          <p class="pipe-stage-detail">${escapeHtml(st.detail)}</p>
        </li>
      `;
    }).join("");

    sseEl.innerHTML = current.steps
      .slice(0, stepIdx + 1)
      .map((st, idx) => {
        const cls = st.status === "block" ? "sse-line-block" : st.status === "skip" ? "sse-line-skip" : "sse-line-pass";
        return `<span class="${cls}">[seq=${idx + 1}]</span> ${escapeHtml(st.event)}`;
      })
      .join("\n");
    sseEl.scrollTop = sseEl.scrollHeight;
  }

  function playScenario() {
    clearTimer();
    stepIdx = 0;
    renderFrame();
    const fast = document.documentElement.dataset.motion === "reduced";
    if (fast) {
      stepIdx = current.steps.length - 1;
      renderFrame();
      return;
    }
    timer = setInterval(() => {
      if (stepIdx >= current.steps.length - 1) {
        clearTimer();
        return;
      }
      stepIdx++;
      renderFrame();
    }, 680);
  }

  tabsEl.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    const sc = PIPELINE_SCENARIOS.find((s) => s.id === btn.dataset.sc);
    if (!sc) return;
    current = sc;
    tabsEl.querySelectorAll(".seg-btn").forEach((b) => {
      const act = b === btn;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    syncSegThumb(tabsEl);
    playScenario();
  });

  playBtn?.addEventListener("click", playScenario);
  stepBtn?.addEventListener("click", () => {
    clearTimer();
    stepIdx = stepIdx >= current.steps.length - 1 ? 0 : stepIdx + 1;
    renderFrame();
  });

  requestAnimationFrame(() => syncSegThumb(tabsEl));
  // Display completed initial frame cleanly on load
  stepIdx = current.steps.length - 1;
  renderFrame();
}

/* ── 4. Interactive ARIA Canvas Lab (Zero-eval Math + Fourier + Registry) ─── */
const FN_PRESETS = {
  parabola: {
    expr: "a*x^2 + b*x + c",
    domain: [-6, 6],
    refY: [-10, 22],
    params: [
      { key: "a", label: "Curvature (a)", min: -3, max: 3, step: 0.1, value: 1 },
      { key: "b", label: "Linear slope (b)", min: -6, max: 6, step: 0.2, value: 0 },
      { key: "c", label: "Y-intercept (c)", min: -8, max: 8, step: 0.5, value: 0 },
    ],
  },
  damped: {
    expr: "a*exp(-b*abs(x))*cos(c*x)",
    domain: [-6, 6],
    refY: [-3.2, 3.2],
    params: [
      { key: "a", label: "Amplitude (a)", min: 0.4, max: 3, step: 0.1, value: 2 },
      { key: "b", label: "Damping (b)", min: 0, max: 1, step: 0.05, value: 0.3 },
      { key: "c", label: "Angular freq (c)", min: 1, max: 6, step: 0.2, value: 3 },
    ],
  },
  gaussian: {
    expr: "(1/(b*sqrt(2*pi)))*exp(-0.5*((x-a)/b)^2)",
    domain: [-6, 6],
    refY: [-0.08, 1.05],
    params: [
      { key: "a", label: "Mean (a = μ)", min: -3.5, max: 3.5, step: 0.1, value: 0 },
      { key: "b", label: "Std dev (b = σ)", min: 0.45, max: 2.5, step: 0.05, value: 1 },
      { key: "c", label: "Unused (c)", min: 0, max: 1, step: 0.1, value: 0 },
    ],
  },
  cubic: {
    expr: "a*x^3 + b*x + c",
    domain: [-3.5, 3.5],
    refY: [-18, 18],
    params: [
      { key: "a", label: "Cubic (a)", min: -2, max: 2, step: 0.1, value: 0.5 },
      { key: "b", label: "Linear (b)", min: -8, max: 8, step: 0.25, value: -2 },
      { key: "c", label: "Offset (c)", min: -6, max: 6, step: 0.5, value: 0 },
    ],
  },
};

export function initCanvasLab() {
  const labTabs = document.getElementById("lab-tabs");
  if (!labTabs) return;

  labTabs.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    const target = btn.dataset.lab;
    labTabs.querySelectorAll(".seg-btn").forEach((b) => {
      const act = b === btn;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    document.querySelectorAll(".lab-panel").forEach((panel) => {
      const show = panel.id === `lab-panel-${target}`;
      panel.hidden = !show;
      panel.classList.toggle("active", show);
    });
    syncSegThumb(labTabs);
  });
  requestAnimationFrame(() => syncSegThumb(labTabs));

  initFunctionExplorer();
  initFourierLab();
  initComponentRegistryTab();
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

  if (yMin <= 0 && yMax >= 0) {
    g.appendChild(svgEl("line", { x1: pad.l, y1: sy(0), x2: W - pad.r, y2: sy(0), stroke: "var(--border-strong)", "stroke-width": 1.4 }));
  }
  if (xMin <= 0 && xMax >= 0) {
    g.appendChild(svgEl("line", { x1: sx(0), y1: pad.t, x2: sx(0), y2: H - pad.b, stroke: "var(--border-strong)", "stroke-width": 1.4 }));
  }

  svg.appendChild(g);
  return { sx, sy, plotW, plotH };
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

  let activePresetKey = "parabola";
  let values = { a: 1, b: 0, c: 0 };
  let compiled = null;
  let lastScale = null;

  function renderSliders() {
    const preset = FN_PRESETS[activePresetKey];
    slidersWrap.innerHTML = preset.params.map((p) => `
      <div class="slider-item">
        <div class="slider-head">
          <label for="fn-param-${p.key}">${escapeHtml(p.label)}</label>
          <span class="mono slider-val" id="fn-val-${p.key}">${values[p.key].toFixed(2).replace(/\.00$/, ".0")}</span>
        </div>
        <input type="range" id="fn-param-${p.key}" data-key="${p.key}" min="${p.min}" max="${p.max}" step="${p.step}" value="${values[p.key]}" />
      </div>
    `).join("");
  }

  function compileCurrent() {
    try {
      compiled = compileSafeExpr(exprInput.value, ["a", "b", "c"]);
      errEl.hidden = true;
      errEl.textContent = "";
      return true;
    } catch (err) {
      errEl.hidden = false;
      errEl.textContent = `AST Rejected: ${err.message}`;
      return false;
    }
  }

  function drawPlot() {
    if (!compileCurrent()) return;
    const preset = FN_PRESETS[activePresetKey];
    const [xMin, xMax] = preset.domain;
    const samples = 240;
    const pts = [];
    let obsMin = Infinity;
    let obsMax = -Infinity;

    for (let i = 0; i <= samples; i++) {
      const x = xMin + ((xMax - xMin) * i) / samples;
      const y = compiled.evaluate({ x, a: values.a, b: values.b, c: values.c });
      pts.push({ x, y });
      if (Number.isFinite(y)) {
        obsMin = Math.min(obsMin, y);
        obsMax = Math.max(obsMax, y);
      }
    }

    let yMin = preset.refY[0];
    let yMax = preset.refY[1];
    if (!lockY.checked && Number.isFinite(obsMin) && Number.isFinite(obsMax)) {
      const span = Math.max(obsMax - obsMin, 1);
      yMin = obsMin - span * 0.12;
      yMax = obsMax + span * 0.12;
    }

    const W = 640;
    const H = 340;
    const pad = { l: 48, r: 22, t: 20, b: 32 };
    svg.innerHTML = "";
    const { sx, sy } = drawAxesGrid(svg, { W, H, pad, xMin, xMax, yMin, yMax });
    lastScale = { W, H, pad, xMin, xMax, yMin, yMax, sx, sy };

    // Build clipped SVG path
    let d = "";
    let penDown = false;
    for (const p of pts) {
      if (!Number.isFinite(p.y) || p.y < yMin - (yMax - yMin) * 0.5 || p.y > yMax + (yMax - yMin) * 0.5) {
        penDown = false;
        continue;
      }
      const px = sx(p.x).toFixed(2);
      const py = sy(p.y).toFixed(2);
      d += penDown ? ` L${px} ${py}` : `M${px} ${py}`;
      penDown = true;
    }

    const clipId = "fnPlotClip";
    const defs = svgEl("defs");
    const clip = svgEl("clipPath", { id: clipId });
    clip.appendChild(svgEl("rect", { x: pad.l, y: pad.t, width: W - pad.l - pad.r, height: H - pad.t - pad.b }));
    defs.appendChild(clip);
    svg.appendChild(defs);

    const curveGroup = svgEl("g", { "clip-path": `url(#${clipId})` });
    curveGroup.appendChild(svgEl("path", {
      d,
      fill: "none",
      stroke: "var(--accent)",
      "stroke-width": 2.8,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
    }));

    // Vertex marker for parabola preset
    if (activePresetKey === "parabola" && Math.abs(values.a) > 1e-6) {
      const vx = -values.b / (2 * values.a);
      const vy = compiled.evaluate({ x: vx, ...values });
      if (Number.isFinite(vy) && vx >= xMin && vx <= xMax) {
        curveGroup.appendChild(svgEl("circle", { cx: sx(vx), cy: sy(vy), r: 5, fill: "var(--brass)", stroke: "var(--bg-surface)", "stroke-width": 2 }));
      }
    }
    svg.appendChild(curveGroup);

    // Crosshair group for hover inspection
    const cross = svgEl("g", { id: "fn-crosshair", opacity: "0" });
    cross.appendChild(svgEl("line", { id: "fn-cross-v", y1: pad.t, y2: H - pad.b, stroke: "var(--brass)", "stroke-dasharray": "4 4", "stroke-width": 1.2 }));
    cross.appendChild(svgEl("circle", { id: "fn-cross-dot", r: 5, fill: "var(--accent)", stroke: "var(--text-primary)", "stroke-width": 1.8 }));
    svg.appendChild(cross);

    eqEl.textContent = `f(x) = ${exprInput.value.trim()}   [a=${values.a.toFixed(1)}, b=${values.b.toFixed(1)}, c=${values.c.toFixed(1)}]`;

    // Telemetry strip
    if (activePresetKey === "parabola") {
      if (Math.abs(values.a) < 1e-6) {
        telEl.innerHTML = [
          ["Mode", "Linear (a = 0)"],
          ["Slope", values.b.toFixed(2)],
          ["Y-Intercept", `(0, ${values.c.toFixed(2)})`],
          ["Evaluator", "Pure AST"],
        ].map(([k, v]) => `<div class="tel-cell"><span class="tel-k">${k}</span><span class="tel-v">${v}</span></div>`).join("");
      } else {
        const vx = -values.b / (2 * values.a);
        const vy = compiled.evaluate({ x: vx, ...values });
        const disc = values.b * values.b - 4 * values.a * values.c;
        const roots = disc < 0 ? "Complex (Δ < 0)" : disc === 0 ? `${vx.toFixed(2)}` : `${((-values.b - Math.sqrt(disc)) / (2 * values.a)).toFixed(2)}, ${((-values.b + Math.sqrt(disc)) / (2 * values.a)).toFixed(2)}`;
        telEl.innerHTML = [
          ["Vertex", `(${vx.toFixed(2)}, ${vy.toFixed(2)})`],
          ["Discriminant Δ", disc.toFixed(2)],
          ["Real Roots", roots],
          ["Opening", values.a > 0 ? "Upward" : "Downward"],
        ].map(([k, v]) => `<div class="tel-cell"><span class="tel-k">${k}</span><span class="tel-v">${v}</span></div>`).join("");
      }
    } else {
      telEl.innerHTML = [
        ["Domain", `[${xMin}, ${xMax}]`],
        ["Sample Min", Number.isFinite(obsMin) ? obsMin.toFixed(2) : "—"],
        ["Sample Max", Number.isFinite(obsMax) ? obsMax.toFixed(2) : "—"],
        ["Y-Intercept", Number.isFinite(compiled.evaluate({ x: 0, ...values })) ? compiled.evaluate({ x: 0, ...values }).toFixed(2) : "—"],
      ].map(([k, v]) => `<div class="tel-cell"><span class="tel-k">${k}</span><span class="tel-v">${v}</span></div>`).join("");
    }
  }

  presetsWrap.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    activePresetKey = chip.dataset.preset;
    presetsWrap.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c === chip));
    const p = FN_PRESETS[activePresetKey];
    exprInput.value = p.expr;
    values = Object.fromEntries(p.params.map((item) => [item.key, item.value]));
    renderSliders();
    drawPlot();
  });

  slidersWrap.addEventListener("input", (e) => {
    const input = e.target;
    if (!input.dataset.key) return;
    const k = input.dataset.key;
    values[k] = Number(input.value);
    const valSpan = document.getElementById(`fn-val-${k}`);
    if (valSpan) valSpan.textContent = values[k].toFixed(2).replace(/\.00$/, ".0");
    drawPlot();
  });

  exprInput.addEventListener("input", drawPlot);
  lockY.addEventListener("change", drawPlot);
  resetBtn.addEventListener("click", () => {
    const p = FN_PRESETS[activePresetKey];
    exprInput.value = p.expr;
    values = Object.fromEntries(p.params.map((item) => [item.key, item.value]));
    lockY.checked = true;
    renderSliders();
    drawPlot();
  });

  svg.addEventListener("pointermove", (e) => {
    if (!lastScale || !compiled) return;
    const r = svg.getBoundingClientRect();
    const mx = ((e.clientX - r.left) / r.width) * lastScale.W;
    const { pad, W, xMin, xMax, sx, sy, yMin, yMax } = lastScale;
    const clampedX = Math.max(pad.l, Math.min(W - pad.r, mx));
    const xVal = xMin + ((clampedX - pad.l) / (W - pad.l - pad.r)) * (xMax - xMin);
    const yVal = compiled.evaluate({ x: xVal, ...values });
    const cross = svg.querySelector("#fn-crosshair");
    const cv = svg.querySelector("#fn-cross-v");
    const cd = svg.querySelector("#fn-cross-dot");
    if (!cross || !cv || !cd) return;

    if (Number.isFinite(yVal) && yVal >= yMin && yVal <= yMax) {
      cross.setAttribute("opacity", "1");
      cv.setAttribute("x1", sx(xVal).toFixed(1));
      cv.setAttribute("x2", sx(xVal).toFixed(1));
      cd.setAttribute("cx", sx(xVal).toFixed(1));
      cd.setAttribute("cy", sy(yVal).toFixed(1));
      readoutEl.textContent = `x = ${xVal.toFixed(2)}  ·  y = ${yVal.toFixed(2)}`;
    } else {
      cross.setAttribute("opacity", "0");
      readoutEl.textContent = `x = ${xVal.toFixed(2)}  ·  y out of range`;
    }
  });
  svg.addEventListener("pointerleave", () => {
    const cross = svg.querySelector("#fn-crosshair");
    if (cross) cross.setAttribute("opacity", "0");
    readoutEl.textContent = "Hover curve to inspect (x, y)";
  });

  renderSliders();
  drawPlot();
}

function initFourierLab() {
  const wavesWrap = document.getElementById("four-waveforms");
  const nInput = document.getElementById("four-n");
  const fInput = document.getElementById("four-freq");
  const aInput = document.getElementById("four-amp");
  const nVal = document.getElementById("four-n-val");
  const fVal = document.getElementById("four-freq-val");
  const aVal = document.getElementById("four-amp-val");
  const showTarget = document.getElementById("four-show-target");
  const showFund = document.getElementById("four-show-fund");
  const eqEl = document.getElementById("four-eq");
  const svg = document.getElementById("four-svg");
  const telEl = document.getElementById("four-telemetry");
  if (!svg || !nInput) return;

  let waveform = "square";

  function draw() {
    const harmonics = Number(nInput.value);
    const freq = Number(fInput.value);
    const amp = Number(aInput.value);
    nVal.textContent = String(harmonics);
    fVal.textContent = `${freq.toFixed(2).replace(/\.00$/, ".0")} Hz`;
    aVal.textContent = amp.toFixed(1);
    eqEl.textContent = `Partial Sum · ${waveform[0].toUpperCase()}${waveform.slice(1)} · N = ${harmonics}`;

    const pts = computeFourierSeries({ waveform, harmonics, freq, amp, samples: 380 });
    const W = 640;
    const H = 340;
    const pad = { l: 48, r: 22, t: 20, b: 32 };
    const yBound = Math.max(1.6, amp * 1.45);
    svg.innerHTML = "";
    const { sx, sy } = drawAxesGrid(svg, { W, H, pad, xMin: 0, xMax: 2, yMin: -yBound, yMax: yBound, xSteps: 4, ySteps: 4 });

    const toPath = (key, breakJump = false) => {
      let d = "";
      let prev = null;
      for (const p of pts) {
        const x = sx(p.t).toFixed(2);
        const y = sy(p[key]).toFixed(2);
        if (!prev || (breakJump && Math.abs(p[key] - prev[key]) > amp * 0.9)) {
          d += ` M${x} ${y}`;
        } else {
          d += ` L${x} ${y}`;
        }
        prev = p;
      }
      return d.trim();
    };

    if (showTarget.checked) {
      svg.appendChild(svgEl("path", {
        d: toPath("target", true),
        fill: "none",
        stroke: "var(--brass)",
        "stroke-width": 1.8,
        "stroke-dasharray": "5 5",
        "stroke-opacity": 0.85,
      }));
    }
    if (showFund.checked) {
      svg.appendChild(svgEl("path", {
        d: toPath("fundamental"),
        fill: "none",
        stroke: "var(--success)",
        "stroke-width": 1.5,
        "stroke-opacity": 0.78,
      }));
    }
    svg.appendChild(svgEl("path", {
      d: toPath("sum"),
      fill: "none",
      stroke: "var(--accent)",
      "stroke-width": 2.6,
      "stroke-linejoin": "round",
    }));

    let sqErr = 0;
    let peak = 0;
    for (const p of pts) {
      const diff = p.sum - p.target;
      sqErr += diff * diff;
      peak = Math.max(peak, Math.abs(p.sum));
    }
    const rmse = Math.sqrt(sqErr / pts.length);
    const overshoot = waveform === "square" || waveform === "pulse" ? `${Math.max(0, ((peak / amp - 1) * 100)).toFixed(1)}%` : "0.0%";

    telEl.innerHTML = [
      ["Harmonics", `N = ${harmonics}`],
      ["RMS Error", rmse.toFixed(3)],
      ["Peak Amp", peak.toFixed(2)],
      ["Gibbs Overshoot", overshoot],
    ].map(([k, v]) => `<div class="tel-cell"><span class="tel-k">${k}</span><span class="tel-v">${v}</span></div>`).join("");
  }

  wavesWrap?.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    waveform = chip.dataset.wave;
    wavesWrap.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c === chip));
    draw();
  });

  [nInput, fInput, aInput, showTarget, showFund].forEach((el) => el.addEventListener("input", draw));
  draw();
}

function initComponentRegistryTab() {
  const filtersEl = document.getElementById("reg-filters");
  const gridEl = document.getElementById("reg-grid");
  const donutSvg = document.getElementById("reg-donut-svg");
  const legendEl = document.getElementById("reg-donut-legend");
  if (!filtersEl || !gridEl) return;

  const groups = ["All", "Core", "Charts", "Diagrams", "Interactive", "Adaptive"];
  let activeGroup = "All";

  function render() {
    filtersEl.innerHTML = groups.map((g) => `
      <button type="button" class="chip ${g === activeGroup ? "active" : ""}" data-group="${g}">${g}</button>
    `).join("");

    const items = activeGroup === "All"
      ? COMPONENT_REGISTRY_LIST
      : COMPONENT_REGISTRY_LIST.filter((c) => c.group === activeGroup);
    gridEl.innerHTML = items.map((c) => `
      <div class="reg-card">
        <div class="reg-type">${escapeHtml(c.type)}</div>
        <div class="reg-renderer">${escapeHtml(c.renderer)}</div>
        <div class="reg-caps">
          ${c.capabilities.map((cap) => `<span class="reg-cap">${escapeHtml(cap)}</span>`).join("")}
        </div>
      </div>
    `).join("");
  }

  filtersEl.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    activeGroup = chip.dataset.group;
    render();
  });

  // Zero-blue SVG Donut chart of verified codebase SLOC distribution
  if (donutSvg && legendEl) {
    const topSlices = REPO_MODULES.slice(0, 6);
    const total = topSlices.reduce((s, m) => s + m.lines, 0);
    const cx = 130;
    const cy = 110;
    let offset = 0;

    donutSvg.innerHTML = "";
    const centerVal = svgEl("text", { x: cx, y: cy - 3, "text-anchor": "middle", fill: "var(--text-primary)", "font-family": "var(--font-mono)", "font-size": 19, "font-weight": 700 });
    centerVal.textContent = `${(total / 1000).toFixed(1)}k`;
    const centerSub = svgEl("text", { x: cx, y: cy + 16, "text-anchor": "middle", fill: "var(--text-muted)", "font-family": "var(--font-mono)", "font-size": 10 });
    centerSub.textContent = "LINES (TOP 6)";

    topSlices.forEach((m) => {
      const frac = m.lines / total;
      const startAngle = (-Math.PI / 2) + offset * Math.PI * 2 + 0.018;
      const endAngle = (-Math.PI / 2) + (offset + frac) * Math.PI * 2 - 0.018;
      const rOuter = 84;
      const rInner = 56;
      const largeArc = endAngle - startAngle > Math.PI ? 1 : 0;

      const x1o = cx + Math.cos(startAngle) * rOuter;
      const y1o = cy + Math.sin(startAngle) * rOuter;
      const x2o = cx + Math.cos(endAngle) * rOuter;
      const y2o = cy + Math.sin(endAngle) * rOuter;
      const x2i = cx + Math.cos(endAngle) * rInner;
      const y2i = cy + Math.sin(endAngle) * rInner;
      const x1i = cx + Math.cos(startAngle) * rInner;
      const y1i = cy + Math.sin(startAngle) * rInner;

      const d = [
        `M ${x1o.toFixed(2)} ${y1o.toFixed(2)}`,
        `A ${rOuter} ${rOuter} 0 ${largeArc} 1 ${x2o.toFixed(2)} ${y2o.toFixed(2)}`,
        `L ${x2i.toFixed(2)} ${y2i.toFixed(2)}`,
        `A ${rInner} ${rInner} 0 ${largeArc} 0 ${x1i.toFixed(2)} ${y1i.toFixed(2)}`,
        "Z",
      ].join(" ");

      const seg = svgEl("path", {
        d,
        fill: m.color,
        class: "donut-slice",
      });
      seg.addEventListener("pointerenter", () => {
        centerVal.textContent = m.lines.toLocaleString();
        centerSub.textContent = m.label.toUpperCase();
      });
      seg.addEventListener("pointerleave", () => {
        centerVal.textContent = `${(total / 1000).toFixed(1)}k`;
        centerSub.textContent = "LINES (TOP 6)";
      });
      donutSvg.appendChild(seg);
      offset += frac;
    });

    donutSvg.appendChild(centerVal);
    donutSvg.appendChild(centerSub);

    legendEl.innerHTML = topSlices.map((m) => `
      <div class="donut-leg-item">
        <span class="donut-swatch" style="background:${m.color}"></span>
        <span class="mono">${escapeHtml(m.label)}</span>
      </div>
    `).join("");
  }

  render();
}

/* ── 5. Interactive Tech Stack Matrix ─────────────────────────────────────── */
export function initTechStackMatrix() {
  const filtersEl = document.getElementById("stack-filters");
  const searchEl = document.getElementById("stack-search");
  const gridEl = document.getElementById("stack-grid");
  const detailEl = document.getElementById("stack-detail");
  if (!filtersEl || !gridEl || !detailEl) return;

  const categories = ["All", "AI & Runtime", "Desktop & Web", "Documents", "Automation", "Data & Memory", "Voice & Research"];
  let activeCat = "All";
  let query = "";
  let selectedId = TECH_STACK[0].id;

  filtersEl.insertAdjacentHTML(
    "beforeend",
    categories.map((c, i) => `
      <button type="button" class="seg-btn ${i === 0 ? "active" : ""}" role="tab" aria-selected="${i === 0}" data-cat="${escapeHtml(c)}">
        ${escapeHtml(c)}
      </button>
    `).join("")
  );

  function renderDetail() {
    const item = TECH_STACK.find((t) => t.id === selectedId) || TECH_STACK[0];
    detailEl.innerHTML = `
      <div class="insp-fade">
        <span class="eyebrow">${escapeHtml(item.category)}</span>
        <h3>${escapeHtml(item.name)}</h3>
        <span class="stack-detail-ver">${escapeHtml(item.version)}</span>
        <p class="insp-summary" style="margin-bottom:14px">${escapeHtml(item.role)}</p>

        <div class="insp-block">
          <p class="insp-label">Where It Lives</p>
          <code>${escapeHtml(item.usedIn)}</code>
        </div>
        <div class="insp-block">
          <p class="insp-label">How It Is Used</p>
          <p style="margin:0;font-size:13.5px;color:var(--text-secondary)">${escapeHtml(item.how)}</p>
        </div>
        <div class="insp-block">
          <p class="insp-label">Why Chosen</p>
          <p class="insp-why">${escapeHtml(item.why)}</p>
        </div>
        <div class="insp-block">
          <p class="insp-label">Avoided / Replaced Alternative</p>
          <p style="margin:0;font-size:13px;color:var(--text-muted)">${escapeHtml(item.alt)}</p>
        </div>
      </div>
    `;
  }

  function renderGrid() {
    const q = query.trim().toLowerCase();
    const filtered = TECH_STACK.filter((t) => {
      const catOk = activeCat === "All" || t.category === activeCat;
      if (!catOk) return false;
      if (!q) return true;
      return `${t.name} ${t.version} ${t.role} ${t.usedIn} ${t.category} ${t.how}`.toLowerCase().includes(q);
    });

    if (filtered.length === 0) {
      gridEl.innerHTML = `
        <div class="stack-empty">
          <p style="margin:0 0 12px">No technologies matched <code>${escapeHtml(query)}</code>.</p>
          <button type="button" class="btn-secondary btn-sm" id="stack-clear-btn">Reset Filters</button>
        </div>
      `;
      document.getElementById("stack-clear-btn")?.addEventListener("click", () => {
        activeCat = "All";
        query = "";
        searchEl.value = "";
        filtersEl.querySelectorAll(".seg-btn").forEach((b, i) => {
          b.classList.toggle("active", i === 0);
          b.setAttribute("aria-selected", String(i === 0));
        });
        syncSegThumb(filtersEl);
        renderGrid();
      });
      return;
    }

    if (!filtered.some((t) => t.id === selectedId)) {
      selectedId = filtered[0].id;
      renderDetail();
    }

    gridEl.innerHTML = filtered.map((t) => `
      <button type="button" class="stack-card ${t.id === selectedId ? "active" : ""}" data-id="${escapeHtml(t.id)}" role="listitem">
        <span class="stack-card-top">
          <span class="stack-name">${escapeHtml(t.name)}</span>
          <span class="stack-ver">${escapeHtml(t.version)}</span>
        </span>
        <span class="stack-role">${escapeHtml(t.role)}</span>
        <span class="stack-cat">${escapeHtml(t.category)}</span>
      </button>
    `).join("");
  }

  filtersEl.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    activeCat = btn.dataset.cat;
    filtersEl.querySelectorAll(".seg-btn").forEach((b) => {
      const act = b === btn;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    syncSegThumb(filtersEl);
    renderGrid();
  });

  searchEl?.addEventListener("input", () => {
    query = searchEl.value;
    renderGrid();
  });

  gridEl.addEventListener("click", (e) => {
    const card = e.target.closest(".stack-card");
    if (!card) return;
    selectedId = card.dataset.id;
    gridEl.querySelectorAll(".stack-card").forEach((c) => c.classList.toggle("active", c === card));
    renderDetail();
  });

  requestAnimationFrame(() => syncSegThumb(filtersEl));
  renderGrid();
  renderDetail();
}

/* ── 6. Real Benchmarks & Adaptive Profile Tuner ──────────────────────────── */
export function initBenchmarksAndProfiles() {
  const barsEl = document.getElementById("bench-bars");
  const tbodyEl = document.getElementById("bench-tbody");
  if (barsEl && tbodyEl) {
    const [m4, m9] = BENCHMARK_DATA.models;
    const metrics = [
      { label: "Decode Throughput (tok/s · higher better)", unit: " tok/s", max: 42, a: m4.tokensPerSec, b: m9.tokensPerSec },
      { label: "Coding Decode Speed (tok/s)", unit: " tok/s", max: 42, a: m4.codingTokensPerSec, b: m9.codingTokensPerSec },
      { label: "GPU Offload Residency (% · RTX 3050 6 GB)", unit: "%", max: 100, a: m4.gpuOffloadPct, b: m9.gpuOffloadPct },
      { label: "Model Footprint (MB · lower leaves more VRAM)", unit: " MB", max: 6144, a: m4.modelSizeMb, b: m9.modelSizeMb },
    ];

    barsEl.innerHTML = metrics.map((m) => `
      <div class="bench-metric">
        <div class="bench-metric-label"><span>${escapeHtml(m.label)}</span></div>
        <div class="bench-row">
          <span class="bench-model-name">qwen3.5:4b</span>
          <div class="bar-track"><div class="bar-fill" style="width:${((m.a / m.max) * 100).toFixed(1)}%;background:var(--accent)"></div></div>
          <span class="bench-val">${m.a.toFixed(m.unit === " MB" ? 0 : 1)}${escapeHtml(m.unit)}</span>
        </div>
        <div class="bench-row">
          <span class="bench-model-name">qwen3.5:9b</span>
          <div class="bar-track"><div class="bar-fill" style="width:${((m.b / m.max) * 100).toFixed(1)}%;background:var(--brass)"></div></div>
          <span class="bench-val">${m.b.toFixed(m.unit === " MB" ? 0 : 1)}${escapeHtml(m.unit)}</span>
        </div>
      </div>
    `).join("");

    tbodyEl.innerHTML = `
      <tr><td>Tool Selection</td><td class="ok">PASS (${escapeHtml(m4.toolSelection)})</td><td class="ok">PASS (${escapeHtml(m9.toolSelection)})</td></tr>
      <tr><td>Multi-Step Planning</td><td class="ok">PASS (${escapeHtml(m4.multistep)})</td><td class="ok">PASS (${escapeHtml(m9.multistep)})</td></tr>
      <tr><td>Error Recovery</td><td class="ok">PASS (e7 click)</td><td class="ok">PASS (e7 click)</td></tr>
      <tr><td>Coding Check</td><td class="ok">PASS</td><td class="ok">PASS</td></tr>
      <tr><td>Screenshot Vision</td><td class="ok">PASS</td><td class="fail">FAIL (text-only)</td></tr>
      <tr><td>VRAM Free After Load</td><td class="mono">${m4.vramFreeAfterMb.toLocaleString()} MB</td><td class="mono">${m9.vramFreeAfterMb.toLocaleString()} MB</td></tr>
      <tr><td>RAM Delta</td><td class="mono">+${m4.ramDeltaGb.toFixed(2)} GB</td><td class="mono">+${m9.ramDeltaGb.toFixed(2)} GB</td></tr>
    `;
  }

  // Profile Tuner
  const tabsEl = document.getElementById("profile-tabs");
  const descEl = document.getElementById("profile-desc");
  const gaugesEl = document.getElementById("profile-gauges");
  if (!tabsEl || !gaugesEl) return;

  function renderProfile(key) {
    const p = PERFORMANCE_PROFILES[key];
    if (!p) return;
    descEl.textContent = p.description;
    const gauges = [
      { label: "Active Model", val: p.model, pct: p.model.includes("4b") ? 80 : 48 },
      { label: "Context Window", val: `${p.numCtx.toLocaleString()} tok`, pct: (p.numCtx / 8192) * 100 },
      { label: "Max Output", val: `${p.maxTokens.toLocaleString()} tok`, pct: (p.maxTokens / 4096) * 100 },
      { label: "Idle Unload", val: p.keepAlive, pct: (p.idleUnloadSec / 600) * 100 },
      { label: "Min Free RAM", val: `${p.minFreeRamGb.toFixed(1)} GB`, pct: (p.minFreeRamGb / 4.0) * 100 },
      { label: "Min Free VRAM", val: `${p.minFreeVramMb} MB`, pct: (p.minFreeVramMb / 1200) * 100 },
    ];
    gaugesEl.innerHTML = gauges.map((g) => `
      <div class="gauge-box">
        <div class="gauge-label">${escapeHtml(g.label)}</div>
        <div class="gauge-val">${escapeHtml(g.val)}</div>
        <div class="gauge-track"><div class="gauge-fill" style="width:${Math.min(100, Math.max(12, g.pct)).toFixed(0)}%"></div></div>
      </div>
    `).join("");
  }

  tabsEl.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    tabsEl.querySelectorAll(".seg-btn").forEach((b) => {
      const act = b === btn;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    syncSegThumb(tabsEl);
    renderProfile(btn.dataset.profile);
  });

  requestAnimationFrame(() => syncSegThumb(tabsEl));
  renderProfile("balanced");
}

/* ── 7. Security & Sandbox Policy Evaluator ───────────────────────────────── */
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
    return { level: "AUTO", tone: "warning", title: "Enter a path, command, or URI", rule: "Input was empty — type a probe or click any preset chip above.", tags: ["awaiting input"] };
  }
  const low = input.toLowerCase();
  const winNorm = low.replace(/\//g, "\\");

  if (/^(javascript|data|vbscript|file):/i.test(input)) {
    return { level: "BLOCK", tone: "danger", title: "Blocked Unsafe URI Scheme", rule: "Download/navigation scheme allowlist rejects executable or non-HTTP(S) schemes before browser_control runs.", tags: ["URL Scheme Guard", "0 side effects"] };
  }
  if (low.includes("../") || low.includes("..\\")) {
    return { level: "BLOCK", tone: "danger", title: "Blocked Path Traversal Attempt", rule: "Sandbox path normalization rejects directory escape sequences ('..' segments) and Zip-Slip traversal paths.", tags: ["Sandbox Root Escape", "Zip-Slip Guard"] };
  }
  const matchedCmd = BLOCKED_CMD_PATTERNS.find((p) => low.includes(p));
  if (matchedCmd) {
    return { level: "BLOCK", tone: "danger", title: "Blocked Destructive Command", rule: `Matched config.py BLOCKED_COMMANDS entry '${matchedCmd}'. Execution halted prior to shell or LLM invocation.`, tags: [`BLOCKED_COMMANDS['${matchedCmd}']`, "audit_log recorded"] };
  }
  const matchedPath = BLOCKED_PATH_TOKENS.find((p) => winNorm.includes(p));
  if (matchedPath) {
    return { level: "BLOCK", tone: "danger", title: "Blocked Protected OS / Credential Path", rule: `Matched config.py BLOCKED_PATHS / BLOCKED_PATH_PATTERNS entry '${matchedPath}'. Personal credentials and ARIA internals cannot be touched.`, tags: [`Pattern: ${matchedPath}`, "Fail-Closed"] };
  }
  if (low.includes("run_script") || low.includes(".py") || low.includes(".ps1") || low.includes(".bat") || low.includes(".exe")) {
    return { level: "ASK", tone: "warning", title: "Paused for Human-in-the-Loop Approval", rule: "Executable scripts trigger PermissionLevel.ASK — emitting SSE permission_request and pausing on threading.Event until approved in UI.", tags: ["PermissionLevel.ASK", "60s script timeout", "AST pre-scan"] };
  }
  if (/^(workspace|documents|downloads|desktop|artifacts|temp)[\\/]/i.test(input)) {
    return { level: "AUTO", tone: "success", title: "Allowed Inside Sandboxed User Root", rule: "Path resolves strictly within config.py ALLOWED_USER_ROOTS. Overwrites automatically capture a rollback snapshot (25 MB cap).", tags: ["PermissionLevel.AUTO", "Rollback Ready"] };
  }
  return { level: "ASK", tone: "warning", title: "Unknown Scope — Confirm Before Proceeding", rule: "Not matched as a destructive block, nor clearly inside ALLOWED_USER_ROOTS. ARIA escalates ambiguous targets to explicit user confirmation.", tags: ["Conservative Default", "HITL Confirmation"] };
}

export function initSecuritySandbox() {
  const inputEl = document.getElementById("sec-input");
  const evalBtn = document.getElementById("sec-eval-btn");
  const presetsEl = document.getElementById("sec-presets");
  const badgeEl = document.getElementById("sec-verdict-badge");
  const resultEl = document.getElementById("sec-result");
  if (!inputEl || !resultEl) return;

  presetsEl.innerHTML = SECURITY_PRESETS.map((p) => `
    <button type="button" class="chip" data-probe="${escapeHtml(p.input)}">${escapeHtml(p.label)}</button>
  `).join("");

  function runEval() {
    const v = evaluatePolicy(inputEl.value);
    badgeEl.textContent = `PermissionLevel.${v.level}`;
    badgeEl.className = `outcome-badge mono tone-${v.tone}`;
    resultEl.className = `sec-result tone-${v.tone}`;
    resultEl.innerHTML = `
      <h4 class="sec-verdict-title">${escapeHtml(v.title)}</h4>
      <p class="sec-rule-detail">${escapeHtml(v.rule)}</p>
      <div class="sec-meta-list">
        ${v.tags.map((t) => `<code>${escapeHtml(t)}</code>`).join("")}
      </div>
    `;
  }

  presetsEl.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    inputEl.value = chip.dataset.probe;
    runEval();
  });
  evalBtn?.addEventListener("click", runEval);
  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter") runEval();
  });

  runEval();
}

/* ── 8. Architecture Decision Deck (Accordion) ────────────────────────────── */
export function initAdrDeck() {
  const listEl = document.getElementById("adr-list");
  if (!listEl) return;

  listEl.innerHTML = ADR_DECISIONS.map((d, i) => `
    <article class="adr-item" data-open="${i === 0}" data-id="${escapeHtml(d.id)}">
      <button type="button" class="adr-trigger" aria-expanded="${i === 0}">
        <span class="adr-tag">${escapeHtml(d.tag)}</span>
        <span class="adr-q">${escapeHtml(d.title)}</span>
        <span class="adr-chevron" aria-hidden="true">+</span>
      </button>
      <div class="adr-body-wrap">
        <div class="adr-body">
          <div class="adr-inner">
            <div class="adr-box adr-box-chosen">
              <h4>Chosen Architecture</h4>
              <p>${escapeHtml(d.chosen)}</p>
            </div>
            <div class="adr-box adr-box-rejected">
              <h4>Rejected Alternative</h4>
              <p>${escapeHtml(d.rejected)}</p>
            </div>
            <div class="adr-prose">
              <p><strong>Why:</strong> ${escapeHtml(d.rationale)}</p>
              <p><strong>Honest Trade-Off:</strong> ${escapeHtml(d.tradeoff)}</p>
            </div>
          </div>
        </div>
      </div>
    </article>
  `).join("");

  listEl.addEventListener("click", (e) => {
    const trigger = e.target.closest(".adr-trigger");
    if (!trigger) return;
    const item = trigger.closest(".adr-item");
    const open = item.dataset.open === "true";
    item.dataset.open = String(!open);
    trigger.setAttribute("aria-expanded", String(!open));
  });
}

/* ── 9. Codebase Anatomy & Evolution Timeline ─────────────────────────────── */
export function initAnatomyAndTimeline() {
  const barEl = document.getElementById("sloc-bar");
  const gridEl = document.getElementById("sloc-grid");
  const tlEl = document.getElementById("evo-timeline");
  if (barEl && gridEl) {
    const total = REPO_MODULES.reduce((s, m) => s + m.lines, 0);
    barEl.innerHTML = REPO_MODULES.map((m) => `
      <div class="sloc-seg" data-mod="${escapeHtml(m.id)}" title="${escapeHtml(m.label)}: ${m.lines.toLocaleString()} lines" style="width:${((m.lines / total) * 100).toFixed(2)}%;background:${m.color}"></div>
    `).join("");

    gridEl.innerHTML = REPO_MODULES.map((m) => `
      <div class="sloc-card" data-mod="${escapeHtml(m.id)}">
        <div class="sloc-head">
          <span class="sloc-dir"><i class="sloc-swatch" style="background:${m.color}"></i>${escapeHtml(m.label)}</span>
          <span class="sloc-count">${m.lines.toLocaleString()}</span>
        </div>
        <p class="sloc-role">${escapeHtml(m.role)}</p>
        <div class="sloc-meta">${m.files} files · ${((m.lines / total) * 100).toFixed(1)}% of repo</div>
      </div>
    `).join("");

    const highlight = (id) => {
      gridEl.querySelectorAll(".sloc-card").forEach((c) => c.classList.toggle("highlighted", c.dataset.mod === id));
    };
    barEl.addEventListener("pointermove", (e) => {
      const seg = e.target.closest(".sloc-seg");
      if (seg) highlight(seg.dataset.mod);
    });
    barEl.addEventListener("pointerleave", () => highlight(null));
  }

  if (tlEl) {
    tlEl.innerHTML = EVOLUTION_TIMELINE.map((e) => `
      <li class="evo-item">
        <span class="evo-ver">${escapeHtml(e.version)}</span>
        <h4>${escapeHtml(e.title)}</h4>
        <p>${escapeHtml(e.detail)}</p>
      </li>
    `).join("");
  }
}

/* ── 10. Command Palette (Ctrl+K) ─────────────────────────────────────────── */
export function initCommandPalette({ toggleTheme, toggleMotion }) {
  const backdrop = document.getElementById("palette-backdrop");
  const openBtn = document.getElementById("btn-palette");
  const input = document.getElementById("palette-input");
  const resultsEl = document.getElementById("palette-results");
  if (!backdrop || !input || !resultsEl) return;

  const actions = [
    { title: "01 · System Architecture Blueprint", group: "Section", run: () => location.hash = "#architecture" },
    { title: "02 · Live Request Pipeline Simulator", group: "Section", run: () => location.hash = "#pipeline" },
    { title: "03 · ARIA Canvas Lab (Math & Fourier)", group: "Section", run: () => location.hash = "#playground" },
    { title: "04 · Verified Tech Stack Matrix", group: "Section", run: () => location.hash = "#stack" },
    { title: "05 · Real Hardware Benchmarks & Profiles", group: "Section", run: () => location.hash = "#benchmarks" },
    { title: "06 · Security Sandbox Evaluator", group: "Section", run: () => location.hash = "#security" },
    { title: "07 · Engineering Decisions (Why)", group: "Section", run: () => location.hash = "#decisions" },
    { title: "08 · Codebase Anatomy & Evolution", group: "Section", run: () => location.hash = "#anatomy" },
    { title: "Toggle Theme (Obsidian / Ivory)", group: "Action", run: toggleTheme },
    { title: "Toggle Motion Intensity (Full / Calm)", group: "Action", run: toggleMotion },
    ...TECH_STACK.slice(0, 12).map((t) => ({
      title: `${t.name} (${t.version})`,
      group: "Stack",
      run: () => {
        location.hash = "#stack";
        const search = document.getElementById("stack-search");
        if (search) {
          search.value = t.name.split(" ")[0];
          search.dispatchEvent(new Event("input"));
        }
      },
    })),
  ];

  let selectedIdx = 0;
  let visible = actions;

  function renderResults() {
    const q = input.value.trim().toLowerCase();
    visible = q ? actions.filter((a) => `${a.title} ${a.group}`.toLowerCase().includes(q)) : actions;
    selectedIdx = Math.min(selectedIdx, Math.max(0, visible.length - 1));
    resultsEl.innerHTML = visible.length
      ? visible.map((a, i) => `
          <button type="button" class="pal-item ${i === selectedIdx ? "selected" : ""}" role="option" aria-selected="${i === selectedIdx}" data-i="${i}">
            <span class="pal-title">${escapeHtml(a.title)}</span>
            <span class="pal-group">${escapeHtml(a.group)}</span>
          </button>
        `).join("")
      : `<div style="padding:18px;text-align:center;color:var(--text-muted);font-size:13px">No matching commands</div>`;
  }

  function open() {
    backdrop.hidden = false;
    input.value = "";
    selectedIdx = 0;
    renderResults();
    setTimeout(() => input.focus(), 10);
  }

  function close() {
    backdrop.hidden = true;
  }

  openBtn?.addEventListener("click", open);
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop) close();
  });
  resultsEl.addEventListener("click", (e) => {
    const item = e.target.closest(".pal-item");
    if (!item) return;
    const act = visible[Number(item.dataset.i)];
    close();
    act?.run();
  });
  input.addEventListener("input", () => {
    selectedIdx = 0;
    renderResults();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      selectedIdx = (selectedIdx + 1) % Math.max(visible.length, 1);
      renderResults();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      selectedIdx = (selectedIdx - 1 + Math.max(visible.length, 1)) % Math.max(visible.length, 1);
      renderResults();
    } else if (e.key === "Enter" && visible[selectedIdx]) {
      e.preventDefault();
      const act = visible[selectedIdx];
      close();
      act.run();
    }
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      backdrop.hidden ? open() : close();
    } else if (e.key === "Escape" && !backdrop.hidden) {
      close();
    }
  });
}

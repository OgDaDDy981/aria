/* ==========================================================================
   ARIA v7.1.0 Spatial Exhibition — Non-Linear Router, Transitions & Bootstrap
   ========================================================================== */

import {
  initArchitectureStudio,
  initCanvasLab,
  initCommandPalette,
  initOverviewMinis,
  initRationaleStudio,
  initResonanceCore,
  initTechStackStudio,
  initTelemetryStudio,
  syncSegThumb,
} from "./demos.js";

const THEME_KEY = "aria-showcase-theme";
const MOTION_KEY = "aria-showcase-motion";

const VIEWS = [
  { id: "overview", label: "00 / OVERVIEW" },
  { id: "why", label: "01 / WHY BUILT" },
  { id: "architecture", label: "02 / ARCHITECTURE" },
  { id: "canvas", label: "03 / CANVAS LAB" },
  { id: "stack", label: "04 / TECH STACK" },
  { id: "telemetry", label: "05 / BENCH & SAFETY" },
  { id: "codebase", label: "06 / CODE & GIT" },
];

function applyTheme(theme) {
  const safe = theme === "ivory" ? "ivory" : "obsidian";
  document.documentElement.dataset.theme = safe;
  document.getElementById("btn-theme")?.setAttribute("aria-pressed", String(safe === "ivory"));
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", safe === "ivory" ? "#F5F1E9" : "#0C0B09");
  try { localStorage.setItem(THEME_KEY, safe); } catch { /* ignore */ }
}

function applyMotion(mode) {
  const safe = mode === "reduced" ? "reduced" : "full";
  document.documentElement.dataset.motion = safe;
  document.getElementById("btn-motion")?.setAttribute("aria-pressed", String(safe === "reduced"));
  try { localStorage.setItem(MOTION_KEY, safe); } catch { /* ignore */ }
}

function toggleTheme() {
  applyTheme(document.documentElement.dataset.theme === "ivory" ? "obsidian" : "ivory");
}
function toggleMotion() {
  applyMotion(document.documentElement.dataset.motion === "reduced" ? "full" : "reduced");
}

function showToast(message) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = message;
  el.hidden = false;
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => { el.hidden = true; }, 1900);
}

/* Pointer-tracking warm copper spotlight sheen on cards + magnetic CTA pull */
function initSpotlightCards() {
  document.addEventListener("pointermove", (e) => {
    if (document.documentElement.dataset.motion === "reduced") return;
    const card = e.target.closest?.(".spot-card");
    if (!card) return;
    const r = card.getBoundingClientRect();
    card.style.setProperty("--mx", `${(e.clientX - r.left).toFixed(1)}px`);
    card.style.setProperty("--my", `${(e.clientY - r.top).toFixed(1)}px`);
  }, { passive: true });

  document.querySelectorAll(".magnetic").forEach((btn) => {
    btn.addEventListener("pointermove", (e) => {
      if (document.documentElement.dataset.motion === "reduced") return;
      const r = btn.getBoundingClientRect();
      const dx = (e.clientX - (r.left + r.width / 2)) * 0.18;
      const dy = (e.clientY - (r.top + r.height / 2)) * 0.22;
      btn.style.transform = `translate3d(${dx.toFixed(1)}px, ${dy.toFixed(1)}px, 0)`;
    });
    btn.addEventListener("pointerleave", () => {
      btn.style.transform = "";
    });
  });
}

/* Copy-to-clipboard buttons */
function initCopyButtons() {
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest(".copy-btn");
    if (!btn) return;
    const text = btn.dataset.copy || "";
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    const prev = btn.textContent;
    btn.textContent = "Copied ✓";
    const summary = btn.dataset.copyLabel || (text.length > 54 ? `${text.slice(0, 51)}…` : text);
    showToast(`Copied: ${summary}`);
    setTimeout(() => { btn.textContent = prev; }, 1400);
  });
}

function animateCountups() {
  document.querySelectorAll("[data-countup]").forEach((el) => {
    const target = Number(el.dataset.countup);
    if (!Number.isFinite(target) || document.documentElement.dataset.motion === "reduced") return;
    const start = performance.now();
    const tick = (now) => {
      const t = Math.min(1, (now - start) / 950);
      el.textContent = Math.round(target * (1 - (1 - t) ** 3)).toLocaleString();
      if (t < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
}

function boot() {
  let savedTheme = "obsidian";
  let savedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "reduced" : "full";
  try {
    savedTheme = localStorage.getItem(THEME_KEY) || savedTheme;
    savedMotion = localStorage.getItem(MOTION_KEY) || savedMotion;
  } catch { /* ignore */ }
  applyTheme(savedTheme);
  applyMotion(savedMotion);

  let currentView = "overview";
  const apis = {};

  function syncAllThumbs() {
    document.querySelectorAll(".segmented").forEach(syncSegThumb);
  }

  function applyViewDOM(viewId, opts = {}) {
    currentView = viewId;
    document.querySelectorAll(".view").forEach((sec) => {
      const act = sec.dataset.view === viewId;
      sec.hidden = !act;
      sec.classList.toggle("active", act);
    });
    document.querySelectorAll("#top-view-nav .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.nav === viewId);
    });
    document.querySelectorAll(".mobile-nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.nav === viewId);
    });
    const idx = VIEWS.findIndex((v) => v.id === viewId);
    const meta = VIEWS[idx];
    const prevMeta = VIEWS[(idx - 1 + VIEWS.length) % VIEWS.length];
    const nextMeta = VIEWS[(idx + 1) % VIEWS.length];
    const label = document.getElementById("dock-current-label");
    if (label && meta) label.textContent = meta.label;
    const prevBtn = document.getElementById("dock-prev");
    const nextBtn = document.getElementById("dock-next");
    if (prevBtn && prevMeta) prevBtn.textContent = `← ${prevMeta.label.split(" / ")[1]}`;
    if (nextBtn && nextMeta) nextBtn.textContent = `${nextMeta.label.split(" / ")[1]} →`;
    const dotsEl = document.getElementById("dock-dots");
    if (dotsEl) {
      dotsEl.innerHTML = VIEWS.map((v, i) => `<button type="button" class="dock-dot ${i === idx ? "active" : ""}" data-nav="${v.id}" aria-label="Go to ${v.label}"></button>`).join("");
    }

    if (opts.archMode && apis.arch) apis.arch.setMode(opts.archMode);
    if (opts.nodeId && apis.arch) apis.arch.selectNode(opts.nodeId);
    if (opts.scenario && apis.arch) apis.arch.selectScenario(opts.scenario);
    if ((opts.lab || opts.subtab) && apis.canvas) apis.canvas.setLabTab(opts.lab || opts.subtab);
    if (opts.stackCat && apis.stack) apis.stack.setCategory(opts.stackCat);
    if (opts.telTab && apis.telemetry) apis.telemetry.setTelTab(opts.telTab);
    if (viewId === "telemetry" && apis.telemetry?.animateGauges) setTimeout(() => apis.telemetry.animateGauges(), 60);
    if (opts.adrId && apis.rationale) setTimeout(() => apis.rationale.focusAdr(opts.adrId), 60);

    window.scrollTo({ top: 0, behavior: "instant" });
    requestAnimationFrame(syncAllThumbs);
    setTimeout(syncAllThumbs, 80);
    if (history.replaceState) history.replaceState(null, "", `#${viewId}`);
  }

  function navigateTo(viewId, opts = {}) {
    if (!VIEWS.some((v) => v.id === viewId)) viewId = "overview";
    const reduced = document.documentElement.dataset.motion === "reduced";
    if (!reduced && document.startViewTransition && viewId !== currentView) {
      document.startViewTransition(() => applyViewDOM(viewId, opts));
    } else {
      applyViewDOM(viewId, opts);
    }
  }

  // Initialize interactive studios
  initResonanceCore();
  initOverviewMinis({ navigateTo });
  apis.arch = initArchitectureStudio({ navigateTo });
  apis.canvas = initCanvasLab();
  apis.stack = initTechStackStudio({ navigateTo });
  apis.telemetry = initTelemetryStudio();
  apis.rationale = initRationaleStudio();
  initCommandPalette({ navigateTo, toggleTheme, toggleMotion });
  initSpotlightCards();
  initCopyButtons();

  // Global navigation clicks (works on topbar, portal cards, links, drawer!)
  document.addEventListener("click", (e) => {
    const navEl = e.target.closest("[data-nav]");
    if (!navEl) return;
    const viewId = navEl.dataset.nav;
    if (!viewId) return;
    e.preventDefault();
    closeDrawer();
    navigateTo(viewId, {
      archMode: navEl.dataset.archMode,
      subtab: navEl.dataset.subtab,
      telTab: navEl.dataset.telTab,
      adrId: navEl.dataset.adr,
    });
  });

  // Dock prev / next view traversal
  document.getElementById("dock-prev")?.addEventListener("click", () => {
    const idx = VIEWS.findIndex((v) => v.id === currentView);
    navigateTo(VIEWS[(idx - 1 + VIEWS.length) % VIEWS.length].id);
  });
  document.getElementById("dock-next")?.addEventListener("click", () => {
    const idx = VIEWS.findIndex((v) => v.id === currentView);
    navigateTo(VIEWS[(idx + 1) % VIEWS.length].id);
  });

  // Theme & motion
  document.getElementById("btn-theme")?.addEventListener("click", toggleTheme);
  document.getElementById("btn-motion")?.addEventListener("click", toggleMotion);

  // Mobile drawer
  const openBtn = document.getElementById("btn-mobile-menu");
  const closeBtn = document.getElementById("btn-mobile-close");
  const drawer = document.getElementById("mobile-drawer");
  const scrim = document.getElementById("mobile-scrim");
  const openDrawer = () => {
    drawer.hidden = false; scrim.hidden = false;
    openBtn?.setAttribute("aria-expanded", "true");
    document.body.style.overflow = "hidden";
  };
  const closeDrawer = () => {
    if (drawer) drawer.hidden = true;
    if (scrim) scrim.hidden = true;
    openBtn?.setAttribute("aria-expanded", "false");
    document.body.style.overflow = "";
  };
  openBtn?.addEventListener("click", openDrawer);
  closeBtn?.addEventListener("click", closeDrawer);
  scrim?.addEventListener("click", closeDrawer);

  // Keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    const tag = (document.activeElement?.tagName || "").toLowerCase();
    if (e.key === "Escape" && drawer && !drawer.hidden) { closeDrawer(); return; }
    if (tag === "input" || tag === "textarea" || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key.toLowerCase() === "t") toggleTheme();
    else if (e.key >= "1" && e.key <= "7") navigateTo(VIEWS[Number(e.key) - 1].id);
    else if (e.key === "[") {
      const idx = VIEWS.findIndex((v) => v.id === currentView);
      navigateTo(VIEWS[(idx - 1 + VIEWS.length) % VIEWS.length].id);
    } else if (e.key === "]") {
      const idx = VIEWS.findIndex((v) => v.id === currentView);
      navigateTo(VIEWS[(idx + 1) % VIEWS.length].id);
    }
  });

  // Honor initial hash if present
  const hash = location.hash.replace("#", "");
  if (VIEWS.some((v) => v.id === hash)) applyViewDOM(hash);
  else applyViewDOM("overview");

  animateCountups();
  window.addEventListener("resize", syncAllThumbs);
  if (document.fonts?.ready) document.fonts.ready.then(syncAllThumbs);
  setTimeout(syncAllThumbs, 160);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}

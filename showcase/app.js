/* ==========================================================================
   ARIA v7.1.0 Showcase — App Bootstrap, Choreography & Global Controls
   ========================================================================== */

import {
  initAdrDeck,
  initAnatomyAndTimeline,
  initArchitectureBlueprint,
  initBenchmarksAndProfiles,
  initCanvasLab,
  initCommandPalette,
  initPipelineSimulator,
  initResonanceCore,
  initSecuritySandbox,
  initTechStackMatrix,
  syncSegThumb,
} from "./demos.js";

const THEME_KEY = "aria-showcase-theme";
const MOTION_KEY = "aria-showcase-motion";

function applyTheme(theme) {
  const safe = theme === "ivory" ? "ivory" : "obsidian";
  document.documentElement.dataset.theme = safe;
  const btn = document.getElementById("btn-theme");
  btn?.setAttribute("aria-pressed", String(safe === "ivory"));
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", safe === "ivory" ? "#F6F2EA" : "#0D0C0A");
  try {
    localStorage.setItem(THEME_KEY, safe);
  } catch { /* ignore private browsing quota */ }
}

function applyMotion(mode) {
  const safe = mode === "reduced" ? "reduced" : "full";
  document.documentElement.dataset.motion = safe;
  const btn = document.getElementById("btn-motion");
  const label = document.getElementById("motion-label");
  btn?.setAttribute("aria-pressed", String(safe === "reduced"));
  if (label) label.textContent = safe === "reduced" ? "Calm" : "Motion";
  try {
    localStorage.setItem(MOTION_KEY, safe);
  } catch { /* ignore */ }
}

function toggleTheme() {
  applyTheme(document.documentElement.dataset.theme === "ivory" ? "obsidian" : "ivory");
}

function toggleMotion() {
  applyMotion(document.documentElement.dataset.motion === "reduced" ? "full" : "reduced");
}

/* Scroll Progress Hairline & Active Section Spy */
function initScrollChoreography() {
  const progress = document.getElementById("scroll-progress");
  const navLinks = Array.from(document.querySelectorAll(".nav-link"));
  const sections = navLinks
    .map((a) => document.getElementById(a.dataset.section))
    .filter(Boolean);

  let ticking = false;
  function update() {
    const doc = document.documentElement;
    const max = Math.max(1, doc.scrollHeight - window.innerHeight);
    const ratio = Math.min(1, Math.max(0, window.scrollY / max));
    if (progress) progress.style.transform = `scaleX(${ratio.toFixed(4)})`;

    let currentId = "";
    for (const sec of sections) {
      if (sec.getBoundingClientRect().top <= 160) currentId = sec.id;
    }
    navLinks.forEach((a) => a.classList.toggle("active", a.dataset.section === currentId));
    ticking = false;
  }

  window.addEventListener("scroll", () => {
    if (!ticking) {
      requestAnimationFrame(update);
      ticking = true;
    }
  }, { passive: true });
  update();
}

/* Viewport Stagger Reveals & Count-Up Metrics */
function initRevealsAndCountups() {
  const reveals = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window) {
    const io = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          entry.target.classList.add("in-view");
          io.unobserve(entry.target);
        }
      }
    }, { threshold: 0.1 });
    reveals.forEach((el) => io.observe(el));
  } else {
    reveals.forEach((el) => el.classList.add("in-view"));
  }

  const counters = document.querySelectorAll("[data-countup]");
  const animateCount = (el) => {
    const target = Number(el.dataset.countup);
    if (!Number.isFinite(target)) return;
    if (document.documentElement.dataset.motion === "reduced") {
      el.textContent = target.toLocaleString();
      return;
    }
    const start = performance.now();
    const dur = 1100;
    const tick = (now) => {
      const t = Math.min(1, (now - start) / dur);
      const eased = 1 - Math.pow(1 - t, 3);
      el.textContent = Math.round(target * eased).toLocaleString();
      if (t < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  };

  if ("IntersectionObserver" in window) {
    const cio = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          animateCount(entry.target);
          cio.unobserve(entry.target);
        }
      }
    }, { threshold: 0.4 });
    counters.forEach((c) => cio.observe(c));
  } else {
    counters.forEach(animateCount);
  }
}

/* Subtle Tactile Tilt Sheen on Highlighted Cards */
function initTiltCards() {
  document.querySelectorAll(".tilt-card").forEach((card) => {
    card.addEventListener("pointermove", (e) => {
      if (document.documentElement.dataset.motion === "reduced" || window.innerWidth < 900) return;
      const r = card.getBoundingClientRect();
      const px = (e.clientX - r.left) / r.width - 0.5;
      const py = (e.clientY - r.top) / r.height - 0.5;
      card.style.transform = `perspective(900px) rotateX(${(-py * 2.2).toFixed(2)}deg) rotateY(${(px * 2.2).toFixed(2)}deg)`;
    });
    card.addEventListener("pointerleave", () => {
      card.style.transform = "";
    });
  });
}

/* Mobile Navigation Drawer */
function initMobileDrawer() {
  const openBtn = document.getElementById("btn-mobile-menu");
  const closeBtn = document.getElementById("btn-mobile-close");
  const drawer = document.getElementById("mobile-drawer");
  const scrim = document.getElementById("mobile-scrim");
  if (!openBtn || !drawer || !scrim) return;

  const setOpen = (isOpen) => {
    drawer.hidden = !isOpen;
    scrim.hidden = !isOpen;
    openBtn.setAttribute("aria-expanded", String(isOpen));
    document.body.style.overflow = isOpen ? "hidden" : "";
  };

  openBtn.addEventListener("click", () => setOpen(true));
  closeBtn?.addEventListener("click", () => setOpen(false));
  scrim.addEventListener("click", () => setOpen(false));
  drawer.querySelectorAll("a").forEach((a) => a.addEventListener("click", () => setOpen(false)));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !drawer.hidden) setOpen(false);
  });
}

/* Global Keyboard Shortcuts */
function initShortcuts() {
  const sectionMap = {
    1: "architecture",
    2: "pipeline",
    3: "playground",
    4: "stack",
    5: "benchmarks",
    6: "security",
    7: "decisions",
    8: "anatomy",
  };
  document.addEventListener("keydown", (e) => {
    const tag = (document.activeElement?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key.toLowerCase() === "t") {
      toggleTheme();
    } else if (sectionMap[e.key]) {
      const target = document.getElementById(sectionMap[e.key]);
      target?.scrollIntoView({ behavior: document.documentElement.dataset.motion === "reduced" ? "auto" : "smooth" });
    }
  });
}

/* Bootstrap */
function boot() {
  let savedTheme = "obsidian";
  let savedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "reduced" : "full";
  try {
    savedTheme = localStorage.getItem(THEME_KEY) || savedTheme;
    savedMotion = localStorage.getItem(MOTION_KEY) || savedMotion;
  } catch { /* ignore */ }

  applyTheme(savedTheme);
  applyMotion(savedMotion);

  document.getElementById("btn-theme")?.addEventListener("click", toggleTheme);
  document.getElementById("btn-motion")?.addEventListener("click", toggleMotion);

  initResonanceCore();
  initArchitectureBlueprint();
  initPipelineSimulator();
  initCanvasLab();
  initTechStackMatrix();
  initBenchmarksAndProfiles();
  initSecuritySandbox();
  initAdrDeck();
  initAnatomyAndTimeline();
  initCommandPalette({ toggleTheme, toggleMotion });
  initScrollChoreography();
  initRevealsAndCountups();
  initTiltCards();
  initMobileDrawer();
  initShortcuts();

  // Keep sliding pill thumbs aligned after fonts load or viewport resizes
  window.addEventListener("resize", () => {
    document.querySelectorAll(".segmented").forEach(syncSegThumb);
  });
  if (document.fonts?.ready) {
    document.fonts.ready.then(() => {
      document.querySelectorAll(".segmented").forEach(syncSegThumb);
    });
  }
  setTimeout(() => document.querySelectorAll(".segmented").forEach(syncSegThumb), 180);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}

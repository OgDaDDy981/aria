/* ARIA Canvas — Trusted Deterministic Interactive Calculators, Function Explorer & Algo Demos (v7.1) */
"use strict";

(() => {
  const esc = (s) =>
    window.AriaMarkdown?.escapeHtml
      ? window.AriaMarkdown.escapeHtml(s)
      : String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const fmtM = (n) => Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const fmtN = (n) => {
    if (!Number.isFinite(n)) return "—";
    const v = Math.abs(n) < 1e-14 ? 0 : n;
    if (v === 0) return "0";
    const a = Math.abs(v);
    if (a >= 1e5 || a < 1e-3) return v.toExponential(2);
    if (a < 0.1) return String(Number(v.toPrecision(3)));
    return a >= 100 ? v.toFixed(2) : String(Number(v.toFixed(3)));
  };
  const mBox = (l, c, v = "—", ex = "") => `<div class="w-metric"><small>${l}</small><strong class="${c}"${ex}>${v}</strong></div>`;
  const qEl = (r, s) => r.querySelector(s);
  const fld = (l, c) => `<label class="widget-field"><span>${l}</span>${c}</label>`;
  const numIn = (c, v, mn = "", mx = "", st = "", ex = "") => `<input type="number" class="${c}" value="${v}"${mn !== "" ? ` min="${mn}"` : ""}${mx !== "" ? ` max="${mx}"` : ""}${st !== "" ? ` step="${st}"` : ""}${ex ? " " + ex : ""}/>`;
  const rngIn = (c, v, mn, mx, st, ex = "") => `<input type="range" class="${c}" value="${v}" min="${mn}" max="${mx}" step="${st}"${ex ? " " + ex : ""}/>`;
  const selOpts = (arr, cur) => arr.map((it) => { const [v, l] = Array.isArray(it) ? it : [it, it]; return `<option value="${esc(v)}"${v === cur ? " selected" : ""}>${esc(l)}</option>`; }).join("");
  const stepBtns = (p) =>
    `<div class="widget-btns">${["Prev", "Step", "Play", "Reset"]
      .map((t, i) => `<button type="button" class="tiny-btn${i === 1 ? " primary" : ""} ${p}-${["prev", "step", "play", "reset"][i]}">${t}</button>`)
      .join("")}</div>`;

  function bindNums(root, spec, state, draw, save) {
    spec.forEach(([sel, key, min, max, sync, evt = "input"]) => {
      const el = root.querySelector(sel);
      if (!el) return;
      el[`on${evt}`] = (e) => {
        let v = Number(e.target.value) || 0;
        if (min != null) v = Math.max(min, v);
        if (max != null) v = Math.min(max, v);
        state[key] = v;
        if (sync) root.querySelector(sync).value = v;
        draw();
        save(state);
      };
    });
  }

  function bindStepper(root, pfx, lenFn, getIdx, setIdx, draw, ms = 750) {
    let tmr = null;
    const playBtn = root.querySelector(`.${pfx}-play`);
    const stop = () => {
      if (tmr) { clearInterval(tmr); tmr = null; }
      if (playBtn) playBtn.textContent = "Play";
    };
    root.querySelector(`.${pfx}-prev`).onclick = () => { stop(); if (getIdx() > 0) { setIdx(getIdx() - 1); draw(); } };
    root.querySelector(`.${pfx}-step`).onclick = () => { stop(); if (getIdx() < lenFn() - 1) { setIdx(getIdx() + 1); draw(); } };
    root.querySelector(`.${pfx}-reset`).onclick = () => { stop(); setIdx(0); draw(); };
    if (playBtn) {
      playBtn.onclick = () => {
        if (tmr) return stop();
        if (getIdx() >= lenFn() - 1) { setIdx(0); draw(); }
        playBtn.textContent = "Pause";
        tmr = setInterval(() => {
          if (!root.isConnected) return stop();
          if (getIdx() < lenFn() - 1) { setIdx(getIdx() + 1); draw(); }
          else stop();
        }, ms);
      };
    }
  }

  function exportWidgetSvg(svgEl, baseName, asPng = false) {
    if (!svgEl) return;
    const clone = svgEl.cloneNode(true);
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    const cs = getComputedStyle(document.documentElement);
    const v = (name, fb) => (cs.getPropertyValue(name) || "").trim() || fb;
    const varRe = /var\((--[a-zA-Z0-9_-]+)(?:,\s*([^)]+))?\)/g;
    const replaceVars = (str) => String(str || "").replace(varRe, (_, name, fb) => v(name, (fb || "").trim()));
    [clone, ...clone.querySelectorAll("*")].forEach((node) => {
      ["fill", "stroke", "stop-color", "color"].forEach((attr) => {
        const val = node.getAttribute?.(attr);
        if (val && val.includes("var(")) node.setAttribute(attr, replaceVars(val));
      });
    });
    const styleEl = document.createElementNS("http://www.w3.org/2000/svg", "style");
    styleEl.textContent =
      `svg{background:${v("--bg-surface", "#151412")};font-family:"Segoe UI Variable Text",system-ui,sans-serif;}` +
      `.chart-grid,.diag-grid{stroke:${v("--chart-grid", "rgba(240,234,224,0.08)")};stroke-width:1;}` +
      `.chart-axis,.diag-axis{stroke:${v("--border-strong", "#454039")};stroke-width:1.4;}` +
      `.chart-zero-axis{stroke:${v("--text-secondary", "#a7a095")};stroke-width:1.1;stroke-dasharray:4 3;}` +
      `.chart-tick{fill:${v("--text-secondary", "#a7a095")};font-size:11px;font-family:monospace;}` +
      `.diag-box,.diag-node-circle{fill:${v("--bg-inset", "#1d1b18")};stroke:${v("--border-strong", "#454039")};stroke-width:1.6;}` +
      `.diag-node-circle.root{stroke:${v("--sage", "#86a873")};stroke-width:2;}` +
      `.diag-node-circle.active{stroke:${v("--accent", "#e07a47")};fill:${v("--accent-soft", "rgba(224,122,71,0.14)")};stroke-width:2.3;}` +
      `.diag-node-text{fill:${v("--text-primary", "#f0eae0")};font-size:13px;font-weight:600;font-family:monospace;}` +
      `.diag-edge{stroke:${v("--text-secondary", "#a7a095")};stroke-width:1.7;}`;
    clone.insertBefore(styleEl, clone.firstChild);
    const xml = new XMLSerializer().serializeToString(clone);
    const svgBlob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(svgBlob);
    if (!asPng) {
      const a = document.createElement("a");
      a.href = url;
      a.download = `${baseName}.svg`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1800);
      return;
    }
    const vbParts = String(svgEl.getAttribute("viewBox") || "0 0 640 240").trim().split(/\s+/).map(Number);
    const vbW = Number.isFinite(vbParts[2]) && vbParts[2] > 0 ? vbParts[2] : 640;
    const vbH = Number.isFinite(vbParts[3]) && vbParts[3] > 0 ? vbParts[3] : 240;
    const scale = Math.min(2, Math.max(1, 1280 / vbW));
    const img = new Image();
    img.onload = () => {
      const c = document.createElement("canvas");
      c.width = Math.round(vbW * scale);
      c.height = Math.round(vbH * scale);
      const ctx = c.getContext("2d");
      ctx.fillStyle = v("--bg-surface", "#151412");
      ctx.fillRect(0, 0, c.width, c.height);
      ctx.drawImage(img, 0, 0, c.width, c.height);
      c.toBlob((png) => {
        if (png) {
          const a = document.createElement("a");
          a.href = URL.createObjectURL(png);
          a.download = `${baseName}.png`;
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 1800);
        }
        URL.revokeObjectURL(url);
      }, "image/png");
    };
    img.onerror = () => URL.revokeObjectURL(url);
    img.src = url;
  }

  // Safe recursive-descent AST evaluator (zero eval(), zero new Function())
  const CONSTS = { pi: Math.PI, e: Math.E, tau: Math.PI * 2 };
  const BAD_SYMS = new Set(["eval", "function", "window", "document", "globalthis", "constructor", "__proto__", "prototype"]);
  const _lgamma = (z) => {
    if (!Number.isFinite(z) || z <= 0) return NaN;
    const g = 7;
    const p = [0.99999999999980993, 676.5203681218851, -1259.1392167224028, 771.32342877765313, -176.61502916214059, 12.507343278686905, -0.13857109526572012, 9.9843695780195716e-6, 1.5056327351493116e-7];
    if (z < 0.5) return Math.log(Math.PI / Math.sin(Math.PI * z)) - _lgamma(1 - z);
    z -= 1;
    let x = p[0];
    for (let i = 1; i < g + 2; i++) x += p[i] / (z + i);
    const t = z + g + 0.5;
    return 0.5 * Math.log(2 * Math.PI) + (z + 0.5) * Math.log(t) - t + Math.log(x);
  };
  const _erf = (x) => {
    if (!Number.isFinite(x)) return NaN;
    const sign = x < 0 ? -1 : 1, ax = Math.abs(x), t = 1 / (1 + 0.3275911 * ax);
    const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-ax * ax);
    return sign * y;
  };
  const _poissonPmf = (k, lam = 1) => {
    if (!Number.isFinite(k) || !Number.isFinite(lam) || lam < 0 || Math.abs(k - Math.round(k)) > 1e-6) return NaN;
    const ki = Math.round(k);
    if (ki < 0 || ki > 5000) return 0;
    if (lam === 0) return ki === 0 ? 1 : 0;
    return Math.exp(ki * Math.log(lam) - lam - _lgamma(ki + 1));
  };
  const _binomialPmf = (k, n = 10, p = 0.5) => {
    if (!Number.isFinite(k) || !Number.isFinite(n) || !Number.isFinite(p) || n < 0 || n > 5000 || p < 0 || p > 1 || Math.abs(k - Math.round(k)) > 1e-6 || Math.abs(n - Math.round(n)) > 1e-6) return NaN;
    const ni = Math.round(n), ki = Math.round(k);
    if (ki < 0 || ki > ni) return 0;
    if (p === 0) return ki === 0 ? 1 : 0;
    if (p === 1) return ki === ni ? 1 : 0;
    return Math.exp(_lgamma(ni + 1) - _lgamma(ki + 1) - _lgamma(ni - ki + 1) + ki * Math.log(p) + (ni - ki) * Math.log(1 - p));
  };
  const FNS = {
    sin: Math.sin, cos: Math.cos, tan: Math.tan, asin: Math.asin, acos: Math.acos, atan: Math.atan,
    sinh: Math.sinh, cosh: Math.cosh, tanh: Math.tanh, exp: Math.exp, log: Math.log, ln: Math.log,
    log10: Math.log10, log2: Math.log2, sqrt: Math.sqrt, abs: Math.abs, floor: Math.floor, ceil: Math.ceil, round: Math.round,
    max: Math.max, min: Math.min, pow: Math.pow, sinc: (x) => Math.abs(x) < 1e-12 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x),
    factorial: (n) => { if (!Number.isFinite(n) || n < 0 || n > 170 || Math.abs(n - Math.round(n)) > 1e-6) return NaN; let r = 1; for (let i = 2; i <= Math.round(n); i++) r *= i; return r; },
    comb: (n, k) => { if (!Number.isFinite(n) || !Number.isFinite(k) || Math.abs(n - Math.round(n)) > 1e-6 || Math.abs(k - Math.round(k)) > 1e-6) return NaN; const ni = Math.round(n), ki = Math.round(k); if (ni < 0 || ni > 500) return NaN; if (ki < 0 || ki > ni) return 0; let r = 1; for (let i = 1; i <= Math.min(ki, ni - ki); i++) r = (r * (ni - i + 1)) / i; return Math.round(r); },
    gamma: (z) => z > 0 && z <= 170 ? Math.exp(_lgamma(z)) : NaN,
    lgamma: _lgamma,
    erf: _erf,
    normpdf: (x, m = 0, s = 1) => s > 0 ? Math.exp(-0.5 * ((x - m) / s) ** 2) / (s * Math.sqrt(2 * Math.PI)) : NaN,
    normal_pdf: (x, m = 0, s = 1) => s > 0 ? Math.exp(-0.5 * ((x - m) / s) ** 2) / (s * Math.sqrt(2 * Math.PI)) : NaN,
    normcdf: (x, m = 0, s = 1) => s > 0 ? 0.5 * (1 + _erf((x - m) / (s * Math.sqrt(2)))) : NaN,
    normal_cdf: (x, m = 0, s = 1) => s > 0 ? 0.5 * (1 + _erf((x - m) / (s * Math.sqrt(2)))) : NaN,
    poisson_pmf: _poissonPmf,
    poisson_cdf: (k, lam = 1) => {
      if (!Number.isFinite(k) || !Number.isFinite(lam) || lam < 0) return NaN;
      const ki = Math.floor(k);
      if (ki < 0) return 0;
      if (ki > 2000) return 1;
      let total = 0;
      for (let j = 0; j <= ki; j++) { const v = _poissonPmf(j, lam); if (Number.isFinite(v)) total += v; }
      return Math.min(1, total);
    },
    binomial_pmf: _binomialPmf,
    binomial_cdf: (k, n = 10, p = 0.5) => {
      if (!Number.isFinite(k) || !Number.isFinite(n) || !Number.isFinite(p) || Math.abs(n - Math.round(n)) > 1e-6 || n < 0 || n > 2000 || p < 0 || p > 1) return NaN;
      const ki = Math.floor(k), ni = Math.round(n);
      if (ki < 0) return 0;
      if (ki >= ni) return 1;
      let total = 0;
      for (let j = 0; j <= ki; j++) { const v = _binomialPmf(j, ni, p); if (Number.isFinite(v)) total += v; }
      return Math.min(1, total);
    },
    geometric_pmf: (k, p = 0.5) => { if (!Number.isFinite(k) || !Number.isFinite(p) || p <= 0 || p > 1 || Math.abs(k - Math.round(k)) > 1e-6) return NaN; const ki = Math.round(k); if (ki < 1 || ki > 10000) return 0; return p === 1 ? (ki === 1 ? 1 : 0) : Math.exp((ki - 1) * Math.log(1 - p) + Math.log(p)); },
    geometric_cdf: (k, p = 0.5) => {
      if (!Number.isFinite(k) || !Number.isFinite(p) || p <= 0 || p > 1) return NaN;
      const ki = Math.floor(k);
      if (ki < 1) return 0;
      if (p === 1) return 1;
      return Math.min(1, 1 - Math.pow(1 - p, ki));
    },
    exponential_pdf: (x, lam = 1) => (!Number.isFinite(x) || !Number.isFinite(lam) || lam <= 0) ? NaN : (x >= 0 ? lam * Math.exp(-lam * x) : 0),
    exponential_cdf: (x, lam = 1) => (!Number.isFinite(x) || !Number.isFinite(lam) || lam <= 0) ? NaN : (x >= 0 ? 1 - Math.exp(-lam * x) : 0),
    step: (x) => x >= 0 ? 1 : 0, rect: (x) => Math.abs(x) <= 0.5 ? 1 : 0, sign: (x) => x > 0 ? 1 : x < 0 ? -1 : 0,
    square: (x) => Math.sin(x) >= 0 ? 1 : -1, sawtooth: (x) => ((((x / Math.PI) + 1) % 2 + 2) % 2) - 1,
    triangle: (x) => (2 / Math.PI) * Math.asin(Math.sin(x)),
  };
  const BOPS = { "+": (a, b) => a + b, "-": (a, b) => a - b, "*": (a, b) => a * b, "/": (a, b) => b === 0 ? NaN : a / b, "%": (a, b) => b === 0 ? NaN : a % b, "^": Math.pow };

  function compileSafeExpr(expr, pKeys = [], indepVar = "x") {
    const varName = /^[A-Za-z_][A-Za-z0-9_]{0,15}$/.test(String(indepVar || "").trim()) ? String(indepVar).trim() : "x";
    let s = String(expr || "").trim()
      .replace(/^\s*(?:[A-Za-z_][A-Za-z0-9_]{0,15}(?:\s*\(\s*[A-Za-z_][A-Za-z0-9_]{0,15}\s*\))?)\s*=\s*/i, "")
      .replace(/\*\*/g, "^").replace(/×/g, "*").replace(/÷/g, "/").replace(/−/g, "-").replace(/[\u00b7\u22c5\u2022]/g, "*");
    // Protect scientific notation (e.g. 1e-3, 2.5E+4) before implicit multiplication or coeff splitting
    const sciToks = [];
    s = s.replace(/(?<![A-Za-z0-9_])(\d+(?:\.\d+)?[eE][+-]?\d+)\b/g, (_, tok) => {
      const idx = sciToks.length;
      sciToks.push(tok);
      return `@@SCI${idx}@@`;
    });
    s = s.replace(/(\d)\s*(?=[a-zA-Z(])/g, "$1*").replace(/\)\s*(?=[0-9a-zA-Z(])/g, ")*");
    sciToks.forEach((tok, idx) => { s = s.replace(`@@SCI${idx}@@`, tok); });

    const pSet = new Set(pKeys);
    const singleVars = new Set([...pKeys, varName].filter((k) => k.length === 1));
    if (pSet.size && varName.length === 1) {
      const vEsc = varName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      s = s.replace(new RegExp(`\\b([a-zA-Z])(${vEsc})\\b`, "g"), (m, c, v) => (!FNS[m] && !CONSTS[m] && !pSet.has(m) && singleVars.has(c) && v === varName ? `${c}*${v}` : m));
    }
    const toks = [], re = /\s*([A-Za-z_][A-Za-z0-9_]*|\d*\.?\d+(?:[eE][+-]?\d+)?|[+\-*/%^(),])\s*/g;
    let last = 0, mt;
    while ((mt = re.exec(s)) !== null) { if (mt.index !== last) throw new Error("Invalid token"); toks.push(mt[1]); last = re.lastIndex; }
    if (last !== s.length || !toks.length) throw new Error("Invalid expression");
    let pos = 0;
    const pk = () => toks[pos], tk = () => toks[pos++];
    const pE = (d) => { if (d > 28) throw new Error("Depth"); let n = pT(d + 1); while (pk() === "+" || pk() === "-") n = { k: "b", o: tk(), l: n, r: pT(d + 1) }; return n; };
    const pT = (d) => { let n = pU(d + 1); while (pk() === "*" || pk() === "/" || pk() === "%") n = { k: "b", o: tk(), l: n, r: pU(d + 1) }; return n; };
    const pP = (d) => { const n = pA(d + 1); return pk() === "^" ? { k: "b", o: tk(), l: n, r: pU(d + 1) } : n; };
    const pU = (d) => (pk() === "-" || pk() === "+") ? { k: "u", o: tk(), a: pU(d + 1) } : pP(d + 1);
    const pA = (d) => {
      const t = tk();
      if (t === undefined) throw new Error("EOF");
      if (t === "(") { const n = pE(d + 1); if (tk() !== ")") throw new Error(")"); return n; }
      if (/^(?:\d|\.)/.test(t)) return { k: "n", v: Number(t) };
      if (!/^[A-Za-z_]/.test(t) || BAD_SYMS.has(t.toLowerCase())) throw new Error(t);
      if (pk() === "(") {
        if (!Object.prototype.hasOwnProperty.call(FNS, t)) throw new Error(t);
        tk(); const args = [];
        if (pk() !== ")") do { args.push(pE(d + 1)); } while (pk() === "," && tk() && args.length < 5);
        if (tk() !== ")") throw new Error(")");
        return { k: "fn", fn: t, args };
      }
      if (t === varName || pSet.has(t)) return { k: "v", id: t };
      if (Object.prototype.hasOwnProperty.call(CONSTS, t)) return { k: "n", v: CONSTS[t] };
      throw new Error(`Unknown symbol '${t}'`);
    };
    const ast = pE(0);
    if (pos !== toks.length) throw new Error("Trailing");
    const run = (n, sc) => n.k === "n" ? n.v : n.k === "v" ? (Object.prototype.hasOwnProperty.call(sc, n.id) ? Number(sc[n.id]) : NaN) : n.k === "u" ? (n.o === "-" ? -run(n.a, sc) : run(n.a, sc)) : n.k === "fn" ? FNS[n.fn](...n.args.map((a) => run(a, sc))) : BOPS[n.o](run(n.l, sc), run(n.r, sc));
    return (xv, ps = {}) => { try { const env = { ...ps }; env[varName] = xv; const y = run(ast, env); return Number.isFinite(y) && Math.abs(y) <= 1e12 ? y : NaN; } catch (_) { return NaN; } };
  }

  const safeEvalArithmetic = (expr) => { try { return compileSafeExpr(expr)(0); } catch (_) { return NaN; } };

  // ── 1. Calculators ────────────────────────────────────────────────────────

  function renderCompoundInterest(root, state, saveState) {
    const cur = String(state.currency || "₹");
    const s = { principal: Number(state.principal ?? 10000), rate: Number(state.rate ?? 7.5), years: Number(state.years ?? 10), compounds_per_year: Number(state.compounds_per_year ?? 12), currency: cur };
    root.innerHTML = `<div class="widget-grid"><div class="widget-controls">` +
      fld(`Principal: <strong class="val-p">${esc(cur)}${fmtM(s.principal)}</strong>`, rngIn("inp-p", s.principal, 0, 200000, 500) + numIn("num-p", s.principal, 0, "", 100)) +
      fld(`Annual Rate (%): <strong class="val-r">${s.rate}%</strong>`, rngIn("inp-r", s.rate, 0, 30, 0.25) + numIn("num-r", s.rate, 0, 100, 0.1)) +
      fld(`Duration (Years): <strong class="val-t">${s.years} yr</strong>`, rngIn("inp-t", s.years, 1, 40, 1)) +
      fld("Compounding", `<select class="inp-n">${selOpts([[1, "Annually (1x)"], [4, "Quarterly (4x)"], [12, "Monthly (12x)"], [365, "Daily (365x)"]], s.compounds_per_year)}</select>`) +
      `</div><div class="widget-output"><div class="widget-metrics">${mBox("Final Balance", "out-final", "—", ' data-testid="ci-final-balance"')}${mBox("Total Interest", "out-interest")}${mBox("Effective APY", "out-apy")}</div><svg class="widget-mini-svg" viewBox="0 0 360 120"></svg><div class="widget-formula">A = P(1 + r/n)<sup>nt</sup></div></div></div>`;
    const calc = () => {
      const r = s.rate / 100, n = Math.max(1, s.compounds_per_year), amt = s.principal * Math.pow(1 + r / n, n * s.years), apy = (Math.pow(1 + r / n, n) - 1) * 100;
      qEl(root, ".val-p").textContent = `${cur}${fmtM(s.principal)}`; qEl(root, ".val-r").textContent = `${s.rate.toFixed(2)}%`; qEl(root, ".val-t").textContent = `${s.years} yr`;
      qEl(root, ".out-final").textContent = `${cur}${fmtM(amt)}`; qEl(root, ".out-interest").textContent = `${cur}${fmtM(amt - s.principal)}`; qEl(root, ".out-apy").textContent = `${apy.toFixed(2)}%`;
      const bars = Math.min(20, Math.max(1, Math.round(s.years))), mx = Math.max(1, amt), bw = 320 / bars;
      let g = "";
      for (let y = 1; y <= bars; y++) {
        const yr = bars === 1 ? s.years : (Math.round((y / bars) * s.years) || 1);
        const hT = ((s.principal * Math.pow(1 + r / n, n * yr)) / mx) * 94, hP = (s.principal / mx) * 94, x = 20 + (y - 1) * bw;
        g += `<rect x="${x + 2}" y="${108 - hT}" width="${Math.max(4, bw - 4)}" height="${hT}" rx="2" fill="var(--accent)" opacity=".88"/><rect x="${x + 2}" y="${108 - hP}" width="${Math.max(4, bw - 4)}" height="${hP}" rx="2" fill="var(--sage)" opacity=".9"/>`;
      }
      const xAxisTxt = bars === 1
        ? `<text x="180" y="118" text-anchor="middle" class="chart-tick">Yr ${s.years}</text>`
        : `<text x="20" y="118" class="chart-tick">Yr 1</text><text x="340" y="118" text-anchor="end" class="chart-tick">Yr ${s.years}</text>`;
      qEl(root, ".widget-mini-svg").innerHTML = g + xAxisTxt;
    };
    bindNums(root, [[".inp-p", "principal", 0, null, ".num-p"], [".num-p", "principal", 0, null, ".inp-p"], [".inp-r", "rate", 0, null, ".num-r"], [".num-r", "rate", 0, null, ".inp-r"], [".inp-t", "years", 1, 40, null], [".inp-n", "compounds_per_year", 1, 365, null, "change"]], s, calc, saveState);
    calc();
  }

  function renderPercentageCalculator(root, state, saveState) {
    const s = { value: Number(state.value ?? 250), percent: Number(state.percent ?? 15) };
    root.innerHTML = `<div class="widget-controls inline-row">${fld("Percent (%)", numIn("inp-pct", s.percent, "", "", 0.5))}${fld("Base Value", numIn("inp-val", s.value, "", "", 1))}</div><div class="widget-metrics" style="margin-top:10px">${mBox(`${s.percent}% of Value`, "out-part")}${mBox(`Value + ${s.percent}%`, "out-inc")}${mBox(`Value - ${s.percent}%`, "out-dec")}</div>`;
    const calc = () => {
      const pt = (s.percent / 100) * s.value;
      const pLbl = qEl(root, ".out-part")?.closest(".w-metric")?.querySelector("small");
      const iLbl = qEl(root, ".out-inc")?.closest(".w-metric")?.querySelector("small");
      const dLbl = qEl(root, ".out-dec")?.closest(".w-metric")?.querySelector("small");
      if (pLbl) pLbl.textContent = `${s.percent}% of Value`;
      if (iLbl) iLbl.textContent = `Value + ${s.percent}%`;
      if (dLbl) dLbl.textContent = `Value - ${s.percent}%`;
      qEl(root, ".out-part").textContent = pt.toFixed(2);
      qEl(root, ".out-inc").textContent = (s.value + pt).toFixed(2);
      qEl(root, ".out-dec").textContent = (s.value - pt).toFixed(2);
    };
    bindNums(root, [[".inp-pct", "percent", null, null, null], [".inp-val", "value", null, null, null]], s, calc, saveState);
    calc();
  }

  function renderUnitConverter(root, state, saveState) {
    const u = { length: { m: 1, km: 1000, cm: 0.01, mm: 0.001, mi: 1609.344, ft: 0.3048, in: 0.0254 }, mass: { kg: 1, g: 0.001, mg: 1e-6, lb: 0.453592, oz: 0.0283495 }, data: { B: 1, KB: 1024, MB: 1048576, GB: 1073741824, TB: 1099511627776 }, time: { s: 1, ms: 0.001, min: 60, hr: 3600, day: 86400 } };
    const s = { category: state.category || "length", value: Number(state.value ?? 10), from: state.from || "km", to: state.to || "mi" };
    root.innerHTML = `<div class="widget-controls inline-row">${fld("Category", `<select class="u-cat">${selOpts(Object.keys(u), s.category)}</select>`)}${fld("Value", numIn("u-val", s.value, "", "", "any"))}${fld("From", '<select class="u-from"></select>')}${fld("To", '<select class="u-to"></select>')}</div><div class="widget-metrics" style="margin-top:10px">${mBox("Converted", "u-out")}</div>`;
    const fill = () => {
      const ks = Object.keys(u[s.category] || u.length);
      if (!ks.includes(s.from)) s.from = ks[0]; if (!ks.includes(s.to)) s.to = ks[Math.min(1, ks.length - 1)];
      qEl(root, ".u-from").innerHTML = selOpts(ks, s.from);
      qEl(root, ".u-to").innerHTML = selOpts(ks, s.to);
    };
    const calc = () => { const m = u[s.category]; qEl(root, ".u-out").textContent = `${Number(((s.value * m[s.from]) / m[s.to]).toPrecision(6))} ${s.to}`; };
    fill(); calc();
    qEl(root, ".u-cat").onchange = (e) => { s.category = e.target.value; fill(); calc(); saveState(s); };
    bindNums(root, [[".u-val", "value", null, null, null]], s, calc, saveState);
    [".u-from", ".u-to"].forEach((sel, i) => { qEl(root, sel).onchange = (e) => { s[i ? "to" : "from"] = e.target.value; calc(); saveState(s); }; });
  }

  function renderArithmeticCalc(root, state, saveState) {
    const s = { expr: String(state.expr || "25 * (4 + 8) / 2") };
    root.innerHTML = `<div class="widget-controls inline-row"><input type="text" class="arith-inp" value="${esc(s.expr)}" placeholder="e.g. 2^10 - 24" style="flex:1"/>${mBox("Result", "arith-out")}</div>`;
    const run = () => { const v = safeEvalArithmetic(s.expr); root.querySelector(".arith-out").textContent = Number.isFinite(v) ? String(Number(v.toFixed(6))) : "Invalid"; };
    root.querySelector(".arith-inp").oninput = (e) => { s.expr = e.target.value; run(); saveState(s); };
    run();
  }

  function renderStatsCalculator(root, state, saveState) {
    const s = { text: String(state.text || "12, 18, 22, 25, 29, 34, 41") };
    root.innerHTML = fld("Dataset (comma-separated)", `<input type="text" class="st-inp" value="${esc(s.text)}"/>`) + `<div class="widget-metrics" style="margin-top:10px">${mBox("Mean", "st-mean")}${mBox("Median", "st-med")}${mBox("Std Dev (σ)", "st-std")}${mBox("Min / Max", "st-mm")}</div>`;
    const run = () => {
      const nums = s.text.split(/[\s,;]+/).filter((t) => t.trim() !== "").map(Number).filter(Number.isFinite).sort((a, b) => a - b);
      if (!nums.length) {
        root.querySelector(".st-mean").textContent = "—";
        root.querySelector(".st-med").textContent = "—";
        root.querySelector(".st-std").textContent = "—";
        root.querySelector(".st-mm").textContent = "—";
        return;
      }
      const mn = nums.reduce((a, b) => a + b, 0) / nums.length, mid = Math.floor(nums.length / 2);
      root.querySelector(".st-mean").textContent = mn.toFixed(3);
      root.querySelector(".st-med").textContent = (nums.length % 2 ? nums[mid] : (nums[mid - 1] + nums[mid]) / 2).toFixed(3);
      root.querySelector(".st-std").textContent = Math.sqrt(nums.reduce((a, b) => a + (b - mn) ** 2, 0) / nums.length).toFixed(3);
      root.querySelector(".st-mm").textContent = `${nums[0]} / ${nums[nums.length - 1]}`;
    };
    root.querySelector(".st-inp").oninput = (e) => { s.text = e.target.value; run(); saveState(s); };
    run();
  }

  function renderProbabilityCalc(root, state, saveState) {
    const s = { n: Number(state.n ?? 10), k: Number(state.k ?? 3), p: Number(state.p ?? 0.5) };
    const comb = (n, k) => { if (k < 0 || k > n) return 0; let r = 1; for (let i = 1; i <= Math.min(k, n - k); i++) r = (r * (n - i + 1)) / i; return Math.round(r); };
    root.innerHTML = `<div class="widget-controls inline-row">${fld("n (Trials)", `<input type="number" class="pr-n" min="1" max="60" value="${s.n}"/>`)}${fld("k (Success)", `<input type="number" class="pr-k" min="0" max="60" value="${s.k}"/>`)}${fld("p (Prob)", `<input type="number" class="pr-p" min="0" max="1" step="0.05" value="${s.p}"/>`)}</div><div class="widget-metrics" style="margin-top:10px">${mBox("C(n, k)", "pr-c")}${mBox("Binomial P(X=k)", "pr-b")}</div>`;
    const run = () => { const c = comb(s.n, s.k), b = c * Math.pow(s.p, s.k) * Math.pow(1 - s.p, Math.max(0, s.n - s.k)); root.querySelector(".pr-c").textContent = c.toLocaleString(); root.querySelector(".pr-b").textContent = `${(b * 100).toFixed(3)}%`; };
    bindNums(root, [[".pr-n", "n", 1, 60, null], [".pr-k", "k", 0, 60, null], [".pr-p", "p", 0, 1, null]], s, run, saveState);
    run();
  }

  // Shared coordinate grid + axes SVG builder used by both Function Explorer and Fourier Explorer
  function svgAxesGrid(ox, oyT, gw, gh, xMin, xMax, yLo, yHi, toX, toY, ticksFn) {
    let s = "";
    for (let i = 0; i <= 4; i++) {
      const gx = xMin + (i / 4) * (xMax - xMin), gy = yLo + (i / 4) * (yHi - yLo), px = toX(gx).toFixed(1), py = toY(gy).toFixed(1);
      s += `<line x1="${px}" y1="${oyT}" x2="${px}" y2="${oyT + gh}" class="diag-grid"/><line x1="${ox}" y1="${py}" x2="${ox + gw}" y2="${py}" class="diag-grid"/><text x="${ox - 6}" y="${Number(py) + 3}" text-anchor="end" class="chart-tick">${fmtN(gy)}</text>` +
        (ticksFn ? "" : `<text x="${px}" y="232" text-anchor="middle" class="chart-tick">${fmtN(gx)}</text>`);
    }
    if (xMin <= 0 && xMax >= 0) s += `<line x1="${toX(0).toFixed(1)}" y1="${oyT}" x2="${toX(0).toFixed(1)}" y2="${oyT + gh}" class="diag-axis"/>`;
    if (yLo <= 0 && yHi >= 0) s += `<line x1="${ox}" y1="${toY(0).toFixed(1)}" x2="${ox + gw}" y2="${toY(0).toFixed(1)}" class="diag-axis"/>`;
    return s + (ticksFn ? ticksFn() : "");
  }

  // ── 2. Generalized Interactive Mathematical Function Explorer ─────────────

  function normExplorer(st, mode) {
    const rawConsts = st.constants && typeof st.constants === "object" ? st.constants : {};
    const constants = {};
    const constVals = {};
    Object.entries(rawConsts).forEach(([k, v]) => {
      if (v && typeof v === "object" && Number.isFinite(Number(v.value))) {
        constants[k] = { value: Number(v.value), unit: String(v.unit || ""), label: String(v.label || k) };
        constVals[k] = Number(v.value);
      } else if (Number.isFinite(Number(v))) {
        constants[k] = { value: Number(v), unit: "", label: k };
        constVals[k] = Number(v);
      }
    });
    const varName = typeof st.variable === "object" && st.variable ? String(st.variable.name || st.variable.id || "x") : String(st.variable || "x");
    const stripLhs = (s) => String(s || "").replace(/^\s*[A-Za-z_][A-Za-z0-9_]{0,15}(?:\s*\([^)]+\))?\s*=\s*/, "").trim();
    if (st.expression || (Array.isArray(st.expressions) && st.expressions.length)) {
      const exprs = Array.isArray(st.expressions) && st.expressions.length
        ? st.expressions.map((it) => (typeof it === "string" ? { expr: stripLhs(it), label: stripLhs(it) } : { expr: stripLhs(it.expr || ""), label: String(it.label || stripLhs(it.expr || "")) }))
        : [{ expr: stripLhs(st.expression), label: stripLhs(st.expression) }];
      const d = st.domain && Number.isFinite(Number(st.domain.min)) && Number.isFinite(Number(st.domain.max))
        ? { min: Number(st.domain.min), max: Number(st.domain.max) }
        : { min: -10, max: 10 };
      return {
        variable: varName || "x",
        xLabel: String(st.x_label || varName || "x").replace(/\$([^$]{1,24})\$/g, "$1"),
        yLabel: String(st.y_label || `f(${varName || "x"})`).replace(/\$([^$]{1,24})\$/g, "$1"),
        xUnit: String(st.x_unit || ""),
        yUnit: String(st.y_unit || ""),
        exprs,
        params: Array.isArray(st.parameters) ? st.parameters : [],
        constants,
        constVals,
        derivedValues: Array.isArray(st.derived_values) ? st.derived_values : [],
        selectedPoints: Array.isArray(st.selected_points) ? st.selected_points : [],
        assumptions: Array.isArray(st.assumptions) ? st.assumptions : [],
        dom: d,
        discrete: Boolean(st.discrete),
        analysis: st.analysis || "general",
        sc: Math.max(40, Math.min(400, Number(st.sample_count || 200))),
      };
    }
    const p = (id, label, def, mn, mx, step = 0.1) => ({ id, label, default: Number(def), min: mn, max: mx, step });
    const base = { variable: "x", xLabel: "x", yLabel: "f(x)", xUnit: "", yUnit: "", constants: {}, constVals: {}, derivedValues: [], selectedPoints: [], assumptions: [] };
    return mode === "normal" ? { ...base, exprs: [{ expr: "normpdf(x, mu, sigma)", label: "PDF" }], dom: { min: -4.5, max: 4.5 }, analysis: "general", sc: 180, params: [p("mu", "Mean (μ)", st.mean ?? st.mu ?? 0, -3, 3), p("sigma", "Std Dev (σ)", st.sigma ?? 1, 0.3, 2.5)] }
      : mode === "exp" ? { ...base, exprs: [{ expr: "a * exp(k * x) + shift", label: "Exp" }], dom: { min: -4, max: 4 }, analysis: "general", sc: 180, params: [p("a", "Scale (a)", st.a ?? 1, -3, 3), p("k", "Rate (k)", st.k ?? 0.6, -1.5, 2.5), p("shift", "Shift (c)", st.shift ?? 0, -3, 3, 0.2)] }
      : { ...base, exprs: [{ expr: "amplitude * sin(frequency * x + phase)", label: "Wave" }], dom: { min: -6.283, max: 6.283 }, analysis: "wave", sc: 200, params: [p("amplitude", "Amplitude (A)", st.amplitude ?? 1, 0.2, 3), p("frequency", "Frequency (f)", st.frequency ?? 1, 0.2, 4), p("phase", "Phase (φ)", st.phase ?? 0, -3.14, 3.14)] };
  }

  function quadTelemetry(vals, xMin, xMax, toX, toY, oyT, gh) {
    const { a, b, c } = vals, zA = Math.abs(a) < 1e-9, zB = Math.abs(b) < 1e-9;
    const fS = (v, u, fst) => Math.abs(v) < 1e-9 ? "" : `${fst ? (v < 0 ? "-" : "") : (v < 0 ? " - " : " + ")}${fmtN(Math.abs(v))}${u}`;
    const eq = [fS(a, "x²", true), fS(b, "x", zA), !zA || !zB ? (Math.abs(c) >= 1e-9 ? `${c < 0 ? " - " : " + "}${fmtN(Math.abs(c))}` : "") : fmtN(c)].join("").trim();
    const dot = (cx, cy, cls, col, r = 4) => `<circle class="${cls}" cx="${cx}" cy="${cy}" r="${r}" fill="${col}"/>`;
    if (zA) {
      const r = zB ? (Math.abs(c) < 1e-9 ? "All real x" : "None") : `x = ${fmtN(-c / b)}`;
      return {
        eq: `y = ${eq || "0"}`,
        html: mBox("Mode", "fe-t-mode", zB ? "Constant (a=0,b=0)" : "Linear (a = 0)") + mBox("Vertex / Axis", "fe-t-vertex", "N/A (linear)") + mBox("Slope", "fe-t-open", fmtN(b)) + mBox("Root", "fe-t-roots", r) + mBox("Y-Intercept", "fe-t-yint", `(0, ${fmtN(c)})`),
        markers: !zB && -c / b >= xMin && -c / b <= xMax ? dot(toX(-c / b).toFixed(1), toY(0).toFixed(1), "fe-root-dot", "var(--sage)") : "",
      };
    }
    const xv = -b / (2 * a), yv = a * xv * xv + b * xv + c, D = b * b - 4 * a * c, roots = [];
    let rS = "No real roots (D < 0)";
    if (Math.abs(D) <= 1e-9) { rS = `x = ${fmtN(xv)} (double)`; roots.push(xv); }
    else if (D > 0) { const sD = Math.sqrt(D), r1 = (-b - sD) / (2 * a), r2 = (-b + sD) / (2 * a); roots.push(Math.min(r1, r2), Math.max(r1, r2)); rS = `x = ${fmtN(roots[0])}, ${fmtN(roots[1])}`; }
    let markers = xv >= xMin && xv <= xMax ? `<line x1="${toX(xv).toFixed(1)}" y1="${oyT}" x2="${toX(xv).toFixed(1)}" y2="${oyT + gh}" stroke="var(--sage)" stroke-dasharray="4 3"/>` + dot(toX(xv).toFixed(1), toY(yv).toFixed(1), "fe-vertex-dot", "var(--sage)", 4.5) : "";
    roots.forEach((r) => { if (r >= xMin && r <= xMax) markers += dot(toX(r).toFixed(1), toY(0).toFixed(1), "fe-root-dot", "var(--series-3, #D4A94A)", 3.8); });
    return {
      eq: `y = ${eq || "0"}`,
      html: mBox("Vertex", "fe-t-vertex", `(${fmtN(xv)}, ${fmtN(yv)})`) + mBox("Axis of Symmetry", "fe-t-axis", `x = ${fmtN(xv)}`) + mBox("Opening", "fe-t-open", a > 0 ? "Upwards (a > 0)" : "Downwards (a < 0)") + mBox("Discriminant", "fe-t-disc", fmtN(D)) + mBox("Real Roots", "fe-t-roots", rS) + mBox("Y-Intercept", "fe-t-yint", `(0, ${fmtN(c)})`),
      markers,
    };
  }

  function renderFunctionExplorer(root, state, saveState, legacyMode = "") {
    const cfg = normExplorer(state, legacyMode), pIds = cfg.params.map((p) => p.id), vals = {};
    const cIds = Object.keys(cfg.constVals || {}), allSymIds = [...pIds, ...cIds];
    cfg.params.forEach((p) => { const sv = state.values?.[p.id] ?? state[p.id] ?? p.default; vals[p.id] = Number.isFinite(Number(sv)) ? Number(sv) : Number(p.default); });
    const fns = cfg.exprs.map((it) => ({ raw: it.expr || it, label: it.label || it.expr || it, fn: compileSafeExpr(it.expr || it, allSymIds, cfg.variable) }));
    const derivedFns = (cfg.derivedValues || []).map((dv) => {
      try { return { ...dv, fn: compileSafeExpr(dv.expr, allSymIds, cfg.variable) }; } catch (_) { return null; }
    }).filter(Boolean);
    const ctrls = cfg.params.map((p, i) => fld(`${esc(p.label)}${p.unit ? ` (${esc(p.unit)})` : ""}: <strong class="fe-pval" data-p="${esc(p.id)}">${fmtN(vals[p.id])}</strong>${p.unit ? ` <small>${esc(p.unit)}</small>` : ""}`, `<div class="fe-param-inputs">${rngIn(`fe-rng${legacyMode ? " w-s" + (i + 1) : ""}`, vals[p.id], p.min, p.max, p.step, `data-param="${esc(p.id)}"`)}${numIn("fe-num", vals[p.id], p.min, p.max, p.step, `data-param="${esc(p.id)}"`)}</div>`)).join("");
    const constChips = Object.entries(cfg.constants || {}).map(([k, info]) => `<span class="chip fe-const-chip">${esc(k)} = ${fmtN(info.value)}${info.unit ? ` ${esc(info.unit)}` : ""}</span>`).join("");
    const assumpHtml = (cfg.assumptions || []).length ? `<div class="fe-assumptions">${cfg.assumptions.map((a) => `<span>• ${esc(a)}</span>`).join(" ")}</div>` : "";
    const cols = ["var(--accent)", "var(--sage)", "var(--series-3, #D4A94A)", "var(--series-4, #C46E85)"];
    const legendHtml = fns.length > 1 ? `<div class="chart-legend fe-legend">${fns.map((f, si) => `<span class="legend-item"><i style="background:${cols[si % cols.length]}"></i>${esc(f.label)}</span>`).join("")}</div>` : "";
    root.innerHTML = `<div class="widget-controls fe-controls">${ctrls}</div>${constChips ? `<div class="fe-constants" style="display:flex;flex-wrap:wrap;gap:6px;margin:6px 0">${constChips}</div>` : ""}${legendHtml}<div class="fe-svg-wrap"><svg class="aria-svg-chart fe-svg${legacyMode ? " wave-svg" : ""}" viewBox="0 0 640 256"></svg><div class="fe-hover-readout"></div></div><div class="fe-foot"><div class="widget-formula fe-eq"></div><button type="button" class="tiny-btn fe-reset-btn">Reset</button></div><div class="fe-telemetry"></div>${assumpHtml}`;

    const ox = 72, oyT = 16, gw = 548, gh = 190;
    let [xMin, xMax] = [cfg.dom.min, cfg.dom.max];
    let manualDomain = Boolean(state.manualDomain);
    const computeAdaptiveDomain = (env, baseMin, baseMax) => {
      if (manualDomain) return [baseMin, baseMax];
      const joined = fns.map((f) => String(f.raw || "").toLowerCase()).join(" ");
      if (joined.includes("binomial_pmf") || joined.includes("binomial_cdf")) {
        const nVal = Math.max(1, Math.min(200, Math.round(Number(env.n ?? baseMax))));
        return [0, nVal];
      }
      if (joined.includes("poisson_pmf") || joined.includes("poisson_cdf")) {
        const lam = Math.max(0.05, Number(env.lam ?? env.lambda ?? 3));
        const hi = Math.max(5, Math.min(120, Math.ceil(lam + 4 * Math.sqrt(lam) + 2)));
        const lo = Math.max(0, Math.floor(Math.max(0, lam - 4 * Math.sqrt(lam) - 1)));
        return [lam <= 16 ? 0 : lo, hi];
      }
      if (joined.includes("geometric_pmf") || joined.includes("geometric_cdf")) {
        const pVal = Math.max(0.03, Math.min(1.0, Number(env.p ?? 0.3)));
        return [1, Math.max(8, Math.min(80, Math.ceil(4.5 / pVal)))];
      }
      if (joined.includes("normpdf") || joined.includes("normal_cdf")) {
        const mu = Number(env.mu ?? env.mean ?? 0);
        const sig = Math.max(0.05, Number(env.sigma ?? env.std ?? 1));
        if (Number.isFinite(mu) && Number.isFinite(sig)) {
          return [mu - 4 * sig, mu + 4 * sig];
        }
      }
      if (joined.includes("exponential_pdf") || joined.includes("exponential_cdf")) {
        const lam = Math.max(0.05, Number(env.lam ?? env.lambda ?? 1));
        return [0, Math.max(2, Math.min(80, Math.ceil(5 / lam)))];
      }
      return [baseMin, baseMax];
    };
    const hasUnitIn = (lbl, u) => Boolean(u && (lbl.includes(`(${u})`) || lbl.toLowerCase().endsWith(u.toLowerCase())));
    const xAxisTitle = (cfg.xUnit && !hasUnitIn(cfg.xLabel, cfg.xUnit)) ? `${cfg.xLabel} (${cfg.xUnit})` : cfg.xLabel;
    const yAxisTitle = (cfg.yUnit && !hasUnitIn(cfg.yLabel, cfg.yUnit)) ? `${cfg.yLabel} (${cfg.yUnit})` : cfg.yLabel;
    const defVals = {}; cfg.params.forEach((p) => { defVals[p.id] = Number(p.default); });
    const defEnv = { ...cfg.constVals, ...defVals };
    const [dMin0, dMax0] = computeAdaptiveDomain(defEnv, cfg.dom.min, cfg.dom.max);
    const defY = fns.flatMap((s) => Array.from({ length: 49 }, (_, i) => s.fn(dMin0 + (i / 48) * (dMax0 - dMin0), defEnv))).filter(Number.isFinite);
    const dLo = defY.length ? Math.min(...defY) : -1, dHi = defY.length ? Math.max(...defY) : 1;
    const hasNeg = cfg.params.some((p) => p.min < 0);
    const refSpan = Math.max(dHi - dLo, Math.abs(dHi) * 0.25, Math.abs(dLo) * 0.25, 1e-6);
    const refLo = hasNeg ? Math.min(dLo - refSpan * 0.2, -Math.abs(dHi) * 1.15) : (dLo < 0 ? dLo - refSpan * 0.15 : dLo - refSpan * 0.18);
    const refHi = dHi > 0 ? Math.max(dHi * 1.85, dHi + refSpan * 0.45) : dHi + refSpan * 0.25;
    const draw = () => {
      cfg.params.forEach((p) => { const el = qEl(root, `.fe-pval[data-p="${CSS.escape(p.id)}"]`); if (el) el.textContent = fmtN(vals[p.id]); });
      const evalEnv = { ...cfg.constVals, ...vals };
      [xMin, xMax] = computeAdaptiveDomain(evalEnv, cfg.dom.min, cfg.dom.max);
      if (!(Number.isFinite(xMin) && Number.isFinite(xMax) && xMax > xMin)) {
        xMin = cfg.dom.min;
        xMax = cfg.dom.max > cfg.dom.min ? cfg.dom.max : cfg.dom.min + 10;
      }
      const midX = (xMin + xMax) / 2;
      const discreteXs = cfg.discrete
        ? Array.from({ length: Math.min(180, Math.max(2, Math.floor(xMax) - Math.ceil(xMin) + 1)) }, (_, i) => Math.ceil(xMin) + i)
        : null;
      const sPts = fns.map((s) => discreteXs
        ? discreteXs.map((x) => ({ x, y: s.fn(x, evalEnv) }))
        : Array.from({ length: cfg.sc + 1 }, (_, i) => { const x = xMin + (i / cfg.sc) * (xMax - xMin); return { x, y: s.fn(x, evalEnv) }; }));
      const fin = sPts.flat().map((p) => p.y).filter(Number.isFinite);
      const minFin = fin.length ? Math.min(...fin) : refLo;
      const maxFin = fin.length ? Math.max(...fin) : refHi;
      let yLo = fin.length && minFin < refLo * (refLo < 0 ? 1.05 : 0.85) ? minFin - Math.abs(maxFin - minFin || refSpan) * 0.1 : refLo;
      let yHi = fin.length && maxFin > refHi * (refHi > 0 ? 1.05 : 0.85) ? maxFin + Math.abs(maxFin - minFin || refSpan) * 0.12 : refHi;
      if (!Number.isFinite(yHi - yLo) || (yHi - yLo) < 1e-12) {
        const pad = Math.max(Math.abs(yLo) * 0.25, 1);
        yLo -= pad; yHi += pad;
      }
      const toX = (x) => ox + ((x - xMin) / (xMax - xMin)) * gw, toY = (y) => oyT + ((yHi - y) / (yHi - yLo)) * gh;
      const bg = svgAxesGrid(ox, oyT, gw, gh, xMin, xMax, yLo, yHi, toX, toY);
      const axisLabelsSvg = `<text x="${(ox + gw / 2).toFixed(1)}" y="250" text-anchor="middle" class="chart-tick" style="font-weight:600">${esc(xAxisTitle)}</text>` +
        `<text x="14" y="${(oyT + gh / 2).toFixed(1)}" text-anchor="middle" transform="rotate(-90 14 ${(oyT + gh / 2).toFixed(1)})" class="chart-tick" style="font-weight:600">${esc(yAxisTitle)}</text>`;
      const paths = sPts.map((pts, si) => {
        const col = cols[si % cols.length];
        if (cfg.discrete) {
          const y0 = toY(Math.max(yLo, Math.min(yHi, 0))).toFixed(1);
          return pts.filter((pt) => Number.isFinite(pt.y)).map((pt) => {
            const px = toX(pt.x).toFixed(1), py = toY(pt.y).toFixed(1);
            return `<line x1="${px}" y1="${y0}" x2="${px}" y2="${py}" stroke="${col}" stroke-width="2" opacity="0.88"/><circle cx="${px}" cy="${py}" r="3.6" fill="${col}"/>`;
          }).join("");
        }
        const d = []; let pY = NaN;
        pts.forEach((pt) => { if (!Number.isFinite(pt.y)) { pY = NaN; return; } d.push(`${!Number.isFinite(pY) || Math.abs(pt.y - pY) > (yHi - yLo) * 0.85 ? "M" : "L"}${toX(pt.x).toFixed(1)},${toY(pt.y).toFixed(1)}`); pY = pt.y; });
        return d.length ? `<path class="fe-curve" data-series="${si}" d="${d.join(" ")}" fill="none" stroke="${col}" stroke-width="2.5"/>` : "";
      }).join("");
      let selMarkers = "", selBoxes = "";
      (cfg.selectedPoints || []).forEach((sp, si) => {
        const xv = Number(sp.x);
        if (!Number.isFinite(xv)) return;
        const yv = fns[0].fn(xv, evalEnv);
        if (xv >= xMin && xv <= xMax && Number.isFinite(yv)) {
          const sx = toX(xv).toFixed(1), sy = toY(yv).toFixed(1);
          selMarkers += `<line x1="${sx}" y1="${oyT}" x2="${sx}" y2="${oyT + gh}" stroke="var(--series-4, #D98A6C)" stroke-dasharray="4 3"/><circle class="fe-sel-dot" data-idx="${si}" cx="${sx}" cy="${sy}" r="4.5" fill="var(--series-4, #D98A6C)"/>`;
        }
        selBoxes += mBox(esc(sp.label || `${cfg.variable}=${fmtN(xv)}`), `fe-t-sel-${si}`, Number.isFinite(yv) ? `${fmtN(yv)}${cfg.yUnit ? " " + esc(cfg.yUnit) : ""}` : "Undef");
      });
      const dvBoxes = derivedFns.map((dv, di) => {
        const atX = Number.isFinite(Number(dv.at)) ? Number(dv.at) : midX;
        const dvVal = dv.fn(atX, evalEnv);
        return mBox(esc(dv.label), `fe-t-dv-${di}`, Number.isFinite(dvVal) ? `${fmtN(dvVal)}${dv.unit ? " " + esc(dv.unit) : ""}` : "Undef");
      }).join("");
      const isQ = cfg.analysis === "quadratic" && cfg.variable === "x" && ["a", "b", "c"].every((k) => k in vals), qt = isQ ? quadTelemetry(vals, xMin, xMax, toX, toY, oyT, gh) : null;
      const refVal0 = (0 >= xMin && 0 <= xMax) ? fns[0].fn(0, evalEnv) : fns[0].fn(midX, evalEnv);
      const yBaseName = String(cfg.yLabel || "y").replace(/\s*\([^)]+\)\s*$/, "").trim() || cfg.yLabel;
      const refLabel0 = (0 >= xMin && 0 <= xMax) ? `${yBaseName}(0)` : `${yBaseName}(${fmtN(midX)})`;
      qEl(root, ".fe-eq").textContent = qt ? qt.eq : `${cfg.yLabel} = ${fns[0].raw}`;
      qEl(root, ".fe-svg").innerHTML = bg + axisLabelsSvg + (qt ? qt.markers : "") + selMarkers + paths + `<circle class="fe-hover-dot" cx="-10" cy="-10" r="3.5" fill="var(--accent)" style="display:none"/>`;
      const baseHtml = qt ? qt.html : mBox(esc(refLabel0), "fe-t-yint", Number.isFinite(refVal0) ? `${fmtN(refVal0)}${cfg.yUnit ? " " + esc(cfg.yUnit) : ""}` : "Undef") + mBox("Range", "fe-t-range", fin.length ? `${fmtN(Math.min(...fin))} .. ${fmtN(Math.max(...fin))}${cfg.yUnit ? " " + esc(cfg.yUnit) : ""}` : "N/A") + mBox("Domain", "fe-t-dom", `[${fmtN(xMin)}, ${fmtN(xMax)}]${cfg.xUnit ? " " + esc(cfg.xUnit) : ""}`);
      qEl(root, ".fe-telemetry").innerHTML = baseHtml + dvBoxes + selBoxes;
      root._toY = toY; saveState({ values: { ...vals }, manualDomain, ...vals });
    };

    root.querySelectorAll(".fe-rng, .fe-num").forEach((el) => {
      el.oninput = (e) => {
        const pid = e.target.dataset.param, ps = cfg.params.find((p) => p.id === pid);
        let v = Number(e.target.value); if (!Number.isFinite(v)) return;
        if (ps) v = Math.max(ps.min, Math.min(ps.max, v));
        vals[pid] = v; root.querySelectorAll(`[data-param="${CSS.escape(pid)}"]`).forEach((pr) => { if (pr !== e.target) pr.value = v; }); draw();
      };
    });
    qEl(root, ".fe-reset-btn").onclick = () => {
      manualDomain = false;
      cfg.params.forEach((p) => { vals[p.id] = p.default; root.querySelectorAll(`[data-param="${CSS.escape(p.id)}"]`).forEach((pr) => { pr.value = p.default; }); });
      draw();
    };
    const svg = qEl(root, ".fe-svg"), tip = qEl(root, ".fe-hover-readout");
    svg.onmousemove = (e) => {
      const r = svg.getBoundingClientRect(), sx = Math.max(ox, Math.min(ox + gw, ((e.clientX - r.left) / r.width) * 640)), rawX = xMin + ((sx - ox) / gw) * (xMax - xMin), xv = cfg.discrete ? Math.round(rawX) : rawX, yv = fns[0].fn(xv, { ...cfg.constVals, ...vals });
      const xStr = `${cfg.variable}=${cfg.discrete ? xv : fmtN(xv)}${cfg.xUnit ? " " + cfg.xUnit : ""}`, yStr = Number.isFinite(yv) ? `${cfg.yLabel}=${fmtN(yv)}${cfg.yUnit ? " " + cfg.yUnit : ""}` : "undef";
      tip.textContent = `${xStr}, ${yStr}`; tip.classList.add("active");
      const dot = svg.querySelector(".fe-hover-dot"); if (dot && Number.isFinite(yv) && root._toY) { dot.setAttribute("cx", (cfg.discrete ? ox + ((xv - xMin) / (xMax - xMin)) * gw : sx).toFixed(1)); dot.setAttribute("cy", root._toY(yv).toFixed(1)); dot.style.display = "block"; }
    };
    svg.onmouseleave = () => { tip.classList.remove("active"); const d = svg.querySelector(".fe-hover-dot"); if (d) d.style.display = "none"; };
    draw();
  }

  // ── 3. Interactive Fourier Series Explorer ────────────────────────────────

  function renderFourierExplorer(root, state, saveState) {
    const s = {
      waveform: ["square", "sawtooth", "triangle", "pulse"].includes(String(state.waveform || "").toLowerCase()) ? String(state.waveform).toLowerCase() : "square",
      harmonics: Math.max(1, Math.min(15, Number(state.harmonics ?? 5))),
      frequency: Math.max(0.5, Math.min(3.0, Number(state.frequency ?? 1.0))),
      amplitude: Math.max(0.4, Math.min(2.5, Number(state.amplitude ?? 1.0))),
      showTarget: state.showTarget !== false, showFundamental: state.showFundamental !== false,
    };
    const wfs = [["square", "Square Wave"], ["sawtooth", "Sawtooth Wave"], ["triangle", "Triangle Wave"], ["pulse", "Pulse Train"]];
    const togPill = (c, on, txt) => `<label class="chart-toggle-pill ${on ? "active" : ""}"><input type="checkbox" class="${c}" ${on ? "checked" : ""}/> ${txt}</label>`;
    root.innerHTML = `<div class="widget-controls fourier-controls">` +
      fld("Waveform", `<select class="fe-wf">${selOpts(wfs, s.waveform)}</select>`) +
      fld(`Harmonics (N): <strong class="fe-n-lbl">${s.harmonics}</strong>`, rngIn("fe-n", s.harmonics, 1, 15, 1)) +
      fld(`Frequency (f): <strong class="fe-f-lbl">${s.frequency.toFixed(1)}</strong>`, rngIn("fe-f", s.frequency, 0.5, 3, 0.1)) +
      fld(`Amplitude (A): <strong class="fe-a-lbl">${s.amplitude.toFixed(1)}</strong>`, rngIn("fe-a", s.amplitude, 0.4, 2.5, 0.1)) +
      `</div><div class="fourier-toggles">${togPill("fe-tog-target", s.showTarget, "Target Wave")}${togPill("fe-tog-fund", s.showFundamental, "Fundamental (k=1)")}` +
      `<span class="chart-toggle-pill active legend-static"><i class="leg-dot" style="background:var(--accent)"></i> S<sub>N</sub>(x)</span>` +
      `${btn("fe-reset", "Reset")}${btn("fe-svg", "SVG")}${btn("fe-png", "PNG")}</div>` +
      `<div style="position:relative"><svg class="aria-svg-chart fourier-svg" viewBox="0 0 640 240"></svg><div class="fe-hover-tip"></div></div><div class="widget-formula fe-eq"></div>`;

    const evalT = (w, u, a) => {
      if (w === "sawtooth") return a * ((((u / Math.PI + 1) % 2) + 2) % 2 - 1);
      if (w === "triangle") return a * (2 / Math.PI) * Math.asin(Math.sin(u));
      if (w === "pulse") {
        const ph = ((((u - Math.PI / 2) / (2 * Math.PI) + 0.5) % 1) + 1) % 1 - 0.5;
        return Math.abs(ph) <= 0.175 ? a : 0;
      }
      return Math.sin(u) >= 0 ? a : -a;
    };
    const evalP = (w, u, n, a) => {
      let sum = 0;
      if (w === "sawtooth") { for (let k = 1; k <= n; k++) sum += (2 * a / Math.PI) * ((k % 2 ? 1 : -1) * Math.sin(k * u) / k); return sum; }
      if (w === "triangle") { for (let i = 0; i < n; i++) { const k = 2 * i + 1; sum += (8 * a / (Math.PI * Math.PI)) * (i % 2 ? -1 : 1) * Math.sin(k * u) / (k * k); } return sum; }
      if (w === "pulse") { sum = 0.35 * a; for (let k = 1; k <= n; k++) sum += (2 * a / (k * Math.PI)) * Math.sin(k * Math.PI * 0.35) * Math.cos(k * u - k * Math.PI * 0.5); return sum; }
      for (let i = 0; i < n; i++) { const k = 2 * i + 1; sum += (4 * a / Math.PI) * (Math.sin(k * u) / k); }
      return sum;
    };
    const pth = (arr, col, sw, ex = "") => `<path d="${arr.join(" ")}" fill="none" stroke="${col}" stroke-width="${sw}"${ex}/>`;
    const draw = () => {
      qEl(root, ".fe-n-lbl").textContent = String(s.harmonics); qEl(root, ".fe-f-lbl").textContent = s.frequency.toFixed(1); qEl(root, ".fe-a-lbl").textContent = s.amplitude.toFixed(1);
      qEl(root, ".fe-tog-target").closest("label").classList.toggle("active", s.showTarget); qEl(root, ".fe-tog-fund").closest("label").classList.toggle("active", s.showFundamental);
      const ox = 40, oyT = 16, gw = 576, gh = 208, xMin = -Math.PI, xMax = Math.PI, N = 320;
      const toX = (x) => ox + ((x - xMin) / (xMax - xMin)) * gw, toY = (y) => Math.max(12, Math.min(228, 120 - y * (190 / 6)));
      const tP = [], fP = [], sP = []; let prevT = null;
      for (let i = 0; i <= N; i++) {
        const x = xMin + (i / N) * (xMax - xMin), u = s.frequency * x, px = toX(x).toFixed(1);
        if (s.showTarget) { const yt = evalT(s.waveform, u, s.amplitude); tP.push(`${i === 0 || (prevT !== null && Math.abs(yt - prevT) > s.amplitude * 0.9) ? "M" : "L"}${px},${toY(yt).toFixed(1)}`); prevT = yt; }
        if (s.showFundamental) fP.push(`${i === 0 ? "M" : "L"}${px},${toY(evalP(s.waveform, u, 1, s.amplitude)).toFixed(1)}`);
        sP.push(`${i === 0 ? "M" : "L"}${px},${toY(evalP(s.waveform, u, s.harmonics, s.amplitude)).toFixed(1)}`);
      }
      const piT = () => `<text x="${ox + 2}" y="236" class="chart-tick">-π</text><text x="${toX(0) - 4}" y="236" class="chart-tick">0</text><text x="${ox + gw - 14}" y="236" class="chart-tick">+π</text>`;
      qEl(root, ".fourier-svg").innerHTML = svgAxesGrid(ox, oyT, gw, gh, xMin, xMax, -3, 3, toX, toY, piT) + (s.showTarget ? pth(tP, "var(--sage)", 1.8, ' stroke-dasharray="5 3" opacity=".9"') : "") + (s.showFundamental ? pth(fP, "var(--series-3, #D4A94A)", 1.6, ' opacity=".8"') : "") + pth(sP, "var(--accent)", 2.5);
      qEl(root, ".fe-eq").textContent = s.waveform === "sawtooth"
        ? `S_${s.harmonics}(x) = (2A/π) ∑ (-1)^(k-1) sin(k·${s.frequency.toFixed(1)}x)/k`
        : s.waveform === "triangle"
          ? `S_${s.harmonics}(x) = (8A/π²) ∑ (-1)^m sin((2m+1)·${s.frequency.toFixed(1)}x)/(2m+1)²`
          : s.waveform === "pulse"
            ? `S_${s.harmonics}(x) = 0.35A + ∑_{k=1}^{${s.harmonics}} (2A/kπ) sin(0.35kπ) cos(k·${s.frequency.toFixed(1)}x − kπ/2)`
            : `S_${s.harmonics}(x) = (4A/π) ∑ sin((2m+1)·${s.frequency.toFixed(1)}x)/(2m+1)`;
      saveState(s);
    };
    qEl(root, ".fe-wf").onchange = (e) => { s.waveform = e.target.value; draw(); };
    bindNums(root, [[".fe-n", "harmonics", 1, 15, null], [".fe-f", "frequency", 0.5, 3, null], [".fe-a", "amplitude", 0.4, 2.5, null]], s, draw, saveState);
    qEl(root, ".fe-tog-target").onchange = (e) => { s.showTarget = e.target.checked; draw(); };
    qEl(root, ".fe-tog-fund").onchange = (e) => { s.showFundamental = e.target.checked; draw(); };
    qEl(root, ".fe-reset").onclick = () => {
      s.waveform = "square"; s.harmonics = 5; s.frequency = 1.0; s.amplitude = 1.0;
      s.showTarget = true; s.showFundamental = true;
      qEl(root, ".fe-wf").value = s.waveform; qEl(root, ".fe-n").value = "5"; qEl(root, ".fe-f").value = "1"; qEl(root, ".fe-a").value = "1";
      qEl(root, ".fe-tog-target").checked = true; qEl(root, ".fe-tog-fund").checked = true;
      draw();
    };
    const fSvg = qEl(root, ".fourier-svg");
    const fTip = qEl(root, ".fe-hover-tip");
    qEl(root, ".fe-svg").onclick = () => exportWidgetSvg(fSvg, `aria_fourier_${s.waveform}`, false);
    qEl(root, ".fe-png").onclick = () => exportWidgetSvg(fSvg, `aria_fourier_${s.waveform}`, true);
    fSvg.onmousemove = (ev) => {
      const r = fSvg.getBoundingClientRect();
      const sx = Math.max(40, Math.min(616, ((ev.clientX - r.left) / r.width) * 640));
      const x = -Math.PI + ((sx - 40) / 576) * (Math.PI * 2);
      const y = evalP(s.waveform, s.frequency * x, s.harmonics, s.amplitude);
      fTip.textContent = `x=${fmtN(x)} rad | S_${s.harmonics}(x)=${fmtN(y)}`;
      fTip.classList.add("active");
    };
    fSvg.onmouseleave = () => fTip.classList.remove("active");
    draw();
  }

  // ── 4. Algorithm & Data Structure Simulators ──────────────────────────────

  function renderBinarySearchDemo(root, state, saveState) {
    const arr = Array.isArray(state.array) && state.array.length ? [...state.array].sort((a, b) => a - b) : [10, 20, 30, 40, 50, 60, 70, 80, 90];
    let target = Number(state.target ?? 40);
    const compute = () => {
      const steps = []; let lo = 0, hi = arr.length - 1;
      while (lo <= hi) {
        const mid = Math.floor((lo + hi) / 2), ok = arr[mid] === target;
        steps.push({ lo, mid, hi, found: ok, note: ok ? `Found ${target} at index ${mid}` : arr[mid] < target ? `arr[${mid}]=${arr[mid]} < ${target} → lo=${mid + 1}` : `arr[${mid}]=${arr[mid]} > ${target} → hi=${mid - 1}` });
        if (ok) break; if (arr[mid] < target) lo = mid + 1; else hi = mid - 1;
      }
      if (!steps.length || !steps[steps.length - 1].found) steps.push({ lo, mid: -1, hi, found: false, note: `${target} not found.` });
      return steps;
    };
    const cell = (v, sub, cls = "") => `<div class="algo-cell${cls ? " " + cls : ""}"><div class="algo-val">${esc(v)}</div><div class="algo-idx">${sub}</div></div>`;
    let steps = compute(), idx = Math.min(Number(state.stepIdx ?? 0), steps.length - 1);
    root.innerHTML = `<div class="widget-controls inline-row">${fld("Target", numIn("bs-target", target))}${stepBtns("bs")}</div><div class="algo-cells bs-cells"></div><div class="algo-trace bs-trace"></div>`;
    const draw = () => {
      const st = steps[Math.max(0, Math.min(idx, steps.length - 1))];
      qEl(root, ".bs-cells").innerHTML = arr.map((v, i) => {
        const tags = [i === st.lo ? "L" : "", i === st.mid ? "M" : "", i === st.hi ? "H" : ""].filter(Boolean).join(",");
        return cell(v, `[${i}] ${tags ? `<b>${tags}</b>` : ""}`, st.found && i === st.mid ? "found" : i === st.mid ? "mid" : (i < st.lo || i > st.hi) ? "dim" : "");
      }).join("");
      qEl(root, ".bs-trace").textContent = `Step ${idx + 1}/${steps.length}: ${st.note}`;
      saveState({ array: arr, target, stepIdx: idx });
    };
    qEl(root, ".bs-target").onchange = (e) => { target = Number(e.target.value); steps = compute(); idx = 0; draw(); };
    bindStepper(root, "bs", () => steps.length, () => idx, (v) => { idx = v; }, draw, 900);
    draw();
  }

  function renderSortingDemo(root, state, saveState) {
    const base = Array.isArray(state.array) && state.array.length ? state.array.map(Number) : [42, 17, 65, 23, 8, 51, 30];
    let algo = state.algorithm === "bubble" ? "bubble" : "insertion";
    const build = (ag) => {
      const a = [...base], fr = [{ arr: [...a], hi: -1, cmp: -1, sorted: [], note: `Initial: [${a.join(", ")}]` }];
      if (ag === "bubble") {
        for (let i = 0; i < a.length; i++) for (let j = 0; j < a.length - i - 1; j++) {
          fr.push({ arr: [...a], hi: j, cmp: j + 1, sorted: [], note: `Compare ${a[j]}, ${a[j + 1]}` });
          if (a[j] > a[j + 1]) { [a[j], a[j + 1]] = [a[j + 1], a[j]]; fr.push({ arr: [...a], hi: j + 1, cmp: j, sorted: [], note: `Swapped → [${a.join(", ")}]` }); }
        }
      } else {
        for (let i = 1; i < a.length; i++) {
          const k = a[i]; let j = i - 1;
          fr.push({ arr: [...a], hi: i, cmp: j, sorted: Array.from({ length: i }, (_, t) => t), note: `Key = ${k}` });
          while (j >= 0 && a[j] > k) { a[j + 1] = a[j]; fr.push({ arr: [...a], hi: j, cmp: j + 1, sorted: [], note: `Shift ${a[j]}` }); j--; }
          a[j + 1] = k; fr.push({ arr: [...a], hi: j + 1, cmp: -1, sorted: Array.from({ length: i + 1 }, (_, t) => t), note: `Insert ${k} @ ${j + 1}` });
        }
      }
      fr.push({ arr: [...a], hi: -1, cmp: -1, sorted: a.map((_, i) => i), note: `Sorted: [${a.join(", ")}]` });
      return fr;
    };
    let frames = build(algo), idx = Math.min(Number(state.stepIdx ?? 0), frames.length - 1);
    root.innerHTML = `<div class="widget-controls inline-row"><select class="srt-algo">${selOpts([["insertion", "Insertion Sort"], ["bubble", "Bubble Sort"]], algo)}</select>${stepBtns("srt")}</div><div class="sort-bars"></div><div class="algo-trace srt-trace"></div>`;
    const draw = () => {
      const f = frames[Math.max(0, Math.min(idx, frames.length - 1))], mx = Math.max(1, ...f.arr);
      qEl(root, ".sort-bars").innerHTML = f.arr.map((v, i) => `<div class="sort-col"><div class="sort-bar${i === f.hi ? " active" : i === f.cmp ? " cmp" : f.sorted.includes(i) ? " sorted" : ""}" style="height:${Math.max(18, Math.round((v / mx) * 100))}px"><span>${v}</span></div></div>`).join("");
      qEl(root, ".srt-trace").textContent = `Step ${idx + 1}/${frames.length}: ${f.note}`;
      saveState({ algorithm: algo, array: base, stepIdx: idx });
    };
    qEl(root, ".srt-algo").onchange = (e) => { algo = e.target.value; frames = build(algo); idx = 0; draw(); };
    bindStepper(root, "srt", () => frames.length, () => idx, (v) => { idx = v; }, draw, 650);
    draw();
  }

  const btn = (cls, txt) => `<button type="button" class="tiny-btn ${cls}">${txt}</button>`;
  function renderStackQueueDemo(root, state, saveState) {
    const mode = state.mode === "queue" ? "queue" : "stack", items = Array.isArray(state.items) ? [...state.items] : [10, 25, 40];
    root.innerHTML = `<div class="widget-controls inline-row"><input type="text" class="sq-inp" placeholder="Value" value="55" style="width:90px"/>${btn("primary sq-push", mode === "queue" ? "Enqueue" : "Push")}${btn("sq-pop", mode === "queue" ? "Dequeue" : "Pop")}</div><div class="algo-cells sq-cells"></div><div class="algo-trace sq-trace"></div>`;
    const draw = (msg = "") => { qEl(root, ".sq-cells").innerHTML = items.length ? items.map((v, i) => `<div class="algo-cell ${i === (mode === "queue" ? 0 : items.length - 1) ? "mid" : ""}"><div class="algo-val">${esc(v)}</div><div class="algo-idx">[${i}]</div></div>`).join("") : `<span class="canvas-sub">Empty ${mode}</span>`; qEl(root, ".sq-trace").textContent = msg || `${mode.toUpperCase()} size: ${items.length}`; saveState({ mode, items }); };
    qEl(root, ".sq-push").onclick = () => {
      const inp = qEl(root, ".sq-inp");
      const v = inp.value.trim();
      if (!v) {
        draw("Enter a value first.");
        inp.focus();
        return;
      }
      if (items.length >= 10) {
        draw("Limit reached (10 items max).");
        return;
      }
      items.push(v);
      inp.value = "";
      draw(`Inserted '${v}'`);
    };
    qEl(root, ".sq-pop").onclick = () => { if (!items.length) return draw("Underflow: structure empty."); draw(`Removed '${mode === "queue" ? items.shift() : items.pop()}'`); };
    draw();
  }
  function renderTreeTraversalDemo(root, state, saveState) {
    const vals = Array.isArray(state.values) && state.values.length ? state.values.slice(0, 15) : [50, 30, 70, 20, 40, 60, 80];
    let mode = ["preorder", "inorder", "postorder", "bfs"].includes(String(state.order_mode || "")) ? String(state.order_mode) : "preorder";
    const ins = (r, v) => {
      if (!r) return { val: v, left: null, right: null };
      const nv = Number(v), rv = Number(r.val);
      const goL = (!Number.isNaN(nv) && !Number.isNaN(rv)) ? nv < rv : String(v) < String(r.val);
      if (goL) r.left = ins(r.left, v); else r.right = ins(r.right, v);
      return r;
    };
    let tree = null;
    vals.forEach((v) => { tree = ins(tree, v); });
    const computeOrder = (m) => {
      const seq = [];
      if (m === "bfs") {
        const q = tree ? [tree] : [];
        while (q.length) { const c = q.shift(); seq.push(String(c.val)); if (c.left) q.push(c.left); if (c.right) q.push(c.right); }
      } else {
        const walk = (n) => {
          if (!n) return;
          if (m === "preorder") seq.push(String(n.val));
          walk(n.left);
          if (m === "inorder") seq.push(String(n.val));
          walk(n.right);
          if (m === "postorder") seq.push(String(n.val));
        };
        walk(tree);
      }
      return seq;
    };
    const posNodes = [];
    let slot = 0;
    const layout = (n, lvl) => {
      if (!n) return null;
      const lr = layout(n.left, lvl + 1);
      const rec = { val: String(n.val), lvl, x: 40 + (slot++) * 66, y: 36 + (lvl - 1) * 66, left: lr, right: null };
      posNodes.push(rec);
      rec.right = layout(n.right, lvl + 1);
      return rec;
    };
    const rootPos = layout(tree, 1);
    const svgW = Math.max(360, 80 + posNodes.length * 66);
    const svgH = Math.max(170, 56 + (posNodes.reduce((a, b) => Math.max(a, b.lvl), 1) - 1) * 66);
    let order = computeOrder(mode);
    let idx = Math.max(0, Math.min(Number(state.idx ?? 0), Math.max(0, order.length - 1)));
    root.innerHTML = `<div class="widget-controls inline-row"><select class="tt-order">${selOpts([["preorder", "Pre-Order (N-L-R)"], ["inorder", "In-Order (L-N-R)"], ["postorder", "Post-Order (L-R-N)"], ["bfs", "Level-Order (BFS)"]], mode)}</select>${stepBtns("tt")}</div>` +
      `<svg class="aria-svg-diagram tt-tree-svg" viewBox="0 0 ${svgW} ${svgH}"></svg><div class="algo-cells tt-cells"></div>`;
    const draw = () => {
      const visited = new Set(order.slice(0, idx));
      const curVal = order[idx];
      let eS = "", nS = "";
      const walkEdge = (r) => {
        if (!r) return;
        if (r.left) { eS += `<line x1="${r.x}" y1="${r.y}" x2="${r.left.x}" y2="${r.left.y}" class="diag-edge"/>`; walkEdge(r.left); }
        if (r.right) { eS += `<line x1="${r.x}" y1="${r.y}" x2="${r.right.x}" y2="${r.right.y}" class="diag-edge"/>`; walkEdge(r.right); }
      };
      walkEdge(rootPos);
      posNodes.forEach((p) => {
        const cls = p.val === curVal ? "diag-node-circle active" : (visited.has(p.val) ? "diag-node-circle root" : "diag-node-circle");
        nS += `<circle cx="${p.x}" cy="${p.y}" r="20" class="${cls}"/><text x="${p.x}" y="${p.y + 4.5}" text-anchor="middle" class="diag-node-text">${esc(p.val)}</text>`;
      });
      qEl(root, ".tt-tree-svg").innerHTML = eS + nS;
      qEl(root, ".tt-cells").innerHTML = order.map((v, i) => `<div class="algo-cell ${i === idx ? "mid" : i < idx ? "found" : ""}"><div class="algo-val">${esc(v)}</div><div class="algo-idx">#${i + 1}</div></div>`).join("");
      saveState({ order_mode: mode, idx });
    };
    qEl(root, ".tt-order").onchange = (e) => { mode = e.target.value; order = computeOrder(mode); idx = 0; draw(); };
    bindStepper(root, "tt", () => order.length, () => idx, (v) => { idx = v; }, draw, 680);
    draw();
  }
  const fEx = (m) => (r, st, sv) => renderFunctionExplorer(r, st, sv, m);
  const REGISTRY = { compound_interest: renderCompoundInterest, percentage_calculator: renderPercentageCalculator, unit_converter: renderUnitConverter, arithmetic_calculator: renderArithmeticCalc, statistics_calculator: renderStatsCalculator, probability_calculator: renderProbabilityCalc, wave_explorer: fEx("wave"), fourier_explorer: renderFourierExplorer, function_explorer: fEx(""), exponential_explorer: fEx("exp"), normal_explorer: fEx("normal"), binary_search_demo: renderBinarySearchDemo, sorting_demo: renderSortingDemo, stack_queue_demo: renderStackQueueDemo, tree_traversal_demo: renderTreeTraversalDemo };
  window.AriaCanvasWidgets = {
    compileSafeExpr,
    renderWidget(container, template, params = {}, savedState = null, onSaveState = null) {
      if (!container) return;
      const key = String(template || "").toLowerCase(), fn = REGISTRY[key];
      if (!fn) { container.innerHTML = `<div class="canvas-fallback">Unsupported widget template: ${esc(template)}</div>`; return; }
      container.innerHTML = `<div class="canvas-card-head"><strong>${esc((params.title || key.replace(/_/g, " ")).toUpperCase())}</strong><span class="canvas-badge">Interactive • Local Zero-Latency</span></div><div class="widget-body"></div>`;
      fn(container.lastChild, { ...(params || {}), ...(savedState && typeof savedState === "object" ? savedState : {}) }, typeof onSaveState === "function" ? onSaveState : () => {});
    },
  };
})();

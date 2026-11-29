/* ARIA Canvas — Trusted Deterministic Interactive Calculators & Algorithm Demonstrations (v6.0) */
"use strict";

(() => {
  const esc = (s) =>
    window.AriaMarkdown?.escapeHtml
      ? window.AriaMarkdown.escapeHtml(s)
      : String(s ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");

  const fmtMoney = (n) =>
    Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // Safe shunting-yard arithmetic evaluator (never eval(), never new Function())
  function safeEvalArithmetic(expr) {
    const tokens = String(expr || "").replace(/\s+/g, "").match(/\d+(?:\.\d+)?|[+\-*/^()%]/g);
    if (!tokens) return NaN;
    const prec = { "+": 1, "-": 1, "*": 2, "/": 2, "%": 2, "^": 3 };
    const out = [];
    const ops = [];
    tokens.forEach((tok, i) => {
      if (/^\d/.test(tok)) {
        out.push(Number(tok));
      } else if (tok === "-" && (i === 0 || "+-*/^(".includes(tokens[i - 1]))) {
        out.push(0);
        ops.push("-");
      } else if (tok in prec) {
        while (
          ops.length &&
          ops[ops.length - 1] !== "(" &&
          (prec[ops[ops.length - 1]] > prec[tok] || (prec[ops[ops.length - 1]] === prec[tok] && tok !== "^"))
        ) {
          out.push(ops.pop());
        }
        ops.push(tok);
      } else if (tok === "(") {
        ops.push(tok);
      } else if (tok === ")") {
        while (ops.length && ops[ops.length - 1] !== "(") out.push(ops.pop());
        ops.pop();
      }
    });
    while (ops.length) out.push(ops.pop());
    const st = [];
    for (const item of out) {
      if (typeof item === "number") st.push(item);
      else {
        const b = st.pop();
        const a = st.pop();
        if (a === undefined || b === undefined) return NaN;
        if (item === "+") st.push(a + b);
        else if (item === "-") st.push(a - b);
        else if (item === "*") st.push(a * b);
        else if (item === "/") st.push(b === 0 ? NaN : a / b);
        else if (item === "%") st.push(a % b);
        else if (item === "^") st.push(Math.pow(a, b));
      }
    }
    return st.length === 1 ? st[0] : NaN;
  }

  // ── 1. Compound Interest Calculator ───────────────────────────────────────

  function renderCompoundInterest(root, state, saveState) {
    const s = {
      principal: Number(state.principal ?? 10000),
      rate: Number(state.rate ?? 7.5),
      years: Number(state.years ?? 10),
      compounds_per_year: Number(state.compounds_per_year ?? 12),
    };

    root.innerHTML = `
      <div class="widget-grid">
        <div class="widget-controls">
          <label class="widget-field">
            <span>Principal: <strong class="val-p">$${fmtMoney(s.principal)}</strong></span>
            <input type="range" class="inp-p" min="500" max="200000" step="500" value="${s.principal}" />
            <input type="number" class="num-p" min="0" step="100" value="${s.principal}" />
          </label>
          <label class="widget-field">
            <span>Annual Rate (%): <strong class="val-r">${s.rate}%</strong></span>
            <input type="range" class="inp-r" min="0.5" max="30" step="0.25" value="${s.rate}" />
            <input type="number" class="num-r" min="0" max="100" step="0.1" value="${s.rate}" />
          </label>
          <label class="widget-field">
            <span>Duration (Years): <strong class="val-t">${s.years} yr</strong></span>
            <input type="range" class="inp-t" min="1" max="40" step="1" value="${s.years}" />
          </label>
          <label class="widget-field">
            <span>Compounding Frequency</span>
            <select class="inp-n">
              <option value="1" ${s.compounds_per_year === 1 ? "selected" : ""}>Annually (1x)</option>
              <option value="4" ${s.compounds_per_year === 4 ? "selected" : ""}>Quarterly (4x)</option>
              <option value="12" ${s.compounds_per_year === 12 ? "selected" : ""}>Monthly (12x)</option>
              <option value="365" ${s.compounds_per_year === 365 ? "selected" : ""}>Daily (365x)</option>
            </select>
          </label>
        </div>
        <div class="widget-output">
          <div class="widget-metrics">
            <div class="w-metric"><small>Final Balance</small><strong class="out-final" data-testid="ci-final-balance">—</strong></div>
            <div class="w-metric"><small>Total Interest</small><strong class="out-interest">—</strong></div>
            <div class="w-metric"><small>Effective APY</small><strong class="out-apy">—</strong></div>
          </div>
          <svg class="widget-mini-svg" viewBox="0 0 360 120"></svg>
          <div class="widget-formula">A = P(1 + r/n)<sup>nt</sup></div>
        </div>
      </div>`;

    const calc = () => {
      const r = s.rate / 100;
      const n = Math.max(1, s.compounds_per_year);
      const amount = s.principal * Math.pow(1 + r / n, n * s.years);
      const interest = amount - s.principal;
      const apy = (Math.pow(1 + r / n, n) - 1) * 100;
      root.querySelector(".val-p").textContent = `$${fmtMoney(s.principal)}`;
      root.querySelector(".val-r").textContent = `${s.rate.toFixed(2)}%`;
      root.querySelector(".val-t").textContent = `${s.years} yr`;
      root.querySelector(".out-final").textContent = `$${fmtMoney(amount)}`;
      root.querySelector(".out-interest").textContent = `$${fmtMoney(interest)}`;
      root.querySelector(".out-apy").textContent = `${apy.toFixed(2)}%`;

      // Year-by-year stacked bar preview
      const svg = root.querySelector(".widget-mini-svg");
      const bars = Math.min(20, Math.max(2, s.years));
      const maxVal = Math.max(1, amount);
      const bw = 320 / bars;
      let g = "";
      for (let y = 1; y <= bars; y++) {
        const yr = Math.round((y / bars) * s.years) || 1;
        const tot = s.principal * Math.pow(1 + r / n, n * yr);
        const hTot = (tot / maxVal) * 94;
        const hPrin = (s.principal / maxVal) * 94;
        const x = 20 + (y - 1) * bw;
        g += `<rect x="${x + 2}" y="${108 - hTot}" width="${Math.max(4, bw - 4)}" height="${hTot}" rx="2" fill="var(--accent)" opacity="0.88"/>`;
        g += `<rect x="${x + 2}" y="${108 - hPrin}" width="${Math.max(4, bw - 4)}" height="${hPrin}" rx="2" fill="var(--sage)" opacity="0.9"/>`;
      }
      g += `<text x="20" y="118" class="chart-tick">Yr 1</text><text x="340" y="118" text-anchor="end" class="chart-tick">Yr ${s.years} (Sage = Principal, Gold = Interest)</text>`;
      svg.innerHTML = g;
    };

    const bind = (sel, key, syncSel) => {
      root.querySelector(sel).addEventListener("input", (e) => {
        s[key] = Math.max(0, Number(e.target.value) || 0);
        if (syncSel) root.querySelector(syncSel).value = s[key];
        calc();
        saveState(s);
      });
    };
    bind(".inp-p", "principal", ".num-p");
    bind(".num-p", "principal", ".inp-p");
    bind(".inp-r", "rate", ".num-r");
    bind(".num-r", "rate", ".inp-r");
    bind(".inp-t", "years");
    root.querySelector(".inp-n").addEventListener("change", (e) => {
      s.compounds_per_year = Number(e.target.value) || 12;
      calc();
      saveState(s);
    });
    calc();
  }

  // ── 2. Percentage Calculator ──────────────────────────────────────────────

  function renderPercentageCalculator(root, state, saveState) {
    const s = { value: Number(state.value ?? 250), percent: Number(state.percent ?? 15) };
    root.innerHTML = `
      <div class="widget-controls inline-row">
        <label class="widget-field"><span>Percent (%)</span><input type="number" class="inp-pct" value="${s.percent}" step="0.5"/></label>
        <label class="widget-field"><span>Base Value</span><input type="number" class="inp-val" value="${s.value}" step="1"/></label>
      </div>
      <div class="widget-metrics" style="margin-top:10px">
        <div class="w-metric"><small>${s.percent}% of Value</small><strong class="out-part">—</strong></div>
        <div class="w-metric"><small>Value + ${s.percent}%</small><strong class="out-inc">—</strong></div>
        <div class="w-metric"><small>Value - ${s.percent}%</small><strong class="out-dec">—</strong></div>
      </div>`;
    const calc = () => {
      const part = (s.percent / 100) * s.value;
      root.querySelector(".out-part").textContent = part.toFixed(2);
      root.querySelector(".out-inc").textContent = (s.value + part).toFixed(2);
      root.querySelector(".out-dec").textContent = (s.value - part).toFixed(2);
    };
    root.querySelector(".inp-pct").oninput = (e) => {
      s.percent = Number(e.target.value) || 0;
      calc();
      saveState(s);
    };
    root.querySelector(".inp-val").oninput = (e) => {
      s.value = Number(e.target.value) || 0;
      calc();
      saveState(s);
    };
    calc();
  }

  // ── 3. Unit Converter & Arithmetic & Stats & Probability ──────────────────

  function renderUnitConverter(root, state, saveState) {
    const units = {
      length: { m: 1, km: 1000, cm: 0.01, mm: 0.001, mi: 1609.344, ft: 0.3048, in: 0.0254 },
      mass: { kg: 1, g: 0.001, mg: 1e-6, lb: 0.453592, oz: 0.0283495 },
      data: { B: 1, KB: 1024, MB: 1048576, GB: 1073741824, TB: 1099511627776 },
      time: { s: 1, ms: 0.001, min: 60, hr: 3600, day: 86400 },
    };
    const s = { category: state.category || "length", value: Number(state.value ?? 10), from: state.from || "km", to: state.to || "mi" };
    const keys = Object.keys(units[s.category] || units.length);
    if (!keys.includes(s.from)) s.from = keys[0];
    if (!keys.includes(s.to)) s.to = keys[Math.min(1, keys.length - 1)];

    root.innerHTML = `
      <div class="widget-controls inline-row">
        <label class="widget-field"><span>Category</span><select class="u-cat">${Object.keys(units).map((c) => `<option value="${c}" ${c === s.category ? "selected" : ""}>${c}</option>`).join("")}</select></label>
        <label class="widget-field"><span>Value</span><input type="number" class="u-val" value="${s.value}" step="any"/></label>
        <label class="widget-field"><span>From</span><select class="u-from"></select></label>
        <label class="widget-field"><span>To</span><select class="u-to"></select></label>
      </div>
      <div class="widget-metrics" style="margin-top:10px"><div class="w-metric"><small>Converted Result</small><strong class="u-out">—</strong></div></div>`;

    const fillUnits = () => {
      const ks = Object.keys(units[s.category]);
      if (!ks.includes(s.from)) s.from = ks[0];
      if (!ks.includes(s.to)) s.to = ks[Math.min(1, ks.length - 1)];
      root.querySelector(".u-from").innerHTML = ks.map((k) => `<option value="${k}" ${k === s.from ? "selected" : ""}>${k}</option>`).join("");
      root.querySelector(".u-to").innerHTML = ks.map((k) => `<option value="${k}" ${k === s.to ? "selected" : ""}>${k}</option>`).join("");
    };
    const calc = () => {
      const m = units[s.category];
      const res = (s.value * m[s.from]) / m[s.to];
      root.querySelector(".u-out").textContent = `${Number(res.toPrecision(6))} ${s.to}`;
    };
    fillUnits();
    calc();
    root.querySelector(".u-cat").onchange = (e) => {
      s.category = e.target.value;
      fillUnits();
      calc();
      saveState(s);
    };
    root.querySelector(".u-val").oninput = (e) => {
      s.value = Number(e.target.value) || 0;
      calc();
      saveState(s);
    };
    root.querySelector(".u-from").onchange = (e) => {
      s.from = e.target.value;
      calc();
      saveState(s);
    };
    root.querySelector(".u-to").onchange = (e) => {
      s.to = e.target.value;
      calc();
      saveState(s);
    };
  }

  function renderArithmeticCalc(root, state, saveState) {
    const s = { expr: String(state.expr || "25 * (4 + 8) / 2") };
    root.innerHTML = `
      <div class="widget-controls inline-row">
        <input type="text" class="arith-inp" value="${esc(s.expr)}" placeholder="Enter math expression e.g. 2^10 - 24" style="flex:1"/>
        <div class="w-metric"><small>Result</small><strong class="arith-out">—</strong></div>
      </div>`;
    const run = () => {
      const v = safeEvalArithmetic(s.expr);
      root.querySelector(".arith-out").textContent = Number.isFinite(v) ? String(Number(v.toFixed(6))) : "Invalid";
    };
    root.querySelector(".arith-inp").oninput = (e) => {
      s.expr = e.target.value;
      run();
      saveState(s);
    };
    run();
  }

  function renderStatsCalculator(root, state, saveState) {
    const s = { text: String(state.text || "12, 18, 22, 25, 29, 34, 41") };
    root.innerHTML = `
      <label class="widget-field"><span>Dataset (comma-separated numbers)</span><input type="text" class="st-inp" value="${esc(s.text)}"/></label>
      <div class="widget-metrics" style="margin-top:10px">
        <div class="w-metric"><small>Mean</small><strong class="st-mean">—</strong></div>
        <div class="w-metric"><small>Median</small><strong class="st-med">—</strong></div>
        <div class="w-metric"><small>Std Dev (σ)</small><strong class="st-std">—</strong></div>
        <div class="w-metric"><small>Min / Max</small><strong class="st-mm">—</strong></div>
      </div>`;
    const run = () => {
      const nums = s.text
        .split(/[\s,;]+/)
        .map(Number)
        .filter((n) => Number.isFinite(n))
        .sort((a, b) => a - b);
      if (!nums.length) return;
      const mean = nums.reduce((a, b) => a + b, 0) / nums.length;
      const mid = Math.floor(nums.length / 2);
      const med = nums.length % 2 ? nums[mid] : (nums[mid - 1] + nums[mid]) / 2;
      const variance = nums.reduce((a, b) => a + (b - mean) ** 2, 0) / nums.length;
      root.querySelector(".st-mean").textContent = mean.toFixed(3);
      root.querySelector(".st-med").textContent = med.toFixed(3);
      root.querySelector(".st-std").textContent = Math.sqrt(variance).toFixed(3);
      root.querySelector(".st-mm").textContent = `${nums[0]} / ${nums[nums.length - 1]}`;
    };
    root.querySelector(".st-inp").oninput = (e) => {
      s.text = e.target.value;
      run();
      saveState(s);
    };
    run();
  }

  function renderProbabilityCalc(root, state, saveState) {
    const s = { n: Number(state.n ?? 10), k: Number(state.k ?? 3), p: Number(state.p ?? 0.5) };
    const comb = (n, k) => {
      if (k < 0 || k > n) return 0;
      let res = 1;
      for (let i = 1; i <= Math.min(k, n - k); i++) res = (res * (n - i + 1)) / i;
      return Math.round(res);
    };
    root.innerHTML = `
      <div class="widget-controls inline-row">
        <label class="widget-field"><span>n (Trials)</span><input type="number" class="pr-n" min="1" max="60" value="${s.n}"/></label>
        <label class="widget-field"><span>k (Successes)</span><input type="number" class="pr-k" min="0" max="60" value="${s.k}"/></label>
        <label class="widget-field"><span>p (Prob)</span><input type="number" class="pr-p" min="0" max="1" step="0.05" value="${s.p}"/></label>
      </div>
      <div class="widget-metrics" style="margin-top:10px">
        <div class="w-metric"><small>C(n, k)</small><strong class="pr-c">—</strong></div>
        <div class="w-metric"><small>Binomial P(X = k)</small><strong class="pr-b">—</strong></div>
      </div>`;
    const run = () => {
      const c = comb(s.n, s.k);
      const b = c * Math.pow(s.p, s.k) * Math.pow(1 - s.p, Math.max(0, s.n - s.k));
      root.querySelector(".pr-c").textContent = c.toLocaleString();
      root.querySelector(".pr-b").textContent = (b * 100).toFixed(3) + "%";
    };
    root.querySelector(".pr-n").oninput = (e) => {
      s.n = Math.max(1, Math.min(60, Number(e.target.value) || 1));
      run();
      saveState(s);
    };
    root.querySelector(".pr-k").oninput = (e) => {
      s.k = Math.max(0, Math.min(60, Number(e.target.value) || 0));
      run();
      saveState(s);
    };
    root.querySelector(".pr-p").oninput = (e) => {
      s.p = Math.max(0, Math.min(1, Number(e.target.value) || 0));
      run();
      saveState(s);
    };
    run();
  }

  // ── 4. Mathematical Curve Explorers (Wave / Exponential / Normal) ─────────

  function renderWaveExplorer(root, state, saveState, mode = "wave") {
    const s =
      mode === "normal"
        ? { p1: Number(state.mu ?? 0), p2: Number(state.sigma ?? 1), p3: Number(state.x ?? 1.2) }
        : mode === "exp"
          ? { p1: Number(state.a ?? 1), p2: Number(state.k ?? 0.6), p3: Number(state.shift ?? 0) }
          : { p1: Number(state.amplitude ?? 1), p2: Number(state.frequency ?? 1), p3: Number(state.phase ?? 0) };

    const labels =
      mode === "normal"
        ? ["Mean (μ)", "Std Dev (σ)", "Marker x"]
        : mode === "exp"
          ? ["Scale (a)", "Growth Rate (k)", "Vertical Shift"]
          : ["Amplitude (A)", "Frequency (f)", "Phase φ (rad)"];

    root.innerHTML = `
      <div class="widget-controls inline-row">
        <label class="widget-field"><span>${labels[0]}: <strong class="w-l1"></strong></span><input type="range" class="w-s1" min="${mode === "normal" ? -3 : 0.2}" max="${mode === "normal" ? 3 : 3}" step="0.1" value="${s.p1}"/></label>
        <label class="widget-field"><span>${labels[1]}: <strong class="w-l2"></strong></span><input type="range" class="w-s2" min="${mode === "normal" ? 0.3 : -1.5}" max="${mode === "normal" ? 2.5 : 3}" step="0.1" value="${s.p2}"/></label>
        <label class="widget-field"><span>${labels[2]}: <strong class="w-l3"></strong></span><input type="range" class="w-s3" min="${mode === "exp" ? -2 : -3.14}" max="${mode === "exp" ? 2 : 3.14}" step="0.1" value="${s.p3}"/></label>
      </div>
      <svg class="aria-svg-chart wave-svg" viewBox="0 0 600 200"></svg>
      <div class="widget-formula w-eq"></div>`;

    const draw = () => {
      root.querySelector(".w-l1").textContent = s.p1.toFixed(1);
      root.querySelector(".w-l2").textContent = s.p2.toFixed(1);
      root.querySelector(".w-l3").textContent = s.p3.toFixed(2);
      const svg = root.querySelector(".wave-svg");
      const ox = 36;
      const oy = mode === "normal" || mode === "exp" ? 168 : 100;
      const gw = 540;
      let path = [];
      for (let i = 0; i <= 180; i++) {
        const t = i / 180;
        const xVal = mode === "wave" ? -Math.PI * 2 + t * Math.PI * 4 : -4 + t * 8;
        let yVal = 0;
        if (mode === "normal") {
          const z = (xVal - s.p1) / Math.max(0.2, s.p2);
          yVal = (Math.exp(-0.5 * z * z) / (s.p2 * Math.sqrt(2 * Math.PI))) * 110;
        } else if (mode === "exp") {
          yVal = Math.min(145, Math.max(-20, (s.p1 * Math.exp(s.p2 * (xVal / 2)) + s.p3) * 14));
        } else {
          yVal = s.p1 * Math.sin(s.p2 * xVal + s.p3) * 24;
        }
        const px = ox + t * gw;
        const py = Math.max(10, Math.min(188, oy - yVal));
        path.push(`${i === 0 ? "M" : "L"}${px.toFixed(1)},${py.toFixed(1)}`);
      }
      let extra = `<line x1="${ox}" y1="${oy}" x2="${ox + gw}" y2="${oy}" class="diag-divider"/>`;
      extra += `<line x1="${ox + gw / 2}" y1="14" x2="${ox + gw / 2}" y2="186" class="diag-divider"/>`;
      if (mode === "normal") {
        const mx = ox + ((s.p3 + 4) / 8) * gw;
        extra += `<line x1="${mx}" y1="18" x2="${mx}" y2="176" stroke="var(--sage)" stroke-dasharray="4 3"/>`;
        root.querySelector(".w-eq").textContent = `z = ((${s.p3.toFixed(1)} - ${s.p1.toFixed(1)}) / ${s.p2.toFixed(1)}) = ${((s.p3 - s.p1) / s.p2).toFixed(2)}`;
      } else if (mode === "exp") {
        root.querySelector(".w-eq").textContent = `y = ${s.p1.toFixed(1)}·exp(${s.p2.toFixed(1)}x) + (${s.p3.toFixed(1)})`;
      } else {
        root.querySelector(".w-eq").textContent = `y(x) = ${s.p1.toFixed(1)} · sin(${s.p2.toFixed(1)}x + ${s.p3.toFixed(2)})`;
      }
      svg.innerHTML = `${extra}<path d="${path.join(" ")}" fill="none" stroke="var(--accent)" stroke-width="2.5"/>`;
    };

    root.querySelector(".w-s1").oninput = (e) => {
      s.p1 = Number(e.target.value);
      draw();
      saveState(s);
    };
    root.querySelector(".w-s2").oninput = (e) => {
      s.p2 = Number(e.target.value);
      draw();
      saveState(s);
    };
    root.querySelector(".w-s3").oninput = (e) => {
      s.p3 = Number(e.target.value);
      draw();
      saveState(s);
    };
    draw();
  }

  // ── 4b. Interactive Fourier Series Explorer (Zero-LLM Client Synthesis) ───

  function renderFourierExplorer(root, state, saveState) {
    const s = {
      waveform: ["square", "sawtooth", "triangle", "pulse"].includes(String(state.waveform || "").toLowerCase())
        ? String(state.waveform).toLowerCase()
        : "square",
      harmonics: Math.max(1, Math.min(15, Number(state.harmonics ?? 5))),
      frequency: Math.max(0.5, Math.min(3.0, Number(state.frequency ?? 1.0))),
      amplitude: Math.max(0.4, Math.min(2.5, Number(state.amplitude ?? 1.0))),
      showTarget: state.showTarget !== false,
      showFundamental: state.showFundamental !== false,
    };

    root.innerHTML = `
      <div class="widget-controls fourier-controls">
        <label class="widget-field">
          <span>Waveform</span>
          <select class="fe-wf">
            <option value="square" ${s.waveform === "square" ? "selected" : ""}>Square Wave</option>
            <option value="sawtooth" ${s.waveform === "sawtooth" ? "selected" : ""}>Sawtooth Wave</option>
            <option value="triangle" ${s.waveform === "triangle" ? "selected" : ""}>Triangle Wave</option>
            <option value="pulse" ${s.waveform === "pulse" ? "selected" : ""}>Pulse Train</option>
          </select>
        </label>
        <label class="widget-field">
          <span>Harmonics (N): <strong class="fe-n-lbl">${s.harmonics}</strong></span>
          <input type="range" class="fe-n" min="1" max="15" step="1" value="${s.harmonics}" />
        </label>
        <label class="widget-field">
          <span>Frequency (f): <strong class="fe-f-lbl">${s.frequency.toFixed(1)}</strong></span>
          <input type="range" class="fe-f" min="0.5" max="3.0" step="0.1" value="${s.frequency}" />
        </label>
        <label class="widget-field">
          <span>Amplitude (A): <strong class="fe-a-lbl">${s.amplitude.toFixed(1)}</strong></span>
          <input type="range" class="fe-a" min="0.4" max="2.5" step="0.1" value="${s.amplitude}" />
        </label>
      </div>
      <div class="fourier-toggles">
        <label class="chart-toggle-pill ${s.showTarget ? "active" : ""}">
          <input type="checkbox" class="fe-tog-target" ${s.showTarget ? "checked" : ""} /> Target Wave
        </label>
        <label class="chart-toggle-pill ${s.showFundamental ? "active" : ""}">
          <input type="checkbox" class="fe-tog-fund" ${s.showFundamental ? "checked" : ""} /> Fundamental (k = 1)
        </label>
        <span class="chart-toggle-pill active legend-static"><i class="leg-dot" style="background:var(--accent)"></i> Partial Sum S<sub>N</sub>(x)</span>
      </div>
      <svg class="aria-svg-chart fourier-svg" viewBox="0 0 640 240"></svg>
      <div class="widget-formula fe-eq"></div>`;

    const evalTarget = (wf, u, amp) => {
      if (wf === "sawtooth") return amp * ((((u / Math.PI) % 2 + 2) % 2) - 1);
      if (wf === "triangle") return amp * (2 / Math.PI) * Math.asin(Math.sin(u));
      if (wf === "pulse") return Math.sin(u) >= 0.4 ? amp : 0;
      return Math.sin(u) >= 0 ? amp : -amp;
    };

    const evalPartial = (wf, u, nMax, amp) => {
      let sum = 0;
      if (wf === "sawtooth") {
        for (let k = 1; k <= nMax; k++) {
          sum += (2 * amp / Math.PI) * ((k % 2 === 1 ? 1 : -1) * Math.sin(k * u) / k);
        }
        return -sum;
      }
      if (wf === "triangle") {
        for (let idx = 0; idx < nMax; idx++) {
          const k = 2 * idx + 1;
          const sign = idx % 2 === 0 ? 1 : -1;
          sum += (8 * amp / (Math.PI * Math.PI)) * sign * Math.sin(k * u) / (k * k);
        }
        return sum;
      }
      if (wf === "pulse") {
        const d = 0.35;
        sum = d * amp;
        for (let k = 1; k <= nMax; k++) {
          sum += (2 * amp / (k * Math.PI)) * Math.sin(k * Math.PI * d) * Math.cos(k * u - k * Math.PI * 0.5);
        }
        return sum;
      }
      // square (odd harmonics k = 1, 3, 5, ...)
      for (let idx = 0; idx < nMax; idx++) {
        const k = 2 * idx + 1;
        sum += (4 * amp / Math.PI) * (Math.sin(k * u) / k);
      }
      return sum;
    };

    const draw = () => {
      root.querySelector(".fe-n-lbl").textContent = String(s.harmonics);
      root.querySelector(".fe-f-lbl").textContent = s.frequency.toFixed(1);
      root.querySelector(".fe-a-lbl").textContent = s.amplitude.toFixed(1);
      root.querySelector(".fe-tog-target").closest("label").classList.toggle("active", s.showTarget);
      root.querySelector(".fe-tog-fund").closest("label").classList.toggle("active", s.showFundamental);

      const svg = root.querySelector(".fourier-svg");
      const ox = 40;
      const oy = 120;
      const gw = 576;
      const gh = 190;
      const scaleY = gh / 6.0; // headroom for Gibbs overshoot
      const xMin = -Math.PI;
      const xMax = Math.PI;
      const N = 320;

      const toX = (x) => ox + ((x - xMin) / (xMax - xMin)) * gw;
      const toY = (y) => Math.max(12, Math.min(228, oy - y * scaleY));

      let targetPath = [];
      let prevT = null;
      let fundPath = [];
      let sumPath = [];
      for (let i = 0; i <= N; i++) {
        const x = xMin + (i / N) * (xMax - xMin);
        const u = s.frequency * x;
        const px = toX(x);

        if (s.showTarget) {
          const yt = evalTarget(s.waveform, u, s.amplitude);
          const breakJump = prevT !== null && Math.abs(yt - prevT) > s.amplitude * 0.9;
          targetPath.push(`${i === 0 || breakJump ? "M" : "L"}${px.toFixed(1)},${toY(yt).toFixed(1)}`);
          prevT = yt;
        }
        if (s.showFundamental) {
          const yf = evalPartial(s.waveform, u, 1, s.amplitude);
          fundPath.push(`${i === 0 ? "M" : "L"}${px.toFixed(1)},${toY(yf).toFixed(1)}`);
        }
        const ys = evalPartial(s.waveform, u, s.harmonics, s.amplitude);
        sumPath.push(`${i === 0 ? "M" : "L"}${px.toFixed(1)},${toY(ys).toFixed(1)}`);
      }

      const gridLines = [-2, -1, 0, 1, 2]
        .map((gv) => `<line x1="${ox}" y1="${toY(gv).toFixed(1)}" x2="${ox + gw}" y2="${toY(gv).toFixed(1)}" class="${gv === 0 ? "diag-axis" : "diag-grid"}"/>`)
        .join("");
      const xAxisZero = `<line x1="${toX(0).toFixed(1)}" y1="16" x2="${toX(0).toFixed(1)}" y2="224" class="diag-axis"/>`;
      const ticks = `
        <text x="${ox + 2}" y="236" class="chart-tick">-π</text>
        <text x="${toX(0) - 4}" y="236" class="chart-tick">0</text>
        <text x="${ox + gw - 14}" y="236" class="chart-tick">+π</text>
      `;

      svg.innerHTML =
        gridLines +
        xAxisZero +
        ticks +
        (s.showTarget ? `<path d="${targetPath.join(" ")}" fill="none" stroke="var(--sage)" stroke-width="1.8" stroke-dasharray="5 3" opacity="0.9"/>` : "") +
        (s.showFundamental ? `<path d="${fundPath.join(" ")}" fill="none" stroke="#6DA6B8" stroke-width="1.6" opacity="0.8"/>` : "") +
        `<path d="${sumPath.join(" ")}" fill="none" stroke="var(--accent)" stroke-width="2.5"/>`;

      const termsText = s.waveform === "sawtooth"
        ? `S_${s.harmonics}(x) = -(2A/π) ∑_{k=1..${s.harmonics}} ((-1)^k / k) sin(k·${s.frequency.toFixed(1)}x)`
        : s.waveform === "triangle"
          ? `S_${s.harmonics}(x) = (8A/π²) ∑_{m=0..${s.harmonics - 1}} ((-1)^m / (2m+1)²) sin((2m+1)·${s.frequency.toFixed(1)}x)`
          : `S_${s.harmonics}(x) = (4A/π) ∑_{m=0..${s.harmonics - 1}} sin((2m+1)·${s.frequency.toFixed(1)}x) / (2m+1)  [Gibbs overshoot at jumps]`;
      root.querySelector(".fe-eq").textContent = termsText;
      saveState(s);
    };

    root.querySelector(".fe-wf").onchange = (e) => { s.waveform = e.target.value; draw(); };
    root.querySelector(".fe-n").oninput = (e) => { s.harmonics = Number(e.target.value); draw(); };
    root.querySelector(".fe-f").oninput = (e) => { s.frequency = Number(e.target.value); draw(); };
    root.querySelector(".fe-a").oninput = (e) => { s.amplitude = Number(e.target.value); draw(); };
    root.querySelector(".fe-tog-target").onchange = (e) => { s.showTarget = e.target.checked; draw(); };
    root.querySelector(".fe-tog-fund").onchange = (e) => { s.showFundamental = e.target.checked; draw(); };
    draw();
  }

  // ── 5. Interactive Binary Search Stepper ──────────────────────────────────

  function renderBinarySearchDemo(root, state, saveState) {
    const arr = Array.isArray(state.array) && state.array.length ? [...state.array].sort((a, b) => a - b) : [10, 20, 30, 40, 50, 60, 70, 80, 90];
    let target = Number(state.target ?? 40);

    function computeSteps() {
      const steps = [];
      let lo = 0;
      let hi = arr.length - 1;
      while (lo <= hi) {
        const mid = Math.floor((lo + hi) / 2);
        const found = arr[mid] === target;
        steps.push({
          lo,
          mid,
          hi,
          found,
          note: found
            ? `Found target ${target} at index ${mid}!`
            : arr[mid] < target
              ? `arr[${mid}] = ${arr[mid]} < ${target} → move low = ${mid + 1}`
              : `arr[${mid}] = ${arr[mid]} > ${target} → move high = ${mid - 1}`,
        });
        if (found) break;
        if (arr[mid] < target) lo = mid + 1;
        else hi = mid - 1;
      }
      if (!steps.length || !steps[steps.length - 1].found) {
        steps.push({ lo, mid: -1, hi, found: false, note: `Target ${target} not in array.` });
      }
      return steps;
    }

    let steps = computeSteps();
    let idx = Math.min(Number(state.stepIdx ?? 0), steps.length - 1);
    let timer = null;

    root.innerHTML = `
      <div class="widget-controls inline-row">
        <label class="widget-field"><span>Target Value</span><input type="number" class="bs-target" value="${target}"/></label>
        <div class="widget-btns">
          <button type="button" class="tiny-btn bs-prev">Prev</button>
          <button type="button" class="tiny-btn primary bs-step">Step</button>
          <button type="button" class="tiny-btn bs-play">Auto</button>
          <button type="button" class="tiny-btn bs-reset">Reset</button>
        </div>
      </div>
      <div class="algo-cells bs-cells"></div>
      <div class="algo-trace bs-trace"></div>`;

    const draw = () => {
      const st = steps[Math.max(0, Math.min(idx, steps.length - 1))];
      root.querySelector(".bs-cells").innerHTML = arr
        .map((v, i) => {
          const outRange = i < st.lo || i > st.hi;
          const isMid = i === st.mid;
          const tags = [i === st.lo ? "L" : "", i === st.mid ? "M" : "", i === st.hi ? "H" : ""].filter(Boolean).join(",");
          const cls = st.found && isMid ? "algo-cell found" : isMid ? "algo-cell mid" : outRange ? "algo-cell dim" : "algo-cell";
          return `<div class="${cls}"><div class="algo-val">${v}</div><div class="algo-idx">[${i}] ${tags ? `<b>${tags}</b>` : ""}</div></div>`;
        })
        .join("");
      root.querySelector(".bs-trace").textContent = `Step ${idx + 1}/${steps.length}: ${st.note}`;
      saveState({ array: arr, target, stepIdx: idx });
    };

    root.querySelector(".bs-target").onchange = (e) => {
      target = Number(e.target.value);
      steps = computeSteps();
      idx = 0;
      draw();
    };
    root.querySelector(".bs-step").onclick = () => {
      if (idx < steps.length - 1) idx++;
      draw();
    };
    root.querySelector(".bs-prev").onclick = () => {
      if (idx > 0) idx--;
      draw();
    };
    root.querySelector(".bs-reset").onclick = () => {
      if (timer) clearInterval(timer);
      idx = 0;
      draw();
    };
    root.querySelector(".bs-play").onclick = () => {
      if (timer) {
        clearInterval(timer);
        timer = null;
        return;
      }
      timer = setInterval(() => {
        if (idx < steps.length - 1) {
          idx++;
          draw();
        } else {
          clearInterval(timer);
          timer = null;
        }
      }, 900);
    };
    draw();
  }

  // ── 6. Interactive Sorting Demo (Insertion & Bubble Sort) ─────────────────

  function renderSortingDemo(root, state, saveState) {
    const baseArr = Array.isArray(state.array) && state.array.length ? state.array.map(Number) : [42, 17, 65, 23, 8, 51, 30];
    let algo = state.algorithm === "bubble" ? "bubble" : "insertion";

    function buildFrames(algorithm) {
      const a = [...baseArr];
      const frames = [{ arr: [...a], hi: -1, cmp: -1, sorted: [], note: `Initial array: [${a.join(", ")}]` }];
      if (algorithm === "bubble") {
        for (let i = 0; i < a.length; i++) {
          for (let j = 0; j < a.length - i - 1; j++) {
            frames.push({ arr: [...a], hi: j, cmp: j + 1, sorted: [], note: `Compare ${a[j]} and ${a[j + 1]}` });
            if (a[j] > a[j + 1]) {
              [a[j], a[j + 1]] = [a[j + 1], a[j]];
              frames.push({ arr: [...a], hi: j + 1, cmp: j, sorted: [], note: `Swapped → [${a.join(", ")}]` });
            }
          }
        }
      } else {
        for (let i = 1; i < a.length; i++) {
          const key = a[i];
          let j = i - 1;
          frames.push({ arr: [...a], hi: i, cmp: j, sorted: Array.from({ length: i }, (_, k) => k), note: `Insert key = ${key}` });
          while (j >= 0 && a[j] > key) {
            a[j + 1] = a[j];
            frames.push({ arr: [...a], hi: j, cmp: j + 1, sorted: [], note: `Shift ${a[j]} right` });
            j--;
          }
          a[j + 1] = key;
          frames.push({ arr: [...a], hi: j + 1, cmp: -1, sorted: Array.from({ length: i + 1 }, (_, k) => k), note: `Placed ${key} at index ${j + 1}` });
        }
      }
      frames.push({ arr: [...a], hi: -1, cmp: -1, sorted: a.map((_, i) => i), note: `Sorted: [${a.join(", ")}]` });
      return frames;
    }

    let frames = buildFrames(algo);
    let idx = Math.min(Number(state.stepIdx ?? 0), frames.length - 1);
    let timer = null;

    root.innerHTML = `
      <div class="widget-controls inline-row">
        <select class="srt-algo">
          <option value="insertion" ${algo === "insertion" ? "selected" : ""}>Insertion Sort</option>
          <option value="bubble" ${algo === "bubble" ? "selected" : ""}>Bubble Sort</option>
        </select>
        <div class="widget-btns">
          <button type="button" class="tiny-btn srt-prev">Prev</button>
          <button type="button" class="tiny-btn primary srt-step">Step</button>
          <button type="button" class="tiny-btn srt-play">Auto</button>
          <button type="button" class="tiny-btn srt-reset">Reset</button>
        </div>
      </div>
      <div class="sort-bars"></div>
      <div class="algo-trace srt-trace"></div>`;

    const draw = () => {
      const fr = frames[Math.max(0, Math.min(idx, frames.length - 1))];
      const mx = Math.max(1, ...fr.arr);
      root.querySelector(".sort-bars").innerHTML = fr.arr
        .map((v, i) => {
          const h = Math.round((v / mx) * 100);
          const cls = i === fr.hi ? "sort-bar active" : i === fr.cmp ? "sort-bar cmp" : fr.sorted.includes(i) ? "sort-bar sorted" : "sort-bar";
          return `<div class="sort-col"><div class="${cls}" style="height:${Math.max(18, h)}px"><span>${v}</span></div></div>`;
        })
        .join("");
      root.querySelector(".srt-trace").textContent = `Step ${idx + 1}/${frames.length}: ${fr.note}`;
      saveState({ algorithm: algo, array: baseArr, stepIdx: idx });
    };

    root.querySelector(".srt-algo").onchange = (e) => {
      algo = e.target.value;
      frames = buildFrames(algo);
      idx = 0;
      draw();
    };
    root.querySelector(".srt-step").onclick = () => {
      if (idx < frames.length - 1) idx++;
      draw();
    };
    root.querySelector(".srt-prev").onclick = () => {
      if (idx > 0) idx--;
      draw();
    };
    root.querySelector(".srt-reset").onclick = () => {
      if (timer) clearInterval(timer);
      idx = 0;
      draw();
    };
    root.querySelector(".srt-play").onclick = () => {
      if (timer) {
        clearInterval(timer);
        timer = null;
        return;
      }
      timer = setInterval(() => {
        if (idx < frames.length - 1) {
          idx++;
          draw();
        } else {
          clearInterval(timer);
          timer = null;
        }
      }, 650);
    };
    draw();
  }

  // ── 7. Interactive Stack / Queue Simulator ────────────────────────────────

  function renderStackQueueDemo(root, state, saveState) {
    const mode = state.mode === "queue" ? "queue" : "stack";
    let items = Array.isArray(state.items) ? [...state.items] : [10, 25, 40];
    root.innerHTML = `
      <div class="widget-controls inline-row">
        <input type="text" class="sq-inp" placeholder="Value" value="55" style="width:90px"/>
        <button type="button" class="tiny-btn primary sq-push">${mode === "queue" ? "Enqueue" : "Push"}</button>
        <button type="button" class="tiny-btn sq-pop">${mode === "queue" ? "Dequeue" : "Pop"}</button>
      </div>
      <div class="algo-cells sq-cells"></div>
      <div class="algo-trace sq-trace"></div>`;
    const draw = (msg = "") => {
      root.querySelector(".sq-cells").innerHTML = items.length
        ? items.map((v, i) => `<div class="algo-cell ${i === (mode === "queue" ? 0 : items.length - 1) ? "mid" : ""}"><div class="algo-val">${esc(v)}</div><div class="algo-idx">[${i}]</div></div>`).join("")
        : `<span class="canvas-sub">Empty ${mode}</span>`;
      root.querySelector(".sq-trace").textContent = msg || `${mode.toUpperCase()} size: ${items.length}`;
      saveState({ mode, items });
    };
    root.querySelector(".sq-push").onclick = () => {
      const v = root.querySelector(".sq-inp").value.trim() || String(Math.floor(Math.random() * 90) + 10);
      if (items.length < 10) items.push(v);
      draw(`Inserted '${v}'`);
    };
    root.querySelector(".sq-pop").onclick = () => {
      if (!items.length) return draw("Underflow: structure is empty.");
      const removed = mode === "queue" ? items.shift() : items.pop();
      draw(`Removed '${removed}'`);
    };
    draw();
  }

  // ── 8. Interactive Tree Traversal Demo ────────────────────────────────────

  function renderTreeTraversalDemo(root, state, saveState) {
    const order = ["50", "30", "20", "40", "70", "60", "80"];
    let idx = Number(state.idx ?? 0);
    root.innerHTML = `
      <div class="widget-controls inline-row">
        <span class="canvas-sub">Pre-Order BST Sequence</span>
        <button type="button" class="tiny-btn primary tt-step">Next Visit</button>
        <button type="button" class="tiny-btn tt-reset">Reset</button>
      </div>
      <div class="algo-cells tt-cells"></div>`;
    const draw = () => {
      root.querySelector(".tt-cells").innerHTML = order
        .map((v, i) => `<div class="algo-cell ${i === idx ? "mid" : i < idx ? "found" : ""}"><div class="algo-val">${v}</div><div class="algo-idx">#${i + 1}</div></div>`)
        .join("");
      saveState({ idx });
    };
    root.querySelector(".tt-step").onclick = () => {
      if (idx < order.length - 1) idx++;
      draw();
    };
    root.querySelector(".tt-reset").onclick = () => {
      idx = 0;
      draw();
    };
    draw();
  }

  const REGISTRY = {
    compound_interest: renderCompoundInterest,
    percentage_calculator: renderPercentageCalculator,
    unit_converter: renderUnitConverter,
    arithmetic_calculator: renderArithmeticCalc,
    statistics_calculator: renderStatsCalculator,
    probability_calculator: renderProbabilityCalc,
    wave_explorer: (r, st, sv) => renderWaveExplorer(r, st, sv, "wave"),
    fourier_explorer: renderFourierExplorer,
    function_explorer: (r, st, sv) => renderWaveExplorer(r, st, sv, "wave"),
    exponential_explorer: (r, st, sv) => renderWaveExplorer(r, st, sv, "exp"),
    normal_explorer: (r, st, sv) => renderWaveExplorer(r, st, sv, "normal"),
    binary_search_demo: renderBinarySearchDemo,
    sorting_demo: renderSortingDemo,
    stack_queue_demo: renderStackQueueDemo,
    tree_traversal_demo: renderTreeTraversalDemo,
  };

  window.AriaCanvasWidgets = {
    renderWidget(container, template, params = {}, savedState = null, onSaveState = null) {
      if (!container) return;
      const key = String(template || "").toLowerCase();
      const fn = REGISTRY[key];
      if (!fn) {
        container.innerHTML = `<div class="canvas-fallback">Unsupported widget template: ${esc(template)}</div>`;
        return;
      }
      container.innerHTML = "";
      const head = document.createElement("div");
      head.className = "canvas-card-head";
      head.innerHTML = `<strong>${esc((params.title || key.replace(/_/g, " ")).toUpperCase())}</strong><span class="canvas-badge">Interactive • Local Zero-Latency</span>`;
      const body = document.createElement("div");
      body.className = "widget-body";
      container.appendChild(head);
      container.appendChild(body);
      const merged = { ...(params || {}), ...(savedState && typeof savedState === "object" ? savedState : {}) };
      const emitSave = typeof onSaveState === "function" ? onSaveState : () => {};
      fn(body, merged, emitSave);
    },
  };
})();

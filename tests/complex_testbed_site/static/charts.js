/* Interactive SVG & HTML5 Canvas Telemetry Visualizations for AetherGrid Console */

window.AetherCharts = {
  renderOverviewChart(canvas, series) {
    if (!canvas || !series || !series.labels) return;
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 620;
    const h = 230;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const pad = { l: 42, r: 18, t: 18, b: 28 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;
    const rps = series.rps || [];
    const p99 = series.p99 || [];
    const maxV = Math.max(100, ...rps, ...p99);

    ctx.clearRect(0, 0, w, h);

    // Subtle horizontal grid
    ctx.strokeStyle = "rgba(148,163,184,0.16)";
    ctx.lineWidth = 1;
    ctx.font = "11px Consolas, monospace";
    ctx.fillStyle = "#94a3b8";
    for (let g = 0; g <= 4; g++) {
      const gy = pad.t + (ph * g) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.l, gy);
      ctx.lineTo(w - pad.r, gy);
      ctx.stroke();
      const val = Math.round(maxV * (1 - g / 4));
      ctx.fillText(String(val), 6, gy + 4);
    }

    const toXY = (arr) =>
      arr.map((v, idx) => [
        pad.l + (arr.length > 1 ? (pw * idx) / (arr.length - 1) : pw / 2),
        pad.t + ph - (ph * Math.max(0, v)) / maxV,
      ]);

    const rpsPts = toXY(rps);
    const p99Pts = toXY(p99);

    // Gradient area fill for RPS
    if (rpsPts.length) {
      const grad = ctx.createLinearGradient(0, pad.t, 0, h - pad.b);
      grad.addColorStop(0, "rgba(6, 182, 212, 0.34)");
      grad.addColorStop(1, "rgba(6, 182, 212, 0.0)");
      ctx.beginPath();
      ctx.moveTo(rpsPts[0][0], h - pad.b);
      rpsPts.forEach(([x, y]) => ctx.lineTo(x, y));
      ctx.lineTo(rpsPts[rpsPts.length - 1][0], h - pad.b);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      ctx.beginPath();
      rpsPts.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      ctx.strokeStyle = "#06b6d4";
      ctx.lineWidth = 2.5;
      ctx.stroke();
    }

    // P99 latency curve
    if (p99Pts.length) {
      ctx.beginPath();
      p99Pts.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      ctx.strokeStyle = "#6366f1";
      ctx.lineWidth = 2.5;
      ctx.stroke();
    }

    // Dots + X axis labels
    series.labels.forEach((lbl, idx) => {
      const [rx, ry] = rpsPts[idx] || [0, 0];
      const [px, py] = p99Pts[idx] || [0, 0];
      ctx.fillStyle = "#06b6d4";
      ctx.beginPath(); ctx.arc(rx, ry, 3.5, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#6366f1";
      ctx.beginPath(); ctx.arc(px, py, 3.5, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#94a3b8";
      ctx.fillText(lbl, rx - 14, h - 8);
    });
  },

  renderSparkline(points, color) {
    const pts = (points && points.length ? points : [20, 25, 22, 28]).map((v, i, arr) => {
      const x = (i / Math.max(1, arr.length - 1)) * 78 + 2;
      const y = 24 - (Math.min(100, Math.max(0, v)) / 100) * 20;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    return `<svg width="82" height="26" viewBox="0 0 82 26" aria-hidden="true"><polyline fill="none" stroke="${color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="${pts.join(" ")}" /></svg>`;
  },

  renderGaugeRing(pct, color) {
    const r = 18;
    const c = 2 * Math.PI * r;
    const clamped = Math.min(100, Math.max(0, Number(pct) || 0));
    const dashOffset = c * (1 - clamped / 100);
    return `
      <svg class="gauge-ring" width="48" height="48" viewBox="0 0 48 48" aria-hidden="true">
        <circle cx="24" cy="24" r="${r}" fill="none" stroke="rgba(148,163,184,0.2)" stroke-width="4.5" />
        <circle cx="24" cy="24" r="${r}" fill="none" stroke="${color}" stroke-width="4.5"
          stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${dashOffset.toFixed(1)}"
          stroke-linecap="round" transform="rotate(-90 24 24)" />
      </svg>`;
  },

  renderFinOpsDonut(budgets) {
    const total = Math.max(1, (budgets || []).reduce((acc, b) => acc + Number(b.spend || 0), 0));
    const r = 56;
    const c = 2 * Math.PI * r;
    let offset = 0;
    const segs = (budgets || []).map((b) => {
      const frac = Number(b.spend || 0) / total;
      const len = c * frac;
      const el = `<circle cx="76" cy="76" r="${r}" fill="none" stroke="${b.color}" stroke-width="18"
        stroke-dasharray="${len.toFixed(2)} ${(c - len).toFixed(2)}"
        stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 76 76)" />`;
      offset += len;
      return el;
    });
    return `
      <svg width="152" height="152" viewBox="0 0 152 152" role="img" aria-label="Monthly cloud spend breakdown">
        ${segs.join("")}
        <text x="76" y="72" text-anchor="middle" fill="currentColor" font-size="11" opacity="0.7">Gross Burn</text>
        <text x="76" y="90" text-anchor="middle" fill="currentColor" font-size="15" font-weight="700">$${Math.round(total).toLocaleString()}</text>
      </svg>`;
  },
};

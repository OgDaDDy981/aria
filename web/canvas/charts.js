/* ARIA Canvas — Deterministic Native SVG Chart & Mathematical Graph Renderer (v6.0) */
"use strict";

(() => {
  const PALETTE = ["#C8AA76", "#8DA18D", "#6DA6B8", "#D4A359", "#B88EA8", "#92B47D", "#DF7A7A", "#9FA8B2"];
  const esc = (s) => (window.AriaMarkdown?.escapeHtml ? window.AriaMarkdown.escapeHtml(s) : String(s ?? ""));

  function niceTicks(minVal, maxVal, count = 5) {
    if (!Number.isFinite(minVal) || !Number.isFinite(maxVal)) return [0, 1];
    if (minVal === maxVal) return [minVal - 1, minVal, minVal + 1];
    const span = maxVal - minVal;
    const rawStep = span / Math.max(2, count);
    const pow10 = Math.pow(10, Math.floor(Math.log10(rawStep)));
    const err = rawStep / pow10;
    const factor = err >= 7.5 ? 10 : err >= 3.5 ? 5 : err >= 1.5 ? 2 : 1;
    const step = factor * pow10;
    const first = Math.ceil(minVal / step) * step;
    const ticks = [];
    for (let v = first; v <= maxVal + step * 1e-6; v += step) {
      ticks.push(Number(v.toFixed(6)));
    }
    return ticks.length ? ticks : [minVal, maxVal];
  }

  function fmtNum(v) {
    if (Math.abs(v) >= 1000 || (Math.abs(v) > 0 && Math.abs(v) < 0.01)) return v.toPrecision(3);
    return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(2)));
  }

  function downloadBlob(blob, filename) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }

  function exportSvgAsPng(svgEl, filename) {
    const xml = new XMLSerializer().serializeToString(svgEl);
    const img = new Image();
    const svgBlob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(svgBlob);
    img.onload = () => {
      const c = document.createElement("canvas");
      c.width = 1280;
      c.height = 680;
      const ctx = c.getContext("2d");
      const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg-surface").trim() || "#1A1D1A";
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, c.width, c.height);
      ctx.drawImage(img, 0, 0, c.width, c.height);
      c.toBlob((png) => {
        if (png) downloadBlob(png, filename);
        URL.revokeObjectURL(url);
      }, "image/png");
    };
    img.src = url;
  }

  function openExpandModal(title, svgEl, legendHtml) {
    if (!svgEl) return;
    document.querySelector(".chart-expand-overlay")?.remove();
    const overlay = document.createElement("div");
    overlay.className = "chart-expand-overlay";
    const clone = svgEl.cloneNode(true);
    clone.style.maxHeight = "72vh";
    clone.style.width = "100%";
    overlay.innerHTML = `
      <div class="chart-expand-card" role="dialog" aria-modal="true" aria-label="${esc(title || "Expanded Chart")}">
        <div class="canvas-card-head">
          <strong>${esc(title || "Expanded Visualization")}</strong>
          <button type="button" class="tiny-btn chart-expand-close">Close (Esc)</button>
        </div>
        <div class="chart-expand-body"></div>
        ${legendHtml ? `<div class="canvas-legend">${legendHtml}</div>` : ""}
      </div>`;
    overlay.querySelector(".chart-expand-body").appendChild(clone);
    const close = () => {
      document.removeEventListener("keydown", onEsc);
      overlay.remove();
    };
    const onEsc = (ev) => { if (ev.key === "Escape") close(); };
    document.addEventListener("keydown", onEsc);
    overlay.querySelector(".chart-expand-close").onclick = close;
    overlay.onclick = (ev) => { if (ev.target === overlay) close(); };
    document.body.appendChild(overlay);
  }

  function attachExportHeader(container, title, subtitle, getDataCsv, getSvgEl, onReset = null, onExpand = null) {
    const head = document.createElement("div");
    head.className = "canvas-card-head";
    head.innerHTML = `
      <div>
        <strong>${esc(title || "Visualization")}</strong>
        ${subtitle ? `<div class="canvas-sub">${esc(subtitle)}</div>` : ""}
      </div>
      <div class="canvas-actions">
        ${onReset ? `<button type="button" class="tiny-btn act-reset" title="Reset view & show all series">Reset View</button>` : ""}
        ${onExpand ? `<button type="button" class="tiny-btn act-expand" title="Expand visualization">Expand</button>` : ""}
        <button type="button" class="tiny-btn act-csv">Copy Data</button>
        <button type="button" class="tiny-btn act-svg">SVG</button>
        <button type="button" class="tiny-btn act-png">PNG</button>
      </div>`;
    if (onReset) head.querySelector(".act-reset").onclick = onReset;
    if (onExpand) head.querySelector(".act-expand").onclick = onExpand;
    head.querySelector(".act-csv").onclick = () => {
      navigator.clipboard?.writeText(getDataCsv());
      head.querySelector(".act-csv").textContent = "Copied";
      setTimeout(() => (head.querySelector(".act-csv").textContent = "Copy Data"), 1300);
    };
    head.querySelector(".act-svg").onclick = () => {
      const svgEl = getSvgEl();
      if (svgEl) downloadBlob(new Blob([svgEl.outerHTML], { type: "image/svg+xml" }), "aria_chart.svg");
    };
    head.querySelector(".act-png").onclick = () => {
      const svgEl = getSvgEl();
      if (svgEl) exportSvgAsPng(svgEl, "aria_chart.png");
    };
    container.appendChild(head);
  }

  function renderXYPlot(container, type, data) {
    const W = 640;
    const H = 310;
    const M = { top: 22, right: 24, bottom: 44, left: 54 };
    const pw = W - M.left - M.right;
    const ph = H - M.top - M.bottom;

    const series = (data.series || []).slice(0, 8);
    const labels = data.labels || [];
    const allPts = [];

    series.forEach((s) => {
      const arr = s.points || s.values || [];
      arr.forEach((p, idx) => {
        if (p === null || p === undefined) return;
        const x = typeof p === "object" ? Number(p.x) : idx;
        const y = typeof p === "object" ? p.y : Number(p);
        if (y !== null && y !== undefined && Number.isFinite(Number(y)) && Number.isFinite(x)) {
          allPts.push({ x, y: Number(y) });
        }
      });
    });

    if (!allPts.length) {
      container.innerHTML = `<div class="empty-hint">No valid numerical coordinates to plot.</div>`;
      return;
    }

    let baseXMin = data.x_min != null ? Number(data.x_min) : Math.min(...allPts.map((p) => p.x));
    let baseXMax = data.x_max != null ? Number(data.x_max) : Math.max(...allPts.map((p) => p.x));
    if (baseXMin === baseXMax) { baseXMin -= 1; baseXMax += 1; }
    let xMin = baseXMin;
    let xMax = baseXMax;
    const hiddenSeries = new Set();

    const calcYRange = () => {
      const activePts = [];
      series.forEach((s, si) => {
        if (hiddenSeries.has(si)) return;
        (s.points || s.values || []).forEach((p, idx) => {
          if (p === null || p === undefined) return;
          const x = typeof p === "object" ? Number(p.x) : idx;
          const y = typeof p === "object" ? p.y : Number(p);
          if (y !== null && y !== undefined && Number.isFinite(Number(y)) && x >= xMin - 1e-6 && x <= xMax + 1e-6) {
            activePts.push(Number(y));
          }
        });
      });
      const srcY = activePts.length ? activePts : allPts.map((p) => p.y);
      let yLo = Math.min(...srcY);
      let yHi = Math.max(...srcY);
      if (type === "bar_chart" || type === "histogram") yLo = Math.min(0, yLo);
      if (yLo === yHi) { yLo -= 1; yHi += 1; }
      const yPad = (yHi - yLo) * 0.08;
      yLo -= (type === "bar_chart" || type === "histogram") && yLo === 0 ? 0 : yPad;
      yHi += yPad;
      return [yLo, yHi];
    };

    const subtitle = data.illustrative
      ? "Illustrative example data"
      : data.source_note || (type === "math_graph" ? `Domain [${fmtNum(baseXMin)}, ${fmtNum(baseXMax)}] • ${allPts.length} deterministic points` : "");

    const csvBuilder = () => {
      const rows = ["series,x,y"];
      series.forEach((s) => {
        (s.points || s.values || []).forEach((p, i) => {
          const x = typeof p === "object" ? p.x : (labels[i] ?? i);
          const y = typeof p === "object" ? p.y : p;
          rows.push(`"${s.label || s.name || "Series"}",${x},${y}`);
        });
      });
      return rows.join("\n");
    };

    let svgEl = null;
    let legEl = null;
    let redraw = () => {};

    attachExportHeader(
      container,
      data.title,
      subtitle,
      csvBuilder,
      () => svgEl,
      () => {
        hiddenSeries.clear();
        xMin = baseXMin;
        xMax = baseXMax;
        redraw();
      },
      () => openExpandModal(data.title, svgEl, legEl ? legEl.innerHTML : "")
    );

    const ns = "http://www.w3.org/2000/svg";
    svgEl = document.createElementNS(ns, "svg");
    svgEl.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svgEl.setAttribute("class", "aria-svg-chart");
    svgEl.setAttribute("role", "img");
    svgEl.setAttribute("aria-label", data.title || "Chart");

    const tip = document.createElement("div");
    tip.className = "canvas-tooltip hidden";
    container.appendChild(svgEl);
    container.appendChild(tip);

    if (series.length) {
      legEl = document.createElement("div");
      legEl.className = "canvas-legend";
      container.appendChild(legEl);
    }

    redraw = () => {
      const [yMin, yMax] = calcYRange();
      const sx = (x) => M.left + ((x - xMin) / (xMax - xMin)) * pw;
      const sy = (y) => M.top + ph - ((y - yMin) / (yMax - yMin)) * ph;

      const yTicks = niceTicks(yMin, yMax, 5);
      const xTicks = (type === "bar_chart" || type === "histogram") && labels.length
        ? labels.map((_, i) => i)
        : niceTicks(xMin, xMax, 6);

      let g = "";
      for (const yt of yTicks) {
        const py = sy(yt);
        g += `<line x1="${M.left}" y1="${py.toFixed(1)}" x2="${W - M.right}" y2="${py.toFixed(1)}" class="chart-grid"/>`;
        g += `<text x="${M.left - 8}" y="${(py + 3.5).toFixed(1)}" text-anchor="end" class="chart-tick">${esc(fmtNum(yt))}</text>`;
      }

      if (yMin < 0 && yMax > 0) {
        const zy = sy(0);
        g += `<line x1="${M.left}" y1="${zy.toFixed(1)}" x2="${W - M.right}" y2="${zy.toFixed(1)}" class="chart-zero-axis"/>`;
      }
      if (xMin < 0 && xMax > 0 && type !== "bar_chart") {
        const zx = sx(0);
        g += `<line x1="${zx.toFixed(1)}" y1="${M.top}" x2="${zx.toFixed(1)}" y2="${H - M.bottom}" class="chart-zero-axis"/>`;
      }

      if (type === "bar_chart" && labels.length) {
        const slotW = pw / labels.length;
        const maxChars = Math.max(10, Math.min(24, Math.floor((slotW - 10) / 6.2)));
        labels.forEach((lbl, idx) => {
          const px = M.left + (idx + 0.5) * slotW;
          const sLbl = String(lbl);
          const shown = sLbl.length > maxChars ? sLbl.slice(0, maxChars - 1) + "…" : sLbl;
          g += `<text x="${px.toFixed(1)}" y="${H - M.bottom + 15}" text-anchor="middle" class="chart-tick">${esc(shown)}</text>`;
        });
      } else {
        for (const xt of xTicks) {
          const px = sx(xt);
          g += `<line x1="${px.toFixed(1)}" y1="${M.top}" x2="${px.toFixed(1)}" y2="${H - M.bottom}" class="chart-grid"/>`;
          g += `<text x="${px.toFixed(1)}" y="${H - M.bottom + 15}" text-anchor="middle" class="chart-tick">${esc(fmtNum(xt))}</text>`;
        }
      }

      g += `<line x1="${M.left}" y1="${M.top}" x2="${M.left}" y2="${H - M.bottom}" class="chart-axis"/>`;
      g += `<line x1="${M.left}" y1="${H - M.bottom}" x2="${W - M.right}" y2="${H - M.bottom}" class="chart-axis"/>`;
      if (data.x_label) g += `<text x="${M.left + pw / 2}" y="${H - 6}" text-anchor="middle" class="chart-axis-lbl">${esc(data.x_label)}${data.x_unit ? " (" + esc(data.x_unit) + ")" : ""}</text>`;
      if (data.y_label) g += `<text x="14" y="${M.top + ph / 2}" text-anchor="middle" transform="rotate(-90 14 ${M.top + ph / 2})" class="chart-axis-lbl">${esc(data.y_label)}${data.y_unit || data.unit ? " (" + esc(data.y_unit || data.unit) + ")" : ""}</text>`;

      if (type === "bar_chart" || type === "histogram") {
        const visibleIdx = series.map((_, i) => i).filter((i) => !hiddenSeries.has(i));
        const nCats = Math.max(labels.length, ...series.map((s) => (s.values || []).length));
        const slotW = pw / Math.max(1, nCats);
        const barW = Math.max(8, (slotW * 0.72) / Math.max(1, visibleIdx.length));
        visibleIdx.forEach((si, vPos) => {
          const s = series[si];
          const col = PALETTE[si % PALETTE.length];
          (s.values || []).forEach((val, ci) => {
            const y = Number(val);
            if (!Number.isFinite(y)) return;
            const bx = M.left + ci * slotW + slotW * 0.14 + vPos * barW;
            const by = y >= 0 ? sy(y) : sy(0);
            const bh = Math.max(1, Math.abs(sy(0) - sy(y)));
            g += `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${Math.max(4, barW - 2).toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="${col}" class="bar-rect chart-hover-target" data-tip="${esc((labels[ci] || ci) + ': ' + fmtNum(y))}"/>`;
            if (nCats <= 12 && visibleIdx.length <= 2) {
              const tx = bx + Math.max(4, barW - 2) / 2;
              const ty = y >= 0 ? Math.max(M.top + 10, by - 5) : by + bh + 12;
              g += `<text x="${tx.toFixed(1)}" y="${ty.toFixed(1)}" text-anchor="middle" class="chart-val-lbl">${esc(fmtNum(y))}</text>`;
            }
          });
        });
      } else if (type === "scatter_plot") {
        series.forEach((s, si) => {
          if (hiddenSeries.has(si)) return;
          const col = PALETTE[si % PALETTE.length];
          (s.points || s.values || []).forEach((p, idx) => {
            const x = typeof p === "object" ? Number(p.x) : idx;
            const y = typeof p === "object" ? Number(p.y) : Number(p);
            if (!Number.isFinite(x) || !Number.isFinite(y)) return;
            g += `<circle cx="${sx(x).toFixed(1)}" cy="${sy(y).toFixed(1)}" r="4" fill="${col}" class="chart-hover-target" data-tip="(${fmtNum(x)}, ${fmtNum(y)})"/>`;
          });
        });
      } else if (data.discrete) {
        series.forEach((s, si) => {
          if (hiddenSeries.has(si)) return;
          const col = PALETTE[si % PALETTE.length];
          const zy = sy(Math.max(yMin, Math.min(yMax, 0)));
          (s.points || s.values || []).forEach((p, idx) => {
            const x = typeof p === "object" ? Number(p.x) : idx;
            const y = typeof p === "object" ? p.y : p;
            if (y === null || y === undefined || !Number.isFinite(Number(y))) return;
            const px = sx(x).toFixed(1);
            const py = sy(Number(y)).toFixed(1);
            g += `<line x1="${px}" y1="${zy.toFixed(1)}" x2="${px}" y2="${py}" stroke="${col}" stroke-width="2"/>`;
            g += `<circle cx="${px}" cy="${py}" r="3.5" fill="${col}" class="chart-hover-target" data-tip="n=${fmtNum(x)}: ${fmtNum(Number(y))}"/>`;
          });
        });
      } else {
        series.forEach((s, si) => {
          if (hiddenSeries.has(si)) return;
          const col = PALETTE[si % PALETTE.length];
          const pts = s.points || s.values || [];
          const isTarget = String(s.label || s.name || "").toLowerCase().includes("target");
          let segs = [];
          let cur = [];
          let prevY = null;
          pts.forEach((p, idx) => {
            const x = typeof p === "object" ? Number(p.x) : idx;
            const y = typeof p === "object" ? p.y : p;
            if (y === null || y === undefined || !Number.isFinite(Number(y))) {
              if (cur.length > 1) segs.push(cur);
              cur = [];
              prevY = null;
              return;
            }
            const ny = Number(y);
            if (prevY !== null && Math.abs(ny - prevY) > (yMax - yMin) * 0.75) {
              if (cur.length > 1) segs.push(cur);
              cur = [];
            }
            cur.push(`${sx(x).toFixed(1)},${sy(ny).toFixed(1)}`);
            prevY = ny;
          });
          if (cur.length > 1) segs.push(cur);
          const dashAttr = isTarget ? ` stroke-dasharray="5 3" opacity="0.88"` : "";
          for (const sg of segs) {
            g += `<polyline fill="none" stroke="${col}" stroke-width="${isTarget ? "1.9" : "2.2"}"${dashAttr} points="${sg.join(" ")}"/>`;
          }
        });
      }

      svgEl.innerHTML = g;

      if (legEl) {
        legEl.innerHTML = series
          .map((s, si) => {
            const off = hiddenSeries.has(si);
            return `<button type="button" class="leg-item leg-toggle ${off ? "is-hidden" : ""}" data-si="${si}" title="Click to toggle series visibility"><span class="leg-swatch" style="background:${PALETTE[si % PALETTE.length]}"></span>${esc(s.label || s.name || `Series ${si + 1}`)}</button>`;
          })
          .join("");
        legEl.querySelectorAll(".leg-toggle").forEach((btn) => {
          btn.onclick = () => {
            const si = Number(btn.dataset.si);
            if (hiddenSeries.has(si)) hiddenSeries.delete(si);
            else if (series.length - hiddenSeries.size > 1) hiddenSeries.add(si);
            redraw();
          };
        });
      }
    };

    redraw();

    // Interactive hover tooltip
    svgEl.addEventListener("mousemove", (ev) => {
      const target = ev.target.closest?.(".chart-hover-target");
      if (target && target.dataset.tip) {
        tip.textContent = target.dataset.tip;
        tip.classList.remove("hidden");
        return;
      }
      if (type === "math_graph" || type === "line_chart") {
        const rect = svgEl.getBoundingClientRect();
        const relX = ((ev.clientX - rect.left) / rect.width) * W;
        if (relX >= M.left && relX <= W - M.right) {
          const xVal = xMin + ((relX - M.left) / pw) * (xMax - xMin);
          const vals = series.map((s, si) => {
            if (hiddenSeries.has(si)) return "";
            const pts = s.points || s.values || [];
            let nearest = null;
            let bestD = Infinity;
            pts.forEach((p, i) => {
              const px = typeof p === "object" ? Number(p.x) : i;
              const py = typeof p === "object" ? p.y : p;
              if (py !== null && Math.abs(px - xVal) < bestD) { bestD = Math.abs(px - xVal); nearest = py; }
            });
            return nearest !== null ? `${s.label || s.name}: ${fmtNum(Number(nearest))}` : "";
          }).filter(Boolean);
          if (vals.length) {
            tip.textContent = `x=${fmtNum(xVal)} | ${vals.join(" • ")}`;
            tip.classList.remove("hidden");
            return;
          }
        }
      }
      tip.classList.add("hidden");
    });
    svgEl.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  }

  function renderPieChart(container, data) {
    const s = (data.series || [])[0] || { values: [] };
    const labels = data.labels || [];
    const vals = (s.values || []).map((v) => Math.max(0, Number(v) || 0));
    const total = vals.reduce((a, b) => a + b, 0) || 1;
    let svgEl = null;

    attachExportHeader(
      container,
      data.title,
      data.source_note || "",
      () => "label,value\n" + vals.map((v, i) => `"${labels[i] || i}",${v}`).join("\n"),
      () => svgEl
    );

    const ns = "http://www.w3.org/2000/svg";
    svgEl = document.createElementNS(ns, "svg");
    svgEl.setAttribute("viewBox", "0 0 420 230");
    svgEl.setAttribute("class", "aria-svg-chart");

    const cx = 120, cy = 115, r = 82;
    let ang = -Math.PI / 2;
    let body = "";
    vals.forEach((v, i) => {
      if (v <= 0) return;
      const frac = v / total;
      const slice = frac * Math.PI * 2;
      const x1 = cx + r * Math.cos(ang);
      const y1 = cy + r * Math.sin(ang);
      const x2 = cx + r * Math.cos(ang + slice);
      const y2 = cy + r * Math.sin(ang + slice);
      const large = slice > Math.PI ? 1 : 0;
      const col = PALETTE[i % PALETTE.length];
      body += `<path d="M ${cx} ${cy} L ${x1.toFixed(1)} ${y1.toFixed(1)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(1)} ${y2.toFixed(1)} Z" fill="${col}" stroke="var(--bg-surface)" stroke-width="1.5"/>`;
      const ly = 28 + i * 22;
      body += `<rect x="236" y="${ly - 10}" width="11" height="11" rx="2" fill="${col}"/>`;
      body += `<text x="254" y="${ly}" class="chart-tick">${esc(String(labels[i] || `Item ${i + 1}`).slice(0, 18))} (${(frac * 100).toFixed(1)}%)</text>`;
      ang += slice;
    });
    svgEl.innerHTML = body;
    container.appendChild(svgEl);
  }

  window.AriaCanvasCharts = {
    render(container, type, data) {
      if (type === "pie_chart") renderPieChart(container, data);
      else renderXYPlot(container, type, data);
    },
  };
})();

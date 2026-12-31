/* ARIA Canvas — Deterministic Native SVG Chart & Mathematical Graph Renderer (v6.0) */
"use strict";

(() => {
  const DARK_PALETTE = ["#E07A47", "#86A873", "#D4A94A", "#C46E85", "#B39C82", "#729963", "#D96666", "#9E958A"];
  const LIGHT_PALETTE = ["#B84D1E", "#3D6630", "#8E6514", "#9A3D58", "#6E5840", "#4A773C", "#AD2E2E", "#5B554C"];
  const activePalette = () => (document.documentElement.dataset.theme === "ivory" ? LIGHT_PALETTE : DARK_PALETTE);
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

  const sLn = (x1, y1, x2, y2, cls = "chart-grid") => `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="${cls}"/>`;
  const sTx = (x, y, txt, cls = "chart-tick", anc = "middle") => `<text x="${x}" y="${y}" text-anchor="${anc}" class="${cls}">${txt}</text>`;
  const csvCell = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;

  function downloadBlob(blob, filename) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }

  function resolveSvgVars(el, cs) {
    const varRe = /var\((--[a-zA-Z0-9_-]+)(?:,\s*([^)]+))?\)/g;
    const replaceVars = (str) => String(str || "").replace(varRe, (_, name, fb) => (cs.getPropertyValue(name) || "").trim() || (fb || "").trim() || "");
    const attrs = ["fill", "stroke", "stop-color", "color"];
    const nodes = [el, ...el.querySelectorAll("*")];
    nodes.forEach((node) => {
      attrs.forEach((a) => {
        const val = node.getAttribute?.(a);
        if (val && val.includes("var(")) node.setAttribute(a, replaceVars(val));
      });
    });
  }

  function positionTip(tip, ev) {
    const pad = 12;
    const vw = window.innerWidth || 1024;
    const vh = window.innerHeight || 768;
    const tw = tip.offsetWidth || 160;
    const th = tip.offsetHeight || 28;
    let left = ev.clientX + pad;
    let top = ev.clientY - th - 10;
    if (left + tw > vw - 8) left = Math.max(8, ev.clientX - tw - pad);
    if (top < 8) top = Math.min(vh - th - 8, ev.clientY + 14);
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  }

  function buildStandaloneChartSvg(svgEl) {
    const clone = svgEl.cloneNode(true);
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    clone.querySelector(".chart-crosshair")?.remove();
    const cs = getComputedStyle(document.documentElement);
    const v = (name, fb) => (cs.getPropertyValue(name) || "").trim() || fb;
    resolveSvgVars(clone, cs);
    const styleEl = document.createElementNS("http://www.w3.org/2000/svg", "style");
    styleEl.textContent =
      `svg{background:${v("--bg-surface", "#151412")};font-family:"Segoe UI Variable Text",system-ui,sans-serif;}` +
      `.chart-grid,.diag-grid{stroke:${v("--chart-grid", "rgba(240,234,224,0.08)")};stroke-width:1;}` +
      `.chart-axis,.diag-axis{stroke:${v("--border-strong", "#454039")};stroke-width:1.4;}` +
      `.chart-zero-axis{stroke:${v("--text-secondary", "#a7a095")};stroke-width:1.1;stroke-dasharray:4 3;}` +
      `.chart-tick,.chart-axis-lbl,.chart-val-lbl{fill:${v("--text-secondary", "#a7a095")};font-size:11px;font-family:monospace;}` +
      `.chart-axis-lbl{fill:${v("--text-primary", "#f0eae0")};font-weight:600;}` +
      `.chart-title{fill:${v("--text-primary", "#f0eae0")};font-size:16px;font-weight:650;font-family:monospace;}`;
    clone.insertBefore(styleEl, clone.firstChild);
    return new XMLSerializer().serializeToString(clone);
  }

  function exportSvgAsPng(svgEl, filename) {
    const xml = buildStandaloneChartSvg(svgEl);
    const vbParts = String(svgEl.getAttribute("viewBox") || "0 0 640 310").trim().split(/\s+/).map(Number);
    const vbW = Number.isFinite(vbParts[2]) && vbParts[2] > 0 ? vbParts[2] : 640;
    const vbH = Number.isFinite(vbParts[3]) && vbParts[3] > 0 ? vbParts[3] : 310;
    const scale = Math.min(2, Math.max(1, 1280 / vbW));
    const img = new Image();
    const svgBlob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(svgBlob);
    img.onload = () => {
      const c = document.createElement("canvas");
      c.width = Math.round(vbW * scale);
      c.height = Math.round(vbH * scale);
      const ctx = c.getContext("2d");
      const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg-surface").trim() || "#151412";
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, c.width, c.height);
      ctx.drawImage(img, 0, 0, c.width, c.height);
      c.toBlob((png) => {
        if (png) downloadBlob(png, filename);
        URL.revokeObjectURL(url);
      }, "image/png");
    };
    img.onerror = () => URL.revokeObjectURL(url);
    img.src = url;
  }

  function openExpandModal(title, svgEl, legendHtml) {
    if (!svgEl) return;
    document.querySelector(".chart-expand-overlay")?.remove();
    const ov = document.createElement("div");
    ov.className = "chart-expand-overlay";
    const clone = svgEl.cloneNode(true);
    clone.style.maxHeight = "72vh"; clone.style.width = "100%";
    ov.innerHTML = `<div class="chart-expand-card" role="dialog" aria-modal="true" aria-label="${esc(title || "Expanded Chart")}"><div class="canvas-card-head"><strong>${esc(title || "Expanded Visualization")}</strong><button type="button" class="tiny-btn chart-expand-close">Close (Esc)</button></div><div class="chart-expand-body"></div>${legendHtml ? `<div class="canvas-legend">${legendHtml}</div>` : ""}</div>`;
    ov.querySelector(".chart-expand-body").appendChild(clone);
    const close = () => { document.removeEventListener("keydown", onEsc); ov.remove(); };
    const onEsc = (ev) => { if (ev.key === "Escape") close(); };
    document.addEventListener("keydown", onEsc);
    ov.querySelector(".chart-expand-close").onclick = close;
    ov.onclick = (ev) => { if (ev.target === ov) close(); };
    document.body.appendChild(ov);
  }

  function attachExportHeader(container, title, subtitle, getDataCsv, getSvgEl, onReset = null, onExpand = null, fallbackTitle = "Chart") {
    const head = document.createElement("div");
    head.className = "canvas-card-head";
    const shownTitle = String(title || "").trim() || fallbackTitle;
    head.innerHTML = `<div><strong>${esc(shownTitle)}</strong>${subtitle ? `<div class="canvas-sub">${esc(subtitle)}</div>` : ""}</div><div class="canvas-actions">${onReset ? '<button type="button" class="tiny-btn act-reset" title="Reset view & show all series">Reset View</button>' : ""}${onExpand ? '<button type="button" class="tiny-btn act-expand" title="Expand visualization">Expand</button>' : ""}<button type="button" class="tiny-btn act-csv">Copy Data</button><button type="button" class="tiny-btn act-svg">SVG</button><button type="button" class="tiny-btn act-png">PNG</button></div>`;
    if (onReset) head.querySelector(".act-reset").onclick = onReset;
    if (onExpand) head.querySelector(".act-expand").onclick = onExpand;
    const csvBtn = head.querySelector(".act-csv");
    csvBtn.onclick = async () => {
      const ok = window.AriaMarkdown?.copyText
        ? await window.AriaMarkdown.copyText(getDataCsv())
        : false;
      csvBtn.textContent = ok ? "Copied" : "Copy failed";
      if (!ok) window.ariaToast?.("Clipboard unavailable — export SVG or copy manually.", "warn");
      setTimeout(() => (csvBtn.textContent = "Copy Data"), 1300);
    };
    head.querySelector(".act-svg").onclick = () => { const svg = getSvgEl(); if (svg) downloadBlob(new Blob([buildStandaloneChartSvg(svg)], { type: "image/svg+xml;charset=utf-8" }), "aria_chart.svg"); };
    head.querySelector(".act-png").onclick = () => { const svg = getSvgEl(); if (svg) exportSvgAsPng(svg, "aria_chart.png"); };
    container.appendChild(head);
  }

  function renderXYPlot(container, type, data) {
    const series = (data.series || []).slice(0, 8), labels = data.labels || [];
    const maxCatLen = labels.length ? Math.max(...labels.map((l) => String(l).length)) : 0;
    const isCatChart = (type === "bar_chart" || type === "histogram") && labels.length > 0;
    const estSlot = isCatChart ? (562 / Math.max(1, labels.length)) : 999;
    const tiltLabels = isCatChart && (maxCatLen * 6.5 > estSlot * 1.45 || (labels.length > 7 && maxCatLen > 9));
    const wrapLabels = isCatChart && !tiltLabels && (maxCatLen * 6.5 > estSlot - 8);
    const extraBot = tiltLabels ? Math.min(54, Math.max(24, Math.round(maxCatLen * 2.8))) : (wrapLabels ? 14 : 0);
    const W = 640;
    const H = 310 + extraBot;
    const M = { top: 22, right: 24, bottom: 44 + extraBot, left: 56 };
    const pw = W - M.left - M.right;
    const ph = H - M.top - M.bottom;
    const eachPt = (s, fn) => (s.points || s.values || []).forEach((p, idx) => {
      if (p === null || p === undefined) return;
      const x = typeof p === "object" ? Number(p.x) : idx, y = typeof p === "object" ? p.y : Number(p);
      if (y !== null && y !== undefined && Number.isFinite(Number(y)) && Number.isFinite(x)) fn(x, Number(y));
    });
    const allPts = [];
    series.forEach((s) => eachPt(s, (x, y) => allPts.push({ x, y })));
    if (!allPts.length) { container.innerHTML = `<div class="empty-hint">No valid numerical coordinates to plot.</div>`; return; }

    let baseXMin = data.x_min != null ? Number(data.x_min) : Math.min(...allPts.map((p) => p.x));
    let baseXMax = data.x_max != null ? Number(data.x_max) : Math.max(...allPts.map((p) => p.x));
    if (baseXMin === baseXMax) { baseXMin -= 1; baseXMax += 1; }
    let xMin = baseXMin, xMax = baseXMax;
    const hiddenSeries = new Set();

    const calcYRange = () => {
      const activePts = [];
      series.forEach((s, si) => { if (!hiddenSeries.has(si)) eachPt(s, (x, y) => { if (x >= xMin - 1e-6 && x <= xMax + 1e-6) activePts.push(y); }); });
      const srcY = activePts.length ? activePts : allPts.map((p) => p.y);
      let yLo = Math.min(...srcY), yHi = Math.max(...srcY);
      if (type === "bar_chart" || type === "histogram") yLo = Math.min(0, yLo);
      if (yLo === yHi) { yLo -= 1; yHi += 1; }
      const yPad = (yHi - yLo) * 0.08;
      return [yLo - ((type === "bar_chart" || type === "histogram") && yLo === 0 ? 0 : yPad), yHi + yPad];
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
          rows.push(`${csvCell(s.label || s.name || "Series")},${typeof x === "number" ? x : csvCell(x)},${y}`);
        });
      });
      return rows.join("\n");
    };

    let svgEl = null;
    let legEl = null;
    let redraw = () => {};

    const TYPE_LABELS = { math_graph: "Function Graph", line_chart: "Line Chart", bar_chart: "Bar Chart", histogram: "Histogram", scatter_plot: "Scatter Plot" };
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
      () => openExpandModal(data.title || TYPE_LABELS[type] || "Chart", svgEl, legEl ? legEl.innerHTML : ""),
      TYPE_LABELS[type] || "Chart"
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
      const isIntDiscrete = Boolean(
        data.discrete
        && (xMax - xMin) <= 40
        && Math.abs(xMin - Math.round(xMin)) < 1e-6
        && Math.abs(xMax - Math.round(xMax)) < 1e-6
      );
      const xTicks = (type === "bar_chart" || type === "histogram") && labels.length
        ? labels.map((_, i) => i)
        : isIntDiscrete
          ? (() => {
              const allInts = Array.from({ length: Math.round(xMax - xMin) + 1 }, (_, i) => Math.round(xMin) + i);
              const step = allInts.length > 16 ? Math.ceil(allInts.length / 12) : 1;
              return allInts.filter((_, i) => i % step === 0);
            })()
          : niceTicks(xMin, xMax, 6);

      let g = "";
      for (const yt of yTicks) {
        const py = sy(yt).toFixed(1);
        g += sLn(M.left, py, W - M.right, py) + sTx(M.left - 8, (Number(py) + 3.5).toFixed(1), esc(fmtNum(yt)), "chart-tick", "end");
      }
      if (yMin < 0 && yMax > 0) g += sLn(M.left, sy(0).toFixed(1), W - M.right, sy(0).toFixed(1), "chart-zero-axis");
      if (xMin < 0 && xMax > 0 && type !== "bar_chart") g += sLn(sx(0).toFixed(1), M.top, sx(0).toFixed(1), H - M.bottom, "chart-zero-axis");
      if ((type === "bar_chart" || type === "histogram") && labels.length) {
        const slotW = pw / labels.length;
        const maxPerLine = Math.max(10, Math.floor((slotW - 8) / 6.3));
        labels.forEach((lbl, idx) => {
          const sLbl = String(lbl);
          const cx = (M.left + (idx + 0.5) * slotW).toFixed(1);
          const baseY = H - M.bottom + 15;
          if (tiltLabels) {
            const shown = sLbl.length > 26 ? sLbl.slice(0, 25) + "…" : sLbl;
            g += `<text x="${cx}" y="${baseY}" text-anchor="end" transform="rotate(-32 ${cx} ${baseY})" class="chart-tick">${esc(shown)}</text>`;
          } else if (sLbl.length > maxPerLine) {
            const words = sLbl.split(/\s+/);
            let l1 = "", l2 = "";
            for (const w of words) {
              if (!l1 || (l1 + " " + w).length <= maxPerLine) l1 = l1 ? `${l1} ${w}` : w;
              else l2 = l2 ? `${l2} ${w}` : w;
            }
            if (!l2 && sLbl.length > maxPerLine) {
              l1 = sLbl.slice(0, maxPerLine);
              l2 = sLbl.slice(maxPerLine, maxPerLine * 2);
            }
            const l2Shown = l2.length > maxPerLine ? l2.slice(0, maxPerLine - 1) + "…" : l2;
            g += `<text text-anchor="middle" class="chart-tick"><tspan x="${cx}" y="${baseY}">${esc(l1)}</tspan>${l2Shown ? `<tspan x="${cx}" y="${baseY + 12}">${esc(l2Shown)}</tspan>` : ""}</text>`;
          } else {
            g += sTx(cx, baseY, esc(sLbl));
          }
        });
      } else {
        for (const xt of xTicks) {
          const px = sx(xt).toFixed(1);
          g += sLn(px, M.top, px, H - M.bottom) + sTx(px, H - M.bottom + 15, esc(fmtNum(xt)));
        }
      }
      g += sLn(M.left, M.top, M.left, H - M.bottom, "chart-axis") + sLn(M.left, H - M.bottom, W - M.right, H - M.bottom, "chart-axis");
      const cleanAxisTxt = (v) => String(v || "").replace(/\$([^$]{1,24})\$/g, "$1");
      if (data.x_label) g += sTx(M.left + pw / 2, H - 6, `${esc(cleanAxisTxt(data.x_label))}${data.x_unit ? " (" + esc(cleanAxisTxt(data.x_unit)) + ")" : ""}`, "chart-axis-lbl");
      if (data.y_label) g += `<text x="14" y="${M.top + ph / 2}" text-anchor="middle" transform="rotate(-90 14 ${M.top + ph / 2})" class="chart-axis-lbl">${esc(cleanAxisTxt(data.y_label))}${data.y_unit || data.unit ? " (" + esc(cleanAxisTxt(data.y_unit || data.unit)) + ")" : ""}</text>`;

      if (type === "bar_chart" || type === "histogram") {
        const pal = activePalette();
        const getBarValues = (s) => {
          if (Array.isArray(s.values) && s.values.length) return s.values;
          if (Array.isArray(s.points) && s.points.length) {
            return s.points.map((p) => (p && typeof p === "object" ? p.y : p));
          }
          return [];
        };
        const visibleIdx = series.map((_, i) => i).filter((i) => !hiddenSeries.has(i)), nCats = Math.max(labels.length, ...series.map((s) => getBarValues(s).length)), slotW = pw / Math.max(1, nCats), barW = Math.max(8, (slotW * 0.72) / Math.max(1, visibleIdx.length));
        visibleIdx.forEach((si, vPos) => {
          const s = series[si], col = pal[si % pal.length];
          getBarValues(s).forEach((val, ci) => {
            const y = Number(val); if (!Number.isFinite(y)) return;
            const bx = M.left + ci * slotW + slotW * 0.14 + vPos * barW, by = y >= 0 ? sy(y) : sy(0), bh = Math.max(1, Math.abs(sy(0) - sy(y)));
            g += `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${Math.max(4, barW - 2).toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="${col}" class="bar-rect chart-hover-target" data-tip="${esc((labels[ci] || ci) + ': ' + fmtNum(y))}"/>`;
            if (nCats <= 12 && visibleIdx.length <= 2) g += sTx((bx + Math.max(4, barW - 2) / 2).toFixed(1), (y >= 0 ? Math.max(M.top + 10, by - 5) : by + bh + 12).toFixed(1), esc(fmtNum(y)), "chart-val-lbl");
          });
        });
      } else {
        const pal = activePalette();
        const zy = sy(Math.max(yMin, Math.min(yMax, 0))).toFixed(1);
        series.forEach((s, si) => {
          if (hiddenSeries.has(si)) return;
          const col = pal[si % pal.length];
          const isSeriesDiscrete = (s.discrete !== undefined ? Boolean(s.discrete) : Boolean(data.discrete));
          if (type === "scatter_plot" || isSeriesDiscrete) {
            eachPt(s, (x, y) => {
              const px = sx(x).toFixed(1), py = sy(y).toFixed(1);
              if (type !== "scatter_plot") g += `<line x1="${px}" y1="${zy}" x2="${px}" y2="${py}" stroke="${col}" stroke-width="2" opacity="0.88"/>`;
              g += `<circle cx="${px}" cy="${py}" r="${type === "scatter_plot" ? 4 : 3.5}" fill="${col}" class="chart-hover-target" data-tip="${type === "scatter_plot" ? `(${fmtNum(x)}, ${fmtNum(y)})` : `${esc(s.label || s.name || "k")}: k=${fmtNum(x)} → ${fmtNum(y)}`}"/>`;
            });
          } else {
            const isTarget = String(s.label || s.name || "").toLowerCase().includes("target");
            let segs = [], cur = [], prevY = null;
            (s.points || s.values || []).forEach((p, idx) => {
              const x = typeof p === "object" ? Number(p.x) : idx, y = typeof p === "object" ? p.y : p;
              if (y === null || y === undefined || !Number.isFinite(Number(y))) { if (cur.length > 1) segs.push(cur); cur = []; prevY = null; return; }
              const ny = Number(y);
              if (prevY !== null && Math.abs(ny - prevY) > (yMax - yMin) * 0.75) { if (cur.length > 1) segs.push(cur); cur = []; }
              const pxNum = sx(x);
              if (pxNum >= M.left - 4 && pxNum <= W - M.right + 4) {
                cur.push(`${pxNum.toFixed(1)},${sy(ny).toFixed(1)}`);
              } else if (cur.length > 1) { segs.push(cur); cur = []; }
              prevY = ny;
            });
            if (cur.length > 1) segs.push(cur);
            const dashAttr = isTarget ? ` stroke-dasharray="5 3" opacity="0.88"` : "";
            segs.forEach((sg) => { g += `<polyline fill="none" stroke="${col}" stroke-width="${isTarget ? "1.9" : "2.2"}"${dashAttr} points="${sg.join(" ")}"/>`; });
          }
        });
      }

      svgEl.innerHTML = g + `<line class="chart-crosshair hidden" x1="${M.left}" y1="${M.top}" x2="${M.left}" y2="${H - M.bottom}"/>`;

      if (legEl) {
        const pal = activePalette();
        legEl.innerHTML = series
          .map((s, si) => {
            const off = hiddenSeries.has(si);
            return `<button type="button" class="leg-item leg-toggle ${off ? "is-hidden" : ""}" data-si="${si}" title="Click to toggle series visibility"><span class="leg-swatch" style="background:${pal[si % pal.length]}"></span>${esc(s.label || s.name || `Series ${si + 1}`)}</button>`;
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

    const themeAbort = new AbortController();
    document.addEventListener("aria:theme-changed", () => {
      if (!svgEl.isConnected) { themeAbort.abort(); return; }
      redraw();
    }, { signal: themeAbort.signal });

    // Interactive hover tooltip + crosshair guide + pan & zoom on numeric XY plots
    const canPanZoom = type !== "bar_chart" && type !== "histogram";
    let dragPan = null;
    if (canPanZoom) {
      svgEl.style.cursor = "grab";
      svgEl.addEventListener("wheel", (ev) => {
        ev.preventDefault();
        const rect = svgEl.getBoundingClientRect();
        const relX = Math.max(M.left, Math.min(W - M.right, ((ev.clientX - rect.left) / rect.width) * W));
        const ratio = (relX - M.left) / pw;
        const span = xMax - xMin;
        const factor = ev.deltaY < 0 ? 0.82 : 1.22;
        const nextSpan = Math.max((baseXMax - baseXMin) * 0.04, Math.min((baseXMax - baseXMin) * 4, span * factor));
        const anchor = xMin + ratio * span;
        xMin = anchor - ratio * nextSpan;
        xMax = anchor + (1 - ratio) * nextSpan;
        redraw();
      }, { passive: false });
      const dragAbort = new AbortController();
      svgEl.addEventListener("mousedown", (ev) => {
        if (ev.button !== 0) return;
        dragPan = { startX: ev.clientX, x0: xMin, x1: xMax, width: svgEl.getBoundingClientRect().width || W };
        svgEl.style.cursor = "grabbing";
      });
      window.addEventListener("mousemove", (ev) => {
        if (!svgEl.isConnected) { dragAbort.abort(); return; }
        if (!dragPan) return;
        if (ev.buttons === 0) { dragPan = null; svgEl.style.cursor = "grab"; return; }
        const dxSvg = ((ev.clientX - dragPan.startX) / dragPan.width) * pw;
        const dxDomain = (dxSvg / pw) * (dragPan.x1 - dragPan.x0);
        xMin = dragPan.x0 - dxDomain;
        xMax = dragPan.x1 - dxDomain;
        redraw();
      }, { signal: dragAbort.signal });
      window.addEventListener("mouseup", () => {
        if (!svgEl.isConnected) { dragAbort.abort(); return; }
        if (dragPan) {
          dragPan = null;
          svgEl.style.cursor = "grab";
        }
      }, { signal: dragAbort.signal });
    }

    svgEl.addEventListener("mousemove", (ev) => {
      const ch = svgEl.querySelector(".chart-crosshair");
      const target = ev.target.closest?.(".chart-hover-target");
      if (target && target.dataset.tip) {
        tip.textContent = target.dataset.tip;
        tip.classList.remove("hidden");
        positionTip(tip, ev);
        return;
      }
      if (type === "math_graph" || type === "line_chart" || type === "scatter_plot") {
        const rect = svgEl.getBoundingClientRect();
        const relX = ((ev.clientX - rect.left) / rect.width) * W;
        if (relX >= M.left && relX <= W - M.right) {
          if (ch) {
            ch.setAttribute("x1", relX.toFixed(1));
            ch.setAttribute("x2", relX.toFixed(1));
            ch.classList.remove("hidden");
          }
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
            const xDisp = data.discrete ? `${data.variable || "k"}=${Math.round(xVal)}` : `${data.variable || "x"}=${fmtNum(xVal)}`;
            tip.textContent = `${xDisp} | ${vals.join(" • ")}`;
            tip.classList.remove("hidden");
            positionTip(tip, ev);
            return;
          }
        }
      }
      ch?.classList.add("hidden");
      tip.classList.add("hidden");
    });
    svgEl.addEventListener("mouseleave", () => {
      svgEl.querySelector(".chart-crosshair")?.classList.add("hidden");
      tip.classList.add("hidden");
    });
  }

  function renderPieChart(container, data, isDonut = false) {
    const s = (data.series || [])[0] || { values: [] }, labels = data.labels || [];
    const rawNums = (s.values || []).map((v) => Number(v));
    const skippedNeg = rawNums.filter((v) => Number.isFinite(v) && v < 0).length;
    const vals = rawNums.map((v) => (Number.isFinite(v) && v > 0 ? v : 0));
    const total = vals.reduce((a, b) => a + b, 0);
    if (total <= 0) {
      container.innerHTML = `<div class="empty-hint">${skippedNeg ? "Pie chart values must be positive (negative entries omitted)." : "No positive data to plot."}</div>`;
      return;
    }
    const activeCount = vals.filter((v) => v > 0).length || vals.length;
    const H = Math.max(240, 48 + activeCount * 24);
    let svgEl = null;
    const subParts = [];
    if (data.illustrative) subParts.push("Illustrative example data");
    else if (data.source_note) subParts.push(data.source_note);
    else if (data.unit) subParts.push(`Unit: ${data.unit}`);
    if (skippedNeg > 0) subParts.push(`${skippedNeg} negative value(s) skipped`);
    const sub = subParts.join(" • ");
    attachExportHeader(
      container,
      data.title,
      sub,
      () => "label,value\n" + vals.map((v, i) => `${csvCell(labels[i] ?? i)},${v}`).join("\n"),
      () => svgEl,
      null,
      () => openExpandModal(data.title || (isDonut ? "Donut Chart" : "Pie Chart"), svgEl, ""),
      isDonut ? "Donut Chart" : "Pie Chart"
    );
    svgEl = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svgEl.setAttribute("viewBox", `0 0 470 ${H}`); svgEl.setAttribute("class", "aria-svg-chart");
    const tip = document.createElement("div");
    tip.className = "canvas-tooltip hidden";
    const drawPie = () => {
      const cx = 115, cy = Math.round(H / 2), r = 82; let ang = -Math.PI / 2, body = "", rowIdx = 0;
      const pal = activePalette();
      vals.forEach((v, i) => {
        if (v <= 0) return;
        const frac = v / total, slice = frac * Math.PI * 2, x1 = cx + r * Math.cos(ang), y1 = cy + r * Math.sin(ang), x2 = cx + r * Math.cos(ang + slice), y2 = cy + r * Math.sin(ang + slice), col = pal[i % pal.length], ly = 30 + rowIdx * 24;
        const lblRaw = String(labels[i] || `Item ${i + 1}`);
        const lblShow = lblRaw.length > 26 ? lblRaw.slice(0, 25) + "…" : lblRaw;
        const tipTxt = esc(`${lblRaw}: ${fmtNum(v)} (${(frac * 100).toFixed(1)}%)`);
        const shape = frac >= 0.9999
          ? `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${col}" stroke="var(--bg-elevated)" stroke-width="1.5" class="chart-hover-target" data-tip="${tipTxt}"/>`
          : `<path d="M ${cx} ${cy} L ${x1.toFixed(1)} ${y1.toFixed(1)} A ${r} ${r} 0 ${slice > Math.PI ? 1 : 0} 1 ${x2.toFixed(1)} ${y2.toFixed(1)} Z" fill="${col}" stroke="var(--bg-elevated)" stroke-width="1.5" class="chart-hover-target" data-tip="${tipTxt}"/>`;
        body += `${shape}<rect x="226" y="${ly - 10}" width="11" height="11" rx="2" fill="${col}"/><title>${esc(lblRaw)}</title>` + sTx(244, ly, `${esc(lblShow)} (${(frac * 100).toFixed(1)}%)`, "chart-tick", "start");
        ang += slice;
        rowIdx += 1;
      });
      if (isDonut) {
        const lblTot = Math.abs(total) >= 1000 ? total.toLocaleString(undefined, { maximumFractionDigits: 1 }) : fmtNum(total);
        body += `<circle cx="${cx}" cy="${cy}" r="45" fill="var(--bg-elevated)"/>` + sTx(cx, cy + 5, esc(String(data.center_label || lblTot).slice(0, 14)), "chart-title");
      }
      svgEl.innerHTML = body;
    };
    drawPie();
    svgEl.addEventListener("mousemove", (ev) => {
      const target = ev.target.closest?.(".chart-hover-target");
      if (target && target.dataset.tip) {
        tip.textContent = target.dataset.tip;
        tip.classList.remove("hidden");
        positionTip(tip, ev);
      } else {
        tip.classList.add("hidden");
      }
    });
    svgEl.addEventListener("mouseleave", () => tip.classList.add("hidden"));
    const pieThemeAbort = new AbortController();
    document.addEventListener("aria:theme-changed", () => {
      if (!svgEl.isConnected) { pieThemeAbort.abort(); return; }
      drawPie();
    }, { signal: pieThemeAbort.signal });
    container.appendChild(svgEl);
    container.appendChild(tip);
  }

  window.AriaCanvasCharts = {
    render(container, type, data) {
      if (type === "pie_chart" || type === "donut_chart") renderPieChart(container, data, type === "donut_chart");
      else renderXYPlot(container, type, data);
    },
  };
})();

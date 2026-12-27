/* ARIA Canvas — Readable Deterministic SVG Diagram & Flowchart Engine (v7.0) */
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

  const MAX_FLOWCHART_NODES = 60;
  const MAX_FLOWCHART_EDGES = 120;
  let _diagUid = 0;
  const nextDiagUid = () => ++_diagUid;

  let _measureCtx = null;
  function measureTextPx(text, fontPx = 13.5, weight = "600") {
    const str = String(text || "");
    if (!str) return 0;
    try {
      if (!_measureCtx) {
        const c = document.createElement("canvas");
        _measureCtx = c.getContext("2d");
      }
      if (_measureCtx) {
        const mono = getComputedStyle(document.documentElement).getPropertyValue("--font-mono").trim() || "ui-monospace, monospace";
        _measureCtx.font = `${weight} ${fontPx}px ${mono}`;
        return _measureCtx.measureText(str).width;
      }
    } catch (_) {}
    return str.length * fontPx * 0.62;
  }

  function cleanNodeText(raw) {
    return String(raw || "")
      .replace(/<br\s*\/?>/gi, "\n")
      .replace(/\\n/g, "\n")
      .replace(/\s+\n\s+/g, "\n")
      .trim();
  }

  function wrapLabelLines(raw, maxLineW = 240, fontPx = 13.5, maxLines = 6) {
    const cleaned = cleanNodeText(raw);
    if (!cleaned) return [""];
    const paragraphs = cleaned.split("\n");
    const out = [];
    for (const para of paragraphs) {
      const words = para.trim().split(/\s+/).filter(Boolean);
      if (!words.length) continue;
      let cur = "";
      for (const word of words) {
        const cand = cur ? `${cur} ${word}` : word;
        if (measureTextPx(cand, fontPx) <= maxLineW) {
          cur = cand;
        } else if (!cur) {
          // Soft-split very long unbroken identifier token only when wider than box target
          let chunk = "";
          for (const ch of word) {
            if (chunk && measureTextPx(chunk + ch, fontPx) > maxLineW) {
              out.push(chunk);
              chunk = ch;
            } else {
              chunk += ch;
            }
          }
          cur = chunk;
        } else {
          out.push(cur);
          cur = word;
        }
      }
      if (cur) out.push(cur);
    }
    if (!out.length) return [cleaned];
    if (out.length > maxLines) {
      const kept = out.slice(0, maxLines);
      const last = kept[maxLines - 1];
      kept[maxLines - 1] = last.length > 3 ? `${last.slice(0, Math.max(1, last.length - 1))}…` : `${last}…`;
      return kept;
    }
    return out;
  }

  function svgMultilineText(cx, cy, lines, cls = "diag-node-text", lineH = 18.5) {
    const arr = Array.isArray(lines) && lines.length ? lines : [""];
    const y0 = cy - ((arr.length - 1) * lineH) / 2 + 4.8;
    const tspans = arr
      .map((ln, idx) => `<tspan x="${cx.toFixed(1)}" y="${(y0 + idx * lineH).toFixed(1)}">${esc(ln)}</tspan>`)
      .join("");
    return `<text text-anchor="middle" class="${cls}">${tspans}</text>`;
  }

  function buildStandaloneSvgMarkup(svgEl) {
    const cl = svgEl.cloneNode(true);
    cl.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    const cs = getComputedStyle(document.documentElement);
    const v = (name, fb) => (cs.getPropertyValue(name).trim() || fb);
    const bgSurface = v("--bg-surface", "#1A1D1A");
    const bgInset = v("--bg-inset", "#141614");
    const bgElev = v("--bg-elevated", "#222622");
    const txtPrim = v("--text-primary", "#E9E5DB");
    const txtSec = v("--text-secondary", "#A6A398");
    const accent = v("--accent", "#C8AA76");
    const accentSoft = v("--accent-soft", "rgba(200,170,118,0.16)");
    const border = v("--border", "#313530");
    const borderStr = v("--border-strong", "#494F48");
    const sage = v("--sage", "#8DA18D");
    const chartGrid = v("--chart-grid", "rgba(255,255,255,0.08)");
    const mono = v("--font-mono", "ui-monospace, monospace");

    const varRe = /var\((--[a-zA-Z0-9_-]+)(?:,\s*([^)]+))?\)/g;
    const replaceVars = (str) => String(str || "").replace(varRe, (_, name, fb) => v(name, (fb || "").trim()));
    [cl, ...cl.querySelectorAll("*")].forEach((node) => {
      ["fill", "stroke", "stop-color", "color"].forEach((attr) => {
        const val = node.getAttribute?.(attr);
        if (val && val.includes("var(")) node.setAttribute(attr, replaceVars(val));
      });
    });

    const style = document.createElementNS("http://www.w3.org/2000/svg", "style");
    style.textContent = [
      `.diag-grid { stroke: ${chartGrid}; stroke-width: 1; }`,
      `.diag-axis { stroke: ${txtSec}; stroke-width: 1.1; opacity: 0.65; }`,
      `.diag-box { fill: ${bgInset}; stroke: ${borderStr}; stroke-width: 1.5; }`,
      `.diag-box.active { stroke: ${accent}; fill: ${bgElev}; }`,
      `.diag-box-hi { fill: ${bgElev}; stroke: ${accent}; stroke-width: 2.2; }`,
      `.diag-box-muted { fill: ${bgElev}; stroke: ${border}; stroke-dasharray: 4 3; }`,
      `.diag-group-box { fill: ${bgElev}; fill-opacity: 0.42; stroke: ${borderStr}; stroke-dasharray: 6 4; stroke-width: 1.3; }`,
      `.diag-group-title { fill: ${accent}; font-size: 12px; font-weight: 700; font-family: ${mono}; }`,
      `.diag-node-circle { fill: ${bgInset}; stroke: ${borderStr}; stroke-width: 1.6; }`,
      `.diag-node-circle.root { stroke: ${sage}; stroke-width: 2; }`,
      `.diag-node-circle.active { stroke: ${accent}; fill: ${bgElev}; stroke-width: 2.2; }`,
      `.diag-node-text { fill: ${txtPrim}; font-size: 13.5px; font-weight: 600; font-family: ${mono}; }`,
      `.diag-label-muted { fill: ${txtSec}; font-size: 11.5px; font-family: ${mono}; }`,
      `.diag-accent-label { fill: ${accent}; font-size: 11.5px; font-weight: 600; font-family: ${mono}; }`,
      `.diag-edge { stroke: ${txtSec}; stroke-width: 1.75; fill: none; }`,
      `.diag-edge-text { fill: ${txtSec}; font-size: 11.5px; font-family: ${mono}; }`,
      `.diag-divider { stroke: ${borderStr}; stroke-width: 1; }`,
      `.diag-bucket { stroke: ${accent}; stroke-width: 2; fill: none; }`,
      `.diag-dot { fill: ${accent}; }`,
      `.diag-arrowhead { fill: ${accent}; }`,
      `.diag-edge-pill { fill: ${bgElev}; stroke: ${borderStr}; stroke-width: 1; }`,
    ].join("\n");
    const vb = String(cl.getAttribute("viewBox") || "0 0 800 600").split(/\s+/);
    const bgRect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    bgRect.setAttribute("x", vb[0] || "0");
    bgRect.setAttribute("y", vb[1] || "0");
    bgRect.setAttribute("width", vb[2] || "800");
    bgRect.setAttribute("height", vb[3] || "600");
    bgRect.setAttribute("fill", bgSurface);
    cl.insertBefore(bgRect, cl.firstChild);
    cl.insertBefore(style, bgRect);
    return cl.outerHTML;
  }

  function downloadSvg(svgEl, filename) {
    if (!svgEl) return;
    const markup = buildStandaloneSvgMarkup(svgEl);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([markup], { type: "image/svg+xml;charset=utf-8" }));
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1800);
  }

  function downloadPng(svgEl, filename) {
    if (!svgEl) return;
    const markup = buildStandaloneSvgMarkup(svgEl);
    const vbParts = String(svgEl.getAttribute("viewBox") || "0 0 800 500").trim().split(/\s+/).map(Number);
    const vbW = Number.isFinite(vbParts[2]) && vbParts[2] > 0 ? vbParts[2] : 800;
    const vbH = Number.isFinite(vbParts[3]) && vbParts[3] > 0 ? vbParts[3] : 500;
    const origW = Math.max(320, Number(svgEl.dataset.origW || svgEl.getAttribute("width") || vbW));
    const origH = Math.max(200, Number(svgEl.dataset.origH || svgEl.getAttribute("height") || vbH));
    const scale = origW < 760 ? 2 : 1.5;
    const blob = new Blob([markup], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      try {
        const c = document.createElement("canvas");
        c.width = Math.round(origW * scale);
        c.height = Math.round(origH * scale);
        const ctx = c.getContext("2d");
        const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg-surface").trim() || "#141614";
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, c.width, c.height);
        ctx.drawImage(img, 0, 0, c.width, c.height);
        c.toBlob((png) => {
          if (png) {
            const a = document.createElement("a");
            a.href = URL.createObjectURL(png);
            a.download = filename;
            a.click();
            setTimeout(() => URL.revokeObjectURL(a.href), 1800);
          }
          URL.revokeObjectURL(url);
        }, "image/png");
      } catch (_) {
        URL.revokeObjectURL(url);
      }
    };
    img.onerror = () => URL.revokeObjectURL(url);
    img.src = url;
  }

  function makeSvg(w, h, lbl) {
    const rw = Math.ceil(w);
    const rh = Math.ceil(h);
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", `0 0 ${rw} ${rh}`);
    svg.setAttribute("width", String(rw));
    svg.setAttribute("height", String(rh));
    svg.setAttribute("class", "aria-svg-diagram");
    svg.setAttribute("role", "img");
    if (lbl) svg.setAttribute("aria-label", lbl);
    svg.dataset.origW = String(rw);
    svg.dataset.origH = String(rh);
    return svg;
  }

  const arrowDef = (id, refX = 7, sz = 8) =>
    `<defs><marker id="${id}" markerWidth="${sz}" markerHeight="${sz}" refX="${refX}" refY="${sz / 2}" orient="auto"><path d="M0,0 L${sz},${sz / 2} L0,${sz} Z" class="diag-arrowhead"/></marker></defs>`;
  const svgBox = (x, y, w, h, lbl, cls = "diag-box", txtCls = "diag-node-text", rx = 7) =>
    `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx}" class="${cls}"/><text x="${x + w / 2}" y="${y + h / 2 + 4.5}" text-anchor="middle" class="${txtCls}">${esc(lbl)}</text>`;
  const svgTxt = (x, y, lbl, cls = "diag-label-muted", anc = "middle") =>
    `<text x="${x}" y="${y}" text-anchor="${anc}" class="${cls}">${lbl}</text>`;
  const svgLn = (x1, y1, x2, y2, cls = "diag-edge", m = "") =>
    `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="${cls}"${m}/>`;

  function openDiagramExpandModal(title, svgEl, subtitle) {
    if (!svgEl) return;
    document.querySelector(".chart-expand-overlay")?.remove();
    const ov = document.createElement("div");
    ov.className = "chart-expand-overlay";
    const origW = Number(svgEl.dataset.origW || 800);
    const origH = Number(svgEl.dataset.origH || 500);
    let modalZoom = 1.0;
    const clone = svgEl.cloneNode(true);
    ov.innerHTML =
      `<div class="chart-expand-card diagram-expand-card" role="dialog" aria-modal="true" aria-label="${esc(title || "Expanded Diagram")}">` +
      `<div class="canvas-card-head">` +
      `<div><strong>${esc(title || "Expanded Diagram")}</strong>${subtitle ? `<div class="canvas-sub">${esc(subtitle)}</div>` : ""}</div>` +
      `<div class="canvas-actions">` +
      `<button type="button" class="tiny-btn m-fit">Fit</button>` +
      `<button type="button" class="tiny-btn m-zout">−</button>` +
      `<span class="diagram-zoom-pct m-zpct">100%</span>` +
      `<button type="button" class="tiny-btn m-zin">+</button>` +
      `<button type="button" class="tiny-btn m-svg">Export SVG</button>` +
      `<button type="button" class="tiny-btn m-png">Export PNG</button>` +
      `<button type="button" class="tiny-btn chart-expand-close">Close (Esc)</button>` +
      `</div></div>` +
      `<div class="diagram-viewport diagram-expand-vp"><div class="diagram-stage"></div></div>` +
      `</div>`;
    const vp = ov.querySelector(".diagram-viewport");
    const stage = ov.querySelector(".diagram-stage");
    const pctEl = ov.querySelector(".m-zpct");
    stage.appendChild(clone);

    const applyModalZoom = (z) => {
      modalZoom = Math.max(0.25, Math.min(2.4, z));
      clone.setAttribute("width", String(Math.round(origW * modalZoom)));
      clone.setAttribute("height", String(Math.round(origH * modalZoom)));
      pctEl.textContent = `${Math.round(modalZoom * 100)}%`;
    };
    ov.querySelector(".m-zout").onclick = () => applyModalZoom(modalZoom - 0.15);
    ov.querySelector(".m-zin").onclick = () => applyModalZoom(modalZoom + 0.15);
    ov.querySelector(".m-fit").onclick = () => {
      const vw = Math.max(220, vp.clientWidth - 20);
      const vh = Math.max(180, vp.clientHeight - 20);
      applyModalZoom(Math.min(1.0, vw / origW, vh / origH));
    };
    ov.querySelector(".m-svg").onclick = () => {
      const safe = String(title || "diagram").toLowerCase().replace(/[^a-z0-9]+/g, "_").slice(0, 32);
      downloadSvg(svgEl, `aria_${safe || "diagram"}.svg`);
    };
    ov.querySelector(".m-png").onclick = () => {
      const safe = String(title || "diagram").toLowerCase().replace(/[^a-z0-9]+/g, "_").slice(0, 32);
      downloadPng(svgEl, `aria_${safe || "diagram"}.png`);
    };

    const close = () => { document.removeEventListener("keydown", onEsc); ov.remove(); };
    const onEsc = (ev) => { if (ev.key === "Escape") close(); };
    document.addEventListener("keydown", onEsc);
    ov.querySelector(".chart-expand-close").onclick = close;
    ov.onclick = (ev) => { if (ev.target === ov) close(); };
    document.body.appendChild(ov);
    applyModalZoom(1.0);
  }

  function mountDiagramViewport(container, title, subtitle, svg, altText, opts = {}) {
    const origW = Number(svg.dataset.origW || svg.getAttribute("width") || 600);
    const origH = Number(svg.dataset.origH || svg.getAttribute("height") || 320);
    let zoom = 1.0;

    const head = document.createElement("div");
    head.className = "canvas-card-head";
    head.innerHTML =
      `<div><strong>${esc(title || "Diagram")}</strong>${subtitle ? `<div class="canvas-sub">${esc(subtitle)}</div>` : ""}</div>` +
      `<div class="canvas-actions">` +
      `<button type="button" class="tiny-btn act-fit" title="Fit diagram to viewport">Fit</button>` +
      `<button type="button" class="tiny-btn act-zout" title="Zoom out">−</button>` +
      `<span class="diagram-zoom-pct">100%</span>` +
      `<button type="button" class="tiny-btn act-zin" title="Zoom in">+</button>` +
      `<button type="button" class="tiny-btn act-zreset" title="Reset to crisp 100% scale">Reset</button>` +
      `<button type="button" class="tiny-btn act-expand" title="Expand fullscreen inspector">Expand</button>` +
      `<button type="button" class="tiny-btn act-svg">Export SVG</button>` +
      `<button type="button" class="tiny-btn act-png">Export PNG</button>` +
      `</div>`;

    const vp = document.createElement("div");
    vp.className = "diagram-viewport";
    vp.setAttribute("tabindex", "0");
    const stage = document.createElement("div");
    stage.className = "diagram-stage";
    stage.appendChild(svg);
    vp.appendChild(stage);

    const pctEl = head.querySelector(".diagram-zoom-pct");
    const setZoom = (nextZ) => {
      zoom = Math.max(0.25, Math.min(2.2, Number(nextZ) || 1.0));
      svg.setAttribute("width", String(Math.round(origW * zoom)));
      svg.setAttribute("height", String(Math.round(origH * zoom)));
      pctEl.textContent = `${Math.round(zoom * 100)}%`;
    };

    head.querySelector(".act-zout").onclick = () => setZoom(zoom - 0.15);
    head.querySelector(".act-zin").onclick = () => setZoom(zoom + 0.15);
    head.querySelector(".act-zreset").onclick = () => {
      setZoom(1.0);
      vp.scrollLeft = 0;
      vp.scrollTop = 0;
    };
    head.querySelector(".act-fit").onclick = () => {
      const availW = Math.max(220, (vp.clientWidth || container.clientWidth || 320) - 16);
      const availH = Math.max(180, (vp.clientHeight || 420) - 16);
      setZoom(Math.min(1.0, availW / origW, availH / origH));
    };
    head.querySelector(".act-expand").onclick = () => openDiagramExpandModal(title, svg, subtitle);
    head.querySelector(".act-svg").onclick = () => {
      const safe = String(title || "diagram").toLowerCase().replace(/[^a-z0-9]+/g, "_").slice(0, 32);
      downloadSvg(svg, `aria_${safe || "diagram"}.svg`);
    };
    head.querySelector(".act-png").onclick = () => {
      const safe = String(title || "diagram").toLowerCase().replace(/[^a-z0-9]+/g, "_").slice(0, 32);
      downloadPng(svg, `aria_${safe || "diagram"}.png`);
    };
    vp.addEventListener("wheel", (ev) => {
      if (!ev.ctrlKey && !ev.metaKey) return;
      ev.preventDefault();
      setZoom(zoom + (ev.deltaY < 0 ? 0.12 : -0.12));
    }, { passive: false });

    // Drag-to-pan on background viewport (leaving nodes clickable)
    let panState = null;
    const panAbort = new AbortController();
    vp.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 || ev.target.closest?.(".fc-node-hit")) return;
      panState = { sx: ev.clientX, sy: ev.clientY, sl: vp.scrollLeft, st: vp.scrollTop };
      vp.classList.add("is-panning");
    });
    window.addEventListener("mousemove", (ev) => {
      if (!vp.isConnected) { panAbort.abort(); return; }
      if (!panState) return;
      if (ev.buttons === 0) {
        panState = null;
        vp.classList.remove("is-panning");
        return;
      }
      vp.scrollLeft = panState.sl - (ev.clientX - panState.sx);
      vp.scrollTop = panState.st - (ev.clientY - panState.sy);
    }, { signal: panAbort.signal });
    window.addEventListener("mouseup", () => {
      if (!vp.isConnected) { panAbort.abort(); return; }
      if (panState) {
        panState = null;
        vp.classList.remove("is-panning");
      }
    }, { signal: panAbort.signal });

    container.appendChild(head);
    if (opts.notice) {
      const banner = document.createElement("div");
      banner.className = "canvas-notice-card";
      banner.textContent = opts.notice;
      container.appendChild(banner);
    }
    container.appendChild(vp);

    if (opts.nodeDetails) {
      const detailBar = document.createElement("div");
      detailBar.className = "diagram-node-detail";
      detailBar.innerHTML = `<span class="muted">Click any step box to inspect full text and branch connections.</span>`;
      container.appendChild(detailBar);

      const selectNode = (nid) => {
        svg.querySelectorAll(".fc-node-hit").forEach((el) => {
          el.classList.toggle("is-selected", el.dataset.nodeId === nid);
        });
        const info = opts.nodeDetails.get(nid);
        if (!info) return;
        const inc = info.incoming.length
          ? `<div class="diag-detail-rel"><strong>From:</strong> ${info.incoming.map((x) => `<span>${esc(x)}</span>`).join(", ")}</div>`
          : "";
        const out = info.outgoing.length
          ? `<div class="diag-detail-rel"><strong>To:</strong> ${info.outgoing.map((x) => `<span>${esc(x)}</span>`).join(", ")}</div>`
          : "";
        const extra = info.detail ? `<div class="diag-detail-note">${esc(info.detail)}</div>` : "";
        detailBar.innerHTML =
          `<div class="diag-detail-title">${esc(info.label)} <span class="diag-detail-badge">${esc(info.shape || "step")}</span></div>` +
          extra + inc + out;
      };
      svg.querySelectorAll(".fc-node-hit").forEach((el) => {
        el.addEventListener("click", () => selectNode(el.dataset.nodeId));
        el.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            selectNode(el.dataset.nodeId);
          }
        });
      });
    }

    if (altText) {
      const d = document.createElement("div");
      d.className = "canvas-alt-note";
      d.textContent = altText;
      container.appendChild(d);
    }
    setZoom(1.0);
    // Defensively expand viewBox if curves/self-loops/labels extend outside nominal bounds,
    // and auto-fit oversized diagrams to container width (and reasonable height) on mount.
    requestAnimationFrame(() => {
      try {
        const bb = svg.getBBox();
        if (bb && bb.width > 0 && bb.height > 0) {
          const pad = 16;
          const vbParts = String(svg.getAttribute("viewBox") || `0 0 ${origW} ${origH}`).trim().split(/\s+/).map(Number);
          const minX = Math.min(vbParts[0] || 0, Math.floor(bb.x - pad));
          const minY = Math.min(vbParts[1] || 0, Math.floor(bb.y - pad));
          const maxX = Math.max((vbParts[0] || 0) + (vbParts[2] || origW), Math.ceil(bb.x + bb.width + pad));
          const maxY = Math.max((vbParts[1] || 0) + (vbParts[3] || origH), Math.ceil(bb.y + bb.height + pad));
          const nW = maxX - minX, nH = maxY - minY;
          if (minX !== (vbParts[0] || 0) || minY !== (vbParts[1] || 0) || nW !== (vbParts[2] || origW) || nH !== (vbParts[3] || origH)) {
            svg.setAttribute("viewBox", `${minX} ${minY} ${nW} ${nH}`);
            svg.dataset.origW = String(nW);
            svg.dataset.origH = String(nH);
          }
        }
      } catch (_) {}
      const effW = Number(svg.dataset.origW || origW);
      const effH = Number(svg.dataset.origH || origH);
      const availW = Math.max(220, (vp.clientWidth || container.clientWidth || 320) - 16);
      const availH = Math.max(360, Math.min(540, window.innerHeight * 0.65) - 16);
      const ratioW = effW > availW * 1.04 ? (availW / effW) : 1.0;
      const ratioH = effH > availH * 1.08 && effH <= availH * 2.0 ? (availH / effH) : 1.0;
      const target = Math.min(1.0, ratioW, ratioH);
      if (target < 0.99) {
        const minFit = window.innerWidth <= 768 ? 0.25 : 0.52;
        setZoom(Math.max(minFit, target));
      }
    });
  }

  // ── Structural & Algorithm Diagrams ───────────────────────────────────────

  function insertBst(r, val) {
    if (!r) return { val, left: null, right: null };
    const nv = Number(val), rv = Number(r.val), goL = !Number.isNaN(nv) && !Number.isNaN(rv) ? nv <= rv : String(val) <= String(r.val);
    if (goL) r.left = insertBst(r.left, val); else r.right = insertBst(r.right, val);
    return r;
  }
  const buildLevelTree = (vals, i = 0) => i >= vals.length || vals[i] == null ? null : { val: vals[i], left: buildLevelTree(vals, 2 * i + 1), right: buildLevelTree(vals, 2 * i + 2) };
  const treeDepth = (n) => n ? 1 + Math.max(treeDepth(n.left), treeDepth(n.right)) : 0;

  function renderTreeSvg(data, kind) {
    const rawVals = (Array.isArray(data.values) && data.values.length ? data.values : Array.isArray(data.items) && data.items.length ? data.items : kind === "heap" ? [95, 78, 82, 40, 61, 55, 70] : [50, 30, 70, 20, 40, 60, 80]).slice(0, 15);
    let root = null;
    if (kind === "bst" || kind === "avl_tree") rawVals.forEach((v) => { root = insertBst(root, v); });
    else root = buildLevelTree(rawVals, 0);

    // Assign collision-free inorder horizontal slots across all reachable nodes
    const laidOut = [];
    let slotCursor = 0;
    const assignSlots = (n, lvl) => {
      if (!n || lvl > 5) return null;
      const leftRec = assignSlots(n.left, lvl + 1);
      const lbl = String(n.val);
      const disp = lbl.length <= 16 ? lbl : (lbl.slice(0, 15) + "…");
      const tw = measureTextPx(disp, 13);
      const w = Math.max(46, Math.min(132, Math.ceil(tw + 24)));
      const h = 44;
      const rec = { n, lbl, disp, lvl, slot: slotCursor++, w, h, leftRec, rightRec: null };
      laidOut.push(rec);
      rec.rightRec = assignSlots(n.right, lvl + 1);
      return rec;
    };
    const rootRec = assignSlots(root, 1);
    const maxWNode = laidOut.reduce((m, r) => Math.max(m, r.w), 48);
    const slotW = Math.max(60, maxWNode + 16);
    const padX = 44;
    const lH = 82;
    const maxLvl = laidOut.reduce((m, r) => Math.max(m, r.lvl), 1);
    const W = Math.max(540, padX * 2 + Math.max(1, laidOut.length) * slotW);
    const H = Math.max(240, maxLvl * lH + 56);
    laidOut.forEach((r) => {
      r.x = padX + r.slot * slotW + slotW / 2;
      r.y = 52 + (r.lvl - 1) * lH;
    });

    const svg = makeSvg(W, H, data.title || kind);
    let eS = "", nS = "";
    const hl = String(data.highlight || "").trim();
    const drawEdges = (r) => {
      if (!r) return;
      [r.leftRec, r.rightRec].forEach((ch) => {
        if (!ch) return;
        const dx = ch.x - r.x, dy = ch.y - r.y, dist = Math.hypot(dx, dy) || 1;
        const r1 = r.w <= 56 ? r.w / 2 : Math.min(r.w / 2, r.h / 2) + 2;
        const r2 = ch.w <= 56 ? ch.w / 2 : Math.min(ch.w / 2, ch.h / 2) + 2;
        const sx = r.x + (dx / dist) * r1, sy = r.y + (dy / dist) * r1;
        const ex = ch.x - (dx / dist) * r2, ey = ch.y - (dy / dist) * r2;
        eS += svgLn(sx.toFixed(1), sy.toFixed(1), ex.toFixed(1), ey.toFixed(1));
        drawEdges(ch);
      });
    };
    drawEdges(rootRec);
    laidOut.forEach((r) => {
      const cls = hl && r.lbl === hl ? "diag-node-circle active" : r.lvl === 1 ? "diag-node-circle root" : "diag-node-circle";
      if (r.w <= 56) {
        const rad = Math.round(r.w / 2);
        nS += `<circle cx="${r.x.toFixed(1)}" cy="${r.y.toFixed(1)}" r="${rad}" class="${cls}"/><title>${esc(r.lbl)}</title>` +
          svgTxt(r.x, r.y + 4.5, esc(r.disp), "diag-node-text") +
          (r.lvl === 1 ? svgTxt(r.x, r.y - rad - 8, "root") : "");
      } else {
        const bx = r.x - r.w / 2, by = r.y - r.h / 2;
        nS += `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${r.w}" height="${r.h}" rx="20" class="${cls}"/><title>${esc(r.lbl)}</title>` +
          svgTxt(r.x, r.y + 4.5, esc(r.disp), "diag-node-text") +
          (r.lvl === 1 ? svgTxt(r.x, by - 8, "root") : "");
      }
    });
    svg.innerHTML = `<g>${eS}</g><g>${nS}</g>`;
    return { svg, alt: `${data.title || kind}: nodes [${rawVals.join(", ")}]` };
  }

  function renderLinkedListSvg(data, doubly) {
    const items = (data.items && data.items.length ? data.items : ["12", "25", "48"]).slice(0, 12);
    const sideW = doubly ? 44 : 0;
    const ptrW = doubly ? 0 : 34;
    const minNeeded = Math.max(...items.map((x) => Math.ceil(measureTextPx(String(x), 13.5))));
    const cellW = Math.min(260, doubly ? Math.max(158, minNeeded + sideW * 2 + 28) : Math.max(118, minNeeded + ptrW + 28));
    const gap = 36, nullW = 76;
    const W = Math.max(560, 48 + items.length * (cellW + gap) + nullW + 24);
    const svg = makeSvg(W, 160, data.title || "Linked List");
    const uid = nextDiagUid(), mR = `diag_${uid}_arrowR`, mL = `diag_${uid}_arrowL`;
    let out = arrowDef(mR, 7, 8) + `<defs><marker id="${mL}" markerWidth="8" markerHeight="8" refX="1" refY="4" orient="auto"><path d="M8,0 L0,4 L8,8 Z" class="diag-arrowhead"/></marker></defs>`;

    items.forEach((item, i) => {
      const x = 24 + i * (cellW + gap), y = 56, h = 48;
      out += `<rect x="${x}" y="${y}" width="${cellW}" height="${h}" rx="7" class="diag-box"/><title>${esc(String(item))}</title>`;
      if (doubly) {
        const s1 = x + sideW, s2 = x + cellW - sideW;
        out += svgLn(s1, y, s1, y + h, "diag-divider") + svgLn(s2, y, s2, y + h, "diag-divider");
        out += svgTxt(x + sideW / 2, y + 28, "prev") + svgTxt(x + cellW / 2, y + 28, esc(String(item)), "diag-node-text") + svgTxt(x + cellW - sideW / 2, y + 28, "next");
      } else {
        const sp = x + cellW - ptrW;
        out += svgLn(sp, y, sp, y + h, "diag-divider") + svgTxt(x + (cellW - ptrW) / 2, y + 29, esc(String(item)), "diag-node-text") + `<circle cx="${sp + ptrW / 2}" cy="${y + h / 2}" r="4" class="diag-dot"/>`;
      }
      if (i === 0) out += svgTxt(x + cellW / 2, y - 12, "HEAD", "diag-accent-label");
      const ax1 = x + cellW, ax2 = ax1 + gap - 4;
      if (doubly && i < items.length - 1) out += svgLn(ax1, y + 16, ax2, y + 16, "diag-edge", ` marker-end="url(#${mR})"`) + svgLn(ax1 + 4, y + 32, ax1 + gap, y + 32, "diag-edge", ` marker-start="url(#${mL})"`);
      else out += svgLn(ax1, y + h / 2, ax2, y + h / 2, "diag-edge", ` marker-end="url(#${mR})"`);
    });

    const nx = 24 + items.length * (cellW + gap);
    out += svgBox(nx, 60, nullW, 40, "NULL", "diag-box-muted", "diag-label-muted", 6);
    svg.innerHTML = out;
    return { svg, alt: `${doubly ? "Doubly" : "Singly"} Linked List: ${items.join(" -> ")} -> NULL` };
  }

  function renderStackSvg(data) {
    const items = (data.items && data.items.length ? data.items : ["10", "20", "30"]).slice(0, 12);
    const bw = Math.max(170, Math.min(280, Math.max(...items.map((x) => Math.ceil(measureTextPx(String(x), 13.5) + 40)))));
    const W = Math.max(540, bw + 260), itemH = 42, H = Math.max(230, items.length * (itemH + 8) + 78), svg = makeSvg(W, H, data.title || "Stack (LIFO)");
    const bx = Math.round((W - bw) / 2) - 24, baseY = H - 30, topBoxY = baseY - (items.length * (itemH + 6) + 20);
    let out = `<path d="M ${bx - 8} ${topBoxY} L ${bx - 8} ${baseY} L ${bx + bw + 8} ${baseY} L ${bx + bw + 8} ${topBoxY}" class="diag-bucket"/>`;
    items.forEach((item, i) => {
      const y = baseY - 10 - (i + 1) * itemH - i * 6, isTop = i === items.length - 1;
      out += svgBox(bx, y, bw, itemH, String(item), isTop ? "diag-box active" : "diag-box") + svgTxt(bx - 24, y + 26, `[${i}]`, "diag-label-muted", "end") + (isTop ? svgTxt(bx + bw + 24, y + 26, "← TOP (Push/Pop)", "diag-accent-label", "start") : "");
    });
    svg.innerHTML = out;
    return { svg, alt: `Stack bottom-to-top: [${items.join(", ")}]` };
  }

  function renderQueueOrArraySvg(data, isQueue) {
    const rawList = (data.items && data.items.length) ? data.items : (!isQueue && data.values && data.values.length) ? data.values.map(String) : (isQueue ? ["A", "B", "C", "D"] : ["10", "20", "30", "40", "50"]);
    const items = rawList.slice(0, 14), hiSet = new Set(Array.isArray(data.highlighted_indices) ? data.highlighted_indices.map(Number) : []);
    const bw = Math.max(88, Math.min(168, Math.max(...items.map((x) => Math.ceil(measureTextPx(String(x), 13.5) + 26)))));
    const W = Math.max(540, items.length * (bw + 8) + 90), svg = makeSvg(W, 160, data.title || (isQueue ? "Queue (FIFO)" : "Array")), x0 = 42, y0 = 58;
    let out = items.map((item, i) => {
      const x = x0 + i * (bw + 6);
      return svgBox(x, y0, bw, 48, String(item), `diag-box${hiSet.has(i) ? " diag-box-hi" : ""}`) + `<text x="${x + bw / 2}" y="${y0 + 68}" text-anchor="middle" class="diag-label-muted">[${i}]</text>`;
    }).join("");
    if (isQueue && items.length) {
      out += `<text x="${x0 + bw / 2}" y="${y0 - 16}" text-anchor="middle" class="diag-accent-label">FRONT (Dequeue) ↓</text><text x="${x0 + (items.length - 1) * (bw + 6) + bw / 2}" y="${y0 - 16}" text-anchor="middle" class="diag-accent-label">REAR (Enqueue) ↓</text>`;
    }
    svg.innerHTML = out;
    return { svg, alt: `${isQueue ? "Queue" : "Array"}: [${items.join(", ")}]` };
  }

  function renderGraphSvg(data) {
    const nodes = Array.isArray(data.nodes) ? data.nodes.slice(0, 24) : [], edges = Array.isArray(data.edges) ? data.edges.slice(0, 48) : [];
    if (!nodes.length) return renderProcessOrPipelineSvg(data, "graph");
    const boxSizes = nodes.map((n, idx) => {
      const lbl = String(n.label || n.id || `N${idx + 1}`);
      const lines = wrapLabelLines(lbl, 180, 13, 3);
      const tw = Math.max(...lines.map((l) => measureTextPx(l, 13)), 64);
      return { lines, w: Math.max(118, Math.ceil(tw + 28)), h: Math.max(42, lines.length * 18 + 18) };
    });
    const perimNeed = boxSizes.reduce((s, b) => s + Math.hypot(b.w, b.h) + 36, 0);
    const maxBW = Math.max(...boxSizes.map((b) => b.w));
    const maxBH = Math.max(...boxSizes.map((b) => b.h));
    const radius = Math.max(165, Math.round(perimNeed / (2 * Math.PI)));
    const W = Math.max(680, Math.round(radius * 2 + maxBW + 140));
    const H = Math.max(380, Math.round(radius * 1.65 + maxBH + 130));
    const svg = makeSvg(W, H, data.title || "Relationship Graph"), cx = W / 2, cy = H / 2, pos = {};
    nodes.forEach((n, idx) => {
      const ang = -Math.PI / 2 + (idx / nodes.length) * Math.PI * 2;
      const b = boxSizes[idx];
      pos[n.id || `n${idx + 1}`] = {
        x: nodes.length === 1 ? cx : cx + radius * Math.cos(ang),
        y: nodes.length === 1 ? cy : cy + radius * 0.78 * Math.sin(ang),
        w: b.w,
        h: b.h,
        lines: b.lines,
        label: n.label || n.id || `N${idx + 1}`,
      };
    });

    const rectBorderPt = (box, dx, dy, pad = 2) => {
      const adx = Math.abs(dx), ady = Math.abs(dy);
      if (adx < 1e-4 && ady < 1e-4) return [box.x, box.y];
      const sx = adx > 1e-4 ? (box.w / 2 + pad) / adx : Infinity;
      const sy = ady > 1e-4 ? (box.h / 2 + pad) / ady : Infinity;
      const t = Math.min(sx, sy);
      return [box.x + dx * t, box.y + dy * t];
    };
    const nodeRects = Object.values(pos).map((p) => ({
      x1: p.x - p.w / 2 - 4, y1: p.y - p.h / 2 - 4, x2: p.x + p.w / 2 + 4, y2: p.y + p.h / 2 + 4,
    }));
    const placedPills = [];
    const edgeSamples = [];
    const hitsObstacle = (rx, ry, rw, rh, ownEdgeIdx = -1) => {
      const ax1 = rx - rw / 2, ay1 = ry - rh / 2, ax2 = rx + rw / 2, ay2 = ry + rh / 2;
      if (nodeRects.some((r) => ax1 < r.x2 && ax2 > r.x1 && ay1 < r.y2 && ay2 > r.y1)) return true;
      if (placedPills.some((r) => ax1 < r.x2 + 5 && ax2 > r.x1 - 5 && ay1 < r.y2 + 5 && ay2 > r.y1 - 5)) return true;
      for (let ei = 0; ei < edgeSamples.length; ei++) {
        if (ei === ownEdgeIdx) continue;
        if (edgeSamples[ei].some(([px, py]) => px > ax1 - 3 && px < ax2 + 3 && py > ay1 - 3 && py < ay2 + 3)) return true;
      }
      return false;
    };

    const edgeCounts = new Map();
    edges.forEach((e) => {
      const key = [e.from, e.to].sort().join("<->");
      edgeCounts.set(key, (edgeCounts.get(key) || 0) + 1);
    });
    const edgeSeen = new Map();
    const mGr = `diag_${nextDiagUid()}_grArrow`;
    let out = arrowDef(mGr);
    let labelsOut = "";
    const edgeDrawMeta = [];

    edges.forEach((e) => {
      const a = pos[e.from], b = pos[e.to];
      if (!a || !b) return;
      const dirMarker = e.directed === false ? "" : ` marker-end="url(#${mGr})"`;
      const dash = e.dashed ? ' stroke-dasharray="5 4"' : "";

      if (e.from === e.to) {
        // Outward self-loop oriented away from graph center so it never collides with interior edges
        const ox = a.x - cx, oy = a.y - cy;
        const baseAng = (Math.abs(ox) < 4 && Math.abs(oy) < 4) ? -Math.PI / 2 : Math.atan2(oy, ox);
        const startAng = baseAng - 0.35, endAng = baseAng + 0.35;
        const [sx, sy] = rectBorderPt(a, Math.cos(startAng), Math.sin(startAng), 0);
        const [ex, ey] = rectBorderPt(a, Math.cos(endAng), Math.sin(endAng), 4);
        const pull = 58;
        const c1x = sx + Math.cos(startAng - 0.25) * pull, c1y = sy + Math.sin(startAng - 0.25) * pull;
        const c2x = ex + Math.cos(endAng + 0.25) * pull, c2y = ey + Math.sin(endAng + 0.25) * pull;
        out += `<path d="M ${sx.toFixed(1)},${sy.toFixed(1)} C ${c1x.toFixed(1)},${c1y.toFixed(1)} ${c2x.toFixed(1)},${c2y.toFixed(1)} ${ex.toFixed(1)},${ey.toFixed(1)}" class="diag-edge"${dash}${dirMarker}/>`;
        const apexX = (sx + c1x * 3 + c2x * 3 + ex) / 8;
        const apexY = (sy + c1y * 3 + c2y * 3 + ey) / 8;
        const samples = [[sx, sy], [apexX, apexY], [ex, ey]];
        const eIdx = edgeSamples.length;
        edgeSamples.push(samples);
        if (e.label) {
          edgeDrawMeta.push({ label: e.label, isLoop: true, eIdx, cx: apexX + Math.cos(baseAng) * 14, cy: apexY + Math.sin(baseAng) * 14, nx: Math.cos(baseAng), ny: Math.sin(baseAng) });
        }
        return;
      }

      const pairKey = [e.from, e.to].sort().join("<->");
      const occ = edgeSeen.get(pairKey) || 0;
      edgeSeen.set(pairKey, occ + 1);
      const multi = (edgeCounts.get(pairKey) || 1) > 1;
      const dx = b.x - a.x, dy = b.y - a.y, dist = Math.hypot(dx, dy) || 1;
      const nx = -dy / dist, ny = dx / dist;
      const curveMag = multi ? ((occ % 2 === 0 ? 1 : -1) * (30 + Math.floor(occ / 2) * 20)) : 16;
      const portOff = multi ? ((occ % 2 === 0 ? 1 : -1) * 10) : 0;
      const [x1, y1] = rectBorderPt({ x: a.x + nx * portOff, y: a.y + ny * portOff, w: a.w, h: a.h }, dx, dy, 0);
      const [x2, y2] = rectBorderPt({ x: b.x + nx * portOff, y: b.y + ny * portOff, w: b.w, h: b.h }, -dx, -dy, 5);
      const ctrlX = (x1 + x2) / 2 + nx * curveMag;
      const ctrlY = (y1 + y2) / 2 + ny * curveMag;
      out += `<path d="M ${x1.toFixed(1)},${y1.toFixed(1)} Q ${ctrlX.toFixed(1)},${ctrlY.toFixed(1)} ${x2.toFixed(1)},${y2.toFixed(1)}" class="diag-edge"${dash}${dirMarker}/>`;
      const samples = [];
      for (let st = 1; st <= 9; st++) {
        const u = st / 10;
        samples.push([
          (1 - u) * (1 - u) * x1 + 2 * (1 - u) * u * ctrlX + u * u * x2,
          (1 - u) * (1 - u) * y1 + 2 * (1 - u) * u * ctrlY + u * u * y2,
        ]);
      }
      const eIdx = edgeSamples.length;
      edgeSamples.push(samples);
      if (e.label) {
        edgeDrawMeta.push({ label: e.label, isLoop: false, eIdx, x1, y1, x2, y2, ctrlX, ctrlY, nx, ny });
      }
    });

    edgeDrawMeta.forEach((em) => {
      const lw = Math.ceil(measureTextPx(em.label, 11.5) + 14);
      const lh = 20;
      const candidates = em.isLoop
        ? [[em.cx, em.cy], [em.cx + em.nx * 16, em.cy + em.ny * 16], [em.cx - em.ny * 24, em.cy + em.nx * 24], [em.cx + em.ny * 24, em.cy - em.nx * 24]]
        : [0.42, 0.58, 0.30, 0.70, 0.5].flatMap((u) => {
            const bx = (1 - u) * (1 - u) * em.x1 + 2 * (1 - u) * u * em.ctrlX + u * u * em.x2;
            const by = (1 - u) * (1 - u) * em.y1 + 2 * (1 - u) * u * em.ctrlY + u * u * em.y2;
            return [[bx, by], [bx + em.nx * 18, by + em.ny * 18], [bx - em.nx * 18, by - em.ny * 18]];
          });
      let pick = candidates[0];
      for (const [cxp, cyp] of candidates) {
        if (!hitsObstacle(cxp, cyp, lw, lh, em.eIdx)) { pick = [cxp, cyp]; break; }
      }
      const [mx, my] = pick;
      placedPills.push({ x1: mx - lw / 2, y1: my - lh / 2, x2: mx + lw / 2, y2: my + lh / 2 });
      labelsOut += `<rect x="${(mx - lw / 2).toFixed(1)}" y="${(my - lh / 2).toFixed(1)}" width="${lw}" height="${lh}" rx="4" class="diag-edge-pill"/>` + svgTxt(mx, my + 3.5, esc(em.label), "diag-accent-label");
    });
    Object.values(pos).forEach((p) => {
      const x = p.x - p.w / 2, y = p.y - p.h / 2;
      out += `<g><rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${p.w}" height="${p.h}" rx="8" class="diag-box"/><title>${esc(p.label)}</title>${svgMultilineText(p.x, p.y, p.lines, "diag-node-text", 17.5)}</g>`;
    });
    svg.innerHTML = out + labelsOut;
    return { svg, alt: `Graph diagram with ${nodes.length} nodes and ${edges.length} edges` };
  }

  function renderBlockDiagramSvg(data) {
    const nodes = Array.isArray(data.nodes) ? data.nodes.slice(0, 20) : [];
    const edges = Array.isArray(data.edges) ? data.edges.slice(0, 36) : [];
    if (!nodes.length) return renderProcessOrPipelineSvg(data, "block_diagram");

    const map = new Map();
    nodes.forEach((n, idx) => {
      const id = String(n.id || `b${idx + 1}`);
      const lbl = String(n.label || id);
      const shape = String(n.shape || "rect").toLowerCase();
      const isJunc = shape === "junction" || shape === "circle" || /^[Σ+\-sum]$/i.test(lbl.trim());
      const lines = isJunc ? [lbl.trim() || "Σ"] : wrapLabelLines(lbl, 160, 12.5, 3);
      const tw = isJunc ? 24 : Math.max(...lines.map((l) => measureTextPx(l, 12.5)), 56);
      map.set(id, {
        id, lbl, shape: isJunc ? "junction" : "rect", lines,
        w: isJunc ? 44 : Math.max(108, Math.ceil(tw + 26)),
        h: isJunc ? 44 : Math.max(44, lines.length * 17 + 16),
        rank: 0, row: 0,
      });
    });

    const backEdges = new Set();
    const adj = new Map([...map.keys()].map((id) => [id, []]));
    edges.forEach((e) => { if (map.has(e.from) && map.has(e.to)) adj.get(e.from).push(e.to); });
    const vis = new Set(), stk = new Set();
    const dfs = (u) => {
      vis.add(u); stk.add(u);
      for (const v of (adj.get(u) || [])) {
        if (!vis.has(v)) dfs(v);
        else if (stk.has(v)) backEdges.add(`${u}=>${v}`);
      }
      stk.delete(u);
    };
    map.forEach((_, id) => { if (!vis.has(id)) dfs(id); });
    for (let pass = 0; pass < map.size; pass++) {
      edges.forEach((e) => {
        if (!map.has(e.from) || !map.has(e.to) || backEdges.has(`${e.from}=>${e.to}`)) return;
        const a = map.get(e.from), b = map.get(e.to);
        if (b.rank <= a.rank) b.rank = a.rank + 1;
      });
    }
    const maxR = Math.max(0, ...[...map.values()].map((n) => n.rank));
    const cols = new Map();
    map.forEach((n) => {
      if (!cols.has(n.rank)) cols.set(n.rank, []);
      n.row = cols.get(n.rank).length;
      cols.get(n.rank).push(n);
    });

    const gapX = 64, padX = 48, padY = 48;
    const rankW = [], rankCX = [];
    let curX = padX;
    for (let r = 0; r <= maxR; r++) {
      const col = cols.get(r) || [];
      rankW[r] = Math.max(...col.map((n) => n.w), 80);
      rankCX[r] = curX + rankW[r] / 2;
      curX += rankW[r] + (r < maxR ? gapX : 0);
    }
    const maxRows = Math.max(1, ...[...cols.values()].map((c) => c.length));
    const fbCount = backEdges.size;
    const W = Math.max(600, curX + padX);
    const H = Math.max(230, padY * 2 + maxRows * 74 + (fbCount ? 64 : 0));
    const baseY = padY + 34;

    map.forEach((n) => {
      n.cx = rankCX[n.rank];
      n.cy = baseY + n.row * 76;
    });

    const maxNodeBot = Math.max(...[...map.values()].map((n) => n.cy + n.h / 2));
    const maxRowsFinal = Math.max(1, ...[...cols.values()].map((c) => c.length));
    const fbCountFinal = backEdges.size;
    let H_final = Math.max(H, maxNodeBot + (fbCountFinal ? 54 + fbCountFinal * 38 : 44));
    const mBd = `diag_${nextDiagUid()}_bdArrow`;
    let out = arrowDef(mBd), lblSvg = "", fbLane = 0;
    edges.forEach((e) => {
      const a = map.get(e.from), b = map.get(e.to);
      if (!a || !b) return;
      const isBack = backEdges.has(`${e.from}=>${e.to}`) || a.rank >= b.rank;
      const dash = e.dashed ? ' stroke-dasharray="5 4"' : "";
      const marker = e.directed === false ? "" : ` marker-end="url(#${mBd})"`;
      if (!isBack && a.row === b.row && (b.rank - a.rank === 1 || ![...map.values()].some((m) => m.row === a.row && m.rank > a.rank && m.rank < b.rank))) {
        const x1 = a.cx + a.w / 2, x2 = b.cx - b.w / 2 - 2;
        out += `<line x1="${x1.toFixed(1)}" y1="${a.cy.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${b.cy.toFixed(1)}" class="diag-edge"${dash}${marker}/>`;
        if (e.label) {
          const mx = (x1 + x2) / 2, my = a.cy - 18, lw = Math.ceil(measureTextPx(e.label, 11) + 12);
          lblSvg += `<rect x="${(mx - lw / 2).toFixed(1)}" y="${(my - 10).toFixed(1)}" width="${lw}" height="18" rx="4" class="diag-edge-pill"/>` + svgTxt(mx, my + 2.5, esc(e.label), "diag-accent-label");
        }
      } else if (isBack || (!isBack && a.row === b.row && b.rank - a.rank > 1)) {
        const dropY = maxNodeBot + 34 + fbLane * 36;
        fbLane++;
        if (dropY + 28 > H_final) H_final = dropY + 28;
        const x1 = a.cx, y1 = a.cy + a.h / 2, x2 = b.cx, y2 = b.cy + b.h / 2 + 2;
        out += `<path d="M ${x1.toFixed(1)},${y1.toFixed(1)} L ${x1.toFixed(1)},${dropY.toFixed(1)} L ${x2.toFixed(1)},${dropY.toFixed(1)} L ${x2.toFixed(1)},${y2.toFixed(1)}" class="diag-edge"${dash}${marker}/>`;
        if (e.label) {
          const mx = (x1 + x2) / 2, lw = Math.ceil(measureTextPx(e.label, 11) + 12);
          lblSvg += `<rect x="${(mx - lw / 2).toFixed(1)}" y="${(dropY - 10).toFixed(1)}" width="${lw}" height="19" rx="4" class="diag-edge-pill"/>` + svgTxt(mx, dropY + 3, esc(e.label), "diag-accent-label");
        }
      } else {
        const x1 = a.cx + a.w / 2, y1 = a.cy, x2 = b.cx - b.w / 2 - 2, y2 = b.cy, mx = (x1 + x2) / 2;
        out += `<path d="M ${x1.toFixed(1)},${y1.toFixed(1)} L ${mx.toFixed(1)},${y1.toFixed(1)} L ${mx.toFixed(1)},${y2.toFixed(1)} L ${x2.toFixed(1)},${y2.toFixed(1)}" class="diag-edge"${dash}${marker}/>`;
        if (e.label) {
          const ly = (y1 + y2) / 2, lw = Math.ceil(measureTextPx(e.label, 11) + 12);
          lblSvg += `<rect x="${(mx - lw / 2).toFixed(1)}" y="${(ly - 10).toFixed(1)}" width="${lw}" height="18" rx="4" class="diag-edge-pill"/>` + svgTxt(mx, ly + 2.5, esc(e.label), "diag-accent-label");
        }
      }
    });

    map.forEach((n) => {
      if (n.shape === "junction") {
        out += `<g><circle cx="${n.cx.toFixed(1)}" cy="${n.cy.toFixed(1)}" r="20" class="diag-node-circle active"/><title>${esc(n.lbl)}</title>${svgTxt(n.cx, n.cy + 4.5, esc(n.lines[0]), "diag-node-text")}</g>`;
      } else {
        const x = n.cx - n.w / 2, y = n.cy - n.h / 2;
        out += `<g><rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${n.w}" height="${n.h}" rx="7" class="diag-box"/><title>${esc(n.lbl)}</title>${svgMultilineText(n.cx, n.cy, n.lines, "diag-node-text", 17)}</g>`;
      }
    });

    const svg = makeSvg(W, H_final, data.title || "Block Diagram");
    svg.innerHTML = out + lblSvg;
    return { svg, alt: `Block diagram with ${nodes.length} blocks and ${edges.length} connections` };
  }

  function renderHashTableSvg(data) {
    const items = (data.items && data.items.length ? data.items : ["k1→B0", "k2→B2", "k3→B2", "k4→B4"]).slice(0, 16);
    const cellW = Math.max(112, Math.min(188, Math.max(...items.map((x) => Math.ceil(measureTextPx(String(x), 13) + 28)))));
    const buckets = [0, 1, 2, 3, 4];
    const bucketMatches = buckets.map((b) => items.filter((it, j) => it.includes(`B${b}`) || (!/B\d/.test(it) && j % 5 === b)));
    const maxChainCap = 6;
    const maxShown = Math.max(1, ...bucketMatches.map((m) => Math.min(m.length, maxChainCap)));
    const hasMore = bucketMatches.some((m) => m.length > maxChainCap);
    const svgW = Math.max(620, 240 + maxShown * (cellW + 24) + (hasMore ? 84 : 24));
    const svg = makeSvg(svgW, 290, data.title || "Hash Table");
    const mHt = `diag_${nextDiagUid()}_htArrow`;
    let out = arrowDef(mHt) + svgTxt(97, 26, "Hash Buckets") + svgTxt(216 + (maxShown * (cellW + 24) - 24) / 2, 26, "Mapped Entries (Chaining)");
    buckets.forEach((b, idx) => {
      const y = 46 + idx * 46;
      out += svgBox(40, y, 114, 36, `Bucket ${b}`, "diag-box", "diag-node-text", 5);
      const matched = bucketMatches[idx];
      const shown = matched.slice(0, maxChainCap);
      let curX = 216;
      if (shown.length) {
        out += svgLn(154, y + 18, curX - 4, y + 18, "diag-edge", ` marker-end="url(#${mHt})"`);
        shown.forEach((m, mi) => {
          out += svgBox(curX, y + 1, cellW, 34, m, "diag-box active", "diag-node-text", 5);
          if (mi < shown.length - 1) {
            out += svgLn(curX + cellW, y + 18, curX + cellW + 20, y + 18, "diag-edge", ` marker-end="url(#${mHt})"`);
          }
          curX += cellW + 24;
        });
        if (matched.length > shown.length) {
          out += svgTxt(curX, y + 22, `+${matched.length - shown.length} more`, "diag-label-muted", "start");
        }
      } else {
        out += svgLn(154, y + 18, 210, y + 18) + svgTxt(220, y + 22, "∅", "diag-label-muted", "start");
      }
    });
    svg.innerHTML = out;
    return { svg, alt: `Hash Table Buckets: ${items.join(", ")}` };
  }

  function renderMemoryHierarchySvg(data) {
    const rawLevels = Array.isArray(data.levels) && data.levels.length
      ? data.levels
      : Array.isArray(data.items) && data.items.length
        ? data.items.map((it) => typeof it === "string" ? { label: it, detail: "" } : it)
        : [
            { label: "Registers", detail: "~1 KB • < 1 ns" }, { label: "L1 / L2 / L3 Cache", detail: "64 KB - 16 MB • 1-12 ns" },
            { label: "Main RAM", detail: "16 GB • ~60 ns" }, { label: "NVMe SSD Storage", detail: "512 GB • ~50 µs" },
          ];
    const levels = rawLevels.slice(0, 10);
    const tierH = 52;
    const minWidths = levels.map((lv, i) => Math.max(210 + i * 74, Math.max(measureTextPx(lv.label || "", 13.5), measureTextPx(lv.detail || "", 11.5)) + 44));
    const maxBoxW = Math.max(440, ...minWidths);
    const W = Math.max(660, Math.ceil(maxBoxW + 120));
    const topPad = 42, botPad = 42;
    const H = topPad + levels.length * tierH + Math.max(0, levels.length - 1) * 12 + botPad;
    const svg = makeSvg(W, H, data.title || "Memory Hierarchy");
    let out = svgTxt(36, 26, "▲ Faster & Smaller", "diag-accent-label", "start") + svgTxt(36, H - 16, "▼ Larger & Persistent", "diag-label-muted", "start");
    levels.forEach((lv, i) => {
      const w = minWidths[i], x = (W - w) / 2, y = topPad + i * (tierH + 12);
      const hasDet = Boolean(lv.detail);
      out += `<rect x="${x.toFixed(1)}" y="${y}" width="${w.toFixed(1)}" height="${tierH}" rx="7" class="diag-box${i === 0 ? " active" : ""}"/>` +
        svgTxt(W / 2, hasDet ? y + 22 : y + 31, esc(lv.label || ""), "diag-node-text") +
        (hasDet ? svgTxt(W / 2, y + 41, esc(lv.detail)) : "");
    });
    svg.innerHTML = out;
    return { svg, alt: levels.map((l) => `${l.label}${l.detail ? ` (${l.detail})` : ""}`).join(" > ") };
  }

  function renderCacheMappingSvg(data) {
    const svg = makeSvg(660, 230, data.title || "Cache Mapping");
    const mCm = `diag_${nextDiagUid()}_cmArr`;
    const out = arrowDef(mCm) + svgTxt(330, 24, "32-bit / 64-bit Physical Address Breakdown") +
      svgBox(60, 40, 220, 42, "Tag Bits", "diag-box active", "diag-node-text", 5) + svgBox(284, 40, 170, 42, "Set / Index Bits", "diag-box", "diag-node-text", 5) + svgBox(458, 40, 142, 42, "Block Offset", "diag-box-muted", "diag-label-muted", 5) +
      `<rect x="96" y="126" width="468" height="76" rx="7" class="diag-box"/>` + svgLn(162, 126, 162, 202, "diag-divider") + svgLn(310, 126, 310, 202, "diag-divider") +
      svgTxt(129, 152, "Valid") + svgTxt(129, 180, "1", "diag-accent-label") + svgTxt(236, 152, "Stored Tag") + svgTxt(236, 180, "Tag == Addr.Tag?", "diag-node-text") + svgTxt(437, 152, "Cache Data Line") + svgTxt(437, 180, "Hit → Return Word[Offset]", "diag-node-text") +
      svgLn(369, 82, 369, 122, "diag-edge", ` marker-end="url(#${mCm})"`) + svgLn(170, 82, 230, 122, "diag-edge", ` marker-end="url(#${mCm})"`);
    svg.innerHTML = out;
    return { svg, alt: "Physical address split into Tag, Index, and Offset feeding Cache Valid/Tag comparator and Data Line." };
  }

  function renderCpuDatapathSvg(data) {
    const svg = makeSvg(690, 245, data.title || "CPU Datapath");
    const blocks = [
      [24, 88, 76, 58, "PC", "Address", 0], [124, 88, 114, 58, "Instr Mem", "Fetch", 0], [264, 22, 122, 48, "Control Unit", "Signals", 1],
      [264, 90, 122, 58, "Registers", "Rs1, Rs2, Rd", 0], [412, 90, 96, 58, "ALU", "Execute", 1], [534, 90, 122, 58, "Data Mem", "Load / Store", 0],
    ];
    const mCpu = `diag_${nextDiagUid()}_cpuArr`;
    let out = arrowDef(mCpu);
    blocks.forEach(([x, y, w, h, t, s, a]) => {
      out += `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="7" class="diag-box${a ? " active" : ""}"/>` + svgTxt(x + w / 2, y + 25, esc(t), "diag-node-text") + svgTxt(x + w / 2, y + 44, esc(s));
    });
    [[100, 117, 120, 117], [238, 117, 260, 117], [238, 106, 260, 48], [386, 117, 408, 117], [508, 117, 530, 117], [386, 46, 458, 88]]
      .forEach(([x1, y1, x2, y2]) => { out += svgLn(x1, y1, x2, y2, "diag-edge", ` marker-end="url(#${mCpu})"`); });
    out += `<path d="M 595 148 L 595 204 L 325 204 L 325 152" class="diag-edge" marker-end="url(#${mCpu})"/>` + svgTxt(460, 194, "Writeback (Rd ← Result)", "diag-accent-label");
    svg.innerHTML = out;
    return { svg, alt: "CPU Datapath: PC -> Instruction Memory -> Control Unit & Register File -> ALU -> Data Memory -> Writeback." };
  }

  function renderProcessOrPipelineSvg(data, kind) {
    const items = (data.items && data.items.length ? data.items : kind === "pipeline" ? ["IF (Fetch)", "ID (Decode)", "EX (Execute)", "MEM (Memory)", "WB (Writeback)"] : ["Input", "Process", "Transform", "Verify", "Output"]).slice(0, 12);
    const wrapped = items.map((lbl) => {
      const lines = wrapLabelLines(String(lbl), 180, 13.5, 3);
      const w = Math.max(122, Math.ceil(Math.max(...lines.map((l) => measureTextPx(l, 13.5)), 70) + 32));
      const h = Math.max(52, Math.ceil(lines.length * 18.5 + 20));
      return { raw: String(lbl), lines, w, h };
    });
    const gap = 28;
    const totalW = wrapped.reduce((acc, b) => acc + b.w, 0) + gap * Math.max(0, wrapped.length - 1) + 48;
    const maxH = Math.max(...wrapped.map((b) => b.h));
    const H = Math.max(144, maxH + 72);
    const svg = makeSvg(Math.max(560, totalW), H, data.title || kind);
    const mSt = `diag_${nextDiagUid()}_stArr`;
    let out = arrowDef(mSt);
    let curX = 24;
    const midY = H / 2;
    wrapped.forEach((b, i) => {
      const y = midY - b.h / 2;
      out += `<g><rect x="${curX}" y="${y.toFixed(1)}" width="${b.w}" height="${b.h}" rx="8" class="diag-box${i === 0 ? " active" : ""}"/><title>${esc(b.raw)}</title>${svgMultilineText(curX + b.w / 2, midY, b.lines, "diag-node-text", 18.5)}</g>`;
      if (i < wrapped.length - 1) {
        out += `<line x1="${curX + b.w}" y1="${midY}" x2="${curX + b.w + gap - 5}" y2="${midY}" class="diag-edge" marker-end="url(#${mSt})"/>`;
      }
      curX += b.w + gap;
    });
    svg.innerHTML = out;
    return { svg, alt: items.join(" -> ") };
  }

  function renderSignalSvg(data, discrete) {
    const svg = makeSvg(620, 210, data.title || "Signal Diagram"), ox = 50, oy = 114, gw = 530;
    let out = `<line x1="${ox}" y1="${oy}" x2="${ox + gw}" y2="${oy}" class="diag-divider"/><line x1="${ox}" y1="24" x2="${ox}" y2="184" class="diag-divider"/>`;
    if (discrete) {
      for (let n = 0; n <= 16; n++) {
        const x = ox + 16 + n * 31, y = oy - Math.cos(n * 0.45) * Math.exp(-n * 0.08) * 62;
        out += `<line x1="${x}" y1="${oy}" x2="${x}" y2="${y}" class="diag-edge"/><circle cx="${x}" cy="${y}" r="4.5" class="diag-dot"/>`;
      }
      out += `<text x="${ox + gw}" y="${oy - 6}" text-anchor="end" class="diag-label-muted">n</text>`;
    } else {
      const pts = [];
      for (let i = 0; i <= 140; i++) { const t = i / 140; pts.push(`${i ? "L" : "M"}${(ox + t * gw).toFixed(1)},${(oy - Math.sin(t * Math.PI * 4) * 60 * Math.exp(-t * 0.6)).toFixed(1)}`); }
      out += `<path d="${pts.join(" ")}" fill="none" stroke="var(--accent)" stroke-width="2.4"/><text x="${ox + gw}" y="${oy - 6}" text-anchor="end" class="diag-label-muted">t</text>`;
    }
    svg.innerHTML = out;
    return { svg, alt: `${data.title || "Signal"} schematic plot` };
  }

  function renderDiagram(container, data) {
    if (!container) return;
    container.innerHTML = "";
    const kind = String(data?.kind || "process").toLowerCase();
    const hasNodes = Array.isArray(data?.nodes) && data.nodes.length > 0;
    const hasEdges = Array.isArray(data?.edges) && data.edges.length > 0;
    const BUILT = {
      bst: () => renderTreeSvg(data, kind), avl_tree: () => renderTreeSvg(data, kind), binary_tree: () => renderTreeSvg(data, kind), heap: () => renderTreeSvg(data, kind),
      linked_list: () => renderLinkedListSvg(data, false), doubly_linked_list: () => renderLinkedListSvg(data, true),
      stack: () => renderStackSvg(data), queue: () => renderQueueOrArraySvg(data, true), array: () => renderQueueOrArraySvg(data, false),
      hash_table: () => renderHashTableSvg(data), memory_hierarchy: () => renderMemoryHierarchySvg(data), layers: () => renderMemoryHierarchySvg(data),
      cache_mapping: () => renderCacheMappingSvg(data), cpu_datapath: () => renderCpuDatapathSvg(data),
      continuous_signal: () => renderSignalSvg(data, false), discrete_signal: () => renderSignalSvg(data, true), time_shift: () => renderSignalSvg(data, false),
    };
    const isGraphLike = hasNodes && (
      kind === "concept_map" || kind === "workflow" || kind === "state_machine" ||
      kind === "architecture" || kind === "schematic" || kind === "network" ||
      kind === "registers" || kind === "convolution" ||
      ((kind === "process" || kind === "pipeline" || kind === "timeline" || kind === "layers" || kind === "comparison") && hasEdges)
    );
    if (isGraphLike) {
      const autoDir = data.direction || (kind === "architecture" || kind === "schematic" || kind === "pipeline" ? "LR" : "TD");
      renderFlowchart(container, {
        ...data,
        title: data.title || kind.replace(/_/g, " "),
        direction: autoDir,
      });
      return;
    }
    const built = (kind === "block_diagram" && hasNodes)
      ? renderBlockDiagramSvg(data)
      : (kind === "graph" && hasNodes)
        ? renderGraphSvg(data)
        : (BUILT[kind] && !(kind === "layers" && hasNodes && !Array.isArray(data.levels)) ? BUILT[kind]() : (hasNodes ? renderBlockDiagramSvg(data) : renderProcessOrPipelineSvg(data, kind)));
    mountDiagramViewport(container, data.title || kind.replace(/_/g, " "), data.caption, built.svg, built.alt);
  }

  // ── Safe Structured Mermaid Parser (Flowchart / Graph & Pie only) ──────────

  function _stripMermaidQuotes(s) {
    let t = cleanNodeText(s);
    if (t.length >= 2 && ((t[0] === '"' && t[t.length - 1] === '"') || (t[0] === "'" && t[t.length - 1] === "'"))) {
      t = t.slice(1, -1).trim();
    }
    return t;
  }

  function _splitStatementsOutsideQuotes(line) {
    const out = [];
    let buf = "", inQ = null, brDepth = 0;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (inQ) {
        buf += ch;
        if (ch === inQ && line[i - 1] !== "\\") inQ = null;
      } else {
        if (ch === '"' || ch === "'") { inQ = ch; buf += ch; }
        else if (ch === "[" || ch === "{" || ch === "(") { brDepth++; buf += ch; }
        else if ((ch === "]" || ch === "}" || ch === ")") && brDepth > 0) { brDepth--; buf += ch; }
        else if (ch === ";" && brDepth === 0) {
          if (buf.trim()) out.push(buf.trim());
          buf = "";
        } else {
          buf += ch;
        }
      }
    }
    if (buf.trim()) out.push(buf.trim());
    return out;
  }

  function _splitParallelEndpoints(chunk) {
    const out = [];
    let cur = "", inQ = null, depth = 0;
    for (let i = 0; i < chunk.length; i++) {
      const ch = chunk[i];
      if (inQ) {
        cur += ch;
        if (ch === inQ && chunk[i - 1] !== "\\") inQ = null;
      } else if (ch === '"' || ch === "'") {
        inQ = ch; cur += ch;
      } else if (ch === "[" || ch === "{" || ch === "(") {
        depth++; cur += ch;
      } else if ((ch === "]" || ch === "}" || ch === ")") && depth > 0) {
        depth--; cur += ch;
      } else if (ch === "&" && depth === 0) {
        if (cur.trim()) out.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    if (cur.trim()) out.push(cur.trim());
    return out;
  }

  function _splitMermaidEdgeChain(stmt) {
    const linkRe = /\s*(?:--+\s*>\s*(?:\|([^|]+)\|)?|-\.+\s*>\s*(?:\|([^|]+)\|)?|==+>\s*(?:\|([^|]+)\|)?|--\s+([^-\n>]+?)\s+-->|-\.\s+([^.\n>]+?)\s+\.->|==\s+([^=\n>]+?)\s+==>|--+o|o--+|--+x|---)\s*/y;
    const chunks = [];
    let pos = 0, inQ = null, depth = 0;
    for (let i = 0; i < stmt.length; ) {
      const ch = stmt[i];
      if (inQ) {
        if (ch === inQ && stmt[i - 1] !== "\\") inQ = null;
        i += 1;
        continue;
      }
      if (ch === '"' || ch === "'") { inQ = ch; i += 1; continue; }
      if (ch === "[" || ch === "{" || ch === "(") { depth += 1; i += 1; continue; }
      if ((ch === "]" || ch === "}" || ch === ")") && depth > 0) { depth -= 1; i += 1; continue; }
      if (depth === 0) {
        linkRe.lastIndex = i;
        const m = linkRe.exec(stmt);
        if (m) {
          const left = stmt.slice(pos, i).trim();
          if (left) chunks.push({ kind: "nodes", text: left });
          const lbl = m[1] || m[2] || m[3] || m[4] || m[5] || m[6] || "";
          chunks.push({ kind: "link", label: _stripMermaidQuotes(lbl).slice(0, 64) });
          i = linkRe.lastIndex;
          pos = i;
          continue;
        }
      }
      i += 1;
    }
    if (pos < stmt.length && stmt.slice(pos).trim()) {
      chunks.push({ kind: "nodes", text: stmt.slice(pos).trim() });
    }
    return chunks.some((c) => c.kind === "link") && chunks.filter((c) => c.kind === "nodes").length >= 2 ? chunks : null;
  }

  function parseMermaidPieClient(src) {
    const lines = String(src || "").replace(/\r\n?/g, "\n").split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("%%"));
    if (!lines.length || !/^pie\b/i.test(lines[0])) return null;
    let title = "Breakdown";
    const tInline = lines[0].match(/title\s+(.+)$/i);
    if (tInline) title = _stripMermaidQuotes(tInline[1]) || title;
    const labels = [], values = [];
    for (let i = 1; i < lines.length; i++) {
      const ln = lines[i];
      if (/^title\b/i.test(ln)) { title = _stripMermaidQuotes(ln.slice(5)) || title; continue; }
      const kv = ln.match(/^"([^"]+)"\s*:\s*([+-]?\d+(?:\.\d+)?)$/) || ln.match(/^([^:]+?)\s*:\s*([+-]?\d+(?:\.\d+)?)$/);
      if (kv) {
        const val = Number(kv[2]);
        if (Number.isFinite(val)) { labels.push(_stripMermaidQuotes(kv[1])); values.push(val); }
      }
    }
    return labels.length ? { title, labels, series: [{ name: title, values }], source_note: "Mermaid pie chart" } : null;
  }

  function parseMermaidClient(src) {
    let raw = String(src || "").replace(/\r\n?/g, "\n").trim();
    if (raw.startsWith("---")) {
      const fm = raw.match(/^---\s*\n[\s\S]*?\n---\s*\n?/);
      if (fm) raw = raw.slice(fm[0].length);
    }
    const rawLines = raw.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("%%"));
    if (!rawLines.length) return null;

    const first = rawLines[0].toLowerCase();
    // Reject unsupported Mermaid diagram/chart types strictly (never turn them into fake flowchart boxes)
    if (/^(?:xychart(?:-beta)?|pie|gantt|sequence\s*diagram|sequencediagram|classdiagram|erdiagram|statediagram(?:-v2)?|quadrantchart|mindmap|timeline|sankey(?:-beta)?|gitgraph|requirementdiagram|journey)\b/i.test(first)) {
      return null;
    }
    if (!/^(?:flowchart|graph)(?:\s+(?:td|tb|lr|rl|bt))?\b/i.test(first)) return null;
    const dirMatch = first.match(/^(?:flowchart|graph)\s+(td|tb|lr|rl|bt)/i);
    const dirTok = (dirMatch ? dirMatch[1] : "td").toUpperCase();
    const direction = (dirTok === "LR" || dirTok === "RL") ? "LR" : "TD";

    const stmts = [];
    for (let i = 1; i < rawLines.length; i++) {
      stmts.push(..._splitStatementsOutsideQuotes(rawLines[i]));
    }

    const nodes = new Map();
    const edges = [];
    const groups = [];
    const groupStack = [];
    let totalNodesSeen = 0;

    function regNode(rawTok) {
      let tok = rawTok.trim().replace(/:::[A-Za-z0-9_-]+$/, "").trim();
      if (!tok) return "";
      const shapePats = [
        [/^([A-Za-z0-9_.-]+)\s*\(\[([\s\S]+?)\]\)$/, "pill"],
        [/^([A-Za-z0-9_.-]+)\s*\(\(([\s\S]+?)\)\)$/, "pill"],
        [/^([A-Za-z0-9_.-]+)\s*\[\(([\s\S]+?)\)\]$/, "rounded"],
        [/^([A-Za-z0-9_.-]+)\s*\[\[([\s\S]+?)\]\]$/, "rounded"],
        [/^([A-Za-z0-9_.-]+)\s*\[([\s\S]+?)\]$/, "rect"],
        [/^([A-Za-z0-9_.-]+)\s*\{([\s\S]+?)\}$/, "diamond"],
        [/^([A-Za-z0-9_.-]+)\s*\(([\s\S]+?)\)$/, "rounded"],
      ];
      let id = "", label = "", shape = "rect", matchedShape = false;
      for (const [re, shp] of shapePats) {
        const m = tok.match(re);
        if (m) {
          id = m[1].slice(0, 32);
          label = _stripMermaidQuotes(m[2]);
          shape = shp;
          matchedShape = true;
          break;
        }
      }
      if (!matchedShape) {
        const idOnly = tok.match(/^([A-Za-z0-9_.-]+)$/);
        if (idOnly) {
          id = idOnly[1].slice(0, 32);
          if (nodes.has(id)) return id;
          label = id;
        } else {
          id = tok.replace(/[^A-Za-z0-9_]/g, "_").slice(0, 28) || `n${nodes.size + 1}`;
          label = _stripMermaidQuotes(tok);
        }
      }
      const curGrp = groupStack.length ? groupStack[groupStack.length - 1] : null;
      if (!nodes.has(id)) {
        totalNodesSeen += 1;
        if (nodes.size < MAX_FLOWCHART_NODES) {
          const rec = { id, label: label || id, shape };
          if (curGrp) { rec.group = curGrp.id; curGrp.nodes.push(id); }
          nodes.set(id, rec);
        }
      } else {
        const existing = nodes.get(id);
        if (matchedShape) {
          if (label) existing.label = label;
          if (shape !== "rect") existing.shape = shape;
        }
        if (curGrp && !existing.group) {
          existing.group = curGrp.id;
          if (!curGrp.nodes.includes(id)) curGrp.nodes.push(id);
        }
      }
      return nodes.has(id) ? id : "";
    }

    for (const stmt of stmts) {
      const low = stmt.toLowerCase();
      if (/^(?:direction|classdef|class|style|linkstyle|click)\b/i.test(low) || low.includes("<script")) continue;

      const subM = stmt.match(/^subgraph\s+(.+)$/i);
      if (subM) {
        const rest = subM[1].trim();
        const bracketM = rest.match(/^([A-Za-z0-9_.-]+)\s*\[([\s\S]+?)\]$/);
        const gId = bracketM ? bracketM[1].slice(0, 32) : (rest.replace(/[^A-Za-z0-9_]/g, "_").slice(0, 32) || `grp_${groups.length + 1}`);
        const gLbl = bracketM ? _stripMermaidQuotes(bracketM[2]) : _stripMermaidQuotes(rest);
        const grp = { id: gId, label: gLbl || gId, nodes: [] };
        groups.push(grp);
        groupStack.push(grp);
        continue;
      }
      if (/^end$/i.test(stmt)) {
        if (groupStack.length) groupStack.pop();
        continue;
      }

      const chain = _splitMermaidEdgeChain(stmt);
      if (chain) {
        for (let ci = 0; ci + 2 < chain.length; ci += 2) {
          if (chain[ci].kind !== "nodes" || chain[ci + 1].kind !== "link" || chain[ci + 2].kind !== "nodes") continue;
          const srcIds = _splitParallelEndpoints(chain[ci].text).map((t) => regNode(t)).filter(Boolean);
          const dstIds = _splitParallelEndpoints(chain[ci + 2].text).map((t) => regNode(t)).filter(Boolean);
          const lbl = chain[ci + 1].label || "";
          for (const sId of srcIds) {
            for (const dId of dstIds) {
              if (edges.length < MAX_FLOWCHART_EDGES) edges.push({ from: sId, to: dId, label: lbl });
            }
          }
        }
      } else if (/^([A-Za-z0-9_.-]+)\s*(?:\(\[|\(\(|\[\(|\[\[|\[|\{|\()/.test(stmt)) {
        regNode(stmt);
      }
    }

    if (!nodes.size) return null;
    const res = {
      title: "Flowchart",
      direction,
      nodes: Array.from(nodes.values()),
      edges,
      groups: groups.filter((g) => g.nodes.length),
    };
    if (totalNodesSeen > MAX_FLOWCHART_NODES) {
      res._complexity_notice = `Showing ${nodes.size} of ${totalNodesSeen} steps (complexity display limit: ${MAX_FLOWCHART_NODES}).`;
    }
    return res;
  }

  // ── Readable Flowchart Layout & Collision-Free Routing Engine ──────────────

  function _boxesOverlap(a, b) {
    return a.x1 < b.x2 && a.x2 > b.x1 && a.y1 < b.y2 && a.y2 > b.y1;
  }

  function renderFlowchart(container, data) {
    if (!container) return;
    container.innerHTML = "";
    const rawNodes = Array.isArray(data?.nodes) ? data.nodes : [];
    const rawEdges = Array.isArray(data?.edges) ? data.edges : [];
    const nodes = rawNodes.slice(0, MAX_FLOWCHART_NODES);
    const idSet = new Set(nodes.map((n) => n.id));
    const edges = rawEdges.filter((e) => idSet.has(e.from) && idSet.has(e.to)).slice(0, MAX_FLOWCHART_EDGES);
    if (!nodes.length) {
      container.innerHTML = '<div class="canvas-fallback">No flowchart nodes provided.</div>';
      return;
    }

    let notice = data?._complexity_notice || "";
    if (!notice && rawNodes.length > MAX_FLOWCHART_NODES) {
      notice = `Simplified view: displaying ${nodes.length} of ${rawNodes.length} workflow steps (limit ${MAX_FLOWCHART_NODES}).`;
    }

    const dir = String(data?.direction || "TD").toUpperCase() === "LR" ? "LR" : "TD";
    const fontPx = 13.5;
    const lineH = 19;

    // 1. Measure & wrap every node cleanly with inscribed-rhombus guarantee for diamonds
    const nodeMap = new Map();
    nodes.forEach((n) => {
      const rawLbl = String(n.label || n.id || "");
      const shape = n.shape || "rect";
      const wrapTarget = shape === "diamond" ? 210 : 250;
      const lines = wrapLabelLines(rawLbl, wrapTarget, fontPx, 6);
      const maxTW = Math.max(...lines.map((l) => measureTextPx(l, fontPx)), 54);
      const totalTH = lines.length * lineH;
      let w, h, hw = 0, hh = 0;
      if (shape === "diamond") {
        // Inscribed rectangle theorem: rx/hw + ry/hh <= 1 => guarantee >=18px clear inside sloping diamond walls
        hw = Math.max(96, Math.ceil((maxTW / 2 + 18) / 0.48));
        hh = Math.max(46, Math.ceil((totalTH / 2 + 16) / 0.48));
        w = hw * 2;
        h = hh * 2;
      } else {
        w = Math.max(164, Math.ceil(maxTW + 40));
        h = Math.max(52, Math.ceil(totalTH + 22));
      }
      nodeMap.set(n.id, {
        ...n,
        rawLabel: cleanNodeText(rawLbl),
        lines,
        w,
        h,
        hw,
        hh,
        rank: 0,
        cx: 0,
        cy: 0,
      });
    });

    // 2. Break cycles via DFS & compute longest-path ranks
    const adjAll = new Map(nodes.map((n) => [n.id, []]));
    edges.forEach((e) => { if (e.from !== e.to) adjAll.get(e.from).push(e.to); });
    const visState = new Map(), backEdges = new Set();
    const dfsCycle = (u) => {
      visState.set(u, 1);
      for (const v of adjAll.get(u) || []) {
        const st = visState.get(v) || 0;
        if (st === 1) backEdges.add(`${u}=>${v}`);
        else if (st === 0) dfsCycle(v);
      }
      visState.set(u, 2);
    };
    nodes.forEach((n) => { if ((visState.get(n.id) || 0) === 0) dfsCycle(n.id); });

    const adj = new Map(nodes.map((n) => [n.id, []])), indeg = new Map(nodes.map((n) => [n.id, 0]));
    const revAdj = new Map(nodes.map((n) => [n.id, []]));
    edges.forEach((e) => {
      if (e.from !== e.to && !backEdges.has(`${e.from}=>${e.to}`)) {
        adj.get(e.from).push(e.to);
        revAdj.get(e.to).push(e.from);
        indeg.set(e.to, (indeg.get(e.to) || 0) + 1);
      }
    });

    const layer = new Map(), queue = [];
    nodes.forEach((n) => { if ((indeg.get(n.id) || 0) === 0) { layer.set(n.id, 0); queue.push(n.id); } });
    for (let qi = 0; qi < queue.length && qi < 600; qi++) {
      const u = queue[qi], lu = layer.get(u) || 0;
      (adj.get(u) || []).forEach((v) => {
        if ((layer.get(v) || 0) <= lu) layer.set(v, lu + 1);
        indeg.set(v, (indeg.get(v) || 1) - 1);
        if (indeg.get(v) <= 0 && !queue.includes(v)) queue.push(v);
      });
    }
    nodes.forEach((n, idx) => { if (!layer.has(n.id)) layer.set(n.id, idx === 0 ? 0 : 1); });

    // Sink-tightening pass: pull zero-indegree sources directly above their earliest child
    // to eliminate bogus long-range skip edges across unrelated middle ranks.
    nodes.forEach((n) => {
      const outs = adj.get(n.id) || [];
      if ((revAdj.get(n.id) || []).length === 0 && outs.length > 0) {
        const minChildRank = Math.min(...outs.map((v) => layer.get(v) ?? 1));
        if (minChildRank > 1) layer.set(n.id, minChildRank - 1);
      }
    });

    const buckets = new Map();
    nodes.forEach((n) => {
      const r = layer.get(n.id) || 0;
      nodeMap.get(n.id).rank = r;
      if (!buckets.has(r)) buckets.set(r, []);
      buckets.get(r).push(nodeMap.get(n.id));
    });
    const maxRank = Math.max(...buckets.keys());

    // Ensure high fan-in hub nodes are wide enough for cleanly separated incoming arrowheads
    nodes.forEach((n) => {
      const nd = nodeMap.get(n.id);
      const inCnt = edges.filter((e) => e.to === n.id && !backEdges.has(`${e.from}=>${e.to}`) && e.from !== e.to).length;
      if (nd && nd.shape !== "diamond" && inCnt >= 3) {
        nd.w = Math.max(nd.w, Math.min(340, inCnt * 22 + 36));
      }
    });

    // 3. Two-pass weighted barycenter ordering to minimize edge crossings within ranks
    const orderIdx = new Map();
    const updateOrders = () => {
      for (let r = 0; r <= maxRank; r++) {
        (buckets.get(r) || []).forEach((nd, i) => orderIdx.set(nd.id, i));
      }
    };
    updateOrders();
    for (let pass = 0; pass < 2; pass++) {
      for (let r = 1; r <= maxRank; r++) {
        const arr = buckets.get(r) || [];
        arr.sort((a, b) => {
          const pa = revAdj.get(a.id) || [], pb = revAdj.get(b.id) || [];
          const ba = pa.length ? pa.reduce((s, p) => s + (orderIdx.get(p) ?? 0), 0) / pa.length : (orderIdx.get(a.id) ?? 0);
          const bb = pb.length ? pb.reduce((s, p) => s + (orderIdx.get(p) ?? 0), 0) / pb.length : (orderIdx.get(b.id) ?? 0);
          if (Math.abs(ba - bb) > 1e-4) return ba - bb;
          return String(a.group || "").localeCompare(String(b.group || ""));
        });
      }
      updateOrders();
      for (let r = maxRank - 1; r >= 0; r--) {
        const arr = buckets.get(r) || [];
        arr.sort((a, b) => {
          const ca = adj.get(a.id) || [], cb = adj.get(b.id) || [];
          const ba = ca.length ? ca.reduce((s, c) => s + (orderIdx.get(c) ?? 0), 0) / ca.length : (orderIdx.get(a.id) ?? 0);
          const bb = cb.length ? cb.reduce((s, c) => s + (orderIdx.get(c) ?? 0), 0) / cb.length : (orderIdx.get(b.id) ?? 0);
          return Math.abs(ba - bb) > 1e-4 ? ba - bb : 0;
        });
      }
      updateOrders();
    }

    // 4. Rank-variable spacing (accounts for tall multiline nodes, edge labels, and subgraph headers)
    const groups = Array.isArray(data?.groups) ? data.groups : [];
    const rankGroupExtraTop = new Map();
    groups.forEach((g) => {
      const gNodes = (g.node_ids || g.nodes || []).map((id) => nodeMap.get(id)).filter(Boolean);
      if (gNodes.length) {
        const minR = Math.min(...gNodes.map((n) => n.rank));
        rankGroupExtraTop.set(minR, 28);
      }
    });

    const sibGap = dir === "LR" ? 36 : 36;
    const baseLayerGap = dir === "LR" ? 88 : 74;
    const rankSubRows = new Map();
    const rankExtent = [], rankSpan = [];
    let maxSpan = 0;
    for (let r = 0; r <= maxRank; r++) {
      const rn = buckets.get(r) || [];
      const rowHMax = Math.max(...rn.map((n) => n.h), 52);
      const useTwoRows = (dir === "TD" && rn.length >= 6 && !groups.length);
      rankSubRows.set(r, useTwoRows ? 2 : 1);
      if (useTwoRows) {
        const evenRow = rn.filter((_, idx) => idx % 2 === 0);
        const oddRow = rn.filter((_, idx) => idx % 2 === 1);
        const evenW = evenRow.reduce((s, n) => s + n.w, 0) + sibGap * Math.max(0, evenRow.length - 1);
        const oddW = oddRow.reduce((s, n) => s + n.w, 0) + sibGap * Math.max(0, oddRow.length - 1);
        rankSpan[r] = Math.max(evenW, oddW) + 40;
        rankExtent[r] = rowHMax * 2 + 28;
      } else {
        rankExtent[r] = dir === "LR"
          ? Math.max(...rn.map((n) => n.w), 160)
          : rowHMax;
        rankSpan[r] = rn.reduce((s, n) => s + (dir === "LR" ? n.h : n.w), 0) + sibGap * Math.max(0, rn.length - 1);
      }
      if (rankSpan[r] > maxSpan) maxSpan = rankSpan[r];
    }

    // Extra gap after rank r if any edges leaving rank r carry labels
    const rankHasLabeledOut = new Set();
    edges.forEach((e) => {
      if (e.label && !backEdges.has(`${e.from}=>${e.to}`)) {
        rankHasLabeledOut.add(nodeMap.get(e.from)?.rank ?? -1);
      }
    });

    const skipEdges = edges.filter((e) => {
      const a = nodeMap.get(e.from), b = nodeMap.get(e.to);
      return a && b && !backEdges.has(`${e.from}=>${e.to}`) && (b.rank - a.rank > 1);
    });
    const backEdgeList = edges.filter((e) => backEdges.has(`${e.from}=>${e.to}`) || (e.from === e.to));

    const padX = 52;
    const padY = 48;
    const leftGutter = skipEdges.length ? Math.min(180, 48 + skipEdges.length * 24) : 14;
    const rightGutter = backEdgeList.length ? Math.min(220, 56 + backEdgeList.length * 28) : 20;

    let cursorMain = dir === "LR" ? padX : padY;
    const rankCenter = [];
    for (let r = 0; r <= maxRank; r++) {
      cursorMain += (rankGroupExtraTop.get(r) || 0);
      rankCenter[r] = cursorMain + rankExtent[r] / 2;
      const gap = baseLayerGap + (rankHasLabeledOut.has(r) ? 20 : 0);
      cursorMain += rankExtent[r] + (r < maxRank ? gap : 0);
    }

    const totalMain = cursorMain + (dir === "LR" ? padX + rightGutter : padY + (groups.length ? 18 : 0));
    const totalCross = (dir === "LR" ? leftGutter : leftGutter) + maxSpan + padX * 2 + rightGutter;
    const contentMidCross = leftGutter + padX + maxSpan / 2;

    for (let r = 0; r <= maxRank; r++) {
      const rn = buckets.get(r) || [];
      if (dir === "TD" && rankSubRows.get(r) === 2) {
        const evenRow = rn.filter((_, idx) => idx % 2 === 0);
        const oddRow = rn.filter((_, idx) => idx % 2 === 1);
        const rowHMax = Math.max(...rn.map((n) => n.h), 52);
        const topY = rankCenter[r] - rankExtent[r] / 2 + rowHMax / 2;
        const botY = topY + rowHMax + 28;
        const evenW = evenRow.reduce((s, n) => s + n.w, 0) + sibGap * Math.max(0, evenRow.length - 1);
        const oddW = oddRow.reduce((s, n) => s + n.w, 0) + sibGap * Math.max(0, oddRow.length - 1);
        let curE = contentMidCross - evenW / 2;
        evenRow.forEach((nd) => {
          nd.cx = curE + nd.w / 2;
          nd.cy = topY;
          curE += nd.w + sibGap;
        });
        let curO = contentMidCross - oddW / 2;
        oddRow.forEach((nd) => {
          nd.cx = curO + nd.w / 2;
          nd.cy = botY;
          curO += nd.w + sibGap;
        });
      } else {
        let curC = contentMidCross - rankSpan[r] / 2;
        rn.forEach((nd) => {
          if (dir === "LR") {
            nd.cx = rankCenter[r];
            nd.cy = curC + nd.h / 2;
            curC += nd.h + sibGap;
          } else {
            nd.cx = curC + nd.w / 2;
            nd.cy = rankCenter[r];
            curC += nd.w + sibGap;
          }
        });
      }
    }

    const W = Math.max(520, dir === "LR" ? totalMain : totalCross);
    const H = Math.max(260, dir === "LR" ? totalCross : totalMain);

    // Compute subgroup bounding boxes cleanly without overlapping adjacent ranks
    let groupsSvg = "";
    const groupRects = [];
    groups.forEach((g) => {
      const gNodes = (g.node_ids || g.nodes || []).map((id) => nodeMap.get(id)).filter(Boolean);
      if (!gNodes.length) return;
      const gx1 = Math.min(...gNodes.map((n) => n.cx - n.w / 2)) - 22;
      const gy1 = Math.min(...gNodes.map((n) => n.cy - n.h / 2)) - 34;
      const gx2 = Math.max(...gNodes.map((n) => n.cx + n.w / 2)) + 22;
      const gy2 = Math.max(...gNodes.map((n) => n.cy + n.h / 2)) + 18;
      groupRects.push({ x1: gx1, y1: gy1, x2: gx2, y2: gy2, label: g.label });
      groupsSvg += `<rect x="${gx1.toFixed(1)}" y="${gy1.toFixed(1)}" width="${(gx2 - gx1).toFixed(1)}" height="${(gy2 - gy1).toFixed(1)}" rx="10" class="diag-group-box"/>`;
      if (g.label) {
        groupsSvg += `<text x="${(gx1 + 12).toFixed(1)}" y="${(gy1 + 19).toFixed(1)}" text-anchor="start" class="diag-group-title">${esc(g.label)}</text>`;
      }
    });

    // Build obstacle rectangles for collision-free label placement
    const nodeRects = Array.from(nodeMap.values()).map((n) => ({
      x1: n.cx - n.w / 2 - 6,
      y1: n.cy - n.h / 2 - 6,
      x2: n.cx + n.w / 2 + 6,
      y2: n.cy + n.h / 2 + 6,
    }));
    const placedLabelRects = [];

    // Pre-compute outgoing/incoming port offsets so parallel edges from a node don't merge on one pixel
    const outPorts = new Map();
    const inPorts = new Map();
    nodes.forEach((n) => {
      const outs = edges.filter((e) => e.from === n.id && !backEdges.has(`${e.from}=>${e.to}`) && e.from !== e.to);
      outs.sort((e1, e2) => {
        const b1 = nodeMap.get(e1.to), b2 = nodeMap.get(e2.to);
        return dir === "LR" ? (b1.cy - b2.cy) : (b1.cx - b2.cx);
      });
      outs.forEach((e, idx) => {
        const span = outs.length > 1 ? ((idx / (outs.length - 1)) - 0.5) * 0.52 : 0;
        outPorts.set(e, span);
      });
      const ins = edges.filter((e) => e.to === n.id && !backEdges.has(`${e.from}=>${e.to}`) && e.from !== e.to);
      ins.sort((e1, e2) => {
        const a1 = nodeMap.get(e1.from), a2 = nodeMap.get(e2.from);
        return dir === "LR" ? (a1.cy - a2.cy) : (a1.cx - a2.cx);
      });
      const inSpread = ins.length > 1 ? Math.min(0.76, 0.36 + ins.length * 0.06) : 0;
      ins.forEach((e, idx) => {
        const span = ins.length > 1 ? ((idx / (ins.length - 1)) - 0.5) * inSpread : 0;
        inPorts.set(e, span);
      });
    });

    const globalMinX = Math.min(...Array.from(nodeMap.values()).map((n) => n.cx - n.w / 2), ...groupRects.map((g) => g.x1));
    const globalMaxX = Math.max(...Array.from(nodeMap.values()).map((n) => n.cx + n.w / 2), ...groupRects.map((g) => g.x2));
    const globalMinY = Math.min(...Array.from(nodeMap.values()).map((n) => n.cy - n.h / 2), ...groupRects.map((g) => g.y1));
    const globalMaxY = Math.max(...Array.from(nodeMap.values()).map((n) => n.cy + n.h / 2), ...groupRects.map((g) => g.y2));

    let skipIdx = 0;
    let backIdx = 0;
    const mFc = `diag_${nextDiagUid()}_fcArr`;
    let edgesSvg = arrowDef(mFc, 7, 8);
    let labelsSvg = "";
    const nodeRelMap = new Map(nodes.map((n) => [
      n.id,
      { label: nodeMap.get(n.id).rawLabel, shape: n.shape || "rect", detail: n.detail || "", incoming: [], outgoing: [] },
    ]));

    edges.forEach((e) => {
      const a = nodeMap.get(e.from), b = nodeMap.get(e.to);
      if (!a || !b) return;
      nodeRelMap.get(a.id).outgoing.push(`${b.rawLabel}${e.label ? ` (${e.label})` : ""}`);
      nodeRelMap.get(b.id).incoming.push(`${a.rawLabel}${e.label ? ` (${e.label})` : ""}`);

      const isSelf = a.id === b.id;
      const isBack = backEdges.has(`${e.from}=>${e.to}`) || (dir === "TD" ? b.cy <= a.cy : b.cx <= a.cx);
      let pathD = "", candX = (a.cx + b.cx) / 2, candY = (a.cy + b.cy) / 2;

      if (isSelf) {
        const ox = a.cx + a.w / 2 + 34;
        pathD = `M ${a.cx + a.w / 2} ${a.cy - 10} C ${ox} ${a.cy - 28}, ${ox} ${a.cy + 28}, ${a.cx + a.w / 2 + 4} ${a.cy + 10}`;
        candX = ox + 10; candY = a.cy;
      } else if (isBack) {
        backIdx += 1;
        if (dir === "TD") {
          const rx = globalMaxX + 26 + (backIdx - 1) * 28;
          pathD = `M ${a.cx + a.w / 2} ${a.cy} C ${rx} ${a.cy}, ${rx} ${b.cy}, ${b.cx + b.w / 2 + 4} ${b.cy}`;
          candX = rx - 14; candY = (a.cy + b.cy) / 2;
        } else {
          const ry = globalMaxY + 26 + (backIdx - 1) * 26;
          pathD = `M ${a.cx} ${a.cy + a.h / 2} C ${a.cx} ${ry}, ${b.cx} ${ry}, ${b.cx} ${b.cy + b.h / 2 + 4}`;
          candX = (a.cx + b.cx) / 2; candY = ry - 8;
        }
      } else if (dir === "TD") {
        const isSkip = (b.rank - a.rank > 1) && (
          Array.from(nodeMap.values()).some((mid) =>
            mid.rank > a.rank && mid.rank < b.rank &&
            mid.cx + mid.w / 2 > Math.min(a.cx, b.cx) - 18 &&
            mid.cx - mid.w / 2 < Math.max(a.cx, b.cx) + 18
          )
        );
        if (isSkip) {
          skipIdx += 1;
          const midX = (a.cx + b.cx) / 2;
          const useRight = (backEdgeList.length === 0) && ((globalMaxX - midX) < (midX - globalMinX));
          const gx = useRight ? (globalMaxX + 28 + (skipIdx - 1) * 24) : (globalMinX - 24 - (skipIdx - 1) * 24);
          const axSide = useRight ? (a.cx + a.w / 2) : (a.cx - a.w / 2);
          const bxSide = useRight ? (b.cx + b.w / 2 + 4) : (b.cx - b.w / 2 - 4);
          pathD = `M ${axSide} ${a.cy} C ${gx} ${a.cy}, ${gx} ${b.cy}, ${bxSide} ${b.cy}`;
          candX = (axSide + gx * 3 + gx * 3 + bxSide) / 8;
          candY = (a.cy + b.cy) / 2;
        } else {
          const offA = (outPorts.get(e) || 0) * a.w;
          const offB = (inPorts.get(e) || 0) * b.w;
          const sx = a.cx + offA;
          const sy = a.shape === "diamond"
            ? a.cy + a.hh * (1 - Math.min(0.6, Math.abs(offA) / Math.max(1, a.hw)))
            : a.cy + a.h / 2;
          const ex = b.cx + offB;
          const ey = (b.shape === "diamond"
            ? b.cy - b.hh * (1 - Math.min(0.6, Math.abs(offB) / Math.max(1, b.hw)))
            : b.cy - b.h / 2) - 4;
          const cY = (sy + ey) / 2;
          pathD = `M ${sx.toFixed(1)} ${sy.toFixed(1)} C ${sx.toFixed(1)} ${cY.toFixed(1)}, ${ex.toFixed(1)} ${cY.toFixed(1)}, ${ex.toFixed(1)} ${ey.toFixed(1)}`;
          // Position branch labels cleanly near split when node has multiple outgoing edges
          const tBias = outPorts.get(e) ? 0.36 : 0.5;
          candX = sx + (ex - sx) * tBias;
          candY = sy + (ey - sy) * tBias;
        }
      } else {
        const isSkip = (b.rank - a.rank > 1) && (
          Array.from(nodeMap.values()).some((mid) =>
            mid.rank > a.rank && mid.rank < b.rank &&
            mid.cy + mid.h / 2 > Math.min(a.cy, b.cy) - 18 &&
            mid.cy - mid.h / 2 < Math.max(a.cy, b.cy) + 18
          )
        );
        if (isSkip) {
          skipIdx += 1;
          const gy = globalMinY - 26 - (skipIdx - 1) * 24;
          pathD = `M ${a.cx} ${a.cy - a.h / 2} C ${a.cx} ${gy}, ${b.cx} ${gy}, ${b.cx} ${b.cy - b.h / 2 - 4}`;
          candX = (a.cx + b.cx) / 2; candY = gy + 8;
        } else {
          const offA = (outPorts.get(e) || 0) * a.h;
          const offB = (inPorts.get(e) || 0) * b.h;
          const sx = a.shape === "diamond"
            ? a.cx + a.hw * (1 - Math.min(0.6, Math.abs(offA) / Math.max(1, a.hh)))
            : a.cx + a.w / 2;
          const sy = a.cy + offA;
          const ex = (b.shape === "diamond"
            ? b.cx - b.hw * (1 - Math.min(0.6, Math.abs(offB) / Math.max(1, b.hh)))
            : b.cx - b.w / 2) - 4;
          const ey = b.cy + offB;
          const cX = (sx + ex) / 2;
          pathD = `M ${sx.toFixed(1)} ${sy.toFixed(1)} C ${cX.toFixed(1)} ${sy.toFixed(1)}, ${cX.toFixed(1)} ${ey.toFixed(1)}, ${ex.toFixed(1)} ${ey.toFixed(1)}`;
          const tBias = outPorts.get(e) ? 0.36 : 0.5;
          candX = sx + (ex - sx) * tBias;
          candY = sy + (ey - sy) * tBias;
        }
      }

      edgesSvg += `<path d="${pathD}" class="diag-edge" marker-end="url(#${mFc})"/>`;

      if (e.label) {
        const lblText = String(e.label).trim();
        const lw = Math.max(38, Math.ceil(measureTextPx(lblText, 11.5) + 18));
        const lh = 22;
        const offsets = [[0, 0], [0, -24], [0, 24], [28, 0], [-28, 0], [0, -44], [0, 44], [48, -18], [-48, 18]];
        let px = candX, py = candY;
        for (const [dx, dy] of offsets) {
          const tx = candX + dx, ty = candY + dy;
          const box = { x1: tx - lw / 2 - 3, y1: ty - lh / 2 - 3, x2: tx + lw / 2 + 3, y2: ty + lh / 2 + 3 };
          if (!nodeRects.some((nr) => _boxesOverlap(box, nr)) && !placedLabelRects.some((lr) => _boxesOverlap(box, lr))) {
            px = tx; py = ty;
            placedLabelRects.push(box);
            break;
          }
        }
        labelsSvg +=
          `<rect x="${(px - lw / 2).toFixed(1)}" y="${(py - lh / 2).toFixed(1)}" width="${lw}" height="${lh}" rx="5" class="diag-edge-pill"/>` +
          svgTxt(px, py + 4, esc(lblText), "diag-accent-label");
      }
    });

    // 5. Render nodes with full multiline readable text & accessible hit targets
    const nodesSvg = nodes.map((nRaw) => {
      const n = nodeMap.get(nRaw.id);
      if (!n) return "";
      const x = n.cx - n.w / 2, y = n.cy - n.h / 2;
      let shapeEl = "";
      if (n.shape === "diamond") {
        shapeEl = `<polygon points="${n.cx.toFixed(1)},${(n.cy - n.hh).toFixed(1)} ${(n.cx + n.hw).toFixed(1)},${n.cy.toFixed(1)} ${n.cx.toFixed(1)},${(n.cy + n.hh).toFixed(1)} ${(n.cx - n.hw).toFixed(1)},${n.cy.toFixed(1)}" class="diag-box active"/>`;
      } else {
        const rx = n.shape === "pill" ? Math.round(n.h / 2) : n.shape === "rounded" ? 13 : 7;
        shapeEl = `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${n.w}" height="${n.h}" rx="${rx}" class="diag-box${n.shape === "pill" ? " active" : ""}"/>`;
      }
      return (
        `<g class="fc-node-hit" data-node-id="${esc(n.id)}" tabindex="0" role="button" aria-label="${esc(n.rawLabel)}">` +
        `<title>${esc(n.rawLabel)}</title>` +
        shapeEl +
        svgMultilineText(n.cx, n.cy, n.lines, "diag-node-text", lineH) +
        `</g>`
      );
    }).join("");

    const svg = makeSvg(W, H, data.title || "Flowchart");
    svg.innerHTML = groupsSvg + edgesSvg + nodesSvg + labelsSvg;
    mountDiagramViewport(
      container,
      data.title || "Flowchart",
      `${nodes.length} steps • ${dir}${groups.length ? ` • ${groups.length} group(s)` : ""}`,
      svg,
      data.caption || "",
      { notice, nodeDetails: nodeRelMap }
    );
  }

  function renderMermaid(container, mermaidSrc) {
    const parsedFc = parseMermaidClient(mermaidSrc);
    if (parsedFc) {
      renderFlowchart(container, parsedFc);
      return true;
    }
    const parsedPie = parseMermaidPieClient(mermaidSrc);
    if (parsedPie && window.AriaCanvasCharts?.render) {
      window.AriaCanvasCharts.render(container, "pie_chart", parsedPie);
      return true;
    }
    const hdr = String(mermaidSrc || "").trim().split(/\r?\n/)[0] || "mermaid";
    container.innerHTML = `<div class="canvas-error">Unsupported or invalid Mermaid syntax (<code>${esc(hdr.slice(0, 40))}</code>) — not rendered as a flowchart.</div>`;
    return false;
  }

  window.AriaCanvasDiagrams = {
    renderDiagram,
    renderFlowchart,
    renderMermaid,
    parseMermaidClient,
    parseMermaidPieClient,
  };
})();

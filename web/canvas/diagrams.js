/* ARIA Canvas — Deterministic Educational SVG Diagram & Flowchart Engine (v6.0) */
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

  function downloadSvg(svgEl, filename) {
    if (!svgEl) return;
    const cl = svgEl.cloneNode(true); cl.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([cl.outerHTML], { type: "image/svg+xml;charset=utf-8" })); a.download = filename; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1800);
  }
  function makeSvg(w, h, lbl) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`); svg.setAttribute("class", "aria-svg-diagram"); svg.setAttribute("role", "img"); if (lbl) svg.setAttribute("aria-label", lbl);
    return svg;
  }
  const arrowDef = (id, refX = 6, sz = 7) => `<defs><marker id="${id}" markerWidth="${sz}" markerHeight="${sz}" refX="${refX}" refY="${sz / 2}" orient="auto"><path d="M0,0 L${sz},${sz / 2} L0,${sz} Z" class="diag-arrowhead"/></marker></defs>`;
  const svgBox = (x, y, w, h, lbl, cls = "diag-box", txtCls = "diag-node-text", rx = 6) => `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx}" class="${cls}"/><text x="${x + w / 2}" y="${y + h / 2 + 4}" text-anchor="middle" class="${txtCls}">${esc(lbl)}</text>`;
  const svgTxt = (x, y, lbl, cls = "diag-label-muted", anc = "middle") => `<text x="${x}" y="${y}" text-anchor="${anc}" class="${cls}">${lbl}</text>`;
  const svgLn = (x1, y1, x2, y2, cls = "diag-edge", m = "") => `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="${cls}"${m}/>`;

  function createHeader(title, subtitle, getSvg) {
    const head = document.createElement("div"); head.className = "canvas-card-head";
    head.innerHTML = `<div><strong>${esc(title || "Diagram")}</strong>${subtitle ? `<div class="canvas-sub">${esc(subtitle)}</div>` : ""}</div><div class="canvas-actions"><button type="button" class="tiny-btn act-svg">Export SVG</button></div>`;
    head.querySelector(".act-svg").onclick = () => { const safe = String(title || "diagram").toLowerCase().replace(/[^a-z0-9]+/g, "_").slice(0, 32); downloadSvg(getSvg(), `aria_${safe || "diagram"}.svg`); };
    return head;
  }
  function appendAltDescription(c, t) { if (!t) return; const d = document.createElement("div"); d.className = "canvas-alt-note"; d.textContent = t; c.appendChild(d); }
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
    const depth = Math.max(2, Math.min(5, treeDepth(root))), W = Math.max(580, Math.min(820, Math.pow(2, depth - 1) * 95)), lH = 74, svg = makeSvg(W, depth * lH + 46, data.title || kind);
    let eS = "", nS = ""; const hl = String(data.highlight || "").trim();
    const walk = (n, x, y, sp, lvl) => {
      if (!n || lvl > 5) return;
      const ny = y + lH, nsp = Math.max(44, sp * 0.52);
      if (n.left) { eS += svgLn(x, y, x - sp, ny); walk(n.left, x - sp, ny, nsp, lvl + 1); }
      if (n.right) { eS += svgLn(x, y, x + sp, ny); walk(n.right, x + sp, ny, nsp, lvl + 1); }
      const cls = hl && String(n.val) === hl ? "diag-node-circle active" : lvl === 1 ? "diag-node-circle root" : "diag-node-circle";
      nS += `<circle cx="${x}" cy="${y}" r="21" class="${cls}"/>` + svgTxt(x, y + 4, esc(String(n.val).slice(0, 8)), "diag-node-text") + (lvl === 1 ? svgTxt(x, y - 28, "root") : "");
    };
    walk(root, W / 2, 46, W / 4.2, 1);
    svg.innerHTML = `<g>${eS}</g><g>${nS}</g>`;
    return { svg, alt: `${data.title || kind}: nodes [${rawVals.join(", ")}]` };
  }

  function renderLinkedListSvg(data, doubly) {
    const items = (data.items && data.items.length ? data.items : ["12", "25", "48"]).slice(0, 8), cellW = doubly ? 128 : 106, gap = 34, W = Math.max(540, 36 + (items.length + 1) * (cellW + gap)), svg = makeSvg(W, 152, data.title || "Linked List");
    let out = arrowDef("diagArrowR", 7, 8) + `<defs><marker id="diagArrowL" markerWidth="8" markerHeight="8" refX="1" refY="4" orient="auto"><path d="M8,0 L0,4 L8,8 Z" class="diag-arrowhead"/></marker></defs>`;

    items.forEach((item, i) => {
      const x = 24 + i * (cellW + gap), y = 54, h = 44;
      out += `<rect x="${x}" y="${y}" width="${cellW}" height="${h}" rx="7" class="diag-box"/>`;
      if (doubly) {
        const s1 = x + 28, s2 = x + cellW - 28;
        out += svgLn(s1, y, s1, y + h, "diag-divider") + svgLn(s2, y, s2, y + h, "diag-divider");
        out += svgTxt(x + 14, y + 26, "prev") + svgTxt(x + cellW / 2, y + 26, esc(String(item).slice(0, 10)), "diag-node-text") + svgTxt(x + cellW - 14, y + 26, "next");
      } else {
        const sp = x + cellW - 30;
        out += svgLn(sp, y, sp, y + h, "diag-divider") + svgTxt(x + (cellW - 30) / 2, y + 27, esc(String(item).slice(0, 12)), "diag-node-text") + `<circle cx="${sp + 15}" cy="${y + h / 2}" r="4" class="diag-dot"/>`;
      }
      if (i === 0) out += svgTxt(x + cellW / 2, y - 12, "HEAD", "diag-accent-label");
      const ax1 = x + cellW, ax2 = ax1 + gap - 4;
      if (doubly && i < items.length - 1) out += svgLn(ax1, y + 15, ax2, y + 15, "diag-edge", ' marker-end="url(#diagArrowR)"') + svgLn(ax1 + 4, y + 30, ax1 + gap, y + 30, "diag-edge", ' marker-start="url(#diagArrowL)"');
      else out += svgLn(ax1, y + h / 2, ax2, y + h / 2, "diag-edge", ' marker-end="url(#diagArrowR)"');
    });

    const nx = 24 + items.length * (cellW + gap);
    out += svgBox(nx, 58, 66, 36, "NULL", "diag-box-muted", "diag-label-muted", 6);
    svg.innerHTML = out;
    return { svg, alt: `${doubly ? "Doubly" : "Singly"} Linked List: ${items.join(" -> ")} -> NULL` };
  }

  function renderStackSvg(data) {
    const items = (data.items && data.items.length ? data.items : ["10", "20", "30"]).slice(0, 8);
    const W = 520, itemH = 38, H = Math.max(220, items.length * (itemH + 8) + 74), svg = makeSvg(W, H, data.title || "Stack (LIFO)");
    const bx = 185, bw = 150, baseY = H - 30, topBoxY = baseY - (items.length * (itemH + 6) + 20);
    let out = `<path d="M ${bx - 8} ${topBoxY} L ${bx - 8} ${baseY} L ${bx + bw + 8} ${baseY} L ${bx + bw + 8} ${topBoxY}" fill="none" class="diag-bucket"/>`;
    items.forEach((item, i) => {
      const y = baseY - 10 - (i + 1) * itemH - i * 6, isTop = i === items.length - 1;
      out += svgBox(bx, y, bw, itemH, item, isTop ? "diag-box active" : "diag-box") + svgTxt(bx - 24, y + 24, `[${i}]`, "diag-label-muted", "end") + (isTop ? svgTxt(bx + bw + 26, y + 24, "← TOP (Push/Pop)", "diag-accent-label", "start") : "");
    });
    svg.innerHTML = out;
    return { svg, alt: `Stack bottom-to-top: [${items.join(", ")}]` };
  }

  function renderQueueOrArraySvg(data, isQueue) {
    const rawList = (data.items && data.items.length) ? data.items : (!isQueue && data.values && data.values.length) ? data.values.map(String) : (isQueue ? ["A", "B", "C", "D"] : ["10", "20", "30", "40", "50"]);
    const items = rawList.slice(0, 10), hiSet = new Set(Array.isArray(data.highlighted_indices) ? data.highlighted_indices.map(Number) : []), bw = 82, W = Math.max(520, items.length * (bw + 8) + 90), svg = makeSvg(W, 152, data.title || (isQueue ? "Queue (FIFO)" : "Array")), x0 = 40, y0 = 56;
    let out = items.map((item, i) => {
      const x = x0 + i * (bw + 6);
      return svgBox(x, y0, bw, 46, String(item).slice(0, 10), `diag-box${hiSet.has(i) ? " diag-box-hi" : ""}`) + `<text x="${x + bw / 2}" y="${y0 + 64}" text-anchor="middle" class="diag-label-muted">[${i}]</text>`;
    }).join("");
    if (isQueue && items.length) {
      out += `<text x="${x0 + bw / 2}" y="${y0 - 14}" text-anchor="middle" class="diag-accent-label">FRONT (Dequeue) ↓</text><text x="${x0 + (items.length - 1) * (bw + 6) + bw / 2}" y="${y0 - 14}" text-anchor="middle" class="diag-accent-label">REAR (Enqueue) ↓</text>`;
    }
    svg.innerHTML = out;
    return { svg, alt: `${isQueue ? "Queue" : "Array"}: [${items.join(", ")}]` };
  }

  function renderGraphSvg(data) {
    const nodes = Array.isArray(data.nodes) ? data.nodes.slice(0, 12) : [], edges = Array.isArray(data.edges) ? data.edges.slice(0, 24) : [];
    if (!nodes.length) return renderProcessOrPipelineSvg(data, "graph");
    const W = 680, H = Math.max(280, Math.min(400, 180 + Math.ceil(nodes.length / 4) * 76)), svg = makeSvg(W, H, data.title || "Relationship Graph"), cx = W / 2, cy = H / 2, pos = {};
    nodes.forEach((n, idx) => { const ang = -Math.PI / 2 + (idx / nodes.length) * Math.PI * 2; pos[n.id || `n${idx + 1}`] = { x: nodes.length === 1 ? cx : cx + W * 0.34 * Math.cos(ang), y: nodes.length === 1 ? cy : cy + H * 0.32 * Math.sin(ang), label: n.label || n.id || `N${idx + 1}` }; });
    let out = arrowDef("grArrow");
    edges.forEach((e) => {
      const a = pos[e.from], b = pos[e.to];
      if (!a || !b) return;
      const dx = b.x - a.x, dy = b.y - a.y, adx = Math.abs(dx), ady = Math.abs(dy);
      const t = Math.min(adx > 1 ? 60 / adx : 0.4, ady > 1 ? 21 / ady : 0.4, 0.42);
      const x1 = a.x + dx * t, y1 = a.y + dy * t, x2 = b.x - dx * t, y2 = b.y - dy * t;
      out += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" class="diag-edge" marker-end="url(#grArrow)"/>` + (e.label ? `<text x="${((x1 + x2) / 2).toFixed(1)}" y="${((y1 + y2) / 2 - 5).toFixed(1)}" text-anchor="middle" class="diag-edge-text">${esc(String(e.label).slice(0, 14))}</text>` : "");
    });
    Object.values(pos).forEach((p) => { out += svgBox(Number((p.x - 57).toFixed(1)), Number((p.y - 18).toFixed(1)), 114, 36, String(p.label).slice(0, 16), "diag-box", "diag-node-text", 8); });
    svg.innerHTML = out;
    return { svg, alt: `Graph diagram with ${nodes.length} nodes and ${edges.length} edges` };
  }

  function renderHashTableSvg(data) {
    const items = (data.items && data.items.length ? data.items : ["k1→B0", "k2→B2", "k3→B2", "k4→B4"]).slice(0, 6);
    const svg = makeSvg(580, 260, data.title || "Hash Table"), buckets = [0, 1, 2, 3, 4];
    let out = arrowDef("htArrow") + svgTxt(95, 26, "Hash Buckets") + svgTxt(350, 26, "Mapped Entries (Chaining)");
    buckets.forEach((b, idx) => {
      const y = 42 + idx * 42;
      out += svgBox(40, y, 110, 34, `Bucket ${b}`, "diag-box", "diag-node-text", 5);
      const matched = items.filter((it, j) => it.includes(`B${b}`) || (!/B\d/.test(it) && j % 5 === b));
      let curX = 210;
      if (matched.length) {
        out += svgLn(150, y + 17, curX - 4, y + 17, "diag-edge", ' marker-end="url(#htArrow)"');
        matched.slice(0, 3).forEach((m, mi) => {
          out += svgBox(curX, y + 2, 112, 30, m.slice(0, 16), "diag-box active", "diag-node-text", 5);
          if (mi < matched.length - 1) out += svgLn(curX + 112, y + 17, curX + 132, y + 17, "diag-edge", ' marker-end="url(#htArrow)"');
          curX += 136;
        });
      } else {
        out += svgLn(150, y + 17, 205, y + 17) + svgTxt(214, y + 21, "∅", "diag-label-muted", "start");
      }
    });
    svg.innerHTML = out;
    return { svg, alt: `Hash Table Buckets: ${items.join(", ")}` };
  }

  function renderMemoryHierarchySvg(data) {
    const levels = Array.isArray(data.levels) && data.levels.length ? data.levels : [
      { label: "Registers", detail: "~1 KB • < 1 ns" }, { label: "L1 / L2 / L3 Cache", detail: "64 KB - 16 MB • 1-12 ns" },
      { label: "Main RAM", detail: "16 GB • ~60 ns" }, { label: "NVMe SSD Storage", detail: "512 GB • ~50 µs" },
    ];
    const W = 620, tierH = 44, H = levels.length * (tierH + 10) + 56, svg = makeSvg(W, H, data.title || "Memory Hierarchy");
    let out = svgTxt(48, 34, "▲ Faster & Smaller", "diag-accent-label", "start") + svgTxt(48, H - 14, "▼ Larger & Persistent", "diag-label-muted", "start");
    levels.forEach((lv, i) => {
      const w = 190 + i * 76, x = (W - w) / 2 + 24, y = 26 + i * (tierH + 10);
      out += `<rect x="${x}" y="${y}" width="${w}" height="${tierH}" rx="7" class="diag-box${i === 0 ? " active" : ""}"/>` + svgTxt(x + w / 2, y + 18, esc(lv.label), "diag-node-text") + svgTxt(x + w / 2, y + 35, esc(lv.detail));
    });
    svg.innerHTML = out;
    return { svg, alt: levels.map((l) => `${l.label} (${l.detail})`).join(" > ") };
  }

  function renderCacheMappingSvg(data) {
    const svg = makeSvg(640, 220, data.title || "Cache Mapping");
    let out = arrowDef("cmArr") + svgTxt(320, 24, "32-bit / 64-bit Physical Address Breakdown") +
      svgBox(70, 38, 210, 40, "Tag Bits", "diag-box active", "diag-node-text", 5) + svgBox(284, 38, 160, 40, "Set / Index Bits", "diag-box", "diag-node-text", 5) + svgBox(448, 38, 122, 40, "Block Offset", "diag-box-muted", "diag-label-muted", 5) +
      `<rect x="110" y="122" width="420" height="72" rx="7" class="diag-box"/>` + svgLn(170, 122, 170, 194, "diag-divider") + svgLn(290, 122, 290, 194, "diag-divider") +
      svgTxt(140, 148, "Valid") + svgTxt(140, 174, "1", "diag-accent-label") + svgTxt(230, 148, "Stored Tag") + svgTxt(230, 174, "Tag == Addr.Tag?", "diag-node-text") + svgTxt(410, 148, "Cache Data Line") + svgTxt(410, 174, "Hit → Return Word[Offset]", "diag-node-text") +
      svgLn(364, 78, 364, 118, "diag-edge", ' marker-end="url(#cmArr)"') + svgLn(175, 78, 225, 118, "diag-edge", ' marker-end="url(#cmArr)"');
    svg.innerHTML = out;
    return { svg, alt: "Physical address split into Tag, Index, and Offset feeding Cache Valid/Tag comparator and Data Line." };
  }

  function renderCpuDatapathSvg(data) {
    const svg = makeSvg(660, 235, data.title || "CPU Datapath");
    const blocks = [
      [24, 84, 72, 56, "PC", "Address", 0], [120, 84, 108, 56, "Instr Mem", "Fetch", 0], [252, 22, 112, 46, "Control Unit", "Signals", 1],
      [252, 86, 112, 56, "Registers", "Rs1, Rs2, Rd", 0], [392, 86, 92, 56, "ALU", "Execute", 1], [512, 86, 114, 56, "Data Mem", "Load / Store", 0],
    ];
    let out = arrowDef("cpuArr");
    blocks.forEach(([x, y, w, h, t, s, a]) => {
      out += `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="7" class="diag-box${a ? " active" : ""}"/>` + svgTxt(x + w / 2, y + 24, esc(t), "diag-node-text") + svgTxt(x + w / 2, y + 42, esc(s));
    });
    [[96, 112, 116, 112], [228, 112, 248, 112], [228, 102, 248, 45], [364, 112, 388, 112], [484, 112, 508, 112], [364, 45, 438, 82]]
      .forEach(([x1, y1, x2, y2]) => { out += svgLn(x1, y1, x2, y2, "diag-edge", ' marker-end="url(#cpuArr)"'); });
    out += `<path d="M 569 142 L 569 196 L 308 196 L 308 146" fill="none" class="diag-edge" marker-end="url(#cpuArr)"/>` + svgTxt(440, 188, "Writeback (Rd ← Result)", "diag-accent-label");
    svg.innerHTML = out;
    return { svg, alt: "CPU Datapath: PC -> Instruction Memory -> Control Unit & Register File -> ALU -> Data Memory -> Writeback." };
  }

  function renderProcessOrPipelineSvg(data, kind) {
    const items = (data.items && data.items.length ? data.items : kind === "pipeline" ? ["IF (Fetch)", "ID (Decode)", "EX (Execute)", "MEM (Memory)", "WB (Writeback)"] : ["Input", "Process", "Transform", "Verify", "Output"]).slice(0, 8);
    const bw = 112, gap = 22, svg = makeSvg(Math.max(560, items.length * (bw + gap) + 32), 136, data.title || kind);
    let out = arrowDef("stArr");
    items.forEach((lbl, i) => {
      const x = 22 + i * (bw + gap);
      out += svgBox(x, 46, bw, 48, String(lbl).slice(0, 18), i === 0 ? "diag-box active" : "diag-box", "diag-node-text", 8);
      if (i < items.length - 1) out += `<line x1="${x + bw}" y1="70" x2="${x + bw + gap - 4}" y2="70" class="diag-edge" marker-end="url(#stArr)"/>`;
    });
    svg.innerHTML = out;
    return { svg, alt: items.join(" -> ") };
  }

  function renderSignalSvg(data, discrete) {
    const svg = makeSvg(620, 200, data.title || "Signal Diagram"), ox = 50, oy = 112, gw = 530;
    let out = `<line x1="${ox}" y1="${oy}" x2="${ox + gw}" y2="${oy}" class="diag-divider"/><line x1="${ox}" y1="24" x2="${ox}" y2="178" class="diag-divider"/>`;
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
    const BUILT = {
      bst: () => renderTreeSvg(data, kind), avl_tree: () => renderTreeSvg(data, kind), binary_tree: () => renderTreeSvg(data, kind), heap: () => renderTreeSvg(data, kind),
      linked_list: () => renderLinkedListSvg(data, false), doubly_linked_list: () => renderLinkedListSvg(data, true),
      stack: () => renderStackSvg(data), queue: () => renderQueueOrArraySvg(data, true), array: () => renderQueueOrArraySvg(data, false),
      hash_table: () => renderHashTableSvg(data), memory_hierarchy: () => renderMemoryHierarchySvg(data), layers: () => renderMemoryHierarchySvg(data),
      cache_mapping: () => renderCacheMappingSvg(data), cpu_datapath: () => renderCpuDatapathSvg(data),
      continuous_signal: () => renderSignalSvg(data, false), discrete_signal: () => renderSignalSvg(data, true), time_shift: () => renderSignalSvg(data, false),
    };
    const built = ((kind === "graph" || kind === "block_diagram") && Array.isArray(data.nodes) && data.nodes.length)
      ? renderGraphSvg(data)
      : (BUILT[kind] ? BUILT[kind]() : renderProcessOrPipelineSvg(data, kind));
    container.appendChild(createHeader(data.title || kind.replace(/_/g, " "), data.caption, () => built.svg, built.alt));
    container.appendChild(built.svg);
    appendAltDescription(container, built.alt);
  }

  // ── Flowchart Topological Layout & Mermaid Safe Parser ────────────────────

  function parseMermaidClient(src) {
    const lines = String(src || "")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith("%%"));
    if (!lines.length) return null;
    const first = lines[0].toLowerCase();
    if (!first.startsWith("flowchart ") && !first.startsWith("graph ")) return null;
    const direction = first.includes("lr") || first.includes("rl") ? "LR" : "TD";

    const nodes = new Map();
    const edges = [];

    function regNode(rawTok) {
      const tok = rawTok.trim();
      const m = tok.match(/^([A-Za-z0-9_]+)\s*(?:\(\((.+?)\)\)|\[(.+?)\]|\{(.+?)\}|\((.+?)\))?$/);
      let id, label, shape;
      if (!m) {
        id = tok.replace(/[^A-Za-z0-9_]/g, "_").slice(0, 24) || `n${nodes.size + 1}`;
        label = tok.slice(0, 64);
        shape = "rect";
      } else {
        id = m[1].slice(0, 24);
        if (m[2]) {
          label = m[2];
          shape = "pill";
        } else if (m[4]) {
          label = m[4];
          shape = "diamond";
        } else if (m[5]) {
          label = m[5];
          shape = "rounded";
        } else {
          label = m[3] || id; shape = "rect";
        }
      }
      if (!nodes.has(id) && nodes.size < 40) nodes.set(id, { id, label: String(label).slice(0, 64), shape });
      return id;
    }

    const edgeRe = /^(.+?)\s*(?:--+>\s*(?:\|([^|]+)\|\s*)?|-\.->\s*(?:\|([^|]+)\|\s*)?|-->\s*)(.+)$/;
    for (let i = 1; i < lines.length; i++) {
      const ln = lines[i], low = ln.toLowerCase();
      if (low.startsWith("click ") || low.startsWith("classdef ") || low.startsWith("style ") || low.includes("<script")) continue;
      const em = ln.match(edgeRe);
      if (em && edges.length < 80) edges.push({ from: regNode(em[1]), to: regNode(em[4]), label: (em[2] || em[3] || "").slice(0, 40) });
      else if (ln.includes("[") || ln.includes("{") || ln.includes("(")) regNode(ln);
    }
    return nodes.size ? { title: "Flowchart", direction, nodes: Array.from(nodes.values()), edges } : null;
  }

  function renderFlowchart(container, data) {
    if (!container) return;
    container.innerHTML = "";
    const nodes = Array.isArray(data?.nodes) ? data.nodes.slice(0, 40) : [], edges = Array.isArray(data?.edges) ? data.edges.slice(0, 80) : [];
    if (!nodes.length) { container.innerHTML = '<div class="canvas-fallback">No flowchart nodes provided.</div>'; return; }

    const dir = String(data?.direction || "TD").toUpperCase() === "LR" ? "LR" : "TD", idSet = new Set(nodes.map((n) => n.id)), adjAll = new Map(nodes.map((n) => [n.id, []]));
    edges.forEach((e) => { if (idSet.has(e.from) && idSet.has(e.to) && e.from !== e.to) adjAll.get(e.from).push(e.to); });
    const visState = new Map(), backEdges = new Set();
    const dfsCycle = (u) => {
      visState.set(u, 1);
      for (const v of adjAll.get(u) || []) { const st = visState.get(v) || 0; if (st === 1) backEdges.add(`${u}=>${v}`); else if (st === 0) dfsCycle(v); }
      visState.set(u, 2);
    };
    nodes.forEach((n) => { if ((visState.get(n.id) || 0) === 0) dfsCycle(n.id); });

    const adj = new Map(nodes.map((n) => [n.id, []])), indeg = new Map(nodes.map((n) => [n.id, 0]));
    edges.forEach((e) => { if (idSet.has(e.from) && idSet.has(e.to) && e.from !== e.to && !backEdges.has(`${e.from}=>${e.to}`)) { adj.get(e.from).push(e.to); indeg.set(e.to, (indeg.get(e.to) || 0) + 1); } });

    const layer = new Map(), queue = [];
    nodes.forEach((n) => { if ((indeg.get(n.id) || 0) === 0) { layer.set(n.id, 0); queue.push(n.id); } });
    for (let qi = 0; qi < queue.length && qi < 300; qi++) {
      const u = queue[qi], lu = layer.get(u) || 0;
      (adj.get(u) || []).forEach((v) => { if ((layer.get(v) || 0) <= lu) layer.set(v, lu + 1); indeg.set(v, (indeg.get(v) || 1) - 1); if (indeg.get(v) <= 0 && !queue.includes(v)) queue.push(v); });
    }
    nodes.forEach((n, idx) => { if (!layer.has(n.id)) layer.set(n.id, idx === 0 ? 0 : 1); });

    const buckets = new Map();
    nodes.forEach((n) => { const l = layer.get(n.id) || 0; if (!buckets.has(l)) buckets.set(l, []);
      buckets.get(l).push(n);
    });
    const maxRank = Math.max(...buckets.keys());
    const maxCols = Math.max(...Array.from(buckets.values()).map((b) => b.length), 1);

    const maxLabelLen = Math.max(...nodes.map((n) => String(n.label || "").length), 12);
    const nodeW = Math.max(168, Math.min(242, Math.round(maxLabelLen * 7.6 + 34)));
    const nodeH = 44;
    const gapX = dir === "LR" ? 68 : 54;
    const gapY = dir === "LR" ? 38 : 56;
    const pad = 42;
    const extraRail = backEdges.size ? 52 : 14;

    const W = dir === "LR" ? (maxRank + 1) * (nodeW + gapX) + pad * 2 : maxCols * (nodeW + gapX) + pad * 2 + extraRail;
    const H = dir === "LR" ? maxCols * (nodeH + gapY) + pad * 2 + extraRail : (maxRank + 1) * (nodeH + gapY) + pad * 2;
    const pos = new Map();

    for (let r = 0; r <= maxRank; r++) {
      const rn = buckets.get(r) || [];
      rn.forEach((n, i) => {
        const span = dir === "LR" ? rn.length * (nodeH + gapY) - gapY : rn.length * (nodeW + gapX) - gapX;
        const st = ((dir === "LR" ? H : W) - extraRail - span) / 2;
        pos.set(n.id, dir === "LR" ? { rank: r, cx: pad + r * (nodeW + gapX) + nodeW / 2, cy: st + i * (nodeH + gapY) + nodeH / 2 } : { rank: r, cx: st + i * (nodeW + gapX) + nodeW / 2, cy: pad + r * (nodeH + gapY) + nodeH / 2 });
      });
    }
    const svg = makeSvg(Math.max(480, W), Math.max(220, H), data.title || "Flowchart");
    let edgesSvg = arrowDef("fcArr", 7, 8), labelsSvg = "";
    edges.forEach((e) => {
      const a = pos.get(e.from), b = pos.get(e.to); if (!a || !b) return;
      let pathD = "", mx = (a.cx + b.cx) / 2, my = (a.cy + b.cy) / 2;
      if (dir === "TD") {
        const sy = a.cy + nodeH / 2, ey = b.cy - nodeH / 2 - 4;
        if (b.cy <= a.cy) { const ox = Math.max(a.cx, b.cx) + nodeW * 0.72 + 24; pathD = `M ${a.cx + nodeW / 2} ${a.cy} C ${ox} ${a.cy}, ${ox} ${b.cy}, ${b.cx + nodeW / 2 + 4} ${b.cy}`; mx = ox - 18; }
        else if (b.rank - a.rank > 1 && Math.abs(b.cx - a.cx) < nodeW * 0.45) { const ox = Math.min(a.cx, b.cx) - nodeW * 0.72 - 18; pathD = `M ${a.cx - nodeW / 2} ${a.cy} C ${ox} ${a.cy}, ${ox} ${b.cy}, ${b.cx - nodeW / 2 - 4} ${b.cy}`; mx = ox + 12; }
        else { const cY = (sy + ey) / 2; pathD = `M ${a.cx} ${sy} C ${a.cx} ${cY}, ${b.cx} ${cY}, ${b.cx} ${ey}`; }
      } else {
        const sx = a.cx + nodeW / 2, ex = b.cx - nodeW / 2 - 4;
        if (b.cx <= a.cx) { const oy = Math.max(a.cy, b.cy) + nodeH * 0.95 + 16; pathD = `M ${a.cx} ${a.cy + nodeH / 2} C ${a.cx} ${oy}, ${b.cx} ${oy}, ${b.cx} ${b.cy + nodeH / 2 + 4}`; my = oy - 12; }
        else { const cX = (sx + ex) / 2; pathD = `M ${sx} ${a.cy} C ${cX} ${a.cy}, ${cX} ${b.cy}, ${ex} ${b.cy}`; }
      }
      edgesSvg += `<path d="${pathD}" fill="none" class="diag-edge" marker-end="url(#fcArr)"/>`;
      if (e.label) { const lw = Math.min(86, e.label.length * 7 + 16); labelsSvg += `<rect x="${mx - lw / 2}" y="${my - 10}" width="${lw}" height="18" rx="4" class="diag-edge-pill"/>` + svgTxt(mx, my + 3, esc(e.label), "diag-accent-label"); }
    });

    const nodesSvg = nodes.map((n) => {
      const p = pos.get(n.id);
      if (!p) return "";
      const x = p.cx - nodeW / 2, y = p.cy - nodeH / 2, rawLbl = String(n.label || ""), dispLbl = rawLbl.length > 29 ? rawLbl.slice(0, 28) + "…" : rawLbl;
      if (n.shape === "diamond") {
        const hw = nodeW * 0.58, hh = nodeH * 0.68;
        return `<polygon points="${p.cx},${p.cy - hh} ${p.cx + hw},${p.cy} ${p.cx},${p.cy + hh} ${p.cx - hw},${p.cy}" class="diag-box active"/><text x="${p.cx}" y="${p.cy + 4}" text-anchor="middle" class="diag-node-text">${esc(dispLbl)}</text>`;
      }
      return svgBox(x, y, nodeW, nodeH, dispLbl, `diag-box${n.shape === "pill" ? " active" : ""}`, "diag-node-text", n.shape === "pill" ? 22 : n.shape === "rounded" ? 12 : 6);
    }).join("");

    svg.innerHTML = edgesSvg + nodesSvg + labelsSvg;
    container.appendChild(createHeader(data.title || "Flowchart", `${nodes.length} steps • ${dir}`, () => svg));
    container.appendChild(svg);
  }

  function renderMermaid(container, mermaidSrc) {
    const parsed = parseMermaidClient(mermaidSrc);
    if (parsed) {
      renderFlowchart(container, parsed);
    } else {
      container.innerHTML = `<pre class="canvas-fallback"><code>${esc(mermaidSrc)}</code></pre>`;
    }
  }

  window.AriaCanvasDiagrams = {
    renderDiagram,
    renderFlowchart,
    renderMermaid,
  };
})();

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
    const clone = svgEl.cloneNode(true);
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    const blob = new Blob([clone.outerHTML], { type: "image/svg+xml;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1800);
  }

  function makeSvg(viewW, viewH, ariaLabel) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", `0 0 ${viewW} ${viewH}`);
    svg.setAttribute("class", "aria-svg-diagram");
    svg.setAttribute("role", "img");
    if (ariaLabel) svg.setAttribute("aria-label", ariaLabel);
    return svg;
  }

  function createHeader(title, subtitle, getSvg, altText) {
    const head = document.createElement("div");
    head.className = "canvas-card-head";
    head.innerHTML = `
      <div>
        <strong>${esc(title || "Diagram")}</strong>
        ${subtitle ? `<div class="canvas-sub">${esc(subtitle)}</div>` : ""}
      </div>
      <div class="canvas-actions">
        <button type="button" class="tiny-btn act-svg">Export SVG</button>
      </div>`;
    head.querySelector(".act-svg").onclick = () => {
      const safe = String(title || "diagram")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "_")
        .slice(0, 32);
      downloadSvg(getSvg(), `aria_${safe || "diagram"}.svg`);
    };
    return head;
  }

  function appendAltDescription(container, text) {
    if (!text) return;
    const alt = document.createElement("div");
    alt.className = "canvas-alt-note";
    alt.textContent = text;
    container.appendChild(alt);
  }

  // ── Tree Builder (BST / AVL / Heap / Binary Tree) ──────────────────────────

  function insertBst(root, val) {
    if (!root) return { val, left: null, right: null };
    const nVal = Number(val);
    const rVal = Number(root.val);
    if (!Number.isNaN(nVal) && !Number.isNaN(rVal)) {
      if (nVal <= rVal) root.left = insertBst(root.left, val);
      else root.right = insertBst(root.right, val);
    } else {
      if (String(val) <= String(root.val)) root.left = insertBst(root.left, val);
      else root.right = insertBst(root.right, val);
    }
    return root;
  }

  function buildLevelTree(vals, idx = 0) {
    if (idx >= vals.length || vals[idx] === null || vals[idx] === undefined) return null;
    return {
      val: vals[idx],
      left: buildLevelTree(vals, 2 * idx + 1),
      right: buildLevelTree(vals, 2 * idx + 2),
    };
  }

  function treeDepth(node) {
    if (!node) return 0;
    return 1 + Math.max(treeDepth(node.left), treeDepth(node.right));
  }

  function renderTreeSvg(data, kind) {
    const rawVals =
      Array.isArray(data.values) && data.values.length
        ? data.values
        : Array.isArray(data.items) && data.items.length
          ? data.items
          : kind === "heap"
            ? [95, 78, 82, 40, 61, 55, 70]
            : [50, 30, 70, 20, 40, 60, 80];

    let root = null;
    if (kind === "bst" || kind === "avl_tree") {
      rawVals.slice(0, 15).forEach((v) => {
        root = insertBst(root, v);
      });
    } else {
      root = buildLevelTree(rawVals.slice(0, 15), 0);
    }

    const depth = Math.max(2, Math.min(5, treeDepth(root)));
    const W = Math.max(580, Math.min(820, Math.pow(2, depth - 1) * 95));
    const levelH = 74;
    const H = depth * levelH + 46;
    const svg = makeSvg(W, H, data.title || kind);

    let edgesSvg = "";
    let nodesSvg = "";
    const hl = String(data.highlight || "").trim();

    function walk(node, x, y, spread, lvl) {
      if (!node || lvl > 5) return;
      const nextY = y + levelH;
      const nextSpread = Math.max(44, spread * 0.52);
      if (node.left) {
        const lx = x - spread;
        edgesSvg += `<line x1="${x}" y1="${y}" x2="${lx}" y2="${nextY}" class="diag-edge"/>`;
        walk(node.left, lx, nextY, nextSpread, lvl + 1);
      }
      if (node.right) {
        const rx = x + spread;
        edgesSvg += `<line x1="${x}" y1="${y}" x2="${rx}" y2="${nextY}" class="diag-edge"/>`;
        walk(node.right, rx, nextY, nextSpread, lvl + 1);
      }
      const isHl = hl && String(node.val) === hl;
      const cls = isHl ? "diag-node-circle active" : lvl === 1 ? "diag-node-circle root" : "diag-node-circle";
      nodesSvg += `<circle cx="${x}" cy="${y}" r="21" class="${cls}"/>`;
      nodesSvg += `<text x="${x}" y="${y + 4}" text-anchor="middle" class="diag-node-text">${esc(String(node.val).slice(0, 8))}</text>`;
      if (lvl === 1) {
        nodesSvg += `<text x="${x}" y="${y - 28}" text-anchor="middle" class="diag-label-muted">root</text>`;
      }
    }

    walk(root, W / 2, 46, W / 4.2, 1);
    svg.innerHTML = `<g>${edgesSvg}</g><g>${nodesSvg}</g>`;
    return {
      svg,
      alt: `${data.title || kind}: nodes [${rawVals.slice(0, 15).join(", ")}]`,
    };
  }

  // ── Linear Data Structures (Linked List / Stack / Queue / Array / Hash) ───

  function renderLinkedListSvg(data, doubly) {
    const items = (data.items && data.items.length ? data.items : ["12", "25", "48"]).slice(0, 8);
    const cellW = doubly ? 128 : 106;
    const gap = 34;
    const totalCols = items.length + 1;
    const W = Math.max(540, 36 + totalCols * (cellW + gap));
    const H = 152;
    const svg = makeSvg(W, H, data.title || "Linked List");

    let out = `
      <defs>
        <marker id="diagArrowR" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
          <path d="M0,0 L8,4 L0,8 Z" class="diag-arrowhead"/>
        </marker>
        <marker id="diagArrowL" markerWidth="8" markerHeight="8" refX="1" refY="4" orient="auto">
          <path d="M8,0 L0,4 L8,8 Z" class="diag-arrowhead"/>
        </marker>
      </defs>`;

    items.forEach((item, i) => {
      const x = 24 + i * (cellW + gap);
      const y = 54;
      const h = 44;
      out += `<rect x="${x}" y="${y}" width="${cellW}" height="${h}" rx="7" class="diag-box"/>`;
      if (doubly) {
        const s1 = x + 28;
        const s2 = x + cellW - 28;
        out += `<line x1="${s1}" y1="${y}" x2="${s1}" y2="${y + h}" class="diag-divider"/>`;
        out += `<line x1="${s2}" y1="${y}" x2="${s2}" y2="${y + h}" class="diag-divider"/>`;
        out += `<text x="${x + 14}" y="${y + 26}" text-anchor="middle" class="diag-label-muted">prev</text>`;
        out += `<text x="${x + cellW / 2}" y="${y + 26}" text-anchor="middle" class="diag-node-text">${esc(String(item).slice(0, 10))}</text>`;
        out += `<text x="${x + cellW - 14}" y="${y + 26}" text-anchor="middle" class="diag-label-muted">next</text>`;
      } else {
        const sp = x + cellW - 30;
        out += `<line x1="${sp}" y1="${y}" x2="${sp}" y2="${y + h}" class="diag-divider"/>`;
        out += `<text x="${x + (cellW - 30) / 2}" y="${y + 27}" text-anchor="middle" class="diag-node-text">${esc(String(item).slice(0, 12))}</text>`;
        out += `<circle cx="${sp + 15}" cy="${y + h / 2}" r="4" class="diag-dot"/>`;
      }
      if (i === 0) {
        out += `<text x="${x + cellW / 2}" y="${y - 12}" text-anchor="middle" class="diag-accent-label">HEAD</text>`;
      }
      // Next arrow
      const ax1 = x + cellW;
      const ax2 = ax1 + gap - 4;
      if (doubly && i < items.length - 1) {
        out += `<line x1="${ax1}" y1="${y + 15}" x2="${ax2}" y2="${y + 15}" class="diag-edge" marker-end="url(#diagArrowR)"/>`;
        out += `<line x1="${ax1 + 4}" y1="${y + 30}" x2="${ax1 + gap}" y2="${y + 30}" class="diag-edge" marker-start="url(#diagArrowL)"/>`;
      } else {
        out += `<line x1="${ax1}" y1="${y + h / 2}" x2="${ax2}" y2="${y + h / 2}" class="diag-edge" marker-end="url(#diagArrowR)"/>`;
      }
    });

    const nx = 24 + items.length * (cellW + gap);
    out += `<rect x="${nx}" y="58" width="66" height="36" rx="6" class="diag-box-muted"/>`;
    out += `<text x="${nx + 33}" y="81" text-anchor="middle" class="diag-label-muted">NULL</text>`;
    svg.innerHTML = out;
    return { svg, alt: `${doubly ? "Doubly" : "Singly"} Linked List: ${items.join(" -> ")} -> NULL` };
  }

  function renderStackSvg(data) {
    const items = (data.items && data.items.length ? data.items : ["10", "20", "30"]).slice(0, 8);
    const W = 520;
    const itemH = 38;
    const H = Math.max(220, items.length * (itemH + 8) + 74);
    const svg = makeSvg(W, H, data.title || "Stack (LIFO)");
    const bx = 185;
    const bw = 150;
    const baseY = H - 30;
    const topBoxY = baseY - (items.length * (itemH + 6) + 20);

    let out = `<path d="M ${bx - 8} ${topBoxY} L ${bx - 8} ${baseY} L ${bx + bw + 8} ${baseY} L ${bx + bw + 8} ${topBoxY}" fill="none" class="diag-bucket"/>`;
    items.forEach((item, i) => {
      const y = baseY - 10 - (i + 1) * itemH - i * 6;
      const isTop = i === items.length - 1;
      out += `<rect x="${bx}" y="${y}" width="${bw}" height="${itemH}" rx="6" class="${isTop ? "diag-box active" : "diag-box"}"/>`;
      out += `<text x="${bx + bw / 2}" y="${y + 24}" text-anchor="middle" class="diag-node-text">${esc(item)}</text>`;
      out += `<text x="${bx - 24}" y="${y + 24}" text-anchor="end" class="diag-label-muted">[${i}]</text>`;
      if (isTop) {
        out += `<text x="${bx + bw + 26}" y="${y + 24}" class="diag-accent-label">← TOP (Push/Pop)</text>`;
      }
    });
    svg.innerHTML = out;
    return { svg, alt: `Stack bottom-to-top: [${items.join(", ")}]` };
  }

  function renderQueueOrArraySvg(data, isQueue) {
    const items = (data.items && data.items.length ? data.items : isQueue ? ["A", "B", "C", "D"] : ["10", "20", "30", "40", "50"]).slice(0, 10);
    const bw = 82;
    const W = Math.max(520, items.length * (bw + 8) + 90);
    const H = 152;
    const svg = makeSvg(W, H, data.title || (isQueue ? "Queue (FIFO)" : "Array"));
    const x0 = 40;
    const y0 = 56;
    let out = "";
    items.forEach((item, i) => {
      const x = x0 + i * (bw + 6);
      out += `<rect x="${x}" y="${y0}" width="${bw}" height="46" rx="6" class="diag-box"/>`;
      out += `<text x="${x + bw / 2}" y="${y0 + 28}" text-anchor="middle" class="diag-node-text">${esc(String(item).slice(0, 10))}</text>`;
      out += `<text x="${x + bw / 2}" y="${y0 + 64}" text-anchor="middle" class="diag-label-muted">[${i}]</text>`;
    });
    if (isQueue && items.length) {
      out += `<text x="${x0 + bw / 2}" y="${y0 - 14}" text-anchor="middle" class="diag-accent-label">FRONT (Dequeue) ↓</text>`;
      const rx = x0 + (items.length - 1) * (bw + 6) + bw / 2;
      out += `<text x="${rx}" y="${y0 - 14}" text-anchor="middle" class="diag-accent-label">REAR (Enqueue) ↓</text>`;
    }
    svg.innerHTML = out;
    return { svg, alt: `${isQueue ? "Queue" : "Array"}: [${items.join(", ")}]` };
  }

  function renderHashTableSvg(data) {
    const items = (data.items && data.items.length ? data.items : ["k1→B0", "k2→B2", "k3→B2", "k4→B4"]).slice(0, 6);
    const W = 580;
    const H = 260;
    const svg = makeSvg(W, H, data.title || "Hash Table");
    const buckets = [0, 1, 2, 3, 4];
    let out = `<defs><marker id="htArrow" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0 L7,3.5 L0,7 Z" class="diag-arrowhead"/></marker></defs>`;
    out += `<text x="95" y="26" text-anchor="middle" class="diag-label-muted">Hash Buckets</text>`;
    out += `<text x="350" y="26" text-anchor="middle" class="diag-label-muted">Mapped Entries (Chaining)</text>`;
    buckets.forEach((b, idx) => {
      const y = 42 + idx * 42;
      out += `<rect x="40" y="${y}" width="110" height="34" rx="5" class="diag-box"/>`;
      out += `<text x="95" y="${y + 21}" text-anchor="middle" class="diag-node-text">Bucket ${b}</text>`;
      const matched = items.filter((it, j) => it.includes(`B${b}`) || (!/B\d/.test(it) && j % buckets.length === b));
      let curX = 210;
      if (matched.length) {
        out += `<line x1="150" y1="${y + 17}" x2="${curX - 4}" y2="${y + 17}" class="diag-edge" marker-end="url(#htArrow)"/>`;
        matched.slice(0, 3).forEach((m, mi) => {
          out += `<rect x="${curX}" y="${y + 2}" width="112" height="30" rx="5" class="diag-box active"/>`;
          out += `<text x="${curX + 56}" y="${y + 21}" text-anchor="middle" class="diag-node-text">${esc(m.slice(0, 16))}</text>`;
          if (mi < matched.length - 1) {
            out += `<line x1="${curX + 112}" y1="${y + 17}" x2="${curX + 132}" y2="${y + 17}" class="diag-edge" marker-end="url(#htArrow)"/>`;
          }
          curX += 136;
        });
      } else {
        out += `<line x1="150" y1="${y + 17}" x2="205" y2="${y + 17}" class="diag-edge"/>`;
        out += `<text x="214" y="${y + 21}" class="diag-label-muted">∅</text>`;
      }
    });
    svg.innerHTML = out;
    return { svg, alt: `Hash Table Buckets: ${items.join(", ")}` };
  }

  // ── Computer Organization Diagrams ─────────────────────────────────────────

  function renderMemoryHierarchySvg(data) {
    const levels =
      Array.isArray(data.levels) && data.levels.length
        ? data.levels
        : [
            { label: "Registers", detail: "~1 KB • < 1 ns" },
            { label: "L1 / L2 / L3 Cache", detail: "64 KB - 16 MB • 1-12 ns" },
            { label: "Main RAM", detail: "16 GB • ~60 ns" },
            { label: "NVMe SSD Storage", detail: "512 GB • ~50 µs" },
          ];
    const W = 620;
    const tierH = 44;
    const H = levels.length * (tierH + 10) + 56;
    const svg = makeSvg(W, H, data.title || "Memory Hierarchy");
    let out = `<text x="48" y="34" class="diag-accent-label">▲ Faster & Smaller</text>`;
    out += `<text x="48" y="${H - 14}" class="diag-label-muted">▼ Larger & Persistent</text>`;
    levels.forEach((lv, i) => {
      const w = 190 + i * 76;
      const x = (W - w) / 2 + 24;
      const y = 26 + i * (tierH + 10);
      out += `<rect x="${x}" y="${y}" width="${w}" height="${tierH}" rx="7" class="${i === 0 ? "diag-box active" : "diag-box"}"/>`;
      out += `<text x="${x + w / 2}" y="${y + 18}" text-anchor="middle" class="diag-node-text">${esc(lv.label)}</text>`;
      out += `<text x="${x + w / 2}" y="${y + 35}" text-anchor="middle" class="diag-label-muted">${esc(lv.detail)}</text>`;
    });
    svg.innerHTML = out;
    return { svg, alt: levels.map((l) => `${l.label} (${l.detail})`).join(" > ") };
  }

  function renderCacheMappingSvg(data) {
    const W = 640;
    const H = 220;
    const svg = makeSvg(W, H, data.title || "Cache Mapping");
    let out = `<defs><marker id="cmArr" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0 L7,3.5 L0,7 Z" class="diag-arrowhead"/></marker></defs>`;
    out += `<text x="320" y="24" text-anchor="middle" class="diag-label-muted">32-bit / 64-bit Physical Address Breakdown</text>`;
    // Address fields
    out += `<rect x="70" y="38" width="210" height="40" rx="5" class="diag-box active"/><text x="175" y="62" text-anchor="middle" class="diag-node-text">Tag Bits</text>`;
    out += `<rect x="284" y="38" width="160" height="40" rx="5" class="diag-box"/><text x="364" y="62" text-anchor="middle" class="diag-node-text">Set / Index Bits</text>`;
    out += `<rect x="448" y="38" width="122" height="40" rx="5" class="diag-box-muted"/><text x="509" y="62" text-anchor="middle" class="diag-label-muted">Block Offset</text>`;
    // Cache Table
    out += `<rect x="110" y="122" width="420" height="72" rx="7" class="diag-box"/>`;
    out += `<line x1="170" y1="122" x2="170" y2="194" class="diag-divider"/>`;
    out += `<line x1="290" y1="122" x2="290" y2="194" class="diag-divider"/>`;
    out += `<text x="140" y="148" text-anchor="middle" class="diag-label-muted">Valid</text><text x="140" y="174" text-anchor="middle" class="diag-accent-label">1</text>`;
    out += `<text x="230" y="148" text-anchor="middle" class="diag-label-muted">Stored Tag</text><text x="230" y="174" text-anchor="middle" class="diag-node-text">Tag == Addr.Tag?</text>`;
    out += `<text x="410" y="148" text-anchor="middle" class="diag-label-muted">Cache Data Line</text><text x="410" y="174" text-anchor="middle" class="diag-node-text">Hit → Return Word[Offset]</text>`;
    // Connectors
    out += `<line x1="364" y1="78" x2="364" y2="118" class="diag-edge" marker-end="url(#cmArr)"/>`;
    out += `<line x1="175" y1="78" x2="225" y2="118" class="diag-edge" marker-end="url(#cmArr)"/>`;
    svg.innerHTML = out;
    return { svg, alt: "Physical address split into Tag, Index, and Offset feeding Cache Valid/Tag comparator and Data Line." };
  }

  function renderCpuDatapathSvg(data) {
    const W = 660;
    const H = 235;
    const svg = makeSvg(W, H, data.title || "CPU Datapath");
    const blocks = [
      { x: 24, y: 84, w: 72, h: 56, title: "PC", sub: "Address" },
      { x: 120, y: 84, w: 108, h: 56, title: "Instr Mem", sub: "Fetch" },
      { x: 252, y: 22, w: 112, h: 46, title: "Control Unit", sub: "Signals", active: true },
      { x: 252, y: 86, w: 112, h: 56, title: "Registers", sub: "Rs1, Rs2, Rd" },
      { x: 392, y: 86, w: 92, h: 56, title: "ALU", sub: "Execute", active: true },
      { x: 512, y: 86, w: 114, h: 56, title: "Data Mem", sub: "Load / Store" },
    ];
    let out = `<defs><marker id="cpuArr" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0 L7,3.5 L0,7 Z" class="diag-arrowhead"/></marker></defs>`;
    blocks.forEach((b) => {
      out += `<rect x="${b.x}" y="${b.y}" width="${b.w}" height="${b.h}" rx="7" class="${b.active ? "diag-box active" : "diag-box"}"/>`;
      out += `<text x="${b.x + b.w / 2}" y="${b.y + 24}" text-anchor="middle" class="diag-node-text">${esc(b.title)}</text>`;
      out += `<text x="${b.x + b.w / 2}" y="${b.y + 42}" text-anchor="middle" class="diag-label-muted">${esc(b.sub)}</text>`;
    });
    const links = [
      [96, 112, 116, 112],
      [228, 112, 248, 112],
      [228, 102, 248, 45],
      [364, 112, 388, 112],
      [484, 112, 508, 112],
      [364, 45, 438, 82],
    ];
    links.forEach(([x1, y1, x2, y2]) => {
      out += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="diag-edge" marker-end="url(#cpuArr)"/>`;
    });
    // Writeback path
    out += `<path d="M 569 142 L 569 196 L 308 196 L 308 146" fill="none" class="diag-edge" marker-end="url(#cpuArr)"/>`;
    out += `<text x="440" y="188" text-anchor="middle" class="diag-accent-label">Writeback (Rd ← Result)</text>`;
    svg.innerHTML = out;
    return { svg, alt: "CPU Datapath: PC -> Instruction Memory -> Control Unit & Register File -> ALU -> Data Memory -> Writeback." };
  }

  function renderProcessOrPipelineSvg(data, kind) {
    const items =
      data.items && data.items.length
        ? data.items.slice(0, 8)
        : kind === "pipeline"
          ? ["IF (Fetch)", "ID (Decode)", "EX (Execute)", "MEM (Memory)", "WB (Writeback)"]
          : ["Input", "Process", "Transform", "Verify", "Output"];
    const bw = 112;
    const gap = 22;
    const W = Math.max(560, items.length * (bw + gap) + 32);
    const H = 136;
    const svg = makeSvg(W, H, data.title || kind);
    let out = `<defs><marker id="stArr" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0 L7,3.5 L0,7 Z" class="diag-arrowhead"/></marker></defs>`;
    items.forEach((lbl, i) => {
      const x = 22 + i * (bw + gap);
      const y = 46;
      out += `<rect x="${x}" y="${y}" width="${bw}" height="48" rx="8" class="${i === 0 ? "diag-box active" : "diag-box"}"/>`;
      out += `<text x="${x + bw / 2}" y="${y + 28}" text-anchor="middle" class="diag-node-text">${esc(String(lbl).slice(0, 18))}</text>`;
      if (i < items.length - 1) {
        out += `<line x1="${x + bw}" y1="${y + 24}" x2="${x + bw + gap - 4}" y2="${y + 24}" class="diag-edge" marker-end="url(#stArr)"/>`;
      }
    });
    svg.innerHTML = out;
    return { svg, alt: items.join(" -> ") };
  }

  function renderSignalSvg(data, discrete) {
    const W = 620;
    const H = 200;
    const svg = makeSvg(W, H, data.title || "Signal Diagram");
    const ox = 50;
    const oy = 112;
    const gw = 530;
    let out = `<line x1="${ox}" y1="${oy}" x2="${ox + gw}" y2="${oy}" class="diag-divider"/>`;
    out += `<line x1="${ox}" y1="24" x2="${ox}" y2="178" class="diag-divider"/>`;
    if (discrete) {
      for (let n = 0; n <= 16; n++) {
        const x = ox + 16 + n * 31;
        const val = Math.cos(n * 0.45) * Math.exp(-n * 0.08) * 62;
        const y = oy - val;
        out += `<line x1="${x}" y1="${oy}" x2="${x}" y2="${y}" class="diag-edge"/>`;
        out += `<circle cx="${x}" cy="${y}" r="4.5" class="diag-dot"/>`;
      }
      out += `<text x="${ox + gw}" y="${oy - 6}" text-anchor="end" class="diag-label-muted">n</text>`;
    } else {
      let pts = [];
      for (let i = 0; i <= 140; i++) {
        const t = i / 140;
        const x = ox + t * gw;
        const y = oy - Math.sin(t * Math.PI * 4) * 60 * Math.exp(-t * 0.6);
        pts.push(`${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`);
      }
      out += `<path d="${pts.join(" ")}" fill="none" stroke="var(--accent)" stroke-width="2.4"/>`;
      out += `<text x="${ox + gw}" y="${oy - 6}" text-anchor="end" class="diag-label-muted">t</text>`;
    }
    svg.innerHTML = out;
    return { svg, alt: `${data.title || "Signal"} schematic plot` };
  }

  function renderDiagram(container, data) {
    if (!container) return;
    container.innerHTML = "";
    const kind = String(data?.kind || "process").toLowerCase();
    let built;
    if (kind === "bst" || kind === "avl_tree" || kind === "binary_tree" || kind === "heap") {
      built = renderTreeSvg(data, kind);
    } else if (kind === "linked_list" || kind === "doubly_linked_list") {
      built = renderLinkedListSvg(data, kind === "doubly_linked_list");
    } else if (kind === "stack") {
      built = renderStackSvg(data);
    } else if (kind === "queue" || kind === "array") {
      built = renderQueueOrArraySvg(data, kind === "queue");
    } else if (kind === "hash_table") {
      built = renderHashTableSvg(data);
    } else if (kind === "memory_hierarchy" || kind === "layers") {
      built = renderMemoryHierarchySvg(data);
    } else if (kind === "cache_mapping") {
      built = renderCacheMappingSvg(data);
    } else if (kind === "cpu_datapath") {
      built = renderCpuDatapathSvg(data);
    } else if (kind === "continuous_signal" || kind === "discrete_signal" || kind === "time_shift") {
      built = renderSignalSvg(data, kind === "discrete_signal");
    } else {
      built = renderProcessOrPipelineSvg(data, kind);
    }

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
          label = m[3] || id;
          shape = "rect";
        }
      }
      if (!nodes.has(id) && nodes.size < 40) {
        nodes.set(id, { id, label: String(label).slice(0, 64), shape });
      }
      return id;
    }

    const edgeRe = /^(.+?)\s*(?:--+>\s*(?:\|([^|]+)\|\s*)?|-\.->\s*(?:\|([^|]+)\|\s*)?|-->\s*)(.+)$/;
    for (let i = 1; i < lines.length; i++) {
      const ln = lines[i];
      const low = ln.toLowerCase();
      if (low.startsWith("click ") || low.startsWith("classdef ") || low.startsWith("style ") || low.includes("<script")) {
        continue;
      }
      const em = ln.match(edgeRe);
      if (em && edges.length < 80) {
        const fr = regNode(em[1]);
        const to = regNode(em[4]);
        edges.push({ from: fr, to, label: (em[2] || em[3] || "").slice(0, 40) });
      } else if (ln.includes("[") || ln.includes("{") || ln.includes("(")) {
        regNode(ln);
      }
    }
    if (!nodes.size) return null;
    return { title: "Flowchart", direction, nodes: Array.from(nodes.values()), edges };
  }

  function renderFlowchart(container, data) {
    if (!container) return;
    container.innerHTML = "";
    const nodes = Array.isArray(data?.nodes) ? data.nodes.slice(0, 40) : [];
    const edges = Array.isArray(data?.edges) ? data.edges.slice(0, 80) : [];
    if (!nodes.length) {
      container.innerHTML = `<div class="canvas-fallback">No flowchart nodes provided.</div>`;
      return;
    }

    const dir = String(data?.direction || "TD").toUpperCase() === "LR" ? "LR" : "TD";
    const idSet = new Set(nodes.map((n) => n.id));
    const adjAll = new Map(nodes.map((n) => [n.id, []]));
    edges.forEach((e) => {
      if (idSet.has(e.from) && idSet.has(e.to) && e.from !== e.to) {
        adjAll.get(e.from).push(e.to);
      }
    });

    // 3-color DFS to mark cycle back-edges so cyclic flowcharts keep crisp DAG rank columns
    const visState = new Map();
    const backEdges = new Set();
    function dfsCycle(u) {
      visState.set(u, 1);
      for (const v of adjAll.get(u) || []) {
        const st = visState.get(v) || 0;
        if (st === 1) backEdges.add(`${u}=>${v}`);
        else if (st === 0) dfsCycle(v);
      }
      visState.set(u, 2);
    }
    nodes.forEach((n) => {
      if ((visState.get(n.id) || 0) === 0) dfsCycle(n.id);
    });

    const adj = new Map(nodes.map((n) => [n.id, []]));
    const indeg = new Map(nodes.map((n) => [n.id, 0]));
    edges.forEach((e) => {
      if (idSet.has(e.from) && idSet.has(e.to) && e.from !== e.to && !backEdges.has(`${e.from}=>${e.to}`)) {
        adj.get(e.from).push(e.to);
        indeg.set(e.to, (indeg.get(e.to) || 0) + 1);
      }
    });

    // Kahn topological longest-path layering on acyclic skeleton
    const layer = new Map();
    const queue = [];
    nodes.forEach((n) => {
      if ((indeg.get(n.id) || 0) === 0) {
        layer.set(n.id, 0);
        queue.push(n.id);
      }
    });
    let qi = 0;
    while (qi < queue.length && qi < 300) {
      const u = queue[qi++];
      const lu = layer.get(u) || 0;
      (adj.get(u) || []).forEach((v) => {
        if ((layer.get(v) || 0) <= lu) layer.set(v, lu + 1);
        indeg.set(v, (indeg.get(v) || 1) - 1);
        if (indeg.get(v) <= 0 && !queue.includes(v)) queue.push(v);
      });
    }
    nodes.forEach((n, idx) => {
      if (!layer.has(n.id)) layer.set(n.id, idx === 0 ? 0 : 1);
    });

    const buckets = new Map();
    nodes.forEach((n) => {
      const l = layer.get(n.id) || 0;
      if (!buckets.has(l)) buckets.set(l, []);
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
      const rowNodes = buckets.get(r) || [];
      rowNodes.forEach((n, i) => {
        if (dir === "LR") {
          const totalH = rowNodes.length * nodeH + (rowNodes.length - 1) * gapY;
          const startY = (H - extraRail - totalH) / 2;
          pos.set(n.id, {
            rank: r,
            cx: pad + r * (nodeW + gapX) + nodeW / 2,
            cy: startY + i * (nodeH + gapY) + nodeH / 2,
          });
        } else {
          const totalW = rowNodes.length * nodeW + (rowNodes.length - 1) * gapX;
          const startX = (W - extraRail - totalW) / 2;
          pos.set(n.id, {
            rank: r,
            cx: startX + i * (nodeW + gapX) + nodeW / 2,
            cy: pad + r * (nodeH + gapY) + nodeH / 2,
          });
        }
      });
    }

    const svg = makeSvg(Math.max(480, W), Math.max(220, H), data.title || "Flowchart");
    let edgesSvg = `<defs><marker id="fcArr" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 Z" class="diag-arrowhead"/></marker></defs>`;
    let labelsSvg = "";

    edges.forEach((e) => {
      const a = pos.get(e.from);
      const b = pos.get(e.to);
      if (!a || !b) return;
      let pathD = "";
      let mx = (a.cx + b.cx) / 2;
      let my = (a.cy + b.cy) / 2;
      if (dir === "TD") {
        const sy = a.cy + nodeH / 2;
        const ey = b.cy - nodeH / 2 - 4;
        if (b.cy <= a.cy) {
          const offX = Math.max(a.cx, b.cx) + nodeW * 0.72 + 24;
          pathD = `M ${a.cx + nodeW / 2} ${a.cy} C ${offX} ${a.cy}, ${offX} ${b.cy}, ${b.cx + nodeW / 2 + 4} ${b.cy}`;
          mx = offX - 18;
          my = (a.cy + b.cy) / 2;
        } else if (b.rank - a.rank > 1 && Math.abs(b.cx - a.cx) < nodeW * 0.45) {
          const offX = Math.min(a.cx, b.cx) - nodeW * 0.72 - 18;
          pathD = `M ${a.cx - nodeW / 2} ${a.cy} C ${offX} ${a.cy}, ${offX} ${b.cy}, ${b.cx - nodeW / 2 - 4} ${b.cy}`;
          mx = offX + 12;
          my = (a.cy + b.cy) / 2;
        } else {
          const cY = (sy + ey) / 2;
          pathD = `M ${a.cx} ${sy} C ${a.cx} ${cY}, ${b.cx} ${cY}, ${b.cx} ${ey}`;
        }
      } else {
        const sx = a.cx + nodeW / 2;
        const ex = b.cx - nodeW / 2 - 4;
        if (b.cx <= a.cx) {
          const offY = Math.max(a.cy, b.cy) + nodeH * 0.95 + 16;
          pathD = `M ${a.cx} ${a.cy + nodeH / 2} C ${a.cx} ${offY}, ${b.cx} ${offY}, ${b.cx} ${b.cy + nodeH / 2 + 4}`;
          my = offY - 12;
        } else {
          const cX = (sx + ex) / 2;
          pathD = `M ${sx} ${a.cy} C ${cX} ${a.cy}, ${cX} ${b.cy}, ${ex} ${b.cy}`;
        }
      }
      edgesSvg += `<path d="${pathD}" fill="none" class="diag-edge" marker-end="url(#fcArr)"/>`;
      if (e.label) {
        const lw = Math.min(86, e.label.length * 7 + 16);
        labelsSvg += `<rect x="${mx - lw / 2}" y="${my - 10}" width="${lw}" height="18" rx="4" class="diag-edge-pill"/>`;
        labelsSvg += `<text x="${mx}" y="${my + 3}" text-anchor="middle" class="diag-accent-label">${esc(e.label)}</text>`;
      }
    });

    let nodesSvg = "";
    nodes.forEach((n) => {
      const p = pos.get(n.id);
      if (!p) return;
      const x = p.cx - nodeW / 2;
      const y = p.cy - nodeH / 2;
      const rawLbl = String(n.label || "");
      const dispLbl = rawLbl.length > 29 ? rawLbl.slice(0, 28) + "…" : rawLbl;
      if (n.shape === "diamond") {
        const hw = nodeW * 0.58;
        const hh = nodeH * 0.68;
        nodesSvg += `<polygon points="${p.cx},${p.cy - hh} ${p.cx + hw},${p.cy} ${p.cx},${p.cy + hh} ${p.cx - hw},${p.cy}" class="diag-box active"/>`;
      } else if (n.shape === "pill") {
        nodesSvg += `<rect x="${x}" y="${y}" width="${nodeW}" height="${nodeH}" rx="22" class="diag-box active"/>`;
      } else {
        nodesSvg += `<rect x="${x}" y="${y}" width="${nodeW}" height="${nodeH}" rx="${n.shape === "rounded" ? 12 : 6}" class="diag-box"/>`;
      }
      nodesSvg += `<text x="${p.cx}" y="${p.cy + 4}" text-anchor="middle" class="diag-node-text">${esc(dispLbl)}</text>`;
    });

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

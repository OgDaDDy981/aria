/* ARIA Canvas — Safe GFM Markdown, Offline KaTeX Math & Lazy Prism Code Renderer (v6.0) */
"use strict";

(() => {
  const SAFE_HREF_RE = /^(?:https?:\/\/|mailto:|\/(?!\/)|#)/i;
  const loadedLangs = new Map();
  let markedConfigured = false;

  const PRISM_DEPS = {
    c: ["clike", "c"],
    cpp: ["clike", "c", "cpp"],
    "c++": ["clike", "c", "cpp"],
    java: ["clike", "java"],
    javascript: ["clike", "javascript"],
    js: ["clike", "javascript"],
    typescript: ["clike", "javascript", "typescript"],
    ts: ["clike", "javascript", "typescript"],
    python: ["python"],
    py: ["python"],
    json: ["json"],
    bash: ["bash"],
    sh: ["bash"],
    shell: ["bash"],
    sql: ["sql"],
  };

  async function copyText(text) {
    const val = String(text ?? "");
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function" && window.isSecureContext !== false) {
        await navigator.clipboard.writeText(val);
        return true;
      }
    } catch (_) {}
    try {
      const ta = document.createElement("textarea");
      ta.value = val;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function sanitizeHref(raw) {
    const s = String(raw ?? "").trim();
    if (!s || /[\x00-\x1f]/.test(s) || s.startsWith("//")) return "";
    if (/^\s*(?:javascript|vbscript|data):/i.test(s)) return "";
    return SAFE_HREF_RE.test(s) ? s : "";
  }

  function loadScriptOnce(src) {
    if (loadedLangs.has(src)) return loadedLangs.get(src);
    const p = new Promise((resolve) => {
      const sc = document.createElement("script");
      sc.src = src;
      sc.async = true;
      sc.onload = () => resolve(true);
      sc.onerror = () => {
        loadedLangs.delete(src);
        resolve(false);
      };
      document.head.appendChild(sc);
    });
    loadedLangs.set(src, p);
    return p;
  }

  async function highlightCodeElement(codeEl, rawLang) {
    if (!codeEl || !window.Prism) return;
    const langKey = String(rawLang || "text").toLowerCase().trim();
    const chain = PRISM_DEPS[langKey];
    if (!chain) return;
    for (const dep of chain) {
      await loadScriptOnce(`/vendor/prism/prism-${dep}.min.js`);
    }
    const prismLang = langKey === "c++" ? "cpp" : langKey === "py" ? "python" : langKey === "js" ? "javascript" : langKey === "ts" ? "typescript" : langKey === "sh" || langKey === "shell" ? "bash" : langKey;
    const grammar = window.Prism.languages[prismLang];
    if (grammar && window.Prism.highlight) {
      try {
        codeEl.innerHTML = window.Prism.highlight(codeEl.textContent || "", grammar, prismLang);
      } catch (_) {}
    }
  }

  // Protect code spans & math delimiters before marked parses Markdown
  const streamBlockCache = new WeakMap();

  function deferIncompleteStreamingMath(src) {
    let out = src;
    const ddMatches = [...out.matchAll(/(?<!\\)\$\$/g)];
    if (ddMatches.length % 2 === 1) {
      const idx = ddMatches[ddMatches.length - 1].index ?? -1;
      if (idx >= 0) out = out.slice(0, idx) + "\n\n_Rendering equation…_\n";
    }
    const openB = out.lastIndexOf("\\[");
    const closeB = out.lastIndexOf("\\]");
    if (openB > closeB) {
      out = out.slice(0, openB) + "\n\n_Rendering equation…_\n";
    }
    const openP = out.lastIndexOf("\\(");
    const closeP = out.lastIndexOf("\\)");
    if (openP > closeP) {
      out = out.slice(0, openP);
    }
    // Defer unclosed trailing inline $...$ inside the active paragraph while streaming
    const paraStart = Math.max(0, out.lastIndexOf("\n\n"));
    const tail = out.slice(paraStart).replace(/\$\$/g, "  ");
    const singleDollars = [...tail.matchAll(/(?<![\\$])\$(?!\$)/g)];
    if (singleDollars.length % 2 === 1) {
      const relIdx = singleDollars[singleDollars.length - 1].index ?? -1;
      const tailAfter = relIdx >= 0 ? tail.slice(relIdx + 1) : "";
      if (relIdx >= 0 && !/^\d[\d,.]*(?:\s|$)/.test(tailAfter)) {
        out = out.slice(0, paraStart + relIdx);
      }
    }
    // Defer unclosed trailing markdown link [label](url... cleanly while streaming
    out = out.replace(/\[([^\]]{1,80})\]\([^)\n]*$/, "$1");
    return out;
  }

  function findSafeBlockSplitIndex(raw) {
    const minFrozen = 600;
    const keepTail = 360;
    if (!raw || raw.length < minFrozen + keepTail) return 0;
    const limit = raw.length - keepTail;
    let fenceCount = 0;
    let ddCount = 0;
    let lastSafe = 0;
    const lines = raw.split("\n");
    let offset = 0;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      offset += line.length + 1;
      if (offset >= limit) break;
      const fences = line.match(/```/g);
      if (fences) fenceCount += fences.length;
      const dds = line.match(/(?<!\\)\$\$/g);
      if (dds) ddCount += dds.length;
      if (line.trim() === "" && fenceCount % 2 === 0 && ddCount % 2 === 0 && offset >= minFrozen) {
        lastSafe = offset;
      }
    }
    return lastSafe;
  }

  function looksLikeInlineMath(rawInner) {
    const t = String(rawInner || "").trim();
    if (!t) return false;
    if (/^\d[\d,.\s]*(?:and|or|to|for|per|usd|inr|eur|[-–]|$)/i.test(t) && !/[\\^_{}=<>]/.test(t)) {
      return false;
    }
    const hasSpacesAtEdge = rawInner !== t;
    if (hasSpacesAtEdge) {
      return /[\\^_{}=<>+\-*/]|^[a-zA-Z]$/.test(t);
    }
    if (/^\d+(?:[.,]\d+)?%?$/.test(t)) return false;
    return true;
  }

  function preprocessContent(rawSrc, isStreaming = false) {
    let src = String(rawSrc || "").replace(/\r\n?/g, "\n");
    if (src.length > 60000) src = src.slice(0, 60000) + "\n\n[Truncated for display]";

    // Mask streaming/unclosed aria-canvas specification fences so raw JSON never flickers in prose
    src = src.replace(/```aria-canvas[ \t]*\n[\s\S]*?(?:```|$)/gi, isStreaming ? "\n\n*Composing visual component…*\n\n" : "\n");

    // If streaming paused inside an open code fence, close it temporarily so layout never flickers
    const fenceMatches = src.match(/```/g);
    const hasOpenFence = Boolean(fenceMatches && fenceMatches.length % 2 === 1);
    if (isStreaming && hasOpenFence) {
      src += "\n```";
    }

    const codeHolders = [];
    const mathItems = [];

    // 1. Protect fenced & inline code so LaTeX regex never touches code strings
    src = src.replace(/```[\s\S]*?```|`[^`\n]+`/g, (m) => {
      const tok = `@@ARIACODE${codeHolders.length}@@`;
      codeHolders.push(m);
      return tok;
    });

    if (isStreaming && !hasOpenFence) {
      src = deferIncompleteStreamingMath(src);
    }

    // 2. Protect display math ($$...$$, \[...\], equation/aligned/cases/matrix envs) then inline math (\(...\) and $...$)
    const pushMath = (expr, displayMode) => {
      const id = mathItems.length;
      mathItems.push({ expr: expr.trim(), displayMode });
      return displayMode ? `\n\n@@ARIAMATH${id}@@\n\n` : `@@ARIAMATH${id}@@`;
    };

    src = src.replace(/\$\$([\s\S]{1,1800}?)\$\$/g, (_, e) => pushMath(e, true));
    src = src.replace(/\\\[([\s\S]{1,1800}?)\\\]/g, (_, e) => pushMath(e, true));
    src = src.replace(
      /\\begin\{(aligned|align\*?|equation\*?|cases|pmatrix|bmatrix)\}([\s\S]{1,1500}?)\\end\{\1\}/g,
      (m) => pushMath(m, true)
    );
    src = src.replace(/\\\(([^\n\\]*(?:\\.[^\n\\]*)*?)\\\)/g, (_, e) => pushMath(e, false));
    src = src.replace(/(^|[^\\$])\$([^\n$]{1,420}?)\$(?!\d)/g, (full, pre, expr) => {
      if (!looksLikeInlineMath(expr)) return full;
      return `${pre}${pushMath(expr, false)}`;
    });

    // 3. Restore code holders so marked parses code fences cleanly
    src = src.replace(/@@ARIACODE(\d+)@@/g, (_, idx) => codeHolders[Number(idx)] || "");
    return { text: src, mathItems };
  }

  function renderMathToken(item) {
    if (window.katex && window.katex.renderToString) {
      try {
        const rendered = window.katex.renderToString(item.expr, {
          displayMode: Boolean(item.displayMode),
          throwOnError: false,
          strict: "ignore",
          trust: false,
          maxSize: 10,
          maxExpand: 200,
        });
        return item.displayMode ? `<div class="math-block">${rendered}</div>` : `<span class="math-inline">${rendered}</span>`;
      } catch (_) {}
    }
    const cls = item.displayMode ? "math-fallback display" : "math-fallback";
    return `<code class="${cls}">${escapeHtml(item.expr)}</code>`;
  }

  function ensureMarkedConfigured() {
    if (markedConfigured || !window.marked) return;
    const renderer = new window.marked.Renderer();

    // Strict Security: escape ANY raw inline or block HTML
    renderer.html = (tok) => escapeHtml(typeof tok === "string" ? tok : tok?.raw || tok?.text || "");

    renderer.link = (tok) => {
      const href = sanitizeHref(tok.href);
      const text = tok.tokens ? window.marked.Parser.parseInline(tok.tokens) : escapeHtml(tok.text || "");
      if (!href) return `<span class="unsafe-link-blocked" title="Unsafe link blocked">${text}</span>`;
      const ext = /^https?:/i.test(href) ? ' target="_blank" rel="noopener noreferrer"' : "";
      const titleAttr = tok.title ? ` title="${escapeHtml(tok.title)}"` : "";
      return `<a href="${escapeHtml(href)}"${titleAttr}${ext}>${text}</a>`;
    };

    renderer.image = (tok) => {
      const href = sanitizeHref(tok.href);
      if (!href || !href.startsWith("/") || href.startsWith("//")) {
        return `<span class="img-alt-fallback">[Image: ${escapeHtml(tok.text || "external image blocked")}]</span>`;
      }
      return `<img src="${escapeHtml(href)}" alt="${escapeHtml(tok.text || "")}" style="max-width:100%" />`;
    };

    renderer.table = (tok) => {
      const headCells = (tok.header || [])
        .map((c) => `<th>${window.marked.Parser.parseInline(c.tokens || [])}</th>`)
        .join("");
      const bodyRows = (tok.rows || [])
        .map(
          (row) =>
            `<tr>${row.map((c) => `<td>${window.marked.Parser.parseInline(c.tokens || [])}</td>`).join("")}</tr>`
        )
        .join("");
      return `<div class="table-scroll-wrap"><table class="msg-table"><thead><tr>${headCells}</tr></thead><tbody>${bodyRows}</tbody></table></div>`;
    };

    renderer.code = (tok) => {
      const rawLang = String(tok.lang || "text").trim();
      const lang = rawLang.replace(/[^a-zA-Z0-9_+#-]/g, "").slice(0, 24) || "text";
      const codeText = String(tok.text || "");
      const low = lang.toLowerCase();

      if (low === "aria-canvas") {
        return `<div class="canvas-notice-card" style="font-size:12px;opacity:.78"><em>ARIA Canvas visual block</em></div>`;
      }

      if (low === "mermaid" || low === "flowchart") {
        const lines = codeText.replace(/\r\n?/g, "\n").split("\n");
        let hdr = "";
        let inFm = false;
        for (let i = 0; i < lines.length; i++) {
          const st = lines[i].trim();
          if (!st) continue;
          if (i === 0 && st === "---") { inFm = true; continue; }
          if (inFm) { if (st === "---") inFm = false; continue; }
          if (st.startsWith("%%")) continue;
          hdr = st;
          break;
        }
        if (/^(?:flowchart|graph|pie)\b/i.test(hdr) && !/\bxychart(?:-beta)?\b/i.test(codeText)) {
          const b64 = btoa(unescape(encodeURIComponent(codeText)));
          return `<div class="aria-flowchart-embed" data-mermaid-b64="${b64}"></div>`;
        }
        if (/^(?:xychart(?:-beta)?|quadrantChart|sankey(?:-beta)?|barChart|lineChart|pieChart)\b/i.test(hdr) || /\bxychart(?:-beta)?\b/i.test(codeText)) {
          const tokHdr = escapeHtml((hdr.split(/\s+/)[0] || "xychart").slice(0, 28));
          return `<div class="canvas-error" style="margin:8px 0">Unsupported chart pseudo-syntax (<code>${tokHdr}</code>) was not converted into a diagram.</div>`;
        }
        // Unsupported non-flowchart Mermaid formats (sequenceDiagram, erDiagram, gantt, etc.): keep safely as code block instead of parsing as flowchart nodes
      }

      if (/^(?:vega|vega-lite|chartjs|echarts|plotly|barchart|linechart|piechart|ascii-chart)$/i.test(low)
          || (!/^(?:python|py|c|cpp|c\+\+|javascript|js|ts|tsx|jsx|rust|go|java|sql|bash|sh|html|css|json)$/i.test(low)
              && /^\s*(?:xychart(?:-beta)?|barChart|lineChart|pieChart)\b/i.test(codeText))) {
        return `<div class="canvas-error" style="margin:8px 0">Unsupported chart pseudo-syntax (<code>${escapeHtml(lang)}</code>) was not rendered as a chart.</div>`;
      }

      const canRun = ["python", "py", "c", "cpp", "c++", "powershell", "ps1"].includes(low);
      const runnableBtn = canRun
        ? `<button type="button" class="tiny-btn run-code-btn" data-lang="${escapeHtml(low)}" title="Run inside sandboxed code_runner">Run</button>`
        : "";
      const lineCount = Math.max(1, codeText.split(/\r?\n/).length);
      return (
        `<div class="code-block-wrap" data-lang="${escapeHtml(low)}">` +
        `<div class="code-block-head">` +
        `<span class="code-lang-pill">${escapeHtml(lang.toUpperCase())} <small>${lineCount}L</small></span>` +
        `<div class="code-actions">` +
        `<button type="button" class="tiny-btn copy-code-btn">Copy</button>` +
        `<button type="button" class="tiny-btn studio-code-btn" data-lang="${escapeHtml(low)}">Studio</button>` +
        `<button type="button" class="tiny-btn save-code-btn" data-lang="${escapeHtml(low)}">Save</button>` +
        runnableBtn +
        `</div></div>` +
        `<pre><code class="language-${escapeHtml(low)}">${escapeHtml(codeText)}</code></pre>` +
        `</div>`
      );
    };

    window.marked.use({
      gfm: true,
      breaks: true,
      renderer,
    });
    markedConfigured = true;
  }

  function compileMarkdownToHtml(rawText, isStreaming) {
    const { text, mathItems } = preprocessContent(rawText, isStreaming);
    let html = "";
    if (window.marked) {
      ensureMarkedConfigured();
      try {
        html = window.marked.parse(text);
      } catch (_) {
        html = `<p>${escapeHtml(rawText)}</p>`;
      }
    } else {
      html = `<pre style="white-space:pre-wrap">${escapeHtml(rawText)}</pre>`;
    }
    return html.replace(/@@ARIAMATH(\d+)@@/g, (_, idx) => {
      const item = mathItems[Number(idx)];
      return item ? renderMathToken(item) : "";
    });
  }

  function renderRichMarkdownInto(container, rawText, options = {}) {
    if (!container) return;
    const isStreaming = Boolean(options.streaming);
    const src = String(rawText || "").replace(/\r\n?/g, "\n");
    let html = "";

    if (isStreaming && src.length > 960) {
      const cached = streamBlockCache.get(container) || { frozenSrc: "", frozenHtml: "" };
      if (cached.frozenSrc && src.startsWith(cached.frozenSrc)) {
        const tail = src.slice(cached.frozenSrc.length);
        html = cached.frozenHtml + compileMarkdownToHtml(tail, true);
      } else {
        const splitIdx = findSafeBlockSplitIndex(src);
        if (splitIdx > 0) {
          const head = src.slice(0, splitIdx);
          const frozenHtml = compileMarkdownToHtml(head, false);
          streamBlockCache.set(container, { frozenSrc: head, frozenHtml });
          html = frozenHtml + compileMarkdownToHtml(src.slice(splitIdx), true);
        } else {
          html = compileMarkdownToHtml(src, true);
        }
      }
    } else {
      if (!isStreaming) streamBlockCache.delete(container);
      html = compileMarkdownToHtml(src, isStreaming);
    }

    container.innerHTML = html || "<p></p>";

    // Hydrate supported Mermaid flowchart / pie fenced blocks via trusted SVG renderer
    container.querySelectorAll(".aria-flowchart-embed").forEach((slot) => {
      try {
        const src = decodeURIComponent(escape(atob(slot.dataset.mermaidB64 || "")));
        if (window.AriaCanvas?.renderMermaidFlowchart) {
          const ok = window.AriaCanvas.renderMermaidFlowchart(slot, src);
          if (ok === false || (!slot.children.length && !slot.textContent.trim())) {
            slot.innerHTML = `<div class="canvas-error">Mermaid diagram could not be rendered cleanly.</div>`;
          }
        } else {
          slot.innerHTML = `<pre><code>${escapeHtml(src)}</code></pre>`;
        }
      } catch (_) {
        slot.innerHTML = `<div class="canvas-error">Diagram could not be rendered cleanly.</div>`;
      }
    });

    // Attach code block actions
    container.querySelectorAll(".code-block-wrap").forEach((wrap) => {
      const codeEl = wrap.querySelector("code");
      const rawCode = codeEl?.textContent || "";
      const lang = wrap.dataset.lang || "text";

      wrap.querySelector(".copy-code-btn")?.addEventListener("click", async (ev) => {
        const b = ev.currentTarget;
        const ok = await copyText(rawCode);
        b.textContent = ok ? "Copied" : "Copy failed";
        if (!ok) window.ariaToast?.("Clipboard unavailable — select text and copy manually.", "warn");
        setTimeout(() => (b.textContent = "Copy"), 1400);
      });

      wrap.querySelector(".studio-code-btn")?.addEventListener("click", () => {
        if (typeof window.openCodeInStudio === "function") {
          window.openCodeInStudio(rawCode, lang, `${lang.toUpperCase()} Snippet`);
        }
      });

      wrap.querySelector(".save-code-btn")?.addEventListener("click", () => {
        if (options.onSaveCode) options.onSaveCode(rawCode, lang);
      });

      wrap.querySelector(".run-code-btn")?.addEventListener("click", () => {
        if (options.onRunCode) options.onRunCode(rawCode, lang, wrap);
      });

      // Defer syntax highlighting until stream finishes so tokens render instantaneously without flicker
      if (!isStreaming && codeEl) {
        highlightCodeElement(codeEl, lang);
      }
    });
  }

  window.AriaMarkdown = {
    escapeHtml,
    sanitizeHref,
    copyText,
    renderInto: renderRichMarkdownInto,
    highlightCodeElement,
  };
})();

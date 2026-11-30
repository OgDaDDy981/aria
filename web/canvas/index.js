/* ARIA Canvas — Allowlisted Visual Component Registry & Error Boundary Dispatcher (v6.0) */
"use strict";

(() => {
  const esc = (s) =>
    window.AriaMarkdown?.escapeHtml
      ? window.AriaMarkdown.escapeHtml(s)
      : String(s ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;");

  const CHART_TYPES = new Set(["math_graph", "line_chart", "bar_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"]);
  const headHtml = (t, b = "") => `<div class="canvas-card-head"><strong>${esc(t)}</strong>${b ? `<span class="canvas-badge">${esc(b)}</span>` : ""}</div>`;

  function renderTaskResultCard(card, comp) {
    const d = comp?.data || {}, stMap = { completed: ["Verified Completed", "ok"], partially_completed: ["Partially Completed", "warn"], failed: ["Could Not Complete", "fail"] }, status = String(d.overall_status || "completed").toLowerCase(), outcomes = Array.isArray(d.outcomes) ? d.outcomes : [], [lblText, bCls] = stMap[status] || [status, "fail"];
    const listHtml = outcomes.length ? `<div class="task-outcomes-list">${outcomes.map((o) => {
      const st = String(o.status || "").toLowerCase(), ok = st === "verified" || st === "completed_verified" || st === "completed";
      return `<div class="outcome-row ${esc(ok ? "completed_verified" : st)}"><span class="o-ic">${ok ? "✓" : st === "failed" ? "✗" : "○"}</span><span class="o-txt">${esc(o.name || o.description || o.detail || o.key || "")}</span>${o.evidence || o.detail ? `<small class="o-ev">${esc(o.evidence || o.detail)}</small>` : ""}</div>`;
    }).join("")}</div>` : "";
    card.innerHTML = `<div class="canvas-card-head"><strong>${esc(comp.title || "Task Outcome Verification")}</strong><span class="outcome-pill ${bCls}">${esc(lblText)}</span></div>${listHtml}`;
  }
  function renderDataTableCard(card, comp) {
    const d = comp?.data || {}, cols = Array.isArray(d.columns) ? d.columns : [], rows = Array.isArray(d.rows) ? d.rows : [];
    card.innerHTML = `${headHtml(comp.title || "Data Table")}<div class="table-scroll-wrap"><table class="msg-table"><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${(Array.isArray(r) ? r : []).map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  function renderComparisonCard(card, comp) {
    const d = comp?.data || {}, items = Array.isArray(d.items) ? d.items : [], lFn = (a, c, s) => Array.isArray(a) && a.length ? `<div class="cmp-list ${c}">${a.map((x) => `<div>${s} ${esc(x)}</div>`).join("")}</div>` : "";
    card.innerHTML = `${headHtml(comp.title || d.title || "Comparison", "Side-by-Side")}${d.summary ? `<p class="canvas-sub cmp-summary">${esc(d.summary)}</p>` : ""}<div class="cmp-grid"></div>`;
    const grid = card.querySelector(".cmp-grid");
    items.forEach((it) => {
      const col = document.createElement("div"); col.className = "cmp-card";
      const attrs = it.attributes && typeof it.attributes === "object" ? `<div class="cmp-attrs">${Object.entries(it.attributes).map(([k, v]) => `<div class="cmp-attr"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`).join("")}</div>` : "";
      col.innerHTML = `<div class="cmp-card-top"><h4>${esc(it.title || "")}</h4>${it.badge ? `<span class="cmp-pill">${esc(it.badge)}</span>` : ""}</div>${it.summary ? `<p class="cmp-card-sub">${esc(it.summary)}</p>` : ""}${attrs}${lFn(it.pros, "ok", "+")}${lFn(it.cons, "warn", "−")}<div class="cmp-diagram-slot"></div>`;
      const slot = col.querySelector(".cmp-diagram-slot");
      if (it.diagram && window.AriaCanvasDiagrams) window.AriaCanvasDiagrams.renderDiagram(slot, it.diagram); else slot.remove();
      grid.appendChild(col);
    });
  }

  function renderMetricSummaryCard(card, comp) {
    const d = comp?.data || {}, ms = Array.isArray(d.metrics) ? d.metrics : [];
    card.innerHTML = `${headHtml(comp.title || d.title || "Key Metrics", "Summary")}<div class="metric-grid">${ms.map((m) => {
      const b = String(m.basis || "calculated").toLowerCase(), bCls = b === "measured" ? "ok" : b === "illustrative" ? "warn" : "calc", pct = m.percent != null ? Math.max(0, Math.min(100, Number(m.percent) || 0)) : null;
      return `<div class="metric-card"><div class="metric-top"><span class="metric-lbl">${esc(m.label || "")}</span><span class="metric-basis ${bCls}">${esc(b)}</span></div><div class="metric-val">${esc(m.value ?? "")}${m.unit ? ` <small>${esc(m.unit)}</small>` : ""}</div>${m.delta ? `<div class="metric-delta">${esc(m.delta)}</div>` : ""}${pct !== null ? `<div class="metric-bar-track"><div class="metric-bar-fill" style="width:${pct}%"></div></div>` : ""}${m.note ? `<div class="metric-note">${esc(m.note)}</div>` : ""}</div>`;
    }).join("")}</div>`;
  }

  function renderTimelineCard(card, comp) {
    const d = comp?.data || {}, steps = Array.isArray(d.steps) ? d.steps : [];
    card.innerHTML = `${headHtml(comp.title || d.title || "Timeline", `${steps.length} Steps`)}<div class="tl-list">${steps.map((s, idx) => `<div class="tl-step"><div class="tl-num">${idx + 1}</div><div class="tl-body"><div class="tl-title">${esc(s.title || "")}${s.meta ? ` <span class="tl-meta">${esc(s.meta)}</span>` : ""}</div>${s.detail ? `<div class="tl-detail">${esc(s.detail)}</div>` : ""}</div></div>`).join("")}</div>`;
  }

  function renderQuizWidget(card, comp, ctx = {}) {
    const d = comp?.data || {}, qs = Array.isArray(d.questions) ? d.questions : [], st = { answers: { ...(ctx.widgetState?.answers || {}) }, submitted: Boolean(ctx.widgetState?.submitted) };
    const save = () => ctx.onSaveWidgetState?.({ answers: st.answers, submitted: st.submitted });
    const draw = () => {
      let score = 0;
      const body = qs.map((q, qi) => {
        const ua = st.answers[qi], ok = q.type === "short" ? String(ua || "").trim().toLowerCase() === String(q.correct_answer || "").trim().toLowerCase() : Number(ua) === Number(q.correct_index);
        if (st.submitted && ok) score += 1;
        const inp = q.type === "short" ? `<input type="text" class="quiz-short-in" data-qi="${qi}" value="${esc(ua || "")}" placeholder="Short answer..." ${st.submitted ? "disabled" : ""}/>`
          : `<div class="quiz-opts">${(Array.isArray(q.options) ? q.options : []).map((op, oi) => { const sel = Number(ua) === oi; return `<button type="button" class="quiz-opt ${sel ? "selected" : ""}${st.submitted ? (oi === Number(q.correct_index) ? " is-correct" : sel ? " is-wrong" : "") : ""}" data-qi="${qi}" data-oi="${oi}" ${st.submitted ? "disabled" : ""}>${esc(op)}</button>`; }).join("")}</div>`;
        return `<div class="quiz-q"><div class="quiz-q-title"><strong>Q${qi + 1}.</strong> ${esc(q.question || "")}</div>${inp}${st.submitted ? `<div class="quiz-fb ${ok ? "ok" : "bad"}"><strong>${ok ? "Correct" : "Review"}:</strong> ${esc(q.explanation || q.correct_answer || "")}</div>` : ""}</div>`;
      }).join("");
      card.innerHTML = `${headHtml(comp.title || d.title || "Interactive Quiz", st.submitted ? `Score: ${score}/${qs.length} (${qs.length ? Math.round((score / qs.length) * 100) : 0}%)` : "Deterministic Local Grading")}<div class="quiz-card">${body}<div class="quiz-actions">${st.submitted ? '<button type="button" class="tiny-btn primary quiz-reset">Retake Quiz</button>' : '<button type="button" class="tiny-btn primary quiz-submit">Check Answers</button>'}</div></div>`;
      card.querySelectorAll(".quiz-opt").forEach((b) => { b.onclick = () => { st.answers[Number(b.dataset.qi)] = Number(b.dataset.oi); save(); draw(); }; });
      card.querySelectorAll(".quiz-short-in").forEach((i) => { i.oninput = () => { st.answers[Number(i.dataset.qi)] = i.value; save(); }; });
      const sb = card.querySelector(".quiz-submit"), rb = card.querySelector(".quiz-reset");
      if (sb) sb.onclick = () => { st.submitted = true; save(); draw(); }; if (rb) rb.onclick = () => { st.answers = {}; st.submitted = false; save(); draw(); };
    };
    draw();
  }

  function renderFlashcardsWidget(card, comp, ctx = {}) {
    const d = comp?.data || {}, cards = Array.isArray(d.cards) ? d.cards : [], st = { idx: Math.max(0, Math.min(cards.length - 1, Number(ctx.widgetState?.idx ?? 0))), flipped: Boolean(ctx.widgetState?.flipped), showHint: false, known: new Set(Array.isArray(ctx.widgetState?.known) ? ctx.widgetState.known : []) };
    const save = () => ctx.onSaveWidgetState?.({ idx: st.idx, flipped: st.flipped, known: Array.from(st.known) });
    const draw = () => {
      if (!cards.length) { card.innerHTML = '<div class="canvas-fallback">No flashcards provided.</div>'; return; }
      const item = cards[st.idx] || cards[0], cid = String(item.id || `fc${st.idx + 1}`), isKnown = st.known.has(cid);
      card.innerHTML = `${headHtml(comp.title || d.title || "Flashcards", `${st.idx + 1} / ${cards.length} • ${st.known.size} Known`)}<div class="flashcard-stage"><div class="flashcard-face ${st.flipped ? "is-back" : "is-front"}" tabindex="0" role="button" aria-label="Flip flashcard"><div class="fc-side-lbl">${st.flipped ? "ANSWER" : "PROMPT"}${item.tag ? ` • ${esc(item.tag)}` : ""}</div><div class="fc-text">${esc(st.flipped ? item.back : item.front)}</div>${!st.flipped && item.hint && st.showHint ? `<div class="fc-hint">Hint: ${esc(item.hint)}</div>` : ""}<div class="fc-tap-tip">Click card to flip</div></div><div class="fc-controls"><button type="button" class="tiny-btn fc-prev"${st.idx <= 0 ? " disabled" : ""}>← Prev</button><button type="button" class="tiny-btn primary fc-flip">${st.flipped ? "Show Prompt" : "Flip Card"}</button>${item.hint ? `<button type="button" class="tiny-btn fc-hint-btn">${st.showHint ? "Hide Hint" : "Hint"}</button>` : ""}<button type="button" class="tiny-btn fc-known ${isKnown ? "active" : ""}">${isKnown ? "✓ Known" : "Mark Known"}</button><button type="button" class="tiny-btn fc-next"${st.idx >= cards.length - 1 ? " disabled" : ""}>Next →</button></div></div>`;
      const flip = () => { st.flipped = !st.flipped; st.showHint = false; save(); draw(); };
      card.querySelector(".flashcard-face").onclick = flip;
      card.querySelector(".fc-flip").onclick = flip;
      card.querySelector(".fc-prev").onclick = () => { if (st.idx > 0) { st.idx -= 1; st.flipped = false; st.showHint = false; save(); draw(); } };
      card.querySelector(".fc-next").onclick = () => { if (st.idx < cards.length - 1) { st.idx += 1; st.flipped = false; st.showHint = false; save(); draw(); } };
      const hb = card.querySelector(".fc-hint-btn"); if (hb) hb.onclick = () => { st.showHint = !st.showHint; draw(); };
      card.querySelector(".fc-known").onclick = () => { if (st.known.has(cid)) st.known.delete(cid); else st.known.add(cid); save(); draw(); };
    };
    draw();
  }

  function renderImageGalleryCard(card, comp) {
    const d = comp?.data || {}, imgs = (Array.isArray(d.images) ? d.images : []).filter((im) => im && typeof im.path === "string" && !/^(?:https?:|data:|javascript:)/i.test(im.path.trim()));
    card.innerHTML = `${headHtml(comp.title || d.title || "Local Images", "Offline Local Preview")}<div class="img-gallery-grid">${imgs.map((im) => {
      const src = `/api/local_image?path=${encodeURIComponent(im.path)}`;
      return `<figure class="img-tile"><button type="button" class="img-zoom-btn" data-src="${esc(src)}" data-cap="${esc(im.caption || im.name || "")}"><img src="${esc(src)}" alt="${esc(im.name || im.caption || "Local image")}" loading="lazy"/></button><figcaption>${esc(im.caption || im.name || "")}</figcaption></figure>`;
    }).join("")}</div>`;
    card.querySelectorAll(".img-zoom-btn").forEach((btn) => {
      btn.onclick = () => {
        const ov = document.createElement("div");
        ov.className = "img-lightbox-overlay";
        ov.innerHTML = `<div class="img-lightbox-inner"><img src="${btn.dataset.src}" alt="Zoomed preview"/><div class="img-lightbox-bar"><span>${esc(btn.dataset.cap || "")}</span><button type="button" class="tiny-btn img-lb-close">Close</button></div></div>`;
        const close = () => { ov.remove(); document.removeEventListener("keydown", onEsc); }, onEsc = (e) => { if (e.key === "Escape") close(); };
        ov.onclick = (e) => { if (e.target === ov) close(); };
        ov.querySelector(".img-lb-close").onclick = close;
        document.addEventListener("keydown", onEsc);
        document.body.appendChild(ov);
      };
    });
  }

  function renderComponent(parentEl, comp, ctx = {}) {
    if (!parentEl || !comp || typeof comp !== "object") return null;
    const ctype = String(comp.type || "").toLowerCase();
    const card = document.createElement("div");
    card.className = `canvas-card canvas-type-${ctype.replace(/[^a-z0-9_-]/g, "")}`;
    if (comp.component_id || ctx.componentId) {
      card.dataset.componentId = String(comp.component_id || ctx.componentId);
    }

    try {
      if (CHART_TYPES.has(ctype) && window.AriaCanvasCharts) {
        window.AriaCanvasCharts.render(card, ctype, comp.data || {});
      } else if (ctype === "educational_diagram" && window.AriaCanvasDiagrams) {
        window.AriaCanvasDiagrams.renderDiagram(card, comp.data || {});
      } else if (ctype === "flowchart" && window.AriaCanvasDiagrams) {
        window.AriaCanvasDiagrams.renderFlowchart(card, comp.data || {});
      } else if ((ctype === "interactive_calculator" || ctype === "interactive_demo" || ctype === "interactive_widget") && window.AriaCanvasWidgets) {
        const d = comp.data || {};
        const tpl = d.widget_type || d.template;
        window.AriaCanvasWidgets.renderWidget(
          card,
          tpl,
          { ...d, ...(d.params || {}), title: comp.title || d.title },
          ctx.widgetState || null,
          ctx.onSaveWidgetState || null
        );
      } else if (ctype === "comparison") {
        renderComparisonCard(card, comp, ctx);
      } else if (ctype === "metric_summary") {
        renderMetricSummaryCard(card, comp);
      } else if (ctype === "timeline") {
        renderTimelineCard(card, comp);
      } else if (ctype === "quiz") {
        renderQuizWidget(card, comp, ctx);
      } else if (ctype === "flashcards") {
        renderFlashcardsWidget(card, comp, ctx);
      } else if (ctype === "image_gallery") {
        renderImageGalleryCard(card, comp);
      } else if (ctype === "task_result") {
        renderTaskResultCard(card, comp);
      } else if (ctype === "data_table") {
        renderDataTableCard(card, comp);
      } else if (ctype === "math_formula") {
        const tex = String(comp.data?.latex || comp.data?.formula || "");
        if (window.katex && tex) {
          card.innerHTML = `<div class="math-block">${window.katex.renderToString(tex, { displayMode: true, throwOnError: false, trust: false })}</div>`;
        } else {
          card.innerHTML = `<pre class="canvas-fallback">${esc(tex)}</pre>`;
        }
      } else if (ctype === "code_block" || ctype === "markdown") {
        const raw =
          ctype === "code_block"
            ? "```" + String(comp.data?.language || "text") + "\n" + String(comp.data?.code || "") + "\n```"
            : String(comp.data?.content || "");
        if (window.AriaMarkdown) window.AriaMarkdown.renderInto(card, raw, ctx);
        else card.textContent = raw;
      } else {
        card.innerHTML = `<div class="canvas-fallback">Unsupported Canvas component type: ${esc(ctype)}</div>`;
        card.dataset.renderOk = "false";
        card.dataset.renderError = `Unsupported type: ${ctype}`;
      }
      if (!card.dataset.renderOk) {
        const hasBody = card.querySelector("svg, .widget-body, .msg-table, .math-block, .task-outcomes-list, .cmp-grid, .metric-grid, .tl-list, .quiz-card, .flashcard-stage, .img-gallery-grid, pre");
        const hasErrFallback = Boolean(card.querySelector(".widget-body .canvas-fallback, .canvas-fallback, .canvas-error"));
        card.dataset.renderOk = hasBody && !hasErrFallback ? "true" : "false";
        if (hasErrFallback && !card.dataset.renderError) {
          card.dataset.renderError = (card.querySelector(".canvas-fallback, .canvas-error")?.textContent) || "Canvas fallback rendered";
        }
      }
    } catch (err) {
      card.dataset.renderOk = "false";
      card.dataset.renderError = String(err?.message || "render error");
      card.innerHTML = `<div class="canvas-fallback">Unable to render ${esc(ctype)}: ${esc(err?.message || "render error")}</div>`;
    }

    parentEl.appendChild(card);
    // Attach subtle Studio inspect trigger to rich visual/data cards when Studio host is active
    if (
      ctype !== "task_result" &&
      card.dataset.renderOk === "true" &&
      typeof window.openComponentInStudio === "function"
    ) {
      const head = card.querySelector(".canvas-card-head");
      if (head && !head.querySelector(".studio-open-btn")) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "tiny-btn studio-open-btn";
        btn.title = "Inspect in ARIA Studio side-by-side";
        btn.textContent = "Studio";
        btn.onclick = (e) => {
          e.stopPropagation();
          window.openComponentInStudio(comp);
        };
        head.appendChild(btn);
      }
    }
    return card;
  }

  function renderBatch(parentEl, components = [], ctx = {}) {
    if (!parentEl || !Array.isArray(components)) return { ok: true, renderedCount: 0, errors: [], components: [] };
    let renderedCount = 0;
    const errors = [];
    const results = [];
    components.forEach((comp, idx) => {
      const cid = String(comp?.component_id || `idx-${idx}`);
      const card = renderComponent(parentEl, comp, { ...ctx, componentId: cid });
      const ok = Boolean(card && card.dataset.renderOk === "true");
      const err = ok ? "" : (card?.dataset?.renderError || `Failed to render ${comp?.type || "component"}`);
      if (ok) renderedCount += 1;
      else errors.push(err);
      results.push({ component_id: cid, rendered: ok, error: err });
    });
    return {
      ok: components.length === 0 || (renderedCount > 0 && errors.length === 0),
      renderedCount,
      errors,
      components: results,
    };
  }

  function renderMermaidFlowchart(slotEl, mermaidSrc) {
    if (!slotEl) return false;
    slotEl.className = "canvas-card canvas-type-flowchart";
    try {
      if (window.AriaCanvasDiagrams?.renderMermaid) {
        const ok = window.AriaCanvasDiagrams.renderMermaid(slotEl, mermaidSrc);
        return ok !== false;
      }
      slotEl.innerHTML = `<div class="canvas-error">Diagram renderer not loaded.</div>`;
      return false;
    } catch (_) {
      slotEl.innerHTML = `<div class="canvas-error">Diagram could not be rendered cleanly.</div>`;
      return false;
    }
  }

  window.AriaCanvas = {
    renderComponent,
    renderBatch,
    renderMermaidFlowchart,
  };
})();

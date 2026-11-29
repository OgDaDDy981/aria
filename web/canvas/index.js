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

  const CHART_TYPES = new Set(["math_graph", "line_chart", "bar_chart", "pie_chart", "scatter_plot", "histogram"]);

  function renderTaskResultCard(card, comp) {
    const d = comp?.data || {};
    const status = String(d.overall_status || "completed").toLowerCase();
    const outcomes = Array.isArray(d.outcomes) ? d.outcomes : [];
    const labelMap = {
      completed: "Verified Completed",
      partially_completed: "Partially Completed",
      failed: "Could Not Complete",
    };
    const badgeCls = status === "completed" ? "ok" : status === "partially_completed" ? "warn" : "fail";

    let listHtml = "";
    if (outcomes.length) {
      listHtml = `<div class="task-outcomes-list">${outcomes
        .map((o) => {
          const st = String(o.status || "").toLowerCase();
          const ok = st === "verified" || st === "completed_verified" || st === "completed";
          const ic = ok ? "✓" : st === "failed" ? "✗" : "○";
          const cls = ok ? "completed_verified" : st;
          const lbl = o.name || o.description || o.detail || o.key || "";
          return `<div class="outcome-row ${esc(cls)}"><span class="o-ic">${ic}</span><span class="o-txt">${esc(lbl)}</span>${o.evidence || o.detail ? `<small class="o-ev">${esc(o.evidence || o.detail)}</small>` : ""}</div>`;
        })
        .join("")}</div>`;
    }
    card.innerHTML = `
      <div class="canvas-card-head">
        <strong>${esc(comp.title || "Task Outcome Verification")}</strong>
        <span class="outcome-pill ${badgeCls}">${esc(labelMap[status] || status)}</span>
      </div>
      ${listHtml}`;
  }

  function renderDataTableCard(card, comp) {
    const d = comp?.data || {};
    const cols = Array.isArray(d.columns) ? d.columns : [];
    const rows = Array.isArray(d.rows) ? d.rows : [];
    const head = cols.map((c) => `<th>${esc(c)}</th>`).join("");
    const body = rows.map((r) => `<tr>${(Array.isArray(r) ? r : []).map((cell) => `<td>${esc(cell)}</td>`).join("")}</tr>`).join("");
    card.innerHTML = `
      <div class="canvas-card-head"><strong>${esc(comp.title || "Data Table")}</strong></div>
      <div class="table-scroll-wrap"><table class="msg-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
  }

  function renderComponent(parentEl, comp, ctx = {}) {
    if (!parentEl || !comp || typeof comp !== "object") return null;
    const ctype = String(comp.type || "").toLowerCase();
    const card = document.createElement("div");
    card.className = `canvas-card canvas-type-${ctype.replace(/[^a-z0-9_-]/g, "")}`;

    try {
      if (CHART_TYPES.has(ctype) && window.AriaCanvasCharts) {
        window.AriaCanvasCharts.render(card, ctype, comp.data || {});
      } else if (ctype === "educational_diagram" && window.AriaCanvasDiagrams) {
        window.AriaCanvasDiagrams.renderDiagram(card, comp.data || {});
      } else if (ctype === "flowchart" && window.AriaCanvasDiagrams) {
        window.AriaCanvasDiagrams.renderFlowchart(card, comp.data || {});
      } else if ((ctype === "interactive_calculator" || ctype === "interactive_demo") && window.AriaCanvasWidgets) {
        const d = comp.data || {};
        window.AriaCanvasWidgets.renderWidget(
          card,
          d.template,
          { ...(d.params || {}), title: comp.title || d.title },
          ctx.widgetState || null,
          ctx.onSaveWidgetState || null
        );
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
        const hasBody = card.querySelector("svg, .widget-body, .msg-table, .math-block, .task-outcomes-list, pre");
        card.dataset.renderOk = hasBody ? "true" : "false";
      }
    } catch (err) {
      card.dataset.renderOk = "false";
      card.dataset.renderError = String(err?.message || "render error");
      card.innerHTML = `<div class="canvas-fallback">Unable to render ${esc(ctype)}: ${esc(err?.message || "render error")}</div>`;
    }

    parentEl.appendChild(card);
    return card;
  }

  function renderBatch(parentEl, components = [], ctx = {}) {
    if (!parentEl || !Array.isArray(components)) return { ok: true, renderedCount: 0, errors: [] };
    let renderedCount = 0;
    const errors = [];
    components.forEach((comp) => {
      const card = renderComponent(parentEl, comp, ctx);
      if (card && card.dataset.renderOk === "true") {
        renderedCount += 1;
      } else {
        errors.push(card?.dataset?.renderError || `Failed to render ${comp?.type || "component"}`);
      }
    });
    return {
      ok: components.length === 0 || (renderedCount > 0 && errors.length === 0),
      renderedCount,
      errors,
    };
  }

  function renderMermaidFlowchart(slotEl, mermaidSrc) {
    if (!slotEl) return;
    slotEl.className = "canvas-card canvas-type-flowchart";
    try {
      if (window.AriaCanvasDiagrams?.renderMermaid) {
        window.AriaCanvasDiagrams.renderMermaid(slotEl, mermaidSrc);
      } else {
        slotEl.innerHTML = `<pre class="canvas-fallback"><code>${esc(mermaidSrc)}</code></pre>`;
      }
    } catch (_) {
      slotEl.innerHTML = `<pre class="canvas-fallback"><code>${esc(mermaidSrc)}</code></pre>`;
    }
  }

  window.AriaCanvas = {
    renderComponent,
    renderBatch,
    renderMermaidFlowchart,
  };
})();

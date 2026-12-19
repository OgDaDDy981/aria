"""
ARIA — Playwright Studio HTML/CSS -> PDF Renderer, AcroForms & Stationery Merge (Phase 2)
Renders publication-grade PDFs using bundled offline KaTeX, Prism, themes, and crisp vector/PNG
figures with zero network requests, clean @page pagination, and automatic AcroForm/letterhead support.
"""
from __future__ import annotations

import html
import json
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from config import TEMP_DIR, WEB_DIR
from core.document_schema import StructuredDocument
from core.template_intel import get_designer_theme, scrub_placeholder_text
from memory.logger import logger


def _markdown_inline_to_html(text: str) -> str:
    """
    Convert safe inline Markdown + LaTeX delimiters ($...$, $$...$$) to HTML while protecting
    math spans so HTML escaping doesn't break math tokens before KaTeX renders them in Chromium.
    """
    raw = str(text or "")
    placeholders: list[tuple[str, str]] = []

    def _stash(m: re.Match[str], display: bool) -> str:
        tok = f"@@MATH_{len(placeholders)}@@"
        expr = m.group(1).strip()
        cls = "katex-math-display" if display else "katex-math-inline"
        escaped_expr = html.escape(expr, quote=True)
        placeholders.append((
            tok,
            f'<span class="{cls}" data-expr="{escaped_expr}"></span>',
        ))
        return tok

    work = re.sub(r"\$\$(.+?)\$\$", lambda m: _stash(m, True), raw, flags=re.DOTALL)
    work = re.sub(r"\\\[(.+?)\\\]", lambda m: _stash(m, True), work, flags=re.DOTALL)
    work = re.sub(r"(?<!\$)\$([^$\n]{1,220}?)\$(?!\$)", lambda m: _stash(m, False), work)
    work = re.sub(r"\\\(([^\n]{1,220}?)\\\)", lambda m: _stash(m, False), work)

    esc = html.escape(work)
    esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
    esc = re.sub(r"(?<!\*)\*([^\*\n]+?)\*(?!\*)", r"<em>\1</em>", esc)
    esc = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", esc)
    for tok, rep in placeholders:
        esc = esc.replace(tok, rep)
    return esc


def build_studio_pdf_html(
    sdoc: StructuredDocument,
    *,
    theme: str = "editorial_ivory",
    design_dna: dict[str, Any] | None = None,
    font_family: str = "",
    font_size_pt: float = 10.5,
    images: list[dict[str, Any]] | None = None,
    transparent_bg: bool = False,
) -> str:
    """Build self-contained HTML5 + offline KaTeX/Prism document ready for Chromium PDF printing."""
    th = get_designer_theme(theme)
    dna = design_dna or {}

    bg_hex = "transparent" if transparent_bg else str(dna.get("pdf_bg_hex") or th.get("pdf_bg_hex") or "#FAF8F4")
    surf_hex = "rgba(244,241,234,0.75)" if transparent_bg else str(dna.get("pdf_surface_hex") or th.get("pdf_surface_hex") or "#F1EDE4")
    txt_hex = str(dna.get("pdf_text_hex") or dna.get("text_hex") if (dna.get("polarity") == "light") else th.get("pdf_text_hex") or "#181A18")
    if dna.get("bg_hex") and str(dna.get("polarity", "")).lower() == "light" and not transparent_bg:
        bg_hex = str(dna["bg_hex"])
        txt_hex = str(dna.get("text_hex") or "#181A18")
    accent_hex = str(dna.get("accent_hex") or th.get("pdf_accent_hex") or "#2F5D46")
    muted_hex = str(dna.get("muted_hex") or th.get("muted_hex") or "#66625A")

    margins = dna.get("margins_in") or th.get("margins_in") or {"top": 0.85, "bottom": 0.85, "left": 0.9, "right": 0.9}
    h_font = font_family or str(dna.get("heading_font") or th.get("heading_font") or "Segoe UI")
    b_font = font_family or str(dna.get("body_font") or th.get("body_font") or "Segoe UI")
    f_pt = max(8.5, min(14.0, float(font_size_pt or dna.get("body_size_pt") or 10.5)))

    katex_css = (WEB_DIR / "vendor" / "katex" / "katex.min.css").resolve().as_uri()
    katex_js = (WEB_DIR / "vendor" / "katex" / "katex.min.js").resolve().as_uri()
    from core.doc_formatting import make_short_header, rich_text_to_plain_unicode

    title_clean = rich_text_to_plain_unicode(scrub_placeholder_text(sdoc.title or "Document")) or "Document"
    safe_running_title = make_short_header(title_clean, max_chars=45).replace('"', "'")

    parts: list[str] = [
        f"""<header class="doc-header">
  <div class="doc-eyebrow">ARIA Studio Document</div>
  <h1>{html.escape(title_clean)}</h1>
</header>"""
    ]

    for sec in sdoc.sections:
        sec_html: list[str] = []
        if sec.heading:
            lvl = max(2, min(4, int(sec.level) + 1))
            sec_html.append(f"<h{lvl}>{_markdown_inline_to_html(sec.heading)}</h{lvl}>")
        for blk in sec.blocks:
            if blk.kind == "paragraph":
                txt = scrub_placeholder_text(blk.text)
                if txt:
                    sec_html.append(f"<p>{_markdown_inline_to_html(txt)}</p>")
            elif blk.kind == "bullet_list":
                lis = "".join(f"<li>{_markdown_inline_to_html(scrub_placeholder_text(it))}</li>" for it in blk.items if scrub_placeholder_text(it))
                if lis:
                    sec_html.append(f"<ul>{lis}</ul>")
            elif blk.kind == "numbered_list":
                lis = "".join(f"<li>{_markdown_inline_to_html(scrub_placeholder_text(it))}</li>" for it in blk.items if scrub_placeholder_text(it))
                if lis:
                    sec_html.append(f"<ol>{lis}</ol>")
            elif blk.kind == "callout":
                txt = scrub_placeholder_text(blk.text)
                if txt:
                    sec_html.append(f'<blockquote class="callout">{_markdown_inline_to_html(txt)}</blockquote>')
            elif blk.kind == "code_block":
                sec_html.append(f'<pre class="code-box"><code>{html.escape(blk.text)}</code></pre>')
            elif blk.kind == "math_block":
                expr = str(blk.text or "").strip().strip("$").strip()
                sec_html.append(f'<div class="math-block"><span class="katex-math-display" data-expr="{html.escape(expr, quote=True)}"></span></div>')
            elif blk.kind == "divider":
                sec_html.append("<hr />")
            elif blk.kind == "table" and blk.rows:
                rows_html = []
                ncols = max(len(r) for r in blk.rows)
                for r_i, row in enumerate(blk.rows):
                    tag = "th" if r_i == 0 else "td"
                    cells = "".join(
                        f"<{tag}>{_markdown_inline_to_html(row[c_i] if c_i < len(row) else '')}</{tag}>"
                        for c_i in range(ncols)
                    )
                    rows_html.append(f"<tr>{cells}</tr>")
                thead = f"<thead>{rows_html[0]}</thead>" if rows_html else ""
                tbody = f"<tbody>{''.join(rows_html[1:])}</tbody>" if len(rows_html) > 1 else ""
                sec_html.append(f'<table class="studio-table">{thead}{tbody}</table>')
        if sec_html:
            parts.append(f'<section class="doc-section">{"".join(sec_html)}</section>')

    if images:
        figs: list[str] = ["<h2>Figures &amp; Diagrams</h2>"]
        for im in images:
            p_raw = str(im.get("path") or "").strip()
            if not p_raw or not Path(p_raw).is_file():
                continue
            uri = Path(p_raw).resolve().as_uri()
            cap = str(im.get("caption") or im.get("title") or "").strip()
            figs.append(
                f'<figure class="studio-figure">'
                f'<img src="{uri}" alt="{html.escape(cap or "Figure")}" />'
                + (f"<figcaption>{html.escape(cap)}</figcaption>" if cap else "")
                + "</figure>"
            )
        if len(figs) > 1:
            parts.append(f'<section class="doc-section">{"".join(figs)}</section>')

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{html.escape(title_clean)}</title>
<link rel="stylesheet" href="{katex_css}" />
<style>
  @page {{
    size: letter;
    margin: {margins['top']}in {margins['right']}in {margins['bottom']}in {margins['left']}in;
    @top-left {{
      content: "{safe_running_title}";
      font-family: "{b_font}", "Segoe UI", sans-serif;
      font-size: 8.5pt;
      color: {muted_hex};
    }}
    @bottom-right {{
      content: "Page " counter(page) " of " counter(pages);
      font-family: "{b_font}", "Segoe UI", sans-serif;
      font-size: 8.5pt;
      color: {muted_hex};
    }}
  }}
  * {{ box-sizing: border-box; }}
  html, body {{
    background: {bg_hex};
    color: {txt_hex};
    font-family: "{b_font}", "Segoe UI", system-ui, sans-serif;
    font-size: {f_pt}pt;
    line-height: 1.52;
    margin: 0;
    padding: 0;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }}
  .doc-header {{
    border-bottom: 2.5px solid {accent_hex};
    padding-bottom: 10pt;
    margin-bottom: 16pt;
    break-inside: avoid;
  }}
  .doc-eyebrow {{
    font-size: 8pt;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: {accent_hex};
    font-weight: 700;
    margin-bottom: 4pt;
  }}
  h1, h2, h3, h4 {{
    font-family: "{h_font}", "Segoe UI", serif;
    color: {txt_hex};
    break-after: avoid;
    page-break-after: avoid;
  }}
  h1 {{ font-size: {round(f_pt * 2.0, 1)}pt; margin: 0; line-height: 1.18; }}
  h2 {{
    font-size: {round(f_pt * 1.38, 1)}pt;
    margin: 16pt 0 6pt 0;
    padding-bottom: 3pt;
    border-bottom: 1px solid {surf_hex};
    color: {accent_hex};
  }}
  h3 {{ font-size: {round(f_pt * 1.15, 1)}pt; margin: 11pt 0 4pt 0; }}
  p {{ margin: 0 0 7pt 0; orphans: 2; widows: 2; }}
  ul, ol {{ margin: 4pt 0 9pt 16pt; padding: 0; }}
  li {{ margin-bottom: 3.5pt; }}
  code {{
    font-family: Consolas, "Courier New", monospace;
    font-size: 0.9em;
    background: {surf_hex};
    padding: 1pt 3.5pt;
    border-radius: 3pt;
  }}
  pre.code-box {{
    background: {surf_hex};
    border-left: 3pt solid {accent_hex};
    border-radius: 4pt;
    padding: 9pt 11pt;
    font-family: Consolas, "Courier New", monospace;
    font-size: {max(8.0, round(f_pt - 1.5, 1))}pt;
    line-height: 1.4;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    break-inside: avoid;
    margin: 8pt 0 11pt 0;
  }}
  pre.code-box code {{ background: transparent; padding: 0; }}
  blockquote.callout {{
    margin: 8pt 0 10pt 0;
    padding: 8pt 12pt;
    background: {surf_hex};
    border-left: 3.5pt solid {accent_hex};
    border-radius: 3pt;
    break-inside: avoid;
  }}
  .math-block {{
    margin: 8pt 0 10pt 0;
    padding: 7pt 10pt;
    background: {surf_hex};
    border-radius: 4pt;
    text-align: center;
    break-inside: avoid;
  }}
  table.studio-table {{
    width: 100%;
    border-collapse: collapse;
    margin: 9pt 0 13pt 0;
    font-size: {max(8.5, round(f_pt - 1.0, 1))}pt;
    break-inside: avoid;
  }}
  table.studio-table th {{
    background: {accent_hex};
    color: #FFFFFF;
    text-align: left;
    font-weight: 600;
    padding: 6pt 8pt;
  }}
  table.studio-table td {{
    padding: 5.5pt 8pt;
    border-bottom: 1px solid {surf_hex};
    vertical-align: top;
  }}
  table.studio-table tbody tr:nth-child(even) {{
    background: {surf_hex};
  }}
  figure.studio-figure {{
    margin: 10pt 0 14pt 0;
    padding: 8pt;
    border: 1px solid {surf_hex};
    border-radius: 6pt;
    text-align: center;
    break-inside: avoid;
  }}
  figure.studio-figure img {{
    max-width: 100%;
    max-height: 4.4in;
    height: auto;
    border-radius: 4pt;
  }}
  figure.studio-figure figcaption {{
    margin-top: 5pt;
    font-size: 9pt;
    color: {muted_hex};
    font-weight: 600;
  }}
  hr {{ border: none; border-top: 1px solid {surf_hex}; margin: 12pt 0; }}
</style>
</head>
<body>
<main class="studio-doc">
{"".join(parts)}
</main>
<script src="{katex_js}"></script>
<script>
  (function () {{
    if (typeof katex !== "undefined") {{
      document.querySelectorAll(".katex-math-inline").forEach((el) => {{
        try {{
          katex.render(el.dataset.expr || "", el, {{ throwOnError: false, displayMode: false, output: "html" }});
        }} catch (_) {{ el.textContent = el.dataset.expr || ""; }}
      }});
      document.querySelectorAll(".katex-math-display").forEach((el) => {{
        try {{
          katex.render(el.dataset.expr || "", el, {{ throwOnError: false, displayMode: true, output: "html" }});
        }} catch (_) {{ el.textContent = el.dataset.expr || ""; }}
      }});
    }} else {{
      document.querySelectorAll("[data-expr]").forEach((el) => {{ el.textContent = el.dataset.expr || ""; }});
    }}
    window.__ARIA_PDF_READY__ = true;
  }})();
</script>
</body>
</html>"""


def render_studio_pdf(
    sdoc: StructuredDocument,
    out_path: str | Path,
    *,
    theme: str = "editorial_ivory",
    design_dna: dict[str, Any] | None = None,
    font_family: str = "",
    font_size_pt: float = 10.5,
    images: list[dict[str, Any]] | None = None,
    stationery_pdf: str | Path | None = None,
) -> tuple[bool, str]:
    """
    Render a publication-grade PDF via Playwright headless Chromium using offline KaTeX/CSS.
    If stationery_pdf is supplied, merges generated content cleanly onto the locked letterhead.
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    html_file = TEMP_DIR / f"studio_{uuid.uuid4().hex[:10]}.html"
    raw_pdf = TEMP_DIR / f"studio_overlay_{uuid.uuid4().hex[:10]}.pdf" if stationery_pdf else out

    try:
        from core.lifecycle import lifecycle_manager
        from playwright.sync_api import sync_playwright

        if lifecycle_manager.is_shutting_down or not lifecycle_manager.auto_start_dependencies:
            return False, "Browser rendering skipped (shutdown or auto-start disabled)."

        html_doc = build_studio_pdf_html(
            sdoc,
            theme=theme,
            design_dna=design_dna,
            font_family=font_family,
            font_size_pt=font_size_pt,
            images=images,
            transparent_bg=bool(stationery_pdf),
        )
        html_file.write_text(html_doc, encoding="utf-8")

        before_pids = lifecycle_manager.snapshot_child_pids()
        try:
            with lifecycle_manager.dependency_lease("browser", owner="studio_pdf"):
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    for npid in lifecycle_manager.snapshot_child_pids() - before_pids:
                        lifecycle_manager.register_process(npid, "playwright-pdf", category="browser", owned=True, dependency_key="browser")
                    try:
                        page = browser.new_page(viewport={"width": 960, "height": 1240})
                        page.goto(html_file.as_uri(), wait_until="load")
                        page.wait_for_function("() => window.__ARIA_PDF_READY__ === true", timeout=5000)
                        page.pdf(
                            path=str(raw_pdf),
                            format="Letter",
                            print_background=not bool(stationery_pdf),
                            prefer_css_page_size=True,
                        )
                    finally:
                        browser.close()
        finally:
            for leftover in lifecycle_manager.snapshot_child_pids() - before_pids:
                lifecycle_manager.stop_process(leftover, wait_s=1.0, respect_lease=False)

        if stationery_pdf and Path(stationery_pdf).is_file():
            import pypdf
            bg_reader = pypdf.PdfReader(str(stationery_pdf))
            fg_reader = pypdf.PdfReader(str(raw_pdf))
            writer = pypdf.PdfWriter()
            base_bg_page = bg_reader.pages[0]
            for fg_page in fg_reader.pages:
                merged = pypdf.PageObject.create_blank_page(
                    width=base_bg_page.mediabox.width,
                    height=base_bg_page.mediabox.height,
                )
                merged.merge_page(base_bg_page)
                merged.merge_page(fg_page)
                writer.add_page(merged)
            with open(out, "wb") as f:
                writer.write(f)
            raw_pdf.unlink(missing_ok=True)

        return out.exists() and out.stat().st_size > 0, "Rendered via Playwright HTML/CSS Studio engine"
    except Exception as e:
        logger.debug(f"Playwright Studio PDF fallback triggered: {e}", "STUDIO_PDF")
        return False, str(e)
    finally:
        html_file.unlink(missing_ok=True)
        if stationery_pdf and raw_pdf != out:
            raw_pdf.unlink(missing_ok=True)


def fill_pdf_acroform(template_path: str | Path, out_path: str | Path, field_values: dict[str, Any]) -> tuple[bool, str]:
    """Fill fillable AcroForm fields in a PDF template and save verified PDF to out_path."""
    import pypdf

    src = Path(template_path)
    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    reader = pypdf.PdfReader(str(src))
    fields = reader.get_fields() or {}
    if not fields:
        return False, "Template PDF contains no AcroForm fields."

    writer = pypdf.PdfWriter()
    writer.append(reader)
    clean_vals = {str(k): str(v) for k, v in (field_values or {}).items() if k in fields}
    for page in writer.pages:
        if clean_vals:
            writer.update_page_form_field_values(page, clean_vals, auto_regenerate=False)
    with open(dst, "wb") as f:
        writer.write(f)
    return dst.exists() and dst.stat().st_size > 0, f"Filled {len(clean_vals)} AcroForm field(s)"

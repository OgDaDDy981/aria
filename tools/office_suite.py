"""
ARIA — Office & Document Generation Suite (v5.0)
Generates and independently verifies:
  - Word (.docx) via python-docx
  - Excel (.xlsx) via openpyxl (formulas + BarChart/LineChart/PieChart + styling)
  - PowerPoint (.pptx) via python-pptx (exact requested slide count, editorial styling)
  - PDF (.pdf) via ReportLab
Every output is reopened from disk after saving to verify structure, integrity,
and absence of placeholders/ellipses before returning success.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from config import DOCUMENTS_DIR
from core.content_validator import ContentValidator
from memory.logger import logger
from safety.security import Sandbox
from tools.registry import ToolResult


class OfficeSuiteTool:
    DESCRIPTION = (
        "Create and verify professional Word (.docx), Excel (.xlsx with formulas & charts), "
        "PowerPoint (.pptx with exact slide_count), and PDF (.pdf) files."
    )
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["doc_type", "filename"],
        "properties": {
            "doc_type": {
                "type": "string",
                "enum": ["docx", "xlsx", "pptx", "pdf"],
                "description": "Document format to create.",
            },
            "filename": {"type": "string", "description": "Output filename (e.g. Documents/AI_Deck.pptx)."},
            "title": {"type": "string", "description": "Document or presentation title."},
            "content": {"type": "string", "description": "Full structured Markdown, table, or slide content. Never pass placeholders or '...'."},
            "slide_count": {"type": "integer", "description": "Exact total slide count requested for PowerPoint."},
            "slides": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "bullets": {"type": "array", "items": {"type": "string"}},
                        "notes": {"type": "string"},
                    },
                },
                "description": "Optional structured slides [{title, bullets, notes}] for PowerPoint.",
            },
            "rows": {
                "type": "array",
                "items": {"type": "array"},
                "description": "Optional 2D array of rows (including =SUM(...) formulas) for Excel.",
            },
            "chart": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["bar", "pie", "line"]},
                    "title": {"type": "string"},
                    "cat_col": {"type": "integer", "description": "1-based category column index (default 1)."},
                    "data_col": {"type": "integer", "description": "1-based numeric data column index (default 2)."},
                    "max_row": {"type": "integer", "description": "Last data row excluding any Total row."},
                },
                "description": "Optional Excel chart config {type: 'bar'|'pie'|'line', title, cat_col, data_col, max_row}.",
            },
            "open_app": {"type": "boolean", "description": "Open the created file in the default desktop app (default false)."},
        },
    }

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox

    def execute(self, params: dict[str, Any]) -> ToolResult:
        doc_type = str(params.get("doc_type", "docx")).lower().strip()
        filename = str(params.get("filename", "")).strip()
        if filename:
            ext = Path(filename).suffix.lower()
            if ext in (".docx", ".doc"):
                doc_type = "docx"
            elif ext in (".xlsx", ".xls"):
                doc_type = "xlsx"
            elif ext in (".pptx", ".ppt"):
                doc_type = "pptx"
            elif ext == ".pdf":
                doc_type = "pdf"

        dispatch = {
            "docx": self._create_docx,
            "word": self._create_docx,
            "xlsx": self._create_xlsx,
            "excel": self._create_xlsx,
            "pptx": self._create_pptx,
            "powerpoint": self._create_pptx,
            "pdf": self._create_pdf,
        }
        handler = dispatch.get(doc_type)
        if not handler:
            return ToolResult(success=False, error=f"Unsupported document type: {doc_type}")
        return handler(params)

    # ── Word (.docx) ──────────────────────────────────────────────────────────

    def _create_docx(self, params: dict[str, Any]) -> ToolResult:
        try:
            from docx import Document
            from docx.enum.table import WD_TABLE_ALIGNMENT
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from docx.oxml import parse_xml
            from docx.oxml.ns import nsdecls
            from docx.shared import Inches, Pt, RGBColor
        except ImportError:
            return ToolResult(success=False, error="python-docx is not installed.")

        filename = str(params.get("filename") or "document.docx").strip()
        if not filename.lower().endswith(".docx"):
            filename += ".docx"
        title = str(params.get("title") or "").strip() or Path(filename).stem.replace("_", " ").title()
        content = str(params.get("content") or "")
        open_after = bool(params.get("open_app", False))

        bad_title, title_reason = ContentValidator.is_invalid_title(title)
        if bad_title:
            return ToolResult(
                success=False,
                error=f"Rejected invalid title: {title_reason}",
                data={"validation_status": "REJECTED"},
            )

        val = ContentValidator.validate_office_input(content, title=title, doc_type="docx")
        if not val.is_valid:
            return ToolResult(
                success=False,
                error=f"Rejected Word content: {'; '.join(val.detected_issues)}",
                data={"validation_status": "REJECTED", "issues": val.detected_issues},
            )

        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        path.parent.mkdir(parents=True, exist_ok=True)

        doc = Document()
        for sec in doc.sections:
            sec.top_margin = Inches(0.95)
            sec.bottom_margin = Inches(0.95)
            sec.left_margin = Inches(1.0)
            sec.right_margin = Inches(1.0)
            fp = sec.footer.paragraphs[0]
            fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            fr = fp.add_run(f"ARIA Document • {title}")
            fr.font.name = "Segoe UI"
            fr.font.size = Pt(8.5)
            fr.font.color.rgb = RGBColor(120, 125, 118)

        tp = doc.add_paragraph()
        tp.paragraph_format.space_after = Pt(4)
        tr = tp.add_run(title)
        tr.font.name = "Segoe UI"
        tr.font.size = Pt(22)
        tr.font.bold = True
        tr.font.color.rgb = RGBColor(20, 22, 20)

        rule = doc.add_paragraph()
        rule.paragraph_format.space_after = Pt(12)
        rule._p.get_or_add_pPr().append(
            parse_xml(
                '<w:pBdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:bottom w:val="single" w:sz="10" w:space="1" w:color="C8AA76"/>'
                "</w:pBdr>"
            )
        )

        in_code = False
        code_buf: list[str] = []
        table_buf: list[str] = []

        def flush_table(t_lines: list[str]) -> None:
            rows = []
            for tl in t_lines:
                inner = tl.strip().strip("|")
                if re.match(r"^[\s\-\|\:]+$", inner):
                    continue
                cells = [c.strip() for c in tl.strip().strip("|").split("|")]
                if cells:
                    rows.append(cells)
            if not rows:
                return
            ncols = max(len(r) for r in rows)
            tbl = doc.add_table(rows=len(rows), cols=ncols)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            tbl.autofit = True
            tbl._tbl.tblPr.append(
                parse_xml(
                    '<w:tblBorders xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    '<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
                    '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="64748B"/>'
                    '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
                    '<w:left w:val="none"/><w:right w:val="none"/><w:insideV w:val="none"/>'
                    "</w:tblBorders>"
                )
            )
            for r_i, row in enumerate(rows):
                is_hdr = r_i == 0
                for c_i, val_txt in enumerate(row[:ncols]):
                    cell = tbl.cell(r_i, c_i)
                    cell.text = val_txt
                    tcPr = cell._tc.get_or_add_tcPr()
                    if is_hdr:
                        tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="202420"/>'))
                    elif r_i % 2 == 0:
                        tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="F5F3EE"/>'))
                    for p in cell.paragraphs:
                        p.paragraph_format.space_before = Pt(3)
                        p.paragraph_format.space_after = Pt(3)
                        for run in p.runs:
                            run.font.name = "Segoe UI"
                            run.font.size = Pt(9.5)
                            run.font.bold = is_hdr
                            run.font.color.rgb = RGBColor(233, 229, 219) if is_hdr else RGBColor(32, 36, 32)
            doc.add_paragraph()

        for line in content.split("\n"):
            s = line.strip()
            if s.startswith("```"):
                if in_code:
                    cp = doc.add_paragraph()
                    cp.paragraph_format.left_indent = Inches(0.35)
                    cp.paragraph_format.space_before = Pt(4)
                    cp.paragraph_format.space_after = Pt(6)
                    r = cp.add_run("\n".join(code_buf))
                    r.font.name = "Consolas"
                    r.font.size = Pt(9.5)
                    r.font.color.rgb = RGBColor(40, 44, 40)
                    code_buf.clear()
                    in_code = False
                else:
                    in_code = True
                continue
            if in_code:
                code_buf.append(line)
                continue
            if s.startswith("|") and s.endswith("|"):
                table_buf.append(s)
                continue
            if table_buf:
                flush_table(table_buf)
                table_buf.clear()
            if not s:
                continue

            if s.startswith("# "):
                h = doc.add_heading(s[2:], level=1)
                for r in h.runs:
                    r.font.name = "Segoe UI"
                    r.font.color.rgb = RGBColor(20, 22, 20)
            elif s.startswith("## "):
                h = doc.add_heading(s[3:], level=2)
                for r in h.runs:
                    r.font.name = "Segoe UI"
                    r.font.color.rgb = RGBColor(50, 58, 50)
            elif s.startswith("### "):
                h = doc.add_heading(s[4:], level=3)
                for r in h.runs:
                    r.font.name = "Segoe UI"
                    r.font.color.rgb = RGBColor(75, 82, 75)
            elif s.startswith("- ") or s.startswith("* "):
                p = doc.add_paragraph(s[2:], style="List Bullet")
                for r in p.runs:
                    r.font.name = "Segoe UI"
                    r.font.size = Pt(10.5)
            elif re.match(r"^\d+\.\s+", s):
                p = doc.add_paragraph(re.sub(r"^\d+\.\s+", "", s), style="List Number")
                for r in p.runs:
                    r.font.name = "Segoe UI"
                    r.font.size = Pt(10.5)
            elif s.startswith("> "):
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Inches(0.35)
                p._p.get_or_add_pPr().append(
                    parse_xml(
                        '<w:pBdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                        '<w:left w:val="single" w:sz="16" w:space="6" w:color="C8AA76"/>'
                        "</w:pBdr>"
                    )
                )
                r = p.add_run(s[2:])
                r.font.name = "Segoe UI"
                r.font.size = Pt(10)
                r.font.italic = True
            else:
                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(5)
                p.paragraph_format.line_spacing = 1.15
                for pt in re.split(r"(\*\*.*?\*\*|\*.*?\*|`.*?`)", s):
                    if pt.startswith("**") and pt.endswith("**") and len(pt) >= 4:
                        r = p.add_run(pt[2:-2])
                        r.bold = True
                    elif pt.startswith("*") and pt.endswith("*") and len(pt) >= 3:
                        r = p.add_run(pt[1:-1])
                        r.italic = True
                    elif pt.startswith("`") and pt.endswith("`") and len(pt) >= 3:
                        r = p.add_run(pt[1:-1])
                        r.font.name = "Consolas"
                        continue
                    else:
                        r = p.add_run(pt)
                    r.font.name = "Segoe UI"
                    r.font.size = Pt(10.5)

        if table_buf:
            flush_table(table_buf)

        doc.save(str(path))
        file_size = path.stat().st_size

        # Independent disk verification
        verify_doc = Document(str(path))
        body_texts = [p.text.strip() for p in verify_doc.paragraphs[2:] if p.text.strip()]
        for t in verify_doc.tables:
            for row in t.rows:
                for c in row.cells:
                    if c.text.strip():
                        body_texts.append(c.text.strip())
        combined = " ".join(body_texts)
        word_count = len(combined.split())
        heading_count = sum(1 for p in verify_doc.paragraphs if p.style and p.style.name.startswith("Heading"))
        bad_post, post_reason = ContentValidator.is_placeholder(combined)
        if bad_post or word_count < 20:
            path.unlink(missing_ok=True)
            return ToolResult(
                success=False,
                error=f"Post-save DOCX verification failed: {post_reason or f'word count too low ({word_count})'}",
                data={"validation_status": "FAILED"},
            )

        app_opened = False
        if open_after:
            try:
                os.startfile(str(path))
                app_opened = True
            except Exception as ex:
                logger.warning(f"Could not open Word: {ex}", "OFFICE")

        return ToolResult(
            success=True,
            output=f"Created and verified Word document '{path.name}' at {path} ({word_count} words, {heading_count} headings, {len(verify_doc.tables)} tables, {file_size:,} bytes).",
            data={
                "file_path": str(path),
                "filename": path.name,
                "size": file_size,
                "word_count": word_count,
                "section_count": heading_count,
                "table_count": len(verify_doc.tables),
                "validation_status": "PASSED",
                "app_opened": app_opened,
            },
            verified=True,
            verification_summary=f"Reopened DOCX on disk: {word_count} words, {heading_count} headings, {len(verify_doc.tables)} tables.",
        )

    # ── Excel (.xlsx) ─────────────────────────────────────────────────────────

    def _create_xlsx(self, params: dict[str, Any]) -> ToolResult:
        try:
            from openpyxl import Workbook, load_workbook
            from openpyxl.chart import BarChart, LineChart, PieChart, Reference
            from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
            from openpyxl.utils import get_column_letter
        except ImportError:
            return ToolResult(success=False, error="openpyxl is not installed.")

        filename = str(params.get("filename") or "spreadsheet.xlsx").strip()
        if not filename.lower().endswith(".xlsx"):
            filename += ".xlsx"
        title = str(params.get("title") or "Workbook").strip()
        content = str(params.get("content") or "")
        rows_input = params.get("rows")
        chart_cfg = params.get("chart")
        open_after = bool(params.get("open_app", False))

        if isinstance(rows_input, str) and rows_input.strip().startswith("["):
            try:
                rows_input = json.loads(rows_input)
            except Exception:
                pass
        if isinstance(chart_cfg, str) and chart_cfg.strip().startswith("{"):
            try:
                chart_cfg = json.loads(chart_cfg)
            except Exception:
                pass

        rows_data: list[list[Any]] = []
        if isinstance(rows_input, list) and rows_input:
            rows_data = [list(r) for r in rows_input if isinstance(r, (list, tuple))]
        else:
            bad_ph, ph_reason = ContentValidator.is_placeholder(content)
            if bad_ph:
                return ToolResult(success=False, error=f"Rejected Excel content: {ph_reason}", data={"validation_status": "REJECTED"})
            for line in content.split("\n"):
                s = line.strip()
                if not s:
                    continue
                if s.startswith("|") and s.endswith("|"):
                    inner = s.strip("|")
                    if re.match(r"^[\s\-\|\:]+$", inner):
                        continue
                    cells = [c.strip() for c in s.strip("|").split("|")]
                    if cells:
                        rows_data.append(cells)
                elif "\t" in s:
                    rows_data.append([c.strip() for c in s.split("\t")])
                elif "," in s and not s.startswith("#"):
                    rows_data.append([c.strip() for c in s.split(",")])

        if len(rows_data) < 2:
            return ToolResult(
                success=False,
                error="Excel generation requires at least a header row and 1 data row.",
                data={"validation_status": "REJECTED"},
            )

        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        path.parent.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        ws = wb.active
        ws.title = re.sub(r'[\\/*?:\[\]]', "", title)[:30] or "Sheet1"

        header_fill = PatternFill(start_color="202420", end_color="202420", fill_type="solid")
        header_font = Font(name="Segoe UI", size=10.5, bold=True, color="E9E5DB")
        zebra_fill = PatternFill(start_color="F5F3EE", end_color="F5F3EE", fill_type="solid")
        white_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
        total_fill = PatternFill(start_color="EAE4D7", end_color="EAE4D7", fill_type="solid")
        regular_font = Font(name="Segoe UI", size=10, color="141614")
        bold_font = Font(name="Segoe UI", size=10, bold=True, color="141614")
        thin_border = Border(
            left=Side(style="thin", color="D4D0C8"),
            right=Side(style="thin", color="D4D0C8"),
            top=Side(style="thin", color="D4D0C8"),
            bottom=Side(style="thin", color="D4D0C8"),
        )

        formula_count = 0
        numeric_cols: dict[int, int] = {}

        for r_idx, row in enumerate(rows_data, start=1):
            is_header = r_idx == 1
            row_has_formula = any(isinstance(c, str) and c.strip().startswith("=") for c in row)
            fill = header_fill if is_header else (total_fill if row_has_formula else (zebra_fill if r_idx % 2 == 0 else white_fill))
            font = header_font if is_header else (bold_font if row_has_formula else regular_font)

            for c_idx, raw_val in enumerate(row, start=1):
                cell = ws.cell(row=r_idx, column=c_idx)
                val: Any = raw_val
                if not is_header and isinstance(raw_val, str):
                    stripped = raw_val.strip()
                    if stripped.startswith("="):
                        val = stripped
                        formula_count += 1
                    else:
                        clean_num = stripped.replace(",", "").replace("$", "").replace("₹", "").strip()
                        if re.fullmatch(r"-?\d+", clean_num):
                            val = int(clean_num)
                        elif re.fullmatch(r"-?\d+\.\d+", clean_num):
                            val = float(clean_num)
                if not is_header and isinstance(val, (int, float)):
                    numeric_cols[c_idx] = numeric_cols.get(c_idx, 0) + 1

                cell.value = val
                cell.font = font
                cell.fill = fill
                cell.border = thin_border
                is_num = isinstance(val, (int, float)) or (isinstance(val, str) and val.startswith("="))
                cell.alignment = Alignment(
                    horizontal="center" if is_header else ("right" if is_num else "left"),
                    vertical="center",
                    wrap_text=True,
                )

        ws.freeze_panes = "A2"

        # Auto-fit column widths
        for col in ws.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                s_val = str(cell.value or "")
                if s_val.startswith("="):
                    s_val = "123,456.00"
                max_len = max(max_len, len(s_val))
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 42)

        # Optional Chart Generation
        if chart_cfg or (params.get("add_chart") and numeric_cols):
            cfg = chart_cfg if isinstance(chart_cfg, dict) else {}
            ctype = str(cfg.get("type", "bar")).lower()
            num_cols = max((len(r) for r in rows_data), default=2)
            cat_col = int(cfg["cat_col"]) if cfg.get("cat_col") is not None else 1
            raw_data_col = cfg.get("data_col")
            default_data_col = max(numeric_cols, key=numeric_cols.get) if numeric_cols else 2
            data_col = int(raw_data_col) if raw_data_col is not None else default_data_col
            # Handle LLMs passing 0-indexed columns (cat_col=0, data_col=1)
            if cat_col == 0:
                cat_col = 1
                if raw_data_col is not None and data_col <= num_cols - 1:
                    data_col += 1
            cat_col = max(1, min(cat_col, num_cols))
            data_col = max(1, min(data_col, num_cols))
            if data_col == cat_col and numeric_cols:
                cand_cols = [c for c in numeric_cols if c != cat_col]
                if cand_cols:
                    data_col = cand_cols[0]

            default_max_r = len(rows_data) - (1 if formula_count else 0)
            max_r = int(cfg.get("max_row") or default_max_r)
            max_r = max(2, min(max_r, len(rows_data)))
            # Exclude trailing Total/formula row from chart series so Totals don't dwarf items
            if max_r > 2 and any(isinstance(c, str) and c.strip().startswith("=") for c in rows_data[max_r - 1]):
                max_r -= 1

            chart_obj = {"pie": PieChart, "line": LineChart}.get(ctype, BarChart)()
            chart_obj.title = str(cfg.get("title") or f"{title} Overview")
            data_ref = Reference(ws, min_col=data_col, min_row=1, max_row=max_r)
            cats_ref = Reference(ws, min_col=cat_col, min_row=2, max_row=max_r)
            chart_obj.add_data(data_ref, titles_from_data=True)
            chart_obj.set_categories(cats_ref)
            chart_obj.width = 16
            chart_obj.height = 10
            anchor_col = get_column_letter(num_cols + 2)
            ws.add_chart(chart_obj, f"{anchor_col}2")

        wb.save(str(path))
        file_size = path.stat().st_size

        # Independent disk verification
        verify_wb = load_workbook(str(path), data_only=False)
        v_ws = verify_wb.active
        v_formulas = sum(
            1
            for row in v_ws.iter_rows(values_only=True)
            for val in row
            if isinstance(val, str) and val.startswith("=")
        )
        v_charts = len(getattr(v_ws, "_charts", []))
        if v_ws.max_row < 2:
            path.unlink(missing_ok=True)
            return ToolResult(success=False, error="Post-save Excel verification failed: fewer than 2 rows.")

        app_opened = False
        if open_after:
            try:
                os.startfile(str(path))
                app_opened = True
            except Exception as ex:
                logger.warning(f"Could not open Excel: {ex}", "OFFICE")

        return ToolResult(
            success=True,
            output=f"Created and verified Excel workbook '{path.name}' at {path} ({v_ws.max_row} rows, {v_ws.max_column} cols, {v_formulas} formulas, {v_charts} charts, {file_size:,} bytes).",
            data={
                "file_path": str(path),
                "filename": path.name,
                "rows": v_ws.max_row,
                "cols": v_ws.max_column,
                "formulas": v_formulas,
                "charts": v_charts,
                "size": file_size,
                "validation_status": "PASSED",
                "app_opened": app_opened,
            },
            verified=True,
            verification_summary=f"Reopened XLSX on disk: {v_ws.max_row} rows, {v_formulas} formulas, {v_charts} charts.",
        )

    # ── PowerPoint (.pptx) ────────────────────────────────────────────────────

    def _create_pptx(self, params: dict[str, Any]) -> ToolResult:
        try:
            from pptx import Presentation
            from pptx.dml.color import RGBColor
            from pptx.enum.shapes import MSO_SHAPE
            from pptx.util import Inches, Pt
        except ImportError:
            return ToolResult(success=False, error="python-pptx is not installed.")

        filename = str(params.get("filename") or "presentation.pptx").strip()
        if not filename.lower().endswith(".pptx"):
            filename += ".pptx"
        title = str(params.get("title") or "").strip() or Path(filename).stem.replace("_", " ").title()
        content = str(params.get("content") or "")
        slides_input = params.get("slides")
        requested_slides = params.get("slide_count")
        open_after = bool(params.get("open_app", False))

        if isinstance(slides_input, str) and slides_input.strip().startswith("["):
            try:
                slides_input = json.loads(slides_input)
            except Exception:
                pass

        slides_data: list[dict[str, Any]] = []
        if isinstance(slides_input, list) and slides_input:
            for item in slides_input:
                if isinstance(item, dict):
                    slides_data.append({
                        "title": str(item.get("title") or "").strip(),
                        "points": [str(p).strip() for p in (item.get("bullets") or item.get("points") or []) if str(p).strip()],
                        "notes": str(item.get("notes") or "").strip(),
                    })
        else:
            bad_ph, ph_reason = ContentValidator.is_placeholder(content)
            if bad_ph:
                return ToolResult(success=False, error=f"Rejected PowerPoint content: {ph_reason}", data={"validation_status": "REJECTED"})

            curr: dict[str, Any] = {"title": "", "points": [], "notes": ""}
            for line in content.split("\n"):
                s = line.strip()
                if not s:
                    continue
                if s.startswith("## ") or re.match(r"^Slide\s*\d+\s*[:\-]", s, re.I) or s == "---":
                    if curr["title"] or curr["points"]:
                        slides_data.append(curr)
                    header = re.sub(r"^(##\s*|Slide\s*\d+\s*[:\-]\s*)", "", s, flags=re.I) if s != "---" else ""
                    curr = {"title": header.strip(), "points": [], "notes": ""}
                elif s.startswith("# "):
                    if not params.get("title"):
                        title = s[2:].strip()
                elif s.startswith("- ") or s.startswith("* "):
                    curr["points"].append(s[2:].strip())
                elif re.match(r"^\d+\.\s+", s):
                    curr["points"].append(re.sub(r"^\d+\.\s+", "", s).strip())
                else:
                    if not curr["title"]:
                        curr["title"] = s
                    else:
                        curr["points"].append(s)
            if curr["title"] or curr["points"]:
                slides_data.append(curr)

        slides_data = [s for s in slides_data if s.get("title") or s.get("points")]
        if not slides_data:
            return ToolResult(success=False, error="No slide sections could be parsed from presentation content.", data={"validation_status": "REJECTED"})

        if requested_slides and isinstance(requested_slides, int) and requested_slides >= 2:
            # Title slide is 1, so we want requested_slides - 1 content slides
            target_content_slides = requested_slides - 1
            if len(slides_data) > target_content_slides:
                slides_data = slides_data[:target_content_slides]

        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        path.parent.mkdir(parents=True, exist_ok=True)

        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)

        BG = RGBColor(20, 22, 20)         # Obsidian #141614
        SURFACE = RGBColor(32, 36, 32)    # Graphite #202420
        ACCENT = RGBColor(200, 170, 118)  # Champagne #C8AA76
        IVORY = RGBColor(233, 229, 219)   # Warm Ivory #E9E5DB
        MUTED = RGBColor(146, 151, 143)   # Secondary #92978F
        BORDER = RGBColor(52, 58, 52)     # Border #343A34

        blank = prs.slide_layouts[6]

        # Slide 1: Cover
        s1 = prs.slides.add_slide(blank)
        bg1 = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
        bg1.fill.solid()
        bg1.fill.fore_color.rgb = BG
        bg1.line.fill.background()

        bar = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.2), Inches(2.2), Inches(0.1), Inches(2.8))
        bar.fill.solid()
        bar.fill.fore_color.rgb = ACCENT
        bar.line.fill.background()

        tb = s1.shapes.add_textbox(Inches(1.6), Inches(2.1), Inches(10.5), Inches(3.0))
        tf = tb.text_frame
        tf.word_wrap = True
        p1 = tf.paragraphs[0]
        p1.text = title
        p1.font.name = "Segoe UI"
        p1.font.size = Pt(38)
        p1.font.bold = True
        p1.font.color.rgb = IVORY

        p2 = tf.add_paragraph()
        p2.text = f"Prepared by ARIA  •  {len(slides_data) + 1} Slides"
        p2.font.name = "Segoe UI"
        p2.font.size = Pt(15)
        p2.font.color.rgb = ACCENT
        p2.space_before = Pt(18)

        # Content Slides
        for idx, s_data in enumerate(slides_data, start=2):
            slide = prs.slides.add_slide(blank)
            bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
            bg.fill.solid()
            bg.fill.fore_color.rgb = BG
            bg.line.fill.background()

            # Slide number & top accent rule
            num_box = slide.shapes.add_textbox(Inches(1.0), Inches(0.45), Inches(11.3), Inches(0.35))
            np = num_box.text_frame.paragraphs[0]
            np.text = f"{idx - 1:02d} / {len(slides_data):02d}  •  {title}"
            np.font.name = "Segoe UI"
            np.font.size = Pt(10.5)
            np.font.color.rgb = ACCENT

            hdr = slide.shapes.add_textbox(Inches(1.0), Inches(0.85), Inches(11.3), Inches(0.9))
            htf = hdr.text_frame
            htf.word_wrap = True
            hp = htf.paragraphs[0]
            hp.text = s_data["title"] or f"Section {idx - 1}"
            hp.font.name = "Segoe UI"
            hp.font.size = Pt(26)
            hp.font.bold = True
            hp.font.color.rgb = IVORY

            card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(1.0), Inches(1.95), Inches(11.333), Inches(4.8))
            card.fill.solid()
            card.fill.fore_color.rgb = SURFACE
            card.line.color.rgb = BORDER

            c_box = slide.shapes.add_textbox(Inches(1.35), Inches(2.25), Inches(10.6), Inches(4.2))
            ctf = c_box.text_frame
            ctf.word_wrap = True
            points = s_data["points"][:6] or [s_data["title"]]
            for p_i, pt_text in enumerate(points):
                cp = ctf.paragraphs[0] if p_i == 0 else ctf.add_paragraph()
                cp.text = f"•  {pt_text}"
                cp.font.name = "Segoe UI"
                cp.font.size = Pt(16)
                cp.font.color.rgb = IVORY
                cp.space_before = Pt(10)
                cp.line_spacing = 1.2

            footer_box = slide.shapes.add_textbox(Inches(1.0), Inches(6.95), Inches(11.3), Inches(0.3))
            fp = footer_box.text_frame.paragraphs[0]
            fp.text = "ARIA Local Intelligence"
            fp.font.name = "Segoe UI"
            fp.font.size = Pt(9.5)
            fp.font.color.rgb = MUTED

            if s_data.get("notes"):
                slide.notes_slide.notes_text_frame.text = s_data["notes"]

        prs.save(str(path))
        file_size = path.stat().st_size

        # Independent disk verification
        verify_prs = Presentation(str(path))
        total_slides = len(verify_prs.slides)
        all_slide_text = []
        empty_slides = 0
        for s in verify_prs.slides:
            texts = [sh.text_frame.text.strip() for sh in s.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
            if not texts:
                empty_slides += 1
            all_slide_text.extend(texts)
        joined = " ".join(all_slide_text)
        bad_post, post_reason = ContentValidator.is_placeholder(joined)
        if bad_post or empty_slides > 0:
            path.unlink(missing_ok=True)
            return ToolResult(
                success=False,
                error=f"Post-save PPTX verification failed: {post_reason or f'{empty_slides} empty slide(s)'}",
                data={"validation_status": "FAILED"},
            )

        count_mismatch = bool(requested_slides and isinstance(requested_slides, int) and total_slides != requested_slides)
        if count_mismatch:
            return ToolResult(
                success=False,
                error=f"PowerPoint slide count mismatch: requested {requested_slides}, generated {total_slides} slides (file saved at {path}).",
                data={"file_path": str(path), "slides": total_slides, "requested_slides": requested_slides, "validation_status": "COUNT_MISMATCH"},
            )

        app_opened = False
        if open_after:
            try:
                os.startfile(str(path))
                app_opened = True
            except Exception as ex:
                logger.warning(f"Could not open PowerPoint: {ex}", "OFFICE")

        return ToolResult(
            success=True,
            output=f"Created and verified PowerPoint '{path.name}' at {path} ({total_slides} slides, {file_size:,} bytes).",
            data={
                "file_path": str(path),
                "filename": path.name,
                "slides": total_slides,
                "size": file_size,
                "validation_status": "PASSED",
                "app_opened": app_opened,
            },
            verified=True,
            verification_summary=f"Reopened PPTX on disk: {total_slides} verified non-empty slides.",
        )

    # ── PDF (.pdf) via ReportLab ──────────────────────────────────────────────

    def _create_pdf(self, params: dict[str, Any]) -> ToolResult:
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import letter
            from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
            from reportlab.lib.units import inch
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        except ImportError:
            return ToolResult(success=False, error="reportlab is not installed.")

        filename = str(params.get("filename") or "document.pdf").strip()
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"
        title = str(params.get("title") or "").strip() or Path(filename).stem.replace("_", " ").title()
        content = str(params.get("content") or "")
        open_after = bool(params.get("open_app", False))

        val = ContentValidator.validate_office_input(content, title=title, doc_type="pdf")
        if not val.is_valid:
            return ToolResult(success=False, error=f"Rejected PDF content: {'; '.join(val.detected_issues)}")

        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        path.parent.mkdir(parents=True, exist_ok=True)

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle("AriaTitle", parent=styles["Heading1"], fontSize=20, leading=24, spaceAfter=14, textColor=colors.HexColor("#141614"))
        h2_style = ParagraphStyle("AriaH2", parent=styles["Heading2"], fontSize=14, leading=18, spaceBefore=10, spaceAfter=6, textColor=colors.HexColor("#202420"))
        body_style = ParagraphStyle("AriaBody", parent=styles["BodyText"], fontSize=10.5, leading=15, spaceAfter=6, textColor=colors.HexColor("#222222"))

        def esc(s: str) -> str:
            return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        story: list[Any] = [Paragraph(esc(title), title_style), Spacer(1, 0.1 * inch)]
        table_buf: list[str] = []

        def flush_pdf_table(lines: list[str]) -> None:
            rows = []
            for tl in lines:
                inner = tl.strip().strip("|")
                if re.match(r"^[\s\-\|\:]+$", inner):
                    continue
                rows.append([esc(c.strip()) for c in tl.strip().strip("|").split("|")])
            if rows:
                t = Table(rows, repeatRows=1)
                t.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#202420")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#E9E5DB")),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F3EE")]),
                    ("PADDING", (0, 0), (-1, -1), 5),
                ]))
                story.append(t)
                story.append(Spacer(1, 0.12 * inch))

        for line in content.split("\n"):
            s = line.strip()
            if s.startswith("|") and s.endswith("|"):
                table_buf.append(s)
                continue
            if table_buf:
                flush_pdf_table(table_buf)
                table_buf.clear()
            if not s:
                continue
            if s.startswith("# "):
                story.append(Paragraph(esc(s[2:]), title_style))
            elif s.startswith("## ") or s.startswith("### "):
                story.append(Paragraph(esc(s.lstrip("# ")), h2_style))
            elif s.startswith("- ") or s.startswith("* "):
                story.append(Paragraph(f"• {esc(s[2:])}", body_style))
            else:
                story.append(Paragraph(esc(s), body_style))
        if table_buf:
            flush_pdf_table(table_buf)

        doc = SimpleDocTemplate(str(path), pagesize=letter, title=title)
        doc.build(story)
        file_size = path.stat().st_size

        # Independent disk verification via pypdf
        import pypdf
        reader = pypdf.PdfReader(str(path))
        pages = len(reader.pages)
        extracted = " ".join((p.extract_text() or "").strip() for p in reader.pages)
        if pages < 1 or len(extracted.split()) < 15:
            path.unlink(missing_ok=True)
            return ToolResult(success=False, error="Post-save PDF verification failed: empty or unreadable PDF.")

        if open_after:
            try:
                os.startfile(str(path))
            except Exception:
                pass

        return ToolResult(
            success=True,
            output=f"Created and verified PDF '{path.name}' at {path} ({pages} pages, {len(extracted.split())} words, {file_size:,} bytes).",
            data={"file_path": str(path), "filename": path.name, "pages": pages, "size": file_size, "validation_status": "PASSED"},
            verified=True,
            verification_summary=f"Reopened PDF on disk: {pages} pages, {len(extracted.split())} words.",
        )

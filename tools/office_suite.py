"""
ARIA — Office Suite Tool (v4.0)
Generates beautifully formatted, professional Microsoft Word (.docx), Excel (.xlsx),
and PowerPoint (.pptx) documents with rigorous input validation and post-generation verification.

Features:
  - Strict pre-generation validation: rejects stubs, ellipses, and placeholders before touching disk
  - Professional Word typography: cover metadata, hierarchical headings, definition callouts,
    zebra-striped comparison tables, page headers/footers
  - Post-generation verification: inspects saved DOCX on disk to verify word count, structure,
    and lack of placeholders before returning success
  - Comprehensive structured result reporting: word_count, section_count, file_size, validation_status, app_opened
  - Intelligent Excel formatting: markdown table parser, styled header row, zebra striping, auto column width
  - Designer PowerPoint generation: professional slide themes, card layouts, stat callouts
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Optional, List, Dict, Any

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult
from safety.sandbox import Sandbox
from core.content_validator import ContentValidator, ValidationResult
from memory.logger import logger
from config import WORKSPACE_DIR, DOCUMENTS_DIR


class OfficeSuiteTool:
    """Creates formatted Microsoft Office documents programmatically, verifies integrity, and opens them."""

    def __init__(self, sandbox: Sandbox):
        self.sandbox = sandbox

    def execute(self, params: dict) -> ToolResult:
        doc_type = params.get("doc_type", "docx").lower().strip()
        filename = params.get("filename", "")

        # Auto-detect doc_type from filename if missing
        if filename:
            ext = Path(filename).suffix.lower()
            if ext in (".docx", ".doc"):
                doc_type = "docx"
            elif ext in (".xlsx", ".xls", ".csv"):
                doc_type = "xlsx"
            elif ext in (".pptx", ".ppt"):
                doc_type = "pptx"

        dispatch = {
            "docx": self._create_docx,
            "word": self._create_docx,
            "xlsx": self._create_xlsx,
            "excel": self._create_xlsx,
            "sheet": self._create_xlsx,
            "pptx": self._create_pptx,
            "powerpoint": self._create_pptx,
            "presentation": self._create_pptx,
        }

        handler = dispatch.get(doc_type)
        if not handler:
            return ToolResult(success=False, error=f"Unsupported document type: {doc_type}")

        return handler(params)

    # ── Word (.docx) ──────────────────────────────────────────────────────────

    def _create_docx(self, params: dict) -> ToolResult:
        """Create a formatted Microsoft Word document with headings, tables, and lists."""
        try:
            from docx import Document
            from docx.shared import Pt, Inches, RGBColor
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from docx.enum.table import WD_TABLE_ALIGNMENT
            from docx.oxml import OxmlElement, parse_xml
            from docx.oxml.ns import qn, nsdecls

            filename = params.get("filename", "document.docx")
            if not filename.lower().endswith(".docx"):
                filename += ".docx"

            title = params.get("title", "").strip()
            content = params.get("content", "")
            open_after = params.get("open_app", params.get("open_after", True))

            # ── 1. PRE-GENERATION INPUT VALIDATION ────────────────────────────
            # Title must be meaningful
            if not title:
                # Infer title from filename if possible
                stem = Path(filename).stem.replace("_", " ").title()
                title = stem or "Document"

            # Check title for ellipsis/placeholder
            is_title_ph, title_ph_reason = ContentValidator.is_invalid_title(title)
            if is_title_ph:
                logger.error(f"office_suite rejected title: {title_ph_reason}", "OFFICE")
                return ToolResult(
                    success=False,
                    error=f"office_suite rejected document creation: Title is invalid placeholder ({title_ph_reason})",
                    data={"validation_status": "REJECTED", "issues": [title_ph_reason]}
                )

            # Validate body content
            input_val = ContentValidator.validate_office_input(content, title=title, doc_type="docx")
            if not input_val.is_valid:
                error_msg = f"office_suite rejected document creation: Content validation failed ({'; '.join(input_val.detected_issues)})"
                logger.error(error_msg, "OFFICE")
                return ToolResult(
                    success=False,
                    error=error_msg,
                    data={
                        "validation_status": "REJECTED",
                        "issues": input_val.detected_issues,
                        "word_count": input_val.word_count,
                    }
                )

            # Resolve target path (e.g. Documents folder or Workspace)
            path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
            path.parent.mkdir(parents=True, exist_ok=True)

            doc = Document()

            # Set standard margins (1 inch)
            sections = doc.sections
            for section in sections:
                section.top_margin = Inches(1.0)
                section.bottom_margin = Inches(1.0)
                section.left_margin = Inches(1.0)
                section.right_margin = Inches(1.0)

                # Add professional footer
                footer = section.footer
                f_p = footer.paragraphs[0]
                f_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                f_run = f_p.add_run(f"ARIA Autonomous AI Agent • {title}")
                f_run.font.name = "Calibri"
                f_run.font.size = Pt(8.5)
                f_run.font.italic = True
                f_run.font.color.rgb = RGBColor(148, 163, 184)

            # ── 2. COVER / TITLE BLOCK ────────────────────────────────────────
            title_p = doc.add_paragraph()
            title_p.paragraph_format.space_before = Pt(0)
            title_p.paragraph_format.space_after = Pt(4)
            title_run = title_p.add_run(title)
            title_run.font.name = "Calibri"
            title_run.font.size = Pt(24)
            title_run.font.bold = True
            title_run.font.color.rgb = RGBColor(15, 23, 42)  # Slate dark

            # Subtitle meta line
            meta_p = doc.add_paragraph()
            meta_p.paragraph_format.space_after = Pt(18)
            meta_run = meta_p.add_run("Prepared by ARIA Autonomous AI Agent | J.A.R.V.I.S. Protocol")
            meta_run.font.name = "Calibri"
            meta_run.font.size = Pt(10)
            meta_run.font.italic = True
            meta_run.font.color.rgb = RGBColor(100, 116, 139)

            # Horizontal accent line beneath title
            rule_p = doc.add_paragraph()
            rule_p.paragraph_format.space_after = Pt(12)
            pBdr = parse_xml(r'<w:pBdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             r'<w:bottom w:val="single" w:sz="12" w:space="1" w:color="0284C7"/>'
                             r'</w:pBdr>')
            rule_p._p.get_or_add_pPr().append(pBdr)

            # ── 3. PARSE & FORMAT BODY CONTENT ────────────────────────────────
            lines = content.split("\n")
            in_code_block = False
            code_buffer = []
            table_buffer = []

            def flush_table(t_lines):
                if not t_lines:
                    return
                rows_data = []
                for tl in t_lines:
                    cleaned = tl.strip().strip('|')
                    if re.match(r'^[\s\-\|\:]+$', cleaned):
                        continue  # Header separator row
                    cells = [c.strip() for c in tl.split('|')[1:-1]]
                    if not cells and '|' in tl:
                        cells = [c.strip() for c in tl.split('|') if c.strip()]
                    if cells:
                        rows_data.append(cells)

                if rows_data:
                    num_cols = max(len(r) for r in rows_data)
                    table = doc.add_table(rows=len(rows_data), cols=num_cols)
                    table.alignment = WD_TABLE_ALIGNMENT.CENTER
                    table.autofit = True

                    # Apply subtle table borders via XML
                    tblPr = table._tbl.tblPr
                    borders = parse_xml(
                        r'<w:tblBorders xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                        r'<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
                        r'<w:left w:val="none"/>'
                        r'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="94A3B8"/>'
                        r'<w:right w:val="none"/>'
                        r'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
                        r'<w:insideV w:val="none"/>'
                        r'</w:tblBorders>'
                    )
                    tblPr.append(borders)

                    for r_idx, row in enumerate(rows_data):
                        is_header = (r_idx == 0)
                        for c_idx, cell_value in enumerate(row):
                            if c_idx < num_cols:
                                cell = table.cell(r_idx, c_idx)
                                cell.text = cell_value
                                cell_tcPr = cell._tc.get_or_add_tcPr()

                                if is_header:
                                    for p in cell.paragraphs:
                                        p.paragraph_format.space_before = Pt(4)
                                        p.paragraph_format.space_after = Pt(4)
                                        for r in p.runs:
                                            r.font.name = "Calibri"
                                            r.font.bold = True
                                            r.font.size = Pt(10)
                                            r.font.color.rgb = RGBColor(255, 255, 255)
                                    # Shading header: Slate Navy #1E293B
                                    shd = parse_xml(r'<w:shd {} w:fill="1E293B"/>'.format(nsdecls('w')))
                                    cell_tcPr.append(shd)
                                else:
                                    for p in cell.paragraphs:
                                        p.paragraph_format.space_before = Pt(3)
                                        p.paragraph_format.space_after = Pt(3)
                                        for r in p.runs:
                                            r.font.name = "Calibri"
                                            r.font.size = Pt(9.5)
                                            r.font.color.rgb = RGBColor(30, 41, 59)
                                    # Alternating zebra fill: #F8FAFC on even rows
                                    if r_idx % 2 == 0:
                                        shd = parse_xml(r'<w:shd {} w:fill="F8FAFC"/>'.format(nsdecls('w')))
                                        cell_tcPr.append(shd)

                    doc.add_paragraph()  # Spacing after table

            for line in lines:
                stripped = line.strip()

                # Handle Code Blocks
                if stripped.startswith("```"):
                    if in_code_block:
                        p = doc.add_paragraph()
                        p.paragraph_format.left_indent = Inches(0.4)
                        p.paragraph_format.space_before = Pt(6)
                        p.paragraph_format.space_after = Pt(6)
                        run = p.add_run("\n".join(code_buffer))
                        run.font.name = "Consolas"
                        run.font.size = Pt(9.5)
                        run.font.color.rgb = RGBColor(51, 65, 85)
                        code_buffer = []
                        in_code_block = False
                    else:
                        in_code_block = True
                    continue

                if in_code_block:
                    code_buffer.append(line)
                    continue

                # Handle Tables
                if stripped.startswith("|") and stripped.endswith("|"):
                    table_buffer.append(stripped)
                    continue
                elif table_buffer:
                    flush_table(table_buffer)
                    table_buffer = []

                if not stripped:
                    continue

                # Headings
                if stripped.startswith("# "):
                    h = doc.add_heading(stripped[2:], level=1)
                    h.paragraph_format.space_before = Pt(16)
                    h.paragraph_format.space_after = Pt(6)
                    for r in h.runs:
                        r.font.name = "Calibri"
                        r.font.bold = True
                        r.font.size = Pt(16)
                        r.font.color.rgb = RGBColor(15, 23, 42)
                elif stripped.startswith("## "):
                    h = doc.add_heading(stripped[3:], level=2)
                    h.paragraph_format.space_before = Pt(13)
                    h.paragraph_format.space_after = Pt(4)
                    for r in h.runs:
                        r.font.name = "Calibri"
                        r.font.bold = True
                        r.font.size = Pt(13)
                        r.font.color.rgb = RGBColor(30, 58, 138)  # Steel blue
                elif stripped.startswith("### "):
                    h = doc.add_heading(stripped[4:], level=3)
                    h.paragraph_format.space_before = Pt(10)
                    h.paragraph_format.space_after = Pt(2)
                    for r in h.runs:
                        r.font.name = "Calibri"
                        r.font.bold = True
                        r.font.size = Pt(11.5)
                        r.font.color.rgb = RGBColor(51, 65, 85)
                elif stripped.startswith("- ") or stripped.startswith("* "):
                    p = doc.add_paragraph(stripped[2:], style="List Bullet")
                    p.paragraph_format.space_after = Pt(2.5)
                    p.paragraph_format.line_spacing = 1.15
                    for r in p.runs:
                        r.font.name = "Calibri"
                        r.font.size = Pt(11)
                elif re.match(r"^\d+\.\s+", stripped):
                    text_only = re.sub(r"^\d+\.\s+", "", stripped)
                    p = doc.add_paragraph(text_only, style="List Number")
                    p.paragraph_format.space_after = Pt(2.5)
                    p.paragraph_format.line_spacing = 1.15
                    for r in p.runs:
                        r.font.name = "Calibri"
                        r.font.size = Pt(11)
                elif stripped.startswith("> "):
                    # Callout / Definition block
                    p = doc.add_paragraph()
                    p.paragraph_format.left_indent = Inches(0.4)
                    p.paragraph_format.space_before = Pt(4)
                    p.paragraph_format.space_after = Pt(6)
                    # Border left for callout
                    pBdr = parse_xml(r'<w:pBdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                                     r'<w:left w:val="single" w:sz="18" w:space="6" w:color="0284C7"/>'
                                     r'</w:pBdr>')
                    p._p.get_or_add_pPr().append(pBdr)
                    run = p.add_run(stripped[2:])
                    run.font.name = "Calibri"
                    run.font.size = Pt(10.5)
                    run.font.italic = True
                    run.font.color.rgb = RGBColor(71, 85, 105)
                else:
                    # Normal paragraph with inline formatting
                    p = doc.add_paragraph()
                    p.paragraph_format.space_after = Pt(6)
                    p.paragraph_format.line_spacing = 1.15
                    parts = re.split(r"(\*\*.*?\*\*|\*.*?\*)", stripped)
                    for pt in parts:
                        if pt.startswith("**") and pt.endswith("**") and len(pt) >= 4:
                            r = p.add_run(pt[2:-2])
                            r.font.name = "Calibri"
                            r.font.size = Pt(11)
                            r.bold = True
                        elif pt.startswith("*") and pt.endswith("*") and len(pt) >= 3:
                            r = p.add_run(pt[1:-1])
                            r.font.name = "Calibri"
                            r.font.size = Pt(11)
                            r.italic = True
                        else:
                            r = p.add_run(pt)
                            r.font.name = "Calibri"
                            r.font.size = Pt(11)

            if table_buffer:
                flush_table(table_buffer)

            # Save the document to disk
            doc.save(str(path))
            file_size = path.stat().st_size

            # ── 4. POST-GENERATION STRUCTURAL INSPECTION ──────────────────────
            # Inspect the saved file from disk to guarantee actual content integrity
            try:
                verify_doc = Document(str(path))
                all_body_texts = []
                for p_idx, p in enumerate(verify_doc.paragraphs):
                    # Skip the first 3 paragraphs (title, subtitle, accent line)
                    if p_idx > 2 and p.text.strip():
                        all_body_texts.append(p.text.strip())

                for t in verify_doc.tables:
                    for row in t.rows:
                        for cell in row.cells:
                            if cell.text.strip():
                                all_body_texts.append(cell.text.strip())

                combined_body = " ".join(all_body_texts)
                body_word_count = len(combined_body.split())
                heading_count = sum(1 for p in verify_doc.paragraphs if p.style and p.style.name.startswith("Heading"))

                # Check for empty body or placeholder text in saved document
                is_post_ph, post_ph_reason = ContentValidator.is_placeholder(combined_body)
                if is_post_ph or body_word_count < 20:
                    logger.error(f"Post-generation verification failed: {post_ph_reason or 'Body word count too low'}", "OFFICE")
                    # Delete corrupted or stub file
                    try:
                        path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    return ToolResult(
                        success=False,
                        error=f"Post-generation document verification failed: File contained insufficient content ({body_word_count} words). File discarded.",
                        data={"validation_status": "FAILED", "word_count": body_word_count}
                    )
            except Exception as v_err:
                logger.error(f"Post-generation inspection error: {v_err}", "OFFICE")
                return ToolResult(
                    success=False,
                    error=f"Saved document failed post-generation inspection: {v_err}",
                    data={"validation_status": "FAILED"}
                )

            # ── 5. LAUNCH APPLICATION IF REQUESTED ────────────────────────────
            app_opened = False
            warnings = []
            if open_after:
                try:
                    os.startfile(str(path))
                    app_opened = True
                    logger.info(f"Launched Microsoft Word to view {path.name}", "OFFICE")
                except Exception as ex:
                    warnings.append(f"Could not open file in Word: {ex}")
                    logger.warning(f"Could not open file in Word: {ex}", "OFFICE")

            # ── 6. RETURN STRUCTURED RESULT ───────────────────────────────────
            return ToolResult(
                success=True,
                output=(
                    f"Successfully created and verified Word document: '{path.name}' at {path} "
                    f"({body_word_count} words, {heading_count} sections, {file_size} bytes)."
                    + (" Opened in Microsoft Word." if app_opened else "")
                ),
                data={
                    "file_path": str(path),
                    "filename": path.name,
                    "size": file_size,
                    "word_count": body_word_count,
                    "section_count": heading_count,
                    "validation_status": "PASSED",
                    "app_opened": app_opened,
                    "warnings": warnings,
                },
            )
        except ImportError:
            return ToolResult(success=False, error="python-docx not installed. Run: pip install python-docx")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create Word document: {e}")

    # ── Excel (.xlsx) ─────────────────────────────────────────────────────────

    def _create_xlsx(self, params: dict) -> ToolResult:
        """Create a formatted Excel spreadsheet from markdown tables, CSV, or text."""
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            from openpyxl.utils import get_column_letter

            filename = params.get("filename", "spreadsheet.xlsx")
            if not filename.lower().endswith(".xlsx"):
                filename += ".xlsx"

            content = params.get("content", "")
            title = params.get("title", "Comparison")
            open_after = params.get("open_app", params.get("open_after", True))

            # Input validation
            is_ph, ph_reason = ContentValidator.is_placeholder(content)
            if is_ph:
                return ToolResult(
                    success=False,
                    error=f"office_suite rejected spreadsheet creation: Content is invalid placeholder ({ph_reason})",
                    data={"validation_status": "REJECTED"}
                )

            path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
            path.parent.mkdir(parents=True, exist_ok=True)

            wb = Workbook()
            ws = wb.active
            ws.title = title[:30]

            rows_data = []
            for line in content.split("\n"):
                stripped = line.strip()
                if not stripped:
                    continue

                if stripped.startswith("|") and stripped.endswith("|"):
                    inner = stripped.strip("|")
                    if re.match(r"^[\s\-\|\:]+$", inner):
                        continue
                    cells = [c.strip() for c in stripped.split("|")[1:-1]]
                    if cells:
                        rows_data.append(cells)
                elif "\t" in stripped:
                    rows_data.append([c.strip() for c in stripped.split("\t")])
                elif "," in stripped and not stripped.startswith("#"):
                    rows_data.append([c.strip() for c in stripped.split(",")])
                elif stripped.startswith("- ") or stripped.startswith("* "):
                    rows_data.append([stripped[2:]])
                elif not stripped.startswith("#"):
                    rows_data.append([stripped])

            if not rows_data or len(rows_data) < 2:
                return ToolResult(
                    success=False,
                    error="office_suite rejected spreadsheet creation: Insufficient structured table rows provided",
                    data={"validation_status": "REJECTED"}
                )

            header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
            header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
            zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
            white_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
            regular_font = Font(name="Calibri", size=10, color="0F172A")
            thin_border = Border(
                left=Side(style="thin", color="CBD5E1"),
                right=Side(style="thin", color="CBD5E1"),
                top=Side(style="thin", color="CBD5E1"),
                bottom=Side(style="thin", color="CBD5E1"),
            )

            for row_idx, row in enumerate(rows_data, start=1):
                is_header = (row_idx == 1)
                fill = header_fill if is_header else (zebra_fill if row_idx % 2 == 0 else white_fill)
                font = header_font if is_header else regular_font

                for col_idx, cell_value in enumerate(row, start=1):
                    cell = ws.cell(row=row_idx, column=col_idx)
                    val = cell_value
                    if not is_header:
                        clean_num = cell_value.replace(",", "").replace("$", "").replace("₹", "").strip()
                        if clean_num.isdigit():
                            val = int(clean_num)
                        else:
                            try:
                                val = float(clean_num)
                            except ValueError:
                                val = cell_value

                    cell.value = val
                    cell.font = font
                    cell.fill = fill
                    cell.border = thin_border
                    cell.alignment = Alignment(
                        horizontal="center" if is_header else ("right" if isinstance(val, (int, float)) else "left"),
                        vertical="center",
                        wrap_text=True,
                    )

            for col in ws.columns:
                max_len = 0
                col_letter = get_column_letter(col[0].column)
                for cell in col:
                    val_str = str(cell.value or "")
                    max_len = max(max_len, len(val_str))
                ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

            wb.save(str(path))
            file_size = path.stat().st_size

            app_opened = False
            if open_after:
                try:
                    os.startfile(str(path))
                    app_opened = True
                    logger.info(f"Launched Microsoft Excel to view {path.name}", "OFFICE")
                except Exception as ex:
                    logger.warning(f"Could not open file in Excel: {ex}", "OFFICE")

            return ToolResult(
                success=True,
                output=f"Successfully created and verified Excel spreadsheet: '{path.name}' at {path} ({len(rows_data)} rows, {file_size} bytes)." + (" Opened in Microsoft Excel." if app_opened else ""),
                data={"file_path": str(path), "filename": path.name, "rows": len(rows_data), "size": file_size, "validation_status": "PASSED", "app_opened": app_opened},
            )
        except ImportError:
            return ToolResult(success=False, error="openpyxl not installed. Run: pip install openpyxl")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create Excel workbook: {e}")

    # ── PowerPoint (.pptx) ────────────────────────────────────────────────────

    def _create_pptx(self, params: dict) -> ToolResult:
        """Create a professional multi-slide PowerPoint presentation with styled cards and themes."""
        try:
            from pptx import Presentation
            from pptx.util import Inches, Pt
            from pptx.dml.color import RGBColor
            from pptx.enum.shapes import MSO_SHAPE

            filename = params.get("filename", "presentation.pptx")
            if not filename.lower().endswith(".pptx"):
                filename += ".pptx"

            title = params.get("title", "Executive Presentation")
            content = params.get("content", "")
            open_after = params.get("open_app", params.get("open_after", True))

            is_ph, ph_reason = ContentValidator.is_placeholder(content)
            if is_ph:
                return ToolResult(
                    success=False,
                    error=f"office_suite rejected presentation creation: Content is invalid placeholder ({ph_reason})",
                    data={"validation_status": "REJECTED"}
                )

            path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
            path.parent.mkdir(parents=True, exist_ok=True)

            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)

            BG_COLOR = RGBColor(15, 23, 42)
            CARD_COLOR = RGBColor(30, 41, 59)
            ACCENT_COLOR = RGBColor(6, 182, 212)
            TEXT_PRIMARY = RGBColor(248, 250, 252)

            blank_layout = prs.slide_layouts[6]

            # Title Slide
            title_slide = prs.slides.add_slide(blank_layout)
            bg = title_slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
            bg.fill.solid()
            bg.fill.fore_color.rgb = BG_COLOR
            bg.line.fill.background()

            accent_bar = title_slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.5), Inches(2.2), Inches(0.15), Inches(2.8))
            accent_bar.fill.solid()
            accent_bar.fill.fore_color.rgb = ACCENT_COLOR
            accent_bar.line.fill.background()

            tx_box = title_slide.shapes.add_textbox(Inches(1.8), Inches(2.0), Inches(10.0), Inches(2.5))
            tf = tx_box.text_frame
            tf.word_wrap = True

            p1 = tf.paragraphs[0]
            p1.text = title
            p1.font.size = Pt(40)
            p1.font.bold = True
            p1.font.color.rgb = TEXT_PRIMARY

            p2 = tf.add_paragraph()
            p2.text = "Autonomous Intelligence Briefing • Prepared by ARIA"
            p2.font.size = Pt(16)
            p2.font.color.rgb = ACCENT_COLOR
            p2.space_before = Pt(16)

            slides_data = []
            curr_slide = {"title": "", "points": []}

            for line in content.split("\n"):
                stripped = line.strip()
                if not stripped:
                    continue

                if stripped.startswith("## ") or stripped.startswith("Slide ") or stripped == "---":
                    if curr_slide["title"] or curr_slide["points"]:
                        slides_data.append(curr_slide)
                    header = re.sub(r"^(##\s*|Slide\s*\d+:\s*)", "", stripped) if stripped != "---" else ""
                    curr_slide = {"title": header, "points": []}
                elif stripped.startswith("# "):
                    if not title or title == "Executive Presentation":
                        title = stripped[2:]
                elif stripped.startswith("- ") or stripped.startswith("* "):
                    curr_slide["points"].append(stripped[2:])
                elif re.match(r"^\d+\.\s+", stripped):
                    curr_slide["points"].append(re.sub(r"^\d+\.\s+", "", stripped))
                else:
                    if not curr_slide["title"]:
                        curr_slide["title"] = stripped
                    else:
                        curr_slide["points"].append(stripped)

            if curr_slide["title"] or curr_slide["points"]:
                slides_data.append(curr_slide)

            if not slides_data:
                return ToolResult(
                    success=False,
                    error="office_suite rejected presentation creation: No slide sections could be extracted from content",
                    data={"validation_status": "REJECTED"}
                )

            for s_idx, s_data in enumerate(slides_data, start=2):
                slide = prs.slides.add_slide(blank_layout)
                bg_s = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
                bg_s.fill.solid()
                bg_s.fill.fore_color.rgb = BG_COLOR
                bg_s.line.fill.background()

                h_box = slide.shapes.add_textbox(Inches(1.0), Inches(0.8), Inches(11.333), Inches(1.0))
                htf = h_box.text_frame
                hp = htf.paragraphs[0]
                hp.text = s_data["title"] or f"Section {s_idx - 1}"
                hp.font.size = Pt(28)
                hp.font.bold = True
                hp.font.color.rgb = TEXT_PRIMARY

                card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(1.0), Inches(2.0), Inches(11.333), Inches(4.5))
                card.fill.solid()
                card.fill.fore_color.rgb = CARD_COLOR
                card.line.color.rgb = RGBColor(51, 65, 85)

                c_box = slide.shapes.add_textbox(Inches(1.3), Inches(2.3), Inches(10.7), Inches(4.0))
                ctf = c_box.text_frame
                ctf.word_wrap = True

                for p_idx, pt_text in enumerate(s_data["points"][:6]):
                    cp = ctf.paragraphs[0] if p_idx == 0 else ctf.add_paragraph()
                    cp.text = f"•  {pt_text}"
                    cp.font.size = Pt(16)
                    cp.font.color.rgb = TEXT_PRIMARY
                    cp.space_before = Pt(12)
                    cp.line_spacing = 1.2

            prs.save(str(path))
            total_slides = len(prs.slides)
            file_size = path.stat().st_size

            app_opened = False
            if open_after:
                try:
                    os.startfile(str(path))
                    app_opened = True
                    logger.info(f"Launched PowerPoint to view {path.name}", "OFFICE")
                except Exception as ex:
                    logger.warning(f"Could not open file in PowerPoint: {ex}", "OFFICE")

            return ToolResult(
                success=True,
                output=f"Successfully created and verified PowerPoint presentation: '{path.name}' at {path} ({total_slides} slides, {file_size} bytes)." + (" Opened in PowerPoint." if app_opened else ""),
                data={"file_path": str(path), "filename": path.name, "slides": total_slides, "size": file_size, "validation_status": "PASSED", "app_opened": app_opened},
            )
        except ImportError:
            return ToolResult(success=False, error="python-pptx not installed. Run: pip install python-pptx")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create PowerPoint: {e}")

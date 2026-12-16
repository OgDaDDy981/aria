"""
ARIA — Office & Document Generation Suite (v5.1)
Deterministically renders StructuredDocument / Markdown / tabular data into:
  - Word (.docx) via python-docx (create, append existing, or edit active Word via COM)
  - Excel (.xlsx) via openpyxl (formulas + BarChart/LineChart/PieChart + styling)
  - PowerPoint (.pptx) via python-pptx (exact requested slide count, editorial styling)
  - PDF (.pdf) via ReportLab (headings, formatted prose, code blocks, tables)
Every output is reopened from disk after saving to verify structure, integrity,
and absence of placeholders/ellipses before returning success.
"""

from __future__ import annotations

import json
import os
import re
import time
import winreg
from pathlib import Path
from typing import Any

from config import DOCUMENTS_DIR
from core.content_validator import ContentValidator
from core.document_schema import (
    DocumentBlock,
    StructuredDocument,
    parse_markdown_to_structured_doc,
    strip_inline_markdown,
)
from memory.logger import logger
from safety.security import Sandbox, SideEffectCategory
from tools.registry import ToolResult
from tools.window_patterns import find_window_by_pattern, force_activate_window


class OfficeSuiteTool:
    DESCRIPTION = "Create or edit Word (.docx), Excel (.xlsx), PowerPoint (.pptx), and PDF (.pdf) files."
    CAPABILITIES = ["create_docx", "append_docx", "edit_active_word", "create_xlsx", "create_pptx", "create_pdf"]
    SIDE_EFFECTS = "writes_document_files"
    VERIFICATION_CAPABILITIES = ["reopen_from_disk", "word_count", "table_count", "slide_count", "excel_formulas_and_charts"]
    SAFE_TO_RETRY = False
    ACTION_SPECS = {
        "create": {"summary": "Create Office/PDF artifact", "required_params": ["doc_type", "filename"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_write", "risk_level": "medium", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "append": {"summary": "Append content to existing Word document", "required_params": ["doc_type", "filename"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_modify", "risk_level": "medium", "permission_level": "ask", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "modify_slide": {"summary": "Modify a specific slide in an existing PowerPoint presentation", "required_params": ["doc_type", "filename"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_modify", "risk_level": "medium", "permission_level": "ask", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "modify_section": {"summary": "Modify a named section inside an existing Word document", "required_params": ["doc_type", "filename"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_modify", "risk_level": "medium", "permission_level": "ask", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "edit_active_word": {"summary": "Edit currently open Word document via COM", "required_params": ["content"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "active_document_modify", "risk_level": "medium", "permission_level": "ask", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
    }
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["doc_type", "filename"],
        "properties": {
            "doc_type": {"type": "string", "enum": ["docx", "xlsx", "pptx", "pdf"]},
            "filename": {"type": "string", "description": "Output file path."},
            "mode": {"type": "string", "enum": ["create", "append", "modify_slide", "modify_section", "edit_active_word"]},
            "title": {"type": "string"},
            "content": {"type": "string", "description": "Full Markdown/table/slide content (no placeholders)."},
            "theme": {"type": "string", "description": "Studio theme preset name."},
            "template_path": {"type": "string", "description": "Optional .pptx/.docx/.pdf template file path."},
            "template_name": {"type": "string", "description": "Saved Template Library name or ID."},
            "template_vars": {"type": "object", "description": "Tag or AcroForm field key/value replacements."},
            "section_title": {"type": "string", "description": "Target heading for mode=modify_section."},
            "font_family": {"type": "string"},
            "font_size_pt": {"type": "number"},
            "pdf_engine": {"type": "string", "enum": ["studio", "reportlab"]},
            "slide_count": {"type": "integer", "description": "Exact slide count for pptx."},
            "slide_number": {"type": "integer", "description": "1-based slide index for modify_slide."},
            "image_queries": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Free web photo queries for non-diagram covers/photos.",
            },
            "images": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "title": {"type": "string"},
                        "caption": {"type": "string"},
                    },
                },
                "description": "Validated rendered image files to embed.",
            },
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
            },
            "rows": {"type": "array", "items": {"type": "array"}, "description": "2D array of rows for Excel."},
            "chart": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["bar", "pie", "line"]},
                    "title": {"type": "string"},
                    "cat_col": {"type": "integer"},
                    "data_col": {"type": "integer"},
                    "max_row": {"type": "integer"},
                },
            },
            "open_app": {"type": "boolean"},
        },
    }

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox

    def _collect_valid_images(self, raw_images: Any) -> list[dict[str, Any]]:
        """Validate local image paths through sandbox rules before embedding into documents."""
        if not isinstance(raw_images, list):
            return []
        valid: list[dict[str, Any]] = []
        for item in raw_images[:6]:
            if not isinstance(item, dict):
                continue
            raw_p = str(item.get("path") or "").strip()
            if not raw_p:
                continue
            p = Path(raw_p)
            if not p.is_absolute():
                p = self.sandbox.resolve_safe_path(raw_p, default_dir=DOCUMENTS_DIR)
            ok, _ = self.sandbox.validate_path(str(p), "read")
            if not ok or not p.is_file() or p.stat().st_size <= 0:
                continue
            try:
                from PIL import Image as PILImage

                with PILImage.open(p) as im:
                    w, h = im.size
                if w <= 0 or h <= 0:
                    continue
            except Exception:
                continue
            valid.append({
                "path": str(p),
                "width": w,
                "height": h,
                "title": str(item.get("title") or p.stem)[:90],
                "caption": str(item.get("caption") or item.get("title") or "")[:160],
                "slide_number": int(item.get("slide_number") or 0),
            })
        return valid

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
            "docx": self._handle_docx,
            "word": self._handle_docx,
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

    # ── Open Desktop Helper & Verification ────────────────────────────────────

    @staticmethod
    def _find_office_exe(exe_name: str) -> str | None:
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}") as k:
                    val = winreg.QueryValue(k, None)
                    if val and os.path.exists(val):
                        return val
            except OSError:
                continue
        return None

    @staticmethod
    def _open_file_and_verify(path: Path, app_pattern: str) -> tuple[bool, str]:
        try:
            os.startfile(str(path))
        except Exception as ex:
            logger.warning(f"os.startfile failed for {path.name}: {ex}", "OFFICE")
            return False, ""

        deadline = time.time() + 4.5
        while time.time() < deadline:
            w = find_window_by_pattern(app_pattern)
            if w:
                force_activate_window(w)
                return True, w.title
            time.sleep(0.3)
        return True, ""

    def _resolve_template_context(self, params: dict[str, Any], doc_type: str) -> tuple[Path | None, dict[str, Any] | None]:
        """Resolve uploaded template path or SQLite Template Library record + compiled blueprint."""
        from core.template_intel import compile_template_blueprint

        tpl_path_raw = str(params.get("template_path") or "").strip()
        tpl_id_or_name = str(params.get("template_id") or params.get("template_name") or "").strip()
        if not tpl_path_raw and tpl_id_or_name:
            try:
                from memory.database import db
                rec = db.get_template_by_name(tpl_id_or_name, doc_type=doc_type)
                if rec:
                    rec_p = Path(str(rec.get("file_path") or ""))
                    if rec_p.is_file():
                        return rec_p, dict(rec.get("blueprint") or {}) or compile_template_blueprint(rec_p)
            except Exception:
                pass
        if tpl_path_raw:
            p = Path(tpl_path_raw)
            if not p.is_absolute():
                p = self.sandbox.resolve_safe_path(tpl_path_raw, default_dir=DOCUMENTS_DIR)
            ok, _ = self.sandbox.validate_path(str(p), "read")
            if ok and p.is_file():
                try:
                    return p, compile_template_blueprint(p)
                except Exception as e:
                    logger.warning(f"Template blueprint inspection skipped for {p.name}: {e}", "OFFICE")
        return None, None

    def _resolve_images_with_web_fallback(
        self,
        params: dict[str, Any],
        target_w: int = 1200,
        target_h: int = 800,
        *,
        slide_count: int = 0,
    ) -> list[dict[str, Any]]:
        """Collect validated local diagrams plus free web photos filtered through quality gate."""
        valid = self._collect_valid_images(params.get("images"))
        used_slides = {int(im.get("slide_number") or 0) for im in valid if int(im.get("slide_number") or 0) >= 2}
        queries = params.get("image_queries") or []
        if isinstance(queries, str) and queries.strip():
            queries = [queries.strip()]
        if isinstance(queries, list) and queries:
            try:
                from tools.web_images import fetch_web_images, should_use_vector_diagram
                next_slide = 2
                for q in queries[:3]:
                    q_str = str(q or "").strip()
                    if not q_str or should_use_vector_diagram(q_str):
                        continue
                    fetched = fetch_web_images(q_str, count=1, target_width=target_w, target_height=target_h)
                    for f_im in fetched:
                        f_im["_temp_web_path"] = f_im.get("path", "")
                        if slide_count >= 2:
                            while next_slide in used_slides and next_slide <= slide_count + 1:
                                next_slide += 1
                            if next_slide <= slide_count + 1:
                                f_im["slide_number"] = next_slide
                                used_slides.add(next_slide)
                                next_slide += 1
                        valid.append(f_im)
            except Exception as e:
                logger.debug(f"Web photo enrichment skipped: {e}", "OFFICE")
        return valid

    @staticmethod
    def _cleanup_temp_web_images(images: list[dict[str, Any]]) -> None:
        for im in images or []:
            tp = str(im.get("_temp_web_path") or "").strip()
            if tp:
                try:
                    Path(tp).unlink(missing_ok=True)
                except Exception:
                    pass

    # ── Word (.docx) Create / Append / Modify Section / Active COM Edit ───────

    def _handle_docx(self, params: dict[str, Any]) -> ToolResult:
        mode = str(params.get("mode") or "create").lower().strip()
        if mode == "edit_active_word":
            return self._edit_active_word_com(params)
        if mode == "modify_section":
            return self._modify_docx_section_tool(params)
        return self._create_or_append_docx(params, append=(mode == "append"))

    def _modify_docx_section_tool(self, params: dict[str, Any]) -> ToolResult:
        from docx import Document
        from core.office_templates import modify_docx_section
        from safety.rollback import snapshot_before_overwrite

        filename = str(params.get("filename") or "document.docx").strip()
        if not filename.lower().endswith(".docx"):
            filename += ".docx"
        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        if not path.is_file():
            return ToolResult(success=False, error=f"Word document '{path.name}' not found.")
        sec_title = str(params.get("section_title") or params.get("target_section") or "").strip()
        if not sec_title:
            return ToolResult(success=False, error="section_title is required for mode=modify_section.")
        new_content = str(params.get("content") or "")
        new_heading = str(params.get("title") or "").strip()

        snapshot_before_overwrite(path, op_type="modify_section", detail=f"Modified section '{sec_title}' in {path.name}")
        ok, msg = modify_docx_section(path, sec_title, new_content, new_heading=new_heading)
        if not ok:
            return ToolResult(success=False, error=msg)
        verify_doc = Document(str(path))
        wc = sum(len((p.text or "").split()) for p in verify_doc.paragraphs)
        return ToolResult(
            success=True,
            output=f"{msg} ({wc} total words verified on disk).",
            data={"file_path": str(path), "filename": path.name, "word_count": wc, "section_modified": sec_title, "source_role": "modified_artifact"},
            verified=True,
            verification_summary=f"Reopened DOCX and verified updated section '{sec_title}'.",
            source_role="modified_artifact",
        )

    @staticmethod
    def _add_inline_runs(paragraph: Any, text: str, base_size_pt: float = 10.5, base_color: Any = None, bold_default: bool = False) -> None:
        from docx.shared import Pt, RGBColor
        color = base_color or RGBColor(32, 36, 32)
        parts = re.split(r"(\*\*[^*\n]+?\*\*|\*[^*\n]+?\*|`[^`\n]+?`)", str(text or ""))
        for pt in parts:
            if not pt:
                continue
            if pt.startswith("**") and pt.endswith("**") and len(pt) >= 5:
                r = paragraph.add_run(pt[2:-2])
                r.bold = True
                r.font.name = "Segoe UI"
            elif pt.startswith("*") and pt.endswith("*") and len(pt) >= 3:
                r = paragraph.add_run(pt[1:-1])
                r.italic = True
                r.bold = bold_default
                r.font.name = "Segoe UI"
            elif pt.startswith("`") and pt.endswith("`") and len(pt) >= 3:
                r = paragraph.add_run(pt[1:-1])
                r.font.name = "Consolas"
                r.bold = bold_default
            else:
                r = paragraph.add_run(pt)
                r.font.name = "Segoe UI"
                r.bold = bold_default
            r.font.size = Pt(base_size_pt)
            r.font.color.rgb = color

    def _render_structured_to_docx(self, doc: Any, sdoc: StructuredDocument, include_title: bool = True, theme_name: str = "university_technical_report", design_dna: dict[str, Any] | None = None) -> None:
        from docx.enum.table import WD_TABLE_ALIGNMENT
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls
        from docx.shared import Inches, Pt, RGBColor
        from core.template_intel import get_designer_theme, hex_to_rgb_tuple

        th = get_designer_theme(theme_name)
        dna = design_dna or {}
        accent_hex = str(dna.get("accent_hex") or th.get("pdf_accent_hex") or th.get("accent_hex") or "#2F5D46").lstrip("#")
        accent_rgb = RGBColor(*hex_to_rgb_tuple(accent_hex, (47, 93, 70)))
        h_font = str(dna.get("heading_font") or th.get("heading_font") or "Segoe UI")
        b_font = str(dna.get("body_font") or th.get("body_font") or "Segoe UI")

        if include_title:
            tp = doc.add_paragraph()
            tp.paragraph_format.space_after = Pt(4)
            tr = tp.add_run(sdoc.title)
            tr.font.name = h_font
            tr.font.size = Pt(22)
            tr.font.bold = True
            tr.font.color.rgb = RGBColor(20, 22, 20)

            rule = doc.add_paragraph()
            rule.paragraph_format.space_after = Pt(12)
            rule._p.get_or_add_pPr().append(
                parse_xml(
                    f'<w:pBdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    f'<w:bottom w:val="single" w:sz="12" w:space="1" w:color="{accent_hex[:6]}"/>'
                    f"</w:pBdr>"
                )
            )

        for sec in sdoc.sections:
            if sec.heading:
                lvl = max(1, min(sec.level, 4))
                h = doc.add_heading("", level=lvl)
                color_map = {
                    1: RGBColor(20, 22, 20),
                    2: RGBColor(44, 52, 44),
                    3: RGBColor(70, 78, 70),
                    4: RGBColor(85, 92, 85),
                }
                size_map = {1: 16.0, 2: 13.5, 3: 11.5, 4: 10.5}
                self._add_inline_runs(
                    h,
                    sec.heading,
                    base_size_pt=size_map.get(lvl, 13.0),
                    base_color=color_map.get(lvl, RGBColor(44, 52, 44)),
                    bold_default=True,
                )

            for blk in sec.blocks:
                if blk.kind == "paragraph":
                    p = doc.add_paragraph()
                    p.paragraph_format.space_after = Pt(5)
                    p.paragraph_format.line_spacing = 1.15
                    self._add_inline_runs(p, blk.text, base_size_pt=10.5)

                elif blk.kind == "bullet_list":
                    for item in blk.items:
                        p = doc.add_paragraph(style="List Bullet")
                        p.paragraph_format.space_after = Pt(3)
                        self._add_inline_runs(p, item, base_size_pt=10.5)

                elif blk.kind == "numbered_list":
                    for item in blk.items:
                        p = doc.add_paragraph(style="List Number")
                        p.paragraph_format.space_after = Pt(3)
                        self._add_inline_runs(p, item, base_size_pt=10.5)

                elif blk.kind == "callout":
                    p = doc.add_paragraph()
                    p.paragraph_format.left_indent = Inches(0.35)
                    p.paragraph_format.space_before = Pt(4)
                    p.paragraph_format.space_after = Pt(6)
                    p._p.get_or_add_pPr().append(
                        parse_xml(
                            '<w:pBdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                            '<w:left w:val="single" w:sz="16" w:space="6" w:color="C8AA76"/>'
                            "</w:pBdr>"
                        )
                    )
                    self._add_inline_runs(p, blk.text, base_size_pt=10.0, base_color=RGBColor(55, 60, 55))

                elif blk.kind == "code_block":
                    cp = doc.add_paragraph()
                    cp.paragraph_format.left_indent = Inches(0.3)
                    cp.paragraph_format.space_before = Pt(4)
                    cp.paragraph_format.space_after = Pt(6)
                    cp._p.get_or_add_pPr().append(
                        parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:fill="F4F1EA"/>')
                    )
                    r = cp.add_run(blk.text)
                    r.font.name = "Consolas"
                    r.font.size = Pt(9.5)
                    r.font.color.rgb = RGBColor(32, 36, 32)

                elif blk.kind == "math_block":
                    mp = doc.add_paragraph()
                    mp.paragraph_format.left_indent = Inches(0.4)
                    mp.paragraph_format.space_before = Pt(4)
                    mp.paragraph_format.space_after = Pt(6)
                    mr = mp.add_run(blk.text)
                    mr.font.name = "Cambria Math"
                    mr.font.size = Pt(11)
                    mr.font.italic = True
                    mr.font.color.rgb = RGBColor(24, 28, 24)

                elif blk.kind == "divider":
                    dp = doc.add_paragraph()
                    dp.paragraph_format.space_before = Pt(4)
                    dp.paragraph_format.space_after = Pt(6)
                    dp._p.get_or_add_pPr().append(
                        parse_xml(
                            '<w:pBdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                            '<w:bottom w:val="single" w:sz="6" w:space="1" w:color="D6D0C4"/>'
                            "</w:pBdr>"
                        )
                    )

                elif blk.kind == "table" and blk.rows:
                    ncols = max(len(r) for r in blk.rows)
                    tbl = doc.add_table(rows=len(blk.rows), cols=ncols)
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
                    for r_i, row in enumerate(blk.rows):
                        is_hdr = r_i == 0
                        for c_i in range(ncols):
                            val_txt = row[c_i] if c_i < len(row) else ""
                            cell = tbl.cell(r_i, c_i)
                            cell.text = ""
                            cp = cell.paragraphs[0]
                            cp.paragraph_format.space_before = Pt(3)
                            cp.paragraph_format.space_after = Pt(3)
                            self._add_inline_runs(
                                cp,
                                val_txt,
                                base_size_pt=9.5,
                                base_color=RGBColor(233, 229, 219) if is_hdr else RGBColor(32, 36, 32),
                                bold_default=is_hdr,
                            )
                            tcPr = cell._tc.get_or_add_tcPr()
                            if is_hdr:
                                tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="202420"/>'))
                            elif r_i % 2 == 0:
                                tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="F5F3EE"/>'))
                    doc.add_paragraph()

    def _create_or_append_docx(self, params: dict[str, Any], append: bool = False) -> ToolResult:
        try:
            from docx import Document
            from docx.enum.text import WD_ALIGN_PARAGRAPH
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

        tpl_path, tpl_bp = self._resolve_template_context(params, "docx")
        tpl_vars = params.get("template_vars") if isinstance(params.get("template_vars"), dict) else {}
        has_rich_tags = bool(tpl_path and tpl_vars)
        if not has_rich_tags:
            val = ContentValidator.validate_office_input(content, title=title, doc_type="docx")
            if not val.is_valid:
                return ToolResult(
                    success=False,
                    error=f"Rejected Word content: {'; '.join(val.detected_issues)}",
                    data={"validation_status": "REJECTED", "issues": val.detected_issues},
                )

        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        path.parent.mkdir(parents=True, exist_ok=True)
        theme_name = str(params.get("theme") or "university_technical_report").strip()
        design_dna = (tpl_bp or {}).get("design_dna") if tpl_bp else None
        sdoc = parse_markdown_to_structured_doc(content, fallback_title=title, subject=title)
        valid_imgs = self._resolve_images_with_web_fallback(params, target_w=1200, target_h=750)

        from safety.rollback import snapshot_before_overwrite
        snapshot_before_overwrite(
            path,
            op_type="append" if append else "overwrite",
            detail=f"{'Appended to' if append else 'Overwrote'} {path.name}",
        )

        used_template = False
        try:
            if tpl_path is not None and not append:
                from core.office_templates import populate_docx_from_template
                populate_docx_from_template(
                    tpl_path,
                    path,
                    title,
                    sdoc,
                    lambda d, sd, include_title=True: self._render_structured_to_docx(
                        d, sd, include_title=include_title, theme_name=theme_name, design_dna=design_dna
                    ),
                    template_vars=tpl_vars,
                    images=valid_imgs,
                    blueprint=tpl_bp,
                )
                used_template = True
            elif append and path.exists():
                doc = Document(str(path))
                self._render_structured_to_docx(doc, sdoc, include_title=False, theme_name=theme_name, design_dna=design_dna)
                for im in valid_imgs:
                    cap = im.get("caption") or im.get("title")
                    if cap:
                        doc.add_paragraph(str(cap))
                    doc.add_picture(im["path"], width=Inches(6.1))
                doc.save(str(path))
            else:
                from core.template_intel import get_designer_theme
                th = get_designer_theme(theme_name)
                m_in = th.get("margins_in") or {"top": 0.9, "bottom": 0.9, "left": 1.0, "right": 1.0}
                doc = Document()
                for sec in doc.sections:
                    sec.top_margin = Inches(float(m_in.get("top", 0.9)))
                    sec.bottom_margin = Inches(float(m_in.get("bottom", 0.9)))
                    sec.left_margin = Inches(float(m_in.get("left", 1.0)))
                    sec.right_margin = Inches(float(m_in.get("right", 1.0)))
                    fp = sec.footer.paragraphs[0]
                    fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                    fr = fp.add_run(f"ARIA Studio • {sdoc.title}")
                    fr.font.name = str(th.get("body_font") or "Segoe UI")
                    fr.font.size = Pt(8.5)
                    fr.font.color.rgb = RGBColor(120, 125, 118)
                self._render_structured_to_docx(doc, sdoc, include_title=True, theme_name=theme_name, design_dna=design_dna)
                if valid_imgs:
                    doc.add_heading("Visuals & Diagrams", level=2)
                    for im in valid_imgs:
                        cap = im.get("caption") or im.get("title")
                        if cap:
                            cp = doc.add_paragraph()
                            cp.paragraph_format.space_before = Pt(6)
                            cp.paragraph_format.space_after = Pt(2)
                            cr = cp.add_run(cap)
                            cr.font.name = str(th.get("body_font") or "Segoe UI")
                            cr.font.size = Pt(10)
                            cr.bold = True
                            cr.font.color.rgb = RGBColor(46, 52, 46)
                        doc.add_picture(im["path"], width=Inches(6.1))
                doc.save(str(path))
        finally:
            self._cleanup_temp_web_images(valid_imgs)

        file_size = path.stat().st_size

        # Independent disk verification + Phase 2 QA audit
        from core.template_intel import post_render_qa_audit
        qa_ok, qa_issues = post_render_qa_audit(path, "docx")
        verify_doc = Document(str(path))
        embedded_count = len(verify_doc.inline_shapes)
        p_slice = verify_doc.paragraphs if used_template else verify_doc.paragraphs[2:]
        body_texts = [p.text.strip() for p in p_slice if p.text.strip()]
        for t in verify_doc.tables:
            for row in t.rows:
                for c in row.cells:
                    if c.text.strip():
                        body_texts.append(c.text.strip())
        combined = " ".join(body_texts)
        word_count = len(combined.split())
        heading_count = sum(1 for p in verify_doc.paragraphs if p.style and p.style.name.startswith("Heading"))
        bad_post, post_reason = ContentValidator.is_placeholder(combined)
        min_words = 6 if used_template else 20
        if not qa_ok or bad_post or word_count < min_words:
            if not append:
                path.unlink(missing_ok=True)
            err_detail = "; ".join(qa_issues) if not qa_ok else (post_reason or f"word count too low ({word_count})")
            return ToolResult(
                success=False,
                error=f"Post-save DOCX verification failed: {err_detail}",
                data={"validation_status": "FAILED"},
            )

        app_opened = False
        window_title = ""
        if open_after:
            app_opened, window_title = self._open_file_and_verify(path, "word")

        role = "modified_artifact" if append else "created_artifact"
        return ToolResult(
            success=True,
            output=(
                f"{'Updated' if append else 'Created'} and verified Word document '{path.name}' at {path} "
                f"({word_count} words, {heading_count} headings, {len(verify_doc.tables)} tables, {file_size:,} bytes)."
            ),
            data={
                "file_path": str(path),
                "filename": path.name,
                "size": file_size,
                "word_count": word_count,
                "section_count": heading_count,
                "table_count": len(verify_doc.tables),
                "embedded_images": embedded_count,
                "validation_status": "PASSED",
                "app_opened": app_opened,
                "window_title": window_title,
                "source_role": role,
            },
            verified=True,
            verification_summary=f"Reopened DOCX on disk: {word_count} words, {heading_count} headings, {len(verify_doc.tables)} tables.",
            source_role=role,
        )

    def _edit_active_word_com(self, params: dict[str, Any]) -> ToolResult:
        """Edit an already-open Microsoft Word document safely via Win32 COM automation."""
        content = str(params.get("content") or "")
        title = str(params.get("title") or "Notes").strip()
        val = ContentValidator.validate_office_input(content, title=title, doc_type="docx")
        if not val.is_valid:
            return ToolResult(success=False, error=f"Rejected Word content: {'; '.join(val.detected_issues)}")

        sdoc = parse_markdown_to_structured_doc(content, fallback_title=title, subject=title)
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            try:
                try:
                    word = win32com.client.GetActiveObject("Word.Application")
                except Exception:
                    return ToolResult(
                        success=False,
                        error="Microsoft Word is not currently running with an open document.",
                        data={"failure_kind": "no_active_word"},
                    )
                if word.Documents.Count < 1:
                    doc = word.Documents.Add()
                else:
                    doc = word.ActiveDocument
                word.Visible = True
                rng = doc.Content
                rng.Collapse(0)  # wdCollapseEnd

                if sdoc.title:
                    rng.InsertAfter(sdoc.title + "\r")
                    rng.Style = "Heading 1"
                    rng.Collapse(0)

                for sec in sdoc.sections:
                    if sec.heading:
                        rng.InsertAfter(sec.heading + "\r")
                        rng.Style = f"Heading {min(max(sec.level, 1), 3)}"
                        rng.Collapse(0)
                    for blk in sec.blocks:
                        if blk.kind in ("paragraph", "callout", "math_block", "code_block"):
                            rng.InsertAfter(strip_inline_markdown(blk.text) + "\r")
                            rng.Style = "Normal"
                            rng.Collapse(0)
                        elif blk.kind in ("bullet_list", "numbered_list"):
                            for idx, it in enumerate(blk.items, 1):
                                prefix = "• " if blk.kind == "bullet_list" else f"{idx}. "
                                rng.InsertAfter(prefix + strip_inline_markdown(it) + "\r")
                                rng.Collapse(0)
                        elif blk.kind == "table" and blk.rows:
                            for row in blk.rows:
                                rng.InsertAfter(" | ".join(strip_inline_markdown(c) for c in row) + "\r")
                                rng.Collapse(0)

                full_text = str(doc.Content.Text or "").strip()
                wc = len(full_text.split())
                if wc < 20:
                    return ToolResult(success=False, error="COM verification failed: active Word document has insufficient text.")

                saved_path = str(getattr(doc, "FullName", "") or "")
                return ToolResult(
                    success=True,
                    output=f"Inserted {wc} words into open Word document '{doc.Name}'.",
                    data={"filename": doc.Name, "file_path": saved_path, "word_count": wc, "app_opened": True, "validation_status": "PASSED", "source_role": "modified_artifact"},
                    verified=True,
                    verification_summary=f"Verified {wc} words inside active Microsoft Word document '{doc.Name}'.",
                    source_role="modified_artifact",
                )
            finally:
                pythoncom.CoUninitialize()
        except Exception as e:
            return ToolResult(success=False, error=f"Word COM edit failed: {e}")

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
            # Validate rows against placeholders
            flat_cells = " ".join(str(c) for r in rows_data for c in r if c is not None)
            bad_ph, ph_reason = ContentValidator.is_placeholder(flat_cells)
            if bad_ph:
                return ToolResult(success=False, error=f"Rejected Excel rows: {ph_reason}", data={"validation_status": "REJECTED"})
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

        for col in ws.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                s_val = str(cell.value or "")
                if s_val.startswith("="):
                    s_val = "123,456.00"
                max_len = max(max_len, len(s_val))
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 42)

        if chart_cfg or (params.get("add_chart") and numeric_cols):
            cfg = chart_cfg if isinstance(chart_cfg, dict) else {}
            ctype = str(cfg.get("type", "bar")).lower()
            num_cols = max((len(r) for r in rows_data), default=2)
            cat_col = int(cfg["cat_col"]) if cfg.get("cat_col") is not None else 1
            raw_data_col = cfg.get("data_col")
            default_data_col = max(numeric_cols, key=numeric_cols.get) if numeric_cols else 2
            data_col = int(raw_data_col) if raw_data_col is not None else default_data_col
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

        from safety.rollback import snapshot_before_overwrite
        snapshot_before_overwrite(path, op_type="overwrite", detail=f"Overwrote {path.name}")
        wb.save(str(path))
        file_size = path.stat().st_size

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
        window_title = ""
        if open_after:
            app_opened, window_title = self._open_file_and_verify(path, "excel")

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
                "window_title": window_title,
                "source_role": "created_artifact",
            },
            verified=True,
            source_role="created_artifact",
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
        if str(params.get("mode") or "").lower().strip() == "modify_slide":
            return self._modify_pptx_slide(filename, params)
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
                        "title": strip_inline_markdown(str(item.get("title") or "").strip()),
                        "points": [strip_inline_markdown(str(p).strip()) for p in (item.get("bullets") or item.get("points") or []) if str(p).strip()],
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
                    curr = {"title": strip_inline_markdown(header.strip()), "points": [], "notes": ""}
                elif s.startswith("# "):
                    if not params.get("title"):
                        title = strip_inline_markdown(s[2:].strip())
                elif s.startswith("- ") or s.startswith("* "):
                    curr["points"].append(strip_inline_markdown(s[2:].strip()))
                elif re.match(r"^\d+\.\s+", s):
                    curr["points"].append(strip_inline_markdown(re.sub(r"^\d+\.\s+", "", s).strip()))
                else:
                    if not curr["title"]:
                        curr["title"] = strip_inline_markdown(s)
                    else:
                        curr["points"].append(strip_inline_markdown(s))
            if curr["title"] or curr["points"]:
                slides_data.append(curr)

        slides_data = [s for s in slides_data if s.get("title") or s.get("points")]
        if not slides_data:
            return ToolResult(success=False, error="No slide sections could be parsed from presentation content.", data={"validation_status": "REJECTED"})

        if requested_slides and isinstance(requested_slides, int) and requested_slides >= 2:
            target_content_slides = requested_slides - 1
            if len(slides_data) < target_content_slides:
                return ToolResult(
                    success=False,
                    error=f"PowerPoint slide count mismatch: requested {requested_slides} slides (need {target_content_slides} content slides + cover), parsed {len(slides_data)}.",
                    data={"requested_slides": requested_slides, "parsed_content_slides": len(slides_data), "validation_status": "COUNT_MISMATCH"},
                )

        from core.template_intel import fit_slides_to_slot_budgets, get_designer_theme, hex_to_rgb_tuple, post_render_qa_audit
        slides_data = fit_slides_to_slot_budgets(
            slides_data,
            exact_slide_limit=requested_slides if isinstance(requested_slides, int) and requested_slides >= 2 else None,
        )

        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        path.parent.mkdir(parents=True, exist_ok=True)
        tpl_path, tpl_bp = self._resolve_template_context(params, "pptx")
        tpl_vars = params.get("template_vars") if isinstance(params.get("template_vars"), dict) else {}
        valid_imgs = self._resolve_images_with_web_fallback(
            params, target_w=1200, target_h=780, slide_count=len(slides_data),
        )

        from safety.rollback import snapshot_before_overwrite
        snapshot_before_overwrite(path, op_type="overwrite", detail=f"Overwrote {path.name}")

        try:
            if tpl_path is not None:
                from core.office_templates import populate_pptx_from_template
                populate_pptx_from_template(
                    tpl_path,
                    path,
                    title,
                    slides_data,
                    template_vars=tpl_vars,
                    images=valid_imgs,
                    blueprint=tpl_bp,
                )
            else:
                th = get_designer_theme(str(params.get("theme") or "obsidian_executive"))
                prs = Presentation()
                prs.slide_width = Inches(13.333)
                prs.slide_height = Inches(7.5)

                BG = RGBColor(*hex_to_rgb_tuple(th["bg_hex"], (20, 22, 20)))
                SURFACE = RGBColor(*hex_to_rgb_tuple(th["surface_hex"], (32, 36, 32)))
                ACCENT = RGBColor(*hex_to_rgb_tuple(th["accent_hex"], (200, 170, 118)))
                IVORY = RGBColor(*hex_to_rgb_tuple(th["text_hex"], (233, 229, 219)))
                MUTED = RGBColor(*hex_to_rgb_tuple(th["muted_hex"], (146, 151, 143)))
                BORDER = RGBColor(*hex_to_rgb_tuple(th["border_hex"], (52, 58, 52)))
                h_font = str(th.get("heading_font") or "Segoe UI")
                b_font = str(th.get("body_font") or "Segoe UI")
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
                p1.font.name = h_font
                p1.font.size = Pt(38)
                p1.font.bold = True
                p1.font.color.rgb = IVORY

                p2 = tf.add_paragraph()
                p2.text = f"Prepared by ARIA  •  {len(slides_data) + 1} Slides"
                p2.font.name = b_font
                p2.font.size = Pt(15)
                p2.font.color.rgb = ACCENT
                p2.space_before = Pt(18)

                slide_img_map: dict[int, dict[str, Any]] = {}
                extra_imgs: list[dict[str, Any]] = []
                for im in valid_imgs:
                    s_num = int(im.get("slide_number") or 0)
                    if 2 <= s_num <= len(slides_data) + 1 and s_num not in slide_img_map:
                        slide_img_map[s_num] = im
                    else:
                        extra_imgs.append(im)

                # Distribute any remaining unnumbered images onto unused content slides first
                rem_extra: list[dict[str, Any]] = []
                for im in extra_imgs:
                    placed = False
                    for slot in range(2, len(slides_data) + 2):
                        if slot not in slide_img_map:
                            slide_img_map[slot] = im
                            placed = True
                            break
                    if not placed:
                        rem_extra.append(im)
                extra_imgs = rem_extra

                # Content Slides
                for idx, s_data in enumerate(slides_data, start=2):
                    slide = prs.slides.add_slide(blank)
                    bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
                    bg.fill.solid()
                    bg.fill.fore_color.rgb = BG
                    bg.line.fill.background()

                    num_box = slide.shapes.add_textbox(Inches(1.0), Inches(0.45), Inches(11.3), Inches(0.35))
                    np = num_box.text_frame.paragraphs[0]
                    np.text = f"{idx - 1:02d} / {len(slides_data):02d}  •  {title}"
                    np.font.name = b_font
                    np.font.size = Pt(10.5)
                    np.font.color.rgb = ACCENT

                    hdr = slide.shapes.add_textbox(Inches(1.0), Inches(0.85), Inches(11.3), Inches(0.9))
                    htf = hdr.text_frame
                    htf.word_wrap = True
                    hp = htf.paragraphs[0]
                    hp.text = s_data["title"] or f"Section {idx - 1}"
                    hp.font.name = h_font
                    hp.font.size = Pt(26)
                    hp.font.bold = True
                    hp.font.color.rgb = IVORY

                    paired_im = slide_img_map.get(idx)
                    card_w = 5.95 if paired_im else 11.333
                    card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(1.0), Inches(1.95), Inches(card_w), Inches(4.8))
                    card.fill.solid()
                    card.fill.fore_color.rgb = SURFACE
                    card.line.color.rgb = BORDER

                    c_box = slide.shapes.add_textbox(Inches(1.3), Inches(2.2), Inches(card_w - 0.6), Inches(4.3))
                    ctf = c_box.text_frame
                    ctf.word_wrap = True
                    points = s_data["points"][:6] or [s_data["title"]]
                    pt_sz = float(s_data.get("font_size_pt") or (14.5 if paired_im else 16.0))
                    if paired_im and pt_sz > 14.5:
                        pt_sz = 14.5
                    for p_i, pt_text in enumerate(points):
                        cp = ctf.paragraphs[0] if p_i == 0 else ctf.add_paragraph()
                        cp.text = f"•  {pt_text}"
                        cp.font.name = b_font
                        cp.font.size = Pt(pt_sz)
                        cp.font.color.rgb = IVORY
                        cp.space_before = Pt(8 if paired_im else 10)
                        cp.line_spacing = 1.18

                    if paired_im:
                        asp = float(paired_im["width"]) / float(max(1, paired_im["height"]))
                        box_w, box_h = 5.05, 4.4
                        pw = box_w
                        ph = pw / asp
                        if ph > box_h:
                            ph = box_h
                            pw = ph * asp
                        pl = 7.25 + (box_w - pw) / 2.0
                        ptop = 1.95 + (4.8 - ph) / 2.0
                        slide.shapes.add_picture(paired_im["path"], Inches(pl), Inches(ptop), width=Inches(pw), height=Inches(ph))

                    footer_box = slide.shapes.add_textbox(Inches(1.0), Inches(6.95), Inches(11.3), Inches(0.3))
                    fp = footer_box.text_frame.paragraphs[0]
                    fp.text = "ARIA Local Intelligence"
                    fp.font.name = b_font
                    fp.font.size = Pt(9.5)
                    fp.font.color.rgb = MUTED

                    if s_data.get("notes"):
                        slide.notes_slide.notes_text_frame.text = s_data["notes"]

                for img_idx, im in enumerate(extra_imgs, start=1):
                    v_slide = prs.slides.add_slide(blank)
                    v_bg = v_slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
                    v_bg.fill.solid()
                    v_bg.fill.fore_color.rgb = BG
                    v_bg.line.fill.background()

                    vh = v_slide.shapes.add_textbox(Inches(1.0), Inches(0.5), Inches(11.3), Inches(0.65))
                    vhp = vh.text_frame.paragraphs[0]
                    vhp.text = im.get("title") or f"Figure {img_idx}"
                    vhp.font.name = h_font
                    vhp.font.size = Pt(22)
                    vhp.font.bold = True
                    vhp.font.color.rgb = IVORY

                    max_w_in, max_h_in = 10.6, 5.2
                    asp = float(im["width"]) / float(max(1, im["height"]))
                    pic_w_in = max_w_in
                    pic_h_in = pic_w_in / asp
                    if pic_h_in > max_h_in:
                        pic_h_in = max_h_in
                        pic_w_in = pic_h_in * asp
                    pic_left = (13.333 - pic_w_in) / 2.0
                    pic_top = 1.35 + (max_h_in - pic_h_in) / 2.0
                    v_slide.shapes.add_picture(im["path"], Inches(pic_left), Inches(pic_top), width=Inches(pic_w_in), height=Inches(pic_h_in))

                    if im.get("caption"):
                        cap_box = v_slide.shapes.add_textbox(Inches(1.0), Inches(6.75), Inches(11.3), Inches(0.4))
                        cp = cap_box.text_frame.paragraphs[0]
                        cp.text = im["caption"]
                        cp.font.name = b_font
                        cp.font.size = Pt(11)
                        cp.font.color.rgb = MUTED

                prs.save(str(path))
        finally:
            self._cleanup_temp_web_images(valid_imgs)
        file_size = path.stat().st_size

        qa_ok, qa_issues = post_render_qa_audit(path, "pptx")

        verify_prs = Presentation(str(path))
        total_slides = len(verify_prs.slides)
        pic_shapes = 0
        all_slide_text = []
        empty_slides = 0
        for s in verify_prs.slides:
            texts = [sh.text_frame.text.strip() for sh in s.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
            pics = sum(1 for sh in s.shapes if sh.shape_type == 13)
            pic_shapes += pics
            if not texts and pics == 0:
                empty_slides += 1
            all_slide_text.extend(texts)
        joined = " ".join(all_slide_text)
        bad_post, post_reason = ContentValidator.is_placeholder(joined)
        if not qa_ok or bad_post or empty_slides > 0:
            path.unlink(missing_ok=True)
            err_msg = "; ".join(qa_issues) if not qa_ok else (post_reason or f"{empty_slides} empty slide(s)")
            return ToolResult(
                success=False,
                error=f"Post-save PPTX verification failed: {err_msg}",
                data={"validation_status": "FAILED"},
            )

        app_opened = False
        window_title = ""
        if open_after:
            app_opened, window_title = self._open_file_and_verify(path, "powerpoint")

        return ToolResult(
            success=True,
            output=f"Created and verified PowerPoint '{path.name}' at {path} ({total_slides} slides, {file_size:,} bytes).",
            data={
                "file_path": str(path),
                "filename": path.name,
                "slides": total_slides,
                "embedded_images": pic_shapes,
                "size": file_size,
                "validation_status": "PASSED",
                "app_opened": app_opened,
                "window_title": window_title,
                "source_role": "created_artifact",
            },
            verified=True,
            verification_summary=f"Reopened PPTX on disk: {total_slides} verified non-empty slides.",
            source_role="created_artifact",
        )

    def _modify_pptx_slide(self, filename: str, params: dict[str, Any]) -> ToolResult:
        """Modify a specific slide in an existing PowerPoint presentation cleanly and verify on disk."""
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.util import Pt

        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        if not path.is_file():
            return ToolResult(success=False, error=f"Presentation '{path.name}' not found on disk.")
        slide_num = int(params.get("slide_number") or 1)
        new_title = strip_inline_markdown(str(params.get("title") or "").strip())
        raw_content = str(params.get("content") or "")
        bullets = [
            strip_inline_markdown(re.sub(r"^[\-\*•\d.\s]+", "", ln).strip())
            for ln in raw_content.splitlines()
            if ln.strip()
        ]
        prs = Presentation(str(path))
        if slide_num < 1 or slide_num > len(prs.slides):
            return ToolResult(success=False, error=f"Slide {slide_num} out of bounds (deck has {len(prs.slides)} slides).")

        slide = prs.slides[slide_num - 1]
        txt_shapes = [sh for sh in slide.shapes if sh.has_text_frame]
        body_shapes = [sh for sh in txt_shapes if not sh.text_frame.text.strip().startswith(tuple(f"0{i}" for i in range(1, 10)))]
        target_hdr = body_shapes[0] if body_shapes else (txt_shapes[0] if txt_shapes else None)
        target_body = body_shapes[1] if len(body_shapes) > 1 else None

        if target_hdr is not None and new_title:
            hp = target_hdr.text_frame.paragraphs[0]
            hp.text = new_title
            hp.font.name = "Segoe UI"
            hp.font.size = Pt(24)
            hp.font.bold = True
            hp.font.color.rgb = RGBColor(233, 229, 219)
        if target_body is not None and bullets:
            tf = target_body.text_frame
            tf.clear()
            for bi, b in enumerate(bullets[:7]):
                cp = tf.paragraphs[0] if bi == 0 else tf.add_paragraph()
                cp.text = f"•  {b}"
                cp.font.name = "Segoe UI"
                cp.font.size = Pt(15)
                cp.font.color.rgb = RGBColor(233, 229, 219)

        mod_imgs = self._resolve_images_with_web_fallback(params, target_w=1000, target_h=680)
        if mod_imgs:
            from pptx.util import Inches
            im0 = mod_imgs[0]
            old_pics = [sh for sh in slide.shapes if sh.shape_type == 13]
            if old_pics:
                pic0 = old_pics[0]
                pl, pt_top, pw, ph = pic0.left, pic0.top, pic0.width, pic0.height
                pic0._element.getparent().remove(pic0._element)
                slide.shapes.add_picture(im0["path"], pl, pt_top, width=pw, height=ph)
            else:
                slide.shapes.add_picture(im0["path"], Inches(7.5), Inches(2.1), width=Inches(4.7))

        from safety.rollback import snapshot_before_overwrite
        snapshot_before_overwrite(path, op_type="modify_slide", detail=f"Modified slide {slide_num} in {path.name}")
        prs.save(str(path))
        verify_prs = Presentation(str(path))
        upd_texts = " ".join(sh.text_frame.text.strip() for sh in verify_prs.slides[slide_num - 1].shapes if sh.has_text_frame)
        return ToolResult(
            success=True,
            output=f"Updated slide {slide_num} of '{path.name}' on disk.",
            data={
                "file_path": str(path),
                "filename": path.name,
                "slide_number": slide_num,
                "slides": len(verify_prs.slides),
                "updated_preview": upd_texts[:200],
                "source_role": "modified_artifact",
            },
            verified=bool(upd_texts.strip()),
            verification_summary=f"Reopened PPTX and verified updated text on slide {slide_num}.",
            source_role="modified_artifact",
        )

    # ── PDF (.pdf) via ReportLab ──────────────────────────────────────────────

    @staticmethod
    def _pdf_markup(text: str) -> str:
        """Safely escape XML entities first, then apply ReportLab <b>/<i>/<font> inline tags."""
        esc = str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        esc = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc)
        esc = re.sub(r"(?<!\*)\*([^\*\n]+?)\*(?!\*)", r"<i>\1</i>", esc)
        esc = re.sub(r"`([^`\n]+)`", r"<font name='Courier'>\1</font>", esc)
        return esc

    def _create_pdf(self, params: dict[str, Any]) -> ToolResult:
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import letter
            from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
            from reportlab.lib.units import inch
            from reportlab.platypus import Image as RLImage, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle
        except ImportError:
            return ToolResult(success=False, error="reportlab is not installed.")

        filename = str(params.get("filename") or "document.pdf").strip()
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"
        title = str(params.get("title") or "").strip() or Path(filename).stem.replace("_", " ").title()
        content = str(params.get("content") or "")
        open_after = bool(params.get("open_app", False))

        val = ContentValidator.validate_office_input(content, title=title, doc_type="pdf")
        tpl_path, tpl_bp = self._resolve_template_context(params, "pdf")
        tpl_vars = params.get("template_vars") if isinstance(params.get("template_vars"), dict) else {}
        is_acroform = bool(tpl_bp and tpl_bp.get("template_mode") == "acroform" and tpl_vars)
        if not is_acroform and not val.is_valid:
            return ToolResult(success=False, error=f"Rejected PDF content: {'; '.join(val.detected_issues)}")

        path = self.sandbox.resolve_safe_path(filename, default_dir=DOCUMENTS_DIR)
        path.parent.mkdir(parents=True, exist_ok=True)
        valid_imgs = self._resolve_images_with_web_fallback(params, target_w=1200, target_h=750)
        sdoc = parse_markdown_to_structured_doc(content, fallback_title=title, subject=title)

        from safety.rollback import snapshot_before_overwrite
        snapshot_before_overwrite(path, op_type="overwrite", detail=f"Overwrote {path.name}")

        used_engine = "studio"
        studio_ok = False
        try:
            if is_acroform and tpl_path is not None:
                from core.studio_pdf import fill_pdf_acroform
                studio_ok, _msg = fill_pdf_acroform(tpl_path, path, tpl_vars)
                used_engine = "acroform"
            elif str(params.get("pdf_engine") or "studio").lower().strip() != "reportlab":
                from core.studio_pdf import render_studio_pdf
                stationery = (
                    tpl_path
                    if (tpl_path is not None and tpl_bp and tpl_bp.get("template_mode") == "stationery_letterhead")
                    else None
                )
                studio_ok, _msg = render_studio_pdf(
                    sdoc,
                    path,
                    theme=str(params.get("theme") or "editorial_ivory"),
                    design_dna=(tpl_bp or {}).get("design_dna") if tpl_bp else None,
                    font_family=str(params.get("font_family") or ""),
                    font_size_pt=float(params.get("font_size_pt") or 10.5),
                    images=valid_imgs,
                    stationery_pdf=stationery,
                )

            if not studio_ok:
                used_engine = "reportlab"
                styles = getSampleStyleSheet()
                title_style = ParagraphStyle("AriaTitle", parent=styles["Heading1"], fontSize=20, leading=24, spaceAfter=14, textColor=colors.HexColor("#141614"))
                h2_style = ParagraphStyle("AriaH2", parent=styles["Heading2"], fontSize=14, leading=18, spaceBefore=10, spaceAfter=6, textColor=colors.HexColor("#202420"))
                h3_style = ParagraphStyle("AriaH3", parent=styles["Heading3"], fontSize=12, leading=15, spaceBefore=7, spaceAfter=4, textColor=colors.HexColor("#3A403A"))
                body_style = ParagraphStyle("AriaBody", parent=styles["BodyText"], fontSize=10.5, leading=15, spaceAfter=6, textColor=colors.HexColor("#222222"))
                cell_style = ParagraphStyle("AriaCell", parent=styles["BodyText"], fontSize=9.0, leading=12, textColor=colors.HexColor("#222222"))
                hdr_cell_style = ParagraphStyle("AriaHdrCell", parent=styles["BodyText"], fontSize=9.0, leading=12, textColor=colors.HexColor("#E9E5DB"))
                code_style = ParagraphStyle("AriaCode", parent=styles["Code"], fontName="Courier", fontSize=8.5, leading=11.5, leftIndent=12, backColor=colors.HexColor("#F4F1EA"))

                def safe_para(raw: str, st: ParagraphStyle) -> Paragraph:
                    try:
                        return Paragraph(self._pdf_markup(raw), st)
                    except Exception:
                        plain = str(raw or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                        return Paragraph(plain, st)

                story: list[Any] = [safe_para(sdoc.title, title_style), Spacer(1, 0.1 * inch)]

                for sec in sdoc.sections:
                    if sec.heading:
                        st = h2_style if sec.level <= 2 else h3_style
                        story.append(safe_para(sec.heading, st))
                    for blk in sec.blocks:
                        if blk.kind == "paragraph":
                            story.append(safe_para(blk.text, body_style))
                        elif blk.kind == "bullet_list":
                            for item in blk.items:
                                story.append(safe_para(f"• {item}", body_style))
                        elif blk.kind == "numbered_list":
                            for idx, item in enumerate(blk.items, 1):
                                story.append(safe_para(f"{idx}. {item}", body_style))
                        elif blk.kind == "callout":
                            story.append(safe_para(f"<i>{blk.text}</i>", body_style))
                        elif blk.kind in ("code_block", "math_block"):
                            story.append(Preformatted(blk.text, code_style))
                            story.append(Spacer(1, 0.08 * inch))
                        elif blk.kind == "table" and blk.rows:
                            ncols = max(len(r) for r in blk.rows)
                            col_w = (6.5 * inch) / max(ncols, 1)
                            wrapped_rows = [
                                [safe_para(r[c] if c < len(r) else "", hdr_cell_style if r_i == 0 else cell_style) for c in range(ncols)]
                                for r_i, r in enumerate(blk.rows)
                            ]
                            t = Table(wrapped_rows, colWidths=[col_w] * ncols, repeatRows=1)
                            t.setStyle(TableStyle([
                                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#202420")),
                                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F3EE")]),
                                ("PADDING", (0, 0), (-1, -1), 5),
                                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ]))
                            story.append(t)
                            story.append(Spacer(1, 0.12 * inch))

                if valid_imgs:
                    story.append(Spacer(1, 0.12 * inch))
                    story.append(safe_para("Visuals &amp; Diagrams", h2_style))
                    for im in valid_imgs:
                        cap = im.get("caption") or im.get("title")
                        if cap:
                            story.append(safe_para(f"<b>{cap}</b>", body_style))
                        max_w = 6.2 * inch
                        max_h = 4.2 * inch
                        asp = float(im["width"]) / float(max(1, im["height"]))
                        draw_w = max_w
                        draw_h = draw_w / asp
                        if draw_h > max_h:
                            draw_h = max_h
                            draw_w = draw_h * asp
                        story.append(RLImage(im["path"], width=draw_w, height=draw_h))
                        story.append(Spacer(1, 0.14 * inch))

                doc = SimpleDocTemplate(str(path), pagesize=letter, title=sdoc.title)
                doc.build(story)
        finally:
            self._cleanup_temp_web_images(valid_imgs)

        file_size = path.stat().st_size

        import pypdf
        from core.template_intel import post_render_qa_audit
        qa_ok, qa_issues = post_render_qa_audit(path, "pdf")
        reader = pypdf.PdfReader(str(path))
        pages = len(reader.pages)
        extracted = " ".join((p.extract_text() or "").strip() for p in reader.pages)
        if not is_acroform and (not qa_ok or pages < 1 or len(extracted.split()) < 15):
            path.unlink(missing_ok=True)
            err_msg = "; ".join(qa_issues) if not qa_ok else "empty or unreadable PDF"
            return ToolResult(success=False, error=f"Post-save PDF verification failed: {err_msg}")

        app_opened = False
        if open_after:
            try:
                os.startfile(str(path))
                app_opened = True
            except Exception:
                pass

        return ToolResult(
            success=True,
            output=f"Created and verified PDF '{path.name}' at {path} ({pages} pages, {len(extracted.split())} words, {file_size:,} bytes).",
            data={"file_path": str(path), "filename": path.name, "pages": pages, "embedded_images": len(valid_imgs), "size": file_size, "validation_status": "PASSED", "app_opened": app_opened, "source_role": "created_artifact"},
            verified=True,
            verification_summary=f"Reopened PDF on disk: {pages} pages, {len(extracted.split())} words.",
            source_role="created_artifact",
        )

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

import csv
import json
import os
import re
import shutil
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
import safety.security as _sec_mod
from safety.security import Sandbox, SideEffectCategory
from tools.registry import ToolResult
from tools.window_patterns import find_window_by_pattern, force_activate_window

_SAFE_EXCEL_FORMULA_RE = re.compile(
    r"^=\s*(?:SUM|AVERAGE|MIN|MAX|COUNT|COUNTA|IF|ROUND|MEDIAN|STDEV|STDEV\.S|STDEV\.P|PERCENTAGE)\s*\([^|!;\[\]{}]*\)$",
    re.IGNORECASE,
)
_SAFE_EXCEL_ARITH_RE = re.compile(
    r"^=\s*[\dA-Za-z$:\.\+\-\*/\(\),\s]+$",
)
_DANGEROUS_EXCEL_TOKENS_RE = re.compile(
    r"\b(?:CMD|WEBSERVICE|HYPERLINK|IMPORTXML|IMPORTHTML|IMPORTRANGE|IMPORTDATA|SHELL|EXEC|MSEXCEL|POWERSHELL|CALL|REGISTER|DDE)\b",
    re.IGNORECASE,
)
_PDF_LATIN1_REPLACEMENTS = (
    ("₹", "Rs. "),
    ("€", "EUR "),
    ("£", "GBP "),
    ("→", "->"),
    ("←", "<-"),
    ("↔", "<->"),
    ("⇒", "=>"),
    ("≥", ">="),
    ("≤", "<="),
    ("≠", "!="),
    ("≈", "~="),
    ("×", "x"),
    ("÷", "/"),
    ("±", "+/-"),
    ("—", "--"),
    ("–", "-"),
    ("…", "..."),
    ("•", "*"),
    ("“", '"'),
    ("”", '"'),
    ("‘", "'"),
    ("’", "'"),
)


_PDF_UNICODE_FONTS_CACHE: tuple[str, str, str, str, str] | None = None
_DEVANAGARI_INDIC_RUN_RE = re.compile(r"([\u0900-\u0DFF\u200C\u200D]+)")
_EXCEL_CURRENCY_MAP = {
    "₹": '"₹"#,##0.00',
    "$": '"$"#,##0.00',
    "€": '"€"#,##0.00',
    "£": '"£"#,##0.00',
}


def _register_pdf_unicode_fonts() -> tuple[str, str, str, str, str]:
    """Register Unicode TrueType fonts (Latin/Greek/Math/INR + Devanagari/Hindi) once for ReportLab."""
    global _PDF_UNICODE_FONTS_CACHE
    if _PDF_UNICODE_FONTS_CACHE is not None:
        return _PDF_UNICODE_FONTS_CACHE
    base, bold, italic, indic, mono = "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "", "Courier"
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        linux_fonts = Path("/usr/share/fonts")

        def _find_font(*names: str) -> Path | None:
            for nm in names:
                p = win_fonts / nm
                if p.is_file():
                    return p
            if linux_fonts.is_dir():
                for nm in names:
                    for match in linux_fonts.rglob(nm):
                        if match.is_file():
                            return match
            return None

        sans_reg = _find_font("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf")
        sans_bld = _find_font("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf")
        sans_ita = _find_font("segoeuii.ttf", "ariali.ttf", "DejaVuSans-Oblique.ttf")
        sans_bi = _find_font("segoeuiz.ttf", "arialbi.ttf", "DejaVuSans-BoldOblique.ttf")
        if sans_reg is not None:
            pdfmetrics.registerFont(TTFont("AriaSans", str(sans_reg)))
            base = "AriaSans"
            if sans_bld is not None:
                pdfmetrics.registerFont(TTFont("AriaSans-Bold", str(sans_bld)))
                bold = "AriaSans-Bold"
            else:
                bold = base
            if sans_ita is not None:
                pdfmetrics.registerFont(TTFont("AriaSans-Italic", str(sans_ita)))
                italic = "AriaSans-Italic"
            else:
                italic = base
            bi_name = bold
            if sans_bi is not None:
                pdfmetrics.registerFont(TTFont("AriaSans-BoldItalic", str(sans_bi)))
                bi_name = "AriaSans-BoldItalic"
            pdfmetrics.registerFontFamily(
                "AriaSans", normal="AriaSans", bold=bold, italic=italic, boldItalic=bi_name
            )

        indic_p = _find_font("Nirmala.ttc", "Nirmala.ttf", "mangal.ttf", "arialuni.ttf", "NotoSansDevanagari-Regular.ttf")
        if indic_p is not None:
            sub_idx = 0 if indic_p.suffix.lower() == ".ttc" else None
            if sub_idx is not None:
                pdfmetrics.registerFont(TTFont("AriaIndic", str(indic_p), subfontIndex=sub_idx))
            else:
                pdfmetrics.registerFont(TTFont("AriaIndic", str(indic_p)))
            indic = "AriaIndic"
            if base == "Helvetica":
                base = bold = italic = "AriaIndic"

        mono_p = _find_font("consola.ttf", "DejaVuSansMono.ttf")
        if mono_p is not None:
            pdfmetrics.registerFont(TTFont("AriaMono", str(mono_p)))
            mono = "AriaMono"
    except Exception as exc:
        logger.debug(f"Unicode PDF font registration fallback to core Type1 fonts: {exc}", "OFFICE")
    _PDF_UNICODE_FONTS_CACHE = (base, bold, italic, indic, mono)
    return _PDF_UNICODE_FONTS_CACHE


def _transliterate_for_helvetica(text: str) -> str:
    s = str(text or "")
    for src, dst in _PDF_LATIN1_REPLACEMENTS:
        s = s.replace(src, dst)
    # Replace remaining non-Latin-1 glyphs gracefully so Helvetica never renders black squares.
    return s.encode("latin-1", errors="replace").decode("latin-1")


def _extract_excel_currency_format(raw_val: str) -> str:
    s = str(raw_val or "").strip()
    for sym, fmt in _EXCEL_CURRENCY_MAP.items():
        if sym in s and re.fullmatch(r"-?[₹$€£\s\d,]+(?:\.\d+)?", s):
            return fmt
    return ""


def _sanitize_excel_cell_value(raw_val: str) -> tuple[Any, bool]:
    stripped = raw_val.strip()
    # Preserve leading-zero identifiers (ZIP codes, phone prefixes, roll numbers like "00123")
    if re.fullmatch(r"0\d+", stripped):
        return raw_val, False
    clean_num = stripped.replace(",", "").replace("$", "").replace("₹", "").replace("€", "").replace("£", "").strip()
    if re.fullmatch(r"-?\d+", clean_num):
        return int(clean_num), False
    if re.fullmatch(r"-?\d+\.\d+", clean_num):
        return float(clean_num), False
    if stripped.startswith("="):
        is_dangerous = bool(_DANGEROUS_EXCEL_TOKENS_RE.search(stripped)) or ("|" in stripped) or ("!" in stripped)
        is_whitelisted_fn = bool(_SAFE_EXCEL_FORMULA_RE.fullmatch(stripped))
        is_simple_arith = (
            bool(_SAFE_EXCEL_ARITH_RE.fullmatch(stripped))
            and not re.search(r"[A-Za-z_][A-Za-z0-9_\.]*\s*\(", stripped)
        )
        if not is_dangerous and (is_whitelisted_fn or is_simple_arith):
            return stripped, True
        return "'" + stripped, False
    if stripped.startswith(("+", "-", "@")):
        return "'" + stripped, False
    return raw_val, False


def _restore_or_unlink(path: Path, existed_before: bool, backup_path: str) -> None:
    if existed_before and backup_path and Path(backup_path).is_file():
        try:
            shutil.copy2(backup_path, path)
            return
        except Exception:
            pass
    if not existed_before:
        path.unlink(missing_ok=True)


def _is_dark_rgb(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return (0.299 * r + 0.587 * g + 0.114 * b) < 128.0


def _slide_bg_is_dark(slide: Any) -> bool:
    try:
        bg = slide.background
        if bg and bg.fill and bg.fill.type == 1:
            col = bg.fill.fore_color.rgb
            if col is not None:
                return _is_dark_rgb((int(col[0]), int(col[1]), int(col[2])))
    except Exception:
        pass
    try:
        for sh in slide.shapes:
            if sh.shape_type == 1 and sh.width >= 9000000 and sh.height >= 5000000:
                if sh.fill and sh.fill.type == 1:
                    col = sh.fill.fore_color.rgb
                    if col is not None:
                        return _is_dark_rgb((int(col[0]), int(col[1]), int(col[2])))
                break
    except Exception:
        pass
    return False


class OfficeSuiteTool:
    DESCRIPTION = "Create or edit Word, Excel, PowerPoint, and PDF files."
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
        "required": ["doc_type"],
        "properties": {
            "doc_type": {"type": "string", "enum": ["docx", "xlsx", "pptx", "pdf"]},
            "filename": {"type": "string"},
            "mode": {"type": "string", "enum": ["create", "append", "modify_slide", "modify_section", "edit_active_word"]},
            "title": {"type": "string"},
            "short_header": {"type": "string"},
            "content": {"type": "string", "description": "Document Markdown/table/slide content."},
            "theme": {"type": "string"},
            "template_path": {"type": "string"},
            "template_id": {"type": "string"},
            "template_name": {"type": "string"},
            "template_vars": {"type": "object"},
            "section_title": {"type": "string"},
            "target_section": {"type": "string"},
            "style": {"type": "string"},
            "topic": {"type": "string"},
            "command": {"type": "string"},
            "add_chart": {"type": "boolean"},
            "font_family": {"type": "string"},
            "font_size_pt": {"type": "number"},
            "pdf_engine": {"type": "string", "enum": ["studio", "reportlab"]},
            "slide_count": {"type": "integer"},
            "speaker_count": {"type": "integer"},
            "duration_minutes": {"type": "integer"},
            "slide_number": {"type": "integer"},
            "image_queries": {"type": "array"},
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
                "slide_id": str(item.get("slide_id") or "").strip(),
            })
        return valid

    def _resolve_validated_path(self, raw_path: str, op: str, default_dir: Path | None = None) -> Path | ToolResult:
        raw = str(raw_path or "").strip().strip("'\"")
        if not raw:
            return ToolResult(success=False, error=f"No path provided for '{op}'.")
        if raw.startswith(("\\\\", "//")):
            return ToolResult(success=False, error=f"Network/UNC path rejected for '{op}': {raw}")
        cand = Path(raw).expanduser()
        parts = cand.parts
        if parts and not cand.is_absolute():
            first = parts[0].lower()
            alias_map = {
                "documents": _sec_mod.DOCUMENTS_DIR,
                "my documents": _sec_mod.DOCUMENTS_DIR,
                "doc": _sec_mod.DOCUMENTS_DIR,
                "docs": _sec_mod.DOCUMENTS_DIR,
                "downloads": _sec_mod.DOWNLOADS_DIR,
                "my downloads": _sec_mod.DOWNLOADS_DIR,
                "download": _sec_mod.DOWNLOADS_DIR,
                "desktop": _sec_mod.DESKTOP_DIR,
                "my desktop": _sec_mod.DESKTOP_DIR,
                "workspace": _sec_mod.WORKSPACE_DIR,
                "artifacts": _sec_mod.ARTIFACTS_DIR,
            }
            if first in alias_map:
                cand = alias_map[first] / Path(*parts[1:])
        if not cand.is_absolute():
            cand = (default_dir or DOCUMENTS_DIR) / cand
        cand_resolved = cand.resolve()
        ok_raw, reason_raw = self.sandbox.validate_path(str(cand_resolved), op)
        if not ok_raw:
            return ToolResult(success=False, error=reason_raw)
        resolved = self.sandbox.resolve_safe_path(str(cand_resolved), default_dir=default_dir)
        ok_fin, reason_fin = self.sandbox.validate_path(str(resolved), op)
        if not ok_fin:
            return ToolResult(success=False, error=reason_fin)
        return resolved

    def execute(self, params: dict[str, Any]) -> ToolResult:
        params = dict(params or {})
        doc_type = str(params.get("doc_type", "docx")).lower().strip()
        filename = str(params.get("filename", "")).strip()
        if filename:
            ext = Path(filename).suffix.lower()
            if ext == ".doc":
                doc_type = "docx"
                params["filename"] = str(Path(filename).with_suffix(".docx"))
            elif ext == ".docx":
                doc_type = "docx"
            elif ext == ".xls":
                doc_type = "xlsx"
                params["filename"] = str(Path(filename).with_suffix(".xlsx"))
            elif ext == ".xlsx":
                doc_type = "xlsx"
            elif ext == ".ppt":
                doc_type = "pptx"
                params["filename"] = str(Path(filename).with_suffix(".pptx"))
            elif ext == ".pptx":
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
        return False, ""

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
        core_subject: str = "",
    ) -> list[dict[str, Any]]:
        """Collect validated local diagrams plus free web photos filtered through quality & relevance gates."""
        valid = self._collect_valid_images(params.get("images"))
        used_slides = {int(im.get("slide_number") or 0) for im in valid if int(im.get("slide_number") or 0) >= 2}
        queries = params.get("image_queries") or []
        if isinstance(queries, str) and queries.strip():
            queries = [queries.strip()]
        if isinstance(queries, list) and queries:
            try:
                from tools.web_images import fetch_web_images, should_use_vector_diagram
                next_slide = 2
                for q in queries[:4]:
                    q_spec = q if isinstance(q, dict) else {"query": str(q or "").strip()}
                    q_str = str(q_spec.get("query") or "").strip()
                    if not q_str or should_use_vector_diagram(q_str):
                        continue
                    fetched = fetch_web_images(
                        q_str,
                        count=1,
                        target_width=target_w,
                        target_height=target_h,
                        core_subject=core_subject or q_str,
                    )
                    for f_im in fetched:
                        f_im["_temp_web_path"] = f_im.get("path", "")
                        if q_spec.get("slide_id"):
                            f_im["slide_id"] = str(q_spec["slide_id"])
                        elif slide_count >= 2:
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
            if not isinstance(im, dict):
                continue
            for key in ("_temp_web_path", "_temp_eq_path"):
                tp = str(im.get(key) or "").strip()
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
        path = self._resolve_validated_path(filename, "write", default_dir=DOCUMENTS_DIR)
        if isinstance(path, ToolResult):
            return path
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
    def _add_inline_runs(
        paragraph: Any,
        text: str,
        base_size_pt: float = 10.5,
        base_color: Any = None,
        bold_default: bool = False,
        italic_default: bool = False,
        font_name: str = "Segoe UI",
    ) -> None:
        from core.doc_formatting import render_rich_runs_docx

        render_rich_runs_docx(
            paragraph,
            text,
            base_size_pt=base_size_pt,
            base_color=base_color,
            font_name=font_name,
            bold_default=bold_default,
            italic_default=italic_default,
        )

    def _render_structured_to_docx(
        self,
        doc: Any,
        sdoc: StructuredDocument,
        include_title: bool = True,
        theme_name: str = "university_technical_report",
        design_dna: dict[str, Any] | None = None,
        eq_temp_tracker: list[dict[str, Any]] | None = None,
    ) -> None:
        from docx.enum.table import WD_TABLE_ALIGNMENT
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls
        from docx.shared import Inches, Pt, RGBColor
        from core.doc_formatting import render_display_equations_katex, rich_text_to_plain_unicode
        from core.template_intel import get_designer_theme, hex_to_rgb_tuple

        th = get_designer_theme(theme_name)
        dna = design_dna or {}
        accent_hex = str(dna.get("accent_hex") or th.get("pdf_accent_hex") or th.get("accent_hex") or "#2F5D46").lstrip("#")
        accent_rgb = RGBColor(*hex_to_rgb_tuple(accent_hex, (47, 93, 70)))
        h_font = str(dna.get("heading_font") or th.get("heading_font") or "Segoe UI")
        b_font = str(dna.get("body_font") or th.get("body_font") or "Segoe UI")

        # Batch-render all display equations via bundled offline KaTeX + Chromium once
        math_exprs: list[str] = []
        for sec in sdoc.sections:
            for blk in sec.blocks:
                if blk.kind == "math_block" and str(blk.text or "").strip():
                    math_exprs.append(str(blk.text).strip())
        eq_rendered = render_display_equations_katex(math_exprs, text_hex="#181A18", font_px=34) if math_exprs else []
        if eq_temp_tracker is not None:
            for item in eq_rendered:
                if item:
                    eq_temp_tracker.append(item)
        eq_cursor = 0

        if include_title:
            tp = doc.add_paragraph()
            tp.paragraph_format.space_after = Pt(4)
            tr = tp.add_run(rich_text_to_plain_unicode(sdoc.title))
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
                    font_name=h_font,
                )

            for blk in sec.blocks:
                if blk.kind == "paragraph":
                    p = doc.add_paragraph()
                    p.paragraph_format.space_after = Pt(5)
                    p.paragraph_format.line_spacing = 1.15
                    self._add_inline_runs(p, blk.text, base_size_pt=10.5, font_name=b_font)

                elif blk.kind == "bullet_list":
                    for item in blk.items:
                        p = doc.add_paragraph(style="List Bullet")
                        p.paragraph_format.space_after = Pt(3)
                        self._add_inline_runs(p, item, base_size_pt=10.5, font_name=b_font)

                elif blk.kind == "numbered_list":
                    for item in blk.items:
                        p = doc.add_paragraph(style="List Number")
                        p.paragraph_format.space_after = Pt(3)
                        self._add_inline_runs(p, item, base_size_pt=10.5, font_name=b_font)

                elif blk.kind == "callout":
                    p = doc.add_paragraph()
                    p.paragraph_format.left_indent = Inches(0.35)
                    p.paragraph_format.space_before = Pt(4)
                    p.paragraph_format.space_after = Pt(6)
                    p._p.get_or_add_pPr().append(
                        parse_xml(
                            '<w:pBdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                            f'<w:left w:val="single" w:sz="16" w:space="6" w:color="{accent_hex[:6]}"/>'
                            "</w:pBdr>"
                        )
                    )
                    self._add_inline_runs(p, blk.text, base_size_pt=10.0, base_color=RGBColor(55, 60, 55), font_name=b_font)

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
                    eq_item = eq_rendered[eq_cursor] if eq_cursor < len(eq_rendered) else None
                    eq_cursor += 1
                    mp = doc.add_paragraph()
                    mp.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    mp.paragraph_format.space_before = Pt(4)
                    mp.paragraph_format.space_after = Pt(6)
                    if eq_item and Path(str(eq_item.get("path") or "")).is_file():
                        # Render crisp high-DPI KaTeX PNG sized cleanly (150 DPI equivalent max 5.2 in wide)
                        target_w_in = min(5.2, max(1.2, float(eq_item["width"]) / 155.0))
                        mp.add_run().add_picture(str(eq_item["path"]), width=Inches(target_w_in))
                    else:
                        # Clean styled Unicode callout box fallback (zero raw LaTeX delimiters/commands)
                        mp._p.get_or_add_pPr().append(
                            parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:fill="F4F1EA"/>')
                        )
                        self._add_inline_runs(
                            mp,
                            blk.text,
                            base_size_pt=11.5,
                            base_color=RGBColor(24, 28, 24),
                            italic_default=True,
                            font_name="Cambria Math",
                        )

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
        raw_title = str(params.get("title") or "").strip()
        content = str(params.get("content") or "")
        open_after = bool(params.get("open_app", False))

        # Reject genuinely empty/placeholder titles first, while regenerating leaked prompts cleanly
        from core.doc_formatting import build_validated_document_metadata, has_prompt_leakage, rich_text_to_plain_unicode
        if raw_title:
            is_ph_t, ph_t_reason = ContentValidator.is_placeholder(raw_title)
            if is_ph_t or ContentValidator.find_unresolved_templates(raw_title):
                return ToolResult(
                    success=False,
                    error=f"Rejected invalid title: {ph_t_reason or 'unresolved template variable'}",
                    data={"validation_status": "REJECTED"},
                )

        meta = build_validated_document_metadata(
            raw_title or Path(filename).stem.replace("_", " "),
            doc_type="docx",
            style="report",
            explicit_title=raw_title or Path(filename).stem.replace("_", " "),
        )
        title = meta.clean_title
        if has_prompt_leakage(Path(filename).stem.replace("_", " "))[0]:
            parent_p = Path(filename).parent
            new_fn = f"{meta.filename_stem}.docx"
            filename = str(parent_p / new_fn) if str(parent_p) not in ("", ".") else new_fn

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

        path = self._resolve_validated_path(filename, "write", default_dir=DOCUMENTS_DIR)
        if isinstance(path, ToolResult):
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        theme_name = str(params.get("theme") or "university_technical_report").strip()
        design_dna = (tpl_bp or {}).get("design_dna") if tpl_bp else None
        sdoc = parse_markdown_to_structured_doc(content, fallback_title=title, subject=title)
        # Enforce clean validated title & metadata (reject leaked heading # Title too)
        sdoc.title = build_validated_document_metadata(title, doc_type="docx", style="report", explicit_title=sdoc.title).clean_title
        short_hdr = meta.short_header
        valid_imgs = self._resolve_images_with_web_fallback(params, target_w=1200, target_h=750, core_subject=sdoc.title)
        eq_temp_imgs: list[dict[str, Any]] = []

        from safety.rollback import make_rollback_backup, snapshot_before_overwrite
        existed_before = path.exists()
        backup_path = make_rollback_backup(path) if existed_before else ""
        snapshot_before_overwrite(
            path,
            op_type="append" if append else "overwrite",
            detail=f"{'Appended to' if append else 'Overwrote'} {path.name}",
        )

        used_template = False

        def _render_docx_pass(target_sdoc: StructuredDocument) -> None:
            nonlocal used_template
            if tpl_path is not None and not append:
                from core.office_templates import populate_docx_from_template
                populate_docx_from_template(
                    tpl_path,
                    path,
                    sdoc.title,
                    target_sdoc,
                    lambda d, sd, include_title=True: self._render_structured_to_docx(
                        d, sd, include_title=include_title, theme_name=theme_name, design_dna=design_dna, eq_temp_tracker=eq_temp_imgs
                    ),
                    template_vars=tpl_vars,
                    images=valid_imgs,
                    blueprint=tpl_bp,
                )
                used_template = True
            elif append and path.exists():
                doc = Document(str(path))
                self._render_structured_to_docx(doc, target_sdoc, include_title=False, theme_name=theme_name, design_dna=design_dna, eq_temp_tracker=eq_temp_imgs)
                for im in valid_imgs:
                    cap = rich_text_to_plain_unicode(im.get("caption") or im.get("title") or "")
                    if cap:
                        doc.add_paragraph(cap)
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
                    fr = fp.add_run(f"ARIA Studio  •  {short_hdr}")
                    fr.font.name = str(th.get("body_font") or "Segoe UI")
                    fr.font.size = Pt(8.5)
                    fr.font.color.rgb = RGBColor(120, 125, 118)
                self._render_structured_to_docx(doc, target_sdoc, include_title=True, theme_name=theme_name, design_dna=design_dna, eq_temp_tracker=eq_temp_imgs)
                if valid_imgs:
                    doc.add_heading("Visuals & Diagrams", level=2)
                    for im in valid_imgs:
                        cap = rich_text_to_plain_unicode(im.get("caption") or im.get("title") or "")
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

        try:
            _render_docx_pass(sdoc)
            from core.template_intel import post_render_qa_audit
            qa_ok, qa_issues = post_render_qa_audit(path, "docx", template_mode=used_template)
            if not qa_ok and not append:
                # One bounded repair pass: strip any residual dangling clauses/markup cleanly and re-render
                from core.doc_formatting import has_dangling_clause_ending
                for sec in sdoc.sections:
                    sec.heading = rich_text_to_plain_unicode(sec.heading)
                    for blk in sec.blocks:
                        if blk.kind in ("paragraph", "callout"):
                            blk.text = rich_text_to_plain_unicode(blk.text)
                            if has_dangling_clause_ending(blk.text)[0]:
                                blk.text = re.sub(r"[,;:\-—\s]+$", "", blk.text) + "."
                        elif blk.kind in ("bullet_list", "numbered_list"):
                            fixed_items = []
                            for it in blk.items:
                                clean_it = rich_text_to_plain_unicode(it)
                                if has_dangling_clause_ending(clean_it)[0]:
                                    clean_it = re.sub(r"[,;:\-—\s]+$", "", clean_it) + "."
                                fixed_items.append(clean_it)
                            blk.items = fixed_items
                _render_docx_pass(sdoc)
                qa_ok, qa_issues = post_render_qa_audit(path, "docx", template_mode=used_template)
        finally:
            self._cleanup_temp_web_images(valid_imgs)
            self._cleanup_temp_web_images(eq_temp_imgs)

        file_size = path.stat().st_size

        # Independent disk verification + Phase 2 QA audit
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
                _restore_or_unlink(path, existed_before, backup_path)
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
                "used_template": used_template,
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
            word = None
            doc = None
            doc_created = False
            word_owned = False
            save_ok = False
            save_err = ""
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
                    doc_created = True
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
                                rng.Style = "Normal"
                                rng.Collapse(0)
                        elif blk.kind == "table" and blk.rows:
                            for row in blk.rows:
                                rng.InsertAfter(" | ".join(strip_inline_markdown(c) for c in row) + "\r")
                                rng.Style = "Normal"
                                rng.Collapse(0)

                full_text = str(doc.Content.Text or "").strip()
                wc = len(full_text.split())
                if wc < 20:
                    return ToolResult(success=False, error=f"COM verification failed: active Word document has insufficient text ({wc} words).", verified=False)

                saved_path = str(getattr(doc, "FullName", "") or "")
                try:
                    if saved_path or callable(getattr(doc, "Save", None)):
                        doc.Save()
                        save_ok = True
                    else:
                        save_err = "Active Word document has no saved file path or Save() method."
                except Exception as s_exc:
                    save_ok = False
                    save_err = str(s_exc)

                if not save_ok:
                    return ToolResult(
                        success=True,
                        output=f"Inserted {wc} words into open Word document '{doc.Name}', but save could not be verified: {save_err}",
                        data={
                            "filename": doc.Name,
                            "file_path": saved_path,
                            "word_count": wc,
                            "saved": False,
                            "save_error": save_err,
                            "app_opened": True,
                            "validation_status": "UNVERIFIED_SAVE",
                            "source_role": "modified_artifact",
                        },
                        verified=False,
                        verification_summary=f"Text inserted ({wc} words) but doc.Save() failed/unverified: {save_err}",
                        source_role="modified_artifact",
                    )

                return ToolResult(
                    success=True,
                    output=f"Inserted {wc} words and saved open Word document '{doc.Name}'.",
                    data={"filename": doc.Name, "file_path": saved_path, "word_count": wc, "saved": True, "app_opened": True, "validation_status": "PASSED", "source_role": "modified_artifact"},
                    verified=True,
                    verification_summary=f"Saved and verified {wc} words inside active Microsoft Word document '{doc.Name}'.",
                    source_role="modified_artifact",
                )
            finally:
                try:
                    if doc_created and not save_ok and doc is not None:
                        doc.Close(SaveChanges=False)
                except Exception:
                    pass
                try:
                    if word_owned and word is not None:
                        word.Quit()
                except Exception:
                    pass
                doc = None
                word = None
                pythoncom.CoUninitialize()
        except Exception as e:
            return ToolResult(success=False, error=f"Word COM edit failed: {e}", verified=False)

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
            # Allow legitimate "TBD"/"TODO" status cells while still rejecting placeholder sheets
            non_status_cells = [
                str(c).strip()
                for r in rows_data
                for c in r
                if c is not None and str(c).strip() and str(c).strip().upper() not in ("TBD", "TODO", "N/A", "NONE", "PENDING")
            ]
            flat_cells = " ".join(non_status_cells)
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
                    parsed_row = next(csv.reader([s]), [])
                    rows_data.append([c.strip() for c in parsed_row])

        if len(rows_data) < 2:
            return ToolResult(
                success=False,
                error="Excel generation requires at least a header row and 1 data row.",
                data={"validation_status": "REJECTED"},
            )

        path = self._resolve_validated_path(filename, "write", default_dir=DOCUMENTS_DIR)
        if isinstance(path, ToolResult):
            return path
        path.parent.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        try:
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

            def _is_summary_row(row_vals: list[Any]) -> bool:
                if not row_vals:
                    return False
                first_lbl = str(row_vals[0] or "").strip().lower()
                has_sum_lbl = bool(re.search(r"\b(?:total|grand\s+total|subtotal|sum|average|avg)\b", first_lbl))
                has_formula = any(isinstance(c, str) and c.strip().startswith("=") for c in row_vals)
                return has_sum_lbl and has_formula

            formula_count = 0
            numeric_cols: dict[int, int] = {}

            for r_idx, row in enumerate(rows_data, start=1):
                is_header = r_idx == 1
                row_is_total = (not is_header) and _is_summary_row(row)
                fill = header_fill if is_header else (total_fill if row_is_total else (zebra_fill if r_idx % 2 == 0 else white_fill))
                font = header_font if is_header else (bold_font if row_is_total else regular_font)

                for c_idx, raw_val in enumerate(row, start=1):
                    cell = ws.cell(row=r_idx, column=c_idx)
                    val: Any = raw_val
                    is_formula_cell = False
                    curr_fmt = ""
                    if not is_header and isinstance(raw_val, str):
                        curr_fmt = _extract_excel_currency_format(raw_val)
                        val, is_formula_cell = _sanitize_excel_cell_value(raw_val)
                        if is_formula_cell:
                            formula_count += 1
                    elif is_header and isinstance(raw_val, str) and raw_val.strip().startswith(("=", "+", "-", "@")):
                        val = "'" + raw_val.strip()
                    if not is_header and isinstance(val, (int, float)):
                        numeric_cols[c_idx] = numeric_cols.get(c_idx, 0) + 1

                    cell.value = val
                    if curr_fmt and isinstance(val, (int, float)):
                        cell.number_format = curr_fmt
                    cell.font = font
                    cell.fill = fill
                    cell.border = thin_border
                    is_num = isinstance(val, (int, float)) or is_formula_cell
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
                    if raw_data_col is not None and int(raw_data_col) in (0, 1):
                        data_col = min(num_cols, int(raw_data_col) + 1)
                cat_col = max(1, min(cat_col, num_cols))
                data_col = max(1, min(data_col, num_cols))
                if data_col == cat_col and numeric_cols:
                    cand_cols = [c for c in numeric_cols if c != cat_col]
                    if cand_cols:
                        data_col = cand_cols[0]

                # Only exclude the trailing row if it is genuinely a Total/Summary row (never drop data rows with per-row formulas!)
                last_is_summary = len(rows_data) > 2 and _is_summary_row(rows_data[-1])
                default_max_r = len(rows_data) - (1 if last_is_summary else 0)
                max_r = int(cfg.get("max_row") or default_max_r)
                max_r = max(2, min(max_r, len(rows_data)))
                if max_r > 2 and _is_summary_row(rows_data[max_r - 1]):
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

            from safety.rollback import make_rollback_backup, snapshot_before_overwrite
            existed_before = path.exists()
            backup_path = make_rollback_backup(path) if existed_before else ""
            snapshot_before_overwrite(path, op_type="overwrite", detail=f"Overwrote {path.name}")
            wb.save(str(path))
        finally:
            try:
                wb.close()
            except Exception:
                pass
        file_size = path.stat().st_size

        verify_wb = load_workbook(str(path), data_only=False)
        try:
            v_ws = verify_wb.active
            v_formulas = sum(
                1
                for row in v_ws.iter_rows(values_only=True)
                for val in row
                if isinstance(val, str) and val.startswith("=")
            )
            v_charts = len(getattr(v_ws, "_charts", []))
            v_max_row = v_ws.max_row
            v_max_col = v_ws.max_column
        finally:
            try:
                verify_wb.close()
            except Exception:
                pass
        if v_max_row < 2:
            _restore_or_unlink(path, existed_before, backup_path)
            return ToolResult(success=False, error="Post-save Excel verification failed: fewer than 2 rows.")

        app_opened = False
        window_title = ""
        if open_after:
            app_opened, window_title = self._open_file_and_verify(path, "excel")

        return ToolResult(
            success=True,
            output=f"Created and verified Excel workbook '{path.name}' at {path} ({v_max_row} rows, {v_max_col} cols, {v_formulas} formulas, {v_charts} charts, {file_size:,} bytes).",
            data={
                "file_path": str(path),
                "filename": path.name,
                "rows": v_max_row,
                "cols": v_max_col,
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
            verification_summary=f"Reopened XLSX on disk: {v_max_row} rows, {v_formulas} formulas, {v_charts} charts.",
        )

    # ── PowerPoint (.pptx) ────────────────────────────────────────────────────

    def _parse_pptx_slides(self, params: dict[str, Any], default_title: str) -> tuple[str, list[dict[str, Any]]]:
        """Parse slides from structured `slides` list or Markdown separating bullets, > callouts, $$ equations, and Speaker Notes."""
        from core.doc_formatting import rich_text_to_plain_unicode

        parsed_title = default_title
        slides_input = params.get("slides")
        content = str(params.get("content") or "")

        if isinstance(slides_input, str) and slides_input.strip().startswith("["):
            try:
                slides_input = json.loads(slides_input)
            except Exception:
                pass

        slides_data: list[dict[str, Any]] = []
        if isinstance(slides_input, list) and slides_input:
            for idx, item in enumerate(slides_input, start=1):
                if not isinstance(item, dict):
                    continue
                raw_pts = [str(p).strip() for p in (item.get("bullets") or item.get("points") or []) if str(p).strip()]
                pts: list[str] = []
                callouts: list[str] = [str(c).strip() for c in (item.get("callouts") or []) if str(c).strip()]
                eqs: list[str] = [str(e).strip() for e in (item.get("display_equations") or []) if str(e).strip()]
                for pt in raw_pts:
                    if pt.startswith("> "):
                        callouts.append(pt[2:].strip())
                    elif (pt.startswith("$$") and pt.endswith("$$") and len(pt) > 4) or (pt.startswith(r"\[") and pt.endswith(r"\]")):
                        eqs.append(pt[2:-2].strip())
                    else:
                        pts.append(pt)
                slides_data.append({
                    "slide_id": str(item.get("slide_id") or f"slide_{idx}"),
                    "title": rich_text_to_plain_unicode(str(item.get("title") or "").strip()),
                    "points": pts,
                    "callouts": callouts,
                    "display_equations": eqs,
                    "notes": str(item.get("notes") or "").strip(),
                    "visual_kind": str(item.get("visual_kind") or "").strip(),
                    "visual_query": str(item.get("visual_query") or "").strip(),
                    "visual_spec": item.get("visual_spec"),
                    "speaker_tag": str(item.get("speaker_tag") or "").strip(),
                })
            return parsed_title, slides_data

        curr: dict[str, Any] = {"slide_id": "slide_1", "title": "", "points": [], "callouts": [], "display_equations": [], "notes": ""}
        in_math = False
        math_buf: list[str] = []
        in_code = False
        code_buf: list[str] = []
        in_notes = False

        def _flush_slide() -> None:
            nonlocal curr
            if curr["title"] or curr["points"] or curr["callouts"] or curr["display_equations"]:
                slides_data.append(curr)
                curr = {
                    "slide_id": f"slide_{len(slides_data) + 1}",
                    "title": "",
                    "points": [],
                    "callouts": [],
                    "display_equations": [],
                    "notes": "",
                }

        for raw_ln in content.replace("\r\n", "\n").split("\n"):
            s = raw_ln.strip()
            # Keep fenced code blocks atomic so `##` comments or `---` inside code never shatter slides
            if s.startswith("```"):
                in_notes = False
                if in_code:
                    code_txt = "\n".join(code_buf).strip("\n")
                    if code_txt:
                        curr["points"].append(code_txt)
                    code_buf.clear()
                    in_code = False
                else:
                    in_code = True
                continue
            if in_code:
                code_buf.append(raw_ln.rstrip())
                continue
            if s.startswith("$$") or s == r"\[":
                in_notes = False
                if not in_math and s.startswith("$$") and s.endswith("$$") and len(s) > 4:
                    curr["display_equations"].append(s[2:-2].strip())
                    continue
                if in_math:
                    expr = " ".join(math_buf).strip()
                    if expr:
                        curr["display_equations"].append(expr)
                    math_buf.clear()
                    in_math = False
                else:
                    in_math = True
                    rest = s[2:].strip() if s.startswith("$$") else ""
                    if rest:
                        math_buf.append(rest)
                continue
            if in_math:
                if s.endswith("$$") or s == r"\]":
                    tail = s[:-2].strip() if s.endswith("$$") else ""
                    if tail:
                        math_buf.append(tail)
                    expr = " ".join(math_buf).strip()
                    if expr:
                        curr["display_equations"].append(expr)
                    math_buf.clear()
                    in_math = False
                elif s:
                    math_buf.append(s)
                continue

            if not s:
                in_notes = False
                continue

            if s.startswith("## ") or re.match(r"^Slide\s*\d+\s*[:\-]", s, re.I) or s == "---":
                in_notes = False
                _flush_slide()
                if s != "---":
                    header = re.sub(r"^(##\s*|Slide\s*\d+\s*[:\-]\s*)", "", s, flags=re.I).strip()
                    curr["title"] = rich_text_to_plain_unicode(header)
                continue

            if s.startswith("# "):
                in_notes = False
                if not params.get("title"):
                    parsed_title = rich_text_to_plain_unicode(s[2:].strip())
                continue

            m_notes = re.match(r"^(?:\*\*)?(?:speaker\s+notes?|presenter\s+notes?|notes?)(?:\*\*)?\s*:\s*(.*)$", s, re.I)
            if m_notes:
                in_notes = True
                note_body = m_notes.group(1).strip()
                if note_body:
                    curr["notes"] = (curr["notes"] + " " + note_body).strip()
                continue

            if s.startswith("> "):
                in_notes = False
                c_txt = s[2:].strip()
                if c_txt:
                    curr["callouts"].append(c_txt)
                continue

            if s.startswith(("### ", "#### ")):
                in_notes = False
                sub_h = re.sub(r"^#{3,6}\s+", "", s).strip()
                if sub_h:
                    curr["points"].append(f"**{rich_text_to_plain_unicode(sub_h)}**")
                continue

            if s.startswith(("- ", "* ", "• ")):
                in_notes = False
                b_txt = s[2:].strip()
                if b_txt.startswith("> "):
                    curr["callouts"].append(b_txt[2:].strip())
                elif b_txt:
                    curr["points"].append(b_txt)
                continue

            if re.match(r"^\d+[\.\)]\s+", s):
                in_notes = False
                b_txt = re.sub(r"^\d+[\.\)]\s+", "", s).strip()
                if b_txt:
                    curr["points"].append(b_txt)
                continue

            if in_notes:
                curr["notes"] = (curr["notes"] + " " + s).strip()
            elif not curr["title"]:
                curr["title"] = rich_text_to_plain_unicode(s)
            else:
                curr["points"].append(s)

        if in_code and code_buf:
            curr["points"].append("\n".join(code_buf).strip("\n"))
        if in_math and math_buf:
            curr["display_equations"].append(" ".join(math_buf).strip())
        _flush_slide()
        return parsed_title, [s for s in slides_data if s.get("title") or s.get("points") or s.get("callouts") or s.get("display_equations")]

    def _bind_slide_visuals_and_equations(
        self,
        slides_data: list[dict[str, Any]],
        params: dict[str, Any],
        *,
        core_subject: str,
        eq_text_hex: str,
        using_template: bool,
    ) -> list[dict[str, Any]]:
        """
        Bind visuals directly onto owning slide records by immutable slide_id (NEVER shifted queues)
        and batch-render display LaTeX equations cleanly via bundled offline KaTeX.
        """
        from core.doc_formatting import render_display_equations_katex
        from tools.web_images import build_grounded_visual_query, fetch_web_images

        temp_assets: list[dict[str, Any]] = []
        valid_imgs = self._collect_valid_images(params.get("images"))
        by_id = {im["slide_id"]: im for im in valid_imgs if im.get("slide_id")}
        by_num = {im["slide_number"]: im for im in valid_imgs if int(im.get("slide_number") or 0) >= 2}
        unmapped = [im for im in valid_imgs if not im.get("slide_id") and int(im.get("slide_number") or 0) < 2]

        def _is_structural_slide(s_rec: dict[str, Any]) -> bool:
            st = str(s_rec.get("title") or "").strip().lower()
            return any(tok in st for tok in ("agenda", "outline", "table of contents", "roadmap", "references", "thank you", "q&a"))

        # 1. Bind explicit caller images directly to owning slides
        for idx, s_rec in enumerate(slides_data, start=2):
            sid = str(s_rec.get("slide_id") or f"slide_{idx - 1}")
            s_rec["slide_id"] = sid
            if sid in by_id:
                s_rec["attached_image"] = by_id[sid]
            elif idx in by_num:
                s_rec["attached_image"] = by_num[idx]

        if unmapped:
            targets = [s for s in slides_data if not s.get("attached_image") and not _is_structural_slide(s)]
            if len(targets) < len(unmapped):
                targets = [s for s in slides_data if not s.get("attached_image")]
            for s_rec, im in zip(targets, unmapped):
                s_rec["attached_image"] = im

        # 2. Resolve per-slide visual plans (`visual_kind` / `visual_query` or legacy `image_queries`)
        raw_queries = params.get("image_queries") or []
        if isinstance(raw_queries, str) and raw_queries.strip():
            raw_queries = [raw_queries.strip()]
        query_queue = [q for q in (raw_queries if isinstance(raw_queries, list) else [])]

        fetched_count = 0
        max_web_per_deck = 3
        for s_rec in slides_data:
            if s_rec.get("attached_image") or _is_structural_slide(s_rec):
                continue
            v_kind = str(s_rec.get("visual_kind") or "").strip().lower()
            v_query = str(s_rec.get("visual_query") or "").strip()

            # Check explicit dict query entries mapped by slide_id first
            if not v_query and query_queue:
                matched_q = next(
                    (q for q in query_queue if isinstance(q, dict) and str(q.get("slide_id") or "") == s_rec["slide_id"]),
                    None,
                )
                if matched_q is not None:
                    query_queue.remove(matched_q)
                    v_kind = str(matched_q.get("visual_kind") or "web_photo")
                    v_query = str(matched_q.get("query") or "").strip()
                elif isinstance(query_queue[0], dict):
                    if not query_queue[0].get("slide_id"):
                        q_obj = query_queue.pop(0)
                        v_kind = str(q_obj.get("visual_kind") or "web_photo")
                        v_query = str(q_obj.get("query") or "").strip()
                else:
                    raw_q_str = str(query_queue.pop(0) or "").strip()
                    v_kind, v_query = build_grounded_visual_query(core_subject, s_rec.get("title", ""), s_rec.get("points") or [])
                    if raw_q_str and not v_query:
                        v_query = raw_q_str

            if v_kind == "none" or not v_query:
                continue

            if v_kind == "vector_diagram" and isinstance(s_rec.get("visual_spec"), dict):
                try:
                    from core.visual_export import render_component_to_png
                    png_p = render_component_to_png(s_rec["visual_spec"], theme="dark" if not using_template else "light")
                    if png_p and Path(png_p).is_file():
                        from PIL import Image as PILImage
                        with PILImage.open(png_p) as im:
                            pw, ph = im.size
                        asset = {"path": png_p, "width": pw, "height": ph, "title": s_rec.get("title") or "Diagram", "_temp_web_path": png_p}
                        s_rec["attached_image"] = asset
                        temp_assets.append(asset)
                        continue
                except Exception:
                    pass

            if fetched_count < max_web_per_deck and v_kind != "none":
                try:
                    fetched = fetch_web_images(
                        v_query,
                        count=1,
                        target_width=1200,
                        target_height=780,
                        core_subject=core_subject,
                    )
                except Exception as e:
                    logger.debug(f"Slide web photo enrichment skipped for {v_query!r}: {e}", "OFFICE")
                    fetched = []
                if fetched:
                    f_im = dict(fetched[0])
                    f_im["_temp_web_path"] = f_im.get("path", "")
                    s_rec["attached_image"] = f_im
                    temp_assets.append(f_im)
                    fetched_count += 1

        # 3. Batch-render any display equations across all slides once via offline KaTeX + Chromium
        if not using_template:
            eq_slots: list[tuple[dict[str, Any], str]] = []
            for s_rec in slides_data:
                for expr in (s_rec.get("display_equations") or [])[:1]:
                    if str(expr).strip():
                        eq_slots.append((s_rec, str(expr).strip()))
            if eq_slots:
                try:
                    rendered_eqs = render_display_equations_katex(
                        [expr for _, expr in eq_slots],
                        text_hex=eq_text_hex,
                        font_px=34,
                    )
                except Exception as e:
                    logger.debug(f"Batch KaTeX equation render skipped: {e}", "OFFICE")
                    rendered_eqs = []
                for (s_rec, expr), ren in zip(eq_slots, rendered_eqs):
                    if ren and Path(str(ren.get("path") or "")).is_file():
                        s_rec["_rendered_eq"] = ren
                        temp_assets.append(ren)
        return temp_assets

    def _create_pptx(self, params: dict[str, Any]) -> ToolResult:
        try:
            from pptx import Presentation
            from pptx.dml.color import RGBColor
            from pptx.enum.shapes import MSO_SHAPE
            from pptx.enum.text import PP_ALIGN
            from pptx.util import Inches, Pt
        except ImportError:
            return ToolResult(success=False, error="python-pptx is not installed.")

        from core.doc_formatting import (
            build_validated_document_metadata,
            fit_pptx_callout_box,
            has_dangling_clause_ending,
            has_prompt_leakage,
            make_short_header,
            render_rich_runs_pptx,
            rich_text_to_plain_unicode,
            step_title_font_size,
            synthesize_speaker_notes,
        )
        from core.template_intel import fit_slides_to_slot_budgets, get_designer_theme, hex_to_rgb_tuple, post_render_qa_audit

        filename = str(params.get("filename") or "presentation.pptx").strip()
        if not filename.lower().endswith(".pptx"):
            filename += ".pptx"
        if str(params.get("mode") or "").lower().strip() == "modify_slide":
            return self._modify_pptx_slide(filename, params)

        raw_title = str(params.get("title") or "").strip()
        content = str(params.get("content") or "")
        slides_input = params.get("slides")
        requested_slides = params.get("slide_count")
        open_after = bool(params.get("open_app", False))

        if raw_title:
            is_ph_t, ph_t_reason = ContentValidator.is_placeholder(raw_title)
            if is_ph_t or ContentValidator.find_unresolved_templates(raw_title):
                return ToolResult(success=False, error=f"Rejected invalid title: {ph_t_reason or 'unresolved template variable'}", data={"validation_status": "REJECTED"})

        if not (isinstance(slides_input, list) and slides_input) and not (isinstance(slides_input, str) and slides_input.strip().startswith("[")):
            bad_ph, ph_reason = ContentValidator.is_placeholder(content)
            if bad_ph:
                return ToolResult(success=False, error=f"Rejected PowerPoint content: {ph_reason}", data={"validation_status": "REJECTED"})

        fallback_meta = build_validated_document_metadata(
            raw_title or Path(filename).stem.replace("_", " "),
            doc_type="pptx",
            style="slides",
            explicit_title=raw_title or Path(filename).stem.replace("_", " "),
        )
        parsed_title, slides_data = self._parse_pptx_slides(params, fallback_meta.clean_title)
        if not slides_data:
            return ToolResult(success=False, error="No slide sections could be parsed from presentation content.", data={"validation_status": "REJECTED"})

        # Validate & sanitize final deck title, running header (<=45 chars), and leaked filenames
        meta = build_validated_document_metadata(
            raw_title or parsed_title or Path(filename).stem.replace("_", " "),
            doc_type="pptx",
            style="slides",
            explicit_title=parsed_title or raw_title,
        )
        title = meta.clean_title
        short_header = make_short_header(str(params.get("short_header") or meta.short_header), max_chars=45)
        if has_prompt_leakage(Path(filename).stem.replace("_", " "))[0]:
            parent_p = Path(filename).parent
            new_fn = f"{meta.filename_stem}.pptx"
            filename = str(parent_p / new_fn) if str(parent_p) not in ("", ".") else new_fn

        if requested_slides and isinstance(requested_slides, int) and requested_slides >= 2:
            target_content_slides = requested_slides - 1
            if len(slides_data) < target_content_slides:
                return ToolResult(
                    success=False,
                    error=f"PowerPoint slide count mismatch: requested {requested_slides} slides (need {target_content_slides} content slides + cover), parsed {len(slides_data)}.",
                    data={"requested_slides": requested_slides, "parsed_content_slides": len(slides_data), "validation_status": "COUNT_MISMATCH"},
                )

        path = self._resolve_validated_path(filename, "write", default_dir=DOCUMENTS_DIR)
        if isinstance(path, ToolResult):
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        tpl_path, tpl_bp = self._resolve_template_context(params, "pptx")
        tpl_vars = params.get("template_vars") if isinstance(params.get("template_vars"), dict) else {}
        th = get_designer_theme(str(params.get("theme") or "obsidian_executive"))

        # Bind visuals & equations directly onto slide records BEFORE box-fit splitting
        temp_assets = self._bind_slide_visuals_and_equations(
            slides_data,
            params,
            core_subject=title,
            eq_text_hex=th["text_hex"],
            using_template=(tpl_path is not None),
        )

        exact_limit = requested_slides if isinstance(requested_slides, int) and requested_slides >= 2 else None
        fitted_slides = fit_slides_to_slot_budgets(slides_data, exact_slide_limit=exact_limit)
        # Re-link _rendered_eq cleanly onto parent slides if present
        eq_by_sid = {str(s.get("slide_id")): s.get("_rendered_eq") for s in slides_data if s.get("_rendered_eq")}
        for fs in fitted_slides:
            sid = str(fs.get("slide_id") or "")
            if sid in eq_by_sid and fs.get("display_equations"):
                fs["_rendered_eq"] = eq_by_sid[sid]

        speaker_count = params.get("speaker_count")
        duration_mins = params.get("duration_minutes")
        pacing_note = ""
        if duration_mins and len(fitted_slides) > 0:
            mins_each = round(float(duration_mins) / float(len(fitted_slides) + 1), 1)
            pacing_note = f"~{mins_each} min"

        from safety.rollback import make_rollback_backup, snapshot_before_overwrite
        existed_before = path.exists()
        backup_path = make_rollback_backup(path) if existed_before else ""
        snapshot_before_overwrite(path, op_type="overwrite", detail=f"Overwrote {path.name}")

        def _write_deck(deck_slides: list[dict[str, Any]]) -> None:
            if tpl_path is not None:
                from core.office_templates import populate_pptx_from_template
                populate_pptx_from_template(
                    tpl_path,
                    path,
                    title,
                    deck_slides,
                    template_vars=tpl_vars,
                    images=None,
                    blueprint=tpl_bp,
                )
                return

            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)

            BG = RGBColor(*hex_to_rgb_tuple(th["bg_hex"], (20, 22, 20)))
            SURFACE = RGBColor(*hex_to_rgb_tuple(th["surface_hex"], (32, 36, 32)))
            INSET = RGBColor(*hex_to_rgb_tuple(th.get("inset_hex") or th["surface_hex"], (40, 45, 40)))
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

            bar = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.15), Inches(2.1), Inches(0.1), Inches(2.9))
            bar.fill.solid()
            bar.fill.fore_color.rgb = ACCENT
            bar.line.fill.background()

            tb = s1.shapes.add_textbox(Inches(1.55), Inches(2.0), Inches(10.6), Inches(3.3))
            tf = tb.text_frame
            tf.word_wrap = True
            cov_sz = step_title_font_size(title, 10.6, 2.2, h_font, start_pt=38.0)
            p1 = tf.paragraphs[0]
            render_rich_runs_pptx(p1, title, font_size_pt=cov_sz, color_rgb=IVORY, font_name=h_font, bold_default=True)

            sub_bits = ["ARIA Studio", f"{len(deck_slides) + 1} Slides"]
            if speaker_count and int(speaker_count) >= 2:
                sub_bits.append(f"{int(speaker_count)} Presenters")
            if duration_mins:
                sub_bits.append(f"{int(duration_mins)} Minutes")
            p2 = tf.add_paragraph()
            p2.text = "  •  ".join(sub_bits)
            p2.font.name = b_font
            p2.font.size = Pt(15)
            p2.font.color.rgb = ACCENT
            p2.space_before = Pt(18)

            try:
                s1.notes_slide.notes_text_frame.text = synthesize_speaker_notes(
                    {"title": title, "points": [s.get("title", "") for s in deck_slides[:5]]},
                    deck_title=title,
                    slide_index=1,
                    total_slides=len(deck_slides) + 1,
                    duration_per_slide=pacing_note,
                )
            except Exception:
                pass

            # Content Slides (strictly non-overlapping zones)
            for idx, s_data in enumerate(deck_slides, start=2):
                slide = prs.slides.add_slide(blank)
                bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
                bg.fill.solid()
                bg.fill.fore_color.rgb = BG
                bg.line.fill.background()

                # Zone 1: Running Header (single line <= 45 chars, zero overlap with title)
                num_box = slide.shapes.add_textbox(Inches(0.85), Inches(0.28), Inches(11.63), Inches(0.32))
                np = num_box.text_frame.paragraphs[0]
                np.text = f"{idx - 1:02d} / {len(deck_slides):02d}  •  {short_header}"
                np.font.name = b_font
                np.font.size = Pt(10)
                np.font.color.rgb = ACCENT

                # Zone 2: Slide Title (step-sized cleanly above card top=1.74")
                s_title = rich_text_to_plain_unicode(s_data.get("title") or f"Section {idx - 1}")
                hdr = slide.shapes.add_textbox(Inches(0.85), Inches(0.64), Inches(11.63), Inches(0.92))
                htf = hdr.text_frame
                htf.word_wrap = True
                t_sz = step_title_font_size(s_title, 11.63, 0.92, h_font, start_pt=24.5)
                hp = htf.paragraphs[0]
                render_rich_runs_pptx(hp, s_title, font_size_pt=t_sz, color_rgb=IVORY, font_name=h_font, bold_default=True)

                # Zone 3 & 4: Content Card (+ optional Right Visual Frame)
                paired_im = s_data.get("attached_image")
                has_visual = bool(paired_im and Path(str(paired_im.get("path") or "")).is_file())
                card_left = 0.85
                card_top = 1.74
                card_h = 4.88
                card_w = 6.05 if has_visual else 11.63
                card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(card_left), Inches(card_top), Inches(card_w), Inches(card_h))
                card.fill.solid()
                card.fill.fore_color.rgb = SURFACE
                card.line.color.rgb = BORDER

                callouts = list(s_data.get("callouts") or [])
                display_eqs = list(s_data.get("display_equations") or [])
                ren_eq = s_data.get("_rendered_eq")

                interior_bottom = card_top + card_h - 0.14  # 6.48"
                callout_top = interior_bottom
                callout_overflow_extra: list[str] = []
                if callouts:
                    co_fit = fit_pptx_callout_box(callouts[0], card_w - 0.65, font_name=b_font)
                    co_txt = str(co_fit.get("text") or callouts[0]).strip()
                    callout_h = float(co_fit.get("box_height_in") or s_data.get("callout_height_in") or 0.72)
                    co_font_pt = float(co_fit.get("font_size_pt") or s_data.get("callout_font_pt") or 12.0)
                    if co_fit.get("overflow_note"):
                        callout_overflow_extra.append(str(co_fit["overflow_note"]))
                    callout_top = interior_bottom - callout_h
                    co_bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(card_left + 0.25), Inches(callout_top), Inches(0.08), Inches(callout_h))
                    co_bar.fill.solid()
                    co_bar.fill.fore_color.rgb = ACCENT
                    co_bar.line.fill.background()

                    co_box = slide.shapes.add_textbox(Inches(card_left + 0.40), Inches(callout_top + 0.04), Inches(card_w - 0.65), Inches(callout_h - 0.06))
                    cotf = co_box.text_frame
                    cotf.word_wrap = True
                    cop = cotf.paragraphs[0]
                    render_rich_runs_pptx(cop, co_txt, font_size_pt=co_font_pt, color_rgb=IVORY, font_name=b_font, bold_default=False)
                    interior_bottom = callout_top - 0.12

                if display_eqs:
                    eq_h = 0.88
                    eq_top = interior_bottom - eq_h
                    eq_box_w = card_w - 0.60
                    eq_box_left = card_left + 0.30
                    if ren_eq and Path(str(ren_eq.get("path") or "")).is_file():
                        asp_eq = float(ren_eq["width"]) / float(max(1, ren_eq["height"]))
                        eh = min(eq_h - 0.06, 0.78)
                        ew = eh * asp_eq
                        if ew > eq_box_w - 0.2:
                            ew = eq_box_w - 0.2
                            eh = ew / asp_eq
                        slide.shapes.add_picture(
                            str(ren_eq["path"]),
                            Inches(eq_box_left + (eq_box_w - ew) / 2.0),
                            Inches(eq_top + (eq_h - eh) / 2.0),
                            width=Inches(ew),
                            height=Inches(eh),
                        )
                    else:
                        eq_tb = slide.shapes.add_textbox(Inches(eq_box_left), Inches(eq_top + 0.06), Inches(eq_box_w), Inches(eq_h - 0.10))
                        eqtf = eq_tb.text_frame
                        eqtf.word_wrap = True
                        eqp = eqtf.paragraphs[0]
                        eqp.alignment = PP_ALIGN.CENTER
                        render_rich_runs_pptx(eqp, display_eqs[0], font_size_pt=14.0, color_rgb=ACCENT, font_name="Cambria Math", italic_default=True)
                    interior_bottom = eq_top - 0.12

                bullet_h = max(1.0, interior_bottom - 1.90)
                c_box = slide.shapes.add_textbox(Inches(card_left + 0.28), Inches(1.90), Inches(card_w - 0.56), Inches(bullet_h))
                ctf = c_box.text_frame
                ctf.word_wrap = True
                points = list(s_data.get("points") or []) or ([s_title] if not callouts and not display_eqs else [])
                pt_sz = float(s_data.get("font_size_pt") or (14.5 if has_visual else 15.0))
                if has_visual and pt_sz > 14.5:
                    pt_sz = 14.5
                for p_i, pt_text in enumerate(points):
                    cp = ctf.paragraphs[0] if p_i == 0 else ctf.add_paragraph()
                    cp.space_before = Pt(7 if has_visual else 8) if p_i > 0 else Pt(0)
                    cp.line_spacing = 1.18
                    render_rich_runs_pptx(
                        cp,
                        pt_text,
                        font_size_pt=pt_sz,
                        color_rgb=IVORY,
                        font_name=b_font,
                        prefix="•  ",
                        prefix_color_rgb=ACCENT,
                    )

                if has_visual and paired_im:
                    asp = float(paired_im["width"]) / float(max(1, paired_im["height"]))
                    box_w, box_h = 5.26, 4.88
                    pw = box_w
                    ph = pw / asp
                    if ph > box_h:
                        ph = box_h
                        pw = ph * asp
                    pl = 7.22 + (box_w - pw) / 2.0
                    ptop = 1.74 + (4.88 - ph) / 2.0
                    slide.shapes.add_picture(str(paired_im["path"]), Inches(pl), Inches(ptop), width=Inches(pw), height=Inches(ph))

                # Zone 5: Footer
                footer_box = slide.shapes.add_textbox(Inches(0.85), Inches(6.92), Inches(11.63), Inches(0.30))
                fp = footer_box.text_frame.paragraphs[0]
                sp_tag = str(s_data.get("speaker_tag") or "").strip()
                fp.text = f"ARIA Studio  •  {sp_tag}" if sp_tag else "ARIA Studio"
                fp.font.name = b_font
                fp.font.size = Pt(9.5)
                fp.font.color.rgb = MUTED

                # Zone 6: Substantive Speaker Notes
                try:
                    notes_payload = s_data
                    if callout_overflow_extra:
                        merged_ov = list(s_data.get("overflow_notes") or [])
                        for ov in callout_overflow_extra:
                            if ov not in merged_ov:
                                merged_ov.append(ov)
                        notes_payload = {**s_data, "overflow_notes": merged_ov}
                    slide.notes_slide.notes_text_frame.text = synthesize_speaker_notes(
                        notes_payload,
                        deck_title=title,
                        slide_index=idx,
                        total_slides=len(deck_slides) + 1,
                        duration_per_slide=pacing_note,
                    )
                except Exception:
                    pass

            prs.save(str(path))

        try:
            _write_deck(fitted_slides)
            qa_ok, qa_issues = post_render_qa_audit(path, "pptx", template_mode=(tpl_path is not None))
            if not qa_ok:
                # Bounded 1-shot deterministic repair pass: plain-Unicode sanitize + complete-sentence cleanup + tighten font
                repaired: list[dict[str, Any]] = []
                for fs in fitted_slides:
                    r_pts: list[str] = []
                    for pt in fs.get("points") or []:
                        cpt = rich_text_to_plain_unicode(pt)
                        if has_dangling_clause_ending(cpt)[0]:
                            cpt = re.sub(r"[,;:\-—\s]+$", "", cpt).strip()
                            if cpt and not cpt.endswith((".", "!", "?")):
                                cpt += "."
                        if cpt:
                            r_pts.append(cpt)
                    r_cos = [rich_text_to_plain_unicode(c) for c in (fs.get("callouts") or [])]
                    repaired.append({
                        **fs,
                        "title": rich_text_to_plain_unicode(fs.get("title") or "Overview"),
                        "points": r_pts,
                        "callouts": [re.sub(r"[,;:\-—\s]+$", "", c) + ("." if c and not c.endswith((".", "!", "?")) else "") for c in r_cos if c],
                        "_cap_font_size_pt": max(12.0, float(fs.get("font_size_pt") or 14.0) - 1.0),
                    })
                fitted_slides = fit_slides_to_slot_budgets(repaired, exact_slide_limit=exact_limit)
                _write_deck(fitted_slides)
                qa_ok, qa_issues = post_render_qa_audit(path, "pptx", template_mode=(tpl_path is not None))
        finally:
            self._cleanup_temp_web_images(temp_assets)
            self._cleanup_temp_web_images(list(params.get("images") or []))

        file_size = path.stat().st_size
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
        count_mismatch = (
            requested_slides
            and isinstance(requested_slides, int)
            and requested_slides >= 2
            and total_slides != requested_slides
        )
        if not qa_ok or bad_post or empty_slides > 0 or count_mismatch:
            _restore_or_unlink(path, existed_before, backup_path)
            if count_mismatch:
                err_msg = f"slide count mismatch (expected {requested_slides}, generated {total_slides})"
            else:
                err_msg = "; ".join(qa_issues) if not qa_ok else (post_reason or f"{empty_slides} empty slide(s)")
            return ToolResult(
                success=False,
                error=f"Post-save PPTX verification failed: {err_msg}",
                data={"validation_status": "FAILED", "qa_issues": qa_issues, "slides": total_slides},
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
                "title": title,
                "short_header": short_header,
                "slides": total_slides,
                "embedded_images": pic_shapes,
                "used_template": tpl_path is not None,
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
        from core.doc_formatting import render_rich_runs_pptx, rich_text_to_plain_unicode

        path = self._resolve_validated_path(filename, "write", default_dir=DOCUMENTS_DIR)
        if isinstance(path, ToolResult):
            return path
        if not path.is_file():
            return ToolResult(success=False, error=f"Presentation '{path.name}' not found on disk.")
        slide_num = int(params.get("slide_number") or 1)
        new_title = rich_text_to_plain_unicode(str(params.get("title") or "").strip())
        raw_content = str(params.get("content") or "")
        bullets = [
            re.sub(r"^(?:[\-\*•]\s+|\d+[\.\)]\s+)", "", ln.strip()).strip()
            for ln in raw_content.splitlines()
            if ln.strip()
        ]
        prs = Presentation(str(path))
        if slide_num < 1 or slide_num > len(prs.slides):
            return ToolResult(success=False, error=f"Slide {slide_num} out of bounds (deck has {len(prs.slides)} slides).")

        slide = prs.slides[slide_num - 1]
        dark_bg = _slide_bg_is_dark(slide)
        fg_color = RGBColor(233, 229, 219) if dark_bg else RGBColor(28, 32, 28)
        accent_color = RGBColor(200, 170, 118) if dark_bg else RGBColor(47, 93, 70)
        txt_shapes = [sh for sh in slide.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
        body_shapes = [sh for sh in txt_shapes if not (float(sh.top) / 914400.0 < 0.6 and "•" in sh.text_frame.text)]
        target_hdr = body_shapes[0] if body_shapes else (txt_shapes[0] if txt_shapes else None)
        target_body = body_shapes[1] if len(body_shapes) > 1 else None

        if target_hdr is not None and new_title:
            htf = target_hdr.text_frame
            htf.clear()
            render_rich_runs_pptx(htf.paragraphs[0], new_title, font_size_pt=24.0, color_rgb=fg_color, font_name="Segoe UI", bold_default=True)
        if target_body is not None and bullets:
            tf = target_body.text_frame
            tf.clear()
            for bi, b in enumerate(bullets[:7]):
                cp = tf.paragraphs[0] if bi == 0 else tf.add_paragraph()
                render_rich_runs_pptx(cp, b, font_size_pt=15.0, color_rgb=fg_color, font_name="Segoe UI", prefix="•  ", prefix_color_rgb=accent_color)

        mod_imgs = self._resolve_images_with_web_fallback(params, target_w=1000, target_h=680)
        try:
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
                    slide.shapes.add_picture(im0["path"], Inches(7.22), Inches(1.74), width=Inches(4.7))

            from safety.rollback import snapshot_before_overwrite
            snapshot_before_overwrite(path, op_type="modify_slide", detail=f"Modified slide {slide_num} in {path.name}")
            prs.save(str(path))
        finally:
            self._cleanup_temp_web_images(mod_imgs)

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
    def _pdf_markup(text: str, *, mono_font: str = "Courier", indic_font: str = "") -> str:
        """Normalize LaTeX math to clean Unicode first, escape XML entities ONCE, then apply ReportLab inline tags."""
        from core.doc_formatting import rich_text_to_plain_unicode
        # Convert math delimiters/commands while keeping bold/italic/code for ReportLab inline tags
        s = str(text or "")
        s = re.sub(r"\$\$(.+?)\$\$", lambda m: rich_text_to_plain_unicode(m.group(0)), s, flags=re.DOTALL)
        s = re.sub(r"(?<!\$)\$([^$\n]{1,220}?)\$(?!\$)", lambda m: rich_text_to_plain_unicode(m.group(0)), s)
        esc = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        esc = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", esc)
        # Require non-whitespace immediately inside `*...*` so `2 * 3 * 4` is never mangled into italics
        esc = re.sub(r"(?<!\*)\*(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)", r"<i>\1</i>", esc)
        esc = re.sub(r"`([^`\n]+)`", rf"<font name='{mono_font}'>\1</font>", esc)
        if indic_font and indic_font != "AriaSans":
            esc = _DEVANAGARI_INDIC_RUN_RE.sub(rf"<font name='{indic_font}'>\1</font>", esc)
        return esc

    @staticmethod
    def _prepare_rl_image(img_path: str, temp_tracker: list[dict[str, Any]]) -> str:
        """Convert .webp (unsupported natively by ReportLab) or unusual formats to temporary PNG via Pillow."""
        p = Path(img_path)
        if p.suffix.lower() not in (".webp", ".bmp", ".tiff", ".tif", ".avif"):
            return img_path
        from config import TEMP_DIR
        from PIL import Image as PILImage
        import uuid

        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        out_png = TEMP_DIR / f"rl_img_{uuid.uuid4().hex[:10]}.png"
        with PILImage.open(p) as im:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = PILImage.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                bg.save(str(out_png), format="PNG")
            else:
                im.convert("RGB").save(str(out_png), format="PNG")
        temp_tracker.append({"_temp_web_path": str(out_png)})
        return str(out_png)

    def _create_pdf(self, params: dict[str, Any]) -> ToolResult:
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import A4, letter
            from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
            from reportlab.lib.units import inch
            from reportlab.platypus import Image as RLImage, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle
        except ImportError:
            return ToolResult(success=False, error="reportlab is not installed.")

        from core.doc_formatting import build_validated_document_metadata, has_prompt_leakage

        raw_fname = str(params.get("filename") or "document.pdf").strip()
        raw_title = str(params.get("title") or "").strip()
        stem_candidate = Path(raw_fname).stem
        meta = build_validated_document_metadata(
            str(params.get("command") or params.get("topic") or raw_title or stem_candidate),
            doc_type="pdf",
            style=str(params.get("style") or "notes"),
            explicit_title=raw_title,
        )
        filename = raw_fname
        if (
            not raw_fname
            or Path(raw_fname).name.lower() in ("document.pdf", "doc.pdf")
            or has_prompt_leakage(stem_candidate.replace("_", " "))[0]
            or len(stem_candidate) > 48
        ):
            parent_part = str(Path(raw_fname).parent)
            clean_name = f"{meta.filename_stem}.pdf"
            filename = str(Path(parent_part) / clean_name) if parent_part not in ("", ".") else clean_name
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"
        if not raw_title or has_prompt_leakage(raw_title)[0] or len(raw_title) > 85:
            title = meta.clean_title
        else:
            title = raw_title
        content = str(params.get("content") or "")
        open_after = bool(params.get("open_app", False))

        val = ContentValidator.validate_office_input(content, title=title, doc_type="pdf")
        tpl_path, tpl_bp = self._resolve_template_context(params, "pdf")
        tpl_vars = params.get("template_vars") if isinstance(params.get("template_vars"), dict) else {}
        is_acroform = bool(tpl_bp and tpl_bp.get("template_mode") == "acroform" and tpl_vars)
        if not is_acroform and not val.is_valid:
            return ToolResult(success=False, error=f"Rejected PDF content: {'; '.join(val.detected_issues)}")

        path = self._resolve_validated_path(filename, "write", default_dir=DOCUMENTS_DIR)
        if isinstance(path, ToolResult):
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        valid_imgs = self._resolve_images_with_web_fallback(
            params,
            target_w=1200,
            target_h=750,
            core_subject=meta.clean_title or title,
        )
        sdoc = parse_markdown_to_structured_doc(content, fallback_title=title, subject=meta.clean_title)

        from safety.rollback import make_rollback_backup, snapshot_before_overwrite
        existed_before = path.exists()
        backup_path = make_rollback_backup(path) if existed_before else ""
        snapshot_before_overwrite(path, op_type="overwrite", detail=f"Overwrote {path.name}")

        used_engine = "studio"
        studio_ok = False
        rl_temp_imgs: list[dict[str, Any]] = []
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
                    logger.warning(f"render_studio_pdf failed ({_msg}); falling back to ReportLab.", "OFFICE")

            if not studio_ok:
                from reportlab.platypus import HRFlowable
                used_engine = "reportlab"
                base_font, bold_font, italic_font, indic_font, mono_font = _register_pdf_unicode_fonts()
                use_unicode = (base_font != "Helvetica")
                styles = getSampleStyleSheet()
                title_style = ParagraphStyle("AriaTitle", parent=styles["Heading1"], fontName=bold_font, fontSize=20, leading=24, spaceAfter=14, textColor=colors.HexColor("#141614"))
                h2_style = ParagraphStyle("AriaH2", parent=styles["Heading2"], fontName=bold_font, fontSize=14, leading=18, spaceBefore=10, spaceAfter=6, textColor=colors.HexColor("#202420"))
                h3_style = ParagraphStyle("AriaH3", parent=styles["Heading3"], fontName=bold_font, fontSize=12, leading=15, spaceBefore=7, spaceAfter=4, textColor=colors.HexColor("#3A403A"))
                body_style = ParagraphStyle("AriaBody", parent=styles["BodyText"], fontName=base_font, fontSize=10.5, leading=15, spaceAfter=6, textColor=colors.HexColor("#222222"))
                callout_style = ParagraphStyle("AriaCallout", parent=body_style, fontName=italic_font, leftIndent=12, textColor=colors.HexColor("#2F362F"))
                caption_style = ParagraphStyle("AriaCaption", parent=body_style, fontName=bold_font, spaceAfter=3)
                cell_style = ParagraphStyle("AriaCell", parent=styles["BodyText"], fontName=base_font, fontSize=9.0, leading=12, textColor=colors.HexColor("#222222"))
                hdr_cell_style = ParagraphStyle("AriaHdrCell", parent=styles["BodyText"], fontName=bold_font, fontSize=9.0, leading=12, textColor=colors.HexColor("#E9E5DB"))
                code_style = ParagraphStyle("AriaCode", parent=styles["Code"], fontName=mono_font, fontSize=8.5, leading=11.5, leftIndent=12, backColor=colors.HexColor("#F4F1EA"))

                def safe_para(raw: str, st: ParagraphStyle) -> Paragraph:
                    clean_raw = str(raw or "") if use_unicode else _transliterate_for_helvetica(raw)
                    try:
                        return Paragraph(self._pdf_markup(clean_raw, mono_font=mono_font, indic_font=indic_font if use_unicode else ""), st)
                    except Exception:
                        plain = clean_raw.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                        return Paragraph(plain, st)

                def _safe_pre(raw: str) -> Preformatted:
                    txt = str(raw or "") if use_unicode else _transliterate_for_helvetica(raw)
                    st = code_style
                    if use_unicode and indic_font and _DEVANAGARI_INDIC_RUN_RE.search(txt):
                        st = ParagraphStyle("AriaCodeIndic", parent=code_style, fontName=indic_font)
                    elif use_unicode and not txt.isascii() and base_font != "Helvetica":
                        st = ParagraphStyle("AriaCodeUni", parent=code_style, fontName=base_font)
                    return Preformatted(txt, st)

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
                                bullet_glyph = "• " if use_unicode else "* "
                                story.append(safe_para(f"{bullet_glyph}{item}", body_style))
                        elif blk.kind == "numbered_list":
                            for idx, item in enumerate(blk.items, 1):
                                story.append(safe_para(f"{idx}. {item}", body_style))
                        elif blk.kind == "callout":
                            story.append(safe_para(blk.text, callout_style))
                        elif blk.kind == "divider":
                            story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#D6D0C4"), spaceBefore=4, spaceAfter=6))
                        elif blk.kind == "code_block":
                            story.append(_safe_pre(blk.text))
                            story.append(Spacer(1, 0.08 * inch))
                        elif blk.kind == "math_block":
                            from core.doc_formatting import rich_text_to_plain_unicode
                            story.append(_safe_pre(rich_text_to_plain_unicode(blk.text)))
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
                    story.append(safe_para("Visuals & Diagrams", h2_style))
                    for im in valid_imgs:
                        cap = im.get("caption") or im.get("title")
                        if cap:
                            story.append(safe_para(str(cap), caption_style))
                        max_w = 6.2 * inch
                        max_h = 4.2 * inch
                        asp = float(im["width"]) / float(max(1, im["height"]))
                        draw_w = max_w
                        draw_h = draw_w / asp
                        if draw_h > max_h:
                            draw_h = max_h
                            draw_w = draw_h * asp
                        rl_path = self._prepare_rl_image(im["path"], rl_temp_imgs)
                        story.append(RLImage(rl_path, width=draw_w, height=draw_h))
                        story.append(Spacer(1, 0.14 * inch))

                page_sz = letter if str(params.get("page_size") or "A4").strip().lower() == "letter" else A4
                doc = SimpleDocTemplate(str(path), pagesize=page_sz, title=sdoc.title)
                doc.build(story)
        finally:
            self._cleanup_temp_web_images(valid_imgs)
            self._cleanup_temp_web_images(rl_temp_imgs)

        file_size = path.stat().st_size

        import pypdf
        from core.template_intel import post_render_qa_audit
        pdf_code_blocks = [
            blk.text for sec in sdoc.sections for blk in sec.blocks if blk.kind == "code_block" and blk.text
        ]
        qa_ok, qa_issues = post_render_qa_audit(path, "pdf", code_blocks=pdf_code_blocks)
        reader = pypdf.PdfReader(str(path))
        pages = len(reader.pages)
        extracted = " ".join((p.extract_text() or "").strip() for p in reader.pages)
        # Do NOT delete valid short PDFs — only fail/restore when unreadable, 0 pages, empty, or QA failed
        if not is_acroform and (not qa_ok or pages < 1 or not extracted.strip()):
            _restore_or_unlink(path, existed_before, backup_path)
            err_msg = "; ".join(f"`{iss}`" if "$" in iss or "\\" in iss else iss for iss in qa_issues) if not qa_ok else "empty or unreadable PDF"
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
            output=f"Created and verified PDF '{path.name}' at {path} ({pages} pages, {len(extracted.split())} words, {file_size:,} bytes, engine={used_engine}).",
            data={"file_path": str(path), "filename": path.name, "pages": pages, "pdf_engine": used_engine, "embedded_images": len(valid_imgs), "size": file_size, "validation_status": "PASSED", "app_opened": app_opened, "source_role": "created_artifact"},
            verified=True,
            verification_summary=f"Reopened PDF on disk: {pages} pages, {len(extracted.split())} words.",
            source_role="created_artifact",
        )

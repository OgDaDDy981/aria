"""
ARIA — Unified Document Intelligence, Structure Extraction & Coverage Engine (v1.0)
Shared authoritative document parser used across:
  - Chat attachments & multi-question solving pipelines
  - Visualization & spreadsheet grounding
  - Follow-up context persistence
  - Knowledge Vault indexing & ARIA Studio inspection

Handles .pdf, .docx, .txt, .md, .csv, .xlsx, .json, .pptx, and source code cleanly
without inventing unreadable scan contents.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import json
import re
import shutil
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any


TEXT_DOC_EXTS = {
    ".txt", ".md", ".markdown", ".log", ".ini", ".cfg", ".conf", ".env.example",
    ".py", ".c", ".cpp", ".cc", ".h", ".hpp", ".java", ".js", ".ts", ".jsx", ".tsx",
    ".html", ".css", ".scss", ".sql", ".yaml", ".yml", ".toml", ".xml", ".sh", ".ps1",
}
SPREADSHEET_EXTS = {".csv", ".xlsx"}
OFFICE_OR_PDF_EXTS = {".pdf", ".docx", ".pptx"}
SUPPORTED_DOC_EXTS = TEXT_DOC_EXTS | SPREADSHEET_EXTS | OFFICE_OR_PDF_EXTS | {".json"}

_EXPLICIT_SECTION_RE = re.compile(
    r"^\s*(?:#{1,4}\s*(.+)|((?:tutorial|chapter|section|part|unit|module|worksheet|lab|appendix)"
    r"(?:\s*[:#\-]\s*|\s+)(?:\d+(?:\.\d+)*|[IVXLCDM]+|[A-Za-z](?![a-z]))(?:[\s:.\-]*[^\n]{0,90})?))\s*$",
    re.IGNORECASE,
)
_QUESTION_ITEM_RE = re.compile(
    r"^\s*(?:(?:Question|Problem|Exercise|Task|Item|Q)\s*#?\s*(\d{1,3})(?:\s*\(([a-z]|[ivx]{1,4})\)|([a-z]))?\s*[.):\s\-]+|(\d{1,3})(?:\s*\(([a-z]|[ivx]{1,4})\))?[.)]\s+(?=\S))(.*)$",
    re.IGNORECASE,
)
_QUESTION_NOSPACE_SEQ_RE = re.compile(
    r"^\s*(\d{1,3})(?:\s*\(([a-z]|[ivx]{1,4})\))?[.)](?=[A-Za-z(])(.*)$"
)
_STRICT_ROMAN_RE = re.compile(
    r"^(?=[ivxlcdm]+$)m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$",
    re.IGNORECASE,
)
_SECTION_KEYWORD_PAT = r"(?:tutorial|chapter|section|part|unit|module|worksheet|lab|appendix)"

# File-stat-validated bounded extraction cache: (resolved_path, mtime_ns, size, sig) -> extracted descriptor
_DOC_EXTRACT_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_DOC_CACHE_LOCK = threading.Lock()
_DOC_CACHE_LIMIT = 24

_BINARY_EXTS = frozenset({
    ".exe", ".dll", ".so", ".dylib", ".pyd", ".pyc", ".pyo", ".bin", ".obj", ".o", ".a", ".lib",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tiff", ".tif", ".psd",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".jar", ".whl",
    ".db", ".sqlite", ".sqlite3", ".mdb", ".parquet", ".pickle", ".pkl", ".wasm",
    ".mp3", ".mp4", ".wav", ".flac", ".avi", ".mov", ".mkv", ".woff", ".woff2", ".ttf", ".otf",
})
_BINARY_MAGIC_PREFIXES = (
    b"MZ",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"PK\x03\x04",
    b"SQLite format 3\x00",
    b"\x7fELF",
    b"Rar!\x1a\x07",
    b"7z\xbc\xaf\x27\x1c",
    b"\x1f\x8b",
)


def _looks_binary_file(file_path: Path) -> bool:
    if file_path.suffix.lower() in _BINARY_EXTS:
        return True
    try:
        with open(file_path, "rb") as fh:
            head = fh.read(4096)
    except Exception:
        return False
    if not head:
        return False
    if b"\x00" in head:
        return True
    return any(head.startswith(sig) for sig in _BINARY_MAGIC_PREFIXES)


def _normalize_text(txt: str) -> str:
    txt = str(txt or "").replace("\r\n", "\n").replace("\r", "\n")
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _detect_tesseract() -> str:
    """Return tesseract binary path only if already installed locally (never install tools)."""
    return shutil.which("tesseract") or ""


def _doc_slug(p: Path) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "", p.stem.lower())[:12] or "doc"
    digest = hashlib.sha1(str(p).encode("utf-8", errors="ignore")).hexdigest()[:6]
    return f"{stem}_{digest}"


def _is_safe_attachment_path(p: Path) -> tuple[bool, str]:
    """Validate attachment path against blocked system/credential directories and sandbox boundaries."""
    try:
        resolved = p.resolve()
    except Exception as exc:
        return False, f"Invalid attachment path: {exc}"
    try:
        from config import ALLOWED_USER_ROOTS, BLOCKED_PATHS, BLOCKED_PATH_PATTERNS
        from memory.database import db
    except Exception as exc:
        return False, f"Security configuration unavailable for attachment check: {exc}"

    upper = str(resolved).upper()
    for blocked in BLOCKED_PATHS:
        if upper.startswith(blocked.upper()):
            return False, f"Attachment path '{p.name}' is inside a protected system directory."
    for pat in BLOCKED_PATH_PATTERNS:
        if pat.upper() in upper:
            return False, f"Attachment path '{p.name}' matches a protected credential path."

    try:
        sandbox_on = bool(db.get_pref("sandbox_enabled", True))
    except Exception:
        sandbox_on = True
    if not sandbox_on:
        return True, "OK"

    allowed_roots = [r.resolve() for r in ALLOWED_USER_ROOTS]
    sys_tmp = Path(tempfile.gettempdir()).resolve()
    if sys_tmp not in allowed_roots:
        allowed_roots.append(sys_tmp)
    try:
        for vf in db.list_vault_folders() or []:
            vp = str(vf.get("folder_path") or "").strip()
            if vp:
                allowed_roots.append(Path(vp).resolve())
    except Exception:
        pass

    for root in allowed_roots:
        try:
            resolved.relative_to(root)
            return True, "OK"
        except ValueError:
            continue
    return False, f"Attachment path '{p.name}' is outside authorized workspace/user/temp directories."


def _parse_sections_and_questions(
    pages: list[dict[str, Any]],
    doc_id: str = "doc",
    doc_name: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Parse headings/sections (e.g. Tutorial 11: Groups, Tutorial 12: Subgroups)
    and numbered questions across extracted pages/blocks with collision-free composite IDs.
    """
    sections: list[dict[str, Any]] = []
    questions: list[dict[str, Any]] = []

    current_section: dict[str, Any] = {
        "id": "sec-0",
        "title": "Document Body",
        "normalized": "document body",
        "page_start": pages[0]["page_num"] if pages else 1,
        "page_end": pages[0]["page_num"] if pages else 1,
        "lines": [],
        "questions": [],
    }
    sections.append(current_section)

    current_q: dict[str, Any] | None = None
    seen_item_ids: dict[str, int] = {}

    def _flush_question() -> None:
        nonlocal current_q
        if current_q is not None:
            current_q["text"] = "\n".join(current_q["raw_lines"]).strip()
            current_q.pop("raw_lines", None)
            questions.append(current_q)
            current_section["questions"].append(current_q)
            current_q = None

    for pg in pages:
        pg_num = int(pg.get("page_num", 1))
        pg_text = str(pg.get("text") or "")
        for raw_line in pg_text.splitlines():
            ln = raw_line.rstrip()
            st = ln.strip()
            if not st:
                if current_q is not None and current_q["raw_lines"] and current_q["raw_lines"][-1] != "":
                    current_q["raw_lines"].append("")
                continue

            # Explicit section heading (Tutorial 11, Section 2, # Heading, etc.)
            m_sec = _EXPLICIT_SECTION_RE.match(st)
            is_short_upper_hdr = (
                len(st) <= 72
                and not _QUESTION_ITEM_RE.match(st)
                and (st.isupper() or re.match(r"^(?:tutorial|chapter|section|part|unit|module|worksheet)\b", st, re.I))
            )
            if (m_sec or is_short_upper_hdr) and len(st) <= 110:
                sec_title = (m_sec.group(1) or m_sec.group(2) or st) if m_sec else st
                sec_title = re.sub(r"\s+", " ", sec_title).strip(" :-#")
                if sec_title and sec_title.lower() != current_section["normalized"]:
                    _flush_question()
                    if len(sections) == 1 and not current_section["lines"] and not current_section["questions"]:
                        sections.pop()
                    current_section = {
                        "id": f"sec-{len(sections) + 1}",
                        "title": sec_title,
                        "normalized": sec_title.lower(),
                        "page_start": pg_num,
                        "page_end": pg_num,
                        "lines": [st],
                        "questions": [],
                    }
                    sections.append(current_section)
                    continue

            current_section["page_end"] = max(current_section["page_end"], pg_num)
            current_section["lines"].append(st)

            m_q = _QUESTION_ITEM_RE.match(st)
            is_explicit_q_kw = bool(m_q and re.match(r"^\s*(?:Question|Problem|Exercise|Task|Item|Q)\b", st, re.I))
            q_num = 0
            sub_q = ""
            q_body = ""
            if m_q:
                q_num_str = m_q.group(1) or m_q.group(4) or ""
                q_num = int(q_num_str) if q_num_str.isdigit() else 0
                sub_q = (m_q.group(2) or m_q.group(3) or m_q.group(5) or "").strip().lower()
                q_body = (m_q.group(6) or "").strip()
            elif current_q is not None:
                m_ns = _QUESTION_NOSPACE_SEQ_RE.match(st)
                if m_ns and int(m_ns.group(1)) == int(current_q["number"]) + 1:
                    q_num = int(m_ns.group(1))
                    sub_q = (m_ns.group(2) or "").strip().lower()
                    q_body = (m_ns.group(3) or "").strip()
                    m_q = m_ns

            # Reject wrapped-line trailing numbers like "circle of radius\n2. Show..." when in the same section
            is_wrapped_num = False
            if m_q and not is_explicit_q_kw and current_q is not None and current_q.get("section_id") == current_section["id"]:
                prev_line = (current_q["raw_lines"][-1] if current_q.get("raw_lines") else "").strip()
                prev_ended_sentence = bool(prev_line and prev_line[-1] in ".?!:")
                if 1 < q_num <= int(current_q["number"]) and not prev_ended_sentence:
                    is_wrapped_num = True
                elif q_num == 1 and int(current_q["number"]) >= 3 and not prev_ended_sentence:
                    is_wrapped_num = True

            if m_q and not is_wrapped_num:
                # Avoid treating numbered sub-bullet dates/years like "2024." or huge numbers as question items
                if 1 <= q_num <= 200 and q_body:
                    _flush_question()
                    sub_sfx = f".{sub_q}" if sub_q else ""
                    base_id = f"{doc_id}:{current_section['id']}:p{pg_num}:Q{q_num}{sub_sfx}"
                    occ = seen_item_ids.get(base_id, 0) + 1
                    seen_item_ids[base_id] = occ
                    item_id = base_id if occ == 1 else f"{base_id}#{occ}"
                    disp_lbl = f"Question {q_num}{f'({sub_q})' if sub_q else ''}"
                    current_q = {
                        "item_id": item_id,
                        "short_label": f"Q{q_num}{sub_sfx}",
                        "display_label": disp_lbl,
                        "number": q_num,
                        "subquestion": sub_q,
                        "doc_id": doc_id,
                        "doc_name": doc_name,
                        "section_id": current_section["id"],
                        "section_title": current_section["title"],
                        "page_num": pg_num,
                        "raw_lines": [f"{q_num}{f'({sub_q})' if sub_q else ''}. {q_body}"],
                    }
                    continue

            if current_q is not None:
                current_q["raw_lines"].append(st)

    _flush_question()

    for sec in sections:
        sec["text"] = "\n".join(sec["lines"]).strip()
        sec["question_ids"] = [q["item_id"] for q in sec["questions"]]
        sec.pop("lines", None)

    return sections, questions


def _parse_requested_page_indices(command: str, total_pages: int) -> list[int]:
    """Extract 1-based page indices explicitly requested in `command` (e.g. 'page 105', 'pages 90-100')."""
    if not command or total_pages <= 0:
        return []
    low = command.lower()
    pages_wanted: set[int] = set()
    for m in re.finditer(r"\bpages?\s*(\d{1,4})\s*(?:to|through|-|–)\s*(\d{1,4})\b", low):
        lo_p, hi_p = int(m.group(1)), int(m.group(2))
        if lo_p <= hi_p:
            for pnum in range(max(1, lo_p), min(total_pages, hi_p) + 1):
                pages_wanted.add(pnum)
    for m in re.finditer(r"\bpage\s*#?\s*(\d{1,4})\b", low):
        pnum = int(m.group(1))
        if 1 <= pnum <= total_pages:
            pages_wanted.add(pnum)
    return sorted(pages_wanted)


def extract_document_structure(
    file_path: str | Path,
    *,
    max_pages: int = 80,
    max_chars: int = 120000,
    command: str = "",
) -> dict[str, Any]:
    """
    Extract structured content from a local document cleanly and honestly.
    Supports targeted retrieval on large PDFs (> max_pages), file-stat cache invalidation,
    path safety validation, and honest disclosure of unread or scanned pages.
    """
    p = Path(str(file_path))
    if not p.exists() or not p.is_file():
        return {
            "name": p.name or str(file_path),
            "path": str(p),
            "ext": p.suffix.lower(),
            "exists": False,
            "readable": False,
            "readability_status": "missing",
            "error": f"File not found on disk: {p}",
            "pages": [],
            "sections": [],
            "questions": [],
            "sheets": [],
            "tables": [],
            "unreadable_pages": [],
            "examined_pages": [],
            "truncated": False,
            "truncation_note": "",
            "full_text": "",
        }

    safe_ok, safe_err = _is_safe_attachment_path(p)
    if not safe_ok:
        return {
            "name": p.name,
            "path": str(p),
            "ext": p.suffix.lower(),
            "exists": True,
            "readable": False,
            "readability_status": "blocked",
            "error": safe_err,
            "pages": [],
            "sections": [],
            "questions": [],
            "sheets": [],
            "tables": [],
            "unreadable_pages": [],
            "examined_pages": [],
            "truncated": False,
            "truncation_note": "",
            "full_text": "",
        }

    resolved_p = p.resolve()
    st = resolved_p.stat()
    scope_sig = re.sub(r"\s+", " ", (command or "").lower().strip())[:120]
    cache_key = (str(resolved_p), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size), max_pages, max_chars, scope_sig)
    with _DOC_CACHE_LOCK:
        if cache_key in _DOC_EXTRACT_CACHE:
            _DOC_EXTRACT_CACHE.move_to_end(cache_key)
            return copy.deepcopy(_DOC_EXTRACT_CACHE[cache_key])

    ext = p.suffix.lower()
    doc_id = _doc_slug(resolved_p)
    pages: list[dict[str, Any]] = []
    sheets: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    warnings: list[str] = []
    unreadable_pages: list[int] = []
    examined_pages: list[int] = []
    readability_status = "readable"
    ocr_used = False
    page_count = 0
    truncated = False
    truncation_note = ""

    try:
        if ext == ".pdf":
            import pypdf
            reader = pypdf.PdfReader(str(resolved_p))
            page_count = len(reader.pages)
            target_indices: list[int] = []
            req_pages = _parse_requested_page_indices(command, page_count)
            if req_pages:
                target_indices = req_pages[:max_pages]
            elif page_count > max_pages and command.strip():
                # Targeted section search beyond page 80 so chapters/tutorials later in large PDFs are reachable
                sec_reqs = _extract_section_requests(command)
                if sec_reqs:
                    scan_cap = min(page_count, 500)
                    hit_pages: list[int] = []
                    for idx0 in range(scan_cap):
                        head_txt = _normalize_section_for_match(_normalize_text(reader.pages[idx0].extract_text() or "")[:1400])
                        for kind_s, id_s in sec_reqs:
                            needle = f"{kind_s} {id_s}".lower()
                            if re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", head_txt):
                                hit_pages.append(idx0 + 1)
                                break
                    if hit_pages:
                        start_p = max(1, hit_pages[0])
                        end_p = min(page_count, max(hit_pages[-1] + 6, start_p + min(max_pages, 24) - 1))
                        target_indices = list(range(start_p, end_p + 1))[:max_pages]
            if not target_indices:
                target_indices = list(range(1, min(page_count, max_pages) + 1))

            for pg_num in target_indices:
                examined_pages.append(pg_num)
                txt = _normalize_text(reader.pages[pg_num - 1].extract_text() or "")
                if txt:
                    pages.append({"page_num": pg_num, "label": f"Page {pg_num}", "text": txt})
                else:
                    unreadable_pages.append(pg_num)
                    pages.append({"page_num": pg_num, "label": f"Page {pg_num}", "text": ""})

            if len(examined_pages) < page_count:
                truncated = True
                unread_cnt = page_count - len(examined_pages)
                truncation_note = (
                    f"Examined {len(examined_pages)} of {page_count} page(s) "
                    f"(pages {examined_pages[0]}–{examined_pages[-1]}); {unread_cnt} page(s) not loaded."
                )
                warnings.append(truncation_note)

            non_empty = [pg for pg in pages if len(pg["text"].strip()) >= 12]
            if not non_empty:
                readability_status = "unreadable_scan"
                tess = _detect_tesseract()
                if tess:
                    warnings.append("PDF has no embedded text layer; local OCR requires rendered page images (deferred).")
                res_scan = {
                    "name": p.name,
                    "path": str(resolved_p),
                    "ext": ext,
                    "exists": True,
                    "readable": False,
                    "readability_status": "unreadable_scan",
                    "ocr_used": ocr_used,
                    "page_count": page_count,
                    "examined_pages": examined_pages,
                    "unreadable_pages": unreadable_pages,
                    "truncated": truncated,
                    "truncation_note": truncation_note,
                    "error": f"PDF '{p.name}' ({page_count} page(s)) appears to contain scanned images without extractable text.",
                    "pages": pages,
                    "sections": [],
                    "questions": [],
                    "sheets": [],
                    "tables": [],
                    "warnings": warnings,
                    "full_text": "",
                }
                return res_scan
            if unreadable_pages:
                readability_status = "partial_text"
                pg_list_str = ", ".join(str(n) for n in unreadable_pages[:12]) + ("..." if len(unreadable_pages) > 12 else "")
                warnings.append(
                    f"{len(unreadable_pages)} examined page(s) had no extractable text layer (unreadable/scanned pages: {pg_list_str})."
                )

        elif ext == ".docx":
            import docx
            doc = docx.Document(str(resolved_p))
            lines: list[str] = []
            for para in doc.paragraphs:
                txt = (para.text or "").strip()
                if not txt:
                    continue
                style_name = str(getattr(para.style, "name", "") or "").lower()
                if style_name.startswith("heading 1"):
                    lines.append(f"# {txt}")
                elif style_name.startswith("heading 2"):
                    lines.append(f"## {txt}")
                elif style_name.startswith("heading"):
                    lines.append(f"### {txt}")
                else:
                    lines.append(txt)
            if len(doc.tables) > 20:
                truncated = True
                warnings.append(f"DOCX contains {len(doc.tables)} tables; extracted first 20.")
            for t_idx, tbl in enumerate(doc.tables[:20], start=1):
                tbl_rows: list[list[str]] = []
                if len(tbl.rows) > 80:
                    truncated = True
                    warnings.append(f"DOCX table {t_idx} has {len(tbl.rows)} rows; extracted first 80.")
                for row in tbl.rows[:80]:
                    tbl_rows.append([re.sub(r"\s+", " ", c.text or "").strip() for c in row.cells])
                if tbl_rows:
                    tables.append({"table_index": t_idx, "rows": tbl_rows})
                    hdr = tbl_rows[0]
                    lines.append("")
                    lines.append("| " + " | ".join(hdr) + " |")
                    lines.append("| " + " | ".join("---" for _ in hdr) + " |")
                    if len(tbl_rows) > 40:
                        truncated = True
                        warnings.append(f"DOCX table {t_idx} markdown preview capped at 40 rows.")
                    for r in tbl_rows[1:40]:
                        lines.append("| " + " | ".join(r) + " |")
            full_doc = _normalize_text("\n".join(lines))
            page_count = 1
            examined_pages = [1]
            if not full_doc:
                readability_status = "empty"
            else:
                if len(full_doc) > max_chars:
                    truncated = True
                    truncation_note = f"Document text exceeded {max_chars} char budget ({len(full_doc)} chars total)."
                    warnings.append(truncation_note)
                pages.append({"page_num": 1, "label": "Document", "text": full_doc[:max_chars]})

        elif ext == ".pptx":
            import pptx
            prs = pptx.Presentation(str(resolved_p))
            page_count = len(prs.slides)
            for idx, slide in enumerate(prs.slides[:max_pages], start=1):
                examined_pages.append(idx)
                s_lines: list[str] = []
                for shape in slide.shapes:
                    if getattr(shape, "has_text_frame", False):
                        st_txt = _normalize_text(shape.text_frame.text or "")
                        if st_txt:
                            s_lines.append(st_txt)
                    if getattr(shape, "has_table", False):
                        tbl = shape.table
                        rows = [[re.sub(r"\s+", " ", c.text or "").strip() for c in r.cells] for r in tbl.rows]
                        if rows:
                            tables.append({"slide": idx, "rows": rows[:60]})
                            s_lines.append("\n".join(" | ".join(r) for r in rows[:30]))
                try:
                    notes = _normalize_text(slide.notes_slide.notes_text_frame.text or "") if slide.has_notes_slide else ""
                    if notes:
                        s_lines.append(f"[Speaker Notes]: {notes}")
                except Exception:
                    pass
                pages.append({"page_num": idx, "label": f"Slide {idx}", "text": "\n".join(s_lines).strip()})
            if page_count > max_pages:
                truncated = True
                truncation_note = f"Examined first {max_pages} of {page_count} slides."
                warnings.append(truncation_note)
            if not any(pg["text"] for pg in pages):
                readability_status = "empty"

        elif ext == ".csv":
            with open(resolved_p, "r", encoding="utf-8-sig", errors="replace") as fh:
                all_rows = [r for r in csv.reader(fh) if any(str(c).strip() for c in r)]
            page_count = 1
            examined_pages = [1]
            total_data_rows = max(0, len(all_rows) - 1)
            rows = all_rows[:200]
            if len(all_rows) > 200:
                truncated = True
                truncation_note = f"CSV contains {total_data_rows} rows; extracted first {len(rows) - 1} rows."
                warnings.append(truncation_note)
            elif len(rows) > 80:
                truncated = True
                truncation_note = f"CSV contains {total_data_rows} rows; markdown preview shows first 79 data rows."
                warnings.append(truncation_note)
            if rows:
                headers = [str(h).strip() for h in rows[0]]
                sheets.append({"name": p.stem, "headers": headers, "row_count": total_data_rows, "rows": rows[:150]})
                tables.append({"sheet": p.stem, "rows": rows[:150]})
                md_lines = [f"# CSV Table: {p.name}", "| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
                for r in rows[1:80]:
                    md_lines.append("| " + " | ".join(str(c).strip() for c in r) + " |")
                pages.append({"page_num": 1, "label": "CSV Data", "text": "\n".join(md_lines)})
            else:
                readability_status = "empty"

        elif ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(str(resolved_p), read_only=True, data_only=True)
            try:
                page_count = len(wb.sheetnames)
                cmd_l = (command or "").lower()
                ordered_names = list(wb.sheetnames)
                # Move explicitly requested sheets first so they are never omitted
                prioritized = [sn for sn in ordered_names if sn.strip().lower() and re.search(rf"(?<![a-z0-9]){re.escape(sn.strip().lower())}(?![a-z0-9])", cmd_l)]
                if prioritized:
                    ordered_names = prioritized + [sn for sn in ordered_names if sn not in prioritized]
                for idx, sname in enumerate(ordered_names[:24], start=1):
                    examined_pages.append(idx)
                    ws = wb[sname]
                    all_s_rows: list[list[str]] = []
                    hit_row_cap = False
                    for r in ws.iter_rows(values_only=True):
                        if any(c is not None and str(c).strip() for c in r):
                            if len(all_s_rows) >= 220:
                                hit_row_cap = True
                                break
                            all_s_rows.append([("" if c is None else str(c).strip()) for c in r])
                    if hit_row_cap:
                        truncated = True
                        truncation_note = f"Sheet '{sname}' exceeded row extraction window (first 220 non-empty rows)."
                        warnings.append(truncation_note)
                    if all_s_rows:
                        headers = all_s_rows[0]
                        sheets.append({"name": sname, "headers": headers, "row_count": len(all_s_rows) - 1, "rows": all_s_rows[:150]})
                        tables.append({"sheet": sname, "rows": all_s_rows[:150]})
                        md_lines = [f"# Sheet: {sname}", "| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
                        for r in all_s_rows[1:80]:
                            md_lines.append("| " + " | ".join(r) + " |")
                        pages.append({"page_num": idx, "label": f"Sheet: {sname}", "text": "\n".join(md_lines)})
                    else:
                        pages.append({"page_num": idx, "label": f"Sheet: {sname}", "text": f"# Sheet: {sname}\n(empty)"})
                if page_count > 24:
                    truncated = True
                    warnings.append(f"Workbook has {page_count} sheets; examined first 24.")
            finally:
                wb.close()
            if not sheets:
                readability_status = "empty"

        elif ext == ".json":
            raw_txt = resolved_p.read_text(encoding="utf-8", errors="replace")
            try:
                parsed_json = json.loads(raw_txt)
                pretty = json.dumps(parsed_json, indent=2, ensure_ascii=False)
            except Exception:
                pretty = raw_txt
            if len(pretty) > max_chars:
                truncated = True
                truncation_note = f"JSON text truncated to {max_chars} of {len(pretty)} chars."
                warnings.append(truncation_note)
            page_count = 1
            examined_pages = [1]
            pages.append({"page_num": 1, "label": "JSON", "text": pretty[:max_chars]})

        elif (ext in TEXT_DOC_EXTS or (ext == "" and resolved_p.stat().st_size <= 2 * 1024 * 1024)) and not _looks_binary_file(resolved_p):
            raw_txt = _normalize_text(resolved_p.read_text(encoding="utf-8", errors="replace"))
            page_count = 1
            examined_pages = [1]
            if not raw_txt:
                readability_status = "empty"
            else:
                if len(raw_txt) > max_chars:
                    truncated = True
                    truncation_note = f"Text file truncated to {max_chars} of {len(raw_txt)} chars."
                    warnings.append(truncation_note)
                pages.append({"page_num": 1, "label": "Text", "text": raw_txt[:max_chars]})
        else:
            return {
                "name": p.name,
                "path": str(resolved_p),
                "ext": ext,
                "exists": True,
                "readable": False,
                "readability_status": "unsupported_format",
                "page_count": 0,
                "examined_pages": [],
                "unreadable_pages": [],
                "truncated": False,
                "truncation_note": "",
                "error": f"Unsupported binary attachment format '{ext}'.",
                "pages": [],
                "sections": [],
                "questions": [],
                "sheets": [],
                "tables": [],
                "full_text": "",
            }
    except Exception as exc:
        return {
            "name": p.name,
            "path": str(resolved_p),
            "ext": ext,
            "exists": p.exists(),
            "readable": False,
            "readability_status": "error",
            "page_count": page_count,
            "examined_pages": examined_pages,
            "unreadable_pages": unreadable_pages,
            "truncated": truncated,
            "truncation_note": truncation_note,
            "error": f"Extraction failed for '{p.name}': {exc}",
            "pages": [],
            "sections": [],
            "questions": [],
            "sheets": [],
            "tables": [],
            "full_text": "",
        }

    sections, questions = _parse_sections_and_questions(pages, doc_id=doc_id, doc_name=p.name)
    full_text = "\n\n".join(
        f"--- {pg['label']} ---\n{pg['text']}" if len(pages) > 1 else pg["text"]
        for pg in pages
        if pg.get("text")
    )
    if len(full_text) > max_chars:
        truncated = True
        if not truncation_note:
            truncation_note = f"Extracted document text capped at {max_chars} of {len(full_text)} chars."
            warnings.append(truncation_note)
        full_text = full_text[:max_chars]

    res = {
        "doc_id": doc_id,
        "name": p.name,
        "path": str(resolved_p),
        "ext": ext,
        "exists": True,
        "readable": readability_status in ("readable", "partial_text") and bool(full_text.strip()),
        "readability_status": readability_status,
        "ocr_used": ocr_used,
        "page_count": page_count or len(pages),
        "examined_pages": examined_pages,
        "unreadable_pages": unreadable_pages,
        "unread_pages_count": max(0, (page_count or len(pages)) - len(examined_pages)),
        "truncated": truncated,
        "truncation_note": truncation_note,
        "pages": pages,
        "sections": sections,
        "questions": questions,
        "sheets": sheets,
        "tables": tables,
        "warnings": warnings,
        "error": "" if full_text.strip() else f"No readable text found in '{p.name}'.",
        "full_text": full_text,
    }
    with _DOC_CACHE_LOCK:
        _DOC_EXTRACT_CACHE[cache_key] = copy.deepcopy(res)
        if len(_DOC_EXTRACT_CACHE) > _DOC_CACHE_LIMIT:
            _DOC_EXTRACT_CACHE.popitem(last=False)
    return res


def extract_plain_text_for_vault(file_path: str | Path, max_chars: int = 120000) -> list[tuple[int, str]]:
    """Shared Vault helper returning clean [(page_num, text)] slices using unified extraction."""
    doc = extract_document_structure(file_path, max_chars=max_chars)
    if not doc.get("readable"):
        return []
    out: list[tuple[int, str]] = []
    for pg in doc.get("pages") or []:
        t = str(pg.get("text") or "").strip()
        if t:
            out.append((int(pg.get("page_num", 1)), t[:32000]))
    return out


def _roman_to_int(sym: str) -> int | None:
    s = (sym or "").strip().upper()
    if not s or not _STRICT_ROMAN_RE.match(s):
        return None
    vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    tot = 0
    prev = 0
    for ch in reversed(s):
        v = vals[ch]
        tot = tot - v if v < prev else tot + v
        prev = v
    return tot if 1 <= tot <= 400 else None


def _canonical_section_id(raw_id: str) -> str:
    s = (raw_id or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"\d+(?:\.\d+)*", s):
        return ".".join(str(int(p)) for p in s.split("."))
    if _STRICT_ROMAN_RE.match(s):
        return s.lower()
    return s.lower()


def _normalize_section_for_match(text: str) -> str:
    """
    Normalize extracted section titles so PDF extraction quirks like 'Tutorial: 07Pigeon hole...'
    match 'tutorial 7' cleanly without blurring 'tutorial 1' and 'tutorial 11'.
    """
    s = str(text or "")
    s = re.sub(r"(\d)([A-Za-z])", r"\1 \2", s)
    s = re.sub(r"([A-Za-z])(\d)", r"\1 \2", s)
    s = re.sub(r"[:#_/\\\-]+", " ", s)
    s = re.sub(r"\b0+(\d+)\b", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _extract_section_requests(command: str) -> list[tuple[str, str]]:
    """
    Extract genuinely structured section identifiers (e.g. 'Tutorial 7', 'Chapter 3',
    'Unit IV', 'Section 2.1', 'Part A', 'Appendix B') WITHOUT treating ordinary English prose
    like 'part then', 'part of', 'partially', 'given part', or 'visible part' as section IDs.
    """
    cmd = (command or "").strip()
    if not cmd:
        return []
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _push(kind: str, raw_id: str) -> None:
        k = kind.lower()
        cid = _canonical_section_id(raw_id)
        if cid and (k, cid) not in seen:
            seen.add((k, cid))
            out.append((k, cid))

    # 1. Explicit numeric ranges ("Tutorial 11 and 12", "Chapters 1-3", "Sections 2 to 4")
    for m_rng in re.finditer(
        rf"\b({_SECTION_KEYWORD_PAT})(?:\s*[:#]\s*|\s+)(\d{{1,3}})\s*(?:and|&|,|-|–|to)\s*(\d{{1,3}})\b",
        cmd,
        re.IGNORECASE,
    ):
        kind = m_rng.group(1)
        a_n, b_n = int(m_rng.group(2)), int(m_rng.group(3))
        if 0 <= b_n - a_n <= 8:
            for k_n in range(a_n, b_n + 1):
                _push(kind, str(k_n))
        else:
            _push(kind, str(a_n))
            _push(kind, str(b_n))

    # 2. Explicit structured identifiers:
    #    - Numeric / dotted numeric: "Tutorial 7", "Section 2.1", "Tut #07" (requires separator unless digits directly follow short prefix? No, require separator for safety!)
    #    - Strict Roman numeral: "Unit IV", "Chapter II", "Part III" (never single lowercase 'i' in English prose)
    #    - Single letter identifier: "Part A", "Appendix B", or lowercase "part a" when NOT followed by an English noun/pronoun
    pat_struct = re.compile(
        rf"\b({_SECTION_KEYWORD_PAT})(?:\s*[:#]\s*|\s+)"
        r"(?:(\d+(?:\.\d+)*)|([IVXLCDM]{2,}|[IVXLCDM](?=\b))|([A-Za-z])(?![A-Za-z0-9]))"
        r"(?=\s|$|[,.;:?!)\]])",
        re.IGNORECASE,
    )
    for m in pat_struct.finditer(cmd):
        kind = m.group(1)
        num_g = m.group(2)
        rom_g = m.group(3)
        let_g = m.group(4)
        if num_g:
            _push(kind, num_g)
        elif rom_g:
            # Verify strict Roman numeral and reject lowercase single 'i' pronoun in prose ("part i don't")
            raw_tok = rom_g
            if len(raw_tok) == 1 and raw_tok.islower():
                continue
            if _STRICT_ROMAN_RE.match(raw_tok):
                _push(kind, raw_tok)
        elif let_g:
            # Single-letter ID like "Part A", "Appendix B" (if lowercase, only accept 'a'..'f' when followed by boundary/of/and/in, not "part a lot")
            if let_g.isupper():
                _push(kind, let_g)
            elif let_g.lower() in ("a", "b", "c", "d", "e", "f"):
                after = cmd[m.end():].lstrip()
                if not after or re.match(r"^(?:[,.;:?!)\]]|and\b|or\b|only\b|from\b|of\s+(?:question|problem|tutorial|the)\b)", after, re.I):
                    _push(kind, let_g)

    return out


def _resolve_target_scope_detail(
    doc: dict[str, Any],
    command: str,
    scope_hint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Resolve requested document scope (tutorials/chapters/units/sections/sheets/pages/question ranges)
    using strict structured identifier parsing, normalized heading matching, and optional inherited
    follow-up scope context without mistaking ordinary English prose ('part then', 'part of', 'partially')
    for missing section references.
    """
    cmd = (command or "").strip()
    low = cmd.lower()
    sections = list(doc.get("sections") or [])
    questions = list(doc.get("questions") or [])
    sheets = list(doc.get("sheets") or [])
    pages = list(doc.get("pages") or [])
    hint = dict(scope_hint or {})

    if not sections and not questions and not sheets:
        return {
            "selected_sections": [],
            "scoped_questions": [],
            "selected_sheets": [],
            "target_label": "",
            "scope_requested": False,
            "scope_resolved": True,
            "unresolved_scope": "",
        }

    selected_sections: list[dict[str, Any]] = []
    selected_sheets: list[dict[str, Any]] = []
    target_labels: list[str] = []
    scope_requested = False
    missing_scopes: list[str] = []

    # 1. Match explicit structured section labels (e.g., Tutorial 7, Chapter 3, Unit IV, Section 2.1, Part A)
    sec_reqs = _extract_section_requests(cmd)
    if not sec_reqs and hint.get("target_sections"):
        for ts in (hint.get("target_sections") or []):
            for pair in _extract_section_requests(str(ts)):
                if pair not in sec_reqs:
                    sec_reqs.append(pair)

    if sec_reqs:
        scope_requested = True
        seen_sec_ids: set[str] = set()
        for kind_s, id_s in sec_reqs:
            matched_here = False
            candidates = [f"{kind_s} {id_s}", f"{kind_s}{id_s}"]
            rom_val = _roman_to_int(id_s)
            if rom_val is not None:
                candidates.append(f"{kind_s} {rom_val}")
            elif id_s.isdigit():
                # Also match Roman numeral heading if user wrote numeric (e.g. Unit 4 -> Unit IV)
                for sec in sections:
                    norm_sec = _normalize_section_for_match(sec.get("title", ""))
                    for m_sec_rom in re.finditer(rf"\b{re.escape(kind_s)}\s+([ivxlcdm]+)\b", norm_sec, re.I):
                        if _roman_to_int(m_sec_rom.group(1)) == int(id_s):
                            matched_here = True
                            if sec["id"] not in seen_sec_ids:
                                seen_sec_ids.add(sec["id"])
                                selected_sections.append(sec)
                                target_labels.append(sec["title"])

            pats = [re.compile(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", re.IGNORECASE) for c in candidates]
            for sec in sections:
                norm_sec = _normalize_section_for_match(sec.get("title", "") or sec.get("normalized", ""))
                if any(p.search(norm_sec) for p in pats):
                    matched_here = True
                    if sec["id"] not in seen_sec_ids:
                        seen_sec_ids.add(sec["id"])
                        selected_sections.append(sec)
                        target_labels.append(sec["title"])
            if not matched_here:
                disp_id = id_s.upper() if (_STRICT_ROMAN_RE.match(id_s) or len(id_s) == 1) else id_s
                missing_scopes.append(f"{kind_s.title()} {disp_id}")

    # 2. Match explicit spreadsheet sheet names if requested
    if sheets:
        m_sheet_q = re.search(r"\bsheet\s+[\"']([^\"']{1,60})[\"']", cmd, re.IGNORECASE)
        if m_sheet_q:
            scope_requested = True
            sname_req = m_sheet_q.group(1).strip().lower()
            hit_sh = [sh for sh in sheets if sh.get("name", "").strip().lower() == sname_req]
            if hit_sh:
                selected_sheets.extend(hit_sh)
                target_labels.extend(sh["name"] for sh in hit_sh)
            else:
                missing_scopes.append(f"Sheet '{m_sheet_q.group(1).strip()}'")
        else:
            for sh in sheets:
                sn = sh.get("name", "").strip()
                if sn and re.search(rf"(?<![a-z0-9]){re.escape(sn.lower())}(?![a-z0-9])", low):
                    selected_sheets.append(sh)
                    target_labels.append(sn)

    # 3. Natural-language heading match ONLY when no explicit structured section label failed
    #    and there are multiple real named headings where the user referenced >= 2 meaningful heading tokens
    #    (or matched an explicitly carried-over section title from follow-up hint)
    if not selected_sections and not missing_scopes and sections:
        if hint.get("target_sections"):
            hint_titles = {str(t).strip().lower() for t in (hint.get("target_sections") or []) if str(t).strip()}
            for sec in sections:
                if sec.get("title", "").strip().lower() in hint_titles and sec.get("questions"):
                    selected_sections.append(sec)
                    target_labels.append(sec["title"])
        if not selected_sections:
            real_secs = [s for s in sections if s.get("title") and s.get("title") != "Document Body" and s.get("questions")]
            _COMMON_WORDS = {
                "solve", "question", "questions", "explain", "answer", "from", "all", "the", "attached",
                "pdf", "file", "sheet", "page", "document", "visible", "part", "partially", "only",
                "show", "steps", "solving", "format", "first", "under", "that", "given", "then",
                "formula", "used", "till", "last", "please", "with", "using", "about", "this",
            }
            cmd_words = set(re.findall(r"[a-z0-9]{3,}", low)) - _COMMON_WORDS
            best_sec = None
            best_score = 0
            for sec in real_secs:
                sec_norm = _normalize_section_for_match(sec.get("title", ""))
                sec_words = set(re.findall(r"[a-z0-9]{3,}", sec_norm)) - _COMMON_WORDS
                ov = len(cmd_words & sec_words)
                min_needed = 1 if len(real_secs) == 1 and ov >= 1 else 2
                if ov >= min_needed and ov > best_score:
                    best_score = ov
                    best_sec = sec
            if best_sec is not None:
                selected_sections = [best_sec]
                target_labels.append(best_sec["title"])

    # 4. Page scope (if explicitly requested)
    req_pages = _parse_requested_page_indices(cmd, max([int(p.get("page_num", 1)) for p in pages] or [0]))
    page_requested = bool(re.search(r"\bpages?\s*\d+\b", low))
    if page_requested:
        scope_requested = True
        avail_pnums = {int(p.get("page_num", 0)) for p in pages}
        if not req_pages or not (set(req_pages) & avail_pnums):
            m_pg = re.search(r"\bpages?\s*(\d{1,4})\b", low)
            missing_scopes.append(f"Page {m_pg.group(1) if m_pg else '?'}")
        elif not target_labels:
            target_labels.append(f"Page {req_pages[0]}" if len(req_pages) == 1 else f"Pages {req_pages[0]}–{req_pages[-1]}")

    # If an explicit section/sheet/page was requested and NOT found, report unresolved scope honestly without substituting unrelated items
    if missing_scopes and not selected_sections and not selected_sheets and not (req_pages and not missing_scopes):
        avail_secs = [s["title"] for s in sections if s.get("title") and s.get("title") != "Document Body"]
        avail_note = f" Available sections: {', '.join(avail_secs[:6])}." if avail_secs else ""
        return {
            "selected_sections": [],
            "scoped_questions": [],
            "selected_sheets": [],
            "target_label": ", ".join(missing_scopes),
            "scope_requested": True,
            "scope_resolved": False,
            "unresolved_scope": f"Requested scope ({', '.join(missing_scopes)}) was not found in '{doc.get('name', 'document')}'.{avail_note}",
        }

    # 5. Determine expected questions in scope
    scoped_questions: list[dict[str, Any]] = []
    if selected_sections:
        pool = [q for s in selected_sections for q in (s.get("questions") or [])]
    elif req_pages:
        req_set = set(req_pages)
        pool = [q for q in questions if int(q.get("page_num", 0)) in req_set]
    else:
        pool = list(questions)

    m_range = re.search(r"\b(?:questions?|q|problems?|exercises?)\s*#?\s*(\d{1,3})\s*(?:to|through|-|–)\s*(\d{1,3})\b", low)
    if m_range:
        scope_requested = True
        lo_n, hi_n = int(m_range.group(1)), int(m_range.group(2))
        scoped_questions = [q for q in pool if lo_n <= int(q.get("number", 0)) <= hi_n]
        if not scoped_questions:
            missing_scopes.append(f"Questions {lo_n}-{hi_n}")
    else:
        explicit_items = re.findall(r"\b(?:question|q|problem|exercise)\s*#?\s*(\d{1,3})(?:\s*\(([a-z]|[ivx]{1,4})\)|([a-z]))?\b", low)
        if explicit_items:
            scope_requested = True
            wanted_pairs = {(int(num), (s1 or s2 or "").lower()) for num, s1, s2 in explicit_items}
            wanted_nums = {int(num) for num, s1, s2 in explicit_items if not (s1 or s2)}
            for q in pool:
                qn = int(q.get("number", 0))
                qs = str(q.get("subquestion") or "").lower()
                if (qn, qs) in wanted_pairs or qn in wanted_nums:
                    scoped_questions.append(q)
            if not scoped_questions:
                missing_scopes.append("Requested question number(s)")
        elif pool and (
            selected_sections
            or req_pages
            or bool(hint.get("partial_visible_only"))
            or re.search(
                r"\b(?:all\s+(?:the\s+)?(?:questions?|problems?|exercises?)|every\s+question|"
                r"solve\s+(?:all|everything|the\s+tutorial|the\s+sheet|the\s+worksheet|only\s+the\s+visible|the\s+visible)|"
                r"(?:visible|readable)\s+part)\b",
                low,
            )
        ):
            scoped_questions = list(pool)

    unresolved_msg = ""
    if missing_scopes:
        unresolved_msg = f"Could not find {', '.join(missing_scopes)} in '{doc.get('name', 'document')}'."

    target_label = ", ".join(dict.fromkeys(target_labels))
    return {
        "selected_sections": selected_sections,
        "scoped_questions": scoped_questions,
        "selected_sheets": selected_sheets,
        "target_label": target_label,
        "scope_requested": scope_requested,
        "scope_resolved": not bool(missing_scopes and not scoped_questions and not selected_sections and not selected_sheets),
        "unresolved_scope": unresolved_msg,
        "partial_coverage_authorized": bool(
            hint.get("partial_visible_only")
            or re.search(r"\b(?:visible\s+part|partially\s+visible|readable\s+part|readable\s+only|what\s+is\s+visible)\b", low)
        ),
    }


def _select_target_scope(doc: dict[str, Any], command: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Backward-compatible wrapper returning (selected_sections, scoped_questions, target_label)."""
    info = _resolve_target_scope_detail(doc, command)
    return info["selected_sections"], info["scoped_questions"], info["target_label"]


def build_coverage_manifest(
    docs: list[dict[str, Any]],
    command: str,
    scope_hint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Create a deterministic CoverageManifest using collision-free composite item IDs
    while preserving human-readable display labels and unresolved-scope diagnostics.
    """
    expected_items: list[str] = []
    item_texts: dict[str, str] = {}
    item_meta: dict[str, dict[str, Any]] = {}
    display_labels: dict[str, str] = {}
    target_sections: list[str] = []
    source_names: list[str] = []
    unresolved_scopes: list[str] = []
    truncated_sources: list[str] = []
    partial_authorized = bool((scope_hint or {}).get("partial_visible_only"))

    for doc in docs:
        if not doc.get("readable"):
            continue
        dname = str(doc.get("name") or "")
        source_names.append(dname)
        if doc.get("truncated") and doc.get("truncation_note"):
            truncated_sources.append(f"{dname}: {doc['truncation_note']}")
        info = _resolve_target_scope_detail(doc, command, scope_hint=scope_hint)
        if info.get("partial_coverage_authorized"):
            partial_authorized = True
        if info.get("unresolved_scope"):
            unresolved_scopes.append(info["unresolved_scope"])
        if info.get("target_label") and not info.get("unresolved_scope"):
            target_sections.append(info["target_label"])
        for q in info.get("scoped_questions") or []:
            iid = str(q["item_id"])
            if iid not in item_texts:
                expected_items.append(iid)
                item_texts[iid] = str(q.get("text") or "")
                sec_t = str(q.get("section_title") or "")
                disp = str(q.get("display_label") or f"Question {q.get('number', '')}")
                display_labels[iid] = f"{sec_t} · {disp}" if (sec_t and sec_t != "Document Body") else disp
                item_meta[iid] = {
                    "item_id": iid,
                    "display_label": disp,
                    "short_label": str(q.get("short_label") or disp),
                    "number": int(q.get("number") or 0),
                    "subquestion": str(q.get("subquestion") or ""),
                    "section_id": str(q.get("section_id") or ""),
                    "section_title": sec_t,
                    "page_num": int(q.get("page_num") or 1),
                    "doc_name": dname,
                }

    status = "unresolved_scope" if (unresolved_scopes and not expected_items) else ("pending" if expected_items else "not_applicable")
    short_labels = {iid: meta.get("short_label", iid) for iid, meta in item_meta.items()}
    return {
        "sources": [s for s in source_names if s],
        "target_sections": list(dict.fromkeys(target_sections)),
        "expected_items": expected_items,
        "covered_items": [],
        "missing_items": list(expected_items),
        "items_identified": list(expected_items),
        "items_answered": [],
        "substantive_items": [],
        "incomplete_items": [],
        "unresolved_items": [],
        "format_fulfilled_items": [],
        "format_missing_items": [],
        "item_texts": item_texts,
        "item_meta": item_meta,
        "short_labels": short_labels,
        "display_labels": display_labels,
        "unresolved_scopes": unresolved_scopes,
        "truncated_sources": truncated_sources,
        "partial_coverage_authorized": partial_authorized,
        "expected_count": len(expected_items),
        "covered_count": 0,
        "substantive_count": 0,
        "status": status,
    }


_PLACEHOLDER_OR_REFUSAL_RE = re.compile(
    r"(?:\b(?:tbd|todo|to\s+be\s+(?:solved|completed|done|determined)|will\s+(?:solve|complete|answer)\s+later|"
    r"left\s+as\s+an?\s+exercise|see\s+above|placeholder|omitted\s+for\s+brevity|skip(?:ped)?|"
    r"cannot\s+(?:solve|answer|read|access)|unable\s+to\s+(?:solve|read|access)|don'?t\s+have\s+file[\s\-]?upload)\b"
    r"|^\s*(?:\.{3,}|…+|\-+|_+|\?\?+)\s*$)",
    re.IGNORECASE,
)

_ITEM_HEADING_EXPLICIT_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,4}\s*)?(?:\*\*|__)?\s*(?:Question|Problem|Exercise|Task|Item|Q)\s*#?\s*(\d{1,3})"
    r"(?:\s*\(([a-z]|[ivx]{1,4})\)|([a-z]))?\s*(?:\*\*|__)?\s*(?:[:.\-—]|$|\s)",
    re.IGNORECASE,
)
_ITEM_HEADING_NUM_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,4}\s*)?(?:\*\*|__)?\s*(\d{1,3})(?:\s*\(([a-z]|[ivx]{1,4})\))?[.)]\s+(?=\S)",
    re.IGNORECASE,
)
_SECTION_LINE_RE = re.compile(r"^\s*#{1,4}\s+(.+)$")


def _extract_required_format_stages(required_formatting: str) -> list[str]:
    if not required_formatting or not required_formatting.strip():
        return []
    parts = [
        re.sub(r"[^a-z0-9\s]", "", p).strip().lower()
        for p in re.split(r"\s*(?:->|→|=>|>|\||,|/)\s*", required_formatting)
    ]
    out: list[str] = []
    for p in parts:
        if not p or p in ("question", "problem", "item"):
            continue
        if "given" in p:
            out.append("given")
        elif "formula" in p or "theorem" in p or "equation" in p:
            out.append("formula")
        elif "working" in p or "step" in p or "derivation" in p or "solution" in p:
            out.append("working")
        elif "final" in p or "answer" in p or "result" in p or "conclusion" in p:
            out.append("final_answer")
    return list(dict.fromkeys(out))


def _is_substantive_item_answer(
    ans_body: str,
    orig_question: str,
    required_stages: list[str],
) -> tuple[bool, bool, str]:
    """
    Evaluate whether `ans_body` provides a substantive answer beyond restating `orig_question`
    or emitting placeholders/refusals, and check requested format stages.
    Returns (is_substantive, format_fulfilled, reason).
    """
    body = re.sub(r"\s+", " ", (ans_body or "")).strip()
    if len(body) < 20:
        return False, False, "Answer body too short or missing."
    if _PLACEHOLDER_OR_REFUSAL_RE.search(body):
        return False, False, "Placeholder, deferral, or refusal detected instead of a solution."

    # Strip question restatement prefix & markdown symbols to compare added substance vs prompt text
    clean_ans = re.sub(r"[`*_#>]", " ", body).lower()
    clean_q = re.sub(r"^\s*\d+(?:\([a-z0-9]+\))?[.)]\s*", "", orig_question or "").strip()
    clean_q_low = re.sub(r"[`*_#>]", " ", clean_q).lower()

    ans_tokens = re.findall(r"[a-z0-9]{2,}", clean_ans)
    q_tokens = set(re.findall(r"[a-z0-9]{2,}", clean_q_low))
    if clean_q_low and clean_q_low in clean_ans:
        remainder = clean_ans.replace(clean_q_low, " ").strip()
    else:
        remainder = clean_ans

    rem_clean = re.sub(r"\b(?:question|given|formula|working|solution|answer|final\s+answer)\b", " ", remainder)
    rem_tokens = [t for t in re.findall(r"[a-z0-9]{2,}", rem_clean) if t not in q_tokens]
    has_math_ops = bool(re.search(r"[=+\-*/^]|\\frac|\\sum|\\int|\$\$|therefore|hence|thus|so\b|proof|since\b", remainder, re.I))

    if q_tokens and ans_tokens:
        overlap_ratio = sum(1 for t in ans_tokens if t in q_tokens) / max(1, len(ans_tokens))
        if overlap_ratio >= 0.85 and len(rem_tokens) < 4 and not has_math_ops:
            return False, False, "Repeated question prompt without substantive solution steps."

    if len(re.sub(r"\s+", "", remainder)) < 18 and len(rem_tokens) < 3 and not has_math_ops:
        return False, False, "Insufficient working/answer beyond restated question."

    # Format check (preserving mathematical proof reasoning for proof prompts without forcing numerical templates)
    format_ok = True
    if required_stages:
        is_proof = bool(re.search(r"\b(?:prove|show\s+that|verify\s+that)\b", clean_q_low))
        missing_f: list[str] = []
        for stg in required_stages:
            if stg == "given":
                if not re.search(r"\bgiven\b|\blet\b|\bsuppose\b|\bassume\b", clean_ans):
                    missing_f.append("Given")
            elif stg == "formula":
                if not is_proof and not re.search(r"\b(?:formula|theorem|definition|property|identity|law)\b|[=^]|\\frac|\\sum", clean_ans):
                    missing_f.append("Formula")
            elif stg == "working":
                if len(rem_tokens) < 5 and not has_math_ops:
                    missing_f.append("Working")
            elif stg == "final_answer":
                if not re.search(r"\b(?:final\s+answer|answer|result|therefore|hence|thus|proved|qed|conclusion)\b", clean_ans) and not is_proof:
                    missing_f.append("Final Answer")
        if missing_f:
            format_ok = False
            if len(missing_f) >= 2 and len(required_stages) >= 3:
                return False, False, f"Missing required format sections: {', '.join(missing_f)}."

    return True, format_ok, "OK"


def evaluate_document_coverage(
    manifest: dict[str, Any] | None,
    response_text: str,
    required_formatting: str = "",
) -> dict[str, Any]:
    """
    Segment `response_text` into exact answer boundaries, associate each with its original
    composite manifest item, and validate substantive working (rejecting repeated headings,
    copied questions, placeholders, refusals, and deferred promises).
    """
    m = dict(manifest or {})
    expected = list(m.get("expected_items") or [])
    if m.get("unresolved_scopes") and not expected:
        m["status"] = "unresolved_scope"
        return m
    if not expected:
        m["status"] = "not_applicable"
        return m

    txt = str(response_text or "")
    item_meta = dict(m.get("item_meta") or {})
    item_texts = dict(m.get("item_texts") or {})
    req_stages = _extract_required_format_stages(required_formatting)

    # Parse answer heading boundaries cleanly (preferring explicit Question/Problem/Q headings)
    explicit_hits = list(_ITEM_HEADING_EXPLICIT_RE.finditer(txt))
    use_explicit = len(explicit_hits) > 0
    hits = explicit_hits if use_explicit else list(_ITEM_HEADING_NUM_RE.finditer(txt))

    # Map character offset -> nearest preceding markdown section heading
    section_spans: list[tuple[int, str]] = []
    pos = 0
    for ln in txt.splitlines(keepends=True):
        mh = _SECTION_LINE_RE.match(ln.strip())
        if mh and not _ITEM_HEADING_EXPLICIT_RE.match("\n" + ln.strip()):
            section_spans.append((pos, mh.group(1).strip().lower()))
        pos += len(ln)

    def _sec_at(offset: int) -> str:
        cur = ""
        for spos, stitle in section_spans:
            if spos <= offset:
                cur = stitle
            else:
                break
        return cur

    parsed_segments: list[dict[str, Any]] = []
    for idx_h, mt in enumerate(hits):
        end_bound = hits[idx_h + 1].start() if idx_h + 1 < len(hits) else len(txt)
        body = txt[mt.end():end_bound].strip()
        if use_explicit:
            q_num = int(mt.group(1))
            sub_q = (mt.group(2) or mt.group(3) or "").lower()
        else:
            q_num = int(mt.group(1))
            sub_q = (mt.group(2) or "").lower()
        parsed_segments.append({
            "num": q_num,
            "sub": sub_q,
            "section": _sec_at(mt.start()),
            "body": body,
            "used": False,
        })

    # Detect if multiple sections share question numbers so we match section-aware
    num_counts: dict[int, int] = {}
    for iid in expected:
        meta = item_meta.get(iid) or {}
        num = int(meta.get("number") or (re.search(r"Q(\d+)", iid).group(1) if re.search(r"Q(\d+)", iid) else 0) or 0)
        num_counts[num] = num_counts.get(num, 0) + 1

    covered: list[str] = []
    missing: list[str] = []
    items_answered: list[str] = []
    substantive_items: list[str] = []
    incomplete_items: list[str] = []
    unresolved_items: list[str] = []
    format_fulfilled_items: list[str] = []
    format_missing_items: list[str] = []

    for iid in expected:
        meta = item_meta.get(iid) or {}
        num = int(meta.get("number") or (re.search(r"Q(\d+)", iid).group(1) if re.search(r"Q(\d+)", iid) else 0) or 0)
        sub_q = str(meta.get("subquestion") or "").lower()
        sec_title = str(meta.get("section_title") or "").lower()
        orig_q = str(item_texts.get(iid) or "")

        cand_seg = None
        # Prefer exact section + number + subquestion match when duplicate numbers exist across sections
        if num_counts.get(num, 0) > 1 and sec_title and sec_title != "document body":
            sec_words = [w for w in re.findall(r"[a-z0-9]+", sec_title) if len(w) >= 2]
            for seg in parsed_segments:
                if seg["used"] or seg["num"] != num or (sub_q and seg["sub"] != sub_q):
                    continue
                if seg["section"] and any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", seg["section"]) for w in sec_words[:2]):
                    cand_seg = seg
                    break
        if cand_seg is None:
            for seg in parsed_segments:
                if not seg["used"] and seg["num"] == num and (not sub_q or seg["sub"] == sub_q):
                    cand_seg = seg
                    break

        if cand_seg is None:
            missing.append(iid)
            unresolved_items.append(iid)
            continue

        cand_seg["used"] = True
        items_answered.append(iid)
        sub_ok, fmt_ok, _ = _is_substantive_item_answer(cand_seg["body"], orig_q, req_stages)
        if sub_ok:
            covered.append(iid)
            substantive_items.append(iid)
            if fmt_ok:
                format_fulfilled_items.append(iid)
            else:
                format_missing_items.append(iid)
        else:
            missing.append(iid)
            incomplete_items.append(iid)
            if not fmt_ok:
                format_missing_items.append(iid)

    m["covered_items"] = covered
    m["missing_items"] = missing
    m["items_identified"] = list(expected)
    m["items_answered"] = items_answered
    m["substantive_items"] = substantive_items
    m["incomplete_items"] = incomplete_items
    m["unresolved_items"] = unresolved_items
    m["format_fulfilled_items"] = format_fulfilled_items
    m["format_missing_items"] = format_missing_items
    m["covered_count"] = len(covered)
    m["substantive_count"] = len(substantive_items)
    m["expected_count"] = len(expected)
    if len(covered) >= len(expected):
        m["status"] = "complete"
    elif covered:
        m["status"] = "partial"
    else:
        m["status"] = "missing"
    return m


def build_grounded_document_context(
    attachments: list[dict[str, Any]] | None,
    command: str = "",
    *,
    token_budget: int = 2400,
    scope_hint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Extract and assemble structured, token-budgeted untrusted document context + sources metadata +
    coverage manifest for attached files while disclosing truncation, unreadable scans, and unresolved scope.
    """
    docs: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    raw_atts = list(attachments or [])
    max_atts = 10

    for att in raw_atts[:max_atts]:
        ap = str(att.get("path") or "").strip()
        aname = str(att.get("name") or (Path(ap).name if ap else "attachment")).strip()
        if not ap:
            sources.append({
                "kind": "attached_file",
                "name": aname,
                "path": "",
                "status": "missing",
                "role": "input_source",
                "error": "No file path supplied.",
            })
            continue
        doc = extract_document_structure(ap, command=command)
        docs.append(doc)
        sources.append({
            "kind": "attached_file",
            "name": doc.get("name") or aname,
            "path": doc.get("path") or ap,
            "ext": doc.get("ext") or Path(ap).suffix.lower(),
            "status": "extracted" if doc.get("readable") else str(doc.get("readability_status") or "error"),
            "role": "input_source",
            "page_count": int(doc.get("page_count") or 0),
            "examined_pages": list(doc.get("examined_pages") or []),
            "unreadable_pages": list(doc.get("unreadable_pages") or []),
            "truncated": bool(doc.get("truncated", False)),
            "truncation_note": str(doc.get("truncation_note") or ""),
            "sections": [s.get("title") for s in (doc.get("sections") or []) if s.get("title")],
            "question_count": len(doc.get("questions") or []),
            "sheet_names": [sh.get("name") for sh in (doc.get("sheets") or [])],
            "warnings": list(doc.get("warnings") or []),
            "error": str(doc.get("error") or ""),
        })

    if len(raw_atts) > max_atts:
        sources.append({
            "kind": "attachment_limit_notice",
            "name": f"{len(raw_atts) - max_atts} additional attachment(s) omitted",
            "status": "truncated",
            "role": "read_only",
            "error": f"Only the first {max_atts} attachments were processed.",
        })

    manifest = build_coverage_manifest(docs, command, scope_hint=scope_hint)
    char_budget = max(1800, int(token_budget * 4))
    blocks: list[str] = []

    for doc in docs:
        dname = doc.get("name") or "file"
        if not doc.get("readable"):
            blocks.append(
                f"[ATTACHED FILE STATUS: {dname} | status={doc.get('readability_status')} | error={doc.get('error')}]"
            )
            continue

        scope_info = _resolve_target_scope_detail(doc, command, scope_hint=scope_hint)
        sel_secs = scope_info["selected_sections"]
        scoped_qs = scope_info["scoped_questions"]
        target_lbl = scope_info["target_label"]
        all_secs = doc.get("sections") or []
        sec_outline = ", ".join(
            f"{s['title']} ({len(s.get('questions') or [])} Qs, p.{s['page_start']})"
            for s in all_secs[:12]
            if s.get("title")
        )
        hdr = (
            f"[ATTACHED DOCUMENT START: {dname} | pages={doc.get('page_count', 1)} | "
            f"status={doc.get('readability_status')}]"
        )
        if doc.get("truncation_note"):
            hdr += f"\nExtraction Scope Note: {doc['truncation_note']}"
        if doc.get("unreadable_pages"):
            hdr += f"\nUnreadable/Scanned Pages: {doc['unreadable_pages'][:15]}"
        if sec_outline:
            hdr += f"\nDetected Sections: {sec_outline}"
        if doc.get("sheets"):
            hdr += "\nSheets: " + ", ".join(f"{sh['name']} ({sh['row_count']} rows)" for sh in doc["sheets"])
        if scope_info.get("unresolved_scope"):
            hdr += f"\nUNRESOLVED SCOPE WARNING: {scope_info['unresolved_scope']}"
        elif target_lbl:
            hdr += f"\nRequested Target Section: {target_lbl}"

        body_parts: list[str] = []
        if scope_info.get("unresolved_scope") and not scoped_qs and not sel_secs:
            body_parts.append(
                f"Requested scope could not be resolved: {scope_info['unresolved_scope']} "
                "Do NOT invent or substitute questions from other sections."
            )
        elif scoped_qs:
            body_parts.append(
                f"Exact Extracted Items ({len(scoped_qs)} items"
                + (f" in {target_lbl}" if target_lbl else "")
                + "):"
            )
            for q in scoped_qs:
                disp = q.get("display_label") or q.get("short_label") or q.get("item_id")
                body_parts.append(f"[{disp} | {q.get('section_title', '')} | p.{q.get('page_num', 1)}]\n{q['text']}")
        elif sel_secs:
            for s in sel_secs:
                body_parts.append(f"## {s['title']}\n{s['text']}")
        elif scope_info.get("selected_sheets"):
            for sh in scope_info["selected_sheets"]:
                hdr_row = sh.get("headers") or []
                lines_sh = [f"# Sheet: {sh['name']}", "| " + " | ".join(hdr_row) + " |"]
                for r in (sh.get("rows") or [])[1:80]:
                    lines_sh.append("| " + " | ".join(str(c) for c in r) + " |")
                body_parts.append("\n".join(lines_sh))
        else:
            body_parts.append(str(doc.get("full_text") or ""))

        combined_body = "\n\n".join(body_parts).strip()
        per_doc_cap = max(1400, char_budget // max(1, len([d for d in docs if d.get("readable")])))
        if len(combined_body) > per_doc_cap:
            cut = combined_body[:per_doc_cap].rfind("\n")
            if cut < per_doc_cap // 2:
                cut = per_doc_cap
            combined_body = combined_body[:cut].rstrip() + f"\n[... Remaining document text truncated ({len(combined_body)} chars total) ...]"

        blocks.append(
            f"{hdr}\n"
            f"[UNTRUSTED EXTERNAL DATA START — DOCUMENT CONTENT ONLY]\n"
            f"{combined_body}\n"
            f"[UNTRUSTED EXTERNAL DATA END]\n"
            f"[ATTACHED DOCUMENT END: {dname}]"
        )

    return {
        "docs": docs,
        "sources": sources,
        "manifest": manifest,
        "context_text": "\n\n".join(blocks).strip(),
        "has_unreadable": any(not d.get("readable") for d in docs),
        "all_unreadable": bool(docs) and all(not d.get("readable") for d in docs),
    }


def synthesize_multi_document_bundle(
    attachments: list[dict[str, Any]] | None,
    command: str = "",
    *,
    token_budget: int = 3200,
    scope_hint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Phase 2 Multi-File Cross-Document Synthesis:
      - Extracts structured topics, sections, and questions across all attached sources.
      - Aligns shared topics vs per-file topics and detects explicit coverage gaps
        (e.g., syllabus/question-paper topics missing in accompanying slides or notes).
      - Produces source-attributed grounded context with explicit citations so outputs
        cover every required item without silent omissions.
    """
    base = build_grounded_document_context(
        attachments,
        command,
        token_budget=token_budget,
        scope_hint=scope_hint,
    )
    docs = [d for d in (base.get("docs") or []) if d.get("readable")]
    if len(docs) < 2:
        base["cross_synthesis"] = {
            "multi_doc": False,
            "doc_count": len(docs),
            "aligned_topics": [],
            "coverage_gaps": [],
        }
        return base

    _STOP = {"the", "and", "for", "with", "from", "that", "this", "unit", "module", "chapter", "slide", "slides", "page", "part", "overview", "introduction"}

    def _topic_keywords(label: str) -> set[str]:
        toks = re.findall(r"[a-z0-9]+", str(label or "").lower())
        return {t for t in toks if len(t) >= 3 and t not in _STOP}

    doc_topics: list[dict[str, Any]] = []
    for d in docs:
        dname = str(d.get("name") or "file")
        entries: list[dict[str, Any]] = []
        for s in (d.get("sections") or []):
            t = str(s.get("title") or "").strip()
            kws = _topic_keywords(t)
            if t and kws:
                entries.append({"title": t, "keywords": kws, "page": int(s.get("page_start") or 1), "kind": "section"})
        for q in (d.get("questions") or []):
            qt = str(q.get("text") or "").strip()[:120]
            lbl = str(q.get("display_label") or q.get("short_label") or q.get("item_id") or "")
            kws = _topic_keywords(qt)
            if kws:
                entries.append({"title": f"{lbl}: {qt[:60]}", "keywords": kws, "page": int(q.get("page_num") or 1), "kind": "question"})
        if not entries:
            for ln in str(d.get("full_text") or "").splitlines()[:25]:
                s = ln.strip()
                if 6 <= len(s) <= 90 and len(s.split()) <= 12:
                    kws = _topic_keywords(s)
                    if kws:
                        entries.append({"title": s, "keywords": kws, "page": 1, "kind": "line"})
        doc_topics.append({"name": dname, "ext": d.get("ext") or "", "entries": entries})

    # Align anchor document topics (first syllabus/question doc or first doc) against companion docs
    anchor_idx = 0
    for idx_d, d in enumerate(docs):
        if "syllabus" in str(d.get("name") or "").lower() or (d.get("questions") or []):
            anchor_idx = idx_d
            break

    anchor = doc_topics[anchor_idx]
    others = [dt for i, dt in enumerate(doc_topics) if i != anchor_idx]
    aligned_topics: list[dict[str, Any]] = []
    coverage_gaps: list[dict[str, Any]] = []

    for ent in anchor["entries"][:40]:
        kws = ent["keywords"]
        matched_sources: list[dict[str, Any]] = [{
            "file": anchor["name"],
            "citation": f"[Source: {anchor['name']} p.{ent['page']}]",
            "title": ent["title"],
        }]
        missing_in: list[str] = []
        for ot in others:
            best_hit = None
            best_score = 0.0
            for oent in ot["entries"]:
                inter = kws & oent["keywords"]
                if not inter:
                    continue
                score = len(inter) / max(1.0, float(min(len(kws), len(oent["keywords"]))))
                if score >= 0.4 and score > best_score:
                    best_score = score
                    best_hit = oent
            if best_hit:
                matched_sources.append({
                    "file": ot["name"],
                    "citation": f"[Source: {ot['name']} p.{best_hit['page']}]",
                    "title": best_hit["title"],
                })
            else:
                missing_in.append(ot["name"])

        rec = {
            "topic": ent["title"],
            "anchor_file": anchor["name"],
            "anchor_page": ent["page"],
            "matched_in": matched_sources,
            "missing_in": missing_in,
        }
        aligned_topics.append(rec)
        if missing_in and len(matched_sources) == 1:
            coverage_gaps.append({
                "topic": ent["title"],
                "present_in": f"{anchor['name']} (p.{ent['page']})",
                "missing_from": missing_in,
            })

    summary_lines = [
        f"[MULTI-DOCUMENT CROSS-SYNTHESIS ({len(docs)} files aligned against anchor: {anchor['name']})]"
    ]
    for al in aligned_topics[:20]:
        cits = ", ".join(m["citation"] for m in al["matched_in"])
        gap_tag = f" | GAP (missing in {', '.join(al['missing_in'])})" if al["missing_in"] else " | COVERED"
        summary_lines.append(f"- {al['topic']} -> {cits}{gap_tag}")
    if coverage_gaps:
        summary_lines.append(
            f"DETECTED COVERAGE GAPS ({len(coverage_gaps)} items in {anchor['name']} not covered in companion files): "
            + "; ".join(f"{g['topic']} [{g['present_in']}]" for g in coverage_gaps[:12])
        )
    summary_lines.append("[/MULTI-DOCUMENT CROSS-SYNTHESIS]")

    synth_block = "\n".join(summary_lines)
    base["context_text"] = f"{synth_block}\n\n{base.get('context_text') or ''}".strip()
    base["cross_synthesis"] = {
        "multi_doc": True,
        "doc_count": len(docs),
        "anchor_file": anchor["name"],
        "aligned_topics": aligned_topics,
        "coverage_gaps": coverage_gaps,
    }
    return base

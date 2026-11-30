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

import csv
import json
import re
import shutil
import subprocess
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

_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:#{1,4}\s+|(?:tutorial|chapter|section|part|unit|module|worksheet|lab|exercise\s+set|topic)\s+"
    r"[A-Za-z0-9IVX]+(?:[.:]\s*.*)?$|[A-Z][A-Za-z0-9\s,&:\-]{3,60}:?\s*$)",
    re.IGNORECASE,
)
_EXPLICIT_SECTION_RE = re.compile(
    r"^\s*(?:#{1,4}\s*(.+)|((?:tutorial|chapter|section|part|unit|module|worksheet|lab|appendix)\s+"
    r"[A-Za-z0-9IVX]+(?:[\s:.\-]+[^\n]{0,80})?))\s*$",
    re.IGNORECASE,
)
_QUESTION_ITEM_RE = re.compile(
    r"^\s*(?:(?:Question|Problem|Exercise|Task|Item|Q)\s*#?\s*(\d{1,3})[.):\s\-]+|(\d{1,3})[.)]\s+(?=\S))(.*)$",
    re.IGNORECASE,
)


def _normalize_text(txt: str) -> str:
    txt = str(txt or "").replace("\r\n", "\n").replace("\r", "\n")
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _detect_tesseract() -> str:
    """Return tesseract binary path only if already installed locally (never install tools)."""
    return shutil.which("tesseract") or ""


def _parse_sections_and_questions(pages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Parse headings/sections (e.g. Tutorial 11: Groups, Tutorial 12: Subgroups)
    and numbered questions across extracted pages/blocks.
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
                and (st.isupper() or re.match(r"^(?:tutorial|chapter|section|part|module|worksheet)\b", st, re.I))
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
            if m_q:
                q_num_str = m_q.group(1) or m_q.group(2) or ""
                q_num = int(q_num_str) if q_num_str.isdigit() else 0
                q_body = (m_q.group(3) or "").strip()
                # Avoid treating numbered sub-bullet dates/years like "2024." or huge numbers as question items
                if 1 <= q_num <= 200 and q_body:
                    _flush_question()
                    q_label = f"Q{q_num}"
                    current_q = {
                        "item_id": q_label,
                        "number": q_num,
                        "section_title": current_section["title"],
                        "page_num": pg_num,
                        "raw_lines": [f"{q_num}. {q_body}"],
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


def extract_document_structure(
    file_path: str | Path,
    *,
    max_pages: int = 80,
    max_chars: int = 120000,
) -> dict[str, Any]:
    """
    Extract structured content from a local document cleanly and honestly.
    Returns a standardized descriptor containing pages, sections, questions,
    tables/sheets metadata, readability_status, and errors if unreadable.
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
            "full_text": "",
        }

    ext = p.suffix.lower()
    pages: list[dict[str, Any]] = []
    sheets: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    warnings: list[str] = []
    readability_status = "readable"
    ocr_used = False
    page_count = 0

    try:
        if ext == ".pdf":
            import pypdf
            reader = pypdf.PdfReader(str(p))
            page_count = len(reader.pages)
            empty_pages = 0
            for idx, page in enumerate(reader.pages[:max_pages], start=1):
                txt = _normalize_text(page.extract_text() or "")
                if txt:
                    pages.append({"page_num": idx, "label": f"Page {idx}", "text": txt})
                else:
                    empty_pages += 1
                    pages.append({"page_num": idx, "label": f"Page {idx}", "text": ""})
            non_empty = [pg for pg in pages if len(pg["text"].strip()) >= 12]
            if not non_empty:
                readability_status = "unreadable_scan"
                # Optional fallback ONLY if tesseract binary & pdf image tools exist natively
                tess = _detect_tesseract()
                if tess:
                    warnings.append("PDF has no embedded text layer; OCR via local Tesseract would require rendered page images.")
                return {
                    "name": p.name,
                    "path": str(p.resolve()),
                    "ext": ext,
                    "exists": True,
                    "readable": False,
                    "readability_status": "unreadable_scan",
                    "ocr_used": ocr_used,
                    "page_count": page_count,
                    "error": f"PDF '{p.name}' ({page_count} page(s)) appears to contain scanned images without extractable text.",
                    "pages": pages,
                    "sections": [],
                    "questions": [],
                    "sheets": [],
                    "tables": [],
                    "warnings": warnings,
                    "full_text": "",
                }
            if empty_pages > 0:
                readability_status = "partial_text"
                warnings.append(f"{empty_pages} of {min(page_count, max_pages)} pages had no extractable text layer.")

        elif ext == ".docx":
            import docx
            doc = docx.Document(str(p))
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
            for t_idx, tbl in enumerate(doc.tables[:15], start=1):
                tbl_rows: list[list[str]] = []
                for row in tbl.rows[:60]:
                    tbl_rows.append([re.sub(r"\s+", " ", c.text or "").strip() for c in row.cells])
                if tbl_rows:
                    tables.append({"table_index": t_idx, "rows": tbl_rows})
                    hdr = tbl_rows[0]
                    lines.append("")
                    lines.append("| " + " | ".join(hdr) + " |")
                    lines.append("| " + " | ".join("---" for _ in hdr) + " |")
                    for r in tbl_rows[1:25]:
                        lines.append("| " + " | ".join(r) + " |")
            full_doc = _normalize_text("\n".join(lines))
            page_count = 1
            if not full_doc:
                readability_status = "empty"
            else:
                pages.append({"page_num": 1, "label": "Document", "text": full_doc[:max_chars]})

        elif ext == ".pptx":
            import pptx
            prs = pptx.Presentation(str(p))
            page_count = len(prs.slides)
            for idx, slide in enumerate(prs.slides[:max_pages], start=1):
                s_lines: list[str] = []
                for shape in slide.shapes:
                    if getattr(shape, "has_text_frame", False):
                        st = _normalize_text(shape.text_frame.text or "")
                        if st:
                            s_lines.append(st)
                    if getattr(shape, "has_table", False):
                        tbl = shape.table
                        rows = [[re.sub(r"\s+", " ", c.text or "").strip() for c in r.cells] for r in tbl.rows]
                        if rows:
                            tables.append({"slide": idx, "rows": rows[:40]})
                            s_lines.append("\n".join(" | ".join(r) for r in rows[:20]))
                try:
                    notes = _normalize_text(slide.notes_slide.notes_text_frame.text or "") if slide.has_notes_slide else ""
                    if notes:
                        s_lines.append(f"[Speaker Notes]: {notes}")
                except Exception:
                    pass
                pages.append({"page_num": idx, "label": f"Slide {idx}", "text": "\n".join(s_lines).strip()})
            if not any(pg["text"] for pg in pages):
                readability_status = "empty"

        elif ext == ".csv":
            with open(p, "r", encoding="utf-8-sig", errors="replace") as fh:
                rows = [r for idx, r in enumerate(csv.reader(fh)) if idx < 120 and any(str(c).strip() for c in r)]
            page_count = 1
            if rows:
                headers = [str(h).strip() for h in rows[0]]
                sheets.append({"name": p.stem, "headers": headers, "row_count": len(rows) - 1, "rows": rows[:80]})
                tables.append({"sheet": p.stem, "rows": rows[:80]})
                md_lines = [f"# CSV Table: {p.name}", "| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
                for r in rows[1:60]:
                    md_lines.append("| " + " | ".join(str(c).strip() for c in r) + " |")
                pages.append({"page_num": 1, "label": "CSV Data", "text": "\n".join(md_lines)})
            else:
                readability_status = "empty"

        elif ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
            try:
                page_count = len(wb.sheetnames)
                for idx, sname in enumerate(wb.sheetnames[:12], start=1):
                    ws = wb[sname]
                    rows = [
                        [("" if c is None else str(c).strip()) for c in r]
                        for r_idx, r in enumerate(ws.iter_rows(values_only=True))
                        if r_idx < 100 and any(c is not None and str(c).strip() for c in r)
                    ]
                    if rows:
                        headers = rows[0]
                        sheets.append({"name": sname, "headers": headers, "row_count": len(rows) - 1, "rows": rows[:80]})
                        tables.append({"sheet": sname, "rows": rows[:80]})
                        md_lines = [f"# Sheet: {sname}", "| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
                        for r in rows[1:50]:
                            md_lines.append("| " + " | ".join(r) + " |")
                        pages.append({"page_num": idx, "label": f"Sheet: {sname}", "text": "\n".join(md_lines)})
                    else:
                        pages.append({"page_num": idx, "label": f"Sheet: {sname}", "text": f"# Sheet: {sname}\n(empty)"})
            finally:
                wb.close()
            if not sheets:
                readability_status = "empty"

        elif ext == ".json":
            raw_txt = p.read_text(encoding="utf-8", errors="replace")
            try:
                parsed_json = json.loads(raw_txt)
                pretty = json.dumps(parsed_json, indent=2, ensure_ascii=False)[:max_chars]
            except Exception:
                pretty = raw_txt[:max_chars]
            page_count = 1
            pages.append({"page_num": 1, "label": "JSON", "text": pretty})

        elif ext in TEXT_DOC_EXTS or p.stat().st_size <= 2 * 1024 * 1024:
            raw_txt = _normalize_text(p.read_text(encoding="utf-8", errors="replace"))
            page_count = 1
            if not raw_txt:
                readability_status = "empty"
            else:
                pages.append({"page_num": 1, "label": "Text", "text": raw_txt[:max_chars]})
        else:
            return {
                "name": p.name,
                "path": str(p.resolve()),
                "ext": ext,
                "exists": True,
                "readable": False,
                "readability_status": "unsupported_format",
                "page_count": 0,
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
            "path": str(p.resolve()) if p.exists() else str(p),
            "ext": ext,
            "exists": p.exists(),
            "readable": False,
            "readability_status": "error",
            "page_count": page_count,
            "error": f"Extraction failed for '{p.name}': {exc}",
            "pages": [],
            "sections": [],
            "questions": [],
            "sheets": [],
            "tables": [],
            "full_text": "",
        }

    sections, questions = _parse_sections_and_questions(pages)
    full_text = "\n\n".join(
        f"--- {pg['label']} ---\n{pg['text']}" if len(pages) > 1 else pg["text"]
        for pg in pages
        if pg.get("text")
    )[:max_chars]

    return {
        "name": p.name,
        "path": str(p.resolve()),
        "ext": ext,
        "exists": True,
        "readable": readability_status in ("readable", "partial_text") and bool(full_text.strip()),
        "readability_status": readability_status,
        "ocr_used": ocr_used,
        "page_count": page_count or len(pages),
        "pages": pages,
        "sections": sections,
        "questions": questions,
        "sheets": sheets,
        "tables": tables,
        "warnings": warnings,
        "error": "" if full_text.strip() else f"No readable text found in '{p.name}'.",
        "full_text": full_text,
    }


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


def _select_target_scope(doc: dict[str, Any], command: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """
    Determine which document section(s) / question(s) the user specifically requested
    (e.g., 'Tutorial 11', 'Question 3 to 5', 'Page 2', 'Section 1', or 'all').
    """
    cmd = (command or "").strip()
    low = cmd.lower()
    sections = list(doc.get("sections") or [])
    questions = list(doc.get("questions") or [])

    if not sections and not questions:
        return [], [], ""

    selected_sections: list[dict[str, Any]] = []
    target_label = ""

    # Match explicit section labels ("tutorial 11", "section 2", "chapter 1", etc.)
    m_sec = re.search(r"\b(tutorial|chapter|section|part|unit|module|worksheet|lab)\s*#?\s*([A-Za-z0-9IVX]+)\b", low)
    if m_sec:
        needle_a = f"{m_sec.group(1)} {m_sec.group(2)}".lower()
        needle_b = f"{m_sec.group(1)}{m_sec.group(2)}".lower()
        for sec in sections:
            norm = sec.get("normalized", "")
            if needle_a in norm or needle_b in norm or re.search(rf"\b{re.escape(needle_a)}\b", norm):
                selected_sections.append(sec)
        if selected_sections:
            target_label = selected_sections[0]["title"]

    if not selected_sections and sections:
        # Score section title token overlap against command
        cmd_words = set(re.findall(r"[a-z0-9]{3,}", low)) - {"solve", "question", "questions", "explain", "answer", "from", "all", "the", "attached", "pdf", "file"}
        best_sec = None
        best_score = 0
        for sec in sections:
            sec_words = set(re.findall(r"[a-z0-9]{3,}", sec.get("normalized", "")))
            ov = len(cmd_words & sec_words)
            if ov > best_score and sec.get("questions"):
                best_score = ov
                best_sec = sec
        if best_sec and best_score >= 1:
            selected_sections = [best_sec]
            target_label = best_sec["title"]

    # Determine expected questions in scope
    scoped_questions: list[dict[str, Any]] = []
    pool = (
        [q for s in selected_sections for q in (s.get("questions") or [])]
        if selected_sections
        else questions
    )

    # Specific question numbers / ranges (e.g. "Q3", "question 4 and 5", "questions 1-4")
    m_range = re.search(r"\bquestions?\s*(\d{1,3})\s*(?:to|through|-|–)\s*(\d{1,3})\b", low)
    if m_range:
        lo_n, hi_n = int(m_range.group(1)), int(m_range.group(2))
        scoped_questions = [q for q in pool if lo_n <= int(q.get("number", 0)) <= hi_n]
    else:
        explicit_nums = [int(n) for n in re.findall(r"\b(?:question|q|problem|exercise)\s*#?\s*(\d{1,3})\b", low)]
        if explicit_nums:
            num_set = set(explicit_nums)
            scoped_questions = [q for q in pool if int(q.get("number", 0)) in num_set]
        elif pool and (
            selected_sections
            or re.search(r"\b(?:all\s+(?:the\s+)?(?:questions?|problems?|exercises?)|every\s+question|solve\s+(?:all|everything|the\s+tutorial))\b", low)
        ):
            scoped_questions = list(pool)

    # Also match explicit page scope
    m_page = re.search(r"\bpage\s*(\d{1,3})\b", low)
    if m_page and not selected_sections and not scoped_questions:
        pnum = int(m_page.group(1))
        scoped_questions = [q for q in questions if int(q.get("page_num", 0)) == pnum]
        target_label = f"Page {pnum}"

    if not target_label and selected_sections:
        target_label = ", ".join(s["title"] for s in selected_sections[:2])

    return selected_sections, scoped_questions, target_label


def build_coverage_manifest(docs: list[dict[str, Any]], command: str) -> dict[str, Any]:
    """
    Create a compact deterministic CoverageManifest tracking expected sections/questions
    so execution and verification both know exact item completion status.
    """
    expected_items: list[str] = []
    item_texts: dict[str, str] = {}
    target_sections: list[str] = []
    source_names: list[str] = []

    for doc in docs:
        if not doc.get("readable"):
            continue
        source_names.append(str(doc.get("name") or ""))
        sel_secs, scoped_qs, target_lbl = _select_target_scope(doc, command)
        if target_lbl:
            target_sections.append(target_lbl)
        for q in scoped_qs:
            iid = str(q["item_id"])
            if iid not in item_texts:
                expected_items.append(iid)
                item_texts[iid] = str(q.get("text") or "")

    return {
        "sources": [s for s in source_names if s],
        "target_sections": target_sections,
        "expected_items": expected_items,
        "covered_items": [],
        "missing_items": list(expected_items),
        "item_texts": item_texts,
        "expected_count": len(expected_items),
        "covered_count": 0,
        "status": "pending" if expected_items else "not_applicable",
    }


def evaluate_document_coverage(manifest: dict[str, Any] | None, response_text: str) -> dict[str, Any]:
    """
    Check deterministically which expected items from `manifest` were substantively
    addressed in `response_text` without trusting generic claims of completion.
    """
    m = dict(manifest or {})
    expected = list(m.get("expected_items") or [])
    if not expected:
        m["status"] = "not_applicable"
        return m

    txt = str(response_text or "")
    covered: list[str] = []
    missing: list[str] = []

    for iid in expected:
        num = re.sub(r"\D", "", iid)
        pat = re.compile(
            rf"(?:^|\n)\s*(?:#{{1,4}}\s*)?(?:\*\*|__)?\s*(?:Question|Problem|Exercise|Task|Item|Q)?\s*#?\s*{re.escape(num)}(?:\b|[.):])",
            re.IGNORECASE,
        ) if num else re.compile(re.escape(iid), re.IGNORECASE)
        match = pat.search(txt)
        if match:
            # Verify there is substantive text (>= 35 chars) after heading before next question
            after = txt[match.end():match.end() + 400].strip()
            if len(after) >= 24:
                covered.append(iid)
                continue
        missing.append(iid)

    m["covered_items"] = covered
    m["missing_items"] = missing
    m["covered_count"] = len(covered)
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
) -> dict[str, Any]:
    """
    Extract and assemble structured, token-budgeted untrusted document context + sources metadata +
    coverage manifest for any list of file attachments.
    """
    docs: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []

    for att in (attachments or [])[:6]:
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
        doc = extract_document_structure(ap)
        docs.append(doc)
        sources.append({
            "kind": "attached_file",
            "name": doc.get("name") or aname,
            "path": doc.get("path") or ap,
            "ext": doc.get("ext") or Path(ap).suffix.lower(),
            "status": "extracted" if doc.get("readable") else str(doc.get("readability_status") or "error"),
            "role": "input_source",
            "page_count": int(doc.get("page_count") or 0),
            "sections": [s.get("title") for s in (doc.get("sections") or []) if s.get("title")],
            "question_count": len(doc.get("questions") or []),
            "sheet_names": [sh.get("name") for sh in (doc.get("sheets") or [])],
            "warnings": list(doc.get("warnings") or []),
            "error": str(doc.get("error") or ""),
        })

    manifest = build_coverage_manifest(docs, command)
    char_budget = max(1800, int(token_budget * 4))
    blocks: list[str] = []

    for doc in docs:
        dname = doc.get("name") or "file"
        if not doc.get("readable"):
            blocks.append(
                f"[ATTACHED FILE STATUS: {dname} | status={doc.get('readability_status')} | error={doc.get('error')}]"
            )
            continue

        sel_secs, scoped_qs, target_lbl = _select_target_scope(doc, command)
        all_secs = doc.get("sections") or []
        sec_outline = ", ".join(
            f"{s['title']} ({len(s.get('questions') or [])} Qs, p.{s['page_start']})"
            for s in all_secs[:8]
            if s.get("title")
        )
        hdr = (
            f"[ATTACHED DOCUMENT START: {dname} | pages={doc.get('page_count', 1)} | "
            f"status={doc.get('readability_status')}]"
        )
        if sec_outline:
            hdr += f"\nDetected Sections: {sec_outline}"
        if doc.get("sheets"):
            hdr += "\nSheets: " + ", ".join(f"{sh['name']} ({sh['row_count']} rows)" for sh in doc["sheets"])
        if target_lbl:
            hdr += f"\nRequested Target Section: {target_lbl}"

        body_parts: list[str] = []
        if scoped_qs:
            body_parts.append(
                f"Exact Extracted Items ({len(scoped_qs)} items"
                + (f" in {target_lbl}" if target_lbl else "")
                + "):"
            )
            for q in scoped_qs:
                body_parts.append(q["text"])
        elif sel_secs:
            for s in sel_secs:
                body_parts.append(f"## {s['title']}\n{s['text']}")
        else:
            body_parts.append(str(doc.get("full_text") or ""))

        combined_body = "\n\n".join(body_parts).strip()
        per_doc_cap = max(1200, char_budget // max(1, len([d for d in docs if d.get("readable")])))
        if len(combined_body) > per_doc_cap:
            # Prefer keeping beginning + boundary cleanly at newline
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

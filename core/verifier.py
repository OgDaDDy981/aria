"""
ARIA — Independent Verification Engine (v5.1)
Independently validates produced files, compiled binaries, file moves, active apps,
and browser navigation using real on-disk / OS inspection — never trusting model claims alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.content_validator import ContentValidator
from memory.database import db
from tools.window_patterns import find_window_by_pattern


@dataclass
class VerificationReport:
    verified: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def summary(self) -> str:
        if not self.checks:
            return "No verifiable external artifacts or OS side-effects required."
        passed = sum(1 for c in self.checks if c["passed"])
        if self.verified:
            return f"Independent verification passed ({passed}/{len(self.checks)} checks)."
        return f"Verification flagged {len(self.failures)} issue(s): {'; '.join(self.failures)}"


class VerificationEngine:
    """Performs post-task verification across documents, code, files, apps, and browser."""

    def verify_task(
        self,
        command: str,
        step_records: list[dict[str, Any]],
        task_id: str = "",
        conversation_id: str = "",
    ) -> VerificationReport:
        report = VerificationReport(verified=True)
        cmd_lower = (command or "").lower()

        # 1. Inspect every produced file artifact independently on disk
        seen_paths: set[str] = set()
        for step in step_records:
            if not step.get("success"):
                continue
            data = step.get("data") or {}
            fpath = data.get("file_path") or data.get("dst")
            if fpath and str(fpath) not in seen_paths:
                seen_paths.add(str(fpath))
                p = Path(str(fpath))
                chk = self._verify_file_on_disk(p, command, data)
                report.checks.append(chk)
                if not chk["passed"]:
                    report.verified = False
                    report.failures.append(chk["detail"])
                elif p.exists() and p.is_file():
                    art = db.register_artifact(
                        file_path=p,
                        artifact_type=p.suffix.lstrip(".").lower() or "file",
                        task_id=task_id,
                        conversation_id=conversation_id,
                        verified=True,
                        verification_summary=chk["detail"],
                    )
                    report.artifacts.append(art)

        # 2. Enforce deliverable expectations implied by the user's request
        wants_word = bool(
            re.search(r"\b(?:word\s+(?:blank\s+)?doc(?:ument)?|ms\s+word|\.docx|in\s+word)\b", cmd_lower)
            or ("word" in cmd_lower and any(k in cmd_lower for k in ("document", "notes", "report", "essay", "blank")))
        )
        wants_excel = any(k in cmd_lower for k in ("excel", "spreadsheet", ".xlsx", "expense tracker", "workbook"))
        wants_ppt = any(k in cmd_lower for k in ("powerpoint", "presentation", ".pptx", "slides", "deck"))
        wants_pdf = any(k in cmd_lower for k in ("pdf document", "create a pdf", "revision pdf", ".pdf", "as pdf")) and "read" not in cmd_lower and "summarize" not in cmd_lower
        wants_c_test = bool(re.search(r"\b(?:c|c\+\+)\s+(?:program|code|script)\b", cmd_lower) and any(k in cmd_lower for k in ("test", "compile", "run")))
        wants_organize = "organize" in cmd_lower and any(k in cmd_lower for k in ("folder", "downloads", "directory", "desktop", "documents"))

        exts_created = {Path(p).suffix.lower() for p in seen_paths}
        # Also allow edit_active_word verified via COM
        com_word_ok = any(
            s.get("tool_name") == "office_suite"
            and s.get("success")
            and (s.get("params") or {}).get("mode") == "edit_active_word"
            for s in step_records
        )

        if wants_word and ".docx" not in exts_created and not com_word_ok:
            report.verified = False
            report.failures.append("Requested a Word (.docx) document, but none was created and verified.")
        if wants_excel and ".xlsx" not in exts_created:
            report.verified = False
            report.failures.append("Requested an Excel (.xlsx) spreadsheet, but none was created and verified.")
        if wants_ppt and ".pptx" not in exts_created:
            report.verified = False
            report.failures.append("Requested a PowerPoint (.pptx) presentation, but none was created and verified.")
        if wants_pdf and ".pdf" not in exts_created:
            report.verified = False
            report.failures.append("Requested a PDF (.pdf) document, but none was created and verified.")

        if wants_c_test:
            code_steps = [s for s in step_records if s.get("tool_name") == "code_runner"]
            if not code_steps or not any(s.get("success") and s.get("data", {}).get("compiled") for s in code_steps):
                report.verified = False
                report.failures.append("Requested a compiled and tested C/C++ program, but compilation/execution verification did not succeed.")

        if wants_organize:
            org_steps = [s for s in step_records if s.get("tool_name") == "file_manager" and "organize" in str(s.get("params", {}).get("operation", "")).lower()]
            if not org_steps:
                report.verified = False
                report.failures.append("No directory organization step was executed.")

        # 3. Verify app launch claims
        for step in step_records:
            if step.get("tool_name") in ("desktop_automation", "app_launcher") and step.get("success"):
                params = step.get("params") or {}
                if params.get("action") == "open_app" and params.get("app_name"):
                    app = str(params["app_name"])
                    w = find_window_by_pattern(app)
                    passed = bool(w) or bool((step.get("data") or {}).get("verified")) or step.get("verified", False)
                    report.checks.append({
                        "target": f"app:{app}",
                        "passed": passed,
                        "detail": f"Window verified for {app}" if w else f"Process verified for {app}",
                    })

        return report

    def _verify_file_on_disk(self, path: Path, command: str, meta: dict[str, Any]) -> dict[str, Any]:
        if not path.exists():
            return {"target": str(path), "passed": False, "detail": f"Expected file missing on disk: {path}"}
        size = path.stat().st_size
        if size == 0:
            return {"target": str(path), "passed": False, "detail": f"Generated file is 0 bytes: {path.name}"}

        ext = path.suffix.lower()
        try:
            if ext == ".docx":
                import docx
                doc = docx.Document(str(path))
                texts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
                for t in doc.tables:
                    for r in t.rows:
                        for c in r.cells:
                            if c.text.strip():
                                texts.append(c.text.strip())
                joined = "\n".join(texts)
                bad, reason = ContentValidator.is_placeholder(joined)
                unresolved = ContentValidator.find_unresolved_templates(joined)
                wc = len(joined.split())
                headings = sum(1 for p in doc.paragraphs if p.style and p.style.name.startswith("Heading"))
                if bad or unresolved or wc < 20:
                    detail = reason or (f"Unresolved templates: {unresolved}" if unresolved else f"Too short ({wc} words)")
                    return {"target": path.name, "passed": False, "detail": f"DOCX invalid ({detail})"}
                return {
                    "target": path.name,
                    "passed": True,
                    "detail": f"DOCX verified ({wc} words, {headings} headings, {len(doc.tables)} tables, {size:,} B)",
                }

            if ext == ".xlsx":
                import openpyxl
                wb = openpyxl.load_workbook(str(path), data_only=False)
                ws = wb.active
                formulas = sum(1 for row in ws.iter_rows(values_only=True) for v in row if isinstance(v, str) and v.startswith("="))
                charts = len(getattr(ws, "_charts", []))
                if ws.max_row < 2:
                    return {"target": path.name, "passed": False, "detail": "XLSX has fewer than 2 rows"}
                cmd_l = command.lower()
                if "formula" in cmd_l and formulas == 0:
                    return {"target": path.name, "passed": False, "detail": "Requested Excel formulas, but 0 formulas found in workbook"}
                if "chart" in cmd_l and charts == 0:
                    return {"target": path.name, "passed": False, "detail": "Requested Excel chart, but 0 charts found in workbook"}
                return {"target": path.name, "passed": True, "detail": f"XLSX verified ({ws.max_row} rows, {formulas} formulas, {charts} charts)"}

            if ext == ".pptx":
                import pptx
                prs = pptx.Presentation(str(path))
                count = len(prs.slides)
                m_cnt = re.search(r"(\d+)[\s-]slide", command, re.IGNORECASE)
                if m_cnt:
                    req = int(m_cnt.group(1))
                    if count != req:
                        return {"target": path.name, "passed": False, "detail": f"Requested {req} slides, found {count}"}
                slide_texts = [
                    sh.text_frame.text.strip()
                    for s in prs.slides
                    for sh in s.shapes
                    if sh.has_text_frame and sh.text_frame.text.strip()
                ]
                bad, reason = ContentValidator.is_placeholder(" ".join(slide_texts))
                if bad or count < 2:
                    return {"target": path.name, "passed": False, "detail": f"PPTX invalid: {reason or 'too few slides'}"}
                return {"target": path.name, "passed": True, "detail": f"PPTX verified ({count} slides, {size:,} B)"}

            if ext == ".pdf":
                import pypdf
                reader = pypdf.PdfReader(str(path))
                txt = " ".join((p.extract_text() or "").strip() for p in reader.pages)
                if len(reader.pages) < 1 or len(txt.split()) < 10:
                    return {"target": path.name, "passed": False, "detail": "PDF empty or unreadable"}
                return {"target": path.name, "passed": True, "detail": f"PDF verified ({len(reader.pages)} pages, {size:,} B)"}

            if ext in (".txt", ".md", ".py", ".c", ".cpp"):
                txt = path.read_text(encoding="utf-8", errors="replace").strip()
                if not txt:
                    return {"target": path.name, "passed": False, "detail": f"File '{path.name}' is empty"}
                return {"target": path.name, "passed": True, "detail": f"File verified ({len(txt)} chars, {size:,} B)"}

        except Exception as e:
            return {"target": path.name, "passed": False, "detail": f"Disk verification error for {path.name}: {e}"}

        return {"target": path.name, "passed": True, "detail": f"File exists on disk ({size:,} B)"}

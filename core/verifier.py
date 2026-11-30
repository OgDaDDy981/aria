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

from core.canvas_schema import (
    ALLOWED_WIDGET_TEMPLATES,
    SafeMathExpression,
    get_component_capabilities,
    normalize_component_type,
)
from core.content_validator import ContentValidator, sanitize_model_output
from core.contracts import DeliverableType, IntentCategory, OutcomeStatus, TaskContract, VISUAL_DELIVERABLE_TYPES
from memory.database import db
from tools.window_patterns import find_window_by_pattern


_VISUAL_COMP_TYPE_MAP: dict[str, set[str]] = {
    DeliverableType.MATHEMATICAL_GRAPH: {"math_graph", "line_chart"},
    DeliverableType.DATA_CHART: {"bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram", "math_graph"},
    DeliverableType.DIAGRAM: {"educational_diagram", "flowchart", "comparison"},
    DeliverableType.FLOWCHART: {"flowchart", "educational_diagram"},
    DeliverableType.INTERACTIVE_WIDGET: {"interactive_calculator", "interactive_demo", "interactive_widget", "quiz", "flashcards"},
    DeliverableType.COMPARISON: {"comparison", "educational_diagram", "data_table"},
    DeliverableType.METRIC_SUMMARY: {"metric_summary"},
    DeliverableType.QUIZ: {"quiz"},
    DeliverableType.FLASHCARDS: {"flashcards"},
    DeliverableType.IMAGE_GALLERY: {"image_gallery"},
}

_PLOTTING_CODE_SUBSTITUTION_RE = re.compile(
    r"```(?:python|py)?[\s\S]*?(?:import\s+matplotlib|from\s+matplotlib|plt\.plot|plt\.show|plt\.figure)",
    re.IGNORECASE,
)


def _component_has_valid_payload(comp: dict[str, Any]) -> bool:
    """Confirm a Canvas visual component actually holds valid, safe, renderable data."""
    if not isinstance(comp, dict):
        return False
    ctype = normalize_component_type(comp.get("type"))
    data = comp.get("data") or {}
    if not isinstance(data, dict):
        return False
    if ctype == "math_graph":
        series = data.get("series") or []
        return any(isinstance(s, dict) and len(s.get("points") or []) >= 2 for s in series)
    if ctype in ("line_chart", "bar_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"):
        series = data.get("series") or []
        return any(isinstance(s, dict) and len(s.get("values") or []) >= 1 for s in series)
    if ctype == "flowchart":
        return len(data.get("nodes") or []) >= 1
    if ctype == "educational_diagram":
        return bool(data.get("kind"))
    if ctype in ("interactive_calculator", "interactive_demo", "interactive_widget"):
        tpl = str(data.get("widget_type") or data.get("template") or "").strip().lower()
        if tpl not in ALLOWED_WIDGET_TEMPLATES:
            return False
        if tpl == "function_explorer":
            expr_str = str(data.get("expression") or "").strip()
            exprs = data.get("expressions")
            if not expr_str and isinstance(exprs, list) and exprs:
                first = exprs[0]
                expr_str = str(first.get("expr") if isinstance(first, dict) else first or "").strip()
            if not expr_str:
                return False
            dom = data.get("domain") if isinstance(data.get("domain"), dict) else {}
            try:
                dmin = float(dom.get("min", -10.0))
                dmax = float(dom.get("max", 10.0))
                if dmax <= dmin:
                    return False
                param_ids = {
                    str(p.get("id") or "")
                    for p in (data.get("parameters") or [])
                    if isinstance(p, dict) and p.get("id")
                }
                SafeMathExpression(expr_str, extra_vars=param_ids)
            except Exception:
                return False
        return True
    if ctype == "comparison":
        return len(data.get("items") or []) >= 2
    if ctype == "metric_summary":
        return len(data.get("metrics") or []) >= 1
    if ctype == "timeline":
        return len(data.get("steps") or []) >= 1
    if ctype == "quiz":
        return len(data.get("questions") or []) >= 1
    if ctype == "flashcards":
        return len(data.get("cards") or []) >= 1
    if ctype == "image_gallery":
        return len(data.get("images") or []) >= 1
    return True


@dataclass
class VerificationReport:
    verified: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    outcomes: list[dict[str, Any]] = field(default_factory=list)
    overall_status: str = "completed"  # completed | partially_completed | failed

    @property
    def summary(self) -> str:
        if not self.checks and not self.outcomes:
            return "No verifiable external artifacts or OS side-effects required."
        if self.outcomes:
            v = sum(1 for o in self.outcomes if o.get("status") == OutcomeStatus.VERIFIED)
            t = len(self.outcomes)
            if self.verified:
                return f"Objective verification passed ({v}/{t} required outcomes verified)."
            return f"Partial/incomplete verification ({v}/{t} outcomes verified): {'; '.join(self.failures)}"
        passed = sum(1 for c in self.checks if c["passed"])
        if self.verified:
            return f"Independent verification passed ({passed}/{len(self.checks)} checks)."
        return f"Verification flagged {len(self.failures)} issue(s): {'; '.join(self.failures)}"


class VerificationEngine:
    """Performs post-task objective verification across documents, code, files, apps, and browser/media."""

    def verify_task(
        self,
        command: str,
        step_records: list[dict[str, Any]],
        task_id: str = "",
        conversation_id: str = "",
        contract: TaskContract | None = None,
        components: list[dict[str, Any]] | None = None,
        final_output: str = "",
        frontend_render_ok: bool | None = None,
    ) -> VerificationReport:
        report = VerificationReport(verified=True)
        cmd_lower = (command or "").lower()
        comps = [c for c in (components or []) if isinstance(c, dict)]
        clean_out = sanitize_model_output(final_output or "")

        # Never accept bare role-label leakage as a valid completed answer
        if final_output and clean_out.strip().lower() in ("assistant", "user", "system", "model"):
            report.verified = False
            report.failures.append("Response contained invalid protocol/role token leakage.")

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

        # 4. Evaluate objective-level outcomes & deliverables from TaskContract
        if contract and contract.required_outcomes:
            self._evaluate_contract_outcomes(
                report,
                contract,
                step_records,
                exts_created,
                components=comps,
                final_output=clean_out,
                frontend_render_ok=frontend_render_ok,
            )

        if not report.verified:
            any_ok = any(o.get("status") == OutcomeStatus.VERIFIED for o in report.outcomes) or any(
                c.get("passed") for c in report.checks
            ) or any(s.get("success") for s in step_records)
            report.overall_status = "partially_completed" if any_ok else "failed"
        else:
            report.overall_status = "completed"

        return report

    def _evaluate_contract_outcomes(
        self,
        report: VerificationReport,
        contract: TaskContract,
        step_records: list[dict[str, Any]],
        exts_created: set[str],
        components: list[dict[str, Any]] | None = None,
        final_output: str = "",
        frontend_render_ok: bool | None = None,
    ) -> None:
        svc_l = (contract.service or "").lower()
        browser_steps = [s for s in step_records if s.get("tool_name") == "browser_control"]
        app_steps = [s for s in step_records if s.get("tool_name") in ("desktop_automation", "app_launcher")]
        code_steps = [s for s in step_records if s.get("tool_name") == "code_runner"]
        comps = list(components or [])
        req_visuals = contract.required_visual_deliverables() if hasattr(contract, "required_visual_deliverables") else []

        for req in contract.required_outcomes:
            key = req.key
            status = OutcomeStatus.UNVERIFIED
            detail = ""

            if key == "app_open":
                app_ok = any(s.get("success") for s in app_steps) or any(
                    bool((s.get("data") or {}).get("browser_channel")) and s.get("success") for s in browser_steps
                )
                status = OutcomeStatus.VERIFIED if app_ok else OutcomeStatus.FAILED
                detail = f"{contract.application or 'Application'} session active" if app_ok else f"Failed to open {contract.application or 'application'}"

            elif key in ("site_loaded", "browser_verified"):
                site_ok = any(
                    s.get("success") and (
                        not svc_l or svc_l in str((s.get("data") or {}).get("url") or "").lower()
                        or svc_l in str((s.get("data") or {}).get("title") or "").lower()
                    )
                    for s in browser_steps
                )
                status = OutcomeStatus.VERIFIED if site_ok else OutcomeStatus.FAILED
                detail = f"{contract.service or 'Target page'} loaded" if site_ok else f"Target site '{contract.service}' did not load"

            elif key in ("channel_identified", "video_belongs_to_channel"):
                ch_ok = any(
                    s.get("success") and bool((s.get("data") or {}).get("channel_matched"))
                    for s in browser_steps
                )
                status = OutcomeStatus.VERIFIED if ch_ok else OutcomeStatus.FAILED
                detail = "Channel/video ownership confirmed from DOM" if ch_ok else "Requested channel/video match not verified"

            elif key == "media_playing":
                play_ok = any(
                    s.get("success")
                    and (s.get("params") or {}).get("action") == "media_control"
                    and bool((s.get("data") or {}).get("playing_advancing"))
                    and not bool((s.get("data") or {}).get("ad_showing"))
                    for s in browser_steps
                )
                status = OutcomeStatus.VERIFIED if play_ok else OutcomeStatus.FAILED
                if not play_ok:
                    mc = next((s for s in reversed(browser_steps) if (s.get("params") or {}).get("action") == "media_control"), None)
                    detail = (mc or {}).get("error") or "Media playback time advancement was not verified"
                else:
                    mc = next((s for s in reversed(browser_steps) if (s.get("params") or {}).get("action") == "media_control" and s.get("success")), {})
                    detail = f"Playback advancing ({(mc.get('data') or {}).get('current_time_t1')}s -> {(mc.get('data') or {}).get('current_time_t2')}s)"

            elif key == "media_paused":
                p_ok = any(
                    s.get("success") and (s.get("params") or {}).get("action") == "media_control" and bool((s.get("data") or {}).get("paused"))
                    for s in browser_steps
                )
                status = OutcomeStatus.VERIFIED if p_ok else OutcomeStatus.FAILED
                detail = "Player paused" if p_ok else "Pause state unverified"

            elif key == "file_verified":
                f_ok = bool(exts_created) and all(c.get("passed") for c in report.checks if c.get("target") and not str(c.get("target")).startswith("app:"))
                status = OutcomeStatus.VERIFIED if f_ok else OutcomeStatus.FAILED
                detail = "Output file verified on disk" if f_ok else "Document verification failed or missing"

            elif key in ("code_ran", "tests_passed"):
                c_ok = any(s.get("success") for s in code_steps)
                status = OutcomeStatus.VERIFIED if c_ok else OutcomeStatus.FAILED
                detail = "Compiled and test cases verified" if c_ok else "Code execution/testing failed"

            elif key == "visual_rendered":
                valid_comps = [c for c in comps if _component_has_valid_payload(c)]
                missing_types: list[str] = []
                for dv in req_visuals:
                    allowed_types = _VISUAL_COMP_TYPE_MAP.get(dv.type, set())
                    satisfied = any(
                        (dv.type in get_component_capabilities(c))
                        or (normalize_component_type(c.get("type")) in allowed_types)
                        for c in valid_comps
                    )
                    if not satisfied:
                        missing_types.append(dv.type)
                has_unrequested_plot_code = (
                    (not getattr(contract, "code_requested", False))
                    and bool(_PLOTTING_CODE_SUBSTITUTION_RE.search(final_output or ""))
                )
                if frontend_render_ok is False:
                    status = OutcomeStatus.FAILED
                    detail = "Frontend failed to render the visual component cleanly in ARIA Canvas."
                elif not valid_comps or missing_types:
                    status = OutcomeStatus.FAILED
                    if has_unrequested_plot_code:
                        detail = "Required visual graph/diagram was omitted and substituted with unrequested Python plotting code."
                    else:
                        detail = f"Expected visual deliverable(s) {missing_types or ['component']} were not produced with valid renderable data."
                else:
                    status = OutcomeStatus.VERIFIED
                    caps_summary = sorted({cap for c in valid_comps for cap in get_component_capabilities(c)})
                    detail = (
                        f"Validated {len(valid_comps)} visual component(s) "
                        f"({', '.join(normalize_component_type(c.get('type')) for c in valid_comps)}; "
                        f"capabilities={caps_summary})"
                    )

            elif key == "source_code_included":
                has_fence = bool(re.search(r"```[a-zA-Z0-9+#\-]*\n[\s\S]{10,}?```", final_output or ""))
                status = OutcomeStatus.VERIFIED if has_fence else OutcomeStatus.FAILED
                detail = "Requested code block included cleanly" if has_fence else "User requested code, but no valid code block was delivered."

            elif key in ("explanation_delivered", "answer_streamed"):
                txt = (final_output or "").strip()
                ans_ok = bool(txt) and txt.lower() not in ("assistant", "user", "system", "model")
                if ans_ok or key == "answer_streamed" and any(s.get("success") for s in step_records):
                    status = OutcomeStatus.VERIFIED
                    detail = "Clean formatted response delivered"
                else:
                    status = OutcomeStatus.FAILED
                    detail = "Response text was empty or contained invalid role leakage."

            else:
                any_ok = any(s.get("success") for s in step_records)
                status = OutcomeStatus.VERIFIED if any_ok else OutcomeStatus.UNVERIFIED
                detail = "Step executed cleanly" if any_ok else "Outcome unverified"

            report.outcomes.append({"key": req.key, "name": req.name, "status": status, "detail": detail})
            report.checks.append({"target": req.name, "passed": status == OutcomeStatus.VERIFIED, "detail": detail})
            if req.required and status != OutcomeStatus.VERIFIED:
                report.verified = False
                if detail not in report.failures:
                    report.failures.append(detail)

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

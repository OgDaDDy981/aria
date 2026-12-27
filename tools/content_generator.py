"""
ARIA — Content Generator Tool (v5.1)
Generates verified, structured documents, notes, slide outlines, and reports
using the hardware-aware InferenceManager, safe [[ARIA_*]] prompt templates,
context-aware ContentValidator, bounded retries, and sectioned fallback for
very long documents.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable, Optional

from core.content_validator import ContentValidator
from core.document_schema import parse_markdown_to_structured_doc
from memory.logger import logger
from tools.registry import ToolResult

CONTENT_SYSTEM_PROMPT = """You are ARIA's technical and academic writer.
Write substantive, accurate, well-structured content directly addressing the topic.

Requirements:
- Begin Line 1 with a concise '# Clean Topic Title' (3 to 7 words max, topic only — NEVER repeat request phrasing, speaker counts, durations, or save destinations).
- Use clean Markdown: # Title, ## Section Headings, ### Subheadings, - Bullet Points, | Tables |, > Callouts, and fenced ```lang code blocks when showing code.
- Mathematical formulas, LaTeX (e.g. \\frac{1}{2}, x^{2}, |\\psi\\rangle), code blocks, and JSON examples are encouraged whenever appropriate for the topic. When writing documents/PDFs requesting figures or plots, focus on clear prose, equations, worked step-by-step examples, and tables — do NOT substitute `plt.show()` Python plotting scripts unless code was explicitly requested.
- For presentation slides (`style == slides`): keep slide bullets concise and complete (3-5 bullets, 8-15 words per bullet, complete sentences with no trailing '...'), include `Speaker Notes: ...` (2-3 spoken sentences) per slide, and use short conceptual slide titles.
- Never output placeholder markers, ellipses ("..."), stubs, "[insert ...]", or "TODO" items.
- Do NOT write conversational meta-talk like "Here are your notes:" — begin directly with '# Title'.
- If an exact slide count is requested, generate the exact number of content sections (## Slide Title) needed."""

_BASE_PROMPT_TEMPLATE = (
    "Write structured [[STYLE]] on: [[TOPIC]]\n"
    "Target depth: [[DEPTH]]\n"
    "[[CONTEXT_BLOCK]]"
    "[[CONSTRAINTS_BLOCK]]"
)

_SECTION_PLAN_TEMPLATE = (
    "Create a 3 to 5 section outline for a comprehensive [[STYLE]] document on: [[TOPIC]]\n"
    "[[CONTEXT_BLOCK]]"
    'Respond STRICTLY with JSON: {"title": "...", "sections": ["Section 1 Title", "Section 2 Title", ...]}'
)

_SECTION_WRITE_TEMPLATE = (
    "Write ONLY the section '## [[SECTION_TITLE]]' as part of a comprehensive [[STYLE]] document titled '[[DOC_TITLE]]' on [[TOPIC]].\n"
    "Include substantive explanations, formulas/equations or code examples where relevant, and concrete examples.\n"
    "Do not repeat earlier sections or include conversational intro/outro. Begin directly with '## [[SECTION_TITLE]]'.\n"
    "[[CONSTRAINTS_BLOCK]]"
)


class ContentGeneratorTool:
    DESCRIPTION = "Generate validated Markdown notes, reports, or slide outlines for document creation."
    CAPABILITIES = ["generate_document_content", "generate_slide_outline", "sectioned_long_generation"]
    SIDE_EFFECTS = "local_llm_inference_only"
    VERIFICATION_CAPABILITIES = ["context_aware_content_validation", "topic_relevance", "no_unresolved_templates"]
    SAFE_TO_RETRY = False
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["topic"],
        "properties": {
            "topic": {"type": "string", "description": "Document topic/prompt."},
            "style": {"type": "string", "enum": ["notes", "report", "slides", "summary", "essay"]},
            "length": {"type": "string", "enum": ["short", "medium", "long"]},
            "extra_instructions": {"type": "string", "description": "Slide count, columns, or constraints."},
            "sectioned": {"type": "boolean"},
        },
    }

    MAX_CORRECTIVE_ATTEMPTS = 2

    def __init__(self, inference_manager: Any) -> None:
        self.inference = inference_manager
        self._cancel_event: Optional[threading.Event] = None
        self._pause_event: Optional[threading.Event] = None
        self._progress_callback: Optional[Callable[[str], None]] = None

    def _check_pause_or_cancel(
        self,
        cancel_event: Optional[threading.Event],
        pause_event: Optional[threading.Event],
    ) -> bool:
        """Return False if cancelled, True when safe to continue."""
        if cancel_event and cancel_event.is_set():
            return False
        while pause_event and pause_event.is_set():
            if cancel_event and cancel_event.is_set():
                return False
            time.sleep(0.15)
        return not (cancel_event and cancel_event.is_set())

    def execute(self, params: dict[str, Any]) -> ToolResult:
        t_start = time.perf_counter()
        topic = str(params.get("topic") or "").strip()
        style = str(params.get("style") or "notes").lower()
        length = str(params.get("length") or "medium").lower()
        extra = str(params.get("extra_instructions") or "").strip()
        context_note = str(params.get("_context_note") or "").strip()
        explicit_sectioned = bool(params.get("sectioned", False))

        cancel_event = params.get("_cancel_event") or self._cancel_event
        pause_event = params.get("_pause_event") or self._pause_event
        progress_cb = params.get("_progress_callback") or self._progress_callback

        if not topic:
            return ToolResult(success=False, error="No topic provided.", data={"failure_kind": "invalid_input"})
        if not self._check_pause_or_cancel(cancel_event, pause_event):
            return ToolResult(success=False, error="Content generation cancelled by user.", data={"failure_kind": "cancelled"})

        length_guide = {
            "short": "Concise 180-320 words with 2+ structured headings.",
            "medium": "Well-structured 420-680 words with clear headings, formulas/code where appropriate, concrete examples, and a summary table.",
            "long": "Comprehensive 700-1100 words with detailed sections, mathematical derivations/code examples, real applications, and a comparison table.",
        }
        token_map = {"short": 900, "medium": 1800, "long": 3072}
        max_tokens = token_map.get(length, 1600)

        # Auto-enable sectioned generation when explicitly requested or clearly textbook/multi-chapter depth
        wants_very_long = explicit_sectioned or any(
            k in f"{topic} {extra}".lower()
            for k in (
                "monograph", "1500 word", "2000 word", "multi-chapter", "textbook",
                "comprehensive guide", "complete guide", "in-depth notes", "study guide", "handbook",
            )
        )
        if wants_very_long and style != "slides":
            return self._execute_sectioned(
                topic=topic,
                style=style,
                extra=extra,
                context_note=context_note,
                cancel_event=cancel_event,
                pause_event=pause_event,
                progress_cb=progress_cb,
                t_start=t_start,
            )

        context_block = f"Relevant conversation context:\n{context_note}\n" if context_note else ""
        try:
            from memory.database import db as _aria_db
            if hasattr(_aria_db, "format_lessons_block"):
                _lblock = _aria_db.format_lessons_block(query=f"{topic} {extra}", domain="document", limit=3, max_chars=400)
                if _lblock:
                    context_block = f"{context_block}{_lblock}\n"
        except Exception:
            pass
        constraints_block = f"Mandatory constraints: {extra}\n" if extra else ""

        prompt = ContentValidator.render_template(
            _BASE_PROMPT_TEMPLATE,
            {
                "STYLE": style,
                "TOPIC": topic,
                "DEPTH": length_guide.get(length, length_guide["medium"]),
                "CONTEXT_BLOCK": context_block,
                "CONSTRAINTS_BLOCK": constraints_block,
            },
        )

        timings: dict[str, Any] = {"inference_calls": 0, "inference_ms": 0, "validation_ms": 0, "retry_ms": 0}
        total_tokens = 0
        last_tps = 0.0

        def _generate_once(gen_prompt: str, limit: int, label: str = ""):
            nonlocal total_tokens, last_tps
            chunks: list[str] = []
            last_emit = 0.0
            timings["inference_calls"] += 1

            def on_tok(delta: str, count: int) -> None:
                nonlocal last_emit
                while pause_event and pause_event.is_set():
                    if cancel_event and cancel_event.is_set():
                        return
                    time.sleep(0.1)
                chunks.append(delta)
                now = time.time()
                if progress_cb and (count == 1 or count % 25 == 0 or now - last_emit >= 1.5):
                    last_emit = now
                    words = len("".join(chunks).split())
                    try:
                        progress_cb(f"{label}Preparing {topic[:38]}: {words} words...")
                    except Exception:
                        pass

            t_inf0 = time.perf_counter()
            r = self.inference.generate(
                prompt=gen_prompt,
                system_prompt=CONTENT_SYSTEM_PROMPT,
                task_type="content",
                max_tokens=limit,
                on_token=on_tok,
                cancel_event=cancel_event,
                think=False,
            )
            timings["inference_ms"] += int((time.perf_counter() - t_inf0) * 1000)
            total_tokens += int(getattr(r, "tokens_used", 0) or 0)
            if getattr(r, "tokens_per_sec", 0):
                last_tps = float(r.tokens_per_sec)
            return r

        resp = _generate_once(prompt, max_tokens)
        if getattr(resp, "user_cancelled", False) or (cancel_event and cancel_event.is_set()):
            return ToolResult(success=False, error="Content generation cancelled by user.", data={"failure_kind": "cancelled", "timings": timings})
        if not resp.success:
            err_l = (resp.error or "").lower()
            kind = "offline" if "connect" in err_l else ("timeout" if "timed out" in err_l else "inference_error")
            return ToolResult(success=False, error=f"Content generation failed: {resp.error}", data={"failure_kind": kind, "timings": timings})

        raw_text = (resp.text or "").strip()
        val_len = "short" if style == "slides" else length

        t_val0 = time.perf_counter()
        val = ContentValidator.validate(raw_text, topic=topic, length=val_len, doc_type="docx")
        timings["validation_ms"] += int((time.perf_counter() - t_val0) * 1000)

        prev_issue_sig = "|".join(sorted(val.detected_issues))
        best_text = raw_text
        best_val = val
        repaired_from_val = val if not val.is_valid else None

        # Bounded corrective attempts (up to MAX_CORRECTIVE_ATTEMPTS=2), stopping immediately if deterministic error repeats
        for attempt in range(1, self.MAX_CORRECTIVE_ATTEMPTS + 1):
            if best_val.is_valid:
                break
            if not self._check_pause_or_cancel(cancel_event, pause_event):
                return ToolResult(success=False, error="Content generation cancelled by user.", data={"failure_kind": "cancelled", "timings": timings})

            logger.warning(f"Content validation flagged {best_val.detected_issues}; corrective attempt {attempt}/{self.MAX_CORRECTIVE_ATTEMPTS}", "CONTENT")
            t_ret0 = time.perf_counter()

            # If truncated only, continue/complete rather than discarding everything; otherwise targeted rewrite
            trunc_msg = str(best_val.details.get("truncation") or "")
            if trunc_msg and len(best_val.detected_issues) == 1 and best_val.word_count >= 60:
                retry_prompt = (
                    f"The following {style} draft on '{topic}' was cut off ({trunc_msg}). "
                    f"Output the complete, uninterrupted document finishing cleanly with full conclusions and no placeholders:\n\n"
                    f"{best_text[:2400]}"
                )
            else:
                retry_prompt = (
                    f"Rewrite complete, valid {style} about: {topic}.\n"
                    f"Fix ONLY these defects from the previous draft: {'; '.join(best_val.detected_issues)}.\n"
                    f"Include clear Markdown headings (#, ##), real examples, and zero '...' or placeholder tags.\n"
                    + (f"Mandatory constraints: {extra}\n" if extra else "")
                )

            retry_budget = max(max_tokens, min(max_tokens + 400, 3600))
            retry_resp = _generate_once(retry_prompt, retry_budget, f"[Refining {attempt}] ")
            timings["retry_ms"] += int((time.perf_counter() - t_ret0) * 1000)

            if getattr(retry_resp, "user_cancelled", False) or (cancel_event and cancel_event.is_set()):
                return ToolResult(success=False, error="Content generation cancelled by user.", data={"failure_kind": "cancelled", "timings": timings})
            if not retry_resp.success or not retry_resp.text.strip():
                break

            t_val1 = time.perf_counter()
            r_val = ContentValidator.validate(retry_resp.text.strip(), topic=topic, length=val_len, doc_type="docx")
            timings["validation_ms"] += int((time.perf_counter() - t_val1) * 1000)

            if r_val.score >= best_val.score or r_val.is_valid:
                best_text = retry_resp.text.strip()
                best_val = r_val

            cur_sig = "|".join(sorted(r_val.detected_issues))
            if not r_val.is_valid and cur_sig == prev_issue_sig:
                logger.warning(f"Deterministic validation error repeated ({cur_sig}); halting further retries.", "CONTENT")
                break
            prev_issue_sig = cur_sig

        timings["total_ms"] = int((time.perf_counter() - t_start) * 1000)

        if best_val.is_valid and repaired_from_val is not None:
            self._record_repaired_lessons(repaired_from_val, topic)

        if not best_val.is_valid:
            return ToolResult(
                success=False,
                error=f"Generated content failed quality validation: {'; '.join(best_val.detected_issues)}",
                data={
                    "validation": best_val.to_dict(),
                    "failure_kind": "deterministic_validation",
                    "timings": timings,
                    "partial_content": best_text,
                },
            )

        from core.doc_formatting import build_validated_document_metadata
        meta = build_validated_document_metadata(
            topic,
            doc_type="pptx" if style == "slides" else "docx",
            style=style,
            explicit_title="",
        )
        structured = parse_markdown_to_structured_doc(best_text, fallback_title=meta.clean_title, subject=meta.clean_title)
        final_meta = build_validated_document_metadata(
            topic,
            doc_type="pptx" if style == "slides" else "docx",
            style=style,
            explicit_title=structured.title,
        )
        return ToolResult(
            success=True,
            output=best_text,
            data={
                "content": best_text,
                "title": final_meta.clean_title,
                "short_header": final_meta.short_header,
                "filename_stem": final_meta.filename_stem,
                "word_count": best_val.word_count,
                "section_count": max(best_val.section_count, len(structured.sections)),
                "tokens_used": total_tokens,
                "tokens_per_sec": last_tps,
                "validation": best_val.to_dict(),
                "timings": timings,
            },
            verified=True,
            verification_summary=f"Validated {best_val.word_count} words across {best_val.section_count} sections ({timings['inference_calls']} inference call(s)).",
        )

    @staticmethod
    def _record_repaired_lessons(failed_val: Any, topic: str) -> None:
        """Persist verified error->fix lessons after a corrective retry resolves real validation defects."""
        try:
            from memory.database import db as _aria_db
            if not hasattr(_aria_db, "record_lesson"):
                return
            details = getattr(failed_val, "details", None) or {}
            for lx in (details.get("latex_lessons") or [])[:3]:
                if isinstance(lx, dict) and lx.get("error_pattern") and lx.get("fix_rule"):
                    _aria_db.record_lesson(
                        "latex",
                        str(lx["error_pattern"]),
                        str(lx["fix_rule"]),
                        error_sig=str(lx.get("error_sig") or ""),
                        example_context=topic[:100],
                    )
            if details.get("python_syntax_errors"):
                _aria_db.record_lesson(
                    "python",
                    "invalid Python syntax in generated snippet",
                    "Verify balanced parentheses/colons and use raw strings r'...' for LaTeX backslashes inside Python.",
                    error_sig="python_syntax_error_doc",
                    example_context=topic[:100],
                )
            if details.get("truncation"):
                _aria_db.record_lesson(
                    "document",
                    "truncated output / unclosed code block",
                    "Close every fenced block cleanly and finish sections concisely within the token budget.",
                    error_sig="doc_truncation_unclosed_fence",
                    example_context=topic[:100],
                )
        except Exception:
            pass

    def _execute_sectioned(
        self,
        topic: str,
        style: str,
        extra: str,
        context_note: str,
        cancel_event: Optional[threading.Event],
        pause_event: Optional[threading.Event],
        progress_cb: Optional[Callable[[str], None]],
        t_start: float,
    ) -> ToolResult:
        """
        Generate long documents section-by-section so valid sections are preserved
        and only a failing section is retried.
        """
        timings: dict[str, Any] = {"inference_calls": 0, "inference_ms": 0, "validation_ms": 0, "retry_ms": 0}
        context_block = f"Relevant context:\n{context_note}\n" if context_note else ""
        constraints_block = f"Constraints: {extra}\n" if extra else ""

        plan_prompt = ContentValidator.render_template(
            _SECTION_PLAN_TEMPLATE,
            {"STYLE": style, "TOPIC": topic, "CONTEXT_BLOCK": context_block},
        )
        timings["inference_calls"] += 1
        t0 = time.perf_counter()
        plan_resp = self.inference.generate_json(
            prompt=plan_prompt,
            system_prompt="Return concise JSON outline only.",
            max_tokens=300,
            cancel_event=cancel_event,
        )
        timings["inference_ms"] += int((time.perf_counter() - t0) * 1000)

        if getattr(plan_resp, "user_cancelled", False) or (cancel_event and cancel_event.is_set()):
            return ToolResult(success=False, error="Content generation cancelled by user.", data={"failure_kind": "cancelled", "timings": timings})

        from core.doc_formatting import build_validated_document_metadata
        doc_title = build_validated_document_metadata(topic, doc_type="docx", style=style).clean_title
        section_titles: list[str] = []
        if plan_resp.success:
            from models.base_client import LLMResponse as _LLMResp, parse_llm_json_response
            if isinstance(plan_resp, _LLMResp):
                jr = parse_llm_json_response(plan_resp)
                parsed = jr.parsed if (jr.success and isinstance(jr.parsed, dict)) else None
            else:
                try:
                    parsed = json.loads(plan_resp.text)
                except Exception:
                    parsed = None
            if isinstance(parsed, dict):
                if parsed.get("title"):
                    doc_title = str(parsed["title"]).strip()
                section_titles = [str(s).strip() for s in (parsed.get("sections") or []) if str(s).strip()][:5]
        if len(section_titles) < 3:
            section_titles = [
                f"Fundamentals of {doc_title}",
                "Core Formulation & Mechanisms",
                "Worked Examples & Applications",
                "Summary & Key Takeaways",
            ]

        valid_sections: list[str] = []
        total_tokens = int(getattr(plan_resp, "tokens_used", 0) or 0)
        last_tps = float(getattr(plan_resp, "tokens_per_sec", 0) or 0.0)

        for idx, sec_title in enumerate(section_titles, 1):
            if not self._check_pause_or_cancel(cancel_event, pause_event):
                return ToolResult(success=False, error="Content generation cancelled by user.", data={"failure_kind": "cancelled", "timings": timings})

            if progress_cb:
                try:
                    progress_cb(f"Drafting section {idx}/{len(section_titles)}: {sec_title[:40]}...")
                except Exception:
                    pass

            sec_prompt = ContentValidator.render_template(
                _SECTION_WRITE_TEMPLATE,
                {
                    "SECTION_TITLE": sec_title,
                    "STYLE": style,
                    "DOC_TITLE": doc_title,
                    "TOPIC": topic,
                    "CONSTRAINTS_BLOCK": constraints_block,
                },
            )

            sec_ok_text = ""
            sec_last_err = ""
            for attempt in range(self.MAX_CORRECTIVE_ATTEMPTS + 1):
                if not self._check_pause_or_cancel(cancel_event, pause_event):
                    return ToolResult(success=False, error="Content generation cancelled by user.", data={"failure_kind": "cancelled", "timings": timings})
                timings["inference_calls"] += 1
                ti = time.perf_counter()
                prompt_to_send = sec_prompt if attempt == 0 else (
                    f"{sec_prompt}\nFix this defect from the previous draft of this section: {sec_last_err}"
                )
                s_resp = self.inference.generate(
                    prompt=prompt_to_send,
                    system_prompt=CONTENT_SYSTEM_PROMPT,
                    task_type="content",
                    max_tokens=900,
                    cancel_event=cancel_event,
                    think=False,
                )
                timings["inference_ms"] += int((time.perf_counter() - ti) * 1000)
                if attempt > 0:
                    timings["retry_ms"] += int((time.perf_counter() - ti) * 1000)
                total_tokens += int(getattr(s_resp, "tokens_used", 0) or 0)
                if getattr(s_resp, "tokens_per_sec", 0):
                    last_tps = float(s_resp.tokens_per_sec)

                if getattr(s_resp, "user_cancelled", False) or (cancel_event and cancel_event.is_set()):
                    return ToolResult(success=False, error="Content generation cancelled by user.", data={"failure_kind": "cancelled", "timings": timings})
                if not s_resp.success:
                    sec_last_err = s_resp.error or "Inference error"
                    break

                cand = (s_resp.text or "").strip()
                # Strip accidental repeated '# Document Title' emitted inside a section body
                cand = re.sub(r"^#\s+[^\n]+\n+", "", cand).strip()
                m_dup_h = re.match(r"^##\s+([^\n]+)", cand)
                if not m_dup_h:
                    cand = f"## {sec_title}\n\n{cand}"
                elif m_dup_h.group(1).strip().lower() != sec_title.strip().lower():
                    # Model started directly with a subheading; keep under the planned section title
                    cand = f"## {sec_title}\n\n{cand}"

                tv = time.perf_counter()
                s_val = ContentValidator.validate(cand, topic=f"{topic} {sec_title}", length="short", doc_type="docx")
                timings["validation_ms"] += int((time.perf_counter() - tv) * 1000)
                if s_val.is_valid:
                    sec_ok_text = cand
                    break
                cur_err = "; ".join(s_val.detected_issues)
                if attempt > 0 and cur_err == sec_last_err:
                    break
                sec_last_err = cur_err

            if sec_ok_text:
                valid_sections.append(sec_ok_text)
            else:
                logger.warning(f"Section '{sec_title}' skipped after bounded retries ({sec_last_err})", "CONTENT")

        if not valid_sections:
            timings["total_ms"] = int((time.perf_counter() - t_start) * 1000)
            return ToolResult(
                success=False,
                error="Failed to generate valid document sections.",
                data={"failure_kind": "deterministic_validation", "timings": timings},
            )

        merged = f"# {doc_title}\n\n" + "\n\n".join(valid_sections)
        final_val = ContentValidator.validate(merged, topic=topic, length="long", doc_type="docx")
        timings["total_ms"] = int((time.perf_counter() - t_start) * 1000)
        if not final_val.is_valid:
            return ToolResult(
                success=False,
                error=f"Merged document failed validation: {'; '.join(final_val.detected_issues)}",
                data={"validation": final_val.to_dict(), "failure_kind": "deterministic_validation", "timings": timings, "partial_content": merged},
            )

        from core.doc_formatting import build_validated_document_metadata
        structured = parse_markdown_to_structured_doc(merged, fallback_title=doc_title, subject=topic)
        final_meta = build_validated_document_metadata(topic, doc_type="pptx" if style == "slides" else "docx", style=style, explicit_title=structured.title)
        return ToolResult(
            success=True,
            output=merged,
            data={
                "content": merged,
                "title": final_meta.clean_title,
                "short_header": final_meta.short_header,
                "filename_stem": final_meta.filename_stem,
                "word_count": final_val.word_count,
                "section_count": len(structured.sections),
                "tokens_used": total_tokens,
                "tokens_per_sec": last_tps,
                "validation": final_val.to_dict(),
                "timings": timings,
            },
            verified=True,
            verification_summary=f"Validated {final_val.word_count} words across {len(structured.sections)} sections ({timings['inference_calls']} inference calls).",
        )

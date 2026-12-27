"""ARIA Orchestrator Deterministic Media, Document & Takeover Pipelines Mixin (Phase 1 Modular)."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from config import (
    DESKTOP_DIR,
    DOCUMENTS_DIR,
    DOWNLOADS_DIR,
    REACT_MAX_CONSECUTIVE_ERRORS,
    REACT_MAX_ITERATIONS,
    SCREENSHOT_TEMP_DIR,
    WORKSPACE_DIR,
)
from core.canvas_schema import (
    COMPONENT_REGISTRY,
    get_component_capabilities,
    normalize_component_type,
    parse_mermaid_pie_spec,
    parse_mermaid_to_flowchart_spec,
    validate_response_blocks,
    validate_visual_component,
)
from core.content_validator import ContentValidator, sanitize_model_output
from core.contracts import (
    DeliverableType,
    FailureCategory,
    IntentCategory,
    OutcomeStatus,
    ResponseMode,
    RouteConfidence,
    TaskContract,
    VISUAL_DELIVERABLE_TYPES,
    VisualizationFamily,
)
from core.intent import (
    DocumentRequestSpec,
    IntentDecision,
    build_task_contract,
    classify_intent,
    detect_document_request,
    detect_domain_ambiguity,
    extract_requested_save_dir,
    generate_smart_filename,
    is_document_followup,
    normalize_informal_command,
)
from core.orchestrator_types import (
    CHAT_SYSTEM_PROMPT,
    ORCHESTRATOR_SYSTEM_PROMPT,
    ExecutionResult,
    _ExecutionContext,
    _friendly_error_summary,
    _orch_db_proxy as db,
)
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT, build_chat_system_prompt
from core.recovery import RecoveryEngine, classify_failure
from core.task_manager import TaskState
from core.verifier import (
    VerificationEngine,
    VerificationReport,
    _component_has_valid_payload,
    verify_visual_contract_alignment,
)
from memory.logger import logger
from models.base_client import LLMResponse
from safety.secrets import redact_secrets, redact_structured
from safety.security import AuthorizationLedger, PermissionLevel, SecurityEngine, SideEffectCategory, classify_action_effect
from tools.registry import ToolRegistry, ToolResult


class OrchestratorPipelinesMixin:
    """ARIA Orchestrator Deterministic Media, Document & Takeover Pipelines Mixin (Phase 1 Modular)."""

    def _reobserve_after_takeover(
        self,
        ctx: _ExecutionContext,
        contract: TaskContract | None,
        emit: Callable[[dict[str, Any]], None],
    ) -> str:
        """Safely re-observe live browser DOM or desktop window state after pause/user takeover."""
        obs_parts: list[str] = []
        allowed = set(getattr(contract, "allowed_tools", []) or []) if contract else set()
        bc = self.tools.get_tool("browser_control")
        if bc is not None and (not allowed or "browser_control" in allowed):
            has_pg = bool(hasattr(bc, "has_active_page") and bc.has_active_page())
            if has_pg:
                t_meta = self._build_trusted_meta(ctx)
                res = self.tools.execute("browser_control", {"action": "get_state"}, trusted_meta=t_meta)
                self._update_op_context(ctx, "browser_control", {"action": "get_state"}, res)
                if res.output or res.error:
                    obs_parts.append(f"[BROWSER LIVE STATE]\n{res.output or res.error}")
        da = self.tools.get_tool("desktop_automation")
        if da is not None and (not obs_parts) and (not allowed or "desktop_automation" in allowed):
            app_target = str((contract.application if contract else "") or ctx.op_context.get("app_name") or "").strip()
            params_d = {"action": "inspect_controls", "app_name": app_target} if app_target else {"action": "list_windows"}
            res_d = self.tools.execute("desktop_automation", params_d, trusted_meta=self._build_trusted_meta(ctx))
            self._update_op_context(ctx, "desktop_automation", params_d, res_d)
            if res_d.output or res_d.error:
                obs_parts.append(f"[DESKTOP LIVE STATE]\n{res_d.output or res_d.error}")
        if obs_parts:
            self._push_activity(ctx, emit, "Re-observed live UI state after resume", "completed")
        return "\n\n".join(obs_parts)


    def _execute_grounded_document_pipeline(
        self,
        *,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        att_bundle: dict[str, Any],
        reference_context: str,
        history_messages: list[dict[str, str]] | None,
        emit: Callable[[dict[str, Any]], None],
    ) -> ExecutionResult:
        """
        Answer questions / solve problems strictly grounded in extracted attachment structure,
        honestly failing on unreadable/missing scans and executing bounded batch continuations
        when multi-item tutorials exceed a single generation pass.
        """
        from core.content_validator import sanitize_model_output
        from core.document_intel import evaluate_document_coverage

        t0 = ctx.started_at
        all_unreadable = bool(att_bundle.get("all_unreadable"))
        sources = list(att_bundle.get("sources") or contract.sources or [])
        manifest = dict(att_bundle.get("manifest") or contract.coverage or {})
        doc_names = ", ".join(str(s.get("name") or "file") for s in sources) or "attached document"
        unresolved_scopes = list(manifest.get("unresolved_scopes") or [])

        self._push_activity(ctx, emit, f"Extracting structure from {doc_names}", "completed" if not all_unreadable else "failed")

        if all_unreadable or not str(att_bundle.get("context_text") or "").strip():
            err_lines = [
                f"- **{s.get('name', 'Document')}** (`{s.get('status', 'unreadable')}`): {s.get('error') or 'No readable text layer found.'}"
                for s in sources
            ]
            fail_msg = (
                "I cannot read text from the attached document(s):\n\n"
                + ("\n".join(err_lines) if err_lines else "- Document could not be parsed.")
                + "\n\nPlease attach a text-based PDF, DOCX, TXT, CSV, XLSX, or PPTX file."
            )
            emit({"type": "final_answer", "content": fail_msg})
            vrep = self.verifier.verify_task(
                command, [], task_id=ctx.task_id, conversation_id=ctx.conversation_id,
                contract=contract, final_output=fail_msg,
            )
            v_dict = {
                "verified": False,
                "summary": vrep.summary,
                "checks": vrep.checks,
                "outcomes": vrep.outcomes,
                "overall_status": "failed",
                "verified_basis": vrep.verified_basis,
                "delivery_stage": vrep.delivery_stage,
                "sources": sources,
                "coverage": manifest,
                "failure_category": "extraction",
                "trace_id": ctx.task_id,
            }
            emit({"type": "verification_result", **v_dict})
            dur = int((time.perf_counter() - t0) * 1000)
            return ExecutionResult(
                command=command,
                success=False,
                summary=vrep.summary,
                final_output=fail_msg,
                error="; ".join(s.get("error") or s.get("status") or "" for s in sources),
                verification=v_dict,
                total_duration_ms=dur,
                timings={"total_ms": dur, "inference_calls": 0},
                activity=list(ctx.activity),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        expected_items = list(manifest.get("expected_items") or [])
        if unresolved_scopes and not expected_items:
            avail_secs = [
                str(sc.get("title") or "")
                for s in sources
                for sc in (s.get("sections") or [])
                if isinstance(sc, dict) and sc.get("title")
            ][:12]
            fail_scope_msg = (
                f"I could not locate the requested scope in **{doc_names}**: {', '.join(unresolved_scopes)}.\n\n"
                + (f"Available sections/sheets found: {', '.join(avail_secs)}" if avail_secs else "No matching section, sheet, or page range was found.")
            )
            emit({"type": "final_answer", "content": fail_scope_msg})
            contract.coverage = manifest
            contract.sources = sources
            vrep = self.verifier.verify_task(
                command, [], task_id=ctx.task_id, conversation_id=ctx.conversation_id,
                contract=contract, final_output=fail_scope_msg,
            )
            v_dict = {
                "verified": False,
                "summary": vrep.summary,
                "checks": vrep.checks,
                "outcomes": vrep.outcomes,
                "overall_status": "failed",
                "verified_basis": vrep.verified_basis,
                "delivery_stage": vrep.delivery_stage,
                "sources": sources,
                "coverage": manifest,
                "failure_category": "scope_unresolved",
                "trace_id": ctx.task_id,
            }
            emit({"type": "verification_result", **v_dict})
            dur = int((time.perf_counter() - t0) * 1000)
            return ExecutionResult(
                command=command,
                success=False,
                summary=vrep.summary,
                final_output=fail_scope_msg,
                error=f"Unresolved document scope: {', '.join(unresolved_scopes)}",
                verification=v_dict,
                total_duration_ms=dur,
                timings={"total_ms": dur, "inference_calls": 0},
                activity=list(ctx.activity),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        sys_prompt = build_chat_system_prompt(
            contract.response_mode,
            contract=contract,
        )
        req_fmt = str(getattr(contract, "formatting", "") or "").strip()
        fmt_rule = f"REQUIRED OUTPUT FORMAT PER ITEM (FOLLOW STRICTLY): {req_fmt}" if req_fmt else ""
        item_texts = dict(manifest.get("item_texts") or {})
        short_labels = dict(manifest.get("short_labels") or {})
        target_secs = [str(s) for s in (manifest.get("target_sections") or []) if str(s).strip()]
        doc_ctx_block = str(att_bundle.get("context_text") or "").strip()
        msg_id = f"msg-{ctx.task_id}"

        def _human_lbl(iid: str) -> str:
            return str(short_labels.get(iid) or iid)

        prof_cfg = self._inference_profile_dict()
        effective_ctx = max(2048, int(prof_cfg.get("num_ctx") or 4096))
        prof_predict = min(4096, max(768, int(prof_cfg.get("num_predict") or prof_cfg.get("max_tokens") or 2048)))
        detailed_fmt = bool(
            req_fmt and re.search(r"\b(?:step[\s\-]?by[\s\-]?step|proof|derive|full\s+working|explain|verify|given|formula)\b", req_fmt, re.I)
        )
        batch_cap = (
            (2 if detailed_fmt else 3)
            if effective_ctx <= 2500
            else ((3 if detailed_fmt else 4) if effective_ctx <= 4500 else (4 if detailed_fmt else 5))
        )
        tok_per_item = 420 if detailed_fmt else 300
        sys_toks = max(80, (len(sys_prompt or "") + 3) // 4)
        min_input_reserve = 780 if effective_ctx <= 2500 else 1200
        max_safe_out = max(650, min(prof_predict, effective_ctx - sys_toks - min_input_reserve - 96))

        answer_started_emitted = False

        def _stream_doc_prompt(
            prompt_body: str,
            *,
            include_full_doc: bool = False,
            max_tok: int = 1200,
        ) -> dict[str, Any]:
            nonlocal answer_started_emitted
            safe_tok = max(600, min(int(max_tok or 1200), max_safe_out))
            trim_budget = max(560, effective_ctx - safe_tok - sys_toks - 96)

            protected_parts = [p for p in (fmt_rule, f"USER REQUEST:\n{prompt_body}") if p]
            protected_text = "\n\n".join(protected_parts).strip()
            prot_toks = max(64, (len(protected_text) + 3) // 4)
            avail_ref_toks = max(0, trim_budget - prot_toks - 72)

            doc_header = f"[GROUNDED DOCUMENT(S): {doc_names}" + (f" | TARGET SCOPE: {', '.join(target_secs)}" if target_secs else "") + "]"
            if include_full_doc or not expected_items:
                max_ref_chars = max(600, avail_ref_toks * 3)
                ref_piece = doc_ctx_block[:max_ref_chars] if doc_ctx_block else doc_header
            elif avail_ref_toks >= 260 and doc_ctx_block:
                max_ref_chars = min(1400, max(240, (avail_ref_toks - 120) * 3))
                ref_piece = f"{doc_header}\n{doc_ctx_block[:max_ref_chars]}"
            else:
                ref_piece = doc_header

            full_user_content = f"{ref_piece}\n\n{protected_text}".strip() if ref_piece else protected_text
            hist_clean = [
                {"role": m["role"], "content": m["content"], "_truncatable": True}
                for m in (history_messages or [])[-4:]
                if m.get("role") in ("user", "assistant") and m.get("content")
            ]

            if not answer_started_emitted:
                emit({"type": "answer_started", "message_id": msg_id, "response_mode": contract.response_mode})
                answer_started_emitted = True

            last_resp: LLMResponse | None = None
            last_text = ""
            for attempt in (0, 1):
                raw_msgs = (
                    [{"role": "user", "content": protected_text, "_protected": True}]
                    if attempt == 1 and last_resp is not None and self._classify_llm_failure(last_resp) == FailureCategory.CONTEXT_OVERFLOW
                    else hist_clean + [{"role": "user", "content": full_user_content, "_protected": True}]
                )
                msgs = self._trim_messages(raw_msgs, token_budget=trim_budget)
                ctx.inference_calls += 1
                buf: list[str] = []
                last_flush = time.perf_counter()
                streamed_chars = 0

                def on_tok(delta: str, count: int) -> None:
                    nonlocal last_flush, streamed_chars
                    buf.append(delta)
                    streamed_chars += len(delta)
                    now = time.perf_counter()
                    if len(buf) >= 6 or (now - last_flush) >= 0.075:
                        chunk = "".join(buf)
                        buf.clear()
                        last_flush = now
                        emit({"type": "answer_delta", "message_id": msg_id, "delta": chunk})

                resp = self._call_structured_chat(
                    messages=msgs,
                    system_prompt=sys_prompt,
                    max_tokens=safe_tok,
                    on_token=on_tok,
                    cancel_event=ctx.cancel_event,
                    ctx=ctx,
                )
                if buf:
                    chunk = "".join(buf)
                    streamed_chars += len(chunk)
                    emit({"type": "answer_delta", "message_id": msg_id, "delta": chunk})
                    buf.clear()
                ctx.total_tokens += getattr(resp, "tokens_used", 0) or 0
                last_resp = resp
                last_text = sanitize_model_output(getattr(resp, "text", "") or "")
                fail_cat = self._classify_llm_failure(resp)

                if getattr(resp, "user_cancelled", False) or ctx.cancel_event.is_set():
                    return {
                        "text": last_text,
                        "truncated": False,
                        "success": False,
                        "cancelled": True,
                        "error": "Cancelled by user.",
                        "failure_category": "",
                    }
                if getattr(resp, "success", True):
                    truncated_hit = bool(getattr(resp, "truncated", False) or getattr(resp, "done_reason", "") == "length")
                    return {
                        "text": last_text,
                        "truncated": truncated_hit,
                        "success": True,
                        "cancelled": False,
                        "error": "",
                        "failure_category": FailureCategory.GENERATION_TRUNCATED if truncated_hit else "",
                    }
                # Only retry once if nothing has streamed yet and time budget permits
                recoverable = fail_cat in (
                    FailureCategory.INFERENCE_TIMEOUT,
                    FailureCategory.CONTEXT_OVERFLOW,
                    FailureCategory.MODEL_INFERENCE,
                )
                time_ok = (time.perf_counter() - t0) < min(180.0, ctx.max_wall_seconds - 25.0)
                if attempt == 0 and recoverable and not streamed_chars and not last_text and time_ok:
                    retry_lbl = (
                        "Retrying with reduced reference context"
                        if fail_cat == FailureCategory.CONTEXT_OVERFLOW
                        else "Retrying local inference pass"
                    )
                    self._push_activity(ctx, emit, retry_lbl, "running", str(getattr(resp, "error", "") or "")[:120])
                    continue
                return {
                    "text": last_text,
                    "truncated": bool(getattr(resp, "truncated", False)),
                    "success": False,
                    "cancelled": False,
                    "error": str(getattr(resp, "error", "") or "Local model inference failed."),
                    "failure_category": fail_cat or FailureCategory.MODEL_INFERENCE,
                }

            return {
                "text": last_text,
                "truncated": False,
                "success": False,
                "cancelled": False,
                "error": str(getattr(last_resp, "error", "") or "Local model inference failed."),
                "failure_category": FailureCategory.MODEL_INFERENCE,
            }

        emit({"type": "task_stage", "stage": "generating", "message": f"Analyzing {doc_names}..."})
        collected_parts: list[str] = []
        last_truncated = False
        any_truncated = False
        llm_failed = False
        last_llm_error = ""
        last_failure_category = ""

        obj_hdr = f"OBJECTIVE: {contract.objective or command}"
        if expected_items and len(expected_items) > batch_cap:
            first_batch = expected_items[:batch_cap]
            first_lbls = [_human_lbl(iid) for iid in first_batch]
            first_prompts = "\n\n".join(item_texts[iid] for iid in first_batch if iid in item_texts)
            b1_tok = min(max_safe_out, max(760, tok_per_item * len(first_batch)))
            p1 = (
                f"{obj_hdr}\n{command}\n\n"
                f"Solve items {', '.join(first_lbls)} cleanly and substantively (use exact headings like "
                f"'### {first_lbls[0]}'; a continuation pass will handle remaining items):\n{first_prompts}"
            )
            b_res = _stream_doc_prompt(p1, include_full_doc=False, max_tok=b1_tok)
        elif expected_items:
            all_lbls = [_human_lbl(iid) for iid in expected_items]
            all_prompts = "\n\n".join(item_texts[iid] for iid in expected_items if iid in item_texts)
            b1_tok = min(max_safe_out, max(820, tok_per_item * max(2, len(expected_items))))
            hdr_hint = ", ".join(f"'### {lbl}'" for lbl in all_lbls)
            p1 = (
                f"{obj_hdr}\n{command}\n\n"
                f"Start directly with the Markdown heading {hdr_hint} (do NOT replace the question number heading with a generic title) "
                f"and solve cleanly and substantively:\n{all_prompts}"
            )
            b_res = _stream_doc_prompt(p1, include_full_doc=False, max_tok=b1_tok)
        else:
            b1_tok = min(max_safe_out, 1400)
            b_res = _stream_doc_prompt(f"{obj_hdr}\n{command}", include_full_doc=True, max_tok=b1_tok)

        if b_res["text"]:
            collected_parts.append(b_res["text"])
        last_truncated = bool(b_res["truncated"])
        any_truncated = any_truncated or last_truncated
        if not b_res["success"] and not b_res["cancelled"]:
            llm_failed = True
            last_llm_error = b_res["error"]
            last_failure_category = b_res["failure_category"]

        full_text = "\n\n".join(p for p in collected_parts if p).strip()
        cov = evaluate_document_coverage(manifest, full_text, required_formatting=req_fmt) if expected_items else manifest

        # Bounded targeted continuations for remaining, incomplete, format-missing, or length-truncated items
        cont_round = 0
        max_cont_rounds = max(2, min(6, ((len(expected_items) + batch_cap - 1) // max(1, batch_cap)) + 1)) if expected_items else 0
        no_progress_rounds = 0
        while (
            expected_items
            and not llm_failed
            and (
                cov.get("missing_items")
                or cov.get("incomplete_items")
                or cov.get("format_missing_items")
                or last_truncated
            )
            and cont_round < max_cont_rounds
            and not ctx.cancel_event.is_set()
            and (time.perf_counter() - t0) < min(240.0, ctx.max_wall_seconds - 18.0)
        ):
            rem_ids = list(dict.fromkeys(
                list(cov.get("missing_items") or [])
                + list(cov.get("incomplete_items") or [])
                + list(cov.get("format_missing_items") or [])
            ))[:batch_cap]
            if not rem_ids:
                break
            rem_prompts = "\n\n".join(item_texts[iid] for iid in rem_ids if iid in item_texts)
            if not rem_prompts:
                break
            prev_sub = int(cov.get("substantive_count") or 0)
            cont_round += 1
            rem_lbls = [_human_lbl(iid) for iid in rem_ids]
            rem_tok = min(max_safe_out, max(720, tok_per_item * len(rem_ids)))
            self._push_activity(ctx, emit, f"Completing remaining items ({', '.join(rem_lbls)})", "running")
            emit({"type": "answer_delta", "message_id": msg_id, "delta": "\n\n"})
            p_cont = (
                f"{obj_hdr}\n"
                f"Begin directly with heading '### {rem_lbls[0]}' and write complete, substantive solutions ONLY for: {', '.join(rem_lbls)} "
                f"for: {command}\n"
                f"Do NOT repeat items already solved completely, and NEVER write placeholders.\n\n{rem_prompts}"
            )
            b_cont = _stream_doc_prompt(p_cont, include_full_doc=False, max_tok=rem_tok)
            if b_cont["text"]:
                collected_parts.append(b_cont["text"])
                full_text = "\n\n".join(p for p in collected_parts if p).strip()
            last_truncated = bool(b_cont["truncated"])
            any_truncated = any_truncated or last_truncated
            if not b_cont["success"] and not b_cont["cancelled"]:
                llm_failed = True
                last_llm_error = b_cont["error"]
                last_failure_category = b_cont["failure_category"]
                self._push_activity(ctx, emit, f"Batch {cont_round} failed", "failed", last_llm_error[:120])
                break
            cov = evaluate_document_coverage(manifest, full_text, required_formatting=req_fmt)
            self._push_activity(ctx, emit, f"Completed batch {cont_round}", "completed")
            if int(cov.get("substantive_count") or 0) <= prev_sub and not b_cont["text"]:
                no_progress_rounds += 1
                if no_progress_rounds >= 1:
                    break

        unread_notes: list[str] = []
        for s in sources:
            if s.get("truncated") and s.get("truncation_note"):
                unread_notes.append(f"{s.get('name', 'Document')}: {s['truncation_note']}")
            elif s.get("unread_pages_count") or s.get("unreadable_pages"):
                up_list = list(s.get("unreadable_pages") or [])
                ucnt = int(s.get("unread_pages_count") or len(up_list))
                up_str = f" (page(s) {', '.join(str(p) for p in up_list[:6])})" if up_list else ""
                unread_notes.append(
                    f"{s.get('name', 'Document')}: {ucnt} page(s){up_str} contained no extractable text (possibly scanned images without OCR)."
                )
        if unread_notes and not re.search(
            r"\bsource\s+coverage\s+notice\b|\b(?:document|content|extract(?:ed|ion))\s+(?:was\s+)?truncated\b|\bno\s+extractable\s+text\b",
            full_text,
            re.IGNORECASE,
        ):
            full_text = (full_text + "\n\n> **Source Coverage Notice:** " + " ".join(unread_notes)).strip()

        if ctx.cancel_event.is_set():
            emit({"type": "answer_completed", "message_id": msg_id, "cancelled": True, "content": full_text})
            return ExecutionResult(
                command=command,
                success=False,
                cancelled=True,
                final_output=full_text or "Task stopped by user.",
                error="Cancelled by user.",
                total_duration_ms=int((time.perf_counter() - t0) * 1000),
                timings={"total_ms": int((time.perf_counter() - t0) * 1000), "inference_calls": ctx.inference_calls},
                activity=list(ctx.activity),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        if llm_failed and not full_text.strip():
            fail_msg = _friendly_error_summary(last_llm_error or "Local inference failed.")
            contract.coverage = cov
            contract.sources = sources
            emit({"type": "answer_completed", "message_id": msg_id, "content": fail_msg})
            v_dict = {
                "verified": False,
                "summary": fail_msg,
                "checks": [],
                "outcomes": [],
                "overall_status": "failed",
                "verified_basis": "none",
                "delivery_stage": "generation",
                "sources": sources,
                "coverage": cov,
                "failure_category": last_failure_category or FailureCategory.MODEL_INFERENCE,
                "trace_id": ctx.task_id,
            }
            emit({"type": "verification_result", **v_dict})
            emit({"type": "final_answer", "content": fail_msg, "verified": False, "verification": v_dict, "sources": sources, "coverage": cov})
            dur = int((time.perf_counter() - t0) * 1000)
            return ExecutionResult(
                command=command,
                success=False,
                partial_success=False,
                summary=fail_msg,
                final_output=fail_msg,
                error=last_llm_error or fail_msg,
                verification=v_dict,
                total_duration_ms=dur,
                timings={"total_ms": dur, "inference_calls": ctx.inference_calls},
                activity=list(ctx.activity),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        if llm_failed and full_text.strip():
            full_text = (
                f"{full_text}\n\n> **Partial Generation Notice:** Some remaining items could not be completed "
                f"because local inference failed ({_friendly_error_summary(last_llm_error)}). Completed solutions above are preserved."
            ).strip()

        emit({"type": "answer_completed", "message_id": msg_id, "content": full_text})

        contract.coverage = cov
        contract.sources = sources
        emit({"type": "document_coverage", "coverage": cov, "sources": sources})

        vrep = self.verifier.verify_task(
            command, [], task_id=ctx.task_id, conversation_id=ctx.conversation_id,
            contract=contract, final_output=full_text,
        )
        is_partial = bool(vrep.overall_status == "partial" or cov.get("status") == "partial" or (llm_failed and bool(full_text.strip())))
        overall_ok = bool(vrep.verified) and not is_partial and not llm_failed
        fail_cat = ""
        if not overall_ok:
            if last_failure_category:
                fail_cat = last_failure_category
            elif all_unreadable:
                fail_cat = FailureCategory.EXTRACTION
            elif unresolved_scopes:
                fail_cat = FailureCategory.SCOPE_RESOLUTION
            elif any_truncated:
                fail_cat = FailureCategory.GENERATION_TRUNCATED
            else:
                fail_cat = FailureCategory.VERIFY
        v_dict = {
            "verified": bool(overall_ok),
            "summary": vrep.summary,
            "checks": vrep.checks,
            "outcomes": vrep.outcomes,
            "overall_status": "partial" if is_partial else vrep.overall_status,
            "verified_basis": vrep.verified_basis,
            "delivery_stage": vrep.delivery_stage,
            "sources": sources,
            "coverage": cov,
            "failure_category": fail_cat,
            "trace_id": ctx.task_id,
        }
        emit({"type": "verification_result", **v_dict})
        emit({"type": "final_answer", "content": full_text, "verified": overall_ok, "verification": v_dict, "sources": sources, "coverage": cov})
        dur = int((time.perf_counter() - t0) * 1000)
        return ExecutionResult(
            command=command,
            success=overall_ok,
            partial_success=is_partial,
            summary=vrep.summary,
            final_output=full_text,
            error="" if overall_ok else (last_llm_error or "; ".join(vrep.failures) or vrep.summary),
            verification=v_dict,
            total_duration_ms=dur,
            timings={"total_ms": dur, "inference_calls": ctx.inference_calls},
            activity=list(ctx.activity),
            contract=contract.to_dict(),
            response_mode=contract.response_mode,
        )


    def _execute_direct_media_pipeline(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        emit: Callable[[dict[str, Any]], None],
        browser_headless: Optional[bool] = None,
    ) -> ExecutionResult:
        t0 = ctx.started_at
        fp = contract.fast_path
        action = fp.get("action", "play")
        app_req = fp.get("app", "")
        svc = fp.get("service", "YouTube")
        channel = fp.get("channel", "")
        query = fp.get("query", "") or channel or svc

        # Map requested application to browser channel safely; visibility comes ONLY from trusted runtime metadata
        browser_ch = "chrome" if "chrome" in app_req.lower() else ("msedge" if "edge" in app_req.lower() else "chrome")
        use_headless = False if browser_headless is None else bool(browser_headless)
        if ctx.browser_headless is None:
            ctx.browser_headless = use_headless

        plan_steps = [p.to_dict() for p in contract.plan_steps]
        if plan_steps:
            emit({"type": "plan_ready", "steps": plan_steps})

        step_records: list[dict[str, Any]] = []
        service_urls = {"YouTube": "https://www.youtube.com/", "Spotify": "https://open.spotify.com/"}
        target_url = next((e.raw_text for e in contract.entities if e.entity_type == "url"), "") or service_urls.get(svc, "https://www.youtube.com/")

        def _exec_browser_step(step_num: int, label: str, b_params: dict[str, Any]) -> ToolResult:
            emit({"type": "task_stage", "stage": "executing", "message": f"{label}..."})
            self._push_activity(ctx, emit, label, "running")
            actual_tool, res, gate_status, exec_params, dur_s = self._execute_validated_tool(
                ctx=ctx,
                step_num=step_num,
                tool_name="browser_control",
                raw_args=b_params,
                emit=emit,
                iteration=step_num,
                rec_engine=None,
                check_contract=False,
                skip_duplicate_check=True,
            )
            safe_p = {k: v for k, v in exec_params.items() if not str(k).startswith("_")}
            step_records.append({
                "step_number": step_num,
                "tool_name": actual_tool,
                "params": safe_p,
                "success": res.success,
                "output": res.output or "",
                "error": res.error or "",
                "duration_ms": dur_s,
                "data": res.data or {},
                "verified": res.verified,
            })
            if ctx.task_id and gate_status not in ("security_blocked", "permission_denied"):
                db.save_task_step(
                    task_id=ctx.task_id, step_num=step_num, tool_name=actual_tool,
                    params=safe_p, success=res.success, output=res.output or "",
                    error=res.error or "", duration_ms=dur_s,
                    verification={"verified": res.verified, "summary": res.verification_summary},
                )
            emit({"type": "tool_completed" if res.success else "tool_failed", "step": step_num, "tool": actual_tool, "success": res.success, "output": (res.output or "")[:400], "error": res.error or "", "duration_ms": dur_s})
            if gate_status not in ("security_blocked", "permission_denied"):
                emit({"type": "tool_result", "step": step_num, "tool": actual_tool, "success": res.success, "output": (res.output or "")[:400], "error": res.error or "", "duration_ms": dur_s, "verified": res.verified})
            self._push_activity(ctx, emit, label if res.success else f"{label} — failed", "completed" if res.success else "failed", res.error)
            return res

        # Step 1: Open target browser & navigate to service (skip navigation if only pausing/resuming already-open page)
        bc_tool = self.tools.get_tool("browser_control")
        has_active_pg = bool(bc_tool and hasattr(bc_tool, "has_active_page") and bc_tool.has_active_page())
        if action in ("play", "search") or not has_active_pg:
            r1 = _exec_browser_step(
                1,
                f"Opened {app_req or 'browser'} on {svc or target_url}",
                {"action": "navigate", "url": target_url, "browser_channel": browser_ch},
            )
            if ctx.cancel_event.is_set():
                return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)
            if not r1.success:
                return self._finalize_media_outcome(command, ctx, contract, step_records, emit)

        if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
            return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)

        # Step 2: Search & select matching channel/video with exact preserved entity string
        if action in ("play", "search") and query and query.lower() != svc.lower():
            r2 = _exec_browser_step(
                len(step_records) + 1,
                f"Located channel '{channel}' and selected video" if channel else f"Searched and selected '{query}'",
                {
                    "action": "search_and_select",
                    "query": query,
                    "target_kind": "channel_video" if channel else "video",
                    "browser_channel": browser_ch,
                },
            )
            # Dependency gate: do NOT run downstream media_action if channel/video selection failed
            if ctx.cancel_event.is_set():
                return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)
            if not r2.success:
                return self._finalize_media_outcome(command, ctx, contract, step_records, emit)

        if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
            return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)

        # Step 3: Start / pause / resume & empirically verify active playback
        if action in ("play", "pause", "resume"):
            r3 = _exec_browser_step(
                len(step_records) + 1,
                "Verified active playback" if action in ("play", "resume") else "Paused media playback",
                {"action": "media_action", "media_action": action, "expected_channel": channel},
            )

        return self._finalize_media_outcome(command, ctx, contract, step_records, emit)


    def _finalize_media_outcome(
        self,
        command: str,
        ctx: _ExecutionContext,
        contract: TaskContract,
        step_records: list[dict[str, Any]],
        emit: Callable[[dict[str, Any]], None],
    ) -> ExecutionResult:
        emit({"type": "task_stage", "stage": "verifying", "message": "Verifying media playback & channel match..."})
        vrep = self.verifier.verify_task(
            command, step_records, task_id=ctx.task_id, conversation_id=ctx.conversation_id, contract=contract
        )
        emit({
            "type": "verification_result",
            "verified": vrep.verified,
            "summary": vrep.summary,
            "checks": vrep.checks,
            "outcomes": vrep.outcomes,
            "overall_status": vrep.overall_status,
        })

        last_ok = next((s for s in reversed(step_records) if s.get("success")), {})
        d_last = last_ok.get("data") or {}
        if vrep.verified:
            ch_txt = d_last.get("channel_name") or contract.fast_path.get("channel") or contract.service or "requested source"
            title_txt = d_last.get("media_title") or d_last.get("title") or "selected video"
            fp_action = str(contract.fast_path.get("action") or "").strip().lower()
            cmd_l_m = (command or "").lower()
            if not fp_action:
                if re.search(r"\bunmute\b", cmd_l_m):
                    fp_action = "unmute"
                elif re.search(r"\bmute\b", cmd_l_m):
                    fp_action = "mute"
                elif re.search(r"\bpause\b", cmd_l_m):
                    fp_action = "pause"
                elif re.search(r"\bresume\b", cmd_l_m):
                    fp_action = "resume"
            if fp_action == "pause" or (fp_action in ("", "play") and d_last.get("paused") is True):
                final_msg = "Paused playback."
            elif fp_action == "mute":
                final_msg = "Muted playback."
            elif fp_action == "unmute":
                final_msg = "Unmuted playback."
            elif fp_action == "resume":
                final_msg = (
                    f"Resumed and verified playback of **{title_txt}**"
                    + (f" from **{ch_txt}**" if ch_txt else "")
                    + (f" in {contract.application}." if contract.application else ".")
                )
            else:
                final_msg = (
                    f"Started and verified playback of **{title_txt}**"
                    + (f" from **{ch_txt}**" if ch_txt else "")
                    + (f" in {contract.application}." if contract.application else ".")
                )
            if fp_action not in ("pause", "mute", "unmute") and d_last.get("current_time_t2") is not None:
                final_msg += f" ({d_last.get('current_time_t1', 0):.1f}s → {d_last.get('current_time_t2', 0):.1f}s)."
        else:
            last_err = next((s.get("error") for s in reversed(step_records) if not s.get("success") and s.get("error")), "")
            site_note = f"{contract.application or 'Browser'} and {contract.service}" if any(o.get("key") == "site_loaded" and o.get("status") == OutcomeStatus.VERIFIED for o in vrep.outcomes) else "The requested media task"
            ch = contract.fast_path.get("channel") or contract.fast_path.get("query") or ""
            final_msg = (
                f"{site_note} is open, but I could not complete and verify playback"
                + (f" for **{ch}**" if ch else "")
                + f".\n\n- {last_err or '; '.join(vrep.failures)}"
                + ("\n- Please provide the direct channel/video link or start playback manually if autoplay/CAPTCHA is blocking the browser." if last_err else "")
            )

        task_res_comp = {
            "version": 1,
            "type": "task_result",
            "title": "Media Playback Verification",
            "data": {"overall_status": vrep.overall_status, "outcomes": vrep.outcomes, "url": d_last.get("url", "")},
        }
        self._attach_and_emit_component(ctx, task_res_comp, f"msg-{ctx.task_id}", emit)
        emit({"type": "final_answer", "content": final_msg, "verified": vrep.verified, "components": list(ctx.components)})
        total_ms = int((time.perf_counter() - ctx.started_at) * 1000)
        return ExecutionResult(
            command=command,
            success=vrep.verified,
            partial_success=(not vrep.verified and vrep.overall_status == "partially_completed"),
            steps=step_records,
            summary=vrep.summary,
            final_output=final_msg,
            error="" if vrep.verified else "; ".join(vrep.failures),
            verification={
                "verified": vrep.verified,
                "summary": vrep.summary,
                "checks": vrep.checks,
                "outcomes": vrep.outcomes,
                "overall_status": vrep.overall_status,
                "verified_basis": vrep.verified_basis,
                "delivery_stage": vrep.delivery_stage,
                "sources": list(ctx.contract.sources or []) if ctx.contract else [],
                "coverage": dict(ctx.contract.coverage or {}) if ctx.contract else {},
                "failure_category": "" if vrep.verified else "verify",
                "trace_id": ctx.task_id,
            },
            total_duration_ms=total_ms,
            timings={"total_ms": total_ms, "inference_calls": 0},
            components=list(ctx.components),
            activity=list(ctx.activity),
            contract=contract.to_dict(),
            response_mode=contract.response_mode,
        )


    def _execute_direct_document_pipeline(
        self,
        command: str,
        spec: DocumentRequestSpec,
        ctx: _ExecutionContext,
        context_note: str,
        rec_engine: RecoveryEngine,
        emit: Callable[[dict[str, Any]], None],
    ) -> ExecutionResult:
        t0 = ctx.started_at
        from core.doc_formatting import build_validated_document_metadata

        plan_meta = build_validated_document_metadata(
            command,
            doc_type=spec.doc_type,
            style=spec.style,
            explicit_title=getattr(spec, "clean_title", "") or spec.topic,
            save_dir=getattr(spec, "save_dir", ""),
        )
        clean_subj = plan_meta.clean_title

        plan_steps = [
            {"step": 1, "title": f"Prepare structured {spec.style} content on {clean_subj[:45]}", "tool": "content_generator"},
            {"step": 2, "title": f"Render and format {spec.doc_type.upper()} document", "tool": "office_suite"},
            {"step": 3, "title": "Reopen and verify file contents on disk", "tool": "verifier"},
        ]
        if spec.open_app and not spec.edit_active_word:
            plan_steps.append({"step": 4, "title": f"Open document in {spec.doc_type.upper()} viewer", "tool": "office_suite"})

        emit({"type": "plan_ready", "steps": plan_steps})

        if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
            return self._finalize_result(command, ctx, [], "", cancelled=True, emit=emit)

        # Step 1: Content generation (1 inference call, bounded retries inside ContentGeneratorTool)
        self._push_activity(ctx, emit, f"Generating {spec.style} on {clean_subj[:40]}", "running")
        emit({"type": "task_stage", "stage": "generating", "message": f"Preparing detailed {spec.style} on {clean_subj[:45]}..."})

        explicit_sc = getattr(spec, "slide_count", None)
        sp_cnt = int(getattr(spec, "speaker_count", None) or 0)
        dur_mins = int(getattr(spec, "duration_minutes", None) or 0)
        ex_cnt = int(getattr(spec, "example_count", None) or 0)
        pg_cnt = getattr(spec, "page_count", None)

        extra_instr_parts: list[str] = [
            f"Begin Line 1 with '# {clean_subj}' (concise clean topic title only; zero prompt meta-text)."
        ]
        if spec.doc_type == "pptx":
            if explicit_sc:
                sc_cnt = int(explicit_sc)
                target_sec_cnt = max(2, sc_cnt - 1)
                extra_instr_parts.append(
                    f"Structure as {target_sec_cnt} concise presentation slides using '## Slide Title' headings "
                    "plus 'Speaker Notes:' (2-3 spoken sentences) on every slide."
                )
            elif sp_cnt >= 2:
                per_sp = 3 if (dur_mins >= sp_cnt * 4 or sp_cnt <= 3) else 2
                sc_cnt = min(16, 3 + sp_cnt * per_sp)
                target_sec_cnt = sc_cnt - 1
                pace_hint = f" (~{round(dur_mins / sp_cnt, 1)} min per speaker)" if dur_mins else ""
                extra_instr_parts.append(
                    f"Design a multi-speaker presentation with {target_sec_cnt} content slides using '## Slide Title' headings: "
                    f"start with '## Agenda & Presenter Roadmap', then dedicated presenter sections across all {sp_cnt} speakers{pace_hint} "
                    f"('## Speaker 1: ...', ..., {per_sp} slides per speaker), and close with '## Key Takeaways & Summary'. "
                    "Keep bullets concise (3-5 complete bullets per slide, 8-15 words each), concrete conceptual titles, "
                    "and include substantive 'Speaker Notes:' (2-3 spoken sentences) under every slide."
                )
            elif dur_mins:
                sc_cnt = min(14, max(5, round(dur_mins / 1.5) + 1))
                target_sec_cnt = sc_cnt - 1
                extra_instr_parts.append(
                    f"Structure for a {dur_mins}-minute talk as {target_sec_cnt} concise slides using '## Slide Title' headings "
                    "(including Agenda and Key Takeaways), 3-5 complete bullets each, plus 'Speaker Notes:' on every slide."
                )
            elif ex_cnt:
                sc_cnt = min(14, max(6, ex_cnt + 4))
                target_sec_cnt = sc_cnt - 1
                extra_instr_parts.append(
                    f"Structure as {target_sec_cnt} concise slides using '## Slide Title' headings covering {ex_cnt} concrete worked examples, "
                    "each with 3-5 complete bullets and 'Speaker Notes:'."
                )
            else:
                extra_instr_parts.append(
                    "Structure as 5 to 7 concise presentation slides using '## Slide Title' headings, "
                    "each with 3 to 5 crisp complete bullet points and 'Speaker Notes:'."
                )
        else:
            if ex_cnt:
                extra_instr_parts.append(f"Include {ex_cnt} concrete worked examples with complete explanations.")
            if pg_cnt:
                extra_instr_parts.append(f"Provide thorough depth appropriate for roughly {int(pg_cnt)} pages.")

        if spec.doc_type == "pdf" and re.search(r"\b(?:latex|tex\s+based|\.tex)\b", command or "", re.IGNORECASE):
            extra_instr_parts.append(
                "Note: this PDF is typeset with offline KaTeX math (`$...$`, `$$...$$`); include textbook-quality sections, "
                "worked step-by-step solved examples, clear equations, and summary tables."
            )
        if spec.doc_type == "pdf" and re.search(r"\btextbook\b", command or "", re.IGNORECASE):
            extra_instr_parts.append("Structure at textbook depth with clear progressive chapters and worked examples.")
        if spec.doc_type in ("pdf", "docx") and getattr(spec, "wants_visuals", False) and not re.search(r"\b(?:python|code|script|matplotlib)\b", command or "", re.IGNORECASE):
            extra_instr_parts.append(
                'When illustrating concepts, emit 1 fenced ```aria-canvas block matching EXACTLY '
                '{"type":"educational_diagram","title":"...","data":{"kind":"concept_map","nodes":[{"id":"n1","label":"..."}],"edges":[{"from":"n1","to":"n2","label":"..."}]}} '
                '(or a ```mermaid flowchart TD block). Do NOT emit custom ```json diagram formats or Python matplotlib scripts.'
            )
        eff_length = "long" if (spec.doc_type == "pptx" and (sp_cnt >= 2 or dur_mins >= 12 or (explicit_sc or 0) >= 9)) else spec.length
        cg_params: dict[str, Any] = {
            "topic": clean_subj,
            "style": spec.style,
            "length": eff_length,
            **({"extra_instructions": " ".join(extra_instr_parts)} if extra_instr_parts else {}),
        }
        cg_runtime: dict[str, Any] = {
            "_cancel_event": ctx.cancel_event,
            "_pause_event": ctx.pause_event,
            "_context_note": context_note[:1200],
            "_progress_callback": lambda msg: emit({"type": "step_progress", "tool": "content_generator", "message": msg}),
        }
        emit({"type": "tool_call", "step": 1, "tool": "content_generator", "params": {"topic": clean_subj, "style": spec.style, "length": eff_length}})
        st1 = time.perf_counter()
        cg_res: ToolResult = self.tools.execute(
            "content_generator",
            cg_params,
            trusted_meta=self._build_trusted_meta(ctx),
            internal_runtime=cg_runtime,
        )
        dur1 = int((time.perf_counter() - st1) * 1000)

        cg_timings = (cg_res.data or {}).get("timings") or {}
        ctx.inference_calls += int(cg_timings.get("inference_calls", 1))
        ctx.total_tokens += int((cg_res.data or {}).get("tokens_used", 0) or 0)

        step1_rec = {
            "step_number": 1,
            "tool_name": "content_generator",
            "params": {"topic": spec.topic, "style": spec.style, "length": spec.length},
            "success": cg_res.success,
            "output": (cg_res.output or "")[:600],
            "error": cg_res.error or "",
            "duration_ms": dur1,
            "data": cg_res.data or {},
            "verified": cg_res.verified,
        }
        if ctx.task_id:
            db.save_task_step(
                task_id=ctx.task_id,
                step_num=1,
                tool_name="content_generator",
                params=step1_rec["params"],
                success=cg_res.success,
                output=cg_res.output or "",
                error=cg_res.error or "",
                duration_ms=dur1,
                verification={"verified": cg_res.verified, "summary": cg_res.verification_summary},
            )
        emit({
            "type": "tool_result",
            "step": 1,
            "tool": "content_generator",
            "success": cg_res.success,
            "output": f"Generated {(cg_res.data or {}).get('word_count', 0)} words across {(cg_res.data or {}).get('section_count', 0)} sections" if cg_res.success else "",
            "error": cg_res.error or "",
            "duration_ms": dur1,
            "verified": cg_res.verified,
        })

        if ctx.cancel_event.is_set() or (cg_res.data or {}).get("failure_kind") == "cancelled":
            return self._finalize_result(command, ctx, [step1_rec], "", cancelled=True, emit=emit)

        if not cg_res.success:
            friendly = _friendly_error_summary(cg_res.error, doc_type="Word document" if spec.doc_type == "docx" else spec.doc_type.upper())
            return self._finalize_result(command, ctx, [step1_rec], friendly, emit=emit, timings=cg_timings, explicit_error=cg_res.error)

        if not self._wait_if_paused(ctx, emit):
            return self._finalize_result(command, ctx, [step1_rec], "", cancelled=True, emit=emit)

        # Step 2: Deterministic document construction (validated metadata, clean filenames, record-bound visuals)
        self._push_activity(ctx, emit, "Content generated & validated", "completed")
        self._push_activity(ctx, emit, f"Building {spec.doc_type.upper()} document", "running")
        emit({"type": "task_stage", "stage": "rendering", "message": f"Creating and formatting the {spec.doc_type.upper()} document..."})
        meta_final = build_validated_document_metadata(
            command,
            doc_type=spec.doc_type,
            style=spec.style,
            explicit_title=str((cg_res.data or {}).get("title") or clean_subj),
            save_dir=getattr(spec, "save_dir", ""),
        )
        title_clean = meta_final.clean_title
        short_header = meta_final.short_header
        ext = f".{spec.doc_type}"
        save_dir_name = (
            getattr(spec, "save_dir", "")
            or extract_requested_save_dir(command)
            or str((ctx.contract.constraints or {}).get("save_directory") or "")
            if ctx.contract else getattr(spec, "save_dir", "") or extract_requested_save_dir(command)
        )
        folder_map = {
            "Desktop": DESKTOP_DIR,
            "Downloads": DOWNLOADS_DIR,
            "Documents": DOCUMENTS_DIR,
            "Workspace": WORKSPACE_DIR,
        }
        target_base_dir = folder_map.get(save_dir_name, DOCUMENTS_DIR)
        if spec.filename_hint:
            filename = spec.filename_hint
            if not filename.lower().endswith(ext):
                filename += ext
            if save_dir_name and not any(sep in filename for sep in ("/", "\\", ":")):
                filename = f"{save_dir_name}/{filename}"
        else:
            smart = generate_smart_filename(topic=clean_subj, title=title_clean, doc_type=spec.doc_type, style=spec.style)
            cand_path = target_base_dir / smart
            if cand_path.exists():
                stem = cand_path.stem
                found_alt = False
                for idx in range(2, 50):
                    alt = target_base_dir / f"{stem}_v{idx}{ext}"
                    if not alt.exists():
                        smart = alt.name
                        found_alt = True
                        break
                if not found_alt:
                    smart = f"{stem}_{int(time.time())}{ext}"
            filename = f"{save_dir_name}/{smart}" if save_dir_name else smart

        off_params: dict[str, Any] = {
            "doc_type": spec.doc_type,
            "filename": filename,
            "title": title_clean,
            "short_header": short_header,
            "content": cg_res.output,
            "open_app": spec.open_app,
            "mode": "edit_active_word" if spec.edit_active_word else "create",
            **({"slide_count": spec.slide_count} if spec.slide_count else {}),
            **({"speaker_count": sp_cnt} if sp_cnt else {}),
            **({"duration_minutes": dur_mins} if dur_mins else {}),
        }
        # Detect theme / saved Template Library name / photo & diagram enrichment cleanly
        low_cmd = (command or "").lower()
        design_dna_for_vis: dict[str, Any] | None = None
        try:
            from core.template_intel import DESIGNER_THEMES
            for t_key, t_val in DESIGNER_THEMES.items():
                if t_key.replace("_", " ") in low_cmd or t_val["label"].lower() in low_cmd:
                    off_params["theme"] = t_key
                    design_dna_for_vis = t_val
                    break
            m_tpl = re.search(r"\busing\s+(?:the\s+)?[\"']?([A-Za-z0-9_\-\s]{2,48}?)[\"']?\s+template\b", command or "", re.IGNORECASE)
            if m_tpl and hasattr(db, "get_template_by_name"):
                tpl_rec = db.get_template_by_name(m_tpl.group(1).strip(), doc_type=spec.doc_type)
                if tpl_rec:
                    off_params["template_name"] = tpl_rec["name"]
                    design_dna_for_vis = dict(tpl_rec.get("design_dna") or {}) or design_dna_for_vis
        except Exception:
            pass

        images_excluded = bool(
            re.search(
                r"\b(?:no\s+(?:images?|photos?|pictures?)|without\s+(?:images?|photos?|pictures?)|"
                r"(?:don'?t|do\s+not|never|avoid|skip)\s+(?:add|include|insert|use|put|embed)\s+(?:any\s+)?(?:images?|photos?|pictures?)|"
                r"text[\s\-]?only)\b",
                low_cmd,
            )
        )
        wants_web_photos = (not images_excluded) and (not spec.edit_active_word) and (
            spec.doc_type == "pptx"
            or bool(getattr(spec, "wants_visuals", False))
            or bool(re.search(r"\b(?:with\s+(?:photos?|images?|pictures?)|include\s+(?:photos?|images?)|real\s+images?)\b", low_cmd))
        )
        if wants_web_photos:
            from tools.web_images import build_grounded_visual_query, should_use_vector_diagram

            q_list: list[Any] = []
            if spec.doc_type == "pptx":
                # Build concrete domain-grounded queries mapped strictly by immutable slide_id
                slide_blocks = re.split(r"^##\s+", cg_res.output or "", flags=re.MULTILINE)
                slide_idx_c = 0
                for blk in slide_blocks[1:]:
                    lines_b = [ln.strip() for ln in blk.splitlines() if ln.strip()]
                    if not lines_b:
                        continue
                    slide_idx_c += 1
                    st_raw = re.sub(r"^(?:Slide\s*\d+\s*[:\-]\s*|[#*\d.\s]+)", "", lines_b[0], flags=re.I).strip()
                    bullets_b = [ln[2:].strip() for ln in lines_b[1:] if ln.startswith(("- ", "* ", "• "))]
                    v_kind, v_query = build_grounded_visual_query(title_clean, st_raw, bullets_b)
                    if v_kind != "none" and v_query and len(q_list) < 3:
                        q_list.append({
                            "slide_id": f"slide_{slide_idx_c}",
                            "visual_kind": v_kind,
                            "query": v_query,
                        })
                if not q_list and not should_use_vector_diagram(title_clean):
                    q_list.append(title_clean[:80])
            else:
                if title_clean and not should_use_vector_diagram(title_clean):
                    q_list.append(title_clean[:80])
                for h_raw in re.findall(r"^#{1,3}\s+(.+)$", cg_res.output or "", re.MULTILINE):
                    h_clean = re.sub(r"^(?:Slide\s*\d+\s*[:\-]\s*|[#*\d.\s]+)", "", h_raw, flags=re.I).strip()
                    vk, vq = build_grounded_visual_query(title_clean, h_clean, [])
                    if vk == "web_photo" and vq and vq not in q_list:
                        q_list.append(vq[:80])
                    if len(q_list) >= 2:
                        break
            if q_list:
                off_params["image_queries"] = q_list

        wants_vis = bool(
            getattr(spec, "wants_visuals", False)
            or (ctx.contract and ctx.contract.constraints.get("wants_visuals"))
        )
        emb_comps: list[dict[str, Any]] = []
        emb_images: list[dict[str, str]] = []
        if wants_vis and spec.doc_type in ("docx", "pdf", "pptx") and not spec.edit_active_word:
            # For technical topics/diagrams/charts, pair vector diagrams alongside web photos when applicable
            from tools.web_images import should_use_vector_diagram
            if spec.doc_type in ("docx", "pdf") or should_use_vector_diagram(f"{command} {spec.topic}") or bool(re.search(r"\b(?:diagram|chart|graph|plot|flowchart|architecture)\b", low_cmd)):
                emb_comps = self._build_inline_visuals_for_document(command, spec, cg_res.output or "")
                # If content_generator produced no valid Canvas/Mermaid block (e.g. invented custom JSON),
                # run one bounded schema-constrained visual synthesis call so requested PDF/DOCX diagrams are actually rendered.
                if not emb_comps and not ctx.cancel_event.is_set():
                    try:
                        from core.canvas_schema import validate_visual_component
                        from core.task_graph import VISUAL_SPEC_JSON_SCHEMA
                        from models.base_client import parse_llm_json_response

                        ctx.inference_calls += 1
                        vis_prompt = (
                            f"Design ONE clear, accurate diagram or math_graph for this document topic: {title_clean}\n"
                            f"User request: {command[:260]}\n"
                            "Return minified JSON matching ONE of (choose concept_map/flowchart for conceptual/process topics, math_graph ONLY for mathematical/wave/function topics):\n"
                            '- {"type":"educational_diagram","title":"...","data":{"kind":"concept_map","nodes":[{"id":"n1","label":"..."}],"edges":[{"from":"n1","to":"n2","label":"..."}]}}\n'
                            '- {"type":"flowchart","title":"...","data":{"direction":"TD","nodes":[{"id":"n1","label":"...","shape":"pill|rect|diamond"}],"edges":[{"from":"n1","to":"n2","label":"..."}]}}\n'
                            '- {"type":"math_graph","title":"...","data":{"variable":"x","x_min":<num>,"x_max":<num>,"x_label":"...","y_label":"...","expressions":[{"expr":"<RHS formula of x>","label":"..."}]}}'
                        )
                        try:
                            jr_raw = self.inference.generate_json(
                                prompt=vis_prompt,
                                system_prompt="Return ONLY single-line valid JSON matching the requested schema. Zero prose.",
                                max_tokens=700,
                                cancel_event=ctx.cancel_event,
                                json_schema=VISUAL_SPEC_JSON_SCHEMA,
                            )
                        except TypeError:
                            jr_raw = self.inference.generate_json(
                                prompt=vis_prompt,
                                system_prompt="Return ONLY single-line valid JSON matching the requested schema. Zero prose.",
                                max_tokens=700,
                                cancel_event=ctx.cancel_event,
                            )
                        jr = parse_llm_json_response(jr_raw)
                        ctx.total_tokens += getattr(jr, "tokens_used", 0) or 0
                        parsed_v = jr.parsed if (jr.success and isinstance(jr.parsed, dict)) else None
                        if parsed_v:
                            cands_v = parsed_v["blocks"] if isinstance(parsed_v.get("blocks"), list) else [parsed_v]
                            for cv in cands_v[:2]:
                                if not isinstance(cv, dict):
                                    continue
                                ok_v, clean_v, _ = validate_visual_component(cv)
                                if not ok_v:
                                    ok_v, clean_v, _ = validate_visual_component(self._normalize_visual_candidate(cv))
                                if ok_v:
                                    emb_comps.append(clean_v)
                    except Exception as vis_exc:
                        logger.debug(f"Document visual synthesis fallback skipped: {vis_exc}", "CANVAS")
                # Strip custom pseudo-diagram or embedded ARIA Canvas ```json blocks when code wasn't requested
                if not re.search(r"\b(?:json|code|script|program)\b", low_cmd):
                    _strip_visual_json_types = {
                        "educational_diagram", "flowchart", "math_graph",
                        "line_chart", "bar_chart", "pie_chart", "donut_chart",
                        "scatter_plot", "histogram", "timeline", "comparison",
                    }
                    def _strip_fake_diag_json(m_j: re.Match[str]) -> str:
                        body_j = (m_j.group(1) or "").strip()
                        if re.search(r'"(?:diagram_type|basis_states|superposition_vector|chart_type|visual_type)"', body_j):
                            return "\n\n"
                        if body_j.startswith("{"):
                            try:
                                import json as _json_mod
                                obj_j = _json_mod.loads(body_j)
                                if isinstance(obj_j, dict):
                                    if (
                                        str(obj_j.get("type") or "").lower() in _strip_visual_json_types
                                        and isinstance(obj_j.get("data"), dict)
                                    ):
                                        return "\n\n"
                                    if isinstance(obj_j.get("blocks"), list) and any(
                                        isinstance(b, dict)
                                        and str(b.get("type") or "").lower() in _strip_visual_json_types
                                        and isinstance(b.get("data"), dict)
                                        for b in obj_j["blocks"]
                                    ):
                                        return "\n\n"
                            except Exception:
                                pass
                        return m_j.group(0)
                    cleaned_json_md = re.sub(
                        r"(?:^|\n)```json[ \t]*\n([\s\S]*?)```[ \t]*(?:\n|$)",
                        _strip_fake_diag_json,
                        str(off_params.get("content") or ""),
                        flags=re.IGNORECASE,
                    )
                    off_params["content"] = re.sub(r"\n{3,}", "\n\n", cleaned_json_md).strip()
                if emb_comps:
                    emb_images = self._render_components_to_temp_images(
                        emb_comps,
                        theme="dark" if spec.doc_type == "pptx" else "light",
                        design_dna=design_dna_for_vis,
                    )
                    if emb_images:
                        off_params["images"] = emb_images
                        # Remove fenced diagram/aria-canvas specs from rendered document prose once embedded as crisp PNG figures
                        cleaned_doc_md = re.sub(
                            r"(?:^|\n)```(?:mermaid|flowchart|aria-canvas)[ \t]*\n[\s\S]*?```[ \t]*(?:\n|$)",
                            "\n\n",
                            str(off_params.get("content") or ""),
                            flags=re.IGNORECASE,
                        )
                        off_params["content"] = re.sub(r"\n{3,}", "\n\n", cleaned_doc_md).strip()
                        for c_emb in emb_comps:
                            ctx.components.append(c_emb)
                            emit({"type": "visual_component", "component": c_emb})
        try:
            actual_off_tool, off_res, gate_status, exec_off_params, dur2 = self._execute_validated_tool(
                ctx=ctx,
                step_num=2,
                tool_name="office_suite",
                raw_args=off_params,
                emit=emit,
                iteration=2,
                rec_engine=rec_engine,
                check_contract=False,
                skip_duplicate_check=True,
            )
        finally:
            if emb_images:
                from core.som import cleanup_temp_files
                cleanup_temp_files([im.get("path", "") for im in emb_images if im.get("path")])
        if gate_status == "security_blocked":
            return self._finalize_result(command, ctx, [step1_rec], off_res.error, emit=emit, explicit_error=off_res.error)
        if gate_status == "permission_denied":
            msg = "Document write declined by user."
            return self._finalize_result(command, ctx, [step1_rec], msg, emit=emit, explicit_error=msg)
        if gate_status == "cancelled":
            return self._finalize_result(command, ctx, [step1_rec], "", cancelled=True, emit=emit)

        step2_rec = {
            "step_number": 2,
            "tool_name": actual_off_tool,
            "params": {k: v for k, v in exec_off_params.items() if k != "content"},
            "success": off_res.success,
            "output": off_res.output or "",
            "error": off_res.error or "",
            "duration_ms": dur2,
            "data": off_res.data or {},
            "verified": off_res.verified,
        }
        if ctx.task_id:
            db.save_task_step(
                task_id=ctx.task_id,
                step_num=2,
                tool_name=actual_off_tool,
                params=step2_rec["params"],
                success=off_res.success,
                output=off_res.output or "",
                error=off_res.error or "",
                duration_ms=dur2,
                verification={"verified": off_res.verified, "summary": off_res.verification_summary},
            )
        emit({
            "type": "tool_result",
            "step": 2,
            "tool": actual_off_tool,
            "success": off_res.success,
            "output": off_res.output or "",
            "error": off_res.error or "",
            "duration_ms": dur2,
            "verified": off_res.verified,
        })

        steps = [step1_rec, step2_rec]
        if not off_res.success:
            self._push_activity(ctx, emit, f"Building {spec.doc_type.upper()} failed", "failed", off_res.error)
            friendly = _friendly_error_summary(off_res.error, doc_type=spec.doc_type.upper())
            return self._finalize_result(command, ctx, steps, friendly, emit=emit, timings=cg_timings, explicit_error=off_res.error)

        self._push_activity(ctx, emit, f"Saved {Path((off_res.data or {}).get('file_path', filename)).name}", "completed")
        if bool((off_res.data or {}).get("app_opened")):
            self._push_activity(ctx, emit, "Opened in Microsoft Word" if spec.doc_type == "docx" else "Opened in viewer", "completed")

        # Build clean user-facing final response
        d_out = off_res.data or {}
        fpath = d_out.get("file_path", "")
        wc = d_out.get("word_count", 0)
        hc = d_out.get("section_count", 0)
        opened = bool(d_out.get("app_opened"))
        if spec.doc_type == "pptx" and d_out.get("slides"):
            stat_str = f"({int(d_out['slides'])} slides)"
        elif spec.doc_type == "pdf" and d_out.get("pages"):
            stat_str = f"({int(d_out['pages'])} pages)"
        else:
            stat_str = f"({wc} words, {hc} sections)"
        latex_note = ""
        if spec.doc_type == "pdf" and re.search(r"\b(?:latex|tex\s+based|\.tex)\b", command or "", re.IGNORECASE):
            import shutil as _shutil
            has_tex = any(_shutil.which(b) for b in ("pdflatex", "xelatex", "lualatex", "tectonic"))
            if not has_tex:
                eng_lbl = "Studio HTML + offline KaTeX" if d_out.get("pdf_engine") == "studio" else str(d_out.get("pdf_engine") or "ReportLab")
                latex_note = (
                    f"\n\n> **Typesetting Note:** No local LaTeX compiler (`pdflatex`/`tectonic`) is installed on this PC, "
                    f"so this PDF was rendered with **{eng_lbl}**."
                )
        final_msg = (
            f"Created and verified **{Path(fpath).name if fpath else title_clean}** "
            f"{stat_str}."
            + (" Opened in Microsoft Word." if (opened and spec.doc_type == "docx") else (" Opened in your default viewer." if opened else ""))
            + (f"\n\nSaved to `{fpath}`" if fpath else "")
            + latex_note
        )
        timings = {
            **cg_timings,
            "render_ms": dur2,
            "total_ms": int((time.perf_counter() - t0) * 1000),
            "inference_calls": ctx.inference_calls,
            "tokens_used": ctx.total_tokens,
        }
        return self._finalize_result(command, ctx, steps, final_msg, emit=emit, timings=timings)


    def _execute_direct_export_prior(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        emit: Callable[[dict[str, Any]], None],
    ) -> ExecutionResult:
        fp = contract.fast_path
        doc_type = str(fp.get("doc_type") or "pdf").lower()
        topic = str(fp.get("topic") or "ARIA Export").strip()
        content = str(fp.get("content") or "").strip()
        comps = list(fp.get("components") or [])
        smart_name = generate_smart_filename(topic=topic, title=topic, doc_type=doc_type, style="report")
        ext_exp = f".{doc_type}"
        cand_exp = DOCUMENTS_DIR / smart_name
        if cand_exp.exists():
            stem_exp = cand_exp.stem
            found_exp = False
            for idx in range(2, 50):
                alt_exp = DOCUMENTS_DIR / f"{stem_exp}_v{idx}{ext_exp}"
                if not alt_exp.exists():
                    smart_name = alt_exp.name
                    found_exp = True
                    break
            if not found_exp:
                smart_name = f"{stem_exp}_{int(time.time())}{ext_exp}"
        emb_images = self._render_components_to_temp_images(comps, theme="dark" if doc_type == "pptx" else "light")
        off_args: dict[str, Any] = {
            "doc_type": doc_type,
            "filename": smart_name,
            "title": topic,
            "content": content,
            "open_app": bool(re.search(r"\b(?:open|launch|show)\b", command.lower())),
            "mode": "create",
        }
        if emb_images:
            off_args["images"] = emb_images
        lbl = f"Exporting previous response to {doc_type.upper()}"
        emit({"type": "task_stage", "stage": "rendering", "message": lbl})
        self._push_activity(ctx, emit, lbl, "running")
        try:
            actual_tool, off_res, gate_status, exec_params, dur_ms = self._execute_validated_tool(
                ctx=ctx, step_num=1, tool_name="office_suite", raw_args=off_args, emit=emit, iteration=1, check_contract=True
            )
        finally:
            if emb_images:
                from core.som import cleanup_temp_files
                cleanup_temp_files([im.get("path", "") for im in emb_images if im.get("path")])
        if gate_status in ("security_blocked", "permission_denied"):
            return self._finalize_result(command, ctx, [], off_res.error, emit=emit, explicit_error=off_res.error)
        step_rec = [{
            "step_number": 1, "tool_name": actual_tool,
            "params": {k: v for k, v in exec_params.items() if k != "content"},
            "success": off_res.success, "output": off_res.output or "", "error": off_res.error or "",
            "duration_ms": dur_ms, "data": off_res.data or {}, "verified": off_res.verified,
        }]
        self._push_activity(ctx, emit, lbl, "completed" if off_res.success else "failed", off_res.error)
        ans = f"Exported the prior content to **{smart_name}** (`{(off_res.data or {}).get('file_path', smart_name)}`)." if off_res.success else f"Export failed: {off_res.error}"
        return self._finalize_result(command, ctx, step_rec, ans, emit=emit, timings={"inference_calls": 0}, explicit_error="" if off_res.success else off_res.error)


    def _execute_modify_pptx_slide(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        emit: Callable[[dict[str, Any]], None],
    ) -> ExecutionResult:
        fp = contract.fast_path
        slide_num = int(fp.get("slide_number") or 1)
        pptx_path = str(fp.get("pptx_path") or "").strip()
        lbl = f"Updating slide {slide_num} in {Path(pptx_path).name}"
        emit({"type": "task_stage", "stage": "generating", "message": f"Drafting updated content for slide {slide_num}..."})
        self._push_activity(ctx, emit, lbl, "running")
        if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
            return self._finalize_result(command, ctx, [], "", cancelled=True, emit=emit)
        cg_res: ToolResult = self.tools.execute(
            "content_generator",
            {
                "topic": f"Slide {slide_num} revision for {Path(pptx_path).stem}: {command}",
                "style": "summary",
                "length": "short",
            },
            trusted_meta=self._build_trusted_meta(ctx),
            internal_runtime={"_cancel_event": ctx.cancel_event, "_pause_event": ctx.pause_event},
        )
        if ctx.cancel_event.is_set():
            return self._finalize_result(command, ctx, [], "", cancelled=True, emit=emit)
        cg_t = (cg_res.data or {}).get("timings") or {}
        ctx.inference_calls += int(cg_t.get("inference_calls", 1) if cg_res.success else 1)
        step1 = {
            "step_number": 1, "tool_name": "content_generator",
            "params": {"topic": f"Slide {slide_num} update", "style": "summary", "length": "short"},
            "success": cg_res.success, "output": (cg_res.output or "")[:500], "error": cg_res.error or "",
            "duration_ms": 0, "data": cg_res.data or {}, "verified": cg_res.verified,
        }
        if not cg_res.success:
            return self._finalize_result(command, ctx, [step1], _friendly_error_summary(cg_res.error), emit=emit, explicit_error=cg_res.error)

        # Strip markdown heading/bullet prefixes and numbered-list markers ("1. ") without stripping leading years/numbers ("2024 Revenue grew")
        lines = [re.sub(r"^(?:[-*•#]+\s+|\d+[.)]\s+)", "", ln).strip() for ln in (cg_res.output or "").splitlines() if ln.strip()]
        new_title = (lines[0] if lines else f"Slide {slide_num}")[:90]
        new_bullets = [b for b in lines[1:7] if len(b) >= 4]
        if not new_bullets and lines:
            # Single-paragraph output: extract real sentences instead of dumping raw user command as a fake bullet
            sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", lines[0]) if len(s.strip()) >= 8]
            new_bullets = sents[:6] if len(sents) > 1 else [lines[0][:200]]
        off_args = {
            "doc_type": "pptx",
            "filename": pptx_path,
            "mode": "modify_slide",
            "slide_number": slide_num,
            "title": new_title,
            "content": "\n".join(f"- {b}" for b in new_bullets),
        }
        actual_tool, off_res, gate_status, exec_params, dur_ms = self._execute_validated_tool(
            ctx=ctx, step_num=2, tool_name="office_suite", raw_args=off_args, emit=emit, iteration=2, check_contract=True
        )
        if gate_status in ("security_blocked", "permission_denied"):
            return self._finalize_result(command, ctx, [step1], off_res.error, emit=emit, explicit_error=off_res.error)
        step2 = {
            "step_number": 2, "tool_name": actual_tool,
            "params": {k: v for k, v in exec_params.items() if k != "content"},
            "success": off_res.success, "output": off_res.output or "", "error": off_res.error or "",
            "duration_ms": dur_ms, "data": off_res.data or {}, "verified": off_res.verified,
        }
        self._push_activity(ctx, emit, lbl, "completed" if off_res.success else "failed", off_res.error)
        ans = off_res.output if off_res.success else f"Could not update slide {slide_num}: {off_res.error}"
        return self._finalize_result(command, ctx, [step1, step2], ans, emit=emit, explicit_error="" if off_res.success else off_res.error)



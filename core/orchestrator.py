"""
ARIA — Unified Autonomous Execution Orchestrator (v5.1 Modular Core)
Coordinates fast-paths, grounded document/media pipelines, streaming chat/canvas,
and native Ollama tool execution via cohesive internal mixin modules:
  - core.orchestrator_context (context isolation, rolling compaction, procedural routines)
  - core.orchestrator_visuals (canvas/diagram schema synthesis, verification & streaming)
  - core.orchestrator_pipelines (media, grounded documents & HITL takeover pipelines)
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from config import DOCUMENTS_DIR, REACT_MAX_CONSECUTIVE_ERRORS, REACT_MAX_ITERATIONS, SCREENSHOT_TEMP_DIR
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
    generate_smart_filename,
    is_document_followup,
    normalize_informal_command,
)
from core.orchestrator_context import OrchestratorContextMixin
from core.orchestrator_pipelines import OrchestratorPipelinesMixin
from core.orchestrator_types import (
    CHAT_SYSTEM_PROMPT,
    ORCHESTRATOR_SYSTEM_PROMPT,
    ExecutionResult,
    _ExecutionContext,
    _friendly_error_summary,
)
from core.orchestrator_visuals import OrchestratorVisualsMixin
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT, build_chat_system_prompt
from core.recovery import RecoveryEngine, classify_failure
from core.task_manager import TaskState
from core.verifier import (
    VerificationEngine,
    VerificationReport,
    _component_has_valid_payload,
    verify_visual_contract_alignment,
)
from memory.database import db
from memory.logger import logger
from models.base_client import LLMResponse
from safety.secrets import redact_secrets, redact_structured
from safety.security import AuthorizationLedger, PermissionLevel, SecurityEngine, SideEffectCategory, classify_action_effect
from tools.registry import ToolRegistry, ToolResult


class Orchestrator(OrchestratorContextMixin, OrchestratorVisualsMixin, OrchestratorPipelinesMixin):
    """Single clean execution engine handling deterministic fast-paths, direct document pipelines, chat, and native tool loops."""

    def __init__(
        self,
        tools: ToolRegistry,
        inference_manager: Any,
        security: SecurityEngine,
    ) -> None:
        self.tools = tools
        self.inference = inference_manager
        self.security = security
        self.verifier = VerificationEngine()
        self.recovery = RecoveryEngine(inference_manager)

        self._legacy_cancel = threading.Event()
        self._legacy_pause = threading.Event()
        self._takeover_mode = False
        self._contexts: dict[str, _ExecutionContext] = {}
        self._ctx_lock = threading.Lock()
        self._ask_permission_cb: Optional[Callable[[str, str, str], bool]] = None


    def set_permission_callback(self, cb: Callable[[str, str, str], bool]) -> None:
        self._ask_permission_cb = cb


    def cancel(self, task_id: str | None = None) -> None:
        self._legacy_cancel.set()
        self._legacy_pause.clear()
        with self._ctx_lock:
            for tid, ctx in self._contexts.items():
                if not task_id or tid == task_id:
                    ctx.pause_event.clear()
                    ctx.cancel_event.set()


    def pause(self, task_id: str | None = None) -> None:
        self._legacy_pause.set()
        with self._ctx_lock:
            for tid, ctx in self._contexts.items():
                if not task_id or tid == task_id:
                    ctx.pause_event.set()


    def resume(self, task_id: str | None = None) -> None:
        self._legacy_pause.clear()
        self._takeover_mode = False
        with self._ctx_lock:
            for tid, ctx in self._contexts.items():
                if not task_id or tid == task_id:
                    ctx.takeover_mode = False
                    ctx.pause_event.clear()


    def enable_takeover(self, task_id: str | None = None) -> None:
        self._takeover_mode = True
        self._legacy_pause.set()
        with self._ctx_lock:
            for tid, ctx in self._contexts.items():
                if not task_id or tid == task_id:
                    ctx.takeover_mode = True
                    ctx.pause_event.set()


    def is_paused(self) -> bool:
        with self._ctx_lock:
            if self._contexts:
                return any(c.pause_event.is_set() for c in self._contexts.values())
        return self._legacy_pause.is_set()


    def is_cancelled(self) -> bool:
        with self._ctx_lock:
            if self._contexts:
                return any(c.cancel_event.is_set() for c in self._contexts.values())
        return self._legacy_cancel.is_set()


    def _wait_if_paused(self, ctx: _ExecutionContext, emit: Callable[[dict], None]) -> bool:
        if not ctx.pause_event.is_set():
            return not ctx.cancel_event.is_set()
        was_takeover = bool(ctx.takeover_mode or self._takeover_mode)
        emit({
            "type": "execution_paused",
            "takeover": was_takeover,
            "message": "Manual take-over active — click Resume when ready." if was_takeover else "Execution paused by user.",
        })
        while ctx.pause_event.is_set():
            if ctx.cancel_event.is_set():
                return False
            time.sleep(0.15)
        ctx.last_progress_at = time.perf_counter()
        ctx.resumed_from_pause = True
        if was_takeover or ctx.takeover_mode or self._takeover_mode:
            ctx.had_takeover = True
        emit({
            "type": "execution_resumed",
            "takeover": bool(ctx.had_takeover),
            "message": "Resuming and re-observing live environment state...",
        })
        return not ctx.cancel_event.is_set()


    def _cleanup_temp_screenshots(self) -> None:
        try:
            if SCREENSHOT_TEMP_DIR.exists():
                for p in SCREENSHOT_TEMP_DIR.glob("*"):
                    if p.is_file():
                        p.unlink(missing_ok=True)
        except Exception:
            pass


    @staticmethod
    def _extract_attachment_bundle(
        attachments: list[dict[str, Any]],
        command: str = "",
        *,
        scope_hint: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Use shared core/document_intel.py extractor for structured grounding & coverage tracking."""
        if not attachments:
            return {"docs": [], "sources": [], "manifest": {}, "context_text": "", "has_unreadable": False, "all_unreadable": False}
        if len(attachments) >= 2:
            from core.document_intel import synthesize_multi_document_bundle
            return synthesize_multi_document_bundle(
                attachments,
                command=command,
                token_budget=3200,
                scope_hint=scope_hint,
            )
        from core.document_intel import build_grounded_document_context
        return build_grounded_document_context(
            attachments,
            command=command,
            token_budget=2400,
            scope_hint=scope_hint,
        )


    def execute_command(
        self,
        command: str,
        task_id: str = "",
        attachments: list[dict[str, Any]] | None = None,
        event_callback: Optional[Callable[[dict[str, Any]], None]] = None,
        conversation_id: str = "",
        current_message_id: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
        pending_clarification: Optional[dict[str, Any]] = None,
        browser_headless: Optional[bool] = None,
        requested_mode: str = "auto",
        extra_context: str = "",
    ) -> ExecutionResult:
        # Clear legacy standalone flags when launching standalone (no external task_id)
        if not task_id:
            self._legacy_cancel.clear()
            self._legacy_pause.clear()
            self._takeover_mode = False

        t0 = time.perf_counter()
        attachments = attachments or []
        effective_cancel = cancel_event or self._legacy_cancel
        effective_pause = pause_event or self._legacy_pause

        effective_task_id = task_id or f"anon-{int(t0 * 1000)}"
        ctx = _ExecutionContext(
            task_id=effective_task_id,
            conversation_id=conversation_id,
            cancel_event=effective_cancel,
            pause_event=effective_pause,
            started_at=t0,
            last_progress_at=t0,
            browser_headless=browser_headless,
            auth_ledger=AuthorizationLedger(task_id=effective_task_id),
        )
        rec_engine = RecoveryEngine(self.inference)

        with self._ctx_lock:
            self._contexts[ctx.task_id] = ctx

        def emit(evt: dict[str, Any]) -> None:
            ctx.last_progress_at = time.perf_counter()
            if event_callback:
                try:
                    event_callback(evt)
                except Exception:
                    pass

        try:
            # Handle clarification continuation ONLY when reply actually answers the pending clarification;
            # clear/ignore stale clarification on new greetings, questions, or topic shifts.
            effective_command = (command or "").strip()
            clarification_consumed = False
            if pending_clarification and pending_clarification.get("original_command"):
                orig = str(pending_clarification["original_command"]).strip()
                choices = [str(c).strip() for c in (pending_clarification.get("choices") or []) if str(c).strip()]
                if self._should_consume_clarification(effective_command, choices):
                    clarification_consumed = True
                    reply_clean = effective_command
                    if reply_clean.isdigit() and 1 <= int(reply_clean) <= len(choices):
                        reply_clean = choices[int(reply_clean) - 1]
                    orig_fmt = str(pending_clarification.get("formatting") or "").strip()
                    effective_command = f"{orig} (Focus specifically on: {reply_clean})"
                    if orig_fmt and orig_fmt.lower() not in effective_command.lower():
                        effective_command = f"{effective_command}\nFormatting requirement: {orig_fmt}"
                    if not attachments and pending_clarification.get("attachments"):
                        attachments = list(pending_clarification.get("attachments") or [])
                elif conversation_id:
                    try:
                        db.update_conversation(conversation_id, pending_clarification={}, bump_activity=False)
                    except Exception:
                        pass

            emit({"type": "task_stage", "stage": "understanding", "message": "Understanding your request..."})
            context_bundle = db.get_context_bundle(
                effective_command,
                conversation_id=conversation_id,
                exclude_message_id=current_message_id,
            )
            prelim_ctx_snippet = self._render_context_snippet_from_bundle(context_bundle)
            # Resolve explicit current attachments OR validated persistent document follow-ups from this conversation
            prior_doc = context_bundle.get("prior_document_context") if isinstance(context_bundle, dict) else None
            effective_attachments = list(attachments or [])
            attachments_inherited = False
            if not effective_attachments:
                is_doc_fu = is_document_followup(effective_command, prior_doc, has_attachments=False)
                active_atts = context_bundle.get("active_attachments") or []
                if not is_doc_fu and active_atts:
                    is_doc_fu = is_document_followup(
                        effective_command,
                        {"attachments": active_atts, "command": ""},
                        has_attachments=False,
                    )
                if is_doc_fu:
                    src_atts = (prior_doc.get("attachments") if isinstance(prior_doc, dict) else None) or active_atts
                    for prev_att in src_atts or []:
                        if isinstance(prev_att, dict) and prev_att.get("path"):
                            effective_attachments.append({"name": prev_att.get("name", ""), "path": prev_att["path"]})
                    attachments_inherited = bool(effective_attachments)

            clean_extra = str(extra_context or "").strip()
            prelim_context = "\n\n".join(p for p in (prelim_ctx_snippet, clean_extra[:2000]) if p)

            # Build authoritative TaskContract before document extraction / context isolation so scope & intent govern both
            contract = build_task_contract(
                effective_command,
                context_text=prelim_context,
                context_bundle=context_bundle,
                attachments=effective_attachments,
                inference_manager=self.inference,
                requested_mode=requested_mode,
            )
            if not effective_attachments and contract.sources:
                effective_attachments = [
                    {"name": s.get("name", ""), "path": s["path"]}
                    for s in contract.sources
                    if isinstance(s, dict) and s.get("path")
                ]

            att_bundle = self._extract_attachment_bundle(
                effective_attachments,
                effective_command,
                scope_hint=dict(contract.scope or {}) or None,
            )
            if att_bundle.get("sources"):
                contract.sources = list(att_bundle["sources"])
                contract.relevant_sources = list(att_bundle["sources"])
            if att_bundle.get("manifest"):
                contract.coverage = dict(att_bundle["manifest"])

            # Isolate active history, memories, and artifacts strictly for the active contract (preventing cross-topic leakage)
            isolated_bundle, history_messages, context_refs = self._isolate_context_for_contract(
                effective_command,
                contract,
                context_bundle,
                attachments_inherited=attachments_inherited,
                clarification_consumed=clarification_consumed,
            )
            contract.context_references = list(context_refs)
            isolated_snippet = self._render_context_snippet_from_bundle(isolated_bundle)

            att_ctx = str(att_bundle.get("context_text") or "")
            reference_context = self._format_non_authoritative_context(isolated_bundle, att_ctx)
            if clean_extra:
                reference_context = (
                    f"{reference_context}\n\n"
                    f"[USER-SELECTED WORKSPACE / VAULT CONTEXT START]\n"
                    f"{clean_extra[:4500]}\n"
                    f"[USER-SELECTED WORKSPACE / VAULT CONTEXT END]"
                ).strip()
            combined_context = "\n\n".join(p for p in (isolated_snippet, att_ctx, clean_extra[:2000]) if p)
            if isinstance(pending_clarification, dict) and pending_clarification.get("constraints"):
                for ck, cv in (pending_clarification.get("constraints") or {}).items():
                    contract.constraints.setdefault(ck, cv)
            if att_bundle.get("sources"):
                contract.sources = list(att_bundle["sources"]) + [
                    s for s in (contract.sources or [])
                    if s.get("kind") != "attached_file"
                ]
            if (att_bundle.get("manifest") or {}).get("expected_items"):
                contract.coverage = dict(att_bundle["manifest"])
            ctx.contract = contract
            logger.info(f"Contract [{contract.intent}/{contract.route_confidence}] for: {effective_command[:70]}", "ORCHESTRATOR")
            self._write_diagnostic_trace(
                {
                    "task_id": task_id,
                    "conversation_id": conversation_id,
                    "stage": "contract_built",
                    "command": effective_command,
                    "intent": contract.intent,
                    "action_mode": contract.action_mode,
                    "route_confidence": contract.route_confidence,
                    "response_mode": contract.response_mode,
                    "allowed_tools": list(contract.allowed_tools),
                    "resolved_topic": contract.resolved_context_topic,
                    "context_references": list(contract.context_references),
                    "deliverables": [d.type for d in (contract.deliverables or [])],
                    "context_chars": len(combined_context),
                }
            )

            # ── Focused Clarification / Unsupported Gate (never fabricate/explain away missing operational target) ──
            if (
                contract.route_confidence == RouteConfidence.CLARIFICATION_OR_UNSUPPORTED
                or contract.response_mode == ResponseMode.CLARIFICATION
            ):
                missing_items = [str(a).strip() for a in (contract.ambiguities or []) if str(a).strip()]
                clar_q = (
                    "Before I proceed, please clarify the missing details: "
                    + ", ".join(missing_items)
                    + "."
                    if missing_items
                    else (contract.objective or "Please clarify the target or missing parameters so I can proceed safely.")
                )
                emit({"type": "final_answer", "content": clar_q})
                dur = int((time.perf_counter() - t0) * 1000)
                return ExecutionResult(
                    command=effective_command,
                    success=True,
                    summary="Requested focused operational clarification.",
                    final_output=clar_q,
                    needs_clarification=True,
                    pending_clarification={
                        "original_command": effective_command,
                        "choices": [],
                        "missing": missing_items,
                        "attachments": effective_attachments,
                        "formatting": contract.formatting,
                        "constraints": dict(contract.constraints or {}),
                    },
                    total_duration_ms=dur,
                    timings={"total_ms": dur, "inference_calls": 0},
                    contract=contract.to_dict(),
                    response_mode=ResponseMode.CLARIFICATION,
                )

            # ── Fast Deterministic Paths (Zero LLM overhead) ──────────────────
            if contract.fast_path.get("kind") in ("deterministic_time", "deterministic_math"):
                ans = contract.fast_path["answer"]
                dur = int((time.perf_counter() - t0) * 1000)
                emit({"type": "final_answer", "content": ans})
                return ExecutionResult(
                    command=effective_command,
                    success=True,
                    summary=ans,
                    final_output=ans,
                    total_duration_ms=dur,
                    timings={"total_ms": dur, "inference_calls": 0},
                    contract=contract.to_dict(),
                    response_mode=contract.response_mode,
                )

            if contract.fast_path.get("kind") == "deterministic_sysinfo":
                res = self.tools.execute("system_info", {"info_type": contract.fast_path.get("info_type", "all")})
                dur = int((time.perf_counter() - t0) * 1000)
                self._push_activity(ctx, emit, "Checked local system diagnostics", "completed" if res.success else "failed")
                emit({"type": "tool_call", "step": 1, "tool": "system_info", "params": {"info_type": "all"}})
                emit({"type": "tool_result", "step": 1, "tool": "system_info", "success": res.success, "output": res.output, "error": res.error})
                ans = f"### System Diagnostics\n\n```\n{res.output}\n```" if res.success else res.error
                emit({"type": "final_answer", "content": ans})
                return ExecutionResult(
                    command=effective_command,
                    success=res.success,
                    summary="System diagnostics retrieved.",
                    final_output=ans,
                    error=res.error,
                    total_duration_ms=dur,
                    timings={"total_ms": dur, "inference_calls": 0},
                    activity=list(ctx.activity),
                    contract=contract.to_dict(),
                    response_mode=contract.response_mode,
                )

            if contract.fast_path.get("kind") == "deterministic_app":
                app_name = contract.fast_path["app_name"]
                emit({"type": "task_stage", "stage": "opening", "message": f"Opening {app_name}..."})
                self._push_activity(ctx, emit, f"Opening {app_name}", "running")
                actual_tool, res, gate_status, exec_params, dur_step = self._execute_validated_tool(
                    ctx=ctx,
                    step_num=1,
                    tool_name="desktop_automation",
                    raw_args={"action": "open_app", "app_name": app_name},
                    emit=emit,
                    iteration=1,
                    rec_engine=None,
                    check_contract=False,
                    skip_duplicate_check=True,
                )
                if gate_status in ("security_blocked", "permission_denied"):
                    self._push_activity(ctx, emit, f"Blocked launching {app_name}", "failed", res.error)
                    return ExecutionResult(command=effective_command, success=False, error=res.error, final_output=res.error, total_duration_ms=int((time.perf_counter() - t0) * 1000), activity=list(ctx.activity), contract=contract.to_dict())
                self._push_activity(ctx, emit, f"Opened {app_name}" if res.success else f"Could not open {app_name}", "completed" if res.success else "failed")
                step_rec = [{"step_number": 1, "tool_name": actual_tool, "params": exec_params, "success": res.success, "output": res.output, "error": res.error, "duration_ms": dur_step, "data": res.data, "verified": res.verified}]
                vrep = self.verifier.verify_task(effective_command, step_rec, task_id=task_id, conversation_id=conversation_id, contract=contract)
                emit({"type": "verification_result", "verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status, "verified_basis": vrep.verified_basis, "delivery_stage": vrep.delivery_stage})
                ans = res.output if res.success else f"Could not launch {app_name}: {res.error}"
                emit({"type": "final_answer", "content": ans})
                dur = int((time.perf_counter() - t0) * 1000)
                return ExecutionResult(
                    command=effective_command,
                    success=res.success and vrep.verified,
                    steps=step_rec,
                    summary=ans,
                    final_output=ans,
                    error=res.error,
                    verification={"verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status, "verified_basis": vrep.verified_basis, "delivery_stage": vrep.delivery_stage},
                    total_duration_ms=dur,
                    timings={"total_ms": dur, "inference_calls": 0},
                    activity=list(ctx.activity),
                    contract=contract.to_dict(),
                    response_mode=contract.response_mode,
                )

            if contract.fast_path.get("kind") == "deterministic_navigate":
                target_url = str(contract.fast_path.get("url") or "").strip()
                emit({"type": "task_stage", "stage": "executing", "message": f"Navigating to {target_url}..."})
                self._push_activity(ctx, emit, f"Opening {target_url}", "running")
                actual_tool, res, gate_status, exec_params, dur_step = self._execute_validated_tool(
                    ctx=ctx,
                    step_num=1,
                    tool_name="browser_control",
                    raw_args={"action": "navigate", "url": target_url},
                    emit=emit,
                    iteration=1,
                    rec_engine=rec_engine,
                    check_contract=True,
                    skip_duplicate_check=True,
                )
                if gate_status in ("security_blocked", "permission_denied"):
                    self._push_activity(ctx, emit, f"Blocked navigating to {target_url}", "failed", res.error)
                    return ExecutionResult(command=effective_command, success=False, error=res.error, final_output=res.error, total_duration_ms=int((time.perf_counter() - t0) * 1000), activity=list(ctx.activity), contract=contract.to_dict())
                step_rec = [{"step_number": 1, "tool_name": actual_tool, "params": exec_params, "success": res.success, "output": res.output, "error": res.error, "duration_ms": dur_step, "data": res.data or {}, "verified": res.verified}]
                if (res.data or {}).get("auth_required"):
                    ctx.paused_for_auth = True
                    ctx.auth_block_reason = f"Blocked by authentication requirement at {(res.data or {}).get('url') or target_url}."
                    return self._finalize_result(effective_command, ctx, step_rec, ctx.auth_block_reason, emit=emit, timings={"inference_calls": 0})
                self._push_activity(ctx, emit, f"Loaded {target_url}" if res.success else f"Failed loading {target_url}", "completed" if res.success else "failed")
                ans = f"Opened **{target_url}** ({(res.data or {}).get('title') or (res.data or {}).get('url') or target_url})." if res.success else f"Could not load {target_url}: {res.error}"
                return self._finalize_result(effective_command, ctx, step_rec, ans, emit=emit, timings={"inference_calls": 0}, explicit_error="" if res.success else res.error)

            if contract.fast_path.get("kind") == "deterministic_desktop_action":
                fp_d = contract.fast_path
                da_args: dict[str, Any] = {"action": fp_d["action"]}
                if fp_d.get("app_name"):
                    da_args["app_name"] = fp_d["app_name"]
                if fp_d.get("arrangement"):
                    da_args["arrangement"] = fp_d["arrangement"]
                lbl = self._friendly_step_label("desktop_automation", da_args)
                emit({"type": "task_stage", "stage": "executing", "message": lbl})
                self._push_activity(ctx, emit, lbl, "running")
                actual_tool, res, gate_status, exec_params, dur_step = self._execute_validated_tool(
                    ctx=ctx,
                    step_num=1,
                    tool_name="desktop_automation",
                    raw_args=da_args,
                    emit=emit,
                    iteration=1,
                    rec_engine=None,
                    check_contract=True,
                )
                if gate_status in ("security_blocked", "permission_denied"):
                    self._push_activity(ctx, emit, lbl, "failed", res.error)
                    return ExecutionResult(command=effective_command, success=False, error=res.error, final_output=res.error, total_duration_ms=int((time.perf_counter() - t0) * 1000), activity=list(ctx.activity), contract=contract.to_dict())
                step_rec = [{"step_number": 1, "tool_name": actual_tool, "params": exec_params, "success": res.success, "output": res.output, "error": res.error, "duration_ms": dur_step, "data": res.data or {}, "verified": res.verified}]
                self._push_activity(ctx, emit, lbl, "completed" if res.success else "failed", res.error)
                ans = res.output if res.success else f"Desktop action failed: {res.error}"
                return self._finalize_result(effective_command, ctx, step_rec, ans, emit=emit, timings={"inference_calls": 0}, explicit_error="" if res.success else res.error)

            if contract.fast_path.get("kind") == "deterministic_file_action":
                fp_f = contract.fast_path
                fm_args: dict[str, Any] = {"operation": fp_f["operation"]}
                for k in ("directory", "filename", "query"):
                    if fp_f.get(k):
                        fm_args[k] = fp_f[k]
                lbl = self._friendly_step_label("file_manager", fm_args)
                emit({"type": "task_stage", "stage": "executing", "message": lbl})
                self._push_activity(ctx, emit, lbl, "running")
                actual_tool, res, gate_status, exec_params, dur_step = self._execute_validated_tool(
                    ctx=ctx,
                    step_num=1,
                    tool_name="file_manager",
                    raw_args=fm_args,
                    emit=emit,
                    iteration=1,
                    rec_engine=None,
                    check_contract=True,
                )
                if gate_status in ("security_blocked", "permission_denied"):
                    self._push_activity(ctx, emit, lbl, "failed", res.error)
                    return ExecutionResult(command=effective_command, success=False, error=res.error, final_output=res.error, total_duration_ms=int((time.perf_counter() - t0) * 1000), activity=list(ctx.activity), contract=contract.to_dict())
                step_rec = [{"step_number": 1, "tool_name": actual_tool, "params": exec_params, "success": res.success, "output": res.output, "error": res.error, "duration_ms": dur_step, "data": res.data or {}, "verified": res.verified}]
                self._push_activity(ctx, emit, lbl, "completed" if res.success else "failed", res.error)
                ans = res.output if res.success else f"File operation failed: {res.error}"
                return self._finalize_result(effective_command, ctx, step_rec, ans, emit=emit, timings={"inference_calls": 0}, explicit_error="" if res.success else res.error)

            if contract.fast_path.get("kind") == "deterministic_code_run":
                fp_c = contract.fast_path
                cr_args = {"language": str(fp_c.get("language") or "python"), "code": str(fp_c.get("code") or "")}
                lbl = f"Running {cr_args['language'].upper()} snippet in sandbox"
                emit({"type": "task_stage", "stage": "executing", "message": lbl})
                self._push_activity(ctx, emit, lbl, "running")
                actual_tool, res, gate_status, exec_params, dur_step = self._execute_validated_tool(
                    ctx=ctx,
                    step_num=1,
                    tool_name="code_runner",
                    raw_args=cr_args,
                    emit=emit,
                    iteration=1,
                    rec_engine=None,
                    check_contract=True,
                )
                if gate_status in ("security_blocked", "permission_denied"):
                    self._push_activity(ctx, emit, lbl, "failed", res.error)
                    return ExecutionResult(command=effective_command, success=False, error=res.error, final_output=res.error, total_duration_ms=int((time.perf_counter() - t0) * 1000), activity=list(ctx.activity), contract=contract.to_dict())
                step_rec = [{"step_number": 1, "tool_name": actual_tool, "params": exec_params, "success": res.success, "output": res.output, "error": res.error, "duration_ms": dur_step, "data": res.data or {}, "verified": res.verified}]
                self._push_activity(ctx, emit, lbl, "completed" if res.success else "failed", res.error)
                ans = f"### Sandbox Execution Output\n\n```\n{res.output or '(no stdout)'}\n```" if res.success else f"Execution failed: {res.error}"
                return self._finalize_result(effective_command, ctx, step_rec, ans, emit=emit, timings={"inference_calls": 0}, explicit_error="" if res.success else res.error)

            if contract.fast_path.get("kind") == "direct_export_prior":
                return self._execute_direct_export_prior(effective_command, contract, ctx, emit=emit)

            if contract.fast_path.get("kind") == "modify_pptx_slide":
                return self._execute_modify_pptx_slide(effective_command, contract, ctx, emit=emit)

            # ── Direct Objective-Driven Media Playback Pipeline ───────────────
            if contract.fast_path.get("kind") == "direct_media":
                return self._execute_direct_media_pipeline(
                    command=effective_command,
                    contract=contract,
                    ctx=ctx,
                    emit=emit,
                    browser_headless=browser_headless,
                )

            # ── Visual / Interactive ARIA Canvas + Explanation Pipeline ───────
            if contract.fast_path.get("kind") != "direct_document" and contract.intent not in (
                IntentCategory.COMBINED_WORKFLOW,
                IntentCategory.DOCUMENT_CREATION,
                IntentCategory.DOCUMENT_MODIFICATION,
            ) and (
                contract.intent in (IntentCategory.VISUALIZATION, IntentCategory.INTERACTIVE_EXPLANATION)
                or (bool(contract.required_visual_deliverables()) and "visualizer" in (contract.allowed_tools or []))
                or bool(contract.canvas_hint)
            ):
                return self._execute_visual_response_pipeline(
                    command=effective_command,
                    contract=contract,
                    ctx=ctx,
                    combined_context=reference_context,
                    history_messages=history_messages,
                    emit=emit,
                )

            # ── Direct Single-Call Document Creation Pipeline (contract-driven) ─
            doc_spec = (
                contract.fast_path.get("spec")
                if contract.fast_path.get("kind") == "direct_document"
                else None
            )
            if doc_spec is not None and contract.intent != IntentCategory.COMBINED_WORKFLOW:
                is_ambig, resolved_domain, clar_q = detect_domain_ambiguity(effective_command, combined_context)
                if is_ambig:
                    choices = []
                    if "superposition" in effective_command.lower():
                        choices = ["Electrical Circuits (Superposition Theorem)", "Quantum Mechanics", "Waves & Optics", "Signals & Systems"]
                    elif "induction" in effective_command.lower():
                        choices = ["Electromagnetic Induction", "Mathematical Induction"]
                    elif "normalization" in effective_command.lower():
                        choices = ["Database Normalization", "ML Feature Normalization", "Vector Normalization"]
                    emit({"type": "final_answer", "content": clar_q})
                    return ExecutionResult(
                        command=effective_command,
                        success=True,
                        summary="Requested clarification for ambiguous topic.",
                        final_output=clar_q,
                        needs_clarification=True,
                        pending_clarification={
                            "original_command": effective_command,
                            "choices": choices,
                            "attachments": effective_attachments,
                            "formatting": contract.formatting,
                            "constraints": dict(contract.constraints or {}),
                        },
                        total_duration_ms=int((time.perf_counter() - t0) * 1000),
                        timings={"total_ms": int((time.perf_counter() - t0) * 1000), "inference_calls": 0},
                        contract=contract.to_dict(),
                        response_mode=ResponseMode.CLARIFICATION,
                    )
                if resolved_domain and resolved_domain.lower() not in doc_spec.topic.lower():
                    doc_spec.topic = f"{doc_spec.topic} ({resolved_domain})"

                return self._execute_direct_document_pipeline(
                    command=effective_command,
                    spec=doc_spec,
                    ctx=ctx,
                    context_note=combined_context,
                    rec_engine=rec_engine,
                    emit=emit,
                )

            # ── Grounded Attached Document Pipeline (runs BEFORE generic chat) ─
            if (
                effective_attachments
                and contract.fast_path.get("kind") != "direct_document"
                and contract.intent not in (
                    IntentCategory.VISUALIZATION,
                    IntentCategory.INTERACTIVE_EXPLANATION,
                    IntentCategory.DOCUMENT_CREATION,
                    IntentCategory.COMBINED_WORKFLOW,
                )
            ):
                return self._execute_grounded_document_pipeline(
                    command=effective_command,
                    contract=contract,
                    ctx=ctx,
                    att_bundle=att_bundle,
                    reference_context=reference_context,
                    history_messages=history_messages,
                    emit=emit,
                )

            # ── Pure Streaming Chat / Explanation / Code-Gen ──────────────────
            if not contract.allowed_tools and contract.fast_path.get("kind") != "direct_document":
                return self._execute_streaming_chat_or_canvas(
                    command=effective_command,
                    contract=contract,
                    ctx=ctx,
                    combined_context=reference_context,
                    history_messages=history_messages,
                    emit=emit,
                )

            # ── Procedural Routine Replay (Verified SQLite Workflow Before LLM Loop) ─
            routine_match = db.match_routine(effective_command) if hasattr(db, "match_routine") else None
            initial_replay_steps: list[dict[str, Any]] = []
            if routine_match and (routine_match.get("workflow") or {}).get("steps"):
                done_replay, replay_res, initial_replay_steps = self._try_execute_procedural_routine(
                    command=effective_command,
                    match=routine_match,
                    ctx=ctx,
                    contract=contract,
                    rec_engine=rec_engine,
                    emit=emit,
                )
                if done_replay and replay_res is not None:
                    return replay_res

            # ── Autonomous Constrained Tool Loop ──────────────────────────────
            return self._run_autonomous_loop(
                command=effective_command,
                ctx=ctx,
                contract=contract,
                attachments=effective_attachments,
                ctx_snippet=reference_context,
                rec_engine=rec_engine,
                emit=emit,
                history_messages=history_messages,
                initial_step_records=initial_replay_steps,
            )
        finally:
            self._cleanup_temp_screenshots()
            with self._ctx_lock:
                self._contexts.pop(ctx.task_id, None)


    def _execute_validated_tool(
        self,
        *,
        ctx: _ExecutionContext,
        step_num: int,
        tool_name: str,
        raw_args: dict[str, Any],
        emit: Callable[[dict[str, Any]], None],
        iteration: int = 1,
        rec_engine: RecoveryEngine | None = None,
        check_contract: bool = True,
        skip_duplicate_check: bool = False,
    ) -> tuple[str, ToolResult, str, dict[str, Any], int]:
        """
        Single authoritative validation, security/HITL, idempotency, execution, and recovery gateway.
        Returns: (actual_tool, ToolResult, status_code, actual_params, duration_ms)
        """
        contract = ctx.contract
        if check_contract and contract is not None:
            rel_ok, rel_err = self.tools.check_contract_relevance(tool_name, contract)
            if not rel_ok:
                logger.warning(f"Rejected off-contract tool '{tool_name}': {rel_err}", "ORCHESTRATOR")
                return tool_name, ToolResult(success=False, error=f"REJECTED (objective drift): {rel_err}"), "rejected_off_contract", dict(raw_args or {}), 0

        schema_ok, schema_err, validated_args = self.tools.validate_params(tool_name, raw_args, allow_internal_runtime=False)
        if not schema_ok:
            return tool_name, ToolResult(success=False, error=f"SCHEMA ERROR: {schema_err}"), "schema_error", dict(validated_args or {}), 0

        # Contract protected invariant enforcement: exclusions (e.g. do_not_send) override model parameter guesses
        if contract is not None:
            excl = set(contract.exclusions or [])
            if (contract.constraints.get("do_not_send") or "send_message" in excl) and tool_name == "desktop_automation":
                if str(validated_args.get("action") or "").lower() == "whatsapp_message" and bool(validated_args.get("send_now")):
                    err = "BLOCKED by user restriction (do_not_send): preparation-only requested."
                    return tool_name, ToolResult(success=False, error=err), "security_blocked", validated_args, 0

        # Attach live cancel/pause/progress handles safely onto tool instance
        tool_inst = self.tools.get_tool(tool_name)
        if tool_inst is not None:
            if hasattr(tool_inst, "_cancel_event"):
                tool_inst._cancel_event = ctx.cancel_event
            if hasattr(tool_inst, "_pause_event"):
                tool_inst._pause_event = ctx.pause_event
            if hasattr(tool_inst, "_progress_callback"):
                tool_inst._progress_callback = lambda msg, t=tool_name, it=iteration: emit({
                    "type": "step_progress", "tool": t, "message": msg, "iteration": it,
                })

        # Resolve Set-of-Mark target metadata into security context so labeled consequential marks cannot bypass do_not_send/ASK
        sec_ctx = dict(ctx.op_context)
        if tool_inst is not None and str(validated_args.get("action") or "").lower() == "som_click":
            try:
                s_idx = int(validated_args.get("som_index") or 0)
            except Exception:
                s_idx = 0
            s_mark = next((m for m in (getattr(tool_inst, "_last_som_marks", None) or []) if int(m.get("index", 0)) == s_idx), None)
            if isinstance(s_mark, dict):
                if s_mark.get("name"):
                    sec_ctx["target_label"] = str(s_mark["name"])
                elif s_mark.get("role"):
                    sec_ctx["ambiguous_effect"] = True

        # Security / effect-boundary validation before emission of approval or execution
        sec = self.security.validate_tool_call(
            tool_name,
            validated_args,
            context=sec_ctx,
            contract=contract,
            auth_ledger=ctx.auth_ledger,
        )

        # Unified side-effect ledger: never duplicate an already-committed OR uncertainly-committed consequential action
        action_name = str(validated_args.get("action") or validated_args.get("operation") or "").strip().lower()
        target_id = str(
            ctx.op_context.get("recipient")
            or ctx.op_context.get("active_chat_header")
            or validated_args.get("recipient")
            or getattr(sec, "bound_target", "")
            or validated_args.get("element_id")
            or validated_args.get("selector")
            or validated_args.get("control_name")
            or validated_args.get("file_path")
            or validated_args.get("filename")
            or ""
        ).strip().lower()
        payload_txt = str(
            validated_args.get("message")
            or validated_args.get("value")
            or validated_args.get("content")
            or ctx.op_context.get("staged_payload")
            or ""
        ).strip()
        payload_dig = hashlib.sha256(payload_txt.encode("utf-8", errors="ignore")).hexdigest()[:16] if payload_txt else ""
        origin_app = str(ctx.op_context.get("origin") or validated_args.get("app_name") or ctx.op_context.get("app_name") or "").strip().lower()
        effect_cat = str(getattr(sec, "effect_category", "") or classify_action_effect(tool_name, validated_args, context=ctx.op_context))
        is_conseq_effect = effect_cat in SideEffectCategory.CONSEQUENTIAL_LEDGER_EFFECTS
        ledger_key = ""
        if not skip_duplicate_check and is_conseq_effect and not self.tools.is_action_safe_to_retry(tool_name, validated_args):
            if effect_cat == SideEffectCategory.EXTERNAL_TRANSMIT:
                ledger_key = f"{effect_cat}|{origin_app}|{target_id}|{payload_dig}"
            else:
                ledger_key = f"{tool_name}|{effect_cat}|{action_name}|{origin_app}|{target_id}|{payload_dig}"
            prior_entry = ctx.action_ledger.get(ledger_key)
            if prior_entry:
                p_status = str(prior_entry.get("status") or "committed")
                if p_status == "uncertain_committed":
                    obs_note = ""
                    if tool_name == "browser_control":
                        bc_inst = self.tools.get_tool("browser_control")
                        if bc_inst and hasattr(bc_inst, "has_active_page") and bc_inst.has_active_page():
                            t_obs = {"task_id": ctx.task_id, "origin": ctx.op_context.get("origin", ""), "url": ctx.op_context.get("url", "")}
                            obs_res = self.tools.execute("browser_control", {"action": "get_state"}, trusted_meta=t_obs)
                            self._update_op_context(ctx, "browser_control", {"action": "get_state"}, obs_res)
                            obs_note = f"\n{obs_res.output or obs_res.error}"
                    unc_err = f"REOBSERVE_REQUIRED: Prior consequential '{effect_cat}' action may already have committed; blind re-execution blocked.{obs_note}"
                    return tool_name, ToolResult(success=False, error=unc_err, output=unc_err, data={"duplicate_suppressed": True, "uncertain_committed": True, "reobserved": bool(obs_note)}), "reobserve_required", validated_args, 0
                dup_err = "Duplicate non-idempotent consequential action suppressed (already completed for this target & payload in current task)."
                return tool_name, ToolResult(success=False, error=dup_err, data={"duplicate_suppressed": True}), "duplicate_blocked", validated_args, 0

        safe_emit_params = redact_structured({k: v for k, v in validated_args.items() if k != "content" or len(str(v)) <= 300})
        emit({"type": "tool_started", "step": step_num, "tool": tool_name, "params": safe_emit_params, "iteration": iteration})
        emit({"type": "tool_call", "step": step_num, "tool": tool_name, "params": safe_emit_params, "iteration": iteration})

        if not sec.allowed:
            db.log_audit("SECURITY", tool_name, sec.risk_level, "BLOCKED", sec.reason)
            err_msg = f"BLOCKED by security policy: {sec.reason}"
            emit({"type": "tool_result", "step": step_num, "tool": tool_name, "success": False, "error": err_msg})
            return tool_name, ToolResult(success=False, error=err_msg), "security_blocked", validated_args, 0

        if sec.permission == PermissionLevel.ASK:
            emit({"type": "task_stage", "stage": "awaiting_approval", "message": sec.reason})
            approved = False
            if self._ask_permission_cb:
                approved = self._ask_permission_cb(
                    f"Approve {tool_name}",
                    f"{sec.reason}\n\nParameters: {json.dumps(validated_args, default=str)[:400]}",
                    sec.risk_level,
                )
            db.log_audit("HITL", tool_name, sec.risk_level, "APPROVED" if approved else "DENIED", sec.reason)
            if not approved:
                emit({"type": "tool_result", "step": step_num, "tool": tool_name, "success": False, "error": "Denied by user"})
                return tool_name, ToolResult(success=False, error="Denied by user"), "permission_denied", validated_args, 0
            if getattr(sec, "effect_fingerprint", ""):
                ctx.auth_ledger.record_grant(
                    sec.effect_fingerprint,
                    origin_or_app=origin_app,
                    target_identity=getattr(sec, "bound_target", "") or target_id,
                    effect_type=getattr(sec, "effect_type", ""),
                    reason=sec.reason,
                )

        if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
            return tool_name, ToolResult(success=False, error="Cancelled"), "cancelled", validated_args, 0

        # Build trusted runtime metadata ONLY from orchestrator/context (never model params)
        default_hl: Optional[bool] = ctx.browser_headless
        if default_hl is None and contract is not None:
            if contract.intent in (
                IntentCategory.COMMUNICATION,
                IntentCategory.BROWSER_OPERATION,
                IntentCategory.MEDIA_PLAYBACK,
                IntentCategory.COMBINED_WORKFLOW,
            ):
                default_hl = False
        trusted_meta = {
            "task_id": ctx.task_id,
            "origin": ctx.op_context.get("origin", ""),
            "url": ctx.op_context.get("url", ""),
            "default_headless": default_hl,
        }

        st = time.perf_counter()
        t_res = self.tools.execute(tool_name, validated_args, trusted_meta=trusted_meta)
        dur_ms = int((time.perf_counter() - st) * 1000)

        if tool_name == "content_generator":
            cg_t = (t_res.data or {}).get("timings") or {}
            ctx.inference_calls += int(cg_t.get("inference_calls", 0))
            ctx.total_tokens += int((t_res.data or {}).get("tokens_used", 0) or 0)

        self._update_op_context(ctx, tool_name, validated_args, t_res)

        if t_res.success:
            if ledger_key:
                ev_lvl = str((t_res.data or {}).get("evidence_level") or "")
                if effect_cat == SideEffectCategory.EXTERNAL_TRANSMIT and ev_lvl == "input_issued":
                    ctx.action_ledger[ledger_key] = {"status": "uncertain_committed", "step": step_num, "tool": tool_name, "effect_category": effect_cat, "time": time.time()}
                elif ev_lvl == "consequential_completed" or t_res.verified or is_conseq_effect:
                    ctx.action_ledger[ledger_key] = {"status": "committed", "step": step_num, "tool": tool_name, "effect_category": effect_cat, "time": time.time()}
            return tool_name, t_res, "ok", validated_args, dur_ms

        # Failure handling + validated recovery path (never bypasses schema/security/contract!)
        aspec = self.tools.get_action_spec(tool_name, validated_args)
        if ledger_key and RecoveryEngine._is_potentially_committed_non_idempotent(
            tool_name, validated_args, t_res.error, action_spec=aspec, context=ctx.op_context
        ):
            ctx.action_ledger[ledger_key] = {
                "status": "uncertain_committed",
                "step": step_num,
                "tool": tool_name,
                "effect_category": effect_cat,
                "error": t_res.error,
                "time": time.time(),
            }

        if rec_engine is not None and not ctx.cancel_event.is_set():
            should_retry, alt_tool, new_params, note = rec_engine.attempt_recovery(
                tool_name,
                tool_name,
                validated_args,
                t_res.error,
                action_spec=aspec,
                contract=contract,
            )
            if isinstance(note, str) and note.startswith("REOBSERVE_REQUIRED:"):
                # Safe read-only re-observation before risking duplicate side effects
                if tool_name == "browser_control":
                    bc_inst = self.tools.get_tool("browser_control")
                    if bc_inst and hasattr(bc_inst, "has_active_page") and bc_inst.has_active_page():
                        obs_res = self.tools.execute("browser_control", {"action": "get_state"}, trusted_meta=trusted_meta)
                        self._update_op_context(ctx, "browser_control", {"action": "get_state"}, obs_res)
                        combined_msg = f"Action failed ({t_res.error}); live state re-observed:\n{obs_res.output or obs_res.error}"
                        return tool_name, ToolResult(success=False, error=t_res.error, output=combined_msg, data={**(obs_res.data or {}), "reobserved": True, "original_error": t_res.error}), "reobserve_required", validated_args, dur_ms
                elif tool_name == "desktop_automation" and validated_args.get("app_name"):
                    obs_res = self.tools.execute("desktop_automation", {"action": "inspect_controls", "app_name": validated_args["app_name"]}, trusted_meta=trusted_meta)
                    self._update_op_context(ctx, "desktop_automation", {"action": "inspect_controls", "app_name": validated_args["app_name"]}, obs_res)
                    combined_msg = f"Action failed ({t_res.error}); desktop controls re-observed:\n{obs_res.output or obs_res.error}"
                    return tool_name, ToolResult(success=False, error=t_res.error, output=combined_msg, data={**(obs_res.data or {}), "reobserved": True, "original_error": t_res.error}), "reobserve_required", validated_args, dur_ms

            if should_retry and alt_tool:
                # Re-validate recovered tool/params through exact same contract + schema + security gate
                if check_contract and contract is not None:
                    r_ok, r_err = self.tools.check_contract_relevance(alt_tool, contract)
                    if not r_ok:
                        return tool_name, ToolResult(success=False, error=f"{t_res.error} | Recovery blocked: {r_err}"), "failed", validated_args, dur_ms
                s_ok, s_err, alt_clean = self.tools.validate_params(alt_tool, new_params, allow_internal_runtime=False)
                if not s_ok:
                    return tool_name, ToolResult(success=False, error=f"{t_res.error} | Recovery schema error: {s_err}"), "failed", validated_args, dur_ms
                sec2 = self.security.validate_tool_call(
                    alt_tool,
                    alt_clean,
                    context=ctx.op_context,
                    contract=contract,
                    auth_ledger=ctx.auth_ledger,
                )
                if not sec2.allowed:
                    db.log_audit("SECURITY", alt_tool, sec2.risk_level, "BLOCKED", sec2.reason)
                    return tool_name, ToolResult(success=False, error=f"{t_res.error} | Recovery blocked: {sec2.reason}"), "failed", validated_args, dur_ms
                if sec2.permission == PermissionLevel.ASK:
                    emit({"type": "task_stage", "stage": "awaiting_approval", "message": sec2.reason})
                    approved2 = bool(
                        self._ask_permission_cb
                        and self._ask_permission_cb(
                            f"Approve recovery {alt_tool}",
                            f"{sec2.reason}\n\nParameters: {json.dumps(alt_clean, default=str)[:400]}",
                            sec2.risk_level,
                        )
                    )
                    db.log_audit("HITL", alt_tool, sec2.risk_level, "APPROVED" if approved2 else "DENIED", sec2.reason)
                    if not approved2:
                        return tool_name, ToolResult(success=False, error="Denied by user"), "permission_denied", alt_clean, dur_ms
                    if getattr(sec2, "effect_fingerprint", ""):
                        ctx.auth_ledger.record_grant(
                            sec2.effect_fingerprint,
                            origin_or_app=origin_app,
                            target_identity=getattr(sec2, "bound_target", "") or target_id,
                            effect_type=getattr(sec2, "effect_type", ""),
                            reason=sec2.reason,
                        )

                emit({"type": "recovery_attempt", "step": step_num, "tool": alt_tool, "note": note})
                rec_res = self.tools.execute(alt_tool, alt_clean, trusted_meta=trusted_meta)
                dur_ms = int((time.perf_counter() - st) * 1000)
                self._update_op_context(ctx, alt_tool, alt_clean, rec_res)
                if rec_res.success and ledger_key:
                    ctx.action_ledger[ledger_key] = {"step": step_num, "tool": alt_tool, "time": time.time()}
                return alt_tool, rec_res, "ok" if rec_res.success else "failed", alt_clean, dur_ms

        return tool_name, t_res, "failed", validated_args, dur_ms


    def _run_autonomous_loop(
        self,
        command: str,
        ctx: _ExecutionContext,
        attachments: list[dict[str, Any]],
        ctx_snippet: str,
        rec_engine: RecoveryEngine,
        emit: Callable[[dict[str, Any]], None],
        contract: TaskContract | None = None,
        history_messages: list[dict[str, str]] | None = None,
        initial_step_records: list[dict[str, Any]] | None = None,
    ) -> ExecutionResult:
        t0 = ctx.started_at
        if ctx.contract is None and contract is not None:
            ctx.contract = contract
        attach_note = ""
        if attachments:
            attach_note = "\nATTACHED FILES:\n" + "\n".join(f"- {a.get('name', 'file')}: {a.get('path', '')}" for a in attachments)

        contract_block = f"{contract.summary_prompt_block()}\n\n" if contract else ""
        ctx_prefix = f"{ctx_snippet}\n\n" if ctx_snippet else ""
        user_prompt = f"{ctx_prefix}{contract_block}CURRENT OBJECTIVE:\n{command}{attach_note}"
        # Keep system message 100% static and byte-identical across turns for Ollama KV-cache prefix reuse
        sys_prompt = ORCHESTRATOR_SYSTEM_PROMPT

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": sys_prompt},
            *[
                {"role": m["role"], "content": m["content"], "_truncatable": True}
                for m in (history_messages or [])
                if m.get("role") in ("user", "assistant") and m.get("content")
            ],
            {"role": "user", "content": user_prompt, "_protected": True},
        ]
        scoped_names = (
            None
            if (contract is None or getattr(contract, "allow_unscoped_tools", False))
            else list(contract.allowed_tools)
        )
        tool_schemas = self.tools.get_ollama_tools(scoped_names, contract=contract)

        is_complex = len(command.split()) > 12 or any(k in command.lower() for k in ("and ", "then ", "compile", "research", "organize", "powerpoint", "spreadsheet", "word"))
        planned_steps = [p.to_dict() for p in contract.plan_steps] if (contract and contract.plan_steps) else (
            self._build_deterministic_outline(command) if is_complex else []
        )
        if planned_steps:
            emit({"type": "plan_ready", "steps": planned_steps})

        step_records: list[dict[str, Any]] = list(initial_step_records or [])
        last_generated_content = ""
        consecutive_errors = 0
        missing_tool_recoveries = 0
        user_denied_action = False
        final_answer = ""
        last_call_sig = ""
        repeat_count = 0
        tool_fail_counts: dict[str, int] = {}
        tool_last_error_class: dict[str, str] = {}
        blocked_tools: set[str] = set()
        som_attempted = False

        def _has_unsatisfied_consequential_outcome() -> bool:
            if not contract:
                return False
            conseq_keys = {"message_sent", "message_prepared", "file_verified", "code_ran", "form_submitted", "browser_action_verified", "desktop_action_verified", "operation_verified", "file_op"}
            req_keys = {o.key for o in (contract.required_outcomes or []) if o.required and o.key in conseq_keys}
            if not req_keys:
                return False
            ok_steps = [s for s in step_records if s.get("success")]
            if not ok_steps:
                return True
            if "message_sent" in req_keys:
                if not any(
                    ((s.get("data") or {}).get("evidence_level") == "consequential_completed" or (s.get("data") or {}).get("outgoing_observed") or (s.get("data") or {}).get("new_outgoing_messages"))
                    for s in ok_steps
                ):
                    return True
            if "file_verified" in req_keys:
                if not any(s.get("tool_name") in ("office_suite", "file_manager") for s in ok_steps):
                    return True
            if "code_ran" in req_keys:
                if not any(s.get("tool_name") == "code_runner" for s in ok_steps):
                    return True
            return False

        for iteration in range(1, REACT_MAX_ITERATIONS + 1):
            elapsed = time.perf_counter() - t0
            idle_since_progress = time.perf_counter() - ctx.last_progress_at
            if elapsed > ctx.max_wall_seconds or idle_since_progress > 120.0:
                msg = _friendly_error_summary("Task exceeded execution time budget.")
                return self._finalize_result(command, ctx, step_records, msg, emit=emit, explicit_error="Execution time budget exceeded")

            if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
                return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)

            if ctx.resumed_from_pause:
                ctx.resumed_from_pause = False
                live_obs = self._reobserve_after_takeover(ctx, contract, emit)
                if live_obs:
                    messages.append({
                        "role": "user",
                        "content": (
                            "LIVE STATE AFTER USER PAUSE/TAKEOVER (inspect changes carefully and continue toward the original objective):\n"
                            + live_obs[:3200]
                        ),
                    })

            emit({"type": "task_stage", "stage": "executing", "message": f"Planning next action (step {iteration})..." if iteration > 1 else "Analyzing task and selecting tools..."})
            _loop_cfg = self._inference_profile_dict()
            _loop_budget = max(1024, int(_loop_cfg.get("num_ctx") or 4096) - min(2048, int(_loop_cfg.get("num_predict") or _loop_cfg.get("max_tokens") or 1200)) - 250)
            est_toks = sum(max(8, (len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or "")) + 3) // 4) for m in messages)
            if est_toks <= _loop_budget:
                if iteration > 1:
                    ctx.prefix_reused_turns += 1
                # Preserve exact append-only message prefix so Ollama KV cache stays hot across turns
                trimmed_messages = [
                    {k: v for k, v in m.items() if k not in ("_protected", "_truncatable")}
                    for m in messages
                ]
            else:
                compacted_msgs = self._compact_tool_history(messages, keep_last=2)
                trimmed_messages = self._trim_messages(compacted_msgs, token_budget=_loop_budget)

            ctx.inference_calls += 1
            resp = self.inference.chat_with_tools(
                messages=trimmed_messages,
                tools=tool_schemas,
                complex_reasoning=False,
                cancel_event=ctx.cancel_event,
            )
            ctx.total_tokens += int(getattr(resp, "tokens_used", 0) or 0)
            ctx.prompt_tokens += int(getattr(resp, "prompt_tokens", 0) or 0)
            ctx.completion_tokens += int(getattr(resp, "completion_tokens", 0) or 0)
            ctx.prompt_eval_ms += int(getattr(resp, "prompt_eval_ms", 0) or 0)
            if getattr(resp, "tokens_per_sec", 0):
                ctx.last_tps = float(resp.tokens_per_sec)

            if resp.user_cancelled or ctx.cancel_event.is_set():
                return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)

            if not resp.success:
                consecutive_errors += 1
                emit({"type": "error", "content": resp.error or "Model error", "iteration": iteration})
                if consecutive_errors >= REACT_MAX_CONSECUTIVE_ERRORS or classify_failure(resp.error or "") == "service_offline":
                    final_answer = _friendly_error_summary(resp.error or "Model error")
                    break
                continue

            consecutive_errors = 0
            tool_calls = resp.tool_calls or []

            if not tool_calls and resp.text.strip().startswith("{"):
                parsed = self._try_parse_json_tool(resp.text)
                if parsed:
                    tool_calls = [{"function": {"name": parsed["tool_name"], "arguments": parsed["tool_params"]}}]

            if not tool_calls:
                cand_txt = resp.text.strip()
                is_op_contract = bool(
                    contract is not None
                    and scoped_names
                    and getattr(contract, "action_mode", "executable") in ("executable", "preparation")
                )
                premature_refusal = bool(
                    cand_txt
                    and re.search(
                        r"\b(?:cannot\s+(?:access|open|browse|send|control|perform|interact|create|save|make|generate|write|execute)|"
                        r"don'?t\s+have\s+(?:the\s+)?(?:access|ability|permission)|"
                        r"unable\s+to\s+(?:access|browse|send|open|create|save|make|generate)|"
                        r"as\s+an\s+(?:ai|language\s+model)|text[\-\s]?based\s+(?:ai|model)|language\s+model|"
                        r"you\s+can\s+manually|here(?:'s|\s+is)\s+how\s+to)\b",
                        cand_txt,
                        re.IGNORECASE,
                    )
                )
                needs_tool_steer = bool(
                    is_op_contract
                    and not user_denied_action
                    and not ctx.paused_for_auth
                    and not ctx.paused_for_disambiguation
                    and not blocked_tools
                    and missing_tool_recoveries < 2
                    and (not any(s.get("success") for s in step_records) or premature_refusal or _has_unsatisfied_consequential_outcome())
                )
                if needs_tool_steer:
                    missing_tool_recoveries += 1
                    if cand_txt:
                        messages.append({"role": "assistant", "content": cand_txt})
                    avail_str = ", ".join(scoped_names or [])
                    excl_note = f" Honor exclusions: {contract.exclusions}." if contract and contract.exclusions else ""
                    pay_note = f" Preserve literal payloads: {contract.literal_payloads}." if contract and getattr(contract, "literal_payloads", None) else ""
                    messages.append({
                        "role": "user",
                        "content": (
                            f"SYSTEM REMINDER: Do NOT refuse or give hypothetical instructions. "
                            f"You have authorized local tools ({avail_str}) to execute: {contract.objective}.{pay_note}{excl_note} "
                            f"Call the appropriate tool now."
                        ),
                    })
                    continue
                final_answer = cand_txt
                if final_answer:
                    messages.append({"role": "assistant", "content": final_answer})
                break

            messages.append({"role": "assistant", "content": resp.text or "", "tool_calls": tool_calls})

            halted_by_circuit_breaker = False
            halt_loop_now = False
            for tc in tool_calls:
                if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
                    return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)

                fn = tc.get("function") or {}
                tool_name = str(fn.get("name") or "").strip()
                raw_args = fn.get("arguments") or {}
                if isinstance(raw_args, str):
                    try:
                        raw_args = json.loads(raw_args)
                    except Exception:
                        raw_args = {}
                if not isinstance(raw_args, dict):
                    raw_args = {}

                if tool_name in blocked_tools:
                    err_msg = f"Tool '{tool_name}' stopped after repeated deterministic failures. Conclude or explain the failure."
                    messages.append({"role": "tool", "content": err_msg})
                    halted_by_circuit_breaker = True
                    continue

                sig = f"{tool_name}:{json.dumps(raw_args, sort_keys=True, default=str)}"
                if sig == last_call_sig:
                    repeat_count += 1
                    if repeat_count >= 2:
                        messages.append({"role": "tool", "content": "STOP REPEATING identical tool call. Choose a different tool/parameters or conclude."})
                        continue
                else:
                    last_call_sig = sig
                    repeat_count = 0

                # Auto-inject full content, requested save directory, and visual enrichment on office_suite calls
                if tool_name == "office_suite":
                    if last_generated_content:
                        cand = str(raw_args.get("content") or "")
                        is_ph, _ = ContentValidator.is_placeholder(cand)
                        gen_wc = len(last_generated_content.split())
                        cand_wc = len(cand.split())
                        if (not cand or is_ph or (gen_wc >= 80 and cand_wc < 40)) and not raw_args.get("rows") and not raw_args.get("slides"):
                            raw_args["content"] = last_generated_content
                    save_dir = str((contract.constraints or {}).get("save_directory") or "") if contract else ""
                    raw_fn = str(raw_args.get("filename") or "").strip()
                    if save_dir and raw_fn and not any(sep in raw_fn for sep in ("/", "\\", ":")):
                        raw_args["filename"] = f"{save_dir}/{raw_fn}"
                    if str(raw_args.get("doc_type") or "").lower() == "pptx" and not raw_args.get("image_queries") and not raw_args.get("images"):
                        subj_q = str(raw_args.get("title") or (contract.subject if contract else "") or "").strip()
                        if subj_q:
                            raw_args["image_queries"] = [subj_q[:80]]

                step_num = len(step_records) + 1
                lbl_friendly = self._friendly_step_label(tool_name, raw_args)
                self._push_activity(ctx, emit, lbl_friendly, "running")
                emit({"type": "task_stage", "stage": "tool", "message": lbl_friendly})

                actual_tool, t_res, status_code, exec_params, dur_ms = self._execute_validated_tool(
                    ctx=ctx,
                    step_num=step_num,
                    tool_name=tool_name,
                    raw_args=raw_args,
                    emit=emit,
                    iteration=iteration,
                    rec_engine=rec_engine,
                    check_contract=True,
                )

                if status_code == "cancelled":
                    return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)

                if status_code in ("rejected_off_contract", "schema_error", "duplicate_blocked"):
                    self._push_activity(ctx, emit, lbl_friendly, "failed", t_res.error)
                    messages.append({"role": "tool", "content": t_res.error})
                    continue

                if status_code == "security_blocked":
                    self._push_activity(ctx, emit, lbl_friendly, "failed", t_res.error)
                    messages.append({"role": "tool", "content": t_res.error})
                    step_records.append({"step_number": step_num, "tool_name": actual_tool, "params": exec_params, "success": False, "output": "", "error": t_res.error, "data": t_res.data or {}, "verified": False})
                    continue

                if status_code == "permission_denied":
                    user_denied_action = True
                    self._push_activity(ctx, emit, lbl_friendly, "failed", "Denied by user")
                    denial = f"USER DENIED PERMISSION for {actual_tool}: {t_res.error}. Do not retry without consent; report cleanly what is prepared or stopped."
                    messages.append({"role": "tool", "content": denial})
                    step_records.append({"step_number": step_num, "tool_name": actual_tool, "params": exec_params, "success": False, "output": "", "error": "Denied by user", "skipped": True, "data": {}})
                    continue

                if status_code == "reobserve_required":
                    self._push_activity(ctx, emit, f"Re-observed live state after {actual_tool} failure", "completed")
                    obs_txt = t_res.output or t_res.error
                    emit({"type": "tool_result", "step": step_num, "tool": actual_tool, "success": False, "output": obs_txt[:600], "error": t_res.error or "", "duration_ms": dur_ms, "verified": False})
                    step_records.append({"step_number": step_num, "tool_name": actual_tool, "params": exec_params, "success": False, "output": obs_txt, "error": t_res.error or "", "duration_ms": dur_ms, "data": t_res.data or {}, "verified": False})
                    messages.append({"role": "tool", "content": obs_txt[:5000]})
                    continue

                if actual_tool == "content_generator" and t_res.success and t_res.output:
                    last_generated_content = t_res.output
                elif actual_tool == "visualizer" and t_res.success:
                    comps = (t_res.data or {}).get("components") or ([t_res.data["component"]] if (t_res.data or {}).get("component") else [])
                    for comp in comps:
                        self._attach_and_emit_component(ctx, comp, f"msg-{ctx.task_id}", emit)

                if not t_res.success:
                    fclass = classify_failure(t_res.error)
                    tool_fail_counts[actual_tool] = tool_fail_counts.get(actual_tool, 0) + 1
                    same_class_repeat = (tool_last_error_class.get(actual_tool) == fclass and fclass in ("validation_failure", "schema_error", "unsupported", "service_offline"))
                    tool_last_error_class[actual_tool] = fclass
                    if same_class_repeat or tool_fail_counts[actual_tool] >= 3:
                        blocked_tools.add(actual_tool)
                        halted_by_circuit_breaker = True
                        final_answer = _friendly_error_summary(t_res.error)

                rec = {
                    "step_number": step_num,
                    "tool_name": actual_tool,
                    "params": exec_params,
                    "success": t_res.success,
                    "output": t_res.output or "",
                    "error": t_res.error or "",
                    "duration_ms": dur_ms,
                    "data": t_res.data or {},
                    "verified": t_res.verified,
                }
                step_records.append(rec)
                if ctx.task_id:
                    db.save_task_step(
                        task_id=ctx.task_id,
                        step_num=step_num,
                        tool_name=actual_tool,
                        params=exec_params,
                        success=t_res.success,
                        output=t_res.output or "",
                        error=t_res.error or "",
                        duration_ms=dur_ms,
                        verification={"verified": t_res.verified, "summary": t_res.verification_summary},
                    )

                self._push_activity(
                    ctx, emit, lbl_friendly, "completed" if t_res.success else "failed", t_res.error
                )
                emit({"type": "tool_completed" if t_res.success else "tool_failed", "step": step_num, "tool": actual_tool, "success": t_res.success, "output": (t_res.output or "")[:600], "error": t_res.error or "", "duration_ms": dur_ms})
                emit({
                    "type": "tool_result",
                    "step": step_num,
                    "tool": actual_tool,
                    "success": t_res.success,
                    "output": (t_res.output or "")[:600],
                    "error": t_res.error or "",
                    "duration_ms": dur_ms,
                    "verified": t_res.verified,
                })

                t_data = t_res.data if isinstance(t_res.data, dict) else {}
                # Ambiguous multiple targets -> stop immediately and request focused disambiguation
                if t_data.get("disambiguation_required"):
                    cands = list(t_data.get("candidates") or [])
                    choices = [str(c.get("text") or c.get("name") or c.get("selector") or "").strip() for c in cands if isinstance(c, dict)]
                    choices = [c for c in choices if c][:8]
                    ctx.paused_for_disambiguation = True
                    ctx.disambiguation_data = {
                        "original_command": command,
                        "choices": choices,
                        "candidates": cands[:8],
                        "attachments": attachments,
                    }
                    cand_lines = "\n".join(f"{idx}. {ch}" for idx, ch in enumerate(choices, 1))
                    final_answer = (
                        f"Multiple matching targets were found ({t_res.error or 'ambiguous match'}). "
                        f"Please clarify which one you want:\n\n{cand_lines}"
                        if cand_lines
                        else (t_res.error or "Multiple matching targets found; please clarify which one to select.")
                    )
                    halt_loop_now = True
                    break

                # Login / 2FA / CAPTCHA gate -> pause/stop cleanly without bypassing or guessing credentials
                auth_st = t_data.get("auth_state") if isinstance(t_data.get("auth_state"), dict) else {}
                has_gate = bool(t_data.get("auth_required")) or any(
                    bool(auth_st.get(k)) for k in ("has_login_form", "has_2fa", "has_captcha", "session_expired")
                )
                if has_gate:
                    reasons = []
                    if auth_st.get("has_captcha"):
                        reasons.append("CAPTCHA / bot verification challenge")
                    if auth_st.get("has_2fa"):
                        reasons.append("two-factor authentication (2FA)")
                    if auth_st.get("has_login_form") or auth_st.get("session_expired"):
                        reasons.append("account login / session sign-in")
                    gate_desc = ", ".join(reasons) or "authentication requirement"
                    cur_u = t_data.get("url") or ctx.op_context.get("url") or (contract.target_resource if contract else "") or "target site"
                    emit({"type": "task_stage", "stage": "awaiting_auth", "message": f"Blocked on {gate_desc} at {cur_u}", "auth_state": auth_st})
                    ctx.paused_for_auth = True
                    ctx.auth_block_reason = (
                        f"Blocked by {gate_desc} at {cur_u}. ARIA does not bypass logins, 2FA, or CAPTCHAs; "
                        f"please complete authentication directly in the browser and retry."
                    )
                    final_answer = ctx.auth_block_reason
                    halt_loop_now = True
                    break

                obs = redact_secrets(t_res.output if t_res.success else f"ERROR: {t_res.error}")
                obs_cap = 4200 if actual_tool == "file_manager" else 2600
                if actual_tool == "content_generator" and len(obs) > 700:
                    obs = obs[:700] + f"\n[Full {len(t_res.output)} chars cached for office_suite auto-injection.]"
                elif len(obs) > obs_cap:
                    obs = obs[:obs_cap] + "\n[... truncated ...]"

                # Stall detection & loop-break strategy shift after 2 consecutive zero-diff interactive steps
                act_lower = str(exec_params.get("action") or exec_params.get("operation") or "").lower()
                is_interactive_step = actual_tool in ("browser_control", "desktop_automation") and act_lower not in (
                    "get_state", "inspect_controls", "list_windows", "som_inspect", "screenshot", "capture_and_read"
                )
                if is_interactive_step:
                    if t_res.success and t_data.get("state_changed") is True:
                        ctx.zero_diff_streak = 0
                    elif t_data.get("state_changed") is False or not t_res.success:
                        ctx.zero_diff_streak += 1
                    else:
                        ctx.zero_diff_streak = 0
                elif t_res.success and actual_tool not in ("browser_control", "desktop_automation"):
                    ctx.zero_diff_streak = 0

                if ctx.zero_diff_streak >= 2:
                    stall_hint = ""
                    if not som_attempted and actual_tool in ("browser_control", "desktop_automation"):
                        som_attempted = True
                        aspec_som = self.tools.get_action_spec(actual_tool, {"action": "som_inspect"})
                        if aspec_som:
                            som_res = self.tools.execute(actual_tool, {"action": "som_inspect", "objective": command[:160]}, trusted_meta={"task_id": ctx.task_id})
                            if som_res.success and som_res.output:
                                stall_hint = f"\nON-DEMAND SET-OF-MARK VISUAL GROUNDING:\n{som_res.output[:1200]}"
                    obs += (
                        "\n\nSTALL DETECTED (2+ consecutive zero-diff actions): Do NOT repeat the same target/action. "
                        "Shift strategy immediately: try an exact keyboard shortcut, refresh element/control refs, use Set-of-Mark index targets, or escalate cleanly to the user."
                        + stall_hint
                    )

                messages.append({"role": "tool", "content": obs})

            if halt_loop_now:
                break
            if halted_by_circuit_breaker and all(not s.get("success") for s in step_records[-2:]):
                break

        timings = {
            "total_ms": int((time.perf_counter() - t0) * 1000),
            "inference_calls": ctx.inference_calls,
            "tokens_used": ctx.total_tokens,
            "prompt_tokens": ctx.prompt_tokens,
            "completion_tokens": ctx.completion_tokens,
            "prompt_eval_ms": ctx.prompt_eval_ms,
            "tokens_per_sec": ctx.last_tps,
            "prefix_reused_turns": ctx.prefix_reused_turns,
        }
        return self._finalize_result(command, ctx, step_records, final_answer, emit=emit, timings=timings)


    def _finalize_result(
        self,
        command: str,
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        final_answer: str,
        emit: Callable[[dict[str, Any]], None],
        cancelled: bool = False,
        timings: dict[str, Any] | None = None,
        explicit_error: str = "",
    ) -> ExecutionResult:
        total_ms = int((time.perf_counter() - ctx.started_at) * 1000)
        final_timings = dict(timings or {})
        final_timings.setdefault("total_ms", total_ms)
        final_timings.setdefault("inference_calls", ctx.inference_calls)
        final_timings.setdefault("tokens_used", ctx.total_tokens)

        if cancelled:
            msg = "Task stopped by user. No further operations will execute."
            emit({"type": "task_cancelled", "cancelled": True, "message": msg, "duration_ms": total_ms})
            return ExecutionResult(
                command=command,
                success=False,
                steps=step_records,
                summary=msg,
                final_output=msg,
                error="Cancelled",
                cancelled=True,
                total_duration_ms=total_ms,
                timings=final_timings,
                activity=list(ctx.activity),
                components=list(ctx.components),
                contract=ctx.contract.to_dict() if ctx.contract else {},
                response_mode=ctx.contract.response_mode if ctx.contract else "",
            )

        if ctx.paused_for_disambiguation:
            out_d = sanitize_model_output(final_answer or "Multiple matching targets found; please choose one to continue.")
            emit({"type": "final_answer", "content": out_d, "verified": False, "activity": list(ctx.activity)})
            return ExecutionResult(
                command=command,
                success=True,
                steps=step_records,
                summary="Waiting for user disambiguation.",
                final_output=out_d,
                needs_clarification=True,
                pending_clarification=dict(ctx.disambiguation_data or {}),
                verification={"verified": False, "overall_status": "awaiting_clarification", "verified_basis": "disambiguation_required"},
                total_duration_ms=total_ms,
                timings=final_timings,
                activity=list(ctx.activity),
                components=list(ctx.components),
                contract=ctx.contract.to_dict() if ctx.contract else {},
                response_mode=ResponseMode.CLARIFICATION,
            )

        if ctx.paused_for_auth and not explicit_error:
            explicit_error = ctx.auth_block_reason or "Authentication or CAPTCHA gate encountered."

        out_text_clean = sanitize_model_output(final_answer or "")
        emit({"type": "task_stage", "stage": "verifying", "message": "Checking generated results..."})
        vrep: VerificationReport = self.verifier.verify_task(
            command,
            step_records,
            task_id=ctx.task_id,
            conversation_id=ctx.conversation_id,
            contract=ctx.contract,
            components=list(ctx.components),
            final_output=out_text_clean,
        )
        emit({"type": "verification_result", "verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status, "verified_basis": vrep.verified_basis, "delivery_stage": vrep.delivery_stage})
        for art in vrep.artifacts:
            emit({"type": "artifact_created", "artifact": art})

        any_step_ok = any(s.get("success") for s in step_records)
        all_steps_ok = bool(step_records) and all(s.get("success") for s in step_records)
        partial_success = False

        if ctx.paused_for_auth:
            overall_ok = False
            partial_success = any_step_ok
            out_text = final_answer or ctx.auth_block_reason
        elif explicit_error and not any_step_ok:
            overall_ok = False
            out_text = final_answer or _friendly_error_summary(explicit_error)
        elif not step_records and not final_answer:
            overall_ok = False
            out_text = "Task could not be completed (no actions or response generated)."
        elif not vrep.verified:
            overall_ok = False
            partial_success = any_step_ok or bool(vrep.artifacts)
            if final_answer and ("couldn't finish" in final_answer.lower() or "could not" in final_answer.lower() or "blocked" in final_answer.lower()):
                out_text = final_answer
            else:
                out_text = (
                    "I couldn't complete the full request because verification flagged missing or incomplete results:\n\n"
                    + "\n".join(f"- {f}" for f in vrep.failures)
                    + ("\n\nYou can retry or inspect details in the Execution Inspector." if not final_answer else f"\n\n{final_answer}")
                )
        elif not step_records and final_answer:
            overall_ok = True
            out_text = final_answer
        else:
            overall_ok = all_steps_ok or (any_step_ok and vrep.verified)
            partial_success = any_step_ok and not all_steps_ok
            if not final_answer:
                last_ok = next((s for s in reversed(step_records) if s.get("success")), None)
                out_text = last_ok["output"] if last_ok else "Task completed."
            else:
                out_text = final_answer

        out_text = sanitize_model_output(out_text)
        final_timings.setdefault("prompt_tokens", ctx.prompt_tokens)
        final_timings.setdefault("completion_tokens", ctx.completion_tokens)
        final_timings.setdefault("prompt_eval_ms", ctx.prompt_eval_ms)
        final_timings.setdefault("tokens_per_sec", ctx.last_tps)
        final_timings.setdefault("prefix_reused_turns", ctx.prefix_reused_turns)
        if ctx.had_takeover:
            final_timings["resumed_from_takeover"] = True
        self._maybe_learn_procedural_routine(command, ctx, step_records, overall_ok)
        if overall_ok and ctx.conversation_id and hasattr(db, "update_conversation_rolling_state"):
            try:
                db.update_conversation_rolling_state(ctx.conversation_id, {
                    "active_topic": (ctx.contract.topic or ctx.contract.subject or "") if ctx.contract else "",
                    "last_outcome": vrep.overall_status,
                    "recent_artifacts": [
                        {"name": a.get("name") or "", "path": a.get("file_path") or "", "type": a.get("artifact_type") or ""}
                        for a in (vrep.artifacts or [])[:4] if isinstance(a, dict)
                    ],
                })
            except Exception:
                pass
        summary = vrep.summary if (vrep.checks or vrep.outcomes) else (out_text[:180] if overall_ok else "Task incomplete")
        err_text = "" if overall_ok else (explicit_error or "; ".join(vrep.failures) or "Task failed")
        emit({
            "type": "final_answer",
            "content": out_text,
            "verified": vrep.verified,
            "artifacts": vrep.artifacts,
            "components": list(ctx.components),
            "activity": list(ctx.activity),
        })
        return ExecutionResult(
            command=command,
            success=overall_ok,
            partial_success=partial_success,
            steps=step_records,
            summary=summary,
            final_output=out_text,
            total_duration_ms=total_ms,
            error=err_text,
            verification={
                "verified": vrep.verified,
                "summary": vrep.summary,
                "checks": vrep.checks,
                "outcomes": vrep.outcomes,
                "overall_status": vrep.overall_status,
                "verified_basis": vrep.verified_basis,
                "delivery_stage": vrep.delivery_stage,
                "auth_required": bool(ctx.paused_for_auth),
                "auth_state": dict(ctx.op_context.get("auth_state") or {}) if ctx.paused_for_auth else {},
                "sources": list(ctx.contract.sources or []) if ctx.contract else [],
                "coverage": dict(ctx.contract.coverage or {}) if ctx.contract else {},
                "failure_category": ("auth_required" if ctx.paused_for_auth else ("" if vrep.verified else "verify")),
                "trace_id": ctx.task_id,
            },
            artifacts=vrep.artifacts,
            timings=final_timings,
            components=list(ctx.components),
            activity=list(ctx.activity),
            contract=ctx.contract.to_dict() if ctx.contract else {},
            response_mode=ctx.contract.response_mode if ctx.contract else "",
        )



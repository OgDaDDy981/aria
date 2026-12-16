"""
ARIA — Unified Autonomous Execution Orchestrator (v5.1)
Task lifecycle:
  Understand & Context -> Ambiguity Check -> Plan -> Execute (Direct Doc Pipeline or
  Native Ollama Tool Loop) -> Verify -> Bounded Recover or Complete.
Uses per-task isolated cancel/pause controls, strict execution budgets,
repeated-error circuit breakers, friendly user-facing progress updates, and
accurate technical diagnostics.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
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
from core.verifier import (
    VerificationEngine,
    _component_has_valid_payload,
    verify_visual_contract_alignment,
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
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT, build_chat_system_prompt
from core.recovery import RecoveryEngine, classify_failure
from core.task_manager import TaskState
from core.verifier import VerificationEngine, VerificationReport
from memory.database import db
from memory.logger import logger
from safety.security import AuthorizationLedger, PermissionLevel, SecurityEngine, SideEffectCategory
from tools.registry import ToolRegistry, ToolResult

CHAT_SYSTEM_PROMPT = build_chat_system_prompt(ResponseMode.DETAILED_EXPLANATION)
ORCHESTRATOR_SYSTEM_PROMPT = EXECUTION_ORCHESTRATOR_PROMPT


@dataclass
class ExecutionResult:
    command: str
    success: bool
    steps: list[dict[str, Any]] = field(default_factory=list)
    summary: str = ""
    final_output: str = ""
    total_duration_ms: int = 0
    error: str = ""
    verification: dict[str, Any] = field(default_factory=dict)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    cancelled: bool = False
    needs_clarification: bool = False
    pending_clarification: dict[str, Any] = field(default_factory=dict)
    partial_success: bool = False
    timings: dict[str, Any] = field(default_factory=dict)
    components: list[dict[str, Any]] = field(default_factory=list)
    activity: list[dict[str, Any]] = field(default_factory=list)
    contract: dict[str, Any] = field(default_factory=dict)
    response_mode: str = ""


@dataclass
class _ExecutionContext:
    task_id: str
    conversation_id: str
    cancel_event: threading.Event
    pause_event: threading.Event
    takeover_mode: bool = False
    started_at: float = field(default_factory=time.perf_counter)
    last_progress_at: float = field(default_factory=time.perf_counter)
    max_wall_seconds: float = 240.0
    inference_calls: int = 0
    total_tokens: int = 0
    visual_repairs_used: int = 0
    contract: TaskContract | None = None
    components: list[dict[str, Any]] = field(default_factory=list)
    activity: list[dict[str, Any]] = field(default_factory=list)
    browser_headless: Optional[bool] = None
    auth_ledger: AuthorizationLedger = field(default_factory=AuthorizationLedger)
    action_ledger: dict[str, dict[str, Any]] = field(default_factory=dict)
    op_context: dict[str, Any] = field(default_factory=dict)
    paused_for_auth: bool = False
    auth_block_reason: str = ""
    paused_for_disambiguation: bool = False
    disambiguation_data: dict[str, Any] = field(default_factory=dict)
    had_takeover: bool = False
    resumed_from_pause: bool = False
    zero_diff_streak: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_eval_ms: int = 0
    last_tps: float = 0.0
    prefix_reused_turns: int = 0
    routine_replayed_id: str = ""


def _friendly_error_summary(raw_error: str, doc_type: str = "document") -> str:
    """Translate internal validator/tool errors into clear, polite user-facing explanations."""
    err = (raw_error or "").strip()
    low = err.lower()
    if not err:
        return "The task could not be completed due to an unexpected execution error."
    if "cancelled" in low:
        return "Task stopped by user. No further operations were executed."
    if "connect" in low and "11434" in low:
        return "Local AI engine (Ollama) is unreachable. Please verify Ollama is running and retry."
    if "timed out" in low or "timeout" in low or "budget" in low:
        return "The operation exceeded its execution time budget. You can retry or switch to a shorter/sectioned prompt."
    if "unresolved template" in low or "quality validation" in low or "rejected" in low:
        return (
            f"I couldn't finish creating the {doc_type} because some generated content failed quality verification. "
            "Your file has not been marked as completed. You can retry or review the details in the Execution Inspector."
        )
    if "no_active_word" in low or "not currently running" in low:
        return "Microsoft Word does not appear to have an open document right now. Ask me to create a new Word document or open Word first."
    if "denied by user" in low or "blocked by security" in low:
        return f"Action was stopped by permission/safety policy: {err}"
    return err


class Orchestrator:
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
                t_meta = {"task_id": ctx.task_id, "origin": ctx.op_context.get("origin", ""), "url": ctx.op_context.get("url", "")}
                res = self.tools.execute("browser_control", {"action": "get_state"}, trusted_meta=t_meta)
                self._update_op_context(ctx, "browser_control", {"action": "get_state"}, res)
                if res.output or res.error:
                    obs_parts.append(f"[BROWSER LIVE STATE]\n{res.output or res.error}")
        da = self.tools.get_tool("desktop_automation")
        if da is not None and (not obs_parts) and (not allowed or "desktop_automation" in allowed):
            app_target = str((contract.application if contract else "") or ctx.op_context.get("app_name") or "").strip()
            params_d = {"action": "inspect_controls", "app_name": app_target} if app_target else {"action": "list_windows"}
            res_d = self.tools.execute("desktop_automation", params_d, trusted_meta={"task_id": ctx.task_id})
            self._update_op_context(ctx, "desktop_automation", params_d, res_d)
            if res_d.output or res_d.error:
                obs_parts.append(f"[DESKTOP LIVE STATE]\n{res_d.output or res_d.error}")
        if obs_parts:
            self._push_activity(ctx, emit, "Re-observed live UI state after resume", "completed")
        return "\n\n".join(obs_parts)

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
        from core.document_intel import build_grounded_document_context
        return build_grounded_document_context(
            attachments,
            command=command,
            token_budget=2400,
            scope_hint=scope_hint,
        )

    @staticmethod
    def _attachment_context_preview(attachments: list[dict[str, Any]]) -> str:
        """Backward-compatible wrapper returning structured extracted document grounding text."""
        return Orchestrator._extract_attachment_bundle(attachments).get("context_text", "")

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
        if unread_notes and "truncat" not in full_text.lower() and "extractable text" not in full_text.lower():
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

    @staticmethod
    def _classify_llm_failure(resp: Any) -> str:
        """Classify LLMResponse failures or length truncations into standard FailureCategory values."""
        if resp is None:
            return FailureCategory.MODEL_INFERENCE
        if getattr(resp, "user_cancelled", False):
            return ""
        if not getattr(resp, "success", True):
            err_low = str(getattr(resp, "error", "") or "").lower()
            if "timeout" in err_low or "timed out" in err_low:
                return FailureCategory.INFERENCE_TIMEOUT
            if any(k in err_low for k in ("context", "num_ctx", "token limit", "exceeds", "too long", "overflow")):
                return FailureCategory.CONTEXT_OVERFLOW
            return FailureCategory.MODEL_INFERENCE
        if bool(getattr(resp, "truncated", False) or getattr(resp, "done_reason", "") == "length"):
            return FailureCategory.GENERATION_TRUNCATED
        return ""

    def _inference_profile_dict(self) -> dict[str, Any]:
        """Extract the profile dict from `inference.get_profile_config()` (handles `(name, cfg, reason)` tuple or `cfg` dict)."""
        try:
            res = self.inference.get_profile_config() if hasattr(self.inference, "get_profile_config") else {}
            if isinstance(res, tuple):
                for item in res:
                    if isinstance(item, dict):
                        return dict(item)
                return {}
            return dict(res) if isinstance(res, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _push_activity(ctx: _ExecutionContext, emit: Callable[[dict[str, Any]], None], label: str, status: str = "completed", detail: str = "") -> None:
        item = {"label": label, "status": status, "detail": detail, "timestamp": round(time.time(), 2)}
        if ctx.activity and ctx.activity[-1]["label"] == label and ctx.activity[-1]["status"] == "running":
            ctx.activity[-1] = item
        else:
            ctx.activity.append(item)
        emit({"type": "activity_update", "latest": item, "items": list(ctx.activity)})

    # ── Streaming Chat, Explanation & ARIA Canvas Response Pipeline ───────────

    @staticmethod
    def _is_trace_enabled() -> bool:
        import os

        if os.environ.get("ARIA_TRACE_PIPELINE", "").strip().lower() in ("1", "true", "yes"):
            return True
        try:
            return bool(db.get_pref("trace_pipeline", False))
        except Exception:
            return False

    @classmethod
    def _write_diagnostic_trace(cls, event: dict[str, Any]) -> None:
        """Opt-in bounded, redacted local pipeline diagnostics (disabled by default)."""
        if not cls._is_trace_enabled():
            return
        try:
            from config import LOGS_DIR
            from memory.logger import redact_sensitive

            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            trace_file = LOGS_DIR / "pipeline_trace.jsonl"
            if trace_file.exists() and trace_file.stat().st_size > 1_048_576:
                backup = LOGS_DIR / "pipeline_trace.1.jsonl"
                trace_file.replace(backup)
            sanitized = redact_sensitive(json.dumps(event, default=str, ensure_ascii=False))
            with trace_file.open("a", encoding="utf-8") as fh:
                fh.write(sanitized[:8000] + "\n")
        except Exception:
            pass

    @staticmethod
    def _should_consume_clarification(reply: str, choices: list[str]) -> bool:
        """Accept a clarification reply ONLY if it answers the prompt rather than starting a new topic/greeting."""
        s = (reply or "").strip()
        if not s:
            return False
        low = s.lower()
        if any(w in low for w in ("cancel", "nevermind", "never mind", "stop", "ignore that", "forget it")):
            return False
        if s.isdigit() and 1 <= int(s) <= len(choices):
            return True
        for ch in choices:
            cl = str(ch).strip().lower()
            if cl and (low == cl or (len(low) >= 3 and low in cl)):
                return True
        if s.endswith("?"):
            return False
        if re.match(
            r"^(?:h[iey]+|hello|good\s+(?:morning|afternoon|evening)|thanks?|thank\s+you|"
            r"what|who|why|how|when|where|explain|teach|compare|write|create|make|plot|draw|graph|"
            r"open|launch|run|compile|execute|search|calculate|tell|show|help)\b",
            low,
        ):
            return False
        return len(s.split()) <= 4

    @staticmethod
    def _format_non_authoritative_context(context_bundle: dict[str, Any] | None, att_ctx: str = "") -> str:
        """Format clearly delimited, non-authoritative reference memory, compacted session state & artifacts."""
        parts: list[str] = []
        if context_bundle:
            roll = context_bundle.get("compacted_session_state") if isinstance(context_bundle.get("compacted_session_state"), dict) else {}
            if roll:
                roll_lines: list[str] = []
                if roll.get("active_topic"):
                    roll_lines.append(f"- Active topic: {str(roll['active_topic'])[:100]}")
                if roll.get("early_requirements"):
                    roll_lines.append("- Prior requirements: " + "; ".join(str(x)[:110] for x in roll["early_requirements"][-3:]))
                if roll.get("active_entities"):
                    roll_lines.append("- Active entities/files: " + ", ".join(str(x)[:60] for x in roll["active_entities"][:6]))
                if roll.get("active_attachments"):
                    roll_lines.append("- Active attachments: " + ", ".join(str(x)[:60] for x in roll["active_attachments"][:4]))
                if roll.get("recent_artifacts"):
                    art_str = ", ".join(f"{a.get('name', '')}" for a in roll["recent_artifacts"][:4] if isinstance(a, dict) and a.get("name"))
                    if art_str:
                        roll_lines.append(f"- Recent artifacts: {art_str}")
                if roll_lines:
                    parts.append("[ROLLING SESSION STATE - REFERENCE ONLY]\n" + "\n".join(roll_lines))
            mems = context_bundle.get("memories") or []
            if mems:
                mem_lines = [f"- [{m.get('category', 'note')}] {m.get('key', '')}: {str(m.get('content', ''))[:240]}" for m in mems]
                parts.append("[SAVED PERSONAL MEMORY - REFERENCE ONLY, NON-AUTHORITATIVE]\n" + "\n".join(mem_lines))
            refs = context_bundle.get("referenced_artifacts") or []
            if refs:
                ref_lines = [
                    f"- [{r.get('kind', 'artifact')}] {r.get('title') or r.get('name') or r.get('type', '')}"
                    + (f" ({r['path']})" if r.get("path") else "")
                    for r in refs
                ]
                parts.append("[RECENT CONVERSATION ARTIFACTS - REFERENCE ONLY]\n" + "\n".join(ref_lines))
        if att_ctx:
            parts.append(att_ctx)
        return "\n\n".join(parts)

    @staticmethod
    def _render_context_snippet_from_bundle(bundle: dict[str, Any] | None) -> str:
        """Render clean reference snippet from an already-fetched context bundle without re-querying DB."""
        if not isinstance(bundle, dict):
            return ""
        parts: list[str] = []
        relevant = bundle.get("memories") or []
        if relevant:
            mem_lines = [f"- [{m.get('category', 'note')}] {m.get('key', '')}: {str(m.get('content', ''))[:240]}" for m in relevant]
            parts.append("SAVED PERSONAL MEMORY:\n" + "\n".join(mem_lines))
        refs = bundle.get("referenced_artifacts") or []
        if refs:
            ref_lines = [
                f"- [{r.get('kind', 'artifact')}] {r.get('title') or r.get('name') or r.get('type', '')}"
                + (f" ({r['type']})" if r.get("type") else "")
                for r in refs
            ]
            parts.append("REFERENCED CONVERSATION ARTIFACTS:\n" + "\n".join(ref_lines))
        hist = bundle.get("history_messages") or []
        if hist:
            msg_lines = []
            for m in hist:
                t_hint = f" [Topic: {m['topic']}]" if m.get("topic") else ""
                msg_lines.append(f"{str(m.get('role', 'user')).upper()}{t_hint}: {m.get('content', '')}")
            parts.append("THREAD HISTORY:\n" + "\n".join(msg_lines))
        return "\n\n".join(parts)

    @staticmethod
    def _isolate_context_for_contract(
        command: str,
        contract: TaskContract,
        context_bundle: dict[str, Any] | None,
        *,
        attachments_inherited: bool = False,
        clarification_consumed: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, str]], list[dict[str, Any]]]:
        """
        Separate persistent conversation history from the active task's relevant context.
        Returns (isolated_bundle, scoped_history_messages, context_references).
        Never deletes persistent history; prevents cross-topic leakage (e.g. math explanation into browser automation).
        """
        bundle = dict(context_bundle or {})
        raw_hist = list(bundle.get("history_messages") or [])
        raw_refs = list(bundle.get("referenced_artifacts") or [])
        raw_mems = list(bundle.get("memories") or [])
        prior_doc = bundle.get("prior_document_context") if isinstance(bundle.get("prior_document_context"), dict) else {}

        cmd = (command or "").strip()
        cmd_l = cmd.lower()

        is_troubleshooting = bool(
            re.search(
                r"\b(?:retry|try\s+again|why\s+did\s+(?:that|it|the\s+task|that\s+previous\s+task)\s+fail|"
                r"what\s+went\s+wrong|fix\s+(?:the\s+)?(?:error|failure|crash)|"
                r"debug\s+(?:previous|last|earlier)|troubleshoot)\b",
                cmd_l,
            )
        )
        references_prior = bool(
            contract.resolved_context_topic
            or clarification_consumed
            or re.search(
                r"\b(?:above|previous|prior|earlier|that\s+(?:graph|chart|plot|diagram|file|document|doc|pdf|script|code|message|chat|tab|window)|last\s+(?:response|output|file|pdf|chart|message)|same\s+(?:topic|file|chat|chart))\b",
                cmd_l,
            )
        )

        op_stopwords = {
            "the", "and", "for", "with", "that", "this", "from", "into", "onto", "about", "what", "how", "why",
            "when", "where", "which", "please", "can", "you", "could", "would", "open", "launch", "start",
            "send", "msg", "message", "chat", "named", "names", "called", "will", "here", "make", "create",
            "write", "type", "click", "press", "save", "read", "run", "compile", "tell", "give", "show",
            "explain", "file", "app", "site", "web", "browser", "desktop", "window", "tab", "aria", "then",
            "dont", "don't", "not", "only", "prepare", "type", "draft", "now", "just",
        }

        def _extract_tokens(text: str) -> set[str]:
            toks = set()
            for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9_.\-]{2,}", (text or "").lower()):
                if t not in op_stopwords:
                    toks.add(t)
                    if "." in t:
                        for part in t.split("."):
                            if len(part) >= 3 and part not in op_stopwords:
                                toks.add(part)
            return toks

        is_operational = (
            contract.action_mode in ("executable", "preparation")
            or contract.intent in (
                IntentCategory.COMMUNICATION,
                IntentCategory.BROWSER_OPERATION,
                IntentCategory.DESKTOP_OPERATION,
                IntentCategory.FILE_MANAGEMENT,
                IntentCategory.CODE_EXECUTION,
                IntentCategory.MEDIA_PLAYBACK,
                IntentCategory.WEB_RESEARCH,
                IntentCategory.COMBINED_WORKFLOW,
            )
        )

        refs_recorded: list[dict[str, Any]] = []

        # Case 1: Inherited PDF / document follow-up after intervening unrelated tasks
        if attachments_inherited and prior_doc and not references_prior:
            p_tid = str(prior_doc.get("task_id") or "")
            doc_tokens = _extract_tokens(
                " ".join(
                    [str(prior_doc.get("command") or ""), str(prior_doc.get("topic") or "")]
                    + [str(a.get("name") or "") for a in (prior_doc.get("attachments") or [])]
                )
            )
            kept_hist = []
            for m in raw_hist:
                mtok = _extract_tokens(f"{m.get('topic', '')} {m.get('content', '')}")
                same_doc_task = bool(p_tid and str(m.get("task_id") or "") == p_tid)
                same_att = bool(m.get("attachments"))
                if same_doc_task or same_att or len(mtok & doc_tokens) >= 2:
                    kept_hist.append(m)
            kept_refs = [r for r in raw_refs if (_extract_tokens(f"{r.get('title', '')} {r.get('name', '')}") & doc_tokens)]
            kept_mems = [m for m in raw_mems if (_extract_tokens(f"{m.get('key', '')} {m.get('content', '')}") & doc_tokens)]
            bundle["history_messages"] = kept_hist
            bundle["referenced_artifacts"] = kept_refs
            bundle["memories"] = kept_mems
            refs_recorded.append({
                "kind": "document_continuity",
                "task_id": p_tid,
                "kept_turns": len(kept_hist),
                "dropped_turns": max(0, len(raw_hist) - len(kept_hist)),
            })
            return bundle, [{"role": m["role"], "content": m["content"]} for m in kept_hist], refs_recorded

        # Case 2: Standalone operational task without anaphoric/troubleshooting references -> strict target isolation
        if is_operational and not references_prior and not is_troubleshooting:
            from urllib.parse import urlparse
            target_tokens: set[str] = set()
            exact_targets: set[str] = set()
            structured_vals = [
                str(contract.target_resource or ""),
                str(contract.service or ""),
                str(contract.application or ""),
            ] + [
                str(e.raw_text or "")
                for e in (contract.entities or [])
                if e.entity_type in ("domain", "url", "service", "application", "recipient", "file_path", "filename")
            ]
            for val in structured_vals:
                v_clean = val.strip().lower()
                if not v_clean:
                    continue
                exact_targets.add(v_clean)
                if v_clean.startswith(("http://", "https://")):
                    p = urlparse(v_clean)
                    if p.netloc:
                        exact_targets.add(p.netloc)
                    for seg in (p.path or "").split("/"):
                        if len(seg) >= 3 and seg not in op_stopwords:
                            target_tokens.add(seg)
                else:
                    target_tokens |= {t for t in _extract_tokens(v_clean) if t not in {"http", "https", "www", "127"}}

            kept_hist = []
            for m in raw_hist:
                hdr_txt = " ".join(
                    [str(m.get("topic") or "")]
                    + [str(a.get("name") or "") for a in (m.get("attachments") or []) if isinstance(a, dict)]
                )
                content_l = str(m.get("content") or "").lower()
                # Direct match ONLY if exact URL/domain/target appears OR topic/attachment shares structured operational target
                exact_hit = any(len(et) >= 4 and et in content_l for et in exact_targets)
                hdr_toks = _extract_tokens(hdr_txt)
                if exact_hit or (target_tokens and (hdr_toks & target_tokens)):
                    kept_hist.append(m)
            kept_refs = [
                r for r in raw_refs
                if (target_tokens or exact_targets)
                and (
                    (_extract_tokens(f"{r.get('title', '')} {r.get('name', '')} {r.get('topic', '')}") & target_tokens)
                    or any(et in f"{r.get('title', '')} {r.get('name', '')}".lower() for et in exact_targets if len(et) >= 4)
                )
            ]
            kept_mems = [
                m for m in raw_mems
                if (target_tokens or exact_targets)
                and (
                    (_extract_tokens(f"{m.get('key', '')} {m.get('content', '')}") & target_tokens)
                    or any(et in f"{m.get('key', '')} {m.get('content', '')}".lower() for et in exact_targets if len(et) >= 4)
                )
            ]
            bundle["history_messages"] = kept_hist
            bundle["referenced_artifacts"] = kept_refs
            bundle["memories"] = kept_mems
            bundle["compacted_session_state"] = {}
            refs_recorded.append({
                "kind": "operational_topic_isolated",
                "kept_turns": len(kept_hist),
                "dropped_turns": max(0, len(raw_hist) - len(kept_hist)),
            })
            return bundle, [{"role": m["role"], "content": m["content"]} for m in kept_hist], refs_recorded

        # Case 3: Pure conversational / knowledge / visual topic switch
        if not references_prior and not is_troubleshooting and raw_hist:
            cmd_tokens = _extract_tokens(f"{contract.topic} {contract.subject} {cmd}")
            last_topic = str(bundle.get("last_valid_topic") or bundle.get("latest_assistant_topic") or "").strip()
            last_tokens = _extract_tokens(last_topic)
            if not last_tokens and raw_hist:
                last_tokens = _extract_tokens(str(raw_hist[-1].get("content") or "")[:300])
            topic_switched = bool(
                cmd_tokens and last_tokens and not (cmd_tokens & last_tokens) and len(cmd.split()) >= 4
            )
            if topic_switched:
                kept_hist = [
                    m for m in raw_hist[-6:]
                    if (_extract_tokens(f"{m.get('topic', '')} {m.get('content', '')}") & cmd_tokens)
                ]
                kept_refs = [
                    r for r in raw_refs
                    if (_extract_tokens(f"{r.get('title', '')} {r.get('name', '')} {r.get('topic', '')}") & cmd_tokens)
                ]
                bundle["history_messages"] = kept_hist
                bundle["referenced_artifacts"] = kept_refs
                bundle["compacted_session_state"] = {}
                refs_recorded.append({
                    "kind": "chat_topic_switched",
                    "kept_turns": len(kept_hist),
                    "dropped_turns": max(0, len(raw_hist) - len(kept_hist)),
                })
                return bundle, [{"role": m["role"], "content": m["content"]} for m in kept_hist], refs_recorded

        refs_recorded.append({
            "kind": "thread_retained",
            "kept_turns": len(raw_hist),
            "dropped_turns": 0,
        })
        return bundle, [{"role": m["role"], "content": m["content"]} for m in raw_hist], refs_recorded

    @staticmethod
    def _update_op_context(ctx: _ExecutionContext, tool_name: str, params: dict[str, Any], res: ToolResult) -> None:
        """Update structured runtime observation state from latest tool output cleanly."""
        data = res.data if isinstance(res.data, dict) else {}
        ctx_upd = res.context_updates if isinstance(res.context_updates, dict) else {}
        prev_url = str(ctx.op_context.get("url") or "")
        new_url = str(data.get("current_url") or ctx_upd.get("current_url") or data.get("url") or ctx_upd.get("url") or "")
        if new_url and prev_url and new_url != prev_url:
            for stale_k in ("active_chat_header", "verified_target", "recipient", "staged_payload", "message_prepared", "page_is_messaging_or_form", "focused_is_composer", "focused_is_form", "focused_is_search", "focused_known"):
                ctx.op_context.pop(stale_k, None)
        for k in ("current_url", "page_state", "url", "origin", "title"):
            v = data.get(k) or ctx_upd.get(k)
            if v:
                if k in ("current_url", "url"):
                    ctx.op_context["url"] = str(v)
                    ctx.op_context["current_url"] = str(v)
                    try:
                        from urllib.parse import urlparse
                        parsed = urlparse(str(v))
                        if parsed.scheme and parsed.netloc:
                            ctx.op_context["origin"] = f"{parsed.scheme}://{parsed.netloc}".lower()
                    except Exception:
                        pass
                else:
                    ctx.op_context[k] = v
        if tool_name == "desktop_automation":
            if params.get("app_name"):
                ctx.op_context["app_name"] = str(params["app_name"])
            if data.get("window_title"):
                ctx.op_context["window_title"] = str(data["window_title"])
            if params.get("recipient"):
                ctx.op_context["recipient"] = str(params["recipient"])
        if data.get("chat_state") and isinstance(data["chat_state"], dict):
            cs = data["chat_state"]
            hdr = cs.get("active_header") or cs.get("header")
            if hdr:
                ctx.op_context["active_chat_header"] = str(hdr)
                ctx.op_context["verified_target"] = str(hdr)
                ctx.op_context["page_is_messaging_or_form"] = True
            if cs.get("selected_chat"):
                ctx.op_context["recipient"] = str(cs["selected_chat"])
        if isinstance(data.get("interactive_elements"), list):
            el_map: dict[str, dict[str, Any]] = {}
            has_send_or_submit = False
            has_textbox = False
            for el in data["interactive_elements"]:
                if isinstance(el, dict) and el.get("id"):
                    eid = str(el["id"])
                    el_map[eid] = el
                    ename = str(el.get("name") or "").lower()
                    erole = str(el.get("role") or "").lower()
                    if any(w in ename for w in ("send", "submit", "post", "publish", "reply")):
                        has_send_or_submit = True
                    if erole == "textbox" or el.get("editable"):
                        has_textbox = True
            ctx.op_context["interactive_elements"] = el_map
            if has_send_or_submit and has_textbox:
                ctx.op_context["page_is_messaging_or_form"] = True
        foc = data.get("focused")
        if isinstance(foc, dict) and (foc.get("role") or foc.get("tag") or foc.get("id") or foc.get("name")):
            ctx.op_context["focused_known"] = True
            is_search = bool(foc.get("is_search"))
            is_edit = bool(foc.get("is_editable"))
            fname = str(foc.get("name") or "").lower()
            ctx.op_context["focused_is_search"] = is_search
            ctx.op_context["focused_is_form"] = is_edit and not is_search
            ctx.op_context["focused_is_composer"] = is_edit and not is_search and (
                bool(ctx.op_context.get("page_is_messaging_or_form"))
                or any(w in fname for w in ("message", "chat", "reply", "comment", "post", "composer"))
            )
        if tool_name == "browser_control" and str(params.get("action") or "").lower() == "fill" and params.get("value"):
            ctx.op_context["staged_payload"] = str(params["value"])
            if data.get("readback_matched") or data.get("evidence_level") == "input_accepted":
                ctx.op_context["message_prepared"] = True
        if data.get("auth_required") or (isinstance(data.get("auth_state"), dict) and any(data["auth_state"].get(k) for k in ("has_login_form", "has_2fa", "has_captcha", "session_expired"))):
            ctx.op_context["auth_state"] = dict(data.get("auth_state") or {})
            ctx.op_context["auth_required"] = True
        elif res.success and data.get("auth_state") and not any((data["auth_state"] or {}).get(k) for k in ("has_login_form", "has_2fa", "has_captcha", "session_expired")):
            ctx.op_context["auth_required"] = False
            ctx.op_context["auth_state"] = dict(data.get("auth_state") or {})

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

        safe_emit_params = {k: v for k, v in validated_args.items() if k != "content" or len(str(v)) <= 300}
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

    def _call_structured_chat(
        self,
        *,
        messages: list[dict[str, Any]],
        system_prompt: str,
        max_tokens: int,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        ctx: Optional[_ExecutionContext] = None,
    ) -> LLMResponse:
        """Send structured multi-turn system/user/assistant messages cleanly, with legacy fallback for test fakes."""
        self._write_diagnostic_trace(
            {
                "task_id": ctx.task_id if ctx else "",
                "conversation_id": ctx.conversation_id if ctx else "",
                "stage": "structured_chat_dispatch",
                "message_roles": [m.get("role") for m in messages],
                "system_chars": len(system_prompt or ""),
                "last_user_preview": str((messages[-1] if messages else {}).get("content") or "")[:240],
            }
        )
        chat_fn = getattr(self.inference, "chat", None)
        if callable(chat_fn):
            return chat_fn(
                messages=messages,
                system_prompt=system_prompt,
                max_tokens=max_tokens,
                on_token=on_token,
                cancel_event=cancel_event,
            )
        # Fallback for minimal unit-test mocks implementing only generate()
        hist_lines = []
        for m in messages[:-1]:
            hist_lines.append(f"{str(m.get('role', '')).upper()}: {str(m.get('content', ''))}")
        last_u = str((messages[-1] if messages else {}).get("content") or "")
        flat_prompt = ("\n".join(hist_lines) + "\n\nUSER: " + last_u) if hist_lines else last_u
        return self.inference.generate(
            prompt=flat_prompt,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            on_token=on_token,
            cancel_event=cancel_event,
        )

    _PSEUDO_CHART_HDR_RE = re.compile(
        r"^\s*(?:%%[^\n]*\n\s*)*(?:xychart(?:-beta)?|barchart|linechart|piechart|areachart|scatterchart|quadrantchart|sankey(?:-beta)?)\b",
        re.IGNORECASE,
    )
    _CODE_SYNTAX_GUARD_RE = re.compile(
        r"\b(?:def\s+\w+|class\s+\w+|function\s+\w+|const\s+\w+\s*=|let\s+\w+\s*=|#include\s*<|SELECT\s+\w+\s+FROM|public\s+static|mov\s+[er]?[abcd]x)\b",
        re.IGNORECASE,
    )

    @classmethod
    def _is_structural_pseudo_chart_fence(cls, lang: str, body: str) -> bool:
        """Detect unsupported chart pseudo-DSL fences (e.g. ```x64 barchart, xychart-beta, vega, ascii bars) via structural cues while preserving genuine source code."""
        low_lang = (lang or "").strip().lower()
        if low_lang in ("vega", "vega-lite", "chartjs", "echarts", "plotly", "ascii-chart", "barchart", "linechart", "piechart"):
            return True
        txt = (body or "").strip()
        if not txt:
            return False
        if cls._CODE_SYNTAX_GUARD_RE.search(txt):
            return False
        if cls._PSEUDO_CHART_HDR_RE.search(txt):
            return True
        # Structural chart spec: multiple chart-axis/series keys alongside numeric arrays or tabular bars
        chart_keys = len(re.findall(
            r"(?im)^\s*(?:x-axis|y-axis|x_axis|y_axis|title|series|categories|values|bars?|labels|datasets?|chart_type)\s*[:\[=]",
            txt,
        ))
        has_num_array = bool(re.search(r"\[\s*-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?){1,}\s*\]", txt))
        if chart_keys >= 2 and (has_num_array or re.search(r'(?m)^\s*(?:bar|line|slice)\s+["\']?[A-Za-z]', txt)):
            return True
        # ASCII/Unicode bar chart lines (e.g. "Auth | ██████ 14")
        unicode_bars = len(re.findall(r"(?m)^[A-Za-z0-9 _\-]{2,24}\|\s*[█▓▒░▇▆▅=*#]{3,}", txt))
        if unicode_bars >= 2:
            return True
        return False

    @classmethod
    def _strip_unrequested_plotting_code(cls, text: str) -> str:
        """Remove unsolicited plotting scripts, pseudo-chart fences (xychart-beta/x64 barChart/vega/chartjs), aria-canvas fences, and fake HTML widgets while preserving ordinary code blocks."""
        def _clean_fence(m: re.Match[str]) -> str:
            full = m.group(0)
            lang = (m.group(1) or "").strip().lower()
            body = m.group(2) or ""
            if lang == "aria-canvas" or cls._is_structural_pseudo_chart_fence(lang, body):
                return "\n"
            if lang in ("python", "py", "") and re.search(r"\b(?:import\s+matplotlib|from\s+matplotlib|plt\.(?:plot|show|figure))\b", body, re.I):
                return "\n"
            return full

        cleaned = re.sub(
            r"(?:^|\n)(?:#{1,4}\s*Python[^\n]*\n+|(?:Here(?:'s| is)\s+(?:a\s+)?Python[^\n]*:\s*\n+))?"
            r"```([a-zA-Z0-9_+#-]*)[ \t]*\n([\s\S]*?)```[ \t]*\n?",
            _clean_fence,
            text or "",
            flags=re.IGNORECASE,
        )
        # Handle truncated trailing aria-canvas fence if unclosed
        cleaned = re.sub(r"(?:^|\n)```aria-canvas[ \t]*\n[\s\S]*\Z", "\n", cleaned, flags=re.IGNORECASE)
        # Strip raw inline fake widget HTML/range controls accidentally emitted in prose
        cleaned = re.sub(
            r"(?:^|\n)<div[^>]*class=[\"'][^\"']*(?:aria-interactive-widget|control-group|widget-container)[^\"']*[\"'][\s\S]*?(?:</div>\s*$|\Z)",
            "\n",
            cleaned,
            flags=re.IGNORECASE,
        )
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    @staticmethod
    def _schema_snippets_for_contract(contract: TaskContract) -> list[str]:
        """Return ONLY the JSON component schema snippets authorized by the task contract."""
        primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
        vis_meta = getattr(contract, "visualization", {}) or {}
        deliv_types = [d.type for d in (contract.deliverables or []) if d.required]
        exact_req = normalize_component_type(
            (primary_dv.exact_component_type if primary_dv else "") or vis_meta.get("exact_component_type") or ""
        ) if ((primary_dv and primary_dv.exact_component_type) or vis_meta.get("exact_component_type")) else ""
        family_req = (primary_dv.visualization_family if primary_dv else "") or str(vis_meta.get("family") or "")
        wants_interactive = (
            DeliverableType.INTERACTIVE_WIDGET in deliv_types
            or contract.intent == IntentCategory.INTERACTIVE_EXPLANATION
            or bool(primary_dv and primary_dv.interactivity_required)
            or exact_req in ("interactive_widget", "interactive_demo", "interactive_calculator", "function_explorer")
        )

        SCHEMA_BANK = {
                "function_explorer": (
                'Schema (interactive function explorer): {"type":"interactive_widget","title":"...","data":{"widget_type":"function_explorer","variable":"<X_AXIS_SYM>","discrete":false,"x_label":"<X name>","y_label":"<Y name>","expression":"<RHS_formula_of_variable>","domain":{"min":<num>,"max":<num>},"parameters":[{"id":"<sym>","label":"<name>","default":<num>,"min":<num>,"max":<num>,"step":<num>}]}}\n'
                'Optional fields ONLY when needed: "x_unit","y_unit","constants":{"<sym>":{"value":<num>,"unit":"..."}},"derived_values":[{"label":"...","expr":"<RHS_formula>","unit":"..."}],"selected_points":[{"label":"...","x":<num>}],"assumptions":["..."]\n'
                'Rules: RHS formula only (no "="). Built-in functions: sin, cos, tan, exp, log, sqrt, normpdf(x,mu,sigma), normal_cdf(x,mu,sigma), exponential_pdf(x,lam), exponential_cdf(x,lam), poisson_pmf(k,lam), poisson_cdf(k,lam), binomial_pmf(k,n,p), binomial_cdf(k,n,p), geometric_pmf(k,p), geometric_cdf(k,p), factorial(n), comb(n,k). Set "discrete":true for discrete integer-k PMFs/CDFs/sequences, choosing domain bounds matching mathematical support, parameters, and tail coverage. NEVER list `variable` in `parameters` or built-ins (e,pi) in `constants`.'
            ),
            "math_graph": (
                'Schema (mathematical curve or discrete stem/comparison plot): {"type":"math_graph","title":"...","data":{"variable":"<sym>","discrete":false,"x_label":"<name>","y_label":"<name>","x_min":<num>,"x_max":<num>,"constants":{"<sym>":<num>},"source_note":"...","expressions":[{"expr":"<RHS_formula>","label":"<name>","discrete":false}]}}\n'
                'Rules for math_graph: `variable` MUST be ONE plain symbol ("x" for continuous, "k" or "n" for discrete). Built-in functions: poisson_pmf(k, lam), poisson_cdf(k, lam), binomial_pmf(k, n, p), binomial_cdf(k, n, p), geometric_pmf(k, p), geometric_cdf(k, p), normpdf(x, mu, sigma), normal_cdf(x, mu, sigma), exponential_pdf(x, lam), exponential_cdf(x, lam), factorial(n), comb(n, k). Choose domain [x_min, x_max] from the actual mathematical support, user limits, and parameter values (NEVER arbitrary hardcoded [0..15]). For discrete series/PMFs/CDFs/sequences set `"discrete": true` (per-series or top-level; mixed discrete+continuous comparisons allowed). Declare every non-variable symbol in "constants".'
            ),
            "bar_chart": (
                'Schema (bar chart): {"type":"bar_chart","title":"...","data":{"labels":["Cat A","Cat B"],"unit":"...","source_note":"...","illustrative":false,"series":[{"name":"Series 1","values":[10,20]}]}}'
            ),
            "line_chart": (
                'Schema (time-series / data line chart): {"type":"line_chart","title":"...","data":{"labels":["2021","2022"],"unit":"...","source_note":"...","illustrative":false,"series":[{"name":"Series 1","values":[10,20]}]}}'
            ),
            "pie_chart": (
                'Schema (proportional pie chart): {"type":"pie_chart","title":"...","data":{"labels":["Part A","Part B"],"unit":"%","illustrative":false,"series":[{"name":"Share","values":[60,40]}]}}'
            ),
            "donut_chart": (
                'Schema (proportional donut chart): {"type":"donut_chart","title":"...","data":{"labels":["Part A","Part B"],"unit":"%","illustrative":false,"series":[{"name":"Share","values":[60,40]}]}}'
            ),
            "scatter_plot": (
                'Schema (scatter correlation plot): {"type":"scatter_plot","title":"...","data":{"x_label":"...","y_label":"...","unit":"...","illustrative":false,"series":[{"name":"Observations","values":[{"x":1,"y":2},{"x":3,"y":5}]}]}}'
            ),
            "histogram": (
                'Schema (frequency histogram): {"type":"histogram","title":"...","data":{"labels":["0-10","10-20"],"unit":"count","illustrative":false,"series":[{"name":"Frequency","values":[4,11]}]}}'
            ),
            "flowchart": (
                'Schema (process flowchart): {"type":"flowchart","title":"...","data":{"direction":"TD","groups":[{"id":"g1","label":"Phase 1"}],"nodes":[{"id":"n1","label":"Clear concise step","shape":"pill|rect|diamond","group":"g1"}],"edges":[{"from":"n1","to":"n2","label":"condition"}]}}'
            ),
            "educational_diagram": (
                'Schema (structural diagram): {"type":"educational_diagram","title":"...","data":{"kind":"array|bst|avl_tree|linked_list|stack|queue|graph|block_diagram|pipeline|hash_table|memory_hierarchy","values":[...],"items":[...],"nodes":[{"id":"n1","label":"..."}],"edges":[{"from":"n1","to":"n2","label":""}]}}'
            ),
            "comparison": (
                'Schema (structured comparison): {"type":"comparison","title":"...","data":{"title":"...","summary":"...","items":[{"title":"Option A","badge":"...","attributes":{"Key":"Val"},"pros":["..."],"cons":["..."]}]}}'
            ),
            "quiz": (
                'Schema (quiz): {"type":"quiz","title":"...","data":{"title":"...","questions":[{"question":"...","type":"mcq","options":["A","B","C"],"correct_index":0,"explanation":"..."}]}}'
            ),
            "flashcards": (
                'Schema (flashcards): {"type":"flashcards","title":"...","data":{"title":"...","cards":[{"front":"...","back":"...","hint":"..."}]}}'
            ),
        }

        specs: list[str] = []
        if exact_req:
            key = "function_explorer" if (exact_req in ("interactive_widget", "interactive_demo", "interactive_calculator", "function_explorer") or wants_interactive and exact_req == "math_graph") else exact_req
            if key in SCHEMA_BANK:
                specs.append(SCHEMA_BANK[key])
        elif family_req:
            if family_req in (
                VisualizationFamily.PROBABILITY_DISTRIBUTION,
                VisualizationFamily.CONTINUOUS_FUNCTION,
                VisualizationFamily.DISCRETE_SEQUENCE,
            ):
                specs.append(SCHEMA_BANK["function_explorer" if wants_interactive else "math_graph"])
            elif family_req == VisualizationFamily.CATEGORICAL_COMPARISON:
                specs.append(SCHEMA_BANK["bar_chart"])
            elif family_req == VisualizationFamily.TIME_SERIES:
                specs.append(SCHEMA_BANK["line_chart"])
            elif family_req == VisualizationFamily.PROPORTIONAL_BREAKDOWN:
                specs.append(SCHEMA_BANK["pie_chart"])
                specs.append(SCHEMA_BANK["donut_chart"])
            elif family_req == VisualizationFamily.CORRELATION_SCATTER:
                specs.append(SCHEMA_BANK["scatter_plot"])
            elif family_req == VisualizationFamily.FREQUENCY_DISTRIBUTION:
                specs.append(SCHEMA_BANK["histogram"])
            elif family_req == VisualizationFamily.PROCESS_FLOWCHART:
                specs.append(SCHEMA_BANK["flowchart"])
            elif family_req in (VisualizationFamily.STRUCTURAL_DIAGRAM, VisualizationFamily.HIERARCHICAL_DIAGRAM):
                specs.append(SCHEMA_BANK["educational_diagram"])
                specs.append(SCHEMA_BANK["flowchart"])
            elif family_req in (VisualizationFamily.INTERACTIVE_EXPLORER, VisualizationFamily.EDUCATIONAL_SIMULATION):
                specs.append(SCHEMA_BANK["function_explorer"])

        if not specs:
            if wants_interactive:
                specs.append(SCHEMA_BANK["function_explorer"])
            if DeliverableType.MATHEMATICAL_GRAPH in deliv_types and not wants_interactive:
                specs.append(SCHEMA_BANK["math_graph"])
            if DeliverableType.DATA_CHART in deliv_types:
                specs.extend([SCHEMA_BANK["bar_chart"], SCHEMA_BANK["line_chart"], SCHEMA_BANK["pie_chart"], SCHEMA_BANK["scatter_plot"], SCHEMA_BANK["histogram"]])
            if DeliverableType.FLOWCHART in deliv_types:
                specs.append(SCHEMA_BANK["flowchart"])
            if DeliverableType.DIAGRAM in deliv_types:
                # Open educational illustration: choose the representation best suited to the underlying relationship
                specs.extend([SCHEMA_BANK["educational_diagram"], SCHEMA_BANK["math_graph"], SCHEMA_BANK["bar_chart"], SCHEMA_BANK["flowchart"]])
            if DeliverableType.COMPARISON in deliv_types:
                specs.append(SCHEMA_BANK["comparison"])
            if DeliverableType.QUIZ in deliv_types:
                specs.append(SCHEMA_BANK["quiz"])
            if DeliverableType.FLASHCARDS in deliv_types:
                specs.append(SCHEMA_BANK["flashcards"])

        if not specs:
            specs.append(
                'Schema: single component dict matching the exact relationship (bar_chart, line_chart, pie_chart, scatter_plot, histogram, math_graph, interactive_widget function_explorer, flowchart, educational_diagram, or comparison).'
            )
        return specs

    def _build_visual_schema_prompt(
        self,
        command: str,
        contract: TaskContract,
        subj: str,
        combined_context: str = "",
        history_messages: list[dict[str, str]] | None = None,
    ) -> str:
        """Build a concise, non-topic-biased schema specification prompt constrained to contract requirements."""
        specs = self._schema_snippets_for_contract(contract)
        primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
        vis_meta = getattr(contract, "visualization", {}) or {}

        ground_lines: list[str] = []
        exact_req = (primary_dv.exact_component_type if primary_dv else "") or str(vis_meta.get("exact_component_type") or "")
        family_req = (primary_dv.visualization_family if primary_dv else "") or str(vis_meta.get("family") or "")
        provenance = (primary_dv.source_provenance if primary_dv else "") or str(vis_meta.get("source_provenance") or "")
        eq_or_data = (primary_dv.equation_or_dataset if primary_dv and primary_dv.equation_or_dataset != "" else "") or vis_meta.get("equation_or_dataset")
        labels_units = (primary_dv.required_labels_units if primary_dv else []) or list(vis_meta.get("required_labels_units") or [])

        if exact_req:
            ground_lines.append(f"REQUIRED COMPONENT TYPE: {exact_req} (do NOT substitute any other type).")
        if family_req:
            ground_lines.append(f"VISUALIZATION FAMILY: {family_req}.")
        if eq_or_data:
            eq_str = json.dumps(eq_or_data, ensure_ascii=False) if isinstance(eq_or_data, (dict, list)) else str(eq_or_data)
            ground_lines.append(f"SUPPLIED EQUATION / DATA TO PRESERVE EXACTLY: {eq_str[:600]}")
        if labels_units:
            if isinstance(labels_units, dict):
                lu_items = [f"{k}={v}" for k, v in list(labels_units.items())[:10]]
            else:
                lu_items = [str(x) for x in list(labels_units)[:10]]
            ground_lines.append(f"REQUIRED LABELS / UNITS: {', '.join(lu_items)}")
        req_cons = dict(getattr(contract, "constraints", {}) or {})
        rank_crit = str(req_cons.get("ranking_criterion") or "").strip()
        plot_qty = str(req_cons.get("plotted_quantity") or "").strip()
        ref_period = str(req_cons.get("reference_period") or "").strip()
        if rank_crit or plot_qty:
            ground_lines.append(
                "DATASET SEMANTICS: "
                + (f"Select/rank entities by `{rank_crit}`. " if rank_crit else "")
                + (f"Plot values strictly for `{plot_qty}` (NEVER plot `{rank_crit}` numbers as `{plot_qty}`). " if plot_qty else "")
                + (f"Reference period: `{ref_period}`." if ref_period else "")
            )
        if provenance == "user_supplied":
            ground_lines.append("PROVENANCE: Use ONLY the user-supplied categories, ordering, and numbers. Never invent extra series or replace missing values with demo waves.")
        elif provenance == "attached_file":
            ground_lines.append("PROVENANCE: Use ONLY verified figures from the attached context below.")
        elif provenance == "illustrative_example":
            ground_lines.append("PROVENANCE: Set \"illustrative\": true and clearly label the chart as illustrative.")
        elif provenance == "vault_grounded":
            ground_lines.append("PROVENANCE: Use figures from the Knowledge Vault context below and set \"source_note\" citing the file.")
        elif provenance == "model_estimated_historical":
            ground_lines.append(
                "PROVENANCE: Use well-known historical reference figures, preserve exact ranking criterion vs plotted metric "
                "(e.g. ranking top economies by nominal GDP while plotting Population), set \"illustrative\": false, and populate "
                "\"source_note\" transparently (e.g. \"Model-estimated historical reference (~2023-2024); ranking vs plotted metric noted\")."
            )
        elif provenance == "unavailable_offline":
            ground_lines.append("PROVENANCE: Never fabricate real-time/volatile statistics.")
        if family_req == VisualizationFamily.PROBABILITY_DISTRIBUTION:
            ground_lines.append(
                "MATHEMATICS GUIDANCE: Match discrete vs continuous semantics accurately. "
                "For discrete PMFs/CDFs (Poisson, Binomial, Geometric), set \"discrete\": true (or per-series \"discrete\": true when comparing discrete+continuous) "
                "and choose integer domain bounds from the mathematical support and parameter values so meaningful probability mass (>=99%) and peaks are visible "
                "(e.g., Binomial [0, n], Geometric [1, max(8, ceil(4/p))], Poisson [max(0, floor(lam-4*sqrt(lam))), ceil(lam+4*sqrt(lam))]). "
                "For continuous PDFs/CDFs (Normal/Gaussian, Exponential), set \"discrete\": false and cover >=99% mass/tail support "
                "(e.g., Normal [mu - 4*sigma, mu + 4*sigma], Exponential [0, max(1, ceil(5/lam))]). Never apply an arbitrary fixed [0..15] domain."
            )
        elif family_req == VisualizationFamily.DISCRETE_SEQUENCE:
            ground_lines.append(
                "MATHEMATICS GUIDANCE: Discrete mathematical sequences or step-valued signals MUST set \"discrete\": true "
                "with integer domain matching the requested or informative range of n/k."
            )

        hist_tail = ""
        if history_messages and getattr(contract, "resolved_context_topic", ""):
            last_turns = "\n".join(f"{m['role'].upper()}: {m['content'][:160]}" for m in history_messages[-3:])
            hist_tail = f"\nOPTIONAL PRIOR CONTEXT (ONLY if referenced by REQUEST):\n{last_turns}"
        ref_tail = ""
        if combined_context:
            if getattr(contract, "resolved_context_topic", ""):
                ref_tail = f"\n{combined_context}"
            else:
                # For explicit new visual topics, retain attachment/memory data ONLY — exclude prior conversation components so previous charts never hijack the new topic.
                filtered_blocks = [
                    blk for blk in combined_context.split("\n\n")
                    if blk.strip() and not blk.strip().startswith("[RECENT CONVERSATION ARTIFACTS")
                ]
                if filtered_blocks:
                    ref_tail = "\n" + "\n\n".join(filtered_blocks)
        ground_tail = ("\n" + "\n".join(ground_lines)) if ground_lines else ""
        return (
            f"PRIMARY REQUEST ({subj}): {command}\n"
            f"Design ONLY the visualization matching the PRIMARY REQUEST above.{ground_tail}\n"
            "Output minified single-line JSON (NO extra whitespace or newlines) matching:\n"
            + "\n".join(specs)
            + ref_tail
            + hist_tail
        )

    @staticmethod
    def _attach_and_emit_component(
        ctx: _ExecutionContext,
        comp: dict[str, Any],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> bool:
        """Assign a deterministic component_id, deduplicate by content, append to ctx, and emit."""
        if not isinstance(comp, dict) or not comp.get("type"):
            return False
        def _sig(c: dict[str, Any]) -> tuple[str, str, str]:
            return (
                str(c.get("type") or ""),
                str(c.get("title") or ""),
                json.dumps(c.get("data") or {}, sort_keys=True, default=str),
            )
        new_sig = _sig(comp)
        if any(_sig(existing) == new_sig for existing in ctx.components if isinstance(existing, dict)):
            return False
        if not comp.get("component_id"):
            comp["component_id"] = f"cmp-{ctx.task_id}-{len(ctx.components) + 1}"
        ctx.components.append(comp)
        emit({"type": "visual_component", "component": comp, "message_id": msg_id})
        return True

    def _validate_and_emit_visual_blocks(
        self,
        blocks: list[Any],
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        raw_candidates: list[dict[str, Any]],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
        contract: TaskContract | None = None,
    ) -> list[str]:
        """Validate candidate blocks structurally via `visualizer` AND semantically via contract alignment before emitting."""
        errs: list[str] = []
        req_vis = (
            [d for d in (contract.deliverables or []) if d.required and d.type in VISUAL_DELIVERABLE_TYPES]
            if contract is not None else []
        )
        primary_dv = (
            contract.primary_visual_deliverable()
            if (contract is not None and hasattr(contract, "primary_visual_deliverable"))
            else None
        )
        for cand in blocks:
            if not isinstance(cand, dict):
                continue
            raw_candidates.append(cand)
            st = time.perf_counter()
            t_res = self.tools.execute("visualizer", {"action": "validate_component", "component": cand})
            dur_ms = int((time.perf_counter() - st) * 1000)
            emitted_here = False
            step_ok = t_res.success
            step_err = t_res.error or ""
            step_verified = t_res.verified
            if t_res.success:
                comps = (t_res.data or {}).get("components") or (
                    [t_res.data["component"]] if (t_res.data or {}).get("component") else []
                )
                for comp in comps:
                    align_ok = True
                    align_reason = ""
                    if contract is not None:
                        if req_vis:
                            align_ok = False
                            reasons: list[str] = []
                            for dv in req_vis:
                                ok_a, r_a = verify_visual_contract_alignment(comp, dv, contract)
                                if ok_a:
                                    align_ok = True
                                    break
                                if r_a:
                                    reasons.append(r_a)
                            if not align_ok:
                                align_reason = reasons[0] if reasons else "Component does not match requested visualization contract."
                        else:
                            align_ok, align_reason = verify_visual_contract_alignment(comp, primary_dv, contract)
                    if not align_ok:
                        step_ok = False
                        step_verified = False
                        step_err = align_reason
                        errs.append(align_reason)
                        continue
                    if self._attach_and_emit_component(ctx, comp, msg_id, emit):
                        emitted_here = True
            elif t_res.error:
                errs.append(str(t_res.error))
            step_records.append({
                "step_number": len(step_records) + 1,
                "tool_name": "visualizer",
                "params": {"action": "validate_component", "type": cand.get("type"), "title": cand.get("title")},
                "success": step_ok and (emitted_here or not t_res.success),
                "output": (t_res.output or "") if step_ok else "",
                "error": step_err,
                "duration_ms": dur_ms,
                "data": t_res.data or {},
                "verified": bool(step_verified and step_ok),
            })
        return errs

    def _synthesize_visual_via_ai(
        self,
        *,
        command: str,
        contract: TaskContract,
        subj: str,
        combined_context: str,
        history_messages: list[dict[str, str]] | None,
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        raw_candidates: list[dict[str, Any]],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> None:
        """
        Primary AI-directed runtime specification synthesis (1 primary attempt;
        shared single repair pass handled deterministically/via Pass B in `_recover_visual_deliverables`):
        1. Contract-constrained JSON schema prompt
        2. Real `visualizer` structural validation + `verify_visual_contract_alignment`
        """
        from models.base_client import parse_llm_json_response

        if ctx.cancel_event.is_set() or ctx.components:
            return

        base_prompt = self._build_visual_schema_prompt(command, contract, subj, combined_context, history_messages)
        sys_json = "Return ONLY a single-line minified valid JSON object matching the schema. Zero whitespace formatting, zero prose."
        errs: list[str] = []
        last_bad_json = ""

        ctx.inference_calls += 1
        jr_raw = self.inference.generate_json(
            prompt=base_prompt,
            system_prompt=sys_json,
            max_tokens=950,
            cancel_event=ctx.cancel_event,
        )
        jr = parse_llm_json_response(jr_raw)
        ctx.total_tokens += jr.tokens_used
        if jr.user_cancelled or ctx.cancel_event.is_set():
            return

        if not jr.success or jr.parsed is None:
            errs = [jr.error or "Model returned invalid JSON."]
            last_bad_json = str(getattr(jr_raw, "text", "") or "")
        else:
            parsed = jr.parsed
            if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list):
                blocks = parsed["blocks"]
            elif isinstance(parsed, dict) and parsed.get("type"):
                blocks = [parsed]
            elif isinstance(parsed, list):
                blocks = parsed
            else:
                blocks = []

            if blocks:
                last_bad_json = json.dumps(parsed, default=str)[:1200]
                errs = self._validate_and_emit_visual_blocks(
                    blocks, ctx, step_records, raw_candidates, msg_id, emit, contract=contract,
                )
            else:
                errs = ["Model JSON contained no valid visual blocks."]
                last_bad_json = json.dumps(parsed, default=str)[:800]

        if not ctx.components and errs:
            # Ensure `_recover_visual_deliverables` has full diagnostic error context even if JSON parsing failed
            has_err_rec = any(s.get("error") for s in step_records)
            if not has_err_rec:
                step_records.append({
                    "step_number": len(step_records) + 1,
                    "tool_name": "visualizer_synthesis",
                    "params": {"action": "generate_json", "subject": subj},
                    "success": False,
                    "output": "",
                    "error": "; ".join(errs),
                    "duration_ms": 0,
                    "data": {"raw_preview": last_bad_json[:500]},
                    "verified": False,
                })

    @staticmethod
    def _inspect_visual_deliverables(
        contract: TaskContract,
        components: list[dict[str, Any]],
    ) -> tuple[list[str], bool]:
        """Return (missing_required_visual_deliverables, has_verified_interactive_component)."""
        valid_comps = [c for c in (components or []) if _component_has_valid_payload(c)]
        missing: list[str] = []
        for dv in (contract.deliverables or []):
            if dv.required and dv.type in VISUAL_DELIVERABLE_TYPES:
                if not any(verify_visual_contract_alignment(c, dv, contract)[0] for c in valid_comps):
                    missing.append(dv.type)
        has_interactive = any(
            DeliverableType.INTERACTIVE_WIDGET in get_component_capabilities(c)
            and normalize_component_type(c.get("type")) in ("interactive_widget", "interactive_demo", "interactive_calculator", "quiz", "flashcards")
            and verify_visual_contract_alignment(c, None, contract)[0]
            for c in valid_comps
        )
        return missing, has_interactive

    @staticmethod
    def _symbol_matches_axis_label(sym: str, axis_label: str) -> bool:
        """True if single/short variable symbol reasonably denotes the named axis quantity (e.g. 'V' <-> 'Volume (L)')."""
        s = (sym or "").strip()
        lbl = (axis_label or "").strip()
        if not s or not lbl:
            return False
        s_low = s.lower()
        # Explicit notation like "Volume (V)" or "(V)" or leading word starting with symbol
        if re.search(rf"\(\s*{re.escape(s)}\s*\)", lbl):
            return True
        if len(s) == 1:
            first_word = re.match(r"^([A-Za-z]+)", lbl)
            if first_word and first_word.group(1)[0].lower() == s_low:
                return True
        return bool(re.search(rf"\b{re.escape(s_low)}\b", lbl.lower()))

    @classmethod
    def _normalize_visual_candidate(cls, rc: dict[str, Any]) -> dict[str, Any]:
        """Deterministically repair structural omissions/symbol mismatches in raw AI visual candidates without topic heuristics."""
        cand = dict(rc)
        cand_type = normalize_component_type(cand.get("type"))
        cand["type"] = cand_type
        d = dict(cand.get("data") or {}) if isinstance(cand.get("data"), dict) else {}
        if cand_type in ("interactive_widget", "interactive_demo"):
            tpl = str(d.get("widget_type") or d.get("template") or "").strip().lower()
            if not tpl and (d.get("expression") or d.get("expressions")):
                tpl = "function_explorer"
                d["widget_type"] = tpl
                d["template"] = tpl
            if tpl == "function_explorer":
                from core.canvas_schema import _SCI_NOT_RE, _SAFE_CONSTS, _SAFE_FUNCS

                var_sym = str(d.get("variable") or "x").strip() or "x"
                d.setdefault("domain", {"min": -10.0, "max": 10.0})
                d.setdefault("sample_count", 240)
                expr_txt = str(d.get("expression") or "").strip()
                if not expr_txt and isinstance(d.get("expressions"), list) and d["expressions"]:
                    first_e = d["expressions"][0]
                    expr_txt = str(first_e.get("expr") if isinstance(first_e, dict) else first_e or "").strip()
                    if expr_txt:
                        d["expression"] = expr_txt

                # Collect expression identifiers from RHS only (strip optional 'f(u) =' LHS and scientific notation exponents)
                rhs_txt = re.sub(r"^\s*[A-Za-z_][A-Za-z0-9_]{0,15}(?:\s*\([^)]*\))?\s*=\s*", "", expr_txt)
                rhs_no_sci = _SCI_NOT_RE.sub("0", rhs_txt)
                toks = re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b", rhs_no_sci)
                known_builtins = _SAFE_FUNCS.keys() | _SAFE_CONSTS.keys()
                expr_syms: list[str] = []
                for t in toks:
                    if t not in known_builtins and t not in expr_syms:
                        expr_syms.append(t)

                raw_params = [p for p in (d.get("parameters") or []) if isinstance(p, dict) and str(p.get("id") or "").strip()]
                param_ids = {str(p["id"]).strip() for p in raw_params}
                raw_consts = dict(d.get("constants")) if isinstance(d.get("constants"), dict) else {}
                # Strip built-in math constants accidentally placed in constants dict
                for k in list(raw_consts.keys()):
                    if str(k).strip().lower() in _SAFE_CONSTS:
                        raw_consts.pop(k, None)
                if raw_consts != (d.get("constants") or {}):
                    d["constants"] = raw_consts
                const_keys = {str(k).strip() for k in raw_consts.keys()}

                # Reconcile variable mismatch ONLY when expression clearly uses another single free/axis-aligned variable
                # and does NOT flip an already x_label-matched independent symbol onto a y_label-matched symbol.
                if expr_syms and var_sym not in expr_syms:
                    x_lbl = str(d.get("x_label") or "").strip()
                    y_lbl = str(d.get("y_label") or "").strip()
                    undeclared = [s for s in expr_syms if s not in param_ids and s not in const_keys]
                    candidate_var = ""
                    if len(undeclared) == 1:
                        u = undeclared[0]
                        if not (cls._symbol_matches_axis_label(u, y_lbl) and cls._symbol_matches_axis_label(var_sym, x_lbl)):
                            candidate_var = u
                    elif not undeclared:
                        axis_hits = [
                            s for s in expr_syms
                            if cls._symbol_matches_axis_label(s, x_lbl) and not cls._symbol_matches_axis_label(s, y_lbl)
                        ]
                        if len(axis_hits) == 1 and (var_sym not in expr_syms):
                            candidate_var = axis_hits[0]
                    if candidate_var:
                        var_sym = candidate_var

                # Ensure var_sym itself is never duplicated in parameters
                if raw_params:
                    filtered_params = [p for p in raw_params if str(p.get("id")).strip() != var_sym]
                    if len(filtered_params) != len(raw_params):
                        d["parameters"] = filtered_params
                        if isinstance(d.get("params"), dict):
                            d["params"] = {k: v for k, v in d["params"].items() if k != var_sym}
                        param_ids = {str(p["id"]).strip() for p in filtered_params}

                d["variable"] = var_sym
                if expr_txt and not d.get("parameters"):
                    known = known_builtins | {var_sym} | const_keys
                    syms = [s for s in expr_syms if s not in known and len(s) <= 6][:6]
                    if syms:
                        d["parameters"] = [
                            {"id": s, "label": f"Parameter {s}", "default": 1.0 if s != "c" else 0.0, "min": -5.0, "max": 5.0, "step": 0.1}
                            for s in syms
                        ]
                        d["params"] = {p["id"]: p["default"] for p in d["parameters"]}
        elif cand_type == "math_graph":
            from core.canvas_schema import _SAFE_CONSTS

            if not d.get("expressions") and d.get("expression"):
                d["expressions"] = [{"expr": str(d["expression"]), "label": str(d.get("y_label") or cand.get("title") or "Curve")}]
            if isinstance(d.get("domain"), dict):
                dom = d["domain"]
                if "min" in dom and "x_min" not in d:
                    d["x_min"] = dom["min"]
                if "max" in dom and "x_max" not in d:
                    d["x_max"] = dom["max"]
            if isinstance(d.get("constants"), dict):
                cleaned_consts = {k: v for k, v in d["constants"].items() if str(k).strip().lower() not in _SAFE_CONSTS}
                d["constants"] = cleaned_consts
        elif cand_type in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "histogram"):
            if not d.get("labels") and isinstance(d.get("categories"), list):
                d["labels"] = d["categories"]
            if not d.get("series") and isinstance(d.get("values"), list):
                d["series"] = [{"name": str(d.get("y_label") or d.get("unit") or cand.get("title") or "Values"), "values": d["values"]}]
        elif cand_type == "scatter_plot":
            if not d.get("series") and isinstance(d.get("points"), list):
                d["series"] = [{"name": str(cand.get("title") or "Data"), "values": d["points"]}]
        elif cand_type == "flowchart":
            if (not d.get("nodes")) and isinstance(d.get("mermaid"), str):
                parsed_fc = parse_mermaid_to_flowchart_spec(d["mermaid"])
                if parsed_fc and isinstance(parsed_fc.get("data"), dict):
                    d = parsed_fc["data"]
        cand["data"] = d
        return cand

    @staticmethod
    def _component_matches_contract(comp: dict[str, Any], contract: TaskContract) -> tuple[bool, str]:
        """Check whether a structurally valid component matches at least one required visual deliverable or contract constraints."""
        req_vis = [d for d in (contract.deliverables or []) if d.required and d.type in VISUAL_DELIVERABLE_TYPES]
        if not req_vis:
            primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
            return verify_visual_contract_alignment(comp, primary_dv, contract)
        last_err = ""
        for dv in req_vis:
            ok, reason = verify_visual_contract_alignment(comp, dv, contract)
            if ok:
                return True, "OK"
            if reason:
                last_err = reason
        return False, last_err or "Component does not satisfy requested visualization contract."

    def _recover_visual_deliverables(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        raw_candidates: list[dict[str, Any]],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> None:
        """
        Bounded two-step component recovery:
          1. Normalize incomplete fields / defaults deterministically and re-validate + verify alignment.
          2. Run at most 1 shared structured JSON repair synthesis via local model (`ctx.visual_repairs_used < 1`)
             strictly constrained to the requested visualization contract schema.
        Never substitutes an unrelated chart family or fakes passing components.
        """
        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if ctx.components and not missing:
            return

        # Pass A: Deterministic normalization of malformed raw candidates (must satisfy contract alignment too!)
        for rc in raw_candidates[:6]:
            if not isinstance(rc, dict):
                continue
            cand = self._normalize_visual_candidate(rc)
            ok_r, clean_r, _ = validate_visual_component(cand)
            if ok_r:
                ok_a, _ = self._component_matches_contract(clean_r, contract)
                if ok_a:
                    self._attach_and_emit_component(ctx, clean_r, msg_id, emit)

        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if ctx.components and not missing:
            self._push_activity(ctx, emit, "Recovered incomplete visual schema deterministically", "completed")
            return

        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if (ctx.components and not missing) or ctx.cancel_event.is_set() or ctx.visual_repairs_used >= 1:
            return

        # Pass B: Shared single bounded JSON schema repair attempt via local LLM
        ctx.visual_repairs_used += 1
        self._push_activity(ctx, emit, f"Repairing missing deliverable(s): {', '.join(missing or ['visual'])}...", "running")
        from models.base_client import parse_llm_json_response

        ctx.inference_calls += 1
        resolved_subject = (
            getattr(contract, "resolved_context_topic", "")
            or getattr(contract, "topic", "")
            or command
        )
        last_vis_err = next(
            (str(s.get("error") or "") for s in reversed(step_records) if s.get("error")),
            "",
        )
        last_draft_str = json.dumps(raw_candidates[-1], default=str)[:900] if raw_candidates else ""
        schema_lines = self._schema_snippets_for_contract(contract)
        rep_schema = "\n".join(schema_lines)
        primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
        vis_meta = getattr(contract, "visualization", {}) or {}
        eq_or_data = (primary_dv.equation_or_dataset if primary_dv and primary_dv.equation_or_dataset != "" else "") or vis_meta.get("equation_or_dataset")
        exact_req = (primary_dv.exact_component_type if primary_dv else "") or str(vis_meta.get("exact_component_type") or "")
        family_req = (primary_dv.visualization_family if primary_dv else "") or str(vis_meta.get("family") or "")

        is_math_schema = any(s for s in schema_lines if "function_explorer" in s or "math_graph" in s)
        math_err_hint = (
            "Fix cleanly: express y_label ONLY in terms of the horizontal x_label input symbol `variable` "
            "(NEVER put the dependent y-axis symbol inside `expression` or `derived_values`, and NEVER list `variable` in `parameters`).\n"
            if is_math_schema else
            "Fix cleanly: strictly follow the exact requested component type, categories, values, labels, and structure above.\n"
        )
        repair_prompt = (
            f"USER REQUEST: {command}\n"
            f"RESOLVED SUBJECT: {resolved_subject}\n"
            f"MISSING DELIVERABLES: {missing or [d.type for d in contract.deliverables]}\n"
            + (f"REQUIRED COMPONENT TYPE: {exact_req}\n" if exact_req else "")
            + (f"VISUALIZATION FAMILY: {family_req}\n" if family_req else "")
            + (f"SUPPLIED EQUATION / DATA TO PRESERVE: {json.dumps(eq_or_data, ensure_ascii=False)[:500]}\n" if eq_or_data else "")
            + (f"PREVIOUS DRAFT: {last_draft_str}\n" if last_draft_str else "")
            + (f"PREVIOUS VALIDATION ERROR: {last_vis_err}\n{math_err_hint}" if last_vis_err else "")
            + 'Return ONLY a JSON object matching {"version": 1, "blocks": [ ... ]}.\n'
            "Allowed schema for this repair:\n"
            + rep_schema
        )
        rep = self.inference.generate_json(
            prompt=repair_prompt,
            system_prompt="Return strict schema-valid ARIA Canvas JSON blocks only.",
            cancel_event=ctx.cancel_event,
        )
        jr = parse_llm_json_response(rep)
        ctx.total_tokens += jr.tokens_used
        parsed = jr.parsed if isinstance(jr.parsed, dict) else None
        added_rep = False
        errs_rep: list[str] = []
        valid_blk: list[dict[str, Any]] = []
        if parsed:
            raw_rep_blocks = (
                parsed.get("blocks")
                if isinstance(parsed.get("blocks"), list)
                else ([parsed] if parsed.get("type") else [])
            )
            for rb in raw_rep_blocks[:4]:
                if not isinstance(rb, dict):
                    continue
                ok_r, clean_r, err_r = validate_visual_component(rb)
                if not ok_r:
                    norm_rb = self._normalize_visual_candidate(rb)
                    ok_r, clean_r, err_r = validate_visual_component(norm_rb)
                if ok_r:
                    ok_a, err_a = self._component_matches_contract(clean_r, contract)
                    if ok_a:
                        if self._attach_and_emit_component(ctx, clean_r, msg_id, emit):
                            added_rep = True
                            valid_blk.append(clean_r)
                    elif err_a:
                        errs_rep.append(err_a)
                elif err_r:
                    errs_rep.append(str(err_r))
        step_records.append({
            "step_number": len(step_records) + 1,
            "tool_name": "visualizer_recovery",
            "params": {"missing": missing},
            "success": added_rep,
            "output": f"Recovered {len(valid_blk) if added_rep else 0} valid component(s)" if added_rep else "",
            "error": "" if added_rep else ("; ".join(errs_rep) or jr.error or "Recovery synthesis produced no valid aligned component."),
            "duration_ms": 0,
            "data": {},
            "verified": added_rep,
        })

    def _execute_visual_response_pipeline(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        combined_context: str,
        emit: Callable[[dict[str, Any]], None],
        history_messages: list[dict[str, str]] | None = None,
    ) -> ExecutionResult:
        """Execute first-class visualization via `visualizer` tool + grounded educational explanation."""
        t0 = ctx.started_at
        msg_id = f"msg-{ctx.task_id}"
        step_records: list[dict[str, Any]] = []
        raw_candidates: list[dict[str, Any]] = []
        subj = contract.topic or contract.resolved_context_topic or "visualization"
        primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
        vis_meta = getattr(contract, "visualization", {}) or {}
        provenance = (primary_dv.source_provenance if primary_dv else "") or str(vis_meta.get("source_provenance") or "")
        # Ordered empirical source resolution:
        # inline dataset -> attached tabular/doc context -> local Knowledge Vault -> qualified historical reference -> unavailable_offline
        vault_snippets: list[str] = []
        req_terms = {
            t.lower()
            for t in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", f"{subj} {command}")
            if t.lower() not in {
                "plot", "chart", "graph", "draw", "show", "create", "make", "recent",
                "latest", "current", "data", "with", "from", "the", "and", "for", "visual",
            }
        }
        needs_empirical_numbers = (
            (primary_dv.visualization_family if primary_dv else "")
            in (
                VisualizationFamily.CATEGORICAL_COMPARISON,
                VisualizationFamily.TIME_SERIES,
                VisualizationFamily.PROPORTIONAL_BREAKDOWN,
                VisualizationFamily.CORRELATION_SCATTER,
                VisualizationFamily.FREQUENCY_DISTRIBUTION,
            )
            or (primary_dv is not None and primary_dv.type == DeliverableType.DATA_CHART)
        )
        if provenance in ("reference_or_vault", "model_estimated_historical", "unavailable_offline") and not contract.canvas_hint:
            try:
                fts_hits = db.search_vault_fts(f"{subj} {command}"[:120], limit=6)
                vdocs = db.get_vault_docs_by_ids([h["id"] for h in fts_hits if h.get("id")]) if fts_hits else []
                for vr in vdocs:
                    vtxt = str(vr.get("content") or "")
                    vlow = f"{vr.get('file_name', '')} {vtxt}".lower()
                    matched_terms = sum(1 for t in req_terms if t in vlow)
                    has_nums = len(re.findall(r"\b\d+(?:\.\d+)?%?", vtxt)) >= 2
                    min_match = min(2, max(1, len(req_terms)))
                    if matched_terms >= min_match and (not needs_empirical_numbers or has_nums):
                        vault_snippets.append(f"[Vault Citation: {vr['file_name']} (p.{vr['page_num']}) | {vr['file_path']}]\n{vtxt[:900]}")
                        contract.sources.append({
                            "kind": "vault_doc",
                            "name": vr["file_name"],
                            "path": vr["file_path"],
                            "page": vr["page_num"],
                            "status": "vault",
                            "role": "input_source",
                        })
                if vault_snippets:
                    provenance = "vault_grounded"
                    combined_context = (combined_context + "\n\n" + "\n\n".join(vault_snippets)).strip()
            except Exception:
                pass
        if provenance in ("reference_or_vault", "model_estimated_historical"):
            provenance = "model_estimated_historical"
            if not any(s.get("kind") == "model_estimated_historical" for s in (contract.sources or [])):
                contract.sources.append({
                    "kind": "model_estimated_historical",
                    "name": "Model-estimated historical reference",
                    "status": "historical_reference",
                    "role": "read_only",
                    "note": "Historical figures estimated by local model (verify for real-time updates).",
                })
        if primary_dv is not None and provenance:
            primary_dv.source_provenance = provenance
        if isinstance(contract.visualization, dict) and provenance:
            contract.visualization["source_provenance"] = provenance

        has_context_numbers = bool(primary_dv and primary_dv.equation_or_dataset) or bool(vault_snippets)
        if not has_context_numbers and combined_context:
            for blk in re.split(r"\n(?=\[(?:ATTACHED\s+DOCUMENT|ATTACHED\s+FILE|USER-SELECTED|Vault\s+Citation))", combined_context, flags=re.I):
                if re.match(r"^\[(?:ATTACHED\s+DOCUMENT|ATTACHED\s+FILE|USER-SELECTED)", blk, re.I):
                    has_nums = len(re.findall(r"\b\d+(?:\.\d+)?", blk)) >= 2
                    has_term = (not req_terms) or any(t in blk.lower() for t in req_terms)
                    if has_nums and (not needs_empirical_numbers or has_term):
                        has_context_numbers = True
                        break
        offline_data_missing = bool(
            not contract.canvas_hint
            and provenance == "unavailable_offline"
            and not has_context_numbers
        )

        if offline_data_missing:
            self._push_activity(ctx, emit, f"Empirical data for {subj} unavailable offline", "completed")
            step_records.append({
                "step_number": 1,
                "tool_name": "visualizer",
                "params": {"action": "check_data_provenance", "subject": subj},
                "success": False,
                "output": "",
                "error": "Empirical real-world statistics are unavailable offline and no supplied dataset was provided.",
                "duration_ms": 0,
                "data": {"provenance": provenance},
                "verified": False,
            })
        else:
            self._push_activity(ctx, emit, f"Preparing {subj} visualization...", "running")
            emit({"type": "task_stage", "stage": "visualizing", "message": f"Synthesizing {subj} visual..."})

            # Phase 1: Produce validated Canvas component(s) via VisualizationTool
            if contract.canvas_hint:
                hint_comps = [
                    dict(c) for c in (contract.canvas_hint.get("components") or []) if isinstance(c, dict)
                ]
                if not hint_comps and isinstance(contract.canvas_hint.get("component"), dict):
                    hint_comps = [dict(contract.canvas_hint["component"])]
                for s_idx, raw_comp in enumerate(hint_comps, 1):
                    raw_candidates.append(raw_comp)
                    st = time.perf_counter()
                    t_res: ToolResult = self.tools.execute("visualizer", {"action": "validate_component", "component": raw_comp})
                    dur_ms = int((time.perf_counter() - st) * 1000)
                    emitted_hint = False
                    step_err = t_res.error or ""
                    step_ok = t_res.success
                    if t_res.success:
                        comps = (t_res.data or {}).get("components") or ([t_res.data["component"]] if (t_res.data or {}).get("component") else [])
                        for comp in comps:
                            ok_a, err_a = self._component_matches_contract(comp, contract)
                            if not ok_a:
                                step_ok = False
                                step_err = err_a
                                continue
                            if self._attach_and_emit_component(ctx, comp, msg_id, emit):
                                emitted_hint = True
                    step_records.append({
                        "step_number": s_idx,
                        "tool_name": "visualizer",
                        "params": {"action": "validate_component", "type": raw_comp.get("type"), "title": raw_comp.get("title")},
                        "success": bool(step_ok and emitted_hint),
                        "output": (t_res.output or "") if step_ok else "",
                        "error": step_err,
                        "duration_ms": dur_ms,
                        "data": t_res.data or {},
                        "verified": bool(t_res.verified and step_ok and emitted_hint),
                    })
            else:
                # Genuine AI-directed runtime specification generation + shared single-repair budget
                self._synthesize_visual_via_ai(
                    command=command,
                    contract=contract,
                    subj=subj,
                    combined_context=combined_context,
                    history_messages=history_messages,
                    ctx=ctx,
                    step_records=step_records,
                    raw_candidates=raw_candidates,
                    msg_id=msg_id,
                    emit=emit,
                )

            # Phase 1.5: Bounded validation & recovery before prose generation
            self._recover_visual_deliverables(command, contract, ctx, step_records, raw_candidates, msg_id, emit)

        if not ctx.components and not offline_data_missing:
            self._push_activity(ctx, emit, f"Could not generate {subj} visualization", "failed", "Visualizer produced no valid component")
            vrep = self.verifier.verify_task(
                command, step_records, task_id=ctx.task_id, conversation_id=ctx.conversation_id,
                contract=contract, components=[], final_output="",
            )
            err_msg = (
                "I couldn't render the requested visual component cleanly:\n\n"
                + "\n".join(f"- {f}" for f in (vrep.failures or ["No valid chart/diagram specification could be produced."]))
                + "\n\nPlease refine the expression, numeric values, or diagram structure and try again."
            )
            emit({"type": "verification_result", "verified": False, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status})
            emit({"type": "final_answer", "content": err_msg, "verified": False, "components": [], "activity": list(ctx.activity)})
            return ExecutionResult(
                command=command,
                success=False,
                steps=step_records,
                summary=vrep.summary,
                final_output=err_msg,
                error="; ".join(vrep.failures) or "Visual deliverable missing",
                verification={"verified": False, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status},
                total_duration_ms=int((time.perf_counter() - t0) * 1000),
                timings={"total_ms": int((time.perf_counter() - t0) * 1000), "inference_calls": ctx.inference_calls, "tokens_used": ctx.total_tokens},
                components=[],
                activity=list(ctx.activity),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        missing_vis, has_interactive = self._inspect_visual_deliverables(contract, ctx.components)
        if offline_data_missing:
            missing_vis = []
        elif missing_vis:
            self._push_activity(
                ctx, emit,
                f"Partial visual output (missing: {', '.join(missing_vis)})",
                "failed",
                f"Missing required visual deliverable(s): {missing_vis}",
            )
        elif ctx.components:
            self._push_activity(ctx, emit, f"Rendered {ctx.components[0].get('title') or subj}", "completed")

        # Phase 2: Stream concise or educational explanation anchored to VERIFIED component capabilities
        comp_summary = "; ".join(f"{c.get('type')}: '{c.get('title')}'" for c in ctx.components)
        vis_status = {
            "offline_data_missing": offline_data_missing,
            "interactive_missing": DeliverableType.INTERACTIVE_WIDGET in missing_vis,
            "has_interactive": has_interactive,
            "rendered_types": [normalize_component_type(c.get("type")) for c in ctx.components],
            "reason": f"Missing {missing_vis}" if missing_vis else ("Empirical data unavailable offline" if offline_data_missing else ""),
        }
        sys_prompt = build_chat_system_prompt(contract.response_mode, needs_visual_note=bool(ctx.components or offline_data_missing), contract=contract, visual_status=vis_status)
        ctx_block = f"{combined_context}\n\n" if combined_context else ""
        if contract.resolved_context_topic:
            ctx_block += f"RESOLVED CONTEXT TOPIC: {contract.resolved_context_topic}\n"
        if ctx.components:
            ctx_block += f"ALREADY RENDERED VISUAL IN CHAT ABOVE YOUR ANSWER: {comp_summary}\n"
        elif offline_data_missing:
            ctx_block += (
                "VERIFICATION CONSTRAINT: NO VISUAL WAS RENDERED ABOVE because empirical statistics are unavailable offline "
                "and no local dataset was supplied. Do NOT claim any graph or chart is displayed, and do NOT invent historical numbers.\n"
            )
        if missing_vis:
            ctx_block += (
                f"VERIFICATION CONSTRAINT: Deliverable(s) {missing_vis} FAILED to generate cleanly. "
                "Do NOT claim interactive controls or sliders exist if none are shown above; state clearly what rendered vs what failed.\n"
            )
        elif has_interactive:
            p_names = [
                str(p.get("id") or p.get("label") or "")
                for c in ctx.components
                for p in ((c.get("data") or {}).get("parameters") or [])
                if isinstance(p, dict)
            ]
            if p_names:
                ctx_block += f"VERIFIED INTERACTIVE CONTROLS RENDERED ABOVE: {', '.join(p_names)}\n"
        full_sys_prompt = f"{sys_prompt}\n\n{ctx_block.strip()}".strip()
        phase2_msgs: list[dict[str, Any]] = [
            *[
                {"role": m["role"], "content": m["content"]}
                for m in (history_messages or [])
                if m.get("role") in ("user", "assistant") and m.get("content")
            ],
            {"role": "user", "content": command},
        ]

        emit({"type": "task_stage", "stage": "generating", "message": "Writing explanation for visualization..."})
        emit({"type": "answer_started", "message_id": msg_id, "response_mode": contract.response_mode})

        buf: list[str] = []
        last_flush = time.perf_counter()

        def on_tok(delta: str, count: int) -> None:
            nonlocal last_flush
            buf.append(delta)
            now = time.perf_counter()
            if len(buf) >= 6 or (now - last_flush) >= 0.075:
                chunk = "".join(buf)
                buf.clear()
                last_flush = now
                emit({"type": "answer_delta", "message_id": msg_id, "delta": chunk})

        ctx.inference_calls += 1
        brief_vis = bool(re.search(r"\b(brief|briefly|concise|concisely|short|quick|summary|summarize|in\s+(?:\d+|one|two|three)\s+sentences?)\b", command, re.I))
        p2_max_tokens = 260 if brief_vis else 950
        _p_cfg = self._inference_profile_dict()
        _p2_budget = max(768, int(_p_cfg.get("num_ctx") or 4096) - p2_max_tokens - (len(full_sys_prompt) // 4) - 180)
        trimmed_phase2 = self._trim_messages(phase2_msgs, token_budget=_p2_budget)
        resp = self._call_structured_chat(
            messages=trimmed_phase2,
            system_prompt=full_sys_prompt,
            max_tokens=p2_max_tokens,
            on_token=on_tok,
            cancel_event=ctx.cancel_event,
            ctx=ctx,
        )
        if buf:
            emit({"type": "answer_delta", "message_id": msg_id, "delta": "".join(buf)})
            buf.clear()

        dur = int((time.perf_counter() - t0) * 1000)
        if resp.user_cancelled or ctx.cancel_event.is_set():
            partial_txt = sanitize_model_output(resp.text)
            emit({"type": "answer_completed", "message_id": msg_id, "cancelled": True, "content": partial_txt, "components": list(ctx.components)})
            return ExecutionResult(
                command=command,
                success=False,
                cancelled=True,
                steps=step_records,
                summary="Cancelled by user",
                final_output=partial_txt or "Response stopped by user.",
                error="Cancelled by user",
                total_duration_ms=dur,
                components=list(ctx.components),
                activity=list(ctx.activity),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        if not resp.success:
            if ctx.components:
                ans = f"Rendered **{ctx.components[0].get('title') or subj}** directly above. *(Note: summary text paused — {resp.error or 'model unavailable'}.)*"
            else:
                ans = f"Could not generate explanation for **{subj}** — {resp.error or 'model unavailable'}."
        else:
            ans = sanitize_model_output(resp.text)
            if not contract.code_requested:
                ans = self._strip_unrequested_plotting_code(ans)
            if (not ans or len(ans.strip()) < 25) and ctx.components:
                ans = (
                    f"Displayed interactive **{ctx.components[0].get('title') or subj}** above. Use the parameter sliders or Reset control directly on the graph."
                    if has_interactive
                    else f"Displayed **{ctx.components[0].get('title') or subj}** above. Use the legend toggles, hover inspection, or export buttons directly on the chart."
                )

        vrep = self.verifier.verify_task(
            command,
            step_records,
            task_id=ctx.task_id,
            conversation_id=ctx.conversation_id,
            contract=contract,
            components=list(ctx.components),
            final_output=ans,
        )
        if not vrep.verified:
            # Never claim interactive sliders/controls or rendered visuals succeeded if verification failed or data was unavailable
            false_claim_re = re.compile(
                r"[^.!?\n]*(?:\b(?:use|adjust|drag|move|try|manipulate)\s+(?:the\s+)?(?:interactive\s+)?(?:sliders?|controls?|handles?|knobs?)\b|"
                r"\b(?:interactive\s+(?:graph|chart|widget)|chart\s+above|graph\s+above|visual\s+above)\s+(?:above|has\s+been\s+rendered|is\s+shown|is\s+displayed)\b)[^.!?\n]*[.!?]?",
                re.IGNORECASE,
            )
            cleaned_ans = false_claim_re.sub("", ans).strip()
            status_lbl = "Offline Data Unavailable" if offline_data_missing else f"Verification Incomplete ({vrep.overall_status})"
            fail_banner = f"> **{status_lbl}:** {'; '.join(vrep.failures) or vrep.summary}"
            ans = f"{fail_banner}\n\n{cleaned_ans}".strip()

        emit({"type": "verification_result", "verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status, "verified_basis": vrep.verified_basis, "delivery_stage": vrep.delivery_stage})
        emit({"type": "answer_completed", "message_id": msg_id, "content": ans, "components": list(ctx.components)})
        emit({"type": "final_answer", "content": ans, "verified": vrep.verified, "components": list(ctx.components), "activity": list(ctx.activity)})
        return ExecutionResult(
            command=command,
            success=vrep.verified,
            steps=step_records,
            summary=vrep.summary,
            final_output=ans,
            error="" if vrep.verified else ("; ".join(vrep.failures) or "Deliverable verification failed"),
            verification={"verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status, "verified_basis": vrep.verified_basis, "delivery_stage": vrep.delivery_stage},
            total_duration_ms=dur,
            timings={
                "total_ms": dur,
                "inference_calls": ctx.inference_calls,
                "tokens_used": ctx.total_tokens + int(getattr(resp, "tokens_used", 0) or 0),
                "tokens_per_sec": getattr(resp, "tokens_per_sec", 0.0),
                "ttft_ms": getattr(resp, "ttft_ms", 0),
            },
            components=list(ctx.components),
            activity=list(ctx.activity),
            contract=contract.to_dict(),
            response_mode=contract.response_mode,
        )

    _CHAT_FENCE_SCAN_RE = re.compile(
        r"```(?P<lang>[a-zA-Z0-9_+#-]*)[ \t]*\n(?P<body>[\s\S]*?)```[ \t]*\n?",
        re.IGNORECASE,
    )
    _UNCLOSED_ARIA_CANVAS_RE = re.compile(
        r"(?:^|\n)```aria-canvas[ \t]*\n([\s\S]*)\Z",
        re.IGNORECASE,
    )

    def _process_chat_embedded_visuals(
        self,
        *,
        command: str,
        ans: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> str:
        """
        Parse, validate, semantically align, and (with at most 1 bounded repair) recover
        visual components embedded inside ordinary explanations (`aria-canvas` or supported Mermaid),
        while stripping pseudo-chart fences and preserving all legitimate code blocks.
        """
        from models.base_client import LLMResponse, parse_llm_json_response

        if not ans:
            return ans

        def _parse_fenced_json(txt: str) -> Any:
            res_j = parse_llm_json_response(LLMResponse(text=txt, model="embedded", provider="local", success=True))
            return res_j.parsed if res_j.success else None

        extracted_blocks: list[dict[str, Any]] = []
        raw_candidates: list[dict[str, Any]] = []
        visual_errs: list[str] = []
        attempted_visual = False

        parts: list[str] = []
        last_idx = 0
        for m in self._CHAT_FENCE_SCAN_RE.finditer(ans):
            parts.append(ans[last_idx:m.start()])
            last_idx = m.end()
            full_fence = m.group(0)
            lang = (m.group("lang") or "").strip().lower()
            body = m.group("body") or ""

            if lang == "aria-canvas":
                attempted_visual = True
                parsed_obj = _parse_fenced_json(body.strip())
                if isinstance(parsed_obj, dict):
                    if isinstance(parsed_obj.get("blocks"), list):
                        extracted_blocks.extend(b for b in parsed_obj["blocks"] if isinstance(b, dict))
                    elif parsed_obj.get("type"):
                        extracted_blocks.append(parsed_obj)
                    else:
                        visual_errs.append("aria-canvas block lacked a visual 'type'.")
                else:
                    visual_errs.append("Malformed JSON inside aria-canvas fence.")
                parts.append("\n")
                continue

            if not contract.code_requested and lang in ("json", ""):
                parsed_obj = _parse_fenced_json(body.strip())
                if isinstance(parsed_obj, dict):
                    is_aria_blocks = isinstance(parsed_obj.get("blocks"), list) and any(
                        isinstance(b, dict) and normalize_component_type(b.get("type")) in COMPONENT_REGISTRY
                        for b in parsed_obj["blocks"]
                    )
                    is_single_aria = (
                        bool(parsed_obj.get("type"))
                        and normalize_component_type(parsed_obj.get("type")) in COMPONENT_REGISTRY
                        and isinstance(parsed_obj.get("data"), dict)
                    )
                    if is_aria_blocks or is_single_aria:
                        attempted_visual = True
                        if is_aria_blocks:
                            extracted_blocks.extend(b for b in parsed_obj["blocks"] if isinstance(b, dict))
                        else:
                            extracted_blocks.append(parsed_obj)
                        parts.append("\n")
                        continue

            if not contract.code_requested:
                is_pseudo_chart = self._is_structural_pseudo_chart_fence(lang, body)
                if is_pseudo_chart:
                    attempted_visual = True
                    visual_errs.append("Unsupported pseudo-chart Markdown syntax is not rendered as a chart; generate a structured ARIA component.")
                    parts.append("\n")
                    continue

                if lang in ("mermaid", "flowchart"):
                    hdr = ""
                    for ln in body.splitlines():
                        st = ln.strip()
                        if not st or st.startswith("%%") or st.startswith("---"):
                            continue
                        hdr = st
                        break
                    if re.match(r"^(?:flowchart|graph)\b", hdr, re.I):
                        attempted_visual = True
                        spec = parse_mermaid_to_flowchart_spec(body)
                        if spec:
                            extracted_blocks.append({
                                "type": "flowchart",
                                "title": spec.get("title") or contract.topic or "Flowchart",
                                "data": spec,
                            })
                        else:
                            visual_errs.append("Malformed Mermaid flowchart block.")
                        parts.append("\n")
                        continue
                    if re.match(r"^pie\b", hdr, re.I):
                        attempted_visual = True
                        spec = parse_mermaid_pie_spec(body)
                        if spec:
                            extracted_blocks.append({
                                "type": "pie_chart",
                                "title": spec.get("title") or contract.topic or "Distribution",
                                "data": spec,
                            })
                        else:
                            visual_errs.append("Malformed Mermaid pie chart block.")
                        parts.append("\n")
                        continue
                    if re.match(r"^(?:quadrantChart|sankey(?:-beta)?)\b", hdr, re.I):
                        attempted_visual = True
                        visual_errs.append(f"Unsupported Mermaid chart syntax '{hdr.split()[0]}' cannot be rendered as a flowchart.")
                        parts.append("\n")
                        continue
                    # Other Mermaid diagram types (e.g. sequenceDiagram/erDiagram): preserve untouched cleanly

                if lang in ("python", "py", "") and re.search(
                    r"\b(?:import\s+matplotlib|from\s+matplotlib|plt\.(?:plot|show|figure))\b", body, re.I
                ) and (attempted_visual or (contract.visualization or {}).get("necessity") != "none"):
                    attempted_visual = True
                    visual_errs.append("Unrequested Python plotting code stripped in favor of interactive visualization.")
                    parts.append("\n")
                    continue

            parts.append(full_fence)

        parts.append(ans[last_idx:])
        cleaned = "".join(parts)

        # Strip any incomplete trailing ```aria-canvas block cleanly and recover if JSON completed enough
        m_unclosed = self._UNCLOSED_ARIA_CANVAS_RE.search(cleaned)
        if m_unclosed:
            attempted_visual = True
            partial_json = _parse_fenced_json(m_unclosed.group(1).strip())
            if isinstance(partial_json, dict) and partial_json.get("type"):
                extracted_blocks.append(partial_json)
            else:
                visual_errs.append("Incomplete trailing aria-canvas visual block.")
            cleaned = cleaned[:m_unclosed.start()].rstrip()

        if not contract.code_requested:
            cleaned = self._strip_unrequested_plotting_code(cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

        if extracted_blocks:
            errs = self._validate_and_emit_visual_blocks(
                extracted_blocks, ctx, step_records, raw_candidates, msg_id, emit, contract=contract,
            )
            visual_errs.extend(errs)
            if not ctx.components and raw_candidates:
                for rc in raw_candidates[:4]:
                    norm_rc = self._normalize_visual_candidate(rc)
                    errs_norm = self._validate_and_emit_visual_blocks(
                        [norm_rc], ctx, step_records, [], msg_id, emit, contract=contract,
                    )
                    if errs_norm:
                        visual_errs.extend(errs_norm)

        # Single bounded repair ONLY if an embedded visual was attempted/misaligned and failed (never regenerates prose!)
        if (
            not ctx.components
            and not ctx.cancel_event.is_set()
            and ctx.visual_repairs_used < 1
            and not contract.code_requested
            and (attempted_visual or visual_errs)
        ):
            ctx.visual_repairs_used += 1
            subj = contract.topic or contract.resolved_context_topic or "concept"
            self._push_activity(ctx, emit, f"Repairing embedded visual for {subj}...", "running")
            ctx.inference_calls += 1
            schema_lines = self._schema_snippets_for_contract(contract)
            rep_prompt = (
                f"USER QUESTION ({subj}): {command}\n"
                f"REPAIR REASON: {'; '.join(dict.fromkeys(visual_errs)) or 'Embedded visual was invalid or mismatched the concept.'}\n"
                "Rules: Generate ONE structured ARIA Canvas JSON block matching the exact underlying relationship.\n"
                "- If explaining a probability distribution, bell curve, density, or mathematical curve: emit `math_graph` or `interactive_widget` (`function_explorer`), NEVER `flowchart`!\n"
                "- If explaining empirical/illustrative categories: emit `bar_chart` / `line_chart` / `pie_chart` (with illustrative=true unless user provided data).\n"
                "- If explaining sequential steps/algorithms/decision workflow: emit `flowchart` with concise node labels & edges.\n"
                "Return ONLY minified valid JSON: {\"version\":1,\"blocks\":[{...}]}\n"
                + "\n".join(schema_lines[:4])
            )
            rep = self.inference.generate_json(
                prompt=rep_prompt,
                system_prompt="Return ONLY strict valid ARIA Canvas JSON. Zero prose.",
                max_tokens=850,
                cancel_event=ctx.cancel_event,
            )
            jr = parse_llm_json_response(rep)
            ctx.total_tokens += jr.tokens_used
            parsed = jr.parsed if isinstance(jr.parsed, dict) else None
            rep_blocks: list[dict[str, Any]] = []
            if parsed:
                if isinstance(parsed.get("blocks"), list):
                    rep_blocks = [b for b in parsed["blocks"] if isinstance(b, dict)]
                elif parsed.get("type"):
                    rep_blocks = [parsed]
            repaired_ok = False
            for rb in rep_blocks[:2]:
                ok_r, clean_r, _ = validate_visual_component(rb)
                if not ok_r:
                    ok_r, clean_r, _ = validate_visual_component(self._normalize_visual_candidate(rb))
                if ok_r:
                    ok_a, _ = self._component_matches_contract(clean_r, contract)
                    if ok_a and self._attach_and_emit_component(ctx, clean_r, msg_id, emit):
                        repaired_ok = True
                        break
            step_records.append({
                "step_number": len(step_records) + 1,
                "tool_name": "visualizer_recovery",
                "params": {"action": "repair_chat_visual", "subject": subj},
                "success": repaired_ok,
                "output": "Repaired embedded visual component cleanly" if repaired_ok else "",
                "error": "" if repaired_ok else ("; ".join(dict.fromkeys(visual_errs)) or "Embedded visual repair produced no valid aligned component."),
                "duration_ms": 0,
                "data": {},
                "verified": repaired_ok,
            })

        if not ctx.components and attempted_visual:
            false_claim_re = re.compile(
                r"[^.!?\n]*(?:\b(?:interactive\s+(?:graph|chart|widget)|visual\s+(?:above|below)|flowchart\s+below|chart\s+below)\s+(?:shows|illustrates|is\s+shown|is\s+rendered)\b)[^.!?\n]*[.!?]?",
                re.IGNORECASE,
            )
            cleaned = false_claim_re.sub("", cleaned).strip()
            if not cleaned:
                cleaned = "*(Note: the requested visual component could not be rendered cleanly.)*"
            elif "visual" not in cleaned.lower():
                cleaned = f"{cleaned}\n\n*(Note: an interactive visual block was omitted because it did not pass validation.)*"
        return cleaned

    def _execute_streaming_chat_or_canvas(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        combined_context: str,
        emit: Callable[[dict[str, Any]], None],
        history_messages: list[dict[str, str]] | None = None,
    ) -> ExecutionResult:
        t0 = ctx.started_at
        has_canvas = bool(contract.canvas_hint)
        # Keep system prompt 100% static (free of dynamic per-turn session blobs) for KV-cache prefix stability
        sys_prompt = build_chat_system_prompt(contract.response_mode, needs_visual_note=has_canvas, contract=contract)
        chat_msgs: list[dict[str, Any]] = []
        if combined_context:
            chat_msgs.append({"role": "user", "content": f"Reference Session Context:\n{combined_context}", "_truncatable": True})
            chat_msgs.append({"role": "assistant", "content": "Acknowledged.", "_truncatable": True})
        chat_msgs.extend([
            *[
                {"role": m["role"], "content": m["content"], "_truncatable": True}
                for m in (history_messages or [])
                if m.get("role") in ("user", "assistant") and m.get("content")
            ],
            {"role": "user", "content": command, "_protected": True},
        ])
        msg_id = f"msg-{ctx.task_id}"
        step_records: list[dict[str, Any]] = []

        # Validate/prepare visual Canvas component BEFORE or alongside text generation
        if has_canvas:
            raw_comp = dict(contract.canvas_hint.get("component") or {})
            ok_c, clean_comp, err_c = validate_visual_component(raw_comp)
            if ok_c:
                ok_a, err_a = self._component_matches_contract(clean_comp, contract)
                if ok_a:
                    self._attach_and_emit_component(ctx, clean_comp, msg_id, emit)
                else:
                    logger.warning(f"Skipped misaligned visual component: {err_a}", "CANVAS")
            else:
                logger.warning(f"Skipped invalid visual component: {err_c}", "CANVAS")

        emit({"type": "task_stage", "stage": "generating", "message": "Thinking about your request..."})
        emit({"type": "answer_started", "message_id": msg_id, "response_mode": contract.response_mode})

        buf: list[str] = []
        last_flush = time.perf_counter()

        def on_tok(delta: str, count: int) -> None:
            nonlocal last_flush
            buf.append(delta)
            now = time.perf_counter()
            if len(buf) >= 6 or (now - last_flush) >= 0.075:
                chunk = "".join(buf)
                buf.clear()
                last_flush = now
                emit({"type": "answer_delta", "message_id": msg_id, "delta": chunk})

        ctx.inference_calls += 1
        quick_mode = bool((contract.constraints or {}).get("concise_quick_mode"))
        chat_max_tokens = (
            420 if quick_mode
            else (
                2200 if contract.response_mode == ResponseMode.PROGRAMMING
                else (1600 if contract.response_mode in (ResponseMode.DETAILED_EXPLANATION, ResponseMode.TUTORIAL, ResponseMode.COMPARISON) else 1024)
            )
        )
        _c_cfg = self._inference_profile_dict()
        _eff_ctx = max(2048, int(_c_cfg.get("num_ctx") or 4096))
        _sys_toks = max(80, (len(sys_prompt or "") + 3) // 4)
        _min_chat_in = 520 if _eff_ctx <= 2500 else 900
        chat_max_tokens = min(
            chat_max_tokens,
            max(400 if quick_mode else 520, _eff_ctx - _sys_toks - _min_chat_in - 96),
        )
        _chat_budget = max(480, _eff_ctx - chat_max_tokens - _sys_toks - 96)
        trimmed_chat_msgs = self._trim_messages(chat_msgs, token_budget=_chat_budget)
        resp = self._call_structured_chat(
            messages=trimmed_chat_msgs,
            system_prompt=sys_prompt,
            max_tokens=chat_max_tokens,
            on_token=on_tok,
            cancel_event=ctx.cancel_event,
            ctx=ctx,
        )
        if buf:
            emit({"type": "answer_delta", "message_id": msg_id, "delta": "".join(buf)})
            buf.clear()

        dur = int((time.perf_counter() - t0) * 1000)
        if resp.user_cancelled or ctx.cancel_event.is_set():
            partial_txt = resp.text.strip()
            emit({"type": "answer_completed", "message_id": msg_id, "cancelled": True, "content": partial_txt})
            return ExecutionResult(
                command=command,
                success=False,
                cancelled=True,
                summary="Cancelled by user",
                final_output=partial_txt or "Response stopped by user.",
                error="Cancelled by user",
                total_duration_ms=dur,
                components=list(ctx.components),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )
        if not resp.success:
            msg = _friendly_error_summary(resp.error or "Inference error")
            fail_cat = self._classify_llm_failure(resp) or FailureCategory.MODEL_INFERENCE
            partial_txt = sanitize_model_output(resp.text or "")
            out_txt = f"{partial_txt}\n\n> **Error Notice:** {msg}".strip() if partial_txt else msg
            v_dict = {
                "verified": False,
                "summary": msg,
                "checks": [],
                "outcomes": [],
                "overall_status": "failed",
                "verified_basis": "none",
                "delivery_stage": "generation",
                "failure_category": fail_cat,
                "trace_id": ctx.task_id,
            }
            emit({"type": "answer_completed", "message_id": msg_id, "content": out_txt, "components": list(ctx.components)})
            emit({"type": "verification_result", **v_dict})
            emit({"type": "final_answer", "content": out_txt, "verified": False, "verification": v_dict, "components": list(ctx.components)})
            return ExecutionResult(
                command=command,
                success=False,
                partial_success=bool(partial_txt),
                summary=msg,
                final_output=out_txt,
                error=resp.error or "Inference error",
                verification=v_dict,
                total_duration_ms=dur,
                components=list(ctx.components),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        ans = sanitize_model_output(resp.text)
        was_truncated = bool(getattr(resp, "truncated", False) or getattr(resp, "done_reason", "") == "length")
        if was_truncated and ans and "token limit" not in ans.lower():
            ans = (
                f"{ans}\n\n> **Response Length Notice:** Generation reached the local token limit "
                f"and may be incomplete. Ask me to continue if you want the remaining details."
            ).strip()
        ans = self._process_chat_embedded_visuals(
            command=command,
            ans=ans,
            contract=contract,
            ctx=ctx,
            step_records=step_records,
            msg_id=msg_id,
            emit=emit,
        )
        vrep = self.verifier.verify_task(
            command,
            step_records,
            task_id=ctx.task_id,
            conversation_id=ctx.conversation_id,
            contract=contract,
            components=list(ctx.components),
            final_output=ans,
        )
        ok_final = bool(ans) and ans.lower() not in ("assistant", "user", "system", "model") and vrep.verified and not was_truncated
        v_dict = {
            "verified": ok_final,
            "summary": vrep.summary,
            "checks": vrep.checks,
            "outcomes": vrep.outcomes,
            "overall_status": "partial" if was_truncated and ans else vrep.overall_status,
            "verified_basis": vrep.verified_basis,
            "delivery_stage": vrep.delivery_stage,
            "truncated": was_truncated,
            "done_reason": getattr(resp, "done_reason", ""),
            "failure_category": FailureCategory.GENERATION_TRUNCATED if was_truncated else ("" if ok_final else FailureCategory.VERIFY),
            "trace_id": ctx.task_id,
        }
        emit({"type": "verification_result", **v_dict})
        if ok_final and ctx.conversation_id and hasattr(db, "update_conversation_rolling_state"):
            try:
                db.update_conversation_rolling_state(ctx.conversation_id, {
                    "active_topic": contract.topic or contract.subject or "",
                    "last_response_mode": contract.response_mode,
                    "recent_artifacts": [
                        {"name": c.get("title") or c.get("type") or "", "type": c.get("type") or ""}
                        for c in (ctx.components or [])[:3] if isinstance(c, dict)
                    ],
                })
            except Exception:
                pass
        emit({"type": "answer_completed", "message_id": msg_id, "content": ans, "components": list(ctx.components)})
        emit({"type": "final_answer", "content": ans, "verified": ok_final, "verification": v_dict, "components": list(ctx.components)})
        return ExecutionResult(
            command=command,
            success=ok_final,
            partial_success=bool(was_truncated and ans),
            steps=step_records,
            summary=vrep.summary if not ok_final else "Responded via local model.",
            final_output=ans,
            error="" if ok_final else ("; ".join(vrep.failures) or ("Response reached local output token limit" if was_truncated else "Response contract verification incomplete")),
            verification=v_dict,
            total_duration_ms=dur,
            timings={
                "total_ms": dur,
                "inference_calls": ctx.inference_calls,
                "tokens_used": resp.tokens_used,
                "prompt_tokens": int(getattr(resp, "prompt_tokens", 0) or 0),
                "completion_tokens": int(getattr(resp, "completion_tokens", 0) or resp.tokens_used),
                "prompt_eval_ms": int(getattr(resp, "prompt_eval_ms", 0) or 0),
                "tokens_per_sec": resp.tokens_per_sec,
                "truncated": was_truncated,
                "done_reason": getattr(resp, "done_reason", ""),
            },
            components=list(ctx.components),
            activity=list(ctx.activity),
            contract=contract.to_dict(),
            response_mode=contract.response_mode,
        )

    # ── Direct Objective-Driven Media Playback Pipeline ───────────────────────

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

        # Map requested application to Playwright channel safely
        browser_ch = "chrome" if "chrome" in app_req.lower() else ("msedge" if "edge" in app_req.lower() else "chrome")
        # Default visible Chromium when user explicitly launches a browser for media playback
        use_headless = False if browser_headless is None else bool(browser_headless)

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
                {"action": "navigate", "url": target_url, "headless": use_headless, "browser_channel": browser_ch},
            )
            if not r1.success or ctx.cancel_event.is_set():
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
                    "headless": use_headless,
                    "browser_channel": browser_ch,
                },
            )
            # Dependency gate: do NOT run downstream media_control if channel/video selection failed
            if not r2.success or ctx.cancel_event.is_set():
                return self._finalize_media_outcome(command, ctx, contract, step_records, emit)

        if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
            return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)

        # Step 3: Start / pause / resume & empirically verify active playback
        if action in ("play", "pause", "resume"):
            r3 = _exec_browser_step(
                len(step_records) + 1,
                "Verified active playback" if action in ("play", "resume") else "Paused media playback",
                {"action": "media_control", "media_action": action, "expected_channel": channel},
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
            final_msg = (
                f"Started and verified playback of **{title_txt}**"
                + (f" from **{ch_txt}**" if ch_txt else "")
                + (f" in {contract.application}." if contract.application else ".")
            )
            if d_last.get("current_time_t2") is not None:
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

    # ── Fast Single-Call Document Pipeline ────────────────────────────────────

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
        plan_steps = [
            {"step": 1, "title": f"Prepare structured {spec.style} content on {spec.topic[:45]}", "tool": "content_generator"},
            {"step": 2, "title": f"Render and format {spec.doc_type.upper()} document", "tool": "office_suite"},
            {"step": 3, "title": "Reopen and verify file contents on disk", "tool": "verifier"},
        ]
        if spec.open_app and not spec.edit_active_word:
            plan_steps.append({"step": 4, "title": f"Open document in {spec.doc_type.upper()} viewer", "tool": "office_suite"})

        emit({"type": "plan_ready", "steps": plan_steps})

        if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
            return self._finalize_result(command, ctx, [], "", cancelled=True, emit=emit)

        # Step 1: Content generation (1 inference call, bounded retries inside ContentGeneratorTool)
        self._push_activity(ctx, emit, f"Generating {spec.style} on {spec.topic[:40]}", "running")
        emit({"type": "task_stage", "stage": "generating", "message": f"Preparing detailed {spec.style} on {spec.topic[:45]}..."})
        cg_params: dict[str, Any] = {
            "topic": spec.topic,
            "style": spec.style,
            "length": spec.length,
            "_cancel_event": ctx.cancel_event,
            "_pause_event": ctx.pause_event,
            "_context_note": context_note[:1200],
            "_progress_callback": lambda msg: emit({"type": "step_progress", "tool": "content_generator", "message": msg}),
        }
        emit({"type": "tool_call", "step": 1, "tool": "content_generator", "params": {"topic": spec.topic, "style": spec.style, "length": spec.length}})
        st1 = time.perf_counter()
        cg_res: ToolResult = self.tools.execute("content_generator", cg_params)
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

        # Step 2: Deterministic document construction
        self._push_activity(ctx, emit, "Content generated & validated", "completed")
        self._push_activity(ctx, emit, f"Building {spec.doc_type.upper()} document", "running")
        emit({"type": "task_stage", "stage": "rendering", "message": f"Creating and formatting the {spec.doc_type.upper()} document..."})
        title_clean = str((cg_res.data or {}).get("title") or spec.topic.title()).strip()
        ext = f".{spec.doc_type}"
        if spec.filename_hint:
            filename = spec.filename_hint
            if not filename.lower().endswith(ext):
                filename += ext
        else:
            smart = generate_smart_filename(topic=spec.topic, title=title_clean, doc_type=spec.doc_type, style=spec.style)
            cand_path = DOCUMENTS_DIR / smart
            if cand_path.exists():
                stem = cand_path.stem
                for idx in range(2, 50):
                    alt = DOCUMENTS_DIR / f"{stem}_v{idx}{ext}"
                    if not alt.exists():
                        smart = alt.name
                        break
            filename = smart

        off_params: dict[str, Any] = {
            "doc_type": spec.doc_type,
            "filename": filename,
            "title": title_clean,
            "content": cg_res.output,
            "open_app": spec.open_app,
            "mode": "edit_active_word" if spec.edit_active_word else "create",
        }
        wants_vis = bool(
            getattr(spec, "wants_visuals", False)
            or (ctx.contract and ctx.contract.constraints.get("wants_visuals"))
        )
        emb_comps: list[dict[str, Any]] = []
        emb_images: list[dict[str, str]] = []
        if wants_vis and spec.doc_type in ("docx", "pdf", "pptx") and not spec.edit_active_word:
            emb_comps = self._build_inline_visuals_for_document(command, spec, cg_res.output or "")
            if emb_comps:
                emb_images = self._render_components_to_temp_images(
                    emb_comps,
                    theme="dark" if spec.doc_type == "pptx" else "light",
                )
                if emb_images:
                    off_params["images"] = emb_images
                    for c_emb in emb_comps:
                        ctx.visual_components.append(c_emb)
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
        fpath = (off_res.data or {}).get("file_path", "")
        wc = (off_res.data or {}).get("word_count", 0)
        hc = (off_res.data or {}).get("section_count", 0)
        opened = bool((off_res.data or {}).get("app_opened"))
        final_msg = (
            f"Created and verified **{Path(fpath).name if fpath else title_clean}** "
            f"({wc} words, {hc} sections)."
            + (" Opened in Microsoft Word." if (opened and spec.doc_type == "docx") else (" Opened in your default viewer." if opened else ""))
            + (f"\n\nSaved to `{fpath}`" if fpath else "")
        )
        timings = {
            **cg_timings,
            "render_ms": dur2,
            "total_ms": int((time.perf_counter() - t0) * 1000),
            "inference_calls": ctx.inference_calls,
            "tokens_used": ctx.total_tokens,
        }
        return self._finalize_result(command, ctx, steps, final_msg, emit=emit, timings=timings)

    # ── Direct Follow-Up Pipelines & Procedural Routine Memory ────────────────

    def _build_inline_visuals_for_document(
        self,
        command: str,
        spec: DocumentRequestSpec,
        doc_markdown: str,
    ) -> list[dict[str, Any]]:
        """Synthesize verified Canvas diagrams/charts strictly relevant to document topic."""
        from core.canvas_schema import (
            COMPONENT_SCHEMA_VERSION,
            compute_fourier_series,
            sample_math_graph,
            validate_visual_component,
        )

        candidates: list[dict[str, Any]] = []
        # 1. Reuse any valid fenced mermaid/aria-canvas blocks produced by ContentGeneratorTool
        for lang, blk in re.findall(r"```(mermaid|flowchart|aria-canvas)\s*\n([\s\S]*?)```", doc_markdown or "", re.IGNORECASE):
            low_l = lang.lower()
            if low_l in ("mermaid", "flowchart"):
                fc = parse_mermaid_to_flowchart_spec(blk)
                if fc:
                    candidates.append({
                        "version": COMPONENT_SCHEMA_VERSION,
                        "type": "flowchart",
                        "title": fc.get("title") or spec.topic.title(),
                        "data": fc,
                    })
            else:
                try:
                    parsed = json.loads(blk)
                    if isinstance(parsed, dict):
                        candidates.append(parsed)
                except Exception:
                    pass
            if len(candidates) >= 2:
                break

        # 2. If none present, deterministically synthesize a grounded visual matching topic
        combined_q = f"{command} {spec.topic}".lower()
        if not candidates:
            if re.search(r"\b(?:fourier|square\s+wave|sawtooth|triangle\s+wave|harmonics)\b", combined_q):
                wf = "sawtooth" if "sawtooth" in combined_q else ("triangle" if "triangle" in combined_q else "square")
                f_data = compute_fourier_series(waveform=wf, harmonics=5)
                candidates.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": f"Fourier Series Approximation ({wf.title()} Wave)",
                    "data": {**f_data, "title": f"Fourier Series ({wf.title()} Wave)", "x_label": "x (rad)", "y_label": "f(x)"},
                })
            elif re.search(r"\b(?:normal\s+distribution|gaussian|bell\s+curve|probability\s+density)\b", combined_q):
                mg = sample_math_graph([{"expr": "normpdf(x, 0, 1)", "label": "N(0, 1) PDF"}], x_min=-4.0, x_max=4.0)
                candidates.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": "Standard Normal Distribution N(0, 1)",
                    "data": {**mg, "title": "Standard Normal Distribution", "x_label": "x", "y_label": "f(x)"},
                })
            elif re.search(r"\b(?:sine|cosine|harmonic|oscillat|wave|signal|derivative|calculus|parabola)\b", combined_q):
                expr_specs = [
                    {"expr": "sin(x)", "label": "f(x) = sin(x)"},
                    {"expr": "cos(x)", "label": "f'(x) = cos(x)"},
                ] if "sin" in combined_q or "cosine" in combined_q or "derivative" in combined_q else [
                    {"expr": "exp(-0.35 * x) * sin(2 * x)", "label": "Damped Response"},
                ]
                mg = sample_math_graph(expr_specs, x_min=-6.283, x_max=6.283)
                candidates.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": f"{spec.topic[:50]} — Mathematical Plot",
                    "data": {**mg, "title": spec.topic[:50], "x_label": "x", "y_label": "y"},
                })
            else:
                headings = [
                    re.sub(r"^[#*\d.\s]+", "", h).strip()
                    for h in re.findall(r"^#{1,3}\s+(.+)$", doc_markdown or "", re.MULTILINE)
                ]
                steps_clean = [h[:48] for h in headings if h and h.lower() != spec.topic.lower()][:6]
                if len(steps_clean) >= 2:
                    nodes = [{"id": f"s{i + 1}", "label": lbl, "shape": "rect"} for i, lbl in enumerate(steps_clean)]
                    edges = [{"from": f"s{i + 1}", "to": f"s{i + 2}", "label": ""} for i in range(len(nodes) - 1)]
                    candidates.append({
                        "version": COMPONENT_SCHEMA_VERSION,
                        "type": "flowchart",
                        "title": f"{spec.topic[:48]} — Architecture & Flow",
                        "data": {"direction": "LR" if len(nodes) <= 4 else "TD", "nodes": nodes, "edges": edges},
                    })

        out: list[dict[str, Any]] = []
        for rc in candidates[:2]:
            ok, clean_c, _ = validate_visual_component(rc)
            if ok:
                out.append(clean_c)
        return out

    def _render_components_to_temp_images(
        self,
        components: list[dict[str, Any]],
        *,
        theme: str = "light",
    ) -> list[dict[str, str]]:
        """Render Canvas components into crisp PNG images for embedding in Word/PDF/PPTX."""
        vis = self.tools.get_tool("visualizer")
        if vis is None or not hasattr(vis, "render_component_to_png"):
            return []
        images: list[dict[str, str]] = []
        for comp in (components or [])[:4]:
            if not isinstance(comp, dict):
                continue
            try:
                png_path = vis.render_component_to_png(comp, theme=theme)
                if png_path and Path(png_path).is_file():
                    images.append({
                        "path": str(png_path),
                        "title": str(comp.get("title") or comp.get("type") or "Visual"),
                        "caption": str((comp.get("data") or {}).get("caption") or comp.get("title") or ""),
                    })
            except Exception:
                pass
        return images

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
        ans = f"Exported the prior content to **{smart_name}** (`{off_res.data.get('file_path', smart_name)}`)." if off_res.success else f"Export failed: {off_res.error}"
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
        cg_res: ToolResult = self.tools.execute(
            "content_generator",
            {
                "topic": f"Slide {slide_num} revision for {Path(pptx_path).stem}: {command}",
                "style": "summary",
                "length": "short",
                "_cancel_event": ctx.cancel_event,
            },
        )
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

        lines = [re.sub(r"^[\-\*•#\d.\s]+", "", ln).strip() for ln in (cg_res.output or "").splitlines() if ln.strip()]
        new_title = (lines[0] if lines else f"Slide {slide_num}")[:90]
        new_bullets = [b for b in lines[1:7] if len(b) >= 4] or [command[:120]]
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

    @staticmethod
    def _substitute_routine_params(obj: Any, params: dict[str, str]) -> Any:
        if isinstance(obj, str):
            out = obj
            for k, v in params.items():
                out = out.replace("{" + str(k) + "}", str(v))
            return out
        if isinstance(obj, dict):
            return {k: Orchestrator._substitute_routine_params(v, params) for k, v in obj.items()}
        if isinstance(obj, list):
            return [Orchestrator._substitute_routine_params(x, params) for x in obj]
        return obj

    def _try_execute_procedural_routine(
        self,
        command: str,
        match: dict[str, Any],
        ctx: _ExecutionContext,
        contract: TaskContract,
        rec_engine: RecoveryEngine,
        emit: Callable[[dict[str, Any]], None],
    ) -> tuple[bool, ExecutionResult | None, list[dict[str, Any]]]:
        """Replay a saved verified procedural routine through SecurityEngine and VerificationEngine."""
        wf = match.get("workflow") or {}
        steps = [s for s in (wf.get("steps") or []) if isinstance(s, dict) and s.get("tool_name")]
        if not steps:
            return False, None, []
        bind_params = dict(match.get("params") or {})
        wf_name = str(wf.get("name") or "Saved Routine")
        wf_id = str(wf.get("id") or "")
        emit({"type": "task_stage", "stage": "executing", "message": f"Replaying verified routine: {wf_name} ({len(steps)} steps)..."})
        self._push_activity(ctx, emit, f"Replaying routine '{wf_name}'", "running")

        step_records: list[dict[str, Any]] = []
        for idx, tmpl in enumerate(steps, start=1):
            if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
                return True, self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit), step_records
            t_name = str(tmpl.get("tool_name") or "").strip()
            t_args = self._substitute_routine_params(dict(tmpl.get("params") or {}), bind_params)
            lbl = self._friendly_step_label(t_name, t_args)
            self._push_activity(ctx, emit, lbl, "running")
            actual_tool, t_res, status_code, exec_params, dur_ms = self._execute_validated_tool(
                ctx=ctx,
                step_num=idx,
                tool_name=t_name,
                raw_args=t_args,
                emit=emit,
                iteration=idx,
                rec_engine=rec_engine,
                check_contract=True,
            )
            if status_code == "cancelled":
                return True, self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit), step_records
            if status_code in ("security_blocked", "permission_denied"):
                rec = {"step_number": idx, "tool_name": actual_tool, "params": exec_params, "success": False, "output": "", "error": t_res.error, "duration_ms": dur_ms, "data": t_res.data or {}, "verified": False}
                step_records.append(rec)
                if hasattr(db, "record_routine_run") and wf_id:
                    db.record_routine_run(wf_id, verified_success=False)
                return True, self._finalize_result(command, ctx, step_records, t_res.error, emit=emit, explicit_error=t_res.error), step_records
            rec = {
                "step_number": idx, "tool_name": actual_tool, "params": exec_params,
                "success": t_res.success, "output": t_res.output or "", "error": t_res.error or "",
                "duration_ms": dur_ms, "data": t_res.data or {}, "verified": t_res.verified,
            }
            step_records.append(rec)
            emit({"type": "tool_call", "step": idx, "tool": actual_tool, "params": exec_params, "iteration": idx})
            emit({"type": "tool_result", "step": idx, "tool": actual_tool, "success": t_res.success, "output": (t_res.output or "")[:600], "error": t_res.error or "", "duration_ms": dur_ms, "verified": t_res.verified})
            self._push_activity(ctx, emit, lbl, "completed" if t_res.success else "failed", t_res.error)
            if not t_res.success:
                # Diverged at runtime -> hand off cleanly to autonomous loop from live state
                if hasattr(db, "record_routine_run") and wf_id:
                    db.record_routine_run(wf_id, verified_success=False)
                return False, None, step_records

        ctx.routine_replayed_id = wf_id
        vrep = self.verifier.verify_task(
            command, step_records, task_id=ctx.task_id, conversation_id=ctx.conversation_id, contract=contract, components=list(ctx.components), final_output=""
        )
        if vrep.verified:
            if hasattr(db, "record_routine_run") and wf_id:
                db.record_routine_run(wf_id, verified_success=True)
            self._push_activity(ctx, emit, f"Routine '{wf_name}' completed & verified", "completed")
            last_out = next((s["output"] for s in reversed(step_records) if s.get("output")), f"Completed verified routine '{wf_name}'.")
            return True, self._finalize_result(command, ctx, step_records, last_out, emit=emit, timings={"inference_calls": 0, "routine_replayed": wf_name}), step_records
        return False, None, step_records

    @staticmethod
    def _maybe_learn_procedural_routine(command: str, ctx: _ExecutionContext, step_records: list[dict[str, Any]], overall_ok: bool) -> None:
        """Auto-save reusable multi-step verified operational workflows without storing sensitive values."""
        if not overall_ok or ctx.routine_replayed_id or ctx.paused_for_auth or not hasattr(db, "save_routine"):
            return
        if len(step_records) < 2 or len(step_records) > 8:
            return
        if not all(s.get("success") for s in step_records):
            return
        safe_tools = {"file_manager", "desktop_automation", "office_suite", "code_runner", "browser_control"}
        if any(s.get("tool_name") not in safe_tools for s in step_records):
            return
        # Never persist credential inputs, passwords, or literal messaging steps
        for s in step_records:
            p = s.get("params") or {}
            tname = str(s.get("tool_name") or "")
            act = str(p.get("action") or p.get("operation") or "").lower()
            if act in ("whatsapp_message", "send_whatsapp", "type_password") or "password" in json.dumps(p).lower():
                return
            if tname == "browser_control" and act in ("fill", "press", "click") and any(k in str(p).lower() for k in ("send", "submit", "login", "password")):
                return
        # Must include at least 2 concrete non-trivial actions
        saved_steps = []
        for s in step_records:
            clean_p = {
                k: v for k, v in (s.get("params") or {}).items()
                if not str(k).startswith("_") and (k != "content" or len(str(v)) <= 600)
            }
            saved_steps.append({"tool_name": s.get("tool_name"), "params": clean_p})
        title_src = re.sub(r"\s+", " ", (command or "").strip())
        if len(title_src) < 8:
            return
        r_name = (title_src[:52] + "…") if len(title_src) > 52 else title_src
        try:
            db.save_routine(
                name=r_name,
                description=f"Auto-learned verified {len(saved_steps)}-step routine",
                command_template=title_src[:360],
                steps=saved_steps,
                params_schema=[],
                trigger_pattern=title_src[:360],
                auto_learned=True,
            )
        except Exception:
            pass

    # ── Multi-Step Native Tool Loop ───────────────────────────────────────────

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
                        r"\b(?:cannot\s+(?:access|open|browse|send|control|perform|interact)|don'?t\s+have\s+(?:access|ability|permission)|unable\s+to\s+(?:access|browse|send|open)|as\s+an\s+ai|you\s+can\s+manually|here(?:'s|\s+is)\s+how\s+to)\b",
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

                # Auto-inject full content from content_generator if model omitted/truncated/placeholdered content
                if tool_name == "office_suite" and last_generated_content:
                    cand = str(raw_args.get("content") or "")
                    is_ph, _ = ContentValidator.is_placeholder(cand)
                    gen_wc = len(last_generated_content.split())
                    cand_wc = len(cand.split())
                    if (not cand or is_ph or (gen_wc >= 80 and cand_wc < 40)) and not raw_args.get("rows") and not raw_args.get("slides"):
                        raw_args["content"] = last_generated_content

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

                obs = t_res.output if t_res.success else f"ERROR: {t_res.error}"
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

    @staticmethod
    def _friendly_step_label(tool_name: str, params: dict[str, Any]) -> str:
        if tool_name == "content_generator":
            return f"Preparing {params.get('style', 'structured')} content..."
        if tool_name == "office_suite":
            dt = str(params.get("doc_type", "document")).upper()
            return f"Creating and verifying {dt} file..."
        if tool_name == "code_runner":
            return f"Writing, compiling, and testing {params.get('script_name', 'program')}..."
        if tool_name == "file_manager":
            op = str(params.get("operation", "manage")).replace("_", " ")
            return f"Running file operation ({op})..."
        if tool_name == "browser_control":
            return f"Running web action ({params.get('action', 'browse')})..."
        if tool_name == "visualizer":
            return f"Rendering visualization ({params.get('action', 'plot')})..."
        if tool_name == "desktop_automation":
            return f"Controlling desktop app ({params.get('action', 'action')})..."
        return f"Executing {tool_name}..."

    @staticmethod
    def _build_deterministic_outline(command: str) -> list[dict[str, str]]:
        """Instant 0-LLM preview outline for the Execution Inspector."""
        cmd_l = (command or "").lower()
        steps: list[dict[str, str]] = []
        if any(k in cmd_l for k in ("search", "research", "online", "web")):
            steps.append({"step": len(steps) + 1, "title": "Search and extract relevant web sources", "tool": "browser_control"})
        if any(k in cmd_l for k in ("read ", "pdf", "attached")):
            steps.append({"step": len(steps) + 1, "title": "Read source file contents", "tool": "file_manager"})
        if any(k in cmd_l for k in ("word", ".docx", "pdf", "powerpoint", ".pptx", "notes", "report", "slides")):
            steps.append({"step": len(steps) + 1, "title": "Generate structured content", "tool": "content_generator"})
            steps.append({"step": len(steps) + 1, "title": "Create and verify Office/PDF deliverable", "tool": "office_suite"})
        if any(k in cmd_l for k in ("excel", ".xlsx", "spreadsheet")):
            steps.append({"step": len(steps) + 1, "title": "Create spreadsheet with formulas/charts", "tool": "office_suite"})
        if any(k in cmd_l for k in ("c program", "c++", "python", "compile")):
            steps.append({"step": len(steps) + 1, "title": "Write, compile, and run test cases", "tool": "code_runner"})
        if "organize" in cmd_l:
            steps.append({"step": len(steps) + 1, "title": "Preview file organization plan", "tool": "file_manager"})
            steps.append({"step": len(steps) + 1, "title": "Apply approved moves and verify bytes", "tool": "file_manager"})
        if not steps:
            steps.append({"step": 1, "title": "Execute requested desktop tools", "tool": "orchestrator"})
        return steps

    @staticmethod
    def _compact_tool_history(messages: list[dict[str, Any]], keep_last: int = 2) -> list[dict[str, Any]]:
        """Compress intermediate tool observations older than the last `keep_last` tool messages."""
        if not messages:
            return []
        tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        if len(tool_indices) <= keep_last:
            return [dict(m) for m in messages]
        compact_indices = set(tool_indices[:-keep_last])
        out: list[dict[str, Any]] = []
        for idx, m in enumerate(messages):
            mc = dict(m)
            if idx in compact_indices:
                txt = str(mc.get("content") or "")
                if len(txt) > 220:
                    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                    head = " | ".join(lines[:2])[:180]
                    mc["content"] = f"[Earlier tool observation compressed] {head}"
            out.append(mc)
        return out

    @staticmethod
    def _trim_messages(messages: list[dict[str, Any]], token_budget: int = 3400) -> list[dict[str, Any]]:
        """Token-aware message trimmer preserving system anchors, protected instructions/questions, and tool pairs."""
        if not messages:
            return []

        def _strip_flags(m: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in m.items() if k not in ("_protected", "_truncatable")}

        def _toks(m: dict[str, Any]) -> int:
            return max(8, (len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or "")) + 3) // 4)

        def _safe_clip_content(text: str, max_chars: int, *, preserve_tail: bool = False) -> str:
            if len(text) <= max_chars:
                return text
            if preserve_tail and max_chars >= 360:
                # Preserve top objective/formatting header AND bottom active questions/constraints
                head_chars = max(140, int(max_chars * 0.42))
                tail_chars = max(160, max_chars - head_chars - 44)
                head_sl = text[:head_chars]
                tail_sl = text[-tail_chars:]
                nl_h = head_sl.rfind("\n")
                if nl_h > head_chars // 2:
                    head_sl = head_sl[:nl_h].rstrip()
                nl_t = tail_sl.find("\n")
                if nl_t != -1 and nl_t < len(tail_sl) // 3:
                    tail_sl = tail_sl[nl_t + 1:].lstrip()
                return f"{head_sl}\n[...middle reference context trimmed for token budget...]\n{tail_sl}"
            sl = text[:max_chars]
            if sl.count("$$") % 2 == 1:
                idx = sl.rfind("$$")
                if idx > max_chars // 3:
                    return sl[:idx].rstrip() + "\n[...]"
            if sl.count("```") % 2 == 1:
                idx = sl.rfind("```")
                if idx > max_chars // 3:
                    return sl[:idx].rstrip() + "\n[...]"
            nl = sl.rfind("\n")
            if nl > max_chars // 2:
                return sl[:nl].rstrip() + "\n[...]"
            return sl.rstrip() + "..."

        budget = max(320, int(token_budget or 3400))
        if sum(_toks(m) for m in messages) <= budget:
            return [_strip_flags(m) for m in messages]

        # Keep explicit leading system prompt(s) if present; otherwise head is empty so latest turns fit cleanly
        head_len = 0
        while head_len < len(messages) and messages[head_len].get("role") == "system":
            head_len += 1
        head = [_strip_flags(m) for m in messages[:head_len]]
        tail = messages[head_len:]
        if not tail and head:
            tail = [dict(messages[head_len - 1])]
            head = head[:-1]

        # Group tool_call assistant turns with their immediate tool result messages so pairs stay intact
        groups: list[list[dict[str, Any]]] = []
        i = 0
        while i < len(tail):
            cur = dict(tail[i])
            if cur.get("role") == "assistant" and cur.get("tool_calls"):
                grp = [cur]
                j = i + 1
                while j < len(tail) and tail[j].get("role") == "tool":
                    grp.append(dict(tail[j]))
                    j += 1
                groups.append(grp)
                i = j
            else:
                groups.append([cur])
                i += 1

        head_toks = sum(_toks(m) for m in head)
        # Drop _truncatable historical turns (oldest first) BEFORE touching protected or latest messages
        total_now = head_toks + sum(_toks(m) for g in groups for m in g)
        if total_now > budget and len(groups) > 1:
            filtered: list[list[dict[str, Any]]] = []
            last_idx = len(groups) - 1
            for idx_g, grp in enumerate(groups):
                is_trunc = idx_g < last_idx and all(bool(m.get("_truncatable")) and not bool(m.get("_protected")) for m in grp)
                if total_now > budget and is_trunc:
                    total_now -= sum(_toks(m) for m in grp)
                    continue
                filtered.append(grp)
            groups = filtered

        # Walk from newest to oldest, always preserving protected / latest group (middle-clipping if needed)
        kept_rev: list[dict[str, Any]] = []
        used = head_toks
        for idx_g, grp in enumerate(reversed(groups)):
            g_toks = sum(_toks(m) for m in grp)
            is_prot = idx_g == 0 or any(bool(m.get("_protected")) for m in grp)
            if is_prot:
                if used + g_toks > budget:
                    avail_toks = max(180, budget - used)
                    max_chars_last = max(600, avail_toks * 3)
                    clipped_grp = []
                    for m in grp:
                        mc = dict(m)
                        if isinstance(mc.get("content"), str) and len(mc["content"]) > max_chars_last:
                            mc["content"] = _safe_clip_content(
                                mc["content"],
                                max_chars_last,
                                preserve_tail=bool(mc.get("_protected")),
                            )
                        clipped_grp.append(_strip_flags(mc))
                    grp = clipped_grp
                    g_toks = sum(_toks(m) for m in grp)
                else:
                    grp = [_strip_flags(m) for m in grp]
                kept_rev = grp + kept_rev
                used += g_toks
                continue
            if used + g_toks > budget:
                break
            kept_rev = [_strip_flags(m) for m in grp] + kept_rev
            used += g_toks

        return head + kept_rev

    @staticmethod
    def _try_parse_json_tool(raw: str) -> dict[str, Any] | None:
        try:
            data = json.loads(raw.strip())
            if isinstance(data, dict) and data.get("tool_name"):
                return {"tool_name": str(data["tool_name"]), "tool_params": data.get("tool_params") or {}}
        except Exception:
            pass
        return None

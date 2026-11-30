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

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from config import DOCUMENTS_DIR, REACT_MAX_CONSECUTIVE_ERRORS, REACT_MAX_ITERATIONS, SCREENSHOT_TEMP_DIR
from core.canvas_schema import (
    get_component_capabilities,
    normalize_component_type,
    parse_mermaid_to_flowchart_spec,
    validate_response_blocks,
    validate_visual_component,
)
from core.content_validator import ContentValidator, sanitize_model_output
from core.contracts import (
    DeliverableType,
    IntentCategory,
    OutcomeStatus,
    ResponseMode,
    TaskContract,
    VISUAL_DELIVERABLE_TYPES,
)
from core.verifier import VerificationEngine, _component_has_valid_payload
from core.intent import (
    DocumentRequestSpec,
    IntentDecision,
    build_task_contract,
    classify_intent,
    detect_document_request,
    detect_domain_ambiguity,
    generate_smart_filename,
    normalize_informal_command,
)
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT, build_chat_system_prompt
from core.recovery import RecoveryEngine, classify_failure
from core.task_manager import TaskState
from core.verifier import VerificationEngine, VerificationReport
from memory.database import db
from memory.logger import logger
from safety.security import PermissionLevel, SecurityEngine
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
    contract: TaskContract | None = None
    components: list[dict[str, Any]] = field(default_factory=list)
    activity: list[dict[str, Any]] = field(default_factory=list)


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
        emit({
            "type": "execution_paused",
            "takeover": ctx.takeover_mode or self._takeover_mode,
            "message": "Manual take-over active — click Resume when ready." if (ctx.takeover_mode or self._takeover_mode) else "Execution paused by user.",
        })
        while ctx.pause_event.is_set():
            if ctx.cancel_event.is_set():
                return False
            time.sleep(0.15)
        ctx.last_progress_at = time.perf_counter()
        emit({"type": "execution_resumed", "message": "Execution resumed."})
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
    def _attachment_context_preview(attachments: list[dict[str, Any]]) -> str:
        """Extract concise text hints from attached files for intent & disambiguation."""
        notes: list[str] = []
        for att in attachments[:4]:
            name = str(att.get("name") or "")
            p = Path(str(att.get("path") or ""))
            notes.append(f"Attachment: {name}")
            if p.exists() and p.is_file() and p.suffix.lower() in (".txt", ".md", ".py", ".c", ".cpp", ".json", ".csv"):
                try:
                    notes.append(p.read_text(encoding="utf-8", errors="replace")[:500])
                except Exception:
                    pass
        return "\n".join(notes)

    def execute_command(
        self,
        command: str,
        task_id: str = "",
        attachments: list[dict[str, Any]] | None = None,
        event_callback: Optional[Callable[[dict[str, Any]], None]] = None,
        conversation_id: str = "",
        cancel_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
        pending_clarification: Optional[dict[str, Any]] = None,
        browser_headless: Optional[bool] = None,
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

        ctx = _ExecutionContext(
            task_id=task_id or f"anon-{int(t0 * 1000)}",
            conversation_id=conversation_id,
            cancel_event=effective_cancel,
            pause_event=effective_pause,
            started_at=t0,
            last_progress_at=t0,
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
            # Handle clarification continuation cleanly if previous turn asked for domain disambiguation
            effective_command = (command or "").strip()
            if pending_clarification and pending_clarification.get("original_command"):
                orig = str(pending_clarification["original_command"]).strip()
                reply_clean = effective_command
                choices = pending_clarification.get("choices") or []
                if reply_clean.isdigit() and 1 <= int(reply_clean) <= len(choices):
                    reply_clean = choices[int(reply_clean) - 1]
                if len(effective_command.split()) <= 8 and not any(v in effective_command.lower() for v in ("cancel", "nevermind", "stop", "new ")):
                    effective_command = f"{orig} (Focus specifically on: {reply_clean})"
                    if not attachments and pending_clarification.get("attachments"):
                        attachments = list(pending_clarification.get("attachments") or [])

            emit({"type": "task_stage", "stage": "understanding", "message": "Understanding your request..."})
            ctx_snippet = db.get_selective_prompt_context(effective_command, conversation_id=conversation_id)
            att_ctx = self._attachment_context_preview(attachments)
            combined_context = "\n\n".join(p for p in (ctx_snippet, att_ctx) if p)

            # Build authoritative TaskContract before any tool selection or planning
            contract = build_task_contract(
                effective_command,
                context_text=combined_context,
                attachments=attachments,
            )
            ctx.contract = contract
            logger.info(f"Contract [{contract.intent}] for: {effective_command[:70]}", "ORCHESTRATOR")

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
                emit({"type": "tool_call", "step": 1, "tool": "desktop_automation", "params": {"action": "open_app", "app_name": app_name}})
                sec = self.security.validate_tool_call("desktop_automation", {"action": "open_app", "app_name": app_name})
                if not sec.allowed:
                    self._push_activity(ctx, emit, f"Blocked launching {app_name}", "failed", sec.reason)
                    return ExecutionResult(command=effective_command, success=False, error=sec.reason, final_output=sec.reason, total_duration_ms=int((time.perf_counter() - t0) * 1000), activity=list(ctx.activity), contract=contract.to_dict())
                res = self.tools.execute("desktop_automation", {"action": "open_app", "app_name": app_name})
                emit({"type": "tool_result", "step": 1, "tool": "desktop_automation", "success": res.success, "output": res.output, "error": res.error})
                self._push_activity(ctx, emit, f"Opened {app_name}" if res.success else f"Could not open {app_name}", "completed" if res.success else "failed")
                step_rec = [{"step_number": 1, "tool_name": "desktop_automation", "params": {"action": "open_app", "app_name": app_name}, "success": res.success, "output": res.output, "error": res.error, "data": res.data, "verified": res.verified}]
                vrep = self.verifier.verify_task(effective_command, step_rec, task_id=task_id, conversation_id=conversation_id, contract=contract)
                emit({"type": "verification_result", "verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status})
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
                    verification={"verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes},
                    total_duration_ms=dur,
                    timings={"total_ms": dur, "inference_calls": 0},
                    activity=list(ctx.activity),
                    contract=contract.to_dict(),
                    response_mode=contract.response_mode,
                )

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
            if contract.fast_path.get("kind") != "direct_document" and (
                contract.intent in (IntentCategory.VISUALIZATION, IntentCategory.INTERACTIVE_EXPLANATION)
                or bool(contract.required_visual_deliverables())
                or bool(contract.canvas_hint)
            ):
                return self._execute_visual_response_pipeline(
                    command=effective_command,
                    contract=contract,
                    ctx=ctx,
                    combined_context=combined_context,
                    emit=emit,
                )

            # ── Pure Streaming Chat / Explanation / Code-Gen ──────────────────
            if not contract.allowed_tools and contract.fast_path.get("kind") != "direct_document":
                return self._execute_streaming_chat_or_canvas(
                    command=effective_command,
                    contract=contract,
                    ctx=ctx,
                    combined_context=combined_context,
                    emit=emit,
                )

            # ── Direct Single-Call Document Creation Pipeline ─────────────────
            doc_spec = detect_document_request(effective_command, has_attachments=bool(attachments))
            if doc_spec is not None:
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
                            "attachments": attachments,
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

            # ── Autonomous Constrained Tool Loop ──────────────────────────────
            return self._run_autonomous_loop(
                command=effective_command,
                ctx=ctx,
                contract=contract,
                attachments=attachments,
                ctx_snippet=combined_context,
                rec_engine=rec_engine,
                emit=emit,
            )
        finally:
            self._cleanup_temp_screenshots()
            with self._ctx_lock:
                self._contexts.pop(ctx.task_id, None)

    @staticmethod
    def _push_activity(ctx: _ExecutionContext, emit: Callable[[dict[str, Any]], None], label: str, status: str = "completed", detail: str = "") -> None:
        item = {"label": label, "status": status, "detail": detail, "timestamp": round(time.time(), 2)}
        if ctx.activity and ctx.activity[-1]["label"] == label and ctx.activity[-1]["status"] == "running":
            ctx.activity[-1] = item
        else:
            ctx.activity.append(item)
        emit({"type": "activity_update", "latest": item, "items": list(ctx.activity)})

    # ── Streaming Chat, Explanation & ARIA Canvas Response Pipeline ───────────

    def _synthesize_adaptive_blocks_via_json(self, command: str, contract: TaskContract, ctx: _ExecutionContext) -> list[dict[str, Any]]:
        """Synthesize Quiz, Flashcards, or Comparison blocks via constrained local JSON inference when tool calls omit nested arrays."""
        if ctx.cancel_event.is_set():
            return []
        deliv_set = {d.type for d in (contract.deliverables or [])}
        schema_hint = ""
        if DeliverableType.QUIZ in deliv_set:
            schema_hint = '{"version":1,"blocks":[{"type":"quiz","title":"Quick Quiz","data":{"title":"Practice Quiz","questions":[{"question":"...?","type":"mcq","options":["A","B","C","D"],"correct_index":0,"explanation":"Why A is right."}]}}]}'
        elif DeliverableType.FLASHCARDS in deliv_set:
            schema_hint = '{"version":1,"blocks":[{"type":"flashcards","title":"Study Flashcards","data":{"title":"Study Deck","cards":[{"front":"Term or Question","back":"Concise explanation","hint":"Quick clue"}]}}]}'
        elif DeliverableType.COMPARISON in deliv_set:
            schema_hint = '{"version":1,"blocks":[{"type":"comparison","title":"Comparison","data":{"title":"Side-by-Side Comparison","summary":"Key architectural differences.","items":[{"title":"Option A","badge":"Approach 1","attributes":{"Strength":"...","Trade-off":"..."},"pros":["..."],"cons":["..."]},{"title":"Option B","badge":"Approach 2","attributes":{"Strength":"...","Trade-off":"..."},"pros":["..."],"cons":["..."]}]}}]}'
        else:
            return []
        try:
            ctx.inference_calls += 1
            jr = self.inference.generate_json(
                prompt=f"Create accurate educational JSON content for the user request.\nRequest: {command}\nExact schema:\n{schema_hint}",
                system_prompt="Return strictly valid compact JSON matching the exact schema. Zero invented URLs.",
                max_tokens=700,
                cancel_event=ctx.cancel_event,
            )
            if jr.success and jr.text:
                parsed = json.loads(jr.text)
                ok_b, valid_b, _ = validate_response_blocks(parsed)
                if ok_b:
                    return valid_b
        except Exception:
            pass
        return []

    def _build_deterministic_flowchart_or_llm(self, topic: str, ctx: _ExecutionContext) -> dict[str, Any]:
        """Build a clean flowchart spec deterministically for classic flows, or via compact JSON."""
        low = (topic or "").lower()
        presets: list[tuple[tuple[str, ...], dict[str, Any]]] = [
            (("insertion sort",), {
                "title": "Insertion Sort Flowchart",
                "direction": "TD",
                "nodes": [
                    {"id": "s", "label": "Start (i = 1 to n-1)", "shape": "pill"},
                    {"id": "k", "label": "key = arr[i], j = i - 1", "shape": "rect"},
                    {"id": "c", "label": "j >= 0 & arr[j] > key?", "shape": "diamond"},
                    {"id": "m", "label": "Shift arr[j+1] = arr[j]; j--", "shape": "rect"},
                    {"id": "p", "label": "Place arr[j+1] = key", "shape": "rect"},
                    {"id": "d", "label": "Sorted Array Ready", "shape": "pill"},
                ],
                "edges": [
                    {"from": "s", "to": "k", "label": "next i"},
                    {"from": "k", "to": "c", "label": ""},
                    {"from": "c", "to": "m", "label": "Yes"},
                    {"from": "m", "to": "c", "label": "loop"},
                    {"from": "c", "to": "p", "label": "No"},
                    {"from": "p", "to": "s", "label": "i++"},
                    {"from": "s", "to": "d", "label": "i == n"},
                ],
            }),
            (("binary search",), {
                "title": "Binary Search Decision Flowchart",
                "direction": "TD",
                "nodes": [
                    {"id": "s", "label": "Start: low = 0, high = n - 1", "shape": "pill"},
                    {"id": "l", "label": "low <= high?", "shape": "diamond"},
                    {"id": "m", "label": "mid = low + (high - low) / 2", "shape": "rect"},
                    {"id": "eq", "label": "arr[mid] == target?", "shape": "diamond"},
                    {"id": "gt", "label": "arr[mid] < target?", "shape": "diamond"},
                    {"id": "r", "label": "low = mid + 1", "shape": "rect"},
                    {"id": "lf", "label": "high = mid - 1", "shape": "rect"},
                    {"id": "fnd", "label": "Return mid", "shape": "pill"},
                    {"id": "nf", "label": "Return -1", "shape": "pill"},
                ],
                "edges": [
                    {"from": "s", "to": "l", "label": ""},
                    {"from": "l", "to": "nf", "label": "No"},
                    {"from": "l", "to": "m", "label": "Yes"},
                    {"from": "m", "to": "eq", "label": ""},
                    {"from": "eq", "to": "fnd", "label": "Yes"},
                    {"from": "eq", "to": "gt", "label": "No"},
                    {"from": "gt", "to": "r", "label": "Yes"},
                    {"from": "gt", "to": "lf", "label": "No"},
                    {"from": "r", "to": "l", "label": ""},
                    {"from": "lf", "to": "l", "label": ""},
                ],
            }),
        ]
        for keys, spec in presets:
            if any(k in low for k in keys):
                return {"version": 1, "type": "flowchart", "title": spec["title"], "data": spec}

        # Try compact structured JSON from inference for novel flowcharts
        try:
            ctx.inference_calls += 1
            jr = self.inference.generate_json(
                prompt=(
                    f"Generate a concise flowchart JSON (5-9 nodes) for: {topic}\n"
                    'Format: {"title":"...","direction":"TD","nodes":[{"id":"n1","label":"Step","shape":"pill|rect|diamond"}],"edges":[{"from":"n1","to":"n2","label":""}]}'
                ),
                system_prompt="Return strictly valid compact JSON with safe short node labels.",
                max_tokens=420,
            )
            if jr.success and jr.text:
                parsed = json.loads(jr.text)
                if isinstance(parsed, dict) and parsed.get("nodes"):
                    return {"version": 1, "type": "flowchart", "title": parsed.get("title") or "Process Flowchart", "data": parsed}
        except Exception:
            pass

        return {
            "version": 1,
            "type": "flowchart",
            "title": "Execution Workflow",
            "data": {
                "direction": "TD",
                "nodes": [
                    {"id": "n1", "label": "Input & Intent", "shape": "pill"},
                    {"id": "n2", "label": "Task Contract", "shape": "rect"},
                    {"id": "n3", "label": "Valid?", "shape": "diamond"},
                    {"id": "n4", "label": "Execute & Verify", "shape": "rect"},
                    {"id": "n5", "label": "Final Response", "shape": "pill"},
                ],
                "edges": [
                    {"from": "n1", "to": "n2", "label": ""},
                    {"from": "n2", "to": "n3", "label": ""},
                    {"from": "n3", "to": "n4", "label": "Yes"},
                    {"from": "n4", "to": "n5", "label": ""},
                ],
            },
        }

    @staticmethod
    def _strip_unrequested_plotting_code(text: str) -> str:
        """Remove unsolicited Python/Matplotlib plotting scripts when only visual rendering was requested."""
        cleaned = re.sub(
            r"(?:^|\n)(?:#{1,4}\s*Python[^\n]*\n+|(?:Here(?:'s| is)\s+(?:a\s+)?Python[^\n]*:\s*\n+))?"
            r"```(?:python|py)?\s*\n[\s\S]*?(?:import\s+matplotlib|from\s+matplotlib|plt\.plot|plt\.show|plt\.figure)[\s\S]*?```(?:\s*\n+)?",
            "\n",
            text or "",
            flags=re.IGNORECASE,
        )
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip()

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
                if not any(dv.type in get_component_capabilities(c) for c in valid_comps):
                    missing.append(dv.type)
        has_interactive = any(
            DeliverableType.INTERACTIVE_WIDGET in get_component_capabilities(c)
            and normalize_component_type(c.get("type")) in ("interactive_widget", "interactive_demo", "interactive_calculator", "quiz", "flashcards")
            for c in valid_comps
        )
        return missing, has_interactive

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
          1. Normalize incomplete fields / defaults deterministically and re-validate.
          2. Run at most 1 structured JSON repair synthesis via local model if still missing.
        Never fakes passing interactive components when validation fails.
        """
        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if ctx.components and not missing:
            return

        # Pass A: Deterministic normalization of malformed raw candidates (e.g. missing domain/parameters)
        for rc in raw_candidates[:4]:
            if not isinstance(rc, dict):
                continue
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
                    d.setdefault("domain", {"min": -10.0, "max": 10.0})
                    d.setdefault("variable", "x")
                    d.setdefault("sample_count", 240)
                    expr_txt = str(d.get("expression") or "").strip()
                    if expr_txt and not d.get("parameters"):
                        from core.canvas_schema import _SAFE_CONSTS, _SAFE_FUNCS
                        toks = re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b", expr_txt)
                        known = _SAFE_FUNCS.keys() | _SAFE_CONSTS.keys() | {"x", "t", "n"}
                        syms = [s for idx, s in enumerate(toks) if s not in known and s not in toks[:idx] and len(s) <= 6][:6]
                        if syms:
                            d["parameters"] = [
                                {"id": s, "label": f"Parameter {s}", "default": 1.0 if s != "c" else 0.0, "min": -5.0, "max": 5.0, "step": 0.1}
                                for s in syms
                            ]
                            d["params"] = {p["id"]: p["default"] for p in d["parameters"]}
            cand["data"] = d
            ok_r, clean_r, _ = validate_visual_component(cand)
            if ok_r and clean_r not in ctx.components:
                ctx.components.append(clean_r)
                emit({"type": "visual_component", "component": clean_r, "message_id": msg_id})

        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if ctx.components and not missing:
            self._push_activity(ctx, emit, "Recovered incomplete visual schema deterministically", "completed")
            return

        # Pass A2: Fourier / safe inline interactive promotion if INTERACTIVE_WIDGET missing
        if DeliverableType.INTERACTIVE_WIDGET in missing:
            subj_low = f"{command} {contract.resolved_context_topic or ''}".lower()
            if "fourier" in subj_low:
                w_res = self.tools.execute("visualizer", {
                    "action": "create_interactive_widget",
                    "widget_template": "fourier_explorer",
                    "title": "Interactive Fourier Series Harmonic Explorer",
                    "params": {"waveform": "square", "harmonics": 5, "frequency": 1.0, "amplitude": 1.0},
                })
                if w_res.success and (w_res.data or {}).get("component"):
                    w_comp = w_res.data["component"]
                    ctx.components.append(w_comp)
                    emit({"type": "visual_component", "component": w_comp, "message_id": msg_id})

        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if (ctx.components and not missing) or ctx.cancel_event.is_set():
            return

        # Pass B: Single bounded JSON schema repair attempt via local LLM
        self._push_activity(ctx, emit, f"Repairing missing deliverable(s): {', '.join(missing or ['visual'])}...", "running")
        ctx.inference_calls += 1
        repair_prompt = (
            f"USER REQUEST: {command}\n"
            f"MISSING DELIVERABLES: {missing or [d.type for d in contract.deliverables]}\n"
            "Return ONLY a JSON object: {\"version\": 1, \"blocks\": [ ... ]}.\n"
            "For interactive math/function plots use:\n"
            "{\"type\":\"interactive_widget\",\"title\":\"...\",\"widget_type\":\"function_explorer\","
            "\"variable\":\"x\",\"expression\":\"a * x^2 + b * x + c\",\"domain\":{\"min\":-10,\"max\":10},"
            "\"parameters\":[{\"id\":\"a\",\"label\":\"a\",\"default\":1,\"min\":-5,\"max\":5,\"step\":0.1}]}\n"
            "For static function plots use type \"math_graph\" with \"expressions\":[{\"expr\":\"...\"}]."
        )
        rep = self.inference.generate_json(
            prompt=repair_prompt,
            system_prompt="Return strict schema-valid ARIA Canvas JSON blocks only.",
            cancel_event=ctx.cancel_event,
        )
        ctx.total_tokens += int(rep.get("tokens_used", 0) or 0)
        parsed = rep.get("parsed")
        added_rep = False
        errs_rep: list[str] = []
        if parsed:
            ok_blk, valid_blk, errs_rep = validate_response_blocks(parsed)
            if ok_blk:
                for comp in valid_blk:
                    if comp not in ctx.components:
                        ctx.components.append(comp)
                        emit({"type": "visual_component", "component": comp, "message_id": msg_id})
                        added_rep = True
        step_records.append({
            "step_number": len(step_records) + 1,
            "tool_name": "visualizer_recovery",
            "params": {"missing": missing},
            "success": added_rep,
            "output": f"Recovered {len(valid_blk) if added_rep else 0} valid component(s)" if added_rep else "",
            "error": "" if added_rep else ("; ".join(errs_rep) or str(rep.get("error") or "Recovery synthesis produced no valid component.")),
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
    ) -> ExecutionResult:
        """Execute first-class visualization via `visualizer` tool + grounded educational explanation."""
        t0 = ctx.started_at
        msg_id = f"msg-{ctx.task_id}"
        step_records: list[dict[str, Any]] = []
        raw_candidates: list[dict[str, Any]] = []
        subj = contract.topic or contract.resolved_context_topic or "visualization"

        self._push_activity(ctx, emit, f"Preparing {subj} visualization...", "running")
        emit({"type": "task_stage", "stage": "visualizing", "message": f"Synthesizing {subj} graph..."})

        # Phase 1: Produce validated Canvas component(s) via VisualizationTool
        if contract.canvas_hint:
            hint_comps = [
                dict(c) for c in (contract.canvas_hint.get("components") or []) if isinstance(c, dict)
            ]
            if not hint_comps and isinstance(contract.canvas_hint.get("component"), dict):
                hint_comps = [dict(contract.canvas_hint["component"])]
            for s_idx, raw_comp in enumerate(hint_comps, 1):
                if raw_comp.get("type") == "flowchart" and (raw_comp.get("data") or {}).get("auto_from_topic"):
                    raw_comp = self._build_deterministic_flowchart_or_llm(contract.resolved_context_topic or command, ctx)
                raw_candidates.append(raw_comp)
                st = time.perf_counter()
                t_res: ToolResult = self.tools.execute("visualizer", {"action": "validate_component", "component": raw_comp})
                dur_ms = int((time.perf_counter() - st) * 1000)
                step_records.append({
                    "step_number": s_idx,
                    "tool_name": "visualizer",
                    "params": {"action": "validate_component", "type": raw_comp.get("type"), "title": raw_comp.get("title")},
                    "success": t_res.success,
                    "output": t_res.output or "",
                    "error": t_res.error or "",
                    "duration_ms": dur_ms,
                    "data": t_res.data or {},
                    "verified": t_res.verified,
                })
                if t_res.success:
                    comps = (t_res.data or {}).get("components") or ([t_res.data["component"]] if (t_res.data or {}).get("component") else [])
                    for comp in comps:
                        ctx.components.append(comp)
                        emit({"type": "visual_component", "component": comp, "message_id": msg_id})
        else:
            # Unseen visual/adaptive prompt: delegate to local model with ONLY `visualizer` tool schema (max 2 turns)
            tool_schemas = self.tools.get_ollama_tools(["visualizer"])
            deliv_types = [d.type for d in (contract.deliverables or []) if d.required]
            vis_sys = (
                "You are ARIA Adaptive Canvas Engine running 100% offline. "
                "Call the `visualizer` tool to compose the best interactive/visual UI block(s): "
                "create_interactive_widget (use widget_template='function_explorer' with expression & parameters [{id,label,default,min,max,step}] for adjustable math graphs!), "
                "plot_fourier, plot_function, create_chart (bar_chart, line_chart, pie_chart, donut_chart, scatter_plot, histogram), "
                "create_educational_diagram (array, bst, avl_tree, linked_list, stack, queue, graph, block_diagram, pipeline, hash_table, memory_hierarchy), "
                "create_flowchart, create_comparison, create_metrics, create_quiz, create_flashcards, create_timeline, or render_blocks. "
                f"Expected deliverable focus: {deliv_types}. "
                "NEVER output Python matplotlib code instead of calling `visualizer`."
            )
            vis_prompt = f"{combined_context}\n\nUSER VISUAL REQUEST ({subj}): {command}" if combined_context else f"USER VISUAL REQUEST: {command}"
            vis_msgs: list[dict[str, Any]] = [
                {"role": "system", "content": vis_sys},
                {"role": "user", "content": vis_prompt},
            ]
            for vis_iter in range(1, 3):
                if ctx.cancel_event.is_set():
                    break
                ctx.inference_calls += 1
                t_resp = self.inference.chat_with_tools(
                    messages=vis_msgs,
                    tools=tool_schemas,
                    complex_reasoning=False,
                    cancel_event=ctx.cancel_event,
                )
                ctx.total_tokens += int(getattr(t_resp, "tokens_used", 0) or 0)
                tcs = t_resp.tool_calls or []
                if not tcs and (t_resp.text or "").strip().startswith("{"):
                    parsed = self._try_parse_json_tool(t_resp.text)
                    if parsed and parsed.get("tool_name") == "visualizer":
                        tcs = [{"function": {"name": "visualizer", "arguments": parsed.get("tool_params") or {}}}]
                if not tcs:
                    vis_msgs.append({"role": "user", "content": "You MUST invoke the `visualizer` tool with valid JSON arguments for this request."})
                    continue
                vis_msgs.append({"role": "assistant", "content": t_resp.text or "", "tool_calls": tcs})
                any_ok = False
                for tc in tcs:
                    fn = tc.get("function") or {}
                    t_name = str(fn.get("name") or "").strip()
                    raw_args = fn.get("arguments") or {}
                    if isinstance(raw_args, str):
                        try:
                            raw_args = json.loads(raw_args)
                        except Exception:
                            raw_args = {}
                    if t_name != "visualizer":
                        continue
                    if isinstance(raw_args.get("component"), dict):
                        raw_candidates.append(raw_args["component"])
                    elif raw_args.get("expression") or raw_args.get("widget_template"):
                        raw_candidates.append({"type": "interactive_widget", "title": raw_args.get("title") or subj, "data": raw_args})
                    s_ok, s_err, v_args = self.tools.validate_params("visualizer", raw_args)
                    if not s_ok:
                        vis_msgs.append({"role": "tool", "content": f"SCHEMA ERROR: {s_err}"})
                        continue
                    st = time.perf_counter()
                    t_res = self.tools.execute("visualizer", v_args)
                    dur_ms = int((time.perf_counter() - st) * 1000)
                    step_records.append({
                        "step_number": len(step_records) + 1,
                        "tool_name": "visualizer",
                        "params": v_args,
                        "success": t_res.success,
                        "output": t_res.output or "",
                        "error": t_res.error or "",
                        "duration_ms": dur_ms,
                        "data": t_res.data or {},
                        "verified": t_res.verified,
                    })
                    if t_res.success:
                        any_ok = True
                        for comp in (t_res.data or {}).get("components") or []:
                            ctx.components.append(comp)
                            emit({"type": "visual_component", "component": comp, "message_id": msg_id})
                    else:
                        vis_msgs.append({"role": "tool", "content": f"ERROR: {t_res.error}"})
                if any_ok:
                    break

            # Last-resort structured synthesis when tool-calling omits nested quiz/flashcards/comparison/flowchart schemas
            if not ctx.components:
                if any(d.type == DeliverableType.FLOWCHART for d in contract.deliverables):
                    fb = self._build_deterministic_flowchart_or_llm(command, ctx)
                    ok_fb, clean_fb, _ = validate_visual_component(fb)
                    if ok_fb:
                        ctx.components.append(clean_fb)
                        emit({"type": "visual_component", "component": clean_fb, "message_id": msg_id})
                elif any(d.type in (DeliverableType.QUIZ, DeliverableType.FLASHCARDS, DeliverableType.COMPARISON) for d in contract.deliverables):
                    for sb in self._synthesize_adaptive_blocks_via_json(command, contract, ctx):
                        ctx.components.append(sb)
                        emit({"type": "visual_component", "component": sb, "message_id": msg_id})

        # Phase 1.5: Bounded validation & recovery before prose generation
        self._recover_visual_deliverables(command, contract, ctx, step_records, raw_candidates, msg_id, emit)

        if not ctx.components:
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
        if missing_vis:
            self._push_activity(
                ctx, emit,
                f"Partial visual output (missing: {', '.join(missing_vis)})",
                "failed",
                f"Missing required visual deliverable(s): {missing_vis}",
            )
        else:
            self._push_activity(ctx, emit, f"Rendered {ctx.components[0].get('title') or subj}", "completed")

        # Phase 2: Stream concise or educational explanation anchored to VERIFIED component capabilities
        comp_summary = "; ".join(f"{c.get('type')}: '{c.get('title')}'" for c in ctx.components)
        vis_status = {
            "interactive_missing": DeliverableType.INTERACTIVE_WIDGET in missing_vis,
            "has_interactive": has_interactive,
            "reason": f"Missing {missing_vis}" if missing_vis else "",
        }
        sys_prompt = build_chat_system_prompt(contract.response_mode, needs_visual_note=True, contract=contract, visual_status=vis_status)
        ctx_block = f"{combined_context}\n\n" if combined_context else ""
        if contract.resolved_context_topic:
            ctx_block += f"RESOLVED CONTEXT TOPIC: {contract.resolved_context_topic}\n"
        ctx_block += f"ALREADY RENDERED VISUAL IN CHAT ABOVE YOUR ANSWER: {comp_summary}\n"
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
        prompt = f"{ctx_block}\nUSER: {command}"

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
        has_long_expl = any(d.type == DeliverableType.MARKDOWN and d.required for d in contract.deliverables)
        resp = self.inference.generate(
            prompt=prompt,
            system_prompt=sys_prompt,
            max_tokens=1500 if (has_long_expl or contract.code_requested) else 650,
            on_token=on_tok,
            cancel_event=ctx.cancel_event,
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
            ans = f"Rendered **{ctx.components[0].get('title') or subj}** directly above. *(Note: summary text paused — {resp.error or 'model unavailable'}.)*"
        else:
            ans = sanitize_model_output(resp.text)
            if not contract.code_requested and ctx.components:
                ans = self._strip_unrequested_plotting_code(ans)
            if not ans or len(ans.strip()) < 25:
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
            # Never claim interactive sliders/controls succeeded if independent verification failed
            false_claim_re = re.compile(
                r"[^.!?\n]*(?:\b(?:use|adjust|drag|move|try|manipulate)\s+(?:the\s+)?(?:interactive\s+)?(?:sliders?|controls?|handles?|knobs?)\b|"
                r"\binteractive\s+(?:graph|chart|widget)\s+(?:above|has\s+been\s+rendered|is\s+shown)\b)[^.!?\n]*[.!?]?",
                re.IGNORECASE,
            )
            cleaned_ans = false_claim_re.sub("", ans).strip()
            fail_banner = f"> **Verification Incomplete ({vrep.overall_status}):** {'; '.join(vrep.failures) or vrep.summary}"
            ans = f"{fail_banner}\n\n{cleaned_ans}".strip()

        emit({"type": "verification_result", "verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status})
        emit({"type": "answer_completed", "message_id": msg_id, "content": ans, "components": list(ctx.components)})
        emit({"type": "final_answer", "content": ans, "verified": vrep.verified, "components": list(ctx.components), "activity": list(ctx.activity)})
        return ExecutionResult(
            command=command,
            success=vrep.verified,
            steps=step_records,
            summary=vrep.summary,
            final_output=ans,
            error="" if vrep.verified else ("; ".join(vrep.failures) or "Deliverable verification failed"),
            verification={"verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status},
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

    def _execute_streaming_chat_or_canvas(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        combined_context: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> ExecutionResult:
        t0 = ctx.started_at
        has_canvas = bool(contract.canvas_hint)
        sys_prompt = build_chat_system_prompt(contract.response_mode, needs_visual_note=has_canvas, contract=contract)
        prompt = f"{combined_context}\n\nUSER: {command}" if combined_context else command
        msg_id = f"msg-{ctx.task_id}"

        # Validate/prepare visual Canvas component BEFORE or alongside text generation
        if has_canvas:
            raw_comp = dict(contract.canvas_hint.get("component") or {})
            if raw_comp.get("type") == "flowchart" and (raw_comp.get("data") or {}).get("auto_from_topic"):
                raw_comp = self._build_deterministic_flowchart_or_llm(command, ctx)
            ok_c, clean_comp, err_c = validate_visual_component(raw_comp)
            if ok_c:
                ctx.components.append(clean_comp)
                emit({"type": "visual_component", "component": clean_comp, "message_id": msg_id})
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
        resp = self.inference.generate(
            prompt=prompt,
            system_prompt=sys_prompt,
            max_tokens=1600 if contract.response_mode in (ResponseMode.DETAILED_EXPLANATION, ResponseMode.TUTORIAL, ResponseMode.PROGRAMMING, ResponseMode.COMPARISON) else 1024,
            on_token=on_tok,
            cancel_event=ctx.cancel_event,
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
            return ExecutionResult(
                command=command,
                success=False,
                summary=msg,
                final_output=msg,
                error=resp.error or "Inference error",
                total_duration_ms=dur,
                components=list(ctx.components),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        ans = sanitize_model_output(resp.text)
        emit({"type": "answer_completed", "message_id": msg_id, "content": ans, "components": list(ctx.components)})
        emit({"type": "final_answer", "content": ans, "components": list(ctx.components)})
        return ExecutionResult(
            command=command,
            success=bool(ans) and ans.lower() not in ("assistant", "user", "system", "model"),
            summary="Responded via local model.",
            final_output=ans,
            total_duration_ms=dur,
            timings={
                "total_ms": dur,
                "inference_calls": ctx.inference_calls,
                "tokens_used": resp.tokens_used,
                "tokens_per_sec": resp.tokens_per_sec,
                "ttft_ms": resp.ttft_ms,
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
            safe_p = {k: v for k, v in b_params.items() if not str(k).startswith("_")}
            emit({"type": "tool_started", "step": step_num, "tool": "browser_control", "params": safe_p})
            emit({"type": "tool_call", "step": step_num, "tool": "browser_control", "params": safe_p})
            st_s = time.perf_counter()
            res: ToolResult = self.tools.execute("browser_control", b_params)
            dur_s = int((time.perf_counter() - st_s) * 1000)
            step_records.append({
                "step_number": step_num,
                "tool_name": "browser_control",
                "params": safe_p,
                "success": res.success,
                "output": res.output or "",
                "error": res.error or "",
                "duration_ms": dur_s,
                "data": res.data or {},
                "verified": res.verified,
            })
            if ctx.task_id:
                db.save_task_step(
                    task_id=ctx.task_id, step_num=step_num, tool_name="browser_control",
                    params=safe_p, success=res.success, output=res.output or "",
                    error=res.error or "", duration_ms=dur_s,
                    verification={"verified": res.verified, "summary": res.verification_summary},
                )
            emit({"type": "tool_completed" if res.success else "tool_failed", "step": step_num, "tool": "browser_control", "success": res.success, "output": (res.output or "")[:400], "error": res.error or "", "duration_ms": dur_s})
            emit({"type": "tool_result", "step": step_num, "tool": "browser_control", "success": res.success, "output": (res.output or "")[:400], "error": res.error or "", "duration_ms": dur_s, "verified": res.verified})
            self._push_activity(ctx, emit, label if res.success else f"{label} — failed", "completed" if res.success else "failed", res.error)
            return res

        # Step 1: Open target browser & navigate to service (skip navigation if only pausing/resuming already-open page)
        if action in ("play", "search") or self.tools.get_tool("browser_control")._page is None:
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
        ctx.components.append(task_res_comp)
        emit({"type": "visual_component", "component": task_res_comp, "message_id": f"msg-{ctx.task_id}"})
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
            verification={"verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status},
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
        emit({"type": "tool_call", "step": 2, "tool": "office_suite", "params": {k: v for k, v in off_params.items() if k != "content"}})

        sec = self.security.validate_tool_call("office_suite", off_params)
        if not sec.allowed:
            return self._finalize_result(command, ctx, [step1_rec], sec.reason, emit=emit, explicit_error=sec.reason)
        if sec.permission == PermissionLevel.ASK:
            approved = False
            if self._ask_permission_cb:
                approved = self._ask_permission_cb(
                    "Approve Document Overwrite",
                    f"{sec.reason}\n\nFile: {filename}",
                    sec.risk_level,
                )
            db.log_audit("HITL", "office_suite", sec.risk_level, "APPROVED" if approved else "DENIED", sec.reason)
            if not approved:
                msg = "Document write declined by user."
                return self._finalize_result(command, ctx, [step1_rec], msg, emit=emit, explicit_error=msg)

        st2 = time.perf_counter()
        off_res: ToolResult = self.tools.execute("office_suite", off_params)
        if not off_res.success and not ctx.cancel_event.is_set():
            should_retry, alt_tool, upd_params, note = rec_engine.attempt_recovery("office_suite", "office_suite", off_params, off_res.error)
            if should_retry:
                emit({"type": "recovery_attempt", "step": 2, "tool": alt_tool, "note": note})
                off_res = self.tools.execute(alt_tool, upd_params)
        dur2 = int((time.perf_counter() - st2) * 1000)

        step2_rec = {
            "step_number": 2,
            "tool_name": "office_suite",
            "params": {k: v for k, v in off_params.items() if k != "content"},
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
                tool_name="office_suite",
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
            "tool": "office_suite",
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
    ) -> ExecutionResult:
        t0 = ctx.started_at
        attach_note = ""
        if attachments:
            attach_note = "\nATTACHED FILES:\n" + "\n".join(f"- {a.get('name', 'file')}: {a.get('path', '')}" for a in attachments)

        contract_block = f"{contract.summary_prompt_block()}\n\n" if contract else ""
        user_prompt = f"{contract_block}CURRENT OBJECTIVE:\n{command}{attach_note}"
        if ctx_snippet:
            user_prompt = f"{ctx_snippet}\n\n{user_prompt}"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": ORCHESTRATOR_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]
        scoped_names = contract.allowed_tools if (contract and contract.allowed_tools) else None
        tool_schemas = self.tools.get_ollama_tools(scoped_names)

        is_complex = len(command.split()) > 12 or any(k in command.lower() for k in ("and ", "then ", "compile", "research", "organize", "powerpoint", "spreadsheet", "word"))
        planned_steps = [p.to_dict() for p in contract.plan_steps] if (contract and contract.plan_steps) else (
            self._build_deterministic_outline(command) if is_complex else []
        )
        if planned_steps:
            emit({"type": "plan_ready", "steps": planned_steps})

        step_records: list[dict[str, Any]] = []
        last_generated_content = ""
        consecutive_errors = 0
        final_answer = ""
        last_call_sig = ""
        repeat_count = 0
        tool_fail_counts: dict[str, int] = {}
        tool_last_error_class: dict[str, str] = {}
        blocked_tools: set[str] = set()

        for iteration in range(1, REACT_MAX_ITERATIONS + 1):
            elapsed = time.perf_counter() - t0
            idle_since_progress = time.perf_counter() - ctx.last_progress_at
            if elapsed > ctx.max_wall_seconds or idle_since_progress > 120.0:
                msg = _friendly_error_summary("Task exceeded execution time budget.")
                return self._finalize_result(command, ctx, step_records, msg, emit=emit, explicit_error="Execution time budget exceeded")

            if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
                return self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit)

            emit({"type": "task_stage", "stage": "executing", "message": f"Planning next action (step {iteration})..." if iteration > 1 else "Analyzing task and selecting tools..."})
            trimmed_messages = self._trim_messages(messages)

            ctx.inference_calls += 1
            resp = self.inference.chat_with_tools(
                messages=trimmed_messages,
                tools=tool_schemas,
                complex_reasoning=(is_complex and iteration <= 2),
                cancel_event=ctx.cancel_event,
            )
            ctx.total_tokens += int(getattr(resp, "tokens_used", 0) or 0)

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
                final_answer = resp.text.strip()
                if final_answer:
                    messages.append({"role": "assistant", "content": final_answer})
                break

            messages.append({"role": "assistant", "content": resp.text or "", "tool_calls": tool_calls})

            halted_by_circuit_breaker = False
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

                # Objective-drift prevention: reject tools forbidden or irrelevant to active TaskContract
                rel_ok, rel_err = self.tools.check_contract_relevance(tool_name, contract)
                if not rel_ok:
                    logger.warning(f"Rejected off-contract tool '{tool_name}': {rel_err}", "ORCHESTRATOR")
                    messages.append({"role": "tool", "content": f"REJECTED (objective drift): {rel_err} Stay focused on: {contract.objective}"})
                    continue

                # Pre-execution schema validation before running or billing step
                schema_ok, schema_err, validated_args = self.tools.validate_params(tool_name, raw_args)
                if not schema_ok:
                    messages.append({"role": "tool", "content": f"SCHEMA ERROR: {schema_err}. Provide all required arguments accurately."})
                    continue
                raw_args = validated_args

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

                step_num = len(step_records) + 1
                lbl_friendly = self._friendly_step_label(tool_name, raw_args)
                self._push_activity(ctx, emit, lbl_friendly, "running")
                emit({"type": "task_stage", "stage": "tool", "message": lbl_friendly})
                emit({"type": "tool_started", "step": step_num, "tool": tool_name, "params": raw_args, "iteration": iteration})
                emit({"type": "tool_call", "step": step_num, "tool": tool_name, "params": raw_args, "iteration": iteration})

                sec = self.security.validate_tool_call(tool_name, raw_args)
                if not sec.allowed:
                    db.log_audit("SECURITY", tool_name, sec.risk_level, "BLOCKED", sec.reason)
                    err_msg = f"BLOCKED by security policy: {sec.reason}"
                    emit({"type": "tool_result", "step": step_num, "tool": tool_name, "success": False, "error": err_msg})
                    messages.append({"role": "tool", "content": err_msg})
                    step_records.append({"step_number": step_num, "tool_name": tool_name, "params": raw_args, "success": False, "output": "", "error": err_msg, "data": {}})
                    continue

                if sec.permission == PermissionLevel.ASK:
                    approved = False
                    if self._ask_permission_cb:
                        approved = self._ask_permission_cb(
                            f"Approve {tool_name}",
                            f"{sec.reason}\n\nParameters: {json.dumps(raw_args, default=str)[:400]}",
                            sec.risk_level,
                        )
                    db.log_audit("HITL", tool_name, sec.risk_level, "APPROVED" if approved else "DENIED", sec.reason)
                    if not approved:
                        denial = f"USER DENIED PERMISSION for {tool_name}: {sec.reason}. Do not retry without consent."
                        emit({"type": "tool_result", "step": step_num, "tool": tool_name, "success": False, "error": "Denied by user"})
                        messages.append({"role": "tool", "content": denial})
                        step_records.append({"step_number": step_num, "tool_name": tool_name, "params": raw_args, "success": False, "output": "", "error": "Denied by user", "skipped": True, "data": {}})
                        continue

                st = time.perf_counter()
                t_res: ToolResult = self.tools.execute(tool_name, raw_args)
                dur_ms = int((time.perf_counter() - st) * 1000)

                if tool_name == "content_generator":
                    cg_t = (t_res.data or {}).get("timings") or {}
                    ctx.inference_calls += int(cg_t.get("inference_calls", 0))
                    ctx.total_tokens += int((t_res.data or {}).get("tokens_used", 0) or 0)

                if not t_res.success and not ctx.cancel_event.is_set():
                    should_retry, alt_tool, new_params, note = rec_engine.attempt_recovery(
                        tool_name, tool_name, raw_args, t_res.error
                    )
                    if should_retry:
                        emit({"type": "recovery_attempt", "step": step_num, "tool": alt_tool, "note": note})
                        t_res = self.tools.execute(alt_tool, new_params)
                        dur_ms = int((time.perf_counter() - st) * 1000)

                if tool_name == "content_generator" and t_res.success and t_res.output:
                    last_generated_content = t_res.output
                elif tool_name == "visualizer" and t_res.success:
                    comps = (t_res.data or {}).get("components") or ([t_res.data["component"]] if (t_res.data or {}).get("component") else [])
                    for comp in comps:
                        ctx.components.append(comp)
                        emit({"type": "visual_component", "component": comp, "message_id": f"msg-{ctx.task_id}"})

                if not t_res.success:
                    fclass = classify_failure(t_res.error)
                    tool_fail_counts[tool_name] = tool_fail_counts.get(tool_name, 0) + 1
                    same_class_repeat = (tool_last_error_class.get(tool_name) == fclass and fclass in ("validation_failure", "schema_error", "unsupported", "service_offline"))
                    tool_last_error_class[tool_name] = fclass
                    if same_class_repeat or tool_fail_counts[tool_name] >= 3:
                        blocked_tools.add(tool_name)
                        halted_by_circuit_breaker = True
                        final_answer = _friendly_error_summary(t_res.error)

                rec = {
                    "step_number": step_num,
                    "tool_name": tool_name,
                    "params": raw_args,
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
                        tool_name=tool_name,
                        params=raw_args,
                        success=t_res.success,
                        output=t_res.output or "",
                        error=t_res.error or "",
                        duration_ms=dur_ms,
                        verification={"verified": t_res.verified, "summary": t_res.verification_summary},
                    )

                self._push_activity(
                    ctx, emit, lbl_friendly, "completed" if t_res.success else "failed", t_res.error
                )
                emit({"type": "tool_completed" if t_res.success else "tool_failed", "step": step_num, "tool": tool_name, "success": t_res.success, "output": (t_res.output or "")[:600], "error": t_res.error or "", "duration_ms": dur_ms})
                emit({
                    "type": "tool_result",
                    "step": step_num,
                    "tool": tool_name,
                    "success": t_res.success,
                    "output": (t_res.output or "")[:600],
                    "error": t_res.error or "",
                    "duration_ms": dur_ms,
                    "verified": t_res.verified,
                })

                obs = t_res.output if t_res.success else f"ERROR: {t_res.error}"
                if tool_name == "content_generator" and len(obs) > 700:
                    obs = obs[:700] + f"\n[Full {len(t_res.output)} chars cached for office_suite auto-injection.]"
                elif len(obs) > 5000:
                    obs = obs[:5000] + "\n[... truncated ...]"
                messages.append({"role": "tool", "content": obs})

            if halted_by_circuit_breaker and all(not s.get("success") for s in step_records[-2:]):
                break

        timings = {
            "total_ms": int((time.perf_counter() - t0) * 1000),
            "inference_calls": ctx.inference_calls,
            "tokens_used": ctx.total_tokens,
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
        emit({"type": "verification_result", "verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status})
        for art in vrep.artifacts:
            emit({"type": "artifact_created", "artifact": art})

        any_step_ok = any(s.get("success") for s in step_records)
        all_steps_ok = bool(step_records) and all(s.get("success") for s in step_records)
        partial_success = False

        if explicit_error and not any_step_ok:
            overall_ok = False
            out_text = final_answer or _friendly_error_summary(explicit_error)
        elif not step_records and not final_answer:
            overall_ok = False
            out_text = "Task could not be completed (no actions or response generated)."
        elif not vrep.verified:
            overall_ok = False
            partial_success = any_step_ok or bool(vrep.artifacts)
            if final_answer and ("couldn't finish" in final_answer.lower() or "could not" in final_answer.lower()):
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
            verification={"verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status},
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
    def _trim_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(messages) <= 10:
            return messages
        return [messages[0], messages[1], *messages[-7:]]

    @staticmethod
    def _try_parse_json_tool(raw: str) -> dict[str, Any] | None:
        try:
            data = json.loads(raw.strip())
            if isinstance(data, dict) and data.get("tool_name"):
                return {"tool_name": str(data["tool_name"]), "tool_params": data.get("tool_params") or {}}
        except Exception:
            pass
        return None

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
import uuid
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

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
    OutcomeRequirement,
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
        self.verifier = VerificationEngine(tools=self.tools)
        self.recovery = RecoveryEngine(inference_manager)

        self._legacy_cancel = threading.Event()
        self._legacy_pause = threading.Event()
        self._takeover_mode = False
        self._contexts: dict[str, _ExecutionContext] = {}
        self._ctx_lock = threading.Lock()
        self._tool_locks: dict[str, threading.Lock] = {}
        self._tool_locks_guard = threading.Lock()
        self._ask_permission_cb: Optional[Callable[[str, str, str], bool]] = None
        import inspect as _inspect
        try:
            _cwt_sig = _inspect.signature(self.inference.chat_with_tools)
            self._cwt_has_kw = any(p.kind == _inspect.Parameter.VAR_KEYWORD for p in _cwt_sig.parameters.values())
            self._cwt_param_names = set(_cwt_sig.parameters.keys())
        except Exception:
            self._cwt_has_kw = False
            self._cwt_param_names = set()


    def set_permission_callback(self, cb: Callable[[str, str, str], bool]) -> None:
        self._ask_permission_cb = cb


    def cancel(self, task_id: str | None = None) -> None:
        if not task_id:
            self._legacy_cancel.set()
            self._legacy_pause.clear()
        with self._ctx_lock:
            for tid, ctx in self._contexts.items():
                if not task_id or tid == task_id:
                    ctx.pause_event.clear()
                    ctx.cancel_event.set()


    def pause(self, task_id: str | None = None) -> None:
        if not task_id:
            self._legacy_pause.set()
        with self._ctx_lock:
            for tid, ctx in self._contexts.items():
                if not task_id or tid == task_id:
                    ctx.pause_event.set()


    def resume(self, task_id: str | None = None) -> None:
        if not task_id:
            self._legacy_pause.clear()
            self._takeover_mode = False
        with self._ctx_lock:
            for tid, ctx in self._contexts.items():
                if not task_id or tid == task_id:
                    ctx.takeover_mode = False
                    ctx.pause_event.clear()


    def enable_takeover(self, task_id: str | None = None) -> None:
        if not task_id:
            self._takeover_mode = True
            self._legacy_pause.set()
        with self._ctx_lock:
            for tid, ctx in self._contexts.items():
                if not task_id or tid == task_id:
                    ctx.takeover_mode = True
                    ctx.pause_event.set()


    def is_paused(self, task_id: str | None = None) -> bool:
        with self._ctx_lock:
            if task_id:
                ctx = self._contexts.get(task_id)
                return bool(ctx and ctx.pause_event.is_set())
            if self._contexts:
                return any(c.pause_event.is_set() for c in self._contexts.values())
        return self._legacy_pause.is_set()


    def is_cancelled(self, task_id: str | None = None) -> bool:
        with self._ctx_lock:
            if task_id:
                ctx = self._contexts.get(task_id)
                return bool(ctx and ctx.cancel_event.is_set())
            if self._contexts:
                return any(c.cancel_event.is_set() for c in self._contexts.values())
        return self._legacy_cancel.is_set()


    def _get_tool_lock(self, tool_name: str) -> threading.Lock:
        guard = getattr(self, "_tool_locks_guard", None)
        if guard is None:
            guard = threading.Lock()
            self._tool_locks_guard = guard
            self._tool_locks = {}
        with guard:
            lk = self._tool_locks.get(tool_name)
            if lk is None:
                lk = threading.Lock()
                self._tool_locks[tool_name] = lk
            return lk


    def _exec_tool_isolated(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        ctx: _ExecutionContext,
        emit: Callable[[dict[str, Any]], None],
        iteration: int,
        trusted_meta: dict[str, Any],
    ) -> ToolResult:
        """Bind cancel/pause/progress callbacks strictly for this execution under a per-tool lock and restore in finally."""
        tool_inst = self.tools.get_tool(tool_name)
        if tool_inst is None:
            return self.tools.execute(tool_name, args, trusted_meta=trusted_meta)
        lock = self._get_tool_lock(tool_name)
        with lock:
            had_cancel = hasattr(tool_inst, "_cancel_event")
            had_pause = hasattr(tool_inst, "_pause_event")
            had_cb = hasattr(tool_inst, "_progress_callback")
            prev_cancel = getattr(tool_inst, "_cancel_event", None) if had_cancel else None
            prev_pause = getattr(tool_inst, "_pause_event", None) if had_pause else None
            prev_cb = getattr(tool_inst, "_progress_callback", None) if had_cb else None
            try:
                if had_cancel:
                    tool_inst._cancel_event = ctx.cancel_event
                if had_pause:
                    tool_inst._pause_event = ctx.pause_event
                if had_cb:
                    tool_inst._progress_callback = lambda msg, t=tool_name, it=iteration: emit({
                        "type": "step_progress", "tool": t, "message": msg, "iteration": it,
                    })
                return self.tools.execute(tool_name, args, trusted_meta=trusted_meta)
            finally:
                if had_cancel:
                    tool_inst._cancel_event = prev_cancel
                if had_pause:
                    tool_inst._pause_event = prev_pause
                if had_cb:
                    tool_inst._progress_callback = prev_cb


    @staticmethod
    def _normalize_call_sig(tool_name: str, args: dict[str, Any] | None) -> str:
        """Hash tool calls after canonicalizing common key aliases so equivalent repeats hit the circuit breaker."""
        norm: dict[str, Any] = {}
        alias_map = {
            "ref": "element_id",
            "target_ref": "element_id",
            "file_path": "filename",
        }
        src = args if isinstance(args, dict) else {}
        for k, v in src.items():
            if str(k).startswith("_"):
                continue
            canon_k = alias_map.get(k, k)
            if canon_k in norm and k != canon_k:
                continue
            if canon_k == "element_id" and isinstance(v, str):
                v_clean = v.strip().strip("[]").lstrip("@")
                if v_clean.startswith("el-") and v_clean[3:].isdigit():
                    v_clean = "e" + v_clean[3:]
                norm[canon_k] = v_clean
            elif canon_k in ("action", "operation") and isinstance(v, str):
                norm[canon_k] = v.strip().lower()
            else:
                norm[canon_k] = v
        return f"{tool_name}:{json.dumps(norm, sort_keys=True, default=str)}"


    @classmethod
    def _check_do_not_send_violation(
        cls,
        tool_name: str,
        args: dict[str, Any],
        contract: TaskContract | None,
        op_context: dict[str, Any],
        tool_inst: Any = None,
    ) -> str:
        """Enforce preparation-only / do_not_send invariants across desktop, browser, batch, and shortcut actions."""
        if contract is None:
            return ""
        excl = set(contract.exclusions or [])
        if not ((contract.constraints or {}).get("do_not_send") or "send_message" in excl):
            return ""
        act = str(args.get("action") or "").strip().lower()
        send_lbl_re = re.compile(r"\b(?:send|submit|post|publish|reply\s+all|dispatch|transmit)\b", re.IGNORECASE)
        safe_lbl_re = re.compile(r"\b(?:cancel|save\s+draft|draft|discard|close|back|dismiss)\b", re.IGNORECASE)

        if tool_name == "desktop_automation":
            if act == "whatsapp_message" and bool(args.get("send_now")):
                return "BLOCKED by user restriction (do_not_send): preparation-only requested."
            if act == "type_and_submit":
                return "BLOCKED by user restriction (do_not_send): type_and_submit is prohibited when sending is disabled."
            if act in ("shortcut", "hotkey", "press_key", "press"):
                combo = str(args.get("key") or args.get("keys") or args.get("shortcut") or "").strip().lower().replace(" ", "")
                if combo in ("enter", "return", "ctrl+enter", "control+enter", "ctrl+return", "shift+enter"):
                    return f"BLOCKED by user restriction (do_not_send): '{combo}' submission key blocked."
            if act in ("click_control", "click_ref"):
                c_ref = str(args.get("element_id") or args.get("ref") or args.get("control_id") or "").strip().strip("[]").lstrip("@")
                d_map = op_context.get("desktop_controls") if isinstance(op_context.get("desktop_controls"), dict) else {}
                d_info = d_map.get(c_ref) if c_ref else None
                for lbl in (
                    str(args.get("name") or ""),
                    str(args.get("control_name") or ""),
                    str((d_info or {}).get("name") or (d_info or {}).get("label") or ""),
                ):
                    if lbl and send_lbl_re.search(lbl) and not safe_lbl_re.search(lbl):
                        return f"BLOCKED by user restriction (do_not_send): clicking '{lbl[:60]}' may transmit content."
            if act == "som_click" and tool_inst is not None:
                try:
                    s_idx = int(args.get("som_index") or 0)
                except Exception:
                    s_idx = 0
                s_mark = next((m for m in (getattr(tool_inst, "_last_som_marks", None) or []) if int(m.get("index", 0)) == s_idx), None)
                s_lbl = str((s_mark or {}).get("name") or "")
                if s_lbl and send_lbl_re.search(s_lbl) and not safe_lbl_re.search(s_lbl):
                    return f"BLOCKED by user restriction (do_not_send): clicking '{s_lbl}' may transmit content."
        elif tool_name == "browser_control":
            if act == "batch":
                for stp in (args.get("steps") or []):
                    if isinstance(stp, dict):
                        err_b = cls._check_do_not_send_violation(tool_name, stp, contract, op_context, tool_inst=tool_inst)
                        if err_b:
                            return err_b
            if act in ("fill", "fill_ref") and (bool(args.get("press_enter")) or bool(args.get("submit"))):
                return "BLOCKED by user restriction (do_not_send): fill with press_enter/submit is prohibited."
            if act in ("press", "press_key"):
                combo = str(args.get("key") or args.get("keys") or "").strip().lower().replace(" ", "")
                if combo in ("enter", "return", "ctrl+enter", "control+enter"):
                    return f"BLOCKED by user restriction (do_not_send): '{combo}' submission key blocked."
            if act in ("click", "click_ref", "som_click"):
                ref_id = str(args.get("element_id") or args.get("ref") or "").strip().strip("[]").lstrip("@")
                el_map = op_context.get("interactive_elements") if isinstance(op_context.get("interactive_elements"), dict) else {}
                el_info = el_map.get(ref_id) if ref_id else None
                cand_labels = [
                    str(args.get("name") or ""),
                    str(args.get("selector") or ""),
                    str((el_info or {}).get("name") or (el_info or {}).get("label") or (el_info or {}).get("text") or ""),
                ]
                if act == "som_click" and tool_inst is not None:
                    try:
                        s_idx = int(args.get("som_index") or 0)
                    except Exception:
                        s_idx = 0
                    s_mark = next((m for m in (getattr(tool_inst, "_last_som_marks", None) or []) if int(m.get("index", 0)) == s_idx), None)
                    if isinstance(s_mark, dict):
                        cand_labels.append(str(s_mark.get("name") or ""))
                for lbl in cand_labels:
                    if lbl and send_lbl_re.search(lbl) and not safe_lbl_re.search(lbl):
                        return f"BLOCKED by user restriction (do_not_send): clicking '{lbl[:60]}' may send/submit content."
        return ""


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
        web_search_enabled: bool = False,
        web_search_images: bool = True,
    ) -> ExecutionResult:
        # Isolate each task with fresh cancel/pause events so prior cancelled tasks never poison new tasks
        with self._ctx_lock:
            if not self._contexts:
                self._legacy_cancel.clear()
                self._legacy_pause.clear()
                self._takeover_mode = False

        t0 = time.perf_counter()
        attachments = attachments or []
        effective_cancel = cancel_event if cancel_event is not None else threading.Event()
        effective_pause = pause_event if pause_event is not None else threading.Event()

        effective_task_id = task_id or f"anon-{uuid.uuid4().hex[:8]}"
        ctx = _ExecutionContext(
            task_id=effective_task_id,
            conversation_id=conversation_id,
            cancel_event=effective_cancel,
            pause_event=effective_pause,
            started_at=t0,
            last_progress_at=t0,
            browser_headless=browser_headless,
            auth_ledger=AuthorizationLedger(task_id=effective_task_id),
            web_search_enabled=bool(web_search_enabled),
            web_search_images=bool(web_search_images),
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
            # Resolve short retry follow-ups (e.g. "pls try again", "retry") to the last failed/partial task in this conversation
            if (
                not attachments
                and not pending_clarification
                and conversation_id
                and re.fullmatch(
                    r"(?:please\s+|pls\s+|plz\s+|can\s+you\s+)?(?:try\s+again|retry(?:\s+(?:that|it|this))?|redo(?:\s+(?:that|it|this))?|run\s+(?:it|that)\s+again)(?:\s+(?:please|pls|plz))?[.!?]*",
                    effective_command,
                    re.IGNORECASE,
                )
            ):
                retry_cmd = ""
                try:
                    conv_rec = db.get_conversation(conversation_id) if hasattr(db, "get_conversation") else None
                    roll_raw = (conv_rec or {}).get("rolling_state_json") if isinstance(conv_rec, dict) else "{}"
                    roll_st = json.loads(roll_raw or "{}") if isinstance(roll_raw, str) else (roll_raw if isinstance(roll_raw, dict) else {})
                    cand_cmd = str(roll_st.get("last_command") or "").strip()
                    cand_out = str(roll_st.get("last_outcome") or "").lower()
                    if cand_cmd and cand_out in ("failed", "partially_completed", "partial", "interrupted", "cancelled", ""):
                        retry_cmd = cand_cmd
                    if not retry_cmd and hasattr(db, "get_recent_tasks"):
                        for tr in db.get_recent_tasks(limit=25) or []:
                            if (
                                str(tr.get("conversation_id") or "") == conversation_id
                                and str(tr.get("id") or "") != effective_task_id
                                and str(tr.get("status") or "").upper() in ("FAILED", "PARTIALLY_COMPLETED", "INTERRUPTED", "CANCELLED")
                            ):
                                t_cmd = str(tr.get("command") or "").strip()
                                if t_cmd and not re.fullmatch(r"(?:please\s+|pls\s+|plz\s+)?(?:try\s+again|retry|redo)[.!?]*", t_cmd, re.IGNORECASE):
                                    retry_cmd = t_cmd
                                    break
                except Exception:
                    retry_cmd = ""
                if retry_cmd:
                    effective_command = retry_cmd
                    emit({"type": "task_stage", "stage": "understanding", "message": f"Retrying previous request: {retry_cmd[:64]}..."})
            if pending_clarification and pending_clarification.get("original_command"):
                orig = str(pending_clarification["original_command"]).strip()
                choices = [str(c).strip() for c in (pending_clarification.get("choices") or []) if str(c).strip()]
                if self._should_consume_clarification(effective_command, choices):
                    clarification_consumed = True
                    reply_clean = effective_command
                    if choices and reply_clean.isdigit() and 1 <= int(reply_clean) <= len(choices):
                        reply_clean = choices[int(reply_clean) - 1]
                    orig_fmt = str(pending_clarification.get("formatting") or "").strip()
                    effective_command = f"{orig} (Focus specifically on: {reply_clean})"
                    if orig_fmt and orig_fmt.lower() not in effective_command.lower():
                        effective_command = f"{effective_command}\nFormatting requirement: {orig_fmt}"
                    if not attachments and pending_clarification.get("attachments"):
                        attachments = list(pending_clarification.get("attachments") or [])
                    if conversation_id:
                        try:
                            db.update_conversation(conversation_id, pending_clarification={}, bump_activity=False)
                        except Exception:
                            pass
                elif conversation_id:
                    try:
                        db.update_conversation(conversation_id, pending_clarification={}, bump_activity=False)
                    except Exception:
                        pass

            emit({"type": "task_stage", "stage": "understanding", "message": "Understanding your request..."})
            # Zero-latency shortcut for standalone offline math/time commands (avoids heavy DB context scans)
            if not attachments and not extra_context and not pending_clarification:
                fast_pre = classify_intent(effective_command, has_attachments=False)
                if fast_pre.kind in ("deterministic_time", "deterministic_math"):
                    fast_ctr = build_task_contract(
                        effective_command,
                        context_text="",
                        context_bundle=None,
                        attachments=[],
                        inference_manager=self.inference,
                        requested_mode=requested_mode,
                    )
                    if fast_ctr.fast_path.get("kind") in ("deterministic_time", "deterministic_math"):
                        ans = fast_ctr.fast_path["answer"]
                        dur = int((time.perf_counter() - t0) * 1000)
                        emit({"type": "final_answer", "content": ans})
                        return ExecutionResult(
                            command=effective_command,
                            success=True,
                            summary=ans,
                            final_output=ans,
                            total_duration_ms=dur,
                            timings={"total_ms": dur, "inference_calls": 0},
                            contract=fast_ctr.to_dict(),
                            response_mode=fast_ctr.response_mode,
                        )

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

            env_hints = []
            try:
                if hasattr(db, "get_relevant_env_hints"):
                    env_hints = db.get_relevant_env_hints(effective_command, limit=4)
            except Exception:
                env_hints = []
            lessons = []
            try:
                if hasattr(db, "get_relevant_lessons"):
                    lessons = db.get_relevant_lessons(effective_command, limit=3)
            except Exception:
                lessons = []
            att_ctx = str(att_bundle.get("context_text") or "")
            reference_context = self._format_non_authoritative_context(
                isolated_bundle, att_ctx, env_hints=env_hints, lessons=lessons
            )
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
            _excl_dns = set(contract.exclusions or [])
            if (contract.constraints or {}).get("do_not_send") or ("send_message" in _excl_dns) or ("do_not_send" in _excl_dns):
                ctx.op_context["do_not_send"] = True
                ctx.op_context["prepare_only"] = True
            if att_bundle.get("sources"):
                contract.sources = list(att_bundle["sources"]) + [
                    s for s in (contract.sources or [])
                    if s.get("kind") != "attached_file"
                ]
            if (att_bundle.get("manifest") or {}).get("expected_items"):
                contract.coverage = dict(att_bundle["manifest"])
            ctx.contract = contract

            # Tier num_ctx deterministically once at task start (locked per task for KV-cache stability)
            req_m_l = str(requested_mode or "auto").strip().lower()
            is_heavy_ctx = (
                len(effective_attachments) >= 2
                or len(att_ctx) >= 2800
                or contract.intent in (IntentCategory.COMBINED_WORKFLOW, IntentCategory.DOCUMENT_CREATION, IntentCategory.CODE_GENERATION)
                or len(effective_command.split()) >= 28
            )
            ctx.task_demand = (
                "quick" if (req_m_l == "quick" and not effective_attachments and not contract.allowed_tools)
                else ("heavy" if is_heavy_ctx else "normal")
            )
            # Reuse warm session num_ctx if the model is already loaded to avoid mid-session VRAM reload (~15s)
            _warm_ctx = getattr(self.inference, "_session_ctx", None)
            _warm_model = getattr(self.inference, "_active_model_in_session", "")
            p_cfg = self._inference_profile_dict(ctx.task_demand)
            if _warm_model and isinstance(_warm_ctx, int) and _warm_ctx >= 4096 and ctx.task_demand in ("normal", "heavy"):
                ctx.locked_num_ctx = max(_warm_ctx, int(p_cfg.get("num_ctx") or 4096)) if ctx.task_demand == "heavy" else _warm_ctx
            elif p_cfg.get("num_ctx"):
                ctx.locked_num_ctx = int(p_cfg["num_ctx"])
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
            if contract.fast_path.get("kind") == "deterministic_undo":
                from safety.rollback import revert_rollback_op
                latest_op = db.get_latest_undo() if hasattr(db, "get_latest_undo") else None
                if not latest_op:
                    ans = "There are no pending file operations to undo in the Rollback Journal."
                    ok_u, err_u = True, ""
                else:
                    ok_u, msg_u = revert_rollback_op(latest_op)
                    if ok_u and hasattr(db, "mark_undo_reverted"):
                        db.mark_undo_reverted(str(latest_op.get("id") or ""))
                    ans = f"Reverted: **{msg_u}**." if ok_u else f"Could not revert latest operation: {msg_u}"
                    err_u = "" if ok_u else msg_u
                self._push_activity(ctx, emit, "Reverted latest operation" if ok_u else "Rollback skipped", "completed" if ok_u else "failed")
                dur = int((time.perf_counter() - t0) * 1000)
                emit({"type": "final_answer", "content": ans})
                return ExecutionResult(
                    command=effective_command,
                    success=ok_u,
                    summary=ans,
                    final_output=ans,
                    error=err_u,
                    total_duration_ms=dur,
                    timings={"total_ms": dur, "inference_calls": 0},
                    activity=list(ctx.activity),
                    contract=contract.to_dict(),
                    response_mode=contract.response_mode,
                )

            if contract.fast_path.get("kind") == "deterministic_routine":
                r_name = str(contract.fast_path.get("routine_name") or effective_command).strip()
                r_match = db.match_routine(r_name) if hasattr(db, "match_routine") else None
                if not r_match and hasattr(db, "list_workflows"):
                    for wf in db.list_workflows() or []:
                        if r_name.lower() in str(wf.get("name") or "").lower():
                            r_match = {"workflow": wf, "params": {}}
                            break
                if r_match and (r_match.get("workflow") or {}).get("steps"):
                    done_replay, replay_res, _ = self._try_execute_procedural_routine(
                        command=effective_command,
                        match=r_match,
                        ctx=ctx,
                        contract=contract,
                        rec_engine=rec_engine,
                        emit=emit,
                    )
                    if done_replay and replay_res is not None:
                        return replay_res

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
                for k in ("app_name", "arrangement", "wallpaper", "mode", "amount"):
                    if fp_d.get(k) not in (None, ""):
                        da_args[k] = fp_d[k]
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
                IntentCategory.BROWSER_OPERATION,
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
            # ── Multi-Template Disambiguation Gate (Item 20) ─────────────────
            if doc_spec is not None and contract.intent != IntentCategory.COMBINED_WORKFLOW:
                m_tpl_ask = re.search(r"\busing\s+(?:the\s+|my\s+)?[\"']?([A-Za-z0-9_\-\s]{2,48}?)[\"']?\s+template\b", effective_command, re.IGNORECASE)
                if m_tpl_ask and hasattr(db, "list_templates"):
                    q_tpl = m_tpl_ask.group(1).strip().lower()
                    all_tpls = [t for t in (db.list_templates(doc_type=doc_spec.doc_type) or []) if q_tpl in str(t.get("name") or "").lower()]
                    exact_tpl = [t for t in all_tpls if str(t.get("name") or "").strip().lower() == q_tpl]
                    if len(all_tpls) >= 2 and not exact_tpl:
                        t_choices = [f"Use {t['name']} template" for t in all_tpls[:6] if t.get("name")]
                        clar_msg = f"I found {len(all_tpls)} saved `{doc_spec.doc_type.upper()}` templates matching '{m_tpl_ask.group(1).strip()}'. Which one should I use?"
                        emit({"type": "final_answer", "content": clar_msg})
                        return ExecutionResult(
                            command=effective_command,
                            success=True,
                            summary="Requested template selection.",
                            final_output=clar_msg,
                            needs_clarification=True,
                            pending_clarification={
                                "original_command": effective_command,
                                "choices": t_choices,
                                "attachments": effective_attachments,
                                "formatting": contract.formatting,
                                "constraints": dict(contract.constraints or {}),
                            },
                            total_duration_ms=int((time.perf_counter() - t0) * 1000),
                            timings={"total_ms": int((time.perf_counter() - t0) * 1000), "inference_calls": 0},
                            contract=contract.to_dict(),
                            response_mode=ResponseMode.CLARIFICATION,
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

            # ── Pure Streaming Chat / Explanation / Code-Gen / Keyless Web Grounding ──
            _use_fast_web_research = False
            if ctx.web_search_enabled and contract.intent == IntentCategory.WEB_RESEARCH:
                from core.web_research import should_use_web_grounding
                _use_fast_web_research = should_use_web_grounding(
                    effective_command,
                    contract,
                    web_search_enabled=ctx.web_search_enabled,
                    has_attachments=bool(effective_attachments),
                )
            if (not contract.allowed_tools or _use_fast_web_research) and contract.fast_path.get("kind") != "direct_document":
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
                wf_meta = routine_match.get("workflow") or {}
                wf_steps = wf_meta.get("steps") or []
                wf_text_l = f"{wf_meta.get('command_template') or ''} {wf_meta.get('trigger_pattern') or ''}".lower()
                is_auto_brittle = bool(wf_meta.get("auto_learned")) and (
                    any(tok in wf_text_l for tok in ("127.0.0.1", "localhost", ".local"))
                    or any(
                        str(st.get("tool_name") or "") in ("browser_control", "desktop_automation")
                        and (
                            str((st.get("params") or {}).get("action") or "").lower() in (
                                "click", "click_ref", "fill", "fill_ref", "type_text", "type_and_submit",
                                "shortcut", "hotkey", "press", "press_key", "drag", "scroll", "hover",
                                "set_text", "open_result_and_verify", "search_on_page", "som_click",
                            )
                            or any(tok in str((st.get("params") or {}).get("url") or "") for tok in ("127.0.0.1", "localhost", ".local"))
                        )
                        for st in wf_steps if isinstance(st, dict)
                    )
                )
                if not is_auto_brittle:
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

            # ── Multi-Goal Task Graph Decomposition & Checkpointed Execution ──
            # Keep single-session live OS/browser/media/communication workflows unified in one loop
            # so active op_context, element refs, and tool-steering invariants never fragment across sub-goals.
            is_single_session_live_op = (
                not effective_attachments
                and contract.intent in (
                    IntentCategory.DESKTOP_OPERATION,
                    IntentCategory.BROWSER_OPERATION,
                    IntentCategory.MEDIA_PLAYBACK,
                    IntentCategory.COMMUNICATION,
                )
            )
            subgoals = []
            if not is_single_session_live_op:
                from core.task_graph import decompose_compound_command
                subgoals = decompose_compound_command(
                    effective_command,
                    has_attachments=bool(effective_attachments),
                    inference=self.inference if len(effective_command.split()) >= 22 else None,
                )
            if len(subgoals) >= 2:
                return self._execute_task_graph(
                    command=effective_command,
                    subgoals=subgoals,
                    ctx=ctx,
                    attachments=effective_attachments,
                    ctx_snippet=reference_context,
                    rec_engine=rec_engine,
                    emit=emit,
                    contract=contract,
                    history_messages=history_messages,
                )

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


    @staticmethod
    def _build_trusted_meta(ctx: _ExecutionContext) -> dict[str, Any]:
        """Construct immutable trusted runtime policy metadata solely from orchestrator state."""
        contract = ctx.contract
        default_hl: Optional[bool] = ctx.browser_headless
        try:
            ctrl_mode = str(db.get_pref("control_mode", "isolated") or "isolated").lower().strip()
        except Exception:
            ctrl_mode = "isolated"
        if ctrl_mode not in ("isolated", "physical", "background"):
            ctrl_mode = "isolated"
        if default_hl is None and contract is not None:
            if contract.intent in (
                IntentCategory.COMMUNICATION,
                IntentCategory.BROWSER_OPERATION,
                IntentCategory.MEDIA_PLAYBACK,
                IntentCategory.COMBINED_WORKFLOW,
            ):
                default_hl = (ctrl_mode == "background")
        if default_hl is True:
            exec_mode = "background"
            allow_phys = False
        elif ctrl_mode == "physical" and default_hl is False:
            exec_mode = "interactive"
            allow_phys = True
        elif default_hl is False:
            # Isolated mode: visible managed browser with ARIA's own virtual SVG cursor + UIA semantic desktop (NO OS mouse hijack!)
            exec_mode = "isolated"
            allow_phys = False
        else:
            exec_mode = "auto"
            allow_phys = (ctrl_mode == "physical")
        app_req = ""
        if contract is not None:
            fp = getattr(contract, "fast_path", None) or {}
            app_req = str(fp.get("app") or getattr(contract, "application", "") or "").lower()
        browser_ch = "chrome" if "chrome" in app_req else ("msedge" if "edge" in app_req else "")
        target_url = str(((getattr(contract, "operation_details", None) or {}).get("target_url")) or "").strip() if contract else ""
        if not target_url.lower().startswith(("http://", "https://")):
            target_url = ""
        _dns_meta = False
        if contract is not None:
            _excl_m = set(contract.exclusions or [])
            _dns_meta = bool((contract.constraints or {}).get("do_not_send") or ("send_message" in _excl_m) or ("do_not_send" in _excl_m))
        return {
            "task_id": ctx.task_id,
            "origin": ctx.op_context.get("origin", ""),
            "url": ctx.op_context.get("url", ""),
            "launch_url": target_url,
            "default_headless": default_hl,
            "execution_mode": exec_mode,
            "control_mode": ctrl_mode,
            "browser_visible": bool(exec_mode in ("interactive", "isolated")),
            "allow_physical_input": allow_phys,
            "enforce_visibility_policy": True,
            "browser_channel": browser_ch,
            "do_not_send": _dns_meta,
            "prepare_only": _dns_meta,
        }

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

        # Attach tool reference for SoM label lookup (callbacks bound strictly per-call under lock in _exec_tool_isolated)
        tool_inst = self.tools.get_tool(tool_name)

        # Contract protected invariant enforcement: exclusions (e.g. do_not_send) override model parameter guesses
        dns_err = self._check_do_not_send_violation(tool_name, validated_args, contract, ctx.op_context, tool_inst=tool_inst)
        if dns_err:
            return tool_name, ToolResult(success=False, error=dns_err), "security_blocked", validated_args, 0

        # Resolve Set-of-Mark target metadata into security context so labeled consequential marks cannot bypass do_not_send/ASK
        sec_ctx = dict(ctx.op_context)
        if contract is not None:
            _excl_s = set(contract.exclusions or [])
            if (contract.constraints or {}).get("do_not_send") or ("send_message" in _excl_s) or ("do_not_send" in _excl_s):
                sec_ctx["do_not_send"] = True
                sec_ctx["prepare_only"] = True
                ctx.op_context["do_not_send"] = True
                ctx.op_context["prepare_only"] = True
        if tool_name == "browser_control":
            ctx.op_context["_used_browser"] = True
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

        # Pre-check stale browser element refs live before popping an HITL approval dialog for a missing ref
        pre_action_l = str(validated_args.get("action") or "").strip().lower()
        pre_ref_id = str(validated_args.get("element_id") or validated_args.get("ref") or "").strip().strip("[]").lstrip("@")
        if (
            tool_name == "browser_control"
            and pre_action_l in ("click", "click_ref")
            and pre_ref_id
            and tool_inst is not None
            and isinstance(sec_ctx.get("interactive_elements"), dict)
            and sec_ctx["interactive_elements"]
            and pre_ref_id not in sec_ctx["interactive_elements"]
            and hasattr(tool_inst, "has_live_element_ref")
            and tool_inst.has_live_element_ref(pre_ref_id) is False
        ):
            stale_err = f"Unknown ref: {pre_ref_id} (stale ref no longer present in live DOM; inspect latest elements and pick a visible ref)."
            stale_data: dict[str, Any] = {"stale_ref": True, "state_changed": False, "changed": False}
            stale_out = stale_err
            # Immediately re-observe fresh live DOM refs so the next turn recovers instead of looping on stale refs.
            if hasattr(tool_inst, "has_active_page") and tool_inst.has_active_page():
                try:
                    t_obs_s = self._build_trusted_meta(ctx)
                    obs_s = self.tools.execute("browser_control", {"action": "get_state"}, trusted_meta=t_obs_s)
                    self._update_op_context(ctx, "browser_control", {"action": "get_state"}, obs_s)
                    if obs_s.output:
                        stale_data.update({k: v for k, v in (obs_s.data or {}).items() if k not in ("stale_ref",)})
                        stale_data["reobserved"] = True
                        stale_out = f"{stale_err}\nLive DOM refreshed:\n{obs_s.output}"
                except Exception:
                    pass
            return tool_name, ToolResult(success=False, error=stale_err, output=stale_out, data=stale_data), "reobserve_required" if stale_data.get("reobserved") else "locator_or_target_missing", validated_args, 0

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
        norm_ref_tid = str(
            validated_args.get("element_id")
            or validated_args.get("ref")
            or validated_args.get("control_id")
            or ""
        ).strip().strip("[]").lstrip("@")
        target_id = str(
            ctx.op_context.get("recipient")
            or ctx.op_context.get("active_chat_header")
            or validated_args.get("recipient")
            or getattr(sec, "bound_target", "")
            or norm_ref_tid
            or validated_args.get("selector")
            or validated_args.get("control_name")
            or validated_args.get("file_path")
            or validated_args.get("filename")
            or validated_args.get("url")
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
                            t_obs = self._build_trusted_meta(ctx)
                            obs_res = self.tools.execute("browser_control", {"action": "get_state"}, trusted_meta=t_obs)
                            self._update_op_context(ctx, "browser_control", {"action": "get_state"}, obs_res)
                            obs_note = f"\n{obs_res.output or obs_res.error}"
                    unc_err = f"REOBSERVE_REQUIRED: Prior consequential '{effect_cat}' action may already have committed; blind re-execution blocked.{obs_note}"
                    return tool_name, ToolResult(success=False, error=unc_err, output=unc_err, data={"duplicate_suppressed": True, "uncertain_committed": True, "reobserved": bool(obs_note)}), "reobserve_required", validated_args, 0
                dup_err = "Duplicate non-idempotent consequential action suppressed (already completed for this target & payload in current task)."
                return tool_name, ToolResult(success=False, error=dup_err, data={"duplicate_suppressed": True}), "duplicate_blocked", validated_args, 0

        # Build trusted runtime metadata ONLY from orchestrator/context (never model params)
        trusted_meta = self._build_trusted_meta(ctx)
        safe_emit_params = redact_structured({k: v for k, v in validated_args.items() if k != "content" or len(str(v)) <= 300})
        _tmeta_emit = {
            "control_mode": trusted_meta.get("control_mode", "isolated"),
            "execution_mode": trusted_meta.get("execution_mode", "auto"),
            "allow_physical_input": bool(trusted_meta.get("allow_physical_input", False)),
        }
        emit({"type": "tool_started", "step": step_num, "tool": tool_name, "params": safe_emit_params, "iteration": iteration, **_tmeta_emit})
        emit({"type": "tool_call", "step": step_num, "tool": tool_name, "params": safe_emit_params, "iteration": iteration, **_tmeta_emit})

        if not sec.allowed:
            db.log_audit("SECURITY", tool_name, sec.risk_level, "BLOCKED", sec.reason)
            err_msg = f"BLOCKED by security policy: {sec.reason}"
            emit({"type": "tool_result", "step": step_num, "tool": tool_name, "success": False, "error": err_msg})
            return tool_name, ToolResult(success=False, error=err_msg), "security_blocked", validated_args, 0

        hitl_approved = False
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
            hitl_approved = True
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

        if hitl_approved:
            trusted_meta["user_approved"] = True

        st = time.perf_counter()
        t_res = self._exec_tool_isolated(tool_name, validated_args, ctx=ctx, emit=emit, iteration=iteration, trusted_meta=trusted_meta)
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
                dns_rec_err = self._check_do_not_send_violation(
                    alt_tool, alt_clean, contract, ctx.op_context, tool_inst=self.tools.get_tool(alt_tool)
                )
                if dns_rec_err:
                    return tool_name, ToolResult(success=False, error=f"{t_res.error} | Recovery blocked: {dns_rec_err}"), "security_blocked", validated_args, dur_ms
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
                rec_trusted_meta = dict(trusted_meta)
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
                    rec_trusted_meta["user_approved"] = True
                    if getattr(sec2, "effect_fingerprint", ""):
                        ctx.auth_ledger.record_grant(
                            sec2.effect_fingerprint,
                            origin_or_app=origin_app,
                            target_identity=getattr(sec2, "bound_target", "") or target_id,
                            effect_type=getattr(sec2, "effect_type", ""),
                            reason=sec2.reason,
                        )

                emit({"type": "recovery_attempt", "step": step_num, "tool": alt_tool, "note": note})
                rec_res = self._exec_tool_isolated(alt_tool, alt_clean, ctx=ctx, emit=emit, iteration=iteration, trusted_meta=rec_trusted_meta)
                dur_ms = int((time.perf_counter() - st) * 1000)
                self._update_op_context(ctx, alt_tool, alt_clean, rec_res)
                if rec_res.success and ledger_key:
                    rec_ev_lvl = str((rec_res.data or {}).get("evidence_level") or "")
                    if effect_cat == SideEffectCategory.EXTERNAL_TRANSMIT and rec_ev_lvl == "input_issued":
                        ctx.action_ledger[ledger_key] = {"status": "uncertain_committed", "step": step_num, "tool": alt_tool, "effect_category": effect_cat, "time": time.time()}
                    elif rec_ev_lvl == "consequential_completed" or rec_res.verified or is_conseq_effect:
                        ctx.action_ledger[ledger_key] = {"status": "committed", "step": step_num, "tool": alt_tool, "effect_category": effect_cat, "time": time.time()}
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
        tool_schemas = self.tools.get_ollama_tools(scoped_names, contract=contract, include_request_tool=True)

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
        recent_call_sigs: list[str] = []
        failed_call_sigs: dict[str, str] = {}
        last_cb_error = ""
        for _rs in step_records:
            if not _rs.get("success") and _rs.get("error"):
                _re_low = str(_rs["error"]).lower()
                if any(m in _re_low for m in ("winerror 2", "cannot find the file", "unsupported", "no wallpaper matching", "invalid", "does not exist", "not found")):
                    _rs_sig = self._normalize_call_sig(str(_rs.get("tool_name") or ""), _rs.get("params") or {})
                    failed_call_sigs[_rs_sig] = str(_rs["error"])[:240]
                    last_cb_error = str(_rs["error"])[:240]
        explicit_error = ""
        tool_fail_counts: dict[str, int] = {}
        tool_last_error_class: dict[str, str] = {}
        blocked_tools: set[str] = set()
        som_attempted = False
        last_readonly_obs_sig: tuple[str, str, str] | None = None

        def _has_unsatisfied_consequential_outcome() -> bool:
            if not contract:
                return False
            conseq_keys = {"message_sent", "message_prepared", "file_verified", "code_ran", "form_submitted", "browser_action_verified", "desktop_action_verified", "operation_verified", "file_op", "media_playing", "media_paused"}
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
            if "media_playing" in req_keys:
                def _step_has_playing(st: dict[str, Any]) -> bool:
                    d = st.get("data") or {}
                    ms = d.get("media_state") if isinstance(d.get("media_state"), dict) else {}
                    return bool(
                        d.get("playing_advancing")
                        or (ms.get("has_media") and not ms.get("paused") and float(ms.get("current_time") or 0) > 0)
                        or (d.get("has_media") and not d.get("paused") and float(d.get("current_time_t2") or d.get("current_time") or 0) > 0)
                    )
                if not any(_step_has_playing(s) for s in ok_steps):
                    return True
            if "file_verified" in req_keys:
                if not any(s.get("tool_name") in ("office_suite", "file_manager") for s in ok_steps):
                    return True
            if "code_ran" in req_keys:
                if not any(s.get("tool_name") == "code_runner" for s in ok_steps):
                    return True
            if "browser_action_verified" in req_keys or "operation_verified" in req_keys:
                # If user requested saving/submitting/confirming and a visible matching button
                # on the page has not yet been clicked/activated, keep the loop running.
                cmd_low = str(getattr(contract, "raw_command", "") or "").lower()
                el_map = ctx.op_context.get("interactive_elements") if isinstance(ctx.op_context.get("interactive_elements"), dict) else {}
                wants_save_btn = any(w in cmd_low for w in ("save", "submit", "confirm", "apply"))
                if wants_save_btn and "send_message" not in (contract.exclusions or []):
                    commit_btns = [
                        v for v in el_map.values()
                        if isinstance(v, dict)
                        and str(v.get("control_kind") or v.get("role") or "").lower() == "button"
                        and any(w in str(v.get("name") or "").lower() for w in ("save", "submit", "confirm", "apply"))
                    ]
                    if commit_btns:
                        commit_ids = {str(v.get("id") or "").lstrip("@") for v in commit_btns if v.get("id")}
                        already_clicked_commit = any(
                            str((s.get("params") or {}).get("action") or "").lower() in ("click", "click_ref", "som_click", "open_result_and_verify")
                            and (
                                str((s.get("params") or {}).get("element_id") or (s.get("params") or {}).get("ref") or "").strip("[]").lstrip("@") in commit_ids
                                or str((s.get("data") or {}).get("target_ref") or "").lstrip("@") in commit_ids
                                or any(
                                    w in (
                                        str((s.get("params") or {}).get("name") or "")
                                        + " "
                                        + str(((s.get("data") or {}).get("cursor_action") or {}).get("label") or "")
                                    ).lower()
                                    for w in ("save", "submit", "confirm", "apply")
                                )
                            )
                            for s in ok_steps
                        )
                        if not already_clicked_commit:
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
            _loop_cfg = self._inference_profile_dict(ctx.task_demand, ctx.locked_num_ctx)
            _tools_toks = max(0, (len(json.dumps(tool_schemas, default=str)) + 3) // 4) if tool_schemas else 0
            _loop_budget = max(512, int(_loop_cfg.get("num_ctx") or 4096) - min(2048, int(_loop_cfg.get("num_predict") or _loop_cfg.get("max_tokens") or 1200)) - _tools_toks - 250)
            # Item 11 + Item 3: Preserve byte-identical KV-cache prefix across turns;
            # compact permanently in `messages` ONLY at epoch thresholds near `_loop_budget`
            # instead of rewriting `tool_msgs[:-1]` on every turn after Step 2.
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            tool_msg_cnt = len(tool_msgs)
            raw_est_toks = sum(max(8, (len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or "")) + 3) // 4) for m in messages)
            needs_fold = tool_msg_cnt >= 6 or (tool_msg_cnt > 2 and raw_est_toks > int(_loop_budget * 0.78))
            if needs_fold:
                messages = self._compact_tool_history(messages, keep_last=2)
                folded_msgs = list(messages)
            else:
                folded_msgs = list(messages)
            est_toks = sum(max(8, (len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or "")) + 3) // 4) for m in folded_msgs)
            if est_toks <= _loop_budget:
                if iteration > 1 and not needs_fold:
                    ctx.prefix_reused_turns += 1
                trimmed_messages = [
                    {k: v for k, v in m.items() if k not in ("_protected", "_truncatable")}
                    for m in folded_msgs
                ]
            else:
                trimmed_messages = self._trim_messages(folded_msgs, token_budget=_loop_budget)

            ctx.inference_calls += 1
            cwt_extra: dict[str, Any] = {}
            for ek, ev in (
                ("task_demand", ctx.task_demand),
                ("num_ctx_override", ctx.locked_num_ctx),
                ("requested_mode", str((contract.constraints or {}).get("requested_mode") or "auto") if contract else "auto"),
                ("temperature", 0.0),
            ):
                if ev is not None and (self._cwt_has_kw or ek in self._cwt_param_names):
                    cwt_extra[ek] = ev
            resp = self.inference.chat_with_tools(
                messages=trimmed_messages,
                tools=tool_schemas,
                complex_reasoning=False,
                cancel_event=ctx.cancel_event,
                **cwt_extra,
            )
            ctx.total_tokens += int(getattr(resp, "tokens_used", 0) or 0)
            ctx.prompt_tokens += int(getattr(resp, "prompt_tokens", 0) or 0)
            ctx.completion_tokens += int(getattr(resp, "completion_tokens", 0) or 0)
            ctx.prompt_eval_ms += int(getattr(resp, "prompt_eval_ms", 0) or 0)
            ctx.load_ms += int(getattr(resp, "load_ms", 0) or 0)
            ctx.eval_ms += int(getattr(resp, "eval_ms", 0) or 0)
            ctx.ttft_ms_sum += int(getattr(resp, "ttft_ms", 0) or 0)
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

            if not tool_calls and (resp.text or "").strip().startswith("{"):
                parsed = self._try_parse_json_tool(resp.text or "")
                if parsed:
                    tool_calls = [{"function": {"name": parsed["tool_name"], "arguments": parsed["tool_params"]}}]

            if not tool_calls:
                cand_txt = (resp.text or "").strip()
                is_op_contract = bool(
                    contract is not None
                    and scoped_names
                    and getattr(contract, "action_mode", "executable") in ("executable", "preparation", "creative")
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
                premature_continuation = bool(
                    cand_txt
                    and re.search(
                        r"\b(?:next,\s*i\s+(?:will|'ll)|now\s+i\s+(?:will|'ll)|i\s+will\s+now|"
                        r"i(?:'ll|\s+will)\s+(?:navigate|click|compose|write|open|type|fill|proceed|wait|check|switch|send|enter|submit)|"
                        r"(?:the\s+)?page\s+is\s+(?:now\s+)?loading|waiting\s+for\s+(?:the\s+)?page|once\s+it\s+loads)\b",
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
                    and missing_tool_recoveries < 3
                    and (
                        not any(s.get("success") for s in step_records)
                        or premature_refusal
                        or premature_continuation
                        or _has_unsatisfied_consequential_outcome()
                    )
                )
                if needs_tool_steer:
                    # Goal-true media handling: if contract requires media_playing, check whether player is active or still on intermediate page
                    req_outcome_keys = {o.key for o in (contract.required_outcomes or []) if o.required} if contract else set()
                    if "media_playing" in req_outcome_keys and _has_unsatisfied_consequential_outcome():
                        bc_inst = self.tools.get_tool("browser_control")
                        if bc_inst is not None and hasattr(bc_inst, "has_active_page") and bc_inst.has_active_page():
                            insp_res = bc_inst.execute({"action": "media_action", "media_action": "inspect"})
                            insp_d = insp_res.data or {}
                            if insp_d.get("has_media"):
                                if not ctx.op_context.get("_auto_media_kickoff_attempted"):
                                    ctx.op_context["_auto_media_kickoff_attempted"] = True
                                    kick_num = len(step_records) + 1
                                    kick_args = {"action": "media_action", "media_action": "play"}
                                    emit({"type": "tool_started", "step": kick_num, "tool": "browser_control", "params": kick_args, "iteration": iteration})
                                    emit({"type": "tool_call", "step": kick_num, "tool": "browser_control", "params": kick_args, "iteration": iteration})
                                    k_tool, k_res, k_status, k_exec, k_dur = self._execute_validated_tool(
                                        ctx=ctx,
                                        step_num=kick_num,
                                        tool_name="browser_control",
                                        raw_args=kick_args,
                                        emit=emit,
                                        iteration=iteration,
                                        rec_engine=rec_engine,
                                        check_contract=True,
                                        skip_duplicate_check=True,
                                    )
                                    k_data = k_res.data if isinstance(k_res.data, dict) else {}
                                    k_ms = k_data.get("media_state") if isinstance(k_data.get("media_state"), dict) else k_data
                                    k_rec = {
                                        "step_number": kick_num,
                                        "tool_name": k_tool,
                                        "params": k_exec,
                                        "success": k_res.success,
                                        "output": k_res.output or "",
                                        "error": k_res.error or "",
                                        "duration_ms": k_dur,
                                        "data": k_data,
                                        "has_active_player": bool(k_data.get("has_active_player", k_data.get("has_media"))),
                                        "media_state": k_ms,
                                        "verified": k_res.verified,
                                    }
                                    step_records.append(k_rec)
                                    emit({
                                        "type": "tool_completed" if k_res.success else "tool_failed",
                                        "step": kick_num,
                                        "tool": k_tool,
                                        "success": k_res.success,
                                        "output": (k_res.output or "")[:600],
                                        "error": k_res.error or "",
                                        "duration_ms": k_dur,
                                        "has_active_player": bool(k_data.get("has_active_player", k_data.get("has_media"))),
                                        "media_state": k_ms,
                                    })
                                    emit({
                                        "type": "tool_result",
                                        "step": kick_num,
                                        "tool": k_tool,
                                        "success": k_res.success,
                                        "output": (k_res.output or "")[:600],
                                        "error": k_res.error or "",
                                        "duration_ms": k_dur,
                                        "verified": k_res.verified,
                                        "has_active_player": bool(k_data.get("has_active_player", k_data.get("has_media"))),
                                        "media_state": k_ms,
                                    })
                                    if k_res.success and k_data.get("playing_advancing"):
                                        final_answer = (k_res.output or "Playback started and verified.") if premature_refusal else (cand_txt or k_res.output or "Playback started and verified.")
                                        break
                                    messages.append({"role": "tool", "content": k_res.output if k_res.success else f"ERROR: {k_res.error}"})
                                    missing_tool_recoveries += 1
                                    continue
                            elif missing_tool_recoveries < 3:
                                missing_tool_recoveries += 1
                                if cand_txt:
                                    messages.append({"role": "assistant", "content": cand_txt})
                                cur_obs_res = bc_inst.execute({"action": "get_state"})
                                cur_obs_txt = (cur_obs_res.output or "")[:1800] if cur_obs_res.success else ""
                                messages.append({
                                    "role": "user",
                                    "content": (
                                        "SYSTEM REMINDER: Play objective is NOT complete because has_active_player=False "
                                        "(currently on an intermediate search/channel/listing page with no <video>/<audio> player). "
                                        "Do NOT stop and do NOT call media_action yet. Click a playable_item_link (or a Videos/Live section_tab) "
                                        "from the visible viewport refs:\n" + cur_obs_txt
                                    ),
                                })
                                continue

                    missing_tool_recoveries += 1
                    if cand_txt:
                        messages.append({"role": "assistant", "content": cand_txt})
                    avail_str = ", ".join(scoped_names or [])
                    excl_note = f" Honor exclusions: {contract.exclusions}." if contract and contract.exclusions else ""
                    pay_note = f" Preserve literal payloads: {contract.literal_payloads}." if contract and getattr(contract, "literal_payloads", None) else ""
                    vision_hint = (
                        " If UI controls are missing/empty, call desktop_automation(action='som_inspect') or "
                        "desktop_automation(action='capture_and_read') to inspect the screen visually."
                        if "desktop_automation" in (scoped_names or []) else ""
                    )
                    if premature_continuation:
                        reminder_txt = (
                            f"SYSTEM REMINDER: Do NOT stop after announcing your next step. "
                            f"Continue calling the appropriate tool ({avail_str}) until the objective is actually completed and verified: "
                            f"{contract.objective}.{pay_note}{excl_note}{vision_hint} "
                            f"If genuinely blocked (e.g. login/CAPTCHA), state clearly what is blocking you."
                        )
                    else:
                        reminder_txt = (
                            f"SYSTEM REMINDER: Do NOT refuse or give hypothetical instructions. "
                            f"You have authorized local tools ({avail_str}) to execute: {contract.objective}.{pay_note}{excl_note} "
                            f"Call the appropriate tool now."
                        )
                    messages.append({"role": "user", "content": reminder_txt})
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

                # Item 12: On-demand tool discovery/loading without mutating static top system prompt prefix
                if tool_name == "request_tool":
                    req_q = str(raw_args.get("query") or "").strip()
                    already = {s["function"]["name"] for s in tool_schemas if isinstance(s, dict) and "function" in s}
                    discovered = self.tools.discover_tools(req_q, exclude=already, limit=2)
                    loaded_msgs: list[str] = []
                    forbidden_set = set(contract.forbidden_tools or []) if contract is not None else set()
                    primary_set = set((contract.allowed_tools or [])[:3]) if contract is not None else set()
                    cur_names = list(scoped_names) if scoped_names is not None else sorted(self.tools.list_tools())
                    skipped_forbidden: list[str] = []
                    for dt in discovered:
                        if dt in forbidden_set:
                            skipped_forbidden.append(dt)
                            continue
                        if dt not in cur_names:
                            if len(cur_names) >= 9:
                                # Evict oldest non-primary tool first so primary contract tools are never dropped
                                evict_idx = next((i for i, n in enumerate(cur_names) if n not in primary_set), -1)
                                if evict_idx >= 0:
                                    cur_names.pop(evict_idx)
                                    cur_names.append(dt)
                            else:
                                cur_names.append(dt)
                        if contract is not None and dt not in contract.allowed_tools:
                            contract.allowed_tools.append(dt)
                        spec_d = self.tools.get_tool_spec(dt)
                        if spec_d:
                            loaded_msgs.append(f"{dt}: {spec_d.description} (schema loaded into current tool slice)")
                    scoped_names = cur_names
                    tool_schemas = self.tools.get_ollama_tools(scoped_names, contract=contract, include_request_tool=True)
                    reply_txt = (
                        "Loaded tool(s) for active step (system prefix untouched):\n" + "\n".join(loaded_msgs)
                        if loaded_msgs
                        else (
                            f"Tool(s) blocked by active task contract exclusions: {', '.join(skipped_forbidden)}."
                            if skipped_forbidden
                            else f"No unregistered tool matched '{req_q}'. Registered tools: {', '.join(self.tools.list_tools())}"
                        )
                    )
                    messages.append({"role": "tool", "content": reply_txt})
                    continue

                if tool_name in blocked_tools:
                    err_msg = f"Tool '{tool_name}' stopped after repeated deterministic failures. Conclude or explain the failure."
                    messages.append({"role": "tool", "content": err_msg})
                    halted_by_circuit_breaker = True
                    ctx.zero_diff_streak += 1
                    if ctx.zero_diff_streak >= 2:
                        explicit_error = explicit_error or err_msg
                        final_answer = final_answer or err_msg
                        halt_loop_now = True
                        break
                    continue

                sig = self._normalize_call_sig(tool_name, raw_args)
                if sig in failed_call_sigs:
                    prev_err = failed_call_sigs[sig]
                    last_cb_error = prev_err
                    messages.append({
                        "role": "tool",
                        "content": (
                            f"FAILED CALL BLOCKED: You already ran this exact {tool_name} call and it failed deterministically ({prev_err[:180]}). "
                            "Choose a different action/tool (for OS settings use set_wallpaper/open_settings/set_theme/volume) or report the failure truthfully."
                        ),
                    })
                    halted_by_circuit_breaker = True
                    continue
                if sig == last_call_sig:
                    repeat_count += 1
                    if repeat_count >= 2:
                        messages.append({"role": "tool", "content": "STOP REPEATING identical tool call. Choose a different tool/parameters or conclude."})
                        continue
                else:
                    last_call_sig = sig
                    repeat_count = 0
                recent_call_sigs.append(sig)
                if len(recent_call_sigs) > 8:
                    recent_call_sigs.pop(0)
                if (
                    len(recent_call_sigs) >= 4
                    and recent_call_sigs[-1] == recent_call_sigs[-3]
                    and recent_call_sigs[-2] == recent_call_sigs[-4]
                    and recent_call_sigs[-1] != recent_call_sigs[-2]
                ):
                    messages.append({
                        "role": "tool",
                        "content": "CYCLE DETECTED: Alternating two-step loop blocked. Choose a concrete click/fill/select_option action using visible refs or conclude truthfully.",
                    })
                    halted_by_circuit_breaker = True
                    continue

                # Anti-stall dead-click guard: prevent repeating a known zero-navigation element ref on the same URL
                act_lower_pre = str(raw_args.get("action") or "").lower().strip()
                if tool_name == "browser_control" and act_lower_pre in ("click", "click_ref", "open_result_and_verify"):
                    cand_ref = str(raw_args.get("element_id") or raw_args.get("ref") or "").strip().strip("[]").lstrip("@")
                    if cand_ref.startswith("el-") and cand_ref[3:].isdigit():
                        cand_ref = "e" + cand_ref[3:]
                    cur_u_ctx = str(ctx.op_context.get("url") or "")
                    dead_refs = (ctx.op_context.get("dead_browser_refs") or {}).get(cur_u_ctx) or set()
                    if cand_ref and cand_ref in dead_refs:
                        blk_msg = (
                            f"DEAD CLICK BLOCKED: [{cand_ref}] already clicked on {cur_u_ctx} with navigated=False and "
                            f"has_active_player=False. Choose a different playable_item_link or section_tab (e.g. Videos/Live)."
                        )
                        emit({"type": "step_progress", "step": len(step_records) + 1, "tool": tool_name, "message": blk_msg, "iteration": iteration})
                        messages.append({"role": "tool", "content": f"ERROR: {blk_msg}"})
                        continue

                if tool_name == "browser_control" and act_lower_pre == "search_extract":
                    cur_u_se = str(ctx.op_context.get("url") or "").lower()
                    se_host = (urlparse(cur_u_se).hostname or "").lower()
                    if se_host in ("127.0.0.1", "localhost", "::1", "0.0.0.0") or se_host.endswith(".local") or any(
                        tok in cur_u_se for tok in ("127.0.0.1", "localhost", "[::1]", "0.0.0.0")
                    ):
                        se_msg = (
                            f"LOCAL SESSION GUARD: Do NOT call DuckDuckGo 'search_extract' while interacting with local app {cur_u_se}. "
                            "Use click / fill / select_option / batch / scroll on the visible [eN] refs instead."
                        )
                        emit({"type": "step_progress", "step": len(step_records) + 1, "tool": tool_name, "message": se_msg, "iteration": iteration})
                        messages.append({"role": "tool", "content": f"ERROR: {se_msg}"})
                        continue

                # Anti-loop circuit breaker:
                # 1) Never allow two consecutive read-only observations on an unchanged URL/window state.
                # 2) Never run Set-of-Mark / MAI-UI visual grounding when >= 3 labeled interactive refs exist.
                _readonly_obs_actions = {
                    "get_state", "snapshot_interactive", "extract_page", "inspect_controls",
                    "list_windows", "som_inspect", "screenshot", "capture_and_read",
                }
                _readonly_fm_ops = {"read", "list", "info", "search", "read_pdf", "exists"}
                fm_op_pre = str(raw_args.get("operation") or "").lower().strip() if tool_name == "file_manager" else ""
                if (
                    (tool_name in ("browser_control", "desktop_automation") and act_lower_pre in _readonly_obs_actions)
                    or (tool_name == "file_manager" and fm_op_pre in _readonly_fm_ops)
                ):
                    if act_lower_pre == "som_inspect" and not raw_args.get("force_som"):
                        labeled_key = "last_labeled_browser_refs" if tool_name == "browser_control" else "last_labeled_desktop_refs"
                        labeled_cnt = int(ctx.op_context.get(labeled_key) or 0)
                        if labeled_cnt >= 3:
                            som_blk = (
                                f"SET-OF-MARK BLOCKED: {labeled_cnt} labeled interactive refs are already available. "
                                "Select one directly using click / fill instead of running Set-of-Mark."
                            )
                            emit({"type": "step_progress", "step": len(step_records) + 1, "tool": tool_name, "message": som_blk, "iteration": iteration})
                            messages.append({"role": "tool", "content": f"ERROR: {som_blk}"})
                            continue

                    if tool_name == "file_manager":
                        state_key = f"{raw_args.get('filename') or raw_args.get('path') or raw_args.get('directory') or ''}"
                        obs_sig = (tool_name, fm_op_pre, state_key)
                    else:
                        state_key = (
                            str(ctx.op_context.get("url") or "")
                            if tool_name == "browser_control"
                            else f"{raw_args.get('app_name') or ctx.op_context.get('app_name') or ''}|{ctx.op_context.get('window_title') or ''}"
                        )
                        obs_sig = (tool_name, act_lower_pre, state_key)
                    if last_readonly_obs_sig == obs_sig:
                        loop_msg = (
                            f"LOOP CIRCUIT BREAKER: File/directory '{state_key or 'target'}' was already read and is unchanged; execute code_runner or another mutating step now."
                            if tool_name == "file_manager"
                            else (
                                f"LOOP CIRCUIT BREAKER: Blocked consecutive read-only '{act_lower_pre}' call on unchanged state ({state_key or 'current'}). "
                                "Every interactive action already returns the updated screen — execute a concrete action next (`click`, `fill`, `press`, `scroll`, or `navigate`) or conclude."
                            )
                        )
                        emit({"type": "step_progress", "step": len(step_records) + 1, "tool": tool_name, "message": loop_msg, "iteration": iteration})
                        messages.append({"role": "tool", "content": f"ERROR: {loop_msg}"})
                        continue
                    last_readonly_obs_sig = obs_sig
                else:
                    last_readonly_obs_sig = None

                # Auto-inject full content, validated metadata, requested save directory, and visual enrichment on office_suite calls
                if tool_name == "office_suite":
                    if last_generated_content:
                        cand = str(raw_args.get("content") or "")
                        is_ph, _ = ContentValidator.is_placeholder(cand)
                        gen_wc = len(last_generated_content.split())
                        cand_wc = len(cand.split())
                        if (not cand or is_ph or (gen_wc >= 80 and cand_wc < 40)) and not raw_args.get("rows") and not raw_args.get("slides"):
                            raw_args["content"] = last_generated_content
                    cons = (contract.constraints or {}) if contract else {}
                    save_dir = str(cons.get("save_directory") or "")
                    raw_fn = str(raw_args.get("filename") or "").strip()
                    if save_dir and raw_fn and not any(sep in raw_fn for sep in ("/", "\\", ":")):
                        raw_args["filename"] = f"{save_dir}/{raw_fn}"
                    if cons.get("short_header") and not raw_args.get("short_header"):
                        raw_args["short_header"] = cons["short_header"]
                    if cons.get("slide_count") and not raw_args.get("slide_count"):
                        raw_args["slide_count"] = cons["slide_count"]
                    if cons.get("speaker_count") and not raw_args.get("speaker_count"):
                        raw_args["speaker_count"] = cons["speaker_count"]
                    if cons.get("duration_minutes") and not raw_args.get("duration_minutes"):
                        raw_args["duration_minutes"] = cons["duration_minutes"]
                    if str(raw_args.get("doc_type") or "").lower() == "pptx" and not raw_args.get("image_queries") and not raw_args.get("images"):
                        from tools.web_images import build_grounded_visual_query
                        clean_subj = str(cons.get("clean_title") or (contract.subject if contract else "") or raw_args.get("title") or "").strip()
                        vk, vq = build_grounded_visual_query(clean_subj)
                        if vq and vk != "none":
                            raw_args["image_queries"] = [vq[:80]]

                # Normalize common desktop key-press hallucinations & prevent blind double-pasting (0 schema bloat)
                if tool_name == "desktop_automation":
                    da_act = str(raw_args.get("action") or "").lower().strip()
                    _key_aliases = {
                        "press_enter": "enter",
                        "hit_enter": "enter",
                        "enter": "enter",
                        "press_escape": "esc",
                        "escape": "esc",
                        "press_tab": "tab",
                        "tab": "tab",
                        "focus_address_bar": "ctrl+l",
                    }
                    target_da_app = str(raw_args.get("app_name") or ctx.op_context.get("app_name") or ctx.op_context.get("last_app_name") or "").strip()
                    if da_act in _key_aliases:
                        raw_args = {"action": "shortcut", "shortcut": _key_aliases[da_act], **({"app_name": target_da_app} if target_da_app else {})}
                    elif da_act == "type_and_submit":
                        cur_txt = str(raw_args.get("content") or "").strip()
                        if cur_txt:
                            last_mut = next(
                                (
                                    sr for sr in reversed(step_records)
                                    if sr.get("tool_name") == "desktop_automation" and sr.get("success")
                                    and str((sr.get("params") or {}).get("action") or "").lower()
                                    not in ("list_windows", "inspect_controls", "som_inspect", "capture_and_read")
                                ),
                                None,
                            )
                            if (
                                last_mut is not None
                                and str((last_mut.get("params") or {}).get("action") or "").lower() == "type_text"
                                and str((last_mut.get("params") or {}).get("content") or "").strip() == cur_txt
                                and not bool(last_mut.get("verified"))
                            ):
                                raw_args = {"action": "shortcut", "shortcut": "enter", **({"app_name": target_da_app} if target_da_app else {})}
                                emit({"type": "step_progress", "step": len(step_records) + 1, "tool": tool_name, "message": "Text already typed; sending Enter instead of pasting twice.", "iteration": iteration})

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
                    ctx.zero_diff_streak += 1
                    if ctx.zero_diff_streak >= 3:
                        stall_stop = f"Stopped after {ctx.zero_diff_streak} consecutive stalled/reobserve turns: {t_res.error or 'no state progress'}."
                        explicit_error = stall_stop
                        final_answer = stall_stop
                        halt_loop_now = True
                        break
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

                t_data = t_res.data if isinstance(t_res.data, dict) else {}
                perc_sum = str(t_data.get("perception_summary") or "")
                tgt_ref = str(
                    t_data.get("target_ref")
                    or exec_params.get("element_id")
                    or exec_params.get("ref")
                    or exec_params.get("control_id")
                    or exec_params.get("control_name")
                    or (f"som#{exec_params.get('som_index')}" if exec_params.get("som_index") is not None else "")
                    or ""
                )
                tgt_kind = str(t_data.get("target_kind") or "")
                delta = t_data.get("post_click_delta") if isinstance(t_data.get("post_click_delta"), dict) else {}
                dead_clk = bool(t_data.get("dead_click"))
                dead_notice = str(t_data.get("dead_click_notice") or "")
                ms_t = t_data.get("media_state") if isinstance(t_data.get("media_state"), dict) else {}
                has_pl_flag = bool(t_data.get("has_active_player", ms_t.get("has_media", t_data.get("has_media"))))
                cur_act = t_data.get("cursor_action") if isinstance(t_data.get("cursor_action"), dict) else {}
                delta_s = (
                    f"delta={delta.get('url_before', '')} -> {delta.get('url_after', '')} (nav={delta.get('navigated')}, player={delta.get('has_active_player')})"
                    if delta
                    else ""
                )
                media_s = (
                    f"media=(has_media={ms_t.get('has_media', t_data.get('has_media'))}, paused={ms_t.get('paused', t_data.get('paused'))}, currentTime={ms_t.get('current_time', t_data.get('current_time_t2', t_data.get('current_time')))})"
                    if (ms_t.get("has_media") or "has_media" in ms_t or "has_media" in t_data)
                    else ""
                )
                ref_bit = f"ref={tgt_ref}" + (f"({tgt_kind})" if tgt_kind else "") if tgt_ref else ""
                cur_bit = (
                    (f"cursor={cur_act.get('to') or cur_act.get('method') or 'target'}" + (f" ({cur_act['steps']} steps)" if cur_act.get("steps") else ""))
                    if cur_act.get("moved")
                    else ""
                )
                dead_bit = dead_notice[:160] if dead_clk and dead_notice else ""
                timeline_bits = [b for b in (perc_sum, ref_bit, delta_s, dead_bit, media_s, cur_bit) if b]
                if timeline_bits:
                    emit({
                        "type": "step_progress",
                        "step": step_num,
                        "tool": actual_tool,
                        "message": " | ".join(timeline_bits),
                        "iteration": iteration,
                        "target_kind": tgt_kind,
                        "post_click_delta": delta,
                        "dead_click": dead_clk,
                        "has_active_player": has_pl_flag,
                        "media_state": ms_t,
                    })

                rec = {
                    "step_number": step_num,
                    "tool_name": actual_tool,
                    "params": exec_params,
                    "success": t_res.success,
                    "output": t_res.output or "",
                    "error": t_res.error or "",
                    "duration_ms": dur_ms,
                    "data": t_data,
                    "perception_summary": perc_sum,
                    "target_ref": tgt_ref,
                    "target_kind": tgt_kind,
                    "post_click_delta": delta,
                    "dead_click": dead_clk,
                    "dead_click_notice": dead_notice,
                    "has_active_player": has_pl_flag,
                    "media_state": ms_t,
                    "cursor_action": cur_act,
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
                emit({
                    "type": "tool_completed" if t_res.success else "tool_failed",
                    "step": step_num,
                    "tool": actual_tool,
                    "success": t_res.success,
                    "output": (t_res.output or "")[:600],
                    "error": t_res.error or "",
                    "duration_ms": dur_ms,
                    "perception_summary": perc_sum,
                    "target_ref": tgt_ref,
                    "target_kind": tgt_kind,
                    "post_click_delta": delta,
                    "dead_click": dead_clk,
                    "dead_click_notice": dead_notice,
                    "has_active_player": has_pl_flag,
                    "media_state": ms_t,
                    "cursor_action": cur_act,
                    "control_mode": str(db.get_pref("control_mode", "isolated") or "isolated").lower().strip(),
                })
                emit({
                    "type": "tool_result",
                    "step": step_num,
                    "tool": actual_tool,
                    "success": t_res.success,
                    "output": (t_res.output or "")[:600],
                    "error": t_res.error or "",
                    "duration_ms": dur_ms,
                    "verified": t_res.verified,
                    "perception_summary": perc_sum,
                    "target_ref": tgt_ref,
                    "target_kind": tgt_kind,
                    "post_click_delta": delta,
                    "dead_click": dead_clk,
                    "dead_click_notice": dead_notice,
                    "has_active_player": has_pl_flag,
                    "media_state": ms_t,
                    "cursor_action": cur_act,
                    "control_mode": str(db.get_pref("control_mode", "isolated") or "isolated").lower().strip(),
                })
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

                if not t_res.success and t_res.error:
                    err_low_sig = t_res.error.lower()
                    if any(m in err_low_sig for m in ("winerror 2", "cannot find the file", "unsupported", "no wallpaper matching", "invalid", "does not exist", "not found", "unknown ref", "stale ref")):
                        failed_call_sigs[sig] = t_res.error[:240]
                        last_cb_error = t_res.error[:240]
                obs = redact_secrets(t_res.output if t_res.success else f"ERROR: {t_res.error}")
                obs_cap = 4200 if actual_tool == "file_manager" else (3200 if actual_tool in ("browser_control", "desktop_automation") else 2600)
                if actual_tool == "content_generator" and len(obs) > 700:
                    obs = obs[:700] + f"\n[Full {len(t_res.output)} chars cached for office_suite auto-injection.]"
                elif len(obs) > obs_cap:
                    obs = obs[:obs_cap] + "\n[... truncated ...]"

                # Stall detection & self-correcting rail: adapt at 2 zero-change actions, stop cleanly at 3
                act_lower = str(exec_params.get("action") or exec_params.get("operation") or "").lower()
                is_interactive_step = actual_tool in ("browser_control", "desktop_automation") and act_lower not in (
                    "get_state", "inspect_controls", "list_windows", "som_inspect", "screenshot", "capture_and_read"
                )
                made_progress = bool(
                    t_res.success
                    and (
                        t_data.get("state_changed") is True
                        or t_data.get("changed") is True
                        or t_data.get("navigated") is True
                        or has_pl_flag
                    )
                )
                if is_interactive_step:
                    if made_progress:
                        ctx.zero_diff_streak = 0
                    elif t_data.get("state_changed") is False or t_data.get("changed") is False or not t_res.success:
                        ctx.zero_diff_streak += 1
                    else:
                        ctx.zero_diff_streak = 0
                elif t_res.success and actual_tool not in ("browser_control", "desktop_automation"):
                    ctx.zero_diff_streak = 0

                if ctx.zero_diff_streak >= 3:
                    cur_state = str(ctx.op_context.get("url") or ctx.op_context.get("window_title") or "current state")
                    last_diag = str(t_res.error or t_data.get("dead_click_notice") or "action produced no state change")
                    stall_stop = (
                        f"Stopped after 3 consecutive actions produced zero state change on {cur_state}: {last_diag}."
                    )
                    explicit_error = stall_stop
                    final_answer = stall_stop
                    halt_loop_now = True
                    break
                elif ctx.zero_diff_streak == 2:
                    stall_hint = ""
                    labeled_key = "last_labeled_browser_refs" if actual_tool == "browser_control" else "last_labeled_desktop_refs"
                    labeled_cnt = int(ctx.op_context.get(labeled_key) or 0)
                    if (
                        not som_attempted
                        and actual_tool in ("browser_control", "desktop_automation")
                        and labeled_cnt < 3
                        and str(exec_params.get("action") or "").lower() not in ("open_app", "set_wallpaper", "list_wallpapers", "open_settings", "set_theme", "volume")
                    ):
                        som_attempted = True
                        aspec_som = self.tools.get_action_spec(actual_tool, {"action": "som_inspect"})
                        if aspec_som:
                            som_payload: dict[str, Any] = {"action": "som_inspect", "objective": command[:160]}
                            if actual_tool == "desktop_automation":
                                som_app = str(exec_params.get("app_name") or ctx.op_context.get("app_name") or ctx.op_context.get("last_app_name") or "").strip()
                                if som_app:
                                    som_payload["app_name"] = som_app
                            som_res = self.tools.execute(actual_tool, som_payload, trusted_meta=self._build_trusted_meta(ctx))
                            if som_res.success and som_res.output:
                                stall_hint = f"\nON-DEMAND SET-OF-MARK VISUAL GROUNDING (<3 accessible refs):\n{som_res.output[:1200]}"
                    obs += (
                        "\n\nSTALL DETECTED (2 consecutive zero-change actions): Adapt strategy immediately — "
                        "dismiss any modal/popup, submit with Enter or a different input/link, or scroll to reveal new content."
                        + stall_hint
                    )
                elif (
                    t_res.success
                    and actual_tool == "desktop_automation"
                    and act_lower in ("open_app", "inspect_controls")
                    and (
                        bool(t_data.get("needs_visual_grounding"))
                        or (t_data.get("labeled_control_count") == 0 and "no named controls" in obs.lower())
                        or "(no named controls found)" in obs.lower()
                    )
                    and not str((exec_params.get("app_name") or "")).lower().startswith("ms-settings:")
                ):
                    if not som_attempted:
                        som_attempted = True
                        aspec_som = self.tools.get_action_spec("desktop_automation", {"action": "som_inspect"})
                        if aspec_som:
                            som_app = str(exec_params.get("app_name") or ctx.op_context.get("app_name") or ctx.op_context.get("last_app_name") or "").strip()
                            som_args: dict[str, Any] = {"action": "som_inspect", "objective": command[:160]}
                            if som_app:
                                som_args["app_name"] = som_app
                            som_res = self.tools.execute(
                                "desktop_automation",
                                som_args,
                                trusted_meta=self._build_trusted_meta(ctx),
                            )
                            if som_res.success and som_res.output:
                                obs += f"\n\nAUTO VISION GROUNDING (0 UIA controls returned):\n{som_res.output[:1200]}"
                            else:
                                obs += (
                                    "\n\nNO ACCESSIBLE UI CONTROLS (0 refs). Do NOT type blindly into 'active window'. "
                                    "Call desktop_automation(action='capture_and_read') to inspect the screen visually before acting."
                                )
                    else:
                        obs += (
                            "\n\nNO ACCESSIBLE UI CONTROLS (0 refs). Call desktop_automation(action='capture_and_read') "
                            "or focus the target control visually before typing."
                        )

                messages.append({"role": "tool", "content": obs})

            if halt_loop_now:
                break
            if halted_by_circuit_breaker and all(not s.get("success") for s in step_records[-2:]):
                if not final_answer and last_cb_error:
                    final_answer = _friendly_error_summary(last_cb_error)
                    if not explicit_error:
                        explicit_error = last_cb_error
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
        return self._finalize_result(command, ctx, step_records, final_answer, emit=emit, timings=timings, explicit_error=explicit_error)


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
            try:
                with self._ctx_lock:
                    other_active = any(tid != ctx.task_id for tid in self._contexts)
                used_browser = bool(ctx.op_context.get("_used_browser"))
                if used_browser and not other_active:
                    bc_inst = self.tools.get_tool("browser_control") if hasattr(self.tools, "get_tool") else None
                    if bc_inst and hasattr(bc_inst, "has_active_page") and bc_inst.has_active_page():
                        bc_inst.execute({"action": "close"})
            except Exception:
                pass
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
        elif explicit_error:
            overall_ok = False
            partial_success = any_step_ok
            out_text = final_answer or _friendly_error_summary(explicit_error)
        elif not step_records and not final_answer:
            overall_ok = False
            out_text = "Task could not be completed (no actions or response generated)."
        elif not vrep.verified:
            overall_ok = False
            partial_success = any_step_ok or bool(vrep.artifacts)
            has_failed_step = any(not s.get("success") for s in step_records)
            if (
                final_answer
                and not has_failed_step
                and ("couldn't finish" in final_answer.lower() or "could not" in final_answer.lower() or "blocked" in final_answer.lower())
            ):
                out_text = final_answer
            else:
                out_text = (
                    "I couldn't complete the full request because verification flagged missing or incomplete results:\n\n"
                    + "\n".join(f"- {f}" for f in vrep.failures)
                    + "\n\nYou can retry or inspect details in the Execution Inspector."
                )
        elif not step_records and final_answer:
            overall_ok = True
            out_text = final_answer
        elif step_records and not final_answer and (not step_records[-1].get("success") or (step_records[-1].get("data") or {}).get("dead_click")):
            overall_ok = False
            partial_success = any_step_ok
            last_sr = step_records[-1]
            out_text = str(last_sr.get("error") or last_sr.get("output") or "Task ended without completing the final action.")
        else:
            overall_ok = all_steps_ok
            partial_success = any_step_ok and not all_steps_ok
            if not final_answer:
                last_ok = next((s for s in reversed(step_records) if s.get("success")), None)
                out_text = last_ok["output"] if last_ok else "Task completed."
            else:
                out_text = final_answer

        out_text = sanitize_model_output(out_text)
        try:
            from tools.desktop_hud import desktop_hud
            desktop_hud.hide_status()
        except Exception:
            pass
        final_timings.setdefault("prompt_tokens", ctx.prompt_tokens)
        final_timings.setdefault("completion_tokens", ctx.completion_tokens)
        final_timings.setdefault("prompt_eval_ms", ctx.prompt_eval_ms)
        final_timings.setdefault("load_ms", ctx.load_ms)
        final_timings.setdefault("eval_ms", ctx.eval_ms)
        final_timings.setdefault("ttft_ms_sum", ctx.ttft_ms_sum)
        final_timings.setdefault("tokens_per_sec", ctx.last_tps)
        final_timings.setdefault("prefix_reused_turns", ctx.prefix_reused_turns)
        if ctx.had_takeover:
            final_timings["resumed_from_takeover"] = True
        self._maybe_learn_procedural_routine(command, ctx, step_records, overall_ok)
        # Item 14: Learn verified environment & recovery hints cleanly into SQLite
        if overall_ok and hasattr(db, "save_env_hint"):
            try:
                for sr in step_records:
                    if not sr.get("success"):
                        continue
                    t_nm = str(sr.get("tool_name") or "")
                    dat = sr.get("data") if isinstance(sr.get("data"), dict) else {}
                    if t_nm == "desktop_automation" and dat.get("exe") and sr.get("params", {}).get("app_name"):
                        app_k = str(sr["params"]["app_name"]).strip().lower()
                        db.save_env_hint("app_path", app_k, f"{app_k} opens via {dat['exe']}", metadata={"exe": dat["exe"]})
                    elif t_nm in ("office_suite", "file_manager") and dat.get("file_path"):
                        fp_p = Path(str(dat["file_path"]))
                        if fp_p.parent.name in ("Desktop", "Documents", "Downloads"):
                            db.save_env_hint("preferred_folder", fp_p.parent.name.lower(), f"Verified saving into {fp_p.parent}", metadata={"dir": str(fp_p.parent)})
            except Exception:
                pass
        if not ctx.is_subgoal and ctx.conversation_id and hasattr(db, "update_conversation_rolling_state"):
            try:
                roll_update: dict[str, Any] = {
                    "last_task_id": ctx.task_id,
                    "last_command": command[:1500],
                    "last_outcome": vrep.overall_status if (vrep.checks or vrep.outcomes) else ("completed" if overall_ok else "failed"),
                }
                if overall_ok:
                    roll_update["active_topic"] = (ctx.contract.topic or ctx.contract.subject or "") if ctx.contract else ""
                    roll_update["last_error"] = ""
                    roll_update["recent_artifacts"] = [
                        {"name": a.get("name") or "", "path": a.get("file_path") or "", "type": a.get("artifact_type") or ""}
                        for a in (vrep.artifacts or [])[:4] if isinstance(a, dict)
                    ]
                else:
                    roll_update["last_error"] = (explicit_error or "; ".join(vrep.failures) or "Task failed")[:400]
                db.update_conversation_rolling_state(ctx.conversation_id, roll_update)
            except Exception:
                pass
        chips = list(ctx.action_chips or self._build_contextual_action_chips(out_text, ctx.contract, vrep.artifacts, list(ctx.components)))
        ctx.action_chips = chips
        summary = vrep.summary if (vrep.checks or vrep.outcomes) else (out_text[:180] if overall_ok else "Task incomplete")
        err_text = "" if overall_ok else (explicit_error or "; ".join(vrep.failures) or "Task failed")
        emit({
            "type": "final_answer",
            "content": out_text,
            "verified": vrep.verified,
            "artifacts": vrep.artifacts,
            "components": list(ctx.components),
            "activity": list(ctx.activity),
            "action_chips": chips,
            "task_graph": list(ctx.task_graph),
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
            task_graph=list(ctx.task_graph),
            action_chips=chips,
        )

    @staticmethod
    def _build_contextual_action_chips(
        final_text: str,
        contract: TaskContract | None,
        artifacts: list[dict[str, Any]] | None,
        components: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        """Generate 2 to 4 relevant one-tap contextual action chips beneath an assistant reply."""
        chips: list[dict[str, Any]] = []
        txt = str(final_text or "")
        if not txt or len(txt.strip()) < 30:
            return chips
        arts = [a for a in (artifacts or []) if isinstance(a, dict)]
        comps = [c for c in (components or []) if isinstance(c, dict)]

        m_code = re.search(r"```(python|py|c|cpp|c\+\+|powershell|ps1)\n([\s\S]+?)```", txt, re.IGNORECASE)
        if m_code:
            lang_raw = m_code.group(1).lower()
            lang_norm = "python" if lang_raw in ("python", "py") else ("powershell" if lang_raw in ("powershell", "ps1") else ("cpp" if lang_raw in ("cpp", "c++") else "c"))
            chips.append({"id": "run_sandbox", "label": "Run in Sandbox", "action": "run_code", "language": lang_norm, "code": m_code.group(2)})

        has_math = bool(re.search(r"\$\$[\s\S]+?\$\$|\$[^$\n]{2,80}\$", txt)) or (contract and contract.intent == IntentCategory.MATHEMATICAL_COMPUTATION)
        if has_math and not any(c.get("type") in ("interactive_widget", "math_graph") for c in comps):
            chips.append({"id": "plot_interactively", "label": "Plot Interactively", "action": "prompt", "prompt": "Plot the main equation from your previous response interactively in ARIA Canvas"})

        if not arts and len(txt.split()) >= 45 and not (contract and contract.intent in (IntentCategory.BROWSER_OPERATION, IntentCategory.DESKTOP_OPERATION)):
            chips.append({"id": "turn_into_ppt", "label": "Turn into PPT", "action": "prompt", "prompt": "Turn your previous response into a clean PowerPoint presentation"})
            chips.append({"id": "save_as_pdf", "label": "Save as PDF", "action": "prompt", "prompt": "Save your previous response as a Studio PDF document"})
            chips.append({"id": "export_word", "label": "Export to Word", "action": "prompt", "prompt": "Export your previous response as a formatted Word document"})
        elif len(txt.split()) >= 45:
            chips.append({"id": "open_studio", "label": "Edit in Studio", "action": "open_studio_markdown"})
        return chips[:4]

    def _execute_task_graph(
        self,
        *,
        command: str,
        subgoals: list[Any],
        ctx: _ExecutionContext,
        attachments: list[dict[str, Any]],
        ctx_snippet: str,
        rec_engine: RecoveryEngine,
        emit: Callable[[dict[str, Any]], None],
        contract: TaskContract,
        history_messages: list[dict[str, str]] | None = None,
        start_from_index: int = 1,
    ) -> ExecutionResult:
        """Execute a decomposed multi-goal task graph sequentially with checkpoints and single-step retry support."""
        from core.task_graph import format_upstream_checkpoint_context

        t0 = ctx.started_at
        graph_dicts = [sg.to_dict() for sg in subgoals]
        ctx.task_graph = graph_dicts

        def _sync_graph() -> None:
            ctx.task_graph = [sg.to_dict() for sg in subgoals]
            if ctx.task_id and hasattr(db, "save_task_graph"):
                db.save_task_graph(ctx.task_id, {"command": command, "subgoals": ctx.task_graph, "attachments": attachments})
            emit({"type": "task_graph_update", "task_id": ctx.task_id, "subgoals": ctx.task_graph})

        _sync_graph()
        emit({
            "type": "plan_ready",
            "steps": [
                {
                    "step": sg.index,
                    "title": sg.title,
                    "tool": (sg.tools[0] if (sg.tools and sg.domain != "general") else sg.domain),
                }
                for sg in subgoals
            ],
        })

        parent_req_mode = str(((contract.constraints or {}).get("requested_mode")) or "auto").strip().lower()
        parent_is_exec = str(getattr(contract, "action_mode", "") or "").lower() in ("executable", "preparation")
        parent_forbidden = set(getattr(contract, "forbidden_tools", []) or [])

        all_steps: list[dict[str, Any]] = []
        collected_outputs: list[str] = []
        last_err = ""
        for sg in subgoals:
            if sg.index < start_from_index and sg.status == "completed":
                if sg.checkpoint.get("summary"):
                    collected_outputs.append(f"**{sg.title}:** {sg.checkpoint['summary']}")
                continue

            if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
                return self._finalize_result(command, ctx, all_steps, "", cancelled=True, emit=emit)

            sg.status = "running"
            sg.error = ""
            _sync_graph()
            self._push_activity(ctx, emit, f"Sub-goal {sg.index}/{len(subgoals)}: {sg.title}", "running")

            cp_ctx = format_upstream_checkpoint_context(subgoals, sg.index)
            sub_ctx_snippet = "\n\n".join(p for p in (ctx_snippet, cp_ctx) if p)
            upstream_atts = list(attachments)
            for prev_sg in subgoals[: sg.index - 1]:
                for art in (prev_sg.checkpoint or {}).get("artifacts") or []:
                    fp = str(art.get("file_path") or "")
                    if fp and Path(fp).is_file() and not any(a.get("path") == fp for a in upstream_atts):
                        upstream_atts.append({"name": Path(fp).name, "path": fp})

            sg_req_mode = parent_req_mode
            if sg_req_mode == "auto" and parent_is_exec and sg.domain in ("desktop_os", "browser_web", "file_manage", "code_exec"):
                sg_req_mode = "operate"

            sub_contract = build_task_contract(
                sg.objective,
                context_text=sub_ctx_snippet,
                attachments=upstream_atts,
                inference_manager=self.inference,
                requested_mode=sg_req_mode,
            )
            # Never allow an operational sub-goal inside an executable task graph to downgrade into tool-free chat.
            sg_allowed_pool = [t for t in (sg.tools or []) if t not in parent_forbidden]
            if sg_allowed_pool and not sub_contract.allowed_tools and (
                sg.domain in ("desktop_os", "browser_web", "file_manage", "code_exec", "document_create", "visualize", "math_solve")
                or (parent_is_exec and sg_req_mode == "operate")
            ):
                sub_contract.allowed_tools = list(sg_allowed_pool[:8])
                sub_contract.forbidden_tools = [t for t in (sub_contract.forbidden_tools or []) if t not in set(sub_contract.allowed_tools)]
                sub_contract.tool_budget = min(8, len(sub_contract.allowed_tools))
                if sub_contract.action_mode not in ("executable", "preparation", "creative"):
                    sub_contract.action_mode = "executable"
                if sub_contract.response_mode in (ResponseMode.SHORT_ANSWER, ResponseMode.DETAILED_EXPLANATION, ResponseMode.CLARIFICATION):
                    sub_contract.response_mode = ResponseMode.ACTION_RESULT
                if not any(o.key not in ("answer_streamed", "explanation_delivered", "clarification_requested") for o in (sub_contract.required_outcomes or [])):
                    sub_contract.required_outcomes = [OutcomeRequirement("operation_verified", f"Sub-goal '{sg.title}' executed and verified")]
            elif sg.tools and sub_contract.allowed_tools:
                merged_tools = list(dict.fromkeys([t for t in sg.tools if t in sub_contract.allowed_tools] + list(sub_contract.allowed_tools)))[:8]
                sub_contract.allowed_tools = merged_tools
                sub_contract.tool_budget = min(8, len(merged_tools) or 8)

            sub_ctx = _ExecutionContext(
                task_id=f"{ctx.task_id}-{sg.id}",
                conversation_id=ctx.conversation_id,
                cancel_event=ctx.cancel_event,
                pause_event=ctx.pause_event,
                contract=sub_contract,
                task_demand=ctx.task_demand,
                locked_num_ctx=ctx.locked_num_ctx,
                browser_headless=ctx.browser_headless,
                web_search_enabled=ctx.web_search_enabled,
                web_search_images=ctx.web_search_images,
                auth_ledger=ctx.auth_ledger,
                is_subgoal=True,
            )
            doc_sp = sub_contract.fast_path.get("spec") if sub_contract.fast_path.get("kind") == "direct_document" else None
            st_sg = time.perf_counter()
            if doc_sp is not None:
                sub_res = self._execute_direct_document_pipeline(sg.objective, doc_sp, sub_ctx, sub_ctx_snippet, rec_engine, emit)
            elif not sub_contract.allowed_tools and sub_contract.intent not in (IntentCategory.COMBINED_WORKFLOW,):
                sub_res = self._execute_streaming_chat_or_canvas(sg.objective, sub_contract, sub_ctx, sub_ctx_snippet, emit=emit, history_messages=history_messages)
            else:
                sub_res = self._run_autonomous_loop(
                    sg.objective, sub_ctx, upstream_atts, sub_ctx_snippet, rec_engine, emit,
                    contract=sub_contract, history_messages=history_messages,
                )
            sg.duration_ms = int((time.perf_counter() - st_sg) * 1000)
            st_tim = sub_res.timings if isinstance(sub_res.timings, dict) else {}
            ctx.inference_calls += sub_ctx.inference_calls or int(st_tim.get("inference_calls", 0) or 0)
            ctx.total_tokens += sub_ctx.total_tokens or int(st_tim.get("tokens_used", 0) or 0)
            ctx.prompt_tokens += sub_ctx.prompt_tokens or int(st_tim.get("prompt_tokens", 0) or 0)
            ctx.completion_tokens += sub_ctx.completion_tokens or int(st_tim.get("completion_tokens", 0) or 0)
            ctx.prompt_eval_ms += sub_ctx.prompt_eval_ms or int(st_tim.get("prompt_eval_ms", 0) or 0)
            ctx.load_ms += sub_ctx.load_ms or int(st_tim.get("load_ms", 0) or 0)
            ctx.eval_ms += sub_ctx.eval_ms or int(st_tim.get("eval_ms", 0) or 0)
            ctx.ttft_ms_sum += sub_ctx.ttft_ms_sum or int(st_tim.get("ttft_ms_sum", 0) or 0)
            ctx.prefix_reused_turns += sub_ctx.prefix_reused_turns
            eff_tps = sub_ctx.last_tps or float(st_tim.get("tokens_per_sec", 0.0) or 0.0)
            if eff_tps > 0:
                ctx.last_tps = eff_tps
            ctx.components.extend(sub_res.components or [])
            for sr in (sub_res.steps or []):
                sr_copy = dict(sr)
                sr_copy["step_number"] = len(all_steps) + 1
                all_steps.append(sr_copy)

            if sub_res.cancelled:
                sg.status = "failed"
                sg.error = "Cancelled"
                _sync_graph()
                return self._finalize_result(command, ctx, all_steps, "", cancelled=True, emit=emit)

            if sub_res.success:
                sg.status = "completed"
                sg.checkpoint = {
                    "artifacts": list(sub_res.artifacts or []),
                    "summary": str(sub_res.summary or "")[:240],
                    "output_excerpt": str(sub_res.final_output or "")[:600],
                }
                if sub_res.final_output:
                    collected_outputs.append(f"### Step {sg.index}: {sg.title}\n{sub_res.final_output}")
                self._push_activity(ctx, emit, f"Sub-goal {sg.index}/{len(subgoals)}: {sg.title}", "completed")
            else:
                sg.status = "failed"
                sg.error = str(sub_res.error or "Sub-goal failed")[:300]
                last_err = sg.error
                self._push_activity(ctx, emit, f"Sub-goal {sg.index}/{len(subgoals)}: {sg.title}", "failed", sg.error)
                _sync_graph()
                partial_ans = "\n\n".join(collected_outputs) + f"\n\n> **Paused at Step {sg.index} ({sg.title}):** {sg.error}. Use **Retry Step {sg.index}** without re-running completed earlier steps."
                return self._finalize_result(command, ctx, all_steps, partial_ans.strip(), emit=emit, explicit_error=sg.error)
            _sync_graph()

        final_graph_out = "\n\n".join(collected_outputs).strip() or "All sub-goals completed and verified."
        return self._finalize_result(
            command, ctx, all_steps, final_graph_out, emit=emit,
            timings={
                "total_ms": int((time.perf_counter() - t0) * 1000),
                "inference_calls": ctx.inference_calls,
                "tokens_used": ctx.total_tokens,
                "prompt_tokens": ctx.prompt_tokens,
                "completion_tokens": ctx.completion_tokens,
                "prompt_eval_ms": ctx.prompt_eval_ms,
                "prefix_reused_turns": ctx.prefix_reused_turns,
                "tokens_per_sec": ctx.last_tps,
            },
        )

    def retry_task_step(
        self,
        task_id: str,
        step_id: str,
        *,
        edited_objective: str = "",
        event_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> ExecutionResult:
        """Retry/edit a single failed/target sub-goal from saved checkpoints without re-running earlier completed steps."""
        from core.task_graph import SubGoal

        rec = db.get_task_record(task_id) if hasattr(db, "get_task_record") else None
        tg = (rec or {}).get("task_graph") or {}
        raw_sgs = list(tg.get("subgoals") or [])
        if not raw_sgs:
            return ExecutionResult(command="", success=False, error=f"No task graph checkpoint saved for task '{task_id}'.")

        valid_sg_fields = {f.name for f in dataclass_fields(SubGoal)}
        subgoals = [
            SubGoal(**{k: v for k, v in item.items() if k in valid_sg_fields})
            for item in raw_sgs
            if isinstance(item, dict)
        ]
        target = next((sg for sg in subgoals if sg.id == step_id or str(sg.index) == str(step_id)), None)
        if target is None:
            return ExecutionResult(command=str(tg.get("command") or ""), success=False, error=f"Sub-goal '{step_id}' not found.")

        if edited_objective.strip():
            target.objective = edited_objective.strip()
            target.title = edited_objective.strip()[:64]
        for sg in subgoals:
            if sg.index >= target.index:
                sg.status = "pending"
                sg.error = ""
                sg.checkpoint = {}

        orig_cmd = str(tg.get("command") or (rec or {}).get("command") or target.objective)
        conv_id = str((rec or {}).get("conversation_id") or "")
        atts = list(tg.get("attachments") or [])
        cancel_ev = threading.Event()
        # Load conversation context safely for the retried sub-goal
        retry_ctx_snippet = ""
        retry_history: list[dict[str, str]] = []
        if conv_id:
            try:
                if hasattr(db, "get_conversation_messages"):
                    msgs = db.get_conversation_messages(conv_id) or []
                    retry_history = [
                        {"role": str(m.get("role") or ""), "content": str(m.get("content") or "")}
                        for m in msgs[-6:]
                        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")
                    ]
                if hasattr(db, "get_context_bundle"):
                    cb = db.get_context_bundle(target.objective, conversation_id=conv_id)
                    if isinstance(cb, dict):
                        retry_ctx_snippet = self._format_non_authoritative_context(cb)
            except Exception:
                pass
        # Verify against the retried sub-goal objective (not the full unretried compound command)
        retry_req_mode = "operate" if target.domain in ("desktop_os", "browser_web", "file_manage", "code_exec") else "auto"
        retry_contract = build_task_contract(
            target.objective,
            context_text=retry_ctx_snippet,
            attachments=atts,
            inference_manager=self.inference,
            requested_mode=retry_req_mode,
            cancel_event=cancel_ev,
        )
        ctx = _ExecutionContext(
            task_id=task_id,
            conversation_id=conv_id,
            cancel_event=cancel_ev,
            pause_event=threading.Event(),
            contract=retry_contract,
        )
        emit = event_callback or (lambda _e: None)
        ctx_lock = getattr(self, "_ctx_lock", None)
        contexts = getattr(self, "_contexts", None)
        if ctx_lock is not None and isinstance(contexts, dict):
            with ctx_lock:
                contexts[ctx.task_id] = ctx
        try:
            return self._execute_task_graph(
                command=orig_cmd,
                subgoals=subgoals,
                ctx=ctx,
                attachments=atts,
                ctx_snippet=retry_ctx_snippet,
                rec_engine=RecoveryEngine(self.inference),
                emit=emit,
                contract=ctx.contract,
                history_messages=retry_history,
                start_from_index=target.index,
            )
        finally:
            if hasattr(self, "_cleanup_temp_screenshots"):
                try:
                    self._cleanup_temp_screenshots()
                except Exception:
                    pass
            if ctx_lock is not None and isinstance(contexts, dict):
                with ctx_lock:
                    contexts.pop(ctx.task_id, None)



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
    task_graph: list[dict[str, Any]] = field(default_factory=list)
    action_chips: list[dict[str, Any]] = field(default_factory=list)
    web_sources: list[dict[str, Any]] = field(default_factory=list)
    web_search_status: dict[str, Any] = field(default_factory=dict)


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
    load_ms: int = 0
    eval_ms: int = 0
    ttft_ms_sum: int = 0
    last_tps: float = 0.0
    prefix_reused_turns: int = 0
    routine_replayed_id: str = ""
    task_demand: str = "normal"
    locked_num_ctx: Optional[int] = None
    task_graph: list[dict[str, Any]] = field(default_factory=list)
    action_chips: list[dict[str, Any]] = field(default_factory=list)
    web_search_enabled: bool = False
    web_search_images: bool = True
    web_sources: list[dict[str, Any]] = field(default_factory=list)
    web_search_status: dict[str, Any] = field(default_factory=dict)
    is_subgoal: bool = False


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
    if "timed out" in low or "timeout" in low or "time budget" in low or "execution budget" in low or "exceeded budget" in low:
        return "The operation exceeded its execution time budget. You can retry or switch to a shorter/sectioned prompt."
    if "unresolved template" in low or "quality validation" in low or "quality verification" in low or "failed quality" in low:
        return (
            f"I couldn't finish creating the {doc_type} because some generated content failed quality verification. "
            "Your file has not been marked as completed. You can retry or review the details in the Execution Inspector."
        )
    if "no_active_word" in low or "not currently running" in low:
        return "Microsoft Word does not appear to have an open document right now. Ask me to create a new Word document or open Word first."
    if "denied by user" in low or "blocked by security" in low:
        return f"Action was stopped by permission/safety policy: {err}"
    return err




class _OrchDBProxy:
    """Dynamically forwards DB calls to core.orchestrator.db so unittest patch.object on core.orchestrator.db applies everywhere."""

    def __getattr__(self, name: str) -> Any:
        import sys
        mod = sys.modules.get("core.orchestrator")
        target = getattr(mod, "db", db) if mod is not None else db
        return getattr(target, name)


_orch_db_proxy = _OrchDBProxy()

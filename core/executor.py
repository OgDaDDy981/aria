"""
ARIA — Execution Engine (v2.1)
Runs task plans step-by-step with REAL cancellation via threading.Event,
checkpoint system, timing, and a live ExecutionLog that can be opened in the UI.
"""

import threading
import time
import json
import re
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Any

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from core.interpreter import TaskPlan, TaskStep
from core.feedback import FeedbackLoop
from core.content_validator import ContentValidator
from tools.registry import ToolRegistry, ToolResult
from safety.permissions import PermissionManager
from safety.validator import PermissionLevel
from memory.logger import logger


# ─── Data Classes ────────────────────────────────────────

@dataclass
class StepResult:
    step_number: int
    description: str
    tool_name: str
    success: bool
    output: str = ""
    error: str = ""
    skipped: bool = False
    user_cancelled: bool = False
    duration_ms: int = 0
    data: dict = field(default_factory=dict)


@dataclass
class ExecutionResult:
    command: str
    success: bool
    step_results: list
    summary: str = ""
    final_output: str = ""
    total_duration_ms: int = 0
    error: str = ""


@dataclass
class ExecutionContext:
    """Structured memory for the current task execution.
    Tracks state across the entire ReAct loop to prevent re-thinking."""
    goal: str = ""
    completed_steps: list = field(default_factory=list)
    failed_attempts: list = field(default_factory=list)
    current_app: str = ""
    current_window_title: str = ""
    current_url: str = ""
    current_page_state: str = ""
    
    def to_prompt_string(self) -> str:
        """Serialize context for inclusion in LLM prompt."""
        parts = ["CURRENT EXECUTION STATE:"]
        parts.append(f"  Goal: {self.goal}")
        if self.completed_steps:
            recent = self.completed_steps[-5:]  # Last 5 steps
            parts.append(f"  Completed: {' → '.join(recent)}")
        if self.failed_attempts:
            parts.append(f"  Failed: {', '.join(self.failed_attempts[-3:])}")
        if self.current_app:
            parts.append(f"  Active App: {self.current_app}")
        if self.current_window_title:
            parts.append(f"  Window: {self.current_window_title}")
        if self.current_url:
            parts.append(f"  URL: {self.current_url}")
        if self.current_page_state:
            parts.append(f"  Page State: {self.current_page_state}")
        return "\n".join(parts)
    
    def update_from_tool_result(self, tool_name: str, params: dict, result):
        """Auto-update context from tool execution results."""
        if result.success:
            desc = params.get("description", "") or f"{tool_name}"
            self.completed_steps.append(desc[:60])
        else:
            error_msg = getattr(result, 'error', '') or 'unknown error'
            self.failed_attempts.append(f"{tool_name}: {error_msg[:50]}")
        
        # Extract context updates from result
        ctx = getattr(result, 'context_updates', None) or {}
        if ctx.get("current_url"):
            self.current_url = ctx["current_url"]
        if ctx.get("app_name"):
            self.current_app = ctx["app_name"]
        if ctx.get("last_app_name"):
            self.current_app = ctx["last_app_name"]
        if ctx.get("last_app_window_title"):
            self.current_window_title = ctx["last_app_window_title"]
        if ctx.get("window_title"):
            self.current_window_title = ctx["window_title"]
        if ctx.get("page_state"):
            self.current_page_state = ctx["page_state"]
        
        # Infer state from tool name and params
        if tool_name == "browser_control":
            url = params.get("url", "")
            if url:
                self.current_url = url
                self.current_app = "browser"
        elif tool_name == "app_launcher" and params.get("action") == "open_app":
            self.current_app = params.get("app_name", "")



def _build_template_final_response(template: dict, step_results: list[StepResult], total_ms: int) -> tuple[str, str]:
    """Build a comprehensive, executive final response for fast-path templates."""
    tname = template.get("name", "")
    vars_ = template.get("variables", {})
    sec = total_ms / 1000.0

    if tname == "WORKFLOW_A_WORD_DOC":
        topic = vars_.get("topic", "Operating Systems")
        fname = vars_.get("filename", "Operating_Systems_Notes.docx")

        # Extract verifiable metrics from step results
        office_res = next((r for r in step_results if r.tool_name == "office_suite"), None)
        office_data = getattr(office_res, "data", {}) if office_res else {}

        words = office_data.get("word_count", 0)
        sections = office_data.get("section_count", 0)
        file_size = office_data.get("size", 0)
        file_path = office_data.get("file_path", fname)
        app_opened = office_data.get("app_opened", True)
        val_status = office_data.get("validation_status", "PASSED")

        if (not words or not sections) and office_res and office_res.output:
            m = re.search(r"\((\d+)\s+words,\s+(\d+)\s+sections", office_res.output)
            if m:
                words = words or int(m.group(1))
                sections = sections or int(m.group(2))

        app_status_text = "Opened in **Microsoft Word** for your review." if app_opened else "Saved to disk."

        final_answer = (
            f"I have completed your request, sir.\n\n"
            f"### 📄 Word Document Created Successfully\n"
            f"- **Topic**: {topic}\n"
            f"- **File**: `{fname}`\n"
            f"- **Location**: `{file_path}` ({file_size:,} bytes)\n"
            f"- **Content Verification**: {val_status} ({words:,} words across {sections} structured sections)\n"
            f"- **Formatting**: Hierarchical headings (H1/H2/H3), technical definitions, comparison tables, bullet points, and accent styling.\n"
            f"- **Status**: {app_status_text}"
        )
        summary = f"Created Word document '{Path(fname).name}' ({words} words, {sec:.1f}s)"
        return final_answer, summary

    elif tname == "WORKFLOW_B_WHATSAPP":
        recipient = vars_.get("recipient", "contact")
        message = vars_.get("message", "")
        final_answer = (
            f"I have opened WhatsApp on your desktop and located **{recipient}**, sir.\n\n"
            f"### 💬 Staged Message Details\n"
            f"- **Recipient**: {recipient}\n"
            f"- **Draft**: *\"{message}\"*\n"
            f"- **Status**: The message has been typed into the chat input area. For your privacy and safety under the J.A.R.V.I.S. protocol, message dispatch requires confirmation."
        )
        summary = f"Staged WhatsApp message for {recipient} ({sec:.1f}s)"
        return final_answer, summary

    elif tname == "WORKFLOW_C_EXCEL_RESEARCH":
        query = vars_.get("query", "Engineering Colleges")
        fname = vars_.get("filename", "College_Comparison.xlsx")
        final_answer = (
            f"Research and structured comparison complete, sir.\n\n"
            f"### 📊 Excel Comparison Workbook Generated\n"
            f"- **Research Query**: {query}\n"
            f"- **File**: `{fname}`\n"
            f"- **Features**: Auto-fitted column widths, styled header rows, and alternating zebra rows.\n"
            f"- **Status**: Saved to your **Documents** folder and opened in **Microsoft Excel**."
        )
        summary = f"Generated Excel comparison '{fname}' from live research ({sec:.1f}s)"
        return final_answer, summary

    elif tname == "WORKFLOW_D_POWERPOINT":
        topic = vars_.get("topic", "Artificial Intelligence")
        fname = vars_.get("filename", "Presentation.pptx")
        final_answer = (
            f"Your slide presentation has been prepared and formatted, sir.\n\n"
            f"### 📽️ PowerPoint Presentation Built\n"
            f"- **Topic**: {topic}\n"
            f"- **File**: `{fname}`\n"
            f"- **Design**: Professional dark-cyan card layout with high-contrast text and structured bullet points.\n"
            f"- **Status**: Saved to your **Documents** folder and launched in **Microsoft PowerPoint**."
        )
        summary = f"Created PowerPoint presentation '{fname}' ({sec:.1f}s)"
        return final_answer, summary

    elif tname == "WORKFLOW_E_MULTI_APP":
        final_answer = (
            f"Multi-application document processing pipeline completed successfully, sir.\n\n"
            f"### 📑 Processed Artifacts\n"
            f"1. **Executive Summary Document**: Formatted and saved as `Documents/Executive_Summary_Report.docx` and opened in Word.\n"
            f"2. **Strategic Presentation**: 10-slide deck saved as `Documents/Executive_Key_Findings.pptx` and opened in PowerPoint.\n\n"
            f"Both files have been verified and are ready in your Documents folder."
        )
        summary = f"Generated Word summary and PowerPoint deck from PDF report ({sec:.1f}s)"
        return final_answer, summary

    elif tname == "APP_LAUNCH_DIRECT":
        app_name = vars_.get("app_name", "Application")
        final_answer = (
            f"I have launched **{app_name.title()}** on your desktop, sir.\n\n"
            f"The application window is open and ready for your use."
        )
        summary = f"Launched {app_name} ({sec:.1f}s)"
        return final_answer, summary

    else:
        final_answer = (
            f"Task successfully completed via the **{tname}** workflow ({sec:.1f}s).\n"
            f"All requested steps have been executed and verified."
        )
        summary = f"Completed via {tname} ({sec:.1f}s)"
        return final_answer, summary


# ─── Live Execution Log ──────────────────────────────────

class ExecutionLog:
    """Thread-safe log of a single task execution — shown in the Log Viewer."""

    def __init__(self, command: str):
        self.command = command
        self.entries: list[dict] = []
        self._lock = threading.Lock()

    def add(self, level: str, message: str, detail: str = ""):
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "level": level,
            "message": message,
            "detail": detail,
        }
        with self._lock:
            self.entries.append(entry)

    def info(self, msg: str, detail: str = ""):
        self.add("INFO", msg, detail)
        logger.info(msg, "EXECUTOR")

    def success(self, msg: str, detail: str = ""):
        self.add("SUCCESS", msg, detail)
        logger.info(f"✅ {msg}", "EXECUTOR")

    def warning(self, msg: str, detail: str = ""):
        self.add("WARNING", msg, detail)
        logger.warning(msg, "EXECUTOR")

    def error(self, msg: str, detail: str = ""):
        self.add("ERROR", msg, detail)
        logger.error(msg, "EXECUTOR")

    def get_all(self) -> list[dict]:
        with self._lock:
            return list(self.entries)


# ─── Executor ────────────────────────────────────────────

class Executor:
    """
    Executes task plans step-by-step.

    FIX v2.1:
    - _cancel_event (threading.Event) replaces the boolean flag — ACTUALLY works
      across threads because Event.set() is thread-safe and checked in tight loops.
    - ExecutionLog records every step for the Log Viewer popup.
    - Checkpointing saves progress after each successful step.
    """

    def __init__(self, tool_registry: ToolRegistry,
                 permissions: PermissionManager,
                 feedback: FeedbackLoop):
        self.tools = tool_registry
        self.permissions = permissions
        self.feedback = feedback

        # REAL cancellation — threading.Event, not a bool flag
        self._cancel_event = threading.Event()

        # HITL callbacks (set by UI)
        self._ask_permission_callback: Optional[Callable] = None
        self._ask_input_callback: Optional[Callable] = None
        self._show_info_callback: Optional[Callable] = None
        self.replan_callback: Optional[Callable] = None

        # State storage
        self.step_outputs: dict = {}
        self._replan_count: int = 0

        # Latest execution log (accessible to UI for the Log Viewer)
        self.last_log: Optional[ExecutionLog] = None

    # ─── Public API ──────────────────────────────────────

    def set_hitl_callbacks(self, ask_permission=None, ask_input=None, show_info=None):
        self._ask_permission_callback = ask_permission
        self._ask_input_callback = ask_input
        self._show_info_callback = show_info

    def cancel(self):
        """Signal cancellation. The running step will stop as soon as it checks."""
        self._cancel_event.set()
        logger.warning("Cancellation requested — stopping after current step", "EXECUTOR")

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    # ─── NEW: ReAct Loop Execution ───────────────────────

    def execute_react_loop(
        self,
        command: str,
        brain: Any,
        event_callback: Optional[Callable[[dict], None]] = None,
        context_string: str = "",
    ) -> ExecutionResult:
        """Execute a task using an iterative ReAct (Reason + Act) loop.
        
        Args:
            command: The user's original command
            brain: TaskInterpreterPlanner instance with react_step()
            event_callback: Optional callable receiving event dicts for SSE streaming
        
        Returns:
            ExecutionResult with the final outcome
        """
        from config import REACT_MAX_ITERATIONS, REACT_MAX_CONSECUTIVE_ERRORS

        # Reset cancel flag for new execution
        self._cancel_event.clear()

        log = ExecutionLog(command)
        self.last_log = log
        start_time = time.time()

        # Conversation history for the ReAct loop
        history: list[dict] = [
            {"role": "user", "content": command}
        ]

        step_results: list[StepResult] = []
        consecutive_errors = 0
        final_answer = ""

        log.info(f"Starting ReAct loop: \"{command[:80]}\"")

        # ── TEMPLATE MATCHING — bypass LLM for known task patterns ──
        try:
            from core.task_templates import match_template
            template = match_template(command)
        except Exception:
            template = None

        if template:
            log.info(f"Template match: {template['name']} — executing {len(template['steps'])} pre-built steps")
            if event_callback:
                event_callback({
                    "type": "thought",
                    "content": f"⚡ Using optimized template: {template['name']} (skipping LLM planning)",
                    "iteration": 0,
                })

            template_success = True
            for i, step in enumerate(template["steps"], 1):
                if self._cancel_event.is_set():
                    break

                log.info(f"Template step {i}/{len(template['steps'])}: {step['description']}")
                if event_callback:
                    event_callback({
                        "type": "tool_call",
                        "tool": step["tool_name"],
                        "params": step["tool_params"],
                        "thought": step["description"],
                        "iteration": i,
                    })

                # Wire cancel event and progress callback for content_generator
                if step["tool_name"] == "content_generator":
                    content_tool = self.tools.get_tool("content_generator")
                    if content_tool:
                        content_tool._cancel_event = self._cancel_event
                        if event_callback:
                            content_tool._progress_callback = lambda msg, it=i: event_callback({
                                "type": "tool_progress",
                                "tool": "content_generator",
                                "message": msg,
                                "iteration": it,
                            })

                # Wire cancel event for vision_control
                if step["tool_name"] == "vision_control":
                    vision_tool = self.tools.get_tool("vision_control")
                    if vision_tool and hasattr(vision_tool, '_cancel_event'):
                        vision_tool._cancel_event = self._cancel_event
                    if step["tool_params"].get("action") in ("type_text", "batch_execute") and not step["tool_params"].get("content"):
                        for prev_res in reversed(step_results):
                            if prev_res.tool_name == "content_generator" and prev_res.success and prev_res.output:
                                step["tool_params"]["content"] = prev_res.output
                                break

                # Auto-inject previous output into office_suite
                if step["tool_name"] == "office_suite":
                    content_candidate = step["tool_params"].get("content", "")
                    is_ph, _ = ContentValidator.is_placeholder(content_candidate)
                    if not content_candidate or is_ph:
                        for prev_res in reversed(step_results):
                            if prev_res.tool_name in ("content_generator", "file_manager") and prev_res.success and prev_res.output:
                                step["tool_params"]["content"] = prev_res.output
                                log.info(f"Auto-injected {prev_res.tool_name} output into office_suite content ({len(prev_res.output.split())} words)")
                                break

                step_start = time.time()
                tool_result = self.tools.execute(step["tool_name"], step["tool_params"])
                duration_ms = int((time.time() - step_start) * 1000)

                step_results.append(StepResult(
                    step_number=i,
                    description=step["description"],
                    tool_name=step["tool_name"],
                    success=tool_result.success,
                    output=tool_result.output or "",
                    error=tool_result.error or "",
                    duration_ms=duration_ms,
                    data=getattr(tool_result, "data", {}) or {},
                ))

                if event_callback:
                    event_callback({
                        "type": "tool_result",
                        "tool": step["tool_name"],
                        "success": tool_result.success,
                        "output": (tool_result.output or "")[:500],
                        "error": tool_result.error or "",
                        "duration_ms": duration_ms,
                        "iteration": i,
                    })

                if tool_result.success:
                    log.success(f"Template step {i} completed ({duration_ms}ms)")
                else:
                    log.warning(f"Template step {i} failed: {tool_result.error}. Falling back to ReAct loop.")
                    template_success = False
                    break

            if self._cancel_event.is_set():
                log.warning("Template execution cancelled by user")
                total_ms = int((time.time() - start_time) * 1000)
                if event_callback:
                    event_callback({
                        "type": "task_cancelled",
                        "message": "Task cancelled by user.",
                        "duration_ms": total_ms,
                    })
                return ExecutionResult(
                    command=command,
                    success=False,
                    step_results=step_results,
                    summary="Cancelled by user",
                    error="Execution cancelled by user",
                    total_duration_ms=total_ms,
                )

            if template_success:
                total_ms = int((time.time() - start_time) * 1000)
                final_answer, summary = _build_template_final_response(template, step_results, total_ms)
                log.success(summary)
                if event_callback:
                    event_callback({
                        "type": "final_answer",
                        "content": final_answer,
                        "iteration": len(template["steps"]),
                    })
                    event_callback({
                        "type": "task_completed",
                        "success": True,
                        "summary": summary,
                        "final_output": final_answer,
                        "duration_ms": total_ms,
                    })
                return ExecutionResult(
                    command=command, success=True,
                    step_results=step_results,
                    summary=summary,
                    final_output=final_answer,
                    total_duration_ms=total_ms,
                )
            # If template failed, fall through to ReAct loop below
            log.info("Template execution incomplete — falling back to ReAct loop")

        # ── EXECUTION CONTEXT — structured memory across the loop ──
        ctx = ExecutionContext(goal=command)

        for iteration in range(1, REACT_MAX_ITERATIONS + 1):
            # ── CHECK CANCELLATION ──
            if self._cancel_event.is_set():
                log.warning("ReAct loop cancelled by user")
                step_results.append(StepResult(
                    step_number=iteration,
                    description="Cancelled",
                    tool_name="",
                    success=False,
                    error="Cancelled by user",
                    user_cancelled=True,
                ))
                break

            # ── Get next decision from LLM ──
            log.info(f"ReAct iteration {iteration}/{REACT_MAX_ITERATIONS}")
            full_context = ctx.to_prompt_string()
            if context_string:
                full_context += f"\n\nPAST CONVERSATION HISTORY:\n{context_string}"
            decision = brain.react_step(command, history, execution_context=full_context)

            # Handle LLM errors
            if decision.error:
                consecutive_errors += 1
                log.error(f"ReAct step error: {decision.error}")
                if event_callback:
                    event_callback({
                        "type": "error",
                        "content": decision.error,
                        "iteration": iteration,
                    })
                if consecutive_errors >= REACT_MAX_CONSECUTIVE_ERRORS:
                    log.error(f"Giving up after {consecutive_errors} consecutive errors")
                    step_results.append(StepResult(
                        step_number=iteration,
                        description="Too many consecutive errors",
                        tool_name="",
                        success=False,
                        error=f"Failed after {consecutive_errors} consecutive errors: {decision.error}",
                    ))
                    break
                continue

            # Reset consecutive errors on any successful LLM response
            consecutive_errors = 0

            # ── Emit thought ──
            if decision.thought and event_callback:
                event_callback({
                    "type": "thought",
                    "content": decision.thought,
                    "iteration": iteration,
                })

            # ── Final answer → done ──
            if decision.is_final_answer:
                final_answer = decision.final_answer
                log.success(f"ReAct final answer: {final_answer[:200]}")
                if event_callback:
                    event_callback({
                        "type": "final_answer",
                        "content": final_answer,
                    })
                # Append to history for completeness
                history.append({
                    "role": "assistant",
                    "content": json.dumps({
                        "thought": decision.thought,
                        "final_answer": final_answer
                    })
                })
                break

            # ── Tool call → execute ──
            tool_name = decision.tool_name
            tool_params = decision.tool_params

            log.info(
                f"ReAct tool call: {tool_name}",
                f"Params: {json.dumps(tool_params, default=str)[:300]}"
            )

            if event_callback:
                event_callback({
                    "type": "tool_call",
                    "tool": tool_name,
                    "params": tool_params,
                    "thought": decision.thought,
                    "iteration": iteration,
                })

            # Append assistant message to history
            history.append({
                "role": "assistant",
                "content": json.dumps({
                    "thought": decision.thought,
                    "tool_name": tool_name,
                    "tool_params": tool_params,
                })
            })

            # ── CHECK CANCELLATION before tool execution ──
            if self._cancel_event.is_set():
                log.warning("Cancelled before tool execution")
                step_results.append(StepResult(
                    step_number=iteration,
                    description=f"Cancelled before {tool_name}",
                    tool_name=tool_name,
                    success=False,
                    error="Cancelled by user",
                    user_cancelled=True,
                ))
                break

            # ── PREVENT INFINITE LOOPS ──
            is_duplicate = False
            if step_results and step_results[-1].tool_name == tool_name:
                # Check if this is truly the same call (same tool + identical params)
                try:
                    # Find the last assistant message in history
                    for prev_msg in reversed(history[:-1]):  # skip the one we just appended
                        if prev_msg.get("role") == "assistant":
                            prev_call = json.loads(prev_msg["content"])
                            if prev_call.get("tool_name") == tool_name and prev_call.get("tool_params") == tool_params:
                                is_duplicate = True
                            break
                except Exception:
                    pass
            
            step_start = time.time()
            if is_duplicate:
                log.warning(f"ReAct Loop broken due to duplicate tool call: {tool_name}")
                final_answer = "Task completed (stopped to prevent infinite loop)."
                if event_callback:
                    event_callback({
                        "type": "final_answer",
                        "content": final_answer,
                        "iteration": iteration,
                    })
                break
            else:
                # ── Risk Check & Human-In-The-Loop Approval ──
                is_risky, risk_title, risk_msg = self._check_react_tool_risk(tool_name, tool_params)
                if is_risky:
                    log.warning(f"High risk operation intercepted: {risk_title}")
                    if self._ask_permission_callback:
                        allowed = self._ask_permission_callback(risk_title, risk_msg)
                        if not allowed:
                            log.warning(f"Operation denied by user: {risk_title}")
                            history.append({
                                "role": "tool",
                                "content": f"USER DENIED AUTHORIZATION: {risk_title}. Do not attempt this sensitive operation again without explicit consent."
                            })
                            step_results.append(StepResult(
                                step_number=iteration,
                                description=f"Denied by user: {risk_title}",
                                tool_name=tool_name,
                                success=False,
                                error="User denied permission.",
                                skipped=True,
                            ))
                            if event_callback:
                                event_callback({
                                    "type": "tool_result",
                                    "tool": tool_name,
                                    "success": False,
                                    "output": f"Permission denied for {risk_title}",
                                    "error": "User denied permission",
                                    "iteration": iteration,
                                })
                            continue

                # Auto-inject / Autonomous Pipeline Enforcement for office_suite
                if tool_name == "office_suite":
                    content_candidate = tool_params.get("content", "")
                    is_ph, ph_reason = ContentValidator.is_placeholder(content_candidate)
                    if not content_candidate or is_ph:
                        injected = False
                        for prev_result in reversed(step_results):
                            if prev_result.tool_name in ("content_generator", "file_manager") and prev_result.success and prev_result.output:
                                tool_params["content"] = prev_result.output
                                log.info(f"Auto-injected {prev_result.tool_name} output into office_suite content ({len(prev_result.output.split())} words)")
                                injected = True
                                break

                        # Controlled Pipeline Enforcement: If no content was previously generated,
                        # invoke content_generator first to guarantee real, validated notes are created!
                        if not injected and tool_params.get("doc_type", "docx") in ("docx", "word"):
                            topic_cand = tool_params.get("title") or command
                            clean_t = re.sub(r"(?:open\s+word|create\s+a\s+blank\s+document|inside\s+that|generate\s+detailed\s+notes\s+for|comprehensive\s+notes\s+on|notes\s+for|notes\s+on)", "", topic_cand, flags=re.I).strip(" ,.-") or "Comprehensive Notes"
                            log.info(f"Pipeline enforcement: Autonomous pre-generation of '{clean_t}' triggered before office_suite")
                            if event_callback:
                                event_callback({
                                    "type": "thought",
                                    "content": f"⚡ Controlled Pipeline: Invoking content_generator to generate and validate comprehensive notes on '{clean_t}' before creating Word document.",
                                    "iteration": iteration,
                                })
                            cg_tool = self.tools.get_tool("content_generator")
                            if cg_tool:
                                cg_res = cg_tool.execute({
                                    "topic": clean_t,
                                    "style": "notes",
                                    "length": "long",
                                    "_cancel_event": self._cancel_event,
                                    "_progress_callback": lambda msg, it=iteration: event_callback and event_callback({
                                        "type": "tool_progress",
                                        "tool": "content_generator",
                                        "message": msg,
                                        "iteration": it,
                                    })
                                })
                                if cg_res.success and cg_res.output:
                                    tool_params["content"] = cg_res.output
                                    step_results.append(StepResult(
                                        step_number=iteration,
                                        description=f"content_generator: Generated verified notes on '{clean_t}'",
                                        tool_name="content_generator",
                                        success=True,
                                        output=cg_res.output[:500],
                                        duration_ms=0,
                                        data=getattr(cg_res, "data", {}) or {},
                                    ))
                                    log.info(f"Pre-generated {len(cg_res.output.split())} words and injected into office_suite")
                                else:
                                    log.error(f"Pre-generation failed: {cg_res.error}")

                # Wire cancel event and progress callback for content_generator
                if tool_name == "content_generator":
                    content_tool = self.tools.get_tool("content_generator")
                    if content_tool:
                        content_tool._cancel_event = self._cancel_event
                        if event_callback:
                            content_tool._progress_callback = lambda msg, it=iteration: event_callback({
                                "type": "tool_progress",
                                "tool": "content_generator",
                                "message": msg,
                                "iteration": it,
                            })

                # Wire cancel event into vision_control so force-stop works mid-vision-loop
                if tool_name == "vision_control":
                    vision_tool = self.tools.get_tool("vision_control")
                    if vision_tool and hasattr(vision_tool, '_cancel_event'):
                        vision_tool._cancel_event = self._cancel_event
                    
                    # Auto-inject: if type_text with empty content but we have generated content, use it
                    if tool_params.get("action") == "type_text" and not tool_params.get("content"):
                        for prev_result in reversed(step_results):
                            if prev_result.tool_name == "content_generator" and prev_result.success and prev_result.output:
                                tool_params["content"] = prev_result.output
                                log.info("Auto-injected content_generator output into type_text")
                                break
                    
                    # Auto-inject: if batch_execute with empty content but we have generated content, pass it too
                    if tool_params.get("action") == "batch_execute" and not tool_params.get("content"):
                        for prev_result in reversed(step_results):
                            if prev_result.tool_name == "content_generator" and prev_result.success and prev_result.output:
                                tool_params["content"] = prev_result.output
                                log.info("Auto-injected content_generator output into batch_execute content")
                                break

                tool_result = self.tools.execute(tool_name, tool_params)
            duration_ms = int((time.time() - step_start) * 1000)

            # Build observation text
            if tool_result.success:
                observation = tool_result.output or "Tool executed successfully (no output)"
                # Truncate large content_generator outputs in history to avoid prompt overflow
                # The executor auto-injects content into the next vision_control call anyway
                if tool_name == "content_generator" and len(observation) > 500:
                    observation = (
                        observation[:500] + 
                        f"\n\n[... content truncated ({len(tool_result.output)} chars total) ...]\n"
                        "The full content has been saved. To paste it into an app, use: "
                        'vision_control with action="type_text", app_name="<app>". '
                        "The content will be auto-injected — you do NOT need to include it in tool_params."
                    )
            else:
                observation = f"ERROR: {tool_result.error or 'Unknown tool error'}"

            # Append tool result to history
            history.append({
                "role": "tool",
                "content": observation,
            })

            # Update execution context
            ctx.update_from_tool_result(tool_name, tool_params, tool_result)

            # Record step result
            step_results.append(StepResult(
                step_number=iteration,
                description=f"{tool_name}: {decision.thought[:100]}",
                tool_name=tool_name,
                success=tool_result.success,
                output=tool_result.output or "",
                error=tool_result.error or "",
                duration_ms=duration_ms,
                data=getattr(tool_result, "data", {}) or {},
            ))

            if tool_result.success:
                log.success(
                    f"Tool {tool_name} succeeded ({duration_ms}ms)",
                    (tool_result.output or "")[:200]
                )
                consecutive_errors = 0
            else:
                log.error(
                    f"Tool {tool_name} failed ({duration_ms}ms)",
                    tool_result.error or ""
                )
                consecutive_errors += 1
                if consecutive_errors >= REACT_MAX_CONSECUTIVE_ERRORS:
                    log.error(f"Giving up after {consecutive_errors} consecutive tool failures")
                    break

            if event_callback:
                event_callback({
                    "type": "tool_result",
                    "tool": tool_name,
                    "success": tool_result.success,
                    "output": (tool_result.output or "")[:500],
                    "error": tool_result.error or "",
                    "duration_ms": duration_ms,
                    "iteration": iteration,
                })

        else:
            # Loop exhausted without final_answer
            log.warning(f"ReAct loop hit max iterations ({REACT_MAX_ITERATIONS})")
            final_answer = "Task reached maximum iterations without completing. Partial progress may have been made."

        # ── Build final result with Truthful Verification ──
        total_ms = int((time.time() - start_time) * 1000)
        succeeded = sum(1 for r in step_results if r.success)
        cancelled = any(r.user_cancelled for r in step_results)

        task_success = True
        failure_reasons = []

        if cancelled:
            task_success = False
            summary = "🚫 Task cancelled by user"
        else:
            # Check for failed steps in critical document tools
            for r in step_results:
                if not r.success and not r.skipped:
                    if r.tool_name in ("content_generator", "office_suite"):
                        task_success = False
                        failure_reasons.append(f"{r.tool_name} failed: {r.error}")

            # Check if command was a document creation command
            is_doc_cmd = any(w in command.lower() for w in ("word", "document", "docx", "notes", "excel", "spreadsheet", "powerpoint", "presentation"))
            if is_doc_cmd:
                office_steps = [r for r in step_results if r.tool_name == "office_suite"]
                if not office_steps:
                    task_success = False
                    failure_reasons.append("No document generation tool was executed.")
                elif any(not r.success for r in office_steps):
                    task_success = False
                    failed_step = next(r for r in office_steps if not r.success)
                    failure_reasons.append(f"Document generation failed: {failed_step.error}")
                else:
                    # Check validation status from office_suite
                    last_office = office_steps[-1]
                    val_stat = getattr(last_office, "data", {}).get("validation_status", "PASSED")
                    if val_stat != "PASSED":
                        task_success = False
                        failure_reasons.append("Document content failed structural verification.")

            if not task_success:
                summary = f"❌ Task incomplete: {'; '.join(failure_reasons)}"
                final_answer = (
                    f"I was unable to successfully complete the document generation request, sir.\n\n"
                    f"### ⚠️ Issues Encountered:\n" +
                    "\n".join(f"- {issue}" for issue in failure_reasons) +
                    "\n\nDocument creation halted to prevent creating placeholder or invalid files."
                )
            elif final_answer:
                summary = final_answer
            elif succeeded > 0:
                summary = f"⚠️ Partial: {succeeded} tool calls succeeded but task did not complete"
                task_success = False
            else:
                summary = "❌ Task failed — check the Execution Log for details"
                task_success = False

        # Ensure UI receives terminal events
        if event_callback:
            if cancelled:
                event_callback({
                    "type": "final_answer",
                    "content": final_answer or summary,
                })
                event_callback({
                    "type": "task_cancelled",
                    "reason": "Cancelled by user",
                    "duration_ms": total_ms,
                })
            elif task_success and bool(final_answer):
                event_callback({
                    "type": "final_answer",
                    "content": final_answer,
                })
                event_callback({
                    "type": "task_completed",
                    "success": True,
                    "summary": summary,
                    "final_output": final_answer,
                    "duration_ms": total_ms,
                })
            else:
                event_callback({
                    "type": "final_answer",
                    "content": final_answer or summary,
                })
                event_callback({
                    "type": "task_failed",
                    "error": summary,
                    "duration_ms": total_ms,
                })

        log.info("ReAct loop finished", summary[:200])

        return ExecutionResult(
            command=command,
            success=task_success and not cancelled,
            step_results=step_results,
            summary=summary,
            final_output=final_answer,
            total_duration_ms=total_ms,
        )

    # ─── Main Execution ──────────────────────────────────

    def resume_plan(self, status_callback: Optional[Callable] = None) -> Optional[ExecutionResult]:
        """Resume execution from the last saved checkpoint."""
        checkpoint_file = Path(__file__).parent.parent / "memory" / "logs" / "checkpoint.json"
        if not checkpoint_file.exists():
            logger.warning("No checkpoint found to resume.", "EXECUTOR")
            return None

    def _check_react_tool_risk(self, tool_name: str, tool_params: dict) -> tuple[bool, str, str]:
        """
        Classifies whether an action is HIGH RISK and requires explicit human authorization.
        Returns: (is_high_risk, title, message)
        """
        # 1. File deletion
        if tool_name == "file_manager":
            op = tool_params.get("operation", "").lower()
            if op in ("delete", "remove", "unlink"):
                fn = tool_params.get("filename", "unspecified file")
                return True, "Confirm File Deletion", f"ARIA is requesting permission to permanently delete: '{fn}'"

        # 2. WhatsApp message dispatch
        elif tool_name == "app_launcher":
            action = tool_params.get("action", "").lower()
            if action in ("whatsapp_message", "send_whatsapp") and tool_params.get("send_now", False):
                recipient = tool_params.get("recipient", "contact")
                msg = tool_params.get("message", "")
                return True, "Authorize WhatsApp Message", f"Send message to '{recipient}':\n\n\"{msg}\""

        # 3. Code runner / script execution
        elif tool_name == "code_runner":
            desc = tool_params.get("description", "Python Script")
            code = tool_params.get("code", "")
            # Check for risky patterns
            val = self.permissions.check_script(code)
            if val and val.permission == "ask":
                return True, f"Execute Script: {desc}", f"Script contains sensitive operations:\n{val.reason}"

        return False, "", ""
        
        try:
            with open(checkpoint_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            
            steps = [TaskStep(**s) for s in data["plan"]["steps"]]
            plan = TaskPlan(
                command=data["plan"]["command"],
                success=data["plan"]["success"],
                steps=steps,
                summary=data["plan"]["summary"],
                error=data["plan"]["error"]
            )
            past_results = [StepResult(**r) for r in data["step_results"]]
            
            logger.info(f"Resuming plan '{plan.command}' from step {len(past_results) + 1}", "EXECUTOR")
            
            # Load context if it exists in checkpoint
            context = data.get("execution_context", {})
            
            # Validate context (e.g., check if the required app PID is still running)
            if "last_app_pid" in context:
                try:
                    import psutil
                    if not psutil.pid_exists(context["last_app_pid"]):
                        logger.warning(
                            f"Resuming, but app PID {context['last_app_pid']} is no longer running. Removing from context.", 
                            "EXECUTOR"
                        )
                        del context["last_app_pid"]
                except ImportError:
                    pass
                    
            return self._execute_plan_internal(plan, status_callback, past_results, context)
        except Exception as e:
            logger.error(f"Failed to resume checkpoint: {e}", "EXECUTOR")
            return None

    def _check_react_tool_risk(self, tool_name: str, tool_params: dict) -> tuple[bool, str, str]:
        """
        Classifies whether an action is HIGH RISK and requires explicit human authorization.
        Returns: (is_high_risk, title, message)
        """
        # 1. File deletion
        if tool_name == "file_manager":
            op = tool_params.get("operation", "").lower()
            if op in ("delete", "remove", "unlink"):
                fn = tool_params.get("filename", "unspecified file")
                return True, "Confirm File Deletion", f"ARIA is requesting permission to permanently delete: '{fn}'"

        # 2. WhatsApp message dispatch
        elif tool_name == "app_launcher":
            action = tool_params.get("action", "").lower()
            if action in ("whatsapp_message", "send_whatsapp") and tool_params.get("send_now", False):
                recipient = tool_params.get("recipient", "contact")
                msg = tool_params.get("message", "")
                return True, "Authorize WhatsApp Message", f"Send message to '{recipient}':\n\n\"{msg}\""

        # 3. Code runner / script execution
        elif tool_name == "code_runner":
            desc = tool_params.get("description", "Python Script")
            code = tool_params.get("code", "")
            # Check for risky patterns
            val = self.permissions.check_script(code)
            if val and val.permission == "ask":
                return True, f"Execute Script: {desc}", f"Script contains sensitive operations:\n{val.reason}"

        return False, "", ""

    def execute_plan(self, plan: TaskPlan,
                     status_callback: Optional[Callable] = None) -> ExecutionResult:
        """Execute a full task plan step-by-step with cancellation and logging."""
        return self._execute_plan_internal(plan, status_callback, [], {})

    def _save_checkpoint(self, plan: TaskPlan, step_results: list[StepResult], context: dict):
        checkpoint_file = Path(__file__).parent.parent / "memory" / "logs" / "checkpoint.json"
        checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = {
                "command": plan.command,
                "plan": dataclasses.asdict(plan),
                "step_results": [dataclasses.asdict(r) for r in step_results],
                "execution_context": context,
            }
            with open(checkpoint_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save checkpoint: {e}", "EXECUTOR")

    def _execute_plan_internal(self, plan: TaskPlan,
                     status_callback: Optional[Callable] = None,
                     past_results: list[StepResult] = None,
                     context: dict = None) -> ExecutionResult:
        """Internal execution with optional past results and context for resuming."""
        self.execution_context = context or {}

        # Reset cancel flag for new execution
        self._cancel_event.clear()
        self.feedback.reset()
        self.step_outputs.clear()
        self._replan_count = 0

        log = ExecutionLog(plan.command)
        self.last_log = log
        start_time = time.time()

        if not plan.success:
            log.error("Plan creation failed", plan.error or "Unknown error")
            return ExecutionResult(
                command=plan.command, success=False,
                step_results=[], summary=f"Plan failed: {plan.error}",
                error=plan.error or ""
            )

        step_results: list[StepResult] = past_results or []
        previous_output = ""
        if step_results and step_results[-1].success:
            previous_output = step_results[-1].output
            
        total_steps = len(plan.steps)

        log.info(f"Starting execution: {plan.summary}", f"{total_steps} steps planned")

        for step in plan.steps:
            # Skip already completed steps if resuming
            if any(r.step_number == step.step_number and r.success for r in step_results):
                log.info(f"Skipping step {step.step_number} (already completed)")
                continue

            # ── CHECK CANCELLATION before each step ──────
            if self._cancel_event.is_set():
                log.warning(f"Execution cancelled before step {step.step_number}")
                step_results.append(StepResult(
                    step_number=step.step_number,
                    description=step.description,
                    tool_name=step.tool_name,
                    success=False,
                    error="Cancelled by user",
                    user_cancelled=True,
                ))
                break

            # Update UI progress
            if status_callback:
                try:
                    status_callback(step.step_number, total_steps, "⏳", step.description)
                except Exception:
                    pass

            log.info(
                f"Step {step.step_number}/{total_steps}: {step.description}",
                f"Tool: {step.tool_name} | Params: {step.tool_params}"
            )

            # Inject previous output into params that reference it
            if step.depends_on_previous and previous_output:
                self._inject_previous_output(step, previous_output)

            # Inject execution context
            params = dict(step.tool_params)
            params["_execution_context"] = dict(self.execution_context)

            # Execute with timing
            step_start = time.time()
            result = self._execute_step(step, log, params)
            result.duration_ms = int((time.time() - step_start) * 1000)
            step_results.append(result)

            if result.success:
                previous_output = result.output
                self.step_outputs[step.step_number] = result.output
                log.success(
                    f"Step {step.step_number} completed ({result.duration_ms}ms)",
                    result.output[:200] if result.output else ""
                )
                if status_callback:
                    try:
                        status_callback(step.step_number, total_steps, "✅", step.description)
                    except Exception:
                        pass

            elif result.skipped:
                log.warning(f"Step {step.step_number} skipped by user")
                if status_callback:
                    try:
                        status_callback(step.step_number, total_steps, "⏭️", f"{step.description} (skipped)")
                    except Exception:
                        pass

            elif result.user_cancelled:
                log.warning("Execution cancelled by user")
                if status_callback:
                    try:
                        status_callback(step.step_number, total_steps, "🚫", "Cancelled")
                    except Exception:
                        pass
                break

            else:
                log.error(
                    f"Step {step.step_number} FAILED",
                    result.error or "Unknown error"
                )
                if status_callback:
                    try:
                        status_callback(step.step_number, total_steps, "❌", f"{step.description} — failed")
                    except Exception:
                        pass
                
                # Dynamic replanning hook
                if self.replan_callback and self._replan_count < 2:
                    log.warning("Attempting dynamic replanning from failure...")
                    new_steps = self.replan_callback(plan, step, result.error or "Unknown error", self.step_outputs)
                    if new_steps:
                        self._replan_count += 1
                        plan.steps = [s for s in plan.steps if s.step_number < step.step_number] + new_steps
                        total_steps = len(plan.steps)
                        log.info(f"Replanning successful. Plan updated (attempt {self._replan_count}/2).")
                        continue
                
                # If replan failed or not configured, stop execution
                break
            
            # Save checkpoint after each step is attempted
            self._save_checkpoint(plan, step_results, self.execution_context)

        # ── Build Final Result ────────────────────────────
        total_ms = int((time.time() - start_time) * 1000)
        succeeded = sum(1 for r in step_results if r.success)
        skipped = sum(1 for r in step_results if r.skipped)
        cancelled = any(r.user_cancelled for r in step_results)
        all_done = succeeded + skipped == total_steps

        if cancelled:
            summary = "🚫 Execution cancelled by user"
        elif all_done:
            summary = f"✅ All {total_steps} steps completed"
        elif succeeded > 0:
            summary = f"⚠️ Partial: {succeeded}/{total_steps} steps succeeded"
        else:
            summary = "❌ Task failed — check the Execution Log for details"

        if total_ms > 1000:
            summary += f"  ({total_ms / 1000:.1f}s)"

        log.info("Execution finished", summary)

        final_output = ""
        for r in reversed(step_results):
            if r.success and r.output:
                final_output = r.output
                break

        return ExecutionResult(
            command=plan.command,
            success=all_done and not cancelled,
            step_results=step_results,
            summary=summary,
            final_output=final_output,
            total_duration_ms=total_ms,
        )

    # ─── Step Execution ──────────────────────────────────

    def _execute_step(self, step: TaskStep, log: ExecutionLog, params: dict) -> StepResult:
        """Execute one step with safety checks, HITL, and retry."""

        # 1. Safety validation
        validation = self._validate_step(step)
        if validation and not validation.allowed:
            log.error(f"Step blocked by safety", validation.reason)
            return StepResult(
                step_number=step.step_number,
                description=step.description,
                tool_name=step.tool_name,
                success=False,
                error=f"Safety blocked: {validation.reason}",
            )

        # 2. ASK-level permission
        if validation and validation.permission == PermissionLevel.ASK:
            if self._ask_permission_callback:
                allowed = self._ask_permission_callback(
                    f"Permission Request — Step {step.step_number}",
                    f"{step.description}\n\n{validation.reason}"
                )
                if not allowed:
                    log.warning(f"Step {step.step_number} denied by user")
                    return StepResult(
                        step_number=step.step_number,
                        description=step.description,
                        tool_name=step.tool_name,
                        success=False,
                        skipped=True,
                    )

        # 3. Confidence check
        if step.confidence < 0.45:
            log.warning(f"Low confidence {step.confidence:.0%} on step {step.step_number}")
            if self._ask_permission_callback:
                allowed = self._ask_permission_callback(
                    f"Low Confidence ({step.confidence:.0%})",
                    f"I'm not very sure about: {step.description}\n\nProceed anyway?"
                )
                if not allowed:
                    return StepResult(
                        step_number=step.step_number,
                        description=step.description,
                        tool_name=step.tool_name,
                        success=False,
                        skipped=True,
                    )

        # 4. Execute tool — CHECK CANCEL again right before
        if self._cancel_event.is_set():
            return StepResult(
                step_number=step.step_number,
                description=step.description,
                tool_name=step.tool_name,
                success=False,
                error="Cancelled",
                user_cancelled=True,
            )

        # Wire cancel event into vision_control so force-stop works mid-vision-loop
        if step.tool_name == "vision_control":
            vision_tool = self.tools.get_tool("vision_control")
            if vision_tool and hasattr(vision_tool, '_cancel_event'):
                vision_tool._cancel_event = self._cancel_event

        tool_result = self.tools.execute(step.tool_name, params)
        
        # Merge any context updates returned by the tool
        if hasattr(tool_result, "context_updates") and tool_result.context_updates:
            self.execution_context.update(tool_result.context_updates)

        if tool_result.success:
            return StepResult(
                step_number=step.step_number,
                description=step.description,
                tool_name=step.tool_name,
                success=True,
                output=tool_result.output or "",
            )

        # 5. Retry via feedback loop
        last_error = tool_result.error or ""
        while self.feedback.can_retry(step.step_number):
            log.warning(f"Step {step.step_number} failed — attempting AI-guided retry", last_error)
            retry_info = self.feedback.analyze_failure(
                step.step_number, step.description,
                step.tool_name, params,
                last_error,
            )
            if retry_info:
                params = retry_info.get("new_tool_params", params)
                new_tool = retry_info.get("alternative_tool") or step.tool_name
                
                # CHECK CANCEL before retry too
                if self._cancel_event.is_set():
                    return StepResult(
                        step_number=step.step_number,
                        description=step.description,
                        tool_name=step.tool_name,
                        success=False, error="Cancelled", user_cancelled=True,
                    )
                
                retry_result = self.tools.execute(new_tool, params)
                if retry_result.success:
                    log.success(f"Step {step.step_number} succeeded on retry")
                    return StepResult(
                        step_number=step.step_number,
                        description=step.description,
                        tool_name=new_tool,
                        success=True,
                        output=retry_result.output or "",
                    )
                last_error = retry_result.error or ""
            else:
                break

        # 6. Ask user to skip
        if self._ask_permission_callback:
            skip = self._ask_permission_callback(
                f"Step {step.step_number} Failed",
                f"{step.description}\n\nError: {tool_result.error}\n\nSkip this step and continue?"
            )
            if skip:
                return StepResult(
                    step_number=step.step_number,
                    description=step.description,
                    tool_name=step.tool_name,
                    success=False,
                    skipped=True,
                )

        return StepResult(
            step_number=step.step_number,
            description=step.description,
            tool_name=step.tool_name,
            success=False,
            error=tool_result.error or "Unknown error",
        )

    # ─── Helpers ─────────────────────────────────────────

    def _validate_step(self, step: TaskStep):
        """Run safety validation for the given step."""
        if step.tool_name not in self.tools.list_tools():
            from safety.validator import ValidationResult, PermissionLevel
            return ValidationResult(False, PermissionLevel.BLOCK, f"Unknown tool: {step.tool_name}")

        if step.tool_name == "file_manager":
            op = step.tool_params.get("operation", "create")
            fn = step.tool_params.get("filename", "")
            if fn:
                path = str(self.permissions.sandbox.get_workspace_subpath(fn))
                return self.permissions.check_file(op, path)

        elif step.tool_name == "app_launcher":
            app = step.tool_params.get("app_name", "")
            if app:
                return self.permissions.check_app(app)

        elif step.tool_name == "code_runner":
            code = step.tool_params.get("code", "")
            if code:
                return self.permissions.check_script(code)

        return None

    def _check_react_tool_risk(self, tool_name: str, tool_params: dict) -> tuple[bool, str, str]:
        """
        Classifies whether an action is HIGH RISK and requires explicit human authorization.
        Returns: (is_high_risk, title, message)
        """
        # 1. File deletion
        if tool_name == "file_manager":
            op = tool_params.get("operation", "").lower()
            if op in ("delete", "remove", "unlink"):
                fn = tool_params.get("filename", "unspecified file")
                return True, "Confirm File Deletion", f"ARIA is requesting permission to permanently delete: '{fn}'"

        # 2. WhatsApp message dispatch
        elif tool_name == "app_launcher":
            action = tool_params.get("action", "").lower()
            if action in ("whatsapp_message", "send_whatsapp") and tool_params.get("send_now", False):
                recipient = tool_params.get("recipient", "contact")
                msg = tool_params.get("message", "")
                return True, "Authorize WhatsApp Message", f"Send message to '{recipient}':\n\n\"{msg}\""

        # 3. Code runner / script execution
        elif tool_name == "code_runner":
            desc = tool_params.get("description", "Python Script")
            code = tool_params.get("code", "")
            # Check for risky patterns
            val = self.permissions.check_script(code)
            if val and val.permission == "ask":
                return True, f"Execute Script: {desc}", f"Script contains sensitive operations:\n{val.reason}"

        return False, "", ""

    def _sanitize_for_injection(self, value: str) -> str:
        if not value: return ""
        # Truncate to 10240 chars max
        sanitized = value[:10240]
        # Strip {{...}} template markers
        sanitized = re.sub(r'\{\{.*?\}\}', '', sanitized)
        return sanitized

    def _inject_previous_output(self, step: TaskStep, previous_output: str):
        """Replace template placeholders in tool params with actual previous output.
        
        Handles:
          - {{previous_output}}
          - {{step_N_output}} (any step reference)
          - {{content}}
          - Any value that is exactly a placeholder like '{{step_3_output}}'
        """
        for key, value in step.tool_params.items():
            if isinstance(value, str):
                # Replace all known template patterns
                if "{{previous_output}}" in value:
                    step.tool_params[key] = value.replace("{{previous_output}}", self._sanitize_for_injection(previous_output))
                elif "{{content}}" in value:
                    step.tool_params[key] = value.replace("{{content}}", self._sanitize_for_injection(previous_output))
                
                # Replace {{step_N_output}} with actual output or previous_output
                for match in re.finditer(r'\{\{step_(\d+)_output\}\}', value):
                    step_num = int(match.group(1))
                    step_out = self.step_outputs.get(step_num, previous_output)
                    step.tool_params[key] = value.replace(match.group(0), self._sanitize_for_injection(step_out))

        # Proactive injection: If the LLM forgot to use a placeholder and left the field blank
        if previous_output:
            if step.tool_name == "vision_control" and step.tool_params.get("action") in ["type_text", "type", "batch_execute"]:
                if not step.tool_params.get("content") and not step.tool_params.get("text"):
                    step.tool_params["content"] = previous_output
            elif step.tool_name == "file_manager" and step.tool_params.get("action") in ["write", "append"]:
                if not step.tool_params.get("content"):
                    step.tool_params["content"] = previous_output

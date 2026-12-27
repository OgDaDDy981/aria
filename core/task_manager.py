"""
ARIA — Task Manager & Authoritative Execution State Registry (v5.1)
Maintains task lifecycle states, conversation binding, monotonic event sequencing
for loss-free SSE reconnection, live snapshots, pause/takeover/cancel controls,
and subscriber fan-out.
"""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


class TaskState:
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    UNDERSTANDING = "UNDERSTANDING"
    PLANNING = "PLANNING"
    INSPECTING = "INSPECTING"
    EXECUTING = "EXECUTING"
    RUNNING = "EXECUTING"  # Backward-compatible alias
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    WAITING_FOR_APPROVAL = "AWAITING_APPROVAL"  # Backward-compatible alias
    AWAITING_AUTH = "AWAITING_AUTH"
    VERIFYING = "VERIFYING"
    RECOVERING = "RECOVERING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    UNVERIFIED = "UNVERIFIED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    INTERRUPTED = "INTERRUPTED"


TERMINAL_TASK_STATES = {
    TaskState.COMPLETED,
    TaskState.PARTIALLY_COMPLETED,
    TaskState.UNVERIFIED,
    TaskState.FAILED,
    TaskState.CANCELLED,
    TaskState.INTERRUPTED,
}

ACTIVE_TASK_STATES = {
    TaskState.CREATED,
    TaskState.QUEUED,
    TaskState.UNDERSTANDING,
    TaskState.PLANNING,
    TaskState.INSPECTING,
    TaskState.EXECUTING,
    TaskState.AWAITING_APPROVAL,
    TaskState.AWAITING_AUTH,
    TaskState.VERIFYING,
    TaskState.RECOVERING,
    TaskState.PAUSED,
}


@dataclass
class AriaTask:
    task_id: str
    command: str
    conversation_id: str = ""
    state: str = TaskState.QUEUED
    current_operation: str = "Queued..."
    model_used: str = ""
    profile: str = "balanced"
    created_at: float = field(default_factory=time.time)
    created_mono: float = field(default_factory=time.monotonic)
    started_at: Optional[float] = None
    started_mono: Optional[float] = None
    completed_at: Optional[float] = None
    completed_mono: Optional[float] = None
    events: list[dict[str, Any]] = field(default_factory=list)
    plan: list[dict[str, Any]] = field(default_factory=list)
    steps: dict[int, dict[str, Any]] = field(default_factory=dict)
    verification: dict[str, Any] = field(default_factory=dict)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, Any] = field(default_factory=dict)
    components: list[dict[str, Any]] = field(default_factory=list)
    activity: list[dict[str, Any]] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    streamed_text: str = ""
    result: Optional[object] = None
    final_output: str = ""
    error: Optional[str] = None
    seq: int = 0
    takeover_mode: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event)
    pause_event: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _subscribers: list[queue.Queue] = field(default_factory=list)

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self.state in ACTIVE_TASK_STATES

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "task_id": self.task_id,
                "conversation_id": self.conversation_id,
                "command": self.command,
                "state": self.state,
                "current_operation": self.current_operation,
                "model_used": self.model_used,
                "profile": self.profile,
                "is_paused": self.pause_event.is_set(),
                "takeover": self.takeover_mode,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "completed_at": self.completed_at,
                "event_count": len(self.events),
                "last_seq": self.seq,
                "final_output": self.final_output[:300] if self.final_output else "",
                "error": self.error,
            }

    def to_snapshot(self) -> dict[str, Any]:
        """Full authoritative task snapshot for page navigation & SSE reconnection."""
        with self._lock:
            ordered_steps = [self.steps[k] for k in sorted(self.steps)]
            end_mono = self.completed_mono if self.completed_mono is not None else time.monotonic()
            start_mono = self.started_mono if self.started_mono is not None else self.created_mono
            return {
                "task_id": self.task_id,
                "conversation_id": self.conversation_id,
                "command": self.command,
                "state": self.state,
                "current_operation": self.current_operation,
                "model_used": self.model_used,
                "profile": self.profile,
                "is_active": self.state in ACTIVE_TASK_STATES,
                "is_paused": self.pause_event.is_set(),
                "takeover": self.takeover_mode,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "completed_at": self.completed_at,
                "elapsed_ms": max(0, int((end_mono - start_mono) * 1000)),
                "last_seq": self.seq,
                "plan": list(self.plan),
                "steps": ordered_steps,
                "verification": dict(self.verification),
                "artifacts": list(self.artifacts),
                "timings": dict(self.timings),
                "components": list(self.components),
                "activity": list(self.activity),
                "attachments": list(self.attachments),
                "streamed_text": self.streamed_text,
                "final_output": self.final_output,
                "error": self.error or "",
                "events": list(self.events[-60:]),
            }

    def emit_event(
        self,
        event_type: str,
        data: dict[str, Any],
        new_state: Optional[str] = None,
        current_operation: Optional[str] = None,
    ) -> dict[str, Any]:
        """Emit a sequenced event to task history and live SSE subscribers."""
        with self._lock:
            if new_state:
                # Terminal-state guard: never revert a terminal task (e.g., CANCELLED) back to active or another terminal state
                if self.state not in TERMINAL_TASK_STATES:
                    if new_state == TaskState.EXECUTING and self.started_mono is None:
                        self.started_mono = time.monotonic()
                    if new_state in TERMINAL_TASK_STATES and self.completed_mono is None:
                        self.completed_mono = time.monotonic()
                    self.state = new_state
            if current_operation and (self.state not in TERMINAL_TASK_STATES or new_state in TERMINAL_TASK_STATES):
                self.current_operation = current_operation

            # Maintain authoritative snapshot fields from key events
            if event_type == "plan_ready" and isinstance(data.get("steps"), list):
                self.plan = list(data["steps"])
            elif event_type == "tool_call" and data.get("step") is not None:
                snum = int(data["step"])
                self.steps[snum] = {
                    "step": snum,
                    "tool": data.get("tool", ""),
                    "status": "active",
                    "detail": str(data.get("params") or "")[:240],
                }
            elif event_type == "step_progress" and data.get("message"):
                self.current_operation = str(data["message"])
                if self.steps:
                    last_k = max(self.steps)
                    if self.steps[last_k].get("status") == "active":
                        self.steps[last_k]["detail"] = str(data["message"])
            elif event_type == "tool_result" and data.get("step") is not None:
                snum = int(data["step"])
                ok = bool(data.get("success"))
                self.steps[snum] = {
                    "step": snum,
                    "tool": data.get("tool", ""),
                    "status": "ok" if ok else "err",
                    "detail": (
                        f"{data.get('output') or 'OK'} ({data.get('duration_ms', 0)} ms)"
                        if ok else f"ERROR: {data.get('error', '')}"
                    ),
                }
            elif event_type == "verification_result":
                self.verification = {
                    "verified": bool(data.get("verified")),
                    "summary": data.get("summary", ""),
                    "checks": list(data.get("checks") or []),
                }
            elif event_type == "task_stage" and data.get("message"):
                self.current_operation = str(data["message"])
            elif event_type == "activity_update" and isinstance(data.get("items"), list):
                self.activity = list(data["items"])
            elif event_type == "visual_component" and isinstance(data.get("component"), dict):
                self.components.append(data["component"])
            elif event_type == "answer_delta" and data.get("delta"):
                self.streamed_text += str(data["delta"])
            elif event_type == "answer_completed" and data.get("content") is not None:
                self.streamed_text = str(data["content"])

            self.seq += 1
            evt = {
                "seq": self.seq,
                "task_id": self.task_id,
                "conversation_id": self.conversation_id,
                "type": event_type,
                "state": self.state,
                "current_operation": self.current_operation,
                "timestamp": round(time.time(), 3),
                **data,
            }
            self.events.append(evt)
            if len(self.events) > 400:
                self.events = self.events[-300:]

            dead = []
            for q in self._subscribers:
                try:
                    q.put_nowait(evt)
                except Exception:
                    dead.append(q)
            for d in dead:
                self._subscribers.remove(d)
            return evt

    def subscribe(self, after_seq: int = 0) -> tuple[queue.Queue, Callable[[], None]]:
        """Subscribe to live task events, replaying unseen events or emitting snapshot_sync on replay-window gaps."""
        with self._lock:
            q: queue.Queue = queue.Queue(maxsize=500)
            earliest_seq = int(self.events[0].get("seq", 0)) if self.events else (self.seq + 1)
            has_replay_gap = after_seq > 0 and (
                (not self.events and self.seq > after_seq)
                or (self.events and earliest_seq > after_seq + 1)
            )
            if has_replay_gap:
                ordered_steps = [self.steps[k] for k in sorted(self.steps)]
                try:
                    q.put_nowait({
                        "seq": self.seq,
                        "task_id": self.task_id,
                        "conversation_id": self.conversation_id,
                        "type": "snapshot_sync",
                        "state": self.state,
                        "current_operation": self.current_operation,
                        "streamed_text": self.streamed_text,
                        "components": list(self.components),
                        "activity": list(self.activity),
                        "artifacts": list(self.artifacts),
                        "plan": list(self.plan),
                        "steps": ordered_steps,
                        "verification": dict(self.verification),
                        "timestamp": round(time.time(), 3),
                    })
                except queue.Full:
                    pass
            for evt in self.events:
                if int(evt.get("seq", 0)) > after_seq:
                    try:
                        q.put_nowait(evt)
                    except queue.Full:
                        break
            self._subscribers.append(q)

        def unsubscribe() -> None:
            with self._lock:
                if q in self._subscribers:
                    self._subscribers.remove(q)

        return q, unsubscribe


class TaskManager:
    """Thread-safe singleton task execution registry."""

    def __init__(self, max_history: int = 80) -> None:
        self._tasks: dict[str, AriaTask] = {}
        self._current_task_id: Optional[str] = None
        self._lock = threading.Lock()
        self._max_history = max_history

    def create_task(
        self,
        command: str,
        model_used: str = "",
        conversation_id: str = "",
        profile: str = "balanced",
        attachments: list[dict[str, Any]] | None = None,
    ) -> AriaTask:
        """Create and register a new task."""
        with self._lock:
            task_id = str(uuid.uuid4())[:8]
            task = AriaTask(
                task_id=task_id,
                conversation_id=conversation_id,
                command=command,
                model_used=model_used,
                profile=profile,
                attachments=list(attachments or []),
                state=TaskState.QUEUED,
                current_operation="Understanding your request...",
            )
            self._tasks[task_id] = task
            self._current_task_id = task_id

            if len(self._tasks) > self._max_history:
                for old_id in list(self._tasks.keys()):
                    if old_id != self._current_task_id and not self._tasks[old_id].is_active:
                        del self._tasks[old_id]
                        if len(self._tasks) <= self._max_history:
                            break

            task.emit_event(
                "task_created",
                {"command": command, "model_used": model_used, "conversation_id": conversation_id},
                new_state=TaskState.QUEUED,
                current_operation="Understanding your request...",
            )
            return task

    def get_task(self, task_id: str) -> Optional[AriaTask]:
        with self._lock:
            return self._tasks.get(task_id)

    def get_current_task(self) -> Optional[AriaTask]:
        with self._lock:
            if self._current_task_id:
                return self._tasks.get(self._current_task_id)
            return None

    def get_active_task(self) -> Optional[AriaTask]:
        with self._lock:
            if self._current_task_id:
                t = self._tasks.get(self._current_task_id)
                if t and t.is_active:
                    return t
            for t in reversed(list(self._tasks.values())):
                if t.is_active:
                    return t
            return None

    def get_task_for_conversation(self, conversation_id: str) -> Optional[AriaTask]:
        with self._lock:
            for t in reversed(list(self._tasks.values())):
                if t.conversation_id == conversation_id:
                    return t
            return None

    def pause_active_task(self, takeover: bool = False) -> Optional[AriaTask]:
        task = self.get_active_task()
        if not task or task.state in TERMINAL_TASK_STATES:
            return None
        task.takeover_mode = takeover
        task.pause_event.set()
        msg = "Manual take-over active — click Resume when ready." if takeover else "Paused by user."
        task.emit_event(
            "execution_paused",
            {"takeover": takeover, "message": msg},
            new_state=TaskState.PAUSED,
            current_operation=msg,
        )
        return task

    def resume_active_task(self) -> Optional[AriaTask]:
        task = self.get_active_task()
        if not task or task.state in TERMINAL_TASK_STATES:
            return None
        task.takeover_mode = False
        task.pause_event.clear()
        task.emit_event(
            "execution_resumed",
            {"message": "Resumed execution."},
            new_state=TaskState.EXECUTING,
            current_operation="Resuming task...",
        )
        return task

    def cancel_active_task(self, reason: str = "Cancelled by user") -> bool:
        with self._lock:
            task = self._tasks.get(self._current_task_id) if self._current_task_id else None
            if not task or task.state in TERMINAL_TASK_STATES:
                task = next((t for t in reversed(list(self._tasks.values())) if t.is_active), None)
            if not task:
                return False

            task.pause_event.clear()
            task.cancel_event.set()
            task.completed_at = time.time()
            task.completed_mono = time.monotonic()
            task.error = reason
            task.final_output = task.final_output or "Task stopped by user. No further operations will execute."
            task.emit_event(
                "task_cancelled",
                {"reason": reason, "message": task.final_output, "cancelled": True},
                new_state=TaskState.CANCELLED,
                current_operation="Stopped",
            )
            return True


# Global TaskManager instance
task_manager = TaskManager()

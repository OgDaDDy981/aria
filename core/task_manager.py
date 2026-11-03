"""
ARIA — Task Manager & Execution State Registry
Maintains full lifecycle, state transitions, event queuing, and thread-safe SSE streaming.
"""

import time
import uuid
import queue
import threading
from typing import Optional, Callable
from dataclasses import dataclass, field


class TaskState:
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    PLANNING = "PLANNING"
    RUNNING = "RUNNING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    RECOVERING = "RECOVERING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class AriaTask:
    task_id: str
    command: str
    state: str = TaskState.CREATED
    model_used: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    events: list[dict] = field(default_factory=list)
    result: Optional[object] = None
    final_output: str = ""
    error: Optional[str] = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _subscribers: list[queue.Queue] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "command": self.command,
            "state": self.state,
            "model_used": self.model_used,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "event_count": len(self.events),
            "final_output": self.final_output[:200] if self.final_output else "",
            "error": self.error,
        }

    def emit_event(self, event_type: str, data: dict, new_state: Optional[str] = None):
        """Emit an event to the task's history and notify active SSE subscribers."""
        with self._lock:
            if new_state:
                self.state = new_state

            evt = {
                "task_id": self.task_id,
                "type": event_type,
                "state": self.state,
                "timestamp": round(time.time(), 3),
                **data
            }
            self.events.append(evt)

            # Broadcast to live subscribers
            dead = []
            for q in self._subscribers:
                try:
                    q.put_nowait(evt)
                except Exception:
                    dead.append(q)
            for d in dead:
                self._subscribers.remove(d)

    def subscribe(self) -> tuple[queue.Queue, Callable[[], None]]:
        """Subscribe to live task events with SSE keep-alive."""
        with self._lock:
            q = queue.Queue(maxsize=500)
            # Replay all past events so client never misses events on reconnect
            for evt in self.events:
                q.put_nowait(evt)
            self._subscribers.append(q)

        def unsubscribe():
            with self._lock:
                if q in self._subscribers:
                    self._subscribers.remove(q)

        return q, unsubscribe


class TaskManager:
    """Singleton task execution registry."""

    def __init__(self, max_history: int = 50):
        self._tasks: dict[str, AriaTask] = {}
        self._current_task_id: Optional[str] = None
        self._lock = threading.Lock()
        self._max_history = max_history

    def create_task(self, command: str, model_used: str = "") -> AriaTask:
        """Create and register a new task."""
        with self._lock:
            task_id = str(uuid.uuid4())[:8]
            task = AriaTask(task_id=task_id, command=command, model_used=model_used)
            self._tasks[task_id] = task
            self._current_task_id = task_id

            # Prune old tasks if exceeding max history
            if len(self._tasks) > self._max_history:
                oldest_id = next(iter(self._tasks))
                if oldest_id != self._current_task_id:
                    del self._tasks[oldest_id]

            task.emit_event("task_created", {
                "command": command,
                "model_used": model_used
            }, new_state=TaskState.CREATED)

            return task

    def get_task(self, task_id: str) -> Optional[AriaTask]:
        """Fetch task by ID."""
        with self._lock:
            return self._tasks.get(task_id)

    def get_current_task(self) -> Optional[AriaTask]:
        """Fetch current active task."""
        with self._lock:
            if self._current_task_id:
                return self._tasks.get(self._current_task_id)
            return None

    def cancel_active_task(self, reason: str = "Cancelled by user") -> bool:
        """Cancel the currently active task."""
        with self._lock:
            task = self._tasks.get(self._current_task_id) if self._current_task_id else None
            if not task or task.state in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED):
                return False

            task.cancel_event.set()
            task.emit_event("task_cancelled", {
                "reason": reason
            }, new_state=TaskState.CANCELLED)
            task.completed_at = time.time()
            return True


# Global TaskManager instance
task_manager = TaskManager()

"""
ARIA — Plan Preview / Dry-Run, Background Task Queue & Windows Desktop Notifications (Phase 4)
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
import weakref
from typing import Any, Callable, Optional

from core.intent import build_task_contract
from core.lifecycle import lifecycle_manager
from memory.database import db
from memory.logger import logger
from safety.security import PermissionLevel


def send_windows_desktop_notification(title: str, message: str) -> bool:
    """Emit a native Windows notification cleanly without external dependencies."""
    if os.name != "nt":
        return False
    safe_title = str(title or "ARIA").replace("'", "''")[:90]
    safe_msg = str(message or "").replace("'", "''")[:200]
    ps_script = (
        "[void][System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms');"
        "$n = New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon = [System.Drawing.SystemIcons]::Information;"
        "$n.Visible = $true;"
        f"$n.ShowBalloonTip(4000, '{safe_title}', '{safe_msg}', [System.Windows.Forms.ToolTipIcon]::Info);"
        "Start-Sleep -Milliseconds 300; $n.Dispose()"
    )
    if lifecycle_manager.is_shutting_down:
        return False
    try:
        proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        lifecycle_manager.register_process(proc, "win-notify", category="subprocess", owned=True)
        return True
    except Exception:
        return False


def build_dry_run_preview(
    command: str,
    tools_registry: Any,
    security_engine: Any,
    *,
    requested_mode: str = "auto",
) -> dict[str, Any]:
    """
    Generate an inspectable Plan Preview / Dry-Run report without running ANY mutating tools.
    Surfaces intent, scoped tool budget, proposed outline, and SecurityEngine effect classification.
    """
    contract = build_task_contract(command, requested_mode=requested_mode)
    scoped = tools_registry.get_ollama_tools(contract=contract)
    tool_names = [t["function"]["name"] for t in scoped if isinstance(t, dict) and "function" in t]

    checks: list[dict[str, Any]] = []
    for tname in tool_names:
        spec = tools_registry.get_tool_spec(tname)
        sec_info: dict[str, Any] = {}
        if security_engine is not None and hasattr(security_engine, "validate_tool_call"):
            try:
                sec_res = security_engine.validate_tool_call(tname, {})
                sec_info = {
                    "allowed": bool(getattr(sec_res, "allowed", True)),
                    "permission": getattr(sec_res, "permission", PermissionLevel.ASK),
                    "risk_level": str(getattr(sec_res, "risk_level", "unknown")),
                    "reason": str(getattr(sec_res, "reason", "")),
                }
            except Exception:
                sec_info = {}
        checks.append({
            "tool": tname,
            "side_effects": getattr(spec, "side_effects", "none") if spec else "unknown",
            "default_permission": sec_info.get("permission", getattr(spec, "permission_level", PermissionLevel.ASK) if spec else PermissionLevel.ASK),
            "risk_level": sec_info.get("risk_level", "unknown"),
            "allowed": sec_info.get("allowed", True),
            "security_reason": sec_info.get("reason", ""),
        })

    return {
        "dry_run": True,
        "command": command,
        "intent": contract.intent,
        "response_mode": contract.response_mode,
        "objective": contract.objective,
        "tool_budget": len(tool_names),
        "allowed_tools": tool_names,
        "security_overview": checks,
        "requires_confirmation": any(c["default_permission"] == PermissionLevel.ASK for c in checks) or bool(contract.intent in ("communication", "file_management", "browser_operation", "desktop_operation")),
        "contract": contract.to_dict(),
    }


class BackgroundTaskQueue:
    """FIFO sequential background runner so queued tasks execute one at a time on 6 GB VRAM."""

    def __init__(
        self,
        runner_fn: Callable[[dict[str, Any]], dict[str, Any]],
        notify_fn: Optional[Callable[[str, str, dict[str, Any]], None]] = None,
    ) -> None:
        self._runner_fn = runner_fn
        self._notify_fn = notify_fn
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        try:
            self_ref = weakref.ref(self)
            lifecycle_manager.register_shutdown_hook(
                f"task_queue:{id(self)}",
                lambda r=self_ref: (r().stop() if r() is not None else None),
                priority=14,
                idle_reclaim=False,
            )
        except Exception:
            pass

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="ARIA-Task-Queue")
        self._thread.start()
        try:
            lifecycle_manager.register_thread("task-queue", self._thread, stop_fn=self.stop, join_timeout=1.2)
        except Exception:
            pass

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=1.2)
            except Exception:
                pass

    def wake(self) -> None:
        self._wake.set()

    def process_one(self, db_obj: Any = db) -> dict[str, Any] | None:
        if self._stop.is_set() or lifecycle_manager.is_shutting_down:
            return None
        try:
            job = db_obj.pop_next_queued_task()
        except Exception as exc:
            logger.warning(f"Task queue pop failed (will retry): {exc}", "QUEUE")
            return None
        if not job:
            return None
        qid = job["id"]
        try:
            with lifecycle_manager.dependency_lease("task_queue", owner=f"queue:{qid}"):
                res = self._runner_fn(job)
            ok = bool(res.get("success", False)) if isinstance(res, dict) else False
            summary = str((res or {}).get("summary") or (res or {}).get("final_output") or ("Completed cleanly" if ok else "Failed"))[:900] if isinstance(res, dict) else "Failed"
            err = str((res or {}).get("error") or "") if isinstance(res, dict) else "Invalid task result"
            db_obj.complete_queued_task(qid, status="completed" if ok else "failed", result_summary=summary, error=err)
            title = f"Queue Task {'Done' if ok else 'Failed'}"
            if self._notify_fn:
                try:
                    self._notify_fn(title, summary[:160], {"queue_id": qid, "success": ok, "summary": summary, "error": err})
                except Exception as n_exc:
                    logger.warning(f"Task queue notification failed for {qid}: {n_exc}", "QUEUE")
            return {"id": qid, "success": ok, "summary": summary, "error": err}
        except Exception as e:
            try:
                db_obj.complete_queued_task(qid, status="failed", error=str(e))
            except Exception as db_exc:
                logger.warning(f"Task queue completion update failed for {qid}: {db_exc}", "QUEUE")
            if self._notify_fn:
                try:
                    self._notify_fn("Queue Task Failed", str(e)[:160], {"queue_id": qid, "success": False, "error": str(e)})
                except Exception as n_exc:
                    logger.warning(f"Task queue failure notification error for {qid}: {n_exc}", "QUEUE")
            return {"id": qid, "success": False, "error": str(e)}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                did = self.process_one(db)
            except Exception as exc:
                logger.warning(f"Task queue worker loop error (continuing): {exc}", "QUEUE")
                did = None
            if did is None:
                self._wake.wait(timeout=4.0)
                self._wake.clear()
            else:
                time.sleep(0.2)

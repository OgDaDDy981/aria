"""
ARIA — Battery & Idle-Aware Safe Routine Scheduler (Phase 4)
Executes saved procedural routines on schedule ONLY when:
  - Battery / AC constraints are satisfied (`run_on_battery` check)
  - User idle constraints are satisfied when configured (`GetLastInputInfo`)
  - Mandatory SecurityEngine effect-boundary verification gates EVERY consequential/external step
"""
from __future__ import annotations

import ctypes
import threading
import time
import weakref
from typing import Any, Callable, Optional

from core.hardware import hardware_monitor
from core.lifecycle import lifecycle_manager
from memory.logger import logger
from safety.security import PermissionLevel, SecurityEngine


def get_windows_idle_seconds() -> float:
    """Query seconds since last keyboard/mouse user input via Win32 GetLastInputInfo (fail-closed)."""
    try:
        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        kernel32 = ctypes.windll.kernel32
        kernel32.GetTickCount64.argtypes = []
        kernel32.GetTickCount64.restype = ctypes.c_uint64
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            tick_now_64 = int(kernel32.GetTickCount64())
            elapsed_ms = (tick_now_64 - int(lii.dwTime)) & 0xFFFFFFFF
            return max(0.0, elapsed_ms / 1000.0)
    except Exception:
        pass
    # Fail closed: assume user may be active if idle probe fails
    return 0.0


class RoutineScheduler:
    """Low-overhead scheduler over ARIA procedural workflows enforcing hardware & security gates."""

    def __init__(
        self,
        *,
        db_obj: Any,
        security_engine: SecurityEngine,
        tools_registry: Any,
        approval_cb: Optional[Callable[[str, str, str], bool]] = None,
        idle_threshold_s: float = 60.0,
        job_timeout_s: float = 300.0,
    ) -> None:
        self._db = db_obj
        self._security = security_engine
        self._tools = tools_registry
        self._approval_cb = approval_cb
        self._idle_threshold_s = idle_threshold_s
        self._job_timeout_s = max(1.0, float(job_timeout_s))
        self._stop = threading.Event()
        self._run_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        try:
            self_ref = weakref.ref(self)
            lifecycle_manager.register_shutdown_hook(
                f"scheduler:{id(self)}",
                lambda r=self_ref: (r().stop() if r() is not None else None),
                priority=12,
                idle_reclaim=False,
            )
        except Exception:
            pass

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="ARIA-Scheduler")
        self._thread.start()
        try:
            lifecycle_manager.register_thread("scheduler", self._thread, stop_fn=self.stop, join_timeout=1.2)
        except Exception:
            pass

    def stop(self) -> None:
        self._stop.set()
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=1.2)
            except Exception:
                pass

    def run_due_schedules_once(self, *, now: float | None = None, idle_s_override: float | None = None) -> list[dict[str, Any]]:
        """Evaluate all enabled schedules due at `now` and run permitted routines safely."""
        if not self._run_lock.acquire(blocking=False):
            return []
        try:
            return self._run_due_schedules_locked(now=now, idle_s_override=idle_s_override)
        finally:
            self._run_lock.release()

    def _run_due_schedules_locked(self, *, now: float | None = None, idle_s_override: float | None = None) -> list[dict[str, Any]]:
        ts_now = time.time() if now is None else float(now)
        metrics = hardware_monitor.get_live_metrics(gpu_poll_interval_s=30.0)
        on_battery = bool(metrics.get("on_battery", False))
        idle_s = get_windows_idle_seconds() if idle_s_override is None else float(idle_s_override)

        workflows = {w["id"]: w for w in self._db.list_workflows()}
        outcomes: list[dict[str, Any]] = []

        for sch in self._db.list_schedules():
            if self._stop.is_set() or lifecycle_manager.is_shutting_down:
                break
            if not sch.get("enabled") or float(sch.get("next_run_at") or 0) > ts_now:
                continue
            sid = sch["id"]
            interval_s = max(60, int(sch.get("interval_minutes") or 60) * 60)
            planned_at = float(sch.get("next_run_at") or 0.0)
            if planned_at > 0 and planned_at <= ts_now:
                # Anchor next fire time to the original schedule slot, skipping missed cycles cleanly.
                missed_cycles = int((ts_now - planned_at) // interval_s) + 1
                next_due = planned_at + missed_cycles * interval_s
            else:
                next_due = ts_now + interval_s

            if on_battery and not sch.get("run_on_battery"):
                self._db.update_schedule_state(sid, last_status="deferred_battery", next_run_at=ts_now + 300)
                outcomes.append({"schedule_id": sid, "status": "deferred_battery"})
                continue

            if sch.get("require_idle") and idle_s < self._idle_threshold_s:
                self._db.update_schedule_state(sid, last_status="deferred_user_active", next_run_at=ts_now + 120)
                outcomes.append({"schedule_id": sid, "status": "deferred_user_active"})
                continue

            wf = workflows.get(sch.get("routine_id"))
            if not wf:
                self._db.update_schedule_state(sid, last_status="missing_routine", next_run_at=next_due)
                outcomes.append({"schedule_id": sid, "status": "missing_routine"})
                continue

            # Persist next_run_at BEFORE executing side-effectful steps to avoid crash-replay loops
            self._db.update_schedule_state(sid, last_status="running", next_run_at=next_due)

            steps = list(wf.get("steps") or [])
            job_cancel = threading.Event()
            job_result: dict[str, Any] = {"ok_all": False, "last_note": "error: unexpected failure"}

            def _run_job() -> None:
                ok_local = True
                note_local = "completed"
                try:
                    with lifecycle_manager.dependency_lease("scheduler", owner=f"schedule:{sid}"):
                        for st in steps:
                            if self._stop.is_set() or job_cancel.is_set() or lifecycle_manager.is_shutting_down:
                                ok_local = False
                                note_local = "timed_out" if job_cancel.is_set() else "cancelled_on_shutdown"
                                break
                            tname = str(st.get("tool_name") or "")
                            params = dict(st.get("params") or {})
                            sec = self._security.validate_tool_call(tname, params)
                            if not sec.allowed:
                                ok_local = False
                                note_local = f"blocked: {sec.reason}"
                                self._db.log_audit("SCHEDULER", tname, sec.risk_level, "BLOCKED", sec.reason)
                                break
                            if sec.permission == PermissionLevel.ASK:
                                approved = False
                                if self._approval_cb:
                                    approved = bool(self._approval_cb(f"Scheduled: {sch['name']}", f"Approve scheduled '{tname}': {sec.reason}", sec.risk_level))
                                self._db.log_audit("SCHEDULER", tname, sec.risk_level, "APPROVED" if approved else "DENIED", sec.reason)
                                if not approved:
                                    ok_local = False
                                    note_local = f"approval_denied: {tname}"
                                    break
                            res = self._tools.execute(
                                tname,
                                params,
                                trusted_meta={
                                    "execution_mode": "background",
                                    "default_headless": True,
                                    "browser_visible": False,
                                    "allow_physical_input": False,
                                    "enforce_visibility_policy": True,
                                    "source": "scheduler",
                                },
                            )
                            if not res.success:
                                ok_local = False
                                note_local = f"step_failed: {res.error}"
                                break
                except Exception as exc:
                    ok_local = False
                    note_local = f"error: {exc}"
                    logger.warning(f"Scheduled job '{sid}' raised exception: {exc}", "SCHEDULER")
                job_result["ok_all"] = ok_local
                job_result["last_note"] = note_local

            worker = threading.Thread(target=_run_job, daemon=True, name=f"ARIA-SchedJob-{sid}")
            worker.start()
            worker.join(timeout=self._job_timeout_s)
            if worker.is_alive():
                job_cancel.set()
                ok_all = False
                last_note = f"timed_out ({int(self._job_timeout_s)}s)"
                logger.warning(f"Scheduled job '{sid}' exceeded {self._job_timeout_s}s timeout; moving on.", "SCHEDULER")
            else:
                ok_all = bool(job_result["ok_all"])
                last_note = str(job_result["last_note"])

            try:
                self._db.update_schedule_state(sid, last_status=last_note, next_run_at=next_due)
            except Exception as db_exc:
                logger.warning(f"Failed updating schedule state for '{sid}': {db_exc}", "SCHEDULER")
            outcomes.append({"schedule_id": sid, "status": last_note, "success": ok_all})
        return outcomes

    def _loop(self) -> None:
        while not self._stop.wait(timeout=30.0):
            try:
                self.run_due_schedules_once()
            except Exception as e:
                logger.debug(f"Scheduler loop warning: {e}", "SCHEDULER")

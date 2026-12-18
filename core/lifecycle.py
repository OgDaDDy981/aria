"""
ARIA — Unified Zero-Leftover Lifecycle & Process Supervisor (Windows 11)
Ensures every ARIA-owned child process, daemon, browser, indexer, GPU weight,
background thread, hotkey listener, and SQLite WAL connection starts on demand
and is deterministically stopped/unloaded/terminated on ARIA exit or force-close.
"""

from __future__ import annotations

import atexit
import ctypes
import ctypes.wintypes as wintypes
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from memory.logger import logger

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000


if os.name == "nt":
    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


def _win32_is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    h = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return int(code.value) == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(h)


def _terminate_pid_best_effort(pid: int, *, wait_s: float = 1.0) -> bool:
    """Terminate process + child tree cleanly without UAC or hangs."""
    if pid <= 0 or not _win32_is_pid_alive(pid):
        return True
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=max(1.5, wait_s),
                creationflags=CREATE_NO_WINDOW,
                shell=False,
            )
        except Exception:
            pass
        if not _win32_is_pid_alive(pid):
            return True
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.TerminateProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = kernel32.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
            if h:
                try:
                    kernel32.TerminateProcess(h, 1)
                finally:
                    kernel32.CloseHandle(h)
        except Exception:
            pass
        deadline = time.monotonic() + min(1.0, wait_s)
        while time.monotonic() < deadline:
            if not _win32_is_pid_alive(pid):
                return True
            time.sleep(0.05)
        return not _win32_is_pid_alive(pid)
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return True


class _WindowsJobSupervisor:
    """Kernel-enforced JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE handle for ARIA child processes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handle: int | None = None
        self._self_assigned = False
        self._init_error = ""
        if os.name == "nt":
            self._init_job()

    def _init_job(self) -> None:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.GetCurrentProcess.argtypes = []
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                self._init_error = f"CreateJobObjectW failed (winerr={ctypes.get_last_error()})"
                return

            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok_set = kernel32.SetInformationJobObject(
                job,
                _JobObjectExtendedLimitInformation,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok_set:
                self._init_error = f"SetInformationJobObject failed (winerr={ctypes.get_last_error()})"
                kernel32.CloseHandle(job)
                return

            self._handle = int(job)
            # Assign current process so children inherit kernel kill-on-close protection (Windows 8+ supports nested jobs)
            ok_self = bool(kernel32.AssignProcessToJobObject(wintypes.HANDLE(self._handle), kernel32.GetCurrentProcess()))
            self._self_assigned = ok_self
        except Exception as exc:
            self._init_error = str(exc)

    @property
    def active(self) -> bool:
        return bool(self._handle)

    @property
    def self_assigned(self) -> bool:
        return bool(self._self_assigned)

    def assign_pid(self, pid: int) -> bool:
        if os.name != "nt" or not self._handle or pid <= 0:
            return False
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            proc_h = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
            if not proc_h:
                return False
            try:
                return bool(kernel32.AssignProcessToJobObject(wintypes.HANDLE(self._handle), proc_h))
            finally:
                kernel32.CloseHandle(proc_h)
        except Exception:
            return False

    def is_pid_in_job(self, pid: int) -> bool:
        if os.name != "nt" or not self._handle or pid <= 0:
            return False
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
            kernel32.IsProcessInJob.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            proc_h = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not proc_h:
                return False
            try:
                res = wintypes.BOOL(False)
                if kernel32.IsProcessInJob(proc_h, wintypes.HANDLE(self._handle), ctypes.byref(res)):
                    return bool(res.value)
                return False
            finally:
                kernel32.CloseHandle(proc_h)
        except Exception:
            return False

    def close(self) -> None:
        with self._lock:
            h = self._handle
            self._handle = None
            self._self_assigned = False
        if os.name == "nt" and h:
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle(wintypes.HANDLE(h))
            except Exception:
                pass


@dataclass
class ManagedProcessRecord:
    pid: int
    name: str
    category: str = "subprocess"
    owned: bool = True
    started_at: float = field(default_factory=time.time)
    proc_obj: Any = None
    stop_fn: Optional[Callable[[], Any]] = None
    in_job: bool = False


@dataclass
class _ManagedThreadRecord:
    name: str
    thread: threading.Thread
    stop_fn: Optional[Callable[[], Any]] = None
    join_timeout: float = 1.2


@dataclass
class _ShutdownHookRecord:
    name: str
    fn: Callable[[], Any]
    priority: int = 50
    idle_reclaim: bool = False


class LifecycleManager:
    """Central zero-leftover supervisor across ARIA processes, daemons, GPUs, threads, and WAL DB."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._job = _WindowsJobSupervisor()
        self._processes: dict[int, ManagedProcessRecord] = {}
        self._threads: dict[str, _ManagedThreadRecord] = {}
        self._hooks: dict[str, _ShutdownHookRecord] = {}
        self._shutting_down = False
        self._shutdown_count = 0
        self._last_shutdown_reason = ""
        self._exit_handlers_installed = False
        self._win_ctrl_handler_ref: Any = None

        # Managed daemon flags/state & lifecycle preferences
        self.everything_enabled: bool = True
        self.manage_everything_lifecycle: bool = True
        self.start_everything_with_aria: bool = False
        self.stop_ollama_on_exit: bool = False
        self.everything_started_by_aria: bool = False
        self.everything_pid: int = 0
        self.everything_exe: str = ""
        self.ollama_started_by_aria: bool = False
        self.ollama_pid: int = 0

    def configure_from_prefs(self, prefs: dict[str, Any] | None) -> None:
        """Apply persisted user lifecycle preferences safely."""
        if not isinstance(prefs, dict):
            return
        with self._lock:
            if "everything_enabled" in prefs:
                self.everything_enabled = bool(prefs["everything_enabled"])
            if "manage_everything_lifecycle" in prefs:
                self.manage_everything_lifecycle = bool(prefs["manage_everything_lifecycle"])
            if "start_everything_with_aria" in prefs:
                self.start_everything_with_aria = bool(prefs["start_everything_with_aria"])
            if "stop_ollama_on_exit" in prefs:
                self.stop_ollama_on_exit = bool(prefs["stop_ollama_on_exit"])

    # ── Registration APIs ─────────────────────────────────────────────────────

    @property
    def job_active(self) -> bool:
        return self._job.active

    @property
    def job_self_assigned(self) -> bool:
        return self._job.self_assigned

    def assign_pid_to_job(self, pid: int) -> bool:
        return self._job.assign_pid(pid)

    def is_pid_in_job(self, pid: int) -> bool:
        return self._job.is_pid_in_job(pid)

    def register_process(
        self,
        proc_or_pid: Any,
        name: str,
        *,
        category: str = "subprocess",
        owned: bool = True,
        stop_fn: Optional[Callable[[], Any]] = None,
    ) -> int:
        pid = int(getattr(proc_or_pid, "pid", proc_or_pid) or 0)
        if pid <= 0:
            return 0
        in_job = self._job.assign_pid(pid) or self._job.is_pid_in_job(pid)
        with self._lock:
            self._processes[pid] = ManagedProcessRecord(
                pid=pid,
                name=str(name or f"pid-{pid}"),
                category=category,
                owned=bool(owned),
                proc_obj=proc_or_pid if hasattr(proc_or_pid, "poll") else None,
                stop_fn=stop_fn,
                in_job=in_job,
            )
        return pid

    def unregister_process(self, proc_or_pid: Any) -> None:
        pid = int(getattr(proc_or_pid, "pid", proc_or_pid) or 0)
        if pid <= 0:
            return
        with self._lock:
            self._processes.pop(pid, None)

    def register_thread(
        self,
        name: str,
        thread: threading.Thread,
        *,
        stop_fn: Optional[Callable[[], Any]] = None,
        join_timeout: float = 1.2,
    ) -> None:
        if not name or thread is None:
            return
        with self._lock:
            self._threads[name] = _ManagedThreadRecord(
                name=name,
                thread=thread,
                stop_fn=stop_fn,
                join_timeout=max(0.2, float(join_timeout or 1.2)),
            )

    def register_shutdown_hook(
        self,
        name: str,
        fn: Callable[[], Any],
        *,
        priority: int = 50,
        idle_reclaim: bool = False,
    ) -> None:
        if not name or not callable(fn):
            return
        with self._lock:
            self._hooks[name] = _ShutdownHookRecord(
                name=name,
                fn=fn,
                priority=int(priority),
                idle_reclaim=bool(idle_reclaim),
            )

    def unregister_shutdown_hook(self, name: str) -> None:
        if not name:
            return
        with self._lock:
            self._hooks.pop(name, None)

    # ── Status & Manual Idle Reclamation (ARIA Doctor) ────────────────────────

    def _prune_dead_processes(self) -> list[ManagedProcessRecord]:
        with self._lock:
            dead_pids: list[int] = []
            live: list[ManagedProcessRecord] = []
            for pid, rec in self._processes.items():
                alive = False
                if rec.proc_obj is not None:
                    try:
                        alive = rec.proc_obj.poll() is None
                    except Exception:
                        alive = _win32_is_pid_alive(pid)
                else:
                    alive = _win32_is_pid_alive(pid)
                if alive:
                    live.append(rec)
                else:
                    dead_pids.append(pid)
            for pid in dead_pids:
                self._processes.pop(pid, None)
            return live

    def get_managed_status(self) -> dict[str, Any]:
        live_procs = self._prune_dead_processes()
        with self._lock:
            active_threads = [
                {"name": t.name, "alive": bool(t.thread.is_alive())}
                for t in self._threads.values()
                if t.thread is not None
            ]
            ev_owned = bool(self.everything_started_by_aria and self.everything_pid and _win32_is_pid_alive(self.everything_pid))
            ol_owned = bool(self.ollama_started_by_aria and self.ollama_pid and _win32_is_pid_alive(self.ollama_pid))
            return {
                "job_object_active": self._job.active,
                "job_self_assigned": self._job.self_assigned,
                "everything_enabled": self.everything_enabled,
                "manage_everything_lifecycle": self.manage_everything_lifecycle,
                "start_everything_with_aria": self.start_everything_with_aria,
                "stop_ollama_on_exit": self.stop_ollama_on_exit,
                "everything_started_by_aria": ev_owned,
                "everything_pid": self.everything_pid if ev_owned else 0,
                "ollama_started_by_aria": ol_owned,
                "ollama_pid": self.ollama_pid if ol_owned else 0,
                "managed_processes": [
                    {
                        "pid": p.pid,
                        "name": p.name,
                        "category": p.category,
                        "owned": p.owned,
                        "in_job": p.in_job,
                    }
                    for p in live_procs
                ],
                "managed_threads": active_threads,
                "registered_hooks": sorted(self._hooks.keys()),
                "shutdown_count": self._shutdown_count,
            }

    def _terminate_managed_processes(self, *, categories: set[str] | None = None, deadline_ts: float) -> int:
        killed = 0
        with self._lock:
            targets = [
                rec for rec in self._processes.values()
                if rec.owned and (categories is None or rec.category in categories)
            ]
        for rec in targets:
            rem = max(0.3, deadline_ts - time.monotonic())
            if rec.stop_fn is not None:
                try:
                    rec.stop_fn()
                except Exception:
                    pass
            if rec.proc_obj is not None:
                try:
                    if rec.proc_obj.poll() is None:
                        rec.proc_obj.terminate()
                        try:
                            rec.proc_obj.wait(timeout=min(0.6, rem))
                        except Exception:
                            rec.proc_obj.kill()
                            rec.proc_obj.wait(timeout=0.3)
                    killed += 1
                except Exception:
                    pass
            if _win32_is_pid_alive(rec.pid):
                if _terminate_pid_best_effort(rec.pid, wait_s=min(1.0, rem)):
                    killed += 1
            with self._lock:
                self._processes.pop(rec.pid, None)
        return killed

    def stop_owned_everything(self, *, timeout_s: float = 2.0) -> dict[str, Any]:
        """Gracefully exit Everything ONLY when started/owned by ARIA."""
        with self._lock:
            started = self.everything_started_by_aria
            pid = self.everything_pid
            exe = self.everything_exe
        if not started:
            return {"stopped": False, "owned": False, "reason": "Everything was not started by ARIA."}

        if exe:
            try:
                subprocess.run(
                    [exe, "-exit"],
                    capture_output=True,
                    text=True,
                    timeout=min(1.8, max(0.5, timeout_s)),
                    creationflags=CREATE_NO_WINDOW,
                    shell=False,
                )
            except Exception:
                pass
        deadline = time.monotonic() + max(0.3, timeout_s)
        while pid and time.monotonic() < deadline:
            if not _win32_is_pid_alive(pid):
                break
            time.sleep(0.08)
        if pid and _win32_is_pid_alive(pid):
            _terminate_pid_best_effort(pid, wait_s=0.6)
        with self._lock:
            if pid:
                self._processes.pop(pid, None)
            self.everything_started_by_aria = False
            self.everything_pid = 0
        logger.info("Stopped ARIA-managed Everything.exe cleanly.", "LIFECYCLE")
        return {"stopped": True, "owned": True, "pid": pid}

    def reclaim_idle_resources(self, *, timeout_s: float = 4.0) -> dict[str, Any]:
        """Manually stop heavy background tools (VRAM, browsers, desktop, owned Everything) while ARIA stays up."""
        t0 = time.monotonic()
        deadline = t0 + max(1.0, timeout_s)
        results: dict[str, Any] = {}
        with self._lock:
            idle_hooks = sorted((h for h in self._hooks.values() if h.idle_reclaim), key=lambda x: x.priority)
        for hk in idle_hooks:
            if time.monotonic() >= deadline:
                break
            try:
                results[hk.name] = hk.fn()
            except Exception as exc:
                results[hk.name] = f"error: {exc}"
        ev_res = self.stop_owned_everything(timeout_s=min(2.0, max(0.4, deadline - time.monotonic())))
        killed = self._terminate_managed_processes(
            categories={"browser", "desktop", "code_runner", "sandbox", "mcp", "everything", "voice"},
            deadline_ts=deadline,
        )
        return {
            "success": True,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "hooks": results,
            "everything": ev_res,
            "processes_terminated": killed,
        }

    # ── Global Shutdown (Idempotent, Fast, Bounded) ───────────────────────────

    def shutdown_all(self, reason: str = "exit", *, timeout_s: float = 4.5, force: bool = False) -> dict[str, Any]:
        """Idempotent global shutdown stopping every subsystem, daemon, VRAM weight, and DB WAL."""
        with self._lock:
            if self._shutting_down:
                return {"already_running": True, "reason": self._last_shutdown_reason}
            if self._shutdown_count > 0 and not force:
                return {"already_completed": True, "shutdown_count": self._shutdown_count, "reason": self._last_shutdown_reason}
            self._shutting_down = True
            self._last_shutdown_reason = reason
            hooks = sorted(self._hooks.values(), key=lambda h: h.priority)
            threads = list(self._threads.values())

        t0 = time.monotonic()
        deadline = t0 + max(1.5, float(timeout_s or 4.5))
        hook_outcomes: dict[str, Any] = {}
        try:
            # 1. Execute non-DB ordered shutdown hooks (< priority 85)
            for hk in [h for h in hooks if h.priority < 85]:
                if time.monotonic() >= deadline - 0.5:
                    break
                try:
                    hook_outcomes[hk.name] = hk.fn()
                except Exception as exc:
                    hook_outcomes[hk.name] = f"error: {exc}"

            # 2. Stop ARIA-owned Everything.exe cleanly (-exit flushes DB)
            if self.everything_started_by_aria:
                hook_outcomes["everything"] = self.stop_owned_everything(
                    timeout_s=min(1.6, max(0.4, deadline - time.monotonic()))
                )

            # 3. Signal and briefly join registered background threads
            for tr in threads:
                if tr.stop_fn is not None:
                    try:
                        tr.stop_fn()
                    except Exception:
                        pass
            for tr in threads:
                rem = max(0.05, min(tr.join_timeout, deadline - time.monotonic()))
                if tr.thread.is_alive() and tr.thread is not threading.current_thread() and rem > 0.05:
                    try:
                        tr.thread.join(timeout=rem)
                    except Exception:
                        pass

            # 4. Terminate any remaining owned child processes still alive
            killed = self._terminate_managed_processes(deadline_ts=deadline)

            # 5. Late finalization hooks (priority >= 85: e.g., Ollama server exit if configured, SQLite WAL checkpoint)
            for hk in [h for h in hooks if h.priority >= 85]:
                try:
                    hook_outcomes[hk.name] = hk.fn()
                except Exception as exc:
                    hook_outcomes[hk.name] = f"error: {exc}"

            with self._lock:
                self._shutdown_count += 1
            return {
                "success": True,
                "reason": reason,
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
                "hooks": hook_outcomes,
                "processes_terminated": killed,
            }
        finally:
            with self._lock:
                self._shutting_down = False

    def close_job_object(self) -> None:
        self._job.close()

    # ── Process Exit & Signal Wiring ──────────────────────────────────────────

    def install_exit_handlers(self, on_exit_cb: Optional[Callable[[str], Any]] = None) -> None:
        """Bind shutdown cleanly to atexit, SIGINT/SIGTERM, and Win32 ConsoleCtrlHandler."""
        with self._lock:
            if self._exit_handlers_installed:
                return
            self._exit_handlers_installed = True

        def _invoke(reason: str) -> None:
            try:
                if on_exit_cb is not None:
                    on_exit_cb(reason)
                else:
                    self.shutdown_all(reason=reason)
            except Exception:
                pass

        atexit.register(_invoke, "atexit")

        def _sig_handler(signum: int, frame: Any) -> None:
            _invoke(f"signal_{signum}")
            raise SystemExit(0)

        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    signal.signal(sig, _sig_handler)
                except Exception:
                    pass

        if os.name == "nt":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                HANDLER_ROUTINE = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

                def _ctrl_handler(ctrl_type: int) -> bool:
                    # 0=CTRL_C, 1=CTRL_BREAK, 2=CTRL_CLOSE, 5=CTRL_LOGOFF, 6=CTRL_SHUTDOWN
                    if ctrl_type in (0, 1, 2, 5, 6):
                        _invoke(f"win_ctrl_{ctrl_type}")
                        return False
                    return False

                cb = HANDLER_ROUTINE(_ctrl_handler)
                kernel32.SetConsoleCtrlHandler.argtypes = [HANDLER_ROUTINE, wintypes.BOOL]
                kernel32.SetConsoleCtrlHandler.restype = wintypes.BOOL
                if kernel32.SetConsoleCtrlHandler(cb, True):
                    self._win_ctrl_handler_ref = cb  # Keep GC reference alive
            except Exception:
                pass


lifecycle_manager = LifecycleManager()


def get_lifecycle_manager() -> LifecycleManager:
    return lifecycle_manager


# Ensure Windows kernel job supervisor cleanly closes on final interpreter teardown
atexit.register(lifecycle_manager.close_job_object)

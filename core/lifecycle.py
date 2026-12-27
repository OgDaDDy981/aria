"""
ARIA — Unified Zero-Leftover Lifecycle & Process Supervisor (Windows 11)
Authoritative owner for every ARIA-started child process, daemon, browser,
desktop driver, indexer, GPU weight, background thread, hotkey listener, and
SQLite WAL connection. Starts dependencies on demand with explicit ownership
tracking and deterministically stops/unloads/terminates ARIA-owned resources
on exit or force-close without harming externally owned applications.
"""

from __future__ import annotations

import atexit
from contextlib import contextmanager
import ctypes
import ctypes.wintypes as wintypes
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from memory.logger import logger

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover - optional degraded fallback
    psutil = None  # type: ignore

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CREATE_BREAKAWAY_FROM_JOB = 0x01000000 if os.name == "nt" else 0
_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x00000102
_STILL_ACTIVE = 259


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


def _win32_kernel32() -> Any:
    """Return configured kernel32 handle on Windows."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    return kernel32


def _win32_close_handle(handle: Any) -> None:
    if os.name != "nt" or not handle:
        return
    try:
        _win32_kernel32().CloseHandle(wintypes.HANDLE(int(handle)))
    except Exception:
        pass


def _win32_open_process_handle(pid: int) -> int | None:
    """Open SYNCHRONIZE|QUERY_LIMITED handle so Windows holds process identity against PID reuse."""
    if os.name != "nt" or pid <= 0:
        return None
    try:
        h = _win32_kernel32().OpenProcess(
            _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            int(pid),
        )
        return int(h) if h else None
    except Exception:
        return None


def _win32_is_handle_alive(handle: int | None) -> bool:
    if os.name != "nt" or not handle:
        return False
    try:
        k32 = _win32_kernel32()
        wait_res = int(k32.WaitForSingleObject(wintypes.HANDLE(int(handle)), 0))
        if wait_res != _WAIT_TIMEOUT:
            return False
        code = wintypes.DWORD(0)
        if not k32.GetExitCodeProcess(wintypes.HANDLE(int(handle)), ctypes.byref(code)):
            return False
        return int(code.value) == _STILL_ACTIVE
    except Exception:
        return False


def _win32_get_process_identity(pid: int, *, handle: int | None = None) -> tuple[int, str, float]:
    """Return (creation_filetime_int, normalized_exe_path, epoch_create_time) for PID."""
    if pid <= 0:
        return (0, "", 0.0)
    if os.name != "nt":
        if psutil is not None:
            try:
                p = psutil.Process(int(pid))
                return (0, (p.exe() or "").lower(), float(p.create_time() or 0.0))
            except Exception:
                pass
        return (0, "", 0.0)

    k32 = _win32_kernel32()
    own_handle = False
    h = handle
    if not h:
        h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        own_handle = bool(h)
    if not h:
        return (0, "", 0.0)
    try:
        creation = wintypes.FILETIME()
        exit_t = wintypes.FILETIME()
        kernel_t = wintypes.FILETIME()
        user_t = wintypes.FILETIME()
        ctime_ft = 0
        if k32.GetProcessTimes(
            wintypes.HANDLE(int(h)),
            ctypes.byref(creation),
            ctypes.byref(exit_t),
            ctypes.byref(kernel_t),
            ctypes.byref(user_t),
        ):
            ctime_ft = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)

        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        exe_path = ""
        if k32.QueryFullProcessImageNameW(wintypes.HANDLE(int(h)), 0, buf, ctypes.byref(size)):
            exe_path = os.path.normcase(os.path.normpath(buf.value))

        epoch = 0.0
        if ctime_ft > 116444736000000000:
            epoch = (ctime_ft - 116444736000000000) / 10_000_000.0
        return (ctime_ft, exe_path, epoch)
    except Exception:
        return (0, "", 0.0)
    finally:
        if own_handle and h:
            _win32_close_handle(h)


def _win32_is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = _win32_kernel32()
    h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        # WinError 5 (ERROR_ACCESS_DENIED): protected Session 0 / SYSTEM process is running (never ARIA-owned)
        return int(ctypes.get_last_error() or 0) == 5
    try:
        code = wintypes.DWORD(0)
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return int(code.value) == _STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def _verify_pid_identity(
    pid: int,
    *,
    expected_ctime_ft: int = 0,
    expected_exe: str = "",
    handle: int | None = None,
) -> bool:
    """Return True if PID is alive AND still refers to the same process (anti-PID-reuse guard)."""
    if pid <= 0:
        return False
    if handle is not None:
        if not _win32_is_handle_alive(handle):
            return False
        if expected_ctime_ft <= 0 and not expected_exe:
            return True
        cur_ctime, cur_exe, _ = _win32_get_process_identity(pid, handle=handle)
    else:
        if not _win32_is_pid_alive(pid):
            return False
        if expected_ctime_ft <= 0 and not expected_exe:
            return True
        cur_ctime, cur_exe, _ = _win32_get_process_identity(pid)

    if expected_ctime_ft > 0:
        if cur_ctime <= 0 or cur_ctime != expected_ctime_ft:
            return False
    if expected_exe:
        norm_expected = os.path.normcase(os.path.normpath(expected_exe))
        if cur_exe and cur_exe != norm_expected:
            # Allow basename match only if directory wasn't known at registration
            if os.path.basename(norm_expected) != os.path.basename(cur_exe):
                return False
    return True


@dataclass
class _DescendantSnapshot:
    pid: int
    ctime_ft: int = 0
    exe_path: str = ""
    handle: int | None = None


def _snapshot_descendants(
    root_pid: int,
    *,
    root_ctime_ft: int = 0,
) -> list[_DescendantSnapshot]:
    """Capture children-first descendant PIDs + identities before parent terminates."""
    if root_pid <= 0 or psutil is None:
        return []
    snaps: list[_DescendantSnapshot] = []
    try:
        root = psutil.Process(int(root_pid))
        children = root.children(recursive=True)
        # Terminate deepest children before parents
        for child in reversed(children):
            cpid = int(getattr(child, "pid", 0) or 0)
            if cpid <= 0 or cpid == os.getpid():
                continue
            h = _win32_open_process_handle(cpid)
            ctime_ft, exe_path, _ = _win32_get_process_identity(cpid, handle=h)
            if root_ctime_ft > 0 and ctime_ft > 0 and ctime_ft + 20_000_000 < root_ctime_ft:
                # Defensive: never adopt an older unrelated process on weird PPID collisions
                _win32_close_handle(h)
                continue
            snaps.append(_DescendantSnapshot(pid=cpid, ctime_ft=ctime_ft, exe_path=exe_path, handle=h))
    except Exception:
        pass
    return snaps


def _close_descendant_handles(snaps: list[_DescendantSnapshot]) -> None:
    for snap in snaps:
        if snap.handle is not None:
            _win32_close_handle(snap.handle)
            snap.handle = None


def _terminate_pid_best_effort(
    pid: int,
    *,
    wait_s: float = 1.0,
    expected_ctime_ft: int = 0,
    expected_exe: str = "",
    handle: int | None = None,
    force: bool = True,
) -> bool:
    """Terminate verified PID + child tree cleanly without affecting unrelated/reused PIDs."""
    if pid <= 0 or pid == os.getpid():
        return True
    if not _verify_pid_identity(
        pid,
        expected_ctime_ft=expected_ctime_ft,
        expected_exe=expected_exe,
        handle=handle,
    ):
        return True

    if os.name == "nt":
        # Phase 1: Graceful tree close (without /F) when enough wait budget remains
        if wait_s >= 0.45:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T"],
                    capture_output=True,
                    text=True,
                    timeout=min(1.0, max(0.35, wait_s * 0.45)),
                    creationflags=CREATE_NO_WINDOW,
                    shell=False,
                )
            except Exception:
                pass
            if not _verify_pid_identity(
                pid,
                expected_ctime_ft=expected_ctime_ft,
                expected_exe=expected_exe,
                handle=handle,
            ):
                return True

        if not force:
            return not _verify_pid_identity(
                pid,
                expected_ctime_ft=expected_ctime_ft,
                expected_exe=expected_exe,
                handle=handle,
            )

        # Phase 2/3: Force tree kill via taskkill /T /F, re-verifying identity first
        if _verify_pid_identity(
            pid,
            expected_ctime_ft=expected_ctime_ft,
            expected_exe=expected_exe,
            handle=handle,
        ):
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    timeout=max(1.2, wait_s),
                    creationflags=CREATE_NO_WINDOW,
                    shell=False,
                )
            except Exception:
                pass

        if not _verify_pid_identity(
            pid,
            expected_ctime_ft=expected_ctime_ft,
            expected_exe=expected_exe,
            handle=handle,
        ):
            return True

        # Last-resort kernel TerminateProcess on verified target
        try:
            k32 = _win32_kernel32()
            h_term = k32.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
            if h_term:
                try:
                    if _verify_pid_identity(
                        pid,
                        expected_ctime_ft=expected_ctime_ft,
                        expected_exe=expected_exe,
                        handle=handle,
                    ):
                        k32.TerminateProcess(h_term, 1)
                finally:
                    k32.CloseHandle(h_term)
        except Exception:
            pass

        deadline = time.monotonic() + min(1.0, max(0.3, wait_s))
        while time.monotonic() < deadline:
            if not _verify_pid_identity(
                pid,
                expected_ctime_ft=expected_ctime_ft,
                expected_exe=expected_exe,
                handle=handle,
            ):
                return True
            time.sleep(0.05)
        return not _verify_pid_identity(
            pid,
            expected_ctime_ft=expected_ctime_ft,
            expected_exe=expected_exe,
            handle=handle,
        )

    try:
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + min(0.8, max(0.2, wait_s * 0.5))
        while time.monotonic() < deadline:
            if not _win32_is_pid_alive(pid):
                return True
            time.sleep(0.05)
        if force and hasattr(signal, "SIGKILL"):
            os.kill(pid, signal.SIGKILL)
            time.sleep(0.05)
        return not _win32_is_pid_alive(pid)
    except OSError:
        return True


def _stop_process_tree_escalated(
    pid: int,
    *,
    proc_obj: Any = None,
    stop_fn: Optional[Callable[[], Any]] = None,
    handle: int | None = None,
    expected_ctime_ft: int = 0,
    expected_exe: str = "",
    graceful_wait_s: float = 0.8,
    terminate_wait_s: float = 0.8,
    force: bool = True,
) -> dict[str, Any]:
    """
    Coordinated 3-stage process-tree cleanup: graceful -> terminate -> force kill.
    Verifies process identity before every destructive step and snapshots children
    before parent exits so orphan descendants cannot escape.
    """
    if pid <= 0 or pid == os.getpid():
        return {"status": "invalid_or_self", "cleanup_succeeded": True, "remaining_pids": []}

    # Snapshot children up front while parent PID is still guaranteed valid
    descendants = _snapshot_descendants(pid, root_ctime_ft=expected_ctime_ft)

    def _root_alive() -> bool:
        if handle is not None or expected_ctime_ft > 0:
            return _verify_pid_identity(
                pid,
                expected_ctime_ft=expected_ctime_ft,
                expected_exe=expected_exe,
                handle=handle,
            )
        if proc_obj is not None:
            try:
                return proc_obj.poll() is None
            except Exception:
                pass
        return _verify_pid_identity(pid, expected_ctime_ft=expected_ctime_ft, expected_exe=expected_exe)

    def _surviving_descendants() -> list[_DescendantSnapshot]:
        return [
            d for d in descendants
            if _verify_pid_identity(
                d.pid,
                expected_ctime_ft=d.ctime_ft,
                expected_exe=d.exe_path,
                handle=d.handle,
            )
        ]

    try:
        if not _root_alive() and not _surviving_descendants():
            return {"status": "already_exited", "cleanup_succeeded": True, "remaining_pids": []}

        # Stage 1: Graceful callback + OS graceful close signal (without /F)
        if stop_fn is not None:
            try:
                stop_fn()
            except Exception:
                pass
            wait_end = time.monotonic() + min(0.45, max(0.1, graceful_wait_s * 0.5))
            while time.monotonic() < wait_end and _root_alive():
                time.sleep(0.05)

        if _root_alive() and os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T"],
                    capture_output=True,
                    text=True,
                    timeout=min(1.0, max(0.35, graceful_wait_s)),
                    creationflags=CREATE_NO_WINDOW,
                    shell=False,
                )
            except Exception:
                pass
            wait_end = time.monotonic() + min(0.5, max(0.1, graceful_wait_s * 0.5))
            while time.monotonic() < wait_end and _root_alive():
                time.sleep(0.05)

        if not _root_alive() and not _surviving_descendants():
            return {"status": "graceful", "cleanup_succeeded": True, "remaining_pids": []}

        # Stage 2: Terminate root (`proc_obj.terminate()`) + wait
        used_terminate = False
        if _root_alive():
            if proc_obj is not None:
                try:
                    if proc_obj.poll() is None:
                        proc_obj.terminate()
                        used_terminate = True
                        proc_obj.wait(timeout=min(0.8, max(0.2, terminate_wait_s)))
                except Exception:
                    pass
            elif os.name != "nt":
                try:
                    os.kill(pid, signal.SIGTERM)
                    used_terminate = True
                    wait_end = time.monotonic() + min(0.8, terminate_wait_s)
                    while time.monotonic() < wait_end and _root_alive():
                        time.sleep(0.05)
                except OSError:
                    pass

        if not _root_alive() and not _surviving_descendants():
            return {
                "status": "terminated" if used_terminate else "graceful",
                "cleanup_succeeded": True,
                "remaining_pids": [],
            }

        if not force:
            rem = ([pid] if _root_alive() else []) + [d.pid for d in _surviving_descendants()]
            return {
                "status": "still_running",
                "cleanup_succeeded": len(rem) == 0,
                "remaining_pids": rem,
            }

        # Stage 3: Force termination (last resort) for root and any lingering descendants
        if _root_alive():
            if proc_obj is not None:
                try:
                    if proc_obj.poll() is None:
                        proc_obj.kill()
                        proc_obj.wait(timeout=0.35)
                except Exception:
                    pass
            if _root_alive():
                _terminate_pid_best_effort(
                    pid,
                    wait_s=min(1.0, max(0.4, terminate_wait_s)),
                    expected_ctime_ft=expected_ctime_ft,
                    expected_exe=expected_exe,
                    handle=handle,
                    force=True,
                )

        for d in _surviving_descendants():
            _terminate_pid_best_effort(
                d.pid,
                wait_s=0.6,
                expected_ctime_ft=d.ctime_ft,
                expected_exe=d.exe_path,
                handle=d.handle,
                force=True,
            )

        remaining = ([pid] if _root_alive() else []) + [d.pid for d in _surviving_descendants()]
        ok = len(remaining) == 0
        return {
            "status": "force_killed" if ok else "failed_still_running",
            "cleanup_succeeded": ok,
            "remaining_pids": remaining,
        }
    finally:
        _close_descendant_handles(descendants)


class _WindowsJobSupervisor:
    """Kernel-enforced JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE handle for ARIA child processes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handle: int | None = None
        self._self_assigned = False
        self._breakaway_ok = False
        self._init_error = ""
        # Secondary optional Job Object for detached/keep-running daemons (e.g. Ollama)
        self._ollama_handle: int | None = None
        if os.name == "nt":
            self._init_job()

    def _create_job(self, *, limit_flags: int) -> tuple[int | None, str]:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None, f"CreateJobObjectW failed (winerr={ctypes.get_last_error()})"
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = int(limit_flags)
        ok_set = kernel32.SetInformationJobObject(
            job,
            _JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok_set:
            err = f"SetInformationJobObject failed (winerr={ctypes.get_last_error()})"
            _win32_close_handle(job)
            return None, err
        return int(job), ""

    def _init_job(self) -> None:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.argtypes = []
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

            # Enable KILL_ON_JOB_CLOSE + BREAKAWAY_OK so intentional detached apps can break away
            job, err = self._create_job(
                limit_flags=_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_OBJECT_LIMIT_BREAKAWAY_OK
            )
            breakaway_ok = True
            if not job:
                job, err = self._create_job(limit_flags=_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
                breakaway_ok = False
            if not job:
                self._init_error = err
                return

            self._handle = int(job)
            self._breakaway_ok = breakaway_ok
            ok_self = bool(
                kernel32.AssignProcessToJobObject(wintypes.HANDLE(self._handle), kernel32.GetCurrentProcess())
            )
            self._self_assigned = ok_self
        except Exception as exc:
            self._init_error = str(exc)

    def ensure_initialized(self) -> None:
        if os.name == "nt" and not self._handle:
            self._init_job()

    @property
    def active(self) -> bool:
        return bool(self._handle)

    @property
    def self_assigned(self) -> bool:
        return bool(self._self_assigned)

    @property
    def breakaway_allowed(self) -> bool:
        return bool(self._handle and self._breakaway_ok)

    def _assign_pid_to_handle(self, job_h: int | None, pid: int) -> bool:
        if os.name != "nt" or not job_h or pid <= 0:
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
                return bool(kernel32.AssignProcessToJobObject(wintypes.HANDLE(job_h), proc_h))
            finally:
                kernel32.CloseHandle(proc_h)
        except Exception:
            return False

    def assign_pid(self, pid: int) -> bool:
        return self._assign_pid_to_handle(self._handle, pid)

    def assign_ollama_pid(self, pid: int, *, kill_on_close: bool = True) -> bool:
        """Track ARIA-owned Ollama in a dedicated Job Object whose kill flag can be toggled."""
        if os.name != "nt" or pid <= 0:
            return False
        with self._lock:
            if not self._ollama_handle:
                flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if kill_on_close else 0
                h, _ = self._create_job(limit_flags=flags)
                self._ollama_handle = h
            target_h = self._ollama_handle
        if target_h and self._assign_pid_to_handle(target_h, pid):
            return True
        return False

    def set_ollama_kill_on_close(self, enabled: bool) -> None:
        if os.name != "nt":
            return
        with self._lock:
            h = self._ollama_handle
        if not h:
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if enabled else 0
            kernel32.SetInformationJobObject(
                wintypes.HANDLE(h),
                _JobObjectExtendedLimitInformation,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
        except Exception:
            pass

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

    def set_main_kill_on_close(self, enabled: bool) -> None:
        if os.name != "nt":
            return
        with self._lock:
            h = self._handle
            breakaway_ok = self._breakaway_ok
        if not h:
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = _JOB_OBJECT_LIMIT_BREAKAWAY_OK if breakaway_ok else 0
            if enabled:
                flags |= _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            info.BasicLimitInformation.LimitFlags = flags
            kernel32.SetInformationJobObject(
                wintypes.HANDLE(h),
                _JobObjectExtendedLimitInformation,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            h = self._handle
            oh = self._ollama_handle
            self._handle = None
            self._ollama_handle = None
            self._self_assigned = False
            self._breakaway_ok = False
        _win32_close_handle(oh)
        _win32_close_handle(h)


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
    dependency_key: str = ""
    exe_path: str = ""
    cmdline: str = ""
    create_time_win32: int = 0
    create_time_epoch: float = 0.0
    parent_pid: int = 0
    handle: int | None = None
    status: str = "running"
    shutdown_status: str = ""
    cleanup_succeeded: Optional[bool] = None
    stopped_at: float = 0.0
    last_error: str = ""
    last_used_at: float = field(default_factory=time.time)
    detach_on_exit: bool = False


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
    lease_key: str = ""


_CATEGORY_LEASE_MAP = {
    "browser": "browser",
    "agent_browser": "browser",
    "desktop": "desktop",
    "agent_desktop": "desktop",
    "everything": "everything",
    "ollama": "ollama",
    "voice": "voice",
    "mcp": "mcp",
    "code_runner": "code_runner",
    "sandbox": "code_runner",
}


class LifecycleManager:
    """Central zero-leftover supervisor across ARIA processes, daemons, GPUs, threads, and WAL DB."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._job = _WindowsJobSupervisor()
        self._processes: dict[int, ManagedProcessRecord] = {}
        self._process_history: list[dict[str, Any]] = []
        self._external_services: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, _ManagedThreadRecord] = {}
        self._hooks: dict[str, _ShutdownHookRecord] = {}
        self._dep_locks: dict[str, threading.RLock] = {}
        self._active_leases: dict[str, dict[str, str]] = {}
        self._dependency_last_used: dict[str, float] = {}
        self._psutil_proc_cache: dict[int, Any] = {}
        self._gpu_pid_cache_ts: float = -999.0
        self._gpu_pid_cache: dict[int, int] = {}

        self._shutdown_requested: bool = False
        self._shutting_down: bool = False
        self._shutdown_owner_tid: int = 0
        self._shutdown_done_event = threading.Event()
        self._shutdown_done_event.set()
        self._shutdown_count: int = 0
        self._last_shutdown_reason: str = ""
        self._last_shutdown_report: dict[str, Any] = {}
        self._exit_handlers_installed: bool = False
        self._win_ctrl_handler_ref: Any = None
        self._prev_excepthook: Any = None

        # Lifecycle preferences (synced cleanly with defaults in memory/database.py)
        self.auto_start_dependencies: bool = True
        self.stop_owned_dependencies_on_exit: bool = True
        self.keep_ollama_running: bool = False
        self.stop_ollama_on_exit: bool = True  # Applies ONLY to ARIA-owned Ollama
        self.everything_enabled: bool = True
        self.manage_everything_lifecycle: bool = True
        self.start_everything_with_aria: bool = False
        self.manage_optional_services: bool = True
        self.auto_reclaim_idle_resources: bool = True

        # Owned daemon identity records
        self.everything_started_by_aria: bool = False
        self.everything_pid: int = 0
        self.everything_exe: str = ""
        self.everything_ctime_win32: int = 0

        self.ollama_started_by_aria: bool = False
        self.ollama_pid: int = 0
        self.ollama_exe: str = ""
        self.ollama_ctime_win32: int = 0

    def configure_from_prefs(self, prefs: dict[str, Any] | None) -> None:
        """Apply persisted user lifecycle preferences safely."""
        if not isinstance(prefs, dict):
            return
        with self._lock:
            if "auto_start_dependencies" in prefs:
                self.auto_start_dependencies = bool(prefs["auto_start_dependencies"])
            if "stop_owned_dependencies_on_exit" in prefs:
                self.stop_owned_dependencies_on_exit = bool(prefs["stop_owned_dependencies_on_exit"])
            if "manage_optional_services" in prefs:
                self.manage_optional_services = bool(prefs["manage_optional_services"])
            if "auto_reclaim_idle_resources" in prefs:
                self.auto_reclaim_idle_resources = bool(prefs["auto_reclaim_idle_resources"])
            if "everything_enabled" in prefs:
                self.everything_enabled = bool(prefs["everything_enabled"])
            if "manage_everything_lifecycle" in prefs:
                self.manage_everything_lifecycle = bool(prefs["manage_everything_lifecycle"])
            if "start_everything_with_aria" in prefs:
                self.start_everything_with_aria = bool(prefs["start_everything_with_aria"])

            # Sync keep_ollama_running and stop_ollama_on_exit without contradiction
            has_keep = "keep_ollama_running" in prefs
            has_stop = "stop_ollama_on_exit" in prefs
            if has_keep and not has_stop:
                self.keep_ollama_running = bool(prefs["keep_ollama_running"])
                self.stop_ollama_on_exit = not self.keep_ollama_running
            elif has_stop and not has_keep:
                self.stop_ollama_on_exit = bool(prefs["stop_ollama_on_exit"])
                self.keep_ollama_running = not self.stop_ollama_on_exit
            elif has_keep and has_stop:
                # If both provided, keep_ollama_running wins if explicitly False/True mismatch only when synced
                keep_val = bool(prefs["keep_ollama_running"])
                stop_val = bool(prefs["stop_ollama_on_exit"])
                self.keep_ollama_running = keep_val
                self.stop_ollama_on_exit = stop_val if keep_val == (not stop_val) else (not keep_val)

            self._job.set_ollama_kill_on_close(
                bool(self.stop_owned_dependencies_on_exit and self.stop_ollama_on_exit and not self.keep_ollama_running)
            )

    # ── Job Object & Spawn Helpers ───────────────────────────────────────────

    @property
    def job_active(self) -> bool:
        return self._job.active

    @property
    def job_self_assigned(self) -> bool:
        return self._job.self_assigned

    @property
    def is_shutting_down(self) -> bool:
        with self._lock:
            return bool(self._shutting_down or self._shutdown_requested)

    @property
    def is_accepting_tasks(self) -> bool:
        with self._lock:
            return bool((not self._shutting_down) and (not self._shutdown_requested) and self._shutdown_count == 0)

    def begin_shutdown(self, reason: str = "requested") -> None:
        """Stop accepting new tasks or lazy dependency launches immediately."""
        with self._lock:
            self._shutdown_requested = True
            if reason and not self._last_shutdown_reason:
                self._last_shutdown_reason = reason

    def reset_for_restart(self) -> None:
        """Reset lifecycle state cleanly before a fresh ARIA start after shutdown."""
        with self._lock:
            self._shutdown_requested = False
            self._shutting_down = False
            self._shutdown_owner_tid = 0
            self._shutdown_done_event.set()
            self._shutdown_count = 0
            self._last_shutdown_reason = ""
            self._active_leases.clear()
            self._job.ensure_initialized()

    def create_breakaway_flags(self, base_flags: int = 0) -> int:
        """Return creationflags with CREATE_BREAKAWAY_FROM_JOB when parent Job permits breakaway."""
        if os.name == "nt" and self._job.breakaway_allowed:
            return int(base_flags) | CREATE_BREAKAWAY_FROM_JOB
        return int(base_flags)

    def assign_pid_to_job(self, pid: int) -> bool:
        return self._job.assign_pid(pid)

    def assign_ollama_pid_to_job(self, pid: int) -> bool:
        kill_flag = bool(
            self.stop_owned_dependencies_on_exit and self.stop_ollama_on_exit and not self.keep_ollama_running
        )
        return self._job.assign_ollama_pid(pid, kill_on_close=kill_flag)

    def is_pid_in_job(self, pid: int) -> bool:
        return self._job.is_pid_in_job(pid)

    # ── Ownership, Dependency Locks & Lease Coordination ─────────────────────

    def _get_dep_lock(self, dependency_key: str) -> threading.RLock:
        key = (dependency_key or "default").strip().lower()
        with self._lock:
            lock = self._dep_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._dep_locks[key] = lock
            return lock

    def acquire_lease(self, dependency_key: str, owner: str = "") -> str:
        """Mark a dependency as actively used by a task so idle reclaim/unload cannot remove it."""
        key = (dependency_key or "").strip().lower()
        token = f"{key}:{uuid.uuid4().hex[:10]}"
        if not key:
            return token
        now = time.time()
        with self._lock:
            leases = self._active_leases.setdefault(key, {})
            leases[token] = owner or "task"
            self._dependency_last_used[key] = now
            for rec in self._processes.values():
                if rec.dependency_key == key or _CATEGORY_LEASE_MAP.get(rec.category) == key:
                    rec.last_used_at = now
        return token

    def release_lease(self, dependency_key: str, token: str = "") -> None:
        key = (dependency_key or "").strip().lower()
        if not key:
            return
        now = time.time()
        with self._lock:
            leases = self._active_leases.get(key)
            if leases is not None:
                if token:
                    leases.pop(token, None)
                else:
                    leases.clear()
                if not leases:
                    self._active_leases.pop(key, None)
            self._dependency_last_used[key] = now
            for rec in self._processes.values():
                if rec.dependency_key == key or _CATEGORY_LEASE_MAP.get(rec.category) == key:
                    rec.last_used_at = now

    @contextmanager
    def dependency_lease(self, dependency_key: str, owner: str = "") -> Iterator[str]:
        token = self.acquire_lease(dependency_key, owner=owner)
        try:
            yield token
        finally:
            self.release_lease(dependency_key, token)

    def has_active_lease(self, dependency_key: str | None = None) -> bool:
        with self._lock:
            if dependency_key is None:
                return any(bool(v) for v in self._active_leases.values())
            return bool(self._active_leases.get(dependency_key.strip().lower()))

    def get_active_leases(self) -> dict[str, int]:
        with self._lock:
            return {k: len(v) for k, v in self._active_leases.items() if v}

    def touch_dependency(self, dependency_key: str) -> None:
        key = (dependency_key or "").strip().lower()
        if not key:
            return
        now = time.time()
        with self._lock:
            self._dependency_last_used[key] = now
            for rec in self._processes.values():
                if rec.dependency_key == key or _CATEGORY_LEASE_MAP.get(rec.category) == key:
                    rec.last_used_at = now

    def register_external_service(
        self,
        dependency_key: str,
        name: str,
        *,
        pid: int = 0,
        exe_path: str = "",
        detail: str = "",
    ) -> None:
        """Record an already-running external dependency reused (never owned/terminated) by ARIA."""
        key = (dependency_key or "").strip().lower()
        if not key:
            return
        ctime_ft, detected_exe, epoch = _win32_get_process_identity(pid) if pid > 0 else (0, "", 0.0)
        with self._lock:
            self._external_services[key] = {
                "dependency_key": key,
                "name": name,
                "pid": int(pid or 0),
                "exe_path": exe_path or detected_exe,
                "create_time_win32": ctime_ft,
                "started_at": epoch,
                "ownership_status": "external_reused",
                "detail": detail,
                "detected_at": time.time(),
            }

    def unregister_external_service(self, dependency_key: str) -> None:
        key = (dependency_key or "").strip().lower()
        with self._lock:
            self._external_services.pop(key, None)

    def ensure_dependency(
        self,
        key: str,
        detector: Callable[[], Any],
        starter: Optional[Callable[[], Any]] = None,
        *,
        optional: bool = False,
        force_start: bool = False,
        retries: int = 1,
        on_abort: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        """
        Thread-safe dependency coordinator:
        1. Prevents duplicate concurrent launches via per-key lock.
        2. Reuses compatible already-running service first.
        3. Respects shutdown state and auto-start user policies.
        4. Aborts cleanly if ARIA starts shutting down mid-launch.
        """
        dep_key = (key or "").strip().lower()
        lock = self._get_dep_lock(dep_key)
        with lock:
            if self.is_shutting_down:
                return {"ready": False, "owned": False, "reused": False, "reason": "shutting_down"}

            try:
                det = detector()
            except Exception as exc:
                det = {"ready": False, "error": str(exc)}

            if det is True or (isinstance(det, dict) and det.get("ready")):
                res = dict(det) if isinstance(det, dict) else {}
                res.setdefault("ready", True)
                res.setdefault("reused", True)
                res.setdefault("owned", self.has_owned_dependency(dep_key))
                self.touch_dependency(dep_key)
                return res

            if starter is None:
                res = dict(det) if isinstance(det, dict) else {}
                res.setdefault("ready", False)
                res.setdefault("reused", False)
                res.setdefault("owned", False)
                return res

            if not force_start:
                if not self.auto_start_dependencies:
                    return {
                        "ready": False,
                        "owned": False,
                        "reused": False,
                        "reason": "auto_start_disabled",
                    }
                if optional and not self.manage_optional_services:
                    return {
                        "ready": False,
                        "owned": False,
                        "reused": False,
                        "reason": "optional_service_management_disabled",
                    }

            last_err = ""
            attempts = max(1, int(retries) + 1)
            for idx in range(attempts):
                if self.is_shutting_down:
                    return {"ready": False, "owned": False, "reused": False, "reason": "shutting_down"}
                try:
                    out = starter()
                    res = dict(out) if isinstance(out, dict) else {"ready": bool(out)}
                except Exception as exc:
                    res = {"ready": False, "error": str(exc)}
                    last_err = str(exc)

                if self.is_shutting_down:
                    if on_abort is not None:
                        try:
                            on_abort()
                        except Exception:
                            pass
                    return {
                        "ready": False,
                        "owned": False,
                        "reused": False,
                        "aborted_on_shutdown": True,
                        "reason": "aborted_during_shutdown",
                    }

                if res.get("ready"):
                    res.setdefault("reused", False)
                    res.setdefault("owned", True)
                    self.touch_dependency(dep_key)
                    return res

                last_err = str(res.get("error") or res.get("reason") or last_err)
                if idx + 1 < attempts and not self.is_shutting_down:
                    time.sleep(0.2)

            return {"ready": False, "owned": False, "reused": False, "error": last_err or "startup_failed"}

    def has_owned_dependency(self, dependency_key: str) -> bool:
        dep_key = (dependency_key or "").strip().lower()
        live = self._prune_dead_processes()
        for rec in live:
            if rec.owned and (rec.dependency_key == dep_key or _CATEGORY_LEASE_MAP.get(rec.category) == dep_key):
                return True
        if dep_key == "ollama":
            return self.is_owned_ollama_alive()
        if dep_key == "everything":
            return self.is_owned_everything_alive()
        return False

    def is_owned_pid(self, pid: int) -> bool:
        if pid <= 0:
            return False
        with self._lock:
            rec = self._processes.get(int(pid))
            if rec is not None and rec.owned:
                return _verify_pid_identity(
                    rec.pid,
                    expected_ctime_ft=rec.create_time_win32,
                    expected_exe=rec.exe_path,
                    handle=rec.handle,
                )
            if self.ollama_started_by_aria and pid == self.ollama_pid:
                return _verify_pid_identity(
                    pid,
                    expected_ctime_ft=self.ollama_ctime_win32,
                    expected_exe=self.ollama_exe,
                )
            if self.everything_started_by_aria and pid == self.everything_pid:
                return _verify_pid_identity(
                    pid,
                    expected_ctime_ft=self.everything_ctime_win32,
                    expected_exe=self.everything_exe,
                )
        return False

    @staticmethod
    def snapshot_child_pids() -> set[int]:
        """Return current recursive descendant PIDs of ARIA process (empty set if unavailable)."""
        if psutil is None:
            return set()
        try:
            return {int(c.pid) for c in psutil.Process(os.getpid()).children(recursive=True) if int(c.pid) > 0}
        except Exception:
            return set()

    def stop_process(self, pid: int, *, wait_s: float = 1.8, respect_lease: bool = False) -> dict[str, Any]:
        """Stop a single ARIA-owned registered PID with graceful -> terminate -> force escalation."""
        pid = int(pid or 0)
        if pid <= 0 or pid == os.getpid():
            return {"stopped": True, "owned": False, "reason": "invalid_pid"}
        with self._lock:
            rec = self._processes.get(pid)
        if rec is None or not rec.owned:
            return {"stopped": False, "owned": False, "pid": pid, "reason": "not_aria_owned"}
        lease_key = rec.dependency_key or _CATEGORY_LEASE_MAP.get(rec.category, "")
        if respect_lease and lease_key and self.has_active_lease(lease_key):
            return {"stopped": False, "owned": True, "pid": pid, "reason": f"active_lease:{lease_key}"}
        res = _stop_process_tree_escalated(
            rec.pid,
            proc_obj=rec.proc_obj,
            stop_fn=rec.stop_fn,
            handle=rec.handle,
            expected_ctime_ft=rec.create_time_win32,
            expected_exe=rec.exe_path,
            graceful_wait_s=min(0.8, max(0.2, wait_s * 0.45)),
            terminate_wait_s=min(0.8, max(0.2, wait_s * 0.45)),
            force=True,
        )
        rec.shutdown_status = res["status"]
        rec.cleanup_succeeded = bool(res["cleanup_succeeded"])
        rec.stopped_at = time.time()
        rec.status = "stopped" if rec.cleanup_succeeded else "failed_still_running"
        if rec.cleanup_succeeded:
            with self._lock:
                self._processes.pop(rec.pid, None)
                self._psutil_proc_cache.pop(rec.pid, None)
                self._record_history(rec)
            _win32_close_handle(rec.handle)
            rec.handle = None
        return {"stopped": rec.cleanup_succeeded, "owned": True, "pid": pid, **res}

    # ── Process, Thread & Hook Registration ──────────────────────────────────

    def register_process(
        self,
        proc_or_pid: Any,
        name: str,
        *,
        category: str = "subprocess",
        owned: bool = True,
        stop_fn: Optional[Callable[[], Any]] = None,
        dependency_key: str = "",
        exe_path: str = "",
        cmdline: str = "",
        assign_job: bool = True,
        detach_on_exit: bool = False,
    ) -> int:
        pid = int(getattr(proc_or_pid, "pid", proc_or_pid) or 0)
        if pid <= 0:
            return 0
        # Never register ARIA's own PID as an external kill target
        if pid == os.getpid():
            return 0

        if not owned:
            self.register_external_service(
                dependency_key or category,
                name,
                pid=pid,
                exe_path=exe_path,
                detail=cmdline,
            )
            return pid

        handle = _win32_open_process_handle(pid)
        ctime_ft, detected_exe, epoch = _win32_get_process_identity(pid, handle=handle)
        final_exe = os.path.normcase(os.path.normpath(exe_path)) if exe_path else detected_exe

        in_job = False
        if assign_job:
            in_job = self._job.assign_pid(pid) or self._job.is_pid_in_job(pid)
        else:
            in_job = self._job.is_pid_in_job(pid)

        with self._lock:
            prev = self._processes.get(pid)
            if prev is not None and prev.handle and prev.handle != handle:
                _win32_close_handle(prev.handle)
            self._processes[pid] = ManagedProcessRecord(
                pid=pid,
                name=str(name or f"pid-{pid}"),
                category=category,
                owned=True,
                proc_obj=proc_or_pid if hasattr(proc_or_pid, "poll") else None,
                stop_fn=stop_fn,
                in_job=in_job,
                dependency_key=(dependency_key or _CATEGORY_LEASE_MAP.get(category, "")).lower(),
                exe_path=final_exe,
                cmdline=str(cmdline or ""),
                create_time_win32=ctime_ft,
                create_time_epoch=epoch,
                parent_pid=os.getpid(),
                handle=handle,
                status="running",
                detach_on_exit=bool(detach_on_exit),
            )
        return pid

    def unregister_process(
        self,
        proc_or_pid: Any,
        *,
        shutdown_status: str = "",
        cleanup_succeeded: Optional[bool] = None,
    ) -> None:
        pid = int(getattr(proc_or_pid, "pid", proc_or_pid) or 0)
        if pid <= 0:
            return
        with self._lock:
            rec = self._processes.pop(pid, None)
            self._psutil_proc_cache.pop(pid, None)
        if rec is not None:
            if shutdown_status:
                rec.shutdown_status = shutdown_status
                rec.status = "stopped"
                rec.stopped_at = time.time()
                if cleanup_succeeded is not None:
                    rec.cleanup_succeeded = cleanup_succeeded
                self._record_history(rec)
            _win32_close_handle(rec.handle)
            rec.handle = None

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
        lease_key: str = "",
    ) -> None:
        if not name or not callable(fn):
            return
        with self._lock:
            self._hooks[name] = _ShutdownHookRecord(
                name=name,
                fn=fn,
                priority=int(priority),
                idle_reclaim=bool(idle_reclaim),
                lease_key=(lease_key or "").strip().lower(),
            )

    def unregister_shutdown_hook(self, name: str) -> None:
        if not name:
            return
        with self._lock:
            self._hooks.pop(name, None)

    # ── Ownership Helpers for Named Daemons ──────────────────────────────────

    def record_owned_ollama(self, pid: int, *, exe_path: str = "", proc_obj: Any = None) -> None:
        """Record an ARIA-launched Ollama server with PID + identity verification."""
        if pid <= 0:
            return
        ctime_ft, det_exe, _ = _win32_get_process_identity(pid)
        final_exe = os.path.normcase(os.path.normpath(exe_path)) if exe_path else det_exe
        with self._lock:
            self.ollama_started_by_aria = True
            self.ollama_pid = int(pid)
            self.ollama_exe = final_exe
            self.ollama_ctime_win32 = ctime_ft
            self._external_services.pop("ollama", None)
        self.register_process(
            proc_obj if proc_obj is not None else pid,
            "ollama-serve",
            category="ollama",
            owned=True,
            dependency_key="ollama",
            exe_path=final_exe,
            assign_job=False,
            detach_on_exit=bool(self.keep_ollama_running or not self.stop_ollama_on_exit),
        )
        self.assign_ollama_pid_to_job(pid)

    def is_owned_ollama_alive(self) -> bool:
        with self._lock:
            started = self.ollama_started_by_aria
            pid = self.ollama_pid
            ctime = self.ollama_ctime_win32
            exe = self.ollama_exe
            rec = self._processes.get(pid) if pid else None
        if not started or pid <= 0:
            return False
        if rec is not None:
            return self._is_record_alive(rec)
        return _verify_pid_identity(pid, expected_ctime_ft=ctime, expected_exe=exe)

    def record_owned_everything(self, pid: int, *, exe_path: str = "", proc_obj: Any = None) -> None:
        if pid <= 0:
            return
        ctime_ft, det_exe, _ = _win32_get_process_identity(pid)
        final_exe = str(exe_path) if exe_path else det_exe
        with self._lock:
            self.everything_started_by_aria = True
            self.everything_pid = int(pid)
            self.everything_exe = final_exe
            self.everything_ctime_win32 = ctime_ft
            self._external_services.pop("everything", None)
        self.register_process(
            proc_obj if proc_obj is not None else pid,
            "Everything.exe",
            category="everything",
            owned=True,
            dependency_key="everything",
            exe_path=final_exe,
            assign_job=True,
        )

    def is_owned_everything_alive(self) -> bool:
        with self._lock:
            started = self.everything_started_by_aria
            pid = self.everything_pid
            ctime = self.everything_ctime_win32
            exe = self.everything_exe
            rec = self._processes.get(pid) if pid else None
        if not started or pid <= 0:
            return False
        if rec is not None:
            return self._is_record_alive(rec)
        return _verify_pid_identity(pid, expected_ctime_ft=ctime, expected_exe=exe)

    # ── Status, Telemetry & Process History ──────────────────────────────────

    def _is_record_alive(self, rec: ManagedProcessRecord) -> bool:
        if rec.handle is not None:
            return _verify_pid_identity(
                rec.pid,
                expected_ctime_ft=rec.create_time_win32,
                expected_exe=rec.exe_path,
                handle=rec.handle,
            )
        if rec.proc_obj is not None:
            try:
                return rec.proc_obj.poll() is None
            except Exception:
                pass
        return _verify_pid_identity(
            rec.pid,
            expected_ctime_ft=rec.create_time_win32,
            expected_exe=rec.exe_path,
        )

    def _record_history(self, rec: ManagedProcessRecord) -> None:
        entry = {
            "pid": rec.pid,
            "name": rec.name,
            "category": rec.category,
            "dependency_key": rec.dependency_key,
            "ownership_status": "aria_owned" if rec.owned else "external_reused",
            "started_at": rec.started_at,
            "stopped_at": rec.stopped_at or time.time(),
            "shutdown_status": rec.shutdown_status or rec.status,
            "cleanup_succeeded": rec.cleanup_succeeded,
            "last_error": rec.last_error,
        }
        self._process_history.append(entry)
        if len(self._process_history) > 50:
            del self._process_history[:-50]

    def _prune_dead_processes(self) -> list[ManagedProcessRecord]:
        with self._lock:
            dead_recs: list[ManagedProcessRecord] = []
            live: list[ManagedProcessRecord] = []
            for pid, rec in self._processes.items():
                if self._is_record_alive(rec):
                    live.append(rec)
                else:
                    dead_recs.append(rec)
            for rec in dead_recs:
                self._processes.pop(rec.pid, None)
                self._psutil_proc_cache.pop(rec.pid, None)
                rec.status = "stopped"
                rec.stopped_at = time.time()
                if not rec.shutdown_status:
                    rec.shutdown_status = "exited_naturally"
                    rec.cleanup_succeeded = True
                self._record_history(rec)
                _win32_close_handle(rec.handle)
                rec.handle = None
            return live

    def _query_gpu_vram_by_pid(self) -> dict[int, int]:
        """On-demand lightweight GPU VRAM per-PID lookup (cached 2s, never continuous)."""
        now = time.monotonic()
        with self._lock:
            if (now - self._gpu_pid_cache_ts) < 2.0:
                return dict(self._gpu_pid_cache)
        mapping: dict[int, int] = {}
        try:
            res = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-compute-apps=pid,used_gpu_memory",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=1.5,
                creationflags=CREATE_NO_WINDOW,
                shell=False,
            )
            if res.returncode == 0 and res.stdout:
                for line in res.stdout.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 2 and parts[0].isdigit():
                        vram = int(float(parts[1])) if parts[1].replace(".", "", 1).isdigit() else 0
                        mapping[int(parts[0])] = vram
        except Exception:
            pass
        with self._lock:
            self._gpu_pid_cache = mapping
            self._gpu_pid_cache_ts = now
        return dict(mapping)

    def _sample_pid_metrics(self, pid: int, gpu_map: dict[int, int]) -> dict[str, Any]:
        cpu_pct: Optional[float] = None
        ram_mb: Optional[float] = None
        vram_mb = gpu_map.get(pid)
        if psutil is not None and pid > 0:
            try:
                with self._lock:
                    p = self._psutil_proc_cache.get(pid)
                    if p is None or p.pid != pid:
                        p = psutil.Process(pid)
                        p.cpu_percent(interval=None)
                        self._psutil_proc_cache[pid] = p
                cpu_pct = round(float(p.cpu_percent(interval=None)), 1)
                ram_mb = round(float(p.memory_info().rss) / (1024 * 1024), 1)
                # Aggregate subtree RSS + VRAM for process trees (Chrome/Ollama runner children)
                for child in p.children(recursive=True):
                    try:
                        ram_mb = round((ram_mb or 0.0) + float(child.memory_info().rss) / (1024 * 1024), 1)
                        if child.pid in gpu_map:
                            vram_mb = (vram_mb or 0) + gpu_map[child.pid]
                    except Exception:
                        pass
            except Exception:
                with self._lock:
                    self._psutil_proc_cache.pop(pid, None)
        return {
            "cpu_percent": cpu_pct,
            "ram_mb": ram_mb,
            "gpu_vram_mb": vram_mb,
        }

    def get_managed_status(self, *, include_metrics: bool = True) -> dict[str, Any]:
        live_procs = self._prune_dead_processes()
        gpu_map = self._query_gpu_vram_by_pid() if include_metrics else {}
        now = time.time()

        managed_items: list[dict[str, Any]] = []
        for p in live_procs:
            metrics = self._sample_pid_metrics(p.pid, gpu_map) if include_metrics else {}
            lease_key = p.dependency_key or _CATEGORY_LEASE_MAP.get(p.category, "")
            managed_items.append(
                {
                    "pid": p.pid,
                    "name": p.name,
                    "category": p.category,
                    "dependency_key": p.dependency_key,
                    "owned": p.owned,
                    "ownership_status": "aria_owned" if p.owned else "external_reused",
                    "state": p.status,
                    "in_job": p.in_job,
                    "started_at": p.started_at,
                    "uptime_s": round(max(0.0, now - p.started_at), 1),
                    "active_lease": self.has_active_lease(lease_key) if lease_key else False,
                    "shutdown_status": p.shutdown_status or "active",
                    "cleanup_succeeded": p.cleanup_succeeded,
                    "exe_path": p.exe_path,
                    "cpu_percent": metrics.get("cpu_percent"),
                    "ram_mb": metrics.get("ram_mb"),
                    "gpu_vram_mb": metrics.get("gpu_vram_mb"),
                }
            )

        with self._lock:
            active_threads = [
                {"name": t.name, "alive": bool(t.thread.is_alive())}
                for t in self._threads.values()
                if t.thread is not None
            ]
            ev_owned = self.is_owned_everything_alive()
            ol_owned = self.is_owned_ollama_alive()
            externals = []
            for key, info in self._external_services.items():
                ep = int(info.get("pid") or 0)
                if ep > 0 and not _verify_pid_identity(
                    ep,
                    expected_ctime_ft=int(info.get("create_time_win32") or 0),
                    expected_exe=str(info.get("exe_path") or ""),
                ):
                    continue
                em = self._sample_pid_metrics(ep, gpu_map) if (include_metrics and ep > 0) else {}
                item = dict(info)
                item["state"] = "running"
                item["cpu_percent"] = em.get("cpu_percent")
                item["ram_mb"] = em.get("ram_mb")
                item["gpu_vram_mb"] = em.get("gpu_vram_mb")
                externals.append(item)

            return {
                "job_object_active": self._job.active,
                "job_self_assigned": self._job.self_assigned,
                "job_breakaway_allowed": self._job.breakaway_allowed,
                "accepting_tasks": self.is_accepting_tasks,
                "shutting_down": self.is_shutting_down,
                "auto_start_dependencies": self.auto_start_dependencies,
                "stop_owned_dependencies_on_exit": self.stop_owned_dependencies_on_exit,
                "keep_ollama_running": self.keep_ollama_running,
                "stop_ollama_on_exit": self.stop_ollama_on_exit,
                "everything_enabled": self.everything_enabled,
                "manage_everything_lifecycle": self.manage_everything_lifecycle,
                "start_everything_with_aria": self.start_everything_with_aria,
                "manage_optional_services": self.manage_optional_services,
                "auto_reclaim_idle_resources": self.auto_reclaim_idle_resources,
                "everything_started_by_aria": ev_owned,
                "everything_pid": self.everything_pid if ev_owned else 0,
                "ollama_started_by_aria": ol_owned,
                "ollama_pid": self.ollama_pid if ol_owned else 0,
                "active_leases": self.get_active_leases(),
                "managed_processes": managed_items,
                "external_services": externals,
                "recent_shutdown_history": list(self._process_history[-15:]),
                "managed_threads": active_threads,
                "registered_hooks": sorted(self._hooks.keys()),
                "shutdown_count": self._shutdown_count,
                "last_shutdown_report": dict(self._last_shutdown_report),
            }

    # ── Coordinated Termination & Named Daemon Stops ─────────────────────────

    def _terminate_managed_processes(
        self,
        *,
        categories: set[str] | None = None,
        deadline_ts: float,
        respect_leases: bool = False,
        respect_detach: bool = False,
        min_idle_s: float = 0.0,
    ) -> tuple[int, list[dict[str, Any]]]:
        killed = 0
        outcomes: list[dict[str, Any]] = []
        now_wall = time.time()
        with self._lock:
            targets = [
                rec for rec in self._processes.values()
                if rec.owned and (categories is None or rec.category in categories)
            ]

        for rec in targets:
            lease_key = rec.dependency_key or _CATEGORY_LEASE_MAP.get(rec.category, "")
            if respect_leases and lease_key and self.has_active_lease(lease_key):
                outcomes.append(
                    {"pid": rec.pid, "name": rec.name, "status": "skipped_active_lease", "cleanup_succeeded": True}
                )
                continue
            if min_idle_s > 0.0 and (now_wall - float(rec.last_used_at or 0.0)) < min_idle_s:
                outcomes.append(
                    {"pid": rec.pid, "name": rec.name, "status": "skipped_recently_used", "cleanup_succeeded": True}
                )
                continue
            if respect_detach and rec.detach_on_exit:
                rec.shutdown_status = "kept_running_by_policy"
                rec.cleanup_succeeded = True
                outcomes.append(
                    {"pid": rec.pid, "name": rec.name, "status": rec.shutdown_status, "cleanup_succeeded": True}
                )
                continue

            rem = max(0.4, deadline_ts - time.monotonic())
            res = _stop_process_tree_escalated(
                rec.pid,
                proc_obj=rec.proc_obj,
                stop_fn=rec.stop_fn,
                handle=rec.handle,
                expected_ctime_ft=rec.create_time_win32,
                expected_exe=rec.exe_path,
                graceful_wait_s=min(0.8, rem * 0.4),
                terminate_wait_s=min(0.8, rem * 0.4),
                force=True,
            )
            rec.shutdown_status = res["status"]
            rec.cleanup_succeeded = bool(res["cleanup_succeeded"])
            rec.stopped_at = time.time()
            rec.status = "stopped" if rec.cleanup_succeeded else "failed_still_running"
            if rec.cleanup_succeeded:
                killed += 1
            else:
                rec.last_error = f"Remaining PIDs: {res['remaining_pids']}"
            outcomes.append(
                {
                    "pid": rec.pid,
                    "name": rec.name,
                    "status": rec.shutdown_status,
                    "cleanup_succeeded": rec.cleanup_succeeded,
                    "remaining_pids": res["remaining_pids"],
                }
            )
            if rec.cleanup_succeeded:
                with self._lock:
                    self._processes.pop(rec.pid, None)
                    self._psutil_proc_cache.pop(rec.pid, None)
                    self._record_history(rec)
                _win32_close_handle(rec.handle)
                rec.handle = None

        return killed, outcomes

    def stop_owned_everything(self, *, timeout_s: float = 2.0) -> dict[str, Any]:
        """Gracefully exit Everything ONLY when ARIA started/owns that exact PID."""
        with self._lock:
            started = self.everything_started_by_aria
            pid = self.everything_pid
            exe = self.everything_exe
            ctime = self.everything_ctime_win32
            rec = self._processes.get(pid) if pid else None

        if not started:
            return {"stopped": False, "owned": False, "reason": "Everything was not started by ARIA."}

        if pid <= 0:
            with self._lock:
                self.everything_started_by_aria = False
            return {"stopped": False, "owned": False, "reason": "No owned Everything PID recorded."}

        if self.has_active_lease("everything") and not self._shutting_down:
            return {"stopped": False, "owned": True, "pid": pid, "reason": "Active task lease held."}

        is_mock_proc = bool(rec is not None and rec.proc_obj is not None and rec.handle is None and ctime == 0)
        if is_mock_proc:
            alive_now = False
            try:
                alive_now = rec.proc_obj.poll() is None
            except Exception:
                alive_now = False
        else:
            alive_now = _verify_pid_identity(
                pid,
                expected_ctime_ft=ctime,
                expected_exe=exe,
                handle=rec.handle if rec else None,
            )

        if not alive_now:
            with self._lock:
                self._processes.pop(pid, None)
                self.everything_started_by_aria = False
                self.everything_pid = 0
                self.everything_ctime_win32 = 0
            if rec:
                _win32_close_handle(rec.handle)
            return {
                "stopped": True,
                "owned": True,
                "pid": pid,
                "already_exited": True,
                "cleanup_succeeded": True,
            }

        def _graceful_everything_exit() -> None:
            if exe:
                subprocess.run(
                    [exe, "-exit"],
                    capture_output=True,
                    text=True,
                    timeout=min(1.8, max(0.5, timeout_s)),
                    creationflags=CREATE_NO_WINDOW,
                    shell=False,
                )

        res = _stop_process_tree_escalated(
            pid,
            proc_obj=rec.proc_obj if rec else None,
            stop_fn=_graceful_everything_exit if exe else None,
            handle=rec.handle if rec else None,
            expected_ctime_ft=ctime,
            expected_exe=exe,
            graceful_wait_s=min(1.5, max(0.4, timeout_s)),
            terminate_wait_s=0.6,
            force=True,
        )

        with self._lock:
            if res["cleanup_succeeded"]:
                self._processes.pop(pid, None)
                self.everything_started_by_aria = False
                self.everything_pid = 0
                self.everything_ctime_win32 = 0
            if rec:
                rec.shutdown_status = res["status"]
                rec.cleanup_succeeded = bool(res["cleanup_succeeded"])
                rec.stopped_at = time.time()
                self._record_history(rec)
                if res["cleanup_succeeded"]:
                    _win32_close_handle(rec.handle)
                    rec.handle = None

        if res["cleanup_succeeded"]:
            logger.info("Stopped ARIA-managed Everything.exe cleanly.", "LIFECYCLE")
        else:
            logger.warning(f"Failed stopping Everything PID {pid}: {res['remaining_pids']}", "LIFECYCLE")
        return {
            "stopped": bool(res["cleanup_succeeded"]),
            "owned": True,
            "pid": pid,
            "status": res["status"],
            "cleanup_succeeded": bool(res["cleanup_succeeded"]),
            "remaining_pids": res["remaining_pids"],
        }

    def stop_owned_ollama(self, *, timeout_s: float = 3.0) -> dict[str, Any]:
        """Stop Ollama ONLY when started/owned by ARIA and policy permits stopping it."""
        with self._lock:
            started = self.ollama_started_by_aria
            pid = self.ollama_pid
            exe = self.ollama_exe
            ctime = self.ollama_ctime_win32
            rec = self._processes.get(pid) if pid else None
            keep = self.keep_ollama_running or (not self.stop_ollama_on_exit) or (not self.stop_owned_dependencies_on_exit)

        if not started or pid <= 0:
            return {"stopped": False, "owned": False, "reason": "kept_external_ollama_running"}

        if keep:
            self._job.set_ollama_kill_on_close(False)
            if rec is not None:
                rec.detach_on_exit = True
                rec.shutdown_status = "kept_running_by_preference"
                rec.cleanup_succeeded = True
            return {
                "stopped": False,
                "owned": True,
                "pid": pid,
                "kept_running": True,
                "reason": "keep_ollama_running_preference",
            }

        alive_or_mock = False
        if rec is not None and rec.proc_obj is not None:
            alive_or_mock = self._is_record_alive(rec)
        else:
            alive_or_mock = _verify_pid_identity(pid, expected_ctime_ft=ctime, expected_exe=exe)

        if not alive_or_mock:
            with self._lock:
                self._processes.pop(pid, None)
                self.ollama_started_by_aria = False
                self.ollama_pid = 0
                self.ollama_ctime_win32 = 0
            if rec:
                _win32_close_handle(rec.handle)
            return {
                "stopped": True,
                "owned": True,
                "pid": pid,
                "already_exited": True,
                "cleanup_succeeded": True,
            }

        res = _stop_process_tree_escalated(
            pid,
            proc_obj=rec.proc_obj if rec else None,
            stop_fn=rec.stop_fn if rec else None,
            handle=rec.handle if rec else None,
            expected_ctime_ft=ctime,
            expected_exe=exe,
            graceful_wait_s=min(1.2, max(0.3, timeout_s * 0.4)),
            terminate_wait_s=min(1.2, max(0.3, timeout_s * 0.4)),
            force=True,
        )

        with self._lock:
            if res["cleanup_succeeded"]:
                self._processes.pop(pid, None)
                self.ollama_started_by_aria = False
                self.ollama_pid = 0
                self.ollama_ctime_win32 = 0
            if rec:
                rec.shutdown_status = res["status"]
                rec.cleanup_succeeded = bool(res["cleanup_succeeded"])
                rec.stopped_at = time.time()
                self._record_history(rec)
                if res["cleanup_succeeded"]:
                    _win32_close_handle(rec.handle)
                    rec.handle = None

        return {
            "stopped": bool(res["cleanup_succeeded"]),
            "owned": True,
            "pid": pid,
            "status": res["status"],
            "cleanup_succeeded": bool(res["cleanup_succeeded"]),
            "remaining_pids": res["remaining_pids"],
        }

    # ── Safe Idle Resource Reclamation ────────────────────────────────────────

    def reclaim_idle_resources(
        self,
        *,
        timeout_s: float = 4.0,
        force: bool = False,
        min_idle_s: float = 0.0,
    ) -> dict[str, Any]:
        """Safely reclaim idle tools/models while ARIA stays open without breaking active tasks."""
        if not force and not self.auto_reclaim_idle_resources:
            return {"success": True, "skipped": True, "reason": "auto_reclaim_disabled"}

        t0 = time.monotonic()
        now_wall = time.time()
        deadline = t0 + max(1.0, timeout_s)
        eff_min_idle = 0.0 if force else max(0.0, float(min_idle_s or 0.0))
        results: dict[str, Any] = {}

        with self._lock:
            idle_hooks = sorted((h for h in self._hooks.values() if h.idle_reclaim), key=lambda x: x.priority)
            last_used_map = dict(self._dependency_last_used)

        for hk in idle_hooks:
            if time.monotonic() >= deadline:
                break
            if hk.lease_key and self.has_active_lease(hk.lease_key):
                results[hk.name] = f"skipped_active_lease:{hk.lease_key}"
                continue
            if eff_min_idle > 0.0 and hk.lease_key and (now_wall - float(last_used_map.get(hk.lease_key, 0.0))) < eff_min_idle:
                results[hk.name] = f"skipped_recently_used:{hk.lease_key}"
                continue
            try:
                results[hk.name] = hk.fn()
            except Exception as exc:
                results[hk.name] = f"error: {exc}"

        if force or self.manage_everything_lifecycle:
            ev_last = float(last_used_map.get("everything", 0.0))
            if eff_min_idle > 0.0 and (now_wall - ev_last) < eff_min_idle:
                ev_res: dict[str, Any] = {"stopped": False, "reason": "skipped_recently_used"}
            else:
                ev_res = self.stop_owned_everything(timeout_s=min(2.0, max(0.4, deadline - time.monotonic())))
        else:
            ev_res = {"stopped": False, "reason": "manage_everything_lifecycle_disabled"}
        killed, proc_outcomes = self._terminate_managed_processes(
            categories={"browser", "desktop", "code_runner", "sandbox", "mcp", "everything", "voice"},
            deadline_ts=deadline,
            respect_leases=True,
            respect_detach=True,
            min_idle_s=eff_min_idle,
        )
        return {
            "success": True,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "active_leases": self.get_active_leases(),
            "hooks": results,
            "everything": ev_res,
            "processes_terminated": killed,
            "process_outcomes": proc_outcomes,
        }

    # ── Global Shutdown (Idempotent, Ordered, Verified) ───────────────────────

    def _run_hook_band(
        self,
        hooks: list[_ShutdownHookRecord],
        min_prio: int,
        max_prio: int,
        band_deadline: float,
        outcomes: dict[str, Any],
    ) -> None:
        effective_deadline = max(band_deadline, time.monotonic() + 1.2)
        for hk in hooks:
            if not (min_prio <= hk.priority <= max_prio):
                continue
            if time.monotonic() >= effective_deadline and hk.priority < 70 and outcomes:
                outcomes[hk.name] = "skipped_band_budget"
                continue
            try:
                outcomes[hk.name] = hk.fn()
            except Exception as exc:
                outcomes[hk.name] = f"error: {exc}"

    def shutdown_all(self, reason: str = "exit", *, timeout_s: float = 8.0, force: bool = False) -> dict[str, Any]:
        """Idempotent coordinated shutdown across tasks, browsers, models, daemons, threads, and WAL DB."""
        cur_tid = threading.get_ident()
        wait_ev: Optional[threading.Event] = None
        with self._lock:
            if self._shutting_down:
                if self._shutdown_owner_tid == cur_tid:
                    return {"already_running": True, "reason": self._last_shutdown_reason}
                wait_ev = self._shutdown_done_event
            elif self._shutdown_count > 0 and not force:
                return {
                    "already_completed": True,
                    "shutdown_count": self._shutdown_count,
                    "reason": self._last_shutdown_reason,
                    "last_report": dict(self._last_shutdown_report),
                }
            else:
                self._shutdown_requested = True
                self._shutting_down = True
                self._shutdown_owner_tid = cur_tid
                self._shutdown_done_event.clear()
                self._last_shutdown_reason = reason
                self._job.set_ollama_kill_on_close(
                    bool(self.stop_owned_dependencies_on_exit and self.stop_ollama_on_exit and not self.keep_ollama_running)
                )
                hooks = sorted(self._hooks.values(), key=lambda h: h.priority)
                threads = list(self._threads.values())

        if wait_ev is not None:
            wait_ev.wait(timeout=max(0.5, float(timeout_s or 8.0)))
            with self._lock:
                if self._shutting_down:
                    return {"already_running": True, "reason": self._last_shutdown_reason}
                return {
                    "already_completed": True,
                    "shutdown_count": self._shutdown_count,
                    "reason": self._last_shutdown_reason,
                    "last_report": dict(self._last_shutdown_report),
                }

        t0 = time.monotonic()
        total_budget = max(2.0, float(timeout_s or 8.0))
        deadline = t0 + total_budget
        hook_outcomes: dict[str, Any] = {}
        killed = 0
        proc_outcomes: list[dict[str, Any]] = []

        try:
            # Phase A (0..19): Cancel active tasks, stop schedulers & task queues
            self._run_hook_band(hooks, 0, 19, t0 + total_budget * 0.20, hook_outcomes)

            # Phase B (20..39): Close ARIA browsers, desktop automation, voice, MCP servers
            self._run_hook_band(hooks, 20, 39, t0 + total_budget * 0.45, hook_outcomes)

            # Phase C: Stop ARIA-owned Everything cleanly (-exit flushes DB)
            if self.everything_started_by_aria and self.stop_owned_dependencies_on_exit:
                hook_outcomes["everything"] = self.stop_owned_everything(
                    timeout_s=min(1.6, max(0.5, deadline - time.monotonic()))
                )

            # Phase D (40..69): Wait/unload models & stop ARIA-owned Ollama (priority ~60/88 compat)
            self._run_hook_band(hooks, 40, 69, t0 + total_budget * 0.65, hook_outcomes)

            # Phase E: Signal & briefly join registered background threads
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

            # Phase F: Escalating cleanup of remaining owned child processes
            # Reserve Ollama/detachable daemons for keep_ollama_running respect unless stop_owned_dependencies_on_exit
            if self.stop_owned_dependencies_on_exit:
                killed, proc_outcomes = self._terminate_managed_processes(
                    deadline_ts=max(time.monotonic() + 1.2, deadline),
                    respect_leases=False,
                    respect_detach=True,
                )

            # Phase G (70..84): Close GUI shells / WebView windows
            self._run_hook_band(hooks, 70, 84, deadline + 1.0, hook_outcomes)

            # Phase H (>= 85): Legacy late Ollama hook (88), HTTP server stop (89), DB WAL checkpoint (90), logger flush (98)
            self._run_hook_band(hooks, 85, 10_000, deadline + 2.0, hook_outcomes)

            # Verify whether any non-kept ARIA-owned process is still alive
            live_after = [
                {"pid": r.pid, "name": r.name}
                for r in self._prune_dead_processes()
                if r.owned and not r.detach_on_exit
            ]
            cleanup_ok = len(live_after) == 0

            with self._lock:
                self._shutdown_count += 1
                report = {
                    "success": cleanup_ok,
                    "cleanup_succeeded": cleanup_ok,
                    "reason": reason,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    "hooks": hook_outcomes,
                    "processes_terminated": killed,
                    "process_outcomes": proc_outcomes,
                    "remaining_owned_processes": live_after,
                }
                self._last_shutdown_report = dict(report)
            return report
        finally:
            # Keep _shutdown_requested latched until explicit reset_for_restart()
            with self._lock:
                self._shutting_down = False
                self._shutdown_owner_tid = 0
                self._shutdown_done_event.set()

    def close_job_object(self) -> None:
        """Close process-wide Job Object handles on final interpreter exit, honoring keep-alive policies."""
        try:
            if self.keep_ollama_running or not self.stop_ollama_on_exit:
                self._job.set_ollama_kill_on_close(False)
            if not self.stop_owned_dependencies_on_exit:
                self._job.set_main_kill_on_close(False)
        except Exception:
            pass
        with self._lock:
            for rec in list(self._processes.values()):
                _win32_close_handle(rec.handle)
                rec.handle = None
        self._job.close()

    # ── Process Exit, Signal, Win32 Console & Crash Wiring ───────────────────

    def install_exit_handlers(self, on_exit_cb: Optional[Callable[[str], Any]] = None) -> None:
        """Bind shutdown cleanly to atexit, SIGINT/SIGTERM, Win32 ConsoleCtrlHandler, and crash hook."""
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
            # Avoid acquiring locks inside a signal frame; latch flag and delegate cleanly
            self._shutdown_requested = True
            try:
                th = threading.Thread(
                    target=_invoke,
                    args=(f"signal_{signum}",),
                    daemon=True,
                    name=f"ARIA-SigShutdown-{signum}",
                )
                th.start()
            except Exception:
                pass
            raise SystemExit(0)

        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    signal.signal(sig, _sig_handler)
                except Exception:
                    pass
            try:
                if not callable(self._prev_excepthook):
                    self._prev_excepthook = sys.excepthook

                def _crash_excepthook(exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
                    try:
                        if not issubclass(exc_type, KeyboardInterrupt):
                            _invoke(f"crash:{getattr(exc_type, '__name__', 'error')}")
                    except Exception:
                        pass
                    if callable(self._prev_excepthook):
                        self._prev_excepthook(exc_type, exc_val, exc_tb)

                sys.excepthook = _crash_excepthook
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

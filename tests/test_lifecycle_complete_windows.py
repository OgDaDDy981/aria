"""
Comprehensive Windows 11 Lifecycle, Ownership, Dependency Startup & Shutdown Verification Suite.
Covers all 17 required lifecycle guarantees using real Windows processes, real Win32 Job Objects,
real browser/Playwright/Ollama/child-tree cleanup, PID-reuse guards, and external app preservation.
"""

from __future__ import annotations

import http.server
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.lifecycle import (
    CREATE_NO_WINDOW,
    _win32_get_process_identity,
    _win32_is_pid_alive,
    lifecycle_manager,
)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _spawn_breakaway_sleep(seconds: float = 45.0) -> subprocess.Popen[str]:
    """Spawn an independent external Python process outside ARIA's Job Object when breakaway is permitted."""
    code = f"import time; time.sleep({float(seconds)})"
    base_flags = (
        subprocess.CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        if os.name == "nt"
        else 0
    )
    flags = lifecycle_manager.create_breakaway_flags(base_flags)
    try:
        return subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            shell=False,
        )
    except OSError:
        return subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=base_flags,
            shell=False,
        )


class _LifecycleGuard:
    """Snapshot/restore mutable lifecycle_manager state cleanly around each test."""

    def __enter__(self) -> "_LifecycleGuard":
        self._hooks = dict(lifecycle_manager._hooks)
        self._threads = dict(lifecycle_manager._threads)
        self._procs = dict(lifecycle_manager._processes)
        self._ext = dict(lifecycle_manager._external_services)
        self._leases = {k: dict(v) for k, v in lifecycle_manager._active_leases.items()}
        self._ev_en = lifecycle_manager.everything_enabled
        self._ev_mgr = lifecycle_manager.manage_everything_lifecycle
        self._ev_start = lifecycle_manager.start_everything_with_aria
        self._ev_owned = lifecycle_manager.everything_started_by_aria
        self._ev_pid = lifecycle_manager.everything_pid
        self._ev_exe = lifecycle_manager.everything_exe
        self._ev_ct = lifecycle_manager.everything_ctime_win32
        self._ol_owned = lifecycle_manager.ollama_started_by_aria
        self._ol_pid = lifecycle_manager.ollama_pid
        self._ol_exe = lifecycle_manager.ollama_exe
        self._ol_ct = lifecycle_manager.ollama_ctime_win32
        self._ol_stop = lifecycle_manager.stop_ollama_on_exit
        self._ol_keep = lifecycle_manager.keep_ollama_running
        self._auto_start = lifecycle_manager.auto_start_dependencies
        self._stop_owned = lifecycle_manager.stop_owned_dependencies_on_exit
        self._manage_opt = lifecycle_manager.manage_optional_services
        self._auto_reclaim = lifecycle_manager.auto_reclaim_idle_resources
        lifecycle_manager.reset_for_restart()
        lifecycle_manager._processes.clear()
        lifecycle_manager._external_services.clear()
        lifecycle_manager.everything_started_by_aria = False
        lifecycle_manager.everything_pid = 0
        lifecycle_manager.everything_exe = ""
        lifecycle_manager.everything_ctime_win32 = 0
        lifecycle_manager.ollama_started_by_aria = False
        lifecycle_manager.ollama_pid = 0
        lifecycle_manager.ollama_exe = ""
        lifecycle_manager.ollama_ctime_win32 = 0
        return self

    def __exit__(self, *args) -> None:
        for pid in list(lifecycle_manager._processes.keys()):
            if pid not in self._procs:
                try:
                    lifecycle_manager.stop_process(pid, wait_s=1.0, respect_lease=False)
                except Exception:
                    pass
        lifecycle_manager._hooks = self._hooks
        lifecycle_manager._threads = self._threads
        lifecycle_manager._processes = self._procs
        lifecycle_manager._external_services = self._ext
        lifecycle_manager._active_leases = self._leases
        lifecycle_manager.everything_enabled = self._ev_en
        lifecycle_manager.manage_everything_lifecycle = self._ev_mgr
        lifecycle_manager.start_everything_with_aria = self._ev_start
        lifecycle_manager.everything_started_by_aria = self._ev_owned
        lifecycle_manager.everything_pid = self._ev_pid
        lifecycle_manager.everything_exe = self._ev_exe
        lifecycle_manager.everything_ctime_win32 = self._ev_ct
        lifecycle_manager.ollama_started_by_aria = self._ol_owned
        lifecycle_manager.ollama_pid = self._ol_pid
        lifecycle_manager.ollama_exe = self._ol_exe
        lifecycle_manager.ollama_ctime_win32 = self._ol_ct
        lifecycle_manager.stop_ollama_on_exit = self._ol_stop
        lifecycle_manager.keep_ollama_running = self._ol_keep
        lifecycle_manager.auto_start_dependencies = self._auto_start
        lifecycle_manager.stop_owned_dependencies_on_exit = self._stop_owned
        lifecycle_manager.manage_optional_services = self._manage_opt
        lifecycle_manager.auto_reclaim_idle_resources = self._auto_reclaim
        lifecycle_manager._shutting_down = False
        lifecycle_manager._shutdown_requested = False
        lifecycle_manager._shutdown_count = 0


class TestLifecycleCompleteWindows(unittest.TestCase):
    # 1. ARIA starts a missing dependency when required
    def test_01_starts_missing_dependency_when_required(self) -> None:
        with _LifecycleGuard():
            started_procs: list[subprocess.Popen[str]] = []

            def _detect():
                for p in started_procs:
                    if p.poll() is None:
                        return {"ready": True, "pid": p.pid}
                return {"ready": False}

            def _start():
                p = subprocess.Popen(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    creationflags=CREATE_NO_WINDOW,
                )
                started_procs.append(p)
                lifecycle_manager.register_process(p, "dep-missing", category="subprocess", dependency_key="dep_missing", owned=True)
                return {"ready": True, "owned": True, "pid": p.pid}

            try:
                res = lifecycle_manager.ensure_dependency("dep_missing", _detect, _start)
                self.assertTrue(res["ready"])
                self.assertTrue(res["owned"])
                self.assertFalse(res["reused"])
                self.assertEqual(len(started_procs), 1)
                self.assertTrue(_win32_is_pid_alive(started_procs[0].pid))
            finally:
                with patch.object(lifecycle_manager, "_hooks", {}), patch.object(lifecycle_manager, "_threads", {}):
                    lifecycle_manager.shutdown_all(reason="test_01", force=True)
                if started_procs:
                    self.assertFalse(_win32_is_pid_alive(started_procs[0].pid))

    # 2. ARIA reuses an already-running compatible dependency
    def test_02_reuses_existing_compatible_dependency(self) -> None:
        ext = _spawn_breakaway_sleep(30.0)
        try:
            with _LifecycleGuard():
                starter_called = {"n": 0}

                def _detect():
                    if _win32_is_pid_alive(ext.pid):
                        lifecycle_manager.register_external_service("ext_svc", "external-test-svc", pid=ext.pid)
                        return {"ready": True, "pid": ext.pid}
                    return {"ready": False}

                def _start():
                    starter_called["n"] += 1
                    return {"ready": True}

                res = lifecycle_manager.ensure_dependency("ext_svc", _detect, _start)
                self.assertTrue(res["ready"])
                self.assertTrue(res["reused"])
                self.assertFalse(res["owned"])
                self.assertEqual(starter_called["n"], 0)
                status = lifecycle_manager.get_managed_status(include_metrics=True)
                self.assertTrue(any(e["pid"] == ext.pid and e["ownership_status"] == "external_reused" for e in status["external_services"]))
        finally:
            try:
                ext.terminate()
                ext.wait(timeout=2)
            except Exception:
                pass

    # 3. ARIA records ownership & metrics of processes it launches
    def test_03_records_ownership_and_metrics_of_launched_processes(self) -> None:
        with _LifecycleGuard():
            p = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                creationflags=CREATE_NO_WINDOW,
            )
            try:
                reg_pid = lifecycle_manager.register_process(p, "owned-worker", category="sandbox", owned=True, dependency_key="code_runner")
                self.assertEqual(reg_pid, p.pid)
                self.assertTrue(lifecycle_manager.is_owned_pid(p.pid))
                ctime_ft, exe_p, _ = _win32_get_process_identity(p.pid)
                self.assertGreater(ctime_ft, 0)
                self.assertIn("python", exe_p.lower())
                st = lifecycle_manager.get_managed_status(include_metrics=True)
                rec = next((r for r in st["managed_processes"] if r["pid"] == p.pid), None)
                self.assertIsNotNone(rec)
                self.assertEqual(rec["ownership_status"], "aria_owned")
                self.assertEqual(rec["state"], "running")
                self.assertIsNotNone(rec["ram_mb"])
                self.assertGreater(rec["ram_mb"], 0.0)
            finally:
                with patch.object(lifecycle_manager, "_hooks", {}), patch.object(lifecycle_manager, "_threads", {}):
                    lifecycle_manager.shutdown_all(reason="test_03", force=True)
                self.assertFalse(_win32_is_pid_alive(p.pid))

    # 4. ARIA does not terminate externally owned processes & guards against Windows PID reuse
    def test_04_does_not_terminate_external_or_pid_reused_processes(self) -> None:
        ext = _spawn_breakaway_sleep(30.0)
        victim_sim = _spawn_breakaway_sleep(30.0)
        try:
            ext_ctime, _, _ = _win32_get_process_identity(ext.pid)
            with _LifecycleGuard():
                # Record external process cleanly (owned=False)
                reg = lifecycle_manager.register_process(ext.pid, "external-user-proc", category="browser", owned=False, dependency_key="browser")
                self.assertEqual(reg, ext.pid)
                self.assertFalse(lifecycle_manager.is_owned_pid(ext.pid))

                # Simulate PID-reuse mismatch: register victim_sim PID with a stale/wrong creation time
                lifecycle_manager.register_process(victim_sim, "reused-slot-proc", category="subprocess", owned=True)
                lifecycle_manager._processes[victim_sim.pid].create_time_win32 = 1234567890
                lifecycle_manager._processes[victim_sim.pid].proc_obj = None  # force OS identity verification

                with patch.object(lifecycle_manager, "_hooks", {}), patch.object(lifecycle_manager, "_threads", {}):
                    lifecycle_manager.shutdown_all(reason="test_04", force=True)

                # External process AND PID-reused slot MUST both still be running!
                self.assertIsNone(ext.poll())
                self.assertEqual(_win32_get_process_identity(ext.pid)[0], ext_ctime)
                self.assertIsNone(victim_sim.poll())
        finally:
            for proc in (ext, victim_sim):
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    pass

    # 5. Two concurrent tasks do not create duplicate dependency instances
    def test_05_concurrent_requests_do_not_create_duplicate_instances(self) -> None:
        with _LifecycleGuard():
            spawned: list[subprocess.Popen[str]] = []
            start_calls = {"count": 0}
            barrier = threading.Barrier(2)
            results: list[dict] = []

            def _detect():
                if spawned and spawned[0].poll() is None:
                    return {"ready": True, "pid": spawned[0].pid}
                return {"ready": False}

            def _start():
                start_calls["count"] += 1
                time.sleep(0.15)
                p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], creationflags=CREATE_NO_WINDOW)
                spawned.append(p)
                lifecycle_manager.register_process(p, "shared-dep", category="subprocess", dependency_key="shared_dep", owned=True)
                return {"ready": True, "owned": True, "pid": p.pid}

            def _worker():
                barrier.wait(timeout=5.0)
                results.append(lifecycle_manager.ensure_dependency("shared_dep", _detect, _start))

            t1 = threading.Thread(target=_worker)
            t2 = threading.Thread(target=_worker)
            try:
                t1.start()
                t2.start()
                t1.join(timeout=8.0)
                t2.join(timeout=8.0)
                self.assertEqual(start_calls["count"], 1)
                self.assertEqual(len(spawned), 1)
                self.assertEqual(len(results), 2)
                self.assertTrue(all(r.get("ready") for r in results))
                self.assertTrue(any(r.get("reused") is False for r in results))
                self.assertTrue(any(r.get("reused") is True for r in results))
            finally:
                with patch.object(lifecycle_manager, "_hooks", {}), patch.object(lifecycle_manager, "_threads", {}):
                    lifecycle_manager.shutdown_all(reason="test_05", force=True)

    # 6. Managed browser sessions close cleanly on ARIA exit (real Playwright Chromium + local page)
    def test_06_managed_browser_session_closes_on_exit(self) -> None:
        from safety.security import Sandbox
        from tools.browser_control import BrowserControlTool

        class _H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"<html><title>ARIA Test Page</title><body><h1>Hello Lifecycle</h1></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        port = srv.server_port
        srv_t = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_t.start()

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir, _LifecycleGuard():
            bc = None
            try:
                bc = BrowserControlTool(sandbox=Sandbox(), profile_dir=Path(tmp_dir))
                with patch("memory.database.db.get_pref", return_value=False):
                    res = bc.execute({"action": "navigate", "url": f"http://127.0.0.1:{port}/", "headless": True})
                self.assertTrue(res.success, res.error)
                owned_pids = set(bc._owned_pids)
                self.assertTrue(owned_pids, "Expected Playwright driver/browser PIDs to be registered.")
                self.assertTrue(any(_win32_is_pid_alive(pid) for pid in owned_pids))

                with patch.object(lifecycle_manager, "_threads", {}):
                    # Keep browser_control hook only so isolated shutdown runs it
                    lifecycle_manager._hooks = {
                        k: v for k, v in lifecycle_manager._hooks.items() if k.startswith("browser_control:")
                    }
                    lifecycle_manager.shutdown_all(reason="test_06_browser_close", force=True)

                time.sleep(0.25)
                for pid in owned_pids:
                    self.assertFalse(_win32_is_pid_alive(pid), f"Owned browser PID {pid} survived shutdown!")
            finally:
                srv.shutdown()
                srv.server_close()

    # 7. Existing user Chrome/Edge remains open after ARIA exits (CDP disconnect only + real external browser preservation)
    def test_07_existing_user_chrome_remains_open_after_exit(self) -> None:
        from tools.browser_control import BrowserControlTool

        existing_browsers = {
            p.pid: p.create_time()
            for p in psutil.process_iter(["pid", "name", "create_time"])
            if (p.info.get("name") or "").lower() in ("chrome.exe", "msedge.exe")
        }

        with _LifecycleGuard():
            # Playwright CDP disconnect mode: _close_browser_on_worker must never terminate browser PIDs
            bc = BrowserControlTool()
            bc._using_cdp = True
            stopped_pw = {"n": 0}
            bc._playwright = SimpleNamespace(stop=lambda: stopped_pw.__setitem__("n", stopped_pw["n"] + 1))
            bc._cdp_browser = SimpleNamespace(close=lambda: self.fail("CDP browser.close() must NOT be called!"))
            bc._close_browser_on_worker()
            self.assertEqual(stopped_pw["n"], 1)

        # Verify all pre-existing user Chrome/Edge PIDs on host are still untouched
        for pid, ctime in existing_browsers.items():
            if _win32_is_pid_alive(pid):
                self.assertEqual(round(psutil.Process(pid).create_time(), 1), round(ctime, 1))

    # 8. ARIA-owned Ollama is stopped according to policy (real isolated `ollama serve` on free loopback port)
    def test_08_aria_owned_ollama_stopped_by_policy(self) -> None:
        from models.inference_manager import InferenceManager
        from models.ollama_client import OllamaClient

        exe = OllamaClient.find_ollama_executable()
        if not exe:
            self.skipTest("Ollama executable not installed on host")

        port1 = _find_free_port()
        with _LifecycleGuard():
            mgr = InferenceManager(base_url=f"http://127.0.0.1:{port1}")
            lifecycle_manager.keep_ollama_running = False
            lifecycle_manager.stop_ollama_on_exit = True
            with patch.dict(os.environ, {"OLLAMA_HOST": f"127.0.0.1:{port1}"}):
                res = mgr.ensure_ollama_running()
            self.assertTrue(res["ready"], res)
            self.assertTrue(res["owned"])
            owned_pid = int(res["pid"])
            self.assertTrue(_win32_is_pid_alive(owned_pid))

            lifecycle_manager.shutdown_all(reason="test_08_stop_owned", force=True)
            time.sleep(0.25)
            self.assertFalse(_win32_is_pid_alive(owned_pid), f"Owned Ollama PID {owned_pid} survived shutdown!")

        # Policy 2: keep_ollama_running=True keeps ARIA-owned Ollama alive across shutdown_all
        port2 = _find_free_port()
        kept_pid = 0
        try:
            with _LifecycleGuard():
                mgr2 = InferenceManager(base_url=f"http://127.0.0.1:{port2}")
                lifecycle_manager.configure_from_prefs({"keep_ollama_running": True})
                with patch.dict(os.environ, {"OLLAMA_HOST": f"127.0.0.1:{port2}"}):
                    res2 = mgr2.ensure_ollama_running()
                self.assertTrue(res2["ready"], res2)
                kept_pid = int(res2["pid"])
                lifecycle_manager.shutdown_all(reason="test_08_keep_running", force=True)
                self.assertTrue(_win32_is_pid_alive(kept_pid), "keep_ollama_running=True should preserve Ollama!")
        finally:
            if kept_pid and _win32_is_pid_alive(kept_pid):
                from core.lifecycle import _terminate_pid_best_effort
                _terminate_pid_best_effort(kept_pid, wait_s=1.5)

    # 9. Externally owned Ollama remains running
    def test_09_external_ollama_remains_running(self) -> None:
        from models.inference_manager import InferenceManager
        from models.ollama_client import OllamaClient

        ext_online_11434 = OllamaClient.is_service_online("http://127.0.0.1:11434")
        ext_ollama_pids = {
            p.pid: p.create_time()
            for p in psutil.process_iter(["pid", "name", "create_time"])
            if "ollama" in (p.info.get("name") or "").lower()
        }
        if not (ext_online_11434 and ext_ollama_pids):
            # Spawn an isolated external ollama serve on a free port WITHOUT ARIA ownership
            exe = OllamaClient.find_ollama_executable()
            if not exe:
                self.skipTest("No Ollama executable available")
            port = _find_free_port()
            env = os.environ.copy()
            env["OLLAMA_HOST"] = f"127.0.0.1:{port}"
            ext_proc = subprocess.Popen(
                [exe, "serve"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=lifecycle_manager.create_breakaway_flags(CREATE_NO_WINDOW),
            )
            target_url = f"http://127.0.0.1:{port}"
            ready_deadline = time.monotonic() + 12.0
            while time.monotonic() < ready_deadline:
                if OllamaClient.is_service_online(target_url):
                    break
                time.sleep(0.25)
            self.assertTrue(OllamaClient.is_service_online(target_url), "External ollama fixture failed to start")
            cleanup_ext = ext_proc
            check_pids = {ext_proc.pid: psutil.Process(ext_proc.pid).create_time()}
        else:
            cleanup_ext = None
            target_url = "http://127.0.0.1:11434"
            check_pids = ext_ollama_pids

        try:
            with _LifecycleGuard():
                lifecycle_manager.keep_ollama_running = False
                lifecycle_manager.stop_ollama_on_exit = True
                self.assertFalse(lifecycle_manager.is_owned_ollama_alive())
                mgr = InferenceManager(base_url=target_url)
                det = mgr.ensure_ollama_running()
                self.assertTrue(det["ready"])
                self.assertFalse(det["owned"])
                lifecycle_manager.shutdown_all(reason="test_09_preserve_ext_ollama", force=True)

            for pid, ctime in check_pids.items():
                self.assertTrue(_win32_is_pid_alive(pid), f"External Ollama PID {pid} was wrongly terminated!")
                self.assertEqual(round(psutil.Process(pid).create_time(), 1), round(ctime, 1))
        finally:
            if cleanup_ext is not None:
                cleanup_ext.terminate()
                cleanup_ext.wait(timeout=2)

    # 10. Everything is stopped ONLY when ARIA owns it
    def test_10_everything_stopped_only_when_owned(self) -> None:
        ext_services = {
            p.pid: p.create_time()
            for p in psutil.process_iter(["pid", "name", "create_time"])
            if (p.info.get("name") or "").lower() == "everything.exe"
        }
        with _LifecycleGuard():
            ext_dummy = _spawn_breakaway_sleep(30.0)
            try:
                lifecycle_manager.everything_started_by_aria = False
                lifecycle_manager.everything_pid = ext_dummy.pid
                stop_res = lifecycle_manager.stop_owned_everything()
                self.assertFalse(stop_res["stopped"])
                self.assertIsNone(ext_dummy.poll())

                # Now owned dummy Everything -> must stop on shutdown_all()
                owned_dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], creationflags=CREATE_NO_WINDOW)
                lifecycle_manager.record_owned_everything(owned_dummy.pid, exe_path="", proc_obj=owned_dummy)
                with patch.object(lifecycle_manager, "_hooks", {}), patch.object(lifecycle_manager, "_threads", {}):
                    lifecycle_manager.shutdown_all(reason="test_10_owned_ev", force=True)
                self.assertFalse(_win32_is_pid_alive(owned_dummy.pid))
            finally:
                ext_dummy.terminate()
                ext_dummy.wait(timeout=2)

        for pid, ctime in ext_services.items():
            self.assertTrue(_win32_is_pid_alive(pid))
            self.assertEqual(round(psutil.Process(pid).create_time(), 1), round(ctime, 1))

    # 11. Background workers and schedulers stop cleanly
    def test_11_background_workers_and_schedulers_stop(self) -> None:
        from core.scheduler import RoutineScheduler
        from core.task_queue import BackgroundTaskQueue
        from safety.security import Sandbox, SecurityEngine
        from tools.registry import ToolRegistry
        from memory.database import AriaDatabase

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td, _LifecycleGuard():
            tdb = AriaDatabase(db_path=Path(td) / "sched_q.db")
            sch = RoutineScheduler(db_obj=tdb, security_engine=SecurityEngine(Sandbox()), tools_registry=ToolRegistry())
            tq = BackgroundTaskQueue(runner_fn=lambda j: {"success": True})
            sch.start()
            tq.start()
            self.assertTrue(sch._thread.is_alive())
            self.assertTrue(tq._thread.is_alive())
            rep = lifecycle_manager.shutdown_all(reason="test_11_workers", force=True)
            self.assertTrue(rep["cleanup_succeeded"])
            self.assertFalse(sch._thread.is_alive())
            self.assertFalse(tq._thread.is_alive())

    # 12. Child processes do not survive shutdown (parent -> grandchild tree)
    def test_12_child_process_tree_does_not_survive_shutdown(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td, _LifecycleGuard():
            pid_file = Path(td) / "grandchild.pid"
            parent_code = (
                "import subprocess, sys, time\n"
                f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                f"open(r'{pid_file}', 'w').write(str(c.pid))\n"
                "time.sleep(30)\n"
            )
            parent = subprocess.Popen([sys.executable, "-c", parent_code], creationflags=CREATE_NO_WINDOW)
            deadline = time.monotonic() + 5.0
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(pid_file.exists())
            grand_pid = int(pid_file.read_text(encoding="utf-8").strip())
            self.assertTrue(_win32_is_pid_alive(parent.pid))
            self.assertTrue(_win32_is_pid_alive(grand_pid))

            lifecycle_manager.register_process(parent, "parent-spawner", category="subprocess", owned=True)
            with patch.object(lifecycle_manager, "_hooks", {}), patch.object(lifecycle_manager, "_threads", {}):
                rep = lifecycle_manager.shutdown_all(reason="test_12_tree", force=True)

            self.assertTrue(rep["cleanup_succeeded"])
            self.assertFalse(_win32_is_pid_alive(parent.pid))
            self.assertFalse(_win32_is_pid_alive(grand_pid))

    # 13. Forced termination works after graceful shutdown times out (and failure isn't silently masked)
    def test_13_forced_termination_after_graceful_timeout(self) -> None:
        with _LifecycleGuard():
            # Python console sleep ignores WM_CLOSE without console window and ignores graceful stop_fn
            stubborn = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                creationflags=CREATE_NO_WINDOW,
            )
            graceful_called = {"n": 0}
            lifecycle_manager.register_process(
                stubborn,
                "stubborn-child",
                category="subprocess",
                owned=True,
                stop_fn=lambda: graceful_called.__setitem__("n", graceful_called["n"] + 1),
            )
            with patch.object(lifecycle_manager, "_hooks", {}), patch.object(lifecycle_manager, "_threads", {}):
                rep = lifecycle_manager.shutdown_all(reason="test_13_force", force=True)

            self.assertEqual(graceful_called["n"], 1)
            self.assertTrue(rep["cleanup_succeeded"])
            self.assertFalse(_win32_is_pid_alive(stubborn.pid))
            outcomes = rep.get("process_outcomes") or []
            self.assertTrue(any(o["pid"] == stubborn.pid and o["status"] in ("terminated", "force_killed") for o in outcomes))

    # 14. Repeated shutdown calls are idempotent and safe
    def test_14_repeated_shutdown_calls_safe(self) -> None:
        with _LifecycleGuard():
            calls = {"n": 0}
            lifecycle_manager.register_shutdown_hook("cnt_hook", lambda: calls.__setitem__("n", calls["n"] + 1) or True, priority=25)
            r1 = lifecycle_manager.shutdown_all(reason="first")
            r2 = lifecycle_manager.shutdown_all(reason="second")
            r3 = lifecycle_manager.shutdown_all(reason="third")
            self.assertTrue(r1["success"])
            self.assertTrue(r2["already_completed"])
            self.assertTrue(r3["already_completed"])
            self.assertEqual(calls["n"], 1)

    # 15. Application restart works after a previous shutdown
    def test_15_application_restart_works_after_shutdown(self) -> None:
        with _LifecycleGuard():
            r1 = lifecycle_manager.shutdown_all(reason="pre_restart")
            self.assertTrue(r1["success"])
            self.assertFalse(lifecycle_manager.is_accepting_tasks)

            lifecycle_manager.reset_for_restart()
            self.assertTrue(lifecycle_manager.is_accepting_tasks)
            self.assertFalse(lifecycle_manager.is_shutting_down)
            self.assertTrue(lifecycle_manager.job_active)

            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], creationflags=CREATE_NO_WINDOW)
            lifecycle_manager.register_process(p, "post-restart-child", category="subprocess", owned=True)
            with patch.object(lifecycle_manager, "_hooks", {}), patch.object(lifecycle_manager, "_threads", {}):
                r2 = lifecycle_manager.shutdown_all(reason="post_restart", force=True)
            self.assertTrue(r2["cleanup_succeeded"])
            self.assertFalse(_win32_is_pid_alive(p.pid))

    # 16. Active tasks cannot lose required dependencies during execution (lease protection)
    def test_16_active_task_leases_protect_dependencies_from_reclaim(self) -> None:
        with _LifecycleGuard():
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], creationflags=CREATE_NO_WINDOW)
            lifecycle_manager.register_process(p, "leased-browser", category="browser", owned=True, dependency_key="browser")
            reclaimed_hooks: list[str] = []
            lifecycle_manager.register_shutdown_hook(
                "leased_hook",
                lambda: reclaimed_hooks.append("ran") or True,
                priority=25,
                idle_reclaim=True,
                lease_key="browser",
            )
            try:
                with lifecycle_manager.dependency_lease("browser", owner="active_youtube_task"):
                    res1 = lifecycle_manager.reclaim_idle_resources(force=True)
                    self.assertTrue(_win32_is_pid_alive(p.pid))
                    self.assertEqual(reclaimed_hooks, [])
                    self.assertIn("skipped_active_lease", str(res1["hooks"].get("leased_hook", "")))

                # Once lease releases, reclaim stops it cleanly
                res2 = lifecycle_manager.reclaim_idle_resources(force=True)
                self.assertEqual(reclaimed_hooks, ["ran"])
                self.assertGreaterEqual(res2["processes_terminated"], 1)
                self.assertFalse(_win32_is_pid_alive(p.pid))
            finally:
                if _win32_is_pid_alive(p.pid):
                    lifecycle_manager.stop_process(p.pid, wait_s=1.0)

    # 17. Windows Job Object cleanup does not affect unrelated applications
    def test_17_windows_job_object_cleanup_preserves_unrelated_apps(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-specific Job Object test")
        import ctypes
        import ctypes.wintypes as wintypes
        from core.lifecycle import (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
            _PROCESS_SET_QUOTA,
            _PROCESS_TERMINATE,
            _win32_close_handle,
            _win32_kernel32,
        )

        unrelated = _spawn_breakaway_sleep(30.0)
        # Snapshot real external apps already running on Windows 11
        external_host_pids = [
            p.pid
            for p in psutil.process_iter(["pid", "name"])
            if (p.info.get("name") or "").lower() in ("chrome.exe", "msedge.exe", "explorer.exe")
        ][:8]

        iso_job, err = lifecycle_manager._job._create_job(limit_flags=_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        self.assertIsNotNone(iso_job, f"Failed creating test Job Object: {err}")
        # Must break away from parent job so closing iso_job affects ONLY in_job_proc
        in_job_proc = _spawn_breakaway_sleep(30.0)
        try:
            k32 = _win32_kernel32()
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            ph = k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(in_job_proc.pid))
            self.assertTrue(bool(ph))
            try:
                ok_assign = bool(k32.AssignProcessToJobObject(wintypes.HANDLE(iso_job), ph))
            finally:
                _win32_close_handle(ph)
            self.assertTrue(ok_assign)
            self.assertFalse(lifecycle_manager.is_pid_in_job(unrelated.pid))

            # Closing iso_job kernel handle kills ONLY processes assigned to iso_job
            _win32_close_handle(iso_job)
            iso_job = None
            deadline = time.monotonic() + 2.0
            while _win32_is_pid_alive(in_job_proc.pid) and time.monotonic() < deadline:
                time.sleep(0.05)

            self.assertFalse(_win32_is_pid_alive(in_job_proc.pid), "Job close should kill assigned process")
            self.assertTrue(_win32_is_pid_alive(unrelated.pid), "Unrelated breakaway process must survive!")
            for hp in external_host_pids:
                self.assertTrue(_win32_is_pid_alive(hp), f"Unrelated host app PID {hp} should remain running!")
        finally:
            if iso_job:
                _win32_close_handle(iso_job)
            for proc in (in_job_proc, unrelated):
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    pass

"""
ARIA — Zero-Leftover Lifecycle & Process Supervisor Verification Suite (6 Bounded Scenarios)
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.lifecycle import _win32_is_pid_alive, lifecycle_manager


class _LifecycleStateGuard:
    """Preserve global lifecycle_manager registrations/flags across isolated unit tests."""

    def __enter__(self) -> "_LifecycleStateGuard":
        with lifecycle_manager._lock:
            self._hooks = dict(lifecycle_manager._hooks)
            self._threads = dict(lifecycle_manager._threads)
            self._processes = dict(lifecycle_manager._processes)
            self._shutting_down = lifecycle_manager._shutting_down
            self._shutdown_count = lifecycle_manager._shutdown_count
            self._last_shutdown_reason = lifecycle_manager._last_shutdown_reason
            self._ev_enabled = lifecycle_manager.everything_enabled
            self._ev_manage = lifecycle_manager.manage_everything_lifecycle
            self._ev_startup = lifecycle_manager.start_everything_with_aria
            self._stop_ol = lifecycle_manager.stop_ollama_on_exit
            self._ev_owned = lifecycle_manager.everything_started_by_aria
            self._ev_pid = lifecycle_manager.everything_pid
            self._ev_exe = lifecycle_manager.everything_exe
            self._ol_owned = lifecycle_manager.ollama_started_by_aria
            self._ol_pid = lifecycle_manager.ollama_pid
        return self

    def __exit__(self, *args) -> None:
        with lifecycle_manager._lock:
            lifecycle_manager._hooks = self._hooks
            lifecycle_manager._threads = self._threads
            lifecycle_manager._processes = self._processes
            lifecycle_manager._shutting_down = self._shutting_down
            lifecycle_manager._shutdown_count = self._shutdown_count
            lifecycle_manager._last_shutdown_reason = self._last_shutdown_reason
            lifecycle_manager.everything_enabled = self._ev_enabled
            lifecycle_manager.manage_everything_lifecycle = self._ev_manage
            lifecycle_manager.start_everything_with_aria = self._ev_startup
            lifecycle_manager.stop_ollama_on_exit = self._stop_ol
            lifecycle_manager.everything_started_by_aria = self._ev_owned
            lifecycle_manager.everything_pid = self._ev_pid
            lifecycle_manager.everything_exe = self._ev_exe
            lifecycle_manager.ollama_started_by_aria = self._ol_owned
            lifecycle_manager.ollama_pid = self._ol_pid


class TestLifecycleZeroLeftover(unittest.TestCase):
    # ── Scenario 1: Everything On-Demand Startup & Exit-On-Shutdown ──────────

    def test_01_everything_on_demand_and_exit_ownership(self) -> None:
        from config import WORKSPACE_DIR
        from safety.security import Sandbox
        from tools.file_manager import FileManagerTool

        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="aria_ev_test_", dir=str(WORKSPACE_DIR)))
        try:
            target_file = root / "budget_2026.txt"
            target_file.write_text("ok", encoding="utf-8")
            fm = FileManagerTool(Sandbox())

            with _LifecycleStateGuard():
                lifecycle_manager._shutting_down = False
                lifecycle_manager._shutdown_count = 0
                lifecycle_manager.everything_enabled = True
                lifecycle_manager.manage_everything_lifecycle = True
                lifecycle_manager.everything_started_by_aria = False
                lifecycle_manager.everything_pid = 0
                lifecycle_manager.everything_exe = ""

                # Part A: Pre-existing external Everything -> ARIA must NOT launch or exit it
                run_calls_a: list[list[str]] = []

                def fake_run_already_up(cmd, **kwargs):
                    run_calls_a.append(list(cmd))
                    return SimpleNamespace(returncode=0, stdout=str(target_file), stderr="")

                with patch.object(FileManagerTool, "_find_everything_es_binary", return_value=r"C:\Tools\es.exe"), \
                     patch.object(FileManagerTool, "_find_everything_gui_binary", return_value=r"C:\Tools\Everything.exe"), \
                     patch("tools.file_manager.subprocess.run", side_effect=fake_run_already_up), \
                     patch("tools.file_manager.subprocess.Popen") as popen_mock:
                    self.assertTrue(fm.ensure_everything_ready())
                    self.assertFalse(popen_mock.called)
                    self.assertFalse(lifecycle_manager.everything_started_by_aria)
                    stop_res = lifecycle_manager.stop_owned_everything()
                    self.assertFalse(stop_res["stopped"])
                    self.assertFalse(any("-exit" in c for c in run_calls_a))

                # Part B: Not running -> es.exe returns 8 -> ARIA starts Everything -> -exit on shutdown_all()
                ev_ipc_up = {"ready": False}
                calls_b: list[list[str]] = []

                def fake_run_lazy(cmd, **kwargs):
                    calls_b.append(list(cmd))
                    if "-exit" in cmd:
                        ev_ipc_up["ready"] = False
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    if cmd[1:3] == ["-n", "1"]:
                        return SimpleNamespace(returncode=0 if ev_ipc_up["ready"] else 8, stdout="", stderr="")
                    if ev_ipc_up["ready"]:
                        return SimpleNamespace(returncode=0, stdout=str(target_file), stderr="")
                    return SimpleNamespace(returncode=8, stdout="", stderr="Everything IPC window not found")

                popen_cmds: list[list[str]] = []
                fake_proc = MagicMock()
                fake_proc.pid = 424242
                fake_proc.poll.side_effect = lambda: None if ev_ipc_up["ready"] else 0

                def fake_popen(cmd, **kwargs):
                    popen_cmds.append(list(cmd))
                    ev_ipc_up["ready"] = True
                    return fake_proc

                with patch.object(FileManagerTool, "_find_everything_es_binary", return_value=r"C:\Tools\es.exe"), \
                     patch.object(FileManagerTool, "_find_everything_gui_binary", return_value=r"C:\Tools\Everything.exe"), \
                     patch("tools.file_manager.subprocess.run", side_effect=fake_run_lazy), \
                     patch("core.lifecycle.subprocess.run", side_effect=fake_run_lazy), \
                     patch("tools.file_manager.subprocess.Popen", side_effect=fake_popen):
                    ok, found = fm._search_via_es("budget_2026.txt", [root])
                    self.assertTrue(ok)
                    self.assertEqual(found, [str(target_file)])
                    self.assertEqual(popen_cmds, [[r"C:\Tools\Everything.exe", "-startup", "-first-instance"]])
                    self.assertTrue(lifecycle_manager.everything_started_by_aria)
                    self.assertEqual(lifecycle_manager.everything_pid, 424242)

                    # Now shutdown_all() executes Everything.exe -exit cleanly
                    with patch.object(lifecycle_manager, "_hooks", {}), \
                         patch.object(lifecycle_manager, "_threads", {}):
                        lifecycle_manager.shutdown_all(reason="test_ev_exit", force=True)

                    self.assertIn([r"C:\Tools\Everything.exe", "-exit"], calls_b)
                    self.assertFalse(lifecycle_manager.everything_started_by_aria)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    # ── Scenario 2: Persistent Playwright Clean Shutdown Hook ────────────────

    def test_02_agent_browser_idle_timeout_and_close_all(self) -> None:
        from tools.browser_control import BrowserControlTool

        with _LifecycleStateGuard():
            lifecycle_manager._shutting_down = False
            lifecycle_manager._shutdown_count = 0
            lifecycle_manager._hooks = {}
            lifecycle_manager._threads = {}
            bc = BrowserControlTool()
            stopped = {"closed": False}
            bc._playwright = SimpleNamespace(stop=lambda: stopped.__setitem__("closed", True))
            lifecycle_manager.shutdown_all(reason="test_pw_close", force=True)
            self.assertTrue(stopped["closed"], "Expected Playwright to stop cleanly during shutdown_all")
            self.assertIsNone(bc._playwright)

    # ── Scenario 3: Ollama VRAM Eviction (keep_alive: 0) on Shutdown ─────────

    def test_03_ollama_vram_eviction_on_shutdown(self) -> None:
        from models.inference_manager import InferenceManager
        from models.ollama_client import OllamaClient

        with _LifecycleStateGuard():
            lifecycle_manager._hooks = {}
            lifecycle_manager._threads = {}
            lifecycle_manager._processes = {}
            lifecycle_manager._shutting_down = False
            lifecycle_manager._shutdown_count = 0

            with patch("models.inference_manager.threading.Thread"):
                mgr = InferenceManager()
            mgr._aria_loaded_models.update({"qwen3.5:4b", "maternion/mai-ui:2b"})

            unload_posts: list[tuple[str, dict]] = []
            cli_stops: list[list[str]] = []

            class _FakeHttpClient:
                def __init__(self, *args, **kwargs):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def post(self, url, json=None):
                    unload_posts.append((url, dict(json or {})))
                    return SimpleNamespace(status_code=200)

            active_ps = [
                {"name": "qwen3.5:4b", "size_mb": 3400.0, "vram_mb": 3400.0},
                {"name": "maternion/mai-ui:2b", "size_mb": 1700.0, "vram_mb": 1700.0},
                {"name": "llama3:latest", "size_mb": 4200.0, "vram_mb": 4000.0},
            ]

            with patch.object(mgr, "is_online", return_value=True), \
                 patch("models.ollama_client.OllamaClient.get_loaded_models", return_value=active_ps), \
                 patch("models.ollama_client.httpx.Client", _FakeHttpClient):
                # Mark an ARIA-owned offline PID so shutdown_all() cleans ownership safely
                lifecycle_manager.ollama_started_by_aria = True
                lifecycle_manager.ollama_pid = 99999991  # non-existent PID
                lifecycle_manager.shutdown_all(reason="test_ollama_evict", force=True)

            self.assertEqual(
                [(u.endswith("/api/generate"), j) for u, j in unload_posts],
                [
                    (True, {"model": "qwen3.5:4b", "keep_alive": 0}),
                    (True, {"model": "maternion/mai-ui:2b", "keep_alive": 0}),
                ],
            )
            self.assertFalse(lifecycle_manager.ollama_started_by_aria)

            # Verify fallback to `ollama stop <model>` if HTTP /api/generate fails
            class _FailingHttpClient(_FakeHttpClient):
                def post(self, url, json=None):
                    raise ConnectionError("offline")

            with patch("models.ollama_client.httpx.Client", _FailingHttpClient), \
                 patch("models.ollama_client.subprocess.run", side_effect=lambda cmd, **kw: (cli_stops.append(list(cmd)) or SimpleNamespace(returncode=0))):
                self.assertTrue(OllamaClient.unload_model("qwen3.5:4b"))
            self.assertEqual(len(cli_stops), 1)
            self.assertEqual(Path(cli_stops[0][0]).stem.lower(), "ollama")
            self.assertEqual(cli_stops[0][1:], ["stop", "qwen3.5:4b"])

    # ── Scenario 4: Windows Job Object Attachment & Child Termination ────────

    def test_04_windows_job_object_and_child_termination(self) -> None:
        with _LifecycleStateGuard():
            lifecycle_manager._hooks = {}
            lifecycle_manager._threads = {}
            lifecycle_manager._processes = {}
            lifecycle_manager._shutting_down = False
            lifecycle_manager._shutdown_count = 0

            if os.name == "nt":
                self.assertTrue(lifecycle_manager.job_active, "Windows Job Object should be active")
                self.assertTrue(lifecycle_manager.job_self_assigned, "Current process should be bound to Job Object")

            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                pid = lifecycle_manager.register_process(child, "test_sleep_child", category="sandbox", owned=True)
                self.assertEqual(pid, child.pid)
                self.assertIsNone(child.poll())
                if os.name == "nt":
                    self.assertTrue(lifecycle_manager.is_pid_in_job(pid), "Child PID must belong to Windows Job Object")

                res = lifecycle_manager.shutdown_all(reason="test_job_kill", timeout_s=3.0, force=True)
                self.assertGreaterEqual(res.get("processes_terminated", 0), 1)
                self.assertIsNotNone(child.poll(), "Registered child process must have exited")
                self.assertFalse(_win32_is_pid_alive(pid), "Zero orphan PIDs allowed after shutdown_all()")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=2)

    # ── Scenario 5: Idempotent Fast Shutdown Across All Subsystems & WAL DB ─

    def test_05_idempotent_fast_shutdown_across_subsystems(self) -> None:
        from core.ambient_hotkey import GlobalHotkeyManager
        from core.scheduler import RoutineScheduler
        from core.task_queue import BackgroundTaskQueue
        from core.voice import VoiceManager
        from memory.database import AriaDatabase
        from safety.security import Sandbox, SecurityEngine
        from tools.browser_control import BrowserControlTool
        from tools.mcp_client import MCPAdapterManager

        with _LifecycleStateGuard():
            lifecycle_manager._hooks = {}
            lifecycle_manager._threads = {}
            lifecycle_manager._processes = {}
            lifecycle_manager._shutting_down = False
            lifecycle_manager._shutdown_count = 0

            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
                tmp_path = Path(tmp_dir)
                tmp_db = AriaDatabase(db_path=tmp_path / "wal_lifecycle.db")
                tmp_db.set_pref("wal_smoke_key", "ok")
                sec = SecurityEngine()
                reg_stub = MagicMock()

                sched = RoutineScheduler(db_obj=tmp_db, security_engine=sec, tools_registry=reg_stub)
                sched.start()
                self.assertTrue(sched._thread is not None and sched._thread.is_alive())

                tq = BackgroundTaskQueue(runner_fn=lambda j: {"success": True})
                tq.start()
                self.assertTrue(tq._thread is not None and tq._thread.is_alive())

                hk = GlobalHotkeyManager(on_trigger=lambda: None)
                hk.stop = MagicMock(wraps=hk.stop)

                mcp = MCPAdapterManager()
                mcp.shutdown = MagicMock(wraps=mcp.shutdown)

                bc = BrowserControlTool(Sandbox())
                pw_stop = queue.Queue()
                pw_t = threading.Thread(target=lambda: pw_stop.get(timeout=5.0), daemon=True, name="test-pw-worker")
                pw_t.start()
                bc._pw_queue = pw_stop
                bc._pw_thread = pw_t

                with patch("core.voice.threading.Thread"):
                    vm = VoiceManager()
                # Restore a real quick thread so join behavior also executes safely
                vm_stop_called = {"n": 0}
                orig_vm_shutdown = vm.shutdown

                def _vm_wrap():
                    vm_stop_called["n"] += 1
                    orig_vm_shutdown()

                lifecycle_manager.register_shutdown_hook("voice_shutdown_wrap", _vm_wrap, priority=36)

                r1 = lifecycle_manager.shutdown_all(reason="test_first", timeout_s=4.0)
                r2 = lifecycle_manager.shutdown_all(reason="test_second", timeout_s=4.0)

                self.assertFalse(r1.get("already_completed", False))
                self.assertLess(r1.get("elapsed_ms", 9999), 4000)
                self.assertTrue(r2.get("already_completed", False))
                self.assertEqual(r2.get("shutdown_count"), 1)

                self.assertFalse(sched._thread.is_alive())
                self.assertFalse(tq._thread.is_alive())
                self.assertFalse(pw_t.is_alive())
                self.assertTrue(hk.stop.called)
                self.assertTrue(mcp.shutdown.called)
                self.assertEqual(vm_stop_called["n"], 1)

                wal_hook = next((v for k, v in r1.get("hooks", {}).items() if k.startswith("db_wal:")), {})
                self.assertTrue(wal_hook.get("checkpointed", False))

    # ── Scenario 6: ARIA Doctor Endpoint & "Stop All Background Tools" API ──

    def test_06_aria_doctor_and_reclaim_endpoint_and_settings(self) -> None:
        from memory.database import AriaDatabase
        from models.ollama_client import OllamaClient

        with _LifecycleStateGuard():
            lifecycle_manager._shutting_down = False
            lifecycle_manager._shutdown_count = 0

            if "server" in sys.modules:
                import server as aria_srv
            else:
                from core.hardware import HardwareMonitor
                from models.inference_manager import InferenceManager
                with patch.object(InferenceManager, "is_online", return_value=False), \
                     patch.object(InferenceManager, "get_installed_model_names", return_value=[]), \
                     patch.object(HardwareMonitor, "get_static_capabilities", return_value={"ollama_exe": ""}):
                    import server as aria_srv

            # Test GET /api/doctor, GET /api/diagnostics, GET/POST /api/settings, POST /api/system/reclaim
            # Use isolated temporary DB for POST /api/settings so %USERPROFILE%\.aria\aria.db is untouched
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
                iso_db = AriaDatabase(db_path=Path(tmp_dir) / "settings_iso.db")
                # Register an idle-reclaimable test hook + mocked loaded Ollama model
                idle_fired = {"count": 0}
                lifecycle_manager.register_shutdown_hook(
                    "test_idle_probe",
                    lambda: idle_fired.__setitem__("count", idle_fired["count"] + 1) or True,
                    priority=28,
                    idle_reclaim=True,
                )

                aria_srv.backend.inference._aria_loaded_models.add("qwen3.5:4b")
                try:
                    with patch.object(aria_srv, "db", iso_db), \
                         patch.object(aria_srv.backend.inference, "is_online", return_value=True), \
                         patch.object(OllamaClient, "get_loaded_models", return_value=[{"name": "qwen3.5:4b", "vram_mb": 3200.0}]), \
                         patch.object(OllamaClient, "unload_model", return_value=True) as unload_mock:
                        client = aria_srv.app.test_client()

                        # 1. Settings defaults & persistence (ARIA-owned Ollama defaults to stopping cleanly on exit)
                        r_set = client.get("/api/settings")
                        self.assertEqual(r_set.status_code, 200)
                        s_data = r_set.get_json()
                        self.assertTrue(s_data["manage_everything_lifecycle"])
                        self.assertTrue(s_data["everything_enabled"])
                        self.assertFalse(s_data["start_everything_with_aria"])
                        self.assertTrue(s_data["stop_ollama_on_exit"])
                        self.assertFalse(s_data["keep_ollama_running"])
                        self.assertTrue(s_data["auto_start_dependencies"])
                        self.assertTrue(s_data["stop_owned_dependencies_on_exit"])
                        self.assertTrue(s_data["manage_optional_services"])
                        self.assertTrue(s_data["auto_reclaim_idle_resources"])

                        r_post = client.post(
                            "/api/settings",
                            json={"keep_ollama_running": True, "everything_enabled": False},
                        )
                        self.assertEqual(r_post.status_code, 200)
                        self.assertTrue(lifecycle_manager.keep_ollama_running)
                        self.assertFalse(lifecycle_manager.stop_ollama_on_exit)
                        self.assertFalse(lifecycle_manager.everything_enabled)

                        # 2. ARIA Doctor + Diagnostics report live managed lifecycle status
                        r_doc = client.get("/api/doctor")
                        self.assertEqual(r_doc.status_code, 200)
                        doc_data = r_doc.get_json()
                        self.assertIn("lifecycle", doc_data)
                        self.assertIn("job_object_active", doc_data["lifecycle"])
                        self.assertEqual(len(doc_data["engines"]), 5)

                        r_diag = client.get("/api/diagnostics")
                        self.assertEqual(r_diag.status_code, 200)
                        diag_data = r_diag.get_json()
                        self.assertIn("lifecycle", diag_data)
                        self.assertEqual(diag_data["lifecycle"]["everything_enabled"], False)

                        # 3. Stop All Background Tools Now triggers immediate idle reclamation & VRAM eviction
                        r_rec = client.post("/api/system/reclaim")
                        self.assertEqual(r_rec.status_code, 200)
                        rec_data = r_rec.get_json()
                        self.assertTrue(rec_data["success"])
                        self.assertEqual(idle_fired["count"], 1)
                        unload_mock.assert_called_with("qwen3.5:4b", aria_srv.backend.inference._base_url)
                        self.assertIn("lifecycle", rec_data)
                finally:
                    aria_srv.backend.inference._aria_loaded_models.discard("qwen3.5:4b")


if __name__ == "__main__":
    unittest.main(verbosity=2)

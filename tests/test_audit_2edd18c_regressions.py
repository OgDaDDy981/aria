"""
Regression tests for all fixes addressing the commit `2edd18c` reliability audit:
  1. Ollama model ownership & unloading (preserving externally loaded models)
  2. Physical browser click verification (foreground HWND + click_os_cursor return check)
  3. Browser cancellation & pause propagation through movement steps and pre-click
  4. Physical cursor telemetry (movement vs arrival, zero-distance movement)
  5. Bluetooth connected vs paired-disconnected classification & verification
  6. Profile onboarding, loopback CDP instructions, cursor-mode visibility & doc cleanup
  7. Opt-in YouTube E2E gate detection
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("OLLAMA_NO_CLOUD", "1")


class TestOllamaModelOwnership(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="aria_own_"))
        from memory.database import AriaDatabase
        self.db = AriaDatabase(db_path=self._tmp / "own.db")
        self.db.set_pref("auto_adapt_profile", False)
        self.db.set_pref("auto_gpu_yield", True)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _make_mgr(self):
        from models.inference_manager import InferenceManager
        mgr = InferenceManager(base_url="http://127.0.0.1:11434")
        mgr._primary_model = "qwen3.5:4b"
        mgr._fallback_model = "qwen3.5:2b"
        return mgr

    def test_unload_idle_models_preserves_external_models(self) -> None:
        from models.ollama_client import OllamaClient

        with patch("models.inference_manager.db", self.db):
            mgr = self._make_mgr()
            try:
                mgr._aria_loaded_models = {"qwen3.5:4b"}
                loaded = [
                    {"name": "llama3:latest", "size_mb": 4500, "vram_mb": 4000},
                    {"name": "qwen3.5:4b", "size_mb": 3200, "vram_mb": 3000},
                ]
                with (
                    patch.object(mgr, "is_online", return_value=True),
                    patch.object(OllamaClient, "get_loaded_models", return_value=loaded),
                    patch.object(OllamaClient, "unload_model", return_value=True) as mock_unload,
                ):
                    unloaded = mgr.unload_idle_models()
                    self.assertEqual(unloaded, ["qwen3.5:4b"])
                    mock_unload.assert_called_once_with("qwen3.5:4b", "http://127.0.0.1:11434")
                    self.assertEqual(mgr._aria_loaded_models, set())
            finally:
                mgr.shutdown()

    def test_model_switch_and_reused_external_model_never_evict_external(self) -> None:
        from models.base_client import LLMResponse
        from models.ollama_client import OllamaClient

        with patch("models.inference_manager.db", self.db):
            mgr = self._make_mgr()
            try:
                unloaded_calls: list[str] = []

                def _fake_unload(name: str, base_url: str = "") -> bool:
                    unloaded_calls.append(name)
                    return True

                # External app already has llama3 loaded; ARIA loads qwen3.5:4b
                ps_state = [{"name": "llama3:latest", "size_mb": 4000, "vram_mb": 3500}]
                with (
                    patch.object(mgr, "ensure_ollama_running", return_value={"ready": True, "owned": False, "reused": True}),
                    patch.object(mgr, "is_online", return_value=True),
                    patch.object(mgr, "get_installed_model_names", return_value=["qwen3.5:4b", "qwen3.5:2b", "llama3:latest"]),
                    patch.object(OllamaClient, "get_loaded_models", side_effect=lambda _u: list(ps_state)),
                    patch.object(OllamaClient, "unload_model", side_effect=_fake_unload),
                ):
                    fake_resp = LLMResponse(text="ok", model="qwen3.5:4b", provider="ollama", success=True)
                    mgr._prepare_model_and_run(lambda c, cfg: fake_resp)
                    self.assertEqual(unloaded_calls, [])
                    self.assertIn("qwen3.5:4b", mgr._aria_loaded_models)
                    self.assertNotIn("llama3:latest", mgr._aria_loaded_models)

                    # Simulate Ollama now holding both external llama3 and ARIA's qwen3.5:4b; switch ARIA to qwen3.5:2b
                    ps_state.append({"name": "qwen3.5:4b", "size_mb": 3200, "vram_mb": 3000})
                    mgr._primary_model = "qwen3.5:2b"
                    fake_resp2 = LLMResponse(text="ok2", model="qwen3.5:2b", provider="ollama", success=True)
                    mgr._prepare_model_and_run(lambda c, cfg: fake_resp2)
                    self.assertEqual(unloaded_calls, ["qwen3.5:4b"])
                    self.assertEqual(mgr._aria_loaded_models, {"qwen3.5:2b"})

                    # Reusing an externally pre-loaded model ('llama3') must NOT take ownership of it
                    ps_state[:] = [{"name": "llama3:latest", "size_mb": 4000, "vram_mb": 3500}]
                    mgr._aria_loaded_models.clear()
                    mgr._primary_model = "llama3"
                    fake_resp3 = LLMResponse(text="ok3", model="llama3", provider="ollama", success=True)
                    mgr._prepare_model_and_run(lambda c, cfg: fake_resp3)
                    self.assertEqual(mgr._aria_loaded_models, set())
                    self.assertEqual(mgr.unload_idle_models(), [])
            finally:
                mgr.shutdown()

    def test_shutdown_preserves_external_models_even_when_stop_on_exit_true(self) -> None:
        from core.lifecycle import lifecycle_manager
        from models.ollama_client import OllamaClient

        with patch("models.inference_manager.db", self.db):
            mgr = self._make_mgr()
            mgr._aria_loaded_models = {"qwen3.5:4b"}
            mgr._active_model_in_session = "llama3:latest"  # reused external model must NOT be unloaded!
            unloaded_calls: list[str] = []
            prev_stop = lifecycle_manager.stop_ollama_on_exit
            prev_keep = lifecycle_manager.keep_ollama_running
            try:
                lifecycle_manager.stop_ollama_on_exit = True
                lifecycle_manager.keep_ollama_running = False
                loaded = [
                    {"name": "llama3:latest", "size_mb": 4000, "vram_mb": 3500},
                    {"name": "qwen3.5:4b", "size_mb": 3200, "vram_mb": 3000},
                ]
                with (
                    patch.object(mgr, "is_online", return_value=True),
                    patch.object(OllamaClient, "get_loaded_models", return_value=loaded),
                    patch.object(OllamaClient, "unload_model", side_effect=lambda n, u="": unloaded_calls.append(n) or True),
                    patch.object(OllamaClient, "unload_all_models", side_effect=AssertionError("Must never call unload_all_models")),
                ):
                    mgr.shutdown()
                self.assertEqual(unloaded_calls, ["qwen3.5:4b"])
            finally:
                lifecycle_manager.stop_ollama_on_exit = prev_stop
                lifecycle_manager.keep_ollama_running = prev_keep

    def test_gpu_pressure_and_mai_ui_preserve_external_models(self) -> None:
        from models.base_client import LLMResponse
        from models.ollama_client import OllamaClient

        with patch("models.inference_manager.db", self.db):
            mgr = self._make_mgr()
            try:
                ext_only = [{"name": "llama3:latest", "size_mb": 4500, "vram_mb": 4500}]
                with (
                    patch.object(mgr, "is_online", return_value=True),
                    patch.object(OllamaClient, "get_loaded_models", return_value=ext_only),
                    patch.object(OllamaClient, "unload_model", return_value=True) as mock_unload,
                ):
                    with patch("models.inference_manager._GLOBAL_LAST_INFER_TS", 0.0):
                        res = mgr.check_gpu_pressure_yield(
                            metrics={"gpu": {"available": True, "gpu_util_pct": 95, "vram_free_mb": 200}}
                        )
                    self.assertEqual(res, [])
                    mock_unload.assert_not_called()

                # MAI-UI grounding unloads ARIA's qwen3.5:4b and transient mai-ui:2b, never external llama3
                unloaded: list[str] = []
                mgr._aria_loaded_models = {"qwen3.5:4b"}
                loaded_both = [
                    {"name": "llama3:latest", "size_mb": 4000, "vram_mb": 3500},
                    {"name": "qwen3.5:4b", "size_mb": 3200, "vram_mb": 3000},
                ]
                fake_client = MagicMock()
                fake_client.model = "maternion/mai-ui:2b"
                fake_client.generate_vision.return_value = LLMResponse(
                    text='{"bbox": [10, 10, 50, 50], "reason": "btn"}',
                    model="maternion/mai-ui:2b",
                    provider="ollama",
                    success=True,
                )
                with (
                    patch.object(mgr, "ensure_ollama_running", return_value={"ready": True, "owned": False}),
                    patch.object(mgr, "resolve_mai_ui_model", return_value="maternion/mai-ui:2b"),
                    patch.object(mgr, "is_online", return_value=True),
                    patch.object(OllamaClient, "get_loaded_models", return_value=loaded_both),
                    patch.object(OllamaClient, "unload_model", side_effect=lambda n, u="": unloaded.append(n) or True),
                    patch.object(mgr, "_get_client", return_value=fake_client),
                ):
                    resp = mgr.query_mai_ui_grounding(b"\x89PNG\r\n\x1a\n", "Click btn")
                    self.assertTrue(resp.success)
                self.assertNotIn("llama3:latest", unloaded)
                self.assertIn("qwen3.5:4b", unloaded)
                self.assertIn("maternion/mai-ui:2b", unloaded)
            finally:
                mgr.shutdown()

    def test_server_reclaim_uses_owned_unload_not_unload_all(self) -> None:
        import server
        from models.ollama_client import OllamaClient

        with (
            patch.object(server.lifecycle_manager, "reclaim_idle_resources", return_value={"hooks": {}}),
            patch.object(server.backend.inference, "unload_idle_models", return_value=["qwen3.5:4b"]) as mock_owned,
            patch.object(OllamaClient, "unload_all_models", side_effect=AssertionError("Should not call unload_all_models")),
        ):
            client = server.app.test_client()
            resp = client.post("/api/system/reclaim")
            self.assertEqual(resp.status_code, 200)
            mock_owned.assert_called_once()
            self.assertEqual(resp.get_json()["ollama_unloaded"], ["qwen3.5:4b"])


class TestWinPointerTelemetryAndFocus(unittest.TestCase):
    def test_zero_distance_movement_separates_moved_from_arrived(self) -> None:
        from tools import win_pointer

        # Real Win32 code path mocked at GetCursorPos / SetCursorPos level
        with (
            patch.object(win_pointer, "_ensure_per_monitor_dpi_context"),
            patch.object(win_pointer, "get_virtual_screen_bounds", return_value=(0, 0, 1920, 1080)),
            patch.object(win_pointer, "get_os_cursor_pos", return_value=(300, 240)),
            patch.object(win_pointer, "set_os_cursor_pos", return_value=True),
            patch("tools.win_pointer.time.sleep"),
        ):
            ok, meta = win_pointer.move_os_cursor_smooth(300, 240, duration=0.14, steps=8)
            self.assertTrue(ok)
            self.assertTrue(meta["arrived"])
            self.assertTrue(meta["os_cursor_arrived"])
            self.assertTrue(meta["os_cursor_verified"])
            self.assertFalse(meta["moved"])
            self.assertFalse(meta["os_cursor_moved"])
            self.assertEqual(meta["distance_moved_px"], 0.0)

        # mock_pyautogui zero-distance path
        fake_pag = SimpleNamespace(PAUSE=0.1, position=lambda: (300, 240), moveTo=lambda x, y: None)
        with (
            patch.object(win_pointer, "get_virtual_screen_bounds", return_value=(0, 0, 1920, 1080)),
            patch("tools.win_pointer.time.sleep"),
        ):
            ok2, meta2 = win_pointer.move_os_cursor_smooth(300, 240, duration=0.14, steps=8, pyautogui_override=fake_pag)
            self.assertTrue(ok2)
            self.assertTrue(meta2["arrived"])
            self.assertFalse(meta2["moved"])
            self.assertFalse(meta2["os_cursor_moved"])
            self.assertEqual(meta2["distance_moved_px"], 0.0)

    def test_nonzero_movement_and_unknown_start_pos(self) -> None:
        from tools import win_pointer

        positions = iter([(100, 100), (300, 240)])
        with (
            patch.object(win_pointer, "_ensure_per_monitor_dpi_context"),
            patch.object(win_pointer, "get_virtual_screen_bounds", return_value=(0, 0, 1920, 1080)),
            patch.object(win_pointer, "get_os_cursor_pos", side_effect=lambda: next(positions)),
            patch.object(win_pointer, "set_os_cursor_pos", return_value=True),
            patch("tools.win_pointer.time.sleep"),
        ):
            ok, meta = win_pointer.move_os_cursor_smooth(300, 240, duration=0.14, steps=8)
            self.assertTrue(ok)
            self.assertTrue(meta["arrived"])
            self.assertTrue(meta["moved"])
            self.assertTrue(meta["os_cursor_moved"])
            self.assertGreater(meta["distance_moved_px"], 200.0)

        positions_none = iter([None, (300, 240)])
        with (
            patch.object(win_pointer, "_ensure_per_monitor_dpi_context"),
            patch.object(win_pointer, "get_virtual_screen_bounds", return_value=(0, 0, 1920, 1080)),
            patch.object(win_pointer, "get_os_cursor_pos", side_effect=lambda: next(positions_none)),
            patch.object(win_pointer, "set_os_cursor_pos", return_value=True),
            patch("tools.win_pointer.time.sleep"),
        ):
            ok_u, meta_u = win_pointer.move_os_cursor_smooth(300, 240, duration=0.14, steps=8)
            self.assertTrue(ok_u)
            self.assertTrue(meta_u["arrived"])
            self.assertFalse(meta_u["moved"])
            self.assertFalse(meta_u["os_cursor_moved"])

    def test_process_hint_matching(self) -> None:
        from tools import win_pointer

        self.assertTrue(win_pointer._process_matches_hint("msedge.exe", "browser"))
        self.assertTrue(win_pointer._process_matches_hint("chrome.exe", "browser"))
        self.assertFalse(win_pointer._process_matches_hint("notepad.exe", "browser"))
        self.assertFalse(win_pointer._process_matches_hint("code.exe", "msedge"))


class TestBrowserClickVerificationAndCancelPause(unittest.TestCase):
    def _mock_page(self) -> MagicMock:
        page = MagicMock()
        page.is_closed.return_value = False
        page.url = "https://example.com/"
        page.evaluate.return_value = {
            "screenX": 0,
            "screenY": 0,
            "outerWidth": 1280,
            "outerHeight": 800,
            "innerWidth": 1280,
            "innerHeight": 720,
            "devicePixelRatio": 1.0,
            "title": "Example Browser",
        }
        return page

    def test_browser_tool_exposes_cancel_and_pause_events_for_orchestrator(self) -> None:
        from tools.browser_control import BrowserControlTool

        bc = BrowserControlTool()
        self.assertTrue(hasattr(bc, "_cancel_event"))
        self.assertTrue(hasattr(bc, "_pause_event"))

    def test_foreground_focus_failure_blocks_blind_click(self) -> None:
        from tools.browser_control import BrowserControlTool

        bc = BrowserControlTool()
        bc._current_headless = False
        bc._current_channel = "msedge"
        page = self._mock_page()

        with (
            patch("tools.win_pointer.focus_window_by_title_substr", return_value=(False, 0)),
            patch("tools.win_pointer.move_os_cursor_smooth") as mock_move,
            patch("tools.win_pointer.click_os_cursor") as mock_click,
        ):
            meta = bc._smooth_move_and_click(
                page,
                target_xy=(120.0, 120.0),
                label="Submit",
                click=True,
                allow_physical_os=True,
                strict_physical=True,
            )
            mock_move.assert_not_called()
            mock_click.assert_not_called()
            self.assertTrue(meta["click_failed"])
            self.assertFalse(meta["focus_verified"])
            self.assertFalse(meta["os_cursor_clicked"])
            self.assertFalse(meta["clicked"])

    def test_click_os_cursor_failure_never_reports_success(self) -> None:
        from tools.browser_control import BrowserControlTool

        bc = BrowserControlTool()
        bc._current_headless = False
        bc._current_channel = "msedge"
        page = self._mock_page()

        with (
            patch("tools.win_pointer.focus_window_by_title_substr", return_value=(True, 12345)),
            patch("tools.win_pointer.verify_foreground_hwnd", return_value=True),
            patch("tools.win_pointer.move_os_cursor_smooth", return_value=(True, {"moved": True, "arrived": True, "os_cursor_moved": True, "os_cursor_verified": True})),
            patch("tools.win_pointer.click_os_cursor", return_value=False) as mock_click,
        ):
            meta = bc._smooth_move_and_click(
                page,
                target_xy=(120.0, 120.0),
                label="Submit",
                click=True,
                allow_physical_os=True,
                strict_physical=True,
            )
            mock_click.assert_called_once()
            self.assertTrue(meta["click_failed"])
            self.assertFalse(meta["clicked"])
            self.assertFalse(meta["os_cursor_clicked"])
            self.assertTrue(meta["os_cursor_moved"])

    def test_focus_lost_before_click_prevents_clicking_wrong_window(self) -> None:
        from tools.browser_control import BrowserControlTool

        bc = BrowserControlTool()
        bc._current_headless = False
        page = self._mock_page()

        with (
            patch("tools.win_pointer.focus_window_by_title_substr", side_effect=[(True, 111), (False, 111)]),
            patch("tools.win_pointer.verify_foreground_hwnd", return_value=False),
            patch("tools.win_pointer.move_os_cursor_smooth", return_value=(True, {"moved": True, "arrived": True, "os_cursor_moved": True, "os_cursor_verified": True})),
            patch("tools.win_pointer.click_os_cursor") as mock_click,
        ):
            meta = bc._smooth_move_and_click(
                page,
                target_xy=(120.0, 120.0),
                label="Submit",
                click=True,
                allow_physical_os=True,
                strict_physical=True,
            )
            mock_click.assert_not_called()
            self.assertTrue(meta["click_failed"])
            self.assertFalse(meta["focus_verified"])
            self.assertFalse(meta["os_cursor_clicked"])

    def test_cancel_during_dom_move_and_pre_click_suppresses_click(self) -> None:
        from tools.browser_control import BrowserControlTool

        bc = BrowserControlTool()
        bc._current_headless = True
        page = self._mock_page()
        cancel_ev = threading.Event()
        moves = {"n": 0}

        def _move_and_cancel(x: float, y: float) -> None:
            moves["n"] += 1
            if moves["n"] == 2:
                cancel_ev.set()

        page.mouse.move.side_effect = _move_and_cancel
        meta = bc._smooth_move_and_click(
            page,
            target_xy=(400.0, 300.0),
            label="Play",
            click=True,
            allow_physical_os=False,
            cancel_event=cancel_ev,
        )
        self.assertEqual(meta["aborted"], "cancelled")
        self.assertFalse(meta["clicked"])
        page.mouse.click.assert_not_called()

        # Cancel set right after physical cursor arrival must suppress click_os_cursor
        cancel_ev2 = threading.Event()
        with (
            patch("tools.win_pointer.focus_window_by_title_substr", return_value=(True, 222)),
            patch("tools.win_pointer.verify_foreground_hwnd", return_value=True),
            patch(
                "tools.win_pointer.move_os_cursor_smooth",
                side_effect=lambda *a, **kw: (cancel_ev2.set(), (True, {"moved": True, "arrived": True, "os_cursor_moved": True}))[1],
            ),
            patch("tools.win_pointer.click_os_cursor") as mock_click,
        ):
            meta2 = bc._smooth_move_and_click(
                page,
                target_xy=(200.0, 200.0),
                label="Buy",
                click=True,
                allow_physical_os=True,
                strict_physical=True,
                cancel_event=cancel_ev2,
            )
            mock_click.assert_not_called()
            self.assertEqual(meta2["aborted"], "cancelled")
            self.assertFalse(meta2["os_cursor_clicked"])

    def test_pause_blocks_until_resumed_or_cancelled(self) -> None:
        from tools.browser_control import BrowserControlTool

        bc = BrowserControlTool()
        page = self._mock_page()
        cancel_ev = threading.Event()
        pause_ev = threading.Event()
        pause_ev.set()

        def _cancel_later() -> None:
            time.sleep(0.1)
            cancel_ev.set()

        t = threading.Thread(target=_cancel_later, daemon=True)
        t.start()
        t0 = time.monotonic()
        meta = bc._smooth_move_and_click(
            page,
            target_xy=(180.0, 180.0),
            label="Go",
            click=True,
            allow_physical_os=False,
            cancel_event=cancel_ev,
            pause_event=pause_ev,
        )
        t.join(timeout=1.0)
        self.assertGreaterEqual(time.monotonic() - t0, 0.08)
        self.assertEqual(meta["aborted"], "cancelled")
        page.mouse.click.assert_not_called()


class TestBluetoothAndDocsAndYouTubeGate(unittest.TestCase):
    def test_bluetooth_distinguishes_connected_vs_paired_disconnected(self) -> None:
        from tools.desktop_automation import DesktopAutomationTool
        from tools.windows_system import list_bluetooth_devices, verify_bluetooth_connection

        fake_stdout = json.dumps([
            {"Status": "OK", "Present": True, "Connected": True, "FriendlyName": "Realtek Bluetooth Adapter", "InstanceId": "USB\\1"},
            {"Status": "OK", "Present": True, "Connected": True, "FriendlyName": "Keyboard K480", "InstanceId": "BTH\\1"},
            {"Status": "OK", "Present": True, "Connected": False, "FriendlyName": "WH-CH520", "InstanceId": "BTH\\2"},
            {"Status": "OK", "Present": True, "Connected": False, "FriendlyName": "Generic Attribute Profile", "InstanceId": "BTH\\3"},
        ])
        mock_proc = SimpleNamespace(returncode=0, stdout=fake_stdout, stderr="")
        with patch("tools.windows_system.os.name", "nt"), patch("tools.windows_system.subprocess.run", return_value=mock_proc):
            res = list_bluetooth_devices()
            self.assertTrue(res["success"])
            self.assertEqual(len(res["adapters"]), 1)
            self.assertEqual(len(res["connected_devices"]), 1)
            self.assertEqual(res["connected_devices"][0]["name"], "Keyboard K480")
            self.assertEqual(res["count"], 2)
            self.assertFalse(res["live_scan_performed"])
            self.assertEqual(res["pairing_uri"], "ms-settings:bluetooth")

            v_conn = verify_bluetooth_connection("K480")
            self.assertTrue(v_conn["connected"])
            self.assertEqual(v_conn["connection_state"], "connected")

            v_disc = verify_bluetooth_connection("WH-CH520")
            self.assertTrue(v_disc["paired"])
            self.assertFalse(v_disc["connected"])
            self.assertEqual(v_disc["connection_state"], "paired_disconnected")

            v_none = verify_bluetooth_connection("AirPods")
            self.assertFalse(v_none["paired"])
            self.assertEqual(v_none["connection_state"], "not_paired")

            da = DesktopAutomationTool()
            r_list = da._list_bluetooth_devices({})
            self.assertTrue(r_list.success)
            self.assertIn("Connected (paired) devices: Keyboard K480", r_list.output)
            self.assertIn("Paired (disconnected) devices: WH-CH520", r_list.output)
            self.assertIn("Nearby unpaired devices", r_list.output)

    def test_status_exposes_control_mode_and_ui_docs_updated(self) -> None:
        import server

        client = server.app.test_client()
        st = client.get("/api/status").get_json()
        self.assertIn("control_mode", st)

        bc_src = (ROOT / "tools" / "browser_control.py").read_text(encoding="utf-8")
        self.assertNotIn("agent-browser", bc_src)

        html_src = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Isolated Virtual Cursor (Default)", html_src)
        self.assertIn("Shared Physical Mouse", html_src)
        self.assertIn("remote-debugging-address=127.0.0.1", html_src)

        js_src = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("Browser &amp; Pointer Isolation", js_src)
        self.assertIn("is-physical", js_src)

    def test_youtube_live_gate_detection(self) -> None:
        from tests.test_youtube_live_e2e import _detect_youtube_gate

        self.assertTrue(_detect_youtube_gate({"url": "https://www.google.com/sorry/index"}))
        self.assertTrue(_detect_youtube_gate({"visible_text": "This video is unavailable"}))
        self.assertTrue(_detect_youtube_gate({"visible_text": "Sign in to confirm you're not a bot"}))
        self.assertEqual(_detect_youtube_gate({"url": "https://www.youtube.com/watch?v=abc", "title": "Big Buck Bunny"}), "")


if __name__ == "__main__":
    unittest.main()

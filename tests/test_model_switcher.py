"""Unit & Playwright E2E tests for manual local model switching (2B / 4B / 9B)."""

from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import make_server

from memory.database import AriaDatabase
from models.inference_manager import InferenceManager
import server


_FAKE_MODELS = [
    {"name": "qwen3.5:9b-text", "size_gb": 4.81, "parameter_size": "9B", "quantization": "IQ4_XS"},
    {"name": "maternion/mai-ui:2b", "size_gb": 2.45, "parameter_size": "2B", "quantization": "Q4_K_M"},
    {"name": "qwen3.5:4b", "size_gb": 3.10, "parameter_size": "4B", "quantization": "Q4_K_M"},
    {"name": "qwen3.5:2b", "size_gb": 2.50, "parameter_size": "2B", "quantization": "Q4_K_M"},
]


class ModelSwitcherBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="aria_msw_"))
        self.db = AriaDatabase(db_path=self._tmp / "msw.db")

    def tearDown(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_set_preferred_resets_session_ctx_and_reports_change(self) -> None:
        with patch("models.inference_manager.db", self.db):
            mgr = InferenceManager()
            try:
                mgr._primary_model = "qwen3.5:4b"
                mgr._session_ctx = 8192
                mgr._last_prefix_hash = "abc123"

                self.assertFalse(mgr.set_preferred("ollama", "qwen3.5:4b"))
                self.assertEqual(mgr._session_ctx, 8192)

                self.assertTrue(mgr.set_preferred("ollama", "qwen3.5:9b-text"))
                self.assertEqual(mgr._primary_model, "qwen3.5:9b-text")
                self.assertIsNone(mgr._session_ctx)
                self.assertEqual(mgr._last_prefix_hash, "")
                self.assertEqual(self.db.get_pref("model"), "qwen3.5:9b-text")
            finally:
                mgr.shutdown()

    def test_api_models_and_status_expose_effective_model_and_unload_on_switch(self) -> None:
        orig_model = server.backend.inference._primary_model
        orig_prof = server.backend.inference._profile_name
        orig_adapt = server.backend.inference._auto_adapt
        try:
            with (
                patch.object(server, "db", self.db),
                patch("models.inference_manager.db", self.db),
                patch.object(server.backend.inference, "get_installed_models_detailed", return_value=_FAKE_MODELS),
                patch.object(server.backend.inference, "is_online", return_value=True),
                patch.object(server.backend.inference, "get_loaded_models", return_value=[]),
                patch.object(server.backend.inference, "unload_idle_models", return_value=[]) as mock_unload,
            ):
                server.backend.inference._primary_model = "qwen3.5:4b"
                server.backend.inference._profile_name = "balanced"
                server.backend.inference._auto_adapt = False

                client = server.app.test_client()
                r_upd = client.post("/api/settings", json={"model": "qwen3.5:9b-text"})
                self.assertEqual(r_upd.status_code, 200)
                self.assertEqual(server.backend.inference._primary_model, "qwen3.5:9b-text")

                st = client.get("/api/status").get_json()
                self.assertEqual(st["current_model"], "qwen3.5:9b-text")
                self.assertEqual(st["effective_model"], "qwen3.5:9b-text")

                md = client.get("/api/models").get_json()
                self.assertEqual(md["active_model"], "qwen3.5:9b-text")
                self.assertEqual(md["effective_model"], "qwen3.5:9b-text")
                self.assertEqual(len(md["models_detailed"]), 4)

                # In Eco mode, effective_model reflects the 2B fallback honestly
                client.post("/api/settings", json={"performance_profile": "eco"})
                st_eco = client.get("/api/status").get_json()
                self.assertEqual(st_eco["current_model"], "qwen3.5:9b-text")
                self.assertEqual(st_eco["effective_model"], "qwen3.5:2b")

                # Allow background unload thread a moment to fire
                import time
                time.sleep(0.1)
                self.assertTrue(mock_unload.called)
        finally:
            server.backend.inference._primary_model = orig_model
            server.backend.inference._profile_name = orig_prof
            server.backend.inference._auto_adapt = orig_adapt


class ModelSwitcherPlaywrightTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="aria_msw_pw_"))
        self.db = AriaDatabase(db_path=self._tmp / "msw_pw.db")
        self.db.set_pref("onboarding_completed", True)
        self.db.set_pref("model", "qwen3.5:4b")
        self.db.set_pref("performance_profile", "balanced")
        self.db.set_pref("auto_adapt_profile", False)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_popover_settings_and_palette_model_switching(self) -> None:
        from playwright.sync_api import sync_playwright

        shots_dir = Path(r"C:\Users\SHASHANK\.gemini\antigravity\brain\08fb6a67-d84b-4900-a73c-bbd30f235707\scratch")
        shots_dir.mkdir(parents=True, exist_ok=True)
        console_errors: list[str] = []
        page_errors: list[str] = []

        orig_model = server.backend.inference._primary_model
        orig_prof = server.backend.inference._profile_name
        orig_adapt = server.backend.inference._auto_adapt
        server.backend.inference._primary_model = "qwen3.5:4b"
        server.backend.inference._profile_name = "balanced"
        server.backend.inference._auto_adapt = False

        try:
            with (
                patch.object(server, "db", self.db),
                patch("models.inference_manager.db", self.db),
                patch.object(server.backend.inference, "get_installed_models_detailed", return_value=_FAKE_MODELS),
                patch.object(server.backend.inference, "is_online", return_value=True),
                patch.object(server.backend.inference, "get_loaded_models", return_value=[]),
                patch.object(server.backend.inference, "unload_idle_models", return_value=[]),
            ):
                srv = make_server("127.0.0.1", 0, server.app, threaded=True)
                port = srv.server_address[1]
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                base_url = f"http://127.0.0.1:{port}/"
                try:
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(channel="msedge", headless=True)
                        page = browser.new_page(viewport={"width": 1280, "height": 800})
                        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                        page.on("pageerror", lambda e: page_errors.append(str(e)))
                        page.goto(base_url, wait_until="domcontentloaded")
                        page.wait_for_function("() => document.querySelector('#status-model')?.textContent === 'qwen3.5:4b'")

                        # 1. Open status pill popover & confirm quick pills are ordered 2B, 4B, 9B
                        page.click("#pill-status")
                        page.wait_for_selector("#hardware-popover:not(.hidden)")
                        pill_labels = page.locator("#popover-model-pills .pop-model-btn").all_inner_texts()
                        self.assertEqual(pill_labels, ["2B", "4B", "9B"])

                        # 2. Switch to 9B with one click
                        page.locator("#popover-model-pills .pop-model-btn", has_text="9B").click()
                        page.wait_for_function("() => document.querySelector('#status-model')?.textContent === 'qwen3.5:9b-text'")
                        self.assertEqual(self.db.get_pref("model"), "qwen3.5:9b-text")
                        self.assertIn("Text-only", page.inner_text("#popover-model-note"))
                        page.screenshot(path=str(shots_dir / "popover_model_switcher.png"))

                        # 3. Switching to Eco warns honestly about 2B fallback
                        page.locator(".prof-btn[data-prof='eco']").click()
                        page.wait_for_function("() => (document.querySelector('#popover-model-note')?.textContent || '').includes('fallback')")
                        page.locator(".prof-btn[data-prof='balanced']").click()
                        page.wait_for_timeout(150)

                        # 4. Click Manage… -> Settings -> Local AI Models -> click Use on qwen3.5:4b
                        page.click("#btn-quick-models")
                        page.wait_for_selector("#sec-models.active")
                        page.wait_for_selector("#installed-models-table .use-model")
                        page.wait_for_timeout(350)
                        page.screenshot(path=str(shots_dir / "settings_models_use.png"))

                        page.locator("#installed-models-table .data-row", has_text="qwen3.5:4b").locator(".use-model").click()
                        page.wait_for_function("() => document.querySelector('#status-model')?.textContent === 'qwen3.5:4b'")
                        self.assertEqual(self.db.get_pref("model"), "qwen3.5:4b")

                        # 5. Switch back to 9B via Ctrl+K Command Palette
                        page.keyboard.press("Control+k")
                        page.wait_for_selector("#modal-palette:not(.hidden)")
                        page.fill("#palette-input", "9b")
                        page.wait_for_selector("#palette-results .palette-item:has-text('qwen3.5:9b-text')")
                        page.locator("#palette-results .palette-item", has_text="qwen3.5:9b-text").click()
                        page.wait_for_function("() => document.querySelector('#status-model')?.textContent === 'qwen3.5:9b-text'")
                        self.assertEqual(self.db.get_pref("model"), "qwen3.5:9b-text")

                        browser.close()
                finally:
                    srv.shutdown()
        finally:
            server.backend.inference._primary_model = orig_model
            server.backend.inference._profile_name = orig_prof
            server.backend.inference._auto_adapt = orig_adapt

        self.assertEqual(page_errors, [], f"Page errors: {page_errors}")
        self.assertEqual(console_errors, [], f"Console errors: {console_errors}")


if __name__ == "__main__":
    unittest.main()

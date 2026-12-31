"""Regression & E2E tests for navigation, empty-chat deduplication, sidebar fixes, and new features."""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import make_server

from memory.database import AriaDatabase
import server


class EmptyChatAndExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="aria_ux_fix_"))
        self.db = AriaDatabase(db_path=self._tmp / "aria_test.db")

    def tearDown(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_post_conversations_reuses_empty_chat_and_preserves_drafts(self) -> None:
        with patch.object(server, "db", self.db):
            client = server.app.test_client()

            r1 = client.post("/api/conversations", json={"title": "New Chat"})
            self.assertEqual(r1.status_code, 200)
            j1 = r1.get_json()
            self.assertFalse(j1["reused"])
            c1 = j1["conversation"]["id"]

            # Clicking New Conversation again MUST reuse the existing empty chat
            r2 = client.post("/api/conversations", json={"title": "New Chat"})
            self.assertEqual(r2.status_code, 200)
            j2 = r2.get_json()
            self.assertTrue(j2["reused"])
            self.assertEqual(j2["conversation"]["id"], c1)

            # Adding an unsaved draft protects the conversation from being reused
            self.db.update_conversation(c1, draft_text="my important draft", bump_activity=False)
            r3 = client.post("/api/conversations", json={"title": "New Chat"})
            j3 = r3.get_json()
            self.assertFalse(j3["reused"])
            self.assertNotEqual(j3["conversation"]["id"], c1)
            c2 = j3["conversation"]["id"]

            # Calling /api/reset also reuses c2 instead of creating a third empty chat
            rr = client.post("/api/reset")
            jr = rr.get_json()
            self.assertTrue(jr["reused"])
            self.assertEqual(jr["conversation"]["id"], c2)

            # Explicit force_new=True still creates a distinct chat when requested
            r4 = client.post("/api/conversations", json={"title": "New Chat", "force_new": True})
            self.assertFalse(r4.get_json()["reused"])
            c3 = r4.get_json()["conversation"]["id"]

            # Creating a custom-titled conversation is never collapsed into empty 'New Chat'
            rc = client.post("/api/conversations", json={"title": "Quantum Notes"})
            self.assertFalse(rc.get_json()["reused"])
            c_custom = rc.get_json()["conversation"]["id"]

            # Verify cleanup_empty removes ONLY extra draftless empty 'New Chat' rows (keeps c2, preserves c1 draft + c_custom)
            rclean = client.post("/api/conversations/cleanup_empty", json={"keep_conv_id": c2, "keep_one": True})
            jclean = rclean.get_json()
            self.assertTrue(jclean["success"])
            self.assertEqual(jclean["removed_count"], 1)
            self.assertEqual(jclean["removed_ids"], [c3])
            remaining_ids = {c["id"] for c in self.db.list_conversations(limit=20)}
            self.assertIn(c1, remaining_ids)
            self.assertIn(c2, remaining_ids)
            self.assertIn(c_custom, remaining_ids)
            self.assertNotIn(c3, remaining_ids)

    def test_conversation_export_markdown_and_json(self) -> None:
        conv = self.db.create_conversation("Fourier Basics")
        self.db.add_message("user", "What is a Fourier series?", conversation_id=conv["id"])
        self.db.add_message("assistant", "A decomposition into sines and cosines.", conversation_id=conv["id"])
        with patch.object(server, "db", self.db):
            client = server.app.test_client()
            rmd = client.get(f"/api/conversations/{conv['id']}/export?format=md")
            self.assertEqual(rmd.status_code, 200)
            self.assertIn("attachment;", rmd.headers.get("Content-Disposition", ""))
            body_md = rmd.get_data(as_text=True)
            self.assertIn("# Fourier Basics", body_md)
            self.assertIn("## You", body_md)
            self.assertIn("## ARIA", body_md)

            rjs = client.get(f"/api/conversations/{conv['id']}/export?format=json")
            self.assertEqual(rjs.status_code, 200)
            parsed = json.loads(rjs.get_data(as_text=True))
            self.assertEqual(parsed["title"], "Fourier Basics")
            self.assertEqual(len(parsed["messages"]), 2)

            r404 = client.get("/api/conversations/nonexistent-id/export?format=md")
            self.assertEqual(r404.status_code, 404)

    def test_list_conversations_flags_empty_reusable(self) -> None:
        c_empty = self.db.create_conversation("New Chat")
        c_msg = self.db.create_conversation("New Chat")
        self.db.add_message("user", "Hello", conversation_id=c_msg["id"])
        c_pin = self.db.create_conversation("New Chat")
        self.db.update_conversation(c_pin["id"], pinned=True, bump_activity=False)
        rows = {c["id"]: c for c in self.db.list_conversations(limit=20)}
        self.assertTrue(rows[c_empty["id"]]["is_empty_reusable"])
        self.assertFalse(rows[c_msg["id"]]["is_empty_reusable"])
        self.assertFalse(rows[c_pin["id"]]["is_empty_reusable"])


class NavigationAndFeaturesPlaywrightTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="aria_ux_pw_"))
        self.db = AriaDatabase(db_path=self._tmp / "aria_pw.db")
        self.db.set_pref("onboarding_completed", True)
        # Seed 3 duplicate empty New Chat rows + 1 real chat + 1 project + 1 workflow
        self.proj = self.db.create_project("Research", description="Notes & papers")
        self.real_conv = self.db.create_conversation("Neural Networks Intro", project_id=self.proj["id"])
        self.db.add_message("user", "Explain backpropagation briefly.", conversation_id=self.real_conv["id"])
        self.db.add_message("assistant", "Backpropagation computes gradients via the chain rule.", conversation_id=self.real_conv["id"])
        self.e1 = self.db.create_conversation("New Chat")
        self.e2 = self.db.create_conversation("New Chat")
        self.e3 = self.db.create_conversation("New Chat")
        self.wf = self.db.save_workflow("Morning Summary", "Summarize tasks", "List pending tasks")

    def tearDown(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_navigation_back_buttons_empty_cleanup_and_new_features(self) -> None:
        from playwright.sync_api import sync_playwright

        shots_dir = Path(r"C:\Users\SHASHANK\.gemini\antigravity\brain\08fb6a67-d84b-4900-a73c-bbd30f235707\scratch")
        shots_dir.mkdir(parents=True, exist_ok=True)
        console_errors: list[str] = []
        page_errors: list[str] = []

        with patch.object(server, "db", self.db):
            srv = make_server("127.0.0.1", 0, server.app, threaded=True)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base_url = f"http://127.0.0.1:{port}/"
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="msedge", headless=True)
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e: page_errors.append(str(e)))
                    page.goto(base_url, wait_until="domcontentloaded")
                    page.wait_for_selector("#tasks-history-list .rail-item")

                    # 1. Verify active conversation highlighting + project badge box width (not 6px dot!)
                    page.locator("#tasks-history-list .open-conv", has_text="Neural Networks Intro").click()
                    page.wait_for_timeout(150)
                    active_cls = page.locator("#tasks-history-list .rail-item", has_text="Neural Networks Intro").get_attribute("class")
                    self.assertIn("active", active_cls)
                    proj_box = page.locator("#tasks-history-list .conv-proj-dot").first.bounding_box()
                    self.assertIsNotNone(proj_box)
                    self.assertGreater(proj_box["width"], 25, "Project badge should fit text, not collapse to 6px dot")

                    # 2. Verify duplicate empty New Chat cleanup button appears and works
                    page.wait_for_selector("#btn-clean-empty-convs:not(.hidden)")
                    self.assertIn("Clean (2)", page.inner_text("#btn-clean-empty-convs"))
                    page.screenshot(path=str(shots_dir / "home_before_clean.png"))

                    page.click("#btn-clean-empty-convs")
                    page.wait_for_selector("#modal-confirm:not(.hidden)")
                    page.click("#btn-confirm-ok")
                    page.wait_for_timeout(300)
                    self.assertTrue("hidden" in (page.locator("#btn-clean-empty-convs").get_attribute("class") or ""))

                    # 3. Clicking New Conversation twice must NOT create duplicate empty chats
                    page.click("#btn-new-session")
                    page.wait_for_timeout(200)
                    count_after_first = page.locator("#tasks-history-list .rail-item", has_text="New Chat").count()
                    page.click("#btn-new-session")
                    page.wait_for_timeout(200)
                    count_after_second = page.locator("#tasks-history-list .rail-item", has_text="New Chat").count()
                    self.assertEqual(count_after_first, 1)
                    self.assertEqual(count_after_second, 1)
                    page.screenshot(path=str(shots_dir / "home_after_clean.png"))

                    # 4. Settings Back to Home + Brand Logo + Esc + Sidebar Toggle + Search
                    page.click(".nav-tab[data-view='settings']")
                    page.wait_for_selector("#view-settings.active")
                    page.wait_for_selector("#btn-settings-back-home:visible")
                    page.wait_for_timeout(420)
                    page.screenshot(path=str(shots_dir / "settings_with_back.png"))

                    # Toggle Settings sidebar via top-left button (was dead before!)
                    page.click("#btn-toggle-nav")
                    self.assertIn("settings-nav-collapsed", page.locator("#settings-layout").get_attribute("class") or "")
                    page.click("#btn-toggle-nav")
                    self.assertNotIn("settings-nav-collapsed", page.locator("#settings-layout").get_attribute("class") or "")

                    # Search settings live
                    page.fill("#settings-search", "backup")
                    page.wait_for_timeout(100)
                    self.assertIn("active", page.locator("#sec-data").get_attribute("class") or "")
                    page.fill("#settings-search", "")
                    page.click(".subnav-btn[data-sec='sec-shortcuts']")
                    page.wait_for_selector("#sec-shortcuts.active")
                    self.assertIn("Ctrl + K", page.inner_text("#sec-shortcuts"))

                    # Back to Home button works!
                    page.click("#btn-settings-back-home")
                    page.wait_for_selector("#view-command.active")

                    # Brand Logo click returns home from Artifacts
                    page.click(".nav-tab[data-view='artifacts']")
                    page.wait_for_selector("#view-artifacts.active")
                    page.click("#btn-brand-home")
                    page.wait_for_selector("#view-command.active")

                    # Back to Home button works from Artifacts
                    page.click(".nav-tab[data-view='artifacts']")
                    page.wait_for_selector("#view-artifacts.active")
                    page.click("#btn-artifacts-back-home")
                    page.wait_for_selector("#view-command.active")

                    # Escape returns home from Library + Schedules CRUD works!
                    page.click(".nav-tab[data-view='memory']")
                    page.wait_for_selector("#view-memory.active")
                    page.click(".lib-tab[data-lib='schedules']")
                    page.wait_for_selector("#lib-panel-schedules.active")
                    page.wait_for_timeout(200)
                    page.select_option("#sched-workflow-select", self.wf["id"])
                    page.fill("#sched-name-input", "Daily Digest")
                    page.click("#form-add-schedule button[type='submit']")
                    page.wait_for_selector("#schedules-list .todo-row:has-text('Daily Digest')", timeout=4000)
                    page.screenshot(path=str(shots_dir / "library_schedules.png"))

                    page.keyboard.press("Escape")
                    page.wait_for_selector("#view-command.active")

                    # Verify clickable TTS pill toggles state
                    self.assertEqual(page.inner_text("#tts-pill-status"), "TTS Off")
                    page.click("#tts-pill-status")
                    page.wait_for_timeout(150)
                    self.assertEqual(page.inner_text("#tts-pill-status"), "TTS On")
                    page.click("#tts-pill-status")
                    page.wait_for_timeout(150)
                    self.assertEqual(page.inner_text("#tts-pill-status"), "TTS Off")

                    # Check light theme (ivory) on Settings
                    page.click("#btn-theme")
                    page.click(".nav-tab[data-view='settings']")
                    page.wait_for_selector("#view-settings.active")
                    page.wait_for_timeout(420)
                    page.screenshot(path=str(shots_dir / "settings_ivory.png"))
                    page.click("#btn-theme")

                    # Check mobile viewport auto-collapses drawer & has zero horizontal overflow
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.wait_for_timeout(420)
                    overflow_settings = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")
                    self.assertFalse(overflow_settings, "Horizontal overflow on Settings mobile 390px")
                    page.screenshot(path=str(shots_dir / "settings_mobile.png"))
                    page.click("#btn-settings-back-home")
                    page.wait_for_selector("#view-command.active")
                    page.wait_for_timeout(300)
                    overflow_home = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")
                    self.assertFalse(overflow_home, "Horizontal overflow on Home mobile 390px")
                    page.screenshot(path=str(shots_dir / "home_mobile.png"))

                    browser.close()
            finally:
                srv.shutdown()

        self.assertEqual(page_errors, [], f"Page errors: {page_errors}")
        self.assertEqual(console_errors, [], f"Console errors: {console_errors}")


if __name__ == "__main__":
    unittest.main()

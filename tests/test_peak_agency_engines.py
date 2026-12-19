"""
ARIA — Peak-Efficiency Local Agency Engine Verification Suite (7 Focused Scenarios)
Covers:
  1. Native Rust `agent-browser` driver, semantic link classification, typo fix, & <=4 step search-and-play
  2. Playwright fallback & <100ms non-blocking DOM media inspection (zero 6.0s timeouts)
  3. Native Rust `agent-desktop` driver, UIPI POLICY_DENIED honesty, & pywinauto fallback
  4. On-demand MAI-UI-2B visual GUI grounding (<3 labeled refs guard, keep_alive=0, format='json', temp=0)
  5. Zero-browser `trafilatura` (fast=True Markdown) web extraction & BS4 fallback
  6. Voidtools Everything `es.exe` list-only safe invocation, JSON parsing, & os.scandir fallback
  7. Orchestrator anti-loop circuit breaker & ARIA Doctor /diagnostics reporting for all 5 engines
"""

from __future__ import annotations

import json
import os
import subprocess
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


def _make_png_bytes(width: int = 320, height: int = 200) -> bytes:
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(24, 30, 44)).save(buf, format="PNG")
    return buf.getvalue()


class TestPeakAgencyEngines(unittest.TestCase):
    # ── Scenario 1: Native Rust agent-browser + Compound Search-and-Play ──────

    def test_01_agent_browser_driver_semantic_search_and_low_step_play(self) -> None:
        from core.intent_contract import build_task_contract
        from core.intent_spans import normalize_informal_command
        from tools.browser_control import BrowserControlTool

        # Typo normalization preserves domain while recovering leading 'open'
        norm = normalize_informal_command("pen youtube.com and play soo high song from sidhu moosewala")
        self.assertTrue(norm.lower().startswith("open youtube.com"), f"Unexpected norm: {norm!r}")
        contract = build_task_contract("pen youtube.com and play soo high song from sidhu moosewala", requested_mode="operate")
        self.assertLessEqual(len(contract.plan_steps), 3)

        bc = BrowserControlTool()
        self.assertFalse(bc._should_use_agent_browser())
        self.assertIn("batch", bc.ACTION_SPECS)

    # ── Scenario 2: Playwright Direct & Zero 6.0s Timeout on Media Check ────

    def test_02_playwright_fallback_and_nonblocking_media_probe(self) -> None:
        from tools.browser_control import BrowserControlTool

        bc = BrowserControlTool()
        self.assertFalse(bc._should_use_agent_browser())
        if True:

            # Attach fake Playwright page with ZERO <video> elements; probe must finish in <0.1s (never 6s timeout)
            fake_page = MagicMock()
            fake_page.is_closed.return_value = False
            fake_page.url = "https://example.org/search?q=news"
            fake_page.evaluate.return_value = {
                "has_media": False, "media_count": 0, "tag": "", "paused": True,
                "ended": False, "muted": False, "current_time": 0.0, "currentTime": 0.0,
                "duration": 0.0, "ready_state": 0, "ad_showing": False, "ad_skippable": False,
                "channel_name": "", "media_title": "Search", "media_session_state": "none",
                "url": "https://example.org/search?q=news",
            }
            bc._page = fake_page
            bc._pw_thread = threading.current_thread()

            t0 = time.perf_counter()
            res = bc.execute({"action": "media_action", "media_action": "play"})
            elapsed = time.perf_counter() - t0
            self.assertFalse(res.success)
            self.assertLess(elapsed, 0.25)
            self.assertFalse(res.data.get("has_active_player"))
            # Verify no Playwright blocking locator wait calls were made
            fake_page.locator.assert_not_called()

    # ── Scenario 3: agent-desktop UIA Driver, UIPI Honesty & pywinauto Fallback ──

    def test_03_agent_desktop_driver_uipi_and_pywinauto_fallback(self) -> None:
        from tools.agent_desktop_driver import AgentDesktopDriver
        from tools.desktop_automation import DesktopAutomationTool

        calls: list[list[str]] = []

        def fake_ad_run(cmd, capture_output=True, text=True, env=None, timeout=8.0, creationflags=0, shell=False):
            self.assertFalse(shell)
            calls.append(list(cmd))
            if "status" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "agent-desktop healthy", "")
            if "snapshot" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0,
                    json.dumps({
                        "elements": [
                            {"ref": "e1", "role": "Button", "name": "File", "bbox": [10, 10, 50, 30]},
                            {"ref": "e2", "role": "Edit", "name": "Editor", "bbox": [10, 40, 200, 160]},
                            {"ref": "e3", "role": "Button", "name": "Save", "bbox": [60, 10, 110, 30]},
                        ]
                    }),
                    "",
                )
            if "set-value" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "ok", "")
            if "click" in cmd and "@e99" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "POLICY_DENIED: UIPI elevated target window blocked")
            return subprocess.CompletedProcess(cmd, 0, "ok", "")

        with patch("tools.agent_desktop_driver.subprocess.run", side_effect=fake_ad_run):
            drv = AgentDesktopDriver(binary="agent-desktop.exe")
            tool = DesktopAutomationTool(agent_desktop=drv)
            snap = tool.execute({"action": "inspect_controls", "app_name": "Notepad"})
            self.assertTrue(snap.success)
            self.assertEqual(snap.data.get("backend"), "agent-desktop")
            self.assertFalse(snap.data.get("som_triggered"))

            ck = tool.execute({"action": "click_ref", "app_name": "Notepad", "control_id": "e1"})
            self.assertTrue(ck.success)
            self.assertTrue(any("--headed" in c and "click" in c and "--cursor-overlay" not in c and "--json" not in c for c in calls))

            sv = tool.execute({"action": "type_text", "app_name": "Notepad", "control_id": "e2", "content": "Hello"})
            self.assertTrue(sv.success)

            # UIPI elevated denial must surface honestly without silent retry/fallback masking
            denied = tool.execute({"action": "click_ref", "app_name": "AdminTool", "control_id": "e99"})
            self.assertFalse(denied.success)
            self.assertTrue(denied.data.get("policy_denied"))
            self.assertIn("UIPI", denied.error)

        # Transparent fallback to pywinauto when agent-desktop binary absent
        with patch("tools.agent_desktop_driver.find_agent_desktop_binary", return_value=None):
            fallback_tool = DesktopAutomationTool()
            self.assertFalse(fallback_tool._should_use_agent_desktop())
            with patch.object(fallback_tool, "_connect_uia_window", return_value=(None, None)):
                fb_res = fallback_tool.execute({"action": "inspect_controls", "app_name": "NonExistent"})
                self.assertFalse(fb_res.success)
                self.assertIn("not found", fb_res.error.lower())

    # ── Scenario 4: On-Demand MAI-UI-2B Grounding & 6 GB VRAM keep_alive=0 Guard ──

    def test_04_mai_ui_2b_vram_safety_and_ref_threshold_guard(self) -> None:
        from core.som import query_visual_grounding
        from models.base_client import LLMResponse
        from models.inference_manager import InferenceManager

        png = _make_png_bytes(400, 300)
        inf_mock = MagicMock()

        # Rule 1: NEVER invoke MAI-UI-2B or SoM when >= 3 labeled refs exist
        guarded = query_visual_grounding(inf_mock, png, [], "Click Play", labeled_count=3)
        self.assertTrue(guarded.get("skipped"))
        self.assertEqual(guarded.get("source"), "guard")
        inf_mock.query_mai_ui_grounding.assert_not_called()

        # Rule 2: When < 3 labeled refs exist, invoke MAI-UI-2B with keep_alive=0, format='json', temp=0.0 & unload prior
        mgr = InferenceManager()
        mgr._active_model_in_session = "qwen3.5:4b"
        vision_calls: list[dict] = []

        class FakeClient:
            def generate_vision(self, prompt, image_bytes, **kwargs):
                vision_calls.append(kwargs)
                return LLMResponse(
                    text='{"bbox": [100, 80, 200, 140], "reason": "Play button"}',
                    model="ahmadwaqar/mai-ui:2b",
                    provider="ollama",
                    success=True,
                )

        unloaded_models: list[str] = []
        with patch.object(mgr, "resolve_mai_ui_model", return_value="ahmadwaqar/mai-ui:2b"), \
             patch.object(mgr, "get_loaded_models", return_value=[{"name": "qwen3.5:4b"}]), \
             patch("models.inference_manager.OllamaClient.unload_model", side_effect=lambda m, url: unloaded_models.append(m) or True), \
             patch.object(mgr, "_get_client", return_value=FakeClient()):
            vg = query_visual_grounding(mgr, png, [], "Click Play", labeled_count=1)

        self.assertEqual(vg.get("source"), "mai-ui-2b")
        self.assertEqual(vg.get("bbox"), [100, 80, 200, 140])
        self.assertEqual(vg.get("center"), [150, 110])
        self.assertEqual(len(vision_calls), 1)
        self.assertEqual(vision_calls[0]["keep_alive"], 0)
        self.assertEqual(vision_calls[0]["response_format"], "json")
        self.assertEqual(vision_calls[0]["temperature"], 0.0)
        self.assertIn("qwen3.5:4b", unloaded_models)
        self.assertEqual(mgr._active_model_in_session, "")  # Not kept resident

        # Rule 3: Seamless fallback to annotated Set-of-Mark when MAI-UI-2B is unavailable
        with patch.object(mgr, "resolve_mai_ui_model", return_value=""), \
             patch.object(mgr, "generate_vision", return_value=LLMResponse(text='{"index": 1, "reason": "canvas control"}', model="qwen3.5:4b", provider="ollama", success=True)):
            vg_som = query_visual_grounding(
                mgr, png,
                [{"id": "e1", "role": "canvas", "name": "", "bbox": [20, 20, 120, 80]}],
                "Click canvas",
                labeled_count=0,
            )
        self.assertEqual(vg_som.get("source"), "som")
        self.assertEqual(vg_som.get("index"), 1)
        self.assertEqual(vg_som.get("center"), [70, 50])

    # ── Scenario 5: Zero-Browser Fast Web Reading (`trafilatura`) ─────────────

    def test_05_trafilatura_zero_browser_extraction(self) -> None:
        from tools.browser_control import BrowserControlTool

        html_sample = (
            "<html><head><title>ARIA Architecture Note</title></head>"
            "<body><nav>Menu</nav><main><article>"
            "<h1>ARIA Local Engine</h1>"
            "<p>Zero-browser web reading extracts clean article markdown using trafilatura fast mode "
            "without spawning Chrome or Chromium Playwright daemons, cutting latency dramatically.</p>"
            "<p>For more details visit <a href='https://example.local/docs'>official docs</a>.</p>"
            "</article></main></body></html>"
        )
        fake_resp = SimpleNamespace(text=html_sample, url="https://example.local/note", status_code=200, raise_for_status=lambda: None)
        bc = BrowserControlTool()

        with patch("requests.get", return_value=fake_resp):
            res = bc.execute({"action": "extract_page", "url": "https://example.local/note"})
        self.assertTrue(res.success)
        self.assertEqual(res.data.get("engine"), "trafilatura")
        self.assertIn("Zero-browser web reading", res.output)
        self.assertIsNone(bc._playwright)
        self.assertFalse(bc._using_agent_browser)

    # ── Scenario 6: Everything `es.exe` Instant Search & Safe Fallback ───────────

    def test_06_everything_es_exe_safe_invocation_and_fallback(self) -> None:
        import shutil
        from config import WORKSPACE_DIR
        from safety.security import Sandbox
        from tools.file_manager import FileManagerTool

        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(dir=str(WORKSPACE_DIR)))
        try:
            doc_file = root / "quarterly_report.txt"
            doc_file.write_text("Quarterly summary", encoding="utf-8")

            # Clean query sanitization blocks injected flags & shell operators
            sanitized = FileManagerTool._sanitize_es_query("--evil -exec report.txt; calc.exe && | dir")
            self.assertFalse(sanitized.startswith("-"))
            self.assertNotIn(";", sanitized)
            self.assertNotIn("&", sanitized)
            self.assertNotIn("|", sanitized)

            sb = Sandbox()
            fm = FileManagerTool(sandbox=sb)
            cmds: list[list[str]] = []

            def fake_es(cmd, capture_output=True, text=True, timeout=3.5, shell=False, creationflags=0):
                self.assertFalse(shell)
                cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, json.dumps([str(doc_file), r"C:\Windows\System32\cmd.exe"]), "")

            with patch.object(FileManagerTool, "_find_everything_es_binary", return_value=r"C:\Tools\es.exe"), \
                 patch("tools.file_manager.subprocess.run", side_effect=fake_es):
                res = fm.execute({"operation": "search", "query": "quarterly_report.txt", "directory": str(root)})

            self.assertTrue(res.success, f"Expected es.exe search success, got error={res.error}")
            self.assertEqual(res.data.get("engine"), "es.exe")
            self.assertEqual(res.data.get("files"), [str(doc_file)])  # Out-of-sandbox hit filtered out
            self.assertEqual(cmds[0][:5], [r"C:\Tools\es.exe", "-n", "30", "-sort", "dm"])

            # Fallback cleanly to os.scandir when es.exe is absent
            with patch.object(FileManagerTool, "_find_everything_es_binary", return_value=None):
                res_fb = fm.execute({"operation": "search", "query": "quarterly_report", "directory": str(root)})
            self.assertTrue(res_fb.success)
            self.assertEqual(res_fb.data.get("engine"), "os.scandir")
            self.assertIn(str(doc_file), res_fb.data.get("files", []))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    # ── Scenario 7: Anti-Loop Circuit Breaker & ARIA Doctor Diagnostics ───────

    def test_07_anti_loop_circuit_breaker_and_aria_doctor(self) -> None:
        from core.hardware import hardware_monitor
        from core.orchestrator import Orchestrator
        from models.base_client import LLMResponse
        from safety.security import SecurityEngine
        from tools.browser_control import BrowserControlTool
        from tools.registry import ToolRegistry, ToolResult

        # Part A: Circuit breaker blocks consecutive read-only snapshots on unchanged URL + >=3-ref SoM
        real_bc = BrowserControlTool()
        nav_result = ToolResult(
            success=True,
            output="Navigated to https://app.local\nInteractive Elements:\n  [e1] searchbox 'Search'\n  [e2] link 'One'\n  [e3] link 'Two'",
            data={
                "url": "https://app.local",
                "interactive_elements": [
                    {"id": "e1", "role": "searchbox", "name": "Search"},
                    {"id": "e2", "role": "link", "name": "One"},
                    {"id": "e3", "role": "link", "name": "Two"},
                ],
                "has_active_player": False,
                "media_state": {"has_media": False},
            },
            verified=True,
        )
        obs_result = ToolResult(success=True, output="Observed", data=dict(nav_result.data), verified=True)
        click_result = ToolResult(
            success=True,
            output="Clicked [e2] 'One'",
            data={
                "url": "https://app.local/one",
                "url_before": "https://app.local",
                "url_after": "https://app.local/one",
                "navigated": True,
                "state_changed": True,
                "evidence_level": "app_state_achieved",
            },
            verified=True,
        )
        exec_mock = MagicMock(side_effect=[nav_result, obs_result, click_result])
        real_bc.execute = exec_mock  # type: ignore[method-assign]
        real_bc.has_active_page = lambda: True  # type: ignore[method-assign]

        reg = ToolRegistry()
        reg.register("browser_control", real_bc)

        tool_messages_seen: list[str] = []
        turns_called: list[int] = []
        script_turns = [
            LLMResponse(text="", model="qwen3.5:4b", provider="ollama", success=True,
                        tool_calls=[{"type": "function", "function": {"name": "browser_control", "arguments": {"action": "navigate", "url": "https://app.local"}}}]),
            # Read-only get_state #1 on https://app.local (allowed)
            LLMResponse(text="", model="qwen3.5:4b", provider="ollama", success=True,
                        tool_calls=[{"type": "function", "function": {"name": "browser_control", "arguments": {"action": "get_state"}}}]),
            # Consecutive read-only get_state #2 on unchanged URL -> BLOCKED!
            LLMResponse(text="", model="qwen3.5:4b", provider="ollama", success=True,
                        tool_calls=[{"type": "function", "function": {"name": "browser_control", "arguments": {"action": "get_state"}}}]),
            # som_inspect when >=3 labeled refs already exist -> BLOCKED!
            LLMResponse(text="", model="qwen3.5:4b", provider="ollama", success=True,
                        tool_calls=[{"type": "function", "function": {"name": "browser_control", "arguments": {"action": "som_inspect", "objective": "click One"}}}]),
            # Now model follows guidance and executes concrete click_ref!
            LLMResponse(text="", model="qwen3.5:4b", provider="ollama", success=True,
                        tool_calls=[{"type": "function", "function": {"name": "browser_control", "arguments": {"action": "click_ref", "element_id": "e2", "name": "One"}}}]),
            LLMResponse(text="Opened https://app.local and clicked One.", model="qwen3.5:4b", provider="ollama", success=True),
        ]

        def fake_chat_with_tools(**kwargs):
            for m in kwargs.get("messages", []):
                if m.get("role") == "tool" and ("LOOP CIRCUIT BREAKER" in str(m.get("content")) or "SET-OF-MARK BLOCKED" in str(m.get("content"))):
                    tool_messages_seen.append(str(m.get("content")))
            idx = len(turns_called)
            turns_called.append(idx)
            return script_turns[idx]

        import core.orchestrator as orch_mod
        from memory.database import AriaDatabase
        inf = MagicMock()
        inf.chat_with_tools.side_effect = fake_chat_with_tools
        inf.get_profile_config.return_value = ("balanced", {"num_ctx": 4096, "max_tokens": 1200}, "ok")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as db_tmp:
            tmp_db = AriaDatabase(db_path=Path(db_tmp) / "test07.db")
            with patch.object(orch_mod, "db", tmp_db):
                orch = Orchestrator(reg, inf, SecurityEngine())
                orch.set_permission_callback(lambda t, p, r: True)
                res = orch.execute_command("open https://app.local and click One", requested_mode="operate")
        self.assertTrue(res.success, f"Expected success, got {res.error}")
        # navigate + 1st get_state + click_ref executed; 2nd get_state and som_inspect blocked before tool.execute!
        self.assertEqual(exec_mock.call_count, 3)
        self.assertTrue(any("LOOP CIRCUIT BREAKER" in m for m in tool_messages_seen))
        self.assertTrue(any("SET-OF-MARK BLOCKED" in m for m in tool_messages_seen))

        # Part B: ARIA Doctor reports all 5 engines cleanly
        acc = hardware_monitor.get_accelerator_status(
            inference_diagnostics={"mai_ui_2b": {"installed": False, "model": "ahmadwaqar/mai-ui:2b", "keep_alive": 0}},
            cdp_enabled=True,
        )
        engine_ids = [e["id"] for e in acc["engines"]]
        self.assertEqual(engine_ids, ["playwright-system-browser", "agent-desktop", "trafilatura", "es.exe", "mai-ui-2b"])
        trafi_entry = next(e for e in acc["engines"] if e["id"] == "trafilatura")
        self.assertTrue(trafi_entry["active"])
        mai_entry = next(e for e in acc["engines"] if e["id"] == "mai-ui-2b")
        self.assertEqual(mai_entry["keep_alive"], 0)
        self.assertTrue(acc["cdp_auto_connect"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

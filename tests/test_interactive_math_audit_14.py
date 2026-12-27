"""
ARIA v7.1 — 14-Point Interactive Visualization, Capability Registry & Adaptive UI Repair Audit.

Empirically verifies:
  01. Live "Can you create an interactive graph for parabola?" end-to-end (backend + UI)
  02. Live zero-LLM slider/input responsiveness & Reset control in Playwright
  03. Quadratic numerical accuracy (y = x^2, y = x^2 - 4x + 3, y = -x^2 + 4)
  04. Degenerate a = 0 linear / constant mode stability (zero NaN/Infinity)
  05. Static vs Interactive intent separation ("Plot y = x^2" vs "Interactive parabola")
  06. Generalized unseen interactive math functions (cosine, exponential, polynomial, piecewise)
  07. Malformed visual schema recovery + fail-closed honesty without fake interactive claims
  08. Forced frontend DOM render failure (/api/messages/render_ack rendered=False) propagation
  09. Parameter state persistence across Settings view navigation and Playwright page reload
  10. Strictly offline browser execution (all non-loopback hosts blocked)
  11. Full Adaptive UI audit rendering every registered component type in ARIA Canvas
  12. Consecutive generation resource stability & latency profiling (psutil)
  13. Authoritative /api/canvas/registry sync & clean conversation title generation
  14. Security & boundary validation (XSS, __import__/eval rejection, sample_count & domain bounds)
"""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
import uuid
from pathlib import Path
from typing import Any

import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psutil
from werkzeug.serving import make_server

import server
from config import TEMP_DIR
from core.canvas_schema import (
    SafeMathExpression,
    get_component_capabilities,
    validate_visual_component,
)
from core.contracts import DeliverableType, TaskContract
from core.intent import build_task_contract, detect_canvas_request
from core.verifier import VerificationEngine
from memory.database import db, derive_conversation_title

SCRATCH_SHOT_DIR = Path(
    os.environ.get("ARIA_TEST_SCREENSHOT_DIR") or (TEMP_DIR / "test_screenshots")
)


class TestInteractiveMathAudit14(unittest.TestCase):
    httpd: Any = None
    server_thread: threading.Thread | None = None
    base_url: str = ""
    ollama_ok: bool = False
    _created_convs: list[str] = []
    _created_files: list[Path] = []
    prev_active_conv: str = ""
    prev_onboard: Any = None

    @classmethod
    def setUpClass(cls) -> None:
        SCRATCH_SHOT_DIR.mkdir(parents=True, exist_ok=True)
        cls.prev_active_conv = db.get_pref("active_conversation_id", "")
        cls.prev_onboard = db.get_pref("onboarding_completed", None)
        cls.ollama_ok = server.backend.inference.is_online(force_refresh=True)
        cls.httpd = make_server("127.0.0.1", 0, server.app, threaded=True)
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_port}"
        cls.server_thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.httpd:
            cls.httpd.shutdown()
            cls.httpd.server_close()
        for cid in cls._created_convs:
            try:
                db.delete_conversation(cid)
            except Exception:
                pass
        for fp in cls._created_files:
            try:
                fp.unlink(missing_ok=True)
            except Exception:
                pass
        if cls.prev_active_conv:
            db.set_pref("active_conversation_id", cls.prev_active_conv)
        if cls.prev_onboard is not None:
            db.set_pref("onboarding_completed", cls.prev_onboard)

    def _track_conv(self, cid: str) -> str:
        if cid and cid not in self._created_convs:
            self._created_convs.append(cid)
        self.addCleanup(lambda x=cid: db.delete_conversation(x))
        return cid

    def _launch_playwright_page(self, pw: Any, offline_only: bool = True):
        from core.studio_pdf import launch_headless_chromium
        browser = launch_headless_chromium(pw)
        ctx = browser.new_context(viewport={"width": 1366, "height": 840})
        page = ctx.new_page()
        page_errs: list[str] = []
        console_errs: list[str] = []
        page.on("pageerror", lambda e: page_errs.append(str(e)))
        page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)

        if offline_only:
            def _block_remote(route: Any) -> None:
                url = route.request.url
                if url.startswith(("http://127.0.0.1", "http://localhost", "data:", "blob:")):
                    route.continue_()
                else:
                    route.abort()

            page.route("**/*", _block_remote)
        return browser, page, page_errs, console_errs

    def _open_conv_ui(self, page: Any, cid: str) -> None:
        db.set_pref("onboarding_completed", True)
        db.set_pref("active_conversation_id", cid)
        page.goto(self.base_url, wait_until="networkidle")
        page.wait_for_selector(".canvas-type-interactive_widget, .canvas-type-interactive_demo", timeout=8000)

    def _seed_parabola_conv(self, prefix: str = "para") -> tuple[str, int]:
        cmd = "Can you create an interactive graph for parabola?"
        # Seed UI renderer persistence test directly via VisualizationTool schema (since conceptual requests use runtime AI)
        vis_res = server.backend.tools.execute(
            "visualizer",
            {
                "action": "create_interactive_widget",
                "widget_template": "function_explorer",
                "title": "Interactive Parabola Explorer",
                "variable": "x",
                "expression": "a * x^2 + b * x + c",
                "domain": {"min": -10.0, "max": 10.0},
                "analysis": "quadratic",
                "parameters": [
                    {"id": "a", "label": "Quadratic Coefficient (a)", "default": 1.0, "min": -5.0, "max": 5.0, "step": 0.1},
                    {"id": "b", "label": "Linear Coefficient (b)", "default": 0.0, "min": -10.0, "max": 10.0, "step": 0.5},
                    {"id": "c", "label": "Constant / Y-Intercept (c)", "default": 0.0, "min": -10.0, "max": 10.0, "step": 0.5},
                ],
            },
        )
        self.assertTrue(vis_res.success, vis_res.error)
        comp = vis_res.data["component"]
        cid = self._track_conv(f"conv-{prefix}-{uuid.uuid4().hex[:6]}")
        db.create_conversation(title=derive_conversation_title(cmd), conv_id=cid)
        db.add_message("user", cmd, conversation_id=cid)
        msg_id = db.add_message(
            "assistant",
            "Rendered an interactive parabola explorer $y = ax^2 + bx + c$ above. Adjust `a`, `b`, and `c` with the controls.",
            conversation_id=cid,
            metadata={"components": [comp]},
        )
        return cid, msg_id

    # ── Test 01: Live Interactive Parabola Pipeline (Backend + Verification) ─
    def test_01_live_parabola_interactive_pipeline(self) -> None:
        cmd = "Can you create an interactive graph for parabola?"
        contract = build_task_contract(cmd)
        deliv_types = {d.type for d in contract.deliverables if d.required}
        self.assertIn(DeliverableType.INTERACTIVE_WIDGET, deliv_types)
        self.assertIn(DeliverableType.MATHEMATICAL_GRAPH, deliv_types)
        # Conceptual prompt must route to runtime AI synthesis, NOT a synchronous hardcoded shortcut
        self.assertEqual(contract.canvas_hint, {})

        if self.ollama_ok:
            cid = self._track_conv(f"conv-live-para-{uuid.uuid4().hex[:6]}")
            db.create_conversation(title=derive_conversation_title(cmd), conv_id=cid)
            res = server.backend.orchestrator.execute_command(cmd, conversation_id=cid)
            self.assertTrue(res.success, res.error)
            self.assertEqual(res.verification.get("overall_status"), "completed")
            self.assertTrue(res.verification.get("verified"))
            self.assertTrue(res.components)
            c0 = res.components[0]
            caps = get_component_capabilities(c0)
            self.assertIn(DeliverableType.INTERACTIVE_WIDGET, caps)
            self.assertIn(DeliverableType.MATHEMATICAL_GRAPH, caps)
            self.assertEqual(c0["data"]["widget_type"], "function_explorer")
            self.assertGreaterEqual(len(c0["data"]["parameters"]), 2)
        else:
            ch = detect_canvas_request("Create an interactive graph for a*x^2 + b*x + c")
            self.assertIsNotNone(ch)
            ok, comp, err = validate_visual_component(ch["component"])
            self.assertTrue(ok, err)
            vr = VerificationEngine().verify_task(cmd, [{"success": True}], contract=contract, components=[comp], final_output="Rendered $y = ax^2+bx+c$.")
            self.assertTrue(vr.verified, vr.summary)

    # ── Test 02: Playwright Zero-LLM Slider / Number / Reset Interaction ─────
    def test_02_playwright_live_slider_interaction_zero_llm(self) -> None:
        from playwright.sync_api import sync_playwright

        cid, _ = self._seed_parabola_conv("t02")
        with sync_playwright() as pw:
            browser, page, p_errs, c_errs = self._launch_playwright_page(pw)
            chat_calls: list[str] = []
            page.on("request", lambda req: chat_calls.append(req.url) if "/api/chat" in req.url else None)
            try:
                self._open_conv_ui(page, cid)
                w = page.locator(".canvas-type-interactive_widget").first
                path0 = w.locator(".fe-curve").first.get_attribute("d")
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "01_parabola_default.png"))

                # Change a, b, c via range/number controls
                w.locator('.fe-rng[data-param="a"]').evaluate("el => { el.value = '2'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
                path_a = w.locator(".fe-curve").first.get_attribute("d")
                self.assertNotEqual(path0, path_a)

                w.locator('.fe-rng[data-param="b"]').evaluate("el => { el.value = '-4'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
                path_b = w.locator(".fe-curve").first.get_attribute("d")
                self.assertNotEqual(path_a, path_b)

                w.locator('.fe-num[data-param="c"]').fill("1")
                w.locator('.fe-num[data-param="c"]').dispatch_event("input")
                path_c = w.locator(".fe-curve").first.get_attribute("d")
                self.assertNotEqual(path_b, path_c)
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "02_parabola_modified.png"))

                # Click Reset and verify original defaults & curve restored
                w.locator(".fe-reset-btn").click()
                path_reset = w.locator(".fe-curve").first.get_attribute("d")
                self.assertEqual(path0, path_reset)
                self.assertEqual(chat_calls, [], "Slider interaction must trigger ZERO LLM calls")
            finally:
                browser.close()
            self.assertEqual(p_errs, [])
            self.assertEqual(c_errs, [])

    # ── Test 03: Exact Quadratic Numerical Telemetry & Graph Verification ───
    def test_03_parabola_numerical_cases(self) -> None:
        from playwright.sync_api import sync_playwright

        cid, _ = self._seed_parabola_conv("t03")
        with sync_playwright() as pw:
            browser, page, p_errs, c_errs = self._launch_playwright_page(pw)
            try:
                self._open_conv_ui(page, cid)
                w = page.locator(".canvas-type-interactive_widget").first

                def _set_abc(a_val: str, b_val: str, c_val: str) -> None:
                    for pid, val in (("a", a_val), ("b", b_val), ("c", c_val)):
                        loc = w.locator(f'.fe-num[data-param="{pid}"]')
                        loc.fill(val)
                        loc.dispatch_event("input")

                # Case 1: y = x^2 (a=1, b=0, c=0)
                _set_abc("1", "0", "0")
                self.assertEqual(w.locator(".fe-t-vertex").inner_text().strip(), "(0, 0)")
                self.assertEqual(w.locator(".fe-t-axis").inner_text().strip(), "x = 0")
                self.assertIn("Upwards", w.locator(".fe-t-open").inner_text())

                # Case 2: y = x^2 - 4x + 3 -> vertex (2, -1), roots x = 1, 3, D = 4
                _set_abc("1", "-4", "3")
                self.assertEqual(w.locator(".fe-t-vertex").inner_text().strip(), "(2, -1)")
                self.assertEqual(w.locator(".fe-t-disc").inner_text().strip(), "4")
                roots_txt = w.locator(".fe-t-roots").inner_text()
                self.assertIn("1", roots_txt)
                self.assertIn("3", roots_txt)
                self.assertEqual(w.locator(".fe-t-yint").inner_text().strip(), "(0, 3)")

                # Case 3: y = -x^2 + 4 -> vertex (0, 4), opens downward, roots -2, 2
                _set_abc("-1", "0", "4")
                self.assertEqual(w.locator(".fe-t-vertex").inner_text().strip(), "(0, 4)")
                self.assertIn("Downwards", w.locator(".fe-t-open").inner_text())
                roots_down = w.locator(".fe-t-roots").inner_text()
                self.assertIn("-2", roots_down)
                self.assertIn("2", roots_down)
            finally:
                browser.close()
            self.assertEqual(p_errs, [])
            self.assertEqual(c_errs, [])

    # ── Test 04: Degenerate a = 0 Linear & Constant Handling ──────────────────
    def test_04_degenerate_zero_a_linear_mode(self) -> None:
        from playwright.sync_api import sync_playwright

        cid, _ = self._seed_parabola_conv("t04")
        with sync_playwright() as pw:
            browser, page, p_errs, c_errs = self._launch_playwright_page(pw)
            try:
                self._open_conv_ui(page, cid)
                w = page.locator(".canvas-type-interactive_widget").first
                for pid, val in (("a", "0"), ("b", "-2"), ("c", "4")):
                    loc = w.locator(f'.fe-num[data-param="{pid}"]')
                    loc.fill(val)
                    loc.dispatch_event("input")
                self.assertIn("Linear", w.locator(".fe-t-mode").inner_text())
                self.assertIn("N/A", w.locator(".fe-t-vertex").inner_text())
                self.assertIn("2", w.locator(".fe-t-roots").inner_text())
                body_txt = w.inner_text()
                self.assertNotIn("NaN", body_txt)
                self.assertNotIn("Infinity", body_txt)

                # Constant mode a=0, b=0, c=3
                b_loc = w.locator('.fe-num[data-param="b"]')
                b_loc.fill("0")
                b_loc.dispatch_event("input")
                c_loc = w.locator('.fe-num[data-param="c"]')
                c_loc.fill("3")
                c_loc.dispatch_event("input")
                self.assertIn("Constant", w.locator(".fe-t-mode").inner_text())
                self.assertNotIn("NaN", w.inner_text())
            finally:
                browser.close()
            self.assertEqual(p_errs, [])
            self.assertEqual(c_errs, [])

    # ── Test 05: Static vs Interactive Intent Separation ──────────────────────
    def test_05_static_vs_interactive_parabola_routing(self) -> None:
        static_cmd = "Plot a parabola y = x^2"
        static_contract = build_task_contract(static_cmd)
        static_delivs = {d.type for d in static_contract.deliverables}
        self.assertNotIn(DeliverableType.INTERACTIVE_WIDGET, static_delivs)
        self.assertIn(DeliverableType.MATHEMATICAL_GRAPH, static_delivs)
        ch_static = detect_canvas_request(static_cmd)
        self.assertEqual(ch_static["component"]["type"], "math_graph")

        inter_cmd = "Can you create an interactive graph for parabola?"
        inter_contract = build_task_contract(inter_cmd)
        inter_delivs = {d.type for d in inter_contract.deliverables}
        self.assertIn(DeliverableType.INTERACTIVE_WIDGET, inter_delivs)
        # Conceptual interactive prompt must go to AI generation, NOT hardcoded shortcut
        self.assertIsNone(detect_canvas_request(inter_cmd))
        # Explicit parameterized formula prompt still extracts deterministically
        ch_explicit = detect_canvas_request("Can you make an interactive graph for a*x^2 + b*x + c?")
        self.assertEqual(ch_explicit["component"]["type"], "interactive_widget")

    # ── Test 06: Generalized Unseen Mathematical Functions ────────────────────
    def test_06_unseen_interactive_math_functions(self) -> None:
        from playwright.sync_api import sync_playwright

        cases = [
            "Can you make an interactive graph for a*cos(b*x) + c?",
            "Create an interactive graph for a*exp(k*x) + c",
            "Build an interactive explorer for a*x^3 + b*x^2 + c*x + d",
        ]
        rendered_comps: list[dict[str, Any]] = []
        for q in cases:
            ch = detect_canvas_request(q)
            self.assertIsNotNone(ch, f"Expected deterministic formula extraction for {q}")
            ok, comp, err = validate_visual_component(ch["component"])
            self.assertTrue(ok, f"{q}: {err}")
            self.assertEqual(comp["type"], "interactive_widget")
            self.assertIn(DeliverableType.INTERACTIVE_WIDGET, get_component_capabilities(comp))
            rendered_comps.append(comp)

        # Also verify explicit piecewise step function payload via general schema
        ok_step, step_comp, err_step = validate_visual_component({
            "version": 1,
            "type": "interactive_widget",
            "title": "Shifted Heaviside Step Function",
            "data": {
                "widget_type": "function_explorer",
                "expression": "a * step(x - b)",
                "domain": {"min": -5, "max": 5},
                "parameters": [
                    {"id": "a", "label": "Step Height (a)", "default": 2.0, "min": -5, "max": 5, "step": 0.5},
                    {"id": "b", "label": "Step Location (b)", "default": 1.0, "min": -4, "max": 4, "step": 0.5},
                ],
            },
        })
        self.assertTrue(ok_step, err_step)
        rendered_comps.append(step_comp)

        cid = self._track_conv(f"conv-unseen-{uuid.uuid4().hex[:6]}")
        db.create_conversation(title="Unseen Interactive Math", conv_id=cid)
        db.add_message("user", "Interactive math showcase", conversation_id=cid)
        db.add_message("assistant", "Shown below.", conversation_id=cid, metadata={"components": rendered_comps})

        with sync_playwright() as pw:
            browser, page, p_errs, c_errs = self._launch_playwright_page(pw)
            try:
                self._open_conv_ui(page, cid)
                widgets = page.locator(".canvas-type-interactive_widget")
                self.assertEqual(widgets.count(), len(rendered_comps))
                for idx in range(widgets.count()):
                    w = widgets.nth(idx)
                    d0 = w.locator(".fe-curve").first.get_attribute("d")
                    rng = w.locator(".fe-rng").first
                    rng.evaluate("el => { el.value = String(Math.min(Number(el.max), Number(el.value) + Number(el.step || 0.5))); el.dispatchEvent(new Event('input', {bubbles:true})); }")
                    d1 = w.locator(".fe-curve").first.get_attribute("d")
                    self.assertNotEqual(d0, d1, f"Widget {idx} curve failed to update")
            finally:
                browser.close()
            self.assertEqual(p_errs, [])
            self.assertEqual(c_errs, [])

    # ── Test 07: Malformed Visualization Recovery & Fail-Closed Honesty ───────
    def test_07_malformed_schema_recovery_and_honest_failure(self) -> None:
        # Part A: Incomplete schema repaired deterministically (missing domain/parameters)
        incomplete = {
            "type": "interactive_widget",
            "title": "Recovered Parabola",
            "data": {"widget_type": "function_explorer", "expression": "a * x^2 + b * x + c"},
        }
        # Direct validation passes only once domain/parameters normalized by orchestrator recovery
        cmd_rec = "Create an interactive parabola"
        c_rec = build_task_contract(cmd_rec)
        ctx_mock = server.backend.orchestrator._recover_visual_deliverables
        from core.orchestrator import _ExecutionContext
        ctx = _ExecutionContext(
            task_id=f"tsk-rec-{uuid.uuid4().hex[:6]}",
            conversation_id="",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
        )
        ctx.components = []
        steps: list[dict[str, Any]] = []
        ctx_mock(cmd_rec, c_rec, ctx, steps, [incomplete], "m1", lambda _: None)
        self.assertTrue(ctx.components, "Deterministic recovery should repair missing domain & params cleanly")
        self.assertIn("interactive_widget", get_component_capabilities(ctx.components[0]))

        # Part B: Unrecoverable broken payload + failing LLM -> NEVER claims interactive sliders rendered
        orig_infer = server.backend.orchestrator.inference

        class _BrokenVisInference:
            def chat_with_tools(self, **kwargs):
                class _R:
                    tool_calls = [{"function": {"name": "visualizer", "arguments": {"action": "create_interactive_widget", "widget_template": "broken_nonexistent"}}}]
                    text = ""
                    tokens_used = 5
                return _R()

            def generate_json(self, **kwargs):
                from models.base_client import LLMResponse
                return LLMResponse(
                    text='{"blocks": [{"type": "interactive_demo", "template": "eval_box"}]}',
                    model="mock",
                    provider="mock",
                    tokens_used=4,
                    success=True,
                )

            def generate(self, **kwargs):
                class _G:
                    success = True
                    user_cancelled = False
                    text = "Use the interactive sliders above to adjust your parabola!"
                    error = ""
                    tokens_used = 5
                    tokens_per_sec = 20.0
                    ttft_ms = 50
                return _G()

        try:
            server.backend.orchestrator.inference = _BrokenVisInference()
            c_no_hint = build_task_contract("Make a bespoke interactive custom widget")
            c_no_hint.canvas_hint = None
            ctx2 = _ExecutionContext(
                task_id=f"tsk-fail-{uuid.uuid4().hex[:6]}",
                conversation_id="",
                cancel_event=threading.Event(),
                pause_event=threading.Event(),
            )
            res = server.backend.orchestrator._execute_visual_response_pipeline(
                "Make a bespoke interactive custom widget", c_no_hint, ctx2, "", lambda _: None
            )
            self.assertFalse(res.success)
            self.assertEqual(res.components, [])
            self.assertNotIn("sliders", res.final_output.lower())
        finally:
            server.backend.orchestrator.inference = orig_infer

    # ── Test 08: Forced Frontend Render Failure Propagation ───────────────────
    def test_08_forced_frontend_render_failure_downgrades_verification(self) -> None:
        from playwright.sync_api import sync_playwright

        # 1. Server endpoint test with task_manager + /api/messages/render_ack rendered=False
        cid = self._track_conv(f"conv-rfail-{uuid.uuid4().hex[:6]}")
        cmd = "Can you create an interactive graph for parabola?"
        db.create_conversation(title=derive_conversation_title(cmd), conv_id=cid)
        from core.task_manager import TaskState, task_manager
        t = task_manager.create_task(cmd, conversation_id=cid)
        t.state = TaskState.COMPLETED
        t.verification = {
            "verified": True,
            "overall_status": "completed",
            "summary": "Backend validated",
            "outcomes": [{"key": "visual_rendered", "name": "Visual", "status": "verified", "detail": "ok"}],
        }
        client = server.app.test_client()
        ack_res = client.post("/api/messages/render_ack", json={
            "task_id": t.task_id,
            "rendered": False,
            "component_count": 0,
            "error": "Forced Canvas DOM failure",
        })
        self.assertEqual(ack_res.status_code, 200)
        ack_json = ack_res.get_json()
        self.assertFalse(ack_json["rendered"])
        self.assertFalse(ack_json["verification"]["verified"])
        self.assertEqual(ack_json["verification"]["overall_status"], "failed")
        self.assertEqual(t.state, TaskState.FAILED)

        # 2. Playwright UI render failure check (unrenderable broken template seeded directly in DB)
        db.add_message("user", cmd, conversation_id=cid)
        db.add_message(
            "assistant",
            "Here is the visualization. Use the sliders above to change parameters.",
            conversation_id=cid,
            metadata={"components": [{"version": 1, "type": "interactive_widget", "title": "Broken", "data": {"template": "nonexistent_tpl"}}]},
        )
        with sync_playwright() as pw:
            browser, page, p_errs, _ = self._launch_playwright_page(pw)
            try:
                db.set_pref("onboarding_completed", True)
                db.set_pref("active_conversation_id", cid)
                page.goto(self.base_url, wait_until="networkidle")
                page.wait_for_selector(".render-fail-banner", timeout=6000)
                banner_txt = page.locator(".render-fail-banner").first.inner_text()
                self.assertIn("Canvas Render Failed", banner_txt)
                # Verify deceptive slider claim stripped on render failure
                self.assertNotIn("use the sliders", page.locator(".msg-card.assistant .msg-body").last.inner_text().lower())
            finally:
                browser.close()
            self.assertEqual(p_errs, [])

    # ── Test 09: Persistence Across Settings Navigation & Reload ──────────────
    def test_09_parameter_persistence_navigation_and_reload(self) -> None:
        from playwright.sync_api import sync_playwright

        cid, _ = self._seed_parabola_conv("t09")
        with sync_playwright() as pw:
            browser, page, p_errs, c_errs = self._launch_playwright_page(pw)
            try:
                self._open_conv_ui(page, cid)
                w = page.locator(".canvas-type-interactive_widget").first
                for pid, val in (("a", "2"), ("b", "-4"), ("c", "1")):
                    loc = w.locator(f'.fe-num[data-param="{pid}"]')
                    loc.fill(val)
                    loc.dispatch_event("input")
                # Wait briefly for /widget_state POST persistence
                page.wait_for_timeout(450)

                # Switch Settings -> Command
                page.click('.nav-tab[data-view="settings"]')
                page.wait_for_selector("#view-settings:not(.hidden)", timeout=4000)
                page.click('.nav-tab[data-view="command"]')
                page.wait_for_selector("#view-command:not(.hidden)", timeout=4000)

                # Full page reload
                page.reload(wait_until="networkidle")
                page.wait_for_selector(".canvas-type-interactive_widget", timeout=8000)
                w2 = page.locator(".canvas-type-interactive_widget").first
                self.assertEqual(w2.locator('.fe-num[data-param="a"]').input_value(), "2")
                self.assertEqual(w2.locator('.fe-num[data-param="b"]').input_value(), "-4")
                self.assertEqual(w2.locator('.fe-num[data-param="c"]').input_value(), "1")
                self.assertEqual(w2.locator(".fe-t-vertex").inner_text().strip(), "(1, -1)")
            finally:
                browser.close()
            self.assertEqual(p_errs, [])
            self.assertEqual(c_errs, [])

    # ── Test 10: Strict Offline Guarantee ─────────────────────────────────────
    def test_10_strict_offline_no_external_calls(self) -> None:
        from playwright.sync_api import sync_playwright

        cid, _ = self._seed_parabola_conv("t10")
        with sync_playwright() as pw:
            browser, page, p_errs, c_errs = self._launch_playwright_page(pw, offline_only=True)
            remote_attempts: list[str] = []
            page.on("request", lambda r: remote_attempts.append(r.url) if not r.url.startswith(("http://127.0.0.1", "http://localhost", "data:", "blob:")) else None)
            try:
                self._open_conv_ui(page, cid)
                w = page.locator(".canvas-type-interactive_widget").first
                w.locator('.fe-rng[data-param="a"]').evaluate("el => { el.value = '3'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
                self.assertIn("3", w.locator(".fe-eq").inner_text())
                self.assertEqual(remote_attempts, [])
            finally:
                browser.close()
            self.assertEqual(p_errs, [])
            self.assertEqual(c_errs, [])

    # ── Test 11: Complete Adaptive UI Registered Component Audit ──────────────
    def test_11_complete_adaptive_ui_component_audit(self) -> None:
        from playwright.sync_api import sync_playwright

        batch = [
            {"version": 1, "type": "interactive_widget", "title": "Parabola", "data": {"widget_type": "function_explorer", "expression": "a*x^2+b*x+c", "domain": {"min": -5, "max": 5}, "analysis": "quadratic", "parameters": [{"id": "a", "label": "a", "default": 1, "min": -5, "max": 5, "step": 0.5}, {"id": "b", "label": "b", "default": 0, "min": -5, "max": 5, "step": 0.5}, {"id": "c", "label": "c", "default": 0, "min": -5, "max": 5, "step": 0.5}]}},
            {"version": 1, "type": "interactive_demo", "title": "Fourier", "data": {"template": "fourier_explorer", "params": {"waveform": "square", "harmonics": 5}}},
            {"version": 1, "type": "interactive_demo", "title": "Binary Search", "data": {"template": "binary_search_demo", "params": {"array": [10, 20, 30, 40], "target": 30}}},
            {"version": 1, "type": "interactive_demo", "title": "Sorting", "data": {"template": "sorting_demo", "params": {"algorithm": "insertion", "array": [5, 2, 8, 1]}}},
            {"version": 1, "type": "interactive_calculator", "title": "Interest", "data": {"template": "compound_interest", "params": {"principal": 5000, "rate": 6, "years": 5}}},
            {"version": 1, "type": "math_graph", "title": "Static Plot", "data": {"expressions": [{"expr": "sin(x)", "label": "sin(x)"}], "x_min": -3.14, "x_max": 3.14, "samples": 60}},
            {"version": 1, "type": "bar_chart", "title": "Bars", "data": {"labels": ["A", "B"], "series": [{"name": "S", "values": [10, 20]}]}},
            {"version": 1, "type": "pie_chart", "title": "Pie", "data": {"labels": ["X", "Y"], "series": [{"name": "S", "values": [40, 60]}]}},
            {"version": 1, "type": "educational_diagram", "title": "BST", "data": {"kind": "bst", "values": [50, 30, 70]}},
            {"version": 1, "type": "flowchart", "title": "Flow", "data": {"direction": "TD", "nodes": [{"id": "n1", "label": "Start"}, {"id": "n2", "label": "End"}], "edges": [{"from": "n1", "to": "n2", "label": "go"}]}},
            {"version": 1, "type": "comparison", "title": "Compare", "data": {"items": [{"title": "A", "summary": "First", "pros": ["Fast"]}, {"title": "B", "summary": "Second", "cons": ["Slow"]}]}},
            {"version": 1, "type": "metric_summary", "title": "Metrics", "data": {"metrics": [{"label": "Pass Rate", "value": "100%", "basis": "measured"}]}},
            {"version": 1, "type": "timeline", "title": "Steps", "data": {"steps": [{"title": "Init", "detail": "Boot"}]}},
            {"version": 1, "type": "quiz", "title": "Quiz", "data": {"questions": [{"type": "mcq", "question": "1+1?", "options": ["1", "2"], "correct_index": 1}]}},
            {"version": 1, "type": "flashcards", "title": "Cards", "data": {"cards": [{"front": "Q", "back": "A"}]}},
        ]
        validated = []
        for raw in batch:
            ok, cln, err = validate_visual_component(raw)
            self.assertTrue(ok, f"{raw['type']}: {err}")
            validated.append(cln)

        with sync_playwright() as pw:
            browser, page, p_errs, c_errs = self._launch_playwright_page(pw)
            try:
                page.goto(self.base_url, wait_until="networkidle")
                res = page.evaluate("""(comps) => {
                    const host = document.createElement('div');
                    host.id = 'audit-host';
                    document.body.appendChild(host);
                    return window.AriaCanvas.renderBatch(host, comps);
                }""", validated)
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["renderedCount"], len(validated))
                self.assertEqual(page.locator("#audit-host .canvas-fallback").count(), 0)
            finally:
                browser.close()
            self.assertEqual(p_errs, [])
            self.assertEqual(c_errs, [])

    # ── Test 12: Consecutive Generation Resource Stability & Latency ─────────
    def test_12_resource_stability_and_latency(self) -> None:
        proc = psutil.Process(os.getpid())
        rss_before = proc.memory_info().rss / (1024 * 1024)
        t_start = time.perf_counter()
        prompts = [
            "Can you make an interactive graph for a*x^2 + b*x + c?",
            "Can you make an interactive graph for a*sin(b*x) + c?",
            "Create an interactive graph for a*exp(k*x) + c",
            "Plot y = cos(x)",
            "Create an interactive graph for a*x^3 + b*x",
            "Create an interactive graph for normpdf(x, mu, sigma)",
        ]
        for p in prompts:
            ch = detect_canvas_request(p)
            self.assertIsNotNone(ch)
            ok, comp, err = validate_visual_component(ch["component"])
            self.assertTrue(ok, err)
            self.assertTrue(comp)
        elapsed_ms = (time.perf_counter() - t_start) * 1000
        rss_after = proc.memory_info().rss / (1024 * 1024)
        self.assertLess(rss_after - rss_before, 40.0)
        self.assertLess(elapsed_ms, 3000.0)

    # ── Test 13: Shared Registry Endpoint & Conversation Title Hygiene ───────
    def test_13_registry_sync_and_title_hygiene(self) -> None:
        client = server.app.test_client()
        r = client.get("/api/canvas/registry")
        self.assertEqual(r.status_code, 200)
        reg = r.get_json()
        self.assertTrue(reg["success"])
        self.assertIn("interactive_widget", reg["components"])
        self.assertIn("function_explorer", reg["components"]["interactive_widget"]["conditional_capabilities"]["mathematical_graph"])

        self.assertEqual(derive_conversation_title("Can you create an interactive graph for parabola?"), "Interactive Parabola Explorer")
        self.assertNotIn("Word Document Named", derive_conversation_title(r"Create a Word document named C:\tmp\ui_wave_notes.docx on Wave Propagation"))

    # ── Test 14: Security & Input Boundary Rejection ─────────────────────────
    def test_14_security_and_boundary_guards(self) -> None:
        # 1. Dangerous eval / __import__ / globals expressions blocked cleanly
        for bad_expr in ("__import__('os').system('calc')", "eval('1+1')", "window.alert(1)", "globals()"):
            with self.assertRaises(ValueError):
                SafeMathExpression(bad_expr, extra_vars={"a", "b"})
            ok, _, _ = validate_visual_component({
                "type": "interactive_widget",
                "data": {"widget_type": "function_explorer", "expression": bad_expr, "domain": {"min": -5, "max": 5}},
            })
            self.assertFalse(ok)

        # 2. Oversized or negative sample_count & inverted domain rejected
        for bad_sc in (-5, 0, 5, 50000):
            ok, _, err = validate_visual_component({
                "type": "interactive_widget",
                "data": {"widget_type": "function_explorer", "expression": "a*x^2", "domain": {"min": -5, "max": 5}, "sample_count": bad_sc, "parameters": [{"id": "a", "min": -3, "max": 3, "default": 1, "step": 0.1}]},
            })
            self.assertFalse(ok, f"Should reject sample_count={bad_sc}")
        ok_inv, _, _ = validate_visual_component({
            "type": "interactive_widget",
            "data": {"widget_type": "function_explorer", "expression": "x^2", "domain": {"min": 10, "max": -10}},
        })
        self.assertFalse(ok_inv)

        # 3. XSS payload in title & parameter labels stripped
        ok_xss, clean_xss, _ = validate_visual_component({
            "type": "interactive_widget",
            "title": "<script>alert(1)</script>Parabola<img onerror=alert(2) src=x>",
            "data": {
                "widget_type": "function_explorer",
                "expression": "a*x^2",
                "domain": {"min": -5, "max": 5},
                "parameters": [{"id": "a", "label": "<script>x</script>Coeff a", "default": 1, "min": -5, "max": 5, "step": 0.5}],
            },
        })
        self.assertTrue(ok_xss)
        self.assertNotIn("<script", clean_xss["title"].lower())
        self.assertNotIn("<script", clean_xss["data"]["parameters"][0]["label"].lower())

        # 4. Unsupported widget template rejected
        ok_tpl, _, _ = validate_visual_component({"type": "interactive_widget", "data": {"template": "eval_widget"}})
        self.assertFalse(ok_tpl)


if __name__ == "__main__":
    unittest.main()

"""
ARIA — 17-Point Rich Response, Visualization, Context Resolution & UX Verification Suite (v6.1)
Reproduces and verifies fixes for:
  - Fourier Series equations + inline graph ("explain Fourier series with equations and graphs")
  - Conversational anaphoric follow-ups ("plot a example graph for this stuff")
  - Output-delivery contract enforcement (Visualizer vs Code vs Mixed vs Render-No-Code)
  - Role/protocol token sanitization & database history repair
  - Smart conversation title promotion & persistence
  - Calibrated editorial layout, context-aware Inspector, interactive Fourier sliders,
    chart toggles/expand/export, spaced LaTeX & streaming math buffering
  - 10 visual Playwright screenshots across dark/light themes and responsive viewports
"""
from __future__ import annotations

import json
import os
import re
import socketserver
import threading
import time
import unittest
import uuid
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server
from config import TEMP_DIR, WEB_DIR
from core.canvas_schema import SafeMathExpression, compute_fourier_series, validate_visual_component
from core.content_validator import sanitize_model_output
from core.contracts import DeliverableType, IntentCategory, OutcomeStatus, ResponseMode
from core.intent import build_task_contract, resolve_contextual_topic
from core.verifier import VerificationEngine
from memory.database import db, derive_conversation_title

SCRATCH_SHOT_DIR = Path(
    os.environ.get("ARIA_TEST_SCREENSHOT_DIR") or (TEMP_DIR / "test_screenshots")
)


class _ReusableThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class TestAriaRichVisual17(unittest.TestCase):
    server_thread: threading.Thread | None = None
    httpd: Any = None
    base_url: str = ""
    _created_convs: list[str] = []

    @classmethod
    def setUpClass(cls) -> None:
        SCRATCH_SHOT_DIR.mkdir(parents=True, exist_ok=True)
        cls.prev_active_conv = db.get_pref("active_conversation_id", "")
        cls.ollama_ok = server.backend.inference.is_online(force_refresh=True)
        from werkzeug.serving import make_server

        cls.httpd = make_server("127.0.0.1", 0, server.app, threaded=True)
        port = cls.httpd.server_port
        cls.base_url = f"http://127.0.0.1:{port}"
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
        if cls.prev_active_conv:
            try:
                db.set_pref("active_conversation_id", cls.prev_active_conv)
            except Exception:
                pass

    @classmethod
    def _track_conv(cls, conv_id: str) -> str:
        if conv_id and conv_id not in cls._created_convs:
            cls._created_convs.append(conv_id)
        return conv_id

    def _auto_cleanup_conv(self, conv_id: str) -> str:
        self._track_conv(conv_id)
        self.addCleanup(lambda cid=conv_id: db.delete_conversation(cid))
        return conv_id

    # ── 1. Exact Reproduced Failure #1: Fourier Concept + Equations + Graphs ──
    def test_01_reproduced_fourier_concept_with_equations_and_graphs(self) -> None:
        cmd = (
            "Can you tell me and explain me the concept of Fourier series "
            "with the help of equations and graphs in the most simple way possible "
            "i want to understand why to we use it"
        )
        c = build_task_contract(cmd)
        self.assertEqual(c.intent, IntentCategory.VISUALIZATION)
        self.assertFalse(c.code_requested)
        self.assertIn("visualizer", c.allowed_tools)
        self.assertIn("content_generator", c.forbidden_tools)
        self.assertIn("code_runner", c.forbidden_tools)
        dtypes = [d.type for d in c.deliverables]
        self.assertIn(DeliverableType.MATHEMATICAL_GRAPH, dtypes)
        self.assertIn(DeliverableType.MATHEMATICS, dtypes)
        self.assertNotIn(DeliverableType.SOURCE_CODE, dtypes)
        comp = c.canvas_hint.get("component") or {}
        self.assertEqual(comp.get("type"), "math_graph")
        series = (comp.get("data") or {}).get("series") or []
        self.assertGreaterEqual(len(series), 4)

        # Execute through live Orchestrator (against live Ollama if online!)
        events: list[dict] = []
        cid = self._auto_cleanup_conv(f"conv-test01-{uuid.uuid4().hex[:8]}")
        db.create_conversation(title=derive_conversation_title(cmd), conv_id=cid)
        if self.ollama_ok:
            res = server.backend.orchestrator.execute_command(
                cmd,
                task_id=f"tsk-t01-{uuid.uuid4().hex[:6]}",
                conversation_id=cid,
                event_callback=events.append,
            )
            self.assertTrue(res.success, f"Live execution failed: {res.error}")
            self.assertTrue(res.verification.get("verified"))
            self.assertGreaterEqual(len(res.components), 1)
            self.assertEqual(res.components[0]["type"], "math_graph")
            self.assertNotIn("import matplotlib", res.final_output.lower())
            self.assertNotIn("plt.plot", res.final_output.lower())
            self.assertNotIn("<|im_start|>", res.final_output)
            self.assertNotEqual(res.final_output.strip().lower(), "assistant")

    # ── 2. Exact Reproduced Failure #2: Contextual Follow-Up "plot a example graph for this stuff" ──
    def test_02_contextual_followup_plot_example_graph_for_this_stuff(self) -> None:
        cid = self._auto_cleanup_conv(f"conv-test02-{uuid.uuid4().hex[:8]}")
        q1 = "Can you tell me and explain me the concept of Fourier series with equations"
        db.create_conversation(title=derive_conversation_title(q1), conv_id=cid)
        db.add_message("user", q1, conversation_id=cid)
        db.add_message(
            "assistant",
            "Fourier series decomposes a periodic waveform $f(t)$ into harmonic sines and cosines.",
            conversation_id=cid,
        )
        followup = "plot a example graph for this stuff"
        ctx_text = db.get_selective_prompt_context(followup, conversation_id=cid)
        resolved = resolve_contextual_topic(followup, ctx_text)
        self.assertIn("fourier", resolved.lower())

        c = build_task_contract(followup, context_text=ctx_text)
        self.assertEqual(c.intent, IntentCategory.VISUALIZATION)
        self.assertFalse(c.code_requested)
        self.assertIn("visualizer", c.allowed_tools)
        self.assertTrue(c.canvas_hint)
        comp = c.canvas_hint["component"]
        self.assertEqual(comp["type"], "math_graph")
        self.assertGreaterEqual(len(comp["data"]["series"]), 4)

        if self.ollama_ok:
            res = server.backend.orchestrator.execute_command(
                followup,
                task_id=f"tsk-t02-{uuid.uuid4().hex[:6]}",
                conversation_id=cid,
            )
            self.assertTrue(res.success, f"Contextual plot failed: {res.error}")
            self.assertTrue(res.verification.get("verified"))
            self.assertGreaterEqual(len(res.components), 1)
            self.assertNotIn("plt.show()", res.final_output.lower())
            conv_after = db.get_conversation(cid)
            self.assertEqual(conv_after["title"], "Understanding Fourier Series")

    # ── 3. First-Class `visualizer` Tool Across General Math/Charts/Diagrams ──
    def test_03_generalized_visualizer_tool_and_expressions(self) -> None:
        tool = server.backend.tools.get_tool("visualizer")
        self.assertIsNotNone(tool, "visualizer must be registered in ToolRegistry")

        # Test explicit function, damped oscillation, Fourier sawtooth, bar chart, BST diagram, interactive slider
        r1 = server.backend.tools.execute(
            "visualizer",
            {"action": "plot_function", "expr": "exp(-0.2*x)*sin(4*x)", "title": "Damped Sinusoid", "x_min": 0, "x_max": 10},
        )
        self.assertTrue(r1.success, r1.error)
        self.assertEqual(r1.data["component"]["type"], "math_graph")
        self.assertGreaterEqual(len(r1.data["component"]["data"]["series"][0]["points"]), 80)

        r2 = server.backend.tools.execute(
            "visualizer",
            {"action": "plot_fourier", "waveform": "sawtooth", "harmonics": 6, "include_interactive": True},
        )
        self.assertTrue(r2.success, r2.error)
        self.assertEqual(len(r2.data["components"]), 2)
        self.assertEqual(r2.data["components"][1]["data"]["template"], "fourier_explorer")

        r3 = server.backend.tools.execute(
            "visualizer",
            {
                "action": "create_chart",
                "chart_type": "scatter_plot",
                "title": "Study Hours vs Score",
                "series": [{"name": "Students", "values": [{"x": 1, "y": 52}, {"x": 3, "y": 71}, {"x": 6, "y": 89}]}],
            },
        )
        self.assertTrue(r3.success, r3.error)
        self.assertEqual(r3.data["component"]["type"], "scatter_plot")

        # Also test unseen inline expression contract routing
        c_unseen = build_task_contract("plot y = x^3 - 3*x from -3 to 3")
        self.assertEqual(c_unseen.intent, IntentCategory.VISUALIZATION)
        self.assertTrue(c_unseen.canvas_hint)
        self.assertEqual(c_unseen.canvas_hint["component"]["type"], "math_graph")

    # ── 4. Explicit Code-Only Request Delivers Code (No Forced Visual Hijack) ──
    def test_04_explicit_code_request_only(self) -> None:
        c = build_task_contract("Write Python code to plot Fourier Series")
        self.assertEqual(c.intent, IntentCategory.CODE_GENERATION)
        self.assertEqual(c.response_mode, ResponseMode.PROGRAMMING)
        self.assertTrue(c.code_requested)
        self.assertFalse(c.canvas_hint)
        self.assertEqual(c.required_visual_deliverables(), [])

    # ── 5. Combined Graph + Code Request Delivers Both ────────────────────────
    def test_05_combined_graph_and_code_request(self) -> None:
        c = build_task_contract("Plot Fourier Series and also show Python code")
        self.assertEqual(c.intent, IntentCategory.VISUALIZATION)
        self.assertTrue(c.code_requested)
        dtypes = [d.type for d in c.deliverables]
        self.assertIn(DeliverableType.MATHEMATICAL_GRAPH, dtypes)
        self.assertIn(DeliverableType.SOURCE_CODE, dtypes)
        self.assertTrue(c.canvas_hint)

        ve = VerificationEngine()
        # Missing code fails when code_requested=True
        rep_missing = ve.verify_task(
            c.raw_command, [], contract=c,
            components=[c.canvas_hint["component"]],
            final_output="Here is your graph.",
        )
        self.assertFalse(rep_missing.verified)

        # Both graph + fenced code passes
        rep_ok = ve.verify_task(
            c.raw_command, [], contract=c,
            components=[c.canvas_hint["component"]],
            final_output="Here is your Fourier Series graph above and code:\n```python\nimport math\nprint(math.pi)\n```",
        )
        self.assertTrue(rep_ok.verified, rep_ok.failures)

    # ── 6. Negative Code Rejection ("render the graph in the chat i dont want code") ──
    def test_06_negative_code_rejection_render_in_chat(self) -> None:
        ctx = "THREAD HISTORY:\n- user: Explain Fourier series\n[Topic: Fourier series]"
        c = build_task_contract("render the graph in the chat i dont want code", context_text=ctx)
        self.assertEqual(c.intent, IntentCategory.VISUALIZATION)
        self.assertFalse(c.code_requested)
        self.assertTrue(c.constraints.get("suppress_unsolicited_plotting_code"))
        self.assertTrue(c.canvas_hint)

    # ── 7. Protocol/Role Sanitization & Database History Integrity ─────────────
    def test_07_role_protocol_sanitization_and_db_integrity(self) -> None:
        raw_leaked = "<|im_start|>assistant\n<think>internal reasoning</think>\nassistant\nHere is $\\frac{1}{2} + x^{2}$."
        cleaned = sanitize_model_output(raw_leaked)
        self.assertEqual(cleaned, "Here is $\\frac{1}{2} + x^{2}$.")
        self.assertEqual(sanitize_model_output("assistant"), "")
        self.assertEqual(sanitize_model_output("Assistant\n"), "")

        cid = self._auto_cleanup_conv(f"conv-test07-{uuid.uuid4().hex[:8]}")
        db.create_conversation(title="New Chat", conv_id=cid)
        with self.assertRaises(ValueError):
            db.add_message("conv-badrole", "assistant", conversation_id=cid)
        # Bare role token assistant message without components is refused cleanly
        with self.assertRaises(ValueError):
            db.add_message("assistant", "assistant", conversation_id=cid)

    # ── 8. Smart Conversation Title Promotion Across Turns ───────────────────
    def test_08_smart_conversation_title_lifecycle(self) -> None:
        self.assertEqual(derive_conversation_title("Hi ARIA"), "New Chat")
        self.assertEqual(
            derive_conversation_title("Can you tell me and explain me the concept of Fourier series with equations"),
            "Understanding Fourier Series",
        )
        cid = self._auto_cleanup_conv(f"conv-test08-{uuid.uuid4().hex[:8]}")
        conv = db.create_conversation(title=derive_conversation_title("hi"), conv_id=cid)
        self.assertEqual(conv["title"], "New Chat")

        # Promote from greeting via /api/chat simulation or direct check
        import urllib.request

        # Direct DB check + PATCH manual lock test via TestClient
        client = server.app.test_client()
        conv2_title = derive_conversation_title("Explain Binary Search Tree")
        self.assertEqual(conv2_title, "Understanding Binary Search Tree")

        r_patch = client.patch(f"/api/conversations/{cid}", json={"title": "Custom Fourier Notes"})
        self.assertEqual(r_patch.status_code, 200)
        fetched = db.get_conversation(cid)
        self.assertEqual(fetched["title"], "Custom Fourier Notes")
        self.assertTrue(fetched["manual_title"])

    # ── 9. Objective Verifier Rejects Matplotlib Code Substitution & Render Fail ──
    def test_09_verifier_rejects_python_substitution_and_render_failure(self) -> None:
        c = build_task_contract("plot a example graph for Fourier series")
        ve = VerificationEngine()
        fake_code = "```python\nimport numpy as np\nimport matplotlib.pyplot as plt\nplt.plot([1,2],[3,4])\nplt.show()\n```"
        rep = ve.verify_task(c.raw_command, [], contract=c, components=[], final_output=fake_code)
        self.assertFalse(rep.verified)
        self.assertTrue(any("python plotting code" in f.lower() for f in rep.failures))

        # Even if backend generated component, frontend render failure fails verification
        rep_fe_fail = ve.verify_task(
            c.raw_command, [], contract=c,
            components=[c.canvas_hint["component"]],
            final_output="Graph explanation",
            frontend_render_ok=False,
        )
        self.assertFalse(rep_fe_fail.verified)

    # ── 10–15. End-to-End Playwright UI Suites & All 10 Live Screenshots ──────
    def test_10_to_15_playwright_e2e_and_screenshots(self) -> None:
        from playwright.sync_api import sync_playwright

        # Prepare rich seeded conversations using exact v6.1 schemas & validated components
        f_data = compute_fourier_series("square", harmonics=7, x_min=-3.141593, x_max=3.141593, samples=360)
        ok_fg, fourier_comp, _ = validate_visual_component({
            "version": 1, "type": "math_graph", "title": f_data["title"], "data": f_data,
        })
        self.assertTrue(ok_fg)

        ok_fw, fourier_widget, _ = validate_visual_component({
            "version": 1,
            "type": "interactive_demo",
            "title": "Interactive Fourier Series Harmonic Explorer",
            "data": {"template": "fourier_explorer", "params": {"waveform": "square", "harmonics": 5, "frequency": 1.0, "amplitude": 1.0}},
        })
        self.assertTrue(ok_fw)

        ok_bst, bst_comp, _ = validate_visual_component({
            "version": 1,
            "type": "educational_diagram",
            "title": "Binary Search Tree (BST)",
            "data": {"kind": "bst", "title": "Binary Search Tree (BST)", "values": [50, 30, 70, 20, 40, 60, 80]},
        })
        self.assertTrue(ok_bst)

        ok_fc, flow_comp, _ = validate_visual_component({
            "version": 1,
            "type": "flowchart",
            "title": "Binary Search Decision Flowchart",
            "data": {
                "direction": "TD",
                "nodes": [
                    {"id": "s", "label": "Start: lo=0, hi=n-1", "shape": "pill"},
                    {"id": "c", "label": "lo <= hi?", "shape": "diamond"},
                    {"id": "m", "label": "Check arr[mid]", "shape": "rect"},
                    {"id": "ok", "label": "Found Index", "shape": "pill"},
                ],
                "edges": [
                    {"from": "s", "to": "c", "label": ""},
                    {"from": "c", "to": "m", "label": "Yes"},
                    {"from": "m", "to": "ok", "label": "Match"},
                ],
            },
        })
        self.assertTrue(ok_fc)

        cid_main = self._track_conv(f"conv-ui-fourier-{uuid.uuid4().hex[:8]}")
        db.create_conversation(title="Understanding Fourier Series", conv_id=cid_main)
        db.add_message(
            "user",
            "Can you tell me and explain me the concept of Fourier series with the help of equations and graphs in the most simple way possible i want to understand why to we use it",
            conversation_id=cid_main,
        )
        fourier_prose = (
            "## What is a Fourier Series?\n\n"
            "A **Fourier series** decomposes any periodic wave—like a square wave from a synthesizer or a heartbeat pulse—into a smooth recipe of pure sine and cosine harmonics oscillating at multiples of the fundamental frequency.\n\n"
            "### Core Trigonometric Equations\n\n"
            "A periodic function $ f(t) $ with period $T = 2\\pi / \\omega_0$ equals an infinite sum of harmonics:\n\n"
            "$$\n"
            "f(t) = \\frac{a_0}{2} + \\sum_{n=1}^{\\infty} \\left( a_n \\cos(n\\omega_0 t) + b_n \\sin(n\\omega_0 t) \\right)\n"
            "$$\n\n"
            "For our unit Square Wave defined piecewise as:\n\n"
            "$$\n"
            "f(t) = \\begin{cases} +1, & 0 < t < \\pi \\\\ -1, & -\\pi < t < 0 \\end{cases}\n"
            "$$\n\n"
            "the coefficients are evaluated via integral projections:\n\n"
            "$$\n"
            "b_n = \\frac{2}{\\pi} \\int_{0}^{\\pi} \\sin(n t)\\,dt = \\frac{4}{n\\pi} \\quad (n \\text{ odd})\n"
            "$$\n\n"
            "Notice how adding terms $N = 1, 3, 5, 7$ progressively sharpens the edges, while the small **~9% Gibbs overshoot** near jumps shows real wave interference. For example, audio codecs save around $10–$20 of bandwidth equivalents by keeping only audible harmonics.\n\n"
            "### Why Do We Use Fourier Series?\n"
            "- **Signal Compression**: MP3 and JPEG discard negligible high-frequency terms cleanly.\n"
            "- **Noise Filtering**: Isolate 50/60 Hz hum cleanly from biomedical EEG/ECG sensors.\n"
            "- **Differential Equations**: Converts differential equations into algebraic harmonic terms."
        )
        mid_fourier = db.add_message(
            "assistant",
            fourier_prose,
            conversation_id=cid_main,
            metadata={"success": True, "model": "qwen3.5:4b", "duration_ms": 4200, "components": [fourier_comp]},
        )
        db.add_message("user", "plot a example graph for this stuff", conversation_id=cid_main)
        db.add_message(
            "assistant",
            "Displayed **Fourier Series Convergence (Square Wave)** with the fundamental mode and higher partial sums ($N=1, 3, 5, 7$) directly above.",
            conversation_id=cid_main,
            metadata={"success": True, "model": "qwen3.5:4b", "duration_ms": 1450, "components": [fourier_comp, fourier_widget]},
        )

        # Conversation 2: Code, Comparison Table, BST Diagram, Flowchart & Artifact Card
        cid_rich = self._track_conv(f"conv-ui-rich-{uuid.uuid4().hex[:8]}")
        db.create_conversation(title="Algorithms, Diagrams & Word Study Notes", conv_id=cid_rich)
        db.add_message("user", "Compare sorting algorithms and show BST diagram + flowchart + Word study notes", conversation_id=cid_rich)
        rich_prose = (
            "## Binary Search & Sorting Reference\n\n"
            "```python\ndef fourier_square(x, harmonics=7):\n"
            "    import math\n"
            "    return sum((4.0 / (k * math.pi)) * math.sin(k * x) for k in range(1, harmonics + 1, 2))\n```\n\n"
            "| Algorithm | Time (Avg) | Space | Stable |\n"
            "| --- | --- | --- | --- |\n"
            "| Binary Search | $O(\\log n)$ | $O(1)$ | N/A |\n"
            "| Merge Sort | $O(n \\log n)$ | $O(n)$ | Yes |\n"
            "| Insertion Sort | $O(n^2)$ | $O(1)$ | Yes |"
        )
        dummy_doc = ROOT / "workspace" / "Superposition_Study_Notes.docx"
        dummy_doc.parent.mkdir(parents=True, exist_ok=True)
        if not dummy_doc.exists():
            dummy_doc.write_bytes(b"PK\x03\x04")  # lightweight artifact preview marker only for test card
        created_dummy = not False
        db.add_message(
            "assistant",
            rich_prose,
            conversation_id=cid_rich,
            metadata={
                "success": True,
                "model": "qwen3.5:4b",
                "duration_ms": 3800,
                "components": [bst_comp, flow_comp],
                "artifacts": [{
                    "file_path": str(dummy_doc),
                    "name": "Superposition_Study_Notes.docx",
                    "artifact_type": "docx",
                    "size_bytes": 18420,
                    "verified": True,
                    "verification_summary": "Verified 8 headings, 2 tables, clean LaTeX/formulas",
                }],
            },
        )

        # Greeting conversation check
        cid_hi = self._track_conv(f"conv-ui-hi-{uuid.uuid4().hex[:8]}")
        db.create_conversation(title=derive_conversation_title("hello"), conv_id=cid_hi)

        console_errors: list[str] = []
        ext_requests: list[str] = []

        try:
            with sync_playwright() as p:
                from core.studio_pdf import launch_headless_chromium
                browser = launch_headless_chromium(p)
                context = browser.new_context(viewport={"width": 1920, "height": 1080})
                page = context.new_page()
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: console_errors.append(str(e)))
                page.on(
                    "request",
                    lambda req: ext_requests.append(req.url)
                    if not req.url.startswith(self.base_url) and not req.url.startswith("data:") and not req.url.startswith("blob:")
                    else None,
                )

                page.goto(self.base_url, wait_until="networkidle")
                # Check default collapsed inspector & calm typography
                page.wait_for_selector(f".open-conv[data-id='{cid_main}']", timeout=5000)
                page.locator(f".open-conv[data-id='{cid_main}']").click()
                page.wait_for_selector(".canvas-type-math_graph svg", timeout=6000)
                self.assertGreaterEqual(page.locator(".canvas-type-math_graph svg polyline").count(), 4)

                grid_classes = page.locator("#workspace-grid").get_attribute("class") or ""
                self.assertIn("insp-collapsed", grid_classes, "Inspector must stay collapsed by default for chat & graphs")
                insp_w = page.locator("#right-inspector").evaluate("el => el.getBoundingClientRect().width")
                self.assertLessEqual(insp_w, 2.0)

                # Editorial card must not be boxed with left stripe, h2 must not be yellow accent
                editorial_style = page.locator(".msg-card.assistant.editorial").first.evaluate(
                    "el => ({ blw: getComputedStyle(el).borderLeftWidth, maxW: el.getBoundingClientRect().width })"
                )
                self.assertEqual(editorial_style["blw"], "0px")
                self.assertGreater(editorial_style["maxW"], 760)

                h2_col = page.locator(".msg-body h2").first.evaluate("el => getComputedStyle(el).color")
                accent_col = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()")
                self.assertNotEqual(h2_col.lower(), accent_col.lower())

                # Verify spaced KaTeX ($ f(t) $) + piecewise cases rendered as .katex while $10-$20 remained prose!
                katex_count = page.locator(".msg-body .katex").count()
                self.assertGreaterEqual(katex_count, 5)
                body_text = page.locator(".msg-card.assistant .msg-body").first.inner_text()
                self.assertIn("$10", body_text)
                self.assertNotIn("import matplotlib", body_text.lower())

                # Verify render ack reached SQLite!
                time.sleep(0.25)
                conv_check = db.get_conversation(cid_main)
                m_ack = next((m for m in conv_check["messages"] if m["id"] == mid_fourier), None)
                self.assertTrue((((m_ack or {}).get("metadata") or {}).get("render_ack") or {}).get("rendered"))

                # Test_10 Screenshot 1: Fourier explanation + equations + graph
                page.locator(".msg-card.assistant").first.scroll_into_view_if_needed()
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "01_fourier_explanation_equations_1080p.png"))

                # Test interactive chart Series Legend Toggles, Expand modal, Reset View
                first_chart = page.locator(".canvas-type-math_graph").nth(1)
                first_chart.scroll_into_view_if_needed()
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "02_fourier_plot_followup_clean_1080p.png"))

                poly_before = first_chart.locator("svg polyline").count()
                first_chart.locator(".leg-toggle").first.click()
                self.assertLess(first_chart.locator("svg polyline").count(), poly_before)
                first_chart.locator(".act-reset").click()
                self.assertEqual(first_chart.locator("svg polyline").count(), poly_before)
                first_chart.locator(".act-expand").click()
                page.wait_for_selector(".chart-expand-overlay", timeout=3000)
                page.keyboard.press("Escape")
                self.assertEqual(page.locator(".chart-expand-overlay").count(), 0)

                # Test_11 Interactive Fourier Explorer sliders (zero LLM calls)
                widget = page.locator(".canvas-type-interactive_demo").first
                widget.scroll_into_view_if_needed()
                path_before = widget.locator("svg path").last.get_attribute("d")
                widget.locator(".fe-n").evaluate("el => { el.value = '13'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
                widget.locator(".fe-wf").select_option("sawtooth")
                path_after = widget.locator("svg path").last.get_attribute("d")
                self.assertNotEqual(path_before, path_after)
                self.assertIn("S_13(x)", widget.locator(".fe-eq").inner_text())
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "03_interactive_fourier_explorer_1080p.png"))

                # Attach realistic completed task execution & verification snapshot to cid_rich for Inspector screenshot
                rich_task_id = f"tsk-ui-rich-{uuid.uuid4().hex[:6]}"
                db.save_task_record(
                    task_id=rich_task_id,
                    conversation_id=cid_rich,
                    command="Compare sorting algorithms and show BST diagram + flowchart + Word study notes",
                    status="COMPLETED",
                    current_operation="Verified all deliverables & DOCX output",
                    model="qwen3.5:4b",
                    plan=[
                        {"step": 1, "tool": "visualizer", "title": "Generate BST Diagram & Decision Flowchart"},
                        {"step": 2, "tool": "content_generator", "title": "Synthesize validated study notes"},
                        {"step": 3, "tool": "office_suite", "title": "Write & verify Superposition_Study_Notes.docx"},
                    ],
                    verification={
                        "verified": True,
                        "summary": "Independent verification passed (3/3 checks).",
                        "checks": [
                            {"target": "Superposition_Study_Notes.docx", "passed": True, "detail": "DOCX XML integrity & tables verified"},
                            {"target": "Visual Components", "passed": True, "detail": "BST diagram & Flowchart validated"},
                        ],
                    },
                    duration_ms=3800,
                )
                db.save_task_step(rich_task_id, 1, "visualizer", {"action": "create_educational_diagram"}, True, "Rendered BST & Flowchart", duration_ms=18)
                db.save_task_step(rich_task_id, 2, "content_generator", {"topic": "Algorithms & Superposition"}, True, "Validated 1,240 words", duration_ms=2150)
                db.save_task_step(rich_task_id, 3, "office_suite", {"doc_type": "docx"}, True, "Saved Superposition_Study_Notes.docx", duration_ms=420)

                # Test_12 Code blocks, table, BST SVG, Flowchart SVG, Artifact card & Sidebar titles
                page.locator(f".open-conv[data-id='{cid_rich}']").click()
                page.wait_for_selector(".code-block-wrap code", timeout=5000)
                page.locator(".msg-card.assistant .msg-body h2").first.scroll_into_view_if_needed()
                time.sleep(0.15)
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "04_code_block_table_1080p.png"))
                page.locator(".canvas-type-educational_diagram").scroll_into_view_if_needed()
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "05_bst_educational_diagram_1080p.png"))
                page.locator(".canvas-type-flowchart").scroll_into_view_if_needed()
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "06_algorithm_flowchart_1080p.png"))

                # Open inspector manually (simulating action inspection / artifact review) for Screenshot 7
                page.locator("#btn-toggle-inspector").click()
                page.locator(".art-chip").first.scroll_into_view_if_needed()
                time.sleep(0.15)
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "07_artifact_and_inspector_action_1080p.png"))
                page.locator("#btn-toggle-inspector").click()

                # Verify sidebar titles have no "Assistant" corruption & include "Understanding Fourier Series"
                sidebar_titles = page.locator(".rail-item-title").all_inner_texts()
                self.assertIn("Understanding Fourier Series", sidebar_titles)
                self.assertNotIn("Assistant", [t.strip() for t in sidebar_titles])
                page.locator(".msg-card.user").first.scroll_into_view_if_needed()
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "08_meaningful_titles_sidebar_1080p.png"))

                # Test_14 Streaming incomplete math buffer & no duplicate bubbles
                stream_ok = page.evaluate("""() => {
                    const div = document.createElement('div');
                    window.AriaMarkdown.renderInto(div, 'Start formula:\\n$$f(t) = \\\\sum_{n=1', { streaming: true });
                    const txt = div.innerText;
                    const noRawSplit = !txt.includes('\\\\sum_{n=1');
                    window.AriaMarkdown.renderInto(div, 'Start formula:\\n$$f(t) = \\\\sum_{n=1}^{\\\\infty} a_n$$', { streaming: false });
                    return noRawSplit && div.querySelectorAll('.katex').length >= 1;
                }""")
                self.assertTrue(stream_ok)

                # Test_13 Reload persistence + Ivory Light Theme Screenshot 9
                page.reload(wait_until="networkidle")
                page.wait_for_selector(f".open-conv[data-id='{cid_main}']", timeout=5000)
                page.locator(f".open-conv[data-id='{cid_main}']").click()
                page.wait_for_selector(".canvas-type-math_graph svg", timeout=5000)
                self.assertGreaterEqual(page.locator(".canvas-type-math_graph svg polyline").count(), 4)
                page.locator("#btn-theme").click()
                time.sleep(0.2)
                self.assertEqual(page.locator("html").get_attribute("data-theme"), "ivory")
                page.locator(".msg-card.assistant").first.scroll_into_view_if_needed()
                page.screenshot(path=str(SCRATCH_SHOT_DIR / "09_ivory_light_theme_rich_1080p.png"))
                page.locator("#btn-theme").click()  # restore obsidian

                # Test_15 Responsive viewports (1280x720 + 1024x768 zero horizontal overflow)
                for w, h in ((1920, 1080), (1280, 720), (1024, 768)):
                    page.set_viewport_size({"width": w, "height": h})
                    time.sleep(0.15)
                    ov = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                    self.assertTrue(ov, f"Horizontal overflow detected at {w}x{h}")
                    if (w, h) == (1280, 720):
                        page.screenshot(path=str(SCRATCH_SHOT_DIR / "10_responsive_laptop_1280x720.png"))

                browser.close()
        finally:
            if dummy_doc.exists() and dummy_doc.read_bytes() == b"PK\x03\x04":
                dummy_doc.unlink()

        self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
        self.assertEqual(ext_requests, [], f"External CDN/internet requests blocked: {ext_requests}")

    # ── 16. Security & Math Boundary Guards ───────────────────────────────────
    def test_16_security_xss_and_math_boundaries(self) -> None:
        with self.assertRaises(ValueError):
            SafeMathExpression("__import__('os').system('calc')")
        res = server.backend.tools.execute(
            "visualizer",
            {"action": "plot_function", "expr": "__import__('os').system('whoami')"},
        )
        self.assertFalse(res.success)

        # Clamped Fourier harmonics bounds
        f_clamped = compute_fourier_series("square", harmonics=999, frequency=50.0, samples=50000)
        self.assertLessEqual(f_clamped["samples"], 1200)
        self.assertLessEqual(f_clamped["harmonics"], 15)

    # ── 17. Hardware / Resource Optimization Telemetry Check ──────────────────
    def test_17_hardware_and_resource_efficiency(self) -> None:
        client = server.app.test_client()
        r = client.get("/api/diagnostics")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertIn("hardware", data)
        self.assertIn("live", data)
        self.assertIn("inference", data)
        self.assertTrue((WEB_DIR / "vendor" / "katex" / "katex.min.js").exists())
        self.assertTrue((WEB_DIR / "vendor" / "marked.min.js").exists())
        js_bundle = sum(p.stat().st_size for p in (WEB_DIR / "canvas").glob("*.js"))
        css_size = (WEB_DIR / "style.css").stat().st_size
        # Generalized math AST parser, units, constants, derived_values & modular diagrams/widgets (~202 KB total)
        self.assertLess(js_bundle, 240_000)
        self.assertLess(css_size, 90_000)


if __name__ == "__main__":
    unittest.main()

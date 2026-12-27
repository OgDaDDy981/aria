"""
ARIA v7.0 — 21-Point Offline Adaptive UI, Generative Component Engine & Debloat Acceptance Suite.

Covers offline operation without internet access, concise vs rich adaptive response composition,
Fourier equations + graph without code, contextual follow-ups, explicit code requests,
side-by-side Comparison + Stack/Queue SVGs, zero-LLM interactive sliders/steppers/Quiz/Flashcards,
non-overlapping graph/flowchart layout, exact local .xlsx chart & measured metrics,
block-memoized long streaming + cancel, reload persistence, local /api/local_image preview/zoom,
XSS/SSRF/invalid schema rejection, zero external CDN/fonts, dependency/debloat verification,
backward-compatible Office/desktop/code execution, resource stability, and unseen adaptive topics.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
import zlib
import struct
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import openpyxl
from werkzeug.serving import make_server

import server
from config import TEMP_DIR, WEB_DIR
from core.canvas_schema import ALLOWED_COMPONENT_TYPES, validate_response_blocks, validate_visual_component
from core.contracts import DeliverableType, IntentCategory, ResponseMode
from core.hardware import hardware_monitor
from core.intent import build_task_contract, resolve_contextual_topic
from memory.database import db, derive_conversation_title

SCRATCH_SHOT_DIR = Path(
    os.environ.get("ARIA_TEST_SCREENSHOT_DIR") or (TEMP_DIR / "test_screenshots")
)


def _write_minimal_png(path: Path, width: int = 120, height: int = 80) -> None:
    """Create a valid solid gold-on-obsidian PNG file locally using stdlib zlib."""
    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)
        for x in range(width):
            is_border = x < 4 or y < 4 or x >= width - 4 or y >= height - 4
            is_diag = abs((x * height) - (y * width)) < width * 2
            if is_border or is_diag:
                raw_rows.extend((200, 170, 118, 255))
            else:
                raw_rows.extend((26, 29, 26, 255))

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw_rows)))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


class TestAriaV7OfflineAdaptive21(unittest.TestCase):
    httpd: Any = None
    server_thread: threading.Thread | None = None
    base_url: str = ""
    ollama_ok: bool = False
    tmp: Path
    _created_convs: list[str] = []
    _created_files: list[Path] = []
    prev_active_conv: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        SCRATCH_SHOT_DIR.mkdir(parents=True, exist_ok=True)
        cls.tmp = TEMP_DIR / f"aria_v7_test_{uuid.uuid4().hex[:6]}"
        cls.tmp.mkdir(parents=True, exist_ok=True)
        cls.prev_active_conv = db.get_pref("active_conversation_id", "")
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
        for art in db.list_artifacts(limit=300):
            if str(cls.tmp) in str(art.get("file_path", "")):
                db.delete_artifact_record(art["id"])
        for fp in cls._created_files:
            try:
                fp.unlink(missing_ok=True)
            except Exception:
                pass
        shutil.rmtree(cls.tmp, ignore_errors=True)
        if cls.prev_active_conv:
            try:
                db.set_pref("active_conversation_id", cls.prev_active_conv)
            except Exception:
                pass

    def _track_conv(self, cid: str) -> str:
        if cid and cid not in self._created_convs:
            self._created_convs.append(cid)
        self.addCleanup(lambda x=cid: db.delete_conversation(x))
        return cid

    def _require_ollama(self) -> None:
        if not self.ollama_ok:
            self.skipTest("Ollama daemon offline")

    # ── Test 02: Pure Conversational Reply ("Hi.") ───────────────────────────
    def test_02_greeting_stays_concise_plain_text(self) -> None:
        self._require_ollama()
        c = build_task_contract("Hi.")
        self.assertEqual(c.response_mode, ResponseMode.SHORT_ANSWER)
        self.assertEqual(c.allowed_tools, [])
        cid = self._track_conv(f"conv-v7-hi-{uuid.uuid4().hex[:6]}")
        db.create_conversation(title=derive_conversation_title("Hi."), conv_id=cid)
        r = server.backend.orchestrator.execute_command("Hi.", conversation_id=cid)
        self.assertTrue(r.success, r.error)
        self.assertEqual(r.components, [])
        self.assertLess(len(r.final_output.split()), 90)
        self.assertNotIn("<|im_start|>", r.final_output)
        self.assertNotEqual(r.final_output.strip().lower(), "assistant")

    # ── Test 03 & 04: Fourier Equations+Graph Without Code + Contextual Follow-up ──
    def test_03_04_fourier_and_contextual_followup(self) -> None:
        self._require_ollama()
        cid = self._track_conv(f"conv-v7-four-{uuid.uuid4().hex[:6]}")
        q1 = (
            "Can you tell me and explain me the concept of Fourier series "
            "with the help of equations and graphs in the most simple way possible "
            "i want to understand why to we use it"
        )
        db.create_conversation(title=derive_conversation_title(q1), conv_id=cid)
        r1 = server.backend.orchestrator.execute_command(q1, conversation_id=cid)
        self.assertTrue(r1.success, r1.error)
        self.assertEqual(r1.components[0]["type"], "math_graph")
        self.assertNotIn("import matplotlib", r1.final_output.lower())
        db.add_message("user", q1, conversation_id=cid)
        db.add_message("assistant", r1.final_output, conversation_id=cid, metadata={"components": r1.components})

        q2 = "plot a example graph for this stuff"
        ctx = db.get_selective_prompt_context(q2, conversation_id=cid)
        self.assertIn("fourier", resolve_contextual_topic(q2, ctx).lower())
        r2 = server.backend.orchestrator.execute_command(q2, conversation_id=cid)
        self.assertTrue(r2.success, r2.error)
        self.assertEqual(r2.components[0]["type"], "math_graph")
        self.assertNotIn("plt.show()", r2.final_output.lower())

    # ── Test 05: Explicit Python Code Request ────────────────────────────────
    def test_05_explicit_code_request_only_code(self) -> None:
        self._require_ollama()
        q = "Write Python code to plot a damped sine wave"
        c = build_task_contract(q)
        self.assertTrue(c.code_requested)
        self.assertEqual(c.response_mode, ResponseMode.PROGRAMMING)
        self.assertEqual(c.allowed_tools, [])
        cid = self._track_conv(f"conv-v7-code-{uuid.uuid4().hex[:6]}")
        db.create_conversation(title=derive_conversation_title(q), conv_id=cid)
        r = server.backend.orchestrator.execute_command(q, conversation_id=cid)
        self.assertTrue(r.success, r.error)
        self.assertIn("```python", r.final_output.lower())
        self.assertEqual(r.components, [])

    # ── Test 06: Structured Comparison ("Compare stack and queue") ───────────
    def test_06_compare_stack_and_queue_rich_visual(self) -> None:
        q = "Compare stack and queue"
        c = build_task_contract(q)
        self.assertEqual(c.response_mode, ResponseMode.COMPARISON)
        self.assertIn("visualizer", c.allowed_tools)
        # Conceptual comparisons route to runtime AI generation (zero hardcoded Stack-vs-Queue payload)
        self.assertEqual(c.canvas_hint, {})
        sample_cmp = {
            "version": 1,
            "type": "comparison",
            "title": "Stack vs Queue Comparison",
            "data": {
                "title": "Stack vs Queue",
                "summary": "LIFO vs FIFO",
                "items": [
                    {"title": "Stack", "diagram": {"kind": "stack", "items": ["10", "20"]}},
                    {"title": "Queue", "diagram": {"kind": "queue", "items": ["A", "B"]}},
                ],
            },
        }
        ok, _, err = validate_visual_component(sample_cmp)
        self.assertTrue(ok, err)

        if self.ollama_ok:
            cid = self._track_conv(f"conv-v7-cmp-{uuid.uuid4().hex[:6]}")
            db.create_conversation(title=derive_conversation_title(q), conv_id=cid)
            r = server.backend.orchestrator.execute_command(q, conversation_id=cid)
            self.assertTrue(r.success, r.error)
            self.assertEqual(r.components[0]["type"], "comparison")
            self.assertIn("|", r.final_output)

    # ── Test 12: Exact Local Spreadsheet (.xlsx) Chart + Measured Metrics ────
    def test_12_local_xlsx_exact_chart_and_metrics(self) -> None:
        xlsx_path = self.tmp / "quarterly_expenses.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Expenses"
        ws.append(["Department", "Budget_USD", "Spent_USD"])
        expected_rows = [("Compute", 420, 395), ("Storage", 185, 170), ("Audio", 95, 82), ("Testing", 310, 290)]
        for row in expected_rows:
            ws.append(list(row))
        wb.save(xlsx_path)

        q = "Plot a bar chart from quarterly_expenses.xlsx and summarize key metrics"
        c = build_task_contract(q, attachments=[{"name": xlsx_path.name, "path": str(xlsx_path)}])
        self.assertEqual(c.intent, IntentCategory.VISUALIZATION)
        comps = c.canvas_hint.get("components") or []
        self.assertEqual(len(comps), 2)
        chart_comp, metric_comp = comps
        self.assertEqual(chart_comp["type"], "bar_chart")
        self.assertEqual(chart_comp["data"]["labels"], ["Compute", "Storage", "Audio", "Testing"])
        self.assertEqual(chart_comp["data"]["series"][0]["values"], [420.0, 185.0, 95.0, 310.0])
        self.assertEqual(chart_comp["data"]["series"][1]["values"], [395.0, 170.0, 82.0, 290.0])
        self.assertIn(xlsx_path.name, chart_comp["data"]["source_note"])
        self.assertEqual(metric_comp["type"], "metric_summary")
        self.assertEqual(metric_comp["data"]["metrics"][0]["basis"], "measured")
        self.assertEqual(metric_comp["data"]["metrics"][0]["value"], 1010.0)

    # ── Test 15: Offline Local Image Endpoint + Sandbox Guard ────────────────
    def test_15_local_image_endpoint_and_sandbox(self) -> None:
        img_path = self.tmp / "offline_sample.png"
        _write_minimal_png(img_path)

        c = build_task_contract("Show attached local image", attachments=[{"name": img_path.name, "path": str(img_path)}])
        self.assertEqual(c.canvas_hint["component"]["type"], "image_gallery")

        client = server.app.test_client()
        ok_resp = client.get(f"/api/local_image?path={img_path}")
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.data[:4], b"\x89PNG")

        # Sandbox blocks OS system paths and non-image extensions
        bad_sys = client.get("/api/local_image?path=C:/Windows/System32/drivers/etc/hosts")
        self.assertIn(bad_sys.status_code, (400, 403))
        bad_ext = client.get(f"/api/local_image?path={ROOT / 'server.py'}")
        self.assertEqual(bad_ext.status_code, 400)

    # ── Test 16: Malicious Payload / XSS / External Image Rejection ──────────
    def test_16_xss_external_url_and_schema_rejection(self) -> None:
        ok_xss, comps_xss, errs_xss = validate_response_blocks({
            "version": 1,
            "blocks": [
                {"type": "image_gallery", "data": {"images": [{"path": "https://evil.example/tracker.png"}]}},
                {"type": "quiz", "data": {"questions": [{"question": "Q?<script>alert(1)</script>", "options": ["<b>A</b>", "B"], "correct_index": 0}]}},
            ],
        })
        self.assertTrue(ok_xss)
        self.assertEqual(len(comps_xss), 1)
        self.assertTrue(any("image_gallery" in e for e in errs_xss))
        q_txt = comps_xss[0]["data"]["questions"][0]["question"]
        self.assertNotIn("<script", q_txt.lower())

        ok_empty, _, _ = validate_response_blocks({"blocks": [{"type": "unknown_widget_xyz", "data": {}}]})
        self.assertFalse(ok_empty)

    # ── Test 17: Static Asset Zero External HTTP/CDN Audit ───────────────────
    def test_17_zero_external_cdn_links_in_web_assets(self) -> None:
        for asset in list(WEB_DIR.glob("*")) + list((WEB_DIR / "canvas").glob("*.js")):
            if asset.is_file() and asset.suffix.lower() in (".html", ".css", ".js"):
                txt = asset.read_text(encoding="utf-8", errors="ignore")
                self.assertNotRegex(txt, r"https?://(?:cdn|unpkg|jsdelivr|cdnjs|fonts\.googleapis|fonts\.gstatic)", msg=f"External CDN found in {asset.name}")

    # ── Test 18: Debloat, Removed Dead Deps & Expanded Storage Inventory ─────
    def test_18_debloat_pip_check_and_storage_inventory(self) -> None:
        res_pip = subprocess.run([sys.executable, "-m", "pip", "check"], capture_output=True, text=True, timeout=30)
        self.assertEqual(res_pip.returncode, 0, res_pip.stdout + res_pip.stderr)
        for pkg in ("pydantic", "pydantic_core"):
            r_imp = subprocess.run([sys.executable, "-c", f"import {pkg}"], capture_output=True, text=True)
            self.assertNotEqual(r_imp.returncode, 0, f"Unused package {pkg} should remain removed")
        self.assertFalse((ROOT / "design_plan.md").exists())
        self.assertFalse((ROOT / "memory" / "logs").exists())

        client = server.app.test_client()
        st = client.get("/api/storage").get_json()
        bd = st["breakdown"]
        for k in ("app_code_mb", "dist_build_mb", "browser_cache_mb", "pycache_mb", "reclaimable_mb"):
            self.assertIn(k, bd)
        dry = client.post("/api/storage/cleanup", json={"dry_run": True}).get_json()
        self.assertTrue(dry["dry_run"])
        self.assertIn("preview", dry)
        self.assertGreaterEqual(len(dry["preview"]), 1)

    # ── Test 19 & 20: Backward Compatibility + Repeated Turn Resource Stability ──
    def test_19_20_backward_compat_and_resource_stability(self) -> None:
        off = server.backend.tools.get_tool("office_suite")
        doc_p = self.tmp / "v7_compat.docx"
        out = off.execute({
            "doc_type": "docx",
            "filename": str(doc_p),
            "title": "ARIA v7 Regression Check",
            "content": (
                "# Verification\n\n## Offline Subsystem Integrity\n\n"
                "All local office automation, file sandboxing, Python execution, interactive mathematical curves, "
                "side-by-side comparison layouts, deterministic quiz grading, and storage cleanup routines "
                "continue operating reliably without external network requests following the ARIA v7.0 upgrade."
            ),
        })
        self.assertTrue(out.success, out.error)
        self.assertTrue(doc_p.exists())

        rss_samples = []
        for idx in range(4):
            server.backend.tools.execute("visualizer", {
                "action": "render_blocks",
                "blocks": [
                    {"type": "donut_chart", "title": f"Donut {idx}", "data": {"labels": ["A", "B", "C"], "series": [{"values": [30, 50, 20]}]}},
                    {"type": "metric_summary", "data": {"metrics": [{"label": "Sample", "value": idx, "basis": "measured"}]}},
                ],
            })
            rss_samples.append(hardware_monitor.get_live_metrics()["aria_rss_mb"])
        self.assertLess(rss_samples[-1] - rss_samples[0], 60.0)

    # ── Test 21: Unseen Non-Preset Topics via Live Local qwen3.5:4b ──────────
    def test_21_unseen_topics_adaptive_composition(self) -> None:
        self._require_ollama()
        cid = self._track_conv(f"conv-v7-unseen-{uuid.uuid4().hex[:6]}")
        db.create_conversation(title="Unseen Topics", conv_id=cid)

        r_donut = server.backend.orchestrator.execute_command(
            "Plot a donut chart for quarterly active users: Q1:120, Q2:190, Q3:260, Q4:340",
            conversation_id=cid,
        )
        self.assertTrue(r_donut.success, r_donut.error)
        self.assertEqual(r_donut.components[0]["type"], "donut_chart")

        r_quiz = server.backend.orchestrator.execute_command(
            "Make a 3-question multiple choice quiz about HTTP status codes",
            conversation_id=cid,
        )
        self.assertTrue(r_quiz.success, r_quiz.error)
        self.assertTrue(any(c.get("type") == "quiz" for c in r_quiz.components), f"Got {r_quiz.components}")

    # ── Tests 01, 07, 08, 09, 10, 11, 13, 14, 15(UI), 16(UI): End-to-End Playwright Offline Audit & Screenshots ──
    def test_01_07_08_09_10_11_13_14_playwright_offline_adaptive_ui_and_screenshots(self) -> None:
        from playwright.sync_api import sync_playwright

        # Stage local PNG + XLSX for live UI tests
        local_png = self.tmp / "chip_layout.png"
        _write_minimal_png(local_png, 200, 120)

        # Conversation A: Side-by-side Stack vs Queue Comparison + Diagrams
        cid_cmp = self._track_conv(f"conv-v7-ui-cmp-{uuid.uuid4().hex[:6]}")
        db.create_conversation(title="Stack vs Queue Comparison", conv_id=cid_cmp)
        db.add_message("user", "Compare stack and queue", conversation_id=cid_cmp)
        _, cmp_fixture, _ = validate_visual_component({
            "version": 1,
            "type": "comparison",
            "title": "Stack vs Queue Comparison",
            "data": {
                "title": "Stack (LIFO) vs Queue (FIFO)",
                "summary": "Ordering differences.",
                "items": [
                    {"title": "Stack (LIFO)", "attributes": {"Ordering": "LIFO"}, "diagram": {"kind": "stack", "title": "Stack", "items": ["10", "20"]}},
                    {"title": "Queue (FIFO)", "attributes": {"Ordering": "FIFO"}, "diagram": {"kind": "queue", "title": "Queue", "items": ["A", "B"]}},
                ],
            },
        })
        db.add_message(
            "assistant",
            "## Stack (LIFO) vs Queue (FIFO)\n\nStacks operate strictly from one end (**Top**), whereas queues decouple **Front** dequeue from **Rear** enqueue.\n\n| Operation | Stack | Queue |\n| --- | --- | --- |\n| Insert | `push(x)` O(1) | `enqueue(x)` O(1) |\n| Remove | `pop()` O(1) | `dequeue()` O(1) |",
            conversation_id=cid_cmp,
            metadata={"components": [cmp_fixture]},
        )

        # Conversation B: Interactive Quiz + Flashcards + Normal Explorer + Highlighted Array
        cid_study = self._track_conv(f"conv-v7-ui-study-{uuid.uuid4().hex[:6]}")
        db.create_conversation(title="Study Deck & Quiz", conv_id=cid_study)
        db.add_message("user", "Create a quiz and flashcards for data structures", conversation_id=cid_study)
        study_blocks = server.backend.tools.execute("visualizer", {
            "action": "render_blocks",
            "blocks": [
                {
                    "type": "quiz",
                    "title": "Linear Structures Check",
                    "data": {
                        "questions": [
                            {"question": "Which principle governs a Stack?", "type": "mcq", "options": ["FIFO", "LIFO", "Priority", "Random"], "correct_index": 1, "explanation": "Stacks remove the Last-In item first (LIFO)."},
                            {"question": "A circular buffer avoids O(n) array queue dequeue shifts.", "type": "tf", "options": ["True", "False"], "correct_index": 0, "explanation": "Advancing the head pointer modulo capacity is O(1)."},
                            {"question": "Time complexity of binary search on n sorted elements?", "type": "short", "correct_answer": "O(log n)", "explanation": "Halving the interval each step gives O(log n)."},
                        ]
                    },
                },
                {
                    "type": "flashcards",
                    "title": "Revision Cards",
                    "data": {
                        "cards": [
                            {"id": "fc1", "front": "What does LIFO stand for?", "back": "Last-In, First-Out (Stack ordering)", "hint": "Plates stacked on a tray", "tag": "Stack"},
                            {"id": "fc2", "front": "What causes Gibbs phenomenon?", "back": "Overshoot near jump discontinuities in finite Fourier sums.", "hint": "~9% overshoot", "tag": "Signals"},
                        ]
                    },
                },
                {"type": "interactive_demo", "title": "Interactive Normal Distribution Explorer", "data": {"template": "normal_explorer", "params": {"mean": 0.0, "sigma": 1.0}}},
                {"type": "interactive_demo", "title": "Interactive Stack Queue Simulator", "data": {"template": "stack_queue_demo", "params": {"mode": "stack", "items": [10, 25, 40]}}},
            ],
        }).data["components"]
        mid_study = db.add_message("assistant", "## Interactive Study & Exploration Modules\n\nAnswer cleanly offline below — zero LLM round-trips needed for grading.", conversation_id=cid_study, metadata={"components": study_blocks})

        # Conversation C: XLSX Donut Chart + Metric Summary + Timeline + Complex Graph/Flowchart/Array + Local Image
        cid_rich = self._track_conv(f"conv-v7-ui-rich-{uuid.uuid4().hex[:6]}")
        db.create_conversation(title="Budget Donut, Graphs & Media", conv_id=cid_rich)
        db.add_message("user", "Visualize quarterly budget donut, architecture graph, and attached chip image", conversation_id=cid_rich)
        rich_blocks = server.backend.tools.execute("visualizer", {
            "action": "render_blocks",
            "blocks": [
                {"type": "donut_chart", "title": "Offline Budget Split", "data": {"labels": ["Compute", "Storage", "Audio", "Testing"], "series": [{"values": [420, 185, 95, 310]}], "center_label": "$1,010", "source_note": "Exact quarterly_expenses.xlsx values"}},
                {"type": "metric_summary", "title": "Resource Telemetry Summary", "data": {"metrics": [{"label": "Total Spend", "value": "$1,010", "delta": "Within budget", "percent": 82, "basis": "measured"}, {"label": "Forecast Runrate", "value": "$1,150", "unit": "/qtr", "basis": "calculated"}, {"label": "Stress Budget", "value": "$1,500", "basis": "illustrative"}]}},
                {"type": "timeline", "title": "Offline Request Lifecycle", "data": {"steps": [{"title": "Intent & Contract", "detail": "Deterministic task classification", "meta": "0 ms"}, {"title": "Canvas Synthesis", "detail": "Validated JSON schema v1", "meta": "3 ms"}, {"title": "Live Streaming", "detail": "Block-memoized GFM + KaTeX", "meta": "Local"}]}},
                {"type": "educational_diagram", "title": "Array Search Highlights", "data": {"kind": "array", "values": [10, 20, 30, 40, 50, 60], "highlighted_indices": [1, 4]}},
                {"type": "educational_diagram", "title": "Service Topology Graph", "data": {"kind": "graph", "nodes": [{"id": "ui", "label": "WebView2 UI"}, {"id": "api", "label": "Flask Local"}, {"id": "orch", "label": "Orchestrator"}, {"id": "db", "label": "SQLite WAL"}, {"id": "llm", "label": "Ollama 4B"}], "edges": [{"from": "ui", "to": "api", "label": "SSE"}, {"from": "api", "to": "orch", "label": "Task"}, {"from": "orch", "to": "db", "label": "Save"}, {"from": "orch", "to": "llm", "label": "Infer"}]}},
                {"type": "flowchart", "title": "Validation Pipeline", "data": {"direction": "LR", "nodes": [{"id": "s", "label": "Draft", "shape": "pill"}, {"id": "v", "label": "Schema OK?", "shape": "diamond"}, {"id": "r", "label": "Render", "shape": "rect"}, {"id": "f", "label": "Repair", "shape": "rect"}], "edges": [{"from": "s", "to": "v"}, {"from": "v", "to": "r", "label": "Yes"}, {"from": "v", "to": "f", "label": "No"}, {"from": "f", "to": "v", "label": "Retry"}]}},
                {"type": "image_gallery", "title": "Local Chip Schematic", "data": {"images": [{"path": str(local_png), "name": "chip_layout.png", "caption": "Served offline via /api/local_image"}]}},
            ],
        }).data["components"]
        db.add_message("assistant", "All charts, telemetry cards, graphs, and local media rendered offline.", conversation_id=cid_rich, metadata={"components": rich_blocks})

        aborted_external: list[str] = []
        console_errors: list[str] = []

        with sync_playwright() as p:
            from core.studio_pdf import launch_headless_chromium
            browser = launch_headless_chromium(p)
            context = browser.new_context(viewport={"width": 1920, "height": 1080})
            page = context.new_page()

            # Test 01: Strictly abort ANY non-localhost network call (simulating zero internet!)
            def block_external(route):
                url = route.request.url
                if url.startswith(self.base_url) or url.startswith("data:") or url.startswith("blob:"):
                    route.continue_()
                else:
                    aborted_external.append(url)
                    route.abort()

            page.route("**/*", block_external)
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: console_errors.append(str(e)))

            page.goto(self.base_url, wait_until="networkidle")

            # Test 06 screenshot: Comparison Stack vs Queue + Stack/Queue diagrams
            page.wait_for_selector(f".open-conv[data-id='{cid_cmp}']", timeout=5000)
            page.locator(f".open-conv[data-id='{cid_cmp}']").click()
            page.wait_for_selector(".cmp-grid .cmp-card svg", timeout=5000)
            self.assertEqual(page.locator(".cmp-grid .cmp-card").count(), 2)
            self.assertEqual(page.locator(".cmp-grid .cmp-card svg").count(), 2)
            page.screenshot(path=str(SCRATCH_SHOT_DIR / "v7_01_comparison_stack_queue_1080p.png"))

            # Test 07, 09, 10, 14: Study Quiz + Flashcards + Normal Explorer (0 LLM calls!)
            page.locator(f".open-conv[data-id='{cid_study}']").click()
            page.wait_for_selector(".quiz-card", timeout=5000)
            chat_calls: list[str] = []
            page.on("request", lambda req: chat_calls.append(req.url) if "/api/chat" in req.url else None)

            # Grade quiz: Q0->idx 1 (right), Q1->idx 1 (wrong), Q2->"O(log n)" (right) => 2/3 (67%)
            page.locator(".quiz-opt[data-qi='0'][data-oi='1']").click()
            page.locator(".quiz-opt[data-qi='1'][data-oi='1']").click()
            page.locator(".quiz-short-in[data-qi='2']").fill("O(log n)")
            page.locator(".quiz-submit").click()
            self.assertIn("2/3 (67%)", page.locator(".canvas-type-quiz .canvas-badge").inner_text())
            self.assertEqual(page.locator(".quiz-fb").count(), 3)

            # Flip flashcard, show hint, mark known, advance to card 2
            page.locator(".fc-hint-btn").click()
            self.assertGreater(page.locator(".fc-hint").count(), 0)
            page.locator(".fc-flip").click()
            self.assertGreater(page.locator(".flashcard-face.is-back").count(), 0)
            page.locator(".fc-known").click()
            self.assertIn("1 Known", page.locator(".canvas-type-flashcards .canvas-badge").inner_text())

            # Adjust Normal explorer slider live + Stack Push/Pop (0 LLM calls)
            w_path_before = page.locator(".wave-svg path").get_attribute("d")
            page.locator(".w-s2").evaluate("el => { el.value = '1.8'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
            self.assertNotEqual(w_path_before, page.locator(".wave-svg path").get_attribute("d"))
            before_sq = page.locator(".sq-cells .algo-cell").count()
            page.locator(".sq-push").click()
            self.assertEqual(page.locator(".sq-cells .algo-cell").count(), before_sq + 1)
            page.locator(".sq-pop").click()
            self.assertEqual(page.locator(".sq-cells .algo-cell").count(), before_sq)
            self.assertEqual(chat_calls, [], "Interactive Quiz, Flashcards, and Normal Explorer must never trigger /api/chat")
            page.screenshot(path=str(SCRATCH_SHOT_DIR / "v7_02_study_quiz_flashcards_1080p.png"))

            # Test 10 & 14: Wait for widget state save, reload full page, confirm flashcard Known persisted!
            time.sleep(0.75)
            page.reload(wait_until="networkidle")
            page.wait_for_selector(f".open-conv[data-id='{cid_study}']", timeout=5000)
            page.locator(f".open-conv[data-id='{cid_study}']").click()
            page.wait_for_selector(".canvas-type-flashcards .canvas-badge", timeout=5000)
            self.assertIn("2/3 (67%)", page.locator(".canvas-type-quiz .canvas-badge").inner_text())
            self.assertIn("1 Known", page.locator(".canvas-type-flashcards .canvas-badge").inner_text())

            # Test 11, 12, 15: Rich conversation (Donut, Metric Summary, Graph, Flowchart, Local Gallery Zoom + Light theme)
            page.locator(f".open-conv[data-id='{cid_rich}']").click()
            page.wait_for_selector(".img-gallery-grid img", timeout=6000)
            nat_w = page.locator(".img-gallery-grid img").first.evaluate("img => img.naturalWidth")
            self.assertGreater(nat_w, 0)
            self.assertGreaterEqual(page.locator(".diag-box-hi").count(), 2)

            # Verify Graph node boxes do not overlap visually!
            node_rects = page.locator(".canvas-type-educational_diagram").nth(1).locator("svg rect.diag-box").evaluate_all(
                "els => els.map(e => { const r = e.getBoundingClientRect(); return {x:r.x,y:r.y,r:r.right,b:r.bottom}; })"
            )
            self.assertGreaterEqual(len(node_rects), 5)
            for i in range(len(node_rects)):
                for j in range(i + 1, len(node_rects)):
                    a, b = node_rects[i], node_rects[j]
                    overlap = not (a["r"] <= b["x"] or b["r"] <= a["x"] or a["b"] <= b["y"] or b["b"] <= a["y"])
                    self.assertFalse(overlap, f"Graph nodes {i} and {j} overlapped: {a} vs {b}")

            # Warm Ivory light theme screenshot of Donut + Metrics
            page.locator("#btn-theme").click()
            page.locator(".canvas-type-donut_chart").scroll_into_view_if_needed()
            page.screenshot(path=str(SCRATCH_SHOT_DIR / "v7_03_xlsx_donut_metrics_ivory_1080p.png"))
            page.locator("#btn-theme").click()

            page.locator(".canvas-type-educational_diagram").nth(1).scroll_into_view_if_needed()
            page.screenshot(path=str(SCRATCH_SHOT_DIR / "v7_04_graph_flowchart_1080p.png"))

            # Click thumbnail for lightbox modal screenshot then Esc close
            page.locator(".img-zoom-btn").first.click()
            page.wait_for_selector(".img-lightbox-overlay", timeout=3000)
            page.screenshot(path=str(SCRATCH_SHOT_DIR / "v7_05_local_image_gallery_zoom_1080p.png"))
            page.keyboard.press("Escape")
            self.assertEqual(page.locator(".img-lightbox-overlay").count(), 0)

            # Test 13 & 16(UI): Long block-memoized streaming + XSS neutrality via AriaMarkdown in browser
            stream_res = page.evaluate("""() => {
                const div = document.createElement('div');
                const chunk1 = ('## Analysis Section\\n\\n' + 'Formula: $E = mc^2$ and steady explanation text. '.repeat(28) + '\\n\\n```python\\nprint(42)\\n```\\n\\n[Partial Link](https://incompl');
                window.AriaMarkdown.renderInto(div, chunk1, { streaming: true });
                const hasScriptBefore = div.querySelectorAll('script').length;
                const xssTest = chunk1 + ')\\n\\n<script>window.__pwn=1;</script><img src=x onerror="window.__pwn=2">';
                window.AriaMarkdown.renderInto(div, xssTest, { streaming: false });
                return { htmlLen: div.innerHTML.length, pwn: window.__pwn || 0, katex: div.querySelectorAll('.katex').length };
            }""")
            self.assertEqual(stream_res["pwn"], 0)
            self.assertGreater(stream_res["katex"], 5)

            # 1280x720 Storage Clean responsive screenshot
            page.set_viewport_size({"width": 1280, "height": 720})
            if not page.locator("#btn-quick-storage").is_visible():
                page.locator("#pill-status").click()
            page.locator("#btn-quick-storage").click()
            page.wait_for_selector("#storage-breakdown-grid .metric-box", timeout=4000)
            page.screenshot(path=str(SCRATCH_SHOT_DIR / "v7_06_responsive_storage_720p.png"))

            context.close()
            browser.close()

        self.assertEqual(aborted_external, [], f"Blocked external requests attempted: {aborted_external}")
        self.assertEqual(console_errors, [], f"Browser console/page errors detected: {console_errors}")


if __name__ == "__main__":
    unittest.main()

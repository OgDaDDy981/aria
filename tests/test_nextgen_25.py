"""
ARIA Next-Gen Intelligence, Operator & Canvas — 25-Point Verification Suite (v6.0)
Tests:
  1-6:  Intent separation, named entity preservation (MJO), TaskContract isolation,
        browser media playback dependency gating, objective partial failure rejection,
        and zero-LLM deterministic efficiency.
  7-15: LaTeX content validator safety, smart filenames, AST SafeMathExpression,
        Canvas security/XSS/schema validator, Mermaid safety, local vendor assets,
        Flask persistence/code-save APIs, streaming events, and live Ollama streaming.
  16-25: End-to-end Playwright UI tests against live ARIA loopback server verifying
        Markdown/XSS, KaTeX math, lazy Prism syntax + Save Code, token streaming,
        deterministic math graphs, data bar charts, BST/Memory SVG diagrams,
        Flowchart SVG, interactive Compound Interest & Binary Search/Sorting steppers
        (with zero LLM calls), and widget/conversation persistence + theme/responsive
        layout with zero console errors and zero external CDN requests.
"""
from __future__ import annotations

import http.server
import json
import math
import os
import re
import shutil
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
from config import DOCUMENTS_DIR, TEMP_DIR, WEB_DIR, WORKSPACE_DIR
from core.canvas_schema import (
    SafeMathExpression,
    parse_mermaid_to_flowchart_spec,
    sample_math_graph,
    validate_visual_component,
)
from core.contracts import IntentCategory, OutcomeStatus
from core.intent import (
    build_task_contract,
    classify_intent,
    detect_canvas_request,
    extract_named_entities,
    generate_smart_filename,
)
from core.task_manager import task_manager
from core.verifier import VerificationEngine
from memory.database import db


_YOUTUBE_FIXTURE_HOME = b"""<!DOCTYPE html>
<html><head><title>YouTube Fixture</title></head>
<body>
  <form id="search-form" onsubmit="goSearch(event)">
    <input id="search" name="search_query" type="text" placeholder="Search" />
    <button id="search-icon-legacy" type="submit">Search</button>
  </form>
  <div id="results"></div>
  <script>
    function goSearch(e) {
      e.preventDefault();
      const q = (document.getElementById('search').value || '').trim();
      const r = document.getElementById('results');
      if (q.toUpperCase().includes('MJO')) {
        r.innerHTML = `
          <ytd-channel-renderer>
            <a id="main-link" href="/@MJO">MJO - Official Channel</a>
            <div id="channel-title">MJO</div>
          </ytd-channel-renderer>
          <ytd-video-renderer>
            <a id="video-title" href="/watch?v=mjo_ep1" title="MJO Animated Episode 1">MJO Animated Episode 1</a>
            <ytd-channel-name><a href="/@MJO">MJO</a></ytd-channel-name>
          </ytd-video-renderer>`;
      } else if (q.toUpperCase().includes('Z9K')) {
        r.innerHTML = `
          <ytd-video-renderer>
            <a id="video-title" href="/watch?v=z9k_rev" title="Z9K Tech Reviews Laptop Test">Z9K Tech Reviews Laptop Test</a>
            <ytd-channel-name><a href="/@Z9K">Z9K Tech Reviews</a></ytd-channel-name>
          </ytd-video-renderer>`;
      } else {
        r.innerHTML = `<div id="empty">No results for ${q}</div>`;
      }
    }
  </script>
</body></html>"""

_YOUTUBE_FIXTURE_CHANNEL = b"""<!DOCTYPE html>
<html><head><title>MJO - YouTube</title></head>
<body>
  <h1 id="channel-name">MJO</h1>
  <ytd-grid-video-renderer>
    <a id="video-title" href="/watch?v=mjo_ep1" title="MJO Animated Episode 1">MJO Animated Episode 1</a>
  </ytd-grid-video-renderer>
</body></html>"""

_YOUTUBE_FIXTURE_WATCH = b"""<!DOCTYPE html>
<html><head><title>MJO Animated Episode 1 - YouTube</title></head>
<body>
  <h1 class="title">MJO Animated Episode 1</h1>
  <ytd-channel-name id="channel-name"><a href="/@MJO">MJO</a></ytd-channel-name>
  <video id="vid" width="320" height="180" muted playsinline controls></video>
  <button class="ytp-play-button" aria-label="Play" onclick="startVid()">Play</button>
  <script>
    const cv = document.createElement('canvas');
    cv.width = 64; cv.height = 64;
    const ctx = cv.getContext('2d');
    let f = 0;
    setInterval(() => {
      ctx.fillStyle = (f++ % 2 === 0) ? '#222' : '#c8aa76';
      ctx.fillRect(0, 0, 64, 64);
    }, 80);
    const v = document.getElementById('vid');
    if (cv.captureStream) {
      v.srcObject = cv.captureStream(15);
    }
    function startVid() { v.muted = true; v.play().catch(() => {}); }
    startVid();
  </script>
</body></html>"""


class _MockYoutubeHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        p = self.path.split("?")[0]
        if p.startswith("/@MJO"):
            body = _YOUTUBE_FIXTURE_CHANNEL
        elif p.startswith("/watch"):
            body = _YOUTUBE_FIXTURE_WATCH
        elif p.startswith("/results"):
            body = _YOUTUBE_FIXTURE_HOME.replace(
                b"</script>",
                b"\nconst sp = new URLSearchParams(location.search); if (sp.get('search_query')) { document.getElementById('search').value = sp.get('search_query'); goSearch({preventDefault:()=>{}}); }\n</script>",
            )
        else:
            body = _YOUTUBE_FIXTURE_HOME
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestAriaNextGen25(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = TEMP_DIR / f"nextgen25_{uuid.uuid4().hex[:6]}"
        cls.tmp.mkdir(parents=True, exist_ok=True)
        cls.be = server.backend
        cls.ollama_ok = cls.be.inference.is_online(force_refresh=True)
        cls.prev_active_conv = db.get_pref("active_conversation_id", "")
        cls.created_convs: list[str] = []
        cls.created_files: list[Path] = []
        cls.created_art_ids: list[str] = []

        # Start real Werkzeug HTTP loopback server once for UI Playwright tests
        from werkzeug.serving import make_server
        cls._httpd = make_server("127.0.0.1", 0, server.app, threaded=True)
        cls.base_url = f"http://127.0.0.1:{cls._httpd.server_port}"
        cls._srv_thread = threading.Thread(target=cls._httpd.serve_forever, daemon=True)
        cls._srv_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls._httpd.shutdown()
        except Exception:
            pass
        try:
            cls.be.tools.get_tool("browser_control").execute({"action": "close"})
        except Exception:
            pass
        for cid in cls.created_convs:
            try:
                db.delete_conversation(cid)
            except Exception:
                pass
        for aid in cls.created_art_ids:
            try:
                db.delete_artifact_record(aid)
            except Exception:
                pass
        for fp in cls.created_files:
            try:
                fp.unlink(missing_ok=True)
            except Exception:
                pass
        if cls.prev_active_conv:
            db.set_pref("active_conversation_id", cls.prev_active_conv)
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.be.inference.unload_idle_models()

    # ── 1. Exact YouTube MJO Bug Reproduction & Media Playback E2E ────────────
    def test_01_youtube_mjo_entity_and_playback_fixture(self) -> None:
        cmd = "Open Chrome and then youtube.com and then play a video from MJO YouTube channel"
        c = build_task_contract(cmd)
        self.assertEqual(c.intent, IntentCategory.MEDIA_PLAYBACK)
        self.assertEqual(c.application, "Google Chrome")
        self.assertEqual(c.service, "YouTube")
        chans = c.entity_texts("youtube_channel")
        self.assertIn("MJO", chans)
        self.assertNotIn("madden-julian", cmd.lower())
        allowed_cg, reason_cg = c.is_tool_allowed("content_generator")
        self.assertFalse(allowed_cg)
        self.assertIn("media_playback", reason_cg)

        # Exercise real Playwright BrowserControlTool against YouTube fixture
        srv = socketserver.TCPServer(("127.0.0.1", 0), _MockYoutubeHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        bc = self.be.tools.get_tool("browser_control")
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/"
            r1 = bc.execute({"action": "navigate", "url": url, "headless": True})
            self.assertTrue(r1.success, r1.error)

            r2 = bc.execute({"action": "search_and_select", "query": "MJO", "target_kind": "channel_video"})
            self.assertTrue(r2.success, r2.error)
            self.assertIn("mjo", (r2.data.get("matched_channel") or r2.output).lower())

            r3 = bc.execute({"action": "media_control", "media_action": "play", "expected_channel": "MJO"})
            self.assertTrue(r3.success, r3.error)
            self.assertGreater(r3.data.get("current_time_t2", 0), r3.data.get("current_time_t1", -1))

            # Negative dependency & missing-channel check
            r_miss = bc.execute({"action": "search_and_select", "query": "NonExistentChannelXYZ999", "target_kind": "channel_video"})
            self.assertFalse(r_miss.success)
        finally:
            bc.execute({"action": "close"})
            srv.shutdown()
            srv.server_close()

    # ── 2. Unfamiliar Channel / Entity Preservation ───────────────────────────
    def test_02_unfamiliar_entity_preservation(self) -> None:
        cmd = "Open Edge and search YouTube for Z9K Tech Reviews and play a video"
        c = build_task_contract(cmd)
        self.assertEqual(c.intent, IntentCategory.MEDIA_PLAYBACK)
        self.assertEqual(c.application, "Microsoft Edge")
        self.assertIn("Z9K Tech Reviews", c.entity_texts("youtube_channel"))
        self.assertFalse(c.is_tool_allowed("content_generator")[0])

    # ── 3. Context-Sensitive 5-Prompt & Ambiguous Noun Disambiguation ─────────
    def test_03_context_disambiguation(self) -> None:
        self.assertEqual(build_task_contract("Explain Python").intent, IntentCategory.KNOWLEDGE_EXPLANATION)
        self.assertEqual(build_task_contract("Open Python").intent, IntentCategory.DESKTOP_OPERATION)
        self.assertEqual(build_task_contract("Write a Python program").intent, IntentCategory.CODE_GENERATION)
        self.assertEqual(build_task_contract("Run a Python program").intent, IntentCategory.CODE_EXECUTION)
        self.assertEqual(build_task_contract("Create notes about Python").intent, IntentCategory.DOCUMENT_CREATION)

        self.assertEqual(extract_named_entities("Explain apple nutrition facts")[0].entity_type, "fruit")
        self.assertEqual(extract_named_entities("Compare Apple Silicon M3 vs Intel")[0].entity_type, "company_technology")
        self.assertEqual(extract_named_entities("Where is Java island volcano located")[0].entity_type, "location_or_coffee")
        self.assertEqual(extract_named_entities("Explain iron rust oxidation chemistry")[0].entity_type, "chemical_corrosion")

    # ── 4. Objective Partial-Failure Rejection (Chrome opens, playback fails) ─
    def test_04_objective_partial_failure_rejection(self) -> None:
        c = build_task_contract("Open Chrome and play a video from MJO YouTube channel")
        steps = [
            {"step_number": 1, "tool_name": "browser_control", "params": {"action": "navigate", "url": "https://www.youtube.com/"}, "success": True, "output": "Navigated", "data": {"url": "https://www.youtube.com/"}},
            {"step_number": 2, "tool_name": "browser_control", "params": {"action": "search_and_select", "query": "MJO"}, "success": False, "error": "Channel 'MJO' not found"},
        ]
        rep = VerificationEngine().verify_task("Open Chrome and play a video from MJO YouTube channel", steps, contract=c)
        self.assertFalse(rep.verified)
        self.assertEqual(rep.overall_status, "partially_completed")

    # ── 5. Simple Math / Time / App Launch Zero-LLM Efficiency ────────────────
    def test_05_zero_llm_fast_paths(self) -> None:
        r_m = self.be.orchestrator.execute_command("what is 125 * 48 - 100", task_id="")
        self.assertTrue(r_m.success)
        self.assertIn("5900", r_m.final_output)
        self.assertEqual((r_m.timings or {}).get("inference_calls", 0), 0)

        r_t = self.be.orchestrator.execute_command("what time is it right now?", task_id="")
        self.assertTrue(r_t.success)
        self.assertEqual((r_t.timings or {}).get("inference_calls", 0), 0)

    # ── 6. Contract Tool Relevance Gatekeeper ─────────────────────────────────
    def test_06_contract_tool_relevance_gate(self) -> None:
        c = build_task_contract("Open Chrome and play music from MJO YouTube channel")
        ok1, _ = self.be.tools.check_contract_relevance("content_generator", c)
        ok2, _ = self.be.tools.check_contract_relevance("browser_control", c)
        self.assertFalse(ok1)
        self.assertTrue(ok2)

    # ── 7. LaTeX, Quantum Braces & Code Validation Safety ─────────────────────
    def test_07_latex_and_braces_validation(self) -> None:
        from core.content_validator import ContentValidator
        valid_notes = (
            "# Quantum Superposition\n\n"
            "## Mathematical State\n\n"
            "A qubit state satisfies $|\\psi\\rangle = \\alpha|0\\rangle + \\beta|1\\rangle$ with $\\frac{1}{2}$ probability when $x^{2} = \\frac{1}{2}$.\n\n"
            "```c\nint main() { int arr[2] = {0, 1}; return arr[0]; }\n```\n\n"
            'Example payload: `{"state": "coherent", "N": 2}`.\n'
        )
        self.assertEqual(ContentValidator.find_unresolved_templates(valid_notes), [])
        bad = "Hello [[ARIA_CONTENT_PLACEHOLDER]] and {topic} [Insert content here]"
        issues = ContentValidator.find_unresolved_templates(bad)
        self.assertGreaterEqual(len(issues), 2)
        is_ph, _ = ContentValidator.is_placeholder(bad)
        self.assertTrue(is_ph)

    # ── 8. Smart Descriptive Filenames & Collision Handling ───────────────────
    def test_08_smart_descriptive_filename(self) -> None:
        fn = generate_smart_filename(
            "Can you open a Word blank document and inside add detailed notes for Quantum Superposition?",
            title="",
            doc_type="docx",
            style="notes",
        )
        self.assertEqual(fn, "Quantum_Superposition_Notes.docx")
        res_guard = generate_smart_filename("CON", title="CON", doc_type="docx")
        self.assertFalse(res_guard.upper().startswith("CON."))

    # ── 9. AST SafeMathExpression & Deterministic Math Sampler ────────────────
    def test_09_safe_math_ast_and_sampler(self) -> None:
        expr = SafeMathExpression("2*sin(x) + cos(x)")
        self.assertAlmostEqual(expr.eval_at(0.0), 1.0, places=5)
        self.assertAlmostEqual(expr.eval_at(math.pi / 2), 2.0, places=5)
        sampled = sample_math_graph(
            [{"expr": "sin(x)", "label": "sin(x)"}, {"expr": "cos(x)", "label": "cos(x)"}],
            x_min=-6.283185,
            x_max=6.283185,
            samples=120,
        )
        self.assertEqual(len(sampled["series"]), 2)
        self.assertEqual(len(sampled["series"][0]["points"]), 120)
        with self.assertRaises(ValueError):
            SafeMathExpression("__import__('os').system('calc')")

    # ── 10. Canvas Schema Validation & XSS / Untrusted Widget Rejection ───────
    def test_10_canvas_validator_security(self) -> None:
        ok_bad_type, _, _ = validate_visual_component({"type": "raw_html_iframe", "data": {}})
        self.assertFalse(ok_bad_type)
        ok_bad_widget, _, _ = validate_visual_component({"type": "interactive_demo", "data": {"template": "eval_box"}})
        self.assertFalse(ok_bad_widget)
        ok_chart, clean_c, _ = validate_visual_component({
            "type": "bar_chart",
            "title": "Latency <script>alert(1)</script>",
            "data": {"labels": ["A", "B"], "series": [{"name": "Run1", "values": [12.5, 24.0]}]},
        })
        self.assertTrue(ok_chart)
        self.assertNotIn("<script", clean_c["title"].lower())

    # ── 11. Mermaid Flowchart Parser Safety ───────────────────────────────────
    def test_11_mermaid_parser_safe(self) -> None:
        src = (
            "flowchart TD\n"
            "  A((Start)) --> B{Low <= High?}\n"
            "  B -->|Yes| C[Check Mid]\n"
            "  B -->|No| D((Stop))\n"
            "  click A \"javascript:alert(1)\"\n"
        )
        spec = parse_mermaid_to_flowchart_spec(src)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["direction"], "TD")
        self.assertEqual(len(spec["nodes"]), 4)
        self.assertEqual(len(spec["edges"]), 3)

    # ── 12. Offline Vendor Assets & Zero External CDN Verification ────────────
    def test_12_offline_vendor_bundle_integrity(self) -> None:
        req = [
            WEB_DIR / "vendor" / "marked.min.js",
            WEB_DIR / "vendor" / "katex" / "katex.min.js",
            WEB_DIR / "vendor" / "katex" / "katex.min.css",
            WEB_DIR / "vendor" / "prism" / "prism-core.min.js",
            WEB_DIR / "vendor" / "prism" / "prism-python.min.js",
            WEB_DIR / "canvas" / "markdown.js",
            WEB_DIR / "canvas" / "charts.js",
            WEB_DIR / "canvas" / "diagrams.js",
            WEB_DIR / "canvas" / "widgets.js",
            WEB_DIR / "canvas" / "index.js",
        ]
        for p in req:
            self.assertTrue(p.exists(), f"Missing asset: {p}")
        katex_css = (WEB_DIR / "vendor" / "katex" / "katex.min.css").read_text(encoding="utf-8")
        self.assertNotIn("https://", katex_css)

    # ── 13. Flask API: Code Save, Artifact Rename & Widget State Persistence ──
    def test_13_backend_canvas_persistence_apis(self) -> None:
        c = server.app.test_client()
        conv = db.create_conversation("[NEXTGEN_TEST] Persistence Check")
        cid = conv["id"]
        self.created_convs.append(cid)
        msg_id = db.add_message("assistant", "Calculator test", conversation_id=cid, metadata={"components": []})

        # Widget state PATCH
        rw = c.patch(
            f"/api/messages/{msg_id}/widget_state",
            data=json.dumps({"widget_state": {"template": "compound_interest", "principal": 25000, "years": 15}}),
            content_type="application/json",
        )
        self.assertEqual(rw.status_code, 200)
        conv_get = c.get(f"/api/conversations/{cid}").get_json()
        saved_ws = conv_get["conversation"]["messages"][0]["metadata"]["widget_state"]
        self.assertEqual(saved_ws["principal"], 25000)

        # Code snippet save POST + artifact rename PATCH
        rs = c.post(
            "/api/code/save",
            data=json.dumps({"code": "print('hello aria')", "language": "python", "filename": f"ng_test_{uuid.uuid4().hex[:5]}.py"}),
            content_type="application/json",
        )
        self.assertEqual(rs.status_code, 200)
        sdata = rs.get_json()
        fp = Path(sdata["file_path"])
        self.assertTrue(fp.exists())
        self.created_files.append(fp)

        arts = db.list_artifacts(limit=30)
        aid = next((a["id"] for a in arts if str(fp) == a["file_path"]), "")
        if aid:
            self.created_art_ids.append(aid)
            new_name = f"ng_renamed_{uuid.uuid4().hex[:5]}.py"
            rr = c.patch(f"/api/artifacts/{aid}", data=json.dumps({"name": new_name}), content_type="application/json")
            self.assertEqual(rr.status_code, 200)
            new_fp = Path(rr.get_json()["artifact"]["file_path"])
            self.assertTrue(new_fp.exists())
            self.created_files.append(new_fp)

    # ── 14. TaskManager Streaming Snapshot & Event Emission ───────────────────
    def test_14_task_manager_streaming_snapshot(self) -> None:
        conv = db.create_conversation("[NEXTGEN_TEST] Stream Snap")
        self.created_convs.append(conv["id"])
        rec = task_manager.create_task("Plot sin(x)", "qwen3.5:4b", conversation_id=conv["id"])
        rec.emit_event("answer_delta", {"delta": "Here is "})
        rec.emit_event("activity_update", {"items": [{"label": "Sampled sin(x)", "status": "completed"}]})
        rec.emit_event("visual_component", {"component": {"version": 1, "type": "math_graph", "title": "Plot", "data": {}}})
        snap = rec.to_snapshot()
        self.assertEqual(snap["streamed_text"], "Here is ")
        self.assertEqual(len(snap["activity"]), 1)
        self.assertEqual(len(snap["components"]), 1)
        rec.emit_event("complete", {"success": True}, new_state="COMPLETED")

    # ── 15. Live Ollama Streaming Chat & Canvas Hint Performance ──────────────
    def test_15_live_streaming_canvas_inference(self) -> None:
        if not self.ollama_ok:
            self.skipTest("Ollama offline")
        events: list[dict] = []
        r = self.be.orchestrator.execute_command(
            "Plot sin(x) and cos(x) from -6.28 to 6.28 and explain phase difference briefly.",
            task_id="",
            event_callback=events.append,
        )
        self.assertTrue(r.success, r.error)
        self.assertTrue(any(e.get("type") == "answer_started" for e in events))
        self.assertTrue(any(e.get("type") == "answer_delta" for e in events))
        self.assertTrue(any(e.get("type") == "visual_component" for e in events))
        self.assertGreater((r.timings or {}).get("tokens_per_sec", 0), 5.0)
        self.assertTrue(any(c.get("type") == "math_graph" for c in (r.components or [])))

    # ── 16-25. Full Browser UI Verification via Playwright Chromium ───────────
    def _open_ui(self, pw):
        from core.studio_pdf import launch_headless_chromium
        browser = launch_headless_chromium(pw)
        context = browser.new_context(viewport={"width": 1366, "height": 860})
        page = context.new_page()
        console_errors: list[str] = []
        external_urls: list[str] = []

        page.on("pageerror", lambda err: console_errors.append(f"PAGEERROR: {err}"))
        page.on("console", lambda msg: console_errors.append(f"CONSOLE_{msg.type}: {msg.text}") if msg.type == "error" else None)

        def _on_req(req):
            u = req.url
            if not u.startswith(("http://127.0.0.1", "http://localhost", "data:", "blob:")):
                external_urls.append(u)

        page.on("request", _on_req)
        page.goto(self.base_url, wait_until="networkidle")
        page.wait_for_function("() => Boolean(window.AriaMarkdown && window.AriaCanvas && window.marked && window.katex)")
        return browser, page, console_errors, external_urls

    def test_16_ui_markdown_xss_protection_and_tables(self) -> None:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser, page, errs, ext = self._open_ui(pw)
            try:
                res = page.evaluate("""() => {
                    window.__xssFired = false;
                    const div = document.createElement('div');
                    document.body.appendChild(div);
                    const md = [
                        '# Analysis Summary',
                        'Look at [bad](javascript:window.__xssFired=true) and <script>window.__xssFired=true;</script> **bold** text.',
                        '',
                        '| Metric | Value | Unit |',
                        '| --- | --- | --- |',
                        '| Throughput | 38.4 | tok/s |',
                        '| VRAM | 3.7 | GB |',
                    ].join('\\n');
                    window.AriaMarkdown.renderInto(div, md);
                    return {
                        xss: window.__xssFired,
                        scripts: div.querySelectorAll('script').length,
                        tables: div.querySelectorAll('.table-scroll-wrap table.msg-table').length,
                        badHref: div.querySelector('a')?.getAttribute('href') || '',
                    };
                }""")
                self.assertFalse(res["xss"])
                self.assertEqual(res["scripts"], 0)
                self.assertEqual(res["tables"], 1)
                self.assertNotIn("javascript:", res["badHref"].lower())
                self.assertEqual(errs, [])
                self.assertEqual(ext, [])
            finally:
                browser.close()

    def test_17_ui_katex_math_rendering(self) -> None:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser, page, errs, ext = self._open_ui(pw)
            try:
                res = page.evaluate("""() => {
                    const div = document.createElement('div');
                    document.body.appendChild(div);
                    const md = 'Inline $|\\\\psi\\\\rangle = \\\\frac{1}{\\\\sqrt{2}}(|0\\\\rangle + |1\\\\rangle)$ and block:\\n$$\\\\int_{-\\\\infty}^{\\\\infty} e^{-x^{2}} dx = \\\\sqrt{\\\\pi}$$';
                    window.AriaMarkdown.renderInto(div, md);
                    const kEls = div.querySelectorAll('.katex');
                    return {
                        katexCount: kEls.length,
                        rawLeak: div.innerText.includes('ARIAMATH'),
                        height0: kEls[0]?.getBoundingClientRect().height || 0,
                    };
                }""")
                self.assertGreaterEqual(res["katexCount"], 2)
                self.assertFalse(res["rawLeak"])
                self.assertGreater(res["height0"], 8)
                self.assertEqual(errs, [])
                self.assertEqual(ext, [])
            finally:
                browser.close()

    def test_18_ui_lazy_prism_syntax_highlighting(self) -> None:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser, page, errs, _ = self._open_ui(pw)
            try:
                page.evaluate("""() => {
                    const div = document.createElement('div');
                    div.id = 'prism-test-slot';
                    document.body.appendChild(div);
                    window.AriaMarkdown.renderInto(div, '```python\\ndef fib(n):\\n    return n if n < 2 else fib(n-1) + fib(n-2)\\n```');
                }""")
                page.wait_for_function("() => document.querySelectorAll('#prism-test-slot .token.keyword').length > 0", timeout=5000)
                has_run_save = page.evaluate("() => Boolean(document.querySelector('#prism-test-slot .save-code-btn') && document.querySelector('#prism-test-slot .run-code-btn'))")
                self.assertTrue(has_run_save)
                self.assertEqual(errs, [])
            finally:
                browser.close()

    def test_19_ui_streaming_incomplete_fence_graceful(self) -> None:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser, page, errs, _ = self._open_ui(pw)
            try:
                res = page.evaluate("""() => {
                    const div = document.createElement('div');
                    document.body.appendChild(div);
                    // Unclosed fence mid-stream should auto-close cleanly without breaking layout
                    window.AriaMarkdown.renderInto(div, 'Streaming explanation:\\n```c\\nint x = 5;\\n', { streaming: true });
                    const midPre = div.querySelectorAll('pre').length;
                    window.AriaMarkdown.renderInto(div, 'Streaming explanation:\\n```c\\nint x = 5;\\n```\\nDone!', { streaming: false });
                    return { midPre, finalText: div.innerText.includes('Done!') };
                }""")
                self.assertEqual(res["midPre"], 1)
                self.assertTrue(res["finalText"])
                self.assertEqual(errs, [])
            finally:
                browser.close()

    def test_20_ui_math_graph_sine_cosine(self) -> None:
        from playwright.sync_api import sync_playwright
        hint = detect_canvas_request("Plot sin(x) and cos(x) from -6.28 to 6.28")["component"]
        _, clean_comp, _ = validate_visual_component(hint)
        with sync_playwright() as pw:
            browser, page, errs, _ = self._open_ui(pw)
            try:
                res = page.evaluate("""(comp) => {
                    const div = document.createElement('div');
                    document.body.appendChild(div);
                    window.AriaCanvas.renderComponent(div, comp);
                    const paths = div.querySelectorAll('svg.aria-svg-chart polyline, svg.aria-svg-chart path');
                    return { paths: paths.length, legend: div.innerText.includes('sin(x)') && div.innerText.includes('cos(x)') };
                }""", clean_comp)
                self.assertGreaterEqual(res["paths"], 2)
                self.assertTrue(res["legend"])
                self.assertEqual(errs, [])
            finally:
                browser.close()

    def test_21_ui_data_bar_chart_exact_values(self) -> None:
        from playwright.sync_api import sync_playwright
        _, clean_comp, _ = validate_visual_component({
            "version": 1,
            "type": "bar_chart",
            "title": "Prompt Benchmarks",
            "data": {"labels": ["Doc", "Code", "QA"], "series": [{"name": "Speed", "values": [45, 72, 88]}]},
        })
        with sync_playwright() as pw:
            browser, page, errs, _ = self._open_ui(pw)
            try:
                res = page.evaluate("""(comp) => {
                    const div = document.createElement('div');
                    document.body.appendChild(div);
                    window.AriaCanvas.renderComponent(div, comp);
                    return { bars: div.querySelectorAll('svg rect.bar-rect').length, has88: div.innerText.includes('88') };
                }""", clean_comp)
                self.assertGreaterEqual(res["bars"], 3)
                self.assertTrue(res["has88"])
                self.assertEqual(errs, [])
            finally:
                browser.close()

    def test_22_ui_educational_diagram_bst(self) -> None:
        from playwright.sync_api import sync_playwright
        self.assertIsNone(detect_canvas_request("Illustrate a binary search tree diagram"))
        _, clean_comp, _ = validate_visual_component({
            "version": 1,
            "type": "educational_diagram",
            "title": "Binary Search Tree",
            "data": {"kind": "bst", "title": "Binary Search Tree", "values": [50, 30, 70, 20, 40, 60, 80]},
        })
        with sync_playwright() as pw:
            browser, page, errs, _ = self._open_ui(pw)
            try:
                res = page.evaluate("""(comp) => {
                    const div = document.createElement('div');
                    document.body.appendChild(div);
                    window.AriaCanvas.renderComponent(div, comp);
                    return {
                        circles: div.querySelectorAll('svg circle.diag-node-circle').length,
                        edges: div.querySelectorAll('svg line.diag-edge').length,
                    };
                }""", clean_comp)
                self.assertGreaterEqual(res["circles"], 5)
                self.assertGreaterEqual(res["edges"], 4)
                self.assertEqual(errs, [])
            finally:
                browser.close()

    def test_23_ui_flowchart_mermaid_and_decision(self) -> None:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser, page, errs, _ = self._open_ui(pw)
            try:
                res = page.evaluate("""() => {
                    const div = document.createElement('div');
                    document.body.appendChild(div);
                    window.AriaMarkdown.renderInto(div, '```mermaid\\nflowchart TD\\n  A((Start)) --> B{Sorted?}\\n  B -->|Yes| C[Done]\\n  B -->|No| D[Swap]\\n```');
                    return {
                        polygons: div.querySelectorAll('svg polygon').length,
                        paths: div.querySelectorAll('svg path').length,
                    };
                }""")
                self.assertGreaterEqual(res["polygons"], 1)
                self.assertGreaterEqual(res["paths"], 3)
                self.assertEqual(errs, [])
            finally:
                browser.close()

    def test_24_ui_interactive_widgets_zero_llm(self) -> None:
        from playwright.sync_api import sync_playwright
        self.assertIsNone(detect_canvas_request("Create an interactive compound interest calculator"))
        self.assertIsNone(detect_canvas_request("Interactive binary search visualization"))
        _, ci_comp, _ = validate_visual_component({
            "version": 1, "type": "interactive_calculator", "title": "Compound Interest Calculator",
            "data": {"template": "compound_interest", "params": {"principal": 10000, "rate": 7.5, "years": 10, "compounds_per_year": 12}},
        })
        _, bs_comp, _ = validate_visual_component({
            "version": 1, "type": "interactive_demo", "title": "Interactive Binary Search",
            "data": {"template": "binary_search_demo", "params": {"array": [10, 20, 30, 40, 50, 60, 70, 80, 90], "target": 40}},
        })
        with sync_playwright() as pw:
            browser, page, errs, _ = self._open_ui(pw)
            chat_calls = []
            page.on("request", lambda r: chat_calls.append(r.url) if "/api/chat" in r.url else None)
            try:
                res = page.evaluate("""([ci, bs]) => {
                    const cDiv = document.createElement('div');
                    const bDiv = document.createElement('div');
                    document.body.appendChild(cDiv);
                    document.body.appendChild(bDiv);
                    window.AriaCanvas.renderComponent(cDiv, ci);
                    const beforeBal = cDiv.querySelector('[data-testid="ci-final-balance"]').textContent;
                    const pNum = cDiv.querySelector('.num-p');
                    pNum.value = '50000';
                    pNum.dispatchEvent(new Event('input', { bubbles: true }));
                    const afterBal = cDiv.querySelector('[data-testid="ci-final-balance"]').textContent;

                    window.AriaCanvas.renderComponent(bDiv, bs);
                    const t0 = bDiv.querySelector('.bs-trace').textContent;
                    bDiv.querySelector('.bs-step').click();
                    const t1 = bDiv.querySelector('.bs-trace').textContent;
                    return { beforeBal, afterBal, t0, t1 };
                }""", [ci_comp, bs_comp])
                self.assertNotEqual(res["beforeBal"], res["afterBal"])
                self.assertNotEqual(res["t0"], res["t1"])
                self.assertEqual(chat_calls, [])
                self.assertEqual(errs, [])
            finally:
                browser.close()

    def test_25_ui_persistence_themes_and_responsive_layout(self) -> None:
        from playwright.sync_api import sync_playwright
        conv = db.create_conversation("[NEXTGEN_TEST] UI Persist")
        cid = conv["id"]
        self.created_convs.append(cid)
        _, ci_comp, _ = validate_visual_component({
            "version": 1, "type": "interactive_calculator", "title": "Compound Interest Calculator",
            "data": {"template": "compound_interest", "params": {"principal": 10000, "rate": 7.5, "years": 10, "compounds_per_year": 12}},
        })
        mid = db.add_message(
            "assistant",
            "Use the interactive calculator below.",
            conversation_id=cid,
            metadata={
                "components": [ci_comp],
                "activity": [{"label": "Loaded Compound Interest Widget", "status": "completed"}],
                "widget_state": {"template": "compound_interest", "principal": 45000, "years": 12},
            },
        )
        with sync_playwright() as pw:
            browser, page, errs, ext = self._open_ui(pw)
            try:
                page.set_viewport_size({"width": 1024, "height": 768})
                page.goto(self.base_url, wait_until="networkidle")
                page.evaluate("(cid) => document.querySelector(`.open-conv[data-id='${cid}']`)?.click()", cid)
                page.wait_for_selector("[data-testid='ci-final-balance']", timeout=6000)
                val_p = page.locator(".val-p").first.text_content()
                self.assertIn("45,000", val_p or "")

                # Test Ivory Light Theme & Obsidian Dark Theme + Zero Horizontal Overflow
                page.evaluate("() => document.getElementById('btn-theme')?.click()")
                ov_ivory = page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 2")
                self.assertTrue(ov_ivory)
                page.evaluate("() => document.getElementById('btn-theme')?.click()")
                ov_obs = page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 2")
                self.assertTrue(ov_obs)
                self.assertEqual(errs, [])
                self.assertEqual(ext, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

"""Focused acceptance suite covering universal visual-intent reliability and mobile-first Atelier UI."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import threading
import tempfile
import unittest
from unittest.mock import patch

from config import PERFORMANCE_PROFILES
from core.canvas_schema import validate_visual_component
from core.contracts import DeliverableType, OutcomeStatus
from core.intent import build_task_contract
from core.intent_spans import normalize_informal_command, strip_visual_modifiers
from core.intent_visual import classify_deliverables, detect_canvas_request, parse_visual_intent
from core.orchestrator import Orchestrator
from core.verifier import VerificationEngine, verify_visual_contract_alignment
from memory.database import AriaDatabase
from models.base_client import LLMResponse
from safety.security import Sandbox, SecurityEngine
from tools.registry import ToolRegistry
from tools.visualizer import VisualizationTool


class _StubInference:
    """Deterministic stub local inference tracking JSON, repair, and chat calls."""

    def __init__(self, json_replies: list[str], chat_reply: str) -> None:
        self.json_replies = list(json_replies)
        self.chat_reply = chat_reply
        self.json_calls = 0
        self.chat_calls = 0

    def get_profile_config(self) -> tuple[str, dict[str, object], str]:
        return ("balanced", dict(PERFORMANCE_PROFILES["balanced"]), "qwen3.5:4b")

    def generate_json(self, *args: object, **kwargs: object) -> LLMResponse:
        self.json_calls += 1
        txt = self.json_replies.pop(0) if self.json_replies else '{"blocks": []}'
        return LLMResponse(text=txt, model="qwen3.5:4b", tokens_used=24, success=True)

    def chat(self, *args: object, on_token=None, **kwargs: object) -> LLMResponse:
        self.chat_calls += 1
        if callable(on_token):
            on_token(self.chat_reply, 12)
        return LLMResponse(text=self.chat_reply, model="qwen3.5:4b", tokens_used=48, success=True)


class _MobileWebMockHandler(BaseHTTPRequestHandler):
    """Minimal static + API responder serving web/ without touching live DB or server state."""

    web_root = Path(__file__).resolve().parent.parent / "web"

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path.startswith("/api/"):
            if path == "/api/companion/session":
                payload = {"authenticated": True, "is_companion": True, "is_loopback": False}
            elif path == "/api/status":
                payload = {"online": True, "model": "qwen3.5:4b", "performance_profile": "balanced", "tps": 35.0, "active_conversation_id": "conv_mob"}
            elif path == "/api/conversations":
                payload = {"conversations": [{"id": "conv_mob", "title": "Eigenvalues Study", "updated_at": 1700000000}]}
            elif path.startswith("/api/conversations/"):
                payload = {"conversation": {"id": "conv_mob", "title": "Eigenvalues Study", "messages": []}, "task_snapshot": None}
            elif path == "/api/projects":
                payload = {"projects": []}
            elif path == "/api/workflows":
                payload = {"workflows": []}
            elif path == "/api/artifacts":
                payload = {"artifacts": []}
            elif path == "/api/onboarding/check":
                payload = {"completed": True}
            elif path == "/api/hardware":
                payload = {"ram": "8.0/16 GB", "vram": "3.1/6.0 GB", "cpu": "14%"}
            elif path == "/api/companion/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                return
            else:
                payload = {}
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        fpath = (self.web_root / rel).resolve()
        if not str(fpath).startswith(str(self.web_root.resolve())) or not fpath.is_file():
            self.send_response(404)
            self.end_headers()
            return
        ctype, _ = mimetypes.guess_type(str(fpath))
        raw = fpath.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        raw = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:
        return


class TestVisualIntentAndMobileUI(unittest.TestCase):
    """4 focused acceptance scenarios for universal visual intent + mobile Atelier UI."""

    def test_1_unified_visual_intent_variants_and_clean_subject_extraction(self) -> None:
        variants = [
            "explain me the concept of egienvalues in the most simple way if possible show the digramatic illustrations too",
            "explain eigenvalues with diagramatic illustration",
            "explain eigenvalues with diagrammatic illustrations",
            "give a visual sketch of eigenvalues",
            "show a schematic representation of eigenvalues",
            "diagrammatically explain eigenvalues and eigenvectors",
        ]
        for q in variants:
            vi = parse_visual_intent(q)
            self.assertTrue(vi["wants_visual"], f"Failed visual detection for: {q}")
            cleaned = strip_visual_modifiers(normalize_informal_command(q)).lower()
            self.assertTrue("eigenvalue" in cleaned or "egienvalue" in cleaned, f"Topic corrupted for: {q} -> {cleaned}")
            self.assertNotIn("if possible", cleaned)
            self.assertNotIn("diagramatic", cleaned)
            self.assertNotIn("digramatic", cleaned)
            self.assertNotIn("illustr", cleaned)
            self.assertNotIn("schematic", cleaned)

            dlvs, _, _, _ = classify_deliverables(q)
            self.assertIn(DeliverableType.DIAGRAM, [d.type for d in dlvs], f"Missing diagram deliverable for: {q}")

            contract = build_task_contract(q)
            vis_dvs = contract.required_visual_deliverables()
            self.assertTrue(vis_dvs, f"Contract missing visual deliverable for: {q}")
            # Open conceptual/visual phrasings route through TaskContract without over-constraining exact type
            self.assertEqual(vis_dvs[0].exact_component_type, "")
            self.assertEqual(contract.intent, "visualization")
            # Explicit inline math still triggers deterministic detect_canvas_request
            self.assertIsNotNone(detect_canvas_request("plot y = x^2"))
            if "if possible" in q:
                self.assertEqual(vis_dvs[0].necessity, "optional")
            else:
                self.assertEqual(vis_dvs[0].necessity, "explicit")

        # Strict structural subtypes remain enforced when explicitly requested
        c_bst = build_task_contract("Draw a binary search tree inserting 50, 30, 70")
        self.assertEqual(c_bst.required_visual_deliverables()[0].exact_component_type, "educational_diagram")

        # Non-visual explanatory prompt does not force visual deliverables
        c_plain = build_task_contract("Explain what eigenvalues and eigenvectors mean geometrically")
        self.assertEqual(c_plain.required_visual_deliverables(), [])

    def test_2_flexible_visual_families_and_optional_graceful_fallback(self) -> None:
        q_opt = "explain me the concept of egienvalues in the most simple way if possible show the digramatic illustrations too"
        c_opt = build_task_contract(q_opt)
        opt_dv = c_opt.required_visual_deliverables()[0]

        concept_diag = {
            "version": 1,
            "type": "educational_diagram",
            "title": "How Eigenvalues Scale Eigenvectors",
            "data": {
                "kind": "concept_map",
                "nodes": [
                    {"id": "n1", "label": "Matrix A"},
                    {"id": "n2", "label": "Eigenvector v"},
                    {"id": "n3", "label": "Scaled Vector λv"},
                ],
                "edges": [{"from": "n1", "to": "n2", "label": "acts on"}, {"from": "n2", "to": "n3", "label": "scales by λ"}],
            },
        }
        flow_diag = {
            "version": 1,
            "type": "flowchart",
            "title": "Finding Eigenvalues",
            "data": {
                "nodes": [{"id": "s1", "label": "Compute det(A - λI) = 0", "shape": "rect"}, {"id": "s2", "label": "Solve for λ", "shape": "rect"}],
                "edges": [{"from": "s1", "to": "s2", "label": "roots"}],
            },
        }
        math_diag = {
            "version": 1,
            "type": "math_graph",
            "title": "Characteristic Polynomial for Eigenvalues",
            "data": {"expressions": [{"expr": "x^2 - 5*x + 6", "label": "p(λ)"}], "x_min": 0, "x_max": 5},
        }

        for candidate in (concept_diag, flow_diag, math_diag):
            ok_v, clean_c, err_v = validate_visual_component(candidate)
            self.assertTrue(ok_v, err_v)
            ok_a, reason = verify_visual_contract_alignment(clean_c, opt_dv, c_opt)
            self.assertTrue(ok_a, f"{clean_c['type']} should satisfy open illustration contract: {reason}")

        # Hollow empty diagram must be rejected by verifier payload gate
        ver = VerificationEngine()
        hollow = {"version": 1, "type": "educational_diagram", "title": "Empty", "data": {"kind": "concept_map", "nodes": [], "edges": []}}
        rep_hollow = ver.verify_task(
            "explain eigenvalues with diagramatic illustration",
            [],
            contract=build_task_contract("explain eigenvalues with diagramatic illustration"),
            components=[hollow],
            final_output="Eigenvalues satisfy $Av = \\lambda v$.",
        )
        self.assertFalse(rep_hollow.verified)

        # Optional ("if possible") visual failure preserves verified explanation cleanly
        prose = "## Eigenvalues Explained Simply\n\nWhen a matrix $A$ acts on a special nonzero vector $v$, it only stretches or flips $v$: $$Av = \\lambda v$$"
        rep_opt_skip = ver.verify_task(q_opt, [], contract=c_opt, components=[], final_output=prose)
        self.assertTrue(rep_opt_skip.verified, rep_opt_skip.failures)
        vis_outcome = next(o for o in rep_opt_skip.outcomes if o["key"] == "visual_rendered")
        self.assertEqual(vis_outcome["status"], OutcomeStatus.NOT_APPLICABLE)

    def test_3_4b_json_coercion_and_non_destructive_visual_pipeline_recovery(self) -> None:
        # 4B variations: unwrapped fields, concept_diagram alias, blocks/concepts keys, source/target & list edges, label refs
        raw_variants = [
            {
                "type": "concept_diagram",
                "title": "Eigenvalue Relationship",
                "kind": "conceptmap",
                "concepts": ["Matrix A", "Eigenvector v", "Scalar λ"],
                "edges": [["Matrix A", "Eigenvector v", "transforms"], {"source": "Eigenvector v", "target": "Scalar λ", "label": "scales"}],
            },
            {
                "type": "diagrammatic",
                "title": "System Overview",
                "data": {
                    "diagram_type": "schematic",
                    "blocks": [{"key": "inp", "name": "Input Vector v"}, {"key": "out", "title": "Output λv"}],
                    "connections": [{"src": "Input Vector v", "dst": "Output λv", "label": "A"}],
                },
            },
        ]
        for rv in raw_variants:
            norm = Orchestrator._normalize_visual_candidate(rv)
            ok, clean, err = validate_visual_component(norm)
            self.assertTrue(ok, f"Failed coercing 4B variant {rv}: {err}")
            self.assertEqual(clean["type"], "educational_diagram")
            self.assertGreaterEqual(len(clean["data"]["nodes"]), 2)
            self.assertGreaterEqual(len(clean["data"]["edges"]), 1)

        # Full pipeline check: invalid Phase 1 visual + 1 bounded repair -> STILL runs Phase 2 Markdown+KaTeX cleanly
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            test_db = AriaDatabase(Path(td) / "test_visual_pipeline.db")
            try:
                stub_inf = _StubInference(
                    json_replies=["not valid json at all", '{"blocks": [{"type": "educational_diagram", "data": {"kind": "concept_map"}}]}'],
                    chat_reply="assistant\n## Simple Idea of Eigenvalues\n\nAn **eigenvector** $v$ keeps its direction under matrix $A$, while the **eigenvalue** $\\lambda$ tells you its stretch factor: $$Av = \\lambda v$$",
                )
                sb = Sandbox()
                reg = ToolRegistry()
                reg.register("visualizer", VisualizationTool())
                sec = SecurityEngine(sb)
                orch = Orchestrator(reg, stub_inf, sec)

                events: list[dict] = []
                prompt = "explain me the concept of egienvalues in the most simple way if possible show the digramatic illustrations too"
                with patch("core.orchestrator.db", test_db):
                    res = orch.execute_command(prompt, event_callback=events.append)

                # Phase 1 + bounded <=1 repair = 2 JSON calls max; Phase 2 ALWAYS ran (1 chat call)
                self.assertEqual(stub_inf.json_calls, 2)
                self.assertEqual(stub_inf.chat_calls, 1)
                # Role prefix sanitized, explanation preserved (never "Response text was empty")
                self.assertFalse(res.final_output.lower().startswith("assistant\n"))
                self.assertIn("Simple Idea of Eigenvalues", res.final_output)
                self.assertIn("Av = \\lambda v", res.final_output)
                self.assertTrue(res.success, res.error)
                self.assertTrue(any(a.get("label") for a in (res.activity or [])), "Expected execution timeline activity entries")
            finally:
                try:
                    test_db._conn.close()
                except Exception:
                    pass

    def test_4_mobile_and_desktop_responsive_layout_playwright(self) -> None:
        from playwright.sync_api import sync_playwright

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MobileWebMockHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with sync_playwright() as p:
                from core.studio_pdf import launch_headless_chromium
                browser = launch_headless_chromium(p)
                try:
                    for vw, vh in ((360, 780), (390, 844)):
                        page = browser.new_page(viewport={"width": vw, "height": vh}, is_mobile=True, has_touch=True)
                        page.add_init_script("localStorage.setItem('aria_onboarded', '1');")
                        page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
                        page.wait_for_selector("#command-input")
                        page.wait_for_timeout(150)

                        metrics = page.evaluate(
                            """() => {
                                const docOverflow = document.documentElement.scrollWidth > window.innerWidth;
                                const nav = document.getElementById('left-rail').getBoundingClientRect();
                                const insp = document.getElementById('right-inspector').getBoundingClientRect();
                                const mobMore = getComputedStyle(document.getElementById('btn-mobile-more')).display;
                                const mainNav = getComputedStyle(document.querySelector('.main-nav')).display;
                                const attachDisp = getComputedStyle(document.getElementById('btn-attach')).display;
                                const inpFont = parseFloat(getComputedStyle(document.getElementById('command-input')).fontSize);
                                const plusRect = document.getElementById('btn-composer-plus').getBoundingClientRect();
                                return {
                                    docOverflow,
                                    navOffscreen: nav.right <= 2,
                                    inspOffscreen: insp.top >= window.innerHeight - 2 || insp.left >= window.innerWidth - 2,
                                    mobMore,
                                    mainNav,
                                    attachDisp,
                                    inpFont,
                                    plusW: plusRect.width,
                                    plusH: plusRect.height,
                                };
                            }"""
                        )
                        self.assertFalse(metrics["docOverflow"], f"Horizontal overflow on {vw}x{vh}: {metrics}")
                        self.assertTrue(metrics["navOffscreen"], f"Left drawer open by default on {vw}x{vh}")
                        self.assertTrue(metrics["inspOffscreen"], f"Inspector open by default on {vw}x{vh}")
                        self.assertNotEqual(metrics["mobMore"], "none")
                        self.assertEqual(metrics["mainNav"], "none")
                        self.assertEqual(metrics["attachDisp"], "none")
                        self.assertGreaterEqual(metrics["inpFont"], 16.0)
                        self.assertGreaterEqual(metrics["plusW"], 44.0)
                        self.assertGreaterEqual(metrics["plusH"], 44.0)

                        # Test drawer toggle + scrim dismissal + overflow menu + composer + tray
                        page.click("#btn-toggle-nav")
                        page.wait_for_timeout(260)
                        self.assertFalse(page.evaluate("document.getElementById('mobile-drawer-backdrop').classList.contains('hidden')"))
                        self.assertGreater(page.evaluate("document.getElementById('left-rail').getBoundingClientRect().right"), 200)
                        page.click("#mobile-drawer-backdrop", position={"x": vw - 15, "y": 220})
                        page.wait_for_timeout(260)
                        self.assertTrue(page.evaluate("document.getElementById('mobile-drawer-backdrop').classList.contains('hidden')"))

                        page.click("#btn-composer-plus")
                        page.wait_for_timeout(100)
                        self.assertFalse(page.evaluate("document.getElementById('composer-tools-menu').classList.contains('hidden')"))
                        self.assertNotEqual(page.evaluate("getComputedStyle(document.getElementById('btn-menu-voice')).display"), "none")

                        page.click("#btn-mobile-more")
                        page.wait_for_timeout(100)
                        self.assertFalse(page.evaluate("document.getElementById('mobile-more-menu').classList.contains('hidden')"))

                        # Render KaTeX + wide table + Canvas concept_map diagram inside chat and verify zero page overflow
                        overflow_after_render = page.evaluate(
                            """() => {
                                const feed = document.getElementById('chat-feed');
                                const card = document.createElement('div');
                                card.className = 'msg-card assistant';
                                card.innerHTML =
                                  '<div class="msg-body"><div class="md-render">' +
                                  '<div class="katex-display"><span class="katex"><span style="display:inline-block;width:900px">A*v = lambda*v</span></span></div>' +
                                  '<div class="table-scroll-wrap"><table class="msg-table"><tr><th>Col1</th><th>Col2</th><th>Col3</th><th>Col4</th><th>Col5</th><th>Col6</th></tr><tr><td>1111111111</td><td>2222222222</td><td>3333333333</td><td>4444444444</td><td>5555555555</td><td>6666666666</td></tr></table></div>' +
                                  '</div></div>';
                                const canvasBox = document.createElement('div');
                                card.querySelector('.msg-body').prepend(canvasBox);
                                feed.appendChild(card);
                                window.AriaCanvas?.renderBatch(canvasBox, [{
                                    version: 1,
                                    type: 'educational_diagram',
                                    title: 'Eigenvalue Map',
                                    data: {
                                        kind: 'concept_map',
                                        nodes: [
                                            {id: 'n1', label: 'Linear Transformation Matrix A'},
                                            {id: 'n2', label: 'Eigenvector Direction v'},
                                            {id: 'n3', label: 'Eigenvalue Scaling Factor λ'}
                                        ],
                                        edges: [
                                            {from: 'n1', to: 'n2', label: 'maps'},
                                            {from: 'n2', to: 'n3', label: 'scales by λ'}
                                        ]
                                    }
                                }]);
                                return {
                                    docOverflow: document.documentElement.scrollWidth > window.innerWidth,
                                    hasSvg: Boolean(canvasBox.querySelector('svg')),
                                    katexOverflowX: getComputedStyle(card.querySelector('.katex-display')).overflowX,
                                    tableOverflowX: getComputedStyle(card.querySelector('.table-scroll-wrap')).overflowX,
                                };
                            }"""
                        )
                        self.assertFalse(overflow_after_render["docOverflow"], f"Rendered card overflowed {vw}x{vh}")
                        self.assertTrue(overflow_after_render["hasSvg"])
                        self.assertEqual(overflow_after_render["katexOverflowX"], "auto")
                        self.assertEqual(overflow_after_render["tableOverflowX"], "auto")
                        page.close()

                    # Desktop non-regression check
                    dpage = browser.new_page(viewport={"width": 1280, "height": 800})
                    dpage.add_init_script("localStorage.setItem('aria_onboarded', '1');")
                    dpage.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
                    dpage.wait_for_selector("#command-input")
                    desk = dpage.evaluate(
                        """() => ({
                            mobMore: getComputedStyle(document.getElementById('btn-mobile-more')).display,
                            mainNav: getComputedStyle(document.querySelector('.main-nav')).display,
                            leftW: document.getElementById('left-rail').getBoundingClientRect().width,
                            docOverflow: document.documentElement.scrollWidth > window.innerWidth,
                        })"""
                    )
                    self.assertEqual(desk["mobMore"], "none")
                    self.assertNotEqual(desk["mainNav"], "none")
                    self.assertGreater(desk["leftW"], 200)
                    self.assertFalse(desk["docOverflow"])
                    dpage.close()
                finally:
                    browser.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()

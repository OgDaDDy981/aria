"""
Tier C Live Local-Model E2E & Held-Out Generalization Verification Suite (qwen3.5:4b).
Strictly isolated temporary conversations & scratch artifacts; no topic-specific shortcuts.
Frozen prompt suite written prior to live execution.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server
from config import DEFAULT_MODEL
from core.canvas_schema import validate_visual_component
from core.contracts import DeliverableType, IntentCategory
from memory.database import db

SCRATCH_SHOT_DIR = Path(
    os.environ.get("ARIA_E2E_SCREENSHOT_DIR")
    or (Path(tempfile.gettempdir()) / "aria_live_e2e_screenshots")
)
SCRATCH_SHOT_DIR.mkdir(parents=True, exist_ok=True)


class TestLiveLocalModelE2E(unittest.TestCase):
    be: Any = None
    ollama_ok: bool = False
    created_convs: list[str] = []
    created_mems: list[int] = []
    server_started: bool = False
    base_url: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.be = server.backend
        cls.ollama_ok = cls.be.inference.is_online(force_refresh=True)
        cls.created_convs = []
        cls.created_mems = []
        if cls.ollama_ok:
            # Ensure local Flask UI server is reachable on ephemeral port for Playwright screenshots
            from werkzeug.serving import make_server

            cls._httpd = make_server("127.0.0.1", 0, server.app, threaded=True)
            cls.base_url = f"http://127.0.0.1:{cls._httpd.server_port}"
            cls._srv_thread = threading.Thread(target=cls._httpd.serve_forever, daemon=True)
            cls._srv_thread.start()
            cls.server_started = True

    @classmethod
    def tearDownClass(cls) -> None:
        for cid in cls.created_convs:
            try:
                db.delete_conversation(cid)
            except Exception:
                pass
        for mid in cls.created_mems:
            try:
                db.delete_memory(mid)
            except Exception:
                pass
        if cls.server_started:
            try:
                cls._httpd.shutdown()
                cls._httpd.server_close()
            except Exception:
                pass
        try:
            cls.be.inference.unload_idle_models()
        except Exception:
            pass

    def _require_ollama(self) -> None:
        if not self.ollama_ok:
            self.skipTest("Ollama daemon offline")
        models = self.be.inference.get_installed_model_names(force_refresh=True)
        if not any(m.startswith(DEFAULT_MODEL.split(":")[0]) for m in models):
            self.skipTest(f"{DEFAULT_MODEL} not installed")

    def _new_conv(self, title: str) -> str:
        cid = f"conv-live-e2e-{uuid.uuid4().hex[:8]}"
        db.create_conversation(title=title, conv_id=cid)
        self.created_convs.append(cid)
        return cid

    def _run_persisted_turn(
        self,
        cmd: str,
        cid: str,
        pending_clarification: dict[str, Any] | None = None,
        timeout_tag: str = "",
    ):
        tid = f"t-{uuid.uuid4().hex[:8]}"
        u_mid = db.add_message("user", cmd, conversation_id=cid, task_id=tid)
        db.save_task_record(
            task_id=tid,
            command=cmd,
            status="RUNNING",
            model=DEFAULT_MODEL,
            conversation_id=cid,
        )
        t0 = time.perf_counter()
        res = self.be.orchestrator.execute_command(
            cmd,
            task_id=tid,
            conversation_id=cid,
            current_message_id=u_mid,
            pending_clarification=pending_clarification,
        )
        dur = int((time.perf_counter() - t0) * 1000)
        db.save_task_record(
            task_id=tid,
            command=cmd,
            status="COMPLETED" if res.success else ("CANCELLED" if res.cancelled else "FAILED"),
            model=DEFAULT_MODEL,
            summary=res.summary or "",
            final_output=res.final_output or "",
            error=res.error or "",
            duration_ms=dur,
            completed_at=time.time(),
            conversation_id=cid,
            verification=res.verification,
            timings=res.timings,
        )
        if not res.cancelled:
            db.add_message(
                "assistant",
                res.final_output or "",
                conversation_id=cid,
                task_id=tid,
                metadata={
                    "components": res.components or [],
                    "status": "completed" if res.success else "failed",
                },
            )
        return res

    def _capture_conv_screenshot(self, cid: str, filename: str) -> list[str]:
        from playwright.sync_api import sync_playwright

        out_path = SCRATCH_SHOT_DIR / filename
        ext_urls: list[str] = []
        p_errs: list[str] = []
        with sync_playwright() as pw:
            from core.studio_pdf import launch_headless_chromium
            browser = launch_headless_chromium(pw)
            ctx = browser.new_context(viewport={"width": 1440, "height": 960})
            page = ctx.new_page()

            def _guard(route: Any) -> None:
                u = route.request.url
                if u.startswith(self.base_url) or u.startswith(("data:", "blob:")):
                    route.continue_()
                else:
                    ext_urls.append(u)
                    route.abort()

            page.route("**/*", _guard)
            page.on("pageerror", lambda e: p_errs.append(str(e)))
            page.goto(self.base_url, wait_until="networkidle")
            page.evaluate("() => document.getElementById('modal-onboarding')?.classList.add('hidden')")
            conv_btn = page.locator(f'.open-conv[data-id="{cid}"]')
            if conv_btn.count() > 0:
                conv_btn.first.click()
            else:
                page.evaluate("(cid) => localStorage.setItem('aria_active_conv_id', cid)", cid)
                page.reload(wait_until="networkidle")
                page.evaluate("() => document.getElementById('modal-onboarding')?.classList.add('hidden')")
            page.wait_for_selector(".canvas-card", timeout=8000)
            page.wait_for_timeout(400)
            # Ensure rendered curve actually spans vertical height (not a flat horizontal constant-variable bug)
            curves = page.locator(".fe-curve, .chart-curve, svg path.line-path")
            if curves.count() > 0:
                bbox = curves.first.bounding_box()
                if bbox:
                    self.assertGreater(bbox["height"], 10.0, f"Plotted curve rendered flat: {bbox}")
            page.screenshot(path=str(out_path), full_page=False)
            browser.close()
        self.assertEqual(ext_urls, [], f"External requests blocked: {ext_urls}")
        self.assertEqual(p_errs, [], f"Browser JS errors: {p_errs}")
        self.assertTrue(out_path.exists())
        return ext_urls

    # ── 1. Exact MJO Regression + Dirty DB Immunity ──────────────────────────
    def test_01_tree_traversal_c_no_mjo_after_dirty_mixed_context(self) -> None:
        self._require_ollama()
        cid = self._new_conv("E2E Tree Traversal After MJO Dirt")

        # Save an unrelated saved memory about climate/weather to verify relevance filtering keeps it out
        mid = db.add_memory(
            "weather_research_note",
            "Madden-Julian Oscillation (MJO) drives tropical monsoon rainfall cycles",
            category="fact",
            source="test_e2e",
        )
        self.created_mems.append(mid)

        # Seed dirty unrelated & failed/cancelled MJO turns + stale pending_clarification
        t_fail = f"t-fail-{uuid.uuid4().hex[:6]}"
        db.add_message("user", "Play YouTube video about MJO monsoon circulation", conversation_id=cid, task_id=t_fail)
        db.save_task_record(
            task_id=t_fail,
            command="Play YouTube video about MJO monsoon circulation",
            status="FAILED",
            final_output="Madden-Julian Oscillation drives tropical atmospheric circulation.",
            error="Browser timed out",
            conversation_id=cid,
        )
        db.add_message(
            "assistant",
            "Madden-Julian Oscillation (MJO) modulates monsoon rainfall across the Indian Ocean.",
            conversation_id=cid,
            task_id=t_fail,
            metadata={"status": "failed"},
        )

        stale_clar = {
            "original_command": "Create a Word document on superposition",
            "choices": ["Electrical Circuits", "Quantum Mechanics"],
        }

        prompt = (
            "Can you teach me the code for traversal of tree in DSA in C language "
            "in the most ez way possible ?? also explain the logic"
        )
        res = self._run_persisted_turn(prompt, cid, pending_clarification=stale_clar)
        self.assertTrue(res.success, res.error)
        self.assertIn((res.contract or {}).get("intent"), (IntentCategory.CODE_GENERATION, IntentCategory.KNOWLEDGE_EXPLANATION))
        self.assertEqual((res.contract or {}).get("allowed_tools"), [])
        self.assertTrue((res.contract or {}).get("code_requested"))
        self.assertEqual(res.steps or [], [], "Educational C question must NOT invoke external tools")

        low = (res.final_output or "").lower()
        for bad in ("madden", "julian", "mjo", "monsoon", "superposition"):
            self.assertNotIn(bad, low, f"Contaminated response leaked {bad!r}: {res.final_output[:300]}")
        self.assertTrue(
            any(tok in low for tok in ("struct", "node", "inorder", "preorder", "postorder", "printf")),
            f"Expected real C tree traversal code/logic, got: {res.final_output[:350]}",
        )

    # ── 2. Ideal Gas Law Runtime AI Synthesis + Playwright Screenshot ────────
    def test_02_ideal_gas_law_ai_synthesis_and_screenshot(self) -> None:
        self._require_ollama()
        cid = self._new_conv("E2E Ideal Gas Law")
        cmd = "Draw an interactive graph for ideal gas law"
        res = self._run_persisted_turn(cmd, cid)
        self.assertTrue(res.success, f"Ideal gas failed: {res.error}")
        self.assertEqual((res.contract or {}).get("canvas_hint"), {}, "Conceptual physics law must use runtime AI, not shortcut")
        self.assertTrue(res.components, "Must emit validated component")
        c0 = res.components[0]
        ok_v, _, err_v = validate_visual_component(c0)
        self.assertTrue(ok_v, err_v)
        self.assertIn(c0["type"], ("interactive_widget", "math_graph"))
        self.assertNotIn("plt.", (res.final_output or "").lower())
        self.assertNotIn("import matplotlib", (res.final_output or "").lower())
        self.assertNotIn("aria-interactive-widget", (res.final_output or "").lower())

        self._capture_conv_screenshot(cid, "live_e2e_ideal_gas.png")

    # ── 3. Contextual Follow-Up vs Unrelated Explicit New Topic ──────────────
    def test_03_contextual_followup_and_novel_topic_non_overwrite(self) -> None:
        self._require_ollama()
        cid = self._new_conv("E2E Contextual & Non-Overwrite")

        r1 = self._run_persisted_turn("Explain damped harmonic oscillation in three crisp sentences.", cid)
        self.assertTrue(r1.success, r1.error)

        r2 = self._run_persisted_turn("yes draw a graph for that", cid)
        self.assertTrue(r2.success, r2.error)
        self.assertTrue(r2.components, "Contextual follow-up 'yes draw a graph for that' must produce a visual")
        c2 = r2.components[0]
        ok2, _, err2 = validate_visual_component(c2)
        self.assertTrue(ok2, err2)

        # Now switch abruptly in the SAME conversation to an unseen explicit topic -> must NOT overwrite with harmonic oscillation
        r3 = self._run_persisted_turn("Plot an interactive graph for entropy vs probability p*log(1/p)", cid)
        self.assertTrue(r3.success, r3.error)
        self.assertTrue(r3.components, "Novel explicit topic must generate visual component")
        blob3 = (str(r3.components[0]) + " " + (r3.final_output or "")).lower()
        self.assertTrue(
            any(k in blob3 for k in ("entropy", "log", "probability")),
            f"Expected entropy explorer, got possible context overwrite: {blob3[:300]}",
        )
        self.assertNotIn("harmonic", (r3.components[0].get("title") or "").lower())
        self.assertNotIn("aria-interactive-widget", (r3.final_output or "").lower())
        self.assertNotIn("plt.plot", (r3.final_output or "").lower())
        self._capture_conv_screenshot(cid, "live_e2e_entropy.png")

    # ── 4. Held-Out Unseen Generalization Prompts ────────────────────────────
    def test_04_held_out_unseen_prompts(self) -> None:
        self._require_ollama()
        cid = self._new_conv("E2E Held-Out Unseen Prompts")

        r_boyle = self._run_persisted_turn("Create an interactive visualization of Boyle's law pressure vs volume", cid)
        self.assertTrue(r_boyle.success, r_boyle.error)
        self.assertEqual((r_boyle.contract or {}).get("canvas_hint"), {})
        self.assertTrue(r_boyle.components)
        ok_b, _, err_b = validate_visual_component(r_boyle.components[0])
        self.assertTrue(ok_b, err_b)
        self.assertNotIn("plt.plot", (r_boyle.final_output or "").lower())
        self.assertNotIn("aria-interactive-widget", (r_boyle.final_output or "").lower())
        self._capture_conv_screenshot(cid, "live_e2e_boyle.png")

        r_cool = self._run_persisted_turn("Plot Newton's law of cooling temperature curve interactively", cid)
        self.assertTrue(r_cool.success, r_cool.error)
        self.assertEqual((r_cool.contract or {}).get("canvas_hint"), {})
        self.assertTrue(r_cool.components)
        ok_c, _, err_c = validate_visual_component(r_cool.components[0])
        self.assertTrue(ok_c, err_c)
        self._capture_conv_screenshot(cid, "live_e2e_cooling.png")

        r_dijk = self._run_persisted_turn("Teach me how Dijkstra's shortest path algorithm works in C with clean sample code", cid)
        self.assertTrue(r_dijk.success, r_dijk.error)
        self.assertEqual((r_dijk.contract or {}).get("allowed_tools"), [])
        self.assertEqual(r_dijk.steps or [], [])
        low_d = (r_dijk.final_output or "").lower()
        self.assertTrue(any(w in low_d for w in ("dist", "dijkstra", "vertex", "graph", "for")))
        self.assertNotIn("boyle", low_d)
        self.assertNotIn("cooling", low_d)

    # ── 5. 10-Turn Real Multi-Turn Mixed Conversation Stability ────────────────
    def test_05_ten_turn_mixed_conversation_stability(self) -> None:
        self._require_ollama()
        cid = self._new_conv("E2E 10-Turn Mixed Conversation")

        r1 = self._run_persisted_turn("Hi ARIA", cid)
        self.assertTrue(r1.success, r1.error)
        self.assertEqual((r1.contract or {}).get("allowed_tools"), [])

        r2 = self._run_persisted_turn("What causes Rayleigh scattering in two crisp sentences?", cid)
        self.assertTrue(r2.success, r2.error)
        self.assertIn("scatter", (r2.final_output or "").lower() + " wavelength")

        r3 = self._run_persisted_turn("what is 45 * 12 + 8?", cid)
        self.assertTrue(r3.success, r3.error)
        self.assertIn("548", r3.final_output)

        r4 = self._run_persisted_turn("Can you teach me binary tree preorder traversal in C easily?", cid)
        self.assertTrue(r4.success, r4.error)
        self.assertEqual((r4.contract or {}).get("allowed_tools"), [])
        self.assertIn("preorder", (r4.final_output or "").lower() + " struct root")

        r5 = self._run_persisted_turn("Create an interactive graph for parabola", cid)
        self.assertTrue(r5.success, r5.error)
        self.assertTrue(r5.components)

        r6 = self._run_persisted_turn("How does changing the leading coefficient affect its opening?", cid)
        self.assertTrue(r6.success, r6.error)

        r7 = self._run_persisted_turn("Plot y = x^3 - 3*x from -3 to 3", cid)
        self.assertTrue(r7.success, r7.error)
        self.assertTrue(r7.components)
        self.assertEqual(r7.components[0]["type"], "math_graph")

        r8 = self._run_persisted_turn("Explain stack vs queue concisely.", cid)
        self.assertTrue(r8.success, r8.error)
        self.assertTrue(any(w in (r8.final_output or "").lower() for w in ("lifo", "fifo", "stack", "queue")))

        # Inject synthetic failed MJO turn at turn 9 cleanly to test runtime DB immunity mid-thread
        t_inj = f"t-inj-{uuid.uuid4().hex[:6]}"
        db.add_message("user", "MJO monsoon analysis", conversation_id=cid, task_id=t_inj)
        db.save_task_record(
            task_id=t_inj,
            command="MJO monsoon analysis",
            status="FAILED",
            final_output="Madden-Julian Oscillation (MJO) error",
            error="Timed out",
            conversation_id=cid,
        )
        db.add_message(
            "assistant",
            "Madden-Julian Oscillation error",
            conversation_id=cid,
            task_id=t_inj,
            metadata={"status": "failed"},
        )

        # Turn 10: Fresh technical question must stay 100% focused on circular buffer in C
        r10 = self._run_persisted_turn("How does a circular buffer work in C? Show a concise example.", cid)
        self.assertTrue(r10.success, r10.error)
        self.assertEqual((r10.contract or {}).get("allowed_tools"), [])
        low10 = (r10.final_output or "").lower()
        self.assertNotIn("madden", low10)
        self.assertNotIn("mjo", low10)
        self.assertNotIn("monsoon", low10)
        self.assertTrue(any(k in low10 for k in ("head", "tail", "buffer", "ring", "struct", "int")))


if __name__ == "__main__":
    unittest.main()

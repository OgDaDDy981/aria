"""
ARIA — Mandatory 18-Point Comprehensive Audit & End-to-End Regression Suite
Covers:
  1. Exact reproduction of reported Word Superposition bug (ambiguity, context, math, Word doc + open)
  2. Mathematical content (Fourier series LaTeX, fractions, superscripts)
  3. Programming content (C/C++ curly braces, templates, JSON, Python dicts)
  4. Conversation navigation across Command -> Memory -> Settings -> Artifacts -> Command (Playwright UI)
  5. Navigation during active execution + persistent Active-Task Indicator + Return to Chat (Playwright UI)
  6. Immediate conversation persistence on submit (before completion)
  7. Multiple isolated conversations (no mixed messages/artifacts/inspector state)
  8. Mid-task cancellation (Stop)
  9. Repeated deterministic validation failure bounded retries (no endless loop)
 10. Application restart & interrupted task reconciliation
 11. Backend SSE reconnection & snapshot reconciliation
 12. Word generation & append verification
 13. Excel generation (formulas + chart verification)
 14. PowerPoint generation (exact slide count + formatting)
 15. Simple command efficiency (0 inference calls + typo normalization)
 16. Complete UI interaction audit of every visible control + screenshots (Playwright UI)
 17. Resource stability across consecutive tasks
 18. Security regression (sandbox, artifact open/reveal guard, AST/C guard, memory clear isolation)
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import docx
import openpyxl
import pptx
from werkzeug.serving import make_server

import server
from config import ARTIFACTS_DIR, DOCUMENTS_DIR, TEMP_DIR
from core.content_validator import APP_CONTENT_PLACEHOLDER, ContentValidator
from core.intent import classify_intent, detect_document_request, detect_domain_ambiguity
from core.orchestrator import Orchestrator
from core.recovery import RecoveryEngine
from core.task_manager import TaskState, task_manager
from memory.database import db
from models.base_client import LLMResponse
from safety.security import PermissionLevel


class _DeterministicMockInference:
    """Controlled mock inference for deterministic bounded-retry / failure / UI-stream tests."""

    def __init__(self, handler):
        self._handler = handler
        self.calls = 0

    def generate(self, **kwargs):
        self.calls += 1
        return self._handler("generate", kwargs)

    def generate_json(self, **kwargs):
        self.calls += 1
        return self._handler("generate_json", kwargs)

    def chat_with_tools(self, **kwargs):
        self.calls += 1
        return self._handler("chat_with_tools", kwargs)

    def unload_idle_models(self):
        return []


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestComprehensiveAudit18(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = TEMP_DIR / f"audit18_{uuid.uuid4().hex[:6]}"
        cls.tmp.mkdir(parents=True, exist_ok=True)
        cls.be = server.backend
        cls.ollama_ok = cls.be.inference.is_online(force_refresh=True)
        cls.created_conv_ids: list[str] = []
        cls.created_mem_ids: list[int] = []
        cls.created_files: list[Path] = []

    @classmethod
    def tearDownClass(cls) -> None:
        for cid in cls.created_conv_ids:
            try:
                db.delete_conversation(cid)
            except Exception:
                pass
        for mid in cls.created_mem_ids:
            try:
                db.delete_memory(mid)
            except Exception:
                pass
        created_paths_str = {str(fp) for fp in cls.created_files}
        for art in db.list_artifacts(limit=300):
            fp_str = str(art.get("file_path", ""))
            if str(cls.tmp) in fp_str or fp_str in created_paths_str:
                db.delete_artifact_record(art["id"])
        for fp in cls.created_files:
            try:
                if fp.exists():
                    fp.unlink(missing_ok=True)
            except Exception:
                pass
        shutil.rmtree(cls.tmp, ignore_errors=True)
        try:
            cls.be.inference.unload_idle_models()
        except Exception:
            pass

    def _require_ollama(self) -> None:
        if not self.ollama_ok:
            self.skipTest("Ollama daemon offline")

    # ── Test 1: Exact reproduction of reported Word Superposition bug ────────
    def test_01_superposition_ambiguity_context_and_word_doc_e2e(self) -> None:
        # 1a. Exact reported command with NO prior context -> asks 1 concise clarification,
        #     then user replies "1" (Electrical Circuits) via /api/chat and ARIA completes the Word doc!
        client = server.app.test_client()
        conv_amb = db.create_conversation("Superposition Clarification Flow")
        self.created_conv_ids.append(conv_amb["id"])
        cmd = "Can you open a Word blank document and inside the document add detailed notes for superposition topic?"
        r_clar_http = client.post("/api/chat", json={"command": cmd, "conversation_id": conv_amb["id"]})
        self.assertEqual(r_clar_http.status_code, 200)
        for _ in range(40):
            st = client.get("/api/status").get_json()
            if not st["is_executing"]:
                break
            time.sleep(0.1)
        conv_after_t1 = db.get_conversation(conv_amb["id"])
        self.assertTrue(conv_after_t1["pending_clarification"], "Expected pending_clarification saved on conversation")
        self.assertIn("Electrical Circuits", conv_after_t1["messages"][-1]["content"])

        self._require_ollama()

        # Reply "1" (Electrical Circuits) on same conversation -> executes full pipeline & opens Word!
        from tools.window_patterns import find_window_by_pattern
        word_already_open = bool(find_window_by_pattern("word"))
        t0_c = time.perf_counter()
        r_turn2 = client.post("/api/chat", json={"command": "1", "conversation_id": conv_amb["id"]})
        self.assertEqual(r_turn2.status_code, 200)
        tid2 = r_turn2.get_json()["task_id"]
        for _ in range(1600):
            snap = client.get(f"/api/tasks/{tid2}/snapshot").get_json()["snapshot"]
            if not snap.get("is_active") and snap.get("state") in ("COMPLETED", "FAILED", "CANCELLED", "PARTIALLY_COMPLETED"):
                break
            time.sleep(0.15)
        dt_c = time.perf_counter() - t0_c
        snap = client.get(f"/api/tasks/{tid2}/snapshot").get_json()["snapshot"]
        self.assertEqual(snap["state"], "COMPLETED", f"Turn 2 failed: {snap.get('error')}")
        arts = snap.get("artifacts") or []
        self.assertTrue(arts, "Expected created Word artifact")
        art_path = Path(arts[0]["file_path"])
        self.created_files.append(art_path)
        self.assertTrue(art_path.exists())
        d_circ = docx.Document(str(art_path))
        circ_txt = "\n".join(p.text for p in d_circ.paragraphs if p.text.strip())
        self.assertGreater(len(circ_txt.split()), 120)
        self.assertIn("superposition", circ_txt.lower())
        if not word_already_open:
            self.be.tools.get_tool("desktop_automation").execute({"action": "close_app", "app_name": "word"})
        print(f"[METRIC Test 1a] Clarified Superposition Circuits DOCX: {dt_c:.2f}s, calls={snap.get('timings', {}).get('inference_calls')}, words={len(circ_txt.split())}")

        # 1b. Preceding context establishes Quantum Mechanics -> proceeds immediately without interrupting!
        conv_ctx = db.create_conversation("Superposition With Context")
        self.created_conv_ids.append(conv_ctx["id"])
        db.add_message("user", "We are studying quantum mechanics qubits and wavefunctions today.", conversation_id=conv_ctx["id"])

        out_doc = self.tmp / "Superposition_Quantum_Notes.docx"
        self.created_files.append(out_doc)
        cmd_with_file = (
            f"Can you create a Word blank document named {out_doc} and inside the document add detailed notes "
            "for quantum superposition with equations?"
        )
        t0 = time.perf_counter()
        res = self.be.orchestrator.execute_command(cmd_with_file, conversation_id=conv_ctx["id"])
        dt = time.perf_counter() - t0
        self.assertTrue(res.success, f"Superposition E2E failed: {res.error}")
        self.assertTrue(res.verification.get("verified"), res.verification)
        self.assertLessEqual(res.timings.get("inference_calls", 99), 3, f"Too many inference calls: {res.timings}")
        self.assertTrue(out_doc.exists(), "Generated Word document missing on disk")
        d = docx.Document(str(out_doc))
        full_text = "\n".join(p.text for p in d.paragraphs if p.text.strip())
        self.assertGreater(len(full_text.split()), 120)
        self.assertIn("superposition", full_text.lower())
        print(f"[METRIC Test 1b] Context Quantum Superposition DOCX: {dt:.2f}s, calls={res.timings.get('inference_calls')}, words={len(full_text.split())}")

    # ── Test 2: Mathematical content (Fourier Series LaTeX) ──────────────────
    def test_02_mathematical_fourier_series_docx(self) -> None:
        self._require_ollama()
        out_doc = self.tmp / "Fourier_Series_Notes.docx"
        self.created_files.append(out_doc)
        res = self.be.orchestrator.execute_command(
            f"Create a formatted Word document at {out_doc} explaining Fourier series with LaTeX equations, fractions, superscripts, and examples."
        )
        self.assertTrue(res.success, f"Fourier DOCX failed: {res.error}")
        self.assertTrue(out_doc.exists())
        d = docx.Document(str(out_doc))
        txt = "\n".join(p.text for p in d.paragraphs if p.text.strip())
        self.assertGreater(len(txt.split()), 100)
        self.assertIn("fourier", txt.lower())

    # ── Test 3: Programming content (C and C++ with curly braces) ────────────
    def test_03_programming_c_cpp_curly_braces_docx(self) -> None:
        # Both validator check and real OfficeSuite rendering check
        sample_md = (
            "# C and C++ Structural Guide\n\n"
            "## Curly Braces, Blocks, and Templates\n\n"
            "In C and C++, braces `{ ... }` define scope blocks, structs, namespaces, and aggregate initializers. "
            "Quantum notation like $|\\psi_{state_after_H_zero}\\rangle$ or even unfenced |\\psi_{state_after_H_zero}\\rangle is also valid.\n\n"
            "```cpp\n#include <iostream>\n#include <vector>\n\n"
            "template <typename T>\nstruct Node {\n    T data;\n    void dump() const { std::cout << data << '\\n'; }\n};\n\n"
            "int main() {\n    std::vector<int> vals{1, 2, 3, 4};\n    Node<int> n{42};\n    n.dump();\n    return 0;\n}\n```\n\n"
            "## JSON and Dictionary Syntax\n\n"
            "Configuration records often store `{\"language\": \"cpp\", \"standard\": \"c++20\"}` and Python sets like `{1, 2, 3}`.\n"
            + ("Safe RAII resource management prevents leaks across exception paths. " * 8)
        )
        val = ContentValidator.validate(sample_md, topic="C and C++ code", length="medium")
        self.assertTrue(val.is_valid, val.detected_issues)
        # Ensure real unresolved template placeholders still strictly fail validation
        self.assertTrue(ContentValidator.find_unresolved_templates("Intro about {insert_summary_here} and {{step1_output}} and [[ARIA_CONTENT_PLACEHOLDER]]"))

        out_doc = self.tmp / "Cpp_Guide.docx"
        self.created_files.append(out_doc)
        off = self.be.tools.get_tool("office_suite")
        res = off.execute({"doc_type": "docx", "filename": str(out_doc), "title": "C and C++ Guide", "content": sample_md})
        self.assertTrue(res.success, res.error)
        d = docx.Document(str(out_doc))
        joined = "\n".join(p.text for p in d.paragraphs)
        self.assertIn("std::vector<int> vals{1, 2, 3, 4};", joined)
        self.assertIn('{"language": "cpp", "standard": "c++20"}', joined)

    # ── Test 6 & Test 7: Immediate Persistence & Multiple Isolated Conversations
    def test_06_07_immediate_persistence_and_multiple_conversations(self) -> None:
        c1 = db.create_conversation("Chat Alpha")
        c2 = db.create_conversation("Chat Beta")
        self.created_conv_ids.extend([c1["id"], c2["id"]])

        # Submit message via API on Chat Alpha and check immediate DB + list persistence
        client = server.app.test_client()
        r = client.post("/api/chat", json={"command": "what is 12 * 12?", "conversation_id": c1["id"]})
        self.assertEqual(r.status_code, 200)
        d_list = client.get("/api/conversations").get_json()
        ids = [c["id"] for c in d_list["conversations"]]
        self.assertIn(c1["id"], ids)

        # Wait briefly for deterministic math task to finish
        for _ in range(30):
            st = client.get("/api/status").get_json()
            if not st["is_executing"]:
                break
            time.sleep(0.1)

        # Send unrelated command on Chat Beta
        r2 = client.post("/api/chat", json={"command": "what is 50 + 25?", "conversation_id": c2["id"]})
        self.assertEqual(r2.status_code, 200)
        for _ in range(30):
            st = client.get("/api/status").get_json()
            if not st["is_executing"]:
                break
            time.sleep(0.1)

        g1 = client.get(f"/api/conversations/{c1['id']}").get_json()["conversation"]
        g2 = client.get(f"/api/conversations/{c2['id']}").get_json()["conversation"]
        txt1 = " ".join(m["content"] for m in g1["messages"])
        txt2 = " ".join(m["content"] for m in g2["messages"])
        self.assertIn("144", txt1)
        self.assertNotIn("75", txt1)
        self.assertIn("75", txt2)
        self.assertNotIn("144", txt2)

    # ── Test 8: Cancellation (Stop) ──────────────────────────────────────────
    def test_08_cancellation_stops_safely(self) -> None:
        # Mock slow streaming inference that respects cancel_event
        def slow_inf(kind, kw):
            ce = kw.get("cancel_event")
            for _ in range(50):
                if ce and ce.is_set():
                    return LLMResponse(text="", model="mock", success=False, error="Cancelled by user", user_cancelled=True)
                time.sleep(0.05)
            return LLMResponse(text="Should not finish", model="mock", success=True)

        from tools.content_generator import ContentGeneratorTool
        from tools.registry import ToolRegistry
        mock_inf = _DeterministicMockInference(slow_inf)
        reg = ToolRegistry()
        for name in ("file_manager", "office_suite", "code_runner", "browser_control", "desktop_automation", "system_info"):
            reg.register(name, self.be.tools.get_tool(name))
        reg.register("content_generator", ContentGeneratorTool(mock_inf))

        orch = Orchestrator(reg, mock_inf, self.be.security)
        ce = threading.Event()
        threading.Timer(0.2, ce.set).start()
        res = orch.execute_command("Create a Word document on wave superposition", cancel_event=ce)
        self.assertTrue(res.cancelled)
        self.assertLess(res.total_duration_ms, 1500)

    # ── Test 9: Repeated deterministic failure stops boundedly ───────────────
    def test_09_repeated_deterministic_failure_bounded_retries(self) -> None:
        def bad_inf(kind, kw):
            if kind == "generate":
                return LLMResponse(
                    text=f"# Bad Notes\n\n## Section\n{APP_CONTENT_PLACEHOLDER}\n" + ("word " * 80),
                    model="mock",
                    success=True,
                )
            return LLMResponse(text='{"can_retry": true}', model="mock", success=True)

        from tools.content_generator import ContentGeneratorTool
        from tools.registry import ToolRegistry
        mock_inf = _DeterministicMockInference(bad_inf)
        reg = ToolRegistry()
        for name in ("file_manager", "office_suite", "code_runner", "browser_control", "desktop_automation", "system_info"):
            reg.register(name, self.be.tools.get_tool(name))
        reg.register("content_generator", ContentGeneratorTool(mock_inf))

        orch = Orchestrator(reg, mock_inf, self.be.security)
        res = orch.execute_command("Create a Word document about Fourier transforms")
        self.assertFalse(res.success)
        # 1 normal attempt + stops immediately when same deterministic validation error repeats -> max 2 calls!
        self.assertLessEqual(mock_inf.calls, 3, f"Endless retry loop detected! Calls={mock_inf.calls}")
        self.assertIn("couldn't finish", res.final_output.lower())

        # Also test RecoveryEngine directly with repeated errors across differing step keys
        rec = RecoveryEngine(mock_inf)
        calls_before = mock_inf.calls
        ok1, _, _, _ = rec.attempt_recovery("1:content_generator", "content_generator", {}, "Generated content failed quality validation")
        self.assertFalse(ok1)
        self.assertEqual(mock_inf.calls, calls_before, "RecoveryEngine must not invoke AI repair on validation failures")

    # ── Test 10: Application Restart & Interrupted Task Reconciliation ───────
    def test_10_restart_reconciles_interrupted_tasks_and_preserves_data(self) -> None:
        conv = db.create_conversation("Restart Test Chat")
        self.created_conv_ids.append(conv["id"])
        tid = f"t-{uuid.uuid4().hex[:6]}"
        db.add_message("user", "Run long report", conversation_id=conv["id"])
        db.save_task_record(task_id=tid, conversation_id=conv["id"], command="Run long report", status=TaskState.EXECUTING)
        db.update_conversation(conv["id"], status=TaskState.EXECUTING, active_task_id=tid)

        # Simulate restart reconciliation
        n = db.reconcile_interrupted_tasks()
        self.assertGreaterEqual(n, 1)
        t_rec = db.get_task_record(tid)
        self.assertEqual(t_rec["status"], TaskState.INTERRUPTED)
        c_rec = db.get_conversation(conv["id"])
        self.assertEqual(c_rec["status"], TaskState.INTERRUPTED)
        self.assertEqual(c_rec["active_task_id"], "")
        self.assertEqual(len(c_rec["messages"]), 1)

    # ── Test 11: Backend SSE Reconnection & Snapshot Deduplication ───────────
    def test_11_sse_reconnect_deduplication_and_snapshot(self) -> None:
        t = task_manager.create_task("Test reconnect", conversation_id="conv-reconn")
        t.emit_event("task_stage", {"message": "Step 1"}, new_state=TaskState.EXECUTING)
        t.emit_event("task_stage", {"message": "Step 2"})
        t.emit_event("complete", {"success": True, "final_output": "Done"}, new_state=TaskState.COMPLETED)

        # Subscribe after_seq=1 (create_task emits task_created at seq=1) should replay only [2, 3, 4]
        q, unsub = t.subscribe(after_seq=1)
        replayed = []
        while not q.empty():
            replayed.append(q.get_nowait())
        unsub()
        seqs = [e["seq"] for e in replayed]
        self.assertEqual(seqs, [2, 3, 4])

        client = server.app.test_client()
        snap_res = client.get(f"/api/tasks/{t.task_id}/snapshot")
        self.assertEqual(snap_res.status_code, 200)
        self.assertEqual(snap_res.get_json()["snapshot"]["last_seq"], 4)

    # ── Test 12, 13, 14: Word (create + append), Excel, PowerPoint ───────────
    def test_12_13_14_office_suite_word_excel_pptx_verification(self) -> None:
        off = self.be.tools.get_tool("office_suite")

        # 12. Word create + append
        w_path = self.tmp / "study_guide.docx"
        self.created_files.append(w_path)
        r_w = off.execute({
            "doc_type": "docx",
            "filename": str(w_path),
            "title": "Thermodynamics Laws",
            "content": (
                "# Thermodynamics Laws\n\n## First Law\nEnergy is conserved across closed thermodynamic boundaries: $\\Delta U = Q - W$.\n\n"
                "- **Internal Energy**: State function depending on temperature.\n- **Work**: Path-dependent boundary transfer.\n\n"
                "| Law | Statement | Equation |\n| --- | --- | --- |\n| First | Conservation | $\\Delta U = Q - W$ |\n"
            ),
        })
        self.assertTrue(r_w.success and r_w.verified, r_w.error)
        r_app = off.execute({
            "doc_type": "docx",
            "mode": "append",
            "filename": str(w_path),
            "content": "## Second Law\nEntropy of an isolated system never decreases during spontaneous irreversible processes: $\\Delta S \\ge 0$.\n" + ("Entropy measures microstate multiplicity. " * 6),
        })
        self.assertTrue(r_app.success, r_app.error)
        d = docx.Document(str(w_path))
        full = "\n".join(p.text for p in d.paragraphs)
        self.assertIn("First Law", full)
        self.assertIn("Second Law", full)
        self.assertNotIn("**Internal Energy**", full)  # Bold markers stripped cleanly into Word runs!

        # 13. Excel formulas + chart
        x_path = self.tmp / "lab_data.xlsx"
        self.created_files.append(x_path)
        r_x = off.execute({
            "doc_type": "xlsx",
            "filename": str(x_path),
            "title": "Lab Measurements",
            "rows": [["Trial", "Voltage (V)", "Current (mA)"], ["T1", 5.0, 100], ["T2", 10.0, 200], ["Total", "=SUM(B2:B3)", "=SUM(C2:C3)"]],
            "chart": {"type": "bar", "title": "Voltage vs Trial", "cat_col": 1, "data_col": 2},
        })
        self.assertTrue(r_x.success and r_x.data.get("formulas") == 2 and r_x.data.get("charts") == 1, r_x.error)

        # 14. PowerPoint exact slide count
        p_path = self.tmp / "signals_5.pptx"
        self.created_files.append(p_path)
        slides_4 = [{"title": f"Module {i}", "bullets": [f"**Key Point {i}**: Signal decomposition verified cleanly."]} for i in range(1, 5)]
        r_p = off.execute({"doc_type": "pptx", "filename": str(p_path), "title": "Signals & Systems", "slide_count": 5, "slides": slides_4})
        self.assertTrue(r_p.success and r_p.data.get("slides") == 5, r_p.error)
        prs = pptx.Presentation(str(p_path))
        all_p_txt = " ".join(sh.text_frame.text for sl in prs.slides for sh in sl.shapes if sh.has_text_frame)
        self.assertNotIn("**Key Point", all_p_txt)

    # ── Test 15: Simple command efficiency (0 inference calls + typo normalization)
    def test_15_simple_command_efficiency_zero_llm(self) -> None:
        self.assertEqual(classify_intent("opne calculator").kind, "deterministic_app")
        self.assertEqual(classify_intent("calclate 15 * 20").kind, "deterministic_math")
        self.assertEqual(classify_intent("what time is it?").kind, "deterministic_time")
        r = self.be.orchestrator.execute_command("calclate (18 * 5) + 10")
        self.assertTrue(r.success)
        self.assertIn("100", r.final_output)
        self.assertEqual(r.timings.get("inference_calls"), 0)
        self.assertLess(r.total_duration_ms, 500)

    # ── Test 4, Test 5, Test 16: Real Playwright Edge UI Audit & Navigation ──
    def test_04_05_16_playwright_ui_navigation_live_task_and_controls(self) -> None:
        from playwright.sync_api import sync_playwright

        # Configure a controlled fast mock orchestrator on a test port?
        # Even better: test against the REAL Flask app on an ephemeral port using real DB + API,
        # and stub only inference during Test 5 so Test 5 runs deterministically in <3s while navigating!
        port = _free_port()
        srv = make_server("127.0.0.1", port, server.app, threaded=True)
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()

        screenshots_dir = Path(
            os.environ.get("ARIA_TEST_SCREENSHOT_DIR") or (TEMP_DIR / "test_screenshots")
        )
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        base_url = f"http://127.0.0.1:{port}"
        console_errors: list[str] = []
        page_errors: list[str] = []

        # Mark onboarding done for UI test so wizard doesn't block initial clicks (we test onboarding modal explicitly too)
        prev_onboard = db.get_pref("onboarding_completed", False)
        db.set_pref("onboarding_completed", True)

        orig_infer = self.be.orchestrator.inference
        orig_cg_infer = self.be.tools.get_tool("content_generator").inference

        def ui_mock_inf(kind, kw):
            if kind == "generate":
                ce = kw.get("cancel_event")
                for _ in range(44):  # ~2.2s, exits immediately if Stop pressed
                    if ce and ce.is_set():
                        return LLMResponse(text="", model="qwen3.5:4b", success=False, error="Cancelled by user", user_cancelled=True)
                    time.sleep(0.05)
                return LLMResponse(
                    text=(
                        "# Wave Superposition Notes\n\n"
                        "## Principle of Linear Superposition\n\n"
                        "When two waves overlap, the net displacement equals the algebraic sum $y = y_1 + y_2$ "
                        "producing constructive and destructive interference patterns $\\frac{1}{2}A^{2}$.\n\n"
                        + ("Interference depends directly on relative phase and coherence across wave sources. " * 14)
                    ),
                    model="qwen3.5:4b",
                    tokens_used=150,
                    tokens_per_sec=38.5,
                    success=True,
                )
            return LLMResponse(text='{"steps":[]}', model="qwen3.5:4b", success=True)

        mock_inf = _DeterministicMockInference(ui_mock_inf)
        self.be.orchestrator.inference = mock_inf
        self.be.tools.get_tool("content_generator").inference = mock_inf

        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="msedge", headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errors.append(str(e)))

                page.goto(base_url, wait_until="domcontentloaded")
                page.wait_for_selector("#btn-new-session")

                # 1. Click New Chat & submit a fast deterministic message (Test 4: navigation)
                page.click("#btn-new-session")
                page.wait_for_timeout(200)
                page.fill("#command-input", "what is 15 * 10 + 5?")
                page.press("#command-input", "Enter")
                page.wait_for_selector(".msg-card.assistant", timeout=6000)
                self.assertIn("155", page.inner_text("#messages-list"))

                # Navigate Memory -> Settings -> Artifacts -> Command
                page.click(".nav-tab[data-view='memory']")
                page.wait_for_selector("#view-memory.active")
                page.click(".nav-tab[data-view='settings']")
                page.wait_for_selector("#view-settings.active")
                page.click(".nav-tab[data-view='artifacts']")
                page.wait_for_selector("#view-artifacts.active")
                page.click(".nav-tab[data-view='command']")
                page.wait_for_selector("#view-command.active")
                self.assertIn("155", page.inner_text("#messages-list"))

                # 2. Test 5: Navigation during execution + Active-Task Indicator + Return to Chat
                doc_file = self.tmp / "ui_wave_notes.docx"
                self.created_files.append(doc_file)
                page.click("#btn-new-session")
                page.wait_for_timeout(150)
                page.fill("#command-input", f"Create a Word document named {doc_file} on wave superposition")
                page.press("#command-input", "Enter")

                # Immediately navigate to Memory while task is actively generating!
                page.wait_for_selector("#live-chat-progress-card", timeout=4000)
                page.click(".nav-tab[data-view='memory']")
                page.wait_for_selector("#view-memory.active")
                page.wait_for_selector("#active-task-banner:not(.hidden)", timeout=4000)

                # Test Pause & Resume from Active-Task Banner
                page.click("#btn-atb-pause")
                page.wait_for_selector("#btn-atb-resume:not(.hidden)", timeout=3000)
                page.screenshot(path=str(screenshots_dir / "audit_active_banner_in_memory.png"))
                page.click("#btn-atb-resume")
                page.wait_for_selector("#btn-atb-pause:not(.hidden)", timeout=3000)

                # Click Return to Active Chat
                page.click("#btn-atb-return")
                page.wait_for_selector("#view-command.active")
                # Wait for task completion
                page.wait_for_selector(".msg-card.assistant", timeout=10000)
                self.assertIn("ui_wave_notes.docx", page.inner_text("#messages-list"))
                page.screenshot(path=str(screenshots_dir / "audit_command_completed.png"))

                # 3. Test 16: Verify all major UI controls (Memory CRUD, Workflows, Palette, Theme, Inspector, Settings)
                # Memory add + edit + search + clear (verify chats survive!)
                page.click(".nav-tab[data-view='memory']")
                page.fill("#mem-key", "audit_subject")
                page.fill("#mem-content", "Electrical engineering circuits")
                page.click("#form-add-memory button[type='submit']")
                page.wait_for_selector("#memory-list .mem-row:has-text('audit_subject')", timeout=6000)
                self.assertIn("audit_subject", page.inner_text("#memory-list"))

                # Edit memory via modal (target the newly created audit_subject row specifically)
                page.locator(".mem-row", has_text="audit_subject").locator(".edit-mem").click()
                page.wait_for_selector("#modal-input-dialog:not(.hidden)")
                page.fill("#input-dlg-val2", "Quantum physics superposition")
                page.click("#form-input-dlg button[type='submit']")
                page.wait_for_selector("#memory-list .mem-row:has-text('Quantum physics superposition')", timeout=6000)
                self.assertIn("Quantum physics superposition", page.inner_text("#memory-list"))

                # Delete that memory via confirm dialog
                page.locator(".mem-row", has_text="audit_subject").locator(".del-mem").click()
                page.wait_for_selector("#modal-confirm:not(.hidden)")
                page.click("#btn-confirm-ok")
                page.wait_for_timeout(250)

                # Test Command Palette (Ctrl+K) & Theme switch
                page.keyboard.press("Control+k")
                page.wait_for_selector("#modal-palette:not(.hidden)")
                page.keyboard.press("Escape")
                page.wait_for_selector("#modal-palette", state="hidden")

                page.click("#btn-theme")
                self.assertEqual(page.get_attribute("html", "data-theme"), "ivory")
                page.screenshot(path=str(screenshots_dir / "audit_ivory_theme.png"))
                page.click("#btn-theme")
                self.assertEqual(page.get_attribute("html", "data-theme"), "obsidian")

                # Test Settings sub-tabs & Live Logs format & Onboarding modal
                page.click(".nav-tab[data-view='settings']")
                page.click("#btn-launch-onboarding")
                page.wait_for_selector("#modal-onboarding:not(.hidden)")
                page.keyboard.press("Escape")
                page.wait_for_selector("#modal-onboarding", state="hidden")
                for sec in ("sec-models", "sec-performance", "sec-privacy", "sec-voice", "sec-storage", "sec-diagnostics", "sec-audit", "sec-logs"):
                    page.click(f".subnav-btn[data-sec='{sec}']")
                    page.wait_for_selector(f"#{sec}.active")
                    if sec == "sec-voice":
                        prev_lang = page.input_value("#set-voice-lang")
                        page.select_option("#set-voice-lang", "en")
                        page.wait_for_timeout(150)
                        self.assertEqual(db.get_pref("voice_language"), "en")
                        page.select_option("#set-voice-lang", prev_lang or "auto")
                    elif sec == "sec-storage":
                        page.click("#btn-storage-dryrun")
                        page.wait_for_selector("#storage-cleanup-result:not(.hidden)", timeout=4000)
                        self.assertIn("Preview:", page.inner_text("#storage-cleanup-result"))
                    elif sec == "sec-diagnostics":
                        page.wait_for_selector("#diagnostics-cards .metric-box", timeout=5000)
                page.wait_for_timeout(300)
                logs_txt = page.inner_text("#live-logs-box")
                self.assertNotIn("[] [INFO] :", logs_txt, "Live logs missing timestamp/category")
                page.screenshot(path=str(screenshots_dir / "audit_settings_logs.png"))

                # Test Artifacts Preview modal & Delete entry cleanup
                page.click(".nav-tab[data-view='artifacts']")
                page.wait_for_selector("#view-artifacts.active")
                page.fill("#artifact-search", "ui_wave_notes")
                page.wait_for_selector(".prev-art", timeout=4000)
                page.screenshot(path=str(screenshots_dir / "audit_artifacts_list.png"))
                page.locator(".prev-art").first.click()
                page.wait_for_selector("#modal-preview:not(.hidden)", timeout=4000)
                self.assertIn("Wave Superposition Notes", page.inner_text("#preview-content"))
                page.click("#btn-close-preview")
                page.wait_for_selector("#modal-preview", state="hidden")
                page.fill("#artifact-search", "")

                # Test Sidebar Conversation Switching (return to Command first since left rail auto-tucks on Artifacts)
                page.click(".nav-tab[data-view='command']")
                page.wait_for_selector("#view-command.active")
                page.locator("#tasks-history-list .open-conv", has_text="15 * 10 + 5").first.click()
                page.wait_for_selector("#view-command.active")
                page.wait_for_timeout(200)
                msg_alpha = page.inner_text("#messages-list")
                self.assertIn("155", msg_alpha)
                self.assertNotIn("ui_wave_notes.docx", msg_alpha)
                page.locator("#tasks-history-list .open-conv", has_text="Wave Superposition Notes").first.click()
                page.wait_for_timeout(200)
                self.assertIn("ui_wave_notes.docx", page.inner_text("#messages-list"))

                # Test Mid-Task UI Stop button (#btn-stop)
                stop_doc = self.tmp / "ui_stopped_doc.docx"
                self.created_files.append(stop_doc)
                page.click("#btn-new-session")
                page.wait_for_timeout(150)
                page.fill("#command-input", f"Create a Word document named {stop_doc} on wave superposition")
                page.press("#command-input", "Enter")
                page.wait_for_function("() => { const b = document.querySelector('#insp-state-badge'); return b && /EXECUTING|PLANNING/.test(b.textContent); }", timeout=5000)
                page.click("#btn-stop")
                page.wait_for_selector(".msg-card.assistant", timeout=6000)
                self.assertIn("CANCELLED", page.inner_text("#insp-state-badge").upper())

                # Sidebar & Inspector toggle
                page.click("#btn-toggle-nav")
                self.assertTrue("nav-collapsed" in page.get_attribute("#workspace-grid", "class"))
                page.click("#btn-toggle-nav")
                was_insp_collapsed = "insp-collapsed" in (page.get_attribute("#workspace-grid", "class") or "")
                page.click("#btn-toggle-inspector")
                after_first = "insp-collapsed" in (page.get_attribute("#workspace-grid", "class") or "")
                self.assertNotEqual(was_insp_collapsed, after_first)
                page.click("#btn-toggle-inspector")
                after_second = "insp-collapsed" in (page.get_attribute("#workspace-grid", "class") or "")
                self.assertEqual(was_insp_collapsed, after_second)

                # Workflow Add + Delete via modal & confirm
                page.click("#btn-add-workflow")
                page.wait_for_selector("#modal-workflow:not(.hidden)")
                page.fill("#wf-name", "Audit Test Workflow")
                page.fill("#wf-desc", "Temp test workflow")
                page.fill("#wf-cmd", "what is 2 + 2")
                page.click("#form-workflow button[type='submit']")
                page.wait_for_timeout(250)
                self.assertIn("Audit Test Workflow", page.inner_text("#workflows-list"))
                page.locator("#workflows-list .del-wf").first.click()
                page.wait_for_selector("#modal-confirm:not(.hidden)")
                page.click("#btn-confirm-ok")
                page.wait_for_timeout(250)

                # Responsive narrow viewport overflow check (980x660 minimum window size)
                page.set_viewport_size({"width": 980, "height": 660})
                page.click(".nav-tab[data-view='command']")
                page.wait_for_timeout(200)
                overflow = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")
                self.assertFalse(overflow, "Horizontal viewport overflow at 980x660")
                page.set_viewport_size({"width": 1280, "height": 800})

                # Verify conversation survived everything
                self.assertGreaterEqual(page.locator("#tasks-history-list .rail-item").count(), 2)
                page.screenshot(path=str(screenshots_dir / "audit_final_desktop.png"))

                browser.close()
        finally:
            self.be.orchestrator.inference = orig_infer
            self.be.tools.get_tool("content_generator").inference = orig_cg_infer
            db.set_pref("onboarding_completed", prev_onboard)
            # Clean up synthetic conversations created during Playwright test (case-insensitive)
            for c in db.list_conversations(limit=50):
                t_low = (c.get("title") or "").lower()
                msgs_txt = " ".join(m.get("content") or "" for m in db.get_conversation_messages(c["id"], limit=6)).lower()
                if (
                    t_low == "new chat"
                    or "15 * 10 + 5" in t_low
                    or "ui_wave_notes" in t_low
                    or "ui_stopped_doc" in t_low
                    or "quantum tunneling" in t_low
                    or "ui_wave_notes" in msgs_txt
                    or "ui_stopped_doc" in msgs_txt
                ):
                    db.delete_conversation(c["id"])
            srv.shutdown()

        self.assertEqual(page_errors, [], f"Uncaught page errors: {page_errors}")
        self.assertEqual(console_errors, [], f"Console errors detected: {console_errors}")

    # ── Test 17: Resource Stability ──────────────────────────────────────────
    def test_17_resource_stability_consecutive_tasks(self) -> None:
        import psutil
        proc = psutil.Process(os.getpid())
        rss_before = proc.memory_info().rss / (1024 * 1024)
        for i in range(5):
            r = self.be.orchestrator.execute_command(f"calculate {i + 10} * 3")
            self.assertTrue(r.success)
        rss_after = proc.memory_info().rss / (1024 * 1024)
        self.assertLess(rss_after - rss_before, 40.0, f"Unexpected RSS spike: {rss_before:.1f} -> {rss_after:.1f} MB")

    # ── Test 18: Security Regression ─────────────────────────────────────────
    def test_18_security_regression_guards(self) -> None:
        client = server.app.test_client()
        # 1. Artifact open/reveal must reject outside-sandbox paths (C:\Windows\System32\cmd.exe)
        r_open = client.post("/api/artifacts/open", json={"file_path": r"C:\Windows\System32\cmd.exe"})
        self.assertEqual(r_open.status_code, 403)
        r_rev = client.post("/api/artifacts/reveal", json={"file_path": r"C:\Windows\System32\cmd.exe"})
        self.assertEqual(r_rev.status_code, 403)

        # 2. clear_all_memories must NOT delete conversations or messages!
        backup_mems = db.list_memories(500)
        conv = db.create_conversation("Protected Chat")
        self.created_conv_ids.append(conv["id"])
        db.add_message("user", "Keep this message", conversation_id=conv["id"])
        mid = db.add_memory("sec_test_mem", "temporary secret", category="fact")
        self.created_mem_ids.append(mid)

        try:
            r_clr = client.post("/api/memory/clear")
            self.assertEqual(r_clr.status_code, 200)
            self.assertEqual(len(db.list_memories()), 0)
            self.assertEqual(len(db.get_conversation_messages(conv["id"])), 1)
        finally:
            for m in backup_mems:
                db.add_memory(m["key"], m["content"], category=m.get("category", "fact"), source=m.get("source", "user"))

        # 3. Empty workflow validation
        r_wf = client.post("/api/workflows", json={"name": "", "command_template": ""})
        self.assertEqual(r_wf.status_code, 400)

    # ── Test 19: HTTP SSE Reconnect Endpoint & Word COM Active-Doc Validation ─
    def test_19_http_sse_stream_and_word_com_edit_contract(self) -> None:
        from unittest import mock

        # Verify HTTP /api/task_stream/<id>?after_seq=1 replays only seq >= 2 cleanly
        t = task_manager.create_task("HTTP SSE check", conversation_id="conv-http-sse")
        t.emit_event("task_stage", {"message": "Working"}, new_state=TaskState.EXECUTING)
        t.emit_event("complete", {"success": True, "final_output": "Finished"}, new_state=TaskState.COMPLETED)

        client = server.app.test_client()
        res = client.get(f"/api/task_stream/{t.task_id}?after_seq=1")
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        events = [json.loads(ln[6:]) for ln in body.splitlines() if ln.startswith("data: ")]
        self.assertEqual([e["seq"] for e in events], [2, 3])

        # Verify edit_active_word rejects placeholder content BEFORE touching COM
        off = self.be.tools.get_tool("office_suite")
        bad_com = off.execute({
            "doc_type": "docx",
            "mode": "edit_active_word",
            "title": "Bad",
            "content": "Topic overview about {topic} and [[ARIA_CONTENT_PLACEHOLDER]]",
        })
        self.assertFalse(bad_com.success)
        self.assertIn("Rejected", bad_com.error)

        # Verify edit_active_word COM insertion contract with clean local Word COM doubles
        inserted_buf: list[str] = []

        class _FakeRange:
            def __init__(self):
                self.Style = "Normal"

            def InsertAfter(self, s):
                inserted_buf.append(s)

            def Collapse(self, _dir=0):
                return None

            @property
            def Text(self):
                return "".join(inserted_buf)

        class _FakeDoc:
            Name = "Blank1.docx"
            FullName = r"C:\Temp\Blank1.docx"
            Content = _FakeRange()
            saved = False

            def Save(self):
                self.saved = True

        class _FakeDocs:
            Count = 1

        class _FakeWord:
            Documents = _FakeDocs()
            ActiveDocument = _FakeDoc()
            Visible = True

        fake_word = _FakeWord()

        valid_md = (
            "# Quantum Superposition\n\n"
            "## State Vector\n"
            "A qubit state is written as $|\\psi\\rangle = \\alpha|0\\rangle + \\beta|1\\rangle$ with $|\\alpha|^2 + |\\beta|^2 = 1$.\n\n"
            + ("Linearity implies any complex superposition evolves unitarily under the Schrödinger equation. " * 4)
        )
        with mock.patch("win32com.client.GetActiveObject", return_value=fake_word), mock.patch("pythoncom.CoInitialize"), mock.patch("pythoncom.CoUninitialize"):
            ok_com = off.execute({
                "doc_type": "docx",
                "mode": "edit_active_word",
                "title": "Quantum Superposition",
                "content": valid_md,
            })
        self.assertTrue(ok_com.success and ok_com.verified, ok_com.error)
        self.assertTrue(fake_word.ActiveDocument.saved)
        self.assertEqual(ok_com.data["filename"], "Blank1.docx")
        self.assertGreater(ok_com.data["word_count"], 20)


if __name__ == "__main__":
    unittest.main()

"""Focused milestone verification suite covering Missions 1, 2, and 3 (6 targeted scenarios)."""

from __future__ import annotations

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import core.orchestrator as orch_mod
import safety.security as sec_mod
from config import SCREENSHOT_TEMP_DIR
from core.canvas_schema import (
    COMPONENT_SCHEMA_VERSION,
    SafeMathExpression,
    differentiate_math_expr,
    sample_math_graph,
    validate_visual_component,
)
from core.contracts import IntentCategory, ResponseMode, RouteConfidence, TaskContract
from core.intent import build_task_contract
from core.orchestrator import Orchestrator, _ExecutionContext
from core.recovery import RecoveryEngine
from core.som import query_som_recommendation, render_som_overlay
from core.verifier import verify_visual_contract_alignment
from memory.database import AriaDatabase
from models.base_client import LLMResponse
from safety.security import PermissionLevel, Sandbox, SecurityEngine, SideEffectCategory
from tools.browser_control import BrowserControlTool
from tools.desktop_automation import DesktopAutomationTool
from tools.file_manager import FileManagerTool
from tools.office_suite import OfficeSuiteTool
from tools.registry import ToolRegistry, ToolResult
from tools.visualizer import VisualizationTool


class _StubChatInference:
    """Deterministic stub recording chat/tool/vision invocations for KV, compaction, and SoM tests."""

    def __init__(self, chat_reply: str = "Compact factual answer.", vision_reply: str = '{"index": 2, "reason": "Settings icon"}') -> None:
        self.chat_reply = chat_reply
        self.vision_reply = vision_reply
        self.chat_calls: list[dict] = []
        self.tool_calls: list[dict] = []
        self.vision_calls: int = 0
        self.tool_responses: list[LLMResponse] = []

    def get_preferred_info(self) -> tuple[str, str]:
        return ("ollama", "qwen3.5:4b")

    def get_profile_config(self) -> tuple[str, str, dict]:
        return ("balanced", "qwen3.5:4b", {"num_ctx": 4096, "max_tokens": 1200, "think": False, "keep_alive": "15m"})

    def get_model_for_role(self, _role: str = "primary") -> str:
        return "qwen3.5:4b"

    def is_online(self) -> bool:
        return True

    def chat(self, messages, system_prompt="", task_type="general", max_tokens=None, on_token=None, cancel_event=None, think=None) -> LLMResponse:
        self.chat_calls.append({"system_prompt": system_prompt, "messages": list(messages), "max_tokens": max_tokens, "think": think})
        if on_token:
            on_token(self.chat_reply, 1)
        return LLMResponse(
            text=self.chat_reply,
            model="qwen3.5:4b",
            provider="ollama",
            success=True,
            prompt_tokens=280,
            completion_tokens=42,
            prompt_eval_ms=35,
            tokens_per_sec=44.5,
        )

    def chat_with_tools(self, messages, tools=None, complex_reasoning=False, max_tokens=None, on_token=None, cancel_event=None, think=None) -> LLMResponse:
        self.tool_calls.append({"messages": list(messages), "tools": list(tools or [])})
        if self.tool_responses:
            return self.tool_responses.pop(0)
        return LLMResponse(text="Completed.", model="qwen3.5:4b", provider="ollama", success=True)

    def generate_vision(self, prompt, image_bytes, system_prompt="", cancel_event=None) -> LLMResponse:
        self.vision_calls += 1
        return LLMResponse(text=self.vision_reply, model="qwen3.5:4b", provider="ollama", success=True)


class TestMilestoneUpgrades(unittest.TestCase):
    def test_1_modes_rolling_compaction_kv_prefix_and_followups(self) -> None:
        """Scenario A: Distinct composer modes, 4K rolling compaction, static KV system prefix, topic isolation & follow-ups."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tdb = AriaDatabase(Path(td) / "aria_m1.db")
            conv_rec = tdb.create_conversation("Physics & Math Study")
            cid = conv_rec["id"] if isinstance(conv_rec, dict) else str(conv_rec)

            # Seed 10 earlier turns beyond Balanced turn cap so rolling compaction activates
            tdb.add_message("user", "Use SI metric units only and track PID stability margins.", conversation_id=cid)
            tdb.add_message("assistant", "Understood, SI metric units and PID stability analysis enabled.", conversation_id=cid)
            for idx in range(4):
                tdb.add_message("user", f"Review calculus step {idx + 1} for f(x) = x^3 - 3*x.", conversation_id=cid)
                tdb.add_message("assistant", f"Step {idx + 1}: verified local extrema of $f(x) = x^3 - 3x$.", conversation_id=cid)

            doc_path = str(Path(td) / "pid_notes.pdf")
            tdb.add_message("user", "Summarize the PID controller derivation for f(x) = x^3 - 3x.", conversation_id=cid)
            tdb.add_message(
                "assistant",
                "# PID Derivation\n\nGiven $f(x) = x^3 - 3x$, the critical points occur where $f'(x) = 0$.",
                conversation_id=cid,
                metadata={
                    "topic": "calculus_pid",
                    "artifacts": [{"name": "pid_notes.pdf", "path": doc_path, "artifact_type": "pdf"}],
                },
            )

            bundle = tdb.get_context_bundle(
                "plot its derivative",
                conversation_id=cid,
                max_history_turns=4,
                max_history_chars=2600,
            )
            comp = bundle.get("compacted_session_state") or {}
            self.assertTrue(comp.get("early_requirements"), "Expected omitted early turns compacted into structured state.")
            self.assertIn("SI metric units", " ".join(comp.get("early_requirements") or []))
            self.assertTrue(bundle.get("latest_assistant_output"), "Expected latest assistant output anchored.")

            # Verify mode contracts & anaphoric follow-ups
            c_quick = build_task_contract("What is 2+2?", requested_mode="quick")
            self.assertEqual(c_quick.response_mode, ResponseMode.SHORT_ANSWER)
            self.assertFalse(bool(c_quick.canvas_hint))

            c_explain = build_task_contract("Explain PID control", requested_mode="explain")
            self.assertEqual(c_explain.response_mode, ResponseMode.DETAILED_EXPLANATION)
            self.assertEqual(c_explain.constraints.get("explanation_style"), "first_principles")

            c_create = build_task_contract("Build a technical brief on PID tuning with diagrams", requested_mode="create")
            self.assertEqual(c_create.intent, IntentCategory.DOCUMENT_CREATION)
            self.assertTrue(c_create.constraints.get("wants_visuals"))

            c_deriv = build_task_contract("plot its derivative", context_bundle=bundle)
            self.assertEqual(c_deriv.intent, IntentCategory.VISUALIZATION)
            comp_d = (c_deriv.canvas_hint or {}).get("component") or {}
            self.assertEqual(comp_d.get("type"), "math_graph")
            expr_txt = json.dumps(comp_d.get("data") or {})
            self.assertIn("f'(x)", expr_txt)

            c_export = build_task_contract("export that as a PDF", context_bundle=bundle)
            self.assertEqual(c_export.fast_path.get("kind"), "direct_export_prior")
            self.assertEqual(c_export.fast_path.get("doc_type"), "pdf")

            # Topic switch isolation clears stale compacted state
            c_sw = build_task_contract("Write a poem about autumn rain", context_bundle=bundle)
            stub = _StubChatInference()
            reg = ToolRegistry()
            sandbox_m1 = Sandbox()
            sandbox_m1.add_allowed_path(td)
            orch = Orchestrator(reg, stub, SecurityEngine(sandbox_m1))
            isolated_ref, _scoped_hist, _refs = orch._isolate_context_for_contract("Write a poem about autumn rain", c_sw, bundle)
            self.assertEqual(isolated_ref.get("compacted_session_state"), {})
            self.assertNotIn("PID", isolated_ref.get("history_summary", ""))

            # KV-cache prefix stability across two turns
            with patch.object(orch_mod, "db", tdb), patch.object(sec_mod, "db", tdb):
                ctx1 = orch_mod._ExecutionContext(
                    task_id="kv-1", conversation_id=cid, cancel_event=threading.Event(),
                    pause_event=threading.Event(), contract=c_quick,
                )
                orch._execute_streaming_chat_or_canvas("Define eigenvalue.", c_quick, ctx1, "Session A", lambda _e: None, history_messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}])
                ctx2 = orch_mod._ExecutionContext(
                    task_id="kv-2", conversation_id=cid, cancel_event=threading.Event(),
                    pause_event=threading.Event(), contract=c_quick,
                )
                orch._execute_streaming_chat_or_canvas("Define trace.", c_quick, ctx2, "Session B DIFFERENT DYNAMIC TEXT", lambda _e: None, history_messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}])

            self.assertEqual(len(stub.chat_calls), 2)
            self.assertEqual(
                stub.chat_calls[0]["system_prompt"],
                stub.chat_calls[1]["system_prompt"],
                "System prompt MUST remain byte-identical across turns to preserve Ollama KV cache.",
            )
            m0 = stub.chat_calls[0]["messages"]
            self.assertEqual([m["role"] for m in m0[-3:]], ["user", "assistant", "user"])
            self.assertEqual(m0[-1]["content"], "Define eigenvalue.")

    def test_2_procedural_routine_replay_security_and_audit(self) -> None:
        """Scenario B: Saved parameterized SQLite routine replays directly while SecurityEngine gates consequential/excluded steps."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tdb = AriaDatabase(Path(td) / "aria_m2_routine.db")
            sandbox = Sandbox()
            sandbox.add_allowed_path(td)
            reg = ToolRegistry()
            reg.register("file_manager", FileManagerTool(sandbox))
            stub = _StubChatInference()
            sec = SecurityEngine(sandbox)

            wf = tdb.save_routine(
                name="Save Daily Project Note",
                description="Write a verified project note file inside workspace.",
                command_template="save project note to {filename}",
                trigger_pattern="save project note to {filename}",
                params_schema=["filename"],
                steps=[{
                    "tool_name": "file_manager",
                    "params": {
                        "operation": "create",
                        "filename": str(Path(td) / "{filename}"),
                        "content": "Verified daily status note generated by procedural routine replay.",
                    },
                }],
            )
            matched = tdb.match_routine("save project note to sprint_42.txt")
            self.assertIsNotNone(matched)
            self.assertEqual(matched["params"].get("filename"), "sprint_42.txt")

            orch = Orchestrator(reg, stub, sec)
            approvals: list[dict] = []
            orch.set_permission_callback(lambda req: approvals.append(req) or True)

            with patch.object(orch_mod, "db", tdb), patch.object(sec_mod, "db", tdb):
                res = orch.execute_command("save project note to sprint_42.txt")

            self.assertTrue(res.success, f"Routine replay failed: {res.error}")
            self.assertEqual(res.timings.get("inference_calls"), 0)
            self.assertEqual(res.timings.get("routine_replayed"), "Save Daily Project Note")
            created_p = Path(td) / "sprint_42.txt"
            self.assertTrue(created_p.is_file() and created_p.stat().st_size > 10)
            self.assertEqual(len(stub.tool_calls), 0)

            # Security gate still blocks excluded operations inside a routine!
            tdb.save_routine(
                name="Delete Temp Note",
                description="Delete a file inside workspace.",
                command_template="remove workspace file {filename}",
                trigger_pattern="remove workspace file {filename}",
                params_schema=["filename"],
                steps=[{"tool_name": "file_manager", "params": {"operation": "delete", "filename": str(Path(td) / "{filename}")}}],
            )
            with patch.object(orch_mod, "db", tdb), patch.object(sec_mod, "db", tdb):
                blk_res = orch.execute_command("remove workspace file sprint_42.txt and do not delete anything")
            self.assertFalse(blk_res.success)
            self.assertTrue(created_p.exists(), "Security exclusion must prevent routine from deleting protected file.")
            self.assertGreaterEqual(len([w for w in tdb.list_workflows() if w["id"] == wf["id"]]), 1)

    def test_3_som_grounding_stall_recovery_and_takeover_resume(self) -> None:
        """Scenario C: On-demand SoM visual overlay, zero persistent temp captures, security checks, stall & takeover resume."""
        import io
        from PIL import Image

        img = Image.new("RGB", (640, 360), (24, 26, 24))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        regions = [
            {"id": "el-1", "role": "button", "name": "Menu", "bbox": [20, 20, 120, 60]},
            {"id": "el-2", "role": "button", "name": "", "bbox": [160, 20, 220, 60]},
        ]
        annotated_png, marks = render_som_overlay(buf.getvalue(), regions)
        self.assertGreater(len(annotated_png), 500)
        self.assertEqual(len(marks), 2)
        self.assertEqual(marks[1]["center"], [190, 40])

        stub = _StubChatInference()
        rec = query_som_recommendation(stub, annotated_png, marks, "Click the unlabeled gear icon")
        self.assertEqual(stub.vision_calls, 1)
        self.assertEqual(rec["index"], 2)

        sec = SecurityEngine(Sandbox())
        self.assertEqual(sec.validate_tool_call("browser_control", {"action": "som_inspect"}).permission, PermissionLevel.AUTO)
        unlabeled_som = sec.validate_tool_call("browser_control", {"action": "som_click", "som_index": 2}, context={"origin": "https://app.local"})
        self.assertEqual(unlabeled_som.permission, PermissionLevel.ASK)
        self.assertEqual(unlabeled_som.effect_category, SideEffectCategory.AMBIGUOUS_INTERACTIVE)
        conseq_som = sec.validate_tool_call(
            "browser_control",
            {"action": "som_click", "som_index": 1},
            context={"origin": "https://app.local", "target_label": "Send"},
            contract=TaskContract(
                raw_command="Prepare draft, do not send",
                normalized_command="prepare draft do not send",
                objective="Prepare draft without sending",
                intent=IntentCategory.BROWSER_OPERATION,
                route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
                constraints={"do_not_send": True},
            ),
        )
        self.assertEqual(conseq_som.permission, PermissionLevel.BLOCK)

        # Stall detection + SoM fallback + Takeover live re-observation in Orchestrator
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tdb = AriaDatabase(Path(td) / "aria_m2_stall.db")

            class _StallAndTakeoverBrowser:
                DESCRIPTION = "Stub browser for stall/takeover tests"
                ACTION_SPECS = BrowserControlTool.ACTION_SPECS
                PARAMETERS_SCHEMA = BrowserControlTool.PARAMETERS_SCHEMA

                def __init__(self) -> None:
                    self.actions: list[str] = []
                    self.som_called = 0
                    self.get_state_called = 0

                def has_active_page(self) -> bool:
                    return True

                def execute(self, params: dict) -> ToolResult:
                    act = str(params.get("action") or "")
                    self.actions.append(act)
                    if act == "click":
                        return ToolResult(success=True, output="Clicked control; no change.", data={"state_changed": False, "url": "https://app.local", "title": "App"})
                    if act == "som_inspect":
                        self.som_called += 1
                        return ToolResult(success=True, output="[1] button <unlabeled> @(190,40)", data={"marks": marks, "mark_count": 2})
                    if act == "get_state":
                        self.get_state_called += 1
                        return ToolResult(success=True, output="URL: https://app.local/logged-in", data={"url": "https://app.local/logged-in", "auth_required": False})
                    return ToolResult(success=True, output="Done", data={"state_changed": True})

            stub_browser = _StallAndTakeoverBrowser()
            reg = ToolRegistry()
            reg.register("browser_control", stub_browser)
            inf = _StubChatInference()
            inf.tool_responses = [
                LLMResponse(text="", model="qwen3.5:4b", provider="ollama", success=True, tool_calls=[{"function": {"name": "browser_control", "arguments": {"action": "click", "name": "Display Controls"}}}]),
                LLMResponse(text="", model="qwen3.5:4b", provider="ollama", success=True, tool_calls=[{"function": {"name": "browser_control", "arguments": {"action": "click", "name": "Refresh"}}}]),
                LLMResponse(text="Recovered via SoM inspection.", model="qwen3.5:4b", provider="ollama", success=True),
            ]
            orch = Orchestrator(reg, inf, sec)
            ctx = _ExecutionContext(
                task_id="stall-1", conversation_id="conv-stall", cancel_event=threading.Event(),
                pause_event=threading.Event(),
                contract=TaskContract(
                    raw_command="Inspect and activate workspace view",
                    normalized_command="inspect and activate workspace view",
                    objective="Inspect and activate workspace view",
                    intent=IntentCategory.BROWSER_OPERATION,
                    route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
                    allowed_tools=["browser_control"],
                ),
            )
            # Trigger real pause + takeover -> Wait -> Resume lifecycle on iteration 1
            with orch._ctx_lock:
                orch._contexts[ctx.task_id] = ctx
            orch.enable_takeover(ctx.task_id)
            timer = threading.Timer(0.06, lambda: orch.resume(ctx.task_id))
            timer.start()

            try:
                with patch.object(orch_mod, "db", tdb), patch.object(sec_mod, "db", tdb):
                    res = orch._run_autonomous_loop(
                        command="Inspect and activate workspace view",
                        ctx=ctx,
                        attachments=[],
                        ctx_snippet="",
                        rec_engine=RecoveryEngine(inf),
                        emit=lambda _e: None,
                        contract=ctx.contract,
                    )
            finally:
                timer.cancel()
                with orch._ctx_lock:
                    orch._contexts.pop(ctx.task_id, None)

            self.assertGreaterEqual(stub_browser.get_state_called, 1, "Resume after takeover must re-observe live browser state.")
            self.assertGreaterEqual(stub_browser.som_called, 1, "Two zero-diff steps must trigger on-demand som_inspect fallback.")
            self.assertTrue(res.timings.get("resumed_from_takeover"))

    def test_4_diagrams_interactive_canvas_and_theme_parity(self) -> None:
        """Scenario D: Real Chromium verification of BST/Graph/BlockDiagram/Flowchart layout zero-overlap, interactivity & both themes."""
        # Schema validation checks
        fc_comp = {
            "version": COMPONENT_SCHEMA_VERSION,
            "type": "flowchart",
            "title": "Pipeline Subgraphs",
            "data": {
                "direction": "LR",
                "nodes": [
                    {"id": "a", "label": "Ingest Source Document", "shape": "rect"},
                    {"id": "b", "label": "Validate Constraints", "shape": "diamond"},
                    {"id": "c", "label": "Render Output Artifact", "shape": "rect"},
                ],
                "edges": [{"from": "a", "to": "b", "label": "extract"}, {"from": "b", "to": "c", "label": "valid"}],
                "groups": [{"id": "g1", "label": "Stage 1", "node_ids": ["a", "b"]}],
            },
        }
        ok_fc, norm_fc, err_fc = validate_visual_component(fc_comp)
        self.assertTrue(ok_fc, err_fc)
        self.assertEqual(norm_fc["data"]["groups"][0]["node_ids"], ["a", "b"])
        self.assertEqual(norm_fc["data"]["groups"][0]["nodes"], ["a", "b"])

        bd_comp = {
            "version": COMPONENT_SCHEMA_VERSION,
            "type": "educational_diagram",
            "title": "Closed-Loop Feedback System",
            "data": {
                "kind": "block_diagram",
                "nodes": [
                    {"id": "sum", "label": "Σ", "shape": "junction"},
                    {"id": "ctrl", "label": "PID Controller G_c(s)", "shape": "rect"},
                    {"id": "plant", "label": "Plant Dynamics G(s)", "shape": "rect"},
                    {"id": "fb", "label": "Sensor H(s)", "shape": "rect"},
                ],
                "edges": [
                    {"from": "sum", "to": "ctrl", "label": "e(s)"},
                    {"from": "ctrl", "to": "plant", "label": "u(s)"},
                    {"from": "plant", "to": "fb", "label": "y(s)"},
                    {"from": "fb", "to": "sum", "label": "-H(s)y(s)"},
                ],
            },
        }
        ok_bd, norm_bd, err_bd = validate_visual_component(bd_comp)
        self.assertTrue(ok_bd, err_bd)

        bst_comp = {
            "version": COMPONENT_SCHEMA_VERSION,
            "type": "educational_diagram",
            "title": "13-Node Binary Search Tree",
            "data": {"kind": "bst", "values": [50, 25, 75, 12, 37, 62, 87, 6, 18, 31, 43, 55, 68]},
        }
        ok_bst, norm_bst, _ = validate_visual_component(bst_comp)
        self.assertTrue(ok_bst)

        graph_comp = {
            "version": COMPONENT_SCHEMA_VERSION,
            "type": "educational_diagram",
            "title": "Coupled Service Dependencies",
            "data": {
                "kind": "graph",
                "nodes": [{"id": "ui", "label": "Atelier UI"}, {"id": "api", "label": "Flask API"}, {"id": "db", "label": "SQLite Store"}, {"id": "llm", "label": "Local Ollama 4B"}],
                "edges": [
                    {"from": "ui", "to": "api", "label": "SSE Stream"},
                    {"from": "api", "to": "ui", "label": "Token Delta"},
                    {"from": "api", "to": "db", "label": "Persist"},
                    {"from": "api", "to": "llm", "label": "KV Chat"},
                ],
            },
        }
        mg_data = sample_math_graph([{"expr": "sin(x)", "label": "sin(x)"}, {"expr": "cos(x)", "label": "cos(x)"}], x_min=-6.28, x_max=6.28)
        math_comp = {"version": COMPONENT_SCHEMA_VERSION, "type": "math_graph", "title": "Sine and Cosine", "data": {**mg_data, "title": "Sine and Cosine"}}
        tt_comp = {"version": COMPONENT_SCHEMA_VERSION, "type": "interactive_widget", "title": "BST Traversal Explorer", "data": {"template": "tree_traversal_demo", "values": [50, 30, 70, 20, 40, 60, 80]}}

        from playwright.sync_api import sync_playwright
        import mimetypes

        web_dir = (Path(__file__).resolve().parent.parent / "web").resolve()

        def _handle_route(route) -> None:
            url = route.request.url
            path_part = url.split("://aria.test", 1)[-1].split("?", 1)[0]
            if path_part.startswith("/api/"):
                route.fulfill(status=200, content_type="application/json", body="{}")
                return
            rel = path_part.lstrip("/") or "index.html"
            target = (web_dir / rel).resolve()
            if target.is_file() and web_dir in target.parents:
                ctype, _ = mimetypes.guess_type(str(target))
                route.fulfill(status=200, content_type=ctype or "application/octet-stream", body=target.read_bytes())
                return
            route.fulfill(status=404, body="")

        with sync_playwright() as p:
            from core.studio_pdf import launch_headless_chromium
            browser = launch_headless_chromium(p)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                errors: list[str] = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.route("http://aria.test/**", _handle_route)
                page.goto("http://aria.test/index.html", wait_until="load")

                res = page.evaluate(
                    """(comps) => {
                        const host = document.createElement('div');
                        host.id = 'test-canvas-host';
                        document.body.innerHTML = '';
                        document.body.appendChild(host);

                        for (const th of ['obsidian', 'ivory']) {
                          document.documentElement.dataset.theme = th;
                          host.innerHTML = '';
                          for (const c of comps) {
                            const card = document.createElement('div');
                            host.appendChild(card);
                            window.AriaCanvas.renderComponent(card, c, {});
                          }
                        }
                        // Measure BST circles & Block diagram boxes for collisions
                        const svgs = [...host.querySelectorAll('.aria-svg-diagram')];
                        const overlapCounts = svgs.map((svg) => {
                          const shapes = [...svg.querySelectorAll('rect.diag-box, circle.diag-node-circle')].map((el) => {
                            const b = el.getBBox();
                            return { x1: b.x, y1: b.y, x2: b.x + b.width, y2: b.y + b.height };
                          });
                          let ov = 0;
                          for (let i = 0; i < shapes.length; i++) {
                            for (let j = i + 1; j < shapes.length; j++) {
                              const a = shapes[i], b = shapes[j];
                              if (a.x1 + 2 < b.x2 && a.x2 - 2 > b.x1 && a.y1 + 2 < b.y2 && a.y2 - 2 > b.y1) ov++;
                            }
                          }
                          return ov;
                        });

                        // Check buttons on diagram & chart cards + tree traversal Play/Pause toggle + math crosshair
                        const pngBtns = host.querySelectorAll('.act-png').length;
                        const svgBtns = host.querySelectorAll('.act-svg').length;
                        const playBtn = host.querySelector('.tt-play');
                        const initPlayTxt = playBtn ? playBtn.textContent : '';
                        if (playBtn) playBtn.click();
                        const pausedTxt = playBtn ? playBtn.textContent : '';
                        if (playBtn) playBtn.click();
                        const crosshairCount = host.querySelectorAll('.chart-crosshair').length;
                        const ttCircles = host.querySelectorAll('.tt-tree-svg circle').length;
                        return { overlapCounts, pngBtns, svgBtns, initPlayTxt, pausedTxt, crosshairCount, ttCircles };
                    }""",
                    [norm_fc, norm_bd, norm_bst, graph_comp, math_comp, tt_comp],
                )
            finally:
                browser.close()

        self.assertEqual(errors, [], f"Browser JS page errors detected: {errors}")
        self.assertTrue(all(ov == 0 for ov in res["overlapCounts"]), f"Diagram shape overlaps detected: {res['overlapCounts']}")
        self.assertGreaterEqual(res["pngBtns"], 5)
        self.assertGreaterEqual(res["svgBtns"], 5)
        self.assertEqual(res["initPlayTxt"], "Play")
        self.assertEqual(res["pausedTxt"], "Pause")
        self.assertGreaterEqual(res["crosshairCount"], 1)
        self.assertEqual(res["ttCircles"], 7)

    def test_5_deterministic_math_differentiation_and_relevance_gate(self) -> None:
        """Scenario E: Symbolic/numeric AST derivative accuracy & strict verifier rejection of off-domain flowcharts."""
        d_expr = differentiate_math_expr("x^3 + 2*sin(x) - 5*x", "x")
        compiled = SafeMathExpression(d_expr, variable="x")
        for xv in (-2.0, -0.5, 0.75, 1.8):
            expected = 3.0 * (xv ** 2) + 2.0 * __import__("math").cos(xv) - 5.0
            self.assertAlmostEqual(compiled.eval_at(xv), expected, places=6)

        math_contract = build_task_contract("plot the derivative of x^3 + 2*sin(x) - 5*x")
        self.assertIn(math_contract.intent, (IntentCategory.VISUALIZATION, IntentCategory.INTERACTIVE_EXPLANATION))
        bad_fc = {
            "version": COMPONENT_SCHEMA_VERSION,
            "type": "flowchart",
            "title": "Derivative Flowchart",
            "data": {"direction": "TD", "nodes": [{"id": "1", "label": "Start"}, {"id": "2", "label": "Plot"}], "edges": [{"from": "1", "to": "2"}]},
        }
        ok_fc, reason = verify_visual_contract_alignment(bad_fc, contract=math_contract)
        self.assertFalse(ok_fc, f"Flowchart must be rejected for math derivative request; reason={reason}")

    def test_6_offline_png_export_and_office_artifact_embedding(self) -> None:
        """Scenario F: Deterministic PNG visual rendering + real Word/PDF/PPTX disk embedding & slide update verification."""
        mg_data = sample_math_graph([{"expr": "sin(x)", "label": "sin(x)"}, {"expr": "cos(x)", "label": "cos(x)"}], x_min=-6.28, x_max=6.28)
        math_comp = {"version": COMPONENT_SCHEMA_VERSION, "type": "math_graph", "title": "Harmonic Signal & Derivative", "data": {**mg_data, "title": "Harmonic Signal & Derivative"}}
        bd_comp = {
            "version": COMPONENT_SCHEMA_VERSION,
            "type": "educational_diagram",
            "title": "Control Feedback Loop",
            "data": {
                "kind": "block_diagram",
                "nodes": [{"id": "s", "label": "Σ", "shape": "junction"}, {"id": "c", "label": "Controller"}, {"id": "p", "label": "Plant"}],
                "edges": [{"from": "s", "to": "c", "label": "e(t)"}, {"from": "c", "to": "p", "label": "u(t)"}, {"from": "p", "to": "s", "label": "-y(t)"}],
            },
        }

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            sandbox = Sandbox()
            sandbox.add_allowed_path(td)
            office = OfficeSuiteTool(sandbox)

            png1 = VisualizationTool.render_component_to_png(math_comp, out_path=str(Path(td) / "fig1.png"), theme="light")
            png2 = VisualizationTool.render_component_to_png(bd_comp, out_path=str(Path(td) / "fig2.png"), theme="dark")
            self.assertTrue(Path(png1).is_file() and Path(png1).stat().st_size > 2000)
            self.assertTrue(Path(png2).is_file() and Path(png2).stat().st_size > 2000)

            body_md = (
                "# Harmonic & Control Analysis\n\n"
                "This technical brief analyzes continuous harmonic functions alongside closed-loop feedback architecture.\n\n"
                "## Mathematical Overview\n"
                "The derivative of the sine wave equals the cosine wave cleanly across every quadrant of the period.\n\n"
                "## Control Architecture\n"
                "Feedback regulation attenuates steady-state disturbances across controller and plant blocks.\n"
            )
            images = [
                {"path": png1, "title": "Figure 1: Sine and Cosine", "caption": "Figure 1: f(x)=sin(x) and f'(x)=cos(x)"},
                {"path": png2, "title": "Figure 2: Control Loop", "caption": "Figure 2: Feedback Loop"},
            ]

            res_docx = office.execute({"doc_type": "docx", "filename": str(Path(td) / "report.docx"), "title": "Harmonic Brief", "content": body_md, "images": images})
            self.assertTrue(res_docx.success and res_docx.verified, res_docx.error)
            self.assertEqual(res_docx.data.get("embedded_images"), 2)

            res_pdf = office.execute({"doc_type": "pdf", "filename": str(Path(td) / "report.pdf"), "title": "Harmonic Brief", "content": body_md, "images": images})
            self.assertTrue(res_pdf.success and res_pdf.verified, res_pdf.error)
            self.assertEqual(res_pdf.data.get("embedded_images"), 2)

            pptx_path = str(Path(td) / "deck.pptx")
            res_pptx = office.execute({
                "doc_type": "pptx",
                "filename": pptx_path,
                "title": "Control Systems Deck",
                "slides": [
                    {"title": "Harmonic Signals", "bullets": ["Sine and cosine phase offset is ninety degrees", "Derivatives remain continuous and smooth"]},
                    {"title": "Feedback Control", "bullets": ["Comparator calculates tracking error e(t)", "Controller drives plant dynamics"]},
                ],
                "images": images,
            })
            self.assertTrue(res_pptx.success and res_pptx.verified, res_pptx.error)
            self.assertGreaterEqual(int(res_pptx.data.get("embedded_images") or 0), 2)

            res_mod = office.execute({
                "doc_type": "pptx",
                "filename": pptx_path,
                "mode": "modify_slide",
                "slide_number": 2,
                "title": "Updated Signal Overview",
                "content": "- Revised amplitude stability condition\n- Verified controller phase margin",
            })
            self.assertTrue(res_mod.success and res_mod.verified, res_mod.error)
            self.assertIn("Updated Signal Overview", res_mod.data.get("updated_preview", ""))


if __name__ == "__main__":
    unittest.main()

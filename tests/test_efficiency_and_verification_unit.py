"""Focused unit & local-fixture acceptance tests for ARIA efficiency, routing, verification, and safety upgrades."""

from __future__ import annotations

import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest

import core.orchestrator as orch_mod
import core.verifier as ver_mod
import models.inference_manager as inf_mod
import safety.security as sec_mod
from config import PERFORMANCE_PROFILES
from core.contracts import (
    IntentCategory,
    OutcomeRequirement,
    OutcomeStatus,
    RouteConfidence,
    TaskContract,
)
from core.intent import build_task_contract
from core.orchestrator import ORCHESTRATOR_SYSTEM_PROMPT, Orchestrator, _ExecutionContext
from core.verifier import VerificationEngine
from memory.database import AriaDatabase
from models.base_client import LLMResponse
from models.inference_manager import InferenceManager
from safety.security import (
    AuthorizationLedger,
    PermissionLevel,
    Sandbox,
    SecurityEngine,
    SideEffectCategory,
    classify_action_effect,
)
from tools.browser_control import BrowserControlTool
from tools.code_runner import CodeRunnerTool
from tools.content_generator import ContentGeneratorTool
from tools.desktop_automation import DesktopAutomationTool
from tools.file_manager import FileManagerTool
from tools.office_suite import OfficeSuiteTool
from tools.registry import (
    DEFAULT_TOOL_BUDGET,
    MAX_TOOL_BUDGET,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from tools.system_info import SystemInfoTool
from tools.visualizer import VisualizationTool


_INTERACTIVE_HTML = """<!doctype html>
<html>
<head><title>Efficiency Fixture App</title></head>
<body>
  <h1 id="hdr">Workspace Settings</h1>
  <div id="status">Theme: Light</div>
  <label for="msg">Note</label>
  <input id="msg" type="text" placeholder="Enter note" />
  <button id="noop" type="button">Ping</button>
  <button id="apply" type="button" onclick="applyTheme()">Apply Theme</button>
  <script>
    function applyTheme() {
      document.getElementById('status').innerText = 'Theme: Dark Applied';
      if (!document.getElementById('done-badge')) {
        const b = document.createElement('button');
        b.id = 'done-badge';
        b.type = 'button';
        b.innerText = 'Completed';
        document.body.appendChild(b);
      }
    }
  </script>
</body>
</html>
"""


class _FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/app"):
            body = _INTERACTIVE_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


def _build_registry(inf: object) -> tuple[ToolRegistry, SecurityEngine]:
    sb = Sandbox()
    reg = ToolRegistry()
    reg.register("file_manager", FileManagerTool(sb))
    reg.register("code_runner", CodeRunnerTool(sb))
    reg.register("desktop_automation", DesktopAutomationTool(inf))
    reg.register("browser_control", BrowserControlTool(sb))
    reg.register("office_suite", OfficeSuiteTool(sb))
    reg.register("content_generator", ContentGeneratorTool(inf))
    reg.register("system_info", SystemInfoTool())
    reg.register("visualizer", VisualizationTool())
    return reg, SecurityEngine(sb)


class _RecordingInference:
    """Stub InferenceManager recording exact messages, tools, and reasoning args per autonomous turn."""

    def __init__(self, scripted_turns: list[LLMResponse]) -> None:
        self._turns = list(scripted_turns)
        self.calls: list[dict[str, object]] = []
        self._profile_name = "balanced"

    def get_profile_config(self) -> tuple[str, dict[str, object], str]:
        return "balanced", dict(PERFORMANCE_PROFILES["balanced"]), "qwen3.5:4b"

    def chat_with_tools(
        self,
        messages: list[dict[str, object]],
        tools: list[dict[str, object]] | None = None,
        complex_reasoning: bool = False,
        **kwargs: object,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": copy.deepcopy(messages),
                "tools_json": json.dumps(tools or [], sort_keys=True),
                "complex_reasoning": complex_reasoning,
                "think": kwargs.get("think"),
            }
        )
        if self._turns:
            return self._turns.pop(0)
        return LLMResponse(text="Done.", model="qwen3.5:4b", tokens_used=12, success=True)

    def chat(self, *args: object, **kwargs: object) -> LLMResponse:
        raise AssertionError("chat() should not be called during _run_autonomous_loop")

    def generate(self, *args: object, **kwargs: object) -> LLMResponse:
        raise AssertionError("generate() should not be called")

    def generate_json(self, *args: object, **kwargs: object) -> dict[str, object]:
        raise AssertionError("generate_json() should not be called")


class _FailIfCalledInference:
    """Fails the test immediately if any LLM inference method is invoked on deterministic routes."""

    _profile_name = "balanced"

    def get_profile_config(self) -> tuple[str, dict[str, object], str]:
        return "balanced", dict(PERFORMANCE_PROFILES["balanced"]), "qwen3.5:4b"

    def chat(self, *args: object, **kwargs: object) -> LLMResponse:
        raise AssertionError("Deterministic route invoked LLM chat()")

    def chat_with_tools(self, *args: object, **kwargs: object) -> LLMResponse:
        raise AssertionError("Deterministic route invoked LLM chat_with_tools()")

    def generate(self, *args: object, **kwargs: object) -> LLMResponse:
        raise AssertionError("Deterministic route invoked LLM generate()")

    def generate_json(self, *args: object, **kwargs: object) -> dict[str, object]:
        raise AssertionError("Deterministic route invoked LLM generate_json()")


class TestEfficiencyAndVerificationUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.db = AriaDatabase(db_path=Path(cls.tmpdir.name) / "aria_unit_eff.db")
        cls._orig_dbs = (orch_mod.db, ver_mod.db, sec_mod.db, inf_mod.db)
        orch_mod.db = cls.db
        ver_mod.db = cls.db
        sec_mod.db = cls.db
        inf_mod.db = cls.db

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
        cls.port = cls.server.server_address[1]
        cls._srv_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls._srv_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        orch_mod.db, ver_mod.db, sec_mod.db, inf_mod.db = cls._orig_dbs
        try:
            BrowserControlTool().execute({"action": "close"})
        except Exception:
            pass
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmpdir.cleanup()

    def test_1_kv_cache_prefix_stability_and_balanced_think_determinism(self) -> None:
        scripted = [
            LLMResponse(
                text="",
                model="qwen3.5:4b",
                tokens_used=20,
                success=True,
                tool_calls=[{"function": {"name": "file_manager", "arguments": {"operation": "list"}}}],
            ),
            LLMResponse(
                text="",
                model="qwen3.5:4b",
                tokens_used=22,
                success=True,
                tool_calls=[{"function": {"name": "file_manager", "arguments": {"operation": "organize_preview", "directory": "Workspace"}}}],
            ),
            LLMResponse(
                text="Checked workspace files and verified nonexistent_probe.txt does not exist.",
                model="qwen3.5:4b",
                tokens_used=18,
                success=True,
                tool_calls=[],
            ),
        ]
        rec_inf = _RecordingInference(scripted)
        reg, sec = _build_registry(rec_inf)
        orch = Orchestrator(reg, rec_inf, sec)
        contract = TaskContract(
            raw_command="Inspect workspace directory and verify nonexistent_probe.txt",
            normalized_command="inspect workspace directory and verify nonexistent_probe.txt",
            intent=IntentCategory.FILE_MANAGEMENT,
            objective="Inspect workspace files",
            allowed_tools=["file_manager"],
            tool_budget=8,
            required_outcomes=[OutcomeRequirement("file_op", "File operation verified", required=True)],
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            action_mode="executable",
        )
        ctx = _ExecutionContext(
            task_id="kv-task-1",
            conversation_id="conv-kv-1",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
            contract=contract,
        )
        dyn_ctx = "CURRENT ENVIRONMENT:\nActive Window: TestWindow\nStep Timestamp: 2026-12-15T20:50:00"
        res = orch._run_autonomous_loop(
            command=contract.raw_command,
            ctx=ctx,
            attachments=[],
            ctx_snippet=dyn_ctx,
            rec_engine=orch.recovery,
            emit=lambda _ev: None,
            contract=contract,
        )
        self.assertTrue(res.success, res.error)
        self.assertEqual(len(rec_inf.calls), 3)

        # System prompt must remain byte-identical and free of dynamic metadata
        sys0 = rec_inf.calls[0]["messages"][0]["content"]
        self.assertEqual(sys0, ORCHESTRATOR_SYSTEM_PROMPT)
        self.assertNotIn("TestWindow", str(sys0))
        self.assertNotIn("2026-12-15", str(sys0))
        self.assertIn("TestWindow", rec_inf.calls[0]["messages"][1]["content"])

        for i in range(1, len(rec_inf.calls)):
            self.assertEqual(rec_inf.calls[i]["messages"][0], rec_inf.calls[0]["messages"][0])
            self.assertEqual(rec_inf.calls[i]["tools_json"], rec_inf.calls[0]["tools_json"])
            prev_msgs = rec_inf.calls[i - 1]["messages"]
            # Append-only exact prefix preservation for KV-cache reuse
            self.assertEqual(rec_inf.calls[i]["messages"][: len(prev_msgs)], prev_msgs)
            self.assertFalse(rec_inf.calls[i]["complex_reasoning"])
        self.assertFalse(rec_inf.calls[0]["complex_reasoning"])

        # InferenceManager must lock Eco and Balanced to deterministic think=False even if complex_reasoning=True
        class _StubClient:
            def __init__(self) -> None:
                self.seen_think: list[object] = []

            def chat(self, **kwargs: object) -> LLMResponse:
                self.seen_think.append(kwargs.get("think"))
                return LLMResponse(text="ok", model="qwen3.5:4b", success=True)

        inf_mgr = InferenceManager()
        try:
            stub_client = _StubClient()
            inf_mgr._get_client = lambda _m: stub_client  # type: ignore[method-assign]
            inf_mgr._ensure_ollama_online = lambda: True  # type: ignore[method-assign]
            inf_mgr.set_profile("balanced")
            inf_mgr.chat_with_tools([{"role": "user", "content": "hi"}], complex_reasoning=True)
            inf_mgr.set_profile("eco")
            inf_mgr.chat_with_tools([{"role": "user", "content": "hi"}], complex_reasoning=True)
            self.assertEqual(stub_client.seen_think, [False, False])
        finally:
            inf_mgr._stop_reaper.set()

    def test_2_contract_scoped_tool_budget_and_schema_conciseness(self) -> None:
        dummy_inf = _FailIfCalledInference()
        reg, _ = _build_registry(dummy_inf)

        all_tools = reg.get_ollama_tools(None)
        all_chars = len(json.dumps(all_tools))
        self.assertLessEqual(len(all_tools), MAX_TOOL_BUDGET)
        self.assertGreaterEqual(len(all_tools), 8)
        self.assertLess(all_chars, 12000, f"Expected concise schemas (<12000 chars), got {all_chars}")

        # Single-domain browser contract: strictly 1 tool, no desktop_automation or system_info overlap
        c_browser = build_task_contract("Open example.com and click Sign in")
        self.assertEqual(c_browser.allowed_tools, ["browser_control"])
        self.assertLessEqual(c_browser.tool_budget, DEFAULT_TOOL_BUDGET)
        browser_schemas = reg.get_ollama_tools(c_browser.allowed_tools, contract=c_browser)
        self.assertEqual([t["function"]["name"] for t in browser_schemas], ["browser_control"])
        browser_chars = len(json.dumps(browser_schemas))
        self.assertLess(browser_chars, 2600)

        # Single-domain desktop control: no system_info leakage unless requested
        c_desk = build_task_contract("Minimize the active Notepad window")
        self.assertEqual(c_desk.allowed_tools, ["desktop_automation"])
        self.assertNotIn("system_info", c_desk.allowed_tools)

        # Standalone code execution: no file_manager or browser overlap
        c_code = build_task_contract("Run python code to compute 12 * 13")
        self.assertNotIn("file_manager", c_code.allowed_tools)
        self.assertNotIn("browser_control", c_code.allowed_tools)

        # Contract with > MAX_TOOL_BUDGET tools gets capped to MAX_TOOL_BUDGET (10)
        oversized = TaskContract(
            raw_command="test cap",
            normalized_command="test cap",
            intent=IntentCategory.COMBINED_WORKFLOW,
            objective="test cap",
            allowed_tools=[f"t{i}" for i in range(12)],
            tool_budget=15,
            required_outcomes=[OutcomeRequirement("operation_verified", "Verified", required=True)],
        )
        self.assertLessEqual(oversized.tool_budget, MAX_TOOL_BUDGET)
        self.assertLessEqual(len(oversized.allowed_tools), MAX_TOOL_BUDGET)
        print(
            f"\n[METRIC] Schema sizing: all_8_tools={all_chars} chars, "
            f"contract_scoped_browser={browser_chars} chars ({len(browser_schemas)} tool)"
        )

    def test_3_compact_diff_observations_and_deterministic_routing(self) -> None:
        sb = Sandbox()
        bc = BrowserControlTool(sb)
        app_url = f"http://127.0.0.1:{self.port}/app"
        try:
            # Ensure screenshot is never automatically invoked by navigate/click/get_state
            orig_screenshot = bc._screenshot
            bc._screenshot = lambda _p: (_ for _ in ()).throw(AssertionError("screenshot() should only run on explicit request"))  # type: ignore[method-assign]
            try:
                nav_res = bc.execute({"action": "navigate", "url": app_url, "headless": True})
                self.assertTrue(nav_res.success, nav_res.error)
                nav_out = nav_res.output or ""
                self.assertTrue(("[e" in nav_out or "el-" in nav_out), f"Expected element refs in observation: {nav_out[:200]}")
                self.assertNotIn("<!doctype", nav_out.lower())
                self.assertNotIn("<script", nav_out.lower())
                self.assertNotIn("screenshot_path", nav_res.data or {})

                noop_res = bc.execute({"action": "click", "name": "Ping"})
                self.assertFalse(noop_res.success)
                self.assertFalse((noop_res.data or {}).get("state_changed"))
                self.assertFalse(noop_res.verified)
                self.assertIn((noop_res.data or {}).get("evidence_level"), ("no_op_dead_click", "input_issued"))
                self.assertLess(len((noop_res.output or "") + (noop_res.error or "")), int(len(nav_out) * 0.7))

                apply_res = bc.execute({"action": "click", "name": "Apply Theme"})
                self.assertTrue(apply_res.success, apply_res.error)
                self.assertTrue((apply_res.data or {}).get("state_changed"))
                self.assertTrue(apply_res.verified)
                self.assertIn("app_state_achieved", str((apply_res.data or {}).get("evidence_level")))
                self.assertLess(len(apply_res.output or ""), len(nav_out))
                print(
                    f"\n[METRIC] Browser obs sizing: full_nav={len(nav_out)} chars, "
                    f"noop_diff={len(noop_res.output or '')} chars, "
                    f"state_change_diff={len(apply_res.output or '')} chars"
                )
            finally:
                bc._screenshot = orig_screenshot  # type: ignore[method-assign]
        finally:
            bc.execute({"action": "close"})

        # Deterministic-first routing: zero LLM calls for navigate, file list, and window minimize
        strict_inf = _FailIfCalledInference()
        reg, sec = _build_registry(strict_inf)

        desktop_calls: list[dict[str, object]] = []

        class _StubDesktopTool(DesktopAutomationTool):
            def execute(self, params: dict[str, object]) -> ToolResult:
                desktop_calls.append(dict(params))
                return ToolResult(
                    success=True,
                    output="Arranged 'Active' -> minimize",
                    data={"window_title": "Active", "arrangement": "minimize", "state_changed": True, "evidence_level": "app_state_achieved"},
                    verified=True,
                )

        reg.register("desktop_automation", _StubDesktopTool())
        orch = Orchestrator(reg, strict_inf, sec)
        try:
            nav_exec = orch.execute_command(f"Open {app_url}")
            self.assertTrue(nav_exec.success, nav_exec.error)
            self.assertEqual(nav_exec.timings.get("inference_calls"), 0)
            self.assertTrue(nav_exec.verification.get("verified"), nav_exec.verification)

            file_exec = orch.execute_command("List files in workspace")
            self.assertTrue(file_exec.success, file_exec.error)
            self.assertEqual(file_exec.timings.get("inference_calls"), 0)
            self.assertTrue(file_exec.verification.get("verified"), file_exec.verification)

            desk_exec = orch.execute_command("Minimize active window")
            self.assertTrue(desk_exec.success, desk_exec.error)
            self.assertEqual(desk_exec.timings.get("inference_calls"), 0)
            self.assertEqual(len(desktop_calls), 1)
            self.assertEqual(desktop_calls[0].get("action"), "arrange_window")
            self.assertEqual(desktop_calls[0].get("arrangement"), "minimize")
            self.assertTrue(desk_exec.verification.get("verified"), desk_exec.verification)
        finally:
            try:
                reg.get_tool("browser_control").execute({"action": "close"})
            except Exception:
                pass

    def test_4_strict_verifier_unified_ledger_and_unknown_control_security(self) -> None:
        ver = VerificationEngine()

        # 4a. No truthy text fallback on time_read / math_eval
        c_time = build_task_contract("What time is it?")
        rep_time = ver.verify_task("What time is it?", [], final_output="It is 10:00 AM", contract=c_time)
        self.assertFalse(rep_time.verified)
        self.assertEqual(rep_time.outcomes[0]["status"], OutcomeStatus.UNVERIFIED)

        # 4b. Recipient matching rejects wrong active header (no `or True` bypass)
        c_msg = build_task_contract("Open site.example and message Alice saying 'Hello team'")
        rep_wrong_recip = ver.verify_task(
            c_msg.raw_command,
            [{
                "step_number": 1,
                "tool_name": "browser_control",
                "params": {"action": "click", "name": "Alice"},
                "success": True,
                "verified": True,
                "data": {
                    "url": "https://site.example/chat",
                    "recipient_confirmed": True,
                    "chat_state": {"header": "Bob", "composer_text": "Hello team"},
                    "new_outgoing_messages": ["Hello team"],
                    "outgoing_observed": True,
                    "evidence_level": "consequential_completed",
                },
            }],
            contract=c_msg,
        )
        self.assertFalse(rep_wrong_recip.verified)
        outcomes_wr = {o["key"]: o["status"] for o in rep_wrong_recip.outcomes}
        self.assertEqual(outcomes_wr["target_disambiguated"], OutcomeStatus.FAILED)
        self.assertEqual(outcomes_wr["message_sent"], OutcomeStatus.FAILED)

        # 4c. Wrong outgoing payload rejected even when outgoing_observed=True; exact normalized passes
        rep_wrong_msg = ver.verify_task(
            c_msg.raw_command,
            [{
                "step_number": 1,
                "tool_name": "browser_control",
                "params": {"action": "click", "name": "Send", "value": "Hello team"},
                "success": True,
                "verified": True,
                "data": {
                    "url": "https://site.example/chat",
                    "recipient_confirmed": True,
                    "chat_state": {"header": "Alice", "composer_text": "Wrong draft"},
                    "new_outgoing_messages": ["Different message"],
                    "outgoing_observed": True,
                    "evidence_level": "consequential_completed",
                },
            }],
            contract=c_msg,
        )
        self.assertFalse(rep_wrong_msg.verified)
        outcomes_wm = {o["key"]: o["status"] for o in rep_wrong_msg.outcomes}
        self.assertEqual(outcomes_wm["message_prepared"], OutcomeStatus.FAILED)
        self.assertEqual(outcomes_wm["message_sent"], OutcomeStatus.FAILED)

        rep_exact_msg = ver.verify_task(
            c_msg.raw_command,
            [{
                "step_number": 1,
                "tool_name": "browser_control",
                "params": {"action": "click", "name": "Send"},
                "success": True,
                "data": {
                    "url": "https://site.example/chat",
                    "recipient_confirmed": True,
                    "chat_state": {"header": "Alice\nOnline", "composer_text": "  hello   team "},
                    "new_outgoing_messages": ["Hello team\n12:04 PM"],
                    "outgoing_observed": True,
                    "evidence_level": "consequential_completed",
                },
            }],
            contract=c_msg,
        )
        self.assertTrue(rep_exact_msg.verified, rep_exact_msg.failures)

        # 4d. input_issued with verified=True shortcut must not mark operation/browser VERIFIED
        c_act = TaskContract(
            raw_command="Click submit",
            normalized_command="click submit",
            intent=IntentCategory.BROWSER_OPERATION,
            objective="Click control",
            allowed_tools=["browser_control"],
            required_outcomes=[OutcomeRequirement("browser_action_verified", "Verified", required=True)],
            action_mode="executable",
        )
        rep_unverified = ver.verify_task(
            c_act.raw_command,
            [{"step_number": 1, "tool_name": "browser_control", "params": {"action": "click", "name": "Ping"}, "success": True, "verified": True, "data": {"evidence_level": "input_issued", "state_changed": False}}],
            contract=c_act,
        )
        self.assertFalse(rep_unverified.verified)
        self.assertEqual(rep_unverified.outcomes[0]["status"], OutcomeStatus.UNVERIFIED)

        # 4e. Non-existent file fails file_op verification even when tool claims success=True
        missing_path = Path(self.tmpdir.name) / "missing_output.txt"
        c_file = TaskContract(
            raw_command="Create missing_output.txt",
            normalized_command="create missing_output.txt",
            intent=IntentCategory.FILE_MANAGEMENT,
            objective="Create file",
            allowed_tools=["file_manager"],
            required_outcomes=[OutcomeRequirement("file_op", "File op", required=True)],
            action_mode="executable",
        )
        rep_missing = ver.verify_task(
            c_file.raw_command,
            [{"step_number": 1, "tool_name": "file_manager", "params": {"operation": "create", "filename": str(missing_path)}, "success": True, "data": {"operation": "create", "file_path": str(missing_path)}}],
            contract=c_file,
        )
        self.assertFalse(rep_missing.verified)

        # 4f. Unified taxonomy & safe defaults for unknown/unlabeled/ambiguous controls
        sec = SecurityEngine(Sandbox())
        ctx_known = {"origin": "https://site.example", "interactive_elements": {"el-1": {"id": "el-1", "name": "Search", "role": "button"}}}
        r_unknown_id = sec.validate_tool_call("browser_control", {"action": "click", "element_id": "el-99"}, context=ctx_known)
        self.assertEqual(r_unknown_id.permission, PermissionLevel.ASK)
        self.assertEqual(r_unknown_id.effect_category, SideEffectCategory.AMBIGUOUS_INTERACTIVE)

        r_unlabeled = sec.validate_tool_call("browser_control", {"action": "click", "selector": "#action-btn"}, context=ctx_known)
        self.assertEqual(r_unlabeled.permission, PermissionLevel.ASK)
        self.assertEqual(r_unlabeled.effect_category, SideEffectCategory.AMBIGUOUS_INTERACTIVE)

        r_ambig = sec.validate_tool_call("browser_control", {"action": "click", "name": "OK"}, context=ctx_known)
        self.assertEqual(r_ambig.permission, PermissionLevel.ASK)
        self.assertEqual(r_ambig.effect_category, SideEffectCategory.AMBIGUOUS_INTERACTIVE)

        r_unverified_enter = sec.validate_tool_call("browser_control", {"action": "press", "key": "Enter"}, context={"origin": "https://site.example"})
        self.assertEqual(r_unverified_enter.permission, PermissionLevel.ASK)
        self.assertEqual(r_unverified_enter.effect_category, SideEffectCategory.AMBIGUOUS_INTERACTIVE)

        r_desk_ambig = sec.validate_tool_call("desktop_automation", {"action": "click_control", "control_name": "Continue", "app_name": "Setup"})
        self.assertEqual(r_desk_ambig.permission, PermissionLevel.ASK)
        self.assertEqual(r_desk_ambig.effect_category, SideEffectCategory.AMBIGUOUS_INTERACTIVE)

        self.assertEqual(
            classify_action_effect("browser_control", {"action": "click", "name": "Send"}),
            SideEffectCategory.EXTERNAL_TRANSMIT,
        )
        self.assertEqual(
            classify_action_effect("desktop_automation", {"action": "whatsapp_message", "send_now": True, "recipient": "Alice", "message": "Hi"}),
            SideEffectCategory.EXTERNAL_TRANSMIT,
        )

        # 4g. Orchestrator duplicate & uncertain_committed prevention across click/Enter
        exec_count = 0

        class _CountingBrowserStub:
            DESCRIPTION = "Stub browser"
            PARAMETERS_SCHEMA = BrowserControlTool.PARAMETERS_SCHEMA
            ACTION_SPECS = BrowserControlTool.ACTION_SPECS

            def has_active_page(self) -> bool:
                return False

            def execute(self, params: dict[str, object]) -> ToolResult:
                nonlocal exec_count
                exec_count += 1
                # Return uncertain external transmission (input_issued, unconfirmed delivery)
                return ToolResult(
                    success=True,
                    output="Clicked Send (unconfirmed)",
                    data={"url": "https://site.example/chat", "evidence_level": "input_issued"},
                    verified=False,
                )

        stub_reg = ToolRegistry()
        stub_reg.register("browser_control", _CountingBrowserStub())
        orch = Orchestrator(stub_reg, _FailIfCalledInference(), SecurityEngine(Sandbox()))
        orch.set_permission_callback(lambda *_args: True)

        ledger_ctx = _ExecutionContext(
            task_id="dup-1",
            conversation_id="conv-dup",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
            contract=c_msg,
            auth_ledger=AuthorizationLedger(task_id="dup-1"),
            op_context={
                "origin": "https://site.example",
                "url": "https://site.example/chat",
                "recipient": "Alice",
                "staged_payload": "Hello team",
                "focused_known": True,
                "focused_is_composer": True,
            },
        )
        _, res1, st1, _, _ = orch._execute_validated_tool(
            ctx=ledger_ctx,
            step_num=1,
            tool_name="browser_control",
            raw_args={"action": "click", "name": "Send", "element_id": "el-2"},
            emit=lambda _e: None,
            iteration=1,
            rec_engine=orch.recovery,
        )
        self.assertTrue(res1.success)
        self.assertEqual(st1, "ok")
        self.assertEqual(exec_count, 1)

        # Alternate Enter-key send for the same origin/recipient/payload MUST be blocked without re-executing
        _, res2, st2, _, _ = orch._execute_validated_tool(
            ctx=ledger_ctx,
            step_num=2,
            tool_name="browser_control",
            raw_args={"action": "press", "key": "Enter"},
            emit=lambda _e: None,
            iteration=2,
            rec_engine=orch.recovery,
        )
        self.assertFalse(res2.success)
        self.assertEqual(st2, "reobserve_required")
        self.assertTrue((res2.data or {}).get("uncertain_committed"))
        self.assertEqual(exec_count, 1)


if __name__ == "__main__":
    unittest.main()

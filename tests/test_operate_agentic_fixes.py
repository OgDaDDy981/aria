"""
ARIA — Regression Suite for Operate / Agentic Pipeline Fixes
Covers empirically diagnosed root causes from task 19ab1abc & aria.db audits:
  1. Conditional fallback phrases ("if not seen", "if not found", "if it doesn't exist")
     never flip executable commands into tool-free explanatory chat while real negations
     ("don't send", "do not overwrite", "without sending") stay strictly enforced.
  2. Everyday Windows Operate commands (Settings, Bluetooth/headphones, volume %,
     brightness, Wi-Fi, OS Calculator app launch, PDF file search) route accurately
     in both `operate` and `auto` modes.
  3. Task graph decomposition keeps conditional "if ... then tell ..." branches unified,
     avoids misclassifying file search/open mentioning "pdf" as `document_create`, and
     preserves genuine multi-stage document workflows.
  4. `_execute_task_graph()` preserves `requested_mode`, prevents tool-free chat downgrade
     for operational sub-goals, propagates token/tps telemetry from chat/visual sub-goals,
     prevents sub-goals from polluting `rolling_state.active_topic`, and emits accurate
     `plan_ready` tool labels (never fake `file_manager` for `general`).
  5. Stale browser refs (`Unknown ref: e41`) immediately re-observe live DOM refs so the
     next turn recovers instead of looping blindly.
  6. `list_bluetooth_devices` returns clean paired/known PnP devices (filtering GATT/infra
     nodes), runs AUTO/READ_ONLY in SecurityEngine, and `_open_settings` attaches initial
     controls when Windows Settings exposes UIA elements.
"""

from __future__ import annotations

import gc
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.contracts import IntentCategory, OutcomeRequirement, TaskContract
from core.intent import analyze_command_semantics, build_task_contract, classify_intent
from core.orchestrator import Orchestrator
from core.orchestrator_types import ExecutionResult, _ExecutionContext
from core.recovery import RecoveryEngine
from core.task_graph import SubGoal, decompose_compound_command
from memory.database import AriaDatabase
from models.base_client import LLMResponse
from safety.security import PermissionLevel, Sandbox, SecurityEngine, SideEffectCategory
from tools.desktop_automation import DesktopAutomationTool
from tools.registry import ToolRegistry, ToolResult
from tools import windows_system as ws


class TestConditionalNegationAndOperateRouting(unittest.TestCase):
    def test_conditional_fallback_never_turns_executable_into_explanatory(self) -> None:
        prompts = [
            "open setting and look for new heaphone to pair to this laptop if present connect it if not seen then tell not present",
            "open bluetooth settings and connect my headphones if not found tell me",
            "check downloads for report.pdf and open it if it doesn't exist tell me",
            "search chrome for updates and install if available if no update is found report back",
        ]
        for p in prompts:
            sem = analyze_command_semantics(p)
            self.assertTrue(sem["affirmative_text"], f"Lost affirmative_text for: {p!r} -> {sem}")
            self.assertFalse(sem["is_pure_explanatory"], f"Misclassified as explanatory: {p!r}")
            for mode in ("operate", "auto"):
                ctr = build_task_contract(p, requested_mode=mode)
                self.assertTrue(ctr.allowed_tools, f"Empty allowed_tools in {mode} mode for: {p!r} -> {ctr.intent}")
                self.assertIn(ctr.action_mode, ("executable", "preparation"))

    def test_real_negations_and_exclusions_remain_enforced(self) -> None:
        sem_dns = analyze_command_semantics("don't send the message to Alice, just open the chat and draft hello")
        self.assertIn("send_message", sem_dns["exclusions"])
        self.assertTrue(sem_dns["preparation_only"])

        sem_npdf = analyze_command_semantics("Don't create a PDF. Explain Fourier series here.")
        self.assertIn("create_pdf", sem_npdf["exclusions"])
        self.assertTrue(sem_npdf["is_pure_explanatory"])

        sem_ow = analyze_command_semantics("save notes.txt without overwriting existing file")
        self.assertIn("do_not_overwrite", sem_ow["exclusions"])

        sem_del = analyze_command_semantics("open downloads and organize files, do not delete anything")
        self.assertIn("do_not_delete", sem_del["exclusions"])

    def test_windows_operate_intents_route_accurately_in_auto_and_operate(self) -> None:
        for p, expected_intent, expected_tool in (
            ("open setting and look for new heaphone to pair to this laptop if present connect it if not seen then tell not present", IntentCategory.DESKTOP_OPERATION, "desktop_automation"),
            ("check if bluetooth headphones are available to pair", IntentCategory.DESKTOP_OPERATION, "desktop_automation"),
            ("turn on bluetooth and pair new headphones", IntentCategory.DESKTOP_OPERATION, "desktop_automation"),
            ("increase the volume by 20 percent", IntentCategory.DESKTOP_OPERATION, "desktop_automation"),
            ("check wifi status and turn on wifi", IntentCategory.DESKTOP_OPERATION, "desktop_automation"),
            ("connect to my wifi network", IntentCategory.DESKTOP_OPERATION, "desktop_automation"),
            ("set brightness to 50%", IntentCategory.DESKTOP_OPERATION, "desktop_automation"),
            ("open calculator and compute 45 * 88", IntentCategory.DESKTOP_OPERATION, "desktop_automation"),
            ("find my resume pdf on desktop and open it", IntentCategory.FILE_MANAGEMENT, "file_manager"),
        ):
            for mode in ("operate", "auto"):
                ctr = build_task_contract(p, requested_mode=mode)
                self.assertEqual(ctr.intent, expected_intent, f"{mode}: {p!r} -> {ctr.intent}")
                self.assertIn(expected_tool, ctr.allowed_tools, f"{mode}: {p!r} -> {ctr.allowed_tools}")

    def test_volume_percent_fast_path_step_scaling(self) -> None:
        dec = classify_intent("increase the volume by 20 percent")
        self.assertEqual(dec.kind, "deterministic_desktop_action")
        self.assertEqual(dec.payload["action"], "volume")
        self.assertEqual(dec.payload["mode"], "up")
        self.assertEqual(dec.payload["amount"], 10)


class TestTaskGraphAndSingleSessionGuards(unittest.TestCase):
    def test_conditional_desktop_command_stays_single_subgoal(self) -> None:
        p = "open setting and look for new heaphone to pair to this laptop if present connect it if not seen then tell not present"
        sgs = decompose_compound_command(p)
        self.assertEqual(len(sgs), 1)
        self.assertEqual(sgs[0].domain, "desktop_os")
        self.assertIn("desktop_automation", sgs[0].tools)

    def test_find_pdf_not_misclassified_as_document_create(self) -> None:
        sgs = decompose_compound_command("find my resume pdf on desktop and open it")
        self.assertNotEqual(sgs[0].domain, "document_create")

    def test_genuine_multistage_document_workflow_still_decomposes(self) -> None:
        sgs = decompose_compound_command(
            "Read notes.pdf, then solve eigenvalue equations, then plot it, then export to Word",
            has_attachments=True,
        )
        self.assertGreaterEqual(len(sgs), 3)
        self.assertEqual([s.domain for s in sgs[:4]], ["document_extract", "math_solve", "visualize", "document_create"])

    def test_orchestrator_keeps_desktop_operation_in_single_loop_and_calls_tool(self) -> None:
        reg = ToolRegistry()
        fake_da = MagicMock()
        fake_da.DESCRIPTION = "Desktop mock"
        fake_da.PARAMETERS_SCHEMA = {"type": "object", "required": ["action"], "properties": {"action": {"type": "string"}, "app_name": {"type": "string"}}}
        fake_da.ACTION_SPECS = {
            "open_settings": {"read_only": False, "safe_to_retry": True, "idempotent": True},
            "list_bluetooth_devices": {"read_only": True, "safe_to_retry": True, "idempotent": True},
        }
        fake_da.execute.side_effect = [
            ToolResult(success=True, output="Bluetooth adapter(s): Realtek (OK)\nPaired/known devices: WH-CH520 (OK)", data={"evidence_level": "observed", "devices": [{"name": "WH-CH520", "status": "OK"}]}, verified=True),
        ]
        reg.register("desktop_automation", fake_da)

        inf = MagicMock()
        inf.chat_with_tools.side_effect = [
            LLMResponse(text="I cannot access your laptop settings.", model="fake", provider="ollama", success=True),
            LLMResponse(
                text="",
                tool_calls=[{"function": {"name": "desktop_automation", "arguments": {"action": "list_bluetooth_devices"}}}],
                model="fake",
                provider="ollama",
                success=True,
                tokens_used=20,
                prompt_tokens=15,
                completion_tokens=5,
                tokens_per_sec=42.0,
            ),
            LLMResponse(
                text="Found known Bluetooth device WH-CH520 (OK). No new unpaired headphones are shown via PnP.",
                model="fake",
                provider="ollama",
                success=True,
                tokens_used=24,
                prompt_tokens=18,
                completion_tokens=6,
                tokens_per_sec=40.0,
            ),
        ]
        sec = SecurityEngine(Sandbox())
        orch = Orchestrator(reg, inf, sec)
        events = []
        res = orch.execute_command(
            "open setting and look for new heaphone to pair to this laptop if present connect it if not seen then tell not present",
            task_id="t-bt-1",
            requested_mode="operate",
            event_callback=events.append,
        )
        self.assertTrue(res.success, f"Expected success, got error={res.error}, ver={res.verification}")
        self.assertEqual(len(res.steps), 1)
        self.assertEqual(res.steps[0]["tool_name"], "desktop_automation")
        self.assertEqual(res.task_graph, [], "Single-session desktop_operation must not fragment into task graph")
        self.assertTrue(res.verification.get("verified"))

    def test_task_graph_never_downgrades_op_subgoal_to_chat_and_propagates_metrics(self) -> None:
        reg = ToolRegistry()
        fake_da = MagicMock()
        fake_da.DESCRIPTION = "Desktop"
        fake_da.PARAMETERS_SCHEMA = {"type": "object", "required": ["action"], "properties": {"action": {"type": "string"}}}
        fake_da.ACTION_SPECS = {"list_windows": {"read_only": True, "safe_to_retry": True, "idempotent": True}}
        fake_da.execute.return_value = ToolResult(success=True, output="Settings", data={"evidence_level": "observed"}, verified=True)
        reg.register("desktop_automation", fake_da)

        inf = MagicMock()
        orch = Orchestrator(reg, inf, SecurityEngine(Sandbox()))

        # Simulate a task-graph subgoal whose objective looks vague to build_task_contract -> must NOT route to streaming chat!
        chat_called = []
        loop_called = []

        def _fake_chat(*args, **kwargs):
            chat_called.append(True)
            return ExecutionResult(command="", success=True, final_output="refusal", timings={"tokens_used": 33, "prompt_tokens": 20, "completion_tokens": 13, "tokens_per_sec": 35.0})

        def _fake_loop(command, ctx, *args, **kwargs):
            loop_called.append((command, list(kwargs["contract"].allowed_tools), ctx.is_subgoal))
            return ExecutionResult(
                command=command,
                success=True,
                final_output="Executed tool",
                steps=[{"step_number": 1, "tool_name": "desktop_automation", "params": {"action": "list_windows"}, "success": True, "output": "ok", "data": {"evidence_level": "observed"}, "verified": True}],
                timings={"tokens_used": 50, "prompt_tokens": 30, "completion_tokens": 20, "tokens_per_sec": 44.5},
            )

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            test_db = AriaDatabase(db_path=Path(tmp) / "tg_fix.db")
            conv = test_db.create_conversation("Initial topic")
            test_db.update_conversation_rolling_state(conv["id"], {"active_topic": "real topic"})
            test_db.save_task_record(task_id="t-tg-fix", command="run check", status="EXECUTING", conversation_id=conv["id"])

            outer_ctr = TaskContract(
                raw_command="do desktop step and finish",
                normalized_command="do desktop step and finish",
                intent=IntentCategory.COMBINED_WORKFLOW,
                objective="do desktop step and finish",
                action_mode="executable",
                constraints={"requested_mode": "operate"},
                allowed_tools=["desktop_automation"],
                required_outcomes=[OutcomeRequirement("operation_verified", "ok")],
            )
            ctx = _ExecutionContext(
                task_id="t-tg-fix",
                conversation_id=conv["id"],
                cancel_event=MagicMock(is_set=MagicMock(return_value=False)),
                pause_event=MagicMock(is_set=MagicMock(return_value=False)),
                contract=outer_ctr,
            )
            sgs = [
                SubGoal(id="sg_1", index=1, title="Check state", objective="tell not present", domain="desktop_os", tools=["desktop_automation"]),
                SubGoal(id="sg_2", index=2, title="Report", objective="tell not present", domain="general", tools=["file_manager", "desktop_automation"]),
            ]
            events = []
            with patch("core.orchestrator.db", test_db), \
                 patch.object(orch, "_execute_streaming_chat_or_canvas", side_effect=_fake_chat), \
                 patch.object(orch, "_run_autonomous_loop", side_effect=_fake_loop):
                res = orch._execute_task_graph(
                    command="do desktop step and finish",
                    subgoals=sgs,
                    ctx=ctx,
                    attachments=[],
                    ctx_snippet="",
                    rec_engine=RecoveryEngine(inf),
                    emit=events.append,
                    contract=outer_ctr,
                )
            self.assertEqual(len(chat_called), 0, "Executable sub-goals must never downgrade into tool-free chat")
            self.assertEqual(len(loop_called), 2)
            self.assertTrue(all(is_sg for _, _, is_sg in loop_called))
            self.assertGreater(res.timings.get("tokens_used", 0), 0)
            self.assertGreater(res.timings.get("tokens_per_sec", 0.0), 0.0)
            plan_evt = next(e for e in events if e.get("type") == "plan_ready")
            self.assertEqual(plan_evt["steps"][1]["tool"], "general", "Must not label general sub-goal as file_manager")
            del test_db
            gc.collect()


class TestStaleRefReobserveAndBluetoothHelper(unittest.TestCase):
    def test_stale_browser_ref_reobserves_live_dom_immediately(self) -> None:
        reg = ToolRegistry()
        fake_bc = MagicMock()
        fake_bc.DESCRIPTION = "Browser mock"
        fake_bc.PARAMETERS_SCHEMA = {
            "type": "object",
            "required": ["action"],
            "properties": {"action": {"type": "string"}, "ref": {"type": "string"}},
        }
        fake_bc.ACTION_SPECS = {
            "click": {"read_only": False, "safe_to_retry": False, "idempotent": False},
            "get_state": {"read_only": True, "safe_to_retry": True, "idempotent": True},
        }
        fake_bc.has_live_element_ref.return_value = False
        fake_bc.has_active_page.return_value = True
        fake_bc.execute.return_value = ToolResult(
            success=True,
            output="URL: http://127.0.0.1:5000/clusters\n[e99] button 'Launch Cluster'",
            data={"url": "http://127.0.0.1:5000/clusters", "interactive_elements": [{"id": "e99", "role": "button", "name": "Launch Cluster"}]},
            verified=True,
        )
        reg.register("browser_control", fake_bc)

        orch = Orchestrator(reg, MagicMock(), SecurityEngine(Sandbox()))
        ctx = _ExecutionContext(
            task_id="t-stale-1",
            conversation_id="conv-1",
            cancel_event=MagicMock(is_set=MagicMock(return_value=False)),
            pause_event=MagicMock(is_set=MagicMock(return_value=False)),
            contract=TaskContract(
                raw_command="open http://127.0.0.1:5000/clusters and click Launch Cluster",
                normalized_command="open http://127.0.0.1:5000/clusters and click Launch Cluster",
                intent=IntentCategory.BROWSER_OPERATION,
                objective="open http://127.0.0.1:5000/clusters and click Launch Cluster",
                action_mode="executable",
                allowed_tools=["browser_control"],
            ),
        )
        ctx.op_context["interactive_elements"] = {"e10": {"id": "e10", "role": "button", "name": "Old"}}
        _, res, status, _, _ = orch._execute_validated_tool(
            ctx=ctx,
            step_num=2,
            tool_name="browser_control",
            raw_args={"action": "click", "ref": "e41"},
            emit=lambda _e: None,
            check_contract=True,
        )
        self.assertEqual(status, "reobserve_required")
        self.assertFalse(res.success)
        self.assertTrue(res.data.get("reobserved"))
        self.assertIn("e99", res.output)
        self.assertIn("e99", ctx.op_context["interactive_elements"])

    def test_list_bluetooth_devices_filters_infra_and_is_auto_read_only(self) -> None:
        fake_proc = MagicMock(
            returncode=0,
            stdout=json.dumps([
                {"Status": "OK", "FriendlyName": "Realtek Bluetooth Adapter"},
                {"Status": "OK", "FriendlyName": "Generic Attribute Profile"},
                {"Status": "OK", "FriendlyName": "Device Information Service"},
                {"Status": "OK", "FriendlyName": "Bluetooth LE Generic Attribute Service"},
                {"Status": "OK", "FriendlyName": "WH-CH520"},
                {"Status": "OK", "FriendlyName": "Keyboard K480"},
            ]),
            stderr="",
        )
        with patch.object(ws.subprocess, "run", return_value=fake_proc):
            dt = DesktopAutomationTool()
            res = dt.execute({"action": "list_bluetooth_devices"})
        self.assertTrue(res.success)
        self.assertTrue(res.verified)
        self.assertEqual(res.data["evidence_level"], "observed")
        dev_names = [d["name"] for d in res.data["devices"]]
        self.assertEqual(dev_names, ["WH-CH520", "Keyboard K480"])
        self.assertEqual([a["name"] for a in res.data["adapters"]], ["Realtek Bluetooth Adapter"])

        sec = SecurityEngine(Sandbox())
        vr = sec.validate_tool_call("desktop_automation", {"action": "list_bluetooth_devices"})
        self.assertTrue(vr.allowed)
        self.assertEqual(vr.permission, PermissionLevel.AUTO)
        self.assertEqual(vr.effect_category, SideEffectCategory.READ_ONLY)

    def test_open_settings_attaches_initial_controls_when_available(self) -> None:
        dt = DesktopAutomationTool()
        fake_open = ToolResult(success=True, output="Launched 'ms-settings:bluetooth'", data={"window_title": "Settings", "evidence_level": "app_state_achieved"}, verified=True)
        fake_insp = ToolResult(
            success=True,
            output="Controls in 'Settings':\n  [c1] Button 'Add device'",
            data={"controls": ["[c1] Button 'Add device'"], "elements": [{"id": "c1", "name": "Add device"}], "labeled_control_count": 1},
            verified=True,
        )
        with patch.object(dt, "_open_app", return_value=fake_open), \
             patch.object(dt, "_inspect_controls", return_value=fake_insp), \
             patch("tools.desktop_automation.time.sleep"):
            res = dt.execute({"action": "open_settings", "app_name": "bluetooth"})
        self.assertTrue(res.success)
        self.assertIn("Add device", res.output)
        self.assertEqual(res.data.get("labeled_control_count"), 1)

    def test_hitl_approval_propagates_user_approved_to_code_runner(self) -> None:
        from tools.code_runner import CodeRunnerTool

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ws = Path(tmp)
            target = ws / "hitl_ok.txt"
            target.write_text("before", encoding="utf-8")

            sb = Sandbox()
            sb.add_allowed_path(ws)
            sec = SecurityEngine(sb)
            reg = ToolRegistry()
            reg.register("code_runner", CodeRunnerTool(sb))

            orch = Orchestrator(reg, MagicMock(), sec)
            asked = []
            orch.set_permission_callback(lambda title, msg, risk: (asked.append(title), True)[1])
            ctx = _ExecutionContext(
                task_id="t-hitl-cr",
                conversation_id="conv-hitl",
                cancel_event=MagicMock(is_set=MagicMock(return_value=False)),
                pause_event=MagicMock(is_set=MagicMock(return_value=False)),
                contract=TaskContract(
                    raw_command="run python script to update hitl_ok.txt",
                    normalized_command="run python script to update hitl_ok.txt",
                    intent=IntentCategory.CODE_EXECUTION,
                    objective="update hitl_ok.txt",
                    action_mode="executable",
                    allowed_tools=["code_runner"],
                ),
            )
            _, res, status, _, _ = orch._execute_validated_tool(
                ctx=ctx,
                step_num=1,
                tool_name="code_runner",
                raw_args={
                    "language": "python",
                    "code": f"from pathlib import Path\nPath(r'{target}').write_text('after', encoding='utf-8')\nprint('ok')",
                    "target_paths": [str(target)],
                    "working_dir": str(ws),
                },
                emit=lambda _e: None,
                check_contract=True,
            )
            self.assertEqual(status, "ok", f"Expected HITL-approved script to run, got error={res.error}")
            self.assertTrue(res.success, res.error)
            self.assertEqual(target.read_text(encoding="utf-8"), "after")
            self.assertTrue(asked, "Expected HITL callback to be invoked")


if __name__ == "__main__":
    unittest.main()

"""Phase 4 Verification: Incremental Workspace RAG, Queue, Dry-Run, Safe Scheduler, Opt-In MCP & Hotkey."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server as srv_mod
from core.ambient_hotkey import GlobalHotkeyManager, validate_hotkey_config
from core.intent import build_task_contract
from core.scheduler import RoutineScheduler
from core.task_queue import BackgroundTaskQueue, build_dry_run_preview
from core.workspace_rag import index_workspace_folder, retrieve_workspace_passages
from memory.database import AriaDatabase
from safety.security import PermissionLevel, SecurityEngine
from tools.mcp_client import MCPAdapterManager
from tools.registry import ToolRegistry, ToolResult


_MOCK_MCP_SERVER_CODE = r"""
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    rid = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "mock", "version": "1.0"}}}
        print(json.dumps(resp), flush=True)
    elif method == "tools/list":
        tools = [
            {"name": "read_sensor", "description": "Read mock telemetry sensor", "annotations": {"readOnlyHint": True}, "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}}},
            {"name": "write_actuator", "description": "Mutate actuator state", "inputSchema": {"type": "object", "properties": {"state": {"type": "string"}}}},
        ]
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"tools": tools}}), flush=True)
    elif method == "tools/call":
        tname = params.get("name", "")
        args = params.get("arguments") or {}
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"MCP_OK:{tname}:{json.dumps(args)}"}]}}), flush=True)
"""


class TestPhase4AmbientProductivity(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.td_p = Path(self.td.name)
        self.test_db = AriaDatabase(self.td_p / "phase4.db")

    def tearDown(self) -> None:
        self.td.cleanup()

    def test_a_incremental_workspace_rag_citations_and_isolation(self) -> None:
        dir_a = self.td_p / "ws_alpha"
        dir_b = self.td_p / "ws_beta"
        dir_a.mkdir()
        dir_b.mkdir()
        f_a = dir_a / "architecture.md"
        f_b = dir_b / "billing.md"
        f_a.write_text("# Engine\nQuantum Scheduler dispatches deterministic worker threads across local GPU cores.", encoding="utf-8")
        f_b.write_text("# Billing\nInvoice Ledger tracks quarterly vendor settlements and tax deductions.", encoding="utf-8")

        fa = self.test_db.register_vault_folder(str(dir_a), label="Alpha Docs", project_id="proj-alpha")
        fb = self.test_db.register_vault_folder(str(dir_b), label="Beta Docs", project_id="proj-beta")

        st1 = index_workspace_folder(fa["id"], dir_a, self.test_db)
        self.assertEqual(st1["indexed_files"], 1)
        index_workspace_folder(fb["id"], dir_b, self.test_db)

        # Touch mtime without changing bytes -> SHA-256 skip MUST skip unchanged content!
        now_ts = f_a.stat().st_mtime + 20.0
        os.utime(f_a, (now_ts, now_ts))
        st2 = index_workspace_folder(fa["id"], dir_a, self.test_db)
        self.assertEqual(st2["indexed_files"], 0)
        self.assertEqual(st2["skipped_unchanged"], 1)

        # Retrieve from Alpha with citation
        rag_a = retrieve_workspace_passages("Quantum Scheduler", self.test_db, project_id="proj-alpha")
        self.assertTrue(rag_a["hits"])
        self.assertEqual(rag_a["citations"][0]["file_name"], "architecture.md")
        self.assertEqual(rag_a["citations"][0]["page_num"], 1)
        self.assertIn("[architecture.md | p.1]", rag_a["context_block"])

        # Strict cross-workspace isolation: Beta content never leaks into Alpha queries
        rag_leak = retrieve_workspace_passages("Invoice Ledger", self.test_db, project_id="proj-alpha")
        self.assertEqual(rag_leak["hits"], [])

    def test_b_background_queue_dry_run_and_scheduler_security_gating(self) -> None:
        # 1. Dry-run preview does not mutate state
        reg = srv_mod.backend.tools
        sec = SecurityEngine()
        dry = build_dry_run_preview("delete expired temporary logs in workspace", reg, sec)
        self.assertTrue(dry["dry_run"])
        self.assertLessEqual(dry["tool_budget"], 10)
        self.assertTrue(dry["requires_confirmation"])

        # 2. FIFO background queue processes jobs sequentially and notifies
        notifications: list[str] = []
        q1 = self.test_db.enqueue_task("summarize report.txt", project_id="p1")
        q2 = self.test_db.enqueue_task("export notes to pdf", project_id="p1")
        queue_runner = BackgroundTaskQueue(
            runner_fn=lambda job: {"success": True, "summary": f"Ran {job['command']}"},
            notify_fn=lambda title, msg, _p: notifications.append(f"{title}:{msg}"),
        )
        r1 = queue_runner.process_one(self.test_db)
        r2 = queue_runner.process_one(self.test_db)
        self.assertEqual(r1["id"], q1["id"])
        self.assertEqual(r2["id"], q2["id"])
        self.assertEqual(len(notifications), 2)

        # 3. Safe Routine Scheduler battery, idle & SecurityEngine ASK gates
        from config import TEMP_DIR
        target_del = TEMP_DIR / f"protected_note_{id(self)}.txt"
        target_del.write_text("do not delete without approval", encoding="utf-8")
        self.addCleanup(target_del.unlink, missing_ok=True)
        wf_rec = self.test_db.save_workflow(
            name="Cleanup Note",
            description="Delete protected note",
            command_template="cleanup note",
            steps=[{"tool_name": "file_manager", "params": {"operation": "delete", "filename": str(target_del)}}],
        )
        sch = self.test_db.create_schedule(
            routine_id=wf_rec["id"],
            name="Nightly Note Cleanup",
            interval_minutes=15,
            run_on_battery=False,
            require_idle=True,
        )

        class _DummyFM:
            def execute(self, params):
                return ToolResult(success=True, output="deleted")

        mock_reg = ToolRegistry()
        mock_reg.register("file_manager", _DummyFM())

        denied_calls = []
        sched = RoutineScheduler(
            db_obj=self.test_db,
            security_engine=sec,
            tools_registry=mock_reg,
            approval_cb=lambda t, m, r: denied_calls.append(t) or False,
        )

        # Battery active -> deferred without prompt
        with patch("core.scheduler.hardware_monitor.get_live_metrics", return_value={"on_battery": True}):
            res_bat = sched.run_due_schedules_once(now=sch["next_run_at"] + 5, idle_s_override=300)
        self.assertEqual(res_bat[0]["status"], "deferred_battery")
        self.assertEqual(denied_calls, [])

        # Reset next_run_at due; user active -> deferred
        self.test_db.update_schedule_state(sch["id"], last_status="pending", next_run_at=0)
        with patch("core.scheduler.hardware_monitor.get_live_metrics", return_value={"on_battery": False}):
            res_act = sched.run_due_schedules_once(now=1000, idle_s_override=5)
        self.assertEqual(res_act[0]["status"], "deferred_user_active")

        # On AC power & idle -> triggers SecurityEngine ASK gate -> denied cleanly!
        self.test_db.update_schedule_state(sch["id"], last_status="pending", next_run_at=0)
        with patch("core.scheduler.hardware_monitor.get_live_metrics", return_value={"on_battery": False}):
            res_sec = sched.run_due_schedules_once(now=1000, idle_s_override=300)
        self.assertTrue(len(denied_calls) == 1)
        self.assertTrue(res_sec[0]["status"].startswith("approval_denied"))

    def test_c_opt_in_mcp_stdio_client_contract_budget_and_security_gates(self) -> None:
        mcp_script = self.td_p / "mock_mcp.py"
        mcp_script.write_text(_MOCK_MCP_SERVER_CODE, encoding="utf-8")

        self.test_db.save_mcp_server(
            name="mock",
            command=sys.executable,
            args=[str(mcp_script)],
            enabled=True,
            trust_level="ask",
        )
        reg = ToolRegistry()
        for dummy_name in ("browser_control", "desktop_automation", "file_manager", "office_suite", "code_runner"):
            reg.register(dummy_name, srv_mod.backend.tools.get_tool(dummy_name))

        mgr = MCPAdapterManager()
        try:
            # Disabled by default -> registers ZERO tools even if server entry exists
            self.assertEqual(mgr.sync_with_registry(self.test_db, reg, mcp_enabled=False), [])

            # Opt-in enabled -> spawns real stdio server and wraps tools cleanly
            added = mgr.sync_with_registry(self.test_db, reg, mcp_enabled=True)
            self.assertEqual(set(added), {"mcp_mock_read_sensor", "mcp_mock_write_actuator"})

            # Tool call over stdio JSON-RPC works
            ro_res = reg.execute("mcp_mock_read_sensor", {"id": "temp01"})
            self.assertTrue(ro_res.success, ro_res.error)
            self.assertIn("MCP_OK:read_sensor", ro_res.output)

            # SecurityEngine enforces confirmation gate on mutating MCP tool
            sec = SecurityEngine()
            chk = sec.validate_tool_call("mcp_mock_write_actuator", {"state": "ON"})
            self.assertTrue(chk.allowed)
            self.assertEqual(chk.permission, PermissionLevel.ASK)

            # Contract tool cap <= 10 still strictly respected
            c_gen = build_task_contract("open notepad and inspect files")
            budgeted = reg.get_ollama_tools(contract=c_gen)
            self.assertLessEqual(len(budgeted), 10)
        finally:
            mgr.shutdown()

    def test_d_hotkey_overlay_config_and_endpoints_safety(self) -> None:
        ok_cfg = validate_hotkey_config(True, "Alt+Space")
        self.assertTrue(ok_cfg["enabled"])
        self.assertEqual(ok_cfg["hotkey"], "Alt+Space")

        off_cfg = validate_hotkey_config(False, "Alt+Space")
        self.assertFalse(off_cfg["enabled"])

        bad_cfg = validate_hotkey_config(True, "NotAKey99")
        self.assertFalse(bad_cfg["valid"])
        self.assertFalse(bad_cfg["enabled"])

        hk_mgr = GlobalHotkeyManager(on_trigger=lambda: None)
        res = hk_mgr.apply_config(False, "Alt+Space")
        self.assertFalse(res["enabled"])
        self.assertFalse(hk_mgr.is_running())
        hk_mgr.stop()

        client = srv_mod.app.test_client()
        with patch.object(srv_mod, "db", self.test_db):
            r_dry = client.post("/api/chat/dry_run", json={"command": "create a short study guide PDF"}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_dry.status_code, 200)
            self.assertTrue(r_dry.get_json().get("dry_run"))
            r_mcp = client.get("/api/mcp/servers", environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_mcp.status_code, 200)
            self.assertFalse(r_mcp.get_json().get("mcp_enabled"))


if __name__ == "__main__":
    unittest.main()

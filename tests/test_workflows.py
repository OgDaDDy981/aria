"""Workflow, Deterministic Intent, Flask API Contract, Recovery & Permission Gate Tests."""
from __future__ import annotations

import json
import shutil
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server
from config import TEMP_DIR
from core.intent import classify_intent
from core.orchestrator import Orchestrator
from core.recovery import RecoveryEngine
from core.verifier import VerificationEngine
from models.base_client import LLMResponse


class _MockInference:
    """Minimal isolated fake used strictly for deterministic HITL/cancel unit verification."""

    def __init__(self, script_fn):
        self._fn = script_fn

    def generate_json(self, **kwargs):
        return LLMResponse(text='{"steps":[]}', model="mock", provider="mock", success=True)

    def chat_with_tools(self, messages, tools=None, complex_reasoning=False, cancel_event=None):
        return self._fn(messages, cancel_event)

    def generate(self, **kwargs):
        return LLMResponse(text="OK", model="mock", provider="mock", success=True)


class TestWorkflowsAndServerAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.client = server.app.test_client()

    def test_deterministic_intents(self) -> None:
        d_time = classify_intent("what is the current time and date?")
        self.assertEqual(d_time.kind, "deterministic_time")
        d_math = classify_intent("what is 125 * 48 + 25?")
        self.assertEqual(d_math.kind, "deterministic_math")
        self.assertIn("6025", d_math.payload["answer"])
        d_sys = classify_intent("check system diagnostics")
        self.assertEqual(d_sys.kind, "deterministic_sysinfo")
        d_app = classify_intent("open calculator")
        self.assertEqual(d_app.kind, "deterministic_app")
        d_chat = classify_intent("explain the concept of quantum superposition")
        self.assertEqual(d_chat.kind, "chat")

    def test_permission_gate_denies_and_approves_organize(self) -> None:
        tmp = TEMP_DIR / f"perm_gate_{uuid.uuid4().hex[:6]}"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            f = tmp / "sample.txt"
            f.write_text("important file", encoding="utf-8")

            calls = {"n": 0}

            def deny_Script(msgs, cancel_ev):
                calls["n"] += 1
                if calls["n"] == 1:
                    return LLMResponse(
                        text="",
                        model="mock",
                        provider="mock",
                        tool_calls=[{"function": {"name": "file_manager", "arguments": {"operation": "organize_apply", "directory": str(tmp)}}}],
                    )
                return LLMResponse(text="Action declined by user; no files moved.", model="mock", provider="mock")

            orch = Orchestrator(server.backend.tools, _MockInference(deny_Script), server.backend.security)
            orch.set_permission_callback(lambda title, msg, risk: False)
            res = orch.execute_command(f"organize {tmp}", task_id="")
            self.assertTrue(f.exists())
            self.assertFalse((tmp / "Documents" / "sample.txt").exists())

            # Now test approved path
            calls["n"] = 0
            orch.set_permission_callback(lambda title, msg, risk: True)
            res_ok = orch.execute_command(f"organize {tmp}", task_id="")
            self.assertTrue(res_ok.success, res_ok.error)
            self.assertTrue((tmp / "Documents" / "sample.txt").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_recovery_engine_file_lock_and_retry_cap(self) -> None:
        rec = RecoveryEngine(server.backend.inference)
        ok, tool, upd, note = rec.attempt_recovery(
            "step1", "office_suite", {"filename": "report.docx"}, "PermissionError: being used by another process"
        )
        self.assertTrue(ok)
        self.assertEqual(tool, "office_suite")
        self.assertEqual(upd["filename"], "report_v2.docx")
        rec.attempt_recovery("step1", "office_suite", upd, "PermissionError: being used by another process")
        ok3, _, _, note3 = rec.attempt_recovery("step1", "office_suite", upd, "PermissionError")
        self.assertFalse(ok3)
        self.assertIn("max retries", note3.lower())

    def test_flask_rest_api_endpoints_and_storage_cleanup(self) -> None:
        for ep in ("/api/status", "/api/diagnostics", "/api/storage", "/api/voice/status", "/api/packs", "/api/models", "/api/audit", "/api/workflows", "/api/memory"):
            r = self.client.get(ep)
            self.assertEqual(r.status_code, 200, f"{ep} failed: {r.data}")

        # Storage dry-run on temporary test artifact
        stale = TEMP_DIR / f"dryrun_probe_{uuid.uuid4().hex[:4]}.tmp"
        stale.write_text("temp probe", encoding="utf-8")
        try:
            r_dry = self.client.post("/api/storage/cleanup", json={"dry_run": True, "targets": ["temp"]})
            self.assertEqual(r_dry.status_code, 200)
            self.assertGreaterEqual(r_dry.get_json().get("files_affected", 0), 1)
            self.assertTrue(stale.exists())
        finally:
            stale.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()

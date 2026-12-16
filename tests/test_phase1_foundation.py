"""Phase 1 Foundation Verification: Modular Parity, Ollama Env/VRAM Scaling, Rollback & Secret Isolation."""
from __future__ import annotations

import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config as cfg_mod
import core.intent as intent_mod
import core.orchestrator as orch_mod
from core.eval_scorecard import run_eval_scorecard
from memory.database import AriaDatabase, db as live_db
from memory.logger import redact_sensitive
from models.inference_manager import InferenceManager
from safety.rollback import revert_rollback_op
from safety.secrets import (
    redact_secrets,
    register_secrets_from_db,
    unregister_runtime_secret,
)
from safety.security import Sandbox, SecurityEngine
from tools.office_suite import OfficeSuiteTool
from tools.registry import ToolRegistry


class TestPhase1Foundation(unittest.TestCase):
    def test_modular_intent_and_orchestrator_backward_compat(self) -> None:
        for sym in (
            "safe_eval_math",
            "normalize_informal_command",
            "classify_intent",
            "detect_domain_ambiguity",
            "detect_document_request",
            "classify_deliverables",
            "detect_canvas_request",
            "build_task_contract",
            "_extract_subject_from_turn",
        ):
            self.assertTrue(hasattr(intent_mod, sym), f"Missing core.intent.{sym}")

        self.assertIs(orch_mod.Orchestrator._extract_attachment_bundle, orch_mod.Orchestrator._extract_attachment_bundle)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            fake_db = AriaDatabase(Path(td) / "test.db")
            cid = "conv-mod-test"
            fake_db.create_conversation(title="Test", conv_id=cid)
            fake_db.add_message("user", "Explain Laplace transforms", conversation_id=cid)
            fake_db.add_message("assistant", "The Laplace transform converts time-domain functions to s-domain.", conversation_id=cid)
            orch = orch_mod.Orchestrator(ToolRegistry(), object(), SecurityEngine())
            contract = intent_mod.build_task_contract("compare it with Fourier transform")
            with patch.object(orch_mod, "db", fake_db):
                raw_bundle = orch_mod.db.get_context_bundle(
                    "compare it with Fourier transform",
                    conversation_id=cid,
                )
                iso_bundle, scoped_hist, _refs = orch._isolate_context_for_contract(
                    "compare it with Fourier transform",
                    contract,
                    raw_bundle,
                )
                self.assertTrue(scoped_hist, "Expected modularized orchestrator to resolve scoped conversation history")
                self.assertIn("Laplace", str(scoped_hist))
                fake_ctx = orch_mod._ExecutionContext(
                    task_id="t-mod",
                    conversation_id=cid,
                    cancel_event=threading.Event(),
                    pause_event=threading.Event(),
                )
                steps = [
                    {"tool_name": "file_manager", "params": {"action": "create_file", "filename": "a.txt"}, "success": True},
                    {"tool_name": "file_manager", "params": {"action": "create_file", "filename": "b.txt"}, "success": True},
                ]
                orch._maybe_learn_procedural_routine("create two sample project notes cleanly", fake_ctx, steps, True)
                saved_routines = fake_db.list_workflows()
            self.assertTrue(len(saved_routines) >= 1, "Expected modularized orchestrator_context to write to patched orch_mod.db")

    def test_strict_ollama_env_validation_and_vram_ctx_scaling(self) -> None:
        bad_env = {
            "OLLAMA_FLASH_ATTENTION": "maybe",
            "OLLAMA_KV_CACHE_TYPE": "q3_invalid",
            "OLLAMA_NUM_PARALLEL": "8",
            "OLLAMA_MAX_LOADED_MODELS": "3",
            "OLLAMA_NO_CLOUD": "0",
        }
        report = cfg_mod.validate_ollama_runtime_env(bad_env, apply=True)
        self.assertFalse(report["valid"])
        self.assertTrue(report["kv_cache_optimized"])
        self.assertEqual(bad_env["OLLAMA_FLASH_ATTENTION"], "1")
        self.assertEqual(bad_env["OLLAMA_KV_CACHE_TYPE"], "q8_0")
        self.assertEqual(bad_env["OLLAMA_NUM_PARALLEL"], "1")
        self.assertEqual(bad_env["OLLAMA_MAX_LOADED_MODELS"], "1")
        self.assertEqual(bad_env["OLLAMA_NO_CLOUD"], "1")
        self.assertGreaterEqual(len(report["warnings"]), 4)

        im = InferenceManager()
        try:
            im._profile_name = "balanced"
            im._auto_adapt = True
            im._active_model_in_session = ""
            im._session_ctx = None
            clean_6g = {
                "ram_free_gb": 7.5,
                "on_battery": False,
                "gpu": {"available": True, "vram_free_mb": 5600, "vram_total_mb": 6144},
            }
            with patch("models.inference_manager.hardware_monitor.get_live_metrics", return_value=clean_6g):
                prof, cfg, _ = im.get_profile_config()
            self.assertEqual(prof, "balanced")
            self.assertEqual(cfg["num_ctx"], 8192)

            im._session_ctx = None
            tight_vram = {
                "ram_free_gb": 5.5,
                "on_battery": False,
                "gpu": {"available": True, "vram_free_mb": 1900, "vram_total_mb": 6144},
            }
            with (
                patch("models.inference_manager.hardware_monitor.get_live_metrics", return_value=tight_vram),
                patch.object(im, "is_online", return_value=False),
            ):
                _prof2, cfg2, _ = im.get_profile_config()
            self.assertEqual(cfg2["num_ctx"], 2048)
        finally:
            im.shutdown()

    def test_rollback_journal_office_overwrite_and_revert(self) -> None:
        sb = Sandbox()
        office = OfficeSuiteTool(sb)
        target_name = f"phase1_rollback_test_{uuid.uuid4().hex[:8]}.docx"
        target_path = cfg_mod.DOCUMENTS_DIR / target_name
        created_backup: Path | None = None
        op_id = ""
        try:
            res1 = office.execute({
                "action": "create_docx",
                "filename": str(target_path),
                "title": "Original Document Version One",
                "content": (
                    "## Section One\n"
                    "This baseline engineering report documents the initial power distribution parameters, "
                    "thermal dissipation limits, and microcontroller firmware initialization sequence across all subsystems. "
                    "Original baseline marker alpha_marker_v1 is recorded for deterministic rollback verification."
                ),
            })
            self.assertTrue(res1.success, res1.error)
            orig_bytes = target_path.read_bytes()

            res2 = office.execute({
                "action": "create_docx",
                "filename": str(target_path),
                "title": "Overwritten Document Version Two",
                "content": (
                    "## Section Two\n"
                    "This updated specification completely replaces the earlier thermal and firmware sections "
                    "with revised voltage regulator tolerances and updated hardware watchdog timer intervals. "
                    "Replacement marker beta_marker_v2 confirms disk overwrite occurred cleanly."
                ),
            })
            self.assertTrue(res2.success, res2.error)
            self.assertNotEqual(target_path.read_bytes(), orig_bytes)

            ops = live_db.list_file_ops(limit=15)
            match_op = next(
                (
                    o for o in ops
                    if Path(o.get("source_path") or "").name == target_name
                    and o.get("op_type") == "overwrite"
                    and o.get("reversible")
                ),
                None,
            )
            self.assertIsNotNone(match_op, "Expected reversible pre-overwrite snapshot in undo_journal")
            op_id = match_op["id"]
            created_backup = Path(match_op["backup_path"])
            self.assertTrue(created_backup.exists())
            self.assertEqual(created_backup.parent.resolve(), cfg_mod.ROLLBACK_DIR.resolve())

            ok, msg = revert_rollback_op(match_op)
            self.assertTrue(ok, msg)
            self.assertEqual(target_path.read_bytes(), orig_bytes)
        finally:
            target_path.unlink(missing_ok=True)
            if created_backup is not None:
                created_backup.unlink(missing_ok=True)
            if op_id:
                try:
                    with live_db._lock, live_db._connect() as conn:
                        conn.execute("DELETE FROM undo_journal WHERE id = ?", (op_id,))
                except Exception:
                    pass

    def test_secret_isolation_redaction_and_local_eval_scorecard(self) -> None:
        raw_secret = "aria_dpapi_secret_XYZ_991188"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            sec_db = AriaDatabase(Path(td) / "sec.db")
            sec_db.set_secret("pairing_token", raw_secret)
            with sec_db._connect() as conn:
                row = conn.execute("SELECT ciphertext FROM secrets WHERE key = 'pairing_token'").fetchone()
            self.assertIsNotNone(row)
            self.assertNotIn(raw_secret, row["ciphertext"])

            try:
                loaded_n = register_secrets_from_db(sec_db)
                self.assertGreaterEqual(loaded_n, 1)
                sample = f"Sending Authorization: Bearer topsecret_jwt token={raw_secret} key=sk-abcdef1234567890"
                cleaned_prompt = redact_secrets(sample)
                cleaned_log = redact_sensitive(sample)
                for cleaned in (cleaned_prompt, cleaned_log):
                    self.assertNotIn(raw_secret, cleaned)
                    self.assertNotIn("topsecret_jwt", cleaned)
                    self.assertNotIn("sk-abcdef1234567890", cleaned)
            finally:
                unregister_runtime_secret(raw_secret)

        card = run_eval_scorecard(live=False)
        self.assertEqual(card["total_tasks"], 14)
        self.assertEqual(card["passed_tasks"], 14, f"Scorecard failures: {[t for t in card['tasks'] if not t['passed']]}")


if __name__ == "__main__":
    unittest.main()

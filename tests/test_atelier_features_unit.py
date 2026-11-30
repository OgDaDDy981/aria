"""Focused unit & Flask API tests for ARIA Atelier features (Step 5)."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.contracts import ResponseMode
from core.intent import build_task_contract
from memory.database import AriaDatabase


class AtelierDatabaseAndApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="aria_atelier_test_"))
        self.db_path = self._tmp / "test_aria.db"
        self.db = AriaDatabase(db_path=self.db_path)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_project_bookmark_draft_and_non_destructive_branching(self) -> None:
        proj = self.db.create_project("EE Signals", description="Fourier & Laplace", context_note="Use angular frequency omega")
        c1 = self.db.create_conversation("Signal Notes", project_id=proj["id"])
        m1 = self.db.add_message("user", "Explain Fourier series", conversation_id=c1["id"])
        m2 = self.db.add_message("assistant", "Periodic wave sum", conversation_id=c1["id"])
        m3 = self.db.add_message("user", "Now compare Laplace", conversation_id=c1["id"])
        self.db.update_conversation(c1["id"], pinned=True, draft_text="unfinished followup question", bump_activity=False)

        got = self.db.get_conversation(c1["id"])
        self.assertTrue(got["pinned"])
        self.assertEqual(got["draft_text"], "unfinished followup question")
        self.assertEqual(got["project_id"], proj["id"])

        branched = self.db.branch_conversation(c1["id"], before_message_id=m3)
        self.assertIsNotNone(branched)
        self.assertEqual(branched["parent_conv_id"], c1["id"])
        self.assertEqual(len(branched["messages"]), 2)
        self.assertEqual(len(self.db.get_conversation(c1["id"])["messages"]), 3)

        bm = self.db.add_bookmark(
            "Fourier Summary",
            "Sum of harmonics",
            kind="answer",
            conversation_id=c1["id"],
            message_id=m2,
            project_id=proj["id"],
        )
        bms = self.db.list_bookmarks(query="Fourier")
        self.assertEqual(len(bms), 1)
        self.assertEqual(bms[0]["id"], bm["id"])

    def test_vault_fts5_todo_and_undo_journal_roundtrip(self) -> None:
        notes_dir = self._tmp / "notes"
        notes_dir.mkdir()
        vf = self.db.register_vault_folder(str(notes_dir), label="Study Notes")
        doc_path = notes_dir / "thermodynamics.md"
        doc_path.write_text("Carnot efficiency depends strictly on reservoir temperatures T_h and T_c.", encoding="utf-8")
        self.db.upsert_vault_doc(vf["id"], str(doc_path), doc_path.name, 1, 100.0, doc_path.read_text(encoding="utf-8"))
        total = self.db.finalize_vault_folder_index(vf["id"])
        self.assertEqual(total, 1)

        hits = self.db.search_vault_fts("Carnot efficiency")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["file_name"], "thermodynamics.md")

        todo = self.db.add_todo("Review Gibbs phenomenon proof")
        self.assertTrue(self.db.toggle_todo(todo["id"], True))
        self.assertTrue(self.db.list_todos()[0]["completed"])

        op_id = self.db.log_file_op("move", "a.txt", "b.txt", reversible=True, detail="Moved a.txt -> b.txt")
        self.assertEqual(len(self.db.list_file_ops()), 1)
        self.assertTrue(self.db.mark_file_op_undone(op_id))
        self.assertTrue(self.db.get_file_op(op_id)["undone"])

    def test_requested_response_modes_adjust_contract_cleanly(self) -> None:
        quick_c = build_task_contract("What is photosynthesis?", requested_mode="quick")
        self.assertEqual(quick_c.response_mode, ResponseMode.SHORT_ANSWER)
        self.assertTrue(quick_c.constraints.get("concise_quick_mode"))

        exp_c = build_task_contract("hello", requested_mode="explain")
        self.assertEqual(exp_c.response_mode, ResponseMode.DETAILED_EXPLANATION)

    def test_flask_atelier_endpoints_isolated(self) -> None:
        import server
        notes_dir = self._tmp / "study"
        notes_dir.mkdir()
        sample_md = notes_dir / "notes.md"
        sample_md.write_text("# Circuits\nKirchhoff current law holds at every node.", encoding="utf-8")

        with patch.object(server, "db", self.db), patch.object(server.backend.security.sandbox, "validate_path", return_value=(True, "")):
            client = server.app.test_client()
            rp = client.post("/api/projects", json={"name": "Circuits", "description": "KCL/KVL", "context_note": "SI units"})
            self.assertEqual(rp.status_code, 200)
            pid = rp.get_json()["project"]["id"]

            rc = client.post("/api/conversations", json={"title": "KCL Thread", "project_id": pid})
            cid = rc.get_json()["conversation"]["id"]
            self.db.add_message("user", "What is KCL?", conversation_id=cid)
            m2 = self.db.add_message("assistant", "Sum of currents is zero.", conversation_id=cid)
            m3 = self.db.add_message("user", "Wrong follow-up", conversation_id=cid)

            rm = client.patch(f"/api/conversations/{cid}", json={"pinned": True, "draft_text": "draft note"})
            self.assertTrue(rm.get_json()["conversation"]["pinned"])

            rb = client.post(f"/api/conversations/{cid}/branch", json={"message_id": m3})
            self.assertTrue(rb.get_json()["success"])
            self.assertEqual(len(rb.get_json()["conversation"]["messages"]), 2)

            rk = client.post("/api/bookmarks", json={"title": "KCL Note", "content": "Sum=0", "conversation_id": cid, "message_id": m2})
            self.assertTrue(rk.get_json()["success"])

            rv = client.post("/api/vault/folders", json={"folder_path": str(notes_dir), "label": "Study"})
            self.assertEqual(rv.status_code, 200)
            self.assertGreaterEqual(rv.get_json()["stats"]["indexed_files"], 1)

            rs = client.get("/api/vault/search?q=Kirchhoff")
            self.assertEqual(len(rs.get_json()["results"]), 1)

            rsave = client.post("/api/artifacts/save_text", json={"path": str(sample_md), "content": "# Updated\nKCL + KVL."})
            self.assertEqual(rsave.status_code, 200)
            ops = client.get("/api/undo").get_json()["operations"]
            self.assertGreaterEqual(len(ops), 1)
            rrev = client.post(f"/api/undo/{ops[0]['id']}/revert")
            self.assertEqual(rrev.status_code, 200)
            self.assertIn("Kirchhoff current law", sample_md.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

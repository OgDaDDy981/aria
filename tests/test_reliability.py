"""
ARIA — Comprehensive Reliability & Regression Test Suite
Validates:
  - Problem A: /api/stream_logs SSE endpoint contract
  - Problem B: Task execution and complete final assistant response delivery
  - Problem C: Fast status polling and reconnecting recovery
  - Problem D: Guaranteed terminal state and user-facing completion message
  - Tests 1-8 from Phase 8 Verification
"""

import unittest
import json
import time
import threading
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from server import app, backend
from core.task_manager import task_manager, TaskState
from config import DOCUMENTS_DIR


class TestAriaReliability(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.client = app.test_client()

    def test_01_problem_a_stream_logs_endpoint(self):
        """Problem A: /api/stream_logs endpoint must exist, return 200 and text/event-stream."""
        resp = self.client.get("/api/stream_logs")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
        print("[TEST 1] SUCCESS: Verified /api/stream_logs endpoint is registered and streaming")

    def test_02_problem_c_fast_status_endpoint(self):
        """Problem C: /api/status must respond in under 500ms without blocking on Ollama."""
        t0 = time.time()
        resp = self.client.get("/api/status")
        duration = time.time() - t0
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("current_model", data)
        self.assertIn("ollama_online", data)
        self.assertLess(duration, 0.5, f"/api/status took too long: {duration:.3f}s")
        print(f"[TEST 2] SUCCESS: Verified /api/status returned in {duration*1000:.1f}ms (Ollama online: {data['ollama_online']})")

    def test_03_test_1_basic_conversation(self):
        """Test 1: Basic conversation command returns proper assistant response."""
        resp = self.client.post("/api/chat", json={"command": "Hello ARIA, how are you?"})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data.get("success"))
        self.assertEqual(data.get("type"), "chat")
        self.assertIn("response", data)
        self.assertGreater(len(data["response"]), 5)
        print(f"[TEST 3] SUCCESS: Basic conversation reply: {data['response'][:80]}...")

    def test_04_test_2_local_model_verification(self):
        """Test 2: ARIA accurately reports the active local model in use."""
        resp = self.client.post("/api/chat", json={"command": "Which local AI model are you currently using?"})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data.get("success"))
        reply = data.get("response", "")
        # Should mention active model (e.g. llava or ollama)
        active_prov, active_model = backend.router.get_preferred_info()
        base_model = active_model.split(":")[0].lower()
        self.assertTrue(
            base_model in reply.lower() or "ollama" in reply.lower(),
            f"Expected model '{base_model}' or 'Ollama' in reply, got: {reply}"
        )
        print(f"[TEST 4] SUCCESS: Local model report: {reply[:100]}...")

    def test_05_test_3_application_launch(self):
        """Test 3: Application launch (File Explorer)."""
        resp = self.client.post("/api/chat", json={"command": "Open File Explorer."})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data.get("success"))
        task_id = data.get("task_id")
        self.assertIsNotNone(task_id)

        # Wait for task completion (up to 30s)
        task = task_manager.get_task(task_id)
        for _ in range(60):
            if task.state in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED):
                break
            time.sleep(0.5)

        self.assertEqual(task.state, TaskState.COMPLETED)
        self.assertGreater(len(task.events), 2)
        print(f"[TEST 5] SUCCESS: Application launch executed and confirmed. State: {task.state}")

    def test_06_test_6_error_handling(self):
        """Test 6: Graceful error reporting when operation fails."""
        # Intentionally non-existent tool or bad command
        task = task_manager.create_task("NonExistentSpecialActionXYZ")
        task.emit_event("tool_failed", {"tool": "unknown", "error": "Invalid command"}, new_state=TaskState.FAILED)
        task.emit_event("complete", {"success": False, "error": "Action could not be executed"})
        
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertTrue(any(e.get("type") == "tool_failed" for e in task.events))
        print("[TEST 6] SUCCESS: Error handling properly logged failure state without hanging")

    def test_07_test_7_cancellation(self):
        """Test 7: Responsive cancellation transitions task to CANCELLED."""
        task = task_manager.create_task("Long running simulation")
        task.state = TaskState.RUNNING
        
        # Trigger cancel
        cancelled = task_manager.cancel_active_task("User pressed abort")
        self.assertTrue(cancelled)
        self.assertEqual(task.state, TaskState.CANCELLED)
        self.assertTrue(task.cancel_event.is_set())
        print("[TEST 7] SUCCESS: Cancel event set and task marked CANCELLED")

    def test_08_test_5_word_automation_and_streaming(self):
        """
        Test 5 & 8: Word Automation Workflow with SSE event stream verification.
        Ensures final_answer is delivered and user-facing response is never missing.
        """
        command = "Open Microsoft Word, create a blank document, generate detailed operating systems notes and save them as Operating_Systems_Notes.docx."
        resp = self.client.post("/api/chat", json={"command": command})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data.get("success"))
        task_id = data.get("task_id")

        task = task_manager.get_task(task_id)
        self.assertIsNotNone(task)

        # Stream events from /api/task_stream/<task_id>
        events_received = []
        stream_closed = threading.Event()

        def listen_stream():
            stream_resp = self.client.get(f"/api/task_stream/{task_id}")
            for line in stream_resp.response:
                line_str = line.decode("utf-8") if isinstance(line, bytes) else str(line)
                for part in line_str.split("\n\n"):
                    if part.startswith("data: "):
                        try:
                            evt = json.loads(part[6:])
                            events_received.append(evt)
                        except Exception:
                            pass
            stream_closed.set()

        t = threading.Thread(target=listen_stream, daemon=True)
        t.start()

        # Wait for task completion (up to 120s for local Ollama)
        for _ in range(600):
            if task.state in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED):
                break
            time.sleep(0.2)

        self.assertEqual(task.state, TaskState.COMPLETED, f"Task did not complete: {task.error}")
        self.assertTrue(task.final_output, "Task must have a non-empty final_output")
        
        # Verify Word document exists
        target_file = DOCUMENTS_DIR / "Operating_Systems_Notes.docx"
        self.assertTrue(target_file.exists(), f"Target file was not found: {target_file}")

        # Verify event stream received final_answer and complete
        event_types = [e.get("type") for e in events_received]
        self.assertIn("final_answer", event_types, "Event stream must deliver 'final_answer' event")
        self.assertTrue("complete" in event_types or "task_completed" in event_types)

        final_answers = [e.get("content") for e in events_received if e.get("type") == "final_answer"]
        self.assertTrue(any("Word Document Created" in fa or "Operating Systems" in fa for fa in final_answers))

        print(f"[TEST 8] SUCCESS: Word workflow completed with {len(events_received)} SSE events received. Final answer delivered!")

    def test_09_test_4_content_generation(self):
        """Test 4: Content generation via local Ollama."""
        resp = self.client.post("/api/chat", json={"command": "Generate detailed notes on operating systems."})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data.get("success"))

        if data.get("type") == "chat":
            self.assertGreater(len(data.get("response", "")), 50)
            print(f"[TEST 4 (CONTENT)] SUCCESS: Direct content generated ({len(data['response'])} chars)")
        elif data.get("type") == "stream":
            task_id = data.get("task_id")
            task = task_manager.get_task(task_id)
            for _ in range(120):
                if task.state in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED):
                    break
                time.sleep(0.5)
            self.assertEqual(task.state, TaskState.COMPLETED)
            self.assertTrue(bool(task.final_output))
            print(f"[TEST 4 (CONTENT)] SUCCESS: Agentic content task completed ({len(task.final_output)} chars)")


if __name__ == "__main__":
    unittest.main()

"""
Regression Test Suite — ARIA Document Generation Pipeline
Validates:
  - Test A: Short document ("Create a Word document explaining what an operating system is, with examples.")
  - Test B: Long educational notes ("Generate comprehensive quantum physics notes with headings, explanations, definitions, examples and comparison tables. Create a formatted Word document and open it in Microsoft Word.")
  - Test C: Invalid content protection (Direct call to office_suite with content="...")
  - Test D: Empty response protection (Simulate empty content-generator response)
  - Test E: Complete workflow for reproduced failure command ("Open Word and a blank document inside that generate detailed notes for quantum physics.")
"""

import unittest
import os
import re
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from models.router import ModelRouter
from models.base_client import LLMResponse
from core.interpreter import TaskInterpreterPlanner
from core.executor import Executor
from core.feedback import FeedbackLoop
from core.content_validator import ContentValidator
from safety.permissions import PermissionManager
from tools.registry import ToolRegistry
from tools.file_manager import FileManagerTool
from tools.content_generator import ContentGeneratorTool
from tools.app_launcher import AppLauncherTool
from tools.office_suite import OfficeSuiteTool
from tools.code_runner import CodeRunnerTool
from tools.browser_control import BrowserControlTool
from tools.system_info import SystemInfoTool
from tools.vision_control import VisionControlTool
from config import DOCUMENTS_DIR


class TestDocGenerationPipeline(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.permissions = PermissionManager()
        cls.router = ModelRouter()
        cls.brain = TaskInterpreterPlanner(cls.router)
        cls.feedback = FeedbackLoop(cls.router)

        cls.tools = ToolRegistry()
        cls.tools.register("file_manager", FileManagerTool(cls.permissions.sandbox))
        cls.tools.register("content_generator", ContentGeneratorTool(cls.router))
        cls.tools.register("app_launcher", AppLauncherTool())
        cls.tools.register("office_suite", OfficeSuiteTool(cls.permissions.sandbox))
        cls.tools.register("code_runner", CodeRunnerTool(cls.permissions.sandbox))
        cls.tools.register("browser_control", BrowserControlTool())
        cls.tools.register("system_info", SystemInfoTool())
        cls.tools.register("vision_control", VisionControlTool(router=cls.router))

    def setUp(self):
        import subprocess
        subprocess.run(["powershell", "-Command", "Stop-Process -Name WINWORD -Force -ErrorAction SilentlyContinue"], capture_output=True)
        self.executor = Executor(self.tools, self.permissions, self.feedback)
        self.executor.set_hitl_callbacks(
            ask_permission=lambda t, m: True,
            ask_input=lambda t, m: "Confirmed",
            show_info=lambda t, m: None
        )

    def tearDown(self):
        import subprocess
        subprocess.run(["powershell", "-Command", "Stop-Process -Name WINWORD -Force -ErrorAction SilentlyContinue"], capture_output=True)

    def test_c_invalid_content_protection(self):
        """Test C: Directly test office_suite with content='...' -> must reject."""
        office_tool = self.tools.get_tool("office_suite")
        res = office_tool.execute({
            "doc_type": "docx",
            "filename": "Test_Invalid_Ellipsis.docx",
            "title": "Quantum Physics Notes",
            "content": "...",
            "open_app": False
        })
        self.assertFalse(res.success, "office_suite should have rejected content='...'")
        self.assertIn("rejected", res.error.lower())
        self.assertEqual(res.data.get("validation_status"), "REJECTED")

        # Verify no file was created on disk
        target_path = DOCUMENTS_DIR / "Test_Invalid_Ellipsis.docx"
        self.assertFalse(target_path.exists(), "File should not exist on disk after rejection")

    def test_d_empty_response_protection(self):
        """Test D: Simulate an empty content-generator response -> must stop and report failure."""
        from unittest.mock import MagicMock
        mock_router = MagicMock()
        mock_router.generate.return_value = LLMResponse(
            text="", model="llava", provider="ollama", success=True
        )
        mock_cg = ContentGeneratorTool(mock_router)
        res = mock_cg.execute({
            "topic": "quantum physics",
            "style": "notes",
            "length": "long"
        })
        self.assertFalse(res.success, "content_generator should fail on empty LLM response")
        self.assertIn("validation", res.error.lower())
        self.assertFalse(res.data.get("validation", {}).get("is_valid", False))

    def test_a_short_document(self):
        """
        Test A: Short document
        Command: 'Create a Word document explaining what an operating system is, with examples.'
        """
        target_file = DOCUMENTS_DIR / "Operating_System_Notes.docx"
        if target_file.exists():
            target_file.unlink()

        command = "Create a Word document explaining what an operating system is, with examples."
        events = []
        result = self.executor.execute_react_loop(command, self.brain, event_callback=lambda e: events.append(e))

        self.assertTrue(result.success, f"Test A execution failed: {result.error}")
        self.assertTrue(target_file.exists(), f"Target file was not created: {target_file}")

        # Post-inspect DOCX via python-docx
        import docx
        doc = docx.Document(str(target_file))
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        full_text = " ".join(paragraphs)
        words = len(full_text.split())

        self.assertGreaterEqual(words, 80, f"Document word count too low: {words} words")
        self.assertTrue(any("operating system" in p.lower() for p in paragraphs), "Topic missing from document")
        self.assertNotIn("...", full_text, "Literal ellipsis found in document body")
        self.assertIn("operating_system_notes.docx", result.summary.lower())

    def test_e_reproduced_failure_workflow(self):
        """
        Test E & Reproduced Failure Fix:
        Command: 'Open Word and a blank document inside that generate detailed notes for quantum physics.'
        """
        target_file = DOCUMENTS_DIR / "Quantum_Physics_Notes.docx"
        if target_file.exists():
            target_file.unlink()

        command = "Open Word and a blank document inside that generate detailed notes for quantum physics."
        events = []
        result = self.executor.execute_react_loop(command, self.brain, event_callback=lambda e: events.append(e))

        self.assertTrue(result.success, f"Test E execution failed: {result.error}")
        self.assertTrue(target_file.exists(), f"Target file was not created: {target_file}")

        import docx
        doc = docx.Document(str(target_file))
        body_paras = [p.text.strip() for p in doc.paragraphs[3:] if p.text.strip()]
        full_body = " ".join(body_paras)
        word_count = len(full_body.split())

        # Must not be a 10-word stub with ellipsis
        self.assertGreaterEqual(word_count, 150, f"Document body word count ({word_count}) is far too low for detailed notes")
        self.assertNotIn("...", full_body, "Literal ellipsis placeholder found in body")
        self.assertTrue(any("quantum" in p.lower() for p in body_paras), "Content does not discuss quantum physics")

        # Verify structured final answer
        self.assertIn("Quantum_Physics_Notes.docx", result.final_output)
        self.assertIn("Content Verification", result.final_output)

    def test_b_long_educational_notes(self):
        """
        Test B: Long educational notes
        Command: 'Generate comprehensive quantum physics notes with headings, explanations, definitions, examples and comparison tables. Create a formatted Word document and open it in Microsoft Word.'
        """
        target_file = DOCUMENTS_DIR / "Quantum_Physics_Notes.docx"
        if target_file.exists():
            target_file.unlink()

        command = "Generate comprehensive quantum physics notes with headings, explanations, definitions, examples and comparison tables. Create a formatted Word document and open it in Microsoft Word."
        events = []
        result = self.executor.execute_react_loop(command, self.brain, event_callback=lambda e: events.append(e))

        self.assertTrue(result.success, f"Test B execution failed: {result.error}")
        self.assertTrue(target_file.exists(), f"Target file was not created: {target_file}")

        import docx
        doc = docx.Document(str(target_file))
        body_paras = [p.text.strip() for p in doc.paragraphs[3:] if p.text.strip()]
        full_body = " ".join(body_paras)
        word_count = len(full_body.split())

        self.assertGreaterEqual(word_count, 200, f"Document word count ({word_count}) is too low for comprehensive notes")
        self.assertGreaterEqual(len(doc.paragraphs), 6, "Insufficient paragraph structure")
        self.assertNotIn("...", full_body, "Placeholder ellipsis found in notes")


if __name__ == "__main__":
    unittest.main()

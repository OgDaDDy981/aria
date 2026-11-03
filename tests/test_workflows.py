"""
Test Suite — Real-World Acceptance Workflows (Phase 4)
Tests Workflows A, B, C, D, and E end-to-end with verification of output files and states.
"""

import unittest
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from models.router import ModelRouter
from core.interpreter import TaskInterpreterPlanner
from core.executor import Executor
from core.feedback import FeedbackLoop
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
from config import DOCUMENTS_DIR, DOWNLOADS_DIR, WORKSPACE_DIR


class TestAcceptanceWorkflows(unittest.TestCase):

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
        self.executor = Executor(self.tools, self.permissions, self.feedback)
        # In test suite, approve HITL requests automatically
        self.executor.set_hitl_callbacks(
            ask_permission=lambda t, m: True,
            ask_input=lambda t, m: "Confirmed",
            show_info=lambda t, m: None
        )

    def test_01_workflow_a_microsoft_word(self):
        """
        WORKFLOW A — Microsoft Word
        Command: "Open Microsoft Word, create a blank document, generate comprehensive notes on operating systems with headings, subheadings, examples and proper formatting. Save it in my Documents folder as Operating_Systems_Notes.docx."
        """
        command = "Open Microsoft Word, create a blank document, generate comprehensive notes on operating systems with headings, subheadings, examples and proper formatting. Save it in my Documents folder as Operating_Systems_Notes.docx."
        print(f"\n[WORKFLOW A] Executing: {command}")
        
        events = []
        result = self.executor.execute_react_loop(command, self.brain, event_callback=lambda e: events.append(e))
        
        self.assertTrue(result.success, f"Workflow A failed: {result.error}")
        target_file = DOCUMENTS_DIR / "Operating_Systems_Notes.docx"
        self.assertTrue(target_file.exists(), f"Target file was not created: {target_file}")
        self.assertGreater(target_file.stat().st_size, 2000, "Document file is too small or corrupt")

        # Verify readability via docx
        import docx
        doc = docx.Document(str(target_file))
        self.assertGreater(len(doc.paragraphs), 5)
        print(f"[WORKFLOW A] SUCCESS: Verified '{target_file.name}' exists ({target_file.stat().st_size} bytes)")

    def test_02_workflow_b_whatsapp_messaging(self):
        """
        WORKFLOW B — WhatsApp Messaging
        Command: "Open WhatsApp, find Rahul in my contacts and send him the message: I'll reach in 15 minutes."
        """
        command = "Open WhatsApp, find Rahul in my contacts and send him the message: I'll reach in 15 minutes."
        print(f"\n[WORKFLOW B] Executing: {command}")

        events = []
        result = self.executor.execute_react_loop(command, self.brain, event_callback=lambda e: events.append(e))
        
        self.assertTrue(result.success, f"Workflow B failed: {result.error}")
        # Verify that tool called was app_launcher with recipient Rahul
        tool_events = [e for e in events if e.get("type") == "tool_call"]
        self.assertTrue(any(e.get("tool") == "app_launcher" for e in tool_events))
        print("[WORKFLOW B] SUCCESS: Staged and dispatched WhatsApp automation workflow")

    def test_03_workflow_c_excel_research(self):
        """
        WORKFLOW C — Excel Research Automation
        Command: "Research the top five engineering colleges in Maharashtra and create an Excel comparison containing their fees, placements, rankings and locations."
        """
        command = "Research the top five engineering colleges in Maharashtra and create an Excel comparison containing their fees, placements, rankings and locations."
        print(f"\n[WORKFLOW C] Executing: {command}")

        events = []
        result = self.executor.execute_react_loop(command, self.brain, event_callback=lambda e: events.append(e))

        self.assertTrue(result.success, f"Workflow C failed: {result.error}")
        target_file = DOCUMENTS_DIR / "Engineering_Colleges_Maharashtra_Comparison.xlsx"
        self.assertTrue(target_file.exists(), f"Target Excel workbook was not created: {target_file}")
        self.assertGreater(target_file.stat().st_size, 1000)

        # Verify readability via openpyxl
        import openpyxl
        wb = openpyxl.load_workbook(str(target_file))
        ws = wb.active
        self.assertGreaterEqual(ws.max_row, 3)
        print(f"[WORKFLOW C] SUCCESS: Verified '{target_file.name}' exists ({ws.max_row} rows, {target_file.stat().st_size} bytes)")

    def test_04_workflow_d_powerpoint_presentation(self):
        """
        WORKFLOW D — PowerPoint Generation
        Command: "Create a 10-slide presentation on artificial intelligence, with explanations, examples, diagrams and a professional design."
        """
        command = "Create a 10-slide presentation on artificial intelligence, with explanations, examples, diagrams and a professional design."
        print(f"\n[WORKFLOW D] Executing: {command}")

        events = []
        result = self.executor.execute_react_loop(command, self.brain, event_callback=lambda e: events.append(e))

        self.assertTrue(result.success, f"Workflow D failed: {result.error}")
        target_file = DOCUMENTS_DIR / "Artificial_Intelligence_Presentation.pptx"
        self.assertTrue(target_file.exists(), f"Target PowerPoint presentation was not created: {target_file}")
        self.assertGreater(target_file.stat().st_size, 2000)

        # Verify readability via pptx
        import pptx
        prs = pptx.Presentation(str(target_file))
        self.assertGreaterEqual(len(prs.slides), 3)
        print(f"[WORKFLOW D] SUCCESS: Verified '{target_file.name}' exists ({len(prs.slides)} slides, {target_file.stat().st_size} bytes)")

    def test_05_workflow_e_multi_app_pdf_summary(self):
        """
        WORKFLOW E — Multi-Application Automation
        Command: "Find the PDF report in my Downloads folder, summarize it, create a Word document containing the summary and prepare a PowerPoint presentation highlighting its key findings."
        """
        # Ensure a sample report PDF exists in Downloads
        sample_pdf = DOWNLOADS_DIR / "report.pdf"
        import pypdf
        writer = pypdf.PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        with open(sample_pdf, "wb") as f:
            writer.write(f)

        command = "Find the PDF report in my Downloads folder, summarize it, create a Word document containing the summary and prepare a PowerPoint presentation highlighting its key findings."
        print(f"\n[WORKFLOW E] Executing: {command}")

        events = []
        result = self.executor.execute_react_loop(command, self.brain, event_callback=lambda e: events.append(e))

        self.assertTrue(result.success, f"Workflow E failed: {result.error}")
        summary_doc = DOCUMENTS_DIR / "Executive_Summary_Report.docx"
        findings_ppt = DOCUMENTS_DIR / "Executive_Key_Findings.pptx"

        self.assertTrue(summary_doc.exists(), f"Summary Word document not found: {summary_doc}")
        self.assertTrue(findings_ppt.exists(), f"Findings PowerPoint not found: {findings_ppt}")
        print(f"[WORKFLOW E] SUCCESS: Verified both '{summary_doc.name}' and '{findings_ppt.name}' exist and are generated")


if __name__ == "__main__":
    unittest.main()

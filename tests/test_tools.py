"""
Test Suite — Tool Ecosystem
Tests File Manager (including PDF extraction), Office Suite (Word, Excel, PowerPoint),
System Info, Browser Control, Code Runner, and App Launcher.
"""

import unittest
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from safety.sandbox import Sandbox
from tools.file_manager import FileManagerTool
from tools.office_suite import OfficeSuiteTool
from tools.system_info import SystemInfoTool
from tools.browser_control import BrowserControlTool
from tools.code_runner import CodeRunnerTool
from tools.app_launcher import AppLauncherTool
from config import WORKSPACE_DIR, DOCUMENTS_DIR, DOWNLOADS_DIR


class TestToolEcosystem(unittest.TestCase):

    def setUp(self):
        self.sandbox = Sandbox()
        self.file_manager = FileManagerTool(self.sandbox)
        self.office = OfficeSuiteTool(self.sandbox)
        self.sys_info = SystemInfoTool()
        self.browser = BrowserControlTool()
        self.code_runner = CodeRunnerTool(self.sandbox)
        self.app_launcher = AppLauncherTool()

    def test_01_file_manager_crud_and_pdf(self):
        """Test file creation, reading, and PDF extraction."""
        # Create text file
        res = self.file_manager.execute({
            "operation": "create",
            "filename": "test_sample.txt",
            "content": "ARIA autonomous file verification content."
        })
        self.assertTrue(res.success)
        test_file = Path(res.data["file_path"])
        self.assertTrue(test_file.exists())

        # Read text file
        read_res = self.file_manager.execute({
            "operation": "read",
            "filename": "test_sample.txt"
        })
        self.assertTrue(read_res.success)
        self.assertIn("autonomous file verification", read_res.output)

        # Create a sample PDF to test native PDF extraction
        try:
            import pypdf
            writer = pypdf.PdfWriter()
            page = writer.add_blank_page(width=612, height=792)
            pdf_path = DOWNLOADS_DIR / "sample_test_report.pdf"
            with open(pdf_path, "wb") as f:
                writer.write(f)

            # Test PDF reader
            pdf_res = self.file_manager.execute({
                "operation": "read_pdf",
                "filename": str(pdf_path)
            })
            self.assertTrue(pdf_res.success)
            self.assertEqual(pdf_res.data["pages"], 1)
        except Exception as e:
            self.fail(f"PDF extraction test failed: {e}")

    def test_02_office_word_generation(self):
        """Test Word document creation with headings, markdown tables, and formatting."""
        content = """# Operating Systems Architecture

An operating system manages computer hardware and software resources.

## Core Subsystems
- Kernel and Process Manager
- Virtual Memory Manager
- File System and I/O Scheduler

## Component Comparison
| Component | Function | Privilege Level |
| Kernel | System resource management | Ring 0 |
| Shell | User interface and command parsing | Ring 3 |
| Drivers | Hardware device translation | Ring 0/1 |

> Operating systems provide the fundamental foundation for modern computing.
"""
        res = self.office.execute({
            "doc_type": "docx",
            "filename": "Test_OS_Notes.docx",
            "title": "Operating Systems Architectural Review",
            "content": content,
            "open_app": False  # Headless for unit test
        })
        self.assertTrue(res.success, f"Word generation failed: {res.error}")
        doc_path = Path(res.data["file_path"])
        self.assertTrue(doc_path.exists())
        self.assertGreater(doc_path.stat().st_size, 1000)

        # Verify readable via python-docx
        import docx
        doc = docx.Document(str(doc_path))
        self.assertGreater(len(doc.paragraphs), 2)
        self.assertEqual(len(doc.tables), 1)

    def test_03_office_excel_markdown_parsing(self):
        """Test Excel spreadsheet creation from Markdown tables with openpyxl styling."""
        table_content = """| College Name | NIRF Rank | Fees (Yearly) | Avg Placement | Location |
| IIT Bombay | 3 | INR 2,25,000 | 21.8 LPA | Mumbai, MH |
| COEP Pune | 49 | INR 1,40,000 | 9.7 LPA | Pune, MH |
| VJTI Mumbai | 71 | INR 85,000 | 10.2 LPA | Mumbai, MH |
| ICT Mumbai | 24 | INR 1,50,000 | 8.5 LPA | Mumbai, MH |
| VNIT Nagpur | 41 | INR 1,60,000 | 11.4 LPA | Nagpur, MH |"""

        res = self.office.execute({
            "doc_type": "xlsx",
            "filename": "Test_Colleges_Comparison.xlsx",
            "title": "Engineering Comparison",
            "content": table_content,
            "open_app": False
        })
        self.assertTrue(res.success, f"Excel generation failed: {res.error}")
        xls_path = Path(res.data["file_path"])
        self.assertTrue(xls_path.exists())
        self.assertGreater(xls_path.stat().st_size, 1000)

        # Verify openpyxl can read it
        import openpyxl
        wb = openpyxl.load_workbook(str(xls_path))
        ws = wb.active
        self.assertEqual(ws.cell(row=1, column=1).value, "College Name")
        self.assertEqual(ws.cell(row=2, column=1).value, "IIT Bombay")

    def test_04_office_powerpoint_presentation(self):
        """Test PowerPoint presentation deck creation."""
        content = """## Introduction to AI
- Historical foundations of computational intelligence
- Turing machines to modern deep learning models

## Neural Networks and Transformers
- Multi-layer perceptrons and backpropagation
- Self-attention mechanisms and transformer architecture

## Industry Impact
- Autonomous driving and robotics
- Healthcare diagnostics and drug discovery"""

        res = self.office.execute({
            "doc_type": "pptx",
            "filename": "Test_AI_Deck.pptx",
            "title": "Artificial Intelligence: State of the Art",
            "content": content,
            "open_app": False
        })
        self.assertTrue(res.success, f"PowerPoint generation failed: {res.error}")
        ppt_path = Path(res.data["file_path"])
        self.assertTrue(ppt_path.exists())
        self.assertGreater(ppt_path.stat().st_size, 1000)

        # Verify pptx can read it
        import pptx
        prs = pptx.Presentation(str(ppt_path))
        self.assertEqual(len(prs.slides), 4)  # 1 title + 3 content slides

    def test_05_system_info_telemetry(self):
        """Test system info tool retrieves CPU, RAM, and GPU stats."""
        res = self.sys_info.execute({"info_type": "all"})
        self.assertTrue(res.success)
        self.assertIn("CPU", res.output)
        self.assertIn("RAM", res.output)
        self.assertIn("Storage", res.output)

    def test_06_browser_search_extract(self):
        """Test DuckDuckGo live web search extraction."""
        res = self.browser.execute({
            "action": "search_extract",
            "query": "Python programming language"
        })
        self.assertTrue(res.success)
        self.assertTrue("Search Results" in res.output or "results" in res.output.lower())

    def test_07_code_runner_execution(self):
        """Test safe Python code execution in sandbox."""
        code = "a = 25\nb = 75\nprint(f'TOTAL: {a + b}')"
        res = self.code_runner.execute({
            "code": code,
            "description": "Addition calculation"
        })
        self.assertTrue(res.success)
        self.assertIn("TOTAL: 100", res.output)

    def test_08_whatsapp_message_staging(self):
        """Test WhatsApp message staging without unconfirmed dispatch."""
        res = self.app_launcher.execute({
            "action": "whatsapp_message",
            "recipient": "Rahul",
            "message": "I'll reach in 15 minutes.",
            "send_now": False
        })
        self.assertTrue(res.success)
        self.assertEqual(res.data["status"], "staged")
        self.assertTrue(res.data["requires_approval"])


if __name__ == "__main__":
    unittest.main()

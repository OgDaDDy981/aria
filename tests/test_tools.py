"""Unit & Integration Tests for ARIA Tools: FileManager, CodeRunner, BrowserControl, DesktopAutomation, SystemInfo, Registry."""
from __future__ import annotations

import http.server
import shutil
import socketserver
import sys
import threading
import unittest
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import TEMP_DIR
from safety.security import Sandbox
from tools.browser_control import BrowserControlTool
from tools.code_runner import CodeRunnerTool
from tools.desktop_automation import DesktopAutomationTool
from tools.file_manager import FileManagerTool
from tools.office_suite import OfficeSuiteTool
from tools.registry import ToolRegistry
from tools.system_info import SystemInfoTool


class TestCoreTools(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TEMP_DIR / f"tools_test_{uuid.uuid4().hex[:6]}"
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.sandbox = Sandbox()
        self.fm = FileManagerTool(self.sandbox)
        self.off = OfficeSuiteTool(self.sandbox)
        self.cr = CodeRunnerTool(self.sandbox)
        self.bc = BrowserControlTool(self.sandbox)
        self.da = DesktopAutomationTool()
        self.si = SystemInfoTool()

    def tearDown(self) -> None:
        try:
            self.bc._close_browser()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_file_manager_crud_duplicates_zip_slip_and_organize(self) -> None:
        a = self.tmp / "alpha.txt"
        b = self.tmp / "alpha_copy.txt"
        py_f = self.tmp / "hello.py"
        pdf_f = self.tmp / "brief.pdf"

        self.assertTrue(self.fm.execute({"operation": "create", "filename": str(a), "content": "identical payload"}).success)
        self.assertTrue(self.fm.execute({"operation": "copy", "filename": str(a), "destination": str(b)}).success)
        self.assertTrue(self.fm.execute({"operation": "create", "filename": str(py_f), "content": "print(1)"}).success)
        self.assertTrue(
            self.off.execute({
                "doc_type": "pdf",
                "filename": str(pdf_f),
                "title": "PDF Extract Unit Check",
                "content": (
                    "# Heading\n\n"
                    "Detailed multi-sentence technical prose verifying local ReportLab PDF rendering and deterministic pypdf "
                    "text extraction in strictly offline mode across more than twenty five substantive words for clean automated "
                    "document integrity and verification compliance checks.\n"
                ),
            }).success
        )

        r_pdf = self.fm.execute({"operation": "read_pdf", "filename": str(pdf_f)})
        self.assertTrue(r_pdf.success)
        self.assertIn("ReportLab", r_pdf.output)

        r_dup = self.fm.execute({"operation": "duplicates", "directory": str(self.tmp)})
        self.assertTrue(r_dup.success)
        self.assertGreaterEqual(len(r_dup.data.get("groups") or []), 1)

        r_prev = self.fm.execute({"operation": "organize_preview", "directory": str(self.tmp)})
        self.assertTrue(r_prev.success)
        self.assertGreaterEqual(r_prev.data.get("count", 0), 4)

        r_app = self.fm.execute({"operation": "organize_apply", "directory": str(self.tmp)})
        self.assertTrue(r_app.success)
        self.assertTrue(r_app.verified)
        self.assertTrue((self.tmp / "Code" / "hello.py").exists())

        evil_zip = self.tmp / "slip.zip"
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../../outside_evil.txt", "blocked")
        r_slip = self.fm.execute({"operation": "archive_extract", "filename": str(evil_zip), "destination": str(self.tmp / "ext")})
        self.assertFalse(r_slip.success)
        self.assertIn("traversal", r_slip.error.lower())

        bundle = self.tmp / "code_archive.zip"
        self.assertTrue(self.fm.execute({"operation": "archive_create", "directory": str(self.tmp / "Code"), "destination": str(bundle)}).success)
        self.assertTrue(self.fm.execute({"operation": "archive_extract", "filename": str(bundle), "destination": str(self.tmp / "unpacked")}).success)
        self.assertTrue((self.tmp / "unpacked" / "hello.py").exists())

    def test_code_runner_c_cpp_python_and_error_capture(self) -> None:
        c_src = (
            "#include <stdio.h>\n"
            "int main(void){ int a,b; if(scanf(\"%d %d\",&a,&b)!=2) return 1; printf(\"%d \", a+b); return 0; }\n"
        )
        r_c = self.cr.execute({
            "language": "c",
            "script_name": str(self.tmp / "add.c"),
            "code": c_src,
            "test_cases": '[{"stdin":"4 9","expected_stdout":"13"}]',
        })
        # Test through ToolRegistry too (ensuring JSON-string coercion works seamlessly)
        reg = ToolRegistry()
        reg.register("code_runner", self.cr)
        r_reg = reg.execute("code_runner", {
            "language": "c",
            "script_name": str(self.tmp / "add2.c"),
            "code": c_src,
            "test_cases": '[{"stdin":"4 9","expected_stdout":"13"}]',
        })
        self.assertTrue(r_reg.success, r_reg.error)
        self.assertTrue(r_c.success, r_c.error)

        r_cpp = self.cr.execute({
            "language": "cpp",
            "script_name": str(self.tmp / "hello.cpp"),
            "code": '#include <iostream>\nint main(){ std::cout << "OK_CPP"; return 0; }',
        })
        self.assertTrue(r_cpp.success, r_cpp.error)

        r_err = self.cr.execute({
            "language": "c",
            "script_name": str(self.tmp / "broken.c"),
            "code": "int main(){ return }",
        })
        self.assertFalse(r_err.success)
        self.assertIn("compilation failed", r_err.error.lower())

    def test_browser_extract_and_playwright_edge_automation(self) -> None:
        html = (
            "<html><head><title>Loopback Fixture</title></head>"
            "<body><label for='item'>Item</label><input id='item' />"
            "<button onclick=\"document.getElementById('res').innerText='Added:' + document.getElementById('item').value\">Add</button>"
            "<div id='res'>empty</div></body></html>"
        ).encode("utf-8")

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html)
            def log_message(self, *args):
                pass

        srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{port}/"
            r_ext = self.bc.execute({"action": "extract_page", "url": url})
            self.assertTrue(r_ext.success, r_ext.error)
            self.assertIn("[UNTRUSTED EXTERNAL DATA START", r_ext.output)

            self.assertTrue(self.bc.execute({"action": "navigate", "url": url, "headless": True}).success)
            self.assertTrue(self.bc.execute({"action": "fill", "locator_type": "label", "name": "Item", "value": "Widget"}).success)
            self.assertTrue(self.bc.execute({"action": "click", "locator_type": "role", "role": "button", "name": "Add"}).success)
            r_state = self.bc.execute({"action": "get_state"})
            self.assertTrue(r_state.success)
            self.assertIn("Added:Widget", r_state.output)
            self.assertTrue(self.bc.execute({"action": "close"}).success)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_system_info_and_desktop_calc_launch_close(self) -> None:
        r_si = self.si.execute({"info_type": "all"})
        self.assertTrue(r_si.success)
        self.assertIn("RAM:", r_si.output)
        self.assertTrue(self.da.execute({"action": "list_windows"}).success)
        r_open = self.da.execute({"action": "open_app", "app_name": "calc"})
        self.assertTrue(r_open.success, r_open.error)
        self.assertTrue(self.da.execute({"action": "close_app", "app_name": "calc"}).success)


if __name__ == "__main__":
    unittest.main()

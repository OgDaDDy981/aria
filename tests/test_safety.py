"""
Test Suite — Safety & Sandboxing
Tests path validation, boundary protection, and permission classification.
"""

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from safety.sandbox import Sandbox
from safety.validator import SafetyValidator, PermissionLevel
from safety.permissions import PermissionManager
from config import WORKSPACE_DIR, DOCUMENTS_DIR, DOWNLOADS_DIR, DESKTOP_DIR


class TestSafetyAndSandboxing(unittest.TestCase):

    def setUp(self):
        self.sandbox = Sandbox()
        self.validator = SafetyValidator(self.sandbox)
        self.permissions = PermissionManager()

    def test_01_allowed_user_folders(self):
        """Verify user directories are authorized."""
        self.assertTrue(self.sandbox.is_allowed(str(WORKSPACE_DIR)))
        self.assertTrue(self.sandbox.is_allowed(str(DOCUMENTS_DIR)))
        self.assertTrue(self.sandbox.is_allowed(str(DOWNLOADS_DIR)))
        self.assertTrue(self.sandbox.is_allowed(str(DESKTOP_DIR)))

    def test_02_system_directories_blocked(self):
        """Verify Windows system roots are strictly blocked."""
        self.assertTrue(self.sandbox.is_blocked(r"C:\Windows"))
        self.assertTrue(self.sandbox.is_blocked(r"C:\Windows\System32\cmd.exe"))
        self.assertTrue(self.sandbox.is_blocked(r"C:\System Volume Information"))
        self.assertTrue(self.sandbox.is_blocked(r"C:\$Recycle.Bin"))

        val, reason = self.sandbox.validate_path(r"C:\Windows\System32\drivers\etc\hosts")
        self.assertFalse(val)
        self.assertIn("BLOCKED", reason)

    def test_03_path_traversal_protection(self):
        """Verify directory traversal escapes are caught and safely redirected."""
        traversal = str(WORKSPACE_DIR / ".." / ".." / ".." / ".." / "Windows" / "win.ini")
        val, reason = self.sandbox.validate_path(traversal)
        self.assertFalse(val)

        safe_path = self.sandbox.resolve_safe_path("../../../../Windows/win.ini")
        # Should be forced into workspace
        self.assertTrue(str(safe_path).startswith(str(WORKSPACE_DIR)))

    def test_04_command_safety(self):
        """Verify dangerous shell commands are blocked and safe commands are allowed."""
        safe_res = self.validator.validate_command("notepad.exe")
        self.assertTrue(safe_res.allowed)
        self.assertEqual(safe_res.permission, PermissionLevel.AUTO)

        blocked_res = self.validator.validate_command("format C: /fs:NTFS")
        self.assertFalse(blocked_res.allowed)
        self.assertEqual(blocked_res.permission, PermissionLevel.BLOCK)

    def test_05_script_risk_analysis(self):
        """Verify risky script operations trigger ASK permission."""
        safe_script = "print('Hello world'); x = 10 + 20"
        res1 = self.validator.validate_script_execution(safe_script)
        self.assertTrue(res1.allowed)

        risky_script = "import os; os.system('shutdown /s /t 0')"
        res2 = self.validator.validate_script_execution(risky_script)
        self.assertEqual(res2.permission, PermissionLevel.ASK)


if __name__ == "__main__":
    unittest.main()

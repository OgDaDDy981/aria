"""Unit tests for ARIA's native Windows one-click desktop app launcher and shortcuts."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import main as aria_main
from installer import create_shortcuts


class TestDesktopAppLauncher(unittest.TestCase):
    def test_icon_path_exists_and_is_multisize_ico(self) -> None:
        ico = aria_main._resolve_icon_path()
        self.assertIsNotNone(ico)
        assert ico is not None
        self.assertTrue(ico.is_file())
        img = aria_main._create_tray_image()
        self.assertEqual(img.mode, "RGBA")
        self.assertGreaterEqual(img.size[0], 16)

    def test_app_user_model_id_matches_shortcut_stamper(self) -> None:
        self.assertEqual(aria_main.APP_USER_MODEL_ID, create_shortcuts.APP_USER_MODEL_ID)

    def test_ensure_windowless_stdio_replaces_only_none_streams(self) -> None:
        real_out = sys.stdout
        with patch.object(sys, "stdout", real_out), patch.object(sys, "stderr", None):
            aria_main._ensure_windowless_stdio()
            self.assertIs(sys.stdout, real_out)
            self.assertIsNotNone(sys.stderr)
            # Writing to the fallback stream must not crash.
            sys.stderr.write("test\n")

    @unittest.skipUnless(os.name == "nt", "Win32 event test")
    def test_activate_event_create_and_signal(self) -> None:
        event_name = f"Local\\ARIA_Test_Activate_{os.getpid()}"
        handle = aria_main._create_activate_event(event_name)
        self.assertIsNotNone(handle)
        try:
            self.assertTrue(aria_main._signal_existing_instance(event_name))
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            kernel32.WaitForSingleObject.restype = ctypes.c_uint32
            self.assertEqual(kernel32.WaitForSingleObject(handle, 500), 0)
        finally:
            aria_main._close_win32_handle(handle)

    @unittest.skipUnless(os.name == "nt", "Windows shortcut test")
    def test_create_and_remove_shortcuts_in_temp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            results = create_shortcuts.install_shortcuts([tmp_dir])
            self.assertEqual(len(results), 1)
            lnk_path, stamped = results[0]
            self.assertTrue(lnk_path.is_file())
            self.assertTrue(stamped)

            import win32com.client
            from win32com.propsys import propsys, pscon

            shell = win32com.client.Dispatch("WScript.Shell")
            sc = shell.CreateShortCut(str(lnk_path))
            self.assertTrue(sc.TargetPath.lower().endswith(("pythonw.exe", "aria.exe")))
            self.assertIn("aria_icon.ico", sc.IconLocation.lower())
            self.assertEqual(Path(sc.WorkingDirectory).resolve(), PROJECT_ROOT.resolve())

            store = propsys.SHGetPropertyStoreFromParsingName(str(lnk_path), None, 0, propsys.IID_IPropertyStore)
            val = store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
            self.assertEqual(val, create_shortcuts.APP_USER_MODEL_ID)

            removed = create_shortcuts.remove_shortcuts([tmp_dir])
            self.assertEqual(removed, [lnk_path])
            self.assertFalse(lnk_path.exists())


if __name__ == "__main__":
    unittest.main()

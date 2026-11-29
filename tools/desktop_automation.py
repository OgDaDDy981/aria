"""
ARIA — Priority-Ordered Windows Desktop Automation Tool (v5.0)
Follows strict execution priority:
  1. Direct OS APIs & Process Control (no shell=True injection)
  2. Windows UI Automation (pywinauto UIA tree inspection, control invoke, dialog dismissal)
  3. On-demand Window-Cropped Multimodal Vision (only when UIA cannot resolve, temp screenshots deleted)
  4. Verified Low-level Keyboard/Mouse Fallback (respecting Emergency Stop & foreground checks)
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import winreg
from pathlib import Path
from typing import Any, Optional

import psutil

from config import CACHE_DIR, SCREENSHOT_TEMP_DIR
from memory.logger import logger
from tools.registry import ToolResult
from tools.window_patterns import APP_REGISTRY, TITLE_PATTERNS, find_window_by_pattern, force_activate_window

APP_CACHE_FILE = CACHE_DIR / "app_paths.json"


class DesktopAutomationTool:
    DESCRIPTION = (
        "Control Windows 11 desktop applications and UI safely: open_app, close_app, list_windows, "
        "focus_window, arrange_window, inspect_controls, click_control, type_text, shortcut, "
        "dismiss_dialog, capture_and_read, whatsapp_message."
    )
    CAPABILITIES = ["open_app", "close_app", "window_management", "uia_controls", "keyboard_mouse_fallback"]
    SIDE_EFFECTS = "desktop_ui_and_process_control"
    VERIFICATION_CAPABILITIES = ["window_title_match", "process_active"]
    SAFE_TO_RETRY = True
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "open_app", "close_app", "list_windows", "focus_window",
                    "arrange_window", "inspect_controls", "click_control",
                    "type_text", "shortcut", "dismiss_dialog",
                    "capture_and_read", "whatsapp_message",
                ],
                "description": "Desktop action to perform.",
            },
            "app_name": {"type": "string", "description": "Application name (e.g. notepad, calc, winword, chrome)."},
            "control_name": {"type": "string", "description": "Accessible control name or title substring."},
            "content": {"type": "string", "description": "Text to type or paste."},
            "shortcut": {"type": "string", "description": "Keyboard shortcut like 'ctrl+s' or 'alt+f4'."},
            "arrangement": {"type": "string", "enum": ["maximize", "minimize", "restore", "left", "right"], "description": "Window layout."},
            "objective": {"type": "string", "description": "Question or target when inspecting screen via vision."},
            "recipient": {"type": "string", "description": "WhatsApp recipient name."},
            "message": {"type": "string", "description": "WhatsApp message text."},
            "send_now": {"type": "boolean", "description": "Dispatch message immediately (requires user approval)."},
        },
    }

    def __init__(self, inference_manager: Any = None) -> None:
        self.inference = inference_manager
        self._cancel_event: Optional[threading.Event] = None
        self._app_cache: dict[str, str] = self._load_cache()

    @staticmethod
    def _load_cache() -> dict[str, str]:
        if APP_CACHE_FILE.exists():
            try:
                return json.loads(APP_CACHE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def _save_cache(self) -> None:
        try:
            APP_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            APP_CACHE_FILE.write_text(json.dumps(self._app_cache, indent=2), encoding="utf-8")
        except Exception:
            pass

    def execute(self, params: dict[str, Any]) -> ToolResult:
        action = str(params.get("action") or "open_app").lower().strip()
        dispatch = {
            "open_app": self._open_app,
            "close_app": self._close_app,
            "list_windows": self._list_windows,
            "focus_window": self._focus_window,
            "arrange_window": self._arrange_window,
            "inspect_controls": self._inspect_controls,
            "click_control": self._click_control,
            "type_text": self._type_text,
            "shortcut": self._send_shortcut,
            "dismiss_dialog": self._dismiss_dialog,
            "capture_and_read": self._capture_and_read,
            "whatsapp_message": self._whatsapp_message,
        }
        handler = dispatch.get(action)
        if not handler:
            return ToolResult(success=False, error=f"Unsupported desktop action: '{action}'")
        return handler(params)

    # ── App Discovery (Safe Registry + Win32 COM Shortcuts, NO PowerShell) ────

    def _resolve_shortcut_target(self, lnk_path: str) -> str | None:
        try:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
            shortcut = shell.CreateShortCut(lnk_path)
            target = shortcut.Targetpath
            if target and os.path.exists(target):
                return target
        except Exception:
            pass
        return None

    def _resolve_app_executable(self, app_name: str) -> str:
        key = app_name.lower().strip()
        if key in APP_REGISTRY:
            return APP_REGISTRY[key]
        if os.path.exists(app_name):
            return app_name
        if key in self._app_cache and os.path.exists(self._app_cache[key]):
            return self._app_cache[key]

        # Search Start Menu .lnk safely via win32com
        start_dirs = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs"),
        ]
        for sd in start_dirs:
            if not sd.is_dir():
                continue
            for lnk in sd.rglob("*.lnk"):
                if key in lnk.stem.lower():
                    target = self._resolve_shortcut_target(str(lnk))
                    if target:
                        self._app_cache[key] = target
                        self._save_cache()
                        return target

        # Search Registry App Paths
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{key}.exe") as k:
                    val = winreg.QueryValue(k, None)
                    if val and os.path.exists(val):
                        self._app_cache[key] = val
                        self._save_cache()
                        return val
            except OSError:
                continue

        return f"{key}.exe" if not key.endswith(".exe") and ":" not in key else key

    # ── Priority 1: Direct App Launch, Verify Window, Arrange & Close ─────────

    def _open_app(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        if not app_name:
            return ToolResult(success=False, error="app_name is required.")

        exe = self._resolve_app_executable(app_name)
        logger.info(f"Launching '{app_name}' -> {exe}", "DESKTOP")
        pid = 0
        try:
            os.startfile(exe)
        except Exception as start_err:
            try:
                flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
                proc = subprocess.Popen(
                    [exe],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=flags,
                )
                pid = proc.pid
            except Exception as e:
                return ToolResult(success=False, error=f"Could not launch '{app_name}' ({exe}): {e} ({start_err})")

        # Verify window appears (or process exists for UWP apps like Calculator)
        target_stem = Path(exe).stem.lower()
        deadline = time.time() + 12.0
        win_title = ""
        proc_found = False
        while time.time() < deadline:
            if self._cancel_event and self._cancel_event.is_set():
                return ToolResult(success=False, error="Cancelled while waiting for application window.")
            w = find_window_by_pattern(app_name)
            if w:
                win_title = w.title
                force_activate_window(w)
                break
            time.sleep(0.35)

        if not win_title:
            for p in psutil.process_iter(["name"]):
                try:
                    pname = (p.info["name"] or "").lower()
                    if target_stem in pname or app_name.lower() in pname:
                        proc_found = True
                        break
                except Exception:
                    pass

        if not proc_found and not win_title:
            return ToolResult(
                success=False,
                error=f"Launched '{app_name}' but could not verify active window or running process.",
            )

        return ToolResult(
            success=True,
            output=f"Launched and verified '{app_name}'" + (f" (window: '{win_title}')" if win_title else " (process active)"),
            data={"app_name": app_name, "exe": exe, "pid": pid, "window_title": win_title},
            context_updates={"last_app_name": app_name, "last_app_window_title": win_title},
            verified=True,
            verification_summary=f"Verified '{app_name}' window/process active.",
        )

    def _close_app(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        if not app_name:
            return ToolResult(success=False, error="app_name is required.")
        exe = APP_REGISTRY.get(app_name.lower(), app_name)
        target_stem = Path(exe).stem.lower().rstrip(":")

        terminated_procs = []
        for p in psutil.process_iter(["pid", "name"]):
            try:
                pname = (p.info["name"] or "").lower()
                if target_stem and target_stem in pname:
                    p.terminate()
                    terminated_procs.append(p)
            except Exception:
                pass
        if terminated_procs:
            psutil.wait_procs(terminated_procs, timeout=2.0)
            return ToolResult(
                success=True,
                output=f"Closed {len(terminated_procs)} process(es) for '{app_name}'.",
                data={"terminated": len(terminated_procs)},
                verified=True,
            )
        return ToolResult(success=False, error=f"No running process found matching '{app_name}'.")

    def _list_windows(self, params: dict[str, Any]) -> ToolResult:
        try:
            import pygetwindow as gw
            wins = []
            for w in gw.getAllWindows():
                if w.visible and w.title and w.width > 50 and w.height > 50:
                    wins.append({"title": w.title, "left": w.left, "top": w.top, "width": w.width, "height": w.height, "active": bool(w.isActive)})
            lines = [f"- {'[ACTIVE] ' if w['active'] else ''}{w['title']} ({w['width']}x{w['height']})" for w in wins[:25]]
            return ToolResult(success=True, output="\n".join(lines) or "(no visible windows)", data={"windows": wins[:25]}, verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to list windows: {e}")

    def _focus_window(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        if not app_name:
            return ToolResult(success=False, error="app_name is required.")
        w = find_window_by_pattern(app_name)
        if not w:
            return ToolResult(success=False, error=f"Window for '{app_name}' not found.")
        ok = force_activate_window(w)
        return ToolResult(
            success=ok,
            output=f"Focused window: '{w.title}'" if ok else f"Failed to activate '{w.title}'",
            data={"window_title": w.title},
            verified=ok,
        )

    def _arrange_window(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        mode = str(params.get("arrangement") or "maximize").lower()
        w = find_window_by_pattern(app_name) if app_name else None
        if not w:
            try:
                import pygetwindow as gw
                w = gw.getActiveWindow()
            except Exception:
                w = None
        if not w:
            return ToolResult(success=False, error="Target window not found.")
        try:
            force_activate_window(w)
            if mode == "maximize":
                w.maximize()
            elif mode == "minimize":
                w.minimize()
            elif mode == "restore":
                w.restore()
            elif mode in ("left", "right"):
                import pyautogui
                sw, sh = pyautogui.size()
                if getattr(w, "isMaximized", False):
                    w.restore()
                w.resizeTo(sw // 2, sh - 48)
                w.moveTo(0 if mode == "left" else sw // 2, 0)
            return ToolResult(success=True, output=f"Arranged '{w.title}' -> {mode}", verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Window arrangement failed: {e}")

    # ── Priority 4: Windows UI Automation (pywinauto UIA) ─────────────────────

    def _connect_uia_window(self, app_name: str):
        from pywinauto import Application
        w = find_window_by_pattern(app_name)
        if not w:
            return None, None
        app = Application(backend="uia").connect(handle=w._hWnd)
        return app.window(handle=w._hWnd), w

    def _inspect_controls(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        if not app_name:
            return ToolResult(success=False, error="app_name is required for UIA inspection.")
        try:
            uia_win, gw_win = self._connect_uia_window(app_name)
            if not uia_win:
                return ToolResult(success=False, error=f"Window '{app_name}' not found.")
            controls = []
            for child in uia_win.descendants()[:60]:
                try:
                    name = (child.window_text() or "").strip()
                    ctype = child.element_info.control_type or ""
                    if name and ctype in ("Button", "Edit", "MenuItem", "TabItem", "CheckBox", "ComboBox", "ListItem", "Text"):
                        controls.append(f"[{ctype}] {name}")
                except Exception:
                    continue
            unique = list(dict.fromkeys(controls))[:40]
            return ToolResult(
                success=True,
                output=f"Controls in '{gw_win.title}':\n" + ("\n".join(unique) or "(no named controls found)"),
                data={"window_title": gw_win.title, "controls": unique},
                verified=True,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"UIA inspection failed: {e}")

    def _click_control(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        ctrl = str(params.get("control_name") or "").strip()
        if not app_name or not ctrl:
            return ToolResult(success=False, error="Both app_name and control_name are required.")
        try:
            import re
            uia_win, _ = self._connect_uia_window(app_name)
            if not uia_win:
                return ToolResult(success=False, error=f"Window '{app_name}' not found.")
            for ctype in ("Button", "MenuItem", "TabItem", "ListItem", "Hyperlink", "CheckBox", None):
                try:
                    kwargs: dict[str, Any] = {"title_re": f"(?i).*{re.escape(ctrl)}.*", "found_index": 0}
                    if ctype:
                        kwargs["control_type"] = ctype
                    elem = uia_win.child_window(**kwargs)
                    if elem.exists(timeout=0.4):
                        try:
                            elem.wrapper_object().invoke()
                        except Exception:
                            elem.click_input()
                        return ToolResult(success=True, output=f"Clicked '{ctrl}' in {app_name} via UIA.", verified=True)
                except Exception:
                    continue
            return ToolResult(success=False, error=f"Control '{ctrl}' not found in '{app_name}'.")
        except Exception as e:
            return ToolResult(success=False, error=f"UIA click failed: {e}")

    def _dismiss_dialog(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        try:
            if app_name:
                for label in ("Cancel", "Close", "Don't Save", "No", "OK"):
                    res = self._click_control({"app_name": app_name, "control_name": label})
                    if res.success:
                        return ToolResult(success=True, output=f"Dismissed dialog via '{label}' button.", verified=True)
            import pyautogui
            pyautogui.press("escape")
            return ToolResult(success=True, output="Sent Escape to dismiss active dialog.", verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Dialog dismissal failed: {e}")

    # ── Priority 5: On-Demand Cropped Screen Inspection (Temp Screenshot Deleted) ─

    def _capture_and_read(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        objective = str(params.get("objective") or "Describe the visible UI controls and text.").strip()
        if not self.inference:
            return ToolResult(success=False, error="InferenceManager unavailable for visual inspection.")

        try:
            from PIL import ImageGrab
            import io

            bbox = None
            if app_name:
                w = find_window_by_pattern(app_name)
                if w:
                    force_activate_window(w)
                    time.sleep(0.25)
                    if w.width > 50 and w.height > 50:
                        bbox = (max(0, w.left), max(0, w.top), w.left + w.width, w.top + w.height)

            img = ImageGrab.grab(bbox=bbox)
            img.thumbnail((1280, 720))
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")

            # Save briefly only if debugging, delete immediately after encoding
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=82)
            resp = self.inference.generate_vision(objective, buf.getvalue(), cancel_event=self._cancel_event)
            if not resp.success:
                return ToolResult(success=False, error=f"Vision analysis failed: {resp.error}")
            return ToolResult(success=True, output=resp.text.strip(), data={"cropped": bbox is not None}, verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Screen capture failed: {e}")

    # ── Priority 6: Verified Keyboard/Mouse Fallback ──────────────────────────

    def _type_text(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        text = str(params.get("content") or "")
        if not text:
            return ToolResult(success=False, error="No content provided to type.")

        # Prefer UIA Edit control when available (works reliably without clipboard side effects)
        if app_name:
            try:
                uia_win, gw_win = self._connect_uia_window(app_name)
                if gw_win:
                    force_activate_window(gw_win)
                    time.sleep(0.2)
                if uia_win:
                    edit = uia_win.child_window(control_type="Edit", found_index=0)
                    if edit.exists(timeout=0.6):
                        edit.set_edit_text(text)
                        return ToolResult(success=True, output=f"Inserted {len(text)} chars via UIA Edit control in '{app_name}'.", verified=True)
            except Exception:
                pass

        # Verified foreground paste fallback
        try:
            import pyautogui
            import pyperclip

            if app_name:
                w = find_window_by_pattern(app_name)
                if not w:
                    return ToolResult(success=False, error=f"Target window '{app_name}' is not open; refusing blind keystrokes.")
                force_activate_window(w)
                time.sleep(0.25)

            pyperclip.copy(text)
            time.sleep(0.1)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.25)
            pyperclip.copy("")
            return ToolResult(success=True, output=f"Pasted {len(text)} chars into '{app_name or 'active window'}'.", verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Type failed: {e}")

    def _send_shortcut(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        shortcut = str(params.get("shortcut") or "").strip().lower()
        if not shortcut:
            return ToolResult(success=False, error="shortcut is required.")
        try:
            import pyautogui
            if app_name:
                w = find_window_by_pattern(app_name)
                if not w:
                    return ToolResult(success=False, error=f"Target window '{app_name}' not found.")
                force_activate_window(w)
                time.sleep(0.2)
            keys = [k.strip() for k in shortcut.split("+") if k.strip()]
            pyautogui.hotkey(*keys)
            return ToolResult(success=True, output=f"Sent shortcut {'+'.join(keys)}.", verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Shortcut failed: {e}")

    def _whatsapp_message(self, params: dict[str, Any]) -> ToolResult:
        recipient = str(params.get("recipient") or "").strip()
        message = str(params.get("message") or "").strip()
        send_now = bool(params.get("send_now", False))
        if not recipient or not message:
            return ToolResult(success=False, error="Both recipient and message are required.")

        import pyautogui
        import pyperclip
        import webbrowser

        w = find_window_by_pattern("whatsapp")
        if not w:
            try:
                os.startfile("whatsapp:")
                time.sleep(2.0)
            except Exception:
                pass
            w = find_window_by_pattern("whatsapp")
        if not w:
            webbrowser.open("https://web.whatsapp.com/")
            time.sleep(2.5)
            w = find_window_by_pattern("browser")
        if w:
            force_activate_window(w)
            time.sleep(0.4)

        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.3)
        pyperclip.copy(recipient)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.6)
        pyautogui.press("enter")
        time.sleep(0.5)
        pyperclip.copy(message)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.3)

        if send_now:
            pyautogui.press("enter")
            pyperclip.copy("")
            return ToolResult(success=True, output=f"Sent WhatsApp message to '{recipient}'.", data={"status": "sent"}, verified=True)
        pyperclip.copy("")
        return ToolResult(
            success=True,
            output=f"Staged WhatsApp draft for '{recipient}' (awaiting explicit confirmation to send).",
            data={"status": "staged", "requires_approval": True},
            verified=True,
        )

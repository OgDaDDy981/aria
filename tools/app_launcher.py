"""
ARIA — App Launcher Tool (v2.0)
Opens, closes, and INTERACTS INSIDE applications using pywinauto + pyautogui.
Now supports user-installed apps via registry search + path scanning.
"""

import os
import subprocess
import time
import winreg
import json
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult
from memory.logger import logger


from tools.window_patterns import APP_REGISTRY, TITLE_PATTERNS, find_window_by_pattern, force_activate_window

# Cache discovered app paths to avoid re-scanning
CACHE_FILE = Path(__file__).parent.parent / "memory" / "cache" / "app_paths.json"
_app_path_cache: dict[str, str] = {}

def _load_cache():
    global _app_path_cache
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                _app_path_cache = json.load(f)
        except Exception:
            _app_path_cache = {}

def _save_cache():
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(_app_path_cache, f, indent=2)
    except Exception:
        pass

_load_cache()


def _search_installed_apps(name: str) -> str | None:
    """Search for an installed application by name using multiple strategies."""
    name_lower = name.lower().strip()

    # 1. Check cache first
    if name_lower in _app_path_cache:
        path = _app_path_cache[name_lower]
        if os.path.exists(path) or path.endswith(":"):
            return path

    # 2. Check Windows Registry (Uninstall keys)
    found = _search_registry(name_lower)
    if found:
        _app_path_cache[name_lower] = found
        _save_cache()
        return found

    # 3. Check Start Menu shortcuts
    found = _search_start_menu(name_lower)
    if found:
        _app_path_cache[name_lower] = found
        _save_cache()
        return found

    # 4. Search common installation directories
    found = _search_program_files(name_lower)
    if found:
        _app_path_cache[name_lower] = found
        _save_cache()
        return found

    # 5. Search user's AppData (many modern apps install here)
    found = _search_appdata(name_lower)
    if found:
        _app_path_cache[name_lower] = found
        _save_cache()
        return found

    return None


def _search_registry(name: str) -> str | None:
    """Search Windows Registry for application install paths."""
    reg_paths = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]

    for hive, reg_path in reg_paths:
        try:
            with winreg.OpenKey(hive, reg_path) as key:
                for i in range(0, winreg.QueryInfoKey(key)[0]):
                    try:
                        subkey_name = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, subkey_name) as subkey:
                            try:
                                display_name = winreg.QueryValueEx(subkey, "DisplayName")[0]
                                if name in display_name.lower():
                                    try:
                                        install_location = winreg.QueryValueEx(subkey, "InstallLocation")[0]
                                        if install_location and os.path.isdir(install_location):
                                            # Find the main exe in this directory
                                            for f in os.listdir(install_location):
                                                if f.lower().endswith(".exe") and name.split()[0] in f.lower():
                                                    return os.path.join(install_location, f)
                                    except (OSError, FileNotFoundError):
                                        pass
                            except (OSError, FileNotFoundError):
                                pass
                    except (OSError, FileNotFoundError):
                        pass
        except (OSError, FileNotFoundError):
            pass
    return None


def _search_start_menu(name: str) -> str | None:
    """Search Start Menu shortcuts."""
    import glob
    start_dirs = [
        os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs",
    ]
    for start_dir in start_dirs:
        if not os.path.isdir(start_dir):
            continue
        for lnk in glob.glob(os.path.join(start_dir, "**", "*.lnk"), recursive=True):
            if name in os.path.basename(lnk).lower():
                # Resolve shortcut target
                target = _resolve_shortcut(lnk)
                if target and os.path.exists(target):
                    return target
    return None


def _resolve_shortcut(lnk_path: str) -> str | None:
    """Resolve a .lnk shortcut to its target path."""
    try:
        import ctypes
        from ctypes import wintypes
        # Use COM to resolve shortcut
        import subprocess
        result = subprocess.run(
            ['powershell', '-Command',
             f'(New-Object -ComObject WScript.Shell).CreateShortcut("{lnk_path}").TargetPath'],
            capture_output=True, text=True, timeout=5
        )
        target = result.stdout.strip()
        if target and os.path.exists(target):
            return target
    except Exception:
        pass
    return None


def _search_program_files(name: str) -> str | None:
    """Search Program Files directories for matching executables."""
    search_dirs = [
        r"C:\Program Files",
        r"C:\Program Files (x86)",
    ]
    for base_dir in search_dirs:
        if not os.path.isdir(base_dir):
            continue
        try:
            for entry in os.scandir(base_dir):
                if entry.is_dir() and name in entry.name.lower():
                    # Search for .exe files in this directory
                    for f in os.listdir(entry.path):
                        if f.lower().endswith(".exe") and name.split()[0] in f.lower():
                            return os.path.join(entry.path, f)
                    # Also check one level deeper
                    for sub_entry in os.scandir(entry.path):
                        if sub_entry.is_dir():
                            for f in os.listdir(sub_entry.path):
                                if f.lower().endswith(".exe") and name.split()[0] in f.lower():
                                    return os.path.join(sub_entry.path, f)
        except (PermissionError, OSError):
            continue
    return None


def _search_appdata(name: str) -> str | None:
    """Search AppData for user-installed applications."""
    appdata_dirs = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    for base_dir in appdata_dirs:
        if not os.path.isdir(base_dir):
            continue
        try:
            for entry in os.scandir(base_dir):
                if entry.is_dir() and name in entry.name.lower():
                    for f in os.listdir(entry.path):
                        if f.lower().endswith(".exe") and name.split()[0] in f.lower():
                            return os.path.join(entry.path, f)
        except (PermissionError, OSError):
            continue
    return None


class AppLauncherTool:
    """Opens, closes, and INTERACTS INSIDE applications.
    
    Uses pywinauto for native Windows UI automation.
    Falls back to pyautogui for keyboard/mouse simulation.
    """

    def execute(self, params: dict) -> ToolResult:
        action = params.get("action", "open_app")

        if action == "open_file":
            return self._open_file(params)
        elif action == "close_app":
            return self._close_app(params)
        elif action in ("shortcut", "hotkey", "send_keys") or params.get("shortcut") or params.get("shortcut_keys"):
            return self._send_shortcut(params)
        elif action == "interact":
            if params.get("interaction_type") == "shortcut":
                return self._send_shortcut(params)
            return self._interact_with_app(params)
        elif action == "type_in_app":
            return self._type_in_app(params)
        elif action == "click_element":
            return self._click_element(params)
        elif action == "search_in_app":
            return self._search_in_app(params)
        elif action in ("whatsapp_message", "send_whatsapp", "whatsapp"):
            return self._whatsapp_message(params)
        else:
            return self._open_app(params)

    def _send_shortcut(self, params: dict) -> ToolResult:
        """Send keyboard shortcut directly to an app."""
        app_name = params.get("app_name", "")
        shortcut = (
            params.get("shortcut")
            or params.get("shortcut_keys")
            or params.get("keys")
            or params.get("content")
        )
        if isinstance(shortcut, list):
            shortcut = "+".join(str(k) for k in shortcut)

        if not shortcut:
            return ToolResult(success=False, error=f"No shortcut keys provided in params: {params}")

        try:
            import pyautogui

            # Focus the app window first if app_name is provided
            target_window = None
            if app_name:
                target_window = find_window_by_pattern(app_name)
                if target_window:
                    force_activate_window(target_window)
                    time.sleep(0.3)
                else:
                    logger.warning(f"Could not confirm window focus for '{app_name}' before shortcut", "APP_LAUNCHER")

            keys = [k.strip().lower() for k in str(shortcut).split("+")]

            # Special case: Word on Start screen
            # When Word opens, it displays the Start Screen (title is just 'Word').
            # On the Start screen, Ctrl+N is inert/ignored! Pressing Enter or Esc opens a Blank Document.
            is_word = any(p in app_name.lower() for p in ["word", "winword", "microsoft word"])
            if is_word and ("ctrl" in keys and "n" in keys):
                if target_window and target_window.title.strip().lower() in ["word", "microsoft word"]:
                    logger.info("Word is on Start Screen — pressing Enter to open Blank Document instead of inert Ctrl+N", "APP_LAUNCHER")
                    pyautogui.press("enter")
                    time.sleep(0.8)
                    # Verify if document opened
                    new_w = find_window_by_pattern("word")
                    if new_w and ("document" in new_w.title.lower() or " - " in new_w.title):
                        force_activate_window(new_w)
                        return ToolResult(
                            success=True,
                            output=f"Opened blank document in Word (window: '{new_w.title}')."
                        )
                    # Fallback: Esc also opens blank doc in Office
                    pyautogui.press("esc")
                    time.sleep(0.5)
                    return ToolResult(
                        success=True,
                        output="Opened blank document in Word."
                    )

            # Standard hotkey execution
            pyautogui.hotkey(*keys)
            logger.info(f"Sent shortcut '{'+'.join(keys)}' to {app_name or 'active window'}", "APP_LAUNCHER")
            time.sleep(0.3)
            return ToolResult(
                success=True,
                output=f"Sent shortcut {'+'.join(keys)} to {app_name or 'the active window'}."
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to send shortcut: {e}")

    def _resolve_app_path(self, app_name: str) -> str:
        """Resolve an app name to an executable path/command."""
        # 1. Direct registry lookup
        exe = APP_REGISTRY.get(app_name.lower())
        if exe:
            return exe

        # 2. If it looks like a full path, use it directly
        if os.path.exists(app_name) or "\\" in app_name or "/" in app_name:
            return app_name

        # 3. Search installed apps on the system
        found = _search_installed_apps(app_name.lower())
        if found:
            logger.info(f"Discovered installed app: {app_name} → {found}", "APP_LAUNCHER")
            return found

        # 4. Fallback: try URI scheme if app name has no spaces (e.g. whatsapp -> whatsapp:)
        if " " not in app_name:
            return f"{app_name.lower()}:"

        # 5. Try the name directly (Windows might find it via PATH)
        if not app_name.endswith(".exe"):
            return app_name + ".exe"
        return app_name



    def _open_app(self, params: dict) -> ToolResult:
        app_name = params.get("app_name", "")
        content  = params.get("content", "")
        if not app_name:
            return ToolResult(success=False, error="No application name provided")

        exe = self._resolve_app_path(app_name)
        logger.info(f"Opening app: {app_name} → {exe}", "APP_LAUNCHER")

        try:
            if content:
                return self._open_and_interact(app_name, exe, content)

            # Launch the process
            file_arg = params.get("file_path") or params.get("filename") or ""
            is_word = any(w_name in app_name.lower() for w_name in ["word", "winword", "microsoft word"])

            if file_arg:
                cmd = f'start "" "{exe}" "{file_arg}"'
            elif is_word:
                # /w starts Word with a new blank document directly, bypassing the Start Screen
                cmd = f'start "" "{exe}" /w'
            elif exe.endswith(":"):
                cmd = f"start {exe}"
            else:
                cmd = f'start "" "{exe}"'

            proc = subprocess.Popen(
                cmd,
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            pid = proc.pid   # PID of the shell; real app has its own PID

            # --- Poll for the app's window instead of sleeping blindly ---
            patterns = TITLE_PATTERNS.get(app_name.lower(), [app_name])
            found_title = None
            POLL_INTERVAL = 0.4
            MAX_WAIT      = 12.0
            start = time.time()

            try:
                import pygetwindow as gw
                while time.time() - start < MAX_WAIT:
                    time.sleep(POLL_INTERVAL)
                    for w in gw.getAllWindows():
                        if w.title and w.visible and any(
                            p.lower() in w.title.lower() for p in patterns
                        ):
                            found_title = w.title
                            force_activate_window(w)
                            # Brief settle after first appearance (menus still rendering)
                            time.sleep(0.6)
                            logger.info(
                                f"App '{app_name}' window appeared in "
                                f"{time.time()-start:.1f}s: '{found_title}'",
                                "APP_LAUNCHER"
                            )
                            # If Word opened to the Start screen ("Word"), press Enter to open Blank Document
                            if is_word and found_title.strip().lower() in ["word", "microsoft word"]:
                                try:
                                    import pyautogui
                                    pyautogui.press("enter")
                                    time.sleep(0.8)
                                    doc_w = find_window_by_pattern("word")
                                    if doc_w:
                                        found_title = doc_w.title
                                        force_activate_window(doc_w)
                                except Exception:
                                    pass
                            break
                    if found_title:
                        break
                else:
                    logger.warning(
                        f"'{app_name}' window not detected within {MAX_WAIT}s — "
                        "vision will attempt focus anyway",
                        "APP_LAUNCHER"
                    )
            except ImportError:
                # pygetwindow not available — fallback to fixed wait
                logger.warning("pygetwindow missing — using 1.5s fallback wait", "APP_LAUNCHER")
                time.sleep(1.5)

            return ToolResult(
                success=True,
                output=f"Opened: {app_name}" + (f" (window: '{found_title}')" if found_title else ""),
                data={
                    "app_name":     app_name,
                    "exe":          exe,
                    "pid":          pid,
                    "window_title": found_title or "",
                },
                context_updates={
                    "last_app_window_title": found_title or "",
                    "last_app_pid": pid,
                    "last_app_name": app_name,
                }
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to open '{app_name}': {e}")

    def _open_and_interact(self, app_name: str, exe: str, content: str) -> ToolResult:
        """Open an app and interact inside it — uses pywinauto first, then pyautogui fallback."""
        
        # Strategy 1: Try pywinauto for native UI automation
        try:
            return self._interact_pywinauto(app_name, exe, content)
        except Exception as e:
            logger.info(f"pywinauto failed ({e}), falling back to pyautogui", "APP_LAUNCHER")

        # Strategy 2: pyautogui fallback
        try:
            return self._interact_pyautogui(app_name, exe, content)
        except Exception as e:
            logger.error(f"Both automation methods failed: {e}", "APP_LAUNCHER")
            return ToolResult(
                success=False,
                error=f"Opened '{app_name}' but couldn't interact inside it: {e}"
            )

    def _interact_pywinauto(self, app_name: str, exe: str, content: str) -> ToolResult:
        """Use pywinauto for deep Windows UI automation."""
        from pywinauto import Application, Desktop
        from pywinauto.keyboard import send_keys

        # Start the application
        try:
            app = Application(backend="uia").start(exe, timeout=10)
        except Exception:
            try:
                app = Application(backend="win32").start(exe, timeout=10)
            except Exception:
                # Last resort: Popen + connect (with smart start formatting)
                if exe.endswith(":"):
                    cmd = f"start {exe}"
                else:
                    cmd = f'start "" "{exe}"'
                subprocess.Popen(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(3)
                raise

        try:
            app.wait_cpu_usage_lower(threshold=5, timeout=5)
        except Exception:
            time.sleep(1.5)  # Fallback if wait_cpu fails

        # Find the main window
        try:
            if "calc" in app_name.lower():
                dlg = app.window(title_re=".*[Cc]alculator.*")
                dlg.wait("visible", timeout=10)
                # For calculator, use keyboard to type expression
                send_keys(content, pause=0.05)
                if "=" not in content:
                    send_keys("{ENTER}", pause=0.1)
                return ToolResult(
                    success=True,
                    output=f"Opened Calculator and computed: {content}",
                    data={"app_name": app_name, "exe": exe}
                )
            else:
                # For generic apps, find main window and type
                dlg = app.top_window()
                dlg.wait("visible", timeout=10)
                dlg.set_focus()
                time.sleep(1.0)
                
                # Try to find an editable control first
                try:
                    edit = dlg.child_window(control_type="Edit")
                    edit.set_text(content)
                except Exception:
                    # Fallback: just type with keyboard
                    send_keys(content, pause=0.02, with_spaces=True)
                
                return ToolResult(
                    success=True,
                    output=f"Opened {app_name} and typed content successfully.",
                    data={"app_name": app_name, "exe": exe}
                )
        except Exception as e:
            # Window automation failed but app was opened
            raise

    def _interact_pyautogui(self, app_name: str, exe: str, content: str) -> ToolResult:
        """Fallback: Use pyautogui for keyboard/mouse interaction."""
        import pyautogui
        import pygetwindow as gw

        if exe.endswith(":"):
            cmd = f"start {exe}"
        else:
            cmd = f'start "" "{exe}"'
            
        subprocess.Popen(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2.0) # Wait for heavy apps to load (like Word or WhatsApp)

        # Try to find and focus the window
        search_terms = [
            app_name, app_name.capitalize(), app_name.upper(),
            "Untitled", "Document", "New"
        ]
        if "calc" in app_name.lower():
            search_terms.insert(0, "Calculator")
        if "chrome" in app_name.lower():
            search_terms.insert(0, "Chrome")
        if "notepad" in app_name.lower():
            search_terms.insert(0, "Notepad")

        window = None
        for _ in range(20):  # Try for up to 10 seconds
            for term in search_terms:
                try:
                    windows = gw.getWindowsWithTitle(term)
                    if windows:
                        for w in windows:
                            if w.visible and w.width > 0:
                                window = w
                                break
                except Exception:
                    continue
                if window:
                    break
            if window:
                break
            time.sleep(0.5)

        if window:
            try:
                if window.isMinimized:
                    window.restore()
                window.activate()
                # Wait dynamically for the window to actually become active
                for _ in range(10):
                    if getattr(window, "isActive", True):
                        break
                    time.sleep(0.1)
                time.sleep(0.2) # Small buffer
            except Exception:
                pass

            pyautogui.write(content, interval=0.02)
            if "calc" in app_name.lower():
                pyautogui.press('enter')

            return ToolResult(
                success=True,
                output=f"Opened {app_name} and typed content successfully.",
                data={"app_name": app_name, "exe": exe}
            )
        else:
            return ToolResult(
                success=True,
                output=f"Opened {app_name} (window not focused for typing).",
                data={"app_name": app_name, "exe": exe}
            )

    def _interact_with_app(self, params: dict) -> ToolResult:
        """Interact with an already-running application."""
        app_name = params.get("app_name", "")
        action_type = params.get("interaction_type", "type")
        content = params.get("content", "")

        if not app_name:
            return ToolResult(success=False, error="No application name provided")

        try:
            from pywinauto import Desktop
            import pyautogui

            # Find running window
            desktop = Desktop(backend="uia")
            windows = desktop.windows()
            
            target = None
            for w in windows:
                try:
                    title = w.window_text()
                    if app_name.lower() in title.lower():
                        target = w
                        break
                except Exception:
                    continue

            if not target:
                return ToolResult(success=False, error=f"Could not find running window for '{app_name}'")

            import pygetwindow as gw
            try:
                # Try to restore and activate via pygetwindow first
                title = target.window_text()
                for w in gw.getWindowsWithTitle(title):
                    if w.title == title:
                        if getattr(w, "isMinimized", False):
                            w.restore()
                        w.activate()
                        break
            except Exception as e:
                pass

            try:
                target.set_focus()
            except Exception:
                pass
                
            time.sleep(0.8)

            if action_type == "type":
                from pywinauto.keyboard import send_keys
                send_keys(content, pause=0.02, with_spaces=True)
                return ToolResult(success=True, output=f"Typed content in {app_name}")
            elif action_type == "click":
                button_name = params.get("element_name", "")
                if button_name:
                    try:
                        btn = target.child_window(title_re=f".*{button_name}.*")
                        # Holy Grail Background Interaction: Try UIA invoke() first
                        try:
                            if hasattr(btn, 'invoke'):
                                btn.invoke()
                            else:
                                btn.click() # Native click (might still be background for some controls)
                            logger.info(f"Background UIA invoke succeeded for '{button_name}'", "APP_LAUNCHER")
                        except Exception as invoke_err:
                            logger.info(f"Background invoke failed ({invoke_err}), falling back to physical click_input", "APP_LAUNCHER")
                            btn.click_input() # Fallback to moving the physical mouse
                            
                        return ToolResult(success=True, output=f"Clicked '{button_name}' in {app_name}")
                    except Exception as e:
                        return ToolResult(success=False, error=f"Could not find button '{button_name}' in {app_name}: {e}")
                else:
                    return ToolResult(success=False, error="No element name provided for click action")
            elif action_type == "shortcut":
                return self._send_shortcut(params)
            else:
                return ToolResult(success=False, error=f"Unknown interaction type: {action_type}")

        except ImportError:
            return ToolResult(success=False, error="pywinauto not installed. Run: pip install pywinauto")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to interact with '{app_name}': {e}")

    def _type_in_app(self, params: dict) -> ToolResult:
        """Type text into the currently focused application."""
        content = params.get("content", "")
        if not content:
            return ToolResult(success=False, error="No content provided to type")

        try:
            import pyautogui
            time.sleep(0.3)
            pyautogui.write(content, interval=0.02)
            return ToolResult(success=True, output=f"Typed {len(content)} characters")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to type: {e}")

    def _click_element(self, params: dict) -> ToolResult:
        """Click a UI element by name in a running application."""
        app_name = params.get("app_name", "")
        element_name = params.get("element_name", "")

        if not app_name or not element_name:
            return ToolResult(success=False, error="Both app_name and element_name are required")

        try:
            from pywinauto import Desktop

            desktop = Desktop(backend="uia")
            windows = desktop.windows()

            for w in windows:
                try:
                    if app_name.lower() in w.window_text().lower():
                        btn = w.child_window(title_re=f".*{element_name}.*")
                        try:
                            if hasattr(btn, 'invoke'):
                                btn.invoke()
                            else:
                                btn.click()
                            logger.info(f"Background UIA invoke succeeded for '{element_name}'", "APP_LAUNCHER")
                        except Exception as invoke_err:
                            logger.info(f"Background invoke failed ({invoke_err}), falling back to physical click_input", "APP_LAUNCHER")
                            btn.click_input()
                            
                        return ToolResult(success=True, output=f"Clicked '{element_name}' in {app_name}")
                except Exception:
                    continue

            return ToolResult(success=False, error=f"Could not find '{element_name}' in '{app_name}'")
        except ImportError:
            return ToolResult(success=False, error="pywinauto not installed")
        except Exception as e:
            return ToolResult(success=False, error=f"Click failed: {e}")

    def _search_in_app(self, params: dict) -> ToolResult:
        """Universal in-app search using keyboard shortcuts. Works for most modern apps."""
        import pyautogui
        from tools.smart_wait import wait_for_window
        
        app_name = params.get("app_name", "")
        query = params.get("query", "")
        if not query:
            return ToolResult(success=False, error="No search query provided")
        if not app_name:
            return ToolResult(success=False, error="No app_name provided")

        # Ensure app window is focused
        if not wait_for_window(app_name, timeout=5.0):
            logger.warning(f"Window for '{app_name}' not found, attempting anyway", "APP_LAUNCHER")

        # Focus the window
        try:
            target_w = find_window_by_pattern(app_name)
            if target_w:
                force_activate_window(target_w)
                time.sleep(0.3)
        except Exception:
            pass

        # Try Ctrl+K first (Spotify, VS Code, Discord, Slack, many modern apps)
        pyautogui.hotkey("ctrl", "k")
        time.sleep(0.5)

        # Type via clipboard (faster, supports unicode)
        try:
            import pyperclip
            pyperclip.copy(query)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.2)
            pyperclip.copy("")  # Clear clipboard
        except ImportError:
            pyautogui.write(query, interval=0.02)

        pyautogui.press("enter")
        time.sleep(0.5)

        return ToolResult(
            success=True,
            output=f"Searched for '{query}' in {app_name} using keyboard shortcut (Ctrl+K).",
            context_updates={
                "last_app_name": app_name,
                "search_query": query,
            }
        )

    def _whatsapp_message(self, params: dict) -> ToolResult:
        """
        Automates WhatsApp messaging:
        1. Launches/focuses WhatsApp desktop or WhatsApp Web
        2. Locates recipient in contacts
        3. Types message
        4. Enforces human authorization before transmission
        """
        import pyautogui
        import pyperclip
        import webbrowser
        pyautogui.FAILSAFE = False

        recipient = params.get("recipient", params.get("contact", params.get("to", ""))).strip()
        message = params.get("message", params.get("content", params.get("text", ""))).strip()
        send_now = params.get("send_now", params.get("confirmed", False))

        if not recipient:
            return ToolResult(success=False, error="No recipient contact provided for WhatsApp.")
        if not message:
            return ToolResult(success=False, error="No message content provided for WhatsApp.")

        logger.info(f"WhatsApp automation initiated: recipient='{recipient}', send_now={send_now}", "APP_LAUNCHER")

        # 1. Try to find and focus active WhatsApp window
        w = find_window_by_pattern("whatsapp")
        if not w:
            # Try launching WhatsApp desktop
            try:
                subprocess.Popen("start whatsapp:", shell=True)
                time.sleep(2.5)
            except Exception:
                pass
            w = find_window_by_pattern("whatsapp")

        # Fallback to browser WhatsApp Web if desktop app is not present
        if not w:
            logger.info("WhatsApp desktop not found, opening WhatsApp Web...", "APP_LAUNCHER")
            webbrowser.open(f"https://web.whatsapp.com/")
            time.sleep(3.0)
            w = find_window_by_pattern("browser") or find_window_by_pattern("chrome") or find_window_by_pattern("edge")

        if w:
            force_activate_window(w)
            time.sleep(0.8)

        # 2. Search for contact using Ctrl+F or Ctrl+N (WhatsApp universal search shortcut)
        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.4)
        
        # Clear search and paste recipient name
        pyperclip.copy(recipient)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.8)

        # Press Enter or Down arrow to open the matching chat
        pyautogui.press("enter")
        time.sleep(0.8)

        # Type message into chat bar via clipboard
        pyperclip.copy(message)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.4)

        # 3. Check authorization for sending
        if send_now:
            pyautogui.press("enter")
            time.sleep(0.5)
            pyperclip.copy("")
            return ToolResult(
                success=True,
                output=f"WhatsApp message dispatched to '{recipient}': \"{message}\"",
                data={"recipient": recipient, "message": message, "status": "sent"}
            )
        else:
            pyperclip.copy("")
            return ToolResult(
                success=True,
                output=(
                    f"WhatsApp message prepared for '{recipient}': \"{message}\". "
                    f"Chat is open with message typed. User confirmation required to finalize sending."
                ),
                data={"recipient": recipient, "message": message, "status": "staged", "requires_approval": True}
            )

    def _open_file(self, params: dict) -> ToolResult:

        file_path = params.get("file_path", "")
        if not file_path:
            return ToolResult(success=False, error="No file path provided")

        path = Path(file_path)
        if not path.exists():
            return ToolResult(success=False, error=f"File not found: {file_path}")

        try:
            os.startfile(str(path))
            return ToolResult(
                success=True,
                output=f"Opened file: {path.name}",
                data={"file_path": str(path)},
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to open file: {e}")

    def _close_app(self, params: dict) -> ToolResult:
        app_name = params.get("app_name", "")
        if not app_name:
            return ToolResult(success=False, error="No application name provided")

        exe = APP_REGISTRY.get(app_name.lower(), app_name)
        proc_name = Path(exe).name if not exe.endswith(".exe") else exe

        try:
            result = subprocess.run(
                f'taskkill /IM "{proc_name}" /F',
                shell=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                return ToolResult(success=True, output=f"Closed: {app_name}")
            else:
                return ToolResult(
                    success=False,
                    error=f"Could not close '{app_name}': {result.stderr.strip()}"
                )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to close '{app_name}': {e}")

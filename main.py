"""
ARIA — Native Windows Desktop Application Entry Point (v7.1.0)
Hosts the lightweight local Flask server in-process inside a native Edge WebView2
desktop shell (pywebview) with system tray integration (pystray), drag-and-drop file
resolution, and graceful shutdown.
Supports `--server-only` for headless API testing.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from config import APP_NAME, MIN_WINDOW_HEIGHT, MIN_WINDOW_WIDTH, PROJECT_DIR, SERVER_HOST, WEB_DIR, WINDOW_HEIGHT, WINDOW_WIDTH
from core.lifecycle import lifecycle_manager
from memory.logger import logger
from server import app, backend, find_available_port, register_server_controller, resolve_desired_bind_host

APP_USER_MODEL_ID = "ARIA.LocalIntelligence.Desktop.7"
_ACTIVATE_EVENT_NAME = "Local\\ARIA_Desktop_Activate_Event"


def _ensure_windowless_stdio() -> None:
    """Prevent third-party stdout/stderr writes from crashing under pythonw.exe or console=False builds."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="ignore")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="ignore")


def _resolve_icon_path() -> Path | None:
    """Resolve the bundled multi-size Windows icon (.ico) for window, taskbar, and tray."""
    for candidate in (WEB_DIR / "aria_icon.ico", PROJECT_DIR / "web" / "aria_icon.ico"):
        if candidate.is_file():
            return candidate
    return None


def _set_windows_app_id() -> None:
    """Assign an explicit AppUserModelID so Windows gives ARIA its own taskbar icon and grouping."""
    if os.name != "nt":
        return
    try:
        import ctypes

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [ctypes.c_wchar_p]
        shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception as exc:
        logger.debug(f"Could not set Windows AppUserModelID: {exc}", "MAIN")


def _create_tray_image() -> Image.Image:
    """Create crisp ARIA obsidian/champagne geometric emblem icon in memory."""
    ico_path = _resolve_icon_path()
    if ico_path is not None:
        try:
            with Image.open(ico_path) as im:
                return im.convert("RGBA").copy()
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (14, 13, 12, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([3, 3, 60, 60], radius=16, outline=(224, 122, 71, 200), width=2)
    draw.polygon([(32, 14), (47, 46), (40, 46), (32, 28), (24, 46), (17, 46)], fill=(240, 234, 224, 255))
    draw.ellipse([28, 36, 36, 44], fill=(224, 122, 71, 255))
    return img


class DesktopBridge:
    """JavaScript-to-Python bridge exposed via pywebview."""

    def __init__(self, window_ref: dict[str, Any] | None = None) -> None:
        self._window_ref = window_ref or {}

    def minimize_window(self) -> None:
        w = self._window_ref.get("window")
        if w:
            w.minimize()

    def toggle_fullscreen(self) -> None:
        w = self._window_ref.get("window")
        if w:
            w.toggle_fullscreen()

    def pick_files(self) -> list[dict[str, str]]:
        """Open native Windows multi-file picker returning exact local paths."""
        import webview
        w = self._window_ref.get("window")
        if not w:
            return []
        try:
            paths = w.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True)
            if not paths:
                return []
            return [{"name": Path(p).name, "path": str(p)} for p in paths]
        except Exception:
            try:
                paths = w.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=True)
                if not paths:
                    return []
                return [{"name": Path(p).name, "path": str(p)} for p in paths]
            except Exception:
                return []

    def pick_folder(self) -> str:
        """Open native Windows folder picker returning local folder path."""
        import webview
        w = self._window_ref.get("window")
        if not w:
            return ""
        try:
            paths = w.create_file_dialog(webview.FileDialog.FOLDER)
            return str(paths[0]) if paths else ""
        except Exception:
            try:
                paths = w.create_file_dialog(webview.FOLDER_DIALOG)
                return str(paths[0]) if paths else ""
            except Exception:
                return ""


class _AriaThreadedWSGIServer:
    """Lazy factory for ThreadedWSGIServer with SO_EXCLUSIVEADDRUSE on Windows to prevent port hijacking."""

    @staticmethod
    def build(host: str, port: int, wsgi_app: Any) -> Any:
        import socket
        from werkzeug.serving import ThreadedWSGIServer

        class _ExclusiveThreadedWSGIServer(ThreadedWSGIServer):
            allow_reuse_address = (os.name != "nt")

            def server_bind(self) -> None:
                if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    try:
                        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    except OSError as exc:
                        logger.debug(f"Could not enable SO_EXCLUSIVEADDRUSE: {exc}", "SERVER")
                super().server_bind()

        return _ExclusiveThreadedWSGIServer(host, port, wsgi_app)


class _EmbeddedServerController:
    """Thread-safe controller supporting live loopback <-> LAN bind transitions."""

    def __init__(self, port: int, initial_host: str) -> None:
        self.port = int(port)
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._host = initial_host
        self._srv: Any = None
        self._thread: threading.Thread | None = None
        self._start_locked(initial_host)

    def _start_locked(self, host: str) -> None:
        srv = _AriaThreadedWSGIServer.build(host, self.port, app)
        t = threading.Thread(target=srv.serve_forever, daemon=True, name="ARIA-HTTP")
        t.start()
        self._srv = srv
        self._thread = t
        self._host = host
        lifecycle_manager.register_thread("http-server", t, stop_fn=self.shutdown, join_timeout=1.5)
        lifecycle_manager.register_shutdown_hook(
            f"embedded_http_server:{id(self)}",
            self.shutdown,
            priority=89,
            idle_reclaim=False,
        )
        logger.info(f"ARIA HTTP listener bound to http://{host}:{self.port}", "SERVER")

    def current_host(self) -> str:
        return self._host

    def _close_server_pair(self, srv: Any, thread: threading.Thread | None) -> None:
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def rebind(self, new_host: str) -> None:
        with self._lock:
            if new_host == self._host:
                return
            old_host = self._host
            old_srv = self._srv
            old_thread = self._thread
            # Prefer binding the replacement socket before tearing down the live listener.
            new_srv: Any = None
            try:
                new_srv = _AriaThreadedWSGIServer.build(new_host, self.port, app)
            except OSError:
                new_srv = None

            if new_srv is not None:
                t = threading.Thread(target=new_srv.serve_forever, daemon=True, name="ARIA-HTTP")
                t.start()
                self._srv = new_srv
                self._thread = t
                self._host = new_host
                lifecycle_manager.register_thread("http-server", t, stop_fn=self.shutdown, join_timeout=1.5)
                lifecycle_manager.register_shutdown_hook(
                    f"embedded_http_server:{id(self)}",
                    self.shutdown,
                    priority=89,
                    idle_reclaim=False,
                )
                self._close_server_pair(old_srv, old_thread)
                logger.info(f"ARIA HTTP listener bound to http://{new_host}:{self.port}", "SERVER")
                return

            # Same-port host transitions on Windows (e.g. 127.0.0.1 <-> 0.0.0.0) can require
            # closing the old socket first; restore old_host if binding new_host still fails.
            self._close_server_pair(old_srv, old_thread)
            self._srv = None
            self._thread = None
            try:
                self._start_locked(new_host)
            except Exception:
                logger.warning(f"Rebind to {new_host}:{self.port} failed; restoring {old_host}:{self.port}", "SERVER")
                self._start_locked(old_host)
                raise

    def wait_stopped(self, timeout: float = 0.5) -> bool:
        return self._stopped.wait(timeout=timeout)

    def shutdown(self) -> None:
        with self._lock:
            if self._srv is not None:
                try:
                    self._srv.shutdown()
                    self._srv.server_close()
                except Exception:
                    pass
                self._srv = None
            self._stopped.set()


def _start_embedded_server(port: int) -> Any:
    ctrl = _EmbeddedServerController(port, resolve_desired_bind_host())
    register_server_controller(ctrl.current_host, ctrl.rebind, port=port, shutdown_fn=ctrl.shutdown)
    return ctrl


def _bring_window_to_front(window: Any) -> None:
    """Restore and focus the native ARIA window from tray, minimized, or background state."""
    try:
        window.show()
    except Exception:
        pass
    try:
        window.restore()
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            native_form = getattr(window, "native", None)
            raw_hwnd = None
            if native_form is not None and hasattr(native_form, "Handle"):
                try:
                    raw_hwnd = int(native_form.Handle.ToInt64())
                except Exception:
                    raw_hwnd = None
            if raw_hwnd:
                user32.ShowWindow(ctypes.c_void_p(raw_hwnd), 9)  # SW_RESTORE
                user32.SetForegroundWindow(ctypes.c_void_p(raw_hwnd))
        except Exception:
            pass


def _run_desktop_shell(port: int, smoke_window: bool = False, activate_event: Any = None) -> None:
    import webview
    from webview.dom import DOMEventHandler

    url = f"http://{SERVER_HOST}:{port}/"
    window_ref: dict = {}
    bridge = DesktopBridge(window_ref)
    tray_icon = None
    icon_path = _resolve_icon_path()

    window = webview.create_window(
        title=APP_NAME,
        url=url,
        width=WINDOW_WIDTH,
        height=WINDOW_HEIGHT,
        min_size=(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
        background_color="#0E0D0C",
        js_api=bridge,
        text_select=True,
    )
    window_ref["window"] = window

    def on_drop(e):
        try:
            files = (e.get("dataTransfer") or {}).get("files") or []
            paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
            if paths:
                import json
                js = f"window.ariaHandleNativeDrop && window.ariaHandleNativeDrop({json.dumps(paths)});"
                window.evaluate_js(js)
        except Exception as ex:
            logger.warning(f"Native drop handler error: {ex}", "DESKTOP")

    before_webview_pids = lifecycle_manager.snapshot_child_pids()
    webview_pids: set[int] = set()
    closing_guard = {"started": False}

    def _register_aria_webview_children() -> None:
        new_children = lifecycle_manager.snapshot_child_pids() - before_webview_pids
        for cpid in new_children:
            if cpid in webview_pids:
                continue
            webview_pids.add(cpid)
            lifecycle_manager.register_process(
                cpid,
                "aria-webview2",
                category="webview",
                owned=True,
                dependency_key="webview",
            )

    def on_loaded(win):
        _register_aria_webview_children()
        try:
            win.dom.document.events.dragover += DOMEventHandler(lambda e: None, True, True, debounce=400)
            win.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
        except Exception:
            pass
        if smoke_window:
            def _verify_and_close():
                time.sleep(1.5)
                try:
                    title = win.evaluate_js("document.title")
                    tabs = win.evaluate_js("document.querySelectorAll('.nav-tab').length")
                    print(f"WEBVIEW_SMOKE_OK: title={title!r} nav_tabs={tabs}", flush=True)
                except Exception as ex:
                    print(f"WEBVIEW_SMOKE_ERR: {ex}", flush=True)
                finally:
                    try:
                        win.destroy()
                    except Exception:
                        pass
            threading.Thread(target=_verify_and_close, daemon=True).start()

    def _start_tray():
        nonlocal tray_icon
        try:
            import pystray

            def _show(icon, item):
                try:
                    window.show()
                    window.restore()
                except Exception:
                    pass

            def _quit(icon, item):
                lifecycle_manager.begin_shutdown("tray_quit")
                try:
                    icon.stop()
                except Exception:
                    pass
                try:
                    window.destroy()
                except Exception:
                    pass

            menu = pystray.Menu(
                pystray.MenuItem("Open ARIA", _show, default=True),
                pystray.MenuItem(
                    "Emergency Stop",
                    lambda i, it: threading.Thread(
                        target=backend.emergency_stop,
                        daemon=True,
                        name="ARIA-Tray-EmergencyStop",
                    ).start(),
                ),
                pystray.MenuItem("Quit ARIA", _quit),
            )
            tray_icon = pystray.Icon("ARIA", _create_tray_image(), "ARIA Desktop Intelligence", menu)
            tray_icon.run_detached()
        except Exception as e:
            logger.warning(f"Tray initialization skipped: {e}", "DESKTOP")

    _start_tray()

    stop_activate_listener = threading.Event()
    if os.name == "nt" and activate_event and activate_event is not True:
        def _watch_activate_event() -> None:
            try:
                import ctypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                kernel32.WaitForSingleObject.restype = ctypes.c_uint32
                while not stop_activate_listener.is_set() and not closing_guard["started"] and not lifecycle_manager.is_shutting_down:
                    wait_res = kernel32.WaitForSingleObject(activate_event, 350)
                    if wait_res == 0:  # WAIT_OBJECT_0
                        _bring_window_to_front(window)
            except Exception as exc:
                logger.debug(f"Activate event watcher stopped: {exc}", "DESKTOP")

        threading.Thread(target=_watch_activate_event, daemon=True, name="ARIA-ActivateWatcher").start()

    def _raise_quick_overlay():
        try:
            _bring_window_to_front(window)
            window.evaluate_js("document.getElementById('command-input')?.focus(); window.AriaAtelier?.togglePalette?.(true);")
        except Exception:
            pass

    backend.set_hotkey_focus_callback(_raise_quick_overlay)

    def _destroy_window_hook() -> None:
        if closing_guard["started"]:
            return
        try:
            if tray_icon:
                tray_icon.stop()
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass

    def _on_window_closed():
        if closing_guard["started"]:
            return
        closing_guard["started"] = True
        lifecycle_manager.begin_shutdown("window_closed")
        _register_aria_webview_children()
        try:
            if tray_icon:
                tray_icon.stop()
        except Exception:
            pass
        try:
            backend.shutdown(reason="window_closed")
        except Exception:
            pass

    try:
        lifecycle_manager.register_shutdown_hook(
            f"webview_window:{id(window)}",
            _destroy_window_hook,
            priority=80,
            idle_reclaim=False,
        )
        window.events.closed += _on_window_closed
    except Exception:
        pass

    try:
        webview.start(
            on_loaded,
            window,
            gui="edgechromium",
            icon=str(icon_path) if icon_path is not None else None,
        )
    finally:
        closing_guard["started"] = True
        stop_activate_listener.set()
        _register_aria_webview_children()
        if tray_icon:
            try:
                tray_icon.stop()
            except Exception:
                pass
        backend.shutdown(reason="desktop_shell_exit")
        for wpid in list(webview_pids):
            try:
                lifecycle_manager.stop_process(wpid, wait_s=1.2, respect_lease=False)
            except Exception:
                pass


_SINGLE_INSTANCE_MUTEX_NAME = "Local\\ARIA_Desktop_SingleInstance_Mutex"


def _create_activate_event(name: str = _ACTIVATE_EVENT_NAME) -> Any:
    """Create auto-reset Win32 event so re-launching the icon focuses the running ARIA window."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateEventW.restype = ctypes.c_void_p
        return kernel32.CreateEventW(None, False, False, name) or None
    except Exception as exc:
        logger.debug(f"Could not create activate event: {exc}", "MAIN")
        return None


def _signal_existing_instance(name: str = _ACTIVATE_EVENT_NAME) -> bool:
    """Ask the already-running ARIA instance to restore and focus its window."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.AllowSetForegroundWindow.argtypes = [ctypes.c_uint32]
        user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
    except Exception:
        pass
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.OpenEventW.restype = ctypes.c_void_p
        kernel32.SetEvent.argtypes = [ctypes.c_void_p]
        kernel32.SetEvent.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenEventW(0x0002, False, name)  # EVENT_MODIFY_STATE
        if not handle:
            return False
        try:
            return bool(kernel32.SetEvent(handle))
        finally:
            kernel32.CloseHandle(handle)
    except Exception as exc:
        logger.debug(f"Could not signal existing instance: {exc}", "MAIN")
        return False


def _close_win32_handle(handle: Any) -> None:
    if os.name == "nt" and handle and handle is not True:
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle(handle)
        except Exception as exc:
            logger.debug(f"Failed closing Win32 handle: {exc}", "MAIN")


def _show_error_dialog(message: str) -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, 0x10)  # MB_ICONERROR
        except Exception:
            pass


def _acquire_single_instance_mutex() -> Any:
    """Prevent launching duplicate desktop instances that race SQLite, VRAM, and global hotkeys."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, _SINGLE_INSTANCE_MUTEX_NAME)
        last_err = ctypes.get_last_error()
        if not handle:
            logger.warning(f"Single-instance mutex creation failed (winerr={last_err})", "MAIN")
            return True
        if last_err == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle(handle)
            return None
        return handle
    except Exception as exc:
        logger.warning(f"Single-instance mutex check error: {exc}", "MAIN")
        return True


def _release_single_instance_mutex(handle: Any) -> None:
    if os.name == "nt" and handle and handle is not True:
        try:
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle(handle)
        except Exception as exc:
            logger.debug(f"Failed closing single-instance mutex: {exc}", "MAIN")


def main() -> None:
    _ensure_windowless_stdio()
    parser = argparse.ArgumentParser(description="ARIA Local Autonomous Intelligence")
    parser.add_argument("--server-only", action="store_true", help="Run headless HTTP/SSE backend only")
    parser.add_argument("--smoke-window", action="store_true", help="Open native WebView2 window, verify DOM, and close")
    parser.add_argument("--port", type=int, default=0, help="Override local server port")
    parser.add_argument("--allow-multiple", action="store_true", help="Bypass single-instance desktop mutex")
    args = parser.parse_args()

    if args.port != 0 and not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535 (or 0 to auto-select).")

    if not args.server_only:
        _set_windows_app_id()

    mutex_handle: Any = None
    activate_event: Any = None
    if not args.server_only and not args.allow_multiple:
        mutex_handle = _acquire_single_instance_mutex()
        if mutex_handle is None:
            if _signal_existing_instance():
                logger.info("ARIA is already running; signaled existing window to focus.", "MAIN")
                return
            msg = "ARIA is already running on this computer. Switch to the existing ARIA window or system tray icon."
            logger.warning(msg, "MAIN")
            if os.name == "nt":
                try:
                    import ctypes
                    ctypes.windll.user32.MessageBoxW(0, msg, APP_NAME, 0x40)
                except Exception:
                    pass
            return
        activate_event = _create_activate_event()

    port = args.port or find_available_port()
    srv = _start_embedded_server(port)
    lifecycle_manager.install_exit_handlers(
        on_exit_cb=lambda reason: (backend.shutdown(reason=reason), srv.shutdown())
    )
    logger.info(f"ARIA backend running on http://{SERVER_HOST}:{port}", "MAIN")

    if args.server_only:
        try:
            while not srv.wait_stopped(timeout=0.35):
                if not lifecycle_manager.is_accepting_tasks and not lifecycle_manager.is_shutting_down:
                    break
        except KeyboardInterrupt:
            pass
        finally:
            backend.shutdown(reason="server_only_exit")
            srv.shutdown()
        return

    try:
        _run_desktop_shell(port, smoke_window=args.smoke_window, activate_event=activate_event)
    finally:
        backend.shutdown(reason="main_exit")
        srv.shutdown()
        _close_win32_handle(activate_event)
        _release_single_instance_mutex(mutex_handle)


if __name__ == "__main__":
    _ensure_windowless_stdio()
    try:
        main()
    except SystemExit:
        raise
    except Exception as _exc:
        import traceback

        _tb = traceback.format_exc()
        try:
            logger.error(f"Fatal startup error: {_exc}\n{_tb}", "MAIN")
        except Exception:
            pass
        if "--server-only" not in sys.argv:
            from config import LOGS_DIR

            _show_error_dialog(
                f"ARIA could not start.\n\n{_exc}\n\nDetails were logged to:\n{LOGS_DIR / 'aria.log'}"
            )
        raise

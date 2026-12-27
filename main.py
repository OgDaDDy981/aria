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


def _create_tray_image() -> Image.Image:
    """Create crisp ARIA obsidian/champagne geometric emblem icon in memory."""
    ico_path = WEB_DIR / "aria_icon.ico"
    if not ico_path.exists():
        ico_path = PROJECT_DIR / "web" / "aria_icon.ico"
    if ico_path.exists():
        try:
            return Image.open(ico_path)
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (21, 20, 17, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, outline=(210, 180, 140, 255), width=3)
    draw.polygon([(32, 14), (48, 48), (40, 48), (32, 30), (24, 48), (16, 48)], fill=(241, 235, 223, 255))
    draw.rectangle([26, 38, 38, 42], fill=(210, 180, 140, 255))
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


def _run_desktop_shell(port: int, smoke_window: bool = False) -> None:
    import webview
    from webview.dom import DOMEventHandler

    url = f"http://{SERVER_HOST}:{port}/"
    window_ref: dict = {}
    bridge = DesktopBridge(window_ref)
    tray_icon = None

    window = webview.create_window(
        title=APP_NAME,
        url=url,
        width=WINDOW_WIDTH,
        height=WINDOW_HEIGHT,
        min_size=(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
        background_color="#141614",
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

    def _raise_quick_overlay():
        try:
            window.show()
            window.restore()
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
        webview.start(on_loaded, window, gui="edgechromium")
    finally:
        closing_guard["started"] = True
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
    parser = argparse.ArgumentParser(description="ARIA Local Autonomous Intelligence")
    parser.add_argument("--server-only", action="store_true", help="Run headless HTTP/SSE backend only")
    parser.add_argument("--smoke-window", action="store_true", help="Open native WebView2 window, verify DOM, and close")
    parser.add_argument("--port", type=int, default=0, help="Override local server port")
    parser.add_argument("--allow-multiple", action="store_true", help="Bypass single-instance desktop mutex")
    args = parser.parse_args()

    if args.port != 0 and not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535 (or 0 to auto-select).")

    mutex_handle: Any = None
    if not args.server_only and not args.allow_multiple:
        mutex_handle = _acquire_single_instance_mutex()
        if mutex_handle is None:
            msg = "ARIA is already running on this computer. Switch to the existing ARIA window or system tray icon."
            logger.warning(msg, "MAIN")
            if os.name == "nt":
                try:
                    import ctypes
                    ctypes.windll.user32.MessageBoxW(0, msg, APP_NAME, 0x40)
                except Exception:
                    pass
            return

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
        _run_desktop_shell(port, smoke_window=args.smoke_window)
    finally:
        backend.shutdown(reason="main_exit")
        srv.shutdown()
        _release_single_instance_mutex(mutex_handle)


if __name__ == "__main__":
    main()

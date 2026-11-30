"""
ARIA — Native Windows Desktop Application Entry Point (v5.0)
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

from config import APP_NAME, MIN_WINDOW_HEIGHT, MIN_WINDOW_WIDTH, PROJECT_DIR, SERVER_HOST, WINDOW_HEIGHT, WINDOW_WIDTH
from memory.logger import logger
from server import app, backend, find_available_port


def _create_tray_image() -> Image.Image:
    """Create crisp ARIA obsidian/champagne geometric emblem icon in memory."""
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


def _start_embedded_server(port: int) -> Any:
    from werkzeug.serving import make_server
    srv = make_server(SERVER_HOST, port, app, threaded=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True, name="ARIA-HTTP")
    t.start()
    return srv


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
        background_color="#151411",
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

    def on_loaded(win):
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
                icon.stop()
                try:
                    window.destroy()
                except Exception:
                    pass

            menu = pystray.Menu(
                pystray.MenuItem("Open ARIA", _show, default=True),
                pystray.MenuItem("Emergency Stop", lambda i, it: backend.emergency_stop()),
                pystray.MenuItem("Quit ARIA", _quit),
            )
            tray_icon = pystray.Icon("ARIA", _create_tray_image(), "ARIA Desktop Intelligence", menu)
            tray_icon.run_detached()
        except Exception as e:
            logger.warning(f"Tray initialization skipped: {e}", "DESKTOP")

    _start_tray()

    try:
        webview.start(on_loaded, window, gui="edgechromium")
    finally:
        if tray_icon:
            try:
                tray_icon.stop()
            except Exception:
                pass
        backend.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description="ARIA Local Autonomous Intelligence")
    parser.add_argument("--server-only", action="store_true", help="Run headless HTTP/SSE backend only")
    parser.add_argument("--smoke-window", action="store_true", help="Open native WebView2 window, verify DOM, and close")
    parser.add_argument("--port", type=int, default=0, help="Override local server port")
    args = parser.parse_args()

    port = args.port or find_available_port()
    srv = _start_embedded_server(port)
    logger.info(f"ARIA backend running on http://{SERVER_HOST}:{port}", "MAIN")

    if args.server_only:
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass
        finally:
            backend.shutdown()
            srv.shutdown()
        return

    try:
        _run_desktop_shell(port, smoke_window=args.smoke_window)
    finally:
        backend.shutdown()
        srv.shutdown()


if __name__ == "__main__":
    main()

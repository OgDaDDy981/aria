"""Tier B Offline Playwright Integration: Math Engine Parity, Generalized Explorer UI & Stream Isolation."""
from __future__ import annotations

import json
import mimetypes
import queue
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.canvas_schema import SafeMathExpression, validate_visual_component


class _MockAriaUIState:
    """Thread-safe controller for mock /api/chat and /api/task/<id>/stream SSE events."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.task_counter = 0
        self.streams: dict[str, queue.Queue[dict[str, Any] | None]] = {}
        self.conversations: dict[str, dict[str, Any]] = {}
        self.chat_requests: list[dict[str, Any]] = []
        self.cancelled_tasks: list[str] = []

    def create_task(self, cmd: str, conv_id: str) -> tuple[str, str]:
        with self.lock:
            self.task_counter += 1
            tid = f"mock-task-{self.task_counter}"
            cid = conv_id or f"mock-conv-{self.task_counter}"
            self.streams[tid] = queue.Queue()
            conv = self.conversations.setdefault(
                cid,
                {"id": cid, "title": cmd[:40], "updated_at": time.time(), "messages": []},
            )
            conv["messages"].append({"id": f"u-{self.task_counter}", "role": "user", "content": cmd})
            self.chat_requests.append({"task_id": tid, "conversation_id": cid, "command": cmd})
            return tid, cid

    def push_event(self, task_id: str, payload: dict[str, Any]) -> None:
        q = self.streams.get(task_id)
        if q is not None:
            q.put(payload)

    def close_stream(self, task_id: str) -> None:
        q = self.streams.get(task_id)
        if q is not None:
            q.put(None)


def _start_mock_web_server(state: _MockAriaUIState) -> tuple[ThreadingHTTPServer, int]:
    web_root = (ROOT / "web").resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path.startswith("/api/task_stream/") or (path.startswith("/api/task/") and path.endswith("/stream")):
                parts = path.strip("/").split("/")
                tid = parts[2] if len(parts) >= 3 else ""
                q = state.streams.get(tid)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                if q is None:
                    return
                while True:
                    try:
                        item = q.get(timeout=10.0)
                    except queue.Empty:
                        break
                    if item is None:
                        break
                    chunk = f"data: {json.dumps(item)}\n\n".encode("utf-8")
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except OSError:
                        break
                return

            if path == "/api/status":
                self._send_json(
                    200,
                    {
                        "ollama_running": True,
                        "active_model": "qwen3.5:4b",
                        "profile": "balanced",
                        "ram_percent": 42,
                        "vram_percent": 38,
                        "cpu_percent": 15,
                        "installed_models": [{"name": "qwen3.5:4b", "size_gb": 3.2}],
                        "running_task_id": None,
                        "first_run": False,
                    },
                )
                return
            if path == "/api/preferences":
                self._send_json(
                    200,
                    {
                        "theme": "obsidian",
                        "onboarding_completed": True,
                        "active_model": "qwen3.5:4b",
                        "profile": "balanced",
                    },
                )
                return
            if path == "/api/onboarding/check":
                self._send_json(200, {"completed": True, "ollama_online": True, "installed_models": ["qwen3.5:4b"]})
                return
            if path == "/api/companion/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                except OSError:
                    pass
                return
            if path == "/api/conversations":
                self._send_json(200, {"conversations": list(state.conversations.values())})
                return
            if path.startswith("/api/conversations/"):
                cid = path.rsplit("/", 1)[-1]
                conv = state.conversations.get(cid, {"id": cid, "title": "", "messages": []})
                self._send_json(200, conv)
                return
            if path == "/api/workflows":
                self._send_json(200, {"workflows": []})
                return
            if path == "/api/artifacts":
                self._send_json(200, {"artifacts": []})
                return
            if path == "/api/memory":
                self._send_json(200, {"memories": []})
                return
            if path.startswith("/api/"):
                self._send_json(200, {})
                return

            rel = "index.html" if path == "/" else path.lstrip("/")
            target = (web_root / rel).resolve()
            if not str(target).startswith(str(web_root)) or not target.is_file():
                self.send_response(404)
                self.end_headers()
                return
            ctype, _ = mimetypes.guess_type(str(target))
            if not ctype:
                if target.suffix == ".js":
                    ctype = "application/javascript"
                elif target.suffix == ".svg":
                    ctype = "image/svg+xml"
                elif target.suffix == ".woff2":
                    ctype = "font/woff2"
                else:
                    ctype = "application/octet-stream"
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                body = {}
            path = urlparse(self.path).path

            if path == "/api/chat":
                cmd = str(body.get("command") or "")
                cid = str(body.get("conversation_id") or "")
                tid, cid = state.create_task(cmd, cid)
                self._send_json(200, {"task_id": tid, "conversation_id": cid, "status": "queued"})
                return

            if path == "/api/onboarding/check":
                self._send_json(200, {"completed": True, "ollama_online": True, "installed_models": ["qwen3.5:4b"]})
                return
            if path == "/api/companion/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                except OSError:
                    pass
                return
            if path == "/api/conversations":
                with state.lock:
                    cid = f"mock-conv-new-{len(state.conversations) + 1}"
                    conv = {"id": cid, "title": str(body.get("title") or "New Chat"), "updated_at": time.time(), "messages": []}
                    state.conversations[cid] = conv
                self._send_json(200, {"conversation": conv})
                return

            if path == "/api/cancel" or (path.startswith("/api/task/") and path.endswith("/cancel")):
                if path == "/api/cancel":
                    with state.lock:
                        tid = state.chat_requests[-1]["task_id"] if state.chat_requests else ""
                else:
                    parts = path.strip("/").split("/")
                    tid = parts[2] if len(parts) >= 4 else ""
                if tid:
                    state.cancelled_tasks.append(tid)
                    state.push_event(tid, {"type": "task_cancelled", "task_id": tid, "cancelled": True})
                self._send_json(200, {"ok": True, "task_id": tid})
                return

            self._send_json(200, {"ok": True})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def _launch_offline_page(pw: Any, port: int):
    external_urls: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    from core.studio_pdf import launch_headless_chromium
    browser = launch_headless_chromium(pw)
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()

    def _route_guard(route: Any) -> None:
        url = route.request.url
        if url.startswith(f"http://127.0.0.1:{port}/") or url.startswith(("data:", "blob:")):
            route.continue_()
        else:
            external_urls.append(url)
            route.abort()

    page.route("**/*", _route_guard)
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )
    page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
    page.wait_for_function("() => Boolean(window.AriaCanvasWidgets && window.AriaCanvas)")
    onboard = page.locator("#modal-onboarding")
    if onboard.is_visible():
        btn_later = page.locator("#btn-onboard-later")
        if btn_later.is_visible():
            btn_later.click()
        else:
            page.evaluate("() => document.getElementById('modal-onboarding')?.classList.add('hidden')")
    return browser, page, external_urls, console_errors, page_errors


class TestOfflinePlaywrightMathAndIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.state = _MockAriaUIState()
        cls.srv, cls.port = _start_mock_web_server(cls.state)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_js_vs_python_safe_math_expression_parity(self) -> None:
        from playwright.sync_api import sync_playwright

        cases = [
            {
                "expr": "-x^2",
                "var": "x",
                "params": {},
                "xs": [-3.0, -1.0, 0.0, 2.0, 4.0],
            },
            {
                "expr": "(-x)^2",
                "var": "x",
                "params": {},
                "xs": [-3.0, -1.0, 0.0, 2.0, 4.0],
            },
            {
                "expr": "2^3^2",
                "var": "x",
                "params": {},
                "xs": [0.0, 1.0],
            },
            {
                "expr": "1e-3 * T + 2.5e+2",
                "var": "T",
                "params": {},
                "xs": [100.0, 300.0, 500.0],
            },
            {
                "expr": "n * R * T / P",
                "var": "T",
                "params": {"n": 2.0, "R": 8.314, "P": 101.325},
                "xs": [200.0, 273.15, 373.15],
            },
            {
                "expr": "1e-4 * sin(x)",
                "var": "x",
                "params": {},
                "xs": [0.0, 1.57079632679, 3.14159265359],
            },
        ]

        with sync_playwright() as pw:
            browser, page, ext_urls, c_errs, p_errs = _launch_offline_page(pw, self.port)
            try:
                for case in cases:
                    py_fn = SafeMathExpression(
                        case["expr"],
                        variable=case["var"],
                        extra_vars=set(case["params"].keys()),
                    )
                    js_vals = page.evaluate(
                        """(c) => {
                            const fn = window.AriaCanvasWidgets.compileSafeExpr(
                                c.expr, Object.keys(c.params), c.var
                            );
                            return c.xs.map(x => fn(x, c.params));
                        }""",
                        case,
                    )
                    for x, js_val in zip(case["xs"], js_vals):
                        py_val = py_fn.eval({**case["params"], case["var"]: x})
                        self.assertIsNotNone(py_val, f"Python eval returned None for {case['expr']} at {x}")
                        self.assertIsNotNone(js_val, f"JS eval returned None/NaN for {case['expr']} at {x}")
                        self.assertAlmostEqual(
                            float(js_val),
                            float(py_val),
                            places=7,
                            msg=f"Parity mismatch for {case['expr']} ({case['var']}={x}): js={js_val} py={py_val}",
                        )
            finally:
                browser.close()

        self.assertEqual(ext_urls, [])
        self.assertEqual(c_errs, [])
        self.assertEqual(p_errs, [])

    def test_extended_generalized_explorer_and_tiny_scale_rendering(self) -> None:
        from playwright.sync_api import sync_playwright

        ideal_gas_comp = {
            "id": "w_ideal_gas",
            "type": "interactive_widget",
            "title": "Ideal Gas Volume vs Temperature",
            "data": {
                "widget_type": "function_explorer",
                "variable": "T",
                "expression": "n * R * T / P",
                "expressions": [
                    {"expr": "n * R * T / P", "label": "Ideal V(T)"},
                    {"expr": "0.95 * n * R * T / P + 5", "label": "Offset Curve"},
                ],
                "x_min": 200.0,
                "x_max": 500.0,
                "x_label": "Temperature",
                "y_label": "Volume",
                "x_unit": "K",
                "y_unit": "L",
                "constants": {"R": {"value": 8.314, "unit": "kPa*L/(mol*K)"}},
                "parameters": [
                    {"name": "n", "label": "Moles (mol)", "min": 0.5, "max": 10.0, "step": 0.5, "default": 2.0},
                    {"name": "P", "label": "Pressure (kPa)", "min": 50.0, "max": 300.0, "step": 5.0, "default": 101.325},
                ],
                "derived_values": [
                    {"label": "V at 273.15 K", "expr": "n * R * 273.15 / P", "unit": "L"}
                ],
                "selected_points": [{"x": 273.15, "label": "0°C"}],
                "assumptions": ["Assumes ideal non-interacting gas molecules"],
            },
        }
        ok, norm_gas, err = validate_visual_component(ideal_gas_comp)
        self.assertTrue(ok, err)

        tiny_comp = {
            "id": "w_tiny",
            "type": "interactive_widget",
            "title": "Micro-Amplitude Sine",
            "data": {
                "widget_type": "function_explorer",
                "variable": "x",
                "expression": "a * 1e-4 * sin(x)",
                "x_min": 0.0,
                "x_max": 6.283185,
                "x_unit": "rad",
                "y_unit": "V",
                "parameters": [
                    {"name": "a", "label": "Gain", "min": 0.5, "max": 5.0, "step": 0.5, "default": 1.0},
                ],
            },
        }
        ok2, norm_tiny, err2 = validate_visual_component(tiny_comp)
        self.assertTrue(ok2, err2)

        with sync_playwright() as pw:
            browser, page, ext_urls, c_errs, p_errs = _launch_offline_page(pw, self.port)
            try:
                page.evaluate(
                    """([gasSpec, tinySpec]) => {
                        document.getElementById('empty-welcome')?.classList.add('hidden');
                        const list = document.getElementById('messages-list');
                        const h1 = document.createElement('div');
                        const h2 = document.createElement('div');
                        list.appendChild(h1);
                        list.appendChild(h2);
                        window.AriaCanvasWidgets.renderWidget(h1, 'function_explorer', gasSpec.data);
                        window.AriaCanvasWidgets.renderWidget(h2, 'function_explorer', tinySpec.data);
                    }""",
                    [norm_gas, norm_tiny],
                )

                # Verify first widget rendered constants, multi-series legend, units, derived value, selected point
                first_host = page.locator("#messages-list > div").nth(0)
                self.assertGreaterEqual(first_host.locator(".fe-const-chip").count(), 1)
                self.assertIn("kPa*L/(mol*K)", first_host.locator(".fe-const-chip").first.inner_text())
                self.assertGreaterEqual(first_host.locator(".fe-legend").count(), 1)
                self.assertEqual(first_host.locator(".fe-curve").count(), 2)
                self.assertGreaterEqual(first_host.locator(".fe-sel-dot").count(), 1)

                svg_text = first_host.locator("svg").first.text_content() or ""
                self.assertIn("K", svg_text)
                self.assertIn("L", svg_text)

                dv0_before = first_host.locator(".fe-t-dv-0").inner_text().strip()
                self.assertIn("44.8", dv0_before)
                d_before = first_host.locator(".fe-curve").nth(1).get_attribute("d")

                # Drag n slider from 2.0 -> 4.0 and verify live derived_values, SVG ticks, and offset curve update
                first_host.locator('.fe-rng[data-param="n"]').evaluate(
                    "el => { el.value = '4'; el.dispatchEvent(new Event('input', {bubbles:true})); }"
                )
                dv0_after = first_host.locator(".fe-t-dv-0").inner_text().strip()
                svg_text_after = first_host.locator("svg").first.text_content() or ""
                d_after = first_host.locator(".fe-curve").nth(1).get_attribute("d")
                self.assertIn("89.6", dv0_after)
                self.assertNotEqual(svg_text, svg_text_after)
                self.assertNotEqual(d_before, d_after)

                # Verify tiny 1e-4 sine wave adapts Y-axis and is NOT squashed flat (< 5px)
                second_host = page.locator("#messages-list > div").nth(1)
                bbox = second_host.locator(".fe-curve").first.bounding_box()
                self.assertIsNotNone(bbox)
                self.assertGreater(bbox["height"], 25.0, f"1e-4 amplitude squashed flat: bbox={bbox}")
            finally:
                browser.close()

        self.assertEqual(ext_urls, [])
        self.assertEqual(c_errs, [])
        self.assertEqual(p_errs, [])

    def test_connect_task_stream_ignores_late_events_from_superseded_task(self) -> None:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser, page, ext_urls, c_errs, p_errs = _launch_offline_page(pw, self.port)
            try:
                # 1. User sends first prompt in initial conversation
                page.fill("#command-input", "First slow task")
                page.click("#btn-send")
                page.wait_for_timeout(150)
                self.assertGreaterEqual(len(self.state.chat_requests), 1)
                tid1 = self.state.chat_requests[-1]["task_id"]
                cid1 = self.state.chat_requests[-1]["conversation_id"]

                # Stream initial partial delta for task 1
                self.state.push_event(tid1, {"seq": 1, "type": "answer_started", "conversation_id": cid1})
                self.state.push_event(tid1, {"seq": 2, "type": "answer_delta", "conversation_id": cid1, "delta": "TASK1_EARLY "})
                page.wait_for_timeout(120)

                # 2. User switches to a New Chat while task 1 is still streaming in the background
                page.click("#btn-new-session")
                page.wait_for_timeout(150)

                # 3. Late delta and completion arrive from old tid1 while viewing New Chat
                self.state.push_event(tid1, {"seq": 3, "type": "answer_delta", "conversation_id": cid1, "delta": "LEAKED_OLD_MJO_DRIFT"})
                self.state.push_event(
                    tid1,
                    {
                        "seq": 4,
                        "type": "complete",
                        "task_id": tid1,
                        "conversation_id": cid1,
                        "status": "completed",
                        "success": True,
                        "final_output": "LEAKED_OLD_COMPLETE_OUTPUT",
                    },
                )
                self.state.close_stream(tid1)
                page.wait_for_timeout(200)

                # Send button MUST now be restored in the New Chat once background tid1 finished
                self.assertTrue(page.locator("#btn-send").is_visible(), "#btn-send stayed hidden after background task finished")

                # 4. Now submit prompt 2 in New Chat and verify clean isolated delivery
                page.fill("#command-input", "Second clean task")
                page.click("#btn-send")
                page.wait_for_timeout(150)
                tid2 = self.state.chat_requests[-1]["task_id"]
                cid2 = self.state.chat_requests[-1]["conversation_id"]
                self.assertNotEqual(tid1, tid2)
                self.assertNotEqual(cid1, cid2)

                self.state.push_event(tid2, {"seq": 1, "type": "answer_started", "conversation_id": cid2})
                self.state.push_event(tid2, {"seq": 2, "type": "answer_delta", "conversation_id": cid2, "delta": "CLEAN_NEW_RESPONSE"})
                self.state.push_event(
                    tid2,
                    {
                        "seq": 3,
                        "type": "complete",
                        "task_id": tid2,
                        "conversation_id": cid2,
                        "status": "completed",
                        "success": True,
                        "final_output": "CLEAN_NEW_RESPONSE",
                    },
                )
                self.state.close_stream(tid2)
                page.wait_for_timeout(200)

                messages_text = page.locator("#messages-list").inner_text()
                self.assertIn("CLEAN_NEW_RESPONSE", messages_text)
                self.assertNotIn("TASK1_EARLY", messages_text)
                self.assertNotIn("LEAKED_OLD_MJO_DRIFT", messages_text)
                self.assertNotIn("LEAKED_OLD_COMPLETE_OUTPUT", messages_text)
            finally:
                browser.close()

        self.assertEqual(ext_urls, [])
        self.assertEqual(p_errs, [])


if __name__ == "__main__":
    unittest.main()

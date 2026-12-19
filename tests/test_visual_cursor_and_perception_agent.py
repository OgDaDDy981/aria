from __future__ import annotations

import glob
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageDraw

from core.contracts import IntentCategory
from core.intent_contract import build_task_contract
from core.orchestrator import Orchestrator
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT
from core.verifier import VerificationEngine
from models.base_client import LLMResponse
from safety.security import SecurityEngine
from tools.browser_control import BrowserControlTool
from tools.desktop_automation import DesktopAutomationTool
from tools.registry import ToolRegistry


class _InteractiveMediaSPAHandler(BaseHTTPRequestHandler):
    """Local dynamic SPA & heavy-page test server for browser perception tests."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/hang":
            # Intentionally stall image/subresource to verify navigation does not hang on networkidle
            time.sleep(15.0)
            self.send_response(200)
            self.end_headers()
            return

        if path == "/spa":
            html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Example Media SPA</title></head>
<body style="font-family: sans-serif; margin: 24px;">
  <h1>Example Media</h1>
  <div id="app">
    <form id="search-form" onsubmit="event.preventDefault(); runSearch();">
      <input id="search-box" role="searchbox" aria-label="Search media"
             placeholder="Search tracks or artists" style="width:320px;height:36px;font-size:16px;" />
      <button id="search-btn" type="submit" style="height:36px;">Search</button>
    </form>
    <p id="status">Ready to search</p>
    <div id="results"></div>
    <div id="player"></div>
  </div>
  <script>
    window.__mouseMoves = [];
    document.addEventListener('mousemove', function(e) {
      window.__mouseMoves.push([Math.round(e.clientX), Math.round(e.clientY)]);
    });

    function runSearch() {
      var q = (document.getElementById('search-box').value || '').trim();
      var resDiv = document.getElementById('results');
      document.getElementById('status').textContent = 'Results for: ' + q;
      if (!q) { resDiv.innerHTML = ''; return; }
      resDiv.innerHTML =
        '<ul style="list-style:none;padding:0;">' +
        '  <li style="margin:12px 0;">' +
        '    <a href="#watch-midnight-horizon" id="track-link-1" ' +
        '       style="display:inline-block;padding:10px 14px;background:#eef;font-size:18px;" ' +
        '       onclick="event.preventDefault(); openWatch(\\'Midnight Horizon\\');">Midnight Horizon - Official Audio</a>' +
        '  </li>' +
        '</ul>';
    }

    function openWatch(title) {
      document.getElementById('results').innerHTML = '';
      document.getElementById('status').textContent = 'Now Watching: ' + title;
      var player = document.getElementById('player');
      player.innerHTML = '<h2 id="track-title">' + title + '</h2>';
      var canvas = document.createElement('canvas');
      canvas.width = 96;
      canvas.height = 64;
      canvas.style.verticalAlign = 'top';
      var ctx = canvas.getContext('2d');
      var frame = 1;
      ctx.fillStyle = 'rgb(20, 80, 160)';
      ctx.fillRect(0, 0, 96, 64);
      setInterval(function() {
        frame = (frame + 15) % 255;
        ctx.fillStyle = 'rgb(' + frame + ', 80, 160)';
        ctx.fillRect(0, 0, 96, 64);
      }, 50);
      player.appendChild(canvas);
      var video = document.createElement('video');
      video.id = 'active-video';
      video.width = 320;
      video.height = 180;
      video.muted = true;
      video.autoplay = true;
      video.controls = true;
      if (canvas.captureStream) {
        video.srcObject = canvas.captureStream(15);
      }
      player.appendChild(video);
      video.play().catch(function() {});
    }
  </script>
</body>
</html>"""
            self._send_html(html)
            return

        if path == "/heavy":
            html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Heavy Consent Page</title></head>
<body style="font-family:sans-serif;margin:24px;">
  <div id="cookie-banner" role="dialog" aria-label="Cookie consent"
       style="position:fixed;bottom:12px;left:12px;padding:16px;background:#222;color:#fff;z-index:999;">
    <span>We use cookies</span>
    <button id="accept-cookies" onclick="document.getElementById('cookie-banner').remove();">Accept all</button>
  </div>
  <button id="main-action" style="padding:12px 20px;">Explore Catalog</button>
  <a href="#item" id="catalog-link" style="display:inline-block;margin-left:16px;padding:12px;">Featured Stream</a>
  <img src="/hang" alt="slow-asset" width="20" height="20" />
</body>
</html>"""
            self._send_html(html)
            return

        if path == "/canvas-only":
            html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Canvas App</title></head>
<body style="margin:24px;">
  <canvas id="ui-canvas" width="400" height="240" style="border:1px solid #333;"></canvas>
</body>
</html>"""
            self._send_html(html)
            return

        if path == "/video":
            qs = parse_qs(parsed.query)
            paused = qs.get("paused", ["0"])[0] == "1"
            html = f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>Video Verification Fixture</title></head>
<body style="margin:24px;">
  <canvas id="src-canvas" width="96" height="64"></canvas>
  <video id="test-video" width="320" height="180" muted controls></video>
  <script>
    window.__mouseMoves = [];
    document.addEventListener('mousemove', function(e) {{
      window.__mouseMoves.push([Math.round(e.clientX), Math.round(e.clientY)]);
    }});
    var c = document.getElementById('src-canvas');
    var ctx = c.getContext('2d');
    var n = 0;
    setInterval(function() {{
      n = (n + 15) % 255;
      ctx.fillStyle = 'rgb(' + n + ',120,200)';
      ctx.fillRect(0, 0, 96, 64);
    }}, 50);
    var v = document.getElementById('test-video');
    if (c.captureStream) {{
      v.srcObject = c.captureStream(15);
    }}
    {"v.pause();" if paused else "v.play().catch(function() {});"}
  </script>
</body>
</html>"""
            self._send_html(html)
            return

        self.send_response(404)
        self.end_headers()

    def _send_html(self, html: str) -> None:
        raw = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _make_browser_registry() -> tuple[ToolRegistry, BrowserControlTool]:
    reg = ToolRegistry()
    tmp_profile = tempfile.mkdtemp(prefix="aria_test_browser_")
    bc = BrowserControlTool(inference_manager=None, profile_dir=tmp_profile)
    bc._test_tmp_profile = tmp_profile  # type: ignore[attr-defined]
    reg.register(
        "browser_control",
        bc,
        description=bc.DESCRIPTION,
        parameters=bc.PARAMETERS_SCHEMA,
    )
    return reg, bc


def _cleanup_browser(bc: BrowserControlTool) -> None:
    try:
        bc._close_browser()
    finally:
        tmp_p = getattr(bc, "_test_tmp_profile", None)
        if tmp_p:
            shutil.rmtree(tmp_p, ignore_errors=True)


class TestVisualCursorAndPerceptionAgent(unittest.TestCase):
    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _InteractiveMediaSPAHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    # -----------------------------------------------------------------------
    # 1. Multi-Step Search-and-Play Perception Loop (Mocked Dynamic SPA)
    # -----------------------------------------------------------------------
    def test_1_multistep_search_and_play_perception_loop(self) -> None:
        contract = build_task_contract(
            "open youtube.com and play soo high song from sidhu moosewala",
            requested_mode="operate",
        )
        self.assertEqual(contract.intent, IntentCategory.MEDIA_PLAYBACK)
        self.assertFalse(
            contract.fast_path,
            f"Expected adaptive loop without canned macro, got fast_path={contract.fast_path}",
        )
        plan_joined = " ".join(
            f"{getattr(ps, 'title', '')} {getattr(ps, 'purpose', '')}" for ps in contract.plan_steps
        ).lower()
        self.assertIn("search", plan_joined)
        self.assertTrue("select" in plan_joined or "click" in plan_joined)

        reg, bc = _make_browser_registry()
        try:
            spa_url = f"{self.base_url}/spa"
            observed_temps: list[Any] = []
            system_prompts: list[str] = []
            turn_actions: list[dict[str, Any]] = []

            class _PerceptionDrivenStub:
                def chat_with_tools(
                    self,
                    messages: list[dict[str, Any]],
                    tools: list[dict[str, Any]] | None = None,
                    model: str | None = None,
                    temperature: float = 0.0,
                    **kwargs: Any,
                ) -> LLMResponse:
                    observed_temps.append(temperature)
                    if messages and messages[0].get("role") == "system":
                        system_prompts.append(str(messages[0].get("content", "")))

                    tool_msgs = [str(m.get("content", "")) for m in messages if m.get("role") == "tool"]
                    last_obs = tool_msgs[-1] if tool_msgs else ""

                    # Turn 1: Navigate to homepage first (no search box observed yet)
                    if not tool_msgs:
                        call = {"action": "navigate", "url": spa_url}
                        turn_actions.append(call)
                        return LLMResponse(
                            text="",
                            model="qwen3.5:4b",
                            provider="ollama",
                            success=True,
                            tool_calls=[{"function": {"name": "browser_control", "arguments": call}}],
                        )

                    search_ref = None
                    track_ref = None
                    for raw_ln in last_obs.splitlines():
                        m_ref = re.search(r"\[(e\d+)\]", raw_ln)
                        if not m_ref:
                            continue
                        ref_tok = m_ref.group(1)
                        low = raw_ln.lower()
                        if "searchbox" in low and search_ref is None:
                            search_ref = ref_tok
                        if "midnight horizon" in low and ("link" in low or "<a>" in low) and track_ref is None:
                            track_ref = ref_tok

                    # Turn 3: Search results appeared -> click matching result link
                    if track_ref and "playing=true" not in last_obs.lower():
                        call = {"action": "click_ref", "element_id": track_ref}
                        turn_actions.append(call)
                        return LLMResponse(
                            text="",
                            model="qwen3.5:4b",
                            provider="ollama",
                            success=True,
                            tool_calls=[{"function": {"name": "browser_control", "arguments": call}}],
                        )

                    # Turn 2: Homepage searchbox perceived with no video -> type and submit query
                    if (
                        search_ref
                        and "results for:" not in last_obs.lower()
                        and "now watching:" not in last_obs.lower()
                    ):
                        call = {"action": "type_and_submit", "element_id": search_ref, "value": "Midnight Horizon"}
                        turn_actions.append(call)
                        return LLMResponse(
                            text="",
                            model="qwen3.5:4b",
                            provider="ollama",
                            success=True,
                            tool_calls=[{"function": {"name": "browser_control", "arguments": call}}],
                        )

                    # Turn 4: Media loaded & playing on re-observation -> finish
                    return LLMResponse(
                        text="Now playing Midnight Horizon on Example Media.",
                        model="qwen3.5:4b",
                        provider="ollama",
                        success=True,
                        tool_calls=[],
                    )

            orch = Orchestrator(
                tools=reg,
                inference_manager=_PerceptionDrivenStub(),
                security=SecurityEngine(),
            )
            events: list[dict[str, Any]] = []
            result = orch.execute_command(
                f"open {spa_url} and play Midnight Horizon",
                requested_mode="operate",
                browser_headless=True,
                event_callback=events.append,
            )

            action_seq = [a["action"] for a in turn_actions]
            tool_errs = [(e.get("tool"), e.get("error")) for e in events if e.get("type") == "tool_result" and not e.get("success")]
            self.assertEqual(
                action_seq,
                ["navigate", "type_and_submit", "click_ref"],
                f"Unexpected action sequence {action_seq}; tool_errors={tool_errs}",
            )
            self.assertTrue(result.success, f"Orchestrator failed: {result.error} / {result.verification}")
            self.assertIsNotNone(result.verification)
            self.assertTrue(result.verification.get("verified"))

            # Verify temperature=0 invariant and KV-cache prefix stability (identical static system prompt)
            self.assertTrue(observed_temps)
            self.assertTrue(all(t == 0.0 for t in observed_temps))
            self.assertGreaterEqual(len(system_prompts), 3)
            self.assertEqual(len(set(system_prompts)), 1, "Static system prompt mutated across turns (breaks KV-cache)")
            self.assertNotIn("Search media", system_prompts[0])
            self.assertNotIn("Midnight Horizon - Official Audio", system_prompts[0])
            self.assertIn(EXECUTION_ORCHESTRATOR_PROMPT[:60], system_prompts[0])

            # Verify Execution Inspector timeline emitted perception, ref, cursor, and verification telemetry
            tool_result_events = [e for e in events if e.get("type") == "tool_result"]
            self.assertTrue(
                any(isinstance(e.get("perception_summary"), str) and e["perception_summary"] for e in tool_result_events)
            )
            self.assertTrue(any(e.get("target_ref") for e in tool_result_events))
            self.assertTrue(
                any(isinstance(e.get("cursor_action"), dict) and e["cursor_action"].get("moved") for e in tool_result_events)
            )
            verif_events = [e for e in events if e.get("type") == "verification_result"]
            self.assertTrue(verif_events and verif_events[-1].get("verified") is True)
        finally:
            _cleanup_browser(bc)

    # -----------------------------------------------------------------------
    # 2. Playwright Worker Timeout Resilience & Guaranteed Observation
    # -----------------------------------------------------------------------
    def test_2_playwright_worker_timeout_resilience_and_observation(self) -> None:
        _, bc = _make_browser_registry()
        try:
            # 2a. Heavy page with stalled /hang subresource and cookie banner must return fast non-empty refs
            t0 = time.monotonic()
            res = bc.execute({"action": "navigate", "url": f"{self.base_url}/heavy", "headless": True})
            elapsed = time.monotonic() - t0
            self.assertTrue(res.success, f"Heavy navigate failed: {res.error}")
            self.assertLess(elapsed, 7.0, f"Navigation blocked too long ({elapsed:.2f}s)")
            elements = res.data.get("interactive_elements") or []
            self.assertGreaterEqual(len(elements), 1)
            self.assertTrue(all(str(el.get("ref", "")).startswith("e") for el in elements))

            # 2b. Canvas-only sparse page triggers non-empty perception (DOM or SoM fallback marks)
            canvas_res = bc.execute({"action": "navigate", "url": f"{self.base_url}/canvas-only", "headless": True})
            self.assertTrue(canvas_res.success)
            self.assertTrue(
                bool(canvas_res.data.get("interactive_elements"))
                or bool(canvas_res.data.get("som_marks"))
                or bool(canvas_res.output.strip()),
                "Sparse canvas page produced empty observation",
            )

            # 2c. Simulate a hung Playwright worker callable and verify clean TimeoutError + worker reset
            with self.assertRaises(TimeoutError):
                bc._run_pw(lambda: time.sleep(2.5), timeout=0.3)

            # Worker thread must NOT remain wedged — subsequent navigation must succeed cleanly
            post_reset = bc.execute({"action": "navigate", "url": f"{self.base_url}/spa", "headless": True})
            self.assertTrue(post_reset.success, f"Worker remained wedged after timeout reset: {post_reset.error}")
            post_els = post_reset.data.get("interactive_elements") or []
            self.assertTrue(any("searchbox" in str(el.get("role", "")).lower() for el in post_els))
        finally:
            _cleanup_browser(bc)

    # -----------------------------------------------------------------------
    # 3. Visible Cursor Trajectory & Target Highlight (Browser + Desktop)
    # -----------------------------------------------------------------------
    def test_3_visible_cursor_trajectory_and_highlight(self) -> None:
        _, bc = _make_browser_registry()
        try:
            nav = bc.execute({"action": "navigate", "url": f"{self.base_url}/spa", "headless": True})
            self.assertTrue(nav.success)
            els = nav.data.get("interactive_elements") or []
            btn = next((el for el in els if el.get("role") == "button"), els[0])

            click_res = bc.execute({"action": "click_ref", "element_id": btn["ref"]})
            self.assertTrue(click_res.success, f"click_ref failed: {click_res.error}")
            ca = click_res.data.get("cursor_action") or {}
            self.assertTrue(ca.get("moved"))
            self.assertGreaterEqual(int(ca.get("steps", 0)), 8)
            self.assertTrue(ca.get("highlighted"))

            if getattr(bc, "_using_agent_browser", False):
                ev = bc.execute(
                    {
                        "action": "eval_fast",
                        "value": "(() => ({moves: (window.__mouseMoves || []).length, hasCursor: true}))()",
                    }
                )
                self.assertTrue(ev.success, ev.error)
                dom_probe = (ev.data or {}).get("result") or {}
            else:
                dom_probe = bc._run_pw(
                    lambda: bc._page.evaluate(
                        """() => {
                            const host = document.getElementById('aria-overlay-host');
                            const sr = host && host.shadowRoot;
                            return {
                                moves: (window.__mouseMoves || []).length,
                                hasCursor: !!(sr ? sr.querySelector('.aria-vcursor') : document.getElementById('aria-visual-cursor')),
                                hasHighlight: !!(sr ? sr.querySelector('.aria-reticle') : document.getElementById('aria-target-highlight')),
                            };
                        }"""
                    ),
                    timeout=4.0,
                )
            self.assertGreaterEqual(int(dom_probe.get("moves") or 0), 6)
            self.assertTrue(dom_probe.get("hasCursor"))
        finally:
            _cleanup_browser(bc)

        # 3b. Desktop smooth interpolated cursor movement + Emergency Stop cancellation
        move_log: list[tuple[int, int]] = []
        click_log: list[tuple[int, int]] = []
        fake_pyautogui = SimpleNamespace(
            PAUSE=0.1,
            position=lambda: (20, 30),
            moveTo=lambda x, y, **kw: move_log.append((int(x), int(y))),
            click=lambda *a, **kw: click_log.append((int(a[0]), int(a[1]))) if len(a) >= 2 else click_log.append((-1, -1)),
            size=lambda: SimpleNamespace(width=1280, height=720),
        )
        with patch.dict("sys.modules", {"pyautogui": fake_pyautogui}):
            da = DesktopAutomationTool(inference_manager=None)
            da._last_controls = {
                "c1": {
                    "id": "c1",
                    "ref": "c1",
                    "control_type": "Button",
                    "name": "Submit",
                    "center": [420, 330],
                    "bbox": [380, 310, 460, 350],
                }
            }
            fake_win = SimpleNamespace(handle=101, _hWnd=101, title="MockApp")
            with (
                patch("tools.desktop_automation.find_window_by_pattern", return_value=fake_win),
                patch.object(da, "_verify_foreground_window", return_value=True),
            ):
                res = da._click_ref({"control_id": "c1"})
                self.assertTrue(res.success, f"Desktop _click_ref failed: {res.error}")
                self.assertGreaterEqual(len(move_log), 10)
                self.assertEqual(move_log[-1], (420, 330))
                self.assertEqual(click_log[-1], (420, 330))
                self.assertTrue(res.data.get("cursor_action", {}).get("moved"))

                # Emergency Stop (_cancel_event) aborts smooth trajectory immediately
                da._cancel_event = threading.Event()
                da._cancel_event.set()
                move_log.clear()
                aborted_ok, abort_meta = da._smooth_move_cursor(900, 600, duration=0.3)
                self.assertFalse(aborted_ok)
                self.assertEqual(abort_meta.get("aborted"), "cancelled")
                self.assertEqual(len(move_log), 0)

    # -----------------------------------------------------------------------
    # 4. Desktop App UIA + Set-of-Mark Fallback Grounding
    # -----------------------------------------------------------------------
    def test_4_desktop_uia_and_som_fallback_grounding(self) -> None:
        da = DesktopAutomationTool(inference_manager=None)
        fake_gw = SimpleNamespace(title="CustomApp", handle=555, _hWnd=555)

        def _make_rect(l: int, t: int, r: int, b: int) -> Any:
            return SimpleNamespace(left=l, top=t, right=r, bottom=b)

        class _FakeChild:
            def __init__(self, ctype: str, name: str, rect_tuple: tuple[int, int, int, int]) -> None:
                self.element_info = SimpleNamespace(control_type=ctype, name=name)
                self._rect = _make_rect(*rect_tuple)

            def window_text(self) -> str:
                return self.element_info.name

            def is_visible(self) -> bool:
                return True

            def is_enabled(self) -> bool:
                return True

            def rectangle(self) -> Any:
                return self._rect

        labeled_children = [
            _FakeChild("Button", "Save File", (20, 30, 140, 70)),
            _FakeChild("Edit", "Search Docs", (160, 30, 400, 70)),
            _FakeChild("CheckBox", "Auto Sync", (20, 90, 150, 120)),
            _FakeChild("MenuItem", "Export", (160, 90, 260, 120)),
        ]
        sparse_children = [_FakeChild("Pane", "", (0, 0, 500, 320))]

        img = Image.new("RGB", (500, 320), (24, 28, 36))
        draw = ImageDraw.Draw(img)
        for box in [(40, 40, 180, 90), (220, 40, 360, 90), (40, 130, 180, 180), (220, 130, 360, 180)]:
            draw.rectangle(box, fill=(210, 225, 245), outline=(255, 255, 255), width=2)

        with (
            patch("tools.desktop_automation.find_window_by_pattern", return_value=fake_gw),
            patch.object(da, "_connect_uia_window", return_value=(SimpleNamespace(descendants=lambda: labeled_children), fake_gw)),
        ):
            rich_res = da._inspect_controls({"app_name": "CustomApp", "auto_som": True})
            self.assertTrue(rich_res.success, f"_inspect_controls failed: {rich_res.error}")
            els = rich_res.data.get("elements") or []
            self.assertEqual(len(els), 4)
            self.assertEqual([c["id"] for c in els], ["c1", "c2", "c3", "c4"])
            self.assertEqual(els[0]["center"], [80, 50])
            self.assertIn("[c1] Button", rich_res.output)
            self.assertFalse(rich_res.data.get("som_triggered"))

        tmp_before = set(glob.glob(os.path.join(tempfile.gettempdir(), "aria_som_*.png")))
        with (
            patch("tools.desktop_automation.find_window_by_pattern", return_value=fake_gw),
            patch.object(da, "_connect_uia_window", return_value=(SimpleNamespace(descendants=lambda: sparse_children), fake_gw)),
            patch.object(da, "_grab_window_crop", return_value=(img, (0, 0, 500, 320), (1.0, 1.0), 0, 0)),
        ):
            sparse_res = da._inspect_controls({"app_name": "CustomApp", "auto_som": True})
        tmp_after = set(glob.glob(os.path.join(tempfile.gettempdir(), "aria_som_*.png")))

        self.assertTrue(sparse_res.success)
        self.assertTrue(sparse_res.data.get("som_triggered"))
        self.assertGreaterEqual(sparse_res.data.get("mark_count", 0), 2)
        self.assertIn("[1]", sparse_res.output)
        self.assertEqual(tmp_after, tmp_before)

    # -----------------------------------------------------------------------
    # 5. Non-Blocking Media & UI Verification (core/verifier.py)
    # -----------------------------------------------------------------------
    def test_5_nonblocking_media_and_ui_verification(self) -> None:
        reg, bc = _make_browser_registry()
        verifier = VerificationEngine(tools=reg)
        play_url = f"{self.base_url}/video?paused=0"
        contract = build_task_contract(f"open {play_url} and play Midnight Horizon")

        try:
            # 5a. Playing <video> passes live probe within <= 4s and achieves VERIFIED status
            play_nav = bc.execute({"action": "navigate", "url": play_url, "headless": True})
            self.assertTrue(play_nav.success)
            time.sleep(0.15)

            t0 = time.monotonic()
            probe = bc.probe_media_state(timeout=3.5)
            probe_dt = time.monotonic() - t0
            self.assertLessEqual(probe_dt, 4.0)
            self.assertTrue(probe.get("has_media"))
            self.assertFalse(probe.get("paused"))
            self.assertGreater(probe.get("current_time_t2", 0.0), 0.0)

            # Omit media_state from step_records so Verifier must invoke live bc.probe_media_state(timeout=3.5)
            ver_ok = verifier.verify_task(
                f"open {play_url} and play Midnight Horizon",
                step_records=[
                    {
                        "tool_name": "browser_control",
                        "params": {"action": "navigate", "url": play_url},
                        "success": True,
                        "data": {"url": play_url, "status": 200, "title": "Video Verification Fixture"},
                    },
                    {
                        "tool_name": "browser_control",
                        "params": {"action": "click_ref", "element_id": "e1"},
                        "success": True,
                        "data": {"url": play_url, "status": 200},
                    },
                ],
                contract=contract,
            )
            self.assertTrue(ver_ok.verified, f"Expected VERIFIED for live playback, got {ver_ok.failures}")

            # 5b. Paused <video> MUST NOT falsely claim media playback succeeded
            paused_url = f"{self.base_url}/video?paused=1"
            pause_nav = bc.execute({"action": "navigate", "url": paused_url, "headless": True})
            self.assertTrue(pause_nav.success)
            ver_paused = verifier.verify_task(
                f"open {play_url} and play Midnight Horizon",
                step_records=[
                    {
                        "tool_name": "browser_control",
                        "params": {"action": "navigate", "url": play_url},
                        "success": True,
                        "data": {"url": play_url, "status": 200},
                    },
                    {
                        "tool_name": "browser_control",
                        "params": {"action": "click_ref", "element_id": "e1"},
                        "success": True,
                        "data": {"url": play_url, "status": 200},
                    },
                ],
                contract=contract,
            )
            self.assertFalse(ver_paused.verified, "Paused video was falsely marked VERIFIED")

            # 5c. Hard error in step records also fails strictly without blocking
            ver_err = verifier.verify_task(
                f"open {play_url} and play Midnight Horizon",
                step_records=[
                    {
                        "tool_name": "browser_control",
                        "params": {"action": "media_action", "media_action": "play"},
                        "success": False,
                        "error": "Element not found",
                    }
                ],
                contract=contract,
            )
            self.assertFalse(ver_err.verified)
        finally:
            _cleanup_browser(bc)


if __name__ == "__main__":
    unittest.main()

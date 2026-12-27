from __future__ import annotations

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

from core.orchestrator import Orchestrator
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT
from core.verifier import VerificationEngine
from models.base_client import LLMResponse
from safety.security import SecurityEngine
from tools.browser_control import BrowserControlTool
from tools.desktop_automation import DesktopAutomationTool
from tools.registry import ToolRegistry


class _GenericMediaPortalHandler(BaseHTTPRequestHandler):
    """Generic multi-page web portal fixture (search, channel landing, tabs, dead card, watch player)."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/search":
            html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Search Results - ExamplePortal</title></head>
<body style="font-family:sans-serif;margin:20px;">
  <form onsubmit="event.preventDefault();">
    <input id="q" role="searchbox" aria-label="Search portal" value="DD News" style="width:260px;height:32px;" />
  </form>
  <h2>Results</h2>
  <div id="passive-wrap" tabindex="0" style="padding:12px;border:1px solid #ddd;margin:10px 0;">
    <a id="ch-link" href="/@DDNews" style="font-size:18px;font-weight:bold;">DD News Official Channel</a>
    <span style="margin-left:8px;color:#666;">Public Broadcaster Profile</span>
  </div>
  <div class="result-card" style="padding:12px;border:1px solid #ddd;margin:10px 0;">
    <a id="vid-link-direct" href="/watch?v=bulletin-101" style="font-size:18px;">Latest Morning News Bulletin</a>
    <span> 08:45 • 12K views</span>
  </div>
  <div id="dead-card" onclick="/* intentional non-navigating dead container */" style="padding:12px;background:#f5f5f5;margin:10px 0;cursor:pointer;">
    Promoted Static Box (no navigation)
  </div>
  <script>
    window.__mouseMoves = [];
    document.addEventListener('mousemove', function(e) {
      window.__mouseMoves.push([Math.round(e.clientX), Math.round(e.clientY)]);
    });
  </script>
</body>
</html>"""
            self._send_html(html)
            return

        if path == "/@DDNews":
            html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>@DDNews Channel Landing</title></head>
<body style="font-family:sans-serif;margin:20px;">
  <h1>DD News</h1>
  <nav role="navigation" aria-label="Channel tabs" style="margin:12px 0;">
    <div role="tablist" style="display:flex;gap:14px;">
      <a role="tab" href="/@DDNews" aria-selected="true">Home</a>
      <a role="tab" id="tab-videos" href="/@DDNews/videos">Videos</a>
      <a role="tab" href="/@DDNews/live">Live</a>
      <a role="tab" href="/@DDNews/posts">Posts</a>
    </div>
  </nav>
  <p>Select a tab or upload to watch.</p>
  <a id="ch-featured-profile" href="/channel/UC-ddnews-home">Channel About Info</a>
</body>
</html>"""
            self._send_html(html)
            return

        if path == "/@DDNews/videos":
            html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>DD News - Videos</title></head>
<body style="font-family:sans-serif;margin:20px;">
  <h1>DD News - Videos</h1>
  <nav role="tablist" style="display:flex;gap:14px;margin-bottom:16px;">
    <a role="tab" href="/@DDNews">Home</a>
    <a role="tab" href="/@DDNews/videos" aria-selected="true">Videos</a>
    <a role="tab" href="/@DDNews/live">Live</a>
  </nav>
  <div id="dead-container-on-videos" role="button" onclick="window.__noop = (window.__noop || 0) + 1;"
       style="padding:10px;border:1px solid #ccc;margin:8px 0;">
    Non-navigating Card Overlay
  </div>
  <article style="padding:10px;border:1px solid #ddd;">
    <a id="latest-video-item" href="/watch?v=dd-latest-900">Evening Headline Special - DD News</a>
    <span> 14:20 • 2 hours ago</span>
  </article>
</body>
</html>"""
            self._send_html(html)
            return

        if path == "/watch":
            qs = parse_qs(parsed.query)
            paused = qs.get("autoplay_blocked", ["0"])[0] == "1"
            vid = qs.get("v", ["dd-latest-900"])[0]
            html = f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>Evening Headline Special - DD News</title></head>
<body style="font-family:sans-serif;margin:20px;">
  <h1 data-media-title="1">Evening Headline Special ({vid})</h1>
  <div data-channel-owner="1">DD News</div>
  <div style="margin:12px 0;">
    <canvas id="frame-src" width="96" height="64" style="vertical-align:top;"></canvas>
    <video id="player" width="320" height="180" muted controls></video>
  </div>
  <button id="play-trigger" aria-label="Play video" onclick="startPlayer();"
          style="padding:10px 18px;font-size:16px;">Play</button>
  <script>
    window.__mouseMoves = [];
    document.addEventListener('mousemove', function(e) {{
      window.__mouseMoves.push([Math.round(e.clientX), Math.round(e.clientY)]);
    }});
    var c = document.getElementById('frame-src');
    var ctx = c.getContext('2d');
    var f = 1;
    ctx.fillStyle = 'rgb(40, 120, 200)';
    ctx.fillRect(0, 0, 96, 64);
    setInterval(function() {{
      f = (f + 12) % 255;
      ctx.fillStyle = 'rgb(' + f + ', 120, 200)';
      ctx.fillRect(0, 0, 96, 64);
    }}, 50);
    var v = document.getElementById('player');
    if (c.captureStream) {{
      v.srcObject = c.captureStream(15);
    }}
    function startPlayer() {{
      v.play().catch(function() {{}});
    }}
    {"v.pause();" if paused else "startPlayer();"}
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


def _make_isolated_browser() -> tuple[ToolRegistry, BrowserControlTool, str]:
    reg = ToolRegistry()
    tmp_dir = tempfile.mkdtemp(prefix="aria_media_nav_test_")
    bc = BrowserControlTool(inference_manager=None, profile_dir=tmp_dir)
    reg.register("browser_control", bc, description=bc.DESCRIPTION, parameters=bc.PARAMETERS_SCHEMA)
    return reg, bc, tmp_dir


def _cleanup_isolated_browser(bc: BrowserControlTool, tmp_dir: str) -> None:
    try:
        bc._close_browser()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


class TestMediaNavigationAndFastInspect(unittest.TestCase):
    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _GenericMediaPortalHandler)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    # -----------------------------------------------------------------------
    # 1. Non-Blocking Fast Media Inspection (< 0.2s on non-player pages)
    # -----------------------------------------------------------------------
    def test_1_fast_nonblocking_media_inspection_under_200ms(self) -> None:
        _, bc, tmp_dir = _make_isolated_browser()
        try:
            for route in ("/search", "/@DDNews"):
                nav = bc.execute({"action": "navigate", "url": f"{self.base_url}{route}", "headless": True})
                self.assertTrue(nav.success, f"Navigate failed on {route}: {nav.error}")
                self.assertFalse(nav.data.get("has_active_player"))

                t0 = time.monotonic()
                probe = bc.probe_media_state(timeout=3.5)
                dt_probe = time.monotonic() - t0
                self.assertLess(dt_probe, 0.2, f"probe_media_state on {route} took {dt_probe:.3f}s (>= 0.2s)")
                self.assertFalse(probe.get("has_media"))

                t1 = time.monotonic()
                mc_res = bc.execute({"action": "media_action", "media_action": "play"})
                dt_mc = time.monotonic() - t1
                self.assertLess(dt_mc, 0.2, f"media_action on {route} took {dt_mc:.3f}s (>= 0.2s)")
                self.assertFalse(mc_res.success)
                self.assertFalse((mc_res.data or {}).get("has_media"))
                self.assertFalse((mc_res.data or {}).get("has_active_player"))
                print(f"[timing {route}] probe_media_state={dt_probe*1000:.1f}ms media_action={dt_mc*1000:.1f}ms")
        finally:
            _cleanup_isolated_browser(bc, tmp_dir)

    # -----------------------------------------------------------------------
    # 2. Multi-Hop Channel-to-Video Navigation & Goal-True Completion
    # -----------------------------------------------------------------------
    def test_2_multihop_channel_to_video_navigation(self) -> None:
        reg, bc, tmp_dir = _make_isolated_browser()
        try:
            search_url = f"{self.base_url}/search"
            nav = bc.execute({"action": "navigate", "url": search_url, "headless": True})
            self.assertTrue(nav.success)

            els_search = nav.data.get("interactive_elements") or []
            ch_el = next((e for e in els_search if e.get("control_kind") == "channel_link"), None)
            self.assertIsNotNone(ch_el, f"Expected channel_link on /search, got: {els_search}")

            # Deliberately click the intermediate channel_link first -> must NOT mark app_state_achieved
            clk_ch = bc.execute({"action": "click_ref", "element_id": ch_el["id"]})
            self.assertTrue(clk_ch.success)
            self.assertTrue(clk_ch.data.get("navigated"))
            self.assertFalse(clk_ch.data.get("has_active_player"))
            self.assertNotEqual(
                clk_ch.data.get("evidence_level"),
                "app_state_achieved",
                "Intermediate channel landing must NOT be marked app_state_achieved",
            )
            self.assertEqual(clk_ch.data.get("evidence_level"), "intermediate_navigation")

            # Now run Orchestrator loop from the search URL visiting channel -> Videos tab -> playable_item -> player
            sys_prompts: list[str] = []
            temps: list[Any] = []
            actions_taken: list[str] = []

            class _MultiHopStub:
                def chat_with_tools(
                    self,
                    messages: list[dict[str, Any]],
                    tools: list[dict[str, Any]] | None = None,
                    model: str | None = None,
                    temperature: float = 0.0,
                    **kwargs: Any,
                ) -> LLMResponse:
                    temps.append(temperature)
                    if messages and messages[0].get("role") == "system":
                        sys_prompts.append(str(messages[0].get("content", "")))
                    tmsgs = [str(m.get("content", "")) for m in messages if m.get("role") == "tool"]
                    if not tmsgs:
                        actions_taken.append("navigate")
                        return LLMResponse(
                            text="", model="qwen3.5:4b", provider="ollama", success=True,
                            tool_calls=[{"function": {"name": "browser_control", "arguments": {"action": "navigate", "url": search_url}}}],
                        )
                    last_obs = tmsgs[-1]
                    if "has_active_player=true" in last_obs.lower() and "playing" in last_obs.lower():
                        return LLMResponse(text="Playing DD News bulletin.", model="qwen3.5:4b", provider="ollama", success=True, tool_calls=[])

                    # Simulate first landing on channel, then switching to Videos tab, then clicking playable item
                    def _find_ref(kind_pat: str, text_sub: str = "") -> str | None:
                        for ln in last_obs.splitlines():
                            m = re.match(r"^\s*(?:[+~]\s*)?\[(e\d+)\]\s+(\S+)\s+(.*)$", ln)
                            if not m:
                                continue
                            eid_m, kind_m, rest_m = m.group(1), m.group(2), m.group(3)
                            if kind_m == kind_pat and (not text_sub or text_sub.lower() in rest_m.lower()):
                                return eid_m
                        return None

                    if "search results" in last_obs.lower() or "dd news official channel" in last_obs.lower():
                        ch_id = _find_ref("channel_link")
                        if ch_id:
                            actions_taken.append("click_channel")
                            return LLMResponse(
                                text="", model="qwen3.5:4b", provider="ollama", success=True,
                                tool_calls=[{"function": {"name": "browser_control", "arguments": {"action": "click_ref", "element_id": ch_id}}}],
                            )

                    play_id = _find_ref("playable_item_link")
                    if play_id:
                        actions_taken.append("click_playable_item")
                        return LLMResponse(
                            text="", model="qwen3.5:4b", provider="ollama", success=True,
                            tool_calls=[{"function": {"name": "browser_control", "arguments": {"action": "click_ref", "element_id": play_id}}}],
                        )

                    tab_id = _find_ref("section_tab", "videos")
                    if tab_id:
                        actions_taken.append("click_videos_tab")
                        return LLMResponse(
                            text="", model="qwen3.5:4b", provider="ollama", success=True,
                            tool_calls=[{"function": {"name": "browser_control", "arguments": {"action": "click_ref", "element_id": tab_id}}}],
                        )

                    return LLMResponse(text="Done.", model="qwen3.5:4b", provider="ollama", success=True, tool_calls=[])

            events: list[dict[str, Any]] = []
            orch = Orchestrator(reg, _MultiHopStub(), SecurityEngine())
            res = orch.execute_command(
                f"open {search_url} and play the latest news video from DD news",
                requested_mode="operate",
                browser_headless=True,
                event_callback=events.append,
            )

            self.assertEqual(actions_taken, ["navigate", "click_channel", "click_videos_tab", "click_playable_item"])
            self.assertTrue(res.success, f"Multi-hop run failed: {res.error} / {res.verification}")
            self.assertTrue((res.verification or {}).get("verified"))
            self.assertTrue(temps and all(t == 0.0 for t in temps))
            self.assertEqual(len(set(sys_prompts)), 1, "System prompt must remain byte-identical for KV-cache")
            self.assertIn(EXECUTION_ORCHESTRATOR_PROMPT[:50], sys_prompts[0])

            # Verify Step Timeline telemetry emitted semantic target_kind and url_before -> url_after delta
            tr_evts = [e for e in events if e.get("type") == "tool_result"]
            self.assertTrue(any(e.get("target_kind") == "channel_link" for e in tr_evts))
            self.assertTrue(any(e.get("target_kind") == "playable_item_link" for e in tr_evts))
            self.assertTrue(any((e.get("post_click_delta") or {}).get("navigated") for e in tr_evts))
        finally:
            _cleanup_isolated_browser(bc, tmp_dir)

    # -----------------------------------------------------------------------
    # 3. Zero-Navigation Click Anti-Stall Guard
    # -----------------------------------------------------------------------
    def test_3_zero_navigation_dead_click_antistall_guard(self) -> None:
        reg, bc, tmp_dir = _make_isolated_browser()
        try:
            videos_url = f"{self.base_url}/@DDNews/videos"
            nav = bc.execute({"action": "navigate", "url": videos_url, "headless": True})
            self.assertTrue(nav.success)
            els = nav.data.get("interactive_elements") or []
            dead_el = next((e for e in els if "non-navigating card" in str(e.get("name") or "").lower()), None)
            play_el = next((e for e in els if e.get("control_kind") == "playable_item_link"), None)
            self.assertIsNotNone(dead_el, f"Expected dead interactive container test control, got {els}")
            self.assertIsNotNone(play_el, f"Expected playable_item_link, got {els}")

            # 3a. First click on non-navigating container honestly reports success=False, navigated=False, dead_click=True, DEAD CLICK NOTICE
            clk1 = bc.execute({"action": "click_ref", "element_id": dead_el["id"]})
            self.assertFalse(clk1.success)
            self.assertFalse(clk1.data.get("navigated"))
            self.assertFalse(clk1.data.get("has_active_player"))
            self.assertTrue(clk1.data.get("dead_click"))
            self.assertEqual(clk1.data.get("evidence_level"), "no_op_dead_click")
            self.assertIn("DEAD CLICK NOTICE", (clk1.output or "") + (clk1.error or ""))

            # 3b. Repeating the exact same dead ref on the same URL MUST be blocked immediately
            clk2 = bc.execute({"action": "click_ref", "element_id": dead_el["id"]})
            self.assertFalse(clk2.success)
            self.assertTrue(clk2.data.get("dead_click_blocked"))
            self.assertIn("DEAD CLICK BLOCKED", clk2.error)

            # 3c. Clicking the valid playable_item_link succeeds and reaches the active player
            clk_ok = bc.execute({"action": "click_ref", "element_id": play_el["id"]})
            self.assertTrue(clk_ok.success)
            self.assertTrue(clk_ok.data.get("navigated"))
            self.assertTrue(clk_ok.data.get("has_active_player"))
        finally:
            _cleanup_isolated_browser(bc, tmp_dir)

    # -----------------------------------------------------------------------
    # 4. Autoplay-Blocked Player Kickoff & Real Playback Verification
    # -----------------------------------------------------------------------
    def test_4_autoplay_blocked_player_kickoff_and_verification(self) -> None:
        reg, bc, tmp_dir = _make_isolated_browser()
        try:
            blocked_watch_url = f"{self.base_url}/watch?v=blocked-1&autoplay_blocked=1"

            class _PrematureDoneStub:
                def chat_with_tools(
                    self,
                    messages: list[dict[str, Any]],
                    tools: list[dict[str, Any]] | None = None,
                    model: str | None = None,
                    temperature: float = 0.0,
                    **kwargs: Any,
                ) -> LLMResponse:
                    tmsgs = [m for m in messages if m.get("role") == "tool"]
                    if not tmsgs:
                        return LLMResponse(
                            text="", model="qwen3.5:4b", provider="ollama", success=True,
                            tool_calls=[{"function": {"name": "browser_control", "arguments": {"action": "navigate", "url": blocked_watch_url}}}],
                        )
                    # Model stops right after landing on the paused player; Orchestrator must auto-kickoff Play!
                    return LLMResponse(text="Opened the player.", model="qwen3.5:4b", provider="ollama", success=True, tool_calls=[])

            events: list[dict[str, Any]] = []
            orch = Orchestrator(reg, _PrematureDoneStub(), SecurityEngine())
            res = orch.execute_command(
                f"open {blocked_watch_url} and play Evening Headline Special",
                requested_mode="operate",
                browser_headless=True,
                event_callback=events.append,
            )

            self.assertTrue(res.success, f"Autoplay-blocked kickoff failed: {res.error} / {res.verification}")
            self.assertTrue((res.verification or {}).get("verified"))
            actions = [str((s.get("params") or {}).get("action") or "") for s in (res.steps or [])]
            self.assertIn("media_action", actions, f"Expected automatic media_action kickoff, got {actions}")
            probe_after = bc.probe_media_state(timeout=3.5)
            self.assertTrue(probe_after.get("has_media"))
            self.assertFalse(probe_after.get("paused"))
            self.assertGreater(probe_after.get("current_time_t2", 0.0), 0.0)
        finally:
            _cleanup_isolated_browser(bc, tmp_dir)

    # -----------------------------------------------------------------------
    # 5. Semantic Snapshot Affordances & Smooth Cursor Trajectory (Browser + Desktop)
    # -----------------------------------------------------------------------
    def test_5_semantic_snapshot_affordances_and_smooth_cursor(self) -> None:
        _, bc, tmp_dir = _make_isolated_browser()
        try:
            nav = bc.execute({"action": "navigate", "url": f"{self.base_url}/search", "headless": True})
            self.assertTrue(nav.success)
            els = nav.data.get("interactive_elements") or []
            kinds_by_name = {str(e.get("name") or ""): e.get("control_kind") for e in els}

            self.assertEqual(kinds_by_name.get("Search portal"), "searchbox")
            self.assertEqual(kinds_by_name.get("DD News Official Channel"), "channel_link")
            self.assertEqual(kinds_by_name.get("Latest Morning News Bulletin"), "playable_item_link")
            # Passive container wrapping #ch-link without own href/role/onclick MUST be filtered out
            self.assertFalse(
                any("Public Broadcaster Profile" in k for k in kinds_by_name),
                f"Passive outer wrapper leaked into elements: {els}",
            )

            # Verify formatted observation distinguishes link types and exposes href paths
            self.assertIn("channel_link 'DD News Official Channel' href='/@DDNews'", nav.output)
            self.assertIn("playable_item_link 'Latest Morning News Bulletin' href='/watch?v=bulletin-101'", nav.output)

            # Smooth multi-step cursor movement + highlight when clicking playable item link
            play_el = next(e for e in els if e.get("control_kind") == "playable_item_link")
            clk = bc.execute({"action": "click_ref", "element_id": play_el["id"]})
            self.assertTrue(clk.success)
            ca = clk.data.get("cursor_action") or {}
            self.assertTrue(ca.get("moved"))
            self.assertGreaterEqual(int(ca.get("steps", 0)), 8)
            self.assertTrue(ca.get("highlighted"))
        finally:
            _cleanup_isolated_browser(bc, tmp_dir)

        # Confirm desktop UIA ref + cursor alignment remains intact
        move_log: list[tuple[int, int]] = []
        click_log: list[tuple[int, int]] = []
        fake_pyautogui = SimpleNamespace(
            PAUSE=0.1,
            position=lambda: (15, 20),
            moveTo=lambda x, y, **kw: move_log.append((int(x), int(y))),
            click=lambda *a, **kw: click_log.append((int(a[0]), int(a[1]))) if len(a) >= 2 else click_log.append((-1, -1)),
            size=lambda: SimpleNamespace(width=1280, height=720),
        )
        with patch.dict("sys.modules", {"pyautogui": fake_pyautogui}):
            da = DesktopAutomationTool(inference_manager=None)
            da._last_controls = {
                "c1": {"id": "c1", "ref": "c1", "control_type": "Button", "name": "Play", "center": [300, 240], "bbox": [260, 220, 340, 260]}
            }
            fake_win = SimpleNamespace(handle=202, _hWnd=202, title="PlayerApp")
            with (
                patch("tools.desktop_automation.find_window_by_pattern", return_value=fake_win),
                patch.object(da, "_verify_foreground_window", return_value=True),
            ):
                d_res = da._click_ref({"control_id": "c1"})
                self.assertTrue(d_res.success)
                self.assertEqual(d_res.data.get("target_ref"), "c1")
                self.assertGreaterEqual(len(move_log), 10)
                self.assertEqual(click_log[-1], (300, 240))


if __name__ == "__main__":
    unittest.main()

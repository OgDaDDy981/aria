"""
Opt-in real YouTube end-to-end integration test.

Run explicitly on a Windows 11 machine with internet access:
    set ARIA_RUN_LIVE_YOUTUBE=1
    .venv\\Scripts\\python.exe -m unittest tests.test_youtube_live_e2e -v

Optional environment overrides:
    ARIA_LIVE_YOUTUBE_QUERY   Search query (default: "Big Buck Bunny Blender Foundation")
    ARIA_LIVE_YOUTUBE_HEADED  Set to "1" to run with a visible managed browser window

This test NEVER assumes playback succeeded merely because a click was issued:
it handles consent screens, unavailable/age-restricted/bot-gated pages, pre-roll ads,
and verifies non-ad HTML5 `<video>` `currentTime` advancement empirically.
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_RUN_LIVE_YT = os.environ.get("ARIA_RUN_LIVE_YOUTUBE", "").strip() == "1"
_DEFAULT_QUERY = "Big Buck Bunny Blender Foundation"


def _detect_youtube_gate(obs: dict) -> str:
    """Return a clear gate reason if YouTube blocks automation (CAPTCHA/bot/unavailable), else ''."""
    url = str(obs.get("url") or "").lower()
    title = str(obs.get("title") or "").lower()
    text = str(obs.get("visible_text") or obs.get("text") or "").lower()
    combined = f"{url}\n{title}\n{text}"

    if "sorry/index" in url or "unusual traffic" in combined or "not a robot" in combined:
        return "YouTube presented an anti-bot/CAPTCHA verification gate."
    if "sign in to confirm you're not a bot" in combined or "sign in to confirm you’re not a bot" in combined:
        return "YouTube required sign-in bot verification."
    if any(
        marker in combined
        for marker in (
            "this video is unavailable",
            "video unavailable",
            "private video",
            "sign in to confirm your age",
            "this video has been removed",
        )
    ):
        return "Selected YouTube video is unavailable or age-restricted."
    return ""


@unittest.skipUnless(
    _RUN_LIVE_YT,
    "Opt-in live YouTube E2E test (set ARIA_RUN_LIVE_YOUTUBE=1 to run against real YouTube).",
)
class TestLiveYouTubeEndToEnd(unittest.TestCase):
    def test_real_youtube_search_select_and_verified_playback(self) -> None:
        from tools.browser_control import BrowserControlTool

        query = os.environ.get("ARIA_LIVE_YOUTUBE_QUERY", _DEFAULT_QUERY).strip() or _DEFAULT_QUERY
        headed = os.environ.get("ARIA_LIVE_YOUTUBE_HEADED", "").strip() == "1"
        t_meta = {
            "execution_mode": "isolated" if headed else "background",
            "control_mode": "isolated" if headed else "background",
            "enforce_visibility_policy": True,
            "allow_physical_input": False,
            "default_headless": not headed,
        }
        bc = BrowserControlTool()
        try:
            # 1. Navigate to real YouTube homepage (gracefully handle offline/network failures)
            nav = bc.execute({
                "action": "navigate",
                "url": "https://www.youtube.com/",
                "_trusted_meta": t_meta,
            })
            if not nav.success:
                err_low = str(nav.error or "").lower()
                if any(tok in err_low for tok in ("err_name_not_resolved", "err_internet_disconnected", "err_connection", "timed out", "timeout", "net::")):
                    self.skipTest(f"YouTube unreachable due to network error: {nav.error}")
                self.fail(f"Failed to open YouTube: {nav.error}")

            gate = _detect_youtube_gate(nav.data or {})
            if gate:
                self.skipTest(gate)

            # 2. Search on page (search_on_page dismisses common cookie/consent banners before typing)
            srch = bc.execute({
                "action": "search_on_page",
                "query": query,
                "_trusted_meta": t_meta,
            })
            self.assertTrue(srch.success, f"YouTube search failed: {srch.error}")
            srch_data = srch.data or {}
            gate = _detect_youtube_gate(srch_data)
            if gate:
                self.skipTest(gate)

            elems = srch_data.get("interactive_elements") or []
            playable = [
                el for el in elems
                if el.get("control_kind") == "playable_item_link"
                or "/watch?v=" in str(el.get("href") or "")
            ]
            if not playable:
                # Fall back to matching query keywords on anchor elements
                q_tokens = [tok for tok in query.lower().split() if len(tok) >= 3]
                playable = [
                    el for el in elems
                    if el.get("role") == "link"
                    and any(tok in str(el.get("name") or "").lower() for tok in q_tokens)
                ]
            self.assertTrue(playable, f"No playable YouTube search results found for {query!r}.")

            q_tokens = [tok for tok in query.lower().split() if len(tok) >= 3]
            chosen = next(
                (el for el in playable if sum(1 for tok in q_tokens if tok in str(el.get("name") or "").lower()) >= min(2, len(q_tokens))),
                playable[0],
            )
            chosen_ref = str(chosen.get("id") or "")
            self.assertTrue(chosen_ref, f"Selected YouTube result lacked element id: {chosen}")

            # 3. Select the video and verify navigation to watch page
            clicked = bc.execute({
                "action": "click",
                "element_id": chosen_ref,
                "_trusted_meta": t_meta,
            })
            self.assertTrue(clicked.success, f"Failed clicking YouTube result [{chosen_ref}]: {clicked.error}")
            clk_data = clicked.data or {}
            self.assertIn("youtube.com", str(clk_data.get("url") or "").lower())
            gate = _detect_youtube_gate(clk_data)
            if gate:
                self.skipTest(gate)

            # 4. Wait past initial buffering or pre-roll ads (bounded window) and verify real playback
            deadline = time.monotonic() + 35.0
            last_probe: dict = {}
            while time.monotonic() < deadline:
                # Ask media_control to skip any skippable ad or initiate playback if paused
                mc = bc.execute({
                    "action": "media_control",
                    "media_action": "play",
                    "_trusted_meta": t_meta,
                })
                mc_data = mc.data or {}
                if mc_data.get("playing_advancing") and not mc_data.get("ad_showing"):
                    last_probe = mc_data
                    break
                if mc_data.get("autoplay_blocked"):
                    self.fail(f"Browser blocked video playback: {mc_data}")

                probe = bc.probe_media_state(timeout=3.5)
                last_probe = probe
                if probe.get("playing_advancing") and not probe.get("ad_showing"):
                    break
                time.sleep(2.0)

            gate = _detect_youtube_gate(last_probe)
            if gate:
                self.skipTest(gate)
            if last_probe.get("ad_showing"):
                self.skipTest("YouTube pre-roll ad remained active beyond the bounded wait window; cannot assert main video advancement.")

            self.assertTrue(last_probe.get("has_media"), f"No HTML5 <video> player detected after clicking result: {last_probe}")
            self.assertFalse(last_probe.get("paused", True), f"Video stayed paused: {last_probe}")
            self.assertTrue(
                last_probe.get("playing_advancing"),
                f"YouTube video currentTime failed to advance (never assume click==playback): {last_probe}",
            )
            t1 = float(last_probe.get("current_time_t1") or 0.0)
            t2 = float(last_probe.get("current_time_t2") or 0.0)
            self.assertGreater(t2, t1, f"Expected advancing currentTime (t2 > t1), got {t1} -> {t2}")
        finally:
            bc.execute({"action": "close"})


if __name__ == "__main__":
    unittest.main()

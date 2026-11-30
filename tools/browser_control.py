"""
ARIA — Browser & Web Research Tool (v5.0)
Combines fast DuckDuckGo search (ddgs), lightweight HTTP page extraction,
and Playwright semantic browser automation using the system's existing Edge/Chrome
with an isolated ARIA automation profile (no duplicate Chromium download).
"""

from __future__ import annotations

import os
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from config import BROWSER_PROFILE_DIR, DOWNLOADS_DIR, SCREENSHOT_TEMP_DIR
from memory.logger import logger
from safety.security import Sandbox, wrap_untrusted_content
from tools.search_patterns import get_search_url
from tools.registry import ToolResult


class BrowserControlTool:
    DESCRIPTION = (
        "Search the web (search_extract), fetch and extract readable page text with URLs (extract_page), "
        "or drive a real browser via Playwright semantic locators (navigate, get_state, click, fill, press, "
        "search_and_select, media_control, download_file, close)."
    )
    CAPABILITIES = [
        "web_search", "page_extract", "navigate", "dom_inspect", "click", "fill",
        "search_and_select", "media_control", "download_file", "screenshot",
    ]
    SIDE_EFFECTS = "browser_navigation_and_media_playback"
    VERIFICATION_CAPABILITIES = ["http_status", "url_title", "dom_state", "media_playback_time_advance", "file_size"]
    SAFE_TO_RETRY = True

    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "search_extract", "extract_page", "open_url", "search_site",
                    "navigate", "get_state", "click", "fill", "press",
                    "search_and_select", "media_control", "download_file", "screenshot", "close",
                ],
                "description": "Browser action to perform.",
            },
            "query": {"type": "string", "description": "Exact search query or channel/creator name to preserve."},
            "url": {"type": "string", "description": "Target webpage or download URL."},
            "site": {"type": "string", "description": "Site name for search_site (e.g. github, youtube, wikipedia)."},
            "target_kind": {"type": "string", "enum": ["channel_video", "video", "link"], "description": "Entity selection target for search_and_select."},
            "media_action": {"type": "string", "enum": ["play", "pause", "resume", "mute", "unmute", "inspect"], "description": "Action for media_control."},
            "expected_channel": {"type": "string", "description": "Expected channel/publisher string to verify during media playback."},
            "browser_channel": {"type": "string", "description": "Preferred Chromium channel (chrome, msedge)."},
            "locator_type": {
                "type": "string",
                "enum": ["role", "text", "label", "placeholder", "selector"],
                "description": "Playwright semantic locator strategy.",
            },
            "role": {"type": "string", "description": "ARIA role when locator_type='role' (e.g. button, link, textbox)."},
            "name": {"type": "string", "description": "Accessible name, label, text, or CSS selector."},
            "value": {"type": "string", "description": "Text value to fill."},
            "key": {"type": "string", "description": "Key to press (e.g. Enter)."},
            "submit": {"type": "boolean", "description": "Whether action submits external data (requires approval)."},
            "headless": {"type": "boolean", "description": "Run Playwright headless (default true)."},
            "max_results": {"type": "integer", "description": "Max search results (default 6)."},
        },
    }

    def __init__(self, sandbox: Sandbox | None = None) -> None:
        self.sandbox = sandbox or Sandbox()
        self._lock = threading.Lock()
        self._playwright = None
        self._context = None
        self._page = None
        self._current_headless: bool | None = None
        self._current_channel: str = ""

    def execute(self, params: dict[str, Any]) -> ToolResult:
        action = str(params.get("action") or "search_extract").lower().strip()
        dispatch = {
            "search_extract": self._search_extract,
            "extract_page": self._extract_page,
            "open_url": self._open_url,
            "search_site": self._search_site,
            "navigate": self._navigate,
            "get_state": self._get_state,
            "click": self._click,
            "fill": self._fill,
            "press": self._press,
            "search_and_select": self._search_and_select,
            "media_control": self._media_control,
            "download_file": self._download_file,
            "screenshot": self._screenshot,
            "close": self._close_browser,
        }
        handler = dispatch.get(action)
        if not handler:
            return ToolResult(success=False, error=f"Unsupported browser action: '{action}'")
        return handler(params)

    # ── Fast Search & Static Extraction ───────────────────────────────────────

    def _search_extract(self, params: dict[str, Any]) -> ToolResult:
        query = str(params.get("query") or "").strip()
        max_results = min(int(params.get("max_results") or 6), 12)
        if not query:
            return ToolResult(success=False, error="Search query is required.")

        try:
            from ddgs import DDGS
            results = list(DDGS().text(query, max_results=max_results))
        except Exception as e:
            return ToolResult(success=False, error=f"Web search failed: {e}")

        if not results:
            return ToolResult(success=False, error=f"No search results found for '{query}'.")

        lines = [f"Search results for '{query}':\n"]
        structured = []
        for idx, r in enumerate(results, 1):
            title = r.get("title") or "Untitled"
            href = r.get("href") or ""
            body = r.get("body") or ""
            lines.append(f"{idx}. {title}\n   URL: {href}\n   Snippet: {body}\n")
            structured.append({"title": title, "url": href, "snippet": body})

        wrapped, flags = wrap_untrusted_content(f"ddgs:{query}", "\n".join(lines))
        return ToolResult(
            success=True,
            output=wrapped,
            data={"query": query, "results": structured, "count": len(structured), "injection_flags": flags},
            verified=True,
            verification_summary=f"Retrieved {len(structured)} real search citations for '{query}'.",
        )

    def _extract_page(self, params: dict[str, Any]) -> ToolResult:
        url = str(params.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, error="URL is required for extract_page.")
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        try:
            import requests
            from bs4 import BeautifulSoup
            from markdownify import markdownify as md

            resp = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                timeout=15,
            )
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            page_title = (soup.title.string or "").strip() if soup.title and soup.title.string else url
            for el in soup(["script", "style", "nav", "header", "footer", "aside", "noscript"]):
                el.decompose()
            markdown_content = md(str(soup), strip=["img"]).strip()
            if len(markdown_content) > 20000:
                markdown_content = markdown_content[:20000] + "\n\n[... Truncated ...]"
            wrapped, flags = wrap_untrusted_content(url, markdown_content)
            return ToolResult(
                success=bool(markdown_content),
                output=f"URL: {resp.url}\nTitle: {page_title}\n\n{wrapped}",
                data={"url": str(resp.url), "title": page_title, "length": len(markdown_content), "injection_flags": flags},
                context_updates={"current_url": str(resp.url), "page_state": page_title},
                verified=resp.status_code < 400 and len(markdown_content) > 0,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to extract '{url}': {e}")

    def _open_url(self, params: dict[str, Any]) -> ToolResult:
        import webbrowser
        url = str(params.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, error="URL is required.")
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        webbrowser.open(url)
        return ToolResult(
            success=True,
            output=f"Opened {url} in default system browser.",
            data={"url": url},
            context_updates={"current_url": url, "app_name": "browser"},
            verified=True,
        )

    def _search_site(self, params: dict[str, Any]) -> ToolResult:
        site = str(params.get("site") or "google").strip()
        query = str(params.get("query") or "").strip()
        if not query:
            return ToolResult(success=False, error="Query is required.")
        url = get_search_url(site, query)
        return self._open_url({"url": url})

    # ── Playwright Automation (Edge/Chrome Profile Isolation) ─────────────────

    @staticmethod
    def _normalize_channel(browser_channel: str) -> str:
        ch = (browser_channel or "").strip().lower()
        if "chrome" in ch:
            return "chrome"
        if "edge" in ch or "msedge" in ch:
            return "msedge"
        return ""

    def _ensure_page(self, headless: bool = True, browser_channel: str = ""):
        pref = self._normalize_channel(browser_channel)
        with self._lock:
            if self._page is not None:
                # Relaunch if caller requested a different visibility or explicit browser channel
                mismatch_mode = (self._current_headless is not None and self._current_headless != headless)
                mismatch_ch = bool(pref and self._current_channel and self._current_channel != pref)
                if not mismatch_mode and not mismatch_ch:
                    return self._page
                for obj_name in ("_page", "_context", "_playwright"):
                    obj = getattr(self, obj_name, None)
                    if obj is not None:
                        try:
                            if obj_name == "_playwright":
                                obj.stop()
                            else:
                                obj.close()
                        except Exception:
                            pass
                        setattr(self, obj_name, None)

            from playwright.sync_api import sync_playwright

            self._playwright = sync_playwright().start()
            BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            channels = ["chrome", "msedge", None] if pref == "chrome" else ["msedge", "chrome", None]
            last_err = None
            for ch in channels:
                try:
                    profile_sub = BROWSER_PROFILE_DIR / (ch or "default")
                    profile_sub.mkdir(parents=True, exist_ok=True)
                    kwargs: dict[str, Any] = {
                        "user_data_dir": str(profile_sub),
                        "headless": headless,
                        "accept_downloads": True,
                    }
                    if ch:
                        kwargs["channel"] = ch
                    self._context = self._playwright.chromium.launch_persistent_context(**kwargs)
                    self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
                    self._page.set_default_timeout(12000)
                    self._current_headless = headless
                    self._current_channel = ch or "bundled"
                    logger.info(f"Playwright started using channel={self._current_channel} (headless={headless})", "BROWSER")
                    return self._page
                except Exception as e:
                    last_err = e
                    continue
            raise RuntimeError(f"Could not start Playwright browser: {last_err}")

    def _resolve_locator(self, page, params: dict[str, Any]):
        ltype = str(params.get("locator_type") or "selector").lower()
        name = str(params.get("name") or params.get("selector") or "").strip()
        role = str(params.get("role") or "button").strip()
        if ltype == "role":
            return page.get_by_role(role, name=name) if name else page.get_by_role(role)
        if ltype == "text":
            return page.get_by_text(name)
        if ltype == "label":
            return page.get_by_label(name)
        if ltype == "placeholder":
            return page.get_by_placeholder(name)
        return page.locator(name)

    def _navigate(self, params: dict[str, Any]) -> ToolResult:
        url = str(params.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, error="URL is required.")
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        try:
            page = self._ensure_page(
                headless=bool(params.get("headless", True)),
                browser_channel=str(params.get("browser_channel") or ""),
            )
            resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
            status = resp.status if resp else 200
            title = page.title()
            body_text = (page.inner_text("body") or "")[:6000]
            wrapped, flags = wrap_untrusted_content(page.url, body_text)
            ok = status < 400
            return ToolResult(
                success=ok,
                output=f"Navigated to {page.url} (HTTP {status}, title='{title}')\n\n{wrapped}",
                error="" if ok else f"HTTP {status} loading {page.url}",
                data={
                    "url": page.url, "title": title, "status": status,
                    "browser_channel": self._current_channel, "injection_flags": flags,
                },
                context_updates={"current_url": page.url, "page_state": title},
                verified=ok,
                verification_summary=f"Verified browser URL={page.url} (HTTP {status}).",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Playwright navigation failed: {e}")

    @staticmethod
    def _entity_matches_candidate(query: str, title: str, handle: str = "", owner: str = "") -> tuple[bool, int]:
        """Score whether a DOM channel/video entry genuinely matches the exact requested entity."""
        q = (query or "").strip().lower()
        if not q:
            return False, 0
        q_alnum = re.sub(r"[^a-z0-9]", "", q)
        combined = " ".join(x for x in (title, handle, owner) if x).lower()
        comb_alnum = re.sub(r"[^a-z0-9]", "", combined)

        # Reject obvious scientific misexpansions when searching media (e.g. MJO -> Madden-Julian Oscillation)
        if q_alnum == "mjo" and any(k in combined for k in ("madden-julian", "oscillation", "meteorolog", "climate")):
            return False, 0

        if re.search(rf"\b{re.escape(q)}\b", combined):
            return True, 100
        if q_alnum and q_alnum in comb_alnum:
            return True, 90

        # Check exact word-initials acronym (e.g. "Make Joke Of" -> "mjo") after stripping "- YouTube"
        if 2 <= len(q_alnum) <= 6:
            for field in (title, owner):
                clean_f = re.sub(r"\s*[-|•]\s*youtube\s*$", "", field or "", flags=re.IGNORECASE).strip()
                words = [w for w in re.findall(r"[A-Za-z0-9]+", clean_f) if w]
                if len(words) == len(q_alnum) and "".join(w[0].lower() for w in words) == q_alnum:
                    return True, 85
        return False, 0

    def _dismiss_common_banners(self, page) -> None:
        """Click standard cookie/consent buttons gently if present without blocking."""
        for sel in (
            "button[aria-label*='Accept all']",
            "button:has-text('Accept all')",
            "button:has-text('Reject all')",
            "button:has-text('Got it')",
        ):
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=400):
                    loc.click(timeout=1000)
                    return
            except Exception:
                pass

    def _search_and_select(self, params: dict[str, Any]) -> ToolResult:
        """
        Generalized DOM search & entity-preserving selection on websites/media platforms.
        Extracts channels/videos/links from rendered DOM and matches the exact entity before clicking.
        """
        query = str(params.get("query") or "").strip()
        if not query:
            return ToolResult(success=False, error="Exact query/entity is required for search_and_select.")
        target_kind = str(params.get("target_kind") or "channel_video").lower()
        url_param = str(params.get("url") or "").strip()
        headless = bool(params.get("headless", True))
        browser_channel = str(params.get("browser_channel") or "")

        try:
            page = self._ensure_page(headless=headless, browser_channel=browser_channel)
            if url_param:
                if not url_param.startswith(("http://", "https://")):
                    url_param = "https://" + url_param
                page.goto(url_param, wait_until="domcontentloaded", timeout=20000)
            self._dismiss_common_banners(page)

            cur_url = page.url.lower()
            is_youtube = "youtube.com" in cur_url
            if is_youtube:
                search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
                page.goto(search_url, wait_until="domcontentloaded", timeout=20000)
                self._dismiss_common_banners(page)
                try:
                    page.wait_for_selector("ytd-channel-renderer, ytd-video-renderer, ytd-lockup-view-model", timeout=6000)
                except Exception:
                    pass
            else:
                # Generic site search input if present
                try:
                    sb = page.locator("input[type='search'], input[name='search_query'], input[name='q'], [role='searchbox']").first
                    if sb.is_visible(timeout=1200):
                        sb.fill(query)
                        sb.press("Enter")
                        page.wait_for_load_state("domcontentloaded", timeout=6000)
                except Exception:
                    pass

            # Extract rendered channel, video, and link candidates from DOM
            dom_data = page.evaluate(
                """() => {
                    const out = { channels: [], videos: [], links: [], title: document.title || '' };
                    document.querySelectorAll('ytd-channel-renderer, [data-aria-channel]').forEach((el) => {
                        const a = el.querySelector('a#main-link, a[href*="/@"], a[href*="/channel/"], a');
                        const t = el.querySelector('#channel-title, yt-formatted-string#text, [data-channel-name], h3') || a;
                        const h = el.querySelector('#subscribers, #handle, [data-channel-handle]');
                        if (a && a.href) {
                            out.channels.push({
                                title: (t?.textContent || '').trim(),
                                handle: (h?.textContent || '').trim(),
                                href: a.href,
                            });
                        }
                    });
                    document.querySelectorAll('ytd-video-renderer, [data-video-item]').forEach((el) => {
                        const a = el.querySelector('a#video-title, a[href*="watch?v="], a');
                        const o = el.querySelector('#channel-name a, ytd-channel-name a, [data-channel-owner]');
                        if (a && a.href) {
                            out.videos.push({
                                title: (a.textContent || a.getAttribute('title') || '').trim(),
                                owner: (o?.textContent || '').trim(),
                                owner_href: o?.href || '',
                                href: a.href,
                            });
                        }
                    });
                    if (!out.channels.length && !out.videos.length) {
                        document.querySelectorAll('a[href]').forEach((a) => {
                            const txt = (a.textContent || '').trim();
                            if (txt.length >= 2 && a.href && !a.href.startsWith('javascript:')) {
                                out.links.push({ title: txt.slice(0, 120), href: a.href });
                            }
                        });
                    }
                    return out;
                }"""
            )

            channels = dom_data.get("channels") or []
            videos = dom_data.get("videos") or []
            links = dom_data.get("links") or []

            # 1. Rank videos whose owner matches requested channel, or matching channels
            best_video = None
            best_v_score = 0
            for v in videos[:15]:
                ok, sc = self._entity_matches_candidate(query, v.get("title", ""), owner=v.get("owner", ""))
                ok_owner, sc_owner = self._entity_matches_candidate(query, v.get("owner", ""))
                score = max(sc_owner + 10 if ok_owner else 0, sc)
                if score > best_v_score:
                    best_v_score = score
                    best_video = {**v, "owner_matched": ok_owner or ok}

            best_channel = None
            best_c_score = 0
            for c in channels[:10]:
                ok, sc = self._entity_matches_candidate(query, c.get("title", ""), handle=c.get("handle", ""))
                if ok and sc > best_c_score:
                    best_c_score = sc
                    best_channel = c

            # Prefer explicit channel -> videos tab if channel matched strongly in channel_video mode
            selected_channel_name = ""
            if target_kind == "channel_video" and best_channel and (not best_video or not best_video.get("owner_matched")):
                ch_href = best_channel["href"]
                selected_channel_name = best_channel.get("title") or query
                videos_url = ch_href.rstrip("/") + "/videos" if "youtube.com" in ch_href.lower() and "/videos" not in ch_href.lower() else ch_href
                page.goto(videos_url, wait_until="domcontentloaded", timeout=20000)
                try:
                    page.wait_for_selector("ytd-rich-item-renderer a[href*='/watch?v='], ytd-grid-video-renderer a[href*='/watch?v='], [data-video-item] a", timeout=6000)
                except Exception:
                    pass
                ch_vids = page.evaluate(
                    """() => Array.from(document.querySelectorAll('ytd-rich-item-renderer a#video-title-link, ytd-rich-item-renderer a[href*="/watch?v="], ytd-grid-video-renderer a#video-title, [data-video-item] a, ytd-browse a[href*="/watch?v="]'))
                        .slice(0, 12)
                        .map(a => ({ title: (a.textContent || a.getAttribute('title') || a.getAttribute('aria-label') || '').trim(), href: a.href }))
                        .filter(v => v.href && v.href.includes('/watch?v='))"""
                )
                if ch_vids:
                    first_v = ch_vids[0]
                    page.goto(first_v["href"], wait_until="domcontentloaded", timeout=20000)
                    return ToolResult(
                        success=True,
                        output=f"Opened video '{first_v['title']}' from verified channel '{selected_channel_name}' ({page.url}).",
                        data={
                            "url": page.url,
                            "title": first_v["title"],
                            "channel_name": selected_channel_name,
                            "channel_matched": True,
                            "browser_channel": self._current_channel,
                        },
                        context_updates={"current_url": page.url, "channel_name": selected_channel_name},
                        verified=True,
                        verification_summary=f"Selected channel '{selected_channel_name}' -> video '{first_v['title']}'.",
                    )

            if best_video and best_v_score >= 85:
                selected_channel_name = best_video.get("owner") or query
                page.goto(best_video["href"], wait_until="domcontentloaded", timeout=20000)
                return ToolResult(
                    success=True,
                    output=f"Opened video '{best_video['title']}' by '{selected_channel_name}' ({page.url}).",
                    data={
                        "url": page.url,
                        "title": best_video["title"],
                        "channel_name": selected_channel_name,
                        "channel_matched": bool(best_video.get("owner_matched")),
                        "browser_channel": self._current_channel,
                    },
                    context_updates={"current_url": page.url, "channel_name": selected_channel_name},
                    verified=True,
                    verification_summary=f"Selected video '{best_video['title']}' from '{selected_channel_name}'.",
                )

            # Generic site fallback: find best matching link
            for lk in links[:30]:
                ok, sc = self._entity_matches_candidate(query, lk.get("title", ""))
                if ok and sc >= 85:
                    page.goto(lk["href"], wait_until="domcontentloaded", timeout=20000)
                    return ToolResult(
                        success=True,
                        output=f"Selected matching result '{lk['title']}' -> {page.url}",
                        data={"url": page.url, "title": lk["title"], "channel_matched": True, "browser_channel": self._current_channel},
                        verified=True,
                    )

            return ToolResult(
                success=False,
                error=f"Could not find a matching channel or media item for '{query}' on {page.url}.",
                data={
                    "url": page.url,
                    "channel_matched": False,
                    "candidates_found": len(channels) + len(videos) + len(links),
                    "browser_channel": self._current_channel,
                },
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Browser search_and_select failed: {e}")

    def _media_control(self, params: dict[str, Any]) -> ToolResult:
        """
        Control and independently verify HTML5 <video>/<audio> playback on the active page.
        Checks ad overlays, invokes play/pause/mute cleanly, samples currentTime twice
        across a 1.1s interval to confirm real playback progress, and checks channel ownership.
        """
        if self._page is None:
            return ToolResult(success=False, error="No active browser page for media_control.")
        media_action = str(params.get("media_action") or "play").lower().strip()
        expected_channel = str(params.get("expected_channel") or "").strip()

        def _probe() -> dict[str, Any]:
            return self._page.evaluate(
                """() => {
                    const m = document.querySelector('video, audio');
                    const adEl = document.querySelector('.ad-showing, .ytp-ad-player-overlay');
                    const skipBtn = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button-modern, [aria-label*="Skip Ad"]');
                    const chEl = document.querySelector('#owner #channel-name a, #upload-info ytd-channel-name a, yt-page-header-view-model h1, ytd-channel-name #text, [data-channel-owner], meta[itemprop="author"], meta[itemprop="name"]');
                    const titleEl = document.querySelector('h1.ytd-watch-metadata yt-formatted-string, h1[data-media-title], h1');
                    return {
                        has_media: Boolean(m),
                        tag: m ? m.tagName.toLowerCase() : '',
                        paused: m ? Boolean(m.paused) : true,
                        ended: m ? Boolean(m.ended) : false,
                        muted: m ? Boolean(m.muted) : false,
                        current_time: m ? Number(m.currentTime || 0) : 0,
                        duration: m && isFinite(m.duration) ? Number(m.duration) : 0,
                        ready_state: m ? Number(m.readyState || 0) : 0,
                        ad_showing: Boolean(adEl),
                        ad_skippable: Boolean(skipBtn && skipBtn.offsetParent !== null),
                        channel_name: chEl ? (chEl.textContent || chEl.getAttribute('content') || '').trim() : '',
                        media_title: (titleEl?.textContent || document.title || '').trim(),
                        url: location.href,
                    };
                }"""
            )

        try:
            try:
                self._page.wait_for_selector("video, audio", timeout=6000)
            except Exception:
                pass

            s1 = _probe()
            if not s1.get("has_media"):
                return ToolResult(
                    success=False,
                    error=f"No playable audio/video player found on {self._page.url}.",
                    data={**s1, "playing_advancing": False, "channel_matched": False},
                )

            if s1.get("ad_skippable"):
                try:
                    self._page.locator(".ytp-skip-ad-button, .ytp-ad-skip-button-modern").first.click(timeout=1500)
                    time.sleep(0.4)
                    s1 = _probe()
                except Exception:
                    pass

            action_err = ""
            if media_action in ("play", "resume") and s1.get("paused"):
                # Prefer semantic Play button, fallback to HTMLMediaElement.play()
                clicked_btn = False
                for btn_sel in ("button.ytp-play-button", "button[aria-label*='Play']", "[data-media-play]"):
                    try:
                        loc = self._page.locator(btn_sel).first
                        if loc.is_visible(timeout=600):
                            loc.click(timeout=1500)
                            clicked_btn = True
                            break
                    except Exception:
                        pass
                res_play = self._page.evaluate(
                    """async (alreadyClicked) => {
                        const m = document.querySelector('video, audio');
                        if (!m) return 'no_media';
                        if (!m.paused) return 'playing';
                        if (!alreadyClicked || m.paused) {
                            try { await m.play(); return 'playing'; }
                            catch (e) { return 'play_blocked:' + (e.name || e.message); }
                        }
                        return m.paused ? 'paused' : 'playing';
                    }""",
                    clicked_btn,
                )
                if isinstance(res_play, str) and res_play.startswith("play_blocked:"):
                    action_err = res_play
            elif media_action == "pause" and not s1.get("paused"):
                self._page.evaluate("() => { const m = document.querySelector('video, audio'); if (m) m.pause(); }")
            elif media_action == "mute":
                self._page.evaluate("() => { const m = document.querySelector('video, audio'); if (m) m.muted = true; }")
            elif media_action == "unmute":
                self._page.evaluate("() => { const m = document.querySelector('video, audio'); if (m) m.muted = false; }")

            time.sleep(1.1)
            s2 = _probe()
            t1 = float(s1.get("current_time", 0.0))
            t2 = float(s2.get("current_time", 0.0))
            advancing = (not s2.get("paused", True)) and (t2 > t1 + 0.05)

            channel_matched = True
            if expected_channel:
                ch_ok, _ = self._entity_matches_candidate(
                    expected_channel, s2.get("media_title", ""), owner=s2.get("channel_name", "")
                )
                ch_owner_ok, _ = self._entity_matches_candidate(expected_channel, s2.get("channel_name", ""))
                channel_matched = ch_owner_ok or ch_ok

            if media_action == "pause":
                ok = bool(s2.get("paused"))
                msg = f"Paused '{s2.get('media_title')}' at {t2:.1f}s." if ok else "Media player is still playing."
            elif media_action in ("inspect", "mute", "unmute"):
                ok = bool(s2.get("has_media"))
                msg = f"Media player state: {'paused' if s2.get('paused') else 'playing'} at {t2:.1f}s."
            else:
                if s2.get("ad_showing"):
                    ok = False
                    msg = "A pre-roll advertisement is currently covering the video player; main video playback not yet active."
                elif action_err or s2.get("paused"):
                    ok = False
                    msg = f"Browser blocked autoplay or player remained paused ({action_err or 'user interaction required'})."
                elif not advancing:
                    ok = False
                    msg = f"Media element is open ({s2.get('media_title')}), but playback time did not advance ({t1:.2f}s -> {t2:.2f}s)."
                elif expected_channel and not channel_matched:
                    ok = False
                    msg = f"Video '{s2.get('media_title')}' is playing, but its channel '{s2.get('channel_name')}' could not be verified as '{expected_channel}'."
                else:
                    ok = True
                    msg = (
                        f"Verified active playback of '{s2.get('media_title')}'"
                        + (f" on channel '{s2.get('channel_name')}'" if s2.get("channel_name") else "")
                        + f" ({t1:.1f}s -> {t2:.1f}s)."
                    )

            return ToolResult(
                success=ok,
                output=msg if ok else "",
                error="" if ok else msg,
                data={
                    **s2,
                    "current_time_t1": round(t1, 2),
                    "current_time_t2": round(t2, 2),
                    "playing_advancing": advancing,
                    "channel_matched": channel_matched,
                    "autoplay_blocked": bool(action_err or (media_action in ("play", "resume") and s2.get("paused"))),
                },
                verified=ok,
                verification_summary=msg,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Media control inspection failed: {e}")

    def _get_state(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
        try:
            url = self._page.url
            title = self._page.title()
            body_text = (self._page.inner_text("body") or "")[:8000]
            wrapped, flags = wrap_untrusted_content(url, body_text)
            return ToolResult(
                success=True,
                output=f"URL: {url}\nTitle: {title}\n\n{wrapped}",
                data={"url": url, "title": title, "injection_flags": flags},
                verified=True,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Could not read page state: {e}")

    def _click(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
        try:
            loc = self._resolve_locator(self._page, params)
            loc.first.click()
            self._page.wait_for_load_state("domcontentloaded", timeout=6000)
            return ToolResult(
                success=True,
                output=f"Clicked element ({params.get('name') or params.get('role')}); current URL: {self._page.url}",
                data={"url": self._page.url, "title": self._page.title()},
                context_updates={"current_url": self._page.url},
                verified=True,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Click failed: {e}")

    def _fill(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
        value = str(params.get("value") or "")
        try:
            loc = self._resolve_locator(self._page, params)
            loc.first.fill(value)
            actual = loc.first.input_value()
            return ToolResult(
                success=actual == value,
                output=f"Filled '{params.get('name')}' with {len(value)} chars.",
                data={"url": self._page.url, "verified_value": actual == value},
                verified=actual == value,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Fill failed: {e}")

    def _press(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")
        key = str(params.get("key") or "Enter")
        try:
            self._page.keyboard.press(key)
            return ToolResult(success=True, output=f"Pressed '{key}' on {self._page.url}", verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Key press failed: {e}")

    def _download_file(self, params: dict[str, Any]) -> ToolResult:
        url = str(params.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, error="Download URL is required.")
        if not url.startswith(("http://", "https://")):
            return ToolResult(success=False, error="Only http:// and https:// download URLs are permitted.")
        try:
            import requests
            fname = Path(urllib.parse.urlparse(url).path).name or "downloaded_file"
            dst = self.sandbox.resolve_safe_path(fname, default_dir=DOWNLOADS_DIR)
            dst.parent.mkdir(parents=True, exist_ok=True)
            with requests.get(url, stream=True, timeout=30) as r:
                r.raise_for_status()
                with open(dst, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
            return ToolResult(
                success=dst.exists() and dst.stat().st_size > 0,
                output=f"Downloaded {dst.name} ({dst.stat().st_size:,} bytes) to {dst}",
                data={"file_path": str(dst), "size": dst.stat().st_size, "source_role": "created_artifact"},
                verified=dst.exists() and dst.stat().st_size > 0,
                source_role="created_artifact",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Download failed: {e}")

    def _screenshot(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")
        SCREENSHOT_TEMP_DIR.mkdir(parents=True, exist_ok=True)
        out_path = SCREENSHOT_TEMP_DIR / "browser_temp.png"
        self._page.screenshot(path=str(out_path))
        return ToolResult(
            success=out_path.exists(),
            output=f"Captured temporary browser screenshot at {out_path}",
            data={"file_path": str(out_path), "temporary": True, "source_role": "temp_file"},
            verified=out_path.exists(),
            source_role="temp_file",
        )

    def _close_browser(self, params: dict[str, Any] | None = None) -> ToolResult:
        with self._lock:
            for obj_name in ("_page", "_context", "_playwright"):
                obj = getattr(self, obj_name, None)
                if obj is not None:
                    try:
                        if obj_name == "_playwright":
                            obj.stop()
                        else:
                            obj.close()
                    except Exception:
                        pass
                    setattr(self, obj_name, None)
            self._current_headless = None
            self._current_channel = ""
        return ToolResult(success=True, output="Browser context closed cleanly.", verified=True)

    def __del__(self) -> None:
        try:
            self._close_browser()
        except Exception:
            pass

"""
ARIA — Browser & Web Research Tool (v5.0)
Combines fast DuckDuckGo search (ddgs), lightweight HTTP page extraction,
and Playwright semantic browser automation using the system's existing Edge/Chrome
with an isolated ARIA automation profile (no duplicate Chromium download).
"""

from __future__ import annotations

import os
import queue
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from config import BROWSER_PROFILE_DIR, DOWNLOADS_DIR, SCREENSHOT_TEMP_DIR
from memory.logger import logger
from safety.security import Sandbox, SideEffectCategory, wrap_untrusted_content
from tools.search_patterns import get_search_url
from tools.registry import ToolResult


class BrowserControlTool:
    DESCRIPTION = (
        "Automate Playwright browser pages (start with 'navigate') or search/read web pages. "
        "Observations return compact element refs (el-N) and post-action diffs; use 'screenshot' only when DOM/a11y is insufficient."
    )
    CAPABILITIES = [
        "web_search", "page_extract", "navigate", "dom_inspect", "click", "fill", "press",
        "select_option", "scroll", "wait_for", "switch_tab", "search_and_select",
        "media_control", "download_file", "screenshot",
    ]
    SIDE_EFFECTS = "browser_navigation_interaction_and_external_submissions"
    VERIFICATION_CAPABILITIES = ["http_status", "url_title", "structured_dom_state", "field_value_match", "outgoing_message_dom", "media_playback_time_advance", "file_size"]
    SAFE_TO_RETRY = False
    ACTION_SPECS = {
        "search_extract": {"summary": "Web search via DuckDuckGo", "required_params": ["query"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "extract_page": {"summary": "HTTP fetch and extract text", "required_params": ["url"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "open_url": {"summary": "Open URL in default browser", "required_params": ["url"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "search_site": {"summary": "Open site search URL", "required_params": ["query"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "navigate": {"summary": "Navigate Playwright browser to URL and inspect page", "required_params": ["url"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "get_state": {"summary": "Inspect structured DOM, controls, dialogs, auth state, and tabs", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "click": {"summary": "Click disambiguated UI control and return state diff", "any_of_params": [["element_id", "name", "selector", "role"]], "preconditions": ["active_page"], "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "side_effects": "ui_click_or_submit", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "fill": {"summary": "Fill input/textarea/contenteditable target and verify value", "any_of_params": [["element_id", "name", "selector", "role"]], "required_params": ["value"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_input", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "press": {"summary": "Press keyboard key in active page/element", "required_params": ["key"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_key_or_submit", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "select_option": {"summary": "Select dropdown option and verify value", "any_of_params": [["element_id", "name", "selector"]], "required_params": ["value"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_input", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "scroll": {"summary": "Scroll active page", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "wait_for": {"summary": "Wait briefly for selector or text to appear", "any_of_params": [["name", "selector"]], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "switch_tab": {"summary": "Switch active browser tab by index", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "search_and_select": {"summary": "Search site and select exact matching entity", "required_params": ["query"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "media_control": {"summary": "Control and verify HTML5 media playback", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.MEDIA_CONTROL, "side_effects": "media_playback", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "download_file": {"summary": "Download file to sandbox", "required_params": ["url"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_write", "risk_level": "medium", "permission_level": "ask", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "screenshot": {"summary": "Capture temporary page screenshot on demand", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "temp_file", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "som_inspect": {"summary": "On-demand Set-of-Mark numbered overlay for unlabeled/custom controls", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "som_click": {"summary": "Click control identified by Set-of-Mark index #N", "required_params": ["som_index"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "side_effects": "ui_click_or_submit", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "close": {"summary": "Close Playwright browser session", "required_params": [], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "session_close", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
    }

    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "navigate", "get_state", "click", "fill", "press",
                    "select_option", "scroll", "wait_for", "switch_tab",
                    "search_and_select", "media_control", "download_file",
                    "screenshot", "som_inspect", "som_click", "close",
                    "search_extract", "extract_page", "open_url", "search_site",
                ],
                "description": "Browser action ('navigate' for interactive pages).",
            },
            "query": {"type": "string", "description": "Search query or exact entity."},
            "url": {"type": "string", "description": "Target URL."},
            "site": {"type": "string", "description": "Site name for search_site."},
            "target_kind": {"type": "string", "enum": ["channel_video", "video", "link", "conversation"], "description": "Target type for search_and_select."},
            "media_action": {"type": "string", "enum": ["play", "pause", "resume", "mute", "unmute", "inspect"]},
            "expected_channel": {"type": "string", "description": "Expected channel/owner to verify."},
            "browser_channel": {"type": "string", "description": "Browser channel (chrome, msedge)."},
            "element_id": {"type": "string", "description": "Stable ref from observation (e.g. 'el-3')."},
            "som_index": {"type": "integer", "description": "Set-of-Mark target index (#N) from som_inspect."},
            "objective": {"type": "string", "description": "Goal hint for Set-of-Mark targeting."},
            "locator_type": {"type": "string", "enum": ["role", "text", "label", "placeholder", "selector"]},
            "role": {"type": "string", "description": "ARIA role (button, link, textbox, combobox)."},
            "name": {"type": "string", "description": "Accessible label or text."},
            "selector": {"type": "string", "description": "CSS selector fallback."},
            "context_hint": {"type": "string", "description": "Container hint for disambiguation."},
            "value": {"type": "string", "description": "Input text or option value."},
            "key": {"type": "string", "description": "Key name (Enter, Tab, Escape)."},
            "direction": {"type": "string", "enum": ["down", "up", "top", "bottom"]},
            "tab_index": {"type": "integer"},
            "press_enter": {"type": "boolean", "description": "Press Enter after fill (search/filter only)."},
            "submit": {"type": "boolean", "description": "True if action submits/sends."},
            "headless": {"type": "boolean"},
            "max_results": {"type": "integer"},
        },
    }

    def __init__(self, sandbox: Sandbox | None = None, inference_manager: Any = None) -> None:
        self.sandbox = sandbox or Sandbox()
        self.inference = inference_manager
        self._lock = threading.Lock()
        self._playwright = None
        self._cdp_browser = None
        self._using_cdp = False
        self._context = None
        self._page = None
        self._current_headless: bool | None = None
        self._current_channel: str = ""
        self._pw_queue: queue.Queue | None = None
        self._pw_thread: threading.Thread | None = None
        self._last_obs: dict[str, Any] | None = None
        self._last_som_marks: list[dict[str, Any]] = []

    def has_active_page(self) -> bool:
        return self._page is not None

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._pw_thread is not None and self._pw_thread.is_alive() and self._pw_queue is not None:
                return
            self._pw_queue = queue.Queue()

            def _worker_loop() -> None:
                q = self._pw_queue
                while q is not None:
                    item = q.get()
                    if item is None:
                        break
                    fn, res_ev, box = item
                    try:
                        box["val"] = fn()
                    except Exception as exc:
                        box["err"] = exc
                    finally:
                        res_ev.set()

            self._pw_thread = threading.Thread(target=_worker_loop, daemon=True, name="ARIA-Playwright-Worker")
            self._pw_thread.start()

    def _run_pw(self, fn: Callable[[], Any], timeout: float = 45.0) -> Any:
        """Execute Playwright sync API work strictly on its owning worker thread."""
        if threading.current_thread() is self._pw_thread:
            return fn()
        self._ensure_worker()
        ev = threading.Event()
        box: dict[str, Any] = {}
        assert self._pw_queue is not None
        self._pw_queue.put((fn, ev, box))
        if not ev.wait(timeout=timeout):
            raise TimeoutError("Playwright operation timed out on browser worker thread.")
        if "err" in box:
            raise box["err"]
        return box.get("val")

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
            "select_option": self._select_option,
            "scroll": self._scroll,
            "wait_for": self._wait_for,
            "switch_tab": self._switch_tab,
            "search_and_select": self._search_and_select,
            "media_control": self._media_control,
            "download_file": self._download_file,
            "screenshot": self._screenshot,
            "som_inspect": self._som_inspect,
            "som_click": self._som_click,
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

    def _ensure_page_on_worker(self, headless: bool = True, browser_channel: str = "", use_cdp: bool | None = None, cdp_url: str = ""):
        try:
            from memory.database import db
            cdp_on = bool(use_cdp) if use_cdp is not None else bool(db.get_pref("browser_cdp_enabled", False))
            resolved_cdp_url = str(cdp_url or db.get_pref("browser_cdp_url", "http://127.0.0.1:9222") or "http://127.0.0.1:9222").strip()
        except Exception:
            cdp_on = bool(use_cdp)
            resolved_cdp_url = str(cdp_url or "http://127.0.0.1:9222").strip()

        pref = self._normalize_channel(browser_channel)
        if self._page is not None:
            try:
                is_dead = self._page.is_closed()
            except Exception:
                is_dead = True
            mismatch_mode = (not self._using_cdp) and (self._current_headless is not None and self._current_headless != headless)
            mismatch_ch = (not self._using_cdp) and bool(pref and self._current_channel and self._current_channel != pref)
            mismatch_cdp = self._using_cdp != cdp_on
            if not is_dead and not mismatch_mode and not mismatch_ch and not mismatch_cdp:
                return self._page
            self._close_browser_on_worker()

        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()

        # Opt-in live browser session handoff over Chrome DevTools Protocol (CDP)
        if cdp_on:
            try:
                browser = self._playwright.chromium.connect_over_cdp(resolved_cdp_url)
                self._cdp_browser = browser
                self._using_cdp = True
                self._context = browser.contexts[0] if browser.contexts else browser.new_context()
                self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
                self._page.set_default_timeout(12000)
                self._current_headless = False
                self._current_channel = "cdp"
                logger.info(f"Playwright connected via CDP handoff to {resolved_cdp_url}", "BROWSER")
                return self._page
            except Exception as cdp_err:
                self._close_browser_on_worker()
                raise RuntimeError(
                    f"Could not attach over CDP at {resolved_cdp_url}: {cdp_err}. "
                    "Start Chrome/Edge with --remote-debugging-port=9222 or disable Live Browser CDP Handoff in Settings."
                ) from cdp_err

        self._using_cdp = False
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

                def _on_new_page(new_p) -> None:
                    try:
                        new_p.set_default_timeout(12000)
                        self._page = new_p
                    except Exception:
                        pass

                try:
                    self._context.on("page", _on_new_page)
                except Exception:
                    pass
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

    def _effective_headless(self, params: dict[str, Any]) -> bool:
        if "headless" in params and params["headless"] is not None:
            return bool(params["headless"])
        tmeta = params.get("_trusted_meta") or {}
        if "default_headless" in tmeta and tmeta["default_headless"] is not None:
            return bool(tmeta["default_headless"])
        if self._current_headless is not None:
            return self._current_headless
        return True

    def _collect_structured_observation(self, page) -> dict[str, Any]:
        """Collect compact, prioritized, security-aware structured DOM/a11y/auth observation."""
        tabs: list[dict[str, Any]] = []
        active_idx = 0
        try:
            all_pages = list(self._context.pages) if self._context is not None else [page]
            for i, pg in enumerate(all_pages):
                if pg is page:
                    active_idx = i
                try:
                    tabs.append({"index": i, "url": pg.url, "title": (pg.title() or "")[:80]})
                except Exception:
                    tabs.append({"index": i, "url": "", "title": ""})
        except Exception:
            pass

        obs = page.evaluate(
            """() => {
                const isVis = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 1 && r.height > 1;
                };
                const clean = (s, n = 120) => String(s || '').replace(/\\s+/g, ' ').trim().slice(0, n);
                const roleOf = (el) => {
                    const r = el.getAttribute('role');
                    if (r) return r.toLowerCase();
                    const tag = el.tagName.toLowerCase();
                    if (tag === 'a') return 'link';
                    if (tag === 'button') return 'button';
                    if (tag === 'textarea') return 'textbox';
                    if (tag === 'select') return 'combobox';
                    if (tag === 'input') {
                        const t = (el.getAttribute('type') || 'text').toLowerCase();
                        if (t === 'submit' || t === 'button') return 'button';
                        if (t === 'checkbox') return 'checkbox';
                        if (t === 'radio') return 'radio';
                        if (t === 'search') return 'searchbox';
                        return 'textbox';
                    }
                    if (el.isContentEditable) return 'textbox';
                    return tag;
                };
                const labelFor = (el) => {
                    const aria = el.getAttribute('aria-label');
                    if (aria) return clean(aria, 100);
                    const lblId = el.getAttribute('aria-labelledby');
                    if (lblId) {
                        const t = lblId.split(/\\s+/).map(id => document.getElementById(id)?.innerText || '').join(' ');
                        if (t.trim()) return clean(t, 100);
                    }
                    if (el.id) {
                        const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                        if (lab) return clean(lab.innerText, 100);
                    }
                    const wrapLab = el.closest('label');
                    if (wrapLab) return clean(wrapLab.innerText, 100);
                    return clean(el.getAttribute('placeholder') || el.getAttribute('title') || el.innerText || el.value || '', 100);
                };

                const interactive = [];
                const seenEls = new Set();
                const seenIds = new Set();
                const q = 'button, a[href], input:not([type="hidden"]), textarea, select, [contenteditable="true"], [role="button"], [role="link"], [role="textbox"], [role="searchbox"], [role="option"], [role="listitem"], [role="menuitem"], [role="tab"]';
                let seq = Number(window.__ariaElSeq || 1);
                document.querySelectorAll(q).forEach((el) => {
                    if (interactive.length >= 45 || seenEls.has(el) || !isVis(el)) return;
                    seenEls.add(el);
                    let aid = el.getAttribute('data-aria-id');
                    if (!aid || seenIds.has(aid)) {
                        aid = 'el-' + (seq++);
                        el.setAttribute('data-aria-id', aid);
                    }
                    seenIds.add(aid);
                    const tag = el.tagName.toLowerCase();
                    const typeAttr = (el.getAttribute('type') || '').toLowerCase();
                    const isPass = typeAttr === 'password';
                    const editable = tag === 'textarea' || el.isContentEditable || (tag === 'input' && !['button','submit','checkbox','radio'].includes(typeAttr));
                    let val = '';
                    if (isPass) val = el.value ? '***' : '';
                    else if (tag === 'input' || tag === 'textarea' || tag === 'select') val = clean(el.value || '', 120);
                    else if (el.isContentEditable) val = clean(el.innerText || '', 120);
                    const container = el.closest('[role="dialog"], [role="listitem"], [role="main"], form, section, nav, header');
                    const ctxTxt = container ? clean(container.getAttribute('aria-label') || '', 60) : '';
                    const ariaState = [
                        el.checked === true ? 'checked' : '',
                        el.getAttribute('aria-checked') || '',
                        el.getAttribute('aria-pressed') || '',
                        el.getAttribute('aria-selected') || '',
                        el.getAttribute('aria-expanded') || '',
                    ].filter(Boolean).join('|');
                    interactive.push({
                        id: aid,
                        tag,
                        role: roleOf(el),
                        name: labelFor(el),
                        type: typeAttr,
                        value: val,
                        enabled: !el.disabled && el.getAttribute('aria-disabled') !== 'true',
                        editable,
                        focused: document.activeElement === el,
                        in_dialog: Boolean(el.closest('[role="dialog"], dialog[open], [aria-modal="true"]')),
                        aria_state: ariaState,
                        context: ctxTxt,
                    });
                });
                window.__ariaElSeq = seq;

                const dialogs = [];
                document.querySelectorAll('[role="dialog"], dialog[open], [aria-modal="true"]').forEach((d) => {
                    if (dialogs.length >= 4 || !isVis(d)) return;
                    dialogs.push(clean(d.innerText || '', 300));
                });

                const pwdVisible = Array.from(document.querySelectorAll('input[type="password"]')).some(isVis);
                const otpVisible = Array.from(document.querySelectorAll('input[autocomplete="one-time-code"], input[name*="otp" i], input[name*="code" i]')).some(isVis);
                const rawInner = document.body ? (document.body.innerText || '') : '';
                const visible_lines = [];
                const seenLines = new Set();
                rawInner.split(/\\r?\\n+/).forEach((ln) => {
                    const c = clean(ln, 120);
                    if (c && !seenLines.has(c) && visible_lines.length < 40) {
                        seenLines.add(c);
                        visible_lines.push(c);
                    }
                });
                const bodyRaw = clean(rawInner, 2000);
                const bodyLow = bodyRaw.toLowerCase();
                const captchaFound = Boolean(document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], [class*="captcha" i], [id*="captcha" i]'))
                    || /verify you are human|complete the captcha|i am not a robot/.test(bodyLow);
                const sessionExpired = /session expired|please log in again|signed out|authentication required/.test(bodyLow);
                const loginCue = pwdVisible || (/\\b(log in|sign in|create an account)\\b/.test(bodyLow) && !interactive.some(e => e.editable && /message|chat|search/i.test(e.name)));

                let auth_required = false;
                let auth_kind = 'none';
                let auth_detail = '';
                if (captchaFound) {
                    auth_required = true; auth_kind = 'captcha'; auth_detail = 'CAPTCHA / human verification challenge detected.';
                } else if (otpVisible) {
                    auth_required = true; auth_kind = '2fa'; auth_detail = 'Two-factor / verification code input detected.';
                } else if (sessionExpired) {
                    auth_required = true; auth_kind = 'session_expired'; auth_detail = 'Session expired; login required.';
                } else if (loginCue) {
                    auth_required = true; auth_kind = 'login'; auth_detail = 'Login/authentication form detected.';
                }

                // Active chat/thread header & visible message list for messaging verification
                const hdrEl = document.querySelector('[data-chat-header], #chat-header, [id*="chat-header" i], [role="main"] header, [aria-label*="conversation" i] h1, [aria-label*="conversation" i] h2, header h1, header h2, main h1, main h2, main h3');
                const msgNodes = Array.from(document.querySelectorAll('[role="log"] [data-message], [role="log"] > div, [role="log"] > li, [data-message-item], .message-outgoing, .message-sent, .msg.outgoing, .sent-message, [data-outgoing="true"], #messages > div, [id*="message-list"] > div'))
                    .filter(isVis)
                    .slice(-10)
                    .map(n => ({
                        text: clean(n.innerText || '', 240),
                        outgoing: n.matches('.message-outgoing, .message-sent, .msg.outgoing, .sent-message, [data-outgoing="true"]') || (n.getAttribute('data-sender') || '').toLowerCase() === 'self',
                        incoming: n.matches('.incoming, .msg.incoming, .message-incoming, [data-incoming="true"]') || ((n.getAttribute('data-sender') || '').toLowerCase() && (n.getAttribute('data-sender') || '').toLowerCase() !== 'self'),
                    }))
                    .filter(m => m.text);

                const ae = document.activeElement;
                const focused = ae ? {
                    id: ae.getAttribute('data-aria-id') || '',
                    tag: ae.tagName.toLowerCase(),
                    role: roleOf(ae),
                    name: labelFor(ae),
                    is_editable: Boolean(ae.isContentEditable || ae.tagName.toLowerCase() === 'textarea' || (ae.tagName.toLowerCase() === 'input' && !['button','submit','checkbox','radio'].includes((ae.getAttribute('type') || '').toLowerCase()))),
                    is_search: roleOf(ae) === 'searchbox' || /search/i.test(labelFor(ae)),
                } : {};

                let origin = '';
                try { origin = location.origin || ''; } catch(e) {}
                const hdrTxt = hdrEl ? clean(hdrEl.innerText || '', 120) : '';
                return {
                    url: location.href,
                    origin,
                    title: document.title || '',
                    ready_state: document.readyState || '',
                    interactive_elements: interactive,
                    dialogs,
                    auth_state: {
                        auth_required,
                        auth_kind,
                        has_login_form: Boolean(auth_required && auth_kind === 'login'),
                        has_2fa: Boolean(auth_required && auth_kind === '2fa'),
                        has_captcha: Boolean(auth_required && auth_kind === 'captcha'),
                        session_expired: Boolean(auth_required && auth_kind === 'session_expired'),
                        detail: auth_detail,
                    },
                    chat_state: {
                        header: hdrTxt,
                        active_header: hdrTxt,
                        messages: msgNodes,
                    },
                    focused,
                    visible_lines,
                    visible_excerpt: visible_lines.join(' | ').slice(0, 600),
                };
            }"""
        )
        obs["tabs"] = tabs
        obs["tab_count"] = len(tabs) or 1
        obs["active_tab_index"] = active_idx
        return obs

    @staticmethod
    def _extract_new_outgoing_messages(before_obs: dict[str, Any], after_obs: dict[str, Any]) -> list[str]:
        """Return only newly observed outgoing messages (never incoming thread loads on chat switch)."""
        before_chat = before_obs.get("chat_state") or {}
        after_chat = after_obs.get("chat_state") or {}
        if str(before_chat.get("header") or "") != str(after_chat.get("header") or ""):
            return []
        if str(before_obs.get("url") or "") != str(after_obs.get("url") or ""):
            # URL change to a different conversation loads existing history; only keep explicitly outgoing bubbles
            prev_texts = {m.get("text", "") for m in (before_chat.get("messages") or [])}
            return [
                str(m.get("text") or "")
                for m in (after_chat.get("messages") or [])
                if m.get("text") and m.get("text") not in prev_texts and m.get("outgoing")
            ]
        prev_texts = {m.get("text", "") for m in (before_chat.get("messages") or [])}
        before_edits = [
            str(el.get("value") or "")
            for el in (before_obs.get("interactive_elements") or [])
            if el.get("editable") and el.get("value")
        ]
        after_edits = [
            str(el.get("value") or "")
            for el in (after_obs.get("interactive_elements") or [])
            if el.get("editable") and el.get("value")
        ]
        composer_cleared = bool(before_edits) and len("".join(after_edits)) < len("".join(before_edits))
        out: list[str] = []
        for m in (after_chat.get("messages") or []):
            txt = str(m.get("text") or "")
            if not txt or txt in prev_texts:
                continue
            if m.get("outgoing") or (composer_cleared and not m.get("incoming")):
                out.append(txt)
        return out

    @classmethod
    def _compute_observation_diff(cls, before_obs: dict[str, Any] | None, after_obs: dict[str, Any]) -> dict[str, Any]:
        """Compute structural accessibility/DOM diff between two observations without raw DOM repetition."""
        if not before_obs:
            return {
                "url_changed": True,
                "title_changed": True,
                "new_dialogs": list(after_obs.get("dialogs") or []),
                "new_msgs": [],
                "added_or_changed_elements": [
                    {"kind": "+", "el": el} for el in (after_obs.get("interactive_elements") or [])[:30]
                ],
                "removed_count": 0,
                "added_lines": list(after_obs.get("visible_lines") or [])[:10],
                "unchanged_count": 0,
                "state_changed": True,
            }

        url_changed = str(after_obs.get("url") or "") != str(before_obs.get("url") or "")
        title_changed = str(after_obs.get("title") or "") != str(before_obs.get("title") or "")
        before_dlgs = list(before_obs.get("dialogs") or [])
        after_dlgs = list(after_obs.get("dialogs") or [])
        new_dialogs = [d for d in after_dlgs if d not in before_dlgs]

        before_chat = before_obs.get("chat_state") or {}
        after_chat = after_obs.get("chat_state") or {}
        chat_header_changed = str(after_chat.get("header") or "") != str(before_chat.get("header") or "")
        new_outgoing = cls._extract_new_outgoing_messages(before_obs, after_obs)
        prev_chat_msgs = {str(m.get("text") or "") for m in (before_chat.get("messages") or [])}
        new_chat_msgs = [
            m for m in (after_chat.get("messages") or [])
            if m.get("text") and str(m.get("text")) not in prev_chat_msgs
        ]

        def _sig(el: dict[str, Any]) -> tuple[Any, ...]:
            return (
                el.get("role", ""),
                el.get("name", ""),
                el.get("value", ""),
                bool(el.get("enabled", True)),
                bool(el.get("in_dialog", False)),
                el.get("aria_state", ""),
                bool(el.get("focused", False)) if el.get("editable") else False,
            )

        before_elems = {str(el.get("id") or ""): el for el in (before_obs.get("interactive_elements") or []) if el.get("id")}
        after_elems_list = list(after_obs.get("interactive_elements") or [])
        after_ids = {str(el.get("id") or "") for el in after_elems_list if el.get("id")}
        changed_els: list[dict[str, Any]] = []
        unchanged = 0
        for el in after_elems_list:
            eid = str(el.get("id") or "")
            prev = before_elems.get(eid)
            if prev is None:
                changed_els.append({"kind": "+", "el": el})
            elif _sig(prev) != _sig(el):
                changed_els.append({"kind": "~", "el": el})
            else:
                unchanged += 1
        removed_count = sum(1 for eid in before_elems if eid not in after_ids)

        before_lines = set(before_obs.get("visible_lines") or [])
        added_lines = [ln for ln in (after_obs.get("visible_lines") or []) if ln and ln not in before_lines][:8]

        state_changed = bool(
            url_changed
            or title_changed
            or new_dialogs
            or (len(after_dlgs) != len(before_dlgs))
            or chat_header_changed
            or new_outgoing
            or new_chat_msgs
            or changed_els
            or removed_count > 0
            or added_lines
        )
        return {
            "url_changed": url_changed,
            "title_changed": title_changed,
            "chat_header_changed": chat_header_changed,
            "new_dialogs": new_dialogs,
            "new_msgs": new_outgoing,
            "new_chat_msgs": new_chat_msgs,
            "added_or_changed_elements": changed_els,
            "removed_count": removed_count,
            "added_lines": added_lines,
            "unchanged_count": unchanged,
            "state_changed": state_changed,
        }

    @staticmethod
    def _format_el_line(el: dict[str, Any], prefix: str = "  ") -> str:
        val_s = f" val={el['value']!r}" if el.get("value") else ""
        dis_s = " [DISABLED]" if not el.get("enabled", True) else ""
        foc_s = " [FOCUSED]" if el.get("focused") else ""
        dlg_s = " [DIALOG]" if el.get("in_dialog") else ""
        return f"{prefix}{el['id']} ({el['role']}): {el['name']!r}{val_s}{dis_s}{foc_s}{dlg_s}"

    @classmethod
    def _format_observation_text(
        cls,
        obs: dict[str, Any],
        *,
        prev_obs: dict[str, Any] | None = None,
        diff_only: bool = False,
    ) -> tuple[str, list[str]]:
        url = str(obs.get("url") or "")
        title = str(obs.get("title") or "")
        auth = obs.get("auth_state") or {}
        chat = obs.get("chat_state") or {}

        # Emit compact delta when page URL stayed the same and diff mode requested
        if diff_only and prev_obs is not None and str(prev_obs.get("url") or "") == url:
            diff = cls._compute_observation_diff(prev_obs, obs)
            lines = [f"Page: {title or url} | Tabs: {obs.get('tab_count', 1)} (#{obs.get('active_tab_index', 0)})"]
            if diff["title_changed"]:
                lines.append(f"Title Changed: {title}")
            if auth.get("auth_required"):
                lines.append(f"AUTH_GATE [{auth.get('auth_kind')}]: {auth.get('detail')}")
            if diff["new_dialogs"]:
                lines.append("New Dialogs: " + " | ".join(str(d)[:140] for d in diff["new_dialogs"][:2]))
            if diff["chat_header_changed"] or diff["new_chat_msgs"] or diff["new_msgs"]:
                if chat.get("header"):
                    lines.append(f"Chat Header: {chat.get('header')}")
                msgs_show = diff["new_chat_msgs"][-4:] if diff["new_chat_msgs"] else [{"text": t, "outgoing": True} for t in diff["new_msgs"][-4:]]
                if msgs_show:
                    lines.append(
                        "New Messages: "
                        + " | ".join(f"{'[OUT]' if m.get('outgoing') else '[MSG]'} {str(m.get('text', ''))[:80]}" for m in msgs_show)
                    )
            chg = diff["added_or_changed_elements"]
            if chg:
                lines.append("Changed/Added Elements:")
                for item in chg[:24]:
                    lines.append(cls._format_el_line(item["el"], prefix=f"  {item['kind']} "))
            if diff["unchanged_count"] or diff["removed_count"]:
                lines.append(f"Elements Summary: {diff['unchanged_count']} unchanged, {diff['removed_count']} removed")
            elem_names = {str(e.get("name") or "").strip().lower() for e in (obs.get("interactive_elements") or []) if e.get("name")}
            novel_lines = [ln for ln in diff["added_lines"] if ln.strip().lower() not in elem_names]
            if novel_lines:
                txt_joined = " | ".join(novel_lines)[:420]
                lines.append(f"Text Diff: {txt_joined}")
            if not diff["state_changed"]:
                foc = obs.get("focused") or {}
                foc_str = f" | Focused: {foc.get('id') or foc.get('role', '')} {foc.get('name', '')!r}" if foc.get("name") or foc.get("id") else ""
                lines.append(f"No visible DOM change detected.{foc_str}")
            wrapped, flags = wrap_untrusted_content(url or "browser", "\n".join(lines))
            return wrapped, flags

        lines = [
            f"URL: {url} | Title: {title} | Ready: {obs.get('ready_state', '')} | Tabs: {obs.get('tab_count', 1)} (#{obs.get('active_tab_index', 0)})",
        ]
        if auth.get("auth_required"):
            lines.append(f"AUTH_GATE [{auth.get('auth_kind')}]: {auth.get('detail')}")
        if obs.get("dialogs"):
            lines.append("Dialogs: " + " | ".join(str(d)[:140] for d in obs["dialogs"][:2]))
        if chat.get("header") or chat.get("messages"):
            lines.append(f"Chat Header: {chat.get('header', '')}")
            if chat.get("messages"):
                msgs_str = " | ".join(
                    f"{'[OUT]' if m.get('outgoing') else '[MSG]'} {m.get('text', '')[:80]}"
                    for m in chat["messages"][-4:]
                )
                lines.append(f"Messages: {msgs_str}")
        elems = obs.get("interactive_elements") or []
        if elems:
            lines.append("Interactive Elements:")
            for el in elems[:30]:
                lines.append(cls._format_el_line(el))
        elem_names = {str(e.get("name") or "").strip().lower() for e in elems if e.get("name")}
        novel_vis = [ln for ln in (obs.get("visible_lines") or []) if ln.strip().lower() not in elem_names]
        if novel_vis:
            lines.append("Text: " + " | ".join(novel_vis)[:450])
        elif obs.get("visible_excerpt") and not elems:
            lines.append("Text: " + str(obs["visible_excerpt"])[:450])
        wrapped, flags = wrap_untrusted_content(url or "browser", "\n".join(lines))
        return wrapped, flags

    def _resolve_locator_safe(self, page, params: dict[str, Any], *, consequential: bool = False):
        """
        Resolve target element WITHOUT blind .first selection on ambiguous multi-matches.
        Returns (locator_or_None, error_str, disambig_candidates).
        """
        elem_id = str(params.get("element_id") or "").strip()
        if elem_id:
            loc = page.locator(f'[data-aria-id="{elem_id}"]')
            if loc.count() == 1:
                return loc.first, "", []
            if loc.count() == 0:
                return None, f"Element id '{elem_id}' no longer exists on page; call get_state to refresh.", []

        ltype = str(params.get("locator_type") or ("selector" if params.get("selector") else "role")).lower()
        name = str(params.get("name") or params.get("selector") or "").strip()
        role = str(params.get("role") or "button").strip()
        context_hint = str(params.get("context_hint") or "").strip().lower()

        if ltype == "role":
            base_loc = page.get_by_role(role, name=name) if name else page.get_by_role(role)
        elif ltype == "text":
            base_loc = page.get_by_text(name)
        elif ltype == "label":
            base_loc = page.get_by_label(name)
        elif ltype == "placeholder":
            base_loc = page.get_by_placeholder(name)
        else:
            sel = str(params.get("selector") or name).strip()
            if not sel:
                return None, "No target selector or name provided.", []
            base_loc = page.locator(sel)

        try:
            total = min(base_loc.count(), 25)
        except Exception as e:
            return None, f"Invalid locator: {e}", []

        visible_matches: list[dict[str, Any]] = []
        for idx in range(total):
            cand = base_loc.nth(idx)
            try:
                if not cand.is_visible(timeout=250):
                    continue
                info = cand.evaluate(
                    """el => ({
                        id: el.getAttribute('data-aria-id') || '',
                        text: (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.innerText || el.value || '').replace(/\\s+/g, ' ').trim().slice(0, 100),
                        tag: el.tagName.toLowerCase(),
                        role: el.getAttribute('role') || el.tagName.toLowerCase(),
                        disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
                        ctx: (el.closest('[role="listitem"], [role="dialog"], form, section')?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 100),
                    })"""
                )
                visible_matches.append({"idx": idx, "loc": cand, **info})
            except Exception:
                continue

        if not visible_matches:
            return None, f"No visible element matched ({ltype}: {name or role}). Call get_state to inspect current elements.", []

        if len(visible_matches) == 1:
            return visible_matches[0]["loc"], "", []

        # Narrow by exact accessible text/name match when multiple partial matches occurred
        target_low = name.lower()
        exact = [m for m in visible_matches if target_low and m["text"].lower() == target_low]
        if len(exact) == 1:
            return exact[0]["loc"], "", []
        pool = exact or visible_matches

        if context_hint:
            ctx_filtered = [m for m in pool if context_hint in (m["ctx"] + " " + m["text"]).lower()]
            if len(ctx_filtered) == 1:
                return ctx_filtered[0]["loc"], "", []
            if ctx_filtered:
                pool = ctx_filtered

        # Check if all remaining visible matches are genuinely distinct candidates
        distinct_sigs = {(m["text"].lower(), m["ctx"][:40].lower()) for m in pool}
        if consequential or len(distinct_sigs) > 1:
            cands_out = [
                {"id": m["id"], "text": m["text"], "role": m["role"], "context": m["ctx"][:80]}
                for m in pool[:8]
            ]
            return (
                None,
                f"Ambiguous target: {len(pool)} matching visible elements for '{name or role}'. Disambiguation required; specify exact element_id or context_hint, or ask the user.",
                cands_out,
            )

        return pool[0]["loc"], "", []

    def _navigate(self, params: dict[str, Any]) -> ToolResult:
        url = str(params.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, error="URL is required.")
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        headless = self._effective_headless(params)
        browser_channel = str(params.get("browser_channel") or "")

        def _do():
            page = self._ensure_page_on_worker(headless=headless, browser_channel=browser_channel)
            resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
            try:
                page.wait_for_load_state("networkidle", timeout=2500)
            except Exception:
                pass
            status = resp.status if resp else 200
            obs = self._collect_structured_observation(page)
            self._last_obs = obs
            wrapped, flags = self._format_observation_text(obs)
            ok = status < 400
            auth = obs.get("auth_state") or {}
            return ToolResult(
                success=ok,
                output=f"Navigated to {obs['url']} (HTTP {status}, title='{obs['title']}')\n\n{wrapped}",
                error="" if ok else f"HTTP {status} loading {obs['url']}",
                data={
                    "url": obs["url"],
                    "origin": obs["origin"],
                    "title": obs["title"],
                    "status": status,
                    "browser_channel": self._current_channel,
                    "headless": self._current_headless,
                    "auth_required": bool(auth.get("auth_required")),
                    "auth_state": auth,
                    "interactive_elements": obs["interactive_elements"],
                    "dialogs": obs["dialogs"],
                    "tab_count": obs["tab_count"],
                    "chat_state": obs["chat_state"],
                    "focused": obs["focused"],
                    "injection_flags": flags,
                    "evidence_level": "app_state_achieved" if ok else "unverified",
                },
                context_updates={
                    "current_url": obs["url"],
                    "origin": obs["origin"],
                    "page_state": obs["title"],
                    "auth_required": bool(auth.get("auth_required")),
                },
                verified=ok,
                verification_summary=f"Verified browser URL={obs['url']} (HTTP {status}).",
            )

        try:
            return self._run_pw(_do, timeout=35.0)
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
        Extracts channels/videos/links/conversations from rendered DOM and disambiguates before clicking.
        """
        query = str(params.get("query") or "").strip()
        if not query:
            return ToolResult(success=False, error="Exact query/entity is required for search_and_select.")
        target_kind = str(params.get("target_kind") or "channel_video").lower()
        url_param = str(params.get("url") or "").strip()
        headless = self._effective_headless(params)
        browser_channel = str(params.get("browser_channel") or "")

        def _do() -> ToolResult:
            page = self._ensure_page_on_worker(headless=headless, browser_channel=browser_channel)
            if url_param:
                u = url_param if url_param.startswith(("http://", "https://")) else "https://" + url_param
                page.goto(u, wait_until="domcontentloaded", timeout=20000)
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
                try:
                    sb = page.locator("input[type='search'], input[name='search_query'], input[name='q'], [role='searchbox']")
                    if sb.count() == 1 and sb.first.is_visible(timeout=1200):
                        sb.first.fill(query)
                        sb.first.press("Enter")
                        page.wait_for_load_state("domcontentloaded", timeout=6000)
                except Exception:
                    pass

            dom_data = page.evaluate(
                """() => {
                    const out = { channels: [], videos: [], links: [], items: [], title: document.title || '' };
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
                        let seq = 1;
                        document.querySelectorAll('a[href], [role="listitem"], [role="option"], [data-chat-item]').forEach((el) => {
                            const txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                            if (txt.length >= 2) {
                                const sid = el.getAttribute('data-aria-sel') || ('sel-' + (seq++));
                                el.setAttribute('data-aria-sel', sid);
                                out.links.push({
                                    title: txt.slice(0, 140),
                                    href: el.tagName.toLowerCase() === 'a' && el.href && !el.href.startsWith('javascript:') ? el.href : '',
                                    sel_id: sid,
                                });
                            }
                        });
                    }
                    return out;
                }"""
            )

            channels = dom_data.get("channels") or []
            videos = dom_data.get("videos") or []
            links = dom_data.get("links") or []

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

            # Generalized link / conversation item matching WITH disambiguation on ties
            scored_links: list[tuple[int, dict[str, Any]]] = []
            for lk in links[:40]:
                ok, sc = self._entity_matches_candidate(query, lk.get("title", ""))
                if ok and sc >= 85:
                    scored_links.append((sc, lk))
            if scored_links:
                scored_links.sort(key=lambda x: x[0], reverse=True)
                top_sc = scored_links[0][0]
                top_cands = [lk for sc, lk in scored_links if sc == top_sc]
                distinct_titles = {c["title"].strip().lower() for c in top_cands}
                if target_kind == "conversation" and len(top_cands) > 1 and len(distinct_titles) >= 1:
                    # Distinct matching conversations (e.g. multiple people with similar name) -> require disambiguation!
                    if len(top_cands) > 1:
                        return ToolResult(
                            success=False,
                            error=f"Ambiguous conversation match for '{query}': {len(top_cands)} candidates found. Disambiguation required.",
                            data={
                                "url": page.url,
                                "disambiguation_required": True,
                                "candidates": [c["title"] for c in top_cands[:6]],
                                "browser_channel": self._current_channel,
                            },
                        )
                chosen = top_cands[0]
                if chosen.get("href"):
                    page.goto(chosen["href"], wait_until="domcontentloaded", timeout=20000)
                else:
                    page.locator(f'[data-aria-sel="{chosen["sel_id"]}"]').first.click()
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                obs = self._collect_structured_observation(page)
                self._last_obs = obs
                return ToolResult(
                    success=True,
                    output=f"Selected matching result '{chosen['title']}' -> {obs['url']}",
                    data={
                        "url": obs["url"],
                        "title": obs["title"] or chosen["title"],
                        "matched_entity": chosen["title"],
                        "channel_matched": True,
                        "chat_state": obs["chat_state"],
                        "interactive_elements": obs["interactive_elements"],
                        "focused": obs["focused"],
                        "browser_channel": self._current_channel,
                    },
                    context_updates={"current_url": obs["url"], "verified_target": chosen["title"]},
                    verified=True,
                )

            return ToolResult(
                success=False,
                error=f"Could not find a matching item for '{query}' on {page.url}.",
                data={
                    "url": page.url,
                    "channel_matched": False,
                    "candidates_found": len(channels) + len(videos) + len(links),
                    "browser_channel": self._current_channel,
                },
            )

        try:
            return self._run_pw(_do, timeout=35.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Browser search_and_select failed: {e}")

    def _media_control(self, params: dict[str, Any]) -> ToolResult:
        """Control and independently verify HTML5 <video>/<audio> playback on the active page."""
        if self._page is None:
            return ToolResult(success=False, error="No active browser page for media_control.")
        media_action = str(params.get("media_action") or "play").lower().strip()
        expected_channel = str(params.get("expected_channel") or "").strip()

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active browser page for media_control.")

            def _probe() -> dict[str, Any]:
                return page.evaluate(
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
                page.wait_for_selector("video, audio", timeout=6000)
            except Exception:
                pass

            s1 = _probe()
            if not s1.get("has_media"):
                return ToolResult(
                    success=False,
                    error=f"No playable audio/video player found on {page.url}.",
                    data={**s1, "playing_advancing": False, "channel_matched": False},
                )

            if s1.get("ad_skippable"):
                try:
                    page.locator(".ytp-skip-ad-button, .ytp-ad-skip-button-modern").first.click(timeout=1500)
                    time.sleep(0.4)
                    s1 = _probe()
                except Exception:
                    pass

            action_err = ""
            if media_action in ("play", "resume") and s1.get("paused"):
                clicked_btn = False
                for btn_sel in ("button.ytp-play-button", "button[aria-label*='Play']", "[data-media-play]"):
                    try:
                        loc = page.locator(btn_sel).first
                        if loc.is_visible(timeout=600):
                            loc.click(timeout=1500)
                            clicked_btn = True
                            break
                    except Exception:
                        pass
                res_play = page.evaluate(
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
                page.evaluate("() => { const m = document.querySelector('video, audio'); if (m) m.pause(); }")
            elif media_action == "mute":
                page.evaluate("() => { const m = document.querySelector('video, audio'); if (m) m.muted = true; }")
            elif media_action == "unmute":
                page.evaluate("() => { const m = document.querySelector('video, audio'); if (m) m.muted = false; }")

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

        try:
            return self._run_pw(_do, timeout=30.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Media control inspection failed: {e}")

    def _get_state(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")

        def _do() -> ToolResult:
            if self._page is None or self._page.is_closed():
                return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            wrapped, flags = self._format_observation_text(obs)
            auth = obs.get("auth_state") or {}
            return ToolResult(
                success=True,
                output=wrapped,
                data={
                    "url": obs["url"],
                    "origin": obs["origin"],
                    "title": obs["title"],
                    "auth_required": bool(auth.get("auth_required")),
                    "auth_state": auth,
                    "interactive_elements": obs["interactive_elements"],
                    "dialogs": obs["dialogs"],
                    "tab_count": obs["tab_count"],
                    "tabs": obs["tabs"],
                    "chat_state": obs["chat_state"],
                    "focused": obs["focused"],
                    "injection_flags": flags,
                    "evidence_level": "app_state_achieved",
                },
                context_updates={
                    "current_url": obs["url"],
                    "origin": obs["origin"],
                    "page_state": obs["title"],
                    "auth_required": bool(auth.get("auth_required")),
                },
                verified=True,
            )

        try:
            return self._run_pw(_do, timeout=20.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Could not read page state: {e}")

    def _click(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
            target_desc = " ".join(str(params.get(k) or "") for k in ("name", "selector", "element_id", "role")).lower()
            conseq = bool(params.get("submit")) or any(
                w in target_desc for w in ("send", "submit", "delete", "remove", "post", "publish", "confirm", "buy", "pay", "chat", "message")
            )
            loc, err, cands = self._resolve_locator_safe(page, params, consequential=conseq)
            if loc is None:
                return ToolResult(
                    success=False,
                    error=err,
                    data={
                        "url": page.url,
                        "disambiguation_required": bool(cands),
                        "candidates": cands,
                    },
                )
            before_obs = self._collect_structured_observation(page)
            loc.click(timeout=8000)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=3500)
            except Exception:
                pass
            time.sleep(0.25)
            cur_page = self._page or page
            after_obs = self._collect_structured_observation(cur_page)
            self._last_obs = after_obs
            diff = self._compute_observation_diff(before_obs, after_obs)
            wrapped, flags = self._format_observation_text(after_obs, prev_obs=before_obs, diff_only=True)
            new_msgs = diff["new_msgs"]
            state_changed = bool(diff["state_changed"])
            auth = after_obs.get("auth_state") or {}
            ev_level = "consequential_completed" if new_msgs else ("app_state_achieved" if state_changed else "input_issued")
            return ToolResult(
                success=True,
                output=f"Clicked target ({params.get('element_id') or params.get('name') or params.get('role')}); state={ev_level}\n\n{wrapped}",
                data={
                    "url": after_obs["url"],
                    "origin": after_obs["origin"],
                    "title": after_obs["title"],
                    "auth_required": bool(auth.get("auth_required")),
                    "auth_state": auth,
                    "interactive_elements": after_obs["interactive_elements"],
                    "dialogs": after_obs["dialogs"],
                    "chat_state": after_obs["chat_state"],
                    "focused": after_obs["focused"],
                    "new_outgoing_messages": new_msgs,
                    "added_lines": diff["added_lines"],
                    "state_changed": state_changed,
                    "evidence_level": ev_level,
                    "injection_flags": flags,
                },
                context_updates={
                    "current_url": after_obs["url"],
                    "origin": after_obs["origin"],
                    "page_state": after_obs["title"],
                    "auth_required": bool(auth.get("auth_required")),
                },
                verified=bool(state_changed or new_msgs),
            )

        try:
            return self._run_pw(_do, timeout=25.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Click failed: {e}")

    def _fill(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
        value = str(params.get("value") if params.get("value") is not None else "")

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
            loc, err, cands = self._resolve_locator_safe(page, params, consequential=True)
            if loc is None:
                return ToolResult(
                    success=False,
                    error=err,
                    data={
                        "url": page.url,
                        "disambiguation_required": bool(cands),
                        "candidates": cands,
                    },
                )
            before_obs = self._last_obs or self._collect_structured_observation(page)
            is_native_input = loc.evaluate("el => ['input','textarea'].includes(el.tagName.toLowerCase())")
            if is_native_input:
                loc.fill(value)
                actual = loc.input_value()
            else:
                loc.click(timeout=4000)
                try:
                    loc.fill(value)
                except Exception:
                    page.keyboard.press("Control+a")
                    page.keyboard.press("Backspace")
                    page.keyboard.insert_text(value)
                actual = (loc.inner_text() or loc.text_content() or "").strip()

            matched = actual == value
            if params.get("press_enter") and matched:
                loc.press("Enter")
                time.sleep(0.25)
            obs = self._collect_structured_observation(page)
            self._last_obs = obs
            diff = self._compute_observation_diff(before_obs, obs)
            wrapped, _ = self._format_observation_text(obs, prev_obs=before_obs, diff_only=True)
            return ToolResult(
                success=matched,
                output=(
                    f"Filled '{params.get('element_id') or params.get('name')}' with {len(value)} chars (verified_value={matched}).\n\n{wrapped}"
                    if matched
                    else f"Filled value mismatch: expected {value!r}, observed {actual!r}"
                ),
                error="" if matched else f"Filled field value {actual!r} did not match requested {value!r}.",
                data={
                    "url": obs["url"],
                    "origin": obs["origin"],
                    "verified_value": matched,
                    "actual_value": actual,
                    "expected_value": value,
                    "state_changed": bool(diff["state_changed"]),
                    "evidence_level": "input_accepted" if matched else "input_issued",
                    "interactive_elements": obs["interactive_elements"],
                    "chat_state": obs["chat_state"],
                    "focused": obs["focused"],
                },
                context_updates={"current_url": obs["url"], "staged_payload": value if matched else ""},
                verified=matched,
            )

        try:
            return self._run_pw(_do, timeout=25.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Fill failed: {e}")

    def _press(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")
        key = str(params.get("key") or "Enter")

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page.")
            before_obs = self._collect_structured_observation(page)
            page.keyboard.press(key)
            time.sleep(0.35)
            after_obs = self._collect_structured_observation(page)
            self._last_obs = after_obs
            diff = self._compute_observation_diff(before_obs, after_obs)
            wrapped, flags = self._format_observation_text(after_obs, prev_obs=before_obs, diff_only=True)
            new_msgs = diff["new_msgs"]
            state_changed = bool(diff["state_changed"])
            ev_level = "consequential_completed" if new_msgs else ("app_state_achieved" if state_changed else "input_issued")
            return ToolResult(
                success=True,
                output=f"Pressed '{key}' on {after_obs['url']} (evidence_level={ev_level})\n\n{wrapped}",
                data={
                    "url": after_obs["url"],
                    "origin": after_obs["origin"],
                    "key": key,
                    "new_outgoing_messages": new_msgs,
                    "added_lines": diff["added_lines"],
                    "state_changed": state_changed,
                    "chat_state": after_obs["chat_state"],
                    "interactive_elements": after_obs["interactive_elements"],
                    "dialogs": after_obs["dialogs"],
                    "focused": after_obs["focused"],
                    "evidence_level": ev_level,
                    "injection_flags": flags,
                },
                verified=bool(new_msgs or state_changed),
            )

        try:
            return self._run_pw(_do, timeout=20.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Key press failed: {e}")

    def _select_option(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")
        value = str(params.get("value") or "")

        def _do() -> ToolResult:
            loc, err, cands = self._resolve_locator_safe(self._page, params, consequential=False)
            if loc is None:
                return ToolResult(success=False, error=err, data={"disambiguation_required": bool(cands), "candidates": cands})
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            loc.select_option(value)
            sel_info = loc.evaluate("el => ({v: el.value || '', t: (el.options && el.selectedIndex >= 0) ? (el.options[el.selectedIndex].text || '') : ''})")
            matched = value in (str(sel_info.get("v") or ""), str(sel_info.get("t") or ""))
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            diff = self._compute_observation_diff(before_obs, obs)
            wrapped, _ = self._format_observation_text(obs, prev_obs=before_obs, diff_only=True)
            return ToolResult(
                success=matched,
                output=f"Selected option '{value}' (verified={matched}).\n\n{wrapped}",
                error="" if matched else f"Selected value {sel_info!r} did not match {value!r}.",
                data={
                    "url": obs["url"],
                    "origin": obs["origin"],
                    "selected_value": sel_info.get("v", ""),
                    "selected_label": sel_info.get("t", ""),
                    "state_changed": bool(diff["state_changed"]),
                    "interactive_elements": obs["interactive_elements"],
                    "focused": obs["focused"],
                    "evidence_level": "input_accepted" if matched else "input_issued",
                },
                verified=matched,
            )

        try:
            return self._run_pw(_do, timeout=20.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Select option failed: {e}")

    def _scroll(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")
        direction = str(params.get("direction") or "down").lower()

        def _do() -> ToolResult:
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            if direction == "top":
                self._page.evaluate("window.scrollTo(0, 0)")
            elif direction == "bottom":
                self._page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            elif direction == "up":
                self._page.evaluate("window.scrollBy(0, -600)")
            else:
                self._page.evaluate("window.scrollBy(0, 600)")
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            wrapped, _ = self._format_observation_text(obs, prev_obs=before_obs, diff_only=True)
            return ToolResult(success=True, output=f"Scrolled {direction}.\n\n{wrapped}", data={"url": obs["url"], "interactive_elements": obs["interactive_elements"], "focused": obs["focused"]}, verified=True)

        try:
            return self._run_pw(_do, timeout=15.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Scroll failed: {e}")

    def _wait_for(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")
        sel = str(params.get("selector") or "").strip()
        txt = str(params.get("name") or "").strip()

        def _do() -> ToolResult:
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            if sel:
                self._page.wait_for_selector(sel, timeout=8000)
            elif txt:
                self._page.get_by_text(txt).first.wait_for(timeout=8000)
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            wrapped, _ = self._format_observation_text(obs, prev_obs=before_obs, diff_only=True)
            return ToolResult(success=True, output=f"Target appeared.\n\n{wrapped}", data={"url": obs["url"], "interactive_elements": obs["interactive_elements"], "focused": obs["focused"]}, verified=True)

        try:
            return self._run_pw(_do, timeout=15.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Wait failed: {e}")

    def _switch_tab(self, params: dict[str, Any]) -> ToolResult:
        if self._context is None:
            return ToolResult(success=False, error="No active browser context.")
        tab_index = int(params.get("tab_index") or 0)

        def _do() -> ToolResult:
            pages = list(self._context.pages)
            if tab_index < 0 or tab_index >= len(pages):
                return ToolResult(success=False, error=f"Tab index {tab_index} out of range (0..{len(pages)-1}).")
            self._page = pages[tab_index]
            self._page.bring_to_front()
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            wrapped, _ = self._format_observation_text(obs)
            return ToolResult(success=True, output=f"Switched to tab #{tab_index}: {obs['url']}\n\n{wrapped}", data={"url": obs["url"], "tabs": obs["tabs"], "interactive_elements": obs["interactive_elements"], "focused": obs["focused"]}, verified=True)

        try:
            return self._run_pw(_do, timeout=15.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Switch tab failed: {e}")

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

        def _do() -> ToolResult:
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

        try:
            return self._run_pw(_do, timeout=20.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Screenshot failed: {e}")

    def _som_inspect(self, params: dict[str, Any]) -> ToolResult:
        """On-demand Set-of-Mark visual grounding fallback for unlabeled/canvas controls (zero persistent screenshots)."""
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
        objective = str(params.get("objective") or "").strip()

        def _do() -> ToolResult:
            from core.som import format_som_legend, query_som_recommendation, render_som_overlay

            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page.")
            raw_regions = page.evaluate(
                """() => {
                    const out = [];
                    const seen = new Set();
                    const vw = window.innerWidth || 1280;
                    const vh = window.innerHeight || 800;
                    const q = 'button, a[href], input:not([type="hidden"]), textarea, select, canvas, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [onclick], [tabindex]:not([tabindex="-1"])';
                    let seq = Number(window.__ariaElSeq || 1);
                    document.querySelectorAll(q).forEach((el) => {
                        if (out.length >= 36 || seen.has(el)) return;
                        seen.add(el);
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return;
                        const r = el.getBoundingClientRect();
                        if (r.width < 6 || r.height < 6 || r.right < 0 || r.bottom < 0 || r.left > vw || r.top > vh) return;
                        let aid = el.getAttribute('data-aria-id') || '';
                        if (!aid) {
                            aid = 'el-' + (seq++);
                            el.setAttribute('data-aria-id', aid);
                        }
                        const name = String(
                            el.getAttribute('aria-label') || el.getAttribute('title') ||
                            el.getAttribute('placeholder') || el.innerText || el.value || ''
                        ).replace(/\\s+/g, ' ').trim().slice(0, 80);
                        out.push({
                            id: aid,
                            role: (el.getAttribute('role') || el.tagName || 'control').toLowerCase(),
                            name,
                            bbox: [r.left, r.top, r.right, r.bottom],
                        });
                    });
                    window.__ariaElSeq = seq;
                    return out;
                }"""
            )
            png_bytes = page.screenshot(type="png")
            annotated_png, marks = render_som_overlay(png_bytes, list(raw_regions or []))
            self._last_som_marks = marks
            rec = query_som_recommendation(self.inference, annotated_png, marks, objective) if objective else {"index": None, "reason": ""}
            legend = format_som_legend(marks)
            header = f"Set-of-Mark targets ({len(marks)} regions) on {page.url}:"
            if rec.get("index"):
                header += f"\nRecommended Mark: [{rec['index']}]" + (f" ({rec['reason']})" if rec.get("reason") else "")
            return ToolResult(
                success=True,
                output=f"{header}\n{legend or '(No visible interactive regions found.)'}",
                data={
                    "url": page.url,
                    "marks": marks,
                    "mark_count": len(marks),
                    "recommended_index": rec.get("index"),
                    "recommended_reason": rec.get("reason", ""),
                    "temporary_in_memory": True,
                },
                verified=bool(marks),
                source_role="read_only",
            )

        try:
            return self._run_pw(_do, timeout=25.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Browser Set-of-Mark inspection failed: {e}")

    def _som_click(self, params: dict[str, Any]) -> ToolResult:
        """Click a target selected by Set-of-Mark index #N from the latest som_inspect capture."""
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
        try:
            idx = int(params.get("som_index") or 0)
        except Exception:
            return ToolResult(success=False, error="Valid integer 'som_index' is required.")
        mark = next((m for m in self._last_som_marks if int(m.get("index", 0)) == idx), None)
        if not mark:
            return ToolResult(success=False, error=f"Set-of-Mark index [{idx}] not found; call som_inspect first.")

        if mark.get("id"):
            el_params = dict(params)
            el_params["element_id"] = mark["id"]
            if mark.get("name") and not el_params.get("name"):
                el_params["name"] = mark["name"]
            res = self._click(el_params)
            if res.success:
                res.data["som_index"] = idx
                return res

        def _do_xy() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page.")
            before_obs = self._collect_structured_observation(page)
            cx, cy = mark["center"]
            page.mouse.click(cx, cy)
            time.sleep(0.25)
            after_obs = self._collect_structured_observation(self._page or page)
            self._last_obs = after_obs
            diff = self._compute_observation_diff(before_obs, after_obs)
            wrapped, flags = self._format_observation_text(after_obs, prev_obs=before_obs, diff_only=True)
            state_changed = bool(diff["state_changed"])
            return ToolResult(
                success=True,
                output=f"Clicked SoM [{idx}] ({mark.get('name') or mark.get('role')}) @({cx},{cy})\n\n{wrapped}",
                data={
                    "som_index": idx,
                    "url": after_obs["url"],
                    "origin": after_obs["origin"],
                    "title": after_obs["title"],
                    "state_changed": state_changed,
                    "added_lines": diff["added_lines"],
                    "interactive_elements": after_obs["interactive_elements"],
                    "evidence_level": "app_state_achieved" if state_changed else "input_issued",
                    "injection_flags": flags,
                },
                verified=state_changed,
            )

        try:
            return self._run_pw(_do_xy, timeout=20.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Browser SoM click failed: {e}")

    def _close_browser_on_worker(self) -> None:
        if self._using_cdp:
            # Disconnect CDP client cleanly WITHOUT closing the user's open Chrome/Edge session
            self._page = None
            self._context = None
            self._cdp_browser = None
            self._using_cdp = False
            if self._playwright is not None:
                try:
                    self._playwright.stop()
                except Exception:
                    pass
                self._playwright = None
        else:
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
        self._last_obs = None

    def _close_browser(self, params: dict[str, Any] | None = None) -> ToolResult:
        try:
            if self._pw_thread is not None and self._pw_thread.is_alive():
                self._run_pw(self._close_browser_on_worker, timeout=10.0)
            else:
                self._close_browser_on_worker()
        except Exception:
            self._close_browser_on_worker()
        return ToolResult(success=True, output="Browser context closed cleanly.", verified=True)

    def __del__(self) -> None:
        try:
            if self._pw_queue is not None:
                self._close_browser()
                self._pw_queue.put(None)
        except Exception:
            pass

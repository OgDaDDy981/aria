"""
ARIA — Browser & Web Research Tool (v5.0)
Combines fast DuckDuckGo search (ddgs), lightweight HTTP page extraction,
and Playwright semantic browser automation using the system's existing Edge/Chrome
with an isolated ARIA automation profile (no duplicate Chromium download).
"""

from __future__ import annotations

import os
import threading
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
        "or drive a real browser via Playwright semantic locators (navigate, get_state, click, fill, download_file, close)."
    )
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "search_extract", "extract_page", "open_url", "search_site",
                    "navigate", "get_state", "click", "fill", "press",
                    "download_file", "screenshot", "close",
                ],
                "description": "Browser action to perform.",
            },
            "query": {"type": "string", "description": "Search query."},
            "url": {"type": "string", "description": "Target webpage or download URL."},
            "site": {"type": "string", "description": "Site name for search_site (e.g. github, youtube, wikipedia)."},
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

    def _ensure_page(self, headless: bool = True):
        with self._lock:
            if self._page is not None:
                return self._page
            from playwright.sync_api import sync_playwright

            self._playwright = sync_playwright().start()
            BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            # Prefer installed system Edge or Chrome so zero duplicate browser binaries are needed
            channels = ["msedge", "chrome", None]
            last_err = None
            for ch in channels:
                try:
                    kwargs: dict[str, Any] = {
                        "user_data_dir": str(BROWSER_PROFILE_DIR),
                        "headless": headless,
                        "accept_downloads": True,
                    }
                    if ch:
                        kwargs["channel"] = ch
                    self._context = self._playwright.chromium.launch_persistent_context(**kwargs)
                    self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
                    self._page.set_default_timeout(12000)
                    logger.info(f"Playwright started using channel={ch or 'bundled'}", "BROWSER")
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
            page = self._ensure_page(headless=bool(params.get("headless", True)))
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
                data={"url": page.url, "title": title, "status": status, "injection_flags": flags},
                context_updates={"current_url": page.url, "page_state": title},
                verified=ok,
                verification_summary=f"Verified browser URL={page.url} (HTTP {status}).",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Playwright navigation failed: {e}")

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
                data={"file_path": str(dst), "size": dst.stat().st_size},
                verified=dst.exists() and dst.stat().st_size > 0,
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
            data={"file_path": str(out_path), "temporary": True},
            verified=out_path.exists(),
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
        return ToolResult(success=True, output="Browser context closed cleanly.", verified=True)

    def __del__(self) -> None:
        try:
            self._close_browser()
        except Exception:
            pass

"""
ARIA — Browser Control Tool
Uses Playwright for true headless browser automation, with fallbacks for quick scraping.
"""

import urllib.parse
from pathlib import Path
from typing import Optional, Any

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult
from memory.logger import logger

class BrowserControlTool:
    """Controls web browser using Playwright (headless), with requests fallback."""

    def __init__(self):
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None

    def execute(self, params: dict) -> ToolResult:
        action = params.get("action", "open_url")

        if action == "search_extract":
            return self._search_extract(params)
        elif action == "extract_page":
            return self._extract_page(params)
        
        if action == "open_url":
            return self._open_url_system(params)
        elif action == "search_site":
            return self._search_site(params)

            
        # Playwright-required actions (headless scraping only)
        try:
            if action == "search": return self._search_pw(params)
            elif action == "get_page_content": return self._get_page_content(params)
            elif action == "take_screenshot": return self._take_screenshot(params)
            elif action == "click_element": return self._click_element(params)
            elif action == "fill_form": return self._fill_form(params)
            elif action == "run_javascript": return self._run_javascript(params)
            elif action == "close": return self._close_browser()
            else:
                return ToolResult(success=False, error=f"Unknown browser action: {action}")
        except Exception as e:
            return ToolResult(success=False, error=f"Browser action '{action}' failed: {e}")

    def _get_page(self):
        """Lazily initialize Playwright."""
        if self._page is not None:
            return self._page

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise RuntimeError("playwright is not installed. Use 'extract_page' or install it.")

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=True)
        self._context = self._browser.new_context()
        self._page = self._context.new_page()
        return self._page

    def _close_browser(self) -> ToolResult:
        """Close playwright context."""
        if self._page:
            self._page.close()
            self._page = None
        if self._context:
            self._context.close()
            self._context = None
        if self._browser:
            self._browser.close()
            self._browser = None
        if self._playwright:
            self._playwright.stop()
            self._playwright = None
        return ToolResult(success=True, output="Browser closed successfully")

    # ─── Playwright Actions ────────────────────────────────────────────────



    def _search_pw(self, params: dict) -> ToolResult:
        query = params.get("query", "")
        if not query: return ToolResult(success=False, error="No search query provided")

        encoded = urllib.parse.quote_plus(query)
        url = f"https://www.duckduckgo.com/?q={encoded}"
        
        page = self._get_page()
        page.goto(url, wait_until="domcontentloaded")
        return ToolResult(success=True, output=f"Searched DuckDuckGo for: {query}")

    def _get_page_content(self, params: dict) -> ToolResult:
        page = self._get_page()
        try:
            from markdownify import markdownify as md
            content = page.content()
            markdown_content = md(content, strip=['a', 'img', 'script', 'style']).strip()
            if len(markdown_content) > 40000:
                markdown_content = markdown_content[:40000] + "\n\n...[Content Truncated]..."
            return ToolResult(success=True, output=markdown_content)
        except ImportError:
            return ToolResult(success=True, output=page.inner_text("body"))

    def _take_screenshot(self, params: dict) -> ToolResult:
        path = params.get("path", "browser_screenshot.png")
        page = self._get_page()
        page.screenshot(path=path)
        return ToolResult(success=True, output=f"Screenshot saved to {path}")

    def _click_element(self, params: dict) -> ToolResult:
        selector = params.get("selector", "")
        if not selector: return ToolResult(success=False, error="No selector provided")
        page = self._get_page()
        page.click(selector)
        return ToolResult(success=True, output=f"Clicked element: {selector}")

    def _fill_form(self, params: dict) -> ToolResult:
        selector = params.get("selector", "")
        value = params.get("value", "")
        if not selector: return ToolResult(success=False, error="No selector provided")
        page = self._get_page()
        page.fill(selector, value)
        return ToolResult(success=True, output=f"Filled {selector} with value")

    def _run_javascript(self, params: dict) -> ToolResult:
        script = params.get("script", "")
        if not script: return ToolResult(success=False, error="No script provided")
        page = self._get_page()
        result = page.evaluate(script)
        return ToolResult(success=True, output=f"JS Execution Result: {result}")

    # ─── System Browser (Primary for open_url) ─────────────────────────────

    def _open_url_system(self, params: dict) -> ToolResult:
        """Opens a URL in the user's default system browser. Fast and reliable.
        Vision_control handles all subsequent page interaction."""
        import webbrowser
        import time

        url = params.get("url", "")
        if not url:
            return ToolResult(success=False, error="No URL provided")
        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        try:
            logger.info(f"Opening URL in system browser: {url}", "TOOL:browser_control")
            webbrowser.open(url)
            time.sleep(1)  # Give the browser time to open
            return ToolResult(
                success=True,
                output=(
                    f"Opened {url} in the system browser. "
                    f"The page is now visible on screen. "
                    f"Use vision_control with action='batch_execute' to interact with the page."
                ),
                context_updates={
                    "current_url": url,
                    "app_name": "browser",
                    "page_state": "loading",
                }
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to open URL: {e}")

    # ─── Search Site (Deterministic URL) ─────────────────────────────────────

    def _search_site(self, params: dict) -> ToolResult:
        """Search ANY website using deterministic URL patterns + Google site: fallback."""
        import webbrowser
        import time
        from tools.search_patterns import get_search_url

        site = params.get("site", "google").strip()
        query = params.get("query", "").strip()
        if not query:
            return ToolResult(success=False, error="No search query provided")

        url = get_search_url(site, query)
        logger.info(f"search_site: {site} → {url}", "TOOL:browser_control")

        try:
            webbrowser.open(url)
            time.sleep(1)
            return ToolResult(
                success=True,
                output=(
                    f"Opened search results for '{query}' on {site}. "
                    f"URL: {url}. "
                    f"Use vision_control with action='batch_execute' to click on specific results."
                ),
                context_updates={
                    "current_url": url,
                    "app_name": "browser",
                    "page_state": "search_results",
                    "search_query": query,
                    "search_site": site,
                }
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to open search URL: {e}")

    # ─── Fast / Fallback Actions ──────────────────────────────────────────

    def _extract_page(self, params: dict) -> ToolResult:
        """Fetches HTML and converts it to clean Markdown using requests."""
        url = params.get("url", "")
        if not url:
            return ToolResult(success=False, error="No URL provided for extraction")
            
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
            
        try:
            import requests
            from bs4 import BeautifulSoup
            from markdownify import markdownify as md
            
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
            resp = requests.get(url, headers=headers, timeout=15)
            resp.raise_for_status()
            
            soup = BeautifulSoup(resp.text, "html.parser")
            for el in soup(["script", "style", "nav", "header", "footer", "aside"]):
                el.decompose()
                
            markdown_content = md(str(soup), strip=['a', 'img']).strip()
            
            if len(markdown_content) > 40000:
                markdown_content = markdown_content[:40000] + "\n\n...[Content Truncated]..."
                
            return ToolResult(
                success=True,
                output=f"Extracted content from {url}:\n\n{markdown_content}",
                data={"url": url, "length": len(markdown_content)}
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Extraction failed for {url}: {e}")
            
    def _search_extract(self, params: dict) -> ToolResult:
        """Uses duckduckgo-search to get programmatic search results."""
        query = params.get("query", "")
        if not query:
            return ToolResult(success=False, error="No search query provided")
            
        try:
            from duckduckgo_search import DDGS
            import warnings
            warnings.filterwarnings("ignore")

            results = []
            try:
                results = list(DDGS().text(query, max_results=5))
            except Exception:
                pass

            if not results:
                try:
                    results = list(DDGS().text(query, backend="html", max_results=5))
                except Exception:
                    pass

            if not results:
                return ToolResult(success=True, output=f"Search returned 0 results for '{query}'. Try a broader query.")

            formatted = f"Search Results for '{query}':\n\n"
            for i, r in enumerate(results, 1):
                formatted += f"{i}. {r.get('title', 'Unknown Title')}\n"
                formatted += f"   URL: {r.get('href', '')}\n"
                formatted += f"   Snippet: {r.get('body', '')}\n\n"

            return ToolResult(
                success=True,
                output=formatted,
                data={"query": query, "results_count": len(results)}
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Search extraction failed: {e}")

    def __del__(self):
        try:
            self._close_browser()
        except:
            pass

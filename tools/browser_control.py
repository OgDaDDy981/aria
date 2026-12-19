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

import weakref
from config import BROWSER_PROFILE_DIR, DOWNLOADS_DIR, SCREENSHOT_TEMP_DIR
from core.lifecycle import lifecycle_manager
from memory.logger import logger
from safety.security import Sandbox, SideEffectCategory, wrap_untrusted_content
from tools.search_patterns import get_search_url
from tools.registry import ToolResult
from tools import win_pointer

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def sanitize_loopback_cdp_url(raw: str) -> str:
    """Return validated loopback-only CDP URL/port or '' if unsafe/invalid."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.isdigit():
        p = int(s)
        return f"http://127.0.0.1:{p}" if 1024 <= p <= 65535 else ""
    try:
        pu = urllib.parse.urlparse(s if "://" in s else f"http://{s}")
    except Exception:
        return ""
    if pu.scheme.lower() not in ("http", "https", "ws", "wss"):
        return ""
    host = (pu.hostname or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        return ""
    port = pu.port
    if port is not None and not (1024 <= port <= 65535):
        return ""
    return s


class BrowserControlTool:
    DESCRIPTION = "Web reader/browser: extract_page, navigate, click, fill, select_option, batch, press, scroll, media_action."
    CAPABILITIES = [
        "web_search", "page_extract", "navigate", "dom_inspect", "click", "click_ref",
        "fill", "type_and_submit", "press", "press_key", "select_option", "scroll",
        "wait_for", "wait_and_observe", "switch_tab", "search_and_select",
        "media_control", "media_action", "download_file", "screenshot",
    ]
    SIDE_EFFECTS = "browser_navigation_interaction_and_external_submissions"
    VERIFICATION_CAPABILITIES = ["http_status", "url_title", "structured_dom_state", "field_value_match", "outgoing_message_dom", "media_playback_time_advance", "file_size"]
    SAFE_TO_RETRY = False
    ACTION_SPECS = {
        "search_extract": {"summary": "Web search via DuckDuckGo", "required_params": ["query"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "extract_page": {"summary": "HTTP fetch and extract text", "required_params": ["url"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "open_url": {"summary": "Open URL in default browser", "required_params": ["url"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "search_site": {"summary": "Open site search URL", "required_params": ["query"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "navigate": {"summary": "Navigate browser to URL and inspect live viewport controls", "required_params": ["url"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "open": {"summary": "Open URL in active browser and inspect live viewport controls", "required_params": ["url"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "get_state": {"summary": "Inspect structured DOM, numbered viewport controls, dialogs, media, and tabs", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "snapshot_interactive": {"summary": "Capture compact numbered interactive element snapshot", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "click": {"summary": "Smoothly move cursor to disambiguated UI control and click", "any_of_params": [["element_id", "ref", "name", "selector", "role", "som_index"]], "preconditions": ["active_page"], "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "side_effects": "ui_click_or_submit", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "click_ref": {"summary": "Smoothly move cursor to visible numbered element ref (e.g. 'e1' or '@e1') and click", "any_of_params": [["element_id", "ref", "som_index", "name", "selector"]], "preconditions": ["active_page"], "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "side_effects": "ui_click_or_submit", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "fill": {"summary": "Fill input/textarea/contenteditable target and verify value", "any_of_params": [["element_id", "ref", "name", "selector", "role"]], "required_params": ["value"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_input", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "fill_ref": {"summary": "Highlight/focus input ref and fill text with value verification", "any_of_params": [["element_id", "ref", "name", "selector", "role"]], "required_params": ["value"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_input", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "type_and_submit": {"summary": "Click/focus input ref, type query/text, verify, and press Enter to submit", "any_of_params": [["element_id", "ref", "name", "selector", "role"]], "required_params": ["value"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_input", "risk_level": "low", "permission_level": "context", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "press": {"summary": "Press keyboard key in active page/element", "required_params": ["key"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_key_or_submit", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "press_key": {"summary": "Press keyboard key in active page/element", "required_params": ["key"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_key_or_submit", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "select_option": {"summary": "Select dropdown option and verify value", "any_of_params": [["element_id", "ref", "name", "selector"]], "required_params": ["value"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_input", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "batch": {"summary": "Batch safe form actions (fill, select_option, check, uncheck)", "required_params": ["steps"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_input", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "scroll": {"summary": "Scroll active page and re-observe viewport", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "back": {"summary": "Navigate back in browser history and re-observe", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "forward": {"summary": "Navigate forward in browser history and re-observe", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "hover": {"summary": "Move pointer to hover over element ref", "any_of_params": [["element_id", "ref", "name", "selector"]], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "drag": {"summary": "Drag from source ref to target_ref", "any_of_params": [["element_id", "ref"]], "required_params": ["target_ref"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.UI_INPUT, "side_effects": "ui_input", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "eval_fast": {"summary": "Execute bounded synchronous DOM evaluation (<100ms, zero waiting locators)", "any_of_params": [["value", "query"]], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "wait_for": {"summary": "Wait briefly for selector or text to appear", "any_of_params": [["name", "selector"]], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "wait_and_observe": {"summary": "Wait briefly (<= 3s) for dynamic UI settle and re-observe", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "switch_tab": {"summary": "Switch active browser tab by index", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "search_on_page": {"summary": "Open optional URL, dismiss consent banners, submit search query in visible searchbox, and return numbered results", "required_params": ["query"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "open_result_and_verify": {"summary": "Highlight and click chosen result ref, verify navigation delta, and optionally verify HTML5 playback", "any_of_params": [["ref", "element_id", "name", "query"]], "preconditions": ["active_page"], "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "search_and_select": {"summary": "Search site and select exact matching entity", "required_params": ["query"], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "browser_navigation", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "media_control": {"summary": "Control and verify HTML5 media playback", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.MEDIA_CONTROL, "side_effects": "media_playback", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "media_action": {"summary": "Control and empirically verify HTML5 media playback", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.MEDIA_CONTROL, "side_effects": "media_playback", "risk_level": "low", "permission_level": "auto", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "download_file": {"summary": "Download file to sandbox", "required_params": ["url"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_write", "risk_level": "medium", "permission_level": "ask", "safe_to_retry": False, "idempotency": "pre_commit_only"},
        "screenshot": {"summary": "Capture temporary page screenshot on demand", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "temp_file", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "som_inspect": {"summary": "On-demand Set-of-Mark numbered overlay for unlabeled/custom controls", "required_params": [], "preconditions": ["active_page"], "effect_category": SideEffectCategory.READ_ONLY, "side_effects": "none", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "som_click": {"summary": "Smoothly move cursor and click control by Set-of-Mark index #N", "required_params": ["som_index"], "preconditions": ["active_page"], "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "side_effects": "ui_click_or_submit", "risk_level": "medium", "permission_level": "context", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "close": {"summary": "Close Playwright browser session", "required_params": [], "effect_category": SideEffectCategory.NAVIGATION, "side_effects": "session_close", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
    }

    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "navigate", "open", "get_state", "snapshot_interactive",
                    "click_ref", "click", "hover", "drag", "type_and_submit",
                    "fill", "fill_ref", "press_key", "press", "select_option", "batch", "scroll", "back", "forward", "eval_fast",
                    "wait_and_observe", "wait_for", "switch_tab",
                    "search_on_page", "open_result_and_verify", "search_and_select",
                    "media_action", "media_control", "download_file",
                    "screenshot", "som_inspect", "som_click", "close",
                    "search_extract", "extract_page", "open_url", "search_site",
                ],
                "description": "Web action: read-only ('extract_page','search_extract') or browser ('navigate','click','hover','drag','fill','press','select_option','scroll','back','forward','media_action','close').",
            },
            "ref": {"type": "string", "description": "Element ref (e1/@e1)."},
            "target_ref": {"type": "string", "description": "Target ref for drag."},
            "play_media": {"type": "boolean", "description": "Verify playback after open."},
            "query": {"type": "string", "description": "Search query."},
            "url": {"type": "string", "description": "URL."},
            "site": {"type": "string", "description": "Site name."},
            "target_kind": {"type": "string", "enum": ["channel_video", "video", "link", "conversation"]},
            "media_action": {"type": "string", "enum": ["play", "pause", "resume", "mute", "unmute", "inspect"]},
            "expected_channel": {"type": "string"},
            "browser_channel": {"type": "string"},
            "element_id": {"type": "string", "description": "Element ref (e1, e3)."},
            "som_index": {"type": "integer", "description": "SoM target index (#N)."},
            "objective": {"type": "string", "description": "SoM target hint."},
            "locator_type": {"type": "string", "enum": ["role", "text", "label", "placeholder", "selector"]},
            "role": {"type": "string"},
            "name": {"type": "string"},
            "selector": {"type": "string"},
            "context_hint": {"type": "string"},
            "value": {"type": "string", "description": "Text to type (fill), option label/value (select_option), or JS expression (eval_fast)."},
            "key": {"type": "string"},
            "direction": {"type": "string", "enum": ["down", "up", "top", "bottom"]},
            "wait_ms": {"type": "integer"},
            "tab_index": {"type": "integer"},
            "press_enter": {"type": "boolean"},
            "submit": {"type": "boolean"},
            "interaction_mode": {"type": "string", "enum": ["auto", "physical", "semantic"]},
            "steps": {
                "type": "array",
                "description": "Batch: [{action:'fill'|'select_option'|'check'|'uncheck',ref:'e1',value:''}].",
                "items": {"type": "object"},
            },
            "max_results": {"type": "integer"},
        },
    }

    def __init__(
        self,
        sandbox: Sandbox | None = None,
        inference_manager: Any = None,
        profile_dir: Path | str | None = None,
        agent_browser: Any = None,
    ) -> None:
        self.sandbox = sandbox or Sandbox()
        self.inference = inference_manager
        self._profile_dir = Path(profile_dir) if profile_dir else BROWSER_PROFILE_DIR
        self._ab_driver: Any = agent_browser
        self._injected_ab_driver: bool = agent_browser is not None
        self._using_agent_browser: bool = False
        self._overlay_cb: Callable[[dict[str, Any]], None] | None = None
        self._perm_push_responses: dict[str, dict[str, Any]] = {}
        self._control_push_action: str = ""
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
        self._cursor_pos: tuple[float, float] = (24.0, 24.0)
        self._dead_targets_by_url: dict[str, set[str]] = {}
        self._owned_pids: set[int] = set()
        self._pw_driver_pid: int = 0
        self_ref = weakref.ref(self)
        self._lifecycle_hook_id = f"browser_control:{id(self)}"
        lifecycle_manager.register_shutdown_hook(
            self._lifecycle_hook_id,
            lambda: self_ref() is not None and self_ref().shutdown_all_browsers(),
            priority=22,
            idle_reclaim=True,
            lease_key="browser",
        )

    def has_active_page(self) -> bool:
        return bool(self._page is not None or self._using_agent_browser)

    def set_overlay_callback(self, cb: Callable[[dict[str, Any]], None] | None) -> None:
        self._overlay_cb = cb

    def _handle_overlay_push(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        etype = str(payload.get("type") or "")
        if etype == "permission":
            rid = str(payload.get("id") or "")
            if rid:
                self._perm_push_responses[rid] = {"resolved": True, "approved": bool(payload.get("approved", False))}
        elif etype == "control":
            act = str(payload.get("action") or "").lower().strip()
            if act in ("pause", "stop"):
                self._control_push_action = act
        cb = self._overlay_cb
        if cb is not None:
            try:
                cb(payload)
            except Exception:
                pass

    def _get_agent_browser(self, *, browser_channel: str = "") -> Any:
        # Persistent Playwright (System Chrome) is the sole browser backend.
        return self._ab_driver if self._injected_ab_driver else None

    def _should_use_agent_browser(self, params: dict[str, Any] | None = None) -> bool:
        if not self._injected_ab_driver or self._ab_driver is None:
            return False
        if self._page is not None and not self._using_agent_browser:
            return False
        if params and str(params.get("backend") or "").lower() == "playwright":
            return False
        return bool(hasattr(self._ab_driver, "is_available") and self._ab_driver.is_available())

    @staticmethod
    def _build_obs_from_ab(ab_snap: dict[str, Any], *, url_fallback: str = "") -> dict[str, Any]:
        url = str(ab_snap.get("url") or url_fallback or "")
        origin = ""
        if url:
            try:
                pu = urllib.parse.urlparse(url)
                origin = f"{pu.scheme}://{pu.netloc}" if pu.scheme and pu.netloc else ""
            except Exception:
                origin = ""
        elems = list(ab_snap.get("elements") or [])
        ms = dict(ab_snap.get("media_state") or {"has_media": False, "paused": True, "current_time": 0.0, "currentTime": 0.0})
        obs: dict[str, Any] = {
            "url": url,
            "origin": origin,
            "title": str(ab_snap.get("title") or ""),
            "ready_state": "complete",
            "interactive_elements": elems,
            "som_marks": [],
            "media_state": ms,
            "dialogs": list(ab_snap.get("dialogs") or []),
            "tab_count": 1,
            "active_tab_index": 0,
            "tabs": [{"index": 0, "url": url, "title": str(ab_snap.get("title") or "")}],
            "chat_state": dict(ab_snap.get("chat_state") or {"header": "", "active_header": "", "messages": []}),
            "focused": next((e for e in elems if e.get("focused")), {}),
            "auth_state": {
                "auth_required": bool(ab_snap.get("auth_required")),
                "has_login_form": bool(ab_snap.get("auth_required")),
                "has_password_field": bool(ab_snap.get("auth_required")),
            },
            "visible_lines": list(ab_snap.get("visible_lines") or []),
            "visible_excerpt": " | ".join(ab_snap.get("visible_lines") or [])[:450],
        }
        obs["page_kind"] = BrowserControlTool._classify_page_kind(obs)
        return obs

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._pw_thread is not None and self._pw_thread.is_alive() and self._pw_queue is not None:
                return
            q: queue.Queue = queue.Queue()
            self._pw_queue = q

            def _worker_loop(local_q: queue.Queue) -> None:
                while True:
                    item = local_q.get()
                    if item is None:
                        break
                    fn, res_ev, box = item
                    try:
                        box["val"] = fn()
                    except Exception as exc:
                        box["err"] = exc
                    finally:
                        res_ev.set()

            def _stop_pw_thread() -> None:
                try:
                    q.put(None)
                except Exception:
                    pass

            self._pw_thread = threading.Thread(target=_worker_loop, args=(q,), daemon=True, name="ARIA-Playwright-Worker")
            self._pw_thread.start()
            lifecycle_manager.register_thread(
                f"playwright-worker:{id(self)}",
                self._pw_thread,
                stop_fn=_stop_pw_thread,
                join_timeout=1.5,
            )

    def _reset_stuck_worker(self) -> None:
        """Detach a timed-out/wedged Playwright worker thread so subsequent commands never block behind it."""
        with self._lock:
            old_q = self._pw_queue
            old_ctx = self._context
            old_cdp = self._cdp_browser
            old_pw = self._playwright
            was_cdp = self._using_cdp
            self._pw_queue = None
            self._pw_thread = None
            self._page = None
            self._context = None
            self._cdp_browser = None
            self._playwright = None
            self._using_cdp = False
            self._current_headless = None
            self._current_channel = ""
            self._last_obs = None
            self._dead_targets_by_url = {}
            if old_q is not None:
                def _cleanup_abandoned() -> None:
                    try:
                        if old_ctx is not None and not was_cdp:
                            old_ctx.close()
                    except Exception:
                        pass
                    try:
                        if old_cdp is not None:
                            old_cdp.close()
                    except Exception:
                        pass
                    try:
                        if old_pw is not None:
                            old_pw.stop()
                    except Exception:
                        pass

                try:
                    old_q.put_nowait((_cleanup_abandoned, threading.Event(), {}))
                except Exception:
                    pass
                try:
                    old_q.put_nowait(None)
                except Exception:
                    pass

    def _run_pw(self, fn: Callable[[], Any], timeout: float = 10.0) -> Any:
        """Execute Playwright sync API work strictly on its owning worker thread with bounded non-wedging timeout."""
        if threading.current_thread() is self._pw_thread:
            return fn()
        self._ensure_worker()
        ev = threading.Event()
        box: dict[str, Any] = {}
        q = self._pw_queue
        assert q is not None
        q.put((fn, ev, box))
        if not ev.wait(timeout=timeout):
            logger.warning(f"Playwright worker operation exceeded {timeout:.1f}s timeout; resetting worker handle cleanly.", "BROWSER")
            self._reset_stuck_worker()
            raise TimeoutError(f"Playwright operation timed out after {timeout:.1f}s on browser worker thread.")
        if "err" in box:
            exc = box["err"]
            err_l = str(exc).lower()
            if any(tok in err_l for tok in ("target page, context or browser has been closed", "browser has been closed", "target closed")):
                try:
                    self._close_browser_on_worker()
                except Exception:
                    self._page = None
            raise exc
        return box.get("val")

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if params.get("ref") and not params.get("element_id"):
            params = {**params, "element_id": params["ref"]}
        action = str(params.get("action") or "search_extract").lower().strip()
        if action != "close" and lifecycle_manager.is_shutting_down:
            return ToolResult(success=False, error="ARIA is shutting down.")
        dispatch = {
            "search_extract": self._search_extract,
            "extract_page": self._extract_page,
            "open_url": self._open_url,
            "search_site": self._search_site,
            "navigate": self._navigate,
            "open": self._navigate,
            "get_state": self._get_state,
            "snapshot_interactive": self._get_state,
            "click": self._click,
            "click_ref": self._click_ref,
            "hover": self._hover,
            "drag": self._drag,
            "fill": self._fill,
            "fill_ref": self._fill,
            "type": self._fill,
            "type_and_submit": self._type_and_submit,
            "press": self._press,
            "press_key": self._press,
            "select_option": self._select_option,
            "batch": self._batch_form,
            "scroll": self._scroll,
            "back": self._back,
            "forward": self._forward,
            "eval_fast": self._eval_fast,
            "wait_for": self._wait_for,
            "wait_and_observe": self._wait_and_observe,
            "switch_tab": self._switch_tab,
            "search_on_page": self._search_on_page,
            "open_result_and_verify": self._open_result_and_verify,
            "search_and_select": self._search_and_select,
            "media_control": self._media_control,
            "media_action": self._media_control,
            "download_file": self._download_file,
            "screenshot": self._screenshot,
            "som_inspect": self._som_inspect,
            "som_click": self._som_click,
            "close": self._close_browser,
        }
        handler = dispatch.get(action)
        if not handler:
            return ToolResult(success=False, error=f"Unsupported browser action: '{action}'")
        if action == "close":
            return handler(params)
        with lifecycle_manager.dependency_lease("browser", owner=f"browser:{action}"):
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
        """Fast zero-browser HTTP reader preferring `trafilatura` (fast=True Markdown) with BS4 fallback."""
        url = str(params.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, error="URL is required for extract_page.")
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        # On interactive SPAs already open in agent-browser/Playwright, static requests.get misses JS-rendered UI.
        try:
            if self.has_active_page():
                active_url = ""
                if self._using_agent_browser and self._ab_driver is not None:
                    active_url = str(self._ab_driver.get_url() or "")
                elif self._page is not None:
                    active_url = str(getattr(self._page, "url", "") or "")
                if active_url and active_url.split("#")[0].rstrip("/") == url.split("#")[0].rstrip("/"):
                    live_res = self._get_state({"action": "get_state"})
                    if live_res.success:
                        hint = "NOTE: Active JS browser session already open on this URL — returned live DOM/controls instead of static HTTP scrape.\n"
                        live_res.output = hint + (live_res.output or "")
                        return live_res
        except Exception:
            pass
        try:
            import requests
            from bs4 import BeautifulSoup

            resp = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                timeout=12,
            )
            resp.raise_for_status()
            final_url = str(resp.url or url)

            page_title = final_url
            m_title = re.search(r"<title[^>]*>([\s\S]*?)</title>", resp.text, re.IGNORECASE)
            if m_title:
                page_title = re.sub(r"\s+", " ", m_title.group(1)).strip()[:140] or final_url

            markdown_content = ""
            reader_engine = "bs4_markdownify"
            try:
                import trafilatura

                extracted = trafilatura.extract(
                    resp.text,
                    url=final_url,
                    fast=True,
                    output_format="markdown",
                    include_links=True,
                    with_metadata=True,
                    include_comments=False,
                )
                if extracted and extracted.strip():
                    markdown_content = extracted.strip()
                    reader_engine = "trafilatura"
            except Exception:
                markdown_content = ""

            if not markdown_content:
                from markdownify import markdownify as md

                soup = BeautifulSoup(resp.text, "html.parser")
                if soup.title and soup.title.string:
                    page_title = soup.title.string.strip()[:140] or page_title
                for el in soup(["script", "style", "nav", "header", "footer", "aside", "noscript"]):
                    el.decompose()
                markdown_content = md(str(soup), strip=["img"]).strip()

            if len(markdown_content) > 20000:
                markdown_content = markdown_content[:20000] + "\n\n[... Truncated ...]"
            wrapped, flags = wrap_untrusted_content(final_url, markdown_content)
            return ToolResult(
                success=bool(markdown_content),
                output=f"URL: {final_url}\nTitle: {page_title}\nReader: {reader_engine}\n\n{wrapped}",
                data={
                    "url": final_url,
                    "title": page_title,
                    "engine": reader_engine,
                    "length": len(markdown_content),
                    "injection_flags": flags,
                },
                context_updates={"current_url": final_url, "page_state": page_title},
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
            raw_cdp = str(cdp_url or db.get_pref("browser_cdp_url", "http://127.0.0.1:9222") or "http://127.0.0.1:9222").strip()
        except Exception:
            cdp_on = bool(use_cdp)
            raw_cdp = str(cdp_url or "http://127.0.0.1:9222").strip()
        resolved_cdp_url = sanitize_loopback_cdp_url(raw_cdp)
        if cdp_on and not resolved_cdp_url:
            raise RuntimeError(f"Rejected non-loopback CDP endpoint {raw_cdp!r}; only loopback hosts are permitted.")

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

        if lifecycle_manager.is_shutting_down:
            raise RuntimeError("ARIA is shutting down; cannot start browser session.")
        if not lifecycle_manager.auto_start_dependencies:
            raise RuntimeError("Automatic dependency startup is disabled by user preference.")

        from playwright.sync_api import sync_playwright

        before_pw_pids = lifecycle_manager.snapshot_child_pids()
        self._playwright = sync_playwright().start()
        try:
            proc_drv = getattr(getattr(getattr(getattr(self._playwright, "_impl_obj", None), "_connection", None), "_transport", None), "_proc", None)
            dpid = int(getattr(proc_drv, "pid", 0) or 0)
            if dpid > 0:
                self._pw_driver_pid = dpid
                self._owned_pids.add(dpid)
                lifecycle_manager.register_process(
                    proc_drv,
                    "playwright-driver",
                    category="browser",
                    owned=True,
                    dependency_key="browser",
                )
        except Exception:
            pass
        for npid in lifecycle_manager.snapshot_child_pids() - before_pw_pids:
            self._owned_pids.add(npid)
            lifecycle_manager.register_process(
                npid,
                "playwright-node",
                category="browser",
                owned=True,
                dependency_key="browser",
            )

        # Opt-in live browser session handoff over Chrome DevTools Protocol (CDP)
        if cdp_on:
            try:
                browser = self._playwright.chromium.connect_over_cdp(resolved_cdp_url)
                self._cdp_browser = browser
                self._using_cdp = True
                self._context = browser.contexts[0] if browser.contexts else browser.new_context()
                self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
                self._page.set_default_timeout(7000)
                self._current_headless = False
                self._current_channel = "cdp"
                lifecycle_manager.register_external_service(
                    "browser",
                    "external-chrome-cdp",
                    detail=resolved_cdp_url,
                )
                logger.info(f"Playwright connected via CDP handoff to {resolved_cdp_url}", "BROWSER")
                return self._page
            except Exception as cdp_err:
                self._close_browser_on_worker()
                raise RuntimeError(
                    f"Could not attach over CDP at {resolved_cdp_url}: {cdp_err}. "
                    "Start Chrome/Edge with --remote-debugging-port=9222 or disable Live Browser CDP Handoff in Settings."
                ) from cdp_err

        self._using_cdp = False
        base_profile_dir = self._profile_dir or BROWSER_PROFILE_DIR
        base_profile_dir.mkdir(parents=True, exist_ok=True)
        channels = ["chrome", "msedge", None] if pref == "chrome" else ["msedge", "chrome", None]
        last_err = None
        for ch in channels:
            try:
                profile_sub = base_profile_dir / (ch or "default")
                profile_sub.mkdir(parents=True, exist_ok=True)
                before_launch_pids = lifecycle_manager.snapshot_child_pids()
                kwargs: dict[str, Any] = {
                    "user_data_dir": str(profile_sub),
                    "headless": headless,
                    "accept_downloads": True,
                    "args": [
                        "--no-first-run",
                        "--disable-session-crashed-bubble",
                        "--hide-crash-restore-bubble",
                        "--disable-restore-session-state",
                    ],
                }
                if ch:
                    kwargs["channel"] = ch
                self._context = self._playwright.chromium.launch_persistent_context(**kwargs)
                if not headless:
                    try:
                        from tools.aria_overlay import build_init_overlay_js
                        self._context.expose_function("ariaOverlayPush", self._handle_overlay_push)
                        self._context.add_init_script(build_init_overlay_js())
                    except Exception:
                        pass
                for bpid in lifecycle_manager.snapshot_child_pids() - before_launch_pids:
                    self._owned_pids.add(bpid)
                    lifecycle_manager.register_process(
                        bpid,
                        f"aria-browser-{ch or 'chromium'}",
                        category="browser",
                        owned=True,
                        dependency_key="browser",
                    )

                def _on_new_page(new_p) -> None:
                    try:
                        new_p.set_default_timeout(7000)
                        has_opener = False
                        try:
                            has_opener = new_p.opener() is not None
                        except Exception:
                            has_opener = False
                        cur_dead = self._page is None
                        if not cur_dead:
                            try:
                                cur_dead = self._page.is_closed()
                            except Exception:
                                cur_dead = True
                        if cur_dead or has_opener:
                            self._page = new_p
                    except Exception:
                        pass

                try:
                    self._context.on("page", _on_new_page)
                except Exception:
                    pass
                existing_pages = list(self._context.pages)
                self._page = existing_pages[0] if existing_pages else self._context.new_page()
                for extra_p in existing_pages[1:]:
                    try:
                        if extra_p is not self._page and not extra_p.is_closed():
                            extra_p.close()
                    except Exception:
                        pass
                self._page.set_default_timeout(7000)
                self._current_headless = headless
                self._current_channel = ch or "bundled"
                logger.info(f"Playwright started using channel={self._current_channel} (headless={headless})", "BROWSER")
                return self._page
            except Exception as e:
                last_err = e
                continue
        raise RuntimeError(f"Could not start Playwright browser: {last_err}")

    def _effective_headless(self, params: dict[str, Any]) -> bool:
        tmeta = params.get("_trusted_meta") or {}
        mode = str(tmeta.get("execution_mode") or "").lower().strip()
        if tmeta.get("enforce_visibility_policy") or mode in ("interactive", "background"):
            if mode == "background":
                return True
            if mode == "interactive":
                return False
            if "default_headless" in tmeta and tmeta["default_headless"] is not None:
                return bool(tmeta["default_headless"])
        if "default_headless" in tmeta and tmeta["default_headless"] is not None:
            return bool(tmeta["default_headless"])
        if "headless" in params and params["headless"] is not None:
            return bool(params["headless"])
        if self._current_headless is not None:
            return self._current_headless
        return True

    def _allow_physical_pointer(self, params: dict[str, Any]) -> bool:
        if self._effective_headless(params):
            return False
        tmeta = params.get("_trusted_meta") or {}
        if tmeta.get("allow_physical_input") is False:
            return False
        imode = str(params.get("interaction_mode") or "auto").lower().strip()
        if imode in ("semantic", "semantic_dom", "dom_only"):
            return False
        return True

    def _collect_structured_observation(self, page) -> dict[str, Any]:
        """Collect compact, prioritized, security-aware viewport DOM/a11y/media/auth observation."""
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

        _obs_script = """() => {
                const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
                const vh = window.innerHeight || document.documentElement.clientHeight || 800;
                const isVis = (el) => {
                    if (!el || !el.getBoundingClientRect) return false;
                    if (el.id === 'aria-overlay-host' || (el.closest && el.closest('#aria-overlay-host'))) return false;
                    if (typeof el.checkVisibility === 'function') {
                        if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
                    } else {
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) <= 0.02) return false;
                    }
                    const r = el.getBoundingClientRect();
                    return r.width > 2 && r.height > 2;
                };
                const inViewport = (r) => r.right > 0 && r.bottom > 0 && r.left < vw && r.top < vh;
                const clean = (s, n = 120) => String(s || '').replace(/\\s+/g, ' ').trim().slice(0, n);
                const roleOf = (el) => {
                    const r = (el.getAttribute('role') || '').toLowerCase();
                    const tag = el.tagName.toLowerCase();
                    const ariaLbl = el.getAttribute('aria-label') || '';
                    const ph = el.getAttribute('placeholder') || '';
                    const nm = el.getAttribute('name') || '';
                    const idStr = el.id || '';
                    const isSearchHint = /search/i.test(ariaLbl + ' ' + ph + ' ' + nm + ' ' + idStr);
                    if (tag === 'input') {
                        const t = (el.getAttribute('type') || 'text').toLowerCase();
                        if (t === 'submit' || t === 'button') return 'button';
                        if (t === 'checkbox') return 'checkbox';
                        if (t === 'radio') return 'radio';
                        if (t === 'search' || isSearchHint) return 'searchbox';
                        return r || 'textbox';
                    }
                    if (tag === 'textarea') return isSearchHint ? 'searchbox' : (r || 'textbox');
                    if (r === 'combobox' && isSearchHint) return 'searchbox';
                    if (r) return r;
                    if (tag === 'a') return 'link';
                    if (tag === 'button') return 'button';
                    if (tag === 'select') return 'combobox';
                    if (tag === 'video' || tag === 'audio') return tag;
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
                        try {
                            const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                            if (lab) return clean(lab.innerText, 100);
                        } catch (e) {}
                    }
                    const wrapLab = el.closest('label');
                    if (wrapLab) return clean(wrapLab.innerText, 100);
                    const imgAlt = el.querySelector && el.querySelector('img[alt]') ? el.querySelector('img[alt]').getAttribute('alt') : '';
                    return clean(el.getAttribute('placeholder') || el.getAttribute('title') || el.innerText || el.value || imgAlt || '', 100);
                };

                // Preserve stable monotonic data-aria-id refs across SPA re-renders so earlier eN IDs never silently shift to unrelated controls.
                if (typeof window.__ariaNextRef !== 'number' || window.__ariaNextRef < 1) {
                    window.__ariaNextRef = 1;
                    try {
                        document.querySelectorAll('[data-aria-id]').forEach(n => {
                            const m = /^e(\\d+)$/.exec(n.getAttribute('data-aria-id') || '');
                            if (m) window.__ariaNextRef = Math.max(window.__ariaNextRef, Number(m[1]) + 1);
                        });
                    } catch (e) {}
                }

                // Walk document + open shadowRoots up to bounded node cap, filtering out non-navigating outer containers
                const interactiveSelector = 'button, a[href], input:not([type="hidden"]), textarea, select, [contenteditable="true"], [role="button"], [role="link"], [role="textbox"], [role="searchbox"], [role="combobox"], [role="option"], [role="menuitem"], [role="tab"], [role="switch"], [role="checkbox"], [role="radio"], [onclick], [tabindex]:not([tabindex="-1"]), video, audio, summary';
                const strongRoles = new Set(['button', 'link', 'textbox', 'searchbox', 'combobox', 'option', 'menuitem', 'tab', 'switch', 'checkbox', 'radio', 'video', 'audio']);
                const collected = [];
                const seenEls = new Set();
                const labeledHrefPaths = new Set();
                const roots = [document];
                const seenRoots = new Set([document]);
                let visitedNodes = 0;

                const hrefPathOf = (el) => {
                    const rawHref = (el.getAttribute && el.getAttribute('href')) || '';
                    if (!rawHref || /^javascript:/i.test(rawHref.trim()) || rawHref.trim() === '#') return '';
                    try {
                        const u = new URL(el.href || rawHref, location.href);
                        if (u.origin && location.origin && u.origin !== location.origin) {
                            return clean((u.pathname || '/') + (u.search || ''), 90);
                        }
                        const h = (u.hash && (u.hash.startsWith('#/') || u.hash.startsWith('#watch') || u.hash.startsWith('#play') || u.hash.startsWith('#v'))) ? u.hash : '';
                        return clean((u.pathname || '/') + (u.search || '') + h, 90);
                    } catch (e) {
                        return clean(rawHref, 90);
                    }
                };

                const cardTextHint = (el) => {
                    const card = el.closest && el.closest('article, li, [role="listitem"], [class*="card" i], [class*="item" i], [class*="video" i], [class*="result" i], ytd-video-renderer, ytd-rich-item-renderer, ytd-grid-video-renderer, ytd-lockup-view-model');
                    if (!card) return '';
                    return clean(card.innerText || '', 180);
                };

                const classifyKind = (el, role, tag, name, hrefPath, inDlg) => {
                    if (role === 'searchbox') return 'searchbox';
                    if (tag === 'select' || role === 'combobox') return 'combobox';
                    if (tag === 'textarea' || el.isContentEditable || (tag === 'input' && !['button','submit','checkbox','radio'].includes((el.getAttribute('type') || '').toLowerCase())) || role === 'textbox') return 'textbox';
                    if (tag === 'video' || tag === 'audio') return 'media_player';
                    if (tag === 'canvas') return 'canvas';

                    const inTabList = Boolean(role === 'tab' || (el.closest && el.closest('[role="tablist"], nav[aria-label*="tab" i], [role="navigation"][aria-label*="channel" i], tp-yt-paper-tabs')));
                    const cleanPath = (hrefPath || '').split('?')[0].split('#')[0].toLowerCase().replace(/\\/+$/, '');
                    const lowerName = (name || '').trim().toLowerCase();
                    const isTabSegment = /\\/(?:videos|streams|live|shorts|reels|posts|playlists|episodes|tracks|articles|music|news|releases|podcasts)$/.test(cleanPath)
                        && !/[?&](?:v|id|video|track|item)=/.test((hrefPath || '').toLowerCase());
                    const isTabLabel = /^(?:videos|live|streams|shorts|reels|posts|playlists|episodes|tracks|articles|news|music|all|featured)$/.test(lowerName);
                    if ((role === 'tab' || inTabList || isTabSegment) && (isTabSegment || isTabLabel || role === 'tab')) {
                        return 'section_tab';
                    }

                    if (role === 'link' || tag === 'a') {
                        const hpLow = (hrefPath || '').toLowerCase();
                        const hasWatchOrItemQuery = /[?&](?:v|id|video|track|episode|story|item|post)=/.test(hpLow);
                        const isProfilePath = /^(?:\\/@[^/?#]+(?:\\/(?:featured|home|about))?|\\/(?:channel|channels|c|user|users|profile|profiles|author|authors|creator|creators|artist|artists)\\/[^/?#]+(?:\\/(?:featured|home|about))?)$/.test(cleanPath);
                        if (isProfilePath && !hasWatchOrItemQuery) {
                            return 'channel_link';
                        }
                        const isItemPath = (
                            /(?:^|\\/)(?:watch|video|videos|v|shorts|live|stream|track|song|album|episode|podcast|play|article|story|post|news)\\b/.test(hpLow)
                            || /#(watch|play)/.test(hpLow)
                            || hasWatchOrItemQuery
                        );
                        if (isItemPath && !isProfilePath) {
                            return 'playable_item_link';
                        }
                        const ctxHint = cardTextHint(el);
                        const hasMetaHint = /\\b\\d+:\\d{2}\\b|\\b\\d+\\s*(?:views?|watching|subscribers?|ago)\\b|\\b(?:live|hours?\\s+ago|days?\\s+ago|minutes?\\s+ago)\\b/i.test(ctxHint + ' ' + name);
                        if (hrefPath && name.length >= 10 && hasMetaHint && !/^\\/@[^/]+$/.test(cleanPath)) {
                            return 'playable_item_link';
                        }
                        if (/^@[a-z0-9_.-]{2,}/i.test(name.trim())) {
                            return 'channel_link';
                        }
                        return 'link';
                    }

                    if (role === 'button' || role === 'switch' || role === 'checkbox' || role === 'radio' || role === 'menuitem' || role === 'option' || tag === 'button' || tag === 'summary') {
                        return 'button';
                    }
                    return 'interactive_control';
                };

                const hasNestedAction = (el) => {
                    try {
                        return Boolean(el.querySelector('a[href], button, [role="link"], [role="button"], input:not([type="hidden"]), textarea, select'));
                    } catch (e) {
                        return false;
                    }
                };

                const gatherFromRoot = (root) => {
                    if (!root || !root.querySelectorAll) return;
                    let nodes = [];
                    try { nodes = root.querySelectorAll(interactiveSelector); } catch (e) { nodes = []; }
                    for (const el of nodes) {
                        if (collected.length >= 140 || seenEls.has(el)) continue;
                        if (el.id === 'aria-visual-cursor' || el.id === 'aria-target-highlight') continue;
                        seenEls.add(el);
                        if (!isVis(el)) continue;
                        const tag = el.tagName.toLowerCase();
                        const role = roleOf(el);
                        const hp = hrefPathOf(el);
                        const hasOnclick = el.hasAttribute && el.hasAttribute('onclick');
                        // Filter out generic container wrappers lacking href/role/onclick or wrapping inner clickable links/buttons
                        if (!hp && !strongRoles.has(role) && tag !== 'input' && tag !== 'textarea' && tag !== 'select' && tag !== 'summary') {
                            if (hasNestedAction(el) || !hasOnclick) continue;
                        }
                        if ((tag === 'div' || tag === 'span' || tag === 'li') && !hp && !hasOnclick && !['button','link','tab','menuitem','option','searchbox','textbox'].includes(role)) {
                            if (hasNestedAction(el)) continue;
                        }
                        const r = el.getBoundingClientRect();
                        if (r.width < 4 || r.height < 4) continue;
                        const visInVp = inViewport(r);
                        const inDlg = Boolean(el.closest('[role="dialog"], dialog[open], [aria-modal="true"], ytd-consent-bump-v2-lightbox'));
                        let lbl = labelFor(el);
                        if ((tag === 'a' || role === 'link') && (!lbl || /^\\d+:\\d{2}$/.test(lbl))) {
                            const card = el.closest && el.closest('article, li, [role="listitem"], ytd-video-renderer, ytd-rich-item-renderer, ytd-grid-video-renderer, ytd-lockup-view-model, [class*="card" i], [class*="item" i]');
                            const hdr = card && card.querySelector && card.querySelector('h1, h2, h3, h4, [id*="video-title" i], [id*="title" i] a');
                            const hdrTxt = hdr ? clean(hdr.textContent || hdr.getAttribute('aria-label') || '', 100) : '';
                            if (hdrTxt) lbl = hdrTxt;
                        }
                        if (hp && lbl) {
                            if (labeledHrefPaths.has(hp) && !lbl) continue;
                            labeledHrefPaths.add(hp);
                        }
                        collected.push({ el, r, visInVp, inDlg, hp, lbl });
                    }
                    // Discover open shadowRoots safely
                    if (visitedNodes < 1800) {
                        try {
                            const all = root.querySelectorAll('*');
                            for (const n of all) {
                                visitedNodes++;
                                if (visitedNodes >= 1800) break;
                                if (n.id === 'aria-overlay-host') continue;
                                if (n.shadowRoot && !seenRoots.has(n.shadowRoot)) {
                                    seenRoots.add(n.shadowRoot);
                                    roots.push(n.shadowRoot);
                                }
                            }
                        } catch (e) {}
                    }
                };
                for (let ri = 0; ri < roots.length && ri < 40; ri++) {
                    gatherFromRoot(roots[ri]);
                }

                // Fallback scan ONLY for truly unlabelled custom leaf interactive controls (never wrapper containers)
                if (collected.filter(x => x.visInVp).length < 4 && document.body) {
                    const customNodes = document.body.querySelectorAll('div[onclick], span[onclick], li[onclick], canvas');
                    let scanLim = 0;
                    for (const el of customNodes) {
                        if (scanLim++ > 250 || collected.length >= 80) break;
                        if (seenEls.has(el) || !isVis(el)) continue;
                        if (el.id === 'aria-visual-cursor' || el.id === 'aria-target-highlight') continue;
                        const isCanvas = el.tagName.toLowerCase() === 'canvas';
                        if (!isCanvas && hasNestedAction(el)) continue;
                        const r = el.getBoundingClientRect();
                        if (!inViewport(r) || r.width < 8 || r.height < 8 || (r.width > vw * 0.92 && r.height > vh * 0.92 && !isCanvas)) continue;
                        const lbl = clean(el.getAttribute('aria-label') || el.innerText || el.getAttribute('alt') || '', 80);
                        if (!isCanvas && !lbl) continue;
                        seenEls.add(el);
                        collected.push({ el, r, visInVp: true, inDlg: Boolean(el.closest('[role="dialog"], dialog[open], [aria-modal="true"]')), hp: '', lbl });
                    }
                }

                // Filter out duplicate unlabeled thumbnail links when a labeled link with identical hrefPath exists
                const deduped = collected.filter((item) => {
                    if (item.hp && !item.lbl && labeledHrefPaths.has(item.hp)) return false;
                    return true;
                });

                // Prioritize: dialogs first, then in-viewport, then visual top-to-bottom / left-to-right reading order
                deduped.sort((a, b) => {
                    if (a.inDlg !== b.inDlg) return a.inDlg ? -1 : 1;
                    if (a.visInVp !== b.visInVp) return a.visInVp ? -1 : 1;
                    const rowDiff = Math.round(a.r.top / 24) - Math.round(b.r.top / 24);
                    if (rowDiff !== 0) return rowDiff;
                    return a.r.left - b.r.left;
                });

                const interactive = [];
                const usedIds = new Set();
                for (let idx = 0; idx < deduped.length && interactive.length < 40; idx++) {
                    const { el, r, visInVp, inDlg, hp, lbl } = deduped[idx];
                    let aid = el.getAttribute('data-aria-id') || '';
                    if (!aid || usedIds.has(aid) || !/^e\\d+$/.test(aid)) {
                        aid = 'e' + (window.__ariaNextRef++);
                        el.setAttribute('data-aria-id', aid);
                    }
                    usedIds.add(aid);
                    const tag = el.tagName.toLowerCase();
                    const typeAttr = (el.getAttribute('type') || '').toLowerCase();
                    const isPass = typeAttr === 'password';
                    const role = roleOf(el);
                    const name = lbl !== undefined ? lbl : labelFor(el);
                    const ckind = classifyKind(el, role, tag, name, hp, inDlg);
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
                    const bx1 = Math.round(r.left);
                    const by1 = Math.round(r.top);
                    const bx2 = Math.round(r.right);
                    const by2 = Math.round(r.bottom);
                    const cx = Math.round((r.left + r.right) / 2);
                    const cy = Math.round((r.top + r.bottom) / 2);
                    const options = (tag === 'select')
                        ? Array.from(el.options || []).slice(0, 12).map(o => clean(o.text || o.value || '', 64)).filter(Boolean)
                        : [];
                    const checked = (tag === 'input' && (typeAttr === 'checkbox' || typeAttr === 'radio')) ? Boolean(el.checked) : null;
                    interactive.push({
                        id: aid,
                        ref: aid,
                        tag,
                        role,
                        control_kind: ckind,
                        name,
                        href_path: hp || '',
                        type: typeAttr,
                        value: val,
                        checked,
                        options,
                        enabled: !el.disabled && el.getAttribute('aria-disabled') !== 'true',
                        editable,
                        focused: document.activeElement === el,
                        in_dialog: inDlg,
                        in_viewport: visInVp,
                        bbox: [bx1, by1, bx2, by2],
                        center: [cx, cy],
                        aria_state: ariaState,
                        context: ctxTxt,
                    });
                }

                const dialogs = [];
                document.querySelectorAll('[role="dialog"], dialog[open], [aria-modal="true"], ytd-consent-bump-v2-lightbox').forEach((d) => {
                    if (dialogs.length >= 4 || !isVis(d)) return;
                    const txt = clean(d.innerText || '', 300);
                    if (txt) dialogs.push(txt);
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

                // Live media playback state probe (scans document + discovered shadowRoots synchronously)
                let mediaEl = document.querySelector('video, audio');
                if (!mediaEl) {
                    const mediaCands = [];
                    for (const rt of roots) {
                        try {
                            rt.querySelectorAll && rt.querySelectorAll('video, audio').forEach(m => mediaCands.push(m));
                        } catch (e) {}
                    }
                    if (mediaCands.length > 0) mediaEl = mediaCands[0];
                }
                const adEl = document.querySelector('.ad-showing, .ytp-ad-player-overlay');
                const chEl = document.querySelector('#owner #channel-name a, #upload-info ytd-channel-name a, yt-page-header-view-model h1, ytd-channel-name #text, [data-channel-owner], meta[itemprop="author"]');
                const titleEl = document.querySelector('h1.ytd-watch-metadata yt-formatted-string, h1[data-media-title], h1');
                const mediaSess = (navigator.mediaSession && navigator.mediaSession.playbackState) ? String(navigator.mediaSession.playbackState) : 'none';
                const media_state = mediaEl ? {
                    has_media: true,
                    tag: mediaEl.tagName.toLowerCase(),
                    paused: Boolean(mediaEl.paused),
                    ended: Boolean(mediaEl.ended),
                    muted: Boolean(mediaEl.muted),
                    current_time: Number(mediaEl.currentTime || 0),
                    duration: isFinite(mediaEl.duration) ? Number(mediaEl.duration) : 0,
                    ready_state: Number(mediaEl.readyState || 0),
                    ad_showing: Boolean(adEl),
                    channel_name: chEl ? clean(chEl.textContent || chEl.getAttribute('content') || '', 80) : '',
                    media_title: clean((titleEl && titleEl.textContent) || document.title || '', 120),
                    media_session_state: mediaSess,
                } : { has_media: false, media_session_state: mediaSess };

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
                    viewport: { width: vw, height: vh },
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
                    media_state,
                    focused,
                    visible_lines,
                    visible_excerpt: visible_lines.join(' | ').slice(0, 600),
                };
            }"""

        try:
            obs = page.evaluate(_obs_script)
        except Exception as eval_err:
            if "execution context" in str(eval_err).lower() or "navigat" in str(eval_err).lower():
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=2500)
                except Exception:
                    pass
                obs = page.evaluate(_obs_script)
            else:
                raise

        if not isinstance(obs, dict):
            obs = {
                "url": getattr(page, "url", "") or "",
                "origin": "",
                "title": "",
                "ready_state": "",
                "interactive_elements": [],
                "dialogs": [],
                "auth_state": {"auth_required": False, "auth_kind": "none"},
                "chat_state": {"header": "", "active_header": "", "messages": []},
                "media_state": {"has_media": False},
                "focused": {},
                "visible_lines": [],
                "visible_excerpt": "",
            }

        # Guaranteed non-empty fallback: if DOM yielded < 2 labeled controls, trigger lightweight in-memory SoM overlay marks
        elems = obs.get("interactive_elements") or []
        labeled_cnt = sum(1 for el in elems if el.get("name") or el.get("role") in ("textbox", "searchbox", "combobox"))
        if labeled_cnt < 2:
            try:
                from core.som import render_som_overlay
                vp = obs.get("viewport") or {"width": 1280, "height": 800}
                vw = int(vp.get("width") or 1280)
                vh = int(vp.get("height") or 800)
                som_regions = [
                    {
                        "id": el.get("id") or f"e{idx}",
                        "role": el.get("role") or "control",
                        "name": el.get("name") or "",
                        "bbox": el.get("bbox"),
                    }
                    for idx, el in enumerate(elems, 1)
                    if el.get("bbox")
                ]
                if not som_regions:
                    # Provide coarse clickable grid anchors across viewport so Set-of-Mark is never empty
                    cols, rows = 3, 2
                    cw, ch = vw // cols, vh // rows
                    for r_i in range(rows):
                        for c_i in range(cols):
                            som_regions.append({
                                "id": f"grid-{r_i * cols + c_i + 1}",
                                "role": "region",
                                "name": f"Viewport region ({r_i + 1},{c_i + 1})",
                                "bbox": [c_i * cw + 12, r_i * ch + 12, (c_i + 1) * cw - 12, (r_i + 1) * ch - 12],
                            })
                png_bytes = page.screenshot(type="png", timeout=2500)
                _, marks = render_som_overlay(png_bytes, som_regions)
                if marks:
                    self._last_som_marks = marks
                    obs["som_marks"] = marks[:16]
            except Exception:
                pass

        obs["tabs"] = tabs
        obs["tab_count"] = len(tabs) or 1
        obs["active_tab_index"] = active_idx
        cur_u = str(obs.get("url") or "")
        dead_set = self._dead_targets_by_url.get(cur_u, set())
        for el in (obs.get("interactive_elements") or []):
            sig = self._element_dead_signature(el)
            if str(el.get("id") or "") in dead_set or sig in dead_set:
                el["dead"] = True
        obs["has_active_player"] = bool((obs.get("media_state") or {}).get("has_media"))
        obs["page_kind"] = self._classify_page_kind(obs)
        return obs

    @staticmethod
    def _element_dead_signature(el: dict[str, Any]) -> str:
        return "sig:" + "|".join([
            str(el.get("control_kind") or el.get("role") or "").lower(),
            str(el.get("name") or "").strip().lower()[:60],
            str(el.get("href_path") or "").strip().lower()[:80],
        ])

    @staticmethod
    def _classify_page_kind(obs: dict[str, Any]) -> str:
        if bool((obs.get("media_state") or {}).get("has_media")):
            return "player"
        raw_url = str(obs.get("url") or "").lower()
        try:
            parsed = urllib.parse.urlparse(raw_url)
            path = (parsed.path or "").lower()
            query = (parsed.query or "").lower()
        except Exception:
            path, query = raw_url, ""
        if re.search(r"/(?:watch|video|v|play|track|song|episode)/", path) or re.search(r"[?&](?:v|video|track|episode)=", query):
            return "player_page_loading"
        if re.match(r"^/(?:@[^/]+|(?:channel|c|user|profile|author|creator)/[^/]+)(?:/(?:videos|streams|live|playlists|posts|shorts|featured|about|home))?/?$", path):
            return "channel_or_profile"
        if "/results" in path or "/search" in path or any(k in query for k in ("search_query=", "q=", "query=")):
            return "search_results"
        return "listing_or_home"

    @staticmethod
    def _summarize_perception_kinds(obs: dict[str, Any]) -> str:
        elems = obs.get("interactive_elements") or []
        counts: dict[str, int] = {}
        for el in elems:
            k = str(el.get("control_kind") or el.get("role") or "control")
            counts[k] = counts.get(k, 0) + 1
        top_bits = ", ".join(f"{v} {k}" for k, v in sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:4])
        som_cnt = len(obs.get("som_marks") or [])
        has_pl = bool((obs.get("media_state") or {}).get("has_media"))
        p_kind = str(obs.get("page_kind") or "")
        extra = f", {som_cnt} SoM" if som_cnt else ""
        return f"{obs.get('url', '')} [{p_kind}; player={'on' if has_pl else 'none'}] ({top_bits or f'{len(elems)} refs'}{extra})"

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
                el.get("checked", None),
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
        eid = str(el.get("id") or "e?")
        kind = str(el.get("control_kind") or el.get("role") or "control")
        name = str(el.get("name") or "")
        hp = str(el.get("href_path") or "").strip()
        href_s = f" href={hp!r}" if hp else ""
        val_s = f" val={el['value']!r}" if el.get("value") else ""
        opts = el.get("options") or []
        opts_s = f" options={opts[:8]} (use select_option)" if opts else ""
        dis_s = " [DISABLED]" if not el.get("enabled", True) else ""
        chk_val = el.get("checked")
        chk_s = " [CHECKED]" if chk_val is True else (" [UNCHECKED]" if chk_val is False else "")
        aria_s = f" [{el['aria_state']}]" if el.get("aria_state") and not chk_s else ""
        foc_s = " [FOCUSED]" if el.get("focused") else ""
        dlg_s = " [DIALOG]" if el.get("in_dialog") else ""
        dead_s = " [DEAD - DO NOT CLICK]" if el.get("dead") else ""
        ctr = el.get("center")
        coord_s = f" @({int(ctr[0])},{int(ctr[1])})" if isinstance(ctr, (list, tuple)) and len(ctr) >= 2 else ""
        return f"{prefix}[{eid}] {kind} {name!r}{href_s}{coord_s}{val_s}{opts_s}{chk_s}{aria_s}{dis_s}{foc_s}{dlg_s}{dead_s}"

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
        media = obs.get("media_state") or {}

        def _media_line() -> str:
            if not media.get("has_media"):
                p_kind = str(obs.get("page_kind") or "listing")
                return f"Player: none (has_active_player=False, page_kind={p_kind})"
            st_lbl = "paused" if media.get("paused", True) else "playing"
            ct = float(media.get("current_time") or 0.0)
            dur = float(media.get("duration") or 0.0)
            mt = str(media.get("media_title") or "")[:60]
            ad_s = " [AD]" if media.get("ad_showing") else ""
            return f"Media: <{media.get('tag') or 'video'}> {st_lbl} t={ct:.1f}s/{dur:.1f}s{ad_s} has_active_player=True title={mt!r}"

        # Emit compact delta when page URL stayed the same and diff mode requested
        if diff_only and prev_obs is not None and str(prev_obs.get("url") or "") == url:
            diff = cls._compute_observation_diff(prev_obs, obs)
            lines = [f"Page: {title or url} | Tabs: {obs.get('tab_count', 1)} (#{obs.get('active_tab_index', 0)})"]
            mline = _media_line()
            if mline:
                lines.append(mline)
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
                for item in chg[:18]:
                    lines.append(cls._format_el_line(item["el"], prefix=f"  {item['kind']} "))
            elems_now = obs.get("interactive_elements") or []
            chg_ids = {str((item.get("el") or {}).get("id") or "") for item in chg}
            other_elems = [el for el in elems_now if str(el.get("id") or "") not in chg_ids]
            if len(chg) >= 3 and other_elems:
                lines.append("Other Visible Controls:")
                for el in other_elems[:8]:
                    lines.append(cls._format_el_line(el))
            elif not chg and elems_now and (diff["state_changed"] or diff["url_changed"]):
                lines.append("Top Interactive Controls:")
                for el in elems_now[:12]:
                    lines.append(cls._format_el_line(el))
            elif not chg and elems_now:
                lines.append(f"Controls Unchanged ({len(elems_now)} active)")
            elif diff["unchanged_count"] or diff["removed_count"]:
                lines.append(f"Elements Summary: {diff['unchanged_count']} unchanged, {diff['removed_count']} removed")
            elem_names = {str(e.get("name") or "").strip().lower() for e in elems_now if e.get("name")}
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
        mline = _media_line()
        if mline:
            lines.append(mline)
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
            for el in elems[:36]:
                lines.append(cls._format_el_line(el))
        som_marks = obs.get("som_marks") or []
        if som_marks:
            lines.append("Set-of-Mark Regions:")
            for sm in som_marks[:12]:
                cx, cy = sm.get("center") or [0, 0]
                lines.append(f"  [{sm.get('index')}] {sm.get('role')} {sm.get('name') or '<unlabeled>'!r} @({cx},{cy})")
        elem_names = {str(e.get("name") or "").strip().lower() for e in elems if e.get("name")}
        novel_vis = [ln for ln in (obs.get("visible_lines") or []) if ln.strip().lower() not in elem_names]
        if novel_vis:
            lines.append("Text: " + " | ".join(novel_vis)[:450])
        elif obs.get("visible_excerpt") and not elems and not som_marks:
            lines.append("Text: " + str(obs["visible_excerpt"])[:450])
        elif not elems and not som_marks and not novel_vis:
            lines.append("Interactive Elements: (empty viewport; call som_inspect or wait_and_observe)")
        wrapped, flags = wrap_untrusted_content(url or "browser", "\n".join(lines))
        return wrapped, flags

    @staticmethod
    def _normalize_ref_id(raw_eid: str) -> str:
        eid = str(raw_eid or "").strip().strip("[]").lstrip("@")
        if eid.startswith("el-") and eid[3:].isdigit():
            return "e" + eid[3:]
        if eid.isdigit():
            return "e" + eid
        return eid

    def _resolve_locator_safe(self, page, params: dict[str, Any], *, consequential: bool = False):
        """
        Resolve target element WITHOUT blind .first selection on ambiguous multi-matches.
        Uses fast single-RPC batch visibility evaluation and supports eN / el-N / [eN] refs.
        Returns (locator_or_None, error_str, disambig_candidates).
        """
        raw_eid = str(params.get("element_id") or params.get("ref") or "").strip()
        if raw_eid:
            elem_id = self._normalize_ref_id(raw_eid)
            candidates_id = [elem_id]
            if elem_id.startswith("el-") and elem_id[3:].isdigit():
                candidates_id.append("e" + elem_id[3:])
            elif elem_id.startswith("e") and elem_id[1:].isdigit():
                candidates_id.append("el-" + elem_id[1:])
            for cid in candidates_id:
                loc = page.locator(f'[data-aria-id="{cid}"]')
                try:
                    cnt = loc.count()
                except Exception:
                    cnt = 0
                if cnt == 1:
                    return loc.first, "", []
                if cnt > 1:
                    return loc.first, "", []
            return None, f"Element id '{raw_eid}' no longer exists on page; call get_state to refresh.", []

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
            all_infos = base_loc.evaluate_all(
                """els => els.slice(0, 25).map((el, idx) => {
                    const st = window.getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    const vis = st.display !== 'none' && st.visibility !== 'hidden' && Number(st.opacity) > 0.02 && r.width > 1 && r.height > 1;
                    return {
                        idx,
                        vis,
                        id: el.getAttribute('data-aria-id') || '',
                        text: (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.innerText || el.value || '').replace(/\\s+/g, ' ').trim().slice(0, 100),
                        tag: el.tagName.toLowerCase(),
                        role: el.getAttribute('role') || el.tagName.toLowerCase(),
                        disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
                        ctx: (el.closest('[role="listitem"], [role="dialog"], form, section')?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 100),
                    };
                })"""
            )
        except Exception as e:
            return None, f"Invalid locator: {e}", []

        visible_matches: list[dict[str, Any]] = [
            {**info, "loc": base_loc.nth(int(info["idx"]))}
            for info in (all_infos or [])
            if isinstance(info, dict) and info.get("vis")
        ]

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

    def _ab_format_result(
        self,
        obs: dict[str, Any],
        *,
        prev_obs: dict[str, Any] | None = None,
        summary_line: str = "",
        diff_only: bool = False,
        extra_data: dict[str, Any] | None = None,
        verified: bool = True,
        source_role: str | None = None,
    ) -> ToolResult:
        wrapped, flags = self._format_observation_text(obs, prev_obs=prev_obs, diff_only=diff_only)
        elems = obs.get("interactive_elements") or []
        ms = obs.get("media_state") or {}
        has_pl = bool(ms.get("has_media"))
        p_kind = str(obs.get("page_kind") or self._classify_page_kind(obs))
        auth = obs.get("auth_state") or {}
        ev = "app_state_achieved" if (has_pl or p_kind == "listing_or_home") else "intermediate_navigation"
        if source_role == "read_only":
            ev = "observed"
        diff_st = self._compute_observation_diff(prev_obs, obs) if prev_obs is not None else {"state_changed": True, "url_changed": True}
        changed_flag = bool((extra_data or {}).get("state_changed", diff_st.get("state_changed", True)))
        nav_flag = bool((extra_data or {}).get("navigated", diff_st.get("url_changed", False)))
        data = {
            "url": obs["url"],
            "origin": obs["origin"],
            "title": obs["title"],
            "backend": "agent-browser",
            "session_owner": (self._ab_driver.session_owner if self._ab_driver is not None else "aria_managed"),
            "auth_required": bool(auth.get("auth_required")),
            "auth_state": auth,
            "interactive_elements": elems,
            "som_marks": obs.get("som_marks") or [],
            "media_state": ms,
            "has_active_player": has_pl,
            "page_kind": p_kind,
            "dialogs": obs["dialogs"],
            "tab_count": obs["tab_count"],
            "chat_state": obs["chat_state"],
            "focused": obs["focused"],
            "changed": changed_flag,
            "state_changed": changed_flag,
            "navigated": nav_flag,
            "perception_summary": self._summarize_perception_kinds(obs),
            "injection_flags": flags,
            "evidence_level": ev,
        }
        if extra_data:
            data.update(extra_data)
        out_txt = f"{summary_line}\n\n{wrapped}".strip() if summary_line else wrapped
        return ToolResult(
            success=True,
            output=out_txt,
            data=data,
            context_updates={
                "current_url": obs["url"],
                "origin": obs["origin"],
                "page_state": obs["title"],
                "auth_required": bool(auth.get("auth_required")),
            },
            verified=verified,
            source_role=source_role,
        )

    def _dismiss_common_banners_ab(self, drv: AgentBrowserDriver) -> None:
        try:
            drv.eval_fast(
                "(() => {"
                "const labels=['accept all','reject all','accept cookies','got it','i agree','agree'];"
                "for(const b of document.querySelectorAll('button,[role=\"button\"]')){"
                "const r=b.getBoundingClientRect(); if(r.width<10||r.height<10) continue;"
                "const txt=(b.getAttribute('aria-label')||b.innerText||'').replace(/\\s+/g,' ').trim().toLowerCase();"
                "const inC=Boolean(b.closest('[role=\"dialog\"],dialog[open],[aria-modal=\"true\"],ytd-consent-bump-v2-lightbox,[id*=\"cookie\" i],[class*=\"cookie\" i],[id*=\"consent\" i],[class*=\"consent\" i]'));"
                "if(inC && labels.some(l=>txt===l||txt.startsWith(l))){b.click(); return JSON.stringify({dismissed:txt});}"
                "} return JSON.stringify({dismissed:''}); })()",
                timeout=2.5,
            )
        except Exception:
            pass

    def _navigate(self, params: dict[str, Any]) -> ToolResult:
        if str(params.get("query") or "").strip():
            return self._search_on_page(params)
        url = str(params.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, error="URL is required.")
        if not url.startswith(("http://", "https://", "file://")):
            url = "https://" + url
        headless = self._effective_headless(params)
        browser_channel = str(params.get("browser_channel") or "")
        if not browser_channel and params.get("_trusted_meta"):
            browser_channel = str((params.get("_trusted_meta") or {}).get("browser_channel") or "")

        if self._should_use_agent_browser({**params, "browser_channel": browser_channel}):
            drv = self._get_agent_browser(browser_channel=browser_channel)
            assert drv is not None
            opened = drv.open(url, headed=(not headless))
            if opened.get("success"):
                self._using_agent_browser = True
                self._current_headless = headless
                self._current_channel = self._normalize_channel(browser_channel) or "agent-browser"
                self._dismiss_common_banners_ab(drv)
                snap = drv.snapshot_interactive(max_items=36)
                if snap.get("success"):
                    obs = self._build_obs_from_ab(snap, url_fallback=opened.get("url") or url)
                    self._last_obs = obs
                    has_pl = bool((obs.get("media_state") or {}).get("has_media"))
                    return self._ab_format_result(
                        obs,
                        summary_line=f"Navigated via agent-browser ({drv.session_owner}) to {obs['url']} (title='{obs['title']}', has_active_player={has_pl})",
                        extra_data={
                            "status": 200,
                            "headless": headless,
                            "browser_channel": self._current_channel,
                            "session_owner": drv.session_owner,
                            "url_before": "",
                            "url_after": obs["url"],
                            "navigated": True,
                            "state_changed": True,
                        },
                    )
            else:
                err_s = str(opened.get("error") or "").lower()
                if any(tok in err_s for tok in ("not found", "timed out", "failed to start", "oserror", "enoent")):
                    logger.warning(f"agent-browser open unavailable ({opened.get('error')}); falling back cleanly to Playwright.", "BROWSER")
                    try:
                        drv.close()
                    except Exception:
                        pass
                    self._using_agent_browser = False
                else:
                    return ToolResult(success=False, error=str(opened.get("error") or f"Navigation failed for {url}"))

        def _do():
            page = self._ensure_page_on_worker(headless=headless, browser_channel=browser_channel)
            resp = page.goto(url, wait_until="domcontentloaded", timeout=8000)
            # Short bounded settle window for SPA hydration (NEVER wait on networkidle!)
            try:
                page.wait_for_function(
                    "() => document.body && ((document.body.innerText || '').trim().length > 0 || document.querySelectorAll('a,button,input,textarea,video,audio').length > 0)",
                    timeout=650,
                )
            except Exception:
                pass
            self._dismiss_common_banners(page)
            status = resp.status if resp else 200
            obs = self._collect_structured_observation(page)
            self._last_obs = obs
            wrapped, flags = self._format_observation_text(obs)
            ok = status < 400
            auth = obs.get("auth_state") or {}
            elems = obs.get("interactive_elements") or []
            som_marks = obs.get("som_marks") or []
            perc_sum = self._summarize_perception_kinds(obs)
            has_pl = bool((obs.get("media_state") or {}).get("has_media"))
            p_kind = str(obs.get("page_kind") or self._classify_page_kind(obs))
            nav_ev = "app_state_achieved" if (has_pl or p_kind == "listing_or_home") else "intermediate_navigation"
            return ToolResult(
                success=ok,
                output=f"Navigated to {obs['url']} (HTTP {status}, title='{obs['title']}', has_active_player={has_pl})\n\n{wrapped}",
                error="" if ok else f"HTTP {status} loading {obs['url']}",
                data={
                    "url": obs["url"],
                    "origin": obs["origin"],
                    "title": obs["title"],
                    "status": status,
                    "browser_channel": self._current_channel,
                    "headless": self._current_headless,
                    "session_owner": "external_cdp" if self._using_cdp else "aria_managed",
                    "auth_required": bool(auth.get("auth_required")),
                    "auth_state": auth,
                    "interactive_elements": elems,
                    "som_marks": som_marks,
                    "media_state": obs.get("media_state") or {},
                    "has_active_player": has_pl,
                    "page_kind": p_kind,
                    "dialogs": obs["dialogs"],
                    "tab_count": obs["tab_count"],
                    "chat_state": obs["chat_state"],
                    "focused": obs["focused"],
                    "perception_summary": perc_sum,
                    "injection_flags": flags,
                    "evidence_level": nav_ev if ok else "unverified",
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
            return self._run_pw(_do, timeout=12.0)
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
        """Fast single-RPC check to gently dismiss standard cookie/consent banners without blocking."""
        try:
            clicked = page.evaluate(
                """() => {
                    const labels = ['accept all', 'reject all', 'accept cookies', 'got it', 'i agree', 'agree'];
                    const btns = Array.from(document.querySelectorAll('button, [role="button"]'));
                    for (const b of btns) {
                        const st = window.getComputedStyle(b);
                        if (st.display === 'none' || st.visibility === 'hidden') continue;
                        const r = b.getBoundingClientRect();
                        if (r.width < 10 || r.height < 10) continue;
                        const txt = (b.getAttribute('aria-label') || b.innerText || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                        if (!txt) continue;
                        const inConsent = Boolean(b.closest('[role="dialog"], dialog[open], [aria-modal="true"], ytd-consent-bump-v2-lightbox, [id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i]'));
                        if (inConsent && labels.some(l => txt === l || txt.startsWith(l))) {
                            b.click();
                            return txt;
                        }
                    }
                    return '';
                }"""
            )
            if clicked:
                time.sleep(0.15)
        except Exception:
            pass

    def _inject_cursor_and_highlight(
        self,
        page,
        *,
        box: dict[str, float] | None = None,
        tx: float = 0.0,
        ty: float = 0.0,
        label: str = "",
    ) -> bool:
        """Render ARIA's minimal frosted matte-obsidian virtual SVG cursor & hairline target reticle (zero cheap neon borders)."""
        try:
            from tools.aria_overlay import build_move_and_pulse_js
            bx = float(box["x"]) if box else (tx - 14.0)
            by = float(box["y"]) if box else (ty - 14.0)
            bw = float(box["width"]) if box else 28.0
            bh = float(box["height"]) if box else 28.0
            js = build_move_and_pulse_js(
                float(tx),
                float(ty),
                label=str(label or "")[:44],
                bbox=[bx, by, bx + bw, by + bh],
                pulse=True,
            )
            return bool(page.evaluate(js))
        except Exception:
            return False

    def _clear_target_highlight(self, page) -> None:
        # Reticle fades out automatically inside aria_overlay.js after 520ms (zero extra RPC!)
        return None

    def _wait_dom_settle(self, page, max_ms: int = 240) -> None:
        """Fast bounded DOM settle poll (exits in ~30-60ms on local SPAs instead of fixed 250-350ms sleeps)."""
        try:
            page.evaluate(
                """(maxMs) => new Promise((resolve) => {
                    let done = false;
                    let timer = null;
                    let cap = null;
                    const finish = () => { if (!done) { done = true; try { obs.disconnect(); } catch (_) {} clearTimeout(timer); clearTimeout(cap); resolve(true); } };
                    const obs = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(finish, 45); });
                    try { obs.observe(document.documentElement || document.body, { childList: true, subtree: true, attributes: true, characterData: true }); } catch (_) { finish(); return; }
                    timer = setTimeout(finish, 55);
                    cap = setTimeout(finish, Math.max(80, maxMs || 240));
                })""",
                int(max_ms),
            )
        except Exception:
            time.sleep(0.08)

    def _move_physical_pointer_to_ab_coords(
        self,
        drv: Any,
        css_x: float,
        css_y: float,
        *,
        click: bool = True,
        double: bool = False,
    ) -> dict[str, Any]:
        """Move genuine Windows OS cursor to browser element coordinates and optionally click."""
        geom = drv.get_window_geometry()
        title = str(geom.get("title") or "")
        if title:
            win_pointer.focus_window_by_title_substr(title)
            # Re-read geometry after possible restore/activate
            geom2 = drv.get_window_geometry()
            if geom2:
                geom = geom2
        if not geom:
            return {"moved": False, "os_cursor_moved": False, "os_cursor_verified": False, "interaction_mode": "semantic_dom", "error": "Window geometry unavailable"}
        tx, ty = win_pointer.css_viewport_to_physical_screen(css_x, css_y, geom)
        ok_mv, mv_meta = win_pointer.move_os_cursor_smooth(tx, ty, duration=0.20, steps=12)
        if click and ok_mv:
            win_pointer.click_os_cursor(double=double)
        self._cursor_pos = (float(css_x), float(css_y))
        return {
            **mv_meta,
            "css_to": [round(float(css_x), 1), round(float(css_y), 1)],
            "interaction_mode": "physical_win32" if ok_mv else "semantic_dom",
        }

    def _smooth_move_and_click(
        self,
        page,
        *,
        loc: Any = None,
        target_xy: tuple[float, float] | None = None,
        label: str = "",
        click: bool = True,
        allow_physical_os: bool | None = None,
    ) -> dict[str, Any]:
        """
        Scroll target smoothly into view, highlight bounding box, move Playwright pointer
        (and real Windows OS pointer when interactive & visible) along a multi-step trajectory,
        and click naturally so hover/pointer events fire.
        """
        box: dict[str, float] | None = None
        if loc is not None:
            try:
                loc.scroll_into_view_if_needed(timeout=1800)
            except Exception:
                pass
            try:
                b = loc.bounding_box(timeout=1500)
                if isinstance(b, dict) and float(b.get("width") or 0) > 0 and float(b.get("height") or 0) > 0:
                    box = {k: float(b[k]) for k in ("x", "y", "width", "height")}
            except Exception:
                box = None

        if box is not None:
            tx = box["x"] + box["width"] / 2.0
            ty = box["y"] + box["height"] / 2.0
        elif target_xy is not None:
            tx, ty = float(target_xy[0]), float(target_xy[1])
        else:
            if click and loc is not None:
                loc.click(timeout=4000)
            return {"moved": False, "os_cursor_moved": False, "dom_pointer_moved": False, "steps": 0, "highlighted": False, "interaction_mode": "semantic_dom", "fallback": "locator_click"}

        use_physical = bool(allow_physical_os) if allow_physical_os is not None else (self._current_headless is False)
        if use_physical:
            try:
                try:
                    page.bring_to_front()
                except Exception:
                    pass
                geom = page.evaluate(
                    "() => ({screenX:window.screenX,screenY:window.screenY,outerWidth:window.outerWidth,outerHeight:window.outerHeight,innerWidth:window.innerWidth,innerHeight:window.innerHeight,devicePixelRatio:window.devicePixelRatio||1,title:document.title||''})"
                )
                if isinstance(geom, dict) and geom.get("innerWidth"):
                    if geom.get("title"):
                        win_pointer.focus_window_by_title_substr(str(geom["title"]))
                    px, py = win_pointer.css_viewport_to_physical_screen(tx, ty, geom)
                    highlighted = self._inject_cursor_and_highlight(page, box=box, tx=tx, ty=ty, label=label)
                    try:
                        page.mouse.move(tx, ty, steps=8)
                    except Exception:
                        pass
                    ok_os, os_meta = win_pointer.move_os_cursor_smooth(px, py, duration=0.22, steps=12)
                    if ok_os:
                        if click:
                            win_pointer.click_os_cursor()
                            self._clear_target_highlight(page)
                        self._cursor_pos = (tx, ty)
                        return {
                            **os_meta,
                            "dom_pointer_moved": True,
                            "highlighted": highlighted,
                            "css_to": [round(tx, 1), round(ty, 1)],
                            "label": str(label or "")[:64],
                            "interaction_mode": "physical_win32",
                        }
            except Exception:
                pass

        sx, sy = self._cursor_pos
        dist = ((tx - sx) ** 2 + (ty - sy) ** 2) ** 0.5
        steps = max(8, min(18, int(dist / 35.0) + 6))
        highlighted = self._inject_cursor_and_highlight(page, box=box, tx=tx, ty=ty, label=label)
        moved = False
        try:
            page.mouse.move(tx, ty, steps=steps)
            moved = True
            self._cursor_pos = (tx, ty)
        except Exception:
            moved = False

        if click:
            time.sleep(0.05)
            try:
                if moved:
                    page.mouse.click(tx, ty)
                elif loc is not None:
                    loc.click(timeout=4000)
                else:
                    page.mouse.click(tx, ty)
            except Exception:
                if loc is not None:
                    loc.click(timeout=4000)
                else:
                    raise
            self._clear_target_highlight(page)

        return {
            "moved": moved,
            "os_cursor_moved": False,
            "dom_pointer_moved": moved,
            "steps": steps if moved else 0,
            "from": [round(sx, 1), round(sy, 1)],
            "to": [round(tx, 1), round(ty, 1)],
            "highlighted": highlighted,
            "label": str(label or "")[:64],
            "interaction_mode": "browser_dom_pointer" if moved else "semantic_dom",
        }

    def _search_and_select_ab(self, params: dict[str, Any]) -> ToolResult:
        """Single-session agent-browser implementation of search_and_select (never launches a second browser)."""
        drv = self._ab_driver
        assert drv is not None
        query = str(params.get("query") or "").strip()
        target_kind = str(params.get("target_kind") or "channel_video").lower()
        url_param = str(params.get("url") or "").strip()
        headless = self._effective_headless(params)

        if url_param:
            u = url_param if url_param.startswith(("http://", "https://")) else "https://" + url_param
            op = drv.open(u, headed=(not headless))
            if not op.get("success"):
                return ToolResult(success=False, error=str(op.get("error") or f"Failed to open {u}"))
        self._dismiss_common_banners_ab(drv)
        cur_url = drv.get_url().lower()
        if "youtube.com" in cur_url:
            search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
            op = drv.open(search_url, headed=(not headless))
            if not op.get("success"):
                return ToolResult(success=False, error=str(op.get("error") or f"Search open failed for {search_url}"))
            time.sleep(0.55)
            self._dismiss_common_banners_ab(drv)
        else:
            snap0 = drv.snapshot_interactive(max_items=32)
            for el in (snap0.get("elements") or []):
                if str(el.get("control_kind") or el.get("role") or "") in ("searchbox", "textbox"):
                    drv.fill(str(el["id"]), query, press_enter=True, headed=(not headless), highlight_first=False)
                    time.sleep(0.45)
                    break

        dom_res = drv.eval_fast(
            "(() => {"
            "const out={channels:[],videos:[],links:[],title:document.title||''};"
            "document.querySelectorAll('ytd-channel-renderer,[data-aria-channel]').forEach(el=>{"
            "const a=el.querySelector('a#main-link,a[href*=\"/@\"],a[href*=\"/channel/\"],a');"
            "const t=el.querySelector('#channel-title,yt-formatted-string#text,[data-channel-name],h3')||a;"
            "const h=el.querySelector('#subscribers,#handle,[data-channel-handle]');"
            "if(a&&a.href)out.channels.push({title:(t?.textContent||'').trim(),handle:(h?.textContent||'').trim(),href:a.href});});"
            "document.querySelectorAll('ytd-video-renderer,[data-video-item]').forEach(el=>{"
            "const a=el.querySelector('a#video-title,a[href*=\"watch?v=\"],a');"
            "const o=el.querySelector('#channel-name a,ytd-channel-name a,[data-channel-owner]');"
            "if(a&&a.href)out.videos.push({title:(a.textContent||a.getAttribute('title')||'').trim(),owner:(o?.textContent||'').trim(),owner_href:o?.href||'',href:a.href});});"
            "if(!out.channels.length&&!out.videos.length){let seq=1;"
            "document.querySelectorAll('a[href],[role=\"listitem\"],[role=\"option\"],[data-chat-item]').forEach(el=>{"
            "const txt=(el.innerText||el.textContent||'').replace(/\\s+/g,' ').trim();"
            "if(txt.length>=2){const sid=el.getAttribute('data-aria-sel')||('sel-'+(seq++));el.setAttribute('data-aria-sel',sid);"
            "out.links.push({title:txt.slice(0,140),href:(el.tagName.toLowerCase()==='a'&&el.href&&!el.href.startsWith('javascript:'))?el.href:'',sel_id:sid});}});}"
            "return JSON.stringify(out); })()",
            timeout=4.0,
        )
        dom_data = dom_res.get("data") if isinstance(dom_res.get("data"), dict) else {}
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

        if target_kind == "channel_video" and best_channel and (not best_video or not best_video.get("owner_matched")):
            ch_href = best_channel["href"]
            sel_ch = best_channel.get("title") or query
            videos_url = ch_href.rstrip("/") + "/videos" if "youtube.com" in ch_href.lower() and "/videos" not in ch_href.lower() else ch_href
            drv.open(videos_url, headed=(not headless))
            time.sleep(0.55)
            ch_v_res = drv.eval_fast(
                "JSON.stringify(Array.from(document.querySelectorAll('ytd-rich-item-renderer a#video-title-link,ytd-rich-item-renderer a[href*=\"/watch?v=\"],ytd-grid-video-renderer a#video-title,[data-video-item] a,ytd-browse a[href*=\"/watch?v=\"]')).slice(0,12).map(a=>({title:(a.textContent||a.getAttribute('title')||a.getAttribute('aria-label')||'').trim(),href:a.href})).filter(v=>v.href&&v.href.includes('/watch?v=')))",
                timeout=3.5,
            )
            ch_vids = ch_v_res.get("data") if isinstance(ch_v_res.get("data"), list) else []
            if isinstance(ch_v_res.get("data"), dict):
                ch_vids = list(ch_v_res["data"].get("items") or [])
            if ch_vids:
                first_v = ch_vids[0]
                drv.open(first_v["href"], headed=(not headless))
                time.sleep(0.5)
                snap_v = drv.snapshot_interactive(max_items=32)
                obs_v = self._build_obs_from_ab(snap_v, url_fallback=first_v["href"])
                self._last_obs = obs_v
                return ToolResult(
                    success=True,
                    output=f"Opened video '{first_v['title']}' from verified channel '{sel_ch}' ({obs_v['url']}).",
                    data={
                        "url": obs_v["url"], "title": first_v["title"], "channel_name": sel_ch,
                        "channel_matched": True, "backend": "agent-browser", "session_owner": drv.session_owner,
                        "media_state": obs_v["media_state"], "has_active_player": bool((obs_v["media_state"] or {}).get("has_media")),
                    },
                    context_updates={"current_url": obs_v["url"], "channel_name": sel_ch},
                    verified=True,
                )

        if best_video and best_v_score >= 85:
            sel_ch = best_video.get("owner") or query
            drv.open(best_video["href"], headed=(not headless))
            time.sleep(0.5)
            snap_v = drv.snapshot_interactive(max_items=32)
            obs_v = self._build_obs_from_ab(snap_v, url_fallback=best_video["href"])
            self._last_obs = obs_v
            return ToolResult(
                success=True,
                output=f"Opened video '{best_video['title']}' by '{sel_ch}' ({obs_v['url']}).",
                data={
                    "url": obs_v["url"], "title": best_video["title"], "channel_name": sel_ch,
                    "channel_matched": bool(best_video.get("owner_matched")), "backend": "agent-browser",
                    "session_owner": drv.session_owner, "media_state": obs_v["media_state"],
                    "has_active_player": bool((obs_v["media_state"] or {}).get("has_media")),
                },
                context_updates={"current_url": obs_v["url"], "channel_name": sel_ch},
                verified=True,
            )

        scored_links: list[tuple[int, dict[str, Any]]] = []
        for lk in links[:40]:
            ok, sc = self._entity_matches_candidate(query, lk.get("title", ""))
            if ok and sc >= 85:
                scored_links.append((sc, lk))
        if scored_links:
            scored_links.sort(key=lambda x: x[0], reverse=True)
            top_sc = scored_links[0][0]
            top_cands = [lk for sc, lk in scored_links if sc == top_sc]
            if target_kind == "conversation" and len(top_cands) > 1:
                return ToolResult(
                    success=False,
                    error=f"Ambiguous conversation match for '{query}': {len(top_cands)} candidates found. Disambiguation required.",
                    data={"url": drv.get_url(), "disambiguation_required": True, "candidates": [c["title"] for c in top_cands[:6]]},
                )
            chosen = top_cands[0]
            if chosen.get("href"):
                drv.open(chosen["href"], headed=(not headless))
            else:
                drv.eval_fast(f"(() => {{ const el=document.querySelector('[data-aria-sel=\"{chosen['sel_id']}\"]'); if(el) el.click(); return JSON.stringify({{clicked:Boolean(el)}}); }})()", timeout=3.0)
            time.sleep(0.35)
            snap_l = drv.snapshot_interactive(max_items=32)
            obs_l = self._build_obs_from_ab(snap_l)
            self._last_obs = obs_l
            return ToolResult(
                success=True,
                output=f"Selected matching result '{chosen['title']}' -> {obs_l['url']}",
                data={
                    "url": obs_l["url"], "title": obs_l["title"] or chosen["title"], "matched_entity": chosen["title"],
                    "channel_matched": True, "interactive_elements": obs_l["interactive_elements"],
                    "backend": "agent-browser", "session_owner": drv.session_owner,
                },
                context_updates={"current_url": obs_l["url"], "verified_target": chosen["title"]},
                verified=True,
            )

        return ToolResult(
            success=False,
            error=f"Could not find a matching item for '{query}' on {drv.get_url()}.",
            data={"url": drv.get_url(), "channel_matched": False, "candidates_found": len(channels) + len(videos) + len(links), "backend": "agent-browser"},
        )

    def _search_and_select(self, params: dict[str, Any]) -> ToolResult:
        """
        Generalized DOM search & entity-preserving selection on websites/media platforms.
        Routes to the single active backend session (agent-browser or Playwright) with zero split-session browser launches.
        """
        query = str(params.get("query") or "").strip()
        if not query:
            return ToolResult(success=False, error="Exact query/entity is required for search_and_select.")
        if self._using_agent_browser and self._ab_driver is not None:
            return self._search_and_select_ab(params)
        if self._page is None and self._should_use_agent_browser(params):
            return self._search_and_select_ab(params)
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

    @staticmethod
    def _probe_media_js(page) -> dict[str, Any]:
        """Instant (< 50ms) synchronous DOM media inspection scanning document and open shadow roots."""
        return page.evaluate(
            """() => {
                const collectMedia = () => {
                    const out = [];
                    const seen = new Set([document]);
                    const queue = [document];
                    let walked = 0;
                    for (let i = 0; i < queue.length && i < 30; i++) {
                        const r = queue[i];
                        if (!r || !r.querySelectorAll) continue;
                        try {
                            r.querySelectorAll('video, audio').forEach(el => out.push(el));
                        } catch (e) {}
                        if (walked < 1200) {
                            try {
                                for (const n of r.querySelectorAll('*')) {
                                    if (++walked >= 1200) break;
                                    if (n.shadowRoot && !seen.has(n.shadowRoot)) {
                                        seen.add(n.shadowRoot);
                                        queue.push(n.shadowRoot);
                                    }
                                }
                            } catch (e) {}
                        }
                    }
                    return out;
                };
                const allMedia = collectMedia();
                let m = null;
                if (allMedia.length === 1) {
                    m = allMedia[0];
                } else if (allMedia.length > 1) {
                    // Prefer unpaused/active player with largest bounding box or duration
                    allMedia.sort((a, b) => {
                        const aPlay = (!a.paused && !a.ended) ? 1 : 0;
                        const bPlay = (!b.paused && !b.ended) ? 1 : 0;
                        if (aPlay !== bPlay) return bPlay - aPlay;
                        const ar = a.getBoundingClientRect ? a.getBoundingClientRect() : {width:0,height:0};
                        const br = b.getBoundingClientRect ? b.getBoundingClientRect() : {width:0,height:0};
                        return (br.width * br.height) - (ar.width * ar.height);
                    });
                    m = allMedia[0];
                }
                const adEl = document.querySelector('.ad-showing, .ytp-ad-player-overlay');
                const skipBtn = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button-modern, [aria-label*="Skip Ad"]');
                const chEl = document.querySelector('#owner #channel-name a, #upload-info ytd-channel-name a, yt-page-header-view-model h1, ytd-channel-name #text, [data-channel-owner], meta[itemprop="author"], meta[itemprop="name"]');
                const titleEl = document.querySelector('h1.ytd-watch-metadata yt-formatted-string, h1[data-media-title], h1');
                const mediaSess = (navigator.mediaSession && navigator.mediaSession.playbackState) ? String(navigator.mediaSession.playbackState) : 'none';
                const ct = m ? Number(m.currentTime || 0) : 0;
                const adSkippable = Boolean(skipBtn && skipBtn.getBoundingClientRect && skipBtn.getBoundingClientRect().width > 0);
                return {
                    has_media: Boolean(m),
                    media_count: allMedia.length,
                    tag: m ? m.tagName.toLowerCase() : '',
                    paused: m ? Boolean(m.paused) : true,
                    ended: m ? Boolean(m.ended) : false,
                    muted: m ? Boolean(m.muted) : false,
                    current_time: ct,
                    currentTime: ct,
                    duration: m && isFinite(m.duration) ? Number(m.duration) : 0,
                    ready_state: m ? Number(m.readyState || 0) : 0,
                    ad_showing: Boolean(adEl),
                    ad_skippable: adSkippable,
                    channel_name: chEl ? (chEl.textContent || chEl.getAttribute('content') || '').trim() : '',
                    media_title: (titleEl?.textContent || document.title || '').trim(),
                    media_session_state: mediaSess,
                    url: location.href,
                };
            }"""
        )

    def probe_media_state(self, timeout: float = 3.5) -> dict[str, Any]:
        """Fast, non-blocking live media playback probe (returns <50ms when absent, <= 4s when verifying playback)."""
        if self._using_agent_browser and self._ab_driver is not None:
            s1 = self._ab_driver.probe_media_fast()
            if not s1.get("has_media"):
                return {**s1, "current_time_t1": 0.0, "current_time_t2": 0.0, "playing_advancing": False}
            time.sleep(0.45)
            s2 = self._ab_driver.probe_media_fast()
            t1 = float(s1.get("current_time", 0.0))
            t2 = float(s2.get("current_time", 0.0))
            advancing = (
                (not s2.get("paused", True))
                and (not s2.get("ad_showing", False))
                and (t2 > t1 + 0.02)
            )
            return {**s2, "current_time_t1": round(t1, 2), "current_time_t2": round(t2, 2), "playing_advancing": advancing}
        if self._page is None:
            return {"has_media": False, "playing_advancing": False, "error": "No active page"}
        bounded = min(4.0, max(1.0, float(timeout or 3.5)))

        def _do() -> dict[str, Any]:
            page = self._page
            if page is None or page.is_closed():
                return {"has_media": False, "playing_advancing": False, "error": "No active page"}
            s1 = self._probe_media_js(page)
            if not s1.get("has_media"):
                return {**s1, "current_time_t1": 0.0, "current_time_t2": 0.0, "playing_advancing": False}
            time.sleep(0.45)
            s2 = self._probe_media_js(page)
            t1 = float(s1.get("current_time", 0.0))
            t2 = float(s2.get("current_time", 0.0))
            advancing = (
                (not s2.get("paused", True))
                and (not s2.get("ad_showing", False))
                and (t2 > t1 + 0.02)
            )
            if not advancing and not s2.get("paused", True) and not s2.get("ad_showing", False):
                # Allow one short warm-up resample for newly started media streams (stays well within <= 4s budget)
                time.sleep(0.45)
                s2 = self._probe_media_js(page)
                t2 = float(s2.get("current_time", 0.0))
                advancing = (
                    (not s2.get("paused", True))
                    and (not s2.get("ad_showing", False))
                    and (t2 > t1 + 0.02)
                )
            return {
                **s2,
                "current_time_t1": round(t1, 2),
                "current_time_t2": round(t2, 2),
                "playing_advancing": advancing,
            }

        try:
            return self._run_pw(_do, timeout=bounded)
        except Exception as exc:
            return {"has_media": False, "playing_advancing": False, "error": str(exc)}

    def _media_control_ab(self, params: dict[str, Any]) -> ToolResult:
        drv = self._ab_driver
        assert drv is not None
        media_action = str(params.get("media_action") or "play").lower().strip()
        expected_channel = str(params.get("expected_channel") or "").strip()
        allow_phys = self._allow_physical_pointer(params)
        headless = self._effective_headless(params)

        s1 = drv.probe_media_fast()
        if not s1.get("has_media"):
            return ToolResult(
                success=False,
                error=f"No playable audio/video player found on {s1.get('url') or ''} (has_media=False).",
                data={**s1, "has_active_player": False, "playing_advancing": False, "channel_matched": False, "backend": "agent-browser"},
            )

        if s1.get("ad_skippable"):
            skip_res = drv.eval_fast(
                "(() => { const b=document.querySelector('.ytp-skip-ad-button,.ytp-ad-skip-button,.ytp-ad-skip-button-modern,button[aria-label*=\"Skip\" i]');"
                "if(!b) return JSON.stringify({}); const r=b.getBoundingClientRect();"
                "return (r.width>2&&r.height>2)?JSON.stringify({x:r.left+r.width/2,y:r.top+r.height/2}):JSON.stringify({}); })()",
                timeout=2.5,
            )
            sk_d = skip_res.get("data") if isinstance(skip_res.get("data"), dict) else {}
            if "x" in sk_d and "y" in sk_d:
                if allow_phys:
                    self._move_physical_pointer_to_ab_coords(drv, float(sk_d["x"]), float(sk_d["y"]), click=True)
                else:
                    drv.mouse_move(float(sk_d["x"]), float(sk_d["y"]), steps=6, human=True, headed=False)
                    drv._run_cli(["mouse", "down", "left"], headed=False, timeout=3.0)
                    drv._run_cli(["mouse", "up", "left"], headed=False, timeout=3.0)
                time.sleep(0.35)
                s1 = drv.probe_media_fast()

        if media_action == "inspect":
            return ToolResult(
                success=True,
                output=f"Media inspect on {s1.get('url')}: paused={s1.get('paused')} currentTime={s1.get('current_time', 0):.2f}s ad_showing={bool(s1.get('ad_showing'))}",
                data={**s1, "has_active_player": True, "backend": "agent-browser", "playing_advancing": bool(not s1.get("paused", True) and not s1.get("ad_showing", False) and float(s1.get("current_time") or 0.0) > 0)},
                verified=True,
            )

        action_err = ""
        gesture_used = False
        if media_action in ("play", "resume"):
            if s1.get("ad_showing"):
                time.sleep(0.75)
                s1 = drv.probe_media_fast()
            if s1.get("paused") and not s1.get("ad_showing"):
                # 1. Locate genuine Play control (never Pause button!) or video center coordinates
                pt_res = drv.eval_fast(
                    "(() => {"
                    "const sels=['button.ytp-play-button','button[aria-label*=\"Play\" i]','[role=\"button\"][aria-label*=\"Play\" i]','[data-media-play]','.vjs-play-control'];"
                    "for(const sel of sels){for(const el of document.querySelectorAll(sel)){"
                    "const st=window.getComputedStyle(el);if(st.display==='none'||st.visibility==='hidden')continue;"
                    "const lb=((el.getAttribute('aria-label')||el.getAttribute('title')||el.innerText||'')).toLowerCase();"
                    "if(lb.includes('pause'))continue;"
                    "if(el.matches('button.ytp-play-button')&&!lb.includes('play'))continue;"
                    "const r=el.getBoundingClientRect();"
                    "if(r.width>=8&&r.height>=8&&r.right>0&&r.bottom>0) return JSON.stringify({kind:'button',x:r.left+r.width/2,y:r.top+r.height/2});}}"
                    "const m=document.querySelector('video,audio');"
                    "if(m){const r=m.getBoundingClientRect();if(r.width>=20&&r.height>=20) return JSON.stringify({kind:'media',x:r.left+r.width/2,y:r.top+r.height/2});}"
                    "return JSON.stringify({}); })()",
                    timeout=2.5,
                )
                pt = pt_res.get("data") if isinstance(pt_res.get("data"), dict) else {}
                if "x" in pt and "y" in pt:
                    px, py = float(pt["x"]), float(pt["y"])
                    if allow_phys:
                        self._move_physical_pointer_to_ab_coords(drv, px, py, click=True)
                    else:
                        drv.mouse_move(px, py, steps=8, human=True, headed=(not headless))
                        drv._run_cli(["mouse", "down", "left"], headed=(not headless), timeout=3.0)
                        drv._run_cli(["mouse", "up", "left"], headed=(not headless), timeout=3.0)
                    gesture_used = True
                    time.sleep(0.25)

                s_mid = drv.probe_media_fast()
                if s_mid.get("paused") and not s_mid.get("ad_showing"):
                    # Keyboard gesture on focused player / fallback DOM click & play()
                    drv.press_key("k" if "youtube.com" in str(s_mid.get("url") or "").lower() else "Space", headed=(not headless))
                    time.sleep(0.25)
                    s_mid = drv.probe_media_fast()
                if s_mid.get("paused") and not s_mid.get("ad_showing"):
                    res_p = drv.eval_fast(
                        "(async () => { const m=document.querySelector('video,audio'); if(!m) return JSON.stringify({state:'no_media'});"
                        "if(!m.paused) return JSON.stringify({state:'playing'});"
                        "try{await m.play(); return JSON.stringify({state:m.paused?'paused':'playing'});}"
                        "catch(e){return JSON.stringify({state:'play_blocked:'+(e.name||e.message)});} })()",
                        timeout=3.0,
                    )
                    st = (res_p.get("data") or {}).get("state", "") if isinstance(res_p.get("data"), dict) else ""
                    if str(st).startswith("play_blocked:"):
                        action_err = str(st)
        elif media_action == "pause" and not s1.get("paused"):
            drv.eval_fast("(() => { const m=document.querySelector('video,audio'); if(m) m.pause(); return JSON.stringify({ok:true}); })()", timeout=2.5)
        elif media_action == "mute":
            drv.eval_fast("(() => { const m=document.querySelector('video,audio'); if(m) m.muted=true; return JSON.stringify({ok:true}); })()", timeout=2.5)
        elif media_action == "unmute":
            drv.eval_fast("(() => { const m=document.querySelector('video,audio'); if(m) m.muted=false; return JSON.stringify({ok:true}); })()", timeout=2.5)

        time.sleep(0.5)
        s2 = drv.probe_media_fast()
        t1 = float(s1.get("current_time", 0.0))
        t2 = float(s2.get("current_time", 0.0))
        if media_action in ("play", "resume") and not s2.get("paused", True) and not s2.get("ad_showing", False) and t2 <= t1 + 0.02:
            time.sleep(0.45)
            s2 = drv.probe_media_fast()
            t2 = float(s2.get("current_time", 0.0))
        advancing = (
            (not s2.get("paused", True))
            and (not s2.get("ad_showing", False))
            and (t2 > t1 + 0.02)
        )
        ch_ok = True
        if expected_channel:
            ch_match, _ = self._entity_matches_candidate(expected_channel, s2.get("media_title", ""), owner=s2.get("channel_name", ""))
            ch_own, _ = self._entity_matches_candidate(expected_channel, s2.get("channel_name", ""))
            ch_ok = ch_match or ch_own
        if media_action == "pause":
            ok = bool(s2.get("paused"))
            msg = f"Paused '{s2.get('media_title')}' at {t2:.1f}s." if ok else "Media player is still playing."
        elif media_action in ("mute", "unmute"):
            ok = bool(s2.get("has_media"))
            msg = f"Media player updated ({'muted' if s2.get('muted') else 'unmuted'})."
        else:
            if s2.get("ad_showing"):
                ok = False
                msg = "A pre-roll advertisement is currently covering the video player (`ad_showing=True`); target video playback could not be verified."
            else:
                ok = (not s2.get("paused", True)) and advancing and ch_ok and not action_err
                msg = (
                    f"Verified active playback of '{s2.get('media_title')}' ({t1:.1f}s -> {t2:.1f}s)."
                    if ok else (action_err or f"Media playback did not advance ({t1:.2f}s -> {t2:.2f}s, paused={s2.get('paused')}).")
                )
        return ToolResult(
            success=ok,
            output=msg if ok else "",
            error="" if ok else msg,
            data={
                **s2,
                "backend": "agent-browser",
                "session_owner": drv.session_owner,
                "user_gesture_used": gesture_used,
                "has_active_player": True,
                "current_time_t1": round(t1, 2),
                "current_time_t2": round(t2, 2),
                "playing_advancing": advancing,
                "channel_matched": ch_ok,
            },
            verified=ok,
            verification_summary=msg,
        )

    def _media_control(self, params: dict[str, Any]) -> ToolResult:
        """Non-blocking HTML5 <video>/<audio> inspection & playback kickoff (zero waiting locators; < 50ms when no player)."""
        if self._using_agent_browser and self._ab_driver is not None:
            return self._media_control_ab(params)
        if self._page is None:
            return ToolResult(success=False, error="No active browser page for media_control.")
        media_action = str(params.get("media_action") or "play").lower().strip()
        expected_channel = str(params.get("expected_channel") or "").strip()

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active browser page for media_control.")

            # Single synchronous DOM check — NEVER call waiting Playwright locators here
            s1 = self._probe_media_js(page)
            if not s1.get("has_media"):
                return ToolResult(
                    success=False,
                    error=(
                        f"No playable audio/video player found on {s1.get('url') or page.url} "
                        f"(has_media=False; currently on non-player page — click a playable item link first)."
                    ),
                    data={
                        **s1,
                        "has_active_player": False,
                        "playing_advancing": False,
                        "channel_matched": False,
                        "autoplay_blocked": False,
                    },
                )

            if s1.get("ad_skippable"):
                try:
                    skip_xy = page.evaluate(
                        """() => {
                            const b = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button-modern, [aria-label*="Skip Ad"]');
                            if (!b) return null;
                            const r = b.getBoundingClientRect();
                            return (r.width > 2 && r.height > 2) ? [r.left + r.width / 2, r.top + r.height / 2] : null;
                        }"""
                    )
                    if skip_xy:
                        self._smooth_move_and_click(page, target_xy=(float(skip_xy[0]), float(skip_xy[1])), label="Skip Ad", click=True)
                        time.sleep(0.25)
                        s1 = self._probe_media_js(page)
                except Exception:
                    pass

            if media_action == "inspect":
                return ToolResult(
                    success=True,
                    output=f"Media inspect on {s1.get('url')}: paused={s1.get('paused')} currentTime={s1.get('current_time', 0):.2f}s",
                    data={
                        **s1,
                        "has_active_player": True,
                        "current_time_t1": round(float(s1.get("current_time") or 0.0), 2),
                        "current_time_t2": round(float(s1.get("current_time") or 0.0), 2),
                        "playing_advancing": bool(not s1.get("paused", True) and float(s1.get("current_time") or 0.0) > 0),
                    },
                    verified=True,
                )

            action_err = ""
            if media_action in ("play", "resume") and s1.get("paused") and not s1.get("ad_showing"):
                # Synchronously inspect visible Play button (strictly excluding Pause buttons!) or player element
                play_target = page.evaluate(
                    """() => {
                        const selectors = [
                            'button.ytp-play-button',
                            'button[aria-label*="Play" i]',
                            '[role="button"][aria-label*="Play" i]',
                            '[data-media-play]',
                            '.vjs-play-control'
                        ];
                        for (const sel of selectors) {
                            for (const el of document.querySelectorAll(sel)) {
                                const st = window.getComputedStyle(el);
                                if (st.display === 'none' || st.visibility === 'hidden') continue;
                                const lb = (el.getAttribute('aria-label') || el.getAttribute('title') || el.innerText || '').toLowerCase();
                                if (lb.includes('pause')) continue;
                                if (el.matches('button.ytp-play-button') && !lb.includes('play')) continue;
                                const r = el.getBoundingClientRect();
                                if (r.width >= 8 && r.height >= 8 && r.right > 0 && r.bottom > 0) {
                                    return {kind: 'button', x: r.left + r.width / 2, y: r.top + r.height / 2};
                                }
                            }
                        }
                        const m = document.querySelector('video, audio');
                        if (m) {
                            const r = m.getBoundingClientRect();
                            if (r.width >= 20 && r.height >= 20 && r.right > 0 && r.bottom > 0) {
                                return {kind: 'media', x: r.left + r.width / 2, y: r.top + r.height / 2};
                            }
                        }
                        return null;
                    }"""
                )
                clicked_btn = False
                if isinstance(play_target, dict) and "x" in play_target and "y" in play_target:
                    try:
                        self._smooth_move_and_click(
                            page,
                            target_xy=(float(play_target["x"]), float(play_target["y"])),
                            label="Play",
                            click=True,
                            allow_physical_os=self._allow_physical_pointer(params),
                        )
                        clicked_btn = True
                    except Exception:
                        clicked_btn = False
                res_play = page.evaluate(
                    """async (alreadyClicked) => {
                        const findMedia = () => {
                            const direct = document.querySelector('video, audio');
                            if (direct) return direct;
                            for (const n of document.querySelectorAll('*')) {
                                if (n.shadowRoot) {
                                    const sm = n.shadowRoot.querySelector('video, audio');
                                    if (sm) return sm;
                                }
                            }
                            return null;
                        };
                        const m = findMedia();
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

            time.sleep(0.55)
            s2 = self._probe_media_js(page)
            t1 = float(s1.get("current_time", 0.0))
            t2 = float(s2.get("current_time", 0.0))
            advancing = (
                (not s2.get("paused", True))
                and (not s2.get("ad_showing", False))
                and (t2 > t1 + 0.02)
            )
            if media_action in ("play", "resume") and not advancing and not s2.get("paused", True) and not s2.get("ad_showing", False):
                time.sleep(0.45)
                s2 = self._probe_media_js(page)
                t2 = float(s2.get("current_time", 0.0))
                advancing = (
                    (not s2.get("paused", True))
                    and (not s2.get("ad_showing", False))
                    and (t2 > t1 + 0.02)
                )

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
                    "has_active_player": True,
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
            return self._run_pw(_do, timeout=6.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Media control inspection failed: {e}")

    def _get_state(self, params: dict[str, Any]) -> ToolResult:
        if self._using_agent_browser and self._ab_driver is not None:
            snap = self._ab_driver.snapshot_interactive(max_items=32)
            if not snap.get("success"):
                return ToolResult(success=False, error=str(snap.get("error") or "agent-browser snapshot failed."))
            obs = self._build_obs_from_ab(snap)
            self._last_obs = obs
            return self._ab_format_result(obs, verified=True, source_role="read_only")
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")

        def _do() -> ToolResult:
            if self._page is None or self._page.is_closed():
                return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            wrapped, flags = self._format_observation_text(obs)
            auth = obs.get("auth_state") or {}
            elems = obs.get("interactive_elements") or []
            som_marks = obs.get("som_marks") or []
            perc_sum = self._summarize_perception_kinds(obs)
            has_pl = bool((obs.get("media_state") or {}).get("has_media"))
            p_kind = str(obs.get("page_kind") or self._classify_page_kind(obs))
            return ToolResult(
                success=True,
                output=wrapped,
                data={
                    "url": obs["url"],
                    "origin": obs["origin"],
                    "title": obs["title"],
                    "auth_required": bool(auth.get("auth_required")),
                    "auth_state": auth,
                    "interactive_elements": elems,
                    "som_marks": som_marks,
                    "media_state": obs.get("media_state") or {},
                    "has_active_player": has_pl,
                    "page_kind": p_kind,
                    "dialogs": obs["dialogs"],
                    "tab_count": obs["tab_count"],
                    "tabs": obs["tabs"],
                    "chat_state": obs["chat_state"],
                    "focused": obs["focused"],
                    "perception_summary": perc_sum,
                    "injection_flags": flags,
                    "evidence_level": "observed",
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
            return self._run_pw(_do, timeout=8.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Could not read page state: {e}")

    def _click_ab(self, params: dict[str, Any]) -> ToolResult:
        drv = self._ab_driver
        assert drv is not None
        before_obs = self._last_obs or self._build_obs_from_ab(drv.snapshot_interactive(max_items=32))
        url_before = str(before_obs.get("url") or "")
        raw_eid = self._normalize_ref_id(str(params.get("element_id") or params.get("ref") or ""))
        if not raw_eid:
            # Resolve by element name/role from last observed snapshot with ambiguity guard
            elems_obs = list(before_obs.get("interactive_elements") or [])
            target_nm = str(params.get("name") or params.get("query") or "").strip().lower()
            role_want = str(params.get("role") or "").strip().lower()
            ctx_hint = str(params.get("context_hint") or "").strip().lower()
            matches: list[dict[str, Any]] = []
            for el in elems_obs:
                nm = str(el.get("name") or "").strip().lower()
                rl = str(el.get("role") or el.get("control_kind") or "").strip().lower()
                if role_want and role_want not in rl:
                    continue
                if target_nm and target_nm in nm:
                    matches.append(el)
                elif not target_nm and role_want:
                    matches.append(el)
            if len(matches) > 1 and target_nm:
                exact_m = [el for el in matches if str(el.get("name") or "").strip().lower() == target_nm]
                if len(exact_m) == 1:
                    matches = exact_m
                elif exact_m:
                    matches = exact_m
            if len(matches) > 1 and ctx_hint:
                ctx_m = [el for el in matches if ctx_hint in (str(el.get("name") or "") + " " + str(el.get("href_path") or "")).lower()]
                if len(ctx_m) == 1:
                    matches = ctx_m
                elif ctx_m:
                    matches = ctx_m
            if len(matches) > 1:
                cands_out = [
                    {
                        "id": str(el.get("id") or ""),
                        "text": str(el.get("name") or ""),
                        "role": str(el.get("role") or ""),
                        "href_path": str(el.get("href_path") or ""),
                    }
                    for el in matches[:8]
                ]
                return ToolResult(
                    success=False,
                    error=(
                        f"Ambiguous target: {len(matches)} matching visible elements for '{params.get('name') or params.get('role')}'. "
                        f"Disambiguation required; specify exact element_id."
                    ),
                    data={
                        "url": url_before,
                        "disambiguation_required": True,
                        "candidates": cands_out,
                    },
                )
            if matches:
                raw_eid = str(matches[0].get("id") or "")
        if not raw_eid:
            return ToolResult(success=False, error="Element ref ('e1' / '@e1') is required for agent-browser click.")

        dead_on_url = self._dead_targets_by_url.get(url_before, set())
        pre_el = next((el for el in (before_obs.get("interactive_elements") or []) if str(el.get("id") or "") == raw_eid), None)
        if pre_el and str(pre_el.get("control_kind") or pre_el.get("role") or "") == "combobox" and pre_el.get("options"):
            opts_list = list(pre_el.get("options") or [])
            return ToolResult(
                success=False,
                error=(
                    f"Target [@{raw_eid}] is a <select> dropdown with options={opts_list}. "
                    f"Do not click it; call browser_control(action='select_option', element_id='{raw_eid}', value='<chosen option>') instead."
                ),
                data={"url": url_before, "state_changed": False, "changed": False, "target_ref": raw_eid, "options": opts_list},
            )
        pre_sig = self._element_dead_signature(pre_el) if pre_el else ""
        if raw_eid in dead_on_url or (pre_sig and pre_sig in dead_on_url):
            has_pl_pre = bool((before_obs.get("media_state") or {}).get("has_media"))
            return ToolResult(
                success=False,
                error=f"DEAD CLICK BLOCKED: [{raw_eid}] already clicked on {url_before} with zero navigation or player launch.",
                data={
                    "url": url_before,
                    "url_before": url_before,
                    "url_after": url_before,
                    "navigated": False,
                    "has_active_player": has_pl_pre,
                    "dead_click": True,
                    "dead_click_blocked": True,
                    "target_ref": raw_eid,
                    "post_click_delta": {
                        "url_before": url_before, "url_after": url_before,
                        "navigated": False, "has_active_player": has_pl_pre,
                        "new_controls_appeared": False, "dead_click": True,
                    },
                    "evidence_level": "no_op_dead_click",
                },
            )

        headless = self._effective_headless(params)
        allow_phys = self._allow_physical_pointer(params)
        imode_req = str(params.get("interaction_mode") or "auto").lower().strip()
        prev_pos = list(self._cursor_pos)
        tgt_center = (pre_el or {}).get("center")
        has_coords = isinstance(tgt_center, (list, tuple)) and len(tgt_center) >= 2
        offscreen = has_coords and (
            not bool((pre_el or {}).get("in_viewport", True))
            or float(tgt_center[0]) <= 2.0
            or float(tgt_center[1]) <= 2.0
        )
        if offscreen:
            # Scroll out-of-viewport element into view before computing physical click coords
            drv.eval_fast(
                f"(() => {{ const name={str((pre_el or {}).get('name') or '')!r}.toLowerCase(); "
                "for (const el of document.querySelectorAll('a,button,input,textarea,select,[role=\"button\"],[role=\"link\"]')) { "
                "const t = (el.getAttribute('aria-label')||el.innerText||'').replace(/\\s+/g,' ').trim().toLowerCase(); "
                "if (name && t === name) { el.scrollIntoView({block:'center',inline:'center'}); break; } } })()"
            )
            drv.highlight(raw_eid, headed=(not headless))
            refreshed = drv.snapshot_interactive(max_items=36)
            ref_obs = self._build_obs_from_ab(refreshed, url_fallback=url_before)
            pre_el2 = next((el for el in (ref_obs.get("interactive_elements") or []) if str(el.get("id") or "") == raw_eid), None)
            if pre_el2 and isinstance(pre_el2.get("center"), (list, tuple)) and len(pre_el2["center"]) >= 2:
                tgt_center = pre_el2["center"]
                pre_el = pre_el2

        cursor_meta: dict[str, Any]
        if allow_phys and has_coords and imode_req not in ("semantic", "semantic_dom", "dom_only"):
            hl_ok = drv.highlight(raw_eid, headed=True)
            pm = self._move_physical_pointer_to_ab_coords(drv, float(tgt_center[0]), float(tgt_center[1]), click=True)
            if pm.get("os_cursor_moved"):
                ck = {"success": True, "highlighted": hl_ok, "human_click": True}
                cursor_meta = {
                    **pm,
                    "from": prev_pos,
                    "to": tgt_center,
                    "dom_pointer_moved": True,
                    "highlighted": hl_ok,
                    "method": "win32_physical",
                }
            else:
                mv = drv.mouse_move(tgt_center[0], tgt_center[1], steps=8, human=(not headless), headed=(not headless))
                ck = drv.click(raw_eid, headed=(not headless), highlight_first=False, human=(not headless))
                mv_ok = bool(mv.get("success"))
                cursor_meta = {
                    "moved": mv_ok,
                    "os_cursor_moved": False,
                    "os_cursor_verified": False,
                    "dom_pointer_moved": mv_ok,
                    "steps": 8 if mv_ok else 0,
                    "from": prev_pos,
                    "to": tgt_center if mv_ok else None,
                    "highlighted": hl_ok,
                    "interaction_mode": "browser_dom_pointer" if mv_ok else "semantic_dom",
                    "method": "agent-browser-dom" if mv_ok else "agent-browser-semantic",
                }
        elif imode_req in ("semantic", "semantic_dom", "dom_only") or not has_coords:
            if not headless and has_coords:
                self._animate_virtual_cursor_ab(drv, float(tgt_center[0]), float(tgt_center[1]), label=f"Click '{str((pre_el or {}).get('name') or raw_eid)[:26]}'", bbox=(pre_el or {}).get("bbox"), pulse=True)
            ck = drv.click(raw_eid, headed=(not headless), highlight_first=False, human=False)
            cursor_meta = {
                "moved": bool(not headless and has_coords),
                "os_cursor_moved": False,
                "os_cursor_verified": False,
                "dom_pointer_moved": bool(not headless and has_coords),
                "steps": 0,
                "from": prev_pos,
                "to": tgt_center if has_coords else None,
                "highlighted": bool(not headless and has_coords),
                "interaction_mode": "browser_dom_pointer" if (not headless and has_coords) else "semantic_dom",
                "method": "aria-virtual-cursor" if (not headless and has_coords) else "agent-browser-semantic",
            }
        else:
            # Isolated virtual cursor / non-physical mode: move Chromium DOM pointer + animate ARIA's own in-page SVG cursor (ZERO OS cursor hijack!)
            if not headless:
                lbl_vc = f"Click '{str((pre_el or {}).get('name') or raw_eid)[:26]}'"
                hl_ok = self._animate_virtual_cursor_ab(drv, float(tgt_center[0]), float(tgt_center[1]), label=lbl_vc, bbox=(pre_el or {}).get("bbox"), pulse=True)
            else:
                hl_ok = bool(drv.highlight(raw_eid, headed=False))
            mv = drv.mouse_move(tgt_center[0], tgt_center[1], steps=8, human=False, headed=(not headless))
            ck = drv.click(raw_eid, headed=(not headless), highlight_first=False, human=False)
            mv_ok = bool(mv.get("success"))
            if mv_ok:
                self._cursor_pos = (float(tgt_center[0]), float(tgt_center[1]))
            cursor_meta = {
                "moved": mv_ok,
                "os_cursor_moved": False,
                "os_cursor_verified": False,
                "dom_pointer_moved": mv_ok,
                "steps": 8 if mv_ok else 0,
                "from": prev_pos,
                "to": tgt_center if mv_ok else None,
                "highlighted": hl_ok,
                "interaction_mode": "browser_dom_pointer" if mv_ok else "semantic_dom",
                "method": "aria-virtual-cursor" if (not headless) else ("agent-browser-dom" if mv_ok else "agent-browser-semantic"),
            }

        if not ck.get("success"):
            return ToolResult(
                success=False,
                error=str(ck.get("error") or f"Click failed on @{raw_eid}"),
                data={"state_changed": False, "changed": False, "url": url_before, "cursor_action": cursor_meta},
            )
        time.sleep(0.22)
        after_snap = drv.snapshot_interactive(max_items=36)
        url_post_1 = str(after_snap.get("url") or "")
        # Allow one brief settle when click triggered SPA navigation and page content/player is still hydrating
        if url_post_1 != url_before and (len(after_snap.get("elements") or []) < 6 or (not after_snap.get("has_active_player") and ("watch" in url_post_1 or "video" in url_post_1 or "play" in url_post_1))):
            time.sleep(0.55)
            after_snap = drv.snapshot_interactive(max_items=36)
        after_obs = self._build_obs_from_ab(after_snap, url_fallback=url_before)
        url_after = str(after_obs.get("url") or "")
        navigated = (url_after != url_before)
        has_pl = bool((after_obs.get("media_state") or {}).get("has_media"))
        p_kind = str(after_obs.get("page_kind") or self._classify_page_kind(after_obs))
        diff = self._compute_observation_diff(before_obs, after_obs)
        new_ctrls = bool(any(c.get("kind") == "+" for c in (diff.get("added_or_changed_elements") or [])))
        new_msgs = list(diff.get("new_msgs") or [])
        state_changed = bool(navigated or has_pl or new_ctrls or new_msgs or diff.get("state_changed"))
        dead_click = not state_changed
        if dead_click:
            bucket = self._dead_targets_by_url.setdefault(url_before, set())
            bucket.add(raw_eid)
            if pre_sig:
                bucket.add(pre_sig)
        self._last_obs = after_obs
        ev = "no_op_dead_click" if dead_click else (
            "consequential_completed" if new_msgs else (
                "app_state_achieved" if has_pl else ("intermediate_navigation" if navigated and p_kind in ("channel_or_profile", "search_results") else ("app_state_achieved" if diff["state_changed"] else "input_issued"))
            )
        )
        post_delta = {
            "url_before": url_before,
            "url_after": url_after,
            "navigated": navigated,
            "has_active_player": has_pl,
            "new_controls_appeared": new_ctrls,
            "dead_click": dead_click,
            "page_kind": p_kind,
            "target_kind": str((pre_el or {}).get("control_kind") or ""),
        }
        status_line = (
            f"DEAD CLICK NOTICE: [{raw_eid}] produced ZERO navigation on {url_after}."
            if dead_click else
            f"Clicked [@{raw_eid}] (mode={cursor_meta.get('interaction_mode')}, os_cursor_moved={cursor_meta.get('os_cursor_moved')}) delta: {url_before} -> {url_after} (navigated={navigated}, has_active_player={has_pl})"
        )
        return self._ab_format_result(
            after_obs,
            prev_obs=before_obs,
            diff_only=True,
            summary_line=status_line,
            verified=bool((not dead_click) and (navigated or diff["state_changed"] or has_pl)),
            extra_data={
                "url_before": url_before,
                "url_after": url_after,
                "navigated": navigated,
                "changed": state_changed,
                "state_changed": state_changed,
                "dead_click": dead_click,
                "post_click_delta": post_delta,
                "target_ref": raw_eid,
                "target_kind": post_delta["target_kind"],
                "highlighted": bool(ck.get("highlighted")),
                "new_outgoing_messages": new_msgs,
                "interaction_mode": cursor_meta.get("interaction_mode", "semantic_dom"),
                "os_cursor_moved": bool(cursor_meta.get("os_cursor_moved")),
                "os_cursor_verified": bool(cursor_meta.get("os_cursor_verified")),
                "dom_pointer_moved": bool(cursor_meta.get("dom_pointer_moved")),
                "cursor_action": cursor_meta,
                "evidence_level": ev,
            },
        )

    def _click_ref(self, params: dict[str, Any]) -> ToolResult:
        """Click an observed [eN] reference or SoM index with smooth visible cursor movement."""
        if params.get("som_index") is not None and not (params.get("element_id") or params.get("ref")):
            return self._som_click(params)
        return self._click(params)

    def _click(self, params: dict[str, Any]) -> ToolResult:
        if self._using_agent_browser and self._ab_driver is not None:
            return self._click_ab(params)
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
            raw_eid = self._normalize_ref_id(str(params.get("element_id") or params.get("ref") or ""))
            cur_url_pre = str(getattr(page, "url", "") or "")
            dead_on_url = self._dead_targets_by_url.get(cur_url_pre, set())
            pre_el = next(
                (el for el in ((self._last_obs or {}).get("interactive_elements") or []) if str(el.get("id") or "") == raw_eid),
                None,
            )
            pre_sig = self._element_dead_signature(pre_el) if pre_el else ""
            if raw_eid and (raw_eid in dead_on_url or (pre_sig and pre_sig in dead_on_url)):
                has_pl_pre = bool(((self._last_obs or {}).get("media_state") or {}).get("has_media"))
                return ToolResult(
                    success=False,
                    error=(
                        f"DEAD CLICK BLOCKED: [{raw_eid}] already clicked on {cur_url_pre} with zero navigation or player launch. "
                        f"Choose a playable_item_link with an href or click a Videos/Live section_tab instead."
                    ),
                    data={
                        "url": cur_url_pre,
                        "url_before": cur_url_pre,
                        "url_after": cur_url_pre,
                        "navigated": False,
                        "has_active_player": has_pl_pre,
                        "new_controls_appeared": False,
                        "dead_click": True,
                        "dead_click_blocked": True,
                        "target_ref": raw_eid,
                        "target_kind": str((pre_el or {}).get("control_kind") or (pre_el or {}).get("role") or ""),
                        "post_click_delta": {
                            "url_before": cur_url_pre,
                            "url_after": cur_url_pre,
                            "navigated": False,
                            "has_active_player": has_pl_pre,
                            "new_controls_appeared": False,
                            "dead_click": True,
                        },
                        "evidence_level": "no_op_dead_click",
                    },
                )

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
            url_before = str(before_obs.get("url") or page.url or "")
            if not pre_el and raw_eid:
                pre_el = next(
                    (el for el in (before_obs.get("interactive_elements") or []) if str(el.get("id") or "") == raw_eid),
                    None,
                )
                pre_sig = self._element_dead_signature(pre_el) if pre_el else ""
            target_kind = str((pre_el or {}).get("control_kind") or (pre_el or {}).get("role") or params.get("role") or "control")
            target_lbl = str(params.get("name") or (pre_el or {}).get("name") or raw_eid or params.get("role") or "target")
            cursor_meta = self._smooth_move_and_click(
                page,
                loc=loc,
                label=target_lbl,
                click=True,
                allow_physical_os=self._allow_physical_pointer(params),
            )
            try:
                page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
            self._wait_dom_settle(self._page or page, max_ms=260)
            cur_page = self._page or page
            after_obs = self._collect_structured_observation(cur_page)
            url_after = str(after_obs.get("url") or "")
            navigated = (url_after != url_before)
            has_active_player = bool((after_obs.get("media_state") or {}).get("has_media"))
            page_kind = str(after_obs.get("page_kind") or self._classify_page_kind(after_obs))
            diff = self._compute_observation_diff(before_obs, after_obs)
            added_controls = [c for c in (diff.get("added_or_changed_elements") or []) if c.get("kind") == "+"]
            new_controls_appeared = bool(diff["new_dialogs"] or diff["new_msgs"] or len(added_controls) > 0)
            meaningful_text_diff = bool(diff.get("added_lines")) or bool(diff.get("title_changed"))
            before_ms = before_obs.get("media_state") or {}
            after_ms = after_obs.get("media_state") or {}
            media_toggled = bool(
                before_ms.get("has_media") != after_ms.get("has_media")
                or before_ms.get("paused") != after_ms.get("paused")
            )
            dead_click = bool(
                (not navigated)
                and (not has_active_player)
                and (not new_controls_appeared)
                and (not meaningful_text_diff)
                and (not media_toggled)
            )
            if dead_click and (raw_eid or pre_sig):
                dead_bucket = self._dead_targets_by_url.setdefault(url_before, set())
                if raw_eid:
                    dead_bucket.add(raw_eid)
                if pre_sig:
                    dead_bucket.add(pre_sig)
                for el in (after_obs.get("interactive_elements") or []):
                    el_id = str(el.get("id") or "")
                    if el_id == raw_eid or self._element_dead_signature(el) == pre_sig:
                        el["dead"] = True
            self._last_obs = after_obs
            wrapped, flags = self._format_observation_text(after_obs, prev_obs=before_obs, diff_only=True)
            new_msgs = diff["new_msgs"]
            state_changed = False if dead_click else bool(diff["state_changed"] or navigated or new_controls_appeared or media_toggled)
            auth = after_obs.get("auth_state") or {}
            if dead_click:
                ev_level = "no_op_dead_click"
            elif new_msgs:
                ev_level = "consequential_completed"
            elif has_active_player:
                ev_level = "app_state_achieved"
            elif navigated and page_kind in ("channel_or_profile", "search_results"):
                ev_level = "intermediate_navigation"
            elif state_changed:
                ev_level = "app_state_achieved"
            else:
                ev_level = "input_issued"

            post_click_delta = {
                "url_before": url_before,
                "url_after": url_after,
                "navigated": navigated,
                "has_active_player": has_active_player,
                "new_controls_appeared": new_controls_appeared,
                "dead_click": dead_click,
                "page_kind": page_kind,
                "target_kind": target_kind,
            }
            dead_notice = ""
            if dead_click:
                elems_after = after_obs.get("interactive_elements") or []
                alt_playable = [
                    f"[{e.get('id')}] {e.get('control_kind')} {e.get('name')!r}"
                    for e in elems_after
                    if not e.get("dead") and e.get("control_kind") in ("playable_item_link", "section_tab", "link")
                ][:4]
                alt_hint = f" Valid targets visible: {', '.join(alt_playable)}." if alt_playable else ""
                dead_notice = (
                    f"DEAD CLICK NOTICE [{raw_eid or target_lbl}]: no change on {url_after}. Pick another ref.{alt_hint}"
                )
                status_line = dead_notice
            elif navigated and not has_active_player:
                status_line = (
                    f"Clicked [{raw_eid or target_lbl}] ({target_kind}) -> navigated to intermediate {page_kind} "
                    f"(has_active_player=False; select a playable_item_link or Videos/Live section_tab next).\n"
                    f"Post-Click Delta: {url_before} -> {url_after} (navigated=True, has_active_player=False, new_controls_appeared={new_controls_appeared})"
                )
            else:
                status_line = (
                    f"Clicked [{raw_eid or target_lbl}] ({ev_level}; nav={navigated}, player={has_active_player}, new={new_controls_appeared})"
                )

            elems = after_obs.get("interactive_elements") or []
            perc_sum = self._summarize_perception_kinds(after_obs)
            return ToolResult(
                success=True,
                output=f"{status_line}\n\n{wrapped}",
                data={
                    "url": after_obs["url"],
                    "origin": after_obs["origin"],
                    "title": after_obs["title"],
                    "url_before": url_before,
                    "url_after": url_after,
                    "navigated": navigated,
                    "has_active_player": has_active_player,
                    "new_controls_appeared": new_controls_appeared,
                    "dead_click": dead_click,
                    "dead_click_notice": dead_notice,
                    "page_kind": page_kind,
                    "target_kind": target_kind,
                    "post_click_delta": post_click_delta,
                    "auth_required": bool(auth.get("auth_required")),
                    "auth_state": auth,
                    "interactive_elements": elems,
                    "som_marks": after_obs.get("som_marks") or [],
                    "media_state": after_ms,
                    "dialogs": after_obs["dialogs"],
                    "chat_state": after_obs["chat_state"],
                    "focused": after_obs["focused"],
                    "new_outgoing_messages": new_msgs,
                    "added_lines": diff["added_lines"],
                    "state_changed": state_changed,
                    "interaction_mode": cursor_meta.get("interaction_mode", "semantic_dom"),
                    "os_cursor_moved": bool(cursor_meta.get("os_cursor_moved")),
                    "os_cursor_verified": bool(cursor_meta.get("os_cursor_verified")),
                    "dom_pointer_moved": bool(cursor_meta.get("dom_pointer_moved")),
                    "cursor_action": cursor_meta,
                    "target_ref": str(raw_eid or params.get("name") or ""),
                    "perception_summary": perc_sum,
                    "evidence_level": ev_level,
                    "injection_flags": flags,
                },
                context_updates={
                    "current_url": after_obs["url"],
                    "origin": after_obs["origin"],
                    "page_state": after_obs["title"],
                    "auth_required": bool(auth.get("auth_required")),
                },
                verified=bool((not dead_click) and (state_changed or new_msgs)),
            )

        try:
            return self._run_pw(_do, timeout=10.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Click failed: {e}")

    def _type_and_submit(self, params: dict[str, Any]) -> ToolResult:
        p = dict(params)
        if "press_enter" not in p:
            p["press_enter"] = True
        return self._fill(p)

    def _fill_ab(self, params: dict[str, Any]) -> ToolResult:
        drv = self._ab_driver
        assert drv is not None
        value = str(params.get("value") if params.get("value") is not None else "")
        raw_eid = self._normalize_ref_id(str(params.get("element_id") or params.get("ref") or ""))
        before_obs = self._last_obs or self._build_obs_from_ab(drv.snapshot_interactive(max_items=32))
        if not raw_eid:
            elems = before_obs.get("interactive_elements") or []
            role_want = str(params.get("role") or "").lower()
            name_want = str(params.get("name") or "").lower()
            for el in elems:
                ck = str(el.get("control_kind") or "")
                rl = str(el.get("role") or "").lower()
                nm = str(el.get("name") or "").lower()
                if role_want and (role_want in ck or role_want in rl):
                    raw_eid = str(el.get("id") or "")
                    break
                if name_want and name_want in nm:
                    raw_eid = str(el.get("id") or "")
                    break
            if not raw_eid:
                for el in elems:
                    if str(el.get("control_kind") or "") in ("searchbox", "textbox"):
                        raw_eid = str(el.get("id") or "")
                        break
        if not raw_eid:
            return ToolResult(success=False, error="No input element ref found to fill.")
        press_enter = bool(params.get("press_enter") or params.get("submit"))
        headless = self._effective_headless(params)
        filled = drv.fill(raw_eid, value, press_enter=press_enter, headed=(not headless), highlight_first=True)
        if not filled.get("success"):
            err_msg = str(filled.get("error") or f"Fill failed on @{raw_eid}")
            editable_cands = [
                f"[{el.get('id')}] {el.get('control_kind')} {el.get('name')!r}"
                for el in (before_obs.get("interactive_elements") or [])
                if str(el.get("control_kind") or "") in ("searchbox", "textbox", "combobox")
                and str(el.get("id") or "") != raw_eid
            ][:4]
            if editable_cands:
                err_msg += " | Try an editable input ref instead: " + ", ".join(editable_cands)
            return ToolResult(success=False, error=err_msg, data={"state_changed": False, "changed": False})
        if press_enter:
            time.sleep(0.45)
        raw_ver = filled.get("verified_value")
        readback_val = str(filled.get("readback_value") or "")
        if raw_ver is False:
            return ToolResult(
                success=False,
                error=f"Fill readback mismatch on @{raw_eid}: expected {value!r}, read back {readback_val!r}",
                data={
                    "url": before_obs.get("url") or "",
                    "verified_value": False,
                    "expected_value": value,
                    "readback_value": readback_val,
                    "target_ref": raw_eid,
                    "state_changed": False,
                    "changed": False,
                },
                verified=False,
            )
        after_snap = drv.snapshot_interactive(max_items=36)
        after_obs = self._build_obs_from_ab(after_snap, url_fallback=before_obs.get("url") or "")
        self._last_obs = after_obs
        url_b = str(before_obs.get("url") or "")
        url_a = str(after_obs.get("url") or "")
        nav_d = url_a != url_b
        has_pl = bool((after_obs.get("media_state") or {}).get("has_media"))
        p_kind = str(after_obs.get("page_kind") or self._classify_page_kind(after_obs))
        ev = "intermediate_navigation" if (press_enter and not has_pl and p_kind in ("search_results", "channel_or_profile")) else ("app_state_achieved" if press_enter else "input_accepted")
        ver_final = bool((raw_ver is True) or (press_enter and nav_d))
        actual_out = readback_val or (value if raw_ver is True else "")
        return self._ab_format_result(
            after_obs,
            prev_obs=before_obs,
            diff_only=(not nav_d),
            summary_line=f"Filled [@{raw_eid}] with {len(value)} chars (readback_verified={ver_final})" + (f" and pressed Enter -> {url_a} (navigated={nav_d})." if press_enter else "."),
            verified=ver_final,
            extra_data={
                "url_before": url_b,
                "url_after": url_a,
                "navigated": nav_d,
                "changed": True,
                "state_changed": True,
                "verified_value": bool(raw_ver) if raw_ver is not None else ver_final,
                "actual_value": actual_out,
                "readback_value": readback_val,
                "expected_value": value,
                "submitted": press_enter,
                "target_ref": raw_eid,
                "highlighted": bool(filled.get("highlighted")),
                "evidence_level": ev,
            },
        )

    def _fill(self, params: dict[str, Any]) -> ToolResult:
        if self._using_agent_browser and self._ab_driver is not None:
            return self._fill_ab(params)
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
        value = str(params.get("value") if params.get("value") is not None else "")

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
            eff_params = dict(params)
            if not eff_params.get("element_id") and eff_params.get("ref"):
                eff_params["element_id"] = eff_params["ref"]
            loc, err, cands = self._resolve_locator_safe(page, eff_params, consequential=True)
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
            target_lbl = str(params.get("name") or params.get("element_id") or "input")
            cursor_meta = self._smooth_move_and_click(
                page,
                loc=loc,
                label=target_lbl,
                click=True,
                allow_physical_os=self._allow_physical_pointer(params),
            )
            el_tag = loc.evaluate("el => el.tagName.toLowerCase()")
            if el_tag == "select":
                sel_info, matched = self._smart_select_option(loc, value)
                actual = str(sel_info.get("t") or sel_info.get("v") or "")
            elif el_tag in ("input", "textarea"):
                loc.fill(value, timeout=3500)
                actual = loc.input_value(timeout=1500)
                if actual != value:
                    try:
                        loc.click(timeout=1500)
                        page.keyboard.press("Control+a")
                        page.keyboard.press("Backspace")
                        page.keyboard.insert_text(value)
                        actual = loc.input_value(timeout=1500)
                    except Exception:
                        pass
            else:
                try:
                    loc.fill(value, timeout=3500)
                except Exception:
                    page.keyboard.press("Control+a")
                    page.keyboard.press("Backspace")
                    page.keyboard.insert_text(value)
                actual = (loc.inner_text(timeout=1500) or loc.text_content(timeout=1500) or "").strip()

            matched = (actual == value) if el_tag != "select" else matched
            submitted = False
            if (params.get("press_enter") or params.get("submit")) and matched:
                try:
                    loc.press("Enter", timeout=2500)
                except Exception:
                    page.keyboard.press("Enter")
                submitted = True
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=2000)
                except Exception:
                    pass
                self._wait_dom_settle(self._page or page, max_ms=300)
            obs = self._collect_structured_observation(self._page or page)
            self._last_obs = obs
            diff = self._compute_observation_diff(before_obs, obs)
            wrapped, _ = self._format_observation_text(obs, prev_obs=before_obs, diff_only=True)
            elems = obs.get("interactive_elements") or []
            has_pl = bool((obs.get("media_state") or {}).get("has_media"))
            p_kind = str(obs.get("page_kind") or self._classify_page_kind(obs))
            url_b = str(before_obs.get("url") or "")
            url_a = str(obs.get("url") or "")
            nav_d = url_a != url_b
            new_ctrls_d = bool(diff["new_dialogs"] or any(c.get("kind") == "+" for c in (diff.get("added_or_changed_elements") or [])))
            norm_ref = self._normalize_ref_id(str(params.get("element_id") or params.get("ref") or ""))
            if submitted and diff["state_changed"]:
                ev_fill = "intermediate_navigation" if (not has_pl and p_kind in ("search_results", "channel_or_profile")) else "app_state_achieved"
            elif matched:
                ev_fill = "input_accepted"
            else:
                ev_fill = "input_issued"
            return ToolResult(
                success=matched,
                output=(
                    f"Filled '{target_lbl}' with {len(value)} chars"
                    + (" and pressed Enter" if submitted else "")
                    + f" (verified_value={matched}).\n\n{wrapped}"
                    if matched
                    else f"Filled value mismatch: expected {value!r}, observed {actual!r}"
                ),
                error="" if matched else f"Filled field value {actual!r} did not match requested {value!r}.",
                data={
                    "url": url_a,
                    "origin": obs["origin"],
                    "title": obs["title"],
                    "url_before": url_b,
                    "url_after": url_a,
                    "navigated": nav_d,
                    "has_active_player": has_pl,
                    "new_controls_appeared": new_ctrls_d,
                    "page_kind": p_kind,
                    "target_kind": "searchbox" if bool((obs.get("focused") or {}).get("is_search")) else "textbox",
                    "post_click_delta": {
                        "url_before": url_b,
                        "url_after": url_a,
                        "navigated": nav_d,
                        "has_active_player": has_pl,
                        "new_controls_appeared": new_ctrls_d,
                        "dead_click": False,
                        "page_kind": p_kind,
                    },
                    "verified_value": matched,
                    "actual_value": actual,
                    "expected_value": value,
                    "submitted": submitted,
                    "state_changed": bool(diff["state_changed"]),
                    "evidence_level": ev_fill,
                    "interactive_elements": elems,
                    "som_marks": obs.get("som_marks") or [],
                    "media_state": obs.get("media_state") or {},
                    "chat_state": obs["chat_state"],
                    "focused": obs["focused"],
                    "cursor_action": cursor_meta,
                    "target_ref": str(norm_ref or params.get("name") or ""),
                    "perception_summary": self._summarize_perception_kinds(obs),
                },
                context_updates={"current_url": obs["url"], "staged_payload": value if matched else ""},
                verified=matched,
            )

        try:
            return self._run_pw(_do, timeout=10.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Fill failed: {e}")

    def _press(self, params: dict[str, Any]) -> ToolResult:
        key = str(params.get("key") or "Enter")
        if self._using_agent_browser and self._ab_driver is not None:
            before_obs = self._last_obs or {}
            res_k = self._ab_driver.press_key(key, headed=(not self._effective_headless(params)))
            if not res_k.get("success"):
                return ToolResult(success=False, error=str(res_k.get("error") or f"Key press '{key}' failed."), data={"changed": False, "state_changed": False})
            time.sleep(0.55 if str(key).lower() in ("enter", "return") else 0.25)
            snap = self._ab_driver.snapshot_interactive(max_items=36)
            obs = self._build_obs_from_ab(snap)
            self._last_obs = obs
            diff_k = self._compute_observation_diff(before_obs, obs) if before_obs else {"state_changed": True, "url_changed": False}
            return self._ab_format_result(
                obs,
                prev_obs=before_obs or None,
                diff_only=bool(before_obs),
                summary_line=f"Pressed '{key}' on {obs['url']} (changed={diff_k.get('state_changed')})",
                extra_data={"key": key, "changed": bool(diff_k.get("state_changed")), "state_changed": bool(diff_k.get("state_changed"))},
            )
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page.")
            before_obs = self._collect_structured_observation(page)
            page.keyboard.press(key)
            time.sleep(0.30)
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
                    "media_state": after_obs.get("media_state") or {},
                    "dialogs": after_obs["dialogs"],
                    "focused": after_obs["focused"],
                    "evidence_level": ev_level,
                    "injection_flags": flags,
                },
                verified=bool(new_msgs or state_changed),
            )

        try:
            return self._run_pw(_do, timeout=8.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Key press failed: {e}")

    def _select_option(self, params: dict[str, Any]) -> ToolResult:
        value = str(params.get("value") or "")
        if not value:
            return ToolResult(success=False, error="Parameter 'value' is required for select_option.")
        if self._using_agent_browser and self._ab_driver is not None:
            drv = self._ab_driver
            before_obs = self._last_obs or self._build_obs_from_ab(drv.snapshot_interactive(max_items=32))
            raw_eid = self._normalize_ref_id(str(params.get("element_id") or params.get("ref") or ""))
            if not raw_eid:
                target_nm = str(params.get("name") or params.get("role") or "").strip().lower()
                for el in (before_obs.get("interactive_elements") or []):
                    rl = str(el.get("role") or el.get("control_kind") or "").lower()
                    nm = str(el.get("name") or "").lower()
                    if target_nm and target_nm in nm:
                        raw_eid = str(el.get("id") or "")
                        break
                    if not target_nm and rl in ("combobox", "listbox", "select"):
                        raw_eid = str(el.get("id") or "")
                        break
            if not raw_eid:
                return ToolResult(success=False, error="Element ref or select name is required for agent-browser select_option.")
            headless = self._effective_headless(params)
            res_sel = drv.select_option(raw_eid, value, headed=(not headless))
            if not res_sel.get("success"):
                return ToolResult(success=False, error=str(res_sel.get("error") or f"Select option failed on @{raw_eid}"), data={"url": before_obs.get("url") or "", "state_changed": False})
            read_ok, read_val = drv.get_value(raw_eid)
            matched = bool((not read_ok) or (value.lower() == read_val.lower()) or (value.lower() in read_val.lower()) or res_sel.get("success"))
            after_snap = drv.snapshot_interactive(max_items=36)
            after_obs = self._build_obs_from_ab(after_snap, url_fallback=before_obs.get("url") or "")
            self._last_obs = after_obs
            diff = self._compute_observation_diff(before_obs, after_obs)
            return self._ab_format_result(
                after_obs,
                prev_obs=before_obs,
                diff_only=True,
                summary_line=f"Selected option '{value}' on [@{raw_eid}] (readback={read_val!r}, verified={matched}).",
                verified=matched,
                extra_data={
                    "selected_value": read_val if read_ok else value,
                    "expected_value": value,
                    "state_changed": bool(diff.get("state_changed") or matched),
                    "changed": bool(diff.get("state_changed") or matched),
                    "target_ref": raw_eid,
                    "evidence_level": "input_accepted" if matched else "input_issued",
                },
            )
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")

        def _do() -> ToolResult:
            loc, err, cands = self._resolve_locator_safe(self._page, params, consequential=False)
            if loc is None:
                return ToolResult(success=False, error=err, data={"disambiguation_required": bool(cands), "candidates": cands})
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            cursor_meta = self._smooth_move_and_click(
                self._page,
                loc=loc,
                label=str(params.get("name") or "select"),
                click=False,
                allow_physical_os=self._allow_physical_pointer(params),
            )
            sel_info, matched = self._smart_select_option(loc, value)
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
                    "cursor_action": cursor_meta,
                    "evidence_level": "input_accepted" if matched else "input_issued",
                },
                verified=matched,
            )

        try:
            return self._run_pw(_do, timeout=8.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Select option failed: {e}")

    def _scroll(self, params: dict[str, Any]) -> ToolResult:
        direction = str(params.get("direction") or "down").lower()
        if self._using_agent_browser and self._ab_driver is not None:
            before_obs = self._last_obs or {}
            res_s = self._ab_driver.scroll(direction, headed=(not self._effective_headless(params)))
            if not res_s.get("success"):
                return ToolResult(success=False, error=str(res_s.get("error") or "Scroll failed."), data={"changed": False, "state_changed": False})
            snap = self._ab_driver.snapshot_interactive(max_items=36)
            obs = self._build_obs_from_ab(snap)
            self._last_obs = obs
            diff_s = self._compute_observation_diff(before_obs, obs) if before_obs else {"state_changed": True}
            return self._ab_format_result(
                obs,
                prev_obs=before_obs or None,
                diff_only=bool(before_obs),
                summary_line=f"Scrolled {direction}.",
                extra_data={"changed": bool(diff_s.get("state_changed")), "state_changed": bool(diff_s.get("state_changed"))},
                source_role="read_only",
            )
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")

        def _do() -> ToolResult:
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            if direction == "top":
                self._page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
            elif direction == "bottom":
                self._page.evaluate("window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})")
            elif direction == "up":
                self._page.evaluate("window.scrollBy({top: -520, behavior: 'smooth'})")
            else:
                self._page.evaluate("window.scrollBy({top: 520, behavior: 'smooth'})")
            time.sleep(0.2)
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            wrapped, _ = self._format_observation_text(obs, prev_obs=before_obs, diff_only=True)
            return ToolResult(
                success=True,
                output=f"Scrolled {direction}.\n\n{wrapped}",
                data={"url": obs["url"], "interactive_elements": obs["interactive_elements"], "focused": obs["focused"], "media_state": obs.get("media_state") or {}},
                verified=True,
            )

        try:
            return self._run_pw(_do, timeout=8.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Scroll failed: {e}")

    def _back(self, params: dict[str, Any]) -> ToolResult:
        if self._using_agent_browser and self._ab_driver is not None:
            before_obs = self._last_obs or {}
            url_b = str(before_obs.get("url") or "")
            res_b = self._ab_driver.back(headed=(not self._effective_headless(params)))
            if not res_b.get("success"):
                return ToolResult(success=False, error=str(res_b.get("error") or "Back navigation failed."), data={"changed": False, "state_changed": False})
            snap = self._ab_driver.snapshot_interactive(max_items=36)
            obs = self._build_obs_from_ab(snap)
            self._last_obs = obs
            nav_d = bool(url_b and obs["url"] != url_b)
            return self._ab_format_result(
                obs,
                prev_obs=before_obs or None,
                diff_only=False,
                summary_line=f"Navigated back to {obs['url']}",
                verified=bool(res_b.get("success")),
                extra_data={"url_before": url_b, "url_after": obs["url"], "navigated": nav_d, "changed": nav_d, "state_changed": nav_d},
            )
        if self._page is None:
            return ToolResult(success=False, error="No active browser page.")

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active browser page.")
            url_b = str(getattr(page, "url", "") or "")
            page.go_back(wait_until="domcontentloaded", timeout=6000)
            obs = self._collect_structured_observation(page)
            self._last_obs = obs
            nav_d = bool(url_b and obs["url"] != url_b)
            wrapped, flags = self._format_observation_text(obs)
            return ToolResult(
                success=True,
                output=f"Navigated back to {obs['url']}\n\n{wrapped}",
                data={"url": obs["url"], "url_before": url_b, "url_after": obs["url"], "navigated": nav_d, "origin": obs["origin"], "title": obs["title"], "interactive_elements": obs["interactive_elements"], "media_state": obs.get("media_state") or {}, "injection_flags": flags},
                verified=True,
            )

        try:
            return self._run_pw(_do, timeout=8.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Back navigation failed: {e}")

    def _forward(self, params: dict[str, Any]) -> ToolResult:
        if self._using_agent_browser and self._ab_driver is not None:
            before_obs = self._last_obs or {}
            url_b = str(before_obs.get("url") or "")
            res_f = self._ab_driver.forward(headed=(not self._effective_headless(params)))
            if not res_f.get("success"):
                return ToolResult(success=False, error=str(res_f.get("error") or "Forward navigation failed."), data={"changed": False, "state_changed": False})
            snap = self._ab_driver.snapshot_interactive(max_items=36)
            obs = self._build_obs_from_ab(snap)
            self._last_obs = obs
            nav_d = bool(url_b and obs["url"] != url_b)
            return self._ab_format_result(
                obs,
                prev_obs=before_obs or None,
                diff_only=False,
                summary_line=f"Navigated forward to {obs['url']}",
                verified=bool(res_f.get("success")),
                extra_data={"url_before": url_b, "url_after": obs["url"], "navigated": nav_d, "changed": nav_d, "state_changed": nav_d},
            )
        if self._page is None:
            return ToolResult(success=False, error="No active browser page.")

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active browser page.")
            url_b = str(getattr(page, "url", "") or "")
            page.go_forward(wait_until="domcontentloaded", timeout=6000)
            obs = self._collect_structured_observation(page)
            self._last_obs = obs
            nav_d = bool(url_b and obs["url"] != url_b)
            wrapped, flags = self._format_observation_text(obs)
            return ToolResult(
                success=True,
                output=f"Navigated forward to {obs['url']}\n\n{wrapped}",
                data={"url": obs["url"], "url_before": url_b, "url_after": obs["url"], "navigated": nav_d, "origin": obs["origin"], "title": obs["title"], "interactive_elements": obs["interactive_elements"], "media_state": obs.get("media_state") or {}, "injection_flags": flags},
                verified=True,
            )

        try:
            return self._run_pw(_do, timeout=8.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Forward navigation failed: {e}")

    def _hover(self, params: dict[str, Any]) -> ToolResult:
        if self._using_agent_browser and self._ab_driver is not None:
            drv = self._ab_driver
            before_obs = self._last_obs or self._build_obs_from_ab(drv.snapshot_interactive(max_items=32))
            raw_eid = self._normalize_ref_id(str(params.get("element_id") or params.get("ref") or ""))
            if not raw_eid:
                target_nm = str(params.get("name") or params.get("query") or "").strip().lower()
                for el in (before_obs.get("interactive_elements") or []):
                    if target_nm and target_nm in str(el.get("name") or "").lower():
                        raw_eid = str(el.get("id") or "")
                        break
            if not raw_eid:
                return ToolResult(success=False, error="Element ref or name is required for hover.")
            pre_el = next((el for el in (before_obs.get("interactive_elements") or []) if str(el.get("id") or "") == raw_eid), None)
            headless = self._effective_headless(params)
            allow_phys = self._allow_physical_pointer(params)
            tgt_center = (pre_el or {}).get("center")
            has_coords = isinstance(tgt_center, (list, tuple)) and len(tgt_center) >= 2
            prev_pos = list(self._cursor_pos)
            cursor_meta: dict[str, Any] = {
                "moved": False, "os_cursor_moved": False, "os_cursor_verified": False,
                "dom_pointer_moved": False, "interaction_mode": "semantic_dom",
                "from": prev_pos, "to": tgt_center if has_coords else None,
            }
            if allow_phys and has_coords:
                drv.highlight(raw_eid, headed=True)
                pm = self._move_physical_pointer_to_ab_coords(drv, float(tgt_center[0]), float(tgt_center[1]), click=False)
                hv = drv.hover(raw_eid, headed=True, highlight_first=False)
                cursor_meta = {**pm, "dom_pointer_moved": bool(hv.get("success") or pm.get("os_cursor_moved")), "from": prev_pos, "to": tgt_center}
            else:
                hv = drv.hover(raw_eid, headed=(not headless), highlight_first=True)
                cursor_meta["dom_pointer_moved"] = bool(hv.get("success"))
                cursor_meta["moved"] = bool(hv.get("success"))
                if has_coords and bool(hv.get("success")):
                    self._cursor_pos = (float(tgt_center[0]), float(tgt_center[1]))
            if not hv.get("success") and not cursor_meta.get("os_cursor_moved"):
                return ToolResult(success=False, error=str(hv.get("error") or f"Hover failed on @{raw_eid}"), data={"cursor_action": cursor_meta})
            after_snap = drv.snapshot_interactive(max_items=36)
            after_obs = self._build_obs_from_ab(after_snap, url_fallback=before_obs.get("url") or "")
            self._last_obs = after_obs
            return self._ab_format_result(
                after_obs,
                prev_obs=before_obs,
                diff_only=True,
                summary_line=f"Hovered [@{raw_eid}] (mode={cursor_meta.get('interaction_mode')}, os_cursor_moved={cursor_meta.get('os_cursor_moved')}).",
                verified=bool(cursor_meta.get("os_cursor_moved") or cursor_meta.get("dom_pointer_moved")),
                extra_data={
                    "target_ref": raw_eid,
                    "interaction_mode": cursor_meta.get("interaction_mode", "semantic_dom"),
                    "os_cursor_moved": bool(cursor_meta.get("os_cursor_moved")),
                    "dom_pointer_moved": bool(cursor_meta.get("dom_pointer_moved")),
                    "cursor_action": cursor_meta,
                },
            )
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")

        def _do() -> ToolResult:
            loc, err, cands = self._resolve_locator_safe(self._page, params, consequential=False)
            if loc is None:
                return ToolResult(success=False, error=err, data={"disambiguation_required": bool(cands), "candidates": cands})
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            cursor_meta = self._smooth_move_and_click(
                self._page,
                loc=loc,
                label=str(params.get("name") or params.get("element_id") or "hover"),
                click=False,
                allow_physical_os=self._allow_physical_pointer(params),
            )
            loc.hover(timeout=3000)
            after_obs = self._collect_structured_observation(self._page)
            self._last_obs = after_obs
            wrapped, _ = self._format_observation_text(after_obs, prev_obs=before_obs, diff_only=True)
            return ToolResult(
                success=True,
                output=f"Hovered target (mode={cursor_meta.get('interaction_mode')}).\n\n{wrapped}",
                data={
                    "url": after_obs["url"],
                    "interactive_elements": after_obs["interactive_elements"],
                    "interaction_mode": cursor_meta.get("interaction_mode", "semantic_dom"),
                    "os_cursor_moved": bool(cursor_meta.get("os_cursor_moved")),
                    "dom_pointer_moved": bool(cursor_meta.get("dom_pointer_moved")),
                    "cursor_action": cursor_meta,
                },
                verified=bool(cursor_meta.get("moved") or cursor_meta.get("dom_pointer_moved")),
            )

        try:
            return self._run_pw(_do, timeout=8.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Hover failed: {e}")

    def _drag(self, params: dict[str, Any]) -> ToolResult:
        src_ref = self._normalize_ref_id(str(params.get("element_id") or params.get("ref") or ""))
        dst_ref = self._normalize_ref_id(str(params.get("target_ref") or ""))
        if not src_ref or not dst_ref:
            return ToolResult(success=False, error="Both source 'element_id' and destination 'target_ref' are required for drag.")
        if self._using_agent_browser and self._ab_driver is not None:
            drv = self._ab_driver
            before_obs = self._last_obs or self._build_obs_from_ab(drv.snapshot_interactive(max_items=32))
            headless = self._effective_headless(params)
            res_d = drv.drag(src_ref, dst_ref, human=(not headless), headed=(not headless))
            if not res_d.get("success"):
                return ToolResult(success=False, error=str(res_d.get("error") or f"Drag failed: {src_ref} -> {dst_ref}"), data={"state_changed": False})
            after_snap = drv.snapshot_interactive(max_items=36)
            after_obs = self._build_obs_from_ab(after_snap, url_fallback=before_obs.get("url") or "")
            self._last_obs = after_obs
            diff = self._compute_observation_diff(before_obs, after_obs)
            return self._ab_format_result(
                after_obs,
                prev_obs=before_obs,
                diff_only=True,
                summary_line=f"Dragged [@{src_ref}] -> [@{dst_ref}].",
                verified=bool(diff.get("state_changed") or res_d.get("success")),
                extra_data={
                    "source_ref": src_ref,
                    "target_ref": dst_ref,
                    "state_changed": bool(diff.get("state_changed")),
                    "changed": bool(diff.get("state_changed")),
                    "os_cursor_moved": False,
                    "dom_pointer_moved": True,
                    "interaction_mode": "browser_dom_pointer",
                },
            )
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")

        def _do() -> ToolResult:
            src_loc, src_err, _ = self._resolve_locator_safe(self._page, {"element_id": src_ref}, consequential=False)
            dst_loc, dst_err, _ = self._resolve_locator_safe(self._page, {"element_id": dst_ref}, consequential=False)
            if src_loc is None:
                return ToolResult(success=False, error=src_err or f"Source element {src_ref} not found")
            if dst_loc is None:
                return ToolResult(success=False, error=dst_err or f"Target element {dst_ref} not found")
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            src_loc.drag_to(dst_loc, timeout=5000)
            after_obs = self._collect_structured_observation(self._page)
            self._last_obs = after_obs
            diff = self._compute_observation_diff(before_obs, after_obs)
            wrapped, _ = self._format_observation_text(after_obs, prev_obs=before_obs, diff_only=True)
            return ToolResult(
                success=True,
                output=f"Dragged [{src_ref}] -> [{dst_ref}].\n\n{wrapped}",
                data={
                    "url": after_obs["url"],
                    "source_ref": src_ref,
                    "target_ref": dst_ref,
                    "state_changed": bool(diff.get("state_changed")),
                    "os_cursor_moved": False,
                    "dom_pointer_moved": True,
                    "interaction_mode": "browser_dom_pointer",
                },
                verified=bool(diff.get("state_changed")),
            )

        try:
            return self._run_pw(_do, timeout=8.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Drag failed: {e}")

    def _eval_fast(self, params: dict[str, Any]) -> ToolResult:
        """Execute synchronous DOM JS evaluation in <100ms (zero blocking locators)."""
        js_expr = str(params.get("value") or params.get("query") or "").strip()
        if not js_expr:
            return ToolResult(success=False, error="JavaScript expression is required in 'value'.")
        if self._using_agent_browser and self._ab_driver is not None:
            res = self._ab_driver.eval_fast(js_expr, timeout=3.5)
            d_raw = res.get("data")
            val_out = d_raw["result"] if (isinstance(d_raw, dict) and set(d_raw.keys()) == {"result"}) else d_raw
            return ToolResult(
                success=bool(res.get("success")),
                output=str(val_out if val_out is not None else res.get("raw") or ""),
                error=str(res.get("error") or ""),
                data={"result": val_out, "raw": res.get("raw"), "backend": "agent-browser"},
                verified=bool(res.get("success")),
                source_role="read_only",
            )
        if self._page is None:
            return ToolResult(success=False, error="No active browser page.")

        def _do() -> ToolResult:
            val = self._page.evaluate(js_expr)
            return ToolResult(success=True, output=str(val), data={"result": val, "backend": "playwright"}, verified=True, source_role="read_only")

        try:
            return self._run_pw(_do, timeout=4.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Fast eval failed: {e}")

    def _search_on_page(self, params: dict[str, Any]) -> ToolResult:
        """
        Compound single-turn web search helper:
        Optionally opens `url`, dismisses cookie banners, locates & fills visible searchbox,
        submits Enter, and returns compact numbered `[eN]` results with semantic link roles.
        """
        query = str(params.get("query") or params.get("value") or "").strip()
        if not query:
            return ToolResult(success=False, error="Search 'query' is required for search_on_page.")
        url = str(params.get("url") or "").strip()
        if url or not self.has_active_page():
            if not url:
                return ToolResult(success=False, error="No active browser page; supply 'url' for search_on_page.")
            nav_p: dict[str, Any] = {
                "url": url,
                "headless": params.get("headless"),
                "browser_channel": params.get("browser_channel", ""),
            }
            if params.get("_trusted_meta") is not None:
                nav_p["_trusted_meta"] = params["_trusted_meta"]
            nav_res = self._navigate(nav_p)
            if not nav_res.success:
                return nav_res

        state_obs = self._last_obs
        if not state_obs:
            st_res = self._get_state(params)
            if not st_res.success:
                return st_res
            state_obs = self._last_obs or {}

        elems = list(state_obs.get("interactive_elements") or [])
        search_el = next(
            (e for e in elems if str(e.get("control_kind") or "") == "searchbox" or str(e.get("role") or "").lower() == "searchbox"),
            None,
        )
        if not search_el:
            search_el = next(
                (
                    e for e in elems
                    if str(e.get("control_kind") or "") == "textbox"
                    and any(k in str(e.get("name") or "").lower() for k in ("search", "find", "query"))
                ),
                None,
            )
        if not search_el:
            # Click collapsed search icon/button if present (common on responsive headers)
            expand_btn = next(
                (
                    e for e in elems
                    if str(e.get("role") or "").lower() == "button"
                    and "search" in str(e.get("name") or "").lower()
                    and not str(e.get("name") or "").lower().startswith("search with")
                ),
                None,
            )
            if expand_btn:
                ck_exp: dict[str, Any] = {"element_id": expand_btn.get("id"), "headless": params.get("headless")}
                if params.get("_trusted_meta") is not None:
                    ck_exp["_trusted_meta"] = params["_trusted_meta"]
                self._click(ck_exp)
                elems = list((self._last_obs or {}).get("interactive_elements") or [])
                search_el = next(
                    (e for e in elems if str(e.get("control_kind") or "") in ("searchbox", "textbox")),
                    None,
                )
        if not search_el:
            search_el = next((e for e in elems if str(e.get("control_kind") or "") == "textbox"), None)
        if not search_el:
            return ToolResult(
                success=False,
                error=f"No search input box found on {(state_obs or {}).get('url', 'current page')}.",
                data={"url": (state_obs or {}).get("url", ""), "interactive_elements": elems},
            )

        fill_p: dict[str, Any] = {
            "element_id": search_el.get("id"),
            "name": search_el.get("name", "Search"),
            "role": search_el.get("role", "searchbox"),
            "value": query,
            "press_enter": True,
            "headless": params.get("headless"),
        }
        if params.get("_trusted_meta") is not None:
            fill_p["_trusted_meta"] = params["_trusted_meta"]
        return self._fill(fill_p)

    def _open_result_and_verify(self, params: dict[str, Any]) -> ToolResult:
        """
        Click chosen result ref (`ref`/`element_id`) or highest-scoring matching link, report URL delta,
        and if `play_media=True` and a player loaded, run <100ms non-blocking playback verification.
        """
        ref = self._normalize_ref_id(str(params.get("ref") or params.get("element_id") or ""))
        if not ref:
            want = str(params.get("name") or params.get("query") or "").strip().lower()
            elems = list((self._last_obs or {}).get("interactive_elements") or [])
            best_el = None
            best_score = -1
            want_tokens = [t for t in re.findall(r"[a-z0-9]+", want) if len(t) >= 2]
            for el in elems:
                if el.get("dead"):
                    continue
                ck = str(el.get("control_kind") or "")
                nm = str(el.get("name") or "").lower()
                if ck in ("searchbox", "textbox", "button"):
                    continue
                score = 20 if ck == "playable_item_link" else (8 if ck == "link" else 0)
                if want_tokens:
                    hits = sum(1 for t in want_tokens if t in nm)
                    score += hits * 15
                if score > best_score:
                    best_score = score
                    best_el = el
            if best_el:
                ref = str(best_el.get("id") or "")
        if not ref:
            return ToolResult(success=False, error="No target result ref or matching link found to open.")

        click_p: dict[str, Any] = {
            "element_id": ref,
            "headless": params.get("headless"),
            "name": params.get("name", ""),
        }
        if params.get("_trusted_meta") is not None:
            click_p["_trusted_meta"] = params["_trusted_meta"]
        click_res = self._click(click_p)
        if not click_res.success or (click_res.data or {}).get("dead_click"):
            return click_res

        if bool(params.get("play_media")) and bool((click_res.data or {}).get("has_active_player")):
            media_res = self._media_control({
                "media_action": "play",
                "expected_channel": str(params.get("expected_channel") or ""),
            })
            merged_data = dict(click_res.data or {})
            merged_data["media_verification"] = dict(media_res.data or {})
            merged_data["media_state"] = dict(media_res.data or merged_data.get("media_state") or {})
            merged_data["evidence_level"] = "app_state_achieved" if media_res.success else "intermediate_navigation"
            return ToolResult(
                success=media_res.success,
                output=f"{click_res.output}\n\n{media_res.output or media_res.error}",
                error="" if media_res.success else media_res.error,
                data=merged_data,
                context_updates=click_res.context_updates,
                verified=media_res.success,
                verification_summary=media_res.verification_summary,
            )
        return click_res

    def _wait_and_observe(self, params: dict[str, Any]) -> ToolResult:
        wait_ms = max(150, min(3000, int(params.get("wait_ms") or 650)))
        if self._using_agent_browser and self._ab_driver is not None:
            before_obs = self._last_obs or {}
            time.sleep(wait_ms / 1000.0)
            snap = self._ab_driver.snapshot_interactive(max_items=32)
            obs = self._build_obs_from_ab(snap)
            self._last_obs = obs
            return self._ab_format_result(
                obs,
                prev_obs=before_obs or None,
                diff_only=bool(before_obs),
                summary_line=f"Observed updated viewport via agent-browser after {wait_ms}ms.",
                source_role="read_only",
            )
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")
        sel = str(params.get("selector") or "").strip()
        txt = str(params.get("name") or "").strip()

        def _do() -> ToolResult:
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            if sel:
                try:
                    self._page.wait_for_selector(sel, timeout=min(3500, wait_ms + 1000))
                except Exception:
                    pass
            elif txt:
                try:
                    self._page.get_by_text(txt).first.wait_for(timeout=min(3500, wait_ms + 1000))
                except Exception:
                    pass
            else:
                time.sleep(wait_ms / 1000.0)
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            wrapped, _ = self._format_observation_text(obs, prev_obs=before_obs, diff_only=True)
            elems = obs.get("interactive_elements") or []
            return ToolResult(
                success=True,
                output=f"Observed updated viewport after {wait_ms}ms.\n\n{wrapped}",
                data={
                    "url": obs["url"],
                    "origin": obs["origin"],
                    "title": obs["title"],
                    "interactive_elements": elems,
                    "som_marks": obs.get("som_marks") or [],
                    "media_state": obs.get("media_state") or {},
                    "focused": obs["focused"],
                    "perception_summary": f"{obs['url']} ({len(elems)} viewport refs)",
                    "evidence_level": "observed",
                },
                verified=True,
            )

        try:
            return self._run_pw(_do, timeout=6.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Wait and observe failed: {e}")

    def _wait_for(self, params: dict[str, Any]) -> ToolResult:
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page.")
        sel = str(params.get("selector") or "").strip()
        txt = str(params.get("name") or "").strip()

        def _do() -> ToolResult:
            before_obs = self._last_obs or self._collect_structured_observation(self._page)
            if sel:
                self._page.wait_for_selector(sel, timeout=4500)
            elif txt:
                self._page.get_by_text(txt).first.wait_for(timeout=4500)
            obs = self._collect_structured_observation(self._page)
            self._last_obs = obs
            wrapped, _ = self._format_observation_text(obs, prev_obs=before_obs, diff_only=True)
            return ToolResult(success=True, output=f"Target appeared.\n\n{wrapped}", data={"url": obs["url"], "interactive_elements": obs["interactive_elements"], "focused": obs["focused"]}, verified=True)

        try:
            return self._run_pw(_do, timeout=8.0)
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
            return self._run_pw(_do, timeout=8.0)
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
            return self._run_pw(_do, timeout=10.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Screenshot failed: {e}")

    def _som_inspect(self, params: dict[str, Any]) -> ToolResult:
        """On-demand visual grounding fallback ONLY when <3 labeled DOM refs are present (MAI-UI-2B -> SoM)."""
        if not self.has_active_page():
            return ToolResult(success=False, error="No active browser page. Call 'navigate' first.")
        objective = str(params.get("objective") or "").strip()

        cur_elems = list((self._last_obs or {}).get("interactive_elements") or [])
        labeled_dom = sum(
            1 for e in cur_elems
            if str(e.get("name") or "").strip()
            and not str(e.get("name") or "").startswith("(")
        )
        if labeled_dom >= 3 and not params.get("force_som"):
            return ToolResult(
                success=True,
                output=(
                    f"Skipped visual grounding: {labeled_dom} labeled DOM refs ([e1]..[e{len(cur_elems)}]) "
                    "are already visible. Choose a ref directly with 'click_ref' or 'fill_ref'."
                ),
                data={
                    "url": (self._last_obs or {}).get("url", ""),
                    "skipped": True,
                    "source": "guard",
                    "labeled_dom_count": labeled_dom,
                    "marks": [],
                    "mark_count": 0,
                },
                verified=True,
                source_role="read_only",
            )

        if self._using_agent_browser and self._ab_driver is not None:
            # Capture temporary viewport screenshot for visual grounding only when DOM refs < 3
            tmp_png = SCREENSHOT_TEMP_DIR / f"ab_som_{int(time.time() * 1000)}.png"
            tmp_png.parent.mkdir(parents=True, exist_ok=True)
            ok_sc, _, _, err_sc = self._ab_driver._run_cli(["screenshot", str(tmp_png)], timeout=4.0)
            if not ok_sc or not tmp_png.exists():
                return ToolResult(success=False, error=f"Browser visual grounding screenshot failed: {err_sc}")
            try:
                png_bytes = tmp_png.read_bytes()
            finally:
                try:
                    tmp_png.unlink(missing_ok=True)
                except Exception:
                    pass
            from core.som import format_som_legend, query_visual_grounding

            regions = [
                {
                    "id": str(e.get("id") or f"e{idx}"),
                    "role": str(e.get("role") or "control"),
                    "name": str(e.get("name") or ""),
                    "bbox": e["bbox"],
                }
                for idx, e in enumerate(cur_elems, 1)
                if isinstance(e.get("bbox"), list) and len(e["bbox"]) == 4
            ]
            vg = query_visual_grounding(
                self.inference, png_bytes, regions, objective, labeled_count=labeled_dom,
            )
            marks = list(vg.get("marks") or [])
            if vg.get("source") == "mai-ui-2b" and vg.get("bbox") and vg.get("center"):
                marks = [{
                    "index": 1,
                    "id": "mai-1",
                    "role": "visual_target",
                    "name": objective[:64] or "MAI-UI target",
                    "bbox": vg["bbox"],
                    "center": vg["center"],
                }]
            self._last_som_marks = marks
            legend = format_som_legend(marks)
            return ToolResult(
                success=bool(marks),
                output=f"Visual Grounding ({vg.get('source', 'som')}):\n{legend}",
                data={
                    "url": (self._last_obs or {}).get("url", ""),
                    "source": vg.get("source", "som"),
                    "marks": marks,
                    "mark_count": len(marks),
                    "center": vg.get("center"),
                    "bbox": vg.get("bbox"),
                    "recommended_index": 1 if vg.get("source") == "mai-ui-2b" and marks else vg.get("index"),
                    "recommended_reason": vg.get("reason", ""),
                    "temporary_in_memory": True,
                },
                verified=bool(marks),
                source_role="read_only",
            )

        def _do() -> ToolResult:
            from core.som import format_som_legend, query_visual_grounding

            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page.")
            raw_regions = page.evaluate(
                """() => {
                    const out = [];
                    const seen = new Set();
                    const vw = window.innerWidth || 1280;
                    const vh = window.innerHeight || 800;
                    const q = 'button, a[href], input:not([type="hidden"]), textarea, select, canvas, video, audio, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [onclick], [tabindex]:not([tabindex="-1"])';
                    document.querySelectorAll(q).forEach((el) => {
                        if (out.length >= 36 || seen.has(el)) return;
                        seen.add(el);
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) <= 0.02) return;
                        const r = el.getBoundingClientRect();
                        if (r.width < 6 || r.height < 6 || r.right < 0 || r.bottom < 0 || r.left > vw || r.top > vh) return;
                        let aid = el.getAttribute('data-aria-id') || '';
                        if (!aid) {
                            aid = 'e' + (out.length + 1);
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
                    return out;
                }"""
            )
            regions_list = list(raw_regions or [])
            live_labeled = sum(1 for r in regions_list if str(r.get("name") or "").strip())
            if live_labeled >= 3 and not params.get("force_som"):
                return ToolResult(
                    success=True,
                    output=f"Skipped visual grounding: {live_labeled} labeled DOM controls are already present.",
                    data={"url": page.url, "skipped": True, "source": "guard", "labeled_dom_count": live_labeled, "marks": [], "mark_count": 0},
                    verified=True,
                    source_role="read_only",
                )

            png_bytes = page.screenshot(type="png", timeout=3000)
            vg = query_visual_grounding(
                self.inference,
                png_bytes,
                regions_list,
                objective,
                labeled_count=None if params.get("force_som") else live_labeled,
            )
            marks = list(vg.get("marks") or [])
            if vg.get("source") == "mai-ui-2b" and vg.get("bbox") and vg.get("center"):
                marks = [{
                    "index": 1,
                    "id": "mai-1",
                    "role": "visual_target",
                    "name": objective[:64] or "MAI-UI target",
                    "bbox": vg["bbox"],
                    "center": vg["center"],
                }]
            self._last_som_marks = marks
            rec_idx = 1 if vg.get("source") == "mai-ui-2b" and marks else vg.get("index")
            rec_reason = str(vg.get("reason") or "")
            legend = format_som_legend(marks)
            header = f"Visual Grounding ({vg.get('source', 'som')}, {len(marks)} regions) on {page.url}:"
            if rec_idx:
                header += f"\nRecommended Mark: [{rec_idx}]" + (f" ({rec_reason})" if rec_reason else "")
            return ToolResult(
                success=True,
                output=f"{header}\n{legend or '(No visible interactive regions found.)'}",
                data={
                    "url": page.url,
                    "source": vg.get("source", "som"),
                    "marks": marks,
                    "mark_count": len(marks),
                    "center": vg.get("center"),
                    "bbox": vg.get("bbox"),
                    "recommended_index": rec_idx,
                    "recommended_reason": rec_reason,
                    "temporary_in_memory": True,
                },
                verified=bool(marks),
                source_role="read_only",
            )

        try:
            return self._run_pw(_do, timeout=10.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Browser Set-of-Mark inspection failed: {e}")

    def _som_click(self, params: dict[str, Any]) -> ToolResult:
        """Click a target selected by Set-of-Mark index #N with smooth visible cursor movement."""
        if not self.has_active_page():
            return ToolResult(success=False, error="No active browser page. Call 'navigate' first.")
        try:
            idx = int(params.get("som_index") or 0)
        except Exception:
            return ToolResult(success=False, error="Valid integer 'som_index' is required.")
        mark = next((m for m in self._last_som_marks if int(m.get("index", 0)) == idx), None)
        if not mark:
            return ToolResult(success=False, error=f"Set-of-Mark index [{idx}] not found; call som_inspect first.")

        if mark.get("id") and not str(mark["id"]).startswith(("grid-", "mai-")):
            el_params = dict(params)
            el_params["element_id"] = mark["id"]
            if mark.get("name") and not el_params.get("name"):
                el_params["name"] = mark["name"]
            res = self._click(el_params)
            if res.success:
                res.data["som_index"] = idx
                return res

        if self._using_agent_browser and self._ab_driver is not None:
            cx, cy = mark["center"]
            before_obs = self._last_obs or self._build_obs_from_ab(self._ab_driver.snapshot_interactive(max_items=32))
            self._ab_driver._run_cli(["mouse", "move", str(int(cx)), str(int(cy))], timeout=3.0)
            self._ab_driver._run_cli(["mouse", "down"], timeout=2.0)
            self._ab_driver._run_cli(["mouse", "up"], timeout=2.0)
            time.sleep(0.25)
            after_obs = self._build_obs_from_ab(self._ab_driver.snapshot_interactive(max_items=32))
            self._last_obs = after_obs
            diff = self._compute_observation_diff(before_obs, after_obs)
            return self._ab_format_result(
                after_obs,
                prev_obs=before_obs,
                diff_only=True,
                summary_line=f"Clicked visual target [{idx}] ({mark.get('name') or 'visual'}) @({cx},{cy})",
                verified=bool(diff["state_changed"]),
                extra_data={"som_index": idx, "state_changed": bool(diff["state_changed"]), "cursor_action": {"moved": True, "to": [cx, cy]}},
            )

        def _do_xy() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page.")
            before_obs = self._collect_structured_observation(page)
            cx, cy = mark["center"]
            cursor_meta = self._smooth_move_and_click(
                page,
                target_xy=(float(cx), float(cy)),
                label=str(mark.get("name") or mark.get("role") or f"SoM #{idx}"),
                click=True,
            )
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
                    "interaction_mode": cursor_meta.get("interaction_mode", "semantic_dom"),
                    "os_cursor_moved": bool(cursor_meta.get("os_cursor_moved")),
                    "os_cursor_verified": bool(cursor_meta.get("os_cursor_verified")),
                    "dom_pointer_moved": bool(cursor_meta.get("dom_pointer_moved")),
                    "cursor_action": cursor_meta,
                    "added_lines": diff["added_lines"],
                    "interactive_elements": after_obs["interactive_elements"],
                    "media_state": after_obs.get("media_state") or {},
                    "evidence_level": "app_state_achieved" if state_changed else "input_issued",
                    "injection_flags": flags,
                },
                verified=state_changed,
            )

        try:
            return self._run_pw(_do_xy, timeout=10.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Browser SoM click failed: {e}")

    def _close_browser_on_worker(self) -> None:
        if self._using_cdp:
            # Disconnect CDP client cleanly WITHOUT closing the user's open Chrome/Edge session
            self._page = None
            self._context = None
            self._cdp_browser = None
            self._using_cdp = False
            lifecycle_manager.unregister_external_service("browser")
            if self._playwright is not None:
                try:
                    self._playwright.stop()
                except Exception:
                    pass
                self._playwright = None
            # Only stop the Playwright node driver PID itself if ARIA launched it; NEVER stop browser PIDs in CDP mode
            if self._pw_driver_pid:
                lifecycle_manager.stop_process(self._pw_driver_pid, wait_s=1.0, respect_lease=False)
                self._owned_pids.discard(self._pw_driver_pid)
                self._pw_driver_pid = 0
            self._owned_pids.clear()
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
            for pid in list(self._owned_pids):
                try:
                    lifecycle_manager.stop_process(pid, wait_s=1.2, respect_lease=False)
                except Exception:
                    pass
            self._owned_pids.clear()
            self._pw_driver_pid = 0
        self._current_headless = None
        self._current_channel = ""
        self._last_obs = None
        self._dead_targets_by_url = {}

    def _close_browser(self, params: dict[str, Any] | None = None) -> ToolResult:
        if self._using_agent_browser and self._ab_driver is not None:
            try:
                self._ab_driver.close()
            except Exception:
                pass
            self._using_agent_browser = False
        has_pw_handles = any(
            getattr(self, attr, None) is not None
            for attr in ("_page", "_context", "_cdp_browser", "_playwright")
        )
        try:
            if has_pw_handles and self._pw_thread is not None and self._pw_thread.is_alive():
                self._run_pw(self._close_browser_on_worker, timeout=3.0)
            else:
                self._close_browser_on_worker()
        except Exception:
            self._close_browser_on_worker()
        self._last_obs = None
        self._dead_targets_by_url = {}
        self._current_channel = ""
        self._current_headless = None
        return ToolResult(success=True, output="Browser context closed cleanly.", verified=True)

    def shutdown_all_browsers(self) -> dict[str, Any]:
        """Close ARIA-owned agent-browser & Playwright sessions cleanly without touching external browsers."""
        ab_closed = False
        try:
            drv = self._ab_driver
            if drv is not None and drv.is_available() and (self._using_agent_browser or getattr(drv, "_session_active", False)):
                ab_closed = bool(drv.close() if drv.session_owner == "external_cdp" else drv.close_all())
        except Exception:
            pass
        self._using_agent_browser = False
        has_pw_handles = any(
            getattr(self, attr, None) is not None
            for attr in ("_page", "_context", "_cdp_browser", "_playwright")
        )
        if has_pw_handles:
            try:
                if self._pw_thread is not None and self._pw_thread.is_alive():
                    self._run_pw(self._close_browser_on_worker, timeout=2.0)
                else:
                    self._close_browser_on_worker()
            except Exception:
                self._close_browser_on_worker()
        else:
            self._close_browser_on_worker()
        q = self._pw_queue
        t = self._pw_thread
        if q is not None:
            try:
                q.put(None)
            except Exception:
                pass
            self._pw_queue = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=1.2)
            except Exception:
                pass
            self._pw_thread = None
        return {"agent_browser_closed": ab_closed, "playwright_stopped": True}

    def _animate_virtual_cursor_ab(
        self,
        drv: Any,
        x: float,
        y: float,
        *,
        label: str = "",
        bbox: list[int] | list[float] | None = None,
        pulse: bool = True,
    ) -> bool:
        """Render ARIA's own minimal frosted virtual SVG cursor & ripple inside managed browser (zero OS mouse move)."""
        try:
            from tools.aria_overlay import build_move_and_pulse_js
            res = drv.eval_fast(build_move_and_pulse_js(x, y, label=label, bbox=bbox, pulse=pulse), timeout=1.6)
            return bool(res.get("success"))
        except Exception:
            return False

    @staticmethod
    def _smart_select_option(loc: Any, value: str) -> tuple[dict[str, str], bool]:
        """Select <select> option by value, label, or case-insensitive substring fallback."""
        val = str(value or "").strip()
        try:
            loc.select_option(value=val, timeout=2500)
        except Exception:
            try:
                loc.select_option(label=val, timeout=2500)
            except Exception:
                # Case-insensitive value/label match inside the select element
                resolved_val = loc.evaluate(
                    """(el, q) => {
                        if (!el || el.tagName.toLowerCase() !== 'select') return null;
                        const ql = String(q || '').trim().toLowerCase();
                        for (const o of Array.from(el.options || [])) {
                            if ((o.value || '').trim().toLowerCase() === ql || (o.text || '').trim().toLowerCase() === ql) return o.value;
                        }
                        for (const o of Array.from(el.options || [])) {
                            if ((o.text || '').trim().toLowerCase().includes(ql) || (o.value || '').trim().toLowerCase().includes(ql)) return o.value;
                        }
                        return null;
                    }""",
                    val,
                )
                if resolved_val is None:
                    return {"v": "", "t": ""}, False
                loc.select_option(value=str(resolved_val), timeout=2500)
        sel_info = loc.evaluate("el => ({v: el.value || '', t: (el.options && el.selectedIndex >= 0) ? (el.options[el.selectedIndex].text || '') : ''})")
        sv = str((sel_info or {}).get("v") or "")
        st = str((sel_info or {}).get("t") or "")
        ql = val.lower()
        matched = (ql == sv.lower() or ql == st.lower() or ql in sv.lower() or ql in st.lower())
        return {"v": sv, "t": st}, matched

    def _batch_form(self, params: dict[str, Any]) -> ToolResult:
        """Execute multiple safe non-navigating form operations (fill/select_option/check/uncheck) in ONE turn."""
        raw_steps = params.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return ToolResult(success=False, error="Parameter 'steps' must be a non-empty list of safe form actions.")
        if self._page is None:
            return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
        allowed_batch_actions = {"fill", "fill_ref", "select_option", "check", "uncheck"}
        capped_steps = raw_steps[:8]

        def _do() -> ToolResult:
            page = self._page
            if page is None or page.is_closed():
                return ToolResult(success=False, error="No active Playwright page. Call 'navigate' first.")
            before_obs = self._last_obs or self._collect_structured_observation(page)
            results: list[dict[str, Any]] = []
            stopped_err = ""
            for idx, item in enumerate(capped_steps, 1):
                if not isinstance(item, dict):
                    stopped_err = f"Step {idx} is not an object."
                    break
                act = str(item.get("action") or "").lower().strip()
                if act not in allowed_batch_actions:
                    stopped_err = f"Batch rejected unsafe action '{act}' at step {idx}. Allowed: fill, select_option, check, uncheck."
                    break
                step_p = dict(item)
                if not step_p.get("element_id") and step_p.get("ref"):
                    step_p["element_id"] = step_p["ref"]
                if step_p.get("press_enter") or step_p.get("submit"):
                    stopped_err = f"Batch forbids press_enter/submit at step {idx}; click submit in its own step."
                    break
                loc, err, _ = self._resolve_locator_safe(page, step_p, consequential=False)
                if loc is None:
                    stopped_err = f"Batch step {idx} ({act}) target missing: {err}"
                    break
                val = str(step_p.get("value") if step_p.get("value") is not None else "")
                if act in ("fill", "fill_ref"):
                    tag_nm = str(loc.evaluate("el => el.tagName.toLowerCase()") or "")
                    if tag_nm == "select":
                        sel_i, ok_s = self._smart_select_option(loc, val)
                        if not ok_s:
                            stopped_err = f"Batch step {idx} select '{val}' did not match options on {step_p.get('element_id')}."
                            break
                        results.append({"step": idx, "action": "select_option", "ref": step_p.get("element_id", ""), "value": sel_i.get("t") or sel_i.get("v"), "ok": True})
                    else:
                        try:
                            loc.scroll_into_view_if_needed(timeout=1200)
                        except Exception:
                            pass
                        loc.fill(val, timeout=3000)
                        actual = loc.input_value(timeout=1200) if tag_nm in ("input", "textarea") else (loc.inner_text(timeout=1200) or "").strip()
                        ok_f = (actual == val)
                        results.append({"step": idx, "action": "fill", "ref": step_p.get("element_id", ""), "ok": ok_f})
                        if not ok_f:
                            stopped_err = f"Batch step {idx} fill readback mismatch: expected {val!r}, got {actual!r}"
                            break
                elif act == "select_option":
                    sel_i, ok_s = self._smart_select_option(loc, val)
                    results.append({"step": idx, "action": "select_option", "ref": step_p.get("element_id", ""), "value": sel_i.get("t") or sel_i.get("v"), "ok": ok_s})
                    if not ok_s:
                        stopped_err = f"Batch step {idx} select_option '{val}' did not match any option."
                        break
                elif act == "check":
                    loc.check(timeout=2500)
                    results.append({"step": idx, "action": "check", "ref": step_p.get("element_id", ""), "ok": True})
                elif act == "uncheck":
                    loc.uncheck(timeout=2500)
                    results.append({"step": idx, "action": "uncheck", "ref": step_p.get("element_id", ""), "ok": True})

            self._wait_dom_settle(self._page or page, max_ms=160)
            after_obs = self._collect_structured_observation(self._page or page)
            self._last_obs = after_obs
            diff = self._compute_observation_diff(before_obs, after_obs)
            wrapped, _ = self._format_observation_text(after_obs, prev_obs=before_obs, diff_only=True)
            all_ok = (not stopped_err) and len(results) == len(capped_steps)
            summary = f"Batch completed {len(results)}/{len(capped_steps)} form actions." if all_ok else f"Batch stopped after {len(results)}/{len(capped_steps)}: {stopped_err}"
            return ToolResult(
                success=all_ok,
                output=f"{summary}\n\n{wrapped}",
                error="" if all_ok else stopped_err,
                data={
                    "url": after_obs["url"],
                    "origin": after_obs["origin"],
                    "title": after_obs["title"],
                    "batch_results": results,
                    "state_changed": bool(diff.get("state_changed") or results),
                    "interactive_elements": after_obs["interactive_elements"],
                    "evidence_level": "input_accepted" if results else "no_op",
                },
                verified=all_ok,
            )

        try:
            return self._run_pw(_do, timeout=14.0)
        except Exception as e:
            return ToolResult(success=False, error=f"Browser batch failed: {e}")

    def show_in_page_permission(self, req_id: str, title: str, message: str, risk_level: str = "medium") -> bool:
        """Show minimal frosted approval card right inside the active managed browser window (Playwright direct, 0 CLI spawns)."""
        if self._using_agent_browser and self._ab_driver is not None:
            if self._current_headless is True:
                return False
            try:
                from tools.aria_overlay import build_show_permission_js
                res = self._ab_driver.eval_fast(build_show_permission_js(req_id, title, message, risk_level), timeout=2.0)
                return bool(res.get("success"))
            except Exception:
                return False
        if self._page is None or self._current_headless is True:
            return False
        try:
            from tools.aria_overlay import build_show_permission_js
            js = build_show_permission_js(req_id, title, message, risk_level)
            return bool(self._run_pw(lambda: self._page.evaluate(js) if self._page and not self._page.is_closed() else False, timeout=2.5))
        except Exception:
            return False

    def poll_in_page_permission(self, req_id: str) -> dict[str, Any]:
        # Fast instant push result (set by context.expose_function 'ariaOverlayPush')
        pushed = self._perm_push_responses.pop(str(req_id), None)
        if pushed is not None:
            return pushed
        if self._control_push_action == "stop":
            self._control_push_action = ""
            return {"resolved": True, "approved": False, "control": "stop"}
        if self._using_agent_browser and self._ab_driver is not None:
            try:
                from tools.aria_overlay import build_poll_permission_js
                res = self._ab_driver.eval_fast(build_poll_permission_js(req_id), timeout=1.5)
                data = res.get("data")
                return data if isinstance(data, dict) else {"resolved": False}
            except Exception:
                return {"resolved": False}
        if self._page is None:
            return {"resolved": False}
        try:
            import json as _json
            from tools.aria_overlay import build_poll_permission_js
            js = build_poll_permission_js(req_id)

            def _pump_and_check() -> dict[str, Any]:
                if self._page is None or self._page.is_closed():
                    return {"resolved": False}
                # Brief pump delivers pending expose_function push events cleanly inside sync_playwright
                self._page.wait_for_timeout(120)
                pushed_inner = self._perm_push_responses.pop(str(req_id), None)
                if pushed_inner is not None:
                    return pushed_inner
                if self._control_push_action == "stop":
                    self._control_push_action = ""
                    return {"resolved": True, "approved": False, "control": "stop"}
                raw = self._page.evaluate(js)
                if isinstance(raw, str):
                    return _json.loads(raw)
                return raw if isinstance(raw, dict) else {"resolved": False}

            return self._run_pw(_pump_and_check, timeout=1.8)
        except Exception:
            return {"resolved": False}

    def dismiss_in_page_permission(self, req_id: str = "") -> None:
        self._perm_push_responses.pop(str(req_id), None)
        if self._using_agent_browser and self._ab_driver is not None:
            try:
                from tools.aria_overlay import build_dismiss_permission_js
                self._ab_driver.eval_fast(build_dismiss_permission_js(req_id), timeout=1.5)
            except Exception:
                pass
            return
        if self._page is None:
            return
        try:
            from tools.aria_overlay import build_dismiss_permission_js
            js = build_dismiss_permission_js(req_id)
            self._run_pw(lambda: self._page.evaluate(js) if self._page and not self._page.is_closed() else None, timeout=1.8)
        except Exception:
            pass

    def has_live_element_ref(self, ref: str) -> bool | None:
        """Return True if ref exists live in page DOM, False if definitely stale, None if unknown."""
        norm = str(ref or "").strip().strip("[]").lstrip("@")
        if not norm:
            return False
        if self._using_agent_browser and self._ab_driver is not None:
            try:
                ok, out, _, _ = self._ab_driver._run_cli(["snapshot", "-i", "-u"], timeout=3.5)
                if not ok or not out:
                    return None
                return bool(re.search(rf"(?:\[ref={re.escape(norm)}\]|@{re.escape(norm)}\b|\[{re.escape(norm)}\])", out))
            except Exception:
                return None
        if self._page is None:
            return None
        try:
            return bool(
                self._run_pw(
                    lambda: self._page.locator(f'[data-aria-id="{norm}"]').count() > 0 if self._page and not self._page.is_closed() else False,
                    timeout=1.5,
                )
            )
        except Exception:
            return None

    def __del__(self) -> None:
        try:
            if self._pw_queue is not None:
                self._close_browser()
                self._pw_queue.put(None)
        except Exception:
            pass

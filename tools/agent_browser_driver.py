"""
ARIA — Native Rust Browser Driver (`agent-browser` Adapter)
Wraps Vercel Labs' `agent-browser` CLI/daemon as ARIA's primary high-speed browser
backend when available on PATH, enforcing offline/quiet flags, compact @eN snapshots,
visible `highlight` before actions, synchronous <100ms DOM media evals, and clean shutdown.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.parse
import weakref
from pathlib import Path
from typing import Any

from core.lifecycle import lifecycle_manager

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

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


def resolve_browser_executable(channel: str) -> str:
    """Resolve installed Chrome/Edge Windows executable path for `--executable-path`."""
    ch = str(channel or "").strip().lower()
    if os.name != "nt" or ch not in ("chrome", "msedge", "edge"):
        return ""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_app = os.environ.get("LOCALAPPDATA", "")
    if ch == "chrome":
        candidates = [
            Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pfx86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe" if local_app else None,
        ]
    else:
        candidates = [
            Path(pfx86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ]
    for c in candidates:
        if c and c.is_file():
            return str(c)
    return ""


def find_agent_browser_binary() -> str | None:
    """Locate `agent-browser` executable, preferring native .exe over .cmd shims on Windows."""
    def _prefer_native(found_path: str) -> str:
        p = Path(found_path)
        if os.name == "nt" and p.suffix.lower() in (".cmd", ".bat"):
            for native in (
                p.parent / "node_modules" / "agent-browser" / "bin" / "agent-browser-win32-x64.exe",
                p.parent / "node_modules" / "agent-browser" / "bin" / "agent-browser-win32-arm64.exe",
                p.parent / "node_modules" / "agent-browser" / "node_modules" / "@agent-browser" / "cli-win32-x64-msvc" / "bin" / "agent-browser-win32-x64.exe",
            ):
                try:
                    if native.is_file():
                        return str(native)
                except OSError:
                    pass
        return str(p)

    for name in ("agent-browser", "agent-browser.exe", "agent-browser.cmd"):
        found = shutil.which(name)
        if found:
            return _prefer_native(found)
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" / "agent-browser" / "bin" / "agent-browser-win32-x64.exe",
            Path(os.environ.get("APPDATA", "")) / "npm" / "agent-browser.cmd",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "agent-browser.exe",
            Path.home() / ".cargo" / "bin" / "agent-browser.exe",
        ]
        for cand in candidates:
            try:
                if cand.is_file():
                    return _prefer_native(str(cand))
            except OSError:
                pass
    return None


def classify_semantic_control(role: str, tag: str, name: str, href_path: str = "", card_hint: str = "") -> str:
    """Classify a control across arbitrary web platforms without site-specific hardcoding."""
    r = (role or "").strip().lower()
    t = (tag or "").strip().lower()
    nm = (name or "").strip()
    nm_l = nm.lower()
    hp = (href_path or "").strip()
    hp_l = hp.lower()
    clean_path = hp_l.split("?", 1)[0].split("#", 1)[0].rstrip("/")

    if r in ("button", "switch", "checkbox", "radio", "menuitem"):
        return "button"
    if r == "option":
        return "option"
    if r == "searchbox" or ("search" in r and t in ("input", "textarea")):
        return "searchbox"
    if t == "select" or r == "combobox":
        if "search" in nm_l:
            return "searchbox"
        return "combobox"
    if r == "textbox" or (r in ("", "control") and t in ("input", "textarea")):
        if "search" in nm_l:
            return "searchbox"
        return "textbox"
    if t in ("video", "audio"):
        return "media_player"
    if t == "canvas":
        return "canvas"

    tab_seg = bool(
        re.search(
            r"/(?:videos|streams|live|shorts|reels|posts|playlists|episodes|tracks|articles|music|news|releases|podcasts)$",
            clean_path,
        )
        and not re.search(r"[?&](?:v|id|video|track|item)=", hp_l)
    )
    tab_lbl = bool(
        re.fullmatch(
            r"(?:videos|live|streams|shorts|reels|posts|playlists|episodes|tracks|articles|news|music|all|featured)",
            nm_l,
        )
    )
    if r == "tab" or (tab_seg and not r == "button") or (tab_lbl and tab_seg):
        return "section_tab"

    if r == "link" or t == "a" or bool(hp):
        has_item_query = bool(re.search(r"[?&](?:v|id|video|track|episode|story|item|post)=", hp_l))
        is_profile = bool(
            re.fullmatch(
                r"(?:/@[^/?#]+(?:/(?:featured|home|about))?|/(?:channel|channels|c|user|users|profile|profiles|author|authors|creator|creators|artist|artists)/[^/?#]+(?:/(?:featured|home|about))?)",
                clean_path,
            )
        )
        if is_profile and not has_item_query:
            return "channel_link"
        is_item = bool(
            re.search(
                r"(?:^|/)(?:watch|video|videos|v|shorts|live|stream|track|song|album|episode|podcast|play|article|story|post|news)\b",
                hp_l,
            )
            or re.search(r"#(?:watch|play)", hp_l)
            or has_item_query
        )
        if is_item and not is_profile:
            return "playable_item_link"
        if hp and len(nm) >= 10 and re.search(r"\b\d+:\d{2}\b|\b\d+\s*(?:views?|watching|ago)\b|\blive\b", f"{card_hint} {nm}", re.I):
            return "playable_item_link"
        if re.match(r"^@[a-z0-9_.\-]{2,}", nm_l):
            return "channel_link"
        return "link"

    if r in ("button", "switch", "checkbox", "radio", "menuitem", "option") or t in ("button", "summary"):
        return "button"
    return "interactive_control"


_SNAPSHOT_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?P<role>[A-Za-z0-9_-]+)(?:\s+(?:\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)'))?(?P<tail>.*)$"
)
_AT_REF_LINE_RE = re.compile(r"^\s*(?:[-*+~]\s*)?\[?@(e\d+)\]?\s+([A-Za-z0-9_-]+)\s*(.*)$")

_CHROME_BOILERPLATE_LABELS: frozenset[str] = frozenset({
    "skip navigation", "guide", "navigation menu", "sign in", "log in", "login",
    "create account", "register", "home", "shorts", "subscriptions", "library",
    "history", "you", "your videos", "watch later", "liked videos", "trending",
    "settings", "help", "send feedback", "about", "press", "copyright",
    "contact us", "creators", "advertise", "developers", "terms", "privacy",
    "policy & safety", "test new features", "search with your voice",
    "youtube home", "back to top", "skip to content", "cookie preferences",
})


class AgentBrowserDriver:
    """Thread-safe subprocess wrapper around Vercel Labs' `agent-browser` CLI/daemon."""

    def __init__(
        self,
        *,
        session: str = "aria",
        profile_dir: Path | str | None = None,
        cdp_enabled: bool = False,
        cdp_url: str = "",
        browser_channel: str = "",
        binary: str | None = None,
    ) -> None:
        self._session = re.sub(r"[^A-Za-z0-9_-]", "", session or "aria") or "aria"
        self._profile_dir = str(profile_dir) if profile_dir else ""
        self._cdp_enabled = bool(cdp_enabled)
        self._cdp_url = sanitize_loopback_cdp_url(cdp_url)
        self._browser_channel = str(browser_channel or "").strip().lower()
        self._executable_path = resolve_browser_executable(self._browser_channel)
        self._explicit_binary = binary
        self._binary_cache: str | None = binary
        self._session_active = False
        self._current_url = ""
        self._health_cache: dict[str, Any] | None = None
        env = dict(os.environ)
        env["AGENT_BROWSER_NO_VERSION_CHECK"] = "1"
        env["AGENT_BROWSER_IDLE_TIMEOUT_MS"] = "300000"
        env["OLLAMA_NO_CLOUD"] = "1"
        env["AGENT_BROWSER_DEFAULT_TIMEOUT"] = "4500"
        self._env_cache: dict[str, str] = env
        try:
            self_ref = weakref.ref(self)
            lifecycle_manager.register_shutdown_hook(
                f"agent_browser_drv:{self._session}:{id(self)}",
                lambda r=self_ref: (r().close_all() if (r() is not None and getattr(r(), "_session_active", False)) else False),
                priority=19,
                idle_reclaim=True,
            )
        except Exception:
            pass

    @property
    def session_owner(self) -> str:
        """Explicit session ownership: external CDP attachment vs ARIA-managed isolated browser."""
        return "external_cdp" if self._cdp_enabled else "aria_managed"

    def configure_session(
        self,
        *,
        browser_channel: str | None = None,
        cdp_enabled: bool | None = None,
        cdp_url: str | None = None,
    ) -> bool:
        """Update requested channel or CDP target; returns True if an active session restart is needed."""
        changed = False
        if browser_channel is not None:
            ch = str(browser_channel or "").strip().lower()
            if ch and ch != self._browser_channel:
                self._browser_channel = ch
                self._executable_path = resolve_browser_executable(ch)
                changed = True
        if cdp_enabled is not None and bool(cdp_enabled) != self._cdp_enabled:
            self._cdp_enabled = bool(cdp_enabled)
            changed = True
        if cdp_url is not None:
            safe_cdp = sanitize_loopback_cdp_url(cdp_url)
            if safe_cdp != self._cdp_url:
                self._cdp_url = safe_cdp
                if self._cdp_enabled:
                    changed = True
        return changed

    @property
    def binary(self) -> str | None:
        if self._explicit_binary is not None:
            return self._explicit_binary or None
        if self._binary_cache is None:
            self._binary_cache = find_agent_browser_binary() or ""
        return self._binary_cache or None

    def is_available(self) -> bool:
        return bool(self.binary)

    def _build_env(self) -> dict[str, str]:
        return self._env_cache

    def _build_cmd(
        self,
        args: list[str],
        *,
        headed: bool = False,
        include_session_flags: bool = True,
        json_output: bool = False,
    ) -> list[str]:
        exe = self.binary or "agent-browser"
        cmd = [exe]
        if include_session_flags:
            cmd.extend(["--session", self._session])
            if headed:
                cmd.append("--headed")
            if self._cdp_enabled:
                if self._cdp_url:
                    cmd.extend(["--cdp", self._cdp_url, "--pin-tab"])
                else:
                    cmd.append("--auto-connect")
            else:
                if self._profile_dir:
                    cmd.extend(["--profile", self._profile_dir])
                if self._executable_path:
                    cmd.extend(["--executable-path", self._executable_path])
        if json_output:
            cmd.append("--json")
        cmd.extend(str(a) for a in args)
        return cmd

    def _run_cli(
        self,
        args: list[str],
        *,
        headed: bool = False,
        include_session_flags: bool = True,
        json_output: bool = False,
        timeout: float = 12.0,
    ) -> tuple[bool, str, dict[str, Any] | None, str]:
        if not self.binary:
            return False, "", None, "agent-browser binary not found on PATH."
        cmd = self._build_cmd(
            args,
            headed=headed,
            include_session_flags=include_session_flags,
            json_output=json_output,
        )
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                env=self._build_env(),
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
                shell=False,
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            parsed: dict[str, Any] | None = None
            if json_output and out:
                try:
                    val = json.loads(out)
                    if isinstance(val, dict):
                        parsed = val
                    elif isinstance(val, list):
                        parsed = {"items": val}
                except Exception:
                    parsed = None
            if proc.returncode != 0:
                return False, out, parsed, err or out or f"agent-browser exited with code {proc.returncode}"
            return True, out, parsed, ""
        except subprocess.TimeoutExpired:
            return False, "", None, f"agent-browser command timed out after {timeout:.1f}s ({args[0] if args else ''})."
        except Exception as exc:
            return False, "", None, f"agent-browser execution failed: {exc}"

    def check_health(self, force_refresh: bool = False) -> dict[str, Any]:
        if self._health_cache is not None and not force_refresh:
            return dict(self._health_cache)
        exe = self.binary
        if not exe:
            res = {
                "installed": False,
                "healthy": False,
                "binary": "",
                "version": "",
                "doctor_summary": "Not installed (Playwright fallback active)",
                "auto_connect": self._cdp_enabled,
                "install_cmd": "npm install -g agent-browser && agent-browser install",
            }
            self._health_cache = dict(res)
            return res
        ok_v, out_v, _, _ = self._run_cli(["--version"], include_session_flags=False, timeout=3.0)
        ok_d, out_d, _, err_d = self._run_cli(["doctor"], include_session_flags=False, timeout=5.0)
        res = {
            "installed": True,
            "healthy": bool(ok_v or ok_d),
            "binary": exe,
            "version": (out_v.splitlines()[0] if out_v else "").strip()[:64],
            "doctor_summary": ((out_d or err_d or "Ready").replace("\n", " | "))[:180],
            "auto_connect": self._cdp_enabled,
            "install_cmd": "npm install -g agent-browser && agent-browser install",
        }
        self._health_cache = dict(res)
        return res

    # ── Atomic & Compound Browser Actions ─────────────────────────────────────

    def open(self, url: str, *, headed: bool = True) -> dict[str, Any]:
        target = str(url or "").strip()
        if target and not target.startswith(("http://", "https://", "file://")):
            target = "https://" + target
        ok, out, _, err = self._run_cli(["open", target], headed=headed, timeout=7.5)
        if not ok:
            # If slow subresources kept `load` open past 4.5s, check if DOM already landed on target
            err_low = str(err or "").lower()
            if "timed out" in err_low and "load" in err_low:
                cur_url = self.get_url(default="")
                if cur_url and (target.rstrip("/") in cur_url or urllib.parse.urlparse(cur_url).netloc == urllib.parse.urlparse(target).netloc):
                    self._session_active = True
                    self._current_url = cur_url
                    return {"success": True, "url": cur_url, "title": self.get_title(), "raw_output": out, "partial_load_timeout": True}
            return {"success": False, "error": err or f"Failed to open {target}", "url": target}
        self._session_active = True
        self._current_url = self.get_url(default=target)
        return {"success": True, "url": self._current_url, "title": self.get_title(), "raw_output": out}

    def get_url(self, default: str = "") -> str:
        ok, out, _, _ = self._run_cli(["get", "url"], timeout=4.0)
        if ok and out:
            first = out.splitlines()[0].strip()
            if first:
                self._current_url = first
                return first
        return self._current_url or default

    def get_title(self) -> str:
        ok, out, _, _ = self._run_cli(["get", "title"], timeout=4.0)
        return out.splitlines()[0].strip()[:120] if ok and out else ""

    def get_value(self, ref: str) -> tuple[bool, str]:
        norm = self.format_at_ref(ref)
        if not norm:
            return False, ""
        ok, out, parsed, _ = self._run_cli(["get", "value", norm], json_output=True, timeout=3.5)
        if not ok or not isinstance(parsed, dict):
            return False, ""
        data = parsed.get("data")
        if isinstance(data, dict) and "value" in data:
            return True, str(data.get("value") or "")
        if isinstance(data, str):
            return True, data
        if "value" in parsed:
            return True, str(parsed.get("value") or "")
        return False, ""

    def get_window_geometry(self) -> dict[str, Any]:
        """Query browser viewport/window screen geometry & DPR for Win32 coordinate mapping."""
        res = self.eval_fast(
            "JSON.stringify({screenX:window.screenX,screenY:window.screenY,"
            "outerWidth:window.outerWidth,outerHeight:window.outerHeight,"
            "innerWidth:window.innerWidth,innerHeight:window.innerHeight,"
            "devicePixelRatio:window.devicePixelRatio||1,title:document.title||'',"
            "hasFocus:document.hasFocus()})",
            timeout=2.5,
        )
        return res.get("data") if (res.get("success") and isinstance(res.get("data"), dict)) else {}

    def mouse_move(
        self,
        x: int | float,
        y: int | float,
        *,
        steps: int = 8,
        human: bool = True,
        headed: bool = True,
    ) -> dict[str, Any]:
        args = ["mouse", "move", str(int(round(float(x)))), str(int(round(float(y))))]
        if steps and int(steps) > 1:
            args.extend(["--steps", str(max(2, min(20, int(steps))))])
        if human:
            args.append("--human")
        ok, out, _, err = self._run_cli(args, headed=headed, timeout=6.0)
        return {"success": ok, "x": int(round(float(x))), "y": int(round(float(y))), "output": out, "error": err}

    def hover(self, ref: str, *, headed: bool = True, highlight_first: bool = True) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "error": f"Invalid element ref '{ref}'."}
        highlighted = self.highlight(norm, headed=headed) if highlight_first else False
        ok, out, _, err = self._run_cli(["hover", norm], headed=headed, timeout=6.0)
        if ok:
            self._session_active = True
        return {"success": ok, "ref": norm.lstrip("@"), "agent_ref": norm, "highlighted": highlighted, "output": out, "error": err}

    def drag(self, src_ref: str, dst_ref: str, *, human: bool = True, headed: bool = True) -> dict[str, Any]:
        s_norm = self.format_at_ref(src_ref)
        d_norm = self.format_at_ref(dst_ref)
        if not s_norm or not d_norm:
            return {"success": False, "error": f"Invalid drag refs: '{src_ref}' -> '{dst_ref}'."}
        args = ["drag", s_norm, d_norm]
        if human:
            args.append("--human")
        ok, out, _, err = self._run_cli(args, headed=headed, timeout=8.0)
        if ok:
            self._session_active = True
        return {"success": ok, "source_ref": s_norm.lstrip("@"), "target_ref": d_norm.lstrip("@"), "output": out, "error": err}

    def select_option(self, ref: str, value: str, *, by: str = "", headed: bool = True) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "error": f"Invalid element ref '{ref}'."}
        args = ["select", norm]
        if by in ("value", "label"):
            args.extend(["--by", by])
        args.extend(["--", str(value)])
        ok, out, _, err = self._run_cli(args, headed=headed, timeout=6.0)
        if not ok and by != "label":
            ok2, out2, _, err2 = self._run_cli(["select", norm, "--by", "label", "--", str(value)], headed=headed, timeout=6.0)
            if ok2:
                ok, out, err = ok2, out2, err2
        if not ok and by != "value":
            ok3, out3, _, err3 = self._run_cli(["select", norm, "--by", "value", "--", str(value)], headed=headed, timeout=6.0)
            if ok3:
                ok, out, err = ok3, out3, err3
        if ok:
            self._session_active = True
        return {"success": ok, "ref": norm.lstrip("@"), "agent_ref": norm, "value": str(value), "output": out, "error": err}

    def highlight(self, ref: str, *, headed: bool = True) -> bool:
        norm = self.format_at_ref(ref)
        if not norm:
            return False
        ok, _, _, _ = self._run_cli(["highlight", norm], headed=headed, timeout=3.0)
        return ok

    def click(
        self,
        ref: str,
        *,
        headed: bool = True,
        highlight_first: bool = True,
        human: bool = False,
    ) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "error": f"Invalid element ref '{ref}'."}
        highlighted = self.highlight(norm, headed=headed) if highlight_first else False
        args = ["click", norm]
        if human:
            args.append("--human")
        ok, out, _, err = self._run_cli(args, headed=headed, timeout=8.0)
        if ok:
            self._session_active = True
        return {
            "success": ok,
            "ref": norm.lstrip("@"),
            "agent_ref": norm,
            "highlighted": highlighted,
            "human_click": human,
            "output": out,
            "error": err,
        }

    def fill(self, ref: str, value: str, *, press_enter: bool = False, headed: bool = True, highlight_first: bool = True) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "error": f"Invalid element ref '{ref}'."}
        highlighted = self.highlight(norm, headed=headed) if highlight_first else False
        ok1, out1, _, err1 = self._run_cli(["fill", norm, str(value)], headed=headed, timeout=7.0)
        if not ok1:
            return {"success": False, "ref": norm.lstrip("@"), "agent_ref": norm, "highlighted": highlighted, "error": err1}
        self._session_active = True
        read_ok, read_val = self.get_value(norm)
        verified_val = bool(read_ok and (str(value) == read_val or str(value).strip() in read_val))
        ok, out, err = ok1, out1, err1
        if press_enter:
            ok2, out2, _, err2 = self._run_cli(["press", "Enter"], headed=headed, timeout=5.0)
            ok = ok2
            out = f"{out1}\n{out2}".strip()
            err = err2
        return {
            "success": ok,
            "ref": norm.lstrip("@"),
            "agent_ref": norm,
            "highlighted": highlighted,
            "submitted": bool(ok and press_enter),
            "verified_value": verified_val if read_ok else None,
            "readback_value": read_val if read_ok else "",
            "output": out,
            "error": err,
        }

    def type_text(self, ref: str, text: str, *, headed: bool = True, highlight_first: bool = True) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "error": f"Invalid element ref '{ref}'."}
        highlighted = self.highlight(norm, headed=headed) if highlight_first else False
        ok, out, _, err = self._run_cli(["type", norm, str(text)], headed=headed, timeout=8.0)
        read_ok, read_val = (self.get_value(norm) if ok else (False, ""))
        verified_val = bool(read_ok and (str(text) in read_val or str(text).strip() in read_val)) if read_ok else None
        if ok:
            self._session_active = True
        return {
            "success": ok,
            "ref": norm.lstrip("@"),
            "agent_ref": norm,
            "highlighted": highlighted,
            "verified_value": verified_val,
            "readback_value": read_val if read_ok else "",
            "output": out,
            "error": err,
        }

    def press_key(self, key: str, *, headed: bool = True) -> dict[str, Any]:
        k = str(key or "Enter").strip() or "Enter"
        ok, out, _, err = self._run_cli(["press", k], headed=headed, timeout=5.0)
        return {"success": ok, "key": k, "output": out, "error": err}

    def scroll(self, direction: str = "down", pixels: int = 520, *, headed: bool = True) -> dict[str, Any]:
        d = str(direction or "down").lower().strip()
        if d == "top":
            res = self.eval_fast("(() => { window.scrollTo(0, 0); return {y: window.scrollY}; })()")
            return {"success": bool(res.get("success")), "direction": d, "output": "scrolled top", "error": str(res.get("error") or "")}
        if d == "bottom":
            res = self.eval_fast("(() => { window.scrollTo(0, Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)); return {y: window.scrollY}; })()")
            return {"success": bool(res.get("success")), "direction": d, "output": "scrolled bottom", "error": str(res.get("error") or "")}
        if d not in ("up", "down", "left", "right"):
            d = "down"
        args = ["scroll", d, str(max(100, int(pixels or 520)))]
        ok, out, _, err = self._run_cli(args, headed=headed, timeout=5.0)
        return {"success": ok, "direction": d, "output": out, "error": err}

    def back(self, *, headed: bool = True) -> dict[str, Any]:
        ok, out, _, err = self._run_cli(["back"], headed=headed, timeout=8.0)
        return {"success": ok, "url": self.get_url(), "output": out, "error": err}

    def forward(self, *, headed: bool = True) -> dict[str, Any]:
        ok, out, _, err = self._run_cli(["forward"], headed=headed, timeout=8.0)
        return {"success": ok, "url": self.get_url(), "output": out, "error": err}

    @staticmethod
    def _unwrap_eval_payload(parsed: dict[str, Any] | None, out: str) -> dict[str, Any] | None:
        """Unwrap `agent-browser --json eval` outer `{success, data: {lifecycle, origin, result}}` envelope."""
        candidate: Any = parsed
        if candidate is None and out:
            try:
                candidate = json.loads(out)
            except Exception:
                m = re.search(r"\{[\s\S]*\}", out)
                if m:
                    try:
                        candidate = json.loads(m.group(0))
                    except Exception:
                        candidate = None
        if not isinstance(candidate, dict):
            return {"result": candidate} if candidate is not None else None
        if "success" in candidate and "data" in candidate:
            candidate = candidate.get("data")
        if isinstance(candidate, dict) and "result" in candidate and (
            "lifecycle" in candidate or "origin" in candidate or len(candidate) <= 4
        ):
            candidate = candidate.get("result")
        if isinstance(candidate, str):
            s = candidate.strip()
            if s.startswith(("{", "[")):
                try:
                    candidate = json.loads(s)
                except Exception:
                    return {"result": candidate}
            else:
                return {"result": candidate}
        if isinstance(candidate, dict):
            return candidate
        if candidate is not None:
            return {"result": candidate}
        return None

    def eval_fast(self, js_expr: str, *, timeout: float = 3.5) -> dict[str, Any]:
        """Execute synchronous DOM evaluation in <100ms (never uses waiting Playwright locators)."""
        ok, out, parsed, err = self._run_cli(["eval", js_expr], json_output=True, timeout=timeout)
        if not ok and isinstance(parsed, dict) and parsed.get("error"):
            err = str(parsed.get("error") or err)
        unwrapped = self._unwrap_eval_payload(parsed, out)
        return {"success": ok, "data": unwrapped, "raw": out, "error": err}

    def probe_media_fast(self) -> dict[str, Any]:
        """Single synchronous DOM media check over document + shadow hosts (< 100ms, never blocks)."""
        js = (
            "(() => {"
            "const isReady=m=>{if(!m)return false;const hasSrc=Boolean(m.currentSrc||m.src||m.srcObject||m.readyState>0||(isFinite(m.duration)&&m.duration>0)||m.currentTime>0||!m.paused);if(!hasSrc)return false;const isAudio=(m.tagName||'').toUpperCase()==='AUDIO';if(isAudio)return true;const r=m.getBoundingClientRect?m.getBoundingClientRect():null;if(r&&(r.width===0||r.height===0||(r.width<120&&r.height<80)))return false;if(m.closest&&m.closest('[class*=\"miniplayer\" i],ytd-miniplayer'))return false;return true;};"
            "const all=Array.from(document.querySelectorAll('video,audio')).filter(isReady);"
            "if(!all.length){const nodes=document.getElementsByTagName('*');"
            "for(let i=0;i<nodes.length&&all.length<4;i++){const sr=nodes[i].shadowRoot;"
            "if(sr){sr.querySelectorAll('video,audio').forEach(m=>{if(isReady(m))all.push(m);});}}}"
            "if(!all.length)return JSON.stringify({has_media:false,media_count:0,paused:true,current_time:0,currentTime:0,ad_showing:false,url:location.href});"
            "all.sort((a,b)=>((!b.paused&&!b.ended?1:0)-(!a.paused&&!a.ended?1:0)));"
            "const m=all[0];const ct=Number(m.currentTime||0);"
            "const ch=document.querySelector('#owner #channel-name a,#upload-info ytd-channel-name a,[data-channel-owner],ytd-channel-name #text');"
            "const h1=document.querySelector('h1.ytd-watch-metadata yt-formatted-string,h1[data-media-title],h1');"
            "const adEl=document.querySelector('.ad-showing,.ytp-ad-player-overlay,[data-ad-showing=\"true\"]');"
            "const skipBtn=document.querySelector('.ytp-skip-ad-button,.ytp-ad-skip-button,.ytp-ad-skip-button-modern,button[aria-label*=\"Skip\" i]');"
            "const adSkippable=Boolean(skipBtn&&skipBtn.getBoundingClientRect&&skipBtn.getBoundingClientRect().width>0);"
            "const msState=(navigator.mediaSession&&navigator.mediaSession.playbackState)?navigator.mediaSession.playbackState:'none';"
            "return JSON.stringify({has_media:true,media_count:all.length,tag:m.tagName.toLowerCase(),"
            "paused:Boolean(m.paused),ended:Boolean(m.ended),muted:Boolean(m.muted),"
            "current_time:ct,currentTime:ct,duration:isFinite(m.duration)?Number(m.duration):0,"
            "ready_state:Number(m.readyState||0),ad_showing:Boolean(adEl),ad_skippable:adSkippable,media_session_state:msState,"
            "channel_name:ch?(ch.textContent||'').trim():'',"
            "media_title:(h1&&h1.textContent?h1.textContent:document.title||'').trim(),url:location.href});"
            "})()"
        )
        res = self.eval_fast(js, timeout=3.0)
        if not res["success"] or not isinstance(res.get("data"), dict):
            return {"has_media": False, "playing_advancing": False, "error": res.get("error") or "eval failed"}
        return res["data"]

    def snapshot_interactive(self, *, max_items: int = 36) -> dict[str, Any]:
        """Run `agent-browser snapshot -i -u`, extract single-pass DOM/media state, and rank controls."""
        ok, out, _, err = self._run_cli(["snapshot", "-i", "-u"], timeout=6.0)
        if not ok:
            return {"success": False, "error": err or "snapshot failed", "elements": [], "url": self.get_url()}
        # Single lightweight DOM pass: URL, title, live media state, auth/dialogs, and href/bbox fallback
        meta_res = self.eval_fast(
            "(() => {"
            "const isReady=m=>{if(!m)return false;const hasSrc=Boolean(m.currentSrc||m.src||m.srcObject||m.readyState>0||(isFinite(m.duration)&&m.duration>0)||m.currentTime>0||!m.paused);if(!hasSrc)return false;const isAudio=(m.tagName||'').toUpperCase()==='AUDIO';if(isAudio)return true;const r=m.getBoundingClientRect?m.getBoundingClientRect():null;if(r&&(r.width===0||r.height===0||(r.width<120&&r.height<80)))return false;if(m.closest&&m.closest('[class*=\"miniplayer\" i],ytd-miniplayer'))return false;return true;};"
            "const rows=[]; const q=[document]; const seen=new Set([document]); const media=[];"
            "for(let i=0;i<q.length&&i<20;i++){const root=q[i]; if(!root||!root.querySelectorAll)continue;"
            "root.querySelectorAll('video,audio').forEach(m=>{if(isReady(m))media.push(m);});"
            "for(const n of root.querySelectorAll('*')){if(n.shadowRoot&&!seen.has(n.shadowRoot)){seen.add(n.shadowRoot);q.push(n.shadowRoot);}}}"
            "media.sort((a,b)=>((!b.paused&&!b.ended?1:0)-(!a.paused&&!a.ended?1:0)));"
            "const m=media[0]||null; const ct=m?Number(m.currentTime||0):0;"
            "const ch=document.querySelector('#owner #channel-name a,[data-channel-owner],ytd-channel-name #text');"
            "const h1=document.querySelector('h1.ytd-watch-metadata yt-formatted-string,h1[data-media-title],h1');"
            "const adEl=document.querySelector('.ad-showing,.ytp-ad-player-overlay,[data-ad-showing=\"true\"]');"
            "const dlgs=Array.from(document.querySelectorAll('[role=\"dialog\"],dialog[open],[aria-modal=\"true\"]')).filter(d=>{const r=d.getBoundingClientRect();return r.width>40&&r.height>40;}).slice(0,3);"
            "const hdrEl=document.querySelector('[data-chat-header],#chat-header,[id*=\"chat-header\" i],[role=\"main\"] header,[aria-label*=\"conversation\" i] h1,[aria-label*=\"conversation\" i] h2,header h1,header h2,main h1,main h2,main h3');"
            "const hdrTxt=hdrEl?(hdrEl.innerText||'').replace(/\\s+/g,' ').trim().slice(0,120):'';"
            "const msgNodes=Array.from(document.querySelectorAll('[role=\"log\"] [data-message],[role=\"log\"]>div,[role=\"log\"]>li,[data-message-item],.message-outgoing,.message-sent,.msg.outgoing,.sent-message,[data-outgoing=\"true\"],#messages>div,[id*=\"message-list\"]>div'))"
            ".filter(n=>{if(!n||!n.getBoundingClientRect)return false;const r=n.getBoundingClientRect();return r.width>2&&r.height>2;})"
            ".slice(-10).map(n=>({text:(n.innerText||'').replace(/\\s+/g,' ').trim().slice(0,240),"
            "outgoing:n.matches('.message-outgoing,.message-sent,.msg.outgoing,.sent-message,[data-outgoing=\"true\"]')||(n.getAttribute('data-sender')||'').toLowerCase()==='self',"
            "incoming:n.matches('.incoming,.msg.incoming,.message-incoming,[data-incoming=\"true\"]')||(Boolean(n.getAttribute('data-sender'))&&(n.getAttribute('data-sender')||'').toLowerCase()!=='self')}))"
            ".filter(m=>m.text);"
            "const compEl=document.querySelector('textarea,[role=\"textbox\"][contenteditable=\"true\"],[placeholder*=\"message\" i]');"
            "const compVal=compEl?String(compEl.value!==undefined?compEl.value:(compEl.innerText||'')).slice(0,300):'';"
            "const hasPass=Boolean(document.querySelector('input[type=\"password\"]'));"
            "const isVis=el=>{if(!el)return false;const r=el.getBoundingClientRect();if(r.width<4||r.height<4)return false;"
            "const st=window.getComputedStyle(el);if(st.display==='none'||st.visibility==='hidden'||parseFloat(st.opacity)<0.05)return false;"
            "if(el.closest('[aria-hidden=\"true\"],[hidden]'))return false;return true;};"
            "const vlines=[]; const seenTxt=new Set();"
            "const pushVis=el=>{if(vlines.length>=14||!isVis(el))return;const t=(el.innerText||el.textContent||'').replace(/\\s+/g,' ').trim().slice(0,120);"
            "if(t&&!seenTxt.has(t.toLowerCase())){seenTxt.add(t.toLowerCase());vlines.push(t);}};"
            "document.querySelectorAll('h1,h2,h3,[role=\"status\"],[role=\"alert\"],[aria-live],[id*=\"status\" i],[id*=\"result\" i],[id*=\"output\" i],[id*=\"log\" i],[data-status],[data-media-title],#video-title,ytd-video-meta-block,#metadata-line,p,pre').forEach(pushVis);"
            "if(vlines.length<4){document.querySelectorAll('div,span,li').forEach(el=>{if(vlines.length>=12)return;if(el.children.length>0)return;if(el.closest('nav,button,a,script,style'))return;pushVis(el);});}"
            "document.querySelectorAll('a[href],button,input,textarea,select,[role=\"button\"],[role=\"link\"],[role=\"menuitem\"],[role=\"searchbox\"],[role=\"combobox\"],[role=\"textbox\"],[role=\"tab\"],video,audio').forEach(el=>{"
            "if(rows.length>=220)return; if(!isVis(el))return; const r=el.getBoundingClientRect();"
            "const rawHref=el.getAttribute('href')||''; let hp='';"
            "try{if(rawHref&&!/^javascript:/i.test(rawHref)&&rawHref!=='#'){const u=new URL(el.href||rawHref,location.href);hp=(u.pathname||'/')+(u.search||'');}}catch(e){}"
            "let nm=(el.getAttribute('aria-label')||el.getAttribute('placeholder')||el.innerText||'').replace(/\\s+/g,' ').trim();"
            "if(!nm&&(el.tagName==='A'||el.getAttribute('role')==='link')){"
            "const card=el.closest('ytd-video-renderer,ytd-rich-item-renderer,ytd-compact-video-renderer,article,[role=\"listitem\"]');"
            "const hdr=card&&card.querySelector('h1,h2,h3,h4,#video-title,[id*=\"title\" i]');"
            "if(hdr)nm=(hdr.innerText||hdr.getAttribute('aria-label')||'').replace(/\\s+/g,' ').trim();}"
            "rows.push({tag:el.tagName.toLowerCase(),role:(el.getAttribute('role')||'').toLowerCase(),"
            "name:nm.slice(0,96),visible:true,"
            "value:(el.tagName==='SELECT'?(el.options[el.selectedIndex]?el.options[el.selectedIndex].text||'':el.value||''):(typeof el.value==='string'?el.value:'')).slice(0,64),"
            "options:(el.tagName==='SELECT'?Array.from(el.options||[]).slice(0,10).map(o=>(o.text||o.value||'').replace(/\\s+/g,' ').trim()).filter(Boolean):[]),"
            "href_path:hp.slice(0,110),in_dialog:Boolean(el.closest('[role=\"dialog\"],dialog[open],[aria-modal=\"true\"]')),"
            "in_viewport:(r.bottom>=0&&r.top<=(window.innerHeight||900)&&r.right>=0&&r.left<=(window.innerWidth||1440)),"
            "cx:Math.round(r.left+r.width/2),cy:Math.round(r.top+r.height/2),"
            "bbox:[Math.round(r.left),Math.round(r.top),Math.round(r.right),Math.round(r.bottom)]});});"
            "return JSON.stringify({url:location.href,title:document.title||'',rows:rows,visible_lines:vlines,"
            "dialogs:dlgs.map(d=>(d.innerText||'').replace(/\\s+/g,' ').trim().slice(0,100)),"
            "auth_required:hasPass,"
            "chat_state:{header:hdrTxt,active_header:hdrTxt,messages:msgNodes,composer_text:compVal},"
            "media_state:{has_media:Boolean(m),media_count:media.length,tag:m?m.tagName.toLowerCase():'',"
            "paused:m?Boolean(m.paused):true,ended:m?Boolean(m.ended):false,muted:m?Boolean(m.muted):false,"
            "current_time:ct,currentTime:ct,duration:(m&&isFinite(m.duration))?Number(m.duration):0,"
            "ready_state:m?Number(m.readyState||0):0,ad_showing:Boolean(adEl),channel_name:ch?(ch.textContent||'').trim():'',"
            "media_title:(h1&&h1.textContent?h1.textContent:document.title||'').trim(),url:location.href}});"
            "})()",
            timeout=3.0,
        )
        meta_data = meta_res.get("data") if isinstance(meta_res.get("data"), dict) else {}
        url_now = str(meta_data.get("url") or self.get_url() or "")
        if url_now:
            self._current_url = url_now
        title_now = str(meta_data.get("title") or self.get_title() or "")
        dom_rows = list(meta_data.get("rows") or [])
        vlines = [str(x) for x in (meta_data.get("visible_lines") or []) if x]
        elements = self.parse_snapshot(out, dom_rows=dom_rows, max_items=max_items)
        media_st = meta_data.get("media_state") if isinstance(meta_data.get("media_state"), dict) else {"has_media": False, "paused": True, "current_time": 0.0, "currentTime": 0.0}
        chat_st = meta_data.get("chat_state") if isinstance(meta_data.get("chat_state"), dict) else {"header": "", "active_header": "", "messages": []}
        return {
            "success": True,
            "url": url_now,
            "title": title_now,
            "elements": elements,
            "visible_lines": vlines,
            "dialogs": list(meta_data.get("dialogs") or []),
            "auth_required": bool(meta_data.get("auth_required")),
            "chat_state": chat_st,
            "media_state": media_st,
            "has_active_player": bool(media_st.get("has_media")),
            "raw_snapshot": out[:1800],
        }

    def close(self) -> bool:
        """Close active `agent-browser` session/daemon cleanly so no orphan browser persists."""
        if not self.binary:
            self._session_active = False
            return True
        if not self._session_active:
            return True
        ok, _, _, _ = self._run_cli(["close"], include_session_flags=True, timeout=5.0)
        self._session_active = False
        self._current_url = ""
        return ok

    def close_all(self) -> bool:
        """Force-close all `agent-browser` sessions & daemons cleanly on ARIA idle reclaim / shutdown."""
        if not self.binary:
            self._session_active = False
            return True
        ok, _, _, _ = self._run_cli(["close", "--all"], include_session_flags=False, timeout=3.5)
        self._session_active = False
        self._current_url = ""
        return ok

    # ── Static Helpers & Parsing ──────────────────────────────────────────────

    @staticmethod
    def format_at_ref(ref: str) -> str:
        s = str(ref or "").strip().strip("[]")
        if not s:
            return ""
        if s.startswith("@"):
            s = s[1:]
        if s.startswith("el-") and s[3:].isdigit():
            s = "e" + s[3:]
        elif s.isdigit():
            s = "e" + s
        return f"@{s}" if re.fullmatch(r"e\d+", s) else ""

    @staticmethod
    def _rank_score_element(el: dict[str, Any], *, order_idx: int, has_media: bool = False) -> tuple[int, int]:
        """Site-agnostic relevance score prioritizing inputs, dialogs, content/playable items over chrome."""
        role = str(el.get("role") or "").lower()
        ckind = str(el.get("control_kind") or "").lower()
        name = str(el.get("name") or "").strip()
        nm_l = name.lower()
        hp = str(el.get("href_path") or "").lower()
        score = 30

        if el.get("in_dialog"):
            score += 120
        if ckind == "searchbox" or role in ("searchbox", "combobox"):
            score += 105
        elif ckind == "textbox" or role == "textbox":
            score += 90
        elif ckind == "media_player" or (
            has_media and role in ("button", "slider") and any(k in nm_l for k in ("play", "pause", "mute", "unmute", "volume", "seek", "fullscreen"))
        ):
            score += 85
        elif ckind == "playable_item_link":
            score += 78
        elif ckind == "channel_link":
            score += 68
        elif ckind == "section_tab" or role == "tab":
            score += 60
        elif role == "button":
            score += 48 if nm_l not in _CHROME_BOILERPLATE_LABELS else -40
        elif role == "link":
            if nm_l in _CHROME_BOILERPLATE_LABELS or hp in ("/", "", "/feed/subscriptions", "/feed/history", "/feed/you", "/shorts"):
                score -= 50
            elif hp and len(name) >= 12:
                score += 52
            elif len(name) >= 8:
                score += 40
            else:
                score += 10

        if any(k in nm_l for k in ("sign in", "log in", "create account", "skip navigation", "search with your voice", "settings", "youtube home")):
            score -= 60
        if any(k in hp for k in ("/signin", "/login", "accounts.google.", "/about", "/t/terms", "/t/privacy", "/howyoutubeworks")):
            score -= 70
        if not name and not hp:
            score -= 80
        # Prefer elements confirmed visible in DOM (with valid center/bbox) ahead of hidden/zero-size controls
        if el.get("center"):
            score += 18
        elif has_dom_rows := bool(el.get("_has_dom_rows")):
            if has_dom_rows and role not in ("searchbox", "combobox", "textbox"):
                score -= 45
        return (score, -order_idx)

    @classmethod
    def rank_snapshot_elements(
        cls,
        elements: list[dict[str, Any]],
        *,
        max_items: int = 36,
        has_media: bool = False,
    ) -> list[dict[str, Any]]:
        """Sort parsed elements by site-agnostic task relevance and cap at <= max_items (~40)."""
        if not elements:
            return []
        scored = [
            (cls._rank_score_element(el, order_idx=idx, has_media=has_media), idx, el)
            for idx, el in enumerate(elements)
        ]
        ranked = sorted(scored, key=lambda x: (-x[0][0], x[1]))
        return [item[2] for item in ranked[:max_items]]

    @staticmethod
    def _extract_snapshot_attrs(tail: str) -> tuple[str, str, dict[str, str]]:
        """Extract `ref=eN`, `url=...`, and attribute flags from any `agent-browser` bracket blocks."""
        eid = ""
        url_val = ""
        attrs: dict[str, str] = {}
        for blk in re.findall(r"\[([^\]]+)\]", str(tail or "")):
            for part in blk.split(","):
                p = part.strip()
                if not p:
                    continue
                if "=" in p:
                    k, v = p.split("=", 1)
                    kl = k.strip().lower()
                    vs = v.strip().strip("'\"")
                    attrs[kl] = vs
                    if kl == "ref":
                        m_ref = re.fullmatch(r"@?(e\d+)", vs)
                        if m_ref:
                            eid = m_ref.group(1)
                    elif kl in ("url", "href"):
                        url_val = vs
                else:
                    pl = p.lower()
                    attrs[pl] = "true"
                    m_ref = re.fullmatch(r"(?:ref=)?@?(e\d+)", pl)
                    if m_ref and not eid:
                        eid = m_ref.group(1)
        if not url_val:
            mh = re.search(r"(?:href=|/url:\s*)['\"]?([^'\"\s\]]+)", str(tail or ""))
            if mh:
                url_val = mh.group(1)
        return eid, url_val, attrs

    @classmethod
    def parse_snapshot(
        cls,
        raw_text: str,
        *,
        dom_rows: list[dict[str, Any]] | None = None,
        max_items: int = 36,
    ) -> list[dict[str, Any]]:
        """Parse compact `agent-browser snapshot -i -u` output (or JSON) into ranked semantic elements."""
        dom_by_name: dict[str, dict[str, Any]] = {}
        dom_by_kind_name: dict[tuple[str, str], dict[str, Any]] = {}
        has_media = False
        for row in (dom_rows or []):
            nm = str(row.get("name") or "").strip().lower()
            rtag = str(row.get("tag") or "").strip().lower()
            rrole = str(row.get("role") or "").strip().lower()
            if nm:
                if nm not in dom_by_name:
                    dom_by_name[nm] = row
                if rrole and (rrole, nm) not in dom_by_kind_name:
                    dom_by_kind_name[(rrole, nm)] = row
                if rtag and (rtag, nm) not in dom_by_kind_name:
                    dom_by_kind_name[(rtag, nm)] = row
            if rtag in ("video", "audio"):
                has_media = True

        text_source = str(raw_text or "")
        refs_meta: dict[str, dict[str, Any]] = {}
        if text_source.lstrip().startswith("{"):
            try:
                env = json.loads(text_source)
                if isinstance(env, dict):
                    d = env.get("data") if isinstance(env.get("data"), dict) else env
                    if isinstance(d.get("refs"), dict):
                        refs_meta = d["refs"]
                    if isinstance(d.get("snapshot"), str):
                        text_source = d["snapshot"]
            except Exception:
                pass

        elements: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw_line in text_source.splitlines():
            if len(elements) >= 220:
                break
            line = raw_line.rstrip()
            if not line.strip():
                continue

            m_at = _AT_REF_LINE_RE.match(line)
            m_std = _SNAPSHOT_LINE_RE.match(line) if not m_at else None
            eid = ""
            role = ""
            name = ""
            href_inline = ""
            attrs: dict[str, str] = {}
            if m_at:
                eid = m_at.group(1)
                role = m_at.group(2).lower()
                tail = m_at.group(3)
                mq = re.search(r"[\"']([^\"']*)[\"']", tail)
                name = mq.group(1) if mq else tail.strip()
                mh = re.search(r"(?:href=|url=)['\"]?([^'\"\s\]]+)", tail)
                if mh:
                    href_inline = mh.group(1)
            elif m_std:
                role = (m_std.group("role") or "control").lower()
                raw_name = m_std.group(2) if m_std.group(2) is not None else (m_std.group(3) or "")
                name = raw_name.replace('\\"', '"').replace("\\'", "'").strip()
                tail = m_std.group("tail") or ""
                eid, href_inline, attrs = cls._extract_snapshot_attrs(tail)
                if not eid:
                    continue
            else:
                continue

            if not eid or eid in seen_ids:
                continue
            ref_info = refs_meta.get(eid) if isinstance(refs_meta.get(eid), dict) else {}
            if not name and ref_info.get("name"):
                name = str(ref_info.get("name") or "").strip()
            if not href_inline and ref_info.get("url"):
                href_inline = str(ref_info.get("url") or "").strip()

            if role in ("heading", "listitem", "generic", "region", "group", "none", "presentation") and not href_inline:
                continue
            # Drop completely unlabeled non-input controls so LLM never clicks invisible/empty links
            if not name and role not in ("searchbox", "combobox", "textbox", "canvas", "video", "audio"):
                continue

            seen_ids.add(eid)
            nm_l = name.lower()
            meta: dict[str, Any] = {}
            if nm_l:
                role_tags = {
                    "button": ("button", "summary"),
                    "link": ("link", "a"),
                    "tab": ("tab", "a"),
                    "combobox": ("combobox", "searchbox", "input", "select", "textarea"),
                    "searchbox": ("searchbox", "combobox", "input", "textarea"),
                    "textbox": ("textbox", "input", "textarea"),
                }.get(role, (role,))
                for rk in role_tags:
                    if (rk, nm_l) in dom_by_kind_name:
                        meta = dom_by_kind_name[(rk, nm_l)]
                        break
                if not meta and nm_l in dom_by_name:
                    cand = dom_by_name[nm_l]
                    ctag = str(cand.get("tag") or "").lower()
                    if not (role == "button" and ctag in ("input", "textarea", "select", "a")):
                        meta = cand
            # When live DOM visibility sweep ran, skip controls that do not exist visibly in the DOM
            if dom_rows and not meta and role in ("link", "button", "tab", "menuitem", "option"):
                continue
            hp = href_inline or str(meta.get("href_path") or "")
            if hp.startswith(("http://", "https://")):
                try:
                    u = urllib.parse.urlparse(hp)
                    hp = (u.path or "/") + (f"?{u.query}" if u.query else "")
                except Exception:
                    pass
            ckind = classify_semantic_control(role, str(meta.get("tag") or ""), name, hp)
            bbox = meta.get("bbox")
            center = [int(meta["cx"]), int(meta["cy"])] if "cx" in meta and "cy" in meta else None
            elements.append({
                "id": eid,
                "ref": eid,
                "agent_ref": f"@{eid}",
                "role": role,
                "control_kind": ckind,
                "name": name[:96],
                "href_path": hp[:110],
                "value": str(meta.get("value") or "")[:64],
                "options": list(meta.get("options") or [])[:10],
                "bbox": bbox,
                "center": center,
                "in_dialog": bool(meta.get("in_dialog")),
                "_has_dom_rows": bool(dom_rows),
                "enabled": "disabled" not in attrs and "[disabled]" not in line.lower(),
                "focused": "focused" in attrs or "[focused]" in line.lower(),
                "in_viewport": bool(meta.get("in_viewport", True)),
            })
        # Deduplicate links sharing identical destination href_path (keeping highest-signal titled match)
        dedup_elements: list[dict[str, Any]] = []
        seen_hrefs: set[str] = set()
        for el in cls.rank_snapshot_elements(elements, max_items=max_items * 2, has_media=has_media):
            el.pop("_has_dom_rows", None)
            hp_key = str(el.get("href_path") or "").strip()
            if hp_key and el.get("role") == "link" and hp_key in seen_hrefs:
                continue
            if hp_key and el.get("role") == "link":
                seen_hrefs.add(hp_key)
            dedup_elements.append(el)
            if len(dedup_elements) >= max_items:
                break
        return dedup_elements

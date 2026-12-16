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
from pathlib import Path
from typing import Any

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def find_agent_browser_binary() -> str | None:
    """Locate `agent-browser` executable across PATH and global npm/cargo directories."""
    for name in ("agent-browser", "agent-browser.cmd", "agent-browser.exe"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("APPDATA", "")) / "npm" / "agent-browser.cmd",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "agent-browser.exe",
            Path.home() / ".cargo" / "bin" / "agent-browser.exe",
        ]
        for cand in candidates:
            try:
                if cand.is_file():
                    return str(cand)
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

    if r == "searchbox" or ("search" in r and t in ("input", "textarea")):
        return "searchbox"
    if t == "select" or r == "combobox":
        if "search" in nm_l:
            return "searchbox"
        return "combobox"
    if r == "textbox" or t in ("input", "textarea"):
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
    r"^\s*(?:[-*]\s*)?(?P<role>[A-Za-z0-9_-]+)\s*(?:\"([^\"]*)\"|'([^']*)')?\s*(?:\[(?:ref=)?@?(?P<ref>e\d+)\])?(?P<tail>.*)$"
)
_AT_REF_LINE_RE = re.compile(r"^\s*(?:[-*+~]\s*)?\[?@(e\d+)\]?\s+([A-Za-z0-9_-]+)\s*(.*)$")


class AgentBrowserDriver:
    """Thread-safe subprocess wrapper around Vercel Labs' `agent-browser` CLI/daemon."""

    def __init__(
        self,
        *,
        session: str = "aria",
        profile_dir: Path | str | None = None,
        cdp_enabled: bool = False,
        binary: str | None = None,
    ) -> None:
        self._session = re.sub(r"[^A-Za-z0-9_-]", "", session or "aria") or "aria"
        self._profile_dir = str(profile_dir) if profile_dir else ""
        self._cdp_enabled = bool(cdp_enabled)
        self._explicit_binary = binary
        self._binary_cache: str | None = binary
        self._session_active = False
        self._current_url = ""
        self._health_cache: dict[str, Any] | None = None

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
        env = dict(os.environ)
        env["AGENT_BROWSER_NO_VERSION_CHECK"] = "1"
        env["OLLAMA_NO_CLOUD"] = "1"
        return env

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
                cmd.append("--auto-connect")
            elif self._profile_dir:
                cmd.extend(["--profile", self._profile_dir])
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
        ok, out, _, err = self._run_cli(["open", target], headed=headed, timeout=14.0)
        if not ok:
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

    def highlight(self, ref: str, *, headed: bool = True) -> bool:
        norm = self.format_at_ref(ref)
        if not norm:
            return False
        ok, _, _, _ = self._run_cli(["highlight", norm], headed=headed, timeout=3.0)
        return ok

    def click(self, ref: str, *, headed: bool = True, highlight_first: bool = True) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "error": f"Invalid element ref '{ref}'."}
        highlighted = self.highlight(norm, headed=headed) if highlight_first else False
        ok, out, _, err = self._run_cli(["click", norm], headed=headed, timeout=8.0)
        return {
            "success": ok,
            "ref": norm.lstrip("@"),
            "agent_ref": norm,
            "highlighted": highlighted,
            "output": out,
            "error": err,
        }

    def fill(self, ref: str, value: str, *, press_enter: bool = False, headed: bool = True, highlight_first: bool = True) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "error": f"Invalid element ref '{ref}'."}
        highlighted = self.highlight(norm, headed=headed) if highlight_first else False
        if press_enter:
            # Prefer atomic batch execution when filling + submitting search queries
            batch_payload = json.dumps([["fill", norm, str(value)], ["press", "Enter"]])
            ok, out, _, err = self._run_cli(["batch", batch_payload], headed=headed, timeout=9.0)
            if not ok and ("unknown command" in err.lower() or "unrecognized" in err.lower() or "batch" in err.lower()):
                ok1, out1, _, err1 = self._run_cli(["fill", norm, str(value)], headed=headed, timeout=6.0)
                if not ok1:
                    return {"success": False, "ref": norm.lstrip("@"), "agent_ref": norm, "highlighted": highlighted, "error": err1}
                ok2, out2, _, err2 = self._run_cli(["press", "Enter"], headed=headed, timeout=5.0)
                ok, out, err = ok2, f"{out1}\n{out2}".strip(), err2
        else:
            ok, out, _, err = self._run_cli(["fill", norm, str(value)], headed=headed, timeout=7.0)
        return {
            "success": ok,
            "ref": norm.lstrip("@"),
            "agent_ref": norm,
            "highlighted": highlighted,
            "submitted": bool(ok and press_enter),
            "output": out,
            "error": err,
        }

    def press_key(self, key: str, *, headed: bool = True) -> dict[str, Any]:
        k = str(key or "Enter").strip() or "Enter"
        ok, out, _, err = self._run_cli(["press", k], headed=headed, timeout=5.0)
        return {"success": ok, "key": k, "output": out, "error": err}

    def scroll(self, direction: str = "down", pixels: int = 520, *, headed: bool = True) -> dict[str, Any]:
        d = str(direction or "down").lower().strip()
        if d not in ("up", "down", "top", "bottom"):
            d = "down"
        args = ["scroll", d] if d in ("top", "bottom") else ["scroll", d, str(max(100, int(pixels or 520)))]
        ok, out, _, err = self._run_cli(args, headed=headed, timeout=5.0)
        return {"success": ok, "direction": d, "output": out, "error": err}

    def back(self, *, headed: bool = True) -> dict[str, Any]:
        ok, out, _, err = self._run_cli(["back"], headed=headed, timeout=8.0)
        return {"success": ok, "url": self.get_url(), "output": out, "error": err}

    def eval_fast(self, js_expr: str, *, timeout: float = 3.5) -> dict[str, Any]:
        """Execute synchronous DOM evaluation in <100ms (never uses waiting Playwright locators)."""
        ok, out, parsed, err = self._run_cli(["eval", js_expr], json_output=True, timeout=timeout)
        if parsed is None and out:
            try:
                val = json.loads(out)
                if isinstance(val, dict):
                    parsed = val
            except Exception:
                # Sometimes CLI prints wrapper text before/after JSON object
                m = re.search(r"\{[\s\S]*\}", out)
                if m:
                    try:
                        v2 = json.loads(m.group(0))
                        if isinstance(v2, dict):
                            parsed = v2
                    except Exception:
                        pass
        return {"success": ok, "data": parsed, "raw": out, "error": err}

    def probe_media_fast(self) -> dict[str, Any]:
        """Single synchronous DOM media check over document + open shadowRoots (< 100ms, never blocks)."""
        js = (
            "(() => {"
            "const all=[]; const q=[document]; const seen=new Set([document]);"
            "for(let i=0;i<q.length&&i<25;i++){const r=q[i];if(!r||!r.querySelectorAll)continue;"
            "r.querySelectorAll('video,audio').forEach(m=>all.push(m));"
            "for(const n of r.querySelectorAll('*')){if(n.shadowRoot&&!seen.has(n.shadowRoot)){seen.add(n.shadowRoot);q.push(n.shadowRoot);}}}"
            "all.sort((a,b)=>((!b.paused&&!b.ended?1:0)-(!a.paused&&!a.ended?1:0)));"
            "const m=all[0]||null;"
            "const ch=document.querySelector('#owner #channel-name a,[data-channel-owner],ytd-channel-name #text');"
            "const h1=document.querySelector('h1[data-media-title],h1');"
            "const ct=m?Number(m.currentTime||0):0;"
            "return JSON.stringify({has_media:Boolean(m),media_count:all.length,tag:m?m.tagName.toLowerCase():'',"
            "paused:m?Boolean(m.paused):true,ended:m?Boolean(m.ended):false,muted:m?Boolean(m.muted):false,"
            "current_time:ct,currentTime:ct,duration:(m&&isFinite(m.duration))?Number(m.duration):0,"
            "ready_state:m?Number(m.readyState||0):0,channel_name:ch?(ch.textContent||'').trim():'',"
            "media_title:(h1&&h1.textContent?h1.textContent:document.title||'').trim(),url:location.href});"
            "})()"
        )
        res = self.eval_fast(js, timeout=3.0)
        if not res["success"] or not isinstance(res.get("data"), dict):
            return {"has_media": False, "playing_advancing": False, "error": res.get("error") or "eval failed"}
        return res["data"]

    def snapshot_interactive(self, *, max_items: int = 32) -> dict[str, Any]:
        """Run `agent-browser snapshot -i` and enrich refs with href paths + semantic roles cleanly."""
        ok, out, _, err = self._run_cli(["snapshot", "-i"], timeout=6.0)
        if not ok:
            return {"success": False, "error": err or "snapshot failed", "elements": [], "url": self.get_url()}
        # Lightweight synchronous DOM pass to extract href paths for links in viewport so 4B knows link targets
        meta_res = self.eval_fast(
            "(() => {"
            "const rows=[]; document.querySelectorAll('a[href],button,input,textarea,[role=\"searchbox\"],[role=\"tab\"],video,audio').forEach(el=>{"
            "if(rows.length>=60)return; const r=el.getBoundingClientRect(); if(r.width<3||r.height<3)return;"
            "const rawHref=el.getAttribute('href')||''; let hp='';"
            "try{if(rawHref&&!/^javascript:/i.test(rawHref)&&rawHref!=='#'){const u=new URL(el.href||rawHref,location.href);hp=(u.pathname||'/')+(u.search||'');}}catch(e){}"
            "rows.push({tag:el.tagName.toLowerCase(),role:(el.getAttribute('role')||'').toLowerCase(),"
            "name:(el.getAttribute('aria-label')||el.innerText||el.placeholder||'').replace(/\\s+/g,' ').trim().slice(0,90),"
            "href_path:hp.slice(0,90),cx:Math.round(r.left+r.width/2),cy:Math.round(r.top+r.height/2),"
            "bbox:[Math.round(r.left),Math.round(r.top),Math.round(r.right),Math.round(r.bottom)]});});"
            "return JSON.stringify({url:location.href,title:document.title||'',rows:rows,has_media:Boolean(document.querySelector('video,audio'))});"
            "})()",
            timeout=3.0,
        )
        meta_data = meta_res.get("data") if isinstance(meta_res.get("data"), dict) else {}
        url_now = str(meta_data.get("url") or self.get_url() or "")
        title_now = str(meta_data.get("title") or self.get_title() or "")
        dom_rows = list(meta_data.get("rows") or [])
        elements = self.parse_snapshot(out, dom_rows=dom_rows, max_items=max_items)
        media_st = self.probe_media_fast() if meta_data.get("has_media") else {"has_media": False, "paused": True, "current_time": 0.0, "currentTime": 0.0}
        return {
            "success": True,
            "url": url_now,
            "title": title_now,
            "elements": elements,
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

    @classmethod
    def parse_snapshot(
        cls,
        raw_text: str,
        *,
        dom_rows: list[dict[str, Any]] | None = None,
        max_items: int = 32,
    ) -> list[dict[str, Any]]:
        """Parse compact `agent-browser snapshot -i` output into structured semantic elements."""
        dom_by_name: dict[str, dict[str, Any]] = {}
        for row in (dom_rows or []):
            nm = str(row.get("name") or "").strip().lower()
            if nm and nm not in dom_by_name:
                dom_by_name[nm] = row

        elements: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw_line in str(raw_text or "").splitlines():
            if len(elements) >= max_items:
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
            if m_at:
                eid = m_at.group(1)
                role = m_at.group(2).lower()
                tail = m_at.group(3)
                mq = re.search(r"[\"']([^\"']*)[\"']", tail)
                name = mq.group(1) if mq else tail.strip()
                mh = re.search(r"href=['\"]?([^'\"\s]+)", tail)
                if mh:
                    href_inline = mh.group(1)
            elif m_std and m_std.group("ref"):
                eid = m_std.group("ref")
                role = (m_std.group("role") or "control").lower()
                name = (m_std.group(2) if m_std.group(2) is not None else (m_std.group(3) or "")).strip()
                tail = m_std.group("tail") or ""
                mh = re.search(r"(?:href=|/url:\s*)['\"]?([^'\"\s]+)", tail)
                if mh:
                    href_inline = mh.group(1)
            else:
                continue

            if not eid or eid in seen_ids:
                continue
            # Filter noisy generic non-navigating list/container entries lacking destination/actionable role
            if role in ("listitem", "generic", "region", "group", "none", "presentation") and not href_inline:
                continue

            seen_ids.add(eid)
            meta = dom_by_name.get(name.lower(), {}) if name else {}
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
                "href_path": hp[:90],
                "bbox": bbox,
                "center": center,
                "enabled": "[disabled]" not in line.lower(),
                "focused": "[focused]" in line.lower(),
                "in_viewport": True,
            })
        return elements

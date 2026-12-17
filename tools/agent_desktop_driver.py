"""
ARIA — Native Rust Windows Desktop Engine (`agent-desktop` Adapter)
Wraps `agent-desktop` as ARIA's primary Windows UIA driver when installed & healthy,
enforcing unified @eN / cN refs, optional cursor-overlay visibility, honest
POLICY_DENIED / PERM_DENIED (UIPI) handling, and transparent pywinauto fallback.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import weakref
from pathlib import Path
from typing import Any

from core.lifecycle import lifecycle_manager

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def find_agent_desktop_binary() -> str | None:
    """Locate `agent-desktop` binary, preferring native .exe over .cmd shims on Windows."""
    def _prefer_native(found_path: str) -> str:
        p = Path(found_path)
        if os.name == "nt" and p.suffix.lower() in (".cmd", ".bat"):
            for native in (
                p.parent / "node_modules" / "agent-desktop" / "bin" / "agent-desktop-win32-x64.exe",
                p.parent / "node_modules" / "agent-desktop" / "bin" / "agent-desktop-win32-arm64.exe",
            ):
                try:
                    if native.is_file():
                        return str(native)
                except OSError:
                    pass
        return str(p)

    for name in ("agent-desktop", "agent-desktop.exe", "agent-desktop.cmd"):
        found = shutil.which(name)
        if found:
            return _prefer_native(found)
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" / "agent-desktop" / "bin" / "agent-desktop-win32-x64.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "agent-desktop.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "agent-desktop.exe",
            Path(os.environ.get("APPDATA", "")) / "npm" / "agent-desktop.cmd",
            Path.home() / ".cargo" / "bin" / "agent-desktop.exe",
        ]
        for cand in candidates:
            try:
                if cand.is_file():
                    return _prefer_native(str(cand))
            except OSError:
                pass
    return None


_DESKTOP_REF_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?P<role>[A-Za-z0-9_-]+)\s*(?:\"([^\"]*)\"|'([^']*)')?\s*(?:\[(?:ref=)?@?(?P<ref>(?:e|c)\d+)\])?(?P<tail>.*)$"
)
_AT_DESKTOP_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?\[?@?(?P<ref>(?:e|c)\d+)\]?\s+(?P<role>[A-Za-z0-9_-]+)\s+(?P<rest>.*)$")


class AgentDesktopDriver:
    """Subprocess adapter for `agent-desktop` native Windows GUI automation (v1.4.1 JSON CLI)."""

    def __init__(self, *, binary: str | None = None, session: str = "aria_dt") -> None:
        self._explicit_binary = binary
        self._binary_cache: str | None = binary
        self._health_cache: dict[str, Any] | None = None
        self._session = re.sub(r"[^A-Za-z0-9_-]", "", session or "aria_dt") or "aria_dt"
        self._snapshot_id: str = ""
        self._ref_map: dict[str, str] = {}
        try:
            self_ref = weakref.ref(self)
            lifecycle_manager.register_shutdown_hook(
                f"agent_desktop:{self._session}:{id(self)}",
                lambda r=self_ref: (r().shutdown() if r() is not None else None),
                priority=25,
                idle_reclaim=True,
            )
        except Exception:
            pass

    def shutdown(self) -> None:
        """Clear cached desktop session/snapshot refs and release state."""
        self._snapshot_id = ""
        self._ref_map.clear()

    @property
    def binary(self) -> str | None:
        if self._explicit_binary is not None:
            return self._explicit_binary or None
        if self._binary_cache is None:
            self._binary_cache = find_agent_desktop_binary() or ""
        return self._binary_cache or None

    def is_available(self) -> bool:
        h = self.check_health()
        return bool(h.get("installed") and h.get("healthy"))

    def _build_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["OLLAMA_NO_CLOUD"] = "1"
        return env

    @staticmethod
    def _is_policy_denied(text: str) -> bool:
        low = str(text or "").lower()
        return any(tok in low for tok in ("policy_denied", "perm_denied", "uipi", "elevated", "access is denied"))

    def _run_cli(
        self,
        args: list[str],
        *,
        headed: bool = False,
        include_session: bool = False,
        timeout: float = 8.0,
    ) -> dict[str, Any]:
        exe = self.binary
        if not exe:
            return {
                "success": False,
                "fallback_needed": True,
                "policy_denied": False,
                "error": "agent-desktop binary not found on PATH.",
                "output": "",
                "data": None,
            }
        cmd = [exe]
        if headed:
            cmd.append("--headed")
        if include_session and self._session:
            cmd.extend(["--session", self._session])
        cmd.extend(str(a) for a in args)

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
            parsed: dict[str, Any] | list[Any] | None = None
            if out and out.lstrip().startswith(("{", "[")):
                try:
                    parsed = json.loads(out)
                except Exception:
                    parsed = None

            json_err_txt = ""
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                err_obj = parsed.get("error")
                if isinstance(err_obj, dict):
                    code = str(err_obj.get("code") or "").strip()
                    msg = str(err_obj.get("message") or "").strip()
                    json_err_txt = f"{code}: {msg}".strip(": ")
                elif err_obj:
                    json_err_txt = str(err_obj)

            combined = f"{json_err_txt}\n{out}\n{err}".strip()
            if proc.returncode != 0 or (isinstance(parsed, dict) and parsed.get("ok") is False):
                denied = self._is_policy_denied(combined)
                smart_ctrl = any(tok in combined.lower() for tok in ("smart app control", "4551", "blocked by your organization"))
                err_msg = (
                    "Access denied by Windows UIPI / privilege policy (target window is elevated or protected). "
                    "Do not retry automated clicks on an elevated window without matching privileges."
                    if denied
                    else (json_err_txt or err or out or f"agent-desktop exited with code {proc.returncode}")
                )
                return {
                    "success": False,
                    "fallback_needed": smart_ctrl and not denied,
                    "policy_denied": denied,
                    "error": err_msg,
                    "output": out,
                    "data": parsed,
                }
            return {
                "success": True,
                "fallback_needed": False,
                "policy_denied": False,
                "error": "",
                "output": out,
                "data": parsed,
            }
        except OSError as exc:
            smart_ctrl = getattr(exc, "winerror", None) == 4551 or "smart app" in str(exc).lower()
            return {
                "success": False,
                "fallback_needed": True,
                "policy_denied": False,
                "smart_app_control": smart_ctrl,
                "error": f"agent-desktop launch blocked ({exc}); falling back to pywinauto.",
                "output": "",
                "data": None,
            }
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "fallback_needed": False,
                "policy_denied": False,
                "error": f"agent-desktop timed out after {timeout:.1f}s.",
                "output": "",
                "data": None,
            }
        except Exception as exc:
            return {
                "success": False,
                "fallback_needed": True,
                "policy_denied": False,
                "error": f"agent-desktop failed: {exc}",
                "output": "",
                "data": None,
            }

    def check_health(self, force_refresh: bool = False) -> dict[str, Any]:
        if self._health_cache is not None and not force_refresh:
            return dict(self._health_cache)
        exe = self.binary
        if not exe:
            info = {
                "installed": False,
                "healthy": False,
                "binary": "",
                "status_summary": "Not installed (pywinauto UIA fallback active)",
                "install_cmd": "cargo install agent-desktop  # or add agent-desktop.exe to PATH",
            }
            self._health_cache = dict(info)
            return info
        st = self._run_cli(["status"], timeout=3.5)
        info = {
            "installed": True,
            "healthy": bool(st["success"] and not st.get("fallback_needed")),
            "binary": exe,
            "status_summary": ((st.get("output") or st.get("error") or "Ready").replace("\n", " | "))[:180],
            "install_cmd": "cargo install agent-desktop  # or add agent-desktop.exe to PATH",
        }
        self._health_cache = dict(info)
        return info

    def format_at_ref(self, ref: str) -> str:
        s = str(ref or "").strip().strip("[]")
        if not s:
            return ""
        if s.startswith("@") and ":" in s:
            return s
        bare = s[1:] if s.startswith("@") else s
        if bare.isdigit():
            bare = f"e{bare}"
        if bare in self._ref_map:
            return self._ref_map[bare]
        if bare.startswith("c") and ("e" + bare[1:]) in self._ref_map:
            return self._ref_map["e" + bare[1:]]
        if self._snapshot_id and re.fullmatch(r"(?:e|c)\d+", bare):
            short_id = "e" + bare[1:] if bare.startswith("c") else bare
            return f"@{self._snapshot_id}:{short_id}"
        return f"@{bare}"

    def list_apps(self) -> dict[str, Any]:
        return self._run_cli(["list-apps"], timeout=5.0)

    def list_windows(self) -> dict[str, Any]:
        return self._run_cli(["list-windows"], timeout=5.0)

    def launch(self, app_name: str, *, activate: bool = True) -> dict[str, Any]:
        args = ["launch", "--app", str(app_name).strip()]
        if activate:
            args.append("--activate")
        return self._run_cli(args, include_session=True, timeout=10.0)

    def snapshot(self, app_name: str = "") -> dict[str, Any]:
        args = ["snapshot", "-i", "--compact", "--include-bounds"]
        if app_name:
            args.extend(["--app", str(app_name).strip()])
        res = self._run_cli(args, include_session=True, timeout=7.0)
        if not res["success"]:
            return {**res, "elements": [], "snapshot_id": ""}
        snap_id = ""
        raw_d = res.get("data")
        if isinstance(raw_d, dict):
            inner = raw_d.get("data") if isinstance(raw_d.get("data"), dict) else raw_d
            snap_id = str(inner.get("snapshot_id") or "")
        elements = self.parse_snapshot(res.get("output") or "", raw_json=raw_d, max_items=40)
        if snap_id:
            self._snapshot_id = snap_id
        self._ref_map = {}
        for el in elements:
            eid = str(el.get("id") or "")
            aref = str(el.get("agent_ref") or "")
            if eid and aref:
                self._ref_map[eid] = aref
        return {**res, "snapshot_id": snap_id, "elements": elements}

    def click(self, ref: str, *, headed: bool = True, cursor_overlay: bool = False) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "fallback_needed": False, "policy_denied": False, "error": f"Invalid control ref '{ref}'."}
        res = self._run_cli(["click", norm], headed=headed, include_session=bool(self._snapshot_id), timeout=7.0)
        res["ref"] = norm.split(":")[-1].lstrip("@")
        res["agent_ref"] = norm
        return res

    def invoke(self, ref: str) -> dict[str, Any]:
        """`agent-desktop v1.4.1` `click` performs accessibility press/invoke cleanly."""
        return self.click(ref, headed=False)

    def set_value(self, ref: str, value: str, *, headed: bool = False) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "fallback_needed": False, "policy_denied": False, "error": f"Invalid control ref '{ref}'."}
        res = self._run_cli(["set-value", norm, str(value)], headed=headed, include_session=bool(self._snapshot_id), timeout=6.0)
        res["ref"] = norm.split(":")[-1].lstrip("@")
        res["agent_ref"] = norm
        return res

    def type_text(self, ref: str, text: str, *, headed: bool = True) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "fallback_needed": False, "policy_denied": False, "error": f"Invalid control ref '{ref}'."}
        res = self._run_cli(["type", norm, str(text)], headed=headed, include_session=bool(self._snapshot_id), timeout=8.0)
        res["ref"] = norm.split(":")[-1].lstrip("@")
        res["agent_ref"] = norm
        return res

    def press_key(self, key_combo: str, *, headed: bool = True) -> dict[str, Any]:
        return self._run_cli(["press", str(key_combo or "return").strip()], headed=headed, timeout=5.0)

    def check(self, ref: str) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "fallback_needed": False, "policy_denied": False, "error": f"Invalid control ref '{ref}'."}
        res = self._run_cli(["check", norm], include_session=bool(self._snapshot_id), timeout=6.0)
        res["ref"] = norm.split(":")[-1].lstrip("@")
        res["agent_ref"] = norm
        return res

    @classmethod
    def parse_snapshot(
        cls,
        raw_text: str,
        *,
        raw_json: Any = None,
        max_items: int = 40,
    ) -> list[dict[str, Any]]:
        """Parse `agent-desktop snapshot` v1.4.1 tree JSON, flat `elements`, or text lines."""
        elements: list[dict[str, Any]] = []
        payload = raw_json
        if payload is None and raw_text and str(raw_text).lstrip().startswith(("{", "[")):
            try:
                payload = json.loads(raw_text)
            except Exception:
                payload = None

        snap_id = ""
        tree_root = None
        raw_list: list[Any] = []
        if isinstance(payload, dict):
            inner = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            snap_id = str(inner.get("snapshot_id") or "")
            if isinstance(inner.get("tree"), dict):
                tree_root = inner["tree"]
            elif isinstance(inner.get("elements"), list):
                raw_list = inner["elements"]
            elif isinstance(payload.get("elements"), list):
                raw_list = payload["elements"]
        elif isinstance(payload, list):
            raw_list = payload

        def _qualify(raw_r: str) -> str:
            r = str(raw_r or "").lstrip("@")
            if ":" in r:
                return f"@{r}"
            if snap_id:
                return f"@{snap_id}:{r}"
            return f"@{r}"

        if isinstance(tree_root, dict):
            stack: list[dict[str, Any]] = [tree_root]
            seen_refs: set[str] = set()
            interactive_roles = {
                "button", "edit", "textbox", "searchbox", "combobox", "checkbox",
                "radiobutton", "tabitem", "tab", "menuitem", "listitem", "link",
                "slider", "switch", "toggle", "document", "spinner",
            }
            while stack and len(elements) < 160:
                node = stack.pop(0)
                if not isinstance(node, dict):
                    continue
                children = node.get("children")
                if isinstance(children, list):
                    for ch in children:
                        if isinstance(ch, dict):
                            stack.append(ch)
                ref_val = str(node.get("ref") or "").strip()
                if not ref_val:
                    continue
                role = str(node.get("role") or node.get("control_type") or "Control")
                name = str(node.get("name") or node.get("title") or "").strip()
                if role.lower() in ("pane", "group", "window", "custom") and not name:
                    continue
                short_ref = ref_val.split(":")[-1].lstrip("@")
                if short_ref in seen_refs:
                    continue
                seen_refs.add(short_ref)
                b = node.get("bounds") or node.get("bbox") or node.get("rect")
                bbox: list[int] | None = None
                center: list[int] | None = None
                if isinstance(b, dict):
                    x, y = int(b.get("x", 0)), int(b.get("y", 0))
                    w, h = int(b.get("width", 0)), int(b.get("height", 0))
                    if w > 0 and h > 0:
                        bbox = [x, y, x + w, y + h]
                        center = [x + w // 2, y + h // 2]
                elif isinstance(b, (list, tuple)) and len(b) == 4:
                    bbox = [int(b[0]), int(b[1]), int(b[2]), int(b[3])]
                    center = [int((b[0] + b[2]) / 2), int((b[1] + b[3]) / 2)]
                pri = 2 if role.lower() in interactive_roles else 0
                if name:
                    pri += 1
                elements.append({
                    "_pri": pri,
                    "id": short_ref,
                    "ref": short_ref,
                    "agent_ref": _qualify(ref_val),
                    "control_type": role,
                    "name": name[:96],
                    "bbox": bbox,
                    "center": center,
                    "states": list(node.get("states") or []),
                })
            elements.sort(key=lambda item: -int(item.get("_pri", 0)))
            elements = elements[:max_items]
            for el in elements:
                el.pop("_pri", None)
            if elements:
                return elements

        for idx, item in enumerate(raw_list[:max_items], 1):
            if not isinstance(item, dict):
                continue
            ref_raw = str(item.get("ref") or item.get("id") or f"e{idx}").lstrip("@")
            short_ref = ref_raw.split(":")[-1]
            cid = short_ref if short_ref.startswith(("c", "e")) else f"c{idx}"
            bbox = item.get("bbox") or item.get("rect")
            center = item.get("center")
            if not center and isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                center = [int((bbox[0] + bbox[2]) / 2), int((bbox[1] + bbox[3]) / 2)]
            elements.append({
                "id": cid,
                "ref": cid,
                "agent_ref": _qualify(ref_raw),
                "control_type": str(item.get("role") or item.get("control_type") or "Control"),
                "name": str(item.get("name") or item.get("title") or "")[:96],
                "bbox": list(bbox) if isinstance(bbox, (list, tuple)) and len(bbox) == 4 else None,
                "center": list(center) if isinstance(center, (list, tuple)) and len(center) >= 2 else None,
            })
        if elements:
            return elements

        for raw_line in str(raw_text or "").splitlines():
            if len(elements) >= max_items:
                break
            line = raw_line.strip()
            if not line:
                continue
            m_at = _AT_DESKTOP_LINE_RE.match(line)
            m_std = _DESKTOP_REF_LINE_RE.match(line) if not m_at else None
            if m_at:
                rid = m_at.group("ref")
                role = m_at.group("role")
                rest = m_at.group("rest")
                mq = re.search(r"[\"']([^\"']*)[\"']", rest)
                name = mq.group(1) if mq else rest.split("@(")[0].strip()
                elements.append({
                    "id": rid,
                    "ref": rid,
                    "agent_ref": _qualify(rid),
                    "control_type": role,
                    "name": name[:96],
                    "bbox": None,
                    "center": None,
                })
            elif m_std and m_std.group("ref"):
                rid = m_std.group("ref")
                role = m_std.group("role")
                name = (m_std.group(2) if m_std.group(2) is not None else (m_std.group(3) or "")).strip()
                elements.append({
                    "id": rid,
                    "ref": rid,
                    "agent_ref": _qualify(rid),
                    "control_type": role,
                    "name": name[:96],
                    "bbox": None,
                    "center": None,
                })
        return elements

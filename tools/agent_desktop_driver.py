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
from pathlib import Path
from typing import Any

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def find_agent_desktop_binary() -> str | None:
    """Locate `agent-desktop` binary across PATH and standard Windows binary paths."""
    for name in ("agent-desktop", "agent-desktop.exe", "agent-desktop.cmd"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "agent-desktop.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "agent-desktop.exe",
            Path(os.environ.get("APPDATA", "")) / "npm" / "agent-desktop.cmd",
            Path.home() / ".cargo" / "bin" / "agent-desktop.exe",
        ]
        for cand in candidates:
            try:
                if cand.is_file():
                    return str(cand)
            except OSError:
                pass
    return None


_DESKTOP_REF_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?P<role>[A-Za-z0-9_-]+)\s*(?:\"([^\"]*)\"|'([^']*)')?\s*(?:\[(?:ref=)?@?(?P<ref>(?:e|c)\d+)\])?(?P<tail>.*)$"
)
_AT_DESKTOP_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?\[?@?(?P<ref>(?:e|c)\d+)\]?\s+(?P<role>[A-Za-z0-9_-]+)\s+(?P<rest>.*)$")


class AgentDesktopDriver:
    """Subprocess adapter for `agent-desktop` native Windows GUI automation."""

    def __init__(self, *, binary: str | None = None) -> None:
        self._explicit_binary = binary
        self._binary_cache: str | None = binary
        self._health_cache: dict[str, Any] | None = None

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
        cursor_overlay: bool = False,
        json_output: bool = False,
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
        if cursor_overlay:
            cmd.append("--cursor-overlay")
        if json_output:
            cmd.append("--json")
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
            combined = f"{out}\n{err}".strip()
            parsed: dict[str, Any] | list[Any] | None = None
            if json_output and out:
                try:
                    parsed = json.loads(out)
                except Exception:
                    parsed = None

            if proc.returncode != 0:
                denied = self._is_policy_denied(combined)
                smart_ctrl = any(tok in combined.lower() for tok in ("smart app control", "4551", "blocked by your organization"))
                err_msg = (
                    "Access denied by Windows UIPI / privilege policy (target window is elevated or protected). "
                    "Do not retry automated clicks on an elevated window without matching privileges."
                    if denied
                    else (err or out or f"agent-desktop exited with code {proc.returncode}")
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

    @staticmethod
    def format_at_ref(ref: str) -> str:
        s = str(ref or "").strip().strip("[]")
        if not s:
            return ""
        if s.startswith("@"):
            s = s[1:]
        if re.fullmatch(r"(?:e|c)\d+", s):
            return f"@{s}"
        if s.isdigit():
            return f"@e{s}"
        return f"@{s}"

    def list_apps(self) -> dict[str, Any]:
        res = self._run_cli(["list-apps"], json_output=True, timeout=5.0)
        return res

    def list_windows(self) -> dict[str, Any]:
        res = self._run_cli(["list-windows"], json_output=True, timeout=5.0)
        return res

    def launch(self, app_name: str) -> dict[str, Any]:
        return self._run_cli(["launch", str(app_name).strip()], timeout=8.0)

    def snapshot(self, app_name: str = "") -> dict[str, Any]:
        args = ["snapshot"]
        if app_name:
            args.extend(["--app", str(app_name).strip()])
        res = self._run_cli(args, json_output=True, timeout=6.0)
        if not res["success"]:
            return {**res, "elements": []}
        elements = self.parse_snapshot(res.get("output") or "", raw_json=res.get("data"))
        return {**res, "elements": elements}

    def click(self, ref: str, *, headed: bool = True, cursor_overlay: bool = True) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "fallback_needed": False, "policy_denied": False, "error": f"Invalid control ref '{ref}'."}
        res = self._run_cli(["click", norm], headed=headed, cursor_overlay=cursor_overlay, timeout=7.0)
        res["ref"] = norm.lstrip("@")
        res["agent_ref"] = norm
        return res

    def invoke(self, ref: str) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "fallback_needed": False, "policy_denied": False, "error": f"Invalid control ref '{ref}'."}
        res = self._run_cli(["invoke", norm], timeout=6.0)
        res["ref"] = norm.lstrip("@")
        res["agent_ref"] = norm
        return res

    def set_value(self, ref: str, value: str) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "fallback_needed": False, "policy_denied": False, "error": f"Invalid control ref '{ref}'."}
        res = self._run_cli(["set-value", norm, str(value)], timeout=6.0)
        res["ref"] = norm.lstrip("@")
        res["agent_ref"] = norm
        return res

    def check(self, ref: str) -> dict[str, Any]:
        norm = self.format_at_ref(ref)
        if not norm:
            return {"success": False, "fallback_needed": False, "policy_denied": False, "error": f"Invalid control ref '{ref}'."}
        res = self._run_cli(["check", norm], timeout=6.0)
        res["ref"] = norm.lstrip("@")
        res["agent_ref"] = norm
        return res

    @classmethod
    def parse_snapshot(
        cls,
        raw_text: str,
        *,
        raw_json: Any = None,
        max_items: int = 32,
    ) -> list[dict[str, Any]]:
        """Parse `agent-desktop snapshot` JSON or text lines into normalized UIA controls."""
        elements: list[dict[str, Any]] = []
        if isinstance(raw_json, dict) and isinstance(raw_json.get("elements"), list):
            raw_list = raw_json["elements"]
        elif isinstance(raw_json, list):
            raw_list = raw_json
        else:
            raw_list = []

        for idx, item in enumerate(raw_list[:max_items], 1):
            if not isinstance(item, dict):
                continue
            ref_raw = str(item.get("ref") or item.get("id") or f"e{idx}").lstrip("@")
            cid = ref_raw if ref_raw.startswith(("c", "e")) else f"c{idx}"
            bbox = item.get("bbox") or item.get("rect")
            center = item.get("center")
            if not center and isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                center = [int((bbox[0] + bbox[2]) / 2), int((bbox[1] + bbox[3]) / 2)]
            elements.append({
                "id": cid,
                "ref": cid,
                "agent_ref": f"@{ref_raw}",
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
                    "agent_ref": f"@{rid}",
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
                    "agent_ref": f"@{rid}",
                    "control_type": role,
                    "name": name[:96],
                    "bbox": None,
                    "center": None,
                })
        return elements

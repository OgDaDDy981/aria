"""
ARIA — Priority-Ordered Windows Desktop Automation Tool (v5.0)
Follows strict execution priority:
  1. Direct OS APIs & Process Control (no shell=True injection)
  2. Windows UI Automation (pywinauto UIA tree inspection, control invoke, dialog dismissal)
  3. On-demand Window-Cropped Multimodal Vision (only when UIA cannot resolve, temp screenshots deleted)
  4. Verified Low-level Keyboard/Mouse Fallback (respecting Emergency Stop & foreground checks)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import weakref
import winreg
from pathlib import Path
from typing import Any, Optional

import psutil

from config import CACHE_DIR, SCREENSHOT_TEMP_DIR
from core.lifecycle import lifecycle_manager
from memory.logger import logger
from safety.security import SideEffectCategory
from tools.agent_desktop_driver import AgentDesktopDriver
from tools.registry import ToolResult
from tools import win_pointer
from tools.window_patterns import APP_REGISTRY, TITLE_PATTERNS, find_window_by_pattern, force_activate_window

APP_CACHE_FILE = CACHE_DIR / "app_paths.json"


class DesktopAutomationTool:
    DESCRIPTION = "Windows 11 apps, UIA, settings, wallpapers, Bluetooth, theme, volume."
    CAPABILITIES = ["open_app", "close_app", "window_management", "os_settings", "wallpaper", "bluetooth_devices", "uia_controls", "som_visual_grounding", "keyboard_mouse_fallback"]
    SIDE_EFFECTS = "desktop_ui_and_process_control"
    VERIFICATION_CAPABILITIES = ["window_title_match", "process_active", "uia_tree_inspection", "som_visual_grounding"]
    SAFE_TO_RETRY = False
    ACTION_SPECS = {
        "list_windows": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True},
        "inspect_controls": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True, "required_params": ["app_name"]},
        "capture_and_read": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True},
        "som_inspect": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True},
        "open_app": {"read_only": False, "effect_category": SideEffectCategory.NAVIGATION, "safe_to_retry": True, "idempotent": True, "required_params": ["app_name"]},
        "focus_window": {"read_only": False, "effect_category": SideEffectCategory.NAVIGATION, "safe_to_retry": True, "idempotent": True, "required_params": ["app_name"]},
        "arrange_window": {"read_only": False, "effect_category": SideEffectCategory.NAVIGATION, "safe_to_retry": True, "idempotent": True, "required_params": ["arrangement"]},
        "close_app": {"read_only": False, "effect_category": SideEffectCategory.PROCESS_CONTROL, "safe_to_retry": False, "idempotent": False, "required_params": ["app_name"]},
        "click_control": {"read_only": False, "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "safe_to_retry": False, "idempotent": False, "any_of_params": [["ref", "control_id", "control_name", "name", "som_index"]]},
        "click_ref": {"read_only": False, "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "safe_to_retry": False, "idempotent": False, "any_of_params": [["ref", "control_id", "control_name", "name", "som_index"]]},
        "hover": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True},
        "drag": {"read_only": False, "effect_category": SideEffectCategory.UI_INPUT, "safe_to_retry": False, "idempotent": False},
        "scroll": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True},
        "som_click": {"read_only": False, "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "safe_to_retry": False, "idempotent": False, "required_params": ["som_index"]},
        "type_text": {"read_only": False, "effect_category": SideEffectCategory.UI_INPUT, "safe_to_retry": False, "idempotent": False, "required_params": ["content"]},
        "type_and_submit": {"read_only": False, "effect_category": SideEffectCategory.UI_INPUT, "safe_to_retry": False, "idempotent": False, "required_params": ["content"]},
        "shortcut": {"read_only": False, "effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE, "safe_to_retry": False, "idempotent": False, "required_params": ["shortcut"]},
        "dismiss_dialog": {"read_only": False, "effect_category": SideEffectCategory.UI_INPUT, "safe_to_retry": False, "idempotent": False},
        "whatsapp_message": {"read_only": False, "effect_category": SideEffectCategory.UI_INPUT, "permission_level": "ask", "risk_level": "high", "safe_to_retry": False, "idempotent": False, "required_params": ["recipient", "message"]},
        "set_wallpaper": {"read_only": False, "effect_category": SideEffectCategory.UI_INPUT, "safe_to_retry": True, "idempotent": True, "required_params": ["wallpaper"]},
        "list_wallpapers": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True},
        "list_bluetooth_devices": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True},
        "open_bluetooth_pairing": {"read_only": False, "effect_category": SideEffectCategory.NAVIGATION, "safe_to_retry": True, "idempotent": True},
        "verify_bluetooth_connection": {"read_only": True, "effect_category": SideEffectCategory.READ_ONLY, "safe_to_retry": True, "idempotent": True, "any_of_params": [["name", "content", "app_name"]]},
        "open_settings": {"read_only": False, "effect_category": SideEffectCategory.NAVIGATION, "safe_to_retry": True, "idempotent": True},
        "set_theme": {"read_only": False, "effect_category": SideEffectCategory.UI_INPUT, "safe_to_retry": True, "idempotent": True, "required_params": ["mode"]},
        "volume": {"read_only": False, "effect_category": SideEffectCategory.UI_INPUT, "safe_to_retry": False, "idempotent": False, "required_params": ["mode"]},
    }
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "open_app", "close_app", "list_windows", "focus_window",
                    "arrange_window", "inspect_controls", "click_ref", "click_control",
                    "hover", "drag", "scroll",
                    "som_inspect", "som_click",
                    "type_text", "type_and_submit", "shortcut", "dismiss_dialog",
                    "capture_and_read", "whatsapp_message",
                    "set_wallpaper", "list_wallpapers", "list_bluetooth_devices", "open_bluetooth_pairing", "verify_bluetooth_connection", "open_settings", "set_theme", "volume",
                ],
                "description": "Desktop/OS action.",
            },
            "app_name": {"type": "string", "description": "App/settings page."},
            "wallpaper": {"type": "string", "description": "Name or path."},
            "mode": {"type": "string", "description": "dark/light or mute/up/down."},
            "ref": {"type": "string", "description": "Ref ('c1')."},
            "control_id": {"type": "string", "description": "Ref id."},
            "control_name": {"type": "string", "description": "Control name."},
            "name": {"type": "string", "description": "Control name alias."},
            "target_ref": {"type": "string", "description": "Drag target."},
            "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
            "amount": {"type": "integer"},
            "x": {"type": "integer"},
            "y": {"type": "integer"},
            "from_x": {"type": "integer"},
            "from_y": {"type": "integer"},
            "url": {"type": "string"},
            "backend": {"type": "string"},
            "force": {"type": "boolean"},
            "force_som": {"type": "boolean"},
            "interaction_mode": {"type": "string", "enum": ["auto", "physical", "semantic"]},
            "som_index": {"type": "integer"},
            "content": {"type": "string"},
            "shortcut": {"type": "string"},
            "arrangement": {"type": "string", "enum": ["maximize", "minimize", "restore", "left", "right"]},
            "objective": {"type": "string"},
            "auto_som": {"type": "boolean"},
            "press_enter": {"type": "boolean"},
            "recipient": {"type": "string"},
            "message": {"type": "string"},
            "send_now": {"type": "boolean"},
        },
    }

    def __init__(
        self,
        inference_manager: Any = None,
        agent_desktop: AgentDesktopDriver | None = None,
    ) -> None:
        self.inference = inference_manager
        self._ad_driver: AgentDesktopDriver | None = agent_desktop
        self._cancel_event: Optional[threading.Event] = None
        self._pause_event: Optional[threading.Event] = None
        self._app_cache: dict[str, str] = self._load_cache()
        self._last_uia_snapshots: dict[str, dict[str, Any]] = {}
        self._last_controls: dict[str, dict[str, Any]] = {}
        self._last_som_marks: list[dict[str, Any]] = []
        try:
            self_ref = weakref.ref(self)
            lifecycle_manager.register_shutdown_hook(
                f"desktop_automation:{id(self)}",
                lambda r=self_ref: (r().shutdown() if r() is not None else None),
                priority=24,
                idle_reclaim=True,
                lease_key="desktop",
            )
        except Exception:
            pass

    def shutdown(self) -> dict[str, Any]:
        """Release cached UIA/driver desktop automation state cleanly on shutdown or idle reclaim."""
        self._last_uia_snapshots.clear()
        self._last_controls.clear()
        self._last_som_marks.clear()
        if self._ad_driver is not None:
            try:
                self._ad_driver.shutdown()
            except Exception:
                pass
        return {"desktop_released": True}

    def _get_agent_desktop(self) -> AgentDesktopDriver | None:
        if self._ad_driver is None:
            self._ad_driver = AgentDesktopDriver()
        return self._ad_driver

    def _should_use_agent_desktop(self, params: dict[str, Any] | None = None) -> bool:
        if params and str(params.get("backend") or "").lower() == "pywinauto":
            return False
        drv = self._get_agent_desktop()
        return bool(drv is not None and drv.is_available())

    @staticmethod
    def _load_cache() -> dict[str, str]:
        if APP_CACHE_FILE.exists():
            try:
                return json.loads(APP_CACHE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def _save_cache(self) -> None:
        try:
            APP_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            APP_CACHE_FILE.write_text(json.dumps(self._app_cache, indent=2), encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def _allow_physical_desktop(params: dict[str, Any]) -> bool:
        tmeta = params.get("_trusted_meta") or {}
        if str(tmeta.get("execution_mode") or "").lower().strip() == "background":
            return False
        if tmeta.get("allow_physical_input") is False:
            return False
        imode = str(params.get("interaction_mode") or "auto").lower().strip()
        if imode in ("semantic", "semantic_uia", "uia_only"):
            return False
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if lifecycle_manager.is_shutting_down:
            return ToolResult(success=False, error="ARIA is shutting down.")
        action = str(params.get("action") or "open_app").lower().strip()
        dispatch = {
            "open_app": self._open_app,
            "close_app": self._close_app,
            "list_windows": self._list_windows,
            "focus_window": self._focus_window,
            "arrange_window": self._arrange_window,
            "inspect_controls": self._inspect_controls,
            "click_ref": self._click_ref,
            "click_control": self._click_control,
            "hover": self._hover,
            "drag": self._drag,
            "scroll": self._scroll,
            "som_inspect": self._som_inspect,
            "som_click": self._som_click,
            "type_text": self._type_text,
            "type_and_submit": self._type_and_submit,
            "shortcut": self._send_shortcut,
            "dismiss_dialog": self._dismiss_dialog,
            "capture_and_read": self._capture_and_read,
            "whatsapp_message": self._whatsapp_message,
            "set_wallpaper": self._set_wallpaper,
            "list_wallpapers": self._list_wallpapers,
            "list_bluetooth_devices": self._list_bluetooth_devices,
            "open_bluetooth_pairing": self._open_bluetooth_pairing,
            "verify_bluetooth_connection": self._verify_bluetooth_connection,
            "open_settings": self._open_settings,
            "set_theme": self._set_theme,
            "volume": self._volume,
        }
        handler = dispatch.get(action)
        if not handler:
            return ToolResult(success=False, error=f"Unsupported desktop action: '{action}'")
        with lifecycle_manager.dependency_lease("desktop", owner=f"desktop:{action}"):
            return handler(params)

    # ── App Discovery (Safe Registry + Win32 COM Shortcuts, NO PowerShell) ────

    def _resolve_shortcut_target(self, lnk_path: str) -> str | None:
        try:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
            shortcut = shell.CreateShortCut(lnk_path)
            target = shortcut.Targetpath
            if target and os.path.exists(target):
                return target
        except Exception:
            pass
        return None

    def _lookup_app_paths_registry(self, exe_name: str) -> str | None:
        """Resolve an executable via HKLM/HKCU Windows App Paths (strips quotes & avoids .exe.exe)."""
        raw = str(exe_name or "").strip().strip('"')
        if not raw or "\\" in raw or "/" in raw or ":" in raw:
            return None
        cand_file = raw if raw.lower().endswith((".exe", ".msc")) else f"{raw}.exe"
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{cand_file}") as k:
                    val = str(winreg.QueryValue(k, None) or "").strip().strip('"')
                    if val and os.path.exists(val):
                        return val
            except OSError:
                continue
        return None

    def _resolve_app_executable(self, app_name: str) -> str:
        key = app_name.lower().strip()
        mapped = str(APP_REGISTRY.get(key) or "").strip()
        if mapped:
            low_mapped = mapped.lower()
            if ":" in mapped or low_mapped.startswith("shell:"):
                return mapped
            if os.path.exists(mapped):
                return mapped
            if key in self._app_cache and os.path.exists(self._app_cache[key]):
                return self._app_cache[key]
            found_which = shutil.which(mapped)
            if found_which and os.path.exists(found_which):
                self._app_cache[key] = found_which
                self._save_cache()
                return found_which
            found_reg = self._lookup_app_paths_registry(mapped)
            if found_reg:
                self._app_cache[key] = found_reg
                self._save_cache()
                try:
                    from memory.database import db
                    db.save_env_hint("app_path", key, f"App '{app_name}' resolves from App Paths '{found_reg}'", metadata={"exe": found_reg})
                except Exception:
                    pass
                return found_reg
        if os.path.exists(app_name):
            return app_name
        if key in self._app_cache and os.path.exists(self._app_cache[key]):
            return self._app_cache[key]
        found_direct = shutil.which(key)
        if found_direct and os.path.exists(found_direct):
            self._app_cache[key] = found_direct
            self._save_cache()
            return found_direct

        # Search Start Menu .lnk safely via win32com with word-boundary scoring
        start_dirs = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs"),
        ]
        best_lnk: tuple[int, str] = (0, "")
        for sd in start_dirs:
            if not sd.is_dir():
                continue
            for lnk in sd.rglob("*.lnk"):
                stem_l = lnk.stem.lower()
                sc = 100 if stem_l == key else (80 - abs(len(stem_l) - len(key)) if re.search(rf"\b{re.escape(key)}\b", stem_l) else (40 if key in stem_l else 0))
                if sc > best_lnk[0]:
                    target = self._resolve_shortcut_target(str(lnk))
                    if target:
                        best_lnk = (sc, target)
        if best_lnk[0] >= 40 and best_lnk[1]:
            target = best_lnk[1]
            self._app_cache[key] = target
            self._save_cache()
            try:
                from memory.database import db
                db.save_env_hint("app_path", key, f"App '{app_name}' launches reliably from '{target}'", metadata={"exe": target})
            except Exception:
                pass
            return target

        # Search Registry App Paths by user-supplied key name as well
        found_reg_key = self._lookup_app_paths_registry(key)
        if found_reg_key:
            self._app_cache[key] = found_reg_key
            self._save_cache()
            try:
                from memory.database import db
                db.save_env_hint("app_path", key, f"App '{app_name}' resolves from App Paths '{found_reg_key}'", metadata={"exe": found_reg_key})
            except Exception:
                pass
            return found_reg_key

        # Search installed Windows Store / AppX / StartApps (cached, launched via shell:AppsFolder)
        try:
            from tools.windows_system import discover_appx_app
            appx_uri = discover_appx_app(app_name)
            if appx_uri:
                self._app_cache[key] = appx_uri
                self._save_cache()
                return appx_uri
        except Exception:
            pass

        if mapped:
            return mapped
        return f"{key}.exe" if not key.endswith(".exe") and ":" not in key else key

    def _set_wallpaper(self, params: dict[str, Any]) -> ToolResult:
        from tools.windows_system import set_wallpaper
        query = str(params.get("wallpaper") or params.get("content") or params.get("app_name") or "").strip()
        if not query:
            return ToolResult(success=False, error="wallpaper name or file path is required.")
        res = set_wallpaper(query)
        if not res.get("success"):
            return ToolResult(success=False, error=str(res.get("error") or "Failed to set wallpaper."), data=res)
        ok_v = bool(res.get("verified"))
        msg = (
            f"Applied desktop wallpaper **{res['name']}** (`{res['path']}`)"
            + (" and verified via Windows Registry." if ok_v else " (SystemParametersInfoW succeeded; readback differed).")
        )
        return ToolResult(
            success=True,
            output=msg,
            data={**res, "changed": True, "state_changed": True, "evidence_level": "os_state_verified" if ok_v else "os_api_called"},
            verified=ok_v,
            verification_summary=f"Wallpaper set to {res['name']} ({res['path']}).",
        )

    def _list_wallpapers(self, params: dict[str, Any]) -> ToolResult:
        from tools.windows_system import get_current_wallpaper, list_available_wallpapers
        items = list_available_wallpapers()
        cur = get_current_wallpaper()
        themes = [it for it in items if it["source"] == "windows_theme"]
        others = [it for it in items if it["source"] != "windows_theme"][:25]
        lines = [f"Current wallpaper: {cur or '(unknown)'}"]
        if themes:
            lines.append("Windows Themes: " + ", ".join(it["name"] for it in themes))
        if others:
            lines.append("Other wallpapers/images: " + ", ".join(f"{it['name']} ({it['source']})" for it in others))
        return ToolResult(
            success=True,
            output="\n".join(lines),
            data={"current": cur, "themes": themes, "wallpapers": items[:50], "count": len(items), "evidence_level": "observed"},
            verified=True,
            verification_summary=f"Found {len(items)} wallpapers/themes.",
        )

    def _list_bluetooth_devices(self, params: dict[str, Any]) -> ToolResult:
        from tools.windows_system import list_bluetooth_devices
        res = list_bluetooth_devices()
        if not res.get("success"):
            return ToolResult(success=False, error=str(res.get("error") or "Bluetooth query failed."), data=res)
        adapters = list(res.get("adapters") or [])
        devices = list(res.get("devices") or [])
        connected = [d for d in devices if d.get("connected")]
        disconnected = [d for d in devices if not d.get("connected")]
        lines = []
        if adapters:
            lines.append("Bluetooth adapter(s): " + ", ".join(f"{a['name']} ({a['status']})" for a in adapters))
        else:
            lines.append("Bluetooth adapter(s): none reported")
        if connected:
            lines.append("Connected (paired) devices: " + ", ".join(f"{d['name']} (connected)" for d in connected))
        else:
            lines.append("Connected (paired) devices: none")
        if disconnected:
            lines.append("Paired (disconnected) devices: " + ", ".join(f"{d['name']} ({d['status']})" for d in disconnected))
        else:
            lines.append("Paired (disconnected) devices: none")
        lines.append("Nearby unpaired devices: not scanned automatically (use open_bluetooth_pairing / ms-settings:bluetooth -> Add device -> Bluetooth).")
        if res.get("note"):
            lines.append(f"Note: {res['note']}")
        return ToolResult(
            success=True,
            output="\n".join(lines),
            data={**res, "evidence_level": "observed"},
            verified=True,
            verification_summary=f"Found {len(connected)} connected and {len(disconnected)} disconnected paired Bluetooth device(s), {len(adapters)} adapter(s).",
        )

    def _open_bluetooth_pairing(self, params: dict[str, Any]) -> ToolResult:
        from tools.windows_system import open_bluetooth_pairing
        res = open_bluetooth_pairing()
        if not res.get("success"):
            return ToolResult(success=False, error=str(res.get("error") or "Failed to open Bluetooth settings."), data=res)
        return ToolResult(
            success=True,
            output=str(res.get("note") or "Opened Windows Bluetooth discovery & pairing settings (ms-settings:bluetooth)."),
            data={**res, "evidence_level": "navigation_issued"},
            verified=True,
            verification_summary="Opened Windows Settings Bluetooth pairing UI (ms-settings:bluetooth); complete pairing there then run verify_bluetooth_connection.",
        )

    def _verify_bluetooth_connection(self, params: dict[str, Any]) -> ToolResult:
        from tools.windows_system import verify_bluetooth_connection
        dev_name = str(params.get("name") or params.get("content") or params.get("app_name") or "").strip()
        res = verify_bluetooth_connection(dev_name)
        if not res.get("success"):
            return ToolResult(success=False, error=str(res.get("error") or "Bluetooth verification failed."), data=res)
        state = str(res.get("connection_state") or "unknown")
        is_conn = bool(res.get("connected"))
        matches = list(res.get("matches") or [])
        names_s = ", ".join(str(m.get("name") or "") for m in matches) or dev_name
        if is_conn:
            msg = f"Verified Bluetooth device '{names_s}' is paired AND connected."
        elif res.get("paired"):
            msg = f"Device '{names_s}' is paired in Windows, but currently disconnected (connection_state=paired_disconnected)."
        else:
            msg = f"Device '{dev_name}' is not paired in Windows yet. Use open_bluetooth_pairing to scan and pair."
        return ToolResult(
            success=is_conn,
            output=msg,
            error="" if is_conn else msg,
            data={**res, "evidence_level": "observed"},
            verified=is_conn,
            verification_summary=f"Bluetooth '{dev_name}' state={state}.",
        )

    def _open_settings(self, params: dict[str, Any]) -> ToolResult:
        from tools.windows_system import resolve_settings_uri
        page = str(params.get("app_name") or params.get("content") or params.get("mode") or "settings").strip()
        uri = resolve_settings_uri(page)
        res = self._open_app({**params, "app_name": uri})
        if res.success and uri.startswith("ms-settings:"):
            try:
                time.sleep(0.45)
                insp = self._inspect_controls({"app_name": "Settings", "auto_som": False, "backend": params.get("backend")})
                if insp.success and insp.output:
                    res.output = f"{res.output}\n{insp.output}"
                    d_insp = insp.data if isinstance(insp.data, dict) else {}
                    res.data = {
                        **(res.data or {}),
                        "controls": d_insp.get("controls", []),
                        "elements": d_insp.get("elements", []),
                        "labeled_control_count": d_insp.get("labeled_control_count", 0),
                    }
            except Exception:
                pass
        return res

    def _set_theme(self, params: dict[str, Any]) -> ToolResult:
        from tools.windows_system import set_windows_theme
        mode = str(params.get("mode") or params.get("content") or "").strip().lower()
        res = set_windows_theme(mode)
        if not res.get("success"):
            return ToolResult(success=False, error=str(res.get("error") or "Failed to set theme."), data=res)
        ok_v = bool(res.get("verified"))
        return ToolResult(
            success=True,
            output=f"Switched Windows theme to **{res['mode']} mode**" + (" and verified via registry." if ok_v else "."),
            data={**res, "changed": True, "state_changed": True, "evidence_level": "os_state_verified" if ok_v else "os_api_called"},
            verified=ok_v,
            verification_summary=f"Windows theme set to {res['mode']}.",
        )

    def _volume(self, params: dict[str, Any]) -> ToolResult:
        from tools.windows_system import adjust_system_volume
        mode = str(params.get("mode") or params.get("direction") or "toggle_mute").strip().lower()
        steps = int(params.get("amount") or 5)
        res = adjust_system_volume(mode, steps=steps)
        if not res.get("success"):
            return ToolResult(success=False, error=str(res.get("error") or "Volume action failed."), data=res)
        return ToolResult(
            success=True,
            output=f"Sent Windows volume action `{res['action']}` ({res['steps']} step(s)). {res['note']}",
            data={**res, "changed": True},
            verified=False,
            verification_summary="Media volume key issued (hardware scalar level not queried).",
        )

    def _open_app(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        if not app_name:
            return ToolResult(success=False, error="app_name is required.")

        # Resolve known aliases (e.g. 'settings' -> 'ms-settings:', 'control panel' -> 'control.exe', 'personalizer' -> 'ms-settings:personalization-background')
        # BEFORE calling agent-desktop or subprocess so OS deep links never fail with WinError 2.
        from tools.windows_system import is_safe_windows_protocol
        low_app = app_name.lower()
        mapped_alias = APP_REGISTRY.get(low_app, "")
        exe_candidate = mapped_alias or app_name
        is_protocol = is_safe_windows_protocol(exe_candidate) or exe_candidate.lower().startswith(("shell:appsfolder\\", "shell:recyclebinfolder"))
        tmeta = params.get("_trusted_meta") if isinstance(params.get("_trusted_meta"), dict) else {}
        cand_url = str(params.get("url") or tmeta.get("launch_url") or "").strip()
        is_browser_app = any(b in low_app for b in ("chrome", "edge", "msedge", "brave", "firefox"))
        launch_url = cand_url if (is_browser_app and cand_url.lower().startswith(("http://", "https://")) and not any(c in cand_url for c in ("\n", "\r", '"'))) else ""
        if not is_protocol and not launch_url and self._should_use_agent_desktop(params):
            drv = self._get_agent_desktop()
            assert drv is not None
            ad_res = drv.launch(app_name, activate=True, headed=True)
            if ad_res.get("success"):
                obs_state = self._capture_desktop_state_ad(drv, app_name)
                if not obs_state.get("success"):
                    time.sleep(0.55)
                    obs_state = self._capture_desktop_state_ad(drv, app_name)
                ctrl_block = obs_state["controls_text"]
                lbl_cnt = int(obs_state.get("labeled_count") or 0)
                if lbl_cnt == 0:
                    ctrl_block += "\n[HINT: 0 accessible UI controls found. Call som_inspect or capture_and_read to inspect visually instead of typing blindly.]"
                return ToolResult(
                    success=True,
                    output=f"Launched '{app_name}' via agent-desktop (changed=True)\n{ctrl_block}",
                    data={
                        "app_name": app_name,
                        "backend": "agent-desktop",
                        "process_active": True,
                        "changed": True,
                        "state_changed": True,
                        "window_id": obs_state.get("window_id", ""),
                        "window_title": obs_state.get("window_title", ""),
                        "snapshot_id": obs_state["snapshot_id"],
                        "controls": obs_state["controls"],
                        "elements": obs_state["elements"],
                        "labeled_control_count": lbl_cnt,
                        "needs_visual_grounding": lbl_cnt == 0,
                        "evidence_level": "app_state_achieved",
                    },
                    context_updates={"last_app_name": app_name, "last_app_window_title": obs_state.get("window_title", "")},
                    verified=bool(obs_state.get("success") or find_window_by_pattern(app_name) is not None),
                    verification_summary=f"Launched '{app_name}' via agent-desktop.",
                )
            if ad_res.get("policy_denied"):
                return ToolResult(success=False, error=str(ad_res.get("error") or "Access denied launching app."), data={"policy_denied": True})
            if not ad_res.get("fallback_needed"):
                logger.warning(f"agent-desktop launch returned '{ad_res.get('error')}'; falling back cleanly to Win32.", "DESKTOP")
        exe = exe_candidate if is_protocol else self._resolve_app_executable(app_name)
        is_protocol = is_protocol or is_safe_windows_protocol(exe) or exe.lower().startswith(("shell:appsfolder\\", "shell:recyclebinfolder"))
        can_popen_direct = bool(exe and not is_protocol and (os.path.exists(exe) or shutil.which(exe)))
        eff_launch_url = launch_url if can_popen_direct else ""
        if launch_url and not can_popen_direct and not is_protocol:
            logger.warning(f"Resolved exe '{exe}' for '{app_name}' is not directly addressable for Popen; falling back to ShellExecute without URL arg.", "DESKTOP")
        logger.info(f"Launching '{app_name}' -> {exe}" + (f" [url={eff_launch_url}]" if eff_launch_url else ""), "DESKTOP")
        pid = 0
        try:
            if eff_launch_url and not is_protocol:
                raise OSError("Launch browser directly with URL argument")
            os.startfile(exe)
        except Exception as start_err:
            if is_protocol:
                return ToolResult(success=False, error=f"Could not open Windows protocol '{exe}': {start_err}")
            try:
                base_flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
                flags = lifecycle_manager.create_breakaway_flags(base_flags)
                launch_cmd = [exe, eff_launch_url] if eff_launch_url else [exe]
                try:
                    proc = subprocess.Popen(
                        launch_cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        stdin=subprocess.DEVNULL,
                        close_fds=True,
                        creationflags=flags,
                    )
                except OSError:
                    proc = subprocess.Popen(
                        launch_cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        stdin=subprocess.DEVNULL,
                        close_fds=True,
                        creationflags=base_flags,
                    )
                pid = proc.pid
            except Exception as e:
                return ToolResult(success=False, error=f"Could not launch '{app_name}' ({exe}): {e} ({start_err})")

        # Verify window appears (or process exists for UWP / protocol deep links)
        proto_hints = {
            "ms-settings:": ("settings", "systemsettings"),
            "ms-clock:": ("clock", "wintime"),
            "calculator:": ("calculator", "calc"),
            "ms-calculator:": ("calculator", "calc"),
            "windowsdefender:": ("security", "sechealthui"),
            "ms-windows-store:": ("store", "winstore"),
            "ms-photos:": ("photos", "photos"),
            "ms-screenclip:": ("snip", "screenclip"),
            "microsoft.windows.camera:": ("camera", "windowscamera"),
            "control.exe": ("control panel", "explorer"),
            "devmgmt.msc": ("device manager", "mmc"),
        }
        exe_low = exe.lower()
        win_pattern, target_stem = next(
            ((wp, ps) for pfx, (wp, ps) in proto_hints.items() if exe_low.startswith(pfx) or low_app.startswith(pfx)),
            (app_name, Path(exe).stem.lower() if ":" not in exe else low_app),
        )
        deadline = time.time() + (5.0 if is_protocol else 12.0)
        win_title = ""
        proc_found = False
        while time.time() < deadline:
            if self._cancel_event and self._cancel_event.is_set():
                return ToolResult(success=False, error="Cancelled while waiting for application window.")
            w = find_window_by_pattern(win_pattern)
            if w:
                win_title = w.title
                force_activate_window(w)
                break
            time.sleep(0.35)

        if not win_title:
            for p in psutil.process_iter(["name"]):
                try:
                    pname = (p.info["name"] or "").lower()
                    if (target_stem and target_stem in pname) or (not is_protocol and low_app in pname):
                        proc_found = True
                        break
                except Exception:
                    pass

        if not proc_found and not win_title:
            return ToolResult(
                success=False,
                error=f"Launched '{app_name}' but could not verify active window or running process.",
            )

        return ToolResult(
            success=True,
            output=f"Launched and verified '{app_name}'" + (f" (window: '{win_title}')" if win_title else " (process active)"),
            data={"app_name": app_name, "exe": exe, "pid": pid, "window_title": win_title, "process_active": bool(proc_found or win_title), "evidence_level": "app_state_achieved"},
            context_updates={"last_app_name": app_name, "last_app_window_title": win_title},
            verified=True,
            verification_summary=f"Verified '{app_name}' window/process active.",
        )

    def _close_app(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        if not app_name:
            return ToolResult(success=False, error="app_name is required.")
        exe = APP_REGISTRY.get(app_name.lower(), app_name)
        target_stem = Path(exe).stem.lower().rstrip(":")
        app_stem = Path(app_name).stem.lower().rstrip(":")

        critical_os_stems = {
            "explorer", "svchost", "csrss", "lsass", "winlogon", "dwm",
            "services", "smss", "wininit", "system", "registry", "fontdrvhost",
            "sihost", "taskmgr", "searchhost", "startmenuexperiencehost",
            "shellexperiencehost", "msedgewebview2", "ctfmon", "audiodg",
        }
        if target_stem in critical_os_stems or app_stem in critical_os_stems:
            return ToolResult(
                success=False,
                error=f"Refusing to terminate critical OS/shell process '{app_name}'.",
                data={"blocked_critical_process": True, "evidence_level": "none"},
            )

        force = bool(params.get("force", False))
        multi_window_stems = {"chrome", "msedge", "firefox", "brave", "opera", "winword", "excel", "powerpnt"}
        ad_closed = False
        if self._should_use_agent_desktop(params):
            drv = self._get_agent_desktop()
            if drv is not None:
                res_c = drv.close_app(app_name, force=force)
                ad_closed = bool(res_c.get("success"))
                if ad_closed:
                    time.sleep(0.25)

        if ad_closed:
            return ToolResult(
                success=True,
                output=f"Closed '{app_name}' gracefully via agent-desktop.",
                data={"terminated": 1, "backend": "agent-desktop", "evidence_level": "consequential_completed"},
                verified=True,
            )

        if (target_stem in multi_window_stems or app_stem in multi_window_stems) and not force:
            return ToolResult(
                success=False,
                error=(
                    f"Refusing to force-kill all '{app_name}' processes/windows indiscriminately "
                    "(may close unsaved work or other open tabs). Pass force=True only after explicit confirmation."
                ),
                data={"multi_window_warning": True, "evidence_level": "none"},
            )

        terminated_procs = []
        protected_pids = {os.getpid(), os.getppid()}
        try:
            cur_proc = psutil.Process(os.getpid())
            for anc in cur_proc.parents():
                protected_pids.add(int(anc.pid))
        except Exception:
            pass
        allowed_stems = {s for s in (target_stem, app_stem) if s and s not in critical_os_stems}
        for p in psutil.process_iter(["pid", "name"]):
            try:
                pid = int(p.info["pid"])
                if pid in protected_pids:
                    continue
                pname = (p.info["name"] or "").lower()
                pstem = Path(pname).stem.lower()
                if pstem in critical_os_stems:
                    continue
                if pstem in allowed_stems:
                    p.terminate()
                    terminated_procs.append(p)
            except Exception:
                pass
        if terminated_procs:
            gone, alive = psutil.wait_procs(terminated_procs, timeout=2.0)
            all_closed = len(alive) == 0
            return ToolResult(
                success=all_closed,
                output=f"Closed {len(gone)} process(es) for '{app_name}'." + (f" ({len(alive)} still alive)" if alive else ""),
                error="" if all_closed else f"{len(alive)} process(es) for '{app_name}' did not terminate within timeout.",
                data={"terminated": len(gone), "still_alive": [p.pid for p in alive], "evidence_level": "consequential_completed" if all_closed else "input_issued"},
                verified=all_closed,
            )
        return ToolResult(success=False, error=f"No running process found matching '{app_name}'.")

    def _list_windows(self, params: dict[str, Any]) -> ToolResult:
        if self._should_use_agent_desktop(params):
            drv = self._get_agent_desktop()
            assert drv is not None
            ad_wins = drv.list_windows()
            if ad_wins.get("success"):
                raw_data = ad_wins.get("data")
                win_items = (
                    raw_data.get("data")
                    if isinstance(raw_data, dict) and isinstance(raw_data.get("data"), list)
                    else (
                        raw_data.get("windows", raw_data.get("items", []))
                        if isinstance(raw_data, dict)
                        else (raw_data if isinstance(raw_data, list) else [])
                    )
                )
                lines = []
                for w in win_items[:25]:
                    if isinstance(w, dict):
                        lines.append(f"- {w.get('title') or w.get('name') or 'Window'}")
                    else:
                        lines.append(f"- {w}")
                out_s = "\n".join(lines) or ad_wins.get("output") or "(no visible windows)"
                return ToolResult(
                    success=True,
                    output=out_s,
                    data={"windows": win_items[:25], "backend": "agent-desktop", "evidence_level": "observed"},
                    verified=True,
                )
        try:
            import pygetwindow as gw
            wins = []
            for w in gw.getAllWindows():
                if w.visible and w.title and w.width > 50 and w.height > 50:
                    wins.append({"title": w.title, "left": w.left, "top": w.top, "width": w.width, "height": w.height, "active": bool(w.isActive)})
            lines = [f"- {'[ACTIVE] ' if w['active'] else ''}{w['title']} ({w['width']}x{w['height']})" for w in wins[:25]]
            return ToolResult(success=True, output="\n".join(lines) or "(no visible windows)", data={"windows": wins[:25], "evidence_level": "observed"}, verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to list windows: {e}")

    def _focus_window(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        if not app_name:
            return ToolResult(success=False, error="app_name is required.")
        if self._should_use_agent_desktop(params):
            drv = self._get_agent_desktop()
            if drv is not None:
                fw = drv.focus_window(app_name=app_name, headed=True)
                if fw.get("success"):
                    resolved = drv.resolve_window(app_name) or {}
                    title = str(resolved.get("title") or app_name)
                    return ToolResult(
                        success=True,
                        output=f"Focused window: '{title}'",
                        data={"window_title": title, "window_id": resolved.get("id", ""), "backend": "agent-desktop", "state_changed": True, "evidence_level": "app_state_achieved"},
                        verified=True,
                    )
        w = find_window_by_pattern(app_name)
        if not w:
            return ToolResult(success=False, error=f"Window for '{app_name}' not found.")
        ok = force_activate_window(w) and self._verify_foreground_window(w, timeout=0.8)
        return ToolResult(
            success=ok,
            output=f"Focused window: '{w.title}'" if ok else f"Failed to activate '{w.title}'",
            data={"window_title": w.title, "state_changed": bool(ok), "evidence_level": "app_state_achieved" if ok else "input_issued"},
            verified=bool(ok),
        )

    def _hover(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        raw_ref = str(params.get("control_id") or params.get("ref") or "").strip().strip("[]").lstrip("@")
        ctrl_id = raw_ref.split(":")[-1] if ":" in raw_ref else raw_ref
        cached = self._last_controls.get(ctrl_id) if ctrl_id else None
        tx = params.get("x")
        ty = params.get("y")
        if (tx is None or ty is None) and cached and isinstance(cached.get("center"), (list, tuple)) and len(cached["center"]) >= 2:
            tx, ty = int(cached["center"][0]), int(cached["center"][1])
        allow_phys = self._allow_physical_desktop(params)
        if app_name:
            w = find_window_by_pattern(app_name)
            if w and allow_phys and not self._verify_foreground_window(w):
                return ToolResult(success=False, error=f"Could not focus '{app_name}' before hover.")
        if allow_phys and tx is not None and ty is not None:
            ok_mv, cur_meta = self._smooth_move_cursor(int(tx), int(ty), duration=0.22, steps=12)
            if not ok_mv:
                return ToolResult(success=False, error="Cancelled during desktop hover movement.", data={"cursor_action": cur_meta})
            return ToolResult(
                success=True,
                output=f"Hovered cursor @({tx},{ty}) over '{(cached or {}).get('name') or app_name or 'target'}'.",
                data={
                    "control_id": ctrl_id,
                    "interaction_mode": "physical_win32",
                    "os_cursor_moved": bool(cur_meta.get("os_cursor_moved")),
                    "os_cursor_verified": bool(cur_meta.get("os_cursor_verified")),
                    "cursor_action": cur_meta,
                },
                verified=bool(cur_meta.get("os_cursor_verified") or cur_meta.get("moved")),
            )
        if self._should_use_agent_desktop(params) and ctrl_id:
            drv = self._get_agent_desktop()
            assert drv is not None
            ad_ref = str((cached or {}).get("agent_ref") or f"@{ctrl_id}")
            hv = drv.hover(ad_ref, headed=allow_phys)
            return ToolResult(
                success=bool(hv.get("success")),
                output=f"Hovered [{ad_ref}] via agent-desktop." if hv.get("success") else "",
                error=str(hv.get("error") or ""),
                data={"control_id": ctrl_id, "os_cursor_moved": bool(allow_phys and hv.get("success")), "interaction_mode": "physical_win32" if allow_phys else "semantic_uia"},
                verified=bool(hv.get("success")),
            )
        return ToolResult(success=False, error="Provide control_id or x,y coordinates for hover.")

    def _drag(self, params: dict[str, Any]) -> ToolResult:
        if self._cancel_event and self._cancel_event.is_set():
            return ToolResult(success=False, error="Cancelled before drag.")
        app_name = str(params.get("app_name") or "").strip()
        src_id = str(params.get("control_id") or params.get("ref") or "").strip().strip("[]").lstrip("@").split(":")[-1]
        dst_id = str(params.get("target_ref") or "").strip().strip("[]").lstrip("@").split(":")[-1]
        src_meta = self._last_controls.get(src_id) if src_id else None
        dst_meta = self._last_controls.get(dst_id) if dst_id else None
        sx = params.get("from_x", (src_meta or {}).get("center", [None, None])[0] if isinstance((src_meta or {}).get("center"), (list, tuple)) else None)
        sy = params.get("from_y", (src_meta or {}).get("center", [None, None])[1] if isinstance((src_meta or {}).get("center"), (list, tuple)) else None)
        dx = params.get("x", (dst_meta or {}).get("center", [None, None])[0] if isinstance((dst_meta or {}).get("center"), (list, tuple)) else None)
        dy = params.get("y", (dst_meta or {}).get("center", [None, None])[1] if isinstance((dst_meta or {}).get("center"), (list, tuple)) else None)
        if app_name:
            w = find_window_by_pattern(app_name)
            if not w:
                return ToolResult(success=False, error=f"Window '{app_name}' not found for drag.")
            if not self._verify_foreground_window(w):
                return ToolResult(success=False, error=f"Could not verify foreground focus on '{w.title}' before drag.")
        if sx is not None and sy is not None and dx is not None and dy is not None:
            ok_d, meta = win_pointer.drag_os_cursor(
                int(sx), int(sy), int(dx), int(dy),
                duration=0.35,
                cancel_event=self._cancel_event,
                pause_event=self._pause_event,
            )
            return ToolResult(
                success=ok_d,
                output=f"Dragged cursor from ({sx},{sy}) to ({dx},{dy})." if ok_d else "",
                error="" if ok_d else str(meta.get("aborted") or "Drag failed."),
                data={"interaction_mode": "physical_win32", "os_cursor_moved": ok_d, "cursor_action": meta, "state_changed": ok_d},
                verified=ok_d,
            )
        if self._should_use_agent_desktop(params) and src_id and dst_id:
            drv = self._get_agent_desktop()
            assert drv is not None
            dr = drv.drag(
                from_ref=str((src_meta or {}).get("agent_ref") or f"@{src_id}"),
                to_ref=str((dst_meta or {}).get("agent_ref") or f"@{dst_id}"),
                headed=True,
            )
            return ToolResult(
                success=bool(dr.get("success")),
                output=f"Dragged [{src_id}] -> [{dst_id}] via agent-desktop." if dr.get("success") else "",
                error=str(dr.get("error") or ""),
                data={"backend": "agent-desktop", "state_changed": bool(dr.get("success")), "os_cursor_moved": bool(dr.get("success")), "interaction_mode": "physical_win32"},
                verified=bool(dr.get("success")),
            )
        return ToolResult(success=False, error="Provide valid source and target controls/coordinates for drag.")

    def _scroll(self, params: dict[str, Any]) -> ToolResult:
        if self._cancel_event and self._cancel_event.is_set():
            return ToolResult(success=False, error="Cancelled before scroll.")
        app_name = str(params.get("app_name") or "").strip()
        direction = str(params.get("direction") or "down").lower().strip()
        amount = max(1, min(20, int(params.get("amount") or 5)))
        tx = params.get("x")
        ty = params.get("y")
        if (tx is None or ty is None) and app_name:
            w = find_window_by_pattern(app_name)
            if not w:
                return ToolResult(success=False, error=f"Window '{app_name}' not found for scroll.")
            if not self._verify_foreground_window(w):
                return ToolResult(success=False, error=f"Could not verify foreground focus on '{w.title}' before scroll.")
            tx = int(getattr(w, "left", 0) + max(40, getattr(w, "width", 400) // 2))
            ty = int(getattr(w, "top", 0) + max(40, getattr(w, "height", 400) // 2))
        if tx is None or ty is None:
            pos = win_pointer.get_os_cursor_pos()
            if pos is None:
                return ToolResult(success=False, error="Could not determine cursor position for scroll; specify x and y.")
            tx, ty = pos
        dy_val = amount if direction == "up" else (-amount if direction == "down" else 0)
        dx_val = -amount if direction == "left" else (amount if direction == "right" else 0)
        if self._should_use_agent_desktop(params):
            drv = self._get_agent_desktop()
            assert drv is not None
            rs = drv.scroll(int(tx), int(ty), dy=dy_val, dx=dx_val, headed=True)
            if rs.get("success"):
                post = self._capture_desktop_state_ad(drv, app_name) if app_name else {"controls": [], "elements": [], "controls_text": "", "changed": True}
                return ToolResult(
                    success=True,
                    output=f"Scrolled {direction} ({amount} lines) @({tx},{ty})." + (f"\n{post['controls_text']}" if post.get("controls_text") else ""),
                    data={"direction": direction, "x": int(tx), "y": int(ty), "backend": "agent-desktop", "state_changed": True, "controls": post.get("controls", []), "elements": post.get("elements", [])},
                    verified=True,
                )
        try:
            import pyautogui
            ok_mv, cur_meta = self._smooth_move_cursor(int(tx), int(ty), duration=0.18, steps=10)
            if not ok_mv:
                return ToolResult(success=False, error="Cancelled during scroll cursor positioning.")
            pyautogui.scroll(dy_val * 120 if dy_val else 0)
            return ToolResult(success=True, output=f"Scrolled {direction} ({amount} ticks) @({tx},{ty}).", data={"direction": direction, "cursor_action": cur_meta, "state_changed": True}, verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Desktop scroll failed: {e}")

    def _arrange_window(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        mode = str(params.get("arrangement") or "maximize").lower()
        w = find_window_by_pattern(app_name) if app_name else None
        if not w:
            try:
                import pygetwindow as gw
                w = gw.getActiveWindow()
            except Exception:
                w = None
        if not w:
            return ToolResult(success=False, error="Target window not found.")
        try:
            force_activate_window(w)
            state_ok = True
            if mode == "maximize":
                w.maximize()
                state_ok = bool(getattr(w, "isMaximized", True))
            elif mode == "minimize":
                w.minimize()
                state_ok = bool(getattr(w, "isMinimized", True))
            elif mode == "restore":
                w.restore()
                state_ok = not bool(getattr(w, "isMinimized", False))
            elif mode in ("left", "right"):
                import pyautogui
                sw, sh = pyautogui.size()
                if getattr(w, "isMaximized", False):
                    w.restore()
                w.resizeTo(sw // 2, sh - 48)
                w.moveTo(0 if mode == "left" else sw // 2, 0)
            return ToolResult(
                success=True,
                output=f"Arranged '{w.title}' -> {mode}",
                data={"window_title": w.title, "arrangement": mode, "state_changed": state_ok, "evidence_level": "app_state_achieved" if state_ok else "input_issued"},
                verified=state_ok,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Window arrangement failed: {e}")

    # ── Priority 4: Windows UI Automation (pywinauto UIA) ─────────────────────

    @staticmethod
    def _verify_foreground_window(gw_win: Any, *, timeout: float = 1.2) -> bool:
        """Confirm that gw_win actually holds Win32 keyboard focus before issuing UI input."""
        if gw_win is None:
            return False
        target_hwnd = getattr(gw_win, "_hWnd", None)
        if not target_hwnd:
            return bool(getattr(gw_win, "isActive", False))
        try:
            import ctypes
            user32 = ctypes.windll.user32
            deadline = time.monotonic() + max(0.2, timeout)
            while time.monotonic() < deadline:
                if int(user32.GetForegroundWindow() or 0) == int(target_hwnd):
                    return True
                try:
                    force_activate_window(gw_win)
                except Exception:
                    pass
                time.sleep(0.12)
            return int(user32.GetForegroundWindow() or 0) == int(target_hwnd)
        except Exception:
            return bool(getattr(gw_win, "isActive", False))

    @staticmethod
    def _safe_uia_text(elem: Any) -> str:
        try:
            return (elem.window_text() or "").strip()
        except Exception:
            return ""

    @staticmethod
    def _safe_uia_value(elem: Any) -> str:
        try:
            info = getattr(elem, "element_info", None)
            if info and getattr(info, "is_password", False):
                return ""
        except Exception:
            pass
        for attr in ("get_value", "window_text"):
            try:
                fn = getattr(elem, attr, None)
                if callable(fn):
                    val = fn()
                    if isinstance(val, str):
                        return val
            except Exception:
                continue
        return ""

    @staticmethod
    def _is_uia_visible_enabled(elem: Any) -> bool:
        try:
            info = elem.element_info
            if getattr(info, "visible", True) is False:
                return False
            if hasattr(elem, "is_visible") and not elem.is_visible():
                return False
            if hasattr(elem, "is_enabled") and not elem.is_enabled():
                return False
        except Exception:
            pass
        return True

    @staticmethod
    def _uia_rect_info(elem: Any) -> tuple[list[int] | None, list[int] | None]:
        """Safely extract screen [x1,y1,x2,y2] bbox and [cx,cy] center from a UIA element."""
        try:
            rect = elem.rectangle()
            x1, y1, x2, y2 = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
            if (x2 - x1) >= 4 and (y2 - y1) >= 4:
                return [x1, y1, x2, y2], [int((x1 + x2) / 2), int((y1 + y2) / 2)]
        except Exception:
            pass
        return None, None

    def _smooth_move_cursor(
        self,
        tx: int,
        ty: int,
        *,
        duration: float = 0.28,
        steps: int = 16,
    ) -> tuple[bool, dict[str, Any]]:
        """
        Smoothly glide the OS cursor along an interpolated trajectory (duration ~0.22-0.42s)
        while honoring Emergency Stop (_cancel_event) and Pause (_pause_event) at every step.
        """
        return win_pointer.move_os_cursor_smooth(
            int(tx),
            int(ty),
            duration=duration,
            steps=steps,
            cancel_event=self._cancel_event,
            pause_event=self._pause_event,
        )

    @staticmethod
    def _detect_visual_candidate_boxes(img: Any, *, max_boxes: int = 18) -> list[dict[str, Any]]:
        """Lightweight PIL contrast-cell fallback proposing clickable candidate regions when UIA exposes none."""
        w, h = img.size
        if w < 24 or h < 24:
            return []
        try:
            from PIL import ImageFilter

            gray = img.convert("L")
            edges = gray.filter(ImageFilter.FIND_EDGES)
            cols, rows = 4, 3
            cw, ch = max(12, w // cols), max(12, h // rows)
            scored: list[tuple[float, list[int], str]] = []
            for r in range(rows):
                for c in range(cols):
                    x1 = c * cw + 6
                    y1 = r * ch + 6
                    x2 = min(w - 4, (c + 1) * cw - 6)
                    y2 = min(h - 4, (r + 1) * ch - 6)
                    if (x2 - x1) < 16 or (y2 - y1) < 16:
                        continue
                    crop_e = edges.crop((x1, y1, x2, y2))
                    hist = crop_e.histogram()
                    total_px = max(1, (x2 - x1) * (y2 - y1))
                    # Mean edge intensity as visual salience proxy
                    salience = sum(i * cnt for i, cnt in enumerate(hist)) / float(total_px)
                    scored.append((salience, [x1, y1, x2, y2], f"Region R{r + 1}C{c + 1}"))
            scored.sort(key=lambda item: item[0], reverse=True)
            out: list[dict[str, Any]] = []
            for idx, (sal, box, lbl) in enumerate(scored[:max_boxes], 1):
                if idx > 6 and sal < 4.0:
                    continue
                out.append({
                    "id": f"vis-{idx}",
                    "role": "region",
                    "name": lbl,
                    "bbox": box,
                })
            return out
        except Exception:
            return []

    def _connect_uia_window(self, app_name: str):
        from pywinauto import Application
        w = find_window_by_pattern(app_name)
        if not w:
            return None, None
        app = Application(backend="uia").connect(handle=w._hWnd)
        return app.window(handle=w._hWnd), w

    def _capture_desktop_state_ad(
        self,
        drv: AgentDesktopDriver,
        app_name: str,
        *,
        prev_sig: tuple[tuple[str, str, str], ...] | None = None,
    ) -> dict[str, Any]:
        """Capture fresh compact `agent-desktop` snapshot + Action-Returns-State diff."""
        snap = drv.snapshot(app_name=app_name)
        if not snap.get("success"):
            return {
                "success": False,
                "policy_denied": bool(snap.get("policy_denied")),
                "fallback_needed": bool(snap.get("fallback_needed")),
                "error": str(snap.get("error") or ""),
                "snapshot_id": "",
                "elements": [],
                "controls": [],
                "labeled_count": 0,
                "changed": True,
                "controls_text": "",
            }
        elems = list(snap.get("elements") or [])
        self._last_controls = {}
        controls: list[str] = []
        sig_items: list[tuple[str, str, str]] = []
        for el in elems[:48]:
            cid = str(el.get("id") or "")
            ctype = str(el.get("control_type") or "Control")
            label = str(el.get("name") or "")
            ctr = el.get("center")
            coord_s = f" @({ctr[0]},{ctr[1]})" if isinstance(ctr, (list, tuple)) and len(ctr) >= 2 else ""
            controls.append(f"[{cid}] {ctype} {label!r}{coord_s}")
            self._last_controls[cid] = {**el, "app_name": app_name, "backend": "agent-desktop"}
            sig_items.append((cid, ctype, label))
        curr_sig = tuple(sig_items)
        labeled_cnt = sum(
            1 for e in elems
            if str(e.get("name") or "").strip()
            and not str(e.get("name") or "").startswith("(")
            and str(e.get("control_type") or "").lower() not in ("text", "custom")
        )
        changed = True if prev_sig is None else (curr_sig != prev_sig)
        ctrl_text = f"Controls in '{app_name}' (agent-desktop):\n" + ("\n".join(f"  {c}" for c in controls) or "(no named controls found)")
        return {
            "success": True,
            "policy_denied": False,
            "fallback_needed": False,
            "error": "",
            "snapshot_id": str(snap.get("snapshot_id") or ""),
            "window_id": str(snap.get("window_id") or ""),
            "resolved_app_name": str(snap.get("resolved_app_name") or app_name),
            "window_title": str(snap.get("window_title") or ""),
            "elements": elems[:48],
            "controls": controls,
            "labeled_count": labeled_cnt,
            "changed": changed,
            "sig": curr_sig,
            "controls_text": ctrl_text,
        }

    def _inspect_controls(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        if not app_name:
            return ToolResult(success=False, error="app_name is required for UIA inspection.")
        if self._should_use_agent_desktop(params):
            drv = self._get_agent_desktop()
            assert drv is not None
            st = self._capture_desktop_state_ad(drv, app_name)
            if st.get("policy_denied"):
                return ToolResult(
                    success=False,
                    error=str(st.get("error") or "UIPI access denied inspecting elevated window."),
                    data={"policy_denied": True, "backend": "agent-desktop", "evidence_level": "none"},
                )
            if st.get("success"):
                elems = st["elements"]
                controls = st["controls"]
                labeled_cnt = st["labeled_count"]
                out_txt = st["controls_text"]
                som_triggered = False
                som_marks: list[dict[str, Any]] = []
                if labeled_cnt < 3 and params.get("auto_som", True):
                    som_res = self._som_inspect({
                        "app_name": app_name,
                        "objective": str(params.get("objective") or "Identify interactive controls in window"),
                    })
                    if som_res.success:
                        som_triggered = bool((som_res.data or {}).get("marks") or (som_res.data or {}).get("center"))
                        som_marks = list((som_res.data or {}).get("marks") or [])
                        out_txt += f"\n\nAUTO VISUAL GROUNDING (<3 labeled UIA controls):\n{som_res.output}"
                return ToolResult(
                    success=True,
                    output=out_txt,
                    data={
                        "window_title": app_name,
                        "backend": "agent-desktop",
                        "snapshot_id": st["snapshot_id"],
                        "controls": controls,
                        "elements": elems,
                        "labeled_control_count": labeled_cnt,
                        "som_triggered": som_triggered,
                        "marks": som_marks,
                        "mark_count": len(som_marks),
                        "perception_summary": f"Window '{app_name}' via agent-desktop ({len(elems)} controls)",
                        "evidence_level": "observed",
                    },
                    verified=True,
                )
            if not st.get("fallback_needed"):
                logger.warning(f"agent-desktop snapshot failed ({st.get('error')}); falling back to pywinauto.", "DESKTOP")
        try:
            uia_win, gw_win = self._connect_uia_window(app_name)
            if not uia_win:
                return ToolResult(success=False, error=f"Window '{app_name}' not found.")
            controls: list[str] = []
            elements: list[dict[str, Any]] = []
            seen_entries: set[str] = set()
            self._last_controls = {}
            interactive_types = ("Button", "Edit", "Document", "MenuItem", "TabItem", "CheckBox", "RadioButton", "ComboBox", "ListItem", "Hyperlink", "Slider")
            for child in uia_win.descendants()[:120]:
                try:
                    info = child.element_info
                    name = (child.window_text() or "").strip()
                    if not name:
                        name = str(getattr(info, "name", "") or "").strip()
                    ctype = getattr(info, "control_type", "") or ""
                    if ctype in (*interactive_types, "Text", "Custom"):
                        if ctype in ("Text", "Custom") and (not name or len(elements) >= 24):
                            continue
                        is_pw = bool(getattr(info, "is_password", False))
                        val = "<REDACTED_PASSWORD>" if is_pw else (self._safe_uia_value(child)[:80] if ctype in ("Edit", "Document") else "")
                        label = name or (f"({ctype})" if ctype in ("Edit", "Document") else "")
                        if not label:
                            continue
                        bbox, center = self._uia_rect_info(child)
                        dedup_key = f"{ctype}:{label}:{center}"
                        if dedup_key in seen_entries:
                            continue
                        seen_entries.add(dedup_key)
                        cid = f"c{len(elements) + 1}"
                        coord_s = f" @({center[0]},{center[1]})" if center else ""
                        entry = f"[{cid}] {ctype} {label!r}{coord_s}" + (f" val={val!r}" if val and val != label else "")
                        controls.append(entry)
                        el_meta = {
                            "id": cid,
                            "ref": cid,
                            "control_type": ctype,
                            "name": label,
                            "value_preview": val,
                            "bbox": bbox,
                            "center": center,
                            "app_name": app_name,
                        }
                        elements.append(el_meta)
                        self._last_controls[cid] = {**el_meta, "elem": child}
                        if len(controls) >= 30:
                            break
                except Exception:
                    continue

            labeled_interactive = sum(
                1 for el in elements
                if el.get("name")
                and not str(el["name"]).startswith("(")
                and el.get("control_type") not in ("Text", "Custom")
            )

            win_key = str(getattr(gw_win, "_hWnd", "") or app_name.lower())
            prev_snap = self._last_uia_snapshots.get(win_key)
            self._last_uia_snapshots[win_key] = {"title": gw_win.title, "controls": list(controls)}

            if prev_snap and prev_snap.get("title") == gw_win.title:
                prev_set = set(prev_snap.get("controls") or [])
                cur_set = set(controls)
                added = [c for c in controls if c not in prev_set]
                removed = len(prev_set - cur_set)
                if not added and removed == 0 and controls:
                    out_txt = f"UIA '{gw_win.title}': No control changes ({len(controls)} controls active):\n" + "\n".join(f"  {c}" for c in controls[:25])
                elif added and len(added) < len(controls):
                    out_txt = (
                        f"UIA Diff '{gw_win.title}' ({len(controls)} total, {removed} removed):\n"
                        + "\n".join(f"  + {c}" for c in added[:20])
                    )
                else:
                    out_txt = f"Controls in '{gw_win.title}':\n" + ("\n".join(f"  {c}" for c in controls) or "(no named controls found)")
            else:
                out_txt = f"Controls in '{gw_win.title}':\n" + ("\n".join(f"  {c}" for c in controls) or "(no named controls found)")

            som_triggered = False
            som_marks: list[dict[str, Any]] = []
            if labeled_interactive < 3 and params.get("auto_som", True):
                som_res = self._som_inspect({
                    "app_name": app_name,
                    "objective": str(params.get("objective") or "Identify interactive controls in window"),
                })
                if som_res.success and (som_res.data or {}).get("marks"):
                    som_triggered = True
                    som_marks = list(som_res.data.get("marks") or [])
                    out_txt += f"\n\nAUTO SET-OF-MARK FALLBACK (<3 labeled UIA controls):\n{som_res.output}"

            return ToolResult(
                success=True,
                output=out_txt,
                data={
                    "window_title": gw_win.title,
                    "controls": controls,
                    "elements": elements[:30],
                    "labeled_control_count": labeled_interactive,
                    "som_triggered": som_triggered,
                    "marks": som_marks,
                    "mark_count": len(som_marks),
                    "perception_summary": f"Window '{gw_win.title}' ({len(elements)} UIA controls" + (f", {len(som_marks)} SoM marks" if som_marks else "") + ")",
                    "evidence_level": "observed",
                },
                verified=True,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"UIA inspection failed: {e}")

    def _click_ref(self, params: dict[str, Any]) -> ToolResult:
        """Click a numbered desktop control ref ('c1' / '@e1') or SoM index with smooth visible OS cursor motion."""
        if params.get("som_index") is not None and not (params.get("control_id") or params.get("ref") or params.get("control_name")):
            return self._som_click(params)
        return self._click_control(params)

    def _click_control(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        raw_ref = str(params.get("control_id") or params.get("ref") or "").strip().strip("[]").lstrip("@")
        ctrl_id = raw_ref.split(":")[-1] if ":" in raw_ref else raw_ref
        ctrl = str(params.get("control_name") or params.get("name") or "").strip()
        exact_only = bool(params.get("_exact_match") or params.get("exact_match"))
        if not ctrl_id and ctrl:
            maybe_id = ctrl.strip("[]").lstrip("@").split(":")[-1]
            if maybe_id in self._last_controls:
                ctrl_id = maybe_id

        cached_meta = self._last_controls.get(ctrl_id) if ctrl_id else None
        allow_phys = self._allow_physical_desktop(params)
        imode_req = str(params.get("interaction_mode") or "auto").lower().strip()
        if self._should_use_agent_desktop(params) and (
            (cached_meta and cached_meta.get("backend") == "agent-desktop")
            or (cached_meta is None and ctrl_id and re.fullmatch(r"(?:e|c)\d+", ctrl_id))
        ):
            drv = self._get_agent_desktop()
            assert drv is not None
            ad_ref = str((cached_meta or {}).get("agent_ref") or (f"@{raw_ref}" if ":" in raw_ref else f"@{ctrl_id}"))
            cname = str((cached_meta or {}).get("name") or ctrl or ctrl_id)
            eff_app = app_name or str((cached_meta or {}).get("app_name") or "")
            center = (cached_meta or {}).get("center")
            has_center = isinstance(center, (list, tuple)) and len(center) >= 2
            prev_sig = tuple(
                (k, str(v.get("control_type") or ""), str(v.get("name") or ""))
                for k, v in list(self._last_controls.items())[:36]
            ) if self._last_controls else None

            gw_fg = find_window_by_pattern(eff_app) if eff_app else None
            fg_ready = bool(gw_fg and self._verify_foreground_window(gw_fg, timeout=0.9))
            if allow_phys and has_center and fg_ready and imode_req not in ("semantic", "semantic_uia", "uia_only"):
                drv.focus_window(app_name=eff_app, headed=True)
                ok_mv, cur_meta = self._smooth_move_cursor(int(center[0]), int(center[1]), duration=0.24, steps=14)
                if not ok_mv:
                    return ToolResult(success=False, error="Cancelled during desktop cursor movement.", data={"cursor_action": cur_meta, "os_cursor_moved": False})
                ok_clk = win_pointer.click_os_cursor()
                if not ok_clk:
                    return ToolResult(success=False, error="Physical OS click failed.", data={"cursor_action": cur_meta})
                time.sleep(0.18)
                post = self._capture_desktop_state_ad(drv, eff_app, prev_sig=prev_sig) if eff_app else {
                    "success": False, "changed": False, "snapshot_id": "", "controls": [], "elements": [], "controls_text": ""
                }
                changed = bool(post.get("changed", False))
                ev = "app_state_achieved" if changed else "input_issued"
                out_msg = f"Physically clicked [{ad_ref}] '{cname}' @({center[0]},{center[1]}) (os_cursor_verified={cur_meta.get('os_cursor_verified')}, changed={changed})."
                if post.get("controls_text"):
                    out_msg += f"\n{post['controls_text']}"
                return ToolResult(
                    success=True,
                    output=out_msg,
                    data={
                        "control_id": ctrl_id,
                        "target_ref": ad_ref,
                        "control_name": cname,
                        "backend": "agent-desktop",
                        "interaction_mode": "physical_win32",
                        "os_cursor_moved": bool(cur_meta.get("os_cursor_moved")),
                        "os_cursor_verified": bool(cur_meta.get("os_cursor_verified")),
                        "cursor_action": cur_meta,
                        "changed": changed,
                        "state_changed": changed,
                        "snapshot_id": post.get("snapshot_id", ""),
                        "controls": post.get("controls", []),
                        "elements": post.get("elements", []),
                        "evidence_level": ev,
                    },
                    verified=bool(changed) if post.get("success") else bool(cur_meta.get("os_cursor_verified")),
                )

            try:
                from memory.database import db as _adb
                if bool(_adb.get_pref("desktop_hud_enabled", True)) and bool(_adb.get_pref("in_app_control_hud", True)):
                    from tools.desktop_hud import desktop_hud
                    desktop_hud.show_status(f"Click '{cname[:24]}'", mode_label="UIA" if not allow_phys else "Mouse")
            except Exception:
                pass
            ad_click = drv.click(ad_ref, headed=allow_phys)
            if ad_click.get("policy_denied"):
                return ToolResult(
                    success=False,
                    error=str(ad_click.get("error") or "UIPI access denied clicking elevated window."),
                    data={"policy_denied": True, "backend": "agent-desktop", "evidence_level": "none", "os_cursor_moved": False},
                )
            if ad_click.get("success"):
                post = self._capture_desktop_state_ad(drv, eff_app, prev_sig=prev_sig) if eff_app else {
                    "success": False, "changed": False, "snapshot_id": "", "controls": [], "elements": [], "controls_text": ""
                }
                changed = bool(post.get("changed", False))
                cur_meta = {
                    "moved": False,
                    "os_cursor_moved": False,
                    "os_cursor_verified": False,
                    "interaction_mode": "semantic_uia",
                    "method": "agent-desktop-uia",
                }
                out_msg = f"Clicked [{ad_ref}] '{cname}' via semantic UIA (changed={changed})."
                if post.get("controls_text"):
                    out_msg += f"\n{post['controls_text']}"
                return ToolResult(
                    success=True,
                    output=out_msg,
                    data={
                        "control_id": ctrl_id,
                        "target_ref": ad_ref,
                        "control_name": cname,
                        "backend": "agent-desktop",
                        "interaction_mode": "semantic_uia",
                        "os_cursor_moved": False,
                        "os_cursor_verified": False,
                        "cursor_action": cur_meta,
                        "changed": changed,
                        "state_changed": changed,
                        "snapshot_id": post.get("snapshot_id", ""),
                        "controls": post.get("controls", []),
                        "elements": post.get("elements", []),
                        "evidence_level": "app_state_achieved" if changed else "input_issued",
                    },
                    verified=bool(changed) if post.get("success") else bool(ad_click.get("success")),
                )
            if not ad_click.get("fallback_needed"):
                return ToolResult(
                    success=False,
                    error=str(ad_click.get("error") or f"agent-desktop click failed for {ad_ref}"),
                    data={"backend": "agent-desktop", "evidence_level": "none", "os_cursor_moved": False},
                )

        if ctrl_id and ctrl_id in self._last_controls:
            cached = self._last_controls[ctrl_id]
            eff_app = app_name or str(cached.get("app_name") or "").strip()
            center = cached.get("center")
            cname = str(cached.get("name") or ctrl_id)
            ctype = str(cached.get("control_type") or "Control")
            if eff_app:
                gw_win = find_window_by_pattern(eff_app)
                if not gw_win:
                    return ToolResult(success=False, error=f"Window '{eff_app}' not found.")
                if not self._verify_foreground_window(gw_win):
                    return ToolResult(
                        success=False,
                        error=f"Could not verify foreground focus on '{gw_win.title}'; refusing blind UI click.",
                        data={"evidence_level": "none"},
                    )
            if isinstance(center, (list, tuple)) and len(center) >= 2:
                import pyautogui
                ok_mv, cur_meta = self._smooth_move_cursor(int(center[0]), int(center[1]), duration=0.28)
                if not ok_mv:
                    return ToolResult(success=False, error="Cancelled during desktop cursor movement.", data={"cursor_action": cur_meta})
                pyautogui.click(int(center[0]), int(center[1]))
                return ToolResult(
                    success=True,
                    output=f"Clicked [{ctrl_id}] [{ctype}] '{cname}' @({center[0]},{center[1]}) via smooth cursor.",
                    data={
                        "control_id": ctrl_id,
                        "target_ref": ctrl_id,
                        "control_type": ctype,
                        "control_name": cname,
                        "cursor_action": cur_meta,
                        "state_changed": True,
                        "evidence_level": "app_state_achieved",
                    },
                    verified=True,
                )
            ctrl = cname

        if not app_name or not ctrl:
            return ToolResult(success=False, error="app_name and control_name (or cached control_id) are required.")
        try:
            uia_win, gw_win = self._connect_uia_window(app_name)
            if not uia_win or not gw_win:
                return ToolResult(success=False, error=f"Window '{app_name}' not found.")
            if not self._verify_foreground_window(gw_win):
                return ToolResult(
                    success=False,
                    error=f"Could not verify foreground focus on '{gw_win.title}'; refusing blind UI click.",
                    data={"evidence_level": "none"},
                )

            pattern = re.compile(re.escape(ctrl), re.IGNORECASE)
            allowed_types = ("Button", "MenuItem", "TabItem", "ListItem", "Hyperlink", "CheckBox", "RadioButton")
            exact_matches = []
            partial_matches = []
            for child in uia_win.descendants()[:140]:
                try:
                    ctype = getattr(child.element_info, "control_type", "") or ""
                    if ctype not in allowed_types:
                        continue
                    if not self._is_uia_visible_enabled(child):
                        continue
                    text = self._safe_uia_text(child)
                    if not text:
                        continue
                    norm_text = text.replace("&", "").strip()
                    if exact_only:
                        if norm_text.casefold() == ctrl.casefold():
                            exact_matches.append((child, ctype, text))
                    elif pattern.search(text):
                        if norm_text.casefold() == ctrl.casefold():
                            exact_matches.append((child, ctype, text))
                        else:
                            partial_matches.append((child, ctype, text))
                except Exception:
                    continue

            matches = exact_matches if (exact_matches or exact_only) else partial_matches
            if not matches and not exact_only:
                for ctype in ("Button", "MenuItem", "TabItem", "ListItem", "Hyperlink", "CheckBox", None):
                    try:
                        kwargs: dict[str, Any] = {"title_re": f"(?i).*{re.escape(ctrl)}.*", "found_index": 0}
                        if ctype:
                            kwargs["control_type"] = ctype
                        elem = uia_win.child_window(**kwargs)
                        if elem.exists(timeout=0.35):
                            matches = [(elem.wrapper_object(), ctype or "Control", self._safe_uia_text(elem) or ctrl)]
                            break
                    except Exception:
                        continue

            if not matches:
                return ToolResult(success=False, error=f"Control '{ctrl}' not found in '{app_name}'.")

            if len(matches) > 1:
                candidates = [
                    {"control_type": ctype, "name": text[:100]}
                    for _, ctype, text in matches[:8]
                ]
                return ToolResult(
                    success=False,
                    error=f"Multiple controls ({len(matches)}) matched '{ctrl}' in '{app_name}'. Please disambiguate which control to click.",
                    data={
                        "disambiguation_required": True,
                        "candidates": candidates,
                        "evidence_level": "none",
                    },
                )

            elem, ctype, matched_name = matches[0]
            before_title = getattr(gw_win, "title", "")
            before_names = set(self._safe_uia_text(c) for c in uia_win.descendants()[:50])
            used_invoke = False
            cursor_meta: dict[str, Any] = {"moved": False}
            _, center = self._uia_rect_info(elem)
            if center is not None:
                import pyautogui
                if not self._verify_foreground_window(gw_win):
                    return ToolResult(
                        success=False,
                        error=f"Lost foreground focus on '{gw_win.title}' before clicking '{matched_name}'.",
                        data={"evidence_level": "none"},
                    )
                ok_mv, cursor_meta = self._smooth_move_cursor(int(center[0]), int(center[1]), duration=0.28)
                if not ok_mv:
                    return ToolResult(success=False, error="Cancelled during desktop cursor movement.", data={"cursor_action": cursor_meta})
                pyautogui.click(int(center[0]), int(center[1]))
            else:
                try:
                    elem.invoke()
                    used_invoke = True
                except Exception:
                    if not self._verify_foreground_window(gw_win):
                        return ToolResult(
                            success=False,
                            error=f"Lost foreground focus on '{gw_win.title}' before clicking '{matched_name}'.",
                            data={"evidence_level": "none"},
                        )
                    elem.click_input()
            time.sleep(0.2)
            after_title = getattr(find_window_by_pattern(app_name) or gw_win, "title", before_title)
            try:
                after_names = set(self._safe_uia_text(c) for c in uia_win.descendants()[:50])
            except Exception:
                after_names = before_names
            added_names = sorted(n for n in (after_names - before_names) if n)
            title_changed = after_title != before_title
            state_changed = title_changed or (after_names != before_names)
            diff_bits = []
            if title_changed:
                diff_bits.append(f"Title->{after_title!r}")
            if added_names:
                diff_bits.append("+" + ", ".join(added_names[:6]))
            diff_note = f" | Diff: {'; '.join(diff_bits)}" if diff_bits else ""
            return ToolResult(
                success=True,
                output=f"Clicked [{ctype}] '{matched_name}' in {app_name} via UIA (state_changed={state_changed}){diff_note}.",
                data={
                    "control_type": ctype,
                    "control_name": matched_name,
                    "window_title": after_title,
                    "state_changed": state_changed,
                    "added_controls": added_names[:10],
                    "interaction_mode": "semantic_uia" if used_invoke else "physical_win32",
                    "os_cursor_moved": False if used_invoke else bool(cursor_meta.get("os_cursor_moved")),
                    "os_cursor_verified": False if used_invoke else bool(cursor_meta.get("os_cursor_verified")),
                    "cursor_action": cursor_meta,
                    "evidence_level": "app_state_achieved" if (state_changed or used_invoke or cursor_meta.get("moved")) else "input_issued",
                },
                verified=bool(state_changed),
            )
        except Exception as e:
            return ToolResult(success=False, error=f"UIA click failed: {e}")

    def _dismiss_dialog(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        try:
            if app_name:
                for label in ("Cancel", "No", "Close", "OK"):
                    res = self._click_control({"app_name": app_name, "control_name": label, "_exact_match": True})
                    if res.success:
                        return ToolResult(success=True, output=f"Dismissed dialog via '{label}' button.", data={"evidence_level": "app_state_achieved"}, verified=True)
                w = find_window_by_pattern(app_name)
                if w and not self._verify_foreground_window(w):
                    return ToolResult(success=False, error=f"Could not verify foreground focus on '{app_name}' to dismiss dialog.")
            import pyautogui
            pyautogui.press("escape")
            return ToolResult(success=True, output="Sent Escape to dismiss active dialog.", data={"evidence_level": "input_issued"}, verified=False)
        except Exception as e:
            return ToolResult(success=False, error=f"Dialog dismissal failed: {e}")

    # ── Priority 5: On-Demand Cropped Screen Inspection (Temp Screenshot Deleted) ─

    def _grab_window_crop(self, app_name: str) -> tuple[Any, tuple[int, int, int, int] | None, tuple[float, float], int, int]:
        """Capture window-cropped PIL RGB image and coordinate mapping cleanly in memory."""
        from PIL import ImageGrab

        bbox = None
        if app_name:
            w = find_window_by_pattern(app_name)
            if w:
                force_activate_window(w)
                time.sleep(0.2)
                if w.width > 50 and w.height > 50:
                    bbox = (int(w.left), int(w.top), int(w.left + w.width), int(w.top + w.height))
        try:
            img = ImageGrab.grab(bbox=bbox, all_screens=True)
        except TypeError:
            img = ImageGrab.grab(bbox=bbox)
        orig_w, orig_h = img.size
        img.thumbnail((1280, 720))
        new_w, new_h = img.size
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        off_x = bbox[0] if bbox else 0
        off_y = bbox[1] if bbox else 0
        scale_x = (new_w / float(orig_w)) if orig_w > 0 else 1.0
        scale_y = (new_h / float(orig_h)) if orig_h > 0 else 1.0
        return img, bbox, (scale_x, scale_y), off_x, off_y

    def _capture_and_read(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        objective = str(params.get("objective") or "Describe the visible UI controls and text.").strip()
        if not self.inference:
            return ToolResult(success=False, error="InferenceManager unavailable for visual inspection.")

        try:
            import io

            img, bbox, _, _, _ = self._grab_window_crop(app_name)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=82)
            resp = self.inference.generate_vision(objective, buf.getvalue(), cancel_event=self._cancel_event)
            if not resp.success:
                return ToolResult(success=False, error=f"Vision analysis failed: {resp.error}")
            return ToolResult(success=True, output=resp.text.strip(), data={"cropped": bbox is not None}, verified=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Screen capture failed: {e}")

    def _som_inspect(self, params: dict[str, Any]) -> ToolResult:
        """On-demand Set-of-Mark numbered overlay for UIA/custom desktop controls without persistent files."""
        app_name = str(params.get("app_name") or "").strip()
        objective = str(params.get("objective") or "").strip()
        try:
            import io
            from core.som import format_som_legend, query_visual_grounding

            img, bbox, (sx, sy), off_x, off_y = self._grab_window_crop(app_name)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            regions: list[dict[str, Any]] = []
            labeled_uia = 0

            try:
                uia_win = None
                if app_name:
                    uia_win, _ = self._connect_uia_window(app_name)
                if uia_win:
                    for ch in uia_win.descendants()[:120]:
                        if len(regions) >= 36:
                            break
                        if not self._is_uia_visible_enabled(ch):
                            continue
                        ctype = getattr(ch.element_info, "control_type", "") or "control"
                        if ctype not in ("Button", "MenuItem", "TabItem", "Edit", "Document", "CheckBox", "RadioButton", "ComboBox", "Hyperlink", "ListItem", "Custom"):
                            continue
                        rect = ch.rectangle()
                        rx1 = (rect.left - off_x) * sx
                        ry1 = (rect.top - off_y) * sy
                        rx2 = (rect.right - off_x) * sx
                        ry2 = (rect.bottom - off_y) * sy
                        if (rx2 - rx1) < 6 or (ry2 - ry1) < 6:
                            continue
                        lbl_txt = self._safe_uia_text(ch)
                        if lbl_txt and ctype not in ("Text", "Custom"):
                            labeled_uia += 1
                        regions.append({
                            "id": f"uia-{len(regions) + 1}",
                            "role": str(ctype),
                            "name": lbl_txt,
                            "bbox": [rx1, ry1, rx2, ry2],
                            "screen_center": [int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2)],
                        })
            except Exception:
                pass

            if len(regions) < 3:
                vis_boxes = self._detect_visual_candidate_boxes(img)
                existing_boxes = len(regions)
                for vb in vis_boxes:
                    if len(regions) >= 24:
                        break
                    regions.append(vb)
                if len(regions) > existing_boxes:
                    logger.info(f"Desktop SoM added {len(regions) - existing_boxes} visual candidate boxes for sparse UIA window", "DESKTOP")

            vg = query_visual_grounding(
                self.inference,
                buf.getvalue(),
                regions,
                objective,
                labeled_count=None if params.get("force_som") else labeled_uia,
                width=img.size[0],
                height=img.size[1],
                cancel_event=self._cancel_event,
            )
            if vg.get("skipped"):
                return ToolResult(
                    success=True,
                    output=str(vg.get("reason") or "Labeled UIA controls suffice; skipped visual grounding."),
                    data={"app_name": app_name, "skipped": True, "source": "guard", "marks": [], "mark_count": 0},
                    verified=True,
                )

            marks = list(vg.get("marks") or [])
            if vg.get("source") == "mai-ui-2b" and vg.get("bbox") and vg.get("center"):
                cx, cy = vg["center"]
                sc_cx = int(off_x + cx / (sx or 1.0))
                sc_cy = int(off_y + cy / (sy or 1.0))
                marks = [{
                    "index": 1,
                    "id": "mai-1",
                    "role": "visual_target",
                    "name": objective[:64] or "MAI-UI target",
                    "bbox": vg["bbox"],
                    "center": [cx, cy],
                    "screen_center": [sc_cx, sc_cy],
                    "app_name": app_name,
                }]
            else:
                for m, r in zip(marks, regions):
                    if "screen_center" in r:
                        m["screen_center"] = r["screen_center"]
                    else:
                        cx, cy = m["center"]
                        m["screen_center"] = [int(off_x + cx / (sx or 1.0)), int(off_y + cy / (sy or 1.0))]
                    m["app_name"] = app_name
            self._last_som_marks = marks

            rec_idx = 1 if vg.get("source") == "mai-ui-2b" and marks else vg.get("index")
            rec_reason = str(vg.get("reason") or "")
            legend = format_som_legend(marks)
            head = f"Desktop Visual Grounding ({vg.get('source', 'som')}, {len(marks)} regions)" + (f" for {app_name}" if app_name else "") + ":"
            if rec_idx:
                head += f"\nRecommended Mark: [{rec_idx}]" + (f" ({rec_reason})" if rec_reason else "")
            return ToolResult(
                success=bool(marks),
                output=f"{head}\n{legend or '(No clickable UIA rectangles captured in view.)'}",
                data={
                    "app_name": app_name,
                    "source": vg.get("source", "som"),
                    "cropped": bbox is not None,
                    "marks": marks,
                    "mark_count": len(marks),
                    "center": marks[0]["screen_center"] if marks and vg.get("source") == "mai-ui-2b" else None,
                    "bbox": marks[0]["bbox"] if marks and vg.get("source") == "mai-ui-2b" else None,
                    "recommended_index": rec_idx,
                    "recommended_reason": rec_reason,
                    "temporary_in_memory": True,
                },
                verified=bool(marks),
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Desktop Set-of-Mark inspection failed: {e}")

    def _som_click(self, params: dict[str, Any]) -> ToolResult:
        """Click a desktop control selected by Set-of-Mark index #N with smooth visible OS cursor motion."""
        try:
            idx = int(params.get("som_index") or 0)
        except Exception:
            return ToolResult(success=False, error="Valid integer 'som_index' is required.")
        mark = next((m for m in self._last_som_marks if int(m.get("index", 0)) == idx), None)
        if not mark:
            return ToolResult(success=False, error=f"Set-of-Mark index [{idx}] not found; call som_inspect first.")

        app_name = str(params.get("app_name") or mark.get("app_name") or "").strip()
        if app_name and mark.get("name") and not str(mark.get("id") or "").startswith("vis-"):
            res = self._click_control({"app_name": app_name, "control_name": mark["name"]})
            if res.success:
                res.data["som_index"] = idx
                return res

        try:
            if app_name:
                w = find_window_by_pattern(app_name)
                if w and not self._verify_foreground_window(w):
                    return ToolResult(success=False, error=f"Could not verify foreground focus on '{app_name}' before Set-of-Mark click.")
            import pyautogui
            sx, sy = mark.get("screen_center") or mark["center"]
            ok_mv, cursor_meta = self._smooth_move_cursor(int(sx), int(sy), duration=0.28)
            if not ok_mv:
                return ToolResult(success=False, error="Cancelled during desktop cursor movement.", data={"cursor_action": cursor_meta})
            pyautogui.click(int(sx), int(sy))
            return ToolResult(
                success=True,
                output=f"Clicked desktop SoM [{idx}] ({mark.get('name') or mark.get('role')}) @({sx},{sy}) via smooth cursor.",
                data={
                    "som_index": idx,
                    "target_ref": f"som#{idx}",
                    "control_name": mark.get("name") or "",
                    "cursor_action": cursor_meta,
                    "state_changed": True,
                    "evidence_level": "input_issued",
                },
                verified=False,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Desktop SoM click failed: {e}")

    # ── Priority 6: Verified Keyboard/Mouse Fallback ──────────────────────────

    def _type_and_submit(self, params: dict[str, Any]) -> ToolResult:
        res = self._type_text(params)
        if not res.success:
            return res
        if params.get("press_enter", True):
            try:
                import pyautogui
                app_name = str(params.get("app_name") or "").strip()
                if app_name:
                    w = find_window_by_pattern(app_name)
                    if w and not self._verify_foreground_window(w):
                        return ToolResult(success=False, error=f"Lost foreground focus on '{app_name}' before Enter.")
                pyautogui.press("enter")
                time.sleep(0.25)
                res.output += " Pressed Enter."
                res.data["submitted"] = True
            except Exception as exc:
                return ToolResult(success=False, error=f"Typed text but Enter failed: {exc}")
        return res

    def _type_text(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        raw_ref = str(params.get("control_id") or params.get("ref") or "").strip().strip("[]").lstrip("@")
        ctrl_id = raw_ref.split(":")[-1] if ":" in raw_ref else raw_ref
        control_name = str(params.get("control_name") or "").strip()
        text = str(params.get("content") or "")
        if not text:
            return ToolResult(success=False, error="No content provided to type.")

        cached_meta = self._last_controls.get(ctrl_id) if ctrl_id else None
        if not ctrl_id and self._should_use_agent_desktop(params) and self._last_controls:
            ad_edits = [
                (k, v) for k, v in self._last_controls.items()
                if v.get("backend") == "agent-desktop"
                and str(v.get("control_type") or "").lower() in ("edit", "textfield", "textbox", "document", "searchbox")
            ]
            if control_name:
                matched_edits = [(k, v) for k, v in ad_edits if control_name.lower() in str(v.get("name") or "").lower()]
                if len(matched_edits) == 1:
                    ctrl_id, cached_meta = matched_edits[0]
            elif len(ad_edits) == 1:
                ctrl_id, cached_meta = ad_edits[0]

        if self._should_use_agent_desktop(params) and ctrl_id:
            drv = self._get_agent_desktop()
            assert drv is not None
            ad_ref = str((cached_meta or {}).get("agent_ref") or (f"@{raw_ref}" if ":" in raw_ref else f"@{ctrl_id}"))
            allow_phys = self._allow_physical_desktop(params)
            ad_set = drv.set_value(ad_ref, text)
            if ad_set.get("policy_denied"):
                return ToolResult(
                    success=False,
                    error=str(ad_set.get("error") or "UIPI access denied setting value on elevated window."),
                    data={"policy_denied": True, "backend": "agent-desktop", "evidence_level": "none"},
                )
            if not ad_set.get("success"):
                ad_set = drv.type_text(ad_ref, text, headed=allow_phys)
            if ad_set.get("success"):
                eff_app = app_name or str((cached_meta or {}).get("app_name") or "")
                read_ok, read_val = drv.get_prop(ad_ref, prop="value")
                if not read_ok or not read_val:
                    read_ok2, read_val2 = drv.get_prop(ad_ref, prop="text")
                    if read_ok2 and read_val2:
                        read_ok, read_val = True, read_val2
                readback_matched = bool(read_ok and (text == read_val or (text.strip() and text.strip() in read_val)))
                if read_ok and not readback_matched and allow_phys:
                    # Only retry physical typing if the field is actually empty; otherwise clear first so text never doubles!
                    if not read_val.strip():
                        drv.type_text(ad_ref, text, headed=allow_phys)
                    elif text.strip().casefold() not in read_val.casefold() and read_val.strip().casefold() not in text.casefold():
                        cleared = drv.set_value(ad_ref, "")
                        if cleared.get("success"):
                            drv.type_text(ad_ref, text, headed=allow_phys)
                    r_ok3, r_val3 = drv.get_prop(ad_ref, prop="value")
                    if not r_ok3 or not r_val3:
                        r_ok3, r_val3 = drv.get_prop(ad_ref, prop="text")
                    if r_ok3:
                        read_val = r_val3
                        readback_matched = bool(text == read_val or (text.strip() and text.strip() in read_val))
                post = self._capture_desktop_state_ad(drv, eff_app) if eff_app else {
                    "snapshot_id": "", "controls": [], "elements": [], "controls_text": ""
                }
                ev = "input_accepted" if readback_matched else "input_issued"
                out_msg = f"Set value ({len(text)} chars) on [{ad_ref}] via agent-desktop (readback_matched={readback_matched})."
                if post.get("controls_text"):
                    out_msg += f"\n{post['controls_text']}"
                return ToolResult(
                    success=True,
                    output=out_msg,
                    data={
                        "backend": "agent-desktop",
                        "target_ref": ad_ref,
                        "changed": bool(readback_matched),
                        "state_changed": bool(readback_matched),
                        "snapshot_id": post.get("snapshot_id", ""),
                        "controls": post.get("controls", []),
                        "elements": post.get("elements", []),
                        "evidence_level": ev,
                        "readback_matched": readback_matched,
                        "readback_value": read_val if read_ok else "",
                    },
                    verified=bool(readback_matched),
                )

        # Prefer UIA Edit/Document control when available (never blind found_index=0 across ambiguous edits)
        uia_win = None
        gw_win = None
        if app_name:
            try:
                uia_win, gw_win = self._connect_uia_window(app_name)
                if not gw_win:
                    return ToolResult(success=False, error=f"Target window '{app_name}' is not open; refusing blind keystrokes.")
                if not self._verify_foreground_window(gw_win):
                    return ToolResult(
                        success=False,
                        error=f"Could not verify foreground focus on '{gw_win.title}'; refusing blind typing.",
                        data={"evidence_level": "none"},
                    )
                if uia_win:
                    import re
                    edits = []
                    for child in uia_win.descendants()[:120]:
                        try:
                            ctype = getattr(child.element_info, "control_type", "") or ""
                            if ctype not in ("Edit", "Document"):
                                continue
                            if not self._is_uia_visible_enabled(child):
                                continue
                            label = self._safe_uia_text(child) or f"({ctype})"
                            has_focus = False
                            try:
                                has_focus = bool(child.has_keyboard_focus())
                            except Exception:
                                pass
                            edits.append((child, ctype, label, has_focus))
                        except Exception:
                            continue

                    target_edit = None
                    if control_name:
                        rx = re.compile(re.escape(control_name), re.IGNORECASE)
                        matched = [item for item in edits if rx.search(item[2])]
                        exact = [item for item in matched if item[2].casefold() == control_name.casefold()]
                        chosen = exact if exact else matched
                        if len(chosen) > 1:
                            return ToolResult(
                                success=False,
                                error=f"Multiple input controls matched '{control_name}' in '{app_name}'.",
                                data={
                                    "disambiguation_required": True,
                                    "candidates": [{"control_type": c, "name": lbl[:80]} for _, c, lbl, _ in chosen[:8]],
                                    "evidence_level": "none",
                                },
                            )
                        if len(chosen) == 1:
                            target_edit = chosen[0][0]
                    else:
                        focused = [item for item in edits if item[3]]
                        if len(edits) == 1:
                            target_edit = edits[0][0]
                        elif len(focused) == 1:
                            target_edit = focused[0][0]
                        elif len(edits) > 1:
                            return ToolResult(
                                success=False,
                                error=f"Multiple editable fields ({len(edits)}) found in '{app_name}' and none was uniquely focused/specified via control_name.",
                                data={
                                    "disambiguation_required": True,
                                    "candidates": [{"control_type": c, "name": lbl[:80], "focused": f} for _, c, lbl, f in edits[:8]],
                                    "evidence_level": "none",
                                },
                            )

                    if target_edit is not None:
                        target_edit.set_edit_text(text)
                        readback = self._safe_uia_value(target_edit)
                        accepted = (text in readback) or (text.strip() in readback and bool(readback))
                        return ToolResult(
                            success=True,
                            output=f"Inserted {len(text)} chars via UIA Edit control in '{app_name}'.",
                            data={
                                "evidence_level": "input_accepted" if accepted else "input_issued",
                                "readback_matched": accepted,
                            },
                            verified=bool(accepted),
                        )
            except Exception:
                pass

        # Verified foreground paste fallback
        try:
            import pyautogui
            import pyperclip

            if app_name:
                w = gw_win or find_window_by_pattern(app_name)
                if not w:
                    return ToolResult(success=False, error=f"Target window '{app_name}' is not open; refusing blind keystrokes.")
                if not self._verify_foreground_window(w):
                    return ToolResult(
                        success=False,
                        error=f"Foreground verification failed for '{app_name}'; refusing blind paste.",
                        data={"evidence_level": "none"},
                    )
            else:
                # Without app_name, still check foreground window is not ARIA itself
                try:
                    import ctypes
                    hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
                    if not hwnd:
                        return ToolResult(success=False, error="No active foreground window detected; specify app_name.")
                except Exception:
                    pass

            try:
                prev_clip = pyperclip.paste()
            except Exception:
                prev_clip = None
            try:
                pyperclip.copy(text)
                time.sleep(0.12)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.55)
            finally:
                try:
                    # Avoid overwriting the user's clipboard if they copied something else during paste
                    if prev_clip is not None and pyperclip.paste() == text:
                        pyperclip.copy(prev_clip)
                except Exception:
                    pass

            readback_ok = False
            if uia_win:
                try:
                    for child in uia_win.descendants()[:120]:
                        ctype = getattr(child.element_info, "control_type", "") or ""
                        if ctype in ("Edit", "Document") and child.has_keyboard_focus():
                            val = self._safe_uia_value(child)
                            if text.strip() and text.strip() in val:
                                readback_ok = True
                                break
                except Exception:
                    pass

            return ToolResult(
                success=True,
                output=f"Pasted {len(text)} chars into '{app_name or 'active window'}'" + ("" if readback_ok else " (UIA read-back unavailable; unverified)"),
                data={
                    "evidence_level": "input_accepted" if readback_ok else "input_issued",
                    "readback_matched": readback_ok,
                },
                verified=bool(readback_ok),
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Type failed: {e}")

    def _send_shortcut(self, params: dict[str, Any]) -> ToolResult:
        app_name = str(params.get("app_name") or "").strip()
        shortcut = str(params.get("shortcut") or "").strip().lower()
        if not shortcut:
            return ToolResult(success=False, error="shortcut is required.")
        try:
            import pyautogui
            before_title = ""
            if app_name:
                w = find_window_by_pattern(app_name)
                if not w:
                    return ToolResult(success=False, error=f"Target window '{app_name}' not found.")
                before_title = getattr(w, "title", "")
                if not self._verify_foreground_window(w):
                    return ToolResult(
                        success=False,
                        error=f"Foreground verification failed for '{app_name}'; refusing blind shortcut.",
                        data={"evidence_level": "none"},
                    )
            keys = [k.strip() for k in shortcut.split("+") if k.strip()]
            pyautogui.hotkey(*keys)
            time.sleep(0.2)
            after_title = getattr(find_window_by_pattern(app_name), "title", before_title) if app_name else ""
            title_changed = bool(app_name and after_title and after_title != before_title)
            return ToolResult(
                success=True,
                output=f"Sent shortcut {'+'.join(keys)}" + (f" to '{app_name}'" if app_name else "") + ".",
                data={
                    "shortcut": "+".join(keys),
                    "app_name": app_name,
                    "title_changed": title_changed,
                    "evidence_level": "app_state_achieved" if title_changed else "input_issued",
                },
                verified=bool(title_changed),
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Shortcut failed: {e}")

    def _whatsapp_message(self, params: dict[str, Any]) -> ToolResult:
        recipient = str(params.get("recipient") or "").strip()
        message = str(params.get("message") or "").strip()
        send_now = bool(params.get("send_now", False))
        if not recipient or not message:
            return ToolResult(success=False, error="Both recipient and message are required.")

        import pyautogui
        import pyperclip
        import webbrowser

        is_browser = False
        w = find_window_by_pattern("whatsapp")
        if not w:
            try:
                os.startfile("whatsapp:")
                time.sleep(2.0)
            except Exception:
                pass
            w = find_window_by_pattern("whatsapp")
        if not w:
            webbrowser.open("https://web.whatsapp.com/")
            time.sleep(2.5)
            w = find_window_by_pattern("whatsapp")
            if not w:
                w = find_window_by_pattern("browser")
                is_browser = bool(w)
        if not w or not self._verify_foreground_window(w, timeout=2.0):
            return ToolResult(
                success=False,
                error="Could not focus an active WhatsApp window; refusing blind chat search/keystrokes.",
                data={"evidence_level": "none"},
            )

        def _paste_preserving_clipboard(val: str) -> None:
            try:
                saved = pyperclip.paste()
            except Exception:
                saved = None
            try:
                pyperclip.copy(val)
                time.sleep(0.12)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.6)
            finally:
                try:
                    # Only restore clipboard if it still holds our temporary value (never clobber user secrets)
                    if saved is not None and pyperclip.paste() == val:
                        pyperclip.copy(saved)
                except Exception:
                    pass

        recipient_cf = recipient.casefold()
        uia_win = None
        try:
            uia_win, _ = self._connect_uia_window("whatsapp")
            if not uia_win and is_browser:
                uia_win, _ = self._connect_uia_window("browser")
        except Exception:
            uia_win = None

        # On WhatsApp Web (browser), do NOT press Ctrl+F (opens browser Find-in-Page); focus the UIA search box instead.
        if is_browser:
            focused_search = False
            if uia_win:
                try:
                    for ch in uia_win.descendants()[:120]:
                        ct = getattr(ch.element_info, "control_type", "") or ""
                        if ct not in ("Edit", "Document"):
                            continue
                        nm = self._safe_uia_text(ch).lower()
                        if "search" in nm or "find" in nm:
                            ch.click_input()
                            focused_search = True
                            break
                except Exception:
                    focused_search = False
            if not focused_search:
                return ToolResult(
                    success=False,
                    error="Could not locate WhatsApp Web search input safely via UIA (refusing browser Ctrl+F).",
                    data={"evidence_level": "none", "recipient_confirmed": False},
                )
            _paste_preserving_clipboard(recipient)
            time.sleep(0.6)
        else:
            pyautogui.hotkey("ctrl", "f")
            time.sleep(0.3)
            _paste_preserving_clipboard(recipient)
            time.sleep(0.55)

        matched_items = []
        if uia_win:
            try:
                import re
                rx = re.compile(re.escape(recipient), re.IGNORECASE)
                for child in uia_win.descendants()[:140]:
                    ctype = getattr(child.element_info, "control_type", "") or ""
                    if ctype not in ("ListItem", "Button", "Text"):
                        continue
                    txt = self._safe_uia_text(child)
                    if txt and rx.search(txt):
                        matched_items.append((child, txt))
            except Exception:
                pass

        exact_items = [item for item in matched_items if item[1].strip().casefold() == recipient_cf]
        if len(exact_items) > 1:
            candidates = [{"name": t[:100]} for _, t in exact_items[:8]]
            return ToolResult(
                success=False,
                error=f"Multiple WhatsApp chats exactly matched '{recipient}'. Please disambiguate which contact/chat to select.",
                data={"disambiguation_required": True, "candidates": candidates, "evidence_level": "none"},
            )
        if not exact_items:
            if matched_items:
                candidates = [{"name": t[:100]} for _, t in matched_items[:8]]
                return ToolResult(
                    success=False,
                    error=f"No exact WhatsApp contact match for '{recipient}' (refusing substring send to avoid messaging the wrong person).",
                    data={"disambiguation_required": True, "candidates": candidates, "evidence_level": "none", "recipient_confirmed": False},
                )
            return ToolResult(
                success=False,
                error=f"Could not observe a WhatsApp chat matching '{recipient}' after searching; aborting before typing message.",
                data={"evidence_level": "input_issued", "recipient_confirmed": False},
            )

        try:
            exact_items[0][0].click_input()
        except Exception:
            pyautogui.press("enter")

        time.sleep(0.5)
        if not self._verify_foreground_window(w):
            return ToolResult(
                success=False,
                error="Lost foreground focus on WhatsApp window before composing message.",
                data={"evidence_level": "none"},
            )

        # Verify active chat header/pane contains recipient (strictly excluding search/edit inputs!)
        recipient_confirmed = False
        if uia_win:
            try:
                win_rect = uia_win.rectangle()
                win_mid_x = (int(win_rect.left) + int(win_rect.right)) // 2
                hdr_max_y = int(win_rect.top) + max(180, int((win_rect.bottom - win_rect.top) * 0.25))
                for c in uia_win.descendants()[:180]:
                    ct = getattr(c.element_info, "control_type", "") or ""
                    if ct in ("Edit", "Document"):
                        continue
                    txt = self._safe_uia_text(c).strip().casefold()
                    if not txt or (txt != recipient_cf and not re.match(rf"^{re.escape(recipient_cf)}(?:\s*[\|\-•·\n]|$)", txt)):
                        continue
                    try:
                        r = c.rectangle()
                        if r.top <= hdr_max_y and (r.left >= win_mid_x - 150 or ct in ("Header", "TitleBar")):
                            recipient_confirmed = True
                            break
                    except Exception:
                        if ct in ("Header", "TitleBar") or txt == recipient_cf:
                            recipient_confirmed = True
                            break
            except Exception:
                recipient_confirmed = False
        if not recipient_confirmed:
            return ToolResult(
                success=False,
                error=f"Active WhatsApp chat header could not be confirmed for '{recipient}'; refusing to compose message blindly.",
                data={"evidence_level": "input_issued", "recipient_confirmed": False},
            )

        _paste_preserving_clipboard(message)
        time.sleep(0.05)

        draft_observed = False
        if uia_win:
            try:
                for child in uia_win.descendants()[:120]:
                    ctype = getattr(child.element_info, "control_type", "") or ""
                    if ctype in ("Edit", "Document"):
                        val = self._safe_uia_value(child)
                        if message in val:
                            draft_observed = True
                            break
            except Exception:
                pass

        if not send_now:
            return ToolResult(
                success=True,
                output=(
                    f"Staged WhatsApp draft for '{recipient}' (awaiting explicit confirmation to send)."
                    + ("" if draft_observed else " [Draft text not readable via UIA]")
                ),
                data={
                    "status": "staged",
                    "requires_approval": True,
                    "recipient": recipient,
                    "recipient_confirmed": True,
                    "draft_observed": draft_observed,
                    "draft_text": message if draft_observed else "",
                    "evidence_level": "app_state_achieved" if draft_observed else "input_issued",
                },
                verified=bool(draft_observed),
            )

        if not self._verify_foreground_window(w):
            return ToolResult(
                success=False,
                error="Lost foreground focus on WhatsApp window before sending.",
                data={"evidence_level": "none"},
            )
        pyautogui.press("enter")
        time.sleep(0.7)

        outgoing_observed = False
        if uia_win:
            try:
                msg_cf = message.casefold()
                for child in uia_win.descendants()[:180]:
                    ctype = getattr(child.element_info, "control_type", "") or ""
                    if ctype in ("Edit", "Document"):
                        continue
                    txt = self._safe_uia_text(child).casefold()
                    if msg_cf in txt:
                        outgoing_observed = True
                        break
            except Exception:
                pass

        return ToolResult(
            success=bool(outgoing_observed),
            output=(
                f"Sent WhatsApp message to '{recipient}' and observed it in chat."
                if outgoing_observed
                else ""
            ),
            error="" if outgoing_observed else f"Pressed Enter to send WhatsApp message to '{recipient}', but outgoing message was NOT confirmed via UIA.",
            data={
                "status": "sent" if outgoing_observed else "unverified",
                "recipient": recipient,
                "recipient_confirmed": True,
                "outgoing_observed": outgoing_observed,
                "new_outgoing_messages": [message] if outgoing_observed else [],
                "evidence_level": "consequential_completed" if outgoing_observed else "input_issued",
            },
            verified=bool(outgoing_observed),
        )

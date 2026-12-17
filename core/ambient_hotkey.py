"""
ARIA — Optional Global Quick-Command Hotkey Overlay (Alt+Space, Phase 4)
Zero background spying or polling: when explicitly enabled by the user, registers a native
Win32 global hotkey (`RegisterHotKey`) waiting cleanly on kernel `GetMessageW` to open or
focus ARIA's lightweight Quick-Command launcher over the active window.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import re
import threading
import weakref
from typing import Callable, Optional

from core.lifecycle import lifecycle_manager
from memory.logger import logger

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
VK_SPACE = 0x20
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


def validate_hotkey_config(enabled: Any, hotkey: str = "Alt+Space") -> dict[str, Any]:
    """Validate global quick-command overlay configuration safely."""
    clean_hk = re.sub(r"\s+", "", str(hotkey or "Alt+Space"))
    parts = [p.strip().lower() for p in clean_hk.split("+") if p.strip()]
    mods = [p for p in parts[:-1]]
    key = parts[-1] if parts else "space"
    valid_mods = {"alt", "ctrl", "control", "shift"}
    valid_keys = {"space"} | {chr(c) for c in range(ord("a"), ord("z") + 1)} | {f"f{i}" for i in range(1, 13)}
    is_valid = bool(parts) and len(parts) >= 2 and all(m in valid_mods for m in mods) and key in valid_keys
    norm_hk = "+".join([m.capitalize() for m in mods] + [key.upper() if len(key) == 1 or key.startswith("f") else key.capitalize()])
    return {
        "enabled": bool(enabled) and is_valid,
        "valid": is_valid,
        "hotkey": norm_hk if is_valid else "Alt+Space",
        "error": "" if is_valid else f"Unsupported global hotkey '{hotkey}'. Use e.g. Alt+Space or Ctrl+Shift+A.",
    }


class GlobalHotkeyManager:
    """Zero-polling native Windows RegisterHotKey controller (strictly opt-in)."""

    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self._on_trigger = on_trigger
        self._thread: Optional[threading.Thread] = None
        self._thread_id: int = 0
        self._enabled: bool = False
        self._lock = threading.Lock()
        try:
            self_ref = weakref.ref(self)
            lifecycle_manager.register_shutdown_hook(
                f"ambient_hotkey:{id(self)}",
                lambda r=self_ref: (r().stop() if r() is not None else None),
                priority=44,
                idle_reclaim=False,
            )
        except Exception:
            pass

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._enabled and self._thread and self._thread.is_alive())

    def apply_config(self, enabled: bool, hotkey: str = "Alt+Space") -> dict[str, Any]:
        cfg = validate_hotkey_config(enabled, hotkey)
        self.stop()
        if cfg["enabled"] and os.name == "nt":
            self.start(cfg["hotkey"])
        return cfg

    def start(self, hotkey: str = "Alt+Space") -> None:
        if os.name != "nt":
            return
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._enabled = True
            self._thread = threading.Thread(target=self._win32_loop, args=(hotkey,), daemon=True, name="ARIA-Hotkey")
            self._thread.start()
            th = self._thread
        try:
            lifecycle_manager.register_thread("ambient-hotkey", th, stop_fn=self.stop, join_timeout=1.0)
        except Exception:
            pass

    def stop(self) -> None:
        tid = 0
        th = None
        with self._lock:
            self._enabled = False
            tid = self._thread_id
            th = self._thread
        if os.name == "nt" and tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=1.0)
            except Exception:
                pass

    def _win32_loop(self, hotkey: str) -> None:
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            with self._lock:
                self._thread_id = int(kernel32.GetCurrentThreadId())

            parts = [p.lower() for p in hotkey.split("+")]
            mod_mask = 0
            if "alt" in parts[:-1]:
                mod_mask |= MOD_ALT
            if "ctrl" in parts[:-1] or "control" in parts[:-1]:
                mod_mask |= MOD_CONTROL
            if "shift" in parts[:-1]:
                mod_mask |= MOD_SHIFT
            key_tok = parts[-1]
            vk = VK_SPACE if key_tok == "space" else ord(key_tok.upper()[0])

            if not user32.RegisterHotKey(None, 1, mod_mask, vk):
                logger.warning(f"Global hotkey '{hotkey}' could not be registered (already claimed by OS/app).", "HOTKEY")
                return
            try:
                msg = wintypes.MSG()
                while self._enabled and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY:
                        try:
                            self._on_trigger()
                        except Exception:
                            pass
            finally:
                user32.UnregisterHotKey(None, 1)
        except Exception as e:
            logger.debug(f"Global hotkey listener exited: {e}", "HOTKEY")
        finally:
            with self._lock:
                self._thread_id = 0

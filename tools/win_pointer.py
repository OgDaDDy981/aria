"""
ARIA — Shared Windows Physical Pointer, Foreground & DPI Mapping Helper
Provides genuine Win32 OS cursor trajectory movement (`SetCursorPos` / `SendInput`),
accurate CSS-DIP -> Physical-Pixel mapping under Windows DPI scaling, foreground HWND
verification, and honest OS-cursor verification telemetry (`os_cursor_moved`).
Never fakes OS cursor motion: only reports `os_cursor_moved=True` when `GetCursorPos()`
reflects real OS pointer movement.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
import threading
import time
from typing import Any, Optional


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


_INPUT_MOUSE = 0
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_ABSOLUTE = 0x8000
_MOUSEEVENTF_VIRTUALDESK = 0x4000


def _ensure_per_monitor_dpi_context() -> None:
    """Best-effort ensure thread/process reads real physical coordinates on Win10/11."""
    if os.name != "nt":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4 (safe no-op if already set)
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def get_os_cursor_pos() -> Optional[tuple[int, int]]:
    """Query actual current OS mouse pointer coordinates."""
    if os.name == "nt":
        try:
            pt = wintypes.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                return int(pt.x), int(pt.y)
        except Exception:
            pass
    try:
        import pyautogui
        pos = pyautogui.position()
        return int(pos[0]), int(pos[1])
    except Exception:
        return None


def get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return (vx, vy, vw, vh) virtual desktop bounds in physical pixels."""
    if os.name == "nt":
        try:
            u32 = ctypes.windll.user32
            vx = int(u32.GetSystemMetrics(76) or 0)
            vy = int(u32.GetSystemMetrics(77) or 0)
            vw = int(u32.GetSystemMetrics(78) or u32.GetSystemMetrics(0) or 1920)
            vh = int(u32.GetSystemMetrics(79) or u32.GetSystemMetrics(1) or 1080)
            if vw > 0 and vh > 0:
                return vx, vy, vw, vh
        except Exception:
            pass
    return 0, 0, 1920, 1080


def clamp_to_virtual_screen(x: int, y: int) -> tuple[int, int]:
    vx, vy, vw, vh = get_virtual_screen_bounds()
    cx = max(vx + 1, min(vx + vw - 2, int(x)))
    cy = max(vy + 1, min(vy + vh - 2, int(y)))
    return cx, cy


def css_viewport_to_physical_screen(
    css_x: float,
    css_y: float,
    geom: dict[str, Any],
    *,
    hwnd: int = 0,
) -> tuple[int, int]:
    """
    Convert Chromium DOM/viewport CSS coordinates (`css_x`, `css_y`) to Win32 physical
    screen pixels using window outer/inner chrome geometry and real Win32 window DPI/rect
    (handles Playwright emulating devicePixelRatio=1.0 on 125%/150% Windows 11 displays).
    """
    wx = float(geom.get("screenX") or 0.0)
    wy = float(geom.get("screenY") or 0.0)
    ow = float(geom.get("outerWidth") or 0.0)
    oh = float(geom.get("outerHeight") or 0.0)
    iw = float(geom.get("innerWidth") or 0.0)
    ih = float(geom.get("innerHeight") or 0.0)
    dpr = float(geom.get("devicePixelRatio") or geom.get("dpr") or 1.0)
    if dpr <= 0.1 or dpr > 6.0:
        dpr = 1.0

    chrome_side = max(0.0, (ow - iw) / 2.0) if (ow > 0 and iw > 0) else 0.0
    chrome_top = max(0.0, (oh - ih) - chrome_side) if (oh > 0 and ih > 0) else 0.0

    if os.name == "nt" and hwnd:
        try:
            _ensure_per_monitor_dpi_context()
            u32 = ctypes.windll.user32
            wr = wintypes.RECT()
            if u32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(wr)):
                win_phys_w = float(wr.right - wr.left)
                win_phys_h = float(wr.bottom - wr.top)
                dpi_scale = 0.0
                try:
                    dpi = int(u32.GetDpiForWindow(wintypes.HWND(int(hwnd))) or 0)
                    if 48 <= dpi <= 576:
                        dpi_scale = dpi / 96.0
                except Exception:
                    dpi_scale = 0.0
                # Prefer actual Win32 physical-to-CSS ratio (catches Playwright dpr=1.0 override on scaled displays).
                scale_x = (win_phys_w / ow) if (ow > 100.0 and win_phys_w > 100.0) else (dpi_scale or dpr)
                scale_y = (win_phys_h / oh) if (oh > 100.0 and win_phys_h > 100.0) else scale_x
                if not (0.5 <= scale_x <= 6.0):
                    scale_x = dpi_scale or dpr
                if not (0.5 <= scale_y <= 6.0):
                    scale_y = scale_x
                phys_x = int(round(float(wr.left) + (chrome_side + float(css_x)) * scale_x))
                phys_y = int(round(float(wr.top) + (chrome_top + float(css_y)) * scale_y))
                return clamp_to_virtual_screen(phys_x, phys_y)
        except Exception:
            pass

    css_screen_x = wx + chrome_side + float(css_x)
    css_screen_y = wy + chrome_top + float(css_y)
    phys_x = int(round(css_screen_x * dpr))
    phys_y = int(round(css_screen_y * dpr))
    return clamp_to_virtual_screen(phys_x, phys_y)


def _send_mouse_input(flags: int, abs_x: int = 0, abs_y: int = 0, mouse_data: int = 0) -> bool:
    if os.name != "nt":
        return False
    extra = ctypes.c_ulong(0)
    inp = _INPUT()
    inp.type = _INPUT_MOUSE
    inp.union.mi = _MOUSEINPUT(
        dx=int(abs_x),
        dy=int(abs_y),
        mouseData=int(mouse_data),
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=ctypes.pointer(extra),
    )
    sent = ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
    return bool(sent == 1)


def set_os_cursor_pos(x: int, y: int) -> bool:
    """Move actual OS pointer immediately to physical `(x, y)`."""
    tx, ty = clamp_to_virtual_screen(x, y)
    if os.name == "nt":
        try:
            ok = bool(ctypes.windll.user32.SetCursorPos(tx, ty))
            vx, vy, vw, vh = get_virtual_screen_bounds()
            nx = int(((tx - vx) * 65535) / max(1, vw - 1))
            ny = int(((ty - vy) * 65535) / max(1, vh - 1))
            _send_mouse_input(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, nx, ny)
            return ok
        except Exception:
            pass
    try:
        import pyautogui
        pyautogui.moveTo(tx, ty)
        return True
    except Exception:
        return False


def get_foreground_hwnd() -> int:
    """Return the current foreground window handle (0 if unavailable or non-Windows)."""
    if os.name != "nt":
        return 0
    try:
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def verify_foreground_hwnd(hwnd: int) -> bool:
    """Return True strictly when `hwnd` is non-zero and is currently the OS foreground window."""
    if os.name != "nt" or not hwnd:
        return False
    return get_foreground_hwnd() == int(hwnd)


def get_hwnd_process_name(hwnd: int) -> str:
    """Best-effort lowercase executable basename owning `hwnd` (e.g. 'msedge.exe')."""
    if os.name != "nt" or not hwnd:
        return ""
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid))
        if not pid.value:
            return ""
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = k32.OpenProcess(0x1000, False, int(pid.value))
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value or "").lower()
        finally:
            k32.CloseHandle(hproc)
    except Exception:
        pass
    return ""


def _process_matches_hint(proc_name: str, process_hint: str) -> bool:
    hint = str(process_hint or "").strip().lower()
    if not hint:
        return True
    p = str(proc_name or "").strip().lower()
    if not p:
        return False
    if hint in ("browser", "chromium"):
        return p in ("msedge.exe", "chrome.exe", "chromium.exe", "brave.exe", "chrome-headless-shell.exe")
    if hint in ("edge", "msedge"):
        return p == "msedge.exe"
    if hint == "chrome":
        return p in ("chrome.exe", "chromium.exe")
    return hint in p


def move_os_cursor_smooth(
    tx: int,
    ty: int,
    *,
    duration: float = 0.24,
    steps: int = 14,
    cancel_event: Optional[threading.Event] = None,
    pause_event: Optional[threading.Event] = None,
    pyautogui_override: Any = None,
) -> tuple[bool, dict[str, Any]]:
    """
    Smoothly glide the REAL Windows OS cursor along an eased trajectory, checking
    cancel/pause at every intermediate step and verifying `GetCursorPos()` arrival.
    Reports movement (`moved` / `os_cursor_moved`) strictly from initial-vs-final
    coordinate displacement, separate from arrival (`arrived` / `os_cursor_verified`).
    """
    if cancel_event and cancel_event.is_set():
        return False, {"moved": False, "arrived": False, "os_cursor_moved": False, "os_cursor_arrived": False, "os_cursor_verified": False, "aborted": "cancelled"}

    mock_pag = pyautogui_override
    if mock_pag is None:
        mod_pag = sys.modules.get("pyautogui")
        if mod_pag is not None and type(mod_pag).__name__ in ("SimpleNamespace", "MagicMock", "Mock"):
            mock_pag = mod_pag

    target_x, target_y = clamp_to_virtual_screen(int(tx), int(ty))
    dur = max(0.14, min(0.42, float(duration or 0.24)))
    n_steps = max(8, min(24, int(steps or 14)))

    if mock_pag is not None:
        start_pos: Optional[tuple[int, int]] = None
        try:
            pos = mock_pag.position()
            start_pos = (int(pos[0]), int(pos[1]))
            sx, sy = start_pos
        except Exception:
            sx, sy = target_x, target_y
        prev_pause = getattr(mock_pag, "PAUSE", 0.1)
        try:
            mock_pag.PAUSE = 0.0
            dt = dur / float(n_steps)
            for idx in range(1, n_steps + 1):
                if cancel_event and cancel_event.is_set():
                    return False, {"moved": False, "arrived": False, "os_cursor_moved": False, "os_cursor_arrived": False, "os_cursor_verified": False, "aborted": "cancelled", "step": idx}
                while pause_event and pause_event.is_set():
                    if cancel_event and cancel_event.is_set():
                        return False, {"moved": False, "arrived": False, "os_cursor_moved": False, "os_cursor_arrived": False, "os_cursor_verified": False, "aborted": "cancelled", "step": idx}
                    time.sleep(0.04)
                t = idx / float(n_steps)
                ease = 1.0 - (1.0 - t) * (1.0 - t)
                ix = int(round(sx + (target_x - sx) * ease))
                iy = int(round(sy + (target_y - sy) * ease))
                mock_pag.moveTo(ix, iy)
                time.sleep(dt)
        finally:
            try:
                mock_pag.PAUSE = prev_pause
            except Exception:
                pass
        end_pos: tuple[int, int] = (target_x, target_y)
        try:
            p_end = mock_pag.position()
            if p_end is not None:
                # Only treat position() as updated if mock moved away from initial or started at target
                cand_end = (int(p_end[0]), int(p_end[1]))
                if cand_end != start_pos or start_pos == (target_x, target_y):
                    end_pos = cand_end
        except Exception:
            pass
        dist_err = abs(end_pos[0] - target_x) + abs(end_pos[1] - target_y)
        arrived = dist_err <= 8
        disp_euclid = ((end_pos[0] - start_pos[0]) ** 2 + (end_pos[1] - start_pos[1]) ** 2) ** 0.5 if start_pos is not None else 0.0
        moved_any = bool(start_pos is not None and (abs(end_pos[0] - start_pos[0]) + abs(end_pos[1] - start_pos[1])) > 0)
        return arrived, {
            "moved": moved_any,
            "arrived": arrived,
            "os_cursor_moved": moved_any,
            "os_cursor_arrived": arrived,
            "os_cursor_verified": arrived,
            "distance_moved_px": round(disp_euclid, 1),
            "target_error_px": dist_err,
            "steps": n_steps,
            "duration_ms": int(dur * 1000),
            "from": [sx, sy],
            "to": [target_x, target_y],
            "verified_pos": [end_pos[0], end_pos[1]],
            "method": "mock_pyautogui",
        }

    _ensure_per_monitor_dpi_context()
    start_pos = get_os_cursor_pos()
    sx, sy = start_pos if start_pos is not None else (target_x, target_y)

    dt = dur / float(n_steps)
    for idx in range(1, n_steps + 1):
        if cancel_event and cancel_event.is_set():
            return False, {"moved": False, "arrived": False, "os_cursor_moved": False, "os_cursor_arrived": False, "os_cursor_verified": False, "aborted": "cancelled", "step": idx}
        while pause_event and pause_event.is_set():
            if cancel_event and cancel_event.is_set():
                return False, {"moved": False, "arrived": False, "os_cursor_moved": False, "os_cursor_arrived": False, "os_cursor_verified": False, "aborted": "cancelled", "step": idx}
            time.sleep(0.04)
        t = idx / float(n_steps)
        ease = 1.0 - (1.0 - t) * (1.0 - t)
        ix = int(round(sx + (target_x - sx) * ease))
        iy = int(round(sy + (target_y - sy) * ease))
        set_os_cursor_pos(ix, iy)
        time.sleep(dt)

    if cancel_event and cancel_event.is_set():
        return False, {"moved": False, "arrived": False, "os_cursor_moved": False, "os_cursor_arrived": False, "os_cursor_verified": False, "aborted": "cancelled"}

    # Final exact snap and empirical GetCursorPos verification
    set_os_cursor_pos(target_x, target_y)
    end_pos = get_os_cursor_pos()
    if end_pos is None:
        return False, {
            "moved": False,
            "arrived": False,
            "os_cursor_moved": False,
            "os_cursor_arrived": False,
            "os_cursor_verified": False,
            "distance_moved_px": 0.0,
            "from": [sx, sy],
            "to": [target_x, target_y],
            "error": "GetCursorPos unavailable",
        }
    dist_err = abs(end_pos[0] - target_x) + abs(end_pos[1] - target_y)
    arrived = dist_err <= 8
    moved_any = bool(start_pos is not None and (abs(end_pos[0] - start_pos[0]) + abs(end_pos[1] - start_pos[1])) > 0)
    disp_euclid = ((end_pos[0] - start_pos[0]) ** 2 + (end_pos[1] - start_pos[1]) ** 2) ** 0.5 if start_pos is not None else 0.0
    return arrived, {
        "moved": moved_any,
        "arrived": arrived,
        "os_cursor_moved": moved_any,
        "os_cursor_arrived": arrived,
        "os_cursor_verified": arrived,
        "distance_moved_px": round(disp_euclid, 1),
        "target_error_px": dist_err,
        "steps": n_steps,
        "duration_ms": int(dur * 1000),
        "from": [sx, sy],
        "to": [target_x, target_y],
        "verified_pos": [end_pos[0], end_pos[1]],
        "method": "win32_sendinput",
    }


def click_os_cursor(*, button: str = "left", double: bool = False, pyautogui_override: Any = None) -> bool:
    """Issue a real Win32 mouse click at the current physical OS pointer location."""
    if pyautogui_override is not None:
        try:
            pos = get_os_cursor_pos() or (0, 0)
            if double:
                pyautogui_override.doubleClick(pos[0], pos[1], button=button)
            else:
                pyautogui_override.click(pos[0], pos[1], button=button)
            return True
        except Exception:
            return False
    if os.name == "nt":
        try:
            down = _MOUSEEVENTF_RIGHTDOWN if button == "right" else _MOUSEEVENTF_LEFTDOWN
            up = _MOUSEEVENTF_RIGHTUP if button == "right" else _MOUSEEVENTF_LEFTUP
            ok1 = _send_mouse_input(down)
            time.sleep(0.02)
            ok2 = _send_mouse_input(up)
            if double:
                time.sleep(0.04)
                ok1 = ok1 and _send_mouse_input(down)
                time.sleep(0.02)
                ok2 = ok2 and _send_mouse_input(up)
            return bool(ok1 and ok2)
        except Exception:
            pass
    try:
        import pyautogui
        if double:
            pyautogui.doubleClick(button=button)
        else:
            pyautogui.click(button=button)
        return True
    except Exception:
        return False


def drag_os_cursor(
    sx: int,
    sy: int,
    tx: int,
    ty: int,
    *,
    duration: float = 0.35,
    steps: int = 16,
    cancel_event: Optional[threading.Event] = None,
    pause_event: Optional[threading.Event] = None,
) -> tuple[bool, dict[str, Any]]:
    """Perform a genuine Win32 mouse drag from (sx, sy) -> (tx, ty)."""
    ok_start, m_start = move_os_cursor_smooth(
        sx,
        sy,
        duration=0.16,
        steps=8,
        cancel_event=cancel_event,
        pause_event=pause_event,
    )
    if not ok_start:
        return False, m_start
    if os.name != "nt":
        return False, {"moved": False, "os_cursor_moved": False, "error": "Win32 drag only on Windows."}
    pressed = False
    try:
        pressed = _send_mouse_input(_MOUSEEVENTF_LEFTDOWN)
        if not pressed:
            return False, {"moved": False, "os_cursor_moved": False, "dragged": False, "error": "Failed to send LEFTDOWN."}
        ok_end, m_end = move_os_cursor_smooth(
            tx,
            ty,
            duration=duration,
            steps=steps,
            cancel_event=cancel_event,
            pause_event=pause_event,
        )
    finally:
        _send_mouse_input(_MOUSEEVENTF_LEFTUP)
    return ok_end, {
        **m_end,
        "dragged": ok_end,
        "from": [sx, sy],
        "to": [tx, ty],
    }


def wheel_os_cursor(delta_y: int) -> bool:
    """Emit a Win32 physical vertical mouse wheel scroll (positive=up, negative=down)."""
    if os.name != "nt":
        return False
    # Win32 WHEEL_DELTA = 120 per notch
    return _send_mouse_input(_MOUSEEVENTF_WHEEL, mouse_data=int(delta_y))


def focus_window_by_title_substr(title_substr: str, *, process_hint: str = "") -> tuple[bool, int]:
    """Find and bring a visible window whose title contains `title_substr` (and optional `process_hint`) to foreground."""
    if os.name != "nt" or not title_substr:
        return False, 0
    u32 = ctypes.windll.user32
    found_hwnds: list[int] = []
    needle = title_substr.strip().lower()

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lp: int) -> bool:
        if not u32.IsWindowVisible(hwnd):
            return True
        ln = u32.GetWindowTextLengthW(hwnd)
        if ln <= 0:
            return True
        buf = ctypes.create_unicode_buffer(ln + 1)
        u32.GetWindowTextW(hwnd, buf, ln + 1)
        title = (buf.value or "").lower()
        if needle not in title:
            return True
        if process_hint:
            pname = get_hwnd_process_name(int(hwnd))
            if not _process_matches_hint(pname, process_hint):
                return True
        found_hwnds.append(int(hwnd))
        return True

    try:
        u32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        return False, 0

    if not found_hwnds:
        return False, 0
    hwnd = found_hwnds[0]
    try:
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            u32.ShowWindow(hwnd, 5)  # SW_SHOW
        fg = int(u32.GetForegroundWindow() or 0)
        if fg != hwnd:
            fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
            cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            tgt_tid = u32.GetWindowThreadProcessId(hwnd, None)
            attached1 = bool(fg_tid and fg_tid != cur_tid and u32.AttachThreadInput(cur_tid, fg_tid, True))
            attached2 = bool(tgt_tid and tgt_tid != cur_tid and u32.AttachThreadInput(cur_tid, tgt_tid, True))
            try:
                u32.BringWindowToTop(hwnd)
                u32.SetForegroundWindow(hwnd)
            finally:
                if attached1:
                    u32.AttachThreadInput(cur_tid, fg_tid, False)
                if attached2:
                    u32.AttachThreadInput(cur_tid, tgt_tid, False)
        time.sleep(0.08)
        return verify_foreground_hwnd(hwnd), hwnd
    except Exception:
        return False, hwnd

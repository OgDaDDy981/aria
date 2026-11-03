"""
ARIA — Smart Wait Functions
Event-driven waits that replace fixed sleep() calls.
Wait for conditions (window exists, screen changes) instead of arbitrary delays.
"""

import time
import hashlib


def wait_for_window(app_name: str, timeout: float = 8.0, poll: float = 0.3) -> bool:
    """Wait until a window matching app_name title pattern appears."""
    try:
        import pygetwindow as gw
        from tools.window_patterns import TITLE_PATTERNS
    except ImportError:
        time.sleep(min(timeout, 2.0))  # Fallback to fixed sleep
        return True
    
    patterns = TITLE_PATTERNS.get(app_name.lower(), [app_name])
    deadline = time.time() + timeout
    
    while time.time() < deadline:
        try:
            for win in gw.getAllWindows():
                if win.title and win.visible and any(
                    p.lower() in win.title.lower() for p in patterns
                ):
                    time.sleep(0.3)  # Brief settle time
                    return True
        except Exception:
            pass
        time.sleep(poll)
    
    return False


def wait_for_screen_change(pre_hash: str, timeout: float = 5.0, poll: float = 0.2) -> bool:
    """Wait until the screen content changes from a known state (pixel hash)."""
    try:
        import pyautogui
    except ImportError:
        time.sleep(min(timeout, 1.0))
        return True
    
    deadline = time.time() + timeout
    
    while time.time() < deadline:
        try:
            screenshot = pyautogui.screenshot()
            current_hash = hashlib.md5(screenshot.tobytes()).hexdigest()
            if current_hash != pre_hash:
                return True
        except Exception:
            pass
        time.sleep(poll)
    
    return False  # Timeout — screen didn't change


def wait_for_stable_screen(duration: float = 0.4, timeout: float = 3.0,
                           poll: float = 0.15) -> bool:
    """Wait until the screen stops changing (two consecutive identical frames)."""
    try:
        import pyautogui
    except ImportError:
        time.sleep(min(timeout, 0.5))
        return True
    
    deadline = time.time() + timeout
    last_hash = None
    stable_since = None
    
    while time.time() < deadline:
        try:
            # Use a small thumbnail for speed
            screenshot = pyautogui.screenshot()
            small = screenshot.resize((320, 180))
            current_hash = hashlib.md5(small.tobytes()).hexdigest()
            
            if current_hash == last_hash:
                if stable_since is None:
                    stable_since = time.time()
                elif time.time() - stable_since >= duration:
                    return True  # Screen has been stable long enough
            else:
                stable_since = None
                last_hash = current_hash
        except Exception:
            pass
        
        time.sleep(poll)
    
    return True  # Timeout — consider it stable enough


def wait_for_element(app_name: str, timeout: float = 5.0) -> bool:
    """Wait until the app window is focused and ready for interaction."""
    if not wait_for_window(app_name, timeout=timeout):
        return False
    # Then wait for screen to stabilize (loading animations to finish)
    return wait_for_stable_screen(duration=0.3, timeout=min(timeout, 2.0))

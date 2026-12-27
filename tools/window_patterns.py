"""
ARIA — Window Patterns & App Registry
Canonical source for app executable mapping and window title patterns.
"""

# Maps lowercase app_name variants → list of substrings to match in window titles.
# Checked with any(), case-insensitive. Add more entries freely.
TITLE_PATTERNS: dict[str, list[str]] = {
    # Microsoft Office
    "microsoft word":       ["Word", "Document"],
    "word":                 ["Word", "Document"],
    "winword":              ["Word", "Document"],
    "microsoft excel":      ["Excel", "Workbook", "Spreadsheet"],
    "excel":                ["Excel", "Workbook"],
    "microsoft powerpoint": ["PowerPoint", "Presentation"],
    "powerpoint":           ["PowerPoint", "Presentation"],
    "powerpnt":             ["PowerPoint", "Presentation"],
    "microsoft outlook":    ["Outlook"],
    "outlook":              ["Outlook"],
    "microsoft onenote":    ["OneNote"],
    "onenote":              ["OneNote"],
    "microsoft teams":      ["Teams"],
    "teams":                ["Teams"],
    # Text editors
    "notepad":              ["Notepad"],
    "wordpad":              ["WordPad", "Document"],
    "notepad++":            ["Notepad++"],
    "sublime text":         ["Sublime Text"],
    "atom":                 ["Atom"],
    # Browsers
    "browser":              ["Chrome", "Edge", "Firefox", "Opera", "Brave"],
    "chrome":               ["Chrome", "Google Chrome"],
    "google chrome":        ["Chrome", "Google Chrome"],
    "chrome.exe":           ["Chrome", "Google Chrome"],
    "edge":                 ["Edge", "Microsoft Edge"],
    "msedge.exe":           ["Edge", "Microsoft Edge"],
    "microsoft edge":       ["Edge", "Microsoft Edge"],
    "firefox":              ["Firefox", "Mozilla Firefox", "Mozilla"],
    "firefox.exe":          ["Firefox", "Mozilla Firefox", "Mozilla"],
    "opera":                ["Opera"],
    "brave":                ["Brave"],
    # Communication
    "whatsapp":             ["WhatsApp"],
    "telegram":             ["Telegram"],
    "discord":              ["Discord"],
    "slack":                ["Slack"],
    "zoom":                 ["Zoom"],
    "skype":                ["Skype"],
    "signal":               ["Signal"],
    "instagram.com":        ["Instagram"],
    "instagram":            ["Instagram"],
    # Dev tools
    "vscode":               ["Visual Studio Code", "Code"],
    "vs code":              ["Visual Studio Code", "Code"],
    "visual studio code":   ["Visual Studio Code", "Code"],
    "visual studio":        ["Visual Studio"],
    "pycharm":              ["PyCharm"],
    "android studio":       ["Android Studio"],
    "intellij":             ["IntelliJ"],
    "eclipse":              ["Eclipse"],
    "git bash":             ["Git Bash", "MINGW"],
    "python":               ["Python", "python.exe"],
    "idle":                 ["IDLE", "Python"],
    # System
    "file explorer":        ["File Explorer", "This PC", "Documents"],
    "explorer":             ["File Explorer", "This PC"],
    "task manager":         ["Task Manager"],
    "control panel":        ["Control Panel"],
    "paint":                ["Paint"],
    "calculator":           ["Calculator"],
    # Media
    "vlc":                  ["VLC", "VideoLAN"],
    "spotify":              ["Spotify"],
    "obs":                  ["OBS", "Open Broadcaster"],
    # Utilities
    "winrar":               ["WinRAR"],
    "7-zip":                ["7-Zip"],
    "postman":              ["Postman"],
    "figma":                ["Figma"],
    "steam":                ["Steam"],
}

# ─── Common Application Registry ─────────────────────────
APP_REGISTRY = {
    # Text editors
    "notepad": "notepad.exe",
    "wordpad": "write.exe",

    # Office (if installed)
    "word": "winword.exe",
    "microsoft word": "winword.exe",
    "excel": "excel.exe",
    "microsoft excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "microsoft powerpoint": "powerpnt.exe",

    # Browsers
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "opera": "opera.exe",
    "brave": "brave.exe",

    # System
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "control panel": "control.exe",
    "control": "control.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "system settings": "ms-settings:",
    "personalization": "ms-settings:personalization",
    "personalizer": "ms-settings:personalization-background",
    "wallpaper": "ms-settings:personalization-background",
    "wallpaper settings": "ms-settings:personalization-background",
    "background settings": "ms-settings:personalization-background",
    "display settings": "ms-settings:display",
    "wifi settings": "ms-settings:network-wifi",
    "bluetooth settings": "ms-settings:bluetooth",
    "sound settings": "ms-settings:sound",
    "windows security": "windowsdefender:",
    "defender": "windowsdefender:",
    "store": "ms-windows-store:",
    "microsoft store": "ms-windows-store:",
    "photos": "ms-photos:",
    "clock": "ms-clock:",
    "alarms": "ms-clock:",
    "timer": "ms-clock:",
    "camera": "microsoft.windows.camera:",
    "snipping tool": "ms-screenclip:",
    "device manager": "devmgmt.msc",
    "recycle bin": "shell:RecycleBinFolder",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "task manager": "taskmgr.exe",
    "onenote": "onenote.exe",
    "outlook": "outlook.exe",
    "teams": "ms-teams:",
    "zoom": "zoom.exe",
    "7-zip": "7zFM.exe",
    "winrar": "WinRAR.exe",

    # Dev tools
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "python": "python.exe",

    # Media
    "spotify": "spotify:",
    "vlc": "vlc.exe",

    # Communication
    "discord": "discord.exe",
    "slack": "slack.exe",
    "telegram": "telegram.exe",
    "whatsapp": "whatsapp:",

    # Others
    "steam": "steam.exe",
    "obs": "obs64.exe",
    "figma": "figma.exe",
    "postman": "postman.exe",
}

def find_window_by_pattern(app_name: str, get_all: bool = False):
    """
    Find window(s) matching the app_name's title patterns.
    Returns the first matching pygetwindow.Window, or a list if get_all=True.
    Returns None if pygetwindow is not installed or no window found.
    """
    try:
        import pygetwindow as gw
    except ImportError:
        return None if not get_all else []

    patterns = TITLE_PATTERNS.get(app_name.lower(), [app_name])
    matches = []
    for w in gw.getAllWindows():
        if w.title and w.visible:
            if any(p.lower() in w.title.lower() for p in patterns):
                if not get_all:
                    return w
                matches.append(w)
    return matches if get_all else None


def force_activate_window(w) -> bool:
    """
    Robustly bring a window to the foreground on Windows.
    Bypasses Windows LockSetForegroundWindow restrictions using AttachThreadInput and Alt key pulse.
    """
    if not w:
        return False

    hwnd = getattr(w, "_hWnd", None) or getattr(w, "handle", None)
    if not hwnd and isinstance(w, int):
        hwnd = w

    # If pywinauto wrapper, try wrapper methods
    if hasattr(w, "set_focus"):
        try:
            w.set_focus()
        except Exception:
            pass

    if hwnd:
        try:
            import ctypes
            user32 = ctypes.windll.user32

            # Restore if minimized
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            else:
                user32.ShowWindow(hwnd, 5)  # SW_SHOW

            fg_hwnd = user32.GetForegroundWindow()
            if fg_hwnd == hwnd:
                return True

            fg_thread = user32.GetWindowThreadProcessId(fg_hwnd, None)
            cur_thread = ctypes.windll.kernel32.GetCurrentThreadId()

            attached = False
            alt_down = False
            try:
                if fg_thread and fg_thread != cur_thread:
                    attached = bool(user32.AttachThreadInput(cur_thread, fg_thread, True))

                # Alt key trick to bypass SetForegroundWindow restrictions
                try:
                    user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU down
                    alt_down = True
                finally:
                    if alt_down:
                        user32.keybd_event(0x12, 0, 2, 0)  # VK_MENU up
                        alt_down = False

                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if alt_down:
                    try:
                        user32.keybd_event(0x12, 0, 2, 0)
                    except Exception:
                        pass
                if attached:
                    try:
                        user32.AttachThreadInput(cur_thread, fg_thread, False)
                    except Exception:
                        pass

            import time
            time.sleep(0.2)
            return int(user32.GetForegroundWindow() or 0) == int(hwnd)
        except Exception:
            pass

    # Fallback to standard pygetwindow activate
    try:
        if getattr(w, "isMinimized", False):
            w.restore()
        if hasattr(w, "activate"):
            w.activate()
        return bool(getattr(w, "isActive", False))
    except Exception:
        return False


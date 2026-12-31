"""
ARIA — Native Windows 11 OS Control & App Discovery Helpers
Stdlib-only (ctypes, winreg, subprocess with shell=False) helpers for:
  - Dynamic Windows theme & wallpaper discovery (MUI resource resolution via SHLoadIndirectString)
  - Wallpaper application via SystemParametersInfoW with registry readback verification
  - Windows Light/Dark theme switching with WM_SETTINGCHANGE broadcast and readback verification
  - Windows Settings URI deep-link launcher (ms-settings:*)
  - Safe media/volume virtual key actions (honest toggle/step semantics)
  - Word-boundary Start Menu / App Paths / cached AppX (Get-StartApps) app discovery
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import time
import winreg
from pathlib import Path
from typing import Any

from config import CACHE_DIR

_START_APPS_CACHE_FILE = CACHE_DIR / "start_apps_cache.json"
_START_APPS_TTL_S = 3600.0 * 12

_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".webp"})
_SKIP_DIRS = frozenset({".venv", "venv", "node_modules", ".git", "__pycache__", ".pytest_cache"})

WINDOWS_SETTINGS_URIS: dict[str, str] = {
    "settings": "ms-settings:",
    "system": "ms-settings:system",
    "display": "ms-settings:display",
    "monitor": "ms-settings:display",
    "screen": "ms-settings:display",
    "resolution": "ms-settings:display",
    "night light": "ms-settings:nightlight",
    "sound": "ms-settings:sound",
    "audio": "ms-settings:sound",
    "volume": "ms-settings:sound",
    "microphone": "ms-settings:sound",
    "notifications": "ms-settings:notifications",
    "focus": "ms-settings:quiethours",
    "power": "ms-settings:powersleep",
    "battery": "ms-settings:batterysaver",
    "sleep": "ms-settings:powersleep",
    "storage": "ms-settings:storagesense",
    "multitasking": "ms-settings:multitasking",
    "about": "ms-settings:about",
    "bluetooth": "ms-settings:bluetooth",
    "devices": "ms-settings:connecteddevices",
    "printers": "ms-settings:printers",
    "mouse": "ms-settings:mousetouchpad",
    "touchpad": "ms-settings:devices-touchpad",
    "keyboard": "ms-settings:keyboard",
    "network": "ms-settings:network",
    "internet": "ms-settings:network",
    "wifi": "ms-settings:network-wifi",
    "wi-fi": "ms-settings:network-wifi",
    "ethernet": "ms-settings:network-ethernet",
    "vpn": "ms-settings:network-vpn",
    "proxy": "ms-settings:network-proxy",
    "hotspot": "ms-settings:network-mobilehotspot",
    "airplane": "ms-settings:network-airplanemode",
    "personalization": "ms-settings:personalization",
    "personalizer": "ms-settings:personalization-background",
    "wallpaper": "ms-settings:personalization-background",
    "background": "ms-settings:personalization-background",
    "desktop background": "ms-settings:personalization-background",
    "colors": "ms-settings:personalization-colors",
    "colour": "ms-settings:personalization-colors",
    "themes": "ms-settings:themes",
    "theme": "ms-settings:themes",
    "lock screen": "ms-settings:lockscreen",
    "lockscreen": "ms-settings:lockscreen",
    "taskbar": "ms-settings:taskbar",
    "start": "ms-settings:personalization-start",
    "fonts": "ms-settings:fonts",
    "apps": "ms-settings:appsfeatures",
    "installed apps": "ms-settings:appsfeatures",
    "default apps": "ms-settings:defaultapps",
    "startup": "ms-settings:startupapps",
    "accounts": "ms-settings:yourinfo",
    "time": "ms-settings:dateandtime",
    "date": "ms-settings:dateandtime",
    "language": "ms-settings:regionlanguage",
    "region": "ms-settings:regionformatting",
    "gaming": "ms-settings:gaming-gamebar",
    "accessibility": "ms-settings:easeofaccess-display",
    "privacy": "ms-settings:privacy",
    "camera": "ms-settings:privacy-webcam",
    "security": "ms-settings:windowsdefender",
    "windows security": "ms-settings:windowsdefender",
    "defender": "ms-settings:windowsdefender",
    "update": "ms-settings:windowsupdate",
    "windows update": "ms-settings:windowsupdate",
    "recovery": "ms-settings:recovery",
    "developer": "ms-settings:developers",
}

SAFE_WINDOWS_PROTOCOLS: tuple[str, ...] = (
    "ms-settings:",
    "ms-clock:",
    "calculator:",
    "ms-calculator:",
    "windowsdefender:",
    "ms-windows-store:",
    "ms-photos:",
    "ms-screenclip:",
    "ms-paint:",
    "ms-notepad:",
    "ms-teams:",
    "microsoft.windows.camera:",
    "spotify:",
    "whatsapp:",
)

_SAFE_URI_RE = re.compile(r"^[a-z0-9\-_:/.=?&]+$")


def is_safe_windows_protocol(app_name: str) -> bool:
    low = str(app_name or "").strip().lower()
    return any(low.startswith(p) for p in SAFE_WINDOWS_PROTOCOLS) and bool(_SAFE_URI_RE.fullmatch(low))


def resolve_settings_uri(query: str) -> str:
    """Resolve a human-readable Windows settings page name to an ms-settings: URI."""
    raw = str(query or "").strip().lower()
    if raw.startswith("ms-settings:") and _SAFE_URI_RE.fullmatch(raw):
        return raw
    clean = re.sub(r"\b(?:windows|win11|win10|system|page|tab|menu|app|settings?|open|launch|go\s+to|show)\b", " ", raw)
    clean = re.sub(r"\s+", " ", clean).strip(" .,:;-")
    if raw in WINDOWS_SETTINGS_URIS:
        return WINDOWS_SETTINGS_URIS[raw]
    if clean in WINDOWS_SETTINGS_URIS:
        return WINDOWS_SETTINGS_URIS[clean]
    for key in sorted(WINDOWS_SETTINGS_URIS, key=len, reverse=True):
        if key != "settings" and re.search(rf"\b{re.escape(key)}\b", raw):
            return WINDOWS_SETTINGS_URIS[key]
    return "ms-settings:"


def _resolve_mui_string(raw: str) -> str:
    s = str(raw or "").strip()
    if not s or not s.startswith("@") or os.name != "nt":
        return s
    try:
        buf = ctypes.create_unicode_buffer(512)
        rc = ctypes.windll.shlwapi.SHLoadIndirectString(s, buf, len(buf), None)
        if rc == 0 and buf.value:
            return buf.value.strip()
    except Exception:
        pass
    return s


def _expand_win_path(raw: str) -> str:
    s = str(raw or "").strip().strip('"')
    if not s:
        return ""
    return os.path.expandvars(s)


def list_available_wallpapers() -> list[dict[str, str]]:
    """
    Dynamically list Windows Themes (resolved via SHLoadIndirectString) and local wallpaper images.
    Uses bounded shallow scans so it never stalls in large project folders or virtual environments.
    """
    items: list[dict[str, str]] = []
    seen_paths: set[str] = set()

    # 1. Windows Themes (.theme files)
    theme_dirs = [
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Resources" / "Themes",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Themes",
    ]
    for td in theme_dirs:
        if not td.is_dir():
            continue
        for tf in sorted(td.glob("*.theme")):
            try:
                raw_bytes = tf.read_bytes()
                txt = raw_bytes.decode("utf-16") if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) else raw_bytes.decode("utf-8", errors="ignore")
            except Exception:
                continue
            m_dn = re.search(r"^\s*DisplayName\s*=\s*(.+)$", txt, re.MULTILINE | re.IGNORECASE)
            m_wp = re.search(r"^\s*Wallpaper\s*=\s*(.+)$", txt, re.MULTILINE | re.IGNORECASE)
            wp_raw = m_wp.group(1).strip() if m_wp else ""
            wp_path = Path(_expand_win_path(wp_raw)) if wp_raw else None
            if wp_path is None or not wp_path.is_file():
                continue
            norm = str(wp_path.resolve()).lower()
            name = _resolve_mui_string(m_dn.group(1).strip()) if m_dn else tf.stem
            items.append({
                "name": name or tf.stem,
                "stem": tf.stem,
                "path": str(wp_path.resolve()),
                "source": "windows_theme",
            })
            seen_paths.add(norm)

    # 2. Built-in Windows Wallpaper directories (recursive, small system directories)
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    for wdir in (
        sys_root / "Web" / "Wallpaper",
        sys_root / "Web" / "4K" / "Wallpaper",
        sys_root / "Web" / "Screen",
    ):
        if not wdir.is_dir():
            continue
        for fp in sorted(wdir.rglob("*")):
            if fp.is_file() and fp.suffix.lower() in _IMAGE_EXTS:
                norm = str(fp.resolve()).lower()
                if norm not in seen_paths:
                    folder_label = fp.parent.name if fp.parent != wdir else ""
                    items.append({
                        "name": f"{folder_label} {fp.stem}".strip() if folder_label else fp.stem,
                        "stem": fp.stem,
                        "path": str(fp.resolve()),
                        "source": "windows_wallpaper",
                    })
                    seen_paths.add(norm)

    # 3. User image folders (shallow max depth 2, skip code/venv dirs)
    home = Path.home()
    for udir in (home / "Pictures", home / "Downloads", home / "Desktop"):
        if not udir.is_dir():
            continue
        queue: list[tuple[Path, int]] = [(udir, 0)]
        scanned = 0
        while queue and scanned < 400:
            cur, depth = queue.pop(0)
            try:
                for entry in cur.iterdir():
                    scanned += 1
                    if scanned >= 400:
                        break
                    if entry.is_dir():
                        if depth < 2 and entry.name.lower() not in _SKIP_DIRS and not entry.name.startswith("."):
                            queue.append((entry, depth + 1))
                    elif entry.is_file() and entry.suffix.lower() in _IMAGE_EXTS:
                        norm = str(entry.resolve()).lower()
                        if norm not in seen_paths:
                            items.append({
                                "name": entry.stem,
                                "stem": entry.stem,
                                "path": str(entry.resolve()),
                                "source": udir.name.lower(),
                            })
                            seen_paths.add(norm)
            except OSError:
                continue

    return items


def find_wallpaper(query_or_path: str) -> tuple[dict[str, str] | None, list[dict[str, str]]]:
    """
    Resolve a wallpaper by absolute/relative path OR theme/filename query.
    Returns (best_match, all_candidates).
    """
    q = str(query_or_path or "").strip().strip("\"'")
    if not q:
        return None, list_available_wallpapers()

    # Direct file path check (reject UNC paths and validate against sandbox or Windows wallpaper roots)
    expanded_q = _expand_win_path(q)
    if expanded_q.startswith(("\\\\", "//")):
        return None, []
    cand_p = Path(expanded_q)
    if cand_p.is_file() and cand_p.suffix.lower() in _IMAGE_EXTS:
        resolved_p = cand_p.resolve()
        resolved = str(resolved_p)
        sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve()
        allowed_wp_roots = [
            sys_root / "Web" / "Wallpaper",
            sys_root / "Web" / "4K" / "Wallpaper",
            sys_root / "Web" / "Screen",
            sys_root / "Resources" / "Themes",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Themes",
            Path.home() / "Pictures",
        ]
        in_wp_root = any(
            resolved_p == rt.resolve() or rt.resolve() in resolved_p.parents
            for rt in allowed_wp_roots
            if str(rt)
        )
        if not in_wp_root:
            try:
                from safety.security import Sandbox
                ok_wp, _ = Sandbox().validate_path(resolved, "read")
            except Exception:
                ok_wp = False
            if not ok_wp:
                return None, []
        return {"name": cand_p.stem, "stem": cand_p.stem, "path": resolved, "source": "path"}, []

    items = list_available_wallpapers()
    q_low = q.lower().strip()
    q_clean = re.sub(r"\b(?:wallpaper|background|desktop|theme|image|picture|photo)\b", " ", q_low)
    q_clean = re.sub(r"\s+", " ", q_clean).strip(" .,:;-") or q_low
    q_tokens = [t for t in re.findall(r"[a-z0-9]+", q_clean) if len(t) >= 2]

    scored: list[tuple[int, dict[str, str]]] = []
    for it in items:
        name_l = it["name"].lower()
        stem_l = it["stem"].lower()
        file_stem_l = Path(it["path"]).stem.lower()
        src_bonus = 15 if it["source"] == "windows_theme" else (5 if it["source"] == "windows_wallpaper" else 0)
        score = 0
        if q_clean == name_l or q_clean == stem_l or q_clean == file_stem_l:
            score = 100 + src_bonus
        elif q_low == name_l or q_low == stem_l:
            score = 95 + src_bonus
        elif re.search(rf"\b{re.escape(q_clean)}\b", name_l):
            score = 80 + src_bonus
        elif q_clean in name_l or q_clean in file_stem_l:
            score = 65 + src_bonus
        elif q_tokens and all(re.search(rf"\b{re.escape(t)}\b", f"{name_l} {stem_l} {file_stem_l}") for t in q_tokens):
            score = 60 + src_bonus
        elif q_tokens:
            hits = sum(1 for t in q_tokens if t in f"{name_l} {stem_l} {file_stem_l}")
            if hits >= max(1, len(q_tokens)):
                score = 45 + src_bonus
        if score > 0:
            scored.append((score, it))

    scored.sort(key=lambda pair: (-pair[0], len(pair[1]["name"]), pair[1]["name"].lower()))
    if not scored:
        return None, items
    return scored[0][1], [it for _, it in scored[:8]]


def get_current_wallpaper() -> str:
    """Read current desktop wallpaper path from Windows Registry."""
    if os.name != "nt":
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as k:
            val, _ = winreg.QueryValueEx(k, "WallPaper")
            return str(val or "").strip()
    except OSError:
        return ""


def set_wallpaper(query_or_path: str) -> dict[str, Any]:
    """
    Find and apply a Windows desktop wallpaper using SystemParametersInfoW,
    then verify via HKCU\\Control Panel\\Desktop\\WallPaper readback.
    """
    if os.name != "nt":
        return {"success": False, "error": "Wallpaper control is only supported on Windows."}

    match, candidates = find_wallpaper(query_or_path)
    if match is None:
        theme_names = [it["name"] for it in candidates if it["source"] == "windows_theme"][:10]
        hint = (
            f"Available Windows themes: {', '.join(theme_names)}."
            if theme_names
            else "Provide an image path or a wallpaper name found in Pictures/Downloads/Desktop."
        )
        return {
            "success": False,
            "error": f"No wallpaper matching '{query_or_path}' was found on this PC. {hint}",
            "available_themes": theme_names,
        }

    abs_path = str(Path(match["path"]).resolve())
    SPI_SETDESKWALLPAPER = 20
    SPIF_UPDATEINIFILE = 0x01
    SPIF_SENDWININICHANGE = 0x02

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ok = bool(
        user32.SystemParametersInfoW(
            SPI_SETDESKWALLPAPER,
            0,
            abs_path,
            SPIF_UPDATEINIFILE | SPIF_SENDWININICHANGE,
        )
    )
    if not ok:
        err_code = ctypes.get_last_error()
        return {"success": False, "error": f"SystemParametersInfoW failed for '{abs_path}' (WinError {err_code})."}

    time.sleep(0.15)
    actual = get_current_wallpaper()
    verified = bool(actual and Path(actual).resolve() == Path(abs_path).resolve()) if actual else False
    return {
        "success": True,
        "verified": verified,
        "name": match["name"],
        "source": match["source"],
        "path": abs_path,
        "registry_readback": actual,
    }


def get_windows_theme() -> dict[str, Any]:
    if os.name != "nt":
        return {"apps_light": None, "system_light": None}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            apps_l, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
            sys_l, _ = winreg.QueryValueEx(k, "SystemUsesLightTheme")
            return {"apps_light": bool(apps_l), "system_light": bool(sys_l)}
    except OSError:
        return {"apps_light": None, "system_light": None}


def set_windows_theme(mode: str) -> dict[str, Any]:
    """Switch Windows 11 apps & system theme between 'dark' and 'light' with registry verification."""
    if os.name != "nt":
        return {"success": False, "error": "Theme switching is only supported on Windows."}
    m = str(mode or "").strip().lower()
    if m not in ("dark", "light"):
        return {"success": False, "error": f"Unsupported theme mode '{mode}'. Use 'dark' or 'light'."}
    val = 1 if m == "light" else 0
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as k:
            winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, val)
            winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, val)
        # Notify Explorer / shell windows of theme change
        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        res = ctypes.c_size_t(0)
        ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            "ImmersiveColorSet",
            SMTO_ABORTIFHUNG,
            1500,
            ctypes.byref(res),
        )
    except OSError as e:
        return {"success": False, "error": f"Failed to update Windows theme: {e}"}

    readback = get_windows_theme()
    expected = m == "light"
    verified = readback["apps_light"] is expected and readback["system_light"] is expected
    if not verified:
        return {
            "success": False,
            "verified": False,
            "mode": m,
            "readback": readback,
            "error": f"Registry readback did not confirm '{m}' theme mode.",
        }
    return {"success": True, "verified": True, "mode": m, "readback": readback}


def adjust_system_volume(action: str, steps: int = 5) -> dict[str, Any]:
    """Trigger safe Win32 hardware volume/mute virtual keys (honest input_issued evidence)."""
    if os.name != "nt":
        return {"success": False, "error": "Volume control is only supported on Windows."}
    act = str(action or "").strip().lower()
    vk_map = {
        "toggle_mute": 0xAD,
        "mute": 0xAD,
        "volume_down": 0xAE,
        "down": 0xAE,
        "volume_up": 0xAF,
        "up": 0xAF,
    }
    vk = vk_map.get(act)
    if vk is None:
        return {"success": False, "error": f"Unsupported volume action '{action}'. Use 'toggle_mute', 'up', or 'down'."}
    if vk == 0xAD:
        count = 1
    else:
        raw_steps = 5 if steps is None else int(steps)
        if raw_steps <= 0:
            return {"success": False, "error": "Volume steps must be >= 1."}
        count = min(25, raw_steps)
    user32 = ctypes.windll.user32
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(count):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        if count > 1:
            time.sleep(0.02)
    return {
        "success": True,
        "verified": False,
        "evidence_level": "input_issued",
        "action": act,
        "steps": count,
        "note": "Media key sent; exact absolute volume percentage/mute state requires audio endpoint telemetry.",
    }


def _load_start_apps_cache() -> dict[str, str]:
    try:
        if _START_APPS_CACHE_FILE.is_file():
            data = json.loads(_START_APPS_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and (time.time() - float(data.get("_ts", 0))) < _START_APPS_TTL_S:
                apps = data.get("apps")
                if isinstance(apps, dict):
                    return {str(k): str(v) for k, v in apps.items()}
    except Exception:
        pass
    if os.name != "nt":
        return {}
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        raw = json.loads(proc.stdout)
        if isinstance(raw, dict):
            raw = [raw]
        apps: dict[str, str] = {}
        for item in raw if isinstance(raw, list) else []:
            name = str(item.get("Name") or "").strip().lower()
            appid = str(item.get("AppID") or "").strip()
            if name and appid:
                apps[name] = appid
        if apps:
            _START_APPS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            _START_APPS_CACHE_FILE.write_text(json.dumps({"_ts": time.time(), "apps": apps}), encoding="utf-8")
        return apps
    except Exception:
        return {}


def is_trusted_installed_target(path_str: str) -> bool:
    """Return True only when a resolved executable lives inside standard Windows install directories."""
    s = str(path_str or "").strip().lower()
    if not s or ".." in s:
        return False
    if is_safe_windows_protocol(s):
        return True
    if s.startswith("shell:appsfolder\\") or s == "shell:recyclebinfolder":
        return True
    p_low = s.replace("/", "\\")
    untrusted_markers = ("\\downloads\\", "\\temp\\", "\\tmp\\", "\\.aria\\temp\\", "\\recycle")
    if any(m in p_low for m in untrusted_markers):
        return False
    trusted_prefixes = (
        str(os.environ.get("SystemRoot", r"C:\Windows")).lower(),
        str(os.environ.get("ProgramFiles", r"C:\Program Files")).lower(),
        str(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")).lower(),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs").lower(),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps").lower(),
    )
    return any(pref and p_low.startswith(pref.rstrip("\\") + "\\") for pref in trusted_prefixes)


def discover_appx_app(app_name: str) -> str | None:
    """Resolve an installed Start Menu / Store / AppX app to `shell:AppsFolder\\<AppID>`."""
    key = str(app_name or "").strip().lower()
    if not key or len(key) < 2:
        return None
    apps = _load_start_apps_cache()
    if not apps:
        return None
    if key in apps:
        return f"shell:AppsFolder\\{apps[key]}"
    best_name = ""
    best_score = 0
    for nm in apps:
        if re.fullmatch(re.escape(key), nm):
            best_name, best_score = nm, 100
            break
        if re.search(rf"\b{re.escape(key)}\b", nm):
            sc = 80 - abs(len(nm) - len(key))
            if sc > best_score:
                best_name, best_score = nm, sc
    if best_name and best_score >= 55:
        return f"shell:AppsFolder\\{apps[best_name]}"
    return None


def list_bluetooth_devices() -> dict[str, Any]:
    """
    Read-only inspection of Windows Bluetooth radio and paired/known Bluetooth devices
    via PowerShell `Get-PnpDevice -Class Bluetooth` plus `DEVPKEY_Device_IsConnected`
    (no radio mutations, bounded timeout).
    Clearly distinguishes connected vs paired-disconnected devices from nearby unpaired
    discoverable devices (which require Windows Settings discovery & user consent).
    """
    if os.name != "nt":
        return {"success": False, "error": "Bluetooth inspection is only supported on Windows."}
    try:
        ps_cmd = (
            "Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | "
            "Select-Object Status, Present, FriendlyName, InstanceId | "
            "ForEach-Object { "
            "$conn = (Get-PnpDeviceProperty -InstanceId $_.InstanceId "
            "-KeyName '{83DA6326-97A6-4088-9453-A1923F573B29} 15' -ErrorAction SilentlyContinue).Data; "
            "[PSCustomObject]@{Status=$_.Status; Present=$_.Present; Connected=$conn; "
            "FriendlyName=$_.FriendlyName; InstanceId=$_.InstanceId} } | "
            "ConvertTo-Json -Compress"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            shell=False,
        )
        if proc.returncode != 0:
            err_s = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:200]
            return {"success": False, "error": f"Bluetooth device query failed: {err_s}"}
        raw_out = (proc.stdout or "").strip()
        if not raw_out:
            return {
                "success": True,
                "adapters": [],
                "devices": [],
                "paired_devices": [],
                "connected_devices": [],
                "nearby_unpaired_devices": [],
                "live_scan_performed": False,
                "pairing_uri": "ms-settings:bluetooth",
                "count": 0,
                "connected_count": 0,
                "note": (
                    "No Bluetooth adapters or paired devices reported by Windows PnP. "
                    "Nearby unpaired devices require live discovery in Windows Settings "
                    "(ms-settings:bluetooth -> Add device -> Bluetooth)."
                ),
            }
        parsed = json.loads(raw_out)
        items = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        adapters: list[dict[str, Any]] = []
        devices: list[dict[str, Any]] = []
        connected_devices: list[dict[str, Any]] = []
        infra_tokens = (
            "generic attribute profile",
            "generic attribute service",
            "generic access profile",
            "device identification service",
            "device information service",
            "microsoft bluetooth enumerator",
            "microsoft bluetooth le enumerator",
            "bluetooth device (rfcomm protocol tdi)",
            "bluetooth device (personal area network)",
            "service discovery service",
            "avrcp transport",
        )
        seen_names: set[str] = set()
        for it in items:
            if not isinstance(it, dict):
                continue
            name = str(it.get("FriendlyName") or "").strip()
            status = str(it.get("Status") or "Unknown").strip()
            conn_raw = it.get("Connected")
            connected: bool | None = conn_raw if isinstance(conn_raw, bool) else None
            if not name:
                continue
            low_n = name.lower()
            if any(tok in low_n for tok in infra_tokens):
                continue
            if "adapter" in low_n or (
                "bluetooth" in low_n
                and any(v in low_n for v in ("realtek", "intel", "mediatek", "qualcomm", "broadcom", "radio"))
            ):
                adapters.append({"name": name, "status": status, "enabled": bool(status.lower() == "ok")})
                continue
            if low_n in seen_names:
                continue
            seen_names.add(low_n)
            conn_state = (
                "connected"
                if connected is True
                else ("paired_disconnected" if connected is False else "unknown")
            )
            entry = {
                "name": name,
                "status": status,
                "paired": True,
                "connected": bool(connected is True),
                "connection_state": conn_state,
            }
            devices.append(entry)
            if connected is True:
                connected_devices.append(entry)
        return {
            "success": True,
            "adapters": adapters,
            "devices": devices,
            "paired_devices": list(devices),
            "connected_devices": connected_devices,
            "nearby_unpaired_devices": [],
            "live_scan_performed": False,
            "pairing_uri": "ms-settings:bluetooth",
            "count": len(devices),
            "connected_count": len(connected_devices),
            "note": (
                "Lists paired/known Windows PnP Bluetooth devices and real connection state only "
                "(connected vs paired_disconnected). Nearby unpaired discoverable devices are NOT "
                "scanned automatically here — open Windows Settings (ms-settings:bluetooth -> Add device -> Bluetooth) "
                "to scan and pair, then call verify_bluetooth_connection to verify connection state."
            ),
        }
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Bluetooth device query timed out after 10s."}
    except Exception as exc:
        return {"success": False, "error": f"Bluetooth device query error: {exc}"}


def open_bluetooth_pairing() -> dict[str, Any]:
    """Open Windows Settings Bluetooth discovery & pairing page (user completes PIN/consent)."""
    if os.name != "nt":
        return {"success": False, "error": "Bluetooth pairing settings are only supported on Windows."}
    uri = "ms-settings:bluetooth"
    try:
        os.startfile(uri)  # type: ignore[attr-defined]
        return {
            "success": True,
            "uri": uri,
            "note": (
                "Opened Windows Settings -> Bluetooth & devices. Click 'Add device' -> 'Bluetooth' "
                "to scan for nearby unpaired devices and complete pairing, then run verify_bluetooth_connection."
            ),
        }
    except Exception as exc:
        return {"success": False, "uri": uri, "error": f"Could not open Windows Bluetooth Settings: {exc}"}


def verify_bluetooth_connection(device_name: str) -> dict[str, Any]:
    """Re-query Windows PnP Bluetooth state to verify whether `device_name` is paired and connected."""
    target = str(device_name or "").strip()
    if not target:
        return {"success": False, "error": "Device name is required for Bluetooth connection verification."}
    res = list_bluetooth_devices()
    if not res.get("success"):
        return {**res, "paired": False, "connected": False, "device_name": target}
    needle = target.lower()
    matches = [
        d for d in (res.get("devices") or [])
        if needle in str(d.get("name") or "").lower()
    ]
    connected_matches = [d for d in matches if d.get("connected")]
    return {
        "success": True,
        "device_name": target,
        "found": bool(matches),
        "paired": bool(matches),
        "connected": bool(connected_matches),
        "matches": matches,
        "connection_state": (
            "connected"
            if connected_matches
            else ("paired_disconnected" if matches else "not_paired")
        ),
        "adapters": res.get("adapters") or [],
        "pairing_uri": "ms-settings:bluetooth",
    }

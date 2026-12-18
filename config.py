"""
ARIA — Global Configuration (v5.0)
Centralizes paths, bounded storage policies, hardware performance profiles,
and security boundaries for local-first desktop execution.
"""

import os
import sys
from pathlib import Path
from typing import Any, Optional

# Strictly enforce 100% offline local inference inside Ollama
os.environ["OLLAMA_NO_CLOUD"] = "1"

OLLAMA_VALID_KV_CACHE_TYPES = ("f16", "q8_0", "q4_0")
OLLAMA_REQUIRED_ENV_DEFAULTS = {
    "OLLAMA_FLASH_ATTENTION": "1",
    "OLLAMA_KV_CACHE_TYPE": "q8_0",
    "OLLAMA_NUM_PARALLEL": "1",
    "OLLAMA_MAX_LOADED_MODELS": "1",
    "OLLAMA_NO_CLOUD": "1",
}


def validate_ollama_runtime_env(
    env: Optional[dict[str, str]] = None,
    *,
    apply: bool = True,
) -> dict[str, Any]:
    """
    Strictly validate and enforce hardware-safe Ollama runtime variables.

    Ollama silently accepts bogus strings in OLLAMA_KV_CACHE_TYPE or oversized
    parallelism in OLLAMA_NUM_PARALLEL (multiplying KV-cache VRAM N times), so
    all values are validated against known safe settings for 6 GB RTX 3050 laptops.
    """
    target: Any = os.environ if env is None else env
    warnings: list[str] = []
    corrected: dict[str, str] = {}

    raw_no_cloud = str(target.get("OLLAMA_NO_CLOUD", "")).strip()
    if raw_no_cloud != "1":
        if raw_no_cloud:
            warnings.append(f"Overrode OLLAMA_NO_CLOUD={raw_no_cloud!r} -> '1'")
        corrected["OLLAMA_NO_CLOUD"] = "1"
        if apply:
            target["OLLAMA_NO_CLOUD"] = "1"

    raw_fa = str(target.get("OLLAMA_FLASH_ATTENTION", "")).strip()
    if raw_fa in ("1", "0"):
        fa_val = raw_fa
    else:
        if raw_fa:
            warnings.append(f"Invalid OLLAMA_FLASH_ATTENTION={raw_fa!r}; forced '1'")
        fa_val = "1"
        corrected["OLLAMA_FLASH_ATTENTION"] = fa_val
        if apply:
            target["OLLAMA_FLASH_ATTENTION"] = fa_val

    raw_kv = str(target.get("OLLAMA_KV_CACHE_TYPE", "")).strip().lower()
    if raw_kv in OLLAMA_VALID_KV_CACHE_TYPES:
        kv_val = raw_kv
    else:
        if raw_kv:
            warnings.append(
                f"Invalid OLLAMA_KV_CACHE_TYPE={raw_kv!r}; forced 'q8_0' (allowed: {', '.join(OLLAMA_VALID_KV_CACHE_TYPES)})"
            )
        kv_val = "q8_0"
        corrected["OLLAMA_KV_CACHE_TYPE"] = kv_val
        if apply:
            target["OLLAMA_KV_CACHE_TYPE"] = kv_val

    raw_par = str(target.get("OLLAMA_NUM_PARALLEL", "")).strip()
    try:
        par_int = int(raw_par) if raw_par else 1
    except ValueError:
        par_int = 0
    if par_int == 1 and raw_par == "1":
        par_val = "1"
    else:
        if raw_par:
            warnings.append(f"Unsafe OLLAMA_NUM_PARALLEL={raw_par!r}; forced '1' for single-stream 6GB VRAM")
        par_val = "1"
        corrected["OLLAMA_NUM_PARALLEL"] = par_val
        if apply:
            target["OLLAMA_NUM_PARALLEL"] = par_val

    raw_max = str(target.get("OLLAMA_MAX_LOADED_MODELS", "")).strip()
    try:
        max_int = int(raw_max) if raw_max else 1
    except ValueError:
        max_int = 0
    if max_int == 1 and raw_max == "1":
        max_val = "1"
    else:
        if raw_max:
            warnings.append(f"Unsafe OLLAMA_MAX_LOADED_MODELS={raw_max!r}; forced '1'")
        max_val = "1"
        corrected["OLLAMA_MAX_LOADED_MODELS"] = max_val
        if apply:
            target["OLLAMA_MAX_LOADED_MODELS"] = max_val

    effective = {
        "OLLAMA_FLASH_ATTENTION": fa_val,
        "OLLAMA_KV_CACHE_TYPE": kv_val,
        "OLLAMA_NUM_PARALLEL": par_val,
        "OLLAMA_MAX_LOADED_MODELS": max_val,
        "OLLAMA_NO_CLOUD": "1",
    }
    return {
        "valid": len(warnings) == 0,
        "effective": effective,
        "corrected": corrected,
        "warnings": warnings,
        "kv_cache_optimized": (fa_val == "1" and kv_val in ("q8_0", "q4_0") and par_val == "1"),
    }


def get_ollama_runtime_status() -> dict[str, Any]:
    """Return validated Ollama runtime environment status without mutating caller expectations."""
    return validate_ollama_runtime_env(apply=False)


OLLAMA_RUNTIME_VALIDATION = validate_ollama_runtime_env(apply=True)

# ─── Core Paths ────────────────────────────────────────────────────────────────
IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)).resolve()
PROJECT_DIR = Path(sys.executable).parent.resolve() if IS_FROZEN else Path(__file__).parent.resolve()
WEB_DIR = BUNDLE_DIR / "web"

USER_HOME = Path.home()
APP_DATA_DIR = USER_HOME / ".aria"
WORKSPACE_DIR = (APP_DATA_DIR / "workspace") if IS_FROZEN else (PROJECT_DIR / "workspace")
DOCUMENTS_DIR = USER_HOME / "Documents"
DOWNLOADS_DIR = USER_HOME / "Downloads"
DESKTOP_DIR = USER_HOME / "Desktop"
CONFIG_DIR = APP_DATA_DIR
DB_FILE = APP_DATA_DIR / "aria.db"
PREFERENCES_FILE = APP_DATA_DIR / "preferences.json"
LOGS_DIR = APP_DATA_DIR / "logs"
TEMP_DIR = APP_DATA_DIR / "temp"
SCREENSHOT_TEMP_DIR = TEMP_DIR / "screenshots"
ARTIFACTS_DIR = APP_DATA_DIR / "artifacts"
CACHE_DIR = APP_DATA_DIR / "cache"
BROWSER_PROFILE_DIR = APP_DATA_DIR / "browser_profile"
VOICE_MODELS_DIR = APP_DATA_DIR / "voice_models"
ROLLBACK_DIR = APP_DATA_DIR / "rollback"

# Legacy paths preserved for one-time migration / compatibility
LEGACY_LOGS_DIR = PROJECT_DIR / "memory" / "logs"
LEGACY_HISTORY_FILE = PROJECT_DIR / "memory" / "history.json"
HISTORY_FILE = LEGACY_HISTORY_FILE

for _d in (
    WORKSPACE_DIR,
    APP_DATA_DIR,
    LOGS_DIR,
    TEMP_DIR,
    SCREENSHOT_TEMP_DIR,
    ARTIFACTS_DIR,
    CACHE_DIR,
    BROWSER_PROFILE_DIR,
    VOICE_MODELS_DIR,
    ROLLBACK_DIR,
):
    _d.mkdir(parents=True, exist_ok=True)

# ─── Bounded Storage Policies ──────────────────────────────────────────────────
LOG_MAX_BYTES = 5 * 1024 * 1024        # 5 MB per rotating log file
LOG_BACKUP_COUNT = 10                  # Max ~55 MB active logs
LOG_TOTAL_MAX_MB = 75                  # Hard ceiling (target 50-100 MB)
TEMP_MAX_AGE_HOURS = 24                # Auto-clean stale temp files older than 24h
CACHE_MAX_MB = 100                     # Default cache ceiling
AUDIT_MAX_ROWS = 5000                  # Cap SQLite audit trail rows
ROLLBACK_MAX_FILE_BYTES = 25 * 1024 * 1024   # Max single pre-overwrite snapshot (25 MB)
ROLLBACK_MAX_TOTAL_BYTES = 128 * 1024 * 1024  # Total %USERPROFILE%\.aria\rollback cap (128 MB)

# ─── Security & Sandboxing ─────────────────────────────────────────────────────
ALLOWED_USER_ROOTS = [
    WORKSPACE_DIR,
    DOCUMENTS_DIR,
    DOWNLOADS_DIR,
    DESKTOP_DIR,
    ARTIFACTS_DIR,
    TEMP_DIR,
]

BLOCKED_PATHS = [
    "C:\\Windows",
    "C:\\Program Files",
    "C:\\Program Files (x86)",
    "C:\\ProgramData",
    "C:\\$Recycle.Bin",
    "C:\\System Volume Information",
    "C:\\Recovery",
    "C:\\Boot",
]

BLOCKED_PATH_PATTERNS = [
    "\\System32\\",
    "\\SysWOW64\\",
    "\\WinSxS\\",
    "\\.ssh\\",
    "\\.aws\\",
    "\\.gnupg\\",
    "\\.azure\\",
    "\\.kube\\",
    "\\AppData\\Local\\Microsoft\\Credentials",
    "\\AppData\\Roaming\\Microsoft\\Protect",
]

# Applications permitted for direct desktop launching without elevation
ALLOWED_COMMANDS = [
    "notepad.exe", "notepad", "mspaint.exe", "mspaint",
    "calc.exe", "calc", "calculator", "calculator.exe", "calculatorapp.exe", "explorer.exe", "explorer",
    "python", "python3", "code", "code.exe",
    "taskmgr.exe", "taskmgr", "wt.exe", "wt",
    "chrome.exe", "chrome", "msedge.exe", "msedge",
    "firefox.exe", "firefox", "brave.exe", "brave",
    "winword.exe", "excel.exe", "powerpnt.exe", "winword", "excel", "powerpnt",
    "spotify.exe", "spotify", "vlc.exe", "vlc",
    "git", "git.exe", "node", "node.exe",
    "discord.exe", "discord", "slack.exe", "slack",
    "telegram.exe", "telegram", "whatsapp.exe", "whatsapp",
]

BLOCKED_COMMANDS = [
    "format", "diskpart", "del /s", "rmdir /s /q", "rd /s",
    "reg delete", "reg add", "reg import", "net user", "net localgroup",
    "shutdown", "restart", "logoff", "runas",
    "powershell -enc", "powershell -encodedcommand",
    "cmd /c rd", "cmd /c del",
    "taskkill /f /im svchost", "taskkill /f /im lsass", "taskkill /f /im csrss",
    "schtasks /delete", "schtasks /create",
    "bcdedit", "bootrec", "cipher /w", "vssadmin delete",
]

# ─── Local AI Configuration (Ollama) ───────────────────────────────────────────
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3.5:4b"
DEFAULT_FALLBACK_MODEL = "qwen3.5:2b"
DEFAULT_VISION_MODEL = "qwen3.5:4b"

SUPPORTED_PROVIDERS = {
    "ollama": {
        "name": "Ollama (Local Offline AI)",
        "models": [DEFAULT_MODEL, DEFAULT_FALLBACK_MODEL],
        "default_model": DEFAULT_MODEL,
        "default_vision_model": DEFAULT_VISION_MODEL,
        "base_url": OLLAMA_BASE_URL,
    },
}

# ─── Performance Profiles ──────────────────────────────────────────────────────
PERFORMANCE_PROFILES = {
    "eco": {
        "label": "Eco",
        "description": "Minimum RAM/VRAM footprint; optimized for battery and heavy multitasking.",
        "prefer_fallback_model": True,
        "num_ctx": 3072,
        "max_tokens": 1024,
        "think": False,
        "keep_alive": "90s",
        "idle_unload_seconds": 90,
        "min_free_ram_gb": 2.0,
        "min_free_vram_mb": 600,
    },
    "balanced": {
        "label": "Balanced",
        "description": "Default mode balancing capability, latency, and multitasking headroom.",
        "prefer_fallback_model": False,
        "num_ctx": 4096,
        "max_auto_ctx": 8192,
        "max_tokens": 2048,
        "think": False,
        "complex_think": False,
        "keep_alive": "5m",
        "idle_unload_seconds": 300,
        "min_free_ram_gb": 2.5,
        "min_free_vram_mb": 750,
    },
    "performance": {
        "label": "Performance",
        "description": "Extended context and deeper reasoning when hardware headroom permits.",
        "prefer_fallback_model": False,
        "num_ctx": 8192,
        "max_auto_ctx": 12288,
        "max_tokens": 4096,
        "think": False,
        "complex_think": True,
        "keep_alive": "10m",
        "idle_unload_seconds": 600,
        "min_free_ram_gb": 3.0,
        "min_free_vram_mb": 900,
    },
}

# ─── Execution & Reliability Defaults ──────────────────────────────────────────
MAX_RETRIES = 2
MAX_VISION_STEPS = 12
MAX_VISION_ATTEMPTS = 3
SCRIPT_TIMEOUT_SECONDS = 60
REACT_MAX_ITERATIONS = 14
REACT_MAX_CONSECUTIVE_ERRORS = 3
AUTONOMY_LEVEL = "medium"   # "low" | "medium" | "high"

# ─── Desktop Application Settings ──────────────────────────────────────────────
APP_NAME = "ARIA"
APP_SUBTITLE = "Autonomous Responsive Intelligent Agent"
APP_VERSION = "3.0.0"
WINDOW_WIDTH = 1280
WINDOW_HEIGHT = 820
MIN_WINDOW_WIDTH = 980
MIN_WINDOW_HEIGHT = 660
THEME = "obsidian"          # "obsidian" (dark) | "ivory" (light)
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 5050          # Ephemeral/safe loopback default; auto-selects free port if occupied

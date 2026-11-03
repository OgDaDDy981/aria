"""
ARIA — Global Configuration
All constants, paths, and settings in one place.
"""

import os
from pathlib import Path

# ─── Paths ───────────────────────────────────────────────
PROJECT_DIR = Path(__file__).parent.resolve()
WORKSPACE_DIR = PROJECT_DIR / "workspace"
LOGS_DIR = PROJECT_DIR / "memory" / "logs"
KEYS_DIR = Path.home() / ".aria"
KEYS_FILE = KEYS_DIR / "keys.enc"
QUOTA_FILE = KEYS_DIR / "quota.json"
HISTORY_FILE = PROJECT_DIR / "memory" / "history.json"

FREE_TIER_LIMITS = {
    # Ollama (Local AI — unlimited)
    "llava":                     {"requests": 999999, "tokens": 999_999_999},
}

# Ensure critical directories exist
WORKSPACE_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)
KEYS_DIR.mkdir(exist_ok=True)

# ─── Safety ──────────────────────────────────────────────
BLOCKED_PATHS = [
    "C:\\Windows",
    "C:\\$Recycle.Bin",
    "C:\\System Volume Information",
]

BLOCKED_PATH_PATTERNS = [
    "\\System32\\",
    "\\SysWOW64\\",
]

# Expanded to allow user-installed apps and common dev tools
ALLOWED_COMMANDS = [
    # System apps
    "notepad.exe", "wordpad.exe", "mspaint.exe", "notepad", "wordpad", "mspaint",
    "calc.exe", "calc", "explorer.exe", "explorer", "write.exe",
    "python", "python3", "pip", "pip3",
    "code", "code.exe",
    "taskmgr.exe", "taskmgr",
    "wt.exe", "wt",
    # Browsers
    "chrome.exe", "chrome", "msedge.exe", "msedge", "firefox.exe", "firefox",
    "opera.exe", "opera", "brave.exe", "brave",
    # Office
    "winword.exe", "excel.exe", "powerpnt.exe", "winword", "excel", "powerpnt",
    # Shells
    "powershell.exe", "cmd.exe",
    # Media
    "spotify.exe", "spotify", "vlc.exe", "vlc",
    # Dev
    "git", "git.exe", "node", "node.exe", "npm", "npm.cmd",
    # Comms
    "discord.exe", "discord", "slack.exe", "slack", "telegram.exe", "telegram",
    "whatsapp.exe", "whatsapp",
    # Other popular
    "steam.exe", "steam", "obs64.exe", "obs",
    "figma.exe", "figma", "postman.exe", "postman",
]

BLOCKED_COMMANDS = [
    "format", "diskpart", "del /s", "rmdir /s /q",
    "reg delete", "reg add", "net user", "net localgroup",
    "shutdown", "restart", "logoff",
    "powershell -enc", "powershell -encodedcommand",
    "cmd /c rd", "cmd /c del",
    "taskkill /f /im", "schtasks /delete",
    "bcdedit", "bootrec", "cipher /w",
]

# ─── LLM Models ─────────────────────────────────────────
SUPPORTED_PROVIDERS = {
    "ollama": {
        "name": "Ollama (Local Offline AI)",
        "models": [
            "llava"
        ],
        "default_model": "llava",
        "default_vision_model": "llava",
        "base_url": "http://localhost:11434/v1",
    },
}

# ─── Agent Settings ──────────────────────────────────────
MAX_RETRIES = 2
MAX_VISION_STEPS = 15              # Max individual actions per vision objective (one-at-a-time loop)
MAX_VISION_ATTEMPTS = 3            # Max retries if a single action fails to change the screen
SCRIPT_TIMEOUT_SECONDS = 120
CONFIDENCE_AUTO_THRESHOLD = 0.8
CONFIDENCE_ASK_THRESHOLD = 0.5
AUTONOMY_LEVEL = "medium"      # "low" (paranoid), "medium" (balanced), "high" (trusting)

# ─── ReAct Loop Settings ─────────────────────────────────
REACT_MAX_ITERATIONS = 15          # Max tool calls per task
REACT_MAX_CONSECUTIVE_ERRORS = 3   # Give up after N consecutive tool failures

# ─── Rate Limiting (tuned to reduce wasted API calls) ───
RATE_LIMIT_INTERVALS = {
    "ollama": 0.0,
}

# ─── UI Settings ─────────────────────────────────────────
APP_NAME = "ARIA — Desktop AI Agent"
APP_VERSION = "2.0.0"
WINDOW_WIDTH = 1100
WINDOW_HEIGHT = 750
THEME = "dark"

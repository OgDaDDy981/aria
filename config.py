"""
ARIA — Global Configuration
All constants, paths, and settings for local-first desktop automation.
"""

import os
from pathlib import Path

# ─── Paths ───────────────────────────────────────────────
PROJECT_DIR = Path(__file__).parent.resolve()
WORKSPACE_DIR = PROJECT_DIR / "workspace"
LOGS_DIR = PROJECT_DIR / "memory" / "logs"
CONFIG_DIR = Path.home() / ".aria"
PREFERENCES_FILE = CONFIG_DIR / "preferences.json"
HISTORY_FILE = PROJECT_DIR / "memory" / "history.json"

USER_HOME = Path.home()
DOCUMENTS_DIR = USER_HOME / "Documents"
DOWNLOADS_DIR = USER_HOME / "Downloads"
DESKTOP_DIR = USER_HOME / "Desktop"

# Ensure critical directories exist
WORKSPACE_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_DIR.mkdir(exist_ok=True)
DOCUMENTS_DIR.mkdir(exist_ok=True)
DOWNLOADS_DIR.mkdir(exist_ok=True)
DESKTOP_DIR.mkdir(exist_ok=True)

# ─── Safety & Sandboxing ─────────────────────────────────
# Authorized user paths where ARIA can create, read, and manage user files
ALLOWED_USER_ROOTS = [
    WORKSPACE_DIR,
    DOCUMENTS_DIR,
    DOWNLOADS_DIR,
    DESKTOP_DIR,
    USER_HOME,
]

# Strictly protected Windows system directories
BLOCKED_PATHS = [
    "C:\\Windows",
    "C:\\$Recycle.Bin",
    "C:\\System Volume Information",
    "C:\\Recovery",
    "C:\\Boot",
]

BLOCKED_PATH_PATTERNS = [
    "\\System32\\",
    "\\SysWOW64\\",
    "\\WinSxS\\",
]

# Allowed applications for desktop automation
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
    # Communication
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

# ─── Local LLM Configuration (Ollama) ────────────────────
# Strictly enforce 100% offline local inference (disable cloud features)
os.environ["OLLAMA_NO_CLOUD"] = "1"

OLLAMA_BASE_URL = "http://127.0.0.1:11434"
OLLAMA_OPENAI_URL = "http://127.0.0.1:11434/v1"
DEFAULT_MODEL = "llava"
DEFAULT_VISION_MODEL = "llava"

SUPPORTED_PROVIDERS = {
    "ollama": {
        "name": "Ollama (Local Offline AI)",
        "models": ["llava"],
        "default_model": "llava",
        "default_vision_model": "llava",
        "base_url": OLLAMA_OPENAI_URL,
    },
}

# ─── Agent Execution Settings ────────────────────────────
MAX_RETRIES = 2
MAX_VISION_STEPS = 15
MAX_VISION_ATTEMPTS = 3
SCRIPT_TIMEOUT_SECONDS = 120
AUTONOMY_LEVEL = "medium"      # "low" (paranoid), "medium" (balanced), "high" (trusting)

# ─── ReAct Loop Settings ─────────────────────────────────
REACT_MAX_ITERATIONS = 15          # Max tool calls per task
REACT_MAX_CONSECUTIVE_ERRORS = 3   # Give up after N consecutive tool failures

# ─── UI & Application Settings ───────────────────────────
APP_NAME = "ARIA — Autonomous Desktop AI Agent"
APP_VERSION = "2.1.0"
WINDOW_WIDTH = 1100
WINDOW_HEIGHT = 750
THEME = "dark"
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 5000

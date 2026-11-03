"""
ARIA — Encrypted API Key Storage
Stores API keys locally using Fernet symmetric encryption.
Keys are tied to the machine via a machine-specific salt.
"""

import json
import os
import platform
import hashlib
import base64
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from config import KEYS_DIR, KEYS_FILE


def _get_machine_key() -> bytes:
    """Generate a Fernet key derived from machine-specific info."""
    machine_id = f"{platform.node()}-{platform.machine()}-{os.getlogin()}-ARIA-SALT-v1"
    digest = hashlib.sha256(machine_id.encode()).digest()
    return base64.urlsafe_b64encode(digest)


def _get_fernet() -> Fernet:
    """Get a Fernet instance with the machine-derived key."""
    return Fernet(_get_machine_key())


def save_api_key(provider: str, api_key: str) -> None:
    """No-op: ARIA runs 100% locally with Ollama (no API keys used)."""
    pass


def load_api_key(provider: str) -> str | None:
    """Local offline operation: no API keys exist."""
    return None


def load_all_keys() -> dict:
    """Local offline operation: no external API keys stored."""
    return {}


def delete_api_key(provider: str) -> bool:
    return True


def has_api_key(provider: str) -> bool:
    """Returns True exclusively for local Ollama."""
    return provider == "ollama"


def get_configured_providers() -> list[str]:
    """Return local offline providers."""
    return ["ollama"]


# ── Model Preference Persistence ──────────────────────────────────────────────

_PREFS_FILE = KEYS_DIR / "preferences.json"

def save_model_preference(provider: str, model: str) -> None:
    """Persist the user's preferred provider/model to disk."""
    prefs = load_model_preference()
    prefs["provider"] = provider
    prefs["model"] = model
    _PREFS_FILE.write_text(json.dumps(prefs))

def load_model_preference() -> dict:
    """Load the user's preferred provider/model from disk."""
    if not _PREFS_FILE.exists():
        return {"provider": "ollama", "model": "llava"}
    try:
        data = json.loads(_PREFS_FILE.read_text())
        if not data.get("provider"):
            data["provider"] = "ollama"
            data["model"] = "llava"
        return data
    except (json.JSONDecodeError, OSError):
        return {"provider": "ollama", "model": "llava"}

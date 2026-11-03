"""
ARIA — Settings and Preferences Storage
Persists user configuration (preferred local model, autonomy level, settings).
No cloud API keys required — 100% local operation.
"""

import json
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from config import CONFIG_DIR, PREFERENCES_FILE, DEFAULT_MODEL, DEFAULT_VISION_MODEL


def save_model_preference(provider: str, model: str) -> None:
    """Persist the user's preferred local model to disk."""
    prefs = load_model_preference()
    prefs["provider"] = "ollama"
    prefs["model"] = model
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    PREFERENCES_FILE.write_text(json.dumps(prefs, indent=2), encoding="utf-8")


def load_model_preference() -> dict:
    """Load the user's preferred local model from disk."""
    if not PREFERENCES_FILE.exists():
        return {"provider": "ollama", "model": DEFAULT_MODEL, "vision_model": DEFAULT_VISION_MODEL}
    try:
        data = json.loads(PREFERENCES_FILE.read_text(encoding="utf-8"))
        if not data.get("provider"):
            data["provider"] = "ollama"
        if not data.get("model"):
            data["model"] = DEFAULT_MODEL
        return data
    except (json.JSONDecodeError, OSError):
        return {"provider": "ollama", "model": DEFAULT_MODEL, "vision_model": DEFAULT_VISION_MODEL}


def get_configured_providers() -> list[str]:
    """Return configured providers (Ollama is the local provider)."""
    return ["ollama"]


# Backward compatibility stubs for UI components that check has_api_key / load_api_key
def has_api_key(provider: str) -> bool:
    return provider == "ollama"

def load_api_key(provider: str) -> str | None:
    return "ollama" if provider == "ollama" else None

def save_api_key(provider: str, api_key: str) -> None:
    pass

def delete_api_key(provider: str) -> bool:
    return True

def load_all_keys() -> dict:
    return {"ollama": "local"}

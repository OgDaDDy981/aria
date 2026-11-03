"""
ARIA — Command History & Memory
Saves all user commands and maintains conversation context.
"""

import json
import datetime
from pathlib import Path
from collections import deque

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from config import HISTORY_FILE


class CommandHistory:
    """Persistent command history stored as JSON."""

    def __init__(self):
        self._history: list[dict] = []
        self._load()

    def _load(self):
        """Load history from disk."""
        if HISTORY_FILE.exists():
            try:
                self._history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._history = []

    def _save(self):
        """Write history to disk."""
        HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        HISTORY_FILE.write_text(
            json.dumps(self._history, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def add(self, command: str, result: str, status: str = "success", steps: list | None = None):
        """Record a completed command."""
        entry = {
            "timestamp": datetime.datetime.now().isoformat(),
            "command": command,
            "result": result,
            "status": status,
            "steps": steps or [],
        }
        self._history.append(entry)
        # Keep last 200 entries
        if len(self._history) > 200:
            self._history = self._history[-200:]
        self._save()

    def get_recent(self, count: int = 20) -> list[dict]:
        """Get recent command history."""
        return self._history[-count:]

    def get_all(self) -> list[dict]:
        return list(self._history)

    def clear(self):
        self._history = []
        self._save()


class ConversationMemory:
    """Maintains a sliding window of recent interactions for context."""

    def __init__(self, max_pairs: int = 15):
        self.max_pairs = max_pairs
        # Deque stores tuples of (role, text)
        self._messages: deque[tuple[str, str]] = deque(maxlen=max_pairs * 2)

    def add_interaction(self, user_text: str, agent_text: str):
        self._messages.append(("User", user_text))
        self._messages.append(("ARIA", agent_text))

    def get_context_string(self) -> str:
        if not self._messages:
            return ""
        
        context = "Previous Conversation Context:\n"
        for role, text in self._messages:
            context += f"{role}: {text}\n"
        return context.strip()

    def clear(self):
        self._messages.clear()

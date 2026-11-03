"""
ARIA — Model Performance & Usage Monitor
Monitors local model response times, call counts, and operational health.
"""

import time
import json
from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from config import CONFIG_DIR
from memory.logger import logger

STATS_FILE = CONFIG_DIR / "model_stats.json"


class QuotaTracker:
    """Tracks local model performance, request latency, and session call counts."""

    def __init__(self):
        self._stats = self._load()
        self._response_times = []

    def _load(self) -> dict:
        if not STATS_FILE.exists():
            return {"total_calls": 0, "total_errors": 0, "avg_response_ms": 0, "models": {}}
        try:
            with open(STATS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"total_calls": 0, "total_errors": 0, "avg_response_ms": 0, "models": {}}

    def _save(self):
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            with open(STATS_FILE, "w", encoding="utf-8") as f:
                json.dump(self._stats, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save model stats: {e}", "PERF")

    def log_usage(self, model: str, duration_ms: int = 0, tokens: int = 0):
        """Log local inference usage and latency."""
        self._stats["total_calls"] = self._stats.get("total_calls", 0) + 1
        
        models = self._stats.setdefault("models", {})
        m_stat = models.setdefault(model, {"calls": 0, "total_ms": 0, "avg_ms": 0})
        m_stat["calls"] += 1
        if duration_ms > 0:
            m_stat["total_ms"] += duration_ms
            m_stat["avg_ms"] = int(m_stat["total_ms"] / m_stat["calls"])
            self._response_times.append(duration_ms)
            if len(self._response_times) > 50:
                self._response_times.pop(0)
            self._stats["avg_response_ms"] = int(sum(self._response_times) / len(self._response_times))

        self._save()

    def log_error(self, model: str):
        self._stats["total_errors"] = self._stats.get("total_errors", 0) + 1
        self._save()

    def get_stats(self) -> dict:
        return dict(self._stats)

    # Compatibility methods for any callers expecting quota methods
    def is_exhausted(self, model: str) -> bool:
        # Local models are never quota exhausted
        return False

    def mark_exhausted(self, model: str):
        pass

    def get_remaining(self, model: str) -> dict:
        return {"requests": 999999, "tokens": 999999999}

    def get_best_available_model(self, models: list[str]) -> str | None:
        return models[0] if models else None

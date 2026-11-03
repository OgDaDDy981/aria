"""
ARIA — Quota Tracker (v2)
Tracks API request AND token usage locally to implement Intelligent Quota-Aware Routing.
Changes from v1:
  - FREE_TIER_LIMITS is now { model: {requests: N, tokens: N} }
  - is_exhausted() checks BOTH request count and token count
  - Added get_best_available_model() for smarter routing
"""

import json
from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from config import QUOTA_FILE, FREE_TIER_LIMITS
from memory.logger import logger


# Default limits for models not in FREE_TIER_LIMITS
_DEFAULT_LIMITS = {"requests": 1000, "tokens": 5_000_000}


def _get_limits(model: str) -> dict:
    """Return the {requests, tokens} limits for a model, with safe defaults."""
    limits = FREE_TIER_LIMITS.get(model, _DEFAULT_LIMITS)
    # Backwards compat: if someone still has an old int-style limit in config
    if isinstance(limits, int):
        return {"requests": limits, "tokens": 5_000_000}
    return limits


class QuotaTracker:
    def __init__(self):
        self._cache = self._load()

    def _get_today_date_str(self):
        return datetime.now().strftime("%Y-%m-%d")

    def _load(self) -> dict:
        if not QUOTA_FILE.exists():
            return {}
        try:
            with open(QUOTA_FILE, "r") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save(self):
        try:
            QUOTA_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(QUOTA_FILE, "w") as f:
                json.dump(self._cache, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save quota: {e}", "QUOTA")

    def _strip_provider(self, model: str) -> str:
        """Remove provider prefix like 'gemini:gemini-2.5-flash' → 'gemini-2.5-flash'."""
        if ":" in model:
            model = model.split(":", 1)[1]
        return model

    def _init_model_today(self, model: str):
        today = self._get_today_date_str()
        if model not in self._cache:
            self._cache[model] = {"date": today, "requests": 0, "tokens": 0, "exhausted": False}
        elif self._cache[model].get("date") != today:
            # New day — reset all counters
            self._cache[model] = {"date": today, "requests": 0, "tokens": 0, "exhausted": False}

    def log_usage(self, model: str, requests: int = 1, tokens: int = 0):
        """Log successful API usage (both requests and tokens)."""
        model = self._strip_provider(model)
        self._init_model_today(model)
        self._cache[model]["requests"] += requests
        self._cache[model]["tokens"] += tokens

        limits = _get_limits(model)
        req_limit = limits["requests"]
        tok_limit = limits["tokens"]

        if self._cache[model]["requests"] >= req_limit:
            self._cache[model]["exhausted"] = True
            logger.warning(f"Daily REQUEST limit reached for {model} ({req_limit} reqs)", "QUOTA")
        elif self._cache[model]["tokens"] >= tok_limit:
            self._cache[model]["exhausted"] = True
            logger.warning(f"Daily TOKEN limit reached for {model} ({tok_limit} tokens)", "QUOTA")

        self._save()

    def mark_exhausted(self, model: str):
        """Mark a model as temporarily exhausted (called when catching a quota/rate error from the API).
        
        Uses a cooldown system: model is considered exhausted for COOLDOWN_SECONDS,
        then automatically becomes available again. This handles per-minute rate limits
        (e.g., Gemini's 10 RPM) without permanently killing the model for the day.
        """
        import time
        model = self._strip_provider(model)
        self._init_model_today(model)
        self._cache[model]["exhausted_at"] = time.time()
        self._save()
        logger.warning(f"Model {model} marked exhausted (cooldown 120s)", "QUOTA")

    def is_exhausted(self, model: str) -> bool:
        """Check if a model has hit its daily request/token limit or is in cooldown.
        
        Cooldown-based: if model was marked exhausted by an API error, it recovers
        after 120 seconds (handles per-minute rate limits gracefully).
        Counter-based: if model exceeded configured daily limits, it stays exhausted.
        """
        import time
        model = self._strip_provider(model)
        self._init_model_today(model)

        # Check cooldown-based exhaustion (API 429 errors)
        exhausted_at = self._cache[model].get("exhausted_at", 0)
        if exhausted_at:
            elapsed = time.time() - exhausted_at
            if elapsed < 120:  # 2-minute cooldown
                return True
            else:
                # Cooldown expired — model is available again
                self._cache[model]["exhausted_at"] = 0
                self._cache[model]["exhausted"] = False
                self._save()

        # Legacy flag check (clear it if no timestamp)
        if self._cache[model].get("exhausted", False) and not exhausted_at:
            self._cache[model]["exhausted"] = False
            self._save()

        # Check counter-based exhaustion (actual usage tracking)
        limits = _get_limits(model)
        reqs = self._cache[model].get("requests", 0)
        tokens = self._cache[model].get("tokens", 0)

        return reqs >= limits["requests"] or tokens >= limits["tokens"]

    def get_remaining(self, model: str) -> dict:
        """Returns estimated remaining {requests, tokens}, or 0s if exhausted."""
        model = self._strip_provider(model)
        if self.is_exhausted(model):
            return {"requests": 0, "tokens": 0}

        limits = _get_limits(model)
        reqs = self._cache[model].get("requests", 0)
        tokens = self._cache[model].get("tokens", 0)
        return {
            "requests": max(0, limits["requests"] - reqs),
            "tokens": max(0, limits["tokens"] - tokens),
        }

    def get_best_available_model(self, models: list[str]) -> str | None:
        """Given a list of model names, return the one with the most remaining
        requests that is NOT exhausted. Returns None if all are exhausted."""
        best_model = None
        best_remaining = -1

        for m in models:
            if self.is_exhausted(m):
                continue
            remaining = self.get_remaining(m)
            score = remaining["requests"]  # primary sort key
            if score > best_remaining:
                best_remaining = score
                best_model = m

        return best_model

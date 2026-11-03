"""
ARIA — Model Router (v3.0)
OVERHAUL:
  - Removed "Strict Mode" trap — if the user's preferred provider is exhausted,
    the router now AUTOMATICALLY falls back to other configured providers instead
    of crashing.
  - Integrated with QuotaTracker v2 (tracks both requests AND tokens).
  - Unified generate() and generate_json() flow to reduce code duplication.
  - Clean human-readable error messages for 402/401/429/503.
  - Request timeout to prevent 15s+ hangs.
  - Provider error tracking to skip known-dead providers.
"""

import time
from datetime import datetime
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from models.base_client import BaseLLMClient, LLMResponse
from models.ollama_client import OllamaClient
from memory.key_store import load_model_preference
from memory.logger import logger
from memory.quota_tracker import QuotaTracker
from config import SUPPORTED_PROVIDERS, RATE_LIMIT_INTERVALS

# ── Task → Provider preference order ─────────────────────────────────────────
# The Router will try the first provider/model in the list.
# If it fails, it cascades down to the fallbacks.
# Using 'llava' for ALL tasks to prevent VRAM overflow on 6GB GPUs.
# This single multimodal model acts as both the brain and the eyes.
TASK_ROUTING = {
    "general":      [("ollama", "llava")],
    "content":      [("ollama", "llava")],
    "tool_calling": [("ollama", "llava")],
    "planning":     [("ollama", "llava")],
    "coding":       [("ollama", "llava")],
    "code":         [("ollama", "llava")],
    "reasoning":    [("ollama", "llava")],
    "ocr":          [("ollama", "llava")],
    "safety":       [("ollama", "llava")],
    "vision":       [("ollama", "llava")],
}

CLIENT_CLASSES = {
    "ollama":   OllamaClient,
}

# ── Human-friendly error translation ─────────────────────────────────────────
def _friendly_error(raw: str, provider: str) -> str:
    """Convert raw errors to actionable user messages."""
    r = raw.lower()
    if "connect" in r or "refused" in r or "offline" in r:
        return "❌ Could not connect to Ollama. Please ensure Ollama is running on your machine."
    if "not found" in r or "pull" in r:
        return f"❌ Model not found in Ollama. Run: ollama pull {provider}"
    return raw


class ModelRouter:
    """Routes LLM requests to the correct provider/model.

    v3 FLOW:
    1. Try the user's preferred model.
    2. If it fails/exhausted, try other models from the SAME provider.
    3. If the entire provider is exhausted/dead, AUTOMATICALLY try other
       configured providers (cross-provider fallback).
    4. Only give up when ALL configured providers fail.
    """

    def __init__(self):
        self._clients: dict[str, BaseLLMClient] = {}
        self._preferred_provider: str | None = None
        self._preferred_model:    str | None = None
        self._last_request:       dict[str, float] = {}
        self._cache:              dict[str, LLMResponse] = {}
        self._req_count:          int = 0
        self._quota_tracker = QuotaTracker()
        # Providers that returned hard errors this session — skip them in auto-routing
        self._dead_providers:     set[str] = set()
        # Models with cooldown: model_key -> timestamp when marked dead
        # Recovers after _MODEL_COOLDOWN seconds
        self._dead_models:        dict[str, float] = {}
        self._MODEL_COOLDOWN = 120  # seconds
        self._last_reset_date: str = datetime.now().strftime('%Y-%m-%d')

    # ── Preference ────────────────────────────────────────────────────────────

    def set_preferred(self, provider: str, model: str | None = None):
        if provider not in SUPPORTED_PROVIDERS:
            logger.warning(f"Unknown provider '{provider}'", "ROUTER")
            return
        self._preferred_provider = provider
        self._preferred_model = model or SUPPORTED_PROVIDERS[provider].get("default_model")
        # Clear cached client so the new model takes effect immediately
        for k in list(self._clients):
            if k.startswith(provider):
                del self._clients[k]
        # Un-dead the provider when user explicitly re-selects it
        self._dead_providers.discard(provider)
        # Clear dead models for this provider
        self._dead_models = {k: v for k, v in self._dead_models.items() if not k.startswith(f"{provider}:")}
        logger.info(f"Model locked: {provider}/{self._preferred_model}", "ROUTER")

    def get_preferred_info(self) -> tuple[str | None, str | None]:
        return self._preferred_provider, self._preferred_model

    # ── Client management ─────────────────────────────────────────────────────

    def _get_or_create_client(self, provider: str,
                               model: str | None = None) -> BaseLLMClient | None:
        provider = "ollama"
        actual_model = model or SUPPORTED_PROVIDERS.get(provider, {}).get("default_model", "llava")
        key = f"{provider}:{actual_model}"
        if key in self._clients:
            return self._clients[key]
        client = OllamaClient("ollama", actual_model)
        if client.initialize():
            self._clients[key] = client
            logger.info(f"Initialized Ollama client with model {actual_model}", "ROUTER")
            return client
        logger.error(f"Failed to initialize Ollama client for model {actual_model}. Is Ollama running on http://localhost:11434?", "ROUTER")
        return None

    # ── Rate limiting ─────────────────────────────────────────────────────────

    def _throttle(self, provider: str):
        interval = RATE_LIMIT_INTERVALS.get(provider, 1.0)
        elapsed  = time.time() - self._last_request.get(provider, 0)
        if elapsed < interval:
            wait = interval - elapsed
            logger.info(f"Throttling {provider} for {wait:.1f}s", "ROUTER")
            time.sleep(wait)
        self._last_request[provider] = time.time()

    # ── Error classification ──────────────────────────────────────────────────

    def _is_hard_error(self, err: str) -> bool:
        """Hard errors should NOT trigger fallback — they won't work anywhere.
        Only auth/billing failures kill the whole provider."""
        e = err.lower()
        return any(x in e for x in [
            "insufficient balance",
            "invalid credentials", "incorrect credentials",
        ]) or any(x in err for x in [
            "'code': 402", "'code': 401",
            '"code": 402', '"code": 401',
            "status: 402", "status: 401",
            "HTTP 401", "HTTP 402",
            "code 401", "code 402",
        ])

    def _is_quota_error(self, err: str) -> bool:
        """Quota/rate-limit errors — the model is temporarily or daily exhausted."""
        e = err.lower()
        return any(x in e for x in [
            "resource_exhausted", "quota",
        ])

    def _is_rate_limit_error(self, err: str) -> bool:
        """Burst rate limit (429) — temporary, can be retried with backoff."""
        e = err.lower()
        return any(x in e for x in [
            "429", "rate_limit", "too many requests",
        ])

    def clear_dead_models(self):
        """Reset temporarily dead models and providers."""
        self._dead_models.clear()
        self._dead_providers.clear()
        logger.info("Cleared dead models and providers cache", "ROUTER")

    def _is_soft_error(self, err: str) -> bool:
        """Soft errors might work on a different provider/model."""
        e = err.lower()
        return any(x in e for x in [
            "429", "rate_limit", "resource_exhausted", "quota",
            "503", "overloaded", "service unavailable",
            "timeout", "timed out", "time out", "deadline", "connection", "network",
        ])

    # ── Try a single provider (all its models) ────────────────────────────────

    def _try_provider(self, provider: str, preferred_model: str | None,
                      prompt: str, system_prompt: str,
                      use_json: bool = False) -> LLMResponse | None:
        """Attempt to get a response from a single provider, trying all its models.
        Returns the LLMResponse on success, or the last failure response, or None."""
        if provider in self._dead_providers:
            return None

        models_to_try = []
        if preferred_model:
            models_to_try.append(preferred_model)
        # Add remaining models from the provider
        all_models = SUPPORTED_PROVIDERS.get(provider, {}).get("models", [])
        for m in all_models:
            if m not in models_to_try:
                models_to_try.append(m)

        last_resp = None
        max_retries = 3

        for model_to_try in models_to_try:
            model_key = f"{provider}:{model_to_try}"
            if model_key in self._dead_models:
                if time.time() - self._dead_models[model_key] < self._MODEL_COOLDOWN:
                    continue
                else:
                    del self._dead_models[model_key]  # Cooldown expired, revive

            if self._quota_tracker.is_exhausted(model_to_try):
                logger.warning(f"Skipping {model_to_try} — quota tracker shows exhausted.", "ROUTER")
                continue

            client = self._get_or_create_client(provider, model_to_try)
            if not client:
                continue

            is_fallback = (model_to_try != (preferred_model or models_to_try[0]))

            for attempt in range(max_retries):
                if not is_fallback or attempt > 0:
                    self._throttle(provider)

                resp = client.generate_json(prompt, system_prompt) if use_json else client.generate(prompt, system_prompt)

                if resp.success:
                    # Log token usage to quota tracker
                    self._quota_tracker.log_usage(model_to_try, tokens=getattr(resp, 'tokens_used', 0))
                    if is_fallback:
                        logger.info(f"{'JSON ' if use_json else ''}Fallback SUCCESS: Using {model_to_try}", "ROUTER")
                    return resp

                last_resp = resp
                err_lower = (resp.error or "").lower()

                # 404 — model doesn't exist, kill instantly
                if "404" in err_lower or "not_found" in err_lower:
                    logger.warning(f"Model {model_to_try} does not exist (404). Skipping.", "ROUTER")
                    self._dead_models[model_key] = time.time() + 86400  # 404 = dead for 24h
                    break

                # Hard auth/billing error — kill entire provider
                if self._is_hard_error(err_lower):
                    logger.error(f"Hard error for {provider}: {err_lower[:150]}", "ROUTER")
                    self._dead_providers.add(provider)
                    return last_resp  # exit immediately

                # Daily quota exhausted (RESOURCE_EXHAUSTED / quota) — don't retry, move on immediately
                # MUST be checked BEFORE burst rate limit, because daily quota
                # returns "429 RESOURCE_EXHAUSTED" which matches both checks
                if self._is_quota_error(err_lower):
                    logger.warning(f"Quota exhausted for {model_to_try}. Skipping to next.", "ROUTER")
                    self._quota_tracker.mark_exhausted(model_to_try)
                    self._dead_models[model_key] = time.time()
                    break

                # Burst rate limit (429 without quota keywords) — retry with backoff
                if self._is_rate_limit_error(err_lower):
                    if attempt < max_retries - 1:
                        wait_time = 1
                        logger.warning(f"Rate limited on {model_to_try}, waiting {wait_time}s (attempt {attempt+1}/{max_retries})...", "ROUTER")
                        time.sleep(wait_time)
                    else:
                        logger.warning(f"Exhausted retries for {model_to_try}, marking dead.", "ROUTER")
                        self._dead_models[model_key] = time.time()
                    continue  # retry the same model

                # Other soft error (503, timeout) — retry with backoff
                if self._is_soft_error(err_lower):
                    if attempt < max_retries - 1:
                        wait_time = 0.5
                        logger.warning(f"Soft error on {model_to_try}, waiting {wait_time}s...", "ROUTER")
                        time.sleep(wait_time)
                    else:
                        logger.warning(f"Exhausted retries for soft error on {model_to_try}", "ROUTER")
                        self._dead_models[model_key] = time.time() - self._MODEL_COOLDOWN + 10  # Brief 10s cooldown
                    continue

                # Unknown error — don't retry, try next model
                logger.error(f"Unknown error for {model_to_try}: {err_lower[:150]}", "ROUTER")
                self._dead_models[model_key] = time.time()
                break

            if provider in self._dead_providers:
                break

        return last_resp  # may be None if no models were tried at all

    # ── Core generate ─────────────────────────────────────────────────────────

    def generate(self, prompt: str, system_prompt: str = "",
                 task_type: str = "general") -> LLMResponse:
        return self._route(prompt, system_prompt, task_type, use_json=False)

    def generate_json(self, prompt: str, system_prompt: str = "",
                      task_type: str = "general") -> LLMResponse:
        return self._route(prompt, system_prompt, task_type, use_json=True)
        
    def generate_vision(self, prompt: str, image_bytes: bytes, task_type: str = "vision") -> LLMResponse:
        """
        Specialized routing for multimodal tasks with provider fallback.
        """
        last_resp = None
        order = self._build_provider_order(task_type)
        
        for provider, preferred_model in order:
            client = self._get_or_create_client(provider, preferred_model)
            if not client:
                continue
                
            if hasattr(client, "generate_vision"):
                resp = client.generate_vision(prompt, image_bytes)
                last_resp = resp
                
                if resp.success:
                    return resp
                
                # If failed, log and try next model
                logger.warning(f"Vision provider {provider} (model {preferred_model}) failed: {resp.error}", "ROUTER")
                err_lower = str(resp.error or "").lower()
                # Only kill entire provider on hard auth errors
                if self._is_hard_error(err_lower):
                    self._dead_providers.add(provider)
                else:
                    model_key = f"{provider}:{preferred_model or 'default'}"
                    self._dead_models[model_key] = time.time()
            else:
                logger.warning(f"Provider {provider} does not support generate_vision.", "ROUTER")
                
        return last_resp or LLMResponse(
            text="", model="none", provider="ollama", success=False,
            error="Local model (llava) failed to respond. Please make sure Ollama is running on http://localhost:11434."
        )

    def _check_daily_reset(self):
        today = datetime.now().strftime('%Y-%m-%d')
        if today != self._last_reset_date:
            logger.info(f"New day detected ({self._last_reset_date} → {today}). Resetting dead models.", "ROUTER")
            self._dead_models.clear()
            self._dead_providers.clear()
            self._last_reset_date = today

    def _route(self, prompt: str, system_prompt: str,
               task_type: str, use_json: bool) -> LLMResponse:
        """Unified routing logic for both generate() and generate_json()."""
        self._check_daily_reset()
        self._req_count += 1

        import hashlib
        
        # Cache check
        prefix = "json|" if use_json else ""
        prompt_hash = hashlib.md5(prompt.encode('utf-8', errors='ignore')).hexdigest()
        sys_hash = hashlib.md5(system_prompt.encode('utf-8', errors='ignore')).hexdigest()
        ck = f"{prefix}{prompt_hash}|{sys_hash}"
        if ck in self._cache:
            logger.info("Cache hit (zero cost)", "ROUTER")
            return self._cache[ck]

        # Build the ordered list of providers to try
        providers_to_try = self._build_provider_order(task_type)

        if not providers_to_try:
            return LLMResponse(
                text="", model="none", provider="ollama", success=False,
                error="Ollama service is not reachable. Please start Ollama on your laptop."
            )

        last_resp = None

        for provider, preferred_model in providers_to_try:
            resp = self._try_provider(provider, preferred_model, prompt, system_prompt, use_json)

            if resp and resp.success:
                self._cache[ck] = resp
                return resp

            if resp:
                last_resp = resp

        # All local models failed
        if last_resp:
            last_resp.error = _friendly_error(last_resp.error or "", last_resp.provider)
            return last_resp

        return LLMResponse(
            text="", model="none", provider="ollama", success=False,
            error="Ollama is not running. Please make sure Ollama is running on http://localhost:11434."
        )

    def _build_provider_order(self, task_type: str) -> list[tuple[str, str | None]]:
        """Build the ordered list of (provider, model) to try locally."""
        result: list[tuple[str, str | None]] = []
        seen: set[str] = set()

        # Preferred model first if valid
        if self._preferred_model:
            m = self._preferred_model
            result.append(("ollama", m))
            seen.add(f"ollama:{m}")
        else:
            result.append(("ollama", "llava"))
            seen.add("ollama:llava")

        # Task specific models
        order = TASK_ROUTING.get(task_type, TASK_ROUTING.get("general", []))
        for item in order:
            p, m = item
            key = f"{p}:{m or 'default'}"
            if key not in seen:
                result.append((p, m))
                seen.add(key)

        return result

    # ── Utilities ─────────────────────────────────────────────────────────────

    def get_available_providers(self) -> list[str]:
        return ["ollama"]

    def get_dead_providers(self) -> list[str]:
        return []

    def revive_provider(self, provider: str):
        pass

    def clear_clients(self):
        self._clients.clear()
        self._last_request.clear()
        self._cache.clear()
        self._dead_providers.clear()
        self._dead_models.clear()

    def get_request_count(self) -> int:
        return self._req_count

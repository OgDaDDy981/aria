"""
ARIA — Model Router (Local-First AI v4.0)
High-performance router for local models running on Ollama.
Features:
  - Dynamic discovery of installed local models from Ollama /api/tags
  - Native JSON constrained generation
  - Multi-task routing (vision, content, reasoning, coding)
  - Zero cloud dependencies, zero external tokens, 100% private
  - Health checks & auto-recovery
"""

import time
import threading
from typing import Callable, Optional
from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from models.base_client import BaseLLMClient, LLMResponse
from models.ollama_client import OllamaClient
from memory.key_store import load_model_preference, save_model_preference
from memory.logger import logger
from memory.quota_tracker import QuotaTracker
from config import DEFAULT_MODEL, DEFAULT_VISION_MODEL

CLIENT_CLASSES = {
    "ollama": OllamaClient,
}


def _friendly_error(raw: str, model: str) -> str:
    """Convert raw errors into actionable user diagnostics."""
    r = raw.lower()
    if "connect" in r or "refused" in r or "10061" in r or "offline" in r:
        return "❌ Could not connect to Ollama. Please ensure Ollama is running on your machine (http://127.0.0.1:11434)."
    if "not found" in r or "404" in r:
        return f"❌ Model '{model}' not found in Ollama. Pull it in terminal via: ollama pull {model}"
    return raw


class ModelRouter:
    """Routes LLM requests to local Ollama models with capability awareness."""

    def __init__(self):
        self._clients: dict[str, BaseLLMClient] = {}
        self._preferred_model: str = DEFAULT_MODEL
        self._preferred_provider: str = "ollama"
        self._cache: dict[str, LLMResponse] = {}
        self._req_count: int = 0
        self._perf_tracker = QuotaTracker()
        
        # Load persisted preference
        prefs = load_model_preference()
        self._preferred_model = prefs.get("model", DEFAULT_MODEL)
        self._cached_models: list[str] = []
        self._cached_models_time: float = 0.0
        self._cached_online: bool = True
        self._cached_online_time: float = 0.0

    def set_preferred(self, provider: str, model: str | None = None):
        """Set user's active model choice."""
        self._preferred_provider = "ollama"
        if model:
            self._preferred_model = model
            save_model_preference("ollama", model)
        # Clear cached client for this model so changes take effect immediately
        for k in list(self._clients):
            if model and model in k:
                del self._clients[k]
        logger.info(f"Model selected: ollama/{self._preferred_model}", "ROUTER")

    def get_preferred_info(self) -> tuple[str, str]:
        return "ollama", self._preferred_model

    def get_installed_models(self, force_refresh: bool = False) -> list[str]:
        """Fetch all locally downloaded models from Ollama with TTL caching."""
        now = time.time()
        if not force_refresh and self._cached_models and (now - self._cached_models_time < 30.0):
            return self._cached_models

        models = OllamaClient.get_installed_models()
        if models:
            self._cached_models = models
            self._cached_models_time = now
            return models
        elif self._preferred_model:
            return [self._preferred_model]
        return self._cached_models or [DEFAULT_MODEL]

    def is_online(self, force_refresh: bool = False) -> bool:
        """Check if local Ollama service is reachable with TTL caching."""
        now = time.time()
        if not force_refresh and (now - self._cached_online_time < 10.0):
            return self._cached_online

        online = OllamaClient.is_service_online()
        self._cached_online = online
        self._cached_online_time = now
        return online

    def _get_or_create_client(self, model: str | None = None) -> BaseLLMClient | None:
        target_model = model or self._preferred_model or DEFAULT_MODEL
        key = f"ollama:{target_model}"
        if key in self._clients:
            return self._clients[key]

        client = OllamaClient("ollama", target_model)
        if client.initialize():
            self._clients[key] = client
            logger.info(f"Initialized Ollama client for model '{target_model}'", "ROUTER")
            return client

        logger.error(f"Failed to initialize Ollama client for model '{target_model}'.", "ROUTER")
        return None

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        task_type: str = "general",
        max_tokens: int = 1500,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None
    ) -> LLMResponse:
        """Generate plain text from local model with live streaming and cancellation."""
        return self._execute(
            prompt, system_prompt, task_type, use_json=False,
            max_tokens=max_tokens, on_token=on_token, cancel_event=cancel_event
        )

    def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        task_type: str = "tool_calling",
        max_tokens: int = 1500,
        cancel_event: Optional[threading.Event] = None
    ) -> LLMResponse:
        """Generate structured JSON from local model using constrained grammar."""
        return self._execute(
            prompt, system_prompt, task_type, use_json=True,
            max_tokens=max_tokens, on_token=None, cancel_event=cancel_event
        )

    def generate_vision(self, prompt: str, image_bytes: bytes, task_type: str = "vision") -> LLMResponse:
        """Execute multimodal vision inference."""
        t0 = time.time()
        client = self._get_or_create_client(self._preferred_model)
        if not client:
            return LLMResponse(
                text="", model=self._preferred_model, provider="ollama", success=False,
                error="Could not connect to Ollama. Make sure Ollama is running on http://127.0.0.1:11434"
            )

        resp = client.generate_vision(prompt, image_bytes)
        duration_ms = int((time.time() - t0) * 1000)
        if resp.success:
            self._perf_tracker.log_usage(self._preferred_model, duration_ms)
        else:
            self._perf_tracker.log_error(self._preferred_model)
            resp.error = _friendly_error(resp.error or "", self._preferred_model)

        return resp

    def _execute(
        self,
        prompt: str,
        system_prompt: str,
        task_type: str,
        use_json: bool,
        max_tokens: int = 1500,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None
    ) -> LLMResponse:
        self._req_count += 1
        t0 = time.time()

        # Check prompt cache for identical requests (only if no cancel requested)
        cache_key = f"{'json|' if use_json else ''}{hash(prompt)}|{hash(system_prompt)}"
        if cache_key in self._cache and not (cancel_event and cancel_event.is_set()):
            return self._cache[cache_key]

        # Select target model
        target_model = self._preferred_model

        client = self._get_or_create_client(target_model)
        if not client:
            return LLMResponse(
                text="", model=target_model, provider="ollama", success=False,
                error="Ollama service is not reachable. Please start Ollama on your machine."
            )

        if use_json:
            resp = client.generate_json(prompt, system_prompt, max_tokens=max_tokens, cancel_event=cancel_event)
        else:
            resp = client.generate(prompt, system_prompt, max_tokens=max_tokens, on_token=on_token, cancel_event=cancel_event)

        duration_ms = int((time.time() - t0) * 1000)

        if resp.success:
            self._perf_tracker.log_usage(target_model, duration_ms, getattr(resp, 'tokens_used', 0))
            self._cache[cache_key] = resp
            return resp
        else:
            if not getattr(resp, "user_cancelled", False):
                self._perf_tracker.log_error(target_model)
                resp.error = _friendly_error(resp.error or "", target_model)
            return resp

    def clear_dead_models(self):
        """Clear cache and reset state for fresh executions."""
        self._cache.clear()

    def get_available_providers(self) -> list[str]:
        return ["ollama"]

    def get_request_count(self) -> int:
        return self._req_count

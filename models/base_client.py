"""
ARIA — Base LLM Types & Interface (v5.0)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
import threading


@dataclass
class LLMResponse:
    """Standard structured response from local inference."""

    text: str
    model: str
    provider: str = "ollama"
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    ttft_ms: int = 0
    load_ms: int = 0
    prompt_eval_ms: int = 0
    eval_ms: int = 0
    total_ms: int = 0
    tokens_per_sec: float = 0.0
    thinking: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    success: bool = True
    error: str | None = None
    user_cancelled: bool = False


class BaseLLMClient(ABC):
    """Abstract interface for local LLM inference backends."""

    def __init__(self, api_key: str, model: str, provider: str = "ollama") -> None:
        self.api_key = api_key
        self.model = model
        self.provider = provider
        self._initialized = False

    @abstractmethod
    def initialize(self) -> bool:
        pass

    @abstractmethod
    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 2048,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> LLMResponse:
        pass

    @abstractmethod
    def generate_json(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        pass

"""
ARIA — Base LLM Client
Abstract base class that all LLM providers must implement.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Optional
import threading


@dataclass
class LLMResponse:
    """Standard response from any LLM provider."""
    text: str
    model: str
    provider: str
    tokens_used: int = 0
    success: bool = True
    error: str | None = None
    user_cancelled: bool = False


class BaseLLMClient(ABC):
    """Abstract base class for LLM API clients."""

    def __init__(self, api_key: str, model: str, provider: str):
        self.api_key = api_key
        self.model = model
        self.provider = provider
        self._initialized = False

    @abstractmethod
    def initialize(self) -> bool:
        """Initialize the client connection. Returns True on success."""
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
        """Generate a response from the LLM with streaming and cancellation support."""
        pass

    @abstractmethod
    def generate_json(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        """Generate a JSON-formatted response from the LLM."""
        pass

    def generate_vision(self, prompt: str, image_bytes: bytes, system_prompt: str = "") -> LLMResponse:
        """
        Generate a response based on an image and a prompt.
        By default, raises NotImplementedError. Clients that support vision should override this.
        image_bytes should be the raw image bytes (e.g. from a PNG or JPEG).
        """
        raise NotImplementedError(f"{self.provider} does not support vision tasks.")

    def is_ready(self) -> bool:
        """Check if the client is initialized and ready."""
        return self._initialized

    def validate_key(self) -> bool:
        """Test if the connection is valid by making a minimal request."""
        try:
            response = self.generate("Say 'ok'", "Respond with just 'ok'.")
            return response.success
        except Exception:
            return False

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
    done_reason: str = ""
    truncated: bool = False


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


@dataclass
class StructuredJSONResponse:
    """Typed structured JSON extraction result over an LLMResponse."""

    parsed: Any | None
    tokens_used: int = 0
    error: str = ""
    user_cancelled: bool = False
    success: bool = False


def parse_llm_json_response(resp: LLMResponse) -> StructuredJSONResponse:
    """
    Validate an LLMResponse dataclass instance and extract parsed JSON cleanly.
    Never treats LLMResponse as a dict (.get()); preserves cancellation, tokens, and error state.
    """
    import json
    import re

    if not isinstance(resp, LLMResponse):
        raise TypeError(f"Expected LLMResponse, got {type(resp).__name__}")

    tokens_used = int(resp.tokens_used or 0)
    if resp.user_cancelled:
        return StructuredJSONResponse(
            parsed=None,
            tokens_used=tokens_used,
            error=str(resp.error or "Generation cancelled by user."),
            user_cancelled=True,
            success=False,
        )
    if not resp.success:
        return StructuredJSONResponse(
            parsed=None,
            tokens_used=tokens_used,
            error=str(resp.error or "Model generation failed."),
            user_cancelled=False,
            success=False,
        )

    raw = (resp.text or "").strip()
    if not raw:
        return StructuredJSONResponse(
            parsed=None,
            tokens_used=tokens_used,
            error="Empty JSON response from model.",
            user_cancelled=False,
            success=False,
        )

    def _scan_json_value(text: str) -> Any | None:
        for opener, closer in (("{", "}"), ("[", "]")):
            start = text.find(opener)
            if start == -1:
                continue
            depth = 0
            in_str = False
            esc = False
            for idx in range(start, len(text)):
                ch = text[idx]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == opener:
                        depth += 1
                    elif ch == closer:
                        depth -= 1
                        if depth == 0:
                            try:
                                return json.loads(text[start : idx + 1])
                            except Exception:
                                break
        return None

    candidates: list[str] = []
    if raw.startswith(("{", "[")):
        candidates.append(raw)
    outer_fence = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", raw, re.IGNORECASE)
    if outer_fence:
        candidates.append(outer_fence.group(1).strip())
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
    if fence_match:
        cand = fence_match.group(1).strip()
        if cand not in candidates:
            candidates.append(cand)
    if raw not in candidates:
        candidates.append(raw)

    for cand in candidates:
        try:
            parsed = json.loads(cand)
            return StructuredJSONResponse(parsed=parsed, tokens_used=tokens_used, success=True)
        except Exception:
            pass

    for cand in candidates:
        parsed = _scan_json_value(cand)
        if parsed is not None:
            return StructuredJSONResponse(parsed=parsed, tokens_used=tokens_used, success=True)

    return StructuredJSONResponse(
        parsed=None,
        tokens_used=tokens_used,
        error="Invalid JSON returned by model.",
        user_cancelled=False,
        success=False,
    )

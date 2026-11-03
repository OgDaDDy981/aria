"""
ARIA — Google Gemini Client (v2.2)
Fixes:
  - 30-second hard timeout via concurrent.futures — no more 15s+ hangs
  - Empty response returns success=False so router doesn't cache blank answers
  - Max retries reduced to 1 (saves quota)
  - Global throttle raised to 5s to match updated config
"""

import time
import re
import concurrent.futures
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from models.base_client import BaseLLMClient, LLMResponse

# ── Adaptive throttle ─────────────────────────────────────────────────────────
_global_last_request = 0.0
_global_min_interval = 0.4          # Start fast
_GLOBAL_MIN_INTERVAL_FLOOR = 0.3    # Fastest allowed
_GLOBAL_MIN_INTERVAL_CEIL = 8.0     # Slowest (after rate limit)
_consecutive_successes = 0
_REQUEST_TIMEOUT     = 90    # seconds — hard timeout per request (allows full content generation)


class GeminiClient(BaseLLMClient):
    """Google Gemini API client with timeout, rate-limit handling, and quota protection."""

    def __init__(self, api_key: str, model: str = "gemini-3.1-flash"):
        super().__init__(api_key, model, "gemini")
        self._client       = None
        self._max_retries  = 1   # Only 1 retry — saves quota
        self._consecutive_failures = 0

    # ── Initialization ────────────────────────────────────────────────────────

    def initialize(self) -> bool:
        try:
            from google import genai
            self._client     = genai.Client(api_key=self.api_key)
            self._initialized = True
            return True
        except Exception:
            self._initialized = False
            return False

    # ── Throttle / helpers ────────────────────────────────────────────────────

    def _global_throttle(self):
        global _global_last_request, _global_min_interval
        elapsed = time.time() - _global_last_request
        if elapsed < _global_min_interval:
            time.sleep(_global_min_interval - elapsed)
        _global_last_request = time.time()

    def _on_api_success(self):
        """Speed up throttle after consecutive successes."""
        global _global_min_interval, _consecutive_successes
        _consecutive_successes += 1
        if _consecutive_successes >= 3:
            _global_min_interval = max(_GLOBAL_MIN_INTERVAL_FLOOR,
                                       _global_min_interval * 0.8)
            _consecutive_successes = 0

    def _on_rate_limit(self):
        """Back off throttle on rate limit errors."""
        global _global_min_interval, _consecutive_successes
        _consecutive_successes = 0
        _global_min_interval = min(_GLOBAL_MIN_INTERVAL_CEIL,
                                   _global_min_interval * 2.0)

    def _extract_retry_delay(self, err: str) -> float:
        m = re.search(r'retry.*?(\d+\.?\d*)\s*s', err, re.IGNORECASE)
        return min(float(m.group(1)) + 3, 65) if m else 35

    def _is_rate_limit(self, err: str) -> bool:
        return any(x in err for x in ["429", "RESOURCE_EXHAUSTED", "quota"])

    def _is_bad_request(self, err: str) -> bool:
        return any(x in err for x in ["400", "INVALID_ARGUMENT", "bad request"])

    def _sanitize(self, text: str) -> str:
        if not text or not text.strip():
            return "Hello"
        return text.strip()[:28000]  # Hard cap, avoids overflow

    # ── Core generate (with timeout) ─────────────────────────────────────────

    def _call_api(self, full_prompt: str):
        """
        The actual blocking API call — run inside a thread so we can enforce timeout.
        Returns (text, response_obj) or raises.
        """
        from google.genai import types
        config = types.GenerateContentConfig(
            temperature=0.7,
            max_output_tokens=8192,
        )
        response = self._client.models.generate_content(
            model=self.model,
            contents=full_prompt,
            config=config,
        )
        return response.text or "", response

    def generate(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        if not self._initialized:
            return LLMResponse(text="", model=self.model, provider=self.provider,
                               success=False, error="Gemini client not initialized")

        prompt        = self._sanitize(prompt)
        system_prompt = self._sanitize(system_prompt) if system_prompt else ""

        try:
            from memory.logger import logger
            logger.info(f"Calling Gemini model: {self.model}", "GEMINI")
        except Exception:
            pass

        # Build full prompt (inline system for cross-model compatibility)
        full_prompt = f"{system_prompt}\n\n---\n{prompt}" if system_prompt else prompt

        for attempt in range(self._max_retries + 1):
            try:
                self._global_throttle()

                # ── Hard 30-second timeout via thread executor ────────────────
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                    future = ex.submit(self._call_api, full_prompt)
                    try:
                        text, response = future.result(timeout=_REQUEST_TIMEOUT)
                    except concurrent.futures.TimeoutError:
                        future.cancel()
                        self._consecutive_failures += 1
                        try:
                            from memory.logger import logger
                            logger.warning(f"Gemini request timed out after {_REQUEST_TIMEOUT}s", "GEMINI")
                        except Exception:
                            pass
                        return LLMResponse(
                            text="", model=self.model, provider=self.provider,
                            success=False,
                            error=f"Request timed out after {_REQUEST_TIMEOUT}s. Try a simpler prompt or switch models."
                        )

                # ── Check for empty response (not safety-blocked) ─────────────
                if not text.strip():
                    # Check if it was safety-blocked
                    try:
                        if hasattr(response, 'candidates') and response.candidates:
                            reason = str(getattr(response.candidates[0], 'finish_reason', ''))
                            if 'SAFETY' in reason.upper():
                                return LLMResponse(
                                    text="", model=self.model, provider=self.provider,
                                    success=False,
                                    error="Response blocked by Gemini safety filters. Try rephrasing."
                                )
                    except Exception:
                        pass
                    # Empty but not safety-blocked — return failure so we don't cache blank
                    return LLMResponse(
                        text="", model=self.model, provider=self.provider,
                        success=False,
                        error=f"Gemini returned an empty response. Try a different model (e.g. gemini-2.5-flash-lite)."
                    )

                # ── Success ───────────────────────────────────────────────────
                self._consecutive_failures = 0
                self._on_api_success()

                # Extract actual token usage from response metadata
                tokens = 0
                try:
                    if hasattr(response, 'usage_metadata') and response.usage_metadata:
                        um = response.usage_metadata
                        tokens = getattr(um, 'total_token_count', 0) or 0
                except Exception:
                    pass

                return LLMResponse(text=text, model=self.model,
                                   provider=self.provider, success=True,
                                   tokens_used=tokens)

            except Exception as e:
                err = str(e)

                # Bad request — do NOT retry, do NOT cache
                if self._is_bad_request(err):
                    self._consecutive_failures += 1
                    return LLMResponse(
                        text="", model=self.model, provider=self.provider,
                        success=False,
                        error=f"Bad request to Gemini API: {err[:200]}"
                    )

                # Rate limit — return immediately so the user doesn't hang
                if self._is_rate_limit(err):
                    self._consecutive_failures += 1
                    self._on_rate_limit()
                    try:
                        from memory.logger import logger
                        logger.warning(f"Rate limited — failing fast to prevent hang. Error: {err}", "GEMINI")
                    except Exception:
                        pass
                    return LLMResponse(
                        text="", model=self.model, provider=self.provider,
                        success=False,
                        error=f"⏳ Gemini Rate Limit Reached: {err}\n(If this persists, you may have hit the 1500 request/day daily quota.)"
                    )

                # Other error — return immediately, don't retry
                return LLMResponse(text="", model=self.model, provider=self.provider,
                                   success=False, error=err)

        return LLMResponse(text="", model=self.model, provider=self.provider,
                           success=False, error="Max retries exceeded")

    def generate_json(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        """Generate JSON-expecting response and strip markdown wrappers."""
        json_suffix = (
            "\n\nIMPORTANT: Respond with valid JSON ONLY. "
            "No markdown fences, no extra text. Raw JSON only."
        )
        full_sys = (system_prompt or "") + json_suffix
        resp = self.generate(prompt, full_sys)
        if resp.success and resp.text:
            t = resp.text.strip()
            for fence in ("```json", "```"):
                if t.startswith(fence):
                    t = t[len(fence):]
            if t.endswith("```"):
                t = t[:-3]
            resp.text = t.strip()
        return resp

    def generate_vision(self, prompt: str, image_bytes: bytes, system_prompt: str = "") -> LLMResponse:
        """
        Multimodal generation. Converts image_bytes into a PIL Image to pass to Gemini.
        """
        import io
        from PIL import Image

        if not self._initialized:
            return LLMResponse(text="", model=self.model, provider=self.provider,
                               success=False, error="Gemini client not initialized")
                               
        try:
            image = Image.open(io.BytesIO(image_bytes))
            # Optional: convert to RGB if needed, but Gemini handles most formats
            if image.mode not in ('RGB', 'L'):
                image = image.convert('RGB')
        except Exception as e:
             return LLMResponse(text="", model=self.model, provider=self.provider,
                               success=False, error=f"Invalid image bytes: {e}")

        prompt = self._sanitize(prompt)
        full_prompt = f"{system_prompt}\n\n---\n{prompt}" if system_prompt else prompt

        for attempt in range(self._max_retries + 1):
            try:
                self._global_throttle()

                def _call_vision():
                    from google.genai import types
                    config = types.GenerateContentConfig(
                        temperature=0.4, # Lower temperature for vision/JSON extraction
                        max_output_tokens=8192,
                    )
                    return self._client.models.generate_content(
                        model=self.model,
                        contents=[image, full_prompt],
                        config=config,
                    )
                
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                    future = ex.submit(_call_vision)
                    try:
                        response = future.result(timeout=_REQUEST_TIMEOUT)
                        text = response.text or ""
                    except concurrent.futures.TimeoutError:
                        future.cancel()
                        self._consecutive_failures += 1
                        return LLMResponse(
                            text="", model=self.model, provider=self.provider,
                            success=False,
                            error=f"Vision request timed out after {_REQUEST_TIMEOUT}s."
                        )

                if not text.strip():
                    return LLMResponse(
                        text="", model=self.model, provider=self.provider,
                        success=False,
                        error="Gemini returned an empty response."
                    )

                self._consecutive_failures = 0
                self._on_api_success()
                tokens = getattr(getattr(response, 'usage_metadata', None), 'total_token_count', 0)
                
                # Strip markdown if it returned JSON
                t = text.strip()
                for fence in ("```json", "```"):
                    if t.startswith(fence):
                        t = t[len(fence):]
                if t.endswith("```"):
                    t = t[:-3]
                t = t.strip()
                
                return LLMResponse(text=t, model=self.model,
                                   provider=self.provider, success=True,
                                   tokens_used=tokens)

            except Exception as e:
                err = str(e)
                if self._is_bad_request(err):
                    return LLMResponse(text="", model=self.model, provider=self.provider, success=False, error=f"Bad request: {err[:200]}")
                if self._is_rate_limit(err):
                    self._consecutive_failures += 1
                    self._on_rate_limit()
                    return LLMResponse(text="", model=self.model, provider=self.provider, success=False, error=f"Rate Limit Reached: {err}")
                return LLMResponse(text="", model=self.model, provider=self.provider, success=False, error=err)

        return LLMResponse(text="", model=self.model, provider=self.provider, success=False, error="Max retries exceeded")

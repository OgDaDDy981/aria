"""
ARIA — Ollama Client (Local AI Engine)
Handles interactions with local models running on Ollama via OpenAI-compatible API
and native Ollama REST endpoints.
Features:
  - Constrained JSON grammar enforcement (response_format={"type": "json_object"} & format="json")
  - Dynamic local model discovery via /api/tags
  - Dual strategy (OpenAI client + Native HTTP fallback)
  - Multimodal vision support (local vision control via llava)
  - Zero cloud dependencies, zero external cost, 100% private
"""

import json
import base64
import time
import threading
from typing import Callable, Optional
import urllib.request
import urllib.error
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ["OLLAMA_NO_CLOUD"] = "1"
from models.base_client import BaseLLMClient, LLMResponse
from config import OLLAMA_BASE_URL, OLLAMA_OPENAI_URL, DEFAULT_MODEL, DEFAULT_VISION_MODEL
from memory.logger import logger


class OllamaClient(BaseLLMClient):
    """Local Ollama client supporting text, structured JSON, and multimodal vision models."""

    def __init__(self, api_key: str = "ollama", model: str = DEFAULT_MODEL):
        super().__init__(api_key or "ollama", model, "ollama")
        self._client = None
        self._base_url = OLLAMA_BASE_URL
        self._openai_base_url = OLLAMA_OPENAI_URL

    @staticmethod
    def get_installed_models() -> list[str]:
        """Fetch all currently downloaded models from local Ollama."""
        try:
            req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags", headers={"User-Agent": "ARIA"})
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
                return models
        except Exception:
            return []

    @staticmethod
    def is_service_online() -> bool:
        """Check if local Ollama HTTP server is responsive."""
        try:
            req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags", headers={"User-Agent": "ARIA"})
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                return resp.status == 200
        except Exception:
            return False

    def initialize(self) -> bool:
        try:
            from openai import OpenAI
            self._client = OpenAI(
                api_key=self.api_key or "ollama",
                base_url=self._openai_base_url,
                timeout=120.0,
            )
            self._initialized = True
            return True
        except Exception as e:
            logger.warning(f"Failed to initialize OpenAI client for Ollama: {e}", "OLLAMA")
            self._initialized = False
            return False

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 1500,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None
    ) -> LLMResponse:
        t0 = time.time()
        if cancel_event and cancel_event.is_set():
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error="Cancelled by user", user_cancelled=True
            )

        if not self._initialized:
            if not self.initialize():
                return LLMResponse(
                    text="", model=self.model, provider=self.provider,
                    success=False, error="Ollama client could not be initialized. Is Ollama running on http://127.0.0.1:11434?"
                )

        logger.info(f"Ollama generation started: model='{self.model}', max_tokens={max_tokens}", "OLLAMA")

        try:
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt})

            stream = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.3,
                max_tokens=max_tokens,
                stream=True,
            )

            collected = []
            tokens = 0
            t_first = None

            for chunk in stream:
                if cancel_event and cancel_event.is_set():
                    try:
                        stream.close()
                    except Exception:
                        pass
                    elapsed = time.time() - t0
                    logger.warning(f"Ollama generation aborted by user after {tokens} tokens ({elapsed:.2f}s)", "OLLAMA")
                    return LLMResponse(
                        text="".join(collected),
                        model=self.model,
                        provider=self.provider,
                        tokens_used=tokens,
                        success=False,
                        error="Generation cancelled by user",
                        user_cancelled=True,
                    )

                if chunk.choices and len(chunk.choices) > 0:
                    delta = chunk.choices[0].delta.content or ""
                    if delta:
                        if t_first is None:
                            t_first = time.time()
                            logger.info(f"Ollama first token received in {(t_first - t0):.2f}s", "OLLAMA")
                        collected.append(delta)
                        tokens += 1
                        if on_token:
                            on_token(delta, tokens)

            total_sec = max(time.time() - t0, 0.001)
            tps = tokens / total_sec
            full_text = "".join(collected)
            logger.info(f"Ollama generation completed: {tokens} tokens in {total_sec:.2f}s ({tps:.1f} t/s)", "OLLAMA")

            return LLMResponse(
                text=full_text, model=self.model, provider=self.provider,
                tokens_used=tokens, success=True,
            )

        except Exception as e:
            logger.warning(f"OpenAI streaming fallback to native: {e}", "OLLAMA")
            return self._generate_native(
                prompt, system_prompt, use_json=False,
                max_tokens=max_tokens, on_token=on_token, cancel_event=cancel_event
            )

    def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 1500,
        cancel_event: Optional[threading.Event] = None
    ) -> LLMResponse:
        """
        Generate structured JSON with grammar-constrained decoding.
        Passes response_format={"type": "json_object"} to Ollama.
        """
        t0 = time.time()
        if cancel_event and cancel_event.is_set():
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error="Cancelled by user", user_cancelled=True
            )

        if not self._initialized:
            if not self.initialize():
                return LLMResponse(
                    text="", model=self.model, provider=self.provider,
                    success=False, error="Ollama client could not be initialized. Is Ollama running on http://127.0.0.1:11434?"
                )

        full_system = (system_prompt or "") + (
            "\n\nCRITICAL: Respond STRICTLY with a valid JSON object. No conversational intro, no commentary, no markdown outside the JSON."
        )

        try:
            messages = []
            if full_system:
                messages.append({"role": "system", "content": full_system})
            messages.append({"role": "user", "content": prompt})

            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.1,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )

            text = response.choices[0].message.content or ""
            tokens = response.usage.total_tokens if response.usage else 0

            # Clean any stray markdown fences
            text = self._strip_fences(text)

            # Validate that it is valid JSON
            try:
                json.loads(text)
            except Exception:
                # If invalid, attempt native format=json
                return self._generate_native(
                    prompt, full_system, use_json=True,
                    max_tokens=max_tokens, cancel_event=cancel_event
                )

            return LLMResponse(
                text=text, model=self.model, provider=self.provider,
                tokens_used=tokens, success=True,
            )

        except Exception as e:
            # Native Ollama /api/chat fallback with format="json"
            return self._generate_native(
                prompt, full_system, use_json=True,
                max_tokens=max_tokens, cancel_event=cancel_event
            )

    def _generate_native(
        self,
        prompt: str,
        system_prompt: str = "",
        use_json: bool = False,
        max_tokens: int = 1500,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None
    ) -> LLMResponse:
        """Native Ollama /api/chat endpoint fallback with streaming and cancellation."""
        t0 = time.time()
        if cancel_event and cancel_event.is_set():
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error="Cancelled by user", user_cancelled=True
            )

        try:
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt})

            payload = {
                "model": self.model,
                "messages": messages,
                "stream": True,
                "options": {
                    "temperature": 0.1 if use_json else 0.4,
                    "num_predict": max_tokens,
                }
            }
            if use_json:
                payload["format"] = "json"

            req = urllib.request.Request(
                f"{self._base_url}/api/chat",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                collected = []
                tokens = 0
                t_first = None
                for line in resp:
                    if cancel_event and cancel_event.is_set():
                        resp.close()
                        elapsed = time.time() - t0
                        logger.warning(f"Native Ollama generation aborted by user after {tokens} tokens ({elapsed:.2f}s)", "OLLAMA")
                        return LLMResponse(
                            text="".join(collected),
                            model=self.model,
                            provider=self.provider,
                            tokens_used=tokens,
                            success=False,
                            error="Generation cancelled by user",
                            user_cancelled=True,
                        )
                    if not line:
                        continue
                    try:
                        data = json.loads(line.decode("utf-8"))
                    except Exception:
                        continue

                    msg = data.get("message", {})
                    delta = msg.get("content", "")
                    if delta:
                        if t_first is None:
                            t_first = time.time()
                            logger.info(f"Native Ollama first token in {(t_first - t0):.2f}s", "OLLAMA")
                        collected.append(delta)
                        tokens += 1
                        if on_token:
                            on_token(delta, tokens)

                    if data.get("done"):
                        break

                text = "".join(collected)
                if use_json:
                    text = self._strip_fences(text)
                total_sec = max(time.time() - t0, 0.001)
                tps = tokens / total_sec
                logger.info(f"Native Ollama completed: {tokens} tokens in {total_sec:.2f}s ({tps:.1f} t/s)", "OLLAMA")
                return LLMResponse(
                    text=text, model=self.model, provider=self.provider,
                    tokens_used=tokens, success=True
                )
        except Exception as err:
            err_msg = str(err)
            if "10061" in err_msg or "Connection refused" in err_msg or "timed out" in err_msg:
                err_msg = "Could not connect to Ollama. Make sure Ollama is running on your machine (http://127.0.0.1:11434)."
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error=err_msg
            )

    @staticmethod
    def _strip_fences(text: str) -> str:
        s = text.strip()
        if s.startswith("```json"):
            s = s[7:]
        elif s.startswith("```"):
            s = s[3:]
        if s.endswith("```"):
            s = s[:-3]
        return s.strip()

    def generate_vision(self, prompt: str, image_bytes: bytes, system_prompt: str = "") -> LLMResponse:
        """Execute multimodal vision control via local vision model."""
        if not self._initialized:
            if not self.initialize():
                return LLMResponse(
                    text="", model=self.model, provider=self.provider,
                    success=False, error="Ollama client could not be initialized. Is Ollama running on http://127.0.0.1:11434?"
                )

        b64_image = base64.b64encode(image_bytes).decode("utf-8")
        vision_model = self.model or DEFAULT_VISION_MODEL

        # Strategy 1: OpenAI-compatible format with base64 data URL
        try:
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{b64_image}"
                        }
                    }
                ]
            })

            response = self._client.chat.completions.create(
                model=vision_model,
                messages=messages,
                temperature=0.2,
                max_tokens=2048,
            )
            text = response.choices[0].message.content or ""
            tokens = response.usage.total_tokens if response.usage else 0
            return LLMResponse(
                text=text, model=vision_model, provider=self.provider,
                tokens_used=tokens, success=True
            )
        except Exception:
            # Strategy 2: Native Ollama /api/chat endpoint
            try:
                req_data = {
                    "model": vision_model,
                    "messages": [
                        {"role": "user", "content": prompt, "images": [b64_image]}
                    ],
                    "stream": False,
                    "options": {"temperature": 0.2}
                }
                if system_prompt:
                    req_data["messages"].insert(0, {"role": "system", "content": system_prompt})

                req = urllib.request.Request(
                    f"{self._base_url}/api/chat",
                    data=json.dumps(req_data).encode("utf-8"),
                    headers={"Content-Type": "application/json"}
                )
                with urllib.request.urlopen(req, timeout=90) as resp:
                    result = json.loads(resp.read().decode("utf-8"))
                    text = result.get("message", {}).get("content", "")
                    return LLMResponse(
                        text=text, model=vision_model, provider=self.provider,
                        success=True
                    )
            except Exception as e2:
                err_msg = str(e2)
                if "not found" in err_msg.lower() or "404" in err_msg:
                    err_msg = f"Vision model '{vision_model}' is not installed in Ollama. Run: ollama run {vision_model}"
                elif "10061" in err_msg or "Connection error" in err_msg:
                    err_msg = "Could not connect to Ollama. Make sure Ollama is running on your machine (http://127.0.0.1:11434)."
                return LLMResponse(
                    text="", model=vision_model, provider=self.provider,
                    success=False, error=err_msg
                )

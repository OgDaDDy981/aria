"""
ARIA — NVIDIA Client
Handles interactions with the NVIDIA Build (NIM) API.
"""

import json
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from models.base_client import BaseLLMClient, LLMResponse
from config import SUPPORTED_PROVIDERS

class NvidiaClient(BaseLLMClient):
    """NVIDIA NIM API client."""

    def __init__(self, api_key: str, model: str = "meta/llama-3.1-70b-instruct"):
        super().__init__(api_key, model, "nvidia")
        self._client = None

    def initialize(self) -> bool:
        try:
            from openai import OpenAI
            # NVIDIA uses OpenAI compatible endpoints
            base_url = SUPPORTED_PROVIDERS.get("nvidia", {}).get("base_url", "https://integrate.api.nvidia.com/v1")
            self._client = OpenAI(
                api_key=self.api_key,
                base_url=base_url
            )
            self._initialized = True
            return True
        except Exception:
            self._initialized = False
            return False

    def generate(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        if not self._initialized:
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error="Client not initialized"
            )

        try:
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt})

            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.7,
                max_tokens=4096,
                timeout=30.0,
            )

            text = response.choices[0].message.content or ""
            tokens = response.usage.total_tokens if response.usage else 0

            return LLMResponse(
                text=text, model=self.model, provider=self.provider,
                tokens_used=tokens, success=True,
            )

        except Exception as e:
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error=str(e)
            )

    def generate_json(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        full_system = (system_prompt or "") + (
            "\n\nIMPORTANT: You MUST respond with valid JSON ONLY. "
            "No markdown, no code fences, no extra text. Just the raw JSON object."
        )
        response = self.generate(prompt, full_system)

        if response.success and response.text:
            text = response.text.strip()
            if text.startswith("```json"):
                text = text[7:]
            if text.startswith("```"):
                text = text[3:]
            if text.endswith("```"):
                text = text[:-3]
            response.text = text.strip()

        return response

    def generate_vision(self, prompt: str, image_bytes: bytes, system_prompt: str = "") -> LLMResponse:
        """
        Multimodal generation for NVIDIA NIM models using standard OpenAI message formatting.
        Converts raw bytes to a base64 Data URI.
        """
        if not self._initialized:
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error="Client not initialized"
            )

        try:
            import base64
            # Encode image to base64 string
            b64_img = base64.b64encode(image_bytes).decode('utf-8')
            
            # NVIDIA requires standard OpenAI vision payload
            data_uri = f"data:image/jpeg;base64,{b64_img}"
            
            content = [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": data_uri}
                }
            ]

            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": content})

            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.4, # Low temperature for vision extraction
                max_tokens=4096,
                timeout=30.0,
            )

            text = response.choices[0].message.content or ""
            tokens = response.usage.total_tokens if response.usage else 0

            return LLMResponse(
                text=text, model=self.model, provider=self.provider,
                tokens_used=tokens, success=True,
            )

        except Exception as e:
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error=str(e)
            )

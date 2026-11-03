"""
ARIA — DeepSeek Client
Handles interactions with the DeepSeek API (OpenAI-compatible).
"""

import json
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from models.base_client import BaseLLMClient, LLMResponse
from config import SUPPORTED_PROVIDERS


class DeepSeekClient(BaseLLMClient):
    """DeepSeek API client using OpenAI-compatible endpoint."""

    def __init__(self, api_key: str, model: str = "deepseek-chat"):
        super().__init__(api_key, model, "deepseek")
        self._client = None

    def initialize(self) -> bool:
        try:
            from openai import OpenAI
            self._client = OpenAI(
                api_key=self.api_key,
                base_url=SUPPORTED_PROVIDERS["deepseek"]["base_url"],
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

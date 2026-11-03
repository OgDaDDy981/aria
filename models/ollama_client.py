"""
ARIA — Ollama Client (Local AI)
Handles interactions with local models running on Ollama via OpenAI-compatible API.
Zero cost, zero rate limits, zero quota, 100% private.
Supports both Text/ReAct Reasoning and Multimodal Vision Control.
"""

import json
import base64
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from models.base_client import BaseLLMClient, LLMResponse
from config import SUPPORTED_PROVIDERS


class OllamaClient(BaseLLMClient):
    """Local Ollama client supporting both text and vision models."""

    def __init__(self, api_key: str = "ollama", model: str = "llava"):
        super().__init__(api_key or "ollama", model, "ollama")
        self._client = None

    def initialize(self) -> bool:
        try:
            from openai import OpenAI
            base_url = SUPPORTED_PROVIDERS.get("ollama", {}).get("base_url", "http://localhost:11434/v1")
            self._client = OpenAI(
                api_key=self.api_key or "ollama",
                base_url=base_url,
            )
            self._initialized = True
            return True
        except Exception:
            self._initialized = False
            return False

    def generate(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        if not self._initialized:
            if not self.initialize():
                return LLMResponse(
                    text="", model=self.model, provider=self.provider,
                    success=False, error="Ollama client could not be initialized. Is Ollama running on http://localhost:11434?"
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
            err_msg = str(e)
            if "Connection error" in err_msg or "11434" in err_msg or "WinError 10061" in err_msg:
                err_msg = "Could not connect to Ollama. Make sure Ollama is running on your machine (http://localhost:11434)."
            return LLMResponse(
                text="", model=self.model, provider=self.provider,
                success=False, error=err_msg
            )

    def generate_json(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        full_system = (system_prompt or "") + (
            "\n\nIMPORTANT: You MUST respond with valid JSON ONLY. "
            "No markdown explanations, no code fences (```), no extra text. Just the raw JSON object."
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

    def _detect_vision_model(self) -> str:
        """Find an installed vision model in Ollama, or return a sensible default."""
        lower_model = (self.model or "").lower()
        if any(k in lower_model for k in ["vision", "vl", "llava", "moondream", "minicpm"]):
            return self.model

        # Query Ollama local tags to see if a vision model is already pulled
        try:
            import urllib.request
            req = urllib.request.Request("http://localhost:11434/api/tags", headers={"User-Agent": "ARIA"})
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = [m.get("name", "") for m in data.get("models", [])]
                for m in models:
                    m_lower = m.lower()
                    if any(k in m_lower for k in ["vision", "vl", "llava", "moondream", "minicpm"]):
                        return m
        except Exception:
            pass

        return "llava"

    def generate_vision(self, prompt: str, image_bytes: bytes, system_prompt: str = "") -> LLMResponse:
        """Execute multimodal vision control (inspecting UI, reading screen, finding click coordinates) via Ollama."""
        if not self._initialized:
            if not self.initialize():
                return LLMResponse(
                    text="", model=self.model, provider=self.provider,
                    success=False, error="Ollama client could not be initialized. Is Ollama running on http://localhost:11434?"
                )

        b64_image = base64.b64encode(image_bytes).decode("utf-8")
        vision_model = self._detect_vision_model()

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
        except Exception as e1:
            # Strategy 2: Native Ollama /api/chat endpoint
            try:
                import urllib.request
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
                    "http://localhost:11434/api/chat",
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
                    err_msg = (
                        f"Local vision model '{vision_model}' is not pulled in Ollama yet.\n"
                        f"Run 'ollama run llama3.2-vision' (or 'ollama run llava') in PowerShell to enable local vision control."
                    )
                elif "Connection error" in err_msg or "11434" in err_msg or "WinError 10061" in err_msg:
                    err_msg = "Could not connect to Ollama. Make sure Ollama is running on your machine (http://localhost:11434)."
                return LLMResponse(
                    text="", model=vision_model, provider=self.provider,
                    success=False, error=err_msg
                )

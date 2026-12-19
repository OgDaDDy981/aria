"""
ARIA — Native Ollama HTTP Client (v5.0)
Direct httpx client for local Ollama REST API (http://127.0.0.1:11434).
Supports:
  - Native tool/function calling via /api/chat `tools`
  - Multimodal vision via message `images`
  - Toggleable reasoning (`think`: False/True) separated from final response
  - Hardware-aware `num_ctx`, `num_predict`, and `keep_alive` unloading
  - Instant socket closure on cancellation
  - Live TTFT and tokens/sec telemetry from Ollama response metadata
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import httpx

os.environ["OLLAMA_NO_CLOUD"] = "1"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

from config import DEFAULT_MODEL, OLLAMA_BASE_URL
from core.content_validator import _PROTOCOL_TOKEN_RE, sanitize_model_output
from memory.logger import logger
from models.base_client import BaseLLMClient, LLMResponse


class OllamaClient(BaseLLMClient):
    """Lightweight native Ollama client using httpx without redundant OpenAI SDK overhead."""

    def __init__(self, api_key: str = "ollama", model: str = DEFAULT_MODEL, base_url: str = OLLAMA_BASE_URL) -> None:
        super().__init__(api_key or "ollama", model, "ollama")
        self._base_url = base_url.rstrip("/")
        self._http: Optional[httpx.Client] = None
        self._lock = threading.Lock()

    def initialize(self) -> bool:
        with self._lock:
            if self._http is None or self._http.is_closed:
                self._http = httpx.Client(
                    base_url=self._base_url,
                    timeout=httpx.Timeout(connect=3.0, read=180.0, write=30.0, pool=5.0),
                    headers={"User-Agent": "ARIA-Desktop/3.0"},
                )
            self._initialized = True
            return True

    def close(self) -> None:
        with self._lock:
            if self._http is not None and not self._http.is_closed:
                try:
                    self._http.close()
                except Exception:
                    pass
                self._http = None

    # ── Service & Model Management ────────────────────────────────────────────

    @staticmethod
    def is_service_online(base_url: str = OLLAMA_BASE_URL) -> bool:
        try:
            host, port = OllamaClient.parse_host_port(base_url)
            if host in ("127.0.0.1", "localhost", "::1"):
                if not OllamaClient.is_port_in_use(host, port, timeout=0.25):
                    return False
            with httpx.Client(timeout=1.5) as client:
                r = client.get(f"{base_url.rstrip('/')}/api/tags")
                return r.status_code == 200
        except Exception:
            return False

    @staticmethod
    def get_installed_models(base_url: str = OLLAMA_BASE_URL) -> list[dict[str, Any]]:
        """Return detailed installed model metadata from /api/tags."""
        try:
            with httpx.Client(timeout=2.5) as client:
                r = client.get(f"{base_url.rstrip('/')}/api/tags")
                if r.status_code != 200:
                    return []
                data = r.json()
                models = []
                for m in data.get("models", []):
                    name = m.get("name", "")
                    if not name:
                        continue
                    size_bytes = int(m.get("size", 0) or 0)
                    details = m.get("details", {}) or {}
                    models.append({
                        "name": name,
                        "size_bytes": size_bytes,
                        "size_gb": round(size_bytes / (1024**3), 2),
                        "family": details.get("family", ""),
                        "parameter_size": details.get("parameter_size", ""),
                        "quantization": details.get("quantization_level", ""),
                        "modified_at": m.get("modified_at", ""),
                    })
                return models
        except Exception:
            return []

    @staticmethod
    def get_loaded_models(base_url: str = OLLAMA_BASE_URL) -> list[dict[str, Any]]:
        """Inspect currently VRAM/RAM-resident models via /api/ps."""
        try:
            with httpx.Client(timeout=2.0) as client:
                r = client.get(f"{base_url.rstrip('/')}/api/ps")
                if r.status_code != 200:
                    return []
                out = []
                for m in r.json().get("models", []):
                    size_total = int(m.get("size", 0) or 0)
                    size_vram = int(m.get("size_vram", 0) or 0)
                    out.append({
                        "name": m.get("name", ""),
                        "size_mb": round(size_total / (1024 * 1024), 1),
                        "vram_mb": round(size_vram / (1024 * 1024), 1),
                        "context_length": m.get("context_length", 0),
                        "expires_at": m.get("expires_at", ""),
                    })
                return out
        except Exception:
            return []

    @staticmethod
    def unload_model(model_name: str, base_url: str = OLLAMA_BASE_URL) -> bool:
        """Immediately release VRAM/RAM held by `model_name` via keep_alive=0 (with `ollama stop` fallback)."""
        if not model_name:
            return False
        try:
            with httpx.Client(timeout=3.0) as client:
                r = client.post(
                    f"{base_url.rstrip('/')}/api/generate",
                    json={"model": model_name, "keep_alive": 0},
                )
                if r.status_code == 200:
                    return True
        except Exception:
            pass
        try:
            proc = subprocess.run(
                ["ollama", "stop", str(model_name)],
                capture_output=True,
                text=True,
                timeout=3.0,
                creationflags=CREATE_NO_WINDOW,
                shell=False,
            )
            return proc.returncode == 0
        except Exception:
            return False

    @staticmethod
    def unload_all_models(base_url: str = OLLAMA_BASE_URL) -> list[str]:
        """Query /api/ps and unload every active Ollama model from VRAM/RAM immediately."""
        unloaded: list[str] = []
        for m in OllamaClient.get_loaded_models(base_url):
            name = str(m.get("name") or "").strip()
            if name and OllamaClient.unload_model(name, base_url):
                unloaded.append(name)
        return unloaded

    @staticmethod
    def find_ollama_executable() -> str:
        """Locate the local Ollama executable cleanly."""
        candidates = [
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
            shutil.which("ollama") or "",
        ]
        for cand in candidates:
            if cand and Path(cand).exists():
                return str(cand)
        return ""

    @staticmethod
    def parse_host_port(base_url: str = OLLAMA_BASE_URL) -> tuple[str, int]:
        parsed = urlparse(base_url or OLLAMA_BASE_URL)
        host = parsed.hostname or "127.0.0.1"
        port = int(parsed.port or (443 if parsed.scheme == "https" else 11434))
        return host, port

    @staticmethod
    def is_port_in_use(host: str, port: int, timeout: float = 0.35) -> bool:
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                return True
        except OSError:
            return False

    @staticmethod
    def find_running_ollama_pid(base_url: str = OLLAMA_BASE_URL) -> int:
        """Best-effort detection of listening Ollama PID (for external ownership bookkeeping only)."""
        try:
            import psutil  # type: ignore
        except Exception:
            return 0
        _, port = OllamaClient.parse_host_port(base_url)
        try:
            for conn in psutil.net_connections(kind="inet"):
                if getattr(conn, "laddr", None) and getattr(conn.laddr, "port", 0) == port and conn.pid:
                    try:
                        name = (psutil.Process(conn.pid).name() or "").lower()
                        if "ollama" in name:
                            return int(conn.pid)
                    except Exception:
                        pass
        except Exception:
            pass
        # Fallback: inspect process table for `ollama serve`
        try:
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                name = (proc.info.get("name") or "").lower()
                if "ollama" not in name:
                    continue
                cmd = " ".join(proc.info.get("cmdline") or []).lower()
                if "serve" in cmd or name in ("ollama.exe", "ollama"):
                    return int(proc.info["pid"])
        except Exception:
            pass
        return 0

    @staticmethod
    def stop_ollama_daemon(pid: int = 0, *, owned_only: bool = True) -> bool:
        """
        Stop ARIA-owned Ollama daemon ONLY by verified PID (NEVER kills external processes by image name).
        """
        try:
            from core.lifecycle import _terminate_pid_best_effort, lifecycle_manager
        except Exception:
            return False

        if owned_only:
            res = lifecycle_manager.stop_owned_ollama(timeout_s=2.5)
            if res.get("stopped"):
                return True
            if pid and pid > 0 and lifecycle_manager.is_owned_pid(int(pid)):
                return _terminate_pid_best_effort(int(pid), wait_s=1.8)
            return False

        if pid and pid > 0:
            return _terminate_pid_best_effort(int(pid), wait_s=1.8)
        return False

    @staticmethod
    def pull_model(
        model_name: str,
        on_progress: Optional[Callable[[dict[str, Any]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        base_url: str = OLLAMA_BASE_URL,
    ) -> tuple[bool, str]:
        """Pull a model on demand from Ollama with streaming progress."""
        try:
            with httpx.Client(timeout=httpx.Timeout(connect=5.0, read=600.0, write=10.0, pool=5.0)) as client:
                with client.stream("POST", f"{base_url.rstrip('/')}/api/pull", json={"model": model_name, "stream": True}) as resp:
                    if resp.status_code != 200:
                        return False, f"HTTP {resp.status_code}: {resp.read().decode(errors='ignore')}"
                    for line in resp.iter_lines():
                        if cancel_event and cancel_event.is_set():
                            return False, "Download cancelled by user."
                        if not line:
                            continue
                        try:
                            evt = json.loads(line)
                        except Exception:
                            continue
                        if evt.get("error"):
                            return False, str(evt["error"])
                        if on_progress:
                            on_progress(evt)
                        if evt.get("status") == "success":
                            return True, f"Model '{model_name}' downloaded successfully."
            return True, f"Model '{model_name}' ready."
        except Exception as e:
            return False, str(e)

    @staticmethod
    def delete_model(model_name: str, base_url: str = OLLAMA_BASE_URL) -> tuple[bool, str]:
        """Remove a model via Ollama's native delete API (preserves shared layers cleanly)."""
        try:
            with httpx.Client(timeout=10.0) as client:
                r = client.request("DELETE", f"{base_url.rstrip('/')}/api/delete", json={"model": model_name})
                if r.status_code == 200:
                    return True, f"Removed model '{model_name}'."
                return False, f"Failed to remove '{model_name}': HTTP {r.status_code} {r.text}"
        except Exception as e:
            return False, str(e)

    # ── Chat & Inference ──────────────────────────────────────────────────────

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        response_format: Optional[str | dict[str, Any]] = None,
        num_ctx: int = 4096,
        max_tokens: int = 2048,
        temperature: float = 0.25,
        think: Optional[bool] = False,
        keep_alive: str | int = "5m",
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> LLMResponse:
        """Execute a native Ollama /api/chat request with streaming, tools, vision, and cancel."""
        t0 = time.perf_counter()
        if cancel_event and cancel_event.is_set():
            return LLMResponse(
                text="", model=self.model, provider="ollama",
                success=False, error="Cancelled by user", user_cancelled=True,
            )

        if not self._initialized:
            self.initialize()

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "keep_alive": keep_alive,
            "options": {
                "num_ctx": int(num_ctx),
                "num_predict": int(max_tokens),
                "temperature": float(temperature),
            },
        }
        if tools:
            payload["tools"] = tools
        if response_format is not None:
            payload["format"] = response_format
        if think is not None:
            payload["think"] = think

        collected_text: list[str] = []
        collected_thinking: list[str] = []
        collected_tool_calls: list[dict[str, Any]] = []
        tokens = 0
        prompt_tokens = 0
        completion_tokens = 0
        eval_duration_ns = 0
        load_duration_ns = 0
        prompt_eval_duration_ns = 0
        done_reason = ""
        t_first: float | None = None
        stop_watch = threading.Event()
        req_client: Optional[httpx.Client] = None
        owns_client = False

        req_client = self._http
        if req_client is None or getattr(req_client, "is_closed", False):
            self.initialize()
            req_client = self._http
        active_resp: list[Any] = [None]

        if cancel_event is not None:
            def _watch_cancel() -> None:
                while not stop_watch.is_set():
                    if cancel_event.wait(0.05):
                        r0 = active_resp[0]
                        if r0 is not None:
                            try:
                                r0.close()
                            except Exception:
                                pass
                        break

            threading.Thread(target=_watch_cancel, daemon=True).start()

        try:
            with req_client.stream("POST", "/api/chat", json=payload) as resp:
                active_resp[0] = resp
                if resp.status_code == 404:
                    err_body = resp.read().decode(errors="ignore")
                    return LLMResponse(
                        text="", model=self.model, provider="ollama",
                        success=False,
                        error=f"Model '{self.model}' not found in Ollama ({err_body.strip() or '404'}). Pull it via Settings or 'ollama pull {self.model}'.",
                    )
                if resp.status_code != 200:
                    err_body = resp.read().decode(errors="ignore")
                    return LLMResponse(
                        text="", model=self.model, provider="ollama",
                        success=False, error=f"Ollama HTTP {resp.status_code}: {err_body[:300]}",
                    )

                for line in resp.iter_lines():
                    if cancel_event and cancel_event.is_set():
                        resp.close()
                        total_ms = int((time.perf_counter() - t0) * 1000)
                        return LLMResponse(
                            text="".join(collected_text),
                            thinking="".join(collected_thinking),
                            model=self.model,
                            provider="ollama",
                            tokens_used=tokens,
                            total_ms=total_ms,
                            success=False,
                            error="Cancelled by user",
                            user_cancelled=True,
                        )
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except Exception:
                        continue

                    if chunk.get("error"):
                        return LLMResponse(
                            text="".join(collected_text), model=self.model, provider="ollama",
                            success=False, error=str(chunk["error"]),
                        )

                    msg = chunk.get("message") or {}
                    think_delta = msg.get("thinking") or ""
                    if think_delta:
                        collected_thinking.append(think_delta)

                    delta = msg.get("content") or ""
                    if delta:
                        if t_first is None:
                            t_first = time.perf_counter()
                        # Scrub chat-template control tokens and accidental standalone role echoes live
                        clean_delta = _PROTOCOL_TOKEN_RE.sub("", delta)
                        if not collected_text and clean_delta.strip().lower() in ("assistant", "model", "user", "system"):
                            collected_text.append(delta)
                            continue
                        collected_text.append(delta)
                        tokens += 1
                        if on_token and clean_delta:
                            on_token(clean_delta, tokens)

                    tcs = msg.get("tool_calls") or []
                    if tcs:
                        if t_first is None:
                            t_first = time.perf_counter()
                        collected_tool_calls.extend(tcs)

                    if chunk.get("done"):
                        prompt_tokens = int(chunk.get("prompt_eval_count", 0) or 0)
                        completion_tokens = int(chunk.get("eval_count", 0) or 0)
                        eval_duration_ns = int(chunk.get("eval_duration", 0) or 0)
                        load_duration_ns = int(chunk.get("load_duration", 0) or 0)
                        prompt_eval_duration_ns = int(chunk.get("prompt_eval_duration", 0) or 0)
                        done_reason = str(chunk.get("done_reason") or "").strip().lower()
                        break

            total_s = max(time.perf_counter() - t0, 0.001)
            ttft_ms = int(((t_first or time.perf_counter()) - t0) * 1000)
            total_ms = int(total_s * 1000)
            eff_tokens = completion_tokens or tokens
            if eval_duration_ns > 0 and eff_tokens > 0:
                tps = round(eff_tokens / (eval_duration_ns / 1e9), 2)
            else:
                tps = round(eff_tokens / total_s, 2)

            return LLMResponse(
                text=sanitize_model_output("".join(collected_text)),
                thinking="".join(collected_thinking),
                tool_calls=collected_tool_calls,
                model=self.model,
                provider="ollama",
                tokens_used=eff_tokens,
                prompt_tokens=prompt_tokens,
                completion_tokens=eff_tokens,
                ttft_ms=ttft_ms,
                load_ms=int(load_duration_ns / 1_000_000),
                prompt_eval_ms=int(prompt_eval_duration_ns / 1_000_000),
                eval_ms=int(eval_duration_ns / 1_000_000),
                total_ms=total_ms,
                tokens_per_sec=tps,
                success=True,
                done_reason=done_reason,
                truncated=(done_reason == "length"),
            )

        except httpx.ConnectError:
            return LLMResponse(
                text="", model=self.model, provider="ollama", success=False,
                error="Could not connect to Ollama on http://127.0.0.1:11434. Ensure Ollama is running.",
            )
        except httpx.ReadTimeout:
            return LLMResponse(
                text="".join(collected_text), model=self.model, provider="ollama", success=False,
                error=f"Inference timed out on model '{self.model}'. Try a smaller context or Eco profile.",
            )
        except Exception as e:
            if cancel_event and cancel_event.is_set():
                return LLMResponse(
                    text="".join(collected_text),
                    thinking="".join(collected_thinking),
                    model=self.model,
                    provider="ollama",
                    tokens_used=tokens,
                    total_ms=int((time.perf_counter() - t0) * 1000),
                    success=False,
                    error="Cancelled by user",
                    user_cancelled=True,
                )
            return LLMResponse(
                text="".join(collected_text), model=self.model, provider="ollama", success=False,
                error=f"Ollama request error: {e}",
            )
        finally:
            stop_watch.set()
            active_resp[0] = None

    # ── Compatibility Convenience Methods ─────────────────────────────────────

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 2048,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        num_ctx: int = 4096,
        think: bool = False,
        keep_alive: str | int = "5m",
        temperature: float = 0.3,
    ) -> LLMResponse:
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return self.chat(
            messages=messages,
            num_ctx=num_ctx,
            max_tokens=max_tokens,
            temperature=temperature,
            think=think,
            keep_alive=keep_alive,
            on_token=on_token,
            cancel_event=cancel_event,
        )

    def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 1500,
        cancel_event: Optional[threading.Event] = None,
        num_ctx: int = 4096,
        think: bool = False,
        keep_alive: str | int = "5m",
        json_schema: Optional[dict[str, Any]] = None,
    ) -> LLMResponse:
        full_system = (system_prompt or "") + (
            "\n\nRespond STRICTLY with a valid JSON object matching the required schema. No prose outside JSON."
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": full_system.strip()},
            {"role": "user", "content": prompt},
        ]
        fmt: str | dict[str, Any] = json_schema if (isinstance(json_schema, dict) and json_schema) else "json"
        resp = self.chat(
            messages=messages,
            response_format=fmt,
            num_ctx=num_ctx,
            max_tokens=max_tokens,
            temperature=0.1,
            think=think,
            keep_alive=keep_alive,
            cancel_event=cancel_event,
        )
        if resp.success:
            resp.text = self._strip_fences(resp.text)
        return resp

    def generate_vision(
        self,
        prompt: str,
        image_bytes: bytes,
        system_prompt: str = "",
        max_tokens: int = 1024,
        num_ctx: int = 4096,
        keep_alive: str | int = "5m",
        cancel_event: Optional[threading.Event] = None,
        response_format: Optional[str | dict[str, Any]] = None,
        temperature: float = 0.15,
    ) -> LLMResponse:
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt, "images": [b64]})
        return self.chat(
            messages=messages,
            response_format=response_format,
            num_ctx=num_ctx,
            max_tokens=max_tokens,
            temperature=temperature,
            think=False,
            keep_alive=keep_alive,
            cancel_event=cancel_event,
        )

    @staticmethod
    def _strip_fences(text: str) -> str:
        s = (text or "").strip()
        if s.startswith("```json"):
            s = s[7:]
        elif s.startswith("```"):
            s = s[3:]
        if s.endswith("```"):
            s = s[:-3]
        return s.strip()

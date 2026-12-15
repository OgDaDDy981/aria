"""
ARIA — Hardware-Aware Inference Manager (v5.0)
Controls model lifecycle, Eco/Balanced/Performance resource profiles, single-model VRAM discipline,
automatic resource adaptation (RAM/VRAM/battery), idle unloading, and performance metrics.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from config import (
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_MODEL,
    OLLAMA_BASE_URL,
    PERFORMANCE_PROFILES,
)
from core.hardware import hardware_monitor
from memory.database import db
from memory.logger import logger
from models.base_client import LLMResponse
from models.ollama_client import OllamaClient


class InferenceManager:
    """Single-model, resource-aware local AI inference orchestrator."""

    def __init__(self, base_url: str = OLLAMA_BASE_URL) -> None:
        self._base_url = base_url
        self._inference_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._clients: dict[str, OllamaClient] = {}

        prefs = db.get_all_prefs()
        self._primary_model: str = prefs.get("model", DEFAULT_MODEL)
        self._fallback_model: str = prefs.get("fallback_model", DEFAULT_FALLBACK_MODEL)
        self._profile_name: str = prefs.get("performance_profile", "balanced").lower()
        if self._profile_name not in PERFORMANCE_PROFILES:
            self._profile_name = "balanced"
        self._auto_adapt: bool = bool(prefs.get("auto_adapt_profile", True))

        self._cached_models: list[dict[str, Any]] = []
        self._cached_models_ts: float = 0.0
        self._cached_online: bool = False
        self._cached_online_ts: float = 0.0

        self._last_inference_ts: float = 0.0
        self._active_model_in_session: str = ""
        self._session_ctx: Optional[int] = None
        self._is_inferring: bool = False
        self._stats = {
            "total_calls": 0,
            "total_errors": 0,
            "last_ttft_ms": 0,
            "last_tokens_per_sec": 0.0,
            "avg_ttft_ms": 0,
            "avg_tokens_per_sec": 0.0,
        }
        self._ttft_samples: list[int] = []
        self._tps_samples: list[float] = []

        self._stop_reaper = threading.Event()
        self._reaper_thread = threading.Thread(target=self._idle_reaper_loop, daemon=True, name="ARIA-VRAM-Reaper")
        self._reaper_thread.start()

    # ── Profile & Hardware Adaptation ─────────────────────────────────────────

    def get_profile_config(self) -> tuple[str, dict[str, Any], str]:
        """
        Return (effective_profile_name, config_dict, adaptation_reason).
        Automatically steps down to 'eco' when on battery or when RAM/VRAM headroom is tight.
        """
        configured = self._profile_name
        reason = "User configured"

        if self._auto_adapt and configured != "eco":
            metrics = hardware_monitor.get_live_metrics(gpu_poll_interval_s=10.0)
            free_ram = metrics.get("ram_free_gb", 8.0)
            gpu = metrics.get("gpu", {})
            free_vram = gpu.get("vram_free_mb", 6000) if gpu.get("available") else 6000
            on_battery = metrics.get("on_battery", False)
            already_loaded = False
            if not self._active_model_in_session and gpu.get("available") and free_vram < 2500 and self.is_online():
                loaded = OllamaClient.get_loaded_models(self._base_url)
                already_loaded = any(m.get("name") == self._primary_model for m in loaded)
                if already_loaded:
                    loaded_ctx = int(next((m.get("context_length", 0) for m in loaded if m.get("name") == self._primary_model), 0) or 0)
                    if loaded_ctx in (1024, 2048, 3072, 4096):
                        self._session_ctx = loaded_ctx

            if on_battery:
                configured = "eco"
                reason = "Auto-adapted to Eco (running on battery)"
            elif free_ram < 2.2:
                configured = "eco"
                reason = f"Auto-adapted to Eco (low free RAM: {free_ram:.1f} GB)"
            elif gpu.get("available") and free_vram < 500 and not self._active_model_in_session and not already_loaded:
                configured = "eco"
                reason = f"Auto-adapted to Eco (tight free VRAM: {free_vram} MB)"
            elif configured == "performance" and free_ram < 3.2:
                configured = "balanced"
                reason = f"Auto-stepped down to Balanced (free RAM {free_ram:.1f} GB)"

        cfg = dict(PERFORMANCE_PROFILES[configured])
        if self._auto_adapt:
            if not self._active_model_in_session and self._session_ctx is None:
                metrics = hardware_monitor.get_live_metrics(gpu_poll_interval_s=10.0)
                gpu = metrics.get("gpu", {})
                free_vram = gpu.get("vram_free_mb", 6000) if gpu.get("available") else 6000
                if gpu.get("available") and free_vram < 2500 and int(cfg.get("num_ctx", 4096)) > 2048:
                    self._session_ctx = 2048
                    reason = f"{reason} (num_ctx=2048 for {int(free_vram)} MB free VRAM)"
                else:
                    self._session_ctx = None
            if self._session_ctx is not None:
                cfg["num_ctx"] = min(int(cfg.get("num_ctx", 4096)), self._session_ctx)

        return configured, cfg, reason

    def set_profile(self, profile_name: str, auto_adapt: Optional[bool] = None) -> None:
        name = profile_name.lower().strip()
        if name not in PERFORMANCE_PROFILES:
            raise ValueError(f"Unknown profile '{profile_name}'")
        with self._state_lock:
            self._profile_name = name
            self._session_ctx = None
            db.set_pref("performance_profile", name)
            if auto_adapt is not None:
                self._auto_adapt = bool(auto_adapt)
                db.set_pref("auto_adapt_profile", self._auto_adapt)
        logger.info(f"Performance profile set to '{name}' (auto_adapt={self._auto_adapt})", "INFERENCE")

    def set_preferred(self, provider_or_model: str, model: str | None = None) -> None:
        target = model or provider_or_model
        if target:
            with self._state_lock:
                self._primary_model = target
                db.set_pref("model", target)
                db.set_pref("vision_model", target)
            logger.info(f"Active local model set to '{target}'", "INFERENCE")

    def get_preferred_info(self) -> tuple[str, str]:
        return "ollama", self._primary_model

    def select_runtime_model(self, profile_cfg: dict[str, Any]) -> str:
        """Select single active model based on installed models and profile."""
        installed_names = self.get_installed_model_names()
        if not installed_names:
            return self._primary_model

        if profile_cfg.get("prefer_fallback_model") and self._fallback_model in installed_names:
            return self._fallback_model

        if self._primary_model in installed_names:
            return self._primary_model

        # Prefix match fallback (e.g. 'qwen3.5:4b' matching 'qwen3.5:4b-q4_K_M')
        for m in installed_names:
            if m.startswith(self._primary_model.split(":")[0]):
                return m
        return installed_names[0]

    # ── Discovery & Health ────────────────────────────────────────────────────

    def is_online(self, force_refresh: bool = False) -> bool:
        now = time.time()
        if not force_refresh and (now - self._cached_online_ts < 10.0):
            return self._cached_online
        online = OllamaClient.is_service_online(self._base_url)
        self._cached_online = online
        self._cached_online_ts = now
        return online

    def get_installed_models_detailed(self, force_refresh: bool = False) -> list[dict[str, Any]]:
        now = time.time()
        if not force_refresh and self._cached_models and (now - self._cached_models_ts < 20.0):
            return list(self._cached_models)
        models = OllamaClient.get_installed_models(self._base_url)
        if models:
            self._cached_models = models
            self._cached_models_ts = now
        return list(self._cached_models)

    def get_installed_models(self, force_refresh: bool = False) -> list[str]:
        return self.get_installed_model_names(force_refresh=force_refresh)

    def get_installed_model_names(self, force_refresh: bool = False) -> list[str]:
        return [m["name"] for m in self.get_installed_models_detailed(force_refresh=force_refresh)]

    def get_loaded_models(self) -> list[dict[str, Any]]:
        if not self.is_online():
            return []
        return OllamaClient.get_loaded_models(self._base_url)

    def unload_idle_models(self) -> list[str]:
        """Unload any loaded Ollama models immediately to free GPU VRAM and RAM."""
        unloaded: list[str] = []
        for m in self.get_loaded_models():
            name = m.get("name", "")
            if name and OllamaClient.unload_model(name, self._base_url):
                unloaded.append(name)
                logger.info(f"Unloaded model '{name}' from VRAM/RAM", "INFERENCE")
        with self._state_lock:
            self._active_model_in_session = ""
            self._session_ctx = None
        return unloaded

    def _idle_reaper_loop(self) -> None:
        """Low-overhead idle watchdog; sleeps 30s at a time and unloads models after inactivity."""
        while not self._stop_reaper.wait(timeout=30.0):
            try:
                if self._is_inferring or not self._last_inference_ts:
                    continue
                _, cfg, _ = self.get_profile_config()
                idle_limit = float(cfg.get("idle_unload_seconds", 300))
                if (time.time() - self._last_inference_ts) >= idle_limit:
                    loaded = self.get_loaded_models()
                    if loaded:
                        self.unload_idle_models()
                    self._last_inference_ts = 0.0
            except Exception:
                pass

    def shutdown(self) -> None:
        self._stop_reaper.set()
        for c in list(self._clients.values()):
            c.close()

    def _get_client(self, model_name: str) -> OllamaClient:
        with self._state_lock:
            client = self._clients.get(model_name)
            if client is None:
                client = OllamaClient("ollama", model_name, self._base_url)
                client.initialize()
                self._clients[model_name] = client
            return client

    # ── Single-Model Sequential Inference Execution ───────────────────────────

    def _prepare_model_and_run(self, fn: Callable[[OllamaClient, dict[str, Any]], LLMResponse], task_complexity: str = "normal") -> LLMResponse:
        with self._inference_lock:
            eff_name, cfg, reason = self.get_profile_config()
            target_model = self.select_runtime_model(cfg)

            # Enforce single-model VRAM discipline: unload different model before loading new one
            if self._active_model_in_session and self._active_model_in_session != target_model:
                OllamaClient.unload_model(self._active_model_in_session, self._base_url)
                self._session_ctx = None

            client = self._get_client(target_model)
            self._is_inferring = True
            try:
                resp = fn(client, cfg)
                self._last_inference_ts = time.time()
                self._active_model_in_session = target_model
                self._record_metrics(resp)
                return resp
            finally:
                self._is_inferring = False

    def _record_metrics(self, resp: LLMResponse) -> None:
        with self._state_lock:
            self._stats["total_calls"] += 1
            if not resp.success and not resp.user_cancelled:
                self._stats["total_errors"] += 1
            if resp.success:
                if resp.ttft_ms > 0:
                    self._stats["last_ttft_ms"] = resp.ttft_ms
                    self._ttft_samples.append(resp.ttft_ms)
                    if len(self._ttft_samples) > 30:
                        self._ttft_samples.pop(0)
                    self._stats["avg_ttft_ms"] = int(sum(self._ttft_samples) / len(self._ttft_samples))
                if resp.tokens_per_sec > 0 and resp.tokens_used >= 5:
                    self._stats["last_tokens_per_sec"] = resp.tokens_per_sec
                    self._tps_samples.append(resp.tokens_per_sec)
                    if len(self._tps_samples) > 30:
                        self._tps_samples.pop(0)
                    self._stats["avg_tokens_per_sec"] = round(sum(self._tps_samples) / len(self._tps_samples), 2)
                if getattr(resp, "load_ms", 0) > 0:
                    self._stats["last_load_ms"] = resp.load_ms
                if getattr(resp, "prompt_eval_ms", 0) > 0:
                    self._stats["last_prompt_eval_ms"] = resp.prompt_eval_ms

    def chat(
        self,
        messages: list[dict[str, Any]],
        system_prompt: str = "",
        task_type: str = "general",
        max_tokens: Optional[int] = None,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        think: Optional[bool] = None,
    ) -> LLMResponse:
        """Send structured multi-turn system/user/assistant messages via Ollama /api/chat."""
        if cancel_event and cancel_event.is_set():
            return LLMResponse(text="", model=self._primary_model, provider="ollama", success=False, error="Cancelled by user", user_cancelled=True)
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            use_think = cfg["think"] if think is None else think
            full_msgs = list(messages or [])
            if system_prompt:
                if not full_msgs or full_msgs[0].get("role") != "system":
                    full_msgs.insert(0, {"role": "system", "content": system_prompt})
                else:
                    full_msgs[0] = {"role": "system", "content": system_prompt}
            return client.chat(
                messages=full_msgs,
                tools=None,
                num_ctx=cfg["num_ctx"],
                max_tokens=max_tokens or cfg["max_tokens"],
                think=use_think,
                keep_alive=cfg["keep_alive"],
                on_token=on_token,
                cancel_event=cancel_event,
            )

        return self._prepare_model_and_run(_run)

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        complex_reasoning: bool = False,
        max_tokens: Optional[int] = None,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        think: Optional[bool] = None,
    ) -> LLMResponse:
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            if think is not None:
                use_think = bool(think)
            elif self._profile_name in ("eco", "balanced"):
                # Deterministic non-thinking execution in Eco/Balanced (prevents latency spikes & KV breaks)
                use_think = bool(cfg.get("think", False))
            else:
                use_think = bool(cfg.get("complex_think", False)) if complex_reasoning else bool(cfg.get("think", False))
            return client.chat(
                messages=messages,
                tools=tools,
                num_ctx=cfg["num_ctx"],
                max_tokens=max_tokens or cfg["max_tokens"],
                temperature=0.2,
                think=use_think,
                keep_alive=cfg["keep_alive"],
                on_token=on_token,
                cancel_event=cancel_event,
            )

        return self._prepare_model_and_run(_run)

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        task_type: str = "general",
        max_tokens: Optional[int] = None,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        think: Optional[bool] = None,
    ) -> LLMResponse:
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            use_think = cfg["think"] if think is None else think
            return client.generate(
                prompt=prompt,
                system_prompt=system_prompt,
                max_tokens=max_tokens or cfg["max_tokens"],
                on_token=on_token,
                cancel_event=cancel_event,
                num_ctx=cfg["num_ctx"],
                think=use_think,
                keep_alive=cfg["keep_alive"],
            )

        return self._prepare_model_and_run(_run)

    def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        task_type: str = "tool_calling",
        max_tokens: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> LLMResponse:
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            return client.generate_json(
                prompt=prompt,
                system_prompt=system_prompt,
                max_tokens=max_tokens or min(cfg["max_tokens"], 900),
                cancel_event=cancel_event,
                num_ctx=int(cfg["num_ctx"]),
                think=False,
                keep_alive=cfg["keep_alive"],
            )

        return self._prepare_model_and_run(_run)

    def generate_vision(
        self,
        prompt: str,
        image_bytes: bytes,
        system_prompt: str = "",
        cancel_event: Optional[threading.Event] = None,
    ) -> LLMResponse:
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            return client.generate_vision(
                prompt=prompt,
                image_bytes=image_bytes,
                system_prompt=system_prompt,
                max_tokens=1024,
                num_ctx=cfg["num_ctx"],
                keep_alive=cfg["keep_alive"],
                cancel_event=cancel_event,
            )

        return self._prepare_model_and_run(_run)

    def get_diagnostics(self) -> dict[str, Any]:
        eff_name, cfg, reason = self.get_profile_config()
        return {
            "online": self.is_online(),
            "configured_model": self._primary_model,
            "fallback_model": self._fallback_model,
            "configured_profile": self._profile_name,
            "effective_profile": eff_name,
            "adaptation_reason": reason,
            "auto_adapt": self._auto_adapt,
            "num_ctx": cfg["num_ctx"],
            "is_inferring": self._is_inferring,
            "loaded_models": self.get_loaded_models(),
            "stats": dict(self._stats),
        }

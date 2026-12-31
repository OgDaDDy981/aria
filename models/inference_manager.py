"""
ARIA — Hardware-Aware Inference Manager (v5.0)
Controls model lifecycle, Eco/Balanced/Performance resource profiles, single-model VRAM discipline,
automatic resource adaptation (RAM/VRAM/battery), idle unloading, and performance metrics.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import weakref
from typing import Any, Callable, Optional

from config import (
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_MODEL,
    DEFAULT_VISION_MODEL,
    OLLAMA_BASE_URL,
    PERFORMANCE_PROFILES,
    get_ollama_runtime_status,
    validate_ollama_runtime_env,
)
from core.hardware import hardware_monitor
from core.lifecycle import CREATE_NO_WINDOW, lifecycle_manager
from memory.database import db
from memory.logger import logger
from models.base_client import LLMResponse
from models.ollama_client import OllamaClient


MAI_UI_MODELS: tuple[str, ...] = (
    "ahmadwaqar/mai-ui:2b",
    "maternion/mai-ui:2b",
    "mai-ui:2b",
)

_EMBED_MODEL_MARKERS: tuple[str, ...] = ("nomic-embed", "bge-", "mxbai-embed", "embed")
_VISION_MODEL_MARKERS: tuple[str, ...] = ("mai-ui", "vl", "vision", "qwen3.5:4b", "qwen3.5:2b", "llava", "gemma3")
_THINKING_MODEL_MARKERS: tuple[str, ...] = ("qwen3", "deepseek-r1", "qwq", "reasoning")
_THINKING_R1_RE = re.compile(r"(?:^|[-_:/])r1(?:$|[-_:])", re.IGNORECASE)
_RETRYABLE_MODEL_ERR_RE = re.compile(
    r"(?:not\s+found|404|out\s+of\s+memory|\boom\b|cuda\s+error|unable\s+to\s+allocate|failed\s+to\s+allocate)",
    re.IGNORECASE,
)


def _is_embedding_model(name: str) -> bool:
    low = str(name or "").strip().lower()
    return any(tok in low for tok in _EMBED_MODEL_MARKERS)


def _is_vision_model(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low or _is_embedding_model(low):
        return False
    return any(tok in low for tok in _VISION_MODEL_MARKERS)


def _model_supports_thinking(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low or _is_embedding_model(low):
        return False
    if any(tok in low for tok in _THINKING_MODEL_MARKERS):
        return True
    return bool(_THINKING_R1_RE.search(low))


def _canonical_model_name(name: str) -> str:
    """Normalize Ollama model tag for ownership matching (`llama3` == `llama3:latest`)."""
    low = str(name or "").strip().lower()
    if not low:
        return ""
    tail = low.rsplit("/", 1)[-1]
    if ":" not in tail:
        return f"{low}:latest"
    return low

# Process-global active inference tracker so secondary InferenceManager instances
# (or tests) never reap/evict models mid-generation or right after another instance's turn.
_GLOBAL_INFER_LOCK = threading.Lock()
_GLOBAL_ACTIVE_INFER_COUNT: int = 0
_GLOBAL_LAST_INFER_TS: float = 0.0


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
        self._vision_model: str = prefs.get("vision_model", DEFAULT_VISION_MODEL)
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
        self._aria_loaded_models: set[str] = set()
        self._session_ctx: Optional[int] = None
        self._is_inferring: bool = False
        self._last_prefix_hash: str = ""
        self._stats = {
            "total_calls": 0,
            "total_errors": 0,
            "last_ttft_ms": 0,
            "last_tokens_per_sec": 0.0,
            "avg_ttft_ms": 0,
            "avg_tokens_per_sec": 0.0,
            "last_prompt_tokens": 0,
            "last_prompt_eval_ms": 0,
            "last_prompt_eval_tok_per_s": 0.0,
            "kv_cache_hit_likely": False,
            "prefix_total_calls": 0,
            "prefix_stable_calls": 0,
            "prefix_reuse_rate_pct": 0.0,
        }
        self._ttft_samples: list[int] = []
        self._tps_samples: list[float] = []

        self._stop_reaper = threading.Event()
        self._reaper_thread = threading.Thread(target=self._idle_reaper_loop, daemon=True, name="ARIA-VRAM-Reaper")
        self._reaper_thread.start()
        try:
            self_ref = weakref.ref(self)
            self._hook_prefix = f"inference_{id(self)}"
            lifecycle_manager.register_thread(
                f"vram-reaper:{id(self)}",
                self._reaper_thread,
                stop_fn=self._stop_reaper.set,
                join_timeout=0.8,
            )
            lifecycle_manager.register_shutdown_hook(
                f"inference_vram_reclaim:{id(self)}",
                lambda r=self_ref: (
                    r().unload_idle_models()
                    if (r() is not None and not lifecycle_manager.is_shutting_down and not lifecycle_manager.has_active_lease("ollama"))
                    else []
                ),
                priority=29,
                idle_reclaim=True,
                lease_key="ollama",
            )
            lifecycle_manager.register_shutdown_hook(
                f"inference_shutdown:{id(self)}",
                lambda r=self_ref: (r().shutdown() if r() is not None else None),
                priority=45,
                idle_reclaim=False,
            )
            lifecycle_manager.register_shutdown_hook(
                f"ollama_daemon_exit:{id(self)}",
                lambda r=self_ref: (r()._stop_owned_or_configured_ollama() if r() is not None else False),
                priority=60,
                idle_reclaim=False,
            )
        except Exception:
            pass

    # ── Profile & Hardware Adaptation ─────────────────────────────────────────

    def get_profile_config(
        self,
        task_demand: str = "normal",
        ctx_override: Optional[int] = None,
    ) -> tuple[str, dict[str, Any], str]:
        """
        Return (effective_profile_name, config_dict, adaptation_reason).
        Automatically steps down to 'eco' on battery/RAM stress and tiers `num_ctx` cleanly by
        `task_demand` ('quick' <= 4096, 'normal' profile baseline, 'heavy' 8192-16384 within VRAM limits).
        """
        configured = self._profile_name
        reason = "User configured"
        demand = str(task_demand or "normal").strip().lower()
        if demand not in ("quick", "normal", "heavy"):
            demand = "normal"

        cfg = dict(PERFORMANCE_PROFILES[configured])
        if ctx_override is not None:
            clamped_ctx = max(1024, min(int(ctx_override), 32768))
            cfg["num_ctx"] = clamped_ctx
            cfg["ctx_tier"] = demand
            return configured, cfg, f"{reason} (locked task num_ctx={clamped_ctx})"

        already_loaded = False
        already_resident_pct = 0.0
        eff_session_ctx = self._session_ctx
        metrics: dict[str, Any] | None = None
        if self._auto_adapt and configured != "eco":
            metrics = hardware_monitor.get_live_metrics(gpu_poll_interval_s=10.0)
            free_ram = float(metrics.get("ram_free_gb", 8.0) or 8.0)
            gpu = metrics.get("gpu", {})
            free_vram = int(gpu.get("vram_free_mb", 6000) if gpu.get("available") else 6000)
            on_battery = bool(metrics.get("on_battery", False))
            if not self._active_model_in_session and gpu.get("available") and free_vram < 2500 and self.is_online():
                loaded = OllamaClient.get_loaded_models(self._base_url)
                for m in loaded:
                    if m.get("name") == self._primary_model:
                        already_loaded = True
                        loaded_ctx = int(m.get("context_length", 0) or 0)
                        sz = float(m.get("size_mb", 0) or m.get("size", 0) or 0)
                        sz_v = float(m.get("vram_mb", 0) or m.get("size_vram", 0) or 0)
                        if sz > 0:
                            already_resident_pct = round((sz_v / sz) * 100.0, 1)
                        if loaded_ctx in (1024, 2048, 3072, 4096, 6144, 8192, 12288, 16384):
                            eff_session_ctx = loaded_ctx
                        break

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

        # Tier num_ctx by task demand while honoring 6 GB VRAM spill safety
        if metrics is None:
            metrics = hardware_monitor.get_live_metrics(gpu_poll_interval_s=10.0)
        gpu = metrics.get("gpu", {})
        free_vram = int(gpu.get("vram_free_mb", 6000) if gpu.get("available") else 6000)
        total_vram = int(gpu.get("vram_total_mb", 0) if gpu.get("available") else 0)
        free_ram = float(metrics.get("ram_free_gb", 8.0) or 8.0)
        ollama_env = get_ollama_runtime_status()
        # Avoid forcing num_gpu=999 blindly on <= 6 GB GPUs under VRAM pressure; let Ollama auto-offload safely
        if gpu.get("available"):
            if total_vram > 6500 or (total_vram >= 5500 and free_vram >= 4200 and free_ram >= 3.0):
                cfg["num_gpu"] = 999
            else:
                cfg.pop("num_gpu", None)

        if demand == "quick":
            cfg["num_ctx"] = min(int(cfg.get("num_ctx", 4096)), 4096)
            cfg["ctx_tier"] = "quick"
            return configured, cfg, f"{reason} (compact 4K quick tier)"

        if demand == "heavy" and configured != "eco":
            if not (gpu.get("available") and not already_loaded and free_vram < 1400):
                target_heavy = 16384 if (total_vram >= 5500 and free_ram >= 3.2 and (free_vram >= 4200 or (already_loaded and already_resident_pct >= 92.0 and free_vram >= 1800))) else (
                    12288 if (total_vram >= 5500 and free_ram >= 2.8 and (free_vram >= 3500 or (already_loaded and already_resident_pct >= 90.0 and free_vram >= 1300))) else 8192
                )
                if ollama_env.get("kv_cache_optimized") and free_ram >= float(cfg.get("min_free_ram_gb", 2.5)):
                    if not gpu.get("available") or (total_vram >= 5500 and (free_vram >= 1500 or (already_loaded and already_resident_pct >= 90.0 and free_vram >= 1000))):
                        cfg["num_ctx"] = max(int(cfg.get("num_ctx", 4096)), target_heavy)
                        cfg["ctx_tier"] = f"heavy_{cfg['num_ctx']}"
                        kv_t = ollama_env["effective"]["OLLAMA_KV_CACHE_TYPE"]
                        return configured, cfg, f"{reason} (heavy num_ctx={cfg['num_ctx']} with {kv_t} KV cache)"

        if self._auto_adapt:
            if not self._active_model_in_session and eff_session_ctx is None:
                max_auto_ctx = int(cfg.get("max_auto_ctx", cfg["num_ctx"]) or cfg["num_ctx"])
                vram_clamp_mb = 1100 if demand == "heavy" else 2500
                if gpu.get("available") and free_vram < vram_clamp_mb and int(cfg.get("num_ctx", 4096)) > 2048 and not already_loaded:
                    eff_session_ctx = 2048
                    reason = f"{reason} (num_ctx=2048 for {int(free_vram)} MB free VRAM)"
                elif (
                    max_auto_ctx > int(cfg.get("num_ctx", 4096))
                    and ollama_env.get("kv_cache_optimized")
                    and gpu.get("available")
                    and total_vram >= 5500
                    and free_ram >= float(cfg.get("min_free_ram_gb", 2.5))
                    and (free_vram >= 3400 or (already_loaded and already_resident_pct >= 90.0 and free_vram >= 1200))
                ):
                    eff_session_ctx = max_auto_ctx
                    kv_type = ollama_env["effective"]["OLLAMA_KV_CACHE_TYPE"]
                    reason = f"{reason} (num_ctx={max_auto_ctx} with {kv_type} KV cache & {free_vram} MB free VRAM)"
                else:
                    eff_session_ctx = None
            if eff_session_ctx is not None:
                cfg["num_ctx"] = int(eff_session_ctx)

        cfg["ctx_tier"] = demand
        return configured, cfg, reason

    def update_session_ctx(self, ctx_value: Optional[int]) -> None:
        """Explicitly update cached session context size without mutating state inside read paths."""
        with self._state_lock:
            self._session_ctx = max(1024, min(int(ctx_value), 32768)) if ctx_value is not None else None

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

    def set_preferred(self, provider_or_model: str, model: str | None = None) -> bool:
        target = str(model or provider_or_model or "").strip()
        if not target:
            return False
        with self._state_lock:
            changed = target != self._primary_model
            self._primary_model = target
            if changed:
                self._session_ctx = None
                self._last_prefix_hash = ""
            db.set_pref("model", target)
        logger.info(f"Active local model set to '{target}' (changed={changed})", "INFERENCE")
        return changed

    def get_preferred_info(self) -> tuple[str, str]:
        return "ollama", self._primary_model

    def select_runtime_model(self, profile_cfg: dict[str, Any]) -> str:
        """Select single active non-embedding model based on installed models and profile."""
        installed_names = [m for m in self.get_installed_model_names() if not _is_embedding_model(m)]
        if not installed_names:
            if profile_cfg.get("prefer_fallback_model") and self._fallback_model and not _is_embedding_model(self._fallback_model):
                return self._fallback_model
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
        if not force_refresh and self._cached_models_ts > 0.0 and (now - self._cached_models_ts < 20.0):
            return list(self._cached_models)
        if not self.is_online(force_refresh=force_refresh):
            return list(self._cached_models)
        models = OllamaClient.get_installed_models(self._base_url)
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

    def _detect_ollama_status(self) -> dict[str, Any]:
        """Detect an already-running compatible Ollama instance and record external ownership if not owned by ARIA."""
        if OllamaClient.is_service_online(self._base_url):
            self._cached_online = True
            self._cached_online_ts = time.time()
            owned_alive = lifecycle_manager.is_owned_ollama_alive()
            pid_on_url = OllamaClient.find_running_ollama_pid(self._base_url)
            # Only classify as owned when the live daemon serving THIS URL matches ARIA's owned PID
            owned = bool(owned_alive and (pid_on_url <= 0 or pid_on_url == lifecycle_manager.ollama_pid))
            pid = lifecycle_manager.ollama_pid if owned else pid_on_url
            if not owned:
                lifecycle_manager.register_external_service(
                    "ollama",
                    "external-ollama",
                    pid=pid,
                    detail=self._base_url,
                )
            return {
                "ready": True,
                "owned": owned,
                "reused": not owned,
                "pid": pid,
                "url": self._base_url,
            }
        return {"ready": False}

    def ensure_ollama_running(self, *, force_start: bool = False) -> dict[str, Any]:
        """
        Feature-aware, concurrency-safe Ollama dependency coordinator:
        - Reuses an existing compatible Ollama server first (marking it external).
        - Starts an isolated ARIA-owned `ollama serve` on demand when permitted.
        - Handles occupied ports, immediate startup crashes, and shutdown mid-start.
        """
        if (
            not force_start
            and self._cached_online
            and (time.time() - self._cached_online_ts) < 4.0
            and not lifecycle_manager.is_shutting_down
        ):
            owned_fast = lifecycle_manager.is_owned_ollama_alive()
            lifecycle_manager.touch_dependency("ollama")
            return {"ready": True, "owned": owned_fast, "reused": not owned_fast, "cached": True, "url": self._base_url}

        def _start_owned_ollama() -> dict[str, Any]:
            host, port = OllamaClient.parse_host_port(self._base_url)
            if host not in ("127.0.0.1", "localhost", "::1"):
                return {"ready": False, "error": f"Cannot auto-start non-local Ollama URL: {self._base_url}"}
            if OllamaClient.is_port_in_use(host, port) and not OllamaClient.is_service_online(self._base_url):
                return {"ready": False, "error": f"Ollama port {port} is already occupied by another process."}

            exe = OllamaClient.find_ollama_executable()
            if not exe:
                return {"ready": False, "error": "Ollama executable not found."}

            env = os.environ.copy()
            env["OLLAMA_HOST"] = f"{host}:{port}"
            validate_ollama_runtime_env(env=env, apply=True)
            flags = lifecycle_manager.create_breakaway_flags(CREATE_NO_WINDOW)
            proc: subprocess.Popen[Any] | None = None
            try:
                proc = subprocess.Popen(
                    [exe, "serve"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                    shell=False,
                )
            except OSError:
                # Outer IDE/CI job objects may disallow breakaway; fall back cleanly
                proc = subprocess.Popen(
                    [exe, "serve"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW,
                    shell=False,
                )

            lifecycle_manager.record_owned_ollama(proc.pid, exe_path=exe, proc_obj=proc)
            deadline = time.monotonic() + 25.0
            while time.monotonic() < deadline:
                if lifecycle_manager.is_shutting_down:
                    lifecycle_manager.stop_owned_ollama(timeout_s=1.5)
                    return {"ready": False, "aborted_on_shutdown": True, "error": "Aborted during shutdown."}
                if proc.poll() is not None:
                    # Another Ollama instance might have won the race right before bind
                    if OllamaClient.is_service_online(self._base_url):
                        lifecycle_manager.unregister_process(proc.pid, shutdown_status="exited_race_lost", cleanup_succeeded=True)
                        lifecycle_manager.ollama_started_by_aria = False
                        lifecycle_manager.ollama_pid = 0
                        return self._detect_ollama_status()
                    lifecycle_manager.unregister_process(proc.pid, shutdown_status="crashed_on_start", cleanup_succeeded=True)
                    lifecycle_manager.ollama_started_by_aria = False
                    lifecycle_manager.ollama_pid = 0
                    return {"ready": False, "error": f"Ollama exited immediately (code {proc.returncode})."}
                if OllamaClient.is_port_in_use(host, port, timeout=0.15) and OllamaClient.is_service_online(self._base_url):
                    self._cached_online = True
                    self._cached_online_ts = time.time()
                    self.get_installed_models_detailed(force_refresh=True)
                    logger.info(f"Started ARIA-owned Ollama serve (PID {proc.pid})", "LIFECYCLE")
                    return {"ready": True, "owned": True, "reused": False, "pid": proc.pid}
                time.sleep(0.2)

            lifecycle_manager.stop_owned_ollama(timeout_s=1.5)
            return {"ready": False, "error": "Timed out waiting for Ollama HTTP readiness."}

        return lifecycle_manager.ensure_dependency(
            "ollama",
            self._detect_ollama_status,
            _start_owned_ollama,
            optional=False,
            force_start=force_start,
            retries=0,
            on_abort=lambda: lifecycle_manager.stop_owned_ollama(timeout_s=1.5),
        )

    def _has_loaded_owned_model(self, loaded: Optional[list[dict[str, Any]]] = None) -> bool:
        with self._state_lock:
            owned = set(self._aria_loaded_models)
        if not owned:
            return False
        items = loaded if loaded is not None else self.get_loaded_models()
        return any(_canonical_model_name(str(m.get("name") or "")) in owned for m in items)

    def _unload_owned_models(self, *, loaded: Optional[list[dict[str, Any]]] = None, exclude: str = "") -> list[str]:
        """Unload ONLY resident Ollama models that ARIA itself loaded, preserving external apps' models."""
        with self._state_lock:
            owned = set(self._aria_loaded_models)
        if not owned:
            return []
        if not self.is_online():
            return []
        items = loaded if loaded is not None else OllamaClient.get_loaded_models(self._base_url)
        exclude_canon = _canonical_model_name(exclude) if exclude else ""
        resident_owned: list[tuple[str, str]] = []
        resident_canons: set[str] = set()
        for m in items:
            raw_name = str(m.get("name") or "").strip()
            canon = _canonical_model_name(raw_name)
            if not raw_name or not canon:
                continue
            resident_canons.add(canon)
            if canon in owned and canon != exclude_canon:
                resident_owned.append((raw_name, canon))

        # Prune stale entries that are no longer resident on the server (unless excluded)
        with self._state_lock:
            self._aria_loaded_models = {
                c for c in self._aria_loaded_models if c in resident_canons or (exclude_canon and c == exclude_canon)
            }

        unloaded: list[str] = []
        unloaded_canons: set[str] = set()
        for raw_name, canon in resident_owned:
            if OllamaClient.unload_model(raw_name, self._base_url):
                unloaded.append(raw_name)
                unloaded_canons.add(canon)
                logger.info(f"Unloaded ARIA-owned model '{raw_name}' from VRAM/RAM", "INFERENCE")
        if unloaded_canons:
            with self._state_lock:
                self._aria_loaded_models.difference_update(unloaded_canons)
                if _canonical_model_name(self._active_model_in_session) in unloaded_canons:
                    self._active_model_in_session = ""
                    self._session_ctx = None
        return unloaded

    def unload_idle_models(self) -> list[str]:
        """Unload idle ARIA-owned Ollama models to free VRAM/RAM; never touches externally loaded models."""
        if (self._is_inferring or lifecycle_manager.has_active_lease("ollama")) and not lifecycle_manager.is_shutting_down:
            return []
        return self._unload_owned_models()

    def check_gpu_pressure_yield(self, metrics: Optional[dict[str, Any]] = None) -> list[str]:
        """Unload idle ARIA-owned Ollama models when external GPU apps exert real VRAM pressure."""
        if (
            self._is_inferring
            or lifecycle_manager.has_active_lease("ollama")
            or not lifecycle_manager.auto_reclaim_idle_resources
            or not bool(db.get_pref("auto_gpu_yield", True))
        ):
            return []
        snap = metrics or hardware_monitor.get_live_metrics(gpu_poll_interval_s=8.0)
        gpu = snap.get("gpu") or {}
        if not gpu.get("available"):
            return []
        util = int(gpu.get("gpu_util_pct", 0) or 0)
        free_mb = int(gpu.get("vram_free_mb", 9999) or 9999)
        if util < 75 and free_mb >= 450:
            return []
        with _GLOBAL_INFER_LOCK:
            other_active = _GLOBAL_ACTIVE_INFER_COUNT > 0
            recent_infer = (_GLOBAL_LAST_INFER_TS > 0.0) and ((time.time() - _GLOBAL_LAST_INFER_TS) < 45.0)
        # Never evict mid-generation or within 45s cooldown of active Ollama turns unless critically low VRAM (<350 MB)
        if (other_active or recent_infer) and free_mb >= 350:
            return []
        loaded = self.get_loaded_models()
        if not self._has_loaded_owned_model(loaded):
            return []
        unloaded = self.unload_idle_models()
        if unloaded:
            logger.info(f"Yielded GPU VRAM under pressure (util={util}%, free={free_mb}MB): unloaded {unloaded}", "INFERENCE")
        return unloaded

    def _effective_idle_limit(self, cfg: dict[str, Any]) -> float:
        try:
            pref_val = float(db.get_pref("idle_unload_seconds", 0) or 0)
            if pref_val >= 30:
                return pref_val
        except Exception:
            pass
        return float(cfg.get("idle_unload_seconds", 300))

    def _idle_reaper_loop(self) -> None:
        """Low-overhead idle watchdog; unloads only ARIA-owned models on idle timeout or GPU pressure."""
        while not self._stop_reaper.wait(timeout=30.0):
            try:
                if (
                    self._is_inferring
                    or lifecycle_manager.is_shutting_down
                    or lifecycle_manager.has_active_lease("ollama")
                    or not lifecycle_manager.auto_reclaim_idle_resources
                ):
                    continue
                self.check_gpu_pressure_yield()
                if not self._last_inference_ts:
                    continue
                _, cfg, _ = self.get_profile_config()
                idle_limit = self._effective_idle_limit(cfg)
                with _GLOBAL_INFER_LOCK:
                    other_active = _GLOBAL_ACTIVE_INFER_COUNT > 0
                    recent_global = (_GLOBAL_LAST_INFER_TS > 0.0) and ((time.time() - _GLOBAL_LAST_INFER_TS) < idle_limit)
                if not other_active and not recent_global and (time.time() - self._last_inference_ts) >= idle_limit:
                    loaded = self.get_loaded_models()
                    if self._has_loaded_owned_model(loaded):
                        self._unload_owned_models(loaded=loaded)
                    self._last_inference_ts = 0.0
            except Exception:
                pass

    def _stop_owned_or_configured_ollama(self) -> dict[str, Any]:
        """Stop ONLY ARIA-owned Ollama serve according to exit preference (never kills external Ollama)."""
        return lifecycle_manager.stop_owned_ollama(timeout_s=3.0)

    def shutdown(self) -> None:
        self._stop_reaper.set()
        # Wait briefly for in-flight inference to acknowledge cancellation before evicting weights
        wait_end = time.monotonic() + 1.5
        while self._is_inferring and time.monotonic() < wait_end:
            time.sleep(0.05)
        for h_name in (
            f"inference_vram_reclaim:{id(self)}",
            f"inference_shutdown:{id(self)}",
        ):
            try:
                lifecycle_manager.unregister_shutdown_hook(h_name)
            except Exception:
                pass
        try:
            # Always unload ONLY ARIA-owned models on shutdown so externally loaded models
            # serving other applications remain untouched even when stop_ollama_on_exit=True.
            self._unload_owned_models()
            with self._state_lock:
                self._aria_loaded_models.clear()
                self._active_model_in_session = ""
                self._session_ctx = None
        except Exception:
            pass
        if self._reaper_thread.is_alive() and self._reaper_thread is not threading.current_thread():
            try:
                self._reaper_thread.join(timeout=0.8)
            except Exception:
                pass
        for c in list(self._clients.values()):
            try:
                c.close()
            except Exception:
                pass
        self._cached_online = None

    def _get_client(self, model_name: str) -> OllamaClient:
        with self._state_lock:
            client = self._clients.get(model_name)
            if client is None:
                client = OllamaClient("ollama", model_name, self._base_url)
                client.initialize()
                self._clients[model_name] = client
            return client

    # ── Single-Model Sequential Inference Execution ───────────────────────────

    @staticmethod
    def _compute_prefix_hash(system_text: str = "", tools: Optional[list[dict[str, Any]]] = None) -> str:
        payload = {
            "system": system_text or "",
            "tools": tools or [],
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _prepare_model_and_run(
        self,
        fn: Callable[[OllamaClient, dict[str, Any]], LLMResponse],
        task_complexity: str = "normal",
        prefix_hash: str = "",
        ctx_override: Optional[int] = None,
        use_vision_model: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> LLMResponse:
        if lifecycle_manager.is_shutting_down:
            return LLMResponse(
                text="",
                model=self._primary_model,
                provider="ollama",
                success=False,
                error="ARIA is shutting down.",
            )
        if cancel_event and cancel_event.is_set():
            return LLMResponse(
                text="",
                model=self._primary_model,
                provider="ollama",
                success=False,
                error="Cancelled by user",
                user_cancelled=True,
            )
        ready_status = self.ensure_ollama_running()
        if not (isinstance(ready_status, dict) and ready_status.get("ready")):
            err = (ready_status.get("error") if isinstance(ready_status, dict) else "") or "Ollama service is unavailable."
            return LLMResponse(
                text="",
                model=self._primary_model,
                provider="ollama",
                success=False,
                error=str(err),
            )
        with lifecycle_manager.dependency_lease("ollama", owner="inference"):
            with self._inference_lock:
                eff_name, cfg, reason = self.get_profile_config(task_demand=task_complexity, ctx_override=ctx_override)
                installed = self.get_installed_model_names()
                if use_vision_model:
                    vis_cand = self._vision_model or DEFAULT_VISION_MODEL
                    if not installed:
                        target_model = vis_cand
                    elif vis_cand in installed and _is_vision_model(vis_cand):
                        target_model = vis_cand
                    else:
                        vision_installed = [m for m in installed if _is_vision_model(m)]
                        if vision_installed:
                            target_model = next(
                                (m for m in vision_installed if any(tag in m.lower() for tag in _VISION_MODEL_MARKERS)),
                                vision_installed[0],
                            )
                        else:
                            return LLMResponse(
                                text="",
                                model=vis_cand,
                                provider="ollama",
                                success=False,
                                error="No vision-capable model is installed in Ollama (refusing to send images to a text-only or embedding model).",
                            )
                else:
                    target_model = self.select_runtime_model(cfg)

                # Enforce single-model VRAM discipline ONLY for ARIA-owned models;
                # externally loaded models used by other applications are always preserved.
                loaded = self.get_loaded_models()
                pre_loaded_canon = {_canonical_model_name(str(m.get("name") or "")) for m in loaded if m.get("name")}
                target_canon = _canonical_model_name(target_model)
                swapped = bool(self._unload_owned_models(loaded=loaded, exclude=target_model))
                with self._state_lock:
                    if self._active_model_in_session and _canonical_model_name(self._active_model_in_session) != target_canon:
                        self._active_model_in_session = ""
                        swapped = True
                if swapped:
                    self._session_ctx = None
                    self._last_prefix_hash = ""

                # Record ownership only if ARIA itself initiates loading this model
                # (externally pre-loaded models reused by ARIA stay unowned and untouched).
                aria_initiated_load = target_canon not in pre_loaded_canon
                if aria_initiated_load:
                    with self._state_lock:
                        self._aria_loaded_models.add(target_canon)

                client = self._get_client(target_model)
                global _GLOBAL_ACTIVE_INFER_COUNT, _GLOBAL_LAST_INFER_TS
                self._is_inferring = True
                with _GLOBAL_INFER_LOCK:
                    _GLOBAL_ACTIVE_INFER_COUNT += 1
                try:
                    resp = fn(client, cfg)
                    # Bounded single retry to fallback model on 404 or OOM
                    if (
                        not resp.success
                        and not resp.user_cancelled
                        and _RETRYABLE_MODEL_ERR_RE.search(str(resp.error or ""))
                    ):
                        fb_cand = ""
                        for cand in (self._fallback_model, DEFAULT_FALLBACK_MODEL):
                            c_str = str(cand or "").strip()
                            if (
                                c_str
                                and c_str != target_model
                                and not _is_embedding_model(c_str)
                                and (not installed or c_str in installed)
                                and (not use_vision_model or _is_vision_model(c_str))
                            ):
                                fb_cand = c_str
                                break
                        if fb_cand:
                            logger.warning(
                                f"Retrying inference on fallback '{fb_cand}' after '{target_model}' error: {str(resp.error)[:160]}",
                                "INFERENCE",
                            )
                            if re.search(r"not\s+found|404", str(resp.error or ""), re.IGNORECASE) and aria_initiated_load:
                                with self._state_lock:
                                    self._aria_loaded_models.discard(target_canon)
                            elif aria_initiated_load:
                                try:
                                    if OllamaClient.unload_model(target_model, self._base_url):
                                        with self._state_lock:
                                            self._aria_loaded_models.discard(target_canon)
                                except Exception:
                                    pass
                            fb_canon = _canonical_model_name(fb_cand)
                            if fb_canon not in pre_loaded_canon:
                                with self._state_lock:
                                    self._aria_loaded_models.add(fb_canon)
                                aria_initiated_load = True
                            else:
                                aria_initiated_load = False
                            fb_cfg = dict(cfg)
                            if re.search(r"out\s+of\s+memory|\boom\b|cuda\s+error|allocate", str(resp.error or ""), re.IGNORECASE):
                                fb_cfg.pop("num_gpu", None)
                            fb_client = self._get_client(fb_cand)
                            resp = fn(fb_client, fb_cfg)
                            target_model = fb_cand
                            target_canon = fb_canon
                    elif (
                        not resp.success
                        and aria_initiated_load
                        and re.search(r"not\s+found|404", str(resp.error or ""), re.IGNORECASE)
                    ):
                        with self._state_lock:
                            self._aria_loaded_models.discard(target_canon)

                    now_ts = time.time()
                    self._last_inference_ts = now_ts
                    with _GLOBAL_INFER_LOCK:
                        _GLOBAL_LAST_INFER_TS = now_ts
                    if resp.success:
                        with self._state_lock:
                            self._active_model_in_session = target_model
                        if ctx_override is None and cfg.get("num_ctx"):
                            self.update_session_ctx(int(cfg["num_ctx"]))
                    self._record_metrics(resp, prefix_hash=prefix_hash)
                    return resp
                finally:
                    self._is_inferring = False
                    with _GLOBAL_INFER_LOCK:
                        _GLOBAL_ACTIVE_INFER_COUNT = max(0, _GLOBAL_ACTIVE_INFER_COUNT - 1)

    def _record_metrics(self, resp: LLMResponse, prefix_hash: str = "") -> None:
        with self._state_lock:
            self._stats["total_calls"] += 1
            if prefix_hash:
                self._stats["prefix_total_calls"] += 1
                if prefix_hash == self._last_prefix_hash:
                    self._stats["prefix_stable_calls"] += 1
                self._last_prefix_hash = prefix_hash
                total_p = max(1, int(self._stats["prefix_total_calls"]))
                self._stats["prefix_reuse_rate_pct"] = round(
                    (float(self._stats["prefix_stable_calls"]) / total_p) * 100.0, 1
                )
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
                prompt_toks = int(getattr(resp, "prompt_tokens", 0) or 0)
                prompt_ms = int(getattr(resp, "prompt_eval_ms", 0) or 0)
                self._stats["last_prompt_tokens"] = prompt_toks
                if prompt_ms > 0:
                    self._stats["last_prompt_eval_ms"] = prompt_ms
                    ptps = round(prompt_toks / max(prompt_ms / 1000.0, 0.001), 1) if prompt_toks > 0 else 0.0
                    self._stats["last_prompt_eval_tok_per_s"] = ptps
                    self._stats["kv_cache_hit_likely"] = bool(prompt_toks >= 256 and ptps >= 1500.0)

    @staticmethod
    def _resolve_selective_think(
        cfg: dict[str, Any],
        *,
        explicit_think: Optional[bool],
        complex_reasoning: bool = False,
        requested_mode: str = "auto",
        is_tool_turn: bool = False,
        max_tokens: Optional[int] = None,
    ) -> bool:
        """
        Keep extended thinking OFF by default in Quick/Auto/Balanced and tool-calling turns;
        enable automatically ONLY on complex math/logic/planning turns inside Performance mode
        when token budget >= 4096 so <think> cannot starve visible output to 0 chars.
        """
        if explicit_think is not None:
            return bool(explicit_think)
        req_l = str(requested_mode or "auto").strip().lower()
        if req_l == "quick" or is_tool_turn:
            return False
        if max_tokens is not None and int(max_tokens) < 4096:
            return False
        if bool(cfg.get("complex_think", False)) and complex_reasoning:
            return True
        return bool(cfg.get("think", False))

    def chat(
        self,
        messages: list[dict[str, Any]],
        system_prompt: str = "",
        task_type: str = "general",
        max_tokens: Optional[int] = None,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        think: Optional[bool] = None,
        complex_reasoning: bool = False,
        requested_mode: str = "auto",
        task_demand: str = "normal",
        num_ctx_override: Optional[int] = None,
    ) -> LLMResponse:
        """Send structured multi-turn system/user/assistant messages via Ollama /api/chat."""
        if cancel_event and cancel_event.is_set():
            return LLMResponse(text="", model=self._primary_model, provider="ollama", success=False, error="Cancelled by user", user_cancelled=True)
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            eff_max = max_tokens if max_tokens is not None else cfg["max_tokens"]
            use_think = (
                self._resolve_selective_think(
                    cfg,
                    explicit_think=think,
                    complex_reasoning=complex_reasoning,
                    requested_mode=requested_mode,
                    is_tool_turn=False,
                    max_tokens=eff_max,
                )
                if _model_supports_thinking(getattr(client, "model", self._primary_model))
                else None
            )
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
                max_tokens=eff_max,
                think=use_think,
                keep_alive=cfg["keep_alive"],
                on_token=on_token,
                cancel_event=cancel_event,
                num_gpu=cfg.get("num_gpu"),
            )

        sys_text = system_prompt or (
            str(messages[0].get("content", "")) if messages and messages[0].get("role") == "system" else ""
        )
        return self._prepare_model_and_run(
            _run,
            task_complexity=task_demand,
            prefix_hash=self._compute_prefix_hash(sys_text, None),
            ctx_override=num_ctx_override,
            cancel_event=cancel_event,
        )

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        complex_reasoning: bool = False,
        max_tokens: Optional[int] = None,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        think: Optional[bool] = None,
        requested_mode: str = "auto",
        task_demand: str = "normal",
        num_ctx_override: Optional[int] = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            eff_max = max_tokens if max_tokens is not None else cfg["max_tokens"]
            use_think = (
                self._resolve_selective_think(
                    cfg,
                    explicit_think=think,
                    complex_reasoning=complex_reasoning,
                    requested_mode=requested_mode,
                    is_tool_turn=True if think is None else False,
                    max_tokens=eff_max,
                )
                if _model_supports_thinking(getattr(client, "model", self._primary_model))
                else None
            )
            return client.chat(
                messages=messages,
                tools=tools,
                num_ctx=cfg["num_ctx"],
                max_tokens=eff_max,
                temperature=float(temperature),
                think=use_think,
                keep_alive=cfg["keep_alive"],
                on_token=on_token,
                cancel_event=cancel_event,
                num_gpu=cfg.get("num_gpu"),
            )

        sys_text = str(messages[0].get("content", "")) if messages and messages[0].get("role") == "system" else ""
        return self._prepare_model_and_run(
            _run,
            task_complexity=task_demand,
            prefix_hash=self._compute_prefix_hash(sys_text, tools),
            ctx_override=num_ctx_override,
            cancel_event=cancel_event,
        )

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        task_type: str = "general",
        max_tokens: Optional[int] = None,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        think: Optional[bool] = None,
        complex_reasoning: bool = False,
        requested_mode: str = "auto",
        task_demand: str = "normal",
        num_ctx_override: Optional[int] = None,
    ) -> LLMResponse:
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            eff_max = max_tokens if max_tokens is not None else cfg["max_tokens"]
            use_think = (
                self._resolve_selective_think(
                    cfg,
                    explicit_think=think,
                    complex_reasoning=complex_reasoning,
                    requested_mode=requested_mode,
                    is_tool_turn=False,
                    max_tokens=eff_max,
                )
                if _model_supports_thinking(getattr(client, "model", self._primary_model))
                else None
            )
            return client.generate(
                prompt=prompt,
                system_prompt=system_prompt,
                max_tokens=eff_max,
                on_token=on_token,
                cancel_event=cancel_event,
                num_ctx=cfg["num_ctx"],
                think=use_think,
                keep_alive=cfg["keep_alive"],
                num_gpu=cfg.get("num_gpu"),
            )

        return self._prepare_model_and_run(
            _run,
            task_complexity=task_demand,
            ctx_override=num_ctx_override,
            cancel_event=cancel_event,
        )

    def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        task_type: str = "tool_calling",
        max_tokens: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
        json_schema: Optional[dict[str, Any]] = None,
        task_demand: str = "normal",
    ) -> LLMResponse:
        def _run(client: OllamaClient, cfg: dict[str, Any]) -> LLMResponse:
            eff_max = max_tokens if max_tokens is not None else min(cfg["max_tokens"], 900)
            return client.generate_json(
                prompt=prompt,
                system_prompt=system_prompt,
                max_tokens=eff_max,
                cancel_event=cancel_event,
                num_ctx=int(cfg["num_ctx"]),
                think=False if _model_supports_thinking(getattr(client, "model", self._primary_model)) else None,
                keep_alive=cfg["keep_alive"],
                json_schema=json_schema,
                num_gpu=cfg.get("num_gpu"),
            )

        return self._prepare_model_and_run(
            _run,
            task_complexity=task_demand,
            prefix_hash=self._compute_prefix_hash(system_prompt or "", None),
            cancel_event=cancel_event,
        )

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
                num_gpu=cfg.get("num_gpu"),
                think=False if _model_supports_thinking(getattr(client, "model", self._primary_model)) else None,
            )

        return self._prepare_model_and_run(_run, use_vision_model=True, cancel_event=cancel_event)

    def resolve_mai_ui_model(self, force_refresh: bool = False) -> str:
        """Detect an installed local MAI-UI-2B model (ahmadwaqar/mai-ui:2b or maternion/mai-ui:2b)."""
        installed = self.get_installed_model_names(force_refresh=force_refresh)
        if not installed:
            return ""
        lower_map = {str(m).strip().lower(): str(m).strip() for m in installed if str(m).strip()}
        for cand in MAI_UI_MODELS:
            if cand.lower() in lower_map:
                return lower_map[cand.lower()]
        for low, orig in lower_map.items():
            if "mai-ui" in low:
                return orig
        return ""

    def query_mai_ui_grounding(
        self,
        image_bytes: bytes,
        objective: str,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> LLMResponse:
        """
        Execute on-demand 2B visual GUI grounding under strict 6 GB VRAM protection.
        Yields loaded models if needed and enforces keep_alive=0 + format='json' + temperature=0.0
        so MAI-UI-2B immediately unloads right after emitting the target bounding box.
        """
        if lifecycle_manager.is_shutting_down:
            return LLMResponse(
                text="", model="mai-ui:2b", provider="ollama",
                success=False, error="ARIA is shutting down.",
            )
        if cancel_event and cancel_event.is_set():
            return LLMResponse(
                text="", model="mai-ui:2b", provider="ollama",
                success=False, error="Cancelled by user", user_cancelled=True,
            )
        ready_status = self.ensure_ollama_running()
        if not (isinstance(ready_status, dict) and ready_status.get("ready")):
            err = (ready_status.get("error") if isinstance(ready_status, dict) else "") or "Ollama service is offline."
            return LLMResponse(
                text="", model="ahmadwaqar/mai-ui:2b", provider="ollama",
                success=False, error=f"Ollama is offline: {err}",
            )
        mai_model = self.resolve_mai_ui_model()
        if not mai_model:
            return LLMResponse(
                text="", model="ahmadwaqar/mai-ui:2b", provider="ollama",
                success=False, error="MAI-UI-2B model is not installed in Ollama.",
            )

        prompt = (
            f"Target UI element to interact with: {str(objective or '').strip()[:260]}\n"
            "Locate the exact bounding box [x1, y1, x2, y2] in image pixel coordinates.\n"
            'Respond STRICTLY with JSON: {"bbox": [x1, y1, x2, y2], "reason": "<short label>"}.'
        )
        system_prompt = (
            'Return strictly JSON {"bbox": [x1, y1, x2, y2], "reason": "..."} for the single best control.'
        )

        with lifecycle_manager.dependency_lease("ollama", owner="mai_ui_grounding"):
            with self._inference_lock:
                # Strict single-model 6 GB VRAM guard: unload ONLY ARIA-owned models before transient 2B call
                loaded = self.get_loaded_models()
                pre_loaded_canon = {_canonical_model_name(str(m.get("name") or "")) for m in loaded if m.get("name")}
                mai_canon = _canonical_model_name(mai_model)
                mai_pre_loaded = mai_canon in pre_loaded_canon
                self._unload_owned_models(loaded=loaded, exclude=mai_model)
                with self._state_lock:
                    if self._active_model_in_session and _canonical_model_name(self._active_model_in_session) != mai_canon:
                        self._active_model_in_session = ""
                        self._session_ctx = None
                        self._last_prefix_hash = ""
                    if not mai_pre_loaded:
                        self._aria_loaded_models.add(mai_canon)

                client = self._get_client(mai_model)
                global _GLOBAL_ACTIVE_INFER_COUNT, _GLOBAL_LAST_INFER_TS
                self._is_inferring = True
                with _GLOBAL_INFER_LOCK:
                    _GLOBAL_ACTIVE_INFER_COUNT += 1
                try:
                    resp = client.generate_vision(
                        prompt=prompt,
                        image_bytes=image_bytes,
                        system_prompt=system_prompt,
                        max_tokens=220,
                        num_ctx=2048,
                        keep_alive=0 if not mai_pre_loaded else "5m",
                        cancel_event=cancel_event,
                        response_format="json",
                        temperature=0.0,
                        think=False if _model_supports_thinking(getattr(client, "model", self._primary_model)) else None,
                    )
                    now_ts = time.time()
                    self._last_inference_ts = now_ts
                    with _GLOBAL_INFER_LOCK:
                        _GLOBAL_LAST_INFER_TS = now_ts
                    # Immediate eviction policy: do not mark MAI-UI-2B as session resident
                    if not mai_pre_loaded:
                        with self._state_lock:
                            self._active_model_in_session = ""
                    self._record_metrics(resp, prefix_hash="")
                    return resp
                finally:
                    self._is_inferring = False
                    with _GLOBAL_INFER_LOCK:
                        _GLOBAL_ACTIVE_INFER_COUNT = max(0, _GLOBAL_ACTIVE_INFER_COUNT - 1)
                    if not mai_pre_loaded:
                        try:
                            if OllamaClient.unload_model(mai_model, self._base_url):
                                with self._state_lock:
                                    self._aria_loaded_models.discard(mai_canon)
                        except Exception:
                            pass

    def get_diagnostics(self) -> dict[str, Any]:
        eff_name, cfg, reason = self.get_profile_config()
        loaded = self.get_loaded_models()
        gpu = hardware_monitor.get_gpu_metrics(min_interval_s=8.0)
        ollama_env = get_ollama_runtime_status()
        gpu_resident_pct = 0.0
        for m in loaded:
            sz = float(m.get("size_mb", 0) or m.get("size", 0) or 0)
            sz_v = float(m.get("vram_mb", 0) or m.get("size_vram", 0) or 0)
            if sz > 0:
                gpu_resident_pct = round((sz_v / sz) * 100.0, 1)
                break
        mai_ui_model = self.resolve_mai_ui_model() if self.is_online() else ""
        return {
            "online": self.is_online(),
            "configured_model": self._primary_model,
            "effective_model": self.select_runtime_model(cfg),
            "fallback_model": self._fallback_model,
            "mai_ui_2b": {
                "installed": bool(mai_ui_model),
                "model": mai_ui_model or "ahmadwaqar/mai-ui:2b",
                "keep_alive": 0,
            },
            "configured_profile": self._profile_name,
            "effective_profile": eff_name,
            "adaptation_reason": reason,
            "auto_adapt": self._auto_adapt,
            "num_ctx": cfg["num_ctx"],
            "max_auto_ctx": cfg.get("max_auto_ctx", cfg["num_ctx"]),
            "is_inferring": self._is_inferring,
            "loaded_models": loaded,
            "aria_owned_models": sorted(self._aria_loaded_models),
            "gpu_resident_pct": gpu_resident_pct,
            "vram_headroom": {
                "available": bool(gpu.get("available")),
                "free_mb": int(gpu.get("vram_free_mb", 0) or 0),
                "total_mb": int(gpu.get("vram_total_mb", 0) or 0),
                "used_mb": int(gpu.get("vram_used_mb", 0) or 0),
            },
            "ollama_env": ollama_env,
            "kv_cache": {
                "flash_attention": ollama_env["effective"]["OLLAMA_FLASH_ATTENTION"] == "1",
                "kv_cache_type": ollama_env["effective"]["OLLAMA_KV_CACHE_TYPE"],
                "num_parallel": int(ollama_env["effective"]["OLLAMA_NUM_PARALLEL"]),
                "max_loaded_models": int(ollama_env["effective"]["OLLAMA_MAX_LOADED_MODELS"]),
                "no_cloud": ollama_env["effective"]["OLLAMA_NO_CLOUD"] == "1",
                "optimized": bool(ollama_env["kv_cache_optimized"]),
                "prefix_reuse_rate_pct": self._stats.get("prefix_reuse_rate_pct", 0.0),
                "idle_unload_seconds": int(self._effective_idle_limit(cfg)),
                "auto_gpu_yield": bool(db.get_pref("auto_gpu_yield", True)),
            },
            "stats": dict(self._stats),
        }

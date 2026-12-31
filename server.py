"""
ARIA — Local Loopback Server & Desktop API (v5.1)
Exposes REST + SSE endpoints for the native WebView2 desktop shell and local API.
Maintains authoritative conversation, task, artifact, and execution-state persistence.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from flask import Flask, Response, g, jsonify, make_response, redirect, request, send_file, send_from_directory
from flask_cors import CORS

sys.path.insert(0, str(Path(__file__).parent))

from config import (
    APP_DATA_DIR,
    APP_NAME,
    APP_VERSION,
    ARTIFACTS_DIR,
    BROWSER_PROFILE_DIR,
    CACHE_DIR,
    DEFAULT_MODEL,
    IS_FROZEN,
    LOGS_DIR,
    PERFORMANCE_PROFILES,
    PROJECT_DIR,
    SCREENSHOT_TEMP_DIR,
    SERVER_HOST,
    SERVER_PORT,
    TEMP_DIR,
    TEMP_MAX_AGE_HOURS,
    VOICE_MODELS_DIR,
    WEB_DIR,
)
from core.canvas_schema import get_public_component_registry
from core.hardware import hardware_monitor
from core.lifecycle import lifecycle_manager
from core.orchestrator import Orchestrator
from core.task_manager import ACTIVE_TASK_STATES, TERMINAL_TASK_STATES, TaskState, task_manager
from core.voice import voice_manager
from memory.database import db, derive_conversation_title
from memory.logger import logger
from models.inference_manager import InferenceManager
from models.ollama_client import OllamaClient
from safety.security import SecurityEngine
from tools.browser_control import BrowserControlTool
from tools.code_runner import CodeRunnerTool
from tools.content_generator import ContentGeneratorTool
from tools.desktop_automation import DesktopAutomationTool
from tools.file_manager import FileManagerTool
from tools.office_suite import OfficeSuiteTool
from tools.registry import ToolRegistry
from tools.system_info import SystemInfoTool
from tools.visualizer import VisualizationTool

app = Flask(__name__, static_folder=str(WEB_DIR))
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
_LOOPBACK_ORIGIN_RE = re.compile(r"^http://(127\.0\.0\.1|localhost)(:\d{1,5})?$")
CORS(app, resources={r"/api/*": {"origins": [_LOOPBACK_ORIGIN_RE]}})
try:
    from safety.companion_auth import companion_auth as _init_companion_auth
    app.secret_key = _init_companion_auth.get_signing_key(db)
except Exception:
    app.secret_key = secrets.token_hex(32)


# ── Shared Request Validation, Security & Server Helpers ─────────────────────

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOOPBACK_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$", re.IGNORECASE)
_LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_MAX_VOICE_UPLOAD_BYTES = 25 * 1024 * 1024
_ALLOWED_TEMPLATE_EXTS = frozenset({".pptx", ".docx", ".pdf"})
_ALLOWED_PREF_KEYS = frozenset({
    "provider",
    "model",
    "fallback_model",
    "vision_model",
    "performance_profile",
    "auto_adapt_profile",
    "theme",
    "autonomy_level",
    "safe_mode",
    "sandbox_enabled",
    "max_retries",
    "dynamic_replan",
    "voice_enabled",
    "voice_tts_enabled",
    "voice_wake_word",
    "voice_rate",
    "voice_language",
    "voice_whisper_model",
    "voice_mic_device",
    "remote_access_enabled",
    "companion_same_network",
    "companion_mode",
    "remote_screen_peek_enabled",
    "global_shortcut",
    "global_hotkey_enabled",
    "global_hotkey",
    "mcp_enabled",
    "onboarding_completed",
    "active_conversation_id",
    "active_project_id",
    "motion_mode",
    "focus_mode",
    "installed_packs",
    "auto_start_dependencies",
    "stop_owned_dependencies_on_exit",
    "keep_ollama_running",
    "stop_ollama_on_exit",
    "everything_enabled",
    "manage_everything_lifecycle",
    "start_everything_with_aria",
    "manage_optional_services",
    "auto_reclaim_idle_resources",
    "idle_unload_seconds",
    "auto_gpu_yield",
    "browser_cdp_enabled",
    "browser_cdp_url",
    "control_mode",
    "in_app_control_hud",
    "desktop_hud_enabled",
    "web_search_enabled",
    "web_search_images",
})


def _json_body() -> dict[str, Any]:
    raw = request.get_json(silent=True)
    return raw if isinstance(raw, dict) else {}


def _safe_int(
    val: Any,
    *,
    default: int = 0,
    min_val: int | None = None,
    max_val: int | None = None,
    field: str = "value",
) -> tuple[int, str | None]:
    if val is None or (isinstance(val, str) and not val.strip()):
        return default, None
    if isinstance(val, bool):
        return default, f"{field} must be an integer."
    try:
        if isinstance(val, float):
            if not math.isfinite(val) or not val.is_integer():
                return default, f"{field} must be an integer."
            num = int(val)
        elif isinstance(val, str):
            s = val.strip()
            num = int(s)
        else:
            num = int(val)
    except (TypeError, ValueError, OverflowError):
        return default, f"{field} must be a valid integer."
    if min_val is not None and num < min_val:
        return default, f"{field} must be >= {min_val}."
    if max_val is not None and num > max_val:
        return default, f"{field} must be <= {max_val}."
    return num, None


def _safe_float(
    val: Any,
    *,
    default: float = 0.0,
    min_val: float | None = None,
    max_val: float | None = None,
    field: str = "value",
) -> tuple[float, str | None]:
    if val is None or (isinstance(val, str) and not val.strip()):
        return default, None
    if isinstance(val, bool):
        return default, f"{field} must be a number."
    try:
        num = float(val)
    except (TypeError, ValueError, OverflowError):
        return default, f"{field} must be a valid number."
    if not math.isfinite(num):
        return default, f"{field} must be a finite number."
    if min_val is not None and num < min_val:
        return default, f"{field} must be >= {min_val}."
    if max_val is not None and num > max_val:
        return default, f"{field} must be <= {max_val}."
    return num, None


def _is_windows_reserved_name(name: str) -> bool:
    base = Path(str(name or "").strip()).name
    stem = base.split(".", 1)[0].strip().upper()
    return stem in _WINDOWS_RESERVED_NAMES


def _get_artifact_by_id(artifact_id: str) -> dict[str, Any] | None:
    fn = getattr(db, "get_artifact_by_id", None)
    if callable(fn):
        return fn(artifact_id)
    items = db.list_artifacts(limit=1000)
    return next((a for a in items if a.get("id") == artifact_id), None)


def _is_valid_loopback_host(req: Any) -> bool:
    try:
        from safety import companion_auth as _ca_mod
        fn = getattr(_ca_mod, "is_valid_loopback_host", None)
        if callable(fn):
            return bool(fn(req))
    except Exception:
        pass
    host = str(getattr(req, "host", "") or "").strip()
    if not host:
        return False
    m = _LOOPBACK_HOST_RE.match(host)
    if not m:
        return False
    port_s = m.group(1)
    if port_s is not None:
        try:
            p = int(port_s)
        except ValueError:
            return False
        if not (1 <= p <= 65535):
            return False
    return True


def _is_same_origin_request(req: Any, *, is_loopback: bool) -> bool:
    hdrs = getattr(req, "headers", None) or {}
    origin = str(hdrs.get("Origin") or "").strip()
    if not origin:
        return True
    try:
        from safety import companion_auth as _ca_mod
        fn = getattr(_ca_mod, "is_same_origin_request", None)
        if callable(fn):
            return bool(fn(req))
    except Exception:
        pass
    if origin.lower() == "null":
        return False
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
        return False
    orig_host = (parsed.hostname or "").lower()
    if not orig_host:
        return False
    try:
        orig_port = parsed.port
    except ValueError:
        return False
    if orig_port is not None and not (1 <= orig_port <= 65535):
        return False
    if is_loopback:
        return parsed.scheme == "http" and orig_host in _LOOPBACK_HOSTNAMES
    allowed_hosts = {str(getattr(req, "host", "") or "").strip().lower()}
    xfh = str(hdrs.get("X-Forwarded-Host") or "").split(",")[0].strip().lower()
    if xfh:
        allowed_hosts.add(xfh)
    return parsed.netloc.lower() in allowed_hosts


def _clean_stale_temp_files() -> int:
    """Delete unreferenced application-owned temporary files older than TEMP_MAX_AGE_HOURS."""
    removed = 0
    cutoff = time.time() - (TEMP_MAX_AGE_HOURS * 3600)
    try:
        protected_paths = db.get_referenced_attachment_paths()
    except Exception as prot_exc:
        logger.debug(f"Could not load protected attachment paths for cleanup: {prot_exc}", "SERVER")
        protected_paths = set()
    for root in (TEMP_DIR, SCREENSHOT_TEMP_DIR):
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    resolved_str = str(p.resolve()).lower()
                    if resolved_str in protected_paths:
                        continue
                    if p.stat().st_mtime < cutoff:
                        p.unlink(missing_ok=True)
                        removed += 1
                except OSError:
                    pass
    try:
        from core.web_research import prune_web_images_cache
        removed += prune_web_images_cache()
    except Exception:
        pass
    return removed


class AriaBackend:
    """Central runtime coordinating inference, tools, security, voice, tasks, and storage."""

    def __init__(self) -> None:
        _clean_stale_temp_files()
        try:
            from safety.secrets import register_secrets_from_db
            from safety.rollback import prune_rollback_storage
            register_secrets_from_db(db)
            prune_rollback_storage()
        except Exception:
            pass
        reconciled = db.reconcile_interrupted_tasks()
        if reconciled:
            logger.info(f"Reconciled {reconciled} interrupted task(s) from prior session.", "SYSTEM")

        self.security = SecurityEngine()
        self.inference = InferenceManager()

        self.tools = ToolRegistry()
        self.tools.register("file_manager", FileManagerTool(self.security.sandbox))
        self.tools.register("office_suite", OfficeSuiteTool(self.security.sandbox))
        self.tools.register("content_generator", ContentGeneratorTool(self.inference))
        self.tools.register("code_runner", CodeRunnerTool(self.security.sandbox))
        self._pending_permissions: dict[str, dict[str, Any]] = {}
        self._perm_lock = threading.Lock()
        self._queued_job_extras: dict[str, dict[str, Any]] = {}
        self._queue_extras_lock = threading.Lock()
        bc_tool = BrowserControlTool(self.security.sandbox, inference_manager=self.inference)
        def _on_browser_overlay_push(payload: dict[str, Any]) -> None:
            etype = str(payload.get("type") or "")
            if etype == "permission":
                rid = str(payload.get("id") or "")
                with self._perm_lock:
                    p = self._pending_permissions.get(rid)
                    if p is not None and not p["event"].is_set():
                        p["approved"] = bool(payload.get("approved", False))
                        p["event"].set()
            elif etype == "control":
                act = str(payload.get("action") or "").lower().strip()
                if act == "stop":
                    threading.Thread(target=self.emergency_stop, kwargs={"wait_timeout": 0.5}, daemon=True).start()
                elif act == "pause":
                    try:
                        t_act = task_manager.get_active_task()
                        if t_act and hasattr(self.orchestrator, "pause"):
                            self.orchestrator.pause(t_act.task_id)
                        elif hasattr(self.orchestrator, "enable_takeover"):
                            self.orchestrator.enable_takeover(t_act.task_id if t_act else None)
                    except Exception:
                        pass
        bc_tool.set_overlay_callback(_on_browser_overlay_push)
        self.tools.register("browser_control", bc_tool)
        self.tools.register("desktop_automation", DesktopAutomationTool(self.inference))
        self.tools.register("system_info", SystemInfoTool())
        self.tools.register("visualizer", VisualizationTool())

        self.orchestrator = Orchestrator(self.tools, self.inference, self.security)
        self._companion_subs: list[queue.Queue[dict[str, Any]]] = []
        self._companion_lock = threading.Lock()
        self.orchestrator.set_permission_callback(self._ask_permission_web)

        self.is_executing = False
        self._current_task_id: str | None = None
        self._active_worker: threading.Thread | None = None
        self._exec_lock = threading.Lock()
        self._task_origins: dict[str, dict[str, str]] = {}
        self._hotkey_focus_cb: Any = None

        from core.ambient_hotkey import GlobalHotkeyManager
        from core.scheduler import RoutineScheduler
        from core.task_queue import BackgroundTaskQueue, send_windows_desktop_notification
        from tools.mcp_client import MCPAdapterManager

        self.mcp_mgr = MCPAdapterManager()
        self.hotkey_mgr = GlobalHotkeyManager(on_trigger=self._on_global_hotkey)
        self.task_queue = BackgroundTaskQueue(
            runner_fn=self._execute_queued_job,
            notify_fn=self._on_queue_or_schedule_notify,
        )
        self.scheduler = RoutineScheduler(
            db_obj=db,
            security_engine=self.security,
            tools_registry=self.tools,
            approval_cb=self._ask_permission_web,
        )

        try:
            prefs = db.get_all_prefs()
            lifecycle_manager.configure_from_prefs(prefs)
        except Exception:
            prefs = {}

        lifecycle_manager.register_shutdown_hook(
            "backend_emergency_stop",
            lambda: self.emergency_stop(wait_timeout=1.0),
            priority=10,
            idle_reclaim=False,
        )

        self._ensure_ollama_running()
        self._reconcile_model_selection()

        try:
            prefs = prefs or db.get_all_prefs()
            if prefs.get("mcp_enabled", False):
                self.mcp_mgr.sync_with_registry(db, self.tools, mcp_enabled=True)
            if prefs.get("global_hotkey_enabled", False):
                self.hotkey_mgr.apply_config(True, str(prefs.get("global_hotkey", "Alt+Space")))
            if (
                prefs.get("start_everything_with_aria", False)
                and prefs.get("everything_enabled", True)
                and prefs.get("manage_everything_lifecycle", True)
            ):
                fm = self.tools.get_tool("file_manager")
                if fm and hasattr(fm, "ensure_everything_ready"):
                    threading.Thread(
                        target=lambda: fm.ensure_everything_ready(wait_timeout_s=2.0),
                        daemon=True,
                        name="ARIA-Everything-Warmup",
                    ).start()
            self.task_queue.start()
            self.scheduler.start()
        except Exception:
            pass

    def set_hotkey_focus_callback(self, cb: Any) -> None:
        self._hotkey_focus_cb = cb

    def _on_global_hotkey(self) -> None:
        self.publish_companion_event("quick_command_trigger", {})
        if self._hotkey_focus_cb:
            try:
                self._hotkey_focus_cb()
            except Exception:
                pass

    def _on_queue_or_schedule_notify(self, title: str, msg: str, payload: dict[str, Any]) -> None:
        from core.task_queue import send_windows_desktop_notification
        send_windows_desktop_notification(title, msg)
        self.publish_companion_event("task_completed", {"title": title, "message": msg, **payload})

    def _execute_queued_job(self, job: dict[str, Any]) -> dict[str, Any]:
        # Wait briefly if user foreground execution is active so single-model VRAM stays respected.
        # Re-check self.is_executing under self._exec_lock to eliminate check-then-act races.
        while True:
            if lifecycle_manager.is_shutting_down or self.task_queue._stop.is_set():
                return {"success": False, "summary": "", "error": "Cancelled during shutdown."}
            with self._exec_lock:
                if lifecycle_manager.is_shutting_down or self.task_queue._stop.is_set():
                    return {"success": False, "summary": "", "error": "Cancelled during shutdown."}
                if not self.is_executing:
                    self.is_executing = True
                    break
            time.sleep(0.25)

        qid = str(job.get("id") or "")
        with self._queue_extras_lock:
            extras = self._queued_job_extras.pop(qid, {}) if qid else {}
        persisted_payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}

        command = str(job.get("command") or "")
        conv_id = str(job.get("conversation_id") or "").strip()
        project_id = str(job.get("project_id") or "").strip()
        requested_mode = str(job.get("response_mode") or "auto").strip().lower()
        raw_atts = extras.get("attachments") if isinstance(extras.get("attachments"), list) else persisted_payload.get("attachments")
        attachments = raw_atts if isinstance(raw_atts, list) else []
        raw_vids = extras.get("vault_doc_ids") if isinstance(extras.get("vault_doc_ids"), list) else persisted_payload.get("vault_doc_ids")
        vault_doc_ids = raw_vids if isinstance(raw_vids, list) else []
        include_project_context = bool(extras.get("include_project_context", persisted_payload.get("include_project_context", False)))
        q_web_enabled = bool(extras.get("web_search_enabled", persisted_payload.get("web_search_enabled", db.get_pref("web_search_enabled", False))))
        q_web_images = bool(db.get_pref("web_search_images", True))
        origin_info = persisted_payload.get("origin_info") if isinstance(persisted_payload.get("origin_info"), dict) else None

        task = None
        user_msg_id: int | None = None
        active_model = ""
        eff_profile = "balanced"
        try:
            conv = db.get_conversation(conv_id) if conv_id else None
            if not conv:
                conv = db.create_conversation(
                    title=derive_conversation_title(command),
                    conv_id=conv_id or None,
                    project_id=project_id or str(db.get_pref("active_project_id", "") or ""),
                )
                conv_id = conv["id"]
            eff_proj_id = (conv or {}).get("project_id") or project_id or str(db.get_pref("active_project_id", "") or "")
            assembled_extra_ctx = _assemble_extra_context(
                command=command,
                eff_proj_id=eff_proj_id,
                include_project_context=include_project_context,
                vault_doc_ids=vault_doc_ids,
            )
            _, active_model = self.inference.get_preferred_info()
            eff_profile, _, _ = self.inference.get_profile_config()
            task = task_manager.create_task(
                command,
                model_used=active_model,
                conversation_id=conv_id,
                profile=eff_profile,
                attachments=attachments,
            )
            task.started_at = time.time()
            with self._exec_lock:
                self._current_task_id = task.task_id
                self._active_worker = threading.current_thread()
                if origin_info:
                    self._task_origins[task.task_id] = {
                        "origin": str(origin_info.get("origin") or "laptop"),
                        "device_id": str(origin_info.get("device_id") or ""),
                    }

            user_msg_id = db.add_message(
                "user",
                command,
                conversation_id=conv_id,
                task_id=task.task_id,
                attachments=attachments,
                metadata={"queued": True, "queue_id": qid, "response_mode": requested_mode, "project_id": eff_proj_id},
            )
            db.save_task_record(
                task_id=task.task_id,
                conversation_id=conv_id,
                command=command,
                status=TaskState.EXECUTING,
                current_operation="Running queued task...",
                profile=eff_profile,
                model=active_model,
            )
            db.update_conversation(conv_id, status=TaskState.EXECUTING, active_task_id=task.task_id)

            def _on_queued_event(evt: dict[str, Any]) -> None:
                if task is None:
                    return
                etype = evt.get("type", "update")
                cur_op = str(evt.get("message") or "") if etype == "task_stage" else None
                new_state = TaskState.CANCELLED if etype == "task_cancelled" else None
                if task.cancel_event.is_set() and new_state != TaskState.CANCELLED:
                    task.emit_event(etype, evt)
                    return
                task.emit_event(etype, evt, new_state=new_state, current_operation=cur_op)

            res = self.orchestrator.execute_command(
                command,
                task_id=task.task_id,
                conversation_id=conv_id,
                current_message_id=user_msg_id,
                attachments=attachments,
                event_callback=_on_queued_event,
                cancel_event=task.cancel_event,
                pause_event=task.pause_event,
                requested_mode=requested_mode,
                extra_context=assembled_extra_ctx,
                browser_headless=True,
                web_search_enabled=q_web_enabled,
                web_search_images=q_web_images,
            )
            final_text = str(res.final_output or res.summary or "")
            final_state = (
                TaskState.CANCELLED
                if (res.cancelled or task.cancel_event.is_set())
                else (TaskState.COMPLETED if res.success else (TaskState.PARTIALLY_COMPLETED if res.partial_success else TaskState.FAILED))
            )
            task.final_output = final_text
            task.completed_at = time.time()
            db.add_message(
                "assistant",
                final_text or ("Task completed." if res.success else (res.error or "Task failed.")),
                conversation_id=conv_id,
                task_id=task.task_id,
                metadata={
                    "success": final_state == TaskState.COMPLETED,
                    "cancelled": final_state == TaskState.CANCELLED,
                    "error": res.error,
                    "artifacts": list(res.artifacts or []),
                    "components": list(res.components or []),
                    "web_sources": list(getattr(res, "web_sources", []) or []),
                    "web_search_status": dict(getattr(res, "web_search_status", {}) or {}),
                    "verification": dict(res.verification or {}),
                    "queued": True,
                },
            )
            db.save_task_record(
                task_id=task.task_id,
                conversation_id=conv_id,
                command=command,
                status=final_state,
                current_operation=final_state.title(),
                profile=eff_profile,
                model=active_model,
                summary=str(res.summary or ""),
                final_output=final_text,
                error=str(res.error or ""),
                verification=dict(res.verification or {}),
                timings=dict(res.timings or {}),
                duration_ms=res.total_duration_ms,
                completed_at=task.completed_at,
            )
            db.update_conversation(conv_id, status=final_state, active_task_id="")
            task.emit_event(
                "complete",
                {"success": final_state == TaskState.COMPLETED, "cancelled": final_state == TaskState.CANCELLED, "final_output": final_text, "error": res.error},
                new_state=final_state,
                current_operation=final_state.title(),
            )
            return {"success": final_state == TaskState.COMPLETED, "summary": res.summary or final_text, "error": res.error}
        except Exception as e:
            if task is not None:
                try:
                    task.error = str(e)
                    task.completed_at = time.time()
                    db.save_task_record(
                        task_id=task.task_id,
                        conversation_id=conv_id,
                        command=command,
                        status=TaskState.FAILED,
                        current_operation="Failed",
                        profile=eff_profile,
                        model=active_model,
                        error=str(e),
                        completed_at=task.completed_at,
                    )
                    if conv_id:
                        db.update_conversation(conv_id, status=TaskState.FAILED, active_task_id="")
                    task.emit_event("complete", {"success": False, "error": str(e)}, new_state=TaskState.FAILED, current_operation="Failed")
                except Exception as inner_exc:
                    logger.debug(f"Queued task failure persistence warning for '{qid}': {inner_exc}", "SERVER")
            return {"success": False, "summary": "", "error": str(e)}
        finally:
            with self._exec_lock:
                if task is not None:
                    self._task_origins.pop(task.task_id, None)
                self.is_executing = False
                self._current_task_id = ""
                if self._active_worker is threading.current_thread():
                    self._active_worker = None

    def _ensure_ollama_running(self, *, start_if_needed: bool = False) -> None:
        """
        Feature-aware Ollama bootstrap:
        - At ARIA launch (`start_if_needed=False`): detect & register an already-running external
          Ollama server without eagerly spawning heavyweight model runtime Processes.
        - On first inference/model request (`start_if_needed=True`): coordinate demand startup.
        """
        if start_if_needed:
            res = self.inference.ensure_ollama_running()
            if res.get("ready"):
                logger.info(
                    "Local Ollama service ready ("
                    + ("ARIA-managed" if res.get("owned") else "reused existing external instance")
                    + ").",
                    "SYSTEM",
                )
            elif res.get("error"):
                logger.warning(f"Could not start Ollama automatically: {res['error']}", "SYSTEM")
            return

        det = self.inference._detect_ollama_status()
        if det.get("ready"):
            logger.info("Detected and attached to already-running Ollama service (external).", "SYSTEM")

    def _reconcile_model_selection(self) -> None:
        if not self.inference.is_online(force_refresh=False):
            return
        installed = self.inference.get_installed_model_names(force_refresh=True)
        _, current = self.inference.get_preferred_info()
        if installed and current not in installed:
            if DEFAULT_MODEL in installed:
                self.inference.set_preferred("ollama", DEFAULT_MODEL)
            else:
                preferred = next((m for m in installed if "qwen3.5:4b" in m), None) or next(
                    (m for m in installed if "qwen3.5" in m), installed[0]
                )
                self.inference.set_preferred("ollama", preferred)

    def publish_companion_event(self, evt_type: str, data: dict[str, Any] | None = None) -> None:
        """Broadcast compact real-time state/approval notifications to subscribed paired companion SSE clients."""
        payload = {"type": evt_type, "timestamp": round(time.time(), 2), **(data or {})}
        with self._companion_lock:
            subs = list(self._companion_subs)
        for q in subs:
            try:
                q.put_nowait(payload)
            except Exception:
                pass

    def subscribe_companion(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=64)
        with self._companion_lock:
            self._companion_subs.append(q)
        return q

    def unsubscribe_companion(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._companion_lock:
            if q in self._companion_subs:
                self._companion_subs.remove(q)

    def _ask_permission_web(self, title: str, message: str, risk_level: str = "high") -> bool:
        req_id = uuid.uuid4().hex[:8]
        ev = threading.Event()
        task = task_manager.get_active_task()
        now_ts = time.time()
        has_remote_companion = bool(db.get_pref("remote_access_enabled", False)) and any(
            (now_ts - float(d.get("last_seen_at") or d.get("created_at") or 0.0)) <= 300.0
            for d in db.list_paired_devices(include_revoked=False)
        )
        if task is None and not self._companion_subs and not has_remote_companion:
            logger.warning(f"Approval required ('{title}') without active UI/companion session; failing closed.", "SECURITY")
            return False
        with self._exec_lock:
            origin_info = dict(self._task_origins.get(task.task_id) or {}) if task else {}
        perm_payload = {
            "id": req_id,
            "title": title,
            "message": message,
            "risk_level": risk_level,
            "task_id": task.task_id if task else "",
            "origin": str(origin_info.get("origin") or "laptop"),
            "origin_device_id": str(origin_info.get("device_id") or ""),
            "created_at": time.time(),
        }
        with self._perm_lock:
            self._pending_permissions[req_id] = {
                **perm_payload,
                "event": ev,
                "approved": False,
            }
        in_app_hud = bool(db.get_pref("in_app_control_hud", True))
        desktop_hud_on = bool(db.get_pref("desktop_hud_enabled", True))
        bc_tool = self.tools.get_tool("browser_control") if hasattr(self.tools, "get_tool") else None
        da_tool = self.tools.get_tool("desktop_automation") if hasattr(self.tools, "get_tool") else None
        browser_hud_shown = False
        desktop_hud_shown = False
        is_browser_req = "browser_control" in str(title or "").lower() or bool(
            bc_tool is not None and hasattr(bc_tool, "has_active_page") and bc_tool.has_active_page()
            and "desktop_automation" not in str(title or "").lower()
        )
        if in_app_hud and is_browser_req and bc_tool is not None and hasattr(bc_tool, "show_in_page_permission"):
            try:
                browser_hud_shown = bool(bc_tool.show_in_page_permission(req_id, title, message, risk_level))
            except Exception:
                browser_hud_shown = False
        if desktop_hud_on and not browser_hud_shown:
            try:
                from tools.desktop_hud import desktop_hud
                def _on_hud_resolve(ok_flag: bool) -> None:
                    with self._perm_lock:
                        p = self._pending_permissions.get(req_id)
                        if p is not None and not p["event"].is_set():
                            p["approved"] = bool(ok_flag)
                            p["event"].set()
                t_rect = getattr(da_tool, "_last_window_rect", None) if da_tool is not None else None
                desktop_hud_shown = bool(desktop_hud.show_permission(req_id, title, message, risk_level, _on_hud_resolve, target_rect=t_rect))
            except Exception:
                desktop_hud_shown = False

        if browser_hud_shown and bc_tool is not None and hasattr(bc_tool, "poll_in_page_permission"):
            def _watch_browser_perm() -> None:
                while not ev.is_set():
                    try:
                        res_p = bc_tool.poll_in_page_permission(req_id)
                        if isinstance(res_p, dict) and res_p.get("resolved"):
                            if res_p.get("control") == "stop":
                                self.emergency_stop(wait_timeout=0.5)
                                return
                            with self._perm_lock:
                                p = self._pending_permissions.get(req_id)
                                if p is not None and not p["event"].is_set():
                                    p["approved"] = bool(res_p.get("approved", False))
                                    p["event"].set()
                            return
                    except Exception:
                        return
                    ev.wait(timeout=0.22)
            threading.Thread(target=_watch_browser_perm, name=f"aria-perm-{req_id}", daemon=True).start()

        self.publish_companion_event("permission_request", {**perm_payload, "in_app_popup": browser_hud_shown or desktop_hud_shown})
        if task:
            task.emit_event(
                "permission_request",
                {"id": req_id, "title": title, "message": message, "risk_level": risk_level, "in_app_popup": browser_hud_shown or desktop_hud_shown},
                new_state=TaskState.AWAITING_APPROVAL,
                current_operation=f"Waiting for approval: {title}",
            )
            db.save_task_record(
                task_id=task.task_id,
                command=task.command,
                status=TaskState.AWAITING_APPROVAL,
                current_operation=f"Waiting for approval: {title}",
                conversation_id=task.conversation_id,
            )
        ev.wait(timeout=120)
        if browser_hud_shown and bc_tool is not None and hasattr(bc_tool, "dismiss_in_page_permission"):
            try:
                bc_tool.dismiss_in_page_permission(req_id)
            except Exception:
                pass
        if desktop_hud_shown:
            try:
                from tools.desktop_hud import desktop_hud
                desktop_hud.dismiss_permission(req_id)
            except Exception:
                pass
        with self._perm_lock:
            perm = self._pending_permissions.pop(req_id, {})
        approved = bool(perm.get("approved", False))
        self.publish_companion_event("permission_resolved", {"id": req_id, "approved": approved})
        if task and task.state == TaskState.AWAITING_APPROVAL:
            task.emit_event(
                "permission_resolved",
                {"id": req_id, "approved": approved},
                new_state=TaskState.EXECUTING,
                current_operation="Continuing execution...",
            )
        return approved

    def emergency_stop(self, wait_timeout: float = 1.2) -> bool:
        task = task_manager.get_active_task()
        tid = task.task_id if task else None
        self.orchestrator.cancel(tid)
        with self._perm_lock:
            pending_snapshot = list(self._pending_permissions.values())
            self._pending_permissions.clear()
        for req in pending_snapshot:
            req["approved"] = False
            req["event"].set()
        cancelled = task_manager.cancel_active_task("Stopped by user.")
        self.publish_companion_event("emergency_stop", {"task_id": tid or "", "cancelled": bool(cancelled)})
        if task:
            db.save_task_record(
                task_id=task.task_id,
                command=task.command,
                status=TaskState.CANCELLED,
                current_operation="Stopped",
                error="Stopped by user.",
                completed_at=time.time(),
                conversation_id=task.conversation_id,
            )
            if task.conversation_id:
                db.update_conversation(task.conversation_id, status=TaskState.CANCELLED, active_task_id="")
        with self._exec_lock:
            worker = self._active_worker
        if worker and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=wait_timeout)
        if not (worker and worker.is_alive()):
            with self._exec_lock:
                self.is_executing = False
                self._current_task_id = ""
                if self._active_worker is worker:
                    self._active_worker = None
        try:
            browser = self.tools.get_tool("browser_control")
            if browser and getattr(browser, "has_active_page", None) and browser.has_active_page():
                browser.execute({"action": "close"})
        except Exception:
            pass
        return cancelled

    def shutdown(self, reason: str = "backend_shutdown") -> dict[str, Any]:
        lifecycle_manager.begin_shutdown(reason)
        self.emergency_stop(wait_timeout=1.5)
        try:
            from tools.desktop_hud import desktop_hud
            desktop_hud.shutdown()
        except Exception:
            pass
        return lifecycle_manager.shutdown_all(reason=reason, timeout_s=8.0)


def _assemble_extra_context(
    *,
    command: str,
    eff_proj_id: str,
    include_project_context: bool,
    vault_doc_ids: list[str],
) -> str:
    extra_ctx_parts: list[str] = []
    if include_project_context and eff_proj_id:
        proj = db.get_project(eff_proj_id)
        if proj:
            p_lines = [f"Project: {proj.get('name', '')}"]
            if proj.get("description"):
                p_lines.append(f"Goal: {proj['description']}")
            if proj.get("context_note"):
                p_lines.append(f"Workspace Note:\n{proj['context_note']}")
            if proj.get("folder_path"):
                p_lines.append(f"Linked Folder: {proj['folder_path']}")
            extra_ctx_parts.append("\n".join(p_lines))
        try:
            from core.workspace_rag import retrieve_workspace_passages
            ws_rag = retrieve_workspace_passages(command, db, project_id=eff_proj_id, top_k=4)
            if ws_rag.get("context_block"):
                extra_ctx_parts.append(ws_rag["context_block"])
        except Exception:
            pass

    if vault_doc_ids:
        for vr in db.get_vault_docs_by_ids(vault_doc_ids[:5]):
            extra_ctx_parts.append(
                f"[Vault Citation: {vr['file_name']} (p.{vr['page_num']}) | {vr['file_path']}]\n"
                f"{str(vr['content'] or '')[:1400]}"
            )
    return "\n\n".join(extra_ctx_parts)


backend = AriaBackend()


# ── Loopback & Paired Companion Zero-Exposure Auth Guard ─────────────────────

_PUBLIC_COMPANION_SHELL_PATHS = frozenset({
    "/",
    "/index.html",
    "/pair",
    "/style.css",
    "/atelier.css",
    "/app.js",
    "/atelier.js",
    "/manifest.webmanifest",
    "/sw.js",
    "/aria_logo.svg",
    "/aria_icon.ico",
    "/favicon.ico",
    "/api/companion/pair/exchange",
    "/api/companion/session",
})

_SERVER_CTRL: dict[str, Any] = {"get_host": None, "rebind": None, "shutdown": None, "port": SERVER_PORT}


def register_server_controller(get_host_fn: Any, rebind_fn: Any, port: int = SERVER_PORT, shutdown_fn: Any = None) -> None:
    _SERVER_CTRL["get_host"] = get_host_fn
    _SERVER_CTRL["rebind"] = rebind_fn
    _SERVER_CTRL["shutdown"] = shutdown_fn
    _SERVER_CTRL["port"] = int(port or SERVER_PORT)


def resolve_desired_bind_host(prefs: dict[str, Any] | None = None) -> str:
    """
    Bind 127.0.0.1 by default (safe local-only or Tailscale Serve reverse-proxy mode).
    Bind 0.0.0.0 ONLY when remote companion AND Same-Network Access (Phone Hotspot / Home Wi-Fi) are enabled.
    """
    p = prefs if prefs is not None else db.get_all_prefs()
    if not bool(p.get("remote_access_enabled", False)):
        return SERVER_HOST
    if bool(p.get("companion_same_network", True)):
        return "0.0.0.0"
    return SERVER_HOST


def _sync_server_listener_binding() -> None:
    rebind = _SERVER_CTRL.get("rebind")
    get_host = _SERVER_CTRL.get("get_host")
    if not callable(rebind):
        return
    desired = resolve_desired_bind_host()
    current = get_host() if callable(get_host) else SERVER_HOST
    if desired != current:
        def _delayed_rebind() -> None:
            time.sleep(0.06)
            try:
                rebind(desired)
            except Exception as exc:
                logger.warning(f"Companion listener rebind failed ({desired}): {exc}", "SERVER")
        threading.Thread(target=_delayed_rebind, daemon=True, name="ARIA-Rebind").start()


def _set_persistent_companion_cookie(resp: Any, cookie_val: str, req: Any) -> Any:
    from safety.companion_auth import SESSION_COOKIE_NAME, SESSION_MAX_AGE_SECONDS, is_https_request

    if not cookie_val:
        return resp
    resp.set_cookie(
        SESSION_COOKIE_NAME,
        cookie_val,
        max_age=SESSION_MAX_AGE_SECONDS,
        path="/",
        httponly=True,
        samesite="Lax",
        secure=is_https_request(req),
    )
    return resp


def _clear_companion_cookie(resp: Any, req: Any) -> Any:
    from safety.companion_auth import SESSION_COOKIE_NAME, is_https_request

    resp.set_cookie(
        SESSION_COOKIE_NAME,
        "",
        max_age=0,
        expires=0,
        path="/",
        httponly=True,
        samesite="Lax",
        secure=is_https_request(req),
    )
    return resp


def _is_remote_blocked_path(p: str, method: str) -> bool:
    if (
        p.startswith("/api/companion/pair/create")
        or p.startswith("/api/companion/devices")
        or p.startswith("/api/mcp/")
        or p.startswith("/api/voice/record/")
        or p.startswith("/api/packs/")
        or p == "/api/undo"
        or p.startswith("/api/undo/")
        or p in (
            "/api/system/shutdown",
            "/api/system/reclaim",
            "/api/code/run",
            "/api/code/save",
            "/api/storage/cleanup",
            "/api/artifacts/open",
            "/api/artifacts/reveal",
            "/api/artifacts/read_text",
            "/api/artifacts/save_text",
            "/api/local_image",
            "/api/workspace/export",
            "/api/studio/revise_selection",
            "/api/voice/speak",
            "/api/models/pull",
            "/api/models/delete",
            "/api/models/unload",
            "/api/memory/clear",
            "/api/logs",
            "/api/stream_logs",
        )
        or (p.startswith("/api/memory/") and method == "DELETE")
        or (p == "/api/settings" and method != "GET")
        or ((p == "/api/templates" or p.startswith("/api/templates/")) and method in ("POST", "DELETE"))
        or (p.startswith("/api/vault/") and method in ("POST", "DELETE"))
        or ((p == "/api/schedules" or p.startswith("/api/schedules/")) and method in ("POST", "PATCH", "DELETE"))
    ):
        return True
    return False


@app.before_request
def enforce_access_policy():
    from safety.companion_auth import companion_auth, is_direct_loopback_request

    g.companion_auth = None
    g.companion_logout = False
    is_state_change = request.method in _STATE_CHANGING_METHODS
    if is_direct_loopback_request(request):
        if not _is_valid_loopback_host(request):
            return jsonify({"error": "Rejected untrusted Host header (DNS-rebinding protection)."}), 403
        if is_state_change and not _is_same_origin_request(request, is_loopback=True):
            return jsonify({"error": "Cross-origin state-changing request rejected."}), 403
        return None

    # Allow ONLY static PWA shell, one-scan /pair landing, session probe, and pairing exchange
    p = request.path or "/"
    if p in _PUBLIC_COMPANION_SHELL_PATHS or p.startswith(("/icons/", "/vendor/", "/canvas/")):
        if is_state_change and not _is_same_origin_request(request, is_loopback=False):
            return jsonify({"error": "Cross-origin state-changing request rejected."}), 403
        return None

    # Pairing management & privileged host administration remain strict local-laptop-only operations!
    if _is_remote_blocked_path(p, request.method):
        return jsonify({"error": "Privileged host control requires direct local laptop access."}), 403

    ok, info, status_code = companion_auth.authorize_remote_request(request, db)
    if not ok:
        return jsonify(info), status_code
    if is_state_change and not _is_same_origin_request(request, is_loopback=False):
        return jsonify({"error": "Cross-origin state-changing request rejected."}), 403
    g.companion_auth = info
    return None


@app.after_request
def refresh_persistent_companion_session(resp: Any):
    """Rolling cookie lifetime refresh on active paired sessions so phones never silently expire."""
    try:
        if getattr(g, "companion_logout", False):
            return resp
        info = getattr(g, "companion_auth", None)
        if info and info.get("signed_cookie") and request.path in ("/api/status", "/api/companion/session", "/api/conversations"):
            _set_persistent_companion_cookie(resp, str(info["signed_cookie"]), request)
    except Exception:
        pass
    return resp


# ── Static UI & One-Scan Mobile Pairing Routes ────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(str(WEB_DIR), "index.html")


@app.route("/pair", methods=["GET", "HEAD"])
def pair_landing_redeem():
    """
    One-scan mobile camera landing route (`<base>/pair?code=XXXX`):
    Redeems the single-use code, sets the persistent signed HttpOnly cookie, and redirects
    cleanly into the logged-in mobile Atelier chat with zero manual code re-entry.
    """
    from safety.companion_auth import (
        companion_auth,
        get_effective_client_ip,
        is_direct_loopback_request,
    )

    purpose = (request.headers.get("Sec-Purpose") or request.headers.get("Purpose") or request.headers.get("X-Moz") or "").lower()
    if request.method == "HEAD" or "prefetch" in purpose or "preview" in purpose:
        resp_empty = make_response("", 204)
        resp_empty.headers["Referrer-Policy"] = "no-referrer"
        resp_empty.headers["Cache-Control"] = "no-store, max-age=0"
        resp_empty.headers["X-Robots-Tag"] = "noindex, nofollow"
        return resp_empty

    want_json = (
        "application/json" in str(request.headers.get("Accept") or "").lower()
        or str(request.args.get("format") or "").lower() == "json"
    )
    code = str(request.args.get("code") or request.args.get("pair_code") or "").strip()
    if is_direct_loopback_request(request):
        r_lb = make_response(jsonify({"success": True, "loopback": True}) if want_json else redirect("/"))
        r_lb.headers["Referrer-Policy"] = "no-referrer"
        r_lb.headers["Cache-Control"] = "no-store, max-age=0"
        r_lb.headers["X-Robots-Tag"] = "noindex, nofollow"
        return r_lb

    prefs = db.get_all_prefs()
    if not prefs.get("remote_access_enabled", False):
        msg = "Remote companion mode is disabled in ARIA Laptop Settings."
        r_off = make_response(jsonify({"success": False, "error": msg}), 403) if want_json else make_response(redirect("/?pair_error=disabled"))
        r_off.headers["Referrer-Policy"] = "no-referrer"
        r_off.headers["Cache-Control"] = "no-store, max-age=0"
        r_off.headers["X-Robots-Tag"] = "noindex, nofollow"
        return r_off

    if not code:
        r_miss = make_response(jsonify({"success": False, "error": "Missing pairing code."}), 400) if want_json else make_response(redirect("/?pair_error=missing"))
        r_miss.headers["Referrer-Policy"] = "no-referrer"
        r_miss.headers["Cache-Control"] = "no-store, max-age=0"
        r_miss.headers["X-Robots-Tag"] = "noindex, nofollow"
        return r_miss

    ok, payload, status_code = companion_auth.exchange_pairing_code(
        code=code,
        client_ip=get_effective_client_ip(request),
        user_agent=request.headers.get("User-Agent", ""),
        device_name=str(request.args.get("device_name") or ""),
        db_obj=db,
    )
    if not ok:
        if want_json:
            r_err = make_response(jsonify({"success": False, **payload}), status_code)
            r_err.headers["Referrer-Policy"] = "no-referrer"
            r_err.headers["Cache-Control"] = "no-store, max-age=0"
            r_err.headers["X-Robots-Tag"] = "noindex, nofollow"
            return r_err
        resp = make_response(redirect("/?pair_error=expired"))
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        return resp

    if want_json:
        resp = make_response(jsonify({"success": True, **payload}))
    else:
        resp = make_response(redirect("/?paired=1"))
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    _set_persistent_companion_cookie(resp, payload["cookie_token"], request)
    return resp


@app.route("/<path:path>")
def serve_static(path: str):
    return send_from_directory(str(WEB_DIR), path)


# ── Health, Diagnostics & Authoritative Active State ──────────────────────────

@app.route("/api/status", methods=["GET"])
def api_status():
    from safety.companion_auth import is_direct_loopback_request

    inf = backend.inference.get_diagnostics()
    installed = backend.inference.get_installed_models_detailed()
    prefs = db.get_all_prefs()
    active_task = task_manager.get_active_task()
    is_loopback = is_direct_loopback_request(request)
    return jsonify({
        "app_name": APP_NAME,
        "version": APP_VERSION,
        "ready": not backend.is_executing,
        "is_executing": backend.is_executing,
        "is_loopback": is_loopback,
        "is_companion": not is_loopback,
        "is_paused": active_task.pause_event.is_set() if active_task else backend.orchestrator.is_paused(),
        "active_conversation_id": prefs.get("active_conversation_id", ""),
        "active_task": active_task.to_dict() if active_task else None,
        "ollama_online": inf["online"],
        "current_model": inf["configured_model"],
        "effective_model": inf.get("effective_model", inf["configured_model"]),
        "models": [m["name"] for m in installed] or [inf["configured_model"]],
        "models_detailed": installed,
        "profile": inf["configured_profile"],
        "effective_profile": inf["effective_profile"],
        "adaptation_reason": inf["adaptation_reason"],
        "auto_adapt": inf["auto_adapt"],
        "theme": prefs.get("theme", "obsidian"),
        "control_mode": str(prefs.get("control_mode", "isolated") or "isolated").lower().strip(),
        "onboarding_completed": bool(prefs.get("onboarding_completed", False)),
        "stats": inf["stats"],
    })


@app.route("/api/active_state", methods=["GET"])
def api_active_state():
    active_task = task_manager.get_active_task()
    active_conv_id = db.get_pref("active_conversation_id", "")
    return jsonify({
        "is_executing": backend.is_executing,
        "is_paused": active_task.pause_event.is_set() if active_task else False,
        "active_conversation_id": active_conv_id,
        "active_task": active_task.to_snapshot() if active_task else None,
    })


@app.route("/api/diagnostics", methods=["GET"])
def api_diagnostics():
    inf_diag = backend.inference.get_diagnostics()
    cdp_on = bool(db.get_pref("browser_cdp_enabled", False))
    accel = hardware_monitor.get_accelerator_status(inference_diagnostics=inf_diag, cdp_enabled=cdp_on)
    return jsonify({
        "hardware": hardware_monitor.get_static_capabilities(),
        "live": hardware_monitor.get_live_metrics(gpu_poll_interval_s=3.0),
        "storage": hardware_monitor.get_storage_breakdown(),
        "inference": inf_diag,
        "voice": voice_manager.get_voice_status(),
        "accelerators": accel,
        "lifecycle": accel.get("lifecycle") or lifecycle_manager.get_managed_status(),
    })


@app.route("/api/doctor", methods=["GET"])
def api_doctor():
    inf_diag = backend.inference.get_diagnostics()
    cdp_on = bool(db.get_pref("browser_cdp_enabled", False))
    doc = hardware_monitor.get_accelerator_status(inference_diagnostics=inf_diag, cdp_enabled=cdp_on, force_refresh=True)
    doc["loaded_models"] = inf_diag.get("loaded_models", [])
    return jsonify(doc)


@app.route("/api/system/reclaim", methods=["POST"])
def api_system_reclaim():
    res = lifecycle_manager.reclaim_idle_resources(timeout_s=4.0, force=True)
    # Guarantee explicit user reclaim evicts loaded models cleanly even if the idle hook was skipped/unregistered.
    hooks_out = res.get("hooks") if isinstance(res.get("hooks"), dict) else {}
    vram_hook_ran = any(
        k.startswith("inference_vram_reclaim:") and isinstance(v, list)
        for k, v in hooks_out.items()
    )
    if not vram_hook_ran and not backend.is_executing and not getattr(backend.inference, "_is_inferring", False):
        try:
            res["ollama_unloaded"] = backend.inference.unload_idle_models()
        except Exception as exc:
            logger.debug(f"Explicit reclaim Ollama unload warning: {exc}", "SERVER")
            res["ollama_unloaded"] = []
    res["lifecycle"] = lifecycle_manager.get_managed_status()
    res["inference"] = backend.inference.get_diagnostics()
    return jsonify(res)


@app.route("/api/system/shutdown", methods=["POST"])
def api_system_shutdown():
    lifecycle_manager.begin_shutdown("api_system_shutdown")
    srv_stop = _SERVER_CTRL.get("shutdown")

    def _do_shutdown() -> None:
        time.sleep(0.08)
        try:
            backend.shutdown(reason="api_system_shutdown")
        finally:
            if callable(srv_stop):
                try:
                    srv_stop()
                except Exception:
                    pass

    threading.Thread(target=_do_shutdown, daemon=True, name="ARIA-API-Shutdown").start()
    return jsonify({"success": True, "shutting_down": True})


@app.route("/api/eval/scorecard", methods=["GET"])
def api_eval_scorecard():
    live = str(request.args.get("live", "0")).strip().lower() in ("1", "true", "yes")
    from core.eval_scorecard import run_eval_scorecard
    return jsonify(run_eval_scorecard(live=live))


# ── Conversation Management ───────────────────────────────────────────────────

@app.route("/api/conversations", methods=["GET", "POST"])
def api_conversations():
    if request.method == "GET":
        q = request.args.get("q", "").strip()
        include_archived = request.args.get("include_archived", "").lower() in ("1", "true", "yes")
        project_id = request.args.get("project_id", "").strip()
        convs = db.list_conversations(
            query=q,
            limit=80,
            include_archived=include_archived,
            project_id=project_id,
        )
        return jsonify({
            "conversations": convs,
            "active_conversation_id": db.get_pref("active_conversation_id", ""),
            "active_project_id": db.get_pref("active_project_id", ""),
        })

    data = _json_body()
    title = str(data.get("title") or "New Chat").strip() or "New Chat"
    project_id = str(data.get("project_id") or "").strip()
    force_new = bool(data.get("force_new", False))
    reused = False
    conv = None
    if not force_new and title.lower() in ("", "new chat"):
        conv = db.find_reusable_empty_conversation(project_id=project_id)
        if conv:
            reused = True
    if not conv:
        conv = db.create_conversation(title=title, project_id=project_id)
    db.set_pref("active_conversation_id", conv["id"])
    return jsonify({"success": True, "conversation": conv, "reused": reused})


@app.route("/api/conversations/cleanup_empty", methods=["POST"])
def api_conversations_cleanup_empty():
    data = _json_body()
    keep_conv_id = str(data.get("keep_conv_id") or db.get_pref("active_conversation_id", "") or "").strip()
    keep_one = bool(data.get("keep_one", True))
    res = db.cleanup_empty_conversations(keep_conv_id=keep_conv_id, keep_one=keep_one)
    cur_active = db.get_pref("active_conversation_id", "")
    if cur_active in res.get("removed_ids", []):
        fallback_id = res.get("kept_id") or ""
        if not fallback_id:
            remaining = db.list_conversations(limit=1)
            fallback_id = remaining[0]["id"] if remaining else ""
        db.set_pref("active_conversation_id", fallback_id)
        cur_active = fallback_id
    return jsonify({"success": True, **res, "active_conversation_id": cur_active})


@app.route("/api/conversations/<conv_id>/export", methods=["GET"])
def api_conversation_export(conv_id: str):
    conv = db.get_conversation(conv_id)
    if not conv:
        return jsonify({"success": False, "error": "Conversation not found"}), 404
    fmt = str(request.args.get("format") or "md").strip().lower()
    raw_title = str(conv.get("title") or "aria_conversation").strip()
    safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", raw_title).strip("._-")[:60] or "aria_conversation"
    if fmt == "json":
        payload = json.dumps(conv, indent=2, ensure_ascii=False, default=str)
        return Response(
            payload,
            mimetype="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_stem}.json"'},
        )
    lines = [f"# {raw_title}", ""]
    for m in (conv.get("messages") or []):
        role_lbl = "You" if m.get("role") == "user" else ("ARIA" if m.get("role") == "assistant" else str(m.get("role") or "Note").title())
        lines.append(f"## {role_lbl}")
        lines.append("")
        lines.append(str(m.get("content") or "").strip())
        lines.append("")
    md_text = "\n".join(lines).rstrip() + "\n"
    return Response(
        md_text,
        mimetype="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_stem}.md"'},
    )


@app.route("/api/conversations/<conv_id>", methods=["GET", "PATCH", "DELETE"])
def api_conversation_detail(conv_id: str):
    if request.method == "GET":
        conv = db.get_conversation(conv_id)
        if not conv:
            return jsonify({"success": False, "error": "Conversation not found"}), 404
        db.set_pref("active_conversation_id", conv_id)

        # Attach authoritative live task snapshot if a task is running or recently cached in TaskManager
        live_task = task_manager.get_task_for_conversation(conv_id)
        if live_task:
            task_snapshot = live_task.to_snapshot()
        elif conv.get("tasks"):
            latest = conv["tasks"][0]
            matching_user = next(
                (m for m in (conv.get("messages") or []) if m.get("task_id") == latest["id"] and m.get("role") == "user"),
                {},
            )
            matching_asst = next(
                (m for m in (conv.get("messages") or []) if m.get("task_id") == latest["id"] and m.get("role") == "assistant"),
                {},
            )
            asst_meta = matching_asst.get("metadata") or {}
            task_snapshot = {
                "task_id": latest["id"],
                "conversation_id": conv_id,
                "command": latest["command"],
                "state": latest["status"],
                "current_operation": latest.get("current_operation") or latest["status"],
                "model_used": latest.get("model", ""),
                "profile": latest.get("profile", "balanced"),
                "is_active": False,
                "is_paused": False,
                "elapsed_ms": latest.get("duration_ms", 0),
                "last_seq": 0,
                "plan": latest.get("plan") or [],
                "steps": [
                    {
                        "step": s["step_num"],
                        "tool": s["tool_name"],
                        "status": "ok" if s["success"] else "err",
                        "detail": (f"{s.get('output') or 'OK'} ({s.get('duration_ms', 0)} ms)" if s["success"] else f"ERROR: {s.get('error', '')}"),
                    }
                    for s in (latest.get("steps") or [])
                ],
                "verification": latest.get("verification") or {},
                "artifacts": [a for a in (conv.get("artifacts") or []) if a.get("task_id") == latest["id"]],
                "attachments": matching_user.get("attachments") or asst_meta.get("attachments") or [],
                "components": asst_meta.get("components") or [],
                "activity": asst_meta.get("activity") or [],
                "timings": latest.get("timings") or {},
                "final_output": latest.get("final_output") or "",
                "error": latest.get("error") or "",
            }
        else:
            task_snapshot = None

        return jsonify({
            "success": True,
            "conversation": conv,
            "task_snapshot": task_snapshot,
        })

    if request.method == "PATCH":
        data = _json_body()
        conv = db.get_conversation(conv_id)
        if not conv:
            return jsonify({"success": False, "error": "Conversation not found"}), 404
        if data.get("select"):
            db.set_pref("active_conversation_id", conv_id)
        updates: dict[str, Any] = {}
        if "title" in data:
            new_title = str(data.get("title") or "").strip()
            if not new_title:
                return jsonify({"success": False, "error": "Title cannot be empty"}), 400
            updates["title"] = new_title
            updates["manual_title"] = True
        if "pinned" in data:
            updates["pinned"] = bool(data.get("pinned"))
        if "archived" in data:
            updates["archived"] = bool(data.get("archived"))
        if "project_id" in data:
            updates["project_id"] = str(data.get("project_id") or "").strip()
        if "draft_text" in data:
            updates["draft_text"] = str(data.get("draft_text") or "")
        if updates:
            updates["bump_activity"] = False
            db.update_conversation(conv_id, **updates)
        return jsonify({"success": True, "conversation": db.get_conversation(conv_id)})

    # DELETE
    conv = db.get_conversation(conv_id)
    if not conv:
        return jsonify({"success": False, "error": "Conversation not found"}), 404
    live_task = task_manager.get_task_for_conversation(conv_id)
    has_active = bool(live_task and live_task.is_active) or bool(conv.get("active_task_id"))
    force = str(request.args.get("force", "false")).lower() == "true" or bool(_json_body().get("force", False))
    if has_active and not force:
        return jsonify({
            "success": False,
            "requires_confirmation": True,
            "error": "This conversation has an active task running. Stop and delete it?",
        }), 409
    if has_active and live_task and live_task.is_active:
        backend.emergency_stop()
    db.delete_conversation(conv_id)
    if db.get_pref("active_conversation_id", "") == conv_id:
        remaining = db.list_conversations(limit=1)
        db.set_pref("active_conversation_id", remaining[0]["id"] if remaining else "")
    return jsonify({"success": True, "active_conversation_id": db.get_pref("active_conversation_id", "")})


# ── Chat & Autonomous Task Execution ──────────────────────────────────────────

@app.route("/api/chat", methods=["POST"])
def api_chat():
    if not lifecycle_manager.is_accepting_tasks or lifecycle_manager.is_shutting_down:
        return jsonify({"success": False, "error": "ARIA is shutting down and cannot accept new tasks."}), 503
    data = _json_body()
    command = str(data.get("command") or "").strip()
    raw_attachments = data.get("attachments")
    if raw_attachments is not None and not isinstance(raw_attachments, list):
        return jsonify({"success": False, "error": "attachments must be a list."}), 400
    attachments = raw_attachments or []
    conv_id = str(data.get("conversation_id") or "").strip()
    requested_mode = str(data.get("response_mode") or "auto").strip().lower()
    include_project_context = bool(data.get("include_project_context", False))
    if isinstance(data.get("web_search_enabled"), bool):
        web_search_enabled = bool(data.get("web_search_enabled"))
    else:
        web_search_enabled = bool(db.get_pref("web_search_enabled", False))
    web_search_images = bool(db.get_pref("web_search_images", True))
    raw_vault_ids = data.get("vault_doc_ids")
    if raw_vault_ids is not None and not isinstance(raw_vault_ids, list):
        return jsonify({"success": False, "error": "vault_doc_ids must be a list."}), 400
    vault_doc_ids = [str(x).strip() for x in (raw_vault_ids or []) if str(x).strip()]
    req_project_id = str(data.get("project_id") or "").strip()
    companion_info = getattr(g, "companion_auth", None)
    origin_info = (
        {
            "origin": "companion",
            "device_id": str((companion_info or {}).get("device_id") or (companion_info or {}).get("device", {}).get("id") or ""),
        }
        if companion_info
        else {"origin": "laptop", "device_id": ""}
    )

    if not command:
        return jsonify({"success": False, "error": "Please enter a command."}), 400

    if bool(data.get("dry_run", False)):
        from core.task_queue import build_dry_run_preview
        return jsonify(build_dry_run_preview(command, backend.tools, backend.security, requested_mode=requested_mode))

    with backend._exec_lock:
        if backend.is_executing:
            if bool(data.get("queue_if_busy", False)):
                q_payload = {
                    "attachments": attachments,
                    "vault_doc_ids": vault_doc_ids,
                    "include_project_context": include_project_context,
                    "web_search_enabled": web_search_enabled,
                    "origin_info": origin_info,
                }
                q_rec = db.enqueue_task(
                    command,
                    conversation_id=conv_id,
                    project_id=req_project_id or str(db.get_pref("active_project_id", "") or ""),
                    response_mode=requested_mode,
                    payload=q_payload,
                )
                qid = str(q_rec.get("id") or "")
                if qid:
                    with backend._queue_extras_lock:
                        backend._queued_job_extras[qid] = dict(q_payload)
                backend.task_queue.wake()
                return jsonify({"success": True, "queued": True, "queue_task": q_rec}), 202
            return jsonify({"success": False, "error": "A task is currently running. Wait, pause, or stop it first."}), 409

        # Ensure conversation exists and promote provisional greeting title cleanly on first substantive subject
        conv = db.get_conversation(conv_id) if conv_id else None
        if not conv:
            conv = db.create_conversation(
                title=derive_conversation_title(command),
                conv_id=conv_id or None,
                project_id=req_project_id or str(db.get_pref("active_project_id", "") or ""),
            )
            conv_id = conv["id"]
        else:
            cur_t = str(conv.get("title") or "").strip()
            is_manual = bool(conv.get("manual_title"))
            if not is_manual and cur_t.lower() in ("new chat", "greeting", "assistant", "user", "system", ""):
                cand_title = derive_conversation_title(command)
                if cand_title != "New Chat":
                    db.update_conversation(conv_id, title=cand_title)

        eff_proj_id = (conv or {}).get("project_id") or req_project_id or str(db.get_pref("active_project_id", "") or "")
        assembled_extra_ctx = _assemble_extra_context(
            command=command,
            eff_proj_id=eff_proj_id,
            include_project_context=include_project_context,
            vault_doc_ids=vault_doc_ids,
        )
        pending_clar = conv.get("pending_clarification") or {}
        db.set_pref("active_conversation_id", conv_id)

        _, active_model = backend.inference.get_preferred_info()
        eff_profile, _, _ = backend.inference.get_profile_config()

        task = task_manager.create_task(
            command,
            model_used=active_model,
            conversation_id=conv_id,
            profile=eff_profile,
            attachments=attachments,
        )
        # Save user message immediately bound to task_id and stable DB message ID
        user_msg_id = db.add_message(
            "user",
            command,
            conversation_id=conv_id,
            task_id=task.task_id,
            attachments=attachments,
            metadata={"response_mode": requested_mode, "project_id": eff_proj_id} if (requested_mode != "auto" or eff_proj_id) else {},
        )
        db.save_task_record(
            task_id=task.task_id,
            conversation_id=conv_id,
            command=command,
            status=TaskState.QUEUED,
            current_operation="Understanding your request...",
            profile=eff_profile,
            model=active_model,
        )
        db.update_conversation(conv_id, status=TaskState.QUEUED, active_task_id=task.task_id)

        backend.is_executing = True
        backend._current_task_id = task.task_id
        backend._task_origins[task.task_id] = origin_info

    def run_task() -> None:
        task.started_at = time.time()
        # Guard cancel race between thread start and first EXECUTING persistence write.
        if task.cancel_event.is_set() or task.state in TERMINAL_TASK_STATES:
            try:
                db.save_task_record(
                    task_id=task.task_id,
                    conversation_id=conv_id,
                    command=command,
                    status=TaskState.CANCELLED,
                    current_operation="Stopped",
                    error="Stopped by user.",
                    profile=eff_profile,
                    model=active_model,
                    completed_at=time.time(),
                )
                db.update_conversation(conv_id, status=TaskState.CANCELLED, active_task_id="")
            except Exception as db_exc:
                logger.error(f"Failed to persist early-cancel state for task {task.task_id}: {db_exc}", "SERVER")
            finally:
                with backend._exec_lock:
                    backend.is_executing = False
                    backend._current_task_id = ""
                    if backend._active_worker is threading.current_thread():
                        backend._active_worker = None
            return
        try:
            task.emit_event(
                "task_started",
                {"model": active_model, "profile": eff_profile, "conversation_id": conv_id},
                new_state=TaskState.EXECUTING,
                current_operation="Understanding your request...",
            )
            if not task.cancel_event.is_set():
                db.save_task_record(
                    task_id=task.task_id,
                    conversation_id=conv_id,
                    command=command,
                    status=TaskState.EXECUTING,
                    current_operation="Understanding your request...",
                    profile=eff_profile,
                    model=active_model,
                )
                db.update_conversation(conv_id, status=TaskState.EXECUTING, active_task_id=task.task_id)
        except Exception as start_exc:
            logger.error(f"Failed to persist startup state for task {task.task_id}: {start_exc}", "SERVER")

        def on_event(evt: dict[str, Any]) -> None:
            etype = evt.get("type", "update")
            new_state = None
            cur_op = None
            if etype == "plan_ready":
                new_state = TaskState.PLANNING
                cur_op = "Prepared execution plan"
            elif etype == "task_stage":
                cur_op = str(evt.get("message") or "")
                st_name = str(evt.get("stage") or "").lower()
                if st_name == "understanding":
                    new_state = TaskState.UNDERSTANDING
                elif st_name == "inspecting":
                    new_state = TaskState.INSPECTING
                elif st_name == "awaiting_approval":
                    new_state = TaskState.AWAITING_APPROVAL
                elif st_name == "awaiting_auth":
                    new_state = TaskState.AWAITING_AUTH
                elif st_name == "verifying":
                    new_state = TaskState.VERIFYING
                elif st_name in ("generating", "rendering", "executing", "tool", "opening"):
                    new_state = TaskState.EXECUTING
            elif etype == "recovery_attempt":
                new_state = TaskState.RECOVERING
                cur_op = str(evt.get("note") or "Attempting recovery...")
            elif etype == "execution_paused":
                new_state = TaskState.PAUSED
                cur_op = str(evt.get("message") or "Paused")
            elif etype == "execution_resumed":
                new_state = TaskState.EXECUTING
                cur_op = "Resuming..."
            elif etype == "task_cancelled":
                new_state = TaskState.CANCELLED
                cur_op = "Stopped"

            if task.cancel_event.is_set() and new_state != TaskState.CANCELLED:
                task.emit_event(etype, evt)
                return
            emitted = task.emit_event(etype, evt, new_state=new_state, current_operation=cur_op)
            if new_state or cur_op:
                if task.cancel_event.is_set() and emitted["state"] != TaskState.CANCELLED:
                    return
                db.save_task_record(
                    task_id=task.task_id,
                    conversation_id=conv_id,
                    command=command,
                    status=emitted["state"],
                    current_operation=emitted["current_operation"],
                    plan=task.plan,
                    profile=eff_profile,
                    model=active_model,
                )
                if new_state:
                    db.update_conversation(conv_id, status=emitted["state"], active_task_id=task.task_id)

        try:
            res = backend.orchestrator.execute_command(
                command=command,
                task_id=task.task_id,
                conversation_id=conv_id,
                current_message_id=user_msg_id,
                attachments=attachments,
                event_callback=on_event,
                cancel_event=task.cancel_event,
                pause_event=task.pause_event,
                pending_clarification=pending_clar if pending_clar else None,
                requested_mode=requested_mode,
                extra_context=assembled_extra_ctx,
                web_search_enabled=web_search_enabled,
                web_search_images=web_search_images,
            )
            from core.content_validator import sanitize_model_output
            clean_final = sanitize_model_output(res.final_output or res.summary or "")
            if not clean_final:
                clean_final = "Generated visual component." if res.components else "Task finished without output."
            early_ack = (
                dict(task.verification.get("early_render_ack") or {})
                if isinstance(task.verification, dict) and isinstance(task.verification.get("early_render_ack"), dict)
                else None
            )
            task.final_output = clean_final
            task.completed_at = time.time()
            task.artifacts = list(res.artifacts or [])
            task.components = list(res.components or [])
            merged_ver = dict(res.verification or {})
            is_op_contract = isinstance(res.contract, dict) and (
                str(res.contract.get("action_mode") or "") in ("executable", "preparation")
                or bool(res.contract.get("allowed_tools"))
            )
            if "verified_basis" not in merged_ver:
                if merged_ver.get("verified"):
                    merged_ver["verified_basis"] = "objective_verified" if (task.artifacts or task.components or is_op_contract) else "response_delivered"
                elif merged_ver.get("overall_status") == "failed":
                    merged_ver["verified_basis"] = "failed"
                else:
                    merged_ver["verified_basis"] = "unverified"
            elif is_op_contract and merged_ver.get("verified_basis") == "response_delivered":
                merged_ver["verified_basis"] = "unverified"
                merged_ver["verified"] = False
            if early_ack and task.components:
                ack_ok = bool(early_ack.get("rendered")) and not bool(early_ack.get("failed_components"))
                ack_cnt = int(early_ack.get("rendered_count", 0) or 0)
                ack_tot = max(len(task.components), int(early_ack.get("component_count", 0) or 0))
                merged_ver["frontend_rendered"] = ack_ok
                merged_ver["frontend_component_count"] = ack_tot
                merged_ver["frontend_rendered_count"] = ack_cnt
                if early_ack.get("failed_components"):
                    merged_ver["failed_components"] = list(early_ack["failed_components"])
                if early_ack.get("error"):
                    merged_ver["frontend_render_error"] = str(early_ack["error"])
                if not ack_ok:
                    has_partial = ack_cnt > 0 and ack_tot > ack_cnt
                    merged_ver["verified"] = False
                    merged_ver["overall_status"] = "partial" if has_partial else "failed"
                    merged_ver["verified_basis"] = "unverified" if has_partial else "failed"
                    merged_ver["delivery_stage"] = "render_failed"
                else:
                    merged_ver["delivery_stage"] = "rendered_confirmed"
            task.verification = merged_ver
            task.timings = dict(res.timings or {})

            if res.cancelled or task.cancel_event.is_set():
                final_state = TaskState.CANCELLED
            elif merged_ver.get("verified") is False and merged_ver.get("overall_status") == "failed" and early_ack:
                final_state = TaskState.FAILED
            elif merged_ver.get("verified") is False and merged_ver.get("overall_status") == "unverified":
                final_state = TaskState.UNVERIFIED
            elif merged_ver.get("verified") is False and merged_ver.get("overall_status") == "partial":
                final_state = TaskState.PARTIALLY_COMPLETED
            elif res.success:
                final_state = TaskState.COMPLETED
            elif res.partial_success:
                final_state = TaskState.PARTIALLY_COMPLETED
            else:
                final_state = TaskState.FAILED

            if not (final_state == TaskState.CANCELLED and any(e.get("type") == "task_cancelled" for e in task.events)):
                pass

            msg_meta = {
                "success": final_state == TaskState.COMPLETED,
                "cancelled": final_state == TaskState.CANCELLED,
                "partial_success": final_state == TaskState.PARTIALLY_COMPLETED,
                "needs_clarification": res.needs_clarification,
                "error": merged_ver.get("frontend_render_error") or res.error,
                "command": command,
                "attachments": attachments,
                "artifacts": res.artifacts,
                "components": res.components,
                "activity": res.activity,
                "contract": res.contract,
                "response_mode": res.response_mode,
                "verification": merged_ver,
                "timings": res.timings,
                "model": active_model,
                "duration_ms": res.total_duration_ms,
                "task_graph": list(getattr(res, "task_graph", []) or []),
                "action_chips": list(getattr(res, "action_chips", []) or []),
                "web_sources": list(getattr(res, "web_sources", []) or []),
                "web_search_status": dict(getattr(res, "web_search_status", {}) or {}),
                "web_search_enabled": web_search_enabled,
                "pending_clarification": res.pending_clarification if res.needs_clarification else {},
            }
            if early_ack:
                msg_meta["render_ack"] = early_ack
            saved_msg_id = db.add_message(
                "assistant",
                task.final_output,
                conversation_id=conv_id,
                task_id=task.task_id,
                metadata=msg_meta,
            )

            db.save_task_record(
                task_id=task.task_id,
                conversation_id=conv_id,
                command=command,
                status=final_state,
                current_operation="Completed" if final_state == TaskState.COMPLETED else final_state.title(),
                profile=eff_profile,
                model=active_model,
                plan=list(task.plan),
                summary=str(merged_ver.get("summary") or res.summary),
                final_output=task.final_output,
                error=str(msg_meta["error"] or ""),
                verification=merged_ver,
                timings=dict(res.timings),
                duration_ms=res.total_duration_ms,
                completed_at=task.completed_at,
            )
            db.update_conversation(
                conv_id,
                status=final_state,
                active_task_id="",
                pending_clarification=res.pending_clarification if res.needs_clarification else {},
            )

            if db.get_pref("voice_tts_enabled", False) and task.final_output and final_state != TaskState.CANCELLED:
                voice_manager.speak(task.final_output)

            task.emit_event(
                "complete",
                {
                    "command": command,
                    "attachments": attachments,
                    "model": active_model,
                    "message_id": saved_msg_id,
                    "success": final_state == TaskState.COMPLETED,
                    "cancelled": final_state == TaskState.CANCELLED,
                    "partial_success": final_state == TaskState.PARTIALLY_COMPLETED,
                    "needs_clarification": res.needs_clarification,
                    "pending_clarification": res.pending_clarification if res.needs_clarification else {},
                    "summary": res.summary,
                    "final_output": task.final_output,
                    "error": msg_meta["error"],
                    "verification": merged_ver,
                    "artifacts": res.artifacts,
                    "components": res.components,
                    "activity": res.activity,
                    "contract": res.contract,
                    "response_mode": res.response_mode,
                    "timings": res.timings,
                    "duration_ms": res.total_duration_ms,
                    "task_graph": list(getattr(res, "task_graph", []) or []),
                    "action_chips": list(getattr(res, "action_chips", []) or []),
                    "web_sources": list(getattr(res, "web_sources", []) or []),
                    "web_search_status": dict(getattr(res, "web_search_status", {}) or {}),
                    "web_search_enabled": web_search_enabled,
                },
                new_state=final_state,
                current_operation=final_state.title(),
            )
        except Exception as e:
            logger.error(f"Task {task.task_id} crashed: {e}", "SERVER")
            task.error = str(e)
            task.completed_at = time.time()
            err_out = f"An unexpected error occurred while executing the task: {e}"
            task.final_output = err_out
            err_ver = {
                "verified": False,
                "overall_status": "failed",
                "verified_basis": "failed",
                "delivery_stage": "execution_error",
                "failure_category": "runtime_error",
                "trace_id": task.task_id,
                "summary": str(e)[:220],
            }
            err_msg_id = None
            try:
                err_msg_id = db.add_message(
                    "assistant",
                    err_out,
                    conversation_id=conv_id,
                    task_id=task.task_id,
                    metadata={
                        "success": False,
                        "error": str(e),
                        "command": command,
                        "attachments": attachments,
                        "verification": err_ver,
                    },
                )
                db.save_task_record(
                    task_id=task.task_id,
                    conversation_id=conv_id,
                    command=command,
                    status=TaskState.FAILED,
                    current_operation="Failed",
                    error=str(e),
                    final_output=err_out,
                    verification=err_ver,
                    completed_at=task.completed_at,
                )
                db.update_conversation(conv_id, status=TaskState.FAILED, active_task_id="", pending_clarification={})
            except Exception as db_exc:
                logger.error(f"Failed to persist crash state for task {task.task_id}: {db_exc}", "SERVER")
            task.emit_event(
                "complete",
                {
                    "success": False,
                    "conversation_id": conv_id,
                    "command": command,
                    "attachments": attachments,
                    "message_id": err_msg_id,
                    "summary": err_out,
                    "final_output": err_out,
                    "error": str(e),
                    "verification": err_ver,
                },
                new_state=TaskState.FAILED,
                current_operation="Failed",
            )
        finally:
            with backend._exec_lock:
                backend.is_executing = False
                backend._current_task_id = ""
                backend._task_origins.pop(task.task_id, None)
                if backend._active_worker is threading.current_thread():
                    backend._active_worker = None

    t = threading.Thread(target=run_task, daemon=True, name=f"ARIA-Task-{task.task_id}")
    with backend._exec_lock:
        backend._active_worker = t
    t.start()
    return jsonify({
        "success": True,
        "type": "stream",
        "task_id": task.task_id,
        "conversation_id": conv_id,
        "user_message_id": user_msg_id,
        "model": active_model,
        "profile": eff_profile,
    })


@app.route("/api/task_stream/<task_id>", methods=["GET"])
def api_task_stream(task_id: str):
    after_seq, err_msg = _safe_int(request.args.get("after_seq", 0), default=0, min_val=0, field="after_seq")
    if err_msg:
        return jsonify({"error": err_msg}), 400
    task = task_manager.get_task(task_id)
    if not task:
        # Check persistent SQLite record if task completed in a previous session
        rec = db.get_task_record(task_id)
        if not rec:
            return jsonify({"error": f"Task {task_id} not found"}), 404

        def single_done():
            evt = {
                "seq": 1,
                "task_id": task_id,
                "conversation_id": rec.get("conversation_id", ""),
                "type": "complete",
                "state": rec.get("status", TaskState.COMPLETED),
                "success": rec.get("status") == TaskState.COMPLETED,
                "cancelled": rec.get("status") == TaskState.CANCELLED,
                "summary": rec.get("summary", ""),
                "final_output": rec.get("final_output", ""),
                "error": rec.get("error", ""),
                "verification": rec.get("verification") or {},
                "artifacts": rec.get("artifacts") or [],
                "duration_ms": rec.get("duration_ms", 0),
            }
            yield f"data: {json.dumps(evt, default=str)}\n\n"

        return Response(single_done(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    event_q, unsubscribe = task.subscribe(after_seq=after_seq)

    def gen():
        try:
            while not lifecycle_manager.is_shutting_down:
                try:
                    evt = event_q.get(timeout=4.0)
                    yield f"data: {json.dumps(evt, default=str)}\n\n"
                    if evt.get("type") in ("complete", "task_cancelled") and task.state in TERMINAL_TASK_STATES:
                        while not event_q.empty():
                            try:
                                yield f"data: {json.dumps(event_q.get_nowait(), default=str)}\n\n"
                            except Exception:
                                break
                        return
                except queue.Empty:
                    if lifecycle_manager.is_shutting_down or task.state in TERMINAL_TASK_STATES:
                        return
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe()

    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/tasks/<task_id>/snapshot", methods=["GET"])
def api_task_snapshot(task_id: str):
    task = task_manager.get_task(task_id)
    if task:
        return jsonify({"success": True, "snapshot": task.to_snapshot()})
    rec = db.get_task_record(task_id)
    if rec:
        return jsonify({"success": True, "snapshot": rec})
    return jsonify({"success": False, "error": "Task not found"}), 404


@app.route("/api/tasks/<task_id>/retry_step", methods=["POST"])
def api_task_retry_step(task_id: str):
    """Retry or revise a single failed/target sub-goal from saved checkpoints without re-running completed steps."""
    data = _json_body()
    step_id = str(data.get("step_id") or "").strip()
    edited_objective = str(data.get("edited_objective") or "").strip()
    if not step_id:
        return jsonify({"success": False, "error": "step_id is required."}), 400
    rec = db.get_task_record(task_id)
    if not rec:
        return jsonify({"success": False, "error": "Task not found."}), 404
    with backend._exec_lock:
        if backend.is_executing:
            return jsonify({"success": False, "error": "A task is currently running. Wait or stop it before retrying a step."}), 409
        backend.is_executing = True
        backend._current_task_id = task_id
    try:
        events: list[dict[str, Any]] = []
        res = backend.orchestrator.retry_task_step(
            task_id,
            step_id,
            edited_objective=edited_objective,
            event_callback=events.append,
        )
        return jsonify({
            "success": bool(res.success),
            "summary": res.summary,
            "final_output": res.final_output,
            "error": res.error,
            "artifacts": list(res.artifacts or []),
            "task_graph": list(getattr(res, "task_graph", []) or []),
            "verification": res.verification,
            "events": events[-20:],
        }), (200 if res.success else 500)
    finally:
        with backend._exec_lock:
            backend.is_executing = False
            backend._current_task_id = ""


@app.route("/api/cancel", methods=["POST"])
def api_cancel():
    cancelled = backend.emergency_stop()
    return jsonify({"success": True, "cancelled": cancelled, "message": "Emergency Stop executed."})


@app.route("/api/pause", methods=["POST"])
def api_pause():
    task = task_manager.pause_active_task(takeover=False)
    if not task:
        return jsonify({"success": False, "error": "No active task to pause"}), 400
    backend.orchestrator.pause(task.task_id)
    db.save_task_record(task_id=task.task_id, command=task.command, status=TaskState.PAUSED, current_operation="Paused by user", conversation_id=task.conversation_id)
    if task.conversation_id:
        db.update_conversation(task.conversation_id, status=TaskState.PAUSED, active_task_id=task.task_id)
    return jsonify({"success": True, "paused": True, "task_id": task.task_id})


@app.route("/api/resume", methods=["POST"])
def api_resume():
    task = task_manager.resume_active_task()
    if not task:
        return jsonify({"success": False, "error": "No paused task to resume"}), 400
    backend.orchestrator.resume(task.task_id)
    db.save_task_record(task_id=task.task_id, command=task.command, status=TaskState.EXECUTING, current_operation="Resuming...", conversation_id=task.conversation_id)
    if task.conversation_id:
        db.update_conversation(task.conversation_id, status=TaskState.EXECUTING, active_task_id=task.task_id)
    return jsonify({"success": True, "paused": False, "task_id": task.task_id})


@app.route("/api/takeover", methods=["POST"])
def api_takeover():
    task = task_manager.pause_active_task(takeover=True)
    if not task:
        return jsonify({"success": False, "error": "No active task"}), 400
    backend.orchestrator.enable_takeover(task.task_id)
    db.save_task_record(task_id=task.task_id, command=task.command, status=TaskState.PAUSED, current_operation="Manual take-over active", conversation_id=task.conversation_id)
    if task.conversation_id:
        db.update_conversation(task.conversation_id, status=TaskState.PAUSED, active_task_id=task.task_id)
    return jsonify({"success": True, "takeover": True, "task_id": task.task_id})


@app.route("/api/permission_response", methods=["POST"])
def api_permission_response():
    data = _json_body()
    req_id = str(data.get("id") or "")
    approved = bool(data.get("approved", False))
    companion_info = getattr(g, "companion_auth", None)
    with backend._perm_lock:
        perm = backend._pending_permissions.get(req_id)
        if not perm:
            return jsonify({"success": False, "error": "Approval request expired or unknown"}), 404
        # Prevent remote companion self-approval for companion-initiated tasks (laptop tasks may still be approved remotely).
        if approved and companion_info is not None:
            perm_origin = str(perm.get("origin") or "laptop")
            perm_dev = str(perm.get("origin_device_id") or "")
            caller_dev = str((companion_info or {}).get("device_id") or (companion_info or {}).get("device", {}).get("id") or "")
            if perm_origin == "companion" or (perm_dev and caller_dev and perm_dev == caller_dev):
                return jsonify({"success": False, "error": "Companion-initiated actions cannot self-approve remotely; approve on the laptop."}), 403
        perm["approved"] = approved
        perm["event"].set()
    return jsonify({"success": True, "approved": approved})


@app.route("/api/tasks", methods=["GET"])
def api_tasks():
    active_conv = db.get_pref("active_conversation_id", "")
    msgs = db.get_conversation_messages(active_conv, limit=100) if active_conv else db.get_recent_messages(40)
    return jsonify({
        "tasks": db.get_recent_tasks(50),
        "messages": msgs,
        "conversations": db.list_conversations(limit=50),
        "active_conversation_id": active_conv,
    })


@app.route("/api/reset", methods=["POST"])
def api_reset():
    """Start or reuse a fresh empty conversation cleanly WITHOUT deleting existing conversation history."""
    conv = db.find_reusable_empty_conversation()
    reused = bool(conv)
    if not conv:
        conv = db.create_conversation(title="New Chat")
    db.set_pref("active_conversation_id", conv["id"])
    return jsonify({"success": True, "conversation": conv, "reused": reused, "message": "Started new conversation."})


# ── Attachments & Artifacts ───────────────────────────────────────────────────

def _is_authorized_artifact_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
        ok, _ = backend.security.sandbox.validate_path(str(resolved), "open")
        return bool(ok)
    except Exception:
        return False


@app.route("/api/local_image", methods=["GET"])
def api_local_image():
    """Serve verified local images strictly inside sandboxed user roots (zero internet calls)."""
    raw_path = str(request.args.get("path") or "").strip()
    if not raw_path:
        return jsonify({"error": "Image path required"}), 400
    p = Path(raw_path)
    if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico"):
        return jsonify({"error": "Unsupported image file extension"}), 400
    if not _is_authorized_artifact_path(p) or not p.exists() or not p.is_file():
        return jsonify({"error": "Image not found or blocked by security sandbox"}), 403
    from flask import send_file
    return send_file(str(p.resolve()))


@app.route("/api/attachments", methods=["POST"])
def api_upload_attachment():
    from safety.companion_auth import is_direct_loopback_request

    raw_as_tpl = (
        request.args.get("as_template")
        or request.form.get("as_template")
        or (_json_body().get("as_template") if request.is_json else "")
    )
    as_template = str(raw_as_tpl or "").strip().lower() in ("1", "true", "yes")
    if as_template and not is_direct_loopback_request(request):
        return jsonify({"success": False, "error": "Importing templates requires direct local laptop access."}), 403
    upload_dir = TEMP_DIR / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for f in request.files.getlist("files"):
        if not f.filename:
            continue
        safe_name = Path(f.filename).name
        dst = upload_dir / f"{uuid.uuid4().hex[:6]}_{safe_name}"
        f.save(str(dst))
        rec = {"name": safe_name, "path": str(dst), "size": dst.stat().st_size}
        if dst.suffix.lower() in (".pptx", ".docx", ".pdf") and as_template:
            try:
                from core.template_intel import compile_template_blueprint
                tpl_dir = APP_DATA_DIR / "templates"
                tpl_dir.mkdir(parents=True, exist_ok=True)
                perm_p = tpl_dir / f"{uuid.uuid4().hex[:8]}_{safe_name}"
                shutil.copy2(dst, perm_p)
                bp = compile_template_blueprint(perm_p, name=Path(safe_name).stem)
                tid = db.save_template(name=bp["name"], doc_type=bp["doc_type"], file_path=str(perm_p), blueprint=bp)
                rec["template_id"] = tid
                rec["template_mode"] = bp.get("template_mode")
            except Exception as ex:
                rec["template_error"] = str(ex)
        saved.append(rec)
    return jsonify({"success": True, "files": saved})


@app.route("/api/templates", methods=["GET", "POST"])
def api_templates():
    from core.template_intel import DESIGNER_THEMES, compile_template_blueprint

    if request.method == "GET":
        doc_type = request.args.get("doc_type", "")
        return jsonify({
            "templates": db.list_templates(doc_type=doc_type),
            "designer_themes": [
                {"name": k, "label": v["label"], "polarity": v["polarity"], "accent_hex": v["accent_hex"]}
                for k, v in DESIGNER_THEMES.items()
            ],
        })

    tpl_dir = APP_DATA_DIR / "templates"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    json_data = _json_body()
    custom_name = str(request.form.get("name") or json_data.get("name") or "").strip()
    if "file" in request.files:
        f = request.files["file"]
        if not f.filename:
            return jsonify({"success": False, "error": "Empty filename"}), 400
        safe_name = Path(f.filename).name
        if Path(safe_name).suffix.lower() not in _ALLOWED_TEMPLATE_EXTS:
            return jsonify({"success": False, "error": "Unsupported template format (use .pptx, .docx, or .pdf)"}), 400
        dst = tpl_dir / f"{uuid.uuid4().hex[:8]}_{safe_name}"
        try:
            f.save(str(dst))
            bp = compile_template_blueprint(dst, name=custom_name or Path(safe_name).stem)
            tid = db.save_template(name=bp["name"], doc_type=bp["doc_type"], file_path=str(dst), blueprint=bp)
        except Exception as e:
            try:
                dst.unlink(missing_ok=True)
            except OSError:
                pass
            return jsonify({"success": False, "error": f"Failed to import template: {e}"}), 400
        return jsonify({"success": True, "template": db.get_template(tid)}), 201

    data = json_data
    src_path_raw = str(data.get("file_path") or "").strip()
    if not src_path_raw:
        return jsonify({"success": False, "error": "file or file_path is required"}), 400
    src_p = Path(src_path_raw)
    if src_p.suffix.lower() not in _ALLOWED_TEMPLATE_EXTS:
        return jsonify({"success": False, "error": "Unsupported template format (use .pptx, .docx, or .pdf)"}), 400
    ok_read, reason = backend.security.sandbox.validate_path(str(src_p), "read")
    if not ok_read or not src_p.is_file():
        return jsonify({"success": False, "error": reason or "Template file not found"}), 400
    dst = tpl_dir / f"{uuid.uuid4().hex[:8]}_{src_p.name}"
    try:
        shutil.copy2(src_p, dst)
        bp = compile_template_blueprint(dst, name=str(data.get("name") or src_p.stem))
        tid = db.save_template(name=bp["name"], doc_type=bp["doc_type"], file_path=str(dst), blueprint=bp)
    except Exception as e:
        try:
            dst.unlink(missing_ok=True)
        except OSError:
            pass
        return jsonify({"success": False, "error": f"Failed to import template: {e}"}), 400
    return jsonify({"success": True, "template": db.get_template(tid)}), 201


@app.route("/api/templates/<tpl_id>", methods=["GET", "DELETE"])
def api_template_detail(tpl_id: str):
    if request.method == "DELETE":
        rec = db.get_template(tpl_id)
        ok = db.delete_template(tpl_id)
        if ok and rec and rec.get("file_path"):
            try:
                Path(rec["file_path"]).unlink(missing_ok=True)
            except OSError:
                pass
        return jsonify({"success": ok}), (200 if ok else 404)
    rec = db.get_template(tpl_id)
    if not rec:
        return jsonify({"success": False, "error": "Template not found"}), 404
    return jsonify({"template": rec})


@app.route("/api/artifacts", methods=["GET"])
def api_artifacts():
    q = request.args.get("q", "")
    conv_id = request.args.get("conversation_id", "")
    project_id = request.args.get("project_id", "")
    return jsonify({"artifacts": db.list_artifacts(query=q, limit=100, conversation_id=conv_id, project_id=project_id)})


@app.route("/api/artifacts/<artifact_id>", methods=["DELETE", "PATCH"])
def api_artifact_delete(artifact_id: str):
    if request.method == "DELETE":
        ok = db.delete_artifact_record(artifact_id)
        return jsonify({"success": ok}), (200 if ok else 404)

    data = _json_body()
    if "project_id" in data or "bookmarked" in data:
        kw = {}
        if "project_id" in data:
            kw["project_id"] = str(data.get("project_id") or "")
        if "bookmarked" in data:
            kw["bookmarked"] = bool(data.get("bookmarked"))
        ok = db.update_artifact_meta(artifact_id, **kw)
        if not data.get("name"):
            return jsonify({"success": ok}), (200 if ok else 404)

    new_name = Path(str(data.get("name") or "").strip()).name
    if not new_name:
        return jsonify({"success": False, "error": "Valid filename is required"}), 400
    if _is_windows_reserved_name(new_name):
        return jsonify({"success": False, "error": f"'{new_name}' is a reserved Windows device name."}), 400
    art = _get_artifact_by_id(artifact_id)
    if not art:
        return jsonify({"success": False, "error": "Artifact not found"}), 404
    old_p = Path(art["file_path"])
    if not _is_authorized_artifact_path(old_p):
        return jsonify({"success": False, "error": "Access denied"}), 403
    if not old_p.exists() or not old_p.is_file():
        return jsonify({"success": False, "error": "Artifact file no longer exists on disk."}), 404
    if not new_name.lower().endswith(old_p.suffix.lower()) and old_p.suffix:
        new_name += old_p.suffix
    cleaned_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", new_name)
    if _is_windows_reserved_name(cleaned_name):
        return jsonify({"success": False, "error": f"'{cleaned_name}' is a reserved Windows device name."}), 400
    new_p = old_p.parent / cleaned_name
    if new_p.exists() and new_p != old_p:
        return jsonify({"success": False, "error": f"'{new_p.name}' already exists."}), 409
    try:
        old_p.rename(new_p)
        updated = db.rename_artifact_record(artifact_id, new_p.name, str(new_p))
        return jsonify({"success": True, "artifact": updated})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/messages/<int:message_id>/widget_state", methods=["PATCH"])
def api_message_widget_state(message_id: int):
    data = _json_body()
    widget_state = data.get("widget_state")
    if not isinstance(widget_state, dict):
        return jsonify({"success": False, "error": "widget_state must be a JSON object"}), 400
    ok = db.update_message_metadata(message_id, {"widget_state": widget_state})
    return jsonify({"success": ok}), (200 if ok else 404)


@app.route("/api/canvas/registry", methods=["GET"])
def api_canvas_registry():
    """Return ARIA's single authoritative component registry & schema capabilities."""
    return jsonify({"success": True, **get_public_component_registry()})


@app.route("/api/messages/render_ack", methods=["POST"])
def api_message_render_ack():
    """Confirm independent frontend DOM visual rendering status back to specific task/message."""
    data = _json_body()
    rendered = bool(data.get("rendered", False))
    component_count, cc_err = _safe_int(data.get("component_count", 0), default=0, min_val=0, field="component_count")
    if cc_err:
        return jsonify({"success": False, "error": cc_err}), 400
    raw_rendered_count = data.get("rendered_count")
    if raw_rendered_count is not None and str(raw_rendered_count).strip() != "":
        rendered_count, rc_err = _safe_int(raw_rendered_count, default=0, min_val=0, field="rendered_count")
        if rc_err:
            return jsonify({"success": False, "error": rc_err}), 400
    else:
        rendered_count = component_count if rendered else 0
    raw_comps_in = data.get("components")
    if raw_comps_in is not None and not isinstance(raw_comps_in, list):
        return jsonify({"success": False, "error": "components must be a list."}), 400
    raw_comps = [c for c in (raw_comps_in or [])[:16] if isinstance(c, dict)]
    raw_failed_in = data.get("failed_components")
    if raw_failed_in is not None and not isinstance(raw_failed_in, list):
        return jsonify({"success": False, "error": "failed_components must be a list."}), 400
    raw_failed = raw_failed_in or []
    failed_components: list[dict[str, str]] = []
    for fc in raw_failed[:8]:
        if isinstance(fc, dict):
            failed_components.append({"component_id": str(fc.get("component_id") or "")[:80], "error": str(fc.get("error") or "")[:240]})
        elif str(fc or "").strip():
            failed_components.append({"component_id": str(fc)[:80], "error": str(data.get("error") or "Component render failed")[:240]})
    expected_msg_id = data.get("message_id")
    if expected_msg_id is not None and str(expected_msg_id).strip() != "":
        msg_id_int, mid_err = _safe_int(expected_msg_id, default=0, min_val=0, field="message_id")
        if mid_err:
            return jsonify({"success": False, "error": mid_err}), 400
    else:
        msg_id_int = None
    err = str(data.get("error") or "")[:300]
    task_id = str(data.get("task_id") or "").strip()
    conversation_id = str(data.get("conversation_id") or "").strip()

    if raw_comps:
        comp_failed = [
            {"component_id": str(c.get("component_id") or "")[:80], "error": str(c.get("error") or "Render failed")[:240]}
            for c in raw_comps
            if c.get("rendered") is False or bool(c.get("error"))
        ]
        if comp_failed and not failed_components:
            failed_components = comp_failed
        component_count = max(component_count, len(raw_comps))
        rendered_count = sum(1 for c in raw_comps if c.get("rendered", True) and not c.get("error"))
        rendered = (len(comp_failed) == 0) and rendered_count >= len(raw_comps)
        if comp_failed and not err:
            err = "; ".join(f.get("error") or f"Failed {f.get('component_id')}" for f in comp_failed[:3])[:300]

    all_ok = bool(rendered) and not failed_components and not err
    has_partial = (not all_ok) and rendered_count > 0 and component_count > rendered_count

    if msg_id_int is not None and conversation_id:
        existing_conv_id = db.get_message_conversation_id(msg_id_int)
        if existing_conv_id is not None and str(existing_conv_id) != conversation_id:
            return jsonify({"success": False, "error": "Mismatched conversation_id for message render acknowledgment."}), 409

    updated_ver: dict[str, Any] | None = None
    if task_id:
        t = task_manager.get_task(task_id)
        if t:
            with t._lock:
                if conversation_id and t.conversation_id and str(t.conversation_id) != conversation_id:
                    return jsonify({"success": False, "error": "Mismatched conversation_id for task render acknowledgment."}), 409
                bound_msg_id = t.verification.get("message_id")
                if bound_msg_id and msg_id_int and str(bound_msg_id) != str(msg_id_int):
                    return jsonify({"success": False, "error": "Mismatched message_id for task render acknowledgment."}), 409
                if msg_id_int and not bound_msg_id:
                    t.verification["message_id"] = msg_id_int
                t.verification["early_render_ack"] = {
                    "rendered": all_ok,
                    "component_count": component_count,
                    "rendered_count": rendered_count,
                    "failed_components": failed_components,
                    "components": {str(c.get("component_id") or i): c for i, c in enumerate(raw_comps)},
                    "error": err,
                    "timestamp": round(time.time(), 3),
                }
                t.verification["frontend_rendered"] = all_ok
                t.verification["frontend_component_count"] = component_count
                t.verification["frontend_rendered_count"] = rendered_count
                if failed_components:
                    t.verification["failed_components"] = failed_components
                if err:
                    t.verification["frontend_render_error"] = err
                if all_ok and component_count > 0:
                    t.verification["delivery_stage"] = "rendered_confirmed"
                    t.verification["frontend_render_error"] = ""
                    t.verification["failed_components"] = []
                elif not all_ok and (t.completed_at or t.state in TERMINAL_TASK_STATES):
                    t.verification["verified"] = False
                    t.verification["overall_status"] = "partial" if has_partial else "failed"
                    t.verification["verified_basis"] = "unverified" if has_partial else "failed"
                    t.verification["delivery_stage"] = "render_failed"
                    t.verification["summary"] = (
                        f"Rendered {rendered_count}/{component_count} visual components ({err or 'partial render failure'})."
                        if has_partial
                        else f"Frontend rendering failed: {err or 'visual component failed to mount in ARIA Canvas.'}"
                    )
                    for o in t.verification.get("outcomes") or []:
                        if str(o.get("key") or "") == "visual_rendered":
                            o["status"] = "partial" if has_partial else "failed"
                            o["detail"] = err or "Frontend failed to render all visual components cleanly in ARIA Canvas."
                    t.state = TaskState.PARTIALLY_COMPLETED if has_partial else TaskState.FAILED
                    t.current_operation = "Partially Completed" if has_partial else "Failed"
                    t.error = err or "Frontend visual rendering failed"
                    if t.conversation_id:
                        db.update_conversation(t.conversation_id, status=t.state, bump_activity=False)
                updated_ver = dict(t.verification)
                if t.completed_at or t.state in TERMINAL_TASK_STATES:
                    db.save_task_record(
                        task_id=t.task_id,
                        conversation_id=t.conversation_id,
                        command=t.command,
                        status=t.state,
                        current_operation=t.current_operation,
                        profile=t.profile,
                        model=t.model_used,
                        plan=list(t.plan),
                        summary=str(updated_ver.get("summary") or ""),
                        final_output=t.final_output,
                        error=t.error or "",
                        verification=updated_ver,
                        timings=dict(t.timings),
                        duration_ms=int(t.timings.get("total_ms", 0) or 0),
                        completed_at=t.completed_at,
                    )

    db_res = db.reconcile_render_ack(
        message_id=msg_id_int,
        rendered=all_ok,
        component_count=component_count,
        rendered_count=rendered_count,
        failed_components=failed_components,
        components=raw_comps,
        error=err,
        task_id=task_id,
        conversation_id=conversation_id,
    )
    if db_res.get("reason") == "conversation_mismatch":
        return jsonify({"success": False, "error": "Mismatched conversation_id for message render acknowledgment."}), 409
    if not updated_ver and db_res.get("verification"):
        updated_ver = db_res["verification"]
        eff_tid = db_res.get("task_id") or task_id
        eff_cid = db_res.get("conversation_id") or conversation_id
        if eff_tid and updated_ver:
            t_rec = db.get_task_record(eff_tid)
            if t_rec:
                new_status = TaskState.PARTIALLY_COMPLETED if (not all_ok and has_partial) else (TaskState.FAILED if not all_ok else t_rec["status"])
                db.save_task_record(
                    task_id=eff_tid,
                    conversation_id=t_rec.get("conversation_id") or eff_cid,
                    command=t_rec.get("command") or "",
                    status=new_status,
                    current_operation="Failed" if new_status == TaskState.FAILED else ("Partially Completed" if new_status == TaskState.PARTIALLY_COMPLETED else t_rec.get("current_operation", "Completed")),
                    profile=t_rec.get("profile") or "balanced",
                    model=t_rec.get("model") or "",
                    summary=str(updated_ver.get("summary") or t_rec.get("summary") or ""),
                    final_output=t_rec.get("final_output") or "",
                    error=err or ("" if all_ok else t_rec.get("error") or ""),
                    verification=updated_ver,
                    completed_at=t_rec.get("completed_at") or time.time(),
                )
                if eff_cid and not all_ok:
                    db.update_conversation(eff_cid, status=new_status, bump_activity=False)

    return jsonify({
        "success": bool(db_res.get("ok") or updated_ver is not None),
        "rendered": all_ok,
        "component_count": component_count,
        "rendered_count": rendered_count,
        "failed_components": failed_components,
        "verification": updated_ver,
    })


@app.route("/api/code/save", methods=["POST"])
def api_code_save():
    data = _json_body()
    code = str(data.get("code") or "")
    lang = str(data.get("language") or "txt").lower().strip()
    ext_map = {
        "python": ".py", "py": ".py",
        "c": ".c",
        "cpp": ".cpp", "c++": ".cpp", "cc": ".cpp", "cxx": ".cpp",
        "java": ".java",
        "javascript": ".js", "js": ".js", "mjs": ".mjs",
        "typescript": ".ts", "ts": ".ts", "tsx": ".tsx", "jsx": ".jsx",
        "json": ".json",
        "bash": ".sh", "sh": ".sh", "shell": ".sh",
        "powershell": ".ps1", "ps1": ".ps1", "pwsh": ".ps1",
        "sql": ".sql",
        "markdown": ".md", "md": ".md",
        "xml": ".xml",
        "yaml": ".yaml", "yml": ".yml",
        "go": ".go", "golang": ".go",
        "rust": ".rs", "rs": ".rs",
        "html": ".html", "htm": ".html",
        "css": ".css",
        "toml": ".toml",
        "ini": ".ini",
        "txt": ".txt", "text": ".txt",
    }
    known_exts = set(ext_map.values()) | {".csv", ".log", ".bat", ".cmd", ".svg"}
    ext = ext_map.get(lang, ".txt")
    raw_name = Path(str(data.get("filename") or f"snippet_{uuid.uuid4().hex[:6]}{ext}").strip()).name
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_name)
    if _is_windows_reserved_name(safe_name):
        return jsonify({"success": False, "error": f"'{safe_name}' is a reserved Windows device name."}), 400
    cur_ext = Path(safe_name).suffix.lower()
    if not cur_ext or (cur_ext not in known_exts and not safe_name.lower().endswith(ext)):
        safe_name += ext
    from config import WORKSPACE_DIR
    dst = backend.security.sandbox.resolve_safe_path(safe_name, default_dir=WORKSPACE_DIR)
    existed = dst.exists() and dst.is_file()
    bak = ""
    if existed:
        try:
            from safety.rollback import make_rollback_backup
            bak = make_rollback_backup(dst)
        except Exception as bak_exc:
            logger.debug(f"Rollback backup skipped for '{dst}': {bak_exc}", "SERVER")
            bak = ""
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(code, encoding="utf-8")
    try:
        db.log_file_op(
            "overwrite" if existed else "create",
            str(dst),
            backup_path=bak,
            reversible=(not existed) or bool(bak),
            detail=f"Saved code snippet {dst.name}",
        )
    except Exception as op_exc:
        logger.debug(f"Could not log file op for '{dst}': {op_exc}", "SERVER")
    return jsonify({"success": True, "file_path": str(dst), "filename": dst.name})


@app.route("/api/code/run", methods=["POST"])
def api_code_run():
    """Execute Python/C/C++ code snippet directly inside the security-gated workspace sandbox."""
    from safety.security import PermissionLevel
    from tools.code_runner import CodeRunnerTool

    data = _json_body()
    code = str(data.get("code") or "")
    if not code.strip():
        return jsonify({"success": False, "error": "No source code provided."}), 400
    raw_args = data.get("args")
    if raw_args is not None and not isinstance(raw_args, list):
        return jsonify({"success": False, "error": "args must be a list."}), 400
    raw_lang = str(data.get("language") or "python").lower().strip()
    lang_map = {"py": "python", "python": "python", "c": "c", "c++": "cpp", "cpp": "cpp", "ps1": "powershell", "powershell": "powershell"}
    lang = lang_map.get(raw_lang, "")
    if not lang:
        return jsonify({"success": False, "unsupported": True, "error": f"Direct sandbox execution supports Python, C, C++, and PowerShell (got '{raw_lang}')."}), 400

    confirmed = bool(data.get("confirmed", False))
    vr = backend.security.validate_tool_call(
        "code_runner",
        {"language": lang, "code": code, "stdin": data.get("stdin"), "args": raw_args},
    )
    if vr.permission == PermissionLevel.BLOCK or not vr.allowed:
        return jsonify({"success": False, "blocked": True, "error": vr.reason or "Blocked by security policy."}), 403
    if vr.permission == PermissionLevel.ASK and not confirmed:
        return jsonify({
            "success": False,
            "requires_approval": True,
            "reason": vr.reason or "Confirm executing code snippet inside sandbox",
            "risk_level": vr.risk_level,
        })

    runner = CodeRunnerTool(backend.security.sandbox)
    ext_map = {"python": ".py", "c": ".c", "cpp": ".cpp", "powershell": ".ps1"}
    raw_name = str(data.get("filename") or "").strip()
    if raw_name:
        raw_name = Path(raw_name).name
    else:
        raw_name = f"aria_snippet_{uuid.uuid4().hex[:6]}{ext_map[lang]}"
    res = runner.execute({
        "language": lang,
        "code": code,
        "script_name": raw_name,
        "stdin": data.get("stdin"),
        "args": raw_args,
    })
    db.log_audit(
        "code_sandbox_run",
        f"{lang} ({raw_name})",
        "medium",
        "allowed" if res.success else "error",
        res.error or "Executed cleanly",
    )
    return jsonify({
        "success": bool(res.success),
        "language": lang,
        "output": res.output,
        "error": res.error,
        "verified": bool(res.verified),
        "data": res.data or {},
    })


@app.route("/api/artifacts/prune", methods=["POST"])
def api_artifacts_prune():
    removed = db.prune_missing_artifacts()
    return jsonify({"success": True, "removed": removed})


_SAFE_ARTIFACT_OPEN_EXTS = frozenset({
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt",
    ".csv", ".txt", ".md", ".rtf", ".png", ".jpg", ".jpeg",
    ".webp", ".svg", ".gif", ".bmp", ".json",
})
_BLOCKED_EXEC_EXTS = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".psm1", ".psd1", ".vbs", ".vbe",
    ".js", ".jse", ".mjs", ".cjs", ".msi", ".msp", ".scr", ".hta",
    ".lnk", ".reg", ".com", ".pif", ".py", ".pyw", ".dll", ".sys",
    ".wsf", ".wsh", ".jar", ".sh", ".html", ".htm",
})


@app.route("/api/artifacts/open", methods=["POST"])
def api_artifact_open():
    data = _json_body()
    path = Path(str(data.get("file_path") or ""))
    ext = path.suffix.lower()
    if ext in _BLOCKED_EXEC_EXTS or ext not in _SAFE_ARTIFACT_OPEN_EXTS:
        return jsonify({"success": False, "error": f"Opening '{ext or 'unknown'}' files is blocked for security reasons."}), 403
    if not _is_authorized_artifact_path(path):
        return jsonify({"success": False, "error": "Access denied: path is outside authorized directories."}), 403
    if not path.is_file():
        return jsonify({"success": False, "error": "File no longer exists on disk."}), 404
    try:
        if sys.platform == "win32":
            os.startfile(str(path))
        else:
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.Popen([opener, str(path)], close_fds=True)
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/artifacts/reveal", methods=["POST"])
def api_artifact_reveal():
    data = _json_body()
    path = Path(str(data.get("file_path") or ""))
    if not _is_authorized_artifact_path(path):
        return jsonify({"success": False, "error": "Access denied: path is outside authorized directories."}), 403
    if not path.exists():
        return jsonify({"success": False, "error": "File not found."}), 404
    try:
        if sys.platform == "win32":
            flags = lifecycle_manager.create_breakaway_flags(0)
            try:
                subprocess.Popen(["explorer", "/select,", str(path)], close_fds=True, creationflags=flags)
            except OSError:
                subprocess.Popen(["explorer", "/select,", str(path)], close_fds=True)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)], close_fds=True)
        else:
            subprocess.Popen(["xdg-open", str(path.parent)], close_fds=True)
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/artifacts/download/<artifact_id>", methods=["GET"])
def api_artifact_download(artifact_id: str):
    art = _get_artifact_by_id(artifact_id)
    if not art:
        return jsonify({"success": False, "error": "Artifact not found"}), 404
    raw_fp = str(art.get("file_path") or "").strip()
    if ".." in Path(raw_fp).parts:
        return jsonify({"success": False, "error": "Access denied: invalid artifact path"}), 403
    p = Path(raw_fp)
    if not _is_authorized_artifact_path(p):
        return jsonify({"success": False, "error": "Access denied: outside sandbox"}), 403
    if not p.is_file():
        return jsonify({"success": False, "error": "File missing on disk"}), 404
    safe_dl = Path(art.get("name") or p.name).name
    return send_file(str(p.resolve()), as_attachment=True, download_name=safe_dl)


def _effective_request_port() -> int:
    host = str(request.host or "").strip()
    if "]:" in host:
        try:
            return int(host.rsplit("]:", 1)[1])
        except ValueError:
            pass
    elif ":" in host and not host.startswith("["):
        try:
            return int(host.rsplit(":", 1)[1])
        except ValueError:
            pass
    return int(_SERVER_CTRL.get("port") or SERVER_PORT)


@app.route("/api/companion/session", methods=["GET"])
def api_companion_session():
    """Safe session bootstrap check (no private data exposed, no failure rate-limit penalty)."""
    from safety.companion_auth import companion_auth, is_direct_loopback_request

    prefs = db.get_all_prefs()
    if is_direct_loopback_request(request):
        return jsonify({
            "authenticated": True,
            "is_loopback": True,
            "is_companion": False,
            "remote_access_enabled": bool(prefs.get("remote_access_enabled", False)),
            "device": None,
        })
    ok, info, _ = companion_auth.authorize_remote_request(request, db, record_failure=False)
    if ok:
        resp = make_response(jsonify({
            "authenticated": True,
            "is_loopback": False,
            "is_companion": True,
            "remote_access_enabled": True,
            "device": info.get("device"),
        }))
        if info.get("signed_cookie"):
            _set_persistent_companion_cookie(resp, str(info["signed_cookie"]), request)
        return resp
    return jsonify({
        "authenticated": False,
        "is_loopback": False,
        "is_companion": True,
        "remote_access_enabled": bool(prefs.get("remote_access_enabled", False)),
        "device": None,
    })


@app.route("/api/companion/logout", methods=["POST"])
def api_companion_logout():
    """Explicit mobile logout: revokes the calling device's persistent token and clears its cookie."""
    from safety.companion_auth import companion_auth

    g.companion_logout = True
    auth_info = getattr(g, "companion_auth", None) or {}
    dev = auth_info.get("device") if isinstance(auth_info, dict) else None
    if not dev:
        ok, info, _ = companion_auth.authorize_remote_request(request, db, record_failure=False)
        if ok:
            dev = info.get("device")
    revoked_id = ""
    if dev and dev.get("id"):
        if companion_auth.revoke_device(dev["id"], db):
            revoked_id = dev["id"]
            db.log_audit("SECURITY", "companion_logout", "low", "REVOKED", f"Mobile device logged out ({revoked_id})")
    resp = make_response(jsonify({"success": True, "revoked_device_id": revoked_id}))
    _clear_companion_cookie(resp, request)
    return resp


@app.route("/api/companion/info", methods=["GET"])
def api_companion_info():
    from safety.companion_auth import (
        check_companion_firewall_and_binding,
        is_direct_loopback_request,
        resolve_companion_endpoints,
    )

    prefs = db.get_all_prefs()
    same_net = bool(prefs.get("companion_same_network", True))
    remote_en = bool(prefs.get("remote_access_enabled", False))
    port = _effective_request_port()
    ep = resolve_companion_endpoints(
        port,
        preferred_mode=str(prefs.get("companion_mode", "")),
        same_network=same_net,
    )
    get_host = _SERVER_CTRL.get("get_host")
    listener_host = get_host() if callable(get_host) else SERVER_HOST
    expected_host = resolve_desired_bind_host(prefs)
    loopback = is_direct_loopback_request(request)
    force_fw = str(request.args.get("refresh") or "") in ("1", "true")
    connectivity = (
        check_companion_firewall_and_binding(
            port=port,
            listener_host=listener_host,
            expected_host=expected_host,
            same_network=same_net,
            remote_enabled=remote_en,
            tailscale_serve_active=bool((ep.get("tailscale") or {}).get("serve_active")),
            force_refresh=force_fw,
        )
        if loopback
        else {"status": "ok"}
    )
    return jsonify({
        "is_loopback": loopback,
        "remote_access_enabled": remote_en,
        "companion_same_network": same_net,
        "remote_screen_peek_enabled": bool(prefs.get("remote_screen_peek_enabled", False)),
        "companion_mode": str(prefs.get("companion_mode", "tailscale_serve")),
        "tailscale": ep["tailscale"],
        "lan_ip": ep["lan_ip"],
        "lan_url": ep["lan_url"],
        "tailscale_url": ep["tailscale_url"],
        "preferred_base_url": ep["preferred_base_url"],
        "active_transport": ep["active_transport"],
        "network_note": ep["network_note"],
        "listener_host": listener_host,
        "expected_host": expected_host,
        "connectivity": connectivity,
        "paired_devices": db.list_paired_devices() if loopback else [],
    })


@app.route("/api/companion/pair/create", methods=["POST"])
def api_companion_pair_create():
    from safety.companion_auth import (
        _is_loopback_url,
        check_companion_firewall_and_binding,
        companion_auth,
        is_direct_loopback_request,
        resolve_companion_endpoints,
    )

    if not is_direct_loopback_request(request):
        return jsonify({"error": "Pairing codes can only be generated locally on the laptop."}), 403
    data = _json_body()
    prefs = db.get_all_prefs()
    if not prefs.get("remote_access_enabled", False):
        prefs = db.update_prefs({"remote_access_enabled": True})
    same_net = bool(prefs.get("companion_same_network", True))
    port = _effective_request_port()
    ep = resolve_companion_endpoints(
        port,
        preferred_mode=str(data.get("transport") or prefs.get("companion_mode", "")),
        same_network=same_net,
    )
    _sync_server_listener_binding()

    req_base = str(data.get("base_url") or "").strip().rstrip("/")
    if req_base and not _is_loopback_url(req_base):
        parsed_base = urlparse(req_base)
        host = (parsed_base.hostname or "").strip().lower()
        if (
            parsed_base.scheme not in ("http", "https")
            or not host
            or "@" in parsed_base.netloc
            or parsed_base.query
            or parsed_base.fragment
            or any(c.isspace() for c in req_base)
        ):
            return jsonify({"success": False, "error": "Invalid companion base_url (must be an http/https origin)."}), 400
        ts_host = (urlparse(str(ep.get("tailscale_url") or "")).hostname or "").strip().lower()
        lan_ip = str(ep.get("lan_ip") or "").strip().lower()
        trusted = (host == lan_ip and bool(lan_ip)) or (host == ts_host and bool(ts_host)) or host.endswith(".ts.net")
        if not trusted:
            try:
                ip_obj = ipaddress.ip_address(host)
                trusted = bool(ip_obj.is_private or ip_obj.is_link_local)
            except ValueError:
                trusted = False
        if not trusted:
            return jsonify({"success": False, "error": "Untrusted base_url host (must match LAN IP or Tailscale DNS name)."}), 400
        chosen_base = f"{parsed_base.scheme}://{parsed_base.netloc}"
    else:
        chosen_base = ep["preferred_base_url"] or f"http://127.0.0.1:{port}"
    ch = companion_auth.create_pairing_challenge(
        chosen_base,
        device_label=str(data.get("device_label") or "Mobile Phone"),
    )
    get_host = _SERVER_CTRL.get("get_host")
    listener_host = get_host() if callable(get_host) else resolve_desired_bind_host(prefs)
    expected_host = resolve_desired_bind_host(prefs)
    connectivity = check_companion_firewall_and_binding(
        port=port,
        listener_host=listener_host,
        expected_host=expected_host,
        same_network=same_net,
        remote_enabled=True,
        tailscale_serve_active=bool((ep.get("tailscale") or {}).get("serve_active")),
    )
    return jsonify({
        "success": True,
        **ch,
        "lan_ip": ep["lan_ip"],
        "lan_url": ep["lan_url"],
        "tailscale_url": ep["tailscale_url"],
        "active_transport": ep["active_transport"],
        "network_note": ep["network_note"],
        "connectivity": connectivity,
    })


@app.route("/api/companion/pair/exchange", methods=["POST"])
def api_companion_pair_exchange():
    from safety.companion_auth import companion_auth, get_effective_client_ip

    prefs = db.get_all_prefs()
    if not prefs.get("remote_access_enabled", False):
        return jsonify({"success": False, "error": "Remote companion mode is disabled in laptop Settings."}), 403
    data = _json_body()
    ok, payload, status_code = companion_auth.exchange_pairing_code(
        code=str(data.get("code") or ""),
        client_ip=get_effective_client_ip(request),
        user_agent=request.headers.get("User-Agent", ""),
        device_name=str(data.get("device_name") or ""),
        db_obj=db,
    )
    if not ok:
        return jsonify({"success": False, **payload}), status_code
    resp = make_response(jsonify({"success": True, **payload}))
    _set_persistent_companion_cookie(resp, payload["cookie_token"], request)
    return resp


@app.route("/api/companion/devices", methods=["GET"])
def api_companion_devices():
    from safety.companion_auth import is_direct_loopback_request

    if not is_direct_loopback_request(request):
        return jsonify({"error": "Local laptop access required."}), 403
    return jsonify({"devices": db.list_paired_devices()})


@app.route("/api/companion/devices/<device_id>/revoke", methods=["POST"])
def api_companion_device_revoke(device_id: str):
    from safety.companion_auth import companion_auth, is_direct_loopback_request

    if not is_direct_loopback_request(request):
        return jsonify({"error": "Local laptop access required."}), 403
    ok = companion_auth.revoke_device(device_id, db)
    if ok:
        db.log_audit("SECURITY", "companion_revoke", "low", "REVOKED", f"Revoked paired device {device_id}")
    return jsonify({"success": ok}), (200 if ok else 404)


@app.route("/api/companion/devices/revoke_all", methods=["POST"])
def api_companion_devices_revoke_all():
    from safety.companion_auth import companion_auth, is_direct_loopback_request

    if not is_direct_loopback_request(request):
        return jsonify({"error": "Local laptop access required."}), 403
    cnt = companion_auth.revoke_all_devices(db)
    db.log_audit("SECURITY", "companion_revoke_all", "medium", "REVOKED", f"Revoked {cnt} paired device(s)")
    return jsonify({"success": True, "revoked_count": cnt})


@app.route("/api/companion/pending", methods=["GET"])
def api_companion_pending():
    active_task = task_manager.get_active_task()
    with backend._perm_lock:
        pending_items = list(backend._pending_permissions.items())
    pending = [
        {
            "id": k,
            "title": v.get("title", ""),
            "message": v.get("message", ""),
            "risk_level": v.get("risk_level", "high"),
            "task_id": v.get("task_id", ""),
        }
        for k, v in pending_items
    ]
    return jsonify({
        "is_executing": backend.is_executing,
        "active_task": active_task.to_dict() if active_task else None,
        "pending_permissions": pending,
        "screen_peek_enabled": bool(db.get_pref("remote_screen_peek_enabled", False)),
    })


@app.route("/api/companion/screen_peek", methods=["GET"])
def api_companion_screen_peek():
    from safety.companion_auth import capture_remote_screen_peek_jpeg, is_direct_loopback_request

    if not db.get_pref("remote_screen_peek_enabled", False):
        return jsonify({"error": "On-demand remote screen peek is disabled (opt-in inside Settings)."}), 403
    try:
        jpeg_bytes = capture_remote_screen_peek_jpeg(max_width=960)
        db.log_audit(
            "COMPANION",
            "screen_peek",
            "medium",
            "CAPTURED",
            f"On-demand screen peek served ({len(jpeg_bytes):,} bytes, loopback={is_direct_loopback_request(request)})",
        )
        return Response(jpeg_bytes, mimetype="image/jpeg", headers={"Cache-Control": "no-store, max-age=0"})
    except Exception as e:
        return jsonify({"error": f"Screen capture failed: {e}"}), 500


@app.route("/api/companion/events", methods=["GET"])
def api_companion_events():
    def _stream():
        q = backend.subscribe_companion()
        try:
            yield f"data: {json.dumps({'type': 'connected', 'is_executing': backend.is_executing}, default=str)}\n\n"
            while not lifecycle_manager.is_shutting_down:
                try:
                    evt = q.get(timeout=5.0)
                    yield f"data: {json.dumps(evt, default=str)}\n\n"
                except queue.Empty:
                    if lifecycle_manager.is_shutting_down:
                        return
                    yield ": keepalive\n\n"
        finally:
            backend.unsubscribe_companion(q)

    return Response(
        _stream(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/artifacts/preview/<artifact_id>", methods=["GET"])
def api_artifact_preview(artifact_id: str):
    art = _get_artifact_by_id(artifact_id)
    if not art:
        return jsonify({"success": False, "error": "Artifact not found"}), 404
    raw_fp = str(art.get("file_path") or "").strip()
    if ".." in Path(raw_fp).parts:
        return jsonify({"success": False, "error": "Access denied: invalid artifact path"}), 403
    p = Path(raw_fp)
    if not _is_authorized_artifact_path(p):
        return jsonify({"success": False, "error": "Access denied: outside authorized directories"}), 403
    if not p.is_file():
        return jsonify({"success": False, "error": "File missing on disk"}), 404

    ext = p.suffix.lower()
    try:
        if ext in (".txt", ".md", ".py", ".c", ".cpp", ".json", ".csv", ".log"):
            return jsonify({"success": True, "kind": "text", "content": p.read_text(encoding="utf-8", errors="replace")[:15000]})
        if ext == ".docx":
            import docx
            d = docx.Document(str(p))
            lines = [par.text for par in d.paragraphs if par.text.strip()]
            for t in d.tables:
                for row in t.rows:
                    lines.append(" | ".join(c.text.strip() for c in row.cells))
            return jsonify({"success": True, "kind": "text", "content": "\n\n".join(lines[:100])})
        if ext == ".pptx":
            import pptx
            prs = pptx.Presentation(str(p))
            slides = []
            for idx, sl in enumerate(prs.slides, 1):
                txt = [sh.text_frame.text.strip() for sh in sl.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
                slides.append(f"Slide {idx}:\n" + "\n".join(f"  {t}" for t in txt))
            return jsonify({"success": True, "kind": "text", "content": "\n\n".join(slides)})
        if ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(str(p), read_only=True, data_only=False)
            try:
                ws = wb.active
                rows = [" | ".join(str(c if c is not None else "") for c in r) for r in ws.iter_rows(max_row=40, values_only=True)] if ws is not None else []
            finally:
                wb.close()
            return jsonify({"success": True, "kind": "text", "content": "\n".join(rows)})
        if ext == ".pdf":
            import pypdf
            reader = pypdf.PdfReader(str(p))
            txt = "\n\n".join((pg.extract_text() or "")[:2000] for pg in reader.pages[:6])
            return jsonify({"success": True, "kind": "text", "content": txt})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500
    return jsonify({"success": True, "kind": "metadata", "content": f"File: {p.name} ({p.stat().st_size:,} bytes)"})


# ── Models, Profiles, Settings & Storage Management ───────────────────────────

@app.route("/api/models", methods=["GET"])
def api_models():
    models = backend.inference.get_installed_models_detailed(force_refresh=True)
    _, active = backend.inference.get_preferred_info()
    eff_profile, cfg, _ = backend.inference.get_profile_config()
    eff_model = backend.inference.select_runtime_model(cfg)
    return jsonify({
        "online": backend.inference.is_online(force_refresh=True),
        "active_model": active,
        "effective_model": eff_model,
        "effective_profile": eff_profile,
        "models": [m["name"] for m in models],
        "models_detailed": models,
        "loaded_models": backend.inference.get_loaded_models(),
    })


@app.route("/api/models/unload", methods=["POST"])
def api_models_unload():
    if backend.is_executing:
        return jsonify({"success": False, "error": "Cannot unload model while a task is actively running."}), 409
    unloaded = backend.inference.unload_idle_models()
    return jsonify({"success": True, "unloaded": unloaded})


@app.route("/api/models/pull", methods=["POST"])
def api_models_pull():
    data = _json_body()
    model = str(data.get("model") or "").strip()
    if not model:
        return jsonify({"success": False, "error": "Model name required"}), 400
    ok, msg = OllamaClient.pull_model(model)
    backend.inference.get_installed_models_detailed(force_refresh=True)
    return jsonify({"success": ok, "message": msg}), (200 if ok else 500)


@app.route("/api/models/delete", methods=["POST"])
def api_models_delete():
    data = _json_body()
    model = str(data.get("model") or "").strip()
    if not model:
        return jsonify({"success": False, "error": "Model name required"}), 400
    with backend._exec_lock:
        if backend.is_executing:
            return jsonify({"success": False, "error": "Cannot delete a model while a task is actively running."}), 409
    _, active = backend.inference.get_preferred_info()
    if model == active:
        return jsonify({"success": False, "error": "Cannot delete the currently active primary model."}), 400
    ok, msg = OllamaClient.delete_model(model)
    backend.inference.get_installed_models_detailed(force_refresh=True)
    return jsonify({"success": ok, "message": msg}), (200 if ok else 500)


@app.route("/api/test_connection", methods=["POST"])
def api_test_connection():
    if backend.is_executing:
        return jsonify({"success": False, "error": "Inference busy with active task. Wait or stop first."}), 409
    data = _json_body()
    model = str(data.get("model") or backend.inference.get_preferred_info()[1]).strip()
    if not backend.inference.is_online(force_refresh=True):
        backend._ensure_ollama_running(start_if_needed=True)
    client = OllamaClient("ollama", model)
    client.initialize()
    t0 = time.perf_counter()
    resp = client.generate("Reply with exactly: SYSTEM READY", "Test assistant.", max_tokens=20, think=False)
    dt = round(time.perf_counter() - t0, 2)
    client.close()
    if resp.success:
        return jsonify({"success": True, "message": f"Model '{model}' responded in {dt}s ({resp.tokens_per_sec} tok/s)", "latency_s": dt})
    return jsonify({"success": False, "error": resp.error}), 502


@app.route("/api/settings", methods=["GET"])
def api_get_settings():
    prefs = db.get_all_prefs()
    prefs["remote_token_configured"] = bool(db.get_secret("remote_token", ""))
    prefs["pexels_api_key_configured"] = bool(db.get_secret("pexels_api_key", ""))
    prefs["unsplash_api_key_configured"] = bool(db.get_secret("unsplash_api_key", ""))
    prefs["models_detailed"] = backend.inference.get_installed_models_detailed()
    prefs["profiles"] = PERFORMANCE_PROFILES
    prefs.setdefault("idle_unload_seconds", 180)
    prefs.setdefault("auto_gpu_yield", True)
    prefs.setdefault("browser_cdp_enabled", False)
    prefs.setdefault("browser_cdp_url", "http://127.0.0.1:9222")
    prefs.setdefault("auto_start_dependencies", True)
    prefs.setdefault("stop_owned_dependencies_on_exit", True)
    prefs.setdefault("keep_ollama_running", False)
    prefs.setdefault("stop_ollama_on_exit", True)
    prefs.setdefault("manage_everything_lifecycle", True)
    prefs.setdefault("everything_enabled", True)
    prefs.setdefault("start_everything_with_aria", False)
    prefs.setdefault("manage_optional_services", True)
    prefs.setdefault("auto_reclaim_idle_resources", True)
    prefs.setdefault("control_mode", "isolated")
    prefs.setdefault("in_app_control_hud", True)
    prefs.setdefault("desktop_hud_enabled", True)
    prefs.setdefault("web_search_enabled", False)
    prefs.setdefault("web_search_images", True)
    return jsonify(prefs)


@app.route("/api/settings", methods=["POST"])
def api_update_settings():
    raw_bytes = request.get_data(cache=True) or b""
    if raw_bytes.strip():
        try:
            parsed_body = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            logger.debug(f"Rejected invalid JSON on /api/settings: {exc}", "SERVER")
            return jsonify({"success": False, "error": "Invalid JSON body."}), 400
        if not isinstance(parsed_body, dict):
            return jsonify({"success": False, "error": "Settings payload must be a JSON object."}), 400
        raw_data = dict(parsed_body)
    else:
        raw_data = dict(_json_body())
    secret_changed = False
    for secret_key in ("remote_token", "pexels_api_key", "unsplash_api_key"):
        if secret_key in raw_data:
            raw_val = raw_data.pop(secret_key)
            val = "" if raw_val is None else str(raw_val).strip()
            if val:
                db.set_secret(secret_key, val)
            else:
                db.delete_secret(secret_key)
            secret_changed = True
    if raw_data.pop("clear_remote_token", False):
        db.delete_secret("remote_token")
        secret_changed = True
    generated_token = ""
    if raw_data.pop("generate_remote_token", False):
        generated_token = secrets.token_urlsafe(24)
        db.set_secret("remote_token", generated_token)
        secret_changed = True

    unknown_keys = sorted(k for k in raw_data.keys() if k not in _ALLOWED_PREF_KEYS)
    data = {k: v for k, v in raw_data.items() if k in _ALLOWED_PREF_KEYS}
    if unknown_keys and not data and not secret_changed:
        return jsonify({"success": False, "error": f"Unsupported setting key(s): {', '.join(unknown_keys)}"}), 400

    if "keep_ollama_running" in data and "stop_ollama_on_exit" not in data:
        data["stop_ollama_on_exit"] = not bool(data["keep_ollama_running"])
    elif "stop_ollama_on_exit" in data and "keep_ollama_running" not in data:
        data["keep_ollama_running"] = not bool(data["stop_ollama_on_exit"])
    if "browser_cdp_url" in data and str(data.get("browser_cdp_url") or "").strip():
        from tools.browser_control import sanitize_loopback_cdp_url

        clean_cdp = sanitize_loopback_cdp_url(str(data.get("browser_cdp_url") or ""))
        if not clean_cdp:
            return jsonify({"success": False, "error": "browser_cdp_url must point strictly to localhost/127.0.0.1."}), 400
        data["browser_cdp_url"] = clean_cdp

    updated = db.update_prefs(data) if data else db.get_all_prefs()
    if data.get("model"):
        target_model = str(data["model"]).strip()
        _, prev_model = backend.inference.get_preferred_info()
        changed_model = target_model != prev_model
        backend.inference.set_preferred("ollama", target_model)
        if changed_model and not backend.is_executing:
            # Release previous resident model weights asynchronously so 4B <-> 9B switches stay VRAM-safe
            threading.Thread(
                target=lambda: backend.inference.unload_idle_models(),
                daemon=True,
                name="ARIA-Model-Switch-Unload",
            ).start()
    if data.get("performance_profile") or "auto_adapt_profile" in data:
        backend.inference.set_profile(
            str(updated.get("performance_profile", "balanced")),
            auto_adapt=bool(updated.get("auto_adapt_profile", True)),
        )
    if "global_hotkey_enabled" in data or "global_hotkey" in data:
        hk_res = backend.hotkey_mgr.apply_config(
            bool(updated.get("global_hotkey_enabled", False)),
            str(updated.get("global_hotkey", "Alt+Space")),
        )
        updated["global_hotkey"] = hk_res["hotkey"]
        db.set_pref("global_hotkey", hk_res["hotkey"])
    if "mcp_enabled" in data:
        backend.mcp_mgr.sync_with_registry(db, backend.tools, mcp_enabled=bool(updated.get("mcp_enabled", False)))
    lifecycle_manager.configure_from_prefs(updated)
    if "everything_enabled" in data and not bool(updated.get("everything_enabled", True)):
        lifecycle_manager.stop_owned_everything(timeout_s=1.8)
    if (
        data.get("start_everything_with_aria") is True
        and bool(updated.get("everything_enabled", True))
        and bool(updated.get("manage_everything_lifecycle", True))
    ):
        fm = backend.tools.get_tool("file_manager")
        if fm and hasattr(fm, "ensure_everything_ready"):
            threading.Thread(
                target=lambda: fm.ensure_everything_ready(wait_timeout_s=2.0),
                daemon=True,
                name="ARIA-Everything-Warmup",
            ).start()
    if "remote_access_enabled" in data or "companion_mode" in data or "companion_same_network" in data:
        _sync_server_listener_binding()
    resp_body: dict[str, Any] = {"success": True, "settings": updated}
    if generated_token:
        resp_body["generated_token"] = generated_token
    if unknown_keys:
        resp_body["ignored_keys"] = unknown_keys
    return jsonify(resp_body)


@app.route("/api/storage", methods=["GET"])
def api_storage():
    return jsonify({
        "breakdown": hardware_monitor.get_storage_breakdown(force_refresh=True),
        "models": backend.inference.get_installed_models_detailed(force_refresh=True),
        "paths": {
            "app_data": str(APP_DATA_DIR),
            "logs": str(LOGS_DIR),
            "temp": str(TEMP_DIR),
            "cache": str(CACHE_DIR),
            "artifacts": str(ARTIFACTS_DIR),
        },
    })


@app.route("/api/storage/cleanup", methods=["POST"])
def api_storage_cleanup():
    data = _json_body()
    dry_run = bool(data.get("dry_run", True))
    raw_targets = data.get("targets")
    if raw_targets is not None and not isinstance(raw_targets, list):
        return jsonify({"success": False, "error": "targets must be a list."}), 400
    targets = raw_targets if raw_targets is not None else ["temp", "cache", "screenshots", "browser_cache", "pycache"]

    skip_walk_dirs = {".venv", "dist", "build", ".git", "node_modules"}
    pycache_dirs: list[tuple[Path, str]] = []
    if "pycache" in targets:
        try:
            for root_str, dirnames, _ in os.walk(PROJECT_DIR):
                dirnames[:] = [d for d in dirnames if d not in skip_walk_dirs]
                if "__pycache__" in dirnames:
                    pc_path = Path(root_str) / "__pycache__"
                    pycache_dirs.append((pc_path, "Python compiled bytecode cache"))
                    dirnames.remove("__pycache__")
        except OSError:
            pass

    candidates: list[dict[str, Any]] = []
    failed_count = 0
    target_dirs: dict[str, list[tuple[Path, str]]] = {
        "temp": [(TEMP_DIR, "Temporary scratch files")],
        "screenshots": [(SCREENSHOT_TEMP_DIR, "Temporary screenshots")],
        "cache": [(CACHE_DIR, "Application cache")],
        "browser_cache": [
            (BROWSER_PROFILE_DIR / "Default" / "Cache", "Chromium HTTP cache"),
            (BROWSER_PROFILE_DIR / "Default" / "Code Cache", "Chromium JS bytecode cache"),
            (BROWSER_PROFILE_DIR / "Default" / "GPUCache", "Chromium GPU shader cache"),
            (BROWSER_PROFILE_DIR / "GrShaderCache", "Chromium shader cache"),
            (BROWSER_PROFILE_DIR / "ShaderCache", "Chromium shader cache"),
        ],
        "pycache": pycache_dirs,
        "stale_builds": [(PROJECT_DIR / "build", "Intermediate PyInstaller build cache")],
    }
    now = time.time()
    try:
        protected_paths = db.get_referenced_attachment_paths()
    except Exception as prot_exc:
        logger.debug(f"Could not load protected attachment paths for cleanup: {prot_exc}", "SERVER")
        protected_paths = set()
    for t in targets:
        if not isinstance(t, str):
            continue
        for d, reason in target_dirs.get(t, []):
            if not d or not d.exists():
                continue
            try:
                walk_entries = list(os.walk(d, topdown=False))
            except OSError:
                continue
            for root_str, dirnames, filenames in walk_entries:
                root_p = Path(root_str)
                for fname in filenames:
                    p = root_p / fname
                    try:
                        if str(p.resolve()).lower() in protected_paths:
                            continue
                    except OSError:
                        pass
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if backend.is_executing and "uploads" in p.parts and (now - st.st_mtime) < 1800:
                        continue
                    sz = st.st_size
                    if dry_run:
                        candidates.append({"path": str(p), "size_bytes": sz, "category": t, "reason": reason})
                    else:
                        try:
                            p.unlink(missing_ok=True)
                            if not p.exists():
                                candidates.append({"path": str(p), "size_bytes": sz, "category": t, "reason": reason})
                            else:
                                failed_count += 1
                        except OSError as exc:
                            failed_count += 1
                            logger.debug(f"Cleanup skipped locked file '{p}': {exc}", "SERVER")
                if not dry_run:
                    for dn in dirnames:
                        try:
                            (root_p / dn).rmdir()
                        except OSError:
                            pass

    total_bytes = sum(c["size_bytes"] for c in candidates)
    return jsonify({
        "success": True,
        "dry_run": dry_run,
        "files_affected": len(candidates),
        "failed_count": failed_count,
        "reclaimed_mb": round(total_bytes / (1024 * 1024), 2),
        "preview": candidates[:50],
    })


# ── Persistent Memory, Workflows, Voice, Packs & Logs ─────────────────────────

@app.route("/api/memory", methods=["GET"])
def api_memory_list():
    q = request.args.get("q", "").strip()
    items = db.search_relevant_context(q, limit=50) if q else db.list_memories(200)
    return jsonify({"memories": items})


@app.route("/api/memory", methods=["POST"])
def api_memory_add():
    data = _json_body()
    key = str(data.get("key") or "").strip()
    content = str(data.get("content") or "").strip()
    cat = str(data.get("category") or "fact").strip()
    if not key or not content:
        return jsonify({"success": False, "error": "Both key and content are required"}), 400
    mid = db.add_memory(key, content, category=cat, source="user")
    return jsonify({"success": True, "id": mid})


@app.route("/api/memory/<int:memory_id>", methods=["PUT", "DELETE"])
def api_memory_item(memory_id: int):
    if request.method == "DELETE":
        ok = db.delete_memory(memory_id)
        return jsonify({"success": ok}), (200 if ok else 404)
    data = _json_body()
    key = str(data.get("key") or "").strip()
    content = str(data.get("content") or "").strip()
    cat = str(data.get("category") or "fact").strip()
    if not key or not content:
        return jsonify({"success": False, "error": "Both key and content are required"}), 400
    ok = db.update_memory(memory_id, key, content, cat)
    return jsonify({"success": ok}), (200 if ok else 404)


@app.route("/api/memory/export", methods=["GET"])
def api_memory_export():
    full = str(request.args.get("full", "")).strip().lower() in ("1", "true", "yes")
    if full:
        fn = getattr(db, "export_full_workspace_bundle", None)
        if callable(fn):
            return jsonify(fn())
    return jsonify(db.export_memory_bundle())


@app.route("/api/workspace/export", methods=["GET"])
def api_workspace_export():
    fn = getattr(db, "export_full_workspace_bundle", None)
    if callable(fn):
        return jsonify(fn())
    return jsonify(db.export_memory_bundle())


@app.route("/api/memory/clear", methods=["POST"])
def api_memory_clear():
    db.clear_all_memories()
    try:
        db.log_audit("MEMORY", "memory_clear", "medium", "CLEARED", "All saved memories cleared via /api/memory/clear (export backup recommended before clearing).")
    except Exception as aud_exc:
        logger.debug(f"Could not write memory_clear audit entry: {aud_exc}", "SERVER")
    return jsonify({"success": True})


@app.route("/api/workflows", methods=["GET", "POST"])
def api_workflows():
    if request.method == "GET":
        return jsonify({"workflows": db.list_workflows()})
    data = _json_body()
    name = str(data.get("name") or "").strip()
    desc = str(data.get("description") or "").strip()
    cmd = str(data.get("command_template") or "").strip()
    if not name or not cmd:
        return jsonify({"success": False, "error": "Workflow name and command template are required"}), 400
    steps = data.get("steps") if isinstance(data.get("steps"), list) else None
    params_schema = data.get("params_schema") if isinstance(data.get("params_schema"), list) else None
    trigger_pattern = str(data.get("trigger_pattern") or "").strip()
    wf = db.save_workflow(
        name, desc, cmd,
        steps=steps,
        params_schema=params_schema,
        trigger_pattern=trigger_pattern,
        auto_learned=False,
    )
    return jsonify({"success": True, "workflow": wf})


@app.route("/api/workflows/<wf_id>", methods=["DELETE"])
def api_workflow_delete(wf_id: str):
    ok = db.delete_workflow(wf_id)
    return jsonify({"success": ok}), (200 if ok else 404)


@app.route("/api/workflows/<wf_id>/run", methods=["POST"])
def api_workflow_prepare_run(wf_id: str):
    """Resolve parameterized template for a saved workflow cleanly before task dispatch."""
    wfs = {w.get("id"): w for w in db.list_workflows()}
    wf = wfs.get(wf_id)
    if not wf:
        return jsonify({"success": False, "error": "Workflow not found"}), 404
    data = _json_body()
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    cmd = str(wf.get("command_template") or "")
    if params:
        str_params = {str(k): str(v) for k, v in params.items()}
        keys_sorted = sorted(str_params.keys(), key=len, reverse=True)
        pattern = re.compile("|".join(re.escape("{" + k + "}") for k in keys_sorted))
        cmd = pattern.sub(lambda m: str_params[m.group(0)[1:-1]], cmd)
    return jsonify({"success": True, "workflow": wf, "command": cmd})


@app.route("/api/audit", methods=["GET"])
def api_audit():
    return jsonify({"entries": db.get_audit_log(100)})


@app.route("/api/onboarding/check", methods=["GET"])
def api_onboarding_check():
    hw = hardware_monitor.get_static_capabilities()
    live = hardware_monitor.get_live_metrics()
    models = backend.inference.get_installed_model_names(force_refresh=True)
    rec = "qwen3.5:4b" if live.get("gpu", {}).get("vram_total_mb", 0) >= 5500 else "qwen3.5:2b"
    return jsonify({
        "completed": bool(db.get_pref("onboarding_completed", False)),
        "hardware": hw,
        "live": live,
        "ollama_online": backend.inference.is_online(force_refresh=True),
        "installed_models": models,
        "recommended_model": rec,
        "recommended_profile": "balanced",
    })


@app.route("/api/onboarding/complete", methods=["POST"])
def api_onboarding_complete():
    db.set_pref("onboarding_completed", True)
    return jsonify({"success": True})


@app.route("/api/voice/status", methods=["GET"])
def api_voice_status():
    return jsonify(voice_manager.get_voice_status())


@app.route("/api/voice/record/start", methods=["POST"])
def api_voice_record_start():
    data = _json_body()
    raw_dev = data.get("device_index")
    if raw_dev is None or (isinstance(raw_dev, str) and not raw_dev.strip()):
        saved_dev = str(db.get_pref("voice_mic_device", "") or "").strip()
        if not saved_dev:
            dev = None
        else:
            dev, dev_err = _safe_int(saved_dev, default=0, min_val=0, field="voice_mic_device")
            if dev_err:
                return jsonify({"success": False, "error": dev_err}), 400
    else:
        dev, dev_err = _safe_int(raw_dev, default=0, min_val=0, field="device_index")
        if dev_err:
            return jsonify({"success": False, "error": dev_err}), 400
    if dev is not None:
        mics = voice_manager.list_microphones()
        if mics and not any(int(m.get("index", -1)) == dev for m in mics):
            return jsonify({"success": False, "error": f"Microphone device index {dev} is out of range or has no input channels."}), 400
    ok, msg = voice_manager.start_recording(device_index=dev)
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)


@app.route("/api/voice/record/stop", methods=["POST"])
def api_voice_record_stop():
    data = _json_body()
    ok, text = voice_manager.stop_and_transcribe(language=str(data.get("language") or "auto"))
    return jsonify({"success": ok, "text": text if ok else "", "error": "" if ok else text}), (200 if ok else 400)


@app.route("/api/voice/transcribe", methods=["POST"])
def api_voice_transcribe():
    audio = request.files.get("audio")
    if not audio:
        return jsonify({"success": False, "error": "No audio file provided."}), 400
    raw_audio = audio.read(_MAX_VOICE_UPLOAD_BYTES + 1)
    if len(raw_audio) > _MAX_VOICE_UPLOAD_BYTES:
        return jsonify({"success": False, "error": "Audio upload exceeds 25 MB limit."}), 413
    suffix = Path(audio.filename or "audio.webm").suffix or ".webm"
    ok, text = voice_manager.transcribe_audio_bytes(raw_audio, suffix=suffix, language=request.form.get("language", "auto"))
    return jsonify({"success": ok, "text": text if ok else "", "error": "" if ok else text}), (200 if ok else 400)


@app.route("/api/voice/speak", methods=["POST"])
def api_voice_speak():
    data = _json_body()
    voice_manager.speak(str(data.get("text") or ""), rate=data.get("rate"))
    return jsonify({"success": True})


@app.route("/api/voice/stop_speak", methods=["POST"])
def api_voice_stop_speak():
    voice_manager.stop_speaking()
    return jsonify({"success": True})


@app.route("/api/packs", methods=["GET"])
def api_packs():
    piper_installed = any(VOICE_MODELS_DIR.glob("*.onnx"))
    whisper_cached = any(VOICE_MODELS_DIR.glob("models--*"))
    return jsonify({
        "packs": [
            {
                "id": "voice-stt-base",
                "name": "Local Speech Recognition (Whisper Base INT8)",
                "size_mb": 145,
                "installed": whisper_cached,
                "description": "CPU INT8 multilingual (English + Hindi) push-to-talk transcription.",
            },
            {
                "id": "voice-tts-piper",
                "name": "Piper Neural Voice (en_US-lessac-medium)",
                "size_mb": 63,
                "installed": piper_installed,
                "description": "High-clarity local neural voice synthesis (Windows SAPI works without this).",
            },
        ]
    })


@app.route("/api/packs/install", methods=["POST"])
def api_pack_install():
    data = _json_body()
    pack_id = str(data.get("id") or "")
    try:
        if pack_id == "voice-stt-base":
            from faster_whisper import WhisperModel
            m = WhisperModel("base", device="cpu", compute_type="int8", download_root=str(VOICE_MODELS_DIR))
            del m
            return jsonify({"success": True, "message": "Whisper Base INT8 downloaded and ready."})
        if pack_id == "voice-tts-piper":
            if lifecycle_manager.is_shutting_down:
                return jsonify({"success": False, "error": "ARIA is shutting down."}), 503
            if IS_FROZEN:
                try:
                    import piper.download_voices as _piper_dl
                    if hasattr(_piper_dl, "download_voice"):
                        _piper_dl.download_voice("en_US-lessac-medium", VOICE_MODELS_DIR)
                        return jsonify({"success": True, "message": "Piper voice pack installed."})
                except Exception:
                    pass
                return jsonify({
                    "success": False,
                    "error": (
                        "Automatic Piper voice download is unavailable in the packaged desktop app. "
                        f"Place the voice .onnx and .onnx.json files directly inside {VOICE_MODELS_DIR} to enable neural voice playback, or use Windows built-in speech."
                    ),
                }), 400
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            proc = subprocess.Popen(
                [sys.executable, "-m", "piper.download_voices", "en_US-lessac-medium", "--data-dir", str(VOICE_MODELS_DIR)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=flags,
            )
            lifecycle_manager.register_process(proc, "piper-pack-install", category="voice", dependency_key="voice")
            try:
                stdout, stderr = proc.communicate(timeout=180)
                if proc.returncode != 0:
                    raise RuntimeError(stderr or stdout or f"Piper install exited with {proc.returncode}")
            except subprocess.TimeoutExpired:
                logger.warning("Piper pack installation timed out; killing pip/downloader process.", "SERVER")
                try:
                    proc.kill()
                    proc.wait(timeout=5.0)
                except Exception as kill_exc:
                    logger.debug(f"Failed killing timed-out Piper installer: {kill_exc}", "SERVER")
                return jsonify({"success": False, "error": "Piper voice pack installation timed out."}), 504
            finally:
                lifecycle_manager.unregister_process(proc)
            return jsonify({"success": True, "message": "Piper voice pack installed."})
        return jsonify({"success": False, "error": f"Unknown pack '{pack_id}'"}), 400
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/packs/remove", methods=["POST"])
def api_pack_remove():
    data = _json_body()
    pack_id = str(data.get("id") or "")
    if pack_id == "voice-stt-base":
        voice_manager.shutdown()
        for p in VOICE_MODELS_DIR.glob("models--*"):
            shutil.rmtree(p, ignore_errors=True)
        return jsonify({"success": True})
    if pack_id == "voice-tts-piper":
        for p in list(VOICE_MODELS_DIR.glob("*.onnx*")):
            p.unlink(missing_ok=True)
        return jsonify({"success": True})
    return jsonify({"success": False, "error": "Unknown pack"}), 400


_VAULT_ALLOWED_EXTS = {
    ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".css", ".html",
    ".json", ".csv", ".yml", ".yaml", ".pdf",
}
_VAULT_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache"}
_MAX_VAULT_FILE_BYTES = 10 * 1024 * 1024
_MAX_VAULT_FILES = 400


def _is_safe_vault_dir(p: Path) -> tuple[bool, str]:
    try:
        resolved = p.resolve()
    except Exception:
        return False, "Invalid folder path."
    if not resolved.exists() or not resolved.is_dir():
        return False, f"Folder not found: {p}"
    low = str(resolved).lower()
    blocked_prefixes = ("c:\\windows", "c:\\program files", "c:\\programdata")
    if any(low.startswith(bp) for bp in blocked_prefixes) or "\\.ssh" in low:
        return False, "System or credential folders cannot be indexed into the Knowledge Vault."
    return True, ""


def _index_vault_folder(folder_id: str, folder_path: str) -> dict[str, Any]:
    root = Path(folder_path)
    ok, err = _is_safe_vault_dir(root)
    if not ok:
        return {"indexed_files": 0, "skipped_files": 0, "error": err}

    existing_mtimes = db.get_vault_doc_mtimes(folder_id)
    indexed_files = 0
    skipped_files = 0
    seen_files = 0

    for cur_root, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _VAULT_SKIP_DIRS and not d.startswith(".")]
        for fname in files:
            if seen_files >= _MAX_VAULT_FILES:
                break
            fpath = Path(cur_root) / fname
            ext = fpath.suffix.lower()
            if ext not in _VAULT_ALLOWED_EXTS:
                continue
            seen_files += 1
            try:
                st = fpath.stat()
                if st.st_size == 0 or st.st_size > _MAX_VAULT_FILE_BYTES:
                    skipped_files += 1
                    continue
                if existing_mtimes.get(str(fpath)) == float(st.st_mtime):
                    skipped_files += 1
                    continue
                from core.document_intel import extract_plain_text_for_vault
                slices = extract_plain_text_for_vault(fpath)
                if slices:
                    for idx, txt in slices[:120]:
                        db.upsert_vault_doc(folder_id, str(fpath), fname, idx, float(st.st_mtime), txt[:32000])
                    indexed_files += 1
                else:
                    skipped_files += 1
            except Exception:
                skipped_files += 1
        if seen_files >= _MAX_VAULT_FILES:
            break

    total_docs = db.finalize_vault_folder_index(folder_id)
    return {"indexed_files": indexed_files, "skipped_files": skipped_files, "doc_count": total_docs, "error": ""}


def _atelier_file_backup(p: Path) -> str:
    try:
        from safety.rollback import make_rollback_backup
        if not p.exists() or not p.is_file() or p.stat().st_size > 2 * 1024 * 1024:
            return ""
        return make_rollback_backup(p)
    except Exception:
        return ""


@app.route("/api/conversations/<conv_id>/meta", methods=["PATCH", "POST"])
def api_conversation_meta(conv_id: str):
    conv = db.get_conversation(conv_id)
    if not conv:
        return jsonify({"success": False, "error": "Conversation not found"}), 404
    data = _json_body()
    updates: dict[str, Any] = {}
    if "pinned" in data:
        updates["pinned"] = bool(data.get("pinned"))
    if "archived" in data:
        updates["archived"] = bool(data.get("archived"))
    if "project_id" in data:
        updates["project_id"] = str(data.get("project_id") or "").strip()
    if "draft_text" in data:
        updates["draft_text"] = str(data.get("draft_text") or "")
    if "title" in data and str(data.get("title") or "").strip():
        updates["title"] = str(data["title"]).strip()
        updates["manual_title"] = True
    if "bump_activity" not in updates and set(updates.keys()).issubset({"draft_text", "pinned", "archived", "project_id"}):
        updates["bump_activity"] = False
    if updates:
        db.update_conversation(conv_id, **updates)
    return jsonify({"success": True, "conversation": db.get_conversation(conv_id)})


@app.route("/api/conversations/<conv_id>/branch", methods=["POST"])
def api_conversation_branch(conv_id: str):
    conv = db.get_conversation(conv_id)
    if not conv:
        return jsonify({"success": False, "error": "Conversation not found"}), 404
    data = _json_body()
    message_id, mid_err = _safe_int(data.get("message_id", 0), default=0, min_val=0, field="message_id")
    if mid_err:
        return jsonify({"success": False, "error": "Valid message_id is required."}), 400
    confirmed = bool(data.get("confirmed", False))

    msgs = conv.get("messages") or []
    side_effect_risk = False
    for m in msgs:
        if int(m.get("id") or 0) >= message_id:
            meta = m.get("metadata") or {}
            rmode = str(meta.get("response_mode") or "")
            acts = meta.get("activity") or []
            if rmode in ("action_completion", "artifact_completion") or any(
                k in str(acts).lower() for k in ("file_manager", "desktop_automation", "office_suite", "moved", "deleted", "created")
            ):
                side_effect_risk = True
                break

    if side_effect_risk and not confirmed:
        return jsonify({
            "success": False,
            "requires_confirmation": True,
            "warning": "This earlier turn or later steps involved file, desktop, or browser actions. Editing branches into a new conversation without undoing past OS/file changes.",
        })

    branched = db.branch_conversation(conv_id, before_message_id=message_id)
    if not branched:
        return jsonify({"success": False, "error": "Could not create branched conversation."}), 400
    db.set_pref("active_conversation_id", branched["id"])
    return jsonify({"success": True, "conversation": branched})


@app.route("/api/projects", methods=["GET", "POST"])
def api_projects():
    if request.method == "GET":
        include_archived = request.args.get("include_archived", "").lower() in ("1", "true")
        return jsonify({
            "projects": db.list_projects(include_archived=include_archived),
            "active_project_id": db.get_pref("active_project_id", ""),
        })
    data = _json_body()
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"success": False, "error": "Project name is required."}), 400
    proj = db.create_project(
        name=name,
        description=str(data.get("description") or "").strip(),
        context_note=str(data.get("context_note") or "").strip(),
        folder_path=str(data.get("folder_path") or "").strip(),
    )
    if data.get("activate", True):
        db.set_pref("active_project_id", proj["id"])
    return jsonify({"success": True, "project": proj})


@app.route("/api/projects/<project_id>", methods=["PATCH", "DELETE"])
def api_project_detail(project_id: str):
    if request.method == "DELETE":
        ok = db.delete_project(project_id)
        if not ok:
            return jsonify({"success": False, "error": "Project not found."}), 404
        if db.get_pref("active_project_id", "") == project_id:
            db.set_pref("active_project_id", "")
        return jsonify({"success": True})
    if not db.get_project(project_id):
        return jsonify({"success": False, "error": "Project not found."}), 404
    data = _json_body()
    if data.get("activate") is True:
        db.set_pref("active_project_id", project_id)
    elif data.get("activate") is False and db.get_pref("active_project_id", "") == project_id:
        db.set_pref("active_project_id", "")
    updates = {}
    for k in ("name", "description", "context_note", "folder_path", "archived"):
        if k in data:
            updates[k] = data[k]
    if updates:
        db.update_project(project_id, **updates)
    return jsonify({"success": True, "project": db.get_project(project_id), "active_project_id": db.get_pref("active_project_id", "")})


@app.route("/api/projects/active", methods=["POST"])
def api_project_active():
    data = _json_body()
    pid = str(data.get("project_id") or "").strip()
    if pid and not db.get_project(pid):
        return jsonify({"success": False, "error": "Project not found."}), 404
    db.set_pref("active_project_id", pid)
    return jsonify({"success": True, "active_project_id": pid})


@app.route("/api/bookmarks", methods=["GET", "POST"])
def api_bookmarks():
    if request.method == "GET":
        q = request.args.get("q", "").strip()
        kind = request.args.get("kind", "").strip()
        project_id = request.args.get("project_id", "").strip()
        return jsonify({"bookmarks": db.list_bookmarks(query=q, kind=kind, project_id=project_id)})
    data = _json_body()
    title = str(data.get("title") or "").strip() or "Saved Item"
    content = str(data.get("content") or "")
    msg_id, mid_err = _safe_int(data.get("message_id", 0), default=0, min_val=0, field="message_id")
    if mid_err:
        return jsonify({"success": False, "error": mid_err}), 400
    bm = db.add_bookmark(
        title=title,
        content=content,
        kind=str(data.get("kind") or "answer"),
        payload=data.get("payload") if isinstance(data.get("payload"), dict) else {},
        conversation_id=str(data.get("conversation_id") or ""),
        message_id=msg_id,
        project_id=str(data.get("project_id") or ""),
        tags=str(data.get("tags") or ""),
    )
    return jsonify({"success": True, "bookmark": bm})


@app.route("/api/bookmarks/<bookmark_id>", methods=["DELETE"])
def api_bookmark_delete(bookmark_id: str):
    ok = db.delete_bookmark(bookmark_id)
    return jsonify({"success": ok}), (200 if ok else 404)


def _resolve_studio_path(raw_path: str) -> Path:
    from config import WORKSPACE_DIR
    expanded = os.path.expandvars(os.path.expanduser(raw_path))
    p = Path(expanded)
    if not p.is_absolute():
        p = WORKSPACE_DIR / p
    return p.resolve()


@app.route("/api/artifacts/read_text", methods=["GET"])
def api_artifact_read_text():
    raw_path = request.args.get("path", "").strip()
    if not raw_path:
        return jsonify({"success": False, "error": "Path required."}), 400
    p = _resolve_studio_path(raw_path)
    ok, reason = backend.security.sandbox.validate_path(str(p), "read")
    if not ok and not _is_authorized_artifact_path(p):
        return jsonify({"success": False, "error": reason}), 403
    if not p.exists() or not p.is_file():
        return jsonify({"success": False, "error": "File not found."}), 404
    text_exts = {".txt", ".md", ".py", ".js", ".ts", ".html", ".css", ".json", ".csv", ".yml", ".yaml", ".svg"}
    if p.suffix.lower() not in text_exts:
        return jsonify({"success": False, "error": f"Preview editing not supported for binary {p.suffix or 'file'}."}), 400
    try:
        content = p.read_text(encoding="utf-8", errors="replace")[:250000]
        return jsonify({"success": True, "path": str(p), "name": p.name, "ext": p.suffix.lower(), "content": content})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/artifacts/save_text", methods=["POST"])
def api_artifact_save_text():
    data = _json_body()
    raw_path = str(data.get("path") or "").strip()
    content = str(data.get("content") or "")
    if not raw_path:
        return jsonify({"success": False, "error": "Path is required."}), 400
    p = _resolve_studio_path(raw_path)
    ok, reason = backend.security.sandbox.validate_path(str(p), "create")
    if not ok and not _is_authorized_artifact_path(p):
        return jsonify({"success": False, "error": reason}), 403
    try:
        existed = p.exists() and p.is_file()
        bak = _atelier_file_backup(p) if existed else ""
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        db.log_file_op(
            "overwrite" if existed else "create",
            str(p),
            backup_path=bak,
            reversible=(not existed) or bool(bak),
            detail=f"Studio edited {p.name}",
        )
        return jsonify({"success": True, "path": str(p), "size": p.stat().st_size})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/studio/revise_selection", methods=["POST"])
def api_studio_revise_selection():
    """Surgically revise ONLY a selected excerpt in Studio or a targeted slide/section on disk."""
    from safety.security import PermissionLevel

    data = _json_body()
    selection = str(data.get("selection") or "")
    instruction = str(data.get("instruction") or "").strip()
    before_ctx = str(data.get("before_context") or "")[-600:]
    after_ctx = str(data.get("after_context") or "")[:600]
    raw_path = str(data.get("file_path") or "").strip()
    raw_slide_num = data.get("slide_number")
    slide_num: int | None = None
    if raw_slide_num is not None and str(raw_slide_num).strip() != "":
        slide_num, sn_err = _safe_int(raw_slide_num, default=1, min_val=1, field="slide_number")
        if sn_err:
            return jsonify({"success": False, "error": sn_err}), 400
    section_title = str(data.get("section_title") or "").strip()
    confirmed = bool(data.get("confirmed", False))

    if not instruction:
        return jsonify({"success": False, "error": "Revision instruction is required."}), 400
    if not selection.strip() and not (raw_path and (slide_num or section_title)):
        return jsonify({"success": False, "error": "Select a passage/block in Studio or specify slide/section."}), 400

    # Targeted binary Office surgical edits when slide_number or section_title specified
    if raw_path and raw_path.lower().endswith(".pptx") and slide_num:
        tool_params = {
            "doc_type": "pptx",
            "filename": raw_path,
            "mode": "modify_slide",
            "slide_number": slide_num,
            "title": str(data.get("title") or f"Slide {slide_num}"),
            "content": selection.strip() or instruction,
        }
        vr = backend.security.validate_tool_call("office_suite", tool_params)
        if vr.permission == PermissionLevel.BLOCK or not vr.allowed:
            return jsonify({"success": False, "blocked": True, "error": vr.reason or "Blocked by security policy."}), 403
        if vr.permission == PermissionLevel.ASK and not confirmed:
            if task_manager.get_active_task() is not None or backend._companion_subs:
                approved = backend._ask_permission_web("Modify Presentation Slide", vr.reason or f"Modify slide {slide_num} in {Path(raw_path).name}?", vr.risk_level)
                if not approved:
                    return jsonify({"success": False, "error": "Slide modification denied by user."}), 403
            else:
                return jsonify({
                    "success": False,
                    "requires_approval": True,
                    "reason": vr.reason or f"Confirm modifying slide {slide_num} in {Path(raw_path).name}.",
                    "risk_level": vr.risk_level,
                }), 403
        from tools.office_suite import OfficeSuiteTool
        suite = OfficeSuiteTool(backend.security.sandbox)
        r = suite.execute(tool_params)
        out_text = str(r.output or "")
        return jsonify({"success": bool(r.success), "output": out_text, "revised_text": out_text, "error": r.error, "data": r.data or {}}), (200 if r.success else 500)

    if raw_path and raw_path.lower().endswith(".docx") and section_title:
        tool_params = {
            "doc_type": "docx",
            "filename": raw_path,
            "mode": "modify_section",
            "section_title": section_title,
            "content": selection.strip() or instruction,
        }
        vr = backend.security.validate_tool_call("office_suite", tool_params)
        if vr.permission == PermissionLevel.BLOCK or not vr.allowed:
            return jsonify({"success": False, "blocked": True, "error": vr.reason or "Blocked by security policy."}), 403
        if vr.permission == PermissionLevel.ASK and not confirmed:
            if task_manager.get_active_task() is not None or backend._companion_subs:
                approved = backend._ask_permission_web("Modify Document Section", vr.reason or f"Modify section '{section_title}' in {Path(raw_path).name}?", vr.risk_level)
                if not approved:
                    return jsonify({"success": False, "error": "Document modification denied by user."}), 403
            else:
                return jsonify({
                    "success": False,
                    "requires_approval": True,
                    "reason": vr.reason or f"Confirm modifying section '{section_title}' in {Path(raw_path).name}.",
                    "risk_level": vr.risk_level,
                }), 403
        from tools.office_suite import OfficeSuiteTool
        suite = OfficeSuiteTool(backend.security.sandbox)
        r = suite.execute(tool_params)
        out_text = str(r.output or "")
        return jsonify({"success": bool(r.success), "output": out_text, "revised_text": out_text, "error": r.error, "data": r.data or {}}), (200 if r.success else 500)

    with backend._exec_lock:
        if backend.is_executing:
            return jsonify({"success": False, "error": "Inference busy with active task. Wait or stop it first."}), 409
        backend.is_executing = True

    try:
        sys_p = (
            "You perform surgical in-place text/code/equation edits. Return ONLY the replacement text for the highlighted selection, "
            "preserving indentation, Markdown/LaTeX delimiters, and surrounding voice cleanly without repeating context or adding preambles."
        )
        prompt = (
            f"INSTRUCTION: {instruction}\n\n"
            + (f"PRECEDING CONTEXT (do not output):\n{before_ctx}\n\n" if before_ctx else "")
            + f"HIGHLIGHTED SELECTION TO REPLACE:\n<<<\n{selection}\n>>>\n\n"
            + (f"FOLLOWING CONTEXT (do not output):\n{after_ctx}\n\n" if after_ctx else "")
            + "Return ONLY the revised replacement for HIGHLIGHTED SELECTION."
        )
        resp = backend.inference.chat(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=sys_p,
            max_tokens=max(250, min(1400, len(selection) // 2 + 400)),
            think=False,
            requested_mode="quick",
        )
    finally:
        with backend._exec_lock:
            backend.is_executing = False
    if not resp.success:
        return jsonify({"success": False, "error": resp.error or "Surgical revision inference failed."}), 502
    revised = str(resp.text or "")
    for fence in ("```markdown", "```python", "```c", "```cpp", "```"):
        if revised.strip().startswith(fence) and "```" not in selection:
            lines_f = revised.strip().splitlines()
            if len(lines_f) >= 2 and lines_f[-1].strip() == "```":
                revised = "\n".join(lines_f[1:-1])
            break
    return jsonify({"success": True, "revised_text": revised, "tokens_used": resp.tokens_used})


@app.route("/api/vault/folders", methods=["GET", "POST"])
def api_vault_folders():
    from core.workspace_rag import index_workspace_folder, is_safe_workspace_folder

    if request.method == "GET":
        pid = request.args.get("project_id", "").strip()
        return jsonify({"folders": db.list_vault_folders(project_id=pid)})
    data = _json_body()
    raw_path = str(data.get("folder_path") or "").strip()
    label = str(data.get("label") or "").strip()
    pid = str(data.get("project_id") or "").strip()
    if not raw_path:
        return jsonify({"success": False, "error": "Folder path is required."}), 400
    p = Path(os.path.expandvars(os.path.expanduser(raw_path))).resolve()
    ok, err = is_safe_workspace_folder(p)
    if not ok:
        return jsonify({"success": False, "error": err}), 400
    folder = db.register_vault_folder(str(p), label=label or p.name, project_id=pid)
    stats = index_workspace_folder(folder["id"], str(p), db)
    folders = db.list_vault_folders(project_id=pid)
    updated = next((f for f in folders if f["id"] == folder["id"]), folder)
    if stats.get("error"):
        return jsonify({"success": False, "error": stats["error"], "folder": updated, "stats": stats}), 400
    return jsonify({"success": True, "folder": updated, "stats": stats})


@app.route("/api/vault/folders/<folder_id>/reindex", methods=["POST"])
def api_vault_reindex(folder_id: str):
    from core.workspace_rag import index_workspace_folder

    folders = {f["id"]: f for f in db.list_vault_folders()}
    f = folders.get(folder_id)
    if not f:
        return jsonify({"success": False, "error": "Vault folder not found."}), 404
    stats = index_workspace_folder(folder_id, f["folder_path"], db)
    if stats.get("error"):
        return jsonify({"success": False, "error": stats["error"], "stats": stats}), 400
    return jsonify({"success": True, "stats": stats})


@app.route("/api/vault/folders/<folder_id>", methods=["DELETE"])
def api_vault_delete(folder_id: str):
    ok = db.remove_vault_folder(folder_id)
    return jsonify({"success": ok}), (200 if ok else 404)


@app.route("/api/vault/search", methods=["GET"])
def api_vault_search():
    from core.workspace_rag import retrieve_workspace_passages
    from safety.companion_auth import is_direct_loopback_request

    q = request.args.get("q", "").strip()
    pid = request.args.get("project_id", "").strip()
    fid = request.args.get("folder_id", "").strip()
    rag = retrieve_workspace_passages(
        q,
        db,
        project_id=pid,
        folder_id=fid,
        top_k=10,
        allow_global=is_direct_loopback_request(request),
    )
    return jsonify({"results": rag["hits"], "citations": rag["citations"]})


# ── Phase 4: Dry-Run, Queue, Scheduler & Opt-In MCP Endpoints ────────────────

@app.route("/api/chat/dry_run", methods=["POST"])
def api_chat_dry_run():
    from core.task_queue import build_dry_run_preview

    data = _json_body()
    cmd = str(data.get("command") or "").strip()
    if not cmd:
        return jsonify({"success": False, "error": "command is required"}), 400
    mode = str(data.get("response_mode") or "auto").strip().lower()
    return jsonify({"success": True, **build_dry_run_preview(cmd, backend.tools, backend.security, requested_mode=mode)})


@app.route("/api/queue", methods=["GET", "POST"])
def api_queue():
    if request.method == "GET":
        return jsonify({"items": db.list_queued_tasks()})
    data = _json_body()
    cmd = str(data.get("command") or "").strip()
    if not cmd:
        return jsonify({"success": False, "error": "command is required"}), 400
    raw_atts = data.get("attachments")
    if raw_atts is not None and not isinstance(raw_atts, list):
        return jsonify({"success": False, "error": "attachments must be a list."}), 400
    raw_vids = data.get("vault_doc_ids")
    if raw_vids is not None and not isinstance(raw_vids, list):
        return jsonify({"success": False, "error": "vault_doc_ids must be a list."}), 400
    companion_info = getattr(g, "companion_auth", None)
    origin_info = (
        {
            "origin": "companion",
            "device_id": str((companion_info or {}).get("device_id") or (companion_info or {}).get("device", {}).get("id") or ""),
        }
        if companion_info
        else {"origin": "laptop", "device_id": ""}
    )
    q_payload = {
        "attachments": raw_atts or [],
        "vault_doc_ids": [str(x).strip() for x in (raw_vids or []) if str(x).strip()],
        "include_project_context": bool(data.get("include_project_context", False)),
        "origin_info": origin_info,
    }
    rec = db.enqueue_task(
        cmd,
        conversation_id=str(data.get("conversation_id") or ""),
        project_id=str(data.get("project_id") or ""),
        response_mode=str(data.get("response_mode") or "auto"),
        payload=q_payload,
    )
    backend.task_queue.wake()
    return jsonify({"success": True, "item": rec}), 201


@app.route("/api/queue/<qid>/cancel", methods=["POST"])
def api_queue_cancel(qid: str):
    ok = db.cancel_queued_task(qid)
    if ok:
        with backend._queue_extras_lock:
            backend._queued_job_extras.pop(qid, None)
    return jsonify({"success": ok}), (200 if ok else 404)


@app.route("/api/schedules", methods=["GET", "POST"])
def api_schedules():
    if request.method == "GET":
        return jsonify({"schedules": db.list_schedules()})
    data = _json_body()
    rid = str(data.get("routine_id") or "").strip()
    name = str(data.get("name") or "").strip() or "Scheduled Routine"
    if not rid:
        return jsonify({"success": False, "error": "routine_id is required"}), 400
    if not any(w.get("id") == rid for w in db.list_workflows()):
        return jsonify({"success": False, "error": f"Routine/workflow '{rid}' not found."}), 404
    iv, iv_err = _safe_int(data.get("interval_minutes", 60), default=60, min_val=1, field="interval_minutes")
    if iv_err:
        return jsonify({"success": False, "error": iv_err}), 400
    sch = db.create_schedule(
        routine_id=rid,
        name=name,
        interval_minutes=iv,
        run_on_battery=bool(data.get("run_on_battery", False)),
        require_idle=bool(data.get("require_idle", True)),
        enabled=bool(data.get("enabled", True)),
    )
    return jsonify({"success": True, "schedule": sch}), 201


@app.route("/api/schedules/<sid>", methods=["PATCH", "DELETE"])
def api_schedule_detail(sid: str):
    if request.method == "DELETE":
        ok = db.delete_schedule(sid)
        return jsonify({"success": ok}), (200 if ok else 404)
    if not any(s.get("id") == sid for s in db.list_schedules()):
        return jsonify({"success": False, "error": "Schedule not found."}), 404
    data = _json_body()
    db.update_schedule_state(
        sid,
        last_status=str(data.get("last_status") or ""),
        enabled=bool(data["enabled"]) if "enabled" in data else None,
    )
    return jsonify({"success": True})


@app.route("/api/mcp/servers", methods=["GET", "POST"])
def api_mcp_servers():
    if request.method == "GET":
        return jsonify({
            "mcp_enabled": bool(db.get_pref("mcp_enabled", False)),
            "servers": db.list_mcp_servers(),
            "registered_tools": backend.mcp_mgr.list_registered_tools(),
        })
    data = _json_body()
    name = str(data.get("name") or "").strip()
    cmd = str(data.get("command") or "").strip()
    if not name or not cmd:
        return jsonify({"success": False, "error": "name and command are required"}), 400
    raw_args = data.get("args")
    if raw_args is not None and not isinstance(raw_args, list):
        return jsonify({"success": False, "error": "args must be a list."}), 400
    raw_env = data.get("env")
    if raw_env is not None and not isinstance(raw_env, dict):
        return jsonify({"success": False, "error": "env must be an object."}), 400
    srv = db.save_mcp_server(
        name=name,
        command=cmd,
        args=[str(a) for a in (raw_args or [])],
        env={str(k): str(v) for k, v in (raw_env or {}).items()},
        enabled=bool(data.get("enabled", False)),
        trust_level=str(data.get("trust_level") or "ask"),
    )
    if db.get_pref("mcp_enabled", False):
        backend.mcp_mgr.sync_with_registry(db, backend.tools, mcp_enabled=True)
    return jsonify({"success": True, "server": srv}), 201


@app.route("/api/mcp/servers/<server_id>", methods=["DELETE"])
def api_mcp_server_delete(server_id: str):
    ok = db.delete_mcp_server(server_id)
    if ok and db.get_pref("mcp_enabled", False):
        backend.mcp_mgr.sync_with_registry(db, backend.tools, mcp_enabled=True)
    return jsonify({"success": ok}), (200 if ok else 404)


@app.route("/api/mcp/sync", methods=["POST"])
def api_mcp_sync():
    enabled = bool(db.get_pref("mcp_enabled", False))
    tools = backend.mcp_mgr.sync_with_registry(db, backend.tools, mcp_enabled=enabled)
    return jsonify({"success": True, "mcp_enabled": enabled, "registered_tools": tools})


@app.route("/api/todos", methods=["GET", "POST"])
def api_todos():
    if request.method == "GET":
        pid = request.args.get("project_id", "").strip()
        inc = request.args.get("include_completed", "1").lower() in ("1", "true", "yes")
        return jsonify({"todos": db.list_todos(project_id=pid, include_completed=inc)})
    data = _json_body()
    title = str(data.get("title") or "").strip()
    if not title:
        return jsonify({"success": False, "error": "Task title is required."}), 400
    due_at, due_err = _safe_float(data.get("due_at", 0.0), default=0.0, min_val=0.0, field="due_at")
    if due_err:
        return jsonify({"success": False, "error": due_err}), 400
    todo = db.add_todo(
        title=title,
        due_at=due_at,
        project_id=str(data.get("project_id") or ""),
        conversation_id=str(data.get("conversation_id") or ""),
    )
    return jsonify({"success": True, "todo": todo})


@app.route("/api/todos/<todo_id>", methods=["PATCH", "DELETE"])
def api_todo_detail(todo_id: str):
    if request.method == "DELETE":
        ok = db.delete_todo(todo_id)
        return jsonify({"success": ok}), (200 if ok else 404)
    data = _json_body()
    ok = db.toggle_todo(todo_id, bool(data.get("completed", True)))
    return jsonify({"success": ok}), (200 if ok else 404)


@app.route("/api/undo", methods=["GET"])
def api_undo_list():
    ops = db.list_file_ops(limit=30)
    latest_rev = next((op for op in ops if not op.get("undone") and op.get("reversible")), None)
    return jsonify({
        "operations": ops,
        "has_reversible": latest_rev is not None,
        "latest_reversible": latest_rev,
    })


@app.route("/api/undo/latest/revert", methods=["POST"])
def api_undo_latest_revert():
    from safety.rollback import revert_latest_reversible_op

    ops = db.list_file_ops(limit=30)
    rec = next((op for op in ops if not op.get("undone") and op.get("reversible")), None)
    if not rec:
        return jsonify({"success": False, "error": "No recent reversible file operations to undo."}), 404
    return api_undo_revert(rec["id"])


@app.route("/api/undo/<op_id>/revert", methods=["POST"])
def api_undo_revert(op_id: str):
    rec = db.get_file_op(op_id)
    if not rec:
        return jsonify({"success": False, "error": "Operation record not found."}), 404
    if rec.get("undone"):
        return jsonify({"success": False, "error": "Operation was already undone."}), 400
    if not rec.get("reversible"):
        return jsonify({
            "success": False,
            "error": "This operation is not reversible automatically (no backup available or external OS action).",
        }), 400

    src = Path(rec["source_path"]) if rec.get("source_path") else None
    dst = Path(rec["target_path"]) if rec.get("target_path") else None
    for check_p in (src, dst):
        if check_p is not None:
            ok, reason = backend.security.sandbox.validate_path(str(check_p), "move")
            if not ok:
                return jsonify({"success": False, "error": reason}), 403

    from safety.rollback import revert_rollback_op
    ok, msg = revert_rollback_op(rec, db_obj=db, sandbox=backend.security.sandbox)
    if not ok:
        return jsonify({"success": False, "error": msg}), 400
    return jsonify({"success": True, "message": msg, "op_id": op_id})


@app.route("/api/logs", methods=["GET"])
def api_logs():
    return jsonify({"logs": logger.get_recent(80)})


@app.route("/api/stream_logs", methods=["GET"])
def api_stream_logs():
    log_q, unsubscribe = logger.subscribe()

    def gen():
        try:
            for item in logger.get_recent(30):
                yield f"data: {json.dumps(item, default=str)}\n\n"
            while not lifecycle_manager.is_shutting_down:
                try:
                    entry = log_q.get(timeout=5.0)
                    yield f"data: {json.dumps(entry, default=str)}\n\n"
                except queue.Empty:
                    if lifecycle_manager.is_shutting_down:
                        return
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe()

    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def find_available_port(preferred: int = SERVER_PORT) -> int:
    pref = int(preferred) if (1 <= int(preferred) <= 65535) else SERVER_PORT
    upper = min(pref + 50, 65536)
    for port in (pref, *range(pref + 1, upper)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_server(port: int | None = None) -> None:
    chosen = port or find_available_port(SERVER_PORT)
    host = resolve_desired_bind_host()
    from werkzeug.serving import ThreadedWSGIServer

    class _ReusableThreadedWSGIServer(ThreadedWSGIServer):
        allow_reuse_address = True

    srv = _ReusableThreadedWSGIServer(host, chosen, app)
    register_server_controller(lambda: host, None, chosen, shutdown_fn=srv.shutdown)
    lifecycle_manager.register_shutdown_hook(
        f"http_server:{id(srv)}",
        srv.shutdown,
        priority=89,
        idle_reclaim=False,
    )
    lifecycle_manager.install_exit_handlers(
        on_exit_cb=lambda reason: (backend.shutdown(reason=reason), srv.shutdown())
    )
    logger.info(f"ARIA server listening on http://{host}:{chosen}", "SERVER")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        backend.shutdown(reason="server_exit")
        try:
            srv.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    start_server()

"""
ARIA — Local Loopback Server & Desktop API (v5.0)
Exposes REST + SSE endpoints for the native WebView2 desktop shell and local API.
"""

from __future__ import annotations

import datetime
import json
import os
import queue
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

from flask import Flask, Response, jsonify, request, send_from_directory
from flask_cors import CORS

sys.path.insert(0, str(Path(__file__).parent))

from config import (
    APP_DATA_DIR,
    APP_NAME,
    APP_VERSION,
    ARTIFACTS_DIR,
    CACHE_DIR,
    DEFAULT_MODEL,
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
from core.hardware import hardware_monitor
from core.orchestrator import Orchestrator
from core.task_manager import TaskState, task_manager
from core.voice import voice_manager
from memory.database import db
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

app = Flask(__name__, static_folder=str(WEB_DIR))
CORS(app, resources={r"/api/*": {"origins": ["http://127.0.0.1:*", "http://localhost:*"]}})

# Session token used when non-loopback remote access is explicitly enabled
_LOCAL_SESSION_SECRET = secrets.token_urlsafe(24)


def _clean_stale_temp_files() -> int:
    """Delete application-owned temporary files older than TEMP_MAX_AGE_HOURS."""
    removed = 0
    cutoff = time.time() - (TEMP_MAX_AGE_HOURS * 3600)
    for root in (TEMP_DIR, SCREENSHOT_TEMP_DIR):
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    if p.stat().st_mtime < cutoff:
                        p.unlink(missing_ok=True)
                        removed += 1
                except OSError:
                    pass
    return removed


class AriaBackend:
    """Central runtime coordinating inference, tools, security, voice, and storage."""

    def __init__(self) -> None:
        _clean_stale_temp_files()
        self.security = SecurityEngine()
        self.inference = InferenceManager()

        self.tools = ToolRegistry()
        self.tools.register("file_manager", FileManagerTool(self.security.sandbox))
        self.tools.register("office_suite", OfficeSuiteTool(self.security.sandbox))
        self.tools.register("content_generator", ContentGeneratorTool(self.inference))
        self.tools.register("code_runner", CodeRunnerTool(self.security.sandbox))
        self.tools.register("browser_control", BrowserControlTool(self.security.sandbox))
        self.tools.register("desktop_automation", DesktopAutomationTool(self.inference))
        self.tools.register("system_info", SystemInfoTool())

        self.orchestrator = Orchestrator(self.tools, self.inference, self.security)
        self._pending_permissions: dict[str, dict[str, Any]] = {}
        self.orchestrator.set_permission_callback(self._ask_permission_web)

        self.is_executing = False
        self._current_task_id: str | None = None
        self._exec_lock = threading.Lock()

        self._ensure_ollama_running()
        self._reconcile_model_selection()

    def _ensure_ollama_running(self) -> None:
        if self.inference.is_online(force_refresh=True):
            logger.info("Local Ollama engine verified online.", "SYSTEM")
            return
        try:
            exe = hardware_monitor.get_static_capabilities().get("ollama_exe")
            if exe and os.path.exists(exe):
                flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                env = os.environ.copy()
                env["OLLAMA_NO_CLOUD"] = "1"
                subprocess.Popen([exe, "serve"], env=env, creationflags=flags)
                for _ in range(10):
                    time.sleep(0.4)
                    if self.inference.is_online(force_refresh=True):
                        logger.info("Started local Ollama service.", "SYSTEM")
                        return
        except Exception as e:
            logger.warning(f"Could not start Ollama automatically: {e}", "SYSTEM")

    def _reconcile_model_selection(self) -> None:
        installed = self.inference.get_installed_model_names(force_refresh=True)
        _, current = self.inference.get_preferred_info()
        if installed and current not in installed:
            if DEFAULT_MODEL in installed:
                self.inference.set_preferred("ollama", DEFAULT_MODEL)
            else:
                # Prefer qwen3.5 family over legacy llava if available
                preferred = next((m for m in installed if "qwen3.5:4b" in m), None) or next(
                    (m for m in installed if "qwen3.5" in m), installed[0]
                )
                self.inference.set_preferred("ollama", preferred)

    def _ask_permission_web(self, title: str, message: str, risk_level: str = "high") -> bool:
        req_id = uuid.uuid4().hex[:8]
        ev = threading.Event()
        self._pending_permissions[req_id] = {
            "title": title,
            "message": message,
            "risk_level": risk_level,
            "event": ev,
            "approved": False,
        }
        task = task_manager.get_current_task()
        if task:
            task.emit_event(
                "permission_request",
                {"id": req_id, "title": title, "message": message, "risk_level": risk_level},
                new_state=TaskState.WAITING_FOR_APPROVAL,
            )
        ev.wait(timeout=120)
        perm = self._pending_permissions.pop(req_id, {})
        if task and task.state == TaskState.WAITING_FOR_APPROVAL:
            task.emit_event("permission_resolved", {"id": req_id, "approved": bool(perm.get("approved"))}, new_state=TaskState.RUNNING)
        return bool(perm.get("approved", False))

    def emergency_stop(self) -> bool:
        self.orchestrator.cancel()
        for req in list(self._pending_permissions.values()):
            req["approved"] = False
            req["event"].set()
        self._pending_permissions.clear()
        cancelled = task_manager.cancel_active_task("Emergency Stop activated by user.")
        self.is_executing = False
        return cancelled

    def shutdown(self) -> None:
        self.emergency_stop()
        try:
            browser = self.tools.get_tool("browser_control")
            if browser:
                browser._close_browser()
        except Exception:
            pass
        voice_manager.shutdown()
        self.inference.shutdown()


backend = AriaBackend()


# ── Loopback & Optional Remote Auth Guard ─────────────────────────────────────

@app.before_request
def enforce_access_policy():
    client_ip = request.remote_addr or ""
    if client_ip in ("127.0.0.1", "localhost", "::1"):
        return None
    prefs = db.get_all_prefs()
    if not prefs.get("remote_access_enabled", False):
        return jsonify({"error": "Remote access is disabled."}), 403
    token = db.get_secret("remote_token", "")
    auth = request.headers.get("Authorization", "")
    supplied = auth[7:] if auth.startswith("Bearer ") else request.args.get("token", "")
    if not token or not secrets.compare_digest(supplied, token):
        return jsonify({"error": "Unauthorized"}), 401
    return None


# ── Static UI Routes ──────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(str(WEB_DIR), "index.html")


@app.route("/<path:path>")
def serve_static(path: str):
    return send_from_directory(str(WEB_DIR), path)


# ── Health, Diagnostics & Hardware API ────────────────────────────────────────

@app.route("/api/status", methods=["GET"])
def api_status():
    inf = backend.inference.get_diagnostics()
    installed = backend.inference.get_installed_models_detailed()
    prefs = db.get_all_prefs()
    return jsonify({
        "app_name": APP_NAME,
        "version": APP_VERSION,
        "ready": not backend.is_executing,
        "is_executing": backend.is_executing,
        "is_paused": backend.orchestrator.is_paused(),
        "ollama_online": inf["online"],
        "current_model": inf["configured_model"],
        "models": [m["name"] for m in installed] or [inf["configured_model"]],
        "models_detailed": installed,
        "profile": inf["configured_profile"],
        "effective_profile": inf["effective_profile"],
        "adaptation_reason": inf["adaptation_reason"],
        "auto_adapt": inf["auto_adapt"],
        "theme": prefs.get("theme", "obsidian"),
        "onboarding_completed": bool(prefs.get("onboarding_completed", False)),
        "stats": inf["stats"],
    })


@app.route("/api/diagnostics", methods=["GET"])
def api_diagnostics():
    return jsonify({
        "hardware": hardware_monitor.get_static_capabilities(),
        "live": hardware_monitor.get_live_metrics(gpu_poll_interval_s=3.0),
        "storage": hardware_monitor.get_storage_breakdown(),
        "inference": backend.inference.get_diagnostics(),
        "voice": voice_manager.get_voice_status(),
    })


# ── Chat & Autonomous Task Execution ──────────────────────────────────────────

@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.json or {}
    command = str(data.get("command") or "").strip()
    attachments = data.get("attachments") or []

    if not command:
        return jsonify({"success": False, "error": "Please enter a command."}), 400
    if backend.is_executing:
        return jsonify({"success": False, "error": "A task is currently running. Wait, pause, or stop it first."}), 409

    db.add_message("user", command, attachments=attachments)
    _, active_model = backend.inference.get_preferred_info()
    eff_profile, _, _ = backend.inference.get_profile_config()

    task = task_manager.create_task(command, model_used=active_model)
    db.save_task_record(task_id=task.task_id, command=command, status=TaskState.CREATED, profile=eff_profile, model=active_model)

    backend.is_executing = True
    backend._current_task_id = task.task_id

    def run_task():
        task.started_at = time.time()
        task.emit_event("task_started", {"model": active_model, "profile": eff_profile}, new_state=TaskState.RUNNING)
        db.save_task_record(task_id=task.task_id, command=command, status=TaskState.RUNNING, profile=eff_profile, model=active_model)

        def on_event(evt: dict[str, Any]) -> None:
            etype = evt.get("type", "update")
            task.emit_event(etype, evt)

        try:
            res = backend.orchestrator.execute_command(
                command=command,
                task_id=task.task_id,
                attachments=attachments,
                event_callback=on_event,
            )
            task.final_output = res.final_output or res.summary
            task.completed_at = time.time()
            final_state = (
                TaskState.CANCELLED if res.cancelled else (TaskState.COMPLETED if res.success else TaskState.FAILED)
            )
            db.add_message("assistant", task.final_output)
            db.save_task_record(
                task_id=task.task_id,
                command=command,
                status=final_state,
                profile=eff_profile,
                model=active_model,
                summary=res.summary,
                final_output=task.final_output,
                error=res.error,
                duration_ms=res.total_duration_ms,
                completed_at=task.completed_at,
            )
            if db.get_pref("voice_tts_enabled", False) and task.final_output and not res.cancelled:
                voice_manager.speak(task.final_output)

            task.emit_event(
                "complete",
                {
                    "success": res.success,
                    "cancelled": res.cancelled,
                    "summary": res.summary,
                    "final_output": task.final_output,
                    "error": res.error,
                    "verification": res.verification,
                    "artifacts": res.artifacts,
                    "duration_ms": res.total_duration_ms,
                },
                new_state=final_state,
            )
        except Exception as e:
            logger.error(f"Task crashed: {e}", "SERVER")
            task.error = str(e)
            task.completed_at = time.time()
            db.save_task_record(
                task_id=task.task_id,
                command=command,
                status=TaskState.FAILED,
                error=str(e),
                completed_at=task.completed_at,
            )
            task.emit_event(
                "complete",
                {"success": False, "summary": f"Execution error: {e}", "final_output": f"Execution error: {e}", "error": str(e)},
                new_state=TaskState.FAILED,
            )
        finally:
            backend.is_executing = False

    threading.Thread(target=run_task, daemon=True).start()
    return jsonify({"success": True, "type": "stream", "task_id": task.task_id, "model": active_model, "profile": eff_profile})


@app.route("/api/task_stream/<task_id>", methods=["GET"])
def api_task_stream(task_id: str):
    task = task_manager.get_task(task_id)
    if not task:
        return jsonify({"error": f"Task {task_id} not found"}), 404
    event_q, unsubscribe = task.subscribe()

    def gen():
        try:
            while True:
                try:
                    evt = event_q.get(timeout=4.0)
                    yield f"data: {json.dumps(evt)}\n\n"
                    if evt.get("type") in ("complete", "task_cancelled") and task.state in (
                        TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED
                    ):
                        while not event_q.empty():
                            try:
                                yield f"data: {json.dumps(event_q.get_nowait())}\n\n"
                            except Exception:
                                break
                        return
                except queue.Empty:
                    if task.state in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED):
                        return
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe()

    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/cancel", methods=["POST"])
def api_cancel():
    cancelled = backend.emergency_stop()
    return jsonify({"success": True, "cancelled": cancelled, "message": "Emergency Stop executed."})


@app.route("/api/pause", methods=["POST"])
def api_pause():
    if not backend.is_executing:
        return jsonify({"success": False, "error": "No active task"}), 400
    backend.orchestrator.pause()
    return jsonify({"success": True, "paused": True})


@app.route("/api/resume", methods=["POST"])
def api_resume():
    backend.orchestrator.resume()
    return jsonify({"success": True, "paused": False})


@app.route("/api/takeover", methods=["POST"])
def api_takeover():
    if not backend.is_executing:
        return jsonify({"success": False, "error": "No active task"}), 400
    backend.orchestrator.enable_takeover()
    return jsonify({"success": True, "takeover": True})


@app.route("/api/permission_response", methods=["POST"])
def api_permission_response():
    data = request.json or {}
    req_id = str(data.get("id") or "")
    approved = bool(data.get("approved", False))
    perm = backend._pending_permissions.get(req_id)
    if not perm:
        return jsonify({"success": False, "error": "Approval request expired or unknown"}), 404
    perm["approved"] = approved
    perm["event"].set()
    return jsonify({"success": True, "approved": approved})


@app.route("/api/tasks", methods=["GET"])
def api_tasks():
    return jsonify({"tasks": db.get_recent_tasks(50), "messages": db.get_recent_messages(40)})


@app.route("/api/reset", methods=["POST"])
def api_reset():
    db.clear_messages()
    return jsonify({"success": True, "message": "Session context cleared."})


# ── Attachments & Artifacts ───────────────────────────────────────────────────

@app.route("/api/attachments", methods=["POST"])
def api_upload_attachment():
    upload_dir = TEMP_DIR / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for f in request.files.getlist("files"):
        if not f.filename:
            continue
        safe_name = Path(f.filename).name
        dst = upload_dir / f"{uuid.uuid4().hex[:6]}_{safe_name}"
        f.save(str(dst))
        saved.append({"name": safe_name, "path": str(dst), "size": dst.stat().st_size})
    return jsonify({"success": True, "files": saved})


@app.route("/api/artifacts", methods=["GET"])
def api_artifacts():
    q = request.args.get("q", "")
    return jsonify({"artifacts": db.list_artifacts(query=q, limit=100)})


@app.route("/api/artifacts/open", methods=["POST"])
def api_artifact_open():
    data = request.json or {}
    path = Path(str(data.get("file_path") or ""))
    if not path.exists():
        return jsonify({"success": False, "error": "File no longer exists on disk."}), 404
    try:
        os.startfile(str(path))
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/artifacts/reveal", methods=["POST"])
def api_artifact_reveal():
    data = request.json or {}
    path = Path(str(data.get("file_path") or ""))
    if not path.exists():
        return jsonify({"success": False, "error": "File not found."}), 404
    try:
        subprocess.Popen(["explorer", "/select,", str(path)])
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/artifacts/preview/<artifact_id>", methods=["GET"])
def api_artifact_preview(artifact_id: str):
    items = db.list_artifacts(limit=200)
    art = next((a for a in items if a["id"] == artifact_id), None)
    if not art:
        return jsonify({"success": False, "error": "Artifact not found"}), 404
    p = Path(art["file_path"])
    if not p.exists():
        return jsonify({"success": False, "error": "File missing on disk"}), 404

    ext = p.suffix.lower()
    try:
        if ext in (".txt", ".md", ".py", ".c", ".cpp", ".json", ".csv", ".log"):
            return jsonify({"success": True, "kind": "text", "content": p.read_text(encoding="utf-8", errors="replace")[:15000]})
        if ext == ".docx":
            import docx
            d = docx.Document(str(p))
            lines = [par.text for par in d.paragraphs if par.text.strip()]
            return jsonify({"success": True, "kind": "text", "content": "\n\n".join(lines[:60])})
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
            wb = openpyxl.load_workbook(str(p), data_only=False)
            ws = wb.active
            rows = [" | ".join(str(c if c is not None else "") for c in r) for r in ws.iter_rows(max_row=40, values_only=True)]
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
    return jsonify({
        "online": backend.inference.is_online(force_refresh=True),
        "active_model": active,
        "models": [m["name"] for m in models],
        "models_detailed": models,
        "loaded_models": backend.inference.get_loaded_models(),
    })


@app.route("/api/models/unload", methods=["POST"])
def api_models_unload():
    unloaded = backend.inference.unload_idle_models()
    return jsonify({"success": True, "unloaded": unloaded})


@app.route("/api/models/pull", methods=["POST"])
def api_models_pull():
    data = request.json or {}
    model = str(data.get("model") or "").strip()
    if not model:
        return jsonify({"success": False, "error": "Model name required"}), 400
    ok, msg = OllamaClient.pull_model(model)
    backend.inference.get_installed_models_detailed(force_refresh=True)
    return jsonify({"success": ok, "message": msg}), (200 if ok else 500)


@app.route("/api/models/delete", methods=["POST"])
def api_models_delete():
    data = request.json or {}
    model = str(data.get("model") or "").strip()
    if not model:
        return jsonify({"success": False, "error": "Model name required"}), 400
    ok, msg = OllamaClient.delete_model(model)
    backend.inference.get_installed_models_detailed(force_refresh=True)
    return jsonify({"success": ok, "message": msg}), (200 if ok else 500)


@app.route("/api/test_connection", methods=["POST"])
def api_test_connection():
    data = request.json or {}
    model = str(data.get("model") or backend.inference.get_preferred_info()[1]).strip()
    if not backend.inference.is_online(force_refresh=True):
        backend._ensure_ollama_running()
    client = OllamaClient("ollama", model)
    client.initialize()
    t0 = time.perf_counter()
    resp = client.generate("Reply with exactly: OK", "Test assistant.", max_tokens=20, think=False)
    dt = round(time.perf_counter() - t0, 2)
    client.close()
    if resp.success:
        return jsonify({"success": True, "message": f"Model '{model}' responded in {dt}s ({resp.tokens_per_sec} tok/s)", "latency_s": dt})
    return jsonify({"success": False, "error": resp.error}), 502


@app.route("/api/settings", methods=["GET"])
def api_get_settings():
    prefs = db.get_all_prefs()
    prefs["remote_token_configured"] = bool(db.get_secret("remote_token", ""))
    prefs["models_detailed"] = backend.inference.get_installed_models_detailed()
    prefs["profiles"] = PERFORMANCE_PROFILES
    return jsonify(prefs)


@app.route("/api/settings", methods=["POST"])
def api_update_settings():
    data = dict(request.json or {})
    if "remote_token" in data:
        tok = str(data.pop("remote_token") or "").strip()
        if tok:
            db.set_secret("remote_token", tok)
    if data.pop("generate_remote_token", False):
        new_tok = secrets.token_urlsafe(24)
        db.set_secret("remote_token", new_tok)
        updated = db.update_prefs(data) if data else db.get_all_prefs()
        return jsonify({"success": True, "settings": updated, "generated_token": new_tok})
    updated = db.update_prefs(data)
    if data.get("model"):
        backend.inference.set_preferred("ollama", str(data["model"]).strip())
    if data.get("performance_profile") or "auto_adapt_profile" in data:
        backend.inference.set_profile(
            str(updated.get("performance_profile", "balanced")),
            auto_adapt=bool(updated.get("auto_adapt_profile", True)),
        )
    return jsonify({"success": True, "settings": updated})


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
    data = request.json or {}
    dry_run = bool(data.get("dry_run", True))
    targets = data.get("targets") or ["temp", "cache", "screenshots"]

    candidates: list[dict[str, Any]] = []
    target_dirs = {
        "temp": TEMP_DIR,
        "screenshots": SCREENSHOT_TEMP_DIR,
        "cache": CACHE_DIR,
    }
    for t in targets:
        d = target_dirs.get(t)
        if not d or not d.exists():
            continue
        for p in d.rglob("*"):
            if p.is_file():
                sz = p.stat().st_size
                candidates.append({"path": str(p), "size_bytes": sz, "category": t})
                if not dry_run:
                    p.unlink(missing_ok=True)

    total_bytes = sum(c["size_bytes"] for c in candidates)
    return jsonify({
        "success": True,
        "dry_run": dry_run,
        "files_affected": len(candidates),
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
    data = request.json or {}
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
        return jsonify({"success": ok})
    data = request.json or {}
    ok = db.update_memory(
        memory_id,
        str(data.get("key") or ""),
        str(data.get("content") or ""),
        str(data.get("category") or "fact"),
    )
    return jsonify({"success": ok})


@app.route("/api/memory/export", methods=["GET"])
def api_memory_export():
    return jsonify(db.export_memory_bundle())


@app.route("/api/memory/clear", methods=["POST"])
def api_memory_clear():
    db.clear_all_memories()
    return jsonify({"success": True})


@app.route("/api/workflows", methods=["GET", "POST"])
def api_workflows():
    if request.method == "GET":
        return jsonify({"workflows": db.list_workflows()})
    data = request.json or {}
    wf = db.save_workflow(str(data.get("name") or ""), str(data.get("description") or ""), str(data.get("command_template") or ""))
    return jsonify({"success": True, "workflow": wf})


@app.route("/api/workflows/<wf_id>", methods=["DELETE"])
def api_workflow_delete(wf_id: str):
    return jsonify({"success": db.delete_workflow(wf_id)})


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
    data = request.json or {}
    dev = data.get("device_index")
    ok, msg = voice_manager.start_recording(device_index=int(dev) if dev is not None else None)
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)


@app.route("/api/voice/record/stop", methods=["POST"])
def api_voice_record_stop():
    data = request.json or {}
    ok, text = voice_manager.stop_and_transcribe(language=str(data.get("language") or "auto"))
    return jsonify({"success": ok, "text": text if ok else "", "error": "" if ok else text}), (200 if ok else 400)


@app.route("/api/voice/transcribe", methods=["POST"])
def api_voice_transcribe():
    audio = request.files.get("audio")
    if not audio:
        return jsonify({"success": False, "error": "No audio file provided."}), 400
    suffix = Path(audio.filename or "audio.webm").suffix or ".webm"
    ok, text = voice_manager.transcribe_audio_bytes(audio.read(), suffix=suffix, language=request.form.get("language", "auto"))
    return jsonify({"success": ok, "text": text if ok else "", "error": "" if ok else text}), (200 if ok else 400)


@app.route("/api/voice/speak", methods=["POST"])
def api_voice_speak():
    data = request.json or {}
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
    data = request.json or {}
    pack_id = str(data.get("id") or "")
    try:
        if pack_id == "voice-stt-base":
            from faster_whisper import WhisperModel
            m = WhisperModel("base", device="cpu", compute_type="int8", download_root=str(VOICE_MODELS_DIR))
            del m
            return jsonify({"success": True, "message": "Whisper Base INT8 downloaded and ready."})
        if pack_id == "voice-tts-piper":
            subprocess.run(
                [sys.executable, "-m", "piper.download_voices", "en_US-lessac-medium", "--data-dir", str(VOICE_MODELS_DIR)],
                check=True,
                timeout=180,
            )
            return jsonify({"success": True, "message": "Piper voice pack installed."})
        return jsonify({"success": False, "error": f"Unknown pack '{pack_id}'"}), 400
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/packs/remove", methods=["POST"])
def api_pack_remove():
    data = request.json or {}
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


@app.route("/api/logs", methods=["GET"])
def api_logs():
    return jsonify({"logs": logger.get_recent(80)})


@app.route("/api/stream_logs", methods=["GET"])
def api_stream_logs():
    log_q, unsubscribe = logger.subscribe()

    def gen():
        try:
            for item in logger.get_recent(30):
                yield f"data: {json.dumps(item)}\n\n"
            while True:
                try:
                    entry = log_q.get(timeout=10.0)
                    yield f"data: {json.dumps(entry)}\n\n"
                except queue.Empty:
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe()

    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def find_available_port(preferred: int = SERVER_PORT) -> int:
    for port in (preferred, *range(5051, 5070)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def start_server(port: int | None = None) -> None:
    prefs = db.get_all_prefs()
    host = "0.0.0.0" if prefs.get("remote_access_enabled", False) else SERVER_HOST
    chosen = port or SERVER_PORT
    from werkzeug.serving import make_server
    srv = make_server(host, chosen, app, threaded=True)
    logger.info(f"ARIA server listening on http://{host}:{chosen}", "SERVER")
    srv.serve_forever()


if __name__ == "__main__":
    start_server()

"""
ARIA — Local Loopback Server & Desktop API (v5.1)
Exposes REST + SSE endpoints for the native WebView2 desktop shell and local API.
Maintains authoritative conversation, task, artifact, and execution-state persistence.
"""

from __future__ import annotations

import json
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

from flask import Flask, Response, jsonify, request, send_from_directory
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
CORS(app, resources={r"/api/*": {"origins": ["http://127.0.0.1:*", "http://localhost:*"]}})


def _clean_stale_temp_files() -> int:
    """Delete unreferenced application-owned temporary files older than TEMP_MAX_AGE_HOURS."""
    removed = 0
    cutoff = time.time() - (TEMP_MAX_AGE_HOURS * 3600)
    try:
        protected_paths = db.get_referenced_attachment_paths()
    except Exception:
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
    return removed


class AriaBackend:
    """Central runtime coordinating inference, tools, security, voice, tasks, and storage."""

    def __init__(self) -> None:
        _clean_stale_temp_files()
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
        self.tools.register("browser_control", BrowserControlTool(self.security.sandbox, inference_manager=self.inference))
        self.tools.register("desktop_automation", DesktopAutomationTool(self.inference))
        self.tools.register("system_info", SystemInfoTool())
        self.tools.register("visualizer", VisualizationTool())

        self.orchestrator = Orchestrator(self.tools, self.inference, self.security)
        self._pending_permissions: dict[str, dict[str, Any]] = {}
        self.orchestrator.set_permission_callback(self._ask_permission_web)

        self.is_executing = False
        self._current_task_id: str | None = None
        self._active_worker: threading.Thread | None = None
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
        task = task_manager.get_active_task() or task_manager.get_current_task()
        if task:
            task.emit_event(
                "permission_request",
                {"id": req_id, "title": title, "message": message, "risk_level": risk_level},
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
        perm = self._pending_permissions.pop(req_id, {})
        approved = bool(perm.get("approved", False))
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
        for req in list(self._pending_permissions.values()):
            req["approved"] = False
            req["event"].set()
        self._pending_permissions.clear()
        cancelled = task_manager.cancel_active_task("Stopped by user.")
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
        worker = self._active_worker
        if worker and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=wait_timeout)
        if not (worker and worker.is_alive()):
            self.is_executing = False
        return cancelled

    def shutdown(self) -> None:
        self.emergency_stop(wait_timeout=1.0)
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


# ── Health, Diagnostics & Authoritative Active State ──────────────────────────

@app.route("/api/status", methods=["GET"])
def api_status():
    inf = backend.inference.get_diagnostics()
    installed = backend.inference.get_installed_models_detailed()
    prefs = db.get_all_prefs()
    active_task = task_manager.get_active_task()
    return jsonify({
        "app_name": APP_NAME,
        "version": APP_VERSION,
        "ready": not backend.is_executing,
        "is_executing": backend.is_executing,
        "is_paused": active_task.pause_event.is_set() if active_task else backend.orchestrator.is_paused(),
        "active_conversation_id": prefs.get("active_conversation_id", ""),
        "active_task": active_task.to_dict() if active_task else None,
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
    return jsonify({
        "hardware": hardware_monitor.get_static_capabilities(),
        "live": hardware_monitor.get_live_metrics(gpu_poll_interval_s=3.0),
        "storage": hardware_monitor.get_storage_breakdown(),
        "inference": backend.inference.get_diagnostics(),
        "voice": voice_manager.get_voice_status(),
    })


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

    data = request.json or {}
    title = str(data.get("title") or "New Chat").strip()
    project_id = str(data.get("project_id") or "").strip()
    conv = db.create_conversation(title=title, project_id=project_id)
    db.set_pref("active_conversation_id", conv["id"])
    return jsonify({"success": True, "conversation": conv})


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
        data = request.json or {}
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
    force = str(request.args.get("force", "false")).lower() == "true" or bool((request.json or {}).get("force", False))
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
    data = request.json or {}
    command = str(data.get("command") or "").strip()
    attachments = data.get("attachments") or []
    conv_id = str(data.get("conversation_id") or "").strip()
    requested_mode = str(data.get("response_mode") or "auto").strip().lower()
    include_project_context = bool(data.get("include_project_context", False))
    vault_doc_ids = [str(x).strip() for x in (data.get("vault_doc_ids") or []) if str(x).strip()]
    req_project_id = str(data.get("project_id") or "").strip()

    if not command:
        return jsonify({"success": False, "error": "Please enter a command."}), 400

    with backend._exec_lock:
        if backend.is_executing:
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

        extra_ctx_parts: list[str] = []
        eff_proj_id = (conv or {}).get("project_id") or req_project_id or str(db.get_pref("active_project_id", "") or "")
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

        if vault_doc_ids:
            for vr in db.get_vault_docs_by_ids(vault_doc_ids[:5]):
                extra_ctx_parts.append(
                    f"[Vault Citation: {vr['file_name']} (p.{vr['page_num']}) | {vr['file_path']}]\n"
                    f"{str(vr['content'] or '')[:1400]}"
                )

        assembled_extra_ctx = "\n\n".join(extra_ctx_parts)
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

    def run_task() -> None:
        task.started_at = time.time()
        task.emit_event(
            "task_started",
            {"model": active_model, "profile": eff_profile, "conversation_id": conv_id},
            new_state=TaskState.EXECUTING,
            current_operation="Understanding your request...",
        )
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

            emitted = task.emit_event(etype, evt, new_state=new_state, current_operation=cur_op)
            if new_state or cur_op:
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
            backend.is_executing = False

    t = threading.Thread(target=run_task, daemon=True, name=f"ARIA-Task-{task.task_id}")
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
    after_seq = int(request.args.get("after_seq", 0) or 0)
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
            yield f"data: {json.dumps(evt)}\n\n"

        return Response(single_done(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    event_q, unsubscribe = task.subscribe(after_seq=after_seq)

    def gen():
        try:
            while True:
                try:
                    evt = event_q.get(timeout=4.0)
                    yield f"data: {json.dumps(evt)}\n\n"
                    if evt.get("type") in ("complete", "task_cancelled") and task.state in TERMINAL_TASK_STATES:
                        while not event_q.empty():
                            try:
                                yield f"data: {json.dumps(event_q.get_nowait())}\n\n"
                            except Exception:
                                break
                        return
                except queue.Empty:
                    if task.state in TERMINAL_TASK_STATES:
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
    """Start a fresh conversation cleanly WITHOUT deleting existing conversation history."""
    conv = db.create_conversation(title="New Chat")
    db.set_pref("active_conversation_id", conv["id"])
    return jsonify({"success": True, "conversation": conv, "message": "Started new conversation."})


# ── Attachments & Artifacts ───────────────────────────────────────────────────

def _is_authorized_artifact_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
        ok, _ = backend.security.sandbox.validate_path(str(resolved), "open")
        if ok:
            return True
        known = db.list_artifacts(limit=500)
        return any(Path(a["file_path"]).resolve() == resolved for a in known)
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
    conv_id = request.args.get("conversation_id", "")
    project_id = request.args.get("project_id", "")
    return jsonify({"artifacts": db.list_artifacts(query=q, limit=100, conversation_id=conv_id, project_id=project_id)})


@app.route("/api/artifacts/<artifact_id>", methods=["DELETE", "PATCH"])
def api_artifact_delete(artifact_id: str):
    if request.method == "DELETE":
        ok = db.delete_artifact_record(artifact_id)
        return jsonify({"success": ok}), (200 if ok else 404)

    data = request.json or {}
    if "project_id" in data or "bookmarked" in data:
        kw = {}
        if "project_id" in data:
            kw["project_id"] = str(data.get("project_id") or "")
        if "bookmarked" in data:
            kw["bookmarked"] = bool(data.get("bookmarked"))
        ok = db.update_artifact_meta(artifact_id, **kw)
        if not data.get("name"):
            return jsonify({"success": ok})

    new_name = Path(str(data.get("name") or "").strip()).name
    if not new_name:
        return jsonify({"success": False, "error": "Valid filename is required"}), 400
    items = db.list_artifacts(limit=300)
    art = next((a for a in items if a["id"] == artifact_id), None)
    if not art:
        return jsonify({"success": False, "error": "Artifact not found"}), 404
    old_p = Path(art["file_path"])
    if not _is_authorized_artifact_path(old_p):
        return jsonify({"success": False, "error": "Access denied"}), 403
    if not new_name.lower().endswith(old_p.suffix.lower()) and old_p.suffix:
        new_name += old_p.suffix
    new_p = old_p.parent / re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", new_name)
    if new_p.exists() and new_p != old_p:
        return jsonify({"success": False, "error": f"'{new_p.name}' already exists."}), 409
    try:
        if old_p.exists():
            old_p.rename(new_p)
        updated = db.rename_artifact_record(artifact_id, new_p.name, str(new_p))
        return jsonify({"success": True, "artifact": updated})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/messages/<int:message_id>/widget_state", methods=["PATCH"])
def api_message_widget_state(message_id: int):
    data = request.json or {}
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
    data = request.json or {}
    rendered = bool(data.get("rendered", False))
    component_count = int(data.get("component_count", 0) or 0)
    rendered_count = data.get("rendered_count")
    rendered_count = int(rendered_count) if rendered_count is not None else (component_count if rendered else 0)
    raw_comps = [c for c in (data.get("components") or [])[:16] if isinstance(c, dict)]
    raw_failed = data.get("failed_components") or []
    failed_components: list[dict[str, str]] = []
    for fc in raw_failed[:8]:
        if isinstance(fc, dict):
            failed_components.append({"component_id": str(fc.get("component_id") or "")[:80], "error": str(fc.get("error") or "")[:240]})
        elif str(fc or "").strip():
            failed_components.append({"component_id": str(fc)[:80], "error": str(data.get("error") or "Component render failed")[:240]})
    expected_msg_id = data.get("message_id")
    msg_id_int = int(expected_msg_id) if (expected_msg_id is not None and str(expected_msg_id).isdigit()) else None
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
                elif not all_ok and t.completed_at:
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
                if t.completed_at:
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
    data = request.json or {}
    code = str(data.get("code") or "")
    lang = str(data.get("language") or "txt").lower().strip()
    ext_map = {"python": ".py", "py": ".py", "c": ".c", "cpp": ".cpp", "c++": ".cpp", "java": ".java", "javascript": ".js", "js": ".js", "json": ".json", "bash": ".sh", "html": ".html", "css": ".css"}
    ext = ext_map.get(lang, ".txt")
    raw_name = Path(str(data.get("filename") or f"snippet_{uuid.uuid4().hex[:6]}{ext}").strip()).name
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_name)
    if not safe_name.lower().endswith(ext):
        safe_name += ext
    from config import WORKSPACE_DIR
    dst = backend.security.sandbox.resolve_safe_path(safe_name, default_dir=WORKSPACE_DIR)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(code, encoding="utf-8")
    return jsonify({"success": True, "file_path": str(dst), "filename": dst.name})


@app.route("/api/code/run", methods=["POST"])
def api_code_run():
    """Execute Python/C/C++ code snippet directly inside the security-gated workspace sandbox."""
    from safety.security import PermissionLevel
    from tools.code_runner import CodeRunnerTool

    data = request.json or {}
    code = str(data.get("code") or "")
    if not code.strip():
        return jsonify({"success": False, "error": "No source code provided."}), 400
    raw_lang = str(data.get("language") or "python").lower().strip()
    lang_map = {"py": "python", "python": "python", "c": "c", "c++": "cpp", "cpp": "cpp"}
    lang = lang_map.get(raw_lang, "")
    if not lang:
        return jsonify({"success": False, "unsupported": True, "error": f"Direct sandbox execution only supports Python, C, and C++ (got '{raw_lang}')."}), 400

    confirmed = bool(data.get("confirmed", False))
    vr = backend.security.validate_tool_call(
        "code_runner",
        {"language": lang, "code": code, "stdin": data.get("stdin"), "args": data.get("args")},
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
    ext_map = {"python": ".py", "c": ".c", "cpp": ".cpp"}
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
        "args": data.get("args"),
    })
    db.log_audit(
        "code_sandbox_run",
        f"{lang} ({raw_name})",
        "success" if res.success else "error",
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


@app.route("/api/artifacts/open", methods=["POST"])
def api_artifact_open():
    data = request.json or {}
    path = Path(str(data.get("file_path") or ""))
    if not _is_authorized_artifact_path(path):
        return jsonify({"success": False, "error": "Access denied: path is outside authorized directories."}), 403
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
    if not _is_authorized_artifact_path(path):
        return jsonify({"success": False, "error": "Access denied: path is outside authorized directories."}), 403
    if not path.exists():
        return jsonify({"success": False, "error": "File not found."}), 404
    try:
        subprocess.Popen(["explorer", "/select,", str(path)], close_fds=True)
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
    if backend.is_executing:
        return jsonify({"success": False, "error": "Cannot unload model while a task is actively running."}), 409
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
    data = request.json or {}
    model = str(data.get("model") or backend.inference.get_preferred_info()[1]).strip()
    if not backend.inference.is_online(force_refresh=True):
        backend._ensure_ollama_running()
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
    targets = data.get("targets") or ["temp", "cache", "screenshots", "browser_cache", "pycache"]

    candidates: list[dict[str, Any]] = []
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
        "pycache": [
            (pc, "Python compiled bytecode cache")
            for pc in PROJECT_DIR.rglob("__pycache__")
            if ".venv" not in pc.parts and "dist" not in pc.parts
        ],
        "stale_builds": [(PROJECT_DIR / "build", "Intermediate PyInstaller build cache")],
    }
    now = time.time()
    try:
        protected_paths = db.get_referenced_attachment_paths()
    except Exception:
        protected_paths = set()
    for t in targets:
        for d, reason in target_dirs.get(t, []):
            if not d or not d.exists():
                continue
            for p in list(d.rglob("*")):
                if p.is_file():
                    try:
                        if str(p.resolve()).lower() in protected_paths:
                            continue
                    except Exception:
                        pass
                    if backend.is_executing and "uploads" in p.parts and (now - p.stat().st_mtime) < 1800:
                        continue
                    sz = p.stat().st_size
                    candidates.append({"path": str(p), "size_bytes": sz, "category": t, "reason": reason})
                    if not dry_run:
                        p.unlink(missing_ok=True)
            if not dry_run:
                for sub in sorted((x for x in d.rglob("*") if x.is_dir()), reverse=True):
                    try:
                        sub.rmdir()
                    except OSError:
                        pass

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
        return jsonify({"success": ok}), (200 if ok else 404)
    data = request.json or {}
    key = str(data.get("key") or "").strip()
    content = str(data.get("content") or "").strip()
    cat = str(data.get("category") or "fact").strip()
    if not key or not content:
        return jsonify({"success": False, "error": "Both key and content are required"}), 400
    ok = db.update_memory(memory_id, key, content, cat)
    return jsonify({"success": ok}), (200 if ok else 404)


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
    data = request.json or {}
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    cmd = str(wf.get("command_template") or "")
    for k, v in params.items():
        cmd = cmd.replace("{" + str(k) + "}", str(v))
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
    data = request.json or {}
    dev = data.get("device_index")
    if dev is None or dev == "":
        saved_dev = db.get_pref("voice_mic_device", "")
        dev = int(saved_dev) if str(saved_dev).strip().lstrip("-").isdigit() else None
    else:
        dev = int(dev)
    ok, msg = voice_manager.start_recording(device_index=dev)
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
        if not p.exists() or not p.is_file() or p.stat().st_size > 2 * 1024 * 1024:
            return ""
        bak_dir = APP_DATA_DIR / "undo_backups"
        bak_dir.mkdir(parents=True, exist_ok=True)
        bak = bak_dir / f"{uuid.uuid4().hex[:12]}_{p.name}"
        shutil.copy2(p, bak)
        return str(bak)
    except Exception:
        return ""


@app.route("/api/conversations/<conv_id>/meta", methods=["PATCH", "POST"])
def api_conversation_meta(conv_id: str):
    conv = db.get_conversation(conv_id)
    if not conv:
        return jsonify({"success": False, "error": "Conversation not found"}), 404
    data = request.json or {}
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
    data = request.json or {}
    try:
        message_id = int(data.get("message_id") or 0)
    except (TypeError, ValueError):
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
    data = request.json or {}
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
        if db.get_pref("active_project_id", "") == project_id:
            db.set_pref("active_project_id", "")
        ok = db.delete_project(project_id)
        return jsonify({"success": ok})
    data = request.json or {}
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
    data = request.json or {}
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
    data = request.json or {}
    title = str(data.get("title") or "").strip() or "Saved Item"
    content = str(data.get("content") or "")
    bm = db.add_bookmark(
        title=title,
        content=content,
        kind=str(data.get("kind") or "answer"),
        payload=data.get("payload") or {},
        conversation_id=str(data.get("conversation_id") or ""),
        message_id=int(data.get("message_id") or 0),
        project_id=str(data.get("project_id") or ""),
        tags=str(data.get("tags") or ""),
    )
    return jsonify({"success": True, "bookmark": bm})


@app.route("/api/bookmarks/<bookmark_id>", methods=["DELETE"])
def api_bookmark_delete(bookmark_id: str):
    return jsonify({"success": db.delete_bookmark(bookmark_id)})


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
    data = request.json or {}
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


@app.route("/api/vault/folders", methods=["GET", "POST"])
def api_vault_folders():
    if request.method == "GET":
        return jsonify({"folders": db.list_vault_folders()})
    data = request.json or {}
    raw_path = str(data.get("folder_path") or "").strip()
    label = str(data.get("label") or "").strip()
    if not raw_path:
        return jsonify({"success": False, "error": "Folder path is required."}), 400
    p = Path(os.path.expandvars(os.path.expanduser(raw_path))).resolve()
    ok, err = _is_safe_vault_dir(p)
    if not ok:
        return jsonify({"success": False, "error": err}), 400
    folder = db.register_vault_folder(str(p), label=label or p.name)
    stats = _index_vault_folder(folder["id"], str(p))
    folders = db.list_vault_folders()
    updated = next((f for f in folders if f["id"] == folder["id"]), folder)
    return jsonify({"success": True, "folder": updated, "stats": stats})


@app.route("/api/vault/folders/<folder_id>/reindex", methods=["POST"])
def api_vault_reindex(folder_id: str):
    folders = {f["id"]: f for f in db.list_vault_folders()}
    f = folders.get(folder_id)
    if not f:
        return jsonify({"success": False, "error": "Vault folder not found."}), 404
    stats = _index_vault_folder(folder_id, f["folder_path"])
    return jsonify({"success": not stats.get("error"), "stats": stats})


@app.route("/api/vault/folders/<folder_id>", methods=["DELETE"])
def api_vault_delete(folder_id: str):
    return jsonify({"success": db.remove_vault_folder(folder_id)})


@app.route("/api/vault/search", methods=["GET"])
def api_vault_search():
    q = request.args.get("q", "").strip()
    return jsonify({"results": db.search_vault_fts(q, limit=12)})


@app.route("/api/todos", methods=["GET", "POST"])
def api_todos():
    if request.method == "GET":
        pid = request.args.get("project_id", "").strip()
        inc = request.args.get("include_completed", "1").lower() in ("1", "true", "yes")
        return jsonify({"todos": db.list_todos(project_id=pid, include_completed=inc)})
    data = request.json or {}
    title = str(data.get("title") or "").strip()
    if not title:
        return jsonify({"success": False, "error": "Task title is required."}), 400
    todo = db.add_todo(
        title=title,
        due_at=float(data.get("due_at") or 0.0),
        project_id=str(data.get("project_id") or ""),
        conversation_id=str(data.get("conversation_id") or ""),
    )
    return jsonify({"success": True, "todo": todo})


@app.route("/api/todos/<todo_id>", methods=["PATCH", "DELETE"])
def api_todo_detail(todo_id: str):
    if request.method == "DELETE":
        return jsonify({"success": db.delete_todo(todo_id)})
    data = request.json or {}
    ok = db.toggle_todo(todo_id, bool(data.get("completed", True)))
    return jsonify({"success": ok})


@app.route("/api/undo", methods=["GET"])
def api_undo_list():
    return jsonify({"operations": db.list_file_ops(limit=30)})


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

    op_type = str(rec.get("op_type") or "")
    src = Path(rec["source_path"]) if rec.get("source_path") else None
    dst = Path(rec["target_path"]) if rec.get("target_path") else None
    bak = Path(rec["backup_path"]) if rec.get("backup_path") else None

    for check_p in (src, dst):
        if check_p is not None:
            ok, reason = backend.security.sandbox.validate_path(str(check_p), "move")
            if not ok:
                return jsonify({"success": False, "error": reason}), 403

    try:
        if op_type == "move" and src is not None and dst is not None:
            if not dst.exists() or src.exists():
                return jsonify({"success": False, "error": "Cannot revert move safely: target missing or source already exists."}), 400
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
        elif op_type == "copy" and dst is not None:
            if dst.exists() and dst.is_file():
                dst.unlink()
            else:
                return jsonify({"success": False, "error": "Copied file no longer present."}), 400
        elif op_type == "create" and src is not None:
            if src.exists() and src.is_file():
                src.unlink()
            else:
                return jsonify({"success": False, "error": "Created file no longer present."}), 400
        elif op_type in ("delete", "overwrite") and src is not None and bak is not None:
            if not bak.exists():
                return jsonify({"success": False, "error": "Backup file missing; cannot restore."}), 400
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bak, src)
        elif op_type == "organize" and bak is not None:
            if not bak.exists():
                return jsonify({"success": False, "error": "Organization manifest missing; cannot revert."}), 400
            moves = json.loads(bak.read_text(encoding="utf-8"))
            restored = 0
            for m in reversed(moves):
                m_src = Path(m["src"])
                m_dst = Path(m["dst"])
                if m_dst.exists() and not m_src.exists():
                    m_src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(m_dst), str(m_src))
                    restored += 1
                    try:
                        if m_dst.parent.exists() and not any(m_dst.parent.iterdir()):
                            m_dst.parent.rmdir()
                    except OSError:
                        pass
            if restored == 0:
                return jsonify({"success": False, "error": "No moved files could be restored (files changed externally)."}), 400
        else:
            return jsonify({"success": False, "error": "Unsupported undo entry."}), 400

        db.mark_file_op_undone(op_id)
        return jsonify({"success": True, "message": f"Reverted {op_type}: {rec.get('detail', '')}"})
    except Exception as e:
        return jsonify({"success": False, "error": f"Undo failed: {e}"}), 500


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

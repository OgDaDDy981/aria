"""
ARIA — Web Server & Agent Command Center Backend (v3.0)
Provides REST API & Real-time SSE streaming for the autonomous desktop AI agent.
Features:
  - Interactive Human-In-The-Loop (HITL) approval protocol via SSE and REST
  - Dynamic local Ollama model management and health diagnostics
  - Real-time ReAct loop state streaming (thoughts, tool calls, results, observations)
  - Remote control security layer with token-based authentication
  - Direct execution cancellation & emergency stop
"""

import os
import threading
import time
import json
import uuid
import queue
from pathlib import Path
from flask import Flask, request, jsonify, send_from_directory, Response
from flask_cors import CORS

import sys
sys.path.insert(0, str(Path(__file__).parent))
from config import SUPPORTED_PROVIDERS, DEFAULT_MODEL, SERVER_HOST, SERVER_PORT
from memory.key_store import save_model_preference, load_model_preference
from memory.history import ConversationMemory
from models.router import ModelRouter, CLIENT_CLASSES
from core.interpreter import TaskInterpreterPlanner, _is_simple_chat
from core.executor import Executor, ExecutionResult
from core.task_manager import task_manager, TaskState
from core.feedback import FeedbackLoop
from tools.registry import ToolRegistry
from tools.file_manager import FileManagerTool
from tools.content_generator import ContentGeneratorTool
from tools.app_launcher import AppLauncherTool
from tools.office_suite import OfficeSuiteTool
from tools.code_runner import CodeRunnerTool
from tools.browser_control import BrowserControlTool
from tools.system_info import SystemInfoTool
from tools.vision_control import VisionControlTool
from safety.permissions import PermissionManager
from memory.logger import logger

app = Flask(__name__, static_folder="web")
CORS(app)


class AriaBackend:
    """Core runtime managing intelligence, executor, permissions, and tool orchestration."""

    def __init__(self):
        self.permissions = PermissionManager()
        self.router = ModelRouter()
        self.brain = TaskInterpreterPlanner(self.router)
        self.feedback = FeedbackLoop(self.router)
        self.memory = ConversationMemory()
        
        # Tools Registry
        self.tools = ToolRegistry()
        self.tools.register("file_manager", FileManagerTool(self.permissions.sandbox))
        self.tools.register("content_generator", ContentGeneratorTool(self.router))
        self.tools.register("app_launcher", AppLauncherTool())
        self.tools.register("office_suite", OfficeSuiteTool(self.permissions.sandbox))
        self.tools.register("code_runner", CodeRunnerTool(self.permissions.sandbox))
        self.tools.register("browser_control", BrowserControlTool())
        self.tools.register("system_info", SystemInfoTool())
        self.tools.register("vision_control", VisionControlTool(router=self.router))
        
        self.executor = Executor(self.tools, self.permissions, self.feedback)
        
        # Human-In-The-Loop Pending Approvals
        self._pending_permissions: dict[str, dict] = {}
        
        # Configure Real HITL callbacks
        self.executor.set_hitl_callbacks(
            ask_permission=self._ask_permission_web,
            ask_input=lambda t, m: "Acknowledged",
            show_info=lambda t, m: logger.info(f"{t}: {m}")
        )
        
        self.is_executing = False
        self._current_task_id = None
        self._current_command = None
        self._task_events = []
        self._task_result = None
        
        self._ensure_ollama_running()
        self._load_settings()

    def _ask_permission_web(self, title: str, message: str) -> bool:
        """
        Pauses executor thread, dispatches SSE approval event to frontend,
        and awaits user decision via /api/permission_response.
        """
        req_id = str(uuid.uuid4())[:8]
        event = threading.Event()
        
        self._pending_permissions[req_id] = {
            "title": title,
            "message": message,
            "event": event,
            "approved": False,
        }
        
        # Push event into task event stream
        self._task_events.append({
            "type": "permission_request",
            "id": req_id,
            "title": title,
            "message": message,
            "timestamp": time.time(),
        })
        
        logger.warning(f"HITL Approval required: {title} (ID: {req_id})", "SECURITY")
        
        # Wait up to 120 seconds for user action in UI
        event.wait(timeout=120)
        
        perm = self._pending_permissions.pop(req_id, {})
        approved = perm.get("approved", False)
        logger.info(f"HITL Decision for {req_id}: {'APPROVED' if approved else 'DENIED'}", "SECURITY")
        return approved

    def _ensure_ollama_running(self):
        """Ensure local Ollama service is reachable, or launch detached process."""
        if self.router.is_online():
            logger.info("Ollama engine verified active.", "SYSTEM")
            return

        logger.info("Local Ollama not reachable — auto-starting background service...", "SYSTEM")
        try:
            import subprocess, shutil
            os.environ["OLLAMA_NO_CLOUD"] = "1"
            local_app = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
            exe = local_app if os.path.exists(local_app) else shutil.which("ollama")
            if exe:
                creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                env = os.environ.copy()
                env["OLLAMA_NO_CLOUD"] = "1"
                subprocess.Popen([exe, "serve"], env=env, creationflags=creationflags)
                time.sleep(2.5)
                if self.router.is_online():
                    logger.info("Ollama engine successfully started in background (cloud disabled).", "SYSTEM")
        except Exception as e:
            logger.warning(f"Could not auto-start Ollama: {e}", "SYSTEM")

    def _load_settings(self):
        """Load persisted model preferences."""
        prefs = load_model_preference()
        saved_model = prefs.get("model", DEFAULT_MODEL)
        installed = self.router.get_installed_models()
        if installed and saved_model not in installed:
            saved_model = installed[0]
            save_model_preference("ollama", saved_model)
        self.router.set_preferred("ollama", saved_model)
        logger.info(f"Active model for ARIA session: ollama/{saved_model}", "SYSTEM")

    def recreate_executor(self):
        """Force stops ongoing task and resets executor state immediately."""
        self.executor.cancel()
        # Release any pending HITL events
        for req in self._pending_permissions.values():
            req["approved"] = False
            req["event"].set()
        self._pending_permissions.clear()

        self.router.clear_dead_models()
        self.executor = Executor(self.tools, self.permissions, self.feedback)
        self.executor.set_hitl_callbacks(
            ask_permission=self._ask_permission_web,
            ask_input=lambda t, m: "Acknowledged",
            show_info=lambda t, m: logger.info(f"{t}: {m}")
        )
        self.is_executing = False
        self._task_events = []
        self._task_result = None
        logger.warning("Emergency stop executed. State cleanly reset.", "SYSTEM")


backend = AriaBackend()


# ── Security & Remote Access Middleware ──────────────────────────────────────

@app.before_request
def check_remote_auth():
    """Protect non-localhost access with authorization token if remote is enabled."""
    client_ip = request.remote_addr
    is_local = client_ip in ("127.0.0.1", "localhost", "::1")
    if is_local:
        return None  # Local traffic always permitted

    # Remote traffic check
    prefs = load_model_preference()
    remote_enabled = prefs.get("remote_access_enabled", False)
    if not remote_enabled:
        return jsonify({"error": "Remote access is disabled on this ARIA host."}), 403

    token = prefs.get("remote_token", "")
    auth_header = request.headers.get("Authorization", "")
    req_token = request.args.get("token", "")
    if auth_header.startswith("Bearer "):
        req_token = auth_header[7:]

    if not token or req_token != token:
        return jsonify({"error": "Unauthorized remote access token."}), 401


# ── Static UI Routes ─────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory("web", "index.html")

@app.route("/<path:path>")
def serve_static(path):
    return send_from_directory("web", path)


# ── REST API Endpoints ───────────────────────────────────────────────────────

@app.route("/api/status", methods=["GET"])
def get_status():
    installed = backend.router.get_installed_models()
    active_prov, active_model = backend.router.get_preferred_info()
    online = backend.router.is_online()
    return jsonify({
        "ready": not backend.is_executing,
        "ollama_online": online,
        "configured": True,
        "current_model": active_model or DEFAULT_MODEL,
        "models": installed or [DEFAULT_MODEL],
        "is_executing": backend.is_executing,
        "stats": backend.router._perf_tracker.get_stats(),
    })


@app.route("/api/models", methods=["GET"])
def get_models():
    """Return live list of installed local Ollama models."""
    models = backend.router.get_installed_models()
    active_prov, active_model = backend.router.get_preferred_info()
    return jsonify({
        "models": models or [DEFAULT_MODEL],
        "active_model": active_model or DEFAULT_MODEL,
        "online": backend.router.is_online(),
    })


@app.route("/api/settings", methods=["GET"])
def get_settings():
    active_prov, active_model = backend.router.get_preferred_info()
    installed = backend.router.get_installed_models()
    prefs = load_model_preference()
    return jsonify({
        "provider": "ollama",
        "model": active_model or DEFAULT_MODEL,
        "models": installed or [DEFAULT_MODEL],
        "remote_access_enabled": prefs.get("remote_access_enabled", False),
        "remote_token": prefs.get("remote_token", "aria-token-1234"),
    })


@app.route("/api/settings", methods=["POST"])
def update_settings():
    data = request.json or {}
    model = data.get("model", "").strip()
    remote_enabled = data.get("remote_access_enabled")
    remote_token = data.get("remote_token")

    prefs = load_model_preference()
    if model:
        save_model_preference("ollama", model)
        backend.router.set_preferred("ollama", model)
    if remote_enabled is not None:
        prefs["remote_access_enabled"] = bool(remote_enabled)
    if remote_token:
        prefs["remote_token"] = str(remote_token).strip()

    from config import PREFERENCES_FILE
    PREFERENCES_FILE.write_text(json.dumps(prefs, indent=2), encoding="utf-8")

    return jsonify({"success": True, "message": f"Settings updated (Active Model: {model or backend.router.get_preferred_info()[1]})."})


@app.route("/api/permission_response", methods=["POST"])
def permission_response():
    """User approved or denied a pending high-risk action in the web UI."""
    data = request.json or {}
    req_id = data.get("id")
    approved = bool(data.get("approved", False))
    
    perm = backend._pending_permissions.get(req_id)
    if perm:
        perm["approved"] = approved
        perm["event"].set()
        logger.info(f"Received human permission for {req_id}: {approved}", "SECURITY")
        return jsonify({"success": True, "approved": approved})
    
    return jsonify({"success": False, "error": "Request ID expired or not found"}), 404


@app.route("/api/test_connection", methods=["POST"])
def test_connection():
    data = request.json or {}
    model = data.get("model", "") or backend.router.get_preferred_info()[1]
    
    if not backend.router.is_online():
        backend._ensure_ollama_running()

    try:
        client = OllamaClient("ollama", model)
        if not client.initialize():
            return jsonify({"success": False, "error": "Could not connect to Ollama on http://127.0.0.1:11434"})
        
        t0 = time.time()
        resp = client.generate("Respond with OK", "You are a test assistant.")
        dt = time.time() - t0
        if resp.success:
            return jsonify({
                "success": True,
                "message": f"Verified! Model '{model}' responded in {dt:.2f}s: {resp.text.strip()[:60]}",
                "latency_s": round(dt, 2),
            })
        else:
            return jsonify({"success": False, "error": resp.error or "Model request failed."})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/chat", methods=["POST"])
def chat():
    data = request.json or {}
    command = data.get("command", "").strip()

    if not command:
        return jsonify({"success": False, "error": "Empty command"})
    if backend.is_executing:
        return jsonify({"success": False, "error": "ARIA is currently executing another task."})

    backend.router.clear_dead_models()
    ctx = backend.memory.get_context_string()

    # Fast conversational Q&A
    if _is_simple_chat(command):
        plan = backend.brain.interpret_and_plan(command, context=ctx)
        if plan.direct_response:
            backend.memory.add_interaction(command, plan.direct_response)
            return jsonify({
                "success": True,
                "type": "chat",
                "response": plan.direct_response,
                "model": backend.router.get_preferred_info()[1]
            })
        elif plan.error:
            return jsonify({"success": False, "error": plan.error})

    # Autonomous agentic task stream
    active_prov, active_model = backend.router.get_preferred_info()
    task = task_manager.create_task(command, model_used=active_model)
    backend.is_executing = True
    backend._current_task_id = task.task_id

    def run_task():
        task.started_at = time.time()
        task.emit_event("task_started", {
            "model": active_model
        }, new_state=TaskState.RUNNING)

        def event_cb(event):
            evt_type = event.get("type", "update")
            task.emit_event(evt_type, event)

        try:
            result = backend.executor.execute_react_loop(
                command, backend.brain, event_callback=event_cb, context_string=ctx
            )
            backend.memory.add_interaction(command, result.summary or result.final_output)
            task.result = result
            task.final_output = result.final_output or result.summary or ""
            task.completed_at = time.time()

            task.emit_event("complete", {
                "success": result.success,
                "summary": result.summary,
                "final_output": task.final_output,
                "error": result.error or ""
            }, new_state=TaskState.COMPLETED if result.success else TaskState.FAILED)
        except Exception as e:
            logger.error(f"Execution crashed: {e}", "SERVER")
            task.error = str(e)
            task.completed_at = time.time()
            task.emit_event("task_failed", {
                "error": str(e)
            }, new_state=TaskState.FAILED)
            task.emit_event("complete", {
                "success": False,
                "summary": f"Execution error: {e}",
                "final_output": f"Execution error: {e}",
                "error": str(e)
            })
        finally:
            backend.is_executing = False

    threading.Thread(target=run_task, daemon=True).start()
    return jsonify({
        "success": True,
        "type": "stream",
        "task_id": task.task_id,
        "model": active_model
    })


@app.route("/api/task_stream/<task_id>", methods=["GET"])
def task_stream(task_id):
    """SSE endpoint streaming live execution events to web command center with keep-alives."""
    task = task_manager.get_task(task_id)
    if not task:
        # Fallback if task ID not found in manager yet
        return jsonify({"success": False, "error": f"Task {task_id} not found"}), 404

    event_q, unsubscribe = task.subscribe()

    def event_generator():
        try:
            while True:
                try:
                    # Wait for next event with a 4-second timeout to allow keep-alives
                    event = event_q.get(timeout=4.0)
                    yield f"data: {json.dumps(event)}\n\n"

                    # If this is a terminal event, terminate the stream
                    if event.get("type") in ("complete", "task_completed", "task_failed", "task_cancelled"):
                        if task.state in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED):
                            # Drain any remaining pending events
                            while not event_q.empty():
                                try:
                                    rem = event_q.get_nowait()
                                    yield f"data: {json.dumps(rem)}\n\n"
                                except Exception:
                                    break
                            return
                except queue.Empty:
                    # Check if task is already finished
                    if task.state in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED):
                        return
                    # Send keep-alive comment so browser/proxy never drops the connection during long inference
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe()

    return Response(event_generator(), mimetype="text/event-stream", headers={
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no',
        'Connection': 'keep-alive'
    })


@app.route("/api/stream_logs", methods=["GET"])
def stream_logs():
    """SSE endpoint streaming live system logs to web console."""
    log_q, unsubscribe = logger.subscribe()

    def generate():
        try:
            # 1. Send recent history on initial connect
            for item in logger.get_recent(25):
                yield f"data: {json.dumps(item)}\n\n"

            # 2. Stream live log entries with 10s keep-alive
            while True:
                try:
                    entry = log_q.get(timeout=10.0)
                    yield f"data: {json.dumps(entry)}\n\n"
                except queue.Empty:
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe()

    return Response(generate(), mimetype="text/event-stream", headers={
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no',
        'Connection': 'keep-alive'
    })


@app.route("/api/tasks", methods=["GET"])
def get_tasks():
    """Return recent task history."""
    tasks = [t.to_dict() for t in task_manager._tasks.values()]
    return jsonify({"tasks": tasks})


@app.route("/api/cancel", methods=["POST"])
def cancel():
    cancelled = task_manager.cancel_active_task("Emergency Stop requested by user.")
    if backend.is_executing or cancelled:
        backend.recreate_executor()
        return jsonify({"success": True, "message": "Emergency Stop engaged. Execution terminated."})
    return jsonify({"success": False, "message": "No task currently running."})


@app.route("/api/reset", methods=["POST"])
def reset():
    backend.memory.clear()
    return jsonify({"success": True, "message": "Conversation context cleared."})


@app.route("/api/logs", methods=["GET"])
def get_logs():
    return jsonify({"logs": logger.get_recent(50)})


def start_server():
    """Start local web server on configured host and port."""
    prefs = load_model_preference()
    host = "0.0.0.0" if prefs.get("remote_access_enabled", False) else SERVER_HOST
    app.run(host=host, port=SERVER_PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    start_server()

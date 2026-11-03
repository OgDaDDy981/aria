"""
ARIA — Web Server Backend (v2.0 — SSE Streaming)
Provides a local REST API with SSE streaming for ReAct loop execution.
"""

import os
import threading
import time
import json
import uuid
from pathlib import Path
from flask import Flask, request, jsonify, send_from_directory, Response
from flask_cors import CORS

from config import SUPPORTED_PROVIDERS
from memory.key_store import get_configured_providers, save_model_preference, load_model_preference
from memory.history import ConversationMemory
from memory.quota_tracker import QuotaTracker
from models.router import ModelRouter, CLIENT_CLASSES
from core.interpreter import TaskInterpreterPlanner, _is_simple_chat
from core.executor import Executor, ExecutionResult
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

# ── Backend State ─────────────────────────────────────────────────────────────
class AriaBackend:
    def __init__(self):
        self.permissions = PermissionManager()
        self.router = ModelRouter()
        self.brain = TaskInterpreterPlanner(self.router)
        self.feedback = FeedbackLoop(self.router)
        self.memory = ConversationMemory()
        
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
        
        # Override HITL to automatically approve for now
        self.executor.set_hitl_callbacks(
            ask_permission=lambda t, m: True,
            ask_input=lambda t, m: "User input required (skipped in web mode)",
            show_info=lambda t, m: logger.info(f"{t}: {m}")
        )
        
        self.is_executing = False
        self.execution_thread = None
        
        # ReAct streaming state
        self._current_task_id = None
        self._current_command = None
        self._task_events = []
        self._task_result = None
        
        self._ensure_ollama_running()
        self._load_settings()
        
    def _ensure_ollama_running(self):
        """Ensure local Ollama engine is running on localhost:11434."""
        try:
            import urllib.request
            urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=1.0)
            return
        except Exception:
            pass

        logger.info("Local Ollama not reachable — attempting background auto-start...", "SYSTEM")
        try:
            import subprocess, shutil, sys
            local_app = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
            exe = local_app if os.path.exists(local_app) else shutil.which("ollama")
            if exe:
                creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                subprocess.Popen([exe, "serve"], creationflags=creationflags)
                time.sleep(2.0)
                logger.info("Ollama engine auto-started in background.", "SYSTEM")
        except Exception as e:
            logger.warning(f"Could not auto-start Ollama: {e}", "SYSTEM")
        
    def _load_settings(self):
        """Load saved model preference from disk, or use default."""
        configured = get_configured_providers()
        if not configured:
            return
        
        # Load persisted preference
        prefs = load_model_preference()
        saved_provider = prefs.get("provider")
        saved_model = prefs.get("model")
        
        if not saved_provider or saved_provider not in configured:
            saved_provider = configured[0]
            saved_model = SUPPORTED_PROVIDERS.get(saved_provider, {}).get("default_model", "")

        all_models = SUPPORTED_PROVIDERS.get(saved_provider, {}).get("models", [])
        if all_models and saved_model not in all_models:
            saved_model = SUPPORTED_PROVIDERS.get(saved_provider, {}).get("default_model", "")
            save_model_preference(saved_provider, saved_model)

        tracker = QuotaTracker()
        
        # Smart fallback if the saved model is exhausted
        if tracker.is_exhausted(saved_model):
            logger.warning(f"Preferred model {saved_model} is exhausted today. Looking for fallback...", "SYSTEM")
            for fallback_model in all_models:
                if not tracker.is_exhausted(fallback_model):
                    logger.info(f"Smart Startup: Auto-switched to {fallback_model} due to quota.", "SYSTEM")
                    saved_model = fallback_model
                    save_model_preference(saved_provider, saved_model)
                    break

        self.router.set_preferred(saved_provider, saved_model)
        logger.info(f"Active model for session: {saved_provider}/{saved_model}", "SYSTEM")

    def recreate_executor(self):
        """Instantly abandons the old executor state and creates a fresh one."""
        self.executor.cancel()  # Signal the old one just in case
        self.router.clear_dead_models()  # Clear transient error locks so new tasks work immediately
        self.executor = Executor(self.tools, self.permissions, self.feedback)
        self.executor.set_hitl_callbacks(
            ask_permission=lambda t, m: True,
            ask_input=lambda t, m: "User input required (skipped in web mode)",
            show_info=lambda t, m: logger.info(f"{t}: {m}")
        )
        self.is_executing = False
        self._task_events = []
        self._task_result = None
        # Clear clipboard to prevent residual content from leaking
        try:
            import pyperclip
            pyperclip.copy('')
        except Exception:
            pass
        logger.warning("Executor was force-recreated. Previous thread abandoned.", "SYSTEM")


backend = AriaBackend()

# ── API Endpoints ────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory("web", "index.html")

@app.route("/<path:path>")
def serve_static(path):
    return send_from_directory("web", path)

@app.route("/api/status", methods=["GET"])
def get_status():
    return jsonify({
        "ready": not backend.is_executing,
        "configured": len(get_configured_providers()) > 0,
        "providers": SUPPORTED_PROVIDERS,
        "current_model": backend.router.get_preferred_info()[1] or "llava"
    })

@app.route("/api/settings", methods=["GET"])
def get_settings():
    """Return current model settings and configuration state so frontend can sync."""
    prov, model = backend.router.get_preferred_info()
    active_prov = "ollama"
    active_model = model or SUPPORTED_PROVIDERS["ollama"]["default_model"]
    return jsonify({
        "provider": active_prov,
        "model": active_model,
        "configured_providers": ["ollama"],
        "has_key": True,
        "models": SUPPORTED_PROVIDERS["ollama"]["models"]
    })

@app.route("/api/test_connection", methods=["POST"])
def test_connection():
    data = request.json or {}
    model = data.get("model", "") or SUPPORTED_PROVIDERS["ollama"]["default_model"]
    
    cls = CLIENT_CLASSES.get("ollama")
    if not cls:
        return jsonify({"success": False, "error": "Local Ollama client class not found."})
        
    try:
        client = cls("ollama", model)
        if not client.initialize():
            return jsonify({"success": False, "error": "Failed to connect to local Ollama. Is Ollama running on http://localhost:11434?"})
        resp = client.generate("Hi! Connection test.", "Reply with 'OK'")
        if resp.success:
            reply = resp.text.strip().replace("\n", " ")[:60]
            return jsonify({"success": True, "message": f"Local AI verified! {model} responded: {reply}"})
        else:
            return jsonify({"success": False, "error": resp.error or "Model request failed."})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})

@app.route("/api/settings", methods=["POST"])
def update_settings():
    data = request.json or {}
    provider = "ollama"
    model = data.get("model", "") or SUPPORTED_PROVIDERS["ollama"]["default_model"]
    
    save_model_preference(provider, model)
    backend.router.set_preferred(provider, model)
    logger.info(f"Local AI model preference saved to disk: {provider}/{model}", "SYSTEM")
        
    return jsonify({
        "success": True, 
        "message": f"Local model set to {model}."
    })


@app.route("/api/chat", methods=["POST"])
def chat():
    data = request.json
    command = data.get("command", "").strip()
    
    if not command:
        return jsonify({"success": False, "error": "Empty command"})
    if backend.is_executing:
        return jsonify({"success": False, "error": "ARIA is already executing a task."})
    
    # Clear transient error locks so each new user command starts fresh
    backend.router.clear_dead_models()

    # Check if it's a simple chat (no tools needed)
    ctx = backend.memory.get_context_string()
    
    if _is_simple_chat(command):
        # Direct LLM answer - no streaming needed
        plan = backend.brain.interpret_and_plan(command, context=ctx)
        if plan.direct_response:
            backend.memory.add_interaction(command, plan.direct_response)
            return jsonify({"success": True, "type": "chat", "response": plan.direct_response})
        elif plan.error:
            return jsonify({"success": False, "error": plan.error})
    
    # Agentic task — return task_id for SSE streaming
    task_id = str(uuid.uuid4())[:8]
    backend.is_executing = True
    backend._current_task_id = task_id
    backend._current_command = command
    
    # Start execution in background thread
    def run_react():
        try:
            events = []
            def event_cb(event):
                events.append(event)
                backend._task_events = events
            
            result = backend.executor.execute_react_loop(
                command, backend.brain, event_callback=event_cb, context_string=ctx
            )
            backend.memory.add_interaction(command, result.summary)
            backend._task_result = result
        except Exception as e:
            logger.error(f"ReAct loop crashed: {e}", "SERVER")
            backend._task_result = ExecutionResult(
                command=command, success=False, step_results=[], 
                summary=str(e), error=str(e)
            )
        finally:
            backend.is_executing = False
    
    backend._task_events = []
    backend._task_result = None
    threading.Thread(target=run_react, daemon=True).start()
    
    return jsonify({"success": True, "type": "stream", "task_id": task_id})


@app.route("/api/task_stream/<task_id>", methods=["GET"])
def task_stream(task_id):
    """SSE endpoint for streaming ReAct loop events to the frontend."""
    def generate():
        sent_count = 0
        while True:
            events = getattr(backend, '_task_events', [])
            while sent_count < len(events):
                event = events[sent_count]
                yield f"data: {json.dumps(event)}\n\n"
                sent_count += 1
            
            result = getattr(backend, '_task_result', None)
            if result is not None:
                # Send any remaining events
                events = getattr(backend, '_task_events', [])
                while sent_count < len(events):
                    event = events[sent_count]
                    yield f"data: {json.dumps(event)}\n\n"
                    sent_count += 1
                # Send final result
                final = {
                    "type": "complete",
                    "success": result.success,
                    "summary": result.summary,
                    "error": result.error or ""
                }
                yield f"data: {json.dumps(final)}\n\n"
                return
            
            if not backend.is_executing and result is None:
                yield f'data: {json.dumps({"type": "error", "content": "Task terminated unexpectedly"})}\n\n'
                return
            
            time.sleep(0.1)
    
    return Response(generate(), mimetype="text/event-stream", headers={
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no'
    })


@app.route("/api/cancel", methods=["POST"])
def cancel():
    if backend.is_executing:
        backend.recreate_executor()
        return jsonify({"success": True, "message": "Instantly Terminated."})
    return jsonify({"success": False, "message": "Not executing."})


@app.route("/api/reset", methods=["POST"])
def reset():
    """Reset conversation memory."""
    backend.memory.clear()
    return jsonify({"success": True})


@app.route("/api/logs", methods=["GET"])
def get_logs():
    return jsonify({"logs": logger.get_recent(50)})

@app.route("/api/stream_logs", methods=["GET"])
def stream_logs():
    def event_stream():
        q = logger.subscribe()
        while True:
            try:
                # Block until a new log entry is available
                entry = q.get(timeout=30) # Keep-alive timeout
                yield f"data: {json.dumps(entry)}\n\n"
            except Exception:
                # Send a keep-alive ping to prevent connection timeout
                yield ": keep-alive\n\n"

    return Response(event_stream(), mimetype="text/event-stream")

def start_server():
    app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=False)

if __name__ == "__main__":
    start_server()

"""
ARIA — Opt-In Local MCP Client Adapter (Stdio JSON-RPC 2.0, Phase 4)
Disabled by default unless explicitly enabled and configured by the user.
Registers discovered local MCP tools cleanly into ARIA's ToolRegistry while obeying:
  - TaskContract tool-budget ceiling (<= 10 tools/step via ToolRegistry.get_ollama_tools)
  - Conservative SecurityEngine gating (PermissionLevel.ASK for external MCP side effects)
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
import weakref
from collections import deque
from pathlib import Path
from typing import Any, Optional

from core.lifecycle import lifecycle_manager
from memory.logger import logger
from safety.security import PermissionLevel, SideEffectCategory, wrap_untrusted_content
from tools.registry import ToolRegistry, ToolResult

_CMD_SHELL_META_CHARS = ("&", "|", "%", "^", "\r", "\n", "<", ">", ";")
_FORBIDDEN_ENV_OVERRIDES = frozenset({
    "PATH", "PYTHONPATH", "PYTHONHOME", "NODE_OPTIONS", "LD_PRELOAD",
    "DYLD_INSERT_LIBRARIES", "COMSPEC", "PATHEXT",
})
_SENSITIVE_ENV_SUBSTRS = (
    "API_KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL",
    "PRIVATE_KEY", "ACCESS_KEY", "OPENAI", "ANTHROPIC", "GEMINI",
    "HUGGINGFACE", "HF_", "AWS_", "AZURE_", "GITHUB_", "GOOGLE_APPLICATION",
)


def _is_sensitive_env_key(key: str) -> bool:
    ku = str(key or "").upper()
    return any(tok in ku for tok in _SENSITIVE_ENV_SUBSTRS)


def _build_isolated_mcp_env(overrides: dict[str, str]) -> dict[str, str]:
    clean_env: dict[str, str] = {
        k: v for k, v in os.environ.items() if not _is_sensitive_env_key(k)
    }
    for k, v in (overrides or {}).items():
        ks = str(k).strip()
        if not ks:
            continue
        if ks.upper() in _FORBIDDEN_ENV_OVERRIDES:
            raise ValueError(f"Disallowed MCP environment override: '{ks}'.")
        clean_env[ks] = str(v)
    return clean_env


def _validate_mcp_command(command: str, args: list[str]) -> None:
    cmd_s = str(command or "").strip()
    if not cmd_s:
        raise ValueError("MCP server command is required.")
    is_batch = os.name == "nt" and Path(cmd_s).suffix.lower() in (".cmd", ".bat")
    if is_batch:
        for part in (cmd_s, *(str(a) for a in (args or []))):
            if any(ch in part for ch in _CMD_SHELL_META_CHARS):
                raise ValueError("Rejected shell metacharacters in .cmd/.bat MCP command or arguments.")


class StdioMCPClient:
    """Minimal local stdio JSON-RPC 2.0 client implementing MCP initialize / tools/list / tools/call."""

    def __init__(self, name: str, command: str, args: list[str] | None = None, env: dict[str, str] | None = None) -> None:
        self.name = name
        self.command = command
        self.args = list(args or [])
        self.env = dict(env or {})
        self._proc: Optional[subprocess.Popen[str]] = None
        self._req_id = 0
        self._lock = threading.Lock()
        self._connect_lock = threading.Lock()
        self._closing = False
        self._stdout_q: "queue.Queue[Optional[str]]" = queue.Queue()
        self._stderr_tail: deque[str] = deque(maxlen=64)
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None

    def _start_io_threads(self, proc: subprocess.Popen[str]) -> None:
        self._stdout_q = queue.Queue()
        self._stderr_tail.clear()

        def _read_stdout() -> None:
            try:
                if proc.stdout is not None:
                    for line in proc.stdout:
                        self._stdout_q.put(line)
            except Exception:
                pass
            finally:
                self._stdout_q.put(None)

        def _drain_stderr() -> None:
            try:
                if proc.stderr is not None:
                    for line in proc.stderr:
                        if line:
                            self._stderr_tail.append(line.rstrip("\r\n")[:256])
            except Exception:
                pass

        self._stdout_thread = threading.Thread(target=_read_stdout, daemon=True, name=f"mcp-stdout:{self.name}")
        self._stderr_thread = threading.Thread(target=_drain_stderr, daemon=True, name=f"mcp-stderr:{self.name}")
        self._stdout_thread.start()
        self._stderr_thread.start()

    def connect(self) -> list[dict[str, Any]]:
        if lifecycle_manager.is_shutting_down:
            raise RuntimeError("ARIA is shutting down.")
        with self._connect_lock:
            if self._proc is not None and self._proc.poll() is None:
                tools_resp = self._rpc("tools/list", {})
                return list((tools_resp or {}).get("tools") or []) if isinstance(tools_resp, dict) else []
            _validate_mcp_command(self.command, self.args)
            run_env = _build_isolated_mcp_env(self.env)
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            self._proc = subprocess.Popen(
                [self.command, *self.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=run_env,
                creationflags=flags,
                shell=False,
            )
            self._start_io_threads(self._proc)
            lifecycle_manager.register_process(
                self._proc,
                f"mcp:{self.name}",
                category="mcp",
                dependency_key="mcp",
                stop_fn=self.close,
            )
            try:
                self._rpc("initialize", {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "ARIA", "version": "3.0.0"},
                })
                self._notify("notifications/initialized", {})
                tools_resp = self._rpc("tools/list", {})
                return list((tools_resp or {}).get("tools") or []) if isinstance(tools_resp, dict) else []
            except Exception:
                self.close()
                raise

    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if lifecycle_manager.is_shutting_down:
            raise RuntimeError("ARIA is shutting down.")
        with lifecycle_manager.dependency_lease("mcp", owner=f"mcp:{self.name}"):
            with self._connect_lock:
                if self._proc is None or self._proc.poll() is not None:
                    self._connect_locked()
            return self._rpc("tools/call", {"name": tool_name, "arguments": dict(arguments or {})}) or {}

    def _connect_locked(self) -> list[dict[str, Any]]:
        _validate_mcp_command(self.command, self.args)
        run_env = _build_isolated_mcp_env(self.env)
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self._proc = subprocess.Popen(
            [self.command, *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=run_env,
            creationflags=flags,
            shell=False,
        )
        self._start_io_threads(self._proc)
        lifecycle_manager.register_process(
            self._proc,
            f"mcp:{self.name}",
            category="mcp",
            dependency_key="mcp",
            stop_fn=self.close,
        )
        self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "ARIA", "version": "3.0.0"},
        })
        self._notify("notifications/initialized", {})
        tools_resp = self._rpc("tools/list", {})
        return list((tools_resp or {}).get("tools") or []) if isinstance(tools_resp, dict) else []

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            return
        line = json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
        self._proc.stdin.write(line + "\n")
        self._proc.stdin.flush()

    def _rpc(self, method: str, params: dict[str, Any], timeout: float = 30.0) -> Any:
        eff_timeout = max(0.5, float(timeout))
        deadline = time.monotonic() + eff_timeout
        with self._lock:
            if not self._proc or not self._proc.stdin or not self._proc.stdout:
                raise RuntimeError(f"MCP server '{self.name}' is not running.")
            self._req_id += 1
            rid = self._req_id
            payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"MCP server '{self.name}' timed out waiting for '{method}' after {eff_timeout:.1f}s.")
                try:
                    raw_line = self._stdout_q.get(timeout=remaining)
                except queue.Empty as exc:
                    raise TimeoutError(f"MCP server '{self.name}' timed out waiting for '{method}' after {eff_timeout:.1f}s.") from exc
                if raw_line is None:
                    err_out = "\n".join(self._stderr_tail).strip()
                    raise RuntimeError(f"MCP server '{self.name}' closed unexpectedly: {err_out[:240]}")
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    msg = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("id") == rid:
                    if msg.get("error"):
                        err_val = msg["error"]
                        err_msg = err_val.get("message") if isinstance(err_val, dict) else err_val
                        raise RuntimeError(str(err_msg or err_val))
                    return msg.get("result")

    def close(self) -> None:
        with self._lock:
            if self._closing or self._proc is None:
                return
            self._closing = True
            proc_ref = self._proc
            self._proc = None
            out_t = self._stdout_thread
            err_t = self._stderr_thread
            self._stdout_thread = None
            self._stderr_thread = None
        try:
            # Close stdin first to signal EOF cleanly, then stop process BEFORE closing stdout/stderr
            # so Windows reader threads never deadlock inside CRT close().
            if proc_ref.stdin is not None:
                try:
                    proc_ref.stdin.close()
                except Exception:
                    pass
            try:
                lifecycle_manager.stop_process(proc_ref.pid, wait_s=1.5, respect_lease=False)
            except Exception:
                try:
                    proc_ref.terminate()
                    proc_ref.wait(timeout=1.5)
                except Exception:
                    try:
                        proc_ref.kill()
                        proc_ref.wait(timeout=0.5)
                    except Exception:
                        pass
            for stream in (proc_ref.stdout, proc_ref.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            for th in (out_t, err_t):
                if th is not None and th.is_alive() and th is not threading.current_thread():
                    th.join(timeout=0.4)
            try:
                lifecycle_manager.unregister_process(proc_ref)
            except Exception:
                pass
            self._stdout_q.put(None)
        finally:
            with self._lock:
                self._closing = False


class MCPToolWrapper:
    """Exposes a single remote local-MCP tool safely inside ARIA's ToolRegistry."""

    def __init__(
        self,
        *,
        aria_tool_name: str,
        remote_tool_name: str,
        description: str,
        input_schema: dict[str, Any],
        client: StdioMCPClient,
        read_only_hint: bool = False,
        trust_level: str = "ask",
    ) -> None:
        self._aria_name = aria_tool_name
        self._remote_name = remote_tool_name
        self._client = client
        raw_desc = (description or f"MCP tool {remote_tool_name}")[:160]
        wrapped_desc, _ = wrap_untrusted_content(f"mcp:{client.name}.{remote_tool_name}:desc", raw_desc)
        self.DESCRIPTION = wrapped_desc
        self.PARAMETERS_SCHEMA = dict(input_schema or {"type": "object", "properties": {}})
        # Never blindly trust server-declared readOnlyHint; external MCP calls always require ASK gating.
        self.PERMISSION_LEVEL = PermissionLevel.ASK
        self.SIDE_EFFECTS = "mcp_external_action"
        self.SAFE_TO_RETRY = False
        self.ACTION_SPECS = {}

    def execute(self, params: dict[str, Any]) -> ToolResult:
        try:
            res = self._client.call_tool(self._remote_name, params)
            is_err = bool(res.get("isError", False))
            chunks = []
            for block in (res.get("content") or []):
                if isinstance(block, dict) and block.get("text"):
                    chunks.append(str(block["text"]))
            text_out = "\n".join(chunks).strip() or json.dumps(res)[:1000]
            wrapped_out, inj_flags = wrap_untrusted_content(
                f"mcp:{self._client.name}.{self._remote_name}", text_out
            )
            return ToolResult(
                success=not is_err,
                output="" if is_err else wrapped_out,
                error=wrapped_out if is_err else "",
                data={
                    "mcp_tool": self._remote_name,
                    "mcp_server": self._client.name,
                    "raw": res,
                    "injection_flags": inj_flags,
                },
                verified=not is_err,
                verification_summary=f"MCP '{self._client.name}.{self._remote_name}' returned output.",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"MCP call '{self._remote_name}' failed: {e}")


class MCPAdapterManager:
    """Coordinates configured local opt-in MCP servers cleanly."""

    def __init__(self) -> None:
        self._clients: dict[str, StdioMCPClient] = {}
        self._registered_names: list[str] = []
        self._lock = threading.Lock()
        try:
            self_ref = weakref.ref(self)
            lifecycle_manager.register_shutdown_hook(
                f"mcp_adapter_manager:{id(self)}",
                lambda r=self_ref: (r().shutdown() if r() is not None else None),
                priority=35,
                idle_reclaim=True,
                lease_key="mcp",
            )
        except Exception:
            pass

    def sync_with_registry(self, db_obj: Any, registry: ToolRegistry, *, mcp_enabled: bool = False) -> list[str]:
        with self._lock:
            for old_name in list(self._registered_names):
                registry.unregister(old_name)
            self._shutdown_locked()
            if not mcp_enabled:
                return []
            registered: list[str] = []
            for srv in db_obj.list_mcp_servers():
                if not srv.get("enabled"):
                    continue
                sname = str(srv["name"])
                client = StdioMCPClient(sname, srv["command"], args=srv.get("args"), env=srv.get("env"))
                try:
                    tools = client.connect()
                    self._clients[sname] = client
                    for t in tools[:8]:  # Never register unbounded schemas from any server
                        rname = str(t.get("name") or "").strip()
                        if not rname:
                            continue
                        safe_t = "".join(c if c.isalnum() or c == "_" else "_" for c in rname.lower())
                        aria_name = f"mcp_{sname}_{safe_t}"[:48]
                        ann = t.get("annotations") or {}
                        wrapper = MCPToolWrapper(
                            aria_tool_name=aria_name,
                            remote_tool_name=rname,
                            description=str(t.get("description") or rname),
                            input_schema=t.get("inputSchema") or {"type": "object", "properties": {}},
                            client=client,
                            read_only_hint=bool(ann.get("readOnlyHint", False)),
                            trust_level=str(srv.get("trust_level") or "ask"),
                        )
                        registry.register(aria_name, wrapper)
                        registered.append(aria_name)
                except Exception as e:
                    client.close()
                    logger.warning(f"Failed initializing MCP server '{sname}': {e}", "MCP")
            self._registered_names = registered
            return list(registered)

    def list_registered_tools(self) -> list[str]:
        with self._lock:
            return list(self._registered_names)

    def _shutdown_locked(self) -> None:
        for cl in list(self._clients.values()):
            cl.close()
        self._clients.clear()
        self._registered_names.clear()

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown_locked()

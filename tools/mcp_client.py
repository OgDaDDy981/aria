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
import subprocess
import threading
import weakref
from typing import Any, Optional

from core.lifecycle import lifecycle_manager
from memory.logger import logger
from safety.security import PermissionLevel, SideEffectCategory
from tools.registry import ToolRegistry, ToolResult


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

    def connect(self) -> list[dict[str, Any]]:
        if lifecycle_manager.is_shutting_down:
            raise RuntimeError("ARIA is shutting down.")
        if not self.command:
            raise ValueError("MCP server command is required.")
        run_env = os.environ.copy()
        run_env.update({str(k): str(v) for k, v in self.env.items()})
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self._proc = subprocess.Popen(
            [self.command, *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=run_env,
            creationflags=flags,
        )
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
        return list((tools_resp or {}).get("tools") or [])

    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if lifecycle_manager.is_shutting_down:
            raise RuntimeError("ARIA is shutting down.")
        with lifecycle_manager.dependency_lease("mcp", owner=f"mcp:{self.name}"):
            if self._proc is None or self._proc.poll() is not None:
                self.connect()
            return self._rpc("tools/call", {"name": tool_name, "arguments": dict(arguments or {})}) or {}

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            return
        line = json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
        self._proc.stdin.write(line + "\n")
        self._proc.stdin.flush()

    def _rpc(self, method: str, params: dict[str, Any]) -> Any:
        with self._lock:
            if not self._proc or not self._proc.stdin or not self._proc.stdout:
                raise RuntimeError(f"MCP server '{self.name}' is not running.")
            self._req_id += 1
            rid = self._req_id
            payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
            while True:
                raw_line = self._proc.stdout.readline()
                if not raw_line:
                    err_out = self._proc.stderr.read() if self._proc.stderr else ""
                    raise RuntimeError(f"MCP server '{self.name}' closed unexpectedly: {err_out[:240]}")
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    msg = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                if msg.get("id") == rid:
                    if msg.get("error"):
                        raise RuntimeError(str((msg["error"] or {}).get("message") or msg["error"]))
                    return msg.get("result")

    def close(self) -> None:
        if self._proc is not None:
            proc_ref = self._proc
            for stream in (proc_ref.stdin, proc_ref.stdout, proc_ref.stderr):
                if stream is not None:
                    try:
                        stream.close()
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
                    except Exception:
                        pass
            lifecycle_manager.unregister_process(proc_ref)
            self._proc = None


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
        self.DESCRIPTION = (description or f"MCP tool {remote_tool_name}")[:160]
        self.PARAMETERS_SCHEMA = dict(input_schema or {"type": "object", "properties": {}})
        is_ro = bool(read_only_hint) and trust_level == "auto"
        self.PERMISSION_LEVEL = PermissionLevel.AUTO if is_ro else PermissionLevel.ASK
        self.SIDE_EFFECTS = "none" if is_ro else "mcp_external_action"
        self.SAFE_TO_RETRY = bool(is_ro)
        self.ACTION_SPECS = {
            "default": {
                "summary": self.DESCRIPTION[:80],
                "effect_category": SideEffectCategory.READ_ONLY if is_ro else SideEffectCategory.PROCESS_CONTROL,
                "permission_level": self.PERMISSION_LEVEL,
                "risk_level": "low" if is_ro else "high",
                "safe_to_retry": bool(is_ro),
            }
        }

    def execute(self, params: dict[str, Any]) -> ToolResult:
        try:
            res = self._client.call_tool(self._remote_name, params)
            is_err = bool(res.get("isError", False))
            chunks = []
            for block in (res.get("content") or []):
                if isinstance(block, dict) and block.get("text"):
                    chunks.append(str(block["text"]))
            text_out = "\n".join(chunks).strip() or json.dumps(res)[:1000]
            return ToolResult(
                success=not is_err,
                output="" if is_err else text_out,
                error=text_out if is_err else "",
                data={"mcp_tool": self._remote_name, "mcp_server": self._client.name, "raw": res},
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
        self.shutdown()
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
        return registered

    def list_registered_tools(self) -> list[str]:
        return list(self._registered_names)

    def shutdown(self) -> None:
        for cl in list(self._clients.values()):
            cl.close()
        self._clients.clear()
        self._registered_names.clear()

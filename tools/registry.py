"""
ARIA — Typed Tool Registry & Schema Validator (v5.0)
Defines compact tool contracts for native Ollama tool calling and validates
model-generated arguments before execution.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from memory.logger import logger


@dataclass
class ToolResult:
    """Standardized output contract returned by every tool."""

    success: bool
    output: str = ""
    error: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    context_updates: dict[str, Any] = field(default_factory=dict)
    verified: bool = False
    verification_summary: str = ""
    source_role: str = ""

    def __str__(self) -> str:
        return f"[OK] {self.output}" if self.success else f"[ERR] {self.error}"


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    instance: Any
    capabilities: list[str] = field(default_factory=list)
    preconditions: list[str] = field(default_factory=list)
    permission_level: str = "auto"
    side_effects: str = "none"
    verification_capabilities: list[str] = field(default_factory=list)
    safe_to_retry: bool = True


class ToolRegistry:
    """Central typed registry with JSON schema export, capability metadata, and contract validation."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        name: str,
        tool_instance: Any,
        description: str = "",
        parameters: dict[str, Any] | None = None,
    ) -> None:
        desc = description or getattr(tool_instance, "DESCRIPTION", f"Tool: {name}")
        schema = parameters or getattr(tool_instance, "PARAMETERS_SCHEMA", {"type": "object", "properties": {}})
        caps = list(getattr(tool_instance, "CAPABILITIES", []) or [])
        pre = list(getattr(tool_instance, "PRECONDITIONS", []) or [])
        perm = str(getattr(tool_instance, "PERMISSION_LEVEL", "auto"))
        side = str(getattr(tool_instance, "SIDE_EFFECTS", "none"))
        ver_caps = list(getattr(tool_instance, "VERIFICATION_CAPABILITIES", []) or [])
        retry_ok = bool(getattr(tool_instance, "SAFE_TO_RETRY", True))
        self._tools[name] = ToolSpec(
            name=name,
            description=desc,
            parameters=schema,
            instance=tool_instance,
            capabilities=caps,
            preconditions=pre,
            permission_level=perm,
            side_effects=side,
            verification_capabilities=ver_caps,
            safe_to_retry=retry_ok,
        )
        logger.info(f"Registered tool: {name}", "TOOLS")

    def get_tool(self, name: str) -> Any:
        spec = self._tools.get(name)
        return spec.instance if spec else None

    def get_tool_spec(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def check_contract_relevance(self, tool_name: str, contract: Any) -> tuple[bool, str]:
        """Reject tools disallowed by the active TaskContract to prevent objective drift."""
        if contract is None or not hasattr(contract, "is_tool_allowed"):
            return True, "OK"
        return contract.is_tool_allowed(tool_name)

    def get_ollama_tools(self, names: list[str] | None = None) -> list[dict[str, Any]]:
        """Return compact Ollama function tool schemas without duplicating long prose."""
        selected = names if names is not None else list(self._tools.keys())
        schemas: list[dict[str, Any]] = []
        for n in selected:
            spec = self._tools.get(n)
            if not spec:
                continue
            schemas.append({
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            })
        return schemas

    def validate_params(self, tool_name: str, params: Any) -> tuple[bool, str, dict[str, Any]]:
        """Validate parameter types and required properties against the tool's JSON schema."""
        spec = self._tools.get(tool_name)
        if not spec:
            return False, f"Unknown tool '{tool_name}'. Available: {list(self._tools.keys())}", {}
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return False, f"Tool '{tool_name}' parameters must be a JSON object, got {type(params).__name__}.", {}

        schema = spec.parameters or {}
        required = schema.get("required", [])
        props = schema.get("properties", {})

        cleaned = dict(params)
        for req in required:
            if req not in cleaned or cleaned[req] in (None, ""):
                return False, f"Missing required parameter '{req}' for tool '{tool_name}'.", cleaned

        type_map = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
            "array": list,
            "object": dict,
        }
        for key, val in list(cleaned.items()):
            if key.startswith("_"):
                continue
            if key in props and val is not None:
                expected = props[key].get("type")
                if expected == "boolean" and isinstance(val, str):
                    cleaned[key] = val.strip().lower() in ("true", "1", "yes")
                    continue
                if expected == "integer" and isinstance(val, str) and val.strip().lstrip("-").isdigit():
                    cleaned[key] = int(val.strip())
                    continue
                if expected == "number" and isinstance(val, str):
                    try:
                        cleaned[key] = float(val.strip())
                        continue
                    except ValueError:
                        pass
                if expected in ("array", "object") and isinstance(val, str):
                    stripped = val.strip()
                    if (expected == "array" and stripped.startswith("[")) or (expected == "object" and stripped.startswith("{")):
                        try:
                            val = json.loads(stripped)
                            cleaned[key] = val
                        except Exception:
                            pass
                if expected in type_map:
                    py_type = type_map[expected]
                    if expected == "integer" and isinstance(val, bool):
                        return False, f"Parameter '{key}' must be integer, got bool.", cleaned
                    if not isinstance(val, py_type):
                        return False, f"Parameter '{key}' for '{tool_name}' must be {expected}, got {type(val).__name__}.", cleaned
                enum = props[key].get("enum")
                if enum and cleaned[key] not in enum:
                    return False, f"Parameter '{key}' must be one of {enum}, got {cleaned[key]!r}.", cleaned

        return True, "OK", cleaned

    def execute(self, tool_name: str, params: dict[str, Any]) -> ToolResult:
        spec = self._tools.get(tool_name)
        if not spec:
            return ToolResult(
                success=False,
                error=f"Unknown tool: '{tool_name}'. Available: {list(self._tools.keys())}",
            )

        ok, reason, cleaned = self.validate_params(tool_name, params)
        if not ok:
            logger.warning(f"Tool validation rejected {tool_name}: {reason}", "TOOLS")
            return ToolResult(success=False, error=reason)

        try:
            logger.tool(tool_name, f"Executing: {_safe_params(cleaned)}")
            result = spec.instance.execute(cleaned)
            if result.success:
                logger.tool(tool_name, f"Success: {(result.output or '')[:180]}")
            else:
                logger.tool(tool_name, f"Failed: {result.error}")
            return result
        except Exception as e:
            err = f"Tool '{tool_name}' raised exception: {e}"
            logger.error(err, f"TOOL:{tool_name}")
            return ToolResult(success=False, error=err)

    def list_tools(self) -> list[str]:
        return list(self._tools.keys())

    def has_tool(self, name: str) -> bool:
        return name in self._tools


def _safe_params(params: Any) -> Any:
    if isinstance(params, dict):
        return {k: _safe_params(v) for k, v in params.items() if not str(k).startswith("_")}
    if isinstance(params, list):
        return [_safe_params(item) for item in params[:10]]
    if isinstance(params, str) and len(params) > 100:
        return params[:100] + "..."
    return params

"""
ARIA — Typed Tool Registry & Schema Validator (v5.0)
Defines compact tool contracts for native Ollama tool calling and validates
model-generated arguments before execution.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from memory.logger import logger
from safety.security import SideEffectCategory, classify_action_effect

DEFAULT_TOOL_BUDGET = 8
MAX_TOOL_BUDGET = 8


REQUEST_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "request_tool",
        "description": "Load an additional registered ARIA tool on demand when the current 8-tool slice lacks a needed capability.",
        "parameters": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "description": "Capability or exact tool name needed (e.g. 'code_runner', 'office_suite', 'powershell')."},
            },
        },
    },
}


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


_PRIVILEGED_FORGED_KEYS = frozenset({
    "approved",
    "is_approved",
    "verified",
    "is_verified",
    "authorization_token",
    "auth_token",
    "skip_confirmation",
    "bypass_security",
    "bypass_auth",
    "admin_override",
    "force_send",
    "headless",
})

_TRUSTED_INTERNAL_KEYS = frozenset({
    "_cancel_event",
    "_pause_event",
    "_progress_callback",
    "_context_note",
    "_trusted_meta",
})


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
    action_specs: dict[str, dict[str, Any]] = field(default_factory=dict)


class ToolRegistry:
    """Central typed registry with JSON schema export, action-level capability metadata, and strict validation."""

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
        raw_action_specs = getattr(tool_instance, "ACTION_SPECS", {}) or {}
        action_specs = {
            str(k).lower().strip(): dict(v)
            for k, v in raw_action_specs.items()
            if isinstance(v, dict)
        }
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
            action_specs=action_specs,
        )
        logger.info(f"Registered tool: {name}", "TOOLS")

    def unregister(self, name: str) -> None:
        if self._tools.pop(name, None) is not None:
            logger.info(f"Unregistered tool: {name}", "TOOLS")

    def get_tool(self, name: str) -> Any:
        spec = self._tools.get(name)
        return spec.instance if spec else None

    def get_tool_spec(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def get_action_spec(self, tool_name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return action-level capability, risk, precondition, retry, effect_category, and evidence metadata."""
        spec = self._tools.get(tool_name)
        if not spec:
            return {}
        p = params or {}
        action = str(p.get("action") or p.get("operation") or p.get("mode") or "").lower().strip()
        if action and action in spec.action_specs:
            out = dict(spec.action_specs[action])
            out.setdefault("effect_category", classify_action_effect(tool_name, p, action_spec=out))
            return out
        fallback = {
            "summary": spec.description,
            "preconditions": list(spec.preconditions),
            "side_effects": spec.side_effects,
            "risk_level": "medium" if spec.permission_level == "ask" else "low",
            "permission_level": spec.permission_level,
            "safe_to_retry": spec.safe_to_retry,
            "idempotency": "safe_idempotent" if spec.safe_to_retry else "non_idempotent",
            "verification_evidence": list(spec.verification_capabilities),
        }
        fallback["effect_category"] = classify_action_effect(tool_name, p, action_spec=fallback)
        return fallback

    def is_action_safe_to_retry(self, tool_name: str, params: dict[str, Any] | None = None) -> bool:
        """Action-level retry safety (distinguishes read/navigate from submit/send/delete)."""
        aspec = self.get_action_spec(tool_name, params)
        if not aspec:
            return False
        if tool_name == "desktop_automation" and str((params or {}).get("action", "")).lower() == "whatsapp_message":
            if bool((params or {}).get("send_now", False)):
                return False
        if tool_name == "browser_control" and bool((params or {}).get("submit", False)):
            return False
        if str(aspec.get("effect_category") or "") in SideEffectCategory.NON_IDEMPOTENT_EFFECTS:
            return False
        return bool(aspec.get("safe_to_retry", False))

    def get_compact_capabilities_summary(self, names: list[str] | None = None) -> str:
        """Expose compact capability + risk + verification summary to planning/execution prompts."""
        selected = names if names is not None else list(self._tools.keys())
        lines: list[str] = []
        for n in selected:
            spec = self._tools.get(n)
            if not spec:
                continue
            if spec.action_specs:
                act_bits: list[str] = []
                for act_name, meta in spec.action_specs.items():
                    risk = meta.get("risk_level", "low")
                    req = meta.get("required_params") or []
                    req_str = f" req={','.join(req)}" if req else ""
                    act_bits.append(f"{act_name}[{risk}{req_str}]")
                lines.append(f"- {n}: {', '.join(act_bits)}")
            else:
                lines.append(f"- {n}: {', '.join(spec.capabilities) or spec.description[:80]}")
        return "\n".join(lines)

    def check_contract_relevance(self, tool_name: str, contract: Any) -> tuple[bool, str]:
        """Reject tools disallowed by the active TaskContract to prevent objective drift."""
        if contract is None or not hasattr(contract, "is_tool_allowed"):
            return True, "OK"
        return contract.is_tool_allowed(tool_name)

    @staticmethod
    def _project_schema_for_contract(spec: ToolSpec, contract: Any) -> dict[str, Any]:
        """Return deterministic, contract-scoped parameter schema copy eliminating redundant/overlapping sub-actions."""
        schema = copy.deepcopy(spec.parameters or {"type": "object", "properties": {}})
        props = schema.get("properties")
        if not isinstance(props, dict):
            return schema

        def _prune_props(*drop_keys: str) -> None:
            for k in drop_keys:
                props.pop(k, None)

        def _prune_actions(field: str, keep: set[str] | None = None, drop: set[str] | None = None) -> None:
            fspec = props.get(field)
            if not isinstance(fspec, dict) or not isinstance(fspec.get("enum"), list):
                return
            if keep is not None:
                fspec["enum"] = [a for a in fspec["enum"] if a in keep]
            elif drop is not None:
                fspec["enum"] = [a for a in fspec["enum"] if a not in drop]

        if contract is None:
            if spec.name == "browser_control":
                _prune_actions(
                    "action",
                    keep={
                        "extract_page", "search_extract", "navigate", "click", "hover", "drag", "fill",
                        "press", "select_option", "scroll", "back", "forward", "media_action",
                        "download_file", "screenshot", "som_inspect", "som_click", "close",
                    },
                )
                _prune_props(
                    "open", "site", "target_kind", "browser_channel", "headless",
                    "context_hint", "wait_ms", "tab_index", "locator_type",
                    "selector", "play_media", "expected_channel", "element_id",
                )
            return schema

        intent = str(getattr(contract, "intent", "") or "").lower()
        obj_low = str(getattr(contract, "objective", "") or getattr(contract, "raw_command", "") or "").lower()

        if spec.name == "browser_control":
            if intent == "web_research":
                _prune_actions("action", keep={"extract_page", "search_extract"})
                _prune_props("ref", "target_ref", "element_id", "som_index", "objective", "locator_type", "role", "name", "selector", "site", "target_kind", "media_action", "expected_channel", "browser_channel", "value", "key", "direction", "wait_ms", "tab_index", "press_enter", "submit", "headless", "interaction_mode", "context_hint", "play_media")
            elif intent == "media_playback":
                _prune_actions("action", keep={"navigate", "click", "hover", "fill", "press", "scroll", "back", "forward", "media_action", "som_inspect", "som_click", "close"})
                _prune_props("site", "target_kind", "target_ref", "browser_channel", "headless", "interaction_mode", "max_results", "tab_index", "submit", "context_hint", "play_media")
            elif intent in ("browser_operation", "communication", "combined_workflow"):
                drop_acts = {"open_url", "search_site", "search_and_select", "open", "click_ref", "fill_ref", "type_and_submit", "press_key", "get_state", "snapshot_interactive", "wait_and_observe", "eval_fast", "search_on_page", "open_result_and_verify"}
                if not any(w in obj_low for w in ("video", "youtube", "spotify", "audio", "music", "play", "pause", "media", "stream", "song", "track")):
                    drop_acts.update({"media_control", "media_action"})
                    _prune_props("media_action", "expected_channel", "play_media")
                if intent == "communication":
                    drop_acts.update({"search_extract", "extract_page"})
                    _prune_props("max_results")
                _prune_actions("action", drop=drop_acts)
                _prune_props("site", "target_kind", "browser_channel", "headless", "interaction_mode", "play_media")

        elif spec.name == "desktop_automation":
            if intent != "communication":
                _prune_actions("action", drop={"whatsapp_message"})
                _prune_props("recipient", "message", "send_now")

        elif spec.name == "office_suite":
            wants_xlsx = any(k in obj_low for k in (".xlsx", "excel", "spreadsheet", "workbook"))
            wants_pptx = any(k in obj_low for k in (".pptx", "powerpoint", "presentation", "slide"))
            if wants_xlsx and not wants_pptx:
                _prune_props("slide_count", "slides")
            elif wants_pptx and not wants_xlsx:
                _prune_props("rows", "chart")
            elif not wants_xlsx and not wants_pptx:
                _prune_props("slide_count", "slides", "rows", "chart")

        return schema

    def discover_tools(
        self,
        query: str,
        *,
        exclude: set[str] | None = None,
        limit: int = 3,
    ) -> list[str]:
        """Rank registered tools (including dynamic MCP tools) matching a capability query for on-demand loading."""
        excl = exclude or set()
        q_low = str(query or "").strip().lower()
        q_tokens = [t for t in q_low.replace("_", " ").replace("-", " ").split() if len(t) >= 2]
        scored: list[tuple[float, str]] = []
        for name, spec in sorted(self._tools.items()):
            if name in excl:
                continue
            blob = " ".join([name, spec.description, " ".join(spec.capabilities), " ".join(spec.action_specs.keys())]).lower()
            score = 0.0
            if q_low and q_low == name.lower():
                score += 10.0
            for tk in q_tokens:
                if tk in name.lower():
                    score += 3.0
                if tk in blob:
                    score += 1.0
            if score > 0:
                scored.append((score, name))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [n for _, n in scored[:max(1, int(limit or 3))]]

    def get_ollama_tools(
        self,
        names: list[str] | None = None,
        *,
        contract: Any = None,
        max_tools: int | None = None,
        include_request_tool: bool = False,
    ) -> list[dict[str, Any]]:
        """Return compact, deterministically ordered, contract-budgeted Ollama tool schemas (hard cap <= 8)."""
        if names is not None and len(names) == 0:
            return []
        if names is not None:
            selected = list(dict.fromkeys(names))
        elif contract is not None and not getattr(contract, "allow_unscoped_tools", False):
            selected = list(dict.fromkeys(getattr(contract, "allowed_tools", []) or []))
        else:
            selected = sorted(self._tools.keys())

        if contract is not None:
            forbidden = set(getattr(contract, "forbidden_tools", []) or [])
            selected = [n for n in selected if n not in forbidden]
            budget_raw = max_tools if max_tools is not None else getattr(contract, "tool_budget", DEFAULT_TOOL_BUDGET)
        else:
            budget_raw = max_tools if max_tools is not None else MAX_TOOL_BUDGET
        cap = min(max(1, int(budget_raw or DEFAULT_TOOL_BUDGET)), MAX_TOOL_BUDGET)
        if include_request_tool and len(self._tools) > cap and cap > 1:
            domain_cap = cap - 1
        else:
            domain_cap = cap

        selected = sorted(selected[:domain_cap])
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
                    "parameters": self._project_schema_for_contract(spec, contract),
                },
            })
        if include_request_tool and len(self._tools) > domain_cap and len(schemas) < MAX_TOOL_BUDGET:
            schemas.append(copy.deepcopy(REQUEST_TOOL_SCHEMA))
        return schemas

    @staticmethod
    def strip_untrusted_metadata(params: dict[str, Any]) -> dict[str, Any]:
        """Remove any model-supplied underscore or privileged pseudo-authorization keys."""
        if not isinstance(params, dict):
            return {}
        return {
            k: v
            for k, v in params.items()
            if not str(k).startswith("_") and str(k).lower().strip() not in _PRIVILEGED_FORGED_KEYS
        }

    def validate_params(
        self,
        tool_name: str,
        params: Any,
        *,
        allow_internal_runtime: bool = False,
    ) -> tuple[bool, str, dict[str, Any]]:
        """Validate parameter types, unknown fields, privileged-key isolation, and action-specific rules."""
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

        # Reject model-forged privileged authorization/verification parameters unconditionally
        for k in list(params.keys()):
            kl = str(k).lower().strip()
            if kl in _PRIVILEGED_FORGED_KEYS:
                return False, f"Disallowed privileged parameter '{k}' for tool '{tool_name}'.", {}
            if str(k).startswith("_") and not (allow_internal_runtime and k in _TRUSTED_INTERNAL_KEYS):
                return False, f"Disallowed internal metadata parameter '{k}' for tool '{tool_name}'.", {}

        cleaned = dict(params)
        # Reject unknown fields on real tools that define explicit parameter properties
        if props:
            unknown = [k for k in cleaned if not str(k).startswith("_") and k not in props]
            if unknown:
                return False, f"Unknown parameter(s) {unknown} for tool '{tool_name}'. Allowed: {sorted(props.keys())}", cleaned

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
                    val = cleaned[key]
                elif expected == "integer" and isinstance(val, str):
                    try:
                        cleaned[key] = int(val.strip())
                        val = cleaned[key]
                    except ValueError:
                        pass
                elif expected == "number" and isinstance(val, str):
                    try:
                        cleaned[key] = float(val.strip())
                        val = cleaned[key]
                    except ValueError:
                        pass
                elif expected in ("array", "object") and isinstance(val, str):
                    stripped = val.strip()
                    if (expected == "array" and stripped.startswith("[")) or (expected == "object" and stripped.startswith("{")):
                        try:
                            val = json.loads(stripped)
                            cleaned[key] = val
                        except Exception:
                            pass
                if expected in type_map:
                    py_type = type_map[expected]
                    if expected in ("integer", "number") and isinstance(val, bool):
                        return False, f"Parameter '{key}' must be {expected}, got bool.", cleaned
                    if not isinstance(val, py_type):
                        return False, f"Parameter '{key}' for '{tool_name}' must be {expected}, got {type(val).__name__}.", cleaned
                enum = props[key].get("enum")
                if enum and cleaned[key] not in enum:
                    return False, f"Parameter '{key}' must be one of {enum}, got {cleaned[key]!r}.", cleaned

        # Action-specific parameter requirements (independent of top-level loose schema)
        action = str(cleaned.get("action") or cleaned.get("operation") or cleaned.get("mode") or "").lower().strip()
        aspec = spec.action_specs.get(action, {})
        for req_p in aspec.get("required_params") or []:
            v = cleaned.get(req_p)
            if v is None or (isinstance(v, str) and not v.strip()):
                return False, f"Action '{action}' on '{tool_name}' requires non-empty '{req_p}'.", cleaned
        for any_group in aspec.get("any_of_params") or []:
            if not any(
                cleaned.get(p) is not None and (not isinstance(cleaned.get(p), str) or bool(str(cleaned.get(p)).strip()))
                for p in any_group
            ):
                return False, f"Action '{action}' on '{tool_name}' requires at least one of {list(any_group)}.", cleaned

        # Reject dangerous URL schemes in browser/url parameters
        if "url" in cleaned and cleaned["url"] is not None:
            u_str = re.sub(r"[\x00-\x20]+", "", str(cleaned["url"])).lower()
            is_bad_about = u_str.startswith("about:") and u_str != "about:blank"
            if is_bad_about or u_str.startswith((
                "javascript:", "data:", "blob:", "ftp:", "smb:",
                "vbscript:", "file:", "ms-msdt:", "search-ms:",
                "chrome://", "edge://", "chrome-extension://", "view-source:",
            )):
                return False, f"Disallowed URL scheme in parameter 'url': {cleaned['url']!r}", cleaned

        return True, "OK", cleaned

    def execute(
        self,
        tool_name: str,
        params: dict[str, Any],
        *,
        trusted_meta: dict[str, Any] | None = None,
        internal_runtime: dict[str, Any] | None = None,
    ) -> ToolResult:
        spec = self._tools.get(tool_name)
        if not spec:
            return ToolResult(
                success=False,
                error=f"Unknown tool: '{tool_name}'. Available: {list(self._tools.keys())}",
            )

        # Never trust privileged/internal keys inside model/caller `params`; only explicit `trusted_meta` / `internal_runtime` kwargs are accepted
        ok, reason, cleaned = self.validate_params(
            tool_name,
            params,
            allow_internal_runtime=False,
        )
        if not ok:
            logger.warning(f"Tool validation rejected {tool_name}: {reason}", "TOOLS")
            return ToolResult(success=False, error=reason)

        if internal_runtime:
            for k, v in dict(internal_runtime).items():
                if k in _TRUSTED_INTERNAL_KEYS and v is not None:
                    cleaned[k] = v
        if trusted_meta:
            cleaned["_trusted_meta"] = dict(trusted_meta)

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

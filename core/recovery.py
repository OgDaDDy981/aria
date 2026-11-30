"""
ARIA — Controlled Error Recovery Engine (v5.1)
Classifies failures (transient, deterministic/validation, permission, resource,
network, unsupported), prevents infinite/AI regeneration loops on deterministic
bugs, enforces task-wide retry caps, and handles safe OS/file-lock recovery.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from typing import Any

from config import MAX_RETRIES
from memory.logger import logger


def classify_failure(error: str) -> str:
    """Classify an error string into a bounded recovery category."""
    err = (error or "").lower()
    if not err:
        return "unknown"
    if "cancelled" in err or "aborted" in err:
        return "cancelled"
    if "denied by user" in err or "blocked by security" in err or "outside authorized" in err:
        return "permission"
    if "unsupported" in err or "unknown tool" in err or "not installed" in err or "not found on path" in err:
        return "unsupported"
    if "connect" in err and "11434" in err:
        return "service_offline"
    if "permission" in err or "being used by another process" in err:
        return "file_locked"
    if "timed out" in err or "timeout" in err or "temporarily" in err or "rate limit" in err:
        return "transient_network"
    if "out of memory" in err or "cuda" in err or "vram" in err:
        return "resource_exhaustion"
    if "quality validation" in err or "unresolved template" in err or "rejected" in err or "placeholder" in err:
        return "validation_failure"
    if "missing required parameter" in err or "must be one of" in err or "must be " in err:
        return "schema_error"
    return "application_error"


class RecoveryEngine:
    """Detects failure classes, applies deterministic recovery first, and enforces task-wide retry caps."""

    def __init__(self, inference_manager: Any) -> None:
        self.inference = inference_manager
        self._attempts: dict[str, int] = {}
        self._error_signatures: dict[str, int] = {}
        self._ai_repair_used: set[str] = set()

    def reset(self) -> None:
        self._attempts.clear()
        self._error_signatures.clear()
        self._ai_repair_used.clear()

    @staticmethod
    def _normalize_sig(tool_name: str, error: str) -> str:
        norm = re.sub(r"\{[^}]*\}", "{...}", (error or "").lower())
        norm = re.sub(r"\d+", "#", norm)[:140]
        return f"{tool_name}:{classify_failure(error)}:{norm}"

    def attempt_recovery(
        self,
        step_key: str,
        tool_name: str,
        params: dict[str, Any],
        error: str,
    ) -> tuple[bool, str, dict[str, Any], str]:
        """
        Return (should_retry, alternative_tool, updated_params, strategy_note).
        Tracks failures both per tool_name and across the entire task by error signature
        so step_num increments never bypass MAX_RETRIES.
        """
        tool_count = self._attempts.get(tool_name, 0) + 1
        self._attempts[tool_name] = tool_count

        sig = self._normalize_sig(tool_name, error)
        sig_count = self._error_signatures.get(sig, 0) + 1
        self._error_signatures[sig] = sig_count

        if tool_count > MAX_RETRIES:
            return False, tool_name, params, f"Max retries ({MAX_RETRIES}) reached for {tool_name}."

        fclass = classify_failure(error)

        # Never retry cancelled, permission-blocked, unsupported, or deterministic validation errors via AI
        if fclass in ("cancelled", "permission", "unsupported"):
            return False, tool_name, params, f"Non-retryable failure ({fclass})."

        if fclass == "validation_failure":
            return False, tool_name, params, "Content/input validation failure already bounded; avoiding regeneration loop."

        if sig_count >= 2:
            return False, tool_name, params, "Repeated deterministic error detected; halting further retries."

        # 1. Deterministic: Ollama connection lost -> start local ollama serve once
        if fclass == "service_offline":
            try:
                exe = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
                if os.path.exists(exe):
                    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                    env = os.environ.copy()
                    env["OLLAMA_NO_CLOUD"] = "1"
                    subprocess.Popen([exe, "serve"], env=env, creationflags=flags)
                    time.sleep(2.5)
                    return True, tool_name, params, "Restarted local Ollama service."
            except Exception:
                pass
            return False, tool_name, params, "Ollama service offline and could not be restarted."

        # 2. Deterministic: File locked by Word/Excel/PowerPoint (PermissionError) -> save with clean _v2 suffix
        if tool_name == "office_suite" and fclass == "file_locked":
            fn = str(params.get("filename") or "document.docx")
            stem, suf = os.path.splitext(fn)
            new_fn = f"{stem}_v{tool_count + 1}{suf}"
            updated = dict(params)
            updated["filename"] = new_fn
            return True, tool_name, updated, f"Target file was locked; retrying as '{new_fn}'."

        # 3. Deterministic: Missing parameter or enum mismatch -> let ReAct LLM see crisp error in history
        if fclass == "schema_error":
            return False, tool_name, params, "Schema validation error returned to agent loop for correction."

        # 4. Deterministic: Transient network/search timeout -> retry once after brief backoff
        if tool_name == "browser_control" and fclass == "transient_network":
            time.sleep(1.0)
            return True, tool_name, params, "Retrying after transient network timeout."

        # 5. Deterministic: Resource exhaustion -> unload idle VRAM and do not loop
        if fclass == "resource_exhaustion":
            try:
                self.inference.unload_idle_models()
            except Exception:
                pass
            return False, tool_name, params, "Released GPU VRAM after resource exhaustion."

        # 6. Deterministic: Desktop focus/control mismatch
        if tool_name == "desktop_automation" and ("not found" in (error or "").lower() or "focus" in (error or "").lower()):
            logger.info("Recovery: returning desktop state cleanly", "RECOVERY")
            return False, tool_name, params, "Returning desktop state to agent loop."

        # 7. Bounded AI-guided parameter repair (max 1 time per tool per task, never for content_generator)
        if tool_name in ("content_generator", "office_suite") or tool_name in self._ai_repair_used:
            return False, tool_name, params, "No safe automated recovery available."

        self._ai_repair_used.add(tool_name)
        from models.base_client import parse_llm_json_response

        prompt = (
            f"A tool execution failed.\nTool: {tool_name}\nParams: {json.dumps(params, default=str)[:700]}\n"
            f"Error: {error[:500]}\n"
            'Respond with JSON only: {"can_retry": true/false, "reason": "...", "updated_params": {...}}'
        )
        resp = self.inference.generate_json(prompt=prompt, system_prompt="Suggest a safe parameter fix or set can_retry=false.")
        jr = parse_llm_json_response(resp)
        if jr.success and isinstance(jr.parsed, dict):
            data = jr.parsed
            if data.get("can_retry") and isinstance(data.get("updated_params"), dict):
                return True, tool_name, data["updated_params"], str(data.get("reason") or "AI-suggested retry")

        return False, tool_name, params, "No deterministic or safe recovery available."

"""
ARIA — Controlled Error Recovery Engine (v5.0)
Deterministic recovery handles common OS/path/connection/dialog issues without
burning LLM calls; bounded LLM repair handles non-trivial tool/compiler errors.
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


class RecoveryEngine:
    """Detects failure classes, applies deterministic recovery first, and caps retries."""

    def __init__(self, inference_manager: Any) -> None:
        self.inference = inference_manager
        self._attempts: dict[str, int] = {}

    def reset(self) -> None:
        self._attempts.clear()

    def attempt_recovery(
        self,
        step_key: str,
        tool_name: str,
        params: dict[str, Any],
        error: str,
    ) -> tuple[bool, str, dict[str, Any], str]:
        """
        Return (should_retry, alternative_tool, updated_params, strategy_note).
        """
        count = self._attempts.get(step_key, 0) + 1
        self._attempts[step_key] = count
        if count > MAX_RETRIES:
            return False, tool_name, params, f"Max retries ({MAX_RETRIES}) reached."

        err = (error or "").lower()

        # 1. Deterministic: Ollama connection lost -> start local ollama serve once
        if "connect" in err and "11434" in err:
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

        # 2. Deterministic: File locked by Word/Excel/PowerPoint (PermissionError) -> save with clean _v2 suffix
        if tool_name == "office_suite" and ("permission" in err or "being used by another process" in err):
            fn = str(params.get("filename") or "document.docx")
            stem, suf = os.path.splitext(fn)
            new_fn = f"{stem}_v{count + 1}{suf}"
            updated = dict(params)
            updated["filename"] = new_fn
            return True, tool_name, updated, f"Target file was locked; retrying as '{new_fn}'."

        # 3. Deterministic: Missing parameter or enum mismatch -> let ReAct LLM see crisp error in history
        if "missing required parameter" in err or "must be one of" in err:
            return False, tool_name, params, "Schema validation error returned to agent loop for correction."

        # 4. Deterministic: Transient network/search timeout -> retry once after brief backoff
        if tool_name == "browser_control" and ("timeout" in err or "temporarily" in err):
            time.sleep(1.0)
            return True, tool_name, params, "Retrying after transient network timeout."

        # 5. Deterministic: Unexpected modal dialog blocking desktop control
        if tool_name == "desktop_automation" and ("not found" in err or "focus" in err):
            logger.info("Recovery: attempting dialog dismissal before retry", "RECOVERY")
            return False, tool_name, params, "Returning desktop state to agent loop."

        # 6. Bounded AI-guided parameter repair for non-trivial errors
        prompt = (
            f"A tool execution failed.\nTool: {tool_name}\nParams: {json.dumps(params, default=str)[:800]}\n"
            f"Error: {error[:600]}\n"
            "Respond with JSON only: {\"can_retry\": true/false, \"reason\": \"...\", \"updated_params\": {...}}"
        )
        resp = self.inference.generate_json(prompt=prompt, system_prompt="Suggest a safe parameter fix or set can_retry=false.")
        if resp.success:
            try:
                data = json.loads(resp.text)
                if data.get("can_retry") and isinstance(data.get("updated_params"), dict):
                    return True, tool_name, data["updated_params"], str(data.get("reason") or "AI-suggested retry")
            except Exception:
                pass

        return False, tool_name, params, "No deterministic or safe recovery available."

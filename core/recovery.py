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
from safety.security import SideEffectCategory, classify_action_effect


def classify_failure(error: str) -> str:
    """Classify an error string into a bounded recovery category."""
    err = (error or "").lower()
    if not err:
        return "unknown"
    if "cancelled" in err or "aborted" in err:
        return "cancelled"
    if "denied by user" in err or "blocked by security" in err or "outside authorized" in err or "prohibited" in err:
        return "permission"
    if "auth_required" in err or "authentication required" in err or "login required" in err or "captcha" in err or "2fa" in err:
        return "authentication_required"
    if "ambiguous" in err or "disambiguation" in err or "multiple matches" in err:
        return "ambiguous_target"
    if "unsupported" in err or "unknown tool" in err or "not installed" in err or "not found on path" in err:
        return "unsupported"
    if "connect" in err and "11434" in err:
        return "service_offline"
    if "being used by another process" in err or "sharing violation" in err or "file is locked" in err or "permissionerror" in err or ("permission denied" in err and any(ext in err for ext in (".docx", ".xlsx", ".pptx", ".pdf", ".csv", ".txt", "errno 13"))):
        return "file_locked"
    if "permission denied" in err or "access is denied" in err or "unauthorized" in err:
        return "permission"
    if "timed out" in err or "timeout" in err or "temporarily" in err or "rate limit" in err or "net::err_" in err:
        return "transient_network"
    if "out of memory" in err or "cuda" in err or "vram" in err:
        return "resource_exhaustion"
    if "quality validation" in err or "unresolved template" in err or "rejected" in err or "placeholder" in err:
        return "validation_failure"
    if "missing required parameter" in err or "must be one of" in err or "must be " in err or "unknown parameter" in err or "requires non-empty" in err or "requires at least one" in err:
        return "schema_error"
    if (
        "no matching" in err
        or "not found" in err
        or "unknown ref" in err
        or "stale ref" in err
        or "option_not_found" in err
        or "waiting for selector" in err
        or "strict mode violation" in err
    ):
        return "locator_or_target_missing"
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

    @staticmethod
    def _strip_privileged_keys(params: dict[str, Any]) -> dict[str, Any]:
        blocked = {
            "approved", "is_approved", "verified", "is_verified",
            "authorization_token", "auth_token", "skip_confirmation",
            "bypass_security", "bypass_auth", "admin_override", "force_send",
        }
        return {
            k: v
            for k, v in (params or {}).items()
            if not str(k).startswith("_") and str(k).lower().strip() not in blocked
        }

    @staticmethod
    def _is_potentially_committed_non_idempotent(
        tool_name: str,
        params: dict[str, Any],
        error: str,
        action_spec: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> bool:
        """True when retrying blindly could duplicate a consequential side effect (send/submit/delete/move)."""
        fclass = classify_failure(error)
        # Confirmed pre-commit failures (missing target before clicking, schema mismatch, offline service, locked target file)
        if fclass in ("locator_or_target_missing", "schema_error", "service_offline", "ambiguous_target", "permission", "authentication_required", "cancelled", "file_locked"):
            return False

        effect_cat = str(
            (action_spec or {}).get("effect_category")
            or classify_action_effect(tool_name, params, context=context, action_spec=action_spec)
        )
        if effect_cat in SideEffectCategory.CONSEQUENTIAL_LEDGER_EFFECTS:
            return True

        if action_spec is not None:
            idem = str(action_spec.get("idempotency") or "")
            if idem == "safe_idempotent":
                return False
            if idem == "non_idempotent_observe_first":
                return True

        act = str(params.get("action") or params.get("operation") or params.get("mode") or "").lower().strip()
        if tool_name == "desktop_automation" and act in ("shortcut", "click_control", "type_text"):
            return True
        return False

    @staticmethod
    def _preserves_protected_invariants(
        tool_name: str,
        orig_params: dict[str, Any],
        new_params: dict[str, Any],
        contract: Any = None,
    ) -> tuple[bool, str]:
        """Ensure recovery never expands permissions or alters protected recipients, payloads, origins, or exclusions."""
        orig_act = str(orig_params.get("action") or orig_params.get("operation") or "").lower().strip()
        new_act = str(new_params.get("action") or new_params.get("operation") or orig_act).lower().strip()

        # Never escalate read-only/prepare action into submit/send/delete
        read_acts = {"navigate", "get_state", "extract_page", "search_extract", "list_windows", "inspect_controls", "read", "list", "search", "exists"}
        conseq_acts = {
            "send_message", "submit_form", "click_submit", "delete", "organize_apply",
            "whatsapp_message", "click", "click_ref", "som_click", "fill_ref",
            "press", "press_key", "select_option", "batch",
        }
        if orig_act in read_acts and new_act in conseq_acts:
            return False, f"Recovery cannot escalate '{orig_act}' into consequential action '{new_act}'."

        if not orig_params.get("send_now") and new_params.get("send_now"):
            return False, "Recovery cannot enable 'send_now=True'."
        if not orig_params.get("submit") and new_params.get("submit"):
            return False, "Recovery cannot enable 'submit=True'."

        # Protect recipient and message payload from being rewritten
        for key in ("recipient", "expected_channel", "message"):
            if orig_params.get(key) and new_params.get(key) and str(orig_params[key]) != str(new_params[key]):
                return False, f"Recovery cannot alter protected parameter '{key}'."

        if contract is not None:
            op_det = getattr(contract, "operation_details", {}) or {}
            if op_det.get("recipient") and new_params.get("recipient") and str(new_params["recipient"]) != str(op_det["recipient"]):
                return False, "Recovery cannot switch contract recipient."
            if op_det.get("message_payload") and new_params.get("value") and str(orig_params.get("value") or "") == str(op_det["message_payload"]):
                if str(new_params["value"]) != str(op_det["message_payload"]):
                    return False, "Recovery cannot alter literal user message payload."
            exclusions = {str(x).lower() for x in (getattr(contract, "exclusions", []) or [])}
            if exclusions & {"send_message", "do_not_send", "submit_form"}:
                if (
                    new_act in ("send_message", "submit_form", "click_submit")
                    or (new_act in ("press", "press_key") and str(new_params.get("key") or "").lower() in ("enter", "return"))
                    or new_params.get("send_now")
                    or new_params.get("submit")
                ):
                    return False, "Recovery violates user send/submit exclusion."

            # Prevent changing target domain/origin unexpectedly
            if orig_params.get("url") and new_params.get("url"):
                from urllib.parse import urlparse
                oh = urlparse(str(orig_params["url"]) if "://" in str(orig_params["url"]) else f"https://{orig_params['url']}").netloc.lower()
                nh = urlparse(str(new_params["url"]) if "://" in str(new_params["url"]) else f"https://{new_params['url']}").netloc.lower()
                if oh and nh and oh != nh:
                    return False, f"Recovery cannot redirect URL host from '{oh}' to '{nh}'."

        return True, "OK"

    def attempt_recovery(
        self,
        step_key: str,
        tool_name: str,
        params: dict[str, Any],
        error: str,
        *,
        action_spec: dict[str, Any] | None = None,
        contract: Any = None,
        cancel_event: Any = None,
    ) -> tuple[bool, str, dict[str, Any], str]:
        """
        Return (should_retry, alternative_tool, updated_params, strategy_note).
        Enforces action-level idempotency, protected parameter invariance, and bounded retries.
        """
        if cancel_event is not None and cancel_event.is_set():
            return False, tool_name, params, "Task cancelled; skipping recovery."
        tool_count = self._attempts.get(tool_name, 0) + 1
        self._attempts[tool_name] = tool_count

        sig = self._normalize_sig(tool_name, error)
        sig_count = self._error_signatures.get(sig, 0) + 1
        self._error_signatures[sig] = sig_count

        if tool_count > MAX_RETRIES:
            return False, tool_name, params, f"Max retries ({MAX_RETRIES}) reached for {tool_name}."

        fclass = classify_failure(error)

        # Never retry cancelled, permission-blocked, unsupported, auth-gated, ambiguous, or validation failures
        if fclass in ("cancelled", "permission", "unsupported", "authentication_required", "ambiguous_target"):
            return False, tool_name, params, f"Non-retryable boundary ({fclass})."

        if fclass == "validation_failure":
            return False, tool_name, params, "Content/input validation failure already bounded; avoiding regeneration loop."

        if sig_count >= 2:
            return False, tool_name, params, "Repeated deterministic error detected; halting further retries."

        # Action-level idempotency check: NEVER blindly retry potentially committed consequential operations!
        if self._is_potentially_committed_non_idempotent(tool_name, params, error, action_spec=action_spec):
            return False, tool_name, params, "REOBSERVE_REQUIRED: Potentially committed consequential action; re-observe environment instead of blind retry."

        # 1. Deterministic: Ollama connection lost -> coordinate restart through InferenceManager/LifecycleManager
        if fclass == "service_offline":
            try:
                from core.lifecycle import lifecycle_manager
                if lifecycle_manager.is_shutting_down:
                    return False, tool_name, params, "ARIA is shutting down; skipped Ollama restart."
                if hasattr(self.inference, "ensure_ollama_running"):
                    res = self.inference.ensure_ollama_running()
                    if isinstance(res, dict) and res.get("ready"):
                        return True, tool_name, params, "Ensured local Ollama service via LifecycleManager."
                    return False, tool_name, params, str((res or {}).get("error") or "Ollama service offline and could not be restarted.")
            except Exception:
                pass
            return False, tool_name, params, "Ollama service offline and could not be restarted."

        # 2. Deterministic: File locked by Word/Excel/PowerPoint (PermissionError) -> save with clean _v2 suffix
        if tool_name == "office_suite" and fclass == "file_locked":
            if contract is not None and (getattr(contract, "constraints", {}) or {}).get("do_not_overwrite"):
                return False, tool_name, params, "File locked and do_not_overwrite set."
            fn = str(params.get("filename") or "document.docx")
            stem, suf = os.path.splitext(fn)
            new_fn = f"{stem}_v{tool_count + 1}{suf}"
            updated = dict(params)
            updated["filename"] = new_fn
            return True, tool_name, updated, f"Target file was locked; retrying as '{new_fn}'."

        # 3. Deterministic: Missing parameter or enum mismatch -> let ReAct LLM see crisp error in history
        if fclass == "schema_error":
            return False, tool_name, params, "Schema validation error returned to agent loop for correction."

        # 4. Deterministic: Transient network/search timeout on safe read/navigate -> retry once after brief backoff
        if tool_name == "browser_control" and fclass == "transient_network":
            act = str(params.get("action") or "").lower()
            if act in ("navigate", "get_state", "extract_page", "search_extract", "search_site", "screenshot"):
                if cancel_event is not None:
                    if cancel_event.wait(1.0):
                        return False, tool_name, params, "Task cancelled during retry backoff."
                else:
                    time.sleep(1.0)
                return True, tool_name, params, "Retrying safe browser read/navigation after transient network timeout."
            return False, tool_name, params, "REOBSERVE_REQUIRED: Network error during interactive browser step; re-observe state before acting."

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

        # 7. Bounded AI-guided parameter repair (only for safe pre-commit locator/parameter mismatches, max 1 time per tool per task)
        if tool_name in ("content_generator", "office_suite") or tool_name in self._ai_repair_used:
            return False, tool_name, params, "No safe automated recovery available."
        if self.inference is None or not callable(getattr(self.inference, "generate_json", None)):
            return False, tool_name, params, "No inference manager available for parameter repair."

        self._ai_repair_used.add(tool_name)
        from models.base_client import parse_llm_json_response

        prompt = (
            f"A safe pre-commit tool step failed.\nTool: {tool_name}\nParams: {json.dumps(self._strip_privileged_keys(params), default=str)[:700]}\n"
            f"Error: {error[:500]}\n"
            "Suggest ONLY a safe parameter/locator correction without changing recipient, message payload, target host, or action risk.\n"
            'Respond with JSON only: {"can_retry": true/false, "reason": "...", "updated_params": {...}}'
        )
        resp = self.inference.generate_json(prompt=prompt, system_prompt="Suggest a safe parameter fix or set can_retry=false.")
        jr = parse_llm_json_response(resp)
        if jr.success and isinstance(jr.parsed, dict):
            data = jr.parsed
            if data.get("can_retry") and isinstance(data.get("updated_params"), dict):
                cand_params = self._strip_privileged_keys(data["updated_params"])
                ok_inv, inv_reason = self._preserves_protected_invariants(tool_name, params, cand_params, contract=contract)
                if not ok_inv:
                    logger.warning(f"Rejected unsafe AI recovery parameter mutation: {inv_reason}", "RECOVERY")
                    return False, tool_name, params, f"Recovery rejected: {inv_reason}"
                return True, tool_name, cand_params, str(data.get("reason") or "AI-suggested safe parameter repair")

        return False, tool_name, params, "No deterministic or safe recovery available."

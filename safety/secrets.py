"""
ARIA — DPAPI Secret Isolation & Prompt/Log Redaction (Phase 1)
Keeps paired tokens, API keys, and DPAPI-protected secrets isolated in the backend
and automatically scrubs registered secret values plus token patterns from logs,
LLM prompts, and tool observations.
"""
from __future__ import annotations

import re
import threading
from typing import Any, Iterable, Optional

_SECRET_LOCK = threading.Lock()
_REGISTERED_SECRETS: set[str] = set()

_GENERIC_SECRET_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Authorization\s*:\s*Basic\s+)[A-Za-z0-9+/=]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Cookie\s*:\s*[^;\r\n]*?\baria_companion_token=)[^\s;\r\n]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"([?&](?:token|key|secret|auth|code)=)[^&\s\"']+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(X-ARIA-Token\s*:\s*)[^\s\r\n]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+(@)"), r"\1[REDACTED]\2"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\baria_mob_[A-Za-z0-9_\-]+\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}\b"), "[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\bhf_[A-Za-z0-9]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:ghp_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,})\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[REDACTED]"),
    (
        re.compile(
            r'(["\'](?:api[_\-\s]?key|apikey|access[_\-\s]?token|remote[_\-\s]?token|pairing[_\-\s]?token|token|password|passwd|secret|bearer|client[_\-\s]?secret|private[_\-\s]?key|signing[_\-\s]?key)["\']\s*:\s*["\'])([^"\']*)(["\'])',
            re.IGNORECASE,
        ),
        r"\1[REDACTED]\3",
    ),
    (
        re.compile(
            r"(\b(?:api[_\-\s]?key|apikey|access[_\-\s]?token|remote[_\-\s]?token|pairing[_\-\s]?token|token|password|passwd|secret|bearer)\s*[:=]\s*['\"]?)([^\s'\",;}]{4,})",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
]

_SENSITIVE_DICT_KEYS = frozenset({
    "api_key", "apikey", "access_token", "remote_token", "pairing_token",
    "token", "secret", "password", "passwd", "authorization", "cookie",
    "bearer", "client_secret", "private_key", "signing_key", "x-aria-token",
    "token_dpapi", "token_hash", "ciphertext",
})


def register_runtime_secret(value: Optional[str]) -> None:
    """Register a runtime secret plaintext for automatic redaction across logs/prompts."""
    val = str(value or "").strip()
    if len(val) < 6:
        return
    with _SECRET_LOCK:
        _REGISTERED_SECRETS.add(val)


def unregister_runtime_secret(value: Optional[str]) -> None:
    """Remove a retired/revoked secret from the in-memory redaction registry."""
    val = str(value or "").strip()
    if not val:
        return
    with _SECRET_LOCK:
        _REGISTERED_SECRETS.discard(val)


def register_secrets_from_db(db_obj: Any) -> int:
    """Hydrate runtime redaction registry with all decrypted DPAPI secrets & paired tokens in SQLite."""
    count = 0
    if db_obj is None:
        return 0
    try:
        values = db_obj.get_all_secret_values()
        for v in values:
            register_runtime_secret(v)
            count += 1
        if hasattr(db_obj, "get_all_paired_tokens_for_redaction"):
            for tok in db_obj.get_all_paired_tokens_for_redaction():
                register_runtime_secret(tok)
                count += 1
    except Exception:
        pass
    return count


def redact_secrets(text: Any, extra_secrets: Optional[Iterable[str]] = None) -> str:
    """Scrub registered DPAPI secrets and sensitive token patterns from arbitrary text."""
    s = "" if text is None else str(text)
    if not s:
        return s

    with _SECRET_LOCK:
        active = list(_REGISTERED_SECRETS)
    if extra_secrets:
        for item in extra_secrets:
            item_s = str(item or "").strip()
            if len(item_s) >= 6:
                active.append(item_s)

    # Longest secrets first so prefixes never leave trailing tails
    for secret_val in sorted(set(active), key=len, reverse=True):
        if secret_val and secret_val in s:
            s = s.replace(secret_val, "[SECRET_REDACTED]")

    for pat, repl in _GENERIC_SECRET_PATTERNS:
        s = pat.sub(repl, s)
    return s


def redact_structured(
    obj: Any,
    extra_secrets: Optional[Iterable[str]] = None,
    _seen: Optional[set[int]] = None,
) -> Any:
    """Recursively redact secret strings and sensitive dict values with cycle protection."""
    if isinstance(obj, str):
        return redact_secrets(obj, extra_secrets=extra_secrets)
    if not isinstance(obj, (dict, list, tuple, set)):
        return obj
    seen = _seen if _seen is not None else set()
    obj_id = id(obj)
    if obj_id in seen:
        return "[CIRCULAR_REF]"
    seen.add(obj_id)
    try:
        if isinstance(obj, dict):
            out: dict[Any, Any] = {}
            for k, v in obj.items():
                key_norm = str(k).strip().lower().replace("-", "_")
                if key_norm in _SENSITIVE_DICT_KEYS and v not in (None, "", False):
                    out[k] = "[REDACTED]"
                else:
                    out[k] = redact_structured(v, extra_secrets=extra_secrets, _seen=seen)
            return out
        if isinstance(obj, list):
            return [redact_structured(v, extra_secrets=extra_secrets, _seen=seen) for v in obj]
        if isinstance(obj, tuple):
            return tuple(redact_structured(v, extra_secrets=extra_secrets, _seen=seen) for v in obj)
        return [redact_structured(v, extra_secrets=extra_secrets, _seen=seen) for v in obj]
    finally:
        seen.discard(obj_id)

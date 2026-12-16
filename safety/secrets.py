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
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"([?&](?:token|key|secret|auth)=)[^&\s\"']+", re.IGNORECASE),
    re.compile(r"(X-ARIA-Token\s*:\s*)[^\s\r\n]+", re.IGNORECASE),
    re.compile(r"\b(sk-[A-Za-z0-9_\-]{12,})\b"),
    re.compile(r"\b(hf_[A-Za-z0-9]{12,})\b"),
    re.compile(r"\b(ghp_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,})\b"),
    re.compile(r"\b(AIza[0-9A-Za-z_\-]{20,})\b"),
    re.compile(
        r"((?:api[_\-\s]?key|access[_\-\s]?token|remote[_\-\s]?token|pairing[_\-\s]?token|password|passwd|secret)\s*[:=]\s*['\"]?)([^\s'\",;}]{4,})",
        re.IGNORECASE,
    ),
]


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

    for pat in _GENERIC_SECRET_PATTERNS:
        if pat.groups >= 2:
            s = pat.sub(r"\1[REDACTED]", s)
        elif pat.groups == 1:
            # Group 1 holds prefix when trailing token is matched outside group,
            # or holds the entire key token (sk-/hf-/AIza/ghp_).
            def _repl(m: re.Match[str]) -> str:
                g1 = m.group(1)
                full = m.group(0)
                if full.startswith(("sk-", "hf_", "ghp_", "github_pat_", "AIza")):
                    return "[REDACTED]"
                return f"{g1}[REDACTED]"
            s = pat.sub(_repl, s)
        else:
            s = pat.sub("[REDACTED]", s)
    return s


def redact_structured(obj: Any, extra_secrets: Optional[Iterable[str]] = None) -> Any:
    """Recursively redact secret strings inside dicts/lists/tuples before prompts or logs."""
    if isinstance(obj, str):
        return redact_secrets(obj, extra_secrets=extra_secrets)
    if isinstance(obj, dict):
        return {k: redact_structured(v, extra_secrets=extra_secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_structured(v, extra_secrets=extra_secrets) for v in obj]
    if isinstance(obj, tuple):
        return tuple(redact_structured(v, extra_secrets=extra_secrets) for v in obj)
    return obj

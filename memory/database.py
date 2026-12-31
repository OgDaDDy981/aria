"""
ARIA — SQLite + FTS5 Persistent Memory, Conversations, Tasks & DPAPI Store (v5.1)
Separates Conversations and Task Executions cleanly while preserving existing
preferences, memories, workflows, artifacts, and DPAPI-encrypted secrets.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import html
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
import weakref
from pathlib import Path
from typing import Any, Optional

from config import (
    AUDIT_MAX_ROWS,
    DB_FILE,
    DEFAULT_MODEL,
    DEFAULT_VISION_MODEL,
    LEGACY_HISTORY_FILE,
    PREFERENCES_FILE,
    THEME,
)
from memory.logger import logger, redact_sensitive


# ─── Windows DPAPI Encryption (zero external dependency) ──────────────────────

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


_DPAPI_CONFIGURED = False
_DPAPI_NON_NT_WARNED = False


def _configure_dpapi_prototypes() -> None:
    global _DPAPI_CONFIGURED
    if _DPAPI_CONFIGURED or os.name != "nt":
        return
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = ctypes.wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(ctypes.wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    _DPAPI_CONFIGURED = True


def _clamp_limit(limit: Any, default: int = 100, maximum: int = 500) -> int:
    try:
        val = int(limit)
    except (TypeError, ValueError):
        return default
    if val <= 0:
        return maximum
    return min(val, maximum)


def _escape_like(term: str) -> str:
    return str(term or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def dpapi_protect(plaintext: str) -> str:
    """Encrypt sensitive string using current Windows user's DPAPI credentials."""
    global _DPAPI_NON_NT_WARNED
    if not plaintext:
        return ""
    if os.name != "nt":
        if not _DPAPI_NON_NT_WARNED:
            logger.warning("DPAPI unavailable on non-Windows OS; storing secret with b64: encoding (not encrypted).", "DB")
            _DPAPI_NON_NT_WARNED = True
        return "b64:" + base64.b64encode(plaintext.encode("utf-8")).decode("ascii")
    try:
        _configure_dpapi_prototypes()
        raw = plaintext.encode("utf-8")
        buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(in_blob), "ARIA_SECRET", None, None, None, 0, ctypes.byref(out_blob)
        )
        if not ok:
            raise RuntimeError(f"CryptProtectData failed (error {ctypes.get_last_error()})")
        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception as e:
        logger.warning(f"DPAPI encryption failed: {e}", "DB")
        raise RuntimeError(f"DPAPI encryption failed: {e}") from e


def dpapi_unprotect(encoded: str) -> str:
    """Decrypt DPAPI-protected string (or decode b64: fallback on non-Windows)."""
    if not encoded:
        return ""
    if encoded.startswith("b64:"):
        if os.name != "nt":
            logger.warning("Decoding b64:-encoded secret on non-Windows OS (not encrypted at rest).", "DB")
        try:
            return base64.b64decode(encoded[4:]).decode("utf-8")
        except Exception:
            return ""
    if not encoded.startswith("dpapi:"):
        logger.warning("Encountered unprefixed plaintext secret in storage; re-save to encrypt with DPAPI.", "DB")
        return encoded
    if os.name != "nt":
        return ""
    try:
        _configure_dpapi_prototypes()
        raw = base64.b64decode(encoded[6:])
        buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
        )
        if not ok:
            logger.warning("DPAPI decryption failed (CryptUnprotectData returned FALSE).", "DB")
            return ""
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception as e:
        logger.warning(f"DPAPI decryption failed: {e}", "DB")
        return ""


_GREETING_ONLY_RE = re.compile(
    r"^(?:h[iey]+(?:\s+there|\s+aria)?|hello(?:\s+aria|\s+there)?|good\s+(?:morning|afternoon|evening)|"
    r"thanks?(?:\s+you)?|ok(?:ay)?|yo|sup|how\s+are\s+you|who\s+are\s+you|test)[!?. ]*$",
    re.IGNORECASE,
)


def _to_title_case(text: str) -> str:
    """Format short conversation titles cleanly while preserving acronyms."""
    small = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "via", "with"}
    words = text.split()
    out: list[str] = []
    for idx, w in enumerate(words):
        if w.isupper() and len(w) >= 2:
            out.append(w)
        elif idx not in (0, len(words) - 1) and w.lower() in small:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def derive_conversation_title(command: str, allow_greeting_provisional: bool = True) -> str:
    """Generate a concise, meaningful conversation title from the user's subject."""
    raw = re.sub(r"\s+", " ", (command or "").strip())
    if not raw or raw.lower() in ("assistant", "user", "system", "model"):
        return "New Chat"
    if allow_greeting_provisional and _GREETING_ONLY_RE.match(raw):
        return "New Chat"

    # Collapse verbose directory paths to filename
    cleaned = re.sub(r"(?:[A-Za-z]:\\|/)[^\s\"']+[\\/]([^\\/\s\"']+)", r"\1", raw)

    # Strip conversational request filler prefixes cleanly
    prefix_re = re.compile(
        r"^(?:can\s+you\s+|could\s+you\s+|would\s+you\s+|please\s+|hey\s+aria[,]?\s*|"
        r"tell\s+me\s+(?:and\s+)?|explain\s+(?:to\s+)?me\s+|the\s+concept\s+of\s+|"
        r"explain\s+|describe\s+|show\s+me\s+|give\s+me\s+|create\s+|make\s+|build\s+|"
        r"(?:a\s+|an\s+|the\s+)?word\s+(?:blank\s+)?document\s+(?:named\s+\S+\s+(?:on|about|for|covering)\s+|(?:on|about|for)\s+)?|"
        r"open\s+a\s+word\s+(?:blank\s+)?document\s+and\s+(?:inside\s+)?(?:add|write)\s+|"
        r"detailed\s+notes\s+(?:for|on|about)\s+|notes\s+(?:for|on|about)\s+|"
        r"plot\s+(?:an?\s+)?(?:example\s+)?(?:graph|chart|curve)\s+(?:of|for)\s+|what\s+is\s+|what\s+are\s+|how\s+does\s+)+",
        re.IGNORECASE,
    )
    topic = prefix_re.sub("", cleaned).strip(" ?!.")
    # Normalize interactive math/widget titles concisely (e.g. "an interactive graph for parabola" -> "Interactive Parabola Explorer")
    low_raw = raw.lower()
    im = re.match(
        r"^(?:an?\s+)?interactive\s+(?:graph|plot|chart|widget|visualization|explorer|demo)\s+(?:of|for|about)\s+(.+)$",
        topic,
        re.IGNORECASE,
    )
    if im:
        subj = re.sub(r"\s+(?:with\s+.*|using\s+.*)$", "", im.group(1), flags=re.IGNORECASE).strip(" ?!.,;:")
        if subj and len(subj.split()) <= 5:
            return f"Interactive {_to_title_case(subj)} Explorer"[:52]

    # Strip trailing fluff clauses
    topic = re.sub(
        r"\s+(?:with\s+the\s+help\s+of\s+.*|with\s+(?:equations|graphs|examples|diagrams).*|"
        r"using\s+(?:equations|graphs).*|in\s+the\s+most\s+simple\s+way.*|i\s+want\s+to\s+understand.*|"
        r"and\s+explain\s+why.*)$",
        "",
        topic,
        flags=re.IGNORECASE,
    ).strip(" ?!.,;:")

    if not topic or topic.lower() in ("this stuff", "this", "it", "that", "assistant", "user", "system"):
        topic = cleaned
    if topic.lower() in ("assistant", "user", "system", "model"):
        return "New Chat"

    # Contextual prefix when user asked to understand/explain vs notes vs plot
    if re.search(r"\b(?:explain|understand|concept|what\s+is)\b", low_raw) and not topic.lower().startswith("understanding "):
        if len(topic.split()) <= 5 and not any(k in low_raw for k in ("document", "notes", "plot ", "chart", "code")):
            topic = f"Understanding {_to_title_case(topic)}"
        else:
            topic = _to_title_case(topic)
    elif (re.search(r"\bnotes\b", low_raw) or "word document" in low_raw) and "notes" not in topic.lower() and len(topic.split()) <= 4:
        topic = f"{_to_title_case(topic)} Notes"
    else:
        topic = _to_title_case(topic)

    if len(topic) <= 52:
        return topic
    cut = topic[:51].rsplit(" ", 1)[0]
    return (cut + "…") if cut else (topic[:51] + "…")


# ─── SQLite Database ──────────────────────────────────────────────────────────

DEFAULT_PREFERENCES: dict[str, Any] = {
    "provider": "ollama",
    "model": DEFAULT_MODEL,
    "fallback_model": "qwen3.5:2b",
    "vision_model": DEFAULT_VISION_MODEL,
    "performance_profile": "balanced",
    "auto_adapt_profile": True,
    "theme": THEME,
    "autonomy_level": "medium",
    "safe_mode": True,
    "sandbox_enabled": True,
    "max_retries": 2,
    "dynamic_replan": True,
    "voice_enabled": False,
    "voice_tts_enabled": False,
    "voice_wake_word": False,
    "voice_rate": 1.0,
    "voice_language": "auto",
    "voice_whisper_model": "base",
    "voice_mic_device": "",
    "remote_access_enabled": False,
    "companion_same_network": True,
    "global_shortcut": "ctrl+shift+space",
    "onboarding_completed": False,
    "active_conversation_id": "",
    "active_project_id": "",
    "motion_mode": "full",
    "focus_mode": False,
    "installed_packs": [],
    # Authoritative dependency & zero-leftover lifecycle defaults
    "auto_start_dependencies": True,
    "stop_owned_dependencies_on_exit": True,
    "keep_ollama_running": False,
    "stop_ollama_on_exit": True,
    "everything_enabled": True,
    "manage_everything_lifecycle": True,
    "start_everything_with_aria": False,
    "manage_optional_services": True,
    "auto_reclaim_idle_resources": True,
    "idle_unload_seconds": 180,
    "auto_gpu_yield": True,
    "browser_cdp_enabled": False,
    "browser_cdp_url": "http://127.0.0.1:9222",
    # Isolated virtual cursor & elegant minimal in-app control HUD defaults
    "control_mode": "isolated",
    "in_app_control_hud": True,
    "desktop_hud_enabled": True,
}

_ACTIVE_DB_STATES = (
    "CREATED", "QUEUED", "PLANNING", "RUNNING", "EXECUTING",
    "WAITING_FOR_APPROVAL", "AWAITING_APPROVAL", "VERIFYING", "RECOVERING", "PAUSED",
)


class AriaDatabase:
    """Thread-safe SQLite + FTS5 persistent store for ARIA."""

    def __init__(self, db_path: Path = DB_FILE) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._wal_initialized = False
        self._init_schema()
        self._migrate_legacy_files()
        try:
            from core.lifecycle import lifecycle_manager
            self_ref = weakref.ref(self)
            lifecycle_manager.register_shutdown_hook(
                f"db_wal:{id(self)}",
                lambda r=self_ref: (r().checkpoint_and_close() if r() is not None else None),
                priority=92,
                idle_reclaim=False,
            )
        except Exception:
            pass

    def checkpoint_and_close(self) -> dict[str, Any]:
        """Flush SQLite WAL safely into the main DB on exit via TRUNCATE checkpoint."""
        with self._lock:
            if not self.db_path.exists():
                return {"checkpointed": False, "reason": "db_missing"}
            conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
            try:
                row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
                conn.commit()
                busy = int(row[0]) if row is not None else 1
                return {
                    "checkpointed": busy == 0,
                    "busy": busy != 0,
                    "wal_result": list(row) if row is not None else [],
                }
            finally:
                conn.close()

    @staticmethod
    def _rebuild_fts_indexes(conn: sqlite3.Connection) -> None:
        """Rebuild all FTS5 indexes safely after migrations, corruption checks, or VACUUM."""
        try:
            conn.execute("INSERT INTO memories_fts(memories_fts) VALUES ('rebuild')")
        except Exception as exc:
            logger.debug(f"Could not rebuild memories_fts: {exc}", "DB")
        try:
            conn.execute("DELETE FROM tasks_fts")
            conn.execute(
                "INSERT INTO tasks_fts(task_id, command, summary, final_output) "
                "SELECT id, command, summary, final_output FROM tasks"
            )
        except Exception as exc:
            logger.debug(f"Could not rebuild tasks_fts: {exc}", "DB")
        try:
            conn.execute("DELETE FROM vault_docs_fts")
            conn.execute(
                "INSERT INTO vault_docs_fts(doc_id, file_name, content) "
                "SELECT id, file_name, content FROM vault_docs"
            )
        except Exception as exc:
            logger.debug(f"Could not rebuild vault_docs_fts: {exc}", "DB")

    def vacuum(self) -> None:
        """Compact SQLite database safely and keep FTS5 indexes synchronized."""
        with self._lock, self._connect() as conn:
            conn.execute("VACUUM")
            self._rebuild_fts_indexes(conn)

    def _connect(self) -> sqlite3.Connection:
        class _AutoCloseConn(sqlite3.Connection):
            def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
                try:
                    return bool(super().__exit__(exc_type, exc_val, exc_tb))
                finally:
                    try:
                        self.close()
                    except Exception:
                        pass

        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            check_same_thread=False,
            factory=_AutoCloseConn,
        )
        try:
            conn.row_factory = sqlite3.Row
            if not self._wal_initialized:
                conn.execute("PRAGMA journal_mode=WAL;")
                self._wal_initialized = True
            conn.execute("PRAGMA foreign_keys=ON;")
            return conn
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            raise

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    def _backup_database(self, conn: sqlite3.Connection, reason: str = "migration") -> Path | None:
        """Create an atomic SQLite online backup (safe under WAL mode) before any migration/reconciliation."""
        try:
            if not self.db_path.exists():
                return None
            safe_reason = re.sub(r"[^A-Za-z0-9_-]+", "_", reason or "backup")[:24]
            bak = self.db_path.with_name(f"{self.db_path.stem}_pre_{safe_reason}_{int(time.time())}.db.bak")
            if not bak.exists():
                bak_conn = sqlite3.connect(str(bak))
                try:
                    conn.backup(bak_conn)
                finally:
                    bak_conn.close()
            try:
                baks = sorted(
                    self.db_path.parent.glob(f"{self.db_path.stem}_pre_*.db.bak"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for old_bak in baks[5:]:
                    old_bak.unlink(missing_ok=True)
            except OSError:
                pass
            return bak
        except Exception:
            return None

    def _reconcile_missing_task_messages(self, conn: sqlite3.Connection) -> int:
        """Idempotently restore an assistant message ONLY when a conversation task persisted final_output without an assistant message row."""
        missing = conn.execute(
            """
            SELECT t.id, t.conversation_id, t.command, t.status, t.model, t.final_output,
                   t.error, t.verification_json, t.timings_json, t.duration_ms,
                   COALESCE(t.completed_at, t.created_at) AS msg_ts
            FROM tasks t
            INNER JOIN conversations c ON c.id = t.conversation_id
            WHERE t.conversation_id != ''
              AND trim(coalesce(t.final_output, '')) != ''
              AND lower(trim(t.final_output)) NOT IN ('assistant', 'user', 'system', 'model')
              AND upper(t.status) IN ('COMPLETED', 'PARTIALLY_COMPLETED', 'FAILED', 'INTERRUPTED', 'CANCELLED')
              AND NOT EXISTS (
                  SELECT 1 FROM messages m
                  WHERE m.task_id = t.id AND lower(trim(m.role)) = 'assistant'
              )
            ORDER BY t.created_at ASC
            """
        ).fetchall()
        if not missing:
            return 0
        self._backup_database(conn, "reconcile_tasks")
        restored = 0
        for tr in missing:
            st = str(tr["status"] or "").upper()
            try:
                ver = json.loads(tr["verification_json"] or "{}")
            except Exception:
                ver = {}
            try:
                timings = json.loads(tr["timings_json"] or "{}")
            except Exception:
                timings = {}
            meta = {
                "success": st == "COMPLETED",
                "partial_success": st == "PARTIALLY_COMPLETED",
                "cancelled": st == "CANCELLED",
                "command": tr["command"] or "",
                "model": tr["model"] or "",
                "error": tr["error"] or "",
                "verification": ver if isinstance(ver, dict) else {},
                "timings": timings if isinstance(timings, dict) else {},
                "duration_ms": int(tr["duration_ms"] or 0),
                "reconciled_from_task": True,
            }
            conn.execute(
                "INSERT INTO messages(session_id, conversation_id, task_id, role, content, attachments_json, metadata_json, created_at) "
                "VALUES ('default', ?, ?, 'assistant', ?, '[]', ?, ?)",
                (
                    tr["conversation_id"],
                    tr["id"],
                    str(tr["final_output"]),
                    json.dumps(meta),
                    float(tr["msg_ts"] or time.time()),
                ),
            )
            restored += 1
        if restored:
            logger.info(f"Reconciled {restored} persisted task output(s) missing assistant message rows.", "DB")
        return restored

    def _repair_malformed_history(self, conn: sqlite3.Connection) -> None:
        """Back up DB if malformed role/title entries exist, then clean corrupt artifacts safely."""
        bad_msg_where = (
            "lower(trim(role)) NOT IN ('user', 'assistant', 'system') "
            "OR ("
            "  lower(trim(role)) = 'assistant' "
            "  AND lower(trim(content)) IN ('assistant', 'user', 'system', 'model') "
            "  AND trim(coalesce(task_id, '')) = '' "
            "  AND trim(coalesce(metadata_json, '')) IN ('', '{}')"
            ") "
            "OR trim(content) = ''"
        )
        bad_msgs = conn.execute(f"SELECT COUNT(*) FROM messages WHERE {bad_msg_where}").fetchone()[0]
        bad_convs = conn.execute(
            "SELECT id, title FROM conversations WHERE lower(trim(title)) IN ('assistant', 'user', 'system', 'model', '')"
        ).fetchall()
        if not bad_msgs and not bad_convs:
            return
        bak = self._backup_database(conn, "repair")
        if bak is None and self.db_path.exists():
            logger.warning("Aborting malformed history deletion because database backup failed.", "DB")
            return
        if bad_msgs:
            conn.execute(f"DELETE FROM messages WHERE {bad_msg_where}")
            logger.info(f"Removed {bad_msgs} malformed role/empty message row(s) from SQLite history.", "DB")
        for cr in conn.execute("SELECT id, title, manual_title FROM conversations").fetchall():
            tl = str(cr["title"] or "").strip().lower()
            if tl in ("assistant", "user", "system", "model", "") or (tl == "new chat" and not cr["manual_title"]):
                u_rows = conn.execute(
                    "SELECT content FROM messages WHERE conversation_id = ? AND role = 'user' ORDER BY id ASC LIMIT 8",
                    (cr["id"],),
                ).fetchall()
                for ur in u_rows:
                    cand = derive_conversation_title(ur["content"], allow_greeting_provisional=True)
                    if cand != "New Chat":
                        conn.execute("UPDATE conversations SET title = ? WHERE id = ?", (cand, cr["id"]))
                        break
                else:
                    if tl in ("assistant", "user", "system", "model", ""):
                        conn.execute("UPDATE conversations SET title = 'New Chat' WHERE id = ?", (cr["id"],))

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS secrets (
                    key TEXT PRIMARY KEY,
                    ciphertext TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT 'New Chat',
                    status TEXT NOT NULL DEFAULT 'IDLE',
                    active_task_id TEXT DEFAULT '',
                    pending_clarification_json TEXT DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_activity_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL DEFAULT '',
                    command TEXT NOT NULL,
                    status TEXT NOT NULL,
                    current_operation TEXT DEFAULT '',
                    profile TEXT DEFAULT 'balanced',
                    model TEXT DEFAULT '',
                    plan_json TEXT DEFAULT '[]',
                    summary TEXT DEFAULT '',
                    final_output TEXT DEFAULT '',
                    error TEXT DEFAULT '',
                    verification_json TEXT DEFAULT '{}',
                    timings_json TEXT DEFAULT '{}',
                    duration_ms INTEGER DEFAULT 0,
                    created_at REAL NOT NULL,
                    completed_at REAL
                );

                CREATE TABLE IF NOT EXISTS task_steps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    step_num INTEGER NOT NULL,
                    tool_name TEXT NOT NULL,
                    params_json TEXT DEFAULT '{}',
                    success INTEGER NOT NULL,
                    output TEXT DEFAULT '',
                    error TEXT DEFAULT '',
                    duration_ms INTEGER DEFAULT 0,
                    verification_json TEXT DEFAULT '{}',
                    FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL DEFAULT 'default',
                    conversation_id TEXT NOT NULL DEFAULT '',
                    task_id TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    attachments_json TEXT DEFAULT '[]',
                    metadata_json TEXT DEFAULT '{}',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    task_id TEXT DEFAULT '',
                    conversation_id TEXT DEFAULT '',
                    name TEXT NOT NULL,
                    file_path TEXT NOT NULL UNIQUE,
                    artifact_type TEXT NOT NULL,
                    size_bytes INTEGER DEFAULT 0,
                    verified INTEGER DEFAULT 0,
                    verification_summary TEXT DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'fact',
                    key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source TEXT DEFAULT 'user',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    command_template TEXT NOT NULL,
                    usage_count INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    category TEXT NOT NULL,
                    action TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    details_redacted TEXT DEFAULT ''
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                    category, key, content, content='memories', content_rowid='id'
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
                    task_id UNINDEXED, command, summary, final_output
                );

                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    context_note TEXT DEFAULT '',
                    folder_path TEXT DEFAULT '',
                    archived INTEGER DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bookmarks (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'answer',
                    content TEXT NOT NULL,
                    payload_json TEXT DEFAULT '{}',
                    conversation_id TEXT DEFAULT '',
                    message_id INTEGER DEFAULT 0,
                    project_id TEXT DEFAULT '',
                    tags TEXT DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vault_folders (
                    id TEXT PRIMARY KEY,
                    folder_path TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL,
                    last_indexed_at REAL DEFAULT 0,
                    doc_count INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vault_docs (
                    id TEXT PRIMARY KEY,
                    folder_id TEXT NOT NULL,
                    file_path TEXT NOT NULL UNIQUE,
                    file_name TEXT NOT NULL,
                    page_num INTEGER DEFAULT 0,
                    mtime REAL NOT NULL,
                    content TEXT NOT NULL,
                    indexed_at REAL NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS vault_docs_fts USING fts5(
                    doc_id UNINDEXED, file_name, content
                );

                CREATE TABLE IF NOT EXISTS todo_items (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    due_at REAL DEFAULT 0,
                    completed INTEGER DEFAULT 0,
                    project_id TEXT DEFAULT '',
                    conversation_id TEXT DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS undo_journal (
                    id TEXT PRIMARY KEY,
                    op_type TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    target_path TEXT DEFAULT '',
                    backup_path TEXT DEFAULT '',
                    reversible INTEGER DEFAULT 0,
                    detail TEXT DEFAULT '',
                    undone INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS templates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    doc_type TEXT NOT NULL,
                    template_mode TEXT DEFAULT '',
                    file_path TEXT NOT NULL,
                    blueprint_json TEXT DEFAULT '{}',
                    design_dna_json TEXT DEFAULT '{}',
                    tags_json TEXT DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS paired_devices (
                    id TEXT PRIMARY KEY,
                    device_name TEXT NOT NULL,
                    user_agent TEXT DEFAULT '',
                    token_hash TEXT NOT NULL UNIQUE,
                    token_dpapi TEXT NOT NULL,
                    pairing_method TEXT DEFAULT 'qr_code',
                    revoked INTEGER DEFAULT 0,
                    last_seen_at REAL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS queued_tasks (
                    id TEXT PRIMARY KEY,
                    command TEXT NOT NULL,
                    conversation_id TEXT DEFAULT '',
                    project_id TEXT DEFAULT '',
                    response_mode TEXT DEFAULT 'auto',
                    status TEXT NOT NULL DEFAULT 'queued',
                    result_summary TEXT DEFAULT '',
                    error TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    started_at REAL DEFAULT 0,
                    completed_at REAL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS scheduled_routines (
                    id TEXT PRIMARY KEY,
                    routine_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    interval_minutes INTEGER NOT NULL DEFAULT 60,
                    run_on_battery INTEGER DEFAULT 0,
                    require_idle INTEGER DEFAULT 1,
                    enabled INTEGER DEFAULT 1,
                    next_run_at REAL NOT NULL,
                    last_run_at REAL DEFAULT 0,
                    last_status TEXT DEFAULT 'pending',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mcp_servers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    command TEXT NOT NULL,
                    args_json TEXT DEFAULT '[]',
                    env_json TEXT DEFAULT '{}',
                    enabled INTEGER DEFAULT 0,
                    trust_level TEXT DEFAULT 'ask',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS env_hints (
                    id TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    hint_key TEXT NOT NULL,
                    hint_text TEXT NOT NULL,
                    metadata_json TEXT DEFAULT '{}',
                    confidence REAL DEFAULT 0.8,
                    use_count INTEGER DEFAULT 1,
                    last_used_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    UNIQUE(category, hint_key)
                );

                CREATE TABLE IF NOT EXISTS lessons (
                    id TEXT PRIMARY KEY,
                    domain TEXT NOT NULL,
                    error_sig TEXT NOT NULL,
                    error_pattern TEXT NOT NULL,
                    fix_rule TEXT NOT NULL,
                    example_context TEXT DEFAULT '',
                    confidence REAL DEFAULT 0.85,
                    verified_count INTEGER DEFAULT 1,
                    hit_count INTEGER DEFAULT 0,
                    last_used_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    UNIQUE(domain, error_sig)
                );

                CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                    INSERT INTO memories_fts(rowid, category, key, content)
                    VALUES (new.id, new.category, new.key, new.content);
                END;
                CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                    INSERT INTO memories_fts(memories_fts, rowid, category, key, content)
                    VALUES ('delete', old.id, old.category, old.key, old.content);
                END;
                CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                    INSERT INTO memories_fts(memories_fts, rowid, category, key, content)
                    VALUES ('delete', old.id, old.category, old.key, old.content);
                    INSERT INTO memories_fts(rowid, category, key, content)
                    VALUES (new.id, new.category, new.key, new.content);
                END;

                CREATE TRIGGER IF NOT EXISTS tasks_ai AFTER INSERT ON tasks BEGIN
                    INSERT INTO tasks_fts(task_id, command, summary, final_output)
                    VALUES (new.id, new.command, new.summary, new.final_output);
                END;
                CREATE TRIGGER IF NOT EXISTS tasks_ad AFTER DELETE ON tasks BEGIN
                    DELETE FROM tasks_fts WHERE task_id = old.id;
                END;
                CREATE TRIGGER IF NOT EXISTS tasks_au AFTER UPDATE ON tasks BEGIN
                    DELETE FROM tasks_fts WHERE task_id = old.id;
                    INSERT INTO tasks_fts(task_id, command, summary, final_output)
                    VALUES (new.id, new.command, new.summary, new.final_output);
                END;
                """
            )

            # Safe incremental schema upgrades for existing aria.db databases
            self._ensure_column(conn, "conversations", "manual_title", "INTEGER DEFAULT 0")
            self._ensure_column(conn, "conversations", "pinned", "INTEGER DEFAULT 0")
            self._ensure_column(conn, "conversations", "archived", "INTEGER DEFAULT 0")
            self._ensure_column(conn, "conversations", "project_id", "TEXT DEFAULT ''")
            self._ensure_column(conn, "conversations", "draft_text", "TEXT DEFAULT ''")
            self._ensure_column(conn, "conversations", "parent_conv_id", "TEXT DEFAULT ''")
            self._ensure_column(conn, "conversations", "branch_point_msg_id", "INTEGER DEFAULT 0")
            self._ensure_column(conn, "conversations", "rolling_state_json", "TEXT DEFAULT '{}'")
            self._ensure_column(conn, "workflows", "steps_json", "TEXT DEFAULT '[]'")
            self._ensure_column(conn, "workflows", "params_schema_json", "TEXT DEFAULT '[]'")
            self._ensure_column(conn, "workflows", "trigger_pattern", "TEXT DEFAULT ''")
            self._ensure_column(conn, "workflows", "last_verified_at", "REAL DEFAULT 0")
            self._ensure_column(conn, "workflows", "success_count", "INTEGER DEFAULT 0")
            self._ensure_column(conn, "workflows", "auto_learned", "INTEGER DEFAULT 0")
            self._ensure_column(conn, "tasks", "conversation_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "tasks", "current_operation", "TEXT DEFAULT ''")
            self._ensure_column(conn, "tasks", "verification_json", "TEXT DEFAULT '{}'")
            self._ensure_column(conn, "tasks", "timings_json", "TEXT DEFAULT '{}'")
            self._ensure_column(conn, "tasks", "task_graph_json", "TEXT DEFAULT '{}'")
            self._ensure_column(conn, "messages", "conversation_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "messages", "task_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "messages", "metadata_json", "TEXT DEFAULT '{}'")
            self._ensure_column(conn, "artifacts", "conversation_id", "TEXT DEFAULT ''")
            self._ensure_column(conn, "artifacts", "project_id", "TEXT DEFAULT ''")
            self._ensure_column(conn, "artifacts", "bookmarked", "INTEGER DEFAULT 0")
            self._ensure_column(conn, "vault_folders", "project_id", "TEXT DEFAULT ''")
            self._ensure_column(conn, "vault_docs", "content_hash", "TEXT DEFAULT ''")
            self._ensure_column(conn, "paired_devices", "expires_at", "REAL DEFAULT 0")
            self._ensure_column(conn, "queued_tasks", "payload_json", "TEXT DEFAULT '{}'")

            # Migrate legacy external-content rowid FTS tables (unsafe across VACUUM on TEXT PRIMARY KEY tables)
            # to standalone FTS tables keyed by stable TEXT primary keys (`task_id` / `doc_id`).
            tasks_fts_cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks_fts)").fetchall()}
            if "task_id" not in tasks_fts_cols:
                conn.executescript(
                    """
                    DROP TRIGGER IF EXISTS tasks_ai;
                    DROP TRIGGER IF EXISTS tasks_ad;
                    DROP TRIGGER IF EXISTS tasks_au;
                    DROP TABLE IF EXISTS tasks_fts;
                    CREATE VIRTUAL TABLE tasks_fts USING fts5(
                        task_id UNINDEXED, command, summary, final_output
                    );
                    CREATE TRIGGER tasks_ai AFTER INSERT ON tasks BEGIN
                        INSERT INTO tasks_fts(task_id, command, summary, final_output)
                        VALUES (new.id, new.command, new.summary, new.final_output);
                    END;
                    CREATE TRIGGER tasks_ad AFTER DELETE ON tasks BEGIN
                        DELETE FROM tasks_fts WHERE task_id = old.id;
                    END;
                    CREATE TRIGGER tasks_au AFTER UPDATE ON tasks BEGIN
                        DELETE FROM tasks_fts WHERE task_id = old.id;
                        INSERT INTO tasks_fts(task_id, command, summary, final_output)
                        VALUES (new.id, new.command, new.summary, new.final_output);
                    END;
                    """
                )
                conn.execute(
                    "INSERT INTO tasks_fts(task_id, command, summary, final_output) "
                    "SELECT id, command, summary, final_output FROM tasks"
                )
            else:
                try:
                    conn.execute("INSERT INTO tasks_fts(tasks_fts) VALUES ('integrity-check')")
                except sqlite3.DatabaseError:
                    conn.execute("DELETE FROM tasks_fts")
                    conn.execute(
                        "INSERT INTO tasks_fts(task_id, command, summary, final_output) "
                        "SELECT id, command, summary, final_output FROM tasks"
                    )

            vault_fts_cols = {r["name"] for r in conn.execute("PRAGMA table_info(vault_docs_fts)").fetchall()}
            if "doc_id" not in vault_fts_cols:
                conn.executescript(
                    """
                    DROP TRIGGER IF EXISTS vault_docs_ai;
                    DROP TRIGGER IF EXISTS vault_docs_ad;
                    DROP TRIGGER IF EXISTS vault_docs_au;
                    DROP TABLE IF EXISTS vault_docs_fts;
                    CREATE VIRTUAL TABLE vault_docs_fts USING fts5(
                        doc_id UNINDEXED, file_name, content
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO vault_docs_fts(doc_id, file_name, content) "
                    "SELECT id, file_name, content FROM vault_docs"
                )
            else:
                try:
                    conn.execute("INSERT INTO vault_docs_fts(vault_docs_fts) VALUES ('integrity-check')")
                except sqlite3.DatabaseError:
                    conn.execute("DELETE FROM vault_docs_fts")
                    conn.execute(
                        "INSERT INTO vault_docs_fts(doc_id, file_name, content) "
                        "SELECT id, file_name, content FROM vault_docs"
                    )

            conn.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS vault_docs_ai AFTER INSERT ON vault_docs BEGIN
                    INSERT INTO vault_docs_fts(doc_id, file_name, content) VALUES (new.id, new.file_name, new.content);
                END;
                CREATE TRIGGER IF NOT EXISTS vault_docs_ad AFTER DELETE ON vault_docs BEGIN
                    DELETE FROM vault_docs_fts WHERE doc_id = old.id;
                END;
                CREATE TRIGGER IF NOT EXISTS vault_docs_au AFTER UPDATE ON vault_docs BEGIN
                    DELETE FROM vault_docs_fts WHERE doc_id = old.id;
                    INSERT INTO vault_docs_fts(doc_id, file_name, content) VALUES (new.id, new.file_name, new.content);
                END;
                """
            )

            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_task_role ON messages(task_id, role)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_conv ON tasks(conversation_id, created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_task_steps_task_step ON task_steps(task_id, step_num)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_artifacts_conv ON artifacts(conversation_id, created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_queued_tasks_status_created ON queued_tasks(status, created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_undo_journal_created ON undo_journal(created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_conversations_proj_arch_act ON conversations(project_id, archived, last_activity_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_vault_docs_folder ON vault_docs(folder_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_todo_items_proj_comp_due ON todo_items(project_id, completed, due_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bookmarks_project ON bookmarks(project_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lessons_domain ON lessons(domain, confidence, last_used_at)")

            self._repair_malformed_history(conn)
            self._reconcile_missing_task_messages(conn)

            # Sanitize stale legacy llava preference if present
            row_vm = conn.execute("SELECT value FROM preferences WHERE key = 'vision_model'").fetchone()
            if row_vm and ("llava" in str(row_vm["value"]).lower()):
                conn.execute(
                    "UPDATE preferences SET value = ?, updated_at = ? WHERE key = 'vision_model'",
                    (json.dumps(DEFAULT_VISION_MODEL), time.time()),
                )

            # Migrate orphan 'default' messages without conversation_id into a preserved conversation
            orphans = conn.execute(
                "SELECT id, content, created_at FROM messages WHERE conversation_id = '' ORDER BY id ASC"
            ).fetchall()
            if orphans:
                cid = f"conv-{uuid.uuid4().hex[:8]}"
                first_ts = float(orphans[0]["created_at"])
                last_ts = float(orphans[-1]["created_at"])
                title = derive_conversation_title(orphans[0]["content"])
                conn.execute(
                    "INSERT OR IGNORE INTO conversations(id, title, status, created_at, updated_at, last_activity_at) VALUES (?, ?, 'IDLE', ?, ?, ?)",
                    (cid, title, first_ts, last_ts, last_ts),
                )
                conn.execute("UPDATE messages SET conversation_id = ? WHERE conversation_id = ''", (cid,))

            # Seed starter workflows if empty
            cnt = conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0]
            if cnt == 0:
                now = time.time()
                starters = [
                    ("wf-pptx", "Create Presentation", "Generate & verify an 8-slide PowerPoint presentation", "Create a professional 8-slide PowerPoint presentation about ", 0, now),
                    ("wf-docx", "Formatted Study Notes", "Generate verified Word notes with headings & tables", "Create a formatted Word document with detailed study notes on ", 0, now),
                    ("wf-xlsx", "Budget / Tracker Sheet", "Generate an Excel workbook with formulas and chart", "Create an Excel expense tracker spreadsheet with formulas and a chart for ", 0, now),
                    ("wf-code", "Build & Test Program", "Write, compile, and run tests for a C or Python program", "Create a C program, compile it, and run representative test cases for ", 0, now),
                    ("wf-org", "Organize Downloads", "Inspect folder, preview safe organization plan, and apply", "Organize my Downloads folder cleanly by file type with a preview first", 0, now),
                ]
                conn.executemany(
                    "INSERT INTO workflows(id, name, description, command_template, usage_count, created_at) VALUES (?,?,?,?,?,?)",
                    starters,
                )

    def _migrate_legacy_files(self) -> None:
        """One-time migration from legacy JSON preferences/history into SQLite."""
        with self._lock:
            migrated = self.get_pref("_legacy_migrated", False)
            if not migrated:
                if PREFERENCES_FILE.exists():
                    try:
                        raw = json.loads(PREFERENCES_FILE.read_text(encoding="utf-8"))
                        for k, v in raw.items():
                            if k == "remote_token" and v:
                                self.set_secret("remote_token", str(v))
                            elif k in ("model", "vision_model") and str(v) in ("llava", "llava:latest"):
                                continue
                            else:
                                self.set_pref(k, v)
                    except Exception:
                        pass
                if LEGACY_HISTORY_FILE.exists():
                    try:
                        hist = json.loads(LEGACY_HISTORY_FILE.read_text(encoding="utf-8"))
                        if isinstance(hist, list):
                            for item in hist[-100:]:
                                cmd = item.get("command", "")
                                res = item.get("result", "")
                                if cmd:
                                    self.save_task_record(
                                        task_id=f"legacy-{uuid.uuid4().hex[:8]}",
                                        command=cmd,
                                        status="COMPLETED" if item.get("status") == "success" else "FAILED",
                                        summary=res[:400],
                                        final_output=res,
                                        created_at=time.time(),
                                        completed_at=time.time(),
                                    )
                    except Exception:
                        pass
                self.set_pref("_legacy_migrated", True)

    # ── Startup Reconciliation ────────────────────────────────────────────────

    def reconcile_interrupted_tasks(self) -> int:
        """Mark any tasks still marked active from a previous run as INTERRUPTED."""
        now = time.time()
        placeholders = ",".join("?" for _ in _ACTIVE_DB_STATES)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                f"""
                UPDATE tasks
                SET status = 'INTERRUPTED',
                    current_operation = 'Interrupted by restart',
                    error = CASE WHEN error = '' THEN 'Task interrupted when ARIA closed before completion.' ELSE error END,
                    completed_at = COALESCE(completed_at, ?)
                WHERE status IN ({placeholders})
                """,
                (now, *_ACTIVE_DB_STATES),
            )
            conn.execute(
                f"""
                UPDATE conversations
                SET status = 'INTERRUPTED', active_task_id = '', updated_at = ?
                WHERE status IN ({placeholders}) OR active_task_id != ''
                """,
                (now, *_ACTIVE_DB_STATES),
            )
            conn.execute(
                """
                UPDATE queued_tasks
                SET status = 'interrupted',
                    error = CASE WHEN error = '' THEN 'Task interrupted when ARIA closed before completion.' ELSE error END,
                    completed_at = COALESCE(completed_at, ?)
                WHERE status = 'running'
                """,
                (now,),
            )
            return int(cur.rowcount)

    # ── Preferences & Secrets ─────────────────────────────────────────────────

    def get_all_prefs(self) -> dict[str, Any]:
        prefs = dict(DEFAULT_PREFERENCES)
        with self._lock, self._connect() as conn:
            for row in conn.execute("SELECT key, value FROM preferences"):
                try:
                    prefs[row["key"]] = json.loads(row["value"])
                except Exception:
                    prefs[row["key"]] = row["value"]
        prefs.pop("_legacy_migrated", None)
        return prefs

    def get_pref(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM preferences WHERE key = ?", (key,)).fetchone()
            if row is None:
                return DEFAULT_PREFERENCES.get(key, default)
            try:
                return json.loads(row["value"])
            except Exception:
                return row["value"]

    def set_pref(self, key: str, value: Any) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO preferences(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, json.dumps(value), now),
            )

    def update_prefs(self, updates: dict[str, Any]) -> dict[str, Any]:
        for k, v in updates.items():
            if k == "remote_token":
                self.set_secret("remote_token", str(v))
            else:
                self.set_pref(k, v)
        return self.get_all_prefs()

    def set_secret(self, key: str, plaintext: str) -> None:
        enc = dpapi_protect(plaintext)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO secrets(key, ciphertext, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET ciphertext = excluded.ciphertext, updated_at = excluded.updated_at",
                (key, enc, time.time()),
            )
        try:
            from safety.secrets import register_runtime_secret
            register_runtime_secret(plaintext)
        except Exception:
            pass

    def get_secret(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT ciphertext FROM secrets WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            val = dpapi_unprotect(row["ciphertext"]) or default
            if val:
                try:
                    from safety.secrets import register_runtime_secret
                    register_runtime_secret(val)
                except Exception:
                    pass
            return val

    def get_or_create_secret(self, key: str, generator_fn: Any) -> str:
        """Atomically fetch or mint-and-persist a DPAPI-protected secret across restarts."""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT ciphertext FROM secrets WHERE key = ?", (key,)).fetchone()
            if row:
                existing = dpapi_unprotect(row["ciphertext"])
                if existing:
                    try:
                        from safety.secrets import register_runtime_secret
                        register_runtime_secret(existing)
                    except Exception:
                        pass
                    return existing
            plaintext = str(generator_fn() or "")
            if not plaintext:
                return ""
            enc = dpapi_protect(plaintext)
            conn.execute(
                "INSERT INTO secrets(key, ciphertext, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET ciphertext = excluded.ciphertext, updated_at = excluded.updated_at",
                (key, enc, time.time()),
            )
        try:
            from safety.secrets import register_runtime_secret
            register_runtime_secret(plaintext)
        except Exception:
            pass
        return plaintext

    def delete_secret(self, key: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT ciphertext FROM secrets WHERE key = ?", (key,)).fetchone()
            old = dpapi_unprotect(row["ciphertext"]) if row else ""
            cur = conn.execute("DELETE FROM secrets WHERE key = ?", (key,))
        if old:
            try:
                from safety.secrets import unregister_runtime_secret
                unregister_runtime_secret(old)
            except Exception:
                pass
        return cur.rowcount > 0

    def get_all_secret_values(self) -> list[str]:
        """Decrypt all stored secret values (including MCP env secrets) strictly for runtime redaction."""
        vals: list[str] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT ciphertext FROM secrets").fetchall()
            mcp_rows = conn.execute("SELECT env_json FROM mcp_servers").fetchall()
        for r in rows:
            try:
                dec = dpapi_unprotect(r["ciphertext"])
                if dec and len(dec.strip()) >= 6:
                    vals.append(dec.strip())
            except Exception:
                pass
        for mr in mcp_rows:
            try:
                raw_env = str(mr["env_json"] or "{}")
                if raw_env.startswith(("dpapi:", "b64:")):
                    raw_env = dpapi_unprotect(raw_env) or "{}"
                parsed_env = json.loads(raw_env)
                if isinstance(parsed_env, dict):
                    for ev in parsed_env.values():
                        sv = str(ev or "").strip()
                        if len(sv) >= 6:
                            vals.append(sv)
            except Exception:
                pass
        return vals

    def list_secret_keys(self) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key FROM secrets ORDER BY key").fetchall()
        return [str(r["key"]) for r in rows]

    # ── Conversations ─────────────────────────────────────────────────────────

    def create_conversation(
        self,
        title: str = "New Chat",
        conv_id: str | None = None,
        project_id: str = "",
        parent_conv_id: str = "",
        branch_point_msg_id: int = 0,
    ) -> dict[str, Any]:
        now = time.time()
        cid = conv_id or f"conv-{uuid.uuid4().hex[:8]}"
        clean_title = (title or "New Chat").strip()[:80] or "New Chat"
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO conversations(id, title, status, active_task_id, pending_clarification_json, project_id, parent_conv_id, branch_point_msg_id, created_at, updated_at, last_activity_at) "
                "VALUES (?, ?, 'IDLE', '', '{}', ?, ?, ?, ?, ?, ?)",
                (cid, clean_title, project_id, parent_conv_id, int(branch_point_msg_id or 0), now, now, now),
            )
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (cid,)).fetchone()
            return self._row_to_conv(row) if row else {
                "id": cid, "title": clean_title, "status": "IDLE",
                "active_task_id": "", "pending_clarification": {},
                "pinned": 0, "archived": 0, "project_id": project_id, "draft_text": "",
                "parent_conv_id": parent_conv_id, "branch_point_msg_id": branch_point_msg_id,
                "created_at": now, "updated_at": now, "last_activity_at": now,
            }

    @staticmethod
    def _row_to_conv(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        try:
            d["pending_clarification"] = json.loads(d.pop("pending_clarification_json", "{}") or "{}")
        except Exception:
            d["pending_clarification"] = {}
        d["pinned"] = bool(d.get("pinned", 0))
        d["archived"] = bool(d.get("archived", 0))
        d["project_id"] = str(d.get("project_id") or "")
        d["draft_text"] = str(d.get("draft_text") or "")
        d["parent_conv_id"] = str(d.get("parent_conv_id") or "")
        return d

    def update_conversation(
        self,
        conv_id: str,
        title: str | None = None,
        status: str | None = None,
        active_task_id: str | None = None,
        pending_clarification: dict | None = None,
        bump_activity: bool = True,
        manual_title: bool | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        project_id: str | None = None,
        draft_text: str | None = None,
    ) -> bool:
        if not conv_id:
            return False
        now = time.time()
        sets: list[str] = ["updated_at = ?"]
        vals: list[Any] = [now]
        if bump_activity:
            sets.append("last_activity_at = ?")
            vals.append(now)
        if title is not None:
            clean_t = title.strip()[:80] or "New Chat"
            if clean_t.lower() in ("assistant", "user", "system", "model"):
                clean_t = "New Chat"
            sets.append("title = ?")
            vals.append(clean_t)
        if manual_title is not None:
            sets.append("manual_title = ?")
            vals.append(1 if manual_title else 0)
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if active_task_id is not None:
            sets.append("active_task_id = ?")
            vals.append(active_task_id)
        if pending_clarification is not None:
            sets.append("pending_clarification_json = ?")
            vals.append(json.dumps(pending_clarification))
        if pinned is not None:
            sets.append("pinned = ?")
            vals.append(1 if pinned else 0)
        if archived is not None:
            sets.append("archived = ?")
            vals.append(1 if archived else 0)
        if project_id is not None:
            sets.append("project_id = ?")
            vals.append(str(project_id or ""))
        if draft_text is not None:
            sets.append("draft_text = ?")
            vals.append(str(draft_text or "")[:12000])
        vals.append(conv_id)
        with self._lock, self._connect() as conn:
            cur = conn.execute(f"UPDATE conversations SET {', '.join(sets)} WHERE id = ?", vals)
            return cur.rowcount > 0

    def list_conversations(
        self,
        query: str = "",
        limit: int = 80,
        include_archived: bool = False,
        project_id: str = "",
    ) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            sql = """
                SELECT c.*,
                    (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count,
                    (SELECT COUNT(*) FROM tasks t WHERE t.conversation_id = c.id) AS task_count,
                    (SELECT content FROM messages m WHERE m.conversation_id = c.id ORDER BY m.id DESC LIMIT 1) AS last_message,
                    (SELECT status FROM tasks t WHERE t.conversation_id = c.id ORDER BY t.created_at DESC LIMIT 1) AS latest_task_status,
                    (SELECT id FROM tasks t WHERE t.conversation_id = c.id ORDER BY t.created_at DESC LIMIT 1) AS latest_task_id,
                    (SELECT COUNT(*) FROM artifacts a WHERE a.conversation_id = c.id) AS artifact_count
                FROM conversations c
            """
            where: list[str] = []
            params: list[Any] = []
            if not include_archived:
                where.append("COALESCE(c.archived, 0) = 0")
            if project_id:
                where.append("COALESCE(c.project_id, '') = ?")
                params.append(project_id)
            if query.strip():
                where.append("(c.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.content LIKE ? ESCAPE '\\'))")
                like = f"%{_escape_like(query.strip())}%"
                params.extend([like, like])
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY (CASE WHEN c.active_task_id != '' THEN 0 ELSE 1 END), COALESCE(c.pinned, 0) DESC, c.last_activity_at DESC LIMIT ?"
            params.append(_clamp_limit(limit, default=80, maximum=500))
            rows = conn.execute(sql, params).fetchall()
            out = []
            for r in rows:
                d = self._row_to_conv(r)
                d["is_running"] = bool(d.get("active_task_id")) or d.get("status") in _ACTIVE_DB_STATES
                d["has_draft"] = bool(str(d.get("draft_text") or "").strip())
                d["is_empty_reusable"] = (
                    int(d.get("message_count") or 0) == 0
                    and int(d.get("task_count") or 0) == 0
                    and not d["is_running"]
                    and not d["has_draft"]
                    and not d.get("pinned")
                    and not d.get("archived")
                    and not bool(d.get("manual_title"))
                    and str(d.get("title") or "").strip().lower() in ("", "new chat")
                )
                out.append(d)
            return out

    def find_reusable_empty_conversation(self, project_id: str = "") -> dict[str, Any] | None:
        """Return the most recent unused, draftless 'New Chat' conversation for reuse."""
        pid = str(project_id or "").strip()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT c.*
                FROM conversations c
                WHERE COALESCE(c.archived, 0) = 0
                  AND COALESCE(c.pinned, 0) = 0
                  AND COALESCE(c.manual_title, 0) = 0
                  AND COALESCE(c.project_id, '') = ?
                  AND COALESCE(c.active_task_id, '') = ''
                  AND COALESCE(TRIM(c.draft_text), '') = ''
                  AND LOWER(TRIM(COALESCE(c.title, ''))) IN ('', 'new chat')
                  AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id)
                  AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.conversation_id = c.id)
                ORDER BY c.last_activity_at DESC
                LIMIT 1
                """,
                (pid,),
            ).fetchone()
            return self._row_to_conv(row) if row else None

    def cleanup_empty_conversations(self, keep_conv_id: str = "", keep_one: bool = True) -> dict[str, Any]:
        """Remove redundant empty, unpinned, unarchived, draftless 'New Chat' conversations safely."""
        keep_id = str(keep_conv_id or "").strip()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.last_activity_at
                FROM conversations c
                WHERE COALESCE(c.archived, 0) = 0
                  AND COALESCE(c.pinned, 0) = 0
                  AND COALESCE(c.manual_title, 0) = 0
                  AND COALESCE(c.active_task_id, '') = ''
                  AND COALESCE(TRIM(c.draft_text), '') = ''
                  AND LOWER(TRIM(COALESCE(c.title, ''))) IN ('', 'new chat')
                  AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id)
                  AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.conversation_id = c.id)
                ORDER BY c.last_activity_at DESC
                """
            ).fetchall()
            empty_ids = [str(r["id"]) for r in rows]
            if not empty_ids:
                return {"removed_count": 0, "removed_ids": [], "kept_id": ""}
            kept_id = ""
            if keep_id and keep_id in empty_ids:
                kept_id = keep_id
            elif keep_one:
                kept_id = empty_ids[0]
            remove_ids = [cid for cid in empty_ids if cid != kept_id]
            if remove_ids:
                placeholders = ",".join("?" for _ in remove_ids)
                conn.execute(f"DELETE FROM conversations WHERE id IN ({placeholders})", remove_ids)
            return {"removed_count": len(remove_ids), "removed_ids": remove_ids, "kept_id": kept_id}

    def branch_conversation(self, source_conv_id: str, before_message_id: int) -> dict[str, Any] | None:
        """Create a non-destructive branched conversation preserving original history intact."""
        src = self.get_conversation(source_conv_id)
        if not src:
            return None
        base_title = str(src.get("title") or "Branch").strip()
        branch_title = f"{base_title[:68]} (Branch)" if "(Branch)" not in base_title else base_title[:80]
        branched = self.create_conversation(
            title=branch_title,
            project_id=str(src.get("project_id") or ""),
            parent_conv_id=source_conv_id,
            branch_point_msg_id=int(before_message_id),
        )
        prior_msgs = [m for m in (src.get("messages") or []) if int(m["id"]) < int(before_message_id)]
        with self._lock, self._connect() as conn:
            for m in prior_msgs:
                conn.execute(
                    "INSERT INTO messages(session_id, conversation_id, task_id, role, content, attachments_json, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "default",
                        branched["id"],
                        str(m.get("task_id") or ""),
                        str(m.get("role") or "user"),
                        str(m.get("content") or ""),
                        json.dumps(m.get("attachments") or []),
                        json.dumps(m.get("metadata") or {}),
                        float(m.get("created_at") or time.time()),
                    ),
                )
        return self.get_conversation(branched["id"])

    def get_conversation(self, conv_id: str) -> dict[str, Any] | None:
        if not conv_id:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
            if not row:
                return None
            conv = self._row_to_conv(row)
            conv["messages"] = self.get_conversation_messages(conv_id, limit=200)
            t_rows = conn.execute(
                "SELECT * FROM tasks WHERE conversation_id = ? ORDER BY created_at DESC LIMIT 30",
                (conv_id,),
            ).fetchall()
            tasks = []
            for tr in t_rows:
                td = dict(tr)
                for jf, key_out in (("plan_json", "plan"), ("verification_json", "verification"), ("timings_json", "timings")):
                    try:
                        td[key_out] = json.loads(td.pop(jf, "{}") or "{}")
                    except Exception:
                        td[key_out] = [] if key_out == "plan" else {}
                td["steps"] = [dict(sr) for sr in conn.execute("SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_num ASC", (td["id"],)).fetchall()]
                tasks.append(td)
            conv["tasks"] = tasks
            conv["artifacts"] = self.list_artifacts(conversation_id=conv_id, limit=50)
            return conv

    def delete_conversation(self, conv_id: str) -> bool:
        if not conv_id:
            return False
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM tasks WHERE conversation_id = ?", (conv_id,))
            conn.execute("UPDATE artifacts SET conversation_id = '' WHERE conversation_id = ?", (conv_id,))
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            return cur.rowcount > 0

    # ── Conversation Messages ─────────────────────────────────────────────────

    def add_message(
        self,
        role: str,
        content: str,
        session_id: str = "default",
        attachments: list | None = None,
        conversation_id: str = "",
        task_id: str = "",
        metadata: dict | None = None,
    ) -> int:
        norm_role = str(role or "").strip().lower()
        if norm_role not in ("user", "assistant", "system"):
            raise ValueError(f"Invalid conversation message role: {role!r}")

        text = str(content or "")
        if norm_role == "assistant":
            from core.content_validator import sanitize_model_output
            text = sanitize_model_output(text)
            has_comp = bool((metadata or {}).get("components") or (metadata or {}).get("artifacts"))
            if not text:
                if has_comp:
                    text = "Generated the requested output below."
                else:
                    raise ValueError("Refusing to persist empty or bare role-marker assistant message.")

        now = time.time()
        with self._lock, self._connect() as conn:
            if conversation_id:
                conn.execute(
                    "INSERT OR IGNORE INTO conversations(id, title, status, created_at, updated_at, last_activity_at) VALUES (?, 'New Chat', 'IDLE', ?, ?, ?)",
                    (conversation_id, now, now, now),
                )
                conn.execute(
                    "UPDATE conversations SET updated_at = ?, last_activity_at = ? WHERE id = ?",
                    (now, now, conversation_id),
                )
            cur = conn.execute(
                "INSERT INTO messages(session_id, conversation_id, task_id, role, content, attachments_json, metadata_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    conversation_id,
                    task_id,
                    norm_role,
                    text,
                    json.dumps(attachments or []),
                    json.dumps(metadata or {}),
                    now,
                ),
            )
            return int(cur.lastrowid)

    def get_conversation_messages(self, conversation_id: str, limit: int = 100) -> list[dict]:
        eff_limit = _clamp_limit(limit, default=100, maximum=500)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, conversation_id, task_id, role, content, attachments_json, metadata_json, created_at "
                "FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
                (conversation_id, eff_limit),
            ).fetchall()
            out = []
            for r in reversed(rows):
                try:
                    meta = json.loads(r["metadata_json"] or "{}")
                except Exception:
                    meta = {}
                try:
                    raw_atts = json.loads(r["attachments_json"] or "[]")
                except Exception:
                    raw_atts = []
                atts: list[dict[str, Any]] = []
                for a in (raw_atts if isinstance(raw_atts, list) else []):
                    if not isinstance(a, dict):
                        continue
                    ap = str(a.get("path") or "").strip()
                    item_a = dict(a)
                    item_a["exists"] = bool(ap and Path(ap).is_file())
                    atts.append(item_a)
                out.append({
                    "id": r["id"],
                    "conversation_id": r["conversation_id"],
                    "task_id": r["task_id"],
                    "role": r["role"],
                    "content": r["content"],
                    "attachments": atts,
                    "metadata": meta,
                    "created_at": r["created_at"],
                })
            return out

    def get_referenced_attachment_paths(self) -> set[str]:
        """Return resolved paths of all attachments still referenced by saved conversations/messages."""
        refs: set[str] = set()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT attachments_json FROM messages WHERE attachments_json IS NOT NULL AND attachments_json != '[]' AND attachments_json != ''"
            ).fetchall()
            for r in rows:
                try:
                    atts = json.loads(r["attachments_json"] or "[]")
                except Exception:
                    continue
                if isinstance(atts, list):
                    for a in atts:
                        if isinstance(a, dict) and a.get("path"):
                            try:
                                refs.add(str(Path(str(a["path"])).resolve()).lower())
                            except Exception:
                                refs.add(str(a["path"]).lower())
            c_rows = conn.execute(
                "SELECT pending_clarification_json FROM conversations WHERE pending_clarification_json IS NOT NULL AND pending_clarification_json != '{}'"
            ).fetchall()
            for cr in c_rows:
                try:
                    pc = json.loads(cr["pending_clarification_json"] or "{}")
                except Exception:
                    continue
                if isinstance(pc, dict):
                    for a in (pc.get("attachments") or []):
                        if isinstance(a, dict) and a.get("path"):
                            try:
                                refs.add(str(Path(str(a["path"])).resolve()).lower())
                            except Exception:
                                refs.add(str(a["path"]).lower())
        return refs

    def get_recent_messages(self, limit: int = 12, session_id: str = "default", conversation_id: str = "") -> list[dict]:
        eff_limit = _clamp_limit(limit, default=12, maximum=500)
        if conversation_id:
            return self.get_conversation_messages(conversation_id, limit=eff_limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, conversation_id, task_id, role, content, attachments_json, metadata_json, created_at FROM messages "
                "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, eff_limit),
            ).fetchall()
            out = []
            for r in reversed(rows):
                try:
                    meta = json.loads(r["metadata_json"] or "{}")
                except Exception:
                    meta = {}
                try:
                    atts = json.loads(r["attachments_json"] or "[]")
                except Exception:
                    atts = []
                out.append({
                    "id": r["id"],
                    "conversation_id": r["conversation_id"],
                    "task_id": r["task_id"],
                    "role": r["role"],
                    "content": r["content"],
                    "attachments": atts,
                    "metadata": meta,
                    "created_at": r["created_at"],
                })
            return out

    def clear_messages(self, session_id: str = "default", conversation_id: str = "") -> None:
        with self._lock, self._connect() as conn:
            if conversation_id:
                conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
            else:
                conn.execute("DELETE FROM messages WHERE session_id = ? AND conversation_id = ''", (session_id,))

    # ── Tasks & Steps ─────────────────────────────────────────────────────────

    def save_task_record(
        self,
        task_id: str,
        command: str,
        status: str,
        profile: str = "balanced",
        model: str = "",
        plan: list | None = None,
        summary: str = "",
        final_output: str = "",
        error: str = "",
        duration_ms: int = 0,
        created_at: float | None = None,
        completed_at: float | None = None,
        conversation_id: str = "",
        current_operation: str = "",
        verification: dict | None = None,
        timings: dict | None = None,
    ) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks(id, conversation_id, command, status, current_operation, profile, model, plan_json, summary, final_output, error, verification_json, timings_json, duration_ms, created_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    conversation_id = CASE WHEN excluded.conversation_id != '' THEN excluded.conversation_id ELSE tasks.conversation_id END,
                    command = CASE WHEN excluded.command != '' THEN excluded.command ELSE tasks.command END,
                    status = excluded.status,
                    current_operation = CASE WHEN excluded.current_operation != '' THEN excluded.current_operation ELSE tasks.current_operation END,
                    profile = CASE WHEN excluded.profile != '' THEN excluded.profile ELSE tasks.profile END,
                    model = CASE WHEN excluded.model != '' THEN excluded.model ELSE tasks.model END,
                    plan_json = CASE WHEN excluded.plan_json != '[]' THEN excluded.plan_json ELSE tasks.plan_json END,
                    summary = CASE WHEN excluded.summary != '' THEN excluded.summary ELSE tasks.summary END,
                    final_output = CASE WHEN excluded.final_output != '' THEN excluded.final_output ELSE tasks.final_output END,
                    error = CASE WHEN excluded.error != '' THEN excluded.error ELSE tasks.error END,
                    verification_json = CASE WHEN excluded.verification_json != '{}' THEN excluded.verification_json ELSE tasks.verification_json END,
                    timings_json = CASE WHEN excluded.timings_json != '{}' THEN excluded.timings_json ELSE tasks.timings_json END,
                    duration_ms = CASE WHEN excluded.duration_ms > 0 THEN excluded.duration_ms ELSE tasks.duration_ms END,
                    completed_at = COALESCE(excluded.completed_at, tasks.completed_at)
                """,
                (
                    task_id,
                    conversation_id,
                    command,
                    status,
                    current_operation,
                    profile,
                    model,
                    json.dumps(plan or []),
                    summary,
                    final_output,
                    error,
                    json.dumps(verification or {}),
                    json.dumps(timings or {}),
                    duration_ms,
                    created_at or now,
                    completed_at,
                ),
            )

    def save_task_step(
        self,
        task_id: str,
        step_num: int,
        tool_name: str,
        params: dict,
        success: bool,
        output: str = "",
        error: str = "",
        duration_ms: int = 0,
        verification: dict | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO tasks(id, command, status, created_at) VALUES (?, '', 'EXECUTING', ?)",
                (task_id, time.time()),
            )
            conn.execute(
                """
                INSERT INTO task_steps(task_id, step_num, tool_name, params_json, success, output, error, duration_ms, verification_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    step_num,
                    tool_name,
                    redact_sensitive(json.dumps(params, default=str))[:4000],
                    1 if success else 0,
                    redact_sensitive(str(output or ""))[:4000],
                    redact_sensitive(str(error or ""))[:2000],
                    duration_ms,
                    redact_sensitive(json.dumps(verification or {}, default=str)),
                ),
            )

    def get_task_record(self, task_id: str) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            td = dict(row)
            for jf, key_out in (("plan_json", "plan"), ("verification_json", "verification"), ("timings_json", "timings"), ("task_graph_json", "task_graph")):
                try:
                    td[key_out] = json.loads(td.pop(jf, "{}") or "{}")
                except Exception:
                    td[key_out] = [] if key_out == "plan" else {}
            td["steps"] = [dict(r) for r in conn.execute("SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_num ASC", (task_id,)).fetchall()]
            td["artifacts"] = [dict(r) for r in conn.execute("SELECT * FROM artifacts WHERE task_id = ? ORDER BY created_at DESC", (task_id,)).fetchall()]
            return td

    def get_recent_tasks(self, limit: int = 40) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, conversation_id, command, status, current_operation, profile, model, summary, final_output, error, duration_ms, created_at, completed_at "
                "FROM tasks WHERE TRIM(command) != '' ORDER BY created_at DESC LIMIT ?",
                (_clamp_limit(limit, default=40, maximum=500),),
            ).fetchall()
            return [dict(r) for r in rows]

    # ── Artifacts ─────────────────────────────────────────────────────────────

    def register_artifact(
        self,
        file_path: str | Path,
        artifact_type: str,
        task_id: str = "",
        verified: bool = False,
        verification_summary: str = "",
        conversation_id: str = "",
    ) -> dict:
        p = Path(file_path).resolve()
        size = p.stat().st_size if p.exists() else 0
        art_id = uuid.uuid5(uuid.NAMESPACE_URL, str(p).lower()).hex[:12]
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO artifacts(id, task_id, conversation_id, name, file_path, artifact_type, size_bytes, verified, verification_summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    task_id = excluded.task_id,
                    conversation_id = CASE WHEN excluded.conversation_id != '' THEN excluded.conversation_id ELSE artifacts.conversation_id END,
                    size_bytes = excluded.size_bytes,
                    verified = excluded.verified,
                    verification_summary = excluded.verification_summary,
                    created_at = excluded.created_at
                """,
                (art_id, task_id, conversation_id, p.name, str(p), artifact_type, size, 1 if verified else 0, verification_summary, now),
            )
        return {
            "id": art_id,
            "task_id": task_id,
            "conversation_id": conversation_id,
            "name": p.name,
            "file_path": str(p),
            "artifact_type": artifact_type,
            "size_bytes": size,
            "verified": verified,
            "verification_summary": verification_summary,
            "created_at": now,
        }

    def list_artifacts(self, query: str = "", limit: int = 100, conversation_id: str = "", project_id: str = "") -> list[dict]:
        with self._lock, self._connect() as conn:
            where = []
            params: list[Any] = []
            if conversation_id:
                where.append("conversation_id = ?")
                params.append(conversation_id)
            if project_id:
                where.append("COALESCE(project_id, '') = ?")
                params.append(project_id)
            if query.strip():
                like = f"%{_escape_like(query.strip())}%"
                where.append("(name LIKE ? ESCAPE '\\' OR file_path LIKE ? ESCAPE '\\')")
                params.extend([like, like])
            sql = "SELECT * FROM artifacts"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY COALESCE(bookmarked, 0) DESC, created_at DESC LIMIT ?"
            params.append(_clamp_limit(limit, default=100, maximum=500))
            rows = conn.execute(sql, params).fetchall()
            items = []
            for r in rows:
                d = dict(r)
                d["exists"] = Path(d["file_path"]).exists()
                d["bookmarked"] = bool(d.get("bookmarked", 0))
                d["project_id"] = str(d.get("project_id") or "")
                items.append(d)
            return items

    def get_artifact_by_id(self, art_id: str) -> dict | None:
        if not art_id:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM artifacts WHERE id = ? LIMIT 1", (str(art_id),)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["exists"] = Path(d["file_path"]).exists()
            d["bookmarked"] = bool(d.get("bookmarked", 0))
            d["project_id"] = str(d.get("project_id") or "")
            return d

    def update_artifact_meta(self, artifact_id: str, project_id: str | None = None, bookmarked: bool | None = None) -> dict | None:
        sets: list[str] = []
        vals: list[Any] = []
        if project_id is not None:
            sets.append("project_id = ?")
            vals.append(str(project_id or ""))
        if bookmarked is not None:
            sets.append("bookmarked = ?")
            vals.append(1 if bookmarked else 0)
        if not sets:
            return None
        vals.append(artifact_id)
        with self._lock, self._connect() as conn:
            cur = conn.execute(f"UPDATE artifacts SET {', '.join(sets)} WHERE id = ?", vals)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
            return dict(row) if row else None

    def delete_artifact_record(self, artifact_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM artifacts WHERE id = ?", (artifact_id,))
            return cur.rowcount > 0

    def rename_artifact_record(self, artifact_id: str, new_name: str, new_path: str) -> dict | None:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE artifacts SET name = ?, file_path = ? WHERE id = ?",
                (new_name, new_path, artifact_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
            return dict(row) if row else None

    def update_message_metadata(self, message_id: int, patch: dict[str, Any]) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT metadata_json FROM messages WHERE id = ?", (message_id,)).fetchone()
            if not row:
                return False
            try:
                cur_meta = json.loads(row["metadata_json"] or "{}")
            except Exception:
                cur_meta = {}
            cur_meta.update(patch or {})
            cur = conn.execute(
                "UPDATE messages SET metadata_json = ? WHERE id = ?",
                (json.dumps(cur_meta), message_id),
            )
            return cur.rowcount > 0

    def prune_missing_artifacts(self) -> int:
        removed = 0
        with self._lock, self._connect() as conn:
            for r in conn.execute("SELECT id, file_path FROM artifacts").fetchall():
                if not Path(r["file_path"]).exists():
                    conn.execute("DELETE FROM artifacts WHERE id = ?", (r["id"],))
                    removed += 1
        return removed

    # ── Personal Memory + FTS5 Retrieval ──────────────────────────────────────

    def add_memory(self, key: str, content: str, category: str = "fact", source: str = "user") -> int:
        now = time.time()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO memories(category, key, content, source, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (category.strip() or "fact", key.strip(), content.strip(), source, now, now),
            )
            return int(cur.lastrowid)

    def update_memory(self, memory_id: int, key: str, content: str, category: str = "fact") -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE memories SET category = ?, key = ?, content = ?, updated_at = ? WHERE id = ?",
                (category, key, content, time.time(), memory_id),
            )
            return cur.rowcount > 0

    def delete_memory(self, memory_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    def list_memories(self, limit: int = 200) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM memories ORDER BY updated_at DESC LIMIT ?", (_clamp_limit(limit, default=200, maximum=500),)).fetchall()
            return [dict(r) for r in rows]

    _SEARCH_STOPWORDS = frozenset({
        "a", "an", "and", "any", "are", "about", "above", "after", "all", "also", "am", "as", "at",
        "be", "been", "being", "below", "between", "both", "but", "by", "can", "could", "did", "do",
        "does", "doing", "down", "during", "each", "easy", "easiest", "few", "for", "from", "further",
        "had", "has", "have", "having", "he", "her", "here", "hers", "him", "his", "how", "into", "is",
        "it", "its", "just", "me", "more", "most", "much", "my", "need", "no", "nor", "not", "now",
        "of", "off", "on", "once", "only", "or", "other", "our", "out", "over", "own", "please", "pls",
        "plz", "same", "she", "should", "simple", "so", "some", "such", "than", "that", "the", "their",
        "them", "then", "there", "these", "they", "this", "those", "through", "to", "too", "under",
        "until", "up", "very", "want", "was", "way", "possible", "we", "were", "what", "when", "where",
        "which", "while", "who", "whom", "whose", "why", "will", "with", "would", "you", "your",
    })

    def search_relevant_context(self, query: str, limit: int = 5) -> list[dict]:
        """Relevance-scored FTS5 memory retrieval with stopword removal and minimum relevance threshold."""
        raw_tokens = [
            t.lower()
            for t in "".join(c if c.isalnum() else " " for c in (query or "")).split()
            if len(t) >= 3
        ]
        dedup_tokens: list[str] = []
        seen_tok: set[str] = set()
        for t in raw_tokens:
            if t not in self._SEARCH_STOPWORDS and t not in seen_tok:
                seen_tok.add(t)
                dedup_tokens.append(t)
        if not dedup_tokens:
            return []

        fts_query = " OR ".join(f'"{t}"' for t in dedup_tokens[:10])
        candidates: list[dict] = []
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT m.id, m.category, m.key, m.content, bm25(memories_fts) AS rank_score "
                    "FROM memories_fts f "
                    "JOIN memories m ON m.id = f.rowid "
                    "WHERE memories_fts MATCH ? ORDER BY rank_score LIMIT ?",
                    (fts_query, max(limit * 4, 16)),
                ).fetchall()
                candidates.extend(dict(r) for r in rows)
            except Exception:
                pass
            finally:
                conn.close()

        scored: list[tuple[tuple[int, int, float, int, float], dict]] = []
        tok_set = set(dedup_tokens)
        for row in candidates:
            hay_key = str(row.get("key") or "").lower()
            hay_all = f"{row.get('category', '')} {hay_key} {row.get('content', '')}".lower()
            hay_words = set("".join(c if c.isalnum() else " " for c in hay_all).split())
            matched = tok_set & hay_words
            key_words = set("".join(c if c.isalnum() else " " for c in hay_key).split())
            key_hits = len(tok_set & key_words)
            matched_count = len(matched)
            overlap = matched_count / max(1, len(tok_set))

            if matched_count == 0:
                continue
            if len(tok_set) >= 4 and matched_count < 2 and key_hits == 0:
                continue
            if overlap < 0.25 and matched_count < 2 and key_hits == 0:
                continue

            pref_bonus = 1 if str(row.get("category") or "").lower() == "preference" else 0
            bm25_val = float(row.get("rank_score") or 0.0)
            row.pop("rank_score", None)
            sort_key = (matched_count, key_hits, round(overlap, 4), pref_bonus, -bm25_val)
            scored.append((sort_key, row))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [item[1] for item in scored[:limit]]

    def get_context_bundle(
        self,
        current_command: str,
        conversation_id: str = "",
        exclude_message_id: int | None = None,
        max_history_turns: int = 8,
        max_history_chars: int = 3600,
    ) -> dict[str, Any]:
        """
        Build a structured, separated, conversation-scoped context bundle:
        - `memories`: relevant saved memories/preferences (reference-only)
        - `history_messages`: chronological clean user/assistant turns excluding failed/cancelled/crashed turns
        - `referenced_artifacts`: latest generated visuals/files from valid turns in this conversation
        - `last_valid_topic`: clean topic label from the newest valid exchange
        """
        cmd = (current_command or "").strip()
        is_troubleshooting = bool(
            re.search(
                r"\b(?:retry|try\s+again|why\s+did\s+(?:that|it|the\s+task|that\s+previous\s+task)\s+fail|"
                r"what\s+went\s+wrong|fix\s+(?:the\s+)?(?:error|failure|crash)|"
                r"debug\s+(?:previous|last|earlier)|troubleshoot)\b",
                cmd,
                re.IGNORECASE,
            )
        )

        memories = self.search_relevant_context(cmd, limit=4)
        history_messages: list[dict[str, Any]] = []
        referenced_artifacts: list[dict[str, Any]] = []
        active_attachments: list[dict[str, Any]] = []
        structured_anchors: list[dict[str, Any]] = []
        prior_document_context: dict[str, Any] = {}
        last_valid_topic = ""
        token_budget = max(300, max_history_chars // 4)

        def _clip_preserving_structure(text: str, max_chars: int) -> str:
            if len(text) <= max_chars:
                return text
            slice_txt = text[:max_chars]
            # Avoid tearing LaTeX display math $$...$$ or fenced code blocks in half
            if slice_txt.count("$$") % 2 == 1:
                idx = slice_txt.rfind("$$")
                if idx > max_chars // 3:
                    return slice_txt[:idx].rstrip() + "\n[...]"
            if slice_txt.count("```") % 2 == 1:
                idx = slice_txt.rfind("```")
                if idx > max_chars // 3:
                    return slice_txt[:idx].rstrip() + "\n[...]"
            para = slice_txt.rfind("\n\n")
            if para > max_chars // 2:
                return slice_txt[:para].rstrip() + "\n[...]"
            nl = slice_txt.rfind("\n")
            if nl > max_chars // 2:
                return slice_txt[:nl].rstrip() + "\n[...]"
            return slice_txt.rstrip() + "..."

        compacted_session_state: dict[str, Any] = {}
        latest_assistant_output = ""
        latest_assistant_topic = ""
        latest_assistant_components: list[dict[str, Any]] = []
        if conversation_id:
            with self._lock:
                conn = self._connect()
                try:
                    rows = conn.execute(
                        "SELECT m.id, m.conversation_id, m.task_id, m.role, m.content, m.attachments_json, m.metadata_json, m.created_at, "
                        "t.status AS task_status "
                        "FROM messages m "
                        "LEFT JOIN tasks t ON m.task_id = t.id "
                        "WHERE m.conversation_id = ? "
                        "ORDER BY m.id DESC LIMIT ?",
                        (conversation_id, max(48, max_history_turns * 6 + 12)),
                    ).fetchall()
                    conv_row = conn.execute(
                        "SELECT rolling_state_json FROM conversations WHERE id = ?",
                        (conversation_id,),
                    ).fetchone()
                    conv_arts = conn.execute(
                        "SELECT name, file_path, artifact_type, verified FROM artifacts "
                        "WHERE conversation_id = ? ORDER BY created_at DESC LIMIT 12",
                        (conversation_id,),
                    ).fetchall()
                finally:
                    conn.close()
            if conv_row:
                try:
                    persisted_roll = json.loads(conv_row["rolling_state_json"] or "{}")
                    if isinstance(persisted_roll, dict):
                        compacted_session_state.update(persisted_roll)
                except Exception:
                    pass

            ordered = list(reversed(rows))
            failed_task_ids: set[str] = set()
            parsed_rows: list[dict[str, Any]] = []
            for r in ordered:
                msg_id = int(r["id"])
                if exclude_message_id is not None and msg_id == int(exclude_message_id):
                    continue
                role = str(r["role"] or "").strip().lower()
                if role not in ("user", "assistant"):
                    continue
                content = str(r["content"] or "").strip()
                if not content or content.lower() in ("assistant", "user", "system", "model"):
                    continue
                try:
                    meta = json.loads(r["metadata_json"] or "{}")
                except Exception:
                    meta = {}
                if not isinstance(meta, dict):
                    meta = {}

                try:
                    raw_atts = json.loads(r["attachments_json"] or "[]")
                except Exception:
                    raw_atts = []
                if not isinstance(raw_atts, list):
                    raw_atts = []

                tid = str(r["task_id"] or "")
                t_status = str(r["task_status"] or "").upper()
                ver_meta = meta.get("verification") if isinstance(meta.get("verification"), dict) else {}
                refusal_leak = bool(
                    role == "assistant"
                    and re.search(
                        r"\b(?:don'?t\s+have\s+file[\s\-]?upload|cannot\s+read\s+(?:the\s+)?(?:pdf|attached\s+file)|unable\s+to\s+access\s+attached)\b",
                        content,
                        re.IGNORECASE,
                    )
                )
                is_bad_msg = (
                    t_status in ("FAILED", "CANCELLED", "CRASHED", "REJECTED")
                    or meta.get("success") is False
                    or bool(meta.get("cancelled"))
                    or bool(meta.get("failed"))
                    or refusal_leak
                    or (ver_meta and ver_meta.get("overall_status") == "failed" and t_status == "FAILED")
                    or (
                        role == "assistant"
                        and (
                            content.startswith("An unexpected error occurred while executing the task:")
                            or content in ("Response stopped by user.", "Task finished without output.")
                        )
                    )
                )
                if is_bad_msg and tid:
                    failed_task_ids.add(tid)
                parsed_rows.append(
                    {
                        "id": msg_id,
                        "task_id": tid,
                        "role": role,
                        "content": content,
                        "attachments": [a for a in raw_atts if isinstance(a, dict)],
                        "metadata": meta,
                        "is_bad": is_bad_msg,
                    }
                )

            if exclude_message_id is None and parsed_rows:
                last_r = parsed_rows[-1]
                if last_r["role"] == "user" and last_r["content"] == cmd:
                    parsed_rows = parsed_rows[:-1]

            # Build structured prior_document_context from the newest attachment-bearing turn in this thread
            # (preserving source, scope, and formatting even if the prior document run was partial/failed!)
            by_task_asst: dict[str, dict[str, Any]] = {}
            for pr in parsed_rows:
                if pr["role"] == "assistant" and pr["task_id"]:
                    by_task_asst[pr["task_id"]] = pr
            for pr in reversed(parsed_rows):
                if pr["role"] == "user" and pr.get("attachments"):
                    p_atts = []
                    for att in pr["attachments"][:6]:
                        ap = str(att.get("path") or "").strip()
                        p_atts.append({
                            "name": str(att.get("name") or (Path(ap).name if ap else "")),
                            "path": ap,
                            "exists": bool(ap and Path(ap).is_file()),
                        })
                    asst_peer = by_task_asst.get(pr["task_id"], {})
                    asst_meta = asst_peer.get("metadata") or {}
                    prior_ctr = asst_meta.get("contract") if isinstance(asst_meta.get("contract"), dict) else {}
                    prior_ver = asst_meta.get("verification") if isinstance(asst_meta.get("verification"), dict) else {}
                    prior_cov = prior_ctr.get("coverage") or prior_ver.get("coverage") or {}
                    prior_document_context = {
                        "message_id": pr["id"],
                        "task_id": pr["task_id"],
                        "command": pr["content"],
                        "attachments": p_atts,
                        "contract": prior_ctr,
                        "coverage": prior_cov if isinstance(prior_cov, dict) else {},
                        "formatting": str(prior_ctr.get("formatting") or ""),
                        "scope": dict(prior_ctr.get("scope") or {}) if isinstance(prior_ctr.get("scope"), dict) else {},
                        "objective": str(prior_ctr.get("objective") or ""),
                    }
                    if not active_attachments:
                        active_attachments = list(p_atts)
                    break

            clean_rows: list[dict[str, Any]] = []
            for idx, item in enumerate(parsed_rows):
                if not is_troubleshooting:
                    if item["is_bad"] or (item["task_id"] and item["task_id"] in failed_task_ids):
                        continue
                    # Also drop an orphaned user prompt immediately preceding a failed/cancelled assistant reply without task_id
                    if item["role"] == "user" and idx + 1 < len(parsed_rows):
                        nxt = parsed_rows[idx + 1]
                        if nxt["role"] == "assistant" and nxt["is_bad"]:
                            continue
                clean_rows.append(item)

            selected_rev: list[dict[str, Any]] = []
            anchors_rev: list[dict[str, Any]] = []
            used_tokens = 0
            for item in reversed(clean_rows):
                limit_per_msg = 720 if item["role"] == "user" else 1100
                snippet = _clip_preserving_structure(item["content"], limit_per_msg)
                est_tokens = max(1, (len(snippet) + 3) // 4)
                if len(selected_rev) >= max_history_turns or (used_tokens + est_tokens > token_budget and selected_rev):
                    break
                meta = item["metadata"]
                ctr = meta.get("contract") or {}
                topic_hint = str((ctr.get("topic") if isinstance(ctr, dict) else "") or meta.get("topic") or "").strip()
                comp_anchors: list[dict[str, str]] = []
                equations: list[str] = []
                for comp in (meta.get("components") or [])[:4]:
                    if not isinstance(comp, dict) or not comp.get("type"):
                        continue
                    c_title = str(comp.get("title") or "")
                    comp_anchors.append(
                        {
                            "component_id": str(comp.get("component_id") or ""),
                            "type": str(comp.get("type") or ""),
                            "title": c_title,
                        }
                    )
                    if not topic_hint and c_title and item["role"] == "assistant":
                        topic_hint = c_title[:72]
                    cdata = comp.get("data") if isinstance(comp.get("data"), dict) else {}
                    if cdata.get("expression"):
                        equations.append(str(cdata["expression"])[:120])
                    if cdata.get("template"):
                        equations.append(f"template:{cdata['template']}")
                    for sr in (cdata.get("series") or [])[:3]:
                        if isinstance(sr, dict) and sr.get("expression"):
                            equations.append(str(sr["expression"])[:120])

                for m_eq in re.findall(r"(?:[A-Za-z_][A-Za-z0-9_]*\s*\(\s*[A-Za-z_][A-Za-z0-9_]*\s*\)|[yY])\s*=\s*[^\n,;`$]{2,80}", snippet)[:3]:
                    eq_clean = re.sub(r"[$`.\s]+$", "", m_eq).strip()
                    if eq_clean and eq_clean not in equations:
                        equations.append(eq_clean[:120])

                if topic_hint and not last_valid_topic:
                    last_valid_topic = topic_hint
                if not active_attachments and item.get("attachments"):
                    for att in item["attachments"][:4]:
                        ap = str(att.get("path") or "").strip()
                        active_attachments.append({
                            "name": str(att.get("name") or (Path(ap).name if ap else "")),
                            "path": ap,
                            "exists": bool(ap and Path(ap).is_file()),
                        })
                selected_rev.append(
                    {
                        "id": item["id"],
                        "role": item["role"],
                        "content": snippet,
                        "topic": topic_hint,
                        "task_id": item["task_id"],
                        "attachments": item.get("attachments") or [],
                    }
                )
                used_tokens += est_tokens

                art_anchors: list[dict[str, str]] = []
                for art in (meta.get("artifacts") or [])[:3]:
                    if isinstance(art, dict) and (art.get("name") or art.get("path")):
                        art_anchors.append(
                            {
                                "name": str(art.get("name") or art.get("path") or ""),
                                "path": str(art.get("path") or ""),
                            }
                        )

                concept_tokens: list[str] = []
                concept_src = " ".join(
                    [topic_hint] + [ca["title"] for ca in comp_anchors] + [a.get("name", "") for a in (item.get("attachments") or [])]
                )
                for tok in re.findall(r"[A-Za-z][A-Za-z0-9_\-]{2,}", concept_src):
                    tl = tok.lower()
                    if tl not in self._SEARCH_STOPWORDS and tok not in concept_tokens:
                        concept_tokens.append(tok)
                    if len(concept_tokens) >= 6:
                        break

                anchors_rev.append(
                    {
                        "message_id": item["id"],
                        "task_id": item["task_id"],
                        "role": item["role"],
                        "topic": topic_hint,
                        "equations": list(dict.fromkeys(equations))[:4],
                        "components": comp_anchors,
                        "attachments": [
                            {"name": str(a.get("name") or ""), "path": str(a.get("path") or "")}
                            for a in (item.get("attachments") or [])[:4]
                        ],
                        "artifacts": art_anchors,
                        "concepts": concept_tokens,
                    }
                )

                if item["role"] == "assistant" and not latest_assistant_output:
                    latest_assistant_output = str(item["content"] or "")[:2400]
                    latest_assistant_topic = topic_hint or str(ctr.get("subject") or "").strip() if isinstance(ctr, dict) else ""
                    latest_assistant_components = [
                        c for c in (meta.get("components") or [])[:3] if isinstance(c, dict)
                    ]

                if item["role"] == "assistant" and not referenced_artifacts:
                    for comp in (meta.get("components") or [])[:2]:
                        if isinstance(comp, dict) and comp.get("type"):
                            referenced_artifacts.append(
                                {
                                    "kind": "component",
                                    "type": str(comp.get("type")),
                                    "title": str(comp.get("title") or ""),
                                    "topic": topic_hint,
                                }
                            )
                    for art in (meta.get("artifacts") or [])[:3]:
                        if isinstance(art, dict) and (art.get("name") or art.get("path") or art.get("file_path")):
                            ap_val = str(art.get("path") or art.get("file_path") or "")
                            referenced_artifacts.append(
                                {
                                    "kind": "file",
                                    "name": str(art.get("name") or (Path(ap_val).name if ap_val else "") or ""),
                                    "path": ap_val,
                                    "artifact_type": str(art.get("artifact_type") or (Path(ap_val).suffix.lstrip(".") if ap_val else "")),
                                }
                            )

            history_messages = list(reversed(selected_rev))
            structured_anchors = list(reversed(anchors_rev))

            # Populate missing disk artifact paths from conversation artifacts table
            existing_paths = {str(r.get("path") or "") for r in referenced_artifacts if r.get("path")}
            for ar in locals().get("conv_arts", []) or []:
                fpath = str(ar["file_path"] or "")
                if fpath and fpath not in existing_paths:
                    referenced_artifacts.append({
                        "kind": "file",
                        "name": str(ar["name"] or Path(fpath).name),
                        "path": fpath,
                        "artifact_type": str(ar["artifact_type"] or ""),
                        "verified": bool(ar["verified"]),
                    })
                    existing_paths.add(fpath)

            # Rolling compaction for older clean turns omitted by recent turn/token cap
            kept_ids = {int(m["id"]) for m in history_messages}
            older_rows = [it for it in clean_rows if int(it["id"]) not in kept_ids]
            if older_rows:
                early_reqs: list[str] = []
                early_entities: list[str] = []
                early_topics: list[str] = []
                for oit in older_rows:
                    txt = re.sub(r"\s+", " ", str(oit.get("content") or "")).strip()
                    if oit["role"] == "user" and txt:
                        early_reqs.append(txt[:160])
                        for ent_tok in re.findall(r"(?:[A-Za-z0-9_.\-]+\.(?:py|c|cpp|pdf|docx|xlsx|pptx|csv|json)|https?://\S+)", txt):
                            if ent_tok not in early_entities:
                                early_entities.append(ent_tok[:80])
                    ometa = oit.get("metadata") or {}
                    octr = ometa.get("contract") if isinstance(ometa.get("contract"), dict) else {}
                    otop = str(octr.get("topic") or octr.get("subject") or "").strip()
                    if otop and otop not in early_topics:
                        early_topics.append(otop[:64])
                    for art in (ometa.get("artifacts") or [])[:2]:
                        if isinstance(art, dict) and (art.get("path") or art.get("name")):
                            ap_val = str(art.get("path") or "")
                            if ap_val and ap_val not in existing_paths:
                                referenced_artifacts.append({
                                    "kind": "file",
                                    "name": str(art.get("name") or Path(ap_val).name),
                                    "path": ap_val,
                                })
                                existing_paths.add(ap_val)
                compacted_session_state.update({
                    "compacted_turns_count": len(older_rows),
                    "early_requirements": early_reqs[-4:],
                    "active_entities": early_entities[:8],
                    "prior_topics": early_topics[-4:],
                })

            if compacted_session_state or latest_assistant_output:
                compacted_session_state.setdefault("active_topic", last_valid_topic)
                compacted_session_state.setdefault("active_attachments", [a.get("name") or a.get("path") for a in active_attachments[:4]])
                compacted_session_state.setdefault("recent_artifacts", [
                    {"name": r.get("name") or r.get("title") or "", "path": r.get("path") or ""}
                    for r in referenced_artifacts[:4]
                ])

        return {
            "memories": memories,
            "history_messages": history_messages,
            "referenced_artifacts": referenced_artifacts,
            "active_attachments": active_attachments,
            "prior_document_context": prior_document_context,
            "structured_anchors": structured_anchors,
            "compacted_session_state": compacted_session_state,
            "latest_assistant_output": locals().get("latest_assistant_output", ""),
            "latest_assistant_topic": locals().get("latest_assistant_topic", ""),
            "latest_assistant_components": locals().get("latest_assistant_components", []),
            "last_valid_topic": last_valid_topic,
            "token_budget": token_budget,
        }

    def update_conversation_rolling_state(self, conversation_id: str, state: dict[str, Any]) -> None:
        """Persist compact rolling session state on a conversation without corrupting JSON."""
        if not conversation_id or not isinstance(state, dict):
            return
        max_len = 6000
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT rolling_state_json FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
            if not row:
                return
            try:
                cur = json.loads(row["rolling_state_json"] or "{}")
                if not isinstance(cur, dict):
                    cur = {}
            except Exception:
                cur = {}
            for k, v in state.items():
                if v not in (None, "", [], {}):
                    cur[k] = v

            serialized = json.dumps(cur, ensure_ascii=False)
            while len(serialized) > max_len and cur:
                trimmed = False
                for k, v in sorted(cur.items(), key=lambda kv: len(json.dumps(kv[1], ensure_ascii=False)), reverse=True):
                    if isinstance(v, list) and len(v) > 1:
                        cur[k] = v[1:]
                        trimmed = True
                        break
                    if isinstance(v, str) and len(v) > 80:
                        cur[k] = v[: max(64, len(v) // 2)] + "…"
                        trimmed = True
                        break
                if not trimmed:
                    largest_k = max(cur.keys(), key=lambda k: len(json.dumps(cur[k], ensure_ascii=False)))
                    cur.pop(largest_k, None)
                serialized = json.dumps(cur, ensure_ascii=False)

            conn.execute(
                "UPDATE conversations SET rolling_state_json = ?, updated_at = ? WHERE id = ?",
                (serialized, time.time(), conversation_id),
            )

    def get_selective_prompt_context(
        self,
        current_command: str,
        conversation_id: str = "",
        exclude_message_id: int | None = None,
    ) -> str:
        """Render separated non-authoritative reference context + clean thread history text."""
        bundle = self.get_context_bundle(
            current_command=current_command,
            conversation_id=conversation_id,
            exclude_message_id=exclude_message_id,
        )
        parts: list[str] = []
        relevant = bundle.get("memories") or []
        if relevant:
            mem_lines = [f"- [{m['category']}] {m['key']}: {m['content'][:240]}" for m in relevant]
            parts.append("SAVED PERSONAL MEMORY:\n" + "\n".join(mem_lines))

        refs = bundle.get("referenced_artifacts") or []
        if refs:
            ref_lines = [
                f"- [{r.get('kind', 'artifact')}] {r.get('title') or r.get('name') or r.get('type', '')}"
                + (f" ({r['type']})" if r.get("type") else "")
                for r in refs
            ]
            parts.append("REFERENCED CONVERSATION ARTIFACTS:\n" + "\n".join(ref_lines))

        hist = bundle.get("history_messages") or []
        if hist:
            msg_lines = []
            for m in hist:
                t_hint = f" [Topic: {m['topic']}]" if m.get("topic") else ""
                msg_lines.append(f"{m['role'].upper()}{t_hint}: {m['content']}")
            parts.append("THREAD HISTORY:\n" + "\n".join(msg_lines))

        return "\n\n".join(parts)

    def get_message_row(self, message_id: int | None = None, task_id: str = "") -> dict | None:
        """Fetch a persisted message row by numeric id or assistant task_id."""
        with self._lock, self._connect() as conn:
            row = None
            if message_id and int(message_id) > 0:
                row = conn.execute("SELECT * FROM messages WHERE id = ?", (int(message_id),)).fetchone()
            if not row and task_id:
                row = conn.execute(
                    "SELECT * FROM messages WHERE task_id = ? AND role = 'assistant' ORDER BY id DESC LIMIT 1",
                    (str(task_id),),
                ).fetchone()
            if not row:
                return None
            d = dict(row)
            try:
                d["metadata"] = json.loads(d.get("metadata_json") or "{}")
            except Exception:
                d["metadata"] = {}
            return d

    def reconcile_render_ack(
        self,
        message_id: int | None = None,
        rendered: bool = True,
        component_count: int = 0,
        rendered_count: int | None = None,
        failed_components: list[dict[str, Any]] | None = None,
        components: list[dict[str, Any]] | None = None,
        error: str = "",
        task_id: str = "",
        conversation_id: str = "",
    ) -> dict[str, Any]:
        """Persist idempotent per-component frontend DOM render acknowledgments atomically."""
        now_ts = round(time.time(), 3)
        with self._lock, self._connect() as conn:
            row = None
            if message_id and int(message_id) > 0:
                row = conn.execute("SELECT * FROM messages WHERE id = ?", (int(message_id),)).fetchone()
            if not row and task_id:
                row = conn.execute(
                    "SELECT * FROM messages WHERE task_id = ? AND role = 'assistant' ORDER BY id DESC LIMIT 1",
                    (str(task_id),),
                ).fetchone()
            if not row:
                return {"ok": False, "reason": "message_not_found"}

            msg = dict(row)
            try:
                meta = json.loads(msg.get("metadata_json") or "{}")
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}

            msg_conv = str(msg.get("conversation_id") or "")
            if conversation_id and msg_conv and msg_conv != str(conversation_id):
                return {"ok": False, "reason": "conversation_mismatch"}

            eff_msg_id = int(msg["id"])
            eff_task_id = str(task_id or msg.get("task_id") or "")
            existing_ack = dict(meta.get("render_ack") or {}) if isinstance(meta.get("render_ack"), dict) else {}
            comp_acks = dict(existing_ack.get("components") or {}) if isinstance(existing_ack.get("components"), dict) else {}

            expected_comps = [c for c in (meta.get("components") or []) if isinstance(c, dict)]
            expected_ids = [
                str(c.get("component_id") or f"idx-{i}")
                for i, c in enumerate(expected_comps)
            ]

            incoming_list = [c for c in (components or []) if isinstance(c, dict)]
            for idx, entry in enumerate(incoming_list):
                cid = str(entry.get("component_id") or (expected_ids[idx] if idx < len(expected_ids) else f"idx-{idx}"))
                comp_acks[cid] = {
                    "component_id": cid,
                    "rendered": bool(entry.get("rendered", True)) and not bool(entry.get("error")),
                    "error": str(entry.get("error") or "")[:240],
                    "timestamp": now_ts,
                }

            failed_list: list[dict[str, str]] = [
                {"component_id": str(fc.get("component_id") or ""), "error": str(fc.get("error") or "")[:240]}
                for fc in (failed_components or [])
                if isinstance(fc, dict)
            ]
            for fc in failed_list:
                fc_id = fc["component_id"]
                if fc_id:
                    comp_acks[fc_id] = {
                        "component_id": fc_id,
                        "rendered": False,
                        "error": fc["error"] or str(error or "Render failed")[:240],
                        "timestamp": now_ts,
                    }

            acked_failed = [v for v in comp_acks.values() if isinstance(v, dict) and v.get("rendered") is False]
            acked_ok = [v for v in comp_acks.values() if isinstance(v, dict) and v.get("rendered") is True]

            eff_total = max(len(expected_comps), int(component_count or 0), len(comp_acks))
            eff_rendered_cnt = (
                len(acked_ok)
                if comp_acks
                else (int(rendered_count) if rendered_count is not None else (eff_total if rendered and not error else 0))
            )
            all_expected_acked = bool(expected_ids) and all(
                isinstance(comp_acks.get(eid), dict) and comp_acks[eid].get("rendered") is True
                for eid in expected_ids
            )
            all_rendered = (
                (not error)
                and (not failed_list)
                and (not acked_failed)
                and bool(rendered)
                and (all_expected_acked if (comp_acks and expected_ids) else (eff_total == 0 or eff_rendered_cnt >= eff_total))
            )
            combined_err = str(error or "").strip()
            if not combined_err and acked_failed:
                combined_err = "; ".join(f.get("error") or f"Failed component {f.get('component_id')}" for f in acked_failed[:3])

            ack_payload = {
                "rendered": bool(all_rendered),
                "component_count": eff_total,
                "rendered_count": eff_rendered_cnt,
                "failed_components": failed_list or [
                    {"component_id": f.get("component_id", ""), "error": f.get("error", "")}
                    for f in acked_failed
                ],
                "components": comp_acks,
                "error": combined_err[:300],
                "timestamp": now_ts,
            }
            meta["render_ack"] = ack_payload

            ver = dict(meta.get("verification") or {}) if isinstance(meta.get("verification"), dict) else {}
            if ver:
                ver["frontend_rendered"] = bool(all_rendered)
                ver["frontend_render_error"] = combined_err[:300]
                ver["frontend_rendered_count"] = eff_rendered_cnt
                ver["frontend_component_count"] = eff_total
                if eff_total > 0:
                    if not all_rendered:
                        has_partial = eff_rendered_cnt > 0 and eff_total > eff_rendered_cnt
                        ver["delivery_stage"] = "partial_render" if has_partial else "render_failed"
                        ver["verified"] = False
                        ver["overall_status"] = "partial" if has_partial else "failed"
                        ver["verified_basis"] = "unverified" if has_partial else "failed"
                        ver["summary"] = (
                            f"Rendered {eff_rendered_cnt}/{eff_total} visual components ({combined_err or 'partial render failure'})."
                            if has_partial
                            else f"Frontend rendering failed: {combined_err or 'visual component failed to mount in ARIA Canvas.'}"
                        )
                        for o in (ver.get("outcomes") or []):
                            if isinstance(o, dict) and str(o.get("key") or "") == "visual_rendered":
                                o["status"] = "partial" if has_partial else "failed"
                                o["detail"] = combined_err or "Frontend failed to render all visual components cleanly in ARIA Canvas."
                        if combined_err:
                            f_list = [f for f in (ver.get("failures") or []) if not str(f).startswith("Frontend render failure:")]
                            f_list.append(f"Frontend render failure: {combined_err[:200]}")
                            ver["failures"] = f_list
                        meta["success"] = False
                        meta["partial_success"] = has_partial
                    else:
                        ver["delivery_stage"] = "rendered_confirmed"
                        f_list = [f for f in (ver.get("failures") or []) if not str(f).startswith("Frontend render failure:")]
                        ver["failures"] = f_list
                        for o in (ver.get("outcomes") or []):
                            if isinstance(o, dict) and str(o.get("key") or "") == "visual_rendered" and o.get("status") in ("partial", "failed"):
                                o["status"] = "verified"
                                o["detail"] = f"Frontend verified rendering of {eff_rendered_cnt}/{eff_total} visual component(s)."
                        other_unverified = any(
                            isinstance(o, dict) and o.get("status") in ("failed", "partial", "unverified")
                            for o in (ver.get("outcomes") or [])
                        )
                        if not f_list and not other_unverified:
                            ver["verified"] = True
                            ver["overall_status"] = "completed"
                            ver["verified_basis"] = "objective_verified"
                            if str(ver.get("summary") or "").startswith(("Rendered ", "Frontend rendering failed:")):
                                ver["summary"] = f"Validated and rendered {eff_rendered_cnt}/{eff_total} visual component(s) cleanly."
                            meta["success"] = True
                            meta["partial_success"] = False
                meta["verification"] = ver

            conn.execute(
                "UPDATE messages SET metadata_json = ? WHERE id = ?",
                (json.dumps(meta), eff_msg_id),
            )
            if eff_task_id and ver:
                t_row = conn.execute("SELECT verification_json FROM tasks WHERE id = ?", (eff_task_id,)).fetchone()
                if t_row:
                    try:
                        t_ver = json.loads(t_row["verification_json"] or "{}")
                    except Exception:
                        t_ver = {}
                    if isinstance(t_ver, dict):
                        t_ver.update(ver)
                        conn.execute(
                            "UPDATE tasks SET verification_json = ? WHERE id = ?",
                            (json.dumps(t_ver), eff_task_id),
                        )

        return {
            "ok": True,
            "message_id": eff_msg_id,
            "task_id": eff_task_id,
            "conversation_id": msg_conv,
            "render_ack": ack_payload,
            "verification": ver,
        }

    def record_render_ack(self, message_id: int, rendered: bool, component_count: int = 0, error: str = "") -> bool:
        """Persist independent frontend DOM render verification status on an assistant message."""
        res = self.reconcile_render_ack(
            message_id=message_id,
            rendered=rendered,
            component_count=component_count,
            error=error,
        )
        return bool(res.get("ok"))

    def export_memory_bundle(self) -> dict:
        from safety.secrets import redact_structured

        bundle = {
            "exported_at": time.time(),
            "preferences": self.get_all_prefs(),
            "memories": self.list_memories(500),
            "workflows": self.list_workflows(),
            "conversations": self.list_conversations(limit=100),
            "tasks": self.get_recent_tasks(100),
            "artifacts": self.list_artifacts(limit=200),
        }
        return redact_structured(bundle)

    def export_full_workspace_bundle(self) -> dict[str, Any]:
        """Export redacted full workspace state excluding secrets, tokens, and paired device credentials."""
        from safety.secrets import redact_structured

        with self._lock, self._connect() as conn:
            conversations = [dict(r) for r in conn.execute("SELECT * FROM conversations ORDER BY last_activity_at DESC").fetchall()]
            messages = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, conversation_id, task_id, role, content, attachments_json, metadata_json, created_at "
                    "FROM messages ORDER BY id ASC"
                ).fetchall()
            ]
            tasks = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, conversation_id, command, status, current_operation, profile, model, "
                    "summary, final_output, error, duration_ms, created_at, completed_at "
                    "FROM tasks ORDER BY created_at DESC"
                ).fetchall()
            ]
            task_steps = [dict(r) for r in conn.execute("SELECT * FROM task_steps ORDER BY id ASC").fetchall()]
            projects = [dict(r) for r in conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()]
            workflows = [self._decode_workflow_row(r) for r in conn.execute("SELECT * FROM workflows ORDER BY success_count DESC, usage_count DESC, created_at DESC").fetchall()]
            bookmarks = [self._row_to_bookmark(r) for r in conn.execute("SELECT * FROM bookmarks ORDER BY created_at DESC").fetchall()]
            todos = [dict(r) for r in conn.execute("SELECT * FROM todo_items ORDER BY completed ASC, created_at DESC").fetchall()]
            memories = [dict(r) for r in conn.execute("SELECT * FROM memories ORDER BY updated_at DESC").fetchall()]
            schedules = [dict(r) for r in conn.execute("SELECT * FROM scheduled_routines ORDER BY created_at DESC").fetchall()]
            templates = [dict(r) for r in conn.execute("SELECT * FROM templates ORDER BY updated_at DESC").fetchall()]
            artifacts = [dict(r) for r in conn.execute("SELECT * FROM artifacts ORDER BY created_at DESC").fetchall()]
            vault_folders = [dict(r) for r in conn.execute("SELECT * FROM vault_folders ORDER BY created_at DESC").fetchall()]
            vault_docs = [dict(r) for r in conn.execute("SELECT * FROM vault_docs ORDER BY indexed_at DESC").fetchall()]
            lessons = [dict(r) for r in conn.execute("SELECT * FROM lessons ORDER BY confidence DESC, last_used_at DESC").fetchall()]
            queued_tasks = [self._decode_queued_task_row(r) for r in conn.execute("SELECT * FROM queued_tasks ORDER BY created_at DESC").fetchall()]
            undo_journal = [dict(r) for r in conn.execute("SELECT * FROM undo_journal ORDER BY created_at DESC").fetchall()]
            raw_mcp = [self._decode_mcp_row(r) for r in conn.execute("SELECT * FROM mcp_servers ORDER BY name").fetchall()]

        redacted_mcp = []
        for s in raw_mcp:
            env_map = s.get("env") if isinstance(s.get("env"), dict) else {}
            redacted_mcp.append({
                **s,
                "env": {str(k): "[REDACTED]" for k in env_map.keys()},
            })

        bundle = {
            "exported_at": time.time(),
            "truncated": False,
            "preferences": self.get_all_prefs(),
            "conversations": conversations,
            "messages": messages,
            "tasks": tasks,
            "task_steps": task_steps,
            "projects": projects,
            "workflows": workflows,
            "bookmarks": bookmarks,
            "todos": todos,
            "memories": memories,
            "schedules": schedules,
            "templates": templates,
            "artifacts": artifacts,
            "vault_folders": vault_folders,
            "vault_docs": vault_docs,
            "lessons": lessons,
            "mcp_servers": redacted_mcp,
            "queued_tasks": queued_tasks,
            "undo_journal": undo_journal,
            "counts": {
                "conversations": len(conversations),
                "messages": len(messages),
                "tasks": len(tasks),
                "task_steps": len(task_steps),
                "projects": len(projects),
                "workflows": len(workflows),
                "bookmarks": len(bookmarks),
                "todos": len(todos),
                "memories": len(memories),
                "schedules": len(schedules),
                "templates": len(templates),
                "artifacts": len(artifacts),
                "vault_folders": len(vault_folders),
                "vault_docs": len(vault_docs),
                "lessons": len(lessons),
                "mcp_servers": len(redacted_mcp),
                "queued_tasks": len(queued_tasks),
                "undo_journal": len(undo_journal),
            },
        }
        return redact_structured(bundle)

    def clear_all_memories(self) -> None:
        """Clear saved personal memories ONLY (never deletes conversations or messages)."""
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM memories")

    # ── Workflows & Procedural Routine Memory ─────────────────────────────────

    @staticmethod
    def _decode_workflow_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["steps"] = json.loads(d.get("steps_json") or "[]")
            if not isinstance(d["steps"], list):
                d["steps"] = []
        except Exception:
            d["steps"] = []
        try:
            d["params_schema"] = json.loads(d.get("params_schema_json") or "[]")
            if not isinstance(d["params_schema"], list):
                d["params_schema"] = []
        except Exception:
            d["params_schema"] = []
        d["auto_learned"] = bool(d.get("auto_learned"))
        d["success_count"] = int(d.get("success_count") or 0)
        return d

    def list_workflows(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workflows ORDER BY success_count DESC, usage_count DESC, created_at DESC"
            ).fetchall()
            return [self._decode_workflow_row(r) for r in rows]

    def save_workflow(
        self,
        name: str,
        description: str,
        command_template: str,
        *,
        steps: list[dict[str, Any]] | None = None,
        params_schema: list[str] | None = None,
        trigger_pattern: str = "",
        auto_learned: bool = False,
    ) -> dict:
        now = time.time()
        clean_name = (name or "Routine").strip()[:80]
        clean_desc = (description or "").strip()[:300]
        clean_tpl = (command_template or "").strip()[:400]
        clean_trig = (trigger_pattern or clean_tpl).strip()[:400]
        steps_list = [s for s in (steps or []) if isinstance(s, dict)][:12]
        p_schema = [str(p).strip() for p in (params_schema or []) if str(p).strip()][:10]
        steps_s = json.dumps(steps_list)
        ps_s = json.dumps(p_schema)
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM workflows WHERE lower(command_template) = lower(?) OR (trigger_pattern != '' AND lower(trigger_pattern) = lower(?)) LIMIT 1",
                (clean_tpl, clean_trig),
            ).fetchone()
            if existing:
                wf_id = existing["id"]
                conn.execute(
                    "UPDATE workflows SET name = ?, description = ?, steps_json = CASE WHEN ? != '[]' THEN ? ELSE steps_json END, "
                    "params_schema_json = CASE WHEN ? != '[]' THEN ? ELSE params_schema_json END, "
                    "trigger_pattern = CASE WHEN ? != '' THEN ? ELSE trigger_pattern END, "
                    "last_verified_at = ?, success_count = success_count + 1 WHERE id = ?",
                    (clean_name, clean_desc, steps_s, steps_s, ps_s, ps_s, clean_trig, clean_trig, now if steps_list else 0.0, wf_id),
                )
                row = conn.execute("SELECT * FROM workflows WHERE id = ?", (wf_id,)).fetchone()
                return self._decode_workflow_row(row) if row else {"id": wf_id, "name": clean_name}

            wf_id = f"wf-{uuid.uuid4().hex[:8]}"
            conn.execute(
                "INSERT INTO workflows(id, name, description, command_template, usage_count, created_at, "
                "steps_json, params_schema_json, trigger_pattern, last_verified_at, success_count, auto_learned) "
                "VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
                (
                    wf_id, clean_name, clean_desc, clean_tpl, now,
                    steps_s, ps_s, clean_trig, now if steps_list else 0.0, 1 if steps_list else 0, 1 if auto_learned else 0,
                ),
            )
            row = conn.execute("SELECT * FROM workflows WHERE id = ?", (wf_id,)).fetchone()
            return self._decode_workflow_row(row) if row else {
                "id": wf_id, "name": clean_name, "description": clean_desc,
                "command_template": clean_tpl, "steps": steps_list, "params_schema": p_schema,
            }

    def save_routine(
        self,
        name: str,
        description: str,
        command_template: str,
        steps: list[dict[str, Any]],
        params_schema: list[str] | None = None,
        trigger_pattern: str = "",
        auto_learned: bool = True,
    ) -> dict[str, Any]:
        return self.save_workflow(
            name=name,
            description=description,
            command_template=command_template,
            steps=steps,
            params_schema=params_schema,
            trigger_pattern=trigger_pattern,
            auto_learned=auto_learned,
        )

    def match_routine(self, command: str) -> dict[str, Any] | None:
        """Match an incoming command against saved verified procedural routines cleanly."""
        raw = re.sub(r"\s+", " ", (command or "").strip())
        if not raw or len(raw) < 4:
            return None
        low = raw.lower()
        routines = [r for r in self.list_workflows() if r.get("steps")]
        if not routines:
            return None

        best: dict[str, Any] | None = None
        best_score = 0.0
        raw_toks = {t for t in re.findall(r"[a-z0-9_.\-]{2,}", low)}

        for rt in routines:
            tpl = str(rt.get("trigger_pattern") or rt.get("command_template") or "").strip()
            if not tpl:
                continue
            # Parameterized placeholder matching, e.g. "organize {directory}"
            placeholders = re.findall(r"\{([a-zA-Z0-9_]+)\}", tpl)
            if placeholders and len(placeholders) <= 6 and len(raw) <= 500:
                esc_parts = []
                last = 0
                group_to_orig: dict[str, str] = {}
                seen_keys: dict[str, int] = {}
                for m in re.finditer(r"\{([a-zA-Z0-9_]+)\}", tpl):
                    orig_key = m.group(1)
                    esc_parts.append(re.escape(tpl[last:m.start()]))
                    count = seen_keys.get(orig_key, 0)
                    seen_keys[orig_key] = count + 1
                    safe_base = orig_key if orig_key.isidentifier() else f"p_{orig_key}"
                    if count == 0:
                        gname = safe_base
                        while gname in group_to_orig:
                            gname = f"p_{gname}"
                        group_to_orig[gname] = orig_key
                        esc_parts.append(rf"(?P<{gname}>.{{1,200}}?)")
                    else:
                        first_g = next(k for k, v in group_to_orig.items() if v == orig_key)
                        esc_parts.append(rf"(?P={first_g})")
                    last = m.end()
                esc_parts.append(re.escape(tpl[last:]))
                pat = "^" + "".join(esc_parts).replace(r"\ ", r"\s+") + "$"
                try:
                    m_exact = re.match(pat, raw, re.IGNORECASE)
                    if m_exact:
                        extracted = {
                            group_to_orig[gk]: gv.strip(" \"'")
                            for gk, gv in m_exact.groupdict().items()
                            if gk in group_to_orig and gv is not None
                        }
                        return {"workflow": rt, "params": extracted, "score": 1.0}
                except re.error:
                    pass

            tpl_clean = re.sub(r"\{[a-zA-Z0-9_]+\}", "", tpl).strip().lower()
            if tpl_clean == low:
                return {"workflow": rt, "params": {}, "score": 1.0}
            tpl_toks = {t for t in re.findall(r"[a-z0-9_.\-]{2,}", tpl_clean)}
            if not raw_toks or not tpl_toks:
                continue
            inter = raw_toks & tpl_toks
            union = raw_toks | tpl_toks
            jacc = len(inter) / len(union)
            if len(inter) >= 2 and jacc >= 0.78 and jacc > best_score:
                best_score = jacc
                best = {"workflow": rt, "params": {}, "score": round(jacc, 3)}
        return best

    def record_routine_run(self, wf_id: str, *, verified_success: bool) -> None:
        if not wf_id:
            return
        now = time.time()
        with self._lock, self._connect() as conn:
            if verified_success:
                conn.execute(
                    "UPDATE workflows SET usage_count = usage_count + 1, success_count = success_count + 1, last_verified_at = ? WHERE id = ?",
                    (now, wf_id),
                )
            else:
                conn.execute("UPDATE workflows SET usage_count = usage_count + 1 WHERE id = ?", (wf_id,))

    def delete_workflow(self, wf_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM workflows WHERE id = ?", (wf_id,))
            return cur.rowcount > 0

    # ── Bounded Audit Trail ───────────────────────────────────────────────────

    def log_audit(self, category: str, action: str, risk_level: str, decision: str, details: str = "") -> None:
        safe_details = redact_sensitive(details)[:1000]
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO audit_log(timestamp, category, action, risk_level, decision, details_redacted) VALUES (?, ?, ?, ?, ?, ?)",
                (time.time(), category, action, risk_level, decision, safe_details),
            )
            conn.execute(
                "DELETE FROM audit_log WHERE id NOT IN (SELECT id FROM audit_log ORDER BY id DESC LIMIT ?)",
                (AUDIT_MAX_ROWS,),
            )

    def get_audit_log(self, limit: int = 100) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (_clamp_limit(limit, default=100, maximum=500),)).fetchall()
            return [dict(r) for r in rows]

    # ── Project Workspaces ────────────────────────────────────────────────────

    def create_project(self, name: str, description: str = "", context_note: str = "", folder_path: str = "") -> dict[str, Any]:
        pid = f"proj-{uuid.uuid4().hex[:8]}"
        now = time.time()
        clean_name = (name or "Workspace").strip()[:64] or "Workspace"
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO projects(id, name, description, context_note, folder_path, archived, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                (pid, clean_name, description.strip()[:400], context_note.strip()[:2000], folder_path.strip()[:500], now, now),
            )
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
            return dict(row) if row else {"id": pid, "name": clean_name}

    def list_projects(self, include_archived: bool = False) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            where = "" if include_archived else " WHERE COALESCE(archived, 0) = 0"
            rows = conn.execute(
                f"""
                SELECT p.*,
                    (SELECT COUNT(*) FROM conversations c WHERE c.project_id = p.id AND COALESCE(c.archived, 0) = 0) AS conversation_count,
                    (SELECT COUNT(*) FROM bookmarks b WHERE b.project_id = p.id) AS bookmark_count,
                    (SELECT COUNT(*) FROM artifacts a WHERE a.project_id = p.id) AS artifact_count
                FROM projects p{where} ORDER BY p.updated_at DESC
                """
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["archived"] = bool(d.get("archived", 0))
                out.append(d)
            return out

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        if not project_id:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            return dict(row) if row else None

    def update_project(
        self,
        project_id: str,
        name: str | None = None,
        description: str | None = None,
        context_note: str | None = None,
        folder_path: str | None = None,
        archived: bool | None = None,
    ) -> dict[str, Any] | None:
        sets = ["updated_at = ?"]
        vals: list[Any] = [time.time()]
        if name is not None:
            sets.append("name = ?")
            vals.append(name.strip()[:64] or "Workspace")
        if description is not None:
            sets.append("description = ?")
            vals.append(description.strip()[:400])
        if context_note is not None:
            sets.append("context_note = ?")
            vals.append(context_note.strip()[:2000])
        if folder_path is not None:
            sets.append("folder_path = ?")
            vals.append(folder_path.strip()[:500])
        if archived is not None:
            sets.append("archived = ?")
            vals.append(1 if archived else 0)
        vals.append(project_id)
        with self._lock, self._connect() as conn:
            cur = conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", vals)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            return dict(row) if row else None

    def delete_project(self, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE conversations SET project_id = '' WHERE project_id = ?", (project_id,))
            conn.execute("UPDATE bookmarks SET project_id = '' WHERE project_id = ?", (project_id,))
            conn.execute("UPDATE artifacts SET project_id = '' WHERE project_id = ?", (project_id,))
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            return cur.rowcount > 0

    # ── Bookmarks & Saved Response Library ────────────────────────────────────

    def add_bookmark(
        self,
        title: str,
        content: str,
        kind: str = "answer",
        payload: dict[str, Any] | None = None,
        conversation_id: str = "",
        message_id: int = 0,
        project_id: str = "",
        tags: str = "",
    ) -> dict[str, Any]:
        bid = f"bm-{uuid.uuid4().hex[:8]}"
        now = time.time()
        clean_title = (title or "Saved Response").strip()[:120]
        clean_kind = kind if kind in ("answer", "code", "diagram", "widget", "chart", "visual") else "answer"
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO bookmarks(id, title, kind, content, payload_json, conversation_id, message_id, project_id, tags, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (bid, clean_title, clean_kind, str(content or "")[:12000], json.dumps(payload or {}), conversation_id, int(message_id or 0), project_id, tags[:120], now),
            )
            row = conn.execute("SELECT * FROM bookmarks WHERE id = ?", (bid,)).fetchone()
            return self._row_to_bookmark(row) if row else {"id": bid, "title": clean_title, "kind": clean_kind}

    @staticmethod
    def _row_to_bookmark(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        try:
            d["payload"] = json.loads(d.pop("payload_json", "{}") or "{}")
        except Exception:
            d["payload"] = {}
        return d

    def list_bookmarks(self, query: str = "", kind: str = "", project_id: str = "", limit: int = 120) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            sql = (
                "SELECT b.*, COALESCE(c.title, '') AS conversation_title "
                "FROM bookmarks b LEFT JOIN conversations c ON b.conversation_id = c.id"
            )
            where: list[str] = []
            params: list[Any] = []
            if kind:
                where.append("b.kind = ?")
                params.append(kind)
            if project_id:
                where.append("b.project_id = ?")
                params.append(project_id)
            if query.strip():
                like = f"%{_escape_like(query.strip())}%"
                where.append("(b.title LIKE ? ESCAPE '\\' OR b.content LIKE ? ESCAPE '\\' OR b.tags LIKE ? ESCAPE '\\')")
                params.extend([like, like, like])
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY b.created_at DESC LIMIT ?"
            params.append(_clamp_limit(limit, default=120, maximum=500))
            return [self._row_to_bookmark(r) for r in conn.execute(sql, params).fetchall()]

    def delete_bookmark(self, bookmark_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM bookmarks WHERE id = ?", (bookmark_id,))
            return cur.rowcount > 0

    # ── Local Knowledge Vault (User-Selected Folders + SQLite FTS5) ───────────

    def register_vault_folder(self, folder_path: str, label: str = "", project_id: str = "") -> dict[str, Any]:
        p = str(Path(folder_path).resolve())
        fid = uuid.uuid5(uuid.NAMESPACE_URL, p.lower()).hex[:10]
        now = time.time()
        lbl = (label or Path(p).name or p)[:64]
        pid = str(project_id or "").strip()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO vault_folders(id, folder_path, label, last_indexed_at, doc_count, created_at, project_id) VALUES (?, ?, ?, 0, 0, ?, ?) "
                "ON CONFLICT(folder_path) DO UPDATE SET "
                "label = excluded.label, "
                "project_id = CASE WHEN excluded.project_id != '' THEN excluded.project_id ELSE vault_folders.project_id END",
                (fid, p, lbl, now, pid),
            )
            row = conn.execute("SELECT * FROM vault_folders WHERE folder_path = ?", (p,)).fetchone()
            return dict(row) if row else {"id": fid, "folder_path": p, "label": lbl, "project_id": pid}

    def list_vault_folders(self, project_id: str = "") -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if project_id:
                rows = conn.execute(
                    "SELECT * FROM vault_folders WHERE COALESCE(project_id, '') = ? ORDER BY created_at DESC",
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM vault_folders ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def remove_vault_folder(self, folder_id: str) -> bool:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM vault_docs WHERE folder_id = ?", (folder_id,))
            cur = conn.execute("DELETE FROM vault_folders WHERE id = ?", (folder_id,))
            return cur.rowcount > 0

    def upsert_vault_doc(
        self,
        folder_id: str,
        file_path: str,
        file_name: str,
        page_num: int,
        mtime: float,
        content: str,
        content_hash: str = "",
    ) -> None:
        key = f"{file_path}#p{page_num}"
        did = uuid.uuid5(uuid.NAMESPACE_URL, key.lower()).hex[:14]
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vault_docs(id, folder_id, file_path, file_name, page_num, mtime, content, indexed_at, content_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    file_name = excluded.file_name,
                    page_num = excluded.page_num,
                    mtime = excluded.mtime,
                    content = excluded.content,
                    indexed_at = excluded.indexed_at,
                    content_hash = excluded.content_hash
                """,
                (did, folder_id, key, file_name[:120], int(page_num or 0), float(mtime), content[:24000], now, str(content_hash or "")[:64]),
            )

    def finalize_vault_folder_index(self, folder_id: str) -> int:
        with self._lock, self._connect() as conn:
            cnt = int(conn.execute("SELECT COUNT(*) FROM vault_docs WHERE folder_id = ?", (folder_id,)).fetchone()[0])
            conn.execute("UPDATE vault_folders SET last_indexed_at = ?, doc_count = ? WHERE id = ?", (time.time(), cnt, folder_id))
            return cnt

    def get_vault_doc_mtimes(self, folder_id: str) -> dict[str, float]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT file_path, mtime FROM vault_docs WHERE folder_id = ?", (folder_id,)).fetchall()
            return {str(r["file_path"]).rsplit("#p", 1)[0]: float(r["mtime"]) for r in rows}

    def get_vault_doc_hashes(self, folder_id: str) -> dict[str, str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT file_path, COALESCE(content_hash, '') AS content_hash FROM vault_docs WHERE folder_id = ?", (folder_id,)).fetchall()
            return {str(r["file_path"]).rsplit("#p", 1)[0]: str(r["content_hash"]) for r in rows if r["content_hash"]}

    def remove_missing_vault_docs(self, folder_id: str, live_paths: set[str]) -> int:
        removed = 0
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT id, file_path FROM vault_docs WHERE folder_id = ?", (folder_id,)).fetchall()
            for r in rows:
                base = str(r["file_path"]).rsplit("#p", 1)[0]
                if base not in live_paths:
                    conn.execute("DELETE FROM vault_docs WHERE id = ?", (r["id"],))
                    removed += 1
        return removed

    @staticmethod
    def _escape_fts_snippet(raw_snippet: str) -> str:
        s = html.escape(str(raw_snippet or ""))
        return s.replace("\ue000ARIA_HL_S\ue001", "<b>").replace("\ue000ARIA_HL_E\ue001", "</b>")

    def search_workspace_fts(
        self,
        query: str,
        *,
        project_id: str = "",
        folder_id: str = "",
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        tokens = [
            t.lower()
            for t in "".join(c if c.isalnum() else " " for c in (query or "")).split()
            if len(t) >= 2 and t.lower() not in self._SEARCH_STOPWORDS
        ]
        if not tokens:
            return []
        fts_q = " OR ".join(f'"{t}"' for t in tokens[:8])
        where_extra = []
        params: list[Any] = [fts_q]
        if folder_id:
            where_extra.append("d.folder_id = ?")
            params.append(folder_id)
        if project_id:
            where_extra.append("COALESCE(vf.project_id, '') = ?")
            params.append(project_id)
        extra_sql = (" AND " + " AND ".join(where_extra)) if where_extra else ""
        params.append(_clamp_limit(limit, default=12, maximum=500))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT d.id, d.folder_id, d.file_path, d.file_name, d.page_num, d.content, "
                    "COALESCE(vf.project_id, '') AS project_id, bm25(vault_docs_fts) AS rank_score, "
                    "snippet(vault_docs_fts, 2, '\ue000ARIA_HL_S\ue001', '\ue000ARIA_HL_E\ue001', '…', 24) AS snippet "
                    "FROM vault_docs_fts f "
                    "JOIN vault_docs d ON d.id = f.doc_id "
                    "LEFT JOIN vault_folders vf ON vf.id = d.folder_id "
                    f"WHERE vault_docs_fts MATCH ?{extra_sql} "
                    "ORDER BY bm25(vault_docs_fts) LIMIT ?",
                    tuple(params),
                ).fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    safe_snip = self._escape_fts_snippet(d.get("snippet", ""))
                    d["snippet"] = safe_snip
                    d["excerpt"] = safe_snip
                    d["real_path"] = str(d.get("file_path") or "").rsplit("#p", 1)[0]
                    out.append(d)
                return out
            except Exception:
                return []
            finally:
                conn.close()

    def search_vault_fts(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        tokens = [
            t.lower()
            for t in "".join(c if c.isalnum() else " " for c in (query or "")).split()
            if len(t) >= 2 and t.lower() not in self._SEARCH_STOPWORDS
        ]
        if not tokens:
            return []
        fts_q = " OR ".join(f'"{t}"' for t in tokens[:8])
        eff_limit = _clamp_limit(limit, default=12, maximum=500)
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT d.id, d.folder_id, d.file_path, d.file_name, d.page_num, snippet(vault_docs_fts, 2, '\ue000ARIA_HL_S\ue001', '\ue000ARIA_HL_E\ue001', '…', 24) AS snippet "
                    "FROM vault_docs_fts f JOIN vault_docs d ON d.id = f.doc_id "
                    "WHERE vault_docs_fts MATCH ? ORDER BY bm25(vault_docs_fts) LIMIT ?",
                    (fts_q, eff_limit),
                ).fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    safe_snip = self._escape_fts_snippet(d.get("snippet", ""))
                    d["snippet"] = safe_snip
                    d["excerpt"] = safe_snip
                    d["real_path"] = str(d.get("file_path") or "").rsplit("#p", 1)[0]
                    out.append(d)
                return out
            except Exception:
                return []
            finally:
                conn.close()

    def get_vault_docs_by_ids(self, doc_ids: list[str]) -> list[dict[str, Any]]:
        ids = [str(x).strip() for x in (doc_ids or []) if str(x).strip()][:5]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT id, file_name, file_path, page_num, content FROM vault_docs WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
            return [dict(r) for r in rows]

    # ── Local Tasks & Reminders ───────────────────────────────────────────────

    def add_todo(self, title: str, due_at: float = 0.0, project_id: str = "", conversation_id: str = "") -> dict[str, Any]:
        tid = f"todo-{uuid.uuid4().hex[:8]}"
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO todo_items(id, title, due_at, completed, project_id, conversation_id, created_at) VALUES (?, ?, ?, 0, ?, ?, ?)",
                (tid, (title or "").strip()[:240], float(due_at or 0.0), project_id, conversation_id, now),
            )
            row = conn.execute("SELECT * FROM todo_items WHERE id = ?", (tid,)).fetchone()
            return dict(row) if row else {"id": tid, "title": title, "completed": False}

    def list_todos(self, project_id: str = "", include_completed: bool = True) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            sql = "SELECT * FROM todo_items"
            where: list[str] = []
            params: list[Any] = []
            if project_id:
                where.append("project_id = ?")
                params.append(project_id)
            if not include_completed:
                where.append("completed = 0")
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY completed ASC, CASE WHEN due_at > 0 THEN 0 ELSE 1 END, due_at ASC, created_at DESC LIMIT 120"
            rows = conn.execute(sql, params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["completed"] = bool(d.get("completed", 0))
                out.append(d)
            return out

    def toggle_todo(self, todo_id: str, completed: bool) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE todo_items SET completed = ? WHERE id = ?", (1 if completed else 0, todo_id))
            return cur.rowcount > 0

    def delete_todo(self, todo_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM todo_items WHERE id = ?", (todo_id,))
            return cur.rowcount > 0

    # ── Scoped File Undo Journal ──────────────────────────────────────────────

    def log_file_op(
        self,
        op_type: str,
        source_path: str,
        target_path: str = "",
        backup_path: str = "",
        reversible: bool = False,
        detail: str = "",
    ) -> str:
        oid = f"op-{uuid.uuid4().hex[:8]}"
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO undo_journal(id, op_type, source_path, target_path, backup_path, reversible, detail, undone, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (oid, op_type[:32], source_path[:500], target_path[:500], backup_path[:500], 1 if reversible else 0, detail[:300], time.time()),
            )
            conn.execute("DELETE FROM undo_journal WHERE id NOT IN (SELECT id FROM undo_journal ORDER BY created_at DESC LIMIT 80)")
        return oid

    def list_file_ops(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM undo_journal ORDER BY created_at DESC LIMIT ?", (_clamp_limit(limit, default=30, maximum=500),)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["reversible"] = bool(d.get("reversible", 0))
                d["undone"] = bool(d.get("undone", 0))
                out.append(d)
            return out

    def get_file_op(self, op_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM undo_journal WHERE id = ?", (op_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["reversible"] = bool(d.get("reversible", 0))
            d["undone"] = bool(d.get("undone", 0))
            return d

    def mark_file_op_undone(self, op_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE undo_journal SET undone = 1 WHERE id = ?", (op_id,))
            return cur.rowcount > 0

    # ── Template Library Persistence (Phase 2) ─────────────────────────────────

    def save_template(
        self,
        *,
        name: str,
        doc_type: str,
        file_path: str,
        blueprint: dict[str, Any],
        design_dna: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        template_mode: str = "",
        tpl_id: str | None = None,
    ) -> str:
        tid = tpl_id or f"tpl-{uuid.uuid4().hex[:8]}"
        now = time.time()
        clean_name = str(name or Path(file_path).stem).strip()[:120] or "Template"
        clean_type = str(doc_type or Path(file_path).suffix.lstrip(".")).lower().strip()
        bp_json = json.dumps(blueprint or {}, ensure_ascii=False)
        dna_json = json.dumps(design_dna or (blueprint or {}).get("design_dna") or {}, ensure_ascii=False)
        tags_json = json.dumps(list(tags or (blueprint or {}).get("tags") or []), ensure_ascii=False)
        tmode = template_mode or str((blueprint or {}).get("template_mode") or "")
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO templates(id, name, doc_type, template_mode, file_path, blueprint_json, design_dna_json, tags_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "name=excluded.name, doc_type=excluded.doc_type, template_mode=excluded.template_mode, "
                "file_path=excluded.file_path, blueprint_json=excluded.blueprint_json, "
                "design_dna_json=excluded.design_dna_json, tags_json=excluded.tags_json, updated_at=excluded.updated_at",
                (tid, clean_name, clean_type, tmode, str(file_path), bp_json, dna_json, tags_json, now, now),
            )
        return tid

    @staticmethod
    def _decode_template_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for col, fallback in (("blueprint_json", {}), ("design_dna_json", {}), ("tags_json", [])):
            try:
                d[col.replace("_json", "")] = json.loads(d.pop(col) or json.dumps(fallback))
            except Exception:
                d[col.replace("_json", "")] = fallback
        return d

    def list_templates(self, doc_type: str = "") -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if doc_type:
                rows = conn.execute(
                    "SELECT * FROM templates WHERE doc_type = ? ORDER BY updated_at DESC LIMIT 60",
                    (doc_type.lower().strip(),),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM templates ORDER BY updated_at DESC LIMIT 60").fetchall()
        return [self._decode_template_row(r) for r in rows]

    def get_template(self, tpl_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM templates WHERE id = ?", (tpl_id,)).fetchone()
        return self._decode_template_row(row) if row else None

    def get_template_by_name(self, name_or_id: str, doc_type: str = "") -> dict[str, Any] | None:
        q = str(name_or_id or "").strip()
        if not q:
            return None
        with self._lock, self._connect() as conn:
            if doc_type:
                row = conn.execute(
                    "SELECT * FROM templates WHERE (id = ? OR LOWER(name) = LOWER(?)) AND doc_type = ? LIMIT 1",
                    (q, q, doc_type.lower().strip()),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM templates WHERE id = ? OR LOWER(name) = LOWER(?) LIMIT 1",
                    (q, q),
                ).fetchone()
            if not row and len(q) >= 3:
                sql = "SELECT * FROM templates WHERE LOWER(name) LIKE LOWER(?) ESCAPE '\\'"
                params: list[Any] = [f"%{_escape_like(q)}%"]
                if doc_type:
                    sql += " AND doc_type = ?"
                    params.append(doc_type.lower().strip())
                sql += " ORDER BY updated_at DESC LIMIT 1"
                row = conn.execute(sql, tuple(params)).fetchone()
        return self._decode_template_row(row) if row else None

    def delete_template(self, tpl_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM templates WHERE id = ?", (tpl_id,))
            return cur.rowcount > 0

    # ── Mobile Companion Paired Devices (Phase 3) ─────────────────────────────

    def register_paired_device(
        self,
        *,
        device_name: str,
        user_agent: str,
        token_hash: str,
        raw_token: str,
        pairing_method: str = "qr_code",
        expires_at: float = 0.0,
    ) -> str:
        did = f"dev-{uuid.uuid4().hex[:8]}"
        now = time.time()
        eff_exp = float(expires_at) if expires_at and float(expires_at) > 0 else (now + 365 * 86400)
        enc = dpapi_protect(raw_token)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO paired_devices(id, device_name, user_agent, token_hash, token_dpapi, pairing_method, revoked, last_seen_at, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (did, device_name[:80], user_agent[:200], token_hash, enc, pairing_method[:32], now, now, eff_exp),
            )
        return did

    def verify_paired_device_token(self, token_hash: str) -> dict[str, Any] | None:
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id, device_name, user_agent, pairing_method, revoked, last_seen_at, created_at, COALESCE(expires_at, 0) AS expires_at "
                "FROM paired_devices WHERE token_hash = ? AND revoked = 0 LIMIT 1",
                (token_hash,),
            ).fetchone()
            if not row:
                return None
            exp = float(row["expires_at"] or 0.0)
            if exp <= 0.0:
                exp = float(row["created_at"] or now) + 365 * 86400
            if now > exp:
                return None
            conn.execute("UPDATE paired_devices SET last_seen_at = ? WHERE id = ?", (now, row["id"]))
            d = dict(row)
            d["revoked"] = bool(d.get("revoked", 0))
            return d

    def list_paired_devices(self, include_revoked: bool = False) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            sql = (
                "SELECT id, device_name, user_agent, pairing_method, revoked, last_seen_at, created_at, COALESCE(expires_at, 0) AS expires_at "
                "FROM paired_devices "
                + ("" if include_revoked else "WHERE revoked = 0 ")
                + "ORDER BY COALESCE(last_seen_at, created_at) DESC, created_at DESC LIMIT 40"
            )
            rows = conn.execute(sql).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["revoked"] = bool(d.get("revoked", 0))
            out.append(d)
        return out

    def revoke_paired_device(self, device_id: str) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT token_dpapi FROM paired_devices WHERE id = ?", (device_id,)).fetchone()
            if not row:
                return None
            conn.execute("UPDATE paired_devices SET revoked = 1, token_dpapi = '' WHERE id = ?", (device_id,))
        try:
            return dpapi_unprotect(row["token_dpapi"]) or ""
        except Exception:
            return ""

    def revoke_all_paired_devices(self) -> list[str]:
        """Revoke all active paired mobile devices immediately and return tokens for redaction cleanup."""
        revoked_tokens: list[str] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT token_dpapi FROM paired_devices WHERE revoked = 0").fetchall()
            if rows:
                conn.execute("UPDATE paired_devices SET revoked = 1, token_dpapi = '' WHERE revoked = 0")
        for r in rows:
            try:
                tok = dpapi_unprotect(r["token_dpapi"]) or ""
                if tok:
                    revoked_tokens.append(tok)
            except Exception:
                pass
        return revoked_tokens

    def get_all_paired_tokens_for_redaction(self) -> list[str]:
        vals: list[str] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT token_dpapi FROM paired_devices WHERE revoked = 0").fetchall()
        for r in rows:
            try:
                tok = dpapi_unprotect(r["token_dpapi"])
                if tok:
                    vals.append(tok)
            except Exception:
                pass
        return vals

    # ── Background Task Queue (Phase 4) ───────────────────────────────────────

    @staticmethod
    def _decode_queued_task_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        raw_p = d.pop("payload_json", "{}") or "{}"
        try:
            parsed = json.loads(raw_p)
            d["payload"] = parsed if isinstance(parsed, dict) else {}
        except Exception:
            d["payload"] = {}
        return d

    def get_message_conversation_id(self, message_id: int) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT conversation_id FROM messages WHERE id = ?", (int(message_id),)).fetchone()
            return str(row["conversation_id"]) if row else None

    def enqueue_task(
        self,
        command: str,
        *,
        conversation_id: str = "",
        project_id: str = "",
        response_mode: str = "auto",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        qid = f"q-{uuid.uuid4().hex[:8]}"
        now = time.time()
        payload_s = json.dumps(payload if isinstance(payload, dict) else {})
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO queued_tasks(id, command, conversation_id, project_id, response_mode, status, created_at, payload_json) "
                "VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)",
                (qid, command[:2000], conversation_id[:64], project_id[:64], response_mode[:32], now, payload_s),
            )
            row = conn.execute("SELECT * FROM queued_tasks WHERE id = ?", (qid,)).fetchone()
        return self._decode_queued_task_row(row) if row else {"id": qid, "command": command, "status": "queued", "payload": payload or {}}

    def list_queued_tasks(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM queued_tasks ORDER BY created_at DESC LIMIT ?", (_clamp_limit(limit, default=40, maximum=500),)).fetchall()
        return [self._decode_queued_task_row(r) for r in rows]

    def pop_next_queued_task(self) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM queued_tasks WHERE status = 'queued' ORDER BY created_at ASC LIMIT 1").fetchone()
            if not row:
                return None
            cur = conn.execute(
                "UPDATE queued_tasks SET status = 'running', started_at = ? WHERE id = ? AND status = 'queued'",
                (time.time(), row["id"]),
            )
            if cur.rowcount != 1:
                return None
            d = self._decode_queued_task_row(row)
            d["status"] = "running"
            return d

    def complete_queued_task(self, qid: str, *, status: str, result_summary: str = "", error: str = "") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE queued_tasks SET status = ?, result_summary = ?, error = ?, completed_at = ? WHERE id = ?",
                (status[:32], result_summary[:1000], error[:600], time.time(), qid),
            )

    def cancel_queued_task(self, qid: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE queued_tasks SET status = 'cancelled', completed_at = ? WHERE id = ? AND status = 'queued'", (time.time(), qid))
            return cur.rowcount > 0

    # ── Scheduled Routines (Phase 4) ──────────────────────────────────────────

    def create_schedule(self, *, routine_id: str, name: str, interval_minutes: int = 60, run_on_battery: bool = False, require_idle: bool = True, enabled: bool = True) -> dict[str, Any]:
        sid = f"sch-{uuid.uuid4().hex[:8]}"
        now = time.time()
        iv = max(1, int(interval_minutes or 60))
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO scheduled_routines(id, routine_id, name, interval_minutes, run_on_battery, require_idle, enabled, next_run_at, last_run_at, last_status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'pending', ?)",
                (sid, routine_id, name[:80], iv, 1 if run_on_battery else 0, 1 if require_idle else 0, 1 if enabled else 0, now + iv * 60, now),
            )
            row = conn.execute("SELECT * FROM scheduled_routines WHERE id = ?", (sid,)).fetchone()
        d = dict(row)
        d["run_on_battery"] = bool(d.get("run_on_battery", 0))
        d["require_idle"] = bool(d.get("require_idle", 0))
        d["enabled"] = bool(d.get("enabled", 0))
        return d

    def list_schedules(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM scheduled_routines ORDER BY created_at DESC LIMIT 50").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["run_on_battery"] = bool(d.get("run_on_battery", 0))
            d["require_idle"] = bool(d.get("require_idle", 0))
            d["enabled"] = bool(d.get("enabled", 0))
            out.append(d)
        return out

    def update_schedule_state(self, sid: str, *, last_status: str, next_run_at: float | None = None, enabled: bool | None = None) -> None:
        with self._lock, self._connect() as conn:
            if enabled is not None:
                conn.execute("UPDATE scheduled_routines SET enabled = ? WHERE id = ?", (1 if enabled else 0, sid))
            if next_run_at is not None:
                conn.execute("UPDATE scheduled_routines SET last_status = ?, last_run_at = ?, next_run_at = ? WHERE id = ?", (last_status[:120], time.time(), next_run_at, sid))
            elif last_status:
                conn.execute("UPDATE scheduled_routines SET last_status = ? WHERE id = ?", (last_status[:120], sid))

    def delete_schedule(self, sid: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM scheduled_routines WHERE id = ?", (sid,))
            return cur.rowcount > 0

    # ── Opt-In Local MCP Server Registry (Phase 4) ────────────────────────────

    def save_mcp_server(self, *, name: str, command: str, args: list[str] | None = None, env: dict[str, str] | None = None, enabled: bool = False, trust_level: str = "ask") -> dict[str, Any]:
        mid = f"mcp-{uuid.uuid4().hex[:8]}"
        now = time.time()
        clean_name = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in name.strip().lower())[:40] or "server"
        env_dict = dict(env or {})
        env_raw = json.dumps(env_dict)
        env_enc = dpapi_protect(env_raw) if env_raw else "{}"
        try:
            from safety.secrets import register_runtime_secret
            for ev in env_dict.values():
                if ev and len(str(ev).strip()) >= 6:
                    register_runtime_secret(str(ev).strip())
        except Exception:
            pass
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO mcp_servers(id, name, command, args_json, env_json, enabled, trust_level, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET command=excluded.command, args_json=excluded.args_json, env_json=excluded.env_json, enabled=excluded.enabled, trust_level=excluded.trust_level, updated_at=excluded.updated_at",
                (mid, clean_name, command.strip(), json.dumps(list(args or [])), env_enc, 1 if enabled else 0, trust_level, now, now),
            )
            row = conn.execute("SELECT * FROM mcp_servers WHERE name = ?", (clean_name,)).fetchone()
        return self._decode_mcp_row(row)

    @staticmethod
    def _decode_mcp_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["enabled"] = bool(d.get("enabled", 0))
        try:
            d["args"] = json.loads(d.pop("args_json") or "[]")
        except Exception:
            d["args"] = []
        raw_env = str(d.pop("env_json", "") or "{}")
        if raw_env.startswith(("dpapi:", "b64:")):
            raw_env = dpapi_unprotect(raw_env) or "{}"
        try:
            parsed_env = json.loads(raw_env)
            d["env"] = parsed_env if isinstance(parsed_env, dict) else {}
        except Exception:
            d["env"] = {}
        try:
            from safety.secrets import register_runtime_secret
            for ev in d["env"].values():
                if ev and len(str(ev).strip()) >= 6:
                    register_runtime_secret(str(ev).strip())
        except Exception:
            pass
        return d

    def list_mcp_servers(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM mcp_servers ORDER BY name").fetchall()
        return [self._decode_mcp_row(r) for r in rows]

    def delete_mcp_server(self, server_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM mcp_servers WHERE id = ? OR name = ?", (server_id, server_id))
            return cur.rowcount > 0

    # ── Task Graph Persistence & Environment Hint Memory ("Learn Your Laptop") ─

    def save_task_graph(self, task_id: str, task_graph: dict[str, Any]) -> None:
        if not task_id:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO tasks(id, command, status, created_at) VALUES (?, '', 'EXECUTING', ?)",
                (task_id, time.time()),
            )
            conn.execute(
                "UPDATE tasks SET task_graph_json = ? WHERE id = ?",
                (redact_sensitive(json.dumps(task_graph or {}, default=str, ensure_ascii=False)), task_id),
            )

    def save_env_hint(
        self,
        category: str,
        hint_key: str,
        hint_text: str,
        *,
        metadata: dict[str, Any] | None = None,
        confidence: float = 0.85,
    ) -> str:
        cat = str(category or "general").strip().lower()[:40]
        hkey = str(hint_key or "").strip().lower()[:120]
        htext = redact_sensitive(str(hint_text or "").strip())[:360]
        if not hkey or not htext:
            return ""
        now = time.time()
        hid = f"eh-{uuid.uuid5(uuid.NAMESPACE_OID, f'{cat}:{hkey}').hex[:10]}"
        meta_s = redact_sensitive(json.dumps(metadata or {}, default=str, ensure_ascii=False))[:1200]
        conf = max(0.1, min(1.0, float(confidence or 0.8)))
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO env_hints(id, category, hint_key, hint_text, metadata_json, confidence, use_count, last_used_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(category, hint_key) DO UPDATE SET
                    hint_text = excluded.hint_text,
                    metadata_json = excluded.metadata_json,
                    confidence = MIN(1.0, MAX(env_hints.confidence, excluded.confidence)),
                    use_count = env_hints.use_count + 1,
                    last_used_at = excluded.last_used_at
                """,
                (hid, cat, hkey, htext, meta_s, conf, now, now),
            )
        return hid

    def get_relevant_env_hints(self, query: str = "", *, category: str = "", limit: int = 4) -> list[dict[str, Any]]:
        q_tokens = {
            t.lower()
            for t in re.findall(r"[A-Za-z0-9_.\-]{3,}", str(query or ""))
            if t.lower() not in {"the", "and", "for", "with", "from", "into", "this", "that", "open", "run", "save"}
        }
        with self._lock, self._connect() as conn:
            if category:
                rows = conn.execute(
                    "SELECT * FROM env_hints WHERE category = ? ORDER BY confidence DESC, last_used_at DESC LIMIT 60",
                    (category.strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM env_hints ORDER BY confidence DESC, last_used_at DESC LIMIT 80"
                ).fetchall()
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            d = dict(r)
            try:
                d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
            except Exception:
                d["metadata"] = {}
            blob = f"{d.get('category', '')} {d.get('hint_key', '')} {d.get('hint_text', '')}".lower()
            overlap = sum(1 for tk in q_tokens if tk in blob)
            if q_tokens and overlap == 0:
                continue
            score = (overlap * 2.5) + float(d.get("confidence", 0.8) or 0.8) + min(1.0, float(d.get("use_count", 1) or 1) * 0.08)
            scored.append((score, d))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [d for _, d in scored[:max(1, int(limit or 4))]]

    # ── Verified Lesson Memory ("Error -> Fix" Cross-Run Improvement, 0 VRAM) ─

    MAX_LESSONS = 200

    @staticmethod
    def _normalize_lesson_sig(error_sig: str, error_pattern: str) -> str:
        raw = str(error_sig or error_pattern or "").strip().lower()
        slug = re.sub(r"[^a-z0-9_]+", "_", raw).strip("_")
        return (slug or "lesson")[:96]

    def record_lesson(
        self,
        domain: str,
        error_pattern: str,
        fix_rule: str,
        *,
        error_sig: str = "",
        example_context: str = "",
        confidence: float = 0.85,
    ) -> str:
        """Persist a verified, redacted error->fix rule (deduped and bounded at MAX_LESSONS)."""
        dom = re.sub(r"[^a-z0-9_]+", "_", str(domain or "general").strip().lower()).strip("_")[:32] or "general"
        err_p = redact_sensitive(re.sub(r"\s+", " ", str(error_pattern or "").strip()))[:200]
        fix_r = redact_sensitive(re.sub(r"\s+", " ", str(fix_rule or "").strip()))[:260]
        if not err_p or not fix_r:
            return ""
        sig = self._normalize_lesson_sig(error_sig, err_p)
        ex_ctx = redact_sensitive(re.sub(r"\s+", " ", str(example_context or "").strip()))[:180]
        conf = max(0.1, min(1.0, float(confidence or 0.85)))
        now = time.time()
        lid = f"ls-{uuid.uuid5(uuid.NAMESPACE_OID, f'{dom}:{sig}').hex[:10]}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO lessons(id, domain, error_sig, error_pattern, fix_rule, example_context, confidence, verified_count, hit_count, last_used_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?)
                ON CONFLICT(domain, error_sig) DO UPDATE SET
                    error_pattern = excluded.error_pattern,
                    fix_rule = excluded.fix_rule,
                    example_context = CASE WHEN excluded.example_context != '' THEN excluded.example_context ELSE lessons.example_context END,
                    confidence = MIN(1.0, MAX(lessons.confidence, excluded.confidence) + 0.02),
                    verified_count = lessons.verified_count + 1,
                    last_used_at = excluded.last_used_at
                """,
                (lid, dom, sig, err_p, fix_r, ex_ctx, conf, now, now),
            )
            cnt = conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0]
            if cnt > self.MAX_LESSONS:
                excess = int(cnt - self.MAX_LESSONS)
                conn.execute(
                    """
                    DELETE FROM lessons WHERE id IN (
                        SELECT id FROM lessons ORDER BY confidence ASC, verified_count ASC, last_used_at ASC LIMIT ?
                    )
                    """,
                    (excess,),
                )
        return lid

    def get_relevant_lessons(
        self,
        query: str = "",
        *,
        domain: str = "",
        limit: int = 3,
        bump_hit: bool = False,
    ) -> list[dict[str, Any]]:
        """Retrieve ranked verified lessons matching domain/query keywords (0 VRAM, read-only by default)."""
        dom = re.sub(r"[^a-z0-9_]+", "_", str(domain or "").strip().lower()).strip("_")[:32]
        q_tokens = {
            t.lower()
            for t in re.findall(r"[A-Za-z0-9_\\.\-]{3,}", str(query or ""))
            if t.lower() not in {
                "the", "and", "for", "with", "from", "into", "this", "that",
                "create", "make", "write", "give", "about", "using", "notes", "please",
            }
        }
        with self._lock, self._connect() as conn:
            if dom:
                rows = conn.execute(
                    "SELECT * FROM lessons WHERE domain = ? OR domain = 'general' ORDER BY confidence DESC, verified_count DESC, last_used_at DESC LIMIT ?",
                    (dom, self.MAX_LESSONS),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM lessons ORDER BY confidence DESC, verified_count DESC, last_used_at DESC LIMIT ?",
                    (self.MAX_LESSONS,),
                ).fetchall()
        scored: list[tuple[float, dict[str, Any]]] = []
        q_res = [(tk, re.compile(rf"\b{re.escape(tk)}\b")) for tk in q_tokens]
        for r in rows:
            d = dict(r)
            blob = f"{d.get('domain', '')} {d.get('error_sig', '')} {d.get('error_pattern', '')} {d.get('fix_rule', '')} {d.get('example_context', '')}".lower()
            overlap = sum(1 for _, rx in q_res if rx.search(blob))
            dom_bonus = 1.5 if (dom and d.get("domain") == dom) else 0.0
            if q_tokens and overlap == 0 and dom_bonus == 0.0:
                continue
            # When scoped to a specific domain with a query, still include high-confidence verified domain rules
            if dom and q_tokens and overlap == 0 and float(d.get("verified_count", 1) or 1) < 2:
                continue
            score = (
                (overlap * 2.5)
                + dom_bonus
                + float(d.get("confidence", 0.85) or 0.85)
                + min(1.0, float(d.get("verified_count", 1) or 1) * 0.12)
            )
            scored.append((score, d))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        selected = [d for _, d in scored[:max(1, int(limit or 3))]]
        if bump_hit and selected:
            now = time.time()
            with self._lock, self._connect() as conn:
                conn.executemany(
                    "UPDATE lessons SET hit_count = hit_count + 1, last_used_at = ? WHERE id = ?",
                    [(now, item["id"]) for item in selected],
                )
        return selected

    def format_lessons_block(
        self,
        query: str = "",
        *,
        domain: str = "",
        limit: int = 3,
        max_chars: int = 420,
        bump_hit: bool = False,
    ) -> str:
        """Render a compact user-prompt block of verified lessons (never modifies static system prompts)."""
        items = self.get_relevant_lessons(query=query, domain=domain, limit=limit, bump_hit=bump_hit)
        if not items:
            return ""
        lines: list[str] = ["[VERIFIED LESSONS FROM PRIOR RUNS — APPLY IF RELEVANT]"]
        used = len(lines[0])
        for it in items:
            rule = str(it.get("fix_rule") or "").strip()
            if not rule:
                continue
            entry = f"- Avoid {str(it.get('error_pattern') or '')[:80]}: {rule}"
            if used + len(entry) + 1 > max_chars and len(lines) > 1:
                break
            if len(entry) > max_chars - 60:
                entry = entry[: max(40, max_chars - 60)].rstrip() + "…"
            lines.append(entry)
            used += len(entry) + 1
        return "\n".join(lines) if len(lines) > 1 else ""

    def count_lessons(self) -> int:
        with self._lock, self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0])


db = AriaDatabase()

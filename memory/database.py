"""
ARIA — SQLite + FTS5 Persistent Memory & DPAPI Credential Store (v5.0)
Stores preferences, task history, conversation summaries, personal memories,
artifacts, reusable workflows, and redacted audit events with FTS5 keyword search.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import json
import os
import sqlite3
import threading
import time
import uuid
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


def dpapi_protect(plaintext: str) -> str:
    """Encrypt sensitive string using current Windows user's DPAPI credentials."""
    if not plaintext:
        return ""
    if os.name != "nt":
        return base64.b64encode(plaintext.encode("utf-8")).decode("ascii")
    try:
        raw = plaintext.encode("utf-8")
        in_blob = _DATA_BLOB(len(raw), ctypes.create_string_buffer(raw, len(raw)))
        out_blob = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(in_blob), "ARIA_SECRET", None, None, None, 0, ctypes.byref(out_blob)
        )
        if not ok:
            return ""
        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return ""


def dpapi_unprotect(encoded: str) -> str:
    """Decrypt DPAPI-protected string."""
    if not encoded:
        return ""
    if not encoded.startswith("dpapi:"):
        return encoded
    if os.name != "nt":
        return ""
    try:
        raw = base64.b64decode(encoded[6:])
        in_blob = _DATA_BLOB(len(raw), ctypes.create_string_buffer(raw, len(raw)))
        out_blob = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
        )
        if not ok:
            return ""
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return ""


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
    "global_shortcut": "ctrl+shift+space",
    "onboarding_completed": False,
    "installed_packs": [],
}


class AriaDatabase:
    """Thread-safe SQLite + FTS5 persistent store for ARIA."""

    def __init__(self, db_path: Path = DB_FILE) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self._migrate_legacy_files()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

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

                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    command TEXT NOT NULL,
                    status TEXT NOT NULL,
                    profile TEXT DEFAULT 'balanced',
                    model TEXT DEFAULT '',
                    plan_json TEXT DEFAULT '[]',
                    summary TEXT DEFAULT '',
                    final_output TEXT DEFAULT '',
                    error TEXT DEFAULT '',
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
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    attachments_json TEXT DEFAULT '[]',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    task_id TEXT DEFAULT '',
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
                    command, summary, final_output, content='tasks', content_rowid='rowid'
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
                    INSERT INTO tasks_fts(rowid, command, summary, final_output)
                    VALUES (new.rowid, new.command, new.summary, new.final_output);
                END;
                CREATE TRIGGER IF NOT EXISTS tasks_ad AFTER DELETE ON tasks BEGIN
                    INSERT INTO tasks_fts(tasks_fts, rowid, command, summary, final_output)
                    VALUES ('delete', old.rowid, old.command, old.summary, old.final_output);
                END;
                CREATE TRIGGER IF NOT EXISTS tasks_au AFTER UPDATE ON tasks BEGIN
                    INSERT INTO tasks_fts(tasks_fts, rowid, command, summary, final_output)
                    VALUES ('delete', old.rowid, old.command, old.summary, old.final_output);
                    INSERT INTO tasks_fts(rowid, command, summary, final_output)
                    VALUES (new.rowid, new.command, new.summary, new.final_output);
                END;
                """
            )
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
                            elif k != "model" or v not in ("llava", "llava:latest"):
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

    def get_secret(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT ciphertext FROM secrets WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            return dpapi_unprotect(row["ciphertext"]) or default

    # ── Conversation Messages ─────────────────────────────────────────────────

    def add_message(self, role: str, content: str, session_id: str = "default", attachments: list | None = None) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO messages(session_id, role, content, attachments_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (session_id, role, content, json.dumps(attachments or []), time.time()),
            )
            return int(cur.lastrowid)

    def get_recent_messages(self, limit: int = 12, session_id: str = "default") -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, role, content, attachments_json, created_at FROM messages "
                "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
            out = []
            for r in reversed(rows):
                out.append({
                    "id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "attachments": json.loads(r["attachments_json"] or "[]"),
                    "created_at": r["created_at"],
                })
            return out

    def clear_messages(self, session_id: str = "default") -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))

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
    ) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks(id, command, status, profile, model, plan_json, summary, final_output, error, duration_ms, created_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status = excluded.status,
                    plan_json = excluded.plan_json,
                    summary = excluded.summary,
                    final_output = excluded.final_output,
                    error = excluded.error,
                    duration_ms = excluded.duration_ms,
                    completed_at = excluded.completed_at
                """,
                (
                    task_id,
                    command,
                    status,
                    profile,
                    model,
                    json.dumps(plan or []),
                    summary,
                    final_output,
                    error,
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
                "INSERT OR IGNORE INTO tasks(id, command, status, created_at) VALUES (?, '', 'running', ?)",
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
                    redact_sensitive(json.dumps(params, default=str)[:4000]),
                    1 if success else 0,
                    output[:4000],
                    error[:2000],
                    duration_ms,
                    json.dumps(verification or {}),
                ),
            )

    def get_recent_tasks(self, limit: int = 40) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, command, status, profile, model, summary, final_output, error, duration_ms, created_at, completed_at "
                "FROM tasks WHERE TRIM(command) != '' ORDER BY created_at DESC LIMIT ?",
                (limit,),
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
    ) -> dict:
        p = Path(file_path).resolve()
        size = p.stat().st_size if p.exists() else 0
        art_id = uuid.uuid5(uuid.NAMESPACE_URL, str(p).lower()).hex[:12]
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO artifacts(id, task_id, name, file_path, artifact_type, size_bytes, verified, verification_summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    task_id = excluded.task_id,
                    size_bytes = excluded.size_bytes,
                    verified = excluded.verified,
                    verification_summary = excluded.verification_summary,
                    created_at = excluded.created_at
                """,
                (art_id, task_id, p.name, str(p), artifact_type, size, 1 if verified else 0, verification_summary, now),
            )
        return {
            "id": art_id,
            "task_id": task_id,
            "name": p.name,
            "file_path": str(p),
            "artifact_type": artifact_type,
            "size_bytes": size,
            "verified": verified,
            "verification_summary": verification_summary,
            "created_at": now,
        }

    def list_artifacts(self, query: str = "", limit: int = 100) -> list[dict]:
        with self._lock, self._connect() as conn:
            if query.strip():
                like = f"%{query.strip()}%"
                rows = conn.execute(
                    "SELECT * FROM artifacts WHERE name LIKE ? OR file_path LIKE ? ORDER BY created_at DESC LIMIT ?",
                    (like, like, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM artifacts ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            items = []
            for r in rows:
                d = dict(r)
                d["exists"] = Path(d["file_path"]).exists()
                items.append(d)
            return items

    def delete_artifact_record(self, artifact_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM artifacts WHERE id = ?", (artifact_id,))
            return cur.rowcount > 0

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
            rows = conn.execute("SELECT * FROM memories ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def search_relevant_context(self, query: str, limit: int = 5) -> list[dict]:
        """Selective FTS5 keyword retrieval without passing the whole database to the LLM."""
        tokens = [t for t in "".join(c if c.isalnum() else " " for c in query).split() if len(t) >= 3]
        if not tokens:
            return []
        fts_query = " OR ".join(f'"{t}"' for t in tokens[:8])
        results: list[dict] = []
        with self._lock, self._connect() as conn:
            try:
                rows = conn.execute(
                    "SELECT m.id, m.category, m.key, m.content FROM memories_fts f "
                    "JOIN memories m ON m.id = f.rowid WHERE memories_fts MATCH ? LIMIT ?",
                    (fts_query, limit),
                ).fetchall()
                results.extend(dict(r) for r in rows)
            except Exception:
                pass
        return results

    def get_selective_prompt_context(self, current_command: str) -> str:
        """Build a compact, token-efficient context snippet from relevant memories + last 3 turns."""
        parts: list[str] = []
        relevant = self.search_relevant_context(current_command, limit=4)
        if relevant:
            mem_lines = [f"- [{m['category']}] {m['key']}: {m['content'][:220]}" for m in relevant]
            parts.append("SAVED PERSONAL MEMORY:\n" + "\n".join(mem_lines))

        recent_msgs = self.get_recent_messages(limit=4)
        if recent_msgs:
            msg_lines = [f"{m['role'].upper()}: {m['content'][:260]}" for m in recent_msgs]
            parts.append("RECENT CONVERSATION:\n" + "\n".join(msg_lines))

        return "\n\n".join(parts)

    def export_memory_bundle(self) -> dict:
        return {
            "exported_at": time.time(),
            "preferences": self.get_all_prefs(),
            "memories": self.list_memories(500),
            "workflows": self.list_workflows(),
            "tasks": self.get_recent_tasks(100),
            "artifacts": self.list_artifacts(limit=200),
        }

    def clear_all_memories(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM memories")
            conn.execute("DELETE FROM messages")

    # ── Workflows ─────────────────────────────────────────────────────────────

    def list_workflows(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM workflows ORDER BY usage_count DESC, created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def save_workflow(self, name: str, description: str, command_template: str) -> dict:
        wf_id = f"wf-{uuid.uuid4().hex[:8]}"
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO workflows(id, name, description, command_template, usage_count, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (wf_id, name.strip(), description.strip(), command_template.strip(), now),
            )
        return {"id": wf_id, "name": name, "description": description, "command_template": command_template}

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
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]


db = AriaDatabase()

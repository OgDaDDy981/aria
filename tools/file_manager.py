"""
ARIA — File Manager & Safe Directory Organizer (v5.0)
Supports CRUD, PDF extraction, archives, duplicate detection, metadata inspection,
and two-phase directory organization (preview plan -> approved execution -> verification).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from config import APP_DATA_DIR, ARTIFACTS_DIR, DESKTOP_DIR, DOCUMENTS_DIR, DOWNLOADS_DIR, ROLLBACK_DIR, TEMP_DIR, WORKSPACE_DIR
from core.lifecycle import lifecycle_manager
from safety.rollback import make_rollback_backup, record_file_op, write_rollback_manifest
import safety.security as _sec_mod
from safety.security import Sandbox, SideEffectCategory
from tools.registry import ToolResult

_UNDO_BACKUP_DIR = ROLLBACK_DIR
_SKIP_SCAN_DIRS = frozenset({".venv", "venv", "node_modules", ".git", "__pycache__", ".pytest_cache"})
_MAX_ZIP_FILES = 1000
_MAX_ZIP_UNCOMPRESSED_BYTES = 250 * 1024 * 1024  # 250 MB
_MAX_ZIP_RATIO = 100.0


def _record_undo_op(
    op_type: str,
    source_path: str,
    target_path: str = "",
    backup_path: str = "",
    reversible: bool = False,
    detail: str = "",
) -> None:
    record_file_op(
        op_type=op_type,
        source_path=source_path,
        target_path=target_path,
        backup_path=backup_path,
        reversible=reversible,
        detail=detail,
    )


def _make_undo_backup(src: Path) -> str:
    return make_rollback_backup(src)


def _send_to_recycle_bin(target: Path) -> tuple[bool, str]:
    """Move a file or directory to the Windows Recycle Bin cleanly instead of permanent wipe."""
    try:
        import send2trash  # type: ignore

        send2trash.send2trash(str(target))
        if not target.exists():
            return True, "recycle_bin_send2trash"
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _SHFILEOPSTRUCTW(ctypes.Structure):
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR),
                    ("fFlags", wintypes.WORD),
                    ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR),
                ]

            FO_DELETE = 3
            FOF_SILENT = 0x0004
            FOF_NOCONFIRMATION = 0x0010
            FOF_ALLOWUNDO = 0x0040
            FOF_NOERRORUI = 0x0400
            op = _SHFILEOPSTRUCTW()
            op.wFunc = FO_DELETE
            op.pFrom = str(target.resolve()) + "\0\0"
            op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
            rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
            if rc == 0 and not op.fAnyOperationsAborted and not target.exists():
                return True, "recycle_bin_shell32"
        except Exception:
            pass
    return False, ""


def _backup_small_directory(src_dir: Path, max_bytes: int = 50 * 1024 * 1024) -> str:
    """Create a rollback copy of a directory if total size is <= max_bytes."""
    try:
        total = 0
        for item in src_dir.rglob("*"):
            if item.is_file():
                total += item.stat().st_size
                if total > max_bytes:
                    return ""
        ROLLBACK_DIR.mkdir(parents=True, exist_ok=True)
        bak_dir = ROLLBACK_DIR / f"dir_{uuid.uuid4().hex[:10]}_{src_dir.name}"
        shutil.copytree(src_dir, bak_dir, symlinks=False)
        return str(bak_dir)
    except Exception:
        return ""

CATEGORY_MAP = {
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt"},
    "Spreadsheets": {".xlsx", ".xls", ".csv", ".ods"},
    "Presentations": {".pptx", ".ppt", ".odp"},
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Code": {".py", ".c", ".cpp", ".h", ".hpp", ".js", ".ts", ".html", ".css", ".json", ".yaml", ".yml", ".sql"},
    "Installers": {".exe", ".msi", ".msix"},
    "Audio_Video": {".mp3", ".wav", ".flac", ".mp4", ".mkv", ".mov", ".avi"},
}


def _categorize_extension(ext: str) -> str:
    ext = ext.lower()
    for cat, exts in CATEGORY_MAP.items():
        if ext in exts:
            return cat
    return "Other"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class FileManagerTool:
    DESCRIPTION = "Manage/search local files: read, write, list, search, copy, move, rename, delete, mkdir, archive, organize."
    CAPABILITIES = [
        "file_create", "file_read", "pdf_read", "list_dir", "search_files",
        "copy_move_rename_delete", "duplicates_hash", "archive_zip", "two_phase_organize",
    ]
    SIDE_EFFECTS = "filesystem_mutations_within_sandbox"
    VERIFICATION_CAPABILITIES = ["sha256_hash", "byte_size", "exists_check"]
    SAFE_TO_RETRY = False
    ACTION_SPECS = {
        "read": {"summary": "Read text file", "required_params": ["filename"], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "read_pdf": {"summary": "Extract text from PDF", "required_params": ["filename"], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "list": {"summary": "List directory", "required_params": [], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "search": {"summary": "Fast local file search (uses Everything es.exe index)", "required_params": [], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "find": {"summary": "Fast local file lookup (uses Everything es.exe index)", "required_params": [], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "exists": {"summary": "Check path exists", "any_of_params": [["filename", "directory"]], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "inspect": {"summary": "Inspect file metadata", "any_of_params": [["filename", "directory"]], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "duplicates": {"summary": "Find duplicate files by SHA-256", "required_params": [], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "organize_preview": {"summary": "Preview file organization plan", "required_params": [], "effect_category": SideEffectCategory.READ_ONLY, "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "create": {"summary": "Create or overwrite text file", "required_params": ["filename"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_write", "risk_level": "medium", "permission_level": "auto", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "write": {"summary": "Write text file", "required_params": ["filename"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_write", "risk_level": "medium", "permission_level": "auto", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "copy": {"summary": "Copy file", "required_params": ["filename", "destination"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_write", "risk_level": "medium", "permission_level": "auto", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "move": {"summary": "Move file", "required_params": ["filename", "destination"], "effect_category": SideEffectCategory.FILE_MOVE, "side_effects": "local_file_move", "risk_level": "medium", "permission_level": "auto", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "rename": {"summary": "Rename file", "required_params": ["filename", "destination"], "effect_category": SideEffectCategory.FILE_MOVE, "side_effects": "local_file_move", "risk_level": "medium", "permission_level": "auto", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "delete": {"summary": "Delete file", "required_params": ["filename"], "effect_category": SideEffectCategory.FILE_DELETE, "side_effects": "local_file_delete", "risk_level": "high", "permission_level": "ask", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "mkdir": {"summary": "Create directory", "any_of_params": [["directory", "filename"]], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_dir_create", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
        "archive_create": {"summary": "Create zip archive", "any_of_params": [["directory", "filename"]], "required_params": ["destination"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_write", "risk_level": "medium", "permission_level": "auto", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "archive_extract": {"summary": "Extract zip archive", "required_params": ["filename"], "effect_category": SideEffectCategory.FILE_WRITE, "side_effects": "local_file_write", "risk_level": "medium", "permission_level": "auto", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
        "organize_apply": {"summary": "Apply file organization moves", "required_params": [], "effect_category": SideEffectCategory.FILE_MOVE, "side_effects": "local_file_move", "risk_level": "medium", "permission_level": "ask", "safe_to_retry": False, "idempotency": "non_idempotent_observe_first"},
    }
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["operation"],
        "properties": {
            "operation": {
                "type": "string",
                "enum": [
                    "create", "write", "read", "read_pdf", "list", "search", "find",
                    "exists", "copy", "move", "rename", "delete", "mkdir",
                    "inspect", "duplicates", "archive_create", "archive_extract",
                    "organize_preview", "organize_apply",
                ],
                "description": "File operation.",
            },
            "filename": {"type": "string", "description": "Target file path."},
            "destination": {"type": "string", "description": "Destination path."},
            "directory": {"type": "string", "description": "Target folder (Downloads, Documents, workspace)."},
            "content": {"type": "string", "description": "Text content to write."},
            "query": {"type": "string", "description": "Filename/extension filter."},
            "plan": {"type": "array", "description": "Move list [{src, dst}] for organize_apply."},
        },
    }

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox
        self._pending_org_plans: dict[str, list[dict[str, str]]] = {}

    def execute(self, params: dict[str, Any]) -> ToolResult:
        op = str(params.get("operation", "list")).lower().strip()
        dispatch = {
            "create": self._create,
            "write": self._create,
            "read": self._read,
            "read_pdf": self._read_pdf,
            "list": self._list,
            "search": self._search,
            "find": self._search,
            "exists": self._exists,
            "copy": self._copy,
            "move": self._move,
            "rename": self._move,
            "delete": self._delete,
            "mkdir": self._mkdir,
            "inspect": self._inspect,
            "duplicates": self._duplicates,
            "archive_create": self._archive_create,
            "archive_extract": self._archive_extract,
            "organize_preview": self._organize_preview,
            "organize_apply": self._organize_apply,
        }
        handler = dispatch.get(op)
        if not handler:
            return ToolResult(success=False, error=f"Unsupported file operation: '{op}'")
        return handler(params)

    def _safe_path(self, raw_path: str, op: str, default_dir: Path | None = None) -> Path | ToolResult:
        raw = str(raw_path or "").strip().strip("'\"")
        if not raw:
            return ToolResult(success=False, error=f"No path provided for '{op}'")
        if raw.startswith(("\\\\", "//")):
            return ToolResult(success=False, error=f"Network/UNC path rejected for '{op}': {raw}")
        cand = Path(raw).expanduser()
        parts = cand.parts
        if parts and not cand.is_absolute():
            first = parts[0].lower()
            alias_map = {
                "documents": _sec_mod.DOCUMENTS_DIR,
                "my documents": _sec_mod.DOCUMENTS_DIR,
                "doc": _sec_mod.DOCUMENTS_DIR,
                "docs": _sec_mod.DOCUMENTS_DIR,
                "downloads": _sec_mod.DOWNLOADS_DIR,
                "my downloads": _sec_mod.DOWNLOADS_DIR,
                "download": _sec_mod.DOWNLOADS_DIR,
                "desktop": _sec_mod.DESKTOP_DIR,
                "my desktop": _sec_mod.DESKTOP_DIR,
                "workspace": _sec_mod.WORKSPACE_DIR,
                "artifacts": _sec_mod.ARTIFACTS_DIR,
            }
            if first in alias_map:
                cand = alias_map[first] / Path(*parts[1:])
        if not cand.is_absolute():
            cand = (default_dir or _sec_mod.WORKSPACE_DIR) / cand
        cand_resolved = cand.resolve()
        ok_raw, reason_raw = self.sandbox.validate_path(str(cand_resolved), op)
        if not ok_raw:
            return ToolResult(success=False, error=reason_raw)
        p = self.sandbox.resolve_safe_path(str(cand_resolved), default_dir=default_dir)
        ok, reason = self.sandbox.validate_path(str(p), op)
        if not ok:
            return ToolResult(success=False, error=reason)
        return p

    def _resolve_param_path(self, params: dict[str, Any], op: str, *, key: str = "filename") -> Path | ToolResult:
        """Resolve `filename` respecting an explicit `directory` parameter when `filename` is relative."""
        filename = str(params.get(key) or "").strip()
        dir_raw = str(params.get("directory") or "").strip()
        default_dir: Path | None = None
        if dir_raw:
            cand_raw = filename.strip("'\"")
            if not cand_raw:
                return self._safe_path(dir_raw, op)
            if not Path(cand_raw).expanduser().is_absolute():
                resolved_dir = self._safe_path(dir_raw, op)
                if isinstance(resolved_dir, ToolResult):
                    return resolved_dir
                default_dir = resolved_dir
        return self._safe_path(filename, op, default_dir=default_dir)

    def _create(self, params: dict[str, Any]) -> ToolResult:
        filename = params.get("filename", "")
        raw_content = params.get("content")
        content = "" if raw_content is None else str(raw_content)
        p = self._resolve_param_path(params, "create")
        if isinstance(p, ToolResult):
            return p
        try:
            existed = p.exists() and p.is_file()
            bak = _make_undo_backup(p) if existed else ""
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            written = p.read_text(encoding="utf-8")
            _record_undo_op(
                "overwrite" if existed else "create",
                str(p),
                backup_path=bak,
                reversible=(not existed) or bool(bak),
                detail=f"{'Overwrote' if existed else 'Created'} {p.name}",
            )
            role = "modified_artifact" if existed else "created_artifact"
            return ToolResult(
                success=True,
                output=f"Created and verified '{p}' ({len(written)} chars, {p.stat().st_size} bytes).",
                data={"file_path": str(p), "filename": p.name, "size": p.stat().st_size, "exists": True, "overwritten": existed, "source_role": role},
                verified=True,
                verification_summary=f"Verified file on disk ({p.stat().st_size} bytes).",
                source_role=role,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create '{p}': {e}")

    def _read(self, params: dict[str, Any]) -> ToolResult:
        filename = params.get("filename", "")
        if filename.lower().endswith(".pdf"):
            return self._read_pdf(params)
        p = self._resolve_param_path(params, "read")
        if isinstance(p, ToolResult):
            return p
        if not p.exists() or not p.is_file():
            return ToolResult(success=False, error=f"File not found: {p}")
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            preview = text[:12000] + (f"\n\n[... Truncated ({len(text)} chars total) ...]" if len(text) > 12000 else "")
            return ToolResult(
                success=True,
                output=preview,
                data={"content": text, "file_path": str(p), "size": p.stat().st_size, "source_role": "input_source", "operation": "read"},
                verified=True,
                source_role="input_source",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to read '{p}': {e}")

    def _read_pdf(self, params: dict[str, Any]) -> ToolResult:
        filename = params.get("filename", "")
        p = self._resolve_param_path(params, "read_pdf")
        if isinstance(p, ToolResult):
            return p
        if not p.exists() or not p.is_file():
            return ToolResult(success=False, error=f"PDF file not found: {p}")
        try:
            import pypdf
            reader = pypdf.PdfReader(str(p))
            num_pages = len(reader.pages)
            parts = []
            for idx, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    parts.append(f"--- Page {idx} ---\n{txt}")
            full_text = "\n\n".join(parts)
            if not full_text:
                return ToolResult(
                    success=False,
                    error=f"PDF '{p.name}' ({num_pages} pages) contains no extractable text (possibly scanned image-only PDF).",
                    data={"pages": num_pages, "file_path": str(p), "empty_text": True, "source_role": "input_source", "operation": "read_pdf"},
                    source_role="input_source",
                )
            preview = full_text[:10000] + (f"\n\n[... Truncated ({len(full_text)} chars total) ...]" if len(full_text) > 10000 else "")
            return ToolResult(
                success=True,
                output=f"Extracted text from {p.name} ({num_pages} pages):\n\n{preview}",
                data={"content": full_text, "pages": num_pages, "file_path": str(p), "source_role": "input_source", "operation": "read_pdf"},
                verified=True,
                source_role="input_source",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to read PDF '{p}': {e}")

    def _list(self, params: dict[str, Any]) -> ToolResult:
        subdir = params.get("directory", "") or params.get("filename", "")
        if subdir:
            p = self._safe_path(subdir, "list")
            if isinstance(p, ToolResult):
                return p
        else:
            p = WORKSPACE_DIR
            ok, reason = self.sandbox.validate_path(str(p), "list")
            if not ok:
                return ToolResult(success=False, error=reason)
        if not p.exists() or not p.is_dir():
            return ToolResult(success=False, error=f"Directory not found: {p}")

        entries = []
        file_items = []
        for item in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            try:
                if item.is_dir():
                    entries.append(f"[DIR]  {item.name}/")
                else:
                    sz = item.stat().st_size
                    entries.append(f"[FILE] {item.name} ({sz:,} bytes)")
                file_items.append(str(item))
            except OSError:
                continue
        return ToolResult(
            success=True,
            output="\n".join(entries) if entries else "(empty directory)",
            data={"directory": str(p), "items": file_items, "count": len(entries)},
            verified=True,
        )

    @staticmethod
    def _find_everything_es_binary() -> str | None:
        """Detect Voidtools Everything CLI (`es.exe`) cleanly without throwing."""
        for name in ("es.exe", "es"):
            found = shutil.which(name)
            if found:
                return found
        if os.name == "nt":
            winapps = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "es.exe"
            candidates = [
                winapps,
                Path(r"C:\Program Files\Everything\es.exe"),
                Path(r"C:\Program Files (x86)\Everything\es.exe"),
            ]
            for cand in candidates:
                try:
                    if cand.is_file():
                        return str(cand)
                except OSError:
                    continue
        return None

    @staticmethod
    def _find_everything_gui_binary(es_bin: str | None = None) -> str | None:
        """Locate Voidtools Everything GUI/service user-mode binary (`Everything.exe`)."""
        for name in ("Everything.exe", "everything.exe"):
            found = shutil.which(name)
            if found:
                return found
        if es_bin:
            try:
                sib = Path(es_bin).resolve().parent / "Everything.exe"
                if sib.is_file():
                    return str(sib)
            except OSError:
                pass
        if os.name == "nt":
            candidates = [
                Path(r"C:\Program Files\Everything\Everything.exe"),
                Path(r"C:\Program Files (x86)\Everything\Everything.exe"),
                Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Everything" / "Everything.exe",
            ]
            for cand in candidates:
                try:
                    if cand.is_file():
                        return str(cand)
                except OSError:
                    continue
        return None

    @staticmethod
    def _is_es_ipc_ready(es_bin: str) -> bool:
        """Check cleanly whether Everything IPC is currently reachable via `es.exe`."""
        try:
            proc = subprocess.run(
                [es_bin, "-n", "1", "*"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1.2,
                shell=False,
                creationflags=(0x08000000 if os.name == "nt" else 0),
            )
            return proc.returncode == 0
        except Exception:
            return False

    def ensure_everything_ready(self, *, es_bin: str | None = None, wait_timeout_s: float = 2.5) -> bool:
        """Lazily start user-mode Everything on demand with lock/ownership tracking without harming external instances."""
        if not lifecycle_manager.everything_enabled or lifecycle_manager.is_shutting_down:
            return False
        es_exe = es_bin or self._find_everything_es_binary()
        if not es_exe:
            return False

        def _detect() -> dict[str, Any]:
            if self._is_es_ipc_ready(es_exe):
                owned = lifecycle_manager.is_owned_everything_alive()
                ext_pid = 0
                if not owned:
                    try:
                        import psutil  # type: ignore
                        for p in psutil.process_iter(["pid", "name", "exe"]):
                            pname = (p.info.get("name") or "").lower()
                            if pname == "everything.exe":
                                ext_pid = int(p.info["pid"])
                                break
                    except Exception:
                        pass
                    lifecycle_manager.register_external_service(
                        "everything",
                        "external-everything-ipc",
                        pid=ext_pid,
                        detail=es_exe,
                    )
                return {"ready": True, "owned": owned, "reused": not owned}
            return {"ready": False}

        def _start() -> dict[str, Any]:
            if not lifecycle_manager.manage_everything_lifecycle:
                return {"ready": False, "error": "manage_everything_lifecycle disabled"}
            gui_exe = self._find_everything_gui_binary(es_exe)
            if not gui_exe:
                return {"ready": False, "error": "Everything.exe binary not found"}
            try:
                proc = subprocess.Popen(
                    [gui_exe, "-startup", "-first-instance"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=(0x08000000 if os.name == "nt" else 0),
                    shell=False,
                )
            except Exception as exc:
                return {"ready": False, "error": str(exc)}

            lifecycle_manager.record_owned_everything(
                int(getattr(proc, "pid", 0) or 0),
                exe_path=str(gui_exe),
                proc_obj=proc,
            )
            deadline = time.monotonic() + min(2.5, max(0.3, float(wait_timeout_s or 2.5)))
            while time.monotonic() < deadline:
                if lifecycle_manager.is_shutting_down:
                    lifecycle_manager.stop_owned_everything(timeout_s=1.2)
                    return {"ready": False, "aborted_on_shutdown": True}
                if self._is_es_ipc_ready(es_exe):
                    if proc.poll() is not None:
                        # Existing/service Everything answered first; we do not own that external IPC
                        lifecycle_manager.unregister_process(proc.pid, shutdown_status="exited_race_lost", cleanup_succeeded=True)
                        lifecycle_manager.everything_started_by_aria = False
                        lifecycle_manager.everything_pid = 0
                        return _detect()
                    return {"ready": True, "owned": True, "reused": False, "pid": proc.pid}
                if proc.poll() is not None:
                    lifecycle_manager.unregister_process(proc.pid, shutdown_status="exited_early", cleanup_succeeded=True)
                    lifecycle_manager.everything_started_by_aria = False
                    lifecycle_manager.everything_pid = 0
                    return {"ready": False, "error": f"Everything exited early (code {proc.returncode})"}
                time.sleep(0.15)
            ready_now = self._is_es_ipc_ready(es_exe)
            return {"ready": ready_now, "owned": lifecycle_manager.is_owned_everything_alive()}

        res = lifecycle_manager.ensure_dependency(
            "everything",
            _detect,
            _start,
            optional=True,
            retries=0,
            on_abort=lambda: lifecycle_manager.stop_owned_everything(timeout_s=1.2),
        )
        return bool(res.get("ready"))

    @staticmethod
    def _sanitize_es_query(raw: str) -> str:
        """Strip control chars, shell metacharacters, and leading dashes for safe argv passing."""
        cleaned = re.sub(r"[\x00-\x1f\x7f\"'`|;&><$]+", " ", str(raw or "")).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        while cleaned.startswith("-"):
            cleaned = cleaned[1:].lstrip()
        return cleaned[:160]

    def _search_via_es(self, query: str, roots: list[Path], *, limit: int = 30) -> tuple[bool, list[str]]:
        """Execute <10ms indexed NTFS search via Voidtools `es.exe` (strict shell=False list argv)."""
        if not lifecycle_manager.everything_enabled:
            return False, []
        es_bin = self._find_everything_es_binary()
        if not es_bin:
            return False, []
        safe_q = self._sanitize_es_query(query)
        if not safe_q:
            return False, []
        safe_roots = [r for r in roots if r.exists()]
        if not safe_roots:
            return False, []
        cmd_base = [es_bin, "-n", str(limit), "-sort", "dm", "-full-path-and-name", safe_q]
        resolved_roots = [r.resolve() for r in safe_roots]

        def _query_all_roots() -> tuple[bool, list[str]]:
            out_paths: list[str] = []
            ok_any = False
            # Query es.exe scoped per root (1-4 roots, <10ms each) so global matches don't crowd out target folders
            for rt in resolved_roots:
                cmd = [*cmd_base, "-path", str(rt)]
                try:
                    proc = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=3.5,
                        shell=False,
                        creationflags=(0x08000000 if os.name == "nt" else 0),
                    )
                except Exception:
                    continue
                if proc.returncode != 0:
                    continue
                ok_any = True
                raw_out = (proc.stdout or "").strip()
                if not raw_out:
                    continue
                if raw_out.startswith("[") or raw_out.startswith("{"):
                    try:
                        parsed = json.loads(raw_out)
                        items = parsed.get("results", parsed.get("items", [])) if isinstance(parsed, dict) else parsed
                        if isinstance(items, list):
                            for item in items:
                                if isinstance(item, str):
                                    out_paths.append(item)
                                elif isinstance(item, dict):
                                    fp = item.get("full_path") or item.get("path") or item.get("name")
                                    if fp:
                                        out_paths.append(str(fp))
                    except Exception:
                        out_paths.extend(ln.strip() for ln in raw_out.splitlines() if ln.strip())
                else:
                    out_paths.extend(ln.strip() for ln in raw_out.splitlines() if ln.strip())
            return ok_any, out_paths

        with lifecycle_manager.dependency_lease("everything", owner="es_search"):
            any_es_ok, raw_paths = _query_all_roots()
            if not any_es_ok and lifecycle_manager.manage_everything_lifecycle:
                if self.ensure_everything_ready(es_bin=es_bin, wait_timeout_s=2.5):
                    any_es_ok, raw_paths = _query_all_roots()

        if not any_es_ok:
            return False, []

        matches: list[str] = []
        seen_matches: set[str] = set()
        for cand in raw_paths:
            p = Path(cand)
            if not p.is_file():
                continue
            ok, _ = self.sandbox.validate_path(str(p), "search")
            if not ok:
                continue
            try:
                rp = p.resolve()
                if not any(rp == r or r in rp.parents for r in resolved_roots):
                    continue
                key_p = str(rp).lower()
            except OSError:
                continue
            if key_p in seen_matches:
                continue
            seen_matches.add(key_p)
            matches.append(str(p))
            if len(matches) >= limit:
                break
        return True, matches

    def _search_via_scandir(self, query: str, roots: list[Path], *, limit: int = 30) -> list[str]:
        """Fast Python `os.scandir` recursive fallback when Everything `es.exe` is unavailable."""
        q_low = (query or "").lower().strip()
        matches: list[str] = []
        for root in roots:
            if not root.exists():
                continue
            ok, _ = self.sandbox.validate_path(str(root), "search")
            if not ok:
                continue
            stack = [str(root)]
            while stack and len(matches) < limit:
                cur_dir = stack.pop()
                try:
                    with os.scandir(cur_dir) as it:
                        for entry in it:
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    if entry.name.lower() not in _SKIP_SCAN_DIRS:
                                        stack.append(entry.path)
                                elif entry.is_file(follow_symlinks=False):
                                    if not q_low or q_low in entry.name.lower():
                                        matches.append(entry.path)
                                        if len(matches) >= limit:
                                            break
                            except OSError:
                                continue
                except OSError:
                    continue
        return matches

    def _search(self, params: dict[str, Any]) -> ToolResult:
        raw_query = str(params.get("query") or params.get("filename") or "").strip()
        query = raw_query.lower()
        directory = str(params.get("directory") or "").strip()
        if directory:
            resolved_dir = self._safe_path(directory, "search")
            if isinstance(resolved_dir, ToolResult):
                return resolved_dir
            roots = [resolved_dir]
        else:
            roots = [DOWNLOADS_DIR, DOCUMENTS_DIR, WORKSPACE_DIR, DESKTOP_DIR]

        used_es = False
        es_ok, matches = self._search_via_es(raw_query, roots, limit=30)
        if es_ok:
            used_es = True
        else:
            matches = self._search_via_scandir(query, roots, limit=30)

        if not matches:
            return ToolResult(success=False, error=f"No files matching '{query}' found.")
        engine_label = "es.exe" if used_es else "os.scandir"
        return ToolResult(
            success=True,
            output=f"Found {len(matches)} matching file(s) via {engine_label}:\n" + "\n".join(f"- {m}" for m in matches),
            data={"files": matches, "first_match": matches[0], "engine": engine_label},
            verified=True,
        )

    def _exists(self, params: dict[str, Any]) -> ToolResult:
        p = self._resolve_param_path(params, "exists")
        if isinstance(p, ToolResult):
            return p
        exists = p.exists()
        size = p.stat().st_size if exists and p.is_file() else 0
        return ToolResult(
            success=exists,
            output=f"Verified exists: {p} ({size:,} bytes)" if exists else f"Does not exist: {p}",
            data={"exists": exists, "file_path": str(p), "is_dir": p.is_dir() if exists else False, "size": size, "source_role": "read_only"},
            verified=exists,
            source_role="read_only",
        )

    def _copy(self, params: dict[str, Any]) -> ToolResult:
        src = self._safe_path(params.get("filename", ""), "copy")
        if isinstance(src, ToolResult):
            return src
        dst = self._safe_path(params.get("destination", ""), "copy")
        if isinstance(dst, ToolResult):
            return dst
        if not src.exists():
            return ToolResult(success=False, error=f"Source not found: {src}")
        if dst.is_dir():
            dst = dst / src.name
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            bak = _make_undo_backup(dst) if (dst.exists() and dst.is_file() and dst.resolve() != src.resolve()) else ""
            shutil.copy2(src, dst)
            verified = dst.exists() and dst.stat().st_size == src.stat().st_size
            if verified:
                _record_undo_op("copy", str(src), target_path=str(dst), backup_path=bak, reversible=True, detail=f"Copied {src.name} to {dst}")
            return ToolResult(
                success=verified,
                output=f"Copied {src} -> {dst} ({dst.stat().st_size:,} bytes)",
                data={"src": str(src), "dst": str(dst)},
                verified=verified,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Copy failed: {e}")

    def _move(self, params: dict[str, Any]) -> ToolResult:
        src = self._safe_path(params.get("filename", ""), "move")
        if isinstance(src, ToolResult):
            return src
        dst = self._safe_path(params.get("destination", ""), "move")
        if isinstance(dst, ToolResult):
            return dst
        if not src.exists():
            return ToolResult(success=False, error=f"Source not found: {src}")
        if dst.is_dir():
            dst = dst / src.name
        try:
            orig_size = src.stat().st_size if src.is_file() else 0
            dst.parent.mkdir(parents=True, exist_ok=True)
            bak = _make_undo_backup(dst) if (dst.exists() and dst.is_file() and dst.resolve() != src.resolve()) else ""
            shutil.move(str(src), str(dst))
            verified = dst.exists() and not src.exists()
            if verified:
                _record_undo_op("move", str(src), target_path=str(dst), backup_path=bak, reversible=True, detail=f"Moved {src.name} -> {dst}")
            return ToolResult(
                success=verified,
                output=f"Moved {src} -> {dst}",
                data={"src": str(src), "dst": str(dst), "size": orig_size},
                verified=verified,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Move failed: {e}")

    def _delete(self, params: dict[str, Any]) -> ToolResult:
        p = self._safe_path(params.get("filename", "") or params.get("directory", ""), "delete")
        if isinstance(p, ToolResult):
            return p
        if not p.exists():
            return ToolResult(success=False, error=f"Not found: {p}")
        p_res = p.resolve()
        protected_roots = {
            r.resolve() for r in (
                WORKSPACE_DIR, DOCUMENTS_DIR, DOWNLOADS_DIR, DESKTOP_DIR,
                ARTIFACTS_DIR, TEMP_DIR, Path.home(),
                _sec_mod.WORKSPACE_DIR, _sec_mod.DOCUMENTS_DIR, _sec_mod.DOWNLOADS_DIR,
                _sec_mod.DESKTOP_DIR, _sec_mod.ARTIFACTS_DIR,
            )
        }
        if p_res in protected_roots or p_res == p_res.parent:
            return ToolResult(success=False, error=f"Refusing to delete protected root directory: {p_res}")
        try:
            recycled, recycle_via = _send_to_recycle_bin(p)
            bak = ""
            if not recycled:
                if p.is_dir():
                    bak = _backup_small_directory(p)
                    shutil.rmtree(p)
                else:
                    bak = _make_undo_backup(p)
                    p.unlink()
            if not p.exists():
                detail = f"Deleted {p.name}"
                if recycled:
                    detail += f" (moved to Recycle Bin via {recycle_via})"
                elif bak:
                    detail += " (rollback backup kept)"
                else:
                    detail += " (no backup for large directory/file)"
                _record_undo_op(
                    "delete",
                    str(p),
                    backup_path=bak,
                    reversible=(recycled or bool(bak)),
                    detail=detail,
                )
            return ToolResult(
                success=not p.exists(),
                output=(f"Moved to Recycle Bin: {p}" if recycled else f"Deleted: {p}"),
                data={"file_path": str(p), "recycled": recycled, "backup_path": bak},
                verified=not p.exists(),
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Delete failed: {e}")

    def _mkdir(self, params: dict[str, Any]) -> ToolResult:
        p = self._safe_path(params.get("directory") or params.get("filename", ""), "mkdir")
        if isinstance(p, ToolResult):
            return p
        try:
            p.mkdir(parents=True, exist_ok=True)
            return ToolResult(success=p.is_dir(), output=f"Created directory: {p}", data={"directory": str(p)}, verified=p.is_dir())
        except Exception as e:
            return ToolResult(success=False, error=f"mkdir failed: {e}")

    def _inspect(self, params: dict[str, Any]) -> ToolResult:
        p = self._resolve_param_path(params, "inspect")
        if isinstance(p, ToolResult):
            return p
        if not p.exists():
            return ToolResult(success=False, error=f"Path not found: {p}")
        st = p.stat()
        info: dict[str, Any] = {
            "path": str(p),
            "name": p.name,
            "is_dir": p.is_dir(),
            "size_bytes": st.st_size,
            "modified_ts": st.st_mtime,
        }
        if p.is_file():
            info["extension"] = p.suffix.lower()
            info["sha256"] = _sha256_file(p)
        else:
            children = list(p.iterdir())
            info["item_count"] = len(children)
        return ToolResult(
            success=True,
            output="\n".join(f"{k}: {v}" for k, v in info.items()),
            data=info,
            verified=True,
        )

    def _duplicates(self, params: dict[str, Any]) -> ToolResult:
        target = params.get("directory") or params.get("filename") or ""
        if target:
            p = self._safe_path(target, "duplicates")
            if isinstance(p, ToolResult):
                return p
        else:
            p = DOWNLOADS_DIR
            ok, reason = self.sandbox.validate_path(str(p), "duplicates")
            if not ok:
                return ToolResult(success=False, error=reason)
        if not p.is_dir():
            return ToolResult(success=False, error=f"Directory not found: {p}")

        by_size: dict[int, list[Path]] = defaultdict(list)
        for item in p.rglob("*"):
            if item.is_file():
                try:
                    sz = item.stat().st_size
                    if sz > 0:
                        by_size[sz].append(item)
                except OSError:
                    pass

        by_hash: dict[str, list[str]] = defaultdict(list)
        for sz, paths in by_size.items():
            if len(paths) < 2:
                continue
            for fp in paths:
                try:
                    by_hash[_sha256_file(fp)].append(str(fp))
                except OSError:
                    pass

        dups = [group for group in by_hash.values() if len(group) > 1]
        if not dups:
            return ToolResult(success=True, output=f"No duplicate files found in {p}.", data={"groups": []}, verified=True)

        lines = [f"Found {len(dups)} duplicate file group(s) in {p}:"]
        for idx, g in enumerate(dups, 1):
            lines.append(f"Group {idx}:")
            for f in g:
                lines.append(f"  - {f}")
        return ToolResult(success=True, output="\n".join(lines), data={"groups": dups}, verified=True)

    def _archive_create(self, params: dict[str, Any]) -> ToolResult:
        src = self._safe_path(params.get("directory") or params.get("filename", ""), "archive_create")
        if isinstance(src, ToolResult):
            return src
        dst_raw = params.get("destination") or f"{src.name}.zip"
        dst = self._safe_path(dst_raw, "archive_create")
        if isinstance(dst, ToolResult):
            return dst
        if not src.exists():
            return ToolResult(success=False, error=f"Source not found: {src}")
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            file_count = 0
            with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                if src.is_file():
                    rp = src.resolve()
                    ok_item, reason_item = self.sandbox.validate_path(str(rp), "read")
                    if not ok_item:
                        return ToolResult(success=False, error=reason_item)
                    zf.write(rp, src.name)
                    file_count = 1
                else:
                    src_resolved = src.resolve()
                    for item in src.rglob("*"):
                        if item.is_file():
                            rp = item.resolve()
                            try:
                                rp.relative_to(src_resolved)
                            except ValueError:
                                return ToolResult(success=False, error=f"Blocked symlink escaping archive source: {item.name}")
                            ok_item, reason_item = self.sandbox.validate_path(str(rp), "read")
                            if not ok_item:
                                return ToolResult(success=False, error=reason_item)
                            zf.write(rp, item.relative_to(src))
                            file_count += 1
            return ToolResult(
                success=dst.exists(),
                output=f"Created zip archive {dst} ({file_count} file(s), {dst.stat().st_size:,} bytes)",
                data={"file_path": str(dst), "files_archived": file_count, "size": dst.stat().st_size, "source_role": "created_artifact"},
                verified=dst.exists(),
                source_role="created_artifact",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Archive creation failed: {e}")

    def _archive_extract(self, params: dict[str, Any]) -> ToolResult:
        src = self._safe_path(params.get("filename", ""), "archive_extract")
        if isinstance(src, ToolResult):
            return src
        dst_raw = params.get("destination") or params.get("directory") or str(src.parent / src.stem)
        dst = self._safe_path(dst_raw, "archive_extract")
        if isinstance(dst, ToolResult):
            return dst
        if not src.exists():
            return ToolResult(success=False, error=f"Archive not found: {src}")
        try:
            dst.mkdir(parents=True, exist_ok=True)
            dst_resolved = dst.resolve()
            extracted = []
            total_uncompressed = 0
            with zipfile.ZipFile(src, "r") as zf:
                members = zf.infolist()
                if len(members) > _MAX_ZIP_FILES:
                    return ToolResult(success=False, error=f"Archive exceeds maximum allowed file count ({_MAX_ZIP_FILES}).")
                for member in members:
                    if ((member.external_attr >> 16) & 0o170000) == 0o120000:
                        return ToolResult(success=False, error=f"Zip symlink entry blocked: {member.filename}")
                    if member.file_size > _MAX_ZIP_UNCOMPRESSED_BYTES:
                        return ToolResult(success=False, error=f"Zip-bomb protection blocked oversized entry: {member.filename}")
                    total_uncompressed += max(0, int(member.file_size))
                    if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                        return ToolResult(success=False, error="Zip-bomb protection blocked archive exceeding 250 MB uncompressed limit.")
                    comp_sz = max(1, int(member.compress_size))
                    if member.file_size > 1024 and (float(member.file_size) / float(comp_sz)) > _MAX_ZIP_RATIO:
                        return ToolResult(success=False, error=f"Zip-bomb protection blocked high compression ratio entry: {member.filename}")
                    target = (dst_resolved / member.filename).resolve()
                    try:
                        target.relative_to(dst_resolved)  # Blocks zip-slip path traversal
                    except ValueError:
                        return ToolResult(success=False, error=f"Zip-slip path traversal blocked: {member.filename}")
                actual_total = 0
                for member in members:
                    target = (dst_resolved / member.filename).resolve()
                    if member.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    entry_bytes = 0
                    comp_sz = max(1, int(member.compress_size))
                    with zf.open(member, "r") as zsrc, open(target, "wb") as zdst:
                        while True:
                            chunk = zsrc.read(65536)
                            if not chunk:
                                break
                            entry_bytes += len(chunk)
                            actual_total += len(chunk)
                            if entry_bytes > _MAX_ZIP_UNCOMPRESSED_BYTES or actual_total > _MAX_ZIP_UNCOMPRESSED_BYTES:
                                zdst.close()
                                target.unlink(missing_ok=True)
                                return ToolResult(success=False, error="Zip-bomb protection aborted extraction exceeding 250 MB.")
                            if entry_bytes > 1024 and (float(entry_bytes) / float(comp_sz)) > _MAX_ZIP_RATIO:
                                zdst.close()
                                target.unlink(missing_ok=True)
                                return ToolResult(success=False, error=f"Zip-bomb protection aborted spoofing entry '{member.filename}' (actual ratio exceeded {_MAX_ZIP_RATIO:.0f}x).")
                            zdst.write(chunk)
                    extracted.append(str(target))
            return ToolResult(
                success=True,
                output=f"Extracted {len(extracted)} file(s) to {dst_resolved}",
                data={"destination": str(dst_resolved), "extracted_files": extracted[:50], "count": len(extracted)},
                verified=True,
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Archive extraction failed: {e}")

    def _build_organization_plan(self, target_dir: Path) -> list[dict[str, Any]]:
        moves: list[dict[str, Any]] = []
        used_targets: set[Path] = set()
        for item in sorted(target_dir.iterdir(), key=lambda p: p.name.lower()):
            if not item.is_file():
                continue
            category = _categorize_extension(item.suffix)
            dest_dir = target_dir / category
            dest = dest_dir / item.name
            counter = 1
            while (dest.exists() and dest != item) or dest in used_targets:
                dest = dest_dir / f"{item.stem}_{counter}{item.suffix}"
                counter += 1
            used_targets.add(dest)
            moves.append({
                "src": str(item),
                "dst": str(dest),
                "category": category,
                "name": item.name,
                "size": item.stat().st_size,
            })
        return moves

    def _organize_preview(self, params: dict[str, Any]) -> ToolResult:
        raw_dir = params.get("directory") or params.get("filename") or "Downloads"
        target_dir = self._safe_path(raw_dir, "organize_preview")
        if isinstance(target_dir, ToolResult):
            return target_dir
        if not target_dir.is_dir():
            return ToolResult(success=False, error=f"Directory not found: {target_dir}")

        moves = self._build_organization_plan(target_dir)
        if not moves:
            return ToolResult(
                success=True,
                output=f"No top-level loose files to organize inside {target_dir}.",
                data={"directory": str(target_dir), "moves": [], "count": 0},
                verified=True,
            )

        plan_id = uuid.uuid4().hex[:8]
        self._pending_org_plans[plan_id] = moves

        by_cat: dict[str, int] = defaultdict(int)
        for m in moves:
            by_cat[m["category"]] += 1

        summary_lines = [f"Proposed organization plan ({plan_id}) for {target_dir} ({len(moves)} file(s)):"]
        for cat, cnt in sorted(by_cat.items()):
            summary_lines.append(f"  - {cat}/ : {cnt} file(s)")
        summary_lines.append("Sample moves:")
        for m in moves[:15]:
            summary_lines.append(f"  * {m['name']} -> {m['category']}/{Path(m['dst']).name}")
        if len(moves) > 15:
            summary_lines.append(f"  ... and {len(moves) - 15} more")

        return ToolResult(
            success=True,
            output="\n".join(summary_lines),
            data={"plan_id": plan_id, "directory": str(target_dir), "moves": moves, "count": len(moves), "categories": dict(by_cat)},
            verified=True,
        )

    def _organize_apply(self, params: dict[str, Any]) -> ToolResult:
        raw_dir = params.get("directory") or params.get("filename") or "Downloads"
        target_dir = self._safe_path(raw_dir, "organize_apply")
        if isinstance(target_dir, ToolResult):
            return target_dir
        if not target_dir.is_dir():
            return ToolResult(success=False, error=f"Directory not found: {target_dir}")

        plan = params.get("plan")
        if not plan:
            plan = self._build_organization_plan(target_dir)

        if not plan:
            return ToolResult(success=True, output=f"Directory {target_dir} already organized (0 loose files).", data={"moved": 0}, verified=True)

        moved: list[dict[str, Any]] = []
        errors: list[str] = []
        total_bytes_before = sum(Path(m["src"]).stat().st_size for m in plan if Path(m["src"]).exists())

        for m in plan:
            if not isinstance(m, dict) or not m.get("src") or not m.get("dst"):
                errors.append(f"Invalid move entry: {m!r}")
                continue
            raw_s = str(m["src"]).strip()
            raw_d = str(m["dst"]).strip()
            if raw_s.startswith(("\\\\", "//")) or raw_d.startswith(("\\\\", "//")):
                errors.append(f"Rejected network/UNC path in plan: {raw_s} -> {raw_d}")
                continue
            src = Path(raw_s)
            dst = Path(raw_d)
            ok_s, r_s = self.sandbox.validate_path(str(src.resolve()), "move")
            ok_d, r_d = self.sandbox.validate_path(str(dst.resolve()), "move")
            if not ok_s or not ok_d:
                errors.append(r_s if not ok_s else r_d)
                continue
            if not src.exists():
                errors.append(f"Missing source: {src}")
                continue
            if dst.exists() and dst.resolve() != src.resolve():
                errors.append(f"Collision: destination already exists for {src.name} -> {dst.name}")
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                src_sz = src.stat().st_size if src.is_file() else 0
                same_dev = src.stat().st_dev == dst.parent.stat().st_dev
                if same_dev:
                    os.replace(str(src), str(dst))
                else:
                    shutil.move(str(src), str(dst))
                if dst.exists() and not src.exists():
                    moved.append({"src": str(src), "dst": str(dst), "size": dst.stat().st_size if dst.is_file() else src_sz, "backup": ""})
                else:
                    errors.append(f"Move verification failed for {src.name}")
            except Exception as e:
                errors.append(f"{src.name}: {e}")

        total_bytes_after = sum(Path(m["dst"]).stat().st_size for m in moved if Path(m["dst"]).exists())
        data_preserved = total_bytes_after == total_bytes_before and len(errors) == 0
        if moved:
            try:
                manifest = write_rollback_manifest("org", moved)
                _record_undo_op(
                    "organize",
                    str(target_dir),
                    backup_path=str(manifest),
                    reversible=bool(manifest),
                    detail=f"Organized {len(moved)} file(s) in {target_dir.name}",
                )
            except Exception:
                pass

        return ToolResult(
            success=len(moved) > 0 and len(errors) == 0,
            output=(
                f"Organized {len(moved)} file(s) in {target_dir}. "
                f"Byte integrity check: {total_bytes_after:,} / {total_bytes_before:,} bytes preserved."
                + (f" Errors: {errors}" if errors else "")
            ),
            error="; ".join(errors) if errors else "",
            data={
                "directory": str(target_dir),
                "moved_count": len(moved),
                "moved": moved,
                "bytes_before": total_bytes_before,
                "bytes_after": total_bytes_after,
                "data_preserved": data_preserved,
            },
            verified=data_preserved,
            verification_summary=f"Moved {len(moved)} files; verified {total_bytes_after:,} bytes intact.",
        )

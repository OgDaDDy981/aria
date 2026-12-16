r"""
ARIA — Size-Capped Rollback Journal & Undo Engine (Phase 1)
Stores pre-overwrite file snapshots and bulk-move manifests in
%USERPROFILE%\.aria\rollback\ with hard per-file (25 MB) and total (128 MB) caps,
while staying backward-compatible with legacy undo_backups records.
"""
from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any, Optional

from config import APP_DATA_DIR, ROLLBACK_DIR, ROLLBACK_MAX_FILE_BYTES, ROLLBACK_MAX_TOTAL_BYTES
from memory.database import db
from memory.logger import logger

LEGACY_UNDO_BACKUP_DIR = APP_DATA_DIR / "undo_backups"


def prune_rollback_storage(max_total_bytes: int = ROLLBACK_MAX_TOTAL_BYTES) -> int:
    """Evict oldest snapshots in ROLLBACK_DIR until total footprint <= max_total_bytes."""
    removed = 0
    try:
        ROLLBACK_DIR.mkdir(parents=True, exist_ok=True)
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for p in ROLLBACK_DIR.iterdir():
            if not p.is_file():
                continue
            try:
                st = p.stat()
                total += st.st_size
                entries.append((st.st_mtime, st.st_size, p))
            except OSError:
                pass
        if total <= max_total_bytes:
            return 0
        entries.sort(key=lambda item: item[0])  # oldest first
        for _, sz, path in entries:
            if total <= max_total_bytes:
                break
            try:
                path.unlink(missing_ok=True)
                total -= sz
                removed += 1
            except OSError:
                pass
    except Exception:
        pass
    return removed


def make_rollback_backup(
    src: Path,
    *,
    max_file_bytes: int = ROLLBACK_MAX_FILE_BYTES,
    max_total_bytes: int = ROLLBACK_MAX_TOTAL_BYTES,
) -> str:
    r"""Copy an existing file into %USERPROFILE%\.aria\rollback\ before overwrite/delete."""
    try:
        if not src.exists() or not src.is_file():
            return ""
        sz = src.stat().st_size
        if sz > max_file_bytes:
            logger.warn(
                f"Skipped rollback snapshot for '{src.name}' ({sz:,} bytes > {max_file_bytes:,} cap)",
                "ROLLBACK",
            )
            return ""
        ROLLBACK_DIR.mkdir(parents=True, exist_ok=True)
        bak = ROLLBACK_DIR / f"{uuid.uuid4().hex[:12]}_{src.name}"
        shutil.copy2(src, bak)
        prune_rollback_storage(max_total_bytes=max_total_bytes)
        return str(bak)
    except Exception as e:
        logger.debug(f"Rollback backup failed for '{src}': {e}", "ROLLBACK")
        return ""


def write_rollback_manifest(prefix: str, payload: Any) -> str:
    """Write a structured JSON manifest (e.g. bulk organize moves) inside ROLLBACK_DIR."""
    try:
        ROLLBACK_DIR.mkdir(parents=True, exist_ok=True)
        manifest = ROLLBACK_DIR / f"{prefix}_{uuid.uuid4().hex[:10]}.json"
        manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        prune_rollback_storage()
        return str(manifest)
    except Exception:
        return ""


def record_file_op(
    op_type: str,
    source_path: str,
    target_path: str = "",
    backup_path: str = "",
    reversible: bool = False,
    detail: str = "",
) -> str:
    """Record a filesystem or office artifact operation into SQLite undo_journal."""
    try:
        return db.log_file_op(
            op_type=op_type,
            source_path=source_path,
            target_path=target_path,
            backup_path=backup_path,
            reversible=reversible,
            detail=detail,
        )
    except Exception:
        return ""


def snapshot_before_overwrite(path: Path, op_type: str = "overwrite", detail: str = "") -> str:
    """
    If `path` exists as a file, snapshot it into ROLLBACK_DIR and log a reversible
    journal entry before an office export or file overwrite mutates it.
    """
    try:
        if not path.exists() or not path.is_file():
            return ""
        bak = make_rollback_backup(path)
        record_file_op(
            op_type=op_type,
            source_path=str(path),
            backup_path=bak,
            reversible=bool(bak),
            detail=detail or f"Pre-overwrite snapshot of {path.name}",
        )
        return bak
    except Exception:
        return ""


def revert_rollback_op(rec: dict[str, Any]) -> tuple[bool, str]:
    """Revert a logged undo_journal record cleanly and return (success, message)."""
    op_id = str(rec.get("id") or "")
    if rec.get("undone"):
        return False, "Operation already reverted"
    if not rec.get("reversible"):
        return False, "Operation is marked non-reversible"

    op_type = str(rec.get("op_type") or "").lower()
    src = Path(rec["source_path"]) if rec.get("source_path") else None
    dst = Path(rec["target_path"]) if rec.get("target_path") else None
    bak = Path(rec["backup_path"]) if rec.get("backup_path") else None

    try:
        if op_type == "create" and src and src.exists() and src.is_file():
            src.unlink()
            msg = f"Removed created file '{src.name}'"
        elif op_type in ("overwrite", "delete", "modify_slide", "append"):
            if not (bak and bak.exists() and src):
                return False, "Rollback backup file missing or already pruned"
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bak, src)
            msg = f"Restored previous version of '{src.name}'"
        elif op_type == "copy" and dst and dst.exists() and dst.is_file():
            dst.unlink()
            msg = f"Removed copied file '{dst.name}'"
        elif op_type == "move" and dst and dst.exists() and src:
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            msg = f"Moved '{dst.name}' back to '{src.parent.name}'"
        elif op_type == "organize" and bak and bak.exists():
            entries = json.loads(bak.read_text(encoding="utf-8"))
            restored = 0
            for item in reversed(entries):
                s = Path(item["src"])
                d = Path(item["dst"])
                if d.exists():
                    s.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(d), str(s))
                    restored += 1
            msg = f"Restored {restored} file(s) from organization batch"
        else:
            return False, f"Cannot revert '{op_type}' (target or backup no longer present)"

        if op_id:
            db.mark_file_op_undone(op_id)
        logger.info(f"Reverted rollback op {op_id} ({op_type}): {msg}", "ROLLBACK")
        return True, msg
    except Exception as e:
        return False, str(e)


def revert_latest_reversible_op() -> tuple[bool, str, Optional[dict[str, Any]]]:
    """Find and revert the newest un-reverted reversible file/office operation."""
    try:
        ops = db.list_file_ops(limit=30)
    except Exception as e:
        return False, str(e), None
    for rec in ops:
        if not rec.get("undone") and rec.get("reversible"):
            ok, msg = revert_rollback_op(rec)
            return ok, msg, rec
    return False, "No recent reversible file operations to undo.", None

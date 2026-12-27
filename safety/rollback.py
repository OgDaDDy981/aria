r"""
ARIA — Size-Capped Rollback Journal & Undo Engine (Phase 1)
Stores pre-overwrite file snapshots and bulk-move manifests in
%USERPROFILE%\.aria\rollback\ with hard per-file (25 MB) and total (128 MB) caps,
while staying backward-compatible with legacy undo_backups records.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from config import APP_DATA_DIR, ROLLBACK_DIR, ROLLBACK_MAX_FILE_BYTES, ROLLBACK_MAX_TOTAL_BYTES
from memory.database import db
from memory.logger import logger

LEGACY_UNDO_BACKUP_DIR = APP_DATA_DIR / "undo_backups"
_REVERT_LOCK = threading.Lock()


def _safe_backup_filename(uid: str, raw_name: str, *, max_len: int = 96) -> str:
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(str(raw_name or "file")).name).strip(" .") or "file"
    prefix = f"{uid}_"
    budget = max(16, max_len - len(prefix))
    if len(base) > budget:
        p = Path(base)
        ext = p.suffix[:16]
        stem_budget = max(4, budget - len(ext))
        base = f"{p.stem[:stem_budget]}{ext}"
    return f"{prefix}{base}"


def prune_rollback_storage(
    max_total_bytes: int = ROLLBACK_MAX_TOTAL_BYTES,
    exclude: Optional[set[Path]] = None,
) -> int:
    """Evict oldest snapshots in ROLLBACK_DIR until total footprint <= max_total_bytes."""
    removed = 0
    excluded_resolved: set[Path] = set()
    for ep in (exclude or set()):
        try:
            excluded_resolved.add(Path(ep).resolve())
        except OSError:
            pass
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
                if path.resolve() in excluded_resolved:
                    continue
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
        bak_name = _safe_backup_filename(uuid.uuid4().hex[:12], src.name)
        bak = ROLLBACK_DIR / bak_name
        shutil.copy2(src, bak)
        try:
            os.utime(bak, None)
        except OSError:
            pass
        prune_rollback_storage(max_total_bytes=max_total_bytes, exclude={bak.resolve()})
        if not bak.exists() or not bak.is_file():
            return ""
        return str(bak)
    except Exception as e:
        logger.debug(f"Rollback backup failed for '{src}': {e}", "ROLLBACK")
        return ""


def write_rollback_manifest(prefix: str, payload: Any) -> str:
    """Write a structured JSON manifest (e.g. bulk organize moves) inside ROLLBACK_DIR."""
    try:
        ROLLBACK_DIR.mkdir(parents=True, exist_ok=True)
        safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(str(prefix or "manifest")).name).strip("_")[:40] or "manifest"
        manifest = ROLLBACK_DIR / f"{safe_prefix}_{uuid.uuid4().hex[:10]}.json"
        manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        prune_rollback_storage(exclude={manifest.resolve()})
        if not manifest.exists() or not manifest.is_file():
            return ""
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
        if not bak:
            return ""
        op_id = record_file_op(
            op_type=op_type,
            source_path=str(path),
            backup_path=bak,
            reversible=True,
            detail=detail or f"Pre-overwrite snapshot of {path.name}",
        )
        if not op_id:
            return ""
        return bak
    except Exception:
        return ""


def _is_within_rollback_dir(bak: Path) -> bool:
    try:
        resolved = bak.resolve()
        return (
            resolved.is_relative_to(ROLLBACK_DIR.resolve())
            or resolved.is_relative_to(LEGACY_UNDO_BACKUP_DIR.resolve())
        )
    except (OSError, ValueError):
        return False


def _validate_rollback_target(sandbox: Any, target: Path, op: str) -> tuple[bool, str]:
    ok, reason = sandbox.validate_path(str(target), op)
    if not ok:
        return False, f"Rollback path blocked by sandbox ({op}): {reason}"
    return True, "OK"


def revert_rollback_op(rec: dict[str, Any], db_obj: Any = None, sandbox: Any = None) -> tuple[bool, str]:
    """Revert a logged undo_journal record cleanly and return (success, message)."""
    from safety.security import Sandbox

    sandbox = sandbox if sandbox is not None else Sandbox()
    target_db = db_obj if db_obj is not None else db
    with _REVERT_LOCK:
        op_id = str(rec.get("id") or "")
        if op_id:
            try:
                latest = target_db.get_file_op(op_id)
                if latest is not None:
                    rec = latest
            except Exception:
                pass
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
                ok_s, err_s = _validate_rollback_target(sandbox, src, "delete")
                if not ok_s:
                    return False, err_s
                src.unlink()
                msg = f"Removed created file '{src.name}'"
            elif op_type in ("overwrite", "delete", "modify_slide", "modify_section", "append"):
                if not (bak and bak.exists() and src):
                    return False, "Rollback backup file missing or already pruned"
                if not _is_within_rollback_dir(bak):
                    return False, "Rollback backup path is outside the protected rollback directory"
                ok_s, err_s = _validate_rollback_target(sandbox, src, "write")
                if not ok_s:
                    return False, err_s
                try:
                    bsz = bak.stat().st_size
                    if bsz > ROLLBACK_MAX_FILE_BYTES:
                        logger.warn(
                            f"Restoring rollback backup '{bak.name}' larger than cap ({bsz:,} bytes > {ROLLBACK_MAX_FILE_BYTES:,})",
                            "ROLLBACK",
                        )
                except OSError:
                    pass
                if src.exists() and src.is_file():
                    pre_bak = make_rollback_backup(src)
                    if pre_bak:
                        logger.info(f"Saved pre-undo safety snapshot for '{src.name}' -> {Path(pre_bak).name}", "ROLLBACK")
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bak, src)
                msg = f"Restored previous version of '{src.name}'"
            elif op_type == "copy" and dst and dst.exists() and dst.is_file():
                ok_d, err_d = _validate_rollback_target(sandbox, dst, "delete")
                if not ok_d:
                    return False, err_d
                dst.unlink()
                msg = f"Removed copied file '{dst.name}'"
            elif op_type == "move" and dst and dst.exists() and src:
                ok_d, err_d = _validate_rollback_target(sandbox, dst, "move")
                if not ok_d:
                    return False, err_d
                ok_s, err_s = _validate_rollback_target(sandbox, src, "move")
                if not ok_s:
                    return False, err_s
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
                msg = f"Moved '{dst.name}' back to '{src.parent.name}'"
            elif op_type == "organize" and bak and bak.exists():
                if not _is_within_rollback_dir(bak):
                    return False, "Rollback manifest path is outside the protected rollback directory"
                entries = json.loads(bak.read_text(encoding="utf-8"))
                if not isinstance(entries, list):
                    return False, "Rollback manifest has invalid format"
                validated_pairs: list[tuple[Path, Path]] = []
                for item in reversed(entries):
                    if not isinstance(item, dict) or not item.get("src") or not item.get("dst"):
                        return False, "Rollback manifest contains invalid entry"
                    s = Path(str(item["src"]))
                    d = Path(str(item["dst"]))
                    ok_s, err_s = _validate_rollback_target(sandbox, s, "move")
                    if not ok_s:
                        return False, err_s
                    ok_d, err_d = _validate_rollback_target(sandbox, d, "move")
                    if not ok_d:
                        return False, err_d
                    validated_pairs.append((s, d))
                restored = 0
                for s, d in validated_pairs:
                    if d.exists():
                        s.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(d), str(s))
                        restored += 1
                msg = f"Restored {restored} file(s) from organization batch"
            else:
                return False, f"Cannot revert '{op_type}' (target or backup no longer present)"

            if op_id:
                target_db.mark_file_op_undone(op_id)
            logger.info(f"Reverted rollback op {op_id} ({op_type}): {msg}", "ROLLBACK")
            return True, msg
        except Exception as e:
            return False, str(e)


def revert_latest_reversible_op(sandbox: Any = None) -> tuple[bool, str, Optional[dict[str, Any]]]:
    """Find and revert the newest un-reverted reversible file/office operation, skipping pruned backups."""
    try:
        ops = db.list_file_ops(limit=80)
    except Exception as e:
        return False, str(e), None
    last_err = ""
    for rec in ops:
        if not rec.get("undone") and rec.get("reversible"):
            ok, msg = revert_rollback_op(rec, sandbox=sandbox)
            if ok:
                return True, msg, rec
            last_err = msg
            low_msg = msg.lower()
            if "missing or already pruned" in low_msg or "no longer present" in low_msg or "already reverted" in low_msg:
                continue
            return False, msg, rec
    return False, (last_err or "No recent reversible file operations to undo."), None
